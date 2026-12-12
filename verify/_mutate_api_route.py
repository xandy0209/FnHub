#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.39 双向变异测试：证明探针真能抓住「漏 return ⇒ fork 风暴」。

★ 通用判据（v1.2.38 立下，本轮继续用）：
    探针在**未变异**版本上全绿，**不能**证明它有效。
    只有「把缺陷改回去 ⇒ 探针必须报红」才说明它真的在测那个东西。

★ 变异手法：**原地改真实文件**（探针依赖真实的 app/ui/ 下的
  cleanup / monitor_collect 等模块，拷贝到临时目录会缺依赖 ⇒ 服务起不来）。
  ⇒ 每次变异前先备份 + 记 MD5，跑完**必定还原**并校验 MD5 一致。
  ⇒ 任何异常路径都走 finally 还原。

★ 本轮四组变异：
    M1 退回根因：把 `_handle_cleanup_kinds` 的 `return True` 删掉
       ⇒ 探针必须报红（[B]/[C]/[D]/[E]/[K] 至少一项）
    M2 退回路径归一：`_maybe_api_local` 改用裸 `self.path`
       ⇒ 探针必须报红（[C] 带前缀不再零 fork）
    M3 去掉结构性护栏：`_run_cgi` 里的 `_response_sent` 检查删掉
       ⇒ 探针必须报红（[G]）
    M4 去掉熔断闸门：`_run_cgi` 里的熔断判断删掉
       ⇒ 探针必须报红（[H]）

跑法：python3 verify/_mutate_api_route.py
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
SERVER = os.path.join(ROOT, "app", "ui", "fnstyle_server.py")
PROBE = os.path.join(ROOT, "verify", "probe_api_route_normalize.py")


def md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def run_probe():
    p = subprocess.run([sys.executable, PROBE], capture_output=True,
                       text=True, timeout=400, cwd=ROOT)
    out = p.stdout
    m = re.search(r"通过 (\d+) 项，失败 (\d+) 项", out)
    if not m:
        return -1, -1, ["探针输出异常（rc=%s）：\n%s\n%s"
                        % (p.returncode, out[-2000:], p.stderr[-1500:])]
    npass, nfail = int(m.group(1)), int(m.group(2))
    fails = re.findall(r"^  \[FAIL\] (.+)$", out, re.M)
    return npass, nfail, fails


MUTATIONS = []


def mut(name, desc, transform):
    MUTATIONS.append((name, desc, transform))


def m1(src):
    """退回根因：_handle_cleanup_kinds 漏 return True。"""
    anchor = "        # 🔴🔴🔴 v1.2.39：**根因修复** —— 这里原来**漏了 return True**。"
    assert anchor in src, "M1 锚点未命中"
    idx = src.index(anchor)
    tail = src[idx:]
    # 删掉紧随注释块之后的那个 "        return True"
    new_tail, n = re.subn(r"\n        return True\n", "\n", tail, count=1)
    assert n == 1, "M1 未找到目标 return True"
    return src[:idx] + new_tail


mut("M1", "退回根因：_handle_cleanup_kinds 漏 return True", m1)


def m2(src):
    """退回路径归一：_maybe_api_local 用裸 self.path。"""
    old = "        p = self._normalize_api_path()"
    new = "        p = (self.path or '/').split('?', 1)[0].rstrip('/')  # MUTATION-M2"
    assert old in src, "M2 锚点未命中"
    return src.replace(old, new)


mut("M2", "退回路径归一：_maybe_api_local 用裸 self.path", m2)


def m3(src):
    """去掉结构性护栏。"""
    old = """        if getattr(self, "_response_sent", False):
            log("[v1.2.39] ⚠️ 响应已发出但仍走到 CGI 兜底（疑似 handler 漏 return）：%s"
                % (self.path or ""))
            return"""
    new = "        # MUTATION-M3: 结构性护栏已删除"
    assert old in src, "M3 锚点未命中"
    return src.replace(old, new)


mut("M3", "去掉结构性护栏：_run_cgi 不检查 _response_sent", m3)


def m4(src):
    """去掉熔断闸门。"""
    old = """        if _cgi_circuit_open(_path, _now) or not _cgi_rate_allow(_path, _now):
            self._send_json(503, {
                "success": False,
                "error": "CGI 请求过于频繁，服务已熔断保护（请稍后重试）",
            })
            return"""
    new = "        # MUTATION-M4: 熔断闸门已删除"
    assert old in src, "M4 锚点未命中"
    return src.replace(old, new)


mut("M4", "去掉熔断闸门：高频 CGI 请求不再熔断", m4)


def main():
    with open(SERVER, encoding="utf-8") as f:
        base = f.read()
    base_md5 = md5(SERVER)

    backup = tempfile.mktemp(prefix="fnstyle_server_backup_")
    shutil.copy2(SERVER, backup)

    print("=" * 74)
    print("基线（未变异）  MD5=%s" % base_md5)
    print("=" * 74)
    npass, nfail, fails = run_probe()
    print("  通过 %s 项，失败 %s 项" % (npass, nfail))
    if nfail != 0:
        for f_ in fails[:10]:
            print("     - " + f_)
        print("  ⚠️ 基线就不全绿，先修好再谈变异")
        shutil.copy2(backup, SERVER)
        sys.exit(1)
    print("  ✅ 基线全绿")

    results = []
    try:
        for name, desc, transform in MUTATIONS:
            print("\n" + "=" * 74)
            print("%s：%s" % (name, desc))
            print("=" * 74)
            try:
                mutated = transform(base)
            except AssertionError as e:
                print("  ❌ 锚点未命中：%s" % e)
                results.append((name, desc, False, "锚点未命中"))
                continue
            # 写回变异版
            with open(SERVER, "w", encoding="utf-8") as f:
                f.write(mutated)
            npass, nfail, fails = run_probe()
            print("  通过 %s 项，失败 %s 项" % (npass, nfail))
            for f_ in fails[:10]:
                print("     [FAIL] " + f_)
            red = nfail > 0
            print("  %s" % ("✅ 探针报红 ⇒ 真的在测这一项" if red else
                            "❌ 探针仍全绿 ⇒ 假绿！"))
            results.append((name, desc, red, "%s 项失败" % nfail))
            # 还原（每轮都还原，避免累积）
            shutil.copy2(backup, SERVER)
    finally:
        # 无论如何都还原
        shutil.copy2(backup, SERVER)
        os.unlink(backup)

    now_md5 = md5(SERVER)
    print("\n还原校验: MD5 %s ⇒ %s" % (base_md5, "一致 ✅" if now_md5 == base_md5
                                          else "★不一致❌"))

    print("\n" + "=" * 74)
    print("变异测试汇总")
    print("=" * 74)
    allok = (now_md5 == base_md5)
    for name, desc, red, detail in results:
        print("  %s %s —— %s" % ("✅" if red else "❌", name, desc))
        if not red:
            allok = False
    print()
    if allok:
        print("全部变异都被探针抓到了，且源文件已完整还原 ✅")
        sys.exit(0)
    print("存在漏网的变异 或 源文件未还原 ❌")
    sys.exit(1)


if __name__ == "__main__":
    main()
