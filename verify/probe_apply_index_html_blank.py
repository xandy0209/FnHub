#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：apply_index_html 在 nginx 重建空窗期失败（v1.2.47 根因修复）。

★ 老板 2026-12-13 实机反馈
--------------------------
「更新安装后，除了登录页被下发后，其他个性化配置都没有按配置下发。」

★ 根因（2026-12-13 实机取证，本探针逐条验证）
--------------------------------------------------
fnOS 的 ngx_http_trim_recover 用 inotify 监控 /usr/trim/www/，
任何文件被改动就：stop nginx → **从 www.zip 重建整个 www/** → start nginx。

实测（容器挂载宿主 www/，200ms 采样）：**重建期间整个 www/ 目录被清空**，
index.html / fnhub-runtime.js / fnhub-login.js 全部消失约 **3 秒**。

apply_to_system 的执行顺序：
    第 0 步 apply_style_overrides  写 zip → 触发重建（空窗开始）
    第 1 步 stage_zip_resources    写 zip → 触发重建
    第 2 步 apply_index_html       ← ⚠️ 正好撞在空窗里

旧代码：
    apply_index_html() {
        local src_html="${SYS_WWW}/index.html"
        [ -f "$src_html" ] || return 2      # ← 空窗期直接失败
        ...
    }

⇒ index.html 从未被注入 <script src="./fnhub-runtime.js"> ⇒
  **桌面端个性化（壁纸/音效/图标/任务栏）全部不生效**；
  而登录页走**独立脚本** fnhub-login.js（由 apply_style_overrides 单独部署）
  ⇒ 登录页正常 ⇒ 完全吻合老板「除了登录页，其他都没有」的现象。

⚠️ 更糟的是它**静默失败**：`if apply_index_html; then ... fi` 没有 else，
  既不记日志也不计入 failed ⇒ 下发日志报「生效 10 / 失败 0」**假绿**
  （手动 apply 报「生效 11」，差的正好是 index.html 这一项）。

★ 探针做法（断言行为，不查源码字符串）
--------------------------------------
复用 verify/probe_post_upgrade_apply.py 的沙箱模式：

  A 组（模拟升级后）：把 www/index.html 删掉（模拟重建空窗），
      然后跑 apply ⇒ 断言：
        A1 index.html 最终**重新出现**（等到了重建完成）
        A2 index.html 里**有** fnhub-runtime.js 的 <script> 标签
        A3 index.html 里**有** fnhub-login.js 的 <script> 标签
        A4 下发计数里 index.html 这一项**算成功**（不是被静默吞掉）
  B 组（对照组）：www/index.html 存在 ⇒ 断言同样成功
  C 组（变异测试）：把沙箱里的修复代码**改回旧写法** ⇒ 断言 A 组断言**必须失败**
      （防假绿：证明探针真的能抓到这个缺陷）

★ 为什么必须有 C 组
------------------
探针铁律：断言查行为/产物，不查源码字符串；**必须做变异测试防假绿**。
若不验证「改回旧代码就失败」，无法排除「探针其实测不出这个缺陷」。
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

SRC = Path('/Volumes/SSD-Data/trae/FnOsApp')
S = Path('/tmp/fnhub_blank_probe')
UI = S / 'var/apps/fnhub/target/ui'
WWW = S / 'www'
RESTORE = S / '.restore'
TOW = RESTORE / 'tow'
ZIP = RESTORE / 'www.zip'
SHARE = S / 'appshare/fnhub/deskdata'
BIN = S / 'bin'

SEED_IMAGES = ('loginBackground.png', 'loginLogo.png', 'deviceLogo.png',
               'webFavicon.png', 'desktopWallpaper.jpg')

CHECKS = []


def _safe_rmtree(path, ignore_errors=True):
    try:
        shutil.rmtree(path, ignore_errors=ignore_errors)
    except BaseException:
        pass


def check(item, ok, detail="", invert=False):
    """记一条断言。

    invert=True ⇒ 语义反转：**期望该缺陷存在**时才算通过。
    用于变异组：旧代码下断言必须「失败」，才说明探针真的抓得住这个缺陷。
    """
    raw = bool(ok)
    real = (not raw) if invert else raw
    CHECKS.append((item, real, detail))
    print("  %s %-56s %s" % ("✅" if real else "❌", item, detail))
    return real


def build(mutate_to_old=False):
    """搭沙箱。

    mutate_to_old=True ⇒ 把 index.cgi 的 apply_index_html **改回旧写法**
    （删掉等待重建的 while 循环），用于变异测试。
    """
    if S.exists():
        _safe_rmtree(S)
    for d in (UI.parent, WWW / 'assets', RESTORE, TOW, SHARE / 'fnhub',
              SHARE / 'upload', SHARE / 'lib',
              S / 'appshare/fndesk/deskdata', BIN,
              S / 'var/apps/fnhub/shares'):
        d.mkdir(parents=True, exist_ok=True)

    shutil.copytree(SRC / 'app/ui', UI, dirs_exist_ok=True)

    repl = [
        ('/var/apps/fnhub/target', str(S / 'var/apps/fnhub/target')),
        ('/vol1/@appshare/fnhub/deskdata', str(SHARE)),
        ('/vol1/@appshare/fndesk/deskdata', str(S / 'appshare/fndesk/deskdata')),
        ('/usr/trim/share/.restore', str(RESTORE)),
        ('/usr/trim/www', str(WWW)),
        ('APP_ROOT="/var/apps/${APP_NAME}/target"',
         'APP_ROOT="%s/var/apps/fnhub/target"' % S),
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
                      'if [ "${FNHUB_SANDBOX:-0}" != "1" ] && ! is_root; then')
        if mutate_to_old:
            t = mutate_old_code(t)
        if t != orig:
            p.write_text(t, encoding='utf-8')

    (BIN / 'md5sum').write_text(
        '#!/bin/sh\nfor f in "$@"; do md5 -q "$f" | tr -d "\\n"; printf "  %s\\n" "$f"; done\n')
    (BIN / 'md5sum').chmod(0o755)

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

    shutil.copyfile(SRC / 'app/seed/fnhub.json', SHARE / 'fnhub.json')
    for n in SEED_IMAGES:
        shutil.copyfile(SRC / 'app/seed/fnhub' / n, SHARE / 'fnhub' / n)


def mutate_old_code(text):
    """把代码还原成「v1.2.47 之前」的形态（用于变异测试）。

    ★ v1.2.65 起「旧写法」有两层含义，变异必须**两层都还原**，否则测了个寂寞：
      ① 落盘策略回到老路径   ⇒ FNHUB_APPLY_WWW_BATCH 默认 0（逐步即写 www/）
      ② 那段等待重建的 while 删掉 ⇒ 空窗期直接 return 2（v1.2.47 修的那个缺陷）

    🔴 为什么①也必须还原：
       新代码把这段 while 放进了 `else`（WWW_DEFER=0）分支里。
       若只删 while 而不改开关，默认仍走批量落盘分支 ⇒ 变异代码压根不执行
       ⇒ 变异组「通过」⇒ C0 判红（这正是改语义后探针失效的典型形态）。
    """
    # ① 落盘开关默认值改回「关闭」
    text = text.replace('WWW_DEFER="${FNHUB_APPLY_WWW_BATCH:-1}"',
                        'WWW_DEFER="${FNHUB_APPLY_WWW_BATCH:-0}"', 1)

    # ② 删掉「等重建空窗期」的 while 循环（注意：v1.2.65 起它在 else 里，缩进 8 空格）
    m = re.search(
        r'\n( +)# ---- ① 等 nginx 重建空窗期结束.*?\n'
        r'( +)local waited=0\n'
        r'( +)while \[ ! -f "\$src_html" \]; do\n'
        r'.*?\n'
        r'( +)\[ "\$waited" -gt 0 \] && log_debug "apply_index_html: 等待 nginx 重建完成（\$\{waited\}s）"\n',
        text, re.S)
    if not m:
        return text
    indent = m.group(1)
    return text[:m.start()] + '\n' + indent + '[ -f "$src_html" ] || return 2\n' + text[m.end():]


def make_env():
    env = os.environ.copy()
    env.update({
        'PATH': str(BIN) + os.pathsep + env['PATH'],
        'FNHUB_SANDBOX': '1',
        'FNHUB_INTERNAL': '1',
        'FNHUB_APPLY_INTERNAL': '1',
        'REQUEST_URI': '/api/apply',
        'PATH_INFO': '/api/apply',
        'REQUEST_METHOD': 'POST',
        'QUERY_STRING': '',
        'CONTENT_LENGTH': '0',
        'SCRIPT_NAME': '/index.cgi',
        'FNHUB_DATA_DIR': str(SHARE),
    })
    return env


def run_apply():
    """跑一次内部模式 apply，返回 (输出文本, 退出码)。"""
    env = make_env()
    p = subprocess.run(['bash', str(UI / 'index.cgi')],
                       env=env, capture_output=True, timeout=180)
    return p.stdout.decode('utf-8', 'replace') + p.stderr.decode('utf-8', 'replace'), p.returncode


def restore_www_from_zip():
    """模拟 nginx 从 www.zip 重建 www/（还原源 → 生效目录）。"""
    if not ZIP.is_file():
        return
    with zipfile.ZipFile(ZIP) as z:
        for name in z.namelist():
            if name.endswith('/'):
                continue
            dst = WWW / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                dst.write_bytes(z.read(name))
            except Exception:
                pass


class RebuildSimulator:
    """模拟 fnOS 内置 ngx_http_trim_recover 模块。

    真实机制（实机取证）：inotify 监控 /usr/trim/www/，
    任何文件被改动 ⇒ stop nginx → **清空整个 www/** → 从 www.zip 重建 → start nginx。

    ⚠️ 关键：监控的是 **www/ 目录**，不是 www.zip。
       ⇒ 写 zip **不触发**重建；写 www/ **才触发**。
       ⇒ 所以升级下发时是「第 0 步 apply_style_overrides 写 www/ 触发重建」，
         第 2 步 apply_index_html 读 www/index.html 正好撞在空窗里。

    沙箱里没有 nginx，必须自己模拟，否则探针环境失真
    （上一轮 A 组全红就是这个原因：修复代码等 30 秒也等不到重建）。
    """

    def __init__(self, blank_sec=2.0, poll=0.15, debounce=0.8):
        self.blank_sec = blank_sec
        self.poll = poll
        self.debounce = debounce
        self.count = 0
        self._stop = False
        self._busy = False
        self._last = None
        self._changed_at = 0.0
        self._thread = None

    # ---- www/ 的**内容**指纹（用内容而非 mtime，避免「还原同内容→再次触发」死循环）----
    def _sig(self):
        items = []
        try:
            for p in sorted(WWW.rglob('*')):
                if not p.is_file():
                    continue
                try:
                    data = p.read_bytes()
                except OSError:
                    continue
                items.append((str(p.relative_to(WWW)), len(data),
                              hashlib.md5(data).hexdigest()))
        except OSError:
            pass
        return tuple(items)

    def _blank(self):
        """模拟 stop nginx → **www/ 整个目录被清空/移除**。

        取最严苛形态：连 www/ 目录本身一起删掉，**且在重建完成前不重建目录**。

        🔴 v1.2.65：这里原来删完立刻 mkdir 回来，等于「空窗期目录一直在」——
           于是新老代码里所有 `while [ ! -d "$SYS_WWW" ]` 都不必等待，
           失真到「一次 apply 只触发 1 次重建」两边都成立，
           直接把这个判据废掉了。真实 fnOS 上目录是**真的不在**的
           （实机日志：`运行时脚本写入 www/ 失败：目录持续不存在`）。
        """
        try:
            _safe_rmtree(WWW)
        except BaseException:
            pass

    def _run(self):
        while not self._stop:
            time.sleep(self.poll)
            if self._busy:
                continue
            sig = self._sig()
            if sig == self._last:
                continue
            # www/ 内容变了 ⇒ 可能是一次写触发重建。
            # 用防抖把连续多次写合并成一次重建（真实 nginx stop/start 也有合并效应）。
            now = time.time()
            if now - self._changed_at < self.debounce:
                continue
            self._changed_at = now
            self._last = sig
            self._busy = True
            self.count += 1
            try:
                self._blank()
                time.sleep(self.blank_sec)
                restore_www_from_zip()
            finally:
                self._busy = False
                self._last = self._sig()

    def start(self):
        self._last = self._sig()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop = True
        if self._thread:
            self._thread.join(timeout=10)

    def wait_idle(self, timeout=40):
        """等到「没有重建在进行且内容稳定」为止（模拟器静默期）。"""
        deadline = time.time() + timeout
        stable = 0
        while time.time() < deadline:
            if not self._busy and self._sig() == self._last:
                stable += 1
                if stable >= 4:
                    return True
            else:
                stable = 0
            time.sleep(self.poll)
        return False


def group_a(mutate_to_old):
    """A 组：模拟升级后 —— www/index.html 处于 nginx 重建空窗期。"""
    print("\n=== A 组：%s ===" % (
        "变异测试（修复代码被改回旧写法）" if mutate_to_old
        else "修复后的代码（等待重建空窗期）"))
    build(mutate_to_old=mutate_to_old)

    # 启动 nginx 重建模拟器（在 apply 之前就位，才能吃到第 0 步的写 www/）
    sim = RebuildSimulator(blank_sec=2.0).start()
    try:
        # 模拟「nginx 正在重建」：把 www/ 整个清空（index.html 消失）
        for p in list(WWW.iterdir()):
            if p.is_dir():
                _safe_rmtree(p)
            else:
                try:
                    p.unlink()
                except OSError:
                    pass
        (WWW / 'assets').mkdir(parents=True, exist_ok=True)
        (WWW / 'assets' / 'index-D1auxRov.js').write_text(
            'var R3=e=>{let t="host - brand";e?document.title=`Stone`s Wish`:document.title=t};',
            encoding='utf-8')

        # ★ 计数归零：上面清空 www/ 的动作会被模拟器当成一次变化，
        #   不归零会给「一次 apply 触发几次重建」这个判据白送 1 次。
        sim.count = 0

        _t0 = time.time()
        out, rc = run_apply()
        _elapsed = time.time() - _t0

        # apply 跑完后，等模拟器完成剩余重建（还原 www/）
        sim.wait_idle(timeout=40)
    finally:
        sim.stop()

    idx = WWW / 'index.html'
    exists = idx.is_file()
    html = idx.read_text(encoding='utf-8', errors='replace') if exists else ''
    has_rt = 'fnhub-runtime.js' in html
    has_lg = 'fnhub-login.js' in html

    # 下发计数里必须有 index.html 这一项为「成功」
    ok_html_line = bool(re.search(r'✓\s*index\.html', out))
    # 失败计数必须不含 index.html
    not_failed = not re.search(r'✗\s*index\.html', out)

    prefix = "A(变异)" if mutate_to_old else "A"

    # ------------------------------------------------------------------
    # ★★★ v1.2.65 方案 B 的核心判据：整条 apply 只允许触发**一次**重建
    #
    # 这是行为量测，不是查日志文字：模拟器每检测到一次「www/ 内容非预期变化」
    # 就记一次重建（内部有 debounce，与真实 nginx stop/start 的合并效应一致）。
    #   · 批量落盘（新）⇒ 全流程只在 www_flush 里写一次 www/ ⇒ 计数应为 1
    #   · 逐函数即写（旧）⇒ style / 资源 / index.html / runtime 各写一次，
    #     且每步之间还要等 3s 重建完成 ⇒ 计数必然 ≥ 2
    # 🔴 计数必须在 apply **开始前**归零：setup 阶段清空 www/ 本身也会被
    #    模拟器当成一次变化，不归零会白送一个 1。
    # ------------------------------------------------------------------
    check("%s6 整条 apply 触发的 nginx 重建次数 ≤ 1（%d 次，耗时 %.1fs）" % (prefix, sim.count, _elapsed),
          sim.count <= 1,
          "" if sim.count <= 1 else "重建 %d 次 ⇒ www/ 落盘没有合并" % sim.count,
          invert=mutate_to_old)
    print("     （诊断：重建 %d 次，apply 墙钟 %.1fs）" % (sim.count, _elapsed))

    # ⚠️ 变异组：旧代码下这些缺陷**应当存在** ⇒ 断言语义反转。
    #   正常组：期望缺陷**不存在** ⇒ 断言语义正向。
    if mutate_to_old:
        # 旧代码的失败后果：index.html 最终会被 nginx 从 zip 还原回来，
        # 但**内容是 zip 里的原始版本**（没被 rewrite_index_html 改写过）。
        # ⇒ 断言 www/index.html 与 www.zip 内 index.html 内容完全一致。
        zip_idx = ''
        if ZIP.is_file():
            try:
                with zipfile.ZipFile(ZIP) as z:
                    zip_idx = z.read('index.html').decode('utf-8', 'replace')
            except Exception:
                pass
        check("A(变异)1 www/index.html 仍是 zip 原始内容（未被改写 ⇒ 等于空窗期直接失败）",
              exists and html == zip_idx,
              "" if (exists and html == zip_idx) else "内容与 zip 不一致")
    else:
        check("A1 www/index.html 重新出现（等到了 nginx 重建完成）",
              exists, "" if exists else "文件仍不存在")
    check("%s2 index.html 含 fnhub-runtime.js 的 <script> 标签" % prefix,
          has_rt, "" if has_rt else "标签缺失 ⇒ 桌面端个性化不会生效", invert=mutate_to_old)
    check("%s3 index.html 含 fnhub-login.js 的 <script> 标签" % prefix,
          has_lg, "" if has_lg else "标签缺失", invert=mutate_to_old)
    check("%s4 下发明细里 index.html 记为 ✓（未被静默吞掉）" % prefix,
          ok_html_line, "" if ok_html_line else "下发明细无 index.html 成功项", invert=mutate_to_old)
    check("%s5 index.html 未被记为 ✗" % prefix, not_failed, "", invert=mutate_to_old)

    # 返回给调用方判断「变异组必须失败」
    return exists and has_rt and has_lg and ok_html_line and not_failed


def group_b():
    """B 组：对照组 —— www/index.html 正常存在。"""
    print("\n=== B 组：对照组（index.html 正常存在）===")
    build(mutate_to_old=False)
    out, rc = run_apply()

    idx = WWW / 'index.html'
    exists = idx.is_file()
    html = idx.read_text(encoding='utf-8', errors='replace') if exists else ''
    has_rt = 'fnhub-runtime.js' in html
    has_lg = 'fnhub-login.js' in html
    ok_html_line = bool(re.search(r'✓\s*index\.html', out))

    check("B1 www/index.html 存在", exists)
    check("B2 index.html 含 fnhub-runtime.js 标签", has_rt)
    check("B3 index.html 含 fnhub-login.js 标签", has_lg)
    check("B4 下发明细里 index.html 记为 ✓", ok_html_line)

    # 三处同改：zip 里的 index.html 也必须有 runtime.js 标签
    zipped = ''
    if ZIP.is_file():
        try:
            with zipfile.ZipFile(ZIP) as z:
                zipped = z.read('index.html').decode('utf-8', 'replace')
        except Exception as e:
            print("   （读 zip 失败: %r）" % e)
    check("B5 www.zip 里的 index.html 也含 runtime.js 标签（还原源同改）",
          'fnhub-runtime.js' in zipped)

    # zip 里的 fnhub-runtime.js 必须是真内容，不是 NOOP 占位符
    rt = ''
    if ZIP.is_file():
        try:
            with zipfile.ZipFile(ZIP) as z:
                rt = z.read('fnhub-runtime.js').decode('utf-8', 'replace')
        except Exception:
            pass
    check("B6 www.zip 里的 fnhub-runtime.js 不是 NOOP 占位符",
          'fnhub-runtime.js' in rt and '__FNSTYLE_RESTORED_NOOP__' not in rt)

    return exists and has_rt and has_lg and ok_html_line


def main():
    print("=" * 74)
    print("专项探针：apply_index_html 在 nginx 重建空窗期失败（v1.2.47）")
    print("=" * 74)

    # ---- 先跑变异组（改回旧写法）----
    a_mutated_ok = group_a(mutate_to_old=True)
    check("C0 变异测试：修复代码改回旧写法后，A 组断言应当失败（防假绿）",
          a_mutated_ok is False,
          "变异组竟然通过了 ⇒ 探针抓不到该缺陷" if a_mutated_ok else "变异组如预期失败")

    # ---- 再跑正常组 ----
    a_ok = group_a(mutate_to_old=False)
    check("A 组整体（修复后应全部通过）", a_ok)

    b_ok = group_b()
    check("B 组整体（对照组应全部通过）", b_ok)

    npass = sum(1 for _, ok, _ in CHECKS if ok)
    total = len(CHECKS)
    print("\n" + "=" * 74)
    print("结果：%d / %d 通过" % (npass, total))
    if npass != total:
        print("\n未通过项：")
        for item, ok, detail in CHECKS:
            if not ok:
                print("  ❌ %s  %s" % (item, detail))
    print("=" * 74)
    return 0 if npass == total else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as e:
        print("探针异常终止: %r" % e)
        sys.exit(2)
