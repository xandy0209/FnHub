#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★ 复现并验证「归档停摆」问题（v1.1.102）

现象（实机 2026-11-29 22:5x）
--------------------------
FnHub 是 2026-11-27 23:39 才装到 NAS 上的（`metrics` 表最早点 = 11/27 23:39）。
实机 `/api/power/daily` 返回：
    11/22 ~ 11/26  kwh=null  power_h=null   （应用还没装）
    11/27          kwh=0.0091 power_h=0.3    （当天只采到 18 分钟）
    11/28          kwh=0.7473 power_h=23.66   （完整一天）
    11/29          kwh=0.7308 power_h=22.96   （今天）
而 `daily_summary` 归档表 **0 行**，`meta.daily_archived_until` = 2026-11-23 00:00。

根因
----
`cleanup()` 每小时调一次 `archive_daily(cutoff)`，而 cutoff = now - 7 天（保留期）。
`archive_daily(target)` 的归档区间是 [水位线, target) ⇒
  水位线 = 11-23 00:00、target = 11-23 00:00（向上取整到自然日）⇒ **空区间**
⇒ 一行都归档不进去。

也就是说：**归档的启动条件被「保留期 7 天」绑架了**。
归档表是「删除原始点前的保险」，可 7 天内不删任何东西 ⇒ 保险永远不启动 ⇒
daily_summary 永远是空的 ⇒ 每天的汇总全靠 `daily_rows()` 的**实时尾段**现算。

实时尾段本身没错（实机 11/28 的 23.66h 是对的），但它有两个真问题：
  ① **尾段每次都要扫 metrics 全量原始点**（7 天保留期 = 上万点）⇒ 越用越慢；
  ② **`_integrate_points` 消费 `kwh@HH` 小时桶**，实时尾段不产小时桶
     ⇒ 谷/平拆分在尾段区间拿不到分桶数据。

修法
----
归档的语义应当是「把**已结束的完整自然日**沉淀进 daily_summary」，
与「保留期删除线」**解耦**：
  · `archive_daily` 的 target 取 max(调用方给的 target, 今天 00:00)
    ⇒ 已结束的完整日全部入档；今天留在 metrics，由实时尾段负责（不重复算）。
  · 水位线推进到今天 00:00 ⇒ `daily_rows` 的 tail_start = 今天 00:00 ⇒ 衔接无缝。

⚠️ 关键风险：**归档值必须与「实时算出来的同一天」口径一致**，
   否则切换那天（尾段 → 归档）的柱子高度会突变。
   本脚本 A~F 段专门验证这一点。

用法：python3 verify/repro_archive_stall.py
"""
import os
import sys
import time
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(BASE, 'app', 'ui')
sys.path.insert(0, UI)

import storage_collect as sc  # noqa: E402

PASS = 0
FAIL = 0


def check(label, ok, extra=''):
    global PASS, FAIL
    if ok:
        PASS += 1
        print('  ✓ %s' % label)
    else:
        FAIL += 1
        print('  ✗ %s%s' % (label, ('  → %s' % extra) if extra else ''))


def day_start(ts):
    lt = time.localtime(ts)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def build_store(days=3, points_per_day=48, watts=30.0, wm_override=None):
    """建临时历史库：days 天、恒定 watts 的功率点。

    wm_override：指定 meta.daily_archived_until 的初值（模拟老库水位线）。
    """
    tmpdir = tempfile.mkdtemp(prefix='fnst_arch_')
    db = os.path.join(tmpdir, 'storage.db')
    store = sc.HistoryStore(db)
    now = time.time()
    start = day_start(now - (days - 1) * 86400)
    step = 86400.0 / points_per_day
    rows = []
    t = start
    while t < now:
        rows.append((t, 'power', watts))
        t += step
    store.write(rows)
    if wm_override is not None:
        conn = store._connect(write=True)
        try:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('daily_archived_until', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (repr(wm_override),))
            conn.commit()
        finally:
            conn.close()
    return store, len(rows)


def daily_count(store):
    conn = store._connect()
    try:
        return conn.execute("SELECT count(*) FROM daily_summary").fetchone()[0]
    finally:
        conn.close()


def summary_map(store):
    """返回 {day: {key: value}}。"""
    conn = store._connect()
    try:
        out = {}
        for day, k, v in conn.execute(
                "SELECT day, metric, value FROM daily_summary"):
            out.setdefault(day, {})[k] = v
        return out
    finally:
        conn.close()


def main():
    print('=== 复现「归档停摆」（实机 2026-11-29 的现象）===\n')

    # ---- A) 复现：应用装不满 7 天 ⇒ 归档表永远空 ----
    print('[A] 复现旧行为')
    store, npts = build_store(days=3)
    n_before = daily_count(store)
    # ⚠️ 必须走**真实调用路径** cleanup() → archive_daily(cutoff)
    #    （而不是直接调 archive_daily）—— 否则测不到「target 被保留期绑架」这个根因。
    store.cleanup()
    n_after = daily_count(store)
    check('cleanup() 后 daily_summary 有内容（修复目标）',
          n_after > n_before, 'before=%d after=%d' % (n_before, n_after))
    check('归档的天数 ≥ 1（已结束的完整日入档）', n_after >= 1, '%d 行' % n_after)

    # ---- A2) 直接验证旧行为的根因：target 被保留期绑架 ⇒ 空区间 ----
    store_a2, _ = build_store(days=3)
    n_a2 = store_a2.archive_daily(time.time() - sc.HISTORY_RETENTION_DAYS * 86400)
    check('旧行为根因：archive_daily(cutoff=now-7d) 归档 0 行（空区间）',
          n_a2 == 0, '返回 %d' % n_a2)

    # ---- B) 修好后：已结束的完整自然日必须入档 ----
    print('\n[B] 修复后：已结束的完整自然日入档')
    store2, _ = build_store(days=3)
    today0 = day_start(time.time())
    n2 = store2.archive_daily(today0)      # 目标 = 今天 00:00
    rows2 = daily_count(store2)
    check('归档调用写入了行', n2 > 0, '返回 %d' % n2)
    check('daily_summary 有内容', rows2 > 0, '%d 行' % rows2)
    smap = summary_map(store2)
    days = sorted(smap.keys())
    check('归档的天数 = 已结束的完整日（不含今天）',
          all(d < time.strftime('%Y-%m-%d', time.localtime(today0)) for d in days),
          '归档了 %s' % days)

    # ---- C) 每天必须是**完整日**（24 个小时桶 + kwh 总量自洽）----
    print('\n[C] 归档的每天都是完整自然日')
    for d in days:
        row = smap[d]
        buckets = [k for k in row if k.startswith('kwh@')]
        total = row.get('kwh')
        bsum = sum(row[k] for k in buckets)
        check('%s 有小时桶' % d, len(buckets) > 0, '%d 个' % len(buckets))
        check('%s 小时桶之和 ≈ kwh 总量' % d,
              total is not None and abs(bsum - total) < 1e-6,
              'kwh=%s bucketsum=%s' % (total, bsum))
        check('%s 有 power_s（数据时长）' % d, row.get('power_s') is not None,
              str(row.get('power_s')))

    # ---- D) ★ 关键：归档值必须与「实时尾段算出的同一天」口径一致 ----
    print('\n[D] ★ 归档值 vs 实时尾段值（切换那天柱子高度不能突变）')
    # D1: 归档后，daily_rows 走「daily_summary + 尾段」
    rows_after = store2.daily_rows(31, default_dt=sc.HISTORY_INTERVAL)
    # D2: 不归档、纯实时尾段，算同一天的 kwh（对照）
    store3, _ = build_store(days=3)
    rows_live = store3.daily_rows(31, default_dt=sc.HISTORY_INTERVAL)
    for d in days:
        a = rows_after.get(d, {})
        b = rows_live.get(d, {})
        ka = a.get('kwh')
        kb = b.get('kwh')
        if ka is None or kb is None:
            check('%s 归档/实时都有 kwh' % d, False, '归档=%s 实时=%s' % (ka, kb))
            continue
        # 允许 1% 误差（dt 断档判定的边界效应）
        denom = max(abs(kb), 1e-9)
        diff = abs(ka - kb) / denom
        check('%s 归档 kwh ≈ 实时 kwh' % d, diff <= 0.01,
              '归档=%.6f 实时=%.6f 偏差=%.2f%%' % (ka, kb, diff * 100))

    # ---- E) 水位线必须停在「今天 00:00」，不能超前 ----
    print('\n[E] 水位线纪律')
    conn = store2._connect()
    try:
        wm, has = store2._daily_watermark(conn)
    finally:
        conn.close()
    check('水位线存在', has, str(wm))
    check('水位线 == 今天 00:00', abs(wm - today0) < 1, '%s vs %s' % (wm, today0))
    check('水位线不超前到未来', wm <= time.time() + 1, str(wm))

    # ---- F) 幂等：再归档一次不能翻倍 ----
    print('\n[F] 幂等性（重复归档不能把值翻倍）')
    smap_a = summary_map(store2)
    store2.archive_daily(today0)
    smap_b = summary_map(store2)
    same = True
    detail = ''
    for d in days:
        va = smap_a.get(d, {}).get('kwh')
        vb = smap_b.get(d, {}).get('kwh')
        if va is None or vb is None or abs(va - vb) > 1e-9:
            same = False
            detail = '%s: %s → %s' % (d, va, vb)
            break
    check('重复归档后 kwh 不变', same, detail)

    # ---- G) 老库水位线（漂到未来 / 落在一天中间）不能被修坏 ----
    print('\n[G] 老库水位线的兼容性')
    store4, _ = build_store(days=3, wm_override=day_start(time.time()) + 30 * 86400)
    store4.archive_daily(today0)
    conn = store4._connect()
    try:
        wm4, has4 = store4._daily_watermark(conn)
    finally:
        conn.close()
    check('未来水位线被拉回今天 00:00', has4 and abs(wm4 - today0) < 1,
          '%s vs %s' % (wm4, today0))

    store5, _ = build_store(days=3, wm_override=time.time() - 3 * 86400)  # 一天中间
    store5.archive_daily(today0)
    conn = store5._connect()
    try:
        wm5, has5 = store5._daily_watermark(conn)
    finally:
        conn.close()
    check('一天中间的水位线被归整到自然日边界',
          has5 and abs(wm5 - day_start(wm5)) < 1, str(wm5))

    print('\n===== 结果 =====')
    print('通过 %d / 失败 %d' % (PASS, FAIL))
    if FAIL:
        print('❌ 归档停摆问题未解决')
        return 1
    print('✅ 归档停摆问题已解决')
    return 0


if __name__ == '__main__':
    sys.exit(main())
