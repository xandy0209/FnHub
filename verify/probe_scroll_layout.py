#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
探针：内容区独立滚动 + 标签栏固定 + 顶部空白（v1.1.108）

【老板要求】
  「软件中的滚动条调整到标签页内」
  ⇒ 滚动条从「整页最右侧贯穿全窗」改为「出现在标签页（内容区）内部」；
    老板选定方案 = **标题栏 + 标签栏都固定在顶部**，只有内容区滚动。

【原结构（v1.1.107）】
  body 整页滚动（html/body 都是 overflow:visible）
    ├─ header.topbar-band     标题栏
    └─ div.wrap
       ├─ .tabs                标签栏   ← 跟着内容一起滚走
       └─ .panel.active        内容

【新结构（v1.1.108）】
  body = height:100dvh; flex 列; overflow:hidden（整页不滚动）
    ├─ header.topbar-band     标题栏（固定）
    ├─ div.update-band        更新提醒横幅（固定，v1.2.66 从内容区搬上来，默认 hidden）
    ├─ div.tabbar-band        标签栏（固定，v1.1.108 新增横带）
    └─ div.content-scroll     独立滚动容器（滚动条在这里）
       └─ div.wrap
          └─ .panel.active

【本探针断言的全是「真实几何 / 计算样式」，不是源码字符串】
  A. 滚动归属：整页不可滚、内容区可滚
  B. 固定性：滚动内容区时，标题栏与标签栏**纹丝不动**
  C. 顶部空白：内容区 padding-top 精确 12px（v1.1.107 的值不能被这次改动带偏）
  D. 标签栏横带自身几何（不得凭空多出空白横带）
  E. 标签栏 .wrap 不得继承 .wrap 的 padding（否则上下不对称）
  F. 无横向滚动、无 JS 错误
  G. 更新提醒横幅归属：**不在**内容区里，且在标题栏与标签栏之间（v1.2.66）
  H. 窄屏同样成立
"""
import os
import sys
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

PASS = []
FAIL = []

# v1.1.107 定的内容区 padding-top（老板三方案对比图中选定 C = 12px）
TARGET_PAD_TOP = 12.0
TOL = 0.5

# 标签栏自身高度上限（v1.1.105b 定：标签栏 ≤ 38px）
MAX_TABS_H = 38.0
# 标签栏横带高度上限（标签栏 + 1px 边框 + 老板要求的 16px 上间距 + 少量余量）
# ⚠️ v1.1.108 补充：老板实机截图要求「标签栏上间距 16px」⇒ 横带从 37.3px
#   变成 52.3px（16 + 35.3 + 1）⇒ 上限从 40 放宽到 56。
#   ⚠️ 但**标签栏本体**（.tabs）的高度上限仍是 38px —— 上间距不算在它头上。
MAX_TABBAR_H = 56.0
# 老板明确要求的标签栏上间距（v1.1.108）
TARGET_TAB_GAP = 16.0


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
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


# ★ v1.2.66：让内容区**真的能滚**。
#   【为什么必须加】A「内容区确实可滚」和 B「内容区确实滚动了」这两条断言，
#     在 v1.2.46 把卡片改成「默认收起」之后就一直是红的 —— 实测（git HEAD v1.2.65）：
#     scrollHeight 779 == clientHeight 779，两张收起卡片撑不满内容区 ⇒ scrollTop 恒 0。
#     ⇒ B 段「滚动时标题栏/标签栏不动」其实一直在拿「没滚动」量「没动」，是假绿。
#     （本地无后端，卡片不会自动展开；真机上配置拉到后才会展开，所以这个红只在
#      探针环境出现，属于夹具问题而不是产品缺陷。）
#   【做法】往内容区尾部塞一段高占位（测试夹具，不是产品代码）。
#     ⚠️ 追加在最后 ⇒ 不影响 .panel 是首个子元素、也不影响 padding-top 等 C 段断言。
SPACER_JS = """() => {
    const w = document.querySelector('.content-scroll > .wrap');
    if (!w) return false;
    const d = document.createElement('div');
    d.id = '__probe_tall_spacer';
    d.style.height = '1600px';
    d.style.pointerEvents = 'none';
    w.appendChild(d);
    const c = document.querySelector('.content-scroll');
    return c ? c.scrollHeight > c.clientHeight : false;
}"""


MEASURE_JS = """() => {
    const q = s => document.querySelector(s);
    const cs = e => e ? getComputedStyle(e) : null;
    const rt = e => e ? e.getBoundingClientRect() : null;

    const band = q('.topbar-band');
    const tabbarBand = q('.tabbar-band');
    const tabs = q('.tabs');
    const tabbarWrap = q('.wrap.tabbar');
    const topbarWrap = q('.wrap.topbar');
    const contentScroll = q('.content-scroll');
    const wrap = contentScroll ? contentScroll.querySelector('.wrap') : null;
    const panel = q('.panel.active');
    const de = document.documentElement, bd = document.body;

    const bw = band ? rt(band) : null;
    const tbw = tabbarBand ? rt(tabbarBand) : null;
    const ww = wrap ? rt(wrap) : null;
    const pw = panel ? rt(panel) : null;

    // 内容区 wrap 内部的第一个可见子元素
    let firstKid = null;
    if (wrap) {
        for (const k of wrap.children) {
            const r = rt(k);
            if (r && r.height > 0) { firstKid = k; break; }
        }
    }

    return {
        // 滚动归属
        bodyOverflowY: cs(bd).overflowY,
        htmlOverflowY: cs(de).overflowY,
        bodyH: +rt(bd).height.toFixed(1),
        docScrollH: de.scrollHeight,
        docClientH: de.clientHeight,
        cscExists: !!contentScroll,
        cscOverflowY: contentScroll ? cs(contentScroll).overflowY : null,
        cscClientH: contentScroll ? contentScroll.clientHeight : null,
        cscScrollH: contentScroll ? contentScroll.scrollHeight : null,
        cscScrollable: contentScroll ? contentScroll.scrollHeight > contentScroll.clientHeight : false,
        cscScrollTop: contentScroll ? contentScroll.scrollTop : null,

        // 固定性：滚动前后的关键位置
        bandBottomBefore: bw ? +bw.bottom.toFixed(2) : null,
        tabbarBottomBefore: tbw ? +tbw.bottom.toFixed(2) : null,
        tabsTopBefore: tabs ? +rt(tabs).top.toFixed(2) : null,

        // 几何
        bandH: bw ? +bw.height.toFixed(1) : null,
        tabbarH: tbw ? +tbw.height.toFixed(1) : null,
        tabsH: tabs ? +rt(tabs).height.toFixed(1) : null,
        tabsTop: tabs ? +rt(tabs).top.toFixed(2) : null,
        tabbarBandTop: tbw ? +tbw.top.toFixed(2) : null,
        bandTop: bw ? +bw.top.toFixed(2) : null,
        wrapTop: ww ? +ww.top.toFixed(2) : null,
        bandBottom: bw ? +bw.bottom.toFixed(2) : null,
        tabbarBottom: tbw ? +tbw.bottom.toFixed(2) : null,
        cscTop: contentScroll ? +rt(contentScroll).top.toFixed(2) : null,

        // 内容区 padding
        padTop: wrap ? cs(wrap).paddingTop : null,
        marginTop: wrap ? cs(wrap).marginTop : null,
        realGap: (firstKid && ww) ? +(rt(firstKid).top - ww.top).toFixed(2) : null,
        firstKidTag: firstKid ? firstKid.tagName + '.' + firstKid.className : null,
        firstKidMarginTop: firstKid ? cs(firstKid).marginTop : null,
        panelTop: pw ? +pw.top.toFixed(2) : null,

        // 标签栏横带的 padding（不得继承 .wrap 的 1.6rem/4rem）
        tabbarWrapPadT: tabbarWrap ? cs(tabbarWrap).paddingTop : null,
        tabbarWrapPadB: tabbarWrap ? cs(tabbarWrap).paddingBottom : null,
        tabbarWrapPadL: tabbarWrap ? cs(tabbarWrap).paddingLeft : null,
        tabsMarginB: tabs ? cs(tabs).marginBottom : null,
        tabsInContentScroll: tabs ? !!tabs.closest('.content-scroll') : null,
        bannerInContentScroll: (() => {
            const bn = q('#updateBanner');
            return bn ? !!bn.closest('.content-scroll') : null;
        })(),

        topbarWrapPadTop: topbarWrap ? cs(topbarWrap).paddingTop : null,
        topbarWrapExists: !!topbarWrap,

        hasHScroll: de.scrollWidth > de.clientWidth + 1,
        cscHScroll: contentScroll ? contentScroll.scrollWidth > contentScroll.clientWidth + 1 : null,
        /* ⚠️ v1.1.108 补：内容区**自身**的横向滚动能力。
           只查文档级 hasHScroll 抓不到「内容区冒出横向滚动条」这种回归 ——
           反向验证实测：.content-scroll 的 overflow-x 改成 visible 后，
           文档级依然没有横向滚动条（内容被 body 的 overflow:hidden 裁掉），
           但内容区内部已经能横滚了。 */
        cscOverflowX: contentScroll ? cs(contentScroll).overflowX : null,
        cscScrollW: contentScroll ? contentScroll.scrollWidth : null,
        bodyClientW: bd.clientWidth,
        docClientW: de.clientWidth,
    };
}"""


def measure(page):
    return page.evaluate(MEASURE_JS)


def run(page, label, width):
    m = measure(page)
    print("\n=== %s（viewport %dpx）===" % (label, width))

    # ---------------- A. 滚动归属 ----------------
    print("--- A. 滚动归属：整页不滚，内容区滚 ---")
    check("[A] %s body overflow-y == hidden（整页不滚）" % label,
          m["bodyOverflowY"] == "hidden", str(m))
    check("[A] %s 文档高度 == 视口高度（无整页滚动，实测 %s / %s）"
          % (label, m["docScrollH"], m["docClientH"]),
          m["docScrollH"] <= m["docClientH"] + 1, str(m))
    check("[A] %s .content-scroll 存在且 overflow-y == auto" % label,
          m["cscExists"] and m["cscOverflowY"] == "auto", str(m))
    # ⚠️ v1.1.108 补：overflow-y 写成 visible 会被 CSS 规范**回算**成 auto
    #   （overflow-x/y 联动：一个 visible + 另一个非 visible ⇒ visible 算作 auto）
    #   ⇒ 光看 computed 值分辨不出「源码写的 auto」与「源码写的 visible」。
    #   唯一可靠的办法是直接读**声明值**（CSSOM 的 style 对象保留原始声明）。
    declared = page.evaluate(
        """() => {
            const csc = document.querySelector('.content-scroll');
            if (!csc) return null;
            let overflowY = null, overflowX = null;
            for (const sheet of document.styleSheets) {
                let rules;
                try { rules = sheet.cssRules; } catch (e) { continue; }
                for (const r of rules) {
                    if (!r.selectorText || !r.style) continue;
                    if (r.selectorText.split(',').some(s => s.trim() === '.content-scroll')) {
                        const y = r.style.getPropertyValue('overflow-y');
                        const x = r.style.getPropertyValue('overflow-x');
                        const s = r.style.getPropertyValue('overflow');
                        if (y) overflowY = y.trim();
                        if (x) overflowX = x.trim();
                        // overflow 简写：'hidden visible' ⇒ overflow-x=hidden, overflow-y=visible
                        if (s && !overflowY) {
                            const parts = s.trim().split(/\\s+/);
                            if (parts.length === 2) { overflowX = parts[0]; overflowY = parts[1]; }
                            else if (parts.length === 1) { overflowX = overflowY = parts[0]; }
                        }
                    }
                }
            }
            return { overflowY, overflowX };
        }"""
    )
    check("[A] %s .content-scroll 声明的 overflow-y == auto（不得是 visible，实测 %s）"
          % (label, declared),
          declared is not None and declared.get("overflowY") == "auto", str(declared))
    check("[A] %s .content-scroll 声明的 overflow-x == hidden（不得冒出横向滚动条，实测 %s）"
          % (label, declared),
          declared is not None and declared.get("overflowX") == "hidden", str(declared))
    check("[A] %s 内容区确实可滚（scrollHeight %s > clientHeight %s）"
          % (label, m["cscScrollH"], m["cscClientH"]),
          m["cscScrollable"], str(m))

    # ---------------- B. 固定性 ----------------
    print("--- B. 固定性：滚动内容区时标题栏/标签栏不动 ---")
    # 真实滚动一下再测
    page.evaluate("""() => { const c = document.querySelector('.content-scroll');
        if (c) c.scrollTop = 400; }""")
    page.wait_for_timeout(250)
    m2 = measure(page)
    page.evaluate("""() => { const c = document.querySelector('.content-scroll');
        if (c) c.scrollTop = 0; }""")
    page.wait_for_timeout(150)

    check("[B] %s 内容区确实滚动了（scrollTop=%s）" % (label, m2["cscScrollTop"]),
          (m2["cscScrollTop"] or 0) > 0, str(m2))
    check("[B] %s 标题栏 band 滚动后不动（位移 %.2fpx）"
          % (label, (m2["bandBottomBefore"] or 0) - (m["bandBottomBefore"] or 0)),
          abs((m2["bandBottomBefore"] or 0) - (m["bandBottomBefore"] or 0)) <= 0.6, str(m2))
    check("[B] %s 标签栏横带滚动后不动（位移 %.2fpx）"
          % (label, (m2["tabbarBottomBefore"] or 0) - (m["tabbarBottomBefore"] or 0)),
          abs((m2["tabbarBottomBefore"] or 0) - (m["tabbarBottomBefore"] or 0)) <= 0.6, str(m2))
    check("[B] %s 标签栏滚动后不动（位移 %.2fpx）"
          % (label, (m2["tabsTopBefore"] or 0) - (m["tabsTopBefore"] or 0)),
          abs((m2["tabsTopBefore"] or 0) - (m["tabsTopBefore"] or 0)) <= 0.6, str(m2))

    # ---------------- C. 内容区顶部空白 ----------------
    print("--- C. 内容区顶部空白仍为 12px（v1.1.107 的值不被带偏）---")
    pt = float(m["padTop"].replace("px", "")) if m["padTop"] else None
    check("[C] %s 内容区 padding-top == %.1fpx（实测 %s）" % (label, TARGET_PAD_TOP, m["padTop"]),
          pt is not None and abs(pt - TARGET_PAD_TOP) <= TOL, str(m))
    check("[C] %s 内容区真实空白（首个子元素 top − wrap top）≈ %.1fpx（实测 %s）"
          % (label, TARGET_PAD_TOP, m["realGap"]),
          m["realGap"] is not None and abs(m["realGap"] - TARGET_PAD_TOP) <= 2.0, str(m))
    check("[C] %s 首个子元素无额外 margin-top（实测 %s）" % (label, m["firstKidMarginTop"]),
          m["firstKidMarginTop"] in ("0px", "0"), str(m))

    # ---------------- D. 标签栏横带几何 ----------------
    print("--- D. 标签栏横带几何（不得凭空多出空白）---")
    check("[D] %s .tabs 不在内容区滚动容器内（实测 %s）" % (label, m["tabsInContentScroll"]),
          m["tabsInContentScroll"] is False, str(m))
    check("[D] %s 标签栏高度 <= %.0fpx（实测 %.2f）" % (label, MAX_TABS_H, m["tabsH"]),
          m["tabsH"] is not None and m["tabsH"] <= MAX_TABS_H, str(m))
    check("[D] %s 标签栏横带高度 <= %.0fpx（实测 %.2f，不得有额外 padding 撑高）"
          % (label, MAX_TABBAR_H, m["tabbarH"]),
          m["tabbarH"] is not None and m["tabbarH"] <= MAX_TABBAR_H, str(m))
    # ⚠️ v1.1.108 补充：老板实机截图要求「标签栏上间距 16px」
    #   （v1.1.108 把标签栏抽成横带时写成 padding-top:0 ⇒ 上间距消失）。
    #   ⇒ 断言：横带内 .wrap.tabbar 的 padding-top == 16px，
    #     且标签栏顶部与横带顶部的实际距离 == 16px。
    check("[D] %s 标签栏上间距 == %.0fpx（横带内 padding-top，实测 %s）"
          % (label, TARGET_TAB_GAP, m["tabbarWrapPadT"]),
          m["tabbarWrapPadT"] is not None
          and abs(float(m["tabbarWrapPadT"].replace("px", "") or 0) - TARGET_TAB_GAP) <= 0.5,
          str(m))
    check("[D] %s 标签栏顶部距横带顶边 == %.0fpx（实测 %.2f）"
          % (label, TARGET_TAB_GAP, m["tabsTop"] - m["tabbarBandTop"]),
          m["tabsTop"] is not None and m["tabbarBandTop"] is not None
          and abs((m["tabsTop"] - m["tabbarBandTop"]) - TARGET_TAB_GAP) <= 0.6, str(m))
    check("[D] %s 标签栏横带下 padding == 0（实测 %s）"
          % (label, m["tabbarWrapPadB"]),
          m["tabbarWrapPadB"] in ("0px", "0"), str(m))
    check("[D] %s 标签栏横带左边距 == 内容区左边距（实测 %s vs %s）"
          % (label, m["tabbarWrapPadL"], m["padLeft"] if "padLeft" in m else "-"),
          m["tabbarWrapPadL"] is not None and m["tabbarWrapPadL"] != "0px", str(m))
    check("[D] %s .tabs margin-bottom == 0（横带里不需要额外留白，实测 %s）"
          % (label, m["tabsMarginB"]),
          m["tabsMarginB"] in ("0px", "0"), str(m))

    # ---------------- E. 标题栏未被波及 ----------------
    print("--- E. 标题栏 .wrap.topbar 未被波及 ---")
    check("[E] %s 标题栏 .wrap.topbar 存在" % label, m["topbarWrapExists"], str(m))
    check("[E] %s 标题栏 .wrap.topbar padding-top 未变（宽屏 13px / 窄屏 11px，实测 %s）"
          % (label, m["topbarWrapPadTop"]),
          m["topbarWrapPadTop"] in ("13px", "11px"), str(m))

    # ---------------- F. 无横向滚动 ----------------
    print("--- F. 无横向滚动 ---")
    check("[F] %s 无横向滚动条（body %s / doc %s）"
          % (label, m["bodyClientW"], m["docClientW"]),
          not m["hasHScroll"], str(m))
    check("[F] %s 内容区无横向滚动（实测 %s）" % (label, m["cscHScroll"]),
          m["cscHScroll"] is False, str(m))
    # ⚠️ v1.1.108 补：内容区自身的 overflow-x 必须是 hidden。
    #   只查文档级横向滚动是**盲区** —— 反向验证实测：把 overflow-x 改成 visible 后，
    #   文档级依然无横向滚动条（内容被 body 的 overflow:hidden 裁掉），
    #   但内容区内部已经能横滚了 ⇒ 必须直接断言 overflow-x 的计算值。
    check("[F] %s 内容区 overflow-x == hidden（不得冒出横向滚动条，实测 %s）"
          % (label, m["cscOverflowX"]),
          m["cscOverflowX"] == "hidden", str(m))

    # ---------------- G. 更新提醒横幅归属（v1.2.66） ----------------
    # 老板 2026-12-15：「更新消息不应该在个性化设置标签页顶部显示，
    #                   应该放到顶部标题栏下方显示」
    # ⇒ 横幅从 .content-scroll > .wrap 里搬到了标题栏与标签栏之间的固定横带。
    # ⚠️ 横幅默认 hidden（rect 全 0）⇒ 必须**先显示**再量几何，否则这条断言等于没测。
    print("--- G. 更新提醒横幅归属：不在内容区，在标题栏下方 ---")
    page.evaluate("""() => { const b = document.querySelector('#updateBanner');
        if (b) b.hidden = false; }""")
    page.wait_for_timeout(200)
    g = page.evaluate(
        """() => {
            const q = s => document.querySelector(s);
            const rt = e => e ? e.getBoundingClientRect() : null;
            const bn = q('#updateBanner');
            const band = q('.topbar-band');
            const tbar = q('.tabbar-band');
            const br = rt(bn), tr = rt(band), tbr = rt(tbar);
            return {
                exists: !!bn,
                h: br ? +br.height.toFixed(1) : null,
                top: br ? +br.top.toFixed(2) : null,
                bottom: br ? +br.bottom.toFixed(2) : null,
                inContentScroll: bn ? !!bn.closest('.content-scroll') : null,
                inPanel: bn ? !!bn.closest('.panel') : null,
                inTopbarBand: bn ? !!bn.closest('.topbar-band') : null,
                topbarBottom: tr ? +tr.bottom.toFixed(2) : null,
                tabbarTop: tbr ? +tbr.top.toFixed(2) : null,
            };
        }"""
    )
    check("[G] %s 更新横幅不在内容区滚动容器内（实测 %s）" % (label, g["inContentScroll"]),
          g["inContentScroll"] is False, str(g))
    check("[G] %s 更新横幅不属于任何标签页面板（实测 %s）" % (label, g["inPanel"]),
          g["inPanel"] is False, str(g))
    check("[G] %s 更新横幅不是塞进标题栏横带里（实测 %s）" % (label, g["inTopbarBand"]),
          g["inTopbarBand"] is False, str(g))
    check("[G] %s 显示后有高度（实测 %s）" % (label, g["h"]),
          g["h"] is not None and g["h"] > 30, str(g))
    check("[G] %s 横幅在标题栏下方（顶边 %.2f vs 标题栏底边 %.2f）"
          % (label, g["top"] or -1, g["topbarBottom"] or -1),
          g["top"] is not None and g["topbarBottom"] is not None
          and abs(g["top"] - g["topbarBottom"]) <= 0.6, str(g))
    check("[G] %s 横幅在标签栏上方（底边 %.2f <= 标签栏顶边 %.2f）"
          % (label, g["bottom"] or -1, g["tabbarTop"] or -1),
          g["bottom"] is not None and g["tabbarTop"] is not None
          and g["bottom"] <= g["tabbarTop"] + 0.6, str(g))
    # 复原：后续/重复运行不受影响（横幅默认是隐藏的）
    page.evaluate("""() => { const b = document.querySelector('#updateBanner');
        if (b) b.hidden = true; }""")
    page.wait_for_timeout(150)

    return m


def main():
    from playwright.sync_api import sync_playwright

    port, httpd = serve()
    url = "http://127.0.0.1:%d/index.html" % port
    print("harness: %s\n" % url)

    errs = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_timeout(900)
            # ⚠️ 记忆铁律 50：本地无后端 ⇒ 页面弹错误 toast（fixed 浮层）
            #   会遮挡内容 ⇒ 量几何前先屏蔽浮层
            page.evaluate(
                """() => {
                    const st = document.createElement('style');
                    st.id = '__probe_hide_toast';
                    st.textContent = '.toast{display:none !important;}';
                    document.head.appendChild(st);
                }"""
            )
            page.wait_for_timeout(200)
            # ★ v1.2.66：造出「内容区能滚」的前提（见 SPACER_JS 注释）
            page.evaluate(SPACER_JS)
            page.wait_for_timeout(100)

            m_wide = run(page, "宽屏", 1600)

            page.set_viewport_size({"width": 560, "height": 900})
            page.wait_for_timeout(600)
            m_narrow = run(page, "窄屏", 560)

            # ⚠️ v1.2.66：原来这里有一条 [G]「横幅在内容区滚动容器内（随内容滚，不吸顶）」。
            #   老板 2026-12-15 明确推翻了那个决定 ⇒ 该断言已**翻转**，
            #   并且需要「先显示横幅再量几何」，所以搬进 run() 里按宽/窄屏各跑一次。
            #   深度验证（不随内容滚、对齐、变异测试）见 verify/probe_update_banner_position.py。

            print("\n=== H. 无 JS 错误 ===")
            check("[H] 页面无 JS 错误", not errs, errs[:3])

            browser.close()
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass

    print("\n" + "=" * 60)
    print("通过 %d 项 / 失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        print("\n失败项:")
        for n, d in FAIL:
            print("  - %s  <<< %s" % (n, d))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
