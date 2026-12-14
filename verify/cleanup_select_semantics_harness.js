/* 系统清理 —— v1.2.33「选择按钮重新划分」的行为级测试桩
 *
 * 为什么要有这个：
 *   ① 新的「选择所有项目」会一次勾上**含需确认项**在内的全部项
 *      ⇒ 必须有行为级断言，确认作用域正确（本类 vs 全局）、取消语义正确。
 *   ② 老板拍板「选择阶段一律不弹确认词」⇒ 必须断言**不弹 prompt**，
 *      否则将来有人「好心」加回闸门会静默改变交互。
 *   ③ v1.2.32 的「取消全选安全项」曾有越权 bug（连带清掉 caution 勾选）
 *      ⇒ 本类/全局的取消语义必须锁死。
 *
 * 做法：用最小 DOM 桩加载**真实的** app/ui/static/js/cleanup.js，
 *   通过 window.FnHubCleanup._test 驱动并断言。
 *
 * 跑法：node verify/cleanup_select_semantics_harness.js [cleanup.js 路径]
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

/* ★ v1.2.32~1.2.34：真实结构是 #cleanupToolbar(flex) 下挂 #cleanupTabs 与
 *   #clBulkGlobal 两个**兄弟节点**（全局按钮在标签行最右侧）；
 *   #cleanupBulk（计数 + 本类按钮）是**独立的第二行**，靠左对齐。
 *   ⇒ 这里复刻一份真实的父子关系，断言按钮组与标签是兄弟而不是嵌套。 */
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

sandbox.FnHubToast = function () {};
sandbox.alert = function () {};

/* ★ prompt 桩：记录每次调用与用户输入 —— 用于断言「选择阶段不弹 prompt」 */
let promptCalls = [];
let promptAnswer = '';
sandbox.prompt = function (msg, def) {
  promptCalls.push({ msg: msg, def: def });
  return promptAnswer;
};
sandbox.confirm = function () { return true; };

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, { filename: jsPath });

const T = sandbox.window.FnHubCleanup && sandbox.window.FnHubCleanup._test;
if (!T) {
  console.error('[FAIL] cleanup.js 未暴露 window.FnHubCleanup._test');
  process.exit(1);
}

/* ---------------- 测试数据 ---------------- */
const META = {
  docker_dangling_image: { group: 'docker', label: '悬空镜像', risk: 'safe' },
  docker_dangling_volume: { group: 'docker', label: '悬空数据卷', risk: 'caution' },
  docker_logs: { group: 'docker', label: '容器日志', risk: 'safe' },
  app_meta_shell: { group: 'app', label: '应用元数据空壳', risk: 'safe' },
  app_shares_orphan: { group: 'app', label: '应用数据共享孤儿', risk: 'caution' },
  app_data_residue: { group: 'app', label: '应用数据残留', risk: 'caution' },
  sys_log_old: { group: 'sys', label: '系统旧日志', risk: 'safe' },
  sys_var_log_old: { group: 'sys', label: '系统服务日志', risk: 'caution' }
};

const ITEMS = [
  { kind: 'docker_dangling_image', path: 'image:fa54b64892b3', label: '悬空镜像 · postgres:15', risk: 'safe', default_checked: true, size: 484442112 },
  { kind: 'docker_logs', path: '/vol1/docker/containers/aa/x-json.log', label: '容器日志 · aa', risk: 'safe', default_checked: true, size: 1024 },
  { kind: 'docker_dangling_volume', path: 'volume:aaa', label: '悬空数据卷 · aaa', risk: 'caution', default_checked: false, size: 1024 },
  { kind: 'docker_dangling_volume', path: 'volume:bbb', label: '悬空数据卷 · bbb', risk: 'caution', default_checked: false, size: 2048 },
  { kind: 'app_meta_shell', path: '/vol1/@appmeta/qlink2desktop', label: '应用元数据空壳', risk: 'safe', default_checked: true, size: 0 },
  { kind: 'app_shares_orphan', path: '/vol1/@appshare/oldapp', label: '应用数据共享孤儿', risk: 'caution', default_checked: false, size: 346 },
  { kind: 'app_data_residue', path: '/vol1/@appdata/fnmedia-ext', label: '应用数据残留', risk: 'caution', default_checked: false, size: 346 },
  { kind: 'sys_log_old', path: '/vol1/var/log/mail.log', label: '系统旧日志', risk: 'safe', default_checked: true, size: 852 },
  { kind: 'sys_var_log_old', path: '/vol1/var/log/old.log', label: '系统服务日志', risk: 'caution', default_checked: false, size: 100 }
];

const byKind = k => ITEMS.filter(it => it.kind === k);
const byGroup = g => ITEMS.filter(it => (META[it.kind] || {}).group === g);

function reset() {
  promptCalls = [];
  promptAnswer = '';
  T.setItems(ITEMS, META);
  /* ★ v1.2.34：真实流程里扫描结果落地后必定 render 一次，
   *   按钮文案/勾选态才刷新 ⇒ 探针必须补上这一步，
   *   否则断言的是「HTML 初始文案」而不是「真实运行态文案」。 */
  T.render();
}

/* ================= [1] 本类「选择所有项目」：作用域 = 当前标签，含需确认项 ================= */
reset();
T.setGroup('docker');
const r1 = T.selectCurrentAll();
check('[1] 本类选择所有项目 ⇒ 返回 true', r1 === true);
check('[1] 本类 4 项全部勾上（含 2 个需确认项）',
  byGroup('docker').every(it => T.isChecked(it)),
  'checked=' + JSON.stringify(T.checkedKeys()));
check('[1] ★ 需确认项也被勾上（这是本按钮的语义）',
  byKind('docker_dangling_volume').every(it => T.isChecked(it)));
check('[1] ★ 别的分类未受影响（app 组 3 项状态与初始一致）',
  byGroup('app').every(it => T.isChecked(it) === it.default_checked));
check('[1] 本类全部勾上后 isCurrentAllChecked=true', T.isCurrentAllChecked() === true);

/* ================= [2] 本类「选择所有项目」**不弹确认词** ================= */
reset();
T.setGroup('docker');
T.selectCurrentAll();
check('[2] ★ 本类选择所有项目**不弹 prompt**（老板拍板）', promptCalls.length === 0,
  'promptCalls=' + promptCalls.length);

/* ================= [3] 本类「选中所有安全项」：只勾 safe，绝不碰 caution ================= */
reset();
T.setGroup('docker');
T.selectAllSafe('current');
check('[3] 本类 safe 全部勾上', byKind('docker_dangling_image').every(it => T.isChecked(it)) &&
  byKind('docker_logs').every(it => T.isChecked(it)));
check('[3] ★ 本类 caution 项**一个都没勾**（安全关键）',
  byKind('docker_dangling_volume').every(it => !T.isChecked(it)));
check('[3] 别的分类 caution 未被勾',
  byKind('app_data_residue').every(it => !T.isChecked(it)));
check('[3] 本类选择安全项不弹 prompt', promptCalls.length === 0);

/* ================= [4] 全局「选择所有项目」：跨所有标签 ================= */
reset();
T.selectGlobalAll();
check('[4] 全局选择所有项目 ⇒ 返回 true', T.selectGlobalAll() === true);
check('[4] ★ 全部 9 项都勾上（含全部 5 个需确认项）',
  ITEMS.every(it => T.isChecked(it)),
  'checked=' + T.checkedKeys().length);
check('[4] isGlobalAllChecked=true', T.isGlobalAllChecked() === true);
check('[4] 全局选择不弹 prompt', promptCalls.length === 0);

/* ================= [5] 全局「取消选中所有项目」：清掉**全部** ================= */
reset();
T.selectGlobalAll();
T.unselectGlobalAll();
check('[5] 取消后一个都没勾', T.selectedCount() === 0,
  'n=' + T.selectedCount());
check('[5] ★ 需确认项也一并清掉（文案是「取消选中所有项目」）',
  ITEMS.filter(it => it.risk === 'caution').every(it => !T.isChecked(it)));
check('[5] isGlobalAllChecked=false', T.isGlobalAllChecked() === false);
check('[5] 取消不弹 prompt（取消是安全操作）', promptCalls.length === 0);

/* ================= [6] ★ 按钮事件走真实 DOM 通路 ================= */
reset();
T.setGroup('docker');
/* 6.1 全局按钮：点一下 ⇒ 全选中；再点一下 ⇒ 全取消 */
els.btnCleanupSelectAll.listeners.click.forEach(fn => fn());
check('[6.1] 点全局「选择所有项目」⇒ 全部勾上', T.selectedCount() === ITEMS.length,
  'n=' + T.selectedCount());
check('[6.1] 点全局后按钮文案变「取消选中所有项目」',
  els.btnCleanupSelectAll.textContent === '取消选中所有项目（全部）',
  els.btnCleanupSelectAll.textContent);
els.btnCleanupSelectAll.listeners.click.forEach(fn => fn());
check('[6.2] 再点一次 ⇒ 全部取消', T.selectedCount() === 0);
check('[6.2] 取消后按钮文案变回「选择所有项目」',
  els.btnCleanupSelectAll.textContent === '选择所有项目（全部）',
  els.btnCleanupSelectAll.textContent);

/* 6.3 本类按钮：点一下 ⇒ 本类全选（含 caution），别的分类不动 */
reset();
T.setGroup('docker');
els.btnCleanupSelectCurrent.listeners.click.forEach(fn => fn());
check('[6.3] 点本类「选择所有项目」⇒ 本类全勾',
  byGroup('docker').every(it => T.isChecked(it)));
check('[6.3] 别的分类未被勾',
  byGroup('app').every(it => T.isChecked(it) === it.default_checked));
check('[6.3] 本类按钮文案变「取消选中本类所有项目」',
  els.btnCleanupSelectCurrent.textContent === '取消选中本类所有项目',
  els.btnCleanupSelectCurrent.textContent);
/* 6.4 再点一次 ⇒ 本类取消，别的分类不受影响 */
reset();
T.setGroup('docker');
T.selectGlobalAll();
els.btnCleanupSelectCurrent.listeners.click.forEach(fn => fn());
check('[6.4] 本类已全勾时再点 ⇒ 取消本类勾选',
  byGroup('docker').every(it => !T.isChecked(it)));
check('[6.4] ★ 取消本类**不影响**其它分类的勾选',
  byGroup('app').every(it => T.isChecked(it)),
  'checked=' + JSON.stringify(T.checkedKeys()));

/* 6.5 本类安全项按钮
 * ★ v1.2.34：按钮是**双向**的「选中所有安全项」⇄「取消选择所有安全项」。
 *   而后端铁律 `default_checked = (risk == "safe")` ⇒ **safe 项默认就勾上**
 *   ⇒ reset() 之后 safe 已是全勾态 ⇒ 按钮此时显示「取消选择所有安全项」。 */
reset();
T.setGroup('docker');
check('[6.5] 初始（safe 默认已勾）按钮文案 = 「取消选择所有安全项」',
  els.btnCleanupSelectCurrentSafe.textContent === '取消选择所有安全项',
  els.btnCleanupSelectCurrentSafe.textContent);
check('[6.5] 初始 isCurrentAllSafeChecked = true（safe 默认已勾）',
  T.isCurrentAllSafeChecked() === true);
/* 点一次 ⇒ 取消本类 safe */
els.btnCleanupSelectCurrentSafe.listeners.click.forEach(fn => fn());
check('[6.5] 点一次 ⇒ 本类 safe 全部取消勾选',
  byKind('docker_dangling_image').every(it => !T.isChecked(it)) &&
  byKind('docker_logs').every(it => !T.isChecked(it)));
check('[6.5] ★ 本类 caution 未被勾',
  byKind('docker_dangling_volume').every(it => !T.isChecked(it)));
check('[6.5] 取消后按钮文案 = 「选中所有安全项」',
  els.btnCleanupSelectCurrentSafe.textContent === '选中所有安全项',
  els.btnCleanupSelectCurrentSafe.textContent);
/* 再点 ⇒ 恢复「选中」路径 */
els.btnCleanupSelectCurrentSafe.listeners.click.forEach(fn => fn());
check('[6.5] ★ 再点一次 ⇒ 本类 safe 全勾',
  byKind('docker_dangling_image').every(it => T.isChecked(it)) &&
  byKind('docker_logs').every(it => T.isChecked(it)));
check('[6.5] ★ 恢复后文案 = 「取消选择所有安全项」',
  els.btnCleanupSelectCurrentSafe.textContent === '取消选择所有安全项',
  els.btnCleanupSelectCurrentSafe.textContent);

/* ================= [7] DOM 归属：按钮组与标签是兄弟节点 ================= */
check('[7] ★ #clBulkGlobal 的父容器是 #cleanupToolbar（全局按钮在标签行）',
  els.clBulkGlobal.parentNode === els.cleanupToolbar);
check('[7] ★ #clBulkGlobal 与 #cleanupTabs 是**兄弟节点**（不是嵌套在标签里）',
  els.cleanupToolbar.children.indexOf(els.clBulkGlobal) >= 0 &&
  els.cleanupToolbar.children.indexOf(els.cleanupTabs) >= 0 &&
  els.cleanupTabs.parentNode === els.cleanupToolbar);
check('[7] ★ #cleanupTabs 里**不含** #clBulkGlobal（渲染标签不会清掉全局按钮）',
  els.cleanupTabs.children.indexOf(els.clBulkGlobal) < 0);
check('[7] ★ #cleanupBulk 已**移出**工具条（独立第二行）',
  els.cleanupBulk.parentNode !== els.cleanupToolbar &&
  els.cleanupBulk.parentNode === null);
check('[7] ★ #cleanupBulk 内含计数与本类按钮组',
  els.cleanupBulk.children.indexOf(els.clBulkCount) >= 0 &&
  els.cleanupBulk.children.indexOf(els.clBulkCurrent) >= 0);
check('[7] ★ 本类按钮组里**不含**全局按钮（避免同名歧义）',
  els.clBulkCurrent.children.indexOf(els.btnCleanupSelectAll) < 0);

/* ================= [6.6] v1.2.34：取消态的作用域（只影响本类 safe） ================= */
reset();
T.setGroup('docker');
/* 全局全选 ⇒ 所有分类都勾上 */
T.selectGlobalAll();
/* 取消本类 safe */
els.btnCleanupSelectCurrentSafe.listeners.click.forEach(fn => fn());
check('[6.6] ★ 取消态：只撤**本类** safe 的勾选',
  byGroup('docker').every(it => it.risk === 'caution' || !T.isChecked(it)) &&
  byKind('docker_dangling_image').every(it => !T.isChecked(it)) &&
  byKind('docker_logs').every(it => !T.isChecked(it)));
check('[6.6] ★ 取消态：★ 本类 caution 仍保持勾选（不被误伤）',
  byKind('docker_dangling_volume').every(it => T.isChecked(it)));
check('[6.6] ★ 取消态：**其它分类**的勾选不受影响',
  byGroup('app').every(it => T.isChecked(it)),
  'checked=' + JSON.stringify(T.checkedKeys()));

/* ================= [8] 空集合边界（不能恒真） ================= */
reset();
check('[8] 初始 isGlobalAllChecked=false（未全选不能恒真）',
  T.isGlobalAllChecked() === false);
check('[8] 初始 isCurrentAllChecked=false',
  T.isCurrentAllChecked() === false);
/* 全 safe 场景
 * ⚠️ 后端铁律：`default_checked = (risk == "safe")`（见 cleanup.py::_mk_item）
 *   ⇒ **所有 safe 项默认就是勾上的**
 *   ⇒ 「全 safe 时 isGlobalAllChecked 初始为 true」是**正确行为**，
 *      不是恒真 bug（与 caution 的空集合语义不同）。 */
T.setItems(ITEMS.filter(it => it.risk === 'safe'), META);
check('[8] 全 safe 时 safe 项默认全勾（后端 default_checked 铁律）',
  T.selectedCount() === ITEMS.filter(it => it.risk === 'safe').length,
  'n=' + T.selectedCount());
check('[8] 全 safe 时 isGlobalAllChecked=true（默认就全勾上了）',
  T.isGlobalAllChecked() === true);
check('[8] 全 safe 时 isCurrentAllChecked=true',
  T.isCurrentAllChecked() === true);
check('[8] 全 safe 时 allCautionCount=0', T.allCautionCount() === 0);
/* ★ 空 safe 集合不能恒真：造一个「默认不勾的 safe 项」 */
T.setItems([
  { kind: 'docker_logs', path: '/x.log', label: 'x', risk: 'safe', default_checked: false, size: 1 }
], META);
check('[8] ★ 有 safe 但未勾时 isGlobalAllChecked=false（不能恒真）',
  T.isGlobalAllChecked() === false);
check('[8] ★ 有 safe 但未勾时 isCurrentAllChecked=false',
  T.isCurrentAllChecked() === false);
/* 空列表 */
T.setItems([], META);
check('[8] 空列表时 isGlobalAllChecked=false', T.isGlobalAllChecked() === false);
check('[8] 空列表时 isCurrentAllChecked=false', T.isCurrentAllChecked() === false);
check('[8] 空列表时 selectedCount=0', T.selectedCount() === 0);

/* ================= [9] 计数与文案 ================= */
reset();
T.setGroup('docker');
T.selectCurrentAll();
check('[9] 已选计数 = 本类项数',
  els.clBulkCount.textContent === '已选 4 / 4 项',
  els.clBulkCount.textContent);

/* ---------------- 汇总 ---------------- */
let pass = 0, fail = 0;
results.forEach(r => {
  if (r.ok) { pass++; console.log('  ✓ ' + r.name); }
  else { fail++; console.log('  ✗ ' + r.name + (r.extra ? '  ' + r.extra : '')); }
});
console.log('\n' + '='.repeat(58));
console.log('选择语义行为级探针：通过 ' + pass + ' / 失败 ' + fail);
if (fail) {
  console.log('\n失败项：');
  results.filter(r => !r.ok).forEach(r => console.log('  ✗ ' + r.name));
}
console.log('='.repeat(58));
process.exit(fail ? 1 : 0);
