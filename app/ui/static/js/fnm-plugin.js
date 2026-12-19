/* =============================================================================
 * 🎬 Fn在线影视插件（fnm-lite）—— 独立标签页（v1.2.72 起从「系统工具」拆出）
 *
 * 能力：
 *   - 读取插件已装版本 / 最新版本 / 运行状态（GET  api/fnm/status）
 *   - 一键安装（POST api/fnm/install）
 *   - 一键升级（POST api/fnm/upgrade）
 *   - 安装/升级过程中轮询状态显示进度
 *
 * 设计约束（与后端 fnm_plugin.py 一一对应）：
 *   - 「已装 / 未装」「可更新 / 不可更新」**全部由后端判定**，前端只照搬。
 *     前端**不得**自己比较版本号（后端有完整的版本比较与降级处理）。
 *   - 每个请求都要有超时 + 兜底（AbortController）。
 *   - ⚠️ 查询失败 ≠ 未安装：后端用 queryable 字段区分，
 *     前端在「查不到」时**不能**显示「未安装」，否则用户会重复安装。
 * ========================================================================== */
(function () {
  'use strict';

  var loaded = false;
  var loading = false;
  var polling = null;
  /* 轮询间隔：安装期间 1.5s 一次；不用更短，避免给 NAS 无谓压力 */
  var POLL_MS = 1500;

  function $(sel) { return document.querySelector(sel); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function notify(msg, kind) {
    try {
      if (typeof window.FnHubToast === 'function') {
        window.FnHubToast(msg, kind);
        return;
      }
    } catch (e) { /* ignore */ }
    if (kind === 'err') { window.alert(msg); }
  }

  function api(path, opts) {
    opts = opts || {};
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
    return fetch(path, init).then(function (r) {
      return r.text().then(function (txt) {
        try { return JSON.parse(txt); }
        catch (e) { return { success: false, message: '响应解析失败: ' + txt.slice(0, 120) }; }
      });
    }).catch(function (e) {
      if (timedOut) return { success: false, message: '请求超时，请稍后重试' };
      return { success: false, message: '后端服务不可用：' + (e && e.message ? e.message : e) };
    });
  }

  /* ---------- 状态行 ---------- */
  function setStatus(txt) {
    var el = $('#fnmStatusLine');
    if (el) el.textContent = txt;
  }

  function setText(sel, txt) {
    var el = $(sel);
    if (el) el.textContent = txt;
  }

  /* ---------- 按钮状态 ---------- */
  function setButtons(st) {
    var busy = (st && (st.phase === 'downloading' || st.phase === 'verifying' ||
                        st.phase === 'installing'));
    var inst = $('#btnFnmInstall');
    var upg = $('#btnFnmUpgrade');

    if (inst) {
      /* ★ 只有「确认未装 + 依赖就绪」才显示安装按钮。
         ⚠️ 「查不到」时（queryable=false）**不能**显示安装按钮 ——
            否则 NAS 只是暂时查不到，用户一点就重复安装。 */
      var showInstall = st && st.installed === false && st.queryable !== false &&
                        st.dependencyReady && !busy;
      inst.hidden = !showInstall;
      inst.disabled = !!busy;
      inst.textContent = '一键安装';
    }
    if (upg) {
      var showUpg = st && st.updateAvailable && !busy;
      upg.hidden = !showUpg;
      upg.disabled = !!busy;
    }
    var refresh = $('#btnFnmRefresh');
    if (refresh) refresh.disabled = !!busy;
  }

  /* ---------- 进度条 ---------- */
  function showProgress(on, pct, text) {
    var box = $('#fnmProgress');
    var bar = $('#fnmProgressBar');
    var txt = $('#fnmProgressText');
    if (!box) return;
    box.hidden = !on;
    if (bar) bar.style.width = Math.max(0, Math.min(100, pct || 0)) + '%';
    if (txt) txt.textContent = text || '';
  }

  /* ---------- 依赖提示 ---------- */
  function showDepNotice(text) {
    var el = $('#fnmDepNotice');
    if (!el) return;
    if (!text) { el.hidden = true; el.textContent = ''; return; }
    el.hidden = false;
    el.textContent = text;
  }

  /* ---------- 渲染一次状态 ---------- */
  function render(st) {
    if (!st) return;
    if (st.success === false) {
      setStatus('读取插件状态失败：' + (st.error || st.message || '未知错误'));
      setButtons(null);
      return;
    }

    /* 已装版本 */
    if (st.installed) {
      setText('#fnmInstalledVer', st.installedVersion ? ('v' + st.installedVersion) : '已安装');
      setText('#fnmRunState', st.installedStatus || '—');
    } else if (st.queryable === false) {
      /* ⚠️ 查不到 ≠ 未装（NAS 临时不可达 / CLI 缺失） */
      setText('#fnmInstalledVer', '无法确认');
      setText('#fnmRunState', '—');
    } else {
      setText('#fnmInstalledVer', '未安装');
      setText('#fnmRunState', '—');
    }

    /* 最新版本 */
    setText('#fnmLatestVer', st.latestVersion ? ('v' + st.latestVersion) : '获取失败');

    /* 状态行文案 */
    if (st.updateAvailable) {
      setStatus('发现新版本 v' + st.latestVersion + '，可一键升级。');
    } else if (st.installed) {
      setStatus('插件已安装并运行（v' + (st.installedVersion || '?') + '）。');
    } else if (st.queryable === false) {
      setStatus('无法确认插件安装状态：' + (st.error || '应用中心不可达'));
    } else {
      setStatus('插件尚未安装。安装后可在飞牛影视左侧栏看到在线片源分类。');
    }

    /* 依赖提示 */
    var depMsg = '';
    if (!st.dependencyReady && st.dependencyError) {
      depMsg = '⚠️ ' + st.dependencyError;
    }
    showDepNotice(depMsg);

    /* 更新说明 */
    var box = $('#fnmNotesBox');
    var notes = $('#fnmNotes');
    if (box && notes) {
      if (st.notes) {
        notes.textContent = st.notes;
        box.hidden = false;
      } else {
        box.hidden = true;
      }
    }

    /* 进度 */
    var busy = (st.phase === 'downloading' || st.phase === 'verifying' ||
                st.phase === 'installing');
    if (busy) {
      showProgress(true, st.progress, st.message || '处理中…');
    } else {
      showProgress(false, 0, '');
      if (st.phase === 'error' && st.stateError) {
        setStatus('操作失败：' + st.stateError);
      }
    }

    setButtons(st);
  }

  /* ---------- 拉状态 ---------- */
  function load() {
    if (loading) return;
    loading = true;
    api('api/fnm/status', { timeout: 45000 }).then(function (r) {
      loading = false;
      render(r);
    }).catch(function () {
      loading = false;
      setStatus('读取插件状态失败：后端服务不可用');
    });
  }

  /* ---------- 安装/升级 ---------- */
  function startAction(path, label) {
    var btn = path === 'api/fnm/install' ? $('#btnFnmInstall') : $('#btnFnmUpgrade');
    if (btn) btn.disabled = true;
    setStatus(label + '进行中…');
    showProgress(true, 3, label + '…');
    api(path, { method: 'POST', body: {}, timeout: 180000 }).then(function (r) {
      if (r && r.success === false) {
        setStatus(label + '失败：' + (r.error || r.message || '未知错误'));
        showProgress(false, 0, '');
        notify(label + '失败：' + (r.error || r.message || ''), 'err');
        setButtons(null);
        return;
      }
      notify(label + '已启动，正在下载安装包…');
      poll();
    }).catch(function () {
      setStatus(label + '失败：请求失败');
      showProgress(false, 0, '');
    });
  }

  /* ---------- 轮询安装进度 ---------- */
  function poll() {
    if (polling) return;
    polling = setInterval(function () {
      api('api/fnm/status', { timeout: 45000 }).then(function (r) {
        if (!r) return;
        render(r);
        var phase = r.phase;
        if (phase === 'done') {
          stopPoll();
          notify(r.message || '操作完成');
          /* 完成后刷新一次，拿到确切的已装版本 */
          setTimeout(load, 800);
        } else if (phase === 'error') {
          stopPoll();
          notify('操作失败：' + (r.stateError || r.message || ''), 'err');
          setTimeout(load, 800);
        }
      }).catch(function () { /* 单次失败不终止轮询 */ });
    }, POLL_MS);
  }

  function stopPoll() {
    if (polling) { clearInterval(polling); polling = null; }
  }

  /* ---------- 事件绑定 ---------- */
  function bind() {
    var refresh = $('#btnFnmRefresh');
    if (refresh && !refresh.__bound) {
      refresh.__bound = true;
      refresh.addEventListener('click', function () { load(); });
    }
    var inst = $('#btnFnmInstall');
    if (inst && !inst.__bound) {
      inst.__bound = true;
      inst.addEventListener('click', function () {
        if (!window.confirm('确定要安装「Fn在线影视插件」吗？\n\n' +
          '安装包来自 GitHub 自动下载，安装后会接管飞牛影视的 socket（可逆）。')) {
          return;
        }
        startAction('api/fnm/install', '安装');
      });
    }
    var upg = $('#btnFnmUpgrade');
    if (upg && !upg.__bound) {
      upg.__bound = true;
      upg.addEventListener('click', function () {
        if (!window.confirm('确定要升级「Fn在线影视插件」吗？\n\n' +
          '升级会先卸载旧版本再装新版本，期间影视功能会短暂不可用。')) {
          return;
        }
        startAction('api/fnm/upgrade', '升级');
      });
    }
  }

  function ensure() {
    bind();
    if (!loaded) {
      loaded = true;
      load();
    }
  }

  /* 暴露给 app.js 的标签切换钩子 */
  window.FnHubFnmPlugin = {
    ensure: ensure,
    reload: function () { loaded = true; load(); }
  };
})();
