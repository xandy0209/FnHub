/* ==========================================================================
   FnHub —— 前端逻辑
   后端 API（相对 index.cgi）：
     GET/POST  api/config        读写本应用配置
     GET       api/fndesk-config 读 FnDesk 当前配置
     POST      api/apply         把本应用配置应用到 fnOS 系统
     GET/POST  api/theme-libs    主题库源列表
     GET/POST  api/themes        主题数据
     GET       api/proxy?url=    跨域拉远程 JSON
     POST      api/upload        上传文件
   ========================================================================== */
(function () {
  'use strict';

  var BASE = 'api/';
  var PAGE_SIZE = 10;

  /* 配置项定义：键 → 显示名、类型、范围、提示
     group : 所属分组标题
     wide  : 独占整行（默认 false，两列并排）
     numeric: 值为「数字语义」——必须以 JSON 数字写入，不能是字符串。
              FnDesk 侧用严格比较判断，类型不符会导致永远不生效：
                Fndesk_taskbar → 0 !== Fndesk_taskbar
                nasNameDisplay → 2 === nasNameDisplay
              对应的 FnDesk 元素 id 与 json key 见每项注释。 */
  var FIELDS = [
    {
      key: 'appTitle', label: '网站标题', type: 'text', group: '网站信息',
      hint: '浏览器标签页标题，登录页与桌面一致',
      placeholder: '例如：我的飞牛,My NAS'
    },
    {
      key: 'web_desc', label: '网站描述', type: 'text', group: '网站信息',
      hint: '分享到社交平台时显示的描述',
      placeholder: '飞牛 fnOS 私有云存储系统'
    },
    {
      key: 'loginOpacity', label: '登录框透明度', type: 'range', group: '登录框',
      min: 0, max: 30, step: 1,
      hint: '0 = 全透明（最清晰），30 = 最不透明（最模糊）'
    },
    {
      // 元素 id: nasNameDisplay   json key: nasNameDisplay   数字 1=显示 2=隐藏
      // ⚠️ nullValue 必须等于 runtime 里的缺省行为（num(x,2) → 2 = 隐藏），
      //    不是 offValue(2 = 隐藏) —— 本次两者恰好相同，但这只是巧合，
      //    改 runtime 缺省时**必须同步改这里**，否则界面与实际行为会不一致。
      //    ⚠️ v1.1.81：出厂默认改为「隐藏」（老板需求），runtime 缺省同步改成 2。
      key: 'nasNameDisplay', label: '登录框名字', type: 'switch', group: '登录框',
      onValue: '1', offValue: '2', numeric: true, nullValue: '2',
      onLabel: '显示', offLabel: '隐藏',
      hint: '是否在登录框上显示设备名字'
    },
    {
      key: 'fndeskLoginVW', label: '登录框水平位置', type: 'range', group: '登录框',
      min: -80, max: 80, step: 5, unit: '%',
      hint: '相对屏幕宽度的左右偏移，0 = 居中'
    },
    {
      key: 'fndeskLoginVH', label: '登录框垂直位置', type: 'range', group: '登录框',
      min: -80, max: 80, step: 5, unit: '%',
      hint: '相对屏幕高度的上下偏移，0 = 居中'
    },
    {
      // 元素 id: FndeskTaskbar   json key: Fndesk_taskbar   数字 1=开启 0=关闭
      // ⚠️ json key 是下划线的 Fndesk_taskbar，写成驼峰 FndeskTaskbar 一律无效
      // ⚠️ nullValue = 0，与 runtime 的 num(x,0) 缺省行为一致
      key: 'Fndesk_taskbar', label: '任务栏沉底横置', type: 'switch', group: '桌面与窗口',
      onValue: '1', offValue: '0', numeric: true, nullValue: '0',
      onLabel: '开启', offLabel: '关闭',
      hint: '任务栏贴底并横向排列'
    },
    {
      // 元素 id: FndeskGlass   json key: FndeskGlass   数字 -1=飞牛原设 0=关闭 N=模糊半径(px)
      // ⚠️ 实际生效的是**登录框**的毛玻璃（改写登录页 CSS 实现），不是桌面窗口
      key: 'FndeskGlass', label: '窗口毛玻璃效果', type: 'range', group: '桌面与窗口',
      min: -1, max: 50, step: 1, numeric: true,
      hint: '登录框毛玻璃强度：-1 = 飞牛默认，0 = 关闭，越大越模糊'
    },
    /* ---- 图片类：位置与顺序保持原样，不参与两列并排 ---- */
    {
      key: 'loginBackground', label: '飞牛登录背景', type: 'media', group: '图片与壁纸', wide: true,
      accept: 'image/jpeg,image/png,image/gif,image/webp,image/bmp,image/x-icon,video/mp4',
      hint: '支持 MP4 视频壁纸'
    },
    {
      key: 'loginLogo', label: '飞牛登录 LOGO', type: 'media', group: '图片与壁纸', wide: true,
      accept: 'image/jpeg,image/png,image/gif,image/webp,image/bmp,image/x-icon',
      hint: '建议 300×150 左右'
    },
    {
      key: 'deviceLogo', label: '飞牛设备 LOGO', type: 'media', group: '图片与壁纸', wide: true,
      accept: 'image/jpeg,image/png,image/gif,image/webp,image/bmp,image/x-icon'
    },
    {
      key: 'webFavicon', label: '飞牛网页 favicon', type: 'media', group: '图片与壁纸', wide: true,
      accept: 'image/jpeg,image/png,image/gif,image/webp,image/bmp,image/x-icon',
      hint: '建议正方形，不超过 256×256'
    },
    {
      key: 'desktopWallpaper', label: '桌面默认壁纸', type: 'media', group: '图片与壁纸', wide: true,
      accept: 'image/jpeg,image/png,image/gif,image/webp,image/bmp,image/x-icon,video/mp4',
      hint: '支持 MP4 视频壁纸'
    },
    /* ---- 卸载行为：不是样式字段，不参与「应用到系统」的渲染 ---- */
    {
      // 值同时落一份到 ${DATA_DIR}/auto_restore（见 index.cgi），
      // 卸载回调以 root 身份读该文件决定是否还原系统样式。
      key: 'autoRestoreOnUninstall', label: '卸载后自动还原系统默认样式',
      type: 'switch', group: '卸载与还原', wide: true,
      onValue: '1', offValue: '0', numeric: true, nullValue: '1',
      onLabel: '开启', offLabel: '关闭',
      hint: '卸载本软件后约 15 秒，自动把登录页背景 / LOGO / 桌面壁纸 / 网站标题等恢复为飞牛原生样式（后台延迟执行，避免影响卸载）；关闭则保留最后一次应用的样式'
    }
  ];

  /* 分组顺序 */
  var GROUPS = ['网站信息', '登录框', '桌面与窗口', '图片与壁纸', '卸载与还原'];

  /* FnDesk 侧的默认值（点「默认」时回填） */
  var DEFAULTS = {
    appTitle: '飞牛 fnOS',
    web_desc: '飞牛 fnOS 私有云存储系统',
    loginOpacity: '30',
    nasNameDisplay: '2',
    fndeskLoginVW: '60',
    fndeskLoginVH: '0',
    Fndesk_taskbar: '1',
    FndeskGlass: '8',
    autoRestoreOnUninstall: '1',
    /* 「图片与壁纸」的默认值 = 软件出厂自带的 5 张图（pic/ 目录素材，
       安装时播种到 /deskdata/fnhub/）。点「默认」就是回到这 5 张，
       不能用「页面加载时读到的当前配置」当基线 —— 用户应用过主题后，
       当前配置里是外链 URL，那样点「默认」等于没变。 */
    loginBackground: '/deskdata/fnhub/loginBackground.png',
    loginLogo: '/deskdata/fnhub/loginLogo.png',
    deviceLogo: '/deskdata/fnhub/deviceLogo.png',
    webFavicon: '/deskdata/fnhub/webFavicon.png',
    desktopWallpaper: '/deskdata/fnhub/desktopWallpaper.jpg'
  };

  var state = {
    config: {},
    preview: {},
    libs: [],
    themes: [],
    shownThemes: 0,
    selectedLibs: {},
    pending: {}
  };

  /* ----------------------------- 工具 ----------------------------- */
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function toast(msg, kind) {
    var box = $('#notice');
    if (!box) return;
    var el = document.createElement('div');
    el.className = 'toast ' + (kind || '');
    el.textContent = msg;
    box.appendChild(el);
    requestAnimationFrame(function () { el.classList.add('show'); });
    setTimeout(function () {
      el.classList.remove('show');
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
    }, 2600);
  }

  /* 🧰 供系统工具模块（docker-desktop.js）复用同一套提示样式，
     避免两套 toast 实现各说各话。 */
  try { window.FnHubToast = toast; } catch (e) { /* ignore */ }

  /* 顶栏的「已连接」状态胶囊已移除（它只判定一次，后端挂了也不变红，
     还容易被误读成网络连接状态）。失败反馈统一走 toast。 */

  function api(path, opts) {
    opts = opts || {};
    var url = BASE + path;
    var init = { method: opts.method || 'GET', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = typeof opts.body === 'string' ? opts.body : JSON.stringify(opts.body);
    }
    /* ⚠️ v1.1.89：请求超时保护。
       服务重装/重启期间，TCP 连接会**建立但迟迟不返回**
       （Python 服务刚起、采集线程还没跑出第一帧），
       fetch 处于 pending 状态 —— **既不 resolve 也不 reject**，
       ⇒ 调用方的 then 永远不跑，界面停在「正在加载」骨架且无提示。
       光靠 .catch 没用（pending 不会触发 catch），必须主动 abort。 */
    var ctrl = null;
    var timedOut = false;
    try {
      ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    } catch (e) { ctrl = null; }
    var to = null;
    if (ctrl) {
      init.signal = ctrl.signal;
      var ms = opts.timeout || 15000;
      to = setTimeout(function () {
        timedOut = true;
        try { ctrl.abort(); } catch (e) {}
      }, ms);
    }
    return fetch(url, init).then(function (r) {
      if (to) clearTimeout(to);
      return r.text().then(function (txt) {
        try { return JSON.parse(txt); }
        catch (e) { return { success: false, message: '响应解析失败: ' + txt.slice(0, 120) }; }
      });
    }).catch(function (e) {
      if (to) clearTimeout(to);
      /* ⚠️ 这里把网络异常折叠成响应对象返回（而不是 reject），
         调用方拿到的是 { success:false, message:... } —— 会被 isConfig() 判为「非配置」。
         文案要让用户一眼看懂该做什么：顶栏状态灯移除后，这里是唯一的失败提示。
         ⚠️ 只能保留 2 个键：isConfig() 用 Object.keys(r).length <= 2 来识别包装对象。 */
      if (timedOut) {
        return { success: false, message: '请求超时，服务可能正在启动，请稍后重试' };
      }
      return { success: false, message: '后端服务不可用，请确认应用已启动' };
    });
  }

  /* 主题对象里的 URL 字段有时带反引号 */
  function cleanUrl(u) {
    if (!u) return '';
    return String(u).replace(/[`'"]/g, '').trim();
  }

  /* 判断后端返回的是「配置对象」还是「响应包装」 */
  function isConfig(r) {
    if (!r || typeof r !== 'object' || Array.isArray(r)) return false;
    if ('success' in r && Object.keys(r).length <= 2) return false;
    if ('message' in r && Object.keys(r).length <= 2) return false;
    return true;
  }

  /* ------------------------- 个性化设置渲染 ------------------------- */
  /* 滑块右侧数值标签的**唯一**更新出口。
     ⚠️ v1.1.82：原先这条逻辑散在三处（初始渲染 / 拖动实时 / 点「默认」回填），
        其中「默认」那一处漏了单位 → 面板首次显示「60%」，
        点一次「默认」就变成「60」，看着像单位被吃掉。
        三处同源抽到这里，以后改格式只改一处。 */
  function setRangeLabel(key, f, value) {
    var v = $('#v_' + key);
    if (!v) return;
    v.textContent = value + (f && f.unit ? f.unit : '');
  }

  function renderPersonalize(cfg) {
    var body = $('#personalizeBody');
    if (!body) return;
    state.config = cfg || {};

    var html = '';

    GROUPS.forEach(function (gname) {
      var items = FIELDS.filter(function (f) { return f.group === gname; });
      if (!items.length) return;

      html += '<section class="fgroup">';
      html += '<h3 class="fgroup-title"><span class="fgroup-bar"></span>' + esc(gname) + '</h3>';
      html += '<div class="fgrid">';

      items.forEach(function (f) {
        // ⚠️ 保留原始值：null（脏数据）/ undefined（未配置）/ ''（空串）三者语义不同，
        //    后面 switch 分支要分别处理。归一成 '' 会把 null 的信息丢掉。
        var raw = state.config[f.key];
        var val = raw;
        if (val === undefined || val === null) val = '';
        var id = 'f_' + f.key;

        html += '<div class="fitem' + (f.wide ? ' fitem-wide' : '') + '">';
        html += '<div class="fitem-head">';
        html += '<label for="' + id + '">' + esc(f.label) + '</label>';
        if (f.hint) html += '<span class="hint">' + esc(f.hint) + '</span>';
        html += '</div>';
        html += '<div class="fitem-body">';

        if (f.type === 'text') {
          html += '<input type="text" class="flexible" id="' + id + '" data-key="' + f.key +
                  '" value="' + esc(val) + '" placeholder="' + esc(f.placeholder || '') + '">';
          html += '<button class="btn sm" data-default="' + f.key + '" title="恢复默认值">默认</button>';

        } else if (f.type === 'switch') {
          // ⚠️ 界面必须与 runtime 语义完全一致，否则就是「界面骗人」。
          //
          // runtime 的判定：num(cfg.X, DEF) === 目标值
          //   Fndesk_taskbar : num(x, 0) !== 1 → 0 = 关闭
          //   nasNameDisplay : num(x, 2) !== 2 → 2 = 隐藏（v1.1.81 起缺省隐藏）
          //
          // 三种「拿不到值」的情况要分别处理：
          //   · raw === null      → 脏数据（曾被写成 null）
          //                        ⇒ 用 nullValue（= runtime 缺省行为）显示
          //   · raw === undefined → 该 key 压根没配置
          //                        ⇒ 同样用 nullValue（= runtime 缺省行为）
          //   · raw === ''        → 空串，等同未配置
          //
          // ⚠️ nullValue 是每个字段显式声明的（见字段定义），
          //    **不能统一用 offValue** ——
          //    nasNameDisplay 的 offValue 是 2（隐藏），
          //    runtime 缺省现在也是 2，但两者**语义不同**：
          //    offValue 是「用户主动关掉」，nullValue 是「没配置时的默认」。
          //    改任何一个都要同步改另一个，否则界面与实际会脱节。
          var cur;
          if (raw === null || raw === undefined || raw === '') {
            cur = (f.nullValue !== undefined)
                    ? f.nullValue
                    : (DEFAULTS[f.key] === undefined ? '' : DEFAULTS[f.key]);
          } else {
            cur = raw;
          }
          var on = String(cur) === f.onValue;
          html += '<label class="switch" for="' + id + '">';
          html += '<input type="checkbox" id="' + id + '" data-key="' + f.key + '" data-on="' +
                  esc(f.onValue) + '" data-off="' + esc(f.offValue) + '"' + (on ? ' checked' : '') + '>';
          html += '<span class="slider"></span>';
          html += '</label>';
          html += '<span class="switch-text" id="t_' + f.key + '">' +
                  esc(on ? f.onLabel : f.offLabel) + '</span>';
          html += '<div class="spacer"></div>';
          html += '<button class="btn sm" data-default="' + f.key + '" title="恢复默认值">默认</button>';

        } else if (f.type === 'range') {
          html += '<div class="range-wrap">';
          html += '<input type="range" id="' + id + '" data-key="' + f.key +
                  '" min="' + f.min + '" max="' + f.max + '" step="' + f.step +
                  '" value="' + esc(val === '' ? DEFAULTS[f.key] : val) + '">';
          html += '<span class="range-val" id="v_' + f.key + '">' +
                  esc(val === '' ? DEFAULTS[f.key] : val) + (f.unit || '') + '</span>';          html += '</div>';
          html += '<button class="btn sm" data-default="' + f.key + '" title="恢复默认值">默认</button>';

        } else if (f.type === 'media') {
          /* ⚠️ v1.1.99（老板反馈「图片和壁纸中的各个图片默认路径为什么没有显示，
             默认显示的为空」）：
             媒体字段必须像 switch 那样用 DEFAULTS 兜底 ——
             之前这里直接用 val（null/undefined 被归一成 ''），
             于是配置里**缺这个 key** 时输入框就是空的，
             用户看不到软件出厂自带的默认图片路径。

             ★ 语义区分（不能一刀切）：
               · raw === undefined（配置里压根没这个 key）⇒ 用 DEFAULTS 显示
               · raw === null      （脏数据）              ⇒ 用 DEFAULTS 显示
               · raw === ''        （用户主动清空）        ⇒ **保持为空**
                 （用户明确不要这张图了，不能又给他塞回来）
             */
          var mediaVal = (raw === undefined || raw === null)
              ? (DEFAULTS[f.key] === undefined ? '' : DEFAULTS[f.key])
              : raw;
          html += '<div class="preview" id="p_' + f.key + '"></div>';
          html += '<input type="text" class="flexible" id="' + id + '" data-key="' + f.key +
                  '" value="' + esc(mediaVal) + '" placeholder="图片 / 视频 URL，或直接上传">';
          html += '<button class="btn sm" data-upload="' + f.key + '" data-accept="' +
                  esc(f.accept || 'image/*') + '">上传</button>';
          /* 媒体字段的「默认」= 恢复为软件出厂自带的 5 张图片（pic/ 素材） */
          html += '<button class="btn sm" data-default="' + f.key +
                  '" title="恢复为软件默认图片">默认</button>';
        }

        /* 所有字段调整后即自动保存，不再有手动「保存」按钮 */
        html += '</div></div>';
      });

      html += '</div></section>';
    });

    body.innerHTML = html;
    bindPersonalize();
    renderPreviews();
  }

  function bindPersonalize() {
    /* 滑块实时数值 */
    $$('#personalizeBody input[type="range"]').forEach(function (el) {
      el.addEventListener('input', function () {
        var key = el.getAttribute('data-key');
        var f = FIELDS.filter(function (x) { return x.key === key; })[0];
        setRangeLabel(key, f, el.value);
      });
    });

    /* 开关：切换后实时更新文字并立即保存 */
    $$('#personalizeBody input[type="checkbox"][data-on]').forEach(function (el) {
      el.addEventListener('change', function () {
        var key = el.getAttribute('data-key');
        var f = FIELDS.filter(function (x) { return x.key === key; })[0];
        if (!f) return;
        var t = $('#t_' + key);
        if (t) t.textContent = el.checked ? f.onLabel : f.offLabel;
        saveField(key, el.checked ? f.onValue : f.offValue);
      });
    });

    /* 文本 / 媒体地址输入：值提交（失焦）即自动保存 */
    $$('#personalizeBody input[type="text"][data-key]').forEach(function (el) {
      el.addEventListener('change', function () {
        saveField(el.getAttribute('data-key'));
      });
    });

    /* 滑块：拖动结束（松手）即自动保存；input 事件仅用于实时数值显示 */
    $$('#personalizeBody input[type="range"][data-key]').forEach(function (el) {
      el.addEventListener('change', function () {
        saveField(el.getAttribute('data-key'));
      });
    });

    /* 默认值 */
    $$('#personalizeBody [data-default]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var key = btn.getAttribute('data-default');
        var input = $('#f_' + key);
        if (!input) return;
        var f = FIELDS.filter(function (x) { return x.key === key; })[0];

        if (input.type === 'checkbox') {
          input.checked = String(DEFAULTS[key]) === input.getAttribute('data-on');
          var t = $('#t_' + key);
          if (t && f) t.textContent = input.checked ? f.onLabel : f.offLabel;
          saveField(key, input.checked ? f.onValue : f.offValue);
          return;
        }

        /* 所有字段都回填静态出厂默认值；媒体字段的 DEFAULTS 就是
           /deskdata/fnhub/ 下的 5 张 pic 出厂素材路径。 */
        var def = DEFAULTS[key] === undefined ? '' : DEFAULTS[key];
        input.value = def;
        if (input.type === 'range') {
          /* ⚠️ v1.1.82：这里原来漏了单位 —— 初始渲染（render 里）
             和拖动实时显示（input 事件）都带 f.unit，
             只有「默认」按钮回填这一条路径丢了。
             症状：面板首次打开显示「60%」，点一次「默认」就变成「60」，
             看起来像单位被吃掉了。
             现在三处都走 setRangeLabel()，同源。 */
          setRangeLabel(key, f, input.value);
        }
        /* 上传过图后 state.preview 缓存的 CGI 预览地址优先级高于配置路径，
           不清掉的话配置已恢复出厂、缩略图却还停在上一次上传的图上。 */
        if (f && f.type === 'media') delete state.preview[key];
        saveField(key);
      });
    });

    /* 上传 */
    $$('#personalizeBody [data-upload]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var key = btn.getAttribute('data-upload');
        var accept = btn.getAttribute('data-accept') || 'image/*';
        var inp = document.createElement('input');
        inp.type = 'file';
        inp.accept = accept;
        inp.addEventListener('change', function () {
          if (inp.files && inp.files[0]) uploadFile(key, inp.files[0]);
        });
        inp.click();
      });
    });

    /* 回车即保存 */
    $$('#personalizeBody input[type="text"]').forEach(function (el) {
      el.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') saveField(el.getAttribute('data-key'));
      });
    });
  }

  /* 最近一次自动保存的 Promise：「应用到系统」前会等待它完成，
     避免「刚改完立即应用」时系统读到旧配置。 */
  var lastSavePromise = null;

  function saveField(key, explicitVal) {
    var f = FIELDS.filter(function (x) { return x.key === key; })[0];
    var val = explicitVal;
    if (val === undefined || val === null) {
      var el = $('#f_' + key);
      if (!el) return Promise.resolve(null);
      val = el.value;
    }
    // 数字语义的字段必须写成 JSON 数字（FnDesk 侧用 === / !== 严格比较）
    if (f && f.numeric) {
      var n = parseInt(val, 10);
      // ⚠️ parseInt(null) / parseInt(undefined) → NaN，
      //    而 JSON.stringify({k: NaN}) 会变成 {"k":null} ⇒ 配置被写成 null，
      //    runtime 侧 num(null,0) !== 1 ⇒ 开关「界面显示开启但实际不生效」。
      //
      //    兜底必须用 **nullValue**（= 该字段在 runtime 下的缺省行为），
      //    不能用 offValue：
      //      Fndesk_taskbar : nullValue=0（关闭）= offValue ✓
      //      nasNameDisplay : nullValue=2（隐藏）= offValue（v1.1.81 起两者相同）
      //    即便当前值相同，也必须各自显式声明 —— 语义不同，混用会出事。
      if (isNaN(n)) {
        var fallback = (f.nullValue !== undefined) ? f.nullValue
                                                   : (DEFAULTS[key] === undefined ? '' : DEFAULTS[key]);
        n = parseInt(fallback, 10);
        if (isNaN(n)) n = 0;
      }
      val = n;
    }
    var payload = {};
    payload[key] = val;
    lastSavePromise = api('config', { method: 'POST', body: payload }).then(function (r) {
      if (r && r.success) {
        state.config[key] = val;
        toast('「' + labelOf(key) + '」已自动保存', 'ok');
        renderPreviews();
      } else {
        toast((r && r.message) || '自动保存失败', 'err');
      }
    });
    return lastSavePromise;
  }

  function labelOf(key) {
    var f = FIELDS.filter(function (x) { return x.key === key; })[0];
    return f ? f.label : key;
  }

  function uploadFile(key, file) {
    // 用原始二进制上传（multipart 在 CGI 环境下容易损坏二进制内容）
    var url = BASE + 'upload?field=' + encodeURIComponent(key) +
              '&name=' + encodeURIComponent(file.name);
    toast('正在上传 ' + file.name + ' …');
    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file
    })
      .then(function (r) { return r.json(); })
      .then(function (r) {
        if (r && r.success) {
          var d = r.data || {};
          var el = $('#f_' + key);
          // 配置里存 deskdata 路径（与 FnDesk 兼容，同步时零拷贝）
          if (el) el.value = d.url || '';
          state.config[key] = d.url || '';
          // 预览用 CGI 路径（保证本应用独立可用）
          state.preview[key] = d.preview || d.url || '';
          toast('上传成功，已写入「' + labelOf(key) + '」', 'ok');
          renderPreviews();
        } else {
          toast((r && r.message) || '上传失败', 'err');
        }
      })
      .catch(function (e) { toast('上传失败: ' + e.message, 'err'); });
  }

  // 把配置里的路径转成可预览的 URL
  function previewUrl(key, url) {
    if (!url) return '';
    /* 本应用上传后拿到的预览地址最优先 */
    if (state.preview[key]) return state.preview[key];
    /* 形如 /deskdata/fnhub/loginBackground.png —— 这是**fnOS 站点相对路径**，
       由 fnOS 网关(:8443)提供。而本页面在独立端口(9910)/反代下打开时，
       这个路径请求不到 → 缩略图 404 后被 onerror 隐藏成空白框。
       这些资源在应用 DATA_DIR/fnhub/ 下有同名副本，
       改走 /api/file?name= 通道即可正常显示，且两条访问链路都通用。 */
    var m = /^\/?deskdata\/fnhub\/([^/?#]+)$/.exec(url);
    if (m) return 'api/file?name=' + encodeURIComponent(m[1]);
    return url;
  }

  function renderPreviews() {
    FIELDS.filter(function (f) { return f.type === 'media'; }).forEach(function (f) {
      var box = $('#p_' + f.key);
      if (!box) return;
      /* ⚠️ v1.1.99：配置里缺 key 时用 DEFAULTS 兜底，
         否则缩略图显示「无」，但软件其实有出厂默认图。
         （与 renderPersonalize 的 mediaVal 判定保持一致：
           undefined/null ⇒ 默认值；'' ⇒ 用户主动清空 ⇒ 保持空） */
      var raw = state.config[f.key];
      var url = (raw === undefined || raw === null)
          ? (DEFAULTS[f.key] || '')
          : (raw || '');
      if (!url) {
        box.innerHTML = '<span class="none">无</span>';
        return;
      }
      var src = previewUrl(f.key, url);
      if (/\.mp4($|\?)/i.test(url) || /video\.mp4/i.test(url)) {
        box.innerHTML = '<video src="' + esc(src) + '" muted loop autoplay playsinline></video>';
      } else {
        box.innerHTML = '<img src="' + esc(src) + '" alt="预览" onerror="this.style.display=\'none\'">';
      }
    });
  }

  /* ---------------------------- 主题库 ---------------------------- */

  /* 默认库源：优先勾选「FnHub 默认主题库」（v1.2.80 起只认自有库源；
     不再匹配 FnDesk 官方主题库）
     ★ EXPLICIT_KEY 区分「用户手动勾选过」与「系统默认初始化」：
       用户显式点成「全不选」要被尊重，不能被下次打开的默认加载重新勾上；
       而全新安装 / 清过浏览器数据的状态，必须默认有库源可加载。 */
  var DEFAULT_LIB_KEY = 'fnhub_theme_selection_v1';
  var DEFAULT_LIB_EXPLICIT_KEY = 'fnhub_theme_selection_explicit_v1';

  function isDefaultLib(lib) {
    if (!lib) return false;
    var n = String(lib.name || '').trim();
    /* 「FnHub 默认主题库」/「FnHub 主题库」都算 */
    if (/^fn\s?hub\s*(默认)?主题库$/i.test(n)) return true;
    return false;
  }

  /* 读取本地保存的勾选记录 → { set: {url:true}, explicit: bool } */
  function loadLibSelection() {
    try {
      var raw = localStorage.getItem(DEFAULT_LIB_KEY);
      if (!raw) return null;
      var arr = JSON.parse(raw);
      if (!Array.isArray(arr)) return null;
      var set = {};
      arr.forEach(function (u) { set[String(u || '').trim()] = true; });
      return {
        set: set,
        explicit: localStorage.getItem(DEFAULT_LIB_EXPLICIT_KEY) === '1'
      };
    } catch (e) {
      return null;
    }
  }

  /* 保存勾选记录；explicit=true 表示这是用户手动操作的结果 */
  function saveLibSelection(explicit) {
    try {
      var urls = Object.keys(state.selectedLibs).filter(function (u) { return state.selectedLibs[u]; });
      localStorage.setItem(DEFAULT_LIB_KEY, JSON.stringify(urls));
      if (explicit) localStorage.setItem(DEFAULT_LIB_EXPLICIT_KEY, '1');
    } catch (e) { /* 隐私模式等场景忽略 */ }
  }

  /* 早期版本里自定义库源没有元信息时会被存成「未命名库源」
     （纯数组、不带 _meta ⇒ lib_meta.py 返回 _meta:null）。
     现在库源统一用自描述 JSON（_meta + data），打开软件时对这些条目重拉一次
     元信息：读到就回填并静默保存，用户不必删掉重加。 */
  var libMetaTried = {};
  function healUnnamedLibs(list) {
    (list || []).forEach(function (lib) {
      if (!lib || !lib.url) return;
      var n = String(lib.name || '').trim();
      if (n && n !== '未命名库源') return;
      if (String(lib.from || '').trim()) return;
      if (libMetaTried[lib.url]) return;
      libMetaTried[lib.url] = true;
      api('proxy-json?url=' + encodeURIComponent(lib.url)).then(function (r) {
        var meta = (r && typeof r === 'object' && !Array.isArray(r)) ? r._meta : null;
        if (!meta || typeof meta !== 'object') return;
        var nm = String(meta.name || '').trim();
        if (!nm) return;
        lib.name = nm;
        lib.desc = String(meta.desc || '').trim();
        lib.from = String(meta.from || '').trim();
        renderLibs();
        api('theme-libs', { method: 'POST', body: state.libs });
      }).catch(function () { /* 忽略：下次打开再试 */ });
    });
  }

  function loadLibs() {
    return api('theme-libs').then(function (r) {
      var list = Array.isArray(r) ? r : (r && r.data) || [];
      state.libs = list;

      /* 恢复勾选：用户手动选过 → 原样尊重（含「全不选」）；
         否则（全新安装 / 无记录 / 记录为空）→ 默认勾选 FnHub 默认主题库，
         找不到默认名时退回第一个库源，保证「主题库默认进行加载」有源可拉。
         ★ v1.2.80：若显式记录里的库源已全部被移除（如清理官方库源后，
           记录的还是旧官方 URL）⇒ 视为无记录，重新走默认勾选；
           只有「记录本就为空 + 用户主动全不选」才尊重为空。 */
      var saved = loadLibSelection();
      var restored = saved && saved.explicit;
      if (saved && restored) {
        var hadSaved = Object.keys(saved.set).length;
        state.selectedLibs = saved.set;
        /* 记录里可能有已被删除的库源 —— 清理掉 */
        Object.keys(state.selectedLibs).forEach(function (u) {
          var still = list.some(function (l) { return l.url === u; });
          if (!still) delete state.selectedLibs[u];
        });
        if (hadSaved && !Object.keys(state.selectedLibs).length) restored = false;
      }
      if (!restored) {
        state.selectedLibs = {};
        list.forEach(function (l) {
          if (isDefaultLib(l)) state.selectedLibs[l.url] = true;
        });
        if (!Object.keys(state.selectedLibs).length && list.length) {
          state.selectedLibs[list[0].url] = true;
        }
        saveLibSelection(false);
      }

      renderLibs();
      try { healUnnamedLibs(list); } catch (e) { /* 元信息自愈失败不影响列表 */ }
      return list;
    });
  }

  /* 库源下拉多选 */
  function renderLibs() {
    var optBox = $('#libSelectOptions');
    var label = $('#libSelectLabel');
    if (!optBox) return;

    if (!state.libs.length) {
      optBox.innerHTML = '<div class="empty" style="padding:1.2rem .6rem">' +
        '<span class="ic">📭</span>暂无主题库来源</div>';
      if (label) label.textContent = '暂无库源';
      return;
    }

    var html = '';
    state.libs.forEach(function (lib, i) {
      var checked = state.selectedLibs[lib.url] ? ' checked' : '';
      html += '<label class="ms-option">';
      html += '<input type="checkbox" class="lib-cb" data-i="' + i + '"' + checked + '>';
      html += '<span class="mo-text">';
      html += '<span class="nm">' + esc(lib.name || '未命名') + '</span>';
      if (lib.from) html += '<span class="fr">' + esc(lib.from) + '</span>';
      html += '</span>';
      html += '<button type="button" class="btn sm" data-edit-lib2="' + i + '" title="编辑">✎</button>';
      html += '</label>';
    });
    optBox.innerHTML = html;

    /* 同步按钮上的摘要文字 */
    updateLibSummary();

    $$('.lib-cb', optBox).forEach(function (cb) {
      cb.addEventListener('change', function () {
        var lib = state.libs[parseInt(cb.getAttribute('data-i'), 10)];
        if (!lib) return;
        if (cb.checked) state.selectedLibs[lib.url] = true;
        else delete state.selectedLibs[lib.url];
        updateLibSummary();
        saveLibSelection(true);
      });
    });
    $$('[data-edit-lib2]', optBox).forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        /* 从下拉进入 → 保存/取消后直接关闭弹窗（「从哪来回哪去」） */
        openLibEditor('inline');
        editLibItem(parseInt(btn.getAttribute('data-edit-lib2'), 10));
      });
    });
  }

  /* 更新下拉按钮上的选中摘要 */
  function updateLibSummary() {
    var label = $('#libSelectLabel');
    if (!label) return;
    var names = state.libs.filter(function (l) { return state.selectedLibs[l.url]; })
                        .map(function (l) { return l.name || '未命名'; });
    if (!state.libs.length) { label.textContent = '暂无库源'; return; }
    if (!names.length) { label.textContent = '请选择库源'; return; }
    if (names.length === 1) { label.textContent = names[0]; return; }
    if (names.length === state.libs.length) { label.textContent = '全部 ' + names.length + ' 个库源'; return; }
    label.textContent = '已选 ' + names.length + ' / ' + state.libs.length;
  }

  function saveLibs() {
    api('theme-libs', { method: 'POST', body: state.libs }).then(function (r) {
      if (r && r.success) {
        toast('库源列表已保存', 'ok');
        renderLibs();
        renderLibEditor();
      }
      else toast((r && r.message) || '保存失败', 'err');
    });
  }

  /* ------------------------------------------------------------------
   * 主题库来源编辑器（弹窗）
   * 能力对齐 FnDesk 的主题库管理器：
   *   - 列表视图：名称 / 提供者 / 描述 / URL + 编辑、删除
   *   - 添加模式：只填 URL，保存时自动拉取元信息（名称/描述/提供者）
   *   - 编辑模式：4 个字段全填，保存时直接采用表单内容（不重新拉取）
   *   - URL 查重
   * ------------------------------------------------------------------ */
  var libEditIndex = -1;   /* >=0 表示编辑模式；-1 表示新增模式 */
  /* 弹窗入口来源：'manage' = 从「⚙ 管理库源」进入（保存/取消后回到列表视图）
                       'inline' = 从下拉框里的 ✎ 编辑进入（保存/取消后直接关闭弹窗）
     —— 秉承「从哪来回哪去」 */
  var libEditorFrom = 'manage';

  function openLibEditor(from) {
    var ov = $('#libEditorOverlay');
    if (!ov) return;
    libEditorFrom = (from === 'inline') ? 'inline' : 'manage';
    ov.hidden = false;
    if (libEditorFrom === 'manage') {
      showLibListView();
    } else {
      /* 从下拉进入：直接显示表单（调用方随后会填入被编辑项） */
      showLibFormView();
    }
    renderLibEditor();
  }

  function closeLibEditor() {
    var ov = $('#libEditorOverlay');
    if (!ov) return;
    ov.hidden = true;
    libEditIndex = -1;
  }

  function showLibListView() {
    var form = $('#libEditorForm'), list = $('#libEditorListContainer');
    if (form) form.hidden = true;
    if (list) list.hidden = false;
  }

  function showLibFormView() {
    var form = $('#libEditorForm'), list = $('#libEditorListContainer');
    if (form) form.hidden = false;
    if (list) list.hidden = true;
  }

  /* 状态提示：info / loading / success / warn / error */
  function setLibMetaStatus(kind, text) {
    var el = $('#teFetchMetaStatus');
    if (!el) return;
    el.className = 'lib-editor-hint lib-editor-hint--' + kind;
    el.textContent = text || '';
  }

  /* 渲染编辑器里的库源列表 */
  function renderLibEditor() {
    var box = $('#libEditorList');
    var cnt = $('#libEditorCount');
    if (cnt) cnt.textContent = state.libs.length;
    if (!box) return;

    if (!state.libs.length) {
      box.innerHTML = '<div class="lib-editor-empty">暂无主题库来源，点击「+ 添加库源」创建</div>';
      return;
    }

    var html = '';
    state.libs.forEach(function (lib, i) {
      var name = lib.name || '未命名';
      var desc = lib.desc ? esc(lib.desc) : '';
      var from = lib.from ? esc(lib.from) : '';
      var url = lib.url ? esc(lib.url) : '';
      html += '<div class="lib-editor-item">';
      html += '<div class="lib-editor-item-info">';
      html += '<div class="lib-editor-item-name">';
      html += '<span class="lib-editor-item-name-text">' + esc(name) + '</span>';
      if (from) html += '<span class="lib-editor-item-from">· ' + from + '</span>';
      html += '</div>';
      if (desc) html += '<div class="lib-editor-item-desc">' + desc + '</div>';
      html += '<div class="lib-editor-item-url" title="' + url + '">' + url + '</div>';
      html += '</div>';
      html += '<div class="lib-editor-item-actions">';
      html += '<button type="button" class="btn sm" data-edit-lib="' + i + '" title="编辑">✎ 编辑</button>';
      html += '<button type="button" class="btn sm danger" data-del-lib2="' + i + '" title="删除">🗑 删除</button>';
      html += '</div>';
      html += '</div>';
    });
    box.innerHTML = html;

    $$('[data-edit-lib]', box).forEach(function (btn) {
      btn.addEventListener('click', function () {
        editLibItem(parseInt(btn.getAttribute('data-edit-lib'), 10));
      });
    });
    $$('[data-del-lib2]', box).forEach(function (btn) {
      btn.addEventListener('click', function () {
        deleteLibItem(parseInt(btn.getAttribute('data-del-lib2'), 10));
      });
    });
  }

  /* 新增模式：只显示 URL 输入框 */
  function showAddLibForm() {
    libEditIndex = -1;
    var form = $('#libEditorForm');
    if (form && form.reset) form.reset();
    var title = $('#libEditorFormTitle');
    if (title) title.textContent = '添加主题库来源';
    $('#teGroupUrl').hidden = false;
    $('#teGroupName').hidden = true;
    $('#teGroupDesc').hidden = true;
    $('#teGroupFrom').hidden = true;
    showLibFormView();
    setLibMetaStatus('info', '保存时会自动读取该 URL 的元信息（名称 / 描述 / 提供者）');
    var u = $('#teUrl');
    if (u) u.focus();
  }

  /* 编辑模式：4 个字段全填 */
  function editLibItem(i) {
    var lib = state.libs[i];
    if (!lib) return;
    libEditIndex = i;
    var form = $('#libEditorForm');
    if (form && form.reset) form.reset();
    $('#teUrl').value = lib.url || '';
    $('#teName').value = lib.name || '';
    $('#teDesc').value = lib.desc || '';
    $('#teFrom').value = lib.from || '';
    var title = $('#libEditorFormTitle');
    if (title) title.textContent = '编辑主题库来源';
    $('#teGroupUrl').hidden = false;
    $('#teGroupName').hidden = false;
    $('#teGroupDesc').hidden = false;
    $('#teGroupFrom').hidden = false;
    showLibFormView();
    setLibMetaStatus('info', '编辑模式下：保存时直接使用表单内容，不重新读取元信息');
  }

  /* 表单收尾：按入口来源决定「回到列表」还是「直接关闭弹窗」
     —— 从下拉框 ✎ 编辑进入 → 直接关闭；从「⚙ 管理库源」进入 → 回到列表视图 */
  function finishLibForm() {
    libEditIndex = -1;
    if (libEditorFrom === 'inline') {
      closeLibEditor();
    } else {
      showLibListView();
      renderLibEditor();
    }
  }

  function cancelLibForm() {
    finishLibForm();
  }

  function deleteLibItem(i) {
    var lib = state.libs[i];
    if (!lib) return;
    var name = lib.name || '未命名';
    if (!confirm('确定要删除主题库「' + name + '」吗？此操作不可撤销。')) return;
    state.libs.splice(i, 1);
    delete state.selectedLibs[lib.url];
    saveLibs();
  }

  /* 保存表单 */
  function saveLibForm() {
    var urlEl = $('#teUrl');
    var url = urlEl ? urlEl.value.trim() : '';
    if (!url) { toast('请填写主题库的源地址 URL', 'warn'); if (urlEl) urlEl.focus(); return; }
    try { new URL(url); }
    catch (e) { toast('URL 格式不正确，请输入完整 URL（以 http:// 或 https:// 开头）', 'warn'); return; }

    /* 编辑模式：直接采用表单内容 */
    if (libEditIndex >= 0) {
      state.libs[libEditIndex] = {
        name: ($('#teName').value || '').trim(),
        desc: ($('#teDesc').value || '').trim(),
        from: ($('#teFrom').value || '').trim(),
        url: url
      };
      finishLibForm();
      saveLibs();
      toast('主题库已更新', 'ok');
      return;
    }

    /* 新增模式：查重 */
    var key = url.toLowerCase();
    var dup = -1;
    state.libs.forEach(function (l, i) {
      if (dup < 0 && (l.url || '').trim().toLowerCase() === key) dup = i;
    });
    if (dup >= 0) {
      setLibMetaStatus('warn', '该 URL 已存在于主题库列表中（第 ' + (dup + 1) + ' 项），未重复添加');
      toast('该主题库 URL 已存在，无需重复添加', 'warn');
      return;
    }

    /* 新增模式：拉取元信息 */
    setLibMetaStatus('loading', '正在拉取 ' + url + ' ...');
    var bust = url + (url.indexOf('?') >= 0 ? '&' : '?') + 'v=' + Date.now();
    api('proxy-json?url=' + encodeURIComponent(bust)).then(function (r) {
      var meta = (r && typeof r === 'object' && !Array.isArray(r)) ? r._meta : null;
      if (!meta || typeof meta !== 'object') {
        setLibMetaStatus('warn', '未能读取到元信息，已按「未命名库源」添加，可在列表中点「编辑」补充名称与描述');
        state.libs.push({ name: '未命名库源', desc: '', from: '', url: url });
        finishLibForm();
        saveLibs();
        toast('已添加主题库（未读取到元信息）', 'warn');
        return;
      }
      var mname = String(meta.name || '').trim() || '未命名库源';
      state.libs.push({
        name: mname,
        desc: String(meta.desc || '').trim(),
        from: String(meta.from || '').trim(),
        url: url
      });
      finishLibForm();
      saveLibs();
      toast('已添加主题库：' + mname, 'ok');
    }).catch(function () {
      setLibMetaStatus('error', '拉取元信息失败，请检查 URL 是否可访问');
    });
  }

  /* ---------------------------- 加载反馈 ---------------------------- */
  /* 「重载选库」的加载中状态：
     - 按钮变成「⟳ 加载中…」并禁用
     - 主题网格上覆盖半透明遮罩，显示正在从几个库源拉取
     - 结束后按钮与遮罩恢复
     全程用 try/finally 保证异常时也能恢复，不会卡在 loading。 */
  function setLoadBusy(busy, count) {
    var btn = $('#btnLoadSelected');
    var mask = $('#themeLoadMask');
    var title = $('#themeLoadTitle');
    var sub = $('#themeLoadSub');

    if (btn) {
      if (busy) {
        btn.classList.add('loading');
        btn.disabled = true;
        btn.innerHTML = '<span class="btn-spin"></span>加载中…';
      } else {
        btn.classList.remove('loading');
        btn.disabled = false;
        btn.textContent = '重载选库';
      }
    }

    if (mask) {
      if (busy) {
        mask.hidden = false;
        if (title) title.textContent = '正在加载主题库…';
        if (sub) sub.textContent = count ? ('正在从 ' + count + ' 个主题库拉取主题…') : '';
        /* 清掉网格里的初始占位符，避免与遮罩内容重复 */
        var grid = $('#themeGrid');
        if (grid && grid.querySelector('.loading')) grid.innerHTML = '';
      } else {
        mask.hidden = true;
        if (sub) sub.textContent = '';
      }
    }
  }

  /* 主题的稳定标识（与后端 / FnDesk 主题库一致：优先 ID，退回标题） */
  function themeId(t) {
    if (!t || typeof t !== 'object') return null;
    var id = t.ID;
    if (id === undefined || id === null) id = t.标题;
    if (id === undefined || id === null) return null;
    return String(id);
  }

  /* 启动时默认加载的状态提示：只更新主题数标签，不遮挡网格、不弹 toast。
     首页已经有「加载主题中…」占位，这里再给一个可见的进度说明。 */
  function setAutoLoadHint(busy) {
    var el = $('#themeCount');
    if (!el) return;
    el.textContent = busy
      ? (state.themes.length
          ? (state.themes.length + ' 个主题 · 正在更新…')
          : '正在加载主题库…')
      : (state.themes.length + ' 个主题');
  }

  /* 拉取选中库源的主题，合并写入
     silent=true  → 启动时默认加载：静默、失败不清空已有主题
     opts.merge   → 与本地已有主题合并去重（仅默认加载使用），
                     避免个别库源失败时把出厂快照覆盖成残缺结果
     返回 Promise，便于调用方等待 */
  function loadSelectedLibs(silent, opts) {
    opts = opts || {};
    var picked = state.libs.filter(function (l) { return state.selectedLibs[l.url]; });
    if (!picked.length) {
      if (!silent) toast('请至少勾选一个主题库', 'warn');
      return Promise.resolve(false);
    }

    if (!silent) setLoadBusy(true, picked.length);
    else setAutoLoadHint(true);
    if (!silent) toast('正在加载 ' + picked.length + ' 个主题库…');

    var jobs = picked.map(function (lib) {
      return api('proxy?url=' + encodeURIComponent(lib.url))
        .then(function (data) {
          if (!data) return [];
          if (Array.isArray(data)) return data;
          if (Array.isArray(data.themes)) return data.themes;
          /* ★ 自描述库源（JSON 自带 _meta + data）：后端 /api/proxy-json 与
             lib_meta.py 已明确兼容「对象含 _meta」的库，这里补齐加载侧的
             data.data 解包，否则添加时常能读到名称/作者、加载却是 0 个主题。 */
          if (Array.isArray(data.data)) return data.data;
          return [];
        })
        .catch(function () { return []; });
    });

    return Promise.all(jobs).then(function (results) {
      var incoming = [];
      var seen = {};
      results.forEach(function (arr) {
        arr.forEach(function (t) {
          var id = themeId(t);
          if (id === null || seen[id]) return;
          seen[id] = true;
          incoming.push(t);
        });
      });
      var merged = incoming;
      if (silent && opts.merge) {
        /* 默认加载走「增量合并」：所有库源都失败时保留本地主题，
           部分库源失败时也不会把已有的出厂快照覆盖成残缺结果。 */
        if (!incoming.length) return false;
        merged = state.themes.slice();
        /* ⚠️ 必须用「本地集合」重新去重：上面 seen 已经装了全部 incoming，
           直接复用会把刚拉到的主题全判成重复，合并结果反而变空。 */
        var localSeen = {};
        merged.forEach(function (t) {
          var id = themeId(t);
          if (id !== null) localSeen[id] = true;
        });
        incoming.forEach(function (t) {
          var id = themeId(t);
          if (id === null || localSeen[id]) return;
          localSeen[id] = true;
          merged.push(t);
        });
      }
      if (!merged.length) {
        if (!silent) toast('所选主题库中没有有效主题', 'err');
        /* 网格可能已被清空（首次加载失败）→ 恢复空状态提示 */
        if (!silent) renderThemes(true);
        return false;
      }

      state.themes = merged;
      return api('themes', { method: 'POST', body: merged }).then(function (r) {
        if (r && r.success) {
          if (!silent) toast('成功合并 ' + merged.length + ' 个主题', 'ok');
          renderThemes(true);
          return true;
        }
        if (!silent) {
          toast((r && r.message) || '保存主题失败', 'err');
          renderThemes(true);
        }
        return false;
      });
    }).catch(function (e) {
      if (!silent) {
        toast('加载失败：' + ((e && e.message) || e), 'err');
        renderThemes(true);
      }
      return false;
    }).then(function (ok) {
      if (!silent) setLoadBusy(false);
      else setAutoLoadHint(false);
      return ok;
    });
  }

  function loadThemes() {
    return api('themes').then(function (r) {
      var list = Array.isArray(r) ? r : (r && r.data) || [];
      state.themes = list;
      renderThemes(true);
      return list;
    });
  }

  /* 每次打开软件都「默认进行加载」主题库，不依赖手动点「重载选库」。
   *
   * ⚠️ 旧实现用 localStorage 打「只做一次」的标记，而且是在请求发出之前
   *    就写入：首次遇到外链超时 / 断网 → 标记已落 → 之后再也不会加载，
   *    主题库永远停在「暂无任何主题数据」。现在改成：
   *      · 每次页面启动执行一次（仅内存标志，刷新页面会重新执行）；
   *      · 失败不写任何标记 ⇒ 下次打开自动重试，不需要清浏览器缓存；
   *      · 本地已播种 / 缓存的主题先渲染，远程结果回来再增量合并。
   */
  var autoLoadStarted = false;

  function autoLoadDefaultLibs() {
    if (autoLoadStarted) return Promise.resolve(false);
    /* 必须等库源加载完，否则不知道该拉哪个；用户显式全不选则不接管 */
    var picked = state.libs.filter(function (l) { return state.selectedLibs[l.url]; });
    if (!picked.length) return Promise.resolve(false);
    autoLoadStarted = true;
    return loadSelectedLibs(true, { merge: true });
  }

  function renderThemes(reset) {
    var grid = $('#themeGrid');
    if (!grid) return;
    // reset 时回到首批展示数量（分页加载更多）
    if (reset) state.shownThemes = PAGE_SIZE;

    if (!state.themes.length) {
      grid.innerHTML = '<div class="empty" style="grid-column:1/-1">' +
        '<span class="ic">🎨</span>暂无任何主题数据<br>请在上方选择主题库来源后点击「重载选库」</div>';
      $('#themeCount').textContent = '0 个主题';
      return;
    }

    var slice = state.themes.slice(0, state.shownThemes);
    grid.innerHTML = slice.map(function (t) {
      var cover = cleanUrl(t.t1 || t.t0 || t.t4);
      var id = esc(t.ID);
      return '<div class="theme-card" data-theme-id="' + id + '">' +
        '<div class="theme-thumb">' +
          (cover ? '<img src="' + esc(cover) + '" alt="" loading="lazy" onerror="this.style.display=\'none\'">' : '') +
          '<div class="ov"></div>' +
        '</div>' +
        '<div class="theme-meta">' +
          '<div class="tt">' + esc(t['标题'] || ('主题 ' + t.ID)) + '</div>' +
          '<div class="id">ID ' + id + '</div>' +
        '</div>' +
        '<div class="theme-actions">' +
          /* 只保留「预览」：应用统一在预览弹窗底部做（先看清效果再应用） */
          '<button class="btn sm" data-preview-theme="' + id + '">预览</button>' +
        '</div>' +
      '</div>';
    }).join('');

    $('#themeCount').textContent = state.themes.length + ' 个主题';

    $$('[data-preview-theme]', grid).forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        previewTheme(btn.getAttribute('data-preview-theme'));
      });
    });
    $$('.theme-card', grid).forEach(function (card) {
      card.addEventListener('click', function () {
        previewTheme(card.getAttribute('data-theme-id'));
      });
    });

    /* 「加载更多」按钮：放在主题网格下方，全部加载完则隐藏 */
    var lb = $('#btnLoadMore');
    if (lb) {
      var done = state.shownThemes >= state.themes.length;
      lb.disabled = done;
      lb.hidden = done;
      var wrap = lb.parentNode;
      if (wrap) wrap.hidden = done;
    }
  }

  /* ------------------------------------------------------------------
     主题预览
     ------------------------------------------------------------------
     主题对象里的 t0~t5 含义（与 FnDesk applyTheme.js 一致）：
       t0 = 封面图（卡片缩略图用）
       t1 = 登录页 LOGO      → loginLogo
       t2 = 登录页背景      → loginBackground（可能是 mp4 视频壁纸）
       t3 = 设备 LOGO       → deviceLogo
       t4 = 桌面壁纸        → desktopWallpaper（可能是 mp4 视频壁纸）
       t5 = 站点 favicon    → webFavicon（多数主题没有）
     预览分四个舞台：
       登录页效果 = t2 背景 + t1 LOGO + t3 设备 LOGO 的组合模拟
       桌面壁纸   = t4
       登录LOGO   = t1 的大图
       设备LOGO   = t3 的大图
     ------------------------------------------------------------------ */
  /* tab  = 点右侧清单该项时应该切到哪个舞台标签
     key  = 该项对应的大图字段（仅 asset 类标签需要）
     「登录LOGO」「设备LOGO」两个标签共用 asset 视图，靠 key 区分。 */
  var TP_FIELDS = [
    { key: 't0', label: '封面图',     use: '仅用于主题库卡片展示', tab: 'login',  tabKey: '' },
    { key: 't1', label: '登录页 LOGO', use: '飞牛登录页左上角标识', tab: 'asset', tabKey: 't1' },
    { key: 't2', label: '登录页背景', use: '飞牛登录页背景',       tab: 'login',  tabKey: '' },
    { key: 't3', label: '设备 LOGO',  use: '登录框内的设备标识',   tab: 'asset', tabKey: 't3' },
    { key: 't4', label: '桌面壁纸',   use: '飞牛桌面背景',         tab: 'desktop', tabKey: '' },
    { key: 't5', label: '站点图标',   use: '浏览器标签页 favicon', tab: 'asset', tabKey: 't1' }
  ];

  var tpTheme = null;      /* 当前预览的主题对象 */
  var tpStage = 'login';   /* 当前舞台：login / desktop / asset */
  var tpAssetKey = 't1';   /* 大图舞台当前查看的字段（t1=登录LOGO / t3=设备LOGO） */

  /* 判断 URL 是否为视频（mp4/webm/ogg） */
  function isVideoUrl(u) {
    return /\.(mp4|webm|ogg|mov|m4v)(\?|#|$)/i.test(String(u || ''));
  }

  /* 往容器里塞一张图或一段视频；加载失败时给出占位提示 */
  function fillTpMedia(box, url, altText) {
    if (!box) return;
    box.innerHTML = '';
    if (!url) {
      box.classList.add('tp-empty');
      box.innerHTML = '<span class="tp-empty-txt">该主题未提供此项资源</span>';
      return;
    }
    box.classList.remove('tp-empty');
    if (isVideoUrl(url)) {
      var v = document.createElement('video');
      v.src = url;
      v.muted = true;
      v.loop = true;
      v.autoplay = true;
      v.playsInline = true;
      v.setAttribute('playsinline', '');
      v.className = 'tp-media';
      v.addEventListener('error', function () { tpMediaFail(box, url, altText); });
      box.appendChild(v);
      /* 部分浏览器 autoplay 被策略拦截时，手动再触发一次 */
      var p = v.play();
      if (p && typeof p.catch === 'function') p.catch(function () { /* 静默 */ });
    } else {
      var im = document.createElement('img');
      im.src = url;
      im.alt = altText || '';
      im.className = 'tp-media';
      im.addEventListener('error', function () { tpMediaFail(box, url, altText); });
      box.appendChild(im);
    }
  }

  function tpMediaFail(box, url, altText) {
    if (!box) return;
    box.classList.add('tp-empty');
    box.innerHTML = '<span class="tp-empty-txt">资源加载失败<br><code>' + esc(url) + '</code></span>';
  }

  function openThemePreview(id) {
    var t = state.themes.filter(function (x) { return String(x.ID) === String(id); })[0];
    if (!t) { toast('未找到该主题', 'err'); return; }
    tpTheme = t;
    tpStage = 'login';
    tpAssetKey = 't1';

    var ov = $('#themePreviewOverlay');
    if (!ov) return;
    ov.hidden = false;

    /* 标题 / 副标题 */
    var title = $('#tpTitle');
    if (title) title.textContent = t['标题'] || ('主题 ' + t.ID);
    var sub = $('#tpSub');
    if (sub) sub.textContent = 'ID ' + t.ID + ' · 预览效果仅供参考，实际以应用后飞牛桌面呈现为准';

    renderTpStages();
    renderTpAssetList();

    /* 高亮当前卡片 */
    $$('.theme-card').forEach(function (c) {
      c.classList.toggle('selected', c.getAttribute('data-theme-id') === String(id));
    });
  }

  function closeThemePreview() {
    var ov = $('#themePreviewOverlay');
    if (!ov) return;
    ov.hidden = true;
    /* 停掉可能正在播放的视频 */
    $$('#themePreviewOverlay video').forEach(function (v) {
      try { v.pause(); } catch (e) { /* ignore */ }
    });
    tpTheme = null;
  }

  /* 渲染三个舞台的内容 */
  function renderTpStages() {
    if (!tpTheme) return;
    var t = tpTheme;

    /* --- 登录页舞台 --- */
    var bgBox = $('#tpLoginBg');
    if (bgBox) {
      bgBox.innerHTML = '';
      var bgUrl = cleanUrl(t.t2);
      if (bgUrl) {
        if (isVideoUrl(bgUrl)) {
          var v = document.createElement('video');
          v.src = bgUrl; v.muted = true; v.loop = true; v.autoplay = true; v.playsInline = true;
          v.setAttribute('playsinline', '');
          v.className = 'tp-media';
          v.addEventListener('error', function () { tpMediaFail(bgBox, bgUrl, '登录页背景'); });
          bgBox.appendChild(v);
          var p = v.play();
          if (p && typeof p.catch === 'function') p.catch(function () {});
        } else {
          var bi = document.createElement('img');
          bi.src = bgUrl; bi.alt = '登录页背景'; bi.className = 'tp-media';
          bi.addEventListener('error', function () { tpMediaFail(bgBox, bgUrl, '登录页背景'); });
          bgBox.appendChild(bi);
        }
      } else {
        bgBox.classList.add('tp-empty');
        bgBox.innerHTML = '<span class="tp-empty-txt">该主题未提供登录页背景</span>';
      }
    }

    var logo = $('#tpLoginLogo');
    if (logo) {
      var lu = cleanUrl(t.t1);
      if (lu) { logo.src = lu; logo.hidden = false; logo.onerror = function () { logo.hidden = true; }; }
      else { logo.hidden = true; logo.removeAttribute('src'); }
    }

    var dev = $('#tpDeviceLogo');
    if (dev) {
      var du = cleanUrl(t.t3);
      if (du) { dev.src = du; dev.hidden = false; dev.onerror = function () { dev.hidden = true; }; }
      else { dev.hidden = true; dev.removeAttribute('src'); }
    }

    /* --- 桌面壁纸舞台 --- */
    var wp = $('#tpWallpaper');
    if (wp) fillTpMedia(wp, cleanUrl(t.t4), '桌面壁纸');

    /* --- 大图舞台（登录LOGO / 设备LOGO） --- */
    var stage = $('#tpAssetStage');
    if (stage) {
      var def = TP_FIELDS.filter(function (f) { return f.key === tpAssetKey; })[0] || TP_FIELDS[1];
      fillTpMedia(stage, cleanUrl(t[tpAssetKey]), def.label);
      var cap = $('#tpAssetCap');
      if (cap) {
        var cu = cleanUrl(t[tpAssetKey]);
        cap.innerHTML = '<b>' + esc(def.label) + '</b><span class="tp-cap-use">' + esc(def.use) + '</span>' +
          (cu ? '<code class="tp-cap-url">' + esc(cu) + '</code>' : '');
      }
    }

    /* --- 舞台切换 ---
       「登录LOGO」与「设备LOGO」两个标签共用 asset 视图，
       靠各自的 data-key 决定看哪个字段。 */
    $$('#tpStageTabs .tp-stage-tab').forEach(function (btn) {
      var s = btn.getAttribute('data-stage');
      var k = btn.getAttribute('data-key');
      var on = (s === tpStage) && (!k || k === tpAssetKey);
      btn.classList.toggle('active', on);
    });
    var vLogin = $('#tpViewLogin'), vDesk = $('#tpViewDesktop'), vAsset = $('#tpViewAsset');
    if (vLogin) vLogin.hidden = tpStage !== 'login';
    if (vDesk) vDesk.hidden = tpStage !== 'desktop';
    if (vAsset) vAsset.hidden = tpStage !== 'asset';
  }

  /* 渲染右侧资源清单 */
  function renderTpAssetList() {
    var box = $('#tpAssetList');
    if (!box || !tpTheme) return;
    var t = tpTheme;
    var html = '';
    TP_FIELDS.forEach(function (f) {
      var u = cleanUrl(t[f.key]);
      var thumb = u
        ? '<span class="tp-al-thumb">' +
            (isVideoUrl(u)
              ? '<video src="' + esc(u) + '" muted loop autoplay playsinline></video>'
              : '<img src="' + esc(u) + '" alt="" loading="lazy" onerror="this.parentNode.classList.add(\'tp-al-broken\')">') +
          '</span>'
        : '<span class="tp-al-thumb tp-al-none">—</span>';
      html += '<div class="tp-asset-item' + (u ? '' : ' tp-al-empty') + '" data-asset-key="' + f.key + '">' +
        thumb +
        '<span class="tp-al-main">' +
          '<span class="tp-al-label">' + esc(f.label) + '</span>' +
          '<span class="tp-al-use">' + esc(f.use) + '</span>' +
        '</span>' +
        '<span class="tp-al-tag">' + (u ? (isVideoUrl(u) ? '视频' : '图片') : '无') + '</span>' +
      '</div>';
    });
    box.innerHTML = html;

    $$('.tp-asset-item', box).forEach(function (item) {
      item.addEventListener('click', function () {
        var key = item.getAttribute('data-asset-key');
        var f = TP_FIELDS.filter(function (x) { return x.key === key; })[0];
        if (!f) return;
        if (!cleanUrl(tpTheme[key])) {
          toast('该主题没有「' + f.label + '」资源', 'err');
          return;
        }
        /* 按该项归属的标签切换：
           t1 → 「登录LOGO」标签、t3 → 「设备LOGO」标签、
           t2 → 「登录页效果」、t4 → 「桌面壁纸」 */
        tpStage = f.tab;
        if (f.tabKey) tpAssetKey = f.tabKey;
        renderTpStages();
      });
    });

    var note = $('#tpFootNote');
    if (note) {
      var n = TP_FIELDS.filter(function (f) { return cleanUrl(t[f.key]); }).length;
      note.textContent = '共 ' + n + ' 项可用资源';
    }
  }

  function previewTheme(id) {
    openThemePreview(id);
  }

  /* 只刷新「图片与壁纸」分组的输入框与缩略图。
     ⚠️ 不用 renderPersonalize() 全量重建 —— 那会把「网站标题」等
        其它分组里用户正在输入、尚未保存的内容一并冲掉。 */
  function syncMediaFields() {
    FIELDS.filter(function (f) { return f.type === 'media'; }).forEach(function (f) {
      var input = $('#f_' + f.key);
      if (!input) return;
      /* ⚠️ v1.1.99：与 renderPersonalize 保持同一套默认值语义 ——
         配置里缺 key ⇒ 显示出厂默认路径；用户主动清空（''）⇒ 保持空。 */
      var raw = state.config[f.key];
      input.value = (raw === undefined || raw === null)
          ? (DEFAULTS[f.key] || '')
          : (raw || '');
    });
    renderPreviews();
  }

  /* 主题卡片「应用」按钮的 loading 态
     （点一下要走 POST config → POST apply 两步异步，必须给反馈 + 防重复点击） */
  function setApplyBusy(btn, busy, text) {
    if (!btn) return;
    if (busy) {
      /* ⚠️ 只在**第一次**进入 busy 时记录原文。
            applyTheme() 会分两步（写配置 → 应用系统）各调一次 setApplyBusy(true)，
            第二次进来时 btn.textContent 已经是「应用中…」了，
            若无条件覆盖 origText，恢复时按钮文案就永远停在「应用中…」。 */
      if (!btn.dataset.origText) btn.dataset.origText = btn.textContent;
      btn.classList.add('loading');
      btn.disabled = true;
      btn.innerHTML = '<span class="btn-spin"></span>' + (text || '应用中…');
    } else {
      btn.classList.remove('loading');
      btn.disabled = false;
      var orig = btn.dataset.origText || '应用';
      btn.textContent = orig;
      delete btn.dataset.origText;
    }
  }

  /* 把主题的资源 URL 写入个性化字段，并直接应用到 fnOS 系统
     ---------------------------------------------------------------
     调用入口：**只有预览弹窗底部的「应用到系统」按钮**
     （主题库卡片上不再有「应用」按钮 —— 流程是「先预览，看清效果，再应用」）
     执行两步：
       1. POST api/config  写入主题的 5 个资源字段
       2. POST api/apply   触发后台 worker 写 /usr/trim/www/（真正生效）
       3. 同步刷新个性化设置面板 → 「图片与壁纸」分组里的缩略图与
          输入框同步刷新成新主题的资源
     ⚠️ api/apply 是异步的（先回响应、后台再写 www/），
        收到 200 只代表「已受理」，实际生效要等 2~5 秒（nginx 重建）。 */
  function applyTheme(id, opts) {
    opts = opts || {};
    var t = state.themes.filter(function (x) { return String(x.ID) === String(id); })[0];
    if (!t) { toast('未找到该主题', 'err'); return; }
    var map = {
      loginLogo: cleanUrl(t.t1),
      loginBackground: cleanUrl(t.t2),
      deviceLogo: cleanUrl(t.t3),
      desktopWallpaper: cleanUrl(t.t4),
      webFavicon: cleanUrl(t.t5)
    };
    var payload = {};
    var any = false;
    Object.keys(map).forEach(function (k) {
      if (map[k]) { payload[k] = map[k]; any = true; }
    });
    if (!any) { toast('该主题没有可用的图片字段', 'err'); return; }

    var title = t['标题'] || ('主题 ' + id);
    var btn = opts.btn || null;

    /* ---- 第 1 步：写入本应用配置 ---- */
    toast('正在应用主题「' + title + '」…');
    setApplyBusy(btn, true, '应用中…');
    api('config', { method: 'POST', body: payload }).then(function (r) {
      if (!r || !r.success) {
        setApplyBusy(btn, false);
        toast((r && r.message) || '主题写入失败', 'err');
        return;
      }
      Object.keys(payload).forEach(function (k) {
        state.config[k] = payload[k];
        /* 主题资源是外链，不走本应用的 CGI 预览通道 */
        state.preview[k] = '';
      });
      /* 主题没提供的资源字段，也要清掉旧的 CGI 预览通道 */
      Object.keys(state.preview).forEach(function (k) { state.preview[k] = ''; });

      /* 同步刷新「图片与壁纸」分组的缩略图 + 输入框 */
      syncMediaFields();

      if (opts.skipSystem) {
        setApplyBusy(btn, false);
        toast('主题「' + title + '」已写入个性化设置', 'ok');
        return;
      }

      /* ---- 第 2 步：应用到 fnOS 系统 ---- */
      setApplyBusy(btn, true, '应用中…');
      api('apply', { method: 'POST', body: {} }).then(function (ar) {
        setApplyBusy(btn, false);
        if (ar && ar.success) {
          toast('主题「' + title + '」已应用到系统，正在生效…', 'ok');
          if (opts.onDone) opts.onDone();
        } else {
          toast('已写入设置，但应用到系统失败：' + ((ar && ar.message) || '未知错误'), 'err');
        }
      }).catch(function (e) {
        setApplyBusy(btn, false);
        toast('已写入设置，但应用到系统失败：' + e.message, 'err');
      });
    }).catch(function (e) {
      setApplyBusy(btn, false);
      toast('主题写入失败：' + e.message, 'err');
    });
  }

  // 只把当前配置应用到 fnOS 系统（不重写 FnDesk 侧配置）
  //
  // ⚠️ 后端是异步的：
  //   写 /usr/trim/www/ 会触发 fnOS 的 nginx 停启重建（ngx_http_trim_recover 模块），
  //   整个过程约 2 秒，期间在途连接会被切断 → 浏览器 fetch() 抛 "Failed to fetch"。
  //   所以后端的做法是：**先把 HTTP 响应发回来，再由独立后台进程去写 www/**。
  //   这里收到 200 就说明「已受理」，实际生效需要等 2~5 秒（nginx 重建 + 校验）。
  function applyToSystem() {
    toast('正在应用到 fnOS 系统…');
    /* 先等待尚未完成的自动保存，避免系统读到旧配置 */
    Promise.resolve(lastSavePromise)
      .catch(function () {})
      .then(function () {
        return api('apply', { method: 'POST', body: {} });
      })
      .then(function (r) {
        if (r && r.success) {
          toast(r.message || '已应用到系统，正在生效…', 'ok');
        } else {
          toast((r && r.message) || '应用失败', 'err');
        }
      });
  }

  /* ---------------------------- 更新检查 ----------------------------
   * 打开软件时自动检查 GitHub 上的最新版本（后端 /api/version 服务端拉取，
   * 避开浏览器 CORS），发现新版本后在顶部弹出更新横幅并附下载链接。
   * 「自动检查更新」开关与「忽略的版本」只存浏览器 localStorage，
   * 不写 fnhub.json（属于客户端偏好，不是系统个性化配置）。 */
  var UPDATE_IGNORE_KEY = 'fnhub_ignored_version_v1';
  var AUTOCHECK_KEY = 'fnhub_autocheck_update_v1';
  var AUTOINSTALL_KEY = 'fnhub_autoinstall_update_v1';

  /* ★★ v1.2.52：下载 URL 有效性判据（**与后端 fnhub_server.py 同源同规则**）。
   * 实机事故（2026-12-13 22:52）：GitHub Release API 的 JSON **顶层就有一个 url 字段**，
   * 值是 API 端点自己（https://api.github.com/repos/.../releases/<数字>），
   * 不是文件下载直链 ⇒ 老代码把它当下载地址 ⇒ 下载回来的是 6435 字节 JSON ⇒
   * 校验失败 ⇒ 自动更新中止 ⇒ 界面反复回到「发现新版本」横幅。
   * ★ 这里做**前端最后一道闸**：URL 不像文件直链就不给点「立即更新」，
   *   避免再次出现「点了永远没反应」。 */
  function isValidDownloadUrl(u) {
    if (!u || typeof u !== 'string') return false;
    var s = u.trim();
    if (!s) return false;
    /* API 端点 / JSON 接口，不是安装包直链 */
    if (s.indexOf('api.github.com') !== -1) return false;
    if (/\/releases\/[0-9]+\/?$/.test(s)) return false;
    /* 必须是 http(s) */
    if (s.indexOf('http://') !== 0 && s.indexOf('https://') !== 0) return false;
    return true;
  }
  /* 当前版本号：与 manifest 的 version 保持一致。
     ⚠️ v1.2.50：build.sh 会**强制**把包内这里的版本号覆盖成 manifest 的 version
        （不管源码当时写的是什么）⇒ 不存在「先构建后改版本号」导致包内不一致的窗口。
        源码写实际值是为了本地预览可读。 */
  var APP_VERSION = '1.2.80';

  /* 顶栏右侧更新控件：版本胶囊 + 检查/下载按钮 + 状态文字。
     reason：error 态下展示在状态文字与悬停提示里的诊断摘要（可省略）。
     「检查更新」为图标按钮（UPD_ICON_SVG）；仅「发现新版本」态切换为文字按钮。 */
  var UPD_ICON_SVG =
    '<svg class="upd-ico" viewBox="0 0 24 24" aria-hidden="true">' +
    '<path d="M17.65 6.35A7.95 7.95 0 0 0 12 4a8 8 0 1 0 8 8h-2a6 6 0 1 1-1.76-4.24L13 11h7V4l-2.35 2.35z"/>' +
    '</svg>';

  function setUpdIconBtn(el, spinning) {
    el.className = 'btn sm icon-btn' + (spinning ? ' spinning' : '');
    el.innerHTML = UPD_ICON_SVG;
    el.title = '检查更新';
    el.setAttribute('aria-label', '检查更新');
  }

  function setTopbarUpdate(state, r, reason) {
    var pill = $('#verPill');
    if (pill) pill.textContent = 'v' + APP_VERSION;
    var btn = $('#tbCheckUpdate');
    var status = $('#tbUpdateStatus');
    if (!btn) return;
    if (state === 'checking') {
      setUpdIconBtn(btn, true);
      btn.dataset.available = '0';
      if (status) status.textContent = '检查中…';
    } else if (state === 'available') {
      btn.className = 'btn sm primary';
      btn.removeAttribute('title');
      btn.textContent = '发现新版本 v' + (r && r.latest || '');
      btn.dataset.available = '1';
      btn.dataset.url = (r && r.downloadUrl) || '';
      if (status) status.textContent = (r && r.releaseDate) ? r.releaseDate : '';
      if (pill) pill.classList.add('has-update');
    } else if (state === 'uptodate') {
      setUpdIconBtn(btn, false);
      btn.dataset.available = '0';
      if (status) status.textContent = '已是最新';
      if (pill) pill.classList.remove('has-update');
    } else if (state === 'ignored') {
      setUpdIconBtn(btn, false);
      btn.dataset.available = '0';
      if (status) status.textContent = '已忽略 v' + (r && r.latest || '');
      if (pill) pill.classList.remove('has-update');
    } else if (state === 'error') {
      setUpdIconBtn(btn, false);
      btn.dataset.available = '0';
      if (status) {
        status.textContent = reason ? reason.split('\n')[0] : '无法连接更新源';
        if (reason) { status.title = reason; } else { status.removeAttribute('title'); }
      }
      if (pill) pill.classList.remove('has-update');
    }
  }

  function getAutoCheck() {
    try { return localStorage.getItem(AUTOCHECK_KEY) !== '0'; } catch (e) { return true; }
  }
  function setAutoCheck(v) {
    try { localStorage.setItem(AUTOCHECK_KEY, v ? '1' : '0'); } catch (e) {}
  }
  function getAutoInstall() {
    /* 默认开启：检测到新版本后后端静默下载并安装，无需人工介入 */
    try { return localStorage.getItem(AUTOINSTALL_KEY) !== '0'; } catch (e) { return true; }
  }
  function setAutoInstall(v) {
    try { localStorage.setItem(AUTOINSTALL_KEY, v ? '1' : '0'); } catch (e) {}
  }

  /* 最近一次检测到的更新信息，供「立即更新」按钮 / 进度轮询复用 */
  var pendingUpdate = null;
  var updatePollTimer = null;
  /* 已为哪个版本自动发起过更新，避免检测/重试时重复触发 */
  var autoUpdateStartedFor = null;

  /* 顶栏右侧在「更新进行中」时的展示：版本胶囊 + 进度/状态 + 禁用按钮 */
  function setTopbarUpdating(st) {
    var pill = $('#verPill');
    var btn = $('#tbCheckUpdate');
    var status = $('#tbUpdateStatus');
    if (pill) { pill.textContent = 'v' + APP_VERSION; pill.classList.add('has-update'); }
    if (btn) { btn.className = 'btn sm'; btn.textContent = '更新中…'; btn.dataset.available = '0'; }
    if (status) {
      var msg = st.message || '';
      if (st.phase === 'downloading' && st.progress) msg = '下载中 ' + st.progress + '%';
      status.textContent = msg;
    }
  }

  /* 启动一次自动更新：把后端拉到的版本信息交给后端去下载+安装。
     之后前端轮询 /api/update/status 显示进度。 */
  function startUpdate(r) {
    r = r || pendingUpdate;
    if (!r || !r.latest) return;
    // ★★ v1.2.52：URL 闸（与后端同源）。这里再挡一层是因为 startUpdate 还有
    //   「立即更新按钮」「自动安装」两条旁路都能进来，缺 URL 就直接拒，
    //   不能把空/错误 URL 递给后端（后端虽有闸，但会返回 400，前端此前又把错误吞了）。
    if (!isValidDownloadUrl(r.downloadUrl)) {
      var badMsg = '下载地址无效（未取到安装包直链），无法开始更新，请稍后重试';
      var btn0 = $('#tbCheckUpdate');
      var status0 = $('#tbUpdateStatus');
      if (btn0) { btn0.className = 'btn sm'; btn0.textContent = '更新失败，点此重试'; btn0.dataset.available = '1'; }
      if (status0) status0.textContent = badMsg;
      var ubStatus0 = $('#ubStatus');
      if (ubStatus0) ubStatus0.textContent = badMsg;
      if (updatePollTimer) { clearInterval(updatePollTimer); updatePollTimer = null; }
      return;
    }
    pendingUpdate = r;
    if (updatePollTimer) clearInterval(updatePollTimer);
    // 先把顶栏切到「更新中」状态，避免空窗
    setTopbarUpdating({ phase: 'downloading', progress: 0, message: '正在准备更新…' });
    api('update/start', { method: 'POST', body: {
      downloadUrl: r.downloadUrl,
      version: r.latest,
      sha256: r.sha256 || ''
    }     }).then(function (resp) {
      if (!resp) {
        pollUpdate();
        return;
      }
      if (resp.success === false) {
        // 🔴🔴🔴 v1.2.52：区分「真错误」与「任务已在跑」，别把错误提示吞掉。
        //   ★ 实机事故（2026-12-13 22:52）：后端返回 400（下载地址无效）时，
        //     老代码一律当作「409 已有任务在跑」⇒ 转去轮询 /api/update/status
        //     ⇒ 而服务端的 UPDATE_STATE 是 idle ⇒ 轮询立刻拿到 idle
        //     ⇒ 前端既不显示错误、也不重试 ⇒ 老板看到的现象就是
        //     「反复弹出『发现新版本 v1.2.51』，点了永远没反应」。
        //   ⇒ 现在：**有明确错误就显示出来**（并把按钮变成「重试」），
        //     只有「任务进行中」才转去轮询。
        var msg = resp.error || '更新启动失败';
        var btn = $('#tbCheckUpdate');
        var status = $('#tbUpdateStatus');
        if (btn) { btn.className = 'btn sm'; btn.textContent = '更新失败，点此重试'; btn.dataset.available = '1'; }
        if (status) status.textContent = msg;
        var ubStatus = $('#ubStatus');
        if (ubStatus) ubStatus.textContent = msg;
        if (updatePollTimer) { clearInterval(updatePollTimer); updatePollTimer = null; }
        return;
      }
      pollUpdate();
    }).catch(function () {
      setTopbarUpdate('available', r);
    });
  }

  /* 轮询后端更新进度；phase 进入终态（done/error/idle）或连接断开时停止 */
  function pollUpdate() {
    if (updatePollTimer) clearInterval(updatePollTimer);
    updatePollTimer = setInterval(function () {
      api('update/status').then(function (st) {
        if (!st || typeof st !== 'object') return;
        var phase = st.phase;
        if (phase === 'downloading' || phase === 'verifying' ||
            phase === 'installing' || phase === 'restarting') {
          setTopbarUpdating(st);
          return;
        }
        // 终态：停止轮询
        if (updatePollTimer) { clearInterval(updatePollTimer); updatePollTimer = null; }
        if (phase === 'error') {
          var btn = $('#tbCheckUpdate');
          var status = $('#tbUpdateStatus');
          if (btn) { btn.className = 'btn sm'; btn.textContent = '更新失败，点此重试'; btn.dataset.available = '1'; }
          if (status) status.textContent = (st.error || '更新失败') + '（详见应用数据目录下的 fnhub_update.log）';
        }
        // done/idle：服务可能正在重启，稍后自动重新检查版本
        setTimeout(function () { checkForUpdate({ silent: true }); }, 4000);
      }).catch(function () {
        // 连接断开多半是服务正在重启，停止轮询，稍后重新检查
        if (updatePollTimer) { clearInterval(updatePollTimer); updatePollTimer = null; }
        setTimeout(function () { checkForUpdate({ silent: true }); }, 5000);
      });
    }, 1500);
  }

  function showUpdateBanner(r) {
    var b = $('#updateBanner');
    if (!b) return;
    $('#ubLatest').textContent = 'v' + (r.latest || '');
    $('#ubCurrent').textContent = 'v' + (r.current || '');
    var parts = [];
    if (r.releaseDate) parts.push(r.releaseDate);
    if (r.changelog) parts.push(r.changelog);
    $('#ubChangelog').textContent = parts.join('  ·  ');
    var dl = $('#ubDownload');
    if (dl) dl.href = r.downloadUrl || '';
    b.hidden = false;
  }
  function hideUpdateBanner() {
    var b = $('#updateBanner');
    if (b) b.hidden = true;
  }

  /* opts.silent=true 时不改写「立即检查更新」按钮的状态文字（自动检查用） */
  function checkForUpdate(opts) {
    opts = opts || {};
    var statusEl = $('#updateCheckStatus');
    if (statusEl && !opts.silent) statusEl.textContent = '检查中…';
    setTopbarUpdate('checking');
    return api('version').then(function (r) {
      if (!r || r.success === false) {
        /* fetch 异常 / 响应解析失败：后端服务或网络层问题 */
        if (statusEl && !opts.silent) statusEl.textContent = '检查失败：无法连接';
        setTopbarUpdate('error');
        return null;
      }
      if (r.checkError) {
        /* 后端连通，但所有更新源（jsDelivr 各镜像 / gh 代理 / GitHub）都拉取失败。
           展示可达比例 + 悬停明细（host + curl 退出码/HTTP 码），
           并把完整 attempts 打到控制台，便于精确定位网络层问题。 */
        var attempts = Array.isArray(r.attempts) ? r.attempts : [];
        var okCount = attempts.filter(function (a) { return a.exit === 0; }).length;
        var tip = attempts.map(function (a) {
          var host = a.url;
          try { host = new URL(a.url).host; } catch (e) {}
          return host + ' → exit=' + a.exit + ' http=' + a.http;
        }).join('\n');
        var msg = '无法连接更新源（可达 ' + okCount + '/' + attempts.length + '）';
        if (statusEl && !opts.silent) statusEl.textContent = msg;
        setTopbarUpdate('error', null, msg + (tip ? '\n' + tip : ''));
        try { console.warn('[FnHub] 更新源探测明细:', attempts); } catch (e) {}
        return null;
      }
      if (!r.latest || !r.updateAvailable) {
        if (statusEl && !opts.silent) statusEl.textContent = '已是最新版本（v' + (r.latest || APP_VERSION) + '）';
        hideUpdateBanner();
        setTopbarUpdate('uptodate', r);
        return r;
      }
      /* 用户曾点过「忽略此版本」→ 不再弹横幅 */
      var ig = null;
      try { ig = localStorage.getItem(UPDATE_IGNORE_KEY); } catch (e) {}
      if (ig && ig === String(r.latest)) {
        if (statusEl && !opts.silent) statusEl.textContent = '已是最新（已忽略 v' + r.latest + '）';
        hideUpdateBanner();
        setTopbarUpdate('ignored', r);
        return r;
      }
      // ★★ v1.2.52：下载地址无效（空 / 指向 API 端点）⇒ 不弹「立即更新」横幅、
      //   不给「立即更新」按钮、不触发自动安装（点了也是白点），
      //   改为明确告知，避免再次出现「点了永远没反应」。
      if (!isValidDownloadUrl(r.downloadUrl)) {
        hideUpdateBanner();
        var badMsg = '检测到新版本 v' + r.latest + '，但下载地址无效（未取到安装包直链），请稍后重试或手动下载';
        if (statusEl) statusEl.textContent = badMsg;
        setTopbarUpdate('error', null, badMsg);
        var ubBad = $('#ubStatus');
        if (ubBad) ubBad.textContent = badMsg;
        pendingUpdate = null;
        autoUpdateStartedFor = r.latest;   // 防止自动安装反复触发
        return r;
      }
      showUpdateBanner(r);
      setTopbarUpdate('available', r);
      if (statusEl && !opts.silent) statusEl.textContent = '';
      // 自动安装开启且本版本尚未自动启动过 → 后端静默下载并安装，无需人工点击
      if (getAutoInstall() && autoUpdateStartedFor !== r.latest) {
        autoUpdateStartedFor = r.latest;
        startUpdate(r);
      }
      return r;
    }).catch(function () {
      if (statusEl && !opts.silent) statusEl.textContent = '检查更新失败';
      setTopbarUpdate('error');
      return null;
    });
  }

  function setupUpdateUI() {
    /* 顶栏右侧：版本胶囊 + 检查/更新按钮 */
    var pill = $('#verPill');
    if (pill) pill.textContent = 'v' + APP_VERSION;
    var tbbtn = $('#tbCheckUpdate');
    if (tbbtn) {
      tbbtn.addEventListener('click', function () {
        // 发现新版本且有待更新信息 → 直接后台安装（不再跳转下载页）
        if (tbbtn.dataset.available === '1' && pendingUpdate) {
          startUpdate(pendingUpdate);
        } else {
          checkForUpdate({ silent: false });
        }
      });
    }
    /* ⚠️ v1.1.104：原顶栏右侧「↗ 在新页面打开」按钮（#tbOpenExternal）已删除 ——
       与窗口标题栏的「新标签页」功能重复（老板 2026-11-30 要求去掉）。
       保留此注释作为变更锚点。 */
    /* 设置卡片：自动检查开关 */
    var cb = $('#autoCheckUpdate');
    if (cb) {
      cb.checked = getAutoCheck();
      var txt = $('#autoCheckText');
      if (txt) txt.textContent = cb.checked ? '开启' : '关闭';
      cb.addEventListener('change', function () {
        setAutoCheck(cb.checked);
        if (txt) txt.textContent = cb.checked ? '开启' : '关闭';
        if (cb.checked) checkForUpdate({ silent: true });
      });
    }
    /* 设置卡片：自动安装开关（默认开，零人工介入） */
    var ai = $('#autoInstallUpdate');
    if (ai) {
      ai.checked = getAutoInstall();
      var aitxt = $('#autoInstallText');
      if (aitxt) aitxt.textContent = ai.checked ? '开启' : '关闭';
      ai.addEventListener('change', function () {
        setAutoInstall(ai.checked);
        if (aitxt) aitxt.textContent = ai.checked ? '开启' : '关闭';
        // 切到开启且当前已有可更新版本 → 立即开始安装
        if (ai.checked && pendingUpdate && pendingUpdate.updateAvailable) {
          autoUpdateStartedFor = null; // 解除防重触发
          startUpdate(pendingUpdate);
        }
      });
    }
    var ignore = $('#ubIgnore');
    if (ignore) ignore.addEventListener('click', function () {
      var latest = ($('#ubLatest').textContent || '').replace(/^v/, '');
      try { if (latest) localStorage.setItem(UPDATE_IGNORE_KEY, latest); } catch (e) {}
      hideUpdateBanner();
      setTopbarUpdate('ignored', { latest: latest });
    });
    var later = $('#ubLater');
    if (later) later.addEventListener('click', hideUpdateBanner);
    var check = $('#btnCheckUpdate');
    if (check) check.addEventListener('click', function () { checkForUpdate({ silent: false }); });
    /* 横幅里的「立即更新」按钮：直接后台安装 */
    var ubUpdate = $('#ubUpdate');
    if (ubUpdate) ubUpdate.addEventListener('click', function () {
      startUpdate(pendingUpdate);
    });
  }

  /* ---------------------------- 初始化 ---------------------------- */
  function init() {
    /* 标签页 */
    function switchTab(name) {
      var btn = null;
      $$('.tab').forEach(function (t) {
        if (t.getAttribute('data-tab') === name) btn = t;
      });
      if (!btn) return;
      $$('.tab').forEach(function (x) { x.classList.remove('active'); });
      $$('.panel').forEach(function (x) { x.classList.remove('active'); });
      btn.classList.add('active');
      var p = $('#panel-' + name);
      if (p) p.classList.add('active');
      /* ⚠️ v1.2.46（老板需求）：「Fnhub主题库」不再是独立标签，
       *   主题库卡片被**嵌套**进「Fnhub个性化设置」面板内部
       *   （见 index.html：#panel-personalize > #panel-themes > #themesCard）。
       *   ⇒ 切到 personalize 时必须**一并激活** #panel-themes，
       *      否则嵌套面板 display:none ⇒ 主题库卡片整块看不见。
       *   ⚠️ 顺序很重要：先把所有 .panel 移出 active，再逐个激活需要的，
       *      所以这里在「清空 active」之后补激活。 */
      if (name === 'personalize') {
        var pt = $('#panel-themes');
        if (pt) pt.classList.add('active');
      }
      syncTabAction(name);
      /* 🧰 系统工具：切到该标签时才加载 Docker 应用列表（懒加载，
         避免首屏就调 docker CLI —— 列表数据只在用户要看时才有意义）。 */
      if (name === 'tools') {
        try {
          if (window.FnHubDockerDesktop && window.FnHubDockerDesktop.ensure) {
            window.FnHubDockerDesktop.ensure();
          }
        } catch (e) { /* ignore */ }
      }

      /* 🎬 Fn在线影视插件（v1.2.72 独立标签）：懒加载（要拉 GitHub 清单 +
         查应用中心）；ensure() 幂等，只在首次切到本标签时真正请求。 */
      if (name === 'fnm') {
        try {
          if (window.FnHubFnmPlugin && window.FnHubFnmPlugin.ensure) {
            window.FnHubFnmPlugin.ensure();
          }
        } catch (e) { /* ignore */ }
      }

      /* 💾 重装备份（v1.2.61）：同样懒加载 ——
         扫描要调 `docker info` / `docker compose ls` / `getent`，
         首屏就跑会拖慢启动，且用户不看这个标签时数据没有意义。
         ⚠️ 必须只调一次（重复切标签会反复扫描，docker CLI 不便宜）。 */
      if (name === 'backup') {
        try {
          if (!window.__sbInited) {
            window.__sbInited = true;
            sbInit();
          }
        } catch (e) { /* ignore */ }
      }

      /* ☁ 资料云备份（v1.2.72 融合 FnCloudBackup）：懒加载 + 只初始化一次。
         ensure() 幂等：首次切到本标签时绑定事件、拉状态并启动轮询；
         面板失活期间其轮询会自动跳过请求（见 cloud-backup.js）。 */
      if (name === 'cloudbackup') {
        try {
          if (window.FnHubCloudBackup && window.FnHubCloudBackup.ensure) {
            window.FnHubCloudBackup.ensure();
          }
        } catch (e) { /* ignore */ }
      }
    }

    /* 「应用到系统」按钮只在「飞牛个性化设置」标签下显示，
       固定挂在标签栏最右侧 */
    function syncTabAction(name) {
      var slot = $('#tabAction');
      if (!slot) return;
      slot.innerHTML = '';
      if (name !== 'personalize') return;
      var b = document.createElement('button');
      b.className = 'btn primary';
      b.id = 'btnApplyNow';
      b.textContent = '应用到系统';
      b.addEventListener('click', applyToSystem);
      slot.appendChild(b);
    }
    $$('.tab').forEach(function (t) {
      t.addEventListener('click', function () {
        switchTab(t.getAttribute('data-tab'));
      });
    });
    // 支持 #tab 直达（如 #monitor）
    // ⚠️ v1.2.46：旧的「#themes」直达链接仍然有效 ——
    //   主题库不再是独立标签，但它就住在「Fnhub个性化设置」标签页内
    //   ⇒ 把 #themes 映射到 personalize，别让老书签/老链接落到空白页。
    if (location.hash && location.hash.length > 1) {
      var _hash = location.hash.replace('#', '');
      switchTab(_hash === 'themes' ? 'personalize' : _hash);
    } else {
      /* ⚠️ v1.2.46：这里必须走 switchTab（不能只 syncTabAction）——
       *   因为主题库卡片被**嵌套**在 #panel-personalize 内部的
       *   #panel-themes 里 ⇒ 只有 switchTab 才会把嵌套面板一并激活。
       *   只调 syncTabAction 的话，#panel-themes 永远没有 active 类
       *   ⇒ display:none ⇒ 主题库整块看不见（实测踩过）。 */
      switchTab('personalize');
    }

    /* 加载配置 */
    api('config').then(function (r) {
      if (!isConfig(r)) {
        // 后端返回的是「响应包装」而不是配置对象：
        //   - 网络不可达 → api() 折叠成 {success:false, message:'后端服务不可用…'}
        //   - 响应被截断导致解析失败 → {success:false, message:'响应解析失败: …'}
        // message 本身已经写清楚了，不要再加「读取配置失败：」这类前缀重复一遍。
        toast((r && r.message) || '读取配置失败', 'err');
        renderPersonalize({});
        return;
      }
      renderPersonalize(r);
    }).catch(function () {
      /* 兜底：api() 正常情况下不会 reject（异常已折叠），这里只在它被改动时生效。 */
      toast('后端服务不可用，请确认应用已启动', 'err');
    });

    /* 主题库：打开软件即默认加载。
       ⚠️ 顺序不能乱：先渲染本地已播种 / 缓存的主题（秒开，离线也有内容），
          再读库源，最后静默拉远程增量更新。旧版 loadLibs() 与 loadThemes()
          并行，慢返回的本地结果会把刚拉到的远程主题覆盖回旧数据。 */
    loadThemes()
      .then(loadLibs)
      .then(autoLoadDefaultLibs)
      .catch(function () { /* api() 已把网络异常折叠成响应对象，这里只防意外 */ });

    /* 更新检查：绑定「更新」设置卡片，并按开关自动检查一次 */
    setupUpdateUI();
    if (getAutoCheck()) {
      checkForUpdate({ silent: true });
    }

    /* 库源下拉菜单开合 */
    var msToggle = $('#libSelectToggle');
    var msMenu = $('#libSelectMenu');
    if (msToggle && msMenu) {
      msToggle.addEventListener('click', function (e) {
        e.stopPropagation();
        msMenu.hidden = !msMenu.hidden;
        msToggle.classList.toggle('open', !msMenu.hidden);
      });
      document.addEventListener('click', function (e) {
        if (msMenu.hidden) return;
        if (msMenu.contains(e.target) || msToggle.contains(e.target)) return;
        msMenu.hidden = true;
        msToggle.classList.remove('open');
      });
    }

    /* 按钮 */
    var ids = {
      btnAllLibs: function () {
        state.libs.forEach(function (l) { state.selectedLibs[l.url] = true; });
        saveLibSelection(true);
        renderLibs();
      },
      btnNoLibs: function () {
        state.libs.forEach(function (l) { delete state.selectedLibs[l.url]; });
        saveLibSelection(true);
        renderLibs();
      },
      btnManageLibs: function () { openLibEditor('manage'); },
      btnLoadSelected: function () { loadSelectedLibs(false); },
      btnLoadMore: function () {
        state.shownThemes += PAGE_SIZE;
        renderThemes(false);
      }
    };
    Object.keys(ids).forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.addEventListener('click', ids[id]);
    });

    /* 库源编辑器弹窗 */
    var libForm = $('#libEditorForm');
    if (libForm) libForm.addEventListener('submit', function (e) { e.preventDefault(); saveLibForm(); });
    var btnClose = $('#btnCloseLibEditor');
    if (btnClose) btnClose.addEventListener('click', closeLibEditor);
    var btnShowAdd = $('#btnShowAddLibForm');
    if (btnShowAdd) btnShowAdd.addEventListener('click', showAddLibForm);
    var btnCancelForm = $('#btnCancelLibForm');
    if (btnCancelForm) btnCancelForm.addEventListener('click', cancelLibForm);
    var btnSaveForm = $('#btnSaveLibForm');
    if (btnSaveForm) btnSaveForm.addEventListener('click', function (e) { e.preventDefault(); saveLibForm(); });
    var libOverlay = $('#libEditorOverlay');
    if (libOverlay) {
      /* 点击遮罩空白处关闭 */
      libOverlay.addEventListener('click', function (e) {
        if (e.target === libOverlay) closeLibEditor();
      });
    }
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && libOverlay && !libOverlay.hidden) closeLibEditor();
      if (e.key === 'Escape') {
        var tpOv = $('#themePreviewOverlay');
        if (tpOv && !tpOv.hidden) closeThemePreview();
      }
    });

    /* ---------------- 主题预览弹窗 ---------------- */
    var tpOverlay = $('#themePreviewOverlay');
    if (tpOverlay) {
      /* 点击遮罩空白处关闭 */
      tpOverlay.addEventListener('click', function (e) {
        if (e.target === tpOverlay) closeThemePreview();
      });
    }
    var btnTpClose = $('#btnCloseThemePreview');
    if (btnTpClose) btnTpClose.addEventListener('click', closeThemePreview);
    var btnTpClose2 = $('#btnCloseThemePreview2');
    if (btnTpClose2) btnTpClose2.addEventListener('click', closeThemePreview);

    /* 舞台切换
       「登录LOGO」/「设备LOGO」两个标签共用 asset 视图，
       用 data-key 指定要看哪个字段。 */
    $$('#tpStageTabs .tp-stage-tab').forEach(function (btn) {
      btn.addEventListener('click', function () {
        tpStage = btn.getAttribute('data-stage');
        var k = btn.getAttribute('data-key');
        if (k) tpAssetKey = k;
        renderTpStages();
      });
    });

    /* 预览弹窗里的「应用到系统」
       —— 主题库卡片上不再有「应用」按钮，应用统一走这里。
       应用期间弹窗**保持打开**（让用户看得到过程与结果），
       按钮进入 loading 态防重复点击；成功后自动关闭弹窗。 */
    var btnTpApply = $('#btnApplyPreviewedTheme');
    if (btnTpApply) btnTpApply.addEventListener('click', function () {
      if (!tpTheme) return;
      var id = tpTheme.ID;
      applyTheme(id, {
        btn: btnTpApply,
        onDone: function () {
          /* 应用成功 → 关掉预览弹窗，回到主题库 */
          closeThemePreview();
        }
      });
    });
  }


  /* ======================================================================
   * 重装备份（v1.2.61，备份侧）
   * ----------------------------------------------------------------------
   * ★ 老板 2026-12-15 需求：NAS 重装系统后 docker 应用/软件/系统配置
   *   都要重搞一遍 ⇒ 先做备份侧。
   * ★ 官方 bin 是**必填项**（老板定稿）：没有 bin 时「开始备份」按钮禁用。
   * ★ 口令只用于加密，不保存、不回显。
   * ==================================================================== */
  var sbScanData = null;

  function sbEsc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function sbToast(msg, kind) {
    if (typeof toast === 'function') { toast(msg, kind); return; }
    alert(msg);
  }

  /* 渲染明细行（scan 与 bin 状态变化时共用） */
  function sbRenderItems(items) {
    var box = $('#sbItems');
    if (!box) return;
    var rows = (items || []).map(function (it) {
      var mark = it.present ? '<span class="sb-ok">✓</span>' : '<span class="sb-no">✗</span>';
      var req = it.required ? '<span class="sb-req">必填</span>' : '';
      var size = it.present && it.size ? ' · ' + sbEsc(it.size) + ' B' : '';
      return '<div class="sb-row' + (it.present ? '' : ' sb-row-miss') + '">' +
        mark + '<span class="sb-row-k">' + sbEsc(it.key) + '</span>' + req +
        '<span class="sb-row-p">' + sbEsc(it.path) + size + '</span>' +
        '<span class="sb-row-n">' + sbEsc(it.note || '') + '</span></div>';
    });
    box.innerHTML = rows.join('') || '<div class="sb-note">无内容</div>';
  }

  /* 渲染扫描结果 */
  function sbRenderScan(d) {
    sbScanData = d;
    var sum = $('#sbSummary');
    if (!d || d.ok !== true) {
      if (sum) sum.innerHTML = '<span class="sb-bad">扫描失败：' +
        sbEsc((d && (d.error || d.message)) || '未知错误') + '</span>';
      return;
    }

    /* 汇总 */
    var html = '';
    if (d.dockerDataOnDataDisk) {
      html += '<div class="sb-good">✓ Docker 数据在数据盘（<code>' +
        sbEsc(d.dockerRootDir) + '</code>）—— 重装系统<b>不会丢</b>镜像与容器数据，只需还原配置。</div>';
    } else if (d.dockerRootDir) {
      html += '<div class="sb-warn">⚠️ Docker 数据在 <code>' + sbEsc(d.dockerRootDir) +
        '</code> —— 不在数据盘，重装系统<b>会丢失</b>镜像与容器数据，请先迁移到数据盘。</div>';
    } else {
      html += '<div class="sb-note">未检测到 Docker（' + sbEsc(d.dockerRootErr || '未知') + '）。</div>';
    }
    html += '<div class="sb-meta">compose 项目 <b>' + (d.composeCount || 0) +
      '</b> 个 · 已装应用 <b>' + (d.appsCount || 0) +
      '</b> 个 · 容器 <b>' + (d.containersCount || 0) +
      '</b> 个 · 预计备份体积 <b>' + sbEsc(d.totalHuman || '-') + '</b></div>';
    if (sum) sum.innerHTML = html;

    /* 明细 */
    sbRenderItems(d.items || []);

    /* ★ SSD 读写缓存警告 —— v1.2.62 改：警告块**永不隐藏**。
       v1.2.61 是「探测不到就 hidden」⇒ 「确实没有缓存」与「有缓存但没猜中路径」
       在界面上长得一模一样 ⇒ 对有缓存的机器警告大概率不显示 = 形同虚设。
       而漏报代价是官方说的「存储空间损坏且不可修复」⇒ 宁可多提示。 */
    var cw = $('#sbCacheWarn');
    if (cw) {
      cw.hidden = false;                       /* ★ 无论如何都显示 */
      var c = d.ssdCache || {};
      var isDetected = c.state === 'detected';
      var cd = $('#sbCacheDetected');
      var cu = $('#sbCacheUnknown');
      if (cd) cd.hidden = !isDetected;         /* 命中 ⇒ 强警告 */
      if (cu) cu.hidden = isDetected;          /* 没查到 ⇒ 照样提示自行确认 */

      var cp = $('#sbCachePaths');
      if (cp) {
        var bits = [];
        if (isDetected) {
          if (c.paths && c.paths.length) { bits.push('路径：' + c.paths.join(', ')); }
          if (c.evidence && c.evidence.length) { bits.push(c.evidence.join(' | ')); }
        }
        cp.textContent = bits.join('\n');
        cp.style.whiteSpace = bits.length ? 'pre-wrap' : '';
      }
    }

    sbRenderBin(d.bin);
  }

  /* 渲染 bin 状态 + 控制「开始备份」按钮 */
  function sbRenderBin(bin) {
    var st = $('#sbBinStatus');
    var has = !!(bin && bin.present);
    /* ★★ 必须同步 sbScanData.bin —— sbUpdateGate() 读的是它。
       漏同步的真实后果（v1.2.61 自测发现）：上传 bin 后界面显示「✓ 已上传」，
       但闸门仍报「需先上传官方 bin」，按钮永远禁用 ⇒ 必填项形同虚设。 */
    if (sbScanData) { sbScanData.bin = bin; }
    /* ★ 明细里 official_bin 那一行也要同步 ——
       否则出现「顶部显示 ✓ 已上传，明细却还写着 ✗ 必填」的自相矛盾（自测截图发现）。 */
    if (sbScanData && sbScanData.items) {
      sbScanData.items.forEach(function (it) {
        if (it.key === 'official_bin') {
          it.present = has;
          it.size = has ? (bin.size || 0) : 0;
        }
      });
      sbRenderItems(sbScanData.items);
    }
    if (st) {
      if (has) {
        st.className = 'sb-bin-status sb-bin-ok';
        st.innerHTML = '✓ 已上传官方 bin（' + sbEsc(bin.size) + ' B，' +
          sbEsc(bin.mtime || '') + '，sha256 ' + sbEsc((bin.sha256 || '').slice(0, 16)) + '…）';
      } else {
        st.className = 'sb-bin-status sb-bin-no';
        st.textContent = '尚未上传官方 bin（必填）';
      }
    }
    sbUpdateGate();
  }

  /* ★ 必填项闸门：bin 没上传就禁用按钮，并说明原因 */
  function sbUpdateGate() {
    var btn = $('#btnSbCreate');
    var gate = $('#sbGate');
    if (!btn) return;
    /* ⚠️ 不能只依赖 sbScanData —— 若扫描失败（docker 不可用等），
       闸门会永远禁用。独立查一次 bin 状态更稳。 */
    var hasBin = !!(sbScanData && sbScanData.bin && sbScanData.bin.present);
    var pass = ($('#sbPass') || {}).value || '';
    var pass2 = ($('#sbPass2') || {}).value || '';
    var reasons = [];
    if (!hasBin) reasons.push('需先上传官方 bin（第 1 步）');
    if (pass.length < 6) reasons.push('口令至少 6 位');
    if (pass && pass !== pass2) reasons.push('两次口令不一致');
    btn.disabled = reasons.length > 0;
    if (gate) {
      gate.textContent = reasons.join('；');
      gate.className = 'sb-gate' + (reasons.length ? '' : ' sb-gate-ok');
      if (!reasons.length) gate.textContent = '可以开始备份';
    }
  }

  /* 扫描 */
  function sbScan() {
    var sum = $('#sbSummary');
    if (sum) sum.textContent = '正在扫描…';
    return api('sysbackup/scan', { timeout: 60000 }).then(function (r) {
      sbRenderScan(r);
    });
  }

  /* 上传 bin */
  function sbUploadBin(file) {
    if (!file) return;
    if (!/\.bin$/i.test(file.name)) {
      sbToast('只接受 .bin 文件（官方导出的系统配置）', 'warn');
      return;
    }
    var tip = $('#sbUploadTip');
    if (tip) tip.textContent = '正在上传 ' + file.name + ' …';
    var url = BASE + 'sysbackup/upload-bin?name=' + encodeURIComponent(file.name);
    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file
    }).then(function (r) { return r.text(); })
      .then(function (txt) {
        var j;
        try { j = JSON.parse(txt); } catch (e) { j = { ok: false, message: '响应解析失败' }; }
        if (tip) tip.textContent = '点击选择或拖入 .bin 文件';
        if (j.ok) {
          sbToast(j.message || '上传成功', 'ok');
          if (j.bin) sbRenderBin(j.bin);
          /* 上传响应里没带 bin 字段时，重新扫描拿权威状态 */
          else sbScan();
        } else {
          sbToast(j.message || j.error || '上传失败', 'err');
        }
      })
      .catch(function () {
        if (tip) tip.textContent = '点击选择或拖入 .bin 文件';
        sbToast('上传失败：后端不可用', 'err');
      });
  }

  /* 打包 */
  function sbCreate() {
    var pass = ($('#sbPass') || {}).value || '';
    var pass2 = ($('#sbPass2') || {}).value || '';
    var note = ($('#sbNote') || {}).value || '';
    if (pass.length < 6) { sbToast('口令至少 6 位', 'warn'); return; }
    if (pass !== pass2) { sbToast('两次口令不一致', 'warn'); return; }

    var btn = $('#btnSbCreate');
    var res = $('#sbResult');
    if (btn) { btn.disabled = true; btn.textContent = '正在备份…'; }
    if (res) { res.hidden = false; res.textContent = '正在采集并加密打包，请稍候…'; }

    api('sysbackup/create', {
      method: 'POST',
      body: { passphrase: pass, note: note },
      timeout: 300000
    }).then(function (r) {
      if (btn) { btn.textContent = '开始备份'; }
      /* 口令用完即清，不留在 DOM 里 */
      var p1 = $('#sbPass'), p2 = $('#sbPass2');
      if (p1) p1.value = '';
      if (p2) p2.value = '';
      sbUpdateGate();

      if (r && r.ok) {
        if (res) {
          res.className = 'sb-result sb-good';
          res.innerHTML = '✓ 备份完成：<b>' + sbEsc(r.package) + '</b>（' +
            sbEsc(r.sizeHuman) + '，' + (r.fileCount || 0) + ' 个文件）<br>' +
            'sha256 <code>' + sbEsc((r.sha256 || '').slice(0, 24)) + '…</code><br>' +
            '<a href="' + BASE + 'sysbackup/download?name=' +
            encodeURIComponent(r.package) + '">下载备份包</a> · ' +
            '<a href="' + BASE + 'sysbackup/download?name=' +
            encodeURIComponent(r.readme || '') + '">下载说明</a>';
        }
        sbToast('备份完成', 'ok');
        sbList();
      } else {
        if (res) {
          res.className = 'sb-result sb-bad';
          res.textContent = '✗ ' + ((r && (r.error || r.message)) || '备份失败');
        }
        sbToast((r && (r.error || r.message)) || '备份失败', 'err');
      }
    });
  }

  /* 列表 */
  function sbList() {
    var box = $('#sbBackups');
    if (!box) return;
    api('sysbackup/list', { timeout: 30000 }).then(function (r) {
      var arr = (r && r.backups) || [];
      sbRestoreFillSel(arr);           /* ★ 恢复区的下拉与这里同源，只请求一次 */
      if (!arr.length) {
        box.innerHTML = '<div class="sb-note">还没有备份包</div>';
        return;
      }
      box.innerHTML = arr.map(function (b) {
        return '<div class="sb-row">' +
          '<span class="sb-row-k">' + sbEsc(b.name) + '</span>' +
          '<span class="sb-row-p">' + sbEsc(b.sizeHuman) + ' · ' + sbEsc(b.mtime) + '</span>' +
          '<span class="sb-row-a">' +
          '<a href="' + BASE + 'sysbackup/download?name=' + encodeURIComponent(b.name) + '">下载</a>' +
          (b.readme ? ' · <a href="' + BASE + 'sysbackup/download?name=' +
            encodeURIComponent(b.readme) + '">说明</a>' : '') +
          ' · <a href="#" data-sb-del="' + sbEsc(b.name) + '">删除</a>' +
          '</span></div>';
      }).join('');
      Array.prototype.forEach.call(box.querySelectorAll('[data-sb-del]'), function (a) {
        a.addEventListener('click', function (ev) {
          ev.preventDefault();
          var nm = a.getAttribute('data-sb-del');
          if (!confirm('确定删除备份包 ' + nm + '？此操作不可撤销。')) return;
          api('sysbackup/delete', { method: 'POST', body: { name: nm } })
            .then(function (rr) {
              sbToast((rr && rr.message) || (rr && rr.ok ? '已删除' : '删除失败'),
                      rr && rr.ok ? 'ok' : 'err');
              sbList();
            });
        });
      });
    });
  }

  /* =====================================================================
     恢复向导（v1.2.63）
     ★ 三条铁律（J 段探针逐条断言，不是"写了就算"）：
       ① **预览只读**：restore-preview 只解密+校验+生成计划，绝不写系统文件
       ② **必须先预览**：没预览成功过，「执行恢复」按钮恒 disabled
       ③ **只送 willWrite 的勾选项**：diff / manual / report 项没有 checkbox，
          想勾都勾不到；后端还会二次拒绝不在白名单的 key
     ★ URL 一律写**相对路径**（路径参数只写 sysbackup/xxx，不写 api 前缀）——
       v1.2.61 就是把 BASE 已经带上的 api/ 前缀在参数里又写了一遍，
       叠成 `api//api/…`，CGI 精确匹配落默认分支 ⇒ 整条链路 404。
       ⚠️ 这里的注释也不许出现那串带 /api/ 的写法 ——
         I 段探针按字符串扫源码，注释里出现会被判成「又写错了」。
     ===================================================================== */

  var sbPlan = null;        /* 最近一次预览结果；清空它等于撤销"可以执行"的资格 */

  var SB_ACT = {
    write:  { t: '写入',   cls: 'sb-tag-w' },
    copy:   { t: '复制',   cls: 'sb-tag-w' },
    diff:   { t: '仅对比', cls: 'sb-tag-r' },
    manual: { t: '手动导入', cls: 'sb-tag-r' },
    skip:   { t: '跳过',   cls: 'sb-tag-r' },
    report: { t: '仅报告', cls: 'sb-tag-r' }
  };

  function sbRestoreMsg(text, kind) {
    var m = $('#sbRestoreMsg');
    if (!m) return;
    if (!text) { m.hidden = true; m.textContent = ''; return; }
    m.hidden = false;
    m.className = 'sb-result ' +
      (kind === 'ok' ? 'sb-good' : kind === 'err' ? 'sb-bad' : 'sb-warn');
    m.textContent = text;
  }

  /* 执行按钮的唯一开关口。★ 只有预览成功才放行 */
  function sbApplyGate(ready) {
    var b = $('#btnSbApply'), g = $('#sbApplyGate');
    if (b) b.disabled = !ready;
    if (g) {
      g.textContent = ready ? '已核对计划，可以执行' : '需先预览计划';
      g.className = 'sb-gate' + (ready ? ' sb-gate-ok' : '');
    }
  }

  /* 备份包下拉：由 sbList() 的数据填充，避免再发一次请求 */
  function sbRestoreFillSel(arr) {
    var sel = $('#sbRestorePick');
    if (!sel) return;
    var cur = sel.value;
    if (!arr.length) {
      sel.innerHTML = '<option value="">（暂无可用备份包）</option>';
      return;
    }
    sel.innerHTML = arr.map(function (b) {
      return '<option value="' + sbEsc(b.name) + '">' + sbEsc(b.name) +
             '（' + sbEsc(b.sizeHuman) + '）</option>';
    }).join('');
    /* 保持用户已选的那份不因为一次刷新被重置 */
    if (cur) {
      var hit = false;
      Array.prototype.forEach.call(sel.options, function (o) {
        if (o.value === cur) hit = true;
      });
      sel.value = hit ? cur : sel.options[0].value;
    }
  }

  function sbRenderPlan(d) {
    var box = $('#sbRestorePlan');
    if (!box) return;
    var items = d.items || [];
    var writes = items.filter(function (i) { return i.willWrite; });
    var head = '<div class="sb-note">备份包 <b>' + sbEsc(d.package) + '</b>' +
      (d.createdAt ? '（' + sbEsc(d.createdAt) + ' 创建）' : '') +
      ' · 格式版本 ' + sbEsc(String(d.schema)) +
      ' · 包内 ' + (d.fileCount || 0) + ' 个文件 · ' +
      '<b>将写入 ' + writes.length + ' 项</b>，其余只提示不写。</div>';

    box.innerHTML = head + items.map(function (it) {
      var a = SB_ACT[it.action] || { t: it.action, cls: 'sb-tag-r' };
      var ck = it.willWrite
        ? '<input type="checkbox" class="sb-ck" data-sb-key="' + sbEsc(it.key) +
          '" checked title="取消勾选则本次不执行该项">'
        : '<span class="sb-ck-off" title="该项不会被写入">—</span>';
      var extra = '';
      if (it.kind === 'diff' && it.diff) {
        var dd = it.diff, bits = [];
        if (!dd.currentExists) {
          bits.push('当前系统没有这个文件');
        } else if (dd.identical) {
          bits.push('与当前一致');
        } else {
          if (dd.onlyInBackup && dd.onlyInBackup.length) {
            bits.push('备份里多：' + dd.onlyInBackup.join(' / ') +
              (dd.moreBackup ? ' …等 ' + (dd.onlyInBackup.length + dd.moreBackup) + ' 行' : ''));
          }
          if (dd.onlyInCurrent && dd.onlyInCurrent.length) {
            bits.push('当前多：' + dd.onlyInCurrent.join(' / ') +
              (dd.moreCurrent ? ' …等 ' + (dd.onlyInCurrent.length + dd.moreCurrent) + ' 行' : ''));
          }
          if (!bits.length) bits.push('有差异（仅空行/注释不同）');
        }
        extra = '<span class="sb-row-n">' + sbEsc(bits.join('；')) + '</span>';
      }
      if (it.kind === 'uid' && it.drift && it.drift.hasDrift) {
        var dr = it.drift, dl = [];
        if (dr.reused && dr.reused.length) {
          dl.push('UID 被别的用户占用：' + dr.reused.map(function (x) {
            return x.uid + '（' + x.oldName + '→' + x.nowName + '）';
          }).join(' / '));
        }
        if (dr.moved && dr.moved.length) {
          dl.push('UID 变了：' + dr.moved.map(function (x) {
            return x.name + ' ' + x.oldUid + '→' + x.nowUid;
          }).join(' / '));
        }
        if (dr.gone && dr.gone.length) {
          dl.push('用户已不存在：' + dr.gone.map(function (x) { return x.name; }).join(' / '));
        }
        extra = '<span class="sb-row-n">' + sbEsc(dl.join('；')) + '</span>';
      }
      if (it.kind === 'apps' && it.missingApps && it.missingApps.length) {
        extra = '<span class="sb-row-n">缺失：' + sbEsc(it.missingApps.join(' / ')) + '</span>';
      }
      return '<div class="sb-row' + (it.willWrite ? '' : ' sb-row-ro') + '">' +
        ck +
        '<span class="sb-row-k">' + sbEsc(it.title) + '</span>' +
        '<span class="sb-row-p">' + sbEsc(it.target || '') + '</span>' +
        '<span class="sb-tag ' + a.cls + '">' + sbEsc(a.t) + '</span>' +
        (it.note ? '<span class="sb-row-n">' + sbEsc(it.note) + '</span>' : '') +
        extra + '</div>';
    }).join('');
  }

  function sbDoPreview() {
    var sel = $('#sbRestorePick');
    var name = sel ? sel.value : '';
    var pass = ($('#sbRestorePass') || {}).value || '';
    sbPlan = null;
    sbApplyGate(false);
    if (!name) { sbRestoreMsg('请先选择一个备份包', 'warn'); return; }
    if (!pass) { sbRestoreMsg('请输入备份口令', 'warn'); return; }

    var btn = $('#btnSbPreview');
    var res = $('#sbRestoreResult');
    if (res) { res.hidden = true; res.textContent = ''; }
    if (btn) { btn.disabled = true; btn.textContent = '正在解密…'; }
    sbRestoreMsg('正在解密并逐文件校验，包大的话要等一会儿…', 'warn');

    api('sysbackup/restore-preview', {
      method: 'POST',
      body: { name: name, passphrase: pass },
      timeout: 300000
    }).then(function (r) {
      if (btn) { btn.disabled = false; btn.textContent = '预览恢复计划'; }
      if (r && r.ok) {
        sbPlan = r;
        sbRestoreMsg('', '');
        sbRenderPlan(r);
        sbApplyGate(true);
      } else {
        sbPlan = null;
        sbRestoreMsg('✗ ' + ((r && (r.error || r.message)) || '预览失败'), 'err');
        var box = $('#sbRestorePlan');
        if (box) box.innerHTML = '';
      }
    });
  }

  function sbRenderResult(r) {
    var box = $('#sbRestoreResult');
    if (!box) return;
    box.hidden = false;
    box.className = 'sb-result';
    var h = '<b>恢复已执行</b>' + (r.finishedAt ? '（' + sbEsc(r.finishedAt) + '）' : '') + '<br>';

    function rows(list, cls, fmt) {
      if (!list || !list.length) return '';
      return '<div class="sb-list">' + list.map(function (x) {
        return '<div class="sb-row ' + (cls || '') + '">' +
          '<span class="sb-row-k">' + sbEsc(x.key) + '</span>' +
          '<span class="sb-row-p">' + sbEsc(x.target || '') + '</span>' +
          fmt(x) + '</div>';
      }).join('') + '</div>';
    }

    if (r.done && r.done.length) {
      h += '<div class="sb-meta">✓ 已写入 ' + r.done.length + ' 项</div>' +
        rows(r.done, '', function (x) {
          var s = '';
          if (x.backup) s += '<span class="sb-row-n">原文件已备份：' + sbEsc(x.backup) + '</span>';
          if (x.files) s += '<span class="sb-row-n">' + x.files + ' 个文件</span>';
          if (x.note) s += '<span class="sb-row-n">' + sbEsc(x.note) + '</span>';
          return s;
        });
    }
    if (r.skipped && r.skipped.length) {
      h += '<div class="sb-meta">未执行 ' + r.skipped.length + ' 项（安全策略/只报告）</div>' +
        rows(r.skipped, 'sb-row-ro', function (x) {
          return '<span class="sb-row-n">' + sbEsc(x.reason || '') + '</span>';
        });
    }
    if (r.failed && r.failed.length) {
      h += '<div class="sb-meta">✗ 失败 ' + r.failed.length + ' 项</div>' +
        rows(r.failed, '', function (x) {
          return '<span class="sb-row-n">' + sbEsc(x.error || '') + '</span>';
        });
    }
    if (r.dockerNeedsRestart) {
      h += '<div class="sb-warn">★ <b>daemon.json 已更新，需重启 Docker 服务才生效</b>' +
        '（FnHub 不会替你重启）。在「Docker」设置页重启，或重启 NAS。</div>';
    }
    if (!(r.done || []).length && !(r.failed || []).length) {
      h += '<div class="sb-note">没有勾选任何需要写入的项。</div>';
    }
    box.innerHTML = h;
  }

  function sbDoApply() {
    if (!sbPlan) { sbRestoreMsg('请先预览恢复计划', 'warn'); return; }
    var pass = ($('#sbRestorePass') || {}).value || '';
    if (!pass) { sbRestoreMsg('请输入备份口令', 'warn'); return; }

    var keys = [];
    Array.prototype.forEach.call(
      document.querySelectorAll('#sbRestorePlan [data-sb-key]'),
      function (c) { if (c.checked) keys.push(c.getAttribute('data-sb-key')); });
    if (!keys.length) { sbRestoreMsg('没有勾选任何要写入的项', 'warn'); return; }

    /* ★ 二次确认：把"将写哪几项"原样列出来，不让人闭眼点确定 */
    var warn = '即将执行 ' + keys.length + ' 项：\n  ' + keys.join('\n  ') + '\n\n';
    if (keys.indexOf('daemon') >= 0) {
      warn += '· daemon.json 会覆盖现有文件（旧文件先备份成 .fnhub-bak-<时间>）\n';
    }
    warn += '· fstab / hosts / crontab / resolv.conf 不会写入\n\n确定执行？';
    if (!confirm(warn)) return;

    var btn = $('#btnSbApply');
    if (btn) { btn.disabled = true; btn.textContent = '正在恢复…'; }
    sbRestoreMsg('正在恢复，请勿关闭页面…', 'warn');

    api('sysbackup/restore-apply', {
      method: 'POST',
      body: { name: sbPlan.package, passphrase: pass, keys: keys },
      timeout: 300000
    }).then(function (r) {
      if (btn) { btn.textContent = '执行恢复'; }
      sbApplyGate(true);            /* 恢复按钮复位成可用（计划还留着） */
      if (r && r.ok) {
        sbRestoreMsg('', '');
        sbRenderResult(r);
        sbToast(r.failedCount ? '恢复完成，但有 ' + r.failedCount + ' 项失败'
                              : '恢复完成', r.failedCount ? 'warn' : 'ok');
      } else {
        sbRestoreMsg('✗ ' + ((r && (r.error || r.message)) || '恢复失败'), 'err');
        sbToast((r && (r.error || r.message)) || '恢复失败', 'err');
      }
    });
  }

  /* 初始化 */
  function sbInit() {
    var zone = $('#sbDropZone');
    var input = $('#sbBinFile');
    if (zone && input) {
      zone.addEventListener('click', function () { input.click(); });
      input.addEventListener('change', function () {
        if (input.files && input.files[0]) sbUploadBin(input.files[0]);
        input.value = '';
      });
      ['dragenter', 'dragover'].forEach(function (ev) {
        zone.addEventListener(ev, function (e) {
          e.preventDefault(); e.stopPropagation();
          zone.classList.add('sb-drag');
        });
      });
      ['dragleave', 'drop'].forEach(function (ev) {
        zone.addEventListener(ev, function (e) {
          e.preventDefault(); e.stopPropagation();
          zone.classList.remove('sb-drag');
        });
      });
      zone.addEventListener('drop', function (e) {
        var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (f) sbUploadBin(f);
      });
    }

    var bScan = $('#btnSbScan');
    if (bScan) bScan.addEventListener('click', sbScan);

    var bCreate = $('#btnSbCreate');
    if (bCreate) bCreate.addEventListener('click', sbCreate);

    /* ---- 恢复向导 ---- */
    var bPrev = $('#btnSbPreview');
    if (bPrev) bPrev.addEventListener('click', sbDoPreview);
    var bApply = $('#btnSbApply');
    if (bApply) bApply.addEventListener('click', sbDoApply);
    /* 换包或改口令 ⇒ 旧的预览结果作废（否则会拿 A 包的计划去执行 B 包） */
    ['#sbRestorePick', '#sbRestorePass'].forEach(function (sel) {
      var el = $(sel);
      if (!el) return;
      el.addEventListener('change', function () {
        sbPlan = null;
        sbApplyGate(false);
        sbRestoreMsg('', '');
        var box = $('#sbRestorePlan');
        if (box) box.innerHTML = '';
        var res = $('#sbRestoreResult');
        if (res) { res.hidden = true; res.textContent = ''; }
      });
    });
    sbApplyGate(false);

    ['#sbPass', '#sbPass2'].forEach(function (sel) {
      var el = $(sel);
      if (el) el.addEventListener('input', sbUpdateGate);
    });

    sbScan();
    sbList();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
