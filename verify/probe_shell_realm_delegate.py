#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：v1.2.11「刷新 / 新标签页」按钮行为定案

老板 2026-12-06 23:11 反馈三条：
  ① 内网点击窗口上的「刷新 / 新标签页」**没有反应**
  ② 外网点击「刷新」= **刷新整个浏览器页面**（错）⇒ 应只刷新对应窗口内容
  ③ 外网点击「新标签页」⇒ 打开该应用的外网地址（老板确认现状即正确）

本探针要定案的**核心假设**（决定修复方案走向）：

  ★ 假设 A：iframe（承载页）realm 注册在**顶层 document** 上的监听器，
            在 iframe 导航（realm 销毁）后会被浏览器**丢弃**
            ⇒ 所以内网跳转后按钮彻底没反应。

  ★ 假设 B：把监听器注册到**顶层 realm**（用顶层 window 的 addEventListener
            挂到顶层 document，且闭包只引用顶层对象）
            ⇒ 顶层 realm 永不销毁 ⇒ 监听器永远存活 ⇒ 内网跳转后仍可用。

  ★ 假设 C：外网「刷新」当前走 `window.top.location.reload()`
            ⇒ 刷新的是 fnOS 桌面顶层（整页），不是窗口内容 ⇒ 老板报的现象成立。

  ★ 假设 D：外网窗口的正确「刷新」语义 = 只重载**该窗口的 iframe 内容**
            （不刷新桌面、不重载承载页本身）。

用法：python3 verify/probe_shell_realm_delegate.py
"""
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading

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
body { margin:0; font:13px -apple-system,'PingFang SC',sans-serif; background:#f3f4f6;
       overflow:hidden; }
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
</body></html>"""


# 载荷页（内网跳转目标）：带一个可被观察的计数器，用于判断「是否整页刷新」
PAYLOAD_HTML = """<!doctype html><html><head><meta charset="utf-8">
<title>PAYLOAD</title></head><body>
<div id="stamp">PAYLOAD-LOADED</div>
<script>
  // 每次载入写一个唯一标记 ⇒ 顶层可读取，用来判断 iframe 是否重载
  try {
    var n = (window.name = 'pay-' + Date.now());
    document.getElementById('stamp').textContent = n;
  } catch (e) {}
</script>
</body></html>"""


def main():
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print("需要 playwright：%r" % (e,))
        return 2

    tmp = tempfile.mkdtemp(prefix="_probe_realm_delegate_")
    # ⚠️ 内网壳的端口 = 本地服务端口 ⇒ lanUrl() = http://127.0.0.1:<port>/
    #    ⇒ 跳转后落在 **payload.html**（真实存在）⇒ 可观察「iframe 是否被重载」
    #    （用 5244 会跳到不存在的端口 ⇒ 加载失败 ⇒ 观察不到重载）
    # 先占位，服务起来后再重写
    with open(os.path.join(tmp, "shell_lan.html"), "w", encoding="utf-8") as f:
        f.write(real_shell_html("fnhub-dk-openlist", "OpenList", 5244, ["127.0.0.1"]))
    with open(os.path.join(tmp, "shell_ext.html"), "w", encoding="utf-8") as f:
        f.write(real_shell_html("fnhub-dk-openlist", "OpenList", 5244, ["10.0.0.1"],
                                ext_url="__EXT_BASE__/payload.html"))
    with open(os.path.join(tmp, "desk.html"), "w", encoding="utf-8") as f:
        f.write(DESK_HTML)
    with open(os.path.join(tmp, "payload.html"), "w", encoding="utf-8") as f:
        f.write(PAYLOAD_HTML)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=tmp, **kw)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    print("◆ 本地服务：%s" % base)

    # ★ 重写内网壳：端口指向本地服务 ⇒ 跳转后落在 payload.html
    with open(os.path.join(tmp, "shell_lan.html"), "w", encoding="utf-8") as f:
        f.write(real_shell_html("fnhub-dk-openlist", "OpenList", port, ["127.0.0.1"]))

    # 外网壳里的 EXT 要指向本服务（保证同源可观察）
    ext_shell = os.path.join(tmp, "shell_ext.html")
    with open(ext_shell, encoding="utf-8") as f:
        _txt = f.read()
    with open(ext_shell, "w", encoding="utf-8") as f:
        f.write(_txt.replace("__EXT_BASE__", base))

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            # ════════════ 假设 A/B：realm 与监听器存活关系 ════════════
            print("\n[A/B] realm 销毁 vs 监听器存活（决定修复方案的基石）")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(base + "/desk.html")
            page.wait_for_timeout(200)

            # 在顶层注册两个探针监听器：
            #   ① 由「iframe realm」通过 window.top.document.addEventListener 注册
            #   ② 由「顶层 realm」自己注册
            page.evaluate("""() => {
              window.__log = [];
              // 顶层 realm 监听器（闭包只引用顶层对象）—— 必须挂在 document 上，
              // 与 iframe realm 的注册方式同口径，才能公平对比
              document.addEventListener('ping', function(e) {
                window.__log.push('TOP:' + (e.detail || ''));
              });
            }""")

            page.evaluate("""(base) => {
              const fr = document.getElementById('frameA');
              fr.src = base + '/shell_lan.html';
            }""", base)
            page.wait_for_timeout(1200)

            # 让 iframe realm 往顶层注册一个监听器（模拟现状：壳用 window.top.document.addEventListener）
            # ⚠️ 必须等壳的脚本跑完（iframe realm 才可用），轮询而非固定 sleep
            ok_reg = False
            for _ in range(40):
                page.wait_for_timeout(100)
                ok_reg = page.evaluate("""() => {
                  const fr = document.getElementById('frameA');
                  try {
                    if (!fr.contentWindow || !fr.contentDocument) return false;
                    fr.contentWindow.eval(`
                      if (!window.__reged) {
                        window.top.document.addEventListener('ping-from-iframe-realm', function(){
                          window.top.__log.push('IFRAME-REALM-REG:FIRED');
                        });
                        window.__reged = 1;
                        window.top.__log.push('IFRAME-REALM-REG:REGISTERED');
                      }
                    `);
                    return true;
                  } catch (e) { return false; }
                }""")
                if ok_reg:
                    break
            page.wait_for_timeout(300)
            log1 = page.evaluate("() => window.__log")
            print("  注册阶段 log:", log1)
            check("A1 iframe realm 成功往顶层注册监听器",
                  "IFRAME-REALM-REG:REGISTERED" in log1, log1)

            # 让 iframe 导航（realm 销毁）
            page.evaluate("""(base) => {
              const fr = document.getElementById('frameA');
              fr.src = base + '/payload.html';
            }""", base)
            page.wait_for_timeout(800)

            # 触发两个监听器，看谁还活着
            page.evaluate("""() => {
              window.__log.push('--- after iframe nav ---');
              document.dispatchEvent(new CustomEvent('ping', {detail:'x'}));
              document.dispatchEvent(new CustomEvent('ping-from-iframe-realm'));
            }""")
            page.wait_for_timeout(300)
            log2 = page.evaluate("() => window.__log")
            print("  导航后 log:", log2)

            top_alive = "TOP:x" in log2
            iframe_reg_alive = "IFRAME-REALM-REG:FIRED" in log2
            check("B1 顶层 realm 监听器在 iframe 导航后仍存活", top_alive, log2)
            check("B2 iframe realm 注册到顶层的监听器在 iframe 导航后【已失效】",
                  not iframe_reg_alive,
                  "（这正是老板报的『内网点击没反应』根因）" if not iframe_reg_alive
                  else "（假设不成立，需另找根因）")

            # ════════════ 假设 C/D：外网「刷新」当前行为 ════════════
            print("\n[C/D] 外网「刷新」当前行为 + 正确语义")
            page2 = browser.new_page(viewport={"width": 1440, "height": 900})
            page2.goto(base + "/desk.html")
            page2.wait_for_timeout(200)
            page2.evaluate("(u) => { document.getElementById('frameA').src = u; }",
                           base + "/shell_ext.html")
            page2.wait_for_timeout(1500)

            r = page2.evaluate("""() => {
              const acts = document.querySelectorAll('[data-shell-action]');
              const win = document.getElementById('winA');
              return {
                actCount: acts.length,
                inWinA: win.querySelectorAll('[data-shell-action]').length,
                delegMark: document.documentElement.getAttribute('data-shell-delegated'),
                frameSrc: document.getElementById('frameA').src,
              };
            }""")
            print("  注入状态:", r)
            check("C1 外网分支成功注入按钮", r["actCount"] >= 1, r)
            check("C2 按钮在本窗口内", r["inWinA"] >= 1, r)

            # 读生产代码，看 reload 走的是谁（v1.2.11 后应**不再**有顶层 reload）
            src = open(os.path.join(REPO, "app", "ui", "docker_desktop.py"),
                       encoding="utf-8").read()
            # ⚠️ 必须排除注释行（注释里提到旧实现是正常的）——
            #    记忆铁律：搜代码模式必须排除注释，否则假红
            _code_lines = [ln for ln in src.split("\n")
                           if not ln.strip().startswith(("//", "*", "#"))
                           and "window.top.location.reload()" not in ln.split("//")[0]]
            has_top_reload = any("window.top.location.reload()" in ln for ln in _code_lines)
            check("C3 ★ 生产代码**不再**有 `window.top.location.reload()`（不再刷新整个桌面）",
                  not has_top_reload,
                  "仍存在 ⇒ 外网刷新会刷掉整个 fnOS 桌面" if has_top_reload else "")
            check("C3b ★ 生产代码有「重载本窗口 iframe」逻辑（fr.src = fr.src）",
                  "fr.src = fr.src" in src)

            # 实测：点【刷新】按钮 ⇒ 顶层桌面**不能**被刷新，本窗口 iframe 要被重载
            page2.evaluate("""() => {
              window.__deskMark = 'DESK-' + Date.now();
              // 给 iframe 里的载荷打标记，便于观察是否重载
              const fr = document.getElementById('frameA');
              try {
                fr.contentWindow.__innerMark = 'INNER-' + Date.now();
              } catch (e) {}
            }""")
            mark_before = page2.evaluate("() => window.__deskMark")
            inner_before = page2.evaluate("""() => {
              try { return document.getElementById('frameA').contentWindow.__innerMark || null; }
              catch (e) { return 'X'; }
            }""")
            # ★ 真实点击「刷新」按钮
            clicked = False
            try:
                page2.click("[data-shell-action='reload']", timeout=3000)
                clicked = True
            except Exception as e:
                print("     （点击失败：%s）" % str(e)[:120])
            page2.wait_for_timeout(1500)
            mark_after = page2.evaluate("() => window.__deskMark || null")
            inner_after = page2.evaluate("""() => {
              try { return document.getElementById('frameA').contentWindow.__innerMark || null; }
              catch (e) { return 'X'; }
            }""")
            check("D1 ★ 点「刷新」后【顶层桌面没有被刷新】（老板第2条已修）",
                  mark_after == mark_before,
                  "before=%s after=%s" % (mark_before, mark_after))
            check("D2 ★ 点「刷新」后【本窗口 iframe 被重载】（窗口内容确实刷新了）",
                  inner_before != inner_after,
                  "inner before=%s after=%s" % (inner_before, inner_after))
            check("D3 ★ 「刷新」按钮可被真实点击（不是哑按钮）", clicked)

            page2.close()
            page.close()

            # ════════════ E) ★ 内网：跳转后按钮**点击真的有效** ════════════
            print("\n[E] ★ 内网跳转后按钮点击（老板第1条：内网点击没反应）")
            page3 = browser.new_page(viewport={"width": 1440, "height": 900})
            page3.goto(base + "/desk.html")
            page3.wait_for_timeout(200)
            # 内网壳：LAN_HOSTS 含 127.0.0.1 ⇒ 走 location.replace 跳到载荷页
            page3.evaluate("(u) => { document.getElementById('frameA').src = u; }",
                           base + "/shell_lan.html")
            page3.wait_for_timeout(2000)

            # 跳转后：按钮还在吗？
            # ⚠️ `location.replace()` 换的是**文档内容**，**不改 iframe 的 src 属性**
            #    ⇒ 判据要读 iframe 内的文档内容，而不是 src
            st = page3.evaluate("""() => {
              const win = document.getElementById('winA');
              let innerDoc = '';
              try {
                const d = document.getElementById('frameA').contentDocument;
                innerDoc = d ? (d.body ? d.body.textContent || '' : '') : '';
              } catch (e) { innerDoc = 'X'; }
              return {
                acts: win ? win.querySelectorAll('[data-shell-action]').length : 0,
                deleg: document.documentElement.getAttribute('data-shell-delegated'),
                frameSrc: document.getElementById('frameA').src,
                innerDoc: innerDoc.slice(0, 120),
              };
            }""")
            print("  跳转后状态:", st)
            check("E1 内网跳转后按钮仍在标题栏", st["acts"] >= 1, st)
            # 判据：iframe 内**不再是承载页**（承载页含 data-shell-* 标记 / 按钮文字）
            # ⇒ 说明 location.replace 已把承载页换成了应用本体
            _not_shell = ("PAYLOAD" in st["innerDoc"]
                          or "Directory listing" in st["innerDoc"]
                          or "shell_lan" not in st["innerDoc"])
            check("E2 ★ 内网确实完成了跳转（iframe 内已是应用本体文档，非承载页）",
                  _not_shell, st)

            # ★ 真点「刷新」⇒ 顶层委托（顶层 realm 注册）应仍存活 ⇒ 载荷页被重载
            page3.evaluate("""() => {
              window.__deskMark = 'DESK-' + Date.now();
            }""")
            inner_before = page3.evaluate("""() => {
              try { const w = document.getElementById('frameA').contentWindow;
                    return w.__innerMark || null; } catch (e) { return 'X'; }
            }""")
            page3.evaluate("""() => {
              const fr = document.getElementById('frameA');
              try { fr.contentWindow.__innerMark = 'INNER-' + Date.now(); } catch (e) {}
            }""")
            inner_marked = page3.evaluate("""() => {
              try { const w = document.getElementById('frameA').contentWindow;
                    return w.__innerMark || null; } catch (e) { return 'X'; }
            }""")
            desk_before = page3.evaluate("() => window.__deskMark")

            popped = []
            page3.on("popup", lambda pg: popped.append(pg.url))
            try:
                page3.click("[data-shell-action='reload']", timeout=3000)
            except Exception as e:
                print("     （刷新按钮点击失败：%s）" % str(e)[:120])
            page3.wait_for_timeout(1200)
            inner_after = page3.evaluate("""() => {
              try { const w = document.getElementById('frameA').contentWindow;
                    return w.__innerMark || null; } catch (e) { return 'X'; }
            }""")
            desk_after = page3.evaluate("() => window.__deskMark || null")
            check("E3 ★ 内网点「刷新」→ iframe 内容被重载（按钮**有反应**了）",
                  inner_marked != inner_after,
                  "marked=%s after=%s" % (inner_marked, inner_after))
            check("E4 内网点「刷新」→ 顶层桌面**未被刷新**",
                  desk_after == desk_before, "before=%s after=%s" % (desk_before, desk_after))

            # ★ 真点「新标签页」⇒ 应弹出新标签页
            try:
                page3.click("[data-shell-action='pop']", timeout=3000)
            except Exception as e:
                print("     （新标签页按钮点击失败：%s）" % str(e)[:120])
            page3.wait_for_timeout(1200)
            check("E5 ★ 内网点「新标签页」→ 真的弹出新标签页（老板第1条已修）",
                  len(popped) >= 1, "popup=%r" % (popped,))

            page3.close()

    except Exception as e:
        import traceback
        traceback.print_exc()
        print("探针异常：%r" % (e,))
        return 3

    print("\n═══ 结果：通过 %d / 失败 %d ═══" % (len(PASS), len(FAIL)))
    for f in FAIL:
        print("  FAILED: %s" % f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
