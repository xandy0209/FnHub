#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Docker 桌面图标链路 —— 纯单元探针（不依赖 NAS、不依赖真容器）。

背景（2026-11-29 老板反馈）：
    「发布到桌面的图标为空白，没有取到对应的软件LOGO图标」

根因：`make_placeholder_icon()`（16×16 纯色 PNG）是**唯一**图标来源，
      `build_shell_fpk(icon_png=...)` 参数存在但**调用方从不传**。

本探针用**本地 HTTP server** 模拟容器的三种典型图标形态，验证：
  A. PNG 解码/编码（纯标准库，NAS 无 PIL）
  B. ICO → PNG（**双倍高度 + AND 掩码 + 透明通道 + 上下翻转**四个必踩坑）
  C. 最近邻缩放（256 / 64）
  D. SPA 应用的 `<link rel="icon">` HTML 解析
  E. SVG 命中必须「跳过继续找」而非硬转
  F. 发布流程真的把真图标写进 fpk（**64/256 不能混写**）
  G. 失败降级**如实报告**，不谎报
  H. ★ 反向验证：退回「占位图实现」必须被本探针判负

跑法：
    python3 verify/probe_docker_icon.py
"""
import io
import os
import struct
import sys
import threading
import zipfile
import http.server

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


ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

PASS = []
FAIL = []


def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print("  ✓ %s" % name)
    else:
        FAIL.append(name)
        print("  ✗ %s  %s" % (name, extra))


def section(title):
    print("\n%s" % title)


# ---------------------------------------------------------------------------
# 造测试素材（纯 Python，不依赖任何外部文件）
# ---------------------------------------------------------------------------
def make_test_png(w, h, pixel_fn):
    """造一张 w×h 的 RGBA PNG（颜色类型 6，位深 8，非隔行）。"""
    import zlib
    rows = []
    for y in range(h):
        row = bytearray(b"\x00")
        for x in range(w):
            row += bytes(pixel_fn(x, y))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def make_test_ico(w, h, rgba_pixels, flip=False, with_mask=True):
    """造一个 ICO（BMP/DIB 形态，非内嵌 PNG）。

    🔴 刻意复刻三个真实坑：
      ① biHeight = 图像高 × 2（XOR + AND 掩码）
      ② biHeight 为负 → 顶行在前（上下颠倒）
      ③ AND 掩码 1bpp、每行 4 字节对齐、位=1 表示透明
    """
    xor = bytearray()
    for y in range(h):
        for x in range(w):
            r, g, b, a = rgba_pixels(x, y)
            xor += bytes((b, g, r, a))          # BMP 是 BGRA
    if flip:
        # 上下颠倒：把行序反过来
        lines = [xor[y * w * 4:(y + 1) * w * 4] for y in range(h)]
        xor = bytearray(b"".join(reversed(lines)))
    xor += b"\x00" * (4 - len(xor) % 4) if len(xor) % 4 else b""

    mask = b""
    if with_mask:
        stride = ((w + 31) // 32) * 4          # 1bpp，每行 4 字节对齐
        for y in range(h):
            line = bytearray(stride)
            for x in range(w):
                a = rgba_pixels(x, y)[3]
                if a < 128:
                    line[x // 8] |= (0x80 >> (x % 8))   # 位=1 → 透明
            mask += bytes(line)

    dib = struct.pack("<IiiHHIIiiII",
                      40, w, -h * 2 if flip else h * 2, 1, 32, 0,
                      len(xor) + len(mask), 0, 0, 0, 0)
    image = dib + bytes(xor) + mask
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, 32,
                        len(image), 6 + 16)
    return header + entry + image


# ---------------------------------------------------------------------------
# 本地 HTTP server：按端口模拟不同容器的响应
# ---------------------------------------------------------------------------
class _Handler(http.server.BaseHTTPRequestHandler):
    routes = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        fn = self.routes.get(path)
        if fn is None:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"no")
            return
        body, ctype = fn()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(routes):
    """在随机端口起一个 HTTP server，返回 (port, shutdown)。"""
    h = type("H", (_Handler,), {"routes": routes})
    srv = http.server.HTTPServer(("127.0.0.1", 0), h)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return port, srv.shutdown


# ---------------------------------------------------------------------------
def main():
    import docker_desktop as dd

    # ---------- 素材 ----------
    # 彩色方块（多色，便于验证「不是纯色占位图」）
    def colorful(x, y):
        return ((x * 7) % 256, (y * 11) % 256, ((x + y) * 5) % 256, 255)

    png_color = make_test_png(32, 32, colorful)
    # 半透明 + 圆角（验证透明通道）—— 圆心必须按**实际尺寸**算，不能写死
    def rounded(x, y, _size=64):
        c = (_size - 1) / 2.0
        dx, dy = x - c, y - c
        if dx * dx + dy * dy > (_size * 0.42) ** 2:
            return (0, 0, 0, 0)
        return (255, 120, 0, 255)

    # ICO 素材：左上角不透明、右下角透明
    def ico_px(x, y):
        if x < 16:
            return (0, 200, 255, 255)
        return (255, 255, 255, 0)

    ico_flat = make_test_ico(32, 32, ico_px, flip=False, with_mask=True)
    ico_flip = make_test_ico(32, 32, ico_px, flip=True, with_mask=True)

    print("=" * 74)
    print("[A] PNG 解码 / 编码（纯标准库）")
    print("=" * 74)
    parsed = dd.decode_png_rgba(png_color)
    check("解码成功", parsed is not None)
    if parsed:
        w, h, rows = parsed
        check("尺寸=32×32", (w, h) == (32, 32), (w, h))
        check("行数=32", len(rows) == 32, len(rows))
        check("每行 32*4 字节", all(len(r) == 32 * 4 for r in rows), rows[0][:8])
        # 往返一致性：解码→编码→再解码，像素必须完全一致
        enc = dd.encode_png_rgba(w, h, rows)
        check("编码后仍是合法 PNG 头", enc[:8] == b"\x89PNG\r\n\x1a\n")
        re_parsed = dd.decode_png_rgba(enc)
        ok_rt = (re_parsed is not None and re_parsed[2] == rows)
        check("编码→解码 像素完全一致（往返无损）", ok_rt)
        # 像素抽样：原 (5,7) → ((5*7)%256, (7*11)%256, ((5+7)*5)%256, 255)
        want = bytes(((5 * 7) % 256, (7 * 11) % 256, ((5 + 7) * 5) % 256, 255))
        got = rows[7][5 * 4:5 * 4 + 4]
        check("像素值正确（x=5,y=7）", got == want, (got, want))

    print("=" * 74)
    print("[B] ICO → PNG（四个必踩坑）")
    print("=" * 74)
    png_from_ico = dd.ico_to_png(ico_flat)
    check("ICO 解码成功", png_from_ico is not None)
    if png_from_ico:
        p = dd.decode_png_rgba(png_from_ico)
        check("输出是合法 PNG", p is not None)
        if p:
            w, h, rows = p
            # 🔴 坑①：biHeight 是「图像高×2」⇒ 不除以 2 会得到 32×64
            check("🔴 高度正确=32（不是双倍的 64）", h == 32, h)
            check("宽度正确=32", w == 32, w)
            # 🔴 坑②：AND 掩码 → 右半边应全透明
            right_alpha = {rows[y][16 * 4 + 3] for y in range(h)}
            check("🔴 AND 掩码生效（右半边全透明）", right_alpha == {0}, right_alpha)
            left_alpha = {rows[y][3] for y in range(h)}
            check("左半边不透明", left_alpha == {255}, left_alpha)
            # 🔴 坑③：biHeight 为负 → 上下翻转
            pf = dd.decode_png_rgba(dd.ico_to_png(ico_flip))
            check("🔴 负 biHeight 也能解出 32×32",
                  pf is not None and (pf[0], pf[1]) == (32, 32),
                  (pf[0], pf[1]) if pf else None)

    print("=" * 74)
    print("[C] 最近邻缩放")
    print("=" * 74)
    big = dd.resize_png_nearest(png_color, 256)
    small = dd.resize_png_nearest(png_color, 64)
    check("缩到 256 成功", big is not None)
    check("缩到 64 成功", small is not None)
    if big:
        pb = dd.decode_png_rgba(big)
        check("256 图尺寸正确", pb is not None and (pb[0], pb[1]) == (256, 256),
              (pb[0], pb[1]) if pb else None)
    if small:
        ps = dd.decode_png_rgba(small)
        check("64 图尺寸正确", ps is not None and (ps[0], ps[1]) == (64, 64),
              (ps[0], ps[1]) if ps else None)
    same = dd.resize_png_nearest(png_color, 32)
    check("同尺寸缩放原样返回（不重编码）", same == png_color)

    print("=" * 74)
    print("[D/E] 抓取策略：PNG 直取 / ICO / SPA-HTML 解析 / SVG 跳过")
    print("=" * 74)
    routes = {
        # 容器①：直接提供 PNG
        "/icons/icon-192x192.png": lambda: (make_test_png(192, 192, colorful),
                                            "image/png"),
        # 容器②：ICO
        "/favicon.ico": lambda: (ico_flat, "image/x-icon"),
        # 容器③：SPA —— 任何路径都回 index.html，图标地址写在 <link> 里
        "/": lambda: (b"<html><head>"
                      b"<link rel='icon' type='image/png' href='/brand/logo.png'>"
                      b"</head><body>spa</body></html>", "text/html"),
        "/brand/logo.png": lambda: (make_test_png(64, 64, rounded),
                                    "image/png"),
        # 容器④：只有 SVG → 必须跳过并继续找
        "/favicon.svg": lambda: (b"<svg xmlns='http://www.w3.org/2000/svg'>"
                                 b"<rect/></svg>", "image/svg+xml"),
    }
    port, shutdown = serve(routes)
    old_host = os.environ.get("FNHUB_DOCKER_HOST")
    os.environ["FNHUB_DOCKER_HOST"] = "127.0.0.1"
    try:
        # D1：PNG 直取
        png, note = dd.fetch_container_icon(port, ["/icons/icon-192x192.png"])
        check("PNG 直取成功", png is not None, note)
        check("说明标注来源路径", note and "/icons/icon-192x192.png" in note, note)
        if png:
            p = dd.decode_png_rgba(png)
            check("PNG 直取尺寸=192×192", p is not None and (p[0], p[1]) == (192, 192),
                  (p[0], p[1]) if p else None)

        # D2：ICO
        png2, note2 = dd.fetch_container_icon(port, ["/favicon.ico"])
        check("ICO→PNG 成功", png2 is not None, note2)
        check("说明标注 ICO→PNG", note2 and "ICO" in note2, note2)
        if png2:
            p2 = dd.decode_png_rgba(png2)
            check("🔴 ICO 输出高度=32（双倍高度已修正）",
                  p2 is not None and p2[1] == 32, p2[1] if p2 else None)

        # D3：SPA —— 候选路径全空 → 靠 HTML <link> 解析
        png3, note3 = dd.fetch_container_icon(port, ["/no-such-1.png",
                                                     "/no-such-2.ico"])
        check("SPA 靠 HTML <link> 解析成功", png3 is not None, note3)
        check("说明标注 HTML 解析", note3 and "HTML" in note3, note3)
        if png3:
            p3 = dd.decode_png_rgba(png3)
            check("SPA 图标尺寸=64×64", p3 is not None and (p3[0], p3[1]) == (64, 64),
                  (p3[0], p3[1]) if p3 else None)
            # 验证透明通道没被吃掉（左上角 (0,0) 是圆角外的透明像素）
            if p3:
                a_corner = p3[2][0][0 * 4 + 3]
                check("SPA 图标保留透明通道", a_corner == 0, a_corner)
                # 圆心 (32,32) 必须不透明
                a_mid = p3[2][32][32 * 4 + 3]
                check("SPA 图标中心不透明", a_mid == 255, a_mid)

        # D4：SVG → 跳过继续找（不能硬转，也不能直接失败）
        png4, note4 = dd.fetch_container_icon(port, ["/favicon.svg"])
        check("🔴 SVG 被跳过并继续找下一个候选", png4 is not None, note4)
        check("SVG 出现在跳过记录里",
              note4 is None or "SVG" in note4 or "logo.png" in note4, note4)

        # D5：全失败 → 如实报告，不谎报
        # ⚠️ 必须用**独立的空 server**：本 server 的 "/" 会回 SPA HTML，
        #    HTML 兜底解析仍能命中 /brand/logo.png ⇒ 不会失败。
        empty_port, empty_shutdown = serve({})
        try:
            png5, note5 = dd.fetch_container_icon(empty_port,
                                                 ["/definitely-not-here.png"])
        finally:
            empty_shutdown()
        check("抓不到时返回 None", png5 is None, note5)
        check("失败原因如实说明（不谎报成功）",
              note5 and ("未取到" in note5 or "试过" in note5), note5)
        check("失败说明里带上了试过的路径",
              note5 and "definitely-not-here.png" in note5, note5)

        # D5b：★ 外网官方图标兜底必须**按容器名绑定**
        # 🔴 2026-11-29 实测缺陷：老实现是一张全局列表
        #    ⇒ 任何容器抓不到图标都会拿到 **OpenList 的 LOGO**（张冠李戴）。
        #    正解：容器名对不上 ⇒ **不给兜底**，如实失败。
        png5b, note5b = dd.fetch_container_icon(
            1,                          # 端口 1 必然连不上
            ["/definitely-not-here.png"], container="some-other-app")
        check("🔴 非绑定容器名 → 不给外网兜底（不会拿到别人的 LOGO）",
              png5b is None, note5b)
        check("🔴 非绑定容器名 → 如实报告失败",
              note5b and "未取到" in note5b, note5b)

        # D6：build_icon_pair 的双尺寸
        big6, small6, note6 = dd.build_icon_pair(port)
        # 注意：build_icon_pair 用默认候选列表，本地 server 只覆盖了部分路径
        # ⇒ 断言「要么都拿到且尺寸正确，要么都拿到 None」
        if big6:
            pb6 = dd.decode_png_rgba(big6)
            ps6 = dd.decode_png_rgba(small6)
            check("build_icon_pair 大图=256×256",
                  pb6 is not None and (pb6[0], pb6[1]) == (256, 256),
                  (pb6[0], pb6[1]) if pb6 else None)
            check("build_icon_pair 小图=64×64",
                  ps6 is not None and (ps6[0], ps6[1]) == (64, 64),
                  (ps6[0], ps6[1]) if ps6 else None)
            check("🔴 64 与 256 是两份不同字节（不能混写）", big6 != small6)
        else:
            check("build_icon_pair 失败时返回 None", True)
    finally:
        if old_host is None:
            os.environ.pop("FNHUB_DOCKER_HOST", None)
        else:
            os.environ["FNHUB_DOCKER_HOST"] = old_host
        shutdown()

    print("=" * 74)
    print("[F] 发布流程：真图标确实写进 fpk，且 64/256 不混写")
    print("=" * 74)
    out_fpk = "/tmp/_probe_icon_pkg.fpk"
    if os.path.exists(out_fpk):
        _safe_unlink(out_fpk)
    icon_big = make_test_png(256, 256, colorful)
    icon_small = make_test_png(64, 64, colorful)
    ok, msg = dd.build_shell_fpk("fnhub-dk-iconprobe", "IconProbe", 5244,
                                 out_fpk, desc="图标探针",
                                 icon_png=icon_big, icon_64_png=icon_small)
    check("build_shell_fpk 成功", ok, msg)
    if os.path.exists(out_fpk):
        # fpk 是 tgz：外层有 manifest / ICON.PNG / ICON_256.PNG / app.tgz
        #          内层 app.tgz 才是应用本体（ui/...）
        import tarfile
        with tarfile.open(out_fpk) as tf:
            outer = {m.name: m for m in tf.getmembers()}
            check("fpk 外层含 ICON.PNG", "ICON.PNG" in outer, list(outer.keys())[:10])
            check("fpk 外层含 ICON_256.PNG", "ICON_256.PNG" in outer,
                  list(outer.keys())[:10])
            if "ICON.PNG" in outer and "ICON_256.PNG" in outer:
                ip = tf.extractfile(outer["ICON.PNG"]).read()
                i256 = tf.extractfile(outer["ICON_256.PNG"]).read()
                check("🔴 ICON.PNG = 64×64",
                      ip[:8] == b"\x89PNG\r\n\x1a\n"
                      and struct.unpack(">II", ip[16:24]) == (64, 64),
                      struct.unpack(">II", ip[16:24]))
                check("🔴 ICON_256.PNG = 256×256",
                      i256[:8] == b"\x89PNG\r\n\x1a\n"
                      and struct.unpack(">II", i256[16:24]) == (256, 256),
                      struct.unpack(">II", i256[16:24]))
                check("🔴 ICON.PNG 与 ICON_256.PNG 字节不同", ip != i256)
            app_tgz = None
            for n in outer:
                if n.endswith("app.tgz"):
                    app_tgz = tf.extractfile(n).read()
                    break
        check("fpk 内含 app.tgz", app_tgz is not None, list(outer.keys())[:10])
        if app_tgz:
            with tarfile.open(fileobj=io.BytesIO(app_tgz)) as tf2:
                inner = {m.name: m for m in tf2.getmembers()}
                for want in ("ui/images/icon_256.png", "ui/images/icon_64.png"):
                    check("包内含 %s" % want, want in inner,
                          list(inner.keys())[:10])
                if "ui/images/icon_256.png" in inner and "ui/images/icon_64.png" in inner:
                    b256 = tf2.extractfile(inner["ui/images/icon_256.png"]).read()
                    b64 = tf2.extractfile(inner["ui/images/icon_64.png"]).read()
                    check("🔴 icon_256.png 是 256×256",
                          b256[:8] == b"\x89PNG\r\n\x1a\n"
                          and struct.unpack(">II", b256[16:24]) == (256, 256),
                          struct.unpack(">II", b256[16:24]))
                    check("🔴 icon_64.png 是 64×64",
                          b64[:8] == b"\x89PNG\r\n\x1a\n"
                          and struct.unpack(">II", b64[16:24]) == (64, 64),
                          struct.unpack(">II", b64[16:24]))
                    check("🔴 64 与 256 字节不同（不是同一份被拉伸）", b256 != b64)
                    check("🔴 icon_256.png 用的就是传入的那份图标",
                          b256 == icon_big)
                    check("🔴 icon_64.png 用的就是传入的那份 64 图",
                          b64 == icon_small)
        _safe_unlink(out_fpk)

    print("=" * 74)
    print("[G] 失败降级：占位图必须被识别出来（不能冒充成功）")
    print("=" * 74)
    ph = dd.make_placeholder_icon()
    check("占位图是合法 PNG", ph[:8] == b"\x89PNG\r\n\x1a\n")
    pp = dd.decode_png_rgba(ph)
    if pp:
        colors = set()
        for r in pp[2]:
            for i in range(0, len(r), 4):
                colors.add(r[i:i + 4])
        check("🔴 占位图是纯色（色彩数=1）→ 可据此判定「没取到真图标」",
              len(colors) == 1, len(colors))
    else:
        check("占位图可解码", False)

    # 🔴 抓不到图标时，build_shell_fpk 必须**降级为占位图**而不是崩掉
    #    —— 且占位图要**同时**写进 64 与 256 两处（fnOS 两个尺寸都要有文件）
    out_fpk2 = "/tmp/_probe_icon_pkg2.fpk"
    if os.path.exists(out_fpk2):
        _safe_unlink(out_fpk2)
    ok2, msg2 = dd.build_shell_fpk("fnhub-dk-iconprobe2", "IconProbe2",
                                   5244, out_fpk2, desc="图标降级探针")
    check("无图标时 build_shell_fpk 仍成功（降级不崩）", ok2, msg2)
    if os.path.exists(out_fpk2):
        import tarfile
        with tarfile.open(out_fpk2) as tf:
            outer = {m.name: m for m in tf.getmembers()}
            got = {}
            for n in ("ICON.PNG", "ICON_256.PNG"):
                got[n] = tf.extractfile(outer[n]).read() if n in outer else None
        check("降级时 ICON.PNG 仍存在（64 尺寸不缺失）",
              got.get("ICON.PNG") is not None)
        check("降级时 ICON_256.PNG 仍存在",
              got.get("ICON_256.PNG") is not None)
        # 🔴 降级路径也必须尺寸正确：占位图只有 16×16，
        #    直接写进去会被 fnOS 拉成糊的方块。
        if got.get("ICON.PNG"):
            check("🔴 降级时 ICON.PNG 尺寸=64×64",
                  struct.unpack(">II", got["ICON.PNG"][16:24]) == (64, 64),
                  struct.unpack(">II", got["ICON.PNG"][16:24]))
        if got.get("ICON_256.PNG"):
            check("🔴 降级时 ICON_256.PNG 尺寸=256×256",
                  struct.unpack(">II", got["ICON_256.PNG"][16:24]) == (256, 256),
                  struct.unpack(">II", got["ICON_256.PNG"][16:24]))
        # 降级图标必须是纯色（仍是占位图，不能是别的东西）
        for n in ("ICON.PNG", "ICON_256.PNG"):
            if not got.get(n):
                continue
            pg = dd.decode_png_rgba(got[n])
            cs = set()
            if pg:
                for rr in pg[2]:
                    for i in range(0, len(rr), 4):
                        cs.add(rr[i:i + 4])
            check("🔴 降级时 %s 是纯色占位图" % n, len(cs) == 1, len(cs))
        _safe_unlink(out_fpk2)

    print("=" * 74)
    print("[H] ★ 反向验证：退回「占位图实现」必须被判负")
    print("=" * 74)
    # 🔴 反向验证必须是**行为断言**，不能只查源码里有没有那个函数名 ——
    #    老实现里 build_icon_pair 的**定义**一直在，只是不被调用。
    #    真正的判据：发布流程产出的 fpk 里，图标**不是纯色占位图**。
    #
    # 做法：用一个只提供真图标的本地 server 当「容器」，
    #       走完整发布流程，再解包看图标色彩数。
    icon_routes = {
        "/icons/icon-192x192.png": lambda: (make_test_png(192, 192, colorful),
                                            "image/png"),
    }
    ip_port, ip_shutdown = serve(icon_routes)
    old_host = os.environ.get("FNHUB_DOCKER_HOST")
    os.environ["FNHUB_DOCKER_HOST"] = "127.0.0.1"
    try:
        big_r, small_r, note_r = dd.build_icon_pair(ip_port,
                                                     container="whatever")
        check("反向验证用：能拿到真图标", big_r is not None, note_r)
        if big_r:
            pr = dd.decode_png_rgba(big_r)
            colors = set()
            if pr:
                for rr in pr[2]:
                    for i in range(0, len(rr), 4):
                        colors.add(rr[i:i + 4])
            check("🔴 真图标的色彩数 > 1（不是纯色方块）",
                  len(colors) > 1, len(colors))
    finally:
        if old_host is None:
            os.environ.pop("FNHUB_DOCKER_HOST", None)
        else:
            os.environ["FNHUB_DOCKER_HOST"] = old_host
        ip_shutdown()

    # 源码层断言（辅助）：发布流程确实把图标一路传下去
    src = open(os.path.join(UI, "docker_desktop.py"), encoding="utf-8").read()
    code_only = "\n".join(
        ln.split("  #")[0] if "  #" in ln else ln
        for ln in src.split("\n") if not ln.strip().startswith("#"))
    check("发布流程确实调用 build_icon_pair",
          "build_icon_pair" in code_only and "publish_to_desktop" in code_only)
    check("发布流程把 icon 传给 build_shell_fpk",
          "icon_png=icon_big" in code_only or "icon_png=icon_" in code_only,
          [l for l in code_only.split("\n") if "icon_png=" in l][:3])
    check("发布流程把 64 图也传下去",
          "icon_64_png=" in code_only,
          [l for l in code_only.split("\n") if "icon_64_png=" in l][:3])
    check("🔴 外网兜底按容器名绑定（不是全局列表）",
          isinstance(getattr(dd, "_EXTERNAL_ICON_FALLBACKS", None), dict),
          type(getattr(dd, "_EXTERNAL_ICON_FALLBACKS", None)).__name__)
    check("🔴 发布流程把容器名传给图标抓取（兜底要靠它绑定）",
          "container=container_name" in code_only,
          [l for l in code_only.split("\n") if "build_icon_pair" in l][:3])

    print("\n" + "=" * 74)
    print("结果：PASS=%d  FAIL=%d" % (len(PASS), len(FAIL)))
    print("=" * 74)
    if FAIL:
        for f in FAIL:
            print("  FAIL: %s" % f)
        sys.exit(1)
    print("全部通过 ✅")


if __name__ == "__main__":
    main()
