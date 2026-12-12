#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量回归批跑器（v1.2.38 新增）。

★ 为什么要它：全量回归有 100+ 个探针，手敲一遍既慢又容易漏。
  ★ 关键：必须输出**逐探针**的结果，才能做**基线对比**
    （规则 97.16：绝对通过数不是指标，判据是「基线通过、现在失败」的集合为空）。

用法：
    python3 verify/_run_regression.py                # 跑全量，输出到 stdout
    python3 verify/_run_regression.py --out base.txt # 同时存档
"""
import os
import subprocess
import sys
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
VERIFY = os.path.join(ROOT, "verify")

# ★ 排除项（理由写在后面，勿乱加）：
#   _*.py            —— 以下划线开头的是**辅助/被调用**脚本，不是独立探针
#   nas_*            —— 需要真 NAS 连通，本机跑不了（基线与改动后同样失败）
#   *_preview.py     —— 生成预览页的辅助脚本
#   probe_cleanup_result_color.py —— ★ 本轮新增探针，**基线时不存在**，
#                        故基线阶段跳过（改动后单独跑，见 --new-only）
SKIP_PREFIX = ("_", "nas_")
SKIP_EXACT = ("_cleanup_select_all_preview.py",)


def collect():
    files = []
    for name in sorted(os.listdir(VERIFY)):
        if not name.endswith(".py"):
            continue
        if name in SKIP_EXACT:
            continue
        if name.startswith(SKIP_PREFIX):
            continue
        if name in ("probe_cleanup_result_color.py",):
            continue
        if not (name.startswith("probe_") or name.startswith("verify_")):
            continue
        files.append(os.path.join(VERIFY, name))
    return files


def run_one(path, timeout):
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, path], capture_output=True,
                           text=True, timeout=timeout)
        out = r.stdout + ("\n" + r.stderr if r.stderr else "")
        rc = r.returncode
    except subprocess.TimeoutExpired:
        out = "TIMEOUT after %ss" % timeout
        rc = -9
    dt = time.time() - t0
    return rc, out, dt


def main():
    args = sys.argv[1:]
    outfile = None
    timeout = 180
    if "--out" in args:
        outfile = args[args.index("--out") + 1]
    if "--timeout" in args:
        timeout = int(args[args.index("--timeout") + 1])

    files = collect()
    lines = []
    passed, failed = [], []
    print("=== 全量回归：%d 个探针 ===" % len(files))
    for i, p in enumerate(files, 1):
        name = os.path.basename(p)
        rc, out, dt = run_one(p, timeout)
        # 提取探针自己的结论行（各探针格式不一，取含「通过」/「失败」的最后一行）
        verdict = ""
        for ln in reversed(out.strip().splitlines()):
            if ("通过" in ln or "失败" in ln or "FAIL" in ln or "PASS" in ln) and len(ln) < 200:
                verdict = ln.strip()
                break
        ok = rc == 0
        (passed if ok else failed).append(name)
        tag = "PASS" if ok else "FAIL"
        print("[%3d/%d] %-8s %-46s %5.1fs  %s" %
              (i, len(files), tag, name, dt, verdict[:90]))
        lines.append("%s\t%s\t%d\t%s" % (tag, name, rc, verdict))
        sys.stdout.flush()

    print("\n=== 汇总：PASS %d / FAIL %d ===" % (len(passed), len(failed)))
    for f in failed:
        print("  FAIL: " + f)

    if outfile:
        with open(outfile, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        print("已存档 → " + outfile)
    return 0


if __name__ == "__main__":
    sys.exit(main())
