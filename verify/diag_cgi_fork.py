#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断工具：本地路由的 CGI fork 行为追踪器。

★ 为什么有这个工具（v1.2.39 实战沉淀）：
  实机 CPU 风暴排查时，最难的不是「CPU 高」，而是「**谁在 fork、fork 到哪**」。
  本工具提供三种视角：

    视角 1（黑盒）：起隔离服务 + 假 CGI（记录每次 fork）⇒ 数 fork 次数
    视角 2（白盒）：monkey-patch 服务端，插入 `_run_cgi` / `_maybe_api_local` 探针
                    ⇒ 打印每次请求的**归一路径**与**分派结果**
    视角 3（AST）：静态扫描本地路由 handler 是否漏 return True

★ 用法：
    python3 verify/diag_cgi_fork.py            # 跑全部三个视角
    python3 verify/diag_cgi_fork.py --black    # 只跑黑盒
    python3 verify/diag_cgi_fork.py --white    # 只跑白盒
    python3 verify/diag_cgi_fork.py --ast      # 只跑 AST 静态扫描

★ ⚠️ 本工具**不参与全量回归**（文件名以 diag_ 开头，非 probe_ 前缀）。
   它是排查工具，不是断言型探针 —— 判定逻辑在 probe_api_route_normalize.py。

★ ★★ 关键教训（务必记住）：
    ① **只断言「响应 200」是假绿** —— CGI 也能返 200。必须断言「**CGI 没被 fork**」。
    ② 假 CGI 的计数**不能用「读计数文件 +1」** —— 那是**非原子读-改-写**，
       并发 fork 时会丢计数/虚增 ⇒ 探针假象（v1.2.39 真的踩到过：
       「单请求 8 次 fork」的假象）。⇒ 必须用 **O_APPEND 追加一行**。
    ③ 数 fork 次数要**轮询等落盘** —— CGI 是子进程，父进程返回响应时
       子进程可能还没写完日志 ⇒ 立刻数会漏 ⇒ 假绿。
"""
import ast
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
SERVER = os.path.join(ROOT, "app", "ui", "fnstyle_server.py")

# ★ 假 CGI：O_APPEND 追加一行 ⇒ 计数绝对可靠（不用「读-改-写」）
FAKE_CGI = r"""#!/bin/bash
LOG="__LOG__"
printf '%s pid=%s method=%s uri=%s addr=%s\n' \
  "$(date +%s.%N)" "$$" "${REQUEST_METHOD:-}" "${REQUEST_URI:-}" "${REMOTE_ADDR:-}" >> "$LOG"
echo "Content-Type: application/json; charset=utf-8"
echo ""
echo '{"success":true,"from":"fake-cgi"}'
"""

# ★ 白盒 wrapper：monkey-patch 打印归一路径与分派结果
WHITE_WRAPPER = r'''
import os, sys, threading
import importlib.util
spec = importlib.util.spec_from_file_location("fnsrv", os.environ["FNSTYLE_SERVER_SRC"])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

_H = mod.Handler
_n = [0]
_lock = threading.Lock()

_orig_norm = _H._normalize_api_path
def norm(self):
    raw = self.path
    out = _orig_norm(self)
    print("[DIAG] normalize raw=%r -> %r" % (raw, out), flush=True)
    return out
_H._normalize_api_path = norm

_orig_maybe = _H._maybe_api_local
def maybe(self):
    with _lock:
        _n[0] += 1
        i = _n[0]
    try:
        r = _orig_maybe(self)
    except Exception as e:
        print("[DIAG] maybe #%d path=%r RAISED %r" % (i, self.path, e), flush=True)
        raise
    print("[DIAG] maybe #%d path=%r -> %r" % (i, self.path, r), flush=True)
    return r
_H._maybe_api_local = maybe

_orig_cgi = _H._run_cgi
def cgi(self):
    print("[DIAG] run_cgi path=%r" % (self.path,), flush=True)
    return _orig_cgi(self)
_H._run_cgi = cgi

if __name__ == "__main__":
    mod.main()
'''


# ======================================================================
# 通用工具
# ======================================================================
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def http_get(port, path, timeout=15):
    url = "http://127.0.0.1:%d%s" % (port, path)
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.getcode(), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)


def lines(path):
    try:
        with open(path) as f:
            return [l.rstrip("\n") for l in f if l.strip()]
    except Exception:
        return []


def make_env(ui, port, tmp, extra=None):
    env = dict(os.environ)
    env.update({
        "FNSTYLE_UI_DIR": ui,
        "FNSTYLE_PORT": str(port),
        "FNSTYLE_BIND": "127.0.0.1",
        "FNSTYLE_SERVER_LOG": os.path.join(tmp, "server.log"),
        "FNSTYLE_SOCKET": "",
        "FNSTYLE_GATEWAY_PREFIX": "/app/fnstyle",
    })
    env.pop("TRIM_DATA_SHARE_PATHS", None)
    if extra:
        env.update(extra)
    return env


def make_ui(tmp, name="ui"):
    ui = os.path.join(tmp, name)
    os.makedirs(os.path.join(ui, "static"), exist_ok=True)
    log = os.path.join(tmp, "cgi_fork_%s.log" % name)
    open(log, "w").close()
    with open(os.path.join(ui, "index.cgi"), "w") as f:
        f.write(FAKE_CGI.replace("__LOG__", log))
    os.chmod(os.path.join(ui, "index.cgi"), 0o755)
    with open(os.path.join(ui, "index.html"), "w") as f:
        f.write("<html><body>fnstyle</body></html>")
    return ui, log


def wait_up(port, path="/index.html", timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, _ = http_get(port, path, timeout=3)
        if code:
            return True
        time.sleep(0.4)
    return False


# ======================================================================
# 视角 1（黑盒）：数 fork 次数
# ======================================================================
BLACK_PROBES = [
    ("裸路径 /api/cleanup/kinds", "/api/cleanup/kinds"),
    ("带 CGI 前缀", "/cgi/ThirdParty/fnstyle/index.cgi/api/cleanup/kinds"),
    ("带网关前缀", "/app/fnstyle/api/cleanup/kinds"),
    ("尾斜杠", "/api/cleanup/kinds/"),
    ("CGI-only /api/version", "/api/version"),
]


def view_black():
    print("=" * 74)
    print("视角 1（黑盒）：各路径形态的 fork 次数")
    print("=" * 74)
    tmp = tempfile.mkdtemp(prefix="fnstyle_diag_black_")
    ui, log = make_ui(tmp)
    port = free_port()
    proc = subprocess.Popen([sys.executable, SERVER], env=make_env(ui, port, tmp),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        if not wait_up(port):
            print("服务起不来")
            return
        for label, path in BLACK_PROBES:
            b = len(lines(log))
            code, _ = http_get(port, path)
            # ★ 轮询等 fork 落盘（子进程可能还没写完）
            deadline = time.time() + 2.0
            while time.time() < deadline and len(lines(log)) == b:
                time.sleep(0.05)
            a = len(lines(log))
            print("  %-26s HTTP %-4s fork +%d" % (label, code, a - b))
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


# ======================================================================
# 视角 2（白盒）：插桩看分派
# ======================================================================
def view_white():
    print("\n" + "=" * 74)
    print("视角 2（白盒）：归一路径 + 分派结果")
    print("=" * 74)
    tmp = tempfile.mkdtemp(prefix="fnstyle_diag_white_")
    ui, log = make_ui(tmp, "ui2")
    wrap = os.path.join(tmp, "wrapper.py")
    with open(wrap, "w") as f:
        f.write(WHITE_WRAPPER)
    port = free_port()
    env = make_env(ui, port, tmp, {"FNSTYLE_SERVER_SRC": SERVER})
    proc = subprocess.Popen([sys.executable, wrap], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        if not wait_up(port):
            print("服务起不来")
            return
        for label, path in BLACK_PROBES[:3]:
            print("  → 请求 %s" % path)
            http_get(port, path)
        time.sleep(0.5)
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        out = b""
        try:
            out = proc.stdout.read()
        except Exception:
            pass
        for l in out.decode("utf-8", "replace").split("\n"):
            if "[DIAG]" in l:
                print("    " + l.strip())
        shutil.rmtree(tmp, ignore_errors=True)


# ======================================================================
# 视角 3（AST）：静态扫描漏 return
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


def view_ast():
    print("\n" + "=" * 74)
    print("视角 3（AST）：本地路由 handler 是否漏 return True")
    print("=" * 74)
    with open(SERVER, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    dispatched = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_maybe_api_local":
            for n in ast.walk(node):
                if (isinstance(n, ast.Return) and isinstance(n.value, ast.Call)
                        and isinstance(n.value.func, ast.Attribute)
                        and n.value.func.attr.startswith("_handle_")):
                    dispatched.add(n.value.func.attr)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in dispatched:
            if not ends_with_true(node.body[-1]):
                bad.append((node.name, node.lineno))
    print("  被分派的 handler：%d 个" % len(dispatched))
    if bad:
        for name, line in bad:
            print("  ⚠️ %s (line %d) 漏 return" % (name, line))
    else:
        print("  ✅ 全部 handler 都返回真值")


def main():
    args = sys.argv[1:]
    run_all = not args
    if run_all or "--black" in args:
        view_black()
    if run_all or "--white" in args:
        view_white()
    if run_all or "--ast" in args:
        view_ast()


if __name__ == "__main__":
    main()
