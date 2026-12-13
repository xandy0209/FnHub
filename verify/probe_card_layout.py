#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""卡片布局实测探针（阶段 B 起点）—— 只量不改。

目的
----
老板要求：「系统工具中的卡片调整为与其他标签页中的卡片样式一致，排版、宽度等」。

⚠️ 记忆铁律：**不靠肉眼判断 UI 对齐，必须实测像素**。
   本探针逐个标签页量出 `.card` / `.card > header` / `.card > .body` 的
   真实几何（width / padding / border / radius / margin）与计算样式，
   用数据回答「到底哪里不一致」。

用法：
    FNSTYLE_PORT=19931 python3 verify/probe_card_layout.py [--shot]
"""
import json
import os
import sys

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

# ⚠️ v1.2.46：「主题库」不再是独立标签 ⇒ 它被搬进了「Fnstyle个性化设置」
#    面板内部（#panel-personalize > #panel-themes > #themesCard）
#    ⇒ 标签列表少一个，主题库卡片改由 personalize 页一并量。
TABS = ["personalize", "monitor", "tools"]

# 量一张卡片时关心的选择器
PROBE_JS = r"""
() => {
  const out = [];
  // ⚠️ v1.2.46：主题库卡片住在**嵌套**的 #panel-themes 里
  //    ⇒ 只量「激活面板的直接子卡片」会漏掉它
  //    ⇒ 改成：激活面板 + 它内部所有激活的嵌套面板，一并收集直接子卡片。
  // ⚠️ v1.2.46：主题库卡片住在**嵌套**的 #panel-themes 里
  //    ⇒ 只量「激活面板的直接子卡片」会漏掉它
  //    ⇒ 改成：激活面板 + 它内部所有激活的嵌套面板，一并收集直接子卡片。
  //    ⚠️ 但外层循环必须**跳过嵌套面板自身**（它会被它的父面板收进去）
  //    ⇒ 否则 themesCard 会被量两遍（父面板收一次 + 它自己那轮再收一次）。
  const panels = document.querySelectorAll('.panel');
  panels.forEach(p => {
    if (!p.classList.contains('active')) return;
    // 嵌套面板（父级也是 .panel）⇒ 交给父面板那一轮处理
    if (p.parentElement && p.parentElement.classList.contains('panel')) return;
    const hosts = [p];
    // 收集本面板内部**已激活**的嵌套面板（深度不限）
    p.querySelectorAll('.panel').forEach(np => {
      if (np.classList.contains('active')) hosts.push(np);
    });
    hosts.forEach(host => {
    host.querySelectorAll(':scope > .card').forEach((c, i) => {
      const cs = getComputedStyle(c);
      const r = c.getBoundingClientRect();
      const hdr = c.querySelector(':scope > header');
      const body = c.querySelector(':scope > .body');
      const hs = hdr ? getComputedStyle(hdr) : null;
      const hr = hdr ? hdr.getBoundingClientRect() : null;
      const bs = body ? getComputedStyle(body) : null;
      const br = body ? body.getBoundingClientRect() : null;
      const h2 = c.querySelector(':scope > header h2');
      out.push({
        panel: host.id,
        idx: i,
        cls: c.className,
        card: {
          w: +r.width.toFixed(2), h: +r.height.toFixed(2),
          left: +r.left.toFixed(2),
          padding: cs.padding,
          border: cs.borderTopWidth + ' ' + cs.borderTopStyle + ' ' + cs.borderTopColor,
          radius: cs.borderTopLeftRadius,
          marginBottom: cs.marginBottom,
          marginLeft: cs.marginLeft,
          marginRight: cs.marginRight,
          bg: cs.backgroundColor,
          overflow: cs.overflow,
        },
        header: hdr ? {
          h: +hr.height.toFixed(2), w: +hr.width.toFixed(2),
          padding: hs.padding,
          bg: hs.backgroundColor,
          borderBottom: hs.borderBottomWidth + ' ' + hs.borderBottomStyle,
          display: hs.display,
          gap: hs.gap,
        } : null,
        body: body ? {
          h: +br.height.toFixed(2), w: +br.width.toFixed(2),
          padding: bs.padding,
        } : null,
        h2: h2 ? {
          fontSize: getComputedStyle(h2).fontSize,
          fontWeight: getComputedStyle(h2).fontWeight,
          display: getComputedStyle(h2).display,
          text: (h2.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40),
          rect: (() => {
            const rr = h2.getBoundingClientRect();
            return {w: +rr.width.toFixed(2), h: +rr.height.toFixed(2),
                    left: +rr.left.toFixed(2)};
          })(),
        } : null,
      });
    });
    });   // ← hosts.forEach 闭合
  });
  return JSON.stringify(out);
}
"""

# 全局参照物：容器宽度 / 卡片父级宽度
CTX_JS = r"""
() => {
  const wrap = document.querySelector('.wrap');
  const cs = wrap ? getComputedStyle(wrap) : null;
  const r = wrap ? wrap.getBoundingClientRect() : null;
  return JSON.stringify({
    viewport: {w: innerWidth, h: innerHeight},
    docScrollW: document.documentElement.scrollWidth,
    wrap: wrap ? {
      w: +r.width.toFixed(2),
      maxWidth: cs.maxWidth,
      padding: cs.padding,
      margin: cs.margin,
    } : null,
    bodyZoom: getComputedStyle(document.body).zoom,
  });
}
"""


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
        page.wait_for_timeout(1200)

        ctx = json.loads(page.evaluate(CTX_JS))
        print("== 全局参照 ==")
        print(json.dumps(ctx, ensure_ascii=False, indent=2))

        all_cards = {}
        for tab in TABS:
            page.click('.tab[data-tab="%s"]' % tab)
            page.wait_for_timeout(900)
            data = json.loads(page.evaluate(PROBE_JS))
            all_cards[tab] = data
            print("\n===== 标签页 %s =====" % tab)
            for c in data:
                cd = c["card"]
                print("  [%d] class=%-14s w=%-8s left=%-8s pad=%-28s r=%-8s mb=%s"
                      % (c["idx"], c["cls"], cd["w"], cd["left"], cd["padding"],
                         cd["radius"], cd["marginBottom"]))
                if c["header"]:
                    print("       header h=%-8s w=%-8s pad=%-28s bg=%s border=%s"
                          % (c["header"]["h"], c["header"]["w"],
                             c["header"]["padding"], c["header"]["bg"],
                             c["header"]["borderBottom"]))
                if c["body"]:
                    print("       body   h=%-8s w=%-8s pad=%s"
                          % (c["body"]["h"], c["body"]["w"], c["body"]["padding"]))
                if c["h2"]:
                    print("       h2     fs=%-8s fw=%-6s text=%r"
                          % (c["h2"]["fontSize"], c["h2"]["fontWeight"],
                             c["h2"]["text"]))

        # ---- 差异分析 ----
        print("\n\n===== 差异分析 =====")
        base_tab = "personalize"
        base = all_cards[base_tab][0]["card"] if all_cards.get(base_tab) else None
        if base:
            print("基准 = %s 首张卡片：w=%s pad=%s r=%s mb=%s"
                  % (base_tab, base["w"], base["padding"],
                     base["radius"], base["marginBottom"]))
            for tab in TABS:
                if not all_cards.get(tab):
                    continue
                for c in all_cards[tab]:
                    cd = c["card"]
                    diffs = []
                    if abs(cd["w"] - base["w"]) > 0.5:
                        diffs.append("宽度 %.2f≠%.2f(Δ%.2f)"
                                     % (cd["w"], base["w"], cd["w"] - base["w"]))
                    if cd["padding"] != base["padding"]:
                        diffs.append("padding %s≠%s" % (cd["padding"], base["padding"]))
                    if cd["radius"] != base["radius"]:
                        diffs.append("radius %s≠%s" % (cd["radius"], base["radius"]))
                    if cd["marginBottom"] != base["marginBottom"]:
                        diffs.append("margin-bottom %s≠%s"
                                     % (cd["marginBottom"], base["marginBottom"]))
                    if cd["bg"] != base["bg"]:
                        diffs.append("背景 %s≠%s" % (cd["bg"], base["bg"]))
                    if diffs:
                        print("  ⚠ %s[%d] class=%s：" % (tab, c["idx"], c["cls"]))
                        for d in diffs:
                            print("      - " + d)

        if "--shot" in sys.argv:
            for tab in TABS:
                page.click('.tab[data-tab="%s"]' % tab)
                page.wait_for_timeout(800)
                page.screenshot(path="/tmp/card_%s.png" % tab, full_page=True)
                print("截图 /tmp/card_%s.png" % tab)

        browser.close()

    print("\nJS 错误: %s" % (errors or "无"))


if __name__ == "__main__":
    main()
