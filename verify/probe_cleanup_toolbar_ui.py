#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.34 浏览器级探针：系统清理「选择按钮布局 + 安全项取消态」。

老板需求（2026-12-11，截图驱动）：
    ① 「选择所有项目（全部）」按钮调整到**标签行右侧**显示
    ② 点击「所有安全项」按钮后按钮变为「取消选择所有安全项」
    ③ 按钮行**靠左对齐**显示

本探针在**真实浏览器**里加载真实的 index.html + app.css + cleanup.js，
用 getBoundingClientRect() 实测像素（★ 绝不用肉眼判断对齐），覆盖：

  [A] 结构：#clBulkGlobal 与 #cleanupTabs 是 #cleanupToolbar 下的兄弟节点；
            #cleanupBulk（按钮行）已**移出**工具条 ⇒ 独立第二行
  [B] 几何：全局按钮右边缘贴齐工具条右边缘（margin-left:auto 生效）
  [B2] 几何：按钮行**靠左对齐**（不再 margin-left:auto 推右）
  [C] 几何：全局按钮与标签组**同一行**；按钮行在标签行**下方**
  [D] 三档宽度（1440 / 980 / 760）不溢出、不折行错位
  [E] 交互：选择阶段**不弹 prompt**（v1.2.33 闸门下移）
  [F] 交互：取消本类**不影响其它分类**
  [G] 渲染稳定性：反复切分组 ⇒ 按钮不消失、事件绑定不丢
  [I] 交互：安全项按钮「选中所有安全项」⇄「取消选择所有安全项」切换
            （★ 只撤本类 safe，**不碰 caution**、**不影响其它分类**）

跑法：python3 verify/probe_cleanup_toolbar_ui.py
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

# 实机形态：safe 少量、caution 大量（多为悬空数据卷）
KINDS_META = {
    "docker_dangling_image": {"group": "docker", "label": "悬空镜像", "risk": "safe"},
    "docker_dangling_volume": {"group": "docker", "label": "悬空数据卷", "risk": "caution"},
    "docker_logs": {"group": "docker", "label": "容器日志", "risk": "safe"},
    "app_meta_shell": {"group": "app", "label": "应用元数据空壳", "risk": "safe"},
    "app_shares_orphan": {"group": "app", "label": "应用数据共享孤儿", "risk": "caution"},
    "app_data_residue": {"group": "app", "label": "应用数据残留", "risk": "caution"},
    "sys_log_old": {"group": "system", "label": "系统旧日志", "risk": "safe"},
    "sys_pkg_cache": {"group": "system", "label": "软件包缓存", "risk": "safe"},
    "sys_trim_log": {"group": "system", "label": "fnOS 服务日志", "risk": "safe"},
    "app_host_conf_residue": {"group": "app", "label": "宿主配置残留", "risk": "safe"},
    "sys_man_cache": {"group": "system", "label": "手册页缓存", "risk": "safe"},
    "sys_app_log_rotate": {"group": "system", "label": "应用日志轮转", "risk": "safe"},
}

GROUPS = [
    {"key": "app", "title": "应用", "icon": "📦"},
    # ⚠️ v1.2.35：AI 工具操作残留分类已下线（老板需求：去掉该清理分类）
    {"key": "docker", "title": "Docker", "icon": "🐳"},
    {"key": "system", "title": "系统", "icon": "🧹"},
]

SCAN_ITEMS = []
for i in range(3):
    SCAN_ITEMS.append({
        "kind": "docker_dangling_image", "path": "image:img%d" % i,
        "label": "悬空镜像 · img%d" % i, "risk": "safe",
        "default_checked": True, "size": 484442112,
    })
for i in range(40):
    SCAN_ITEMS.append({
        "kind": "docker_dangling_volume", "path": "volume:vol%d" % i,
        "label": "悬空数据卷 · vol%d" % i, "risk": "caution",
        "default_checked": False, "size": 1048576,
    })
SCAN_ITEMS.append({
    "kind": "docker_logs", "path": "/vol1/docker/containers/aa/x-json.log",
    "label": "容器日志 · aa", "risk": "safe",
    "default_checked": True, "size": 1024,
})
for i in range(5):
    SCAN_ITEMS.append({
        "kind": "app_data_residue", "path": "/vol1/@appdata/app%d" % i,
        "label": "应用数据残留 · app%d" % i, "risk": "caution",
        "default_checked": False, "size": 346,
    })
SCAN_ITEMS.append({
    "kind": "app_meta_shell", "path": "/vol1/@appmeta/qlink2desktop",
    "label": "应用元数据空壳", "risk": "safe",
    "default_checked": True, "size": 0,
})
for i in range(4):
    SCAN_ITEMS.append({
        "kind": "sys_pkg_cache", "path": "/var/cache/apt/archives/pkg%d.deb" % i,
        "label": "软件包缓存 · pkg%d.deb" % i, "risk": "safe",
        "default_checked": True, "size": 31457280,
    })

PORT = 19978


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  -> " + str(extra)[:600]))


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    @staticmethod
    def _ctype(path):
        """⚠️ Content-Type 必须按扩展名给 —— 之前统一返回 text/html，
        浏览器会**拒绝解析**样式表（cssRules 为空）⇒ computed display 全是 UA 默认值。
        这个坑让 .cl-toolbar 的 display:flex 看起来「没生效」，其实是探针自己骗自己。"""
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
        if self.path.startswith("/api/cleanup/kinds"):
            body = json.dumps({"success": True, "kinds": [
                {"kind": k, "label": v["label"], "group": v["group"],
                 "risk": v["risk"]} for k, v in KINDS_META.items()
            ], "groups": GROUPS}).encode()
            ctype = "application/json; charset=utf-8"
        elif self.path.startswith("/api/cleanup/scan"):
            body = json.dumps({
                "success": True, "items": SCAN_ITEMS, "groups": GROUPS,
                "count": len(SCAN_ITEMS),
                "total_size": sum(i["size"] for i in SCAN_ITEMS),
                "total_size_text": "1.2 GB", "errors": [],
            }).encode()
            ctype = "application/json; charset=utf-8"
        else:
            rel = self.path.split("?")[0].lstrip("/")
            p = os.path.join(UI, rel) if rel else os.path.join(UI, "index.html")
            if not os.path.isfile(p):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            with open(p, "rb") as f:
                body = f.read()
            ctype = self._ctype(self.path.split("?")[0])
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


# 量像素辅助：屏蔽浮层（ops 规则 50）
JS_RECT = """(sel) => {
  const e = document.querySelector(sel);
  if (!e) return null;
  const r = e.getBoundingClientRect();
  return {l: r.left, r: r.right, t: r.top, b: r.bottom,
          w: r.width, h: r.height};
}"""


def rect(page, sel):
    return page.evaluate(JS_RECT, sel)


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

        # 进「系统工具」标签并扫描（走真实路径：点「开始扫描」按钮）
        page.goto(url, wait_until="domcontentloaded")
        page.click('.tab[data-tab="tools"]')
        page.wait_for_timeout(400)
        # ⚠️ v1.2.44：系统工具卡片改为**默认收起** ⇒ 卡片体内元素
        #    offsetWidth/offsetHeight 全为 0 ⇒ 可见性/点击断言会假阴性。
        #    ⇒ 测试前先把「系统清理」卡片展开（模拟用户点开）。
        expand_tools_cards(page, ["#cleanupCard"])
        page.click("#btnCleanupScan")
        for _ in range(80):
            page.wait_for_timeout(200)
            r = rect(page, "#cleanupBulk")
            if r and r["w"] > 0:
                break
        page.wait_for_timeout(400)

        # ================================================================
        print("\n=== [A] 结构：全局按钮与标签是兄弟节点；按钮行独立 ===")
        rel = page.evaluate("""() => {
          const tb = document.querySelector('#cleanupToolbar');
          const tabs = document.querySelector('#cleanupTabs');
          const glob = document.querySelector('#clBulkGlobal');
          const bulk = document.querySelector('#cleanupBulk');
          if (!tb || !tabs || !glob || !bulk) return null;
          return {
            globParent: glob.parentNode === tb ? 'toolbar'
                        : (glob.parentNode ? glob.parentNode.id : 'none'),
            tabsParent: tabs.parentNode === tb ? 'toolbar'
                        : (tabs.parentNode ? tabs.parentNode.id : 'none'),
            bulkParent: bulk.parentNode === tb ? 'toolbar'
                        : (bulk.parentNode ? bulk.parentNode.id : 'none'),
            globInTabs: tabs.contains ? tabs.contains(glob) : false,
            bulkInTabs: tabs.contains ? tabs.contains(bulk) : false,
          };
        }""")
        check("A.1 ★ #clBulkGlobal 的父节点是 #cleanupToolbar（与标签同级）",
              rel and rel["globParent"] == "toolbar", rel)
        check("A.2 #cleanupTabs 的父节点是 #cleanupToolbar",
              rel and rel["tabsParent"] == "toolbar", rel)
        check("A.3 ★ 全局按钮**不在** #cleanupTabs 内部（兄弟关系）",
              rel and rel["globInTabs"] is False, rel)
        check("A.4 ★ 按钮行 #cleanupBulk 已**移出**工具条（独立第二行）",
              rel and rel["bulkParent"] != "toolbar", rel)
        check("A.5 按钮行**不在** #cleanupTabs 内部",
              rel and rel["bulkInTabs"] is False, rel)

        # ================================================================
        print("\n=== [B] 几何：全局按钮贴齐**标签行**右边缘 ===")
        tb = rect(page, "#cleanupToolbar")
        tabs = rect(page, "#cleanupTabs")
        glob = rect(page, "#clBulkGlobal")
        bulk = rect(page, "#cleanupBulk")
        check("B.1 四个元素都可见", tb and tabs and glob and bulk and glob["w"] > 0,
              (tb, tabs, glob, bulk))
        if tb and glob:
            gap = tb["r"] - glob["r"]
            check("B.2 ★ 全局按钮右边缘贴齐工具条右边缘（误差 ≤ 2px）",
                  abs(gap) <= 2, "gap=%.1f" % gap)
        if tabs and glob:
            check("B.3 全局按钮在标签组右侧（左边缘 ≥ 标签右边缘）",
                  glob["l"] >= tabs["r"] - 1,
                  "tabs.r=%.1f glob.l=%.1f" % (tabs["r"], glob["l"]))

        # ================================================================
        print("\n=== [B2] 几何：按钮行**靠左对齐**（v1.2.34 老板需求）===")
        card = rect(page, "#cleanupBulk")
        host = rect(page, "#cleanupToolbar")
        if card and host:
            # 按钮行的容器左边缘（.card-body / .tools-body 之类）——
            # 用工具条左边缘作参照（同属一个卡片内边距容器）
            left_gap = card["l"] - host["l"]
            check("B2.1 ★ 按钮行左边缘与工具条左边缘对齐（误差 ≤ 2px）",
                  abs(left_gap) <= 2, "left_gap=%.1f" % left_gap)
        # 按钮行内部第一个元素（计数）应贴按钮行左边缘
        cnt = rect(page, "#clBulkCount")
        if card and cnt:
            inner = cnt["l"] - card["l"]
            check("B2.2 ★ 按钮行内首元素贴左（内边距 ≤ 12px，不靠右）",
                  inner <= 12, "inner=%.1f" % inner)

        # ================================================================
        print("\n=== [C] 几何：全局按钮与标签**同一行** ===")
        if tabs and glob:
            c1 = (tabs["t"] + tabs["b"]) / 2
            c2 = (glob["t"] + glob["b"]) / 2
            check("C.1 ★ 标签组与全局按钮垂直中心相差 ≤ 6px（同一行）",
                  abs(c1 - c2) <= 6,
                  "tabs_c=%.1f glob_c=%.1f diff=%.1f" % (c1, c2, abs(c1 - c2)))
            check("C.2 两者顶部相差 ≤ 6px",
                  abs(tabs["t"] - glob["t"]) <= 6,
                  "tabs.t=%.1f glob.t=%.1f" % (tabs["t"], glob["t"]))
        # ★ 按钮行必须在标签行**下方**（v1.2.34：两行）
        if tabs and bulk:
            check("C.3 ★ 按钮行在标签行**下方**（不重叠）",
                  bulk["t"] >= tabs["b"] - 1,
                  "tabs.b=%.1f bulk.t=%.1f" % (tabs["b"], bulk["t"]))

        # ================================================================
        print("\n=== [D] 三档宽度：不溢出、不折行错位 ===")
        for w in (1440, 980, 760):
            page.set_viewport_size({"width": w, "height": 1000})
            page.wait_for_timeout(350)
            tb = rect(page, "#cleanupToolbar")
            glob = rect(page, "#clBulkGlobal")
            tabs = rect(page, "#cleanupTabs")
            bulk = rect(page, "#cleanupBulk")
            check("D.%d [%dpx] 工具条不超出视口右边界" % (w, w),
                  tb and tb["r"] <= w + 1, tb)
            check("D.%d [%dpx] 全局按钮不超出视口右边界" % (w, w),
                  glob and glob["r"] <= w + 1, glob)
            check("D.%d [%dpx] 标签组不超出视口右边界" % (w, w),
                  tabs and tabs["r"] <= w + 1, tabs)
            check("D.%d [%dpx] 按钮行不超出视口右边界" % (w, w),
                  bulk and bulk["r"] <= w + 1, bulk)
            if tb and glob:
                gap = tb["r"] - glob["r"]
                check("D.%d [%dpx] 全局按钮仍贴右（误差 ≤ 2px）" % (w, w),
                      abs(gap) <= 2, "gap=%.1f" % gap)
        page.set_viewport_size({"width": 1440, "height": 1000})
        page.wait_for_timeout(300)

        # ================================================================
        print("\n=== [E] 交互：选择阶段**不弹确认词**（v1.2.33 老板拍板）===")
        # 切到 docker 组（caution 最多）
        page.click('#cleanupTabs [data-cl-group="docker"]')
        page.wait_for_timeout(300)
        # 覆盖 prompt 记录调用；选择阶段的按钮**不应**触发它
        result = page.evaluate("""() => {
          const orig = window.prompt;
          let called = null;
          window.prompt = (msg, def) => { called = {msg: msg, def: def}; return '删除'; };
          const T = window.FnStyleCleanup._test;
          const ok = T.selectCurrentAll();
          window.prompt = orig;
          return { ok: ok, called: called,
                   allChecked: T.isCurrentAllChecked() };
        }""")
        check("E.1 ★ 选择阶段**没有弹 prompt**（闸门下移到执行时）",
              result["called"] is None, result["called"])
        check("E.2 本类全选返回 true", result["ok"] is True, result)
        check("E.3 ★ 本类全部勾上（含 caution）",
              result["allChecked"] is True, result)

        # 全局全选同样不应弹 prompt
        result_g = page.evaluate("""() => {
          const orig = window.prompt;
          let called = null;
          window.prompt = (msg, def) => { called = {msg: msg, def: def}; return '删除'; };
          const T = window.FnStyleCleanup._test;
          const ok = T.selectGlobalAll();
          window.prompt = orig;
          return { ok: ok, called: called,
                   globalAll: T.isGlobalAllChecked() };
        }""")
        check("E.4 ★ 全局全选也没有弹 prompt", result_g["called"] is None,
              result_g["called"])
        check("E.5 全局全选返回 true", result_g["ok"] is True, result_g)
        check("E.6 ★ 全局全部勾上", result_g["globalAll"] is True, result_g)

        # ================================================================
        print("\n=== [F] 交互：取消本类**不影响其它分类**（作用域正确）===")
        # 先全局全选（所有分类都勾上），再点本类「取消选中本类所有项目」
        page.evaluate("() => window.FnStyleCleanup._test.selectGlobalAll()")
        before = page.evaluate(
            "() => window.FnStyleCleanup._test.checkedKeys().length")
        # ⚠️ 全局总项数 ≠ currentList().length（后者是**当前分类**的项数）
        total_items = page.evaluate(
            "() => window.FnStyleCleanup._test.allItemCount()")
        cur_total = page.evaluate(
            """() => {
              const T = window.FnStyleCleanup._test;
              return T.currentList().length;
            }""")
        page.click("#btnCleanupSelectCurrent")
        page.wait_for_timeout(250)
        after = page.evaluate(
            """() => {
              const T = window.FnStyleCleanup._test;
              return {cur: T.isCurrentAllChecked(), n: T.checkedKeys().length};
            }""")
        check("F.0 前置：全局全选后所有项都勾上",
              before == total_items, (before, total_items))
        check("F.1 点本类按钮后本类已取消勾选",
              after["cur"] is False, after)
        check("F.2 ★ 减少的勾选数恰好等于本类项数（其它分类不受影响）",
              before - after["n"] == cur_total,
              "before=%d after=%d diff=%d curTotal=%d"
              % (before, after["n"], before - after["n"], cur_total))

        # ================================================================
        print("\n=== [G] 渲染稳定性：反复切分组后按钮组不丢 ===")
        for g in ("app", "docker", "system", "app", "docker"):
            page.click('#cleanupTabs [data-cl-group="%s"]' % g)
            page.wait_for_timeout(160)
        bulk2 = rect(page, "#cleanupBulk")
        tb2 = rect(page, "#cleanupToolbar")
        glob2 = rect(page, "#clBulkGlobal")
        check("G.1 反复切分组后按钮行仍在", bulk2 and bulk2["w"] > 0, bulk2)
        check("G.2 ★ 全局按钮仍在工具条里（没被标签重渲染清掉）",
              tb2 and glob2 and abs(tb2["r"] - glob2["r"]) <= 2,
              (tb2, glob2))
        # 事件绑定还在？（点本类按钮应能改变勾选数）
        clickable = page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          const before = T.checkedKeys().length;
          const b = document.querySelector('#btnCleanupSelectCurrent');
          if (!b || b.hidden) return {skip: true, before: before};
          return {skip: false, before: before, hidden: b.hidden,
                  text: b.textContent};
        }""")
        check("G.3 ★ 本类按钮在切分组后仍可见",
              not clickable.get("skip"), clickable)
        # 全局按钮同样要活着
        glob = page.evaluate("""() => {
          const b = document.querySelector('#btnCleanupSelectAll');
          return {exists: !!b, hidden: b ? b.hidden : null,
                  text: b ? b.textContent : ''};
        }""")
        check("G.4 ★ 全局按钮在切分组后仍可见",
              glob["exists"] and glob["hidden"] is False, glob)

        # ================================================================
        print("\n=== [I] 交互：安全项按钮的取消态（v1.2.34 老板需求）===")
        # ★★ 前置重置：F 段做过「全局全选 → 取消本类」，把 safe 的勾选态搅乱了
        #   （本类 safe 被取消 ⇒ 按钮不再是「取消选择所有安全项」态）。
        #   而 [I] 断言的前提是「safe 默认全勾」⇒ 这里必须先回到该状态，
        #   否则断言的是**被污染的状态**⇒ 假红。
        #   ⚠️ 用 _test.setItems 重建 ⇒ checked 回到 default_checked（=safe 全勾）。
        page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          T.setItems(T.allItems(), T.kindsMeta());
          T.render();
        }""")
        # 切到 docker 组（safe 少、caution 多）⇒ 便于验证「不碰 caution」
        page.click('#cleanupTabs [data-cl-group="docker"]')
        page.wait_for_timeout(250)

        st = page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          const b = document.querySelector('#btnCleanupSelectCurrentSafe');
          return {text: b ? b.textContent : '',
                  allSafe: T.isCurrentAllSafeChecked(),
                  safeN: T.currentSafe().length,
                  curN: T.currentList().length};
        }""")
        # ★ 前置：docker 组的安全项**默认就是勾上的**（default_checked=safe）
        #   ⇒ 初始就处于「取消选择所有安全项」态
        check("I.1 ★ 安全项默认已勾 ⇒ 按钮文案 = 「取消选择所有安全项」",
              st["text"] == "取消选择所有安全项", st)
        check("I.2 ★ 初始 isCurrentAllSafeChecked = true（默认勾选语义）",
              st["allSafe"] is True, st)

        # 点一次 ⇒ 撤销本类 safe 勾选 ⇒ 按钮变回「选中所有安全项」
        page.click("#btnCleanupSelectCurrentSafe")
        page.wait_for_timeout(250)
        st2 = page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          const b = document.querySelector('#btnCleanupSelectCurrentSafe');
          return {text: b ? b.textContent : '',
                  allSafe: T.isCurrentAllSafeChecked(),
                  safeChecked: T.currentSafe().filter(
                      it => T.isChecked(it)).length,
                  cautionChecked: T.currentList().filter(
                      it => it.risk === 'caution' && T.isChecked(it)).length};
        }""")
        check("I.3 ★ 点一次后文案变回「选中所有安全项」",
              st2["text"] == "选中所有安全项", st2)
        check("I.4 ★ 本类安全项勾选数归零",
              st2["safeChecked"] == 0, st2)
        check("I.5 ★ isCurrentAllSafeChecked = false",
              st2["allSafe"] is False, st2)
        check("I.6 ★ 需确认项的勾选**一个都没动**（仍是 0）",
              st2["cautionChecked"] == 0, st2)

        # 再点一次 ⇒ 恢复勾选 ⇒ 文案又变「取消选择所有安全项」
        page.click("#btnCleanupSelectCurrentSafe")
        page.wait_for_timeout(250)
        st3 = page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          const b = document.querySelector('#btnCleanupSelectCurrentSafe');
          return {text: b ? b.textContent : '',
                  allSafe: T.isCurrentAllSafeChecked(),
                  safeChecked: T.currentSafe().filter(
                      it => T.isChecked(it)).length};
        }""")
        check("I.7 ★ 再点一次文案回到「取消选择所有安全项」",
              st3["text"] == "取消选择所有安全项", st3)
        check("I.8 ★ 本类安全项全部恢复勾选",
              st3["safeChecked"] == st2["safeChecked"] + st["safeN"], st3)

        # ★ 作用域：取消**本类**安全项**不得**影响**其它分类**的安全项。
        #   ⚠️ 测法要点：必须在 **docker 组**点取消，然后去 **app 组**查勾选数。
        #     反过来（在 app 组点取消）测的是「取消 app 组自己」⇒ 必然减少，
        #     那是本按钮的正常语义，不是作用域越权。
        page.evaluate("() => window.FnStyleCleanup._test.selectGlobalAll()")
        page.wait_for_timeout(200)
        # 先切到 app 组记录 safe 勾选数（全局全选后应全勾）
        page.click('#cleanupTabs [data-cl-group="app"]')
        page.wait_for_timeout(250)
        app_safe_before = page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          return T.currentSafe().filter(it => T.isChecked(it)).length;
        }""")
        # 切到 docker 组点「取消选择所有安全项」
        page.click('#cleanupTabs [data-cl-group="docker"]')
        page.wait_for_timeout(250)
        # ★ 必须真的点一下按钮，否则测的是「没点过」的状态
        page.click("#btnCleanupSelectCurrentSafe")
        page.wait_for_timeout(250)
        docker_safe_after = page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          return T.currentSafe().filter(it => T.isChecked(it)).length;
        }""")
        # 回到 app 组查它的 safe 勾选数（应与 before 完全一致）
        page.click('#cleanupTabs [data-cl-group="app"]')
        page.wait_for_timeout(250)
        app_safe_after = page.evaluate("""() => {
          const T = window.FnStyleCleanup._test;
          return T.currentSafe().filter(it => T.isChecked(it)).length;
        }""")
        check("I.9 ★ 取消本类安全项**不影响其它分类**（app 组 safe 保持全勾）",
              app_safe_after == app_safe_before,
              "before=%d after=%d" % (app_safe_before, app_safe_after))
        check("I.10 ★ 本类（docker）安全项确实被取消了（对照：说明按钮生效了）",
              docker_safe_after == 0,
              "dockerSafeAfter=%d" % docker_safe_after)

        # ================================================================
        print("\n=== [H] 无 JS 运行时错误 ===")
        real_errs = [e for e in errs if "prompt" not in e.lower()]
        check("H.1 页面无 JS 报错", len(real_errs) == 0, real_errs[:3])

        browser.close()

    print("\n" + "=" * 70)
    print("cleanup 工具条 UI 探针：通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败清单：")
        for f in FAIL:
            print("  ❌ " + f)
    print("=" * 70)
    return 1 if FAIL else 0


def asyncio_safe_accept(d):
    try:
        d.accept()
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
