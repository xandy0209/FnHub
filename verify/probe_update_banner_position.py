#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
探针：更新提醒横幅的位置归属（v1.2.66）

【老板要求（2026-12-15）】
  「更新消息不应该在个性化设置标签页顶部显示，应该放到顶部标题栏下方显示，请调整。」

【改动前（v1.1.108 ~ v1.2.65）】
  body
    ├─ header.topbar-band
    ├─ div.tabbar-band
    └─ div.content-scroll            ← 独立滚动容器
       └─ div.wrap
          ├─ div.update-banner#updateBanner   ← ⚠️ 横幅在这儿：内容区顶部、随内容滚
          └─ div.panel.active

【改动后（v1.2.66）】
  body
    ├─ header.topbar-band
    ├─ div.update-band#updateBanner  ← ★ 横幅搬到这儿：固定横带，不随内容滚
    ├─ div.tabbar-band
    └─ div.content-scroll
       └─ div.wrap
          └─ div.panel.active

【本探针断言的全是「真实几何 / 计算样式 / 真实滚动」，不是源码字符串】
  A. 默认隐藏：hidden 属性必须真的让它不可见（⚠️ 最容易被 display 覆盖的坑）
  B. 归属：不在滚动容器里、不在任何面板里、不在标题栏/标签栏横带里、是 body 直接子元素
  C. 位置：横幅顶边贴标题栏底边、底边在标签栏顶边之上、标签栏底边贴着内容区顶边
  D. 显示后：内容区**变矮**（被推开）而不是被盖住；内容区首个子元素不再是横幅
  E. 固定性：滚动内容区 400px，横幅与标题栏/标签栏**纹丝不动**（老板要的就是这个）
  F. 对齐：横幅内文字左右边缘与内容区卡片对齐（宽屏 + 窄屏各一次）
  G. 窄屏（560px）同样成立、不横向溢出
  H. 无 JS 错误

【为什么必须做变异测试（记忆铁律 118）】
  这条需求天然容易被「只改 DOM 位置」骗过去：把横幅挪到 fixed 区里却忘了
  [hidden] 规则、或者挪进 .tabbar-band 里看着也像「在标题栏下方」——
  这些都能让「位置对不对」的粗判据变绿。所以本探针带三个变异器，
  每个都必须让**指定**的断言变红，否则视为探针无效（假绿）：
    M1 把横幅搬回 .content-scroll > .wrap（旧位置）  ⇒ B1 / E1 必须红
    M2 删掉 [hidden]{display:none} 并给横带加 display:flex ⇒ A2 / A3 必须红
    M3 把横带左右内边距改成 1.1rem（与内容区不一致） ⇒ F1 必须红
"""
import os
import re
import shutil
import sys
import tempfile
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

# 对齐容差（px）：-.6 给浏览器亚像素取整；对齐用 2px（人眼可辨的临界）
TOL = 0.6
ALIGN_TOL = 2.0

# 横幅显示后的最小高度：内容行（标题+changelog）撑起来至少 30px
MIN_BAND_H = 30.0

# 内容区滚动的距离（与 probe_scroll_layout 一致）
SCROLL_BY = 400

PASS = []
FAIL = []


def check(cid, name, cond, detail=""):
    if cond:
        PASS.append("%s %s" % (cid, name))
        print("  [PASS] %s %s" % (cid, name))
    else:
        FAIL.append(("%s %s" % (cid, name), detail))
        print("  [FAIL] %s %s  <<< %s" % (cid, name, detail))


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_handler(root):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=root, **kw)

        def log_message(self, *a):
            pass

    return Handler


def serve(root):
    port = free_port()
    httpd = socketserver.TCPServer(("127.0.0.1", port), make_handler(root))
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


# ---------------------------------------------------------------- 测量 JS

MEASURE_HIDDEN_JS = """() => {
    const band = document.querySelector('#updateBanner');
    if (!band) return { exists: false };
    const cs = getComputedStyle(band);
    const rt = band.getBoundingClientRect();
    const csc = document.querySelector('.content-scroll');
    const panel = document.querySelector('.panel.active');
    return {
        exists: true,
        hiddenAttr: band.hasAttribute('hidden'),
        display: cs.display,
        visibleH: +rt.height.toFixed(2),
        inContentScroll: !!band.closest('.content-scroll'),
        inPanel: !!band.closest('.panel'),
        inTopbarBand: !!band.closest('.topbar-band'),
        inTabbarBand: !!band.closest('.tabbar-band'),
        parentIsBody: band.parentElement === document.body,
        /* 让 JS 的写法（b.hidden = false/true）能成功切换，就靠这个属性 */
        idOk: band.id === 'updateBanner',
        /* 横幅隐藏时内容区的几何：显示后要能对比出「内容区变矮、面板下移」 */
        cscH: csc ? +csc.getBoundingClientRect().height.toFixed(2) : null,
        panelTop: panel ? +panel.getBoundingClientRect().top.toFixed(2) : null,
    };
}"""

# 模拟 app.js 的 showUpdateBanner：填文本 + hidden=false
# ⚠️ 故意填一段**长** changelog：短文本会让窄屏布局看起来永远没问题，
#   长文本才会暴露换行/溢出（与真机上真实 changelog 的量级一致）
SHOW_JS = """() => {
    const b = document.querySelector('#updateBanner');
    if (!b) return false;
    const set = (id, t) => { const e = document.getElementById(id); if (e) e.textContent = t; };
    set('ubLatest', 'v1.2.66');
    set('ubCurrent', 'v1.2.65');
    set('ubChangelog', '修复：更新横幅从标签页内容区移到标题栏下方；'
        + '优化壳重装闸门为内容指纹；apply 阶段 nginx 重建合并为一次。'
        + '（本行是探针故意填的长文本，用于验证换行与高度）');
    b.hidden = false;
    return !b.hidden;
}"""

HIDE_JS = """() => {
    const b = document.querySelector('#updateBanner');
    if (!b) return false;
    b.hidden = true;
    return b.hidden;
}"""

MEASURE_SHOWN_JS = """() => {
    const q = s => document.querySelector(s);
    const rt = e => e ? e.getBoundingClientRect() : null;
    const cs = e => e ? getComputedStyle(e) : null;
    const px = v => { const f = parseFloat(v); return isNaN(f) ? 0 : f; };

    const band = q('#updateBanner');
    const topbar = q('.topbar-band');
    const tabbar = q('.tabbar-band');
    const csc = q('.content-scroll');
    const cwrap = csc ? csc.querySelector('.wrap') : null;
    const panel = q('.panel.active');
    const icon = q('#updateBanner .ub-icon');
    const actions = q('#updateBanner .ub-actions');
    const tbwrap = q('.wrap.topbar');
    const de = document.documentElement;

    const br = rt(band), tr = rt(topbar), tbr = rt(tabbar);
    const cr = rt(csc), wr = rt(cwrap), pr = rt(panel);
    const ir = rt(icon), ar = rt(actions);
    const tbr2 = rt(tbwrap);

    /* 内容区的「卡片左边缘」= 内容区 .wrap 的左内边距之内 */
    const cwrapInnerLeft = wr ? wr.left + px(cs(cwrap).paddingLeft) : null;
    const cwrapInnerRight = wr ? wr.left + wr.width - px(cs(cwrap).paddingRight) : null;
    /* 标题栏的「文字左/右边缘」= .wrap.topbar 的内边距之内
       ⚠️ 这是横幅对齐的**正确基准**：横幅紧贴标题栏，视觉上是标题栏的延伸。
       内容区 .wrap 因为 .content-scroll 的 scrollbar-gutter:stable（9px）
       整体比标题栏左移 4.5px —— 这是 v1.1.108 就存在的结构差异，不是横幅引入的。 */
    const tbInnerLeft = tbr2 ? tbr2.left + px(cs(tbwrap).paddingLeft) : null;
    const tbInnerRight = tbr2 ? tbr2.left + tbr2.width - px(cs(tbwrap).paddingRight) : null;

    /* 内容区第一个「可见」子元素（横幅已搬走 ⇒ 应该是 .panel） */
    let firstKid = null;
    if (cwrap) {
        for (const k of cwrap.children) {
            const r = rt(k);
            if (r && r.height > 0) { firstKid = k; break; }
        }
    }

    return {
        bandHidden: band ? band.hasAttribute('hidden') : null,
        bandDisplay: band ? cs(band).display : null,
        bandH: br ? +br.height.toFixed(2) : null,
        bandTop: br ? +br.top.toFixed(2) : null,
        bandBottom: br ? +br.bottom.toFixed(2) : null,
        bandBg: band ? cs(band).backgroundImage : null,

        topbarBottom: tr ? +tr.bottom.toFixed(2) : null,
        tabbarTop: tbr ? +tbr.top.toFixed(2) : null,
        tabbarBottom: tbr ? +tbr.bottom.toFixed(2) : null,
        cscTop: cr ? +cr.top.toFixed(2) : null,
        cscH: cr ? +cr.height.toFixed(2) : null,
        cscScrollTop: csc ? csc.scrollTop : null,
        cscScrollH: csc ? csc.scrollHeight : null,
        cscClientH: csc ? csc.clientHeight : null,
        panelTop: pr ? +pr.top.toFixed(2) : null,
        firstKidTag: firstKid ? firstKid.tagName : null,
        firstKidId: firstKid ? firstKid.id : null,

        iconLeft: ir ? +ir.left.toFixed(2) : null,
        actionsRight: ar ? +ar.right.toFixed(2) : null,
        cwrapInnerLeft: cwrapInnerLeft === null ? null : +cwrapInnerLeft.toFixed(2),
        cwrapInnerRight: cwrapInnerRight === null ? null : +cwrapInnerRight.toFixed(2),
        tbInnerLeft: tbInnerLeft === null ? null : +tbInnerLeft.toFixed(2),
        tbInnerRight: tbInnerRight === null ? null : +tbInnerRight.toFixed(2),

        hasHScroll: de.scrollWidth > de.clientWidth + 1,
        cscHScroll: csc ? csc.scrollWidth > csc.clientWidth + 1 : null,
        bandHScroll: band ? band.scrollWidth > band.clientWidth + 1 : null,
        ubwrapHScroll: (() => {
            const w = q('#updateBanner .ubwrap');
            return w ? w.scrollWidth > w.clientWidth + 1 : null;
        })(),
        ubwrapPadL: (() => {
            const w = q('#updateBanner .ubwrap');
            return w ? cs(w).paddingLeft : null;
        })(),
    };
}"""

SCROLL_JS = """(top) => {
    const c = document.querySelector('.content-scroll');
    if (c) c.scrollTop = top;
    return c ? c.scrollTop : null;
}"""

# ★ 让内容区真的能滚 —— 否则「滚动后横幅不动」这条断言是**假绿**
#   （v1.2.66 实跑踩过：默认两张卡片都是收起的，内容区 scrollHeight < clientHeight，
#     scrollTop 恒 0 ⇒ 横幅当然「没动」，E1 通过得毫无意义；E3 就是抓这个的。）
#   这里往内容区塞一段高占位（测试夹具，不是产品代码），
#   与「用真实滚动而不是改 CSS 假装滚动」是同一个思路：只造条件，不改被测行为。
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


# ---------------------------------------------------------------- 探针主体

def run_case(url, label):
    """在同一个页面上跑完整流程，返回各阶段测量结果。"""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 900})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto(url, wait_until="load")
        page.wait_for_timeout(700)
        # 记忆铁律 50：本地无后端 ⇒ 页面弹错误 toast，量几何前先屏蔽
        page.evaluate(
            """() => {
                const st = document.createElement('style');
                st.id = '__probe_hide_toast';
                st.textContent = '.toast{display:none !important;}';
                document.head.appendChild(st);
            }"""
        )
        page.wait_for_timeout(150)

        m_hidden = page.evaluate(MEASURE_HIDDEN_JS)
        # 先造出「内容区真的能滚」的条件（见 SPACER_JS 注释）
        can_scroll = page.evaluate(SPACER_JS)
        shown = page.evaluate(SHOW_JS)
        page.wait_for_timeout(200)
        m_shown = page.evaluate(MEASURE_SHOWN_JS)

        # 滚动内容区，看固定区是否真的不动
        page.evaluate(SCROLL_JS, SCROLL_BY)
        page.wait_for_timeout(250)
        m_scrolled = page.evaluate(MEASURE_SHOWN_JS)
        page.evaluate(SCROLL_JS, 0)
        page.wait_for_timeout(150)

        # 窄屏
        page.set_viewport_size({"width": 560, "height": 900})
        page.wait_for_timeout(400)
        m_narrow = page.evaluate(MEASURE_SHOWN_JS)

        # 关掉横幅：必须能真的消失（hidden 属性生效）
        hid = page.evaluate(HIDE_JS)
        page.wait_for_timeout(150)
        m_after_hide = page.evaluate(MEASURE_SHOWN_JS)

        browser.close()

    return {
        "label": label,
        "hidden": m_hidden,
        "shown": m_shown,
        "shown_ok": shown,
        "can_scroll": can_scroll,
        "scrolled": m_scrolled,
        "narrow": m_narrow,
        "after_hide": m_after_hide,
        "hide_ok": hid,
        "errs": errs,
        "scroll_by": SCROLL_BY,
    }


def assertions(r):
    """把测量结果翻译成断言列表。返回 [(cid, name, ok, detail)]。"""
    h, s, sc, n, ah = r["hidden"], r["shown"], r["scrolled"], r["narrow"], r["after_hide"]
    out = []

    def add(cid, name, ok, detail=""):
        out.append((cid, name, bool(ok), detail))

    # ---------------- A. 默认隐藏 ----------------
    add("A1", "#updateBanner 存在且 id 未被改（app.js 靠它取元素）",
        h.get("exists") and h.get("idOk"), str(h))
    add("A2", "默认（hidden 属性在）时横幅高度为 0（实测 %s）" % h.get("visibleH"),
        h.get("visibleH") == 0, str(h))
    add("A3", "hidden 生效方式是 display:none（实测 %s）" % h.get("display"),
        h.get("display") == "none", str(h))

    # ---------------- B. 归属 ----------------
    add("B1", "横幅不在 .content-scroll 滚动容器内（实测 %s）" % h.get("inContentScroll"),
        h.get("inContentScroll") is False, str(h))
    add("B2", "横幅不在任何 .panel 内（不属于任何标签页内容）",
        h.get("inPanel") is False, str(h))
    add("B3", "横幅不是塞进标题栏/标签栏横带里（是独立横带）",
        h.get("inTopbarBand") is False and h.get("inTabbarBand") is False, str(h))
    add("B4", "横幅是 body 的直接子元素（与标题栏/标签栏同级）",
        h.get("parentIsBody") is True, str(h))

    # ---------------- C. 位置：标题栏下方、标签栏上方 ----------------
    add("C1", "横幅顶边贴标题栏底边（实测 %.2f vs %.2f）"
        % (s["bandTop"] or -1, s["topbarBottom"] or -1),
        s["bandTop"] is not None and s["topbarBottom"] is not None
        and abs(s["bandTop"] - s["topbarBottom"]) <= TOL, str(s))
    add("C2", "横幅底边在标签栏顶边之上（不挤坏标签栏，实测 %.2f <= %.2f）"
        % (s["bandBottom"] or -1, s["tabbarTop"] or -1),
        s["bandBottom"] is not None and s["tabbarTop"] is not None
        and s["bandBottom"] <= s["tabbarTop"] + TOL, str(s))
    add("C3", "标签栏底边仍紧贴内容区顶边（头部结构未被破坏，实测 %.2f vs %.2f）"
        % (s["tabbarBottom"] or -1, s["cscTop"] or -1),
        s["tabbarBottom"] is not None and s["cscTop"] is not None
        and abs(s["cscTop"] - s["tabbarBottom"]) <= TOL, str(s))

    # ---------------- D. 显示后：推开内容而不是盖住 ----------------
    add("D1", "显示后横幅真的有高度（实测 %s，需 >= %.0f）" % (s["bandH"], MIN_BAND_H),
        s["bandH"] is not None and s["bandH"] >= MIN_BAND_H, str(s))
    add("D2", "显示横幅后内容区变矮（被推开，不是浮在上面盖住，%s -> %s）"
        % (h["cscH"], s["cscH"]),
        h["cscH"] is not None and s["cscH"] is not None
        and s["cscH"] <= h["cscH"] - 1,
        "%s | %s" % (h, s))
    add("D3", "内容区第一个可见子元素是 .panel（横幅已不在内容区，实测 %s#%s）"
        % (s["firstKidTag"], s["firstKidId"]),
        s["firstKidTag"] == "DIV" and s["firstKidId"] == "panel-personalize", str(s))
    add("D4", "关掉横幅后高度归 0（hidden 双向可用，实测 %s）" % ah["bandH"],
        r["hide_ok"] and ah["bandH"] == 0, str(ah))

    # ---------------- E. 固定性（老板要的核心）----------------
    add("E1", "滚动内容区 %dpx 后横幅纹丝不动（位移 %.2fpx）"
        % (r["scroll_by"], abs((sc["bandTop"] or 0) - (s["bandTop"] or 0))),
        sc["bandTop"] is not None and s["bandTop"] is not None
        and abs(sc["bandTop"] - s["bandTop"]) <= TOL, "%s | %s" % (s, sc))
    add("E2", "滚动后标题栏/标签栏也不动（回归，位移 %.2f / %.2fpx）"
        % (abs((sc["topbarBottom"] or 0) - (s["topbarBottom"] or 0)),
           abs((sc["tabbarTop"] or 0) - (s["tabbarTop"] or 0))),
        sc["topbarBottom"] is not None and s["topbarBottom"] is not None
        and abs(sc["topbarBottom"] - s["topbarBottom"]) <= TOL
        and abs(sc["tabbarTop"] - s["tabbarTop"]) <= TOL,
        "%s | %s" % (s, sc))
    add("E3", "滚动后内容区**确实滚了**（否则 E1 是假绿；可滚=%s, scrollTop=%s, %s/%s）"
        % (r["can_scroll"], sc["cscScrollTop"], sc["cscScrollH"], sc["cscClientH"]),
        bool(r["can_scroll"]) and (sc["cscScrollTop"] or 0) > 0
        and sc["cscScrollH"] is not None and sc["cscClientH"] is not None
        and sc["cscScrollH"] > sc["cscClientH"], str(sc))
    add("E4", "滚动后横幅仍在可视区内（底边 %.2f <= 视口高 900）"
        % (sc["bandBottom"] or -1),
        sc["bandBottom"] is not None and sc["bandBottom"] <= 900 + TOL, str(sc))

    # ---------------- F. 对齐 ----------------
    # ⚠️ 基准是**标题栏文字边缘**而不是内容区卡片边缘。原因（实测过，别再改回去）：
    #   .content-scroll 有 scrollbar-gutter:stable（::-webkit-scrollbar 宽 9px）
    #   ⇒ 内容区里的 .wrap 居中时整体比标题栏左移 4.5px（9/2）。
    #   实测：标题栏/横幅文字左边缘 227.89，卡片左边缘 223.40，差 4.49 —— 正是 4.5。
    #   这个差异从 v1.1.108 就存在（标题栏与卡片本来就差 4.5px），**不是横幅引入的**；
    #   横幅紧贴标题栏，它的正确对齐对象就是标题栏文字。
    add("F1", "横幅文字左边缘 == 标题栏文字左边缘（实测 %.2f vs %.2f）"
        % (s["iconLeft"] or -1, s["tbInnerLeft"] or -1),
        s["iconLeft"] is not None and s["tbInnerLeft"] is not None
        and abs(s["iconLeft"] - s["tbInnerLeft"]) <= ALIGN_TOL, str(s))
    add("F2", "横幅按钮右边缘 == 标题栏右边缘（实测 %.2f vs %.2f）"
        % (s["actionsRight"] or -1, s["tbInnerRight"] or -1),
        s["actionsRight"] is not None and s["tbInnerRight"] is not None
        and abs(s["actionsRight"] - s["tbInnerRight"]) <= ALIGN_TOL, str(s))
    add("F5", "与内容区卡片的既有偏差 <= 5px（实测 %.2f，= 滚动条槽 9px 的一半，不许变大）"
        % abs((s["iconLeft"] or 0) - (s["cwrapInnerLeft"] or 0)),
        s["iconLeft"] is not None and s["cwrapInnerLeft"] is not None
        and abs(s["iconLeft"] - s["cwrapInnerLeft"]) <= 5.0, str(s))
    add("F3", "横幅横带不是透明的（老板能一眼看出这是提示条，%.40s）"
        % (s["bandBg"] or ""),
        bool(s["bandBg"]) and s["bandBg"] != "none", str(s))
    add("F4", "宽屏无横向滚动（doc %s / 内容区 %s / 横带 %s）"
        % (s["hasHScroll"], s["cscHScroll"], s["bandHScroll"]),
        not s["hasHScroll"] and s["cscHScroll"] is False
        and s["bandHScroll"] is False, str(s))

    # ---------------- G. 窄屏 ----------------
    add("G1", "窄屏横幅仍可见且有高度（实测 %s）" % n["bandH"],
        n["bandH"] is not None and n["bandH"] >= MIN_BAND_H, str(n))
    add("G2", "窄屏横幅左内边距收窄到 8px 档（与内容区同步，实测 %s）"
        % n["ubwrapPadL"],
        n["ubwrapPadL"] in ("12.8px", "12.79px"), str(n))
    add("G3", "窄屏横幅文字左边缘仍与标题栏对齐（实测 %.2f vs %.2f）"
        % (n["iconLeft"] or -1, n["tbInnerLeft"] or -1),
        n["iconLeft"] is not None and n["tbInnerLeft"] is not None
        and abs(n["iconLeft"] - n["tbInnerLeft"]) <= ALIGN_TOL, str(n))
    add("G4", "窄屏无横向溢出（doc %s / 横带 %s / 内层 %s）"
        % (n["hasHScroll"], n["bandHScroll"], n["ubwrapHScroll"]),
        not n["hasHScroll"] and n["bandHScroll"] is False
        and n["ubwrapHScroll"] is False, str(n))
    add("G5", "窄屏横幅仍在标题栏下方、标签栏上方（实测 %.2f / %.2f / %.2f）"
        % (n["topbarBottom"] or -1, n["bandTop"] or -1, n["tabbarTop"] or -1),
        n["bandTop"] is not None and n["topbarBottom"] is not None
        and n["tabbarTop"] is not None
        and abs(n["bandTop"] - n["topbarBottom"]) <= TOL
        and n["bandTop"] <= n["tabbarTop"] + TOL, str(n))

    # ---------------- H. JS ----------------
    add("H1", "页面无 JS 错误", not r["errs"], str(r["errs"][:3]))

    return out


# ---------------------------------------------------------------- 变异器

def mut_move_back_to_scroll(src):
    """M1：把横幅整块搬回 .content-scroll > .wrap（= 改动前的旧位置）。"""
    start = src.index('<div class="update-band" id="updateBanner" hidden>')
    end = src.index('\n\n<!-- ⚠️ v1.1.108：老板要求', start)
    block = src[start:end]
    src = src[:start] + src[end + 1:]
    anchor = '<div class="content-scroll">\n<div class="wrap">\n'
    i = src.index(anchor) + len(anchor)
    return src[:i] + stem_newline(block) + src[i:]


def stem_newline(block):
    # 搬进内容区后保持缩进可读（缩进不影响几何，纯粹为了变异文件好读）
    return "\n" + block + "\n"


def mut_drop_hidden_rule(src):
    """M2：删掉 [hidden]{display:none}，同时给横带加 display:flex（经典坑）。"""
    src = src.replace(".update-band[hidden] { display: none; }",
                      "/* M2 变异：故意删掉 hidden 规则 */", 1)
    src = src.replace(".update-band {\n  /* body 是 flex 列容器",
                      ".update-band {\n  display: flex;\n  /* body 是 flex 列容器", 1)
    return src


def mut_break_padding(src):
    """M3：横带左右内边距与内容区不一致（1.4rem -> 1.1rem）。"""
    return src.replace("  padding: .8rem 1.4rem;\n  max-width: 1180px;",
                       "  padding: .8rem 1.1rem;\n  max-width: 1180px;", 1)


def prepare_case(name, mutator):
    """复制一份 app/ui 到临时目录，施加变异，返回 (root, tmpdir)。"""
    tmp = tempfile.mkdtemp(prefix="probe_banner_%s_" % name)
    root = os.path.join(tmp, "ui")
    shutil.copytree(UI, root)
    if mutator is not None:
        css_path = os.path.join(root, "static", "css", "app.css")
        html_path = os.path.join(root, "index.html")
        target = html_path if mutator is mut_move_back_to_scroll else css_path
        with open(target, encoding="utf-8") as fh:
            src = fh.read()
        new = mutator(src)
        if new == src:
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError("变异器 %s 没改到任何代码 ⇒ 变异无效" % name)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(new)
    return root, tmp


def main():
    print("harness 根目录: %s\n" % UI)

    # ---------------- 1) 真实代码 ----------------
    port, httpd = serve(UI)
    try:
        real = run_case("http://127.0.0.1:%d/index.html" % port, "真实代码")
    finally:
        httpd.shutdown()

    print("=== 真实代码（v1.2.66：横幅在标题栏下方）===")
    for cid, name, ok, detail in assertions(real):
        check(cid, name, ok, detail)

    # ---------------- 2) 变异测试 ----------------
    print("\n=== 变异测试（防假绿：每个变异都必须让指定断言变红）===")
    mutations = [
        ("M1", "横幅搬回内容区滚动容器", mut_move_back_to_scroll, ["B1", "E1"]),
        ("M2", "hidden 规则失效（横幅永远显示）", mut_drop_hidden_rule, ["A2", "A3"]),
        ("M3", "横带左右内边距与内容区不一致", mut_break_padding, ["F1"]),
    ]
    for name, desc, mutator, expect_red in mutations:
        root, tmp = prepare_case(name, mutator)
        try:
            p, h_ = serve(root)
            try:
                r = run_case("http://127.0.0.1:%d/index.html" % p, name)
            finally:
                h_.shutdown()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        res = {cid: ok for cid, _n, ok, _d in assertions(r)}
        red = sorted([cid for cid, ok in res.items() if not ok])
        hit = [cid for cid in expect_red if cid in red]
        print("  --- %s %s ---" % (name, desc))
        print("      变红断言: %s" % (", ".join(red) if red else "（无）"))
        check("%s-1" % name, "%s 变异后指定断言确实变红（期望 %s）"
              % (name, "/".join(expect_red)),
              len(hit) == len(expect_red),
              "期望 %s 变红，实际变红 %s" % (expect_red, red))
        # 变异不应把「无关断言」也一起打红到失控（≥ 一半断言还绿，说明只打到了目标）
        total = len(res)
        check("%s-2" % name, "%s 变异只打中相关断言（%d/%d 仍通过）"
              % (name, total - len(red), total),
              total - len(red) >= total // 2,
              "变红 %d / 共 %d：%s" % (len(red), total, red))

    print("\n" + "=" * 62)
    print("通过 %d 项 / 失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        print("\n失败明细：")
        for n, d in FAIL:
            print("  ✗ %s   %s" % (n, d))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
