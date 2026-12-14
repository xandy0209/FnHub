#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fnOS 桌面图标注册 —— 写 trim_sac 库的两张表。

═══════════════════════════════════════════════════════════════════════
🔴🔴 血泪：装 fpk **不会**自动建桌面图标
═══════════════════════════════════════════════════════════════════════
2026-11-29 实测（NAS fnOS 1.2.1102）：

    appcenter-cli install-fpk <pkg>.fpk
      → appcenter.app / app_service / app_shortcut 三张表**都写对了**
        （app_shortcut 里有 desktop 行 → 应用中心显示「桌面快捷方式」）
      → 但 trim_sac.entry（图标注册表）与
        trim_sac.user_desktop_entry（用户桌面摆放）**一行都没有**
      → 结果：应用能装、能跑、能在应用中心看到，
             但 fnOS 桌面上**没有图标**，getEntryList 也过滤掉它。

铁律 20（2026-11-28 记）：`entry.state` 必须 = `running`，
否则 getEntryList 直接过滤 → 桌面看不到。

⇒ **必须显式 INSERT 这两张表**（fnOS 不会自动重建它们）。

═══════════════════════════════════════════════════════════════════════
两张表的列结构（2026-11-29 实测，29 列 / 13 列）
═══════════════════════════════════════════════════════════════════════
`trim_sac.entry`（列序即 INSERT 顺序）：
    id | source | app_name | service_name | app_id | app_type | title
    | desc | icon | open_type | gateway_socket | gateway_prefix | url
    | full_url | fn_connect_allow_proxy | is_admin | is_display
    | display_order | status | file | state | micro_app | native_app
    | install_time | update_time | created_at | updated_at | feature
    | app_source

    🔴 title / desc / url / feature 是 **json 多语言**字段，要带双引号：
       title='"OpenList"'、url='{"path":"/cgi/ThirdParty/openlist/index.cgi"}'
    🔴 app_id 是**数字** → appcenter.app.id（不是 app_name！）

`trim_sac.user_desktop_entry`：
    id | uid | parent_id | item_type | app_name | service_name | entry_id
    | name | folder_path | sort | is_deleted | created_at | updated_at

    🔴 entry_id 留空是正常态（11-25 铁律）
    🔴 sort 从 100 起递增（避免与内置 0~8 / 官方 10~70 撞车）
"""

import json
import os
import subprocess
import time

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

TRIM_SAC_DB = "trim_sac"
APPCENTER_DB = "appcenter"

ENTRY_COLUMNS = [
    "id", "source", "app_name", "service_name", "app_id", "app_type",
    "title", '"desc"', "icon", "open_type", "gateway_socket", "gateway_prefix",
    "url", "full_url", "fn_connect_allow_proxy", "is_admin", "is_display",
    "display_order", "status", "file", "state", "micro_app", "native_app",
    "install_time", "update_time", "created_at", "updated_at", "feature",
    "app_source",
]

UDE_COLUMNS = [
    "id", "uid", "parent_id", "item_type", "app_name", "service_name",
    "entry_id", "name", "folder_path", "sort", "is_deleted",
    "created_at", "updated_at",
]

SOURCE_APP_CENTER = "trim.app-center"
ENTRY_TYPE_IFRAME = "iframe"

# 🔴🔴🔴🔴🔴 v1.2.7 关键修复：entry.file 必须是 **JSON 数组**，不能是对象。
#
# 【事故经过（2026-12-04 老板 NAS 实机，老板亲自定案）】
#   老板反馈：「我发布到桌面后，系统桌面就无法点击了」
#   ⇒ **整个 fnOS 桌面所有图标点击全部无响应**（不只是新发布的那个）。
#
# 【根因（铁证链 100% 闭合）】
#   fnOS 的 trim_sac 二进制里，entry 表的 `file` 列映射为 Go 的 `[]string`
#   （前端 TXe() 里 `fileTypes: e.fileTypes` + `fileOpener: !!e.fileTypes?.length`
#     ⇒ 它就是「这个应用能打开哪些文件类型」的**数组**）。
#   而我们 INSERT 时往这一列写的是 **'{}'**（对象）⇒
#       json.Unmarshal("{}") → "json: cannot unmarshal object into Go value of type []string"
#   ⇒ **getEntryList 接口 100% 失败**（errno 10000001）
#
#   为什么一个坏行会毁掉整个桌面（决定性对照）：
#     · getEntryList   —— 读 file 列 ⇒ 必 fail
#     · getUserDesktop —— 不读 file 列 ⇒ 必 succ（同一个请求体，一个 fail 一个 succ）
#   前端是 Promise.all([getEntryList, getUserDesktop])
#   ⇒ 任一失败即整体 reject ⇒ catch 分支降级成硬编码的
#     `entry:fallback:*` 假图标（editable:false、没有真实 entryKey）
#   ⇒ 点假图标查不到 entry ⇒ **所有图标无响应**
#   （浏览器控制台会报：Draggable item entry:fallback:trim.file-manager was dropped.）
#
# 【为什么之前没人发现】
#   · 老板的桌面一直有图标（fallback 假图标也能显示）⇒ 视觉上完全正常
#   · 只有**点击**才暴露 ⇒ 极易误判成「图标坏了」而查不到根因
#   · 更阴的是：这行脏数据是**我们自己**写进去的
#     （12-04 15:39 构建 fnhub 壳应用时创建的 .web 服务行），
#     卸载应用时官方只清 DB 的一部分，这行留在 trim_sac.entry 里 ⇒
#     **卸载 FnHub 也救不回来** ⇒ 老板重装系统级应用都解决不了。
#
# 【正确值】
#   file 列 = 文件类型数组，无文件关联能力时应为空数组 '[]'
#   ⚠️ feature 列也是 '{}'，但它映射的是 map[string]interface{} ⇒ 合法，别动。
ENTRY_FILE_EMPTY = "'[]'"

# 🔴🔴🔴 v1.2.1：direct 形态用 url 入口（新标签页直连容器端口）。
#    不用 iframe 的原因：直连目标**没有**剥前缀的适配层
#    ⇒ iframe 里的相对路径请求会 404；
#    且 fnOS 的 `${host}` 替换与 type 强相关（url 形态才拼 protocol://host:port）。
ENTRY_TYPE_URL = "url"
APP_TYPE_INSTALLED = "installed"
STATE_RUNNING = "running"

# 🔴🔴🔴🔴🔴 v1.2.15：直连型壳应用的包名前缀（与 docker_desktop.PKG_PREFIX 一致）。
#
# 【为什么必须有这个前缀】
#   entry 表里同时住着三类应用，**只有第一类**允许被自愈改 open_type：
#     ① 本类 `fnhub-dk-<容器名>` —— 直连型壳（trackferry/openlist/...）
#        ⇒ 必须 open_type=url（否则桌面点图标会建 iframe 应用窗口，
#          承载页在 iframe 内打开 XFO DENY 页面 ⇒ 跳出 iframe ⇒ 桌面被顶掉）
#     ② fnOS 官方应用 `trim.*` / `privatebook` / `fnmedia-ext`
#        ⇒ open_type 是官方定的（open / url / iframe 各有语义）
#        ⇒ **绝不能动**，动了会破坏官方应用的打开方式
#     ③ FnHub 主应用 `fnhub`
#        ⇒ 本来就该是 iframe（主应用是 fnOS 应用窗口，不是桌面快捷方式）
#        ⇒ **绝不能动**
#
# 【实机证据（老板 NAS，2026-12-07，21 个 entry 全表）】
#     source=built-in        9 个  type=open   ← 官方内置，不能动
#     source=trim.app-center 12 个 type=url×4 / iframe×8
#        其中 iframe×8 = 官方第三方 3 个（trim.text-editor / privatebook /
#        fnmedia-ext）+ FnHub 主应用 1 个 + **直连壳 4 个**（这 4 个才是要改的）
#
# ⚠️ **绝不能写成全表刷**（v1.2.15 初版就是这么写的 ⇒ 必须修）：
#    全表刷会把官方 9 个 open + 3 个 iframe 全刷成 url ⇒ 破坏 fnOS 桌面。
DIRECT_SHELL_PREFIX = "fnhub-dk-"

# 桌面 sort 起点 —— 内置 0~8、官方 10~70、老板自己的壳应用 90~120
#   → 我们从 200 起，避免与既有条目撞车
DESKTOP_SORT_BASE = 200


def _psql(db, sql, timeout=30):
    """以 postgres 身份执行 SQL，返回 (rc, stdout, stderr)。"""
    cmd = ["sudo", "-u", "postgres", "psql", "-d", db, "-t", "-A", "-F", "\x1f",
           "-c", sql]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except Exception as e:  # pragma: no cover - 环境异常
        return -1, "", str(e)


# ---------------------------------------------------------------------------
# 🔴🔴🔴🔴🔴 v1.2.7：entry.file 脏数据自愈（详见 ENTRY_FILE_EMPTY 处的说明）
#
# 【为什么必须做自愈，而不是只改 INSERT】
#   脏行是**已经落库**的历史数据。只改代码只保证「以后新写的行是对的」，
#   而老板机器上那行 id=7259 还在 ⇒ getEntryList 继续 100% 失败
#   ⇒ 桌面继续全部点不动。
#   ⇒ 必须在「注册桌面入口」时顺手把**同一 app_name** 的历史脏行纠正掉。
#
# 【修的范围：只碰 file 列存的不是合法 JSON 数组的行】
#   判定：file IS NOT NULL AND file <> '[]' AND file NOT LIKE '[%'
#   ⇒ 只修「是对象/脏值」的行；已经是数组的一律不动（避免误伤原生应用）。
#   ⚠️ 这是**全表**扫描（不限 app_name）——
#      因为历史脏行可能属于任何一次发布留下的壳，
#      而任意一行脏数据都会毒化整个桌面的 getEntryList。
#      只修「不是数组的行」⇒ 对官方应用零影响。
# ---------------------------------------------------------------------------
def repair_entry_file_column():
    """把 trim_sac.entry 里 file 列不是 JSON 数组的行纠正为 '[]'。

    返回 dict：{ok, repaired, error}
    """
    sql = ("UPDATE entry SET file='[]', updated_at=NOW() "
           "WHERE file IS NOT NULL AND file <> '[]' AND file NOT LIKE '[%';")
    rc, out, err = _psql(TRIM_SAC_DB, sql)
    if rc != 0:
        return {"ok": False, "repaired": 0,
                "error": (err or out or "psql 失败").strip()[:300]}
    # psql 的 UPDATE 不返回受影响行数 ⇒ 补查一次确认
    cnt_sql = ("SELECT COUNT(*) FROM entry "
               "WHERE file IS NOT NULL AND file <> '[]' AND file NOT LIKE '[%';")
    rows, e2 = _rows(TRIM_SAC_DB, cnt_sql)
    if e2:
        return {"ok": True, "repaired": -1, "error": ""}
    try:
        left = int(rows[0][0]) if rows else 0
    except Exception:
        left = -1
    return {"ok": True, "repaired": left, "error": ""}


def _q(value):
    """把值转成可直接嵌进 SQL 的字面量。"""
    if value is None:
        return "NULL"
    s = str(value)
    return "'" + s.replace("'", "''") + "'"


def _json_q(obj):
    """JSON 字段的字面量（保留双引号，Postgres 里是 text 列）。"""
    return _q(json.dumps(obj, ensure_ascii=False))


def _rows(db, sql, timeout=30):
    rc, out, err = _psql(db, sql, timeout=timeout)
    if rc != 0:
        return None, (err or out).strip()
    rows = []
    for line in out.splitlines():
        if line.strip():
            rows.append(line.split("\x1f"))
    return rows, ""


def get_app_id(appname):
    """取 appcenter.app.id（数字）—— entry.app_id 必须用这个。

    🔴 `appcenter.app` 表**没有英文内部名列**（只有 id / name / i18n_matadata，
    其中 name 是**中文显示名**）→ 不能用 appname 直接查 app 表。
    正确路径：`app_service.app_id`（数字）→ `app.id`。
    """
    sql = ("SELECT a.id FROM app_service s JOIN app a ON a.id = s.app_id "
           "WHERE s.service_name = %s LIMIT 1;" % _q(appname + ".main"))
    rows, err = _rows(APPCENTER_DB, sql)
    if err:
        return None, err
    if not rows:
        return None, "appcenter.app_service 里找不到 %s.main" % appname
    try:
        return int(rows[0][0]), ""
    except Exception:
        return None, "app.id 解析失败：%r" % rows[0][0]


def _get_service_info(appname):
    """取 appcenter.app_service 的关键字段（url / gateway_socket / gateway_prefix）。"""
    sql = ("SELECT id, app_id, url, default_url, gateway_socket, gateway_prefix "
           "FROM app_service WHERE service_name = %s LIMIT 1;"
           % _q(appname + ".main"))
    rows, err = _rows(APPCENTER_DB, sql)
    if err:
        return None, err
    if not rows:
        return None, "appcenter.app_service 里找不到 %s.main" % appname
    r = rows[0]
    return {
        "service_id": r[0],
        "app_id": r[1],
        "url": r[2] or "",
        "default_url": r[3] or "",
        "gateway_socket": r[4] or "",
        "gateway_prefix": r[5] or "",
        "open_type": ENTRY_TYPE_IFRAME,
    }, ""


def _entry_exists(appname, service_name=None):
    """查 entry 表里是否已有该应用的登记行。

    🔴🔴🔴 v1.2.6 修正（2026-12-04 实机复验）：
       老实现只按 `app_name` 查（`LIMIT 1`）：
           SELECT id FROM entry WHERE app_name = 'fnhub-dk-openlist'
       ⚠️ 但**同一个应用会有两行 entry**：
           · <app>.main —— 主入口（type=url 直连端口）
           · <app>.web  —— 外网 URL 承载页入口（type=iframe）
       两行的 app_name **完全相同** ⇒ `LIMIT 1` 命中哪一行**不确定**
       ⇒ 可能命中 `.web` 那行 ⇒ 对它做 UPDATE 把 service_name 改成
          `.main` ⇒ 撞唯一索引 uk_entry_identity(source, app_name, service_name)
       ⇒ 实机报错：「更新 entry 失败：duplicate key value violates unique
          constraint "uk_entry_identity"」⇒ **桌面主入口注册失败**。

       正解：**按唯一索引的三元组查**（source + app_name + service_name）
          ⇒ 与唯一索引完全对齐 ⇒ 命中的一定是「自己那一行」。
       ⚠️ 传 service_name 时必须用**完整**的 entryName（`<app>.main`），
          不是裸 appname。
    """
    if service_name:
        sql = ("SELECT id FROM entry WHERE source = %s AND app_name = %s "
               "AND service_name = %s LIMIT 1;"
               % (_q(SOURCE_APP_CENTER), _q(appname), _q(service_name)))
    else:
        sql = ("SELECT id FROM entry WHERE source = %s AND app_name = %s "
               "ORDER BY id LIMIT 1;" % (_q(SOURCE_APP_CENTER), _q(appname)))
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    return (rows[0][0] if rows else None), ""


def repair_entry_open_type(appname=None, service_name=None, want=None,
                           scope=None):
    """把 trim_sac.entry 里 **open_type 不是 url** 的行刷成 url。

    🔴🔴🔴 v1.2.15 新增（配套规则 92.12）—— 这是 v1.2.14 的**第三个致命缺口**的补丁。

    【事故（老板 NAS 实机，2026-12-07）】
      v1.2.14 把 entry.open_type 从 `iframe` 改成 `url`（正解方向没错），
      但升级自动闭环 `refresh_published_shells()` 的闸门**只比壳版本标记**
      ⇒ 老板自己重发过壳（壳 ui/shell_version 已是 1.2.14）时闸门判「已是最新」
      ⇒ **skipped，不重发** ⇒ entry 的 open_type **永远刷不成 url**
      ⇒ 桌面点图标仍旧建 iframe 应用窗口 ⇒ 承载页在 iframe 内打开
         XFO DENY 的 TrackFerry ⇒ 只能跳出 iframe ⇒ **整个桌面被顶掉**
      ⇒ **v1.2.13 的老症状一点没改善**。

    ⇒ 正解（本函数）：**直接 UPDATE entry 的 open_type**，
       **不卸载重装壳**（重装会经 appcenter-cli uninstall 重置桌面布局
       ⇒ 老板的图标全没了 —— 这是 v1.2.4 踩过的坑，绝不能重演）。

    ⚠️⚠️⚠️ **默认只作用于直连型壳（app_name LIKE 'fnhub-dk-%'）**。
       **绝不整表刷** —— entry 表里还有 fnOS 官方应用（trim.* / privatebook /
       fnmedia-ext，open_type 是官方定的）和 FnHub 主应用（本来就该是 iframe）
       ⇒ 整表刷会把它们全刷成 url ⇒ **破坏 fnOS 桌面**。
       （v1.2.15 初版就是整表刷 ⇒ 靠本函数的 scope 收窄修正。）

    参数：
      appname      —— 指定应用名；None ⇒ 走 scope 规则
      service_name —— 指定 entryName；None ⇒ 只按 app_name 匹配
      want         —— 目标 open_type（默认 "url"）
      scope        —— 范围控制：
                     "direct"（默认）⇒ 只刷 app_name LIKE 'fnhub-dk-%'
                     "all"            ⇒ 整表刷（**危险**，仅显式调用时用）

    返回 dict：{ok, repaired, error}
    """
    target = want or ENTRY_TYPE_URL
    where = ["open_type IS DISTINCT FROM %s" % _q(target)]
    if appname:
        where.append("app_name = %s" % _q(appname))
        if service_name:
            where.append("service_name = %s" % _q(service_name))
    elif (scope or "direct") != "all":
        # ⚠️ 默认路径：只动直连型壳，官方应用与主应用一律不碰
        where.append("app_name LIKE %s" % _q(DIRECT_SHELL_PREFIX + "%"))
    sql = ("UPDATE entry SET open_type=%s, updated_at=NOW() WHERE %s;"
           % (_q(target), " AND ".join(where)))
    rc, out, err = _psql(TRIM_SAC_DB, sql)
    if rc != 0:
        return {"ok": False, "repaired": 0,
                "error": (err or out or "psql 失败").strip()[:300]}
    # psql 的 UPDATE 不返回受影响行数 ⇒ 补查一次确认
    cnt_sql = "SELECT COUNT(*) FROM entry WHERE %s;" % " AND ".join(where)
    rows, e2 = _rows(TRIM_SAC_DB, cnt_sql)
    if e2:
        return {"ok": True, "repaired": -1, "error": ""}
    try:
        left = int(rows[0][0]) if rows else 0
    except Exception:
        left = -1
    return {"ok": True, "repaired": left, "error": ""}


def repair_app_service_type(appname=None, service_name=None, want=None,
                            scope=None):
    """把 appcenter.app_service 里 **type 不是 url** 的行刷成 url。

    🔴🔴🔴🔴🔴 v1.2.18 新增（配套规则 92.14）—— **app_service.type 才是权威源**。

    【v1.2.17 的致命缺口（老板 NAS 实机 2026-12-07 17:46 铁证）】
      v1.2.17 只刷了 `trim_sac.entry.open_type`，**没刷 appcenter.app_service.type**
      ⇒ 两侧不一致：
          appcenter.app_service.type = 'iframe'   ← 权威源（appcenter 自己写的）
          trim_sac.entry.open_type  = 'url'       ← 我们写的
      ⇒ 只要 appcenter 因任何动作**再同步一次**（它会把 app_service 的字段
        同步到 entry 行）⇒ entry.open_type **被覆盖回 iframe**
      ⇒ 实机 17:46:03 一次性把 5 行（含主应用）全刷成 iframe
        （updated_at 完全同时 ⇒ 一次整表同步，不是逐行 UPDATE）
      ⇒ 桌面点图标重新走 iframe 内嵌 ⇒ **老症状复发**。

    【为什么必须同时刷两侧（因果链）】
      appcenter.app_service.type
            │（appcenter 同步/回写）
            ▼
      trim_sac.entry.open_type
            │
            ▼
      fnOS 桌面判定链 TXe(): iframe = (type === 'iframe')
            │
            ▼
      open_type=iframe ⇒ 建 fnOS 应用窗口（本身就是 iframe）
            ⇒ 承载页在 iframe 内 ⇒ XFO DENY 的应用必须跳出 ⇒ 桌面被顶掉

    ⇒ **只刷 entry 是治标（会被回写），必须同时刷 app_service.type 才治本。**

    ⚠️⚠️ **默认只作用于直连型壳（service_name LIKE 'fnhub-dk-%'）**。
       绝不整表刷 —— app_service 里还有 fnOS 官方应用（trim.* / privatebook /
       fnmedia-ext，type 是官方定的）和 FnHub 主应用（本来就该是 iframe）。

    参数：
      appname      —— 指定应用名；None ⇒ 走 scope 规则
      service_name —— 指定 service_name；None ⇒ 只按 app_name 匹配
      want         —— 目标 type（默认 "url"）
      scope        —— "direct"（默认）| "all"（整表，**危险**，人工兜底）

    返回 dict：{ok, repaired, error}
    """
    target = want or ENTRY_TYPE_URL
    where = ["type IS DISTINCT FROM %s" % _q(target)]
    if appname:
        where.append("service_name = %s" % _q(service_name or (appname + ".main")))
    elif (scope or "direct") != "all":
        where.append("service_name LIKE %s" % _q(DIRECT_SHELL_PREFIX + "%"))
    sql = ("UPDATE app_service SET type=%s, updated_at=NOW() WHERE %s;"
           % (_q(target), " AND ".join(where)))
    rc, out, err = _psql(APPCENTER_DB, sql)
    if rc != 0:
        return {"ok": False, "repaired": 0,
                "error": (err or out or "psql 失败").strip()[:300]}
    cnt_sql = "SELECT COUNT(*) FROM app_service WHERE %s;" % " AND ".join(where)
    rows, e2 = _rows(APPCENTER_DB, cnt_sql)
    if e2:
        return {"ok": True, "repaired": -1, "error": ""}
    try:
        left = int(rows[0][0]) if rows else 0
    except Exception:
        left = -1
    return {"ok": True, "repaired": left, "error": ""}


def get_app_service_type(appname, service_name=None):
    """读 appcenter.app_service 里该服务行的 type。

    返回 (type: str, err: str)
      · type 非空 ⇒ 读到了
      · type == "" 且 err == "" ⇒ 查不到该行
    """
    if not appname:
        return "", "appname 为空"
    sn = service_name or (appname + ".main")
    sql = ("SELECT type FROM app_service WHERE service_name = %s LIMIT 1;" % _q(sn))
    rows, err = _rows(APPCENTER_DB, sql)
    if err:
        return "", err
    if not rows:
        return "", ""
    return (rows[0][0] or ""), ""


def get_entry_open_type(appname, service_name=None):
    """读 entry 表里该应用登记行的 **open_type**。

    🔴🔴🔴 v1.2.15 新增（配套规则 92.12）：
       v1.2.14 把 entry 的 open_type 从 `iframe` 改成 `url`，
       但**升级自动闭环只比「壳版本标记」**（ui/shell_version）
       ⇒ 老板自己重发过壳（壳版本已是 1.2.14）时闸门判「已是最新」
       ⇒ **不重发 ⇒ entry 的 open_type 永远刷不成 url**
       ⇒ 桌面点图标仍旧会把整个桌面顶掉（v1.2.13 的老症状）。

       ⇒ 必须多一道校验：**壳版本对，但 entry 的 open_type 不对 ⇒ 仍需刷新**。

    返回 (open_type: str, err: str)
      · open_type 非空 ⇒ 读到了
      · open_type == "" 且 err == "" ⇒ **查不到该行**（首次发布 / 权限不足）
      · err 非空 ⇒ 查询出错
    """
    if not appname:
        return "", "appname 为空"
    if service_name:
        sql = ("SELECT open_type FROM entry WHERE source = %s AND app_name = %s "
               "AND service_name = %s LIMIT 1;"
               % (_q(SOURCE_APP_CENTER), _q(appname), _q(service_name)))
    else:
        sql = ("SELECT open_type FROM entry WHERE source = %s AND app_name = %s "
               "ORDER BY id LIMIT 1;" % (_q(SOURCE_APP_CENTER), _q(appname)))
    try:
        rows, err = _rows(TRIM_SAC_DB, sql)
    except Exception as e:
        return "", "查询 open_type 异常：%r" % (e,)
    if err:
        return "", err
    if not rows:
        return "", ""
    return (rows[0][0] or ""), ""


# ---------------------------------------------------------------------------
# 🔴🔴🔴 v1.2.3：承载页入口（外网 URL 专用）
# ---------------------------------------------------------------------------
#
# 为什么需要「第二个入口」：
#   v1.2.3 起桌面入口是**直连**形态（type=url + protocol/port + fnDomain）
#   ⇒ 内网直连本机容器端口、外网经 FN Connect 中继到同一端口（fnOS 自动分流）。
#   而老板录入的「外网 URL」是**另一条完全不同的地址**（自己的域名/公网入口）
#   ⇒ 一个 entry 的 url 字段只能表达一个地址 ⇒ 必须**另挂一个 entry**。
#
# 为什么不用「新增 app_service 行」的路子：
#   appcenter.app_service 由 fnOS 安装 fpk 时自动创建，我们**不写**它
#   ⇒ 手工 INSERT 会与 fnOS 的安装/卸载流程打架（卸载残留、升级错乱）。
#   ⇒ 改为**只写 trim_sac.entry**：entry 是「桌面图标登记表」，
#      多插一行不影响 appcenter 生命周期；trim.docs 实测就是同应用多 entry
#      （entryName=trim.docs.preview，fnDomain=trim-docs-preview）。
#
# 🔴 entryName / fnDomain 的取值（实机取证 2026-12-04）：
#   entryName = "<appname>.web"       ← 与 .main 区分 ⇒ 两者共存
#   fnDomain = "<appname 去下划线>-web" ← fnOS 用它拼 FN Connect 三级子域名
#   ⚠️ fnDomain 必须全局唯一 ⇒ 同前缀撞车时追加短哈希
#
# 承载页跑在 fnOS 的 CGI 路径下（与桌面同源）
#   ⇒ 才能注入 fnOS 原生标题栏按钮（跨源 iframe 做不到）


def _entry_exists_by_name(entry_name, appname=None):
    """按 entry.service_name（= entryName）查已存在的 entry 行。

    🔴 v1.2.6：传入 appname 时**同时**按 app_name 过滤
       ⇒ 避免不同应用恰好用同一个 entryName 时误命中别人的行
       （service_name 单独不唯一，只有三元组才唯一）。
    """
    if appname:
        sql = ("SELECT id FROM entry WHERE source = %s AND app_name = %s "
               "AND service_name = %s LIMIT 1;"
               % (_q(SOURCE_APP_CENTER), _q(appname), _q(entry_name)))
    else:
        sql = ("SELECT id FROM entry WHERE service_name = %s LIMIT 1;"
               % _q(entry_name))
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    return (rows[0][0] if rows else None), ""


def _ude_exists_by_name(entry_name):
    """按 user_desktop_entry.service_name 查已存在的摆放行。"""
    sql = ("SELECT id FROM user_desktop_entry "
           "WHERE service_name = %s AND item_type = 'entry' LIMIT 1;"
           % _q(entry_name))
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    return (rows[0][0] if rows else None), ""


def unregister_web_entry(appname):
    """🔴🔴🔴 v1.2.8：撤下旧的「外网 URL」第二个入口（.web）。

    背景（2026-12-05 老板要求）：
      「发布到桌面就一个图标，打开后自行判断使用内网还是外网」
      ⇒ v1.2.3~1.2.7 的 .web 入口（第二个图标）必须撤掉。

    ⚠️ 必须**两张表都清**：
       entry               —— 入口登记表（不删 ⇒ getEntryList 仍会返回它 ⇒ 桌面仍出现）
       user_desktop_entry  —— 用户桌面摆放（不删 ⇒ 桌面摆放记录残留）

    ⚠️ 必须按 **(source, app_name, service_name)** 三元组定位，
       不能只按 service_name（不同应用可能撞名；且 service_name 单独不唯一）。

    返回 dict：{removed: bool, steps: [...], error: str}
    """
    steps = []
    entry_name = "%s.web" % appname
    removed = False

    # ---- ① 先删桌面摆放（user_desktop_entry）----
    sql = ("DELETE FROM user_desktop_entry "
           "WHERE app_name = %s AND service_name = %s AND item_type = 'entry';"
           % (_q(appname), _q(entry_name)))
    rc, out, err = _psql(TRIM_SAC_DB, sql)
    if rc != 0:
        steps.append("外网入口桌面摆放删除失败：%s" % (err or "").strip()[:200])
    else:
        steps.append("外网入口桌面摆放已清理")

    # ---- ② 再删入口登记（entry）----
    sql = ("DELETE FROM entry "
           "WHERE source = %s AND app_name = %s AND service_name = %s;"
           % (_q(SOURCE_APP_CENTER), _q(appname), _q(entry_name)))
    rc, out, err = _psql(TRIM_SAC_DB, sql)
    if rc != 0:
        return {"removed": removed, "steps": steps,
                "error": (err or out or "psql 失败").strip()[:300]}
    steps.append("外网入口（%s）已撤下" % entry_name)
    removed = True
    return {"removed": removed, "steps": steps, "error": ""}


def _ude_exists(appname, service_name=None):
    """查 user_desktop_entry 里该应用的摆放行。

    🔴 v1.2.6：同 entry —— 同一应用有 .main / .web 两行摆放，
       只按 app_name 查会命中不确定 ⇒ 传 service_name 时按三元组查。
    """
    if service_name:
        sql = ("SELECT id FROM user_desktop_entry "
               "WHERE app_name = %s AND service_name = %s "
               "AND item_type = 'entry' LIMIT 1;"
               % (_q(appname), _q(service_name)))
    else:
        sql = ("SELECT id FROM user_desktop_entry "
               "WHERE app_name = %s AND item_type = 'entry' LIMIT 1;"
               % _q(appname))
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    return (rows[0][0] if rows else None), ""


def _next_id(table):
    sql = "SELECT COALESCE(MAX(id), 0) + 1 FROM %s;" % table
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    try:
        return int(rows[0][0]), ""
    except Exception:
        return None, "id 计算失败"


def _next_sort():
    """取桌面 sort：取现有关键词最大 sort + 10（下限 DESKTOP_SORT_BASE）。"""
    sql = ("SELECT COALESCE(MAX(sort), 0) FROM user_desktop_entry "
           "WHERE item_type = 'entry';")
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return None, err
    try:
        cur = int(rows[0][0])
    except Exception:
        cur = 0
    return max(cur + 10, DESKTOP_SORT_BASE), ""


def register_desktop_entry(appname, title=None, uid=1000, is_admin="f",
                           mode=None, port=None):
    """把一个已安装的第三方应用注册成桌面图标。

    返回 dict：{success, entry_id, sort, steps, error}

    🔴🔴🔴 v1.2.1 新增 mode / port 参数 —— 发布形态：

    · mode=None 或 "gateway"（默认，现状不变）：
        入口走 appcenter 的 app_service.url（即 CGI 承载页）
        ⇒ 桌面图标点开是 fnOS 窗口内嵌的 iframe + 原生标题栏。

    · mode="direct"（v1.2.8 起唯一形态）：
        入口**指向同源承载页** `/cgi/ThirdParty/<app>/index.cgi`，
        open_type = "iframe"
        ⇒ 承载页按**浏览器地址**自行判断：
            内网 → 顶层跳转 http://<host>:<port>/（直连容器端口）
            外网 → iframe 内嵌老板录入的外网 URL
        ⇒ 桌面**只留一个图标**（不再另挂 .web 入口）

        ⚠️ v1.2.3~1.2.7 曾用 `open_type=url` + `://${host}:<port>/`：
            那种形态靠 fnOS 的 fnDomain 做内外网分流，
            但**装不下老板录入的外网 URL**（一个 uri 只能表达一个地址）
            ⇒ 只能另挂 .web 入口 ⇒ 桌面上出现两个图标。
            v1.2.8 改为承载页自行判断 ⇒ 单图标。

    ⚠️ gateway_socket / gateway_prefix：
        **必须清空**！否则 fnOS 会把请求转给 unix socket ⇒ 全部 502。
    """
    steps = []

    app_id, err = get_app_id(appname)
    if app_id is None:
        return {"success": False, "error": err, "steps": steps}
    steps.append("取得 app.id=%s" % app_id)

    svc, err = _get_service_info(appname)
    if svc is None:
        return {"success": False, "error": err, "steps": steps}
    steps.append("取得 service：url=%s" % (svc["url"] or "(空)")[:80])

    # 入口 URL：app_service.url 形如 ://${host}/cgi/ThirdParty/<app>/index.cgi
    #            → 取其 path 部分作为 trim_sac.entry.url
    url_path = svc["url"] or svc["default_url"] or ""
    if "://${host}" in url_path:
        url_path = url_path.split("://${host}", 1)[1]
    elif "://" in url_path:
        url_path = "/" + url_path.split("://", 1)[1].split("/", 1)[-1]
    if not url_path.startswith("/"):
        url_path = "/cgi/ThirdParty/%s/index.cgi" % appname

    # 🔴🔴🔴 v1.2.8：**单图标形态** —— 入口指向同源承载页。
    #
    # ⚠️ v1.2.3~1.2.7：direct 形态写 `://${host}:<port>/` + open_type=url
    #    ⇒ 靠 fnOS 的 fnDomain 自动分流（内网直连 / 外网 FN Connect 中继），
    #    但**装不下老板录入的外网 URL** ⇒ 只能另挂 .web 入口 ⇒ 桌面上两个图标。
    # ⇒ v1.2.8 统一走承载页，由承载页按浏览器地址自行判断。
    #
    # 🔴🔴🔴 v1.2.14：**open_type 由 iframe 改回 url**（老板 2026-12-07 实测逼出来的）。
    #
    # 【事故原理（v1.2.13 失败真因）】
    #   老板反馈：「点开后直接在本浏览器打开外网url了」⇒ 整个 fnOS 桌面被替换。
    #   从 fnOS 前端 bundle 实测到的完整判定链：
    #     TXe():  iframe: e.type === E1.Iframe          ← open_type 决定 iframe 标志
    #     H1():   if (e.url && (!e.iframe || i)) → openApp / window.open   ← 顶层加载
    #             否则                          → 建 fnOS 应用窗口（= iframe 内嵌）
    #     关键：fnOS 桌面的「应用窗口」**本身就是 iframe**（jsx('iframe',{src:l})）
    #   ⇒ open_type=iframe 时承载页**必然在 iframe 内**
    #   ⇒ 承载页要打开「X-Frame-Options: DENY 禁止内嵌」的 TrackFerry
    #      就只能跳出 iframe ⇒ 只能 `window.top.location.replace`
    #      ⇒ **整个 fnOS 桌面被替换**（老板看到的现象）
    #   ⇒ **在 open_type=iframe 形态下，「不替换桌面」与「打开禁止内嵌的页面」不可兼得。**
    #
    # 【v1.2.14 正解】
    #   open_type=url ⇒ 桌面走 `window.open(url,'_blank','noopener')`（浏览器模式）
    #                   或 `trimDesktop.openApp({url})`（fnOS 客户端模式）
    #   ⇒ 承载页成为**顶层文档**（浏览器新标签页）⇒ 承载页里的 location.replace
    #      就是**真正的顶层跳转** ⇒ 桌面不受影响 ✅ 且 TrackFerry 顶层渲染 ✅
    _mode = (mode or "").strip().lower()
    _is_direct = _mode == "direct"
    entry_open_type = ENTRY_TYPE_URL if _is_direct else (
        svc["open_type"] or ENTRY_TYPE_IFRAME)
    entry_socket = "" if _is_direct else (svc["gateway_socket"] or "")
    entry_prefix = "" if _is_direct else (svc["gateway_prefix"] or "")
    if _is_direct:
        # 🔴 承载页路径：与 fnOS 桌面**同源** ⇒ 前端可读 location.hostname
        #    ⇒ 不需要任何后端探测就能判断内外网。
        if not port or int(port) <= 0:
            return {"success": False,
                    "error": "直连形态必须提供端口", "steps": steps}
        url_path = "/cgi/ThirdParty/%s/index.cgi" % appname
        steps.append("入口：承载页 %s（open_type=url ⇒ 顶层加载，"
                     "承载页按浏览器地址分流）" % url_path)
    else:
        steps.append("入口：同源网关 %s" % url_path[:80])

    title = title or appname
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    # ---- ① entry 表 ----
    # 🔴 v1.2.6：必须按 (source, app_name, service_name) 三元组查
    #    ⇒ 与唯一索引 uk_entry_identity 对齐 ⇒ 命中的一定是自己那一行
    #    （同一 app_name 有 .main / .web 两行，单列查会撞车）
    exist_id, err = _entry_exists(appname, appname + ".main")
    if err:
        return {"success": False, "error": err, "steps": steps}
    if exist_id:
        entry_id = int(exist_id)
        # 已存在 → 更新关键字段（幂等重发布）
        # 🔴 app_id 必须一起更新：重装后 appcenter.app.id 会变
        #    （旧行指向已不存在的 app_id ⇒ 孤儿 entry，getEntryList 查不到）
        sql = (
            "UPDATE entry SET title=%s, \"desc\"=%s, icon=%s, open_type=%s, "
            "gateway_socket=%s, gateway_prefix=%s, url=%s, state=%s, "
            "app_id=%s, service_name=%s, file=%s, updated_at=%s WHERE id=%s;"
            % (_json_q(title), _json_q(""),
               _q("/app-center-static/serviceicon/%s/ui/images/icon_{0}.png"
                  % appname),
               _q(entry_open_type),
               _q(entry_socket), _q(entry_prefix),
               _json_q({"path": url_path}), _q(STATE_RUNNING),
               str(app_id), _q(appname + ".main"), ENTRY_FILE_EMPTY, _q(now),
               entry_id))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            return {"success": False,
                    "error": "更新 entry 失败：%s" % err.strip()[:300],
                    "steps": steps}
        steps.append("更新 entry（id=%s）" % entry_id)
    else:
        entry_id, err = _next_id("entry")
        if entry_id is None:
            return {"success": False, "error": err, "steps": steps}
        vals = [
            str(entry_id), _q(SOURCE_APP_CENTER), _q(appname),
            _q(appname + ".main"), str(app_id), _q(APP_TYPE_INSTALLED),
            _json_q(title), _json_q(""),
            _q("/app-center-static/serviceicon/%s/ui/images/icon_{0}.png"
               % appname),
            _q(entry_open_type),
            _q(entry_socket), _q(entry_prefix),
            _json_q({"path": url_path}), _q(""), "0", _q(is_admin), "'t'",
            "0", "NULL", ENTRY_FILE_EMPTY, _q(STATE_RUNNING), "'f'", "'f'",
            _q(now), _q(now), _q(now), _q(now), _json_q({}),
            _q("thirdparty"),
        ]
        sql = ("INSERT INTO entry (%s) VALUES (%s);"
               % (", ".join(ENTRY_COLUMNS), ", ".join(vals)))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            return {"success": False,
                    "error": "写入 entry 失败：%s" % err.strip()[:300],
                    "steps": steps}
        steps.append("写入 entry（id=%s）" % entry_id)

    # ---- ①bis 同步 appcenter.app_service.type（v1.2.18 新增）----
    # 🔴🔴🔴🔴🔴 **app_service.type 才是权威源**（规则 92.14）。
    #   实机铁证（老板 NAS，2026-12-07 17:46:03）：5 行 updated_at 完全同时
    #   ⇒ appcenter 一次**整表同步**把 entry.open_type 全刷成 iframe
    #   ⇒ 根因就是 app_service.type 仍是 iframe（两侧不一致）
    #   ⇒ **只刷 entry 是治标**：appcenter 下次同步照样覆盖回去
    #   ⇒ 发布时必须**同时**把 app_service.type 刷成 url。
    #   ⚠️ 只在 direct 形态刷（gateway 形态的 type 由 appcenter 官方语义决定）。
    if _is_direct:
        try:
            _svc_res = repair_app_service_type(
                appname=appname, service_name=appname + ".main",
                want=ENTRY_TYPE_URL)
            if _svc_res.get("ok"):
                steps.append("同步 app_service.type=url（权威源）")
            else:
                steps.append("⚠️ 同步 app_service.type 失败：%s"
                             % (_svc_res.get("error") or "未知错误"))
        except Exception as e:
            steps.append("⚠️ 同步 app_service.type 异常（忽略）：%r" % (e,))

    # ---- ② user_desktop_entry 表 ----
    ude_id, err = _ude_exists(appname, appname + ".main")
    if err:
        return {"success": False, "error": err, "steps": steps}
    if ude_id:
        steps.append("桌面摆放记录已存在（id=%s）" % ude_id)
        return {"success": True, "entry_id": entry_id, "sort": None,
                "steps": steps}

    sort, err = _next_sort()
    if sort is None:
        return {"success": False, "error": err, "steps": steps}
    ude_new_id, err = _next_id("user_desktop_entry")
    if ude_new_id is None:
        return {"success": False, "error": err, "steps": steps}
    vals = [
        str(ude_new_id), str(uid), "0", "'entry'", _q(appname),
        _q(appname + ".main"), "NULL", "NULL", "NULL", str(sort), "'f'",
        _q(now), _q(now),
    ]
    sql = ("INSERT INTO user_desktop_entry (%s) VALUES (%s);"
           % (", ".join(UDE_COLUMNS), ", ".join(vals)))
    rc, out, err = _psql(TRIM_SAC_DB, sql)
    if rc != 0:
        return {"success": False,
                "error": "写入 user_desktop_entry 失败：%s" % err.strip()[:300],
                "steps": steps}
    steps.append("写入桌面摆放（id=%s, sort=%s）" % (ude_new_id, sort))

    return {"success": True, "entry_id": entry_id, "sort": sort,
            "steps": steps}


def unregister_desktop_entry(appname):
    """移除桌面图标登记（卸载壳应用时用）。"""
    steps = []
    # 🔴🔴🔴 v1.2.3：承载页入口（<app>.web）也要一起清
    #    ⇒ 否则撤下后桌面残留一个点不开的图标。
    for table, key in (("entry", "app_name"), ("user_desktop_entry", "app_name")):
        sql = ("DELETE FROM %s WHERE %s = %s AND "
               "(%s <> 'trim.app-center' OR %s IS NOT NULL);"
               % (table, key, _q(appname), key, key))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            steps.append("%s 删除失败：%s" % (table, err.strip()[:200]))
        else:
            steps.append("%s 已清理" % table)
    # 承载页入口用 service_name 区分（app_name 与主入口相同 ⇒ 上面已覆盖）
    for table in ("entry", "user_desktop_entry"):
        sql = ("DELETE FROM %s WHERE service_name = %s;"
               % (table, _q(appname + ".web")))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            steps.append("%s 外网入口删除失败：%s" % (table, err.strip()[:200]))
        else:
            steps.append("%s 外网入口已清理" % table)
    return {"success": True, "steps": steps}


# ---------------------------------------------------------------------------
# 🔴🔴🔴 v1.2.4：桌面布局保护（防「卸载重装把老板的图标冲掉」）
# ---------------------------------------------------------------------------
#
# 事故经过（2026-12-04 老板 NAS 实机）：
#   老板反馈「桌面图标偶变成了刚装系统时的图标了，很多新图标没有了」。
#
# 定案：
#   · fnOS 的 `appcenter-cli uninstall` 会**重置 user_desktop_entry 表**
#     （把用户的桌面摆放恢复成默认 ⇒ 老板自己摆的图标全没了）。
#   · 我们的 publish_to_desktop 每次都要「卸载同名旧包 → 再装」
#     ⇒ 一旦「卸载+重装」被反复触发（v1.2.3 的版本闸门恒判需刷新），
#       桌面布局就被反复冲掉。
#   · ⇒ 这不是「卸载的副作用」，是**我们的流程缺陷**：
#     我们在动别人的桌面之前，必须先把桌面布局快照下来，装完还原。
#
# 语义：
#   snapshot_desktop_layout()  → 返回该快照（dict）
#   restore_desktop_layout(snap) → 把**非本应用**的桌面行原样写回
#
# ⚠️ 只还原「别人的」行：我们自己的行由 register_desktop_entry 重新写。
#    ⇒ 不会产生重复行，也不会覆盖老板的位置。
#
# 🔴 为什么用「INSERT ... ON CONFLICT DO NOTHING」而不是 UPDATE：
#    卸载后表里可能已有一模一样的行（fnOS 重建了默认项）
#    ⇒ 重复插入会导致主键冲突或图标叠影。

def snapshot_desktop_layout(exclude_appname=None):
    """快照桌面摆放（user_desktop_entry），供卸载后还原。

    返回 dict：
      {ok: bool, rows: [...], error: str}
    rows 每项 = (id, uid, parent_id, item_type, app_name, service_name,
                 entry_id, name, folder_path, sort, is_deleted)
    """
    sql = ("SELECT id, uid, parent_id, item_type, app_name, service_name, "
           "entry_id, name, folder_path, sort, is_deleted "
           "FROM user_desktop_entry ORDER BY sort, id;")
    rows, err = _rows(TRIM_SAC_DB, sql)
    if err:
        return {"ok": False, "rows": [], "error": err}
    out = []
    for r in rows:
        if exclude_appname and r[4] == exclude_appname:
            continue
        out.append(tuple(r))
    return {"ok": True, "rows": out, "error": ""}


def restore_desktop_layout(snap, only_appname=None):
    """把快照里的桌面行原样写回（缺哪补哪）。

    参数：
      snap          —— snapshot_desktop_layout() 的返回值
      only_appname  —— 只还原该 app_name 的行（None ⇒ 全部）

    返回 dict：{success, restored, skipped, error}
    """
    if not isinstance(snap, dict) or not snap.get("ok"):
        return {"success": False, "restored": 0, "skipped": 0,
                "error": (snap or {}).get("error") or "快照无效"}
    restored = 0
    skipped = 0
    for r in snap.get("rows") or []:
        try:
            (rid, uid, parent_id, item_type, app_name, service_name,
             entry_id, name, folder_path, sort, is_deleted) = r
        except Exception:
            skipped += 1
            continue
        if only_appname and app_name != only_appname:
            skipped += 1
            continue
        # 已存在（同 app_name + service_name + uid）就跳过 —— 避免叠影
        chk = ("SELECT id FROM user_desktop_entry WHERE app_name = %s AND "
               "service_name = %s AND uid = %s LIMIT 1;"
               % (_q(app_name), _q(service_name), str(uid)))
        exists, _e = _rows(TRIM_SAC_DB, chk)
        if exists:
            skipped += 1
            continue
        vals = [
            str(rid), str(uid), str(parent_id if parent_id is not None else 0),
            _q(item_type), _q(app_name), _q(service_name),
            _q(entry_id) if entry_id is not None else "NULL",
            _q(name) if name is not None else "NULL",
            _q(folder_path) if folder_path is not None else "NULL",
            str(sort if sort is not None else 0),
            _q(is_deleted if is_deleted is not None else "f"),
            "NOW()", "NOW()",
        ]
        sql = ("INSERT INTO user_desktop_entry (%s) VALUES (%s);"
               % (", ".join(UDE_COLUMNS), ", ".join(vals)))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc == 0:
            restored += 1
        else:
            skipped += 1
    return {"success": True, "restored": restored, "skipped": skipped,
            "error": ""}


def list_desktop_entries():
    """列出桌面图标登记（供「已发布」判定与诊断用）。"""
    rows, err = _rows(
        TRIM_SAC_DB,
        "SELECT id, app_name, service_name, state, source, display_order, title "
        "FROM entry ORDER BY id;")
    if err:
        return {"success": False, "error": err, "items": []}
    items = []
    for r in rows:
        # title 是 json 多语言字段，取 zh-CN 优先，其次原样
        title = ""
        raw = r[6] or ""
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                title = obj.get("zh-CN") or obj.get("zh") or ""
                if not title and len(obj) == 1:
                    title = list(obj.values())[0]
            elif isinstance(obj, str):
                title = obj
        except Exception:
            title = raw.strip('"')
        items.append({
            "id": r[0], "appName": r[1], "serviceName": r[2],
            "state": r[3], "source": r[4], "displayOrder": r[5],
            "title": title,
        })
    return {"success": True, "items": items}


if __name__ == "__main__":  # 手工自检
    import sys
    print(json.dumps(list_desktop_entries(), ensure_ascii=False, indent=2))


# ===========================================================================
# 🔴🔴🔴 v1.2.8 归档：register_web_entry（外网 URL 第二个入口）
# ===========================================================================
# 老板要求（2026-12-05）：「发布到桌面就一个图标，打开后自行判断内外网」
# ⇒ 这个函数**不再被调用**（桌面只留 .main 一个图标）。
#   外网 URL 改由**承载页**在运行时按浏览器地址自行判断后使用。
# ⚠️ 保留代码仅供回溯；任何新代码**不得**再调用它。
# ⚠️ 复活条件：老板明确要求「桌面要两个图标（内网一个 + 外网一个）」。
#
def register_web_entry(appname, title=None, uid=1000, is_admin="f",
                       external_url=""):
    """为「外网 URL 承载页」注册第二个桌面入口。

    返回 dict：{success, entry_id, sort, steps, error}

    🔴🔴🔴 与 register_desktop_entry 的区别：
       · 主入口（.main）：type=url + protocol/port ⇒ 直连容器端口
       · 本入口（.web） ：type=iframe + url=/cgi/ThirdParty/<app>/index.cgi
                        ⇒ 承载页 iframe 内嵌 external_url
    """
    steps = []
    if not (external_url or "").strip():
        return {"success": False, "error": "外网 URL 为空", "steps": steps}

    app_id, err = get_app_id(appname)
    if app_id is None:
        return {"success": False, "error": err, "steps": steps}
    steps.append("取得 app.id=%s" % app_id)

    entry_name = "%s.web" % appname
    cgi_path = "/cgi/ThirdParty/%s/index.cgi" % appname
    # 🔴 fnDomain 唯一性：同前缀可能撞车 ⇒ 用包名派生的短哈希兜底
    import hashlib as _hl
    _fd = ("%s-web" % appname.replace("_", "-")).strip("-")
    if len(_fd) > 48:
        _fd = _fd[:40] + _hl.md5(appname.encode()).hexdigest()[:6]

    title = title or appname
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    exist_id, err = _entry_exists_by_name(entry_name, appname)
    if err:
        return {"success": False, "error": err, "steps": steps}
    if exist_id:
        entry_id = int(exist_id)
        sql = (
            "UPDATE entry SET title=%s, \"desc\"=%s, icon=%s, open_type=%s, "
            "gateway_socket=%s, gateway_prefix=%s, url=%s, state=%s, "
            "app_id=%s, service_name=%s, file=%s, updated_at=%s WHERE id=%s;"
            % (_json_q(title), _json_q(""),
               _q("/app-center-static/serviceicon/%s/ui/images/icon_{0}.png"
                  % appname),
               _q(ENTRY_TYPE_IFRAME),
               _q(""), _q(""),
               _json_q({"path": cgi_path}), _q(STATE_RUNNING),
               str(app_id), _q(entry_name), ENTRY_FILE_EMPTY, _q(now),
               entry_id))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            return {"success": False,
                    "error": "更新外网入口失败：%s" % err.strip()[:300],
                    "steps": steps}
        steps.append("更新外网入口（id=%s）" % entry_id)
    else:
        entry_id, err = _next_id("entry")
        if entry_id is None:
            return {"success": False, "error": err, "steps": steps}
        vals = [
            str(entry_id), _q(SOURCE_APP_CENTER), _q(appname),
            _q(entry_name), str(app_id), _q(APP_TYPE_INSTALLED),
            _json_q(title + "（外网）"), _json_q(""),
            _q("/app-center-static/serviceicon/%s/ui/images/icon_{0}.png"
               % appname),
            _q(ENTRY_TYPE_IFRAME),
            _q(""), _q(""),
            _json_q({"path": cgi_path}), _q(""), "0", _q(is_admin), "'t'",
            "0", "NULL", ENTRY_FILE_EMPTY, _q(STATE_RUNNING), "'f'", "'f'",
            _q(now), _q(now), _q(now), _q(now), _json_q({}),
            _q("thirdparty"),
        ]
        sql = ("INSERT INTO entry (%s) VALUES (%s);"
               % (", ".join(ENTRY_COLUMNS), ", ".join(vals)))
        rc, out, err = _psql(TRIM_SAC_DB, sql)
        if rc != 0:
            return {"success": False,
                    "error": "写入外网入口失败：%s" % err.strip()[:300],
                    "steps": steps}
        steps.append("写入外网入口（id=%s, entryName=%s）" % (entry_id, entry_name))

    # ---- user_desktop_entry（用户桌面摆放）----
    ude_id, err = _ude_exists_by_name(entry_name)
    if err:
        return {"success": False, "error": err, "steps": steps}
    if ude_id:
        steps.append("外网入口桌面摆放已存在（id=%s）" % ude_id)
        return {"success": True, "entry_id": entry_id, "sort": None,
                "steps": steps}
    sort, err = _next_sort()
    if sort is None:
        return {"success": False, "error": err, "steps": steps}
    ude_new_id, err = _next_id("user_desktop_entry")
    if ude_new_id is None:
        return {"success": False, "error": err, "steps": steps}
    vals = [
        str(ude_new_id), str(uid), "0", "'entry'", _q(appname),
        _q(entry_name), "NULL", "NULL", "NULL", str(sort), "'f'",
        _q(now), _q(now),
    ]
    sql = ("INSERT INTO user_desktop_entry (%s) VALUES (%s);"
           % (", ".join(UDE_COLUMNS), ", ".join(vals)))
    rc, out, err = _psql(TRIM_SAC_DB, sql)
    if rc != 0:
        return {"success": False,
                "error": "写入外网入口桌面摆放失败：%s" % err.strip()[:300],
                "steps": steps}
    steps.append("写入外网入口桌面摆放（id=%s, sort=%s）" % (ude_new_id, sort))
    return {"success": True, "entry_id": entry_id, "sort": sort, "steps": steps}
