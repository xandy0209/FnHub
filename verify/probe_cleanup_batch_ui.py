#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统清理「分批执行」—— 浏览器端到端验证（v1.2.35）。

为什么要有这个：
    老板报「清理失败：单次清理项过多」——实机扫描 **1439 项**，
    撞穿 v1.2.23 起的 500 项护栏 ⇒ v1.2.33 的「选择所有项目（全部）」
    **必然失败** ⇒ 这是新功能撞旧护栏，不是误操作。

    本探针在**真浏览器**里验证端到端链路（Node harness 覆盖不到的）：
      [1] 模拟实机 1439 项 ⇒ 点「选择所有项目（全部）」能勾上全部
      [2] 点「清理选中项」⇒ **真的发出多个分批请求**（不是一次 1439 项）
      [3] 每批都不超过批上限（200）⇒ 不会再撞后端护栏
      [4] 总项数无丢失、无重复
      [5] 各批带 no_history ⇒ 汇总后只写**一条**合并历史
      [6] 状态行显示分批进度
      [7] 汇总文案正确（成功/失败/回收）
      [8] 清理后**重新扫描**（复查）

跑法：python3 verify/probe_cleanup_batch_ui.py
"""
import json, os, subprocess, sys, time

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DST = "/tmp/fnhub_cl_batch"

# ★ 模拟实机规模：1439 项（v1.2.34 实机扫描值）
TOTAL_ITEMS = 1439
# ★★ 必须复刻**实机真实比例**：safe=216 / caution=1223。
#   原因：后端铁律 `default_checked = (risk == "safe")`
#   ⇒ 若全是 safe，初始就**全部已勾** ⇒ 「选择所有项目（全部）」按钮
#     初始即「取消」态 ⇒ 点一下反而是取消 ⇒ 测不到「全选」路径。
KIND_MIX = [
    ("sys_tmp_old", 120, "safe"),
    ("sys_log_old", 60, "safe"),
    ("appcenter_upload", 20, "safe"),
    ("app_meta_shell", 10, "safe"),
    ("docker_logs", 6, "safe"),
    ("docker_dangling_volume", 900, "caution"),
    ("app_data_residue", 250, "caution"),
    ("sys_var_log_old", 73, "caution"),
]
# 补齐到 TOTAL_ITEMS
_cur = sum(x[1] for x in KIND_MIX)
if _cur < TOTAL_ITEMS:
    KIND_MIX.append(("docker_stopped", TOTAL_ITEMS - _cur, "caution"))
elif _cur > TOTAL_ITEMS:
    raise SystemExit("KIND_MIX 合计 %d 超过 %d" % (_cur, TOTAL_ITEMS))
SAFE_ITEMS = sum(x[1] for x in KIND_MIX if x[2] == "safe")

results = []


def check(name, cond, extra=""):
    results.append({"name": name, "ok": bool(cond), "extra": str(extra)})
    print(("  ✓ " if cond else "  ✗ ") + name +
          (("  " + str(extra)) if (extra and not cond) else ""))


def build_preview():
    """生成大样本预览页（复用现有桩，但换成本探针的 1439 项数据集）。"""
    r = subprocess.run(
        [sys.executable, f"{ROOT}/verify/_cleanup_select_all_preview.py", DST],
        capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr)
        sys.exit(1)
    print(r.stdout.strip())

    # ★ 把生成好的 index.html 里的 DATA 换成 1439 项的大样本
    p = os.path.join(DST, "index.html")
    html = open(p, encoding="utf-8").read()
    items, kinds = [], []
    for kind, n, risk in KIND_MIX:
        if n <= 0:
            continue
        kinds.append({"kind": kind, "group": "docker", "label": kind, "risk": risk})
        for i in range(n):
            items.append({
                "kind": kind, "path": "/vol1/%s/%s-%d" % ("docker", kind, i),
                "label": "%s · item-%d" % (kind, i), "risk": risk,
                "risk_note": "安全可回收" if risk == "safe" else "内可能包含业务数据",
                "default_checked": risk == "safe", "size": 1024, "size_text": "1.0 KB",
                "group": "docker",
            })
    data = {"items": items, "kinds": kinds, "groups": [
        {"key": "docker", "title": "Docker", "icon": "🐳"}]}
    # ★ 定位 "var DATA = " 到该行末尾（JSON 是单行，没有换行）
    start = html.index("var DATA = ")
    end = html.index("\n", start)
    html = html[:start] + "var DATA = " + json.dumps(
        data, ensure_ascii=False) + html[end:]
    open(p, "w", encoding="utf-8").write(html)
    print("[ok] 已注入大样本：%d 项 / %d kinds" % (len(items), len(kinds)))


def fetch_log(p):
    return p.evaluate("() => window.__fetchLog || []")


def status_text(p):
    return p.evaluate(
        "() => { const e = document.getElementById('cleanupStatusLine');"
        " return e ? e.textContent : ''; }")


def status_log(p):
    """★ 抓取**所有**状态行文案（含执行过程中的瞬时文案）。

    ⚠️ 不能靠轮询 DOM：分批执行在 200ms 内就可能跑完，
    轮询第一次取值时状态行已被 doScan() 覆盖成「扫描完成…」
    ⇒ 瞬时的「第 N / M 批」进度文案**抓不到**。
    ⇒ 改为在页面里**猴补丁** setStatus（通过 MutationObserver 监听
    #cleanupStatusLine 的 textContent 变化），把所有文案记进数组。
    """
    return p.evaluate("() => window.__statusLog || []")


def install_status_hook(p):
    """装状态行监听器（必须在点击执行之前装）。"""
    p.evaluate("""() => {
        if (window.__statusHooked) return;
        window.__statusHooked = true;
        window.__statusLog = [];
        const el = document.getElementById('cleanupStatusLine');
        if (!el) return;
        // 用 MutationObserver 抓 textContent 的每一次变化
        const obs = new MutationObserver(() => {
          const t = el.textContent || '';
          if (window.__statusLog[window.__statusLog.length - 1] !== t) {
            window.__statusLog.push(t);
          }
        });
        obs.observe(el, { childList: true, characterData: true, subtree: true });
    }""")


def clear_log(p):
    p.evaluate("() => { window.__fetchLog = []; }")


build_preview()

with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--no-sandbox"])
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))

    page.goto("file://" + os.path.join(DST, "index.html"))
    page.wait_for_function("() => window.FnHubCleanup && window.FnHubCleanup._test")
    # 触发扫描
    page.evaluate("() => window.FnHubCleanup.scan()")
    page.wait_for_function(
        "() => document.querySelectorAll('.cl-row').length > 0", timeout=30000)

    # ---------------- [1] 模拟实机规模 ----------------
    rows = page.evaluate("() => document.querySelectorAll('.cl-row').length")
    print("\n=== [1] 大样本规模（模拟实机 1439 项）===")
    check("★ 扫描出 %d 项（模拟实机规模）" % TOTAL_ITEMS, rows == TOTAL_ITEMS, rows)
    sel0 = page.evaluate("() => window.FnHubCleanup._test.selectedCount()")
    check("★ 初始只勾 safe 项（%d 项），caution 不勾（后端铁律）" % SAFE_ITEMS,
          sel0 == SAFE_ITEMS, sel0)
    all_text0 = page.evaluate(
        "() => document.getElementById('btnCleanupSelectAll').textContent")
    check("★ 初始全局按钮文案为「选择所有项目（全部）」",
          all_text0 == "选择所有项目（全部）", all_text0)

    # ---------------- [2] 点「选择所有项目（全部）」 ----------------
    print("\n=== [2] 点「选择所有项目（全部）」===")
    clear_log(page)
    page.click("#btnCleanupSelectAll")
    page.wait_for_timeout(300)
    sel = page.evaluate("() => window.FnHubCleanup._test.selectedCount()")
    check("★ 全部 %d 项被勾上" % TOTAL_ITEMS, sel == TOTAL_ITEMS, sel)
    all_text = page.evaluate(
        "() => document.getElementById('btnCleanupSelectAll').textContent")
    check("★ 全局按钮文案变为「取消选中所有项目（全部）」",
          all_text == "取消选中所有项目（全部）", all_text)

    # ---------------- [3] 点「清理选中项」⇒ 真的分批 ----------------
    print("\n=== [3] 点「清理选中项」⇒ 分批执行===")
    clear_log(page)
    # confirm 桩：真实浏览器 confirm 会阻塞，替换为自动确认
    page.evaluate("() => { window.confirm = function () { return true; }; }")
    page.on("dialog", lambda d: d.accept())

    # ★★ 关键：执行完成后产品会**自动重新扫描**（CowButler 教训：必须复查），
    #   而 doScan() 会把状态行覆盖成「扫描完成…」⇒
    #   ⇒ 不能靠「等状态行出现『清理完成』」来判断执行结束
    #   （那样会永远等不到，探针假死）。
    #   ⇒ 改为：**执行期间**轮询抓取状态行快照，记下是否出现过进度文案，
    #     结束判据用「发出 history_add」+「再次扫描」这两个可靠信号。
    progress_seen = []
    install_status_hook(page)
    page.click("#btnCleanupExec")
    deadline = 120000
    waited = 0
    while waited < deadline:
        page.wait_for_timeout(200)
        waited += 200
        log_now = fetch_log(page)
        # 结束判据：历史已写入（说明全部批次跑完）
        if any("history_add" in r["url"] for r in log_now):
            break
    # ★ 再等一下，让「清理完成」与「正在扫描」两个 tick 都渲染完
    # ⚠️⚠️ time.sleep() 的单位是**秒**，写 1500 是 1500 **秒**（25 分钟）⇒ 探针假死。
    #   正确写法是 1.5（秒）。
    time.sleep(1.5)
    progress_seen = status_log(page)

    log = fetch_log(page)
    exec_reqs = [r for r in log if "cleanup/execute" in r["url"]
                 and "history_add" not in r["url"]]
    print("  实际发出 %d 个执行请求" % len(exec_reqs))
    check("★ 发出了多个分批请求（不是一次 1439 项）", len(exec_reqs) >= 2, len(exec_reqs))

    # ---------------- [4] 每批 ≤ 上限 ----------------
    print("\n=== [4] 每批项数不超上限===")
    sizes = [len(r["items"]) for r in exec_reqs]
    print("  各批项数: %s" % sizes)
    check("★ 每批都不超过 200（不会再撞后端护栏）",
          all(s <= 200 for s in sizes), sizes)
    sent = sum(sizes)
    check("★ 总项数无丢失（%d）" % TOTAL_ITEMS, sent == TOTAL_ITEMS, sent)
    paths = [i["path"] for r in exec_reqs for i in r["items"]]
    check("★ 无项重复（路径唯一）", len(set(paths)) == TOTAL_ITEMS, len(set(paths)))

    # ---------------- [5] 同 kind 不跨批 ----------------
    print("\n=== [5] 同 kind 不跨批===")
    kinds_per_batch = []
    for r in exec_reqs:
        ks = set(i["kind"] for i in r["items"])
        kinds_per_batch.append(len(ks))
    check("★ 每批只含 1 种 kind", all(k == 1 for k in kinds_per_batch), kinds_per_batch)

    # ---------------- [6] no_history + 合并历史 ----------------
    print("\n=== [6] 历史合并成一条===")
    check("★ 各批都带 no_history=true",
          all(r["body"] and r["body"].get("no_history") is True for r in exec_reqs),
          [r["body"].get("no_history") if r["body"] else None for r in exec_reqs])
    hist_reqs = [r for r in log if "history_add" in r["url"]]
    check("★ 只发 1 次 history_add（历史不刷屏）", len(hist_reqs) == 1, len(hist_reqs))
    if hist_reqs:
        hb = hist_reqs[0]["body"] or {}
        check("★ 合并历史的 done = %d" % TOTAL_ITEMS,
              hb.get("done") == TOTAL_ITEMS, hb.get("done"))
        check("★ 合并历史带 batches 字段", hb.get("batches") == len(exec_reqs),
              hb.get("batches"))

    # ---------------- [7] 状态行进度 ----------------
    print("\n=== [7] 状态行文案===")
    prog = [s for s in progress_seen if "正在清理" in s]
    print("  执行期间状态快照 %d 条，示例: %s" % (len(prog), prog[:2]))
    check("★ 执行期间状态行显示分批进度（「正在清理… 第 N / M 批」）",
          len(prog) >= 1, progress_seen[:5])
    check("★ 进度文案带批号与总批数",
          any("第" in s and "/" in s for s in prog), prog[:3])
    check("★ 进度总批数与实际请求数一致",
          any("/ %d 批" % len(exec_reqs) in s for s in prog),
          [s for s in prog][:3])
    # 汇总文案（抓在 history_add 发出那一刻，之后会被复查覆盖）
    done_snap = [s for s in progress_seen if "清理完成" in s]
    print("  汇总快照: %s" % (done_snap[:1] or ["（未捕获）"]))
    check("★ 汇总文案显示「清理完成」", len(done_snap) >= 1, progress_seen[-3:])
    if done_snap:
        check("★ 汇总文案显示成功 %d 项" % TOTAL_ITEMS,
              ("成功 %d 项" % TOTAL_ITEMS) in done_snap[0], done_snap[0])
        check("★ 汇总文案显示回收量", "回收" in done_snap[0], done_snap[0])

    # ---------------- [8] 清理后重新扫描（复查） ----------------
    print("\n=== [8] 清理后复查===")
    scan_reqs = [r for r in log if "cleanup/scan" in r["url"]]
    check("★ 清理完成后触发了重新扫描（复查）", len(scan_reqs) >= 1, len(scan_reqs))
    check("★ 复查发生在全部执行批次之后",
          bool(log) and bool(scan_reqs) and
          max(i for i, r in enumerate(log) if "cleanup/execute" in r["url"]
              and "history_add" not in r["url"]) <
          min(i for i, r in enumerate(log) if "cleanup/scan" in r["url"]),
          [(i, r["url"]) for i, r in enumerate(log)
           if "history_add" in r["url"] or "cleanup/scan" in r["url"]][:4])

    # ---------------- [9] 无 JS 报错 ----------------
    print("\n=== [9] 无 JS 报错 ===")
    real_errors = [e for e in errors if "favicon" not in e.lower()]
    check("控制台无 error", not real_errors, real_errors[:3])

    browser.close()

print("\n" + "=" * 62)
p_ = sum(1 for r in results if r["ok"])
f_ = len(results) - p_
print("分批执行 UI 探针：通过 %d / 失败 %d" % (p_, f_))
if f_:
    print("失败项：")
    for r in results:
        if not r["ok"]:
            print("  - %s  %s" % (r["name"], r["extra"]))
    sys.exit(1)
print("全部通过 ✅")
