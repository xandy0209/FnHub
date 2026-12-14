#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统清理 —— 新增 5 类扫描器专项探针（v1.2.32）。

背景：
    老板实机反馈「分析系统清理中的分类全不全，如果不全请补充」。
    我在 NAS 上做了实机侦察（2026-12-10），发现原有 23 类**完全没覆盖**：
        G1  /usr/trim/logs/       36 个文件 · 1.6MB  fnOS 自身服务日志
        G2  /var/cache/apt/        5 个文件 · 120MB   APT 包下载缓存（最大一块）
        G2b /var/cache/man/        54 个文件 · 2.1MB  man 页索引缓存
        G3  /var/log/apps/*.gz     114 个文件 · 217KB 应用日志轮转归档
        G4  宿主 @appconf/@apphome/@apptemp 里「@appcenter 中没有」的卸载残留

    本探针在**本地沙箱**里验证这 5 类扫描器的判据正确性与安全性：
        [A] G1 fnOS 历史日志 —— 只认带日期后缀形态，活跃日志不动
        [B] G2 APT 包缓存   —— 只认白名单文件名，不碰 archives/partial 与 lock
        [C] G2b man 缓存    —— 只认 index.db / CACHEDIR.TAG
        [D] G3 应用日志轮转 —— 只删 .gz 归档，当前活跃 .log 不动
        [E] G4 宿主残留     —— 双证据（在 @app* 里 + 不在 @appcenter + 不被进程占用）
        [F] 路径形态白名单 —— 传不对形态的 path 一律拒绝
        [G] 保护名单       —— 宿主 @appcenter 本体永不可删
        [H] 注册一致性     —— KINDS/KIND_ORDER/SCANNERS/KIND_TIMEOUT 四者完全一致

跑法：
    python3 verify/probe_cleanup_new_kinds.py
"""
import importlib.util
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

PASS = []
FAIL = []


def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print("  ✓ %s" % name)
    else:
        FAIL.append(name)
        print("  ✗ %s  %s" % (name, extra))


def section(title):
    print("\n=== %s ===" % title)


def load_module():
    spec = importlib.util.spec_from_file_location(
        "cleanup_mod", os.path.join(UI, "cleanup.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


CL = load_module()

SB = None          # 沙箱根
ORIG = {}


def sb(*rel):
    return os.path.join(SB, *rel)


def write(rel, content=b"x" * 100, mtime=None):
    p = sb(*rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(content)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


def setup_sandbox():
    """搭沙箱，并把模块的常量指向沙箱路径。"""
    global SB
    SB = tempfile.mkdtemp(prefix="fnst_cleanup_kinds_")

    # --- G1: /usr/trim/logs ---
    write("usr/trim/logs/upnp_service_2026-12-03.log", b"a" * 236)
    write("usr/trim/logs/upnp_service_2026-12-04.log", b"b" * 236)
    write("usr/trim/logs/dockermgr.log", b"c" * 102297)          # 活跃，不该动
    write("usr/trim/logs/network_service.log", b"d" * 93241)     # 活跃，不该动
    write("usr/trim/logs/empty_dated_2026-12-01.log", b"")        # 0 字节，不算垃圾
    write("usr/trim/logs/ai_manager/x.log", b"e" * 10)            # 子目录里的，不该动

    # --- G2: /var/cache/apt ---
    write("var/cache/apt/pkgcache.bin", b"p" * 1000)
    write("var/cache/apt/srcpkgcache.bin", b"s" * 1000)
    write("var/cache/apt/archives/tailscale_1.104.7_amd64.deb", b"d" * 500)
    write("var/cache/apt/archives/lock", b"")                    # 锁文件，不该动
    write("var/cache/apt/archives/partial/half.deb", b"h" * 50)  # 下载中，不该动
    write("var/cache/apt/sources.list", b"src")                  # 不是缓存，不该动

    # --- G2b: /var/cache/man ---
    write("var/cache/man/pt_BR/index.db", b"i" * 200)
    write("var/cache/man/pt_BR/CACHEDIR.TAG", b"t" * 40)
    write("var/cache/man/sv/index.db", b"i" * 200)
    write("var/cache/man/sv/other.dat", b"o" * 10)               # 不该动

    # --- G3: /var/log/apps ---
    write("var/log/apps/fnhub.log-20261205.gz", b"g" * 300)
    write("var/log/apps/trim.docs.log-20261208.gz", b"g" * 400)
    write("var/log/apps/fnhub.log", b"active" * 100)           # 活跃，不该动
    write("var/log/apps/trim.docs.log", b"active" * 100)         # 活跃，不该动

    # --- G4: 宿主 /usr/local/apps/@app* ---
    write("usr/local/apps/@appcenter/fnhub/keep", b"k" * 10)          # 已安装
    write("usr/local/apps/@appcenter/trim.docs/keep", b"k" * 10)      # 已安装
    write("usr/local/apps/@appconf/fnhub/keep", b"k" * 10)          # 已安装 ⇒ 不动
    write("usr/local/apps/@appconf/qlink2desktop/gone", b"g" * 50)     # 未安装 ⇒ 残留
    write("usr/local/apps/@appconf/qlink2d.openlist1-179634/gone", b"g" * 50)
    write("usr/local/apps/@apphome/qlink2desktop/gone", b"g" * 50)
    write("usr/local/apps/@apptemp/qlink2desktop/gone", b"g" * 50)

    # 把模块的硬编码路径换成沙箱
    ORIG["_vol_prefixes"] = CL._vol_prefixes
    CL._vol_prefixes = lambda: [sb("vol1")]
    ORIG["list_volumes"] = CL.list_volumes
    CL.list_volumes = lambda: [sb("vol1")]
    ORIG["list_installed_apps"] = CL.list_installed_apps
    CL.list_installed_apps = lambda: {"fnhub", "trim.docs"}
    ORIG["proc_exe_apps"] = CL.proc_exe_apps
    CL.proc_exe_apps = lambda: set()
    # ★ v1.2.32：宿主应用根改成沙箱（否则 G4 会去扫真实 /usr/local/apps）
    ORIG["HOST_APP_ROOT"] = CL.HOST_APP_ROOT
    CL.HOST_APP_ROOT = sb("usr/local/apps")
    ORIG["KIND_PROTECT_EXEMPT"] = dict(CL.KIND_PROTECT_EXEMPT)
    CL.KIND_PROTECT_EXEMPT = dict(CL.KIND_PROTECT_EXEMPT)
    for k, (pref, depth) in CL.KIND_PROTECT_EXEMPT.items():
        CL.KIND_PROTECT_EXEMPT[k] = (
            tuple((sb(p.lstrip("/")) + "/" if p.startswith("/usr/local/apps") else p)
                  for p in pref),
            depth)


def teardown_sandbox():
    for k, v in ORIG.items():
        setattr(CL, k, v)
    if SB and os.path.isdir(SB):
        shutil.rmtree(SB, ignore_errors=True)


def names(items):
    return sorted(os.path.basename(it["path"]) for it in items)


# ===========================================================================
setup_sandbox()

section("A. G1 fnOS 历史日志（只认带日期后缀形态）")
# ===========================================================================
items = CL._scan_trim_log(sb("usr/trim/logs"))
nm = names(items)
check("G1 只认 *_YYYY-MM-DD.log", set(nm) == {
    "upnp_service_2026-12-03.log", "upnp_service_2026-12-04.log"}, nm)
check("G1 活跃日志 dockermgr.log 不动", "dockermgr.log" not in nm)
check("G1 活跃日志 network_service.log 不动", "network_service.log" not in nm)
check("G1 0 字节不算垃圾", "empty_dated_2026-12-01.log" not in nm)
check("G1 子目录里的文件不动", "x.log" not in nm)
check("G1 全部 safe", all(it["risk"] == "safe" for it in items))
check("G1 体积正确", all(it["size"] > 0 for it in items))

# ===========================================================================
section("B. G2 APT 包缓存（只认白名单文件名）")
# ===========================================================================
items = CL._scan_pkg_cache(sb("var/cache/apt"))
nm = sorted(os.path.relpath(it["path"], sb("var/cache/apt")) for it in items)
check("G2 认 pkgcache.bin", "pkgcache.bin" in nm, nm)
check("G2 认 srcpkgcache.bin", "srcpkgcache.bin" in nm, nm)
check("G2 认 archives/*.deb",
      "archives/tailscale_1.104.7_amd64.deb" in nm, nm)
check("G2 不碰 archives/lock", "archives/lock" not in nm, nm)
check("G2 不碰 archives/partial", not any("partial" in x for x in nm), nm)
check("G2 不碰 sources.list", "sources.list" not in nm, nm)
check("G2 全部 safe", all(it["risk"] == "safe" for it in items))

# ===========================================================================
section("C. G2b man 页缓存（只认 index.db / CACHEDIR.TAG）")
# ===========================================================================
items = CL._scan_man_cache(sb("var/cache/man"))
nm = sorted(os.path.relpath(it["path"], sb("var/cache/man")) for it in items)
check("G2b 认 pt_BR/index.db", "pt_BR/index.db" in nm, nm)
check("G2b 认 pt_BR/CACHEDIR.TAG", "pt_BR/CACHEDIR.TAG" in nm, nm)
check("G2b 认 sv/index.db", "sv/index.db" in nm, nm)
check("G2b 不碰 other.dat", "sv/other.dat" not in nm, nm)
check("G2b 全部 safe", all(it["risk"] == "safe" for it in items))

# ===========================================================================
section("D. G3 应用日志轮转（只删 .gz 归档）")
# ===========================================================================
items = CL._scan_app_log_rotate(sb("var/log/apps"))
nm = names(items)
check("G3 认 *.log-YYYYMMDD.gz", set(nm) == {
    "fnhub.log-20261205.gz", "trim.docs.log-20261208.gz"}, nm)
check("G3 当前活跃 .log 不动", "fnhub.log" not in nm)
check("G3 当前活跃 .log 不动", "trim.docs.log" not in nm)
check("G3 全部 safe", all(it["risk"] == "safe" for it in items))

# ===========================================================================
section("E. G4 宿主卸载残留（双证据）")
# ===========================================================================
items = CL._scan_host_conf_residue()
rel = sorted(os.path.relpath(it["path"], sb("usr/local/apps")) for it in items)
check("G4 认 @appconf 里的卸载残留",
      "@appconf/qlink2desktop" in rel, rel)
check("G4 认 @appconf 里的 qlink2d.openlist1-179634",
      "@appconf/qlink2d.openlist1-179634" in rel, rel)
check("G4 认 @apphome 里的卸载残留",
      "@apphome/qlink2desktop" in rel, rel)
check("G4 认 @apptemp 里的卸载残留",
      "@apptemp/qlink2desktop" in rel, rel)
check("G4 已安装应用不动", "@appconf/fnhub" not in rel, rel)
check("G4 全部 safe", all(it["risk"] == "safe" for it in items))

# 证据②：进程占用 ⇒ 不动
CL.proc_exe_apps = lambda: {"qlink2desktop"}
items2 = CL._scan_host_conf_residue()
rel2 = sorted(os.path.relpath(it["path"], sb("usr/local/apps")) for it in items2)
check("G4 被进程占用的应用不动",
      not any("qlink2desktop" in x for x in rel2), rel2)
CL.proc_exe_apps = lambda: set()

# ===========================================================================
section("F. 路径形态白名单（传不对形态一律拒绝）")
# ===========================================================================
CASES = [
    ("sys_trim_log", "/usr/trim/logs/upnp_service_2026-12-03.log", True),
    ("sys_trim_log", "/usr/trim/logs/dockermgr.log", False),
    ("sys_trim_log", "/usr/trim/logs/sub/x_2026-12-03.log", False),
    ("sys_trim_log", "/etc/passwd", False),
    ("sys_pkg_cache", "/var/cache/apt/pkgcache.bin", True),
    ("sys_pkg_cache", "/var/cache/apt/srcpkgcache.bin", True),
    ("sys_pkg_cache", "/var/cache/apt/archives/x.deb", True),
    ("sys_pkg_cache", "/var/cache/apt/archives/lock", False),
    ("sys_pkg_cache", "/var/cache/apt/archives/partial/x.deb", False),
    ("sys_pkg_cache", "/var/cache/apt/sources.list", False),
    ("sys_pkg_cache", "/etc/shadow", False),
    ("sys_man_cache", "/var/cache/man/pt_BR/index.db", True),
    ("sys_man_cache", "/var/cache/man/pt_BR/CACHEDIR.TAG", True),
    ("sys_man_cache", "/var/cache/man/pt_BR/other.dat", False),
    ("sys_man_cache", "/var/cache/man/index.db", False),
    ("sys_app_log_rotate", "/var/log/apps/a.log-20261203.gz", True),
    ("sys_app_log_rotate", "/var/log/apps/a.log", False),
    ("sys_app_log_rotate", "/var/log/apps/sub/a.log-20261203.gz", False),
    ("sys_app_log_rotate", "/etc/hosts", False),
    ("app_host_conf_residue", sb("usr/local/apps/@appconf/qlink2desktop"), True),
    ("app_host_conf_residue", sb("usr/local/apps/@apphome/qlink2desktop"), True),
    ("app_host_conf_residue", sb("usr/local/apps/@appconf/sub/x"), False),
    ("app_host_conf_residue", sb("usr/local/apps/@appcenter/fnhub"), False),
    ("app_host_conf_residue", sb("vol1/@appconf/x"), False),
]
for kind, path, want in CASES:
    got, _reason = CL._path_allowed(kind, path)
    check("形态 %s %s ⇒ %s" % (kind, path, "放行" if want else "拒绝"),
          got == want, "实际=%s" % got)

# ===========================================================================
section("G. 保护名单（宿主 @appcenter 本体永不可删）")
# ===========================================================================
for kind, path in [
    ("app_host_conf_residue", sb("usr/local/apps/@appcenter/fnhub")),
    ("app_host_conf_residue", sb("usr/local/apps/@appcenter")),
]:
    got, reason = CL._path_allowed(kind, path)
    check("保护 %s %s" % (kind, path), got is False, reason)

# ===========================================================================
section("H. 注册一致性（四张表必须完全对齐）")
# ===========================================================================
ks = set(CL.KINDS)
check("KINDS == KIND_ORDER", ks == set(CL.KIND_ORDER),
      "差=%s" % (ks ^ set(CL.KIND_ORDER)))
check("KINDS == SCANNERS", ks == set(CL.SCANNERS),
      "差=%s" % (ks ^ set(CL.SCANNERS)))
check("KINDS == KIND_TIMEOUT", ks == set(CL.KIND_TIMEOUT),
      "差=%s" % (ks ^ set(CL.KIND_TIMEOUT)))
check("KIND_ORDER 无重复", len(CL.KIND_ORDER) == len(set(CL.KIND_ORDER)))
check("KIND_ORDER 覆盖全部 kind", set(CL.KIND_ORDER) == ks)
for k in ("sys_trim_log", "sys_pkg_cache", "sys_man_cache",
          "sys_app_log_rotate", "app_host_conf_residue"):
    check("新类 %s 在 KIND_ORDER 里" % k, k in CL.KIND_ORDER)
    check("新类 %s 在 SCANNERS 里" % k, k in CL.SCANNERS)
    check("新类 %s 有独立超时" % k, k in CL.KIND_TIMEOUT)
    check("新类 %s 在 KINDS 里" % k, k in CL.KINDS)

# api_kinds 能吐出来
res = CL.api_kinds()
kinds_out = {k["kind"] for k in res["kinds"]}
check("api_kinds 吐出全部 24 类", len(res["kinds"]) == 24, len(res["kinds"]))
check("api_kinds 含新类",
      {"sys_trim_log", "sys_pkg_cache", "sys_man_cache",
       "sys_app_log_rotate", "app_host_conf_residue"} <= kinds_out)
groups_out = {g["key"] for g in res["groups"]}
# ★ v1.2.35：AI 组已移除 ⇒ 3 组（app/docker/system）
check("api_kinds 分组为 3 组（AI 组已下线）",
      groups_out == {"app", "docker", "system"}, groups_out)
# ★ v1.2.35：AI 类不再出现在 api_kinds 里
check("api_kinds 不再含 AI 类",
      not any(k.startswith("ai_") for k in kinds_out),
      sorted(k for k in kinds_out if k.startswith("ai_")))

# ===========================================================================
teardown_sandbox()

print("\n" + "=" * 62)
print("新增类别探针：通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("\n失败项：")
    for f in FAIL:
        print("  ✗ %s" % f)
print("=" * 62)
sys.exit(1 if FAIL else 0)
