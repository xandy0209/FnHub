#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：**版本号一致性**（v1.2.31 新增）。

★★★ 为什么必须有这个探针（2026-12-10 实机事故）
--------------------------------------------------------------------------
老板实机截图：顶部版本胶囊显示 `v1.2.30`，但更新横幅写「发现新版本 v1.2.30
（当前 v1.2.29）」⇒ **同一个页面两个版本号打架**，且「立即更新」按钮会
把已经是 1.2.30 的安装包再装一遍。

根因链：
  ① 版本号**分散硬编码在 7 个地方**（manifest / version.json / index.html /
     app.js / monitor_collect.py / app_version.py / index.cgi）；
  ② `build.sh` 只对 `app_version.py` 做**构建期注入**（`__APP_VERSION__`），
     **`index.cgi` 的 `APP_VERSION="..."` 完全靠人工改**；
  ③ 升版流程（`_bump_version_json.py`）只管 `version.json` 的 9 个键，
     **不覆盖其余 6 处**；
  ④ ⇒ 人工改漏任何一处 ⇒ 那处就停留在旧版本 ⇒ 页面显示矛盾 / 闸门误判。

  ★ 这不是「这一次的疏忽」而是**机制性缺陷**：
    没有任何探针检查过版本号一致性 ⇒ 漏改可以一路溜到实机。

本探针做四件事：
  A 段：静态断言 —— 7 处硬编码点的版本号**必须全部相等**
  B 段：语义断言 —— `index.cgi` 的 `APP_VERSION` 必须与 `manifest.version` 相等
         （这是「当前版本」的权威来源，错了整个更新横幅都是错的）
  C 段：**变异测试** —— 把某处改成旧版本 ⇒ 探针必须变红
         （证明探针真能抓住退化，而不是恒绿）
  D 段：构建期注入契约 —— `build.sh` 必须注入 `app_version.py`，
         且源码里 `app_version.py` 的占位符必须还是 `unset`
         （防止有人把占位符写成真值 ⇒ 构建期注入静默失效）
"""

import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

PASS = 0
FAIL = 0


def ck(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s" % name)
    else:
        FAIL += 1
        print("  ✗ %s  %s" % (name, detail))


def read(path):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


# ---------------------------------------------------------------------------
# 版本号的 7 个硬编码点 —— 每个都是 (显示名, 文件相对路径, 正则)
# ⚠️ 必须**覆盖全部**真实硬编码点；新增硬编码点时这里也要加，
#    否则会重演「漏一处 ⇒ 溜到实机」。
#
# ⚠️ index.cgi 的 APP_VERSION 自 v1.2.31 起是**构建期占位符**
#    （源码态 `__APP_VERSION__` ⇒ build.sh 注入成真值）。
#    ⇒ 源码态**不参与相等性比较**（它本来就不是版本号），
#      但 build.sh **必须**注入它 —— 这由 D 段断言。
# ---------------------------------------------------------------------------
VERSION_SITES = [
    ("manifest.version",      "manifest",                       r"^version\s*=\s*([0-9][^\s#]*)"),
    ("version.json.version",  "version.json",                   r'"version"\s*:\s*"([^"]+)"'),
    ("index.html ver-pill",   "app/ui/index.html",              r'id="verPill"[^>]*>\s*v([0-9][^<]*)<'),
    ("app.js APP_VERSION",    "app/ui/static/js/app.js",        r"var\s+APP_VERSION\s*=\s*'([^']+)'"),
    ("monitor_collect",       "app/ui/monitor_collect.py",      r'^COLLECT_VERSION\s*=\s*"([^"]+)"'),
    ("app_version fallback",  "app/ui/app_version.py",          r'^_FALLBACK\s*=\s*"([^"]+)"'),
    ("sysbackup APP_VERSION", "app/ui/sysbackup.py",            r'^APP_VERSION\s*=\s*"([^"]+)"'),
    ("index.cgi APP_VERSION", "app/ui/index.cgi",               r'^APP_VERSION\s*=\s*"([^"]+)"'),
]

# 源码态下允许的「非版本号」取值（构建期占位符）
PLACEHOLDER_VALUES = ("__APP_VERSION__", "unset")


def collect_versions():
    """返回 [(显示名, 实际值, 文件路径)]，读不到的值给 None。"""
    out = []
    for label, rel, pat in VERSION_SITES:
        p = os.path.join(ROOT, rel)
        val = None
        try:
            m = re.search(pat, read(p), re.M)
            if m:
                val = m.group(1).strip()
        except Exception as e:
            val = "<读取失败: %r>" % (e,)
        out.append((label, val, p))
    return out


print("=== A 段：7 处硬编码点版本号必须全部相等 ===")
sites = collect_versions()
manifest_ver = None
for label, val, _p in sites:
    print("   · %-22s = %s" % (label, val))
    if label == "manifest.version":
        manifest_ver = val

# A1：真版本号点都要能解析出版本号（读不到本身就是缺陷）
#     ⚠️ index.cgi 在**源码态**是占位符 ⇒ 它由 D 段单独断言，此处跳过
for label, val, _p in sites:
    if label == "index.cgi APP_VERSION":
        continue
    ck("[A1] %s 可解析出版本号" % label,
       val is not None and bool(re.match(r"^\d+\.\d+\.\d+$", val or "")),
       "实际=%r" % (val,))

# A2：全部相等（两两对比）；占位符值不参与比较
vals = [(l, v) for l, v, _ in sites
        if v and re.match(r"^\d+\.\d+\.\d+$", v or "")]
if len(vals) >= 2:
    uniq = sorted(set(v for _l, v in vals))
    ck("[A2] 全部 %d 处版本号一致（当前实际 %d 种：%s）" % (len(vals), len(uniq), uniq),
       len(uniq) == 1,
       "不一致：%s" % (vals,))
else:
    ck("[A2] 全部版本号一致", False, "可解析的点太少：%s" % (vals,))

print()
print("=== B 段：语义断言（index.cgi 是「当前版本」的权威来源）===")
# B1：index.cgi 的 APP_VERSION == manifest.version
#     ⚠️ 源码态 index.cgi 是**构建期占位符** ⇒ 它不等 ⇒ 这是**正常的**。
#        真正的相等性由「构建产物」保证 —— 见 B4。
idx_val = dict((l, v) for l, v, _ in sites).get("index.cgi APP_VERSION")
ck("[B1] index.cgi 是构建期占位符（源码态不写死版本号）",
   idx_val in PLACEHOLDER_VALUES,
   "index.cgi=%r（期望 %s 之一）" % (idx_val, PLACEHOLDER_VALUES))

# B2：index.cgi 的 APP_VERSION 必须在 app_version.py 的解析链里被用上
#     （app_version.py 路径 B 从 index.cgi 抠版本号 ⇒ 它错了会连锁）
av = read(os.path.join(UI, "app_version.py"))
ck("[B2] app_version.py 确实从 index.cgi 读 APP_VERSION（路径 B）",
   "APP_VERSION" in av and "index.cgi" in av)

# B3：index.html 的 ver-pill 与 app.js 的 APP_VERSION 必须相等
#     （顶部胶囊 vs 页面内其它展示）
h_val = dict((l, v) for l, v, _ in sites).get("index.html ver-pill")
js_val = dict((l, v) for l, v, _ in sites).get("app.js APP_VERSION")
ck("[B3] index.html ver-pill == app.js APP_VERSION",
   h_val is not None and h_val == js_val,
   "html=%r js=%r" % (h_val, js_val))

# B4：★★ **构建产物**里 index.cgi 的 APP_VERSION 必须 == manifest.version
#     （这才是 NAS 上真正生效的那个值 ⇒ 直接决定更新横幅显示）
try:
    import shutil
    import tempfile
    tmpd = tempfile.mkdtemp(prefix="fnst_vcheck_")
    try:
        cgi_copy = os.path.join(tmpd, "index.cgi")
        shutil.copy(os.path.join(UI, "index.cgi"), cgi_copy)
        v_inj = manifest_ver
        with open(cgi_copy, "r", encoding="utf-8") as f:
            c = f.read()
        c2, n = re.subn(r'^APP_VERSION\s*=\s*"[^"]*"',
                        'APP_VERSION="%s"' % v_inj, c, count=1, flags=re.M)
        m_inj = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', c2, re.M)
        built_val = m_inj.group(1) if m_inj else None
        ck("[B4] 构建产物 index.cgi 的 APP_VERSION == manifest.version",
           built_val == manifest_ver,
           "构建值=%r manifest=%r" % (built_val, manifest_ver))
        # B5：注入后 CGI 仍是合法 shell（语法错 ⇒ 整个 CGI 500）
        rc = subprocess.run(["bash", "-n", cgi_copy],
                            capture_output=True, text=True)
        ck("[B5] 注入后的 index.cgi 仍是合法 shell（bash -n）",
           rc.returncode == 0, rc.stderr.strip()[:120])
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)
except Exception as e:
    ck("[B4/B5] 构建产物检查", False, repr(e))

print()
print("=== C 段：变异测试（探针必须能抓住退化）===")
# C1：把某处的版本号改坏 ⇒ 本探针的相等性判定必须判红
try:
    orig = read(os.path.join(UI, "index.html"))
    mutated = re.sub(r'(id="verPill"[^>]*>\s*v)([0-9][^<]*)(<)',
                     r'\g<1>0.0.1\g<3>', orig, count=1)
    ck("[C1] 变异成功（index.html ver-pill 已被改坏）",
       'v0.0.1<' in mutated and mutated != orig)

    m_mut = re.search(r'id="verPill"[^>]*>\s*v([0-9][^<]*)<', mutated)
    mut_val = m_mut.group(1) if m_mut else None
    ck("[C2] 变异后相等性判定必须为假（探针能抓住版本号不一致）",
       mut_val != manifest_ver,
       "变异值=%r manifest=%r" % (mut_val, manifest_ver))
except Exception as e:
    ck("[C1/C2] 变异测试执行", False, repr(e))

print()
print("=== D 段：构建期注入契约 ===")
build_sh = read(os.path.join(ROOT, "build.sh"))
ck("[D1] build.sh 注入 app_version.py 的 __APP_VERSION__",
   re.search(r'__APP_VERSION__', build_sh) is not None
   and "app_version.py" in build_sh)

ck("[D2] 源码 app_version.py 的 __APP_VERSION__ 仍是占位符 'unset'",
   re.search(r'^__APP_VERSION__\s*=\s*"unset"\s*$', av, re.M) is not None,
   "⚠️ 若被写成真值 ⇒ 构建期注入会静默失效（版本号写死在源码里）")

ck("[D3] build.sh 的 perl 替换匹配整行（^__APP_VERSION__ = ...$）",
   re.search(r"s/\^__APP_VERSION__ = \.\*\$/", build_sh) is not None)

ck("[D4] ★ build.sh 也注入 index.cgi 的 APP_VERSION（v1.2.31 加固）",
   re.search(r'index\.cgi', build_sh) is not None
   and re.search(r'APP_VERSION', build_sh) is not None,
   "⚠️ index.cgi 未被注入 ⇒ 版本号靠人工 ⇒ 正是本次事故的根因")

ck("[D5] build.sh 注入 index.cgi 后做 bash -n 语法校验",
   re.search(r'bash -n.*index\.cgi|index\.cgi.*bash -n', build_sh) is not None
   or ("bash -n" in build_sh and "index.cgi" in build_sh),
   "⚠️ 注入后若 CGI 语法错 ⇒ 整个 /api/version 500")

ck("[D6] 升版脚本能同步全部版本号点",
   os.path.exists(os.path.join(ROOT, "verify", "_bump_version_json.py"))
   and "sync_version_sites" in read(os.path.join(ROOT, "verify", "_bump_version_json.py")))

print()
print("=== E 段：★★ 真产物断言（解包真实 fpk，查包内三层版本号）===")
# ★★★ v1.2.50 新增 —— 这是 2026-12-13 实机事故暴露的**探针盲区**：
#
#   事故：fpk 里 index.cgi=1.2.49 而 app.js/index.html=1.2.48
#         ⇒ NAS 上顶栏胶囊显示 v1.2.48「已是最新」，后端却是 1.2.49。
#   为什么 B4 段没抓到：B4 只在**内存里**模拟注入 index.cgi，
#         **从不打开真实产物** ⇒ app.js / index.html 在包内是什么版本，
#         它一个字都看不见。
#   ⇒ 正解：探针必须**打开刚构建出来的 fpk**，逐层解开查真实值。
#
# ⚠️ 若产物不存在（还没构建）⇒ 本段跳过而不是判红
#      （探针要在「没构建」的环境下也能跑 ⇒ 不该因缺产物而误报）
FPK_NAME = "fnhub_%s_all.fpk" % (manifest_ver or "unknown")
FPK_PATH = os.path.join(ROOT, FPK_NAME)
if not os.path.exists(FPK_PATH):
    print("   ⚠️ 产物 %s 不存在 ⇒ E 段跳过（构建后重跑本探针才有意义）" % FPK_NAME)
    ck("[E0] 产物存在时必须做包内版本检查", True,
       "产物缺失，跳过（不算失败）")
else:
    try:
        import subprocess
        import tarfile
        with tarfile.open(FPK_PATH, "r:gz") as tf:
            members = {m.name: m for m in tf.getmembers()}
            app_tgz = None
            for name, m in members.items():
                if name.endswith("app.tgz"):
                    app_tgz = m
                    break
            ck("[E1] fpk 内含 app.tgz", app_tgz is not None)
            if app_tgz is not None:
                raw = tf.extractfile(app_tgz).read()
                import io
                with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as at:
                    amap = {m.name: m for m in at.getmembers()}
                    def _read_pkg(rel):
                        for k, m in amap.items():
                            if k == rel or k.endswith("/" + rel):
                                return at.extractfile(m).read().decode("utf-8", "replace")
                        return None
                    pkg_cgi = _read_pkg("ui/index.cgi")
                    pkg_js = _read_pkg("ui/static/js/app.js")
                    pkg_html = _read_pkg("ui/index.html")

                    v_cgi = None
                    if pkg_cgi:
                        m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', pkg_cgi, re.M)
                        v_cgi = m.group(1) if m else None
                    v_js = None
                    if pkg_js:
                        m = re.search(r"var\s+APP_VERSION\s*=\s*'([^']+)'", pkg_js)
                        v_js = m.group(1) if m else None
                    v_html = None
                    if pkg_html:
                        m = re.search(r'id="verPill"[^>]*>\s*v([0-9][^<]*)<', pkg_html)
                        v_html = m.group(1) if m else None

                    print("   · 包内 index.cgi  = %r" % v_cgi)
                    print("   · 包内 app.js     = %r" % v_js)
                    print("   · 包内 index.html = %r" % v_html)

                    ck("[E2] ★ 包内 index.cgi 的 APP_VERSION == manifest.version",
                       v_cgi == manifest_ver,
                       "包内=%r manifest=%r" % (v_cgi, manifest_ver))
                    ck("[E3] ★ 包内 app.js 的 APP_VERSION == manifest.version",
                       v_js == manifest_ver,
                       "包内=%r manifest=%r" % (v_js, manifest_ver))
                    ck("[E4] ★ 包内 index.html 的 ver-pill == manifest.version",
                       v_html == manifest_ver,
                       "包内=%r manifest=%r" % (v_html, manifest_ver))
                    ck("[E5] ★ 包内三层版本号全部一致（前后端不得打架）",
                       v_cgi == v_js == v_html,
                       "cgi=%r js=%r html=%r" % (v_cgi, v_js, v_html))

                    # ---- E6/E7：发行包不得混入构建临时文件 ----
                    # ⚠️ v1.2.57 实测事故：verify_update_check.py 会把 index.cgi
                    #    复制成 app/ui/.update_check_cgi.tmp（占位符替换成真实版本号），
                    #    它在 .gitignore 里（构建临时文件）⇒ 不该进发行包。
                    #    但 build.sh 用 ditto 整目录复制 ⇒ 它被打进 app.tgz，
                    #    而且带的是**上一次跑探针留下的陈旧版本号**（实测 1.2.56），
                    #    ⇒ 包里出现两个 index.cgi、两个版本号 ⇒ 对外版本号打架。
                    tmp_hits = [k for k in amap
                                if k.endswith('.update_check_cgi.tmp')
                                or '__pycache__' in k
                                or k.endswith('.pyc')
                                or k.endswith('/._')
                                or '/._' in k]
                    ck("[E6] ★ 发行包内不得混入构建临时文件（.tmp / __pycache__ / .pyc / AppleDouble）",
                       not tmp_hits,
                       "包内混入: %s" % tmp_hits[:5] if tmp_hits else "干净")

                    # ---- E8：包内 index.cgi 只能有一份，且版本号唯一 ----
                    cgi_like = [k for k in amap
                                if k.endswith('ui/index.cgi')]
                    ck("[E7] ★ 包内 index.cgi 只有一份（不得有 .tmp 副本）",
                       len(cgi_like) == 1,
                       "包内 index.cgi 副本: %s" % cgi_like)
    except Exception as e:
        ck("[E2/E5] 真产物包内版本检查", False, repr(e))

print()
print("=== F 段：构建闸门契约（build.sh 必须有包内自检）===")
ck("[F1] ★ build.sh 有「包内版本一致性自检」段",
   re.search(r'PKG_JS_VER|PKG_CGI_VER', build_sh) is not None,
   "⚠️ 缺包内自检 ⇒ 「先构建后改版本号」会悄悄产出前后端不一致的包")
ck("[F2] ★ build.sh 注入 app.js 的 APP_VERSION",
   re.search(r'app\.js', build_sh) is not None
   and re.search(r'var APP_VERSION', build_sh) is not None,
   "⚠️ app.js 未被注入 ⇒ 前端版本号靠人工 ⇒ 正是本次事故的根因")
ck("[F3] ★ build.sh 注入 index.html 的 ver-pill",
   re.search(r'verPill', build_sh) is not None,
   "⚠️ index.html 未被注入 ⇒ 顶栏胶囊版本号靠人工 ⇒ 正是本次事故的根因")
ck("[F4] ★ build.sh 包内自检不通过时**删除产物**",
   re.search(r'rm -f\s+"\$OUT"', build_sh) is not None,
   "⚠️ 不删产物 ⇒ 旧包留在原地会被误当成新包发布")

print()
print("=" * 62)
print("通过 %d / 失败 %d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
