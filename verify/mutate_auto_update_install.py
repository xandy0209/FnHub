#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动更新安装链路探针的**变异测试**（防假绿）。

★ 目的：证明 verify/probe_auto_update_install.py 的断言真的咬住了修复点。
  做法：把 app/ui/fnstyle_server.py 复制到临时目录，逐个「反向撤除」某个修复，
        然后用 FNS_STYLE_SRC 指向副本跑探针 —— 探针**必须报红**。
        若探针仍全绿 ⇒ 说明这条断言是摆设（假绿），必须继续加固探针。

变异项：
  M1 撤预检闸门（删掉卸载前的 fpk 存在/大小/gzip 校验块）
  M2 撤回滚分支（删掉「新版安装失败 ⇒ 启动回滚」整块）
  M3 把持久路径改回 /tmp（fpk 落点回退到 _UPDATE_DIR）
  M4 撤下载后完整性校验（删掉 tarfile + manifest 校验）
  M5 撤旧版包回收（删掉 _recover_fpk_from_tpk 调用）

用法：
    python3 verify/mutate_auto_update_install.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
SRC = os.path.join(ROOT, "app", "ui", "fnstyle_server.py")
PROBE = os.path.join(ROOT, "verify", "probe_auto_update_install.py")


def cut_block(lines, start_pat, end_pat, label):
    """删掉 [start_pat 行, end_pat 行] 之间的代码块（含端点）。"""
    si = ei = None
    for i, ln in enumerate(lines):
        if si is None and re.search(start_pat, ln):
            si = i
        elif si is not None and re.search(end_pat, ln):
            ei = i
            break
    if si is None or ei is None:
        raise AssertionError("变异 %s：定位失败 start=%s end=%s" % (label, si, ei))
    return lines[:si] + lines[ei + 1:], (si + 1, ei + 1)


def mutate(name, fn):
    """返回 (新源码, 说明) 或 (None, 失败原因)。"""
    src = open(SRC, encoding="utf-8").read()
    lines = src.splitlines(True)
    try:
        out = fn(lines)
    except AssertionError as e:
        return None, str(e)
    if not isinstance(out, tuple):
        return None, "变异函数返回格式不对"
    newlines, info = out
    return "".join(newlines), info


def run_probe(src_text, tag):
    """用变异后的源码跑探针，返回 (fail_count, pass_count, output)。"""
    td = tempfile.mkdtemp(prefix="mut_%s_" % tag)
    try:
        f = os.path.join(td, "fnstyle_server.py")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(src_text)
        env = dict(os.environ)
        env["FNS_STYLE_SRC"] = f
        p = subprocess.run([sys.executable, PROBE], env=env,
                           capture_output=True, text=True, timeout=300)
        out = p.stdout + p.stderr
        m = re.search(r"通过\s+(\d+)\s*/\s*失败\s+(\d+)", out)
        fails = int(m.group(2)) if m else -1
        passes = int(m.group(1)) if m else -1
        # 把报红的项目名抓出来
        reds = [ln.strip()[2:].split("  → ")[0].strip()
                for ln in out.splitlines() if ln.strip().startswith("✗")]
        return fails, passes, reds, out
    finally:
        shutil.rmtree(td, ignore_errors=True)


# ---------------- 各个变异 ----------------

def m1_gate(lines):
    # ★ 预检闸门在源码里是 Python 字符串字面量的一行行拼接，
    #   所以按「文本片段」定位，而不是按 bash 的行首。
    return cut_block(lines, r"if \[ ! -f", r"预检通过：fpk", "M1 撤预检闸门")


def m2_rollback(lines):
    # ★ 回滚块在源码里是 Python 字符串字面量的一行行拼接，
    #   变量引用写成 \"$ok\"，所以按转义后的文本定位。
    #   删掉整个 if ... fi（含 "fi"），否则 bash 语法错乱、探针行为失真。
    si = ei = None
    for i, ln in enumerate(lines):
        if si is None and r'\"$ok\" -ne 1' in ln:
            si = i
        elif si is not None and r'无旧版包可回滚' in ln:
            ei = i
            break
    if si is None or ei is None:
        raise AssertionError("M2 撤回滚：定位失败 start=%s end=%s" % (si, ei))
    # 往后找到对应的 "fi"
    j = ei
    while j < len(lines) and 'fi\\n"' not in lines[j]:
        j += 1
    if j >= len(lines):
        raise AssertionError("M2 撤回滚：找不到收尾 fi")
    return lines[:si] + lines[j + 1:], ("删掉了回滚块（第 %d~%d 行）" % (si + 1, j + 1))


def m3_tmp_path(lines):
    # ★ 语义等价于「fpk 又落回 /tmp」：把 fpk 的落点从 _upd_dir 改成 _UPDATE_DIR。
    #   （不去改 _resolve_update_persist_dir 的定义，避免把源码改成语法错误）
    new = []
    hit = 0
    for ln in lines:
        if 'fpk = os.path.join(_upd_dir,' in ln:
            hit += 1
            ln = ln.replace("_upd_dir", "_UPDATE_DIR")
        new.append(ln)
    if hit != 1:
        raise AssertionError("M3：预期命中 1 处 fpk 落点，实际 %d 处" % hit)
    return new, ("fpk 落点改回 _UPDATE_DIR（/tmp）")


def m4_download_check(lines):
    return cut_block(lines, r"_sz < 100000", r"_t\.getnames\(\)", "M4 撤下载完整性校验")


def m5_recover(lines):
    new = []
    hit = 0
    for ln in lines:
        if "_recover_fpk_from_tpk(" in ln and "def " not in ln:
            hit += 1
            continue  # 删掉这一行调用
        new.append(ln)
    if hit < 1:
        raise AssertionError("M5：没找到 _recover_fpk_from_tpk 调用点")
    return new, ("删掉了 %d 处回收调用" % hit)


def m6_magic_number(lines):
    # ★ 回归 v1.2.45 引入的隐患：魔数检测写成 grep "1f 8b"，
    #   而 od 实际输出 "1f  8b"（双空格）⇒ 永远不匹配
    #   ⇒ 真实更新包也被当坏包拦下 ⇒ 永远装不上（比原 bug 更隐蔽）。
    new = []
    hit = 0
    for ln in lines:
        if "od -An -N2 -tx1" in ln:
            hit += 1
            ln = ln.replace("tr -d ' \\\\n' | ", "")
            ln = ln.replace("tr -d ' \\n' | ", "")
            ln = ln.replace("^1f8b", "1f 8b")
        new.append(ln)
    if hit != 1:
        raise AssertionError("M6：预期命中 1 处魔数检测，实际 %d 处" % hit)
    return new, ("魔数检测退回 od 原始输出比对（双空格）")


def m7_exit_code(lines):
    # ★ 失败时必须非 0 退出，否则调用方看不出失败。
    #   精确定位：找「echo "error:自动安装失败且回滚失败…」」那一行，
    #   再删它**后面**紧挨着的 "exit 1\n"（不能删 echo 那行，
    #   否则会误报「写明手动安装」那条红，掩盖真正的 exit 码断言）。
    idx = None
    for i, ln in enumerate(lines):
        if '自动安装失败且回滚失败' in ln:
            idx = i
            break
    if idx is None:
        raise AssertionError("M7：没找到失败分支的错误标记行")
    j = idx + 1
    while j < len(lines) and "exit 1" not in lines[j]:
        if "fi\\n" in lines[j]:
            raise AssertionError("M7：失败分支里找不到 exit 1")
        j += 1
    if j >= len(lines):
        raise AssertionError("M7：失败分支里找不到 exit 1")
    return lines[:j] + lines[j + 1:], ("删掉了失败分支的 exit 1（第 %d 行）" % (j + 1))


def m8_revert_check_installed(lines):
    # ★ 回归 v1.2.45 实机假失败：把成功判定退回「只查 /var/apps/fnstyle 目录」
    #   （这台 fnOS 上该路径不存在 ⇒ 装成功也被判失败 ⇒ 误触发回滚）
    new = []
    hit = 0
    for ln in lines:
        if "list 2>/dev/null | grep -qE" in ln:
            hit += 1
            continue  # 删掉权威判据这一行
        new.append(ln)
    if hit != 1:
        raise AssertionError("M8：预期命中 1 处 list 判据，实际 %d 处" % hit)
    return new, ("删掉了 appcenter-cli list 权威判据")


MUTATIONS = [
    ("M1 撤预检闸门（卸载前不校验 fpk）", m1_gate),
    ("M2 撤回滚分支（卸载后装不上无兜底）", m2_rollback),
    ("M3 fpk 落点改回 /tmp（appcenter 看不见）", m3_tmp_path),
    ("M4 撤下载后完整性校验（半截文件进安装）", m4_download_check),
    ("M5 撤旧版包回收（无回滚料）", m5_recover),
    ("M6 魔数检测退回 od 双空格（真实包被误判）", m6_magic_number),
    ("M7 失败时不再非 0 退出（前端判不出失败）", m7_exit_code),
    ("M8 撤 list 权威判据（装成功也判失败）", m8_revert_check_installed),
]


def main():
    print("=" * 70)
    print("自动更新安装链路探针 · 变异测试（全部必须报红）")
    print("=" * 70)

    # 先跑基线，确认全绿
    print("\n[基线] 未变异源码：")
    f0, p0, reds0, out0 = run_probe(open(SRC, encoding="utf-8").read(), "base")
    if f0 != 0 or p0 <= 0:
        print("  ✗ 基线就不干净（失败 %s / 通过 %s）—— 先修基线再谈变异" % (f0, p0))
        print(out0[-3000:])
        return 1
    print("  ✓ 基线全绿：%d 项通过" % p0)

    all_ok = True
    for name, fn in MUTATIONS:
        print("\n[%s] %s" % (name.split()[0], name))
        new, info = mutate(name, fn)
        if new is None:
            print("  ✗ 变异构造失败：%s" % info)
            all_ok = False
            continue
        f, p, reds, out = run_probe(new, name.split()[0])
        if f == -1:
            # ★ 探针没跑到汇总行 ⇒ 崩了。**崩溃 ≠ 报红**，仍算漏网。
            print("  ✗✗ 探针崩溃（未产出汇总）—— 变异把代码改到语法错误，"
                  "换一个变异方式 ❌")
            print("\n".join(out.splitlines()[-8:]))
            all_ok = False
        elif f > 0:
            print("  ✓ 探针报红 %d 项（通过 %d）⇒ 断言咬住了这个修复点" % (f, p))
            for r in reds[:8]:
                print("      - %s" % r)
            if len(reds) > 8:
                print("      ... 共 %d 项" % len(reds))
        else:
            print("  ✗✗ 假绿！探针仍全绿（失败 %s / 通过 %s）—— 该断言无效" % (f, p))
            all_ok = False

    print("\n" + "=" * 70)
    if all_ok:
        print("变异测试全部通过：%d 个变异均被探针报红 ⇒ 无假绿 ✅"
              % len(MUTATIONS))
        return 0
    print("存在假绿！需要加固探针 ❌")
    return 1


if __name__ == "__main__":
    sys.exit(main())
