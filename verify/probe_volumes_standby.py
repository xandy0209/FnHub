#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：存储池 /volN 容量采集的休眠保护（v1.2.69）。

背景（老板 2026-12-18）
-----------------------
老板问「软件中的硬盘巡检会不会影响硬盘的休盘？」时核查发现：
  collect_disks() 对休眠盘走 mount_on_standby 跳过 statvfs 并沿用缓存，
  但 collect_volumes() 对 /volN 每轮直接 os.statvfs()，没有这层保护。
老板拍板：「按 collect_disks 的口径给 volN 补上 mount_on_standby」。

v1.2.69 口径
------------
  · states = disk_power_states() 在循环外取一次（与 collect_disks 一致）
  · sleeping = mount_on_standby(vol, states)
  · 休眠盘：只读 _DISK_USAGE_CACHE，无缓存则跳过该池（绝不 statvfs）
  · 非休眠盘：disk_usage(vol) 成功后写入 _DISK_USAGE_CACHE 供后续休眠时沿用
  · 每个池带 "standby" 字段（与 collect_disks 的 entry 对齐）

断言（真实代码 & 变异代码都跑同一份；桩掉 disk_usage / disk_power_states /
_mount_disk_map / isdir，跑真正的 collect_volumes）
--------------------------------------------------
V1  sda=standby、sdb=active；/vol1 有缓存、/vol2 无缓存：
      V1a 休眠池 /vol1 沿用缓存容量，不调用 disk_usage
      V1b 非休眠池 /vol2 调用 disk_usage 并写进 _DISK_USAGE_CACHE
      V1c 休眠池 standby=True、非休眠池 standby=False；缓存值原样出现在结果里
V2  休眠池无缓存 ⇒ 跳过该池（不 statvfs、不出现在结果里），非休眠池照常返回
V3  全部休眠且无缓存 ⇒ 返回 []，零次 disk_usage
V4  disk_power_states() 每次 collect_volumes 只调用 1 次（循环外取、透传）

变异（子进程隔离，每个都必须让指定断言变红）
--------------------------------------------
  M1 if sleeping 恒不成立（休眠盘也 statvfs）        ⇒ V1a / V1c / V2a / V3a 红
  M2 mount_on_standby 不传 states（每池重新探测）     ⇒ V4 红
  M3 非休眠分支不写 _DISK_USAGE_CACHE                 ⇒ V1b 红
  M4 standby 字段恒 False                             ⇒ V1c 红

跑法：
    python3 verify/probe_volumes_standby.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

FAKE_USAGE = {
    "/vol1": {"total": 500 * 10**9, "used": 200 * 10**9, "free": 300 * 10**9,
              "percent": 40, "fsid": 11},
    "/vol2": {"total": 1000 * 10**9, "used": 600 * 10**9, "free": 400 * 10**9,
              "percent": 60, "fsid": 12},
}
CACHED_VOL1 = {"total": 480 * 10**9, "used": 192 * 10**9, "free": 288 * 10**9,
               "percent": 40, "fsid": 11}

MUTATIONS = [
    ("M1", "休眠盘也 statvfs（if sleeping 恒不成立）", ["V1a", "V1c", "V2a", "V3a"]),
    ("M2", "mount_on_standby 不传 states（每池重新探测）", ["V4"]),
    ("M3", "非休眠分支不写 _DISK_USAGE_CACHE", ["V1b"]),
    ("M4", "standby 字段恒 False", ["V1c"]),
]


def run_core(ui_dir):
    if ui_dir not in sys.path:
        sys.path.insert(0, ui_dir)
    import storage_collect as sc

    results = []

    def rec(cid, name, ok, detail=""):
        results.append({"id": cid, "name": name, "ok": bool(ok),
                        "detail": str(detail)[:200]})

    orig_isdir = sc.os.path.isdir
    orig_pool = sc._pool_mountpoints
    orig_usage = sc.disk_usage
    orig_states = sc.disk_power_states
    orig_map = sc._mount_disk_map
    try:
        calls = []
        state_calls = []
        states_map = {}

        def fake_usage(mp):
            calls.append(mp)
            return dict(FAKE_USAGE.get(mp, {"total": 0, "used": 0, "free": 0,
                                            "percent": 0, "fsid": 0}))

        def fake_states(force=False):
            state_calls.append(1)
            return dict(states_map)

        sc.os.path.isdir = lambda p: True
        sc._pool_mountpoints = lambda: ["/vol1", "/vol2"]
        sc._mount_disk_map = lambda: {"/vol1": ["sda"], "/vol2": ["sdb"]}
        sc.disk_usage = fake_usage
        sc.disk_power_states = fake_states

        def setup(states, cache=None):
            states_map.clear()
            states_map.update(states)
            calls[:] = []
            state_calls[:] = []
            sc._DISK_USAGE_CACHE.clear()
            if cache:
                for k, v in cache.items():
                    sc._DISK_USAGE_CACHE[k] = dict(v)

        # ---- V1：sda=standby、sdb=active；/vol1 有缓存、/vol2 无缓存
        setup({"sda": "standby", "sdb": "active/idle"}, {"/vol1": CACHED_VOL1})
        vols = sc.collect_volumes()
        by = {v["name"]: v for v in vols}
        rec("V1a", "休眠池 /vol1 沿用缓存容量、不调用 disk_usage",
            "/vol1" not in calls and "vol1" in by
            and by["vol1"]["total"] == CACHED_VOL1["total"],
            "calls=%r total=%r" % (calls, by.get("vol1", {}).get("total")))
        rec("V1b", "非休眠池 /vol2 调用 disk_usage 并写入 _DISK_USAGE_CACHE",
            "/vol2" in calls
            and sc._DISK_USAGE_CACHE.get("/vol2", {}).get("total")
            == FAKE_USAGE["/vol2"]["total"],
            "calls=%r cache=%r" % (calls, sc._DISK_USAGE_CACHE.get("/vol2")))
        ok_c = ("vol1" in by and "vol2" in by
                and by["vol1"].get("standby") is True
                and by["vol2"].get("standby") is False
                and by["vol1"]["used"] == CACHED_VOL1["used"]
                and by["vol1"]["percent"] == CACHED_VOL1["percent"]
                and by["vol1"]["path"] == "/vol1")
        rec("V1c", "休眠池 standby=True / 非休眠池 standby=False，缓存值原样出现在结果里",
            ok_c, "vol1=%r vol2=%r" % (by.get("vol1"), by.get("vol2")))

        # ---- V2：休眠池无缓存 ⇒ 跳过该池
        setup({"sda": "standby", "sdb": "active/idle"})
        vols = sc.collect_volumes()
        names = [v["name"] for v in vols]
        rec("V2a", "休眠池无缓存 ⇒ 跳过、不 statvfs；非休眠池照常返回",
            "/vol1" not in calls and names == ["vol2"],
            "calls=%r names=%r" % (calls, names))

        # ---- V3：全部休眠且无缓存 ⇒ [] 且零次 disk_usage
        setup({"sda": "standby", "sdb": "standby"})
        vols = sc.collect_volumes()
        rec("V3a", "全部休眠且无缓存 ⇒ 返回 [] 且零次 disk_usage",
            vols == [] and calls == [],
            "vols=%r calls=%r" % (vols, calls))

        # ---- V4：disk_power_states 每次 collect_volumes 只调 1 次
        setup({"sda": "standby", "sdb": "active/idle"}, {"/vol1": CACHED_VOL1})
        sc.collect_volumes()
        rec("V4", "disk_power_states 每次 collect_volumes 只调用 1 次（循环外取、透传）",
            len(state_calls) == 1, "state_calls=%d" % len(state_calls))
    except Exception as e:
        rec("ERR", "run_core 异常", False, repr(e))
    finally:
        sc.os.path.isdir = orig_isdir
        sc._pool_mountpoints = orig_pool
        sc.disk_usage = orig_usage
        sc.disk_power_states = orig_states
        sc._mount_disk_map = orig_map
        sc._DISK_USAGE_CACHE.clear()
    return results


def _replace_once(src, old, new, tag):
    if old not in src:
        raise RuntimeError("%s 变异器失效：找不到目标代码" % tag)
    return src.replace(old, new, 1)


def mutator(name, ui_dir):
    p = os.path.join(ui_dir, "storage_collect.py")
    src = open(p, encoding="utf-8").read()
    if name == "M1":
        old = ("            if sleeping:\n"
               "                usage = _DISK_USAGE_CACHE.get(vol)")
        new = ("            if False:\n"
               "                usage = _DISK_USAGE_CACHE.get(vol)")
    elif name == "M2":
        old = "            sleeping = mount_on_standby(vol, states)"
        new = "            sleeping = mount_on_standby(vol)"
    elif name == "M3":
        old = "                _DISK_USAGE_CACHE[vol] = dict(usage)"
        new = "                usage = usage  # M3"
    elif name == "M4":
        old = '\n                "standby": bool(sleeping),\n'
        new = '\n                "standby": False,\n'
    else:
        raise RuntimeError("未知变异 %s" % name)
    src = _replace_once(src, old, new, name)
    open(p, "w", encoding="utf-8").write(src)


def _child(ui_dir):
    res = run_core(ui_dir)
    print("RESULT_JSON:" + json.dumps(res, ensure_ascii=False))
    return 0


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--emit-json":
        return _child(sys.argv[2])

    print("探针 UI 目录: %s" % UI)
    real = run_core(UI)
    passed = 0
    failed = []
    for it in real:
        if it["ok"]:
            passed += 1
            print("  ✓ [%s] %s" % (it["id"], it["name"]))
        else:
            failed.append(it)
            print("  ✗ [%s] %s  %s" % (it["id"], it["name"], it["detail"]))

    print("\n=== 变异测试（防假绿：每个变异都必须让指定断言变红）===")
    mut_fail = []
    for name, desc, expect_red in MUTATIONS:
        tmp = tempfile.mkdtemp(prefix="probe_vol_%s_" % name)
        try:
            ui_copy = os.path.join(tmp, "ui")
            shutil.copytree(UI, ui_copy,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc",
                                                          ".DS_Store"))
            mutator(name, ui_copy)
            proc = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "--emit-json", ui_copy],
                capture_output=True, text=True, timeout=120)
            line = ""
            for ln in proc.stdout.splitlines():
                if ln.startswith("RESULT_JSON:"):
                    line = ln[len("RESULT_JSON:"):]
            if not line:
                print("  ✗ %s 子进程没产出结果 rc=%s" % (name, proc.returncode))
                print(proc.stderr[-500:])
                mut_fail.append((name, "no-json"))
                continue
            res = json.loads(line)
            res_map = {r["id"]: r["ok"] for r in res}
            red = sorted([cid for cid, ok in res_map.items() if not ok])
            hit = [cid for cid in expect_red if cid in red]
            ok_red = len(hit) == len(expect_red)
            mostly_ok = (len(res) - len(red)) >= 2
            print("  --- %s %s ---" % (name, desc))
            print("      变红断言: %s" % (", ".join(red) if red else "（无）"))
            print("  %s [%s-1] 指定断言变红（期望 %s）"
                  % ("✓" if ok_red else "✗", name, "/".join(expect_red)))
            print("  %s [%s-2] 多数断言仍通过（%d/%d）"
                  % ("✓" if mostly_ok else "✗", name, len(res) - len(red), len(res)))
            if not ok_red:
                mut_fail.append((name, "expect %s red, got %s" % (expect_red, red)))
            if not mostly_ok:
                mut_fail.append((name, "too many red: %s" % red))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    total_pass = passed + (len(MUTATIONS) * 2 - len(mut_fail))
    total_fail = len(failed) + len(mut_fail)
    print("\n" + "=" * 62)
    print("结果：通过 %d 项 / 失败 %d 项" % (total_pass, total_fail))
    if failed or mut_fail:
        print("失败明细：")
        for it in failed:
            print("  ✗ [%s] %s  %s" % (it["id"], it["name"], it["detail"]))
        for n, d in mut_fail:
            print("  ✗ 变异 %s：%s" % (n, d))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
