#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
探针：v1.2.75「☁ 资料云备份」顶部标题栏的前置条件标识 + 浮动说明

【老板要求（2026-12-19）】
  「针对资料云备份的前置条件，需要在其顶部标题栏中新增标识进行浮动呈现
    对应的要求说明（之前独立应用安装界面的几点说明信息）」

【实现】
  app/ui/index.html  #panel-cloudbackup > .cb-card.cb-top > .cb-brand
    └─ .cb-title-row
        ├─ h2.cb-title 「资料云备份」
        └─ span.cb-req#cbReq
             ├─ button#cbReqBtn.cb-req-btn 「使用要求」（::before 画 ⓘ 圆圈）
             └─ div#cbReqPop.cb-req-pop[role=tooltip]  默认 hidden
                  ├─ .cb-req-head 「使用前请确认以下要求」
                  └─ ol.cb-req-list × 5 条（原独立应用 wizard/install 的 5 点说明）
  app/ui/static/js/cloud-backup.js  bind() 内：
    悬停展开 / 点击固定 / 移出（未固定）180ms 后收起 / 点外部收起 / Esc 收起。
  app/ui/static/css/cloud-backup.css：.cb-req* 样式（颜色全走主题变量）。

【断言分组】
  A. 结构：标识在顶部标题栏 .cb-top 内、与标题同一行；弹层初始隐藏、含 5 条、关键词齐全
  B. 交互：悬停展开；移开收起；点击固定（移开仍在）；点弹层内不关；
           点外部收起；Esc 收起；aria-expanded 同步
  C. 几何：弹层浮在按钮下方、不超出视口、不撑破页面（1440 / 980 / 760 三档）
  D. 无 JS 报错
"""
import json
import os
import socket
import sys
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

PASS = []
FAIL = []

# 后端桩：按 cloud_backup.py status()/trend() 的最小形状
STATUS_STUB = {
    "ok": True,
    "state": "idle",
    "job": None,
    "config": {"schedule_enabled": False, "schedule_time": "03:00", "transfers": 3,
               "notify_webhook": ""},
    "mappings": [],
    "runs": [],
    "env": {"openlist": {"state": "ok"}},
    "checked_at": 1766140000,
}
TREND_STUB = {"ok": True, "points": []}

KEYWORDS = ["OpenList", "rclone.conf", "openlist", "配置", "映射", "环境自检", "本地目录", "不会删除云端已有文件"]


def check(cid, name, cond, detail=""):
    if cond:
        PASS.append("%s %s" % (cid, name))
        print("  [PASS] %s %s" % (cid, name))
    else:
        FAIL.append(("%s %s" % (cid, name), detail))
        print("  [FAIL] %s %s  <<< %s" % (cid, name, detail))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def serve(root):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=root, **kw)

        def log_message(self, *a):
            pass

    port = free_port()
    httpd = socketserver.TCPServer(("127.0.0.1", port), Handler)
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


STRUCT_JS = """() => {
    const q = s => document.querySelector(s);
    const qa = s => [...document.querySelectorAll(s)];
    const cs = (e, p) => e ? getComputedStyle(e, p || null) : null;
    const top = q('#panel-cloudbackup .cb-top');
    const brand = top ? top.querySelector('.cb-brand') : null;
    const row = q('#panel-cloudbackup .cb-title-row');
    const title = q('#panel-cloudbackup .cb-title');
    const btn = q('#cbReqBtn');
    const pop = q('#cbReqPop');
    const wrap = q('#cbReq');
    if (!btn || !pop || !top) return { exists: false };
    const popCs = cs(pop);
    const before = cs(btn, '::before');
    const items = qa('#cbReqPop .cb-req-list li');
    const br = btn.getBoundingClientRect();
    const tr = title ? title.getBoundingClientRect() : null;
    return {
        exists: true,
        btnInTop: top.contains(btn),
        btnInBrand: !!(brand && brand.contains(btn)),
        btnInTitleRow: !!(row && row.contains(btn)),
        btnTag: btn.tagName,
        btnText: (btn.textContent || '').trim(),
        btnType: btn.getAttribute('type'),
        ariaExpanded: btn.getAttribute('aria-expanded'),
        ariaControls: btn.getAttribute('aria-controls'),
        popId: pop.id,
        popHidden: pop.hidden,
        popDisplay: popCs ? popCs.display : null,
        popRole: pop.getAttribute('role'),
        popInTop: top.contains(pop),
        popInWrap: !!(wrap && wrap.contains(pop)),
        popPosition: popCs ? popCs.position : null,
        beforeContent: before ? before.content : null,
        beforeW: before ? before.width : null,
        itemCount: items.length,
        itemTexts: items.map(li => (li.textContent || '').replace(/\\s+/g, ' ').trim()),
        headText: (q('#cbReqPop .cb-req-head') || {}).textContent || '',
        btnW: br.width, btnH: br.height,
        btnRight: br.right, btnLeft: br.left,
        titleRight: tr ? tr.right : null,
        titleTop: tr ? tr.top : null, titleBottom: tr ? tr.bottom : null,
        btnTop: br.top, btnBottom: br.bottom,
        rowH: row ? row.getBoundingClientRect().height : null,
        titleRowGap: row ? (br.left - (tr ? tr.right : 0)) : null,
    };
}"""

POP_JS = """() => {
    const q = s => document.querySelector(s);
    const pop = q('#cbReqPop');
    const btn = q('#cbReqBtn');
    if (!pop || !btn) return null;
    const r = pop.getBoundingClientRect();
    const b = btn.getBoundingClientRect();
    const cs = getComputedStyle(pop);
    const vw = window.innerWidth, vh = window.innerHeight;
    return {
        hidden: pop.hidden,
        display: cs.display,
        visible: !pop.hidden && cs.display !== 'none' && r.width > 0 && r.height > 0,
        expanded: btn.getAttribute('aria-expanded'),
        left: r.left, right: r.right, top: r.top, bottom: r.bottom,
        w: r.width, h: r.height,
        btnBottom: b.bottom, btnLeft: b.left,
        vw: vw, vh: vh,
        inViewport: r.left >= -0.5 && r.right <= vw + 0.5 && r.top >= -0.5,
        docScrollW: document.documentElement.scrollWidth,
        docClientW: document.documentElement.clientWidth,
        opacity: cs.opacity,
        zIndex: cs.zIndex,
    };
}"""


def run_case(url, vw, vh, label):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": vw, "height": vh})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.route("**/api/cloudbackup/status*", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(STATUS_STUB, ensure_ascii=False)))
        page.route("**/api/cloudbackup/trend*", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(TREND_STUB, ensure_ascii=False)))
        page.route("**/api/cloudbackup/log*", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "lines": []})))
        page.goto(url, wait_until="load")
        page.wait_for_timeout(500)
        page.evaluate("""() => {
            const st = document.createElement('style'); st.id = '__probe_hide_toast';
            st.textContent = '.toast{display:none !important;}';
            document.head.appendChild(st);
        }""")
        page.click('[data-tab="cloudbackup"]')
        page.wait_for_timeout(600)

        s = page.evaluate(STRUCT_JS)
        p0 = page.evaluate(POP_JS)

        # ---------------- A 结构 ----------------
        print("\n== [%s] A 结构 ==" % label)
        check("A0", "标识与弹层存在", s.get("exists"), s)
        if not s.get("exists"):
            browser.close()
            return
        check("A1", "标识是 button#cbReqBtn，文案「使用要求」，位于顶部栏 .cb-top 的标题行内",
              s["btnTag"] == "BUTTON" and s["btnText"] == "使用要求"
              and s["btnInTop"] and s["btnInBrand"] and s["btnInTitleRow"], s)
        check("A2", "标识带 ⓘ 圆圈图标（::before content=i、宽>0）",
              s.get("beforeContent") in ('"i"', "'i'") and (s.get("beforeW") or "0") != "0px",
              "content=%r w=%r" % (s.get("beforeContent"), s.get("beforeW")))
        check("A3", "标识在标题右侧同一行（按钮 top/bottom 落在标题行高度内、与标题不重叠、间距 4~16px）",
              s["btnLeft"] > s["titleRight"]
              and s["btnTop"] >= s["titleTop"] - 1 and s["btnBottom"] <= s["titleBottom"] + 1
              and 4 <= s["titleRowGap"] <= 16,
              "gap=%s rowH=%s" % (s.get("titleRowGap"), s.get("rowH")))
        check("A4", "弹层 #cbReqPop 初始隐藏（hidden + display:none），aria-expanded=false",
              p0["hidden"] and not p0["visible"] and p0["display"] == "none"
              and p0["expanded"] == "false", p0)
        check("A5", "弹层 role=tooltip、绝对定位（浮动覆盖、不占文档流）、挂在 #cbReq 内且在 .cb-top 内",
              s["popRole"] == "tooltip" and s["popPosition"] == "absolute"
              and s["popInWrap"] and s["popInTop"], s)
        check("A6", "弹层含 5 条说明（与独立应用安装向导的 5 点一致）",
              s["itemCount"] == 5 and "使用前请确认" in s["headText"],
              "count=%s head=%r" % (s["itemCount"], s["headText"]))
        blob = " ".join(s["itemTexts"]) + " " + s["headText"]
        missing = [k for k in KEYWORDS if k not in blob]
        check("A7", "文案覆盖关键要求（OpenList / rclone.conf / 配置+映射 / 环境自检 / 本地目录 / 只增不删）",
              not missing, "missing=%s" % missing)
        print("      条数=%d，文本长度=%d" % (s["itemCount"], len(blob)))

        # ---------------- B 交互 ----------------
        print("\n== [%s] B 交互 ==" % label)
        page.hover("#cbReqBtn")
        page.wait_for_timeout(260)
        p1 = page.evaluate(POP_JS)
        check("B1", "悬停标识 ⇒ 弹层可见、aria-expanded=true",
              p1["visible"] and p1["expanded"] == "true", p1)
        check("B2", "弹层浮在标识下方（pop.top ≥ btn.bottom）且水平方向靠近标识",
              p1["top"] >= p1["btnBottom"] and p1["top"] - p1["btnBottom"] <= 16
              and abs(p1["left"] - p1["btnLeft"]) <= 24,
              "popTop=%.1f btnBottom=%.1f popLeft=%.1f btnLeft=%.1f" % (
                  p1["top"], p1["btnBottom"], p1["left"], p1["btnLeft"]))

        # 移到弹层内部：应保持展开（可阅读/选中文字）
        page.mouse.move(p1["left"] + p1["w"] / 2, p1["top"] + 20)
        page.wait_for_timeout(320)
        p_in = page.evaluate(POP_JS)
        check("B3", "鼠标移入弹层内仍保持展开", p_in["visible"], p_in)

        # 移开（未固定）⇒ 180ms 后收起
        page.mouse.move(4, vh - 4)
        page.wait_for_timeout(450)
        p2 = page.evaluate(POP_JS)
        check("B4", "鼠标移开（未点击固定）⇒ 自动收起、aria-expanded=false",
              not p2["visible"] and p2["hidden"] and p2["expanded"] == "false", p2)

        # 点击按钮 ⇒ 固定展开；移开鼠标仍在
        page.click("#cbReqBtn")
        page.wait_for_timeout(260)
        page.mouse.move(4, vh - 4)
        page.wait_for_timeout(450)
        p3 = page.evaluate(POP_JS)
        check("B5", "点击标识 ⇒ 固定展开（鼠标移开仍可见）", p3["visible"] and p3["expanded"] == "true", p3)

        # 点弹层内部 ⇒ 不关闭
        page.mouse.click(p3["left"] + p3["w"] / 2, p3["top"] + 30)
        page.wait_for_timeout(220)
        p4 = page.evaluate(POP_JS)
        check("B6", "点击弹层内部不关闭", p4["visible"], p4)

        # 点外部（页面左下角空白）⇒ 关闭
        page.mouse.click(12, vh - 12)
        page.wait_for_timeout(220)
        p5 = page.evaluate(POP_JS)
        check("B7", "点击弹层外部 ⇒ 收起", not p5["visible"] and p5["hidden"], p5)

        # 再点开 → Esc 关闭
        page.click("#cbReqBtn")
        page.wait_for_timeout(220)
        page.keyboard.press("Escape")
        page.wait_for_timeout(220)
        p6 = page.evaluate(POP_JS)
        check("B8", "点击展开后按 Esc ⇒ 收起", not p6["visible"] and p6["hidden"], p6)

        # 再次点击固定态按钮 ⇒ 切换关闭
        page.click("#cbReqBtn")
        page.wait_for_timeout(220)
        page.click("#cbReqBtn")
        page.wait_for_timeout(220)
        p7 = page.evaluate(POP_JS)
        check("B9", "再次点击标识（已固定）⇒ 切换关闭", not p7["visible"] and p7["hidden"], p7)

        # ---------------- C 几何 ----------------
        print("\n== [%s] C 几何 ==" % label)
        page.click("#cbReqBtn")
        page.wait_for_timeout(260)
        p8 = page.evaluate(POP_JS)
        check("C1", "弹层完全在视口内（左/右/上不越界）",
              p8["inViewport"] and p8["left"] >= 0 and p8["right"] <= vw + 0.5, p8)
        check("C2", "弹层宽度不超过 460（上限）且 ≥ 320（可读）",
              320 <= p8["w"] <= 460.5, "w=%.1f" % p8["w"])
        check("C3", "弹层是浮层：z-index 高于概览卡（>10）且不撑出页面横向滚动",
              int(p8["zIndex"]) > 10 and p8["docScrollW"] <= p8["docClientW"] + 1,
              "z=%s scrollW=%s clientW=%s" % (p8["zIndex"], p8["docScrollW"], p8["docClientW"]))
        # 弹层展开时下方是概览卡片：弹层真的盖在上面（elementFromPoint 命中弹层内元素）
        hit = page.evaluate("""() => {
            const pop = document.querySelector('#cbReqPop');
            const r = pop.getBoundingClientRect();
            const el = document.elementFromPoint(r.left + r.width / 2, r.top + 24);
            return { inPop: !!(el && pop.contains(el)), tag: el ? el.tagName + '.' + el.className : null };
        }""")
        check("C4", "弹层展开时位于最上层（中心点命中弹层内元素，不被其它卡片遮挡）",
              hit["inPop"], hit)

        # 收起后弹层不残留占位（隐藏后页面高度不变：对比展开前后 .cb-top 高度）
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        geom = page.evaluate("""() => {
            const top = document.querySelector('#panel-cloudbackup .cb-top');
            const r = top.getBoundingClientRect();
            const row = document.querySelector('#panel-cloudbackup .cb-title-row');
            const sub = document.querySelector('#subTitle');
            return {
                topH: r.height,
                rowH: row.getBoundingClientRect().height,
                subH: sub.getBoundingClientRect().height,
                docScrollW: document.documentElement.scrollWidth,
                docClientW: document.documentElement.clientWidth,
                topScrollW: top.scrollWidth, topClientW: top.clientWidth,
            };
        }""")
        check("C5", "收起后顶部栏不残留占位（标题行单行、.cb-top 无横向溢出、页面无横向溢出）",
              geom["rowH"] <= 30 and geom["topScrollW"] <= geom["topClientW"] + 1
              and geom["docScrollW"] <= geom["docClientW"] + 1, geom)

        # ---------------- D JS 错误 ----------------
        print("\n== [%s] D JS 错误 ==" % label)
        check("D1", "全程 0 个 JS 运行时错误", len(errs) == 0, errs[:3])

        browser.close()


def main():
    port, httpd = serve(UI)
    url = "http://127.0.0.1:%d/index.html" % port
    try:
        run_case(url, 1440, 900, "1440")
        run_case(url, 980, 800, "980")
        run_case(url, 760, 800, "760")
    finally:
        httpd.shutdown()
    print("\n通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for name, detail in FAIL:
            print("  FAIL: %s | %s" % (name, detail))
        sys.exit(1)


if __name__ == "__main__":
    main()
