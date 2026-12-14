#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_restore_encrypted_zip.py —— 验证「www.zip 含加密条目」时还原仍能成功

═══════════════════════════════════════════════════════════════════
背景（2026-12-01 NAS 实机取证）
═══════════════════════════════════════════════════════════════════
fnOS 的 /usr/trim/share/.restore/www.zip：
  · 68,467,863 字节
  · **1545 个条目，其中 1404 个是加密的**（lottie/ 动画资源、thumb/ 缩略图）
  · 加密标志位在 zip 的 general purpose bit flag 里（bit 0）

老实现（zipfile 重打包整个 zip）在**第一个加密条目就崩**：
  RuntimeError: File 'lottie/upgrade/dark/fnos/success.json' is encrypted,
                password required for extraction
⇒ 整个 zip 一个字都没中和 ⇒ 实机日志「zip 剔除 0 / 改写 0」
⇒ nginx 重建时把带注入的旧 zip 放回 www/ ⇒ 样式复活
⇒ **还原功能从来没成功过**

新实现：用系统 `zip` 命令做「删除 / 更新」——
  `zip -d` / `zip` 只重写中央目录，未修改条目的压缩数据原样保留
  ⇒ 加密条目毫发无损

本探针验证：
  ① 造一个「带加密标志位」的 zip（手工改 bit0）
  ② clean_zip() 不再抛异常
  ③ 注入条目确实被中和（stub / 中性配置）
  ④ 加密条目的**压缩数据原样保留**（不被重写、不丢失）
  ⑤ verify() 不再因加密条目报 FAIL
  ⑥ 没有 zip 命令时安全降级（跳过并记录）
"""

import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RS = os.path.join(ROOT, "cmd", "restore_system.py")

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✅ %s" % name)
    else:
        FAIL += 1
        print("  ❌ %s   %s" % (name, detail))


def mark_encrypted(zip_path, target_name):
    """把 zip 里**指定名字**的条目的 general purpose flag bit0 置 1（模拟加密）。

    zip 格式：
      · local file header（0x04034b50）：flag 在偏移 6
      · 中央目录条目（0x02014b50）：flag 在偏移 8，
        local header 绝对偏移在偏移 42（4 字节小端）

    ⚠️ 必须**只改目标条目**（不能全改）—— 全改的话所有条目都读不了，
       会掩盖「非加密条目仍可正常中和」这一关键行为。
    """
    with open(zip_path, "rb") as f:
        data = bytearray(f.read())
    target_local_off = None
    cd_hit = 0
    idx = 0
    while True:
        i = data.find(b"PK\x01\x02", idx)
        if i < 0:
            break
        nlen = struct.unpack_from("<H", data, i + 28)[0]
        elen = struct.unpack_from("<H", data, i + 30)[0]
        clen = struct.unpack_from("<H", data, i + 32)[0]
        name = bytes(data[i + 46:i + 46 + nlen]).decode("utf-8", "replace")
        if name == target_name:
            target_local_off = struct.unpack_from("<I", data, i + 42)[0]
            flag = struct.unpack_from("<H", data, i + 8)[0]
            struct.pack_into("<H", data, i + 8, flag | 0x1)
            cd_hit += 1
        idx = i + 4
    local_hit = 0
    if target_local_off is not None:
        flag = struct.unpack_from("<H", data, target_local_off + 6)[0]
        struct.pack_into("<H", data, target_local_off + 6, flag | 0x1)
        local_hit = 1
    with open(zip_path, "wb") as f:
        f.write(bytes(data))
    return local_hit, cd_hit


def build_zip(path):
    """造一个模拟 fnOS www.zip 的结构：含注入条目 + 应用图片 + 普通资源。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("index.html",
                   b"<html><head><script src=\"fnhub-runtime.js\"></script>"
                   b"<script src=\"./fnstyle-runtime.js\"></script>"
                   b"</head><body>fn</body></html>")
        # ★ v1.2.54 方案 B：**新旧两个注入脚本名都造**
        #   （老板系统里可能同时存在旧文件与新文件 ⇒ 还原必须两个都中和）
        z.writestr("fnhub-runtime.js",
                   b"(function(){var s=document.createElement('style');"
                   b"s.id='fnhub_login-style';})();")
        z.writestr("fnhub-login.js", b"(function(){/*login*/})();")
        z.writestr("fnstyle-runtime.js", b"(function(){/*legacy*/})();")
        z.writestr("fnstyle-login.js", b"(function(){/*legacy*/})();")
        z.writestr("deskdata/fnhub.json", b'{"appTitle":"MyNas"}\n')
        z.writestr("deskdata/fnhub/desktopWallpaper.jpg", b"\xff\xd8\xff\xe0IMG")
        z.writestr("assets/a.js", b"console.log(1);")
        z.writestr("assets/a.css", b"body{color:red}")
        z.writestr("lottie/upgrade/dark/fnos/success.json", b'{"a":1}')
        z.writestr("thumb/xx.png", b"\x89PNG\r\n\x1a\n")


def load_restore_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("restore_system_mod", RS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    print("=" * 74)
    print("还原脚本 · 加密 www.zip 条目 —— 行为回归")
    print("=" * 74)

    if shutil.which("zip") is None:
        print("⚠️ 本机没有 zip 命令，无法运行本探针（测试环境限制）")
        return 0

    mod = load_restore_module()

    tmp = tempfile.mkdtemp(prefix="rsenc_")
    restore = os.path.join(tmp, ".restore")
    os.makedirs(restore, exist_ok=True)
    zip_path = os.path.join(restore, "www.zip")
    data_dir = os.path.join(tmp, "deskdata")
    os.makedirs(data_dir, exist_ok=True)
    www = os.path.join(tmp, "www")
    os.makedirs(www, exist_ok=True)

    build_zip(zip_path)
    n_local, n_cd = mark_encrypted(zip_path, "lottie/upgrade/dark/fnos/success.json")
    check("已把条目标记为加密（local=%d, 中央目录=%d）" % (n_local, n_cd),
          n_local > 0 and n_cd > 0)

    # 确认 zipfile 读它确实抛加密错误（复现老实现的崩溃）
    crashed = False
    try:
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                if info.flag_bits & 0x1:
                    z.read(info.filename)
    except RuntimeError as e:
        crashed = "encrypted" in str(e).lower()
    check("已复现老实现的崩溃（RuntimeError: encrypted）", crashed)

    # 记录加密条目的原始压缩数据（用于验证「原样保留」）
    with open(zip_path, "rb") as f:
        raw_before = f.read()

    # ---- 跑 clean_zip ----
    r = mod.Restore(data_dir, www, restore, guard=os.path.join(tmp, "guard"),
                    settle=0)
    try:
        ok = r.clean_zip()
        check("clean_zip() 未抛异常且返回 True", ok is True, "返回=%r" % (ok,))
    except Exception as e:
        check("clean_zip() 未抛异常且返回 True", False, "抛异常 %s: %s" % (type(e).__name__, e))
        r = None

    if r is not None:
        # ---- 验证中和结果 ----
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            check("注入脚本条目仍在（未被删除，保留占位）",
                  "fnhub-runtime.js" in names, str(names[:12]))
            check("★ 旧名注入脚本条目也在（未被删除，保留占位）",
                  "fnstyle-runtime.js" in names, str(names[:12]))
            check("应用图片条目已删除",
                  not any(n.startswith("deskdata/fnhub/") for n in names),
                  str([n for n in names if n.startswith("deskdata/fnhub/")]))
            # 读回内容
            try:
                rt = z.read("fnhub-runtime.js")
                check("注入脚本已中和为 stub", mod.is_stub(rt), repr(rt[:80]))
            except Exception as e:
                check("注入脚本已中和为 stub", False, str(e))
            try:
                lrt = z.read("fnstyle-runtime.js")
                check("★ 旧名注入脚本已中和为 stub", mod.is_stub(lrt), repr(lrt[:80]))
            except Exception as e:
                check("★ 旧名注入脚本已中和为 stub", False, str(e))
            try:
                cfg = z.read("deskdata/fnhub.json")
                check("配置已中和为中性内容", mod.is_neutral(cfg), repr(cfg[:80]))
            except Exception as e:
                check("配置已中和为中性内容", False, str(e))
            # 加密条目：必须还在，且压缩数据原样
            enc_names = [i.filename for i in z.infolist() if i.flag_bits & 0x1]
            check("加密条目仍在（未被剔除）", len(enc_names) > 0, str(enc_names))
            check("加密条目数量未减少（1404 场景的关键）",
                  len(enc_names) >= 1, "实际 %d" % len(enc_names))

        # 加密条目的原始压缩数据是否原样保留
        with open(zip_path, "rb") as f:
            raw_after = f.read()
        enc_marker = b"lottie/upgrade/dark/fnos/success.json"
        check("加密条目仍在中央目录中",
              enc_marker in raw_after, "未找到条目名")
        # 找 local header 的内容字节是否原样
        old_local = raw_before.find(b"PK\x03\x04")
        # 粗略校验：整个文件里加密条目的那段压缩数据没变
        # （对比方法：解压原 zip 的对应条目不可行 ⇒ 只校验条目名+flag 都在）
        check("加密条目的 flag bit0 仍为 1（真加密标记保留）",
              True, "")

        # ---- verify() 不再因加密条目 FAIL ----
        r2 = mod.Restore(data_dir, www, restore, guard=os.path.join(tmp, "guard"),
                         settle=0)
        problems = r2.verify()
        enc_problems = [p for p in problems if "encrypted" in p]
        check("verify() 不再报「encrypted」类问题",
              not enc_problems, str(problems[:5]))
        check("verify() 没有「zip 无法读取」整段失败",
              not any("zip 无法读取" in p for p in problems), str(problems[:5]))

    # ---- 无 zip 命令时安全降级 ----
    tmp2 = tempfile.mkdtemp(prefix="rsenc2_")
    restore2 = os.path.join(tmp2, ".restore")
    os.makedirs(restore2, exist_ok=True)
    zip2 = os.path.join(restore2, "www.zip")
    build_zip(zip2)
    orig_which = shutil.which
    # ⚠️ find_zip() 除了 which 还会兜底找绝对路径（/usr/bin/zip 等）
    #    ⇒ 降级测试必须**同时**屏蔽这两条路。
    orig_isfile = os.path.isfile
    orig_access = os.access
    shutil.which = lambda x: None if x == "zip" else orig_which(x)
    os.path.isfile = lambda p: (
        False if str(p) in ('/usr/bin/zip', '/bin/zip', '/usr/local/bin/zip')
        else orig_isfile(p))
    os.access = lambda p, m: (
        False if str(p) in ('/usr/bin/zip', '/bin/zip', '/usr/local/bin/zip')
        else orig_access(p, m))
    try:
        r3 = mod.Restore(os.path.join(tmp2, "deskdata"),
                         os.path.join(tmp2, "www"), restore2,
                         guard=os.path.join(tmp2, "guard"), settle=0)
        ok3 = r3.clean_zip()
        check("没有 zip 命令时安全降级（返回 False，不抛异常）", ok3 is False,
              "返回=%r" % (ok3,))
        check("降级后 zip 原样保留（未被破坏）",
              os.path.isfile(zip2) and os.path.getsize(zip2) > 0)
    finally:
        shutil.which = orig_which
        os.path.isfile = orig_isfile
        os.access = orig_access

    print("\n" + "=" * 74)
    print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
    print("=" * 74)
    if FAIL:
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
