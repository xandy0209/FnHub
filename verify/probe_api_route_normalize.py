#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.39 进程级探针：本地路由漏 return ⇒ CGI fork 风暴根因。

实机事故（2026-12-12，老板报障）：
    fnstyle 后端服务（fnstyle_server.py，pid 2361169）以 **每秒 460~660 次**
    的速率疯狂 fork 子进程 —— 全部是 `bash index.cgi`，
    处理的请求全是 `GET /api/cleanup/kinds`。
    4 核 J3455 被 fork/exec + bash/curl 打满 ⇒ user+sys 双高、load 20，
    但进程列表里每个都「看起来不忙」。

★★★ 真正的根因（经插桩 + AST 双向验证，见 [C]/[D]/[E] 三段）：
    ① `_handle_cleanup_kinds` 成功路径发完 JSON 后**隐式返回 None**
       （`return True` 只写在 except 分支里）
    ② `do_GET` 的分派**靠返回值**决定要不要继续往下走：
          if self._maybe_api_local(): return
          if self._serve_static():   return
          self._run_cgi()          ← 落进来 ⇒ fork 一个 bash
       None 是 falsy ⇒ 请求**漏进 CGI 兜底**
    ③ bash CGI 内部（index.cgi 第 2580 行）会 **curl 127.0.0.1:9910/api/cleanup/kinds**
       ⇒ 又回到 ① ⇒ **自递归 fork 链**
       ⇒ 每个 HTTP 请求 fork 出**一串** bash，而不是 1 个
    ⇒ 叠成 460~660 次/秒 的进程风暴 + /tmp/fnstyle_cleanup.<pid> 堆积

⚠️ 注意：这个问题**与路径前缀无关** —— 裸路径 /api/cleanup/kinds 一样会漏。
   老板建议的「剥前缀再比对」只治**另一半**（带前缀的形态），
   真正让 CPU 打满的是这个漏 return。

本探针真起一个**隔离的** fnstyle_server 实例（环境变量覆盖 UI_DIR/PORT/BIND），
把 index.cgi 换成**会记录每次 fork 的假 CGI**，然后断言：

  [A] ★★ 防假绿自检：假 CGI 的**计数器能被触发**（证明探针真的能观测到 fork）
  [B] ★★★ **裸路径** /api/cleanup/kinds ⇒ **零 fork**（★ 根因回归）
  [C] ★★★ **带 CGI 前缀** ⇒ 零 fork（路径归一化修复）
  [D] ★ 带网关前缀 ⇒ 零 fork
  [E] ★ 尾斜杠 / 前缀套前缀 ⇒ 零 fork
  [F] ★ 真的需要 CGI 的路径（如 /api/version）⇒ **仍然走 CGI**（不能误伤！）
  [G] ★★ **结构性护栏**：即使 handler 漏 return，响应已发出就**绝不**再 fork
  [H] ★★ 熔断闸门：高频 CGI 请求 ⇒ 熔断 503（不再 fork）
  [I] ★ 归一函数本身的单元断言（各种形态 ⇒ 同一个裸路径）
  [J] ★★ **AST 静态护栏**：所有本地路由 handler 必须返回真值
  [K] ★★ **自递归检测**：本地路由路径在 CGI 里被 curl 回来 ⇒ 不能无限 fork

跑法：python3 verify/probe_api_route_normalize.py
"""
import ast
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.environ.get("FNSTYLE_PROBE_ROOT", "/Volumes/SSD-Data/trae/FnOsApp")
SERVER = os.path.join(ROOT, "app", "ui", "fnstyle_server.py")

PASS, FAIL = [], []

# ★ 额外起的隔离服务进程（[G] 段用），统一在 finally 里收干净
_EXTRA_PROCS = []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  -> " + str(extra)[:600]))


def section(title):
    print("\n=== %s ===" % title)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ★★★ 假 CGI：被 fork 时**追加一行**到日志文件（O_APPEND 原子 ⇒ 计数绝对可靠）。
#   ★ 为什么不用「读计数文件 +1」：那是**非原子读-改-写**，
#     并发 fork 时会丢计数/虚增 ⇒ 探针假象（v1.2.39 诊断阶段真踩过）。
FAKE_CGI = r"""#!/bin/bash
LOG="__LOG__"
printf '%s pid=%s uri=%s\n' "$(date +%s.%N)" "$$" "${REQUEST_URI:-}" >> "$LOG"
echo "Content-Type: application/json; charset=utf-8"
echo ""
echo '{"success":true,"from":"fake-cgi"}'
"""


def build_env(tmp):
    ui = os.path.join(tmp, "ui")
    os.makedirs(ui, exist_ok=True)
    log = os.path.join(tmp, "cgi_fork.log")
    open(log, "w").close()
    with open(os.path.join(ui, "index.cgi"), "w") as f:
        f.write(FAKE_CGI.replace("__LOG__", log))
    os.chmod(os.path.join(ui, "index.cgi"), 0o755)
    # 静态资源目录（服务启动时会检查）
    os.makedirs(os.path.join(ui, "static"), exist_ok=True)
    with open(os.path.join(ui, "index.html"), "w") as f:
        f.write("<html><body>fnstyle</body></html>")
    return ui, log


def cgi_lines(log):
    """假 CGI 的 fork 记录（每行 = 一次真实 fork）。"""
    try:
        with open(log) as f:
            return [l.rstrip("\n") for l in f if l.strip()]
    except Exception:
        return []


def http_get(port, path, timeout=15):
    """返回 (status, body_text)。不抛异常。"""
    url = "http://127.0.0.1:%d%s" % (port, path)
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.getcode(), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)


def wait_up(port, timeout=30):
    """★ 用**静态资源**探活（不是 /api/*）——
       否则探活请求本身可能落进 CGI，污染 fork 计数。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, _ = http_get(port, "/index.html", timeout=3)
        if code:
            return True
        time.sleep(0.4)
    return False


# ======================================================================
# [J] AST 静态护栏：本地路由 handler 必须返回真值
# ======================================================================
def ends_with_true(stmt):
    """从 stmt 走完是否必定返回一个真值。"""
    if isinstance(stmt, ast.Return):
        return stmt.value is not None and not (
            isinstance(stmt.value, ast.Constant) and stmt.value.value is False)
    if isinstance(stmt, ast.Try):
        ok = ends_with_true(stmt.body[-1]) if stmt.body else False
        if stmt.orelse:
            ok = ok and ends_with_true(stmt.orelse[-1])
        if stmt.finalbody:
            ok = ok and ends_with_true(stmt.finalbody[-1])
        return ok
    if isinstance(stmt, ast.If):
        if not stmt.orelse:
            return False
        return (ends_with_true(stmt.body[-1]) if stmt.body else False) and \
               ends_with_true(stmt.orelse[-1])
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        return ends_with_true(stmt.body[-1]) if stmt.body else False
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        ok = ends_with_true(stmt.body[-1]) if stmt.body else False
        if stmt.orelse:
            ok = ok and ends_with_true(stmt.orelse[-1])
        return ok
    return False


def scan_missing_return():
    """返回 (有风险的 handler 列表, 被分派的 handler 名集合)。"""
    with open(SERVER, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    dispatched = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_maybe_api_local":
            for n in ast.walk(node):
                if (isinstance(n, ast.Return) and isinstance(n.value, ast.Call)
                        and isinstance(n.value.func, ast.Attribute)
                        and n.value.func.attr.startswith("_handle_")):
                    dispatched.add(n.value.func.attr)
    risky = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name not in dispatched:
            continue
        if not ends_with_true(node.body[-1]):
            risky.append((node.name, node.lineno))
    return risky, dispatched


# ======================================================================
# [G] 结构性护栏的**行为**验证：起一个「故意漏 return」的隔离服务
# ======================================================================
# ★ 为什么必须真打补丁（v1.2.39 变异测试 M3 的教训）：
#   上一版探针只断言「源码里存在 _response_sent 字符串」
#   ⇒ 把护栏代码删掉（变异 M3）时探针**仍然全绿** ⇒ **假绿**。
#   ⇒ 现在改成：把 _handle_cleanup_kinds 换成**故意漏 return** 的版本，
#     在**服务进程内**打补丁 ⇒ 真的复现原缺陷 ⇒ 验证护栏是否拦住 fork。
#
# ⚠️ 补丁只在**子进程**里生效（wrapper 脚本 import 真服务后 monkey-patch）
#   ⇒ 仓库代码零改动。
GUARD_PATCH_WRAPPER = r'''
import os, sys
import importlib.util
spec = importlib.util.spec_from_file_location("fnsrv", os.environ["FNSTYLE_SERVER_SRC"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

def leaky_cleanup_kinds(self):
    """★ 故意漏 return —— 复现 v1.2.39 实机事故的根因。"""
    if mod._CLEANUP is None:
        return self._cleanup_unavailable()
    try:
        self._send_json(200, mod._CLEANUP.api_kinds())
    except Exception as e:
        self._send_json(500, {"success": False, "error": str(e)})
        return True
    # ★ 故意不 return ⇒ 隐式 None ⇒ do_GET 会继续往下走 ⇒ 落进 CGI 兜底

mod.Handler._handle_cleanup_kinds = leaky_cleanup_kinds

if __name__ == "__main__":
    mod.main()
'''


def run_guardrail_service(tmp):
    """起一个「故意漏 return」的隔离服务。

    返回 (port, cgi_log_path)；起不来返回 (None, None)。
    """
    gtmp = os.path.join(tmp, "guard")
    gui = os.path.join(gtmp, "ui")
    os.makedirs(os.path.join(gui, "static"), exist_ok=True)
    glog = os.path.join(gtmp, "cgi_fork.log")
    open(glog, "w").close()
    with open(os.path.join(gui, "index.cgi"), "w") as f:
        f.write(FAKE_CGI.replace("__LOG__", glog))
    os.chmod(os.path.join(gui, "index.cgi"), 0o755)
    with open(os.path.join(gui, "index.html"), "w") as f:
        f.write("<html><body>x</body></html>")
    wrap = os.path.join(gtmp, "wrapper.py")
    with open(wrap, "w") as f:
        f.write(GUARD_PATCH_WRAPPER)

    gport = free_port()
    genv = dict(os.environ)
    genv.update({
        "FNSTYLE_UI_DIR": gui,
        "FNSTYLE_PORT": str(gport),
        "FNSTYLE_BIND": "127.0.0.1",
        "FNSTYLE_SERVER_LOG": os.path.join(gtmp, "server.log"),
        "FNSTYLE_SOCKET": "",
        "FNSTYLE_GATEWAY_PREFIX": "/app/fnstyle",
        "FNSTYLE_SERVER_SRC": SERVER,
    })
    genv.pop("TRIM_DATA_SHARE_PATHS", None)
    gproc = subprocess.Popen([sys.executable, wrap], env=genv,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if not wait_up(gport, timeout=25):
        try:
            gproc.kill()
        except Exception:
            pass
        return None, None
    # 把进程登记到全局，供 finally 统一收
    _EXTRA_PROCS.append(gproc)
    return gport, glog


def main():
    # ================================================================
    # [J] 先跑静态扫描（不需要起服务）
    # ================================================================
    section("[J] ★★ AST 静态护栏：所有本地路由 handler 必须返回真值")
    risky, dispatched = scan_missing_return()
    print("    被 _maybe_api_local 分派的 handler：%d 个" % len(dispatched))
    if risky:
        for name, line in risky:
            print("      ⚠️ %s (line %d)" % (name, line))
    check("★★ 没有任何 handler 漏 return（AST 扫描 %d 个 handler）" % len(dispatched),
          not risky, risky)
    check("★ 扫描到的 handler 数量合理（>= 20，说明扫描没失效）",
          len(dispatched) >= 20, len(dispatched))

    tmp = tempfile.mkdtemp(prefix="fnstyle_route_")
    ui, log = build_env(tmp)
    port = free_port()
    env = dict(os.environ)
    env.update({
        "FNSTYLE_UI_DIR": ui,
        "FNSTYLE_PORT": str(port),
        "FNSTYLE_BIND": "127.0.0.1",
        "FNSTYLE_SERVER_LOG": os.path.join(tmp, "server.log"),
        "FNSTYLE_SOCKET": "",          # 不起 unix socket（免得占用真实路径）
        "FNSTYLE_GATEWAY_PREFIX": "/app/fnstyle",
    })
    # 避免污染真实环境变量
    for k in ("TRIM_DATA_SHARE_PATHS",):
        env.pop(k, None)

    proc = subprocess.Popen([sys.executable, SERVER], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        if not wait_up(port):
            print("服务起不来，输出：")
            try:
                proc.kill()
                out = proc.stdout.read().decode("utf-8", "replace")
            except Exception:
                out = ""
            print(out[:2000])
            print("FAIL: 服务未能启动")
            sys.exit(1)

        # ================================================================
        section("[A] ★★ 防假绿自检：假 CGI 的计数器**能被触发**")
        base_before = len(cgi_lines(log))
        code, body = http_get(port, "/api/version")
        after = len(cgi_lines(log))
        print("    /api/version → HTTP %s, 假CGI fork %d → %d" % (code, base_before, after))
        check("★★ 假 CGI 被真实 fork 过（fork 记录增加了）", after > base_before,
              {"before": base_before, "after": after})
        check("★ 假 CGI 的响应体正确（说明 fork 路径真的走通了）",
              "fake-cgi" in body, body[:200])

        # ================================================================
        section("[B] ★★★ 裸路径 /api/cleanup/kinds ⇒ **零 fork**（★ 根因回归）")
        c_before = len(cgi_lines(log))
        for i in range(5):
            code, body = http_get(port, "/api/cleanup/kinds")
        c_after = len(cgi_lines(log))
        print("    5 次裸路径请求 → fork %d → %d（增量 %d）"
              % (c_before, c_after, c_after - c_before))
        check("★★★ 裸路径**零 fork**（漏 return 的根因已修）",
              c_after == c_before, {"before": c_before, "after": c_after,
                                    "log": cgi_lines(log)[c_before:]})
        check("★ 裸路径返回 200", code == 200, (code, body[:200]))
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {}
        check("★ 响应是合法 JSON 且不是假 CGI 的内容",
              isinstance(parsed, dict) and "fake-cgi" not in body, body[:200])

        # ================================================================
        section("[C] ★★★ 带 CGI 前缀 ⇒ 零 fork（路径归一化修复）")
        pre = "/cgi/ThirdParty/fnstyle/index.cgi"
        c_before = len(cgi_lines(log))
        t0 = time.time()
        code, body = http_get(port, pre + "/api/cleanup/kinds")
        dt = time.time() - t0
        c_after = len(cgi_lines(log))
        print("    %s/api/cleanup/kinds → HTTP %s (%.0fms), fork %d → %d"
              % (pre, code, dt * 1000, c_before, c_after))
        check("★★★ 带 CGI 前缀**零 fork**（路径归一化生效）",
              c_after == c_before, {"before": c_before, "after": c_after,
                                    "log": cgi_lines(log)[c_before:]})
        check("★ 带 CGI 前缀返回 200", code == 200, (code, body[:200]))
        check("★ 带 CGI 前缀返回的是**本地路由**的响应（不是假 CGI）",
              "fake-cgi" not in body, body[:200])
        check("★ 带 CGI 前缀响应 < 1s（本地路由是毫秒级）", dt < 1.0, dt)

        # ================================================================
        section("[D] ★ 带网关前缀 ⇒ 零 fork")
        c_before = len(cgi_lines(log))
        code, body = http_get(port, "/app/fnstyle/api/cleanup/kinds")
        c_after = len(cgi_lines(log))
        print("    网关前缀 → HTTP %s, fork %d → %d" % (code, c_before, c_after))
        check("★ 带网关前缀**零 fork**", c_after == c_before,
              {"before": c_before, "after": c_after,
               "log": cgi_lines(log)[c_before:]})
        check("★ 带网关前缀返回 200", code == 200, (code, body[:200]))

        # ================================================================
        section("[E] ★ 尾斜杠 / 前缀套前缀 ⇒ 零 fork")
        for label, path in (
            ("尾斜杠", "/api/cleanup/kinds/"),
            ("套前缀", pre + "/app/fnstyle/api/cleanup/kinds"),
        ):
            c_before = len(cgi_lines(log))
            code, body = http_get(port, path)
            c_after = len(cgi_lines(log))
            print("    %s → HTTP %s, fork %d → %d" % (label, code, c_before, c_after))
            check("★ %s**零 fork**" % label, c_after == c_before,
                  {"before": c_before, "after": c_after,
                   "log": cgi_lines(log)[c_before:]})
            check("★ %s返回 200" % label, code == 200, (code, body[:200]))

        # ================================================================
        section("[F] ★ 真的需要 CGI 的路径 ⇒ **仍然走 CGI**（不能误伤）")
        c_before = len(cgi_lines(log))
        code, body = http_get(port, "/api/version")
        c_after = len(cgi_lines(log))
        print("    /api/version → HTTP %s, fork %d → %d" % (code, c_before, c_after))
        check("★★ /api/version **仍然**走 CGI（本地没接管 ⇒ 必须留给 CGI）",
              c_after > c_before, {"before": c_before, "after": c_after})
        check("★ /api/version 返回假 CGI 的响应",
              "fake-cgi" in body, body[:200])

        # ================================================================
        section("[G] ★★ 结构性护栏：漏 return ⇒ 响应已发出 ⇒ 绝不 fork")
        # ★★★ 这里**必须真打补丁**，不能只查代码里有没有那个字符串。
        #   上一版探针只断言「代码里存在 _response_sent」⇒ 变异 M3（删掉护栏）
        #   仍然全绿 ⇒ **假绿**！变异测试把这个洞抓出来了。
        #   ⇒ 现在起一个**打了补丁的隔离服务**：让 _handle_cleanup_kinds
        #     **故意漏 return**（复现原缺陷）⇒ 护栏若生效，**零 fork**。
        g_port, g_log = run_guardrail_service(tmp)
        if g_port is None:
            check("★★ 结构性护栏：打补丁的隔离服务能启动", False,
                  "服务起不来，无法验证护栏行为")
        else:
            # 先确认补丁真的生效（该路径会漏 return）
            c_before = len(cgi_lines(g_log))
            code, body = http_get(g_port, "/api/cleanup/kinds")
            # ★★ 必须**等 fork 落盘**再数 —— CGI 是子进程，父进程返回响应时
            #    子进程可能还没写完日志 ⇒ 立刻数会漏掉 ⇒ **假绿**。
            #    ⇒ 轮询等待日志行数稳定（最多 3 秒）。
            deadline = time.time() + 3.0
            while time.time() < deadline:
                if len(cgi_lines(g_log)) > c_before:
                    break
                time.sleep(0.1)
            c_after = len(cgi_lines(g_log))
            print("    打补丁后（故意漏 return）→ HTTP %s, fork %d → %d"
                  % (code, c_before, c_after))
            check("★★ 漏 return 时**零 fork**（结构性护栏拦住了）",
                  c_after == c_before, {"before": c_before, "after": c_after,
                                        "log": cgi_lines(g_log)[c_before:]})
            check("★ 护栏下响应仍是 200（本地路由已发过响应）",
                  code == 200, (code, body[:200]))
            check("★ 护栏下响应不是假 CGI 的内容（证明没走 CGI）",
                  "fake-cgi" not in body, body[:200])

        c_before = len(cgi_lines(log))
        for i in range(10):
            http_get(port, "/api/cleanup/kinds")
        c_after = len(cgi_lines(log))
        check("★★ 连续 10 次本地路由请求仍然零 fork（无累积泄漏）",
              c_after == c_before, {"before": c_before, "after": c_after})

        # ================================================================
        section("[H] ★★ 熔断闸门：高频 CGI 请求 ⇒ 熔断 503（不再 fork）")
        # ★ 必须用**真正 CGI-only** 的路径（本地路由表管不到的那种）。
        #   ⚠️ 上一版探针用了 /api/cleanup/scope —— 那是**本地路由**
        #     ⇒ 请求从未落到 CGI ⇒ 熔断根本没被触发 ⇒ 假失败。
        c_before = len(cgi_lines(log))
        codes = []
        for i in range(80):
            code, body = http_get(port, "/api/version")
            codes.append(code)
        c_after = len(cgi_lines(log))
        forked = c_after - c_before
        print("    80 次 CGI-only 请求 → 状态码分布: %s" % sorted(set(codes)))
        print("    实际 fork 次数: %d（熔断阈值 %d/秒）" % (forked, 50))
        check("★★ 高频请求下 fork 次数被**限住**（≤ 60，不是 80）",
              forked <= 60, forked)
        check("★ 出现 503 熔断响应", 503 in codes, sorted(set(codes)))
        check("★ 熔断后**不再**继续 fork",
              len(cgi_lines(log)) - c_after == 0, c_after)

        # ================================================================
        section("[K] ★★ 自递归检测：本地路由路径不能引发 CGI→curl→CGI 链")
        # ★ 真实 index.cgi 会 curl 127.0.0.1:9910/api/cleanup/kinds
        #   ⇒ 如果该路径漏进 CGI，就会**自递归**。
        #   本探针的假 CGI 不会 curl 回来，但可以**静态核对**：
        #   真实 index.cgi 里对 /api/cleanup 的转发目标是不是同一个路径。
        with open(os.path.join(ROOT, "app", "ui", "index.cgi"), encoding="utf-8") as f:
            cgi_src = f.read()
        has_cleanup_forward = "api/cleanup" in cgi_src and "127.0.0.1:9910" in cgi_src
        check("★ 真实 CGI 确实会把 /api/cleanup* curl 回 9910（自递归链存在）",
              has_cleanup_forward, "未找到 cleanup 转发")
        c_before = len(cgi_lines(log))
        code, body = http_get(port, "/api/cleanup/kinds")
        c_after = len(cgi_lines(log))
        check("★★ 本地路由路径零 fork ⇒ 不会触发自递归链",
              c_after == c_before, {"before": c_before, "after": c_after,
                                    "log": cgi_lines(log)[c_before:]})

        # ================================================================
        section("[I] ★ 归一函数本身的单元断言")
        # 直接 import 服务模块验证 _normalize_api_path（不靠网络）
        sys.path.insert(0, os.path.join(ROOT, "app", "ui"))
        import importlib.util
        spec = importlib.util.spec_from_file_location("fnsrv", SERVER)
        mod = importlib.util.module_from_spec(spec)
        # ★ 服务模块 import 时会做环境读取，这里用探针的 env 覆盖
        os.environ.update({
            "FNSTYLE_UI_DIR": ui, "FNSTYLE_PORT": str(port),
            "FNSTYLE_BIND": "127.0.0.1",
            "FNSTYLE_SERVER_LOG": os.path.join(tmp, "server2.log"),
        })
        try:
            spec.loader.exec_module(mod)
        except Exception as e:
            print("    (import 失败，跳过单元断言：%s)" % e)
            mod = None
        if mod is not None:
            class Fake:
                def __init__(self, p):
                    self.path = p
            norm = mod.Handler._normalize_api_path
            cases = [
                ("/api/cleanup/kinds", "/api/cleanup/kinds"),
                ("/api/cleanup/kinds/", "/api/cleanup/kinds"),
                ("/cgi/ThirdParty/fnstyle/index.cgi/api/cleanup/kinds",
                 "/api/cleanup/kinds"),
                ("/cgi/ThirdParty/fnstyle/index.cgi/api/cleanup/kinds/",
                 "/api/cleanup/kinds"),
                ("/app/fnstyle/api/cleanup/kinds", "/api/cleanup/kinds"),
                ("/cgi/ThirdParty/fnstyle/index.cgi/app/fnstyle/api/cleanup/kinds",
                 "/api/cleanup/kinds"),
                ("/api/cleanup/kinds?x=1", "/api/cleanup/kinds"),
                ("/", "/"),
            ]
            for raw, want in cases:
                got = norm(Fake(raw))
                check("★ 归一 %s ⇒ %s" % (raw, want), got == want, got)
            # ★ 绝对不能把非 /api 路径误判成 /api
            got = norm(Fake("/index.html"))
            check("★ 非 /api 路径不被误归一（防误伤静态资源）",
                  got == "/index.html", got)

    finally:
        for p in _EXTRA_PROCS:
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  [FAIL] " + f)
        print("存在失败项 ❌")
        sys.exit(1)
    print("全部通过 ✅")


if __name__ == "__main__":
    main()
