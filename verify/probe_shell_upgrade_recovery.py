#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：升级后 Docker 桌面壳丢失的**第二层根因**（v1.2.43）。

★★ 为什么要有这个探针（v1.2.42 的探针不够）
----------------------------------------------
v1.2.42 的 `probe_shell_fpk_persist.py` 验证的是「工作目录选在 data-share
⇒ fpk 副本跨升级幸存」。但**实机跑完 v1.2.42 后又发现它根本没生效**：

    实机 2026-12-13 12:04（v1.2.42 已装在 NAS 上）实测：
      /vol1/@appshare/fnstyle/deskdata/docker_desktop/  —— **空目录**，
      一个 fpk 副本都没有。
      post_upgrade.log:
        fnstyle-dk-openlist failed 安装包不存在：.../docker_desktop/fnstyle-dk-openlist.fpk

⇒ 说明「保留副本」这一步**执行了，但副本被自己删掉了**。

★ 三个真实缺陷（本探针逐条验证）
--------------------------------
  B1 【致命·v1.2.42 引入】「保留副本」把副本自己删了：
     fpk_path   = _resolve_work_dir()/<pkg>.fpk
     _keep_path = WORK_DIR_CANDIDATES[0]/<pkg>.fpk
     ⇒ 工作目录**就是**副本目录 ⇒ 两个路径**完全相同**
     ⇒ copy2(同文件, 同文件) 不报错但也没多出文件
     ⇒ os.remove(fpk_path) 把刚"保留"的副本**自己删了**
     ⇒ 实机后果：data-share 目录永远是空的
     ⇒ v1.2.43 修复：**构建目录与留存目录彻底分离**
         （BUILD_DIR_CANDIDATES / KEEP_DIR）⇒ 不可能自删、不可能互相覆盖

  B2 【并发】升级时两条路**同时**跑 refresh_published_shells：
     · post_upgrade.sh  后台体（延迟 6s）
     · repair_shells.sh 后台体（延迟 8s）
     实机 12:04 两份日志**同一秒**各对 trackferry 装了一次
     ⇒ 两个进程同时「卸载→安装」⇒ 互相踩踏
     ⇒ 实机报错：install-fpk 满屏 "Verifying files." 进度条 ⇒ 失败
     ⇒ openlist 因「卸载失败（对方正在卸）」中止 ⇒ **两个壳都没重发成功**
     ⇒ 修复：flock 互斥锁

  B3 【老用户无解】v1.2.42 才开始留副本 ⇒ **所有老版本发布的壳都没有副本**
     ⇒ 光扫缓存目录，老用户的壳**一个都发现不了**
     ⇒ 底牌：appcenter 把 fpk 解包到
        /vol1/appcenter-downloads/<pkg>-<ver>-tpk/  ← **就是壳的完整解包形态**
        （实测含 manifest / app.tgz / cmd / config / wizard / ICON*.PNG）
       ⇒ 可以**重新打包**回 fpk ⇒ 老用户的壳也能原样恢复
     ⇒ 实机 12:04 铁证：/vol1/appcenter-downloads/ 下确实有
        fnstyle-dk-lunatv-core-1.2.42-tpk / fnstyle-dk-openlist-1.2.42-tpk / ...

★ 探针做法
----------
  A 组（B1 行为）：真造「构建目录 / 留存目录」⇒ 断言副本**幸存**且不被覆盖
  B 组（B1 静态）：源码契约 —— 目录分离 / 原子替换 / 无自删
  C 组（B2 行为）：真并发起两个 refresh ⇒ 断言互斥生效（不重叠）
  D 组（B3 行为）：造一个 -tpk 残留目录 ⇒ 断言能重打包成可安装的 fpk
  E 组（B3 行为）：list_cached_shells 能发现「只有 tpk 残留」的壳
"""
import ast
import os
import re
import shutil
import subprocess
import sys
import tarfile
import textwrap
import time
from pathlib import Path

SRC = Path('/Volumes/SSD-Data/trae/FnOsApp')
S = Path('/tmp/fnstyle_shell_recovery_probe')

CHECKS = {"pass": 0, "fail": 0}


def check(name, cond, detail=""):
    if cond:
        CHECKS["pass"] += 1
        print("  ✓ %s" % name)
    else:
        CHECKS["fail"] += 1
        print("  ✗ %s  %s" % (name, detail))
    return bool(cond)


def load_module(name="dd_recovery"):
    """把 docker_desktop.py 加载成一个独立模块（隔离其全局状态）。"""
    src = (SRC / "app" / "ui" / "docker_desktop.py").read_text(encoding="utf-8")
    mod = type(sys)("dd_recovery")
    mod.__file__ = str(SRC / "app" / "ui" / "docker_desktop.py")
    exec(compile(src, "docker_desktop.py", "exec"), mod.__dict__)
    return mod


def _extract_keep_block(src):
    """抽出 publish_to_desktop 里「保留 fpk 副本」那一段源码（含缩进）。

    ★ 必须抽**真代码行**，不能被注释骗过 ⇒ 起点用「_keep_dir = 」这行
       （注释里写的是 WORK_DIR_CANDIDATES[0]，真代码写的是 KEEP_DIR）。
    """
    lines = src.split("\n")
    start = None
    for i, ln in enumerate(lines):
        if re.match(r"\s*_keep_dir\s*=\s*", ln) and "KEEP_DIR" in ln:
            # 往上找这段 try 的起点
            for j in range(i, -1, -1):
                if lines[j].strip() == "try:" and \
                        "os.path.exists(fpk_path)" in lines[j + 1]:
                    start = j
                    break
            break
    if start is None:
        return ""
    base_indent = len(lines[start]) - len(lines[start].lstrip())
    out = []
    i = start
    n = len(lines)
    while i < n:
        ln = lines[i]
        if out:
            ind = len(ln) - len(ln.lstrip())
            if ln.strip() and ind < base_indent:
                break
            # ★ 外层 `except Exception:` + `pass` 是这段的**结尾**
            #   （它的缩进比 try 少一级 ⇒ 靠缩进判不出来，必须显式认）
            if ln.strip() == "except Exception:" and ind == base_indent:
                out.append(ln)
                if i + 1 < n and lines[i + 1].strip() == "pass":
                    out.append(lines[i + 1])
                break
        out.append(ln)
        i += 1
    # ⚠️ 抽出来的代码块带着原缩进（它在 publish_to_desktop 里是嵌套的）
    #    ⇒ 必须 dedent 后才能单独 exec。
    return textwrap.dedent("\n".join(out))


# ===========================================================================
# A 组（B1 行为）：构建目录与留存目录分离 ⇒ 副本幸存、不被覆盖
# ===========================================================================
def group_a_keep_copy_survives():
    print("\n[A 组] B1 行为：副本必须幸存，且旧副本不被半截覆盖")
    mod = load_module()
    keep_dir = S / "A" / "keep"
    build_dir = S / "A" / "build"
    keep_dir.mkdir(parents=True, exist_ok=True)
    build_dir.mkdir(parents=True, exist_ok=True)
    mod.KEEP_DIR = str(keep_dir)

    src = (SRC / "app" / "ui" / "docker_desktop.py").read_text(encoding="utf-8")
    block = _extract_keep_block(src)
    check("能从源码里抽出「保留副本」代码块", bool(block), "未找到")
    if not block:
        return True

    appname = "fnstyle-dk-probe"
    # 场景：构建目录里有新生成的 fpk；留存目录里已有一份**旧的**副本
    fpk_path = build_dir / ("%s.fpk" % appname)
    fpk_path.write_bytes(b"PK\x03\x04NEW-build")
    old_keep = keep_dir / ("%s.fpk" % appname)
    old_keep.write_bytes(b"PK\x03\x04OLD-keep")

    ns = {"os": os, "shutil": shutil, "steps": [],
          "KEEP_DIR": str(keep_dir),
          "appname": appname, "fpk_path": str(fpk_path)}
    exec(compile(block, "keep_block", "exec"), ns)

    check("副本文件仍在（未被自删）", old_keep.is_file(),
          "文件已消失 ⇒ 副本被自己删了（B1 未修）")
    check("副本内容 = 新构建的包",
          old_keep.is_file() and old_keep.read_bytes() == b"PK\x03\x04NEW-build",
          "实际 = %r" % (old_keep.read_bytes()[:24] if old_keep.is_file() else None))
    check("临时构建产物已清理",
          not fpk_path.exists(), "构建目录里的 fpk 没被清掉")

    # ★ 关键：副本目录 ≠ 构建目录 ⇒ 源码里绝不能出现「同路径自删」
    check("留存目录与构建目录**必然不同**",
          os.path.abspath(str(keep_dir)) != os.path.abspath(str(build_dir)))

    # 原子替换：不允许出现「先删旧再复制」的写法
    check("用 os.replace 做原子替换（不留半截窗口）",
          "os.replace" in block, "未见 os.replace")

    # ★ 行为断言：cleanup_work_dir 清理**父目录**时不能把 keep/ 连锅端
    #   （实测路径关系：KEEP_DIR = .../docker_desktop/keep
    #                   WORK_DIR_CANDIDATES[0] = .../docker_desktop ← 父目录）
    parent = keep_dir.parent
    junk_in_parent = parent / "leftover.tmp"
    junk_in_parent.write_text("x")
    mod.KEEP_DIR = str(keep_dir)
    mod.WORK_DIR_CANDIDATES = (str(parent),) + tuple(
        d for d in mod.WORK_DIR_CANDIDATES[1:])
    mod.cleanup_work_dir()
    check("清理父目录时留存目录里的副本仍幸存（防连锅端）",
          old_keep.is_file(), "副本被父目录清理连带删掉了")
    check("清理父目录时留存目录本身未被删除",
          keep_dir.is_dir())
    return True


# ===========================================================================
# B 组（B1 静态）：源码契约
# ===========================================================================
def group_b_source_contract():
    print("\n[B 组] 源码契约：目录分离 / 互斥锁 / tpk 回收")
    src = (SRC / "app" / "ui" / "docker_desktop.py").read_text(encoding="utf-8")

    check("定义了 BUILD_DIR_CANDIDATES（临时构建目录）",
          "BUILD_DIR_CANDIDATES = (" in src)
    check("定义了 KEEP_DIR（留存目录）",
          re.search(r"^KEEP_DIR\s*=\s*", src, re.M) is not None)
    check("构建目录与留存目录**不是同一个路径**",
          "KEEP_DIR = \"/vol1/@appshare/fnstyle/deskdata/docker_desktop/keep\""
          in src
          and "/build" in src.split("BUILD_DIR_CANDIDATES = (")[1][:200])
    check("_resolve_work_dir 优先用 BUILD_DIR_CANDIDATES",
          re.search(r"cands\.extend\(BUILD_DIR_CANDIDATES\)", src) is not None)
    check("保留副本写到 KEEP_DIR",
          re.search(r"_keep_dir\s*=\s*os\.path\.abspath\(KEEP_DIR\)",
                    src) is not None)
    check("留存目录用 os.replace 原子替换",
          re.search(r"os\.replace\(_tmp,\s*_keep_path\)", src) is not None)
    # cleanup_work_dir 不得删除 KEEP_DIR
    check("cleanup_work_dir 排除 KEEP_DIR",
          re.search(r"keep_abs\s*=\s*os\.path\.abspath\(KEEP_DIR\)",
                    src) is not None
          and "if os.path.abspath(base) == keep_abs:" in src)
    check("cleanup_work_dir 跳过**嵌套在**留存目录里的条目（防连锅端）",
          re.search(r"_p_abs\.startswith\(keep_abs\s*\+\s*os\.sep\)",
                    src) is not None,
          "未见嵌套防护 ⇒ 清理父目录时会把 keep/ 连锅端")
    # B2 锁
    check("存在 _RefreshLock 互斥锁类", "class _RefreshLock" in src)
    check("refresh_published_shells 持锁调用内部实现",
          re.search(r"with\s+_RefreshLock\(\)\s*:\s*\n\s*return\s+"
                    r"_refresh_published_shells_locked", src) is not None)
    check("锁文件在留存目录里（跨升级幸存 ⇒ 两路锁同一 inode）",
          re.search(r"d\s*=\s*KEEP_DIR", src) is not None)
    # B3 tpk 回收
    check("存在 _repack_tpk_to_fpk（tpk 重打包）",
          "def _repack_tpk_to_fpk" in src)
    check("存在 recover_shell_from_tpk（从 tpk 回收）",
          "def recover_shell_from_tpk" in src)
    check("存在 _list_tpk_residue_packages（从残留反查包名）",
          "def _list_tpk_residue_packages" in src)
    check("list_cached_shells 并入 tpk 残留清单",
          "_list_tpk_residue_packages()" in src)
    check("_cached_shell_fpk 有 tpk 回收兜底",
          "recover_shell_from_tpk" in src)
    check("_cached_shell_fpk 真的**调用**了回收函数（真代码行）",
          re.search(r"^\s*_ok,\s*_msg,\s*_p\s*=\s*recover_shell_from_tpk\(",
                    src, re.M) is not None,
          "未见真实调用 ⇒ 兜底只是注释里的摆设")
    # 语法
    try:
        ast.parse(src)
        check("docker_desktop.py 语法正确", True)
    except SyntaxError as e:
        check("docker_desktop.py 语法正确", False, str(e))
    return True


# ===========================================================================
# C 组（B2 行为）：并发 refresh 必须互斥
# ===========================================================================
def group_c_concurrency_lock():
    print("\n[C 组] B2 行为：两个 refresh 并发时必须互斥")
    mod = load_module()
    work = S / "C"
    work.mkdir(parents=True, exist_ok=True)
    lock_path = work / ".refresh.lock"

    helper = work / "hold.py"
    helper.write_text(
        "import sys, time\n"
        "sys.path.insert(0, " + repr(str(SRC / "app" / "ui")) + ")\n"
        "import docker_desktop as dd\n"
        "dd.KEEP_DIR = " + repr(str(work)) + "\n"
        "dd._refresh_lock_path = lambda: " + repr(str(lock_path)) + "\n"
        "t0 = time.time()\n"
        "with dd._RefreshLock(timeout=30):\n"
        "    print('LOCKED', flush=True)\n"
        "    time.sleep(3)\n"
        "print('DONE', flush=True)\n",
        encoding="utf-8")

    p1 = subprocess.Popen([sys.executable, str(helper)],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True)
    got = False
    for _ in range(50):
        line = p1.stdout.readline()
        if "LOCKED" in line:
            got = True
            break
        if not line:
            break
    check("第一个进程拿到锁", got)
    if not got:
        p1.kill()
        return True

    # 第二个进程应当**阻塞等待**，而不是立刻拿到锁
    t0 = time.time()
    p2 = subprocess.Popen([sys.executable, str(helper)],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True)
    p2.wait(timeout=40)
    waited = time.time() - t0
    check("第二个进程被阻塞等待（未立即进入临界区）",
          waited >= 1.0,
          "等待仅 %.2fs ⇒ 互斥没生效" % waited)
    p1.wait(timeout=20)
    return True


# ===========================================================================
# D 组（B3 行为）：-tpk 残留能重打包成可安装的 fpk
# ===========================================================================
def group_d_tpk_repack():
    print("\n[D 组] B3 行为：-tpk 残留重打包成 fpk")
    mod = load_module()
    dl = S / "D" / "appcenter-downloads"
    tpk = dl / "fnstyle-dk-probe-1.2.43-tpk"
    tpk.mkdir(parents=True, exist_ok=True)
    (tpk / "cmd").mkdir(exist_ok=True)
    (tpk / "config").mkdir(exist_ok=True)

    manifest_text = (
        "appname               = fnstyle-dk-probe\n"
        "version               = 1.2.43\n"
        "display_name          = probe\n"
        "service_port          = 3000\n"
        "desktop_uidir         = ui\n"
    )
    (tpk / "manifest").write_text(manifest_text, encoding="utf-8")
    (tpk / "app.tgz").write_bytes(b"\x1f\x8b" + b"\x00" * 64)
    (tpk / "ICON.PNG").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    (tpk / "ICON_256.PNG").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    (tpk / "cmd" / "main").write_text("#!/bin/sh\n", encoding="utf-8")
    (tpk / "config" / "privilege").write_text("[]\n", encoding="utf-8")

    mod.TPK_RESIDUE_GLOBS = (
        str(dl / "%s-*-tpk"),
        str(dl / "%s.tpk"),
    )
    keep_dir = S / "D" / "keep"
    keep_dir.mkdir(parents=True, exist_ok=True)
    mod.KEEP_DIR = str(keep_dir)

    dirs = mod._tpk_residue_dirs("fnstyle-dk-probe")
    check("能发现 -tpk 残留目录", len(dirs) == 1, "实际 = %s" % dirs)

    out = keep_dir / "fnstyle-dk-probe.fpk"
    ok = mod._repack_tpk_to_fpk(str(tpk), str(out))
    check("能把 -tpk 重打包成 fpk", ok and out.is_file(),
          "ok=%s exists=%s" % (ok, out.is_file()))
    if out.is_file():
        with tarfile.open(out, "r:gz") as tf:
            names = set(tf.getnames())
        check("重打包的 fpk 含 manifest", "manifest" in names, str(sorted(names)))
        check("重打包的 fpk 含 app.tgz", "app.tgz" in names, str(sorted(names)))
        check("重打包的 fpk 含 cmd/main", "cmd/main" in names, str(sorted(names)))
        port = mod._fpk_service_port(str(out))
        check("重打包后的 fpk 能读出 service_port（期望 3000）",
              port == 3000, "实际 = %s" % port)
    # 回收通道
    ok2, msg2, p2 = mod.recover_shell_from_tpk("fnstyle-dk-probe")
    check("recover_shell_from_tpk 能回收出 fpk 路径",
          ok2 and p2 and os.path.isfile(p2), "ok=%s msg=%s" % (ok2, msg2))

    # ★ 行为断言（防假绿）：_cached_shell_fpk 必须有 **tpk 回收兜底**
    #   —— 没有副本时也要能从 -tpk 残留里把壳救回来。
    #   ⇒ 这一条在 M3（删掉兜底）变异下必须报红。
    keep_dir2 = S / "D" / "keep2"
    keep_dir2.mkdir(parents=True, exist_ok=True)
    mod.KEEP_DIR = str(keep_dir2)
    # 先确保没有副本文件
    try:
        os.remove(str(keep_dir2 / "fnstyle-dk-probe.fpk"))
    except Exception:
        pass
    found = mod._cached_shell_fpk("fnstyle-dk-probe")
    check("_cached_shell_fpk 无副本时会从 -tpk 残留兜底回收",
          bool(found) and os.path.isfile(found),
          "返回 = %r ⇒ 兜底没生效" % (found,))
    return True


# ===========================================================================
# E 组（B3 行为）：能发现「只有 tpk 残留」的壳
# ===========================================================================
def group_e_discover_by_tpk():
    print("\n[E 组] B3 行为：发现「只有 tpk 残留」的壳")
    mod = load_module()
    dl = S / "E" / "appcenter-downloads"
    for pkg, ver in (("fnstyle-dk-alpha", "1.2.43"),
                     ("fnstyle-dk-beta", "1.2.42")):
        d = dl / ("%s-%s-tpk" % (pkg, ver))
        d.mkdir(parents=True, exist_ok=True)
    other = dl / "someotherapp-1.0.0-tpk"
    other.mkdir(parents=True, exist_ok=True)

    mod.TPK_RESIDUE_GLOBS = (
        str(dl / "%s-*-tpk"),
        str(dl / "%s.tpk"),
    )
    pkgs = mod._list_tpk_residue_packages()
    check("能发现 fnstyle-dk-alpha", "fnstyle-dk-alpha" in pkgs, str(pkgs))
    check("能发现 fnstyle-dk-beta", "fnstyle-dk-beta" in pkgs, str(pkgs))
    check("不会认领别人的包", "someotherapp" not in pkgs, str(pkgs))

    keep = S / "E" / "keep"
    keep.mkdir(parents=True, exist_ok=True)
    mod.KEEP_DIR = str(keep)
    shells = mod.list_cached_shells()
    names = [x["pkgName"] for x in shells]
    check("list_cached_shells 纳入 tpk 残留的壳",
          "fnstyle-dk-alpha" in names, str(names))
    alpha = [x for x in shells if x["pkgName"] == "fnstyle-dk-alpha"]
    check("能推回容器名（alpha）",
          bool(alpha) and alpha[0].get("container") == "alpha",
          str(alpha))
    return True


def main():
    if S.exists():
        shutil.rmtree(S, ignore_errors=True)
    S.mkdir(parents=True, exist_ok=True)

    group_a_keep_copy_survives()
    group_b_source_contract()
    group_c_concurrency_lock()
    group_d_tpk_repack()
    group_e_discover_by_tpk()

    print("\n通过 %d 项，失败 %d 项" % (CHECKS["pass"], CHECKS["fail"]))
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
