#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
截图：v1.1.106 vs v1.1.107 标签栏顶部空白 + 标题栏图标 前后对比

用法：python3 verify/shot_v1107_compare.py
产出：/tmp/fnhub_v107_compare.png

【为什么用截图而不是只报数字】
老板对「视觉是否变小」是直接看图的感受；数字（146.42 → 132.83）只说明事实，
对比图才能让他一眼确认「到位了 / 还差点」。
"""
import os
import re
import shutil
import sys
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

OUT = "/tmp/fnhub_v107_compare.png"
BASE_UI = "/tmp/_fs_base_ui"      # v1.1.106（改前的 CSS）
NEW_UI = "/tmp/_fs_new_ui"        # v1.1.107（当前 CSS）


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def serve(directory):
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=directory, **kw)

        def log_message(self, *a):
            pass

    port = free_port()
    httpd = socketserver.TCPServer(("127.0.0.1", port), H)
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


def copy_ui(dest):
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(UI, dest, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def make_base():
    """把 CSS 回退成 v1.1.106 的状态（删掉 :not(.topbar) 覆盖 + 恢复死代码）。"""
    copy_ui(BASE_UI)
    p = os.path.join(BASE_UI, "static", "css", "app.css")
    s = open(p, encoding="utf-8").read()
    s = re.sub(r"\.wrap:not\(\.topbar\)\s*\{[^}]*padding-top:\s*12px;[^}]*\}", "", s)
    open(p, "w", encoding="utf-8").write(s)
    return s


def main():
    from playwright.sync_api import sync_playwright

    base_css = make_base()
    copy_ui(NEW_UI)
    print("base css 长度:", len(base_css))
    print("new  css 长度:", len(open(os.path.join(NEW_UI, "static", "css", "app.css"),
                                     encoding="utf-8").read()))

    p1, h1 = serve(BASE_UI)
    p2, h2 = serve(NEW_UI)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": 900, "height": 520},
                                      color_scheme="light")
            page = ctx.new_page()

            def shot(url, path):
                page.goto(url, wait_until="load")
                page.wait_for_timeout(1200)
                # 屏蔽浮层（记忆铁律 50）
                page.evaluate(
                    """() => {
                        const st = document.createElement('style');
                        st.textContent = '.toast{display:none !important;}';
                        document.head.appendChild(st);
                    }"""
                )
                page.wait_for_timeout(200)
                page.screenshot(path=path, clip={"x": 0, "y": 0, "width": 900, "height": 320})

            shot("http://127.0.0.1:%d/index.html" % p1, "/tmp/_v106.png")
            shot("http://127.0.0.1:%d/index.html" % p2, "/tmp/_v107.png")

            browser.close()

        # 拼接对比图
        from PIL import Image
        a = Image.open("/tmp/_v106.png")
        b = Image.open("/tmp/_v107.png")
        gap = 16
        w = a.width + b.width + gap
        h = max(a.height, b.height)
        canvas = Image.new("RGB", (w, h), (255, 255, 255))
        canvas.paste(a, (0, 0))
        canvas.paste(b, (a.width + gap, 0))
        canvas.save(OUT)
        print("对比图:", OUT, canvas.size)
    finally:
        for h in (h1, h2):
            try:
                h.shutdown()
            except Exception:
                pass
        shutil.rmtree(BASE_UI, ignore_errors=True)
        shutil.rmtree(NEW_UI, ignore_errors=True)
        for f in ("/tmp/_v106.png", "/tmp/_v107.png"):
            if os.path.exists(f):
                os.remove(f)


if __name__ == "__main__":
    main()
