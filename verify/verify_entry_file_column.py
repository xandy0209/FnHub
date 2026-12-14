#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""entry.file 列类型回归探针（v1.2.7 新增）。

【背景 —— 这个 bug 为什么必须有专门的探针】

事故（2026-12-04，老板 NAS 实机，老板亲自定案）：
  FnHub 历史版本往 trim_sac.entry 的 `file` 列写了 **'{}'**（JSON 对象），
  而 fnOS 侧该列映射为 Go 的 **[]string**（前端 TXe() 里
  `fileTypes: e.fileTypes` + `fileOpener: !!e.fileTypes?.length`
  ⇒ 它就是「这个应用能打开哪些文件类型」的数组）。

  ⇒ json.Unmarshal("{}") 抛
      "json: cannot unmarshal object into Go value of type []string"
  ⇒ **getEntryList 接口 100% 失败**（errno 10000001）
  ⇒ 前端 Promise.all([getEntryList, getUserDesktop]) 整体 reject
  ⇒ catch 分支降级成硬编码的 `entry:fallback:*` 假图标
     （editable:false、没有真实 entryKey）
  ⇒ 点假图标查不到 entry ⇒ **整个 fnOS 桌面所有图标点击无响应**

为什么必须有探针守着：
  ① **视觉上完全正常** —— fallback 假图标照样能显示 ⇒ 只有点击才暴露
  ② 脏数据是**我们自己**写进去的 ⇒ 卸载 FnHub 也清不掉（官方只清 DB 一部分）
  ③ 一个字符的改动（'{}' → '[]'）就能让整台 NAS 的桌面全废
  ⇒ 必须在回归里锁死，任何人再写回 '{}' 立刻红。

【探针做什么】
  A. 静态：ENTRY_COLUMNS 里 `file` 的位置，以及所有 INSERT/UPDATE 给它写的值
  B. 动态：把 desktop_entry 的 psql 打桩，捕获真实执行的 SQL，
     断言 file 列位置上落的是 **JSON 数组**（'[]'）而不是对象
  C. 断言「feature 列是 '{}'」是**合法**的（它映射 map[string]interface{}）
     ⇒ 防「好心人把 feature 也改成 []」这种反向误伤
  D. 断言 repair_entry_file_column() 的 SQL 判据正确，且只动非数组行

跑法：python3 verify/verify_entry_file_column.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
DE = os.path.join(UI, "desktop_entry.py")
DD = os.path.join(UI, "docker_desktop.py")
IC = os.path.join(ROOT, "cmd", "install_callback")
PU = os.path.join(ROOT, "cmd", "post_upgrade.sh")

PASS = []
FAIL = []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("PASS" if cond else "FAIL", name,
                       ("  —— " + detail) if detail else ""))


def read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


# =========================================================================
# A. 静态：ENTRY_COLUMNS 的列序 + file 列的取值
# =========================================================================
src = read(DE)

m = re.search(r"ENTRY_COLUMNS\s*=\s*\[(.*?)\]", src, re.S)
if not m:
    ok("A0 ENTRY_COLUMNS 可解析", False)
else:
    cols = [c.strip().strip('"') for c in
            m.group(1).replace("\n", " ").split(",") if c.strip()]
    ok("A1 ENTRY_COLUMNS 含 file 列", "file" in cols)
    if "file" in cols:
        idx = cols.index("file")
        ok("A2 file 列位置 = 20（fnOS entity.Entry 的顺序）",
           idx == 19, "实际 index=%d（%s）" % (idx, cols[idx]))
        # 关键邻居：file 前后必须是 status / state
        ok("A3 file 前一列是 status", idx > 0 and cols[idx - 1] == "status",
           "实际=%s" % (cols[idx - 1] if idx > 0 else "N/A"))
        ok("A4 file 后一列是 state",
           idx + 1 < len(cols) and cols[idx + 1] == "state",
           "实际=%s" % (cols[idx + 1] if idx + 1 < len(cols) else "N/A"))

# 常量必须存在且是数组
ok("A5 ENTRY_FILE_EMPTY 常量存在", "ENTRY_FILE_EMPTY" in src)
m2 = re.search(r'ENTRY_FILE_EMPTY\s*=\s*"\'\[\]\'"', src)
ok("A6 ENTRY_FILE_EMPTY = '[]'（数组，不是对象）", bool(m2),
   (m2.group(0) if m2 else "未找到/值不对"))

# 全文件里 entry INSERT 的 file 位置不能再出现 '{}'
# 只在 desktop_entry.py 里找 vals 列表
bad_file = []
for mm in re.finditer(r"vals\s*=\s*\[(.*?)\n\s*\]", src, re.S):
    body = mm.group(1)
    # 找 "0", "NULL", "..." 这一组三连（file 列所在位置）
    for hit in re.finditer(r'"0",\s*"NULL",\s*(\'[^\']*\'|"[^"]*"|[A-Z_]+)',
                           body):
        val = hit.group(1)
        if val == "'{}'":
            bad_file.append("对象写法 " + hit.group(0))
        elif val in ("'[]'", "ENTRY_FILE_EMPTY"):
            continue                       # ✅ 正确：JSON 数组 / 常量
        else:
            bad_file.append("可疑取值 " + hit.group(0))
ok("A7 entry INSERT 的 file 位置不再写 '{}'",
   not bad_file, "; ".join(bad_file[:3]))

# feature 列仍然是 '{}'（合法，别误伤）
ok("A8 feature 列仍是 '{}'（映射 map[string]interface{}，合法）",
   "_json_q({})" in src or "'{}'" in src)

# ---- A9 反向验证（防假绿）：把 file 写回 '{}' 时，A7 判据必须报红 ----
#     模拟手法：把源码里所有 ENTRY_FILE_EMPTY 标识符替换成字面量 "'{}'"，
#     等价于「有人手滑把 file 又写成了对象」⇒ A7 的判据必须抓到。
_bad_probe = src.replace("ENTRY_FILE_EMPTY", "'{}'")
_bad_found = []
for mm in re.finditer(r"vals\s*=\s*\[(.*?)\n\s*\]", _bad_probe, re.S):
    for hit in re.finditer(r'"0",\s*"NULL",\s*(\'[^\']*\'|"[^"]*"|[A-Z_]+)',
                           mm.group(1)):
        if hit.group(1) == "'{}'":
            _bad_found.append(hit.group(0))
ok("A9 反向验证：把 file 写回 '{}' 时判据能抓到（防假绿）",
   len(_bad_found) > 0,
   "未抓到 ⇒ 判据失效" if not _bad_found else "抓到 %d 处" % len(_bad_found))

# ---- A10 反向验证：判据对「已经正确的 '[]'」必须放过（防误伤）----
_ok_probe = src
_ok_bad = []
for mm in re.finditer(r"vals\s*=\s*\[(.*?)\n\s*\]", _ok_probe, re.S):
    for hit in re.finditer(r'"0",\s*"NULL",\s*(\'[^\']*\'|"[^"]*"|[A-Z_]+)',
                           mm.group(1)):
        if hit.group(1) not in ("'[]'", "ENTRY_FILE_EMPTY"):
            _ok_bad.append(hit.group(0))
ok("A10 反向验证：正确的 '[]' 不会被判成可疑（防误伤）",
   not _ok_bad, "; ".join(_ok_bad[:3]))

# =========================================================================
# B. 动态：打桩 psql，捕获真实 SQL
# =========================================================================
sys.path.insert(0, UI)
CAPTURED = []


class _FakeRows(list):
    pass


def _fake_psql(db, sql, timeout=30):
    CAPTURED.append((db, sql))
    return 0, "", ""


def _fake_rows(db, sql, timeout=30):
    CAPTURED.append((db, sql))
    s = sql or ""
    # ⚠️ 顺序要紧："FROM app_service" 里也含子串 "FROM app" ⇒ app_service
    #    分支必须排在 app 分支前面，否则会返回单列导致 IndexError。
    # _get_service_info：id, app_id, url, default_url, socket, prefix
    if "FROM app_service" in s:
        return [[9, 12345, "://${host}/cgi/ThirdParty/x/index.cgi",
                 "", "", ""]], ""
    # get_app_id 查 appcenter.app.id（JOIN app a ON a.id = s.app_id）
    if "JOIN app a" in s:
        return [[12345]], ""
    # _next_id：COALESCE(MAX(id),0)+1
    if "MAX(id)" in s:
        return [[7]], ""
    # _next_sort
    if "MAX(sort)" in s:
        return [[200]], ""
    # _ude_exists / _entry_exists：命中则返回 id
    if "SELECT id FROM" in s:
        return [[None]], ""
    if "COUNT(*)" in s:
        return [[0]], ""
    return [[None]], ""


import desktop_entry as de  # noqa: E402

_orig_psql, _orig_rows = de._psql, de._rows
de._psql, de._rows = _fake_psql, _fake_rows
try:
    CAPTURED.clear()
    de.register_desktop_entry("fnhub-dk-testapp", title="测试",
                               mode="direct", port=5244)
    main_sql = "\n".join(s for _, s in CAPTURED)
    ok("B1 register_desktop_entry 执行了 INSERT INTO entry",
       "INSERT INTO entry" in main_sql)
    # 找出 INSERT 语句里 file 位置的值
    ins = re.search(r"INSERT INTO entry \((.*?)\) VALUES \((.*?)\);",
                    main_sql, re.S)
    if not ins:
        ok("B2 能解析出 entry 的 INSERT 语句", False)
    else:
        col_list = [c.strip().strip('"')
                    for c in ins.group(1).split(",")]
        val_list = [v.strip() for v in ins.group(2).split(",")]
        ok("B2 INSERT 列数 == 值数", len(col_list) == len(val_list),
           "列=%d 值=%d" % (len(col_list), len(val_list)))
        if "file" in col_list and len(col_list) == len(val_list):
            fv = val_list[col_list.index("file")]
            ok("B3 INSERT 的 file 列 = '[]'", fv == "'[]'", "实际=%s" % fv)
            sv = val_list[col_list.index("status")]
            ok("B4 INSERT 的 status 列 = NULL", sv == "NULL",
               "实际=%s" % sv)
            stv = val_list[col_list.index("state")]
            ok("B5 INSERT 的 state 列 = running", "running" in stv,
               "实际=%s" % stv)
            # feature 列
            if "feature" in col_list:
                fcv = val_list[col_list.index("feature")]
                ok("B6 INSERT 的 feature 列 = {}（合法 map）",
                   "{}" in fcv, "实际=%s" % fcv)

    # UPDATE 路径（幂等重发布）：让 entry / ude 都命中已存在
    CAPTURED.clear()

    def _fake_rows_exists(db, sql, timeout=30):
        CAPTURED.append((db, sql))
        s = sql or ""
        # ⚠️ 同上：app_service 分支必须在前（"FROM app_service" ⊃ "FROM app"）
        if "FROM app_service" in s:
            return [[9, 12345, "://${host}/cgi/ThirdParty/x/index.cgi",
                     "", "", ""]], ""
        if "JOIN app a" in s:
            return [[12345]], ""
        if "MAX(id)" in s:
            return [[7]], ""
        if "MAX(sort)" in s:
            return [[200]], ""
        if "COUNT(*)" in s:
            return [[0]], ""
        # 命中已存在的 entry / user_desktop_entry 行
        return [[7]], ""

    de._rows = _fake_rows_exists
    de.register_desktop_entry("fnhub-dk-testapp", title="测试",
                               mode="direct", port=5244)
    upd_sql = "\n".join(s for _, s in CAPTURED)
    ok("B7 UPDATE 路径也纠正 file 列",
       "file=" in upd_sql and "'[]'" in upd_sql,
       upd_sql[:200])
finally:
    de._psql, de._rows = _orig_psql, _orig_rows

# =========================================================================
# C. repair_entry_file_column 的判据
# =========================================================================
CAPTURED.clear()
de._psql, de._rows = _fake_psql, _fake_rows
try:
    res = de.repair_entry_file_column()
    rep_sql = "\n".join(s for _, s in CAPTURED)
    ok("C1 repair 返回 ok", bool(res.get("ok")), str(res))
    ok("C2 修复语句把 file 置为 '[]'",
       "SETfile='[]'" in rep_sql.replace(" ", ""),
       rep_sql[:200])
    ok("C3 判据排除已经是数组的行（NOT LIKE '[%'）",
       "NOT LIKE '[%'" in rep_sql, rep_sql[:250])
    ok("C4 判据排除空数组（file <> '[]'）",
       "<>'[]'" in rep_sql.replace(" ", ""), rep_sql[:250])
    ok("C5 判据排除 NULL（IS NOT NULL）",
       "IS NOT NULL" in rep_sql, rep_sql[:250])
    ok("C6 不误伤其它列（只 SET file / updated_at）",
       rep_sql.count("SET") == 1, rep_sql[:200])
finally:
    de._psql, de._rows = _orig_psql, _orig_rows

# =========================================================================
# D. 调用点覆盖：安装 / 升级 / 发布 / 刷新 四条路径都要自愈
# =========================================================================
ic = read(IC)
pu = read(PU)
dd = read(DD)

ok("D1 install_callback 调用自愈",
   "repair_entry_file_column" in ic,
   "首次安装路径必须覆盖")
ok("D2 post_upgrade.sh 调用自愈",
   "repair_entry_file_column" in pu,
   "升级路径必须覆盖")
ok("D3 publish 流程调用自愈",
   "repair_entry_file_column" in dd,
   "发布路径必须覆盖")
ok("D4 refresh 流程调用自愈",
   dd.count("repair_entry_file_column") >= 2,
   "刷新路径必须覆盖（且在闸门之前）")

# =========================================================================
# E. shell 语法（规则 84：bash -n 必须纳入回归）
# =========================================================================
import subprocess  # noqa: E402

for path in (IC, PU, os.path.join(ROOT, "cmd", "repair_shells.sh")):
    if not os.path.exists(path):
        continue
    r = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
    ok("E bash -n %s" % os.path.basename(path), r.returncode == 0,
       (r.stderr or "").strip()[:200])

# =========================================================================
# 汇总
# =========================================================================
print("\n" + "=" * 60)
print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：")
    for f in FAIL:
        print("  - %s" % f)
    sys.exit(1)
print("✅ entry.file 列类型回归全绿")
sys.exit(0)
