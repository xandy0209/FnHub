#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_docker_desktop_version_gate.py —— 桌面入口版本闸门 + 升级自动收尾回归

★ v1.2.3 的闸门判据变更
--------------------
旧判据：壳里打进一份 gw_proxy.py，比对它的 sha256。
新判据：**壳的 ui/shell_version 标记 == 当前主应用版本**。

为什么必须换判据：
  v1.2.3 起**同源网关形态整个删掉**（病根是「改写上游资源路径」⇒ 污染
  SPA 路由基准 ⇒ 白屏 + 地址栏跳 @init，规则 77 实机定案）。
  壳里不再有 gw_proxy.py ⇒ 哈希判据**无从谈起**。
  而 manifest.version 恒为 "1.0.0"（调用方从不传）⇒ 永远判「已是最新」
  ⇒ 主应用升级后壳永远不刷新 ⇒ 必须写显式的 ui/shell_version 标记文件。

★ 三道防线（沿用 v1.2.0 的设计）
--------------------
  ① **版本闸门**：publish_to_desktop 发布前比对版本标记，落后则拒绝发布
  ② **自动重发**：refresh_published_shells() 扫描落后壳并重发
  ③ **升级后自动收尾**：cmd/post_upgrade.sh 在 upgrade_callback 里派发

本脚本锁住的行为：
  ① 壳不存在 ⇒ 放行（首次发布；v1.2.1 真机事故修正）
  ② 版本一致 ⇒ 放行；版本落后 ⇒ 拦住；读不到 ⇒ 拦住
  ③ **legacy_gateway 壳 ⇒ 恒判需刷新**（必须重发成直连形态）
  ④ 闸门拦住时**不产生任何临时文件**
  ⑤ refresh_published_shells 是**幂等**的（已是最新 ⇒ skipped）
  ⑥ 重发时**沿用原外网 URL**（不能把老板录的地址弄丢）
  ⑦ 重发时 mode 恒为 direct、version 传当前主应用版本
     （否则 shell_version 写成 1.0.0 ⇒ 无限重装循环）
  ⑧ post_upgrade.sh 存在且被 upgrade_callback 调用
  ⑨ post_upgrade.sh 遵守「绝不同步写 www/」铁律（只派发不执行）
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
UI = os.path.join(ROOT, "app", "ui")
CMD = os.path.join(ROOT, "cmd")
sys.path.insert(0, UI)

FAIL = []
PASSED = 0


def ck(cond, label):
    global PASSED
    if cond:
        PASSED += 1
        print("  ✅ %s" % label)
    else:
        FAIL.append(label)
        print("  ❌ %s" % label)


def section(t):
    print("\n【%s】" % t)


try:
    import docker_desktop as dd
except Exception as e:
    print("无法导入 docker_desktop: %r" % (e,))
    sys.exit(1)


# --------------------------------------------------------------------
section("① 版本闸门：壳不存在 ⇒ 放行（首次发布）")

cur = dd.compute_app_version()
ck(bool(cur), "能算出当前主应用版本（%s）" % cur)

need, why, inst, cv = dd.shell_needs_refresh("fnhub-dk-nonexistent-test",
                                             current_version=cur)
ck(need is False, "未安装的壳（首次发布）判为放行")
ck("首次发布" in why or "尚未" in why or "没有" in why,
   "原因说明是首次发布：%s" % why[:60])
ck(inst == "", "未安装的壳 installed 版本为空")

# --------------------------------------------------------------------
section("② 版本闸门：版本一致 ⇒ 放行 / 落后 ⇒ 拦住")

_orig_mode = dd.installed_shell_mode
_orig_ver = dd.installed_shell_app_version

dd.installed_shell_mode = lambda appname, bases=None: dd.MODE_DIRECT
dd.installed_shell_app_version = lambda appname, bases=None: cur
need2, why2, inst2, cv2 = dd.shell_needs_refresh("fnhub-dk-x",
                                                  current_version=cur)
ck(need2 is False, "版本一致 ⇒ 放行")
ck(inst2 == cur and cv2 == cur, "版本号比对正确（%s / %s）" % (inst2, cv2))

dd.installed_shell_app_version = lambda appname, bases=None: "1.0.1"
need3, why3, inst3, _ = dd.shell_needs_refresh("fnhub-dk-x",
                                                current_version=cur)
ck(need3 is True, "版本落后 ⇒ 拦住")
ck("落后" in why3 or "旧" in why3, "拦下原因说明是版本落后：%s" % why3[:80])

# --------------------------------------------------------------------
section("③ legacy_gateway 壳 ⇒ 恒判需刷新（必须重发成直连形态）")

dd.installed_shell_mode = lambda appname, bases=None: "legacy_gateway"
dd.installed_shell_app_version = lambda appname, bases=None: cur
need4, why4, _, _ = dd.shell_needs_refresh("fnhub-dk-x",
                                            current_version=cur)
ck(need4 is True, "legacy_gateway ⇒ 恒判需刷新")
ck("网关" in why4, "提示说明了「网关形态需迁移」：%s" % why4[:100])

dd.installed_shell_mode = _orig_mode
dd.installed_shell_app_version = _orig_ver

# --------------------------------------------------------------------
section("④ 闸门拦住时：不产生任何临时文件")

src = open(os.path.join(UI, "docker_desktop.py"), encoding="utf-8").read()
m = re.search(r"def publish_to_desktop\(.*?\n(?=\ndef )", src, re.S)
ck(m is not None, "能定位 publish_to_desktop")
if m:
    body = m.group(0)
    gate_at = body.find("版本闸门")
    tmp_at = body.find("_resolve_work_dir")
    ck(gate_at >= 0, "函数体里有版本闸门段")
    ck(tmp_at >= 0 and gate_at < tmp_at,
       "闸门在**创建临时文件之前**（闸门失败零副作用）")
    ck("bypass_version_gate" in body, "存在 bypass_version_gate 放行口")

# --------------------------------------------------------------------
section("⑤ refresh_published_shells 幂等 + 重发参数正确")

src2 = src
ck("def refresh_published_shells" in src2, "存在 refresh_published_shells")
ck("bypass_version_gate=True" in src2,
   "重发走 bypass_version_gate=True（唯一放行口）")
ck("mode=MODE_DIRECT" in src2, "重发时 mode 恒传 direct")
ck("version=cur_app" in src2,
   "重发时 version 传当前主应用版本（否则 shell_version=1.0.0 ⇒ 无限重装）")
ck("external_url=sh.get(\"externalUrl\")" in src2,
   "重发时沿用原外网 URL（不弄丢老板录的地址）")
ck("dry_run" in src2, "支持 dry_run（只报告不改动）")

# --------------------------------------------------------------------
section("⑥ 升级后自动收尾（post_upgrade.sh）")

ck(os.path.exists(os.path.join(CMD, "post_upgrade.sh")),
   "cmd/post_upgrade.sh 存在")
ck(os.path.exists(os.path.join(CMD, "upgrade_callback")),
   "cmd/upgrade_callback 存在")
if os.path.exists(os.path.join(CMD, "upgrade_callback")):
    up = open(os.path.join(CMD, "upgrade_callback"), encoding="utf-8").read()
    ck("post_upgrade" in up, "upgrade_callback 调用 post_upgrade.sh")
if os.path.exists(os.path.join(CMD, "post_upgrade.sh")):
    pg = open(os.path.join(CMD, "post_upgrade.sh"), encoding="utf-8").read()
    # 铁律①：主脚本**只派发不执行** —— 写 www/ 的动作必须在后台 body 里
    #        （写 www/ 会触发 nginx 停启，切断在途连接）
    # ⚠️ 只看**代码行**（去掉整行注释），否则注释里的铁律说明会被误判
    code_lines = [ln for ln in pg.splitlines()
                  if not ln.lstrip().startswith("#")]
    code_only = "\n".join(code_lines)
    ck("/usr/trim/www" not in code_only,
       "post_upgrade.sh 主脚本不直接写 www/（只派发不执行）")
    ck("setsid" in code_only, "用 setsid 派发后台任务（不被会话回收）")
    ck("refresh_published_shells" in pg,
       "后台 body 调用 refresh_published_shells 重发落后壳")
    ck("gw_proxy.py" not in code_only,
       "代码里不再有 gw_proxy.py 依赖（v1.2.3 已删该形态）")

# --------------------------------------------------------------------
section("⑦ 版本号一致性（6 处）")

ver = cur
paths = {
    "manifest": os.path.join(ROOT, "manifest"),
    "index.cgi": os.path.join(UI, "index.cgi"),
    "app.js": os.path.join(UI, "static", "js", "app.js"),
    "monitor_collect.py": os.path.join(UI, "monitor_collect.py"),
    "index.html": os.path.join(UI, "index.html"),
    "version.json": os.path.join(ROOT, "version.json"),
}
for name, p in paths.items():
    ck(os.path.exists(p), "%s 存在" % name)
    if not os.path.exists(p):
        continue
    txt = open(p, encoding="utf-8", errors="replace").read()
    hit = (ver in txt)
    ck(hit, "%s 含版本号 %s" % (name, ver))

# --------------------------------------------------------------------
section("⑧ 旧的网关判据已下线")

ck(not hasattr(dd, "MODE_GATEWAY"), "MODE_GATEWAY 常量已删除")
ck(not hasattr(dd, "GW_MAIN_SCRIPT"), "GW_MAIN_SCRIPT 已删除")
ck("legacy_gateway" in src, "legacy_gateway 识别逻辑保留（用于迁移）")

# --------------------------------------------------------------------
print("\n" + "=" * 60)
if FAIL:
    print("❌ 失败 %d / %d" % (len(FAIL), PASSED + len(FAIL)))
    for f in FAIL:
        print("   - %s" % f)
    print("=" * 60)
    sys.exit(1)
print("✅ 全部通过（%d 项断言）" % PASSED)
print("=" * 60)
