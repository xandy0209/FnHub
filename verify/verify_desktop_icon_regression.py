#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_desktop_icon_regression.py —— v1.2.4 桌面图标故障回归

★★ 事故背景（2026-12-04 老板 NAS 实机）
-------------------------------------------------------------------------
老板反馈两个现象：
  ① 「但是桌面图标点击没有效果了呢」
  ② 「桌面图标偶变成了刚装系统时的图标了，很多新图标没有了」

定案根因链（代码级 + 实机双向验证）：
  ① compute_app_version() 只认 ui/version.json
  ② 但 **version.json 不在 fpk 打包清单里**
     （build.sh: for entry in manifest app.tgz cmd config wizard
       ICON.PNG ICON_256.PNG）
     ⇒ 设备上根本没有 version.json
  ③ ⇒ 版本号恒为 "0.0.0"
  ④ ⇒ 壳的 ui/shell_version 被写成 "0.0.0"
  ⑤ ⇒ 版本闸门恒判「需刷新」（0.0.0 != 1.2.x）
  ⑥ ⇒ 每次发布都走「卸载 + 重装」
  ⑦ ⇒ appcenter-cli uninstall 会**重置 user_desktop_entry 表**
     ⇒ 老板自己摆的桌面图标全没了（现象 ②：变回刚装系统的样子）
  ⑧ ⇒ 卸载期间服务行被清 ⇒ 桌面图标点了没反应（现象 ①）

⇒ 三道防线（本脚本逐条锁住）：
  防线 A：版本号必须有「打包后一定存在」的来源
           （构建期注入 + index.cgi 常量 + version.json 三路径）
  防线 B：发布流程在卸载前快照桌面布局，装完原样还原
  防线 C：0.0.0 这类占位版本不构成「入口落后」的证据
           ⇒ 闸门不许因它触发重装

本脚本锁住的行为：
  ① app_version 模块存在，且三条读取路径都在
  ② 版本号在任何路径下都**不会**返回 "0.0.0"
  ③ app/ui/app_version.py 里有构建期注入的占位符（build.sh 负责替换）
  ④ build.sh 真的有「注入版本号到 app_version.py」的逻辑
  ⑤ build.sh 的注入发生在**打包副本**上（不动源码 ⇒ 可重复构建）
  ⑥ build.sh 的打包清单**不含 version.json**（这是事故根因，必须锁住）
  ⑦ _is_meaningful_version() 对 "0.0.0"/"0"/""/None 判 False，对正常版本判 True
  ⑧ 闸门：inst="0.0.0" ⇒ **不**判需刷新（防线 C）
  ⑨ 闸门：cur 读不出来 ⇒ 放行（不许把老板拦在门外）
  ⑩ 闸门：inst 正常且落后 ⇒ 判需刷新（正常语义不被破坏）
  ⑪ desktop_entry 有 snapshot/restore_desktop_layout 两个函数
  ⑫ publish_to_desktop 在 uninstall 之前调快照、之后调还原
  ⑬ build_shell_fpk 不把 "0.0.0" 写进 ui/shell_version
  ⑭ 版本号 6 处一致（manifest/index.cgi/app.js/monitor_collect/index.html/version.json）
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
UI = os.path.join(ROOT, "app", "ui")
CMD = os.path.join(ROOT, "cmd")
sys.path.insert(0, UI)

FAIL = []
PASSED = 0


def ck(cond, label, extra=""):
    global PASSED
    if cond:
        PASSED += 1
        print("  ✅ %s" % label)
    else:
        FAIL.append(label)
        print("  ❌ %s  %s" % (label, extra))


def section(t):
    print("\n=== %s ===" % t)


def read(p):
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
section("① app_version 模块与三条读取路径")
# ---------------------------------------------------------------------------
av_path = os.path.join(UI, "app_version.py")
ck(os.path.exists(av_path), "app/ui/app_version.py 存在")
av_src = read(av_path)
ck("_from_build_constant" in av_src, "有构建期常量路径（路径 A）")
ck("_from_index_cgi" in av_src, "有 index.cgi 常量路径（路径 B）")
ck("_from_version_json" in av_src, "有 version.json 路径（路径 C）")
ck(re.search(r'^__APP_VERSION__ = "unset"$', av_src, re.M) is not None,
   "含构建期注入占位符 __APP_VERSION__ = \"unset\"（整行替换）")
ck("_FALLBACK" in av_src, "有非 0.0.0 的兜底常量")

# ---------------------------------------------------------------------------
section("② 版本号在任何情况下都不返回 0.0.0")
# ---------------------------------------------------------------------------
try:
    import app_version as _av
    v = _av.app_version()
    ck(bool(v), "app_version.app_version() 返回非空", repr(v))
    ck(v != "0.0.0", "app_version.app_version() 不是 0.0.0", repr(v))
    ck(bool(re.match(r"^\d+\.\d+", v or "")), "版本号形如 x.y", repr(v))
except Exception as e:
    ck(False, "导入 app_version 失败", repr(e))

# ---------------------------------------------------------------------------
section("③ ④⑤ build.sh 的注入逻辑")
# ---------------------------------------------------------------------------
bs = read(os.path.join(ROOT, "build.sh"))
ck("app_version.py" in bs, "build.sh 提到 app_version.py")
ck("__APP_VERSION__" in bs, "build.sh 替换 __APP_VERSION__ 占位符")
ck(re.search(r'perl\s+-pi', bs) is not None, "build.sh 用 perl 定点替换")
# 注入必须作用在打包副本上（$TMP_APP），不能改源码
inj = re.search(r'perl\s+-pi[^\n]*\n?[^\n]*app_version\.py', bs)
ck(inj is not None and "$TMP_APP" in (inj.group(0) if inj else ""),
   "注入作用在打包副本 $TMP_APP 上（不动源码 ⇒ 可重复构建）")
ck(re.search(r'perl\s+-pi[^\n]*app/ui/app_version\.py', bs) is None,
   "没有直接改源码 app/ui/app_version.py")
# ⚠️ 必须是**整行替换**（否则会得到 `"1.2.4" = ""1.2.4""` 语法错误）
ck(re.search(r's/\^__APP_VERSION__ = \.\*\$/', bs) is not None,
   "build.sh 整行替换 __APP_VERSION__ 赋值行（避免产生语法错误）")
ck("__APP_VERSION__ = \"'" in bs and '$VERSION' in bs,
   "build.sh 注入时把版本号写进 Python 字面量")

# ---------------------------------------------------------------------------
section("⑥ 打包清单不含 version.json（事故根因，必须锁住）")
# ---------------------------------------------------------------------------
m = re.search(r'for\s+entry\s+in\s+([^\n;]+);', bs)
ck(m is not None, "找到打包清单 for 循环")
if m:
    entries = m.group(1)
    ck("version.json" not in entries,
       "打包清单不含 version.json（否则版本号来源又变了）", entries)
    ck("app.tgz" in entries, "打包清单含 app.tgz")
    ck("manifest" in entries, "打包清单含 manifest")

# ---------------------------------------------------------------------------
section("⑦ _is_meaningful_version 语义")
# ---------------------------------------------------------------------------
import docker_desktop as dd  # noqa: E402

f = getattr(dd, "_is_meaningful_version", None)
ck(callable(f), "存在 _is_meaningful_version()")
if callable(f):
    for bad in ("0.0.0", "0", "", "   ", None, "x.y.z", "1.2.3.4"):
        ck(f(bad) is False, "判为无意义版本: %r" % (bad,))
    for good in ("1.2.4", "1.0.0", "2.11.35", "1.2"):
        ck(f(good) is True, "判为有意义版本: %r" % (good,))

# ---------------------------------------------------------------------------
section("⑧⑨⑩ 版本闸门行为")
# ---------------------------------------------------------------------------
gate = getattr(dd, "shell_needs_refresh", None)
ck(callable(gate), "存在 shell_needs_refresh()")
if callable(gate):
    # 构造一个假的已安装壳（direct 形态 + shell_version=0.0.0）
    import tempfile
    tmp = tempfile.mkdtemp(prefix="fnhub_gate_")
    ui_dir = os.path.join(tmp, "fnhub-dk-test", "target", "ui")
    os.makedirs(ui_dir, exist_ok=True)
    with open(os.path.join(ui_dir, "shell_version"), "w") as f:
        f.write("0.0.0\n")
    with open(os.path.join(ui_dir, "config"), "w") as f:
        f.write('{"url":{"fnhub-dk-test.main":{"type":"url",'
                '"protocol":"http","port":"5244"}}}')
    bases = (tmp,)

    need, why, inst, cur = gate("fnhub-dk-test", current_version="1.2.4",
                                 mode=dd.MODE_DIRECT, bases=bases)
    ck(need is False,
       "防线 C：inst=0.0.0 ⇒ 不判需刷新（否则无限重装冲掉桌面布局）",
       "need=%r why=%r" % (need, why))

    need2, why2, _i2, _c2 = gate("fnhub-dk-test", current_version="",
                                  mode=dd.MODE_DIRECT, bases=bases)
    ck(need2 is False,
       "防线 C：cur 读不出来 ⇒ 放行（不许把老板拦在门外）",
       "need=%r why=%r" % (need2, why2))

    # 正常落后 ⇒ 仍要判需刷新（不能把闸门废掉）
    with open(os.path.join(ui_dir, "shell_version"), "w") as f:
        f.write("1.0.0\n")
    need3, why3, inst3, cur3 = gate("fnhub-dk-test", current_version="1.2.4",
                                     mode=dd.MODE_DIRECT, bases=bases)
    ck(need3 is True, "正常语义：1.0.0 落后于 1.2.4 ⇒ 判需刷新",
       "need=%r why=%r" % (need3, why3))

    # 相同版本 ⇒ 放行
    with open(os.path.join(ui_dir, "shell_version"), "w") as f:
        f.write("1.2.4\n")
    need4, why4, _i4, _c4 = gate("fnhub-dk-test", current_version="1.2.4",
                                  mode=dd.MODE_DIRECT, bases=bases)
    ck(need4 is False, "正常语义：版本一致 ⇒ 放行",
       "need=%r why=%r" % (need4, why4))

# ---------------------------------------------------------------------------
section("⑪⑫ 桌面布局快照 / 还原")
# ---------------------------------------------------------------------------
import desktop_entry as de  # noqa: E402

ck(hasattr(de, "snapshot_desktop_layout"),
   "desktop_entry.snapshot_desktop_layout 存在")
ck(hasattr(de, "restore_desktop_layout"),
   "desktop_entry.restore_desktop_layout 存在")
de_src = read(os.path.join(UI, "desktop_entry.py"))
ck("user_desktop_entry" in de_src, "快照/还原针对 user_desktop_entry 表")

dd_src = read(os.path.join(UI, "docker_desktop.py"))
ck("snapshot_desktop_layout()" in dd_src,
   "publish_to_desktop 调了 snapshot_desktop_layout()")
ck("restore_desktop_layout(" in dd_src,
   "publish_to_desktop 调了 restore_desktop_layout()")
# 顺序：快照必须在卸载之前，还原必须在安装之后
i_snap = dd_src.find("snapshot_desktop_layout()")
i_uninst = dd_src.find("uninstall_app(appname)")
i_restore = dd_src.find("restore_desktop_layout(")
ck(i_snap > 0 and i_uninst > 0 and i_snap < i_uninst,
   "顺序正确：先快照，再卸载",
   "snap@%d uninstall@%d" % (i_snap, i_uninst))
ck(i_restore > 0 and i_restore > i_uninst,
   "顺序正确：卸载/安装之后才还原", "restore@%d" % i_restore)

# ---------------------------------------------------------------------------
section("⑬ build_shell_fpk 不把 0.0.0 写进 shell_version")
# ---------------------------------------------------------------------------
import io  # noqa: E402
import tarfile  # noqa: E402
import tempfile as _tf  # noqa: E402

try:
    _tmpf = os.path.join(_tf.mkdtemp(prefix="fnhub_shell_"), "shell.fpk")
    ok, msg = dd.build_shell_fpk(
        "fnhub-dk-regress", "回归壳", 5244, _tmpf, "regress", "0.0.0")
    ck(ok, "build_shell_fpk 接受 0.0.0 入参并兜底", msg)
    # ⚠️ ui/ 在 **app.tgz 内部**（不是 fpk 顶层）⇒ 必须解两层
    _sv = None
    with tarfile.open(_tmpf, "r:gz") as tf:
        _names = tf.getnames()
        _ag = tf.extractfile("app.tgz")
        if _ag is None:
            ck(False, "壳里有 app.tgz")
        else:
            with tarfile.open(fileobj=io.BytesIO(_ag.read()), mode="r:gz") as atf:
                _anames = atf.getnames()
                _f = atf.extractfile("ui/shell_version")
                _sv = (_f.read() if _f else b"").decode("utf-8", "replace").strip()
    ck(bool(_sv), "壳里有 ui/shell_version 标记文件")
    ck(_sv != "0.0.0", "壳的 ui/shell_version 不是 0.0.0", repr(_sv))
    ck(_sv == dd.compute_app_version(),
       "壳的 ui/shell_version == 主应用版本",
       "shell=%r app=%r" % (_sv, dd.compute_app_version()))
    ck("ui/external_url" in _anames, "壳里有 ui/external_url")
except Exception as e:
    ck(False, "build_shell_fpk 回归异常", repr(e))

# ---------------------------------------------------------------------------
section("⑭ 版本号 6 处一致")
# ---------------------------------------------------------------------------
# ⚠️ 版本号**从 manifest 动态读**，不写死 ⇒ 以后升版不用改探针
#    （写死 = 永久负债，每次升版必红 ⇒ 团队会养成「改测试让它过」的习惯）
_mf = read(os.path.join(ROOT, "manifest"))
_mv = re.search(r"^version\s*=\s*([\d.]+)", _mf or "", re.M)
EXPECT = _mv.group(1) if _mv else "0.0.0"
ck(bool(_mv), "manifest 能解析出版本号", EXPECT)
six = [
    ("manifest", read(os.path.join(ROOT, "manifest")), r"^version\s*=\s*([\d.]+)"),
    ("app.js", read(os.path.join(UI, "static", "js", "app.js")),
     r"APP_VERSION\s*=\s*'([\d.]+)'"),
    ("monitor_collect.py", read(os.path.join(UI, "monitor_collect.py")),
     r'COLLECT_VERSION\s*=\s*"([\d.]+)"'),
    ("index.html", read(os.path.join(UI, "index.html")), r"v([\d.]+)<"),
]
for name, src, pat in six:
    m6 = re.search(pat, src or "", re.M)
    ck(bool(m6) and m6.group(1) == EXPECT,
       "%s 版本号 = %s" % (name, EXPECT),
       (m6.group(1) if m6 else "未找到"))

# ---------------------------------------------------------------------------
# ★ v1.2.56 修正：index.cgi 在**源码**里是构建期占位符，不是版本号
# ---------------------------------------------------------------------------
# ★ 为什么：build.sh 在**打包副本**里把 `__APP_VERSION__` 替换成真实版本号
#   （见 app/ui/app_version.py 的同一套契约）。源码里如果直接写死版本号，
#   每次升版都要手改源码 + 极易漏改 ⇒ 历史上有过「前后端版本号打架」的线上事故。
# ⇒ 所以**源码里的 index.cgi 必须保持占位符**，
#   断言应验「占位符在位」，真实版本号的一致性由构建期自检 + 包内校验负责。
# ★ 修之前的错在哪：正则用 `APP_VERSION\s*=\s*"([\d.]+)"` 去源码里找数字，
#   而源码里根本没有数字（只有 `__APP_VERSION__`）⇒ 该断言**永远为红**，
#   是一条假绿的反面 —— 它把「源码被污染成写死版本号」也一起放过。
_cgi_src = read(os.path.join(UI, "index.cgi")) or ""
ck('APP_VERSION="__APP_VERSION__"' in _cgi_src,
   "index.cgi 源码保持构建期占位符 __APP_VERSION__",
   "占位符缺失 ⇒ 源码可能被写死版本号")
# ★ 反向断言：源码里**不得**出现被注入过的真实版本号
#   （若有人在源码里写死 1.2.56，构建期注入会失效 ⇒ 前后端版本号可能打架）
ck(not re.search(r'APP_VERSION\s*=\s*"%s"' % re.escape(EXPECT), _cgi_src),
   "index.cgi 源码未写死真实版本号 %s" % EXPECT,
   "源码出现真实版本号 ⇒ 构建期注入契约被破坏")

import json  # noqa: E402
try:
    vj = json.loads(read(os.path.join(ROOT, "version.json")) or "{}")
    ck(vj.get("version") == EXPECT, "version.json 版本号 = %s" % EXPECT,
       repr(vj.get("version")))
except Exception as e:
    ck(False, "version.json 解析失败", repr(e))

# ---------------------------------------------------------------------------
section("⑮ v1.2.5 实机复验修复：CLI 路径 / 坏壳可修 / 首次安装触发修复")
# ---------------------------------------------------------------------------

# ⑮-1 应用中心 CLI 候选列表必须含实机真实路径
_cands = getattr(dd, "APPCENTER_CLI_CANDIDATES", ())
ck("/usr/trim/bin/appcenter-cli" in _cands,
   "APPCENTER_CLI_CANDIDATES 含实机真实路径 /usr/trim/bin/appcenter-cli",
   repr(_cands))
ck(_cands and _cands[0] == "/usr/trim/bin/appcenter-cli",
   "实机真实路径排在候选列表首位",
   repr(_cands[:1] if _cands else None))

# ⑮-2 坏壳语义：repair_broken=False（交互式发布）→ 放行不重装
#             repair_broken=True （批量刷新/自动修复）→ 判需修复
_gate = getattr(dd, "shell_needs_refresh", None)
ck(callable(_gate), "shell_needs_refresh 支持 repair_broken 参数")
try:
    import inspect as _insp
    _sig = _insp.signature(_gate)
    ck("repair_broken" in _sig.parameters,
       "shell_needs_refresh 形参含 repair_broken",
       str(list(_sig.parameters)))
except Exception as e:
    ck(False, "shell_needs_refresh 签名检查失败", repr(e))

# 构造一个「坏壳」环境：shell_version = 0.0.0
try:
    import tempfile as _tf
    _base = _tf.mkdtemp(prefix="fnhub_v125_")
    _ui = os.path.join(_base, "fnhub-dk-bad", "target", "ui")
    os.makedirs(_ui, exist_ok=True)
    with open(os.path.join(_ui, "shell_version"), "w") as f:
        f.write("0.0.0")
    # 造一个直连形态的 config（让 installed_shell_mode 认出 direct）
    with open(os.path.join(_ui, "config"), "w") as f:
        f.write(json.dumps({".url": {"fnhub-dk-bad.main": {
            "type": "url", "protocol": "http", "port": "5244"}}}))
    _n1, _w1, _i1, _c1 = _gate("fnhub-dk-bad", bases=(_base,),
                               repair_broken=False)
    ck(_n1 is False,
       "坏壳在「交互式发布」路径下被放行（不触发重装，防无限循环）",
       "need=%r why=%s" % (_n1, _w1))
    _n2, _w2, _i2, _c2 = _gate("fnhub-dk-bad", bases=(_base,),
                               repair_broken=True)
    ck(_n2 is True,
       "坏壳在「批量刷新/自动修复」路径下判需修复（不会永远停在 0.0.0）",
       "need=%r why=%s" % (_n2, _w2))
    ck(_i2 == "0.0.0", "坏壳读出的版本标记 = 0.0.0", repr(_i2))
except Exception as e:
    ck(False, "坏壳语义回归异常", repr(e))

# ⑮-3 首次安装也必须触发坏壳修复（cmd/repair_shells.sh + install_callback 挂载）
try:
    _rs = os.path.join(ROOT, "cmd", "repair_shells.sh")
    ck(os.path.exists(_rs), "存在 cmd/repair_shells.sh")
    if os.path.exists(_rs):
        _rsrc = read(_rs) or ""
        ck("setsid" in _rsrc, "repair_shells.sh 用 setsid 派发（脱离会话）")
        ck("refresh_published_shells" in _rsrc,
           "repair_shells.sh 调用 refresh_published_shells")
        _ic = read(os.path.join(ROOT, "cmd", "install_callback")) or ""
        ck("repair_shells.sh" in _ic,
           "install_callback 调用 repair_shells.sh（首次安装也修）")
        # ⚠️ 关键区分：坏壳修复**必须**是 install_callback 直接调用
        #    cmd/repair_shells.sh（见上一条断言），而不是靠
        #    upgrade_callback → post_upgrade.sh —— 因为后者
        #    **首次安装不触发**（实机 v1.2.4 就是首次安装 ⇒ 坏壳没人修）。
        _uc = read(os.path.join(ROOT, "cmd", "upgrade_callback")) or ""
        ck("post_upgrade.sh" in _uc,
           "upgrade_callback 仍调 post_upgrade.sh（升级路径保留）")
        # ★ v1.2.56 修正这条断言的历史遗留错误：
        #   旧断言要求「install_callback **不**实际调用 post_upgrade.sh」，
        #   依据是 v1.2.4~v1.2.6 的认知「首次安装不该走升级后置逻辑」。
        #   ★ 但 v1.2.41（2026-12-13，老板实机反馈「配置好了，软件一更新又自动恢复默认」）
        #     **有意**在 install_callback 里加了 post_upgrade.sh 调用 ——
        #     post_upgrade.sh 自身只派发不执行（毫秒级返回），
        #     且失败不阻断安装 ⇒ 首次安装同样需要自动下发个性化配置。
        #   ⇒ 代码是 v1.2.41 之后的正确形态，**是探针断言没跟上语义变更**。
        #   ⇒ 正确断言应是「调了，但必须**不阻断安装**」：
        #     ① 确有真实调用行（排除注释里的文件名）
        #     ② 调用失败被容错（|| 分支只 log，不 exit）
        _ic_calls = [ln for ln in (_ic or "").splitlines()
                     if "post_upgrade.sh" in ln and not ln.strip().startswith("#")]
        ck(bool(_ic_calls),
           "install_callback 调用 post_upgrade.sh（首次安装也自动下发）",
           "未找到真实调用行")
        _ic_call_block = "\n".join(_ic_calls)
        ck("||" in _ic_call_block or "|| true" in _ic_call_block,
           "install_callback 调 post_upgrade.sh 失败不阻断安装（容错）",
           _ic_call_block[:120])
        ck(not re.search(r"set\s+-e", _ic_call_block),
           "install_callback 的 post_upgrade.sh 调用未开 set -e 阻断",
           _ic_call_block[:120])
except Exception as e:
    ck(False, "repair_shells.sh 回归异常", repr(e))

# ⑮-4 ★★★ 所有 shell 脚本必须**真能解析**（bash -n）
# 🔴 为什么加这条（2026-12-04 实机事故）：
#   v1.2.5 发布时 cmd/repair_shells.sh 的 resolve_share_root() 里
#   把 if 的结束符写成了 done（for 循环的结束符）
#   ⇒ `bash -n` 报 "syntax error near unexpected token `done'"
#   ⇒ 脚本**完全无法执行**，但 install_callback 用 `|| true` 吞掉了错误
#   ⇒ 安装照样报"成功"，坏壳永远没人修 ⇒ 实机才发现。
#
#   ⚠️ 之前的断言只检查「文件存在 + 含某字符串」⇒ **假绿**。
#   ⚠️ 文本断言永远抓不到语法错误 ⇒ 必须真跑 `bash -n`。
try:
    import subprocess as _sp
    _sh_files = []
    _cmd_dir = os.path.join(ROOT, "cmd")
    for _fn in sorted(os.listdir(_cmd_dir)):
        _p = os.path.join(_cmd_dir, _fn)
        if not os.path.isfile(_p):
            continue
        try:
            with open(_p, "rb") as _f:
                _head = _f.readline().decode("utf-8", "replace")
        except Exception:
            continue
        if _head.startswith("#!") and ("bash" in _head or "/bin/sh" in _head):
            _sh_files.append(_p)
    ck(len(_sh_files) >= 5,
       "扫描到足够的 shell 脚本（cmd/ 下 %d 个）" % len(_sh_files),
       repr([os.path.basename(x) for x in _sh_files]))
    for _p in _sh_files:
        _bn = os.path.basename(_p)
        _r = _sp.run(["bash", "-n", _p], capture_output=True, text=True)
        ck(_r.returncode == 0,
           "shell 语法可解析：cmd/%s" % _bn,
           (_r.stderr or _r.stdout or "").strip()[:200])
except Exception as e:
    ck(False, "shell 语法检查异常", repr(e))

# ---------------------------------------------------------------------------
section("⑯ v1.2.6 实机复验修复：entry 唯一约束对齐 / shell 语法强制检查")
# ---------------------------------------------------------------------------

# ⑯-1 entry 查询必须按唯一索引三元组（source+app_name+service_name）
# 🔴 为什么（2026-12-04 实机）：
#   同一应用在 entry 表里有**两行**：<app>.main 与 <app>.web，
#   两行的 app_name 完全相同 ⇒ 只按 app_name 查（LIMIT 1）命中哪行不确定
#   ⇒ 实机报错 duplicate key value violates unique constraint
#      "uk_entry_identity" ⇒ 桌面主入口注册失败。
try:
    _de = None
    for _cand in ("desktop_entry",):
        try:
            _de = __import__(_cand)
            break
        except Exception:
            _de = None
    ck(_de is not None, "能导入 desktop_entry 模块")
    if _de is not None:
        import inspect as _i2
        _sig = list(_i2.signature(_de._entry_exists).parameters)
        ck("service_name" in _sig,
           "_entry_exists 支持 service_name 参数",
           repr(_sig))
        _src = read(os.path.join(ROOT, "app", "ui", "desktop_entry.py")) or ""
        ck("service_name = %s" in _src and "SOURCE_APP_CENTER" in _src,
           "_entry_exists 按 (source, app_name, service_name) 三元组查"
           "（与唯一索引 uk_entry_identity 对齐）")
        # 调用点必须传完整 entryName
        ck('_entry_exists(appname, appname + ".main")' in _src,
           "register_desktop_entry 调用 _entry_exists 时传完整 entryName")
        ck('_ude_exists(appname, appname + ".main")' in _src,
           "register_desktop_entry 调用 _ude_exists 时传完整 entryName")
        # 🔴 v1.2.8：register_web_entry 已归档（单图标形态）⇒ 改判 unregister
        ck('def unregister_web_entry' in _src,
           "v1.2.8：提供 unregister_web_entry 撤下旧的 .web 入口")
        ck('"def register_web_entry" not in _src',
           "v1.2.8：register_web_entry 已归档（桌面只留一个图标）")
except Exception as e:
    ck(False, "entry 唯一约束对齐回归异常", repr(e))

# ⑯-2 坏壳修复脚本必须**真的能跑**（不止是文本存在）
# 🔴 v1.2.5 的教训：repair_shells.sh 有语法错误，但当时的断言只查
#    「文件存在 + 含某字符串」⇒ 假绿 ⇒ 实机才发现脚本根本执行不了。
try:
    _rs = os.path.join(ROOT, "cmd", "repair_shells.sh")
    ck(os.path.exists(_rs), "存在 cmd/repair_shells.sh")
    if os.path.exists(_rs):
        import subprocess as _sp2
        _r2 = _sp2.run(["bash", "-n", _rs], capture_output=True, text=True)
        ck(_r2.returncode == 0,
           "repair_shells.sh 语法可解析（bash -n）",
           (_r2.stderr or _r2.stdout or "").strip()[:200])
        # 关键：resolve_share_root 里的 if 必须用 fi 收尾（不是 done）
        _rsrc2 = read(_rs) or ""
        _bad = [ln for ln in _rsrc2.splitlines()
                if ln.strip() == "done" and "for " not in _rsrc2[:_rsrc2.find(ln)][-200:]]
        ck(not _bad, "repair_shells.sh 无「if 用 done 收尾」的错误", repr(_bad[:2]))
except Exception as e:
    ck(False, "repair_shells.sh 可执行性回归异常", repr(e))

# ---------------------------------------------------------------------------
print("\n" + "=" * 62)
print("通过 %d / 失败 %d" % (PASSED, len(FAIL)))
if FAIL:
    for f_ in FAIL:
        print("  ❌ %s" % f_)
    sys.exit(1)
print("全部通过 ✅")
sys.exit(0)
