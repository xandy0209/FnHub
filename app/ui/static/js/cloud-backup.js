/* =============================================================================
 * ☁ 资料云备份 —— 前端模块（由 FnCloudBackup v1.3.2 的 panel.html 移植）
 *
 * 融合要点（方案 B）：
 *   - 备份引擎跑在 FnHub 后端的 fnhub_server 进程内（cloud_backup.py），
 *     本文件只是「☁ 资料云备份」标签页的渲染与交互层。
 *   - API 一律走同源相对路径 `api/cloudbackup/...`（由 index.cgi 转发到 9910）。
 *   - **没有「软件更新」逻辑**（原 panel 的版本徽章 / 自动更新 / 检查更新
 *     全部移除）—— FnHub 自身更新由顶栏统一负责。
 *   - 「备份配置」由居中模态弹窗改为**右侧抽屉**（复用 FnHub 抽屉交互：
 *     滑入动画、遮罩点击/Esc 关闭、锁滚动；关闭即丢弃未保存草稿）。
 *   - 只在「☁ 资料云备份」标签页处于激活态时轮询（切走即暂停网络请求）。
 * ========================================================================== */
(function () {
  "use strict";

  function init() {
    var $ = function (id) { return document.getElementById(id); };

    var state = {
      data: null,
      range: 30,
      trend: [],
      settingsFilled: false,
      settingsDirty: false,
      webhookTouched: false,
      logOpen: false,
      logTimer: null,
      pollTimer: null,
      trendTimer: null,
      pollMs: 1500,
      trendMs: 20000,
      busy: false,
      hoverIdx: -1,
      draft: [],
      mappingDirty: false,
      mappingSig: "",
      mapDomSig: "",
      mapSaving: false,
      mappingMsgTimer: null,
      picker: null,
      drawerOpen: false,
      started: false
    };

    // ---------------- API 封装（带超时 + 兜底） ----------------
    /* 相对路径约定与 app.js / cleanup.js 一致：页面 URL 形如
       /cgi/ThirdParty/fnhub/index.cgi/ 或 /app/fnhub/ ⇒ 'api/...' 落到本应用。 */
    function api(path, body, opts) {
      opts = opts || {};
      var method = (body === undefined) ? "GET" : "POST";
      var init = { method: method, headers: {} };
      if (body !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(body);
      }
      var ctrl = null, timedOut = false;
      try {
        ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
      } catch (e) { ctrl = null; }
      var to = null;
      if (ctrl) {
        init.signal = ctrl.signal;
        to = setTimeout(function () {
          timedOut = true;
          try { ctrl.abort(); } catch (e) { /* ignore */ }
        }, opts.timeout || 15000);
      }
      return fetch(path, init).then(function (r) {
        if (to) clearTimeout(to);
        return r.text().then(function (txt) {
          try { return JSON.parse(txt); }
          catch (e) { return { ok: false, error: "响应解析失败（HTTP " + r.status + "）" }; }
        });
      }).catch(function (e) {
        if (to) clearTimeout(to);
        if (timedOut) return { ok: false, error: "请求超时，服务可能正在启动，请稍后重试" };
        return { ok: false, error: "请求失败：" + (e && e.message ? e.message : e) };
      });
    }

    function notify(msg, kind) {
      try {
        if (typeof window.FnHubToast === "function") {
          window.FnHubToast(msg, kind);
          return;
        }
      } catch (e) { /* ignore */ }
      if (kind === "err") { window.alert(msg); }
    }

    function panelActive() {
      var p = $("panel-cloudbackup");
      return !!(p && p.classList.contains("active"));
    }
    function shouldPoll() {
      return panelActive() && !document.hidden;
    }

    // ---------------- 工具函数 ----------------
    function fmtInt(n) {
      n = Number(n || 0);
      try { return n.toLocaleString("zh-CN"); } catch (e) { return String(n); }
    }
    function fmtBytes(n, forceDec) {
      n = Number(n || 0);
      if (!isFinite(n) || n < 0) n = 0;
      var units = ["B", "KiB", "MiB", "GiB", "TiB"];
      var i = 0;
      while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
      var dec = (i === 0) ? 0 : (forceDec !== undefined ? forceDec : (n >= 100 ? 1 : 2));
      return n.toFixed(dec) + " " + units[i];
    }
    function fmtSpeed(n) {
      n = Number(n || 0);
      if (!isFinite(n) || n <= 0) return "0 B/s";
      if (n >= 1024 * 1024 * 1024) return (n / 1073741824).toFixed(2) + " GiB/s";
      if (n >= 1024 * 1024) return (n / 1048576).toFixed(1) + " MiB/s";
      if (n >= 1024) return (n / 1024).toFixed(0) + " KiB/s";
      return Math.round(n) + " B/s";
    }
    function fmtDur(sec) {
      sec = Number(sec);
      if (!isFinite(sec) || sec < 0) return "—";
      sec = Math.floor(sec);
      if (sec < 60) return sec + " 秒";
      var m = Math.floor(sec / 60), s = sec % 60;
      if (m < 60) return m + " 分 " + s + " 秒";
      var h = Math.floor(m / 60), mm = m % 60;
      if (h < 24) return h + " 小时 " + mm + " 分";
      var d = Math.floor(h / 24), hh = h % 24;
      return d + " 天 " + hh + " 小时";
    }
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    function fmtClock(sec) {
      sec = Math.max(0, Math.floor(Number(sec) || 0));
      var h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
      return pad(h) + ":" + pad(m) + ":" + pad(s);
    }
    function fmtHM(ts) {
      if (!ts) return "—";
      var d = new Date(ts * 1000);
      return pad(d.getHours()) + ":" + pad(d.getMinutes());
    }
    function fmtDateTime(ts) {
      if (!ts) return "—";
      var d = new Date(ts * 1000);
      return pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
    }
    function esc(s) {
      return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c];
      });
    }
    function basename(p) {
      p = String(p || "");
      var i = p.lastIndexOf("/");
      return i >= 0 ? p.slice(i + 1) : p;
    }
    function isRunNow(j) {
      return !!(j && state.data && state.data.state === "running");
    }
    function mapsSig(list) {
      return (list || []).map(function (m) {
        return [m.id || "", m.local || "", m.remote || "", m.enabled ? 1 : 0].join("\u0001");
      }).join("\u0002");
    }
    function cloneMaps(list) {
      return (list || []).map(function (m) {
        return { id: m.id || "", local: m.local || "", remote: m.remote || "", enabled: m.enabled !== false };
      });
    }

    // ---------------- 渲染 ----------------
    var TRIGGER_TXT = { manual: "手动", schedule: "定时" };
    var RUN_TXT = { done: "成功", failed: "失败", paused: "已暂停", stopped: "已停止", interrupted: "已中断", running: "进行中" };

    function setElBanner(id, kind, html) {
      var b = $(id);
      if (!b) return;
      if (!html) { b.hidden = true; b.innerHTML = ""; return; }
      b.className = "cb-banner " + kind + (id === "envHint" ? " env-hint" : "");
      b.innerHTML = html;
      b.hidden = false;
    }
    function setBanner(kind, html) { setElBanner("banner", kind, html); }

    function envBannerHtml(ol) {
      if (!ol) return "";
      var st = ol.state || "";
      if (st === "not_installed") {
        return "<b>未检测到 OpenList：</b>本软件通过 OpenList（WebDAV）把资料备份到网盘。请在 fnOS 中安装并运行 OpenList，添加存储（如天翼云盘、WebDAV 等）并在 rclone.conf 中配置对应的 WebDAV remote；若你使用其他 rclone 支持的存储（S3、WebDAV 等），可忽略此提示。";
      }
      if (st === "not_running") {
        return "<b>OpenList 未运行：</b>已检测到 OpenList" + (ol.container ? "（" + esc(ol.container) + "）" : "") + "但当前未启动，请先启动 OpenList 后再配置云端目录。";
      }
      if (st === "no_storage") {
        return "<b>OpenList 尚未配置存储：</b>已检测到 OpenList 正在运行，但其中没有任何存储。请打开 OpenList 管理页面添加存储（如天翼云盘、WebDAV 等），并在 rclone.conf 中配置对应的 WebDAV remote。";
      }
      return "";
    }
    function renderEnv(env) {
      var html = envBannerHtml(env && env.openlist);
      setElBanner("envBanner", "warn", html);
      var eh = $("envHint");
      if (eh) {
        if (html) { eh.className = "cb-banner warn env-hint"; eh.innerHTML = html; eh.hidden = false; }
        else { eh.hidden = true; eh.innerHTML = ""; }
      }
    }

    function render(s) {
      state.data = s;
      if (!s || !s.ok) { $("stateText").textContent = "服务未连接"; return; }
      var st = s.state;
      var job = s.job;
      var cfg = s.config || {};

      // 状态胶囊 & 按钮
      var pill = $("statePill");
      pill.className = "cb-pill " + st;
      $("stateText").textContent = st === "running" ? "备份中" : (st === "paused" ? "已暂停" : "待机");
      $("btnStart").hidden = (st === "running");
      $("btnStart").textContent = (st === "paused") ? "继续备份" : "立即备份";
      $("btnPause").hidden = (st !== "running");
      $("btnStop").hidden = (st === "idle");
      ["btnStart", "btnPause", "btnStop"].forEach(function (id) { $(id).disabled = state.busy; });
      var mapsView = s.mappings || [];
      var enabledCount = 0;
      for (var ec = 0; ec < mapsView.length; ec++) { if (mapsView[ec].enabled) enabledCount++; }
      if (!enabledCount && st !== "paused") {
        $("btnStart").disabled = true;
        $("btnStart").title = "请先在「配置」中添加并保存备份目录映射";
      } else {
        $("btnStart").title = "";
      }
      var missingDirs = [];
      for (var mi = 0; mi < mapsView.length; mi++) {
        if (mapsView[mi].enabled && !mapsView[mi].exists) missingDirs.push(mapsView[mi].local);
      }
      var runningMapTotal = 0, runningMapPos = 0, runningMapName = "";
      if (isRunNow(job)) {
        for (var mj = 0; mj < mapsView.length; mj++) {
          var mvj = mapsView[mj];
          if (!mvj.enabled) continue;
          if (mvj.status === "failed" || mvj.status === "skipped") continue;
          runningMapTotal++;
          if (mvj.id === job.active_id) {
            runningMapPos = runningMapTotal;
            runningMapName = basename(mvj.local);
          }
        }
      }

      // 横幅
      if (!enabledCount && st !== "running") {
        setBanner("warn", "<span class=\"cb-banner-text\"><b>尚未配置备份目录映射：</b>首次使用必须先添加本地目录与云端目录的映射并保存，才能开始备份。</span><button class=\"btn sm cb-banner-btn\" type=\"button\" data-act=\"open-config\">打开配置</button>");
      } else if (missingDirs.length) {
        setBanner("danger", "<b>本地目录不存在：</b>" + esc(missingDirs.join("、")) + "，请检查磁盘/挂载或调整映射后再试。");
      } else if (s.legacy && s.legacy.available && s.legacy.running && st !== "running") {
        setBanner("warn", "<b>检测到旧备份容器 " + esc(s.legacy.name) + " 仍在运行。</b>点击「立即备份」后，本应用会自动停止它并取消其开机自启，由本应用接管后续备份。");
      } else if (st === "paused") {
        setBanner("info", "<b>备份已暂停。</b>已传完的文件进度已保留，定时任务暂停中；点击「继续备份」可断点续传，点击「停止」则取消暂停状态、等待下次定时。");
      } else {
        setBanner("", "");
      }

      // 概览
      var pending = s.pending || { files: 0, bytes: 0 };
      var local = s.local || { files: 0, bytes: 0, scan_ts: 0 };
      var pct = 0, doneTxt = "", remFiles = 0, remBytes = 0, speed = 0, eta = null;
      var isRun = st === "running" && job;
      var lr = s.last_run;
      var pausedRun = (st === "paused" && lr && lr.status === "paused" && lr.bytes_total > 0) ? lr : null;

      if (isRun) {
        pct = Number(job.percent || 0);
        doneTxt = "已传 " + fmtBytes(job.done_bytes) + " / " + fmtBytes(job.initial_bytes);
        remFiles = job.remaining_files;
        remBytes = job.remaining_bytes;
        speed = job.rt_speed || 0;
        eta = job.eta;
        $("ovSub").textContent = "任务 #" + job.run_id + " · " + (TRIGGER_TXT[job.trigger] || job.trigger) + "触发 · 开始于 " + fmtDateTime(job.started_at);
      } else if (pausedRun) {
        remFiles = pending.files;
        remBytes = pending.bytes;
        pct = Math.max(0, Math.min(100, 100 * Number(pausedRun.bytes_done || 0) / Number(pausedRun.bytes_total || 1)));
        doneTxt = "已传 " + fmtBytes(pausedRun.bytes_done) + " / " + fmtBytes(pausedRun.bytes_total);
        $("ovSub").textContent = "已暂停 · 进度已保留（" + fmtDateTime(pausedRun.started_at) + " 的任务）";
      } else {
        remFiles = pending.files;
        remBytes = pending.bytes;
        pct = (pending.files === 0) ? 100 : 0;
        doneTxt = (pending.files === 0) ? "已全部同步" : ("待传 " + fmtInt(pending.files) + " 个文件");
        $("ovSub").textContent = st === "paused" ? "已暂停 · 进度已保留" : "等待开始";
      }
      $("vPct").textContent = pct >= 100 ? "100%" : pct.toFixed(1) + "%";
      $("vPctNote").textContent = doneTxt;
      $("vRemFiles").textContent = fmtInt(remFiles);
      $("vRemFilesNote").textContent = isRun ? ("本次共 " + fmtInt(job.initial_files) + " 个，已完成 " + fmtInt(job.done_files)) : "相对上次成功备份的增量";
      $("vRemBytes").textContent = fmtBytes(remBytes);
      $("vRemBytesNote").textContent = isRun ? ("本次共 " + fmtBytes(job.initial_bytes)) : "按文件大小比对";
      $("vSpeed").textContent = isRun ? fmtSpeed(speed) : "—";
      $("vEta").textContent = isRun ? (remFiles === 0 ? "即将完成" : (eta === null || eta === undefined ? "估算中…" : "预计剩余 " + fmtDur(eta))) : "开始备份后实时更新";

      var fill = $("barFill");
      fill.style.width = Math.max(0, Math.min(100, pct)) + "%";
      fill.className = "cb-bar-fill" + (isRun ? " running" : "");

      var enabledMaps = [];
      for (var me = 0; me < mapsView.length; me++) { if (mapsView[me].enabled) enabledMaps.push(mapsView[me]); }
      var srcTxt;
      if (enabledMaps.length > 1) {
        srcTxt = "已启用 " + enabledMaps.length + " 条映射 · 共 " + fmtInt(local.files) + " 个文件 · " + fmtBytes(local.bytes);
      } else if (enabledMaps.length === 1) {
        srcTxt = "源目录 " + esc(enabledMaps[0].local) + " · " + fmtInt(local.files) + " 个文件 · " + fmtBytes(local.bytes);
      } else {
        srcTxt = "尚未配置备份映射";
      }
      if (local.scan_ts) srcTxt += "（扫描于 " + fmtHM(local.scan_ts) + "）";
      $("footSource").innerHTML = srcTxt;
      if (isRun) {
        var fr = "";
        if (runningMapTotal > 1) {
          fr = "映射 " + Math.max(1, runningMapPos) + "/" + runningMapTotal + (runningMapName ? " · " + runningMapName : "") + " · ";
        }
        $("footRight").textContent = fr + "已用时 " + fmtClock(job.elapsed) + " · 并发 " + (cfg.transfers || 3);
      } else if (s.last_run) {
        $("footRight").textContent = "上次备份 " + fmtDateTime(s.last_run.started_at) + "（" + (RUN_TXT[s.last_run.status] || s.last_run.status) + "）";
      } else {
        $("footRight").textContent = "尚未备份";
      }

      // 传输中列表
      var list = isRun ? (job.transferring || []) : [];
      $("activeCount").textContent = String(list.length);
      var al = $("activeList");
      if (!list.length) {
        al.innerHTML = "<div class=\"cb-empty\">" + (isRun ? "正在比对文件清单…" : "当前没有传输中的文件") + "</div>";
      } else {
        var html = "";
        for (var i = 0; i < list.length; i++) {
          var f = list[i];
          var fp = Math.max(0, Math.min(100, Number(f.percentage || 0)));
          html += "<div class=\"cb-af\">" +
            "<div class=\"cb-af-top\"><span class=\"cb-af-name\" title=\"" + esc(f.name) + "\">" + esc(basename(f.name)) + "</span>" +
            "<span class=\"cb-af-pct\">" + fp.toFixed(0) + "%</span></div>" +
            "<div class=\"cb-af-bar\"><i style=\"width:" + fp.toFixed(1) + "%\"></i></div>" +
            "<div class=\"cb-af-sub\"><span>" + fmtBytes(f.bytes) + " / " + fmtBytes(f.size) + "</span><span class=\"sp\">" + fmtSpeed(f.speed) + "</span></div>" +
            "</div>";
        }
        al.innerHTML = html;
      }

      // 记录
      renderRuns(s.runs || []);

      // 目录映射
      renderMaps(s);

      // 环境自检提示
      renderEnv(s.env);

      // 设置（用户没改过才回填）
      if (!state.settingsDirty) {
        $("setEnabled").checked = !!cfg.schedule_enabled;
        if (document.activeElement !== $("setTime")) $("setTime").value = cfg.schedule_time || "03:00";
        $("setTransfers").value = String(cfg.transfers || 3);
        if (cfg.transfers && $("setTransfers").value !== String(cfg.transfers)) {
          var op = document.createElement("option"); op.textContent = String(cfg.transfers); $("setTransfers").appendChild(op);
          $("setTransfers").value = String(cfg.transfers);
        }
        var wk = $("setWebhook");
        if (cfg.notify_webhook_set) wk.placeholder = "已设置：" + cfg.notify_webhook_masked + "（留空不修改）";
        else wk.placeholder = "未设置（留空不修改）";
        if (!state.webhookTouched) wk.value = "";
        $("btnClearHook").hidden = !cfg.notify_webhook_set;
      }
      // 下次运行文本
      var sch = s.schedule || {};
      var nr = $("nextRunText");
      if (!enabledCount) nr.textContent = "未配置备份映射 · 保存后生效";
      else if (!sch.enabled) nr.textContent = "已关闭 · 仅手动备份";
      else if (st === "paused") nr.textContent = "暂停中（继续备份后恢复）";
      else if (st === "running") nr.textContent = "本次结束后，下次 " + sch.time;
      else {
        var d = new Date((sch.next_run || 0) * 1000);
        var today = new Date();
        var sameDay = d.getFullYear() === today.getFullYear() && d.getMonth() === today.getMonth() && d.getDate() === today.getDate();
        nr.textContent = "下次 " + (sameDay ? "今天 " : (sch.next_run && (sch.next_run * 1000 - Date.now() < 36 * 3600 * 1000) ? "明天 " : (pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " "))) + fmtHM(sch.next_run);
      }
    }

    function renderRuns(runs) {
      var el = $("runs");
      if (!runs || !runs.length) { el.innerHTML = "<div class=\"cb-empty\">暂无记录</div>"; return; }
      var html = "<div class=\"cb-run head\"><div>开始时间</div><div>触发</div><div>状态</div><div class=\"col-hide\">文件</div><div class=\"col-hide\">大小</div></div>";
      for (var i = 0; i < runs.length; i++) {
        var r = runs[i];
        var dur = r.ended_at ? fmtDur(r.ended_at - r.started_at) : ("已运行 " + fmtDur((state.data.now || 0) - r.started_at));
        var sizeTxt = (r.status === "done") ? fmtBytes(r.bytes_done) : (fmtBytes(r.bytes_done) + " / " + fmtBytes(r.bytes_total));
        var detail = r.detail || [];
        var tipLines = [];
        if (r.error) tipLines.push(r.error);
        if (r.status === "done" && r.ended_at) tipLines.push("耗时 " + dur);
        for (var d = 0; d < detail.length; d++) {
          var dm = detail[d];
          tipLines.push((dm.local || dm.id || "") + " → " + (dm.remote || "") + "：" +
            (RUN_TXT[dm.status] || dm.status || "") + (dm.files_done ? (" · " + fmtInt(dm.files_done) + " 个") : "") +
            (dm.error ? (" · " + dm.error) : ""));
        }
        var trigTxt = esc(TRIGGER_TXT[r.trigger] || r.trigger || "—");
        if (detail.length > 1) trigTxt += " <span style=\"color:var(--text-muted)\">· " + detail.length + " 个目录</span>";
        html += "<div class=\"cb-run\" title=\"" + esc(tipLines.join("\n")) + "\">" +
          "<div>" + fmtDateTime(r.started_at) + "</div>" +
          "<div>" + trigTxt + "</div>" +
          "<div><span class=\"cb-rs " + esc(r.status) + "\">" + esc(RUN_TXT[r.status] || r.status) + "</span></div>" +
          "<div class=\"num col-hide\">" + fmtInt(r.files_done) + " 个</div>" +
          "<div class=\"num col-hide\" title=\"" + esc(sizeTxt) + "\">" + sizeTxt + "</div>" +
          "</div>";
      }
      el.innerHTML = html;
    }

    // ---------------- 备份目录映射 ----------------
    var DIR_SVG = "<svg width=\"17\" height=\"17\" viewBox=\"0 0 24 24\" fill=\"none\"><path d=\"M3.5 7.2a2 2 0 0 1 2-2h4.1l2 2.2h6.9a2 2 0 0 1 2 2v7.4a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2V7.2Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linejoin=\"round\"/></svg>";

    function setMapMsg(text, cls, sticky) {
      var el = $("saveMsg");
      if (!el) return;
      if (state.mappingMsgTimer) { clearTimeout(state.mappingMsgTimer); state.mappingMsgTimer = null; }
      el.className = "cb-save-msg" + (text ? " on" : "") + (cls ? " " + cls : "");
      el.textContent = text || "";
      if (text) {
        state.mappingMsgTimer = setTimeout(function () {
          el.className = "cb-save-msg";
          el.textContent = "";
          state.mappingMsgTimer = null;
        }, sticky ? 5000 : 2200);
      }
    }

    function updateMapButtons() {
      var running = isRunNow(state.data && state.data.job);
      var dirty = state.mappingDirty || state.settingsDirty || state.webhookTouched;
      $("btnSave").disabled = state.mapSaving || !dirty || (running && state.mappingDirty);
      $("btnAddMap").disabled = running || state.mapSaving;
      if (running) {
        $("mapsHint").textContent = "备份任务运行中：请先暂停或停止后再修改目录映射";
      } else if (!state.draft.length) {
        $("mapsHint").textContent = "尚未配置备份映射：首次使用请点击「＋ 添加映射」并保存";
      } else {
        $("mapsHint").textContent = "本地目录 → 云端目录，可添加多条；备份时按顺序逐条执行";
      }
    }

    function buildMapsHtml(draft, running) {
      if (!draft.length) {
        return "<div class=\"cb-map-empty\">尚未配置备份映射。首次使用必须添加：点击右上角「＋ 添加映射」，选择本地目录与对应的云端目录，点击底部「保存」后即可生效。</div>";
      }
      var dis = running ? " disabled" : "";
      var html = "";
      for (var i = 0; i < draft.length; i++) {
        var m = draft[i];
        var en = m.enabled !== false;
        html += "<div class=\"cb-map-row" + (en ? "" : " off") + "\" data-i=\"" + i + "\">" +
          "<label class=\"cb-switch\" title=\"" + (en ? "已启用" : "已停用") + "\"><input type=\"checkbox\" data-act=\"toggle\"" + (en ? " checked" : "") + dis + "><span class=\"cb-slider\"></span></label>" +
          "<div class=\"cb-map-fields\">" +
            "<div class=\"cb-map-field\"><span class=\"cb-map-tag\">本地</span>" +
              "<input class=\"cb-input cb-map-input\" type=\"text\" data-act=\"local\" value=\"" + esc(m.local || "") + "\" placeholder=\"/vol3/1000/照片\" spellcheck=\"false\" autocomplete=\"off\"" + dis + ">" +
              "<button class=\"btn sm cb-map-pick\" type=\"button\" data-act=\"pick-local\"" + dis + ">选择</button></div>" +
            "<span class=\"cb-map-arrow\" aria-hidden=\"true\">→</span>" +
            "<div class=\"cb-map-field\"><span class=\"cb-map-tag\">云端</span>" +
              "<input class=\"cb-input cb-map-input\" type=\"text\" data-act=\"remote\" value=\"" + esc(m.remote || "") + "\" placeholder=\"openlist:/189/mynas\" spellcheck=\"false\" autocomplete=\"off\"" + dis + ">" +
              "<button class=\"btn sm cb-map-pick\" type=\"button\" data-act=\"pick-remote\"" + dis + ">选择</button></div>" +
          "</div>" +
          "<button class=\"cb-map-del\" type=\"button\" data-act=\"del\" title=\"删除该映射\"" + dis + ">×</button>" +
          "<div class=\"cb-map-meta\"><div class=\"cb-map-status\"></div></div>" +
          "</div>";
      }
      return html;
    }

    function mapStatusInfo(d, mv, running) {
      if (!d.enabled) return { text: "已停用（不参与备份）", dot: "" };
      if (!mv || !d.id || !mv.id) return { text: "未保存 · 点击底部「保存」后生效", dot: "" };
      var st = mv.status || "idle";
      if (st === "running") {
        var t = "备份中 " + Number(mv.percent || 0).toFixed(1) + "% · 已传 " + fmtInt(mv.done_files) + "/" + fmtInt(mv.initial_files) + " 个";
        if (mv.rt_speed > 0) t += " · " + fmtSpeed(mv.rt_speed);
        return { text: t, dot: "running" };
      }
      if (st === "pending") return { text: "等待执行 · 剩余 " + fmtInt(mv.remaining_files) + " 个 / " + fmtBytes(mv.remaining_bytes), dot: "" };
      if (st === "done") {
        var dt = (mv.done_files > 0) ? ("已完成 · 本次传输 " + fmtInt(mv.done_files) + " 个 / " + fmtBytes(mv.done_bytes)) : "已完成 · 无新增文件";
        return { text: dt, dot: "done" };
      }
      if (st === "failed") return { text: "失败：" + (mv.error || "未知错误"), dot: "failed", fail: true };
      if (st === "paused") return { text: "已暂停 · 已传 " + fmtInt(mv.done_files) + "/" + fmtInt(mv.initial_files) + " 个", dot: "paused" };
      if (st === "stopped") return { text: "已停止 · 已传 " + fmtInt(mv.done_files) + "/" + fmtInt(mv.initial_files) + " 个", dot: "" };
      if (st === "skipped") return { text: "本次未执行（任务已暂停/停止）", dot: "" };
      if (st === "disabled") return { text: "已停用（不参与备份）", dot: "" };
      if (!mv.exists) return { text: "本地目录不存在", dot: "failed", fail: true };
      if (!mv.remaining_files && !mv.remaining_bytes) {
        if (mv.local_files > 0) return { text: "已是最新 · 本地 " + fmtInt(mv.local_files) + " 个 / " + fmtBytes(mv.local_bytes), dot: "done" };
        return { text: "本地目录为空或尚未扫描", dot: "" };
      }
      return { text: "待传 " + fmtInt(mv.remaining_files) + " 个 / " + fmtBytes(mv.remaining_bytes), dot: "" };
    }

    function renderMaps(s) {
      if (!s || !s.ok) return;
      var cfg = s.config || {};
      var running = isRunNow(s.job);
      var sig = mapsSig(cfg.mappings || []);
      if (!state.mappingDirty && state.mappingSig !== sig) {
        state.draft = cloneMaps(cfg.mappings || []);
        state.mappingSig = sig;
        state.mapDomSig = "";
      }
      var viewById = {};
      var mvList = s.mappings || [];
      for (var i = 0; i < mvList.length; i++) viewById[mvList[i].id] = mvList[i];

      var idsSig = state.draft.map(function (m) { return m.id || ""; }).join(",");
      var domSig = state.mappingSig + "|" + (running ? "r" : "i") + "|" + idsSig + "|" + state.draft.length;
      var list = $("mapList");
      if (state.mapDomSig !== domSig) {
        state.mapDomSig = domSig;
        list.innerHTML = buildMapsHtml(state.draft, running);
      }
      var rows = list.querySelectorAll(".cb-map-row");
      for (var k = 0; k < rows.length; k++) {
        var row = rows[k];
        var d = state.draft[k];
        if (!d) continue;
        row.classList.toggle("off", d.enabled === false);
        var stEl = row.querySelector(".cb-map-status");
        if (stEl) {
          var info = mapStatusInfo(d, viewById[d.id], running);
          stEl.className = "cb-map-status" + (info.fail ? " fail" : "");
          stEl.innerHTML = "<span class=\"cb-ms-dot" + (info.dot ? " " + info.dot : "") + "\"></span>" + esc(info.text);
          stEl.title = info.text;
        }
      }
      updateMapButtons();
    }

    function markMappingDirty() {
      state.mappingDirty = true;
      updateMapButtons();
      setMapMsg("有未保存的修改", "", false);
    }

    // ---------------- 配置抽屉 ----------------
    function lockPageScroll() {
      try { document.documentElement.classList.add("cb-scroll-lock"); } catch (e) { /* ignore */ }
    }
    function unlockPageScroll() {
      try { document.documentElement.classList.remove("cb-scroll-lock"); } catch (e) { /* ignore */ }
    }
    function discardConfigDraft() {
      var cfg = (state.data && state.data.config) || {};
      var saved = cfg.mappings || [];
      state.draft = cloneMaps(saved);
      state.mappingDirty = false;
      state.mappingSig = mapsSig(saved);
      state.mapDomSig = "";
      state.settingsDirty = false;
      state.webhookTouched = false;
      setMapMsg("", "", false);
    }
    function openConfig() {
      var ov = $("cfgMask");
      if (!ov) return;
      if (state.drawerOpen) return;
      state.drawerOpen = true;
      ov.hidden = false;
      $("cfgBody").scrollTop = 0;
      if (state.data) renderMaps(state.data);
      updateMapButtons();
      lockPageScroll();
      requestAnimationFrame(function () {
        requestAnimationFrame(function () { ov.classList.add("on"); });
      });
    }
    function closeConfig() {
      var ov = $("cfgMask");
      if (!ov) return;
      if (!state.drawerOpen) return;
      state.drawerOpen = false;
      ov.classList.remove("on");
      unlockPageScroll();
      discardConfigDraft();
      if (state.data) render(state.data);
      else updateMapButtons();
      setTimeout(function () {
        if (!state.drawerOpen) ov.hidden = true;
      }, 320);
    }

    // ---------------- 目录选择弹窗 ----------------
    function openPicker(kind, idx) {
      if (isRunNow(state.data && state.data.job)) return;
      var row = state.draft[idx];
      if (!row) return;
      var start = kind === "local" ? String(row.local || "").trim() : String(row.remote || "").trim();
      state.picker = { kind: kind, idx: idx, seq: 0, cur: null, loading: false, retryPath: "" };
      $("pickerTitle").textContent = kind === "local" ? "选择本地目录" : "选择云端目录";
      $("pickerRoots").hidden = true;
      $("pickerRoots").innerHTML = "";
      $("pickerMask").hidden = false;
      loadPicker(start);
    }
    function closePicker() {
      state.picker = null;
      $("pickerMask").hidden = true;
    }
    function renderPickerRoots(roots) {
      var box = $("pickerRoots");
      if (!roots || !roots.length) { box.hidden = true; box.innerHTML = ""; return; }
      var h = "";
      for (var i = 0; i < roots.length; i++) {
        h += "<button class=\"cb-chip\" type=\"button\" data-pick-root=\"" + esc(roots[i]) + "\" title=\"" + esc(roots[i]) + "\">" + esc(roots[i]) + "</button>";
      }
      box.innerHTML = h;
      box.hidden = false;
    }
    function renderPickerError(msg, r) {
      var pk = state.picker;
      if (!pk) return;
      var shownPath = (r && r.path) || (pk.kind === "remote" ? "云端目录" : "/");
      $("pickerPath").textContent = shownPath;
      $("pickerCur").textContent = "";
      $("pickerUp").disabled = true;
      $("pickerPick").disabled = true;
      pk.retryPath = shownPath;
      renderPickerRoots((r && r.roots) || []);
      $("pickerBody").innerHTML = "<div class=\"cb-modal-state err\">" + esc(msg) +
        "<div class=\"btns\" style=\"display:flex;justify-content:center;gap:8px;margin-top:10px\">" +
        "<button class=\"btn sm\" type=\"button\" data-pick=\"retry\">重试</button>" +
        "<button class=\"btn sm\" type=\"button\" data-pick=\"root\">" + (pk.kind === "local" ? "回到根目录" : "回到云端根目录") + "</button>" +
        "</div></div>";
    }
    function renderPicker(r) {
      var pk = state.picker;
      if (!pk) return;
      $("pickerPath").textContent = r.path || "/";
      $("pickerCur").textContent = "当前目录：" + (r.path || "/");
      $("pickerUp").disabled = !r.parent;
      $("pickerPick").disabled = false;
      renderPickerRoots(r.roots || []);
      var dirs = r.dirs || [];
      if (!dirs.length) {
        $("pickerBody").innerHTML = "<div class=\"cb-modal-state\">此目录下没有子目录，可直接点击下方「选择当前目录」。</div>";
        return;
      }
      var html = "";
      for (var i = 0; i < dirs.length; i++) {
        html += "<button class=\"cb-dir-item\" type=\"button\" data-pick-dir=\"" + esc(dirs[i].path) + "\">" +
          DIR_SVG + "<span class=\"dn\" title=\"" + esc(dirs[i].path) + "\">" + esc(dirs[i].name) + "</span><span class=\"chev\">›</span></button>";
      }
      if (r.truncated) html += "<div class=\"cb-modal-state\">子目录过多，仅显示前 500 个</div>";
      $("pickerBody").innerHTML = html;
      $("pickerBody").scrollTop = 0;
    }
    function loadPicker(path, isFallback) {
      var pk = state.picker;
      if (!pk) return;
      var seq = ++pk.seq;
      pk.loading = true;
      pk.cur = null;
      $("pickerBody").innerHTML = "<div class=\"cb-modal-state\">加载中…</div>";
      $("pickerPick").disabled = true;
      $("pickerUp").disabled = true;
      $("pickerCur").textContent = "";
      $("pickerPath").textContent = path || (pk.kind === "remote" ? "云端根目录" : "/");
      var url = pk.kind === "local"
        ? "api/cloudbackup/browse/local?path=" + encodeURIComponent(path || "")
        : "api/cloudbackup/browse/remote?path=" + encodeURIComponent(path || "");
      api(url, undefined, { timeout: 30000 }).then(function (r) {
        if (!state.picker || state.picker !== pk || seq !== pk.seq) return;
        pk.loading = false;
        if (!r || !r.ok) {
          if (!isFallback) {
            if (pk.kind === "local" && path && path !== "/") { loadPicker("/", true); return; }
            if (pk.kind === "remote" && path) { loadPicker("", true); return; }
          }
          renderPickerError((r && r.error) || "读取目录失败", r || {});
          return;
        }
        pk.cur = r;
        renderPicker(r);
      });
    }

    // ---------------- 趋势图 ----------------
    var chart = $("chart");

    function cssVar(name, fb) {
      try {
        var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        if (v) return v;
      } catch (e) { /* ignore */ }
      return fb;
    }
    function rgbaOf(color, alpha) {
      color = String(color || "").trim();
      var m = /^#([0-9a-fA-F]{6})$/.exec(color);
      if (m) {
        var h = m[1];
        return "rgba(" + parseInt(h.slice(0, 2), 16) + "," + parseInt(h.slice(2, 4), 16) + "," + parseInt(h.slice(4, 6), 16) + "," + alpha + ")";
      }
      m = /^#([0-9a-fA-F]{3})$/.exec(color);
      if (m) {
        var h3 = m[1];
        return "rgba(" + parseInt(h3[0] + h3[0], 16) + "," + parseInt(h3[1] + h3[1], 16) + "," + parseInt(h3[2] + h3[2], 16) + "," + alpha + ")";
      }
      return color;
    }

    function fetchTrend() {
      if (!shouldPoll()) return Promise.resolve();
      var p = "api/cloudbackup/trend?minutes=" + state.range;
      if (state.data && state.data.job && state.data.state === "running" && state.range <= 30) {
        // 30 分钟视图只看本次运行，避免和旧任务混在一起
        p += "&run_id=" + state.data.job.run_id;
      }
      return api(p).then(function (r) {
        if (r && r.ok) { state.trend = r.points || []; drawChart(); }
      });
    }

    function drawChart() {
      if (!chart) return;
      var box = chart.parentElement;
      var W = box.clientWidth || 600, H = box.clientHeight || 230;
      var dpr = window.devicePixelRatio || 1;
      chart.width = Math.round(W * dpr);
      chart.height = Math.round(H * dpr);
      var ctx = chart.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);

      var pts = state.trend || [];
      var empty = $("chartEmpty");
      if (!pts.length) { empty.hidden = false; return; }
      empty.hidden = true;

      var cLine = cssVar("--accent", "#3b82f6");
      var cBase = rgbaOf(cssVar("--border-strong", "#3d444d"), .85);
      var cGrid = rgbaOf(cssVar("--border", "#30363d"), .55);
      var cText = cssVar("--text-muted", "#9099a3");
      var cBgCard = cssVar("--bg-card", "#1a2029");

      var padL = 72, padR = 14, padT = 14, padB = 28;
      var pw = W - padL - padR, ph = H - padT - padB;
      var hasTime = typeof pts[0][0] === "number";
      var xs = pts.map(function (p) { return p[0]; });
      var ys = pts.map(function (p) { return Number(p[1]) || 0; });
      var minX = xs[0], maxX = xs[xs.length - 1];
      if (maxX === minX) maxX = minX + 1;

      var maxY = Math.max.apply(null, ys);
      if (maxY <= 0) maxY = 1;
      // 取整刻度
      var unitName = maxY >= 1073741824 ? "GiB/s" : (maxY >= 1048576 ? "MiB/s" : "KiB/s");
      var div = maxY >= 1073741824 ? 1073741824 : (maxY >= 1048576 ? 1048576 : 1024);
      var maxU = maxY / div;
      var step = Math.pow(10, Math.floor(Math.log(maxU) / Math.LN10));
      var nice = [1, 2, 2.5, 5, 10];
      var mul = 10;
      for (var k = 0; k < nice.length; k++) { if (maxU / step <= nice[k] * 1.02) { mul = nice[k]; break; } }
      var topU = step * mul;
      while (topU < maxU) topU += step * mul;
      var topY = topU * div;

      function X(t) { return padL + (t - minX) / (maxX - minX) * pw; }
      function Y(v) { return padT + ph - Math.min(1, v / topY) * ph; }

      // 网格 & y 轴标签
      ctx.font = "11px -apple-system,\"PingFang SC\",sans-serif";
      ctx.textBaseline = "middle";
      var gridN = 4;
      for (var g = 0; g <= gridN; g++) {
        var gy = padT + ph - g / gridN * ph;
        ctx.strokeStyle = g === 0 ? cBase : cGrid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, Math.round(gy) + 0.5);
        ctx.lineTo(padL + pw, Math.round(gy) + 0.5);
        ctx.stroke();
        var uv = topU * g / gridN;
        ctx.fillStyle = cText;
        ctx.textAlign = "right";
        ctx.fillText((uv >= 10 ? uv.toFixed(0) : uv.toFixed(1)) + " " + unitName, padL - 8, gy);
      }

      // x 轴时间标签
      var ticks = 4;
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillStyle = cText;
      for (var t = 0; t <= ticks; t++) {
        var tv = minX + (maxX - minX) * t / ticks;
        var tx = X(tv);
        if (tx < padL + 22) ctx.textAlign = "left";
        else if (tx > padL + pw - 22) ctx.textAlign = "right";
        else ctx.textAlign = "center";
        var label;
        if (hasTime) {
          var dd = new Date(tv * 1000);
          if (state.range > 360) {
            label = pad(dd.getMonth() + 1) + "-" + pad(dd.getDate()) + " " + pad(dd.getHours()) + ":" + pad(dd.getMinutes());
          } else if (state.range <= 30) {
            label = pad(dd.getHours()) + ":" + pad(dd.getMinutes()) + ":" + pad(dd.getSeconds());
          } else {
            label = pad(dd.getHours()) + ":" + pad(dd.getMinutes());
          }
        } else label = String(t);
        ctx.fillText(label, tx, padT + ph + 9);
      }

      // 面积 + 折线
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, padT - 2, pw, ph + 4);
      ctx.clip();

      function path() {
        ctx.beginPath();
        for (var i = 0; i < pts.length; i++) {
          var px = X(xs[i]), py = Y(ys[i]);
          if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
        }
      }
      if (pts.length > 1) {
        // 渐变面积
        var grad = ctx.createLinearGradient(0, padT, 0, padT + ph);
        grad.addColorStop(0, rgbaOf(cLine, .26));
        grad.addColorStop(0.65, rgbaOf(cLine, .08));
        grad.addColorStop(1, rgbaOf(cLine, 0));
        path();
        var lastX = X(xs[xs.length - 1]);
        var firstX = X(xs[0]);
        ctx.lineTo(lastX, padT + ph);
        ctx.lineTo(firstX, padT + ph);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();

        path();
        ctx.strokeStyle = cLine;
        ctx.lineWidth = 1.8;
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        ctx.stroke();
      }
      // 末端圆点
      var lx = X(xs[xs.length - 1]), ly = Y(ys[ys.length - 1]);
      ctx.beginPath();
      ctx.arc(lx, ly, 3.4, 0, Math.PI * 2);
      ctx.fillStyle = cLine;
      ctx.fill();
      ctx.beginPath();
      ctx.arc(lx, ly, 6.5, 0, Math.PI * 2);
      ctx.fillStyle = rgbaOf(cLine, .18);
      ctx.fill();
      ctx.restore();

      // 悬停点
      if (state.hoverIdx >= 0 && state.hoverIdx < pts.length) {
        var hx = X(xs[state.hoverIdx]), hy = Y(ys[state.hoverIdx]);
        ctx.strokeStyle = rgbaOf(cLine, .35);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hx, padT);
        ctx.lineTo(hx, padT + ph);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(hx, hy, 3.6, 0, Math.PI * 2);
        ctx.fillStyle = cBgCard;
        ctx.fill();
        ctx.strokeStyle = cLine;
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      chart._geo = { padL: padL, padT: padT, ph: ph, padB: padB, pw: pw, minX: minX, maxX: maxX, topY: topY, pts: pts, xs: xs, ys: ys, W: W, H: H };
    }

    function hideTip() {
      if (state.hoverIdx !== -1) { state.hoverIdx = -1; drawChart(); }
      $("chartTip").classList.remove("on");
    }

    // ---------------- 日志 ----------------
    function loadLog() {
      if (!state.logOpen || !shouldPoll()) return;
      api("api/cloudbackup/log?lines=120").then(function (r) {
        if (!r || !r.ok) return;
        var box = $("logBox");
        var nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
        box.textContent = (r.lines && r.lines.length) ? r.lines.join("\n") : "（暂无日志）";
        if (nearBottom) box.scrollTop = box.scrollHeight;
      });
    }

    // ---------------- 操作按钮 ----------------
    function doAction(kind, path, confirmTxt) {
      if (state.busy) return;
      if (confirmTxt && !window.confirm(confirmTxt)) return;
      state.busy = true;
      var btnMap = { start: "btnStart", pause: "btnPause", stop: "btnStop" };
      var btn = $(btnMap[kind] || "btnStart");
      var oldTxt = btn.textContent;
      btn.disabled = true;
      if (kind === "pause") btn.textContent = "暂停中…";
      if (kind === "stop") btn.textContent = "停止中…";
      if (kind === "start") btn.textContent = "启动中…";
      api(path, {}, { timeout: 30000 }).then(function (r) {
        if (!r || !r.ok) notify((r && r.error) || "操作失败", "err");
      }).then(function () {
        state.busy = false;
        btn.textContent = oldTxt;
        refresh();
      });
    }

    // ---------------- 事件绑定 ----------------
    function bind() {
      $("mapList").addEventListener("input", function (ev) {
        var el = ev.target;
        var act = el.getAttribute("data-act");
        if (act !== "local" && act !== "remote") return;
        var row = el.closest(".cb-map-row");
        if (!row) return;
        var i = Number(row.getAttribute("data-i"));
        if (!state.draft[i]) return;
        state.draft[i][act] = el.value;
        markMappingDirty();
      });
      $("mapList").addEventListener("change", function (ev) {
        var el = ev.target;
        if (el.getAttribute("data-act") !== "toggle") return;
        var row = el.closest(".cb-map-row");
        if (!row) return;
        var i = Number(row.getAttribute("data-i"));
        if (!state.draft[i]) return;
        state.draft[i].enabled = !!el.checked;
        row.classList.toggle("off", !el.checked);
        markMappingDirty();
        renderMaps(state.data);
      });
      $("mapList").addEventListener("click", function (ev) {
        var el = ev.target.closest("[data-act]");
        if (!el) return;
        var act = el.getAttribute("data-act");
        if (act === "del") {
          if (isRunNow(state.data && state.data.job)) return;
          var row = el.closest(".cb-map-row");
          var i = row ? Number(row.getAttribute("data-i")) : -1;
          if (i < 0 || !state.draft[i]) return;
          state.draft.splice(i, 1);
          state.mappingDirty = true;
          state.mapDomSig = "";
          renderMaps(state.data);
          setMapMsg("有未保存的修改", "", false);
        } else if (act === "pick-local") {
          openPicker("local", Number(el.closest(".cb-map-row").getAttribute("data-i")));
        } else if (act === "pick-remote") {
          openPicker("remote", Number(el.closest(".cb-map-row").getAttribute("data-i")));
        }
      });

      $("btnAddMap").addEventListener("click", function () {
        if (isRunNow(state.data && state.data.job)) return;
        if (state.draft.length >= 50) { setMapMsg("最多 50 条映射", "err", true); return; }
        state.draft.push({ id: "", local: "", remote: "", enabled: true });
        state.mappingDirty = true;
        state.mapDomSig = "";
        renderMaps(state.data);
        setMapMsg("有未保存的修改", "", false);
        var rows = $("mapList").querySelectorAll(".cb-map-row");
        if (rows.length) {
          var inp = rows[rows.length - 1].querySelector("input[data-act=\"local\"]");
          if (inp) inp.focus();
        }
      });

      $("btnConfig").addEventListener("click", openConfig);

      // 顶部「使用要求」标识（v1.2.75）：悬停展开、点击固定、移出/Esc/点外面收起
      (function () {
        var req = $("cbReq"), btn = $("cbReqBtn"), pop = $("cbReqPop");
        if (!req || !btn || !pop) return;
        var hideTimer = null, pinned = false;
        function show(on) {
          if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
          if (on) {
            pop.hidden = false;
            req.classList.add("open");
            btn.setAttribute("aria-expanded", "true");
          } else {
            req.classList.remove("open");
            btn.setAttribute("aria-expanded", "false");
            pop.hidden = true;
            pinned = false;
          }
        }
        req.addEventListener("mouseenter", function () { show(true); });
        req.addEventListener("mouseleave", function () {
          if (pinned) return;
          hideTimer = setTimeout(function () { show(false); }, 180);
        });
        btn.addEventListener("focus", function () { show(true); });
        btn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          if (pinned && req.classList.contains("open")) { show(false); return; }
          pinned = true;
          show(true);
        });
        document.addEventListener("click", function (ev) {
          if (!req.contains(ev.target)) show(false);
        });
        document.addEventListener("keydown", function (ev) {
          if (ev.key === "Escape" && req.classList.contains("open")) show(false);
        });
      })();

      $("banner").addEventListener("click", function (ev) {
        var b = ev.target.closest("[data-act=\"open-config\"]");
        if (b) openConfig();
      });
      $("cfgClose").addEventListener("click", closeConfig);
      $("cfgDone").addEventListener("click", closeConfig);
      $("cfgMask").addEventListener("click", function (ev) {
        if (ev.target === $("cfgMask")) closeConfig();
      });

      // 目录选择
      $("pickerBody").addEventListener("click", function (ev) {
        var pk = state.picker;
        if (!pk) return;
        var b = ev.target.closest("[data-pick]");
        if (b) {
          var act = b.getAttribute("data-pick");
          if (act === "retry") loadPicker(pk.retryPath || "", false);
          else if (act === "root") loadPicker(pk.kind === "local" ? "/" : "", true);
          return;
        }
        var d = ev.target.closest("[data-pick-dir]");
        if (d) loadPicker(d.getAttribute("data-pick-dir"), false);
      });
      $("pickerRoots").addEventListener("click", function (ev) {
        var c = ev.target.closest("[data-pick-root]");
        if (!c || !state.picker) return;
        loadPicker(c.getAttribute("data-pick-root"), true);
      });
      $("pickerUp").addEventListener("click", function () {
        var pk = state.picker;
        if (!pk || !pk.cur || !pk.cur.parent) return;
        loadPicker(pk.cur.parent, false);
      });
      $("pickerReload").addEventListener("click", function () {
        var pk = state.picker;
        if (!pk) return;
        loadPicker(pk.cur ? pk.cur.path : "", false);
      });
      $("pickerPick").addEventListener("click", function () {
        var pk = state.picker;
        if (!pk || !pk.cur || pk.loading) return;
        var row = state.draft[pk.idx];
        if (!row) { closePicker(); return; }
        row[pk.kind] = pk.cur.path;
        state.mappingDirty = true;
        state.mapDomSig = "";
        closePicker();
        renderMaps(state.data);
        setMapMsg("有未保存的修改", "", false);
      });
      $("pickerClose").addEventListener("click", closePicker);
      $("pickerCancel").addEventListener("click", closePicker);
      $("pickerMask").addEventListener("click", function (ev) {
        if (ev.target === $("pickerMask")) closePicker();
      });
      document.addEventListener("keydown", function (ev) {
        if (ev.key !== "Escape") return;
        if (state.picker) closePicker();
        else if (state.drawerOpen) closeConfig();
      });

      // 趋势图交互
      if (chart) {
        chart.addEventListener("mousemove", function (ev) {
          var geo = chart._geo;
          if (!geo) return;
          var rect = chart.getBoundingClientRect();
          var mx = ev.clientX - rect.left;
          if (mx < geo.padL - 6 || mx > geo.padL + geo.pw + 6) { hideTip(); return; }
          var ratio = Math.max(0, Math.min(1, (mx - geo.padL) / geo.pw));
          var targetX = geo.minX + ratio * (geo.maxX - geo.minX);
          var best = 0, bestD = Infinity;
          for (var i = 0; i < geo.xs.length; i++) {
            var d = Math.abs(geo.xs[i] - targetX);
            if (d < bestD) { bestD = d; best = i; }
          }
          state.hoverIdx = best;
          drawChart();
          var tip = $("chartTip");
          var d2 = new Date(geo.xs[best] * 1000);
          tip.textContent = pad(d2.getHours()) + ":" + pad(d2.getMinutes()) + ":" + pad(d2.getSeconds()) + " · " + fmtSpeed(geo.ys[best]);
          var tx = Math.max(70, Math.min(geo.W - 70, geo.padL + (geo.xs[best] - geo.minX) / (geo.maxX - geo.minX) * geo.pw));
          var ty = Math.max(40, geo.padT + geo.ph * (1 - Math.min(1, geo.ys[best] / geo.topY)));
          tip.style.left = tx + "px";
          tip.style.top = ty + "px";
          tip.classList.add("on");
        });
        chart.addEventListener("mouseleave", hideTip);
      }
      $("rangeTabs").addEventListener("click", function (ev) {
        var b = ev.target.closest("button[data-min]");
        if (!b) return;
        state.range = Number(b.getAttribute("data-min"));
        var all = $("rangeTabs").querySelectorAll("button");
        for (var i = 0; i < all.length; i++) all[i].classList.toggle("on", all[i] === b);
        fetchTrend();
      });

      $("btnLog").addEventListener("click", function () {
        state.logOpen = !state.logOpen;
        $("logBox").hidden = !state.logOpen;
        $("btnLog").textContent = state.logOpen ? "收起" : "展开";
        if (state.logOpen) { loadLog(); if (!state.logTimer) state.logTimer = setInterval(loadLog, 3000); }
        else if (state.logTimer) { clearInterval(state.logTimer); state.logTimer = null; }
      });

      $("btnStart").addEventListener("click", function () { doAction("start", "api/cloudbackup/start"); });
      $("btnPause").addEventListener("click", function () { doAction("pause", "api/cloudbackup/pause", "暂停备份？当前正在上传的文件会被中止，已传完的文件会保留，之后可继续备份。"); });
      $("btnStop").addEventListener("click", function () {
        var st = state.data && state.data.state;
        doAction("stop", "api/cloudbackup/stop", st === "paused" ? "停止并退出暂停状态？（已传进度保留）" : "停止本次备份？（已传完的文件保留，下次定时/手动会断点续传）");
      });

      // 设置保存
      ["setEnabled", "setTime", "setTransfers"].forEach(function (id) {
        $(id).addEventListener("change", function () { state.settingsDirty = true; updateMapButtons(); });
        $(id).addEventListener("input", function () { state.settingsDirty = true; updateMapButtons(); });
      });
      $("setWebhook").addEventListener("input", function () { state.webhookTouched = true; state.settingsDirty = true; updateMapButtons(); });
      $("btnClearHook").addEventListener("click", function () {
        $("setWebhook").value = "";
        state.webhookTouched = true;
        state.settingsDirty = true;
        $("setWebhook").placeholder = "保存后清除（留空不修改）";
        updateMapButtons();
      });
      $("btnSave").addEventListener("click", function () {
        if (state.mapSaving) return;
        var running = isRunNow(state.data && state.data.job);
        var doMaps = state.mappingDirty;
        var doSet = state.settingsDirty || state.webhookTouched;
        if (!doMaps && !doSet) return;
        if (doMaps && running) {
          setMapMsg("备份任务运行中，请先暂停或停止后再保存目录映射", "err", true);
          return;
        }
        var payload = {};
        if (doMaps) {
          payload.mappings = state.draft.map(function (m) {
            return { id: m.id || "", local: String(m.local || "").trim(), remote: String(m.remote || "").trim(), enabled: m.enabled !== false };
          });
        }
        if (doSet || !doMaps) {
          payload.schedule_enabled = $("setEnabled").checked;
          payload.schedule_time = $("setTime").value || "03:00";
          payload.transfers = Number($("setTransfers").value || 3);
          if (state.webhookTouched) {
            payload.notify_webhook = $("setWebhook").value.trim();
          }
        }
        state.mapSaving = true;
        updateMapButtons();
        api("api/cloudbackup/settings", payload).then(function (r) {
          state.mapSaving = false;
          if (!r || !r.ok) {
            setMapMsg((r && r.error) || "保存失败", "err", true);
            updateMapButtons();
            return;
          }
          if (doMaps) {
            state.mappingDirty = false;
            state.mappingSig = "";
            state.mapDomSig = "";
          }
          if (doSet || !doMaps) {
            state.settingsDirty = false;
            state.webhookTouched = false;
          }
          if (r.config && state.data) state.data.config = r.config;
          setMapMsg("已保存", "", false);
          refresh();
        });
      });

      window.addEventListener("resize", function () {
        if (panelActive()) drawChart();
      });
    }

    // ---------------- 轮询 ----------------
    function refresh() {
      if (!panelActive()) return Promise.resolve();
      return api("api/cloudbackup/status").then(function (s) {
        if (!panelActive()) return;
        render(s);
        schedulePoll(s);
      });
    }
    function schedulePoll(s) {
      var want = (s && s.state === "running") ? 1500 : 5000;
      if (want !== state.pollMs) {
        state.pollMs = want;
        if (state.pollTimer) clearInterval(state.pollTimer);
        state.pollTimer = setInterval(refresh, state.pollMs);
      }
      var wantTrend = (s && s.state === "running") ? 3000 : 20000;
      if (wantTrend !== state.trendMs) {
        state.trendMs = wantTrend;
        if (state.trendTimer) clearInterval(state.trendTimer);
        state.trendTimer = setInterval(fetchTrend, state.trendMs);
      }
    }
    function tickRefresh() {
      if (!shouldPoll()) return;
      refresh();
    }
    function tickTrend() {
      if (!shouldPoll()) return;
      fetchTrend();
    }

    function ensure() {
      if (state.started) return;
      state.started = true;
      bind();
      refresh().then(function () { fetchTrend(); });
      state.pollTimer = setInterval(tickRefresh, state.pollMs);
      state.trendTimer = setInterval(tickTrend, state.trendMs);
    }

    return { ensure: ensure };
  }

  try {
    window.FnHubCloudBackup = init();
  } catch (e) {
    /* 模块初始化失败不能拖垮整个页面 */
    try { console.error("[cloud-backup] init failed:", e); } catch (e2) { /* ignore */ }
  }
})();
