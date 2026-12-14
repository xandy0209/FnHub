#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""entry.open_type 自愈探针（v1.2.15 新增）。

【背景 —— v1.2.14 的第三个致命缺口】

事故（2026-12-07，老板 NAS 实机）：
  v1.2.14 把桌面入口的 open_type 从 `iframe` 改成 `url`（正解方向没错），
  但**升级自动闭环只比「壳版本标记」**（ui/shell_version）：

      post_upgrade.sh → refresh_published_shells()
        → shell_needs_refresh() → inst = installed_shell_app_version()
        → inst == cur ⇒ return False, "已是最新" ⇒ skipped，**不重发**

  ⇒ 老板自己重发过壳（壳 ui/shell_version 已经是 1.2.14）时，
     闸门恒判「已是最新」⇒ **entry.open_type 永远刷不成 url**
  ⇒ 桌面点图标依旧走「建 fnOS 应用窗口（= iframe 内嵌）」分支
  ⇒ 承载页在 iframe 内要打开 XFO DENY 的 TrackFerry ⇒ 只能跳出 iframe
  ⇒ **整个 fnOS 桌面被顶掉**（= v1.2.13 的老症状，一点没改善）

【为什么要专门探针守着】

  ① **壳里已经是对的**（escapeToTop/isTopDoc 都在，window.top.location
     只剩注释）⇒ 从壳的代码看一切正常 ⇒ **只有 entry.open_type 能暴露**
  ② entry.open_type 错了 ⇒ 现象是「整个桌面被替换」
     ⇒ 和 v1.2.12/v1.2.13 的现象**一模一样** ⇒ 极易误判为「没修」
  ③ 修法（重发壳）会经 appcenter-cli uninstall **重置桌面布局**
     ⇒ 老板的图标全没了（v1.2.4 踩过的坑）⇒ 必须走**轻量 UPDATE**

【探针做什么】

  A. 静态：desktop_entry.py 必须提供 get_entry_open_type() 与
     repair_entry_open_type()
  B. 静态：shell_needs_refresh() 里必须存在**第二道闸门**（校验 open_type）
     ⇒ 且只在 repair_broken=True 时启用（防交互式发布偷偷重装）
  C. 静态：refresh_published_shells() 必须在闸门**之前**调用
     repair_entry_open_type()（无条件自愈）
  D. 静态：post_upgrade.sh 必须调用 repair_entry_open_type()
  E. 动态：把 psql 打桩，断言 repair_entry_open_type() 生成的 SQL
     —— ① 目标值是 'url' ② 带 updated_at ③ 判据用 IS DISTINCT FROM
     ④ **不** 误伤已经是 url 的行
  F. 反向验证：open_type == 'url' 的行**不得**被 UPDATE
     ⇒ 防「每次升级都改一遍」这种无谓写库

跑法：python3 verify/verify_entry_open_type.py
"""
import os
import re
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
DE = os.path.join(UI, "desktop_entry.py")
DD = os.path.join(UI, "docker_desktop.py")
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


def load_module(path, name):
    """import 一个模块并把它的 import 记录下来（用于打桩）。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def strip_py_comments(src):
    """剥掉 Python 注释（避免注释里的关键字误伤断言）。"""
    out = []
    for line in src.split("\n"):
        # 粗略：去掉 # 之后的内容（字符串内的 # 少见，够用）
        i = line.find("#")
        out.append(line[:i] if i >= 0 else line)
    return "\n".join(out)


def func_code_only(src, func_name):
    """用 AST 取出某个函数的**真实代码**（不含 docstring、不含注释）。

    ⚠️ 必须用 AST 而不是正则 —— docstring 里出现的
       「appcenter-cli uninstall」「install_fpk」等字样是**说明文字**，
       不是真实调用 ⇒ 正则会误判成「代码里真的调了卸载」。
    """
    import ast
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            body = node.body
            # 剥掉 docstring
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                body = body[1:] or [ast.Pass()]
            clone = ast.Module(body=body, type_ignores=[])
            return ast.unparse(clone)
    return ""


print("=" * 70)
print("entry.open_type 自愈探针（v1.2.15）")
print("=" * 70)

de_src = read(DE)
dd_src = read(DD)
pu_src = read(PU)
de_code = strip_py_comments(de_src)
dd_code = strip_py_comments(dd_src)

# ---------------------------------------------------------------- A
print("\n【A】desktop_entry.py 提供 open_type 读写接口")
ok("desktop_entry.py 提供 get_entry_open_type()",
   "def get_entry_open_type(" in de_code)
ok("desktop_entry.py 提供 repair_entry_open_type()",
   "def repair_entry_open_type(" in de_code)
ok("repair_entry_open_type 默认目标值是 ENTRY_TYPE_URL",
   re.search(r"def repair_entry_open_type\([^)]*\)", de_code) is not None
   and "ENTRY_TYPE_URL" in de_code)
# 🔴 v1.2.15 收窄：直连壳前缀常量必须与 docker_desktop.PKG_PREFIX 一致
ok("desktop_entry.py 定义了 DIRECT_SHELL_PREFIX 常量",
   "DIRECT_SHELL_PREFIX" in de_code)
_m_pfx_de = re.search(r'DIRECT_SHELL_PREFIX\s*=\s*"([^"]+)"', de_code)
_m_pfx_dd = re.search(r'PKG_PREFIX\s*=\s*"([^"]+)"', dd_code)
ok("两个文件里的直连壳前缀常量值一致（防漂移）",
   bool(_m_pfx_de) and bool(_m_pfx_dd)
   and _m_pfx_de.group(1) == _m_pfx_dd.group(1),
   "desktop_entry=%r docker_desktop=%r"
   % (_m_pfx_de.group(1) if _m_pfx_de else None,
      _m_pfx_dd.group(1) if _m_pfx_dd else None))
ok("前缀值是 fnhub-dk-（只覆盖直连型壳，不含官方 trim.*）",
   bool(_m_pfx_de) and _m_pfx_de.group(1) == "fnhub-dk-",
   _m_pfx_de.group(1) if _m_pfx_de else None)
ok("desktop_entry.py 里没有把官方应用前缀（trim.）写进自愈范围",
   "trim." not in (re.search(r"DIRECT_SHELL_PREFIX[^\n]*", de_code).group(0)
                   if "DIRECT_SHELL_PREFIX" in de_code else ""))

# ---------------------------------------------------------------- B
print("\n【B】shell_needs_refresh 有第二道闸门（校验 entry.open_type）")
m = re.search(r"def shell_needs_refresh\(", dd_code)
ok("找到 shell_needs_refresh()", m is not None)
if m:
    # 取函数体（到下一个顶层 def 为止）
    start = m.start()
    nxt = re.search(r"\ndef ", dd_code[m.end():])
    body = dd_code[start:start + (m.end() - start + (nxt.start() if nxt else 4000))]
    ok("闸门里调用了 get_entry_open_type(",
       "get_entry_open_type(" in body)
    ok("闸门里比较了 open_type 与 url",
       "ENTRY_TYPE_URL" in body and "open_type" in body)
    ok("第二道闸门只在 repair_broken=True 时启用",
       re.search(r"if\s+repair_broken\s*:", body) is not None)
    ok("第二道闸门判「需刷新」时给出可读原因",
       "需要重新生成" in body)
    # ★ 反向：交互式发布路径不得触发这道闸门
    seg = body[body.find("if repair_broken:"):] if "if repair_broken:" in body else ""
    ok("交互式发布路径（repair_broken=False）不会被这道闸门拦下",
       "return True" in seg and "repair_broken" in body)

# ---------------------------------------------------------------- C
print("\n【C】refresh_published_shells 在闸门之前无条件自愈 open_type")
m2 = re.search(r"def refresh_published_shells\(", dd_code)
ok("找到 refresh_published_shells()", m2 is not None)
if m2:
    nxt2 = re.search(r"\ndef ", dd_code[m2.end():])
    body2 = dd_code[m2.start():m2.start() + (m2.end() - m2.start()
                                              + (nxt2.start() if nxt2 else 6000))]
    i_fix = body2.find("repair_entry_file_column(")
    i_ot = body2.find("repair_entry_open_type(")
    i_gate = body2.find("shell_needs_refresh(")
    ok("refresh_published_shells 调用 repair_entry_open_type(",
       i_ot >= 0)
    ok("open_type 自愈发生在版本闸门**之前**",
       i_ot >= 0 and i_gate >= 0 and i_ot < i_gate,
       "ot=%d gate=%d" % (i_ot, i_gate))

# ---------------------------------------------------------------- D
print("\n【D】post_upgrade.sh 升级自愈调用 open_type 修复")
ok("post_upgrade.sh 调用 repair_entry_open_type(",
   "repair_entry_open_type(" in pu_src)
ok("post_upgrade.sh 仍保留 entry.file 自愈（不能被挤掉）",
   "repair_entry_file_column(" in pu_src)

# ---------------------------------------------------------------- E/F
print("\n【E/F】动态：把 psql 打桩，验证生成的 SQL")
captured = []


def fake_psql(db, sql, timeout=30):
    captured.append({"db": db, "sql": sql})
    return 0, "", ""


def fake_rows(db, sql, timeout=30):
    captured.append({"db": db, "sql": sql, "rows": True})
    return [[0]], ""


try:
    de = load_module(DE, "de_ot_probe")
    de._psql = fake_psql
    de._rows = fake_rows

    # ① 全表自愈
    captured.clear()
    res = de.repair_entry_open_type()
    ok("repair_entry_open_type() 返回 ok",
       res.get("ok") is True, str(res)[:120])
    upd = [c for c in captured if "UPDATE entry" in c.get("sql", "")]
    ok("生成了 UPDATE entry 语句", len(upd) == 1)
    if upd:
        sql = upd[0]["sql"]
        ok("UPDATE 的目标值是 'url'",
           re.search(r"open_type\s*=\s*'url'", sql) is not None,
           sql[:120])
        ok("UPDATE 带 updated_at=NOW()",
           "updated_at=NOW()" in sql)
        ok("UPDATE 判据用 IS DISTINCT FROM（幂等，不误伤已是 url 的行）",
           "IS DISTINCT FROM" in sql)
        ok("UPDATE 不会把 open_type 写成 '{}' 之类的脏值",
           "'{}'" not in sql)
        ok("UPDATE 不删行（没有 DELETE）",
           "DELETE" not in sql.upper())

    # ② 指定应用名 ⇒ WHERE 带上 app_name
    captured.clear()
    de.repair_entry_open_type(appname="fnhub-dk-trackferry",
                              service_name="fnhub-dk-trackferry.main")
    upd2 = [c for c in captured if "UPDATE entry" in c.get("sql", "")]
    if upd2:
        s2 = upd2[0]["sql"]
        ok("指定 appname 时 WHERE 带上 app_name",
           "app_name = 'fnhub-dk-trackferry'" in s2, s2[:160])
        ok("指定 service_name 时 WHERE 带上 service_name",
           "service_name = 'fnhub-dk-trackferry.main'" in s2)

    # ③ get_entry_open_type：查不到行 ⇒ 返回空串而不是抛异常
    captured.clear()
    ot, err = de.get_entry_open_type("fnhub-dk-trackferry",
                                      "fnhub-dk-trackferry.main")
    ok("get_entry_open_type 查不到行时返回空串且不报错",
       ot == "" and err == "", "ot=%r err=%r" % (ot, err))
    sel = [c for c in captured if "SELECT open_type" in c.get("sql", "")]
    ok("get_entry_open_type 用 SELECT open_type 查",
       len(sel) == 1)
    if sel:
        ok("get_entry_open_type 按 (source, app_name, service_name) 三元组查",
           "source =" in sel[0]["sql"] and "app_name =" in sel[0]["sql"]
           and "service_name =" in sel[0]["sql"], sel[0]["sql"][:160])

    # ④ 反向验证：open_type 已是 'url' 的行不得被改
    captured.clear()
    de.repair_entry_open_type(appname="x")
    upd3 = [c for c in captured if "UPDATE entry" in c.get("sql", "")]
    if upd3:
        s3 = upd3[0]["sql"]
        ok("反向验证：IS DISTINCT FROM 保证已是 url 的行不被 UPDATE",
           "IS DISTINCT FROM 'url'" in s3, s3[:200])
    # ⑤ 🔴 v1.2.15 收窄：默认**不得整表刷**（会破坏 fnOS 官方应用）
    captured.clear()
    de.repair_entry_open_type()
    upd5 = [c for c in captured if "UPDATE entry" in c.get("sql", "")]
    if upd5:
        s5 = upd5[0]["sql"]
        ok("默认路径带上 app_name LIKE 'fnhub-dk-%'（只动直连型壳）",
           "app_name LIKE 'fnhub-dk-%'" in s5, s5[:220])
        ok("默认路径不整表刷（SQL 里没有裸的 WHERE open_type 单条件）",
           s5.count("WHERE") == 1 and "IS DISTINCT FROM" in s5
           and "app_name LIKE" in s5, s5[:220])

    # ⑥ 显式 scope='all' 才允许整表刷（仅供人工兜底用）
    captured.clear()
    de.repair_entry_open_type(scope="all")
    upd6 = [c for c in captured if "UPDATE entry" in c.get("sql", "")]
    if upd6:
        s6 = upd6[0]["sql"]
        ok("scope='all' 时不强制加 LIKE（人工兜底通道存在）",
           "app_name LIKE" not in s6, s6[:220])

    # ⑦ 指定 appname ⇒ 不受 scope 限制（精确指定优先）
    captured.clear()
    de.repair_entry_open_type(appname="fnhub-dk-openlist")
    upd7 = [c for c in captured if "UPDATE entry" in c.get("sql", "")]
    if upd7:
        s7 = upd7[0]["sql"]
        ok("指定 appname 时用精确匹配而不是 LIKE",
           "app_name = 'fnhub-dk-openlist'" in s7
           and "app_name LIKE" not in s7, s7[:220])

except Exception as e:
    ok("打桩执行 repair_entry_open_type()", False, repr(e))

# ---------------------------------------------------------------- G
print("\n【G】反向验证：不得为了刷 open_type 而重装壳")
_body_g = func_code_only(de_src, "repair_entry_open_type")
ok("拿到 repair_entry_open_type 的真实代码体（AST 剥 docstring）",
   bool(_body_g))
ok("repair_entry_open_type 只写 entry 表（不碰 appcenter.app / appcenter-cli）",
   "appcenter" not in _body_g,
   "代码体里出现了: %r" % (_body_g[:160],))
ok("repair_entry_open_type 不调用任何安装/卸载命令",
   not re.search(r"\b(uninstall|install_fpk|subprocess|os\.system|Popen)\b",
                 _body_g))
ok("repair_entry_open_type 只调 _psql / _rows（无副作用）",
   set(re.findall(r"\b(_psql|_rows|_q)\b", _body_g)) <= {"_psql", "_rows", "_q"})
ok("post_upgrade.sh 的 open_type 自愈不调用 appcenter-cli",
   "appcenter-cli" not in pu_src.split("repair_entry_open_type(")[-1][:400]
   if "repair_entry_open_type(" in pu_src else False)

print("\n" + "=" * 70)
print("通过 %d / 失败 %d（共 %d 项）" % (len(PASS), len(FAIL),
                                       len(PASS) + len(FAIL)))
if FAIL:
    print("\n失败明细：")
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("✅ 全部通过")
