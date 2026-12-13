#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""卡片折叠 / 展开 行为探针（v1.1.95）。

验证：
  [A] 结构 —— 折叠按钮存在、卡片带 data-card-id、脚本已加载
  [B] 初始态 —— 展开时 body 有高度、箭头朝上
  [C] 收起 —— body display:none、卡片高度塌缩、header 无下边框、aria-expanded=false
  [D] 展开 —— 恢复原高度、箭头回正
  [E] 持久化 —— 刷新页面后仍保持折叠态
  [F] 反向验证 —— 撤掉实现后必须 FAIL（见 verify_card_fold_revert.sh）
  [G] 布局一致性 —— 系统工具卡片宽度与其他标签页一致
     ⚠️ v1.2.46：标签页变成 3 个（主题库不再是独立标签）

⚠️ 记忆铁律：断言要查**行为/产物**，不能只查源码字符串
   （只查「源码里有没有某个函数名」会假绿）。

用法：
    FNSTYLE_PORT=19931 python3 verify/probe_card_fold.py
"""
import json
import os
import sys

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  → %s" % str(extra)[:400]))


def card_state(page):
    """抓工具卡片的折叠状态 + 关键几何。"""
    return page.evaluate("""() => {
      const c = document.querySelector('#toolsDockerCard');
      if (!c) return {err: 'NO_CARD'};
      const body = c.querySelector(':scope > .body');
      const hdr = c.querySelector(':scope > header');
      const btn = c.querySelector('[data-card-fold]');
      const cr = c.getBoundingClientRect();
      const br = body ? body.getBoundingClientRect() : null;
      const hr = hdr ? hdr.getBoundingClientRect() : null;
      const hs = hdr ? getComputedStyle(hdr) : null;
      const ico = btn ? btn.querySelector('.fold-ico') : null;
      return {
        folded: c.classList.contains('folded'),
        cardH: +cr.height.toFixed(2),
        cardW: +cr.width.toFixed(2),
        cardLeft: +cr.left.toFixed(2),
        bodyDisplay: body ? getComputedStyle(body).display : null,
        bodyH: br ? +br.height.toFixed(2) : null,
        bodyW: br ? +br.width.toFixed(2) : null,
        headerH: hr ? +hr.height.toFixed(2) : null,
        headerBorderBottom: hs ? hs.borderBottomWidth : null,
        ariaExpanded: btn ? btn.getAttribute('aria-expanded') : null,
        ariaLabel: btn ? btn.getAttribute('aria-label') : null,
        btnTitle: btn ? btn.getAttribute('title') : null,
        foldIco: !!ico,
        icoTransform: ico ? getComputedStyle(ico).transform : null,
        stored: (() => { try {
          return localStorage.getItem('fnstyle.cardfold.tools-docker');
        } catch (e) { return null; } })(),
      };
    }""")


def main():
    from playwright.sync_api import sync_playwright

    port = int(os.environ.get("FNSTYLE_PORT", "19931"))
    url = "http://127.0.0.1:%d/" % port

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(1000)

        print("\n[A] 结构")
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(700)
        check("折叠模块已加载",
              page.evaluate("() => !!window.FnStyleCardFold"))
        check("工具卡片带 data-card-id",
              page.evaluate("""() => {
                const c = document.querySelector('#toolsDockerCard');
                return !!(c && c.getAttribute('data-card-id') === 'tools-docker');
              }"""))
        check("折叠按钮存在",
              page.evaluate("() => !!document.querySelector('#toolsDockerCard [data-card-fold]')"))
        check("折叠按钮有折叠图标",
              page.evaluate("() => !!document.querySelector('#toolsDockerCard [data-card-fold] .fold-ico')"))
        check("折叠按钮在 header 内（与刷新列表按钮同排）",
              page.evaluate("""() => {
                const b = document.querySelector('#toolsDockerCard [data-card-fold]');
                const h = document.querySelector('#toolsDockerCard > header');
                return !!(b && h && h.contains(b));
              }"""))

        print("\n[B] 初始态（v1.2.44：默认折叠）")
        # 先清掉可能残留的状态
        page.evaluate("() => { try { localStorage.removeItem('fnstyle.cardfold.tools-docker'); } catch (e) {} }")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(700)
        s0 = card_state(page)
        check("默认折叠（带 folded 类）", s0.get("folded") is True, s0)
        check("body display=none", s0.get("bodyDisplay") == "none", s0)
        check("body 高度为 0", (s0.get("bodyH") or 0) == 0, s0)
        check("aria-expanded=false", s0.get("ariaExpanded") == "false", s0)
        check("箭头已旋转 180°",
              s0.get("icoTransform") not in (None, "none",
                                            "matrix(1, 0, 0, 1, 0, 0)"),
              s0.get("icoTransform"))

        print("\n[C] 展开（点击后展开）")
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(500)
        s1 = card_state(page)
        check("folded 类已移除", s1.get("folded") is False, s1)
        check("body 有高度", (s1.get("bodyH") or 0) > 20, s1)
        check("body display=block", s1.get("bodyDisplay") == "block", s1)
        check("aria-expanded=true", s1.get("ariaExpanded") == "true", s1)
        check("aria-label 变为「收起」", s1.get("ariaLabel") == "收起", s1)
        check("箭头未旋转（展开态朝上）",
              s1.get("icoTransform") in (None, "none", "matrix(1, 0, 0, 1, 0, 0)"),
              s1.get("icoTransform"))
        check("★ 状态**不**写入 localStorage（v1.2.51：折叠不持久化）",
              s1.get("stored") in (None, ""),
              "stored=%r（期望 None/空）" % (s1.get("stored"),))
        check("列表内容确实在 DOM 里（只是被隐藏）",
              page.evaluate("() => !!document.querySelector('#dockerAppList')"))

        print("\n[D] 收起")
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(500)
        s2 = card_state(page)
        check("卡片加 folded 类", s2.get("folded") is True, s2)
        check("body display=none", s2.get("bodyDisplay") == "none", s2)
        check("body 高度为 0", (s2.get("bodyH") or 0) == 0, s2)
        check("卡片高度只剩 header", abs(s2.get("cardH", 0) - s2.get("headerH", 0)) < 3,
              s2)
        check("header 无下边框", s2.get("headerBorderBottom") == "0px",
              s2.get("headerBorderBottom"))
        check("aria-expanded=false", s2.get("ariaExpanded") == "false", s2)
        check("★ localStorage 无残留（v1.2.51：折叠不持久化）",
              s2.get("stored") in (None, ""),
              "stored=%r（期望 None/空）" % (s2.get("stored"),))

        print("\n[E] 刷新后回到默认态（v1.2.51：每次打开都收起）")
        # ⚠️ v1.2.51 语义变更：折叠状态**不持久化** ⇒
        #    刷新后**恒**回到卡片声明的默认态（收起）。
        #    ⚠️ 这里**故意先展开再刷新** ⇒ 验证「手动展开不被记忆」。
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(400)
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(600)
        s3 = card_state(page)
        check("★ 刷新后回到收起态（手动展开不被记忆）",
              s3.get("folded") is True, s3)
        check("刷新后 body 仍隐藏", s3.get("bodyDisplay") == "none", s3)
        check("刷新后 aria-expanded=false", s3.get("ariaExpanded") == "false", s3)

        print("\n[F] 布局一致性（系统工具 vs 其它标签页）")
        page.evaluate("() => { try { localStorage.removeItem('fnstyle.cardfold.tools-docker'); } catch (e) {} }")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        widths = {}
        # ⚠️ v1.2.46：「主题库」不再是独立标签 ⇒ 标签列表少一个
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
        print("     各标签页首卡片: %s"
              % json.dumps(widths, ensure_ascii=False))
        vals = [v for v in widths.values() if v]
        check("三个标签页卡片宽度一致",
              len(vals) == 3 and max(v["w"] for v in vals) - min(v["w"] for v in vals) < 0.5,
              widths)
        check("三个标签页卡片左边距一致",
              len(vals) == 3 and max(v["left"] for v in vals) - min(v["left"] for v in vals) < 0.5,
              widths)
        check("系统工具卡片不再撑满视口",
              widths.get("tools") and widths["tools"]["w"] < 1200,
              widths.get("tools"))
        check("系统工具卡片位于容器内（left>0）",
              widths.get("tools") and widths["tools"]["left"] > 1,
              widths.get("tools"))

        print("\n[G] 无 JS 错误")
        real = [e for e in errors if "favicon" not in e.lower()]
        check("无 JS 报错", not real, real[:5])

        # ------------------------------------------------------------------
        # [H] v1.1.99：系统监控页四张卡片「默认收缩」
        #   老板原话：「对系统监控页面下的存储、处理器 / 内存 / 显卡、
        #             温度和散热、能耗卡片增加收缩展开的能力，默认为收缩显示。」
        # ------------------------------------------------------------------
        print("\n[H] 监控页四张卡片默认收缩（v1.1.99）")
        MON_CARDS = [
            ("mon-store", "#monStoreCard", "存储"),
            ("mon-core", "#monCoreCard", "处理器 / 内存 / 显卡"),
            ("mon-thermal", "#monThermalCard", "温度和散热"),
            ("mon-energy", "#monEnergyCard", "能耗"),
        ]
        # 清掉这四张卡片的 localStorage 状态 ⇒ 模拟「首次进入」
        page.evaluate("""() => {
            try {
              ['mon-store','mon-core','mon-thermal','mon-energy']
                .forEach(id => localStorage.removeItem('fnstyle.cardfold.' + id));
            } catch (e) {}
        }""")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="monitor"]')
        page.wait_for_timeout(900)

        for cid, sel, label in MON_CARDS:
            st = page.evaluate("""(sel) => {
              const c = document.querySelector(sel);
              if (!c) return {err: 'NO_CARD'};
              const body = c.querySelector(':scope > .body');
              const btn = c.querySelector('[data-card-fold]');
              const cr = c.getBoundingClientRect();
              const hr = c.querySelector(':scope > header');
              return {
                id: c.getAttribute('data-card-id'),
                defaultFoldedAttr: c.getAttribute('data-card-default-folded'),
                folded: c.classList.contains('folded'),
                bodyDisplay: body ? getComputedStyle(body).display : null,
                cardH: +cr.height.toFixed(2),
                headerH: hr ? +hr.getBoundingClientRect().height.toFixed(2) : null,
                hasBtn: !!btn,
                ariaExpanded: btn ? btn.getAttribute('aria-expanded') : null,
                ariaLabel: btn ? btn.getAttribute('aria-label') : null,
                stored: (() => { try {
                  return localStorage.getItem('fnstyle.cardfold.' + sel.replace('#',''));
                } catch (e) { return null; } })(),
              };
            }""", sel)
            check("「%s」卡片存在且带 data-card-id=%s" % (label, cid),
                  st.get("id") == cid, st)
            check("「%s」卡片声明了默认收缩" % label,
                  st.get("defaultFoldedAttr") == "1", st)
            check("「%s」卡片有折叠按钮" % label, st.get("hasBtn") is True, st)
            check("「%s」默认即为折叠态" % label, st.get("folded") is True, st)
            check("「%s」折叠后 body display=none" % label,
                  st.get("bodyDisplay") == "none", st)
            check("「%s」折叠后卡片高度只剩 header" % label,
                  st.get("headerH") is not None
                  and abs(st.get("cardH", 0) - st.get("headerH", 0)) < 3, st)
            check("「%s」折叠态 aria-expanded=false" % label,
                  st.get("ariaExpanded") == "false", st)

        # 展开一张卡片 ⇒ 应能展开（页面内切换仍然有效）
        page.click('#monStoreCard [data-card-fold]')
        page.wait_for_timeout(400)
        st = page.evaluate("""() => {
          const c = document.querySelector('#monStoreCard');
          const body = c.querySelector(':scope > .body');
          return {
            folded: c.classList.contains('folded'),
            bodyDisplay: body ? getComputedStyle(body).display : null,
            bodyH: body ? +body.getBoundingClientRect().height.toFixed(2) : 0,
          };
        }""")
        check("点击后「存储」卡片可展开", st.get("folded") is False, st)
        check("展开后 body 有高度", (st.get("bodyH") or 0) > 20, st)

        # 刷新 ⇒ v1.2.51：折叠不持久化 ⇒ 回到默认收起
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="monitor"]')
        page.wait_for_timeout(800)
        st = page.evaluate("""() => {
          const c = document.querySelector('#monStoreCard');
          return {folded: c.classList.contains('folded')};
        }""")
        check("★ 刷新后「存储」卡片回到收起态（v1.2.51：不记忆手动展开）",
              st.get("folded") is True, st)

        # 复原：把四张卡片的状态清掉，回到默认收缩
        page.evaluate("""() => {
            try {
              ['mon-store','mon-core','mon-thermal','mon-energy']
                .forEach(id => localStorage.removeItem('fnstyle.cardfold.' + id));
            } catch (e) {}
        }""")

        print("\n[I] 无 JS 错误（监控页折叠交互后）")
        real2 = [e for e in errors if "favicon" not in e.lower()]
        check("监控页折叠交互后仍无 JS 报错", not real2, real2[:5])

        # ------------------------------------------------------------------
        # [J] v1.2.44：系统工具页三张卡片「默认收起」
        #   老板原话：「系统工具中的各个卡片默认都收起显示」
        #   三张卡片：tools-docker / tools-cleanup / tools-fnm
        # ------------------------------------------------------------------
        print("\n[J] 系统工具页三张卡片默认收起（v1.2.44）")
        TOOLS_CARDS = [
            ("tools-docker", "#toolsDockerCard", "Docker 应用发布桌面"),
            ("tools-cleanup", "#cleanupCard", "系统清理"),
            ("tools-fnm", "#fnmCard", "Fn在线影视插件"),
        ]
        # 清掉三张卡片的 localStorage 状态 ⇒ 模拟「首次进入」
        page.evaluate("""() => {
            try {
              ['tools-docker','tools-cleanup','tools-fnm']
                .forEach(id => localStorage.removeItem('fnstyle.cardfold.' + id));
            } catch (e) {}
        }""")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(900)

        for cid, sel, label in TOOLS_CARDS:
            st = page.evaluate("""(sel) => {
              const c = document.querySelector(sel);
              if (!c) return {err: 'NO_CARD'};
              const body = c.querySelector(':scope > .body');
              const btn = c.querySelector('[data-card-fold]');
              const hr = c.querySelector(':scope > header');
              const cr = c.getBoundingClientRect();
              return {
                id: c.getAttribute('data-card-id'),
                defaultFoldedAttr: c.getAttribute('data-card-default-folded'),
                folded: c.classList.contains('folded'),
                bodyDisplay: body ? getComputedStyle(body).display : null,
                cardH: +cr.height.toFixed(2),
                headerH: hr ? +hr.getBoundingClientRect().height.toFixed(2) : null,
                hasBtn: !!btn,
                ariaExpanded: btn ? btn.getAttribute('aria-expanded') : null,
                ariaLabel: btn ? btn.getAttribute('aria-label') : null,
                btnTitle: btn ? btn.getAttribute('title') : null,
                stored: (() => { try {
                  return localStorage.getItem('fnstyle.cardfold.' + sel.replace('#',''));
                } catch (e) { return null; } })(),
              };
            }""", sel)
            check("「%s」卡片存在且带 data-card-id=%s" % (label, cid),
                  st.get("id") == cid, st)
            check("「%s」卡片声明了默认收起（data-card-default-folded=1）" % label,
                  st.get("defaultFoldedAttr") == "1", st)
            check("「%s」卡片有折叠按钮" % label, st.get("hasBtn") is True, st)
            check("「%s」默认即为收起态" % label, st.get("folded") is True, st)
            check("「%s」收起后 body display=none" % label,
                  st.get("bodyDisplay") == "none", st)
            check("「%s」收起后卡片高度只剩 header" % label,
                  st.get("headerH") is not None
                  and abs(st.get("cardH", 0) - st.get("headerH", 0)) < 3, st)
            check("「%s」收起态 aria-expanded=false" % label,
                  st.get("ariaExpanded") == "false", st)
            check("「%s」收起态 aria-label=展开" % label,
                  st.get("ariaLabel") == "展开", st)
            check("「%s」收起态 title=展开" % label,
                  st.get("btnTitle") == "展开", st)

        # 三张卡片全部收起 ⇒ 页面高度应明显变短（不是「只收起一张」）
        all_h = page.evaluate("""() => {
          const ids = ['#toolsDockerCard','#cleanupCard','#fnmCard'];
          return ids.map(s => {
            const c = document.querySelector(s);
            return c ? +c.getBoundingClientRect().height.toFixed(2) : null;
          });
        }""")
        check("三张卡片都在 DOM 里且高度均为 header 级（< 120px）",
              all(v is not None and v < 120 for v in all_h), all_h)

        # 展开一张 ⇒ 可展开（页面内切换仍有效）
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(400)
        st = page.evaluate("""() => {
          const c = document.querySelector('#toolsDockerCard');
          const body = c.querySelector(':scope > .body');
          return {
            folded: c.classList.contains('folded'),
            bodyDisplay: body ? getComputedStyle(body).display : null,
            bodyH: body ? +body.getBoundingClientRect().height.toFixed(2) : 0,
          };
        }""")
        check("点击后「Docker 应用发布桌面」卡片可展开", st.get("folded") is False, st)
        check("展开后 body 有高度", (st.get("bodyH") or 0) > 20, st)

        # 刷新 ⇒ v1.2.51：折叠不持久化 ⇒ 回到默认收起
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(800)
        st = page.evaluate("""() => {
          const c = document.querySelector('#toolsDockerCard');
          return {folded: c.classList.contains('folded')};
        }""")
        check("★ 刷新后「Docker 应用发布桌面」卡片回到收起态（v1.2.51：不记忆手动展开）",
              st.get("folded") is True, st)

        # 复原：清掉三张卡片的状态，回到默认收起
        page.evaluate("""() => {
            try {
              ['tools-docker','tools-cleanup','tools-fnm']
                .forEach(id => localStorage.removeItem('fnstyle.cardfold.' + id));
            } catch (e) {}
        }""")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(800)
        st = page.evaluate("""() => {
          const ids = ['#toolsDockerCard','#cleanupCard','#fnmCard'];
          return ids.map(s => {
            const c = document.querySelector(s);
            return c ? c.classList.contains('folded') : null;
          });
        }""")
        check("清空状态后三张卡片都回到默认收起", st == [True, True, True], st)

        page.screenshot(path="/tmp/card_fold_collapsed.png", full_page=True)
        browser.close()

    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("折叠 / 展开全部通过 ✅")


if __name__ == "__main__":
    main()
