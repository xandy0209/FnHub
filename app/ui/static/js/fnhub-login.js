/*!
 * fnhub-login.js —— FN定制化配置：登录页运行时注入（v2 架构）
 *
 * ══════════════════════════════════════════════════════════════════════
 * 一、为什么是这个文件（v1 → v2 的架构级修正）
 * ══════════════════════════════════════════════════════════════════════
 *
 * 【v1 的做法（有问题）】
 *   直接改写 /usr/trim/www/assets/ 下的原生 CSS/JS：
 *     · apply_style_overrides.py  → 追加 .gradient-border 覆盖规则到
 *                                    assets/login-form-*.css
 *     · patch_cache_bust.py      → 改写 assets/*.js 里的
 *                                    /deskdata/fnhub/xxx.png?v=<时间戳>
 *   问题：**文件名不变，内容变了**。
 *
 * 【fnOS 的缓存契约】
 *   /usr/trim/nginx/conf/conf.d/html_nocache.conf：
 *       location ~ ^/assets/* {
 *           add_header cache-control "max-age=1209600, immutable";
 *       }
 *   ⇒ 14 天 + immutable，浏览器**连条件请求都不发**。
 *
 * 【v1 踩的坑（2026-11-13 实测）】
 *   违反 immutable 契约 ⇒ 浏览器 14 天内一直用旧版：
 *     ① 用户在 FnHub 里换图/调位置 → 点「应用到系统」→ 页面毫无变化
 *     ② 用户卸载 FnHub → 服务端已恢复纯净版 → 浏览器仍是旧版
 *        ⇒ 表现为「登录页 LOGO 破图 + 卡片跑到 60vw 位置 + 背景变深蓝灰」
 *
 * 【为什么不能改 nginx 来解决】
 *   nginx -t 会从**加密的** /usr/trim/share/.restore/ng.conf.zip
 *   重建整个 /usr/trim/nginx/conf/ 目录
 *   ⇒ 实测：写进去的 conf.d/*.conf 和 nginx.conf 的改动
 *     在下一次 nginx -t 时全部消失 ⇒ 这条路完全堵死。
 *
 * 【v2 的做法（本文件）】
 *   ① **完全不碰 /assets/ 下的任何文件**
 *   ② 把本脚本放到 /assets/ 之外（/fnhub-login.js）
 *      —— 该路径**不带 immutable 头**（实测 404 时由 fallback 处理，
 *         正常部署时走 nginx 默认，无 max-age=1209600）
 *   ③ 由 index.html 以 <script src="./fnhub-login.js"> 引入
 *   ④ 用 DOM API 在运行时设置：
 *        · 登录页 LOGO    → 替换 <img> 的 src
 *        · 登录页背景    → 注入 <style> 覆盖 body 背景
 *        · 登录框毛玻璃/透明度/位置 → 注入 <style> 覆盖 .gradient-border
 *      ⇒ 全部走「独立 URL + 运行时 DOM」，**不违反任何缓存契约**
 *
 * 【为什么这样能生效且不会反复】
 *   · 本脚本自身 URL 固定（/fnhub-login.js），但它**不带 immutable**，
 *     浏览器每次都会重新验证 ⇒ 改配置后刷新即生效
 *   · 它读的配置是 deskdata/fnhub.json?v=<时间戳>（动态时间戳）
 *   · 它设置的图片 URL 也带 ?v=<时间戳> ⇒ 换图必生效
 *
 * ══════════════════════════════════════════════════════════════════════
 * 二、注入的 DOM 挂载点
 * ══════════════════════════════════════════════════════════════════════
 *   登录卡片 : .gradient-border（原生 class，来自 login-C-JnA4tt.js）
 *   LOGO     : .gradient-border img[alt="logo"]（原生 alt 固定为 "logo"）
 *   背景     : body / html（原生用 /static/bg/wallpaper-1.webp 或内联渐变）
 *
 *   ⚠️ 这些 class 名来自 fnOS 原生构建，可能随版本变化。
 *      ⇒ 每个挂载点都做了多候选匹配 + 失败降级（不影响页面可用）。
 *
 * ══════════════════════════════════════════════════════════════════════
 * 三、字段语义（与 fnhub.json 一致）
 * ══════════════════════════════════════════════════════════════════════
 *   loginLogo        登录页 LOGO 图片路径
 *   loginBackground  登录页背景图/视频路径
 *   loginOpacity     0..30   → 卡片背景 alpha = opacity/100
 *   FndeskGlass      -1..50  → -1=飞牛原设(blur 8px)，0=关闭，N=blur(Npx)
 *   fndeskLoginVW    -80..80 → 卡片水平偏移（vw）
 *   fndeskLoginVH    -80..80 → 卡片垂直偏移（vh）
 *   appTitle         浏览器标签页标题（登录页 + 桌面）
 *   deviceLogo       桌面「我的设备」区域的设备 LOGO
 */
(function () {
  'use strict';

  var LOG_PREFIX = '[FnHub/login]';
  function log() {
    if (window.__FNHUB_DEBUG__) {
      try { console.log.apply(console, [LOG_PREFIX].concat([].slice.call(arguments))); } catch (e) {}
    }
  }

  /* ------------------------------------------------------------------
   * 配置读取
   * ---------------------------------------------------------------- */
  var CFG = null;
  var CFG_PROMISE = null;
  var CFG_AT = 0;
  var CFG_TTL = 1500;   // 1.5 秒后重新拉，保证「卸载/还原」能在一个已打开的标签页里生效

  function loadConfig() {
    var now = (new Date).getTime();
    if (CFG_PROMISE && (now - CFG_AT) < CFG_TTL) return CFG_PROMISE;
    CFG_AT = now;
    CFG_PROMISE = fetch('deskdata/fnhub.json?v=' + now)
      .then(function (r) { return r.ok ? r.json() : {}; })
      .catch(function (e) { log('配置读取失败，降级为空', e); return {}; })
      .then(function (c) { CFG = c || {}; return CFG; });
    return CFG_PROMISE;
  }

  /* ------------------------------------------------------------------
   * 卸载 / 还原后的「自禁用」开关（2026-11-14）
   * 还原脚本把配置写成 {"__fnstyleDisabled":true}；已打开的旧标签页
   * 会在下一轮重试里读到它，清掉注入样式、停掉标题覆盖并刷新一次页面。
   * ---------------------------------------------------------------- */
  function isDisabled(cfg) {
    return !!(cfg && (cfg.__fnstyleDisabled === true ||
                      cfg.fnhubDisabled === true));
  }

  function purgeInjected() {
    try {
      titleValue = '';
      if (retryTimer) { clearInterval(retryTimer); retryTimer = null; }
      var bg = document.getElementById('fnstyle-login-bg');
      if (bg) bg.remove();
      // ★ v1.2.53 改名兼容：旧版注入的 style id 以 fnstyle 开头 ⇒ 双前缀清理
      var styles = document.querySelectorAll(
        'style[id^="fnhub"], style[id^="fnstyle"]');
      Array.prototype.forEach.call(styles, function (s) { s.remove(); });
      // 停止设备 LOGO 的 MutationObserver，避免还原后又被贴回
      if (devObs) { devObs.disconnect(); devObs = null; }
      if (devPending) { clearTimeout(devPending); devPending = null; }
      // 还原 favicon：移除本脚本新建的 link，复用的原生 link 恢复原 href
      var fv = document.getElementById('fnhub_favicon');
      if (fv) fv.remove();
      var reused = document.querySelectorAll('link.fnhub-favicon-override');
      Array.prototype.forEach.call(reused, function (l) {
        var orig = l.getAttribute('data-fnhub-orig-href');
        if (orig) l.setAttribute('href', orig); else l.removeAttribute('href');
        l.classList.remove('fnhub-favicon-override');
        l.removeAttribute('data-fnhub-orig-href');
      });
      // 还原被替换的设备 LOGO / 账户菜单图标（恢复原 src）
      var branded = document.querySelectorAll(
        'img[data-fnhub-devlogo], img[data-fnhub-brandicon]');
      Array.prototype.forEach.call(branded, function (el) {
        var orig = el.getAttribute('data-fnhub-orig-src');
        if (orig) el.setAttribute('src', orig); else el.removeAttribute('src');
        el.removeAttribute('data-fnhub-devlogo');
        el.removeAttribute('data-fnhub-brandicon');
        el.removeAttribute('data-fnhub-orig-src');
        el.removeAttribute('onerror');
      });
    } catch (e) {}
  }

  function disableNow() {
    var first = !window.__fnstyleDisabled;
    window.__fnstyleDisabled = true;
    purgeInjected();
    if (!first) return;
    try {
      if (sessionStorage.getItem('fnhub_restored') === '1') return;
      sessionStorage.setItem('fnhub_restored', '1');
      setTimeout(function () { location.reload(); }, 60);
    } catch (e) {}
  }

  function markEnabled() {
    window.__fnstyleDisabled = false;
    try { sessionStorage.removeItem('fnhub_restored'); } catch (e) {}
  }

  /* ------------------------------------------------------------------
   * 工具
   * ---------------------------------------------------------------- */
  function num(v, def) {
    var n = parseInt(v, 10);
    if (isNaN(n)) return def;
    return n;
  }

  /** 带时间戳的资源 URL（破浏览器缓存） */
  function bust(url) {
    if (!url) return '';
    return url + (url.indexOf('?') >= 0 ? '&' : '?') + 'v=' + (new Date).getTime();
  }

  /** 确保 <style id> 存在并写入内容 */
  function ensureStyle(id, css) {
    var el = document.getElementById(id);
    if (!el) {
      el = document.createElement('style');
      el.id = id;
      (document.head || document.documentElement).appendChild(el);
    }
    if (el.textContent !== css) el.textContent = css;
    return el;
  }

  /* ------------------------------------------------------------------
   * 挂载点查找（多候选 + 降级）
   * ---------------------------------------------------------------- */

  /** 登录卡片 */
  function findCard() {
    return document.querySelector('.gradient-border') ||
           document.querySelector('[class*="gradient-border"]');
  }

  /** 登录页 LOGO（原生 alt 固定 "logo"）
   *  ⚠️ 只能限定在登录卡片 .gradient-border 内找：
   *     桌面端「设备信息」页的「系统版本」卡片里有一张装饰背景图也是
   *     img[alt="logo"]（data-URI SVG，系统版本卡片 qy 组件）——
   *     以前全局兜底 querySelectorAll('img[alt="logo"]') 会把登录 LOGO
   *     误贴到那张装饰图上（2026-12-23 实机：红印章跑到系统版本卡片）。
   *     ⇒ 没有登录卡片（已登录的桌面页）就直接不处理，返回 null。
   */
  function findLogo() {
    var card = findCard();
    if (!card) return null;
    var imgs = card.querySelectorAll('img');
    for (var i = 0; i < imgs.length; i++) {
      if ((imgs[i].alt || '') === 'logo') return imgs[i];
    }
    return imgs.length ? imgs[0] : null;
  }

  /* ------------------------------------------------------------------
   * 功能 1：登录页 LOGO
   * ---------------------------------------------------------------- */
  function applyLogo(cfg) {
    var url = (cfg.loginLogo || '').trim();
    if (!url) return false;   // 空 = 用飞牛原生图标，不干预

    var img = findLogo();
    if (!img) return false;

    var want = bust(url);
    if (img.getAttribute('src') === want) return true;

    // 保留原生尺寸/类名，只换 src
    img.setAttribute('src', want);
    // 破图时隐藏 alt 文本（原生 data:svg 转外链失败会显示 "logo" 字样）
    img.setAttribute('onerror', 'this.style.visibility="hidden"');
    log('LOGO → ' + url);
    return true;
  }

  /* ------------------------------------------------------------------
   * 功能 2：登录页背景
   * ---------------------------------------------------------------- */
  function applyBackground(cfg) {
    var url = (cfg.loginBackground || '').trim();
    if (!url) return false;

    var isVideo = /\.(mp4|webm)(\?|$)/i.test(url);
    var css;
    if (isVideo) {
      // 视频背景：用 <video> 铺满，CSS 只负责兜底色
      css = '#fnstyle-login-bg{display:none}';
      ensureStyle('fnhub_login_bg_css', css);
      mountVideo(url);
    } else {
      css = '#fnstyle-login-bg{display:block!important;position:fixed;inset:0;' +
            'width:100vw;height:100vh;z-index:0;pointer-events:none;' +
            'background-image:url("' + bust(url) + '");' +
            'background-size:cover;background-position:center;background-repeat:no-repeat;}';
      ensureStyle('fnhub_login_bg_css', css);
      ensureBgDiv();
    }
    log('背景 → ' + url);
    return true;
  }

  function ensureBgDiv() {
    var el = document.getElementById('fnstyle-login-bg');
    if (!el) {
      el = document.createElement('div');
      el.id = 'fnstyle-login-bg';
      (document.body || document.documentElement).insertBefore(el, document.body.firstChild);
    }
    return el;
  }

  var videoEl = null;
  function mountVideo(url) {
    if (!videoEl) {
      videoEl = document.createElement('video');
      videoEl.id = 'fnstyle-login-bg';
      videoEl.autoplay = true;
      videoEl.loop = true;
      videoEl.muted = true;
      videoEl.playsInline = true;
      videoEl.style.cssText =
        'display:block;position:fixed;inset:0;width:100vw;height:100vh;' +
        'z-index:0;pointer-events:none;object-fit:cover;';
      (document.body || document.documentElement).insertBefore(videoEl, document.body.firstChild);
    }
    var want = bust(url);
    if (videoEl.getAttribute('src') !== want) {
      videoEl.setAttribute('src', want);
      videoEl.play().catch(function () {});
    }
  }

  /* ------------------------------------------------------------------
   * 功能 3：登录框样式（毛玻璃 / 透明度 / 位置）
   * ---------------------------------------------------------------- */
  function applyCardStyle(cfg) {
    // ⚠️ v1.1.81：缺省值调整（老板需求「个性化设置中……默认为」）
    //   FndeskGlass   : -1 → 8   （毛玻璃强度默认 blur(8px)）
    //   fndeskLoginVW :  0 → 60  （登录框水平位置默认右移 60%）
    // 这两个缺省必须与 app.js 的 DEFAULTS 和后端
    // apply_style_overrides.map_values() 保持一致。
    var glass = num(cfg.FndeskGlass, 8);
    var opacity = num(cfg.loginOpacity, 10);
    var vw = num(cfg.fndeskLoginVW, 60);
    var vh = num(cfg.fndeskLoginVH, 0);

    // 毛玻璃：-1 = 飞牛原设（原生实测为 blur(8px)）
    var blur;
    if (glass === -1) blur = 8;
    else if (glass === 0) blur = 0;
    else blur = Math.max(0, Math.min(100, glass));

    // 透明度：0..30 → alpha 0..0.30（10 = 原生 rgba(255,255,255,.1)）
    opacity = Math.max(0, Math.min(30, opacity));
    var alpha = Math.round(opacity / 100.0 * 10000) / 10000;

    vw = Math.max(-80, Math.min(80, vw));
    vh = Math.max(-80, Math.min(80, vh));

    // ⚠️⚠️ v1.1.81：这里原本有一个「三项都是默认值 ⇒ 不注入任何覆盖 ⇒
    //    保持飞牛原生外观」的短路：
    //
    //        if (glass === -1 && opacity === 10 && vw === 0 && vh === 0) { ... }
    //
    //    它当时是安全的，因为**旧默认值恰好等于飞牛原生外观**
    //    （原生 blur(8px) + 居中 vw=0 + alpha 0.1）。
    //
    //    但出厂默认改成了 (glass=8, vw=60) 之后，其中 **vw=60 不是原生外观**
    //    （原生是居中 vw=0）。若短路保留：
    //      · 用户「什么都不配」时 → 命中短路 → 不注入 → 登录框保持原生居中
    //      · 但界面上「登录框水平位置」显示的是 60%
    //    ⇒ **界面骗人**，且与老板「默认为 60%」的诉求直接矛盾。
    //
    //    所以现在**一律注入覆盖**，让缺省值真正生效。
    //    （blur=8 与 alpha=0.1 本来就等于原生值，注入它们无副作用；
    //      真正需要生效的是 vw=60。）

    var css =
      '.gradient-border{' +
      'position:relative;' +
      'margin-left:' + vw + 'vw;' +
      'margin-top:' + vh + 'vh;' +
      'background-color:rgba(255,255,255,' + alpha.toFixed(4) + ')!important;' +
      'backdrop-filter:blur(' + blur + 'px)!important;' +
      '-webkit-backdrop-filter:blur(' + blur + 'px)!important;' +
      '}';
    ensureStyle('fnhub_login_card_css', css);
    log('卡片样式 → blur=%spx alpha=%s offset=%svw/%svh', blur, alpha, vw, vh);
    return true;
  }

  /* ------------------------------------------------------------------
   * 功能 4：浏览器标签页标题
   * ----------------------------------------------------------------
   * 替代 v3 的 patch_title_overrides.py（那版改写 assets/index-*.js 的 R3()）。
   *
   * ⚠️ 为什么用运行时覆盖而不是改 bundle：
   *   · assets/* 是 immutable 的，改 bundle 内容 = 浏览器 14 天不重拉
   *   · bundle 文件名**绝不能改**（193 个 chunk 依赖 from"./index-XXX.js"）
   *   · 原生 R3() 会在 SPA 加载时覆盖 document.title
   *     ⇒ 需要监听并持续维持
   *
   * 做法：MutationObserver 监听 <title> 变化 + visibilitychange，
   *       标题被改回原生时立刻改回配置值。
   */
  var titleValue = '';
  var titleBound = false;

  function currentBaseTitle() {
    // 原生格式：「主机名 - 飞牛 fnOS」，取横杠后半段作为品牌部分
    var t = document.title || '';
    var i = t.indexOf(' - ');
    return i >= 0 ? t.slice(i + 3) : '飞牛 fnOS';
  }

  function applyTitle(cfg) {
    var want = (cfg.appTitle || '').trim();
    if (!want || want === '飞牛 fnOS') {
      titleValue = '';
      return false;
    }
    titleValue = want;

    // 立刻设置
    if (document.title !== want) document.title = want;

    if (titleBound) return true;
    titleBound = true;

    // 监听 title 变化（原生 R3() 会改）
    var head = document.querySelector('head');
    if (head && window.MutationObserver) {
      var obs = new MutationObserver(function () {
        if (titleValue && document.title !== titleValue) {
          document.title = titleValue;
        }
      });
      obs.observe(head, { childList: true, subtree: true, characterData: true });
    }

    // 切标签页时原生也会改
    document.addEventListener('visibilitychange', function () {
      if (titleValue) document.title = titleValue;
    });

    log('标题 → ' + want);
    return true;
  }

  /* ------------------------------------------------------------------
   * 功能 5：飞牛「设备模型图」LOGO（对接原生 DOM）
   * ----------------------------------------------------------------
   * fnOS 原生的设备图来自 GET /license/v1/device/logo，但它是转成
   * data URL 塞进 img.src 的 ⇒ 没有固定 URL 可匹配，只能按原生结构找：
   *   ① 许可状态面板（「设备名称」卡片点「查看更多信息」打开，Setting 分包 Ty/xy）：
   *      div.size-[150px] > img.size-full.object-contain
   *   ② 初始化欢迎页 / 登录引导（NasModel）：div.size-[200px] >
   *      img.object-contain（h-[200px] 或 h-[136px]）
   *   ③ 「设备信息 → 设备名称」卡片右侧设备图（Setting 分包 Oy 组件）：
   *      div.h-[66px] > img.pointer-events-none.mx-auto.h-full，
   *      src=miniNasModel（默认是灰色机型插画，不是 deviceLogo）
   * 这些面板是点击后才挂载，且 React 重绘可能把 src 写回原生图 ⇒
   * 必须用 MutationObserver 长期盯着（见 ensureDeviceLogoObserver）。
   * 兼容旧版：仍保留 img[src*="deviceLogo"] 之类选择器。
   */
  var devWantSrc = '';
  var devWantUrl = '';
  var devObs = null;
  var devPending = null;

  function deviceLogoTargets() {
    var out = [];
    var cands = document.querySelectorAll(
      '[class*="size-[150px]"] img, [class*="size-[200px]"] img, ' +
      // 「设备信息 → 设备名称」卡片右侧设备图（Setting 分包 Oy 组件）
      '[class*="h-[66px]"] img.pointer-events-none, ' +
      'img[src*="deviceLogo"], img[src*="device-logo"], img[data-device-logo]');
    for (var i = 0; i < cands.length; i++) {
      var img = cands[i];
      var cls = img.getAttribute('class') || '';
      if (cls.indexOf('object-contain') >= 0 ||
          cls.indexOf('pointer-events-none') >= 0) { out.push(img); continue; }
      if (/deviceLogo|device-logo/.test(img.getAttribute('src') || '') ||
          img.hasAttribute('data-device-logo')) {
        // 跳过小图标（宽度很小的那种多半是菜单图标）
        if (!img.naturalWidth || img.naturalWidth >= 24) out.push(img);
      }
    }
    return out;
  }

  function applyDeviceLogo(cfg) {
    var url = (cfg.deviceLogo || '').trim();
    if (!url) return false;
    // 稳定 URL：observer 会反复调用，不能每次都生成新时间戳
    if (devWantSrc !== url) { devWantSrc = url; devWantUrl = bust(url); }
    var cands = deviceLogoTargets();
    if (!cands.length) return false;
    var hit = false;
    for (var i = 0; i < cands.length; i++) {
      var el = cands[i];
      if (el.getAttribute('src') === devWantUrl) { hit = true; continue; }
      // 第一次替换前记下原生 src，purgeInjected 还原时用
      if (!el.hasAttribute('data-fnhub-orig-src')) {
        el.setAttribute('data-fnhub-orig-src', el.getAttribute('src') || '');
      }
      el.setAttribute('src', devWantUrl);
      el.setAttribute('data-fnhub-devlogo', '1');
      el.setAttribute('onerror', 'this.style.visibility="hidden"');
      hit = true;
      log('设备 LOGO → ' + url);
    }
    return hit;
  }

  /* ------------------------------------------------------------------
   * 功能 7：桌面右下角「账户菜单」弹层顶部的品牌图标
   * ----------------------------------------------------------------
   * 原生结构（index bundle 的 s5e 组件，点击才挂载 popper）：
   *   div.flex.h-10 > div.flex.size-10.px-[7px] > img.size-10
   *   （src 是内联 data:image/png;base64 的飞牛蓝标，不是配置能改的字段）
   * 用配置里的 webFavicon 替换（方形徽章，和浏览器标签页图标同一张）。
   */
  var brandWantSrc = '';
  var brandWantUrl = '';

  function applyBrandIcon(cfg) {
    var url = (cfg.webFavicon || '').trim();
    if (!url) return false;
    if (brandWantSrc !== url) { brandWantSrc = url; brandWantUrl = bust(url); }
    var el = document.querySelector('[class*="px-[7px]"] img.size-10');
    if (!el) return false;
    if (el.getAttribute('src') === brandWantUrl) return true;
    if (!el.hasAttribute('data-fnhub-orig-src')) {
      el.setAttribute('data-fnhub-orig-src', el.getAttribute('src') || '');
    }
    el.setAttribute('src', brandWantUrl);
    el.setAttribute('data-fnhub-brandicon', '1');
    el.setAttribute('onerror', 'this.style.visibility="hidden"');
    log('账户菜单图标 → ' + url);
    return true;
  }

  /** 长期监听：设备信息面板/欢迎页晚挂载，或 React 把 src 写回原生图 */
  function ensureDeviceLogoObserver() {
    if (devObs || !window.MutationObserver) return;
    var obs = new MutationObserver(function (records) {
      if (window.__fnstyleDisabled) return;
      var rel = false;
      for (var i = 0; i < records.length && !rel; i++) {
        var r = records[i];
        if (r.type === 'attributes') {
          if (r.target && r.target.tagName === 'IMG') rel = true;
        } else if (r.addedNodes && r.addedNodes.length) {
          rel = true;
        }
      }
      if (!rel || devPending) return;
      devPending = setTimeout(function () {
        devPending = null;
        if (window.__fnstyleDisabled) return;
        loadConfig().then(function (cfg) {
          if (isDisabled(cfg)) return;
          try { applyDeviceLogo(cfg); } catch (e) {}
          // 账户菜单弹层是点击才挂载，顺带在同一个监听里补
          try { applyBrandIcon(cfg); } catch (e) {}
        });
      }, 200);
    });
    devObs = obs;
    var start = function () {
      var t = document.body || document.documentElement;
      if (t) obs.observe(t, { childList: true, subtree: true,
                              attributes: true, attributeFilter: ['src'] });
    };
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', start);
    } else {
      start();
    }
  }

  /* ------------------------------------------------------------------
   * 功能 6：浏览器标签页 favicon
   * ----------------------------------------------------------------
   * fnOS 的 index.html 里**没有** <link rel="icon">，浏览器默认请求
   * /favicon.ico（飞牛蓝图标）⇒ 只改配置 / 只放文件不会生效。
   * 这里在运行时注入（或复用已有的 rel=icon 链接）指向配置里的图，
   * 带 ?v= 时间戳破缓存；卸载/还原时 purgeInjected 会清掉。
   */
  function applyFavicon(cfg) {
    var url = (cfg.webFavicon || '').trim();
    var head = document.head || document.documentElement;
    if (!head) return false;
    if (!url) return true;

    var want = bust(url);
    var el = document.getElementById('fnhub_favicon');
    if (!el) {
      // 若原生页面将来带了 rel=icon，复用它而不是再插一个（避免浏览器取到旧的）
      var links = document.querySelectorAll('link[rel~="icon"]');
      for (var i = 0; i < links.length; i++) {
        if (!links[i].classList.contains('fnhub-favicon-override')) {
          el = links[i];
          if (!el.hasAttribute('data-fnhub-orig-href')) {
            el.setAttribute('data-fnhub-orig-href', el.getAttribute('href') || '');
          }
          el.classList.add('fnhub-favicon-override');
          break;
        }
      }
    }
    if (!el) {
      el = document.createElement('link');
      el.id = 'fnhub_favicon';
      el.setAttribute('rel', 'icon');
      head.appendChild(el);
    }
    var low = url.toLowerCase();
    var type = /\.ico(\?|$)/.test(low) ? 'image/x-icon' :
               /\.svg(\?|$)/.test(low) ? 'image/svg+xml' : 'image/png';
    if (el.getAttribute('type') !== type) el.setAttribute('type', type);
    if (el.getAttribute('href') !== want) {
      el.setAttribute('href', want);
      log('favicon → ' + url);
    }
    return true;
  }

  /* ------------------------------------------------------------------
   * 调度
   * ---------------------------------------------------------------- */
  function applyAll() {
    loadConfig().then(function (cfg) {
      if (isDisabled(cfg)) { disableNow(); return; }
      markEnabled();
      try { applyLogo(cfg); } catch (e) { log('LOGO 失败', e); }
      try { applyBackground(cfg); } catch (e) { log('背景失败', e); }
      try { applyCardStyle(cfg); } catch (e) { log('卡片样式失败', e); }
      try { applyTitle(cfg); } catch (e) { log('标题失败', e); }
      try { applyDeviceLogo(cfg); } catch (e) { log('设备LOGO失败', e); }
      try { applyBrandIcon(cfg); } catch (e) { log('账户图标失败', e); }
      try { ensureDeviceLogoObserver(); } catch (e) { log('设备LOGO监听失败', e); }
      try { applyFavicon(cfg); } catch (e) { log('favicon失败', e); }
    });
  }

  /**
   * 登录页是 SPA，卡片是异步渲染出来的 ⇒ 必须重试到成功。
   * 桌面页也会加载本脚本，但桌面页没有 .gradient-border ⇒ 60 次后放弃，
   * 不会影响桌面。
   */
  var retryTimer = null;
  var retryCount = 0;

  function startRetry(cfg) {
    if (retryTimer) return;
    retryTimer = setInterval(function () {
      if (window.__fnstyleDisabled) { clearInterval(retryTimer); retryTimer = null; return; }
      // 重试窗口最长 30 秒，期间每 1.5 秒重读一次配置：
      // 卸载/还原一落地，旧标签页就会立刻停止套用旧样式
      loadConfig().then(function (fresh) {
        if (isDisabled(fresh)) { disableNow(); return; }
      });
      retryCount++;
      var card = findCard();
      var logo = findLogo();
      var done = true;
      try { if (!applyLogo(cfg) && !logo) done = false; } catch (e) { done = false; }
      try { if (!card) done = false; } catch (e) { done = false; }
      // 设备 LOGO / 账户菜单图标已由 MutationObserver 长期接管（晚挂载/React 重绘都能补），
      // 这里只顺带补一次，不再用它拖长重试窗口。
      try { applyDeviceLogo(cfg); } catch (e) {}
      try { applyBrandIcon(cfg); } catch (e) {}
      if (done || retryCount >= 60) {
        clearInterval(retryTimer);
        retryTimer = null;
      }
    }, 500);
  }

  function boot() {
    loadConfig().then(function (cfg) {
      if (isDisabled(cfg)) { disableNow(); return; }
      applyAll();
      startRetry(cfg);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
