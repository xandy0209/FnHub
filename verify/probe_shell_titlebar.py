#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""承载页标题栏注入 —— 多窗口归属正确性探针（★ 2026-11-29 老板实测反馈驱动）

老板反馈原文：
    「第一次打开如图…关闭软件再打开后如图…请核实修正」
    图1：OpenList 窗口标题栏**有**「刷新 / 新标签页」，FnHub 窗口**空**
    图2：反过来 —— FnHub 窗口**有**按钮，OpenList 窗口**空**

根因：老实现用 `window.top.document.querySelector('.trim-ui__app-layout--header')`
      取的是**整个文档里第一个** header。fnOS 桌面多窗口并存时，
      哪个窗口的 iframe 先执行 / DOM 里谁排前面都是不确定的
      ⇒ 按钮被注入到**别的窗口**的标题栏。

本探针模拟 fnOS 桌面：**一个顶层文档里同时开两个应用窗口**，
每个窗口各有自己的 header 与 iframe；承载页跑在其中一个 iframe 里。
断言：按钮**必须**出现在自己所属窗口的 header 里，且**绝不能**出现在另一个窗口。

跑法：python3 verify/probe_shell_titlebar.py
"""
import json
import os
import re
import sys
import tempfile

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
sys.path.insert(0, os.path.join(ROOT, "app", "ui"))

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  " + str(extra)[:400]))


def render_shell(appname, title, target, port=5244, lan_hosts=None):
    """渲染承载页 HTML（取真实生产代码，保证探针与线上同源）。"""
    import docker_desktop as dd
    return dd.SHELL_HTML.format(
        title=title, target=target, appname=appname,
        target_js=json.dumps(target), title_js=json.dumps(title),
        port_js=json.dumps(int(port)),
        lan_hosts_js=json.dumps(list(lan_hosts or [])))


# ---------------------------------------------------------------------------
# 模拟 fnOS 桌面：顶层文档 + 两个应用窗口（各自 header + iframe）
# ---------------------------------------------------------------------------
FNOS_DESK_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>fnOS 桌面</title>
<style>
  body {{ margin:0; font-family:sans-serif; background:#2b2b3a; }}
  .trim-ui__app-layout {{ position:absolute; border-radius:10px; background:#fff;
                         box-shadow:0 8px 30px rgba(0,0,0,.4); overflow:hidden; }}
  .trim-ui__app-layout--header {{ height:44px; display:flex; justify-content:space-between;
                                  align-items:center; padding:0 8px 0 12px; background:#f5f5f7; }}
  .trim-ui__app-layout--header-title {{ display:flex; align-items:center; gap:8px; font-size:14px; }}
  .ctrl {{ display:flex; align-items:center; }}
  .ctrl > div {{ width:46px; height:44px; display:flex; align-items:center; justify-content:center; }}
  .body {{ height:300px; }}
</style></head>
<body>
<div id="winA" class="trim-ui__app-layout" style="left:20px;top:20px;width:640px;">
  <div class="trim-ui__app-layout--header">
    <div class="trim-ui__app-layout--header-title"><span>LunaTV</span></div>
    <div class="ctrl">
      <div id="aMin"><svg width="12" height="12"><rect x="1" y="6" width="10" height="1"/></svg></div>
      <div id="aMax"><svg width="12" height="12"><rect x="1" y="1" width="10" height="10"/></svg></div>
      <div id="aClose"><svg width="12" height="12"><path d="M1 1 L11 11 M11 1 L1 11"/></svg></div>
    </div>
  </div>
  <div class="body"><iframe id="frameA" src="about:blank" style="width:100%;height:100%;border:0;"></iframe></div>
</div>

<div id="winB" class="trim-ui__app-layout" style="left:20px;top:400px;width:640px;">
  <div class="trim-ui__app-layout--header">
    <div class="trim-ui__app-layout--header-title"><span>FnHub</span></div>
    <div class="ctrl">
      <div id="bMin"><svg width="12" height="12"><rect x="1" y="6" width="10" height="1"/></svg></div>
      <div id="bMax"><svg width="12" height="12"><rect x="1" y="1" width="10" height="10"/></svg></div>
      <div id="bClose"><svg width="12" height="12"><path d="M1 1 L11 11 M11 1 L1 11"/></svg></div>
    </div>
  </div>
  <div class="body"><iframe id="frameB" src="about:blank" style="width:100%;height:100%;border:0;"></iframe></div>
</div>
</body></html>
"""


def render_shell_legacy(appname, title):
    """渲染「真·老代码」的壳：标记属性是**所有壳共用**的 data-shell-actions。

    ⚠️ v1.2.10：反向验证必须在**代码层面**退回共用标记才能复现老 bug。
       改 DOM 属性名无效 —— 壳里跑的仍是修复后的代码。
    """
    import docker_desktop as dd
    src = dd.SHELL_HTML.format(
        title=title, target="/app/%s/" % appname, appname=appname,
        target_js=json.dumps("/app/%s/" % appname), title_js=json.dumps(title),
        port_js=json.dumps(5244), lan_hosts_js=json.dumps(["10.0.0.1"]))
    # ① 专属标记 → 共用标记
    src = src.replace("var MARK_ATTR = 'data-shell-actions-%s';" % appname,
                      "var MARK_ATTR = 'data-shell-actions';")
    # ② 清理时按 id 严格相等 ⇒ 跨壳互删
    src = src.replace("if (st.id !== INJECT_ID || st.parentNode !== ctrlZone)",
                      "if (st.parentNode !== ctrlZone)")
    return src


def main():
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print("需要 playwright：%r" % (e,))
        sys.exit(2)

    tmp = tempfile.mkdtemp(prefix="shelltb-")
    desk = os.path.join(tmp, "desk.html")
    shell = os.path.join(tmp, "shell.html")
    shell2 = os.path.join(tmp, "shell2.html")

    with open(desk, "w", encoding="utf-8") as f:
        f.write(FNOS_DESK_HTML.format())
    with open(shell, "w", encoding="utf-8") as f:
        f.write(render_shell("fnhub-dk-openlist", "OpenList", "/app/fnhub-dk-openlist/"))
    # 🔴 第二个壳（lunatv）—— 用于 T6.5「两个壳并存」场景
    with open(shell2, "w", encoding="utf-8") as f:
        f.write(render_shell("fnhub-dk-lunatv", "LunaTV", "/app/fnhub-dk-lunatv/"))

    # 🔴🔴 必须用**真实 HTTP 服务**（同源）而不是 file://。
    #    file:// 是跨域的 ⇒ iframe 读 window.top.document 会被浏览器拦，
    #    而 fnOS 桌面是**同源**的（承载页 /cgi/ThirdParty/<app>/index.cgi
    #    与桌面同 host）⇒ 注入本来就依赖同源。
    #    用 file:// 测会得到「假红」，测不到真实行为。
    import http.server
    import socketserver
    import threading

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=tmp, **kw)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append("console:" + m.text)
                if m.type == "error" else None)

        # 顶层文档 = fnOS 桌面
        page.goto(base + "/desk.html")
        page.wait_for_timeout(200)

        # 把承载页塞进 **B 窗口（FnHub）** 的 iframe 里
        page.evaluate(
            "url => { document.getElementById('frameB').src = url; }",
            base + "/shell.html")
        page.wait_for_timeout(1500)

        print("\n[T1] 按钮必须注入到**自己所属窗口**（frameB / FnHub 窗口）")
        where = page.evaluate("""() => {
          const out = {};
          for (const win of ['winA','winB']) {
            const w = document.getElementById(win);
            const acts = w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]');
            out[win] = Array.from(acts).map(a => ({
              id: a.id,
              app: a.getAttribute('data-shell-actions-fnhub-dk-openlist'),
              btns: Array.from(a.querySelectorAll('[role=button]')).map(b => b.getAttribute('title'))
            }));
          }
          return out;
        }""")
        check("B 窗口（FnHub）拿到了注入按钮", len(where.get("winB") or []) == 1, where)
        # ⚠️ v1.2.8.1：标记属性值改为 '1'（专属标记靠**属性名**区分 appname）
        #    ⇒ 归属判定改看 **id**（id 里带 appname）
        check("B 窗口按钮归属正确（id 含 fnhub-dk-openlist）",
              "fnhub-dk-openlist" in ((where.get("winB") or [{}])[0].get("id") or ""),
              where)

        print("\n[T2] 按钮**绝不能**跑到 A 窗口（OpenList 窗口）")
        check("A 窗口没有任何注入按钮", len(where.get("winA") or []) == 0, where)

        print("\n[T3] 按钮内容正确（刷新 / 在浏览器新标签页打开）")
        btns = (where.get("winB") or [{}])[0].get("btns") or []
        check("含「重新加载」按钮", "重新加载" in btns, btns)
        check("含「在浏览器新标签页打开」按钮", "在浏览器新标签页打开" in btns, btns)

        print("\n[T4] 注入位置在控制按钮组**最前**（最小化按钮左侧）")
        order = page.evaluate("""() => {
          const w = document.getElementById('winB');
          const ctrl = w.querySelector('.ctrl');
          return Array.from(ctrl.children).map(c =>
            c.getAttribute('data-shell-actions-fnhub-dk-openlist') ? 'ACTIONS'
              : (c.id || c.tagName));
        }""")
        check("ACTIONS 在 ctrl 首位", order and order[0] == "ACTIONS", order)
        check("其后是原生三键（bMin/bMax/bClose）",
              order[1:4] == ["bMin", "bMax", "bClose"], order)

        print("\n[T5] 幂等：重复执行注入不产生重复按钮")
        # 重新加载承载页（= 关闭后重新打开）
        page.evaluate(
            "url => { document.getElementById('frameB').src = url; }",
            base + "/shell.html")
        page.wait_for_timeout(1500)
        cnt = page.evaluate("""() => {
          const w = document.getElementById('winB');
          const a = document.getElementById('winA');
          return {b: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length,
                  a: a.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length};
        }""")
        check("重开后 B 窗口仍只有 1 组按钮", cnt["b"] == 1, cnt)
        check("重开后 A 窗口仍为 0 组按钮", cnt["a"] == 0, cnt)

        print("\n[T6] 残留清理：把按钮故意放到 A 窗口，承载页应主动清掉")
        page.evaluate("""() => {
          const a = document.getElementById('winA');
          const d = document.createElement('div');
          d.id = '__shell_actions__fnhub-dk-openlist';
          d.setAttribute('data-shell-actions-fnhub-dk-openlist', '1');
          d.innerHTML = '<div role="button">伪造残留</div>';
          a.querySelector('.ctrl').insertBefore(d, a.querySelector('.ctrl').firstChild);
        }""")
        # 再触发一次注入轮询（重新载入承载页）
        page.evaluate(
            "url => { document.getElementById('frameB').src = url; }",
            base + "/shell.html")
        page.wait_for_timeout(1500)
        after = page.evaluate("""() => {
          const w = document.getElementById('winB');
          const a = document.getElementById('winA');
          return {b: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length,
                  a: a.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length,
                  btxt: (w.querySelector('[data-shell-actions-fnhub-dk-openlist]')||{}).textContent || ''};
        }""")
        check("A 窗口的伪造残留被清掉", after["a"] == 0, after)
        check("B 窗口按钮完好", after["b"] == 1, after)
        check("B 窗口按钮不是伪造内容",
              "伪造残留" not in after["btxt"], after)

        # ================================================================
        # [T6.5] ★★★ v1.2.8.1 核心回归：**两个壳并存**（老板 2026-12-06 实测反馈）
        #
        # 老板反馈原文：
        #   「为什么"刷新、新标签页"按钮只会在最后一个打开的容器窗口标题栏显示？？？」
        #
        # 根因（旧实现）：
        #   每个壳的 tryInject() 都执行
        #       var strays = d.querySelectorAll('[data-shell-actions]');   ← 所有壳共用
        #       if (st.id !== INJECT_ID || st.parentNode !== ctrlZone) 删除
        #   ⇒ 后注入的壳把**别的壳**的按钮当成「跑到别的窗口去的残留」删掉
        #   ⇒ 先打开的窗口 settled=true 不会重新注入 ⇒ 按钮永久消失
        #   ⇒ **只有最后打开的那个窗口有按钮**
        #
        # 正解：标记属性**每个壳专属**（data-shell-actions-<appname>）
        #       ⇒ 各窗口互不干扰 ⇒ 两个窗口都该有按钮。
        # ================================================================
        print("\n[T6.5] ★ 两个壳并存：两个窗口都该有按钮（老板 2026-12-06 反馈）")
        # 把第二个壳（lunatv）装进 A 窗口的 iframe
        page.evaluate(
            "url => { document.getElementById('frameA').src = url; }",
            base + "/shell2.html")
        page.wait_for_timeout(1800)

        two = page.evaluate("""() => {
          const out = {};
          for (const win of ['winA','winB']) {
            const w = document.getElementById(win);
            out[win] = {
              openlist: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length,
              lunatv:   w.querySelectorAll('[data-shell-actions-fnhub-dk-lunatv]').length,
              anyShell: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist],'
                                         + '[data-shell-actions-fnhub-dk-lunatv]').length
            };
          }
          return out;
        }""")
        check("A 窗口（LunaTV 壳）有 1 组 lunatv 按钮",
              two["winA"]["lunatv"] == 1, two)
        check("B 窗口（OpenList 壳）有 1 组 openlist 按钮",
              two["winB"]["openlist"] == 1, two)
        check("A 窗口没有 openlist 按钮（不串位）",
              two["winA"]["openlist"] == 0, two)
        check("B 窗口没有 lunatv 按钮（不串位）",
              two["winB"]["lunatv"] == 0, two)
        check("★ 两个窗口各 1 组按钮，**互不删除**（老板反馈的核心）",
              two["winA"]["anyShell"] == 1 and two["winB"]["anyShell"] == 1, two)

        # 反向验证：旧实现（共用标记）必须被本探针抓到 ⇒ 假绿防护
        print("\n[T6.5b] 反向验证：把标记退回「所有壳共用」必须立刻报红")
        # ⚠️ v1.2.10：反向验证必须**在代码层面**退回共用标记。
        #    旧做法：改 DOM 上的属性名 —— 但壳里跑的仍是**修复后的代码**
        #    （MARK_ATTR 仍是专属的）⇒ 共用标记下根本不互删 ⇒ 反向验证失效（假绿）。
        #    正解：渲染一个**真·老代码**的壳（把 MARK_ATTR 替换成共用的
        #    `data-shell-actions`、把 querySelectorAll 改成查共用属性）
        #    ⇒ 复现老板 2026-12-06 看到的「只有最后一个窗口有按钮」。
        _legacy_html = render_shell_legacy("fnhub-dk-openlist", "OpenList")
        with open(os.path.join(tmp, "shell_legacy.html"), "w", encoding="utf-8") as f:
            f.write(_legacy_html)
        # 两个窗口都换成「老代码壳」⇒ 老逻辑必然互删
        page.evaluate(
            "url => { document.getElementById('frameB').src = url; }",
            base + "/shell_legacy.html")
        page.wait_for_timeout(1500)
        page.evaluate(
            "url => { document.getElementById('frameA').src = url; }",
            base + "/shell_legacy.html")
        page.wait_for_timeout(1500)
        rev = page.evaluate("""() => {
          const a = document.getElementById('winA');
          const b = document.getElementById('winB');
          return {a: a.querySelectorAll('[data-shell-actions]').length,
                  b: b.querySelectorAll('[data-shell-actions]').length};
        }""")
        print("   老代码壳结果:", rev)
        check("反向验证：真·老代码（共用标记）下两个窗口不再各 1 组（说明旧逻辑会互删）",
              not (rev["a"] == 1 and rev["b"] == 1), rev)

        # 恢复正确状态，供后续 T7 检查
        page.evaluate(
            "url => { document.getElementById('frameB').src = url; }",
            base + "/shell.html")
        page.wait_for_timeout(1200)
        page.evaluate(
            "url => { document.getElementById('frameA').src = url; }",
            base + "/shell2.html")
        page.wait_for_timeout(1500)

        print("\n[T7] 无 JS 报错")
        real = [e for e in errors if "favicon" not in e.lower()
                and "404" not in e
                and "Failed to load resource" not in e]
        check("无 JS 报错", not real, real[:5])

        page.screenshot(path="/tmp/shell_titlebar.png", full_page=True)
        browser.close()

    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("标题栏注入全部通过 ✅  截图：/tmp/shell_titlebar.png")


if __name__ == "__main__":
    main()
