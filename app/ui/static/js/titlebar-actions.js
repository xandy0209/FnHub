/* =============================================================================
 * 🧭 fnOS 原生窗口标题栏注入：「刷新」+「新标签页」（v1.1.104）
 *
 * 需求：老板要求（2026-11-30 原话）
 *   ①「在该软件的窗口标题栏上增加与私人手册一样的刷新和新标签页打开的能力。」
 *   ② 实机截图对照后追加：「样式与私人手册上的一样啊，有图标有文字。」
 *   ③ 同批：「去掉内容页顶部右侧的向右上角的箭头图标（与标题栏的新标签页重复了）」。
 *
 * 与 PrivateBook（v1.2.8）同款做法，但**吸收了 fnm_bridge 的插入点三级兜底**：
 *   · 私人手册版：插在「含 svg 的控制按钮组」之前（= 整组的最左）
 *   · fnm_bridge 版：插在「最小化按钮」之前（三级兜底定位）
 *   ⇒ 本实现合并两者：优先找最小化按钮，找不到再退回整组最左。
 *
 * ★ v1.1.104 变更：按钮从「纯图标」改为「图标 + 文字」（与私人手册一致）。
 *
 * 🔴🔴 三级定位，绝不兜底到「全文档第一个 header」
 *    —— fnOS 桌面多窗口并存时，那正是按钮跑到别的窗口的元凶（fnhub 踩过）：
 *      ① window.frameElement 父链找包含本 iframe 的窗口容器；
 *      ② 按标题文本「FnHub」匹配；
 *      ③ 都不行 ⇒ 宁可不注入。
 *
 * ⚠️ 本页与 fnOS 桌面**同源** ⇒ 可操作 window.top.document。
 *    若被网关剥掉前缀导致跨源，findHeader() 会抛错 ⇒ 静默放弃（不报错、不注入）。
 * ========================================================================== */
(function () {
  'use strict';

  /* 窗口标题栏的显示名（= appcenter.app.name = manifest display_name = "FnHub"） */
  var MY_TITLE = 'FnHub';
  /* 注入容器的 id + 标记属性（两者都要，用来清历史残留） */
  var INJECT_ID = '__fnhub_titlebar_actions__';
  var MARK_ATTR = 'data-fnhub-actions';
  /* realm 令牌：本次脚本执行的身份。
     🔴🔴 必须有（2026-11-30 探针实测出来的真 bug）：
        iframe 一旦 reload，**旧文档的 realm 被销毁**，但它在**顶层文档**里
        建的那组按钮还活着（节点属于顶层 realm，闭包属于已销毁的 iframe realm）。
        新文档的脚本再跑时若只判断「id 已存在就跳过」⇒ 留下的旧按钮
        **点击静默失效**（老板体感：点一次刷新后，新标签页按钮就废了）。
        ⇒ 用 realm 令牌区分「我建的」与「上个 realm 建的」，后者一律重建。 */
  var REALM_TOKEN = 'r' + Date.now().toString(36) +
                    Math.random().toString(36).slice(2, 8);
  var REALM_ATTR = 'data-fnhub-realm';

  /* 独立打开时的短地址（fnOS 网关路由，与私人手册同款）
     ★ 必须用短地址而不是 location.pathname —— 窗口内 iframe 的 pathname
       是 /cgi/ThirdParty/fnhub/index.cgi/，直接在新标签页打开会落到 CGI 路由。 */
  var APP_URL = '/app/fnhub/';

  /* ---------------------------------------------------------------- 定位 */

  function topDoc() {
    try { return window.top.document; } catch (e) { return null; }
  }

  /* ① 沿 frameElement 父链找「包含本 iframe 的窗口容器」 */
  function findOwningWindow() {
    var d = topDoc();
    if (!d) return null;
    /* REVERT_POINT:own-window */
    var fe = null;
    try { fe = window.frameElement; } catch (e) { fe = null; }
    if (!fe) return null;
    var node = fe, guard = 0;
    while (node && guard < 30) {
      guard++;
      try {
        if (node.querySelector &&
            node.querySelector('.trim-ui__app-layout--header')) {
          return node;
        }
      } catch (e) { /* 跨源节点 → 继续往上 */ }
      node = node.parentNode;
    }
    return null;
  }

  /* ② 按标题文本匹配；③ 都不行返回 null（绝不兜底到第一个 header） */
  function findHeader() {
    var d = topDoc();
    if (!d) return null;

    var own = findOwningWindow();
    if (own) {
      var h = own.querySelector('.trim-ui__app-layout--header');
      if (h) return h;
    }

    var all = d.querySelectorAll('.trim-ui__app-layout--header');
    /* REVERT_POINT:title-match */
    for (var i = 0; i < all.length; i++) {
      var t = all[i].querySelector('.trim-ui__app-layout--header-title');
      var txt = t ? (t.textContent || '').replace(/\s+/g, '') : '';
      if (txt && txt.indexOf(MY_TITLE) >= 0) return all[i];
    }
    return null;
  }

  /* 右侧控制按钮组 = header 里除标题外的、含 svg 的那个子元素 */
  function findCtrlZone(hdr) {
    var titleEl = hdr.querySelector('.trim-ui__app-layout--header-title');
    for (var i = 0; i < hdr.children.length; i++) {
      var c = hdr.children[i];
      if (c !== titleEl && c.querySelector && c.querySelector('svg')) return c;
    }
    return null;
  }

  /* ------------------------------------------------------------ 按钮构造 */

  /* ⚠️⚠️ 样式必须与 PrivateBook v1.3.0 的标题栏按钮**完全一致**
   *    （老板 2026-11-30 两张实机截图并排对照后要求：
   *      「标题栏红框中的图标字体大小样式调整为与私人手册标题栏的一致」）：
   *      · 图标 = **Unicode 字符** ⟳(&#8635;) / ↗(&#8599;)，
   *        `display:inline-flex; align-items:center; margin-right:4px;
   *         font-size:13px; line-height:1`  ← **13px**
   *      · 文字 = 13px，`white-space:nowrap`（不换行）
   *      · 图标与文字间距 4px
   *      · 按钮左右内边距 10px，高度与控制组同高
   *
   * ★ v1.1.107 变更：**图标从 15px SVG 改回 13px Unicode 字符**。
   *   之前 v1.1.104 以为「SVG 形状更规整」而自创了一套，
   *   实测老板并排看两窗口时发现 FnHub 的图标明显比私人手册大
   *   （15px 描边 SVG vs 13px 字符）⇒ 观感不一致。
   *   ⇒ 本实现改为与 PrivateBook v1.3.0 **逐字节同款**的字符图标，
   *     连内联样式的属性顺序与写法都照抄，避免再出现「差一点点」。 */
  function charIcon(d, ch) {
    var s = d.createElement('span');
    s.setAttribute('aria-hidden', 'true');
    s.style.display = 'inline-flex';
    s.style.alignItems = 'center';
    s.style.marginRight = '4px';
    s.style.fontSize = '13px';
    s.style.lineHeight = '1';
    s.style.flexShrink = '0';
    s.textContent = ch;
    return s;
  }

  /* ⟳ 刷新 / ↗ 新标签页（Unicode 字符，与私人手册同款） */
  var ICON_REFRESH = '↻';   /* &#8635; */
  var ICON_NEW_TAB = '↗';   /* &#8599; */

  /* 悬停样式（一次性注入到顶层文档）。
     fnOS 原生控制按钮悬停会有底色反馈，我们的两枚按钮也补上，
     否则视觉上像是「贴上去的」。 */
  var STYLE_ID = '__fnhub_titlebar_style__';
  function ensureStyle(d) {
    if (d.getElementById(STYLE_ID)) return;
    var st = d.createElement('style');
    st.id = STYLE_ID;
    st.textContent =
      '#' + INJECT_ID + ' > div { transition: background-color .15s ease; }' +
      '#' + INJECT_ID + ' > div:hover { background-color: rgba(0,0,0,.06); }' +
      '#' + INJECT_ID + ' > div:focus-visible { outline: 2px solid #4a90e2; outline-offset: -2px; }';
    (d.head || d.documentElement).appendChild(st);
  }

  function buildActions(d, zoneH) {
    var wrap = d.createElement('div');
    wrap.id = INJECT_ID;
    wrap.setAttribute(MARK_ATTR, '1');
    wrap.setAttribute(REALM_ATTR, REALM_TOKEN);
    wrap.className = 'flex items-center shrink-0';

    /* ⚠️ 几何一律用**内联样式**写死，不依赖 fnOS 桌面的 Tailwind 类：
       · Tailwind 类在真实桌面上才有效果，探针 harness 里没有 ⇒
         依赖类名会量出「假几何」（高度 0 / 高度塌缩）⇒ 探针假绿/假红。
       · 内联样式在两边都成立，且优先级高于类名 ⇒ 线上表现一致。
       · 高度取控制组**实测**高度 ⇒ 按钮与原生「最小化/最大化/关闭」同高。 */
    wrap.style.display = 'flex';
    wrap.style.alignItems = 'center';
    wrap.style.flexShrink = '0';
    if (zoneH > 0) wrap.style.height = zoneH + 'px';

    function mkBtn(title, iconCh, label, onClick) {
      var b = d.createElement('div');
      b.className = 'flex h-full items-center shrink-0 cursor-pointer px-[10px]';
      b.style.display = 'flex';
      b.style.alignItems = 'center';
      b.style.justifyContent = 'center';
      b.style.height = '100%';
      b.style.padding = '0 10px';
      b.style.cursor = 'pointer';
      b.style.flexShrink = '0';
      b.style.gap = '0';
      b.setAttribute('title', title);
      b.setAttribute('role', 'button');
      b.setAttribute('tabindex', '0');
      b.appendChild(charIcon(d, iconCh));
      /* 文字标签（与私人手册同款：13px / 不换行） */
      if (label) {
        var t = d.createElement('span');
        t.textContent = label;
        t.style.fontSize = '13px';
        t.style.lineHeight = '1';
        t.style.whiteSpace = 'nowrap';
        t.style.flexShrink = '0';
        b.appendChild(t);
      }
      b.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        onClick();
      });
      /* 键盘可达：Enter / Space */
      b.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
          e.preventDefault();
          onClick();
        }
      });
      return b;
    }

    wrap.appendChild(mkBtn('重新加载', ICON_REFRESH, '刷新', function () {
      location.reload();
    }));
    wrap.appendChild(mkBtn('在浏览器新标签页打开', ICON_NEW_TAB, '新标签页', function () {
      /* 用 <a target="_blank"> 而不是 window.open ——
         window.open 会被部分浏览器/网关的弹窗拦截拦下，
         而 <a> 链接点击是用户手势 ⇒ 不触发拦截。 */
      var a = d.createElement('a');
      a.href = APP_URL;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.style.display = 'none';
      d.body.appendChild(a);
      a.click();
      a.remove();
    }));
    return wrap;
  }

  /* ---------------------------------------------------------------- 注入 */

  function tryInject() {
    var d = topDoc();
    if (!d) return true;            /* 无法访问顶层 → 放弃，不重试 */
    var hdr = findHeader();
    if (!hdr) return false;          /* 还没渲染出来 → 继续等 */
    var ctrlZone = findCtrlZone(hdr);
    if (!ctrlZone) return false;

    /* 清掉历史残留（含跑到别的窗口的旧按钮）
       —— 只删「标记属性是 ours 且（id 不对 或 父节点不对）」的，
          绝不删别人的东西。 */
    var strays = d.querySelectorAll('[' + MARK_ATTR + ']');
    for (var j = 0; j < strays.length; j++) {
      var st = strays[j];
      if (st.id !== INJECT_ID || st.parentNode !== ctrlZone) {
        if (st.parentNode) st.parentNode.removeChild(st);
      }
    }

    /* 🔴 跨 realm 判定：顶层已存在同 id 的容器，但它的 realm 令牌
       不是我的 ⇒ 它属于**上一个已销毁的 iframe realm**
       （节点在顶层 realm，闭包在旧 realm ⇒ 点击静默失效）
       ⇒ 必须整组重建，不能「id 存在就跳过」。 */
    var existing = d.getElementById(INJECT_ID);
    var mine = (existing && existing.getAttribute(REALM_ATTR) === REALM_TOKEN);
    if (existing && !mine) {
      if (existing.parentNode) existing.parentNode.removeChild(existing);
      existing = null;
    }

    if (!existing) {
      /* 插入点三级兜底（fnm_bridge 的策略，私人手册版没有）：
         1) 命中类名/aria-label/title 含 minimize|最小 的元素 → 插它前面
         2) 组内第一个「非关闭」按钮 → 插它前面
         3) 插到组内第一个子元素之前
         ★ 无论哪一级都必须插进 ctrlZone **内部**。 */
      var gkids = ctrlZone.children;
      var anchor = null;
      for (var m = 0; m < gkids.length; m++) {
        var cls = (gkids[m].className || '') + ' ' +
                  (gkids[m].getAttribute('aria-label') || '') + ' ' +
                  (gkids[m].getAttribute('title') || '');
        if (/minimi|最小/i.test(cls)) { anchor = gkids[m]; break; }
      }
      if (!anchor && gkids.length) {
        for (var n = 0; n < gkids.length; n++) {
          var c2 = (gkids[n].className || '') + ' ' +
                   (gkids[n].getAttribute('aria-label') || '') + ' ' +
                   (gkids[n].getAttribute('title') || '');
          if (!/close|关闭/i.test(c2)) { anchor = gkids[n]; break; }
        }
      }
      if (!anchor) anchor = gkids[0] || null;

      ensureStyle(d);
      var zoneH = 0;
      try {
        var zr = ctrlZone.getBoundingClientRect();
        zoneH = Math.round(zr.height) || 0;
      } catch (e) { zoneH = 0; }

      var actions = buildActions(d, zoneH);
      if (anchor) {
        ctrlZone.insertBefore(actions, anchor);
      } else {
        ctrlZone.appendChild(actions);
      }
    }
    return true;
  }

  /* 窗口 chrome 渲染可能晚于本页 → 短间隔重试，成功或超时(15s)即停 */
  var tries = 0;
  var timer = setInterval(function () {
    tries++;
    if (tryInject() || tries > 30) clearInterval(timer);
  }, 500);

  /* 窗口可能被拖动/重排（fnOS 窗口可移动）→ 标题栏内容会重建，
     我们的按钮随之被移除 ⇒ 需要重新注入。
     ⚠️ 只在「按钮真的没了或位置不对」时才重建观察器，
        否则 subtree 监听会在每次 DOM 微动时都重启计时器 ⇒ 徒增开销。 */
  function needsReinject() {
    var d = topDoc();
    if (!d) return false;
    var wrap = d.getElementById(INJECT_ID);
    if (!wrap) return true;
    /* realm 令牌不匹配 ⇒ 上个 realm 的按钮（点击已失效）⇒ 需要重建 */
    if (wrap.getAttribute(REALM_ATTR) !== REALM_TOKEN) return true;
    var hdr = findHeader();
    if (!hdr) return true;
    var zone = findCtrlZone(hdr);
    return !zone || wrap.parentNode !== zone;
  }

  try {
    var d0 = topDoc();
    if (d0 && d0.body && window.MutationObserver) {
      var mo = new MutationObserver(function () {
        if (!needsReinject()) return;
        clearInterval(timer);
        tries = 0;
        timer = setInterval(function () {
          tries++;
          if (tryInject() || tries > 10) clearInterval(timer);
        }, 500);
      });
      mo.observe(d0.body, { childList: true, subtree: true });
    }
  } catch (e) { /* 观察器失败不影响主功能 */ }
})();
