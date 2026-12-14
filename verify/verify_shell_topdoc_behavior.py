#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.20 专项回归：承载页在【顶层文档】形态下的真实行为。

★★★ v1.2.20 契约（老板 2026-12-08 拍板）
--------------------------------------------------------------------------
  顶层文档（entry.open_type=url ⇒ fnOS 桌面 window.open(承载页,'_blank')）：
    ⇒ 承载页**自己就在一个新标签页里**
    ⇒ 承载页 location.replace(目标) ⇒ 标签页里就是**干净的目标应用本体**
    ⇒ **顶部零 UI 装饰**（老板 2026-12-07 截图里那条黑色工具条必须消失）
    ⇒ 刷新用浏览器自带 F5/⌘R，新标签页用浏览器自带 ⌘T

  承载页**不再内嵌任何内容** ⇒ 外网 URL 直接在顶层文档加载
    ⇒ 完全不受 X-Frame-Options / CSP frame-ancestors 限制
    ⇒ v1.2.12 的 probe_external_embeddable 与 ext_mode 机制整体删除

★ 与旧版的差异（规则 83：改形态必须重写探针）
--------------------------------------------------------------------------
  旧断言里有大量「iframe 内嵌」相关的判据（fw.src / fw 元素 / noweb 面板），
  v1.2.20 后这些元素**根本不存在** ⇒ 旧断言要么假红、要么变成
  「否定断言恒真」的**假绿**（DOM 空时永远为真）⇒ 必须重写。

★ 为什么全程用本地 HTTP server，不用真外网 URL
--------------------------------------------------------------------------
  探针若依赖外网 ⇒ Chrome 被沙箱代理挂起 ⇒ DOM 为空
  ⇒ 既「假红」，更「假绿」（否定断言在 DOM 空时恒真）。
  ⇒ 全部用本地 server 提供页面，行为等价但可离线复现。

★ 关键手法：--host-resolver-rules 伪造外网 hostname
--------------------------------------------------------------------------
  承载页判定内外网看的是 `location.hostname`。
  若直接用 127.0.0.1 ⇒ isPrivateHost() 判 true ⇒ 走内网分支 ⇒ 测不到外网。
  ⇒ 用 `--host-resolver-rules=MAP <外网域名> 127.0.0.1:<port>`
    让浏览器把外网域名解析到本地 server ⇒ location.hostname 真的是外网域名
    ⇒ isLan() 判 false ⇒ 真实走外网分支。**不改动任何生产代码。**
  ⚠️ resolver **必须带端口**（不带 ⇒ 解析到 80 ⇒ 连接被拒 ⇒ Chrome 错误页 ⇒ 假红）。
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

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


def free_port():
    s = socket.socket()
    s.bind(("0.0.0.0", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("223.5.5.5", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


# ---------------------------------------------------------------------------
# 构造承载页：用真实的 SHELL_HTML（别手抄一份）
# ---------------------------------------------------------------------------
def build_shell_html(port, ext_url, lan_hosts):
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


# ---------------------------------------------------------------------------
# 本地 server：
#   /shell      → 承载页
#   /target     → 「外网目标页」（模拟 EXT 指向的页面）
# ---------------------------------------------------------------------------
PROBE_TARGET_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'></head>"
    "<body style='margin:0;font:14px sans-serif'>"
    "<span id='marker'>EXT_TARGET_LOADED</span></body></html>"
)

# 内网直连的落点（容器端口根路径）⇒ 可辨识内容
LAN_TARGET_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'></head>"
    "<body style='margin:0;font:14px sans-serif'>"
    "<span id='marker'>LAN_TARGET_LOADED</span></body></html>"
)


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
        elif p == "/":
            # ★ 内网直连的落点（容器端口根路径）⇒ 给出可辨识内容，
            #   这样「已跳到内网地址」才有的放矢，而不是靠 404 反推。
            self._send(200, LAN_TARGET_HTML)
        else:
            self._send(404, "not found")


def serve(shell_html):
    Handler.shell_html = shell_html
    port = free_port()
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


def run_chrome_ex(url, resolver=None, timeout=30, extra=None):
    """跑无头 Chrome 并 dump DOM。

    ★ 返回 (dom, why)：**区分「超时」与「DOM 为空」**
      —— 沙箱外网挂起会导致 Chrome 超时被误报成「页面崩了」假红。
    """
    prof = "/tmp/_v1220_topdoc_prof"
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
    # ⚠️⚠️ 必须加 --no-proxy-server（v1.2.22 实测定案）：
    #   本机配了系统代理 ⇒ Chrome 对**非 .local** 的假域名走代理通道 ⇒
    #   --host-resolver-rules 的 MAP 规则被绕过 ⇒ 页面落 chrome-error://
    #   ⇒ 探针**假红**（不是被测代码的错）。
    #   实测：ext.example.com 在加此参数前 100% 打不开，加后立即命中。
    #   （⚠️ 旧注释「MAP 不能带端口」是**错判** —— 实测带端口同样有效。）
    "--no-proxy-server",
           "--user-data-dir=%s" % prof,
           "--virtual-time-budget=8000",
           "--run-all-compositor-stages-before-draw",
           "--dump-dom"]
    if resolver:
        cmd.append("--host-resolver-rules=%s" % resolver)
    if extra:
        cmd.extend(extra)
    cmd.append(url)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        dom = p.stdout or ""
        if dom.strip():
            return dom, "DOM %d 字节" % len(dom)
        return "", "DOM 为空（Chrome rc=%d，无 stdout）" % p.returncode
    except subprocess.TimeoutExpired:
        return "", "Chrome 超时 %ds（多半是页面里有外网请求被沙箱代理挂住）" % timeout


# ===========================================================================
# A 段：顶层文档 + 外网 ⇒ 承载页跳到目标本体，零 UI 装饰
# ===========================================================================
def case_top_ext():
    section("A 顶层文档 + 外网（v1.2.20：跳到目标本体，零 UI 装饰）")
    ext_host = "ext.example.com"
    httpd, port = serve("")
    ext_url = "http://%s:%d/target" % (ext_host, port)
    Handler.shell_html = build_shell_html(5244, ext_url, ["nas.local"])
    try:
        # ⚠️ resolver 必须**带端口**：MAP host 127.0.0.1:port
        resolver = "MAP %s 127.0.0.1:%d" % (ext_host, port)
        dom, why = run_chrome_ex("http://%s:%d/shell" % (ext_host, port),
                                 resolver=resolver)
        ck(bool(dom.strip()), "A0 顶层文档：页面能正常渲染", why)
        if not dom.strip():
            return
        # ★★★ 核心断言：承载页已把自己替换成目标应用
        #   ⇒ 主文档里**不该再有**承载页自己的元素（#msg / #msgText）
        ck('id="msg"' not in dom and "msgText" not in dom,
           "A1 承载页已把自己替换成目标应用（承载页自身元素消失）",
           "dom 前 200 字=%r" % dom[:200])
        # ★★★ 老板的原话：「顶部加这样一个标签」⇒ 黑条必须不存在
        ck("刷新" not in dom and "新标签页" not in dom,
           "A2 顶部没有自制黑色工具条（老板截图里的那条黑边已消失）")
        # ★ v1.2.20：承载页**不再内嵌任何内容**
        ck("<iframe" not in dom,
           "A3 承载页不再内嵌 iframe（目标直接在顶层加载）",
           "dom 前 200 字=%r" % dom[:200])
        # 目标页真的渲染出来了
        ck("EXT_TARGET_LOADED" in dom,
           "A4 顶层已导航到目标应用（DOM 含目标 marker）",
           "dom 长度=%d" % len(dom))
    finally:
        httpd.shutdown()

    # A5 交叉验证：目标页**本身**能正常渲染（排除「空壳是因为目标页坏了」）
    httpd2, port2 = serve("")
    try:
        dom2, why2 = run_chrome_ex("http://%s:%d/target" % (ext_host, port2),
                                   resolver="MAP %s 127.0.0.1:%d"
                                   % (ext_host, port2))
        ck("EXT_TARGET_LOADED" in dom2,
           "A5 目标页本身可正常渲染（排除目标页坏的混淆）", why2)
    finally:
        httpd2.shutdown()


# ===========================================================================
# B 段：顶层文档 + 内网（LAN IP）⇒ 跳到内网地址
# ===========================================================================
def case_top_lan():
    section("B 顶层文档 + 内网（LAN IP）⇒ 跳到内网地址（容器端口）")
    ip = lan_ip()
    httpd, port = serve("")
    # 容器端口用真实端口（Chrome 禁用 9 等危险端口 ⇒ 会假红）
    cport = port
    Handler.shell_html = build_shell_html(cport, "http://unused.example.com/t",
                                         ["nas.local"])
    try:
        dom, why = run_chrome_ex("http://%s:%d/shell" % (ip, port))
        ck(bool(dom.strip()), "B0 顶层文档：页面能正常渲染", why)
        if not dom.strip():
            return
        ck('id="msg"' not in dom and "msgText" not in dom,
           "B1 内网：承载页已离开自身（已跳到内网地址）",
           "dom 前 200 字=%r" % dom[:200])
        ck("LAN_TARGET_LOADED" in dom,
           "B2 内网：落点是**内网地址**（当前主机名 + 容器端口），且内容可辨识",
           "dom 前 200 字=%r" % dom[:200])
        ck("外网访问未配置" not in dom,
           "B3 内网场景**不**显示「外网未配置」提示（走的是内网分支）",
           dom[:160])
    finally:
        httpd.shutdown()


# ===========================================================================
# C 段：**桌面 iframe 嵌套**形态（验证盲区铁律）
#    构造一个「假桌面」页面，它用 iframe 套承载页 ⇒ 承载页处于 iframe 内
#    ⇒ 复现「承载页被套在 iframe 里」的最坏情况
#    ⇒ 验：承载页**只替换自己这个 iframe**，桌面顶层完全不受影响
# ===========================================================================
DESKTOP_HTML = """<!doctype html><html><head><meta charset="utf-8"></head>
<body style="margin:0;background:#123">
<span id="deskmarker">DESKTOP_ALIVE</span>
<div id="win" style="position:fixed;inset:40px;border:2px solid #fff">
<iframe id="appframe" src="/shell" style="width:100%;height:100%;border:0"></iframe>
</div>
</body></html>"""


def case_desktop_iframe():
    section("C 桌面 iframe 嵌套形态（承载页被套在 iframe 里）")
    ext_host = "ext2.example.com"
    httpd, port = serve("")
    ext_url = "http://%s:%d/target" % (ext_host, port)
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

    # ⚠️ 端口必须**另起一个**（serve() 已经占用了 port ⇒ 同一端口 bind 失败）
    dport = free_port()
    httpd2 = http.server.ThreadingHTTPServer(("0.0.0.0", dport), DHandler)
    threading.Thread(target=httpd2.serve_forever, daemon=True).start()
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (ext_host, dport)
        dom, why = run_chrome_ex("http://%s:%d/desktop" % (ext_host, dport),
                                 resolver=resolver)
        ck(bool(dom.strip()), "C0 假桌面页能渲染", why)
        if not dom.strip():
            return
        ck("DESKTOP_ALIVE" in dom,
           "C1 假桌面仍在文档里（没被承载页顶掉）")
        ck('<iframe id="appframe"' in dom,
           "C2 承载页 iframe 仍在文档里（没被顶掉、没被卸载）")
        # ★ 关键：桌面顶层文档里必须仍是**假桌面自己的** marker，
        #   且**不含**目标页 marker（若桌面被顶掉，顶层就只剩目标页内容）。
        ck("DESKTOP_ALIVE" in dom and "EXT_TARGET_LOADED" not in dom,
           "C3 桌面顶层仍是假桌面（未被外网目标页顶替）")
        ck('src="/shell"' in dom or "appframe" in dom,
           "C4 承载页 iframe 仍在（未被顶层跳转逻辑误伤）")
    finally:
        httpd2.shutdown()


# ===========================================================================
# D 段：反向验证（防假绿）
# ===========================================================================
def case_reverse():
    section("D 反向验证（防假绿）")
    # D1：外网 URL 不可达时页面仍有 DOM（证明「顶层 URL 变了」确实发生）
    ext_host = "dead.example.com"
    httpd, port = serve("")
    Handler.shell_html = build_shell_html(5244,
                                         "http://%s:9/dead" % ext_host,
                                         ["nas.local"])
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (ext_host, port)
        dom, why = run_chrome_ex("http://%s:%d/shell" % (ext_host, port),
                                 resolver=resolver)
        ck(bool(dom.strip()),
           "D1 目标不可达时仍有 DOM（探针没假空）", why)
    finally:
        httpd.shutdown()

    # D2：★ 承载页**不再**注入任何 iframe ⇒ DOM 里绝不该出现 iframe
    ext_host2 = "ext3.example.com"
    httpd2, port2 = serve("")
    Handler.shell_html = build_shell_html(5244,
                                          "http://%s:%d/target" % (ext_host2, port2),
                                          ["nas.local"])
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (ext_host2, port2)
        dom2, why2 = run_chrome_ex("http://%s:%d/shell" % (ext_host2, port2),
                                   resolver=resolver)
        ck("<iframe" not in dom2,
           "D2 顶层不再走 iframe 内嵌那条路（承载页已 replace）",
           "dom 前 160 字=%r" % dom2[:160])
        ck("EXT_TARGET_LOADED" in dom2,
           "D3 目标页内容已渲染（顶层就是目标本体）", why2)
    finally:
        httpd2.shutdown()


def main():
    print("v1.2.20 承载页【顶层文档】行为实测")
    case_top_ext()
    case_top_lan()
    case_desktop_iframe()
    case_reverse()
    print("\n" + "=" * 60)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("❌ 失败项：")
        for f in FAIL:
            print("   - " + f)
        return 1
    print("✅ 承载页顶层/iframe 两种形态行为回归全绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
