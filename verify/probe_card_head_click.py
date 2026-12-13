#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""卡片**标题栏点击**折叠 / 展开 —— 行为探针（v1.2.34）。

老板需求（2026-12-11 原话）：
  「同时需要对每个卡片的标题栏增加点击收起和展开的能力，
    与点击右侧见图图标一样的效果。」

★ 「右侧见图图标」= 标题行最右的折叠箭头按钮（.card-fold）。
  ⇒ 本需求 = **标题栏本身**（标题文字 / 空白区）也能点，行为与按钮完全一致。

验证：
  [A] 结构 —— 标记打上了、卡片清单齐全
  [B] 点标题文字 ⇒ 折叠（body 隐藏 / 高度塌缩 / aria 变化 / 箭头翻转）
  [C] 再点标题文字 ⇒ 展开（状态完全复原）
  [D] 点标题栏空白区（spacer）⇒ 也能折叠
  [E] ★ 交互元素**不触发**折叠
      （点「开始扫描」「清空勾选」等按钮 ⇒ 卡片状态不变、按钮自己的行为正常）
  [F] ★ 与箭头按钮**状态一致**（点标题栏后按钮的 aria / title 同步变化）
  [G] ★ 持久化（localStorage）与箭头按钮共用同一份状态
  [H] 多张卡片互不影响
  [I] 无 JS 错误

⚠️ 记忆铁律：
  ① 断言要查**行为/产物**，不能只查源码字符串。
  ② 像素断言前必须让元素有真实几何 —— 折叠态/视口外元素
     getBoundingClientRect() 全返回 0 ⇒ 断言假绿。
  ③ **点标题栏的落点必须精准**：不能点到标题里的图标 span（那也是 h2 的一部分），
     要点 h2 里的**纯文字节点**位置，否则点到别的东西上。

用法：
    FNSTYLE_PORT=19931 python3 verify/probe_card_head_click.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _expand_tools_cards import expand_tools_cards  # noqa: E402

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  → %s" % str(extra)[:400]))


# 6 张带 data-card-id 的卡片（系统监控 4 张 + 系统工具 2 张）
CARD_IDS = ["monStoreCard", "monCoreCard", "monThermalCard",
            "monEnergyCard", "toolsDockerCard", "cleanupCard"]


def card_state(page, cid="toolsDockerCard"):
    """抓某张卡片的折叠状态 + 关键几何。"""
    return page.evaluate("""(cid) => {
      const c = document.getElementById(cid);
      if (!c) return {err: 'NO_CARD'};
      const body = c.querySelector(':scope > .body');
      const hdr  = c.querySelector(':scope > header');
      const btn  = c.querySelector('[data-card-fold]');
      const cr = c.getBoundingClientRect();
      const br = body ? body.getBoundingClientRect() : null;
      const hr = hdr ? hdr.getBoundingClientRect() : null;
      const ico = btn ? btn.querySelector('.fold-ico') : null;
      const id = c.getAttribute('data-card-id');
      let stored = null;
      try { stored = localStorage.getItem('fnstyle.cardfold.' + id); } catch (e) {}
      return {
        folded: c.classList.contains('folded'),
        cardH: +cr.height.toFixed(2),
        bodyDisplay: body ? getComputedStyle(body).display : null,
        bodyH: br ? +br.height.toFixed(2) : null,
        headerH: hr ? +hr.height.toFixed(2) : null,
        headClickable: hdr ? hdr.getAttribute('data-card-head-clickable') !== null : null,
        headCursor: hdr ? getComputedStyle(hdr).cursor : null,
        ariaExpanded: btn ? btn.getAttribute('aria-expanded') : null,
        ariaLabel: btn ? btn.getAttribute('aria-label') : null,
        btnTitle: btn ? btn.getAttribute('title') : null,
        icoTransform: ico ? getComputedStyle(ico).transform : null,
        stored: stored,
      };
    }""", cid)


def click_head_text(page, cid="toolsDockerCard"):
    """精准点击卡片标题栏里 **h2 的纯文字**（不是图标 span，也不是按钮）。

    ★ 做法：在标题栏里找一个 h2，计算它内部**没有子元素**的文本节点位置，
      用鼠标点那个坐标 ⇒ 一定落在标题文字上。
    """
    box = page.evaluate("""(cid) => {
      const c = document.getElementById(cid);
      const h2 = c.querySelector(':scope > header h2');
      if (!h2) return null;
      // 找 h2 里第一个「直接文本节点」（非空）
      let txt = null;
      for (const n of h2.childNodes) {
        if (n.nodeType === 3 && n.textContent.trim().length > 0) { txt = n; break; }
      }
      if (!txt) return null;
      const r = document.createRange();
      r.selectNodeContents(txt);
      const b = r.getBoundingClientRect();
      return {x: b.x + b.width / 2, y: b.y + b.height / 2, text: txt.textContent.trim()};
    }""", cid)
    if not box:
        return None
    page.mouse.click(box["x"], box["y"])
    return box


def click_header_blank(page, cid="toolsDockerCard"):
    """点击标题栏里 h2 右侧、按钮左侧的**空白区**（.spacer）。"""
    box = page.evaluate("""(cid) => {
      const c = document.getElementById(cid);
      const hdr = c.querySelector(':scope > header');
      const sp = hdr ? hdr.querySelector(':scope > .spacer') : null;
      if (!sp) return null;
      const r = sp.getBoundingClientRect();
      return {x: r.x + r.width / 2, y: r.y + r.height / 2,
              w: r.width, h: r.height};
    }""", cid)
    if not box or box["w"] < 4:
        return None
    page.mouse.click(box["x"], box["y"])
    return box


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

        # ================================================================
        print("\n=== [A] 结构：标记与卡片清单 ===")
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(700)
        check("折叠模块已加载",
              page.evaluate("() => !!window.FnStyleCardFold"))
        check("★ 标题栏已打上 data-card-head-clickable 标记",
              page.evaluate("""() => {
                const h = document.querySelector('#toolsDockerCard > header');
                return !!(h && h.getAttribute('data-card-head-clickable') !== null);
              }"""))
        check("★ 标题栏光标是 pointer（提示可点）",
              page.evaluate("""() => {
                const h = document.querySelector('#toolsDockerCard > header');
                return h ? getComputedStyle(h).cursor : null;
              }""") == "pointer")
        # 6 张卡片都应被打上标记
        missing = page.evaluate("""(ids) => {
          const out = [];
          for (const cid of ids) {
            const c = document.getElementById(cid);
            if (!c) { out.push(cid + ':NO_CARD'); continue; }
            const h = c.querySelector(':scope > header');
            if (!h) { out.push(cid + ':NO_HEADER'); continue; }
            if (h.getAttribute('data-card-head-clickable') === null) {
              out.push(cid + ':NO_MARK');
            }
          }
          return out;
        }""", CARD_IDS)
        check("★ 6 张卡片的头部都打了标记", not missing, missing)

        # ================================================================
        print("\n=== [B] 点标题文字 ⇒ 折叠 ===")
        # 复位：清掉 localStorage 并刷新 ⇒ 展开态
        page.evaluate("""() => {
          try {
            document.querySelectorAll('[data-card-id]').forEach(c => {
              const id = c.getAttribute('data-card-id');
              localStorage.removeItem('fnstyle.cardfold.' + id);
            });
          } catch (e) {}
        }""")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(700)
        # ⚠️ v1.2.44：系统工具卡片改为**默认收起** ⇒ 本探针测的是
        #    「点标题栏折叠/展开」交互，前提必须是**展开态**
        #    ⇒ 先显式展开（等价于用户点开），再取初始基线。
        expand_tools_cards(page, ["#toolsDockerCard"])
        s0 = card_state(page)
        check("前置：已展开（测试前显式展开卡片）", s0.get("folded") is False, s0)
        check("前置：body 有高度（几何真实，非 0）",
              (s0.get("bodyH") or 0) > 20, s0)

        hit = click_head_text(page)
        check("★ 成功点在标题文字上", hit is not None, hit)
        page.wait_for_timeout(400)
        s1 = card_state(page)
        check("★ 点标题文字后卡片收起（folded 类）",
              s1.get("folded") is True, s1)
        check("★ body display=none", s1.get("bodyDisplay") == "none",
              s1.get("bodyDisplay"))
        check("★ 卡片高度塌缩到只剩 header",
              abs((s1.get("cardH") or 0) - (s1.get("headerH") or 0)) < 3,
              "cardH=%s headerH=%s" % (s1.get("cardH"), s1.get("headerH")))
        check("★ 箭头按钮 aria-expanded 同步变 false",
              s1.get("ariaExpanded") == "false", s1.get("ariaExpanded"))
        check("★ 箭头按钮 aria-label 同步变「展开」",
              s1.get("ariaLabel") == "展开", s1.get("ariaLabel"))
        check("★ 箭头图标已翻转 180°",
              s1.get("icoTransform") not in (None, "none",
                                             "matrix(1, 0, 0, 1, 0, 0)"),
              s1.get("icoTransform"))
        check("★ 状态**不**写入 localStorage（v1.2.51：折叠不持久化）",
              s1.get("stored") in (None, ""),
              "stored=%r（期望 None/空）" % (s1.get("stored"),))

        # ================================================================
        print("\n=== [C] 再点标题文字 ⇒ 展开 ===")
        hit2 = click_head_text(page)
        check("★ 成功点在标题文字上", hit2 is not None, hit2)
        page.wait_for_timeout(400)
        s2 = card_state(page)
        check("★ 点标题文字后卡片展开", s2.get("folded") is False, s2)
        check("★ body 恢复显示", s2.get("bodyDisplay") == "block",
              s2.get("bodyDisplay"))
        check("★ 卡片高度恢复到原值",
              abs((s2.get("cardH") or 0) - (s0.get("cardH") or 0)) < 2,
              "现在 %s vs 初始 %s" % (s2.get("cardH"), s0.get("cardH")))
        check("★ aria-expanded 回到 true",
              s2.get("ariaExpanded") == "true", s2.get("ariaExpanded"))
        check("★ localStorage 无残留（v1.2.51：折叠不持久化）",
              s2.get("stored") in (None, ""),
              "stored=%r（期望 None/空）" % (s2.get("stored"),))

        # ================================================================
        print("\n=== [D] 点标题栏空白区（spacer）⇒ 也能折叠 ===")
        blank = click_header_blank(page)
        check("★ 成功点在标题栏空白区", blank is not None, blank)
        page.wait_for_timeout(400)
        s3 = card_state(page)
        check("★ 点空白区也能收起", s3.get("folded") is True, s3)
        check("★ body display=none", s3.get("bodyDisplay") == "none",
              s3.get("bodyDisplay"))
        # 复原
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(350)

        # ================================================================
        print("\n=== [D2] 点标题里的**图标 span**（💾 等）⇒ 也能折叠 ===")
        # ⚠️ 图标 span 是 h2 的子元素（不是纯文字节点）⇒ 要单独测一条通路
        ico_hit = page.evaluate("""(cid) => {
          const c = document.getElementById(cid);
          const h2 = c.querySelector(':scope > header h2');
          if (!h2) return null;
          // 找 h2 里第一个 span 子元素（标题图标）
          const sp = h2.querySelector(':scope > span');
          if (!sp) return null;
          const r = sp.getBoundingClientRect();
          return {x: r.x + r.width / 2, y: r.y + r.height / 2,
                  w: r.width, h: r.height, text: sp.textContent};
        }""", "toolsDockerCard")
        check("★ 成功定位到标题图标", ico_hit is not None and ico_hit["w"] > 0,
              ico_hit)
        if ico_hit:
            page.mouse.click(ico_hit["x"], ico_hit["y"])
            page.wait_for_timeout(400)
            s3b = card_state(page)
            check("★ 点标题图标也能收起", s3b.get("folded") is True, s3b)
            check("★ body display=none", s3b.get("bodyDisplay") == "none",
                  s3b.get("bodyDisplay"))
            page.click('#toolsDockerCard [data-card-fold]')
            page.wait_for_timeout(350)

        # ================================================================
        print("\n=== [E] ★ 交互元素**不触发**折叠 ===")
        # 先确保展开态
        st_before = card_state(page)
        check("前置：展开态", st_before.get("folded") is False, st_before)
        # 点标题栏里的「刷新列表」按钮 ⇒ 卡片**不该**折叠
        # ⚠️ v1.2.44：卡片默认收起 ⇒ 这里用**幂等**的展开辅助，
        #    不能再用「点两下折叠按钮」（默认收起时点两下 = 展开→收起，反了）
        expand_tools_cards(page, ["#toolsDockerCard"])
        st_before = card_state(page)
        page.click('#btnDockerRefresh')
        page.wait_for_timeout(600)
        st_after = card_state(page)
        check("★ 点标题栏里的「刷新列表」按钮 ⇒ 卡片**没有**被折叠",
              st_after.get("folded") is False, st_after)
        # ⚠️ **不能**断言「卡片高度不变」—— 点「刷新列表」会真的拉取 Docker 列表，
        #   body 内容变多 ⇒ 卡片**变高**是正常的，与折叠无关。
        #   折叠的正确判据是 folded 类 + body display=none（上面已断言）。
        check("★ 点按钮后 body 仍是 block（没被 display:none）",
              st_after.get("bodyDisplay") == "block",
              st_after.get("bodyDisplay"))

        # 系统清理卡片：点「开始扫描」也不该折叠
        # ⚠️ v1.2.44：同上，清理卡片默认收起 ⇒ 用幂等展开辅助
        expand_tools_cards(page, ["#cleanupCard"])
        cl_before = card_state(page, "cleanupCard")
        page.click('#btnCleanupScan')
        page.wait_for_timeout(800)
        cl_after = card_state(page, "cleanupCard")
        check("★ 点「开始扫描」⇒ 系统清理卡片**没有**被折叠",
              cl_after.get("folded") is False, cl_after)

        # ★ 点 **body 内部**（非标题栏）⇒ 也不该触发折叠
        body_hit = page.evaluate("""(cid) => {
          const c = document.getElementById(cid);
          const body = c.querySelector(':scope > .body');
          if (!body) return null;
          const r = body.getBoundingClientRect();
          return {x: r.x + r.width / 2, y: r.y + 12,
                  w: r.width, h: r.height};
        }""", "toolsDockerCard")
        if body_hit and body_hit["w"] > 20 and body_hit["h"] > 20:
            page.mouse.click(body_hit["x"], body_hit["y"])
            page.wait_for_timeout(400)
            st_body = card_state(page)
            check("★ 点 body 内部 ⇒ 卡片**没有**被折叠（只有标题栏可点）",
                  st_body.get("folded") is False, st_body)
        else:
            check("★ 点 body 内部 ⇒ 卡片**没有**被折叠（只有标题栏可点）",
                  False, "body 几何不可用：%s" % body_hit)

        # ================================================================
        print("\n=== [F] ★ 与箭头按钮**状态一致** ===")
        # 点箭头按钮收起 ⇒ 再点标题文字应展开（共用同一份状态）
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(350)
        via_btn = card_state(page)
        check("点箭头按钮后收起", via_btn.get("folded") is True, via_btn)
        hit3 = click_head_text(page)
        page.wait_for_timeout(400)
        via_head = card_state(page)
        check("★ 再点标题文字 ⇒ 展开（与按钮共用状态）",
              via_head.get("folded") is False, via_head)
        # ⚠️ localStorage 本来就该**相反**（按钮收起存 '1'，标题展开存 '0'）
        #   ⇒ 这正是「两处共用同一份状态」的证据。
        check("★ 两处操作后状态同步翻转（1 ↔ 0）",
              via_btn.get("folded") is True and via_head.get("folded") is False,
              (via_btn.get("folded"), via_head.get("folded")))

        # ================================================================
        print("\n=== [G] ★ 刷新后回到默认折叠（v1.2.51：不记忆手动展开）===")
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(350)
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(900)
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(600)
        s7 = card_state(page)
        check("★ 点标题栏收起后刷新仍是折叠态",
              s7.get("folded") is True, s7)
        check("★ 刷新后 body 仍隐藏", s7.get("bodyDisplay") == "none",
              s7.get("bodyDisplay"))
        # 复原
        page.click('#toolsDockerCard [data-card-fold]')
        page.wait_for_timeout(300)

        # ================================================================
        print("\n=== [H] 多张卡片互不影响 ===")
        # 监控页的四张卡片默认折叠；点存储卡片的标题 ⇒ 只它自己变
        page.click('.tab[data-tab="monitor"]')
        page.wait_for_timeout(900)
        # 先把存储卡片展开
        page.click('#monStoreCard [data-card-fold]')
        page.wait_for_timeout(500)
        st_store_before = card_state(page, "monStoreCard")
        st_core_before = card_state(page, "monCoreCard")
        check("前置：存储卡片已展开", st_store_before.get("folded") is False,
              st_store_before)
        hit4 = click_head_text(page, "monStoreCard")
        check("★ 成功点在「存储」卡片标题上", hit4 is not None, hit4)
        page.wait_for_timeout(500)
        st_store_after = card_state(page, "monStoreCard")
        st_core_after = card_state(page, "monCoreCard")
        check("★ 存储卡片被收起", st_store_after.get("folded") is True,
              st_store_after)
        check("★ 其它卡片状态不变（处理器卡片不受影响）",
              st_core_after.get("folded") == st_core_before.get("folded"),
              (st_core_before.get("folded"), st_core_after.get("folded")))

        # ================================================================
        print("\n=== [I] 无 JS 错误 ===")
        real_errs = [e for e in errors if "prompt" not in e.lower()]
        check("页面无 JS 报错", len(real_errs) == 0, real_errs[:3])

        browser.close()

    print("\n" + "=" * 70)
    print("卡片标题栏点击折叠探针：通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败清单：")
        for f in FAIL:
            print("  ❌ " + f)
    print("=" * 70)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
