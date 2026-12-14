#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.21 专项回归：Docker 应用列表显示「已配置的外网地址」。

★ 老板需求（2026-12-08）
--------------------------------------------------------------------------
  「Docker 应用发布后在列表中显示所配置的外网地址。」

★ 验收判据
--------------------------------------------------------------------------
  ① 已发布的应用 ⇒ 列表里出现「外网地址」行 + 显示**实际配置的地址**
  ② 已发布但未配地址 ⇒ 显示「外网地址：未配置」（不留空让人猜）
  ③ 未发布的应用 ⇒ **不重复显示**（下方已有可编辑的「外网 URL」输入框）
  ④ 长地址不撑破卡片 ⇒ 窄屏下按钮仍在可视区（规则 80 同款坑）
  ⑤ 伪协议（javascript:/data:/file:）不得渲染成可点链接

★ 为什么走真实链路而不是直接调 render()
--------------------------------------------------------------------------
  render() 是 IIFE 私有函数 ⇒ 无法从外部调用。
  ⇒ 本探针起一个 mock 后端（提供 api/docker/apps + 真实静态资源），
     在真实页面里加载**真实的** app.js / docker-desktop.js，
     由真实的 load() → api() → render() 驱动渲染。
  ⇒ 断言的是**真实产物**，不是复制粘贴的模板。

★ 数据来源说明
--------------------------------------------------------------------------
  externalUrl 由 fnhub_server.py 从**已安装壳的 ui/external_url** 读取
  ⇒ 本探针构造该字段验证**渲染层**；
  数据来源可靠性由 verify_app_service_type.py 等其它探针覆盖。
"""
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

def _safe_unlink(path):
    """删文件；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时文件）。
    """
    try:
        if os.path.exists(path) or os.path.islink(path):
            os.unlink(path)
    except BaseException:
        pass


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
UI = os.path.join(ROOT, "app", "ui")
JS = os.path.join(UI, "static", "js", "docker-desktop.js")
CSS = os.path.join(UI, "static", "css", "app.css")

PASS = []
FAIL = []


def ck(cond, name, detail=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("PASS" if cond else "FAIL", name,
                       ("  — " + str(detail)[:300]) if detail else ""))
    return bool(cond)


def section(t):
    print("\n=== %s ===" % t)


ITEMS = [
    {"id": "c1", "name": "openlist", "image": "openlistteam/openlist:latest",
     "state": "running", "status": "Up 3 days", "published": True,
     "pkgName": "fnhub-dk-openlist", "suggestPort": 5244,
     "ports": [{"public": "5244", "private": "5244", "type": "tcp"}],
     "externalUrl": "https://openlist.mynas.dpdns.org:5418"},
    {"id": "c2", "name": "trackferry", "image": "madrays/trackferry:latest",
     "state": "running", "status": "Up 3 days", "published": True,
     "pkgName": "fnhub-dk-trackferry", "suggestPort": 8080,
     "ports": [{"public": "8080", "private": "8080", "type": "tcp"}],
     "externalUrl": ""},
    {"id": "c3", "name": "pansouweb", "image": "ghcr.io/fish2018/pansou-web:latest",
     "state": "running", "status": "Up 1 day", "published": False,
     "pkgName": "fnhub-dk-pansouweb", "suggestPort": 3000,
     "ports": [{"public": "3000", "private": "3000", "type": "tcp"}],
     "externalUrl": "https://pansou.mynas.dpdns.org:5418"},
    {"id": "c4", "name": "longurl", "image": "img:latest", "state": "running",
     "status": "Up", "published": True, "pkgName": "fnhub-dk-longurl",
     "suggestPort": 9999, "ports": [],
     "externalUrl": "https://a-very-long-external-domain-name-for-overflow-test."
                    "example.com:8443/" + "segment/" * 12},
]

MIME = {".html": "text/html; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".svg": "image/svg+xml", ".ico": "image/x-icon"}


class MockHandler(http.server.BaseHTTPRequestHandler):
    """提供 api/docker/apps + 真实静态资源。"""

    def log_message(self, *a):
        pass

    def _json(self, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _file(self, rel):
        p = os.path.normpath(os.path.join(UI, rel.lstrip("/")))
        if not p.startswith(UI) or not os.path.isfile(p):
            self.send_error(404)
            return
        with open(p, "rb") as f:
            b = f.read()
        ext = os.path.splitext(p)[1].lower()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/docker/apps":
            return self._json({"success": True, "available": True,
                               "count": len(ITEMS), "items": ITEMS,
                               "hiddenCount": 0, "hidden": []})
        if path == "/api/config":
            return self._json({"success": True, "config": {}})
        if path in ("/", "/index.html"):
            return self._file("index.html")
        return self._file(path)


# ---------------------------------------------------------------------------
# 1) 静态：源码层断言
# ---------------------------------------------------------------------------
section("静态检查（源码层）")
with open(JS, "r", encoding="utf-8") as f:
    js = f.read()
with open(CSS, "r", encoding="utf-8") as f:
    css = f.read()

ck("function extAddrRow(" in js, "JS 存在 extAddrRow 函数")
ck(js.count("extAddrRow(it.externalUrl)") == 1,
   "extAddrRow 只在 published 分支调用一次", js.count("extAddrRow(it.externalUrl)"))
ck("(published ? extAddrRow(it.externalUrl) : '')" in js,
   "JS 在 published 分支调用 extAddrRow（未发布不重复显示）")
ck(".di-ext-addr {" in css, "CSS 存在 .di-ext-addr 样式")
ck(".di-ext-addr-url {" in css, "CSS 存在 .di-ext-addr-url 样式")
ck("overflow-wrap: anywhere" in css and "word-break: break-all" in css,
   "CSS 允许长地址折行（防撑破卡片）")

m = re.search(r"function extAddrRow\(url\) \{(.*?)\n  \}", js, re.S)
body = m.group(1) if m else ""
ck("http://" in body and "https://" in body and "indexOf" in body,
   "extAddrRow 前端有协议白名单（只渲染 http/https）")

# ---------------------------------------------------------------------------
# 2) 浏览器：真实链路渲染
# ---------------------------------------------------------------------------
section("浏览器渲染（真实 load() → api() → render() 链路）")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    ck(False, "playwright 可用")
    sync_playwright = None

if sync_playwright:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", port), MockHandler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    time.sleep(0.5)

    CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=CHROME, headless=True,
                                         args=["--no-sandbox", "--disable-dev-shm-usage"])
            for vw in (1600, 980, 760):
                page = browser.new_page(viewport={"width": vw, "height": 1000})
                errs = []
                page.on("pageerror", lambda e: errs.append(str(e)))
                page.goto(base + "/", wait_until="domcontentloaded", timeout=30000)
                # 🔴 v1.2.21 探针坑：必须先切到「系统工具」标签页。
                #    CSS 是 `.panel { display:none }` + `.panel.active { display:block }`
                #    ⇒ 不切 tab 的话整个 #panel-tools 是 display:none
                #    ⇒ 里面的元素没有布局 ⇒ Playwright 的 bounding_box()
                #       返回 None（不是 0）⇒ 断言会抛 TypeError。
                #    ⇒ 走**真实**的点击路径（app.js 的 switchTab），
                #       它自己会触发 FnHubDockerDesktop.ensure()。
                try:
                    page.click('.tab[data-tab="tools"]', timeout=10000)
                except Exception as e:
                    ck(False, "[vw=%d] 能切到「系统工具」标签页" % vw, e)
                # 等真实渲染出卡片（可见）
                try:
                    page.wait_for_selector(".docker-item", state="visible", timeout=15000)
                except Exception as e:
                    ck(False, "[vw=%d] 真实链路渲染出可见的卡片" % vw, e)
                # 兜底：再触发一次真实 load()
                page.evaluate("""() => {
                    if (window.FnHubDockerDesktop &&
                        window.FnHubDockerDesktop.ensure) {
                        window.FnHubDockerDesktop.ensure();
                    }
                }""")
                try:
                    page.wait_for_selector(".docker-item", state="visible", timeout=15000)
                except Exception:
                    pass
                page.wait_for_timeout(600)

                items = page.query_selector_all(".docker-item")
                ck(len(items) == 4, "[vw=%d] 真实链路渲染出 4 个应用卡片" % vw,
                   len(items))
                if len(items) != 4:
                    page.close()
                    continue

                # ① 已发布 + 有地址
                a0 = items[0].query_selector(".di-ext-addr")
                ck(a0 is not None, "[vw=%d] ① 已发布项有「外网地址」行" % vw)
                if a0:
                    u = a0.query_selector(".di-ext-addr-url")
                    ck(u is not None and "openlist.mynas.dpdns.org:5418" in u.inner_text(),
                       "[vw=%d] ① 显示实际配置的外网地址" % vw,
                       u.inner_text() if u else None)
                    ck(u is not None and u.get_attribute("target") == "_blank"
                       and u.get_attribute("rel") == "noopener",
                       "[vw=%d] ① 链接新标签页打开 + noopener" % vw)

                # ② 已发布 + 未配置
                a1 = items[1].query_selector(".di-ext-addr")
                ck(a1 is not None and "未配置" in a1.inner_text(),
                   "[vw=%d] ② 已发布未配置 ⇒ 显示「未配置」" % vw,
                   a1.inner_text() if a1 else None)
                ck(a1 is not None and a1.query_selector(".di-ext-addr-url") is None,
                   "[vw=%d] ② 未配置时不渲染可点链接" % vw)

                # ③ 未发布
                a2 = items[2].query_selector(".di-ext-addr")
                ck(a2 is None, "[vw=%d] ③ 未发布项**不显示**外网地址行" % vw)
                ck(items[2].query_selector(".di-ext-url") is not None,
                   "[vw=%d] ③ 未发布项仍有「外网 URL」输入框" % vw)

                # ④ 长地址不撑破
                a3 = items[3].query_selector(".di-ext-addr")
                btn = items[3].query_selector(".di-action .btn")
                ck(a3 is not None and btn is not None,
                   "[vw=%d] ④ 长地址用例有外网地址行 + 操作按钮" % vw,
                   "ext=%s btn=%s" % (bool(a3), bool(btn)))
                if a3 and btn:
                    # ⚠️ bounding_box() 对**不可见**元素返回 None（不是 0 字典）
                    #    ⇒ 必须先守卫，否则 bb["x"] 会抛 TypeError。
                    bb = btn.bounding_box()
                    ck(bb is not None,
                       "[vw=%d] ④ 长地址下按钮有几何信息（可见）" % vw, bb)
                    if bb:
                        ck(bb["x"] + bb["width"] <= vw + 1,
                           "[vw=%d] ④ 长地址下按钮仍在可视区（右 %.0f ≤ %d）"
                           % (vw, bb["x"] + bb["width"], vw), bb)
                    ab = a3.bounding_box()
                    ck(ab is not None and ab["x"] + ab["width"] <= vw + 1,
                       "[vw=%d] ④ 外网地址行不超出视口（右 %.0f ≤ %d）"
                       % (vw, (ab["x"] + ab["width"]) if ab else -1, vw), ab)
                    # 卡片本身也不能超出视口（整卡反向溢出 ⇒ 按钮被挤出）
                    ib = items[3].bounding_box()
                    ck(ib is not None and ib["x"] + ib["width"] <= vw + 1,
                       "[vw=%d] ④ 长地址下整卡不超出视口" % vw, ib)

                ck(not errs, "[vw=%d] 无 JS 异常" % vw, errs)
                page.close()
            browser.close()
    finally:
        httpd.shutdown()

# ---------------------------------------------------------------------------
# 3) 伪协议防御（函数级）
# ---------------------------------------------------------------------------
section("伪协议防御（函数级）")
node_script = """
const fs=require('fs');
const src=fs.readFileSync(%r,'utf8');
const m=src.match(/function extAddrRow\\(url\\) \\{[\\s\\S]*?\\n  \\}/);
if(!m){console.log('NOFUNC');process.exit(2);}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
const fn=new Function('esc', m[0]+'; return extAddrRow;')(esc);
const out=[];
for (const v of ['javascript:alert(1)','data:text/html,<h1>x','file:///etc/passwd']) {
  const r=fn(v);
  out.push((r.includes('<a ')||!r.includes('未配置'))?'BAD':'OK');
}
console.log(out.join(','));
""" % JS
with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
    f.write(node_script)
    tmp = f.name
r = subprocess.run(["node", tmp], capture_output=True, text=True, timeout=60)
_safe_unlink(tmp)
ck(r.stdout.strip() == "OK,OK,OK",
   "⑤ 伪协议 javascript:/data:/file: 均不渲染为链接",
   r.stdout.strip() + " " + r.stderr.strip()[:200])

print("\n===== 结果：%d 通过 / %d 失败 =====" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：")
    for f in FAIL:
        print("  -", f)
sys.exit(1 if FAIL else 0)
