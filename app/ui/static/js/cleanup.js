/* =============================================================================
 * 🧹 系统工具 —— 系统清理
 *
 * 能力：分类扫描飞牛 NAS 上的各类垃圾（应用卸载残留 / AI 工具操作残留 /
 *       Docker 残留 / 系统垃圾），按类别勾选后执行清理。
 *
 * 设计约束（与后端 cleanup.py 一一对应）：
 *   - 扫描接口**只读**，执行接口才写；扫描结果不落地，前端不缓存业务状态。
 *   - **风险判定在服务端**：default_checked 由后端按 risk 置位。
 *     前端**不得**自行把 caution 项勾上，只能照搬服务端给的值。
 *   - 勾选键 = kind + "|" + path（同 kind 不同 path 独立）。
 *   - 每个请求都要有超时 + 兜底（AbortController）。
 * ========================================================================== */
(function () {
  'use strict';

  /* ★★ v1.2.38：拆成两个**语义独立**的标志位。
   *   ⚠️ 原来只有一个 `loaded`，被两处**不同语义**复用：
   *     · init()   里置真 ⇒ 表示「模块已初始化（绑定过事件、读过类别）」
   *     · doScan() 里置真 ⇒ 表示「已完成过一次扫描」
   *   ⇒ init() 先把 loaded 置真 ⇒ 首次打开页面、**还没扫描**时
   *     renderList() 就走进「已扫描」分支 ⇒ 显示
   *     「未发现可清理的垃圾。🎉」⇒ ★ 绿色标识会误标在「还没扫」的占位上。
   *   ⇒ 现在拆开：inited（初始化）/ scanned（扫描完成过）。 */
  var inited = false;
  var scanned = false;
  var scanning = false;
  var executing = false;

  /* 当前扫描结果（内存态，刷新即丢） */
  var items = [];
  var groups = [];
  var activeGroup = '';
  var checked = {};          /* key -> true/false */
  var kindsMeta = {};        /* kind -> {group,label,risk} */

  function $(sel) { return document.querySelector(sel); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function notify(msg, kind) {
    try {
      if (typeof window.FnStyleToast === 'function') {
        window.FnStyleToast(msg, kind);
        return;
      }
    } catch (e) { /* ignore */ }
    if (kind === 'err') { window.alert(msg); }
  }

  function api(path, opts) {
    opts = opts || {};
    var url = path;
    var init = { method: opts.method || 'GET', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = typeof opts.body === 'string' ? opts.body : JSON.stringify(opts.body);
    }
    /* ⚠️ 服务重启期间 fetch 会 pending（既不 resolve 也不 reject）→
       必须 AbortController 主动超时，否则页面卡在骨架且无提示。 */
    var ctrl = null, timedOut = false;
    try {
      ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    } catch (e) { ctrl = null; }
    if (ctrl) {
      init.signal = ctrl.signal;
      setTimeout(function () {
        timedOut = true;
        try { ctrl.abort(); } catch (e) { /* ignore */ }
      }, opts.timeout || 20000);
    }
    return fetch(url, init).then(function (r) {
      return r.text().then(function (txt) {
        try { return JSON.parse(txt); }
        catch (e) { return { success: false, message: '响应解析失败: ' + txt.slice(0, 120) }; }
      });
    }).catch(function (e) {
      if (timedOut) return { success: false, message: '请求超时，请稍后重试' };
      return { success: false, message: '后端服务不可用：' + (e && e.message ? e.message : e) };
    });
  }

  function keyOf(it) { return it.kind + '|' + it.path; }

  /* ★★ v1.2.38（老板需求）：状态行按语义上色。
   *   · kind='result' ⇒ 扫描结果汇总 ⇒ **红色加粗**（.cl-status-result）
   *   · 其它/无 kind  ⇒ 中性色（清掉上一次的 result class）
   *
   * ⚠️ **必须每次都重置 classList**：状态行是**同一个元素**复用，
   *   上一条是「扫描完成」（红色）时，下一条是「正在扫描…」（中性）
   *   ⇒ 不清 class 的话红色会粘在进度文案上。
   * ⚠️ CSS 只管颜色，**不猜文案** ⇒ 哪个文案该上色由调用点显式传 kind。 */
  function setStatus(txt, kind) {
    var el = $('#cleanupStatusLine');
    if (!el) return;
    el.textContent = txt;
    el.classList.remove('cl-status-result');
    if (kind === 'result') el.classList.add('cl-status-result');
  }

  function setButtons() {
    var n = selectedCount();
    var exec = $('#btnCleanupExec');
    if (exec) {
      exec.disabled = !(n > 0) || executing || scanning;
      exec.textContent = n > 0 ? ('清理选中项（' + n + '）') : '清理选中项';
    }
    var reset = $('#btnCleanupReset');
    if (reset) reset.hidden = !(items.length > 0);
    var scan = $('#btnCleanupScan');
    if (scan) {
      scan.disabled = scanning || executing;
      scan.textContent = scanning ? '扫描中…' : '开始扫描';
    }
  }

  function selectedCount() {
    var n = 0;
    items.forEach(function (it) {
      if (checked[keyOf(it)]) n++;
    });
    return n;
  }

  /* ---------------- 全选（v1.2.29 新增） ----------------
   *
   * ★★ 为什么全选**只勾 safe**、绝不碰 caution：
   *   服务端铁律是「caution 项必须人工确认，删除不可撤销」。
   *   实机上 937 项里 914 项是 caution（多为悬空数据卷，卷内可能有数据）
   *   ⇒ 若全选无脑全勾，用户点一次确认就永久删掉 880+ 个卷 ⇒
   *     **比没有全选更危险**。
   *   ⇒ 「选中所有安全项」只加速「确定要删的那部分」（safe 项，量少、语义明确）。
   *
   * ⚠️ 勾选状态仍以服务端给的 default_checked 为准（铁律：风险判定在服务端），
   *    这里只是**照搬**同一个 risk 字段做筛选，不是前端自行判定风险。
   */

  /* 当前分类下的项（activeGroup 为空则全部） */
  function currentList() {
    return items.filter(function (it) {
      return !activeGroup || (kindsMeta[it.kind] || {}).group === activeGroup;
    });
  }

  /* 当前分类下的 safe 项 */
  function currentSafe() {
    return currentList().filter(function (it) { return it.risk !== 'caution'; });
  }

  /* 当前分类下 safe 项是否已全部勾上 */
  function isCurrentAllSafeChecked() {
    var safe = currentSafe();
    if (!safe.length) return false;
    return safe.every(function (it) { return !!checked[keyOf(it)]; });
  }

  /* 全局 safe 项总数 */
  function allSafeCount() {
    return items.filter(function (it) { return it.risk !== 'caution'; }).length;
  }

  /* 全局项总数（所有分类的所有扫描结果） */
  function allItemCount() {
    return items.length;
  }

  /* 全局 safe 项是否已全部勾上 */
  function isAllSafeChecked() {
    var safe = items.filter(function (it) { return it.risk !== 'caution'; });
    if (!safe.length) return false;
    return safe.every(function (it) { return !!checked[keyOf(it)]; });
  }

  function selectAllSafe(scope) {
    /* scope: 'current' = 当前分类；'all' = 全部分类 */
    var target = scope === 'all'
      ? items.filter(function (it) { return it.risk !== 'caution'; })
      : currentSafe();
    target.forEach(function (it) { checked[keyOf(it)] = true; });
    render();
  }

  /* ★★ v1.2.34（老板需求）：「选中所有安全项」点完变「取消选择所有安全项」，
   *   再点一次把**本类安全项**的勾选撤掉。
   *
   * ★ 只撤**本类 safe 项**的勾选：
   *   ① 不碰 caution（铁律：安全项按钮绝不碰需确认项）
   *   ② 不碰**其它分类**的安全项（作用域与「选择所有项目」一致）
   *   ③ 不碰本类的 caution 项
   */
  function unselectCurrentSafe() {
    currentSafe().forEach(function (it) { checked[keyOf(it)] = false; });
    render();
  }

  /* ---------------- 需确认项的查询（v1.2.32 起） ----------------
   *
   * ⚠️ v1.2.33：**删除确认词闸门与 caution 全选按钮**（老板拍板）。
   *   原设计是「全选需确认项」要手动输入「删除」二字才放行，
   *   老板改为：**选择阶段一律不弹窗**，真正的闸门是点「清理选中项」
   *   时那道 confirm（会列出项数 / 总体积 / safe-caution 分项明细）。
   *   ⇒ 本节只保留**纯查询**函数，供执行确认文案与统计使用。
   *
   * ⚠️ 勾选状态仍以服务端给的 risk 字段为依据（铁律：风险判定在服务端），
   *    这里只是**照搬**同一个 risk 字段做筛选，不是前端另行判定风险。
   */

  /* 当前分类下的 caution 项 */
  function currentCaution() {
    return currentList().filter(function (it) { return it.risk === 'caution'; });
  }

  /* 全局 caution 项总数 */
  function allCautionCount() {
    return items.filter(function (it) { return it.risk === 'caution'; }).length;
  }

  /* 当前分类下 caution 项是否已全部勾上 */
  function isCurrentAllCautionChecked() {
    var c = currentCaution();
    if (!c.length) return false;
    return c.every(function (it) { return !!checked[keyOf(it)]; });
  }

  /* 全局 caution 项是否已全部勾上 */
  function isAllCautionChecked() {
    var c = items.filter(function (it) { return it.risk === 'caution'; });
    if (!c.length) return false;
    return c.every(function (it) { return !!checked[keyOf(it)]; });
  }

  /* ★★ v1.2.33：本类「选择所有项目」—— 选中当前标签下的**全部**项（含需确认项）。
   *
   * ⚠️ **不弹确认词**（老板 2026-12-11 拍板）：
   *   真正的闸门是点「清理选中项」时那道 confirm —— 它会列出项数、
   *   总体积、safe/caution 分项明细。选阶段弹窗反而打断批量操作。
   *   ⇒ 选中本身**不删任何东西**，是不可逆操作之前的可回退步骤。
   */
  function selectCurrentAll() {
    var target = currentList();
    if (!target.length) {
      notify('该分类下没有可清理项', 'err');
      return false;
    }
    target.forEach(function (it) { checked[keyOf(it)] = true; });
    render();
    return true;
  }

  /* ★★ v1.2.33：全局「选择所有项目」—— 跨所有标签全选。
   *   同样不弹确认词（闸门在最终执行）。 */
  function selectGlobalAll() {
    if (!items.length) {
      notify('没有可清理项', 'err');
      return false;
    }
    items.forEach(function (it) { checked[keyOf(it)] = true; });
    render();
    return true;
  }

  /* ★★ v1.2.33：全局「取消选中所有项目」—— 清掉**所有**标签的勾选。
   *   ⚠️ 与旧的「取消全选安全项」语义不同：这里连 caution 一起清
   *      （文案就是「取消选中所有项目」，清全部才是字面语义）。 */
  function unselectGlobalAll() {
    items.forEach(function (it) { checked[keyOf(it)] = false; });
    render();
  }

  /* 全局是否已全部勾上（所有标签的所有项都选中） */
  function isGlobalAllChecked() {
    if (!items.length) return false;
    return items.every(function (it) { return !!checked[keyOf(it)]; });
  }

  /* 当前分类是否已全部勾上 */
  function isCurrentAllChecked() {
    var list = currentList();
    if (!list.length) return false;
    return list.every(function (it) { return !!checked[keyOf(it)]; });
  }

  /* 人类可读体积 */
  function humanSize(n) {
    n = Number(n) || 0;
    var units = ['B', 'KB', 'MB', 'GB', 'TB'];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n.toFixed(0) : n.toFixed(1)) + ' ' + units[i];
  }

  /* 目标项的总体积 */
  function sumSize(list) {
    var total = 0;
    list.forEach(function (it) { total += (it.size || 0); });
    return total;
  }

  /* ★ 输入确认词闸门 —— **v1.2.33 已删除**。
   *   原为「全选需确认项」按钮的闸门；老板拍板「选择阶段一律不弹窗」，
   *   闸门下移到最终执行那道 confirm。⇒ 函数与按钮一并移除。
   */

  function unselectAll() {
    items.forEach(function (it) { checked[keyOf(it)] = false; });
    render();
  }

  /* 刷新工具条（计数 / 按钮文案与可用状态）
   *
   * ★ v1.2.33：按钮组重新划分（老板需求）
   *   工具条布局（从左到右）：
   *     [已选 N / M 项]  [本类: 选择所有项目 | 选中所有安全项]  [全局: 选择所有项目]
   *   · 本类两个按钮作用域 = currentList()（当前标签）
   *   · 全局按钮作用域 = items（跨所有标签）
   *   · 「选择所有项目」选中后按钮变「取消选中所有项目」
   */
  function renderBulk() {
    var box = $('#cleanupBulk');
    if (!box) return;
    if (!items.length) { box.hidden = true; return; }
    box.hidden = false;

    var list = currentList();
    var picked = 0;
    list.forEach(function (it) { if (checked[keyOf(it)]) picked++; });

    var cnt = $('#clBulkCount');
    if (cnt) cnt.textContent = '已选 ' + picked + ' / ' + list.length + ' 项';

    /* ---- 本类按钮组 ---- */
    var curBox = $('#clBulkCurrent');
    var btnCur = $('#btnCleanupSelectCurrent');
    var btnCurSafe = $('#btnCleanupSelectCurrentSafe');
    if (curBox) curBox.hidden = !list.length;
    if (btnCur) {
      var curAll = isCurrentAllChecked();
      btnCur.textContent = curAll ? '取消选中本类所有项目' : '选择所有项目';
      btnCur.disabled = !list.length;
      btnCur.classList.toggle('active-toggle', curAll);
    }
    if (btnCurSafe) {
      var safe = currentSafe();
      /* ★★ v1.2.34（老板需求）：全部 safe 已勾上 ⇒ 按钮变「取消选择所有安全项」，
       *   再点一次撤销本类安全项的勾选。 */
      var safeOn = isCurrentAllSafeChecked();
      btnCurSafe.textContent = safeOn ? '取消选择所有安全项' : '选中所有安全项';
      btnCurSafe.disabled = !safe.length;
      btnCurSafe.classList.toggle('active-toggle', safeOn);
      btnCurSafe.title = safe.length
        ? (safeOn
          ? ('取消当前分类下 ' + safe.length + ' 个安全项的勾选')
          : ('选中当前分类下 ' + safe.length + ' 个安全项'))
        : '当前分类没有安全项';
    }

    /* ---- 全局按钮组（v1.2.34：已挪到标签行最右侧，是 #cleanupToolbar 的子节点） ---- */
    var globalBox = $('#clBulkGlobal');
    var btnAll = $('#btnCleanupSelectAll');
    if (globalBox) globalBox.hidden = !items.length;
    if (btnAll) {
      var allOn = isGlobalAllChecked();
      /* ⚠️ 与本类按钮同名会歧义 ⇒ 全局版加「（全部）」后缀（老板拍板） */
      btnAll.textContent = allOn ? '取消选中所有项目（全部）' : '选择所有项目（全部）';
      btnAll.disabled = !items.length;
      btnAll.classList.toggle('active-toggle', allOn);
      btnAll.title = '选中所有分类下的全部扫描结果';
    }
  }

  function selectedBytes() {
    var total = 0;
    items.forEach(function (it) {
      if (checked[keyOf(it)]) total += (it.size || 0);
    });
    return total;
  }

  /* ---------------- 渲染 ---------------- */

  /* ★ v1.2.32：分类标签 + 全选按钮组**同一行**，按钮组在**最右侧**。
   *   （老板需求：「取消全选安全项/全选全部安全项 按钮应该放到垃圾分类标签最右侧显示」）
   *
   *   ⇒ 结构用「独立 flex 父容器」而不是「搬 DOM」：
   *       #cleanupToolbar (flex)
   *         ├─ #cleanupTabs   (标签，JS 每次 innerHTML 重渲染)
   *         └─ #cleanupBulk   (按钮组，事件绑定挂在这里)
   *     两者是**兄弟节点**，所以 #cleanupTabs 重渲染不会清掉按钮组，
   *     按钮上的事件绑定也不会丢；按钮组用 CSS 的 margin-left:auto 推到最右。
   *
   *   ⚠️ 曾用「box.appendChild(bulk) 搬进 #cleanupTabs」的写法，已废弃：
   *      renderTabs() 里 box.innerHTML = html 会把搬进去的 bulk 一起清空，
   *      等于每次渲染都要重搬，脆弱且旧 DOM 桩不支持 appendChild。
   */
  function renderTabs() {
    var box = $('#cleanupTabs');
    var toolbar = $('#cleanupToolbar');
    if (!box) return;
    if (!groups.length) {
      box.hidden = true;
      if (toolbar) toolbar.hidden = true;
      return;
    }
    box.hidden = false;
    if (toolbar) toolbar.hidden = false;
    var html = '';
    groups.forEach(function (g) {
      var cnt = items.filter(function (it) {
        return (kindsMeta[it.kind] || {}).group === g.key;
      }).length;
      html += '<button type="button" class="cl-tab' +
        (activeGroup === g.key ? ' active' : '') +
        '" data-cl-group="' + esc(g.key) + '">' +
        esc(g.icon || '') + ' ' + esc(g.title) +
        '<span class="cl-tab-cnt">' + cnt + '</span></button>';
    });
    box.innerHTML = html;
  }

  function riskBadge(it) {
    if (it.risk === 'caution') {
      return '<span class="cl-risk caution">需确认</span>';
    }
    return '<span class="cl-risk safe">安全</span>';
  }

  function renderList() {
    var box = $('#cleanupList');
    if (!box) return;
    if (!items.length) {
      /* ★★ v1.2.38（老板需求）：「未发现可清理的垃圾。🎉」用**绿色**渲染标识
       *   —— 这是「扫描干净了」的好消息。
       * ⚠️ 只有「**扫完了**、结果为空」（scanned=true）才上绿色；
       *   「尚未扫描」（scanned=false）的占位文案**不上**绿色。
       *   ⚠️ 这里用 `scanned` 而不是旧的 `loaded` —— 后者被 init() 置真，
       *      会让「还没扫」的占位误显示成「未发现垃圾」。 */
      box.innerHTML = '<div class="cl-empty' +
        (scanned ? ' clear-ok' : '') + '">' +
        (scanned ? '未发现可清理的垃圾。🎉' : '扫描结果会显示在这里。') + '</div>';
      return;
    }
    var list = currentList();
    if (!list.length) {
      box.innerHTML = '<div class="cl-empty">该分类下没有可清理项。</div>';
      return;
    }
    var html = '';
    list.forEach(function (it) {
      var k = keyOf(it);
      var on = !!checked[k];
      html += '<label class="cl-row' + (on ? ' checked' : '') + '" data-cl-key="' +
        esc(k) + '">' +
        '<input type="checkbox" class="cl-cb" data-cl-check="' + esc(k) + '"' +
        (on ? ' checked' : '') + '>' +
        '<span class="cl-main">' +
        '<span class="cl-title">' + esc(it.label || '') + riskBadge(it) + '</span>' +
        '<span class="cl-sub">' + esc(it.risk_note || '') + '</span>' +
        '<span class="cl-path">' + esc(it.path || '') + '</span>' +
        '</span>' +
        '<span class="cl-size">' + esc(it.size_text || humanSize(it.size)) + '</span>' +
        '</label>';
    });
    box.innerHTML = html;
  }

  function render() {
    renderTabs();
    renderList();
    renderBulk();
    setButtons();
  }

  /* ---------------- 动作 ---------------- */
  function loadKinds() {
    return api('api/cleanup/kinds', { timeout: 15000 }).then(function (r) {
      if (r && r.success && r.kinds) {
        kindsMeta = {};
        r.kinds.forEach(function (k) { kindsMeta[k.kind] = k; });
        groups = r.groups || [];
        if (!activeGroup && groups.length) activeGroup = groups[0].key;
      }
      return r;
    });
  }

  function doScan() {
    if (scanning) return;
    scanning = true;
    setButtons();
    setStatus('正在扫描各类垃圾，请稍候…');
    api('api/cleanup/scan', { timeout: 180000 }).then(function (r) {
      scanning = false;
      if (!r || !r.success) {
        setStatus('扫描失败：' + ((r && (r.error || r.message)) || '未知错误'));
        notify('扫描失败：' + ((r && (r.error || r.message)) || '未知错误'), 'err');
        render();
        return;
      }
      items = r.items || [];
      groups = r.groups || groups;
      /* ⚠️ default_checked 由服务端给出 —— 这里只照搬，不自行判断风险。 */
      checked = {};
      items.forEach(function (it) { checked[keyOf(it)] = !!it.default_checked; });
      /* ★ v1.2.38：扫描**完成**过 ⇒ scanned=true（与「已初始化」分开），
       *   供 renderList 决定「未发现垃圾」是否上绿色标识。 */
      scanned = true;
      if (!activeGroup && groups.length) activeGroup = groups[0].key;
      var errs = r.errors || [];
      var msg = '扫描完成：共 ' + (r.count || 0) + ' 项，可回收 ' +
        (r.total_size_text || humanSize(r.total_size)) + '。';
      if (errs.length) msg += '（' + errs.length + ' 类扫描失败，已跳过）';
      /* ★★ v1.2.38（老板需求）：「扫描结果」以**红色加粗**渲染显示。 */
      setStatus(msg, 'result');
      if (errs.length) {
        notify('部分类别扫描失败：' + errs.map(function (e) {
          return (e.kind || '') + ' ' + (e.error || '');
        }).join('；').slice(0, 200), 'err');
      }
      render();
    });
  }

  /* ---------------- 分批执行（v1.2.35 新增） ----------------
   *
   * ★★ 为什么需要分批：
   *   后端 v1.2.23 起有「单次清理项过多」护栏（原 500 项），
   *   实机扫描已达 **1439 项** ⇒ v1.2.33 新增的「选择所有项目（全部）」
   *   **必然撞穿**，报「清理失败：单次清理项过多」。
   *   ⇒ 这是**新功能撞旧护栏**，不是误操作 ⇒ 修法是分批，不是禁止全选。
   *
   * ★ 为什么切批要**按 kind 聚合**（而不是顺序切片）：
   *   顺序切片会把同一 kind 拦腰截断 ⇒ 同类残留被拆到两批，
   *   一旦第二批失败，第一批已经把同类删了一半 ⇒ 语义割裂、难排查。
   *   ⇒ 先按 kind 聚合，某个 kind 自身超限再按顺序拆它。
   *
   * ★★ 为什么批大小要**按最慢类型反推**（而不是随便取整）：
   *   执行是串行的；Docker 类每项都要 fork 一次 docker 进程
   *   （约 0.3~1 秒/项）；而 index.cgi 的转发 curl 是 `--max-time 180`
   *   ⇒ 单批必须能在 180 秒内跑完，否则 curl 先超时、
   *   **但服务端仍在继续删** ⇒ 前端拿到「服务未就绪」而实际已删一半。
   *   ⇒ 批大小取保守值（BATCH_LIMIT）。
   */
  var BATCH_LIMIT = 200;

  /* 把待执行项切成若干批（同 kind 不跨批，除非该 kind 自身超限） */
  function chunkByKind(list, limit) {
    var byKind = [], order = [], map = {};
    list.forEach(function (it) {
      var k = it.kind || '';
      if (!map[k]) { map[k] = []; order.push(k); }
      map[k].push(it);
    });
    order.forEach(function (k) {
      var lst = map[k];
      while (lst.length > limit) {
        byKind.push(lst.slice(0, limit));
        lst = lst.slice(limit);
      }
      if (lst.length) byKind.push(lst);
    });
    /* 合并不足 limit 的相邻同 kind 小批（减少往返） */
    var merged = [];
    byKind.forEach(function (g) {
      if (merged.length) {
        var lk = merged[merged.length - 1][0].kind || '';
        var tk = g[0].kind || '';
        if (lk === tk && merged[merged.length - 1].length + g.length <= limit) {
          merged[merged.length - 1] = merged[merged.length - 1].concat(g);
          return;
        }
      }
      merged.push(g);
    });
    return merged;
  }

  /* 逐批执行；单批失败**不中断**后续批次；汇总全部结果
   *
   * ★ v1.2.35：各批传 `no_history: true` ⇒ **不写历史**；
   *   全部批次结束后由调用方调 history_add 写**一条合并记录**
   *   （老板拍板：批量清理历史只留一条，不刷屏）。
   */
  function executeInBatches(payloadList, onProgress) {
    var batches = chunkByKind(payloadList, BATCH_LIMIT);
    var agg = {
      success: true, done: 0, failed: 0, freed_bytes: 0,
      freed_text: '', results: [], batchErrors: [], batchCount: batches.length
    };
    var idx = 0;

    function step() {
      if (idx >= batches.length) {
        agg.freed_text = humanSize(agg.freed_bytes);
        return Promise.resolve(agg);
      }
      var batch = batches[idx];
      var no = idx + 1, total = batches.length;
      if (onProgress) onProgress(no, total, batch.length);
      return api('api/cleanup/execute', {
        method: 'POST',
        body: { items: batch, no_history: true },
        timeout: 300000
      }).then(function (r) {
        if (r && r.success) {
          agg.done += r.done || 0;
          agg.failed += r.failed || 0;
          agg.freed_bytes += r.freed_bytes || 0;
          agg.results = agg.results.concat(r.results || []);
        } else {
          /* ★ 单批失败**不中断**后续批次 —— 最大化清理成功率。
           *   这批的项算失败，但后面的批照常执行。 */
          agg.failed += batch.length;
          agg.batchErrors.push({
            batch: no, total: total,
            error: (r && (r.error || r.message)) || '未知错误'
          });
        }
        idx++;
        return step();
      });
    }
    return step();
  }

  /* ★ v1.2.35：把分批结果汇总写成**一条**清理历史 */
  function writeMergedHistory(agg) {
    return api('api/cleanup/history_add', {
      method: 'POST',
      body: {
        done: agg.done || 0,
        failed: agg.failed || 0,
        freed: agg.freed_bytes || 0,
        items: (agg.results || []).slice(0, 50),
        batches: agg.batchCount || 0,
        batch_total: (agg.results || []).length
      },
      timeout: 20000
    }).catch(function () {
      /* ★ 历史写失败**绝不影响**清理结果（清理已经真实发生了） */
      return { success: false };
    });
  }

  function doExecute() {
    if (executing) return;
    var picked = items.filter(function (it) { return checked[keyOf(it)]; });
    if (!picked.length) { notify('请先勾选要清理的项', 'err'); return; }

    var risky = picked.filter(function (it) { return it.risk === 'caution'; });
    var safePicked = picked.filter(function (it) { return it.risk !== 'caution'; });
    var msg = '确认清理 ' + picked.length + ' 项，共约 ' +
      humanSize(sumSize(picked)) + '？';
    if (safePicked.length) {
      msg += '\n· 安全项 ' + safePicked.length + ' 项，' +
        humanSize(sumSize(safePicked));
    }
    if (risky.length) {
      msg += '\n· 需确认项 ' + risky.length + ' 项，' +
        humanSize(sumSize(risky)) + '（删除后不可恢复）';
    }
    msg += '\n\n（删除操作不可撤销）';
    if (!window.confirm(msg)) return;

    executing = true;
    setButtons();
    setStatus('正在清理…');
    var payload = picked.map(function (it) {
      return { kind: it.kind, path: it.path, arg: it.arg || '' };
    });
    /* ★ v1.2.35：自动分批执行 —— 超过单批上限时自动切批，
     *   逐批汇报进度；单批失败不中断后续批次。 */
    executeInBatches(payload, function (no, total, cnt) {
      setStatus('正在清理… 第 ' + no + ' / ' + total + ' 批（' + cnt + ' 项）');
    }).then(function (agg) {
      executing = false;
      if (!agg || !agg.success) {
        setStatus('清理失败：' + ((agg && (agg.error || agg.message)) || '未知错误'));
        notify('清理失败：' + ((agg && (agg.error || agg.message)) || '未知错误'), 'err');
        render();
        return agg;
      }
      var done = agg.done || 0, failed = agg.failed || 0;
      setStatus('清理完成：成功 ' + done + ' 项' +
        (failed ? ('，失败 ' + failed + ' 项') : '') +
        '，回收 ' + (agg.freed_text || humanSize(agg.freed_bytes)) + '。正在重新扫描…');
      if (agg.batchErrors && agg.batchErrors.length) {
        notify('有 ' + agg.batchErrors.length + ' 批未能清理：' +
          agg.batchErrors.map(function (b) {
            return ('第 ' + b.batch + '/' + b.total + ' 批 ' + b.error);
          }).join('；').slice(0, 200), 'err');
      }
      if (failed) {
        var bad = (agg.results || []).filter(function (x) { return !x.ok; }).slice(0, 3);
        if (bad.length) {
          notify('有 ' + failed + ' 项未能清理：' + bad.map(function (x) {
            return (x.kind || '') + ' ' + (x.message || '');
          }).join('；'), 'err');
        }
      }
      /* ★ v1.2.35：写**一条**合并历史（各批本身带 no_history 没写）。
       *   ★ 放在 setStatus **之后**：历史是一次网络往返，
       *     若先 await 它再设状态 ⇒ 用户要干等一个来回才看到「清理完成」。
       *   ⇒ 先给用户反馈，再补写历史；历史写失败**不影响**清理结果。 */
      writeMergedHistory(agg);
      /* ★ 清理后**必须复查**（CowButler 的教训：报告成功、再扫还在）
       *
       * ★★ 必须**延后一个 tick** 再扫：doScan() 第一件事就是
       *    setStatus('正在扫描各类垃圾…')，而它与上面的「清理完成」
       *    在**同一个同步块**里 ⇒ 浏览器会在本 tick 末尾统一渲染，
       *    用户**根本看不到**「清理完成」就被「正在扫描」顶掉了。
       *    ⇒ setTimeout(doScan, 0) 让两次文案分属两个 tick，
       *      「清理完成」能真正显示出来。 */
      setTimeout(function () { doScan(); }, 0);
      return agg;
    });
  }

  function doReset() {
    items.forEach(function (it) { checked[keyOf(it)] = false; });
    render();
  }

  /* ---------------- 事件绑定 ---------------- */
  function bind() {
    var scanBtn = $('#btnCleanupScan');
    if (scanBtn) scanBtn.addEventListener('click', doScan);
    var execBtn = $('#btnCleanupExec');
    if (execBtn) execBtn.addEventListener('click', doExecute);
    var resetBtn = $('#btnCleanupReset');
    if (resetBtn) resetBtn.addEventListener('click', doReset);

    /* 分组切换（事件委托） */
    var tabs = $('#cleanupTabs');
    if (tabs) {
      tabs.addEventListener('click', function (ev) {
        var t = ev.target.closest ? ev.target.closest('[data-cl-group]') : null;
        if (!t) return;
        activeGroup = t.getAttribute('data-cl-group') || '';
        render();
      });
    }

    /* 勾选（事件委托） */
    var list = $('#cleanupList');
    if (list) {
      list.addEventListener('change', function (ev) {
        var cb = ev.target.closest ? ev.target.closest('[data-cl-check]') : null;
        if (!cb) return;
        var k = cb.getAttribute('data-cl-check') || '';
        checked[k] = !!cb.checked;
        var row = cb.closest ? cb.closest('.cl-row') : null;
        if (row) row.classList.toggle('checked', !!cb.checked);
        renderBulk();
        setButtons();
      });
    }

    /* ★ v1.2.33：本类「选择所有项目」/「取消选中本类所有项目」 */
    var btnCur = $('#btnCleanupSelectCurrent');
    if (btnCur) {
      btnCur.addEventListener('click', function () {
        if (isCurrentAllChecked()) {
          /* 取消：只清当前分类的勾选，别的分类不动 */
          currentList().forEach(function (it) { checked[keyOf(it)] = false; });
          render();
        } else {
          selectCurrentAll();
        }
      });
    }

    /* ★ v1.2.33：本类「选中所有安全项」/ v1.2.34「取消选择所有安全项」
     （只勾/只撤 safe，不碰 caution；再点一次可撤销） */
    var btnCurSafe = $('#btnCleanupSelectCurrentSafe');
    if (btnCurSafe) {
      btnCurSafe.addEventListener('click', function () {
        if (isCurrentAllSafeChecked()) {
          /* 取消：只撤本类安全项的勾选，caution 与其它分类都不动 */
          unselectCurrentSafe();
        } else {
          selectAllSafe('current');
        }
      });
    }

    /* ★ v1.2.33：全局「选择所有项目」/「取消选中所有项目」 */
    var bulkAll = $('#btnCleanupSelectAll');
    if (bulkAll) {
      bulkAll.addEventListener('click', function () {
        if (isGlobalAllChecked()) {
          unselectGlobalAll();
        } else {
          selectGlobalAll();
        }
      });
    }
  }

  function init() {
    /* ★ v1.2.38：用 `inited`（已初始化），不再复用 `loaded`。 */
    if (inited) return;
    inited = true;
    bind();
    loadKinds().then(render);
    setButtons();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  /* 切到「系统工具」标签页时补一次类别元信息（首次可能还没加载完） */
  function ensureReady() {
    if (!inited) { init(); return; }
    if (!groups.length) { loadKinds().then(render); }
  }
  window.FnStyleCleanup = {
    init: ensureReady,
    scan: doScan,
    execute: doExecute,
    /* ★ v1.2.29：把全选相关能力挂出来，供探针做**行为级**断言。
     *   只有这些是纯函数/无副作用的读接口；写接口靠 DOM 事件驱动。 */
    _test: {
      setItems: function (list, meta) {
        items = list || [];
        kindsMeta = meta || {};
        groups = [];
        var seen = {};
        items.forEach(function (it) {
          var g = (kindsMeta[it.kind] || {}).group;
          if (g && !seen[g]) { seen[g] = 1; groups.push({ key: g, title: g, icon: '' }); }
        });
        activeGroup = groups.length ? groups[0].key : '';
        checked = {};
        items.forEach(function (it) { checked[keyOf(it)] = !!it.default_checked; });
      },
      setGroup: function (g) { activeGroup = g; },
      /* ★ v1.2.34：暴露 items / kindsMeta —— 供行为级探针重置勾选态
       *   （setItems 会把 checked 重置回 default_checked = safe 全勾）。
       *   ⚠️ 只读引用，不要就地改。 */
      allItems: function () { return items; },
      kindsMeta: function () { return kindsMeta; },
      isChecked: function (it) { return !!checked[keyOf(it)]; },
      checkedKeys: function () {
        return items.filter(function (it) { return checked[keyOf(it)]; })
          .map(function (it) { return keyOf(it); });
      },
      selectAllSafe: selectAllSafe,
      unselectAll: unselectAll,
      /* ★ v1.2.34：导出 render —— 行为级探针需要模拟真实流程
       *   （扫描结果落地后必定会 render 一次，按钮文案/勾选态才刷新）。 */
      render: render,
      /* ★ v1.2.34：撤销本类安全项勾选（安全项按钮的取消态） */
      unselectCurrentSafe: unselectCurrentSafe,
      currentList: currentList,
      currentSafe: currentSafe,
      isCurrentAllSafeChecked: isCurrentAllSafeChecked,
      isAllSafeChecked: isAllSafeChecked,
      allSafeCount: allSafeCount,
      allItemCount: allItemCount,
      selectedCount: selectedCount,
      /* ★ v1.2.32 保留的 caution 查询函数（v1.2.33 起不再有全选按钮，
       *   但执行确认文案与统计仍要用） */
      currentCaution: currentCaution,
      allCautionCount: allCautionCount,
      isCurrentAllCautionChecked: isCurrentAllCautionChecked,
      isAllCautionChecked: isAllCautionChecked,
      sumSize: sumSize,
      /* ★ v1.2.33：新的选择语义 */
      selectCurrentAll: selectCurrentAll,
      selectGlobalAll: selectGlobalAll,
      unselectGlobalAll: unselectGlobalAll,
      isGlobalAllChecked: isGlobalAllChecked,
      isCurrentAllChecked: isCurrentAllChecked,
      /* ★ v1.2.35：分批执行 —— 供行为级探针验证切批逻辑 */
      chunkByKind: chunkByKind,
      executeInBatches: executeInBatches,
      batchLimit: function () { return BATCH_LIMIT; }
    }
  };
})();
