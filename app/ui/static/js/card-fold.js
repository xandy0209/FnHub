/* =============================================================================
 * 🧰 卡片折叠 / 展开（v1.1.95）
 *
 * 需求：系统工具里的卡片要能收缩和展开。
 *
 * 设计
 * ----
 * 1. 纯 CSS 驱动：折叠态是 `.card.folded` → `.card.folded > .body { display:none }`
 *    ⇒ 收起后内容**不占高度**，也不会继续跑内部逻辑的布局。
 * 2. ★★ v1.2.51：折叠状态**不再持久化**（不写 localStorage）——
 *    **每次打开页面都是卡片声明的默认态**（当前全站 = 收起）。
 *    老板 2026-12-13 明确决策「软件中所有卡片都默认收起显示」，
 *    并选定「每次打开都收起（不记忆手动展开）」。
 *    ⚠️ 原实现只在 localStorage 无记录时用默认值 ⇒ 存量会压制默认值
 *    ⇒ 源码声明「默认收起」而实际显示展开（假绿）⇒ 已修。
 * 3. 事件委托：监听 document 上的 click，按 `[data-card-fold]` 找卡片。
 *    → 卡片列表将来可以动态增删，不用重新绑定。
 * 4. 任何带 `data-card-id` 的卡片都自动获得折叠能力，
 *    不限定在系统工具（其它标签页想加折叠只要加两个属性即可）。
 *
 * ⚠️ 铁律：**不要把状态做成加载时固化的常量快照** ——
 *    每次折叠/展开都要现读现写，否则重启后状态丢失。
 * ========================================================================== */
(function () {
  'use strict';

  var STORE_PREFIX = 'fnstyle.cardfold.';
  /* 折叠状态在内存里的镜像（避免每次点击都读 localStorage） */
  var state = {};

  function key(id) { return STORE_PREFIX + id; }

  /* 卡片是否「默认折叠」。
   *
   * ⚠️ v1.1.99：老板要求「系统监控页的存储 / 处理器内存显卡 / 温度和散热 /
   *    能耗四张卡片**默认为收缩显示**」。
   *    原来的实现里 readState() 读不到 localStorage 时返回 false
   *    ⇒ 默认**展开** ⇒ 不满足需求。
   *
   * 判据（v1.2.51 起是**唯一**判据）：
   *   ① 卡片上的 data-card-default-folded="1" ⇒ 默认折叠
   *   ② 否则默认展开
   *
   * ★ v1.2.51：折叠状态**不再持久化** ⇒ 本函数是折叠态的**唯一来源**。
   */
  function defaultFolded(card) {
    if (!card || !card.getAttribute) return false;
    var v = card.getAttribute('data-card-default-folded');
    if (v === null || v === undefined) return false;
    v = String(v).trim().toLowerCase();
    return v === '1' || v === 'true' || v === 'yes';
  }

  function readState(id, card) {
    if (Object.prototype.hasOwnProperty.call(state, id)) return state[id];
    /* ⚠️⚠️⚠️ v1.2.51（老板 2026-12-13 决策）：**每次打开都收起** ——
     *   折叠状态**不再持久化**，恒取卡片声明的默认值。
     *
     * ★ 为什么改（实机取证）：
     *   原实现只在 localStorage **没有记录**时才用默认值 ⇒
     *   老板浏览器里存着历史记录（之前展开过）⇒ 卡片一直保持展开，
     *   `data-card-default-folded="1"` **完全没起作用** ⇒
     *   源码里写着「默认收起」、实际显示却是展开的（假绿）。
     *   ★ 这正是老板抱怨的「每次自动检测都有问题」的同类毛病：
     *     **默认值被存量压制 ⇒ 声明与实际不符**。
     *
     * ★ 老板原话：「软件中所有卡片都默认收起显示」+
     *   明确选择「每次打开都收起（不记忆手动展开）」。
     *
     * ⚠️ 页面**内**的切换仍然有效（state 内存镜像）⇒
     *    用户在当次会话里展开卡片是可用的，只是刷新后回到默认收起。
     */
    var v = defaultFolded(card);
    state[id] = v;
    return v;
  }

  function writeState(id, folded) {
    /* ⚠️ v1.2.51：不再写 localStorage（折叠状态不持久化）。
     *   只保留内存态，供当次会话内的切换使用。
     *   ★ 仍保留 try/catch 语义：隐私模式下 localStorage 不可写不该报错。 */
    state[id] = !!folded;
    try { localStorage.removeItem(key(id)); }
    catch (e) { /* 隐私模式下写不进去 → 只保留内存态 */ }
  }

  /* 卡片折叠态下，header 里的标题旁给个状态提示（无障碍：aria-expanded） */
  function applyCard(card, folded) {
    if (!card) return;
    card.classList.toggle('folded', !!folded);
    var btn = card.querySelector('[data-card-fold]');
    if (btn) {
      btn.setAttribute('aria-expanded', folded ? 'false' : 'true');
      btn.setAttribute('aria-label', folded ? '展开' : '收起');
      btn.setAttribute('title', folded ? '展开' : '收起');
    }
    /* ★★ v1.2.34（老板需求）：标题栏整体可点 ⇒ 给 header 打标记，
     *   CSS 据此加 pointer 光标 + hover 反馈。
     *   ⚠️ 只给**直接子级** header 打标记 ——
     *   抽屉（.mon-drawer-head）虽也是 <header>，但不在带 data-card-id 的卡片里，
     *   这里用「父级就是卡片本身」来判定，避免误标。 */
    var hdr = directHeader(card);
    if (hdr && hdr.setAttribute) hdr.setAttribute('data-card-head-clickable', '');
  }

  /* 取卡片的**直接子级** header（不用 querySelector('header')，
   *   因为它会递归命中嵌套的 header） */
  function directHeader(card) {
    if (!card || !card.children) return null;
    for (var i = 0; i < card.children.length; i++) {
      var el = card.children[i];
      var tag = (el.tagName || '').toUpperCase();
      if (tag === 'HEADER') return el;
    }
    return null;
  }

  /* 应用某张卡片保存的状态（页面加载时调） */
  function restore(card) {
    if (!card) return;
    var id = card.getAttribute('data-card-id');
    if (!id) return;
    applyCard(card, readState(id, card));
  }

  function restoreAll() {
    var cards = document.querySelectorAll('[data-card-id]');
    for (var i = 0; i < cards.length; i++) restore(cards[i]);
  }

  function toggle(card) {
    if (!card) return;
    var id = card.getAttribute('data-card-id');
    if (!id) return;
    var next = !card.classList.contains('folded');
    writeState(id, next);
    applyCard(card, next);
    /* ★ v1.1.99：折叠态下 body 是 display:none，
     *   里面的图表/定时器需要重算尺寸 ⇒ 派发自定义事件让订阅者重绘。
     *   （原实现只在注释里说「派发事件」，实际没派 ⇒ 展开后图表可能尺寸错乱） */
    dispatchToggle(card, next);
  }

  /* 派发「折叠状态变化」事件（展开时订阅者应重绘图表） */
  function dispatchToggle(card, folded) {
    if (!card || !document.dispatchEvent) return;
    var id = card.getAttribute('data-card-id');
    var ev;
    try {
      ev = new CustomEvent('fnstyle:card-fold', {
        bubbles: true,
        detail: { id: id, folded: !!folded, card: card }
      });
    } catch (e) {
      /* 老浏览器没有 CustomEvent 构造器 ⇒ 退回 createEvent */
      try {
        ev = document.createEvent('CustomEvent');
        ev.initCustomEvent('fnstyle:card-fold', true, false,
          { id: id, folded: !!folded, card: card });
      } catch (e2) { return; }
    }
    card.dispatchEvent(ev);
  }

  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var btn = t.closest('[data-card-fold]');
    if (btn) {
      /* 点在折叠按钮（含按钮内的小图标/SVG）⇒ 走按钮通路 */
      var card = btn.closest('[data-card-id]');
      if (!card) return;
      e.preventDefault();
      toggle(card);
      return;
    }

    /* ★★ v1.2.34（老板需求）：「每个卡片的**标题栏**增加点击收起和展开的能力，
     *   与点击右侧『见图』图标（折叠箭头按钮）一样的效果」。
     *
     * ⚠️ 关键约束：
     *   ① **必须排除标题栏里的交互元素** ——
     *      否则会跟按钮自己的点击打架（点一次 = 触发两次 = 折了又展）。
     *      排除清单：BUTTON / A / INPUT / SELECT / TEXTAREA / LABEL /
     *               contenteditable / 带 role=button 的元素。
     *   ② 只认**卡片的直接子级 header** —— 用 directHeader() 精确比对，
     *      不靠 closest('header')（它会递归命中嵌套的 header）。
     */
    var card2 = t.closest('[data-card-id]');
    if (!card2) return;
    var hdr = directHeader(card2);
    if (!hdr) return;
    /* 点在 header 之外（body 里的东西）⇒ 不触发 */
    if (!hdr.contains || !hdr.contains(t)) return;
    /* 点在交互元素上 ⇒ 不触发（避免与按钮/输入框行为冲突） */
    if (isInteractive(t)) return;

    e.preventDefault();
    toggle(card2);
  }

  /* 判断目标元素是否属于「可交互元素」（标题栏里的按钮/链接/输入框等）
   * ★ 从 target 一路往上找 —— 点 SVG 路径时 target 是 <path>，
   *   必须找到最近的交互祖先。 */
  function isInteractive(target) {
    var el = target;
    var guard = 0;
    while (el && el.nodeType === 1 && guard < 20) {
      var tag = (el.tagName || '').toUpperCase();
      if (tag === 'BUTTON' || tag === 'A' || tag === 'INPUT' ||
          tag === 'SELECT' || tag === 'TEXTAREA' || tag === 'LABEL' ||
          tag === 'OPTION') {
        return true;
      }
      if (el.getAttribute) {
        var ro = el.getAttribute('role');
        if (ro && (ro === 'button' || ro === 'link' || ro === 'checkbox' ||
                   ro === 'tab' || ro === 'switch')) {
          return true;
        }
        /* ⚠️ contenteditable 判据用 hasAttribute 而不是 getAttribute !== null：
         *   getAttribute 对「属性不存在」返回 null、对「属性存在但值为空」返回 ""，
         *   两种情况都该算可编辑 ⇒ 用 hasAttribute 更准。 */
        if (el.hasAttribute && el.hasAttribute('contenteditable') &&
            el.getAttribute('contenteditable') !== 'false') {
          return true;
        }
        /* 带自己的折叠标记 ⇒ 交给按钮通路处理 */
        if (el.hasAttribute && el.hasAttribute('data-card-fold')) return true;
      }
      el = el.parentElement;
      guard++;
    }
    return false;
  }

  function init() {
    /* ⚠️ 折叠态下 body 是 display:none —— 若此刻里面有图表/定时器，
     *   展开时需要让它们重新计算尺寸。系统工具卡片目前是纯列表，
     *   暂无此问题；但保险起见派发一个自定义事件，订阅者可重绘。 */
    document.addEventListener('click', onClick, false);
    restoreAll();
    /* DOM 就绪后再跑一次（脚本若在 body 末尾加载则已是就绪态，
       保险起见仍监听 DOMContentLoaded） */
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', restoreAll);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.FnStyleCardFold = {
    restore: restore,
    restoreAll: restoreAll,
    toggle: toggle,
    /* ⚠️ 不传 card 时也要能拿到「默认折叠」——
     *   否则查 data-card-id="mon-store" 会返回 false，
     *   与 restore() 实际渲染出来的折叠态不一致。
     *   ⇒ 传 card 用它；不传就按 id 反查 DOM 里的卡片。 */
    isFolded: function (id, card) {
      if (!card && id && document.querySelector) {
        card = document.querySelector('[data-card-id="' + id + '"]');
      }
      return readState(id, card);
    },
    /* v1.1.99：查某张卡片的默认折叠声明（供探针与 UI 自检） */
    defaultFolded: defaultFolded,
  };
})();
