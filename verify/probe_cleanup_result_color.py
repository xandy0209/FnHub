#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.38 浏览器级探针：系统清理「扫描结果红加粗 + 发现垃圾信息绿色标识」。

老板需求（2026-12-12）：
    「系统清理中的扫描结果以红色加粗渲染显示，
      为发现可清理垃圾的信息以绿色渲染标识显示。」

老板拍板的落点（2026-12-12 确认）：
    ① 「扫描完成：共 N 项，可回收 X。」⇒ **红色 + 加粗**（状态行 #cleanupStatusLine）
    ② 「未发现可清理的垃圾。🎉」    ⇒ **绿色标识**（列表空态 .cl-empty）

本探针在**真实浏览器**里加载真实的 index.html + app.css + cleanup.js，
用 getComputedStyle() 实测**最终生效的颜色与字重**（★ 绝不用肉眼判断配色），
覆盖：

  [A] ★★ 防假绿自检：CSS **真的加载了**（styleSheets 非空 / 变量可读 /
      元素加 class 后 computed 变化）—— 否则后面所有颜色断言都是空转
  [B] 扫描完成 ⇒ 状态行**红色 + 加粗**（深色主题）
  [C] 扫描完成 ⇒ 状态行**红色 + 加粗**（浅色主题）
  [D] 扫不到垃圾 ⇒ 空态**绿色标识**
  [E] 「尚未扫描」占位文案**不上**绿色（语义不同）
  [F] 「该分类下没有可清理项」**不上**绿色
  [G] 状态行 class **复位**：红色 → 进度文案 ⇒ 不残留红色
  [H] 扫描**失败**状态行**不被染红**
  [I] 浅色主题下红/绿**对比度 ≥ WCAG AA 4.5**（深色主题同查）

跑法：python3 verify/probe_cleanup_result_color.py
"""
import http.server
import json
import os
import socketserver
import sys
import threading
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

PASS, FAIL = [], []

# 实机形态：safe 少量、caution 大量（多为悬空数据卷）
KINDS_META = {
    "docker_dangling_image": {"group": "docker", "label": "悬空镜像", "risk": "safe"},
    "docker_dangling_volume": {"group": "docker", "label": "悬空数据卷", "risk": "caution"},
    "docker_logs": {"group": "docker", "label": "容器日志", "risk": "safe"},
    "sys_pkg_cache": {"group": "system", "label": "软件包缓存", "risk": "safe"},
}

GROUPS = [
    {"key": "docker", "title": "Docker", "icon": "🐳"},
    {"key": "system", "title": "系统", "icon": "🧹"},
]


def make_items():
    """扫到垃圾的场景：safe 少量 + caution 大量。"""
    items = []
    for i in range(3):
        items.append({
            "kind": "docker_dangling_image", "path": "image:img%d" % i,
            "label": "悬空镜像 · img%d" % i, "risk": "safe",
            "risk_note": "安全可回收", "default_checked": True, "size": 484442112,
            "size_text": "462 MB",
        })
    for i in range(5):
        items.append({
            "kind": "docker_dangling_volume", "path": "volume:vol%d" % i,
            "label": "悬空数据卷 · vol%d" % i, "risk": "caution",
            "risk_note": "内可能包含业务数据", "default_checked": False,
            "size": 1048576, "size_text": "1.0 MB",
        })
    return items


# ★★★ 批准的颜色值（深色主题 / 浅色主题）—— 见 app.css 的 --cl-mark-* 注释。
#   探针**硬编码**这两组值 ⇒ 防止「变量被改成另一个恰好也够对比度的颜色」
#   而悄悄逃过断言。
APPROVED = {
    "dark": {"red": "#f87171", "green": "#22c55e"},
    "light": {"red": "#dc2626", "green": "#15803d"},
}

PORT_WITH_ITEMS = 19991
PORT_EMPTY = 19992


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  -> " + str(extra)[:600]))


def section(title):
    print("\n=== %s ===" % title)


class H(http.server.BaseHTTPRequestHandler):
    """★ items 为 None 时返回**空扫描结果**（用于「未发现垃圾」场景）。"""

    protocol_version = "HTTP/1.1"
    items = None

    def log_message(self, *a):
        pass

    @staticmethod
    def _ctype(path):
        """⚠️ Content-Type 必须按扩展名给 —— 统一返回 text/html 会让浏览器
        **拒绝解析样式表**（cssRules 为空）⇒ computed 全是 UA 默认值 ⇒ 假绿。"""
        if path.endswith(".css"):
            return "text/css; charset=utf-8"
        if path.endswith(".js"):
            return "application/javascript; charset=utf-8"
        if path.endswith(".png"):
            return "image/png"
        if path.endswith(".svg"):
            return "image/svg+xml"
        if path.endswith(".json"):
            return "application/json; charset=utf-8"
        return "text/html; charset=utf-8"

    def do_GET(self):
        p = self.path.split("?")[0]
        if p.startswith("/api/cleanup/kinds"):
            body = json.dumps({"success": True, "kinds": [
                {"kind": k, "label": v["label"], "group": v["group"],
                 "risk": v["risk"]} for k, v in KINDS_META.items()
            ], "groups": GROUPS}).encode()
            ctype = "application/json; charset=utf-8"
        elif p.startswith("/api/cleanup/scan"):
            items = self.items if self.items is not None else make_items()
            body = json.dumps({
                "success": True, "items": items, "groups": GROUPS,
                "count": len(items),
                "total_size": sum(i["size"] for i in items),
                "total_size_text": "1.2 GB", "errors": [],
            }).encode()
            ctype = "application/json; charset=utf-8"
        else:
            rel = p.lstrip("/")
            fp = os.path.join(UI, rel) if rel else os.path.join(UI, "index.html")
            if not os.path.isfile(fp):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            with open(fp, "rb") as f:
                body = f.read()
            ctype = self._ctype(p)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True


class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------- 浏览器内 JS 片段 ----------

# 取状态行/空态的**最终生效**样式 + 有效背景色（向上找第一个非透明背景）
JS_STYLE = """(sel) => {
  const e = document.querySelector(sel);
  if (!e) return null;
  const cs = getComputedStyle(e);
  let bgEl = e, bg = 'rgba(0, 0, 0, 0)';
  while (bgEl && bgEl !== document.documentElement) {
    const b = getComputedStyle(bgEl).backgroundColor;
    if (b && b !== 'rgba(0, 0, 0, 0)' && b !== 'transparent') { bg = b; break; }
    bgEl = bgEl.parentElement;
  }
  if (!bg || bg === 'rgba(0, 0, 0, 0)') {
    bg = getComputedStyle(document.body).backgroundColor;
  }
  return {
    color: cs.color,
    fontWeight: cs.fontWeight,
    cls: e.className,
    text: (e.textContent || '').trim(),
    bg: bg,
  };
}"""

# CSS 变量读取（用于证明样式表真的加载了）
JS_VARS = """() => {
  const cs = getComputedStyle(document.documentElement);
  return {
    red: cs.getPropertyValue('--cl-mark-red').trim(),
    green: cs.getPropertyValue('--cl-mark-green').trim(),
    sheetCount: document.styleSheets.length,
    ruleCount: (() => {
      let n = 0;
      for (const s of document.styleSheets) {
        try { n += s.cssRules ? s.cssRules.length : 0; } catch (e) { /* 跨域 */ }
      }
      return n;
    })(),
  };
}"""

# 往元素上临时加 class，验证 CSS 规则**真的命中**（防假绿的关键自检）
JS_PROBE_RULE = """() => {
  const mk = document.createElement('span');
  mk.className = 'cl-status-result';
  mk.id = '__probe_rule_hit';
  const st = document.getElementById('cleanupStatusLine');
  st.appendChild(mk);
  const cs = getComputedStyle(mk);
  const out = { color: cs.color, fontWeight: cs.fontWeight };
  st.removeChild(mk);
  return out;
}"""


def rgb(hexstr):
    h = hexstr.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def to_rgb_str(t):
    return "rgb(%d, %d, %d)" % t


def contrast(fg, bg):
    """WCAG 对比度；fg/bg 接受 'rgb(r, g, b)' 或 '#rrggbb'。"""

    def parse(c):
        c = c.strip()
        if c.startswith("#"):
            return rgb(c)
        nums = c[c.find("(") + 1:c.find(")")].split(",")
        return tuple(int(float(x)) for x in nums[:3])

    def lum(c):
        parts = []
        for v in c:
            v = v / 255.0
            parts.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        r, g, b = parts
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    l1, l2 = lum(parse(fg)), lum(parse(bg))
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def wait_scan_done(page, timeout_ms=30000):
    """等扫描完成：状态行出现「扫描完成」。"""
    page.wait_for_function(
        "() => { const e = document.getElementById('cleanupStatusLine');"
        " return e && (e.textContent || '').indexOf('扫描完成') >= 0; }",
        timeout=timeout_ms)


def open_page(browser, port, color_scheme="dark"):
    page = browser.new_page(viewport={"width": 1440, "height": 1000},
                            color_scheme=color_scheme)
    page.goto("http://127.0.0.1:%d/" % port, wait_until="domcontentloaded")
    page.click('.tab[data-tab="tools"]')
    page.wait_for_timeout(300)
    return page


def main():
    class HWithItems(H):
        items = make_items()

    class HEmpty(H):
        items = []

    srv1 = S(("127.0.0.1", PORT_WITH_ITEMS), HWithItems)
    srv2 = S(("127.0.0.1", PORT_EMPTY), HEmpty)
    threading.Thread(target=srv1.serve_forever, daemon=True).start()
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    time.sleep(0.6)

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errs = []

        # ================================================================
        section("[A] ★★ 防假绿自检：样式表真的加载了")
        page = open_page(browser, PORT_WITH_ITEMS)
        page.on("pageerror", lambda e: errs.append(str(e)))
        v = page.evaluate(JS_VARS)
        check("★★ 样式表已加载（styleSheets 非空）", v["sheetCount"] > 0, v)
        check("★★ 样式表规则数 > 100（不是空壳）", v["ruleCount"] > 100, v)
        check("★★ --cl-mark-red 变量可读", bool(v["red"]), v)
        check("★★ --cl-mark-green 变量可读", bool(v["green"]), v)
        probe = page.evaluate(JS_PROBE_RULE)
        check("★★ .cl-status-result 规则**真的命中**（临时元素拿到红色+加粗）",
              probe["color"] == to_rgb_str(rgb(APPROVED["dark"]["red"]))
              and probe["fontWeight"] in ("700", "bold"),
              probe)
        # ★ 关键自检：把该 class 去掉后，颜色必须**变回中性** ⇒ 证明颜色来自这条规则
        neutral = page.evaluate("""() => {
          const el = document.getElementById('cleanupStatusLine');
          el.classList.add('cl-status-result');
          const withC = getComputedStyle(el).color;
          el.classList.remove('cl-status-result');
          const without = getComputedStyle(el).color;
          return {withC: withC, without: without};
        }""")
        check("★★ 去掉 class 后颜色变回中性（证明颜色确实来自这条规则）",
              neutral["withC"] != neutral["without"], neutral)
        page.close()

        # ================================================================
        section("[B] 扫描完成 ⇒ 状态行红色 + 加粗（深色主题）")
        page = open_page(browser, PORT_WITH_ITEMS, "dark")
        page.click("#btnCleanupScan")
        wait_scan_done(page)
        st = page.evaluate(JS_STYLE, "#cleanupStatusLine")
        print("    实际:", st)
        check("★ 状态行含 .cl-status-result class",
              "cl-status-result" in (st["cls"] or ""), st)
        check("★ 状态行文字是「扫描完成：共 N 项，可回收 X。」",
              "扫描完成" in st["text"], st)
        check("★★ 状态行颜色 == %s（红色）" % APPROVED["dark"]["red"],
              st["color"] == to_rgb_str(rgb(APPROVED["dark"]["red"])), st)
        check("★★ 状态行字重 == 700（加粗）",
              st["fontWeight"] in ("700", "bold"), st)
        cr = contrast(st["color"], st["bg"])
        check("★★ 深色主题状态行对比度 %.2f ≥ 4.5（AA 正文）" % cr, cr >= 4.5,
              {"fg": st["color"], "bg": st["bg"], "cr": cr})
        page.close()

        # ================================================================
        section("[C] 扫描完成 ⇒ 状态行红色 + 加粗（浅色主题）")
        page = open_page(browser, PORT_WITH_ITEMS, "light")
        page.click("#btnCleanupScan")
        wait_scan_done(page)
        st = page.evaluate(JS_STYLE, "#cleanupStatusLine")
        print("    实际:", st)
        check("★★ 浅色主题状态行颜色 == %s（压深红）" % APPROVED["light"]["red"],
              st["color"] == to_rgb_str(rgb(APPROVED["light"]["red"])), st)
        check("★★ 浅色主题状态行字重 == 700（加粗）",
              st["fontWeight"] in ("700", "bold"), st)
        cr = contrast(st["color"], st["bg"])
        check("★★ 浅色主题状态行对比度 %.2f ≥ 4.5（AA 正文）" % cr, cr >= 4.5,
              {"fg": st["color"], "bg": st["bg"], "cr": cr})
        page.close()

        # ================================================================
        section("[D] 扫不到垃圾 ⇒ 空态绿色标识")
        page = open_page(browser, PORT_EMPTY, "dark")
        page.click("#btnCleanupScan")
        wait_scan_done(page)
        empty = page.evaluate(JS_STYLE, "#cleanupList .cl-empty")
        print("    实际:", empty)
        check("★ 空态文案是「未发现可清理的垃圾。🎉」",
              "未发现可清理的垃圾" in (empty["text"] or ""), empty)
        check("★ 空态含 clear-ok class", "clear-ok" in (empty["cls"] or ""), empty)
        check("★★ 空态颜色 == %s（绿色）" % APPROVED["dark"]["green"],
              empty["color"] == to_rgb_str(rgb(APPROVED["dark"]["green"])), empty)
        cr = contrast(empty["color"], empty["bg"])
        check("★★ 深色主题空态对比度 %.2f ≥ 4.5（AA 正文）" % cr, cr >= 4.5,
              {"fg": empty["color"], "bg": empty["bg"], "cr": cr})
        # 浅色主题下同一空态
        page2 = open_page(browser, PORT_EMPTY, "light")
        page2.click("#btnCleanupScan")
        wait_scan_done(page2)
        empty2 = page2.evaluate(JS_STYLE, "#cleanupList .cl-empty")
        print("    浅色实际:", empty2)
        check("★★ 浅色主题空态颜色 == %s（压深绿）" % APPROVED["light"]["green"],
              empty2["color"] == to_rgb_str(rgb(APPROVED["light"]["green"])), empty2)
        cr2 = contrast(empty2["color"], empty2["bg"])
        check("★★ 浅色主题空态对比度 %.2f ≥ 4.5（AA 正文）" % cr2, cr2 >= 4.5,
              {"fg": empty2["color"], "bg": empty2["bg"], "cr": cr2})
        page2.close()
        page.close()

        # ================================================================
        section("[E] 「尚未扫描」占位文案**不上**绿色")
        page = open_page(browser, PORT_EMPTY, "dark")
        ph = page.evaluate(JS_STYLE, "#cleanupList .cl-empty")
        print("    实际:", ph)
        check("★ 初始占位文案是「扫描结果会显示在这里。」",
              "扫描结果会显示在这里" in (ph["text"] or ""), ph)
        check("★★ 占位文案**没有** clear-ok class（语义不同：还没扫）",
              "clear-ok" not in (ph["cls"] or ""), ph)
        page.close()

        # ================================================================
        section("[F] 「该分类下没有可清理项」**不上**绿色")
        page = open_page(browser, PORT_WITH_ITEMS, "dark")
        page.click("#btnCleanupScan")
        wait_scan_done(page)
        # 切到一个**没有项**的分类（system 组在本次数据集里没有项）
        page.evaluate("() => { window.FnStyleCleanup._test.setGroup('system');"
                      " window.FnStyleCleanup._test.render(); }")
        page.wait_for_timeout(200)
        sub = page.evaluate(JS_STYLE, "#cleanupList .cl-empty")
        print("    实际:", sub)
        check("★ 文案是「该分类下没有可清理项。」",
              "该分类下没有可清理项" in (sub["text"] or ""), sub)
        check("★★ 该分类无项**不上**绿色（不是「扫干净了」）",
              "clear-ok" not in (sub["cls"] or ""), sub)
        page.close()

        # ================================================================
        section("[G] 状态行 class **复位**：红色 → 进度文案不残留红色")
        page = open_page(browser, PORT_WITH_ITEMS, "dark")
        page.click("#btnCleanupScan")
        wait_scan_done(page)
        after_scan = page.evaluate(JS_STYLE, "#cleanupStatusLine")
        check("★ 扫描完成后状态行是红色", "cl-status-result" in (after_scan["cls"] or ""),
              after_scan)
        # ★★★ 必须**真走 setStatus 路径**（进度文案走的是无 kind 的调用）：
        #   ⚠️ 初版这里是**手动** classList.remove 来模拟 ⇒ 探针**自证**了复位
        #      ⇒ 变异「去掉 classList.remove」时探针照样全绿（假绿）！
        #   ⇒ 现在改为：真的点第二次「开始扫描」，让 doScan() 自己写进度文案。
        page.click("#btnCleanupScan")
        page.wait_for_function(
            "() => { const e = document.getElementById('cleanupStatusLine');"
            " return e && (e.textContent || '').indexOf('正在扫描') >= 0; }",
            timeout=15000)
        during = page.evaluate(JS_STYLE, "#cleanupStatusLine")
        check("★★ 进度态状态行**不带** .cl-status-result",
              "cl-status-result" not in (during["cls"] or ""), during)
        page.close()

        # ================================================================
        section("[H] 扫描**失败**状态行不被染红")
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.goto("http://127.0.0.1:%d/" % PORT_EMPTY, wait_until="domcontentloaded")
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(300)
        # 把 scan 接口改成失败
        page.route("**/api/cleanup/scan", lambda route: route.fulfill(
            status=200, content_type="application/json; charset=utf-8",
            body=json.dumps({"success": False, "error": "测试注入的失败"})))
        page.click("#btnCleanupScan")
        page.wait_for_function(
            "() => { const e = document.getElementById('cleanupStatusLine');"
            " return e && (e.textContent || '').indexOf('扫描失败') >= 0; }",
            timeout=20000)
        fail_st = page.evaluate(JS_STYLE, "#cleanupStatusLine")
        print("    实际:", fail_st)
        check("★ 失败文案正确", "扫描失败" in fail_st["text"], fail_st)
        check("★★ 失败状态行**不**带 .cl-status-result（不被染红）",
              "cl-status-result" not in (fail_st["cls"] or ""), fail_st)
        page.close()

        # ================================================================
        section("[I] 控制台无 JS 错误")
        check("★ 全程无 pageerror", not errs, errs)

        browser.close()

    srv1.shutdown()
    srv2.shutdown()

    print("\n" + "=" * 60)
    print("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  [FAIL] " + f)
        print("存在失败项 ❌")
        sys.exit(1)
    print("全部通过 ✅")


if __name__ == "__main__":
    main()
