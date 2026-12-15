#!/bin/bash
# ---------------------------------------------------------------------------
# restore_deferred.sh —— 卸载时的「延迟后台还原执行器」
#
# ⚠★⚠★ 为什么必须是「延迟 + 完全脱离会话」的独立进程：
#   fnOS 的 nginx 内置 ngx_http_trim_recover 用 inotify 监控 /usr/trim/www/，
#   一旦该目录下任何文件被修改就 stop nginx → 从 www.zip 重建整个 www/
#   → start nginx（约 2~10 秒），期间**所有在途连接被切断**。
#   应用中心的「卸载 / 安装」请求就是一条在途连接，被切断后前端
#   fetch() 抛 "Failed to fetch" → 弹窗「无法卸载 fnhub」。
#
#   实测（2026-11-14）：v2 还原在 uninstall_callback 里同步跑，卸载必失败。
#   正确顺序（与 index.cgi::apply_to_system 同一套铁律）：
#     ① 回调同步阶段只中和 www.zip / tow / raw（不碰 www/，不触发重建）
#     ② 回调立刻 exit 0 ⇒ 应用中心卸载请求正常返回
#     ③ 本脚本由 setsid + nohup 拉起，先 sleep N 秒避开请求收尾，
#        再写 www/、触发 nginx 重建、两轮复查并自检
#        —— 那时已无在途连接，nginx 停启无害。
#
# 环境变量（生产用默认值；本地沙箱验证可覆盖）：
#   FNHUB_GUARD_DIR / FNHUB_WWW / FNHUB_RESTORE_ROOT / FNHUB_DATA_DIR
#   FNHUB_RESTORE_DELAY（默认 12 秒）/ FNHUB_RESTORE_SETTLE（默认 5 秒）
#
# 日志：${GUARD}/restore_now.log；完成后清除 ${GUARD}/restore_pending
# ---------------------------------------------------------------------------
set -uo pipefail

GUARD="${FNHUB_GUARD_DIR:-/usr/trim/share/.restore/fnhub-guard}"
WWW="${FNHUB_WWW:-/usr/trim/www}"
RESTORE="${FNHUB_RESTORE_ROOT:-/usr/trim/share/.restore}"
DATA="${FNHUB_DATA_DIR:-${GUARD}/run-data}"
DELAY="${FNHUB_RESTORE_DELAY:-12}"
SETTLE="${FNHUB_RESTORE_SETTLE:-5}"
SCRIPT="${GUARD}/restore_system.py"
LOG="${GUARD}/restore_now.log"
PENDING="${GUARD}/restore_pending"

mkdir -p "$GUARD" "$DATA" 2>/dev/null || true
dlog() {
    echo "[restore_deferred $(date '+%F %T')] $*" >> "$LOG" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# ★★★ v1.2.64：pending 标记必须在**任何**退出路径上被清掉
# ---------------------------------------------------------------------------
# 🔴🔴🔴 为什么（老板 2026-12-15：「更新后个性化配置下发很慢」）：
#
#   旧版只在脚本**最后一行**（`rm -f "$PENDING"`，第 337 行附近）清标记，
#   而本脚本是 `set -uo pipefail` —— 没有 -e，所以普通命令失败不会退出，
#   但 **`set -u` 碰到未定义变量会直接终止脚本**；再加上被 kill（NAS 重启、
#   应用中心再次安装、OOM）也走不到最后一行。
#
#   ⇒ 标记文件永久残留 ⇒ 之后**每次升级**，post_upgrade.sh 的后台体看到
#     一个消不掉的标记，只能死等 `FNHUB_WAIT_RESTORE`（40 秒）超时才开始下发。
#     这就是「更新后个性化配置下发很慢」的第二条根因。
#
# ★ 为什么 trap 要挂 4 个信号 + EXIT：
#   · EXIT  —— 正常结束（含 set -u 触发的终止）
#   · INT/TERM/HUP —— 被 kill；bash 收到这些信号时**不执行** EXIT 之后的普通语句，
#     必须单独挂，否则「被 kill」这条最需要清理的路径正好漏掉。
# ★ 清理函数必须幂等（rm -f 天然幂等），因为它可能被调用两次
#   （信号处理里 exit，随后又走 EXIT）。
# ---------------------------------------------------------------------------
_cleanup_pending() {
    rm -f "$PENDING" 2>/dev/null || true
}
trap _cleanup_pending EXIT INT TERM HUP

dlog "===== 后台还原排程开始（delay=${DELAY}s settle=${SETTLE}s）====="
case "$DELAY" in
    ''|*[!0-9.]*) DELAY=12 ;;
esac
if [ "$DELAY" != "0" ]; then
    dlog "等待 ${DELAY}s，避开应用中心在途 HTTP 请求与卸载收尾"
    # ★★★ v1.2.64：必须写成 `sleep N & wait $!`，不能直接 `sleep N`
    #
    #   🔴 探针 D 段实测抓出来的：bash 在等**前台命令**期间会**推迟处理 trap**，
    #      直到该命令返回为止。也就是说脚本卡在 `sleep 12` 时收到 SIGTERM，
    #      trap _cleanup_pending 要等满 12 秒才跑 ⇒ 这 12 秒里 pending 标记
    #      一直残留；若期间被 SIGKILL / NAS 断电，就永远清不掉。
    #   ⇒ `wait` 是可被信号中断的（bash 内部实现），收到 TERM 立即返回并执行 trap。
    #   ⚠️ 别改成 `sleep "$DELAY"` 图省事 —— 那正是修复前会残留的原因。
    sleep "$DELAY" &
    _sleep_pid=$!
    wait "$_sleep_pid" 2>/dev/null || true
fi
dlog "开始完整还原：此刻写 www/ 触发 nginx 重建已不会切断任何卸载请求"

if command -v python3 >/dev/null 2>&1 && [ -f "$SCRIPT" ]; then
    python3 "$SCRIPT" \
        --data-dir "$DATA" --www "$WWW" --restore "$RESTORE" \
        --guard "$GUARD" --settle "$SETTLE" >> "$LOG" 2>&1
    dlog "还原脚本退出码 $?"
    if ! python3 "$SCRIPT" \
        --data-dir "$DATA" --www "$WWW" --restore "$RESTORE" \
        --guard "$GUARD" --verify-only >> "$LOG" 2>&1; then
        dlog "⚠ 自检未通过，执行最小中和兜底"
        for d in "$WWW" "${RESTORE}/tow"; do
            [ -d "$d" ] || continue
            mkdir -p "$d/deskdata" 2>/dev/null || true
            printf '{"__fnstyleDisabled": true}\n' > "$d/deskdata/fnhub.json" 2>/dev/null || true
            for s in fnhub-login.js fnhub-runtime.js fnstyle-login.js fnstyle-runtime.js; do
                printf '/*! __FNSTYLE_RESTORED_NOOP__ */\n' > "$d/$s" 2>/dev/null || true
            done
            rm -rf "$d/deskdata/fnhub" "$d/deskdata/fnstyle" 2>/dev/null || true
        done
        if command -v zip >/dev/null 2>&1 && [ -f "${RESTORE}/www.zip" ]; then
            zip -dq "${RESTORE}/www.zip" \
                "fnhub-login.js" "fnhub-runtime.js" \
                "fnstyle-login.js" "fnstyle-runtime.js" \
                "deskdata/fnhub.json" "deskdata/fnhub/*" \
                "deskdata/fnstyle.json" "deskdata/fnstyle/*" \
                >> "$LOG" 2>&1 || true
        fi
    fi
elif command -v python3 >/dev/null 2>&1; then
    # guard 脚本被意外删除：用内嵌的同一套「中和」逻辑兜底
    dlog "guard 脚本缺失，使用内嵌 PYCODE 兜底还原"
    cat > "${GUARD}/restore_inline.py" <<'PYCODE'
import os, sys, shutil, stat, zipfile
www, restore = sys.argv[1:3]
raw = os.path.join(restore, 'raw')
zip_path = os.path.join(restore, 'www.zip')
NEUTRAL = b'{"__fnstyleDisabled": true}\n'
STUB = (b'/*! __FNSTYLE_RESTORED_NOOP__ */\n'
        b'(function(){try{["fnstyle_wallpaper","fnstyle-login-bg"].forEach('
        b'function(i){var e=document.getElementById(i);if(e)e.remove()});'
        b'Array.prototype.forEach.call(document.querySelectorAll('
        b'\'style[id^="fnhub"],style[id^="fnstyle"]\'),function(e){e.remove()})}catch(e){}})();\n')
# ★★ v1.2.53 改名兼容：旧名脚本已存在于老板系统里 ⇒ 也要中和
SCRIPTS = ('fnhub-login.js', 'fnhub-runtime.js',
           'fnstyle-login.js', 'fnstyle-runtime.js')

def norm(n):
    n = n.lstrip('/')
    while n.startswith('./'):
        n = n[2:]
    return n

# ★★ v1.2.57 自愈探针：还原后的首页必须内联它，否则已打开的桌面标签页
#   在升级后**永远唤不醒**（老板 2026-12-14 实机反馈）。
#   探针正文不在这里重复维护 —— 从**同目录的 restore_system.py** 里读，
#   读不到就降级（不注入探针，仍完成中和，绝不因此失败）。
#   ⚠️ 这段代码是被写成 restore_inline.py 后再执行的 ⇒ __file__ 不可靠
#      ⇒ 用 FNHUB_GUARD_DIR 环境变量定位（由下面的调用处传入）。
WATCHDOG = None
try:
    import importlib.util
    _guard_dir = os.environ.get('FNHUB_GUARD_DIR', '') or os.path.dirname(
        os.path.abspath(sys.argv[0]) if getattr(sys, 'argv', None) else '.')
    _rs = os.path.join(_guard_dir, 'restore_system.py')
    if os.path.isfile(_rs):
        _spec = importlib.util.spec_from_file_location('rs_wd', _rs)
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        WATCHDOG = _mod.WATCHDOG_JS
except Exception:
    WATCHDOG = None

def inject_watchdog(d):
    if not WATCHDOG or not d:
        return d
    if b'data-fnrestore="watchdog"' in d:
        return d
    i = d.lower().find(b'</head>')
    if i >= 0:
        return d[:i] + WATCHDOG + d[i:]
    return d + WATCHDOG

def neutral_bytes(n, d):
    k = norm(n)
    if k in SCRIPTS:
        return STUB
    # ★ v1.2.53 rename compat: both config names must be neutralised
    if k in ('deskdata/fnhub.json', 'deskdata/fnstyle.json'):
        return NEUTRAL
    rawp = os.path.join(raw, k)
    if k in ('index.html', 'fndesk.js') or k.startswith('assets/'):
        if os.path.isfile(rawp):
            rd = open(rawp, 'rb').read()
            # ★ v1.2.53: injected script names keep the OLD prefix (they already
            #   exist on the user's system) ⇒ the pollution check must know both.
            if (b'fnhub-' not in rd and b'fnstyle-' not in rd
                    and b'deskdata/fnhub.json?v=' not in rd
                    and b'deskdata/fnstyle.json?v=' not in rd):
                # ★ v1.2.57: 原生首页也要内联自愈探针
                if k == 'index.html':
                    rd = inject_watchdog(rd)
                return rd
    if k == 'index.html' and (b'fnhub-' in d or b'fnstyle-' in d):
        import re
        # ★ v1.2.53: strip both prefixes (injected script names keep the old one)
        return inject_watchdog(
            re.sub(rb'<script[^>]*fn(?:hub|style)-[^>]*>\s*</script>', b'', d))
    # ★ v1.2.57: 首页即使「干净且没有 raw 副本」，也必须内联探针 ——
    #   还原流程的新契约与「有没有原生副本」无关。
    if k == 'index.html':
        return inject_watchdog(d)
    return d

if os.path.isfile(zip_path):
    # 🔴🔴🔴 2026-12-01 实机踩坑：**不能用 zipfile 重打包整个 zip**。
    #    fnOS 的 www.zip 有 1545 个条目，其中 **1404 个是加密的**
    #    （lottie/ 动画资源、thumb/ 缩略图）⇒ zipfile 读它们会抛
    #    RuntimeError: File '...' is encrypted, password required
    #    ⇒ 老实现在第一个加密条目就崩 ⇒ 整个 zip 一个字都没中和
    #    ⇒ nginx 重建时把带注入的旧 zip 放回 www/ ⇒ 样式复活。
    #    ✅ 正确做法：用系统 `zip` 命令做「删除 / 更新」——
    #       `zip -d` / `zip` 只重写中央目录，未修改条目的压缩数据原样保留
    #       ⇒ 加密条目毫发无损。
    import subprocess
    def find_zip():
        env = os.environ.get('FNHUB_ZIP_BIN', '').strip()
        if env:
            return [env]
        for c in ('zip', '/usr/bin/zip', '/bin/zip', '/usr/local/bin/zip'):
            if c == 'zip':
                import shutil as _sh
                p = _sh.which('zip')
                if p:
                    return [p]
            elif os.path.isfile(c) and os.access(c, os.X_OK):
                return [c]
        return None
    zbin = find_zip()
    if not zbin:
        print('inline: 系统没有 zip 命令，跳过 www.zip 中和')
    else:
        work = os.path.join(restore, '.inline_work')
        try:
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work, exist_ok=True)
            plain = {}
            enc = set()
            with zipfile.ZipFile(zip_path) as z:
                for info in z.infolist():
                    if info.is_dir():
                        continue
                    if info.flag_bits & 0x1:
                        enc.add(info.filename)
                        continue
                    try:
                        plain[info.filename] = z.read(info.filename)
                    except Exception:
                        pass
            upd = {}
            dels = []
            for name, data in plain.items():
                k = norm(name)
                # ★ v1.2.53: both image-dir prefixes must be dropped
                if k.startswith('deskdata/fnhub/') or k.startswith('deskdata/fnstyle/'):
                    dels.append(name)
                    continue
                nb = neutral_bytes(k, data)
                if nb != data:
                    upd[name] = nb
            for name, content in upd.items():
                dst = os.path.join(work, name)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                open(dst, 'wb').write(content)
            if upd:
                names = sorted(upd.keys())
                subprocess.run(zbin + ['-q', '-d', zip_path] + names,
                               cwd=work, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT)
                subprocess.run(zbin + ['-q', zip_path] + names,
                               cwd=work, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT)
                print('inline: www.zip 已更新 %d 个条目内容' % len(upd))
            if dels:
                B = 60
                for i in range(0, len(dels), B):
                    subprocess.run(zbin + ['-q', '-d', zip_path] + dels[i:i + B],
                                   cwd=restore, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT)
                print('inline: 已剔除 %d 个应用图片条目' % len(dels))
            print('inline: www.zip 已中和（加密条目原样保留）')
        except Exception as e:
            print('inline: zip 中和失败', e)
        finally:
            shutil.rmtree(work, ignore_errors=True)

for base in (os.path.join(restore, 'tow'), www):
    if not os.path.isdir(base):
        continue
    for rel in SCRIPTS:
        try: open(os.path.join(base, rel), 'wb').write(STUB)
        except OSError: pass
    dd = os.path.join(base, 'deskdata')
    try:
        os.makedirs(dd, exist_ok=True)
        open(os.path.join(dd, 'fnhub.json'), 'wb').write(NEUTRAL)
    except OSError: pass
    shutil.rmtree(os.path.join(dd, 'fnhub'), ignore_errors=True)
    for rel in ('index.html', 'fndesk.js'):
        p = os.path.join(base, rel)
        if os.path.isfile(p):
            # ★ v1.2.57 修复：**先读后写**（open(p,'wb') 会先截断文件，
            #   后面的 open(p,'rb') 读到的将是空内容 ⇒ 写回 0 字节）
            try:
                with open(p, 'rb') as _f:
                    _cur = _f.read()
                with open(p, 'wb') as _f:
                    _f.write(neutral_bytes(rel, _cur))
            except OSError: pass
    ad = os.path.join(base, 'assets')
    if os.path.isdir(ad):
        for n in os.listdir(ad):
            p = os.path.join(ad, n)
            if os.path.isfile(p) and (n.endswith('.js') or n.endswith('.css')):
                # ★ v1.2.57 修复：同样是「先读后写」
                try:
                    with open(p, 'rb') as _f:
                        _cur = _f.read()
                    with open(p, 'wb') as _f:
                        _f.write(neutral_bytes('assets/' + n, _cur))
                except OSError: pass
    print('inline: 已中和', base)
# ★ v1.2.57 修复：**先读后写**。
#   原实现 `open(p,'wb').write(open(p,'rb').read())` 是**自毁**的：
#   open(p,'wb') 会**先把文件截断成 0 字节**，随后 open(p,'rb') 读到的
#   已是空内容 ⇒ 写回去一个 0 字节的 index.html
#   ⇒ fnOS 桌面页直接白屏。
#   （只在「guard 脚本被删」的兜底路径触发，主路径用 restore_system.py 不受影响。）
try:
    p = os.path.join(www, 'index.html')
    if os.path.isfile(p):
        with open(p, 'rb') as _f:
            _content = _f.read()
        with open(p, 'wb') as _f:
            _f.write(_content)
except OSError:
    pass
print('inline: 完成')
PYCODE
    FNHUB_GUARD_DIR="$GUARD" python3 "${GUARD}/restore_inline.py" \
        "$WWW" "$RESTORE" >> "$LOG" 2>&1
    dlog "内嵌兜底退出码 $?"
else
    # 连 python3 都没有：写空配置 + 无操作脚本（绝不删，防 zip 重建复活）
    dlog "缺少 python3，执行最小中和"
    for d in "$WWW" "${RESTORE}/tow"; do
        [ -d "$d" ] || continue
        mkdir -p "$d/deskdata" 2>/dev/null || true
        printf '{"__fnstyleDisabled": true}\n' > "$d/deskdata/fnhub.json" 2>/dev/null || true
        for s in fnhub-login.js fnhub-runtime.js fnstyle-login.js fnstyle-runtime.js; do
            printf '/*! __FNSTYLE_RESTORED_NOOP__ */\n' > "$d/$s" 2>/dev/null || true
        done
        rm -rf "$d/deskdata/fnhub" "$d/deskdata/fnstyle" 2>/dev/null || true
        if [ -f "${RESTORE}/raw/index.html" ]; then
            cp -f "${RESTORE}/raw/index.html" "$d/index.html" 2>/dev/null || true
        elif [ -f "$d/index.html" ]; then
            # ★★ v1.2.53：旧的 fnstyle- 前缀 script 标签也要删（老板系统里已存在）
            sed -E 's#<script[^>]*fnhub-[^>]*></script>##g' \
                "$d/index.html" | \
            sed -E 's#<script[^>]*fnstyle-[^>]*></script>##g' \
                > "$d/index.html.tmp" 2>/dev/null && \
                mv -f "$d/index.html.tmp" "$d/index.html" 2>/dev/null || \
                rm -f "$d/index.html.tmp" 2>/dev/null
        fi
    done
    if command -v zip >/dev/null 2>&1 && [ -f "${RESTORE}/www.zip" ]; then
        zip -dq "${RESTORE}/www.zip" \
            "fnhub-login.js" "fnhub-runtime.js" \
            "fnstyle-login.js" "fnstyle-runtime.js" \
            "deskdata/fnhub.json" "deskdata/fnhub/*" \
            "deskdata/fnstyle.json" "deskdata/fnstyle/*" 2>/dev/null || true
    fi
fi

rm -f "$PENDING" 2>/dev/null || true
dlog "===== 后台还原结束（浏览器需 Cmd/Ctrl + Shift + R 强刷）====="
exit 0
