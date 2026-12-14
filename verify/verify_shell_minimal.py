#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.20 极简承载页验收探针（主探针）。

★★★ 老板 2026-12-08 拍板的契约（只有一条）
---------------------------------------------------------------------------
  外网 ⇒ 用配置的外网 URL，以**新浏览器页面**打开
  内网 ⇒ 用内网地址（容器端口），以**新浏览器页面**打开
  其余多余逻辑（标题栏按钮注入 / 兜底黑条 / iframe 承载区 / realm 委托 /
  EXT_MODE 内嵌模式 / pending 跳转标记 / trimDesktop.openApp）全部删除。

★ 新标签页的语义来源（v1.2.20 定案）
---------------------------------------------------------------------------
  fnOS 桌面在 entry.open_type=url 时执行的是
      window.open(承载页, '_blank', 'noopener')
  ⇒ 承载页**自己就在一个新标签页/新窗口**里
  ⇒ 承载页只需 `location.replace(目标)` 把自己这个标签页换成目标
  ⇒ fnOS 桌面那个标签页完全不受影响（绝不碰 window.top.location）
  ⚠️ 承载页内部**不能**再 window.open：无用户手势时会被弹窗拦截（返回 null）。

★ 本探针怎么模拟 fnOS 桌面
---------------------------------------------------------------------------
  用一个「假桌面」页面 + CDP **真实鼠标点击**（Input.dispatchMouseEvent）
  触发 `window.open('/shell','_blank')`：
    · CDP 真实点击**确实产生用户手势** ⇒ window.open 成功（已实测）
    · ⇒ 能完整复现「桌面点图标 → 新标签页打开承载页 → 承载页跳目标」
  ⇒ 判据（三条同时成立）：
    ① 新页面的最终 URL = 目标 URL
    ② 假桌面页仍在、URL 未变（证明**桌面没被顶掉**）
    ③ 目标页真的渲染出来了（DOM 含 marker）

用法：
    python3 verify/verify_shell_minimal.py
"""
from __future__ import print_function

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
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VD = os.path.join(ROOT, "verify")
sys.path.insert(0, VD)

PASS = 0
FAIL = 0
FAILURES = []


def ck(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✅ %s" % name)
    else:
        FAIL += 1
        FAILURES.append("%s %s" % (name, detail))
        print("  ❌ %s  %s" % (name, detail))


def section(t):
    print("\n" + "=" * 76)
    print(t)
    print("=" * 76)


# ---------------------------------------------------------------------------
# 复用 CDP 客户端（手搓 websocket，避免额外依赖）
# ---------------------------------------------------------------------------
from verify_shell_window_mode import CDP, WS, free_port  # noqa: E402

def _safe_rmtree(path, ignore_errors=True):
    """删沙箱目录；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时目录）。
    """
    try:
        shutil.rmtree(path, ignore_errors=ignore_errors)
    except BaseException:
        pass


CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


# ---------------------------------------------------------------------------
# 多 target 感知：列出所有 page target
# ---------------------------------------------------------------------------
def list_pages(port):
    """返回所有 page target（[{id,url,ws}]）。"""
    out = []
    try:
        raw = urllib.request.urlopen(
            "http://127.0.0.1:%d/json/list" % port, timeout=3).read()
        tabs = json.loads(raw)
    except Exception:
        return out
    for t in tabs:
        if t.get("type") != "page":
            continue
        out.append({"id": t.get("id"), "url": t.get("url") or "",
                    "ws": t.get("webSocketDebuggerUrl")})
    return out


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
# Chrome 启动
# ---------------------------------------------------------------------------
def chrome_cdp(url, resolver=None, wait=2.0, port=None, prof="/tmp/_v1220_cdp_prof"):
    """启动带 CDP 的无头 Chrome，返回 (proc, port)。"""
    port = port or free_port()
    _safe_rmtree(prof, ignore_errors=True)
    # ⚠️⚠️ 必须加 --no-proxy-server（v1.2.22 实测定案）：
    #   本机配了系统代理 ⇒ Chrome 对**非 .local** 的假域名走代理通道 ⇒
    #   --host-resolver-rules 的 MAP 规则被绕过 ⇒ 页面落 chrome-error://
    #   ⇒ 探针**假红**（不是被测代码的错）。
    #   实测：ext.example.com 在加此参数前 100% 打不开，加后立即命中。
    #   （⚠️ 旧注释「MAP 不能带端口」是**错判** —— 实测带端口同样有效。）
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
           "--no-proxy-server",
           "--user-data-dir=%s" % prof,
           "--remote-debugging-port=%d" % port]
    if resolver:
        cmd.append("--host-resolver-rules=%s" % resolver)
    cmd.append(url)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    deadline = time.time() + 20
    while time.time() < deadline:
        if list_pages(port):
            break
        time.sleep(0.3)
    time.sleep(wait)
    return proc, port


def stop(proc):
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 生成承载页：用**主应用同一份** SHELL_HTML（保证验的就是真实产物）
# ---------------------------------------------------------------------------
def load_dd():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "dd", os.path.join(ROOT, "app", "ui", "docker_desktop.py"))
    dd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dd)
    return dd


def build_shell_html(port, ext_url, lan_hosts):
    dd = load_dd()
    return dd.SHELL_HTML.format(
        title="probe",
        target=ext_url,
        appname="fnhub-dk-probe",
        target_js=json.dumps(ext_url),
        title_js=json.dumps("probe"),
        port_js=json.dumps(int(port or 0)),
        lan_hosts_js=json.dumps(list(lan_hosts or [])))


# ---------------------------------------------------------------------------
# 本地 HTTP 服务：
#   /desktop  假桌面（点图标 ⇒ window.open('/shell','_blank')）
#   /shell    承载页
#   /target   目标页（模拟 EXT 指向的页面）
# ---------------------------------------------------------------------------
TARGET_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'></head>"
    "<body style='margin:0;font:14px sans-serif'>"
    "<span id='marker'>TARGET_LOADED</span></body></html>"
)

DESKTOP_HTML = """<!doctype html><html><head><meta charset="utf-8"></head>
<body style="margin:0;background:#123">
<span id="deskmarker">DESKTOP_ALIVE</span>
<div id="icon" style="position:fixed;left:40px;top:40px;width:120px;height:120px;
     background:#4af;cursor:pointer">ICON</div>
<script>
document.getElementById('icon').addEventListener('click', function(){
  window.open('/shell', '_blank', 'noopener');
});
</script>
</body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    """⚠️ 必须是 BaseHTTPRequestHandler 子类 —— 否则 send_response 等
       方法不存在 ⇒ 服务返回 501/500 ⇒ 页面根本没渲染 ⇒ 探针假红。"""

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
            self._send(200, Handler.shell_html)
        elif p == "/target":
            self._send(200, TARGET_HTML)
        elif p == "/desktop":
            self._send(200, DESKTOP_HTML)
        else:
            self._send(404, "not found")


def serve(shell_html):
    Handler.shell_html = shell_html
    port = free_port()
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


# ---------------------------------------------------------------------------
# 模拟「桌面点图标」：CDP 真实鼠标点击 ⇒ 产生用户手势 ⇒ window.open 成功
# ---------------------------------------------------------------------------
def click_icon(dbgport, pages):
    """在桌面页上真实点击图标。返回是否点成功。"""
    cdp = None
    try:
        cdp = CDP(pages[0]["ws"])
        box = cdp_eval(cdp, "JSON.stringify((function(){var e="
                            "document.getElementById('icon');"
                            "if(!e) return null;"
                            "var r=e.getBoundingClientRect();"
                            "return {x:r.left+r.width/2,y:r.top+r.height/2};})())")
        if not box or box == "null":
            return False
        pos = json.loads(box)
        for ev in ("mousePressed", "mouseReleased"):
            cdp.cmd("Input.dispatchMouseEvent",
                    {"type": ev, "x": pos["x"], "y": pos["y"],
                     "button": "left", "clickCount": 1}, timeout=15)
            time.sleep(0.15)
        return True
    except Exception:
        return False
    finally:
        if cdp:
            cdp.close()


def eval_in(pages, idx, expr):
    """在指定 page target 上求值，返回 (value, ok)。"""
    cdp = None
    try:
        cdp = CDP(pages[idx]["ws"])
        return cdp_eval(cdp, expr), True
    except Exception:
        return None, False
    finally:
        if cdp:
            cdp.close()


# ---------------------------------------------------------------------------
# A 段：源码极简性（静态断言）
# ---------------------------------------------------------------------------
def case_source_minimal():
    section("A 段：承载页源码极简性（老板要求「多余逻辑都删除」）")
    dd = load_dd()
    src = dd.SHELL_HTML

    # ★ 只看**可执行代码**，不看注释（注释里提到旧名词是正常的迁移说明）
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    code = re.sub(r"^\s*\*[^\n]*$", "", code, flags=re.M)

    # ★ 必须删掉的东西
    for bad, why in [
        ("<iframe", "iframe 承载区"),
        ('id="fw"', "iframe 容器"),
        ('id="bar"', "顶部黑色工具条"),
        ('id="btnReload"', "刷新按钮"),
        ('id="btnPop"', "新标签页按钮"),
        ("EXT_MODE", "内嵌模式开关"),
        ("showFallback", "兜底条逻辑"),
        ("escapeToTop", "旧跳转函数"),
        ("trimDesktop", "fnOS 客户端 API"),
        ("REALM", "realm 委托"),
        ("data-shell", "标题栏按钮标记"),
        ("pendingLanJump", "延后跳转标记"),
        ("pendingExtJump", "延后跳转标记"),
        ("jumpLan", "旧内网跳转"),
        ("jumpExt", "旧外网跳转"),
        ("function tick(", "tick 轮询"),
        ("setTimeout", "定时器轮询"),
        ("window.close", "关自己（会连目标一起关）"),
        ("window.top", "顶层跳转（会把桌面顶掉）"),
    ]:
        ck(bad not in code, "已删除：%s（%s）" % (bad, why))

    # ★ 必须保留的东西
    for good, why in [
        ("location.replace(", "把新标签页换成目标"),
        ("isLan()", "内外网判定"),
        ("isPrivateHost", "私有网段判定"),
        ("LAN_HOSTS", "内网白名单"),
        ("location.hostname", "按浏览器地址判定"),
    ]:
        ck(good in src, "保留：%s（%s）" % (good, why))

    # ★ 承载页**不许**自己再开一页（无手势 ⇒ 弹窗拦截 ⇒ 返回 null）
    ck("window.open(" not in code,
       "承载页不在页内再 window.open（无用户手势 ⇒ 必被弹窗拦截）")

    # ★ Python 侧：ext_mode 机制整体删除
    dsrc = open(os.path.join(ROOT, "app", "ui", "docker_desktop.py"),
                encoding="utf-8").read()
    ck("def probe_external_embeddable(" not in dsrc,
       "已删除：probe_external_embeddable（内嵌探测）")
    ck("ext_mode" not in dsrc.replace(
        "v1.2.20：删掉 ext_mode", "").replace(
        "这个探测与 ext_mode 机制整体失去意义", ""),
       "已删除：ext_mode 全部传递链")


# ---------------------------------------------------------------------------
# B 段：外网 ⇒ 桌面点图标 ⇒ 新页面显示配置的外网 URL，桌面不被顶掉
# ---------------------------------------------------------------------------
def case_ext_new_page():
    section("B 段：外网 ⇒ 桌面点图标 ⇒ **新页面**显示配置的外网 URL")
    ext_host = "ext.example.com"
    # ⚠️ 目标 URL 必须带**真实端口**：
    #   Chrome 禁用 9 等危险端口（ERR_UNSAFE_PORT）⇒ 目标页打不开 ⇒ 探针假红。
    #   ⇒ 这里的 ext_url 在 serve() 拿到真实端口后再拼。
    httpd, port = serve("")
    ext_url = "http://%s:%d/target" % (ext_host, port)
    shell_html = build_shell_html(5244, ext_url, ["nas.local"])
    Handler.shell_html = shell_html
    proc = None
    try:
        # ★ 承载页用**假域名**（不在 LAN_HOSTS、不属私网 ⇒ isLan() 判外网）
        resolver = "MAP %s 127.0.0.1:%d" % (ext_host, port)
        proc, dbgport = chrome_cdp("http://%s:%d/desktop" % (ext_host, port),
                                   resolver=resolver, wait=1.5)
        pages = list_pages(dbgport)
        ck(len(pages) >= 1, "B0 假桌面页已加载", "pages=%d" % len(pages))
        if not pages:
            return

        clicked = click_icon(dbgport, pages)
        ck(clicked, "B1 已在桌面图标上真实点击（模拟用户手势）")
        if not clicked:
            return

        # 等新 target 出现
        pages = []
        deadline = time.time() + 12
        while time.time() < deadline:
            pages = list_pages(dbgport)
            if len(pages) >= 2:
                break
            time.sleep(0.4)

        ck(len(pages) >= 2, "B2 承载页开在了**新** target（新浏览器页面）",
           "targets=%d %s" % (len(pages), [p["url"] for p in pages]))

        # 找出承载页那个 target（URL 变成目标 URL 的那个）
        new_idx = None
        for i, p in enumerate(pages):
            if "/target" in (p["url"] or ""):
                new_idx = i
                break
        ck(new_idx is not None,
           "B3 新 target 的 URL 是配置的外网 URL",
           "urls=%s" % [p["url"] for p in pages])
        if new_idx is None:
            return

        # 目标页真的渲染出来了
        txt, _ = eval_in(pages, new_idx,
                          "document.body ? document.body.innerText : ''")
        ck("TARGET_LOADED" in (txt or ""),
           "B4 新页面渲染的是目标应用本体", "txt=%r" % (txt or "")[:120])

        # ★★ 桌面没被顶掉：桌面页仍在，且其 URL 没变成目标 URL
        desk_idx = None
        for i, p in enumerate(pages):
            if i != new_idx:
                desk_idx = i
                break
        if desk_idx is not None:
            href, _ = eval_in(pages, desk_idx, "location.href")
            body, _ = eval_in(pages, desk_idx,
                               "document.body ? document.body.innerText : ''")
            ck("/desktop" in (href or ""),
               "B5 桌面页 URL 未被换掉（桌面**没被顶掉**）", "href=%r" % href)
            ck("DESKTOP_ALIVE" in (body or ""),
               "B6 桌面页内容仍在（桌面完好）", "body=%r" % (body or "")[:120])
    finally:
        stop(proc)
        httpd.shutdown()


# ---------------------------------------------------------------------------
# C 段：内网 ⇒ 桌面点图标 ⇒ 新页面显示内网地址（当前主机名 + 容器端口）
# ---------------------------------------------------------------------------
def case_lan_new_page():
    section("C 段：内网 ⇒ 桌面点图标 ⇒ **新页面**显示内网地址（容器端口）")
    lan_host = "nas.local"
    # 目标 URL 用 lan_host + 端口；承载页由同一个 host 提供 ⇒ 判定为内网
    # ⚠️ 容器端口用真实端口（Chrome 禁用 9 等危险端口 ⇒ 会假红）
    httpd, port = serve("")
    container_port = port
    shell_html = build_shell_html(container_port,
                                  "http://unused.example.com/target",
                                  [lan_host])
    Handler.shell_html = shell_html
    proc = None
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (lan_host, port)
        proc, dbgport = chrome_cdp("http://%s:%d/desktop" % (lan_host, port),
                                   resolver=resolver, wait=1.5)
        pages = list_pages(dbgport)
        if not pages:
            ck(False, "C0 假桌面页已加载", "pages=0")
            return

        clicked = click_icon(dbgport, pages)
        ck(clicked, "C1 已在桌面图标上真实点击（模拟用户手势）")
        if not clicked:
            return

        pages = []
        deadline = time.time() + 12
        while time.time() < deadline:
            pages = list_pages(dbgport)
            if len(pages) >= 2:
                break
            time.sleep(0.4)

        ck(len(pages) >= 2, "C2 内网也开在了**新** target",
           "targets=%d %s" % (len(pages), [p["url"] for p in pages]))

        newurl = ""
        for p in pages:
            if ":%d" % container_port in (p["url"] or ""):
                newurl = p["url"]
        ck(":%d" % container_port in newurl,
           "C3 新 target 的 URL 是内网地址（当前主机名 + 容器端口）",
           "newurl=%r" % newurl)
        ck("unused.example.com" not in newurl,
           "C4 内网时**没有**用外网 URL", "newurl=%r" % newurl)
    finally:
        stop(proc)
        httpd.shutdown()


# ---------------------------------------------------------------------------
# D 段：外网未配置 ⇒ 不跳走，显示提示
# ---------------------------------------------------------------------------
def case_ext_not_configured():
    section("D 段：外网未配置 URL ⇒ 不跳走，显示明确提示")
    ext_host = "ext.example.com"
    shell_html = build_shell_html(5244, "", ["nas.local"])
    httpd, port = serve(shell_html)
    proc = None
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (ext_host, port)
        proc, dbgport = chrome_cdp("http://%s:%d/desktop" % (ext_host, port),
                                   resolver=resolver, wait=1.5)
        pages = list_pages(dbgport)
        if not pages:
            ck(False, "D0 假桌面页已加载", "pages=0")
            return

        clicked = click_icon(dbgport, pages)
        ck(clicked, "D1 已在桌面图标上真实点击")
        if not clicked:
            return

        time.sleep(2.0)
        pages = list_pages(dbgport)
        # ★ 外网未配置 ⇒ 承载页**仍然开在新标签页**（那是 fnOS 桌面的行为，
        #   承载页管不了），但它**不跳走** ⇒ 停在承载页并显示提示。
        ck(len(pages) >= 2, "D2 承载页开在新标签页（fnOS 桌面的行为）",
           "targets=%d %s" % (len(pages), [p["url"] for p in pages]))

        # 承载页自己仍在 ⇒ 查它的提示文案
        shell_idx = None
        for i, p in enumerate(pages):
            if "/shell" in (p["url"] or ""):
                shell_idx = i
                break
        if shell_idx is not None:
            msg, _ = eval_in(pages, shell_idx,
                              "document.getElementById('msgText') ? "
                              "document.getElementById('msgText').textContent : ''")
            ck("外网" in (msg or ""), "D3 承载页显示「外网未配置」提示",
               "msg=%r" % (msg or ""))
            href, _ = eval_in(pages, shell_idx, "location.href")
            ck("/target" not in (href or ""),
               "D4 外网未配置时**没有**跳到目标", "href=%r" % href)
        else:
            ck(False, "D3 承载页仍在（显示提示）", "urls=%s"
               % [p["url"] for p in pages])
    finally:
        stop(proc)
        httpd.shutdown()


# ---------------------------------------------------------------------------
# E 段：反向验证 —— 目标页本身可访问（排除「跳过去也是坏的」）
# ---------------------------------------------------------------------------
def case_reverse_target_ok():
    section("E 段：反向验证（防假绿）")
    ext_host = "ext.example.com"
    httpd, port = serve(build_shell_html(5244, "", ["nas.local"]))
    proc = None
    try:
        resolver = "MAP %s 127.0.0.1:%d" % (ext_host, port)
        proc, dbgport = chrome_cdp("http://%s:%d/target" % (ext_host, port),
                                   resolver=resolver, wait=1.5)
        pages = list_pages(dbgport)
        if not pages:
            ck(False, "E1 目标页本身可访问", "pages=0")
            return
        txt, _ = eval_in(pages, 0,
                          "document.body ? document.body.innerText : ''")
        ck("TARGET_LOADED" in (txt or ""),
           "E1 目标页本身可访问（排除目标页坏的混淆）", "txt=%r" % (txt or "")[:80])
    finally:
        stop(proc)
        httpd.shutdown()


def main():
    print("v1.2.20 极简承载页验收（外网/内网 ⇒ 都以新浏览器页面打开）")
    case_source_minimal()
    case_ext_new_page()
    case_lan_new_page()
    case_ext_not_configured()
    case_reverse_target_ok()
    print("\n" + "=" * 76)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    for f in FAILURES:
        print("  ❌ %s" % f)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
