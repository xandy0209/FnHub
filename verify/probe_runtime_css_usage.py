#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行时 CSS 类使用探针 —— 用真实浏览器抓「实际渲染出来的 class」。

目的：判定 app.css 里的类选择器是**真死**还是**静态扫描误判**。

方法：
  1. 起一个本地静态服务器托管 app/ui（index.html + static/）
  2. 用 Playwright 无头浏览器打开页面
  3. 遍历所有 .tab，逐个点开（触发该面板渲染）
  4. 收集 document.querySelectorAll('*') 上出现过的所有 class
  5. 与 app.css 里定义的类做差集 ⇒ 未出现者标为「运行时未使用」
  6. 同时把 class="..." 拼接表达式里的动态类名也算作「可能使用」

注意：
  · 探针只读，不改任何产品代码
  · 跑完必须清理自建服务器与临时目录（自清理）

⚠️⚠️ **本探针不能单独作为「判死依据」**（v1.2.22 实测教训）：
  页面数据没加载完成时，很多面板是空的 ⇒ 运行时只能抓到一小部分 class
  （实测 180/558）⇒ 「真死候选」会虚高到 322 个，把大量**活类**误判成死代码。
  ⇒ 本探针内置**覆盖率闸门**：覆盖率 < 60% 时会明确标为「不可信」并说明原因。
  ⇒ 真正的判死必须走：静态精确提取 + 动态前缀展开 + 人工审查 + git 历史（四重证据）。
  ⇒ 本探针的正确用途：**反向确认**（某个类在所有面板里确实从未出现）。
"""
import http.server
import json
import os
import re
import shutil
import socketserver
import sys
import tempfile
import threading
import time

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


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
CSS = os.path.join(UI, "static", "css", "app.css")

PASS, FAIL = [], []


def ck(cond, name, detail=""):
    if cond:
        PASS.append(name)
        print("  ✅ %s" % name)
    else:
        FAIL.append((name, detail))
        print("  ❌ %s   %s" % (name, detail))


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve():
    os.chdir(UI)
    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


def css_defined_classes(src):
    """只取「顶层类选择器」(.foo)，排除嵌套在 :is()/.x .y 里的后代部分也一并列出。"""
    out = {}
    for m in re.finditer(r"(?m)(?<![\w.#-])\.([a-zA-Z][\w-]*)", src):
        nm = m.group(1)
        out.setdefault(nm, src[: m.start()].count("\n") + 1)
    return out


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("❌ 没装 playwright，无法跑运行时探针")
        return 2

    css_src = open(CSS, encoding="utf-8").read()
    defined = css_defined_classes(css_src)

    httpd, port = serve()
    base = "http://127.0.0.1:%d" % port
    tmp = tempfile.mkdtemp(prefix="fnhub_cssprobe_")
    runtime_classes = set()
    dyn_prefixes = set()

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.goto(base + "/index.html", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)

            tabs = page.eval_on_selector_all(
                ".tab", "els => els.map(e => e.getAttribute('data-tab'))")
            print("  标签页：%s" % tabs)

            # 逐个 tab 点开，收集 class
            for tb in (tabs or []):
                try:
                    page.click('.tab[data-tab="%s"]' % tb, timeout=5000)
                    page.wait_for_timeout(900)
                except Exception:
                    pass
                try:
                    got = page.evaluate("""() => {
                        const s = new Set();
                        document.querySelectorAll('*').forEach(e => {
                            if (e.classList) e.classList.forEach(c => s.add(c));
                        });
                        return Array.from(s);
                    }""")
                    runtime_classes.update(got)
                except Exception:
                    pass

            # 采集动态拼接前缀
            # ⚠️ v1.2.22 修正两处旧 bug：
            #   ① **不拆词元** —— 旧版按空白 split，会把 "lib-editor-hint--" 拆成
            #      若干词元，其中 "th" 会误配 theme-*（假动态命中）。
            #      ⇒ 现在只取「字符串字面量本身」作为前缀。
            #   ② 额外收集「字面量以 - / -- 结尾」的情况（'lib-editor-hint--' + kind）。
            for dp, dn, fns in os.walk(os.path.join(UI, "static", "js")):
                for fn in fns:
                    if not fn.endswith(".js"):
                        continue
                    s = open(os.path.join(dp, fn), encoding="utf-8").read()
                    for m in re.finditer(r"['\"]([^'\"\n]{1,60}?)['\"]\s*\+", s):
                        lit = m.group(1).strip()
                        if not re.match(r"^[a-zA-Z][\w-]*[-]*$", lit):
                            continue
                        # ⚠️ 排除「id 拼接」误配：chart.js 里 `var id = 'th' + n`
                        #    生成的是**元素 id**（不是 class）⇒ 不能拿 'th' 当 class 前缀，
                        #    否则 .thr-* 全被误判成「动态拼接命中」。
                        #    判据：紧邻匹配处若是 id 赋值（id= / var id = / getElementById），跳过。
                        ctx = s[max(0, m.start() - 60):m.start()]
                        if re.search(r"\b(var|let|const)\s+id\s*=\s*$", ctx) \
                                or re.search(r"\bid\s*=\s*['\"]?$", ctx):
                            continue
                        dyn_prefixes.add(lit)

            browser.close()

        print()
        print("=" * 78)
        print("运行时出现的 class：%d 个" % len(runtime_classes))
        print("CSS 定义的 class：%d 个" % len(defined))
        print("=" * 78)

        truly_dead = []
        dyn_maybe = []
        for nm, ln in sorted(defined.items(), key=lambda kv: kv[1]):
            if nm in runtime_classes:
                continue
            # 动态拼接前缀命中 ⇒ 可能是运行时生成
            hit = [p for p in dyn_prefixes if nm.startswith(p) and len(nm) > len(p)]
            if hit:
                dyn_maybe.append((nm, ln, hit[0]))
            else:
                truly_dead.append((nm, ln))

        print()
        print("◆ 运行时**未出现**（真死候选）%d 个：" % len(truly_dead))
        for nm, ln in truly_dead:
            print("    .%-42s app.css:%d" % (nm, ln))
        print()
        print("◆ 动态前缀命中（**不可删**，静态扫描误判）%d 个：" % len(dyn_maybe))
        for nm, ln, p in dyn_maybe[:40]:
            print("    .%-42s app.css:%d   前缀='%s'" % (nm, ln, p))

        # ⚠️⚠️ **可信度闸门**（v1.2.22 补）：本探针最大的坑是
        #   「页面数据没加载完 ⇒ 很多面板是空的 ⇒ 只抓到一小部分 class
        #     ⇒ 把大量活类误判成真死」。
        #   实测：数据未就绪时只抓到 180/558 个 class，"真死候选"虚高到 322 个。
        #   ⇒ 覆盖率过低时，**本探针的"真死"清单不可作为判死依据**，
        #     只能作辅助（用于确认"某类确实没出现过"）。
        #   真正的判死仍须走：静态精确提取 + 动态前缀展开 + 人工审查 + git 历史。
        coverage = (len(runtime_classes) / len(defined)) if defined else 0.0
        TRUST_MIN = 0.60
        trusted = coverage >= TRUST_MIN
        print()
        print("=" * 78)
        print("覆盖率：运行时 %d / CSS 定义 %d = %.1f%%  阈值 %.0f%%" % (
            len(runtime_classes), len(defined), coverage * 100, TRUST_MIN * 100))
        if trusted:
            print("✅ 可信度达标 ⇒ 「真死候选」清单可作判死依据（仍建议人工复核）")
        else:
            print("❌ **可信度不达标 ⇒ 上面那份「真死候选」清单不可作为判死依据！**")
            print("   原因：页面数据未加载完成，很多面板是空的 ⇒ class 抓不全 ⇒ 虚高。")
            print("   本探针此时只能用于**反向确认**（某个类确实从未出现过）。")
            print("   真正的判死请走：静态精确提取 + 动态前缀展开 + 人工审查 + git 历史。")
        print("=" * 78)

        out = {
            "runtime_classes": sorted(runtime_classes),
            "defined_count": len(defined),
            "runtime_count": len(runtime_classes),
            "coverage": round(coverage, 4),
            "trusted": trusted,
            "trust_min": TRUST_MIN,
            "truly_dead": [{"name": n, "line": l} for n, l in truly_dead],
            "dyn_maybe": [{"name": n, "line": l, "prefix": p} for n, l, p in dyn_maybe],
            "dyn_prefixes": sorted(dyn_prefixes),
        }
        p = os.path.join(ROOT, ".workbuddy", "baseline", "runtime_css_usage.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print()
        print("结果 → %s" % p)
        return 0
    finally:
        httpd.shutdown()
        _safe_rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
