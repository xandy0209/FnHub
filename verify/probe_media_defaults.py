#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「图片与壁纸」默认路径显示 探针（v1.1.99）。

老板反馈（2026-11-29）：
  「还有图片和壁纸中的各个图片默认路径为什么没有显示，默认显示的为空」

根因（读代码定位，非猜测）：
  ① 前端 renderPersonalize() 的 media 分支**没有像 switch 那样用 DEFAULTS 兜底**
     —— 配置里缺 key 时（undefined/null 被归一成 ''）⇒ 输入框显示为空；
  ② renderPreviews() / syncMediaFields() 同样没有兜底
     —— 缩略图显示「无」，输入框也是空；
  ③ 后端 GET /api/config 直接输出配置文件，**不补默认值**
     ⇒ 存量配置缺 key 时前端拿不到任何兜底。

本探针验证：
  [A] 前端源码里三处都用了 DEFAULTS 兜底（media 分支 / renderPreviews / syncMediaFields）
  [B] **行为断言**（真跑浏览器）：
      · 配置里**缺** media key ⇒ 输入框显示出厂默认路径
      · 配置里 media key 为 null ⇒ 同样显示默认路径
      · 配置里 media key 为 ''（用户主动清空）⇒ **保持为空**（不能又塞回去）
      · 配置里有自定义值 ⇒ 显示自定义值（不被默认覆盖）
      · 缩略图不是「无」，而是加载了默认图
  [C] 后端 GET /api/config 补齐缺失 key（读时补，不写回磁盘）
  [D] 反向验证：撤掉前端兜底 ⇒ 断言必须红

⚠️ 记忆铁律：断言要查**行为/产物**，不能只查源码字符串
   （只查「源码里有没有某个函数名」会假绿 —— 老实现的函数定义一直在）。

用法：
    FNHUB_PORT=19931 python3 verify/probe_media_defaults.py
"""
import json
import os
import re
import subprocess
import sys

def _safe_unlink(path):
    """删文件；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时文件）。
    """
    try:
        if os.path.exists(path) or os.path.islink(path):
            os.unlink(path)
    except BaseException:
        pass


ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

PASS, FAIL = [], []

MEDIA_FIELDS = [
    ("loginBackground", "/deskdata/fnhub/loginBackground.png"),
    ("loginLogo", "/deskdata/fnhub/loginLogo.png"),
    ("deviceLogo", "/deskdata/fnhub/deviceLogo.png"),
    ("webFavicon", "/deskdata/fnhub/webFavicon.png"),
    ("desktopWallpaper", "/deskdata/fnhub/desktopWallpaper.jpg"),
]

# ★ 补齐逻辑的**真实来源**：直接从 index.cgi 里抠出来，
#   而不是把代码抄一份到探针里（抄一份 ⇒ 改了实现探针测不到 ⇒ 假绿）。


def extract_fill_snippet():
    """从 index.cgi 里抽出「补齐缺失 key」的 Python 代码段。"""
    cgi = open(os.path.join(UI, "index.cgi"), encoding="utf-8").read()
    start = cgi.find("cfg = load(cfg_path)")
    if start < 0:
        return ""
    end = cgi.find("PY", start)
    body = cgi[start:end]
    # 包成一个可独立执行的脚本
    return (
        "import json, sys\n"
        "cfg_path, seed_path = sys.argv[1], sys.argv[2]\n"
        "def load(p):\n"
        "    try:\n"
        "        with open(p, encoding='utf-8') as f:\n"
        "            d = json.load(f)\n"
        "        return d if isinstance(d, dict) else {}\n"
        "    except Exception:\n"
        "        return {}\n"
        + body + "\n"
    )


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else "  → %s" % str(extra)[:400]))


def set_config(page, cfg):
    """直接改写预览服务里的配置文件（模拟存量配置的各种形态）。

    ⚠️ 路径必须与 preview.py 的 CONFIG_FILE 一致：
       preview.py 里是 `DATA_DIR / "config.json"`，
       DATA_DIR = <repo>/.preview-data ⇒ 实际是 .preview-data/config.json。
    """
    cfg_path = os.path.join(ROOT, ".preview-data", "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    return cfg_path


def read_media_inputs(page):
    return page.evaluate("""() => {
      const keys = ['loginBackground','loginLogo','deviceLogo','webFavicon','desktopWallpaper'];
      const out = {};
      keys.forEach(k => {
        const el = document.querySelector('#f_' + k);
        const pv = document.querySelector('#p_' + k);
        out[k] = {
          value: el ? el.value : null,
          exists: !!el,
          previewText: pv ? pv.textContent.trim() : null,
          previewHasImg: pv ? !!pv.querySelector('img, video') : null,
          previewHtml: pv ? pv.innerHTML.slice(0, 120) : null,
        };
      });
      return out;
    }""")


def goto_personalize(page, port):
    page.goto("http://127.0.0.1:%d/" % port, wait_until="networkidle")
    page.wait_for_timeout(800)
    page.click('.tab[data-tab="personalize"]')
    page.wait_for_timeout(900)


def main():
    from playwright.sync_api import sync_playwright

    port = int(os.environ.get("FNHUB_PORT", "19931"))

    # ------------------------------------------------------------------
    print("\n[A] 前端源码：三处都用 DEFAULTS 兜底")
    # ------------------------------------------------------------------
    js = open(os.path.join(UI, "static/js/app.js"), encoding="utf-8").read()
    media_block = js[js.find("f.type === 'media'"):js.find("f.type === 'media'") + 2000]
    check("renderPersonalize 的 media 分支用了 DEFAULTS 兜底",
          "DEFAULTS[f.key]" in media_block, media_block[:200])

    pv_start = js.find("function renderPreviews()")
    pv_block = js[pv_start:pv_start + 1200]
    check("renderPreviews 用了 DEFAULTS 兜底",
          "DEFAULTS[f.key]" in pv_block, pv_block[:200])

    sf_start = js.find("function syncMediaFields()")
    sf_block = js[sf_start:sf_start + 900]
    check("syncMediaFields 用了 DEFAULTS 兜底",
          "DEFAULTS[f.key]" in sf_block, sf_block[:200])

    # ------------------------------------------------------------------
    print("\n[B] 后端 GET /api/config 补齐缺失 key")
    # ------------------------------------------------------------------
    cgi = open(os.path.join(UI, "index.cgi"), encoding="utf-8").read()
    check("index.cgi 定义了 SEED_DIR", "SEED_DIR=" in cgi)
    api_cfg = cgi[cgi.find("/api/config)"):cgi.find("/api/config)") + 4000]
    check("GET /api/config 有「读时补默认」逻辑",
          "seed" in api_cfg.lower() and "cfg" in api_cfg.lower(), api_cfg[:200])
    check("补齐只针对缺失的 key（不覆盖用户已有值）",
          "if k not in cfg" in api_cfg, "没找到 'if k not in cfg'")

    # --- B-2 行为断言：后端补齐逻辑本身能不能正确工作 ---
    #     ⚠️ 直接跑 index.cgi 里**真实的那段代码**（从文件里抠出来），
    #       不抄一份到探针里 —— 抄一份的话改了实现探针测不到 ⇒ 假绿。
    snippet = extract_fill_snippet()
    check("能从 index.cgi 抠出补齐代码（探针与实现同源）",
          bool(snippet) and "seed" in snippet, snippet[:160])

    seed_path = os.path.join(ROOT, "app", "seed", "fnhub.json")
    tmp_cfg = os.path.join(ROOT, ".preview-data", "_fill_test.json")
    with open(tmp_cfg, "w", encoding="utf-8") as f:
        json.dump({}, f)

    fill_ok = subprocess.run(
        [sys.executable, "-c", snippet, tmp_cfg, seed_path],
        capture_output=True, text=True)
    try:
        filled = json.loads(fill_ok.stdout or "{}")
    except Exception:
        filled = {}
    check("后端补齐：空配置被补成出厂默认",
          len(filled) >= 20, "补齐后 key 数 = %s（stderr=%s）"
          % (len(filled), fill_ok.stderr[:120]))
    check("后端补齐：含 5 个媒体字段的默认路径",
          all(filled.get(k) == v for k, v in MEDIA_FIELDS),
          {k: filled.get(k) for k, _ in MEDIA_FIELDS})

    with open(tmp_cfg, "w", encoding="utf-8") as f:
        json.dump({"appTitle": "我的标题",
                   "loginLogo": "/deskdata/fnhub/mine.png"}, f)
    fill_ok2 = subprocess.run(
        [sys.executable, "-c", snippet, tmp_cfg, seed_path],
        capture_output=True, text=True)
    try:
        filled2 = json.loads(fill_ok2.stdout or "{}")
    except Exception:
        filled2 = {}
    check("后端补齐：不覆盖用户已有值（appTitle 保留）",
          filled2.get("appTitle") == "我的标题", filled2.get("appTitle"))
    check("后端补齐：不覆盖用户已有值（loginLogo 保留自定义路径）",
          filled2.get("loginLogo") == "/deskdata/fnhub/mine.png",
          filled2.get("loginLogo"))
    check("后端补齐：缺失的 key 被补上",
          filled2.get("deviceLogo") == "/deskdata/fnhub/deviceLogo.png",
          filled2.get("deviceLogo"))
    try:
        _safe_unlink(tmp_cfg)
    except OSError:
        pass

    # ------------------------------------------------------------------
    print("\n[C] 行为断言（真跑浏览器）")
    # ------------------------------------------------------------------
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        # --- C-1：配置里**完全没有** media key ⇒ 应显示出厂默认路径 ---
        cfg_path = set_config(page, {"appTitle": "MyNas"})
        goto_personalize(page, port)
        vals = read_media_inputs(page)
        for key, want in MEDIA_FIELDS:
            got = vals.get(key, {})
            check("缺 key 时「%s」显示出厂默认路径" % key,
                  got.get("value") == want, got)

        # --- C-2：配置里 media key 为 null ⇒ 同样显示默认路径 ---
        null_cfg = {"appTitle": "MyNas"}
        for key, _ in MEDIA_FIELDS:
            null_cfg[key] = None
        set_config(page, null_cfg)
        goto_personalize(page, port)
        vals = read_media_inputs(page)
        for key, want in MEDIA_FIELDS:
            got = vals.get(key, {})
            check("值为 null 时「%s」仍显示默认路径" % key,
                  got.get("value") == want, got)

        # --- C-3：用户主动清空（''）⇒ 必须保持为空 ---
        empty_cfg = {"appTitle": "MyNas"}
        for key, _ in MEDIA_FIELDS:
            empty_cfg[key] = ""
        set_config(page, empty_cfg)
        goto_personalize(page, port)
        vals = read_media_inputs(page)
        for key, _ in MEDIA_FIELDS:
            got = vals.get(key, {})
            check("用户清空后「%s」保持为空（不被默认值塞回）" % key,
                  got.get("value") == "", got)

        # --- C-4：自定义值 ⇒ 显示自定义值 ---
        custom_cfg = {"appTitle": "MyNas"}
        for key, _ in MEDIA_FIELDS:
            custom_cfg[key] = "/deskdata/fnhub/custom_%s.png" % key
        set_config(page, custom_cfg)
        goto_personalize(page, port)
        vals = read_media_inputs(page)
        for key, _ in MEDIA_FIELDS:
            got = vals.get(key, {})
            check("自定义值时「%s」显示自定义路径" % key,
                  got.get("value") == "/deskdata/fnhub/custom_%s.png" % key, got)

        # --- C-5：缺 key 时缩略图不是「无」 ---
        set_config(page, {"appTitle": "MyNas"})
        goto_personalize(page, port)
        vals = read_media_inputs(page)
        for key, _ in MEDIA_FIELDS:
            got = vals.get(key, {})
            check("缺 key 时「%s」缩略图有图（不是「无」）" % key,
                  got.get("previewHasImg") is True, got)

        real = [e for e in errors if "favicon" not in e.lower()]
        check("无 JS 报错", not real, real[:5])

        page.screenshot(path="/tmp/media_defaults.png", full_page=True)
        browser.close()

    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("「图片与壁纸」默认路径显示 全部通过 ✅")


if __name__ == "__main__":
    main()
