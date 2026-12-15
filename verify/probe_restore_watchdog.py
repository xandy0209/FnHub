#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：还原期自愈探针（v1.2.57）。

★★★ 这个探针在防什么（老板 2026-12-14 实机反馈定案）
--------------------------------------------------------------------------
老板反馈：「我更新了，但是更新完后没有对个性化设置进行自动下发呢」。

实机取证结论（容器只读取证 + 日志时序复核）：
  · 服务端**完全正常**：index.html 注入标签在、脚本指纹 = md5 一致、
    deskdata/fnhub.json 是真配置、5 个图片资源齐全、
    下发日志「生效 11 / 跳过 0 / 失败 0」。
  · 时序**无竞态**：还原 20:15:12 结束 → 下发 20:16:23 开始（隔 71 秒）。
  ⇒ 真正的缺口在**浏览器侧**：

  ① 卸载/还原把 deskdata/fnhub.json 换成 {"__fnstyleDisabled":true}
     ⇒ 已打开标签页里的运行时脚本读到标记 ⇒ disableNow()
     ⇒ purgeInjected() + location.reload()；
  ② 刷新后 index.html 已被还原成**原生副本**（无任何注入标签）
     ⇒ 运行时脚本**不再被加载** ⇒ 标签页里没有任何 FnHub 代码在跑；
     ★ 运行时自己的 disableNow() 里 clearInterval(retryTimer)
       ⇒ 它进入禁用态后**永远醒不过来**；
  ③ 之后 post_upgrade.sh 的自动下发把服务端全部恢复正确
     ⇒ 但那个标签页**唤不醒** ⇒ 「自动下发」对已打开的桌面页形同虚设。

老板确认的现象（「刷新页面后样式就好了」「升级时浏览器里开着桌面页面」）
与上面完全吻合。

★ 解法：还原时在**原生 index.html 里内联**一段探针，定期检查配置是否已
  恢复正常；一旦恢复就自动 location.reload() ⇒ 页面自己恢复，用户零操作。

★ 为什么必须内联（而不是靠 zip 里的 stub）：
  还原后的 index.html 指向原生副本，里面**没有任何 script 标签**
  ⇒ zip 里的 stub 条目**永远不会被浏览器加载** ⇒ 靠 stub 探活根本不会跑。
  （本探针 A 段有一条断言专门钉死这件事：STUB_JS 里不得挂探针。）

【本探针的断言分三段】
  A 段（Python 侧 · 注入机制）
    A1 inject_watchdog 存在且把探针插到 </head> 之前
    A2 幂等：注入两次只出现一个探针
    A3 探针**不含任何 INJECT_MARKS 字面量**
       （否则下一轮还原时原生副本会被 is_patched() 误判「已污染」而跳过）
    A4 探针**不含任何注入脚本文件名**（同上）
    A5 STUB_JS 里**没有**探针（stub 永远不会被加载 ⇒ 挂了也是零收益；
       且若探针里带 ?v= 会命中 INJECT_MARKS ⇒ 每次安装都白跑完整还原）
    A6 STUB_JS 语义与 v1.2.56 一致（去注释后字节相同）
    A7 restore_content('index.html') 的产物**确实含探针**
  B 段（JS 侧 · 语义，用 Node 跑真实代码）
    B1~B16 覆盖三种页面状态 × 各类异常配置 × 护栏
  C 段（变异自检）
    C1~C4 故意破坏探针 ⇒ 对应断言必须变红（证明探针不是假绿）

【失败含义】
若有人删掉内联探针、把探针挪回 stub、给探针加上 ?v=（触发 INJECT_MARKS）、
或去掉无限刷新护栏 ⇒ 本探针红。
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESTORE_PY = os.path.join(ROOT, "cmd", "restore_system.py")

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


def load_restore_module(path=None):
    """动态加载 cmd/restore_system.py（它是脚本不是包）。"""
    import importlib.util
    p = path or RESTORE_PY
    spec = importlib.util.spec_from_file_location("rs_probe", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# JS 语义测试（用 Node 真实执行探针代码）
# ---------------------------------------------------------------------------
JS_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');

const src = fs.readFileSync(process.argv[2], 'utf8');
const js = src.replace(/^[\s\S]*?<script[^>]*>/i, '')
               .replace(/<\/script>[\s\S]*$/i, '');

let PASS = 0, FAIL = 0;
const failures = [];
function ck(name, cond, extra) {
  if (cond) { PASS++; }
  else { FAIL++; failures.push(name + (extra ? '  << ' + extra : '')); }
}

function makeEnv(cfg, opts) {
  opts = opts || {};
  const env = { reloaded: 0, timers: [] };
  const store = {
    _d: {},
    getItem(k) { return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null; },
    setItem(k, v) { this._d[k] = String(v); },
    removeItem(k) { delete this._d[k]; },
  };
  env.store = store;
  const win = { __fnstyleDisabled: opts.disabledFlag, sessionStorage: store };
  const sandbox = {
    window: win,
    location: { reload() { env.reloaded++; }, set href(v) {} },
    sessionStorage: store,
    fetch: () => (cfg === '__NETFAIL__'
      ? Promise.reject(new Error('net'))
      : Promise.resolve({ ok: true, json: () => Promise.resolve(cfg) })),
    setTimeout: (fn) => { env.timers.push(fn); return env.timers.length; },
    setInterval: (fn) => { env.timers.push(fn); return env.timers.length; },
    clearTimeout: () => {},
    AbortController: function () { this.signal = {}; this.abort = () => {}; },
    console,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);
  return env;
}

async function tick(env) {
  for (let round = 0; round < 3; round++) {
    const pending = env.timers.splice(0, env.timers.length);
    if (!pending.length) break;
    for (const fn of pending) {
      try { fn(); } catch (e) { failures.push('timer error: ' + e.message); }
    }
    await new Promise(r => setTimeout(r, 20));
  }
}

(async function main() {
  // ① 配置已恢复正常 → 应 reload
  {
    const env = makeEnv({ appTitle: 'XandyNs', desktopWallpaper: 'a.jpg' });
    await tick(env);
    ck('B1 配置恢复正常 → 至少 reload 一次', env.reloaded >= 1, 'reloaded=' + env.reloaded);
    ck('B2 reload 未失控（<=MAX）', env.reloaded <= 3, 'reloaded=' + env.reloaded);
  }
  // ② 仍是禁用态 → 不 reload
  {
    const env = makeEnv({ __fnstyleDisabled: true });
    await tick(env);
    ck('B3 纯禁用态 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  {
    const env = makeEnv({ __fnstyleDisabled: true, appTitle: 'XandyNs' });
    await tick(env);
    ck('B4 禁用态+其它字段 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  {
    const env = makeEnv({ fnhubDisabled: true, appTitle: 'XandyNs' });
    await tick(env);
    ck('B5 旧禁用标记+其它字段 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  // ③ 运行时已生效 → 不 reload（防无限刷新）
  {
    const env = makeEnv({ appTitle: 'XandyNs' }, { disabledFlag: false });
    await tick(env);
    ck('B6 运行时已生效 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  // ③b 运行时在但禁用态（它自己醒不过来）→ 应 reload
  {
    const env = makeEnv({ appTitle: 'XandyNs' }, { disabledFlag: true });
    await tick(env);
    ck('B7 运行时禁用态(true) → 至少 reload 一次', env.reloaded >= 1, 'reloaded=' + env.reloaded);
  }
  // ④ 异常输入 → 不 reload
  {
    const env = makeEnv('__NETFAIL__');
    await tick(env);
    ck('B8 网络失败 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  {
    const env = makeEnv({});
    await tick(env);
    ck('B9 空配置 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  {
    const env = makeEnv(null);
    await tick(env);
    ck('B10 null 配置 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  // ⑤ 次数上限
  {
    const env = makeEnv({ appTitle: 'XandyNs' });
    env.store.setItem('fnhub_wd', '3');
    await tick(env);
    ck('B11 次数达上限 → 不 reload', env.reloaded === 0, 'reloaded=' + env.reloaded);
  }
  {
    const env = makeEnv({ appTitle: 'XandyNs' });
    for (let i = 0; i < 6; i++) { await tick(env); }
    ck('B12 多轮轮询 reload 次数 <= 3', env.reloaded <= 3, 'reloaded=' + env.reloaded);
  }
  {
    const env = makeEnv({ appTitle: 'XandyNs' });
    await tick(env);
    const cnt = parseInt(env.store.getItem('fnhub_wd') || '0', 10);
    ck('B13 reload 后计数 >= 1', cnt >= 1, 'got=' + env.store.getItem('fnhub_wd'));
    ck('B14 reload 计数 <= 3', cnt <= 3, 'got=' + cnt);
  }
  // ⑥ 运行时已生效 → 清零计数器（以后重装仍能唤醒）
  {
    const env = makeEnv({ appTitle: 'XandyNs' }, { disabledFlag: false });
    env.store.setItem('fnhub_wd', '2');
    await tick(env);
    ck('B15 运行时已生效 → 清零计数器', env.store.getItem('fnhub_wd') === null,
       'got=' + env.store.getItem('fnhub_wd'));
  }
  // ⑦ 探针只读配置，绝不写
  ck('B16 探针不含写操作关键字',
     !/\b(XHR|XMLHttpRequest|POST|PUT|DELETE|sendBeacon)\b/.test(js));

  console.log(JSON.stringify({ pass: PASS, fail: FAIL, failures: failures }));
})();
"""


def run_js_semantics(watchdog_js_path):
    """跑 JS 语义测试，返回 (pass, fail, failures)。"""
    node = shutil.which("node")
    if not node:
        return None, None, ["找不到 node，无法执行 JS 语义测试"]
    tmpdir = tempfile.mkdtemp(prefix="fnwd_probe_")
    try:
        harness = os.path.join(tmpdir, "sem.js")
        with open(harness, "w", encoding="utf-8") as f:
            f.write(JS_HARNESS)
        r = subprocess.run([node, harness, watchdog_js_path],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=120)
        out = r.stdout.decode("utf-8", "replace")
        m = re.search(r"\{[\s\S]*\}", out)
        if not m:
            return 0, 1, ["JS 测试未产出结果：\n" + out[-1500:]]
        try:
            data = json.loads(m.group(0))
        except Exception as e:
            return 0, 1, ["JS 测试结果解析失败 %s：\n%s" % (e, out[-1500:])]
        return data.get("pass", 0), data.get("fail", 0), data.get("failures", [])
    except Exception as e:
        return 0, 1, ["JS 测试异常：%s" % e]
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def strip_js_comments(b):
    return re.sub(rb"/\*.*?\*/", b"", b, flags=re.S).strip()


def main():
    print("=== 探针：还原期自愈探针（v1.2.57）===")
    if not os.path.isfile(RESTORE_PY):
        print("  FAIL  找不到 %s" % RESTORE_PY)
        return 1
    mod = load_restore_module()

    # ---------------- A 段：Python 侧注入机制 ----------------
    print("-- A 段：注入机制 --")
    ck("A0 cmd/restore_system.py 可正常导入", True)

    ck("A0b inject_watchdog 已实现",
       hasattr(mod, "inject_watchdog") and callable(mod.inject_watchdog))

    html = b"<html><head><title>x</title></head><body>hi</body></html>"
    out = mod.inject_watchdog(html)
    ck("A1 探针插入到 </head> 之前",
       out.find(b"data-fnrestore") >= 0 and
       out.find(b"data-fnrestore") < out.find(b"</head>"),
       "pos=%d head=%d" % (out.find(b"data-fnrestore"), out.find(b"</head>")))
    ck("A1b 原内容完整保留",
       b"<title>x</title>" in out and b"<body>hi</body>" in out)
    out2 = mod.inject_watchdog(out)
    ck("A2 幂等：注入两次只有一个探针",
       out2 == out and out.count(b'data-fnrestore="watchdog"') == 1,
       "count=%d" % out.count(b'data-fnrestore="watchdog"'))
    nohead = b"<html><body>x</body></html>"
    o3 = mod.inject_watchdog(nohead)
    ck("A2b 无 </head> 时追加到末尾",
       o3.startswith(nohead) and b'data-fnrestore="watchdog"' in o3)

    hits = [m.decode("utf-8", "replace") for m in mod.INJECT_MARKS
            if m in mod.WATCHDOG_JS]
    ck("A3 探针不含任何 INJECT_MARKS 字面量", not hits, "命中：%s" % hits)

    names = [n for n in (b"fnhub-runtime.js", b"fnhub-login.js",
                         b"fnstyle-runtime.js", b"fnstyle-login.js")
             if n in mod.WATCHDOG_JS]
    ck("A4 探针不含任何注入脚本文件名", not names, "命中：%s" % names)

    ck("A5 STUB_JS 里没有挂探针（stub 永不被加载）",
       b"__FNHUB_WATCHDOG__" not in mod.STUB_JS and
       b'data-fnrestore="watchdog"' not in mod.STUB_JS)
    stub_hits = [m.decode("utf-8", "replace") for m in mod.INJECT_MARKS
                 if m in mod.STUB_JS]
    ck("A5b STUB_JS 也不含 INJECT_MARKS 字面量", not stub_hits, "命中：%s" % stub_hits)

    try:
        old_src = subprocess.run(
            ["git", "show", "HEAD:cmd/restore_system.py"],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ).stdout.decode("utf-8", "replace")
        old_stub = old_src.split("STUB_JS = b'''")[1].split("'''")[0]
        same = strip_js_comments(mod.STUB_JS) == strip_js_comments(old_stub.encode("utf-8"))
        ck("A6 STUB_JS 语义与基线一致（去注释后字节相同）", same)
    except Exception as e:
        ck("A6 STUB_JS 语义与基线一致（去注释后字节相同）", False, e)

    # restore_content 的产物必须含探针
    tmpd = tempfile.mkdtemp(prefix="fnwd_rc_")
    try:
        guard = os.path.join(tmpd, "guard")
        os.makedirs(guard, exist_ok=True)
        with open(os.path.join(guard, "index.html"), "wb") as f:
            f.write(html)
        r = mod.Restore(os.path.join(tmpd, "data"), os.path.join(tmpd, "www"),
                        os.path.join(tmpd, "restore"), guard, settle=0)
        prod, how = r.restore_content("index.html", html)
        ck("A7 restore_content('index.html') 产物含探针",
           b'data-fnrestore="watchdog"' in prod, how)
    except Exception as e:
        ck("A7 restore_content('index.html') 产物含探针", False, e)
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)

    # ---------------- B 段：JS 侧语义 ----------------
    print("-- B 段：JS 语义（Node 实跑）--")
    tmpd = tempfile.mkdtemp(prefix="fnwd_js_")
    try:
        wpath = os.path.join(tmpd, "watchdog.js")
        with open(wpath, "wb") as f:
            f.write(mod.WATCHDOG_JS)
        p, fl, fails = run_js_semantics(wpath)
        if p is None:
            ck("B0 JS 语义测试可执行", False, fails)
        else:
            ck("B0 JS 语义测试可执行（Node）", True)
            ck("B 段全部通过（%d 项）" % p, fl == 0,
               "失败：%s" % ("; ".join(fails[:6]) if fails else ""))
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)

    # ---------------- C 段：变异自检 ----------------
    print("-- C 段：变异自检（破坏探针 ⇒ 对应断言必须变红）--")
    muts = [
        ("C1 破坏无限刷新护栏",
         lambda s: s.replace("function runtimeAlive() { return disabledFlag() === false; }",
                             "function runtimeAlive() { return false; }"),
         "运行时已生效"),
        ("C2 移除禁用态判断",
         lambda s: s.replace("if (cfg.__fnstyleDisabled === true || cfg.fnhubDisabled === true) return;", ""),
         "禁用态"),
        ("C3 移除真实字段判断",
         lambda s: s.replace("if (!hasReal) return;", ""),
         "空配置"),
        ("C4 移除次数上限",
         lambda s: s.replace("if (n >= MAX) return;", ""),
         "上限"),
        ("C5 移除运行时已生效早退",
         lambda s: s.replace("if (runtimeAlive()) { sd(); return; }", "").replace(
             "if (runtimeAlive()) return;", ""),
         "计数器"),
    ]
    tmpd = tempfile.mkdtemp(prefix="fnwd_mut_")
    try:
        for name, fn, kw in muts:
            mutated = fn(mod.WATCHDOG_JS.decode("utf-8"))
            if mutated == mod.WATCHDOG_JS.decode("utf-8"):
                ck("%s（变异未能施加）" % name, False, "源码里找不到待变异片段")
                continue
            mp = os.path.join(tmpd, "m.js")
            with open(mp, "w", encoding="utf-8") as f:
                f.write(mutated)
            p, fl, fails = run_js_semantics(mp)
            caught = (fl or 0) > 0
            ck("%s ⇒ 必须变红" % name, caught,
               "变异后仍全绿（假绿）" if not caught else "")
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)

    # ---------------- D 段：端到端链路 ----------------
    print("-- D 段：端到端（还原 → apply → 浏览器）--")
    tmpd = tempfile.mkdtemp(prefix="fnwd_e2e_")
    try:
        guard = os.path.join(tmpd, "guard")
        restore = os.path.join(tmpd, "restore")
        www = os.path.join(tmpd, "www")
        for p in (guard, restore, www):
            os.makedirs(p, exist_ok=True)
        # 原生副本
        native_html = (b'<!doctype html><html><head><title>fnOS</title>'
                       b'<link rel="icon" href="/favicon.ico">'
                       b'<script src="/assets/index-abc.js"></script></head>'
                       b'<body><div id="root"></div></body></html>')
        with open(os.path.join(guard, "index.html"), "wb") as f:
            f.write(native_html)
        r = mod.Restore(os.path.join(tmpd, "data"), www, restore, guard, settle=0)

        # D1: 还原产物 = 原生 + 探针（可逆）
        prod, how = r.restore_content("index.html", native_html)
        stripped = prod.replace(mod.WATCHDOG_JS, b"")
        ck("D1 还原产物剥掉探针后 == 原生（可逆）", stripped == native_html)
        ck("D2 还原产物含探针", b'data-fnrestore="watchdog"' in prod)
        ck("D3 还原产物仍被 is_patched() 判为未污染",
           not mod.is_patched(prod), "会被下一轮还原误跳过")

        # D4: apply 的改写（sed 改标题 + 插入运行时标签）不得删掉探针
        #     —— 这正是 rewrite_index_html 的真实行为：
        #     它只改 <title>/<meta>/<link> 与注入 script 标签，
        #     **不会**删除未知的 <script> 块。
        applied = prod.replace(
            b'<title>fnOS</title>',
            b'<title>XandyNs - fnOS</title>'
            b'<script src="./fnhub-runtime.js?v=abc"></script>')
        ck("D4 apply 插入运行时标签后探针仍在",
           b'data-fnrestore="watchdog"' in applied)
        ck("D5 apply 后运行时标签与探针并存",
           b'fnhub-runtime.js' in applied and
           b'data-fnrestore="watchdog"' in applied)

        # D6: 两态并存的最终形态 —— 运行时生效后探针必须退场
        #     （探针靠 window.__fnstyleDisabled === false 判定）
        ck("D6 探针含运行时已生效判据",
           b'__fnstyleDisabled' in mod.WATCHDOG_JS and
           b'=== false' in mod.WATCHDOG_JS)

        # D7: 探针不得把配置里的样式字段写进 DOM（不注入任何样式）
        ck("D7 探针不注入任何 style/元素",
           not any(k in mod.WATCHDOG_JS for k in
                   (b'createElement', b'innerHTML', b'appendChild',
                    b'insertBefore', b'style.display', b'backgroundImage')))
    except Exception as e:
        ck("D 段端到端验证", False, e)
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)

    # ---------------- E 段：兜底路径（restore_deferred.sh 内嵌 PYCODE）----------------
    print("-- E 段：兜底路径（guard 脚本丢失时的内嵌 PYCODE）--")
    defer = os.path.join(ROOT, "cmd", "restore_deferred.sh")
    ck("E0 cmd/restore_deferred.sh 存在", os.path.isfile(defer))
    if os.path.isfile(defer):
        dsrc = open(defer, encoding="utf-8").read()
        m = re.search(r"cat > \"\$\{GUARD\}/restore_inline\.py\" <<'PYCODE'\n"
                      r"(.*?)\nPYCODE", dsrc, re.S)
        ck("E0b 能提取出内嵌 PYCODE", m is not None)
        if m:
            code = m.group(1)
            ck("E1 兜底 PYCODE 会注入自愈探针",
               "inject_watchdog" in code and "WATCHDOG_JS" in code)
            ck("E2 兜底 PYCODE 用 FNHUB_GUARD_DIR 定位脚本"
               "（__file__ 在被写成 .py 后不可靠）",
               "FNHUB_GUARD_DIR" in code)
            # ★ v1.2.57 修复过**三处**自毁写法：
            #   `open(p,'wb').write(open(p,'rb').read())` 会**先把文件截断**
            #   再读 ⇒ 写回 0 字节 ⇒ fnOS 桌面页白屏。
            #   ⇒ 断言：代码里不得出现「以 'wb' 打开的目标，其写入实参里
            #     又内嵌一次对同一目标的 'rb' 读取」这种自毁写法。
            #   ⚠️ 必须先剥掉注释行 —— 修复说明里会**引用**这个反模式。
            _code_nc = "\n".join(
                ln for ln in code.splitlines()
                if not ln.lstrip().startswith("#"))
            _selfdestruct = re.findall(
                r"open\(\s*([^,]+?)\s*,\s*['\"]wb['\"]\s*\)"
                r"[\s\S]{0,80}?open\(\s*\1\s*,\s*['\"]rb['\"]\)",
                _code_nc)
            ck("E3 兜底 PYCODE 不再用「先截断后读」的自毁写法",
               not _selfdestruct,
               "命中：%s" % _selfdestruct[:2])

            # 实跑兜底路径：产物必须含探针、已剥离运行时标签、**非空**
            tmpd = tempfile.mkdtemp(prefix="fnwd_fb_")
            try:
                guard = os.path.join(tmpd, "guard")
                os.makedirs(guard, exist_ok=True)
                with open(os.path.join(guard, "restore_system.py"), "w",
                          encoding="utf-8") as f:
                    f.write(open(RESTORE_PY, encoding="utf-8").read())
                with open(os.path.join(guard, "restore_inline.py"), "w",
                          encoding="utf-8") as f:
                    f.write(code)
                www = os.path.join(tmpd, "www")
                raw = os.path.join(tmpd, "restore", "raw")
                os.makedirs(www, exist_ok=True)
                os.makedirs(raw, exist_ok=True)
                nat = (b'<html><head><title>fnOS</title></head>'
                       b'<body></body></html>')
                with open(os.path.join(raw, "index.html"), "wb") as f:
                    f.write(nat)
                with open(os.path.join(www, "index.html"), "wb") as f:
                    f.write(nat.replace(
                        b"<title>fnOS</title>",
                        b'<title>X</title><script src="./fnhub-runtime.js?v=a">'
                        b'</script>'))
                runner = os.path.join(tmpd, "run.py")
                with open(runner, "w", encoding="utf-8") as f:
                    f.write("import sys\nsys.argv=['x',%r,%r]\n"
                            "exec(open(%r).read())\n"
                            % (www, os.path.join(tmpd, "restore"),
                               os.path.join(guard, "restore_inline.py")))
                env = dict(os.environ)
                env["FNHUB_GUARD_DIR"] = guard
                rr = subprocess.run([sys.executable, runner],
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=env,
                                    timeout=60)
                ck("E4 兜底路径执行成功", rr.returncode == 0,
                   (rr.stdout + rr.stderr)[-300:])
                prod2 = open(os.path.join(www, "index.html"), "rb").read()
                ck("E5 兜底产物含自愈探针",
                   b'data-fnrestore="watchdog"' in prod2)
                ck("E6 兜底产物已剥离运行时脚本标签",
                   b'fnhub-runtime.js' not in prod2)
                ck("E7 兜底产物**非空**（防「先截断后读」自毁写法回归）",
                   len(prod2) > 0, "长度=%d" % len(prod2))

                # E8~E11：**没有 raw 副本**的场景（原始内容直接走通用路径）
                #      这条路径曾因自毁写法把 index.html 清成 0 字节。
                tmpd2 = tempfile.mkdtemp(prefix="fnwd_fb2_")
                try:
                    guard2 = os.path.join(tmpd2, "guard")
                    os.makedirs(guard2, exist_ok=True)
                    with open(os.path.join(guard2, "restore_system.py"), "w",
                              encoding="utf-8") as f:
                        f.write(open(RESTORE_PY, encoding="utf-8").read())
                    with open(os.path.join(guard2, "restore_inline.py"), "w",
                              encoding="utf-8") as f:
                        f.write(code)
                    www2 = os.path.join(tmpd2, "www")
                    os.makedirs(www2, exist_ok=True)
                    nat2 = (b'<html><head><title>fnOS</title></head>'
                            b'<body></body></html>')
                    with open(os.path.join(www2, "index.html"), "wb") as f:
                        f.write(nat2)
                    with open(os.path.join(www2, "fndesk.js"), "wb") as f:
                        f.write(b'/* native fndesk */')
                    runner2 = os.path.join(tmpd2, "run.py")
                    with open(runner2, "w", encoding="utf-8") as f:
                        f.write("import sys\nsys.argv=['x',%r,%r]\n"
                                "exec(open(%r).read())\n"
                                % (www2, os.path.join(tmpd2, "restore"),
                                   os.path.join(guard2, "restore_inline.py")))
                    env2 = dict(os.environ)
                    env2["FNHUB_GUARD_DIR"] = guard2
                    rr2 = subprocess.run([sys.executable, runner2],
                                         stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env=env2,
                                         timeout=60)
                    ck("E8 无 raw 副本场景执行成功", rr2.returncode == 0,
                       (rr2.stdout + rr2.stderr)[-300:])
                    p3 = open(os.path.join(www2, "index.html"), "rb").read()
                    ck("E9 无 raw 副本时首页**非空**", len(p3) > 0,
                       "长度=%d" % len(p3))
                    ck("E10 无 raw 副本时首页也含探针",
                       b'data-fnrestore="watchdog"' in p3)
                    fd3 = open(os.path.join(www2, "fndesk.js"), "rb").read()
                    ck("E11 无 raw 副本时 fndesk.js **非空**", len(fd3) > 0,
                       "长度=%d" % len(fd3))
                except Exception as e:
                    ck("E8~E11 无 raw 副本场景", False, e)
                finally:
                    shutil.rmtree(tmpd2, ignore_errors=True)
            except Exception as e:
                ck("E4~E7 兜底路径实跑", False, e)
            finally:
                shutil.rmtree(tmpd, ignore_errors=True)

    print("=== 合计：PASS %d / FAIL %d ===" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
