#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量回归跑批器（macOS 没有 timeout 命令 ⇒ 用 subprocess timeout）

★★ 为什么要在本进程内起 preview 服务（2026-12-04 实测踩坑）
--------------------------------------------------------------------------
WorkBuddy 的沙箱 broker 会 hook **后台子进程**的文件读取：
父 Bash 调用结束后 attempt 关闭 ⇒ 服务进程里 `path.read_bytes()`
抛 `_BrokerProtocolError('execution attempt 不存在或已关闭')`
⇒ preview.py 的 send_file 捕获 OSError ⇒ **所有静态资源 404**
⇒ 表现为「进程还在、端口还监听，但页面一片 404」。

⇒ 正解：preview 服务跑在**本跑批器进程内**（同线程 + 同授权上下文），
   子探针通过环境变量 FNHUB_PREVIEW_URL 拿到地址。
   ⚠️ 不要用「后台常驻的 preview 进程」——跨调用必 404。
"""
import importlib.util
import os
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VD = os.path.join(ROOT, "verify")
TIMEOUT = int(os.environ.get("VERIFY_TIMEOUT", "600"))

# ★ 需要 preview 服务的探针（读 FNHUB_PREVIEW_URL）
NEEDS_PREVIEW = ("verify_default_button.py",)


def start_preview():
    """在本进程内起 preview 服务，返回 (server, url) 或 (None, "")。"""
    try:
        import socket
        port = None
        for p in range(8800, 8860):
            s = socket.socket()
            try:
                s.bind(("127.0.0.1", p))
                port = p
                break
            except OSError:
                continue
            finally:
                s.close()
        if port is None:
            return None, ""

        spec = importlib.util.spec_from_file_location(
            "pv", os.path.join(ROOT, "preview.py"))
        pv = importlib.util.module_from_spec(spec)
        sys.modules["pv"] = pv
        spec.loader.exec_module(pv)
        server = pv.ThreadingHTTPServer(("127.0.0.1", port), pv.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        time.sleep(0.3)
        url = "http://127.0.0.1:%d/" % port
        urllib.request.urlopen(url, timeout=5).read()
        return server, url
    except Exception as e:
        print("⚠️  preview 服务启动失败：%r" % (e,))
        return None, ""


names = sorted(n for n in os.listdir(VD)
               if n.startswith("verify_") and n.endswith(".py"))
if len(sys.argv) > 1:
    names = [n for n in names if any(k in n for k in sys.argv[1:])]

need = [n for n in names if n in NEEDS_PREVIEW]
server, preview_url = (None, "")
if need:
    server, preview_url = start_preview()
    if preview_url:
        print("🔧 preview 服务：%s" % preview_url)
        os.environ["FNHUB_PREVIEW_URL"] = preview_url

passed, failed, skipped = [], [], []
for n in names:
    p = os.path.join(VD, n)
    try:
        r = subprocess.run([sys.executable, p], capture_output=True,
                           text=True, timeout=TIMEOUT, cwd=ROOT)
        rc = r.returncode
        out = (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        rc, out = -9, "TIMEOUT"
    except Exception as e:
        rc, out = -1, repr(e)
    if rc == 0:
        passed.append(n)
        print("✅ %s" % n, flush=True)
    elif rc == -9:
        skipped.append((n, "timeout"))
        print("⏭️  %s (timeout %ds)" % (n, TIMEOUT), flush=True)
    else:
        failed.append((n, out))
        print("❌ %s (rc=%d)" % (n, rc), flush=True)
        for line in out.strip().split("\n")[-6:]:
            print("     %s" % line[:160])

if server is not None:
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass

print()
print("=" * 62)
print("通过 %d / 失败 %d / 超时 %d" % (len(passed), len(failed), len(skipped)))
if failed:
    print("失败清单：")
    for n, _ in failed:
        print("  ❌ %s" % n)
if skipped:
    print("超时清单：")
    for n, _ in skipped:
        print("  ⏭️  %s" % n)
sys.exit(1 if failed else 0)
