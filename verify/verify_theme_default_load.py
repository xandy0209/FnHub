#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证「主题库默认进行加载」。

三层验证：
  ① 静态链路：前端去掉一次性闸门 / 串行加载 / 增量合并，后端有出厂快照与离线兜底。
  ② 真实 CGI：/api/proxy 在远程失败、返回 HTML 错误页时回退出厂快照；
     远程正常时不回退；播种的 theme.json 能被 /api/themes 读出。
  ③ Playwright：不点任何按钮，打开软件主题库就有内容；旧版遗留标记不阻止加载；
     远程全失败不清空本地主题；增量合并；标题栏「更新主题库」点击后重新拉取并刷新；
     库源列表为空时回退内置默认库源（v1.2.81：来源配置管理已移除）。
"""
import functools
import hashlib
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

def _safe_rmtree(path, ignore_errors=True):
    """删沙箱目录；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时目录）。
    """
    try:
        shutil.rmtree(path, ignore_errors=ignore_errors)
    except BaseException:
        pass


ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / 'app/ui'
SEED = ROOT / 'app/seed'
# ⚠️ v1.2.22：沙箱改用**唯一目录**（每次运行新名字）。
#   原因：broker 批量删除闸门触发时目录可能删不掉 ⇒ 复用固定名会撞
#   FileExistsError（v1.2.22 实测踩到）⇒ 探针假红。
#   ⇒ 不复用、不依赖删除成功；旧目录留在 .gitignore 里即可。
import time as _time
SANDBOX = ROOT / ('verify/.sandbox_theme_%d' % int(_time.time() * 1000))
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'

results = []


def rec(group, name, ok, extra=''):
    results.append(dict(group=group, name=name, status='PASS' if ok else 'FAIL',
                        extra=extra))
    print('%s [%s] %s%s' % (' ✓' if ok else ' ✗', group, name,
                           ('  → ' + str(extra)) if (extra and not ok) else ''))


def text(p):
    return Path(p).read_text(encoding='utf-8')


# ------------------------------------------------------------ ① 静态链路
def static_checks():
    js = text(UI / 'static/js/app.js')
    cgi = text(UI / 'index.cgi')
    ins = text(ROOT / 'cmd/install_callback')

    rec('static', '已移除「只做一次」的永久闸门',
        'AUTOLOAD_KEY' not in js and 'fnhub_theme_autoload_v1' not in js)
    rec('static', '启动时默认加载且带重试语义',
        'autoLoadStarted' in js and 'loadSelectedLibs(true, { merge: true })' in js)
    rec('static', '先渲染本地主题，再读库源，最后静默更新（串行）',
        bool(re.search(r'loadThemes\(\)\s*\n\s*\.then\(loadLibs\)\s*\n\s*\.then\(autoLoadDefaultLibs\)', js)))
    rec('static', '默认加载有轻量状态提示且不遮挡网格',
        'setAutoLoadHint' in js and js.count('setAutoLoadHint') >= 3)
    rec('static', '默认加载走增量合并、失败不清空',
        'if (!incoming.length) return false;' in js and 'merged = state.themes.slice();' in js)
    rec('static', '加载侧兼容自描述库源（_meta + data）',
        'Array.isArray(data.data)' in js)
    # ---- v1.2.81：主题库只有一个内置默认来源，来源配置管理已移除，标题栏「更新主题库」 ----
    html = text(UI / 'index.html')
    rec('static', '标题栏有「更新主题库」按钮（#btnThemeRefresh）',
        bool(re.search(r'<header>.*?id="themeCount".*?<button[^>]*id="btnThemeRefresh"[^>]*>\s*更新主题库\s*</button>.*?</header>',
                       html, re.S)))
    rec('static', '主题来源配置管理入口已移除（下拉/管理库源/重载选库/编辑器）',
        all(k not in html for k in ('libSelect', 'btnManageLibs', 'btnLoadSelected',
                                    'libEditorOverlay', 'btnAllLibs', 'btnNoLibs', 'lib-bar')))
    rec('static', '主题库来源管理 JS 已移除（勾选/自愈/库源编辑器）',
        all(k not in js for k in ('selectedLibs', 'DEFAULT_LIB_EXPLICIT_KEY', 'saveLibSelection',
                                  'saveLibForm', 'openLibEditor', 'healUnnamedLibs')))
    rec('static', '「更新主题库」按钮绑定到手动拉取',
        bool(re.search(r'btnThemeRefresh:\s*function\s*\(\)\s*\{\s*loadSelectedLibs\(false\);\s*\}', js)))
    rec('static', '库源固定读取内置默认来源（空时退回 FALLBACK_LIB）',
        'state.libs = list;' in js and 'if (!list.length) list = [FALLBACK_LIB];' in js
        and 'FALLBACK_LIB' in js)
    rec('static', '加载函数使用全部内核库源（无勾选过滤）',
        'var picked = state.libs || [];' in js)
    rec('static', '空状态提示指向「更新主题库」',
        '请点击右上角「更新主题库」重新拉取' in js)

    rec('static', '安装回调播种默认主题到 theme.json',
        'default_themes.json' in ins and 'seed_themes_if_empty' in ins)
    rec('static', '安装回调播种各库源出厂快照',
        'fnhub_theme_cache' in ins and 'theme_cache' in ins)
    rec('static', '安装回调调用自有主题库数据迁移（升级清官方数据）',
        'theme_migrate.py' in ins and (ROOT / 'app/ui/theme_migrate.py').is_file())
    rec('static', 'CGI 代理有非 JSON 校验与快照回退',
        'SNAP_KEY' in cgi and 'fnhub_theme_cache' in cgi and '5b|7b|ef' in cgi)

    # ---- v1.2.80：主题库只使用自有库源，与 FnDesk 官方主题库彻底解耦 ----
    lib_meta_src = text(UI / 'lib_meta.py')
    rec('static', 'lib_meta.py 不再查官方主题库清单',
        'fndesk.imcq.top' not in lib_meta_src and 'load_default_meta' not in lib_meta_src
        and 'DEFAULT_LIST_URL' not in lib_meta_src and 'FNHUB_THEME_LIST_URL' not in lib_meta_src)
    seed_all = ''.join(text(p) for p in SEED.glob('*.json')) + \
        ''.join(text(p) for p in (SEED / 'theme_cache').glob('*.json'))
    rec('static', '种子数据不含任何官方主题库地址',
        all(h not in seed_all for h in ('fndesk.imcq.top', 'fndesk-theme-eo.1020300.xyz',
                                        'u18aa701a12.admin49.top')))
    libs = json.loads(text(SEED / 'theme_list.json'))
    rec('static', '内置库源清单只有 1 条自有库源',
        isinstance(libs, list) and len(libs) == 1
        and libs[0].get('url') == 'https://style.xandy.dpdns.org/FnHub_Styles.json'
        and libs[0].get('name') == 'FnHub 默认主题库',
        'libs=%s' % ([l.get('url') for l in libs] if isinstance(libs, list) else libs))
    bg = json.loads(text(SEED / 'bg_list.json'))
    rec('static', '官方壁纸库清单已清空', bg == [], 'bg=%s' % (bg if not isinstance(bg, list) else len(bg)))

    d = json.loads(text(SEED / 'default_themes.json'))
    rec('static', '出厂默认主题只有「80后的一代人」',
        isinstance(d, list) and len(d) == 1 and d[0].get('ID') == 8001
        and d[0].get('标题') == '80后的一代人',
        'len=%d' % (len(d) if isinstance(d, list) else -1))
    default_url = libs[0]['url'] if isinstance(libs, list) and libs else ''
    key = hashlib.md5(default_url.encode('utf-8')).hexdigest()
    snap = SEED / 'theme_cache' / (key + '.json')
    snap_data = None
    try:
        snap_obj = json.loads(text(snap))
        snap_data = snap_obj.get('data') if isinstance(snap_obj, dict) else None
        snap_meta = snap_obj.get('_meta') if isinstance(snap_obj, dict) else None
    except Exception:
        snap_meta = None
    rec('static', '自有库源快照是自描述格式（_meta + data）且与出厂主题一致',
        snap.is_file() and isinstance(snap_meta, dict) and snap_data == d,
        key)
    rec('static', '全部库源都有出厂快照',
        all((SEED / 'theme_cache' / (hashlib.md5(l['url'].encode('utf-8')).hexdigest() + '.json')).is_file()
            for l in libs))
    rec('static', '快照目录只剩自有库源快照（旧官方快照已删）',
        len(list((SEED / 'theme_cache').glob('*.json'))) == len(libs),
        'n=%d' % len(list((SEED / 'theme_cache').glob('*.json'))))


# ---------------------------------------------------- ② 真实 CGI 动态
def cgi_run(cgi, share_root, path, query='', method='GET'):
    env = os.environ.copy()
    env.update({
        'FNHUB_SANDBOX': '1',
        'TRIM_DATA_SHARE_PATHS': str(share_root),
        'REQUEST_METHOD': method,
        'REQUEST_URI': '/cgi/ThirdParty/fnhub/index.cgi' + path,
        'SCRIPT_NAME': '/cgi/ThirdParty/fnhub/index.cgi',
        'PATH_INFO': path,
        'QUERY_STRING': query,
        'CONTENT_LENGTH': '0',
        'SERVER_PROTOCOL': 'HTTP/1.1',
        'HTTP_HOST': '127.0.0.1:8443',
        'REMOTE_ADDR': '127.0.0.1',
        'no_proxy': '*', 'NO_PROXY': '*',
    })
    r = subprocess.run(['bash', str(cgi)], input=b'', env=env,
                       capture_output=True, timeout=60)
    out = r.stdout.decode('utf-8', 'replace')
    body = re.split(r'\r?\n\r?\n', out, maxsplit=1)[-1].strip()
    return r, body


def cgi_checks():
    if SANDBOX.exists():
        _safe_rmtree(str(SANDBOX))
    ui = SANDBOX / 'var/apps/fnhub/target/ui'
    shutil.copytree(str(UI), str(ui), dirs_exist_ok=True)
    cgi = ui / 'index.cgi'
    t = cgi.read_text(encoding='utf-8')
    t = t.replace('APP_ROOT="/var/apps/${APP_NAME}/target"',
                  'APP_ROOT="%s"' % ui.parent)
    t = t.replace('if ! is_root; then',
                  'if [ "${FNHUB_SANDBOX:-0}" != "1" ] && ! is_root; then')
    cgi.write_text(t, encoding='utf-8')

    share = SANDBOX / 'shareRoot'
    data_dir = share / 'deskdata'
    snap_dir = data_dir / 'lib/fnhub_theme_cache'
    snap_dir.mkdir(parents=True, exist_ok=True)
    # 模拟安装回调播种的默认主题
    shutil.copyfile(str(SEED / 'default_themes.json'), str(data_dir / 'theme.json'))

    r, body = cgi_run(cgi, share, '/api/themes')
    try:
        themes = json.loads(body)
    except ValueError:
        themes = None
    rec('cgi', '播种后 /api/themes 直接读到出厂主题（80后的一代人）',
        isinstance(themes, list) and len(themes) == 1
        and themes[0].get('标题') == '80后的一代人',
        'rc=%d body=%s' % (r.returncode, body[:120]))

    def put_snapshot(url, payload):
        k = hashlib.md5(url.encode('utf-8')).hexdigest()
        (snap_dir / (k + '.json')).write_text(
            json.dumps(payload, ensure_ascii=False), encoding='utf-8')

    # A. 远程连接失败（端口 1 必然 refused）→ 回退快照
    url_a = 'http://127.0.0.1:1/never.json'
    put_snapshot(url_a, [{'ID': 'offline-1', '标题': '离线主题'}])
    r, body = cgi_run(cgi, share, '/api/proxy',
                      'url=' + urllib.parse.quote(url_a, safe=''))
    rec('cgi', '远程失败时回退出厂快照',
        'offline-1' in body and r.returncode == 0,
        'rc=%d body=%s' % (r.returncode, body[:160]))

    # B/C. 用一个临时 HTTP 服务分别返回 HTML 错误页 / 新 JSON
    class Probe(http.server.BaseHTTPRequestHandler):
        payload = b'<html>502 Bad Gateway</html>'

        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(self.payload)))
            self.end_headers()
            self.wfile.write(self.payload)

    srv = socketserver.TCPServer(('127.0.0.1', 0), Probe)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url_bc = 'http://127.0.0.1:%d/theme.json' % port
        put_snapshot(url_bc, [{'ID': 'offline-2', '标题': '快照主题'}])
        q = 'url=' + urllib.parse.quote(url_bc, safe='')

        Probe.payload = b'<html>502 Bad Gateway</html>'
        r, body = cgi_run(cgi, share, '/api/proxy', q)
        rec('cgi', '远程返回 HTML 错误页时回退快照',
            'offline-2' in body and 'Bad Gateway' not in body,
            'body=%s' % body[:160])

        Probe.payload = b'[{"ID":"fresh-1","\xe6\xa0\x87\xe9\xa2\x98":"\xe6\x96\xb0\xe4\xb8\xbb\xe9\xa2\x98"}]'
        r, body = cgi_run(cgi, share, '/api/proxy', q)
        rec('cgi', '远程正常 JSON 时不回退（保留最新数据）',
            'fresh-1' in body and 'offline-2' not in body,
            'body=%s' % body[:160])
    finally:
        srv.shutdown()


# ------------------------------------------------- ③ 浏览器：不点按钮就加载
CONFIG = json.loads(text(SEED / 'fnhub.json'))


def theme(i, tag='T'):
    return {'ID': '%s%d' % (tag, i), '标题': '%s主题 %d' % (tag, i),
            't0': '', 't1': '', 't4': ''}


def serve(initial_themes, libs, proxy_data, proxy_status=200, storage=None, proxy_meta=None):
    state = {'themes': list(initial_themes), 'posted': [], 'libs_posted': []}
    calls = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, status=200):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            p = urllib.parse.urlparse(self.path).path
            calls.append(('GET', p))
            if p == '/api/config':
                return self._json(CONFIG)
            if p == '/api/theme-libs':
                return self._json(libs)
            if p == '/api/themes':
                return self._json(state['themes'])
            if p == '/api/proxy-json':
                calls.append(('proxy-json', urllib.parse.urlparse(self.path).query))
                return self._json(proxy_meta if proxy_meta is not None else {'success': False, 'message': 'no meta'})
            if p == '/api/proxy':
                calls.append(('proxy', urllib.parse.urlparse(self.path).query))
                if proxy_status != 200:
                    return self._json({'success': False, 'message': '远程不可用'}, proxy_status)
                return self._json(proxy_data)
            if p.startswith('/api/'):
                return self._json({'success': False, 'message': 'not mocked: ' + p})
            return super().do_GET()

        def do_POST(self):
            p = urllib.parse.urlparse(self.path).path
            raw = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            calls.append(('POST', p))
            if p == '/api/themes':
                try:
                    state['themes'] = json.loads(raw.decode('utf-8'))
                    state['posted'].append(state['themes'])
                except ValueError:
                    pass
            if p == '/api/theme-libs':
                try:
                    state['libs_posted'].append(json.loads(raw.decode('utf-8')))
                except ValueError:
                    pass
            self._json({'success': True, 'message': 'ok'})

    h = functools.partial(Handler, directory=str(UI))
    httpd = socketserver.ThreadingTCPServer(('127.0.0.1', 0), h)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, 'http://127.0.0.1:%d/' % httpd.server_address[1], calls, state


DEFAULT_LIBS = [{'name': 'FnHub 默认主题库', 'desc': '', 'from': 'FnHub',
                 'url': 'http://127.0.0.1:1/default.json'}]
OTHER_LIBS = [{'name': '自定义库', 'desc': '', 'from': '',
               'url': 'http://127.0.0.1:1/custom.json'}]


def browser_case(pw, label, *, themes, libs=DEFAULT_LIBS, proxy_data, proxy_status=200,
                 storage=None, expect_count, expect_proxy, expect_cards=None, proxy_meta=None):
    httpd, base, calls, state = serve(themes, libs, proxy_data, proxy_status, storage, proxy_meta)
    browser = pw.chromium.launch(executable_path=CHROME, headless=True,
                                 args=['--no-sandbox', '--disable-dev-shm-usage'])
    page = browser.new_page(viewport={'width': 1400, 'height': 900})
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    if storage:
        script = ';'.join("try{localStorage.setItem(%s,%s)}catch(e){}" %
                           (json.dumps(k), json.dumps(v))
                           for k, v in storage.items())
        page.add_init_script(script)
    try:
        page.goto(base + 'index.html', wait_until='domcontentloaded', timeout=20000)
        expect_text = '%d 个主题' % expect_count
        try:
            page.wait_for_function(
                "document.querySelector('#themeCount') && "
                "document.querySelector('#themeCount').textContent.trim() === %s && "
                "!document.querySelector('#themeCount').textContent.includes('正在')" %
                json.dumps(expect_text), timeout=12000)
        except Exception:
            pass
        page.wait_for_timeout(600)   # 让静默加载与后续 POST 全部落地
        count_text = page.locator('#themeCount').inner_text().strip()
        cards = page.locator('#themeGrid .theme-card').count()
        proxy_hits = sum(1 for c in calls if c[0] == 'proxy')
        rec('browser/' + label, '主题数标签正确', count_text == expect_text,
            'got=%r want=%r' % (count_text, expect_text))
        rec('browser/' + label, '未点任何按钮即渲染主题卡片',
            cards == (expect_cards if expect_cards is not None else min(expect_count, 10)),
            'cards=%d' % cards)
        rec('browser/' + label, '默认加载请求次数符合预期',
            proxy_hits == expect_proxy, 'proxy=%d want=%d' % (proxy_hits, expect_proxy))
        rec('browser/' + label, '无 JS 异常', not errors, '; '.join(errors[:2]))
        return state, calls
    finally:
        browser.close()
        httpd.shutdown()


def browser_checks():
    with sync_playwright() as pw:
        # A. 全新安装：本地主题为空，远程能拉到 3 个 → 打开即有内容
        st, _ = browser_case(
            pw, '首次打开', themes=[],
            proxy_data=[theme(1), theme(2), theme(3)],
            expect_count=3, expect_proxy=1)
        rec('browser/首次打开', '默认加载结果已写回后端',
            bool(st['posted']) and len(st['posted'][-1]) == 3,
            'posted=%s' % ([len(x) for x in st['posted']]))

        # B. 旧版遗留的「已自动加载过」标记不能阻止这次加载
        browser_case(
            pw, '遗留标记', themes=[],
            proxy_data=[theme(1, 'R')],
            storage={'fnhub_theme_autoload_v1': '1'},
            expect_count=1, expect_proxy=1)

        # C. 远程全失败：保留本地主题，不清空
        st, _ = browser_case(
            pw, '远程失败', themes=[theme(i, 'L') for i in range(1, 6)],
            proxy_data=[], proxy_status=502,
            expect_count=5, expect_proxy=1)
        rec('browser/远程失败', '失败时不覆盖本地主题', not st['posted'],
            'posted=%s' % ([len(x) for x in st['posted']]))

        # D. 增量合并：本地 2 + 远程 3（1 个 ID 重复）= 4
        st, _ = browser_case(
            pw, '增量合并', themes=[theme(1, 'L'), theme(2, 'L')],
            proxy_data=[theme(2, 'L'), theme(3, 'R'), theme(4, 'R')],
            expect_count=4, expect_proxy=1)
        rec('browser/增量合并', '合并后的完整主题写回后端',
            bool(st['posted']) and len(st['posted'][-1]) == 4,
            'posted=%s' % ([len(x) for x in st['posted']]))

        # E. 库源列表为空（后端异常/存量被清）→ 回退内置默认来源 FALLBACK_LIB 仍拉取
        st, calls = browser_case(
            pw, '库源列表为空回退默认源', themes=[], libs=[],
            proxy_data=[theme(1, 'F'), theme(2, 'F')],
            expect_count=2, expect_proxy=1)
        pq = [c[1] for c in calls if c[0] == 'proxy']
        rec('browser/库源列表为空回退默认源', '使用内置默认库源地址拉取',
            bool(pq) and 'style.xandy.dpdns.org%2FFnHub_Styles.json' in pq[0],
            'query=%s' % pq)

        # F. 库源名称不叫「FnHub 默认主题库」时也照样加载（v1.2.81：不再有默认名特判）
        browser_case(
            pw, '非默认名库源', themes=[], libs=OTHER_LIBS,
            proxy_data=[theme(1, 'O'), theme(2, 'O')],
            expect_count=2, expect_proxy=1)

        # G. 自描述库源（JSON 自带 _meta + data）必须能解包加载出主题
        browser_case(
            pw, '自描述库源', themes=[], libs=OTHER_LIBS,
            proxy_data={'_meta': {'name': 'FnHub 默认主题库', 'desc': '', 'from': 'FnHub'},
                        'data': [theme(1, 'S'), theme(2, 'S')]},
            expect_count=2, expect_proxy=1)

        # H. 旧版「显式全不选」storage 残留不再阻止加载（v1.2.81：勾选逻辑已移除）
        browser_case(
            pw, '旧勾选记录已失效', themes=[], libs=DEFAULT_LIBS,
            proxy_data=[theme(1, 'W')],
            storage={'fnhub_theme_selection_v1': '[]',
                     'fnhub_theme_selection_explicit_v1': '1',
                     'fnhub_theme_selection_v1_old': '["https://fndesk.imcq.top/theme/theme_bbs.json"]'},
            expect_count=1, expect_proxy=1)

        refresh_checks(pw)


def refresh_checks(pw):
    """标题栏「更新主题库」：点击后立即重新拉取最新主题并刷新列表。"""
    state = {'themes': [], 'posted': [], 'proxy_calls': 0}
    first = [theme(1, 'A'), theme(2, 'A')]
    second = [theme(1, 'A'), theme(2, 'A'), theme(3, 'B')]

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, status=200):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            p = urllib.parse.urlparse(self.path).path
            if p == '/api/config':
                return self._json(CONFIG)
            if p == '/api/theme-libs':
                return self._json(DEFAULT_LIBS)
            if p == '/api/themes':
                return self._json(state['themes'])
            if p == '/api/proxy':
                state['proxy_calls'] += 1
                return self._json(first if state['proxy_calls'] == 1 else second)
            if p.startswith('/api/'):
                return self._json({'success': False, 'message': 'not mocked: ' + p})
            return super().do_GET()

        def do_POST(self):
            p = urllib.parse.urlparse(self.path).path
            raw = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            if p == '/api/themes':
                try:
                    state['themes'] = json.loads(raw.decode('utf-8'))
                    state['posted'].append(len(state['themes']))
                except ValueError:
                    pass
            self._json({'success': True, 'message': 'ok'})

    h = functools.partial(Handler, directory=str(UI))
    httpd = socketserver.ThreadingTCPServer(('127.0.0.1', 0), h)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = 'http://127.0.0.1:%d/' % httpd.server_address[1]
    browser = pw.chromium.launch(executable_path=CHROME, headless=True,
                                 args=['--no-sandbox', '--disable-dev-shm-usage'])
    page = browser.new_page(viewport={'width': 1400, 'height': 900})
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    group = 'browser/更新主题库'
    try:
        page.goto(base + 'index.html', wait_until='domcontentloaded', timeout=20000)
        page.wait_for_function(
            "document.querySelector('#themeCount') && "
            "document.querySelector('#themeCount').textContent.trim() === '2 个主题'",
            timeout=12000)
        page.wait_for_timeout(300)
        btn = page.locator('#btnThemeRefresh')
        rec(group, '按钮初始为「更新主题库」且可点击',
            btn.count() == 1 and btn.inner_text().strip() == '更新主题库' and btn.is_enabled(),
            'n=%d text=%r' % (btn.count(), btn.inner_text().strip() if btn.count() else ''))
        btn.click()
        try:
            page.wait_for_function(
                "document.querySelector('#themeCount') && "
                "document.querySelector('#themeCount').textContent.trim() === '3 个主题'",
                timeout=12000)
        except Exception:
            pass
        page.wait_for_timeout(400)
        cnt = page.locator('#themeCount').inner_text().strip()
        cards = page.locator('#themeGrid .theme-card').count()
        rec(group, '点击后重新拉取并刷新为最新主题',
            cnt == '3 个主题' and cards == 3 and state['proxy_calls'] == 2,
            'count=%r cards=%d proxy_calls=%d' % (cnt, cards, state['proxy_calls']))
        rec(group, '最新主题已写回后端',
            bool(state['posted']) and state['posted'][-1] == 3,
            'posted=%s' % state['posted'])
        rec(group, '结束后按钮恢复「更新主题库」可再次点击',
            btn.inner_text().strip() == '更新主题库' and btn.is_enabled(),
            'text=%r' % btn.inner_text().strip())
        notice = page.locator('#notice').inner_text() if page.locator('#notice').count() else ''
        rec(group, '给出更新完成提示',
            '主题库已更新（3 个主题）' in notice, 'notice=%r' % notice)
        rec(group, '无 JS 异常', not errors, '; '.join(errors[:2]))
    finally:
        browser.close()
        httpd.shutdown()


def lib_meta_checks():
    """lib_meta.py：自描述库源（对象含 _meta）原样保留自己的 name/desc/from。"""
    payload = json.dumps({
        '_meta': {'name': 'FnHub 默认主题库', 'desc': '软件默认主题 · 80后的一代人', 'from': 'FnHub'},
        'data': [{'ID': 8001, '标题': '80后的一代人'}],
    }, ensure_ascii=False).encode('utf-8')

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = socketserver.TCPServer(('127.0.0.1', 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        env = dict(os.environ, no_proxy='*', NO_PROXY='*')
        r = subprocess.run([sys.executable, str(UI / 'lib_meta.py'),
                            'http://127.0.0.1:%d/theme_80s.json' % port],
                           capture_output=True, env=env, timeout=30)
        try:
            got = json.loads(r.stdout.decode('utf-8', 'replace'))
        except ValueError:
            got = {}
        meta = got.get('_meta') if isinstance(got, dict) else None
        rec('lib_meta', '自描述 _meta 原样透传（名称/作者可读）',
            isinstance(meta, dict) and meta.get('name') == 'FnHub 默认主题库'
            and meta.get('from') == 'FnHub' and isinstance(got.get('data'), list),
            'rc=%d out=%s' % (r.returncode, r.stdout[:160]))
    finally:
        srv.shutdown()

    # 纯数组（旧格式）→ _meta 为 null，不再去任何外部清单查表
    arr_payload = json.dumps([{'ID': 1, '标题': '纯数组主题'}], ensure_ascii=False).encode('utf-8')

    class H2(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(arr_payload)))
            self.end_headers()
            self.wfile.write(arr_payload)

    srv2 = socketserver.TCPServer(('127.0.0.1', 0), H2)
    port2 = srv2.server_address[1]
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    try:
        env = dict(os.environ, no_proxy='*', NO_PROXY='*')
        r = subprocess.run([sys.executable, str(UI / 'lib_meta.py'),
                            'http://127.0.0.1:%d/plain.json?v=123' % port2],
                           capture_output=True, env=env, timeout=30)
        try:
            got = json.loads(r.stdout.decode('utf-8', 'replace'))
        except ValueError:
            got = {}
        rec('lib_meta', '纯数组不查外部清单（_meta 为 null，data 保留）',
            isinstance(got, dict) and got.get('_meta') is None
            and isinstance(got.get('data'), list) and len(got.get('data')) == 1
            and got.get('url', '').endswith('/plain.json'),
            'rc=%d out=%s' % (r.returncode, r.stdout[:160]))
    finally:
        srv2.shutdown()


def migrate_checks():
    """theme_migrate.py：老机器升级时清掉官方主题库数据，换成自有库源（只跑一次）。"""
    tmp = SANDBOX / 'migrate'
    data_dir = tmp / 'deskdata'
    snap_dir = data_dir / 'lib/fnhub_theme_cache'
    snap_dir.mkdir(parents=True, exist_ok=True)
    old_libs = [
        {'name': 'Fndesk 主题库', 'desc': '', 'from': '米恋泥',
         'url': 'https://fndesk.imcq.top/theme/theme_bbs.json'},
        {'name': 'Fndesk - 异环', 'desc': '', 'from': '米恋泥',
         'url': 'https://fndesk.imcq.top/theme/theme_yihuan.json'},
        {'name': '多风格测试主题库', 'desc': '', 'from': '米恋泥 AI',
         'url': 'https://u18aa701a12.admin49.top/theme.json'},
        {'name': '未命名库源', 'desc': '', 'from': '',
         'url': 'https://style.xandy.dpdns.org/theme_80s.json'},
    ]
    (data_dir / 'theme_list.json').write_text(json.dumps(old_libs, ensure_ascii=False), encoding='utf-8')
    old_themes = [{'ID': i, '标题': '官方主题%d' % i} for i in range(0, 31)]
    old_themes.append({'ID': 999, '标题': '用户自建主题'})
    (data_dir / 'theme.json').write_text(json.dumps(old_themes, ensure_ascii=False), encoding='utf-8')
    old_keys = ['0659720fecd2c0d3a621c9ba45c1aaee', '857aa12f26020ff628401050b3bdc55f',
                '9c16f80143321ff61a177d25248d19b2', '67c73ccdec650b4a1b934ff255e1ab1b',
                '80d7b47bbe9e7c877ae7157b8a53ec03', '410e56ee820f2044413b68d4b28eaa7f']
    for k in old_keys:
        (snap_dir / (k + '.json')).write_text('[]', encoding='utf-8')
    (data_dir / 'bg_list.json').write_text(json.dumps(
        [{'name': 'Fndesk默认壁纸库', 'url': 'https://fndesk.imcq.top/theme/bg/bg_test.json'}],
        ensure_ascii=False), encoding='utf-8')
    cfg_before = json.dumps({'desktopWallpaper': '/deskdata/fnhub/desktopWallpaper.jpg'})
    (data_dir / 'fnhub.json').write_text(cfg_before, encoding='utf-8')

    env = dict(os.environ, no_proxy='*', NO_PROXY='*')
    r = subprocess.run([sys.executable, str(UI / 'theme_migrate.py'), str(data_dir), str(SEED)],
                       capture_output=True, env=env, timeout=30)
    try:
        libs = json.loads((data_dir / 'theme_list.json').read_text(encoding='utf-8'))
    except ValueError:
        libs = []
    rec('migrate', '官方/旧库源已清，只剩自有库源',
        len(libs) == 1 and libs[0].get('url') == 'https://style.xandy.dpdns.org/FnHub_Styles.json'
        and libs[0].get('name') == 'FnHub 默认主题库',
        'libs=%s' % libs)
    try:
        themes = json.loads((data_dir / 'theme.json').read_text(encoding='utf-8'))
    except ValueError:
        themes = []
    ids = sorted(str(t.get('ID')) for t in themes)
    rec('migrate', '官方 31 个主题已清，保留自建主题并补入 80 后',
        ids == ['8001', '999'], 'ids=%s themes=%s' % (ids, themes))
    new_key = hashlib.md5(b'https://style.xandy.dpdns.org/FnHub_Styles.json').hexdigest()
    left = sorted(p.name for p in snap_dir.glob('*.json'))
    rec('migrate', '旧快照已清（只留自有库源快照）',
        left in ([new_key + '.json'], []), 'left=%s' % left)
    try:
        bg = json.loads((data_dir / 'bg_list.json').read_text(encoding='utf-8'))
    except ValueError:
        bg = None
    rec('migrate', '官方壁纸库清单已清空', bg == [], 'bg=%s' % bg)
    rec('migrate', 'fnhub.json 配置未被改动',
        (data_dir / 'fnhub.json').read_text(encoding='utf-8') == cfg_before)
    rec('migrate', '迁移完成写标记',
        (data_dir / '.theme_own_migrated_v1').is_file() and r.returncode == 0,
        r.stdout.decode('utf-8', 'replace')[:160])

    # 再次执行：标记存在 ⇒ 直接跳过，即使有人手动加了别的库源也不动
    libs2 = libs + [{'name': '我的另一个库', 'desc': '', 'from': 'me',
                     'url': 'https://example.com/my.json'}]
    (data_dir / 'theme_list.json').write_text(json.dumps(libs2, ensure_ascii=False), encoding='utf-8')
    subprocess.run([sys.executable, str(UI / 'theme_migrate.py'), str(data_dir), str(SEED)],
                   capture_output=True, env=env, timeout=30)
    try:
        libs3 = json.loads((data_dir / 'theme_list.json').read_text(encoding='utf-8'))
    except ValueError:
        libs3 = []
    rec('migrate', '二次执行被标记拦住（不重复清理用户新增库源）', len(libs3) == 2, 'libs3=%s' % libs3)


def main():
    print('===== 主题库默认加载验证 =====')
    static_checks()
    print('\n----- 真实 CGI -----')
    cgi_checks()
    print('\n----- 浏览器（不点任何按钮）-----')
    browser_checks()
    print('\n----- lib_meta 自描述元信息 -----')
    lib_meta_checks()
    print('\n----- 官方主题库数据迁移（升级一次性清理）-----')
    migrate_checks()
    passed = sum(1 for x in results if x['status'] == 'PASS')
    print('\n合计：%d/%d 通过' % (passed, len(results)))
    for x in results:
        if x['status'] == 'FAIL':
            print('  FAIL [%s] %s %s' % (x['group'], x['name'], x['extra']))
    print('RESULT %d/%d' % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
