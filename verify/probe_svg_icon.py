#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Docker 桌面图标：SVG-only 应用（MusicHub）不再退化成纯蓝占位图 —— 探针。

背景（老板 2026-12-18 反馈）
--------------------------
「musichub 发布到桌面的图标怎么是一个空白的蓝色图片呢？」

实测根因（NAS 192.168.5.8:9982 = 容器 musichub，宿主 9982 → 容器 8787）：
  · 该容器是 Vite SPA，首页 <head> 里**只有一个**图标声明：
        <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  · 没有 favicon.ico、没有 apple-touch-icon.png、没有任何 PNG；
    favicon.ico / apple-touch-icon.png / manifest.json / 各种图标路径
    **全部返回 200 + text/html**（SPA 兜底 index.html，1062 字节）
  · 老逻辑（v1.2.67 及以前）遇到 SVG 一律「无法光栅化，跳过继续找」
    ⇒ 什么都抓不到 ⇒ build_shell_fpk 降级成 make_placeholder_icon()
    = 16×16 纯色 (120,160,240) 蓝色方块 ⇒ 桌面上就是一张空白蓝图。

v1.2.68 修法
------------
新增 app/ui/svg_icon.py：纯标准库 SVG → PNG 光栅化（NAS 没有 rsvg/cairo/PIL）。
fetch_container_icon 在「直接候选」与「HTML <link> 解析」两处遇到 SVG 都先尝试
光栅化；解析不了（无 viewBox / 无尺寸 / 不支持的语法）才像以前一样跳过。

本探针覆盖
----------
A. svg_icon 模块单元：真实 MusicHub favicon（256 全尺寸）+ 基础图元/渐变/描边/
   变换/非方形留边/半透明/style/非法输入
B. fetch_container_icon 集成（本地 HTTP server 模拟真实容器）：
   SPA 全路径回 HTML + 仅有 /favicon.svg → 能拿到 256 PNG，note 含 SVG
   直接候选 /favicon.svg 也走 SVG→PNG；解析不了的 SVG 仍跳过继续找
   build_icon_pair → 256/64 尺寸正确且不是纯色占位图；写进 fpk 的也是真图标
C. 变异测试（防假绿，子进程隔离）：
   M1 关闭 SVG 光栅化（退回旧行为）⇒ B1/B2/B4 红
   M2 去掉圆角 ⇒ A1 圆角透明断言红
   M3 破坏 url(#id) 渐变解析 ⇒ A1 背景橙色断言 + A6 渐变断言红
   M4 只关闭 HTML 解析段的 SVG ⇒ B1 红（B2 仍绿，证明两段各自被测）

跑法：
    python3 verify/probe_svg_icon.py
"""
import http.server
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

# 与 NAS 上真实 /favicon.svg 逐字一致（2026-12-18 从 192.168.5.8:9982 抓取）
MUSICHUB_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">\n'
    '  <defs>\n'
    '    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">\n'
    '      <stop offset="0" stop-color="#f69145"/>\n'
    '      <stop offset="1" stop-color="#e8574e"/>\n'
    '    </linearGradient>\n'
    '  </defs>\n'
    '  <rect x="1" y="1" width="38" height="38" rx="11" fill="url(#bg)"/>\n'
    '  <rect x="1.5" y="1.5" width="37" height="37" rx="10.5" fill="none" '
    'stroke="rgba(255,255,255,0.22)"/>\n'
    '  <g fill="#1e110b">\n'
    '    <rect x="3.8" y="16" width="4.4" height="8" rx="2.2"/>\n'
    '    <rect x="10.8" y="12.5" width="4.4" height="15" rx="2.2"/>\n'
    '    <rect x="17.8" y="8" width="4.4" height="24" rx="2.2"/>\n'
    '    <rect x="24.8" y="13.5" width="4.4" height="13" rx="2.2"/>\n'
    '    <rect x="31.8" y="16" width="4.4" height="8" rx="2.2"/>\n'
    '  </g>\n'
    '</svg>\n'
).encode("utf-8")

# 模拟真实 MusicHub：所有未知路径 200 + 这份 index.html
MUSICHUB_INDEX = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8" />'
    '<title>MusicHub · 聚音（多源搜歌与播放）</title>'
    '<link rel="icon" type="image/svg+xml" href="/favicon.svg" />'
    '<script type="module" crossorigin src="/assets/index-BFNUhgN_.js"></script>'
    '</head><body><div id="root"></div></body></html>'
).encode("utf-8")


# ---------------------------------------------------------------------------
# PNG 小工具（纯标准库）
# ---------------------------------------------------------------------------
def decode_png(data):
    """解 8 位 RGBA 非隔行 PNG → (w, h, rows[list[bytes]])；失败 None。"""
    try:
        import zlib
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        pos = 8
        w = h = depth = color = 0
        idat = []
        while pos + 8 <= len(data):
            ln = struct.unpack(">I", data[pos:pos + 4])[0]
            tag = data[pos + 4:pos + 8]
            body = data[pos + 8:pos + 8 + ln]
            pos += 12 + ln
            if tag == b"IHDR":
                w, h, depth, color = struct.unpack(">IIBB", body[:10])
                if depth != 8 or color != 6:
                    return None
            elif tag == b"IDAT":
                idat.append(body)
            elif tag == b"IEND":
                break
        raw = zlib.decompress(b"".join(idat))
        stride = w * 4
        rows = []
        p = 0
        for _y in range(h):
            if raw[p] != 0:
                return None
            rows.append(raw[p + 1:p + 1 + stride])
            p += 1 + stride
        return (w, h, rows)
    except Exception:
        return None


def px(decoded, x, y):
    r = decoded[2][y]
    return tuple(r[x * 4:x * 4 + 4])


def ncolors(decoded):
    cs = set()
    for r in decoded[2]:
        for i in range(0, len(r), 4):
            cs.add(r[i:i + 4])
    return len(cs)


def make_test_png(w, h, pixel_fn):
    import zlib
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            row += bytes(pixel_fn(x, y))
        rows.append(bytes(row))

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


class _Handler(http.server.BaseHTTPRequestHandler):
    routes = {}
    fallback = None       # (bytes, ctype) —— 未命中路由时统一回它（模拟 SPA）

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        fn = self.routes.get(path)
        if fn is not None:
            body, ctype = fn()
        elif self.fallback is not None:
            body, ctype = self.fallback
        else:
            body, ctype = b"not found", "text/plain"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(port_routes, fallback=None):
    h = type("H", (_Handler,), {"routes": port_routes, "fallback": fallback})
    srv = http.server.HTTPServer(("127.0.0.1", 0), h)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return port, srv.shutdown


# ---------------------------------------------------------------------------
# 核心断言（真实代码 & 变异代码都跑这一份）
# ---------------------------------------------------------------------------
def run_core(ui_dir):
    for m in ("docker_desktop", "svg_icon"):
        sys.modules.pop(m, None)
    sys.path.insert(0, ui_dir)
    import svg_icon as S
    import docker_desktop as dd

    out = []

    def add(cid, name, ok, detail=""):
        out.append({"id": cid, "name": name, "ok": bool(ok), "detail": str(detail)[:300]})

    def ren(svg, size=64):
        png = S.svg_to_png(svg.encode("utf-8") if isinstance(svg, str) else svg, size)
        if not png:
            return None
        return decode_png(png)

    # ======================= A. svg_icon 单元 =======================
    # A1：真实 MusicHub favicon（256）
    png = S.svg_to_png(MUSICHUB_SVG, 256)
    dec = decode_png(png) if png else None
    add("A1a", "真实 MusicHub SVG → 256×256 RGBA PNG",
        dec is not None and (dec[0], dec[1]) == (256, 256),
        None if dec is None else (dec[0], dec[1]))
    if dec:
        add("A1b", "色彩数 > 50（真图标，不是纯色）", ncolors(dec) > 50, ncolors(dec))
        # 圆角外透明：左上角 (0,0) 与「外接方框的角内、圆角外」的 (10,10) 都必须透明
        # ⚠️ 只测 (0,0) 是假绿：rect x=1 起 ⇒ (0,0) 本来就在矩形外，
        #    把圆角变异成直角也照样透明（M2 实测打不中）⇒ 必须再测 (10,10)
        add("A1c", "圆角外透明：像素(0,0) 与圆角外角点(10,10) 均 alpha=0",
            px(dec, 0, 0)[3] == 0 and px(dec, 10, 10)[3] == 0,
            (px(dec, 0, 0), px(dec, 10, 10)))
        # 背景橙色（上方中部 user(20,3.125) → 约 (242,129,71)）
        c_bg = px(dec, 128, 20)
        add("A1d", "背景橙色渐变（上方中部 R>230 / G 110~150 / B 50~100）",
            c_bg[3] == 255 and c_bg[0] > 230 and 110 <= c_bg[1] <= 150 and 50 <= c_bg[2] <= 100,
            c_bg)
        # 中间竖条（圆心）深色 #1e110b
        c_mid = px(dec, 128, 128)
        add("A1e", "中间波形条为深色 #1e110b（±15）",
            c_mid[3] == 255 and abs(c_mid[0] - 30) <= 15
            and abs(c_mid[1] - 17) <= 15 and abs(c_mid[2] - 11) <= 15, c_mid)
        # 左侧第一根竖条中心 user(6,20) → device(38,128) 深色；条间空隙 user(9.5,20) → (61,128) 橙色
        c_bar = px(dec, 38, 128)
        c_gap = px(dec, 61, 128)
        add("A1f", "波形条/条间空隙位置正确（左条深色、空隙橙色）",
            c_bar[3] == 255 and c_bar[0] < 60
            and c_gap[3] == 255 and c_gap[0] > 200, (c_bar, c_gap))
        # 不是占位图颜色
        add("A1g", "不是纯蓝占位图 (120,160,240)",
            c_mid != (120, 160, 240, 255) and c_bg != (120, 160, 240, 255),
            (c_mid, c_bg))
    else:
        for cid in ("A1b", "A1c", "A1d", "A1e", "A1f", "A1g"):
            add(cid, "真实 MusicHub SVG 断言（缺 PNG）", False, "svg_to_png 返回 None")

    # A2 纯色矩形
    d = ren('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
            '<rect width="10" height="10" fill="#ff0000"/></svg>')
    add("A2", "纯色矩形 #ff0000 → 像素 (255,0,0,255)",
        d is not None and px(d, 32, 32) == (255, 0, 0, 255)
        and px(d, 0, 0) == (255, 0, 0, 255),
        None if d is None else (px(d, 32, 32), px(d, 0, 0)))

    # A3 圆形 + rgb()
    d = ren('<svg viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" '
            'fill="rgb(0,128,255)"/></svg>')
    add("A3", "圆形 + rgb() 颜色：中心 (0,128,255) 且四角透明",
        d is not None and px(d, 32, 32) == (0, 128, 255, 255) and px(d, 0, 0)[3] == 0,
        None if d is None else (px(d, 32, 32), px(d, 0, 0)))

    # A4 path 三角形
    d = ren('<svg viewBox="0 0 10 10"><path d="M0 0 L10 0 L10 10 Z" '
            'fill="#00ff00"/></svg>')
    add("A4", "path M/L/Z 三角形：内 (0,255,0)、外透明",
        d is not None and px(d, 51, 13) == (0, 255, 0, 255) and px(d, 13, 51)[3] == 0,
        None if d is None else (px(d, 51, 13), px(d, 13, 51)))

    # A5 描边
    d = ren('<svg viewBox="0 0 10 10"><rect x="2" y="2" width="6" height="6" '
            'fill="none" stroke="#ff0000" stroke-width="2"/></svg>')
    add("A5", "描边 rect（fill=none）：中心透明、边上红色",
        d is not None and px(d, 32, 32)[3] == 0 and px(d, 13, 32) == (255, 0, 0, 255),
        None if d is None else (px(d, 32, 32), px(d, 13, 32)))

    # A6 线性渐变（水平 红→蓝）
    d = ren('<svg viewBox="0 0 10 10"><defs>'
            '<linearGradient id="g" x1="0" y1="0" x2="1" y2="0">'
            '<stop offset="0" stop-color="#ff0000"/>'
            '<stop offset="1" stop-color="#0000ff"/></linearGradient></defs>'
            '<rect width="10" height="10" fill="url(#g)"/></svg>')
    if d is None:
        add("A6", "线性渐变 red→blue", False, "返回 None")
    else:
        cl, cm, cr = px(d, 3, 32), px(d, 32, 32), px(d, 51, 32)
        add("A6", "线性渐变 red→blue：左红、中紫、右蓝",
            cl[0] > 200 and cl[2] < 60 and cr[2] > 180 and cr[0] < 80
            and 90 <= cm[0] <= 160 and 90 <= cm[2] <= 160, (cl, cm, cr))

    # A7 变换（translate + rotate）
    d = ren('<svg viewBox="0 0 10 10">'
            '<rect x="2" y="4" width="6" height="2" fill="#ff0000" '
            'transform="rotate(90 5 5)"/></svg>')
    add("A7", "rotate(90 5 5)：横条变竖条（上方红、左侧透明）",
        d is not None and px(d, 32, 13) == (255, 0, 0, 255) and px(d, 13, 32)[3] == 0,
        None if d is None else (px(d, 32, 13), px(d, 13, 32)))

    # A8 非方形 viewBox 居中留边
    d = ren('<svg viewBox="0 0 20 10"><rect width="20" height="10" '
            'fill="#ff0000"/></svg>')
    add("A8", "非方形 viewBox 10:5 → 上下透明留边、中间填满",
        d is not None and px(d, 32, 5)[3] == 0 and px(d, 32, 32) == (255, 0, 0, 255)
        and px(d, 32, 59)[3] == 0,
        None if d is None else (px(d, 32, 5), px(d, 32, 32), px(d, 32, 59)))

    # A9 rgba + style
    d = ren('<svg viewBox="0 0 10 10"><rect width="10" height="10" '
            'fill="rgba(255,0,0,0.5)"/></svg>')
    add("A9a", "rgba(255,0,0,0.5) → alpha≈128",
        d is not None and px(d, 32, 32)[0] == 255 and abs(px(d, 32, 32)[3] - 128) <= 8,
        None if d is None else px(d, 32, 32))
    d = ren('<svg viewBox="0 0 10 10"><rect width="10" height="10" '
            'style="fill:#00ff00;fill-opacity:0.5"/></svg>')
    add("A9b", "style 内联声明 fill/fill-opacity 生效",
        d is not None and px(d, 32, 32)[1] == 255 and abs(px(d, 32, 32)[3] - 128) <= 8,
        None if d is None else px(d, 32, 32))

    # A10 非法/不支持输入优雅返回 None
    bad = [b"<svg><rect/></svg>", b"not svg", b'<svg viewBox="0 0 0 0"></svg>',
           b"", b"<html><body>x</body></html>"]
    res_bad = [S.svg_to_png(b, 64) for b in bad]
    add("A10", "无 viewBox/无尺寸/非 SVG/空 → 返回 None（不抛异常）",
        all(r is None for r in res_bad), [None if r is None else len(r) for r in res_bad])

    # A11 径向渐变
    d = ren('<svg viewBox="0 0 10 10"><defs>'
            '<radialGradient id="r" cx="0.5" cy="0.5" r="0.5">'
            '<stop offset="0" stop-color="#ffffff"/>'
            '<stop offset="1" stop-color="#0000ff"/></radialGradient></defs>'
            '<circle cx="5" cy="5" r="5" fill="url(#r)"/></svg>')
    if d is None:
        add("A11", "径向渐变", False, "返回 None")
    else:
        cc, ce = px(d, 32, 32), px(d, 32, 6)
        add("A11", "径向渐变：中心白、边缘蓝",
            cc[0] > 220 and cc[1] > 220 and cc[2] > 220
            and ce[2] > 180 and ce[0] < 120, (cc, ce))

    # ======================= B. 集成（本地 HTTP server） =======================
    old_host = os.environ.get("FNHUB_DOCKER_HOST")
    os.environ["FNHUB_DOCKER_HOST"] = "127.0.0.1"
    try:
        # B1：完整复刻 MusicHub —— 未知路径全回 HTML，只有 /favicon.svg
        routes1 = {"/favicon.svg": lambda: (MUSICHUB_SVG, "image/svg+xml")}
        port1, sd1 = serve(routes1, fallback=(MUSICHUB_INDEX, "text/html; charset=UTF-8"))
        try:
            big, small, note = dd.build_icon_pair(port1, container="musichub")
            dec = decode_png(big) if big else None
            add("B1a", "SPA(仅 /favicon.svg) → 抓到 256×256 真图标（非 None）",
                dec is not None and (dec[0], dec[1]) == (256, 256),
                "note=%s" % note)
            add("B1b", "说明里标注了 SVG 来源", note and "SVG" in note, note)
            if dec:
                add("B1c", "抓到的图标色彩数 > 50 且不是纯蓝占位图",
                    ncolors(dec) > 50
                    and px(dec, 128, 128) != (120, 160, 240, 255), ncolors(dec))
            add("B1d", "build_icon_pair 的 64 图尺寸=64×64 且与 256 不同字节",
                small is not None and decode_png(small) is not None
                and (decode_png(small)[0], decode_png(small)[1]) == (64, 64)
                and small != big,
                None if small is None else decode_png(small)[:2])
        finally:
            sd1()

        # B2：直接把 /favicon.svg 当候选路径（非 SPA）
        routes2 = {"/favicon.svg": lambda: (MUSICHUB_SVG, "image/svg+xml")}
        port2, sd2 = serve(routes2)
        try:
            png2, note2 = dd.fetch_container_icon(port2, ["/favicon.svg"])
            d2 = decode_png(png2) if png2 else None
            add("B2", "直接候选 /favicon.svg → SVG→PNG（note 含 SVG→PNG）",
                d2 is not None and (d2[0], d2[1]) == (256, 256)
                and note2 and "SVG" in note2 and "favicon.svg" in note2, note2)
        finally:
            sd2()

        # B3：解析不了的 SVG 仍跳过继续找（不能崩，也不能谎报）
        routes3 = {
            "/favicon.svg": lambda: (b"<svg><rect/></svg>", "image/svg+xml"),
            "/": lambda: (b'<html><head><link rel="icon" href="/real.png">'
                          b'</head><body>x</body></html>', "text/html"),
            "/real.png": lambda: (make_test_png(64, 64, lambda x, y: (255, 120, 0, 255)),
                                  "image/png"),
        }
        port3, sd3 = serve(routes3)
        try:
            png3, note3 = dd.fetch_container_icon(port3, ["/favicon.svg"])
            d3 = decode_png(png3) if png3 else None
            add("B3", "不支持的 SVG 被跳过 → 继续走 HTML 解析拿到真 PNG",
                d3 is not None and (d3[0], d3[1]) == (64, 64)
                and note3 and "real.png" in note3, note3)
        finally:
            sd3()

        # B4：SVG 图标真的写进 fpk（外层 ICON.PNG/ICON_256.PNG + 内层 app.tgz）
        routes4 = {"/favicon.svg": lambda: (MUSICHUB_SVG, "image/svg+xml")}
        port4, sd4 = serve(routes4, fallback=(MUSICHUB_INDEX, "text/html"))
        try:
            big4, small4, note4 = dd.build_icon_pair(port4, container="musichub")
            out_fpk = os.path.join(tempfile.gettempdir(), "_probe_svg_icon.fpk")
            try:
                if os.path.exists(out_fpk):
                    os.unlink(out_fpk)
                ok, msg = dd.build_shell_fpk("fnhub-dk-musichub", "MusicHub",
                                             port4, out_fpk, desc="SVG 图标探针",
                                             icon_png=big4, icon_64_png=small4)
                add("B4a", "build_shell_fpk 成功", ok, msg)
                outer = {}
                inner = {}
                if ok and os.path.exists(out_fpk):
                    with tarfile.open(out_fpk) as tf:
                        om = {m.name: m for m in tf.getmembers()}
                        for n in ("ICON.PNG", "ICON_256.PNG"):
                            if n in om:
                                outer[n] = tf.extractfile(om[n]).read()
                        app_tgz = None
                        for n in om:
                            if n.endswith("app.tgz"):
                                app_tgz = tf.extractfile(om[n]).read()
                                break
                    if app_tgz:
                        with tarfile.open(fileobj=io.BytesIO(app_tgz)) as tf2:
                            im = {m.name: m for m in tf2.getmembers()}
                            for n in ("ui/images/icon_256.png", "ui/images/icon_64.png"):
                                if n in im:
                                    inner[n] = tf2.extractfile(im[n]).read()
                d256 = decode_png(outer.get("ICON_256.PNG"))
                d64 = decode_png(outer.get("ICON.PNG"))
                add("B4b", "fpk 外层 ICON_256.PNG = 256×256 真图标（色彩>50）",
                    d256 is not None and (d256[0], d256[1]) == (256, 256)
                    and ncolors(d256) > 50,
                    None if d256 is None else (d256[:2], ncolors(d256)))
                add("B4c", "fpk 外层 ICON.PNG = 64×64 真图标（色彩>30）",
                    d64 is not None and (d64[0], d64[1]) == (64, 64)
                    and ncolors(d64) > 30,
                    None if d64 is None else (d64[:2], ncolors(d64)))
                di = decode_png(inner.get("ui/images/icon_256.png"))
                add("B4d", "app.tgz 内 ui/images/icon_256.png 也是 256×256 真图标",
                    di is not None and (di[0], di[1]) == (256, 256)
                    and ncolors(di) > 50,
                    None if di is None else (di[:2], ncolors(di)))
                add("B4e", "内层 icon_256.png 与外层 ICON_256.PNG 字节一致",
                    inner.get("ui/images/icon_256.png") == outer.get("ICON_256.PNG"))
            finally:
                if os.path.exists(out_fpk):
                    try:
                        os.unlink(out_fpk)
                    except Exception:
                        pass
        finally:
            sd4()
    finally:
        if old_host is None:
            os.environ.pop("FNHUB_DOCKER_HOST", None)
        else:
            os.environ["FNHUB_DOCKER_HOST"] = old_host
    return out


# ---------------------------------------------------------------------------
# 变异器（只改临时副本）
# ---------------------------------------------------------------------------
def mut_kill_svg_raster(ui_dir):
    """M1：退回旧行为 —— _svg_icon_to_png 恒返回 None。"""
    p = os.path.join(ui_dir, "docker_desktop.py")
    src = open(p, encoding="utf-8").read()
    old = ("        import svg_icon as _svg_icon\n"
           "        return _svg_icon.svg_to_png(data, size=size)")
    if old not in src:
        raise RuntimeError("M1 变异器失效：找不到 svg_icon 调用")
    src = src.replace(old, "        return None", 1)
    open(p, "w", encoding="utf-8").write(src)


def mut_drop_round_corners(ui_dir):
    """M2：圆角矩形当直角渲染（rx 强制 0）。"""
    p = os.path.join(ui_dir, "svg_icon.py")
    src = open(p, encoding="utf-8").read()
    old = 'return ("rrect", cx, cy, hw, hh, max(rdx, rdy))'
    if old not in src:
        raise RuntimeError("M2 变异器失效：找不到 rrect 圆角返回")
    src = src.replace(old, 'return ("rrect", cx, cy, hw, hh, 0.0)', 1)
    open(p, "w", encoding="utf-8").write(src)


def mut_break_gradient_url(ui_dir):
    """M3：url(#id) 渐变解析失效（梯度填充丢失）。"""
    p = os.path.join(ui_dir, "svg_icon.py")
    src = open(p, encoding="utf-8").read()
    old = 'ml = re.match(r"^url\\(\\s*#([^)]+)\\s*\\)$", s, re.I)'
    if old not in src:
        raise RuntimeError("M3 变异器失效：找不到 url(#id) 正则")
    src = src.replace(old, "ml = None", 1)
    open(p, "w", encoding="utf-8").write(src)


def mut_kill_html_svg(ui_dir):
    """M4：只把 HTML <link> 解析段的 SVG 光栅化关掉（直接候选段仍保留）。"""
    p = os.path.join(ui_dir, "docker_desktop.py")
    src = open(p, encoding="utf-8").read()
    old = ("            png = _svg_icon_to_png(data)\n"
           "            if png:\n"
           '                return png, "SVG→PNG(HTML解析) %s" % href')
    if old not in src:
        raise RuntimeError("M4 变异器失效：找不到 HTML 解析 SVG 分支")
    src = src.replace(old, "            png = None", 1)
    open(p, "w", encoding="utf-8").write(src)


MUTATIONS = [
    ("M1", "关闭 SVG 光栅化（退回旧行为：见 SVG 就跳过）", mut_kill_svg_raster,
     ["B1a", "B2", "B4b"]),
    ("M2", "圆角矩形当直角（rx=0）", mut_drop_round_corners, ["A1c"]),
    ("M3", "url(#id) 渐变解析失效", mut_break_gradient_url, ["A1d", "A6"]),
    ("M4", "只关 HTML 解析段的 SVG 光栅化", mut_kill_html_svg, ["B1a"]),
]


def _child(ui_dir):
    """子进程入口：在指定 ui 目录上跑核心断言并输出 JSON。"""
    res = run_core(ui_dir)
    print("RESULT_JSON:" + json.dumps(res, ensure_ascii=False))
    return 0


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--emit-json":
        return _child(sys.argv[2])

    print("探针 UI 目录: %s" % UI)
    real = run_core(UI)
    passed = 0
    failed = []
    for it in real:
        if it["ok"]:
            passed += 1
            print("  ✓ [%s] %s" % (it["id"], it["name"]))
        else:
            failed.append(it)
            print("  ✗ [%s] %s  %s" % (it["id"], it["name"], it["detail"]))

    print("\n=== 变异测试（防假绿：每个变异都必须让指定断言变红）===")
    mut_fail = []
    for name, desc, mutator, expect_red in MUTATIONS:
        tmp = tempfile.mkdtemp(prefix="probe_svgicon_%s_" % name)
        try:
            ui_copy = os.path.join(tmp, "ui")
            shutil.copytree(UI, ui_copy,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc",
                                                          ".DS_Store"))
            mutator(ui_copy)
            proc = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "--emit-json", ui_copy],
                capture_output=True, text=True, timeout=180)
            line = ""
            for ln in proc.stdout.splitlines():
                if ln.startswith("RESULT_JSON:"):
                    line = ln[len("RESULT_JSON:"):]
            if not line:
                print("  ✗ %s 子进程没产出结果 rc=%s" % (name, proc.returncode))
                print(proc.stderr[-500:])
                mut_fail.append((name, "no-json"))
                continue
            res = json.loads(line)
            res_map = {r["id"]: r["ok"] for r in res}
            red = sorted([cid for cid, ok in res_map.items() if not ok])
            hit = [cid for cid in expect_red if cid in red]
            ok_red = len(hit) == len(expect_red)
            # 变异不应把整个探针打崩（仍有多数断言通过）
            mostly_ok = (len(res) - len(red)) >= len(res) // 2
            print("  --- %s %s ---" % (name, desc))
            print("      变红断言: %s" % (", ".join(red) if red else "（无）"))
            print("  %s [%s-1] 指定断言变红（期望 %s）"
                  % ("✓" if ok_red else "✗", name, "/".join(expect_red)))
            print("  %s [%s-2] 多数断言仍通过（%d/%d）"
                  % ("✓" if mostly_ok else "✗", name, len(res) - len(red), len(res)))
            if not ok_red:
                mut_fail.append((name, "expect %s red, got %s" % (expect_red, red)))
            if not mostly_ok:
                mut_fail.append((name, "too many red: %s" % red))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    total_pass = passed + (len(MUTATIONS) * 2 - len(mut_fail))
    total_fail = len(failed) + len(mut_fail)
    print("\n" + "=" * 62)
    print("结果：通过 %d 项 / 失败 %d 项" % (total_pass, total_fail))
    if failed or mut_fail:
        print("失败明细：")
        for it in failed:
            print("  ✗ [%s] %s  %s" % (it["id"], it["name"], it["detail"]))
        for n, d in mut_fail:
            print("  ✗ 变异 %s：%s" % (n, d))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
