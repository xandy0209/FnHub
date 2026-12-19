#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
探针：「重新扫描」按钮的归属与位置（v1.2.67）

【老板要求（2026-12-16）】
  「『重新扫描』既然是第 2 步『备份内容预览』的刷新按钮，
    那就调整放到第 2 步的卡片标题栏上显示。」

【改动前（v1.2.61 ~ v1.2.66）】
  div.card#panel-backup
    ├─ header                      ← ⚠️ 按钮挂在**整卡**标题栏：💾 系统重装备份 … [重新扫描]
    └─ div.body
       ├─ div.sb-step#sbStep1      导出官方系统配置
       ├─ div.sb-step#sbStep2
       │  ├─ div.sb-step-h         ② 备份内容预览        ← 按钮的**正确**归属（改动后）
       │  └─ div.sb-step-b         #sbSummary / #sbItems
       └─ div.sb-step#sbStep3      一键打包

【改动后（v1.2.67）】
  按钮从 card > header 搬到 #sbStep2 > .sb-step-h 的**右端**。
  app.js 一行未改 —— 绑定仍是 $('#btnSbScan')，所以本探针必须证明
  「换了位置之后，点它还能真的重新扫描」。

【断言分组】
  A. 身份：存在、是 button、文案仍「重新扫描」、全页只有一个
  B. 归属：在 #sbStep2 内、在 .sb-step-h 内、**不在** card>header（旧位）、
            **不在** .sb-step-b（内容区，最容易搬错的一层）
  C. 位置：按钮右边缘贴标题行右内边缘（证明 margin-left:auto 生效）、
            不压住标题文字、垂直居中、完全在标题行矩形内、标题行不横向溢出
  D. 卡片标题栏：里面不再有 button、高度回落到「只有标题」的水平
  E. 行为：点一次 ⇒ 真的发一次 api/sysbackup/scan，且结果仍会被渲染进 #sbSummary
  F. 窄屏（560px）：仍在标题行内、不溢出、标题不被压成竖排
  G. 无 JS 错误

【变异测试（防假绿，记忆铁律 118）】
  这条改动是纯 DOM 搬移，最容易「以为搬了其实没搬」或「搬了但没贴右端」。
  三个变异器都必须让**指定**断言变红，否则探针无效：
    M1 按钮搬回 card > header（旧位置）        ⇒ B2 / B3 必须红
    M2 删掉 .sb-step-h > .btn 的 margin-left:auto ⇒ C1 必须红
    M3 按钮塞进 .sb-step-b（第 2 步内容区）     ⇒ B2 必须红
"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import http.server
import socketserver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")

TOL = 0.6          # 几何取整容差
ALIGN_TOL = 2.0    # 「贴右端 / 居中」的人眼可辨临界

# 第 2 步标题行高度上限：只有编号徽标(20px)时约 38px；带 .btn.sm(26px) 约 44px
# ⇒ 给到 52px，超出说明布局挤开了（比如标题被压成两行/竖排）
STEP_HEAD_MAX_H = 52.0
# 卡片标题栏（只剩 h2）上限：实测约 53px，给到 60
CARD_HEAD_MAX_H = 60.0

PASS = []
FAIL = []

# 点击按钮应打到的接口（BASE = 'api/' ⇒ 相对路径 api/sysbackup/scan）
SCAN_PATH = "api/sysbackup/scan"

# 后端桩：字段按 sysbackup.py scan() 的真实返回形状给
STUB = {
    "ok": True,
    "appVersion": "1.2.67",
    "schema": 1,
    "dockerRootDir": "/vol1/docker",
    "dockerRootErr": "",
    "dockerDataOnDataDisk": True,
    "composeCount": 2,
    "composeErr": "",
    "projects": [],
    "items": [
        {"key": "docker_daemon", "path": "/etc/docker/daemon.json", "size": 120,
         "required": True, "present": True, "note": "★ 丢失后容器会全部\"消失\""},
        {"key": "official_bin", "path": "官方系统配置 bin", "size": 0,
         "required": True, "present": False, "note": "★ 必填"},
    ],
    "missing": [],
    "totalSize": 1234567,
    "totalHuman": "1.18 MB",          # ← E3 用这个串证明「扫描结果真的被渲染了」
    "appsCount": 7,
    "containersCount": 3,
    "bin": {"present": False, "size": 0},
    "ssdCache": {"state": "unknown", "paths": [], "evidence": []},
}


def check(cid, name, cond, detail=""):
    if cond:
        PASS.append("%s %s" % (cid, name))
        print("  [PASS] %s %s" % (cid, name))
    else:
        FAIL.append(("%s %s" % (cid, name), detail))
        print("  [FAIL] %s %s  <<< %s" % (cid, name, detail))


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_handler(root):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=root, **kw)

        def log_message(self, *a):
            pass

    return Handler


def serve(root):
    port = free_port()
    httpd = socketserver.TCPServer(("127.0.0.1", port), make_handler(root))
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port, httpd


# ---------------------------------------------------------------- 测量 JS

MEASURE_JS = """() => {
    const q = s => document.querySelector(s);
    const cs = e => e ? getComputedStyle(e) : null;
    const px = v => { const f = parseFloat(v); return isNaN(f) ? 0 : f; };

    const btn = q('#btnSbScan');
    const step = q('#sbStep2');
    const head = step ? step.querySelector('.sb-step-h') : null;
    const sbody = step ? step.querySelector('.sb-step-b') : null;
    const panel = q('#panel-backup');
    const card = panel ? panel.querySelector('.card') : null;
    const cardHead = card ? card.querySelector('header') : null;
    const num = head ? head.querySelector('.sb-num') : null;

    if (!btn || !head) {
        return { exists: !!btn, headExists: !!head };
    }

    const br = btn.getBoundingClientRect();
    const hr = head.getBoundingClientRect();
    const hcs = cs(head);

    /* 标题行右/左内边缘（.sb-step-h → padding 9px 13px） */
    const innerLeft = hr.left + px(hcs.paddingLeft);
    const innerRight = hr.left + hr.width - px(hcs.paddingRight);
    const innerTop = hr.top + px(hcs.paddingTop);
    const innerBottom = hr.top + hr.height - px(hcs.paddingBottom);

    /* 标题文字（「备份内容预览」是 .sb-step-h 里的**文本节点**，
       不是元素 ⇒ 只能用 Range 取它的矩形，不能 querySelector） */
    let textRect = null;
    for (const n of head.childNodes) {
        if (n.nodeType === 3 && n.textContent.trim()) {
            const rg = document.createRange();
            rg.selectNodeContents(n);
            const r = rg.getBoundingClientRect();
            if (r.width > 0) { textRect = { left: r.left, right: r.right,
                                            top: r.top, bottom: r.bottom }; }
            break;
        }
    }

    const chr = cardHead ? cardHead.getBoundingClientRect() : null;
    const chs = cs(cardHead);

    return {
        exists: true,
        headExists: true,
        tagName: btn.tagName,
        text: (btn.textContent || '').trim(),
        idCount: document.querySelectorAll('[id="btnSbScan"]').length,
        btnType: btn.getAttribute('type'),

        /* —— 归属 —— */
        inStep2: !!(step && step.contains(btn)),
        inStepHead: !!(head && head.contains(btn)),
        isDirectChildOfHead: btn.parentElement === head,
        inCardHeader: !!(cardHead && cardHead.contains(btn)),
        inStepBody: !!(sbody && sbody.contains(btn)),
        inPanel: !!(panel && panel.contains(btn)),
        stepNumText: num ? (num.textContent || '').trim() : null,
        headText: (head.textContent || '').replace(/\\s+/g, ' ').trim(),

        /* —— 几何 —— */
        btnLeft: +br.left.toFixed(2),
        btnRight: +br.right.toFixed(2),
        btnTop: +br.top.toFixed(2),
        btnBottom: +br.bottom.toFixed(2),
        btnW: +br.width.toFixed(2),
        btnH: +br.height.toFixed(2),
        btnCenterY: +((br.top + br.bottom) / 2).toFixed(2),
        headLeft: +hr.left.toFixed(2),
        headRight: +hr.right.toFixed(2),
        headTop: +hr.top.toFixed(2),
        headH: +hr.height.toFixed(2),
        innerLeft: +innerLeft.toFixed(2),
        innerRight: +innerRight.toFixed(2),
        contentCenterY: +((innerTop + innerBottom) / 2).toFixed(2),
        textLeft: textRect ? +textRect.left.toFixed(2) : null,
        textRight: textRect ? +textRect.right.toFixed(2) : null,
        marginLeft: hcs ? null : null,
        btnMarginLeft: cs(btn).marginLeft,
        headScrollW: head.scrollWidth,
        headClientW: head.clientWidth,
        display: cs(btn).display,
        visible: br.width > 0 && br.height > 0 && cs(btn).display !== 'none',

        /* —— 卡片标题栏 —— */
        cardHeadButtons: cardHead ? cardHead.querySelectorAll('button').length : null,
        /* 2026-12-19：卡片标题栏新增折叠钮（data-card-fold）⇒ 区分「非折叠钮」 */
        cardHeadNonFoldButtons: cardHead
            ? [...cardHead.querySelectorAll('button')]
                .filter(function (b) { return !b.hasAttribute('data-card-fold'); }).length
            : null,
        cardHeadFoldBtn: cardHead ? cardHead.querySelectorAll('[data-card-fold]').length : null,
        cardHeadH: chr ? +chr.height.toFixed(2) : null,
        cardHeadText: cardHead ? (cardHead.textContent || '').replace(/\\s+/g, ' ').trim() : null,

        /* —— 整页横向溢出 —— */
        docScrollW: document.documentElement.scrollWidth,
        docClientW: document.documentElement.clientWidth,
    };
}"""

SUMMARY_JS = """() => {
    const s = document.querySelector('#sbSummary');
    return s ? (s.textContent || '').replace(/\\s+/g, ' ').trim() : null;
}"""


def run_case(url, label):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 900})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))

        # ★ 必须在 goto 之前挂桩：面板初始化时（sbInit 末尾）会自动扫一次，
        #   桩装晚了那次请求会 404，界面报错干扰后面的测量。
        hits = {"n": 0, "method": None, "url": None, "body": None}

        def handle_scan(route):
            hits["n"] += 1
            hits["method"] = route.request.method
            hits["url"] = route.request.url
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(STUB, ensure_ascii=False))

        page.route("**/%s" % SCAN_PATH, handle_scan)
        page.route("**/api/sysbackup/list", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "backups": [], "files": []})))

        page.goto(url, wait_until="load")
        page.wait_for_timeout(700)
        # 记忆铁律 50：本地无后端 ⇒ 别让错误 toast 遮挡几何测量
        page.evaluate(
            """() => {
                const st = document.createElement('style');
                st.id = '__probe_hide_toast';
                st.textContent = '.toast{display:none !important;}';
                document.head.appendChild(st);
            }"""
        )

        # 切到「重装备份」面板 —— 面板不激活时 rect 全 0，等于什么都没测
        page.click('[data-tab="backup"]')
        page.wait_for_timeout(400)
        # ★ 2026-12-19：重装备份页两张卡片现在支持收起/展开且**默认收起**
        #   ⇒ 必须先把「系统重装备份」卡片展开，否则 #btnSbScan 在 display:none
        #     的 body 里（几何全 0 ⇒ 断言假绿 / click 超时）。
        page.click('#sbBackupCard [data-card-fold]')
        page.wait_for_timeout(400)

        m = page.evaluate(MEASURE_JS)

        # —— 行为：点一次，必须真的再发一次扫描，并且结果被渲染 ——
        hits["n"] = 0
        hits["method"] = None
        before = page.evaluate(SUMMARY_JS)
        page.click('#btnSbScan')
        page.wait_for_timeout(600)
        after = page.evaluate(SUMMARY_JS)
        click_hits = hits["n"]
        click_method = hits["method"]
        click_url = hits["url"]

        # —— 窄屏 ——
        page.set_viewport_size({"width": 560, "height": 900})
        page.wait_for_timeout(400)
        m_narrow = page.evaluate(MEASURE_JS)

        browser.close()

    return {
        "m": m, "m_narrow": m_narrow,
        "summary_before": before, "summary_after": after,
        "click_hits": click_hits, "click_method": click_method,
        "click_url": click_url,
        "errs": errs,
    }


# ---------------------------------------------------------------- 断言

def assertions(r):
    m = r["m"]
    n = r["m_narrow"]
    out = []

    def add(cid, name, ok, detail=""):
        out.append((cid, name, bool(ok), detail))

    # ---- A 身份 ----
    add("A1", "按钮 #btnSbScan 存在且是 <button>",
        m.get("exists") and m.get("tagName") == "BUTTON", str(m.get("tagName")))
    add("A2", "文案仍是「重新扫描」（JS 不改文案，只改位置）",
        m.get("text") == "重新扫描", repr(m.get("text")))
    add("A3", "全页只有一个 #btnSbScan（没留旧副本）",
        m.get("idCount") == 1, "idCount=%s" % m.get("idCount"))
    add("A4", "type 仍是 button（面板里不能是 submit）",
        m.get("btnType") == "button", str(m.get("btnType")))

    # ---- B 归属 ----
    add("B1", "按钮在 #sbStep2 内",
        m.get("inStep2"), "inStep2=%s" % m.get("inStep2"))
    add("B2", "按钮在 .sb-step-h 内（第 2 步的标题行）",
        m.get("inStepHead"), "inStepHead=%s" % m.get("inStepHead"))
    add("B3", "按钮是 .sb-step-h 的直接子元素（不是塞进内部某层壳）",
        m.get("isDirectChildOfHead"), "direct=%s" % m.get("isDirectChildOfHead"))
    add("B4", "按钮**不在** card > header（旧位置已清空）",
        not m.get("inCardHeader"), "inCardHeader=%s" % m.get("inCardHeader"))
    add("B5", "按钮**不在** .sb-step-b（第 2 步内容区，最容易搬错的一层）",
        not m.get("inStepBody"), "inStepBody=%s" % m.get("inStepBody"))
    add("B6", "同一标题行仍是「② 备份内容预览」（编号与标题没被搬坏）",
        m.get("stepNumText") == "2" and "备份内容预览" in (m.get("headText") or ""),
        "num=%r head=%r" % (m.get("stepNumText"), m.get("headText")))

    # ---- C 位置 ----
    add("C1", "按钮右边缘贴标题行右内边缘（margin-left:auto 生效）",
        m.get("btnRight") is not None
        and abs(m["btnRight"] - m["innerRight"]) <= ALIGN_TOL,
        "btnRight=%s innerRight=%s" % (m.get("btnRight"), m.get("innerRight")))
    add("C2", "按钮不压住标题文字（按钮左边缘 > 文字右边缘）",
        m.get("textRight") is not None and m["btnLeft"] >= m["textRight"],
        "btnLeft=%s textRight=%s" % (m.get("btnLeft"), m.get("textRight")))
    add("C3", "按钮在标题行里垂直居中",
        m.get("btnCenterY") is not None
        and abs(m["btnCenterY"] - m["contentCenterY"]) <= ALIGN_TOL,
        "btnCenterY=%s contentCenterY=%s" % (m.get("btnCenterY"), m.get("contentCenterY")))
    add("C4", "按钮完全落在标题行矩形内（不上下溢出）",
        m.get("btnTop") >= m["headTop"] - TOL
        and m["btnBottom"] <= m["headTop"] + m["headH"] + TOL,
        "btn=[%s,%s] head=[%s,%s]" % (m.get("btnTop"), m.get("btnBottom"),
                                      m.get("headTop"),
                                      m.get("headH") and m["headTop"] + m["headH"]))
    add("C5", "标题行没有横向溢出（按钮没把标题行撑破）",
        m.get("headScrollW") is not None
        and m["headScrollW"] <= m["headClientW"] + 1,
        "scrollW=%s clientW=%s" % (m.get("headScrollW"), m.get("headClientW")))
    add("C6", "按钮可见（有宽高、display 不是 none）",
        m.get("visible"), "display=%s w=%s h=%s" % (m.get("display"),
                                                    m.get("btnW"), m.get("btnH")))

    # ---- D 卡片标题栏 ----
    # 2026-12-19：老板要求重装备份卡片支持收起/展开 ⇒ 卡片标题栏**允许**折叠钮
    # （data-card-fold）；但「重新扫描」仍不得回到卡片标题栏。
    add("D1", "卡片标题栏里没有「重新扫描」按钮（只剩标题 + 折叠钮）",
        m.get("cardHeadNonFoldButtons") == 0 and m.get("cardHeadFoldBtn") == 1,
        "buttons=%s nonFold=%s fold=%s" % (
            m.get("cardHeadButtons"), m.get("cardHeadNonFoldButtons"), m.get("cardHeadFoldBtn")))
    add("D2", "卡片标题栏高度回落到「只有标题」的水平（≤%.0fpx）" % CARD_HEAD_MAX_H,
        m.get("cardHeadH") is not None and m["cardHeadH"] <= CARD_HEAD_MAX_H,
        "headH=%s" % m.get("cardHeadH"))
    add("D3", "卡片标题栏文案仍是「系统重装备份」",
        "系统重装备份" in (m.get("cardHeadText") or ""), str(m.get("cardHeadText")))

    # ---- E 行为 ----
    add("E1", "点一次「重新扫描」⇒ 真的发一次 %s" % SCAN_PATH,
        r["click_hits"] == 1, "请求数=%s url=%s" % (r["click_hits"], r["click_url"]))
    add("E2", "请求方法仍是 GET（搬 DOM 不该改变调用方式）",
        r["click_method"] == "GET", str(r["click_method"]))
    add("E3", "扫描结果仍被渲染进 #sbSummary（链路没断，不只是发了请求）",
        "1.18 MB" in (r["summary_after"] or ""),
        "before=%r after=%r" % (r["summary_before"], r["summary_after"]))

    # ---- F 窄屏 ----
    add("F1", "[560px] 按钮仍在 .sb-step-h 内",
        n.get("inStepHead") and n.get("isDirectChildOfHead"),
        "inStepHead=%s direct=%s" % (n.get("inStepHead"), n.get("isDirectChildOfHead")))
    add("F2", "[560px] 按钮仍贴标题行右内边缘",
        n.get("btnRight") is not None
        and abs(n["btnRight"] - n["innerRight"]) <= ALIGN_TOL,
        "btnRight=%s innerRight=%s" % (n.get("btnRight"), n.get("innerRight")))
    add("F3", "[560px] 标题行高度没被挤爆（≤%.0fpx ⇒ 标题没变竖排）" % STEP_HEAD_MAX_H,
        n.get("headH") is not None and n["headH"] <= STEP_HEAD_MAX_H,
        "headH=%s" % n.get("headH"))
    add("F4", "[560px] 整页不横向溢出",
        n.get("docScrollW") is not None
        and n["docScrollW"] <= n["docClientW"] + 1,
        "scrollW=%s clientW=%s" % (n.get("docScrollW"), n.get("docClientW")))

    # ---- G JS 错误 ----
    add("G1", "全程无 JS 错误", not r["errs"], str(r["errs"])[:300])

    return out


# ---------------------------------------------------------------- 变异器

# 当前（正确）的第 2 步标题行片段见 index.html#sbStep2；变异器按「摘出按钮再插到别处」
# 的方式改写，不依赖写死的整段字符串（少一处以后改布局就失效的耦合）。
_BTN_RE = re.compile(r'[ \t]*<button[^>]*id="btnSbScan"[^>]*>.*?</button>\n?', re.S)


def _strip_btn(src):
    """把按钮从 sb-step-h 里摘出来，返回 (去掉按钮的源码, 按钮标签)。"""
    m = _BTN_RE.search(src)
    if not m:
        raise RuntimeError("找不到 #btnSbScan 标签 ⇒ 变异器失效")
    tag = m.group(0).strip()
    return src[:m.start()] + src[m.end():], tag


def mut_move_back_to_card_header(src):
    """M1：搬回 card > header（v1.2.61~v1.2.66 的旧位置）。"""
    src, tag = _strip_btn(src)
    anchor = ('<h2><span class="tools-ico" aria-hidden="true">💾</span> 系统重装备份</h2>')
    if anchor not in src:
        raise RuntimeError("找不到卡片标题 h2 ⇒ M1 变异器失效")
    return src.replace(anchor, anchor + "\n        " + tag, 1)


def mut_move_into_step_body(src):
    """M3：塞进 .sb-step-b（第 2 步内容区 —— 看着「在第 2 步里」，其实归属错了）。"""
    src, tag = _strip_btn(src)
    anchor = '<div class="sb-step-b">'
    i = src.find('<div class="sb-step" id="sbStep2">')
    j = src.find(anchor, i)
    if i < 0 or j < 0:
        raise RuntimeError("找不到 #sbStep2 的 .sb-step-b ⇒ M3 变异器失效")
    k = j + len(anchor)
    return src[:k] + "\n            " + tag + src[k:]


def mut_drop_btn_right_margin(css):
    """M2：删掉 margin-left:auto ⇒ 按钮会紧贴标题文字左侧。"""
    old = ".sb-step-h > .btn {\n  margin-left: auto;\n  flex: 0 0 auto;\n}"
    if old not in css:
        raise RuntimeError("找不到 .sb-step-h > .btn 规则 ⇒ M2 变异器失效")
    return css.replace(old, ".sb-step-h > .btn {\n  flex: 0 0 auto;\n}", 1)


HTML_MUTATORS = {"M1": mut_move_back_to_card_header, "M3": mut_move_into_step_body}
CSS_MUTATORS = {"M2": mut_drop_btn_right_margin}


def prepare_case(name, mutator):
    tmp = tempfile.mkdtemp(prefix="probe_sbscan_%s_" % name)
    root = os.path.join(tmp, "ui")
    shutil.copytree(UI, root)
    if mutator is not None:
        if name in HTML_MUTATORS:
            path = os.path.join(root, "index.html")
        else:
            path = os.path.join(root, "static", "css", "app.css")
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        new = mutator(src)
        if new == src:
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError("变异器 %s 没改到任何代码 ⇒ 变异无效" % name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new)
    return root, tmp


def main():
    print("harness 根目录: %s\n" % UI)

    port, httpd = serve(UI)
    try:
        real = run_case("http://127.0.0.1:%d/index.html" % port, "真实代码")
    finally:
        httpd.shutdown()

    print("=== 真实代码（v1.2.67：「重新扫描」在第 2 步标题行右端）===")
    for cid, name, ok, detail in assertions(real):
        check(cid, name, ok, detail)

    print("\n=== 变异测试（防假绿：每个变异都必须让指定断言变红）===")
    mutations = [
        ("M1", "按钮搬回 card > header（旧位置）", mut_move_back_to_card_header, ["B2", "B4"]),
        ("M2", "删掉 margin-left:auto（不再贴右端）", mut_drop_btn_right_margin, ["C1"]),
        ("M3", "按钮塞进 .sb-step-b（第 2 步内容区）", mut_move_into_step_body, ["B2"]),
    ]
    for name, desc, mutator, expect_red in mutations:
        root, tmp = prepare_case(name, mutator)
        try:
            p, h_ = serve(root)
            try:
                r = run_case("http://127.0.0.1:%d/index.html" % p, name)
            finally:
                h_.shutdown()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        res = {cid: ok for cid, _n, ok, _d in assertions(r)}
        red = sorted([cid for cid, ok in res.items() if not ok])
        hit = [cid for cid in expect_red if cid in red]
        print("  --- %s %s ---" % (name, desc))
        print("      变红断言: %s" % (", ".join(red) if red else "（无）"))
        check("%s-1" % name, "%s 变异后指定断言确实变红（期望 %s）"
              % (name, "/".join(expect_red)),
              len(hit) == len(expect_red),
              "期望 %s 变红，实际变红 %s" % (expect_red, red))
        total = len(res)
        check("%s-2" % name, "%s 变异只打中相关断言（%d/%d 仍通过）"
              % (name, total - len(red), total),
              total - len(red) >= total // 2,
              "变红 %d / 共 %d：%s" % (len(red), total, red))

    print("\n" + "=" * 62)
    print("通过 %d 项 / 失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        print("\n失败明细：")
        for n, d in FAIL:
            print("  ✗ %s   %s" % (n, d))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
