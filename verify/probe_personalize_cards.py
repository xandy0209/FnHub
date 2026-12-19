#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「个性化设置 + 主题库」卡片化改造 行为探针（v1.2.46）。

老板需求原文：
  「将Fnhub个性化设置的内容放到一个卡片中显示，
    将Fnhub主题库的内容放到一个卡片放到Fnhub个性化设置标签页中显示，
    卡片都提供收起和展开的能力，默认都收起显示，方式与其他标签的卡片一致。」

验证：
  [A] 结构 —— 顶栏标签只剩 3 个；两张卡片存在且带 data-card-id / 默认折叠声明
  [B] 默认折叠 —— 首次进入（清掉 localStorage）两张卡片都是收起态
  [C] 收起/展开 —— 点箭头能展开，点标题文字也能展开（与其他卡片一致）
  [D] 持久化 —— 刷新后仍保持用户上次的折叠状态
  [E] 主题库可见性 —— 展开主题库卡片后，主题网格真实可见（不是被 display:none 吞掉）
  [F] 旧「主题库」标签已移除 —— 但 #themes 直达链接仍落到个性化设置页
  [G] 布局一致性 —— 个性化页卡片宽度/左边距与其他标签页一致
  [H] 无 JS 报错

⚠️ 记忆铁律：断言查**行为/产物**，不查源码字符串。

用法：
    FNHUB_PORT=19931 python3 verify/probe_personalize_cards.py
"""
import http.server
import json
import os
import socket
import socketserver
import sys
import threading

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  → %s" % str(extra)[:400]))


def free_port():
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


def card_state(page, sel):
    """抓指定卡片的折叠状态 + 关键几何。"""
    return page.evaluate("""(sel) => {
      const c = document.querySelector(sel);
      if (!c) return {err: 'NO_CARD'};
      const body = c.querySelector(':scope > .body');
      const hdr = c.querySelector(':scope > header');
      const btn = c.querySelector('[data-card-fold]');
      const cr = c.getBoundingClientRect();
      const br = body ? body.getBoundingClientRect() : null;
      const ico = btn ? btn.querySelector('.fold-ico') : null;
      return {
        folded: c.classList.contains('folded'),
        cardH: +cr.height.toFixed(2),
        cardW: +cr.width.toFixed(2),
        cardLeft: +cr.left.toFixed(2),
        bodyDisplay: body ? getComputedStyle(body).display : null,
        bodyH: br ? +br.height.toFixed(2) : null,
        ariaExpanded: btn ? btn.getAttribute('aria-expanded') : null,
        ariaLabel: btn ? btn.getAttribute('aria-label') : null,
        foldIco: !!ico,
        icoTransform: ico ? getComputedStyle(ico).transform : null,
        defaultFolded: c.getAttribute('data-card-default-folded'),
        cardId: c.getAttribute('data-card-id'),
        stored: (() => { try {
          return localStorage.getItem('fnhub.cardfold.' + c.getAttribute('data-card-id'));
        } catch (e) { return null; } })(),
      };
    }""", sel)


def main():
    from playwright.sync_api import sync_playwright

    port, httpd = serve()
    url = "http://127.0.0.1:%d/" % port

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(1200)

        print("\n[A] 结构")
        tabs = page.evaluate("""() => Array.from(
            document.querySelectorAll('.tab')).map(e => e.getAttribute('data-tab'))""")
        # v1.2.72：标签栏先后加入 backup（v1.2.61）、cloudbackup（v1.2.72 融合）、
        # fnm（v1.2.72 从系统工具拆出独立标签）⇒ 断言对齐当前 6 个标签。
        check("顶栏标签为 personalize/monitor/tools/backup/cloudbackup/fnm 六个",
              tabs == ["personalize", "monitor", "tools", "backup",
                       "cloudbackup", "fnm"], tabs)
        check("旧的独立「主题库」标签已移除", "themes" not in tabs, tabs)

        for sel, cid in (("#personalizeCard", "personalize-settings"),
                         ("#themesCard", "personalize-themes")):
            info = page.evaluate("""(sel) => {
              const c = document.querySelector(sel);
              if (!c) return null;
              const h = c.querySelector(':scope > header');
              /* ⚠️ 折叠按钮在 header **内部**（与「刷新列表」等按钮同排），
                 不是卡片的直接子级 ⇒ 用 header 内查询，不要用 :scope >。 */
              const b = h ? h.querySelector('[data-card-fold]') : null;
              const body = c.querySelector(':scope > .body');
              return {
                cardId: c.getAttribute('data-card-id'),
                def: c.getAttribute('data-card-default-folded'),
                hasHeader: !!h,
                title: h ? (h.querySelector('h2') || {}).textContent : null,
                foldBtnInHeader: !!(b && h && h.contains(b)),
                hasIco: !!(b && b.querySelector('.fold-ico')),
                ariaExpanded: b ? b.getAttribute('aria-expanded') : null,
                bodyId: body ? body.id : null,
              };
            }""", sel)
            check("%s 存在" % sel, info is not None, info)
            if not info:
                continue
            check("%s 的 data-card-id == %s" % (sel, cid),
                  info.get("cardId") == cid, info)
            check("%s 声明默认折叠" % sel, info.get("def") == "1", info)
            check("%s 有 header 标题" % sel, info.get("hasHeader"), info)
            check("%s 折叠按钮在 header 内" % sel, info.get("foldBtnInHeader"), info)
            check("%s 折叠按钮有箭头图标" % sel, info.get("hasIco"), info)
            check("%s aria-expanded=false" % sel,
                  info.get("ariaExpanded") == "false", info)

        check("个性化内容在 #personalizeCard 内",
              page.evaluate("""() => {
                const b = document.querySelector('#personalizeBody');
                const c = document.querySelector('#personalizeCard');
                return !!(b && c && c.contains(b));
              }"""))
        check("主题网格在 #themesCard 内",
              page.evaluate("""() => {
                const g = document.querySelector('#themeGrid');
                const c = document.querySelector('#themesCard');
                return !!(g && c && c.contains(g));
              }"""))
        check("主题库卡片嵌在个性化面板内",
              page.evaluate("""() => {
                const t = document.querySelector('#themesCard');
                const pp = document.querySelector('#panel-personalize');
                const pt = document.querySelector('#panel-themes');
                return !!(t && pp && pt && pp.contains(pt) && pt.contains(t));
              }"""))

        print("\n[B] 默认折叠（清掉 localStorage 后刷新）")
        page.evaluate("""() => { try {
          ['personalize-settings','personalize-themes'].forEach(id =>
            localStorage.removeItem('fnhub.cardfold.' + id));
        } catch (e) {} }""")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(1200)
        s1 = card_state(page, "#personalizeCard")
        s2 = card_state(page, "#themesCard")
        check("个性化卡片默认收起", s1.get("folded") is True, s1)
        check("个性化卡片 body display=none", s1.get("bodyDisplay") == "none", s1)
        check("个性化卡片 body 高度 0", (s1.get("bodyH") or 0) == 0, s1)
        check("个性化卡片 aria-expanded=false", s1.get("ariaExpanded") == "false", s1)
        check("主题库卡片默认收起", s2.get("folded") is True, s2)
        check("主题库卡片 body display=none", s2.get("bodyDisplay") == "none", s2)
        check("主题库卡片 body 高度 0", (s2.get("bodyH") or 0) == 0, s2)
        check("主题库卡片 aria-expanded=false", s2.get("ariaExpanded") == "false", s2)
        check("箭头已旋转 180°（折叠态）",
              s1.get("icoTransform") not in (None, "none",
                                              "matrix(1, 0, 0, 1, 0, 0)"),
              s1.get("icoTransform"))

        print("\n[C] 收起 / 展开")
        # C1：点箭头展开个性化卡片
        page.click('#personalizeCard [data-card-fold]')
        page.wait_for_timeout(500)
        s3 = card_state(page, "#personalizeCard")
        check("点箭头后个性化卡片展开", s3.get("folded") is False, s3)
        check("展开后 body 可见", s3.get("bodyDisplay") != "none", s3)
        check("展开后 body 有高度", (s3.get("bodyH") or 0) > 20, s3)
        check("展开后 aria-expanded=true", s3.get("ariaExpanded") == "true", s3)
        check("展开后箭头回正",
              s3.get("icoTransform") in (None, "none",
                                         "matrix(1, 0, 0, 1, 0, 0)"),
              s3.get("icoTransform"))

        # C2：点箭头收起
        page.click('#personalizeCard [data-card-fold]')
        page.wait_for_timeout(500)
        s4 = card_state(page, "#personalizeCard")
        check("再点箭头后个性化卡片收起", s4.get("folded") is True, s4)
        check("收起后 body display=none", s4.get("bodyDisplay") == "none", s4)

        # C3：点标题文字也能展开（与其他标签页一致）
        page.click('#themesCard > header h2')
        page.wait_for_timeout(500)
        s5 = card_state(page, "#themesCard")
        check("点标题文字后主题库卡片展开", s5.get("folded") is False, s5)
        check("点标题展开后 body 可见", s5.get("bodyDisplay") != "none", s5)

        print("\n[D] 刷新后回到默认收起（v1.2.51：折叠不持久化）")
        # ⚠️ v1.2.51 语义变更：折叠状态**不再持久化**
        #    ⇒ 刷新后恒回到卡片声明的默认态（收起）
        #    ⇒ 这里**故意先让主题库保持展开**再刷新 ⇒ 验证不被记忆。
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(1200)
        s6 = card_state(page, "#personalizeCard")
        s7 = card_state(page, "#themesCard")
        check("★ 刷新后个性化卡片回到收起态",
              s6.get("folded") is True, s6)
        check("★ 刷新后主题库卡片也回到收起态（手动展开不被记忆）",
              s7.get("folded") is True, s7)
        check("★ 个性化卡片无 localStorage 残留",
              s6.get("stored") in (None, ""), s6)
        check("★ 主题库卡片无 localStorage 残留",
              s7.get("stored") in (None, ""), s7)

        print("\n[E] 主题库内容真实可见（展开后）")
        # ⚠️ v1.2.51：刷新后回到默认收起 ⇒ 本段要验证可见性
        #    ⇒ 必须**先重新展开**主题库卡片。
        page.click('#themesCard [data-card-fold]')
        page.wait_for_timeout(600)
        vis = page.evaluate("""() => {
          const g = document.querySelector('#themeGrid');
          const c = document.querySelector('#themesCard');
          if (!g || !c) return null;
          const cs = getComputedStyle(g);
          const gr = g.getBoundingClientRect();
          const cr = c.getBoundingClientRect();
          return {
            gridDisplay: cs.display,
            gridH: +gr.height.toFixed(2),
            gridTop: +gr.top.toFixed(2),
            cardTop: +cr.top.toFixed(2),
            cardBottom: +cr.bottom.toFixed(2),
            cards: g.querySelectorAll('.theme-card').length,
            panelThemesActive: !!document.querySelector('#panel-themes.active'),
            panelPersonalizeActive: !!document.querySelector('#panel-personalize.active'),
            maskHidden: (document.querySelector('#themeLoadMask') || {}).hidden,
          };
        }""")
        check("主题网格可见（display != none）",
              vis and vis.get("gridDisplay") != "none", vis)
        check("主题网格有高度", vis and (vis.get("gridH") or 0) > 50, vis)
        check("主题网格在卡片可视区域内",
              vis and vis.get("gridTop", -1) >= vis.get("cardTop", 0) - 1, vis)
        check("#panel-themes 已激活", vis and vis.get("panelThemesActive"), vis)
        check("#panel-personalize 已激活",
              vis and vis.get("panelPersonalizeActive"), vis)
        # ⚠️ 主题卡片数量：本地静态服务**没有后端 API**（/api/themes 是 CGI 路由）
        #    ⇒ 主题数据拉不到，网格显示「暂无任何主题数据」。
        #    ⇒ 断言「网格已渲染出内容区（不是空白）」而不是「有几张主题卡」——
        #    实测改动前后在本地环境都是 0 张，与本次改造无关。
        check("主题网格已渲染出内容区（非空白）",
              vis and (vis.get("gridH") or 0) > 50, vis)

        print("\n[F] 旧 #themes 直达链接兼容")
        page.evaluate("""() => { try {
          localStorage.removeItem('fnhub.cardfold.personalize-settings');
          localStorage.removeItem('fnhub.cardfold.personalize-themes');
        } catch (e) {} }""")
        page.goto(url + "#themes", wait_until="networkidle")
        page.wait_for_timeout(1200)
        st = page.evaluate("""() => ({
          activeTab: (document.querySelector('.tab.active') || {}).getAttribute
                     ? document.querySelector('.tab.active').getAttribute('data-tab') : null,
          personalizeActive: !!document.querySelector('#panel-personalize.active'),
          themesActive: !!document.querySelector('#panel-themes.active'),
          themesVisible: (() => { const c = document.querySelector('#themesCard');
            if (!c) return false;
            const r = c.getBoundingClientRect();
            return r.width > 0 && r.height > 0; })(),
        })""")
        check("#themes 直达 → 落到 personalize 标签",
              st.get("activeTab") == "personalize", st)
        check("#themes 直达 → 个性化面板激活", st.get("personalizeActive"), st)
        check("#themes 直达 → 主题库面板激活", st.get("themesActive"), st)
        check("#themes 直达 → 主题库卡片可见", st.get("themesVisible"), st)

        print("\n[G] 布局一致性（个性化页 vs 其它标签页）")
        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(1000)
        widths = {}
        for tab in ("personalize", "monitor", "tools"):
            page.click('.tab[data-tab="%s"]' % tab)
            page.wait_for_timeout(600)
            w = page.evaluate("""() => {
              const p = document.querySelector('.panel.active');
              const c = p ? p.querySelector(':scope > .card') : null;
              if (!c) return null;
              const r = c.getBoundingClientRect();
              return {w: +r.width.toFixed(2), left: +r.left.toFixed(2)};
            }""")
            widths[tab] = w
        print("     各标签页首卡片: %s" % json.dumps(widths, ensure_ascii=False))
        vals = [v for v in widths.values() if v]
        check("三个标签页卡片宽度一致",
              len(vals) == 3 and max(v["w"] for v in vals) - min(v["w"] for v in vals) < 0.5,
              widths)
        check("三个标签页卡片左边距一致",
              len(vals) == 3 and max(v["left"] for v in vals) - min(v["left"] for v in vals) < 0.5,
              widths)
        check("个性化卡片位于容器内（left>0）",
              widths.get("personalize") and widths["personalize"]["left"] > 1,
              widths.get("personalize"))

        print("\n[H] 无 JS 报错")
        real = [e for e in errors if "favicon" not in e.lower()]
        check("无 JS 报错", not real, real[:5])

        page.screenshot(path="/tmp/personalize_cards.png", full_page=True)
        browser.close()
    httpd.shutdown()

    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("个性化设置 + 主题库卡片化 全部通过 ✅")


if __name__ == "__main__":
    main()
