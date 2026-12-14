#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fnOS 原生窗口标题栏注入 行为探针（v1.1.103）。

需求：老板要求（2026-11-30 原话）
  「在该软件的窗口标题栏上增加与私人手册一样的刷新和新标签页打开的能力。」

验证：
  [A] 基础环境 —— mock 出的 fnOS 窗口 chrome + 本页 iframe 都就位（同源）
  [B] 注入结构 —— 标题栏控制组里出现「刷新」「新标签页」两枚按钮
  [C] 插入位置 —— 在「最小化」按钮左侧、且**在控制组内部**（不落到组外）
  [D] 幂等 —— 窗口重排（header 重建）后仍只有 1 份，无游离副本
  [E] 多窗口隔离 —— 同时存在「私人手册」窗口时，按钮**不能**跑到别的窗口
  [F] 行为 —— 点「刷新」真的重载了 iframe；点「新标签页」打开 /app/fnhub/
  [G] 无 JS 异常
  [H] 跨源时**静默放弃**（宁可不注入，也不乱注）

⚠️ 记忆铁律：
   ① 断言要查**行为/产物**，不能只查源码字符串（查源码会假绿）。
   ② 像素断言前必须让元素有**真实几何**（否则 getBoundingClientRect 全 0）。
   ③ 断言必须符合**真实渲染**：
      fnOS 原生控制按钮（最小化/最大化/关闭）是 46×44 的格子，
      但里面的图标只有 12~15px ⇒ 「按钮高度 = 控制组高度」是**错的**，
      真实情况是**图标垂直居中**。本探针按「图标居中 + 按钮有真实宽高」断言。
   ④ 反向验证必须做（撤掉实现 ⇒ 必须 FAIL），见 verify_titlebar_revert.sh。

🔴🔴 harness 必须与 iframe **同源**（2026-11-30 踩过的坑）：
   第一版用 `file://` 打开 harness、iframe 指向 `http://127.0.0.1:19931/`
   ⇒ 跨源 ⇒ iframe 读不到 `window.top.document` ⇒ 注入被安全地放弃
   ⇒ 探针全红。**这是 harness 的错，不是产品的错**（fnOS 桌面与本页同源）。
   ⇒ 现在 harness 与 iframe 都由**同一个本地 http server** 提供 ⇒ 同源。

用法：
    FNHUB_PORT=19931 python3 verify/probe_titlebar_actions.py
"""
import http.server
import os
import re
import socketserver
import subprocess
import sys
import threading
import time

def _safe_unlink(path):
    """删文件；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时文件）。
    """
    try:
        if os.path.exists(path) or os.path.islink(path):
            os.unlink(path)
    except BaseException:
        pass


ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  → %s" % str(extra)[:500]))


def start_server():
    """起一个本地 FnHub 服务（探针要一个真实页面来跑注入脚本）。"""
    env = dict(os.environ)
    env["FNHUB_PORT"] = os.environ.get("FNHUB_PORT", "19931")
    env["FNHUB_UI_DIR"] = UI
    env["FNHUB_BIND"] = "127.0.0.1"
    p = subprocess.Popen([sys.executable, os.path.join(UI, "fnhub_server.py")],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p


# ---------------------------------------------------------------------------
# mock 的 fnOS 窗口 chrome（类名与几何照抄 fnOS 官方 bundle 的真实结构）
#   .trim-ui__app-layout--header        标题栏容器（h=44）
#     .trim-ui__app-layout--header-title 标题文本
#     <div class="flex items-center">     控制按钮组（**真实 fnOS 没有专属类名**）
#       .app-layout-header-minimize  (46×44) .app-layout-header-maximize (46×44) .app-layout-header-close (46×44)
#   ⚠️ 刻意**不给** Tailwind 类（.flex / .items-center / h-full 等）——
#      真实 fnOS 桌面有，探针 harness 没有 ⇒ 实现必须用内联样式保证几何。
#   ⚠️ 组容器在 mock 里叫 `.mock-ctrl-group`（mock-only），**不是** `.ctrl-group`：
#      真实 fnOS 用的是裸 `<div class="flex items-center">`，没有类名钩子。
#      若这里沿用 `.ctrl-group` 会误导后人以为 fnOS 存在该类。
# ---------------------------------------------------------------------------
MOCK_CHROME = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>fnOS 桌面</title>
<style>
  html,body{margin:0;padding:0;font-family:system-ui;background:#2b2b3a;}
  .trim-ui__app-layout{position:absolute;border-radius:10px;background:#fff;
                       box-shadow:0 8px 30px rgba(0,0,0,.4);overflow:hidden;}
  /* ↓↓↓ 2026-11-30 实测：类名与几何照抄 fnOS 官方 bundle（index-*.js）里的
     trim-ui__app-layout--header 渲染代码，**不是**自造的 mock：
       header  : box-border flex h-[44px] w-full shrink-0 cursor-move justify-between
       title   : trim-ui__app-layout--header-title ... flex-1 items-center
       控制组  : <div class="flex items-center">   ← **没有** .ctrl-group！
       按钮    : flex h-full w-base shrink-0 cursor-pointer items-center px-[15px]
                 app-layout-header-minimize / -maximize / -close
     （w-base 由 Tailwind 变量给出，这里用等效的固定宽度 46px 模拟） */
  .trim-ui__app-layout--header{
    height:44px; display:flex; justify-content:space-between; align-items:center;
    padding:0 8px 0 12px; background:#f5f5f7; border-bottom:1px solid #e3e5e8;
    box-sizing:border-box; cursor:move;
  }
  .trim-ui__app-layout--header-title{
    display:flex;align-items:center;overflow:hidden;flex:1;
    padding-left:16px;padding-right:36px;font-size:14px;font-weight:400;color:#1f2329;
  }
  .mock-ctrl-group{display:flex;align-items:center;height:44px;}
  .mock-ctrl-group > div{
    width:46px;height:44px;display:flex;align-items:center;justify-content:center;cursor:pointer;
  }
  .body{height:560px;}
  iframe{width:100%;height:100%;border:0;display:block;}
</style></head>
<body>
  <!-- 窗口一：私人手册（用来验证按钮不会跑到别的窗口） -->
  <div class="trim-ui__app-layout" id="win-pb" style="left:20px;top:20px;width:700px;">
    <div class="trim-ui__app-layout--header">
      <div class="trim-ui__app-layout--header-title">私人手册</div>
      <div class="mock-ctrl-group">
        <div class="app-layout-header-minimize" title="最小化"><svg width="12" height="12"><rect x="1" y="6" width="10" height="1"/></svg></div>
        <div class="app-layout-header-maximize" title="最大化"><svg width="12" height="12"><rect x="1" y="1" width="10" height="10"/></svg></div>
        <div class="app-layout-header-close" title="关闭"><svg width="12" height="12"><path d="M1 1 L11 11 M11 1 L1 11"/></svg></div>
      </div>
    </div>
    <div class="body"></div>
  </div>
  <!-- 窗口二：FnHub（本页要注入的窗口） -->
  <div class="trim-ui__app-layout" id="win-fnhub" style="left:20px;top:520px;width:900px;">
    <div class="trim-ui__app-layout--header">
      <div class="trim-ui__app-layout--header-title">FnHub</div>
      <div class="mock-ctrl-group">
        <div class="app-layout-header-minimize" title="最小化"><svg width="12" height="12"><rect x="1" y="6" width="10" height="1"/></svg></div>
        <div class="app-layout-header-maximize" title="最大化"><svg width="12" height="12"><rect x="1" y="1" width="10" height="10"/></svg></div>
        <div class="app-layout-header-close" title="关闭"><svg width="12" height="12"><path d="M1 1 L11 11 M11 1 L1 11"/></svg></div>
      </div>
    </div>
    <div class="body">
      <iframe id="appframe" src="APP_SRC"></iframe>
    </div>
  </div>
</body></html>
"""


def start_harness_server(html):
    """把 harness HTML 挂到一个临时 http server 上。

    🔴 必须用 http:// 而不是 file:// —— file:// 是跨源的，
       iframe 会读不到 window.top.document ⇒ 注入被放弃 ⇒ 假红。"""
    import tempfile
    tmp = tempfile.mkdtemp(prefix="tbar-")
    with open(os.path.join(tmp, "desk.html"), "w", encoding="utf-8") as f:
        f.write(html)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=tmp, **kw)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def main():
    from playwright.sync_api import sync_playwright

    port = int(os.environ.get("FNHUB_PORT", "19931"))
    base = "http://127.0.0.1:%d" % port

    srv = start_server()
    # harness 与 iframe 同源：两者都用 http://127.0.0.1（不同端口也算跨源！）
    # ⇒ 必须把 iframe 也指到 harness 所在的 host，端口不同时仍跨源。
    #    ⇒ 正解：**让 harness 与页面走同一个 server**。
    #    这里用 harness server 反代不了 FnHub 页面 ⇒ 改为：
    #    harness server 直接 serve FnHub 的 index.html（软链过去）。
    harness_dir = os.path.join(ROOT, "verify", ".tbar_harness")
    os.makedirs(harness_dir, exist_ok=True)
    with open(os.path.join(harness_dir, "desk.html"), "w", encoding="utf-8") as f:
        f.write(MOCK_CHROME.replace("APP_SRC", "/index.html"))

    # 把 FnHub 页面本体拷进 harness 目录 ⇒ 同一 server、同一 origin
    import shutil
    for name in ("index.html",):
        shutil.copy(os.path.join(UI, name), os.path.join(harness_dir, name))
    if os.path.isdir(os.path.join(UI, "static")):
        dst = os.path.join(harness_dir, "static")
        if os.path.islink(dst) or os.path.isfile(dst):
            _safe_unlink(dst)
        shutil.copytree(os.path.join(UI, "static"), dst, dirs_exist_ok=True)
    if os.path.isdir(os.path.join(UI, "images")):
        shutil.copytree(os.path.join(UI, "images"),
                        os.path.join(harness_dir, "images"), dirs_exist_ok=True)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=harness_dir, **kw)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    hport = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    hbase = "http://127.0.0.1:%d" % hport

    try:
        time.sleep(3)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1200})
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.goto(hbase + "/desk.html", wait_until="networkidle")
            page.wait_for_timeout(3000)

            # ---------------- [A] 基础环境 ----------------
            print("=== [A] 基础环境 ===")
            n_win = page.evaluate(
                "() => document.querySelectorAll('.trim-ui__app-layout--header').length")
            check("[A] mock 出 2 个窗口标题栏", n_win == 2, "实际 %s" % n_win)

            frame_ok = page.evaluate("""() => {
              const f = document.querySelector('#appframe');
              if (!f) return 'NO_IFRAME';
              try {
                const d = f.contentDocument;
                return d ? 'OK' : 'NO_DOC';
              } catch(e) { return 'CROSS_ORIGIN: ' + e.name; }
            }""")
            check("[A] iframe 与顶层同源（可读 contentDocument）",
                  frame_ok == "OK", frame_ok)

            page_inject = page.evaluate("""() => {
              const f = document.querySelector('#appframe');
              try {
                return !!(f.contentWindow && f.contentWindow.document
                          && f.contentWindow.document.querySelector(
                            'script[src*="titlebar-actions"]'));
              } catch(e) { return false; }
            }""")
            check("[A] iframe 内已加载 titlebar-actions.js", page_inject is True,
                  page_inject)

            # ---------------- [B] 注入结构 ----------------
            print("=== [B] 注入结构 ===")
            st = page.evaluate("""() => {
              const wins = [...document.querySelectorAll('.trim-ui__app-layout--header')];
              const out = {};
              for (const h of wins) {
                const title = h.querySelector('.trim-ui__app-layout--header-title');
                const t = title ? title.textContent.trim() : '';
                const zone = h.querySelector('.mock-ctrl-group');
                const acts = zone ? zone.querySelectorAll('[data-fnhub-actions]') : [];
                const wrap = zone ? zone.querySelector('#__fnhub_titlebar_actions__') : null;
                const btns = wrap ? [...wrap.children].map(b => {
                  // ★ v1.1.104：按钮改为「图标 + 文字」，采集文字标签与间距
                  // ★ v1.1.107：图标从 15px SVG 改为 13px Unicode 字符（与私人手册同款）
                  //    ⇒ 图标是 button 的**第一个 span**，文字标签是第二个 span
                  const spans = [...b.children].filter(c => c.tagName === 'SPAN');
                  const iconEl = spans[0] || null;
                  const labelEl = spans[1] || null;
                  const lr = labelEl ? labelEl.getBoundingClientRect() : null;
                  const ir = iconEl ? iconEl.getBoundingClientRect() : null;
                  const ics = iconEl ? getComputedStyle(iconEl) : null;
                  return {
                    title: b.getAttribute('title'),
                    hasIcon: !!iconEl,
                    iconCh: iconEl ? iconEl.textContent : '',
                    iconFontSize: ics ? ics.fontSize : '',
                    iconLineHeight: ics ? ics.lineHeight : '',
                    hasSvg: !!b.querySelector('svg'),
                    label: labelEl ? labelEl.textContent : '',
                    labelFontSize: labelEl ? getComputedStyle(labelEl).fontSize : '',
                    labelWhiteSpace: labelEl ? getComputedStyle(labelEl).whiteSpace : '',
                    svgW: ir ? +ir.width.toFixed(2) : 0,
                    svgH: ir ? +ir.height.toFixed(2) : 0,
                    gap: (lr && ir) ? +(lr.left - ir.right).toFixed(2) : null,
                    w: +b.getBoundingClientRect().width.toFixed(2),
                    h: +b.getBoundingClientRect().height.toFixed(2),
                  };
                }) : [];
                out[t] = {count: acts.length, hasWrap: !!wrap, btns: btns,
                          zoneChildren: zone ? zone.children.length : 0};
              }
              return out;
            }""")

            fs = st.get("FnHub") or {}
            check("[B] FnHub 窗口有注入容器", fs.get("hasWrap") is True, st)
            check("[B] 注入容器只有 1 份", fs.get("count") == 1, st)
            btns = fs.get("btns") or []
            check("[B] 恰好 2 枚按钮", len(btns) == 2, btns)
            titles = [b.get("title") for b in btns]
            check("[B] 按钮含「重新加载」", "重新加载" in titles, titles)
            check("[B] 按钮含「在浏览器新标签页打开」",
                  "在浏览器新标签页打开" in titles, titles)
            check("[B] 两按钮都带字符图标（非 SVG）",
                  all(b.get("hasIcon") and not b.get("hasSvg") for b in btns), btns)
            check("[B] 图标字符为 ↻ / ↗（与私人手册同款，U+21BB / U+2197）",
                  [b.get("iconCh") for b in btns] == ["↻", "↗"],
                  [b.get("iconCh") for b in btns])
            check("[B] 图标 13px（与私人手册一致）",
                  all(b.get("iconFontSize") == "13px" for b in btns),
                  [(b.get("iconCh"), b.get("iconFontSize")) for b in btns])

            # ★ v1.1.104：按钮必须是「图标 + 文字」（老板实机截图要求与私人手册同款）
            labels = [b.get("label") for b in btns]
            check("[B] 两按钮都有文字标签", all(l for l in labels), labels)
            check("[B] 文字标签为「刷新」「新标签页」",
                  labels == ["刷新", "新标签页"], labels)
            check("[B] 文字 13px（与私人手册一致）",
                  all(b.get("labelFontSize") == "13px" for b in btns),
                  [(b.get("label"), b.get("labelFontSize")) for b in btns])
            check("[B] 文字不换行（nowrap）",
                  all(b.get("labelWhiteSpace") == "nowrap" for b in btns),
                  [(b.get("label"), b.get("labelWhiteSpace")) for b in btns])
            check("[B] 图标与文字间距 4px",
                  all(b.get("gap") is not None and abs(b["gap"] - 4) <= 0.6 for b in btns),
                  [(b.get("label"), b.get("gap")) for b in btns])
            check("[B] 图标渲染高度 ≤ 14px（13px 字号，不得回退成 15px SVG）",
                  all((b.get("svgH") or 0) <= 14.5 for b in btns),
                  [(b.get("iconCh"), b.get("svgH")) for b in btns])

            # ★ 像素断言前必须确认有真实几何
            real_geo = all((b.get("w") or 0) > 0 and (b.get("h") or 0) > 0 for b in btns)
            check("[B] 按钮有真实几何（宽高 > 0）", real_geo, btns)

            # ---------------- [C] 插入位置 ----------------
            print("=== [C] 插入位置 ===")
            pos = page.evaluate("""() => {
              const h = [...document.querySelectorAll('.trim-ui__app-layout--header')]
                .find(x => (x.querySelector('.trim-ui__app-layout--header-title')||{}).textContent
                          && x.querySelector('.trim-ui__app-layout--header-title').textContent.trim()==='FnHub');
              if (!h) return {err:'NO_HEADER'};
              const zone = h.querySelector('.mock-ctrl-group');
              const wrap = zone.querySelector('#__fnhub_titlebar_actions__');
              if (!wrap) return {err:'NO_WRAP'};
              const kids = [...zone.children];
              const wi = kids.indexOf(wrap);
              const min = zone.querySelector('.app-layout-header-minimize');
              const mi = min ? kids.indexOf(min) : -1;
              const close = zone.querySelector('.app-layout-header-close');
              const ci = close ? kids.indexOf(close) : -1;
              const wr = wrap.getBoundingClientRect();
              const mr = min ? min.getBoundingClientRect() : null;
              const zr = zone.getBoundingClientRect();
              // 每个按钮的图标是否在控制组内垂直居中
              // ★ v1.1.107：图标从 SVG 改为 Unicode 字符 span
              //    ⇒ 不能再用 querySelector('svg') 取，改取按钮内第一个 span
              const icons = [...wrap.children].map(b => {
                const r = b.getBoundingClientRect();
                const spans = [...b.children].filter(c => c.tagName === 'SPAN');
                const ic = spans[0] || null;
                const sr = ic ? ic.getBoundingClientRect() : null;
                return {btnTop:+r.top.toFixed(2), btnH:+r.height.toFixed(2),
                        icoH: sr ? +sr.height.toFixed(2) : 0,
                        icoMid: sr ? +((sr.top+sr.bottom)/2).toFixed(2) : 0,
                        w:+r.width.toFixed(2)};
              });
              return {
                insideZone: zone.contains(wrap),
                wrapIdx: wi, minIdx: mi, closeIdx: ci, total: kids.length,
                wrapRight: +wr.right.toFixed(2),
                wrapLeft: +wr.left.toFixed(2),
                minLeft: mr ? +mr.left.toFixed(2) : null,
                wrapH: +wr.height.toFixed(2),
                zoneH: +zr.height.toFixed(2),
                zoneTop: +zr.top.toFixed(2),
                zoneBottom: +zr.bottom.toFixed(2),
                icons: icons,
              };
            }""")
            check("[C] 按钮在控制组**内部**", pos.get("insideZone") is True, pos)
            check("[C] 位于「最小化」按钮左侧",
                  (pos.get("minIdx") is not None and
                   pos.get("wrapIdx", 99) < pos.get("minIdx", -1)), pos)
            check("[C] 位于「关闭」按钮左侧",
                  (pos.get("closeIdx") is not None and
                   pos.get("wrapIdx", 99) < pos.get("closeIdx", -1)), pos)
            check("[C] 右边界 ≤ 最小化按钮左边界（视觉在左）",
                  (pos.get("minLeft") is not None and pos.get("wrapRight") is not None and
                   pos.get("wrapRight") <= pos.get("minLeft") + 0.5), pos)
            # ✅ 真实几何：按钮高度 = 控制组高度（同高），图标垂直居中
            check("[C] 按钮组与控制组同高（差 ≤ 1px）",
                  abs((pos.get("wrapH") or 0) - (pos.get("zoneH") or 0)) <= 1.0, pos)
            icons = pos.get("icons") or []
            centered = all(
                abs((ic.get("icoMid") or 0) - (ic.get("btnTop") or 0)
                    - (ic.get("btnH") or 0) / 2) <= 1.5 for ic in icons)
            check("[C] 图标在按钮内垂直居中（偏差 ≤ 1.5px）", centered and len(icons) == 2,
                  icons)

            # ---------------- [D] 幂等 ----------------
            print("=== [D] 幂等 ===")
            # D1 重复触发注入
            page.evaluate("""() => {
              const ev = new Event('DOMContentLoaded');
              document.dispatchEvent(ev);
            }""")
            page.wait_for_timeout(1200)
            d = page.evaluate("""() => {
              const h = [...document.querySelectorAll('.trim-ui__app-layout--header')]
                .find(x => x.querySelector('.trim-ui__app-layout--header-title')
                          && x.querySelector('.trim-ui__app-layout--header-title').textContent.trim()==='FnHub');
              const zone = h.querySelector('.mock-ctrl-group');
              return {
                inZone: zone.querySelectorAll('#__fnhub_titlebar_actions__').length,
                anywhere: document.querySelectorAll('#__fnhub_titlebar_actions__').length,
                stray: document.querySelectorAll('[data-fnhub-actions]').length,
              };
            }""")
            check("[D] 重复触发后仍只有 1 份", d.get("inZone") == 1, d)
            check("[D] 文档中无游离副本", d.get("anywhere") == 1, d)

            # D2 模拟窗口重排：header 被重建 ⇒ 按钮应被重新注入
            page.evaluate("""() => {
              const h = [...document.querySelectorAll('.trim-ui__app-layout--header')]
                .find(x => x.querySelector('.trim-ui__app-layout--header-title')
                          && x.querySelector('.trim-ui__app-layout--header-title').textContent.trim()==='FnHub');
              const zone = h.querySelector('.mock-ctrl-group');
              // 模拟「窗口被拖动 → header 重建」：删掉控制组里的按钮
              const w = zone.querySelector('#__fnhub_titlebar_actions__');
              if (w) w.remove();
            }""")
            page.wait_for_timeout(1500)
            d2 = page.evaluate("""() => {
              const h = [...document.querySelectorAll('.trim-ui__app-layout--header')]
                .find(x => x.querySelector('.trim-ui__app-layout--header-title')
                          && x.querySelector('.trim-ui__app-layout--header-title').textContent.trim()==='FnHub');
              const zone = h.querySelector('.mock-ctrl-group');
              return {
                inZone: zone.querySelectorAll('#__fnhub_titlebar_actions__').length,
                anywhere: document.querySelectorAll('#__fnhub_titlebar_actions__').length,
              };
            }""")
            check("[D] header 重建后自动重新注入", d2.get("inZone") == 1, d2)
            check("[D] 重建后全文档仍只有 1 份", d2.get("anywhere") == 1, d2)

            # ---------------- [E] 多窗口隔离 ----------------
            print("=== [E] 多窗口隔离 ===")
            e = page.evaluate("""() => {
              const wins = [...document.querySelectorAll('.trim-ui__app-layout--header')];
              const pb = wins.find(x => x.querySelector('.trim-ui__app-layout--header-title')
                                    && x.querySelector('.trim-ui__app-layout--header-title').textContent.trim()==='私人手册');
              if (!pb) return {err:'NO_PB'};
              const zone = pb.querySelector('.mock-ctrl-group');
              return {
                pbZoneCount: zone.querySelectorAll('[data-fnhub-actions]').length,
                pbAnywhere: pb.querySelectorAll('[data-fnhub-actions]').length,
                docTotal: document.querySelectorAll('[data-fnhub-actions]').length,
              };
            }""")
            check("[E] 私人手册窗口未被注入", e.get("pbZoneCount") == 0, e)
            check("[E] 全文档只有 FnHub 窗口那 1 份", e.get("docTotal") == 1, e)

            # ---------------- [F] 行为 ----------------
            print("=== [F] 行为 ===")
            # F1 刷新按钮 → iframe 真的重载（用 load 事件计数，不用 monkey-patch location）
            page.evaluate("""() => {
              window.__loads = 0;
              const f = document.querySelector('#appframe');
              f.addEventListener('load', () => { window.__loads++; });
            }""")
            page.wait_for_timeout(300)
            n_before = page.evaluate("() => window.__loads")
            f_click = page.evaluate("""() => {
              const wrap = document.querySelector('#__fnhub_titlebar_actions__');
              const btn = wrap ? [...wrap.children].find(
                        b => b.getAttribute('title')==='重新加载') : null;
              if (!btn) return {err:'NO_RELOAD_BTN'};
              btn.click();
              return {clicked:true};
            }""")
            check("[F] 找到「重新加载」按钮", f_click.get("clicked") is True, f_click)
            page.wait_for_timeout(2500)
            n_after = page.evaluate("() => window.__loads")
            check("[F] 「刷新」按钮真的重载了 iframe（load 事件 +1）",
                  (n_after - n_before) >= 1, {"before": n_before, "after": n_after})

            # 刷新后按钮应仍存在（重新注入没坏）
            d3 = page.evaluate("""() => {
              const h = [...document.querySelectorAll('.trim-ui__app-layout--header')]
                .find(x => x.querySelector('.trim-ui__app-layout--header-title')
                          && x.querySelector('.trim-ui__app-layout--header-title').textContent.trim()==='FnHub');
              const zone = h.querySelector('.mock-ctrl-group');
              return zone.querySelectorAll('#__fnhub_titlebar_actions__').length;
            }""")
            check("[F] 刷新后按钮仍在（1 份）", d3 == 1, d3)

            # F2 新标签页 → 真实弹出新页，URL = /app/fnhub/
            # ⚠️ realm 陷阱（2026-11-30 踩过）：
            #    按钮 handler 的脚本跑在 **iframe realm** ⇒ handler 里的
            #    `window` 是 iframe 的 window，不是顶层的。
            #    而 <a> 元素是用 **顶层文档** 创建的 ⇒ 它的原型在顶层 realm。
            #    ⇒ 两个 realm 都要打桩，才能既抓 window.open 又抓 <a>.click。
            #
            # ⚠️⚠️ 真实 popup 必须**在不打桩时**测：
            #    打桩会拦掉 <a>.click 的原生行为 ⇒ 浏览器不会真的开页。
            #    ⇒ 分两步：① 不打桩 → 抓真实 popup；② 再打桩 → 抓 href/target。
            popups = []
            page.on("popup", lambda p: popups.append(p))
            # ① 真实点击（不打桩）
            page.evaluate("""() => {
              const w = document.getElementById('__fnhub_titlebar_actions__');
              const btn = [...w.children].find(
                        b => b.getAttribute('title')==='在浏览器新标签页打开');
              if (btn) btn.click();
            }""")
            page.wait_for_timeout(2500)
            check("[F] 浏览器真的弹出新标签页", len(popups) >= 1,
                  {"popups": len(popups)})
            if popups:
                purl = popups[0].url
                check("[F] 新标签页 URL = .../app/fnhub/",
                      purl.rstrip("/").endswith("/app/fnhub"), purl)
                for p in popups:
                    try:
                        p.close()
                    except Exception:
                        pass

            # ② 打桩抓 href / target（验证实现细节）
            f2 = page.evaluate("""() => {
              const wrap = document.querySelector('#__fnhub_titlebar_actions__');
              const btn = wrap ? [...wrap.children].find(
                        b => b.getAttribute('title')==='在浏览器新标签页打开') : null;
              if (!btn) return {err:'NO_TAB_BTN'};
              const calls = [];
              // ① iframe realm：抓 window.open
              try {
                const fw = document.querySelector('#appframe').contentWindow;
                const origOpen = fw.open;
                fw.open = function(url, target, feats){
                  calls.push({via:'open', url: String(url),
                              target: target, feats: feats});
                  return null;
                };
              } catch(e) { calls.push({via:'setup_err', err:String(e)}); }
              // ② 顶层 realm：抓 <a>.click（元素由顶层文档创建）
              const origClick = HTMLAnchorElement.prototype.click;
              HTMLAnchorElement.prototype.click = function(){
                calls.push({via:'anchor', href: this.getAttribute('href'),
                            target: this.getAttribute('target'),
                            rel: this.getAttribute('rel')});
              };
              btn.click();
              return {calls: calls};
            }""")
            page.wait_for_timeout(2500)
            calls = f2.get("calls") or []
            hrefs = [c.get("href") for c in calls]
            targets = [c.get("target") for c in calls]
            check("[F] 「新标签页」指向 /app/fnhub/", "/app/fnhub/" in hrefs, f2)
            check("[F] 以 _blank 打开", "_blank" in targets, f2)
            check("[F] 用的是 <a> 链接而非 window.open（避开弹窗拦截）",
                  any(c.get("via") == "anchor" for c in calls)
                  and not any(c.get("via") == "open" for c in calls), f2)

            # ---------------- [G] 无 JS 异常 ----------------
            print("=== [G] 无 JS 异常 ===")
            real_errs = [x for x in errs if "favicon" not in x.lower()]
            check("[G] 页面无 JS 异常", len(real_errs) == 0, real_errs[:3])

            # ---------- [F3] ★ 跨 realm 回归（2026-11-30 实测的真 bug）----------
            # 现象：点一次「刷新」后，iframe realm 被销毁并重建，
            #       但顶层文档里旧按钮节点还活着（节点属顶层 realm，
            #       闭包属**已销毁**的旧 realm）⇒ 再点「新标签页」静默失效。
            #       根因：旧实现只判「同 id 已存在就跳过」⇒ 不重建。
            # 修复：realm 令牌（data-fnhub-realm）不匹配 ⇒ 整组重建。
            print("=== [F3] 刷新后按钮仍可点击（跨 realm 回归）===")
            page.evaluate("""() => {
              const w = document.getElementById('__fnhub_titlebar_actions__');
              if (w) [...w.children].forEach((c,i) => c.setAttribute('data-dbg','btn'+i));
            }""")
            # 再点一次「刷新」→ iframe realm 被销毁重建
            page.evaluate("""() => {
              const w = document.getElementById('__fnhub_titlebar_actions__');
              const b = [...w.children].find(x => x.getAttribute('title')==='重新加载');
              b.click();
            }""")
            page.wait_for_timeout(3000)
            rebuilt = page.evaluate("""() => {
              const w = document.getElementById('__fnhub_titlebar_actions__');
              if (!w) return {err:'NO_WRAP'};
              return {
                count: document.querySelectorAll('#__fnhub_titlebar_actions__').length,
                dbg: [...w.children].map(c => c.getAttribute('data-dbg')),
                realm: w.getAttribute('data-fnhub-realm'),
              };
            }""")
            check("[F3] 刷新后按钮组仍只有 1 份",
                  rebuilt.get("count") == 1, rebuilt)
            check("[F3] 刷新后按钮**节点已重建**（旧 realm 的已丢弃）",
                  all(x is None for x in (rebuilt.get("dbg") or []))
                  or rebuilt.get("dbg") == [None, None], rebuilt)
            check("[F3] realm 令牌存在", bool(rebuilt.get("realm")), rebuilt)

            # 关键：刷新后再点「新标签页」，必须依然有效
            calls2 = page.evaluate("""() => {
              const calls = [];
              const w = document.getElementById('__fnhub_titlebar_actions__');
              if (!w) return {calls: calls, err:'NO_WRAP'};
              const btn = [...w.children].find(
                        b => b.getAttribute('title')==='在浏览器新标签页打开');
              if (!btn) return {calls: calls, err:'NO_BTN'};
              const origClick = HTMLAnchorElement.prototype.click;
              HTMLAnchorElement.prototype.click = function(){
                calls.push({via:'anchor', href: this.getAttribute('href'),
                            target: this.getAttribute('target')});
              };
              const fw = document.querySelector('#appframe').contentWindow;
              const origOpen = fw.open;
              fw.open = function(u,t,f){ calls.push({via:'open', url:String(u)}); return null; };
              let err = null;
              try { btn.click(); } catch(e) { err = String(e); }
              HTMLAnchorElement.prototype.click = origClick;
              fw.open = origOpen;
              return {calls: calls, err: err};
            }""")
            c2 = calls2.get("calls") or []
            check("[F3] ★ 刷新后「新标签页」依然有效（跨 realm 修复）",
                  "/app/fnhub/" in [x.get("href") for x in c2], calls2)
            # 再点一次「刷新」，同样不能坏
            page.evaluate("""() => {
              const w = document.getElementById('__fnhub_titlebar_actions__');
              const b = [...w.children].find(x => x.getAttribute('title')==='重新加载');
              b.click();
            }""")
            page.wait_for_timeout(3000)
            calls3 = page.evaluate("""() => {
              const calls = [];
              const w = document.getElementById('__fnhub_titlebar_actions__');
              if (!w) return {calls: calls, err:'NO_WRAP'};
              const btn = [...w.children].find(
                        b => b.getAttribute('title')==='在浏览器新标签页打开');
              if (!btn) return {calls: calls, err:'NO_BTN'};
              const origClick = HTMLAnchorElement.prototype.click;
              HTMLAnchorElement.prototype.click = function(){
                calls.push({href: this.getAttribute('href')});
              };
              try { btn.click(); } catch(e) { calls.push({err:String(e)}); }
              HTMLAnchorElement.prototype.click = origClick;
              return {calls: calls};
            }""")
            check("[F3] ★ 连续两次刷新后依然有效",
                  "/app/fnhub/" in [x.get("href") for x in (calls3.get("calls") or [])],
                  calls3)

            page.screenshot(path="/tmp/fnhub_titlebar.png", full_page=True)
            browser.close()

        # ---------------- [H] 跨源时静默放弃 ----------------
        print("=== [H] 跨源时静默放弃 ===")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errs2 = []
            page.on("pageerror", lambda e: errs2.append(str(e)))
            # harness 用 file://（跨源），iframe 指向 http ⇒ 必然跨源
            import tempfile
            fd, fpath = tempfile.mkstemp(suffix=".html")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(MOCK_CHROME.replace("APP_SRC", base + "/"))
            page.goto("file://" + fpath, wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            h = page.evaluate("""() => ({
              total: document.querySelectorAll('[data-fnhub-actions]').length,
              err: (() => { try {
                  const f = document.querySelector('#appframe');
                  return f.contentDocument ? 'SAME_ORIGIN' : 'CROSS';
                } catch(e){ return 'CROSS'; } })(),
            })""")
            check("[H] 跨源场景下确实跨源（前提成立）",
                  h.get("err") == "CROSS", h)
            check("[H] 跨源时不乱注入（0 个按钮）", h.get("total") == 0, h)
            real2 = [x for x in errs2 if "favicon" not in x.lower()
                     and "SecurityError" not in x]
            check("[H] 跨源不抛未捕获异常", len(real2) == 0, real2[:3])
            browser.close()
            _safe_unlink(fpath)

        # ---------------- [I] 内容页顶栏无「↗ 在新页面打开」（v1.1.104） ----------------
        # 老板要求：标题栏已有「新标签页」，内容页右上角的 ↗ 箭头重复了 ⇒ 去掉
        print("=== [I] 内容页顶栏已移除 ↗ 箭头 ===")
        # ⚠️ 必须自己开一个 sync_playwright 上下文 ——
        #    [H] 段的 pw 出了 with 块就失效（Event loop is closed）。
        with sync_playwright() as pw2:
            browser2 = pw2.chromium.launch(
                executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                headless=True)
            pg2 = browser2.new_page(viewport={"width": 1440, "height": 1000})
            pg2.goto(f"http://127.0.0.1:{hport}/index.html")
            pg2.wait_for_timeout(600)
            i_st = pg2.evaluate("""() => {
              const btn = document.querySelector('#tbOpenExternal');
              const topbar = document.querySelector('#topbarUpdate');
              return {
                hasBtn: !!btn,
                btnIds: [...document.querySelectorAll('.topbar-right button')]
                          .map(x => x.id),
                extIco: document.querySelectorAll('.ext-ico').length,
                // 「在新页面打开」这行文案不该再出现在顶栏
                // ⚠️ 图标按钮没有文字节点 ⇒ textContent 抓不到 title ⇒ 一起查
                topbarText: topbar ? topbar.textContent.replace(/\\s+/g,' ').trim() : '',
                topbarTitles: topbar
                  ? [...topbar.querySelectorAll('button')].map(b => b.getAttribute('title') || '')
                  : [],
                checkBtn: !!document.querySelector('#tbCheckUpdate'),
                verPill: (document.querySelector('#verPill')||{}).textContent || '',
              };
            }""")
            check("[I] 顶栏不再有 #tbOpenExternal 按钮",
                  i_st.get("hasBtn") is False, i_st)
            check("[I] 顶栏只剩「检查更新」一个按钮",
                  i_st.get("btnIds") == ["tbCheckUpdate"], i_st.get("btnIds"))
            check("[I] 页面内不再有 .ext-ico 图标",
                  i_st.get("extIco") == 0, i_st.get("extIco"))
            check("[I] 「检查更新」按钮仍在（没误删）",
                  i_st.get("checkBtn") is True, i_st)
            check("[I] 顶栏文案里无「在新页面打开」",
                  "在新页面打开" not in i_st.get("topbarText", ""),
                  i_st.get("topbarText"))
            check("[I] 顶栏按钮的 title 里无「在新页面打开」",
                  not any("在新页面打开" in t for t in i_st.get("topbarTitles", [])),
                  i_st.get("topbarTitles"))
            # ⚠️ 版本胶囊期望值**从 manifest 动态读**，不写死版本号。
            #   写死 ⇒ 每升一版都要改探针，漏改就假红（v1.1.104 时已踩过一次：
            #   本行写死 v1.1.104，v1.1.105 发布后立刻报假红）。
            import re as _re
            _mf = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "manifest")
            _expect_ver = ""
            try:
                with open(_mf, encoding="utf-8") as _fh:
                    for _ln in _fh:
                        if _ln.startswith("version"):
                            _m = _re.search(r"=\s*([0-9.]+)", _ln)
                            if _m:
                                _expect_ver = "v" + _m.group(1)
                            break
            except Exception:
                pass
            check("[I] 版本胶囊显示 %s（与 manifest 一致）" % (_expect_ver or "?"),
                  bool(_expect_ver) and i_st.get("verPill") == _expect_ver,
                  i_st.get("verPill"))
            # ★ JS 里不能再有 tbOpenExternal 的**实际绑定**。
            #   ⚠️ 不能用「全文不含该字符串」断言 —— 源码注释里复述变更记录是正常的
            #      （这正是「源码全文匹配必假红」的坑）⇒ 只查真正的 DOM 绑定语句。
            src2 = pg2.evaluate("""async () => {
              const r = await fetch('/static/js/app.js');
              return await r.text();
            }""")
            # 真正的绑定形态：$('#tbOpenExternal') / getElementById('tbOpenExternal')
            #   ⇒ 用「紧跟选择器调用」的形态匹配，避免误伤注释里的裸字符串
            binding = re.search(r"""(?:\$|querySelector|getElementById)\s*\(?\s*['"][^'"]*tbOpenExternal""",
                                 src2)
            check("[I] app.js 里已无 tbOpenExternal 的 DOM 绑定",
                  binding is None, binding.group(0) if binding else None)
            browser2.close()
    finally:
        srv.terminate()
        try:
            httpd.shutdown()
        except Exception:
            pass

    print("\n===== 结果 =====")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED:", f)
        sys.exit(1)
    print("标题栏注入 全部通过 ✅  截图：/tmp/fnhub_titlebar.png")


if __name__ == "__main__":
    main()
