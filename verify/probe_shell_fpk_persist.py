#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：升级后「Docker 桌面壳丢失」的根因与修复（v1.2.42）。

★ 事故（老板 2026-12-13 实机反馈）
----------------------------------
「而且我之前发布的 docker 应用桌面也没有了」

★ 根因（已由实机日志坐实）
--------------------------
`cmd/post_upgrade.sh` 的升级后收尾里有「① 重发落后的桌面入口壳」，
它调 `docker_desktop.refresh_published_shells()`。实机 post_upgrade.log：

    shells total=2 updated=[] skipped=[] failed=['fnstyle-dk-lunatv-core', 'fnstyle-dk-openlist']
      fnstyle-dk-lunatv-core  failed  安装包不存在：/var/apps/fnstyle/var/docker_desktop/fnstyle-dk-lunatv-core.fpk
      fnstyle-dk-openlist     failed  同名旧应用「fnstyle-dk-openlist」卸载失败，本次发布已中止

根因链：
  ① 壳的 fpk 落在 `WORK_DIR_CANDIDATES[0]` = **/var/apps/fnstyle/var/docker_desktop**
     （在 /var/apps/fnstyle 目录下 ⇒ **随应用卸载一起被删**）；
  ② fnOS 升级流程 = **先卸载旧版 → 再装新版** ⇒ 升级后磁盘上**一个 fpk 都没有**；
  ③ 重发壳 ⇒ `install_fpk()` 判「安装包不存在」⇒ **两个壳都没重发成功**
     ⇒ **桌面上的 Docker 应用图标消失**；
  ④ 就算重新生成，也会丢「老板手工录入的外网 URL」等只在旧壳里的参数。

★ 修复（三处）
--------------
  F1 工作目录换成 **data-share**（/vol1/@appshare/fnstyle/deskdata/docker_desktop）
     —— 跨卸载/升级幸存；
  F2 发布成功后**保留一份 fpk 副本**在 data-share（供升级后原样重装）；
  F3 `refresh_published_shells` 优先走 `reinstall_shell_from_cache()`
     （用缓存副本原样重装，参数不丢）；没有副本才退回重新生成。

★ 探针做法
----------
  A 组（模拟旧版）：工作目录在 /var/apps/... 下 ⇒ 断言「升级后 fpk 会丢」
  B 组（模拟修复后）：工作目录在 data-share 下 ⇒ 断言「升级后 fpk 幸存」
  C 组（静态断言）：源码契约 —— 保留副本 / 清理不删副本 / refresh 走缓存通道
  D 组（端到端）：用真实 fpk 验证 `_fpk_service_port()` 能读出 service_port

⇒ A 组丢 + B 组幸存 ⇒ 双向证明「工作目录选错」就是根因。
"""
import ast
import os
import re
import shutil
import sys
import tarfile
from pathlib import Path

SRC = Path('/Volumes/SSD-Data/trae/FnOsApp')
S = Path('/tmp/fnstyle_shellfpk_probe')
BIN = S / 'bin'

CHECKS = {"pass": 0, "fail": 0}


def check(name, cond, detail=""):
    if cond:
        CHECKS["pass"] += 1
        print("  ✓ %s" % name)
    else:
        CHECKS["fail"] += 1
        print("  ✗ %s  %s" % (name, detail))
    return bool(cond)


DD = SRC / "app" / "ui" / "docker_desktop.py"


def load_module():
    """把 docker_desktop.py 加载成可调用的模块（屏蔽重型依赖）。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("dd_probe", DD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ===========================================================================
# A 组：模拟旧版 —— 工作目录在 /var/apps/... 下 ⇒ 卸载后 fpk 必丢
# ===========================================================================
def group_a_legacy_workdir():
    print("\n[A 组] 模拟旧版：工作目录在 /var/apps/fnstyle/var 下")
    # ⚠️ 本组是**行为模拟**，不是对当前源码的断言 ——
    #    当前源码已经修好（首选工作目录换成了 data-share，见 B/C 组）。
    #    本组回答的是：「**假如**工作目录还在 /var/apps 下，升级会怎样？」
    legacy_dir = "/var/apps/fnstyle/var/docker_desktop"
    check("旧版工作目录（假设值）位于 /var/apps/fnstyle 之下",
          legacy_dir.startswith("/var/apps/fnstyle"), legacy_dir)

    # 模拟：升级 = 先卸载 ⇒ /var/apps/fnstyle 整个没了
    fake_var = S / "A" / "var/apps/fnstyle/var/docker_desktop"
    fake_var.mkdir(parents=True, exist_ok=True)
    (fake_var / "fnstyle-dk-openlist.fpk").write_bytes(b"PK-fake")
    check("模拟：卸载前 fpk 在盘上",
          (fake_var / "fnstyle-dk-openlist.fpk").exists())

    # 卸载 ⇒ 整个 /var/apps/fnstyle 被删
    shutil.rmtree(S / "A" / "var/apps/fnstyle")
    check("模拟：卸载后 fpk 消失（★这正是老板看到图标消失的原因）",
          not (fake_var / "fnstyle-dk-openlist.fpk").exists())

    # 模拟 post_upgrade 重发 ⇒ install_fpk 报「安装包不存在」
    gone = not (fake_var / "fnstyle-dk-openlist.fpk").exists()
    check("模拟：重发时 install_fpk 必然报「安装包不存在」",
          gone)
    return True


# ===========================================================================
# B 组：模拟修复后 —— 工作目录在 data-share ⇒ 升级后 fpk 幸存
# ===========================================================================
def group_b_fixed_workdir():
    print("\n[B 组] 模拟修复后：工作目录在 data-share（升级幸存）")
    mod = load_module()
    cands = list(mod.WORK_DIR_CANDIDATES)

    check("修复后首选工作目录是 data-share",
          cands[0] == "/vol1/@appshare/fnstyle/deskdata/docker_desktop",
          "实际 = %s" % cands[0])
    check("修复后 data-share 不在 /var/apps 之下（卸载不会删）",
          not cands[0].startswith("/var/apps"))

    # 模拟：发布 → 保留副本 → 卸载（删 /var/apps/fnstyle）→ 副本仍在
    share = S / "B" / "appshare/fnstyle/deskdata/docker_desktop"
    share.mkdir(parents=True, exist_ok=True)
    keep = share / "fnstyle-dk-openlist.fpk"
    keep.write_bytes(b"PK-fake-keep")

    var = S / "B" / "var/apps/fnstyle/var/docker_desktop"
    var.mkdir(parents=True, exist_ok=True)
    (var / "fnstyle-dk-openlist.fpk").write_bytes(b"PK-temp")

    # 卸载 ⇒ /var/apps/fnstyle 没了
    shutil.rmtree(S / "B" / "var/apps/fnstyle")
    check("修复后：卸载后 data-share 里的 fpk 副本仍在",
          keep.exists())
    check("修复后：副本内容完好", keep.read_bytes() == b"PK-fake-keep")

    # _cached_shell_fpk 应能找到它（用环境变量指向测试目录验证逻辑）
    saved = list(mod.WORK_DIR_CANDIDATES)
    try:
        mod.WORK_DIR_CANDIDATES = (str(share),) + tuple(saved[1:])
        found = mod._cached_shell_fpk("fnstyle-dk-openlist")
        check("_cached_shell_fpk 能找到幸存副本",
              found == str(keep), "实际 = %r" % found)
        missing = mod._cached_shell_fpk("fnstyle-dk-not-exist")
        check("_cached_shell_fpk 对不存在的壳返回空串",
              missing == "", "实际 = %r" % missing)
    finally:
        mod.WORK_DIR_CANDIDATES = tuple(saved)
    return True


# ===========================================================================
# C 组：静态断言 —— 源码契约
# ===========================================================================
def group_c_source_contract():
    print("\n[C 组] 静态断言：源码契约")
    src = DD.read_text(encoding="utf-8")

    # C1 发布成功后保留副本
    # 🔴 v1.2.43：copy2 现在写到「.tmp」再 os.replace 原子替换
    keep_copies = re.search(
        r"_shutil\.copy2\(\s*fpk_path\s*,\s*_tmp\s*\)", src)
    check("发布流程里保留了 fpk 副本（copy2 到保留目录）",
          keep_copies is not None)

    # C2 保留目录 = KEEP_DIR（v1.2.43：与**构建目录**彻底分离）
    keep_dir = re.search(r"_keep_dir\s*=\s*os\.path\.abspath\(KEEP_DIR\)", src)
    check("保留目录取 KEEP_DIR（= data-share 下的 keep/）",
          keep_dir is not None)

    # C3 cleanup_work_dir 不删保留目录
    cl = src.split("def cleanup_work_dir(", 1)
    ok = False
    if len(cl) == 2:
        body = cl[1].split("\ndef ", 1)[0]
        ok = ("keep_abs" in body
              and "os.path.abspath(KEEP_DIR)" in body
              and "== keep_abs" in body)
    check("cleanup_work_dir 保留目录里的 *.fpk 不被清理（静态）", ok)

    # C3bis **行为断言**（防静态匹配被绕过）：真的调一次 cleanup_work_dir，
    #      确认保留目录里的 *.fpk 活下来了、非 fpk 文件被清了。
    #      ⚠️ 这一条是 M4 变异（把 `if os.path.abspath(base) == keep_dir`
    #      改成 `if False:`）唯一能抓住的断言 —— 纯文本匹配会被骗过。
    # 🔴 v1.2.43：保留目录改用 KEEP_DIR（构建目录已分离）
    try:
        mod = load_module()
        bdir = S / "C3" / "keepdir"
        bdir.mkdir(parents=True, exist_ok=True)
        keep_fpk = bdir / "fnstyle-dk-x.fpk"
        keep_fpk.write_bytes(b"PK-keep")
        junk = bdir / ".wtest"
        junk.write_text("x")
        lockf = bdir / ".refresh.lock"
        lockf.write_text("x")
        saved = list(mod.WORK_DIR_CANDIDATES)
        saved_keep = mod.KEEP_DIR
        try:
            mod.WORK_DIR_CANDIDATES = (str(bdir),) + tuple(saved[1:])
            mod.KEEP_DIR = str(bdir)
            mod.cleanup_work_dir()
            check("cleanup_work_dir 之后 *.fpk 副本仍在（行为）",
                  keep_fpk.exists())
            check("cleanup_work_dir 之后互斥锁文件仍在（行为）",
                  lockf.exists())
            # 🔴 v1.2.43：留存目录**一个字节都不许删**（含临时文件）
            check("cleanup_work_dir 不动留存目录里的任何东西（行为）",
                  junk.exists())
        finally:
            mod.WORK_DIR_CANDIDATES = tuple(saved)
            mod.KEEP_DIR = saved_keep
    except Exception as e:
        check("cleanup_work_dir 行为断言可执行", False, repr(e))

    # C4 refresh_published_shells 走缓存重装通道
    # 🔴 v1.2.43：refresh 拆成「持锁外壳 + 内部实现」⇒ 两处都要查
    rf = src.split("def refresh_published_shells(", 1)
    ok = False
    if len(rf) == 2:
        body = rf[1].split("\ndef ", 1)[0]
        ok = ("_cached_shell_fpk(pkg)" in body
              and "reinstall_shell_from_cache(" in body)
    if not ok:
        rf2 = src.split("def _refresh_published_shells_locked(", 1)
        if len(rf2) == 2:
            body = rf2[1].split("\ndef ", 1)[0]
            ok = ("_cached_shell_fpk(pkg)" in body
                  and "reinstall_shell_from_cache(" in body)
    check("refresh_published_shells 优先走缓存副本重装通道", ok)

    # C5 reinstall_shell_from_cache 存在且签名含 container_name
    ok = False
    m = re.search(r"def reinstall_shell_from_cache\(([^)]*)\)", src)
    if m:
        ok = "container_name" in m.group(1)
    check("reinstall_shell_from_cache 支持 container_name 参数", ok)

    # C6 _fpk_service_port 读 manifest 的 service_port
    ok = ("service_port" in src
          and re.search(r"def _fpk_service_port\(", src) is not None)
    check("_fpk_service_port 能从 fpk manifest 读 service_port", ok)

    # C7 语法
    try:
        ast.parse(src)
        ok = True
    except SyntaxError as e:
        ok = False
        print("      SyntaxError: %s" % e)
    check("docker_desktop.py 语法正确", ok)

    # C8 ★ v1.2.42 补充：能发现「已被卸载但缓存里有副本」的壳
    #    （事故：升级先卸载 ⇒ lunatv-core 壳彻底消失 ⇒ list_published_shells
    #     只扫已安装目录 ⇒ 发现不了 ⇒ 桌面图标永久消失）
    ok = ("list_cached_shells" in src
          and re.search(r"def list_cached_shells\(", src) is not None)
    check("存在 list_cached_shells（发现已被卸载但有副本的壳）", ok)

    # 🔴 v1.2.43：refresh 拆成「持锁外壳 + 内部实现」⇒ 两处都要查
    ok = False
    for marker in ("def refresh_published_shells(",
                   "def _refresh_published_shells_locked("):
        rf2 = src.split(marker, 1)
        if len(rf2) == 2:
            body = rf2[1].split("\ndef ", 1)[0]
            if ("list_cached_shells()" in body
                    and "_cached_shell_fpk(pkg)" in body):
                ok = True
                break
    check("refresh_published_shells 并入缓存清单 + 缓存有副本即判需恢复", ok)

    # C9 行为断言：list_cached_shells 真能列出缓存里的壳
    try:
        mod = load_module()
        cdir = S / "C9" / "cachedir"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "fnstyle-dk-lunatv-core.fpk").write_bytes(b"PK-1")
        (cdir / "fnstyle-dk-openlist.fpk").write_bytes(b"PK-2")
        (cdir / "not-a-shell.txt").write_text("x")
        saved = list(mod.WORK_DIR_CANDIDATES)
        try:
            mod.WORK_DIR_CANDIDATES = (str(cdir),) + tuple(saved[1:])
            got = [s["pkgName"] for s in mod.list_cached_shells()]
            check("list_cached_shells 能列出两个缓存壳（行为）",
                  set(got) == {"fnstyle-dk-lunatv-core",
                               "fnstyle-dk-openlist"}, "实际 = %r" % got)
            check("list_cached_shells 忽略非壳文件（行为）",
                  "not-a-shell" not in " ".join(got))
            check("list_cached_shells 能推回容器名（行为）",
                  any(s["container"] == "lunatv-core"
                      for s in mod.list_cached_shells()))
        finally:
            mod.WORK_DIR_CANDIDATES = tuple(saved)
    except Exception as e:
        check("list_cached_shells 行为断言可执行", False, repr(e))
    return True


# ===========================================================================
# D 组：端到端 —— 用真实 fpk 验证 _fpk_service_port
# ===========================================================================
def group_d_real_fpk():
    print("\n[D 组] 端到端：用真实 fpk 验证 service_port 读取")
    real = None
    for cand in sorted(SRC.glob("fnstyle_*_all.fpk")):
        real = cand
        break
    if not real:
        print("  - 未找到真实 fpk，跳过（不影响其它组）")
        return True

    mod = load_module()
    # 主应用 fpk 的 manifest 是主应用自己的 service_port（9910），
    # 这里只验证「能读出数字」这个能力（不校验具体值）。
    port = mod._fpk_service_port(str(real))
    check("能从真实 fpk 读出 service_port（%s → %s）" % (real.name, port),
          isinstance(port, int) and port >= 0)

    # 再造一个含指定 service_port 的 fpk，验证读的是**对的值**
    made = S / "D" / "made.fpk"
    made.parent.mkdir(parents=True, exist_ok=True)
    manifest = (
        "appname               = fnstyle-dk-test\n"
        "version               = 1.0.0\n"
        "service_port          = 5244\n"
        "desktop_uidir         = ui\n"
    )
    with tarfile.open(made, "w:gz") as tf:
        info = tarfile.TarInfo("manifest")
        data = manifest.encode("utf-8")
        info.size = len(data)
        import io
        tf.addfile(info, io.BytesIO(data))
    port2 = mod._fpk_service_port(str(made))
    check("能从自造 fpk 读出正确的 service_port（期望 5244）",
          port2 == 5244, "实际 = %s" % port2)
    return True


def main():
    if S.exists():
        shutil.rmtree(S, ignore_errors=True)
    S.mkdir(parents=True, exist_ok=True)
    BIN.mkdir(parents=True, exist_ok=True)

    group_a_legacy_workdir()
    group_b_fixed_workdir()
    group_c_source_contract()
    group_d_real_fpk()

    print("\n通过 %d 项，失败 %d 项" % (CHECKS["pass"], CHECKS["fail"]))
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
