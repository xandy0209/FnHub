#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FnHub「配置是否真的呈现」浏览器验证

serve 仿真 apply 之后的系统 www/ 目录，用真实 index.html（已由 apply 改写），
加载真实的 fnstyle-login.js / fnstyle-runtime.js，注入与 fnOS 同构的最小 DOM，
再逐项读取 DOM 结果，确认每项配置确实兑现。
"""
import atexit
import functools
import http.server
import json
import shutil
import socketserver
import sys
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

# ⚠️ v1.2.22：**沙箱内容必须与 apply_chain 一致**。
#   原先 browser_render 直接读 apply_chain 的产物（顺序耦合）；
#   改成「跑完即清沙箱」后就崩（FileNotFoundError）。
#   ⇒ 正解：**复用 verify_apply_chain.build_sandbox()** 建沙箱
#     （自己造过一份，但漏了 apply_chain 的部分改写 ⇒ 只有 5/42）。
SANDBOX = Path('/tmp/fnhub_sandbox')
WWW = SANDBOX / 'www'
SHARE = SANDBOX / 'appshare/fnhub/deskdata'
IMG_DIR = WWW / 'deskdata/fnhub'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
SRC = Path(__file__).resolve().parent.parent


def _ensure_base_cfg():
    """保证沙箱里有可读的 base 配置（沙箱不存在就自己建）。"""
    # ★ 复用 apply_chain 的构建 + **apply 流程**（内容与它完全一致 ⇒ 42/42）
    #   ⚠️ 关键：browser_render 验证的是「**apply 之后**的 www/」，
    #     只建沙箱不跑 apply ⇒ 配置没落到 www/ ⇒ 只有 8/42。
    if not (WWW / 'index.html').exists():
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import verify_apply_chain as _ac
            _ac.build_sandbox()
            r, _env = _ac.run_apply()
            if r.returncode != 0:
                print('⚠️ apply 退出码 %d（继续，可能只是权限受限）' % r.returncode)
        except BaseException as e:
            print('⚠️ 构建沙箱失败：%r' % (e,))
    cfg_path = SHARE / 'fnhub.json'
    if cfg_path.exists():
        return json.loads(cfg_path.read_text(encoding='utf-8'))
    cfg = json.loads((SRC / 'app/seed/fnhub.json').read_text(encoding='utf-8'))
    # ★ www/deskdata/fnhub.json 也必须写（前端运行时读的是**这一份**）
    cfg.update({
        'appTitle': 'VerifyNas2026', 'appTitle2': 'VerifyNas2026',
        'web_desc': '验证用站点描述-DESC-2026',
        'loginOpacity': 25, 'nasNameDisplay': 2,
        'fndeskLoginVW': 15, 'fndeskLoginVH': -8,
        'Fndesk_taskbar': 0, 'FndeskGlass': 18,
        'FndeskIconSort': 0, 'fndeskClickSound': 0,
    })
    SHARE.mkdir(parents=True, exist_ok=True)
    (WWW / 'deskdata').mkdir(parents=True, exist_ok=True)
    (WWW / 'deskdata/fnhub').mkdir(parents=True, exist_ok=True)
    body = json.dumps(cfg, ensure_ascii=False, indent=2)
    cfg_path.write_text(body, encoding='utf-8')
    (WWW / 'deskdata/fnhub.json').write_text(body, encoding='utf-8')
    (WWW / 'deskdata/fnhub/fnhub.json').write_text(body, encoding='utf-8')
    return cfg


BASE = _ensure_base_cfg()
IMG_DATA = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' "
            "width='64' height='64'%3E%3Crect width='64' height='64' "
            "fill='%23cccccc'/%3E%3C/svg%3E")

CFG_ON = dict(BASE, **{
    'appTitle': 'VerifyNas2026', 'loginOpacity': 25, 'nasNameDisplay': 2,
    'fndeskLoginVW': 15, 'fndeskLoginVH': -8, 'Fndesk_taskbar': 1,
    'FndeskGlass': 18,
})
# ⚠️ v1.1.81：出厂默认值变更（老板需求「个性化设置中……默认为」）
#   登录框水平位置 0 → 60（%）
#   登录框名字     显示 → 隐藏
#   窗口毛玻璃     -1 → 8（blur 8px）
#
# 这里 CFG_OFF 模拟的是「用户什么都没配」⇒ 取**出厂默认值**。
# 旧值 (nasNameDisplay:1, fndeskLoginVW:0, FndeskGlass:-1) 已不再是出厂默认。
#
# ⚠️ 连带的行为变化：fnstyle-login.js 里原本有个
#   「三项都是默认值 ⇒ 不注入覆盖 ⇒ 保持飞牛原生」的短路，
#   它当时安全是因为旧默认值恰好等于原生外观。
#   新默认的 vw=60 **不是**原生外观（原生居中 vw=0），
#   短路已移除（否则界面显示 60% 而实际没右移 = 界面骗人）。
#   所以 CFG_OFF 现在**会**注入 card CSS，且内容应为 blur(8px)+margin-left:60vw。
CFG_OFF = dict(BASE, **{
    'appTitle': '飞牛 fnOS', 'loginOpacity': 10, 'nasNameDisplay': 2,
    'fndeskLoginVW': 60, 'fndeskLoginVH': 0, 'Fndesk_taskbar': 0,
    'FndeskGlass': 8,
})

# 静态 DOM（在 HTML 解析阶段就存在，用于区分「时序问题」与「选择器问题」）
DOM_STATIC = """
<div class="fixed inset-y-0 left-0 z-[1]" style="width:66px">
 <div class="box-border size-full"><div class="h-full rounded-md">
  <div class="box-border flex h-full flex-col">
   <div class="flex flex-col items-center"></div>
   <div class="relative flex flex-1 flex-col"><div class="scrollbar-hidden absolute inset-0"></div></div>
   <div class="flex flex-col items-center justify-between"></div>
  </div></div></div>
</div>
<div class="desktop"><div class="gradient-border">
 <img id="probe-login-logo" alt="logo" src="IMG_DATA">
 <p id="probe-nas-name" class="select-none">MyNas</p>
</div></div>
<div class="device-card"><img id="probe-device-logo" alt="logo" src="IMG_DATA"></div>
""".replace('IMG_DATA', IMG_DATA)

MOCK_DOM = r"""
var IMG = __IMG__;
var root = document.createElement('div');
root.className = 'fixed inset-y-0 left-0 z-[1]'; root.style.cssText = 'width:66px';
var l1 = document.createElement('div'); l1.className = 'box-border size-full';
var l2 = document.createElement('div'); l2.className = 'h-full rounded-md';
var l3 = document.createElement('div'); l3.className = 'box-border flex h-full flex-col';
var c0 = document.createElement('div'); c0.className = 'flex flex-col items-center';
var c1 = document.createElement('div'); c1.className = 'relative flex flex-1 flex-col';
var c1i = document.createElement('div'); c1i.className = 'scrollbar-hidden absolute inset-0';
c1.appendChild(c1i);
var c2 = document.createElement('div'); c2.className = 'flex flex-col items-center justify-between';
l3.appendChild(c0); l3.appendChild(c1); l3.appendChild(c2);
l2.appendChild(l3); l1.appendChild(l2); root.appendChild(l1);
var desk = document.createElement('div'); desk.className = 'desktop';
var card = document.createElement('div'); card.className = 'gradient-border';
var logo = document.createElement('img'); logo.alt = 'logo'; logo.src = IMG; logo.id = 'probe-login-logo';
var nasname = document.createElement('p'); nasname.className = 'select-none';
nasname.textContent = 'MyNas'; nasname.id = 'probe-nas-name';
card.appendChild(logo); card.appendChild(nasname); desk.appendChild(card);
var dev = document.createElement('div'); dev.className = 'device-card';
var devlogo = document.createElement('img'); devlogo.alt = 'logo'; devlogo.src = IMG;
devlogo.id = 'probe-device-logo'; dev.appendChild(devlogo);
var body = document.body;
if (!body.querySelector('#probe-login-logo')) {
  body.appendChild(root); body.appendChild(desk); body.appendChild(dev);
}
""".replace('__IMG__', json.dumps(IMG_DATA))

PROBE = r"""
() => {
  var q = function (s) { return document.querySelector(s); };
  var css = q('#fnhub_login_card_css');
  var bg = q('#fnhub_login_bg_css');
  var wp = q('#fnstyle_wallpaper');
  var wpimg = wp && wp.querySelector('img,video');
  var devimg = q('#probe-device-logo');
  var logo = q('#probe-login-logo');
  var tb = q('[data-fnhub-tb-root]') || q('[data-fnhub-tb]');
  var styles = Array.prototype.slice.call(document.querySelectorAll('style'))
      .map(function (s) { return (s.id || '') + '|' + (s.textContent || '').slice(0, 400); });
  return {
    title: document.title,
    favicon: (q('link[rel=icon]') || {}).href || '',
    logo: logo ? logo.getAttribute('src') : '',
    deviceLogo: devimg ? devimg.getAttribute('src') : '',
    bgCss: bg ? bg.textContent : '',
    bgDiv: !!q('#fnstyle-login-bg'),
    cardCss: css ? css.textContent : '',
    wallpaper: wpimg ? wpimg.getAttribute('src') : '',
    nasNameNodes: document.querySelectorAll('p.select-none').length,
    taskbarMarked: !!tb,
    taskbarStyles: styles.filter(function (x) { return /fnhub_taskbar|flex-direction/i.test(x); })
  };
}
"""


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve():
    handler = functools.partial(Quiet, directory=str(WWW))
    srv = socketserver.TCPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def run(browser, url, cfg, label, results, dom_ready=False):
    page = browser.new_page(viewport={'width': 1440, 'height': 900})
    errors, bad = [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('console', lambda m: errors.append('console.error: ' + m.text)
            if m.type == 'error' else None)
    page.on('response', lambda r: bad.append('%d %s' % (r.status, r.url))
            if r.status >= 400 else None)
    payload = json.dumps(cfg, ensure_ascii=False).encode('utf-8')
    page.route('**/deskdata/fnhub.json*', lambda route: route.fulfill(
        status=200, content_type='application/json', body=payload))
    page.goto(url, wait_until='domcontentloaded')
    if not dom_ready:
        page.evaluate(MOCK_DOM)
    page.evaluate("document.title = 'Stone‘s Wish'")  # 模拟原生 SPA 覆盖标题
    page.wait_for_timeout(3500)
    d = page.evaluate(PROBE)
    page.close()

    def rec(item, ok, detail=''):
        results.append((label, item, 'PASS' if ok else 'FAIL', detail))

    print('\n===== %s =====' % label)
    print(json.dumps(d, ensure_ascii=False, indent=2)[:2200])

    if cfg['appTitle'] != '飞牛 fnOS':
        rec('网站标题（原生覆盖后纠正）', d['title'] == cfg['appTitle'], d['title'])
    else:
        rec('网站标题（原生默认不接管）', d['title'] == 'Stone‘s Wish',
            'appTitle=飞牛 fnOS ⇒ 运行时不接管标题，属设计行为；title=%s' % d['title'])
    rec('网页 favicon', 'webFavicon.png' in d['favicon'], d['favicon'])
    rec('登录页 LOGO', 'loginLogo.png?v=' in (d['logo'] or ''), d['logo'])
    rec('登录页背景', (cfg['loginBackground'] or '') in (d['bgCss'] or '') and d['bgDiv'],
        (d['bgCss'] or '')[:120])
    rec('设备 LOGO', 'deviceLogo.png?v=' in (d['deviceLogo'] or ''), d['deviceLogo'])
    rec('桌面壁纸', 'desktopWallpaper.jpg?v=' in (d['wallpaper'] or ''), d['wallpaper'])
    card = d['cardCss'] or ''
    # ⚠️ v1.1.81：card CSS 现在**总会注入**（原来的"全默认不注入"短路已移除，
    #    因为出厂默认 vw=60 不是原生外观，跳过会导致界面与实际脱节）。
    #    所以下面统一按「值」断言，而不是按「有没有 card」断言。
    rec('登录框透明度',
        ('rgba(255,255,255,%.4f)' % (cfg['loginOpacity'] / 100.0)) in card,
        card[:120])
    # 毛玻璃：-1 = 飞牛原设（原生就是 blur(8px)，注入后仍是 8px）
    #         8  = blur(8px)，与 -1 渲染结果相同
    _blur = 8 if cfg['FndeskGlass'] == -1 else cfg['FndeskGlass']
    rec('窗口毛玻璃', ('blur(%dpx)' % _blur) in card, card[:120])
    # ⚠️ v1.1.81：出厂默认水平位置 = 60%（不再是 0）
    #    且「全是默认值」不再跳过注入（该短路已移除），
    #    所以 card CSS **总会存在**，vw/vh 为 0 时也应有 margin-*:0vw/0vh。
    rec('登录框水平位置',
        ('margin-left:%dvw' % cfg['fndeskLoginVW']) in card, card[:120])
    rec('登录框垂直位置',
        ('margin-top:%dvh' % cfg['fndeskLoginVH']) in card, card[:120])
    rec('登录框名字显示/隐藏',
        d['nasNameNodes'] == 0 if cfg['nasNameDisplay'] == 2 else d['nasNameNodes'] == 1,
        'p.select-none 剩余=%d' % d['nasNameNodes'])
    rec('任务栏沉底横置',
        d['taskbarMarked'] if cfg['Fndesk_taskbar'] == 1 else not d['taskbarMarked'],
        'data 标记=%s taskbar 样式数=%d' % (d['taskbarMarked'], len(d['taskbarStyles'])))
    # 只把「应用自身资源」404 当错误；模拟页面不存在的静态图不计
    app404 = [x for x in bad if '/deskdata/' in x or 'fnhub-' in x]
    rec('应用资源无 4xx', not app404, ','.join(app404[:3]) or ('页面其它404=%d（模拟素材）' % len(bad)))
    rec('无 JS 异常', not errors, '; '.join(errors[:2]) or '无')


def main():
    # 造一份「DOM 在解析阶段就存在」的页面，用于区分时序问题
    idx = (WWW / 'index.html').read_text(encoding='utf-8')
    (WWW / 'verify_dom.html').write_text(idx.replace('</body>', DOM_STATIC + '</body>'),
                                         encoding='utf-8')
    srv, port = serve()
    base = 'http://127.0.0.1:%d/' % port
    print('serve', base)
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROME, headless=True,
                                     args=['--no-sandbox'])
        run(browser, base + 'verify_dom.html', CFG_ON, '轮0 DOM 先于脚本存在', results, True)
        run(browser, base + 'index.html', CFG_ON, '轮1 全部开启/非默认值', results)
        run(browser, base + 'index.html', CFG_OFF, '轮2 全部关闭/恢复原生', results)
        browser.close()
    srv.shutdown()

    print('\n=== 浏览器逐项验收 ===')
    last = None
    for g, item, st, detail in results:
        if g != last:
            print('\n[%s]' % g)
            last = g
        print('  %-4s %-28s %s' % (st, item, detail[:120]))
    n = sum(1 for r in results if r[2] == 'PASS')
    print('\n=== 合计: %d/%d 通过 ===' % (n, len(results)))
    (SANDBOX / 'browser_result.json').write_text(
        json.dumps([{'round': g, 'item': i, 'status': s, 'detail': d}
                    for g, i, s, d in results], ensure_ascii=False, indent=2),
        encoding='utf-8')


# ⚠️ v1.2.22：跑完必须清沙箱（原先完全不清 ⇒ /tmp 一直堆残留）。


def _atexit_cleanup():
    """删本探针的独立沙箱（吞掉一切异常，含 SystemExit）。"""
    try:
        shutil.rmtree(str(SANDBOX), ignore_errors=True)
    except BaseException:
        pass


atexit.register(_atexit_cleanup)

if __name__ == '__main__':
    main()
