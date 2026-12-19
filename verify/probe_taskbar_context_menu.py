#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FnHub「任务栏沉底后，右键菜单底部被任务栏挡住」验证（v1.2.71）

用户反馈（2026-12-18 截图）：任务栏下沉后，文件管理器里右键菜单最下方的
「详细信息」被底部任务栏盖住。

根因（从 fnOS 主包 index-*.js 的共享组件 RH 反向确认）：
  trigger=contextMenu 时 RH 渲染：
    body > div.mt-[2px].absolute       ← 空的定位锚点（只带 left/top）
    body > div[role="tooltip"]         ← 真正的 Popper 根（Portal 到
                                          document.body；position:fixed;
                                          top:0;left:0;transform:translate(..)）
      └ div.m-[-10px] > div.relative > 菜单本体（tailwind 类）
  共享组件只给非右键分支 className 加 z-[10000]；文件管理器没传
  popperContainerClassName（桌面图标菜单传了 z-[10022]，所以桌面右键正常）
  ⇒ Popper 根 z-index:auto，输给任务栏（z-index:10），垂进 60px 带的部分被盖住。

v1.2.70 的规则打在空的锚点上 ⇒ 无效；v1.2.71 改为打 body 级 Popper 根：
  body > div[role="tooltip"]:not([class*="z-["]){z-index:10001 !important;}

本探针用真实 fnhub-runtime.js + 与 fnOS 同构的最小 DOM（结构按上面真实
DOM 还原：空锚点 + 独立 Popper 根），用 document.elementFromPoint() 做
**真实命中测试**：
  C1 菜单底部（落在任务栏 60px 带内）命中菜单 ⇒ 位于任务栏之上
  C2 菜单上部仍命中菜单
  C3 任务栏上菜单外的位置仍命中任务栏
  C4 Popper 根计算 z-index = 10001，空锚点保持 auto（不靠锚点）
  C5 带 z-[10000] 的普通浮层未被改动
  C6 带 z-[10022] 的桌面右键菜单未被改动
  M1 变异：删掉规则后底部命中必须退化回任务栏，Popper 根 z-index=auto
"""
import functools
import http.server
import json
import shutil
import socketserver
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
WWW = Path('/tmp/fnhub_ctxmenu_probe')
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
RESULTS = []

CFG = {
    'appTitle': '飞牛 fnOS', 'deviceLogo': '', 'loginLogo': '',
    'loginBackground': '', 'desktopWallpaper': '', 'webFavicon': '',
    'Fndesk_taskbar': 1, 'FndeskGlass': -1, 'nasNameDisplay': 1,
}

HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>飞牛 fnOS</title>
<style>
  html,body{margin:0;padding:0;width:100%;height:100%;background:#1c1c1e;}
  .fixed.inset-y-0.left-0{position:fixed;top:0;bottom:0;left:0;width:66px;}
  /* 与 fnOS 同构：桌面根 z-[1] 形成层叠上下文（任务栏 root 在它内部） */
  .z-\[1\]{z-index:1;}
  .z-\[10000\]{z-index:10000;}
  .z-\[10022\]{z-index:10022;}
  .mt-\[2px\]{margin-top:2px;}
  .absolute{position:absolute;}
  #ctx-menu{width:240px;height:260px;background:#fff;border-radius:14px;box-sizing:border-box;}
  .menu-item{height:26px;line-height:26px;padding:0 16px;font-size:14px;}
  [data-fnhub-tb="root"]{background:rgba(40,40,44,.85);}
  [data-fnhub-tb="bottom-inner"] .flex.h-5.w-full{
      width:40px;height:40px;background:#4a4a50;border-radius:8px;flex-shrink:0;}
</style>
<script src="./fnhub-runtime.js"></script>
</head><body>
<div class="fixed inset-y-0 left-0 z-[1]" style="width:66px">
 <div class="box-border size-full"><div class="h-full rounded-md">
  <div class="box-border flex h-full flex-col">
   <div class="flex flex-col items-center"></div>
   <div class="relative flex flex-1 flex-col"><div class="scrollbar-hidden absolute inset-0"></div></div>
   <div class="flex flex-col items-center justify-between">
     <div class="flex flex-col items-center justify-between">
       <div class="flex h-5 w-full" id="tb-icon"><span>设置</span></div>
     </div>
   </div>
  </div></div></div>
</div>
<div class="desktop"><div class="gradient-border"></div></div>
</body></html>"""

# 真实 DOM 结构（按 fnOS 主包 RH / XFe.Popper / Portal 的渲染结果还原）：
#   body > div.mt-[2px].absolute            空锚点（left/top=光标坐标）
#   body > div[role="tooltip"]              Popper 根（Portal→body；fixed；
#                                            transform:translate(x,y)；无 z 类）
#     > div.popper-inner > div.m-[-10px] > div.relative > #ctx-menu
SPAWN = r"""
(opts) => {
  var anchor = document.createElement('div');
  anchor.className = 'mt-[2px] absolute';
  anchor.id = 'ctx-anchor';
  anchor.style.left = opts.left + 'px';
  anchor.style.top = opts.top + 'px';
  document.body.appendChild(anchor);

  var root = document.createElement('div');
  root.id = 'ctx-popper';
  root.setAttribute('role', 'tooltip');
  root.style.cssText = 'position:fixed;top:0;left:0;transform:translate(' +
      opts.left + 'px,' + opts.top + 'px);';
  var inner = document.createElement('div');
  inner.className = 'popper-inner';
  var box = document.createElement('div');
  box.className = 'm-[-10px] outline-none';
  var anim = document.createElement('div');
  anim.className = 'relative p-[10px]';
  var menu = document.createElement('div');
  menu.id = 'ctx-menu';
  menu.className = 'min-w-[6.875rem] rounded-lg bg-[var(--semi-color-bg-dropdown)]';
  for (var i = 0; i < opts.items; i++) {
    var it = document.createElement('div');
    it.className = 'menu-item';
    it.textContent = '菜单项 ' + i;
    if (i === opts.items - 1) it.id = 'ctx-last-item';
    menu.appendChild(it);
  }
  anim.appendChild(menu);
  box.appendChild(anim);
  inner.appendChild(box);
  root.appendChild(inner);
  document.body.appendChild(root);

  // 带 z-[10000] 的普通浮层（对照组：不应被改动）
  var p1 = document.createElement('div');
  p1.id = 'plain-root';
  p1.setAttribute('role', 'tooltip');
  p1.className = 'z-[10000] !mt-1';
  p1.style.cssText = 'position:fixed;top:0;left:0;';
  document.body.appendChild(p1);

  // 带 z-[10022] 的桌面右键菜单根（对照组：不应被改动）
  var p2 = document.createElement('div');
  p2.id = 'desk-root';
  p2.setAttribute('role', 'tooltip');
  p2.className = 'z-[10022]';
  p2.style.cssText = 'position:fixed;top:0;left:0;';
  document.body.appendChild(p2);
  return true;
}
"""

HIT = r"""
() => {
  function at(x, y) {
    var el = document.elementFromPoint(x, y);
    if (!el) return 'null';
    if (el.closest('#ctx-menu')) return 'menu';
    if (el.closest('[data-fnhub-tb="root"]')) return 'taskbar';
    return el.tagName + ':' + (el.className || '');
  }
  var r = document.getElementById('ctx-menu').getBoundingClientRect();
  var tb = document.querySelector('[data-fnhub-tb="root"]').getBoundingClientRect();
  var x = Math.round(r.left + r.width / 2);
  return {
    rect: {left: r.left, top: r.top, bottom: r.bottom, width: r.width, height: r.height},
    tbTop: tb.top,
    hitBottom: at(x, Math.round(r.bottom - 8)),
    hitBottomMid: at(x, Math.round(tb.top + 12)),
    hitTop: at(x, Math.round(r.top + 20)),
    hitTaskbarOutside: at(Math.round(r.right + 80), Math.round(tb.top + 30)),
    rootZ: getComputedStyle(document.getElementById('ctx-popper')).zIndex,
    anchorZ: getComputedStyle(document.getElementById('ctx-anchor')).zIndex,
    plainZ: getComputedStyle(document.getElementById('plain-root')).zIndex,
    deskZ: getComputedStyle(document.getElementById('desk-root')).zIndex
  };
}
"""


def rec(name, ok, detail):
    RESULTS.append({'name': name, 'ok': bool(ok), 'detail': detail})


def remove_rule(page):
    return page.evaluate("""() => {
      var st = document.getElementById('fnhub_taskbar_css');
      if (!st) return false;
      var before = st.textContent;
      var rule = `body > div[role="tooltip"]:not([class*="z-["]){z-index:10001 !important;}`;
      st.textContent = before.split(rule).join('');
      return st.textContent !== before;
    }""")


def main():
    if WWW.exists():
        shutil.rmtree(str(WWW), ignore_errors=True)
    (WWW / 'deskdata').mkdir(parents=True, exist_ok=True)
    (WWW / 'deskdata' / 'fnhub.json').write_text(
        json.dumps(CFG, ensure_ascii=False), encoding='utf-8')
    (WWW / 'index.html').write_text(HTML, encoding='utf-8')
    shutil.copy(str(ROOT / 'app/ui/static/js/fnhub-runtime.js'),
                str(WWW / 'fnhub-runtime.js'))

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(WWW))
    httpd = socketserver.TCPServer(('127.0.0.1', 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=CHROME, headless=True,
                                         args=['--no-sandbox'])
            page = browser.new_page(viewport={'width': 1280, 'height': 800})
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto('http://127.0.0.1:%d/index.html' % port,
                      wait_until='domcontentloaded')
            page.wait_for_function("!!document.querySelector('[data-fnhub-tb=\"bottom-inner\"]')",
                                   timeout=10000)
            page.wait_for_timeout(300)

            rec('任务栏沉底已生效',
                page.evaluate("!!document.getElementById('fnhub_taskbar_css')"),
                '注入样式表存在')

            # 菜单：left=420 top=530 → 底部 790，垂进底任务栏 60px 带（740~800）
            page.evaluate(SPAWN, {'left': 420, 'top': 530, 'items': 10})
            page.wait_for_timeout(120)
            h = page.evaluate(HIT)
            rec('菜单底部进入任务栏带（测试前提）',
                h['rect']['bottom'] > h['tbTop'] + 4,
                'menu.bottom=%.1f taskbar.top=%.1f' % (h['rect']['bottom'], h['tbTop']))
            rec('C1 菜单底部命中菜单自身（浮在任务栏之上）',
                h['hitBottom'] == 'menu' and h['hitBottomMid'] == 'menu',
                'bottom=%s bottomMid=%s' % (h['hitBottom'], h['hitBottomMid']))
            rec('C2 菜单上部仍命中菜单自身', h['hitTop'] == 'menu', h['hitTop'])
            rec('C3 任务栏带内菜单外位置仍命中任务栏',
                h['hitTaskbarOutside'] == 'taskbar', h['hitTaskbarOutside'])
            rec('C4 Popper 根 z-index=10001 且空锚点仍为 auto',
                h['rootZ'] == '10001' and h['anchorZ'] == 'auto',
                'rootZ=%s anchorZ=%s' % (h['rootZ'], h['anchorZ']))
            rec('C5 带 z-[10000] 的普通浮层未被改动',
                h['plainZ'] == '10000', 'plainZ=%s' % h['plainZ'])
            rec('C6 带 z-[10022] 的桌面右键菜单未被改动',
                h['deskZ'] == '10022', 'deskZ=%s' % h['deskZ'])

            # ---- 变异 M1：删掉注入规则 ⇒ 底部命中必须退化回 taskbar ----
            mut = remove_rule(page)
            page.wait_for_timeout(80)
            h2 = page.evaluate(HIT)
            rec('M1 变异：删掉规则后能复现原 bug（底部被任务栏盖住）',
                mut and h2['hitBottom'] == 'taskbar' and h2['rootZ'] == 'auto',
                'removed=%s hitBottom=%s rootZ=%s' % (mut, h2['hitBottom'], h2['rootZ']))

            rec('无 JS 运行时异常', not errors, str(errors[:3]))
            browser.close()
    finally:
        httpd.shutdown()
        shutil.rmtree(str(WWW), ignore_errors=True)

    passed = sum(1 for r in RESULTS if r['ok'])
    print('=' * 68)
    for r in RESULTS:
        print('%s %-52s %s' % ('PASS' if r['ok'] else 'FAIL', r['name'], r['detail']))
    print('=' * 68)
    print('结果：%d/%d' % (passed, len(RESULTS)))
    out = ROOT / 'verify/result_taskbar_context_menu.json'
    out.write_text(json.dumps({'passed': passed, 'total': len(RESULTS),
                              'cases': RESULTS}, ensure_ascii=False, indent=2),
                   encoding='utf-8')
    return 0 if passed == len(RESULTS) else 1


if __name__ == '__main__':
    raise SystemExit(main())
