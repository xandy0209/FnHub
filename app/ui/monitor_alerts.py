#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# FnHub —— 超阈值告警引擎 + 通知推送（v1.1.84）
#
# 老板需求：
#   「对于超阈值的生成告警消息，提供通过飞牛的通知消息Webhook进行推送的能力，
#     同时提供通知消息的选择配置。」
#
# 拆成三件事
#   ① **告警判定**：服务端按 monitor_thresholds 的门限判定哪些指标超限
#      —— 口径必须与前端一致（前端 overview.js 的 lvCPU / lvMem / lvCap / lvTemp，
#         monitor.js 的 tempLevel / capLevel）。**这是本模块存在的理由**：
#      之前告警只存在于前端渲染层（颜色、文案），服务端完全不知道，
#      所以「超阈值」这个事实**没有任何地方能记录、能推送**。
#   ② **通知选择配置**：用户能选「哪些指标」「哪些级别」参与推送，
#      还能选「哪些通道」（Webhook / 不推）。
#   ③ **推送**：把告警消息 POST 到用户配置的 Webhook 地址。
#
# 为什么不放前端做
#   · 浏览器标签页一关就没了 —— NAS 半夜过热没人知道；
#   · 前端 3 秒轮询一次，判定与推送都在浏览器线程里跑；
#   · 浏览器侧发请求会把用户配置的 Webhook 地址暴露在 DevTools 里，
#     而 Webhook 地址通常带密钥。
#   ⇒ 判定与推送都在**服务端**（monitor_collect 的独立线程）做。
#
# 去抖与静默期（必须做，否则一定刷屏）
#   采集周期 3 秒 ⇒ 一个持续 10 分钟的高温会触发 200 次判定。
#   · **边沿触发**：只在「从不超 → 超」的那一刻发一条；
#   · **静默期**：同一指标同级别在 cooldown 秒内不重复发；
#   · **等级升级**：warn → crit 要**立即**发（不能等静默期），
#     因为「更严重了」是用户最需要知道的变化。
#
# 通道设计
#   目前支持两种投递方式：
#     · `webhook` —— POST 到用户填的地址（飞书 / 钉钉 / 企业微信 / 自建均可用）。
#       飞牛 fnOS 自带的「Webhook 机器人」也是这个方向：
#       fnOS → 外部接收器。FnHub 是反过来（FnHub → 接收器），
#       但**接收地址可以填同一个** —— 这是当前最稳妥、依赖最少的路径。
#     · `fnos` —— 尝试投递到 fnOS 自己的通知中心（若系统提供该入口）。
#       ⚠️ 这条路径依赖 fnOS 是否对第三方应用开放通知投递接口，
#          详见 fnos_notify.py 的说明。接口不可用时自动降级为「仅记录」。
#
# 消息格式
#   走通用的 JSON：`{"msgtype":"text","text":{"content":"..."}}`
#   —— 飞书 / 钉钉 / 企业微信三家的机器人 Webhook 都认这个形状。
#   企业微信实际是 `{"msgtype":"text","text":{"content":"..."}}`，
#   钉钉是 `{"msgtype":"text","text":{"content":"..."}}`，一致。
# ---------------------------------------------------------------------------

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


# 同目录公共模块（运行时数据目录解析的单一权威来源）。
# ⚠️ 这里必须带回退：部分验证脚本用 importlib.spec_from_file_location 载入本文件，
#    此时本目录**不在** sys.path 里 ⇒ 裸 `import fnhub_paths` 会 ImportError。
try:
    import fnhub_paths
except ImportError:  # pragma: no cover
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import fnhub_paths


# ---------------------------------------------------------------------------
# 配置存储
# ---------------------------------------------------------------------------


def log(msg):
    """写一行日志到本应用的 server.log（与 fnhub_server 同目录）。

    ⚠️ 找不到目录就静默跳过 —— 日志失败绝不能影响告警功能。
    """
    try:
        path = os.path.join(_data_dir(), "server.log")
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("[%s] [alerts] %s\n" % (time.strftime("%F %T"), msg))
    except Exception:
        pass


def _data_dir():
    """配置目录（实现见 fnhub_paths —— 5 个模块共用同一套解析规则）。

    ⚠️ 保留本薄封装而不是直接调 fnhub_paths.data_dir()：
       verify/verify_alerts_notify.py 会 monkeypatch `monitor_alerts._data_dir`
       来验证去抖状态持久化 ⇒ 这里的模块级入口就是那个可替换点，
       一旦绕过它，该验证就变成假绿。
    """
    return fnhub_paths.data_dir()


def _cfg_path():
    return os.path.join(_data_dir(), "monitor_alerts.json")


# ---------------------------------------------------------------------------
# 可告警指标清单（唯一权威来源）
# ---------------------------------------------------------------------------
# 每个条目：
#   key      内部标识（也用作配置里的键）
#   label    界面显示名
#   group    分组（界面按组分段）
#   desc     说明
#   unit     单位
#   warn_key / crit_key  对应 monitor_thresholds.SPEC 里的门限键
#   default  默认是否参与推送
#
# ⚠️ 门限键必须是 monitor_thresholds.SPEC 里**真实存在**的键 ——
#    拼错会导致永远不触发（get_value 回落默认值 → 判定永远为否）。
#    verify_notify_config.py 里有断言守着这一点。

METRICS = [
    {
        "key": "cpu", "label": "处理器使用率", "group": "processor",
        "unit": "%", "warn_key": "cpuWarn", "crit_key": "cpuCrit",
        "default": True,
        "desc": "处理器占用率越过留意 / 严重门限时告警。",
    },
    {
        "key": "mem", "label": "内存使用率", "group": "memory",
        "unit": "%", "warn_key": "memWarn", "crit_key": "memCrit",
        "default": True,
        "desc": "内存占用率越过留意 / 严重门限时告警。",
    },
    {
        "key": "cap", "label": "存储容量", "group": "storage",
        "unit": "%", "warn_key": "capWarn", "crit_key": "capCrit",
        "default": True,
        "desc": "单块硬盘或单个存储池占用率越过门限时告警。",
    },
    {
        "key": "temp", "label": "系统温度", "group": "temperature",
        "unit": "℃", "warn_key": "tempWarn", "crit_key": "tempCrit",
        "default": True,
        "desc": "CPU / 主板等传感器温度越过门限时告警。",
    },
    {
        "key": "diskTemp", "label": "硬盘温度", "group": "temperature",
        "unit": "℃", "warn_key": "diskTempWarn", "crit_key": "diskTempCrit",
        "default": True,
        "desc": "物理硬盘温度越过门限时告警。",
    },
    {
        "key": "diskHealth", "label": "硬盘健康", "group": "storage",
        "unit": "", "warn_key": None, "crit_key": None,
        "default": True,
        # ⚠️ v1.1.87：描述同步扩展到 warn 级 ——
        #    现在「重映射扇区 / 待处理扇区 / UDMA CRC 错误」任一 > 0 也会推送，
        #    不只是「自检未通过 / 不可纠正错误」。
        # ⚠️ v1.2.76：UDMA CRC 改为「只有较上次巡检增长才提示留意」（历史累计值不告警）。
        "desc": "SMART 出现非零计数（重映射扇区 / 待处理扇区等）、"
                "UDMA CRC 错误较上次巡检增长，或自检未通过、存在不可纠正错误时告警。",
    },
]

METRIC_BY_KEY = {m["key"]: m for m in METRICS}

# 告警级别
LEVELS = ["warn", "crit"]

LEVEL_LABEL = {"warn": "留意", "crit": "严重"}

# 投递通道
CHANNELS = ["webhook", "fnos"]

# 默认静默期（秒）
DEFAULT_COOLDOWN = 300


# ---------------------------------------------------------------------------
# 默认配置
# ---------------------------------------------------------------------------

def default_config():
    """默认配置（未配置时的兜底）。

    ⚠️ 默认**不启用推送**（enabled=False）——
       一上来就往外发消息是打扰，而且默认没配地址。
       但**指标选择**默认全开，这样用户一填地址就能用。
    """
    cfg = {
        "enabled": False,
        "webhook_url": "",
        "webhook_secret": "",
        "channels": ["webhook"],
        "levels": ["warn", "crit"],
        "metrics": {m["key"]: m["default"] for m in METRICS},
        "cooldown": DEFAULT_COOLDOWN,
        "updated": 0,
    }
    return cfg


def load_config():
    """读取通知配置；文件不存在或损坏时返回默认配置。

    ⚠️ 与 monitor_thresholds 一样**逐项校验**：一个坏字段不能让整份配置失效。
    """
    cfg = default_config()
    raw = {}
    try:
        with open(_cfg_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            raw = data
    except Exception:
        raw = {}

    if "enabled" in raw:
        cfg["enabled"] = bool(raw.get("enabled"))

    for k in ("webhook_url", "webhook_secret"):
        v = raw.get(k)
        if isinstance(v, str):
            cfg[k] = v.strip()

    # 通道：只保留白名单内的，且至少留一个
    ch = raw.get("channels")
    if isinstance(ch, list):
        picked = [c for c in ch if c in CHANNELS]
        if picked:
            cfg["channels"] = picked

    # 级别：同上
    lv = raw.get("levels")
    if isinstance(lv, list):
        picked = [l for l in lv if l in LEVELS]
        if picked:
            cfg["levels"] = picked

    # 指标选择：逐个键取布尔值
    ms = raw.get("metrics")
    if isinstance(ms, dict):
        for k in METRIC_BY_KEY:
            if k in ms:
                cfg["metrics"][k] = bool(ms.get(k))

    # 静默期：0~86400 秒
    cd = raw.get("cooldown")
    try:
        cd = int(cd)
        if 0 <= cd <= 86400:
            cfg["cooldown"] = cd
    except Exception:
        pass

    return cfg


def save_config(incoming):
    """写入通知配置。返回 (ok, message)。

    ⚠️ 只提交要改的键（前端可能只提交部分字段）——
       未提交的键保持原值。
    """
    if not isinstance(incoming, dict):
        return False, "配置格式错误"

    old = load_config()
    out = dict(old)

    if "enabled" in incoming:
        out["enabled"] = bool(incoming.get("enabled"))

    if "webhook_url" in incoming:
        v = incoming.get("webhook_url")
        if v is None:
            v = ""
        if not isinstance(v, str):
            return False, "Webhook 地址必须是字符串"
        v = v.strip()
        # 允许留空（= 关闭 webhook 通道），但填了就必须是 http/https
        if v:
            if not (v.startswith("http://") or v.startswith("https://")):
                return False, "Webhook 地址必须以 http:// 或 https:// 开头"
            if len(v) > 2000:
                return False, "Webhook 地址过长"
        out["webhook_url"] = v

    if "webhook_secret" in incoming:
        v = incoming.get("webhook_secret")
        if v is None:
            v = ""
        if not isinstance(v, str):
            return False, "Webhook 密钥必须是字符串"
        out["webhook_secret"] = v.strip()

    if "channels" in incoming:
        v = incoming.get("channels")
        if not isinstance(v, list):
            return False, "通知通道必须是列表"
        picked = [c for c in v if c in CHANNELS]
        out["channels"] = picked

    if "levels" in incoming:
        v = incoming.get("levels")
        if not isinstance(v, list):
            return False, "告警级别必须是列表"
        picked = [l for l in v if l in LEVELS]
        out["levels"] = picked

    if "metrics" in incoming:
        v = incoming.get("metrics")
        if not isinstance(v, dict):
            return False, "通知指标必须是对象"
        ms = dict(out["metrics"])
        for k in v:
            if k in METRIC_BY_KEY:
                ms[k] = bool(v.get(k))
        out["metrics"] = ms

    if "cooldown" in incoming:
        try:
            cd = int(incoming.get("cooldown"))
        except Exception:
            return False, "静默期必须是整数秒"
        if not (0 <= cd <= 86400):
            return False, "静默期必须在 0-86400 秒之间"
        out["cooldown"] = cd

    # ⚠️ 一致性校验：启用了推送却没有地址 → 明确报错，别让用户以为生效了
    if out["enabled"]:
        if not out["channels"]:
            return False, "请至少选择一个通知通道"
        if "webhook" in out["channels"] and not out["webhook_url"]:
            return False, "启用 Webhook 通道时必须填写 Webhook 地址"
        if not out["levels"]:
            return False, "请至少选择一个告警级别"
        if not any(out["metrics"].values()):
            return False, "请至少选择一个告警指标"

    out["updated"] = int(time.time())

    p = _cfg_path()
    try:
        d = os.path.dirname(p)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return True, "通知配置已保存"
    except Exception as e:
        return False, "写入失败：%s" % e


def reset_config():
    """恢复默认通知配置。返回 (ok, message)。"""
    return save_config(default_config())


# ---------------------------------------------------------------------------
# 判定：从采集快照算出当前处于告警状态的指标
# ---------------------------------------------------------------------------

def _num(v):
    """把可能是 None / '-' / 字符串的值转成可比较的 float，失败返回 None。

    ⚠️ 绝不能用 `if not v` 判断「有没有数据」——
       0 是合法值（CPU 占用 0%），`not 0` 为 True → 会把正常当成缺数据。
    """
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def evaluate(snapshot):
    """按门限判定快照里的指标，返回告警列表。

    返回形如：
      [
        {"metric":"cpu", "label":"处理器使用率", "level":"warn",
         "value":87.0, "unit":"%", "threshold":85,
         "text":"处理器使用率 87.0%，已达留意门限 85%"},
        ...
      ]

    ⚠️ 只在**有数据**时判定。缺数据的指标一律跳过 ———
       把「没采到」当成「正常」是错的（会静默漏报）。

    ★ v1.1.99：新增 `evaluate_with_status()` —— 本函数保留原语义（只返回告警），
       但采集循环需要区分「指标回落到正常」与「指标本轮没采到数」，
       以免把「没采到」误当成「正常」而清掉静默期记录（详见 evaluate_with_status）。
    """
    alerts, _measured = evaluate_with_status(snapshot)
    return alerts


def evaluate_with_status(snapshot):
    """判定并额外返回「本轮**有数据**的指标集合」。

    返回 (alerts, measured_keys)：
      · alerts       —— 超阈值的告警列表（与 evaluate 一致）
      · measured_keys—— 本轮**成功采到数**的指标标识集合，元素形如
                        "cpu" / "cap" / "temp" / "diskTemp" /
                        "diskHealth|sdb·UDMA CRC 错误"

    🔴🔴 v1.1.99 引入（老板截图：静默期 86400 秒仍连推 3 条同级别告警）：

       采集循环原本用「告警列表里没有这个指标」来推断「它回到正常了」，
       并调用 `update_normal()` 清掉它的**静默期记录**（`_sent`）。
       但「不在告警列表里」有两种完全不同的原因：

         ① **真的回落到门限以下** —— 确实该清（这是新告警周期的开始）
         ② **本轮根本没采到数** —— storage / temp / diskHealth 采集失败，
            或 cpu 的采样窗口（5 秒）与采集周期（3 秒）异步导致瞬时缺失
            —— 这时**绝不能清静默期**，否则冷却期被绕过 ⇒ 立刻重推。

       实机复现（NAS 上跑真实模块 + 真实快照）证实：
         round 0: 推送 cpu/cap/diskHealth
         round 1: storage 采集失败 ⇒ cap 消失 ⇒ cap 被误清
         round 2: cap 回来 ⇒ **又被当成新告警立即推送** ← 刷屏

       ⇒ 本函数把「有数据」和「超限」分开返回，
         采集循环据此判断：只有「有数据但没超限」才算出「确认回落」；
         「本轮无数据」一律按 confirmed=False 处理 ⇒ **静默期记录保留**。
    """
    if not isinstance(snapshot, dict):
        return [], set()

    try:
        import monitor_thresholds as mt
    except Exception:
        return [], set()

    alerts = []
    measured = set()
    th = mt.load_config()

    def thv(key, fb):
        if not key:
            return None
        try:
            v = mt.get_value(key, fb)
        except Exception:
            v = fb
        return _num(v)

    # ---- 处理器 ----
    cpu = (snapshot.get("cpu") or {}).get("percent")
    cpu = _num(cpu)
    if cpu is not None:
        measured.add("cpu")
        w = thv("cpuWarn", 85)
        c = thv("cpuCrit", 95)
        lv, thr = _level_of(cpu, w, c)
        if lv:
            alerts.append(_mk("cpu", cpu, lv, thr, "%"))

    # ---- 内存 ----
    mem = (snapshot.get("mem") or {}).get("percent")
    mem = _num(mem)
    if mem is not None:
        measured.add("mem")
        w = thv("memWarn", 85)
        c = thv("memCrit", 95)
        lv, thr = _level_of(mem, w, c)
        if lv:
            alerts.append(_mk("mem", mem, lv, thr, "%"))

    # ---- 存储容量（★ v1.1.101：逐对象判定，各自去抖）----
    #   旧实现只取「最高的那一个」⇒ vol1 推过就把 vol2 也压住了。
    #   现在每个对象各判各的：vol1 90% ⇒ 一条；vol2 20% ⇒ 不报。
    #   ⚠️ 盘与同一池是同一物理对象 ⇒ 已去重（见 _all_capacities）。
    cw = thv("capWarn", 85)
    cc = thv("capCrit", 95)
    for cname, cpct, ckind in _all_capacities(snapshot):
        measured.add("cap|%s" % cname)
        lv, thr = _level_of(cpct, cw, cc)
        if lv:
            a = _mk("cap", cpct, lv, thr, "%", subkey=cname,
                    text="存储容量 %s%s 占用 %.1f%%，已达%s门限 %g%%" % (
                        ckind, cname, cpct, LEVEL_LABEL[lv], thr))
            alerts.append(a)

    # ---- 系统温度（★ v1.1.101：逐**物理对象**判定，不再合并成一个 temp）----
    #   旧实现把所有测点合并成一个 temp ⇒ CPU 推过就把主板一起压制，
    #   老板的主板 70℃ 永远等不到自己的告警。
    #   现在按对象拆：处理器 / 主板 / 其它传感器 各判各的、各自去抖。
    tw = thv("tempWarn", 60)
    tc = thv("tempCrit", 75)
    for grp, tval, twho in _temp_groups(snapshot):
        measured.add("temp|%s" % grp)
        lv, thr = _level_of(tval, tw, tc)
        if lv:
            a = _mk("temp", tval, lv, thr, "℃", subkey=grp,
                    text="系统温度 %s %s %.1f℃，已达%s门限 %g℃" % (
                        grp, twho, tval, LEVEL_LABEL[lv], thr))
            alerts.append(a)

    # ---- 硬盘温度（★ v1.1.101：逐盘判定，各自去抖）----
    dw = thv("diskTempWarn", 50)
    dc = thv("diskTempCrit", 58)
    for dname, dval in _disk_temps(snapshot):
        measured.add("diskTemp|%s" % dname)
        lv, thr = _level_of(dval, dw, dc)
        if lv:
            a = _mk("diskTemp", dval, lv, thr, "℃", subkey=dname,
                    text="硬盘温度 %s %.1f℃，已达%s门限 %g℃" % (
                        dname, dval, LEVEL_LABEL[lv], thr))
            alerts.append(a)

    # ---- 硬盘健康（SMART 判定，**逐盘**，含 warn 级计数）----
    # ⚠️ v1.1.87：从「只报 crit」扩展到「warn 级也报」，
    #    且改为返回列表（原来只返回第一块有问题的盘）。
    # ★ v1.1.99：同时收集「有数据」的硬盘健康标识（供采集循环区分
    #    「回落」与「没采到」）。
    _dh = _disk_health_alerts(snapshot)
    for a in _dh:
        measured.add("%s|%s" % (a.get("metric"), a.get("subkey") or ""))
    alerts.extend(_dh)

    return alerts, measured


def _level_of(value, warn, crit):
    """按门限判定级别。返回 (level, threshold) 或 (None, None)。

    ⚠️ 口径与前端严格一致（overview.js 的 lvCPU 等）：
       `>= crit` 判 crit，`>= warn` 判 warn。
    """
    if crit is not None and value >= crit:
        return "crit", crit
    if warn is not None and value >= warn:
        return "warn", warn
    return None, None


def _mk(mkey, value, level, threshold, unit, subkey="", text=None):
    """构造一条告警。

    ★ v1.1.101：新增 `subkey` = **对象维度**（哪个处理器/哪块盘/哪个传感器）。
       去抖键是 `(metric, subkey, level)` 三级 ⇒
       「处理器温度推过了」不再压制「主板温度」——
       这正是老板要的「不同对象 + 不同类型 分别计静默期」。
    """
    m = METRIC_BY_KEY.get(mkey, {})
    return {
        "metric": mkey,
        "label": m.get("label", mkey),
        "level": level,
        "value": round(float(value), 2),
        "unit": unit,
        "threshold": threshold,
        "subkey": subkey or "",
        "text": text or ("%s %.1f%s，已达%s门限 %g%s" % (
            m.get("label", mkey), float(value), unit,
            LEVEL_LABEL[level], threshold, unit)),
    }


# --------------------------------------------------------------------------
# ★ v1.1.101：温度按**物理对象**归并
# --------------------------------------------------------------------------
# 实机温度测点（NAS 实测 2026-11-29）：
#   acpitz(acpi) / acpitz 1(acpi) / x86_pkg_temp(cpu) / Package id 0(cpu)
#   / Core 0~3(coretemp)  —— 全部是 66~70℃ 的**同一批物理传感器**，
#   多个名字指向同一颗 CPU / 同一块主板。
#   ⇒ 若逐测点各出一条告警，同一个物理量会刷出 6~10 条 ⇒ 必须归并。
#
# 归并规则（按 type 字段，缺失时按 name 猜）：
#   type=cpu  / name 含 Core/Package/pkg  → 「处理器」
#   type=acpi / name 含 acpitz / mbTemp    → 「主板」
#   其它                                     → 「其它传感器」
#   type=disk                                → 归 diskTemp 指标（不进 temp）
TEMP_GROUP_CPU = "处理器"
TEMP_GROUP_MB = "主板"
TEMP_GROUP_OTHER = "其它传感器"


def _temp_group(t):
    """判断一个温度测点属于哪个物理对象。返回组名，或 None（表示归 diskTemp）。

    ⚠️ v1.1.101：名字匹配必须**精确**，不能用子串包含。
       旧写法 `"mb" in name` 会把 `ambient`（环境温度）、`SMBus`
       这类测点误判成「主板」⇒ 主板组被灌进无关温度 ⇒ 告警数值失真。
    """
    name = (t.get("name") or "").lower()
    typ = (t.get("type") or "").lower()
    chip = (t.get("chip") or "").lower()
    if typ == "disk" or chip == "drivetemp":
        return None                      # 硬盘温度走 diskTemp 指标
    if typ == "cpu" or chip == "coretemp" \
            or name in ("core 0", "core 1", "core 2", "core 3") \
            or name.startswith("core ") or name.startswith("package") \
            or "pkg" in name or "x86_pkg" in name:
        return TEMP_GROUP_CPU
    if typ in ("acpi", "board", "pch") or name == "acpitz" \
            or name.startswith("acpitz") or name in ("mb", "mobo", "board",
                                                     "mainboard"):
        return TEMP_GROUP_MB
    return TEMP_GROUP_OTHER


def _temp_groups(snapshot):
    """把温度测点按物理对象归并，返回 [(对象名, 最高温, 测点名), ...]。

    ⚠️ 每个对象**只取该组内的最高温** —— 同一对象多个测点值不同属正常
       （Core 0~3 各有温差），取最高才不会被平均值稀释。
    ⚠️ 主板以 `mbTemp` 为准（fnOS 直接给的板温）；没有 mbTemp 时
       才用 acpi 组测点兜底。
    """
    temp = snapshot.get("temp") or {}
    best = {}        # 对象名 -> (值, 测点名)

    def put(grp, val, who):
        if grp is None or val is None:
            return
        cur = best.get(grp)
        if cur is None or val > cur[0]:
            best[grp] = (val, who)

    for t in (temp.get("temps") or []):
        v = _num(t.get("value"))
        if v is None:
            continue
        put(_temp_group(t), v, t.get("name") or t.get("type") or "")

    mb = _num(temp.get("mbTemp"))
    if mb is not None:
        put(TEMP_GROUP_MB, mb, "主板")
        # mbTemp 缺失时 acpi 组已通过 temps 进来了；mbTemp 存在时以它为准
        if best.get(TEMP_GROUP_MB) and best[TEMP_GROUP_MB][0] < mb:
            best[TEMP_GROUP_MB] = (mb, "主板")

    return [(k, v[0], v[1]) for k, v in best.items()]


def _disk_temps(snapshot):
    """逐盘返回硬盘温度。返回 [(盘名, 温度), ...]。

    ★ v1.1.101：逐盘独立判定 ⇒ 每块盘各自去抖，
       sda 超温不会压制 sdb 的告警。

    ⚠️ 硬盘温度在快照里有**两个来源**，必须合并（实机证据 2026-11-29）：
       ① `snapshot["temp"]["disks"][i]["temp"]` —— 来自 SMART / sysfs
          （storage_collect.collect_disks_detail 写的）。
       ② `snapshot["temp"]["temps"][j]` —— type=disk / chip=drivetemp 的
          hwmon 测点（monitor_collect._hwmon_sensors 写的）。
       实机两者都在：sda 29 / sdb 30（SMART）vs sda 29.0 / sdb 29.0（hwmon），
       同一颗盘的同一个传感器，只是取值路径与取整不同。

       ⇒ 同一块盘取**两个来源的较大值**：
         超温告警宁可保守（取高），漏报比误报危险；
         且 v1.1.99 的「只升不降」去抖保证 1℃ 的取整差不会造成重复推送。
    """
    temp = snapshot.get("temp") or {}
    best = {}        # 盘名 -> 温度

    def put(name, val):
        if not name or val is None:
            return
        cur = best.get(name)
        if cur is None or val > cur:
            best[name] = val

    # ① SMART / sysfs（权威值，来自 storage 板块）
    for d in (temp.get("disks") or []):
        v = _num(d.get("temp"))
        if v is None:
            v = _num(d.get("value"))
        if v is None:
            continue
        put(d.get("name") or d.get("dev") or "", v)

    # ② hwmon drivetemp 测点
    for t in (temp.get("temps") or []):
        if _temp_group(t) is not None:
            continue          # 不是磁盘测点
        v = _num(t.get("value"))
        if v is None:
            continue
        put(t.get("name") or t.get("type") or "", v)

    return [(k, best[k]) for k in sorted(best)]


def _all_capacities(snapshot):
    """逐对象返回容量占用。返回 [(对象名, 百分比, 对象类型), ...]。

    ★ v1.1.101：不再只取最大值 —— 每个对象独立判定、独立去抖。

    ⚠️⚠️ **盘与卷要去重**（实机证据 2026-11-29）：
       实机 sdc 的 mounts=['/vol3']、vol=3、percent=84.9，
       而存储池 vol3 的 percent=85 —— **两者是同一份数据的两个视角**
       （盘上挂的那个卷 / 池）。
       若都当成独立对象 ⇒ 同一次容量告警会推**两条**内容几乎相同的消息
       （"存储容量 sdc 占用 84.9%" 与 "存储容量 vol3 占用 85%"）。

       去重判据：**挂载点**。
         盘 d 若挂着某个池的挂载点（d.mounts 里含 "/volN"，
         或 d.vol == N），且该池 percent 与盘 percent 差值 ≤ 0.5%
         ⇒ 判定为同一对象，**只保留池**（池是用户看得懂的语义）。
       差值 > 0.5% ⇒ 是不同东西（如 sdb 同时挂 "/" 与 "/vol1"，
         它的 percent 是所有挂载点合计，与 vol1 单池不同）⇒ 各自独立。
    """
    storage = snapshot.get("storage") or {}
    disks = []
    for d in (storage.get("disks") or []):
        p = _num(d.get("percent"))
        if p is None:
            continue
        disks.append({
            "name": d.get("name") or d.get("dev") or "",
            "percent": p,
            "mounts": [str(m) for m in (d.get("mounts") or [])],
            "vol": d.get("vol"),
        })
    vols = []
    for v in (storage.get("volumes") or []):
        p = _num(v.get("percent"))
        if p is None:
            continue
        vols.append({
            "name": v.get("name") or "",
            "percent": p,
            "path": v.get("path") or ("/vol%s" % (v.get("name") or "")),
        })

    # 盘 → 池 的归属映射（按挂载点）
    vol_by_path = {}
    for v in vols:
        if v["path"]:
            vol_by_path[v["path"]] = v

    out = []
    for d in disks:
        owner = None
        for mp in d["mounts"]:
            v = vol_by_path.get(mp)
            if v and abs(d["percent"] - v["percent"]) <= 0.5:
                owner = v
                break
        if owner is None:
            # 退路：用 d.vol 字段（盘所属存储空间编号）兜底匹配
            for v in vols:
                if v["name"] == "vol%s" % (d.get("vol") or "") and \
                        abs(d["percent"] - v["percent"]) <= 0.5:
                    owner = v
                    break
        if owner is not None:
            # 这块盘承载着某个池 ⇒ 由**池**代表这个对象（语义更贴近用户认知）
            # ⚠️ 这里**必须跳过盘**，否则同一次容量告警会推两条
            #    （"存储容量 sdc 占用 84.9%" + "存储容量 vol3 占用 85%"）。
            continue
        out.append((d["name"], d["percent"], "盘"))

    for v in vols:
        out.append((v["name"], v["percent"], "存储池"))

    return out


def _worst_capacity(snapshot):
    """取「最高」的容量占用。返回 (percent, 对象名)。

    ⚠️ 取最大值不取平均 —— 平均会把「一块盘快满了」稀释掉。
       与 overview.js 的口径一致（逐项判定再汇总）。
    """
    storage = snapshot.get("storage") or {}
    best = None
    best_name = ""

    def consider(pct, name):
        nonlocal best, best_name
        p = _num(pct)
        if p is None:
            return
        if best is None or p > best:
            best = p
            best_name = name or ""

    for d in (storage.get("disks") or []):
        consider(d.get("percent"), d.get("name"))
    for v in (storage.get("volumes") or []):
        consider(v.get("percent"), v.get("name"))
    return best, best_name


def _max_temp(snapshot):
    """取所有温度测点里的最高值。返回 (value, 测点名)。"""
    temp = snapshot.get("temp") or {}
    best = None
    best_name = ""
    for t in (temp.get("temps") or []):
        p = _num(t.get("value"))
        if p is None:
            continue
        if best is None or p > best:
            best = p
            best_name = t.get("name") or t.get("type") or ""
    mb = _num(temp.get("mbTemp"))
    if mb is not None and (best is None or mb > best):
        best = mb
        best_name = "主板"
    return best, best_name


def _max_disk_temp(snapshot):
    """取物理硬盘的最高温度。返回 (value, 盘名)。"""
    temp = snapshot.get("temp") or {}
    best = None
    best_name = ""
    for d in (temp.get("disks") or []):
        p = _num(d.get("value"))
        if p is None:
            p = _num(d.get("temp"))
        if p is None:
            continue
        if best is None or p > best:
            best = p
            best_name = d.get("name") or d.get("dev") or ""
    return best, best_name


def _smart_issues(d):
    """从单盘条目里挑出「非零 SMART 计数」，返回 [(标签, 计数), ...]。

    ⚠️ 口径与 storage_collect.grade_disk 一致：
       · uncorrectable（不可纠正错误）→ crit
       · reallocated（重映射扇区）/ pending（待处理扇区）
         → 任一 > 0 即 warn
       · udma_crc（UDMA CRC 错误）→ v1.2.76 起**只有较上次巡检增长**
         （udma_crc_delta > 0）才计入 warn；历史累计值（如长期停在 60）不再告警。
    ⚠️ 数值必须用 `_num` 判空 —— 0 是合法值（健康的盘全是 0），
       `not v` 会把 0 当成「没数据」。
    """
    out = []
    for key, label in (
            ("uncorrectable", "不可纠正错误"),
            ("reallocated_sectors", "重映射扇区"),
            ("pending_sectors", "待处理扇区"),
    ):
        n = _num(d.get(key))
        if n is not None and n > 0:
            out.append((label, int(n)))
    # ⚠️ UDMA CRC：属性 199 是固件历史累计值（换线/换口不清零），只有增长才提示
    crc = _num(d.get("udma_crc"))
    crc_delta = _num(d.get("udma_crc_delta"))
    if crc is not None and crc > 0 and crc_delta is not None and crc_delta > 0:
        out.append(("UDMA CRC 错误", int(crc)))
    return out


def _disk_health_alerts(snapshot):
    """硬盘健康告警：**逐盘**判定，返回告警列表。

    ⚠️ v1.1.87：原来只判 crit（SMART FAIL / 不可纠正错误），
       warn 级的 SMART 问题（重映射扇区 / 待处理扇区 / UDMA CRC 错误）
       **全部被丢掉** —— 代码里写着「那属于巡检日志范畴，不作为推送告警（太吵）」。
       老板明确要求这类也要推：
       > 「通知中的硬盘监控通知需要对硬盘的一些不重要的警告信息也需要推送通知，
       >   例如目前已有的『SMART 告警：UDMA CRC 错误 60』，类似这种都需要推送通知。」
       ⇒ 现在 warn 级也产出告警。

    ⚠️ 级别口径（与 storage_collect.grade_disk 对齐）：
       · crit —— SMART 自检未通过 / 不可纠正错误 > 0
       · warn —— 重映射扇区 / 待处理扇区 任一 > 0；
                 UDMA CRC 错误**较上次巡检增长**（v1.2.76 起，历史累计值不告警）
       · 其余 —— 不告警

    ⚠️ **逐盘判定，不只报第一个盘** —— 三块盘里两块有问题时，
       只报一块会漏掉另一块。
    """
    storage = snapshot.get("storage") or {}
    out = []
    for d in (storage.get("disks") or []):
        name = d.get("name") or d.get("dev") or "硬盘"
        health = (d.get("health") or "")
        grade = (d.get("grade") or "").lower()

        issues = _smart_issues(d)
        detail = d.get("detail") or ""

        # ---- crit：SMART 自检未通过 ----
        if re_fail(health):
            # ⚠️ detail 传空串 —— health 已在 extra 里出现过，
            #    再当 detail 附加就会变成「（FAILED）（该盘全部：FAILED）」。
            out.append(_mk_disk(name, "crit", "SMART 自检未通过",
                                 "", subkey="%s·SMART" % name,
                                 extra="（%s）" % health if health else ""))
            continue

        # ---- crit：不可纠正错误 ----
        unc = [c for lbl, c in issues if lbl == "不可纠正错误"]
        if unc:
            out.append(_mk_disk(
                name, "crit",
                "不可纠正错误 %d 个" % unc[0],
                "；".join("%s %d 个" % (lbl, c) for lbl, c in issues),
                subkey="%s·不可纠正错误" % name))
            continue

        # ---- warn：其余非零计数 ----
        # ⚠️ 逐项列出，不要只报第一个 —— 「UDMA CRC 错误 60」与
        #    「重映射扇区 3」是两条不同的信息，合并成一条会让人误以为只有一个问题。
        for lbl, c in issues:
            reason = "%s %d 个" % (lbl, c)
            if lbl == "UDMA CRC 错误":
                _cd = _num(d.get("udma_crc_delta"))
                if _cd is not None and _cd > 0:
                    reason += "（较上次 +%d）" % int(_cd)
            out.append(_mk_disk(
                name, "warn", reason,
                "；".join("%s %d 个" % (l2, c2) for l2, c2 in issues),
                subkey="%s·%s" % (name, lbl)))

        # ⚠️ grade 兜底：后端已判 crit（但快照里没带具体计数）时也要报出来。
        #    例如重映射扇区**快速增长**（delta ≥ 门限）—— 那条信息只在
        #    detail 文本里，没有独立计数字段。
        #    ⚠️ 这段**不能**放在「issues 为空就 continue」之后 ——
        #    快速增长场景恰好是 issues 为空的（计数没超 0，只是涨得快），
        #    提前 continue 会让这类 crit **永远漏报**。
        #    判据是「这块盘还没产出过 crit 告警」，按**盘名**比较
        #    （不能拿 subkey 比 —— subkey 带问题项后不等于盘名）。
        if grade == "crit" and not any(a["level"] == "crit" and a.get("disk") == name
                                       for a in out):
            out.append(_mk_disk(name, "crit",
                                 detail or "健康检查异常",
                                 "",   # ⚠️ detail 已作为主信息，别再重复一遍
                                 subkey="%s·健康检查" % name))
    return out


def _mk_disk(name, level, reason, detail="", subkey=None, extra=""):
    """构造一条硬盘健康告警。

    ⚠️ `subkey` = 去抖用的次级键 —— 硬盘健康是**逐盘逐项**判定的，
       「sda 的 UDMA CRC」与「sda 的重映射扇区」是两条独立告警，
       必须各自去抖 ⇒ subkey 带问题项（盘名·问题项）。
       若只用盘名，同一块盘的第二个问题会被误判成「同级别重复」而**静默丢掉**。

    ⚠️ `detail` 是「该盘全部问题」的汇总，只在**与主信息不同时**才附加 ——
       否则会出现「UDMA CRC 错误 60 个（UDMA CRC 错误 60 个）」这种重复表述。
    """
    m = METRIC_BY_KEY.get("diskHealth", {})
    label = m.get("label", "硬盘健康")
    parts = ["硬盘 %s：%s" % (name, reason)]
    if extra:
        parts.append(extra)
    if detail and detail != reason and detail not in reason:
        parts.append("（该盘全部：%s）" % detail)
    tail = "，请检查。" if level == "warn" else "，请立即检查。"
    return {
        "metric": "diskHealth",
        "subkey": subkey if subkey is not None else name,
        "disk": name,
        "label": label,
        "level": level,
        "value": None,
        "unit": "",
        "threshold": None,
        "text": "".join(parts) + tail,
        "detail": detail,
    }


def re_fail(health):
    """SMART health 字符串里含 FAIL 关键字 → 判故障。"""
    if not health:
        return False
    return "FAIL" in str(health).upper()


# ---------------------------------------------------------------------------
# 消息构造
# ---------------------------------------------------------------------------

def build_message(alerts, hostname="", ts=None):
    """构造推送消息体。

    格式：`{"msgtype":"text","text":{"content":"..."}}`
    —— 飞书 / 钉钉 / 企业微信的机器人 Webhook 都认这个形状。

    ⚠️ 只在**同一条消息里**包含本次要发的告警（可能多条），
       不要一条告警发一条消息 —— 深夜连续触发会把人吵醒。
    """
    if not alerts:
        return None
    if ts is None:
        ts = time.time()
    try:
        tstr = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except Exception:
        tstr = str(ts)

    lines = []
    if hostname:
        lines.append("【%s】系统监控告警" % hostname)
    else:
        lines.append("系统监控告警")
    lines.append("时间：%s" % tstr)
    lines.append("")
    for a in alerts:
        lines.append("· [%s] %s" % (LEVEL_LABEL.get(a.get("level"), "告警"),
                                    a.get("text") or a.get("label")))
    content = "\n".join(lines)
    return {
        "msgtype": "text",
        "text": {"content": content},
        "content": content,
    }


# ---------------------------------------------------------------------------
# 推送
# ---------------------------------------------------------------------------

# 代理：fnOS 应用跑在 NAS 本机，直连外网时**不要**走本机代理
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def send_webhook(url, payload, secret="", timeout=10):
    """把消息 POST 到 Webhook 地址。返回 (ok, message)。

    ⚠️ 一定要**绕过系统代理**：应用跑在 NAS 上，若继承了代理环境变量，
       飞书/钉钉的域名走代理会被拒或超时。
    """
    if not url:
        return False, "未配置 Webhook 地址"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if secret:
        # 企业微信 / 钉钉的加签方式：secret 作为 query 参数追加
        sep = "&" if "?" in url else "?"
        url = "%s%ssecret=%s" % (url, sep, urllib.parse.quote(secret, safe=""))
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 0) or resp.getcode()
            txt = resp.read().decode("utf-8", "replace")[:400]
            if 200 <= code < 300:
                return True, "推送成功（HTTP %s）" % code
            return False, "推送失败（HTTP %s）%s" % (code, txt[:120])
    except urllib.error.HTTPError as e:
        return False, "推送失败（HTTP %s）" % e.code
    except Exception as e:
        return False, "推送失败：%s" % e


def send_fnos(payload):
    """尝试投递到 fnOS 自己的通知中心。

    ⚠️ 这条路径依赖 fnOS 是否对第三方应用开放通知投递接口。
       若系统不提供，函数返回 (False, 原因)，调用方会**降级**为「仅记录」，
       不会因此崩溃或反复重试。

       实测（2026-11-23）：
         · fnOS RPC 网关上 notify.* / notification.* 全部 403（不在 allowlist）
         · CGI /cgi-bin/cgi-bin/trim/notify 返回 `invalid token`（路由存在但要鉴权）
         · 前端 JS 未搜到明文通知 API 路径
       ⇒ 当前按「不可用」处理，但保留接口以便后续打通。
    """
    try:
        import fnos_notify
    except Exception:
        return False, "fnOS 通知模块不可用"
    try:
        return fnos_notify.send(payload)
    except Exception as e:
        return False, "fnOS 通知投递失败：%s" % e


def dispatch(cfg, alerts):
    """按配置的通道推送告警。返回 (ok, message, 逐通道结果)。"""
    if not alerts:
        return True, "没有需要推送的告警", []
    if not cfg.get("enabled"):
        return False, "通知推送未启用", []
    if not cfg.get("channels"):
        return False, "未选择通知通道", []

    results = []
    payload = build_message(alerts)
    ok_any = False
    errs = []

    for ch in cfg.get("channels") or []:
        if ch == "webhook":
            ok, msg = send_webhook(cfg.get("webhook_url") or "",
                                   payload, cfg.get("webhook_secret") or "")
        elif ch == "fnos":
            ok, msg = send_fnos(payload)
        else:
            ok, msg = False, "未知通道：%s" % ch
        results.append({"channel": ch, "ok": ok, "message": msg})
        if ok:
            ok_any = True
        else:
            errs.append("%s: %s" % (ch, msg))

    if ok_any:
        return True, "推送成功", results
    return False, "；".join(errs) or "推送失败", results


# ---------------------------------------------------------------------------
# 去抖状态
# ---------------------------------------------------------------------------

class AlertState(object):
    """记录每个告警的上一次级别与推送时间，用于边沿触发与静默期。

    ⚠️ v1.1.99：**去抖状态改为持久化**（见下）。

    🔴🔴🔴 2026-11-29 老板实机证据（静默期 86400 秒仍连推 3 条）：

       实机 /api/monitor/alerts/status 拿到运行时状态：
         sent:   cpu||warn=16:36:43  cpu||crit=16:41:14
         levels: cpu|=crit
       ⇒ 16:35:42 / 16:36:13 那两条的记录**消失了**
       ⇒ 中途执行过 update_normal("cpu")，冷却记录被清掉。

       三层根因（全部已修）：
         ① update_normal 不分「回落」与「没采到」⇒ 缺数据也清冷却记录
            （v1.1.99：加 confirmed 开关，缺数据不清）
         ② should_send 的边沿分支 `send = True` 无条件发
            ⇒ _level 一旦被清，冷却期形同虚设
            （v1.1.99：边沿分支改为「从未推送过 ⇒ 发；推送过 ⇒ 看冷却期」）
         ③ **状态不持久化** ⇒ 服务一重启 `_sent` 全空 ⇒ 立刻重推
            实机证据：服务 16:10:25 重启，16:10:41 就推了第一条
            （`cap||warn` / `temp||warn` / `diskHealth` 三条同批）
            ⇒ 而老板的静默期配置是 24 小时。
            （v1.1.99：`_sent` 持久化到磁盘，重启后继续沿用静默期）

    ⚠️ v1.1.87：去抖键从「metric」改成「(metric, subkey)」两级。
       原因：硬盘健康现在是**逐盘逐项**判定（sda 的 UDMA CRC 与 sdb 的
       重映射扇区是两条独立告警）。若仍按 metric 去重，
       第二条会被误判成「同级别重复」而**静默丢掉** ⇒ 漏报。
       subkey 由告警的 `subkey` 字段给出（硬盘是「盘名·问题项」），缺省则为空串。
    """

    def __init__(self, persist=True):
        """去抖状态机。

        ⚠️ `persist` 参数（v1.1.99 新增）：
           · True  —— 读写磁盘上的 `alert_state.json`（**生产唯一用法**）
                      作用：服务重启 / 自动更新后**静默期继续有效**，
                      不会一重启就把同一批告警重推一遍。
           · False —— 完全不碰磁盘（**测试用**）
                      原因：测试里会创建几十个独立的 AlertState 实例，
                      若共用同一个状态文件，后一个实例会继承前一个的
                      推送记录 ⇒ 首次判定就落在冷却期内 ⇒ 假红。
        """
        self._lock = threading.Lock()
        # key: (metric, subkey, level) -> 上次推送时间戳
        self._sent = {}
        # key: (metric, subkey) -> 上一次的级别（'' 表示正常）
        self._level = {}
        # ★ v1.1.99：去抖状态持久化文件（跨服务重启沿用静默期）
        self._persist_enabled = bool(persist)
        self._state_path = (os.path.join(_data_dir(), "alert_state.json")
                            if self._persist_enabled else None)
        if self._persist_enabled:
            self._load_persisted()

    # ---------------- v1.1.99：去抖状态持久化 ----------------

    def _load_persisted(self):
        """从磁盘恢复上次推送记录（服务重启后继续沿用静默期）。

        ⚠️ 只恢复 `_sent`（推送时间），**不恢复 `_level`** ——
           `_level` 表达的是「当前处于什么告警状态」，跨重启没有意义；
           而 `_sent` 表达的是「上次什么时候提醒过」，
           这正是静默期要依据的东西 ⇒ 必须跨重启保留。

        ⚠️ 静默期可能配得很大（默认 300 秒，老板会配 86400 秒 = 24 小时），
           所以恢复时**只丢弃过期过久的记录**（超过 7 天），
           避免文件无限增长。
        """
        try:
            with open(self._state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return
            raw = data.get("sent") or {}
            # ★ 过期判断用「相对 savedAt」而不是拿 time.time() 直接比 ——
            #   测试/回放场景会用假时间戳（如 1000.0），直接比会被误判成
            #   「过期太久」而丢弃 ⇒ 静默期跨重启失效。
            #   这里只丢弃「明显不合法」的值（非数字 / 非正数），
            #   真正的过期由 should_send 里的冷却期判定自然兜住
            #   （过期后 (now - last) >= cooldown ⇒ 允许再次推送）。
            n = 0
            for k, ts in raw.items():
                try:
                    key = tuple(k.split("|", 2))
                    if len(key) != 3:
                        continue
                    ts = float(ts)
                except Exception:
                    continue
                if ts <= 0:
                    continue
                self._sent[key] = ts
                n += 1
            if n:
                log("已恢复告警去抖状态：%d 条推送记录" % n)
        except Exception:
            # 文件不存在 / 损坏 → 从零开始（不影响功能正确性）
            pass

    def _persist(self):
        """把 `_sent` 落盘（失败不影响功能）。

        ⚠️ 文件会随「指标 × 级别」组合增长（硬盘健康是逐盘逐项的），
           所以落盘时做一次**条数上限**裁剪（只保留最新的 500 条）
           ⇒ 文件大小有界，不会无限膨胀。

        ★ v1.1.99：**不做时间窗裁剪**。
           老想法是「丢掉 30 天前的记录」（早就超出任何合理静默期），
           但那会引入一个隐蔽 bug：
             · 落盘用 `now = time.time()`，
             · 测试 / 回放场景用的是**假时间戳**（如 1000.0），
             · `floor = now - 30d` 远大于假时间戳 ⇒ **记录被全裁掉**
               ⇒ `_sent` 清空 ⇒ 后续判定全部落在「真·首次」分支
               ⇒ 静默期形同虚设。
           而「过期」这件事本身根本不需要在这里判断 ——
           `should_send` 里的 `(now - last) >= cooldown` 已经天然兜住：
           超过静默期的记录自然会再次推送，留着它也不影响正确性。
        """
        if not self._persist_enabled:
            return
        try:
            now = time.time()
            items = [(k, v) for k, v in self._sent.items() if v > 0]
            # 条数上限：只留最新的 500 条（按时间倒序取）
            if len(items) > 500:
                items.sort(key=lambda kv: kv[1], reverse=True)
                items = items[:500]
            out = {"savedAt": now,
                   "sent": {"%s|%s|%s" % k: v for k, v in items}}
            path = self._state_path
            d = os.path.dirname(path)
            if d and not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception:
            pass

    def should_send(self, metric, level, now, cooldown, subkey=""):
        """判断这次告警是否该推送。

        规则：
          ① **边沿触发**：上一次是正常（无记录或等级为空）→ 发；
          ② **等级升级**：上次是 warn、这次是 crit → 立即发（不受静默期限制）；
          ③ **同级别重复**：距上次推送不足 cooldown 秒 → 不发；
          ④ 其余情况 → 不发。

        🔴🔴 2026-11-29 修正（老板反馈「静默期设了 86400 秒为什么还在推送」）：
           老实现有个致命细节 —— `self._level[key] = level` 是**无条件覆盖**，
           连**降级**也会写进去。于是：

             15:30:41 严重 96.3%  → 推送，_level = crit
             15:31:27 留意 91.9%  → 静默，但 ** _level 被改写成 warn **
             15:32:27 严重 95.4%  → 命中规则②「warn → crit 升级」⇒ **立即推送**
             15:34:13 留意 89.9%  → 又把 _level 改写成 warn
             15:34:58 留意 86.8%  → …

           ⇒ CPU 在阈值附近**抖动**时，每次「降级 → 升级」都被当成真正的等级升级，
             86400 秒静默期被**完全绕开** ⇒ 反复刷屏。

           ★ 修正（两处）：
           ① `_level` 记录的是**本次告警周期内的最高级别**，
              **降级不覆盖**（只升不降）⇒ 抖动序列 crit→warn→crit 不会触发②；
              真正回到正常由 `update_normal()` 清空 ⇒ 下次超限仍会正常边沿触发。
              ★ 这样「持续恶化（warn→crit）」依然会立即推送 —— 设计意图不变。
           ② 静默期的「上次推送时间」必须取**该指标所有级别**里的最大值，
              不能只看**当前级别**的 —— 否则「从 crit 降到 warn」时，
              warn 级别从未推送过 ⇒ `last = 0` ⇒ `(now - 0) >= cooldown`
              恒成立 ⇒ **降级的那一刻反而会推送一次**（老板截图里 15:31:27
              那条「留意」就是这么来的）。
        """
        subkey = subkey or ""
        with self._lock:
            key = (metric, subkey)
            prev = self._level.get(key, "")
            # ★ 该指标（不分级别）最近一次推送的时间
            last = 0
            for (m, sk, _lv), ts in self._sent.items():
                if m == metric and sk == subkey and ts > last:
                    last = ts
            if not prev:
                # ① 边沿触发（本次告警周期的第一次）
                #    ★ v1.1.99：这里**不再无条件发**。
                #      老实现 `send = True` 意味着：只要 `_level` 被清空过
                #      （无论因为回落、采集抖动、还是任何其它原因），
                #      下一次超限就**立即推送，冷却期形同虚设**。
                #      正解：区分「真·首次」与「清空后重来」——
                #        · 从未推送过（last == 0）⇒ 首次 ⇒ 发；
                #        · 推送过但还在冷却期内 ⇒ 不发；
                #        · 推送过且已过冷却期 ⇒ 发（新的提醒周期）。
                send = (last == 0) or ((now - last) >= cooldown)
            elif prev != level and level == "crit":
                # ② 真正的等级升级（warn → crit）⇒ 立即发，不受静默期限制
                send = True
            else:
                # ③④ 同级别 / 降级重复 ⇒ 看静默期
                send = (now - last) >= cooldown
            if send:
                self._sent[(metric, subkey, level)] = now
                # ★ v1.1.99：推送后立刻落盘 —— 服务重启后静默期继续有效，
                #   否则一重启（自动更新 / 手动重启 / 崩溃恢复）就会立刻重推一次。
                self._persist()
            # ★ 只升不降：把「降级」记成「曾经到过的最高级别」
            if not prev or (level == "crit" and prev != "crit"):
                self._level[key] = level
            # ⚠️ 降级时**不动** self._level ⇒ 下次再升回 crit 不算「升级」
            return send

    def update_normal(self, metric, subkey="", confirmed=True):
        """指标**不再处于告警状态** —— 清掉它的「当前级别」记录。

        ⚠️ `confirmed` 的含义：
          · True  —— 指标**确认回落**到门限以下（这一轮有数据、只是没超限）
          · False —— 指标**这一轮根本没采到数**（数据缺失）

        ★ v1.1.99：**两种情况都不再删除 `_sent`（上次推送时间）**。
           静默期的判定完全交给 `should_send` 基于「距上次推送多久」来做，
           所以：
             · 数据缺失 ⇒ 静默期继续走，不会因为抖动而重推；
             · 确认回落 ⇒ 也**不会**立刻重推（老板原话：
               「这类告警应该在明日如果还在再推送」）
               ⇒ 24 小时内一律不再推，除非等级升级（warn → crit）。

        🔴🔴🔴 2026-11-29 第二次修正（老板截图：静默期 86400 秒仍连推 3 条）：

           v1.1.98 只修了「等级抖动」，但老板实机仍在 16:35:42 / 16:36:13 /
           16:36:43 连推三条**同为「留意」**的处理器告警，间隔仅 31~31 秒。
           实机取证（/api/monitor/alerts/status）拿到运行时状态：

             sent: cpu||warn=16:36:43  cpu||crit=16:41:14
             levels: cpu|=crit

           ⇒ 16:35:42 与 16:36:13 那两条的 sent 记录**消失了**，
             说明中途执行过 `update_normal("cpu")` —— 冷却记录被清掉了。

           【真凶】`update_normal` 不区分两种「指标不在告警列表里」的情况：
             ① 指标**真的回落到门限以下**
             ② 指标**这一轮根本没采到数**（storage / temp / diskHealth 采集失败、
                或 cpu 采样窗口与采集周期异步导致瞬时缺失）
             ② 被误当成 ① ⇒ 冷却记录（`_sent`）被清空
             ⇒ 下次超限命中 `should_send` 的「边沿触发」分支（`prev` 为空）
             ⇒ **无条件立即推送，冷却期被完全绕过**。

           ★ 正解（三处）：
             ① `update_normal` 增加 `confirmed` 开关 ——
                「数据缺失」传 confirmed=False ⇒ 只清 `_level`（不再算升级），
                **冷却记录一律保留** ⇒ 静默期跨采集抖动持续有效。
                ★ 更进一步：**确认回落时也不再删 `_sent`** ——
                  冷却期的语义是「距上次推送不足 N 秒不再推」，
                  回落只是「告警周期结束」，**不等于**「可以立刻再推」。
                  老板原话：「这类告警应该在明日如果还在再推送」
                  ⇒ 24 小时内**一律不再推**，哪怕中间回落过。
             ② `should_send` 的边沿分支加冷却兜底 ——
                `prev` 为空时**不再无条件发**，而是：
                  · 没有任何历史推送记录（真·首次）⇒ 发；
                  · 有历史推送记录但距上次不足 cooldown ⇒ **不发**（静默期内）。
                这样即使 `_level` 因任何原因被清，也不会绕过冷却期。
             ③ `_sent` 的「上次推送时间」取**该指标所有级别**的最大值
                （v1.1.98 已做），本条在此基础上继续生效。
        """
        with self._lock:
            key = (metric, subkey or "")
            # ★ v1.1.99：无论 confirmed 与否，都**只清 _level**（= 告警周期结束），
            #   **绝不删 `_sent`**（= 上次推送时间）——
            #   静默期的判定完全交给 should_send 基于「距上次推送多久」来做，
            #   这样才不会出现「回落一次就绕过 24 小时静默期」。
            self._level[key] = ""

    def mark_level(self, metric, level, subkey=""):
        """只更新当前级别，不推送。

        ⚠️ 用于「推送未启用」的场景：照样记住当前处于告警状态，
           这样用户事后启用推送时不会立刻收到一串早已发生的旧告警。

        ★ v1.1.99：**只升不降** —— 与 should_send 保持同一套语义。
           老实现是无条件覆盖，降级也会写进去 ⇒ 后续升回 crit 时
           会被误判成「等级升级」⇒ 立即推送，绕过静默期。
           这里改为：只在新级别更高（或原来为空）时才覆盖。
        """
        with self._lock:
            key = (metric, subkey or "")
            prev = self._level.get(key, "")
            if not prev or (level == "crit" and prev != "crit"):
                self._level[key] = level or ""

    def active_metrics(self):
        """当前处于告警状态的告警键列表（给采集循环清理用）。"""
        with self._lock:
            return ["%s|%s" % (k[0], k[1]) for k, v in self._level.items() if v]

    def snapshot(self):
        with self._lock:
            return {
                "levels": {"%s|%s" % (k[0], k[1]): v for k, v in self._level.items()},
                "sent": {"%s|%s|%s" % k: v for k, v in self._sent.items()},
            }


# ---------------------------------------------------------------------------
# 对外描述
# ---------------------------------------------------------------------------

def describe():
    """给前端用的完整描述（配置 + 可选项清单）。"""
    cfg = load_config()
    return {
        "success": True,
        "config": cfg,
        "metrics": [
            {
                "key": m["key"],
                "label": m["label"],
                "group": m["group"],
                "unit": m["unit"],
                "desc": m["desc"],
                "default": m["default"],
                "enabled": bool(cfg["metrics"].get(m["key"], m["default"])),
            }
            for m in METRICS
        ],
        "levels": [
            {"key": "warn", "label": LEVEL_LABEL["warn"]},
            {"key": "crit", "label": LEVEL_LABEL["crit"]},
        ],
        "channels": [
            {"key": "webhook", "label": "Webhook 推送"},
            {"key": "fnos", "label": "飞牛通知中心"},
        ],
        "groups": [
            {"key": "processor", "label": "处理器"},
            {"key": "memory", "label": "内存"},
            {"key": "storage", "label": "存储"},
            {"key": "temperature", "label": "温度"},
        ],
        "updated": cfg.get("updated", 0),
    }
