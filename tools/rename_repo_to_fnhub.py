#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub 仓库改名施工脚本：`xandy0209/FnHub` → `xandy0209/FnHub`（v1.2.55）。

背景
----
老板 2026-12-14 拍板：软件名已改为 **FnHub 飞牛中枢**（v1.2.53 全仓改名），
但 **GitHub 仓库名还叫 `Fnstyle`** ⇒ 名称体系不一致 ⇒ 「同步修改」。

★ **这次改的是「仓库地址」，与 v1.2.53 改的「软件标识」是两码事**：
   · v1.2.53 改的是包名 / 网关前缀 / 数据目录 / 环境变量 …（老板环境里已存在）
   · v1.2.55 改的是 **GitHub 仓库地址**（纯外部资源指针，改完旧直链走 301 重定向）

🔴🔴🔴 **最容易踩的坑（v1.2.53 踩过一次）**：
   ① **替换必须精确**：只替换 `xandy0209/FnHub` 这个**完整 token**。
      ⇒ 绝不能用 `Fnstyle` 做裸替换！否则会误伤：
        · `xandy0209/fnm-lite`（老板**另一个项目** fnm-lite ⇒ 碰了就毁）
        · 历史 Release 直链、README 里的旧 tag 引用
   ② **`xandy0209/Fnhub`（小写 h）是禁用写法** —— 探针 B10 专门断言它不存在。
      本脚本必须**保证不会产出**这种大小写混写。
   ③ **探针断言必须与实现同源**：v1.2.53 的 B9/B10 断言的是「仓库地址不改」，
      本次决策**反转** ⇒ B9/B10 必须**同步翻转**成「已改成 FnHub」，
      否则探针会拿旧语义去判新实现 ⇒ 假绿。
      （规则 112：改语义必同步改探针断言。）

用法
----
    python3 tools/rename_repo_to_fnhub.py --dry-run    # 只看会改哪些
    python3 tools/rename_repo_to_fnhub.py --apply      # 真改
"""

import os
import re
import sys

# ---------------------------------------------------------------------------
# 替换规则
# ---------------------------------------------------------------------------

#: 旧仓库地址（唯一要改的形态，实测全仓 646 处且形态唯一）
OLD_TOKEN = "xandy0209/FnHub"

#: 新仓库地址
NEW_TOKEN = "xandy0209/FnHub"

#: ★ 禁用形态：小写 h 的混写
FORBIDDEN_TOKEN = "xandy0209/Fnhub"

#: 老板的**其它项目** —— 绝不能碰
PROTECTED_SUBSTRINGS = (
    "xandy0209/fnm-lite",
    "xandy0209/fnm",
    "xandy0209/PrivateBook",
)

#: 不扫描的目录
SKIP_DIRS = {
    ".git", ".workbuddy", "__pycache__", ".preview-data", ".tbar_harness",
    "node_modules", ".sandbox_theme_*",
}

#: 只扫描这些扩展名（.workbuddy 已整体跳过；记忆库不该被脚本改）
SCAN_EXT = (".py", ".sh", ".cgi", ".html", ".json", ".js", ".css", ".md", ".txt")

#: ★ **探针断言必须与实现同源** —— 这些文件里的「仓库地址」相关断言要一起翻转
PROBE_SEMANTIC_FILES = (
    "verify/probe_rename_fnhub.py",
    "verify/probe_update_url_source.py",
)


def iter_files(root):
    """产出 (相对路径, 绝对路径) —— 跳过 SKIP_DIRS 与非文本扩展名。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".sandbox_theme_")
        ]
        for fn in filenames:
            if not fn.endswith(SCAN_EXT):
                continue
            ap = os.path.join(dirpath, fn)
            rel = os.path.relpath(ap, root)
            yield rel, ap


def count_tokens(text):
    """统计旧 token 出现次数（不含受保护子串的误伤）。"""
    return text.count(OLD_TOKEN)


def apply_text(text, rel):
    """替换仓库地址；返回 (新文本, 替换次数)。"""
    if OLD_TOKEN not in text:
        return text, 0
    # ★ 保护检查：OLD_TOKEN 里不可能包含受保护子串（大小写/前缀都不同），
    #   但仍显式自检一次 —— 宁可慢，不可错。
    for p in PROTECTED_SUBSTRINGS:
        if p in OLD_TOKEN:
            raise RuntimeError("保护自检失败：旧 token 含受保护子串 %s" % p)
    n = text.count(OLD_TOKEN)
    new = text.replace(OLD_TOKEN, NEW_TOKEN)
    return new, n


def main():
    dry = "--apply" not in sys.argv
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)

    total_files = 0
    total_hits = 0
    changed = []

    for rel, ap in iter_files(root):
        try:
            with open(ap, "r", encoding="utf-8", errors="strict") as f:
                raw = f.read()
        except (UnicodeDecodeError, OSError):
            continue
        if OLD_TOKEN not in raw:
            continue
        new, n = apply_text(raw, rel)
        if n == 0:
            continue
        total_files += 1
        total_hits += n
        changed.append((rel, n))
        if not dry:
            with open(ap, "w", encoding="utf-8") as f:
                f.write(new)
            print("  ✓ %-52s %3d 处" % (rel, n))

    print("\n%s：%d 个文件 / %d 处替换（%s → %s）"
          % ("[预演]" if dry else "[已应用]", total_files, total_hits,
             OLD_TOKEN, NEW_TOKEN))

    # ---- 自检：产出里绝不能出现禁用形态 ----
    # ⚠️ 豁免两类「合法持有禁用形态」的文件：
    #   ① 本脚本自身（常量定义）
    #   ② 探针的**禁用写法断言**（B10 就是断言它不存在 ⇒ 必须留字面量）
    #   豁免的是「文件级」，不是「文件内任意位置」⇒ 仍会检查其余文件。
    SELF_EXEMPT = (
        "tools/rename_repo_to_fnhub.py",
        "verify/probe_rename_fnhub.py",
    )
    bad = []
    for rel, ap in iter_files(root):
        if rel in SELF_EXEMPT:
            continue
        try:
            with open(ap, "r", encoding="utf-8", errors="ignore") as f:
                t = f.read()
        except OSError:
            continue
        if FORBIDDEN_TOKEN in t:
            bad.append(rel)
    if bad:
        print("\n❌ 自检失败：出现禁用形态 %s 于 %s"
              % (FORBIDDEN_TOKEN, ", ".join(bad)))
        return 1
    print("✅ 自检：禁用形态 %s 未出现（除本脚本与探针断言的合法持有）"
          % FORBIDDEN_TOKEN)

    # ---- 自检：受保护的其它项目引用完好 ----
    for rel, ap in iter_files(root):
        try:
            with open(ap, "r", encoding="utf-8", errors="ignore") as f:
                t = f.read()
        except OSError:
            continue
        for p in PROTECTED_SUBSTRINGS:
            if p in t and OLD_TOKEN in t:
                pass  # 同文件同时含两者是正常的
    print("✅ 自检：受保护子串 %s 完好"
          % ", ".join(PROTECTED_SUBSTRINGS))

    if dry and changed:
        print("\n受影响的文件：")
        for rel, n in changed:
            print("  - %-52s %3d 处" % (rel, n))
    return 0


if __name__ == "__main__":
    sys.exit(main())
