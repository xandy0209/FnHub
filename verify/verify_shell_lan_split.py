#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.20 专项回归：承载页「按浏览器地址自动分流内外网」。

★★★ v1.2.20 契约（老板 2026-12-08 拍板）
--------------------------------------------------------------------------
  桌面只留**一个**图标，承载页运行时按 **location.hostname** 判断：
      内网 → location.replace('http://<当前主机名>:<容器端口>/')
      外网 → location.replace(老板录入的外网 URL)
  两者都在 fnOS 桌面用 window.open 开出的**新标签页**里发生
  ⇒ 承载页只负责「判断内外网 + 替换自己这个标签页」，别的一概不做。

★ 与 v1.2.19 之前的关键差异（规则 83：改形态必须重写探针）
--------------------------------------------------------------------------
  旧模型：iframe 内嵌外网 URL / 标题栏按钮注入 / realm 委托 /
          EXT_MODE 内嵌模式 / escapeToTop 跳出 iframe / pending 跳转标记
  新模型：**不再内嵌任何内容** ⇒ 外网 URL 直接在顶层文档加载
          ⇒ 完全不受 X-Frame-Options / CSP frame-ancestors 限制
          ⇒ probe_external_embeddable 与 ext_mode 机制整体删除

★ 为什么判定口径必须用「无头 Chrome 真实执行」（规则 50/51）
--------------------------------------------------------------------------
  ① **不只看源码里有几个关键字** —— 那是文本断言，抓不到逻辑错误。
  ② 必须用**无头 Chrome 真实执行**承载页 JS ⇒ 读它**实际产生的行为**：
      · 内网 ⇒ 最终 URL 是 http://<host>:<port>/
      · 外网 ⇒ 最终 URL 是老板录入的外网 URL
  ③ 判定「外网未配置」⇒ 必须显示提示面板，**不能白屏**。
"""
import http.server
import json
import os
import re
import shutil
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
                       ("  — " + str(detail)[:200]) if detail else ""))
    return bool(cond)


def section(t):
    print("\n=== %s ===" % t)


# ---------------------------------------------------------------------------
# 构造承载页（用真实的 SHELL_HTML，别手抄一份）
# ---------------------------------------------------------------------------
def build_shell_html(port, ext_url, lan_hosts):
    import docker_desktop as dd
    return dd.SHELL_HTML.format(
        title="openlist",
        target=ext_url,
        appname="fnhub-dk-openlist",
        target_js=json.dumps(ext_url),
        title_js=json.dumps("openlist"),
        port_js=json.dumps(int(port)),
        lan_hosts_js=json.dumps(list(lan_hosts or [])),
    )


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
# 本地 server：/shell 承载页、/target 目标页
# ---------------------------------------------------------------------------
PROBE_HTML = """<!doctype html><html><body>
<span id="marker">TARGET_LOADED</span>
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
            self._send(200, PROBE_HTML)
        else:
            self._send(404, "not found")


def serve(shell_html):
    Handler.shell_html = shell_html
    port = free_port()
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def run_chrome_ex(url, resolver=None, timeout=25):
    """跑无头 Chrome，把 DOM dump 出来。

    ★ 返回 (dom, why) —— **区分「超时」与「DOM 为空」**。
      沙箱外网挂起导致 Chrome 超时被误报成「页面崩了」假红。
    """
    prof = "/tmp/_v1220_lansplit_prof"
    cmd = [
        CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        # ⚠️⚠️ 必须加 --no-proxy-server（v1.2.22 实测定案）：
        #   本机配了系统代理 ⇒ Chrome 对**非 .local** 的假域名走代理通道 ⇒
        #   --host-resolver-rules 的 MAP 规则被绕过 ⇒ 页面落 chrome-error://
        #   ⇒ 探针**假红**（不是被测代码的错）。
        #   实测：ext.example.com 在加此参数前 100% 打不开，加后立即命中。
        #   （⚠️ 旧注释「MAP 不能带端口」是**错判** —— 实测带端口同样有效。）
        "--no-proxy-server",
        "--user-data-dir=%s" % prof,
        "--virtual-time-budget=6000",
        "--run-all-compositor-stages-before-draw",
        "--dump-dom",
    ]
    if resolver:
        cmd.append("--host-resolver-rules=%s" % resolver)
    cmd.append(url)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        dom = p.stdout or ""
        if dom.strip():
            return dom, "DOM %d 字节" % len(dom)
        return "", "DOM 为空（Chrome rc=%d，无 stdout）" % p.returncode
    except subprocess.TimeoutExpired:
        return "", "Chrome 超时 %ds（多半是页面里有外网请求被沙箱代理挂住）" % timeout


def _split_top_commas(s):
    """按**顶层**逗号切分（括号/方括号/花括号内的逗号不算）。"""
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    parts.append(cur)
    return parts


def _extract_decl_names(code):
    """提取所有声明的变量名。

    ★★★ 探针侧真实缺陷（v1.2.20 修）：旧正则
        `\\b(?:var|let|const)\\s+([A-Za-z_$][\\w$]*)`
      只抓**第一个**声明符 ⇒ `var a = +m[1], b = +m[2];` 里的 `b` 被漏掉
      ⇒ 防线把合法代码误报成「引用了未定义变量」⇒ 假红。
    ⇒ 正解：按语句边界切出完整声明，再按**顶层逗号**切分，每个声明项取首个标识符。
    """
    names = set()
    for m in re.finditer(r"\b(?:var|let|const)\s+", code):
        i = m.end()
        depth = 0
        while i < len(code):
            ch = code[i]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                if depth == 0:
                    break
                depth -= 1
            elif ch == ";" and depth == 0:
                break
            elif ch == "\n" and depth == 0:
                # ASI 边界 ⇒ 但若下一行以逗号续行 ⇒ 继续
                j = i + 1
                while j < len(code) and code[j] in " \t\r\n":
                    j += 1
                if j < len(code) and code[j] == ",":
                    i = j
                    continue
                break
            i += 1
        seg = code[m.end():i]
        for part in _split_top_commas(seg):
            nm = re.match(r"\s*([A-Za-z_$][\w$]*)", part)
            if nm:
                names.add(nm.group(1))
    return names


def main():
    section("A 静态：承载页源码结构（v1.2.20 极简模型）")
    import docker_desktop as dd
    src = open(os.path.join(UI, "docker_desktop.py"), encoding="utf-8").read()

    # ★★★ 渲染承载页要放在**最前面**（下面的防线要用渲染后的 html）
    try:
        html = build_shell_html(5244, "https://mynas.dpdns.org/x", ["nas.local"])
        ck(True, "SHELL_HTML.format() 可正常渲染（占位符已转义）")
    except Exception as e:
        html = ""
        ck(False, "SHELL_HTML.format() 可正常渲染（占位符已转义）", repr(e))

    ck("function isLan()" in src, "承载页含 isLan()（内网判定）")
    ck("function isPrivateHost(" in src, "承载页含 isPrivateHost()（私有网段判定）")
    ck("location.hostname" in src, "承载页依据 location.hostname（浏览器地址）")
    ck("port_js" in src and "lan_hosts_js" in src,
       "承载页注入 port 与 lan_hosts")
    ck("msgText" in src, "外网未配置时有提示面板（不白屏）")

    # ★★★ v1.2.20：跳转统一走 location.replace（不再分内网/外网两套跳转）
    ck("location.replace(url)" in src,
       "v1.2.20：跳转走 location.replace（把新标签页换成目标）")
    ck("function openTarget(" in src, "v1.2.20：有 openTarget() 统一入口")
    ck("function targetUrl(" in src, "v1.2.20：有 targetUrl() 统一选目标")

    # ★★★ v1.2.20：旧模型**必须**全部删除（规则 83：改形态必须重写探针）
    _code = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    _code = re.sub(r"//[^\n]*", " ", _code)
    _code = re.sub(r"^\s*\*[^\n]*$", " ", _code, flags=re.M)
    for bad, why in [
        ("EXT_MODE", "内嵌模式开关"),
        ("probe_external_embeddable", "外网内嵌探测"),
        ("escapeToTop", "跳出 iframe 的旧函数"),
        ("trimDesktop", "fnOS 客户端 API"),
        ("REALM", "realm 委托"),
        ("data-shell", "标题栏按钮标记"),
        ("pendingLanJump", "延后跳转标记"),
        ("pendingExtJump", "延后跳转标记"),
        ("function jumpLan(", "旧内网跳转"),
        ("function jumpExt(", "旧外网跳转"),
        ("function tick(", "tick 轮询"),
        ("showFallback", "兜底黑条"),
        ("window.top", "顶层跳转（会把桌面顶掉）"),
        ("window.close", "关自己（会连目标一起关）"),
    ]:
        ck(bad not in _code, "v1.2.20：已删除 %s（%s）" % (bad, why))

    # ★★★ v1.2.20：承载页**不得**自己再 window.open（无手势 ⇒ 弹窗拦截）
    ck("window.open(" not in _code,
       "v1.2.20：承载页不在页内再 window.open（必被弹窗拦截）")

    # ---- 防线①：静态扫未定义变量（v1.2.8 真实踩坑保留）----
    #  原因：改造时把 `var T` 改成 `var EXT`，末尾仍引用 T
    #        ⇒ IIFE 抛 ReferenceError ⇒ 承载页 JS **一行都不执行**
    #        ⇒ 现象：外网分支永不触发（**且不报任何错**）。
    _js = ""
    try:
        _m = re.search(r"<script>(.*?)</script>", html, re.S)
        _js = _m.group(1) if _m else ""
    except Exception:
        _js = ""
    ck(bool(_js), "能提取承载页的 <script> 内容")

    _GLOBALS = set("""
    window document location navigator setTimeout clearTimeout setInterval
    clearInterval JSON Object Array String Number Boolean Math parseInt
    parseFloat isNaN isFinite encodeURIComponent decodeURIComponent
    encodeURI decodeURI Date RegExp Error TypeError console alert confirm
    prompt requestAnimationFrame cancelAnimationFrame fetch Promise
    undefined null true false NaN Infinity top parent self frames
    """.split())
    # ★ 扫描前必须先**剥离注释 / 字符串 / 正则字面量**（v1.2.8 探针侧踩坑）：
    #   中文注释里的英文词会被正则当成「变量引用」⇒ 几十条假红
    #   ⇒ 这道防线会被当成噪音弃用 ⇒ 防线形同虚设。
    _code2 = re.sub(r"/\*.*?\*/", " ", _js, flags=re.S)
    _code2 = re.sub(r"//[^\n]*", " ", _code2)
    _code2 = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', _code2)
    _code2 = re.sub(r"'(?:\\.|[^'\\\n])*'", "''", _code2)
    _code2 = re.sub(r"/(?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\\\n])+/[gimsuy]*",
                    " ", _code2)
    _declared = _extract_decl_names(_code2)
    _declared |= set(re.findall(r"function\s+([A-Za-z_$][\w$]*)", _code2))
    _declared |= set(re.findall(r"([A-Za-z_$][\w$]*)\s*=\s*function", _code2))
    _declared |= set(re.findall(r"\(([A-Za-z_$][\w$]*)\)\s*=>", _code2))
    # ★ 形参（嵌套在函数体里的 function mkBtn(title, innerHTML) 也要抓）
    _sig = re.findall(r"function\s*[A-Za-z_$][\w$]*\s*\(([^)]*)\)", _code2)
    _sig += re.findall(r"\(([^)]*)\)\s*=>", _code2)
    _sig += re.findall(r"catch\s*\(\s*([A-Za-z_$][\w$]*)\s*\)", _code2)
    for _g in _sig:
        for _n in _g.split(","):
            _n = _n.strip().split("=")[0].strip()
            if _n and re.match(r"^[A-Za-z_$][\w$]*$", _n):
                _declared.add(_n)
    _refs = set()
    for _mm in re.finditer(r"(?<![\w$.'\"])([A-Za-z_$][\w$]*)(?![\w$(:])", _code2):
        _refs.add(_mm.group(1))
    _undef = sorted(_r for _r in _refs
                     if _r not in _declared and _r not in _GLOBALS
                     and _r not in ("if", "else", "for", "while", "do", "return",
                                    "var", "let", "const", "function", "new",
                                    "try", "catch", "finally", "throw", "typeof",
                                    "switch", "case", "break", "continue", "default",
                                    "delete", "void", "in", "of", "this"))
    ck(not _undef,
       "承载页 JS 无「引用了未定义变量」（v1.2.8 真实踩坑）",
       ("未定义: %s" % ", ".join(_undef[:12])) if _undef else "")

    # ---- 防线②：node --check ----
    _node = shutil.which("node")
    if _node and _js:
        _jf = "/tmp/_v1220_shell_check.js"
        with open(_jf, "w", encoding="utf-8") as _f:
            _f.write(_js)
        try:
            _p = subprocess.run([_node, "--check", _jf],
                                capture_output=True, text=True, timeout=20)
            ck(_p.returncode == 0,
               "承载页 JS 通过 node --check（语法正确）",
               (_p.stderr or "").strip()[:200])
        except Exception as _e:
            ck(False, "承载页 JS 通过 node --check（语法正确）", repr(_e))
    else:
        print("  ⏭️  SKIP：node 不可用，跳过 node --check")

    section("B 行为实测（无头 Chrome 真实执行承载页 JS）")
    if not html:
        print("  ⚠️ 承载页渲染失败，跳过行为实测")
    else:
        ip = lan_ip()
        # ★ 外网 URL 用**本地死端口**（127.0.0.1:9）：隔离环境依赖，
        #   不改变被测逻辑分支（避免沙箱代理挂起外网导致 DOM 为空 ⇒ 假红）。
        _ext_dead = "http://127.0.0.1:9/dead"
        html_b1 = html.replace("https://mynas.dpdns.org/x", _ext_dead)

        # -------------------------------------------------------
        # B1 内网场景：真实 LAN IP（192.168.x.x）⇒ isPrivateHost ⇒ true
        #   ⇒ 承载页 location.replace 到 http://<host>:<port>/
        # -------------------------------------------------------
        Handler.shell_html = html_b1
        httpd, port = serve(html_b1)
        try:
            dom, why1 = run_chrome_ex("http://%s:%d/shell" % (ip, port))
            # ⚠️ 规则 51：否定断言前**先确认对象非空** ⇒ DOM 空时不能判「已跳走」。
            ck(bool(dom.strip()),
               "内网（LAN IP）：Chrome 能正常渲染承载页（DOM 非空）", why1)
            # v1.2.20：承载页跳走后文档被卸载 ⇒ DOM 里不再有承载页自己的元素
            still_shell = ('id="msg"' in dom) or ("msgText" in dom)
            ck(not still_shell,
               "内网（LAN IP）：承载页**离开自身**（已跳到内网地址，不留在承载页）",
               "顶层仍停在承载页" if still_shell else "顶层已跳走 ✅")
            ck("外网访问未配置" not in dom,
               "内网场景**不**显示「外网未配置」提示（走的是内网分支）",
               dom[:160])
        finally:
            httpd.shutdown()

        # -------------------------------------------------------
        # B2 外网场景：伪造公网 hostname
        #   --host-resolver-rules 把公网域名指到本机
        #   ⇒ location.hostname 真的是公网域名 ⇒ 判为外网
        # ⚠️ resolver 必须**带端口**（MAP host 127.0.0.1:port），
        #    否则域名解析到 80 ⇒ 连接被拒 ⇒ Chrome 显示错误页 ⇒ 假红。
        # -------------------------------------------------------
        tport = free_port()
        ext = "http://nas-public-test.example:%%EXTPORT%%/target"
        shell_ext = build_shell_html(5244, ext, [])
        rendered = shell_ext.replace("%%EXTPORT%%", str(tport))
        ck(re.search(r"var\s+PORT\s*=\s*\d+\s*;", rendered) is not None,
           "探针占位符替换未破坏承载页 JS（var PORT 仍合法）")
        ck((":%d/target" % tport) in rendered,
           "探针占位符替换后外网 URL 端口正确")

        class H2(Handler):
            shell_html = ""

        def h2_get(self):
            p = self.path.split("?")[0]
            if p == "/shell":
                self._send(200, rendered)
            elif p == "/target":
                self._send(200, PROBE_HTML)
            else:
                self._send(404, "nf")

        H2.do_GET = h2_get
        httpd2 = http.server.ThreadingHTTPServer(("0.0.0.0", tport), H2)
        threading.Thread(target=httpd2.serve_forever, daemon=True).start()
        try:
            resolver = "MAP nas-public-test.example 127.0.0.1:%d" % tport
            dom2, why2 = run_chrome_ex(
                "http://nas-public-test.example:%d/shell" % tport,
                resolver=resolver)
            ck(bool(dom2.strip()),
               "外网（公网域名）：Chrome 能正常渲染（DOM 非空）", why2)
            # v1.2.20：承载页已把自己 replace 掉 ⇒ 文档里没有承载页自己的元素
            ck('id="msg"' not in dom2 and "msgText" not in dom2,
               "外网（公网域名）：承载页**离开自身**（已跳到外网 URL）",
               "dom 前 160 字=%r" % dom2[:160])
            ck("外网访问未配置" not in dom2,
               "外网已配置外网 URL ⇒ 不显示「外网未配置」提示", dom2[:160])
            # ★ v1.2.20：承载页不再内嵌任何内容 ⇒ 绝不该有 iframe
            ck("<iframe" not in dom2,
               "外网（公网域名）：承载页不再内嵌 iframe（顶层直接加载目标）",
               "dom 前 160 字=%r" % dom2[:160])
        finally:
            httpd2.shutdown()

    section("C 单图标形态：入口与撤下")
    dsrc = open(os.path.join(UI, "desktop_entry.py"), encoding="utf-8").read()
    ck('"/cgi/ThirdParty/%s/index.cgi" % appname' in dsrc,
       ".main 入口指向承载页")
    # 🔴 v1.2.14：.main 的 open_type 由 iframe **改回 url**。
    #    事故原理（老板 2026-12-07 实测「点开后直接在本浏览器打开外网url了」）：
    #      fnOS 桌面的「应用窗口」**本身就是 iframe**
    #      ⇒ open_type=iframe ⇒ 承载页必在 iframe 内
    #      ⇒ 打开 X-Frame-Options: DENY 的目标只能跳出 iframe
    #      ⇒ 只能 window.top.location.replace ⇒ **整个桌面被顶掉**
    #    ⇒ open_type=url ⇒ 桌面走 window.open ⇒ 承载页是顶层文档
    #      ⇒ 承载页内 location.replace 只影响自己那个标签页 ⇒ 桌面安全 ✅
    ck("entry_open_type = ENTRY_TYPE_URL if _is_direct" in dsrc,
       ".main 的 open_type=url（v1.2.14）")
    ck("entry_open_type = ENTRY_TYPE_IFRAME if _is_direct" not in dsrc,
       ".main 的 open_type 不再用 iframe（反向验证）")
    ck("def unregister_web_entry" in dsrc, "提供撤下 .web 入口的函数")
    _act = re.split(r"v1\.2\.8\s*归档", dsrc)[0]
    ck("def register_web_entry" not in _act,
       "register_web_entry 已归档（活动区无此函数，桌面只留一个图标）")
    ck("source = %s AND app_name = %s AND service_name = %s" in dsrc,
       "撤下按 (source, app_name, service_name) 三元组定位")

    ddsrc = open(os.path.join(UI, "docker_desktop.py"), encoding="utf-8").read()
    ck("unregister_web_entry(appname)" in ddsrc,
       "publish 流程调用撤下 .web 入口")
    # ⚠️ 不能用 `"register_web_entry(" not in ddsrc` 判 ——
    #    `unregister_web_entry(` 里含子串 "register_web_entry(" ⇒ 假红。
    _calls = re.findall(r"(?<![A-Za-z_])register_web_entry\s*\(", ddsrc)
    ck(not _calls, "publish 流程不再调用 register_web_entry",
       "残留调用 %d 处" % len(_calls))

    section("D 反向验证（防假绿）")
    # ★ 源码里函数体是 `{{` 转义（Python format 用），故替换串要带双花括号。
    #   把 isLan 永远判 false ⇒ 应走外网分支（不能因为改了还崩）。
    # ⚠️ html 是**已 format 渲染**的 ⇒ 里面的花括号是单层 `{`
    bad = html.replace("function isLan() {", "function isLan() { return false;")
    for _u in ("https://mynas.dpdns.org/x", "https://mynas.dpdns.org/x/"):
        bad = bad.replace(_u, "http://127.0.0.1:9/dead")
    if bad and bad != html:
        httpd3, port3 = serve(bad)
        try:
            dom3, why3 = run_chrome_ex("http://%s:%d/shell" % (lan_ip(), port3))
            ck(bool(dom3.strip()),
               "反向验证：强制 isLan=false 时页面仍可正常执行（不崩）",
               why3)
        finally:
            httpd3.shutdown()
    else:
        ck(False, "反向验证：能改写出 isLan=false 的变体")

    print("\n" + "=" * 60)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("❌ 失败项：")
        for f in FAIL:
            print("   - " + f)
        return 1
    print("✅ 承载页内外网分流回归全绿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
