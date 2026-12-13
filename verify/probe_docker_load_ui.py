#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.30 浏览器级探针：Docker 应用列表加载慢的前端修复。

老板反馈（2026-12-10）：
    「很多时候打开都加载不出来，需要刷新一下才行」

后端修复见 verify/probe_docker_load_perf.py（批量 inspect + 短 TTL 缓存）。
本探针覆盖**前端三件套**（在真实浏览器里加载真实的 docker-desktop.js）：

  [1] 加载中状态行显示**已用秒数**（「正在读取 Docker 应用列表…（已用 N 秒）」）
  [2] 失败后**自动重试**（最多 2 次，间隔递增 1.2s / 2.4s）
  [3] 最终失败态有**「重试」按钮**，点击可重新发起请求
  [4] 失败后 `loaded` 复位 ⇒ 离开「系统工具」标签再切回来能**自动重新加载**
      （老板原话「需要刷新一下才行」—— 这一条是最关键的）
  [5] 成功路径不受影响：能渲染出条目、状态行显示计数
  [6] 重试按钮点击后请求次数确实增加

跑法：python3 verify/probe_docker_load_ui.py
"""
import http.server
import json
import os
import socketserver
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _expand_tools_cards import expand_tools_cards  # noqa: E402

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

PASS, FAIL = [], []

# 全局状态：由测试用例切换
STATE = {
    "mode": "ok",        # ok / fail / slow
    "delay": 0.0,        # slow 模式的延迟秒数
    "requests": 0,       # 收到 /api/docker/apps 请求次数
}

PORT = 19977


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  -> " + str(extra)[:500]))


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api/docker/apps"):
            STATE["requests"] += 1
            n = STATE["requests"]
            mode = STATE["mode"]
            if mode == "slow":
                time.sleep(STATE["delay"])
                mode = "ok"
            if mode == "ok":
                body = json.dumps({"success": True, "items": [
                    {"name": "openlist", "state": "running", "image": "x",
                     "ports": [{"public": 5244, "private": 5244,
                                "type": "tcp"}],
                     "pkgName": "fnstyle-dk-openlist", "published": False,
                     "suggestPort": 5244, "externalUrl": ""}],
                    "hidden": []}).encode()
            else:
                body = json.dumps({"success": False,
                                   "error": "Docker daemon 无响应"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True
            return
        # ---- 静态资源 ----
        rel = self.path.split("?")[0].lstrip("/")
        p = os.path.join(UI, rel) if rel else os.path.join(UI, "index.html")
        if os.path.isfile(p):
            with open(p, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def status_of(page):
    try:
        return page.eval_on_selector("#dockerStatusLine", "e => e.textContent")
    except Exception:
        return ""


def count_items(page):
    return page.eval_on_selector_all(".docker-item", "els => els.length")


def main():
    srv = S(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.6)

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        url = "http://127.0.0.1:%d/" % PORT

        # ================================================================
        print("\n=== 场景 1：慢响应（3 秒）⇒ 状态行应显示「已用 N 秒」 ===")
        STATE["mode"] = "slow"
        STATE["delay"] = 3.0
        STATE["requests"] = 0
        page.goto(url, wait_until="domcontentloaded")
        page.click('.tab[data-tab="tools"]')
        # ⚠️ v1.2.44：卡片默认收起 ⇒ 先展开，否则状态行不可见
        expand_tools_cards(page, ["#toolsDockerCard"])
        # 等 2 秒：此时首个请求还在飞，但计时器已跑起来
        page.wait_for_timeout(2000)
        st = status_of(page)
        print("       2 秒时状态行: %r" % st)
        check("1.1 加载中状态行包含「已用 N 秒」",
              "已用" in st and "秒" in st, st)
        check("1.2 秒数 ≥ 1（计时器真的在跑）",
              any(("已用 %d 秒" % n) in st for n in (1, 2, 3)), st)
        check("1.3 仍在 loading 态（未提前失败）",
              page.eval_on_selector_all("#dockerAppList .loading",
                                        "els => els.length") == 1, st)
        # 等它完成
        for _ in range(80):
            page.wait_for_timeout(250)
            if count_items(page) > 0:
                break
        check("1.4 最终渲染出条目", count_items(page) > 0, count_items(page))
        st2 = status_of(page)
        check("1.5 成功后状态行显示计数",
              "共 1 个 Docker 应用" in st2, st2)
        check("1.6 成功后不再显示「已用 N 秒」",
              "已用" not in st2, st2)

        # ================================================================
        print("\n=== 场景 2：持续失败 ⇒ 自动重试 2 次（共 3 次请求）===")
        STATE["mode"] = "fail"
        STATE["requests"] = 0
        page.goto(url, wait_until="domcontentloaded")
        page.click('.tab[data-tab="tools"]')
        # ⚠️ v1.2.44：卡片默认收起 ⇒ 先展开
        expand_tools_cards(page, ["#toolsDockerCard"])
        # 自动重试间隔 1.2s + 2.4s ⇒ 3 次请求在 ~4 秒内完成
        for _ in range(120):
            page.wait_for_timeout(250)
            if STATE["requests"] >= 3 and page.query_selector("#btnDockerRetry"):
                break
        print("       请求次数: %d" % STATE["requests"])
        st3 = status_of(page)
        print("       状态行: %r" % st3)
        check("2.1 自动重试发生（总请求次数 ≥ 3）",
              STATE["requests"] >= 3, STATE["requests"])
        check("2.2 最多重试 2 次（总请求次数 = 3，不无限重试）",
              STATE["requests"] == 3, STATE["requests"])
        check("2.3 最终状态行显示读取失败",
              "读取失败" in st3, st3)
        check("2.4 渲染出「重试」按钮",
              page.query_selector("#btnDockerRetry") is not None, st3)

        # ================================================================
        print("\n=== 场景 3：点「重试」按钮 ⇒ 重新发起请求 ===")
        before = STATE["requests"]
        page.click("#btnDockerRetry")
        for _ in range(60):
            page.wait_for_timeout(250)
            if STATE["requests"] > before:
                break
        print("       点击前 %d 次，点击后 %d 次" % (before, STATE["requests"]))
        check("3.1 点击「重试」后确实重新发起请求",
              STATE["requests"] > before,
              (before, STATE["requests"]))

        # ================================================================
        print("\n=== 场景 4：失败后 loaded 复位 ⇒ 切走再切回能自动重载 ===")
        # 此时仍是 fail 模式；先把按钮点掉，等它进入最终失败态
        for _ in range(120):
            page.wait_for_timeout(250)
            if page.query_selector("#btnDockerRetry"):
                break
        STATE["requests"] = 0
        # 切到别的标签，再切回「系统工具」
        page.click('.tab[data-tab="monitor"]')
        page.wait_for_timeout(300)
        page.click('.tab[data-tab="tools"]')
        # ⚠️ v1.2.44：卡片默认收起 ⇒ 先展开
        expand_tools_cards(page, ["#toolsDockerCard"])
        for _ in range(120):
            page.wait_for_timeout(250)
            if STATE["requests"] > 0:
                break
        print("       切回标签后请求次数: %d" % STATE["requests"])
        check("4.1 失败后切回标签会**自动重新加载**（不用手动点刷新）",
              STATE["requests"] > 0, STATE["requests"])
        check("4.2 不再是永久停在失败态（有请求发出）",
              STATE["requests"] >= 1, STATE["requests"])

        # ================================================================
        print("\n=== 场景 5：恢复正常后刷新列表能成功 ===")
        STATE["mode"] = "ok"
        STATE["requests"] = 0
        page.click("#btnDockerRefresh")
        for _ in range(80):
            page.wait_for_timeout(250)
            if count_items(page) > 0:
                break
        st5 = status_of(page)
        print("       状态行: %r  条目数: %d" % (st5, count_items(page)))
        check("5.1 恢复正常后能渲染出条目", count_items(page) > 0,
              count_items(page))
        check("5.2 状态行显示计数",
              "共 1 个 Docker 应用" in st5, st5)

        check("5.3 无 JS 运行时错误", not errs, errs[:3])
        browser.close()

    print("\n=== 结果 ===")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    for f in FAIL:
        print("  FAILED: %s" % f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
