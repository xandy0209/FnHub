#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FnHub「任务栏沉底后，右键菜单底部被任务栏挡住」验证（v1.2.70）

用户反馈（2026-12-18 截图）：任务栏下沉后，文件管理器里右键菜单最下方的
「详细信息」被底部任务栏盖住。

根因（从 fnOS 主包 index-*.js 的共享组件 RH 逆向）：
  trigger=contextMenu 的菜单 portal 到 body 下的定位锚点
  <div class="mt-[2px] absolute" style="left/top=光标坐标">；
  该分支没加 z-[10000]，菜单本体 .semi-dropdown-wrapper 的 z-index:1050
  又被 Popper 的 transform 匿名层叠上下文困住 ⇒ 整体低于任务栏 z-index:10。

修复：在任务栏注入样式表里给该右键菜单锚点提层到 z-index:10001。

本探针用真实 fnhub-runtime.js + 与 fnOS 同构的最小 DOM，用
document.elementFromPoint() 做**真实命中测试**（不是只看样式字符串）：
  C1 菜单底部（落在任务栏 60px 带内）命中菜单自身 ⇒ 位于任务栏之上
  C2 菜单上部（任务栏带之外）仍命中菜单自身
  C3 任务栏上菜单外的位置仍命中任务栏（任务栏没被整体压低）
  C4 锚点计算 z-index = 10001
  C5 普通浮层（.semi-portal-inner 里的 popover wrapper，z-index:1030，
     非右键锚点）不会被误提层
  M1 变异：从注入样式表里删掉「右键菜单锚点」那条规则后，
     底部命中测试必须退化回任务栏 ⇒ 证明 C1 真能抓住原 bug（防假绿）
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
  [data-fnhub-tb="root"]{background:rgba(40,40,44,.85);}
  [data-fnhub-tb="bottom-inner"] .flex.h-5.w-full{
      width:40px;height:40px;background:#4a4a50;border-radius:8px;flex-shrink:0;}
  /* 与 fnOS 样式同构：右键锚点 absolute mt-[2px]；菜单本体 wrapper z-index:1050 */
  .mt-\[2px\]{margin-top:2px;}
  .absolute{position:absolute;}
  .semi-dropdown-wrapper{
      position:relative;z-index:1050;overflow-y:auto;
      width:240px;height:260px;background:#fff;border-radius:14px;
      box-shadow:0 10px 20px rgba(0,0,0,.08);box-sizing:border-box;}
  .semi-dropdown-item{height:26px;line-height:26px;padding:0 16px;font-size:14px;}
  .semi-popover-wrapper{position:relative;z-index:1030;width:220px;height:160px;background:#333;}
  .semi-portal-inner{position:absolute;}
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

# 模拟 Semi RH(trigger=contextMenu) 的 portal 结构：
#   body > div.absolute.mt-[2px]（锚点，left/top=光标）
#     > div（Popper 根，带 transform 匿名层叠上下文、无 z-index）
#         > .semi-dropdown-wrapper（自带 z-index:1050）
SPAWN = r"""
(opts) => {
  var anchor = document.createElement('div');
  anchor.className = 'absolute mt-[2px]';
  anchor.id = 'ctx-anchor';
  anchor.style.left = opts.left + 'px';
  anchor.style.top = opts.top + 'px';
  var popper = document.createElement('div');
  popper.id = 'ctx-popper';
  popper.style.cssText = 'position:absolute;left:0;top:0;transform:translate(0px,0px);';
  var wrap = document.createElement('div');
  wrap.className = 'semi-dropdown-wrapper';
  wrap.id = 'ctx-wrap';
  for (var i = 0; i < opts.items; i++) {
    var it = document.createElement('div');
    it.className = 'semi-dropdown-item';
    it.textContent = '菜单项 ' + i;
    if (i === opts.items - 1) it.id = 'ctx-last-item';
    wrap.appendChild(it);
  }
  popper.appendChild(wrap);
  anchor.appendChild(popper);
  document.body.appendChild(anchor);
  // 普通非右键浮层（对照：不应被误提层）
  var p = document.createElement('div');
  p.className = 'semi-portal-inner';
  p.id = 'plain-portal';
  p.style.cssText = 'left:60px;top:120px;';
  var pw = document.createElement('div');
  pw.className = 'semi-popover-wrapper';
  pw.id = 'plain-wrap';
  p.appendChild(pw);
  document.body.appendChild(p);
  return true;
}
"""

HIT = r"""
() => {
  function at(x, y) {
    var el = document.elementFromPoint(x, y);
    if (!el) return 'null';
    if (el.closest('.semi-dropdown-wrapper')) return 'menu';
    if (el.closest('[data-fnhub-tb="root"]')) return 'taskbar';
    return el.tagName + ':' + (el.className || '');
  }
  var r = document.getElementById('ctx-wrap').getBoundingClientRect();
  var tb = document.querySelector('[data-fnhub-tb="root"]').getBoundingClientRect();
  var anchor = document.getElementById('ctx-anchor');
  var pz = document.getElementById('plain-wrap');
  var x = Math.round(r.left + r.width / 2);
  return {
    rect: {left: r.left, top: r.top, bottom: r.bottom, width: r.width, height: r.height},
    tbTop: tb.top,
    hitBottom: at(x, Math.round(r.bottom - 8)),
    hitBottomMid: at(x, Math.round(tb.top + 12)),
    hitTop: at(x, Math.round(r.top + 20)),
    hitTaskbarOutside: at(Math.round(r.right + 80), Math.round(tb.top + 30)),
    anchorZ: getComputedStyle(anchor).zIndex,
    plainZ: getComputedStyle(pz).zIndex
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
      st.textContent = before.replace('body > div.absolute.mt-\\\\[2px\\\\]{z-index:10001 !important;}', '');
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

            # 菜单：顶部 530 → 底部 790，垂进底任务栏 60px 带（740~800）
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
            rec('C4 右键菜单锚点 z-index=10001',
                h['anchorZ'] == '10001', 'anchorZ=%s' % h['anchorZ'])
            rec('C5 普通 popover 未被误提层（z-index 仍 1030）',
                h['plainZ'] == '1030', 'plainZ=%s' % h['plainZ'])

            # ---- 变异 M1：删掉注入规则 ⇒ 底部命中必须退化回 taskbar ----
            mut = remove_rule(page)
            page.wait_for_timeout(80)
            h2 = page.evaluate(HIT)
            rec('M1 变异：删掉规则后能复现原 bug（底部被任务栏盖住）',
                mut and h2['hitBottom'] == 'taskbar' and h2['anchorZ'] == 'auto',
                'removed=%s hitBottom=%s anchorZ=%s' % (mut, h2['hitBottom'], h2['anchorZ']))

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
