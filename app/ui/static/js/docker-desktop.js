/* =============================================================================
 * 🧰 系统工具 —— Docker 应用发布桌面
 *
 * 能力：列出 NAS 上的 Docker 容器（运行中 + 已停止都列出），选择其一发布到
 *       飞牛桌面（后端生成 fnOS 子应用包 → 应用中心安装 → 桌面自动建图标）。
 *
 * 设计约束：
 *   - 后端返回 {success, available, items:[...]}；available=false 时要显示
 *     明确原因（Docker 未运行 / 命令不存在），不能白屏。
 *   - 每个请求都要有超时 + 兜底（复用 app.js 的 api()，它已带 AbortController）。
 *   - 端口可手工改（多端口容器时主端口不一定是第一个）。
 * ========================================================================== */
(function () {
  'use strict';

  /* 🔴🔴🔴 v1.2.8：外网 URL 说明文案的**唯一出处**。
     ⚠️ 规则 1（默认值只改一处）：这两段文案以前在两个地方各写了一份
        字面量（渲染处 + onExtUrlInput 里），改一处漏一处 ⇒ 说法自相矛盾。
     ⇒ 抽成常量，两处共用。
     语义变化（v1.2.8）：桌面**只留一个图标**，外网 URL 不再生成第二个图标，
        而是承载页在运行时按**浏览器地址**自动分流时使用。 */
  var EXT_HINT_BASE =
    '桌面只生成**一个**图标：打开后按浏览器地址自动判断 —— ' +
    '内网访问则直连容器端口，外网访问则用上面填的外网 URL。' +
    '外网 URL 留空时，仅内网可用（外网访问会提示“外网访问未配置”）。';

  /* 相对路径：页面 URL 形如 /cgi/ThirdParty/fnhub/index.cgi/ 或 /app/fnhub/
     → 'api/xxx' 会正确落到 index.cgi 之下（与 app.js 的 api('config') 同源）。 */
  var loaded = false;
  var loading = false;
  /* 🔴 v1.1.95：被排队等待补跑的刷新请求（详见 load() 里的注释） */
  var loadPending = false;

  function $(sel) { return document.querySelector(sel); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  /* 轻量提示：优先用 app.js 的 toast，挂不上就退回 alert */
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

  function stateClass(state) {
    var s = (state || '').toLowerCase();
    if (s === 'running') return 'ok';
    if (s === 'exited' || s === 'created' || s === 'dead') return 'stop';
    if (s === 'restarting' || s === 'paused') return 'warn';
    return 'idle';
  }

  function stateText(state) {
    var s = (state || '').toLowerCase();
    if (s === 'running') return '运行中';
    if (s === 'exited') return '已停止';
    if (s === 'created') return '已创建';
    if (s === 'restarting') return '重启中';
    if (s === 'paused') return '已暂停';
    if (s === 'dead') return '已退出';
    return state || '未知';
  }

  function portsText(item) {
    var ps = item.ports || [];
    if (!ps.length) return '';
    return ps.map(function (p) {
      var s = (p.public ? p.public : '—') + '→' + (p.private || '—') + '/' + (p.type || 'tcp');
      /* 🔴 v1.1.96：host 网络模式没有 Docker 端口映射，
         端口是「实测进程监听」或「容器声明」来的 ⇒ 标注来源，
         不能让人误以为 Docker 做了端口转发。 */
      if (p.source === 'listen') return s + '（实测监听）';
      if (p.source === 'exposed') return s + '（容器声明）';
      return s;
    }).join('，');
  }

  /* 🔴 v1.2.21：已发布应用的「外网地址」展示行。
     老板需求：「Docker 应用发布后在列表中显示所配置的外网地址。」

     设计取舍（按老板的极简偏好，锁死字面范围，不加多余功能）：
       · 只**显示**，不加统计、不加图表、不加开关。
       · 有地址 ⇒ 显示地址（可点击在新标签页打开 + 可复制）。
       · 没地址 ⇒ 明确写「未配置」，让老板一眼知道缺什么
         （而不是留空让人猜）。

     ⚠️ 为什么用 <a> 而不是纯文本：
       外网地址的真实用途就是「拿这个地址从外网访问」⇒ 直接可点最省事。
       target=_blank + rel=noopener ⇒ 不影响 FnHub 自身窗口。
       ★ 只做「显示」这一件事：按老板「简单≠简陋、功能按字面锁死」的偏好，
         **不擅自加复制按钮 / 二维码 / 跳转历史等增值功能**。 */
  function extAddrRow(url) {
    var u = (url || '').trim();
    if (!u) {
      return '<div class="di-ext-addr dim">外网地址：未配置</div>';
    }
    /* 🔴 防御：只渲染 http/https。
       数据源是**已安装壳的 ui/external_url 文件**（老板可能手工改过），
       后端 normalize_external_url 已限 http/https，但前端渲染前
       再挡一道 ⇒ 防止 javascript: 之类的伪协议被做成可点链接。
       非 http(s) ⇒ 按「未配置」处理（不显示成可点链接）。 */
    var low = u.toLowerCase();
    if (low.indexOf('http://') !== 0 && low.indexOf('https://') !== 0) {
      return '<div class="di-ext-addr dim">外网地址：未配置</div>';
    }
    return '<div class="di-ext-addr">' +
      '<span class="di-ext-addr-label">外网地址</span>' +
      '<a class="di-ext-addr-url" href="' + esc(u) + '" target="_blank" rel="noopener"' +
      ' title="' + esc(u) + '">' + esc(u) + '</a>' +
      '</div>';
  }

  function render(items, hidden) {
    var box = $('#dockerAppList');
    if (!box) return;
    /* 🔴 v1.1.97：被隐藏的辅助组件容器 —— 折叠成一行小字说明，
       可展开看具体是哪些、为什么被隐藏（透明度优先，不藏得莫名其妙）。 */
    var hiddenHtml = '';
    if (hidden && hidden.length) {
      var rows = hidden.map(function (h) {
        return '<li><span class="di-h-name">' + esc(h.name || '(未命名)') +
          '</span>' +
          '<span class="di-h-img">' + esc(h.image || '') + '</span>' +
          '<span class="di-h-reason">' + esc(h.reason || '辅助组件') + '</span></li>';
      }).join('');
      hiddenHtml = '<details class="di-hidden-box"><summary>已隐藏 ' +
        hidden.length + ' 个辅助组件容器（不是可独立打开的应用）</summary>' +
        '<ul>' + rows + '</ul></details>';
    }
    if (!items.length) {
      box.innerHTML = hiddenHtml +
        '<div class="empty"><span class="ic">🐳</span>' +
        '未发现任何 Docker 应用<br>请先在 Docker 管理中创建容器</div>';
      return;
    }
    box.innerHTML = items.map(function (it) {
      var name = it.name || '(未命名)';
      var p = it.suggestPort || 0;
      var published = !!it.published;
      /* 🔴🔴🔴 v1.2.3：发布形态下拉**已下线**。
         老板 2026-12-04 拍板：只保留一条链路 —— 桌面入口直连容器端口
         （fnOS 原生 type=url + protocol/port/fnDomain，内外网自动分流），
         同源网关形态（改写上游 HTML/JS/CSS 加前缀 ⇒ 污染 SPA 路由基准
         ⇒ 白屏 + 地址栏跳 @init）彻底删除。
         ⇒ 下拉、说明文案、mode 透传全部移除；用户只需填端口 +（可选）外网 URL。 */
      return '' +
        '<div class="docker-item' + (published ? ' published' : '') + '" data-cid="' + esc(it.id) + '">' +
          '<div class="di-main">' +
            '<div class="di-title">' +
              '<span class="di-state ' + stateClass(it.state) + '"></span>' +
              '<span class="di-name">' + esc(name) + '</span>' +
              (published ? '<span class="di-badge">已在桌面</span>' : '') +
            '</div>' +
            '<div class="di-meta">' +
              '<span class="di-image" title="' + esc(it.image) + '">' + esc(it.image || '未知镜像') + '</span>' +
              '<span class="di-state-txt">' + esc(stateText(it.state)) + '</span>' +
              (it.status ? '<span class="di-status">' + esc(it.status) + '</span>' : '') +
            '</div>' +
            (portsText(it)
              ? '<div class="di-ports">端口：' + esc(portsText(it)) + '</div>'
              : '<div class="di-ports dim">未检测到端口，请手动填写端口后再发布</div>') +
            /* 🔴 v1.2.21：已发布的应用 —— 显示**已配置的外网地址**。
               老板需求：「Docker 应用发布后在列表中显示所配置的外网地址。」

               为什么只在 published 时显示：
                 · 未发布时下方已有「外网 URL」输入框（可编辑）⇒ 再显示一遍是重复。
                 · 已发布时输入框被隐藏 ⇒ 老板**看不到自己录了什么** ⇒ 这才是缺口。

               为什么放在 .di-main 里（跟端口行同级）：
                 外网地址可能很长 ⇒ 放 .di-action 会撑爆该 flex 容器的内在尺寸
                 ⇒ 窄屏反向溢出把按钮挤出可视区（规则 80 同款坑）。
                 放 .di-main 内 ⇒ 独占一行、跨整卡宽度、可正常省略。

               🔴 跨源/长文本安全：URL 走 esc() 转义；再叠加 CSS 的
                  overflow-wrap:anywhere ⇒ 超长 URL 也不会撑破卡片。 */
            (published ? extAddrRow(it.externalUrl) : '') +
          '</div>' +
          '<div class="di-action">' +
            /* 🔴 v1.1.96：端口输入框**始终渲染**。
               老实现只在 suggestPort > 0 时才渲染输入框，且 p === 0 时
               把「发布到桌面」按钮永久 disabled ⇒ host 网络模式的容器
               （Docker 不做端口映射）根本没法发布。
               现在：没探测到端口时给空输入框让用户手填，
               填了就能发布。 */
            '<span class="di-port-label">端口</span>' +
            '<input class="di-port" type="number" min="1" max="65535" ' +
              'placeholder="' + (p ? String(p) : '必填') + '" ' +
              'value="' + (p ? p : '') + '"' +
              (published ? ' disabled' : '') + '>' +
            (published
              ? '<span class="di-done">已在桌面</span>' +
                '<button class="btn sm ghost" data-refresh="' + esc(it.pkgName || '') + '">' +
                '更新入口</button>' +
                '<button class="btn sm ghost" data-unpublish="' + esc(it.pkgName || '') + '">' +
                '撤下</button>'
              : '<button class="btn sm primary" data-publish="' + esc(name) + '">' +
                '发布到桌面</button>') +
          '</div>' +
          /* 🔴🔴🔴 v1.2.3：外网 URL 录入行。
             为什么**放在 .di-action 外面**（.docker-item 的直接子元素）：
             URL 文本很长，放在 .di-action 这个 flex 容器里会让它的
             **内在尺寸**被撑爆 ⇒ 窄屏下整行反向溢出，「发布到桌面」
             按钮被挤出可视区（规则 80 同款坑）。
             提到卡片层后独占一行、跨整卡宽度，控件行也能正常收缩。

             🔴🔴🔴 v1.2.8：语义变了 —— 外网 URL 不再生成**第二个图标**，
             而是承载页在运行时按浏览器地址自动分流时使用（一个图标）。
             ⚠️ 但「放在 .di-action 外面」的位置**不变**（同款 flex 撑爆坑）。 */
          (published ? '' :
            '<div class="di-ext-row">' +
              '<span class="di-ext-label">外网 URL</span>' +
              '<input class="di-ext-url" type="text" ' +
                'placeholder="https://你的域名/路径（可选）" ' +
                'value="' + esc(it.externalUrl || '') + '" ' +
                'autocomplete="off" spellcheck="false">' +
            '</div>') +
          (published ? '' :
            '<div class="di-ext-hint">' + EXT_HINT_BASE + '</div>') +
        '</div>';
    }).join('') + hiddenHtml;

    /* 🔴 v1.2.3：外网 URL 输入框 → 实时校验并给出混合内容警告 */
    var extBoxes = box.querySelectorAll('.di-ext-url');
    for (var i = 0; i < extBoxes.length; i++) {
      extBoxes[i].addEventListener('input', onExtUrlInput);
    }
  }

  /* v1.2.3：外网 URL 的前端校验（与后端 normalize_external_url 同口径）。
     ⚠️ 关键事实（2026-12-04 实机 + Chrome 无头实测）：
        fnOS 桌面窗口顶层**恒为 HTTPS**（nginx 80/443/580 全 302 → :5443 ssl）
        ⇒ iframe 内嵌明文 HTTP 会被浏览器按「混合内容」拦截。
     ⇒ 用 http:// 的外网 URL 在这里就明说，不能让老板发完才发现打不开。 */
  function checkExtUrl(raw) {
    var s = String(raw || '').trim();
    if (!s) return { ok: true, level: '', msg: '' };
    s = s.replace(/：/g, ':').replace(/／/g, '/');
    if (s.toLowerCase().indexOf('www.') === 0 && s.toLowerCase().indexOf('://') < 0) {
      s = 'https://' + s;
    }
    if (s.toLowerCase().indexOf('http://') === 0) {
      return { ok: false, level: 'err',
        msg: 'http:// 会被浏览器按混合内容拦截（桌面窗口本身是 HTTPS），请改用 https://' };
    }
    if (s.toLowerCase().indexOf('https://') !== 0) {
      return { ok: false, level: 'err',
        msg: '必须以 http:// 或 https:// 开头（以 www. 开头会自动补 https://）' };
    }
    var rest = s.split('://')[1] || '';
    var host = rest.split('/')[0].split('?')[0].split('#')[0];
    if (!host) return { ok: false, level: 'err', msg: '缺少主机名' };
    if (/\s/.test(s)) return { ok: false, level: 'err', msg: '不能包含空格' };
    return { ok: true, level: 'ok', msg: '已识别为 https 外网地址' };
  }

  function onExtUrlInput(e) {
    var inp = e && e.target;
    if (!inp || !inp.classList) return;
    var item = inp.closest ? inp.closest('.docker-item') : null;
    if (!item) return;
    var hint = item.querySelector('.di-ext-hint');
    if (!hint) return;
    var base = EXT_HINT_BASE;
    var r = checkExtUrl(inp.value);
    hint.classList.remove('ok', 'err');
    if (!r.msg) {
      hint.textContent = base;
      return;
    }
    hint.classList.add(r.level);
    hint.textContent = base + ' ⚠️ ' + r.msg;
  }

  function setStatus(text) {
    var el = $('#dockerStatusLine');
    if (el) el.textContent = text;
  }

  /* 🔴🔴🔴 v1.2.30：加载中的**进度反馈 + 自动重试**。

     老板实测（2026-12-10）：「很多时候打开都加载不出来，需要刷新一下才行」。

     已定位的根因（后端侧已修，见 docker_desktop._inspect_many 与
     fnhub_server 的短 TTL 缓存）：/api/docker/apps 要跑 `docker ps` +
     N 次 docker inspect + 一次 psql，实机耗时 3~25 秒。

     ⇒ 前端侧补三样，让「慢」与「坏」在 UI 上可区分：
       ① 加载中显示**已用秒数**（用户知道它在跑，不是死了）
       ② 失败后**自动重试 2 次**（间隔递增，覆盖 Docker daemon 抖动）
       ③ 失败态给一个**「重试」按钮**（不用用户去顶部找「刷新列表」）
     */
  var LOAD_RETRY_MAX = 2;          /* 自动重试次数（不含首次） */
  var LOAD_RETRY_BASE = 1200;      /* 首次重试间隔 ms（后续翻倍） */
  var loadTimer = null;            /* 进度计时器句柄 */
  var loadStartedAt = 0;           /* 本次加载开始时刻 */
  var loadAttempt = 0;             /* 第几次尝试（0 = 首次） */

  function stopLoadTicker() {
    if (loadTimer) { clearInterval(loadTimer); loadTimer = null; }
  }

  function startLoadTicker() {
    stopLoadTicker();
    loadStartedAt = Date.now();
    loadTimer = setInterval(function () {
      var el = $('#dockerStatusLine');
      if (!el) { stopLoadTicker(); return; }
      var sec = Math.floor((Date.now() - loadStartedAt) / 1000);
      var base = '正在读取 Docker 应用列表…';
      if (loadAttempt > 0) base = '正在重试读取 Docker 应用列表…';
      el.textContent = base + '（已用 ' + sec + ' 秒）';
    }, 1000);
  }

  function renderLoadError(msg, canRetry) {
    var box = $('#dockerAppList');
    if (!box) return;
    box.innerHTML = '<div class="empty err"><span class="ic">⚠️</span>' +
      esc(msg) + '<br><span class="dim">请确认 Docker 服务已启动</span>' +
      (canRetry
        ? '<br><button type="button" class="btn sm" id="btnDockerRetry" ' +
          'style="margin-top:10px">重试</button>'
        : '') +
      '</div>';
    var btn = $('#btnDockerRetry');
    if (btn) {
      btn.addEventListener('click', function () {
        loadAttempt = 0;
        load();
      });
    }
  }

  function load() {
    /* ⚠️🔴 v1.1.95 修复「发布成功但列表不刷新」：
       原来的守卫是 `if (loading) return;` —— 发布成功后会 setTimeout(load,1200)
       重新拉列表；若那一刻正好有一次 load() 在飞行中（首次加载还没回来），
       这次重拉会被**静默丢弃** ⇒ 用户点了「发布到桌面」，按钮变成「已发布」，
       但「已在桌面」徽标和「撤下」按钮永远不出现（实测要等 4 秒才出现，
       而不少情况下根本不出现）。
       正解：排队而不是丢弃 —— 有请求在飞就记一个 pending 标志，
       当前请求结束后自动补跑一次。 */
    if (loading) { loadPending = true; return; }
    loading = true;
    loadPending = false;
    startLoadTicker();
    var box = $('#dockerAppList');
    if (box && !box.querySelector('.docker-item')) {
      box.innerHTML = '<div class="loading"><span class="spin"></span> ' +
        '正在读取 Docker 应用列表…</div>';
    }
    api('api/docker/apps', { timeout: 25000 }).then(function (r) {
      loading = false;
      stopLoadTicker();
      if (!r || r.success === false) {
        var msg = (r && (r.error || r.message)) || '读取失败';
        /* 🔴 v1.2.30：自动重试。Docker daemon 偶发卡住时，
           第二次往往就成功了（daemon 已热身）—— 这正是老板说的
           「刷新一下才行」⇒ 干脆由程序自动做这件事。 */
        if (loadAttempt < LOAD_RETRY_MAX) {
          loadAttempt++;
          var wait = LOAD_RETRY_BASE * loadAttempt;
          setStatus('读取失败：' + msg + '（' + wait / 1000 + ' 秒后自动重试）');
          if (box) {
            box.innerHTML = '<div class="loading"><span class="spin"></span> ' +
              esc(msg) + '，正在自动重试…</div>';
          }
          setTimeout(load, wait);
          return;
        }
        setStatus('读取失败：' + msg);
        renderLoadError(msg, true);
        /* 🔴 v1.2.30：失败后把 loaded 复位 ——
           否则用户离开「系统工具」标签再回来时 ensure() 不会重新加载
           （loaded=true ⇒ 直接跳过）⇒ 页面一直停在失败态，
           必须手动点「刷新列表」。这正是老板说的「要刷新一下才行」。 */
        loaded = false;
        return;
      }
      loadAttempt = 0;
      var items = r.items || [];
      var running = 0;
      items.forEach(function (i) { if (i.state === 'running') running++; });
      /* 🔴 v1.1.97：辅助组件容器已被后端过滤（老板要求
         「不是真实应用的容器就不要呈现了」）⇒ 如实告知被隐藏了几个，
         别让用户以为容器凭空消失。 */
      var hidden = r.hidden || [];
      var hiddenNote = hidden.length
        ? '，已隐藏 ' + hidden.length + ' 个辅助组件容器'
        : '';
      setStatus('共 ' + items.length + ' 个 Docker 应用（运行中 ' + running +
        '，已停止 ' + (items.length - running) + '）' + hiddenNote);
      render(items, hidden);
      /* 🔴 补跑被排队的那次刷新（发布成功后触发的重拉就在这里） */
      if (loadPending) { loadPending = false; setTimeout(load, 0); }
    }).catch(function (e) {
      loading = false;
      stopLoadTicker();
      var msg = (e && e.message ? e.message : e);
      if (loadAttempt < LOAD_RETRY_MAX) {
        loadAttempt++;
        var wait2 = LOAD_RETRY_BASE * loadAttempt;
        setStatus('读取失败：' + msg + '（' + wait2 / 1000 + ' 秒后自动重试）');
        setTimeout(load, wait2);
        return;
      }
      setStatus('读取失败：' + msg);
      renderLoadError(msg, true);
      loaded = false;
      if (loadPending) { loadPending = false; setTimeout(load, 0); }
    });
  }

  function publish(name, btn) {
    var item = btn.closest ? btn.closest('.docker-item') : null;
    var portInput = item ? item.querySelector('.di-port') : null;
    var port = portInput ? parseInt(portInput.value, 10) : 0;
    /* 🔴 v1.1.96：端口为空时**直接拦下**并给出可执行的提示。
       老实现把 port 传成 undefined 发给后端 → 后端自己挑一个端口，
       在 host 网络模式下又会挑错（挑不到就报「没有暴露端口」）。
       现在：必须显式填端口才允许发布。 */
    if (!(port > 0) || port > 65535) {
      setStatus('请先填写「' + name + '」的端口号再发布');
      notify('请先填写端口号', 'err');
      if (portInput) {
        portInput.focus();
        portInput.classList.add('di-port-err');
        setTimeout(function () {
          portInput.classList.remove('di-port-err');
        }, 1600);
      }
      return;
    }
    /* 🔴🔴🔴 v1.2.3：外网 URL（可选）。
       · 留空 ⇒ 只用内网直连（外网访问时承载页会明确提示「外网访问未配置」）
       · 填 https://xxx ⇒ 承载页在**外网访问**时内嵌该地址（不再生成第二个图标）
       ⚠️ http:// 会被浏览器按混合内容拦截（桌面窗口顶层恒为 HTTPS）
          ⇒ 这里直接拦下并说清楚，不让老板发完才发现打不开。 */
    var extInput = item ? item.querySelector('.di-ext-url') : null;
    var extUrl = extInput ? String(extInput.value || '').trim() : '';
    if (extUrl) {
      var chk = checkExtUrl(extUrl);
      if (!chk.ok) {
        setStatus('外网 URL 有问题：' + chk.msg);
        notify('外网 URL 有问题：' + chk.msg, 'err');
        if (extInput) {
          extInput.focus();
          extInput.classList.add('di-port-err');
          setTimeout(function () {
            extInput.classList.remove('di-port-err');
          }, 1600);
        }
        return;
      }
    }
    var orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = '发布中…';
    setStatus('正在发布「' + name + '」到桌面（直连端口' +
      (extUrl ? '，内外网自动切换' : '，仅内网') + '），请稍候…');

    api('api/docker/publish', {
      method: 'POST',
      body: { container: name, port: port, externalUrl: extUrl },
      timeout: 180000
    }).then(function (r) {
      if (r && r.success) {
        btn.textContent = '已发布';
        setStatus((r.message || '发布成功'));
        notify((r.message || '发布成功'), 'ok');
        /* 🔴 v1.1.95：立刻重新拉列表，让「已在桌面」标记刷新。
           旧实现是 setTimeout(load, 1200) —— 固定等 1.2 秒，
           加上后端安装耗时，用户要等 4 秒以上才看到徽标（实测），
           期间界面像卡住了一样。改成「立刻拉 + 有请求在飞就排队补跑」。 */
        load();
      } else {
        btn.disabled = false;
        btn.textContent = orig;
        var msg = (r && (r.error || r.message)) || '发布失败';
        setStatus('发布失败：' + msg);
        notify('发布失败：' + msg, 'err');
      }
    }).catch(function (e) {
      btn.disabled = false;
      btn.textContent = orig;
      var msg = (e && e.message) || '发布失败';
      setStatus('发布失败：' + msg);
      notify('发布失败：' + msg, 'err');
    });
  }

  /* 🔴 v1.2.0：更新桌面入口。
     壳应用内部带着一份网关代理，主应用升级修好代理后，
     已安装的壳仍是旧的 ⇒ 桌面图标点开会白屏/样式丢失。
     这个按钮把落后的壳重新生成并安装（不动 Docker 容器与数据）。 */
  function refreshEntry(pkg, btn) {
    if (!pkg) return;
    var orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = '更新中…';
    setStatus('正在更新「' + pkg + '」的桌面入口…');
    api('api/docker/refresh', {
      method: 'POST',
      body: { pkgName: pkg },
      timeout: 180000
    }).then(function (r) {
      btn.disabled = false;
      btn.textContent = orig;
      var msg = (r && (r.message || r.error)) || '更新完成';
      if (r && r.success) {
        setStatus(msg);
        notify(msg, 'ok');
      } else {
        setStatus('更新失败：' + msg);
        notify('更新失败：' + msg, 'err');
      }
      load();
    }).catch(function (e) {
      btn.disabled = false;
      btn.textContent = orig;
      var msg = (e && e.message) || '更新失败';
      setStatus('更新失败：' + msg);
      notify('更新失败：' + msg, 'err');
    });
  }

  function unpublish(pkg, btn) {
    if (!pkg) return;
    if (!window.confirm('确定撤下「' + pkg + '」的桌面入口吗？\n' +
      '只移除桌面图标与应用中心条目，不会删除同名的 Docker 容器与其数据。')) {
      return;
    }
    var orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = '撤下中…';
    setStatus('正在撤下「' + pkg + '」的桌面入口…');
    api('api/docker/unpublish', {
      method: 'POST',
      body: { pkgName: pkg },
      timeout: 120000
    }).then(function (r) {
      if (r && r.success) {
        setStatus(r.message || '撤下成功');
        notify(r.message || '撤下成功', 'ok');
        /* 🔴 v1.1.95：同 publish —— 立刻刷新，去掉固定延迟 */
        load();
      } else {
        btn.disabled = false;
        btn.textContent = orig;
        var msg = (r && (r.error || r.message)) || '撤下失败';
        setStatus('撤下失败：' + msg);
        notify('撤下失败：' + msg, 'err');
      }
    }).catch(function (e) {
      btn.disabled = false;
      btn.textContent = orig;
      var msg = (e && e.message) || '撤下失败';
      setStatus('撤下失败：' + msg);
      notify('撤下失败：' + msg, 'err');
    });
  }

  function bind() {
    var btn = $('#btnDockerRefresh');
    if (btn && !btn.__bound) {
      btn.__bound = true;
      btn.addEventListener('click', function () { load(); });
    }
    var box = $('#dockerAppList');
    if (box && !box.__bound) {
      box.__bound = true;
      box.addEventListener('click', function (e) {
        var t = e.target;
        if (!t || !t.getAttribute) return;
        var pkg = t.getAttribute('data-unpublish');
        if (pkg) { unpublish(pkg, t); return; }
        /* 🔴 v1.2.0：更新桌面入口（重发落后的壳） */
        var refreshPkg = t.getAttribute('data-refresh');
        if (refreshPkg) { refreshEntry(refreshPkg, t); return; }
        var name = t.getAttribute('data-publish');
        if (name) { publish(name, t); }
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
  window.FnHubDockerDesktop = { ensure: ensure, reload: function () { loaded = true; load(); } };
})();
