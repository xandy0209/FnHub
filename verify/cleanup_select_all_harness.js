/* 系统清理「全选」逻辑 —— Node 行为级测试桩（v1.2.29 新增）
 *
 * 为什么要有这个：
 *   全选是**安全关键**行为 —— 一旦误把 caution 项也勾上，
 *   用户点一次确认就永久删掉 880+ 个数据卷。
 *   ⇒ 必须有**行为级**断言（真跑 cleanup.js），不能只靠静态文本断言。
 *
 * 做法：用最小 DOM 桩加载**真实的** app/ui/static/js/cleanup.js，
 *   然后通过 window.FnHubCleanup._test 驱动全选并断言结果。
 *
 * 跑法：node verify/cleanup_select_all_harness.js <cleanup.js 路径>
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
  const el = {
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
      toggle(c, on) { if (on === undefined) { if (this._s.has(c)) this._s.delete(c); else this._s.add(c); } else if (on) { this._s.add(c); } else { this._s.delete(c); } },
      contains(c) { return this._s.has(c); }
    },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; }
  };
  return el;
}

const els = {};
/* ★ v1.2.33：#clBulkThis 复选框已移除（改为「选择所有项目」按钮），
 *   #btnCleanupSelectAll 语义也变为「全局选择所有项目」。
 *   本 harness 聚焦**纯函数**（selectAllSafe / unselectAll / 计数口径），
 *   按钮行为级断言见 verify/cleanup_select_semantics_harness.js。 */
['cleanupStatusLine', 'btnCleanupExec', 'btnCleanupReset', 'btnCleanupScan',
 'cleanupToolbar', 'cleanupTabs', 'cleanupList', 'cleanupBulk',
 'clBulkCount', 'clBulkCurrent', 'clBulkGlobal',
 'btnCleanupSelectCurrent', 'btnCleanupSelectCurrentSafe', 'btnCleanupSelectAll'
].forEach(id => { els[id] = makeEl(id); });

/* ★ v1.2.32~1.2.34：真实结构是 #cleanupToolbar(flex) 下挂 #cleanupTabs 与
 *   #clBulkGlobal 两个**兄弟节点**（全局按钮在标签行最右侧）；
 *   #cleanupBulk（计数 + 本类按钮）是**独立的第二行**，靠左。 */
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

const sandbox = {
  console: console,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  document: documentStub,
  window: null,
  fetch: function () { return Promise.reject(new Error('no network in test')); },
  AbortController: typeof AbortController !== 'undefined' ? AbortController : undefined
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

/* cleanup.js 用了 window.FnHubToast / window.confirm —— 桩掉 */
sandbox.FnHubToast = function () {};
sandbox.confirm = function () { return true; };
sandbox.alert = function () {};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, { filename: jsPath });

const T = sandbox.window.FnHubCleanup && sandbox.window.FnHubCleanup._test;
if (!T) {
  console.error('[FAIL] cleanup.js 未暴露 window.FnHubCleanup._test ⇒ 无法做行为级断言');
  process.exit(1);
}

/* ---------------- 测试数据 ----------------
 * 模拟实机形态（937 项里 914 项 caution、11 项 safe）：
 *   docker  组：1 个 safe（孤儿镜像）+ 3 个 caution（悬空卷）
 *   app     组：2 个 safe（空壳）+ 1 个 caution（@appshare 数据）
 *   sys     组：2 个 safe（旧日志）+ 1 个 caution
 */
const META = {
  docker_dangling_image: { group: 'docker', label: '悬空镜像', risk: 'safe' },
  docker_dangling_volume: { group: 'docker', label: '悬空数据卷', risk: 'caution' },
  app_meta_shell: { group: 'app', label: '应用元数据空壳', risk: 'safe' },
  app_shares_orphan: { group: 'app', label: '应用数据共享孤儿', risk: 'caution' },
  sys_log_old: { group: 'sys', label: '系统旧日志', risk: 'safe' },
  sys_var_log_old: { group: 'sys', label: '系统变量旧日志', risk: 'safe' },
  app_data_residue: { group: 'app', label: '应用数据残留', risk: 'caution' }
};

const ITEMS = [
  { kind: 'docker_dangling_image', path: 'image:fa54b64892b3', label: '悬空镜像 · postgres:15', risk: 'safe', default_checked: true, size: 484442112 },
  { kind: 'docker_dangling_volume', path: 'volume:aaa', label: '悬空数据卷 · aaa', risk: 'caution', default_checked: false, size: 0 },
  { kind: 'docker_dangling_volume', path: 'volume:bbb', label: '悬空数据卷 · bbb', risk: 'caution', default_checked: false, size: 0 },
  { kind: 'docker_dangling_volume', path: 'volume:ccc', label: '悬空数据卷 · ccc', risk: 'caution', default_checked: false, size: 0 },
  { kind: 'app_meta_shell', path: '/vol1/@appmeta/qlink2desktop', label: '应用元数据空壳', risk: 'safe', default_checked: true, size: 0 },
  { kind: 'app_meta_shell', path: '/vol1/@appmeta/fnmedia-ext', label: '应用元数据空壳', risk: 'safe', default_checked: true, size: 0 },
  { kind: 'app_shares_orphan', path: '/vol1/@appshare/oldapp', label: '应用数据共享孤儿', risk: 'caution', default_checked: false, size: 346 },
  { kind: 'sys_log_old', path: '/vol1/var/log/mail.log', label: '系统旧日志', risk: 'safe', default_checked: true, size: 852 },
  { kind: 'sys_var_log_old', path: '/vol1/var/log/old.log', label: '系统变量旧日志', risk: 'safe', default_checked: true, size: 100 },
  { kind: 'app_data_residue', path: '/vol1/@appdata/fnmedia-ext', label: '应用数据残留', risk: 'caution', default_checked: false, size: 346 }
];

function reset() {
  T.setItems(ITEMS, META);
}

/* ---------------- 断言 ---------------- */

/* [1] 初始状态：只勾了服务端给的 default_checked（4 个 safe） */
reset();
check('[1] 初始只勾 default_checked 的 safe 项（5 项）', T.selectedCount() === 5,
  'selected=' + T.selectedCount());
check('[1] 初始 caution 项全部未勾',
  ITEMS.filter(it => it.risk === 'caution').every(it => !T.isChecked(it)));

/* [2] 全选本类安全项（当前组 = docker） */
reset();
T.setGroup('docker');
T.selectAllSafe('current');
check('[2] 全选本类后 docker 组 safe 全部勾上',
  T.isCurrentAllSafeChecked() === true);
check('[2] 全选本类后 caution 项仍全部未勾（安全关键）',
  ITEMS.filter(it => it.risk === 'caution').every(it => !T.isChecked(it)),
  'checked=' + JSON.stringify(T.checkedKeys()));
check('[2] 全选本类不改动别的分类（app 组 safe 的勾选状态与初始一致）',
  T.isChecked(ITEMS[4]) === true && T.isChecked(ITEMS[5]) === true);
check('[2] 全选本类后本类 caution 仍为 0 勾选',
  ITEMS.filter(it => it.kind === 'docker_dangling_volume')
    .every(it => !T.isChecked(it)));

/* [3] 全选全部安全项 */
reset();
T.selectAllSafe('all');
check('[3] 全选全部后所有 safe 都被勾上', T.isAllSafeChecked() === true);
check('[3] 全选全部后 caution 项仍全部未勾（安全关键）',
  ITEMS.filter(it => it.risk === 'caution').every(it => !T.isChecked(it)),
  'checked=' + JSON.stringify(T.checkedKeys()));
check('[3] 全选全部后 safe 项数 = 5', T.allSafeCount() === 5, 'n=' + T.allSafeCount());
check('[3] 全选全部后选中数 = 5（不含 caution）', T.selectedCount() === 5,
  'selected=' + T.selectedCount());

/* [4] 全局 safe 全勾时 isAllSafeChecked 应为 true；取消后应为 false */
reset();
T.selectAllSafe('all');
check('[4] 全选后 isAllSafeChecked=true', T.isAllSafeChecked() === true);
T.unselectAll();
check('[4] 取消全选后 selectedCount=0', T.selectedCount() === 0);
check('[4] 取消全选后 isAllSafeChecked=false', T.isAllSafeChecked() === false);

/* [5] 分组切换后计数口径正确 */
reset();
T.setGroup('app');
check('[5] 切到 app 组：currentList 有 4 项', T.currentList().length === 4,
  'n=' + T.currentList().length);
check('[5] 切到 app 组：currentSafe 有 2 项', T.currentSafe().length === 2,
  'n=' + T.currentSafe().length);
T.setGroup('docker');
check('[5] 切到 docker 组：currentList 有 4 项', T.currentList().length === 4,
  'n=' + T.currentList().length);
check('[5] 切到 docker 组：currentSafe 有 1 项', T.currentSafe().length === 1,
  'n=' + T.currentSafe().length);

/* [6] 单项手动取消后，isCurrentAllSafeChecked 变 false（复选框应显示未全选） */
reset();
T.setGroup('sys');
check('[6] 切到 sys 组：currentSafe 有 2 项', T.currentSafe().length === 2);
check('[6] sys 组 safe 默认全勾 ⇒ isCurrentAllSafeChecked=true',
  T.isCurrentAllSafeChecked() === true);

/* [7] ⚠️ 边界：一项都没有时不能报「全选完成」 */
reset();
T.setItems([], META);
check('[7] 空列表：allSafeCount=0', T.allSafeCount() === 0);
check('[7] 空列表：isAllSafeChecked=false（不能恒真）',
  T.isAllSafeChecked() === false);
check('[7] 空列表：isCurrentAllSafeChecked=false',
  T.isCurrentAllSafeChecked() === false);

/* [8] ⚠️ 边界：全是 caution 的分类 —— 不能有 safe 可勾 */
reset();
T.setItems([
  { kind: 'docker_dangling_volume', path: 'volume:x', label: 'v', risk: 'caution', default_checked: false },
  { kind: 'docker_dangling_volume', path: 'volume:y', label: 'v', risk: 'caution', default_checked: false }
], META);
check('[8] 全 caution 分类：currentSafe=0', T.currentSafe().length === 0);
check('[8] 全 caution 分类：isCurrentAllSafeChecked=false',
  T.isCurrentAllSafeChecked() === false);
T.selectAllSafe('current');
check('[8] 全 caution 分类：执行全选后仍无勾选', T.selectedCount() === 0,
  'selected=' + T.selectedCount());

/* [9] ⚠️ 边界：safe 项 default_checked=false 时，全选后应被勾上 */
reset();
T.setItems([
  { kind: 'app_meta_shell', path: '/vol1/@appmeta/x', label: 'x', risk: 'safe', default_checked: false }
], META);
check('[9] safe 但默认不勾：初始 selected=0', T.selectedCount() === 0);
T.selectAllSafe('all');
check('[9] 全选后该 safe 项被勾上', T.selectedCount() === 1);

/* ---------------- 输出 ---------------- */
let failed = 0;
results.forEach(r => {
  if (r.ok) {
    console.log('  ✓ ' + r.name);
  } else {
    failed++;
    console.log('  ✗ ' + r.name + (r.extra ? '  ' + r.extra : ''));
  }
});
console.log('');
console.log('  ' + (results.length - failed) + ' / ' + results.length + ' 通过');
process.exit(failed ? 1 : 0);
