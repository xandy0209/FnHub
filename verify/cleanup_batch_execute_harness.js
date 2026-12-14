/* 系统清理 —— v1.2.35「分批执行」的行为级测试桩
 *
 * 为什么要有这个：
 *   ① 老板报「清理失败：单次清理项过多」——实机扫描 1439 项，
 *      撞穿 v1.2.23 起的 500 项护栏 ⇒ v1.2.33 的「选择所有项目（全部）」
 *      **必然失败** ⇒ 这是新功能撞旧护栏，必须有回归护栏锁死分批行为。
 *   ② 分批有三条**极易写错**的语义，必须锁死：
 *      - 切批**按 kind 聚合**（同 kind 不跨批）——顺序切片会把同类拆两半
 *      - **单批失败不中断**后续批次——最大化清理成功率
 *      - **无项丢失、无项重复**——切批的最基本正确性
 *   ③ 后端护栏从 500 改到 200 ⇒ 必须验证「每批都不超上限」。
 *
 * 做法：用最小 DOM 桩加载**真实的** app/ui/static/js/cleanup.js，
 *   用**可记录请求**的 fetch 桩驱动 executeInBatches()，
 *   逐项断言切批形状与结果汇总。
 *
 * 跑法：node verify/cleanup_batch_execute_harness.js [cleanup.js 路径]
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2] ||
  path.join(__dirname, '..', 'app', 'ui', 'static', 'js', 'cleanup.js');

const results = [];
function check(name, cond, extra) {
  results.push({ name: name, ok: !!cond, extra: extra === undefined ? '' : String(extra) });
}

/* ---------------- 最小 DOM 桩 ---------------- */
function makeEl(id) {
  return {
    id: id,
    textContent: '',
    innerHTML: '',
    hidden: false,
    disabled: false,
    checked: false,
    className: '',
    title: '',
    attrs: {},
    children: [],
    parentNode: null,
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      child.parentNode = this;
      return child;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; },
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; },
    classList: {
      _s: new Set(),
      add(c) { this._s.add(c); },
      remove(c) { this._s.delete(c); },
      toggle(c, on) {
        if (on === undefined) { if (this._s.has(c)) this._s.delete(c); else this._s.add(c); }
        else if (on) this._s.add(c); else this._s.delete(c);
      },
      contains(c) { return this._s.has(c); }
    },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; }
  };
}

const els = {};
['cleanupStatusLine', 'btnCleanupExec', 'btnCleanupReset', 'btnCleanupScan',
 'cleanupToolbar', 'cleanupTabs', 'cleanupList', 'cleanupBulk',
 'clBulkCount', 'clBulkCurrent', 'clBulkGlobal',
 'btnCleanupSelectCurrent', 'btnCleanupSelectCurrentSafe', 'btnCleanupSelectAll'
].forEach(id => { els[id] = makeEl(id); });

els.cleanupToolbar.appendChild(els.cleanupTabs);
els.cleanupToolbar.appendChild(els.clBulkGlobal);
els.cleanupBulk.appendChild(els.clBulkCount);
els.cleanupBulk.appendChild(els.clBulkCurrent);

const documentStub = {
  readyState: 'complete',
  querySelector(sel) {
    const id = String(sel).replace(/^#/, '');
    return els[id] || null;
  },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement() { return makeEl('tmp'); }
};

/* ---------------- ★ 可记录请求的 fetch 桩 ----------------
 * 记录每一次请求的 url / body，并按脚本化的规则返回结果。
 * ★ 必须提供 text()——api() 用 r.text() 再 JSON.parse（只给 json() 会假绿）。
 */
let fetchLog = [];
let responder = null;   // function(body) -> 返回对象

const sandbox = {
  console: console,
  setTimeout: function (fn, ms) {
    /* ★★ 必须 unref()：cleanup.js 的 api() 会为每次请求挂一个超时定时器
     *   （默认 20s，执行接口 300s），这些定时器**永不 clearTimeout**
     *   ⇒ 若不 unref，Node 事件循环会被 pending timer 挂住 ⇒
     *     断言全跑完了进程也不退出（探针会「假死」）。
     *
     * ★★ 关键：**不真的执行回调**（fn 里是 ctrl.abort()）。
     *   桩 fetch 立即 resolve，abort 既无必要又有风险
     *   （会把已 resolve 的请求标记成 timedOut ⇒ 误报「请求超时」）。
     *   ⇒ 只建一个 unref 的空定时器，让事件循环不被挂住即可。
     */
    const t = setTimeout(function () { /* noop：不 abort */ }, 1);
    if (t && typeof t.unref === 'function') t.unref();
    return t;
  },
  clearTimeout: clearTimeout,
  document: documentStub,
  window: null,
  fetch: function (url, opt) {
    let body = null;
    if (opt && opt.body !== undefined) {
      try { body = JSON.parse(opt.body); }
      catch (e) { body = opt.body; }
    }
    const rec = { url: String(url), body: body, items: (body && body.items) || [] };
    fetchLog.push(rec);
    const payload = responder ? responder(rec) : { success: true, done: 0, failed: 0, freed_bytes: 0, results: [] };
    const bodyText = JSON.stringify(payload);
    return Promise.resolve({
      ok: true, status: 200,
      text: function () { return Promise.resolve(bodyText); },
      json: function () { return Promise.resolve(payload); }
    });
  },
  AbortController: typeof AbortController !== 'undefined' ? AbortController : undefined
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

sandbox.FnHubToast = function () {};
sandbox.alert = function () {};
sandbox.prompt = function () { return ''; };
sandbox.confirm = function () { return true; };

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, { filename: jsPath });

const T = sandbox.window.FnHubCleanup && sandbox.window.FnHubCleanup._test;
if (!T) {
  console.error('[FAIL] cleanup.js 未暴露 window.FnHubCleanup._test');
  process.exit(1);
}

/* ---------------- 测试辅助 ---------------- */
function mkItems(spec) {
  /* spec: [{kind, n}] → 生成 n 个该 kind 的项 */
  const out = [];
  spec.forEach(s => {
    for (let i = 0; i < s.n; i++) {
      out.push({
        kind: s.kind,
        path: '/vol1/' + s.kind + '/' + i,
        label: s.kind + ' #' + i,
        risk: 'safe',
        default_checked: true,
        size: 1024
      });
    }
  });
  return out;
}

function toPayload(items) {
  return items.map(it => ({ kind: it.kind, path: it.path, arg: it.arg || '' }));
}

/* 默认响应器：把当批全部当作成功，每项 1024 字节 */
function okResponder(rec) {
  const n = rec.items.length;
  return {
    success: true, done: n, failed: 0, freed_bytes: n * 1024,
    results: rec.items.map(it => ({
      kind: it.kind, path: it.path, ok: true, message: '模拟成功', freed: 1024
    }))
  };
}

function runBatch(items, responderFn) {
  fetchLog = [];
  responder = responderFn || okResponder;
  return T.executeInBatches(toPayload(items), function () {});
}

/* ================= [1] 批上限常量 ================= */
check('[1] 批上限为 200（按最慢类型 × CGI 180s 反推）',
  T.batchLimit() === 200, T.batchLimit());
check('[1] 批上限不大于后端单次上限',
  T.batchLimit() <= 200, T.batchLimit());

/* ================= [2] 少量项 ⇒ 单批 ================= */
function t2() {
  const items = mkItems([{ kind: 'sys_tmp_old', n: 37 }]);
  return runBatch(items).then(agg => {
    check('[2] 37 项 ⇒ 只发 1 个请求', fetchLog.length === 1, fetchLog.length);
    check('[2] 单批携带全部 37 项', fetchLog[0].items.length === 37, fetchLog[0].items.length);
    check('[2] 汇总 done = 37', agg.done === 37, agg.done);
    check('[2] 汇总 failed = 0', agg.failed === 0, agg.failed);
    check('[2] 汇总回收 = 37×1024', agg.freed_bytes === 37 * 1024, agg.freed_bytes);
  });
}

/* ================= [3] 超上限 ⇒ 多批，每批 ≤ 上限 ================= */
function t3() {
  const items = mkItems([
    { kind: 'sys_tmp_old', n: 600 },
    { kind: 'docker_logs', n: 500 }
  ]);
  return runBatch(items).then(agg => {
    check('[3] 1100 项 ⇒ 发多批', fetchLog.length >= 2, fetchLog.length);
    check('[3] ★ 每批都不超上限 200',
      fetchLog.every(r => r.items.length <= 200),
      fetchLog.map(r => r.items.length).join(','));
    const sent = fetchLog.reduce((a, r) => a + r.items.length, 0);
    check('[3] ★ 总项数无丢失', sent === 1100, sent);
    check('[3] ★ 无项重复（路径集合大小 = 1100）',
      new Set(fetchLog.flatMap(r => r.items.map(i => i.path))).size === 1100);
    check('[3] 汇总 done = 1100', agg.done === 1100, agg.done);
    check('[3] 汇总回收 = 1100×1024', agg.freed_bytes === 1100 * 1024, agg.freed_bytes);
  });
}

/* ================= [4] ★ 同 kind 不跨批（按 kind 聚合） ================= */
function t4() {
  const items = mkItems([
    { kind: 'sys_tmp_old', n: 150 },
    { kind: 'docker_logs', n: 150 },
    { kind: 'sys_log_old', n: 150 }
  ]);
  return runBatch(items).then(() => {
    const kindsPerBatch = fetchLog.map(r => Array.from(new Set(r.items.map(i => i.kind))));
    check('[4] ★ 每批只含 1 种 kind（同 kind 不跨批）',
      kindsPerBatch.every(ks => ks.length === 1),
      JSON.stringify(kindsPerBatch));
    check('[4] 分成 3 批（3 个 kind 各一批）', fetchLog.length === 3, fetchLog.length);
  });
}

/* ================= [5] ★ 单批失败不中断后续批次 ================= */
function t5() {
  const items = mkItems([
    { kind: 'sys_tmp_old', n: 200 },
    { kind: 'docker_logs', n: 200 },
    { kind: 'sys_log_old', n: 200 }
  ]);
  /* 第 1 批返回失败（模拟后端报错），其余成功 */
  let callNo = 0;
  const resp = function (rec) {
    callNo++;
    if (callNo === 1) {
      return { success: false, error: '单次清理项过多' };
    }
    return okResponder(rec);
  };
  return runBatch(items, resp).then(agg => {
    check('[5] ★ 失败后仍发出后续批次', fetchLog.length === 3, fetchLog.length);
    check('[5] ★ 失败批的项计入 failed', agg.failed === 200, agg.failed);
    check('[5] ★ 后续批成功计入 done', agg.done === 400, agg.done);
    check('[5] ★ 记录了批次错误', agg.batchErrors.length === 1, JSON.stringify(agg.batchErrors));
    check('[5] ★ 批次错误带批次序号', agg.batchErrors[0].batch === 1, JSON.stringify(agg.batchErrors[0]));
  });
}

/* ================= [6] ★ 各批不写历史（由前端汇总后写一条） ================= */
function t6() {
  const items = mkItems([{ kind: 'sys_tmp_old', n: 450 }]);
  return runBatch(items).then(() => {
    check('[6] ★ 每批都带 no_history=true（各批不写历史）',
      fetchLog.every(r => r.body && r.body.no_history === true),
      JSON.stringify(fetchLog.map(r => r.body && r.body.no_history)));
    check('[6] 各批都发到 execute 接口',
      fetchLog.every(r => r.url.indexOf('cleanup/execute') >= 0),
      fetchLog.map(r => r.url).join(','));
  });
}

/* ================= [7] 切批函数本身的纯逻辑 ================= */
function t7() {
  const list = [];
  for (let i = 0; i < 500; i++) list.push({ kind: 'k1', path: 'p' + i });
  for (let i = 0; i < 500; i++) list.push({ kind: 'k2', path: 'q' + i });
  const batches = T.chunkByKind(list, 200);
  check('[7] chunkByKind 1000 项 ⇒ 6 批', batches.length === 6, batches.length);
  check('[7] chunkByKind 每批 ≤ 200', batches.every(b => b.length <= 200),
    batches.map(b => b.length).join(','));
  check('[7] chunkByKind 总数守恒',
    batches.reduce((a, b) => a + b.length, 0) === 1000);
  check('[7] chunkByKind 无重复',
    new Set(batches.flat().map(x => x.path)).size === 1000);
  check('[7] chunkByKind 同 kind 不跨批',
    batches.every(b => new Set(b.map(x => x.kind)).size === 1));
  const empty = T.chunkByKind([], 200);
  check('[7] chunkByKind 空输入 ⇒ 空数组', Array.isArray(empty) && empty.length === 0);
}

/* ================= [8] 进度回调被调用 ================= */
function t8() {
  const items = mkItems([{ kind: 'sys_tmp_old', n: 450 }]);
  fetchLog = [];
  responder = okResponder;
  const seen = [];
  return T.executeInBatches(toPayload(items), function (no, total, cnt) {
    seen.push({ no: no, total: total, cnt: cnt });
  }).then(() => {
    check('[8] 进度回调按批调用', seen.length === fetchLog.length,
      'seen=' + seen.length + ' fetchLog=' + fetchLog.length);
    check('[8] 进度回调带总批数', seen.every(s => s.total === fetchLog.length),
      JSON.stringify(seen));
    check('[8] 进度回调批号递增', seen.every((s, i) => s.no === i + 1),
      JSON.stringify(seen.map(s => s.no)));
  });
}

/* ================= [9] 全部批次失败 ⇒ 仍正常返回（不抛异常） ================= */
function t9() {
  const items = mkItems([{ kind: 'sys_tmp_old', n: 400 }]);
  fetchLog = [];
  responder = function () { return { success: false, error: '模拟全失败' }; };
  return T.executeInBatches(toPayload(items), function () {}).then(agg => {
    check('[9] 全批次失败 ⇒ done=0', agg.done === 0, agg.done);
    check('[9] 全批次失败 ⇒ failed=总数', agg.failed === 400, agg.failed);
    check('[9] 全批次失败 ⇒ 不抛异常（Promise resolve）', !!agg);
  });
}

/* ================= 串行执行全部用例 ================= */
t2()
  .then(t3)
  .then(t4)
  .then(t5)
  .then(t6)
  .then(t7)
  .then(t8)
  .then(t9)
  .then(() => {
  /* ================= 输出 ================= */
  const pass = results.filter(r => r.ok).length;
  const fail = results.filter(r => !r.ok);
  console.log('');
  results.forEach(r => {
    console.log((r.ok ? '  ✓ ' : '  ✗ ') + r.name +
      (r.ok ? '' : ('   ← ' + r.extra)));
  });
  console.log('\n============================================================');
  /* ⚠️ 用**字符串拼接**而非 %d：Node 的 console.log 格式串里，
   *   `%d` 后面紧跟中文全角字符时会被 util.format 解析成 NaN。 */
  console.log('分批执行 harness：通过 ' + pass + ' / 失败 ' + fail.length);
  if (fail.length) {
    console.log('失败项：');
    fail.forEach(r => console.log('  - ' + r.name + '  ' + r.extra));
    process.exit(1);
  }
  console.log('全部通过 ✅');
}).catch(e => {
  console.error('[ERROR] harness 抛异常：', e);
  process.exit(1);
});
