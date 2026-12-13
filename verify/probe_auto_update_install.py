#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动更新安装链路探针（v1.2.45）。

★ 背景：实机事故（2026-12-13 13:53，老板反馈「自动更新后给卸载了，
  然后没有自动安装」）—— 旧实现把更新包放在 /tmp，appcenter 的上传通道
  看不见 /tmp ⇒ 卸载成功、安装失败、**无回滚** ⇒ 主应用从应用列表消失。

本探针验证四条修复：
  [A] 更新包落**持久路径**（data-share），不是 /tmp
  [B] **预检闸门**：卸载前校验 fpk 存在/非空/是 gzip
      —— 不通过 ⇒ 脚本 exit 2 且**没有执行 uninstall**
  [C] **回滚**：卸载后安装失败 ⇒ 用旧版包重装
  [D] 结果标记与日志落**持久路径**（不是 /tmp）

★ 记忆铁律：断言要查**行为/产物**，不能只查源码字符串。
  ⇒ B/C 组**真跑**生成的 bash 脚本（用假的 appcenter-cli 桩），
    检查它到底有没有调用 uninstall、有没有调用回滚安装。

用法：
    python3 verify/probe_auto_update_install.py
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
# ★ 允许用 FNS_STYLE_SRC 指向副本 ⇒ 变异测试可以在临时文件上跑，不污染真源码
SRC = os.environ.get("FNS_STYLE_SRC") or os.path.join(ROOT, "app", "ui", "fnstyle_server.py")

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  → %s" % str(extra)[:500]))


def load_src():
    return open(SRC, encoding="utf-8").read()


def extract_function(src, name):
    """抽出顶层函数源码（按缩进判定函数体结束）。"""
    m = re.search(r"^def %s\(" % re.escape(name), src, re.M)
    if not m:
        return ""
    lines = src[m.start():].splitlines()
    out = [lines[0]]
    for ln in lines[1:]:
        if ln.strip() and not ln.startswith((" ", "\t")):
            break
        out.append(ln)
    return "\n".join(out)


def build_script(src, fpk_path, version="1.2.45", persist_dir="/tmp/probe_upd"):
    """调用真实的 _launch_detached_installer 拿到生成的 bash 脚本。

    ★ 不 import 整个模块（它会拉起服务），而是把 fnstyle_server.py 里
      需要的片段抽出来单独 exec —— 保持「测的是真代码」。
    """
    ns = {"__name__": "probe", "os": os, "subprocess": subprocess, "time": time,
      "re": re, "json": json, "shutil": shutil}
    # 抽出需要的顶层定义
    for fn in ("_resolve_update_persist_dir", "_launch_detached_installer",
               "_find_config_backup", "_recover_fpk_from_tpk"):
        code = extract_function(src, fn)
        if not code:
            raise AssertionError("抽不到函数 %s" % fn)
        exec(compile(code, "<fn:%s>" % fn, "exec"), ns)
    # 依赖的模块级常量
    exec(compile("_UPD_FPK_DIR_CANDIDATES = (\"/vol1/@appshare/fnstyle/deskdata/update\",)\n"
                  "_UPDATE_DIR = \"/tmp\"\n", "<const>", "exec"), ns)
    ns["log"] = lambda m: None
    # ★ 关键：_launch_detached_installer 里会真的 Popen 跑脚本。
    #   探针要**自己**控制何时跑（run_script 里跑一次，好检查调用序列），
    #   ⇒ 这里把 Popen 换成空操作，避免脚本被跑两遍（日志交错 ⇒ 乱码）。
    class _NoPopen:
        @staticmethod
        def Popen(*a, **kw):
            class _P:
                returncode = None
                pid = 0
            return _P()

    class _FakeSub:
        Popen = _NoPopen.Popen
        run = staticmethod(subprocess.run)
        DEVNULL = subprocess.DEVNULL

    ns["subprocess"] = _FakeSub
    # 让「持久目录」指向探针的临时目录（模拟 NAS 上的 data-share）
    ns["_resolve_update_persist_dir"] = lambda: persist_dir
    os.makedirs(persist_dir, exist_ok=True)
    ns["_launch_detached_installer"](fpk_path, version)
    path = os.path.join(persist_dir, "fnstyle_updater.sh")
    with open(path, encoding="utf-8") as f:
        return path, f.read()


def make_fake_gzip(path, size=200000):
    """造一个「像 fpk」的 gzip 包（tar 里含 manifest）。

    ⚠️ 两个坑：
      1. size 必须 **大于闸门阈值 100000**，否则会被「包过小」闸门拦掉
         —— 那正是闸门在工作，但会让本该走完整流程的用例走不到。
      2. 内容必须**不可压缩**（用随机字节）。若用 b"0"*size，
         gzip 会压成几百字节，同样过不了大小闸门（实测压到 362 字节）。
    """
    import io
    import tarfile
    with tarfile.open(path, "w:gz") as tf:
        info = tarfile.TarInfo("manifest")
        data = b"version = 1.2.45\n"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
        info2 = tarfile.TarInfo("app.tgz")
        data2 = os.urandom(size)
        info2.size = len(data2)
        tf.addfile(info2, io.BytesIO(data2))
    return path


def run_script(script_path, workdir, persist_dir=None, installed=True):
    """跑生成的脚本（用假的 appcenter-cli 桩记录调用序列）。

    ⚠️ 日志与结果标记写在 **persist_dir**（脚本里 $LOG/$RESULT 指向那里），
       不是 workdir ⇒ 必须从 persist_dir 读，否则读到空日志 = 断言失真。
    ⚠️ 桩要能区分「新版包」和「旧版包（回滚）」：靠参数里的文件名判断。
    ⚠️ installed：桩的 `list` 是否报告 fnstyle 已装。
       · True  ⇒ 模拟「安装成功」⇒ 脚本应判成功、**不触发回滚**
       · False ⇒ 模拟「安装失败」⇒ 脚本应走回滚分支
    """
    calls_log = os.path.join(workdir, "calls.log")
    stub = os.path.join(workdir, "appcenter-cli")
    # ★ 桩要支持 `list`（新脚本用 appcenter-cli list 判定安装成功）
    #   ⇒ 让桩能报告「fnstyle 已装」——否则 check_installed 永远失败，
    #      脚本会误判失败并触发回滚 ⇒ 行为断言失真。
    with open(stub, "w", encoding="utf-8") as f:
        if installed:
            f.write("#!/bin/bash\n"
                    'echo "$@" >> "%s"\n'
                    'if [ "$1" = "list" ]; then\n'
                    '  echo "APP_NAME  DISPLAY_NAME  VERSION  STATUS"\n'
                    '  echo "fnstyle  FnStyle  1.2.45  running"\n'
                    'fi\n'
                    'exit 0\n' % calls_log)
        else:
            f.write("#!/bin/bash\n"
                    'echo "$@" >> "%s"\n'
                    'if [ "$1" = "list" ]; then\n'
                    '  echo "APP_NAME  DISPLAY_NAME  VERSION  STATUS"\n'
                    '  echo "fnstyle-dk-openlist  openlist  1.2.43  running"\n'
                    'fi\n'
                    'exit 0\n' % calls_log)
    os.chmod(stub, 0o755)
    # ⚠️ macOS 没有 coreutils 的 `timeout`（NAS/Linux 有）⇒ 补一个 shim，
    #    否则脚本在装包那一步直接报 "timeout: command not found" ⇒ 桩永远不被调��
    #    ⇒ 探针会误以为「流程没走到」，产生假红。
    tmo = os.path.join(workdir, "timeout")
    with open(tmo, "w", encoding="utf-8") as f:
        f.write("#!/bin/bash\n"
                "# 忽略时长参数，直接执行后面的命令\n"
                'shift\n'
                'exec "$@"\n')
    os.chmod(tmo, 0o755)

    env = dict(os.environ)
    env["PATH"] = workdir + ":" + env.get("PATH", "")
    p = subprocess.run(["bash", script_path], capture_output=True, text=True,
                       env=env, timeout=120)
    log = ""
    res = ""
    if persist_dir:
        fp = os.path.join(persist_dir, "fnstyle_update.log")
        if os.path.isfile(fp):
            # errors="replace"：脚本可能被并发写坏半个字符，探针不该因此崩掉
            log = open(fp, encoding="utf-8", errors="replace").read()
        fp = os.path.join(persist_dir, "fnstyle_update_result")
        if os.path.isfile(fp):
            res = open(fp, encoding="utf-8", errors="replace").read().strip()
    calls = ""
    if os.path.isfile(calls_log):
        calls = open(calls_log, encoding="utf-8", errors="replace").read()
    return p, calls, log, res


def main():
    src = load_src()

    print("\n[A] 更新包落持久路径（不是 /tmp）")
    check("定义了持久更新目录候选（data-share）",
          '_UPD_FPK_DIR_CANDIDATES' in src and
          '@appshare/fnstyle/deskdata/update' in src)
    check("持久目录候选里**没有** /tmp",
          not re.search(r'_UPD_FPK_DIR_CANDIDATES\s*=\s*\([^)]*/tmp', src, re.S))
    upd = extract_function(src, "_update_worker")
    check("_update_worker 用 _resolve_update_persist_dir() 而非直接 _UPDATE_DIR",
          "_resolve_update_persist_dir()" in upd)
    check("_update_worker 里 fpk 路径基于持久目录",
          re.search(r'fpk\s*=\s*os\.path\.join\(\s*_upd_dir', upd) is not None)
    check("_update_worker 里**不再**用 _UPDATE_DIR 作为 fpk 落点",
          re.search(r'fpk\s*=\s*os\.path\.join\(_UPDATE_DIR', upd) is None)

    print("\n[B] 预检闸门：卸载前校验 fpk")
    with tempfile.TemporaryDirectory() as td:
        persist = os.path.join(td, "persist")
        os.makedirs(persist, exist_ok=True)
        # --- B1: fpk 不存在 ⇒ 必须 exit 2 且**不调 uninstall** ---
        missing = os.path.join(td, "no_such.fpk")
        spath, scontent = build_script(src, missing, persist_dir=persist)
        check("脚本含「预检失败 → 中止，不卸载」分支",
              "预检失败" in scontent and "中止，不卸载" in scontent)
        # ⚠️ 不能直接 scontent.index(...)：闸门被撤掉时会 ValueError 崩掉探针，
        #    而「崩掉」不等于「报红」⇒ 变异测试会以为没漏网。
        #    ⇒ 一律用 in 判断，缺闸门 ⇒ 该项报红而不是崩。
        _gate_pos = scontent.find('if [ ! -f "$FPK" ]')
        _uninst_pos = scontent.find("uninstall fnstyle")
        check("脚本在 uninstall **之前**做存在性检查",
              _gate_pos >= 0 and _uninst_pos >= 0 and _gate_pos < _uninst_pos,
              "gate=%s uninstall=%s" % (_gate_pos, _uninst_pos))
        p, calls, log, res = run_script(spath, td, persist_dir=persist)
        check("fpk 缺失 ⇒ 脚本退出码非 0（2）", p.returncode == 2,
              "rc=%s log=%s" % (p.returncode, log[-300:]))
        check("★ fpk 缺失 ⇒ **没有**执行 uninstall",
              "uninstall" not in calls, calls)
        check("★ fpk 缺失 ⇒ **没有**执行任何 install",
              "install-fpk" not in calls, calls)
        check("fpk 缺失 ⇒ 写了 error 结果标记",
              res.startswith("error"), "result=%s" % res)

        # --- B2: fpk 存在但不是 gzip ⇒ 同样中止 ---
        bogus = os.path.join(td, "bogus.fpk")
        with open(bogus, "wb") as f:
            f.write(b"NOT-A-GZIP" * 10)
        spath2, scontent2 = build_script(src, bogus, persist_dir=persist)
        p2, calls2, log2, res2 = run_script(spath2, td, persist_dir=persist)
        check("非 gzip 包 ⇒ 退出码 2", p2.returncode == 2,
              "rc=%s" % p2.returncode)
        check("★ 非 gzip 包 ⇒ **没有**执行 uninstall",
              "uninstall" not in calls2, calls2)

        # --- B2b: 真实 gzip 魔数必须能通过闸门（防 od 分隔符坑）---
        #   ⚠️ 这里测的是**真 fpk 的魔数**：写法若是 grep "1f 8b"，
        #      而 od 实际输出 "1f  8b"（双空格）⇒ 永远不匹配 ⇒
        #      真实更新包也会被当坏包拦下 ⇒ 永远装不上（比原 bug 更隐蔽）。
        good = make_fake_gzip(os.path.join(td, "fnstyle_update_1.2.45.fpk"))
        spath2b, _ = build_script(src, good, persist_dir=persist)
        p2b, calls2b, log2b, _ = run_script(spath2b, td, persist_dir=persist)
        check("★ 真实 gzip 包能通过魔数闸门（不是被误判为坏包）",
              "预检失败：不是 gzip 包" not in log2b,
              "log=%s" % log2b[-400:])

        # --- B3: 正常 fpk ⇒ 走完整流程 ---
        spath3, scontent3 = build_script(src, good, persist_dir=persist)
        _u3 = scontent3.find("uninstall fnstyle")
        _i3 = scontent3.find("install-fpk")
        check("脚本在 uninstall 之后才 install-fpk",
              _u3 >= 0 and _i3 >= 0 and _u3 < _i3,
              "uninstall=%s install=%s" % (_u3, _i3))
        # ★★ 自检（防空洞断言）：桩**必须真被调用**。
        #   否则 B1/B2 的「没有执行 uninstall」是因为桩根本没跑，而不是因为闸门拦住了。
        p3, calls3, log3, res3 = run_script(spath3, td, persist_dir=persist)
        check("★ 自检：桩被真调用（uninstall+install 都进桩了）",
              "uninstall fnstyle" in calls3 and "install-fpk" in calls3,
              "calls=%s log=%s" % (calls3[:400], log3[-400:]))
        check("★ 自检：正常流程确实先卸载再安装",
              calls3.find("uninstall fnstyle") < calls3.find("install-fpk"),
              "calls=%s" % calls3[:400])

    print("\n[C] 回滚：卸载后安装失败 ⇒ 用旧版包重装")
    check("脚本含「新版安装失败 ⇒ 启动回滚」分支",
          "启动回滚" in scontent3)
    check("脚本含旧版包查找（fnstyle_*.fpk，排除自身）",
          re.search(r'OLD=.*fnstyle_\*\.fpk', scontent3) is not None and
          "grep -v" in scontent3)
    check("回滚分支里会再次调用 install-fpk",
          scontent3.count("install-fpk") >= 3)
    check("回滚成功判定靠**权威判据**（appcenter-cli list）",
          "check_installed" in scontent3 and
          'list 2>/dev/null | grep -qE' in scontent3,
          "check_installed=%s" % ("check_installed" in scontent3))
    check("回滚成功判定不再只依赖 /var/apps/fnstyle 目录",
          scontent3.count("-d /var/apps/fnstyle") <= 1,
          "count=%d" % scontent3.count("-d /var/apps/fnstyle"))
    # ★ 安装前必须清同名 -tpk 残留（否则 code:10233 ⇒ 装不上）
    check("安装前清理同名 -tpk 残留",
          "appcenter-downloads/fnstyle-*-tpk" in scontent3 and
          'rm -rf "$d"' in scontent3,
          "")
    check("清理 -tpk 时不碰壳的残留（fnstyle-dk-* 跳过）",
          "fnstyle-dk-*) continue" in scontent3,
          "")

    # ★★★ C4 **行为断言**：新版装不上时，脚本必须真的拿**旧版包**去装。
    #   这条直接对应用户投诉「卸载了没装上、应用消失」——
    #   只查源码里有「回滚」两个字是不够的，必须看它**真的调了 install-fpk 装旧包**。
    #   做法：造两份包（新版 fnstyle_update_1.2.45.fpk + 旧版 fnstyle_1.2.43.fpk），
    #        跑脚本；因为本机装不出 /var/apps/fnstyle ⇒ 安装判定必然失败
    #        ⇒ 必然走回滚分支 ⇒ 观察桩是否收到「用旧包安装」的调用。
    with tempfile.TemporaryDirectory() as td2:
        persist2 = os.path.join(td2, "persist")
        os.makedirs(persist2, exist_ok=True)
        new_fpk = make_fake_gzip(os.path.join(persist2, "fnstyle_update_1.2.45.fpk"))
        old_fpk = make_fake_gzip(os.path.join(persist2, "fnstyle_1.2.43.fpk"))
        spath4, scontent4 = build_script(src, new_fpk, persist_dir=persist2)
        # installed=False ⇒ 桩的 list 报告「fnstyle 不在已装列表」
        #   ⇒ 模拟真实安装失败 ⇒ 脚本应走回滚分支
        p4, calls4, log4, res4 = run_script(spath4, td2, persist_dir=persist2,
                                             installed=False)
        check("★ 行为：新版装不上时脚本进入回滚分支（日志有「启动回滚」）",
              "启动回滚" in log4, "log=%s" % log4[-500:])
        check("★ 行为：回滚时确实用**旧版包**调了 install-fpk",
              ("fnstyle_1.2.43.fpk" in calls4),
              "calls=%s" % calls4[-600:])
        # ⚠️ 不能断言「calls 里完全没有新版包」—— 新版包**本来就应该**
        #    先在原卷 + 各卷上重试一遍（这是正常的重试策略）。
        #    真正的判据是：**回滚阶段**用的是旧包。
        _rb_pos = log4.find("启动回滚")
        _calls_after_rb = calls4[_rb_pos:] if _rb_pos >= 0 else ""
        check("★ 行为：回滚阶段之后不再用新版包（只用旧版包兜底）",
              _rb_pos >= 0 and "fnstyle_1.2.43.fpk" in _calls_after_rb
              and "fnstyle_update_1.2.45.fpk" not in _calls_after_rb,
              "after_rollback=%s" % _calls_after_rb[:400])
        check("★ 行为：回滚也失败时写明「手动安装」而不是沉默",
              "手动安装" in res4 or "手动安装" in log4,
              "res=%s log=%s" % (res4, log4[-400:]))
        check("★ 行为：全部失败 ⇒ 脚本退出码非 0（前端能判失败）",
              p4.returncode != 0, "rc=%s" % p4.returncode)

        # ★★★ C5 **回归实机假失败**（2026-12-13 06:31 真机日志坐实）：
        #   旧判定靠「安装目录存在」（/var/apps/fnstyle 等），但这台 fnOS 上
        #   那些路径**根本不存在**（真实位置是 /vol1/@appmeta/fnstyle）
        #   ⇒ 安装明明成功（[Info]Installation complete.）却被判失败
        #   ⇒ 误触发回滚 + 前端报「请手动安装」。
        #   ⇒ 这里模拟「装成功」：桩的 list 报告 fnstyle 已装、
        #      且**磁盘上没有任何安装目录** ⇒ 脚本必须判成功、**不得回滚**。
        with tempfile.TemporaryDirectory() as td3:
            persist3 = os.path.join(td3, "persist")
            os.makedirs(persist3, exist_ok=True)
            new_fpk3 = make_fake_gzip(os.path.join(persist3, "fnstyle_update_1.2.45.fpk"))
            make_fake_gzip(os.path.join(persist3, "fnstyle_1.2.43.fpk"))
            spath5, scontent5 = build_script(src, new_fpk3, persist_dir=persist3)
            p5, calls5, log5, res5 = run_script(spath5, td3, persist_dir=persist3,
                                                 installed=True)
            check("★ 回归：装成功（list 有 fnstyle）⇒ 脚本判成功、退出码 0",
                  p5.returncode == 0 and res5.strip() == "ok",
                  "rc=%s res=%s" % (p5.returncode, res5))
            check("★ 回归：装成功时**没有**误触发回滚",
                  "启动回滚" not in log5,
                  "log=%s" % log5[-500:])
            check("★ 回归：装成功时不做各卷重试（说明首轮就判成功）",
                  "未检出安装痕迹" not in log5,
                  "log=%s" % log5[-500:])
            check("★ 回归：判定依据是 appcenter-cli list（权威判据）",
                  "list 2>/dev/null | grep -qE" in scontent5,
                  "")

    print("\n[D] 结果标记与日志落持久路径")
    launcher = extract_function(src, "_launch_detached_installer")
    check("_launch_detached_installer 用 persist_dir 放日志与结果标记",
          'os.path.join(persist_dir, "fnstyle_update.log")' in launcher and
          'os.path.join(persist_dir, "fnstyle_update_result")' in launcher)
    check("日志不再落在 _UPDATE_DIR（/tmp）",
          'os.path.join(_UPDATE_DIR, "fnstyle_update.log")' not in launcher)
    # status 接口也要读持久路径
    check("/api/update/status 读持久路径的结果标记",
          "_resolve_update_persist_dir(), _UPDATE_DIR" in src)

    print("\n[E] 旧版包回收（回滚料）")
    check("有 _recover_fpk_from_tpk 函数",
          "def _recover_fpk_from_tpk(" in src)
    rec = extract_function(src, "_recover_fpk_from_tpk")
    check("回收源是 appcenter-downloads 下的 -tpk 残留",
          "appcenter-downloads" in rec and "-tpk" in rec)
    check("回收时校验 manifest 与 app.tgz 都在",
          "manifest" in rec and "app.tgz" in rec)
    _rb2 = upd.find("_recover_fpk_from_tpk")
    _dl2 = upd.find("_download_any")
    check("_update_worker 在下载新版**之前**先备份旧版包",
          bool(rec) and _rb2 >= 0 and _dl2 >= 0 and _rb2 < _dl2,
          "recover=%s download=%s" % (_rb2, _dl2))

    print("\n[F] 下载后完整性校验（半截文件不许进安装）")
    check("下载后校验文件大小",
          re.search(r'_sz\s*=\s*os\.path\.getsize\(fpk\)', upd) is not None and
          "_sz < 100000" in upd)
    check("下载后用 tarfile 校验 gzip 完整性与 manifest",
          "tarfile" in upd and '"manifest" not in _names' in upd and
          "_t.getnames()" in upd)
    _rr = upd.find("raise RuntimeError")
    _li = upd.find("_launch_detached_installer")
    check("完整性校验失败时抛出且**不**调用 _launch_detached_installer",
          "已中止（应用未卸载）" in upd and _rr >= 0 and _li >= 0 and _rr < _li,
          "raise=%s launch=%s" % (_rr, _li))

    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("自动更新安装链路全部通过 ✅")


if __name__ == "__main__":
    main()
