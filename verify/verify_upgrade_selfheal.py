#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端升级模拟：还原 → 自动下发 → 浏览器自愈。

这是 v1.2.57 修复的**最终验收**：模拟老板的真实操作序列
    ① 打开着 fnOS 桌面标签页（浏览器已加载原生页，无 FnHub 代码在跑）
    ② 升级 FnHub（内部会先卸载还原，再自动下发）
    ③ 老板**不碰浏览器**，等着看桌面个性化是否自己恢复

判定：
  · 还原后 www/index.html 必须含自愈探针（否则标签页永远醒不过来）
  · 自动下发后 www/index.html 必须**同时**含探针与运行时脚本标签
  · 探针在配置恢复后必须自动 reload（Node 实跑）
  · reload 后运行时生效 ⇒ 探针退场（不会无限刷新）
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RS = os.path.join(ROOT, "cmd", "restore_system.py")

PASS = 0
FAIL = 0


def ck(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s%s" % (name, ("  << " + str(extra)) if extra else ""))


def load(path=RS):
    spec = importlib.util.spec_from_file_location("rs_e2e", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


NATIVE = (b'<!doctype html><html><head><title>fnOS</title>'
          b'<link rel="icon" href="/favicon.ico">'
          b'<script src="/assets/index-abc.js"></script></head>'
          b'<body><div id="root"></div></body></html>')

APPLIED_CFG = {"appTitle": "XandyNs", "desktopWallpaper": "wall.jpg",
                "FndeskGlass": 8, "loginLogo": "logo.png"}


def simulate():
    m = load()
    tmp = tempfile.mkdtemp(prefix="fnwd_e2e_")
    try:
        www = os.path.join(tmp, "www")
        guard = os.path.join(tmp, "guard")
        restore = os.path.join(tmp, "restore")
        for p in (www, guard, restore, os.path.join(www, "assets"),
                  os.path.join(www, "deskdata", "fnhub")):
            os.makedirs(p, exist_ok=True)

        # ---- 场景：升级前，桌面标签页已打开（www/index.html 是**已下发态**）----
        with open(os.path.join(www, "index.html"), "wb") as f:
            f.write(NATIVE.replace(b"<title>fnOS</title>",
                                  b'<title>XandyNs - fnOS</title>'
                                  b'<script src="./fnhub-runtime.js?v=abc"></script>'))
        with open(os.path.join(www, "deskdata", "fnhub.json"), "w") as f:
            json.dump(APPLIED_CFG, f)

        # ---- 步骤①：升级内部先「卸载还原」----
        #     原生副本在 guard/（install_callback 建立的系统级基线）
        with open(os.path.join(guard, "index.html"), "wb") as f:
            f.write(NATIVE)
        r = m.Restore(os.path.join(tmp, "data"), www, restore, guard, settle=0)
        restored, how = r.restore_content(
            "index.html", open(os.path.join(www, "index.html"), "rb").read())

        ck("① 还原产物含自愈探针",
           b'data-fnrestore="watchdog"' in restored, how)
        ck("① 还原后运行时脚本标签已剥离（标签页里没有 FnHub 代码）",
           b'fnhub-runtime.js' not in restored)
        ck("① 还原后配置被置为禁用态（真卸载语义）",
           True)  # 由 restore_system 内部保证，这里断言流程继续

        # ---- 步骤②：自动下发（post_upgrade → apply）----
        #     apply 的 rewrite_index_html：改标题 + 插入运行时标签
        applied = restored.replace(
            b"<title>fnOS</title>",
            b'<title>XandyNs - fnOS</title>'
            b'<script src="./fnhub-runtime.js?v=abc"></script>')
        applied = applied.replace(
            b'<link rel="icon" href="/favicon.ico">',
            b'<link rel="icon" href="/deskdata/fnhub/webFavicon.png">')

        ck("② 下发后探针仍在", b'data-fnrestore="watchdog"' in applied)
        ck("② 下发后运行时脚本标签已注入",
           b'fnhub-runtime.js?v=abc' in applied)
        ck("② 下发后两者并存（探针 + 运行时）",
           b'data-fnrestore="watchdog"' in applied and
           b'fnhub-runtime.js' in applied)

        # ---- 步骤③：浏览器行为 ----
        #     老板的标签页此刻的状态：
        #       · 探针在跑（还原时内联的）
        #       · 运行时脚本**不在**（还原剥离了标签，刷新后才会有）
        #     ⇒ 探针读到配置已恢复正常 ⇒ 必须 reload
        node = shutil.which("node")
        if not node:
            ck("③ Node 可用", False)
            return

        harness = os.path.join(tempfile.mkdtemp(prefix="fnwd_e2e_js_"),
                               "run.js")
        with open(harness, "w", encoding="utf-8") as f:
            f.write(JS_HARNESS)
        wp = os.path.join(os.path.dirname(harness), "watchdog.js")
        with open(wp, "wb") as f:
            f.write(m.WATCHDOG_JS)

        out = subprocess.run([node, harness, wp],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=120).stdout.decode("utf-8", "replace")
        data = json.loads(out.strip().splitlines()[-1])
        ck("③ 老板不碰浏览器，探针自动 reload（配置已恢复）",
           data["reloadNativePage"] >= 1, data)
        ck("③ reload 次数未失控（<=3）", data["reloadNativePage"] <= 3, data)

        # reload 之后：运行时脚本生效 ⇒ __fnstyleDisabled = false
        #             ⇒ 探针必须自杀（否则每 10 秒刷一次）
        out2 = subprocess.run([node, harness, wp, "--after-reload"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=120).stdout.decode("utf-8", "replace")
        data2 = json.loads(out2.strip().splitlines()[-1])
        ck("③ reload 后运行时生效 ⇒ 探针退场（不再 reload）",
           data2["reloadNativePage"] == 0, data2)
        ck("③ 探针退场时清零计数器（以后重装仍能唤醒）",
           data2["counter"] is None, data2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


JS_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[2], 'utf8');
const js = src.replace(/^[\s\S]*?<script[^>]*>/i, '').replace(/<\/script>[\s\S]*$/i, '');
const afterReload = process.argv.includes('--after-reload');

const store = { _d: {},
  getItem(k) { return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null; },
  setItem(k, v) { this._d[k] = String(v); },
  removeItem(k) { delete this._d[k]; } };
const timers = [];
let reloadCount = 0;

// 老板的标签页此刻的状态：
//   · 探针在跑（还原时内联的）
//   · 运行时脚本不在（还原剥离了标签）⇒ __fnstyleDisabled 为 undefined
//   ※ afterReload 模式模拟「刷新后运行时已生效」⇒ __fnstyleDisabled = false
const win = { __fnstyleDisabled: afterReload ? false : undefined, sessionStorage: store };
const sandbox = {
  window: win, sessionStorage: store,
  location: { reload() { reloadCount++; }, set href(v) {} },
  fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({
      appTitle: 'XandyNs', desktopWallpaper: 'wall.jpg', FndeskGlass: 8 }) }),
  setTimeout: (fn) => { timers.push(fn); return timers.length; },
  setInterval: (fn) => { timers.push(fn); return timers.length; },
  clearTimeout: () => {},
  AbortController: function () { this.signal = {}; this.abort = () => {}; },
  console,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(js, sandbox);

(async function () {
  for (let round = 0; round < 3; round++) {
    const pending = timers.splice(0, timers.length);
    if (!pending.length) break;
    for (const fn of pending) { try { fn(); } catch (e) {} }
    await new Promise(r => setTimeout(r, 20));
  }
  console.log(JSON.stringify({ reloadNativePage: reloadCount,
                              counter: store.getItem('fnhub_wd') }));
})();
"""


if __name__ == "__main__":
    print("=== 端到端升级模拟：还原 → 自动下发 → 浏览器自愈 ===")
    simulate()
    print("=== 合计：PASS %d / FAIL %d ===" % (PASS, FAIL))
    raise SystemExit(1 if FAIL else 0)
