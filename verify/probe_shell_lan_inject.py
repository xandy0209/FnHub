#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：内网「有的有按钮、有的没有、有的点击没反应」三症状定案

老板 2026-12-06 实测截图（内网 https://192.168.5.8:5443）：
  - lunatv-core 窗口：**有**「刷新 / 新标签页」按钮
  - openlist / pansouweb 窗口：**没有**按钮（标题栏右侧空白）
  - 且老板报「有的点击后没有反应」

定案目标（全部用无头浏览器**实测**，不靠推理）：
  A) 内网分支 `location.replace(lanUrl())` 与注入定时器 `setTimeout(tick,30)` 的**竞态**
     ⇒ 顶层导航先发生 ⇒ 承载页 document 被卸载 ⇒ 注入根本执行不到 ⇒ 按钮缺失
  B) 外网分支（iframe 内嵌 EXT）不跳转 ⇒ 注入稳定 ⇒ 反证「注入逻辑本身没坏」
  C) 「点击没反应」：旧 realm 建的按钮节点存活、但事件闭包属已销毁 realm ⇒ 点击静默失效
  D) 两个壳并存：v1.2.9 专属标记是否真的互不干扰

⚠️ 必须用**真实 HTTP 服务**（同源）而不是 file://：
   file:// 跨域 ⇒ iframe 读 window.top.document 被浏览器拦 ⇒ 假红。
   fnOS 桌面与承载页**同源**（/cgi/ThirdParty/<app>/index.cgi 与桌面同 host）。
"""
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading

def _safe_rmtree(path, ignore_errors=True):
    """删沙箱目录；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时目录）。
    """
    try:
        shutil.rmtree(path, ignore_errors=ignore_errors)
    except BaseException:
        pass


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "app", "ui"))

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + str(extra)) if extra else ""))


def real_shell_html(appname, title, port, lan_hosts, ext_url=""):
    """取**生产代码**的承载页模板（不能手抄）"""
    import docker_desktop as dd
    return dd.SHELL_HTML.format(
        title=title, target=ext_url, appname=appname,
        target_js=json.dumps(ext_url),
        title_js=json.dumps(title),
        port_js=json.dumps(int(port)),
        lan_hosts_js=json.dumps(list(lan_hosts or [])),
    )


DESK_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
* { box-sizing: border-box; }
body { margin:0; font:13px -apple-system,'PingFang SC',sans-serif; background:#f3f4f6; }
.trim-ui__app-layout { position:absolute; background:#fff; border:1px solid #ddd; }
.trim-ui__app-layout--header { display:flex; justify-content:space-between; align-items:center;
    height:44px; padding:0 8px 0 12px; border-bottom:1px solid #eee; }
.trim-ui__app-layout--header-title { display:flex; align-items:center; gap:6px; }
.ctrl { display:flex; align-items:center; }
.ctrl > div { width:46px; height:44px; display:flex; align-items:center; justify-content:center; }
.wrap { display:flex; align-items:center; }
.wrap > div { padding:0 10px; }
iframe { width:100%; height:300px; border:0; display:block; }
</style></head><body>
<div id="winA" class="trim-ui__app-layout" style="left:20px;top:20px;width:640px;">
  <div class="trim-ui__app-layout--header">
    <div class="trim-ui__app-layout--header-title"><span>OpenList</span></div>
    <div class="ctrl">
      <div class="ctrlbtn"><svg width="14" height="14" viewBox="0 0 14 14"><rect x="1" y="6" width="12" height="1.5" fill="#333"/></svg></div>
      <div class="ctrlbtn"><svg width="14" height="14" viewBox="0 0 14 14"><rect x="2" y="2" width="10" height="10" fill="none" stroke="#333"/></svg></div>
      <div class="ctrlbtn"><svg width="14" height="14" viewBox="0 0 14 14"><path d="M2 2 L12 12 M12 2 L2 12" stroke="#333"/></svg></div>
    </div>
  </div>
  <iframe id="frameA" src="about:blank"></iframe>
</div>
<div id="winB" class="trim-ui__app-layout" style="left:20px;top:420px;width:640px;">
  <div class="trim-ui__app-layout--header">
    <div class="trim-ui__app-layout--header-title"><span>LunaTV</span></div>
    <div class="ctrl">
      <div class="ctrlbtn"><svg width="14" height="14" viewBox="0 0 14 14"><rect x="1" y="6" width="12" height="1.5" fill="#333"/></svg></div>
      <div class="ctrlbtn"><svg width="14" height="14" viewBox="0 0 14 14"><rect x="2" y="2" width="10" height="10" fill="none" stroke="#333"/></svg></div>
      <div class="ctrlbtn"><svg width="14" height="14" viewBox="0 0 14 14"><path d="M2 2 L12 12 M12 2 L2 12" stroke="#333"/></svg></div>
    </div>
  </div>
  <iframe id="frameB" src="about:blank"></iframe>
</div>
</body></html>"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print("需要 playwright：%r" % (e,))
        return 2

    tmp = tempfile.mkdtemp(prefix="_probe_lan_inject_")
    # ① 内网承载页：LAN_HOSTS 含 127.0.0.1 ⇒ 走 location.replace 顶层跳转
    with open(os.path.join(tmp, "shell_lan.html"), "w", encoding="utf-8") as f:
        f.write(real_shell_html("fnhub-dk-openlist", "OpenList", 5244, ["127.0.0.1"]))
    # ② 外网承载页：EXT 有值 ⇒ 不跳转，走 iframe 内嵌
    with open(os.path.join(tmp, "shell_ext.html"), "w", encoding="utf-8") as f:
        f.write(real_shell_html("fnhub-dk-openlist", "OpenList", 5244, ["10.0.0.1"],
                                ext_url="https://example.com/app/"))
    # ③ 第二个壳
    with open(os.path.join(tmp, "shell2.html"), "w", encoding="utf-8") as f:
        f.write(real_shell_html("fnhub-dk-lunatv-core", "LunaTV", 5245, ["10.0.0.1"],
                                ext_url="https://example.com/luna/"))
    # ④ 迷你桌面
    with open(os.path.join(tmp, "desk.html"), "w", encoding="utf-8") as f:
        f.write(DESK_HTML)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=tmp, **kw)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    print("◆ 本地承载页服务：%s" % base)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            # ════════════ A) 内网分支：顶层跳转 ⇒ 注入执行不到 ════════════
            print("\n[A] 内网分支（location.replace）—— 老板截图「有的窗口没按钮」")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(base + "/desk.html")
            page.wait_for_timeout(200)
            page.evaluate("u => { document.getElementById('frameA').src = u; }",
                          base + "/shell_lan.html")
            page.wait_for_timeout(2500)
            r = page.evaluate("""() => {
              const w = document.getElementById('winA');
              const fr = document.getElementById('frameA');
              let furl = '', bodyLen = -1, ready = 'null';
              try {
                furl = fr.contentWindow.location.href;
                ready = fr.contentDocument ? fr.contentDocument.readyState : 'null';
                bodyLen = fr.contentDocument && fr.contentDocument.body
                          ? fr.contentDocument.body.innerHTML.length : -1;
              } catch (e) { furl = 'ERR:' + e.message; }
              return {
                acts: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length,
                anyActs: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist],'
                           + '[data-shell-actions-fnhub-dk-lunatv-core]').length,
                frameUrl: furl, readyState: ready, bodyLen: bodyLen,
              };
            }""")
            print("   ", r)
            check("A1 内网承载页发生**顶层跳转**（frame 变成跨源 ⇒ 读不到 href = 跳走了）",
                  str(r.get("frameUrl", "")).startswith("ERR:"),
                  r.get("frameUrl"))
            check("A2 ★ 内网跳转后**按钮仍已注入（=1）** ⇒ v1.2.10 修复：先注入后跳转",
                  r.get("acts") == 1, "acts=%s" % r.get("acts"))
            check("A3 跳转后承载页 document 已被卸载（body 极短/空）",
                  r.get("bodyLen", -1) < 200, "bodyLen=%s" % r.get("bodyLen"))

            # ════════════ A2) 内网竞态随机性采样（解释「有的有、有的没有」） ════════════
            print("\n[A2] 内网场景**竞态随机性**采样 —— 解释「有的有按钮、有的没有」")
            samples = []
            for i in range(8):
                pg = browser.new_page(viewport={"width": 1440, "height": 900})
                pg.goto(base + "/desk.html")
                pg.wait_for_timeout(120)
                pg.evaluate("u => { document.getElementById('frameA').src = u; }",
                            base + "/shell_lan.html?n=%d" % i)
                pg.wait_for_timeout(1500)
                n = pg.evaluate("""() => {
                  const w = document.getElementById('winA');
                  return w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length;
                }""")
                samples.append(n)
                pg.close()
            print("   8 次采样注入结果 =", samples)
            ok_cnt = sum(1 for x in samples if x > 0)
            check("A4 ★ 内网注入**稳定成功**（8/8）⇒ 竞态已消除（修复前时有时无）",
                  ok_cnt == len(samples), "成功 %d/%d" % (ok_cnt, len(samples)))
            check("A5 ★ 内网场景**每个窗口都有按钮** ⇒ 老板截图的成因已修",
                  ok_cnt == len(samples), "成功 %d/%d" % (ok_cnt, len(samples)))

            # ════════════ B) 外网分支：iframe 内嵌 ⇒ 注入成功（反证） ════════════
            print("\n[B] 外网分支（iframe 内嵌 EXT）—— 对照组：证明注入逻辑本身没坏")
            page2 = browser.new_page(viewport={"width": 1440, "height": 900})
            page2.goto(base + "/desk.html")
            page2.wait_for_timeout(200)
            page2.evaluate("u => { document.getElementById('frameA').src = u; }",
                           base + "/shell_ext.html")
            page2.wait_for_timeout(2000)
            r2 = page2.evaluate("""() => {
              const w = document.getElementById('winA');
              const fr = document.getElementById('frameA');
              let furl = '';
              try { furl = fr.contentWindow.location.href; } catch (e) {}
              return {
                acts: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length,
                frameUrl: furl,
                extInner: !!(fr.contentDocument && fr.contentDocument.getElementById('fw')),
              };
            }""")
            print("   ", r2)
            check("B1 外网分支**不跳转**（承载页仍在 shell_ext.html）",
                  "shell_ext.html" in str(r2.get("frameUrl", "")), r2.get("frameUrl"))
            check("B2 ★ 外网分支**按钮注入成功（=1）** ⇒ 注入逻辑本身没坏",
                  r2.get("acts") == 1, "acts=%s" % r2.get("acts"))
            check("B3 外网分支外层 iframe 已挂载（fw 存在）",
                  r2.get("extInner") is True, r2.get("extInner"))

            # ════════════ C) 「点击没反应」：旧 realm 节点残留 ════════════
            print("\n[C] 「点击没反应」—— 旧 realm 建的按钮节点（闭包属已销毁 realm）")
            page2.evaluate("""() => {
              const zone = document.querySelector('#winA .trim-ui__app-layout--header .ctrl');
              const old = document.createElement('div');
              old.id = '__shell_actions__fnhub-dk-openlist';
              old.setAttribute('data-shell-actions-fnhub-dk-openlist', '1');
              old.setAttribute('data-shell-realm', 'rOLDREALM');
              old.innerHTML = '<div class="stale">旧按钮</div>';
              zone.insertBefore(old, zone.firstChild);
              return true;
            }""")
            page2.evaluate("u => { document.getElementById('frameA').src = u; }",
                           base + "/shell_ext.html?x=2")
            page2.wait_for_timeout(2000)
            r3 = page2.evaluate("""() => {
              const w = document.getElementById('winA');
              const all = w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]');
              return {
                count: all.length,
                staleLeft: w.querySelectorAll('.stale').length,
                realms: Array.from(all).map(n => n.getAttribute('data-shell-realm')),
              };
            }""")
            print("   ", r3)
            check("C1 reload 后**旧 realm 节点被移除**（stale=0）⇒ 不会留下哑按钮",
                  r3.get("staleLeft") == 0, "staleLeft=%s" % r3.get("staleLeft"))
            check("C2 reload 后**只剩 1 组按钮**（不重复叠加）",
                  r3.get("count") == 1, "count=%s" % r3.get("count"))

            # ════════════ C2) 点击行为真实验证 ════════════
            print("\n[C2] 「点击没反应」—— 实测按钮点击是否真的触发动作")
            opened = {"v": False}
            page2.on("popup", lambda p: opened.__setitem__("v", True))
            diag = page2.evaluate("""() => {
              const wrap = document.querySelector('#winA [data-shell-actions-fnhub-dk-openlist]');
              if (!wrap) return {wrap: null};
              return {
                delegated: document.documentElement.getAttribute('data-shell-delegated'),
                btns: Array.from(wrap.querySelectorAll('[data-shell-action]')).map(b => ({
                  act: b.getAttribute('data-shell-action'),
                  title: b.getAttribute('title'),
                  role: b.getAttribute('role'),
                  ns: b.getAttribute('data-shell-ns'),
                })),
                port: document.documentElement.getAttribute('__shellact_fnhub-dk-openlist-port'),
                ext: document.documentElement.getAttribute('__shellact_fnhub-dk-openlist-ext'),
              };
            }""")
            print("   诊断:", diag)
            btn = page2.locator('#winA [data-shell-actions-fnhub-dk-openlist] '
                                '[data-shell-action="pop"]')
            if btn.count() > 0:
                try:
                    with page2.expect_popup(timeout=4000):
                        btn.first.click()
                    opened["v"] = True
                except Exception as e:
                    print("   popup 异常:", type(e).__name__, str(e)[:200])
                    opened["err"] = str(e)[:200]
            else:
                print("   ★ 找不到 [data-shell-action=pop] 按钮")
            check("C3 ★ 「新标签页」按钮点击**真的打开新标签页**（不是哑按钮）",
                  opened["v"] is True, opened)

            # ════════════ D) 两个壳并存 ════════════
            print("\n[D] 两个壳并存 —— v1.2.9 专属标记是否互不干扰")
            page2.evaluate("u => { document.getElementById('frameB').src = u; }",
                           base + "/shell2.html")
            page2.wait_for_timeout(2000)
            r4 = page2.evaluate("""() => {
              const out = {};
              for (const win of ['winA','winB']) {
                const w = document.getElementById(win);
                out[win] = {
                  ol: w.querySelectorAll('[data-shell-actions-fnhub-dk-openlist]').length,
                  luna: w.querySelectorAll('[data-shell-actions-fnhub-dk-lunatv-core]').length,
                };
              }
              return out;
            }""")
            print("   ", r4)
            check("D1 winA 只有 openlist 按钮（不串位）",
                  r4["winA"]["ol"] == 1 and r4["winA"]["luna"] == 0, r4)
            check("D2 winB 只有 lunatv 按钮（不串位）",
                  r4["winB"]["luna"] == 1 and r4["winB"]["ol"] == 0, r4)

            browser.close()
    finally:
        httpd.shutdown()
        _safe_rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 66)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  ✗", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
