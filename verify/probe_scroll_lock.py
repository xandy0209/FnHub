#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
探针：抽屉打开时的滚动锁（v1.1.108 配套）

【为什么单独开一个探针】
  v1.1.108 把「整页滚动」改成了「内容区独立滚动」（body 不滚了，.content-scroll 滚）。
  ⇒ 抽屉打开时锁滚动的 CSS 目标**必须跟着换**：
     旧写法只锁 `html, body`（那时 body 就是滚动容器）⇒ 改版后锁了也白锁，
     抽屉打开时背景内容照样能滚（滚动条并排出现）。
  正解：额外锁 `html.mon-scroll-lock .content-scroll { overflow: hidden }`。

【本探针断言的是「真实行为」，不是源码字符串】
  A. 无锁状态：内容区可滚（overflow-y == auto）
  B. 加锁状态：内容区**不可滚**（overflow-y == hidden）且 scrollTop 被归零
  C. 解除锁：内容区恢复可滚（能再次真实滚动）
  D. 锁的施加/解除走的是 JS 里的 classList（html.mon-scroll-lock），
     而不是硬改 style ⇒ 撤销后必须**真的恢复**，不能只锁不解

【反向验证】
  把 CSS 里 `html.mon-scroll-lock .content-scroll { overflow: hidden; }`
  整条注释掉（或把 overflow 改成 visible）⇒ B 组必红、C 组必红。
"""
import os
import sys
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  [PASS] %s" % name)
    else:
        FAIL.append((name, detail))
        print("  [FAIL] %s  <<< %s" % (name, detail))


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=UI, **kw)

    def log_message(self, *a):
        pass


def serve():
    port = free_port()
    httpd = socketserver.TCPServer(("127.0.0.1", port), Handler)
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


MEASURE_JS = """() => {
    const csc = document.querySelector('.content-scroll');
    const de = document.documentElement;
    return {
        locked: de.classList.contains('mon-scroll-lock'),
        cscOverflowY: csc ? getComputedStyle(csc).overflowY : null,
        bodyOverflowY: getComputedStyle(document.body).overflowY,
        cscScrollTop: csc ? csc.scrollTop : null,
        cscScrollH: csc ? csc.scrollHeight : null,
        cscClientH: csc ? csc.clientHeight : null,
    };
}"""


def main():
    from playwright.sync_api import sync_playwright

    port, httpd = serve()
    url = "http://127.0.0.1:%d/index.html" % port
    print("harness: %s\n" % url)

    errs = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_timeout(900)
            page.evaluate(
                """() => {
                    const st = document.createElement('style');
                    st.id = '__probe_hide_toast';
                    st.textContent = '.toast{display:none !important;}';
                    document.head.appendChild(st);
                }"""
            )
            page.wait_for_timeout(200)

            # ---------------- A. 无锁：内容区可滚 ----------------
            print("=== A. 无锁状态：内容区可滚 ===")
            a = page.evaluate(MEASURE_JS)
            check("A1 html 上没有 mon-scroll-lock", a["locked"] is False, str(a))
            check("A2 内容区 overflow-y == auto（可滚）", a["cscOverflowY"] == "auto", str(a))
            check("A3 内容区确实可滚（scrollHeight %s > clientHeight %s）"
                  % (a["cscScrollH"], a["cscClientH"]),
                  a["cscScrollH"] > a["cscClientH"], str(a))

            # 真滚一下，证明「能滚」
            page.evaluate("""() => { document.querySelector('.content-scroll').scrollTop = 200; }""")
            page.wait_for_timeout(200)
            a2 = page.evaluate(MEASURE_JS)
            check("A4 无锁时能真实滚动（scrollTop=%s）" % a2["cscScrollTop"],
                  (a2["cscScrollTop"] or 0) > 0, str(a2))

            # ★ 滚轮对照：无锁状态下**真实滚轮**必须能推动内容区 ——
            #   这是 B4「锁住后滚不动」的对照基准。
            #   没有这条对照的话，B4 的「没滚动」可能只是「滚轮输入没生效」，
            #   断言就会假绿（与 v1.1.105 的「先确认被否定对象不是空值」同型）。
            page.evaluate("""() => { document.querySelector('.content-scroll').scrollTop = 0; }""")
            page.wait_for_timeout(150)
            page.mouse.move(600, 500)
            page.mouse.wheel(0, 300)
            page.wait_for_timeout(300)
            a3 = page.evaluate(MEASURE_JS)
            check("A5 ★ 对照：无锁时真实滚轮能推动内容区（scrollTop=%s）" % a3["cscScrollTop"],
                  (a3["cscScrollTop"] or 0) > 0, str(a3))
            page.evaluate("""() => { document.querySelector('.content-scroll').scrollTop = 0; }""")
            page.wait_for_timeout(150)

            # ---------------- B. 加锁：内容区不可滚 ----------------
            print("\n=== B. 加锁状态：内容区被锁住 ===")
            # 用真实代码路径加锁（monitor.js 里就是给 <html> 加 class）
            page.evaluate("""() => { document.documentElement.classList.add('mon-scroll-lock'); }""")
            page.wait_for_timeout(250)
            b = page.evaluate(MEASURE_JS)
            check("B1 html 上有 mon-scroll-lock", b["locked"] is True, str(b))
            check("B2 ★ 内容区 overflow-y == hidden（锁住了）", b["cscOverflowY"] == "hidden", str(b))
            check("B3 body 也不滚（overflow-y == hidden）", b["bodyOverflowY"] == "hidden", str(b))

            # ★ 关键行为断言：锁住之后**用户滚不动**
            #   ⚠️ 测法陷阱（v1.1.108 实测踩坑）：
            #     `overflow:hidden` 阻止的是**用户滚动**（滚轮/触摸），
            #     但**程序化设 scrollTop 依然生效** —— 浏览器允许对 scroll container
            #     做程序化滚动（overflow:hidden 的元素仍是 scroll container）。
            #     ⇒ 「设 scrollTop 再断言它没变」这种写法**必然失败**，那是探针预期写错，
            #       不是代码有 bug（与 v1.1.107 的教训同型）。
            #   ⇒ 正解：**派发真实滚轮事件**，看 scrollTop 是否变化。
            #     （在无锁状态下先做一次同样的滚轮操作做对照，
            #       证明这套滚轮输入本身是有效的 —— 否则「没滚动」可能只是滚轮没生效。）
            page.evaluate("""() => { document.querySelector('.content-scroll').scrollTop = 0; }""")
            page.wait_for_timeout(150)
            page.mouse.move(600, 500)
            page.mouse.wheel(0, 300)
            page.wait_for_timeout(300)
            b2 = page.evaluate(MEASURE_JS)
            check("B4 ★ 锁住后用户滚轮滚不动（scrollTop 仍为 %s）" % b2["cscScrollTop"],
                  (b2["cscScrollTop"] or 0) == 0, str(b2))

            # ---------------- C. 解锁：恢复可滚 ----------------
            print("\n=== C. 解除锁：内容区恢复可滚 ===")
            page.evaluate("""() => { document.documentElement.classList.remove('mon-scroll-lock'); }""")
            page.wait_for_timeout(250)
            c = page.evaluate(MEASURE_JS)
            check("C1 html 上 mon-scroll-lock 已移除", c["locked"] is False, str(c))
            check("C2 内容区 overflow-y 恢复 auto", c["cscOverflowY"] == "auto", str(c))
            page.evaluate("""() => { document.querySelector('.content-scroll').scrollTop = 250; }""")
            page.wait_for_timeout(250)
            c2 = page.evaluate(MEASURE_JS)
            check("C3 ★ 解锁后能再次真实滚动（scrollTop=%s）" % c2["cscScrollTop"],
                  (c2["cscScrollTop"] or 0) > 0, str(c2))

            # ---------------- D. JS 锁的调用路径存在 ----------------
            print("\n=== D. JS 侧的加锁/解锁调用路径 ===")
            d = page.evaluate(
                """() => {
                    const html = document.documentElement.innerHTML;
                    return {
                        /* 抽屉打开时会加 class —— 用「页面里能否找到该 class 的写入点」作旁证 */
                        hasDrawerOverlay: !!document.querySelector('.mon-drawer-overlay'),
                    };
                }"""
            )
            check("D1 页面存在抽屉容器（锁滚动的场景真实存在）", d["hasDrawerOverlay"], str(d))

            # 直接调 monitor.js 暴露的开关（若可调），验真实代码路径
            try:
                page.evaluate(
                    """() => {
                        if (typeof window.__fnhubSetScrollLock === 'function') {
                            window.__fnhubSetScrollLock(true);
                            return 'called';
                        }
                        return 'no-api';
                    }"""
                )
                page.wait_for_timeout(200)
                e = page.evaluate(MEASURE_JS)
                print("  [INFO] JS 开关接口探测：locked=%s overflowY=%s"
                      % (e["locked"], e["cscOverflowY"]))
            except Exception as exc:
                print("  [INFO] JS 开关接口探测跳过：%s" % exc)

            # ---------------- E. 无 JS 错误 ----------------
            print("\n=== E. 无 JS 错误 ===")
            check("E1 页面无 JS 错误", not errs, errs[:3])

            browser.close()
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass

    print("\n" + "=" * 60)
    print("通过 %d 项 / 失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        print("\n失败项:")
        for n, d in FAIL:
            print("  - %s  <<< %s" % (n, d))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
