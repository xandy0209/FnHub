#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：升级后「个性化配置自动下发」链路（v1.2.41 根因修复）。

★ 为什么需要这个探针
--------------------
老板 2026-12-13 实机反馈：「配置好了，软件一个更新又自动恢复了」。

根因（已定位）：`cmd/post_upgrade.sh` 的后台体调 `index.cgi` 时
**只传了 REQUEST_METHOD / QUERY_STRING / CONTENT_LENGTH，唯独没传
`REQUEST_URI`**。而 index.cgi 的路由靠 REQUEST_URI 定位分支：

    URI="${REQUEST_URI:-/}"  →  REL="$URI"  →  case "$REL" in ... /api/apply)

⇒ URI 落到默认的 "/" ⇒ 路由进**首页分支** ⇒ 输出 "fnstyle: UI not found"
⇒ **apply_to_system 从来没被执行过** ⇒ 升级后样式一直是原生的。

⚠️ 这类缺陷**极难靠肉眼发现**：
  · CGI 退出码是 0（失败也是 0）
  · post_upgrade.sh 只写日志、不看返回
  · 升级流程本身"成功"（应用中心显示装好了）
  ⇒ 唯一能发现它的办法就是**真的跑一遍下发，看资源有没有落到 www**。

★ 探针做法
----------
复用 verify/verify_first_apply.py 的沙箱模式（把硬编码路径重写到临时目录），
但**不复用它的调用方式** —— 本探针刻意模拟 post_upgrade.sh 后台体的调用：

  A 组（模拟旧版后台体）：不传 REQUEST_URI ⇒ 断言「apply 没有生效」
  B 组（模拟修复后后台体）：传 REQUEST_URI=/api/apply ⇒ 断言「apply 生效」

⇒ A 组失败 + B 组成功 ⇒ 精确证明「REQUEST_URI 就是那个根因」，
   而不是「环境没配好 / 沙箱有问题」。

★ 断言口径
----------
  · 必须断言**资源真的落到 www/ 与 www.zip**（三处同改），
    不能只断言 CGI 退出码（CGI 失败也是 0 —— 与 appcenter-cli 同款坑）。
  · 必须断言 B 组的「生效计数」> 0（内部模式的 FNSTYLE_APPLY_RESULT 行）。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

SRC = Path('/Volumes/SSD-Data/trae/FnOsApp')
S = Path('/tmp/fnstyle_postupgrade_probe')
UI = S / 'var/apps/fnstyle/target/ui'
WWW = S / 'www'
RESTORE = S / '.restore'
TOW = RESTORE / 'tow'
ZIP = RESTORE / 'www.zip'
SHARE = S / 'appshare/fnstyle/deskdata'
BIN = S / 'bin'

SEED_IMAGES = ('loginBackground.png', 'loginLogo.png', 'deviceLogo.png',
               'webFavicon.png', 'desktopWallpaper.jpg')

CHECKS = []


def _safe_rmtree(path, ignore_errors=True):
    """删沙箱目录；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22 教训：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到 ⇒ 探针被强行中断。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时目录）。
    """
    try:
        shutil.rmtree(path, ignore_errors=ignore_errors)
    except BaseException:
        pass


def check(item, ok, detail=""):
    CHECKS.append((item, bool(ok), detail))
    print("  %s %-52s %s" % ("✅" if ok else "❌", item, detail))
    return bool(ok)


def md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()[:12]


def build():
    """搭沙箱：完整复刻 verify_first_apply.py 的路径重写。"""
    if S.exists():
        _safe_rmtree(S)
    for d in (UI.parent, WWW / 'assets', RESTORE, TOW, SHARE / 'fnstyle',
              SHARE / 'upload', SHARE / 'lib',
              S / 'appshare/fndesk/deskdata', BIN,
              S / 'var/apps/fnstyle/shares'):
        d.mkdir(parents=True, exist_ok=True)

    shutil.copytree(SRC / 'app/ui', UI, dirs_exist_ok=True)

    # ⚠️ 沙箱化改写（与 verify/verify_first_apply.py 同口径）：
    #   ① 路径重写：把 index.cgi 里的硬编码路径指向沙箱；
    #   ② root 检查旁路：本机不是 root ⇒ /api/apply 会直接 fail，
    #      旁路只认 FNSTYLE_SANDBOX=1（沙箱专用，生产代码里没有这个口子）。
    repl = [
        ('/var/apps/fnstyle/target', str(S / 'var/apps/fnstyle/target')),
        ('/vol1/@appshare/fnstyle/deskdata', str(SHARE)),
        ('/vol1/@appshare/fndesk/deskdata', str(S / 'appshare/fndesk/deskdata')),
        ('/usr/trim/share/.restore', str(RESTORE)),
        ('/usr/trim/www', str(WWW)),
        ('APP_ROOT="/var/apps/${APP_NAME}/target"',
         'APP_ROOT="%s/var/apps/fnstyle/target"' % S),
    ]
    for p in UI.rglob('*'):
        if not p.is_file():
            continue
        if p.suffix not in ('.cgi', '.py', '.sh') and p.name != 'config':
            continue
        try:
            t = p.read_text(encoding='utf-8')
        except Exception:
            continue
        orig = t
        for a, b in repl:
            t = t.replace(a, b)
        t = t.replace('if ! is_root; then',
                      'if [ "${FNSTYLE_SANDBOX:-0}" != "1" ] && ! is_root; then')
        if t != orig:
            p.write_text(t, encoding='utf-8')

    # 沙箱专用命令桩（md5sum 等）
    (BIN / 'md5sum').write_text(
        '#!/bin/sh\nfor f in "$@"; do md5 -q "$f" | tr -d "\\n"; printf "  %s\\n" "$f"; done\n')
    (BIN / 'md5sum').chmod(0o755)
    # ⚠️ **不能**给 zip 造假桩：apply 会真的往 www.zip 里写条目，
    #    空壳桩会让 zip 里的内容永远 MISSING ⇒ 三处同改断言假红。
    #    ⇒ 用系统真 zip（仅在 PATH 前面加沙箱 bin，不遮蔽 zip 本身）。

    # fnOS 原生系统 www/：只有框架文件，没有任何个性化图片
    (WWW / 'index.html').write_text(
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<title>飞牛 fnOS</title>'
        '<meta property="og:title" content="飞牛 fnOS">'
        '<meta property="og:site_name" content="飞牛 fnOS">'
        '<meta property="og:description" content="飞牛私有云存储系统">'
        '<link rel="icon" href="/favicon.ico">'
        '</head><body><div id="root"></div>'
        '<script src="/assets/index-D1auxRov.js"></script>'
        '</body></html>', encoding='utf-8')
    (WWW / 'assets/index-D1auxRov.js').write_text(
        'var R3=e=>{let t="host - brand";e?document.title=`Stone‘s Wish`:document.title=t};',
        encoding='utf-8')

    with zipfile.ZipFile(ZIP, 'w') as z:
        z.write(WWW / 'index.html', 'index.html')
        z.write(WWW / 'assets/index-D1auxRov.js', 'assets/index-D1auxRov.js')
    shutil.copytree(WWW, TOW, dirs_exist_ok=True)

    # 播种一份「用户配置」（模拟用户已经配好的个性化设置）
    shutil.copyfile(SRC / 'app/seed/fnstyle.json', SHARE / 'fnstyle.json')
    for n in SEED_IMAGES:
        shutil.copyfile(SRC / 'app/seed/fnstyle' / n, SHARE / 'fnstyle' / n)


def make_env(with_request_uri):
    """构造 CGI 调用环境。

    ★ with_request_uri=False ⇒ **刻意复刻旧版 post_upgrade.sh 的调用方式**
      （唯独不传 REQUEST_URI）⇒ 用来证明根因。
    ★ with_request_uri=True ⇒ 修复后的调用方式。
    """
    env = os.environ.copy()
    env.update({
        'PATH': str(BIN) + os.pathsep + env['PATH'],
        'FNSTYLE_SANDBOX': '1',
        'FNSTYLE_INTERNAL': '1',
        'FNSTYLE_APPLY_INTERNAL': '1',
        'TRIM_DATA_SHARE_PATHS': str(SHARE.parent),
        'FNSTYLE_DATA_DIR': str(SHARE),
        'FNSTYLE_CFG_FILE': str(SHARE / 'fnstyle.json'),
        'REQUEST_METHOD': 'POST',
        'SCRIPT_NAME': '/index.cgi',
        'QUERY_STRING': '', 'CONTENT_LENGTH': '0', 'CONTENT_TYPE': '',
        'SERVER_PROTOCOL': 'HTTP/1.1', 'SERVER_NAME': '127.0.0.1',
        'SERVER_PORT': '8443', 'HTTP_HOST': '127.0.0.1:8443',
        'REMOTE_ADDR': '127.0.0.1', 'HTTPS': 'on',
    })
    if with_request_uri:
        env['REQUEST_URI'] = '/api/apply'
        env['PATH_INFO'] = '/api/apply'
    else:
        # ⚠️ 旧版后台体就是这个状态：没有 REQUEST_URI ⇒ URI 落到 "/"
        env.pop('REQUEST_URI', None)
        env.pop('PATH_INFO', None)
    return env


def run_apply(with_request_uri):
    env = make_env(with_request_uri)
    return subprocess.run(['bash', str(UI / 'index.cgi')], env=env,
                          capture_output=True, text=True, timeout=180)


def resources_landed():
    """资源是否落到了 www / tow / www.zip 三处（与首次应用探针同口径）。"""
    landed = []
    for n in SEED_IMAGES:
        src = md5(SHARE / 'fnstyle' / n)
        w = md5(WWW / 'deskdata/fnstyle' / n) if (WWW / 'deskdata/fnstyle' / n).exists() else 'MISSING'
        t = md5(TOW / 'deskdata/fnstyle' / n) if (TOW / 'deskdata/fnstyle' / n).exists() else 'MISSING'
        try:
            with zipfile.ZipFile(ZIP) as z:
                zmd5 = hashlib.md5(z.read('deskdata/fnstyle/' + n)).hexdigest()[:12]
        except Exception:
            zmd5 = 'MISSING'
        landed.append(("%s 三处同改" % n, src == w == t == zmd5,
                       "源=%s www=%s tow=%s zip=%s" % (src, w, t, zmd5)))
    return landed


def main():
    print("=" * 74)
    print("升级后自动下发链路探针（v1.2.41 根因：REQUEST_URI 缺失 ⇒ 路由落进首页）")
    print("=" * 74)

    # ---------- A 组：模拟旧版后台体（不传 REQUEST_URI）----------
    print("\n【A 组】模拟旧版 post_upgrade.sh 后台体（**不传** REQUEST_URI）")
    build()
    ra = run_apply(with_request_uri=False)
    a_out = (ra.stdout or '') + (ra.stderr or '')
    a_landed = resources_landed()
    a_ok = all(ok for _, ok, _ in a_landed)
    check("A 组：apply 未生效（资源没落到 www）—— 这是旧版的真实行为",
          not a_ok, "落地 %d/%d 项" % (sum(1 for _, o, _ in a_landed if o), len(a_landed)))
    check("A 组：输出**不含**生效计数（apply_to_system 从未执行）",
          "FNSTYLE_APPLY_RESULT" not in a_out and
          re.search(r"生效\s*\d+", a_out) is None,
          repr(a_out[-160:]))

    # ---------- B 组：模拟修复后后台体（传 REQUEST_URI）----------
    print("\n【B 组】模拟修复后 post_upgrade.sh 后台体（传 REQUEST_URI=/api/apply）")
    build()
    rb = run_apply(with_request_uri=True)
    b_out = (rb.stdout or '') + (rb.stderr or '')
    b_landed = resources_landed()
    for item, ok, detail in b_landed:
        check("B 组：" + item, ok, detail)
    check("B 组：输出含生效计数 ⇒ 实际命中了 /api/apply 并执行了 apply",
          "FNSTYLE_APPLY_RESULT" in b_out or re.search(r"生效\s*\d+", b_out) is not None,
          repr(b_out[-200:]))
    check("B 组：输出含 ✓ 明细（逐项下发成功）",
          "✓" in b_out, repr(b_out[-160:]))

    # ---------- C 组：静态断言（防止回归）----------
    print("\n【C 组】静态断言（cmd/post_upgrade.sh 的源码契约）")
    pu = (SRC / 'cmd/post_upgrade.sh').read_text(encoding='utf-8')
    # ⚠️ 只认**真正的赋值行**（行首缩进 + REQUEST_URI="…"），
    #    不能用全文正则 —— 否则会匹配到**注释**里的 "REQUEST_URI=/api/apply"
    #    ⇒ 变异测试（把赋值删掉）会漏网 ⇒ 探针假绿。
    pu_assign = re.search(r"^\s*REQUEST_URI\s*=\s*[\"']/api/apply[\"']", pu, re.M)
    check("post_upgrade.sh 显式传 REQUEST_URI=/api/apply（真赋值行，非注释）",
          pu_assign is not None,
          "找到赋值行" if pu_assign else "找不到 REQUEST_URI 赋值行")
    check("post_upgrade.sh 传 PATH_INFO（兼容不同 CGI 解析口径）",
          re.search(r"^\s*PATH_INFO\s*=\s*[\"']/api/apply[\"']", pu, re.M) is not None)
    check("post_upgrade.sh 有重试逻辑（max_attempt 真赋值行）",
          re.search(r"^max_attempt=\d+", pu, re.M) is not None)
    check("post_upgrade.sh 下发前等待延迟还原（restore_pending 真赋值行）",
          re.search(r"^PENDING=\"\$\{GUARD_DIR2?\}/restore_pending\"", pu, re.M) is not None
          or re.search(r"^\s*\[ -f \"\$PENDING\" \]", pu, re.M) is not None)
    check("post_upgrade.sh 不再因 socket 未就绪而跳过下发",
          "等待服务就绪超时（30s），跳过" not in pu)
    ic = (SRC / 'cmd/install_callback').read_text(encoding='utf-8')
    check("install_callback 有「已装过 → 兜底派发下发」的逻辑",
          "post_upgrade.sh" in ic and "fnstyle.json" in ic)
    cg = (SRC / 'app/ui/index.cgi').read_text(encoding='utf-8')
    check("index.cgi 内部模式输出 FNSTYLE_APPLY_RESULT（供重试判定）",
          "FNSTYLE_APPLY_RESULT" in cg)

    npass = sum(1 for _, ok, _ in CHECKS if ok)
    nfail = len(CHECKS) - npass
    print("\n" + "=" * 74)
    print("通过 %d 项，失败 %d 项" % (npass, nfail))
    if nfail:
        for item, ok, detail in CHECKS:
            if not ok:
                print("  [FAIL] %s → %s" % (item, detail))
    print("=" * 74)

    try:
        (S / 'result.json').write_text(json.dumps({
            'scenario': '升级后个性化配置自动下发',
            'checks': [{'item': i, 'status': 'PASS' if o else 'FAIL', 'detail': d}
                       for i, o, d in CHECKS],
            'passed': npass, 'total': len(CHECKS),
        }, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception:
        pass

    return 0 if nfail == 0 else 1


if __name__ == '__main__':
    try:
        rc = main()
    finally:
        _safe_rmtree(str(S))
    sys.exit(rc)
