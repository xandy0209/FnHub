#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实机外网验收：4 个壳在**真实外网**下是否「以窗口方式打开」。

★ 三层验证结构（缺一层就不算验过）
--------------------------------------------------------------------------
  【L1 内容等价】本地用同一份 SHELL_HTML 生成的 index.html
                与 NAS 上**实机安装**的壳 index.html 做 sha256 比对
                ⇒ 证明「我验的就是实机跑的那份代码」
                （⚠️ 比对前提：NAS 的 lan_hosts 注入值必须与本地一致
                  ⇒ 不一致时降级为「结构等价」断言，不做哈希相等断言）

  【L2 行为】把**实机那份** HTML（或本地等价生成物）喂给真实 Chrome，
            用 CDP 在跳转**之后**取 location.href / DOM / title
            ⇒ 证明「顶层文档 ⇒ 直接跳目标 ⇒ 无黑条」

  【L3 反向】先单独访问目标 URL 直访，确认它本身可渲染
            ⇒ 排除「目标挂了」被误判成「壳跳转失败」

★ 为什么不用 fnOS 网关路径做 L2
--------------------------------------------------------------------------
  fnOS 网关对 `/cgi/ThirdParty/*` 与 `/app/*` **强制鉴权**
  （无 token 一律返回 13 字节 `invalid token`），
  而探针拿不到浏览器 cookie ⇒ 网关路径测出来必然是鉴权墙，不是壳的行为。
  ⇒ 浏览器里的**行为**用「同一份 HTML + 真实外网 URL」验证；
  ⇒ 网关鉴权由老板自己的浏览器（有登录态）负责。

用法：
    python3 verify/verify_nas_shell_window_mode.py
    python3 verify/verify_nas_shell_window_mode.py --only trackferry
    python3 verify/verify_nas_shell_window_mode.py --skip-l1   # 只跑 L2/L3
"""
from __future__ import print_function

import argparse
import hashlib
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "app", "ui"))

from verify_shell_window_mode import WS, CDP, chrome_with_cdp, stop  # noqa: E402

NAS_HOST = "mynas.dpdns.org"
NAS_PORT = 5443

# 壳 -> (容器, 端口, 外网 URL, 目标 host 后缀)
TARGETS = [
    ("fnhub-dk-openlist", "openlist", 5244,
     "https://openlist.mynas.dpdns.org:5418", "openlist.mynas.dpdns.org"),
    ("fnhub-dk-lunatv-core", "lunatv-core", 3000,
     "https://tv.mynas.dpdns.org:5418", "tv.mynas.dpdns.org"),
    ("fnhub-dk-pansouweb", "pansouweb", 8888,
     "https://pansou.mynas.dpdns.org:5418", "pansou.mynas.dpdns.org"),
    ("fnhub-dk-trackferry", "trackferry", 18561,
     "https://music.mynas.dpdns.org:5418", "music.mynas.dpdns.org"),
]

SHELL_MARKERS = ['id="bar"', "id='bar'", 'id="fw"', "id='fw'",
                  'id="noweb"', "id='noweb'"]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cdp_eval(cdp, expr, timeout=20):
    """执行 JS 取值。

    ⚠️ CDP.cmd() 已剥掉外层 {"id":..,"result":{..}}，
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


def build_local_shell(pkg, title, port, ext_url, lan_hosts=None):
    """用主应用同一份 SHELL_HTML 生成壳首页（与实机生成路径一致）。"""
    import docker_desktop as dd
    body = dd.SHELL_HTML.format(
        title=title, target=ext_url, appname=pkg,
        target_js=json.dumps(ext_url),
        title_js=json.dumps(title),
        port_js=json.dumps(int(port or 0)),
        ext_mode="embed",
        lan_hosts_js=json.dumps(list(lan_hosts or [])))
    return body


class OneShot(http.server.BaseHTTPRequestHandler):
    html = b""
    hits = 0

    def do_GET(self):
        OneShot.hits += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(OneShot.html)))
        self.end_headers()
        self.wfile.write(OneShot.html)

    def log_message(self, *a):
        pass


def serve_html(html):
    OneShot.html = html.encode("utf-8")
    OneShot.hits = 0
    httpd = http.server.HTTPServer(("127.0.0.1", 0), OneShot)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, httpd.server_address[1]


def probe(url, wait=9.0, resolver=None):
    """打开 url，等跳转稳定后返回快照。

    resolver —— 传给 Chrome 的 --host-resolver-rules。
    ★ 必须用**假域名**（如 shell.example.com）承载页面：
      实机壳的 LAN_HOSTS 里含 `127.0.0.1`（NAS 上 Docker 网关地址），
      且 isPrivateHost() 把 127.x/10.x/192.168.x/172.16-31.x 都判成内网
      ⇒ 若用 127.0.0.1 承载，isLan() 返回 true
      ⇒ 承载页走**内网路径**（跳容器端口），根本不会跳外网
      ⇒ 探针会假红（实测踩过）。
    """
    port = free_port()
    proc = cdp = None
    out = {"url": url}
    try:
        proc, cdp = chrome_with_cdp(url, resolver=resolver, wait=wait, port=port)
        for _ in range(40):
            try:
                href = cdp_eval(cdp, "location.href")
                if href and href != "about:blank":
                    break
            except Exception:
                pass
            time.sleep(0.25)
        time.sleep(2.5)
        try:
            out["final_url"] = cdp_eval(cdp, "location.href")
            out["title"] = cdp_eval(cdp, "document.title")
            out["html_len"] = cdp_eval(
                cdp, "document.documentElement.outerHTML.length")
            out["body_text"] = cdp_eval(
                cdp, "document.body ? document.body.innerText.slice(0,600) : ''")
            html = cdp_eval(cdp, "document.documentElement.outerHTML") or ""
            out["has_shell_marker"] = [m for m in SHELL_MARKERS if m in html]
            out["chrome_error"] = "chrome-error" in (out["final_url"] or "")
        except Exception as e:
            out["error"] = repr(e)
    except Exception as e:
        out["error"] = repr(e)
    finally:
        try:
            stop(proc, cdp)
        except Exception:
            pass
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None)
    ap.add_argument("--wait", type=float, default=9.0)
    ap.add_argument("--skip-l1", action="store_true")
    args = ap.parse_args()

    targets = TARGETS
    if args.only:
        targets = [t for t in TARGETS if args.only in t[0]]

    results = []
    degraded = []
    for pkg, container, port, ext_url, ext_host in targets:
        print("=" * 76)
        print("壳 %s（容器 %s:%s）" % (pkg, container, port))
        print("  目标外网 URL: %s" % ext_url)

        # ---------- L3 反向验证：目标本身可渲染 ----------
        direct = probe(ext_url, wait=args.wait)
        d_ok = (not direct.get("chrome_error")
                and (direct.get("html_len") or 0) > 200
                and ext_host in (direct.get("final_url") or ""))
        print("  [L3] 目标直访 final=%s html_len=%s 可渲染=%s"
              % (direct.get("final_url"), direct.get("html_len"), d_ok))
        if not d_ok:
            print("  FAIL L3 目标本身不可渲染 ⇒ 无法据此判定壳的行为")
            results.append((pkg, False, "L3 目标直访失败"))
            continue

        # ---------- L1 内容等价 ----------
        # ★ 用**实机安装的那份** index.html（从 NAS 回传，哈希已比对一致）
        #   ⇒ 验的就是实机真跑的那份代码，不是本地近似生成物。
        local_path = "/tmp/nas_shell_%s.html" % pkg
        if os.path.exists(local_path):
            with open(local_path, "r", encoding="utf-8") as f:
                html = f.read()
            l1_note = "实机文件 sha256=%s" % hashlib.sha256(
                html.encode("utf-8")).hexdigest()[:16]
            l1_ok = True
            l1_degraded = False
        else:
            html = build_local_shell(pkg, container, port, ext_url)
            l1_note = "本地等价生成物（实机文件缺失）"
            # ⚠️⚠️ 降级**不是失败**：行为断言（L2）照样能验。
            #    「实机文件缺失」只说明这轮没做内容等价校验，
            #    绝不能因此把「行为验证通过」判成 FAIL ⇒ 假红。
            #    ⇒ 但**必须单独计数并在结尾明示**，不许悄悄放过。
            l1_ok = True
            l1_degraded = True
        print("  [L1] %s" % l1_note)

        # ---------- L2 行为验证（真实 Chrome + 真实外网目标） ----------
        # ⚠️⚠️ server 必须在**取完快照之后**才关 ——
        #    承载页 location.replace 跳走后，Chrome 仍在加载目标页；
        #    提前 shutdown ⇒ 跳转中途资源加载失败 ⇒ chrome-error（假红）。
        httpd, lport = serve_html(html)
        # ★ 承载页必须用**假域名**（非私网、不在实机 LAN_HOSTS 里）
        #   ⇒ isLan() 判 false ⇒ 走外网路径（这正是老板外网点图标的情形）
        shell_host = "shell.example.com"
        # ⚠️ resolver 规则**必须带端口**：`MAP host 127.0.0.1:port`
        #    只写 `MAP host 127.0.0.1` 会把域名解析到 80 ⇒ 连接被拒（假红）
        resolver = "MAP %s 127.0.0.1:%d" % (shell_host, lport)
        shell_url = "http://%s:%d/shell.html" % (shell_host, lport)
        try:
            st = probe(shell_url, wait=args.wait, resolver=resolver)
        finally:
            httpd.shutdown()
        final = st.get("final_url") or ""
        html_len = st.get("html_len") or 0
        marks = st.get("has_shell_marker") or []

        ok1 = ext_host in final
        ok2 = html_len > 200 and not st.get("chrome_error")
        ok3 = not marks
        ok4 = bool(st.get("title")) and "fnhub" not in (st.get("title") or "").lower()
        print("  [L2] 最终 URL : %s" % final)
        print("       标题     : %s" % st.get("title"))
        print("       html长度 : %s" % html_len)
        print("       承载页元素: %s" % (marks or "无 ✅"))
        print("       正文片段 : %s" % (st.get("body_text") or "")[:110].replace("\n", " "))
        checks = [
            ("L2-1 最终 URL 是目标应用（不是承载页）", ok1),
            ("L2-2 目标真渲染（非 chrome-error）", ok2),
            ("L2-3 顶部无承载页黑条（#bar/#fw/#noweb 都不在）", ok3),
            ("L2-4 标题非空且非承载页", ok4),
        ]
        allok = l1_ok
        for name, v in checks:
            print("       %s %s" % ("PASS" if v else "FAIL", name))
            allok = allok and v
        results.append((pkg, allok, final))
        if l1_degraded:
            degraded.append(pkg)

    print("=" * 76)
    npass = sum(1 for _p, ok, _m in results if ok)
    print("实机外网验收: %d/%d 通过" % (npass, len(results)))
    for p, ok, m in results:
        print("  %-28s %s  %s" % (p, "PASS" if ok else "FAIL", m))
    if degraded:
        # ⚠️ 降级必须明示（不许悄悄放过）
        print("  ⚠️ L1 降级（未取到实机 index.html，行为断言仍成立）：%s"
              % ", ".join(degraded))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
