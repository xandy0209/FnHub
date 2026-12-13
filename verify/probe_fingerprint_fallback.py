#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：v1.2.48 —— 指纹降级 / 标签重复 / 还原统计被覆盖 / .restoring 残留。

★ 为什么有这四个点
------------------
它们都是 2026-12-13 第二轮实机升级复现（v1.2.47 已修好主根因）后，
从「实机状态 vs 日志」对不上账的过程中挖出来的**次生缺陷**：

1. **指纹降级覆盖**
   `rewrite_index_html()` 用 `md5sum` 算脚本指纹。拿不到指纹时（容器内
   没有 md5sum、或 UI_DIR/static/js/*.js 不在），它会**先 sed 删掉原有
   带 `?v=` 的标签，再插入裸标签** ⇒ URL 不变 ⇒ 浏览器继续用旧缓存
   ⇒ 明明内容已更新，用户却看不到变化。
   实机还观察到 index.html 里同时出现 3 个 fnstyle 标签。

2. **标签重复插入**
   `apply_style_overrides.ensure_index_html_tag()` 用**裸标签字符串**判断
   「已存在」，与 index.cgi 注入的**带 ?v= 指纹标签**不匹配 ⇒ 判成不存在
   ⇒ 再插一个裸标签 ⇒ 同一脚本被加载两次。

3. **还原统计被覆盖成 0**
   `restore_deferred.sh` 在完整还原**之后**又跑一次 `--verify-only`；
   `--verify-only` 是独立进程，stats 恒为初始值 0，
   而 `write_status()` 无条件落盘 ⇒ 把上一次真实统计覆盖成全 0。
   实机症状：restore_now.log 打印「zip 剔除 0 / 改写 6，目录改写 7」，
   而 restore_status.json 里全是 0 ⇒ 排查时完全对不上账。

4. **68MB 备份残留**
   `restore_system.clean_zip()` 把 zip 备份到 `www.zip.restoring`，
   中和成功后**从不删除** ⇒ 每次卸载都往系统还原点目录塞一份 68MB 垃圾，
   还会误导排查（有人误以为 fnOS 从它重建 www/ —— 实测并非如此）。

★ 探针做法（断言行为，不查源码字符串）
--------------------------------------
  D 组：指纹不可用时，原生 index.html 里已有的带 ?v= 标签**必须原样保留**
  E 组：`ensure_index_html_tag` 对「已有带指纹标签」的 index.html **必须幂等**
  F 组：`--verify-only` 落盘后，restore_status.json 的 stats **必须保留**真实值
  G 组：中和成功后，`.restoring` 备份**必须已被删除**
  H 组（变异测试）：把四处修复分别改回旧写法 ⇒ 对应断言**必须失败**
"""
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

SRC = Path('/Volumes/SSD-Data/trae/FnOsApp')
S = Path('/tmp/fnstyle_fp_probe')
UI = S / 'var/apps/fnstyle/target/ui'
WWW = S / 'www'
RESTORE = S / '.restore'
TOW = RESTORE / 'tow'
ZIP = RESTORE / 'www.zip'
SHARE = S / 'appshare/fnstyle/deskdata'
BIN = S / 'bin'
GUARD = RESTORE / 'fnstyle-guard'

SEED_IMAGES = ('loginBackground.png', 'loginLogo.png', 'deviceLogo.png',
               'webFavicon.png', 'desktopWallpaper.jpg')

CHECKS = []


def _safe_rmtree(path):
    try:
        shutil.rmtree(path, ignore_errors=True)
    except BaseException:
        pass


def check(item, ok, detail="", invert=False):
    """记一条断言。

    invert=True ⇒ 语义反转：**期望该缺陷存在**时才算通过（变异组用）。
    """
    raw = bool(ok)
    real = (not raw) if invert else raw
    CHECKS.append((item, real, detail))
    print("  %s %-58s %s" % ("✅" if real else "❌", item, detail))
    return real


# ============================================================
# 沙箱搭建
# ============================================================
def build(mutate=None):
    """搭沙箱。mutate 指定要回退的修复点（变异测试用）。"""
    if S.exists():
        _safe_rmtree(S)
    for d in (UI.parent, WWW / 'assets', RESTORE, TOW, GUARD,
              SHARE / 'fnstyle', SHARE / 'upload', SHARE / 'lib',
              S / 'appshare/fndesk/deskdata', BIN):
        d.mkdir(parents=True, exist_ok=True)

    shutil.copytree(SRC / 'app/ui', UI, dirs_exist_ok=True)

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
        if mutate:
            t = mutate(t)
        if t != orig:
            p.write_text(t, encoding='utf-8')

    # 沙箱的 md5sum：正常版（算得出指纹）
    (BIN / 'md5sum').write_text(
        '#!/bin/sh\nfor f in "$@"; do md5 -q "$f" | tr -d "\\n"; '
        'printf "  %s\\n" "$f"; done\n')
    (BIN / 'md5sum').chmod(0o755)

    # 原生 index.html（带 fnstyle 标签 —— 模拟"已注入过"的状态）
    (WWW / 'index.html').write_text(
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<title>飞牛 fnOS</title>'
        '<meta property="og:title" content="飞牛 fnOS">'
        '<meta property="og:site_name" content="飞牛 fnOS">'
        '<meta property="og:description" content="飞牛私有云存储系统">'
        '<link rel="icon" href="/favicon.ico">'
        '<script src="./fnstyle-runtime.js?v=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa">'
        '<script src="./fnstyle-login.js?v=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb">'
        '</head><body><div id="root"></div>'
        '<script src="/assets/index-D1auxRov.js"></script>'
        '</body></html>', encoding='utf-8')
    (WWW / 'assets/index-D1auxRov.js').write_text(
        'var R3=e=>{let t="host - brand";e?document.title=`S`:document.title=t};',
        encoding='utf-8')

    with zipfile.ZipFile(ZIP, 'w') as z:
        z.write(WWW / 'index.html', 'index.html')
        z.write(WWW / 'assets/index-D1auxRov.js', 'assets/index-D1auxRov.js')
    shutil.copytree(WWW, TOW, dirs_exist_ok=True)

    shutil.copyfile(SRC / 'app/seed/fnstyle.json', SHARE / 'fnstyle.json')
    for n in SEED_IMAGES:
        shutil.copyfile(SRC / 'app/seed/fnstyle' / n, SHARE / 'fnstyle' / n)


# ============================================================
# D 组：指纹不可用时保留原有带 ?v= 的标签
# ============================================================
def run_rewrite_index_html(env_extra=None):
    """调用 index.cgi 的 rewrite_index_html 走一遍。

    做法：把 index.cgi 抽出来当 sh 脚本 source 进一个 driver，
    传入 SYS_WWW / UI_DIR 等变量，调用 rewrite_index_html。
    """
    cgi = UI / 'index.cgi'
    txt = cgi.read_text(encoding='utf-8')
    # 截取到第一个非函数定义的顶层代码之前，保留所有函数定义
    # 简单做法：整份 source（index.cgi 顶层主要是函数定义 + 末尾 dispatcher）
    # 我们只 source 函数定义部分 —— 找到 "main()" 之类的调用前截断
    m = re.search(r'^\s*(main|dispatch|run)\s*\(\)\s*\{', txt, re.M)
    if m:
        txt = txt[:m.start()]
    driver = S / 'driver.sh'
    driver.write_text(
        '#!/bin/sh\n'
        'set -e\n'
        'log_debug() { echo "[debug] $*" >&2; }\n'
        'log_info() { echo "[info] $*" >&2; }\n'
        'log_warn() { echo "[warn] $*" >&2; }\n'
        'log_error() { echo "[error] $*" >&2; }\n'
        'APP_ROOT="%s"\n'
        'UI_DIR="${APP_ROOT}/ui"\n'
        'SYS_WWW="%s"\n'
        'RESTORE_ZIP="%s"\n'
        'RESTORE_TOW="%s"\n'
        '. "%s"\n'
        'rewrite_index_html "%s/index.html"\n'
        % (S / 'var/apps/fnstyle/target', WWW, ZIP, TOW, cgi, WWW),
        encoding='utf-8')
    env = dict(os.environ)
    env['PATH'] = '%s:%s' % (BIN, env.get('PATH', ''))
    env.update(env_extra or {})
    r = subprocess.run(['sh', str(driver)], env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return r


def group_d(mutate=None):
    """D 组：指纹不可用（md5sum 缺失 / 源文件缺失）时保留原有带 ?v= 标签。"""
    build(mutate=mutate)

    # 让 md5sum 不可用：把沙箱 bin 里的 md5sum 换成"算不出指纹"的桩
    (BIN / 'md5sum').write_text('#!/bin/sh\nexit 0\n')
    (BIN / 'md5sum').chmod(0o755)

    r = run_rewrite_index_html()
    html = (WWW / 'index.html').read_text(encoding='utf-8')

    has_finger = re.search(r'src="\./fnstyle-runtime\.js\?v=[0-9a-f]+"', html)
    has_bare = re.search(r'src="\./fnstyle-runtime\.js"', html)
    n_rt = len(re.findall(r'src="\./fnstyle-runtime\.js[^"]*"', html))

    prefix = "D(变异)" if mutate else "D"
    check("%s1 指纹不可用时原有带 ?v= 的 runtime 标签**被保留**" % prefix,
          bool(has_finger),
          "index.html: %s" % re.findall(r'src="\./fnstyle-runtime\.js[^"]*"', html))
    check("%s2 指纹不可用时没有退化成裸标签" % prefix, not has_bare)
    check("%s3 runtime 标签**不重复**（只有 1 个）" % prefix, n_rt == 1,
          "实际 %d 个" % n_rt)

    n_lg = len(re.findall(r'src="\./fnstyle-login\.js[^"]*"', html))
    check("%s4 login 标签也不重复（只有 1 个）" % prefix, n_lg == 1,
          "实际 %d 个" % n_lg)
    return all(c[1] for c in CHECKS)


# ============================================================
# E 组：ensure_index_html_tag 对已有带指纹标签必须幂等
# ============================================================
def group_e(mutate=None):
    """E 组：apply_style_overrides.ensure_index_html_tag 幂等性。"""
    build(mutate=mutate)
    sys.path.insert(0, str(UI))
    try:
        for m in list(sys.modules):
            if m.startswith('apply_style_overrides'):
                del sys.modules[m]
        import apply_style_overrides as aso
    except Exception as e:
        check("E 组导入 apply_style_overrides 失败", False, str(e))
        return False

    html = (WWW / 'index.html').read_text(encoding='utf-8')
    n_before = len(re.findall(r'src="\./fnstyle-login\.js[^"]*"', html))
    changed, msg = aso.ensure_index_html_tag(str(WWW / 'index.html'))
    html2 = (WWW / 'index.html').read_text(encoding='utf-8')
    n_after = len(re.findall(r'src="\./fnstyle-login\.js[^"]*"', html2))

    prefix = "E(变异)" if mutate else "E"
    check("%s1 已有带指纹标签时**不改动**文件" % prefix, changed is False, msg)
    check("%s2 login 标签数量不变（%d → %d）" % (prefix, n_before, n_after),
          n_before == n_after)
    check("%s3 没有多出裸标签" % prefix,
          not re.search(r'src="\./fnstyle-login\.js"', html2))
    return all(c[1] for c in CHECKS)


# ============================================================
# F 组：--verify-only 不得覆盖真实统计
# ============================================================
def run_restore(mode, script=None):
    """跑 restore_system.py。mode='full' | 'verify'"""
    script = script or (SRC / 'cmd/restore_system.py')
    r = subprocess.run(
        [sys.executable, str(script),
         '--data-dir', str(SHARE), '--www', str(WWW),
         '--restore', str(RESTORE), '--guard', str(GUARD),
         '--settle', '0'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return r


def _mutated_restore_script(mutate):
    """把 restore_system.py 复制一份并应用变异器，返回副本路径。"""
    src = SRC / 'cmd/restore_system.py'
    dst = S / 'restore_system_mut.py'
    t = src.read_text(encoding='utf-8')
    t2 = mutate(t)
    if t2 == t:
        return None          # 变异器没生效 ⇒ 探针无效
    dst.write_text(t2, encoding='utf-8')
    return dst


def group_f(mutate=None):
    """F 组：完整还原后跑 --verify-only，stats 必须保留。"""
    build()

    script = SRC / 'cmd/restore_system.py'
    if mutate:
        script = _mutated_restore_script(mutate)
        if script is None:
            check("F 组变异器未生效（探针无效）", False)
            return False

    # 先让 zip 里带上"注入内容"，使中和逻辑真的会改写条目
    with zipfile.ZipFile(ZIP, 'a') as z:
        z.writestr('fnstyle-runtime.js', 'REAL_RUNTIME_' + 'x' * 100)
        z.writestr('fnstyle-login.js', 'REAL_LOGIN_' + 'x' * 100)

    r1 = run_restore('full', script=script)
    out1 = r1.stdout.decode('utf-8', 'replace')

    st_path = GUARD / 'restore_status.json'
    stats_full = {}
    if st_path.is_file():
        try:
            stats_full = json.loads(st_path.read_text(encoding='utf-8')).get('stats', {})
        except Exception:
            stats_full = {}

    # 再跑 --verify-only（这正是 restore_deferred.sh 的收尾动作）
    r2 = subprocess.run(
        [sys.executable, str(script),
         '--data-dir', str(SHARE), '--www', str(WWW),
         '--restore', str(RESTORE), '--guard', str(GUARD),
         '--verify-only'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    stats_after = {}
    if st_path.is_file():
        try:
            stats_after = json.loads(st_path.read_text(encoding='utf-8')).get('stats', {})
        except Exception:
            stats_after = {}

    prefix = "F(变异)" if mutate else "F"
    # 变异组：期望"统计被覆盖成 0"这个缺陷出现
    if mutate:
        check("%s1 变异：统计被覆盖成 0（缺陷存在）" % prefix,
              stats_after and all(v == 0 for v in stats_after.values()
                                  if isinstance(v, int)),
              "完整还原后=%s，verify 后=%s" % (stats_full, stats_after))
        check("%s2 变异：verify-only 未保留真实统计" % prefix,
              stats_after != stats_full,
              "完整还原后=%s，verify 后=%s" % (stats_full, stats_after))
        return all(c[1] for c in CHECKS)

    check("%s1 完整还原后 stats 非全 0" % prefix,
          any(isinstance(v, int) and v > 0 for v in stats_full.values()),
          "stats=%s" % stats_full)
    check("%s2 verify-only 之后 stats **未被覆盖成全 0**" % prefix,
          not (stats_after and all(v == 0 for v in stats_after.values()
                                   if isinstance(v, int))),
          "verify 前=%s，verify 后=%s" % (stats_full, stats_after))
    check("%s3 verify-only 之后 stats 与完整还原时一致" % prefix,
          stats_after == stats_full,
          "完整还原后=%s，verify 后=%s" % (stats_full, stats_after))
    return all(c[1] for c in CHECKS)


# ============================================================
# G 组：中和成功后 .restoring 备份必须被删除
# ============================================================
def group_g(mutate=None):
    """G 组：clean_zip 成功后不留 68MB 的 www.zip.restoring。"""
    build()

    script = SRC / 'cmd/restore_system.py'
    if mutate:
        script = _mutated_restore_script(mutate)
        if script is None:
            check("G 组变异器未生效（探针无效）", False)
            return False

    with zipfile.ZipFile(ZIP, 'a') as z:
        z.writestr('fnstyle-runtime.js', 'REAL_RUNTIME_' + 'x' * 100)
        z.writestr('fnstyle-login.js', 'REAL_LOGIN_' + 'x' * 100)

    r = run_restore('full', script=script)
    out = r.stdout.decode('utf-8', 'replace')
    tmp = RESTORE / 'www.zip.restoring'

    prefix = "G(变异)" if mutate else "G"
    if mutate:
        check("%s1 变异：.restoring 残留存在（缺陷存在）" %prefix,
              tmp.is_file(),
              "大小=%s" % (tmp.stat().st_size if tmp.is_file() else 'N/A'))
        return all(c[1] for c in CHECKS)

    check("%s1 中和成功后 .restoring 备份**已删除**" % prefix,
          not tmp.is_file(),
          "仍存在，大小=%s" % (tmp.stat().st_size if tmp.is_file() else 'N/A'))
    check("%s2 日志里有「已清理临时备份」记录" % prefix,
          '已清理临时备份' in out or '清理历史遗留的临时备份' in out)
    return all(c[1] for c in CHECKS)


# ============================================================
# 变异器：把四处修复改回旧写法
# ============================================================
def mut_fp(text):
    """回退 ①：指纹不可用时保留原有标签的判断。"""
    new = text
    # 删掉"保留原有标签"的两段 continue 逻辑
    new = new.replace(
        'if [ -z "$rt_ver" ]; then\n'
        '            # 已有带 ?v= 的标签 ⇒ 保持原样（指纹仍能破除缓存）\n'
        '            if grep -q "src=\\"\\./${runtime_src}?v=" "$tmp" 2>/dev/null; then\n'
        '                log_debug "rewrite_index_html: ${runtime_src} 指纹不可用，保留原有带 ?v= 标签"\n'
        '                continue\n'
        '            fi\n'
        '            # 已有裸标签 ⇒ 也保持原样，避免引入「无指纹裸标签」这种弱引用\n'
        '            if grep -q "src=\\"\\./${runtime_src}\\"" "$tmp" 2>/dev/null; then\n'
        '                log_debug "rewrite_index_html: ${runtime_src} 指纹不可用，保留原有裸标签"\n'
        '                continue\n'
        '            fi\n'
        '            log_debug "rewrite_index_html: ${runtime_src} 指纹不可用且无既有标签，注入裸标签"\n'
        '        fi\n', '')
    if new != text:
        return new
    # 源码格式若变了，退而求其次：把 continue 去掉
    new = re.sub(r'\n\s*if grep -q "src=\\"\\\./\$\{runtime_src\}\?v=" "\$tmp"[^\n]*\n'
                 r'\s*log_debug[^\n]*\n\s*continue\n', '\n', text)
    return new


def mut_tag(text):
    """回退 ②：ensure_index_html_tag 的带指纹标签幂等判断。"""
    return re.sub(
        r'\n\s*# 🔴 带指纹的标签也算「已存在」[^\n]*\n'
        r'\s*if re\.search\(r\'<script\[\^>\]\*src="\\\.\\/%s\(\\?\[\^"\]\*\)\?"\[^>\]\*></script>\'[^\n]*\n'
        r'\s*html\):\n'
        r'\s*return False, "已存在带指纹标签（幂等，不再插入裸标签）"\n',
        '\n', text)


def mut_stats(text):
    """回退 ③：write_status 不保留已有 stats。"""
    return text.replace(
        'if self.verify_only:\n', 'if False:\n')


def mut_restoring(text):
    """回退 ④：中和成功后不删 .restoring。"""
    return text.replace(
        '            try:\n'
        '                if tmp.is_file():\n'
        '                    tmp.unlink()\n'
        '                    self.log(\'已清理临时备份 %s\' % tmp.name)\n'
        '            except Exception:\n'
        '                pass\n', '')


MUTATORS = {
    'fp': mut_fp,
    'tag': mut_tag,
    'stats': mut_stats,
    'restoring': mut_restoring,
}


def main():
    print("=" * 78)
    print("探针：v1.2.48 指纹降级 / 标签重复 / 还原统计被覆盖 / .restoring 残留")
    print("=" * 78)

    # ---- D 组：指纹降级 ----
    print("\n--- D 组：指纹不可用时保留原有带 ?v= 标签 ---")
    d_ok = group_d()

    # ---- E 组：标签幂等 ----
    print("\n--- E 组：ensure_index_html_tag 对带指纹标签幂等 ---")
    e_ok = group_e()

    # ---- F 组：还原统计不被覆盖 ----
    print("\n--- F 组：--verify-only 不覆盖真实统计 ---")
    f_ok = group_f()

    # ---- G 组：.restoring 清理 ----
    print("\n--- G 组：中和成功后清理 .restoring ---")
    g_ok = group_g()

    # ---- 变异测试 ----
    print("\n--- 变异测试（把修复改回旧写法 ⇒ 对应断言必须失败）---")
    mut_results = {}
    for key, fn in MUTATORS.items():
        CHECKS.clear()
        mut_results[key] = True
        if key == 'fp':
            group_d(mutate=mut_fp)
        elif key == 'tag':
            group_e(mutate=mut_tag)
        elif key == 'stats':
            group_f(mutate=mut_stats)
        elif key == 'restoring':
            group_g(mutate=mut_restoring)
        ok = all(c[1] for c in CHECKS)
        mut_results[key] = ok
        print("  变异 %-12s %s" % (key, "✅ 抓到缺陷" if ok else "❌ 没抓到（探针无效）"))

    CHECKS.clear()
    check("变异测试：四处修复各自都能被抓到（防假绿）",
          all(mut_results.values()),
          str(mut_results))

    # ---- 整体 ----
    for name, ok in (('D', d_ok), ('E', e_ok), ('F', f_ok), ('G', g_ok)):
        check("%s 组整体" % name, ok)

    passed = sum(1 for c in CHECKS if c[1])
    total = len(CHECKS)
    print("\n" + "=" * 78)
    print("结果：%d / %d 通过" % (passed, total))
    print("=" * 78)
    return 0 if passed == total else 1


if __name__ == '__main__':
    sys.exit(main())
