#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.18 专项回归：**app_service.type 才是权威源**（规则 92.14）。

★ 背景（老板 NAS 实机 2026-12-07 17:46:03）
--------------------------------------------------------------------------
  v1.2.17 只刷了 `trim_sac.entry.open_type`，**没刷 appcenter.app_service.type**
  ⇒ 两侧不一致：
        appcenter.app_service.type = 'iframe'   ← 权威源（appcenter 写的）
        trim_sac.entry.open_type  = 'url'       ← 我们写的
  ⇒ appcenter 下次同步就把 entry.open_type **整表覆盖回 iframe**
  ⇒ 实机 17:46:03 一次性把 5 行（4 个壳 + 主应用）全刷成 iframe
     （updated_at 完全同时 ⇒ 一次整表同步，不是逐行 UPDATE）
  ⇒ 桌面点图标重新走 iframe 内嵌 ⇒ **老症状复发**

★ 判定口径（防假绿）
--------------------------------------------------------------------------
  ① 必须**行为断言**：打桩后真跑函数，看它是否**两侧都刷**。
  ② 必须有**反向验证**：只刷一侧时必须被探针抓到。
  ③ 必须**范围收窄**：默认只碰 `fnhub-dk-*`，官方应用与主应用零影响。
"""

import ast
import io
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

PASS = []
FAIL = []


def ck(cond, name, detail=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("PASS" if cond else "FAIL", name,
                       ("  — " + str(detail)[:300]) if detail else ""))
    return bool(cond)


def section(t):
    print("\n=== %s ===" % t)


# ---------------------------------------------------------------------------
# 打桩：在调用期间注入假的 desktop_entry 模块（函数内是函数作用域 import）
# ---------------------------------------------------------------------------
class _Stub(object):
    """记录所有对 desktop_entry 的调用，并返回可控的读值。"""

    def __init__(self, svc_type="url", ent_type="url", svc_err="", ent_err="",
                 repair_effective=True):
        self.svc_type = svc_type
        self.ent_type = ent_type
        self.svc_err = svc_err
        self.ent_err = ent_err
        # ★ False ⇒ 模拟「刷了但没生效」（写库失败/被回写）
        self.repair_effective = repair_effective
        self.calls = []          # [("repair_app_service_type"|"repair_entry_open_type", kwargs)]
        self.reads = []

    def get_app_service_type(self, appname, service_name=None):
        self.reads.append(("svc", appname, service_name))
        return self.svc_type, self.svc_err

    def get_entry_open_type(self, appname, service_name=None):
        self.reads.append(("ent", appname, service_name))
        return self.ent_type, self.ent_err

    def repair_app_service_type(self, **kw):
        self.calls.append(("svc", dict(kw)))
        # ★ 模拟真实写库生效：写成功后该侧变成 url
        if self.repair_effective:
            self.svc_type = "url"
        return {"ok": True, "repaired": 1, "error": ""}

    def repair_entry_open_type(self, **kw):
        self.calls.append(("ent", dict(kw)))
        if self.repair_effective:
            self.ent_type = "url"
        return {"ok": True, "repaired": 1, "error": ""}

    ENTRY_TYPE_URL = "url"
    ENTRY_TYPE_IFRAME = "iframe"


class _StubFinder(object):
    def __init__(self, stub):
        self.stub = stub
        self.saved = None

    def __enter__(self):
        self.saved = sys.modules.get("desktop_entry")
        sys.modules["desktop_entry"] = self.stub
        return self.stub

    def __exit__(self, *a):
        if self.saved is None:
            sys.modules.pop("desktop_entry", None)
        else:
            sys.modules["desktop_entry"] = self.saved
        return False


def _load_dd():
    import docker_desktop as dd
    return dd


def main():
    section("A 函数结构：新增 API 存在且签名正确")
    import desktop_entry as de
    ck(hasattr(de, "repair_app_service_type"), "提供 repair_app_service_type()")
    ck(hasattr(de, "get_app_service_type"), "提供 get_app_service_type()")
    ck(getattr(de, "APPCENTER_DB", "") == "appcenter",
       "app_service 相关操作走 appcenter 库",
       "APPCENTER_DB=%r" % getattr(de, "APPCENTER_DB", None))
    try:
        import inspect
        sig = inspect.signature(de.repair_app_service_type)
        ck("appname" in sig.parameters and "service_name" in sig.parameters
           and "scope" in sig.parameters,
           "repair_app_service_type 支持 appname/service_name/scope",
           str(sig))
    except Exception as e:
        ck(False, "repair_app_service_type 签名可读", repr(e))

    section("B SQL 语义：范围收窄 + 只改 type 列")
    src = io.open(os.path.join(UI, "desktop_entry.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    fn = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "repair_app_service_type":
            fn = node
            break
    ck(fn is not None, "AST 能定位 repair_app_service_type")
    body = ast.get_source_segment(src, fn) if fn else ""
    ck("UPDATE app_service SET type=" in body,
       "UPDATE 只改 app_service 的 type 列")
    ck("DIRECT_SHELL_PREFIX" in body,
       "默认范围用 DIRECT_SHELL_PREFIX 收窄")
    ck('"all"' in body or "'all'" in body,
       "scope='all' 是显式人工兜底（整表）")
    ck("app_name LIKE" not in body,
       "app_service 侧按 service_name 过滤（app_service 无 app_name 列）")

    section("C 行为：两侧都刷（这是 v1.2.17 缺的关键）")
    dd = _load_dd()
    stub = _Stub(svc_type="iframe", ent_type="iframe")
    with _StubFinder(stub):
        res = dd._wait_and_fix_open_type("fnhub-dk-openlist", timeout=6, interval=1)
    ck(res.get("fixed") is True,
       "app_service 与 entry 都是 iframe 时，判定为需修复并修好了", res)
    kinds = [c[0] for c in stub.calls]
    ck("svc" in kinds, "调用了 repair_app_service_type（刷权威源）", kinds)
    ck("ent" in kinds, "调用了 repair_entry_open_type（刷桌面实际读的那列）", kinds)
    ck(stub.calls.index(("svc", stub.calls[[c[0] for c in stub.calls].index("svc")][1]))
       == min(i for i, c in enumerate(stub.calls) if c[0] == "svc"),
       "svc 刷写被调用到")
    # ★ 关键：只刷一侧 ⇒ 探针必须能抓到（反向验证）
    only_entry = _Stub(svc_type="iframe", ent_type="url")
    with _StubFinder(only_entry):
        res2 = dd._wait_and_fix_open_type("fnhub-dk-openlist", timeout=6, interval=1)
    kinds2 = [c[0] for c in only_entry.calls]
    ck("svc" in kinds2,
       "反向验证：entry 已是 url 但 app_service 不是 ⇒ 仍必须刷 app_service",
       kinds2)
    ck(res2.get("fixed") is True, "反向验证场景也判定修好了", res2)

    section("D 行为：两侧都已是 url ⇒ 不重复写（幂等）")
    ok_stub = _Stub(svc_type="url", ent_type="url")
    with _StubFinder(ok_stub):
        res3 = dd._wait_and_fix_open_type("fnhub-dk-openlist", timeout=6, interval=1)
    ck(res3.get("fixed") is True, "两侧已是 url ⇒ 判定稳定", res3)
    ck(len(ok_stub.calls) == 0,
       "两侧已一致时**不重复写**（幂等，不产生 UPDATE）", ok_stub.calls)

    section("E 行为：行尚未落地 ⇒ 等待而非误判成功")
    missing = _Stub(svc_type="", ent_type="")
    with _StubFinder(missing):
        res4 = dd._wait_and_fix_open_type("fnhub-dk-newapp", timeout=5, interval=1)
    ck(res4.get("fixed") is False,
       "行不存在时不得误判为成功", res4)
    ck("落地" in (res4.get("message") or "") or "等待" in (res4.get("message") or ""),
       "给出等待/未落地提示信息", res4.get("message"))

    section("F 超时上限：不得无限等待")
    # ★ 模拟「刷了但没生效」（写库被拒 / 被 appcenter 立即回写）
    never = _Stub(svc_type="iframe", ent_type="iframe", repair_effective=False)
    with _StubFinder(never):
        res5 = dd._wait_and_fix_open_type("fnhub-dk-x", timeout=6, interval=2)
    ck(res5.get("fixed") is False, "持续异常时按超时返回（不无限循环）", res5)

    section("G 反向验证：不得调用危险操作")
    import inspect
    fn_src = inspect.getsource(dd._wait_and_fix_open_type)
    for bad in ("subprocess", "os.system", "Popen", "_run(", "appcenter_cli"):
        ck(bad not in fn_src,
           "修复逻辑不调用 %s（不重装壳、不动 appcenter 生命周期）" % bad)
    # ⚠️ 「install-fpk / uninstall」只允许出现在**注释**里（说明为何不重装），
    #   不允许出现在可执行代码里 ⇒ 用 AST 判「函数体内无该调用」。
    fn_node = None
    for node in ast.walk(ast.parse(inspect.getsource(dd))):
        if isinstance(node, ast.FunctionDef) and node.name == "_wait_and_fix_open_type":
            fn_node = node
            break
    code_only = []
    if fn_node is not None:
        for node in ast.walk(fn_node):
            if isinstance(node, ast.Call):
                code_only.append(ast.dump(node))
    ck(not any("install" in c or "uninstall" in c for c in code_only),
       "修复逻辑的可执行代码里没有 install/uninstall 调用",
       "%d 个调用" % len(code_only))

    section("H 接入点：发布/升级/自愈三条路径都要刷两侧")
    dd_src = io.open(os.path.join(UI, "docker_desktop.py"), encoding="utf-8").read()
    ck("repair_app_service_type(" in dd_src,
       "docker_desktop 调用了 repair_app_service_type")
    ck(dd_src.count("repair_app_service_type(") >= 2,
       "至少两处调用（兜底修 + 自愈修）",
       "出现 %d 次" % dd_src.count("repair_app_service_type("))
    pu = io.open(os.path.join(ROOT, "cmd", "post_upgrade.sh"), encoding="utf-8").read()
    ck("repair_app_service_type()" in pu,
       "post_upgrade.sh 升级路径也刷 app_service.type")
    de_src = src
    ck("repair_app_service_type(" in de_src,
       "desktop_entry 里发布路径也刷 app_service.type")

    print("\n" + "=" * 60)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("❌ 失败项：")
        for f in FAIL:
            print("   - " + f)
        return 1
    print("✅ app_service.type 权威源回归全绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
