#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成 v1.1.107 → v1.1.108 前后对比图（滚动条从「整页最右侧」移到「标签栏下方」）

【对比什么】
  左：v1.1.107（整页滚动）—— 滚动 500px 后，标题栏与标签栏**一起滚走**，
      只剩一片内容区；滚动条在最右侧贯穿全窗。
  右：v1.1.108（内容区独立滚动）—— 滚动 500px 后，标题栏 + 标签栏**纹丝不动**，
      滚动条出现在标签栏正下方。

【做法】
  用 git show 取 v1.1.107 的 index.html / app.css 到临时目录，
  起两个静态服务分别渲染，最后并排拼接 + 红框标注关键差异。
"""
import os
import re
import shutil
import subprocess
import socket
import sys
import tempfile
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
OUT = os.path.join(ROOT, "docs", "shots", "v1.1.108_scroll_compare.png")
OLD_TAG = "v1.1.107"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def serve(directory):
    """在随机空闲端口上起一个静态服务，目录 = directory"""
    port = free_port()

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=directory, **kw)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", port), H)
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


def materialise_old(tmpdir):
    """把 v1.1.107 的 index.html + static 资源还原到临时目录"""
    dst = os.path.join(tmpdir, "old")
    shutil.copytree(UI, dst)
    for rel in ("index.html",):
        blob = subprocess.check_output(["git", "-C", ROOT, "show", "%s:app/ui/%s" % (OLD_TAG, rel)])
        with open(os.path.join(dst, rel), "wb") as fh:
            fh.write(blob)
    css_rel = "static/css/app.css"
    blob = subprocess.check_output(["git", "-C", ROOT, "show", "%s:app/ui/%s" % (OLD_TAG, css_rel)])
    with open(os.path.join(dst, css_rel), "wb") as fh:
        fh.write(blob)
    js_rel = "static/js/app.js"
    blob = subprocess.check_output(["git", "-C", ROOT, "show", "%s:app/ui/%s" % (OLD_TAG, js_rel)])
    with open(os.path.join(dst, js_rel), "wb") as fh:
        fh.write(blob)
    return dst


def render(page, url, shot_top, shot_scrolled):
    page.goto(url, wait_until="load")
    page.wait_for_timeout(900)
    page.evaluate(
        """() => {
            const st = document.createElement('style');
            st.id = '__probe_hide_toast';
            st.textContent = '.toast{display:none !important;}';
            document.head.appendChild(st);
        }"""
    )
    page.wait_for_timeout(200)
    page.screenshot(path=shot_top)
    # 滚 500px：旧版滚整页，新版滚内容区 —— 都用同一个动作，真实反映差异
    page.evaluate(
        """() => {
            const c = document.querySelector('.content-scroll');
            if (c) { c.scrollTop = 500; }
            else { window.scrollTo(0, 500); }
        }"""
    )
    page.wait_for_timeout(400)
    page.screenshot(path=shot_scrolled)


def annotate(path, boxes, labels):
    from PIL import Image, ImageDraw
    img = Image.open(path).convert("RGB")
    d = ImageDraw.Draw(img)
    for (x1, y1, x2, y2), color in boxes:
        d.rectangle([x1, y1, x2, y2], outline=color, width=3)
    try:
        from PIL import ImageFont
        font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", 17)
    except Exception:
        font = None
    for (x, y), text in labels:
        d.text((x, y), text, fill="#d92d20", font=font)
    img.save(path)


def main():
    from playwright.sync_api import sync_playwright

    tmpdir = tempfile.mkdtemp(prefix="fnhub_v1108_")
    try:
        old_dir = materialise_old(tmpdir)
        new_dir = UI
        old_port, old_srv = serve(old_dir)
        new_port, new_srv = serve(new_dir)

        old_top = os.path.join(tmpdir, "old_top.png")
        old_scroll = os.path.join(tmpdir, "old_scrolled.png")
        new_top = os.path.join(tmpdir, "new_top.png")
        new_scroll = os.path.join(tmpdir, "new_scrolled.png")

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 820})
            render(page, "http://127.0.0.1:%d/index.html" % old_port, old_top, old_scroll)
            render(page, "http://127.0.0.1:%d/index.html" % new_port, new_top, new_scroll)
            browser.close()

        old_srv.shutdown()
        new_srv.shutdown()

        from PIL import Image, ImageDraw

        def load(p):
            return Image.open(p).convert("RGB")

        a = load(old_scroll)
        b = load(new_scroll)
        W = a.width + b.width + 30
        H = max(a.height, b.height) + 46
        canvas = Image.new("RGB", (W, H), "#ffffff")
        canvas.paste(a, (0, 46))
        canvas.paste(b, (a.width + 30, 46))
        d = ImageDraw.Draw(canvas)
        try:
            from PIL import ImageFont
            font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", 19)
        except Exception:
            font = None
        d.text((10, 12), "v1.1.107（旧）整页滚动：滚动 500px 后标题栏+标签栏一起滚走，滚动条贯穿全窗",
               fill="#57606a", font=font)
        d.text((a.width + 40, 12), "v1.1.108（新）内容区独立滚动：滚动 500px 后标题栏+标签栏纹丝不动，滚动条在标签栏下方",
               fill="#1a7f37", font=font)

        # 红框标注：新版「标题栏+标签栏固定区域」与「内容区滚动条位置」
        d.rectangle([b.width and 0 or 0, 46, 0, 46], outline=None)
        bx = a.width + 30
        d.rectangle([bx + 1, 46, bx + b.width - 2, 46 + 110], outline="#1a7f37", width=3)
        d.rectangle([bx + b.width - 16, 46 + 100, bx + b.width - 2, 46 + 300],
                    outline="#1a7f37", width=3)

        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        canvas.save(OUT)
        print("对比图已生成：%s" % OUT)
        print("  尺寸：%dx%d" % canvas.size)
        return 0
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
