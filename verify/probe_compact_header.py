#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
探针：FnHub 顶栏 + 标签栏高度压缩（v1.1.105b）

【老板要求】
  「对软件顶部标题栏高度调小，尽量让内容页显示更多的信息；
    同时信息页顶部的标签栏高度页调小一些。」

【压缩前基线（实测）】
  .topbar-band  100.3px   (padT 24 + h1 33.8 + sub 21.5 + padB 17.6)
  .tabs          47.3px   (.tab 46.3 + 下边框 1)
  内容区起始 y   186px
  ⇒ 压缩目标：band ≤ 72px、tabs ≤ 38px、内容区起始 y ≤ 150px

【本探针断言的全是「几何 / 盒模型」，不是源码字符串】
  A. 顶栏：band 高度 / h1 / sub 高度 / 各自 line-height
  B. 标签栏：.tabs 高度 / .tab 高度 / **理论值吻合**（盒模型可预测）
  C. 内容区：起始 y 抬升量、首张卡片位置
  D. 回归：文字完整不截断、按钮都在、选中态下划线在、无横向滚动
  E. 响应式：窄屏同样压缩、且不出现空洞/重叠

【为什么 .tab 高度必须等于理论值？】
  踩过的坑：.tabs 是 flex 容器，默认 align-items:stretch ⇒ .tab 被拉伸到容器高，
  而容器高又由最高的 .tab 决定 ⇒ 循环依赖，凭空多出 3.9px。
  修法是 .tabs 加 align-items:flex-start。
  ⇒ 断言「实测高度 == padding+line-height+border」可锁死这个回归。
"""
import os
import re
import sys
import json
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

PASS = []
FAIL = []

# 压缩前基线（实测）
BASE_BAND_H = 100.3
BASE_TABS_H = 47.3
BASE_PANEL_TOP = 186

# 压缩目标上限
MAX_BAND_H = 72.0
MAX_TABS_H = 38.0
MAX_PANEL_TOP = 150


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


def measure(page, hport):
    """统一的几何测量。"""
    return page.evaluate(
        """() => {
            const q = s => document.querySelector(s);
            const h = e => e ? Math.round(e.getBoundingClientRect().height * 100) / 100 : null;
            const cs = e => e ? getComputedStyle(e) : null;
            const band = q('.topbar-band'), tb = q('.topbar');
            const h1 = q('.topbar h1'), sub = q('.topbar .sub');
            const tabs = q('.tabs'), tab = q('.tab');
            const tcs = cs(tab);
            const panel = q('.panel.active');
            const card = q('.panel.active .card');
            const theory = tab ? (parseFloat(tcs.paddingTop) + parseFloat(tcs.paddingBottom)
                + parseFloat(tcs.lineHeight) + parseFloat(tcs.borderBottomWidth)) : null;
            const cut = e => {
                if (!e) return null;
                // 检测是否被裁切：scrollWidth > clientWidth
                return e.scrollWidth > e.clientWidth + 1;
            };
            return {
                bandH: h(band), topbarH: h(tb),
                h1H: h(h1), h1FS: cs(h1).fontSize, h1LH: cs(h1).lineHeight,
                subH: h(sub), subFS: cs(sub).fontSize, subLH: cs(sub).lineHeight,
                tbPadT: cs(tb).paddingTop, tbPadB: cs(tb).paddingBottom,
                tabsH: h(tabs), tabH: h(tab), tabTheory: theory,
                tabLH: tcs.lineHeight, tabFS: tcs.fontSize, tabDisplay: tcs.display,
                tabsAlignItems: cs(tabs).alignItems,
                tabsMarginB: cs(tabs).marginBottom,
                tabActionH: h(q('.tab-action')),
                applyBtnH: h(q('#btnApplyNow')),
                panelTop: panel ? Math.round(panel.getBoundingClientRect().top) : null,
                cardTop: card ? Math.round(card.getBoundingClientRect().top) : null,
                h1Text: h1 ? h1.textContent.trim() : null,
                subText: sub ? sub.textContent.trim() : null,
                tabTexts: [...document.querySelectorAll('.tab')].map(t => t.textContent.trim()),
                tabCut: [...document.querySelectorAll('.tab')].map(cut),
                activeHasUnderline: (() => {
                    const a = q('.tab.active');
                    if (!a) return false;
                    return parseFloat(getComputedStyle(a).borderBottomWidth) >= 2
                        && getComputedStyle(a).borderBottomColor !== 'rgba(0, 0, 0, 0)';
                })(),
                hasApplyBtn: !!q('#btnApplyNow'),
                verText: q('#verPill') ? q('#verPill').textContent.trim() : null,
                hasUpdateBtn: !!q('#tbCheckUpdate'),
                hasHScroll: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
                pillH: h(q('.ver-pill')),
                pillOverlaps: (() => {
                    const p = q('.ver-pill'), b = q('#tbCheckUpdate');
                    if (!p || !b) return false;
                    const a = p.getBoundingClientRect(), c = b.getBoundingClientRect();
                    return !(a.right <= c.left || c.right <= a.left);
                })(),
            };
        }"""
    )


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
            page.wait_for_timeout(800)
            page.evaluate(
                """() => {
                    const st = document.createElement('style');
                    st.id = '__probe_hide_toast';
                    st.textContent = '.toast{display:none !important;}';
                    document.head.appendChild(st);
                }"""
            )
            page.wait_for_timeout(200)

            m = measure(page, port)

            # ---------------- A. 顶栏 ----------------
            print("=== A. 顶栏压缩 ===")
            check("A1 顶栏 band 高度 <= %.0fpx（实测 %.2f，压缩前 %.1f）"
                  % (MAX_BAND_H, m["bandH"], BASE_BAND_H),
                  m["bandH"] <= MAX_BAND_H, str(m))
            check("A2 顶栏至少压掉 20px（实测省 %.1fpx）" % (BASE_BAND_H - m["bandH"]),
                  (BASE_BAND_H - m["bandH"]) >= 20, str(m))
            check("A3 h1 高度 <= 28px（实测 %.2f）" % m["h1H"], m["h1H"] <= 28, str(m))
            check("A4 sub 高度 <= 20px（实测 %.2f）" % m["subH"], m["subH"] <= 20, str(m))
            check("A5 h1 行高已收紧（比例 <= 1.3，实测 %s / %s = %.3f）"
                  % (m["h1LH"], m["h1FS"],
                     float(m["h1LH"].replace("px", "")) / float(m["h1FS"].replace("px", ""))),
                  float(m["h1LH"].replace("px", "")) / float(m["h1FS"].replace("px", "")) <= 1.3, str(m))
            check("A6 sub 行高已收紧（比例 <= 1.4，实测 %s / %s = %.3f）"
                  % (m["subLH"], m["subFS"],
                     float(m["subLH"].replace("px", "")) / float(m["subFS"].replace("px", ""))),
                  float(m["subLH"].replace("px", "")) / float(m["subFS"].replace("px", "")) <= 1.4, str(m))
            check("A7 字号未被压缩（h1 仍 >= 20px，实测 %s）" % m["h1FS"],
                  float(m["h1FS"].replace("px", "")) >= 20, str(m))
            check("A8 副标题字号未被压缩（仍 >= 13px，实测 %s）" % m["subFS"],
                  float(m["subFS"].replace("px", "")) >= 13, str(m))
            check("A9 顶栏内边距已收紧（padT %s / padB %s）" % (m["tbPadT"], m["tbPadB"]),
                  float(m["tbPadT"].replace("px", "")) <= 14
                  and float(m["tbPadB"].replace("px", "")) <= 12, str(m))

            # ---------------- B. 标签栏 ----------------
            print("\n=== B. 标签栏压缩 ===")
            check("B1 .tabs 高度 <= %.0fpx（实测 %.2f，压缩前 %.1f）"
                  % (MAX_TABS_H, m["tabsH"], BASE_TABS_H),
                  m["tabsH"] <= MAX_TABS_H, str(m))
            check("B2 标签栏至少压掉 8px（实测省 %.1fpx）" % (BASE_TABS_H - m["tabsH"]),
                  (BASE_TABS_H - m["tabsH"]) >= 8, str(m))
            check("B3 .tab 高度 <= 37px（实测 %.2f）" % m["tabH"], m["tabH"] <= 37, str(m))
            # ★ 盒模型可预测性：实测 == 理论值（锁死 flex-stretch 回归）
            check("B4 .tab 实测高度 == 盒模型理论值（实测 %.2f / 理论 %.2f）"
                  % (m["tabH"], m["tabTheory"] or 0),
                  m["tabTheory"] is not None and abs(m["tabH"] - m["tabTheory"]) <= 1.0, str(m))
            # ⚠️ Chromium 会把 flex-start 序列化成 flow-start（等价值），断言放宽
            check("B5 .tabs 已设 align-items:flex-start（防 flex-stretch 循环依赖），实测 %s"
                  % m["tabsAlignItems"],
                  m["tabsAlignItems"] in ("flex-start", "flow-start", "start"), str(m))
            check("B6 标签栏下边距已收紧（%s）" % m["tabsMarginB"],
                  float(m["tabsMarginB"].replace("px", "")) <= 16, str(m))
            check("B7 标签字号未被压缩（仍 >= 14px，实测 %s）" % m["tabFS"],
                  float(m["tabFS"].replace("px", "")) >= 14, str(m))

            # ---------------- C. 内容区 ----------------
            print("\n=== C. 内容区可视空间 ===")
            check("C1 内容区起始 y <= %dpx（实测 %d，压缩前 %d）"
                  % (MAX_PANEL_TOP, m["panelTop"], BASE_PANEL_TOP),
                  m["panelTop"] is not None and m["panelTop"] <= MAX_PANEL_TOP, str(m))
            check("C2 内容区至少上移 30px（实测 %dpx）" % (BASE_PANEL_TOP - (m["panelTop"] or 999)),
                  m["panelTop"] is not None and (BASE_PANEL_TOP - m["panelTop"]) >= 30, str(m))
            check("C3 首张卡片紧跟内容区顶部（差 <= 2px）",
                  m["cardTop"] is not None and abs(m["cardTop"] - m["panelTop"]) <= 2, str(m))

            # ---------------- D. 回归 ----------------
            print("\n=== D. 回归（不许丢东西 / 不许截断）===")
            check("D1 标题文字完整", m["h1Text"] == "FnHub", str(m["h1Text"]))
            check("D2 副标题完整", bool(m["subText"]) and "飞牛" in m["subText"], str(m["subText"]))
            check("D3 四个标签都在", len(m["tabTexts"]) == 4, str(m["tabTexts"]))
            check("D4 标签文字未被截断",
                  not any(m["tabCut"]), "cut=%s" % (m["tabCut"],))
            check("D5 选中标签有下划线（2px 实色）", m["activeHasUnderline"], str(m))
            check("D6 「应用到系统」按钮还在", m["hasApplyBtn"], str(m))
            check("D7 版本胶囊还在", bool(m["verText"]), str(m))
            check("D8 「检查更新」按钮还在", m["hasUpdateBtn"], str(m))
            check("D9 版本胶囊与刷新按钮不重叠", not m["pillOverlaps"], str(m))
            check("D10 压缩后无横向滚动条", not m["hasHScroll"], str(m))
            check("D11 「应用到系统」按钮不高于标签栏（不撑高标签栏）",
                  m["applyBtnH"] is not None and m["tabsH"] is not None
                  and m["applyBtnH"] <= m["tabsH"] + 1, str(m))

            # ---------------- E. 窄屏 ----------------
            print("\n=== E. 窄屏（响应式）===")
            page.set_viewport_size({"width": 620, "height": 900})
            page.wait_for_timeout(500)
            m2 = measure(page, port)
            check("E1 窄屏顶栏同样压缩（<= %.0fpx，实测 %.2f）" % (MAX_BAND_H, m2["bandH"]),
                  m2["bandH"] <= MAX_BAND_H, str(m2))
            check("E2 窄屏标签栏同样压缩（<= %.0fpx，实测 %.2f）" % (MAX_TABS_H, m2["tabsH"]),
                  m2["tabsH"] <= MAX_TABS_H, str(m2))
            check("E3 窄屏无横向滚动条", not m2["hasHScroll"], str(m2))
            check("E4 窄屏标签文字未被截断", not any(m2["tabCut"]),
                  "cut=%s" % (m2["tabCut"],))
            check("E5 窄屏 .tab 实测 == 理论值（%.2f / %.2f）"
                  % (m2["tabH"], m2["tabTheory"] or 0),
                  m2["tabTheory"] is not None and abs(m2["tabH"] - m2["tabTheory"]) <= 1.0, str(m2))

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
