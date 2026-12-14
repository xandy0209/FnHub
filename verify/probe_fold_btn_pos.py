#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""折叠按钮「位于标题行最后」行为探针（v1.1.101）。

老板要求（2026-11-29 原话）：
  「系统监控中各个卡片的搜索展开按钮放到标题行最后显示」

验证：
  [0] 前置 —— 几何必须真实（非 0），否则后面全是假绿
  [A] 结构 —— 5 张卡片的 header 里，card-fold 按钮是**最后一个可交互元素**
  [B] 像素 —— 折叠按钮的 right 边 ≥ 同 header 内其它按钮的 right 边
  [C] 垂直对齐 —— 折叠按钮与标题行内其它按钮同高
  [D] 反向验证 —— 撤掉实现后必须 FAIL（见 verify_fold_btn_pos_revert.sh）

⚠️ 记忆铁律：断言要查**行为/像素**，不能只查源码字符串。
   ★★ 更重要：像素断言前**必须让元素有真实几何** ——
      折叠态 / 视口外的元素 getBoundingClientRect() 全返回 0 ⇒ 断言假绿。
      本探针因此先切到系统监控页、展开全部卡片、逐张滚入视口再量。

用法：
    FNHUB_PORT=19931 python3 verify/probe_fold_btn_pos.py
"""
import os
import sys

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

PASS, FAIL = [], []

# 5 张带折叠能力的卡片（container 必须在 header 的直接子级里）
CARD_IDS = ["monStoreCard", "monCoreCard", "monThermalCard", "monEnergyCard",
            "toolsDockerCard"]

GEOM_JS = """(ids) => {
  const out = {};
  for (const cid of ids) {
    const card = document.getElementById(cid);
    if (!card) { out[cid] = {err: 'NO_CARD'}; continue; }
    const hdr = card.querySelector(':scope > header');
    if (!hdr) { out[cid] = {err: 'NO_HEADER'}; continue; }
    const fold = hdr.querySelector('[data-card-fold]');
    if (!fold) { out[cid] = {err: 'NO_FOLD_BTN'}; continue; }
    const interactive = Array.from(hdr.children).filter(el =>
      el.tagName === 'BUTTON' || el.tagName === 'A' ||
      el.tagName === 'INPUT' || el.tagName === 'SELECT');
    const foldIdx = interactive.indexOf(fold);
    const fr = fold.getBoundingClientRect();
    const hr = hdr.getBoundingClientRect();
    const others = interactive.filter(el => el !== fold).map(el => {
      const r = el.getBoundingClientRect();
      return {cls: String(el.className),
              left: +r.left.toFixed(2), right: +r.right.toFixed(2),
              top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
              h: +r.height.toFixed(2)};
    });
    const lastOther = others.length
      ? others.reduce((a, b) => (b.right > a.right ? b : a)) : null;
    out[cid] = {
      foldIdx: foldIdx,
      totalInteractive: interactive.length,
      foldRight: +fr.right.toFixed(2),
      foldLeft: +fr.left.toFixed(2),
      foldTop: +fr.top.toFixed(2),
      foldBottom: +fr.bottom.toFixed(2),
      foldH: +fr.height.toFixed(2),
      hdrRight: +hr.right.toFixed(2),
      hdrH: +hr.height.toFixed(2),
      others: others,
      lastOther: lastOther,
    };
  }
  return out;
}"""


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  → %s" % str(extra)[:400]))


def main():
    from playwright.sync_api import sync_playwright
    port = int(os.environ.get("FNHUB_PORT", "19931"))
    base = "http://127.0.0.1:%d" % port

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto(base + "/", wait_until="networkidle")
        page.wait_for_timeout(1200)

        # ★ 先让卡片可见且有真实几何（否则像素断言假绿）
        #   卡片分属两个标签页：mon* 在「系统监控」(panel-monitor)，
        #   tools-docker 在「系统工具」(panel-tools) ⇒ 必须**分别切页**测量，
        #   否则后者量到 0 ⇒ 断言假绿。
        def switch_tab(tab_name):
            page.evaluate("""(name) => {
              const b = document.querySelector('.tab[data-tab="' + name + '"]');
              if (b) b.click();
            }""", tab_name)
            page.wait_for_timeout(700)

        def expand_all():
            page.evaluate("""() => {
              document.querySelectorAll('[data-card-id]').forEach(c => {
                if (c.classList.contains('folded')) {
                  const b = c.querySelector('[data-card-fold]');
                  if (b) b.click();
                }
              });
            }""")
            page.wait_for_timeout(500)

        def scroll_to(cid):
            page.evaluate("""(id) => {
              const el = document.getElementById(id);
              if (el) el.scrollIntoView({block: 'center'});
            }""", cid)
            page.wait_for_timeout(200)

        merged = {}
        for tab_name, ids in (("monitor", ["monStoreCard", "monCoreCard",
                                           "monThermalCard", "monEnergyCard"]),
                              ("tools", ["toolsDockerCard"])):
            switch_tab(tab_name)
            expand_all()
            for cid in ids:
                scroll_to(cid)
                one = page.evaluate(GEOM_JS, [cid])
                merged.update(one)

        data = merged

        print("=== 几何原始值（确认非 0，否则断言不可信） ===")
        for cid in CARD_IDS:
            d = data.get(cid) or {}
            if d.get("err"):
                print("   %-14s %s" % (cid, d.get("err")))
            else:
                print("   %-14s foldRight=%.2f  hdrRight=%.2f  foldH=%.2f  其它按钮数=%d"
                      % (cid, d["foldRight"], d["hdrRight"], d["foldH"], len(d["others"])))

        print("=== [0] 前置：几何真实（非 0） ===")
        real = [cid for cid in CARD_IDS
                if not (data.get(cid) or {}).get("err") and data[cid]["foldRight"] > 0]
        check("[0] 至少 3 张卡片量到真实几何", len(real) >= 3, "真实卡片: %s" % real)

        print("=== [A] 结构：折叠钮是 header 最后一个可交互元素 ===")
        for cid in CARD_IDS:
            d = data.get(cid) or {}
            if d.get("err"):
                check("[A] %s 存在且有折叠钮" % cid, False, d.get("err"))
                continue
            check("[A] %s 折叠钮在最后（第 %d/%d 个）" % (
                cid, d["foldIdx"] + 1, d["totalInteractive"]),
                d["foldIdx"] == d["totalInteractive"] - 1,
                "foldIdx=%s total=%s" % (d["foldIdx"], d["totalInteractive"]))

        print("=== [B] 像素：折叠钮右边界不小于其它按钮 ===")
        for cid in CARD_IDS:
            d = data.get(cid) or {}
            if d.get("err"):
                check("[B] %s" % cid, False, d.get("err"))
                continue
            if not d.get("lastOther"):
                check("[B] %s 仅折叠钮一个按钮，天然最右" % cid, True)
                continue
            check("[B] %s 折叠钮在最右（%.2f ≥ %.2f）" % (
                cid, d["foldRight"], d["lastOther"]["right"]),
                d["foldRight"] >= d["lastOther"]["right"] - 0.5,
                "fold=%.2f other=%.2f" % (d["foldRight"], d["lastOther"]["right"]))

        print("=== [C] 垂直对齐：折叠钮与其它按钮同高 ===")
        for cid in CARD_IDS:
            d = data.get(cid) or {}
            if d.get("err"):
                check("[C] %s" % cid, False, d.get("err"))
                continue
            if not d.get("lastOther"):
                check("[C] %s 无对照按钮，跳过高度比对" % cid, True)
                continue
            diff = abs(d["foldH"] - d["lastOther"]["h"])
            check("[C] %s 高度一致（%.2f vs %.2f，差 %.2f）" % (
                cid, d["foldH"], d["lastOther"]["h"], diff), diff <= 1.5,
                "diff=%.2f" % diff)

        print("=== [D] 无 JS 错误 ===")
        check("[D] 页面无 JS 异常", not errs, errs[:3])

        browser.close()

    print("\n===== 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("❌ 失败项：")
        for f in FAIL:
            print("   - " + f)
        sys.exit(1)
    print("折叠按钮位置 全部通过 ✅")


if __name__ == "__main__":
    main()
