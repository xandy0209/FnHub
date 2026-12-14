#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.20 专项回归：承载页在【顶层文档】形态下是否真的「以新的浏览器页面打开」。

★★★ 老板 2026-12-08 拍板
--------------------------------------------------------------------------
  「docker 应用发布桌面后，在外网时直接使用配置的外网 url 以新的浏览器页面打开，
    在内网时直接使用内网地址以新的浏览器页面打开。
    其他的多余逻辑操作（代码）都删除，保障应用的轻量化和整洁。」

★ 新标签页的语义来源（本文件的核心认知）
--------------------------------------------------------------------------
  fnOS 桌面在 entry.open_type=url 时执行的是
      window.open(承载页, '_blank', 'noopener')
  ⇒ 承载页**自己就在一个新标签页/新窗口**里
  ⇒ 承载页只需 `location.replace(目标)` 把自己这个标签页换成目标
  ⇒ fnOS 桌面那个标签页完全不受影响（绝不碰 window.top.location，
     v1.2.13 曾因 window.top.location.replace 把整个桌面顶掉）
  ⚠️ 承载页内部**不能**再 window.open：自动执行时无用户手势 ⇒ 被弹窗拦截 ⇒ 返回 null。
     （实测：无头 Chrome 下 window.open(url,'_blank') 返回 null；
       真实用户点击 <a target="_blank"> 才开得出新 target）

★ 为什么必须用 CDP，不能只用 --dump-dom
--------------------------------------------------------------------------
  `--dump-dom` 的快照**抢在跳转后的目标页渲染完成之前**
  ⇒ 顶层 DOM 是个 40 字节空壳（实测）
  ⇒ ⇒ **无法证明「目标页真的渲染出来了」**
  ⇒ 而「承载页元素消失」只能证明「承载页卸载了」，
     不能区分「跳到了目标页」与「跳到了错误页」。

  ★ CDP 能在跳转**之后**取到：
    - 真实的 location.href（最终 URL）
    - 渲染完成的 DOM（能看到目标页的 marker）
    - 页面标题
  ⇒ 这才是「以新的浏览器页面打开」的**决定性证据**。

★ 判据（三条同时成立才算通过）
--------------------------------------------------------------------------
  ① 最终 URL 是**目标应用**的 URL（不是承载页 URL）
  ② 渲染后的 DOM 含目标应用的 marker（EXT_TARGET_LOADED）
  ③ DOM 里**没有**承载页自己的元素（#msg / #msgText）
     ⇒ 顶部没有那条黑色工具条（老板的原话）

★ 本模块同时是 CDP 客户端的**公共实现**（verify_shell_minimal.py 依赖这里的
  CDP / WS / free_port）⇒ 别删这三个符号。

★ 为什么全程用本地 HTTP server，不用真外网 URL
--------------------------------------------------------------------------
  探针若依赖外网 ⇒ Chrome 被沙箱代理挂起 ⇒ DOM 为空
  ⇒ 既「假红」，更「假绿」（否定断言在 DOM 空时恒真）。
  ⇒ 全部用本地 server 提供页面，行为等价但可离线复现。
"""

import http.server
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)
sys.path.insert(0, os.path.join(ROOT, "verify"))

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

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
# 极简 CDP 客户端（websocket 走标准库手搓，避免额外依赖）
# ---------------------------------------------------------------------------
class WS(object):
    """够用的 websocket 客户端：只做文本帧的 send/recv。"""

    def __init__(self, url):
        import base64
        m = re.match(r"ws://([^:/]+):(\d+)(/.*)$", url)
        if not m:
            raise RuntimeError("bad ws url: %r" % url)
        host, port, path = m.group(1), int(m.group(2)), m.group(3)
        self.sock = socket.create_connection((host, port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key))
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("ws handshake closed")
            buf += chunk
        if b"101" not in buf.split(b"\r\n")[0]:
            raise RuntimeError("ws handshake failed: %r" % buf[:200])
        self._raw = buf.split(b"\r\n\r\n", 1)[1]

    def _recv_exact(self, n):
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise RuntimeError("ws closed")
            data += chunk
        return data

    def send(self, text):
        payload = text.encode("utf-8")
        header = bytearray([0x81])
        n = len(payload)
        mask = os.urandom(4)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += n.to_bytes(2, "big")
        else:
            header.append(0x80 | 127)
            header += n.to_bytes(8, "big")
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv(self):
        while True:
            b0, b1 = self._recv_exact(2)
            opcode = b0 & 0x0F
            ln = b1 & 0x7F
            if ln == 126:
                ln = int.from_bytes(self._recv_exact(2), "big")
            elif ln == 127:
                ln = int.from_bytes(self._recv_exact(8), "big")
            if b1 & 0x80:
                mask = self._recv_exact(4)
                data = self._recv_exact(ln)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            else:
                data = self._recv_exact(ln)
            if opcode == 0x1:
                return data.decode("utf-8", "replace")
            # ping/pong/close 忽略

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class CDP(object):
    def __init__(self, ws_url):
        self.ws = WS(ws_url)
        self._id = 0

    def cmd(self, method, params=None, timeout=25):
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method,
                                 "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = self.ws.recv()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("%s: %s" % (method, msg["error"]))
                return msg.get("result", {})
        raise RuntimeError("%s timeout" % method)

    def close(self):
        self.ws.close()


def free_port():
    s = socket.socket()
    s.bind(("0.0.0.0", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ---------------------------------------------------------------------------
# 页面素材
# ---------------------------------------------------------------------------
PROBE_TARGET_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'></head>"
    "<body style='margin:0;font:14px sans-serif'>"
    "<span id='marker'>EXT_TARGET_LOADED</span></body></html>"
)

DESKTOP_HTML = """<!doctype html><html><head><meta charset="utf-8"></head>
<body style="margin:0;background:#123">
<span id="deskmarker">DESKTOP_ALIVE</span>
<div id="win" style="position:fixed;inset:40px;border:2px solid #fff">
<iframe id="appframe" src="/shell" style="width:100%;height:100%;border:0"></iframe>
</div>
</body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    shell_html = ""

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/shell":
            self._send(200, self.shell_html)
        elif p == "/target":
            self._send(200, PROBE_TARGET_HTML)
        elif p == "/desktop":
            self._send(200, DESKTOP_HTML)
        else:
            self._send(404, "nf")


def build_shell_html(port, ext_url, lan_hosts):
    """用**真实的** SHELL_HTML（别手抄一份）。"""
    import docker_desktop as dd
    return dd.SHELL_HTML.format(
        title="probe",
        target=ext_url,
        appname="fnhub-dk-probe",
        target_js=json.dumps(ext_url),
        title_js=json.dumps("probe"),
        port_js=json.dumps(int(port)),
        lan_hosts_js=json.dumps(list(lan_hosts or [])),
    )


def serve_with_ported_target(host="ext.example.com"):
    """起 server 并返回 (httpd, port, ext_url)。

    ★★ 关键：ext_url **必须显式带端口** ——
      Chrome resolver 规则若写 `MAP <host> 127.0.0.1`（**不带端口**）
      ⇒ 域名默认解析到 **80** ⇒ 目标页若不带端口 ⇒ 连接被拒
      ⇒ Chrome 显示 `chrome-error://chromewebdata/` ⇒ 探针假红（环境错，不是代码错）。
    """
    port = free_port()
    ext_url = "http://%s:%d/target" % (host, port)
    shell = build_shell_html(5244, ext_url, ["nas.local"])

    class H(Handler):
        shell_html = shell

    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port, ext_url


def chrome_with_cdp(url, resolver=None, wait=4.0, port=None):
    """启动带 CDP 的无头 Chrome，返回 (proc, cdp, cleanup)。"""
    port = port or free_port()
    prof = "/tmp/_v1220_window_prof"
    subprocess.run(["rm", "-rf", prof], check=False)
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
    # ⚠️⚠️ 必须加 --no-proxy-server（v1.2.22 实测定案）：
    #   本机配了系统代理 ⇒ Chrome 对**非 .local** 的假域名走代理通道 ⇒
    #   --host-resolver-rules 的 MAP 规则被绕过 ⇒ 页面落 chrome-error://
    #   ⇒ 探针**假红**（不是被测代码的错）。
    #   实测：ext.example.com 在加此参数前 100% 打不开，加后立即命中。
    #   （⚠️ 旧注释「MAP 不能带端口」是**错判** —— 实测带端口同样有效。）
    "--no-proxy-server",
           "--user-data-dir=%s" % prof,
           "--remote-debugging-port=%d" % port]
    if resolver:
        cmd.append("--host-resolver-rules=%s" % resolver)
    cmd.append(url)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    cdp = None
    try:
        deadline = time.time() + 20
        tabs = []
        while time.time() < deadline:
            try:
                raw = urllib.request.urlopen(
                    "http://127.0.0.1:%d/json" % port, timeout=3).read()
                tabs = json.loads(raw)
                if tabs:
                    break
            except Exception:
                pass
            time.sleep(0.4)
        pages = [t for t in tabs if t.get("type") == "page"]
        if not pages:
            raise RuntimeError("CDP 没拿到 page target")
        cdp = CDP(pages[0]["webSocketDebuggerUrl"])
        time.sleep(wait)
    except Exception:
        if cdp:
            cdp.close()
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()
        raise
    return proc, cdp


def stop(proc, cdp):
    try:
        if cdp:
            cdp.close()
    except Exception:
        pass
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def cdp_eval(cdp, expr, timeout=20):
    """⚠️ CDP.cmd() 已剥掉外层 {"id":..,"result":{..}}，
       返回的就是 Runtime.evaluate 的 result 对象：
         {"result": {"type":"string","value":"..."}}
       ⇒ 这里只能再剥**一层** result，多剥会拿到 None。
    """
    r = cdp.cmd("Runtime.evaluate",
                {"expression": expr, "returnByValue": True,
                 "awaitPromise": True}, timeout=timeout)
    inner = (r or {}).get("result") or {}
    if inner.get("subtype") == "error":
        return None
    return inner.get("value")


# ---------------------------------------------------------------------------
# E 段：顶层 + 外网 ⇒ 最终 URL 是目标应用、DOM 有目标 marker、没有黑条
# ---------------------------------------------------------------------------
def case_top_to_target(host="ext.example.com", tag="E"):
    section("%s 顶层文档 + 外网 ⇒ 以新的浏览器页面打开（跳到目标本体）" % tag)
    httpd, port, ext_url = serve_with_ported_target(host=host)
    proc = cdp = None
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (host, port)
        proc, cdp = chrome_with_cdp("http://%s:%d/shell" % (host, port),
                                    resolver=resolver, wait=4.0)
        href = cdp_eval(cdp, "location.href")
        html_now = cdp_eval(cdp, "document.documentElement.outerHTML")
        tval = cdp_eval(cdp, "document.title")

        ck("/target" in (href or "") and ":%d" % port in (href or ""),
           "%s1 最终 URL 是目标应用（不是承载页）" % tag, "href=%r" % href)
        ck("EXT_TARGET_LOADED" in (html_now or ""),
           "%s2 目标应用真的渲染出来了（DOM 含目标 marker）" % tag,
           "dom 长度=%d title=%r" % (len(html_now or ""), tval))
        ck('id="msg"' not in (html_now or "")
           and "刷新" not in (html_now or "")
           and "新标签页" not in (html_now or ""),
           "%s3 顶部没有自制黑色工具条（老板截图里那条黑边已消失）" % tag,
           "dom 前 160 字=%r" % (html_now or "")[:160])
        ck("<iframe" not in (html_now or ""),
           "%s4 承载页不再内嵌 iframe（目标在顶层文档加载 ⇒ 不受 XFO 限制）" % tag,
           "dom 前 160 字=%r" % (html_now or "")[:160])
    except Exception as e:
        ck(False, "%s 顶层跳目标实测（异常）" % tag, repr(e))
    finally:
        stop(proc, cdp)
        httpd.shutdown()


# ---------------------------------------------------------------------------
# F 段：iframe 内形态 ⇒ 承载页**只替换自己**，桌面顶层完全不受影响
# ---------------------------------------------------------------------------
def case_iframe_not_broken():
    section("F 桌面 iframe 嵌套形态（承载页被套在 iframe 里）")
    host = "ext2.example.com"
    port = free_port()
    ext_url = "http://%s:%d/target" % (host, port)
    shell = build_shell_html(5244, ext_url, ["nas.local"])

    class DHandler(Handler):
        def do_GET(self):
            p = self.path.split("?")[0]
            if p == "/shell":
                self._send(200, shell)
            elif p == "/target":
                self._send(200, PROBE_TARGET_HTML)
            elif p == "/desktop":
                self._send(200, DESKTOP_HTML)
            else:
                self._send(404, "nf")

    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), DHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    proc = cdp = None
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (host, port)
        proc, cdp = chrome_with_cdp("http://%s:%d/desktop" % (host, port),
                                    resolver=resolver, wait=4.0)
        href = cdp_eval(cdp, "location.href")
        html_now = cdp_eval(cdp, "document.documentElement.outerHTML")
        ck(href.endswith("/desktop"),
           "F1 假桌面顶层 URL 没被换掉（桌面**没被顶掉**）", "href=%r" % href)
        ck("DESKTOP_ALIVE" in (html_now or ""),
           "F2 假桌面仍在（桌面安全）")
        ck('id="appframe"' in (html_now or ""),
           "F3 承载页 iframe 仍在（窗口没白屏）")
        ck("EXT_TARGET_LOADED" not in (html_now or ""),
           "F4 桌面顶层仍是桌面本体（没被目标页顶替）")
    except Exception as e:
        ck(False, "F iframe 内形态实测（异常）", repr(e))
    finally:
        stop(proc, cdp)
        httpd.shutdown()


# ---------------------------------------------------------------------------
# G 段：反向验证（防假绿）
# ---------------------------------------------------------------------------
def case_reverse():
    section("G 反向验证（防假绿）")
    # G1：目标页**本身**可访问 ⇒ 排除「跳过去也是坏的」
    host = "ext3.example.com"
    port = free_port()

    class GH(Handler):
        def do_GET(self):
            if self.path.split("?")[0] == "/target":
                self._send(200, PROBE_TARGET_HTML)
            else:
                self._send(404, "nf")

    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), GH)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    proc = cdp = None
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (host, port)
        proc, cdp = chrome_with_cdp("http://%s:%d/target" % (host, port),
                                    resolver=resolver, wait=2.0)
        txt = cdp_eval(cdp, "document.body.innerText")
        ck("EXT_TARGET_LOADED" in (txt or ""),
           "G1 目标页本身可访问（排除目标页坏的混淆）", (txt or "")[:80])
    except Exception as e:
        ck(False, "G1 目标页可访问（异常）", repr(e))
    finally:
        stop(proc, cdp)
        httpd.shutdown()

    # G2：承载页**不带**外网 URL 时 ⇒ 应显示「未配置」提示（不跳、不空白）
    host2 = "ext4.example.com"
    httpd2, port2, _ = serve_with_ported_target(host=host2)
    # ⚠️ 必须**在起 server 之前**覆盖 shell_html：
    #   serve_with_ported_target 内部已经把 shell_html 写进 Handler 子类了
    #   ⇒ 之后再改基类属性不生效。
    Handler.shell_html = build_shell_html(5244, "", ["nas.local"])
    httpd2.shutdown()
    # 重新起一个用「未配置」承载页的 server
    class H2(Handler):
        shell_html = build_shell_html(5244, "", ["nas.local"])

    port3 = free_port()
    httpd3 = http.server.ThreadingHTTPServer(("0.0.0.0", port3), H2)
    threading.Thread(target=httpd3.serve_forever, daemon=True).start()
    proc = cdp = None
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (host2, port3)
        proc, cdp = chrome_with_cdp("http://%s:%d/shell" % (host2, port3),
                                    resolver=resolver, wait=2.5)
        txt = cdp_eval(cdp, "document.body.innerText")
        ck("外网访问未配置" in (txt or ""),
           "G2 外网未配置 URL 时显示必要提示（没跳、没空白）", (txt or "")[:100])
    except Exception as e:
        ck(False, "G2 未配置提示（异常）", repr(e))
    finally:
        stop(proc, cdp)
        httpd3.shutdown()


def main():
    print("v1.2.20 承载页【顶层 ⇒ 以新的浏览器页面打开】实测（CDP 口径）")
    case_top_to_target(host="ext.example.com", tag="E")
    case_top_to_target(host="deny.example.com", tag="F")
    case_iframe_not_broken()
    case_reverse()
    print("\n" + "=" * 60)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("❌ 失败项：")
        for f in FAIL:
            print("   - " + f)
        return 1
    print("✅ 顶层已以「干净的目标页面」方式打开，桌面未被顶掉")
    return 0


if __name__ == "__main__":
    sys.exit(main())
