#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
探针：FnHub 标题栏横带（.topbar-band）—— 分隔线拉通 + 颜色区分（v1.1.105）

【背景：老板实机截图指出的问题】
  截图上标题栏底部那条分隔线**左右各断一截**。像素实测（1920×420 截图）：
    - 线所在行：y = 275~276（1px）
    - 线的实际范围：x = 133 → 1710
    - 左侧断口：31px
    - 右侧断口：34px
    - 线色：(215,220,226) = #d8dee4 = 浅色模式的 --border（太淡，区分度不足）
  根因：分隔线挂在 .topbar 上，而 .topbar 被包在 .wrap（max-width:1180px +
  padding:1.4rem）里 ⇒ 只画到内容盒宽度，永远通不到窗口两侧。
  正解：把分隔线挂到铺满视口宽度的 header.topbar-band 上（私人手册 v1.3.0 同款）。

【本探针断言的全是「几何 / 像素」，不是源码字符串】
  A. 结构：band 存在、在 body 直接子级、含 .topbar
  B. 几何：band 左右边界贴视口边缘（0 和 clientWidth）⇒ 拉通
  C. 分隔线：左右两端像素都真的有「线色」⇒ 真的贯通，不是只画中间
  D. 颜色：线色 == --border-strong，且 band 背景 != 内容区背景 ⇒ 明显区分
  E. 回归：.topbar 文字/右侧胶囊仍在、.tabs 还在 .wrap 里、update-banner 仍在
  F. 响应式：窄屏下 band 仍然贯通、标题栏不出现巨大空洞

【反向验证】见 verify/verify_topbar_band_revert.sh
"""
import os
import re
import sys
import json
import subprocess
import threading
import functools
import http.server
import socketserver
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  [PASS] %s" % name)
    else:
        FAIL.append((name, detail))
        print("  [FAIL] %s  <<< %s" % (name, detail))


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=UI, **kw)

    def log_message(self, *a):
        pass


def serve():
    port = free_port()
    httpd = socketserver.TCPServer(("127.0.0.1", port), Handler)
    httpd.allow_reuse_address = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return port, httpd


def css_var(page, name):
    return page.evaluate(
        """(n) => {
            const cs = getComputedStyle(document.documentElement);
            return cs.getPropertyValue(n).trim();
        }""",
        name,
    )


def hex2rgb(s):
    """支持 '#rgb' / '#rrggbb' / 'rgb(r,g,b)' / 'rgba(r,g,b,a)' 四种形态。
    ⚠️ computedStyle 返回的是 'rgb(...)'，不是 hex —— 只解析 hex 会全判失败。
    返回 (r,g,b) 三元组；alpha 单独用 alpha_of() 取。"""
    if not s:
        return None
    s = s.strip()
    m = re.match(r"^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)", s)
    if m:
        return (int(float(m.group(1))), int(float(m.group(2))), int(float(m.group(3))))
    m = re.match(r"^#([0-9a-fA-F]{3,8})$", s)
    if not m:
        return None
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) == 6:
        h += "ff"
    try:
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return None


def alpha_of(s):
    """从 'rgba(r,g,b,a)' 里取 alpha；rgb(...) 或 hex 视为 1。"""
    if not s:
        return 1.0
    s = s.strip()
    m = re.match(r"^rgba?\([^)]*?,\s*([\d.]+)\s*\)", s)
    if m:
        try:
            return float(m.group(1))
        except Exception:
            return 1.0
    return 1.0


def rgb2hex(rgb):
    if rgb is None:
        return None
    return "#%02x%02x%02x" % tuple(rgb[:3])


def near(c1, c2, tol=14):
    if c1 is None or c2 is None:
        return False
    return all(abs(int(a) - int(b)) <= tol for a, b in zip(c1[:3], c2[:3]))


def main():
    from playwright.sync_api import sync_playwright

    port, httpd = serve()
    url = "http://127.0.0.1:%d/index.html" % port
    print("harness: %s\n" % url)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.goto(url, wait_until="load")
            page.wait_for_timeout(700)
            # ⚠️ 本地 harness 没有后端 ⇒ 页面会弹「错误 toast」（DIV.toast.err.show），
            #    它是 fixed 浮层，**会盖住标题栏下边缘那条线** ⇒ 量线结果失真
            #    （曾实测覆盖率 78.6%，缺口段 1233~1572 正是 toast 的位置）。
            #    量线之前先把 toast 全部隐藏，保证量到的是「线本身」。
            page.evaluate(
                """() => {
                    const st = document.createElement('style');
                    st.id = '__probe_hide_toast';
                    st.textContent = '.toast{display:none !important;}';
                    document.head.appendChild(st);
                }"""
            )
            page.wait_for_timeout(200)

            # ---------------- A. 结构 ----------------
            print("=== A. 结构 ===")
            a = page.evaluate(
                """() => {
                    const band = document.querySelector('.topbar-band');
                    const tb = document.querySelector('.topbar');
                    const bodyKids = Array.from(document.body.children).map(e => e.tagName + '.' + e.className);
                    return {
                        hasBand: !!band,
                        bandTag: band ? band.tagName : null,
                        bandIsHeader: band ? band.tagName === 'HEADER' : false,
                        bandParentIsBody: band ? band.parentElement === document.body : false,
                        hasTopbar: !!tb,
                        tbInBand: band && tb ? band.contains(tb) : false,
                        tbHasWrap: tb ? tb.classList.contains('wrap') : false,
                        bandDirectChildren: band ? Array.from(band.children).map(e => e.className) : [],
                        bodyKids: bodyKids,
                        wrapCount: document.querySelectorAll('.wrap').length,
                        /* ⚠️ v1.2.66：逐个点名四个限宽容器（不再只数个数） */
                        wrapClasses: Array.from(document.querySelectorAll('.wrap'))
                            .map(e => e.className),
                        /* ⚠️ v1.1.108：新增 —— 标签栏横带与内容区滚动容器的归属 */
                        tabbarBandExists: !!document.querySelector('.tabbar-band'),
                        tabsInTabbarBand: (() => {
                            const tb = document.querySelector('.tabbar-band');
                            const tabs = document.querySelector('.tabs');
                            return !!(tb && tabs && tb.contains(tabs));
                        })(),
                        contentScrollParentIsBody: (() => {
                            const c = document.querySelector('.content-scroll');
                            return !!(c && c.parentElement === document.body);
                        })(),
                    };
                }"""
            )
            check("A1 .topbar-band 存在", a["hasBand"], str(a))
            check("A2 band 是 <header> 语义标签", a["bandIsHeader"], str(a))
            check("A3 band 是 body 的直接子级（不在 .wrap 里）", a["bandParentIsBody"], str(a))
            check("A4 band 内含 .topbar", a["tbInBand"], str(a))
            check("A5 .topbar 同时带 .wrap 类（限宽居中）", a["tbHasWrap"], str(a))
            check("A6 band 只有一个直接子元素", len(a["bandDirectChildren"]) == 1, str(a["bandDirectChildren"]))
            # ⚠️ v1.1.108：.tabs 被移进独立的 .tabbar-band（固定在顶部），
            #   内容区变成 .content-scroll > .wrap
            #   ⇒ 全站 .wrap 从 2 个变成 3 个：标题栏 / 标签栏 / 内容区
            # ⚠️ v1.2.66：更新横幅搬到标题栏与标签栏之间，它自带一个限宽 .wrap.ubwrap
            #   ⇒ 变成 4 个。**不再数个数**（数个数只会逼着后人每加一条横带就改一次探针，
            #   而且数对了也证明不了谁是谁），改成逐个点名核对四个容器都在。
            check("A7 四个限宽 .wrap 都在（标题栏/横幅/标签栏/内容区）",
                  a["wrapCount"] == 4
                  and all(k in a["wrapClasses"] for k in ("wrap topbar", "wrap ubwrap",
                                                          "wrap tabbar", "wrap")),
                  str(a.get("wrapClasses")))
            check("A8 标签栏在独立的 .tabbar-band 里（不在内容区）",
                  a["tabbarBandExists"] and a["tabsInTabbarBand"], str(a))
            check("A9 .content-scroll 是 body 的直接子级（独立滚动容器）",
                  a["contentScrollParentIsBody"], str(a))

            # ---------------- B. 几何：band 铺满 body ----------------
            print("\n=== B. 几何：band 铺满内容区 ===")
            b = page.evaluate(
                """() => {
                    const band = document.querySelector('.topbar-band');
                    const r = band.getBoundingClientRect();
                    const bodyR = document.body.getBoundingClientRect();
                    return {
                        left: r.left, right: r.right, width: r.width,
                        vw: document.documentElement.clientWidth,
                        bodyW: document.body.clientWidth,
                        bodyLeft: bodyR.left, bodyRight: bodyR.right,
                        scrollW: document.documentElement.scrollWidth,
                        hasHScroll: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
                    };
                }"""
            )
            # ⚠️ 度量基准说明：html 上有 scrollbar-gutter: stable，
            #    body 宽度 = clientWidth - 滚动条槽宽（本环境 9px）。
            #    band 铺满的是 **body**（窗口内容区）—— 这才是「拉通」的正解；
            #    滚动条槽是滚动条自己的地盘，线断在那里视觉上被滑块压住，不是断口。
            check("B1 band 左边界贴 body 左缘（left <= 0.5）", b["left"] <= 0.5, str(b))
            check("B2 band 右边界贴 body 右缘（right >= bodyW-0.5）",
                  b["right"] >= b["bodyW"] - 0.5, str(b))
            check("B3 band 宽度 == body 宽度（不再受 .wrap 的 1180px 限制）",
                  abs(b["width"] - b["bodyW"]) <= 1, str(b))
            check("B4 band 比 .wrap 的限宽宽得多（证明已拉通全窗）",
                  b["width"] > 1200, str(b))
            check("B5 改造后没有引入横向滚动条", not b["hasHScroll"], str(b))

            # ---------------- C. 分隔线：真的贯通 ----------------
            print("\n=== C. 分隔线贯通（像素级）===")
            # ⚠️ v1.1.108：分隔线**下移给 .tabbar-band**（头部 ↔ 内容区的真正分界）。
            #   原因：.tabs 是 overflow-x:auto 滚动容器，其命中区域会盖住上方
            #   .topbar-band 的 border-bottom（实测 elementFromPoint 在 band.bottom-0.5
            #   已命中 .tabs）⇒ v1.1.105 的深色分隔线+投影被遮住看不见。
            #   ⇒ 这里所有断言都改为对着 .tabbar-band 量。
            # 用 canvas 量不到「border」，改用 elementFromPoint + computedStyle
            c = page.evaluate(
                """() => {
                    const band = document.querySelector('.tabbar-band');
                    const cs = getComputedStyle(band);
                    const r = band.getBoundingClientRect();
                    const top = document.querySelector('.topbar-band');
                    const tcs = top ? getComputedStyle(top) : null;
                    return {
                        borderBottomWidth: cs.borderBottomWidth,
                        borderBottomStyle: cs.borderBottomStyle,
                        borderBottomColor: cs.borderBottomColor,
                        bandBottom: r.bottom,
                        bandTop: r.top,
                        bandHeight: r.height,
                        overflowX: cs.overflowX,
                        /* 标题栏 band 现在不该再有自己的下边框（否则双线） */
                        topBorderWidth: tcs ? tcs.borderBottomWidth : null,
                        topBorderStyle: tcs ? tcs.borderBottomStyle : null,
                        topHasShadow: tcs ? tcs.boxShadow !== 'none' : null,
                    };
                }"""
            )
            check("C1 标签栏横带有 border-bottom", c["borderBottomWidth"] not in ("0px", ""), str(c))
            check("C2 border-bottom 是实线", c["borderBottomStyle"] == "solid", str(c))
            check("C3 border-bottom 宽度 >= 1px", float(c["borderBottomWidth"].replace("px", "") or 0) >= 1, str(c))
            # ★ v1.1.108 新增：标题栏 band 必须**没有**自己的下边框 ——
            #   否则头部会出现两条线（浅灰 --border + 深灰 --border-strong）。
            check("C3b 标题栏 band 已无自己的下边框（避免双线，实测 %s）" % c["topBorderWidth"],
                  c["topBorderWidth"] in ("0px", ""), str(c))
            check("C3c 标题栏 band 已无自己的投影（投影已下移给横带，实测 %s）" % c["topHasShadow"],
                  c["topHasShadow"] is False, str(c))

            # ★ 关键断言：线在窗口**左右两端**都存在。
            #   做法：量 band 的下边缘线，在 x = 1px 处和 x = vw-1px 处
            #   各自取「border-bottom 区域的实际像素颜色」——
            #   通过 elementFromPoint 找到 band，再核对 computed border 色。
            #   更硬的验证：把 band 底边整行截图后逐列统计「线色像素」。
                        # ★ v1.1.108：命中测试的**测法**必须换掉。
            #   【为什么不能用 elementFromPoint 量线】
            #     边框（border）**不参与命中测试** —— elementFromPoint 落在
            #     border-bottom 那 1px 上时，返回的是**它下面那一层**的元素。
            #     实测（决定性实验）：border-bottom 加粗到 6px ⇒ 命中边界从
            #     y=103.75 下移到 y=106；彻底去掉 border-bottom ⇒ 边界上移到
            #     y=102.75 ⇒ 证明「边界完全由横带自身的下边框决定」，
            #     content-scroll 并没有向上溢出（截图也证实视觉正常）。
            #     ⇒ 用命中测试量「线在哪」必然失败，且会误判成「线被盖住」。
            #   【正确测法】直接扫**像素**：线的像素行区间 == 横带底边 − border 宽度，
            #     且**最左几列 / 最右几列都必须是线色**（这才是「线贯通到窗口两侧」
            #     的真实证据；C6/C7 是全幅扫描，此处是端点独立复核）。
            c2 = page.evaluate(
                """() => {
                    const band = document.querySelector('.tabbar-band');
                    const r = band.getBoundingClientRect();
                    const bw = document.body.clientWidth;
                    const cs = getComputedStyle(band);
                    const bbw = parseFloat(cs.borderBottomWidth) || 0;
                    return {
                        bandBottom: +r.bottom.toFixed(2),
                        borderBottomWidth: bbw,
                        /* 线占据的像素行区间（从底边往上数 bbw px） */
                        lineTop: +(r.bottom - bbw).toFixed(2),
                        lineBottom: +r.bottom.toFixed(2),
                        bodyW: bw,
                    };
                }"""
            )
            check("C4 线像素行 == 横带底边 − border 宽度（线区间 %.2f~%.2f，横带底边 %.2f）"
                  % (c2["lineTop"], c2["lineBottom"], c2["bandBottom"]),
                  abs(c2["lineBottom"] - c2["bandBottom"]) <= 0.6
                  and abs((c2["bandBottom"] - c2["borderBottomWidth"]) - c2["lineTop"]) <= 0.6,
                  str(c2))

            # ★ 端点像素复核：线必须**一直画到窗口最左/最右边缘**
            #   （旧结构的原始 bug 就是左右各断 31px / 34px）
            try:
                from PIL import Image
                import base64
                import io
                y0 = max(0, int(c2["lineTop"]) - 1)
                shot = page.screenshot(clip={"x": 0, "y": y0, "width": c2["bodyW"],
                                             "height": int(c2["borderBottomWidth"]) + 2})
                raw = shot if isinstance(shot, bytes) else base64.b64decode(shot.split(",", 1)[1])
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                px = img.load()
                w, h = img.size
                line_rgb = hex2rgb(c["borderBottomColor"])

                def col_has_line(x):
                    for y in range(h):
                        if near(px[x, y], line_rgb, 10):
                            return True
                    return False

                left_cols = [x for x in range(min(5, w))]
                right_cols = [x for x in range(max(0, w - 5), w)]
                left_ok = all(col_has_line(x) for x in left_cols)
                right_ok = all(col_has_line(x) for x in right_cols)
                check("C4b 线贯通到窗口最左 5 列（全部有线色）", left_ok,
                      "left_cols=%s" % left_cols)
                check("C5 线贯通到窗口最右 5 列（全部有线色）", right_ok,
                      "right_cols=%s" % right_cols)
            except ImportError:
                print("  [SKIP] C4b/C5 需要 PIL，未安装")

            # ★ 最硬的一条：截图后逐列统计线色像素，验证「贯通率」
            #   线在 band 下边缘的 1px（实测 bandBottom≈100.3 时线落在 y=99）。
            #   裁剪区域要覆盖它 ⇒ 从 bandBottom-3 起、高 6px，多留余量。
            y0 = max(0, c["bandBottom"] - 3)
            shot = page.screenshot(clip={"x": 0, "y": y0, "width": b["bodyW"], "height": 6})
            import base64
            import io
            try:
                from PIL import Image
                raw = shot if isinstance(shot, bytes) else base64.b64decode(shot.split(",", 1)[1])
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                px = img.load()
                w, h = img.size
                line_rgb = hex2rgb(c["borderBottomColor"])
                cols = []
                for x in range(w):
                    # 多行里任意一行命中线色即算该列有线
                    hit = False
                    for y in range(h):
                        if near(px[x, y], line_rgb, 10):
                            hit = True
                            break
                    cols.append(hit)
                cols_with_line = sum(1 for v in cols if v)
                ratio = cols_with_line / float(w)
                # 诊断：把「无线」的连续段列出来，真断口能立刻定位
                gaps = []
                g0 = None
                for x in range(w):
                    if not cols[x] and g0 is None:
                        g0 = x
                    elif cols[x] and g0 is not None:
                        gaps.append((g0, x - 1))
                        g0 = None
                if g0 is not None:
                    gaps.append((g0, w - 1))
                big_gaps = [gp for gp in gaps if gp[1] - gp[0] >= 3]
                check("C6 线在整幅宽度上连续（覆盖率 >= 98%%，实测 %.1f%%）" % (ratio * 100),
                      ratio >= 0.98, "ratio=%.4f  线色=%s  band底部y=%.1f  裁剪y0=%.1f  断口=%s" % (
                          ratio, c["borderBottomColor"], c["bandBottom"], y0, big_gaps[:6]))
                check("C7 没有 >=3px 的断口（线是真正贯通的）",
                      len(big_gaps) == 0, "断口=%s" % (big_gaps[:6],))
            except ImportError:
                print("  [SKIP] C6 需要 PIL，未安装")

            # ---------------- D. 颜色区分 ----------------
            print("\n=== D. 颜色：与内容区明显区分 ===")
            # ⚠️ v1.1.108：分隔线在 .tabbar-band 底边 ⇒ 线色从横带取；
            #   标题栏 band 的背景仍单独量（断言「标题栏 ≠ 标签栏 ≠ 内容区」三层色差）。
            d = page.evaluate(
                """() => {
                    const band = document.querySelector('.topbar-band');
                    const tabbar = document.querySelector('.tabbar-band');
                    const tabs = document.querySelector('.tabs');
                    const cs = getComputedStyle(band);
                    const tcs = getComputedStyle(tabbar);
                    const body = getComputedStyle(document.body);
                    return {
                        lineColor: tcs.borderBottomColor,
                        bandBg: cs.backgroundColor,
                        tabbarBg: tcs.backgroundColor,
                        bodyBg: body.backgroundColor,
                        strongVar: getComputedStyle(document.documentElement).getPropertyValue('--border-strong').trim(),
                        borderVar: getComputedStyle(document.documentElement).getPropertyValue('--border').trim(),
                        hasShadow: tcs.boxShadow !== 'none',
                        tabsTop: tabs ? tabs.getBoundingClientRect().top : null,
                        bandBgAlpha: (() => {
                            const m = cs.backgroundColor.match(/rgba?\\([^)]*?,\\s*([\\d.]+)\\s*\\)/);
                            return m ? parseFloat(m[1]) : 1;
                        })(),
                        tabbarBgAlpha: (() => {
                            const m = tcs.backgroundColor.match(/rgba?\\([^)]*?,\\s*([\\d.]+)\\s*\\)/);
                            return m ? parseFloat(m[1]) : 1;
                        })(),
                    };
                }"""
            )
            strong = hex2rgb(d["strongVar"])
            line = hex2rgb(d["lineColor"])
            check("D1 分隔线用 --border-strong（比 --border 重一档）",
                  near(line, strong, 8), "line=%s strong=%s" % (d["lineColor"], d["strongVar"]))
            check("D2 分隔线不是 --border（旧值）",
                  not near(line, hex2rgb(d["borderVar"]), 4),
                  "line=%s border=%s" % (d["lineColor"], d["borderVar"]))
            band_bg = hex2rgb(d["bandBg"])
            body_bg = hex2rgb(d["bodyBg"])
            tabbar_bg = hex2rgb(d["tabbarBg"])
            # ⚠️ D3 的正确判定（v1.1.105 修正）：
            #   原来的写法 `not near(band_bg, body_bg)` 是**反的** ——
            #   band 背景被删成透明时 backgroundColor = rgba(0,0,0,0)，
            #   与 body 的 #f6f8fa 差得极远 ⇒ near=False ⇒ not near=True ⇒ 断言通过
            #   ⇒ 「去掉背景」这种改动探针抓不到（反向验证 R5 假绿）。
            #   正确判定：band 必须①有实色（alpha>0，且不是纯黑）②且与 body 背景有可见差异。
            band_alpha = d.get("bandBgAlpha", 1)
            check("D3a band 有实色背景（不是 transparent）",
                  band_bg is not None and band_alpha > 0.5 and band_bg != (0, 0, 0),
                  "band=%s alpha=%s" % (d["bandBg"], band_alpha))
            check("D3b band 背景与内容区背景有可见差异（标题栏独立成块）",
                  band_bg is not None and body_bg is not None and not near(band_bg, body_bg, 6),
                  "band=%s body=%s" % (d["bandBg"], d["bodyBg"]))
            check("D4 标签栏横带带投影（浮在内容之上）", d["hasShadow"], str(d))
            # ⚠️ v1.1.108 新增：标题栏与标签栏**不能同色** ——
            #   第一版修法把横带背景也设成 --bg-elevated（白）⇒ 实测逐像素扫描
            #   y=68~103 全是 rgb(255,255,255) ⇒ 两者融成一片白，层次完全丢失。
            tabbar_alpha = d.get("tabbarBgAlpha", 1)
            check("D5 标签栏横带有实色背景（不是 transparent）",
                  tabbar_bg is not None and tabbar_alpha > 0.5 and tabbar_bg != (0, 0, 0),
                  "tabbar=%s alpha=%s" % (d["tabbarBg"], tabbar_alpha))
            check("D6 标题栏与标签栏底色有可见差异（不能融成一片白）",
                  band_bg is not None and tabbar_bg is not None and not near(band_bg, tabbar_bg, 6),
                  "标题栏=%s 标签栏=%s" % (d["bandBg"], d["tabbarBg"]))

            # ---------------- E. 回归 ----------------
            print("\n=== E. 回归（原有元素不许丢）===")
            e = page.evaluate(
                """() => {
                    const tb = document.querySelector('.topbar');
                    const tabs = document.querySelector('.tabs');
                    const wrap = document.querySelector('.content-scroll > .wrap');
                    const banner = document.querySelector('#updateBanner');
                    const ver = document.querySelector('#verPill');
                    const upd = document.querySelector('#tbCheckUpdate');
                    const h1 = tb ? tb.querySelector('h1') : null;
                    const sub = tb ? tb.querySelector('.sub') : null;
                    const tr = tb ? tb.querySelector('.topbar-right') : null;
                    return {
                        h1Text: h1 ? h1.textContent.trim() : null,
                        subText: sub ? sub.textContent.trim() : null,
                        verText: ver ? ver.textContent.trim() : null,
                        hasUpdateBtn: !!upd,
                        hasTopbarRight: !!tr,
                        /* ⚠️ v1.1.108：标签页现在在 .wrap.tabbar 里（横带内），
                           不在内容区 .wrap 里 ⇒ 断言要按新归属判断 */
                        tabsInTabbarWrap: tabs ? !!tabs.closest('.wrap.tabbar') : false,
                        tabsInContentWrap: tabs ? !!tabs.closest('.content-scroll > .wrap') : false,
                        tabsInBand: tabs ? !!tabs.closest('.topbar-band') : false,
                        bannerInWrap: banner ? !!banner.closest('.content-scroll > .wrap') : false,
                        bannerInBand: banner ? !!banner.closest('.topbar-band') : false,
                        /* ⚠️ v1.2.66：横幅搬到「标题栏与标签栏之间」的独立横带
                           ⇒ 它既不在内容区 .wrap 里，也不在 .topbar-band 内，
                             而是 body 的直接子元素（block 级横带）。 */
                        bannerInUpdateBand: banner
                            ? banner.classList.contains('update-band')
                              && banner.parentElement === document.body : false,
                        wrapExists: !!wrap,
                    };
                }"""
            )
            check("E1 标题文字还在", e["h1Text"] == "FnHub", str(e))
            check("E2 副标题还在", bool(e["subText"]) and "飞牛" in e["subText"], str(e))
            # 版本胶囊的期望值从 manifest 动态读，不写死版本号
            # （写死 ⇒ 每升一版都要改探针，容易漏改变成假红）
            import re as _re
            manifest_path = os.path.join(ROOT, "manifest")
            expect_ver = ""
            try:
                with open(manifest_path, encoding="utf-8") as fh:
                    for ln in fh:
                        if ln.startswith("version"):
                            m = _re.search(r"=\s*([0-9.]+)", ln)
                            if m:
                                expect_ver = "v" + m.group(1)
                            break
            except Exception:
                pass
            check("E3 版本胶囊还在且与 manifest 一致（%s）" % (expect_ver or "?"),
                  bool(expect_ver) and e["verText"] == expect_ver, str(e))
            check("E4 「检查更新」按钮还在", e["hasUpdateBtn"], str(e))
            check("E5 顶栏右侧容器还在", e["hasTopbarRight"], str(e))
            check("E6 标签页在标签栏横带内（不在内容区 .wrap）",
                  e["tabsInTabbarWrap"] and not e["tabsInContentWrap"] and not e["tabsInBand"], str(e))
            # ⚠️ v1.2.66：E7 的语义已翻转。
            #   【旧断言】「更新横幅仍在内容区 .wrap 里」（v1.1.108 把它当内容级提示）。
            #   【新要求】老板 2026-12-15：「更新消息不应该在个性化设置标签页顶部显示，
            #     应该放到顶部标题栏下方显示」⇒ 横幅现在是自己一条固定横带，
            #     不在内容区、也不塞进标题栏横带（否则头部会多一层白底）。
            check("E7 更新横幅是独立横带（不在内容区 .wrap、也不在标题栏横带内）",
                  e["bannerInUpdateBand"] and not e["bannerInWrap"] and not e["bannerInBand"],
                  str(e))

            # ⚠️ v1.1.108：E8 的语义已变。
            #   【旧断言】「标签页与分隔线之间有留白 >= 12px」——
            #     那是在 v1.1.107 结构下（标签栏在内容区 .wrap 里，
            #     标签栏上方留 12px、标签栏下方靠 .tabs 的 margin-bottom 撑出间隔）。
            #   【新结构】标签栏独立成 .tabbar-band（固定在顶部），
            #     标签栏紧贴标题栏、其底边就是分隔线 ⇒ gap=0 是**预期行为**，
            #     若这里还断言 >=12px 就是拿旧语义卡新结构（假红）。
            #   【新语义】头部三层的分界必须清晰：
            #     ① 标签栏与横带顶边之间保留老板要求的 16px 上间距
            #        （v1.1.108 抽横带时写成 0 ⇒ 老板实机截图指出「上间距没了」）
            #     ② 标签栏横带底边 == 分隔线（线在横带底，已由 C5b 断言）
            #     ③ 标题栏与标签栏底色有可见差异（已在 D6 断言）
            #   ⚠️ 旧写法 `d["tabsTop"] - c["bandBottom"]` 是**量反了**：
            #     tabsTop = 标签栏顶部，bandBottom = 横带底边 ⇒ 差值恒为负。
            #     正确：标签栏顶部 应等于 **横带顶部 + 16px 上间距**。
            gap = d["tabsTop"] - c["bandTop"]
            check("E8 标签栏与横带顶边保留 16px 上间距（实测 %.1fpx）" % gap,
                  abs(gap - 16.0) <= 0.6, "gap=%.1f  tabsTop=%.2f bandTop=%.2f"
                  % (gap, d["tabsTop"], c["bandTop"]))

            # ⚠️ v1.1.108 新增：内容区顶部仍须保留 v1.1.107 定的 12px 留白
            #   （老板实机截图要求「标签栏顶部空白再小一点」→ 25.6px 收到 12px）。
            #   ⚠️ 这条留白现在落在**内容区 .wrap 的 padding-top** 上，
            #   不再落在标签栏上方 ⇒ 用「内容区首个可见子元素 top − 横带底边」量。
            e2 = page.evaluate(
                """() => {
                    const csc = document.querySelector('.content-scroll');
                    const wrap = csc ? csc.querySelector('.wrap') : null;
                    const tb = document.querySelector('.tabbar-band');
                    let firstKid = null;
                    if (wrap) {
                        for (const k of wrap.children) {
                            const r = k.getBoundingClientRect();
                            if (r.height > 0) { firstKid = k; break; }
                        }
                    }
                    return {
                        padTop: wrap ? getComputedStyle(wrap).paddingTop : null,
                        contentTop: firstKid ? +firstKid.getBoundingClientRect().top.toFixed(2) : null,
                        tabbarBottom: tb ? +tb.getBoundingClientRect().bottom.toFixed(2) : null,
                    };
                }"""
            )
            content_gap = (e2["contentTop"] - e2["tabbarBottom"]) if (e2["contentTop"] is not None
                                                                 and e2["tabbarBottom"] is not None) else None
            check("E9 内容区顶部仍保留 12px 留白（实测 %.1fpx，padTop=%s）"
                  % (content_gap if content_gap is not None else -1, e2["padTop"]),
                  content_gap is not None and abs(content_gap - 12.0) <= 2.0, str(e2))

            # ★ 最硬的「双线」检查：截下分隔线那几行，逐行扫描 ——
            #   正确态应该**只有一条**线色行（横带底边的 --border-strong），
            #   若同时存在 --border（浅）行 ⇒ 就是双线（实测 y=104 #d8dee4 + y=105 #c0c8d0）。
            try:
                from PIL import Image
                import base64
                import io
                y0 = max(0, int(c["bandBottom"]) - 6)
                shot = page.screenshot(clip={"x": 0, "y": y0, "width": b["bodyW"], "height": 12})
                raw = shot if isinstance(shot, bytes) else base64.b64decode(shot.split(",", 1)[1])
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                px = img.load()
                w, h = img.size
                strong_line = hex2rgb(d["lineColor"])
                old_line = hex2rgb(d["borderVar"])
                strong_rows = []
                old_rows = []
                for y in range(h):
                    s_hit = 0
                    o_hit = 0
                    for x in range(0, w, 7):
                        p = px[x, y]
                        if near(p, strong_line, 10):
                            s_hit += 1
                        elif near(p, old_line, 6):
                            o_hit += 1
                    if s_hit > w / 7 * 0.9:
                        strong_rows.append(y + y0)
                    if o_hit > w / 7 * 0.9:
                        old_rows.append(y + y0)
                check("E10 分隔线只有一行（无 --border 叠加的双线，强线行=%s 旧线行=%s）"
                      % (strong_rows, old_rows),
                      len(strong_rows) == 1 and len(old_rows) == 0,
                      "强线行=%s 旧线行=%s 裁剪y0=%d" % (strong_rows, old_rows, y0))
            except ImportError:
                print("  [SKIP] E10 需要 PIL，未安装")

            # ---------------- F. 窄屏 ----------------
            print("\n=== F. 窄屏（响应式）===")
            page.set_viewport_size({"width": 620, "height": 900})
            page.wait_for_timeout(400)
            f = page.evaluate(
                """() => {
                    const band = document.querySelector('.topbar-band');
                    const tb = document.querySelector('.topbar');
                    const r = band.getBoundingClientRect();
                    const cs = getComputedStyle(band);
                    const tr = tb.getBoundingClientRect();
                    const bw = document.body.clientWidth;
                    return {
                        left: r.left, right: r.right, vw: document.documentElement.clientWidth,
                        bodyW: bw, width: r.width,
                        borderBottomWidth: cs.borderBottomWidth,
                        tbHeight: tr.height,
                        hasHScroll: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
                    };
                }"""
            )
            check("F1 窄屏 band 仍铺满 body", abs(f["width"] - f["bodyW"]) <= 1, str(f))
            check("F2 窄屏 band 左右仍贴边",
                  f["left"] <= 0.5 and f["right"] >= f["bodyW"] - 0.5, str(f))
            check("F3 窄屏无横向滚动条", not f["hasHScroll"], str(f))
            check("F4 窄屏标题栏高度正常（8 < h < 220，实测 %.1f）" % f["tbHeight"],
                  8 < f["tbHeight"] < 220, str(f))

            browser.close()
    finally:
        httpd.shutdown()

    print("\n" + "=" * 62)
    print("通过 %d 项 / 失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        print("\n失败明细：")
        for n, d in FAIL:
            print("  ✗ %s   %s" % (n, d))
        sys.exit(1)
    print("✅ 全部通过")


if __name__ == "__main__":
    main()
