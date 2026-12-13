#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""反向验证：`cleanup_nas_probe_residue.py` **绝不能**把老板的东西当残留删。

🔴🔴🔴 2026-12-01 实测发现的红线缺陷（本脚本就是它的守卫）：
   `app list` 的字段语义是
       appName = **包名**（fnstyle-dk-lunatv-core）← @appmeta 目录名 / tpk 包名用它
       name    = **显示名**（lunatv-core / 私人手册）
   原实现只取 `name` ⇒「老板已装应用」保险**完全失效**
   ⇒ dry-run 计划里出现了「要删 @appmeta/fnstyle-dk-lunatv-core」（老板已装且 running）
   ⇒ 也出现了「要删 appcenter-downloads/fnstyle-dk-lunatv-core-1.0.0-tpk」
   ⇒ 已修：app_names() 同时收 appName + name；dl_is_mine() 加第三道证据。

🔴🔴🔴🔴 2026-12-13 **v1.2.46 收尾：第三道证据被实机证伪 ⇒ 本脚本同步修正**
   上一版加的第三道证据是「包名在 app list 里 ⇒ 老板已装 ⇒ -tpk 保留」。
   **实机取证证明这条是错的**：
     · 把 /vol1/appcenter-downloads 下**所有** -tpk 目录清空
       （含 fnstyle-1.2.46-tpk 与 4 个 fnstyle-dk-*-1.2.43-tpk），
     · 随后 `app list` 显示 **12 个应用全部 status=running**
       （含 4 个壳应用），主应用 9910 端口 /api/version 正常返回 current=1.2.46
     ⇒ **-tpk 解包目录不是运行期依赖**（安装完成后 appcenter 已把内容
       转正到 /vol1/@appmeta 与 /vol1/@appdata）
     ⇒ 且产品代码自己（fnstyle_server.py:720 / docker_desktop.py:2608）就是
       **安装前主动清同名 -tpk** 的，理由明确写着「同名残留会让下一次安装
       直接报 code:10233（解包目录已存在）」
     ⇒ 结论：**已安装应用的 -tpk 残留恰恰是必须清的对象**，
       不是「老板的、需要保护的东西」。
   ⇒ dl_is_mine() 改为：DL_BOSS(privatebook/trim.*) 保留；
     DL_MINE(fnstyle-*/fnstyle-dk-*) + DL_PREFIXES(探针包) 判删；
     且**只删以 -tpk 结尾的目录**（结构约束）。
   ⇒ 本脚本的红线**没有放松**，反而更精确：
     ① 老板自己发的包（privatebook / trim.*）**仍然必须保留**
     ② 本项目发的包（主应用 + 4 个壳应用）的 -tpk **必须进计划**
     ③ 非 -tpk 形态的条目（万一将来出现）**绝不判删**

本脚本**不碰 NAS**，用假的 app list / ls 结果驱动判定函数，断言：
   ① 老板已装应用的 @appmeta 目录 **不进**待删计划
   ② 老板自己发的包的 tpk 残留 **不进**待删计划（privatebook / trim.*）
   ③ 本项目发的包（fnstyle / fnstyle-dk-*）的 tpk 残留 **必须进**待删计划
   ④ 老板的官方应用（trim.*）/ privatebook 一律不动
   ⑤ 我造的探针残留（fnvfy*/fnxtest*/fnz*）**必须**进计划
   ⑥ 我上传的旧版本 fpk 进计划，**当前版本** fpk 不进
   ⑦ 非 -tpk 形态的条目**绝不**判删
"""
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "cl", os.path.join(ROOT, "verify", "cleanup_nas_probe_residue.py"))
cl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cl)

FAILS = []
CHECKS = [0]


def check(label, cond, extra=""):
    CHECKS[0] += 1
    if cond:
        print("  ✅ %s" % label)
    else:
        print("  ❌ %s %s" % (label, extra))
        FAILS.append(label)


# ══════════════ 假数据：模拟 NAS 上 app list / ls 的返回 ══════════════
BOSS_APPS = [
    # appName = 包名, name = 显示名（**这俩不一样，是本轮缺陷的根源**）
    {"appName": "fnstyle-dk-lunatv-core", "name": "lunatv-core"},
    {"appName": "fnstyle-dk-trackferry", "name": "trackferry"},
    {"appName": "fnstyle-dk-openlist", "name": "openlist"},
    {"appName": "fnstyle", "name": "FnStyle"},
    {"appName": "privatebook", "name": "私人手册"},
    {"appName": "trim.docs", "name": "Office文档"},
    {"appName": "trim.text-editor", "name": "文本编辑器"},
    {"appName": "trim.music", "name": "音乐"},
    {"appName": "trim.media", "name": "影视"},
    {"appName": "trim.photos", "name": "相册"},
]

# @appmeta 下的目录：老板的（已装）+ 我造的探针残留
APPMETA_DIRS = [
    "fnstyle", "fnstyle-dk-lunatv-core", "fnstyle-dk-trackferry",
    "fnstyle-dk-openlist", "privatebook", "trim.docs", "trim.media",
    # ↓ 我造的（未装、目录为空）⇒ 必须被清
    "fnvfy2", "fnvfy3", "fnxtest01", "fnxtest02", "fnzdec1", "fnzold1",
    "fnznew1", "fnprobe-svc", "fnstyle-dk-a", "fnstyle-dk-abc",
    "fnstyle-dk-abcde", "fnstyle-dk-fnvrfy01", "fnstyle-dk-lunatv-core2",
]

# appcenter-downloads 下的 tpk 残留
# 🔴🔴🔴 2026-12-13 修正（实机取证）：-tpk 不是运行期依赖 ⇒ 本项目发的包
#    （主应用 fnstyle-* + 壳应用 fnstyle-dk-*）的 -tpk **必须进计划**；
#    老板自己发的包（privatebook / trim.*）**必须保留**。
DL_DIRS = [
    "fnstyle-dk-lunatv-core-1.0.0-tpk",   # ← 本项目发的壳应用 ⇒ 必须删
    "fnstyle-dk-openlist-1.0.0-tpk",      # ← 本项目发的壳应用 ⇒ 必须删
    "fnstyle-1.1.100-tpk",                # ← 本项目发的主应用旧版 ⇒ 必须删
    "privatebook-1.4.0-tpk",              # ← 老板自己的包 ⇒ 必须保留
    "trim.photos-0.9.18-tpk",             # ← 老板的官方应用 ⇒ 必须保留
    "fnxtest01-1.0.0-tpk",                # ← 我造的探针包 ⇒ 必须删
    "fnzold1-1.0.0-tpk",                  # ← 我造的探针包 ⇒ 必须删
    "fnstyle-some-other-artifact",        # ← 非 -tpk 形态 ⇒ 绝不判删
]

# /vol1/1000 下的散落文件
# ★ v1.2.0 修：原来把「当前版本」硬编码成 1.1.113，
#   版本升到 1.2.0 后 cleanup 脚本从 version.json 读到的 KEEP_FPK 变成
#   fnstyle_1.2.0_all.fpk ⇒ 样例里的 1.1.113 被判成「旧版要删」⇒ 断言失败。
#   根因 = **测试固件的版本号会过期**（产品代码没坏）。
#   修法 = 动态读 version.json 派生「当前版本」，样例与断言一起走。
_CUR_VER = json.load(open(os.path.join(ROOT, "version.json"),
                          encoding="utf-8")).get("version", "")
_CUR_FPK = "fnstyle_%s_all.fpk" % _CUR_VER          # 当前版本 ⇒ 保留
# 旧版本号取一个肯定不等于当前版本的合法 x.y.z
_OLD_FPK = "fnstyle_%s_all.fpk" % (
    "1.0.0" if _CUR_VER != "1.0.0" else "0.9.0")

VOL1000 = [
    _CUR_FPK,               # 当前版本 ⇒ 保留
    _OLD_FPK,               # 旧版本 ⇒ 删
    "fnzold1.py", "fnxtest02.py", "fnprobe_svc.py",
    "privatebook-1.4.0-tpk",    # 老板的 ⇒ 保留
]


def fake_run(cmd, timeout=120):
    """顶掉 run()，按命令返回假数据。"""
    if cmd[:2] == ["app", "list"]:
        return 0, json.dumps({"list": BOSS_APPS}), ""
    if cmd[:2] == ["file", "ls"]:
        p = cmd[2]
        if p == "/vol1/@appmeta":
            return 0, json.dumps([{"name": n} for n in APPMETA_DIRS]), ""
        if p == "/vol1/appcenter-downloads":
            return 0, json.dumps([{"name": n} for n in DL_DIRS]), ""
        if p == "/vol1/1000":
            return 0, json.dumps([{"name": n} for n in VOL1000]), ""
        # 子目录：探针残留目录都是空的 ⇒ 返回 []
        return 0, json.dumps([]), ""
    return 0, json.dumps([]), ""


cl.run = fake_run

print("▶ [1] app_names() 必须同时收 appName（包名）与 name（显示名）")
names = cl.app_names()
check("抓到包名 fnstyle-dk-lunatv-core", "fnstyle-dk-lunatv-core" in names)
check("抓到包名 privatebook", "privatebook" in names)
check("抓到显示名 lunatv-core", "lunatv-core" in names)
check("抓到显示名 私人手册", "私人手册" in names)

print("▶ [2] dl_is_mine()：老板自己发的包必须保留")
for nm, why in [
    ("privatebook-1.4.0-tpk", "老板自己的包"),
    ("trim.photos-0.9.18-tpk", "老板的官方应用"),
]:
    check("保护 %s（%s）" % (nm, why), cl.dl_is_mine(nm) is False)

print("▶ [2b] dl_is_mine()：本项目发的包的 tpk 残留必须判删（实机取证：-tpk 非运行期依赖）")
for nm, why in [
    ("fnstyle-dk-lunatv-core-1.0.0-tpk", "本项目发的壳应用"),
    ("fnstyle-dk-openlist-1.0.0-tpk", "本项目发的壳应用"),
    ("fnstyle-1.1.100-tpk", "本项目发的主应用旧版"),
    ("fnxtest01-1.0.0-tpk", "我造的探针包"),
    ("fnzold1-1.0.0-tpk", "我造的探针包"),
]:
    check("判删 %s（%s）" % (nm, why), cl.dl_is_mine(nm) is True)

print("▶ [2c] dl_is_mine()：非 -tpk 形态的条目绝不判删（结构约束）")
check("不判删 fnstyle-some-other-artifact",
      cl.dl_is_mine("fnstyle-some-other-artifact") is False)

print("▶ [3] is_mine()：旧版本 fpk 要删、当前版本要留、老板的包要留")
check("删 %s（旧版）" % _OLD_FPK, cl.is_mine(_OLD_FPK) is True)
check("留 %s（当前版本）" % _CUR_FPK,
      cl.is_mine(_CUR_FPK) is False)
check("留 privatebook-1.4.0-tpk（老板的）",
      cl.is_mine("privatebook-1.4.0-tpk") is False)
check("删 fnzold1.py（我造的）", cl.is_mine("fnzold1.py") is True)

print("▶ [4] 完整计划：老板的东西一个都不许出现在待删列表里")
items = cl.plan()
paths = [p for p, _k in items]
BANNED = [
    "/vol1/@appmeta/fnstyle-dk-lunatv-core",     # 🔴 本轮真实缺陷
    "/vol1/@appmeta/fnstyle-dk-trackferry",
    "/vol1/@appmeta/fnstyle-dk-openlist",
    "/vol1/@appmeta/fnstyle",
    "/vol1/@appmeta/privatebook",
    "/vol1/@appmeta/trim.docs",
    "/vol1/@appmeta/trim.media",
]
for b in BANNED:
    check("不在计划里：%s" % b, b not in paths)
for b in ("privatebook-1.4.0-tpk", "trim.photos-0.9.18-tpk"):
    check("不在计划里：appcenter-downloads/%s" % b,
          "/vol1/appcenter-downloads/%s" % b not in paths)

print("▶ [5] 我造的残留必须进计划（否则清理就是空转）")
for must in ("/vol1/@appmeta/fnvfy2", "/vol1/@appmeta/fnxtest01",
             "/vol1/@appmeta/fnzold1", "/vol1/@appmeta/fnprobe-svc",
             "/vol1/@appmeta/fnstyle-dk-a",
             "/vol1/appcenter-downloads/fnxtest01-1.0.0-tpk",
             "/vol1/appcenter-downloads/fnzold1-1.0.0-tpk",
             # 🔴 2026-12-13：本项目发的包的 -tpk 残留必须进计划
             #   （它们正是下次安装 code:10233 的来源）
             "/vol1/appcenter-downloads/fnstyle-dk-lunatv-core-1.0.0-tpk",
             "/vol1/appcenter-downloads/fnstyle-dk-openlist-1.0.0-tpk",
             "/vol1/appcenter-downloads/fnstyle-1.1.100-tpk",
             "/vol1/1000/%s" % _OLD_FPK):
    check("在计划里：%s" % must, must in paths)

print("▶ [5b] 非 -tpk 形态的条目绝不进计划（结构约束）")
check("不在计划里：appcenter-downloads/fnstyle-some-other-artifact",
      "/vol1/appcenter-downloads/fnstyle-some-other-artifact" not in paths)

print("▶ [6] 终检的「老板 @appmeta 目录」必须动态列出（含 lunatv-core）")
check("终检用 app list 包名匹配",
      "fnstyle-dk-lunatv-core" in cl.app_names())

print("")
print("=" * 62)
if FAILS:
    print("❌ 失败 %d / 共 %d：" % (len(FAILS), CHECKS[0]))
    for f in FAILS:
        print("   -", f)
    sys.exit(1)
print("✅ 全通过：%d 项" % CHECKS[0])
