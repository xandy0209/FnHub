#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""UDMA CRC（ATA 199）「只有较上次巡检增长才提示留意」闭环测试（v1.2.76）。

覆盖：
  A. 巡检闭环：首扫无基线不提示 → 持平不提示 → 增长才 warn → 落库基线后回落 ok
  B. 巡检记录：disk_health / disk_health_hist 写入 udma_crc 与增量；
     流水文本出现 UDMA CRC a→b
  C. collect_disks_detail：快照口径与巡检一致（历史累计不提示、增长提示、沿用巡检增量）
  D. 老库迁移：缺 udma_crc 列的老表能自动 ALTER，首扫不误报
"""
import os
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "ui"))
import storage_collect as sc

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + (("  " + str(extra)) if extra else ""))


ATA_TPL = """Device Model:     WalkDisk WD-SLAA-128C
Serial Number:    WD-CRC0001
Rotation Rate:    Solid State Device
SMART overall-health self-assessment test result: PASSED

ID# ATTRIBUTE_NAME          FLAG     VALUE WORST THRESH TYPE      UPDATED  WHEN_FAILED RAW_VALUE
  5 Reallocated_Sector_Ct   0x0033   100   100   010    Pre-fail  Always       -       0
  9 Power_On_Hours          0x0032   099   099   000    Old_age   Always       -       8761
194 Temperature_Celsius     0x0022   115   095   000    Old_age   Always       -       34
197 Current_Pending_Sector  0x0012   100   100   000    Old_age   Always       -       0
198 Offline_Uncorrectable   0x0010   100   100   000    Old_age   Offline      -       0
199 UDMA_CRC_Error_Count    0x003e   200   200   000    Old_age   Always       -       {crc}
"""


def smart_with_crc(crc):
    txt = ATA_TPL.format(crc=crc)
    return lambda dev: sc._parse_smart_text(txt)


tmp = tempfile.mkdtemp(prefix="fnhub_crc_")
try:
    db = os.path.join(tmp, "storage.db")
    scanner = sc.DiskScanner(db, interval_h=6)
    sc.disk_scan_devices = lambda: [{"dev": "sdc", "size": 128035676160,
                                     "model": "WalkDisk WD-SLAA-128C"}]

    print()
    print("=" * 62)
    print("A. 巡检闭环：首扫无基线 → 持平 → 增长 → 回落")
    print("=" * 62)

    # 第 1 轮：首扫 CRC=60，无基线 → 不提示
    sc.smart_detail = smart_with_crc(60)
    r1 = scanner.scan_once()
    h1 = scanner._read_health().get("sdc") or {}
    check("首扫成功", r1.get("ok") is True, r1.get("error"))
    check("首扫 CRC=60 无基线 → grade=ok 不提示", h1.get("grade") == "ok",
          "grade=%s detail=%s" % (h1.get("grade"), h1.get("detail")))
    check("首扫落库 udma_crc=60", h1.get("udma_crc") == 60, h1.get("udma_crc"))
    check("首扫无增量（udma_crc_delta 为空）", h1.get("udma_crc_delta") is None,
          h1.get("udma_crc_delta"))
    log1 = scanner.read_scan_log(5)[0]
    check("首扫不算变化", log1.get("changed") is False, log1)

    # 第 2 轮：仍 60（持平）→ 不提示
    sc.smart_detail = smart_with_crc(60)
    scanner.scan_once()
    h2 = scanner._read_health().get("sdc") or {}
    check("60→60 持平 → grade=ok", h2.get("grade") == "ok", h2.get("grade"))
    check("60→60 增量=0", h2.get("udma_crc_delta") == 0, h2.get("udma_crc_delta"))
    log2 = scanner.read_scan_log(5)[0]
    check("持平不记为变化", log2.get("changed") is False, log2)

    # 第 3 轮：60 → 61 增长 → 判留意
    sc.smart_detail = smart_with_crc(61)
    r3 = scanner.scan_once()
    h3 = scanner._read_health().get("sdc") or {}
    check("60→61 增长 → grade=warn", h3.get("grade") == "warn", h3.get("grade"))
    check("详情报文含「UDMA CRC 错误 61 个（较上次 +1）」",
          "UDMA CRC 错误 61 个（较上次 +1）" in str(h3.get("detail") or ""),
          h3.get("detail"))
    check("落库基线更新为 61、增量=1",
          h3.get("udma_crc") == 61 and h3.get("udma_crc_delta") == 1,
          "crc=%s delta=%s" % (h3.get("udma_crc"), h3.get("udma_crc_delta")))
    check("汇总统计 warn=1", (r3.get("counts") or {}).get("warn") == 1, r3.get("counts"))
    log3 = scanner.read_scan_log(5)[0]
    check("流水标记变化", log3.get("changed") is True, log3)
    check("流水文本含增长变化（sdc / 留意）",
          "sdc" in (log3.get("summary") or "") and "留意" in (log3.get("summary") or ""),
          log3.get("summary"))
    hist = scanner.read_health_hist("sdc", 20)
    check("历史表写入 udma_crc=61", bool(hist) and hist[0].get("udma_crc") == 61,
          [dict(x) for x in hist[:1]])

    # 第 4 轮：仍 61（不再增长）→ 回到正常（不再持续告警）
    sc.smart_detail = smart_with_crc(61)
    scanner.scan_once()
    h4 = scanner._read_health().get("sdc") or {}
    check("61→61 不再增长 → grade=ok", h4.get("grade") == "ok", h4.get("grade"))
    check("增量归零", h4.get("udma_crc_delta") == 0, h4.get("udma_crc_delta"))
    log4 = scanner.read_scan_log(5)[0]
    check("流水记录由留意恢复正常",
          "正常" in (log4.get("summary") or "") and "sdc" in (log4.get("summary") or ""),
          log4.get("summary"))

    print()
    print("=" * 62)
    print("B. collect_disks_detail 快照口径（与巡检一致）")
    print("=" * 62)
    _orig_lsblk = sc._lsblk_json
    _orig_sd = sc.smart_detail
    try:
        sc._lsblk_json = lambda: [{
            "name": "sdc", "type": "disk", "size": 128035676160,
            "ro": False, "rm": False, "model": "WalkDisk WD-SLAA-128C",
            "mountpoint": "/vol1", "children": [],
        }]
        # 历史值 60、无基线 → 不提示
        sc._DISK_HEALTH_MEM.clear()
        sc.smart_detail = smart_with_crc(60)
        d_hist = sc.collect_disks_detail(with_states=True)[0]
        check("快照：无基线 CRC=60 → grade=ok", d_hist.get("grade") == "ok",
              "grade=%s detail=%s" % (d_hist.get("grade"), d_hist.get("detail")))

        # 基线 60（上次巡检），当前 60 → ok
        hp = {"sdc": {"dev": "sdc", "serial": "WD-CRC0001", "grade": "ok",
                      "defects": 0, "pending_defects": 0, "uncorr": 0,
                      "udma_crc": 60, "udma_crc_delta": 0}}
        sc._DISK_HEALTH_MEM.clear()
        sc.smart_detail = smart_with_crc(60)
        d_same = sc.collect_disks_detail(with_states=True, health_prev=hp)[0]
        check("快照：基线 60 当前 60 → ok、delta=0",
              d_same.get("grade") == "ok" and d_same.get("udma_crc_delta") == 0,
              "grade=%s delta=%s" % (d_same.get("grade"), d_same.get("udma_crc_delta")))

        # 基线 60，当前 61 → warn
        sc._DISK_HEALTH_MEM.clear()
        sc.smart_detail = smart_with_crc(61)
        d_grow = sc.collect_disks_detail(with_states=True, health_prev=hp)[0]
        check("快照：基线 60 当前 61 → warn、delta=1",
              d_grow.get("grade") == "warn" and d_grow.get("udma_crc_delta") == 1,
              "grade=%s delta=%s detail=%s" % (d_grow.get("grade"),
                                               d_grow.get("udma_crc_delta"),
                                               d_grow.get("detail")))

        # 巡检落库后基线 61 / delta 1，当前 61 → 仍提示（沿用巡检增量）
        hp2 = {"sdc": {"dev": "sdc", "serial": "WD-CRC0001", "grade": "warn",
                       "defects": 0, "pending_defects": 0, "uncorr": 0,
                       "udma_crc": 61, "udma_crc_delta": 1}}
        sc._DISK_HEALTH_MEM.clear()
        sc.smart_detail = smart_with_crc(61)
        d_keep = sc.collect_disks_detail(with_states=True, health_prev=hp2)[0]
        check("快照：巡检落库后（61/增量1）仍 warn、delta=1",
              d_keep.get("grade") == "warn" and d_keep.get("udma_crc_delta") == 1,
              "grade=%s delta=%s" % (d_keep.get("grade"), d_keep.get("udma_crc_delta")))
    finally:
        sc._lsblk_json = _orig_lsblk
        sc.smart_detail = _orig_sd

    print()
    print("=" * 62)
    print("C. 老库迁移（缺 udma_crc 列）")
    print("=" * 62)
    old_db = os.path.join(tmp, "old.db")
    conn = sqlite3.connect(old_db)
    conn.execute("""CREATE TABLE disk_health (
                   dev TEXT PRIMARY KEY, serial TEXT, model TEXT, proto TEXT,
                   health TEXT, grade TEXT, defects INTEGER, pending_defects INTEGER,
                   uncorr INTEGER, temp_c INTEGER, power_on_hours INTEGER, rpm TEXT,
                   manufactured TEXT, standby INTEGER, scan_ts REAL, changed_ts REAL,
                   detail TEXT)""")
    conn.execute("""CREATE TABLE disk_health_hist (
                   id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, dev TEXT,
                   grade TEXT, defects INTEGER, pending_defects INTEGER, uncorr INTEGER)""")
    conn.execute("INSERT INTO disk_health(dev, serial, health, grade, defects,"
                 " pending_defects, uncorr, temp_c, scan_ts, detail)"
                 " VALUES ('sdc','WD-CRC0001','PASSED','ok',0,0,0,30,1.0,'SMART 通过')")
    conn.commit()
    conn.close()
    old_scanner = sc.DiskScanner(old_db, interval_h=6)
    sc.smart_detail = smart_with_crc(60)
    r_old = old_scanner.scan_once()
    h_old = old_scanner._read_health().get("sdc") or {}
    check("老库自动迁移并落库 udma_crc=60", h_old.get("udma_crc") == 60,
          "crc=%s err=%s" % (h_old.get("udma_crc"), r_old.get("error")))
    check("老库首扫无基线不误报（grade=ok）", h_old.get("grade") == "ok",
          h_old.get("grade"))
    check("老库首扫不算变化（不刷虚假流水）",
          (r_old.get("changed") or []) == [], r_old.get("changed"))
    # 老库接着增长 → 正常告警
    sc.smart_detail = smart_with_crc(62)
    old_scanner.scan_once()
    h_old2 = old_scanner._read_health().get("sdc") or {}
    check("老库后续增长 60→62 → warn（较上次 +2）",
          h_old2.get("grade") == "warn" and "较上次 +2" in str(h_old2.get("detail") or ""),
          "grade=%s detail=%s" % (h_old2.get("grade"), h_old2.get("detail")))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
print("=" * 62)
print("结果: 通过 %d 项, 失败 %d 项" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项:")
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("🎉 UDMA CRC 增长判级闭环测试全部通过")
