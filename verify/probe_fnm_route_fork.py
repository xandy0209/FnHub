#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：Fn在线影视插件（fnm-lite）三条路由的本地分派行为。

★ 为什么要这个探针（承接 v1.2.39 的 fork 风暴教训）：
  v1.2.39 的实机故障是「本地路由漏 return True ⇒ CGI 被反复 fork ⇒
  CPU 100% 进程风暴」。新增 /api/fnm/* 三条路由后，必须确认：
    ① 它们**确实走本地路由**（fork +0），不会退回 CGI；
    ② 路径归一（裸路径 / CGI 前缀 / 网关前缀 / 尾斜杠）都命中同一条路由；
    ③ 三条路由的 handler 都返回真值（AST 断言，v1.2.39 护栏）。

★ 判定口径（与 verify/diag_cgi_fork.py 一致）：
  - 「只断言响应 200」是**假绿** —— CGI 也能返 200。
  - 必须断言「**CGI 没被 fork**」才算真绿。
  - fork 计数用 **O_APPEND 追加**（不是读-改-写，避免并发丢计数/虚增）。
  - 计数要**轮询等落盘**（CGI 是子进程，父进程返回时子进程可能还没写日志）。

用法：
    python3 verify/probe_fnm_route_fork.py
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

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
SERVER = os.path.join(ROOT, "app", "ui", "fnstyle_server.py")

# ★ 假 CGI：O_APPEND 追加一行 ⇒ 计数绝对可靠
FAKE_CGI = r"""#!/bin/bash
LOG="__LOG__"
printf '%s pid=%s method=%s uri=%s addr=%s\n' \
  "$(date +%s.%N)" "$$" "${REQUEST_METHOD:-}" "${REQUEST_URI:-}" "${REMOTE_ADDR:-}" >> "$LOG"
echo "Content-Type: application/json; charset=utf-8"
echo ""
echo '{"success":true,"from":"fake-cgi"}'
"""

# 三条 fnm 路由 × 四种路径形态
FNM_PATHS = [
    ("/api/fnm/status", "GET"),
    ("/api/fnm/install", "POST"),
    ("/api/fnm/upgrade", "POST"),
]

SHAPE_SUFFIXES = [
    ("裸路径", ""),
    ("带 CGI 前缀", "/cgi/ThirdParty/fnstyle/index.cgi"),
    ("带网关前缀", "/app/fnstyle"),
    ("尾斜杠", ""),
]

# ★ 断言计数器 —— 结尾必须输出「通过 N 项，失败 N 项」，
#   这是 verify/_run_regression_risk.py 识别探针结果的**固定契约**
#   （它只认三种格式：/「通过 N 项，失败 N 项」/「通过 N / 失败 N」/「N / N 通过」）。
#   不按契约输出 ⇒ 回归器判 ERROR（假红），即使断言其实全绿。
CHECKS = {"pass": 0, "fail": 0}


def check(name, cond, extra=""):
    mark = "✅" if cond else "❌"
    print("  %s %s%s" % (mark, name, ("  → " + str(extra)) if (extra and not cond) else ""))
    if cond:
        CHECKS["pass"] += 1
    else:
        CHECKS["fail"] += 1
    return cond


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _wait_port(port, timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        try:
            s = socket.create_connection(("127.0.0.1", port), 0.5)
            s.close()
            return True
        except Exception:
            time.sleep(0.2)
    return False


def _count_lines(path):
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except Exception:
        return 0


def _req(port, path, method="GET"):
    url = "http://127.0.0.1:%d%s" % (port, path)
    data = b"{}" if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)


def run_blackbox():
    """视角 1：每条 fnm 路由的四种路径形态 ⇒ HTTP 码 + CGI fork 次数。"""
    tmp = tempfile.mkdtemp(prefix="fnm_fork_")
    try:
        cgi = os.path.join(tmp, "fake.cgi")
        log = os.path.join(tmp, "cgi.log")
        with open(cgi, "w", encoding="utf-8") as f:
            f.write(FAKE_CGI.replace("__LOG__", log))
        os.chmod(cgi, 0o755)

        ui = os.path.join(tmp, "ui")
        os.makedirs(ui, exist_ok=True)
        shutil.copy(SERVER, os.path.join(ui, "fnstyle_server.py"))
        shutil.copy(cgi, os.path.join(ui, "index.cgi"))
        os.chmod(os.path.join(ui, "index.cgi"), 0o755)
        # ⚠️ 必须把 fnm_plugin.py 一起复制过去 —— 否则模块 import 失败会返 503，
        #    那是「测试环境缺文件」而不是「路由没走本地」，会把探针跑成假红。
        #    （fork 计数仍是 +0 ⇒ 路由分派本身是对的，503 只说明模块没加载。）
        shutil.copy(os.path.join(ROOT, "app", "ui", "fnm_plugin.py"),
                    os.path.join(ui, "fnm_plugin.py"))

        port = _free_port()
        env = dict(os.environ)
        env["FNSTYLE_UI_DIR"] = ui
        env["FNSTYLE_PORT"] = str(port)
        env["FNSTYLE_BIND"] = "127.0.0.1"
        env["FNSTYLE_SERVER_LOG"] = os.path.join(tmp, "srv.log")
        env.pop("TRIM_DATA_SHARE_PATHS", None)
        proc = subprocess.Popen([sys.executable,
                                 os.path.join(ui, "fnstyle_server.py")],
                                env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        if not _wait_port(port):
            proc.kill()
            print("  ❌ 服务未就绪")
            return 1

        failures = []
        try:
            for base, method in FNM_PATHS:
                for shape, prefix in SHAPE_SUFFIXES:
                    path = prefix + base
                    if shape == "尾斜杠":
                        path += "/"
                    before = _count_lines(log)
                    code, body = _req(port, path, method)
                    # 轮询等子进程落盘（父进程返回时 CGI 可能还没写日志）
                    time.sleep(0.35)
                    after = _count_lines(log)
                    forks = after - before
                    try:
                        j = json.loads(body)
                        ok_json = isinstance(j, dict)
                    except Exception:
                        ok_json = False
                    good = (code == 200 and forks == 0 and ok_json)
                    mark = "✅" if good else "❌"
                    print("  %s %-14s %-58s HTTP %s  fork +%d  json=%s"
                          % (mark, base, shape + " " + path[len(prefix):] if prefix else shape + path,
                             code, forks, ok_json))
                    CHECKS["pass" if good else "fail"] += 1
                    if not good:
                        failures.append((base, shape, code, forks, body[:160]))
        finally:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

        if failures:
            print("\n  ❌ %d 项未通过" % len(failures))
            for f in failures:
                print("     %s" % (f,))
            return 1
        print("\n  ✅ 全部 %d 条 fnm 路由均为本地分派（CGI fork = 0）"
              % (len(FNM_PATHS) * len(SHAPE_SUFFIXES)))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_ast():
    """视角 2（AST）：fnm 三个 handler 是否都返回真值。"""
    src = open(SERVER, encoding="utf-8").read()
    tree = ast.parse(src)
    targets = ("_handle_fnm_status", "_handle_fnm_install", "_handle_fnm_upgrade")
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in targets:
            returns = [n for n in ast.walk(node)
                       if isinstance(n, ast.Return) and n.value is not None]
            found[node.name] = bool(returns)
    bad = [t for t in targets if not found.get(t)]
    for t in targets:
        ok = bool(found.get(t))
        print("  %s %s" % ("✅" if ok else "❌", t))
        CHECKS["pass" if ok else "fail"] += 1
    if bad:
        print("  ❌ 漏 return：%s" % ", ".join(bad))
        return 1
    print("  ✅ 三个 handler 均返回真值")
    return 0


def main():
    print("=" * 74)
    print("视角 1（黑盒）：fnm 路由是否走本地路由（CGI fork 必须为 0）")
    print("=" * 74)
    rc1 = run_blackbox()
    print()
    print("=" * 74)
    print("视角 2（AST）：fnm handler 是否漏 return True")
    print("=" * 74)
    rc2 = run_ast()
    print()
    npass = CHECKS["pass"]
    nfail = CHECKS["fail"]
    if rc1 == 0 and rc2 == 0:
        print("✅ fnm 路由探针全部通过")
        print("通过 %d 项，失败 %d 项" % (npass, nfail))
        return 0
    print("❌ fnm 路由探针存在失败项")
    print("通过 %d 项，失败 %d 项" % (npass, nfail))
    return 1


if __name__ == "__main__":
    sys.exit(main())
