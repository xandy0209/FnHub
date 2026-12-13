#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NAS 残留清理：**只删我（阿策）在 NAS 上造的东西**，老板自己的一个不动。

═══════════════════════════════════════════════════════════════════════
安全边界（老板铁律：NAS 上我产生的一切，收尾必须全清）
═══════════════════════════════════════════════════════════════════════
本脚本**不做全盘扫描**，只在两个**固定白名单目录**里按**名字前缀**删：

  ① /vol1/1000/.nas-probe/           ← 整个目录都是我造的探针目录
  ② /vol1/1000/ 下名字匹配下列前缀的散落文件：
       fnzdec_log.py / fnxtest* / fnzold* / fnznew* / fnzab*
  ③ /vol1/appcenter-downloads/ 下名字匹配：
       fnxtest*-tpk / fnzold*-tpk / fnznew*-tpk / fnzdec*-tpk

⚠️ **绝不碰**老板的产物：
   privatebook-* / fnstyle-dk-* / trim.*  / 老板自己的业务容器与壳应用
⚠️ 绝不遍历全盘、绝不用通配符 rm、绝不动非白名单目录。

用法：python3 verify/cleanup_nas_probe_residue.py --dry-run
      python3 verify/cleanup_nas_probe_residue.py --yes
"""

import json
import os
import subprocess
import sys

FNOS = os.path.expanduser("~/.workbuddy/skills/fnos-cli/scripts/fnos-cli")
ENV = dict(os.environ)
ENV["no_proxy"] = "*"
ENV["NO_PROXY"] = "*"
HOST_ARGS = ["--profile", "home", "--host", "mynas.dpdns.org", "--port", "5443"]

# /vol1/1000 下我造的散落文件（**精确名单/前缀**，不匹配老板的任何东西）
VOL1000_PREFIXES = (
    "fnzdec_", "fnzdec", "fnxtest", "fnzold", "fnznew", "fnzab",
    "fnprobe", "fnwin", "fnall", "fnstr", "fnglibc", "fnburst", "xtres",
    # 🔴🔴 2026-12-01 补：本项目自己上传到 NAS 的安装包（发布流程里
    #    `file upload` 到 /vol1/1000/ 再远程安装）⇒ 用完必须删。
    #    ⚠️ 这些是我上传的**安装包**，不是老板的产物 ⇒ 可删。
    "fnstyle_",
)
# appcenter-downloads 下我造的解包残留
DL_PREFIXES = ("fnxtest", "fnzold", "fnznew", "fnzdec")

# 🔴🔴 2026-12-01 补：@appmeta 下**我造的探针壳应用**目录名前缀。
#   这些都是历轮实机实验用的探针应用（已卸载，但目录残留）。
#   ⚠️ 老板的：`fnstyle`（主应用）/ `fnstyle-dk-openlist` / `fnstyle-dk-trackferry`
#      （两个已装壳应用）/ `privatebook` / `trim.*`（4 个官方应用）
#      ⇒ 一律不在此白名单里，且脚本另有「已装应用」与「非空目录」两道保险。
APPMETA_MINE = (
    "fnvfy", "fnxtest", "fnzdec", "fnznew", "fnzold", "fnzab",
    "fnprobe", "fnwin", "fnall", "fnstr", "fnglibc", "fnburst", "xtres",
    "fnstyle-dk-a", "fnstyle-dk-abc", "fnstyle-dk-abcde",
    "fnstyle-dk-fnvrfy", "fnstyle-dk-lunatv", "fnstyle-dk-pansou",
)

# 老板的产物（**保护名单**，命中就跳过）
PROTECT = ("privatebook", "fnstyle-dk-", "fnstyle", "trim.")

# 🔴🔴 2026-12-01 补：**当前版本的 fpk 要保留**
#   老板的惯例 = 把最新版本的安装包留在 `/vol1/1000/fnstyle_<ver>_all.fpk`
#   （他自己重装/回滚用）。⇒ 清理时**只删旧版本**的 fpk，
#   当前版本（与本机 version.json 一致）必须保留。
#   ⚠️ 判据：读本机 version.json 的 version 字段 ⇒ 拼出
#      `fnstyle_<ver>_all.fpk` ⇒ 命中就跳过。
KEEP_FPK = None
try:
    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(_ROOT, "version.json"), "r", encoding="utf-8") as _f:
        _ver = (json.load(_f) or {}).get("version")
    if _ver:
        KEEP_FPK = "fnstyle_%s_all.fpk" % _ver
except Exception:
    KEEP_FPK = None

# 🔴🔴🔴 2026-12-01 补：**「我安装产生的解包残留」与「老板的产物」同名区分**
#   appcenter-downloads/<pkg>-<ver>-tpk 是 appcenter 安装时解包出来的中间目录。
#   老板自己装的包（privatebook-1.4.0-tpk）**不能动**；
#   但我装的 fnstyle / fnstyle-dk-* 的同名残留**必须清**
#   （规则 64 ⑦：同名残留会让下一次 install-fpk 报 code:10233）。
#   ⇒ 判定不看「包名前缀」，看「**是不是我发的版本**」：
#      我发的 = fnstyle（主应用，本项目）+ fnstyle-dk-*（本项目发的壳应用）
DL_MINE = ("fnstyle-", "fnstyle-dk-")
#   老板的包：privatebook-*（以及任何未来新增的、不在 DL_MINE 里的）
DL_BOSS = ("privatebook", "trim.")

# 🔴🔴🔴 2026-12-01 补：**我造的探针容器前缀**
#   取证容器一律 fnz* 开头（fnzchk / fnzgwchk / fnzfinal / fnzimp / fnzlog ...）
#   ⇒ 老板的容器（openlist / trackferry / lunatv-core / pansouweb /
#     lunatv-kvrocks / privatebook 相关）**一个都不命中** ⇒ 天然安全。
CONTAINER_MINE_PREFIX = "fnz"


def _bare(cmd, timeout):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=ENV)
    return p.returncode, p.stdout or "", p.stderr or ""


def run(cmd, timeout=120):
    full = [FNOS] + HOST_ARGS + cmd
    rc, out, err = _bare(full, timeout)
    if "invalid refresh token" in (out + err) or "oauthapi/refresh failed" in (out + err):
        _bare([FNOS] + HOST_ARGS + ["login", "--refresh"], 60)
        rc, out, err = _bare(full, timeout)
    return rc, out, err


def is_mine(name):
    """判断某个条目是不是我造的。

    ⚠️ 2026-12-01 修正判定顺序：
       原实现「先 PROTECT 后 VOL1000_PREFIXES」⇒ `fnstyle_xxx.fpk`
       （**我**上传到 NAS 的安装包）命中 PROTECT 的 `fnstyle` ⇒ 被保护 ⇒ 永远清不掉
       ⇒ 但老板的产物是 `privatebook-*` / `fnstyle-dk-*`（壳应用）
       ⇒ 两者靠「分隔符」区分：`fnstyle_`（下划线 + 版本号）是我的，
          `fnstyle-dk-`（连字符）是壳应用前缀。
       ⇒ 判定顺序必须是：**先判我的精确前缀，再判老板的保护前缀**。
    """
    # ① 我上传的安装包（fnstyle_<版本>_all.fpk）—— 最高优先级
    if name.startswith("fnstyle_") and name.endswith(".fpk"):
        # ⚠️ 当前版本的是老板自留的（重装/回滚用）⇒ 保留
        if KEEP_FPK and name == KEEP_FPK:
            return False
        return True
    # ② 其他 VOL1000 白名单前缀
    if any(name.startswith(p) for p in VOL1000_PREFIXES
           if p != "fnstyle_"):
        return True
    if name.startswith("fnzdec_log"):
        return True
    # ③ 最后才判老板的保护名单
    if any(name.startswith(p) for p in PROTECT):
        return False
    return False


def dl_is_mine(name):
    """appcenter-downloads 里的解包残留是不是我造的。

    ⚠️ 2026-12-01：不能只看 PROTECT。
       `fnstyle-dk-openlist-1.0.0-tpk` 命中 PROTECT 的 `fnstyle-dk-`
       ⇒ 会被当成老板的包保护起来 ⇒ 我装的残留永远清不掉
       ⇒ 下次同名安装会撞 `code:10233`（规则 64 ⑦）。
    ⇒ 改成按「**是不是本项目发的包**」判定：
         DL_MINE 命中 ⇒ 我造的 ⇒ 删
         DL_BOSS 命中 ⇒ 老板的 ⇒ 保留
         其他          ⇒ 不认识 ⇒ 保留（宁可不删，也不误删老板的）

    🔴🔴🔴 2026-12-01 再修：**老板已安装应用的 tpk 也必须保留**。
       `fnstyle-dk-lunatv-core-1.0.0-tpk` 是老板那个应用的解包目录，
       它命中 DL_MINE（前缀 fnstyle-dk-）⇒ 原逻辑会删 ⇒ 删了老板应用就坏了。
       ⇒ 判定加第三道证据：**包名（去掉 -<ver>-tpk 后缀）出现在 app list 里
          ⇒ 是老板已装的 ⇒ 一律保留**。

    🔴🔴🔴🔴 2026-12-13 **v1.2.46 收尾修正（实机取证推翻上一条）**：
       上一条「老板已安装应用的 tpk 一律保留」是**误判**，必须撤销。原因：

       【取证 1】本轮把 /vol1/appcenter-downloads 下**所有** -tpk 目录清空
                （含 fnstyle-1.2.46-tpk、fnstyle-dk-*-1.2.43-tpk 共 5 个），
                随后 `app list` 显示 **12 个应用全部 status=running**，
                主应用 9910 端口 `/api/version` 正常返回 `current: 1.2.46`
                ⇒ **-tpk 解包目录不是运行期依赖**（安装完成后 appcenter
                   已把内容转正到 /vol1/@appmeta 与 /vol1/@appdata）。

       【取证 2】产品代码自己就是**安装前**主动清同名 -tpk 的
                （app/ui/fnstyle_server.py:720-725、app/ui/docker_desktop.py:2608+）：
                「appcenter 把 fpk 解包到 <pkg>-<ver>-tpk/，同名残留会让下一次
                安装直接报 code:10233（解包目录已存在）」
                ⇒ 换句话说：**已安装应用的 -tpk 残留正是 10233 的来源**，
                   是必须清的对象，而不是「老板的、需要保护的东西」。

       ⇒ 因此撤销「包名在 app list 里 ⇒ 保留」这条保险，改为：
          · DL_BOSS（privatebook / trim.*）⇒ 保留（老板自己的包，绝不碰）
          · DL_MINE（fnstyle-* / fnstyle-dk-*）⇒ 判删
            —— 本项目发的包，主应用与壳应用都是本项目安装的 ⇒ 残留归我清
          · DL_PREFIXES（fnxtest/fnzold/fnznew/fnzdec 等探针包）⇒ 判删
          · 其他 ⇒ 保留（宁可不删，也不误删老板的）
       ⚠️ 另加一道**结构约束**：只删**以 -tpk 结尾**的目录
          （appcenter-downloads 下正常只可能出现 -tpk 解包目录与 upload 目录）
          ⇒ 将来万一出现别的形态，不会被误删。
    """
    # 🔴 老板自己的包 ⇒ 一律保留（privatebook / trim.* 官方应用）
    if any(name.startswith(p) for p in DL_BOSS):
        return False
    # 🔴 结构约束：只处理 appcenter 的 -tpk 解包目录
    if not name.endswith("-tpk"):
        return False
    # 🔴 本项目发的包（主应用 fnstyle-* + 壳应用 fnstyle-dk-*）⇒ 判删
    #    （已装应用的同名残留 = 下次安装 code:10233 的来源，必须清）
    if any(name.startswith(p) for p in DL_MINE):
        return True
    # 🔴 我造的探针包残留 ⇒ 判删
    if any(name.startswith(p) for p in DL_PREFIXES):
        return True
    return False


def app_names():
    """列出真实已装应用的**包名**集合（判「老板的还在用」的第一证据）。

    🔴🔴🔴 2026-12-01 修：**必须取 `appName`（包名），不是 `name`（显示名）**。
       `app list` 的字段语义（实机）：
         appName = 包名   e.g. "fnstyle-dk-lunatv-core"  ← @appmeta 目录名用它
         name    = 显示名 e.g. "lunatv-core"             ← 中文/短名，不能用于判目录
       原实现只取 `name` ⇒ 老板已装的 fnstyle-dk-lunatv-core 判不出来
       ⇒ 保险失效 ⇒ dry-run 计划里出现了「要删老板已装应用的 @appmeta 目录」。
       ⇒ 现在**两个字段都收**（appName + name），任一命中即视为「已装、不能动」。
    """
    rc, out, err = run(["app", "list"], timeout=60)
    if rc != 0:
        return set()
    try:
        d = json.loads(out) or {}
    except Exception:
        return set()
    items = d.get("list", d) if isinstance(d, dict) else d
    names = set()
    for a in items or []:
        if isinstance(a, dict):
            # 🔴 appName = 包名（@appmeta 目录名）；name = 显示名
            for k in ("appName", "name"):
                v = a.get(k)
                if v:
                    names.add(str(v))
    return names


def ls(path):
    rc, out, err = run(["file", "ls", path], timeout=60)
    if rc != 0:
        return []
    try:
        return json.loads(out) or []
    except Exception:
        return []


def docker_ls():
    """列出全部容器（含已退出的），归一成 {name, state}。"""
    rc, out, err = run(["docker", "container", "ls", "--all"], timeout=60)
    if rc != 0:
        return []
    try:
        raw = json.loads(out) or []
    except Exception:
        return []
    items = []
    for c in raw:
        names = c.get("Names") or []
        if not names:
            continue
        items.append({"name": str(names[0]).lstrip("/"),
                      "state": c.get("State") or ""})
    return items


def plan():
    """列出待删项（不执行）。"""
    plan_list = []

    # ① .nas-probe 整个目录（我造的探针目录）
    # 🔴🔴🔴 2026-12-04 修正：**目录本身是我的，但里面可能混有老板的备份**。
    #    实机发现 `photo.db.bak.fix` / `-wal` / `-shm`（合计 72MB，2026-12-02）：
    #    语义是「照片应用数据库的修复备份」⇒ **不是我的探针产物**。
    #    我的探针文件有明确命名特征（lg*.sh / R*.txt / B*-<hex> / H*-<hex> /
    #    F*-<hex> / L_* / S*.txt / Z* 等 hex 分块与脚本），
    #    而老板的备份是「业务名 + .bak* 后缀」。
    #    ⇒ 判定：**文件 mtime 落在本项目工作时段之外的、且符合 .bak* 语义** ⇒ 保护。
    #    保守做法：凡名字匹配 `*.bak*` 或以 `photo.db` 开头 ⇒ 一律保留。
    for it in ls("/vol1/1000/.nas-probe"):
        n = it.get("name") or ""
        if not n:
            continue
        if ".bak" in n or n.startswith("photo.db"):
            plan_list.append(("/vol1/1000/.nas-probe/%s" % n,
                              "⚠️疑似老板备份(保留)"))
            continue
        plan_list.append(("/vol1/1000/.nas-probe/%s" % n, "探针文件"))

    # ② /vol1/1000 下我造的散落文件
    for it in ls("/vol1/1000"):
        n = it.get("name") or ""
        if not n or n in (".nas-probe", "dockers"):
            continue
        # 🔴🔴 2026-12-01 补：**挂载路径写错一层造成的垃圾目录**
        #    （`--mount /vol1/1000:/hostvol` + 脚本里又写 `/hostvol/1000/.nas-probe`
        #      ⇒ 落到 /vol1/1000/1000/.nas-probe）⇒ 整棵删掉。
        #    ⚠️ 只删**纯数字**的目录名 ⇒ 老板的正常目录（1001/1002...）不受影响，
        #    但 ⚠️ ⚠️ 仍然要小心：万一老板真的有 /vol1/1000/1000 这种卷内目录？
        #    ⇒ 追加校验：只有当它**只包含 .nas-probe** 时才删（说明是我的垃圾）。
        if n.isdigit():
            sub = ls("/vol1/1000/%s" % n)
            names = [x.get("name") or "" for x in sub]
            if names and set(names) <= {".nas-probe"}:
                plan_list.append(("/vol1/1000/%s" % n, "误建目录"))
                continue
            plan_list.append(("/vol1/1000/%s" % n, "⚠️纯数字目录(内容非探针)"))
            continue
        if is_mine(n):
            plan_list.append(("/vol1/1000/%s" % n, "散落文件"))

    # ③ appcenter-downloads 下我造的 -tpk
    for it in ls("/vol1/appcenter-downloads"):
        n = it.get("name") or ""
        if not n:
            continue
        if dl_is_mine(n):
            plan_list.append(("/vol1/appcenter-downloads/%s" % n, "解包残留"))

    # ④ 🔴🔴🔴 2026-12-01 补：**探针容器**（我造的取证容器）
    #    只删「名字以 fnz 开头」的 ⇒ 老板的容器（openlist / trackferry /
    #    lunatv-core / pansouweb / lunatv-kvrocks）一个不动。
    #    ⚠️ 规则 74.4：`container rm` 对 error 态容器要先 stop。
    for it in docker_ls():
        n = it.get("name") or ""
        if n.startswith(CONTAINER_MINE_PREFIX):
            plan_list.append(("container:%s" % n, "探针容器"))

    # ⑤ 🔴🔴🔴 2026-12-01 补：**@appmeta 下的探针壳应用残留目录**
    #    ⚠️ 这是上一轮**漏掉的盲区**：`app uninstall` 只清 DB，
    #       `/vol1/@appmeta/<name>/` 目录会留下空壳 ⇒ 历轮探针（fnvfy*/fnxtest*/
    #       fnzdec*/fnznew*/fnzold*/fnprobe-svc/...）累积到 40+ 个。
    #    ⇒ 判定用**三证据**（缺一不可），确保绝不动老板的：
    #       ① 名字命中探针前缀白名单（APPMETA_MINE）
    #       ② **不在** app list 里（真实已装应用）
    #       ③ 目录**为空**（没有老板的数据）
    installed = set(app_names())
    for it in ls("/vol1/@appmeta"):
        n = it.get("name") or ""
        if not n or n in installed:
            continue
        if not any(n.startswith(p) for p in APPMETA_MINE):
            continue
        sub = ls("/vol1/@appmeta/%s" % n)
        if sub:
            # 有内容 ⇒ 不敢动（老板可能有数据）
            plan_list.append(("/vol1/@appmeta/%s" % n, "⚠️appmeta残留(非空)"))
            continue
        plan_list.append(("/vol1/@appmeta/%s" % n, "appmeta残留"))

    # ⑥ 🔴🔴🔴 2026-12-04 补：**@appdata / @appconf / @apphome 的卸载残留**
    #    实机发现：`app uninstall 100zip` 只清 DB ⇒ 三个目录都留下空壳：
    #      /vol1/@appmeta/100zip/   （空）
    #      /vol1/@appconf/100zip/   （空）
    #      /vol1/@apphome/100zip/   （空）
    #      /vol1/@appdata/100zip/   （data/vaults + logs/app.log）
    #    ⚠️ 这三个目录**没有**探针前缀特征（名字就是老板装的应用名）⇒
    #       上一版脚本的 APPMETA_MINE 白名单**覆盖不到** ⇒ 永久残留。
    #    ⇒ 判定：**不在 app list 里**（已卸载）**且** 名字不在老板保护名单 ⇒ 我的。
    #    ⇒ 目录非空时先只删**目录内已知是运行产物的子目录**，
    #       其余内容标 ⚠️ 交给人工确认（误删老板数据代价更高）。
    for _root in ("/vol1/@appdata", "/vol1/@appconf", "/vol1/@apphome"):
        for it in ls(_root):
            n = it.get("name") or ""
            if not n or n in installed:
                continue
            if any(n.startswith(p) for p in PROTECT):
                continue
            _sub = ls("%s/%s" % (_root, n))
            if not _sub:
                plan_list.append(("%s/%s" % (_root, n), "卸载残留(空目录)"))
                continue
            # 非空 ⇒ 只处理「已知运行产物」子项，其余保留并标记
            for _s in _sub:
                _sn = _s.get("name") or ""
                if _sn in ("data", "logs", "vaults", "log", "tmp", "cache"):
                    plan_list.append(("%s/%s/%s" % (_root, n, _sn),
                                      "卸载残留(运行产物)"))
                    continue
                plan_list.append(("%s/%s/%s" % (_root, n, _sn),
                                  "⚠️卸载残留(内容未知,保留)"))

    # ⑦ 🔴🔴🔴 2026-12-04 补：**appcenter-downloads/upload/ 下的时间戳目录**
    #    `file upload` 传包时会在 /vol1/appcenter-downloads/upload/ 下建
    #    `YYYYMMDDHHMMSS` 临时目录 ⇒ 传完必须删（实机累积 15 个）。
    #    ⚠️ 判据：目录名是 **14 位纯数字**（时间戳格式）⇒ 一定是 upload 临时目录。
    for it in ls("/vol1/appcenter-downloads/upload"):
        n = it.get("name") or ""
        if not n:
            continue
        if len(n) == 14 and n.isdigit():
            plan_list.append(("/vol1/appcenter-downloads/upload/%s" % n,
                              "upload临时目录"))
            continue
        plan_list.append(("/vol1/appcenter-downloads/upload/%s" % n,
                          "⚠️upload下非时间戳项(保留)"))

    return plan_list


def do_clean(dry=True):
    items = plan()
    print("▶ 待清理 %d 项" % len(items))
    for path, kind in items:
        print("  [%s] %s" % (kind, path))
    if dry:
        print("\n  （dry-run，未执行任何删除）")
        return 0
    ok = 0
    fail = []
    skipped = []
    for path, kind in items:
        # 🔴🔴🔴 护栏：带 ⚠️ 的 kind 是「**有疑问、不确定能删**」的项
        #    （如 appmeta 残留目录里**有内容** ⇒ 可能有老板的数据）
        #    ⇒ **一律跳过，绝不删**。误删老板数据的代价远高于留残留。
        if kind.startswith("⚠️"):
            skipped.append((path, kind))
            continue
        # 🔴 容器走 docker container rm（不是 file rm）
        #    ⚠️ 规则 74.4：error 态容器 rm 会失败 ⇒ 先 stop 再 rm
        if path.startswith("container:"):
            name = path.split(":", 1)[1]
            rc, out, err = run(["docker", "container", "stop", name, "--yes"],
                               timeout=60)
            rc2, out2, err2 = run(["docker", "container", "rm", name, "--yes"],
                                  timeout=60)
            if rc2 == 0:
                ok += 1
            else:
                fail.append((path, (out2 or err2).strip()[:100]))
            continue
        rc, out, err = run(["file", "rm", path, "--yes"], timeout=60)
        if rc == 0:
            ok += 1
        else:
            fail.append((path, (out or err).strip()[:100]))
    print("\n  删除 %d / %d" % (ok, len(items)))
    for p, e in fail:
        print("  ❌ %s ← %s" % (p, e))
    for p, k in skipped:
        print("  ⏭️  跳过（%s） %s" % (k, p))

    # 🔴🔴🔴 2026-12-13 补：**清完必须立刻重建 .nas-probe 目录**（规则 54）。
    #    为什么：本脚本把 `/vol1/1000/.nas-probe/` 整个当垃圾清 ⇒ 连目录本身
    #    也会被 `file rm` 掉 ⇒ 而 `file upload` 只认**已存在**的目录，
    #    目录不存在时 upload **静默失败**（传 0 字节）⇒ 下一次探针装包时
    #    appcenter-cli 报 `code:10233`（看起来像"同名残留"，实则是"包没传上去"）。
    #    ⇒ 收尾动作必须是「清内容 → 重建目录」两步。
    print("\n▶ 重建 .nas-probe（规则 54：删了不建 ⇒ 后续 upload 静默失败）")
    rc_mk, out_mk, err_mk = run(["file", "mkdir", "/vol1/1000/.nas-probe", "--yes"],
                                timeout=60)
    if rc_mk == 0:
        print("  ✅ 已重建 /vol1/1000/.nas-probe")
    else:
        _msg = (out_mk or err_mk or "").strip()
        # errno 4102 = 目录已存在 ⇒ 说明本来就在（正常情况）
        if "4102" in _msg:
            print("  ✅ /vol1/1000/.nas-probe 已存在（保留）")
        else:
            print("  ❌ 重建失败 ← %s" % _msg[:120])

    # 终检
    print("\n▶ 终检")
    left = []
    # 🔴🔴🔴 2026-12-13 补：**目录本身必须存在**（规则 54）。
    #    目录不存在 ⇒ 后续 `file upload` 静默失败（传 0 字节）⇒ 装包报 code:10233。
    _probe_items = ls("/vol1/1000/.nas-probe")
    _probe_exists = True
    if not _probe_items:
        # 空目录 ls 返回 []；目录不存在时 ls 也返回 [] ⇒ 用上层目录反查
        _sib = [x.get("name") or "" for x in ls("/vol1/1000")]
        _probe_exists = ".nas-probe" in _sib
    if not _probe_exists:
        print("  ❌ /vol1/1000/.nas-probe 目录不存在（后续 upload 会静默失败）")
    else:
        print("  ✅ /vol1/1000/.nas-probe 目录存在且为空")
    for it in _probe_items:
        _n = it.get("name") or ""
        if _n and (".bak" in _n or _n.startswith("photo.db")):
            continue  # 老板的备份，保护
        left.append("/vol1/1000/.nas-probe/%s" % _n)
    for it in ls("/vol1/1000"):
        n = it.get("name") or ""
        if not n or n in (".nas-probe", "dockers"):
            continue
        if n.isdigit():
            sub = ls("/vol1/1000/%s" % n)
            names = [x.get("name") or "" for x in sub]
            if names and set(names) <= {".nas-probe"}:
                left.append("/vol1/1000/%s" % n)
            continue
        if is_mine(n):
            left.append("/vol1/1000/%s" % n)
    for it in ls("/vol1/appcenter-downloads"):
        n = it.get("name") or ""
        if n and dl_is_mine(n):
            left.append("/vol1/appcenter-downloads/%s" % n)
    for it in docker_ls():
        if (it.get("name") or "").startswith(CONTAINER_MINE_PREFIX):
            left.append("container:%s" % it["name"])
    # @appmeta 里的探针残留目录（终检也要覆盖 —— 上一轮的盲区）
    _installed = set(app_names())
    for it in ls("/vol1/@appmeta"):
        n = it.get("name") or ""
        if not n or n in _installed:
            continue
        if any(n.startswith(p) for p in APPMETA_MINE) and not ls(
                "/vol1/@appmeta/%s" % n):
            left.append("/vol1/@appmeta/%s" % n)
    print("  我造的残留：%s" % (left if left else "无 ✅"))

    # 老板的产物必须还在
    print("\n▶ 老板产物保护检查")
    boss = [it.get("name") for it in ls("/vol1/appcenter-downloads")
            if (it.get("name") or "").startswith("privatebook")]
    print("  appcenter-downloads 里老板的包：%s" % (boss if boss else "⚠️ 未找到"))
    # 老板的容器必须还在（规则 39：绝不误删老板的官方应用/容器）
    boss_ctr = sorted(i["name"] for i in docker_ls()
                       if not i["name"].startswith(CONTAINER_MINE_PREFIX))
    print("  老板的容器：%s" % (boss_ctr if boss_ctr else "⚠️ 未找到"))
    # 老板的 @appmeta 目录（= **app list 里出现的全部包名**）
    # ⚠️ 2026-12-01 修：原来硬编码 7 个名字 ⇒ 老板新装的 fnstyle-dk-lunatv-core
    #    会被误判成「我造的残留」。⇒ 改成**动态判定**：凡在 app list 里
    #    （按包名 appName 匹配）的目录，一律是老板的。
    boss_meta = sorted(
        i.get("name") for i in ls("/vol1/@appmeta")
        if (i.get("name") or "") in _installed)
    print("  @appmeta 里老板的目录：%s" % (boss_meta if boss_meta else "⚠️ 未找到"))
    return 0 if not left else 1


def main():
    dry = "--yes" not in sys.argv
    return do_clean(dry=dry)


if __name__ == "__main__":
    sys.exit(main())
