#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证 v1.2.17 的 _wait_and_fix_open_type（规则 92.13）。

核心场景：appcenter 异步重建 entry 行并把 open_type 覆盖成 iframe
⇒ 必须在它落地之后再刷一次 url。

断言要点：
  A. 函数存在，签名合理
  B. 行不存在 ⇒ 轮询等待，不误判成功
  C. 行存在且 open_type=url ⇒ 立即返回 fixed（幂等，不重复写）
  D. 行存在且 open_type=iframe ⇒ **刷回 url**（★ 核心断言）
  E. 只精确匹配本应用（app_name + service_name），不碰官方应用
  F. 超时路径返回 fixed=False 且带可读原因（不无限等）
  G. 反向验证：不得触发重装/卸载/其它进程
"""
import ast
import os
import re
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DD = os.path.join(ROOT, "app", "ui", "docker_desktop.py")
DE = os.path.join(ROOT, "app", "ui", "desktop_entry.py")

PASS = []
FAIL = []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("PASS %s%s" % (name, ("  —— " + detail) if detail else ""))
    else:
        FAIL.append(name)
        print("FAIL %s%s" % (name, ("  —— " + detail) if detail else ""))


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def strip_py_comments(src):
    out = []
    for line in src.splitlines():
        s = line.strip()
        if s.startswith("#"):
            continue
        # 去掉行尾注释（不在字符串里的 #）
        m = re.search(r"(?<![\"'])#(?![\"']).*$", line)
        if m:
            line = line[:m.start()]
        out.append(line)
    return "\n".join(out)


def func_code_only(src, func_name):
    """用 AST 取函数真实代码体（剥掉 docstring）。"""
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == func_name:
            body = node.body
            if body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                body = body[1:]
            mod = ast.Module(body=body, type_ignores=[])
            return ast.unparse(mod)
    return ""


dd_src = read(DD)
dd_code = strip_py_comments(dd_src)

# ---------------------------------------------------------------- A
print("\n【A】函数存在与结构")
ok("docker_desktop.py 提供 _wait_and_fix_open_type()",
   "def _wait_and_fix_open_type(" in dd_code)
ok("publish_to_desktop 里调用了 _wait_and_fix_open_type(",
   "_wait_and_fix_open_type(" in dd_code)
m = re.search(r"def _wait_and_fix_open_type\(([^)]*)\)", dd_code)
ok("签名含 appname / timeout / interval 参数",
   bool(m) and "appname" in m.group(1)
   and "timeout" in m.group(1) and "interval" in m.group(1),
   m.group(1) if m else "")

_body = func_code_only(dd_src, "_wait_and_fix_open_type")
ok("拿到函数真实代码体（AST 剥 docstring）", bool(_body))

# ---------------------------------------------------------------- B/C/D 动态
print("\n【B/C/D】动态：打桩 desktop_entry，验证三种行状态")


def make_de(state):
    """state ∈ {absent, url, iframe}"""
    mod = types.ModuleType("de_stub")
    mod.ENTRY_TYPE_URL = "url"
    mod.ENTRY_TYPE_IFRAME = "iframe"
    calls = {"get": 0, "repair": 0, "repair_args": []}
    # ★ 可变状态容器：repair 成功后由桩改成 "url"（模拟真实写库生效）
    state_ref = {"v": state}

    def get_entry_open_type(appname, service_name=None):
        calls["get"] += 1
        st = state_ref["v"]
        if st == "absent":
            return "", ""
        if st == "url":
            return "url", ""
        return "iframe", ""

    def repair_entry_open_type(appname=None, service_name=None, want=None,
                               scope=None):
        calls["repair"] += 1
        calls["repair_args"].append((appname, service_name, want))
        # ★ 模拟真实写库生效：修复后该侧变成 url
        #   （不模拟的话函数会一直循环到超时 ⇒ 探针误报「修不好」）
        state_ref["v"] = "url"
        return {"ok": True, "repaired": 1, "error": ""}

    # 🔴🔴🔴 v1.2.18：桩必须补齐 appcenter.app_service 侧
    #   （app_service.type 才是权威源，见规则 92.14）
    #   ⇒ 否则 _wait_and_fix_open_type 调 get_app_service_type 时 AttributeError。
    #   ★ 桩里 app_service 与 entry **同源同步**（都由 state 决定），
    #   才能模拟真实的两侧一致性。
    def get_app_service_type(appname, service_name=None):
        calls["get"] += 1
        st = state_ref["v"]
        if st == "absent":
            return "", ""
        if st == "url":
            return "url", ""
        return "iframe", ""

    def repair_app_service_type(appname=None, service_name=None, want=None,
                                scope=None):
        calls["repair_svc"] = calls.get("repair_svc", 0) + 1
        calls["repair_svc_args"] = calls.get("repair_svc_args", [])
        calls["repair_svc_args"].append((appname, service_name, want))
        state_ref["v"] = "url"
        return {"ok": True, "repaired": 1, "error": ""}

    mod.get_entry_open_type = get_entry_open_type
    mod.repair_entry_open_type = repair_entry_open_type
    mod.get_app_service_type = get_app_service_type
    mod.repair_app_service_type = repair_app_service_type
    mod._calls = calls
    return mod


def load_dd_with_stub(de_mod):
    """加载 docker_desktop 模块，并让函数内的 `import desktop_entry` 拿到桩。

    ⚠️ 函数里是**函数作用域**的 import ⇒ 必须在**调用期间**让
       sys.modules['desktop_entry'] 指向桩 ⇒ 不能在 exec_module 后就清掉。
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "dd_probe_%d" % id(de_mod), DD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)          # 先正常加载（可能抛 import 错）
    # 之后每次调用都保证 sys.modules 里有桩
    mod.__dict__["_probe_stub"] = de_mod
    return mod


class _StubFinder:
    """在调用期间把 desktop_entry 指向桩模块。"""

    def __init__(self, stub):
        self.stub = stub
        self._old = {}

    def __enter__(self):
        self._old["desktop_entry"] = sys.modules.get("desktop_entry")
        sys.modules["desktop_entry"] = self.stub
        return self

    def __exit__(self, *a):
        if self._old.get("desktop_entry") is None:
            sys.modules.pop("desktop_entry", None)
        else:
            sys.modules["desktop_entry"] = self._old["desktop_entry"]
        return False


try:
    # ---- B：行不存在 ⇒ 轮询后超时返回（不该误判成功）----
    de = make_de("absent")
    dd = load_dd_with_stub(de)
    with _StubFinder(de):
        r = dd._wait_and_fix_open_type("fnhub-dk-test", timeout=6, interval=2)
    ok("行不存在时返回 fixed=False（不误判成功）",
       r.get("fixed") is False, str(r)[:140])
    ok("行不存在时给出可读原因",
       "尚未落地" in (r.get("message") or "") or "未稳定" in (r.get("message") or ""),
       (r.get("message") or "")[:140])
    ok("行不存在时**不会**误刷 open_type",
       de._calls["repair"] == 0, "repair=%d" % de._calls["repair"])

    # ---- C：已是 url ⇒ 立即 fixed，且不再写 ----
    de = make_de("url")
    dd = load_dd_with_stub(de)
    with _StubFinder(de):
        r = dd._wait_and_fix_open_type("fnhub-dk-test", timeout=6, interval=2)
    ok("已是 url 时返回 fixed=True（幂等）", r.get("fixed") is True, str(r)[:120])
    ok("已是 url 时**不重复写**（幂等，不做无谓 UPDATE）",
       de._calls["repair"] == 0, "repair=%d" % de._calls["repair"])

    # ---- D：被覆盖成 iframe ⇒ 刷回 url（★ 核心）----
    de = make_de("iframe")
    dd = load_dd_with_stub(de)
    with _StubFinder(de):
        r = dd._wait_and_fix_open_type("fnhub-dk-test", timeout=6, interval=2)
    ok("★ 被覆盖成 iframe 时刷回 url（fixed=True）",
       r.get("fixed") is True, str(r)[:140])
    ok("★ 确实调用了 repair_entry_open_type",
       de._calls["repair"] >= 1, "repair=%d" % de._calls["repair"])
    if de._calls["repair_args"]:
        a = de._calls["repair_args"][0]
        ok("★ 刷回时精确指定 app_name",
           a[0] == "fnhub-dk-test", str(a))
        ok("★ 刷回时精确指定 service_name",
           a[1] == "fnhub-dk-test.main", str(a))
        ok("★ 刷回目标值是 url",
           a[2] == "url", str(a))
    ok("★ 提示语里说明了「被 appcenter 覆盖」或「已刷成 url」",
       ("覆盖" in (r.get("message") or "")
        or "刷成 url" in (r.get("message") or "")),
       (r.get("message") or "")[:140])
    # ---- D2（v1.2.18 新增）：两侧都要刷 ----
    ok("★ v1.2.18：也调用了 repair_app_service_type（刷权威源）",
       de._calls.get("repair_svc", 0) >= 1,
       "repair_svc=%d" % de._calls.get("repair_svc", 0))
    if de._calls.get("repair_svc_args"):
        b = de._calls["repair_svc_args"][0]
        ok("★ 刷 app_service 时精确指定 app_name", b[0] == "fnhub-dk-test", str(b))
        ok("★ 刷 app_service 时精确指定 service_name",
           b[1] == "fnhub-dk-test.main", str(b))
        ok("★ 刷 app_service 目标值是 url", b[2] == "url", str(b))
except Exception as e:
    ok("动态打桩执行 _wait_and_fix_open_type", False, repr(e))

# ---------------------------------------------------------------- E
print("\n【E】范围安全：只精确匹配本应用，绝不整表刷")
ok("函数体里用 app_name + service_name 精确匹配",
   "service_name" in _body and "appname" in _body)
ok("函数体里**没有**整表刷（不出现 scope='all' / 无参 repair 调用）",
   "scope" not in _body
   and "repair_entry_open_type()" not in _body
   and "repair_app_service_type()" not in _body)
ok("函数体里没有直接写 SQL（统一走 desktop_entry 模块）",
   "UPDATE" not in _body.upper())

# ---------------------------------------------------------------- F
print("\n【F】超时与异常路径")
ok("有超时上限（不会无限等）",
   "deadline" in _body and "timeout" in _body)
ok("超时返回带可读 message",
   "仍未稳定" in _body or "未稳定" in _body)

# ---------------------------------------------------------------- G
print("\n【G】反向验证：不得触发重装 / 卸载 / 其它进程")
ok("函数体里不调 subprocess",
   "subprocess" not in _body)
ok("函数体里不调 os.system / Popen",
   not re.search(r"os\.system|Popen", _body))
ok("函数体里不碰 appcenter-cli / install / uninstall",
   not re.search(r"appcenter-cli|\buninstall\b|\binstall_fpk\b", _body))
ok("函数体只调用 desktop_entry 的只读/修复接口",
   set(re.findall(r"_de\.\w+", _body)) <=
   {"_de.get_entry_open_type", "_de.repair_entry_open_type",
    "_de.get_app_service_type", "_de.repair_app_service_type",
    "_de.ENTRY_TYPE_URL"},
   str(sorted(set(re.findall(r"_de\.\w+", _body)))))

# ---------------------------------------------------------------- H
print("\n【H】publish_to_desktop 的接入点")
ok("接入点在 register_desktop_entry **之后**",
   _body and dd_code.index("_wait_and_fix_open_type(") >
   dd_code.index("register_desktop_entry(appname, title=title,"))
ok("接入点有 try/except 包裹（不阻断发布）",
   re.search(r"try:\s*\n[^}]{0,400}_wait_and_fix_open_type\(",
             dd_code) is not None)

print("\n" + "=" * 70)
print("通过 %d / 失败 %d（共 %d 项）" % (len(PASS), len(FAIL),
                                       len(PASS) + len(FAIL)))
if FAIL:
    print("\n失败明细：")
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("✅ 全部通过")
