#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""渲染探针：把「Fn在线影视插件」卡片放到真实浏览器里渲染并断言。

★ 为什么需要这个探针：
  卡片是**前端产物**——HTML 结构 / CSS 变量 / 按钮显隐逻辑 / 状态文案，
  光看源码无法确认「渲染出来对不对」。本探针用 Playwright 加载真实
  index.html（走本地 9911 测试服务，接口打桩），注入 4 种后端状态，
  逐项断言 DOM 表现，并截图留档。

★ 四种场景（对应后端 status() 的四种典型返回）：
    A. 未安装 + 依赖就绪      ⇒ 显示「一键安装」，隐藏「一键升级」
    B. 已安装且已是最新        ⇒ 两个按钮都隐藏
    C. 已安装 + 有新版本      ⇒ 显示「一键升级」
    D. 查不到安装状态（NAS 不可达）⇒ 显示「无法确认」，**不显示安装按钮**
                                （最关键的一条：误显示会让用户重复安装）
    E. 依赖未就绪             ⇒ 显示黄色依赖提示，且**不显示**安装按钮

用法：
    python3 verify/probe_fnm_card_ui.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _expand_tools_cards import expand_tools_cards  # noqa: E402

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI_DIR = os.path.join(ROOT, "app", "ui")
SHOT_DIR = os.path.join(ROOT, "verify", "shots")

# 四种后端状态桩
STATES = {
    "A_not_installed": {
        "success": True, "installed": False, "installedVersion": "",
        "installedStatus": "", "queryable": True, "latestVersion": "1.0.0",
        "updateAvailable": False, "releaseUrl": "https://github.com/xandy0209/fnm-lite",
        "notes": "首个公开版本。", "publishedAt": "2026-12-12T13:24:16Z",
        "dependencyReady": True, "dependencyError": "", "installable": True,
        "remoteOk": True, "remoteError": "", "error": "", "phase": "idle",
        "progress": 0, "message": "", "stateError": "",
    },
    "B_installed_latest": {
        "success": True, "installed": True, "installedVersion": "1.0.0",
        "installedStatus": "running", "queryable": True, "latestVersion": "1.0.0",
        "updateAvailable": False, "releaseUrl": "https://github.com/xandy0209/fnm-lite",
        "notes": "首个公开版本。", "publishedAt": "2026-12-12T13:24:16Z",
        "dependencyReady": True, "dependencyError": "", "installable": True,
        "remoteOk": True, "remoteError": "", "error": "", "phase": "idle",
        "progress": 0, "message": "", "stateError": "",
    },
    "C_update_available": {
        "success": True, "installed": True, "installedVersion": "1.0.0",
        "installedStatus": "running", "queryable": True, "latestVersion": "1.1.0",
        "updateAvailable": True, "releaseUrl": "https://github.com/xandy0209/fnm-lite",
        "notes": "新增多源聚合。", "publishedAt": "2026-12-13T10:00:00Z",
        "dependencyReady": True, "dependencyError": "", "installable": True,
        "remoteOk": True, "remoteError": "", "error": "", "phase": "idle",
        "progress": 0, "message": "", "stateError": "",
    },
    "D_unqueryable": {
        "success": True, "installed": False, "installedVersion": "",
        "installedStatus": "", "queryable": False, "latestVersion": "1.0.0",
        "updateAvailable": False, "releaseUrl": "https://github.com/xandy0209/fnm-lite",
        "notes": "", "publishedAt": "", "dependencyReady": False,
        "dependencyError": "无法读取应用中心已装列表", "installable": False,
        "remoteOk": True, "remoteError": "",
        "error": "找不到 appcenter-cli（应用中心 CLI），无法确认安装状态",
        "phase": "idle", "progress": 0, "message": "", "stateError": "",
    },
    "E_dep_not_ready": {
        "success": True, "installed": False, "installedVersion": "",
        "installedStatus": "", "queryable": True, "latestVersion": "1.0.0",
        "updateAvailable": False, "releaseUrl": "https://github.com/xandy0209/fnm-lite",
        "notes": "", "publishedAt": "",
        "dependencyReady": False,
        "dependencyError": "未检测到官方「影视（trim.media）」，请先在应用中心安装并启动它",
        "installable": False, "remoteOk": True, "remoteError": "", "error": "",
        "phase": "idle", "progress": 0, "message": "", "stateError": "",
    },
}

FAILURES = []
# ★ 断言计数器 —— 结尾必须输出「通过 N 项，失败 N 项」，
#   这是 verify/_run_regression_risk.py 识别探针结果的**固定契约**
#   （它只认三种格式：/「通过 N 项，失败 N 项」/「通过 N / 失败 N」/「N / N 通过」）。
#   不按契约输出 ⇒ 回归器判 ERROR（假红），即使断言其实全绿。
CHECKS = {"pass": 0, "fail": 0}


def check(name, cond, extra=""):
    mark = "✅" if cond else "❌"
    print("  %s %s%s" % (mark, name, ("  → " + str(extra)) if (extra and not cond) else ""))
    if cond:
        CHECKS["pass"] += 1
    else:
        CHECKS["fail"] += 1
        FAILURES.append(name)
    return cond


def main():
    from playwright.sync_api import sync_playwright

    os.makedirs(SHOT_DIR, exist_ok=True)

    # 本地静态服务（只需要能取 index.html / css / js）
    import http.server
    import socketserver
    import threading

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=UI_DIR, **kw)

        def log_message(self, *a):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    srv.allow_reuse_address = True
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/index.html" % port

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for key, st in STATES.items():
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            # 拦掉 status 接口，返回桩数据
            page.route("**/api/fnm/status", lambda route: route.fulfill(
                status=200, content_type="application/json; charset=utf-8",
                body=json.dumps(st, ensure_ascii=False)))
            page.route("**/api/fnm/install", lambda route: route.fulfill(
                status=200, content_type="application/json; charset=utf-8",
                body=json.dumps({"success": True, "message": "已开始安装"})))
            page.route("**/api/fnm/upgrade", lambda route: route.fulfill(
                status=200, content_type="application/json; charset=utf-8",
                body=json.dumps({"success": True, "message": "已开始升级"})))
            page.goto(base, wait_until="domcontentloaded")
            page.wait_for_timeout(700)
            # ★ v1.2.72：Fn在线影视插件已从「系统工具」拆出，单独成标签
            #   （data-tab="fnm"，位于「☁ 资料云备份」之后）⇒ 点它。
            page.evaluate("""() => {
                const b = document.querySelector('.tab[data-tab="fnm"]');
                if (b) b.click();
            }""")
            page.wait_for_timeout(900)
            # ★ v1.2.72 结构断言：fnm 是独立标签、位于 cloudbackup 之后、
            #   面板已激活、单卡片默认展开（不点折叠按钮内容就可见）。
            tab_info = page.evaluate("""() => {
                const tabs = [...document.querySelectorAll('.tab')];
                const i = tabs.findIndex(t => t.getAttribute('data-tab') === 'fnm');
                const tab = tabs[i] || null;
                const prev = tabs[i - 1] || null;
                const card = document.querySelector('#fnmCard');
                return {
                    exists: !!tab,
                    prev: prev ? prev.getAttribute('data-tab') : '',
                    label: tab ? tab.textContent.trim() : '',
                    active: !!document.querySelector('#panel-fnm.active'),
                    folded: !!(card && card.classList.contains('folded')),
                    cardInFnmPanel: !!(card && card.closest('#panel-fnm')),
                    cardInTools: !!(card && card.closest('#panel-tools'))
                };
            }""")
            print("\n== 标签结构 ==")
            check("fnm 是独立标签且在 cloudbackup 之后",
                  tab_info["exists"] and tab_info["prev"] == "cloudbackup"
                  and tab_info["label"].endswith("Fn在线影视插件"), tab_info)
            check("切到 fnm 后 #panel-fnm 激活，卡片在 panel-fnm 内、不在 panel-tools 内",
                  tab_info["active"] and tab_info["cardInFnmPanel"]
                  and not tab_info["cardInTools"], tab_info)
            check("单卡片标签页默认展开（未折叠）", not tab_info["folded"], tab_info)
            # ★ v1.2.72：独立标签页里只有这一张卡片 ⇒ 默认展开（已不是
            #   data-card-default-folded）⇒ 这里展开是 no-op；保留调用兼容
            #   「用户手动收起过」的场景。
            expand_tools_cards(page, ["#fnmCard"])

            print("\n【%s】" % key)
            vis = lambda sel: page.eval_on_selector(
                sel, "e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)")
            inst_vis = vis("#btnFnmInstall")
            upg_vis = vis("#btnFnmUpgrade")
            inst_txt = page.eval_on_selector("#fnmInstalledVer", "e => e.textContent.trim()")
            lat_txt = page.eval_on_selector("#fnmLatestVer", "e => e.textContent.trim()")
            run_txt = page.eval_on_selector("#fnmRunState", "e => e.textContent.trim()")
            status_txt = page.eval_on_selector("#fnmStatusLine", "e => e.textContent.trim()")
            dep_vis = vis("#fnmDepNotice")
            dep_txt = page.eval_on_selector("#fnmDepNotice", "e => e.textContent.trim()")
            notes_vis = vis("#fnmNotesBox")

            if key == "A_not_installed":
                check("显示一键安装按钮", inst_vis)
                check("隐藏一键升级按钮", not upg_vis)
                check("已装版本显示「未安装」", inst_txt == "未安装", inst_txt)
                check("最新版本显示 v1.0.0", lat_txt == "v1.0.0", lat_txt)
                check("状态行提到未安装", "尚未安装" in status_txt, status_txt)
            elif key == "B_installed_latest":
                check("隐藏一键安装按钮", not inst_vis)
                check("隐藏一键升级按钮", not upg_vis)
                check("已装版本显示 v1.0.0", inst_txt == "v1.0.0", inst_txt)
                check("运行状态显示 running", run_txt == "running", run_txt)
                check("状态行提到已安装", "已安装" in status_txt, status_txt)
            elif key == "C_update_available":
                check("隐藏一键安装按钮", not inst_vis)
                check("显示一键升级按钮", upg_vis)
                check("最新版本显示 v1.1.0", lat_txt == "v1.1.0", lat_txt)
                check("状态行提到新版本", "新版本" in status_txt, status_txt)
                check("更新说明展开", notes_vis)
            elif key == "D_unqueryable":
                check("⚠️ 查不到时**不显示**安装按钮", not inst_vis)
                check("⚠️ 查不到时**不显示**升级按钮", not upg_vis)
                check("已装版本显示「无法确认」", inst_txt == "无法确认", inst_txt)
                check("状态行提到无法确认", "无法确认" in status_txt, status_txt)
            elif key == "E_dep_not_ready":
                check("依赖未就绪时**不显示**安装按钮", not inst_vis)
                check("显示依赖提示", dep_vis)
                check("依赖提示含 trim.media", "trim.media" in dep_txt, dep_txt)

            page.screenshot(path=os.path.join(SHOT_DIR, "fnm_%s.png" % key),
                            full_page=True)
            page.close()
        browser.close()

    srv.shutdown()

    print("\n" + "=" * 60)
    npass, nfail = CHECKS["pass"], CHECKS["fail"]
    if FAILURES:
        print("❌ 失败 %d 项：%s" % (nfail, ", ".join(FAILURES)))
        print("通过 %d 项，失败 %d 项" % (npass, nfail))
        return 1
    print("✅ fnm 卡片渲染探针全部通过（截图见 verify/shots/）")
    print("通过 %d 项，失败 %d 项" % (npass, nfail))
    return 0


if __name__ == "__main__":
    sys.exit(main())
