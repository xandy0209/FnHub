#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统工具 · Docker 应用发布桌面 —— 前端渲染探针（本地 mock 环境）。

验证：
  1. 「系统工具」标签存在且可点击切换
  2. 切到该标签后自动加载 Docker 列表
  3. 列表渲染出 3 个容器（运行中 + 已停止都列出）
  4. 已停止容器也能显示端口（不被禁用）
  5. 无端口容器的「发布到桌面」按钮禁用
  6. 状态提示行有内容
  7. 点击发布 → 按钮变「发布中…」→ 成功后变「已发布」

跑法：PATH=/tmp/ddmock/bin:$PATH python3 /tmp/ddtest_front.py
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _expand_tools_cards import expand_tools_cards  # noqa: E402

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


ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

PASS, FAIL = [], []



def _setup_mock_env():
    """自建 mock 环境（docker CLI + appcenter-cli），不依赖 /tmp 残留。

    ⚠️ 探针必须**自包含**：不能假设外部已经准备好 mock 脚本，
    否则别人（或下一个会话）跑这个探针会直接挂掉。
    """
    import shutil
    import stat
    here = os.path.dirname(os.path.abspath(__file__))
    mock_src = os.path.join(here, "fixtures", "dockermock", "bin")
    mock_bin = os.path.join(here, "fixtures", "dockermock", "_run", "bin")
    os.makedirs(mock_bin, exist_ok=True)
    for name in ("docker", "appcenter-cli"):
        src = os.path.join(mock_src, name)
        dst = os.path.join(mock_bin, name)
        shutil.copy2(src, dst)
        os.chmod(dst, os.stat(dst).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    os.environ["PATH"] = mock_bin + os.pathsep + os.environ.get("PATH", "")
    os.environ["MOCK_APP_ROOT"] = os.path.join(
        here, "fixtures", "dockermock", "_run", "apps")
    # 🔴 清空 mock 应用目录：API 探针跑过之后会留下 fnstyle-dk-* 目录，
    #    UI 探针读到就误判成「已在桌面」→ 断言假红。
    #    这里只清探针自建的 _run/ 目录，不碰任何用户数据。
    mock_root = os.environ["MOCK_APP_ROOT"]
    if os.path.isdir(mock_root):
        _safe_rmtree(mock_root, ignore_errors=True)
    os.makedirs(mock_root, exist_ok=True)
    return mock_bin

def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  " + str(extra)[:300]))


def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read().decode())


def start_server():
    os.environ["FNSTYLE_PORT"] = "19911"
    os.environ["FNSTYLE_UI_DIR"] = UI
    os.environ["FNSTYLE_BIND"] = "127.0.0.1"
    os.environ["FNSTYLE_SERVER_LOG"] = "/tmp/ddtest_front.log"
    import fnstyle_server as fs
    mock_root = os.environ["MOCK_APP_ROOT"]
    os.makedirs(mock_root, exist_ok=True)
    fs._dd_published_map = lambda: {
        n: True for n in os.listdir(mock_root)
        if n.startswith(fs._dd.PKG_PREFIX)
    } if os.path.isdir(mock_root) else {}
    srv = fs.Server(("127.0.0.1", 19911), fs.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(1.2)
    return srv


def main():
    _setup_mock_env()
    srv = start_server()
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append("console:" + m.text)
                if m.type == "error" else None)

        print("\n[F1] 打开页面 + 标签存在")
        page.goto("http://127.0.0.1:19911/", wait_until="networkidle")
        tabs = page.eval_on_selector_all(
            ".tab", "els => els.map(e => e.getAttribute('data-tab'))")
        check("标签列表含 tools", "tools" in tabs, tabs)
        btn = page.query_selector('.tab[data-tab="tools"]')
        check("系统工具标签可见", btn is not None and btn.is_visible())

        print("\n[F2] 切到系统工具标签")
        btn.click()
        page.wait_for_timeout(400)
        check("panel-tools 已激活",
              page.eval_on_selector("#panel-tools", "e => e.classList.contains('active')"))
        check("系统工具模块已加载",
              page.evaluate("() => !!window.FnStyleDockerDesktop"))
        # ⚠️ v1.2.44：系统工具卡片改为**默认收起** ⇒ 卡片体内元素不可见
        #    ⇒ 后续要 wait_for_selector('.docker-item') 可见，必须先展开卡片。
        expand_tools_cards(page, ["#toolsDockerCard"])

        print("\n[F3] 等待列表渲染")
        page.wait_for_selector(".docker-item", timeout=15000)
        n = page.eval_on_selector_all(".docker-item", "els => els.length")
        # 🔴 v1.1.97：mock 里有 5 个容器，其中 moontv-kvrocks 是**辅助组件**
        #   ⇒ 可见 4 个（openlist / pansouweb / moontv-core / standalone）
        check("渲染出 4 个可见容器（辅助组件被过滤）", n == 4, n)

        print("\n[F4] 状态与内容")
        status = page.eval_on_selector("#dockerStatusLine", "e => e.textContent")
        check("状态行含「共 4 个」", "共 4 个" in (status or ""), status)
        check("状态行区分运行中/已停止", "运行中 3" in (status or ""), status)
        names = page.eval_on_selector_all(".di-name", "els => els.map(e => e.textContent)")
        check("含 openlist", "openlist" in names, names)
        check("含 pansouweb（已停止）", "pansouweb" in names, names)
        check("含 moontv-core（依赖方，真实应用）", "moontv-core" in names, names)
        check("含 standalone（无端口但无证据 ⇒ 保留）", "standalone" in names, names)
        # ★ 老板要求：辅助组件容器不呈现
        check("★ 辅助组件 moontv-kvrocks 不出现在卡片列表",
              "moontv-kvrocks" not in names, names)

        print("\n[F4b] 辅助组件被隐藏的透明度")
        check("状态行说明已隐藏 1 个辅助组件容器",
              "已隐藏 1 个辅助组件容器" in (status or ""), status)
        check("页面有可展开的隐藏明细块",
              page.query_selector(".di-hidden-box") is not None)
        hidden_txt = page.eval_on_selector(
            ".di-hidden-box", "e => e.textContent") if page.query_selector(
            ".di-hidden-box") else ""
        check("隐藏明细里点名 moontv-kvrocks",
              "moontv-kvrocks" in (hidden_txt or ""), hidden_txt)
        check("隐藏明细给出原因",
              "依赖" in (hidden_txt or "") or "端口" in (hidden_txt or ""),
              hidden_txt)

        print("\n[F5] 已停止容器仍可发布（端口读得到）")
        rows = page.eval_on_selector_all(
            ".docker-item",
            """els => els.map(e => {
                 const nm = e.querySelector('.di-name').textContent;
                 const inp = e.querySelector('.di-port');
                 const btn = e.querySelector('[data-publish]');
                 const done = e.querySelector('.di-done');
                 return {name: nm, port: inp ? inp.value : null,
                         disabled: btn ? btn.disabled : null,
                         text: btn ? btn.textContent : (done ? done.textContent : null),
                         done: !!done};
               })""")
        by = {r["name"]: r for r in rows}
        check("openlist 端口=5244", by.get("openlist", {}).get("port") == "5244", by.get("openlist"))
        check("openlist 按钮可用",
              by.get("openlist", {}).get("disabled") is False, by.get("openlist"))
        check("pansouweb（已停止）端口=8888",
              by.get("pansouweb", {}).get("port") == "8888", by.get("pansouweb"))
        check("pansouweb 按钮可用",
              by.get("pansouweb", {}).get("disabled") is False, by.get("pansouweb"))
        # 🔴 v1.1.97：辅助组件 moontv-kvrocks 已被过滤 ⇒ 「无端口但保留」的
        #    样本改用 standalone（无端口声明、无依赖 ⇒ 无证据 ⇒ 保留）。
        check("无端口容器：端口输入框仍存在（可手填）",
              by.get("standalone", {}).get("port") is not None
              and by.get("standalone", {}).get("port") == "",
              by.get("standalone"))
        # 🔴 v1.1.96 语义变更：host 网络模式的容器 Docker 不做端口映射
        #    （trackferry 就是这种）⇒ 老实现把「发布到桌面」按钮永久 disabled，
        #    用户连手填端口的机会都没有。
        #    现在：按钮**不再被永久禁用**，改为「必须自己填端口才让发布」。
        check("无端口容器：发布按钮不再被永久禁用",
              by.get("standalone", {}).get("disabled") is False,
              by.get("standalone"))
        check("无端口容器：端口输入框有「必填」占位提示",
              page.eval_on_selector_all(
                  ".docker-item",
                  """els => els.some(e => {
                       const nm = e.querySelector('.di-name').textContent;
                       if (nm !== 'standalone') return false;
                       const inp = e.querySelector('.di-port');
                       return inp && inp.getAttribute('placeholder') === '必填';
                     })"""), "")
        check("「端口」标签单行显示", page.evaluate("""() => {
              const l = document.querySelector('.di-port-label');
              if (!l) return false;
              const r = l.getBoundingClientRect();
              const lh = parseFloat(getComputedStyle(l).lineHeight) || 16;
              return r.height <= lh * 1.6;
            }"""))

        print("\n[F5b] 端口为空时点发布 → 前端拦截（不发请求）")
        # 🔴 v1.1.96：host 模式容器没有自动探测到的端口时，
        #    前端必须拦住用户，而不是发一个 port=undefined 的请求。
        # 🔴 v1.1.97：样本换成 standalone（kvrocks 已被过滤，不在列表里）
        page.click('.docker-item:has(.di-name:text-is("standalone")) [data-publish]')
        page.wait_for_timeout(700)
        intercept = page.evaluate("""() => {
              const line = document.querySelector('#dockerStatusLine');
              return line ? line.textContent : '';
            }""")
        check("端口为空时状态行提示先填端口",
              ("端口" in (intercept or "")) and ("填写" in (intercept or "")
                                              or "请先" in (intercept or "")),
              intercept)
        kv_btn = page.eval_on_selector_all(
            ".docker-item [data-publish]",
            "els => els.map(e => e.textContent)")
        check("端口为空时按钮未被改成「发布中…」（说明没发请求）",
              not any("发布中" in t for t in kv_btn), kv_btn)

        print("\n[F6] 点击发布（openlist）")
        page.click('.docker-item .di-name:text-is("openlist") ~ * button, '
                   '.docker-item:has(.di-name:text-is("openlist")) [data-publish]')
        page.wait_for_timeout(600)
        mid = page.eval_on_selector_all(
            ".docker-item [data-publish]",
            "els => els.map(e => e.textContent)")
        check("发布中出现「发布中…」或已变「已发布」",
              any("发布中" in t or "已发布" in t for t in mid), mid)

        # ⚠️ v1.1.95：不要用固定 sleep 等「已在桌面」徽标。
        #   实测徽标出现耗时与后端安装耗时相关（mock 环境实测 2~4 秒，
        #   真实 NAS 打包安装更慢）⇒ 固定等待必然假红。
        #   正解：**轮询等待**，最多 20 秒。
        appeared = False
        for _ in range(80):
            page.wait_for_timeout(250)
            if page.query_selector(".docker-item .di-badge") is not None:
                appeared = True
                break
        check("「已在桌面」徽标在 20 秒内出现", appeared)

        after = page.eval_on_selector_all(
            ".docker-item",
            """els => els.map(e => ({
                 name: e.querySelector('.di-name').textContent,
                 badge: !!e.querySelector('.di-badge'),
                 btn: (e.querySelector('[data-publish]')
                       || e.querySelector('.di-done')).textContent
               }))""")
        ol = [a for a in after if a["name"] == "openlist"][0]
        check("openlist 标记「已在桌面」", ol["badge"] is True, ol)
        check("openlist 按钮变「已在桌面」", "已在桌面" in ol["btn"], ol)

        print("\n[F7] 无 JS 错误")
        real = [e for e in errors if "favicon" not in e.lower()]
        check("无 JS 报错", not real, real[:5])

        print("\n[F8] 已发布项提供「撤下」入口")
        un = page.evaluate("""() => {
          const els = Array.from(document.querySelectorAll('.docker-item'));
          return els.map(e => ({
            name: e.querySelector('.di-name') ? e.querySelector('.di-name').textContent : '',
            unpublish: e.querySelector('[data-unpublish]')
              ? e.querySelector('[data-unpublish]').getAttribute('data-unpublish') : null,
            btnText: e.querySelector('[data-unpublish]')
              ? e.querySelector('[data-unpublish]').textContent : null
          }));
        }""")
        ol_un = [a for a in un if a["name"] == "openlist"][0]
        check("openlist 有「撤下」按钮", ol_un["unpublish"] is not None, ol_un)
        check("撤下按钮带包名", ol_un["unpublish"] == "fnstyle-dk-openlist", ol_un)
        check("撤下按钮文案正确", (ol_un["btnText"] or "").strip() == "撤下", ol_un)

        print("\n[F9] 刷新请求不会被静默丢弃（loadPending 队列）")
        # 🔴 v1.1.95 回归点：旧实现 load() 开头 `if (loading) return;`
        #    ⇒ 发布成功后的重拉若正好撞上一次在飞的 load()，会被**静默丢弃**
        #    ⇒ 用户点了发布，徽标永远不出现。
        #    正解：有请求在飞时排队（loadPending），结束后补跑。
        check("源码里有 loadPending 排队标志",
              "loadPending" in open(os.path.join(UI, "static", "js",
                                                 "docker-desktop.js"),
                                    encoding="utf-8").read())
        # 实测：连点两次「刷新列表」不能把列表搞没
        n_before = page.eval_on_selector_all(".docker-item", "els => els.length")
        page.click("#btnDockerRefresh")
        page.click("#btnDockerRefresh")
        page.wait_for_timeout(1200)
        n_after = page.eval_on_selector_all(".docker-item", "els => els.length")
        check("连续刷新后列表项数量不变", n_before == n_after,
              "刷新前 %s → 刷新后 %s" % (n_before, n_after))
        # 列表内容非空（没被清成骨架）
        check("刷新后列表不是空的",
              page.evaluate("() => !!document.querySelector('.docker-item .di-name')"))

        page.screenshot(path="/tmp/dd_tools_panel.png", full_page=True)
        browser.close()
    srv.shutdown()

    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("前端全部通过 ✅  截图：/tmp/dd_tools_panel.png")


if __name__ == "__main__":
    main()
