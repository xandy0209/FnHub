#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""🔴 回归：Docker 面板**外网 URL 输入框**的 UI 几何与交互（v1.2.3 重写）。

★ 为什么要有这个探针（老板铁律：像素对齐用脚本实测，不靠肉眼）
--------------------------------------------------------------------------
v1.2.3 起发布面板新增「外网 URL」输入框（老板要求：发布到桌面时提供外网 URL 录入）。
它与「端口」输入框、说明文字在**同一张卡片**里 ⇒ 一旦布局不对会出：

  · 长 URL 把输入框撑爆 ⇒ 整卡反向溢出（规则 80 同款坑）
    ⇒ 「发布到桌面」按钮被挤出可视区，但整页不滚动 ⇒ **假绿**
  · 说明文字被 flex 内在尺寸顶飞
  · 窄屏（980/760）下输入框与端口框错位

⇒ 本探针用无头浏览器**实测像素**：getBoundingClientRect 逐项量，
  并在 1440 / 980 / 760 三档验证不溢出。

★ 为什么是「自托管」模式（2026-12-04 实测踩坑后重构）
--------------------------------------------------------------------------
★ WorkBuddy 的沙箱 broker 会 hook 后台子进程的**文件读取**。
  父 Bash 调用结束后 attempt 关闭 ⇒ 服务进程里 `path.read_bytes()`
  抛 `_BrokerProtocolError` ⇒ 全部 404。
  ⇒ 「进程还活着、端口还监听，但一读文件就 404」——不是服务 bug，是环境特性。
⇒ 现在改为：**探针自己用 route.fulfill 从磁盘供给资源**，
  浏览器不经过任何外部进程 ⇒ 跨调用也稳定，且不依赖 NAS、不占端口。

用法：
    python3 verify/verify_docker_desktop_modes_ui.py            # 自托管（推荐）
    python3 verify/verify_docker_desktop_modes_ui.py --url ...  # 连外部服务（调试用）
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI_DIR = os.path.join(ROOT, "app", "ui")

FAILURES = []
CHECKS = [0]

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
}


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ✅ %s" % name)
    else:
        print("  ❌ %s%s" % (name, ("  —— %s" % detail) if detail else ""))
        FAILURES.append(name)


# 注入的 mock 容器列表（覆盖：普通容器 / 已发布容器（带外网 URL 回填））
MOCK_ITEMS = [
    {"id": "aaa111", "name": "mockapp", "image": "mock/img:1", "state": "running",
     "status": "Up 2 hours", "ports": [{"public": 5244, "private": 5244,
                                        "type": "tcp"}],
     "suggestPort": 5244, "published": False, "mode": "direct",
     "externalUrl": ""},
    {"id": "bbb222", "name": "mockext", "image": "mock/ext:1",
     "state": "running", "status": "Up 1 hour",
     "ports": [{"public": 8080, "private": 8080, "type": "tcp"}],
     "suggestPort": 8080, "published": True,
     "pkgName": "fnhub-dk-mockext", "mode": "direct",
     "externalUrl": "https://my.example.com/app"},
    {"id": "ccc333", "name": "mockdone", "image": "mock/done:1", "state": "running",
     "status": "Up 3 hours",
     "ports": [{"public": 9000, "private": 9000, "type": "tcp"}],
     "suggestPort": 9000, "published": True, "pkgName": "fnhub-dk-mockdone",
     "mode": "direct", "externalUrl": ""},
]


def _setup_page(pw, args):
    browser = pw.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage"])
    ctx = browser.new_context(viewport={"width": 1440, "height": 960})
    page = ctx.new_page()

    def _route(route):
        url = route.request.url or ""
        if "api/docker/apps" in url:
            body = json.dumps({"success": True, "items": MOCK_ITEMS,
                               "hidden": []})
            route.fulfill(status=200, content_type="application/json",
                          body=body)
            return
        if "api/docker/publish" in url:
            # 记录 POST 体，供后续断言
            try:
                page._publish_body = route.request.post_data
            except Exception:
                pass
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"success": True,
                                           "message": "发布成功"}))
            return
        if args.url:
            route.continue_()
            return
        from urllib.parse import urlparse
        path = urlparse(url).path
        if path in ("", "/"):
            path = "/index.html"
        rel = path.lstrip("/")
        target = os.path.join(UI_DIR, rel)
        if not os.path.isfile(target):
            route.fulfill(status=404, content_type="text/plain",
                          body="not found: %s" % rel)
            return
        ext = os.path.splitext(target)[1].lower()
        with open(target, "rb") as f:
            data = f.read()
        route.fulfill(status=200,
                      content_type=MIME.get(ext, "application/octet-stream"),
                      body=data)
    page.route("**/*", _route)
    return browser, page


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="", help="外部服务地址（留空=自托管，推荐）")
    ap.add_argument("--shot", default="")
    args = ap.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print("❌ 缺 playwright：%r" % (e,))
        return 2

    print("=" * 70)
    print("Docker 面板 · 外网 URL 输入框 UI 几何回归（v1.2.3）")
    print("=" * 70)
    print("模式：%s" % ("外部服务 %s" % args.url if args.url
                        else "自托管（从磁盘供给资源）"))

    with sync_playwright() as pw:
        browser, page = _setup_page(pw, args)
        target_url = args.url or "http://fnhub.local/index.html"
        try:
            page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            print("❌ 打开页面失败：%r" % (e,))
            browser.close()
            return 2

        try:
            page.click('[data-tab="tools"]', timeout=8000)
            page.wait_for_timeout(700)
        except Exception as e:
            print("❌ 切 tab 失败：%r" % (e,))
            try:
                print("   页面正文前 300 字：%r" % (page.inner_text("body") or "")[:300])
            except Exception:
                pass
            browser.close()
            return 2

        try:
            page.wait_for_selector(".docker-item", timeout=10000)
            page.wait_for_timeout(400)
        except Exception as e:
            print("❌ Docker 列表未渲染：%r" % (e,))
            browser.close()
            return 2

        # ------------------------------------------------------------ ①
        print("\n【①】形态下拉已下线（v1.2.3 只有一种形态）")
        n_mode = page.locator(".docker-item .di-mode").count()
        check("页面无 .di-mode 下拉", n_mode == 0, "实测 %d 个" % n_mode)
        n_hint = page.locator(".docker-item .di-mode-hint").count()
        check("页面无 .di-mode-hint 说明", n_hint == 0, "实测 %d 个" % n_hint)

        # ------------------------------------------------------------ ②
        print("\n【②】外网 URL 输入框存在（未发布态才有）")
        n_ext = page.locator(".docker-item .di-ext-url").count()
        # mock 里 2 个未发布 + 1 个已发布 ⇒ 已发布态不渲染输入框
        check("未发布容器有外网 URL 输入框", n_ext == 1, "实测 %d 个" % n_ext)
        n_row = page.locator(".docker-item .di-ext-row").count()
        check("外网 URL 行容器存在", n_row == 1, "实测 %d 个" % n_row)
        n_exthint = page.locator(".docker-item .di-ext-hint").count()
        check("外网 URL 说明存在", n_exthint == 1, "实测 %d 个" % n_exthint)

        # ------------------------------------------------------------ ③
        print("\n【③】输入框与端口框同高、基线对齐")
        g = page.evaluate("""() => {
          const item = document.querySelector('.docker-item');
          if (!item) return null;
          const port = item.querySelector('.di-port');
          const ext  = item.querySelector('.di-ext-url');
          const row  = item.querySelector('.di-ext-row');
          const hint = item.querySelector('.di-ext-hint');
          const btn  = item.querySelector('[data-publish]');
          const act  = item.querySelector('.di-action');
          const ir = item.getBoundingClientRect();
          const pr = port ? port.getBoundingClientRect() : null;
          const er = ext  ? ext.getBoundingClientRect()  : null;
          const rr = row  ? row.getBoundingClientRect()  : null;
          const hr = hint ? hint.getBoundingClientRect() : null;
          const br = btn  ? btn.getBoundingClientRect()  : null;
          const ar = act  ? act.getBoundingClientRect()  : null;
          return {
            itemW: ir.width, itemRight: ir.right,
            portH: pr ? pr.height : null, portTop: pr ? pr.top : null,
            extH:  er ? er.height  : null, extTop:  er ? er.top  : null,
            extW:  er ? er.width   : null,
            rowW:  rr ? rr.width   : null,
            hintH: hr ? hr.height  : null,
            btnRight: br ? br.right : null,
            btnW: br ? br.width : null,
            actRight: ar ? ar.right : null,
            scrollW: document.documentElement.scrollWidth,
            clientW: document.documentElement.clientWidth
          };
        }""")
        check("取到几何数据", g is not None)
        if g:
            check("输入框高度 = 端口框高度（±1.5px）",
                  abs(g["extH"] - g["portH"]) <= 1.5,
                  "ext=%.1f port=%.1f" % (g["extH"], g["portH"]))
            check("外网 URL 行宽 ≤ 卡片宽（不撑爆）",
                  g["rowW"] <= g["itemW"] + 1.5,
                  "row=%.1f item=%.1f" % (g["rowW"], g["itemW"]))
            check("「发布到桌面」按钮在卡片可视区内",
                  g["btnRight"] is not None and g["btnRight"] <= g["itemRight"] + 1.5,
                  "btnRight=%.1f itemRight=%.1f" % (g["btnRight"], g["itemRight"]))
            check("整页无横向溢出",
                  g["scrollW"] <= g["clientW"] + 1,
                  "scrollW=%.1f clientW=%.1f" % (g["scrollW"], g["clientW"]))
            check("说明文字有高度（未塌陷）",
                  g["hintH"] is not None and g["hintH"] > 8,
                  "hintH=%s" % g["hintH"])

        # ------------------------------------------------------------ ④
        print("\n【④】实时校验：http:// 触发混合内容警告")
        page.fill(".docker-item .di-ext-url", "http://insecure.example.com")
        page.wait_for_timeout(300)
        hint_cls = page.get_attribute(".docker-item .di-ext-hint", "class") or ""
        hint_txt = page.inner_text(".docker-item .di-ext-hint") or ""
        check("说明行标记为 err", "err" in hint_cls, hint_cls)
        check("提示提到混合内容/HTTPS",
              ("混合内容" in hint_txt) or ("https" in hint_txt.lower()),
              hint_txt[:120])

        page.fill(".docker-item .di-ext-url", "https://ok.example.com")
        page.wait_for_timeout(300)
        hint_cls2 = page.get_attribute(".docker-item .di-ext-hint", "class") or ""
        check("https 切换为 ok 标记", "ok" in hint_cls2, hint_cls2)

        page.fill(".docker-item .di-ext-url", "ftp://bad.example.com")
        page.wait_for_timeout(300)
        hint_cls3 = page.get_attribute(".docker-item .di-ext-hint", "class") or ""
        check("非法 scheme 标记为 err", "err" in hint_cls3, hint_cls3)

        # ------------------------------------------------------------ ⑤
        print("\n【⑤】窄屏（980 / 760）不溢出、按钮仍可见")
        for w in (980, 760):
            page.set_viewport_size({"width": w, "height": 960})
            page.wait_for_timeout(350)
            g2 = page.evaluate("""() => {
              const item = document.querySelector('.docker-item');
              const btn  = item ? item.querySelector('[data-publish]') : null;
              const ir   = item ? item.getBoundingClientRect() : null;
              const br   = btn ? btn.getBoundingClientRect() : null;
              return {
                itemRight: ir ? ir.right : null,
                btnRight:  br ? br.right  : null,
                btnVisible: br ? (br.width > 0 && br.right <= (ir?ir.right:0) + 1.5)
                               : false,
                scrollW: document.documentElement.scrollWidth,
                clientW: document.documentElement.clientWidth
              };
            }""")
            check("%dpx：无横向溢出" % w,
                  g2["scrollW"] <= g2["clientW"] + 1,
                  "scrollW=%.1f clientW=%.1f" % (g2["scrollW"], g2["clientW"]))
            check("%dpx：「发布到桌面」按钮可见" % w,
                  g2["btnVisible"],
                  "btnRight=%.1f itemRight=%.1f" % (g2["btnRight"],
                                                    g2["itemRight"]))
        page.set_viewport_size({"width": 1440, "height": 960})
        page.wait_for_timeout(250)

        # ------------------------------------------------------------ ⑥
        print("\n【⑥】发布时 POST 带 externalUrl（且不再带 mode）")
        page.fill(".docker-item .di-ext-url", "https://publish.example.com/x")
        page.wait_for_timeout(200)
        page.click(".docker-item [data-publish]")
        page.wait_for_timeout(900)
        body = getattr(page, "_publish_body", None)
        check("捕获到 publish 请求体", body is not None, repr(body))
        if body:
            try:
                b = json.loads(body)
            except Exception:
                b = {}
            check("请求体含 externalUrl",
                  b.get("externalUrl") == "https://publish.example.com/x",
                  repr(b))
            check("请求体含 port", str(b.get("port")) == "5244", repr(b))
            check("请求体**不含** mode（形态已下线）", "mode" not in b, repr(b))

        if args.shot:
            try:
                page.screenshot(path=args.shot, full_page=False)
                print("  📷 截图：%s" % args.shot)
            except Exception as e:
                print("  ⚠️ 截图失败：%r" % (e,))

        browser.close()

    # ---------------------------------------------------------------- 汇总
    print("\n" + "=" * 70)
    if FAILURES:
        print("❌ 失败 %d / %d：" % (len(FAILURES), CHECKS[0]))
        for f in FAILURES:
            print("   - %s" % f)
        print("=" * 70)
        return 1
    print("✅ 全部通过（%d 项断言）" % CHECKS[0])
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
