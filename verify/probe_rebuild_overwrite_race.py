#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：nginx 重建用**旧快照覆盖 www/** 的异步竞态（v1.2.49）。

★ 这是「升级后除了登录页外个性化全废」的**真正机制**
------------------------------------------------------
v1.2.47 修的是「apply_index_html 撞在 nginx 重建空窗期直接失败」，
但实机第二轮复现（2026-12-13 18:33）证明**还有一层更深的竞态**：

  fnOS 的 ngx_http_trim_recover 用 inotify 监控 /usr/trim/www/：
      任何文件被改动 ⇒ stop nginx ⇒ **从 www.zip 重建整个 www/** ⇒ start nginx

  ★ 重建是**异步且慢**的：实测 200ms 高频采样，**从触发到落地要 13 秒以上**
    （69MB 的 zip + 1404 个加密条目要逐个解压；注释里写的"约 2 秒"是错的）。

  ★ 致命之处：重建用的是「**触发那一刻**的 zip 快照」，不是重建结束时的 zip。
    实测时序：
      T+0s   apply_style_overrides 写 www/  ⇒ 触发**重建 R1**（快照 = 旧 zip）
      T+1s   apply_index_html      写 zip+tow+www  ⇒ 触发**重建 R2**（快照 = 新 zip）
      T+3s   deploy_runtime        写 zip+tow+www  ⇒ 触发**重建 R3**（快照 = 新 zip）
      T+13s  R1 解压完成 ⇒ **用 T+0s 的旧快照覆盖整个 www/**
             ⇒ T+1s / T+3s 写进去的正确内容被覆盖成旧值！

  实测症状（2026-12-13 18:33 完整实机升级）：
      post_upgrade.log 报「生效 11 / 跳过 0 / 失败 0」  ← **假绿**
      www/fnhub-runtime.js = 727 字节（NOOP 占位符）
      www/index.html         = 4817 字节（只有裸 login 标签、无指纹）
      而 tow/ 与 www.zip 内**完全正确**（46047 / 4955 双指纹标签）
    ⇒ zip 是对的、tow 是对的，**只有 www/ 被覆盖了**。

  为什么只有登录页还正常？
    fnhub-login.js 由 apply_style_overrides 单独部署，
    它的 20649 字节真内容**恰好 R1 的旧快照里也有**；
    而 fnhub-runtime.js 的 46047 字节真内容**只有最新 zip 里才有**
    （R1 的旧快照里它是 727 的 NOOP）⇒ 桌面端个性化全废。

★ 旧代码为什么没兜住
------------------
  · apply_worker.sh 的收尾复查只遍历 $LIST（**图片资源**），
    **完全没查 runtime.js / login.js / index.html**；
  · 而且它固定 `sleep 4` 就开始查 —— 而重建要 13 秒 ⇒ 查的是半成品；
  · 升级自动下发路径（post_upgrade.sh）**根本不走 apply_worker.sh**，
    结尾只有一句 `sleep 3; log "已触发并完成复查"` —— **没有任何实际校验**。

★ 本探针怎么做
--------------
模拟一个**带快照语义的异步重建器**：
  · 触发重建时**先快照**当时的 zip 内容；
  · 延迟 blank_sec + extract_sec 之后，用**那份快照**覆盖 www/；
  · ⇒ 忠实还原「R1 用旧快照覆盖我们写的新内容」这个竞态。

断言：
  R1 www/ 三件套最终必须与 www.zip 一致（不能被旧快照覆盖）
  R2 runtime.js 必须是真内容（46047 级），不是 NOOP（727）
  R3 index.html 必须保留带指纹的 runtime 标签
  R4 三件套不一致时**必须报失败**（不再假绿）
  S 组（变异测试）：把「三件套复查」改回旧写法 ⇒ R1~R4 必须失败
"""
import hashlib
import json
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
S = Path('/tmp/fnhub_race_probe')
UI = S / 'var/apps/fnhub/target/ui'
WWW = S / 'www'
RESTORE = S / '.restore'
TOW = RESTORE / 'tow'
ZIP = RESTORE / 'www.zip'
SHARE = S / 'appshare/fnhub/deskdata'
BIN = S / 'bin'
GUARD = RESTORE / 'fnhub-guard'

SEED_IMAGES = ('loginBackground.png', 'loginLogo.png', 'deviceLogo.png',
               'webFavicon.png', 'desktopWallpaper.jpg')

# 卸载还原态的 NOOP 占位符（与 cmd/restore_system.py 的 STUB_JS 同义）
NOOP_JS = (b'/*! __FNSTYLE_RESTORED_NOOP__ */\n'
           b'(function(){try{["fnstyle_wallpaper","fnstyle-login-bg"].forEach('
           b'function(i){var e=document.getElementById(i);if(e)e.remove()});'
           b'Array.prototype.forEach.call(document.querySelectorAll('
           b'\'style[id^="fnhub"]\'),function(e){e.remove()})}catch(e){}})();\n')

CHECKS = []


def _safe_rmtree(path):
    try:
        shutil.rmtree(path, ignore_errors=True)
    except BaseException:
        pass


def check(item, ok, detail="", invert=False):
    raw = bool(ok)
    real = (not raw) if invert else raw
    CHECKS.append((item, real, detail))
    print("  %s %-58s %s" % ("✅" if real else "❌", item, detail))
    return real


# ============================================================
# 沙箱
# ============================================================
def build(mutate=None):
    if S.exists():
        _safe_rmtree(S)
    for d in (UI.parent, WWW / 'assets', RESTORE, TOW, GUARD,
              SHARE / 'fnhub', SHARE / 'upload', SHARE / 'lib',
              S / 'appshare/fndesk/deskdata', BIN):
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
        # ⚠️ resolve_share_root() 的兜底路径也必须改，
        #    否则 SHARE_ROOT 会落到真实的 /vol1/@appshare/fnhub
        #    ⇒ DATA_DIR/debug.log 写到沙箱外 ⇒ 探针看不到复查日志。
        ('/vol1/@appshare/${APP_NAME}', str(S / 'appshare/fnhub')),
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
        if mutate:
            t = mutate(t)
        if t != orig:
            p.write_text(t, encoding='utf-8')

    (BIN / 'md5sum').write_text(
        '#!/bin/sh\nfor f in "$@"; do md5 -q "$f" | tr -d "\\n"; '
        'printf "  %s\\n" "$f"; done\n')
    (BIN / 'md5sum').chmod(0o755)

    # 原生 index.html（无 fnhub 标签）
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
        'var R3=e=>{let t="host - brand";e?document.title=`S`:document.title=t};',
        encoding='utf-8')

    with zipfile.ZipFile(ZIP, 'w') as z:
        z.write(WWW / 'index.html', 'index.html')
        z.write(WWW / 'assets/index-D1auxRov.js', 'assets/index-D1auxRov.js')
        # 🔴🔴🔴 关键：初始 zip 里必须带**NOOP 占位符**版的三件套，
        #    这正是「卸载还原态」的真实 www.zip（restore_system.clean_zip 会把
        #    fnhub-runtime.js / fnhub-login.js 写成 727 字节的 NOOP）。
        #    ⇒ 重建快照里才有 runtime.js（NOOP 727 字节），
        #    覆盖后 www/runtime.js 才会变成 727 ⇒ 与实机症状完全一致。
        z.writestr('fnhub-runtime.js', NOOP_JS)
        z.writestr('fnhub-login.js', NOOP_JS)
    shutil.copytree(WWW, TOW, dirs_exist_ok=True)

    shutil.copyfile(SRC / 'app/seed/fnhub.json', SHARE / 'fnhub.json')
    for n in SEED_IMAGES:
        shutil.copyfile(SRC / 'app/seed/fnhub' / n, SHARE / 'fnhub' / n)


# ============================================================
# 异步重建模拟器（**带快照语义** —— 这是本探针的关键）
# ============================================================
class AsyncRebuildSimulator:
    """模拟 ngx_http_trim_recover 的**异步 + 快照**语义。

    真实行为（实机 200ms 采样得出）：
      · 触发时**立刻快照**当前 zip 的内容；
      · 之后异步执行：清空 www/ → 等 extract_sec → 用**那份快照**写回 www/。

    ⇒ 关键效果：触发重建 R1 后再写入 www/ 的新内容，会在 R1 落地时被旧快照覆盖。
    这正是实机 18:33 那轮复现到的现象。
    """

    def __init__(self, blank_sec=1.0, extract_sec=13.0, poll=0.01, debounce=0.3):
        self.blank_sec = blank_sec
        self.extract_sec = extract_sec
        self.poll = poll
        self.debounce = debounce
        self.count = 0
        self._stop = False
        self._busy = False
        self._last = None
        self._changed_at = 0.0
        self._armed = False
        self._dirty_during_build = False
        self._landed_sig = None
        self._thread = None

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

    def _snapshot(self):
        """快照当前 zip 里三件套的内容（= 触发重建那一刻的还原源快照）。"""
        snap = {}
        try:
            with zipfile.ZipFile(str(ZIP), 'r') as z:
                names = set(z.namelist())
                for rel in ('fnhub-runtime.js', 'fnhub-login.js', 'index.html'):
                    if rel in names:
                        snap[rel] = z.read(rel)
        except Exception:
            pass
        return snap

    def _blank(self):
        try:
            _safe_rmtree(WWW)
        except BaseException:
            pass
        try:
            WWW.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def _restore(self, snap):
        """用**快照**重建 www/。

        ⚠️ 实机语义：重建是「清空整个 www/ → 从 zip 解压全部条目」，
           ⇒ **快照里没有的文件会被删掉**（这正是 runtime.js 变回 727 的原因）。
        """
        # 先删掉快照里没有的文件（模拟"清空后只解压快照内容"）
        try:
            for p in list(WWW.rglob('*')):
                if not p.is_file():
                    continue
                rel = str(p.relative_to(WWW))
                if rel not in snap:
                    try:
                        p.unlink()
                    except OSError:
                        pass
        except OSError:
            pass
        for rel, data in snap.items():
            dst = WWW / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                dst.write_bytes(data)
            except OSError:
                pass

    def _run(self):
        while not self._stop:
            time.sleep(self.poll)
            if self._busy:
                # 🔴 重建进行中 ⇒ 只记「有事件发生」，**不排队**新的重建。
                #   实机语义：fnOS 的 inotify 事件在重建期间被**合并**，
                #   ⇒ 整个 apply 期间只触发一次重建，
                #      快照取**第一次触发那一刻**的 zip。
                try:
                    if self._sig() != self._landed_sig:
                        self._dirty_during_build = True
                except BaseException:
                    pass
                continue
            try:
                sig = self._sig()
            except BaseException:
                continue
            if sig == self._last:
                continue
            if self._dirty_during_build:
                # 🔴 上一次重建期间发生过事件 ⇒ 该事件**被合并进那一次重建**
                #   ⇒ **不再触发**新重建（实机：整个 apply 只重建一次）。
                #   这正是竞态能最终留下痕迹的关键：
                #   新内容被合并掉 ⇒ 最终 www/ = 第一次快照（旧）的状态。
                self._dirty_during_build = False
                self._last = sig
                continue
            self._last = sig
            self._changed_at = time.time()
            self._fire(sig)

    def _fire(self, sig):
        snap = self._snapshot()
        self._busy = True
        self.count += 1
        try:
            self._blank()
            time.sleep(self.blank_sec)
            time.sleep(self.extract_sec)
            self._restore(snap)
        except BaseException:
            pass
        finally:
            self._busy = False
            self._changed_at = time.time()
            try:
                self._last = self._sig()
            except BaseException:
                pass
            self._landed_sig = self._last

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True
        if self._thread:
            self._thread.join(timeout=5)

    def wait_idle(self, timeout=60):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self._busy:
                return True
            time.sleep(0.2)
        return False


# ============================================================
# 跑一次 apply（内部模式）
# ============================================================
def run_apply():
    env = dict(os.environ)
    env['PATH'] = '%s:%s' % (BIN, env.get('PATH', ''))
    env.update({
        'FNHUB_INTERNAL': '1',
        'FNHUB_APPLY_INTERNAL': '1',
        'FNHUB_SANDBOX': '1',
        'REQUEST_URI': '/api/apply',
        'PATH_INFO': '/api/apply',
        'REQUEST_METHOD': 'POST',
        'QUERY_STRING': '',
        'CONTENT_LENGTH': '0',
        'FNHUB_DATA_DIR': str(SHARE),
        'FNHUB_UI_DIR': str(UI),
        'TRIM_DATA_SHARE_PATHS': str(S / 'appshare/fnhub'),
        'SCRIPT_NAME': '/index.cgi',
    })
    r = subprocess.run(['bash', str(UI / 'index.cgi')],
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return r


def zip_read(rel):
    try:
        with zipfile.ZipFile(str(ZIP), 'r') as z:
            return z.read(rel)
    except Exception:
        return None


def group_r(mutate=None):
    """R 组：异步重建覆盖 www/ 后，三件套必须仍与 zip 一致。"""
    build(mutate=mutate)

    sim = AsyncRebuildSimulator(blank_sec=1.0, extract_sec=13.0)
    sim.start()
    try:
        r = run_apply()
        out = r.stdout.decode('utf-8', 'replace') + r.stderr.decode('utf-8', 'replace')
        # 等所有重建落地
        sim.wait_idle(60)
        time.sleep(2)
        sim.wait_idle(60)
    finally:
        sim.stop()

    prefix = "R(变异)" if mutate else "R"

    rt = WWW / 'fnhub-runtime.js'
    lg = WWW / 'fnhub-login.js'
    idx = WWW / 'index.html'
    z_rt = zip_read('fnhub-runtime.js')
    z_lg = zip_read('fnhub-login.js')
    z_idx = zip_read('index.html')

    if mutate:
        # 变异组：期望"被旧快照覆盖"这个缺陷出现
        rt_ok = rt.is_file() and z_rt is not None and rt.read_bytes() == z_rt
        check("%s1 变异：www/runtime.js 与 zip 不一致（缺陷存在）" % prefix,
              not rt_ok,
              "www=%s zip=%s" % (rt.stat().st_size if rt.is_file() else 'N/A',
                                len(z_rt) if z_rt else 'N/A'))
        # 至少三件套之一必须被覆盖 ⇒ 竞态真的发生了
        lg_ok = lg.is_file() and z_lg is not None and lg.read_bytes() == z_lg
        idx_ok = idx.is_file() and z_idx is not None and idx.read_bytes() == z_idx
        check("%s2 变异：至少一个三件套被旧快照覆盖（竞态确实发生）" % prefix,
              (not rt_ok) or (not lg_ok) or (not idx_ok),
              "rt=%s lg=%s idx=%s" % (rt_ok, lg_ok, idx_ok))
        # 缺陷存在时**仍报成功** ⇒ 假绿
        res = [l for l in out.splitlines() if 'FNHUB_APPLY_RESULT' in l]
        res = res[-1] if res else ''
        check("%s3 变异：仍报「失败 0」（假绿）" % prefix,
              '失败 0' in res, res)
        # 缺陷存在时**没有**三件套复查日志
        dbg = SHARE / 'debug.log'
        dbgtxt = dbg.read_text(encoding='utf-8') if dbg.is_file() else ''
        check("%s4 变异：debug.log 里没有「三件套复查」记录" % prefix,
              '三件套复查' not in dbgtxt,
              [l for l in dbgtxt.splitlines() if '三件套' in l][-3:])
        return all(c[1] for c in CHECKS)

    # 正常组
    check("%s1 www/runtime.js 与 www.zip 一致（未被旧快照覆盖）" % prefix,
          rt.is_file() and z_rt is not None and rt.read_bytes() == z_rt,
          "www=%s zip=%s" % (rt.stat().st_size if rt.is_file() else 'N/A',
                             len(z_rt) if z_rt else 'N/A'))
    check("%s2 www/login.js 与 www.zip 一致" % prefix,
          lg.is_file() and z_lg is not None and lg.read_bytes() == z_lg,
          "www=%s zip=%s" % (lg.stat().st_size if lg.is_file() else 'N/A',
                             len(z_lg) if z_lg else 'N/A'))
    check("%s3 www/index.html 与 www.zip 一致" % prefix,
          idx.is_file() and z_idx is not None and idx.read_bytes() == z_idx,
          "www=%s zip=%s" % (idx.stat().st_size if idx.is_file() else 'N/A',
                             len(z_idx) if z_idx else 'N/A'))

    rt_sz = rt.stat().st_size if rt.is_file() else 0
    check("%s4 runtime.js 是真内容而非 NOOP 占位符（> 1000 字节）" % prefix,
          rt_sz > 1000, "www=%s 字节" % rt_sz)

    html = idx.read_text(encoding='utf-8') if idx.is_file() else ''
    # ★ v1.2.64 修正过期断言：v1.2.53 改名后注入名已是 fnhub-runtime.js，
    #   这里却还在找 fnstyle-runtime.js ⇒ 恒红（R5 长期假红，会掩盖真问题）。
    #   现在与实现同源（index.cgi 的 `for runtime_src in fnhub-runtime.js …`），
    #   并且指纹要求**32 位 md5 形态**——旧写法 `[0-9a-f]+` 连 `?v=a` 都放过，
    #   而实现是 `md5sum fnhub-runtime.js` 取全 32 位，写成 `+` 等于没约束。
    has_fp = re.search(r'src="\./fnhub-runtime\.js\?v=[0-9a-f]{32}"', html)
    check("%s5 index.html 保留带 32 位 md5 指纹的 runtime 标签" % prefix,
          bool(has_fp), re.findall(r'src="\./fnhub[^"]*"', html))

    # ★ 补一条防倒退（规则 115）：改名后**旧名标签必须已被剥离**，
    #   否则新旧两份同时注入 ⇒ 事件重复绑定 + 样式打架。
    legacy = re.findall(r'src="\./fnstyle-(?:runtime|login)\.js[^"]*"', html)
    check("%s5b index.html 不含旧名 fnstyle-* 标签（改名必须剥离旧标签）" % prefix,
          not legacy, "残留旧标签：%r" % (legacy,))

    # 不一致必须报失败（不再假绿）
    result_lines = [l for l in out.splitlines() if 'FNHUB_APPLY_RESULT' in l]
    res = result_lines[-1] if result_lines else ''
    m = re.search(r'失败\s*(\d+)', res)
    check("%s6 下发结果里「失败」计数为 0（一致 ⇒ 不算失败）" % prefix,
          bool(m) and int(m.group(1)) == 0, res)

    # 三件套复查确实执行过
    dbg = SHARE / 'debug.log'
    dbgtxt = dbg.read_text(encoding='utf-8') if dbg.is_file() else ''
    check("%s7 debug.log 里有「三件套复查」记录" % prefix,
          '三件套复查' in dbgtxt,
          [l for l in dbgtxt.splitlines() if '三件套' in l][-3:])
    return all(c[1] for c in CHECKS)


# ============================================================
# 变异器：回到「v1.2.65 之前」的形态（逐步即写 www/ + 不做三件套复查）
# ============================================================
def mut_no_repair(text):
    """把代码还原成会出竞态的形态。

    ★ v1.2.65 方案 B 之后，**只去掉三件套复查已经抓不到竞态了** ——
      因为批量落盘把「所有 zip 写入」都排在「第一次写 www/」之前，
      重建拿到的快照必然是最终 zip ⇒ 竞态从结构上就不成立。
      这是好事，但意味着原来的变异器失效（变异组会「通过」⇒ C0 假红）。

      ⇒ 变异必须同时还原**两个**条件，才是完整的「老形态」：
        ① FNHUB_APPLY_WWW_BATCH 默认 0（逐步即写 www/）
            ⇒ 第一次写 www/ 发生在 apply_style_overrides（第 0 步），
              此刻 zip 里还没有 index.html/runtime.js 的新内容 ⇒ 快照是旧的
        ② 去掉三件套复查（v1.2.49 加的兜底）
            ⇒ 被旧快照覆盖也没人发现 ⇒ 假绿
    """
    # ① 落盘策略回退
    out = text.replace('WWW_DEFER="${FNHUB_APPLY_WWW_BATCH:-1}"',
                       'WWW_DEFER="${FNHUB_APPLY_WWW_BATCH:-0}"', 1)

    # ② 去掉三件套复查调用
    out2 = out.replace(
        '            if verify_and_repair_triple; then\n'
        '                log_debug "三件套复查：通过"\n'
        '            else\n'
        '                log_debug "三件套复查：✗ 最终状态仍不一致（计入失败）"\n'
        '                FAILED_COUNT="$(( ${FAILED_COUNT:-0} + 1 ))"\n'
        '            fi\n', '')
    if out2 == out:
        # 退而求其次：让函数永远返回 0（= 不报失败）
        out2 = re.sub(r'# 入口：等重建 → 比对 → 修正 → 再等一次\n'
                      r'# 返回 0 = 一致（或已修正成功）；1 = 仍不一致（⇒ 计入 failed）\n'
                      r'verify_and_repair_triple\(\) \{\n',
                      '# 入口：等重建 → 比对 → 修正 → 再等一次\n'
                      '# 返回 0 = 一致（或已修正成功）；1 = 仍不一致（⇒ 计入 failed）\n'
                      'verify_and_repair_triple() {\n'
                      '    return 0\n', out)
    return out2


def main():
    print("=" * 78)
    print("探针：nginx 异步重建用旧快照覆盖 www/ 的竞态（v1.2.49）")
    print("=" * 78)

    print("\n--- R 组：异步重建覆盖后，三件套必须仍与 zip 一致 ---")
    r_ok = group_r()

    print("\n--- 变异测试（去掉三件套复查 ⇒ 断言必须失败）---")
    CHECKS.clear()
    group_r(mutate=mut_no_repair)
    mut_ok = all(c[1] for c in CHECKS)
    print("  变异 no_repair  %s" % ("✅ 抓到缺陷" if mut_ok else "❌ 没抓到（探针无效）"))

    CHECKS.clear()
    check("变异测试：去掉三件套复查后 R 组断言必须失败（防假绿）", mut_ok)
    check("R 组整体", r_ok)

    passed = sum(1 for c in CHECKS if c[1])
    total = len(CHECKS)
    print("\n" + "=" * 78)
    print("结果：%d / %d 通过" % (passed, total))
    print("=" * 78)
    return 0 if passed == total else 1


if __name__ == '__main__':
    sys.exit(main())
