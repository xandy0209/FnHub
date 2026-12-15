#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：升级后刷新桌面壳时，内容没变就**不重装**（v1.2.64 方案 A）。

★ 老板 2026-12-15 实机反馈：「更新后个性化配置下发很慢」
------------------------------------------------------------
真机实测（NAS post_upgrade.log，8 次升级同一形态）：
    20:42:02  开始重发壳
    20:43:13  重发壳完成          ← **71 秒**，占 97 秒总时长的 73%
    4 个桌面壳，每个约 17.7 秒（卸载 + 装回）

★ 为什么这 71 秒基本是白花的
------------------------------
刷新闸门的判据是「壳的 `ui/shell_version` 标记 == 当前主应用版本」，
版本一变就判「需刷新」⇒ 4 个壳全部卸载重装。
但壳 fpk 里打包的东西是：ui/images/icon_*、ui/index.cgi、ui/index.html（承载页）、
ui/config、ui/external_url、config/privilege、config/resource
—— **除 ui/shell_version 这一个文本文件外，全部与主应用版本无关**。
⇒ 71 秒干的事，实质只是把一个文本文件里的版本号改一下。

★ 修法
------
先比内容（逐文件 sha256，**排除 ui/shell_version**）：
  · 完全一致 ⇒ 只原子改写 shell_version 标记（毫秒级），跳过 appcenter 卸载/安装
  · 有任何不同 / 有任何不确定 ⇒ 照旧完整重装（绝不为了快而漏更新）

★ 本探针怎么测（断言行为/产物，不查源码字符串）
------------------------------------------------
  · 用**真实的 build_shell_fpk()** 造壳包（不手搓一份假的，否则测的是副本）
  · 把包里的 app.tgz 解到 sandbox 的 `<base>/<pkg>/target/`，这就是「已安装的壳」
  · 然后调**真实的** installed_shell_content_same() / mark_shell_version() 看结果

  场景：
    S1 已装壳与安装包内容一致（仅 shell_version 不同）⇒ 判 same
    S2 已装壳某个文件内容被改过                    ⇒ 判 not-same（必须重装）
    S3 已装壳缺文件                                ⇒ 判 not-same
    S4 已装壳目录不存在                            ⇒ 判 not-same
    S5 安装包不存在                                ⇒ 判 not-same
    S6 mark_shell_version 真的把标记改对、原子、不留临时文件
    S7 mark 之后仍判 same（证明「排除 shell_version」这一条真的生效）
    S8 幂等：连比 3 次结论一致（fpk 字节可复现，不会时好时坏）

  变异（F1~F3）：把修好的逻辑逐条改坏 ⇒ 对应用例必须变红，证明探针抓得住
    F1 不排除 ui/shell_version        ⇒ S1 / S7 必须变红
    F2 只比「文件存在」不比内容        ⇒ S2 必须变红
    F3 找不到 target 时返回 True       ⇒ S4 必须变红
"""
import io
import os
import shutil
import sys
import tarfile
from pathlib import Path

SRC = Path('/Volumes/SSD-Data/trae/FnOsApp')
S = Path('/tmp/fnhub_shell_mark_probe')

CHECKS = []


def check(item, ok, detail=""):
    ok = bool(ok)
    CHECKS.append((item, ok, detail))
    print("  %s %-58s %s" % ("✅" if ok else "❌", item, detail))
    return ok


def load_module(tag="dd", mutator=None):
    """把真实的 docker_desktop.py 加载成独立模块（隔离全局状态）。

    mutator(src_text) -> src_text：用于变异测试（把逻辑改坏）。
    """
    p = SRC / "app" / "ui" / "docker_desktop.py"
    src = p.read_text(encoding="utf-8")
    if mutator is not None:
        new = mutator(src)
        if new == src:
            raise RuntimeError("变异器没改到任何代码 ⇒ 变异无效")
        src = new
    mod = type(sys)(tag)
    mod.__file__ = str(p)
    exec(compile(src, str(p), "exec"), mod.__dict__)
    return mod


def _extract_app_tgz(fpk, dst):
    """把 fpk 内层 app.tgz 解到 dst（这就是壳装好后的 target/ 形态）。"""
    with tarfile.open(fpk, "r:gz") as tf:
        m = tf.getmember("app.tgz")
        raw = tf.extractfile(m).read()
    os.makedirs(dst, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as itf:
        itf.extractall(dst)


def build_case(name, version="1.2.63"):
    """造一个 case 目录：返回 (bases, fpk路径, target目录)。"""
    root = S / name
    if root.exists():
        shutil.rmtree(root)
    apps = root / "var" / "apps"
    cache = root / "cache"
    apps.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    pkg = "fnhubdesk-%s" % name
    fpk = cache / ("%s.fpk" % pkg)
    mod = load_module("dd_build_%s" % name)
    ok, msg = mod.build_shell_fpk(pkg, "测试入口", 9910, str(fpk), version=version)
    if not ok:
        raise RuntimeError("build_shell_fpk 失败：%s" % msg)
    target = apps / pkg / "target"
    _extract_app_tgz(fpk, target)
    return str(apps), str(fpk), target, pkg


def mutate_drop_exclude(text):
    """F1：不把 ui/shell_version 排除在指纹外。"""
    return text.replace(
        '                if ti.name == "ui/shell_version":\n'
        '                    continue\n', '', 1)


def mutate_exists_only(text):
    """F2：只比文件存在，不比内容。"""
    return text.replace('        if got != want:\n'
                        '            return False, "内容不同：%s" % rel\n',
                        '        if False:\n'
                        '            return False, "内容不同：%s" % rel\n', 1)


def mutate_target_always_ok(text):
    """F3：找不到 target 也敢说「一致」。"""
    return text.replace('    if not target:\n'
                        '        return False, "找不到已安装壳的目录（可能已被卸载）"\n',
                        '    if not target:\n'
                        '        return True, "找不到目录也算一致（变异）"\n', 1)


def run_scenarios(mod):
    """正常组：用真实函数判 8 个场景。返回结论表。"""
    bases, fpk, target, pkg = build_case("s1")
    res = {}

    # S1：内容一致（mark 之前，已装标记是旧版本 1.2.55）
    (target / "ui" / "shell_version").write_text("1.2.55\n", encoding="utf-8")
    same, why = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
    res["S1"] = (same, why)
    check("S1 内容一致（仅 shell_version 是旧值）⇒ 判「可免重装」", same, why)

    # S7：mark 之后仍判 same（排除项真的生效）
    ok_m, msg_m = mod.mark_shell_version(pkg, "1.2.63", bases=[bases])
    got = (target / "ui" / "shell_version").read_text(encoding="utf-8").strip()
    same2, why2 = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
    res["S7"] = (same2, why2)
    check("S7 改写标记后仍判「可免重装」", same2, why2)

    # S6：标记写对了、原子、不留 .tmp
    leftovers = [p.name for p in (target / "ui").iterdir()
                 if ".tmp." in p.name]
    check("S6 mark_shell_version 写对了版本号且无 .tmp 残留",
          ok_m and got == "1.2.63" and not leftovers,
          "ok=%s 内容=%r 残留=%r" % (ok_m, got, leftovers))

    # S2：改一个已装文件的内容 ⇒ 必须判不复用
    idx = target / "ui" / "index.html"
    orig = idx.read_bytes()
    idx.write_bytes(orig + b"<!-- changed -->\n")
    same3, why3 = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
    res["S2"] = (same3, why3)
    check("S2 已装壳有一处内容不同 ⇒ 判「需要重装」",
          (not same3) and ("内容不同" in why3), why3)
    idx.write_bytes(orig)

    # S3：缺文件 ⇒ 必须判不复用
    vic = target / "ui" / "index.cgi"
    keep = vic.read_bytes()
    vic.unlink()
    same4, why4 = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
    res["S3"] = (same4, why4)
    check("S3 已装壳缺文件 ⇒ 判「需要重装」",
          (not same4) and ("缺少文件" in why4), why4)
    vic.write_bytes(keep)
    os.chmod(vic, 0o755)

    # S4：target 目录不存在
    moved = target.with_name("target_moved")
    target.rename(moved)
    same5, why5 = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
    res["S4"] = (same5, why5)
    check("S4 已装壳目录不存在 ⇒ 判「需要重装」",
          (not same5) and ("找不到已安装壳" in why5), why5)
    moved.rename(target)

    # S5：安装包不存在
    same6, why6 = mod.installed_shell_content_same(pkg, fpk + ".nope", bases=[bases])
    res["S5"] = (same6, why6)
    check("S5 安装包不存在 ⇒ 判「需要重装」", not same6, why6)

    # S8：幂等（fpk 字节可复现 ⇒ 连比 3 次结论不变）
    trio = []
    for _ in range(3):
        trio.append(mod.installed_shell_content_same(pkg, fpk, bases=[bases])[0])
    check("S8 连比 3 次结论一致（不 flaky）", trio == [True, True, True], trio)

    return res


def run_mutations():
    """变异组：把修好的逻辑改坏 ⇒ 对应用例必须变红。"""
    out = {}

    # F1：不排除 shell_version ⇒ S1/S7 必须判「需重装」
    try:
        mod = load_module("dd_f1", mutate_drop_exclude)
        bases, fpk, target, pkg = build_case("f1")
        (target / "ui" / "shell_version").write_text("1.2.55\n", encoding="utf-8")
        same, why = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
        out["F1"] = (not same, why)
    except RuntimeError as e:
        out["F1"] = (False, str(e))

    # F2：只比存在不比内容 ⇒ S2 必须仍判「可免重装」（即漏判）
    try:
        mod = load_module("dd_f2", mutate_exists_only)
        bases, fpk, target, pkg = build_case("f2")
        (target / "ui" / "shell_version").write_text("1.2.55\n", encoding="utf-8")
        idx = target / "ui" / "index.html"
        idx.write_bytes(idx.read_bytes() + b"<!-- changed -->\n")
        same, why = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
        out["F2"] = (same, why)          # 改坏后**应当**误判为一致
    except RuntimeError as e:
        out["F2"] = (False, str(e))

    # F3：找不到目录也说一致 ⇒ S4 必须误判
    try:
        mod = load_module("dd_f3", mutate_target_always_ok)
        bases, fpk, target, pkg = build_case("f3")
        target.rename(target.with_name("target_moved"))
        same, why = mod.installed_shell_content_same(pkg, fpk, bases=[bases])
        out["F3"] = (same, why)          # 改坏后**应当**误判为一致
    except RuntimeError as e:
        out["F3"] = (False, str(e))

    return out


def main():
    print("=" * 78)
    print("探针：壳内容一致 ⇒ 只改版本标记，不重装（v1.2.64 方案 A）")
    print("=" * 78)

    print("\n--- 正常组（真实 build_shell_fpk + 真实判定函数）---")
    mod = load_module("dd_main")
    run_scenarios(mod)

    print("\n--- 变异组（把修好的逻辑改坏 ⇒ 对应用例必须变红）---")
    muts = run_mutations()
    check("F1 不排除 ui/shell_version ⇒ 一致也会被判「需重装」",
          muts["F1"][0], muts["F1"][1])
    check("F2 只比文件存在 ⇒ 内容被改也误判「可免重装」",
          muts["F2"][0], muts["F2"][1])
    check("F3 找不到目录也说一致 ⇒ 误判「可免重装」",
          muts["F3"][0], muts["F3"][1])

    npass = sum(1 for _, ok, _ in CHECKS if ok)
    total = len(CHECKS)
    print("\n" + "=" * 78)
    print("结果：%d / %d 通过" % (npass, total))
    if npass != total:
        print("\n未通过项：")
        for item, ok, detail in CHECKS:
            if not ok:
                print("  ❌ %s  %s" % (item, detail))
    print("=" * 78)
    return 0 if npass == total else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as e:
        import traceback
        traceback.print_exc()
        print("探针异常终止: %r" % e)
        sys.exit(2)
