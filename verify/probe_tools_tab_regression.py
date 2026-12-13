#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统工具标签 —— 对既有三个标签的回归探针（v1.1.91 新增标签后的防回归）。

背景：新增第四个标签「🧰 系统工具」时，最容易踩的坑是
      **标签切换逻辑被改坏**（switchTab 找按钮、面板 active 类、
       location.hash 直达、#tabAction 槽位），导致老标签打不开。

验证：
  1. 三个标签都存在（v1.2.46：主题库不再是独立标签，已搬进个性化设置页）
  2. 逐个点击切换 → 对应面板 active、其他面板 inactive
  3. location.hash 直达（#tools / #monitor / #personalize）
  4. 「应用到系统」按钮只在 personalize 标签出现（#tabAction 槽位纪律）
  5. 老标签的核心内容仍能加载（主题库网格 / 监控概览 / 个性化面板）
  6. 切到 tools 再切回 personalize，按钮仍能正确出现

⚠️ v1.2.46：主题库不再是独立标签 ⇒ 「切到 personalize」时
   **#panel-personalize 与嵌套的 #panel-themes 会同时激活**（主题库卡片住里面）。
"""
import os
import sys
import threading
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  " + str(extra)[:300]))


def main():
    os.environ["FNSTYLE_PORT"] = "19913"
    os.environ["FNSTYLE_UI_DIR"] = UI
    os.environ["FNSTYLE_BIND"] = "127.0.0.1"
    os.environ["FNSTYLE_SERVER_LOG"] = "/tmp/ddtest_reg.log"
    import fnstyle_server as fs
    srv = fs.Server(("127.0.0.1", 19913), fs.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(1.2)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto("http://127.0.0.1:19913/", wait_until="networkidle")

        print("\n[R1] 三个标签都存在（v1.2.46：主题库已并入个性化设置）")
        tabs = page.eval_on_selector_all(
            ".tab", "els => els.map(e => e.getAttribute('data-tab'))")
        for want in ("personalize", "monitor", "tools"):
            check("标签 %s 存在" % want, want in tabs, tabs)
        check("独立的「主题库」标签已移除", "themes" not in tabs, tabs)

        print("\n[R2] 逐个点击切换")
        for name in ("monitor", "tools", "personalize"):
            page.click('.tab[data-tab="%s"]' % name)
            page.wait_for_timeout(250)
            active = page.eval_on_selector_all(
                ".panel.active", "els => els.map(e => e.id)")
            # ⚠️ v1.2.46：切到 personalize 时，嵌套的主题库面板 #panel-themes
            #    **也会**激活（主题库卡片住在里面）⇒ 期望是两个面板。
            if name == "personalize":
                check("切到 personalize → 个性化 + 主题库面板同时激活",
                      sorted(active) == ["panel-personalize", "panel-themes"], active)
            else:
                check("切到 %s → 只 %s 面板激活" % (name, "panel-" + name),
                      active == ["panel-" + name], active)

        print("\n[R3] location.hash 直达")
        # ⚠️ 每个 hash 必须用**新页面**：同一 page 上 goto() 到同 URL 不同 hash
        #    浏览器**不会重新加载**（只触发 hashchange，而本页没监听 hashchange），
        #    结果停在**上一个**标签上 —— 那是测试写法的问题，不是产品缺陷。
        for name in ("tools", "monitor", "personalize"):
            p2 = browser.new_page(viewport={"width": 1440, "height": 1000})
            p2.goto("http://127.0.0.1:19913/#" + name, wait_until="networkidle")
            p2.wait_for_timeout(400)
            active = p2.eval_on_selector_all(
                ".panel.active", "els => els.map(e => e.id)")
            if name == "personalize":
                check("hash #%s 直达生效（+ 嵌套主题库面板）" % name,
                      sorted(active) == ["panel-personalize", "panel-themes"], active)
            else:
                check("hash #%s 直达生效" % name,
                      active == ["panel-" + name], active)
            p2.close()

        print("\n[R4] #tabAction 槽位纪律")
        page.goto("http://127.0.0.1:19913/", wait_until="networkidle")
        page.wait_for_timeout(300)
        check("默认 personalize 标签有「应用到系统」",
              page.evaluate("() => !!document.querySelector('#tabAction .btn')"))
        for name in ("monitor", "tools"):
            page.click('.tab[data-tab="%s"]' % name)
            page.wait_for_timeout(200)
            check("切到 %s 后无「应用到系统」" % name,
                  not page.evaluate("() => !!document.querySelector('#tabAction .btn')"))
        page.click('.tab[data-tab="personalize"]')
        page.wait_for_timeout(200)
        check("切回 personalize 后「应用到系统」恢复",
              page.evaluate("() => !!document.querySelector('#tabAction .btn')"))

        print("\n[R5] 老标签核心内容仍可加载")
        page.click('.tab[data-tab="personalize"]')
        page.wait_for_timeout(800)
        check("个性化面板有内容",
              page.evaluate("() => document.querySelector('#personalizeBody').children.length > 0"))
        # ⚠️ v1.2.46：主题库不再是独立标签 ⇒ 它的卡片在个性化设置面板里
        check("主题库网格存在",
              page.evaluate("() => !!document.querySelector('#themeGrid')"))
        check("主题库网格非空",
              page.evaluate("() => document.querySelector('#themeGrid').children.length > 0"))
        check("主题库卡片在个性化面板内（不再是独立标签）",
              page.evaluate("""() => {
                const c = document.querySelector('#themesCard');
                const pp = document.querySelector('#panel-personalize');
                return !!(c && pp && pp.contains(c));
              }"""))

        print("\n[R6] 无 JS 报错")
        real = [e for e in errs if "favicon" not in e.lower()]
        check("无 JS 报错", not real, real[:5])

        browser.close()
    srv.shutdown()

    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("回归全部通过 ✅")


if __name__ == "__main__":
    main()
