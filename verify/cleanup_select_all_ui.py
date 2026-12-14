#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统清理「选择按钮」—— 浏览器端到端交互验证（v1.2.33 重写）。

★ 与其它探针的分工：
   - verify/cleanup_select_all_harness.js（Node + DOM 桩）
       = **函数级**行为验证（纯函数：selectAllSafe / 计数 / 边界）
   - verify/cleanup_select_semantics_harness.js（Node + DOM 桩）
       = **选择语义**行为验证（本类 vs 全局、取消语义、不弹 prompt）
   - 本脚本（Playwright + 真浏览器）
       = **真实 DOM 交互**验证 ⇒ 能抓到「事件没绑上」「按钮文案没切换」
         「切换分类后勾选丢失」这类只有真点击才暴露的问题。

★ v1.2.33 语义（老板需求）：
   - 工具条**右侧**全局一个：「选择所有项目」/ 选中后变「取消选中所有项目」
     ⇒ 作用域 = **所有标签下的所有扫描结果**
   - 工具条**本类**两个：「选择所有项目」（本类全选，含需确认项）
     +「选中所有安全项」（本类只选 safe）
   - ⚠️ 选择阶段**不弹确认词**（老板拍板）⇒ 闸门在最终执行那道 confirm。

⚠️ 合成数据按**实机真实形态**构造（见 _cleanup_select_all_preview.py）：
   ★ v1.2.35：AI 组已下线（老板需求：去掉该清理分类）⇒ 现为 3 个分类。
   safe 项**分散在 3 个分类**（app 4 / docker 1 / system 1）——
   只有 safe 分散，才能验证「跨分类全选」与「取消本类不影响别的分类」。

用法：python3 verify/cleanup_select_all_ui.py
"""
import json, os, re, subprocess, sys
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DST = "/tmp/fnhub_cl_selall"

# 合成数据里的 safe/caution 分布
# ⚠️ **必须从预览数据的 MIX 精确推算，不能手估**：
#   MIX 是「每个 kind」的条数，而 app 组有 3 个 caution kind ⇒ app 合计 4+4+4=12。
#   实测：app 4safe/12caution、docker 1/11、system 1/3 ⇒ 共 6 safe + 26 caution = 32 项。
# ★ v1.2.35：AI 组已下线（老板需求：去掉该清理分类）⇒ 少 1 safe / 0 caution。
SAFE_BY_GROUP = {"app": 4, "docker": 1, "system": 1}
CAUTION_BY_GROUP = {"app": 12, "docker": 11, "system": 3}
TOTAL_SAFE = sum(SAFE_BY_GROUP.values())          # = 6
TOTAL_CAUTION = sum(CAUTION_BY_GROUP.values())    # = 26
TOTAL_ALL = TOTAL_SAFE + TOTAL_CAUTION           # = 32
EXPECT_TABS = ["app", "docker", "system"]

results = []


def check(name, cond, extra=""):
    results.append({"name": name, "ok": bool(cond), "extra": str(extra)})
    print(("  ✓ " if cond else "  ✗ ") + name + (("  " + str(extra)) if (extra and not cond) else ""))


def build_preview():
    r = subprocess.run([sys.executable, f"{ROOT}/verify/_cleanup_select_all_preview.py", DST],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr)
        sys.exit(1)
    print(r.stdout.strip())


def page_state(p):
    """从页面里读出与选择相关的真实状态（不改产品代码，纯读渲染结果）。"""
    return p.evaluate("""() => {
        const rows = Array.from(document.querySelectorAll('.cl-row'));
        const bulk = document.getElementById('cleanupBulk');
        const cnt  = document.getElementById('clBulkCount');
        const cur  = document.getElementById('btnCleanupSelectCurrent');
        const curSafe = document.getElementById('btnCleanupSelectCurrentSafe');
        const all  = document.getElementById('btnCleanupSelectAll');
        const cbs  = Array.from(document.querySelectorAll('[data-cl-check]'));
        // ★ 用**风险徽章**（.cl-risk.safe / .cl-risk.caution）判定 safe/caution
        const isSafe = (cb) => {
          const row = cb.closest('.cl-row');
          const badge = row ? row.querySelector('.cl-risk') : null;
          return !!(badge && badge.classList.contains('safe'));
        };
        const safeChecked = cbs.filter(c => isSafe(c) && c.checked).length;
        const safeTotal   = cbs.filter(c => isSafe(c)).length;
        const cautChecked = cbs.filter(c => !isSafe(c) && c.checked).length;
        const cautTotal   = cbs.filter(c => !isSafe(c)).length;
        const tabs = Array.from(document.querySelectorAll('[data-cl-group]'));
        const vis = (el) => el ? el.getClientRects().length > 0 : false;
        return {
          rows: rows.length,
          bulkVisible: vis(bulk),
          curVisible: vis(cur),
          curSafeVisible: vis(curSafe),
          allVisible: vis(all),
          countText: cnt ? cnt.textContent : '',
          curText: cur ? cur.textContent : '',
          curSafeText: curSafe ? curSafe.textContent : '',
          allText: all ? all.textContent : '',
          allDisabled: all ? all.disabled : null,
          curDisabled: cur ? cur.disabled : null,
          curSafeDisabled: curSafe ? curSafe.disabled : null,
          safeChecked, safeTotal, cautChecked, cautTotal,
          totalChecked: cbs.filter(c => c.checked).length,
          totalCbs: cbs.length,
          tabs: tabs.map(t => t.getAttribute('data-cl-group')),
        };
    }""")


def global_state(p):
    """通过 _test 接口读**全局**勾选状态（跨分类）。"""
    return p.evaluate("""() => {
        const t = window.FnHubCleanup._test;
        return {
          allSafeCount: t.allSafeCount(),
          isAllSafeChecked: t.isAllSafeChecked(),
          selectedCount: t.selectedCount(),
          checkedKeys: t.checkedKeys(),
          isGlobalAllChecked: t.isGlobalAllChecked(),
          isCurrentAllChecked: t.isCurrentAllChecked(),
          currentAllChecked: t.currentList().length,
        };
    }""")


def prompt_count(p):
    """统计 window.prompt 被调用次数（选择阶段必须为 0）。"""
    return p.evaluate("() => window.__promptCount || 0")


build_preview()

with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--no-sandbox"])
    p = browser.new_page(viewport={"width": 1280, "height": 1500})
    errors = []
    p.on("console", lambda m: errors.append(m.text[:200]) if m.type == "error" else None)
    p.on("pageerror", lambda e: errors.append(str(e)[:200]))
    # ★ 接管 prompt / confirm 并计数 —— 用于断言：
    #   ① 选择阶段 **prompt 次数必须为 0**（老板拍板：选择阶段一律不弹确认词）
    #   ② confirm 只在**最终执行**时出现（闸门下移到这里）
    p.add_init_script("""
      window.__promptCount = 0;
      window.__confirmCount = 0;
      window.__confirmLog = [];
      var _p = window.prompt;
      window.prompt = function (msg, def) {
        window.__promptCount++;
        window.__promptLog = (window.__promptLog || []).concat([String(msg).slice(0,80)]);
        return _p ? _p.call(window, msg, def) : null;
      };
      var _c = window.confirm;
      window.confirm = function (msg) {
        window.__confirmCount++;
        window.__confirmLog.push(String(msg).slice(0,120));
        return true;
      };
    """)
    p.goto("file://" + DST + "/index.html")
    p.wait_for_timeout(1500)

    print("\n=== [1] 初始状态（app 分类：16 项 = 4 safe + 12 caution）===")
    st = page_state(p)
    g = global_state(p)
    print("   DOM:", json.dumps(st, ensure_ascii=False))
    print("   全局:", json.dumps(g, ensure_ascii=False))
    check("工具条已渲染", st["bulkVisible"] is True)
    check("列表有数据行", st["rows"] > 0, "rows=%s" % st["rows"])
    check("safe 项存在", st["safeTotal"] > 0, "safeTotal=%s" % st["safeTotal"])
    check("caution 项存在", st["cautTotal"] > 0, "cautTotal=%s" % st["cautTotal"])
    check("★ 初始 caution 全部未勾（铁律）", st["cautChecked"] == 0,
          "cautChecked=%s" % st["cautChecked"])
    check("初始勾选 = safe 默认勾选", st["totalChecked"] == st["safeChecked"],
          "total=%s safe=%s" % (st["totalChecked"], st["safeChecked"]))
    check("全局 safe 项数 = %d" % TOTAL_SAFE, g["allSafeCount"] == TOTAL_SAFE,
          "allSafeCount=%s" % g["allSafeCount"])
    check("4 个分类标签齐全", st["tabs"] == EXPECT_TABS, st["tabs"])
    m = re.search(r"已选\s*(\d+)\s*/\s*(\d+)\s*项", st["countText"])
    check("计数文案格式「已选 X / Y 项」", m is not None, st["countText"])
    check("计数 X == 实际勾选数", bool(m) and int(m.group(1)) == st["totalChecked"], st["countText"])
    check("计数 Y == 当前分类项数", bool(m) and int(m.group(2)) == st["totalCbs"], st["countText"])

    print("\n=== [2] 按钮文案与可见性（v1.2.33 布局）===")
    check("本类「选择所有项目」按钮可见", st["curVisible"] is True)
    check("本类「选中所有安全项」按钮可见", st["curSafeVisible"] is True)
    check("全局「选择所有项目」按钮可见", st["allVisible"] is True)
    check("本类按钮初始文案 = 「选择所有项目」", st["curText"] == "选择所有项目", st["curText"])
    # ★ v1.2.34：safe 项**默认就勾上**（后端铁律 default_checked = (risk == "safe")）
    #   ⇒ 按钮初始就是**取消态**「取消选择所有安全项」（老板拍板的双向按钮）。
    check("★ v1.2.34：本类安全项按钮初始文案 = 「取消选择所有安全项」",
          st["curSafeText"] == "取消选择所有安全项", st["curSafeText"])
    check("★ v1.2.34：safe 默认全勾（与取消态文案自洽）",
          st["safeChecked"] == st["safeTotal"] and st["safeTotal"] > 0,
          "safeChecked=%s safeTotal=%s" % (st["safeChecked"], st["safeTotal"]))
    check("全局按钮初始文案 = 「选择所有项目（全部）」", st["allText"] == "选择所有项目（全部）", st["allText"])

    print("\n=== [3] 点本类「选择所有项目」⇒ 本类全勾（含 caution）===")
    p.click("#btnCleanupSelectCurrent")
    p.wait_for_timeout(400)
    st3 = page_state(p)
    g3 = global_state(p)
    print("   DOM:", json.dumps(st3, ensure_ascii=False))
    check("★ 本类全部勾上（含 caution）", st3["totalChecked"] == st3["totalCbs"],
          "total=%s cbs=%s" % (st3["totalChecked"], st3["totalCbs"]))
    check("★ 本类 caution 被勾上（本按钮语义 = 所有项目）",
          st3["cautChecked"] == st3["cautTotal"],
          "cautChecked=%s cautTotal=%s" % (st3["cautChecked"], st3["cautTotal"]))
    check("★ 选择阶段**不弹 prompt**（老板拍板）", prompt_count(p) == 0,
          "promptCount=%s" % prompt_count(p))
    check("本类按钮文案变「取消选中本类所有项目」",
          st3["curText"] == "取消选中本类所有项目", st3["curText"])
    check("★ 别的分类未被本按钮额外勾上（作用域正确）",
          g3["selectedCount"] == TOTAL_SAFE + st3["cautTotal"],
          "selected=%s 期望=%s（默认勾的 %d 个 safe + 本类 %d 个 caution）"
          % (g3["selectedCount"], TOTAL_SAFE + st3["cautTotal"],
             TOTAL_SAFE, st3["cautTotal"]))

    print("\n=== [4] 再点本类按钮 ⇒ 取消本类（别的分类不受影响）===")
    p.click("#btnCleanupSelectCurrent")
    p.wait_for_timeout(400)
    st4 = page_state(p)
    g4 = global_state(p)
    print("   DOM:", json.dumps(st4, ensure_ascii=False))
    check("本类全部取消勾选", st4["totalChecked"] == 0,
          "total=%s" % st4["totalChecked"])
    check("本类按钮文案变回「选择所有项目」",
          st4["curText"] == "选择所有项目", st4["curText"])

    print("\n=== [5] 本类安全项按钮（v1.2.34 双向）⇒ 只动 safe，绝不碰 caution ===")
    # ★ 前置：第 [4] 段已把本类**全部**取消（含 safe）⇒ 此时按钮是「选中所有安全项」态。
    #   点一次 ⇒ 选中本类 safe。
    p.click("#btnCleanupSelectCurrentSafe")
    p.wait_for_timeout(400)
    st5 = page_state(p)
    g5 = global_state(p)
    print("   DOM:", json.dumps(st5, ensure_ascii=False))
    check("本类 safe 全部勾上", st5["safeChecked"] == st5["safeTotal"],
          "safeChecked=%s safeTotal=%s" % (st5["safeChecked"], st5["safeTotal"]))
    check("★ 本类 caution 一个都没勾（安全关键）", st5["cautChecked"] == 0,
          "cautChecked=%s" % st5["cautChecked"])
    check("★ v1.2.34：全勾后按钮文案变「取消选择所有安全项」",
          st5["curSafeText"] == "取消选择所有安全项", st5["curSafeText"])
    check("选择阶段不弹 prompt", prompt_count(p) == 0,
          "promptCount=%s" % prompt_count(p))

    # ★ v1.2.34：再点一次 ⇒ 撤销本类 safe 的勾选（按钮变回「选中所有安全项」）
    p.click("#btnCleanupSelectCurrentSafe")
    p.wait_for_timeout(400)
    st5b = page_state(p)
    print("   DOM:", json.dumps(st5b, ensure_ascii=False))
    check("★ v1.2.34：再点一次 ⇒ 本类 safe 勾选归零",
          st5b["safeChecked"] == 0, "safeChecked=%s" % st5b["safeChecked"])
    check("★ v1.2.34：再点一次 ⇒ 文案变回「选中所有安全项」",
          st5b["curSafeText"] == "选中所有安全项", st5b["curSafeText"])
    check("★ v1.2.34：取消本类 safe **没碰** caution（仍是 0）",
          st5b["cautChecked"] == 0, "cautChecked=%s" % st5b["cautChecked"])
    # 复原（后续段落依赖 safe 已勾的初始态）
    p.click("#btnCleanupSelectCurrentSafe")
    p.wait_for_timeout(400)

    print("\n=== [6] 全局「选择所有项目」⇒ 跨所有标签全选 ===")
    p.click("#btnCleanupSelectAll")
    p.wait_for_timeout(400)
    st6 = page_state(p)
    g6 = global_state(p)
    print("   DOM:", json.dumps(st6, ensure_ascii=False))
    check("★ 全局全部 %d 项都勾上" % TOTAL_ALL, g6["selectedCount"] == TOTAL_ALL,
          "selected=%s 期望=%s" % (g6["selectedCount"], TOTAL_ALL))
    check("★ 全局 caution 也被勾上（本按钮 = 所有项目的所有扫描结果）",
          g6["selectedCount"] == TOTAL_ALL)
    check("全局按钮文案变「取消选中所有项目（全部）」",
          st6["allText"] == "取消选中所有项目（全部）", st6["allText"])
    check("isGlobalAllChecked=true", g6["isGlobalAllChecked"] is True)
    check("选择阶段不弹 prompt", prompt_count(p) == 0,
          "promptCount=%s" % prompt_count(p))

    print("\n=== [7] 跨分类验证：切到每个标签，全局勾选仍在 ===")
    for tab in EXPECT_TABS:
        p.click("[data-cl-group='%s']" % tab)
        p.wait_for_timeout(350)
        s = page_state(p)
        gg = global_state(p)
        print("   切到 %-8s → 本类 %d 项（safe %d / caution %d），全局已选 %s"
              % (tab, s["totalCbs"], s["safeTotal"], s["cautTotal"], gg["selectedCount"]))
        check("  [%s] 全局已选数保持 %d（跨分类生效）" % (tab, TOTAL_ALL),
              gg["selectedCount"] == TOTAL_ALL, "selected=%s" % gg["selectedCount"])
        check("  [%s] 本类 safe 数 = %d" % (tab, SAFE_BY_GROUP[tab]),
              s["safeTotal"] == SAFE_BY_GROUP[tab], "safeTotal=%s" % s["safeTotal"])
        check("  [%s] 本类 caution 数 = %d" % (tab, CAUTION_BY_GROUP[tab]),
              s["cautTotal"] == CAUTION_BY_GROUP[tab], "cautTotal=%s" % s["cautTotal"])
        check("  [%s] 本类全部勾上（随全局全选生效）" % tab,
              s["totalChecked"] == s["totalCbs"],
              "totalChecked=%s totalCbs=%s" % (s["totalChecked"], s["totalCbs"]))
        check("  [%s] 本类按钮显示「取消选中本类所有项目」" % tab,
              s["curText"] == "取消选中本类所有项目", s["curText"])

    print("\n=== [8] 再点全局按钮 ⇒ 全部取消 ===")
    p.click("#btnCleanupSelectAll")
    p.wait_for_timeout(400)
    g8 = global_state(p)
    st8 = page_state(p)
    check("全部归零", g8["selectedCount"] == 0, "selected=%s" % g8["selectedCount"])
    check("全局按钮文案变回「选择所有项目（全部）」",
          st8["allText"] == "选择所有项目（全部）", st8["allText"])
    check("isGlobalAllChecked=false", g8["isGlobalAllChecked"] is False)

    print("\n=== [9] 「清空勾选」按钮（应清掉所有勾选，含 caution）===")
    p.evaluate("""() => {
        const cb = Array.from(document.querySelectorAll('[data-cl-check]'))
          .find(c => {
            const row = c.closest('.cl-row');
            const badge = row ? row.querySelector('.cl-risk') : null;
            return badge && badge.classList.contains('caution');
          });
        if (cb) { cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles:true})); }
    }""")
    p.wait_for_timeout(300)
    s9 = page_state(p)
    check("人工勾选 caution 生效（前置条件）", s9["cautChecked"] >= 1,
          "cautChecked=%s" % s9["cautChecked"])
    p.click("#btnCleanupReset")
    p.wait_for_timeout(400)
    s9b = page_state(p)
    g9b = global_state(p)
    print("   DOM:", json.dumps(s9b, ensure_ascii=False))
    check("「清空勾选」后全部未勾（含 caution）", s9b["totalChecked"] == 0,
          "total=%s" % s9b["totalChecked"])
    check("「清空勾选」后全局也清空", g9b["selectedCount"] == 0,
          "selected=%s" % g9b["selectedCount"])

    print("\n=== [10] 无 JS 报错 ===")
    check("控制台无 error", len(errors) == 0, errors[:3])

    print("\n=== [11] 截图 ===")
    p.click("[data-cl-group='docker']")
    p.wait_for_timeout(250)
    p.click("#btnCleanupSelectCurrent")
    p.wait_for_timeout(400)
    shot = "/tmp/fnhub_cl_selall/shot_after_select.png"
    p.screenshot(path=shot, full_page=True)
    print("   已存 %s" % shot)

    browser.close()

failed = sum(1 for r in results if not r["ok"])
print("\n" + "=" * 60)
print("%d / %d 通过" % (len(results) - failed, len(results)))
if failed:
    print("失败项：")
    for r in results:
        if not r["ok"]:
            print("  ✗ %s  %s" % (r["name"], r["extra"]))
    sys.exit(1)
print("全部通过 ✅")
