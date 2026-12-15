#!/bin/bash
# ---------------------------------------------------------------------------
# post_upgrade.sh —— 升级完成后自动收尾（v1.2.0 产品化新增）
#
# 背景（老板 2026-12-02 原话）：
#   「当软件自动进行更新后续对 FnHub 个性化设置自动进行下发一次，
#     因为更新是先卸载，卸载了样式就还原了，再装上后还需要人为去点，
#     这样太麻烦了。」
#
# fnOS 的升级流程是：**先卸载旧版 → 再装新版** ⇒ 卸载回调把系统样式
# 还原成了原生状态 ⇒ 装上新版后，**个性化样式是「没应用」的状态**。
# 旧版本要用户手动点一次「应用到系统」才恢复 ⇒ 产品化不能这样。
#
# 本脚本在 upgrade_callback 里被调用，自动完成两件事：
#   ① 重发落后的**桌面入口壳**（v1.2.3 起壳不再含 gw_proxy.py，
#     判据改为壳的 ui/shell_version 标记；旧的同源网关壳恒判需刷新 ⇒ 迁移成直连形态）
#   ② **重新下发一次个性化设置**（把样式重新应用到 fnOS 系统）
#
# ⚠️⚠️ 三条铁律（都是踩过坑的）：
#
#   ① **绝不能同步写 /usr/trim/www/**
#      fnOS nginx 的 ngx_http_trim_recover 用 inotify 监控该目录，
#      任何写入都会 stop nginx → 从 www.zip 重建整个 www/ → start（约 2~10 秒），
#      期间**所有在途连接被切断**。
#      ⇒ 升级回调必须**立刻返回**，写入动作交给 setsid 后台进程。
#      （与 uninstall_callback / index.cgi::apply_to_system 同一套铁律）
#
#   ② **必须等应用服务起来**
#      下发样式要调 index.cgi（需要 python3 + 服务在跑）；
#      install_callback 里已经拉起服务，但要给一点启动时间。
#
#   ③ **幂等 + 不阻断升级**
#      重复执行不能把系统搞坏；失败也不能阻断升级（升级本身已成功）。
#      ⇒ 全部动作包在容错里，失败只记日志。
# ---------------------------------------------------------------------------
set -uo pipefail

APP_NAME="fnhub"
CMD_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_ROOT="${TRIM_APPDEST:-/var/apps/${APP_NAME}/target}"
UI_DIR="${APP_ROOT}/ui"

# ---- 数据目录（与 install_callback / uninstall_callback 同一口径）----
resolve_share_root() {
    local p
    for p in "/var/apps/${APP_NAME}/shares/${APP_NAME}" \
             "/var/apps/${APP_NAME}/share/${APP_NAME}"; do
        if [ -d "$p" ]; then printf '%s' "$p"; return 0; fi
    done
    if [ -n "${TRIM_DATA_SHARE_PATHS:-}" ]; then
        p="${TRIM_DATA_SHARE_PATHS%%:*}"
        if [ -n "$p" ] && [ -d "$p" ]; then printf '%s' "$p"; return 0; fi
    fi
    printf '%s' "/vol1/@appshare/${APP_NAME}"
}
SHARE_ROOT="$(resolve_share_root)"
DATA_DIR="${FNHUB_DATA_DIR:-${SHARE_ROOT}/deskdata}"

LOG="${DATA_DIR}/post_upgrade.log"
mkdir -p "$DATA_DIR" 2>/dev/null || true

# ★★★ v1.2.64：日志目录不可写时必须回落 /tmp
# 🔴 探针 B 段实测抓出来的真缺陷：
#   后面派发处写的是 `setsid nohup env … bash "$BODY" >> "$LOG" 2>&1 &`。
#   一旦 `$LOG` 的父目录不存在/不可写，**重定向失败会让整条命令一行都不执行**
#   —— 不是"派发失败"，是"派发指令压根没跑"，而且脚本继续往下走、
#   照样打印「已派发后台收尾任务」⇒ 表现为「升级后样式没自动下发」，
#   日志里却写着派发成功。这类静默失败比报错难查得多。
#   ⚠️ 生产上 DATA_DIR 一般都在，但 data-share 被卸载清理、磁盘满、
#      /vol* 挂载晚到时都会踩到 ⇒ 必须有兜底。
if ! ( : >> "$LOG" ) 2>/dev/null; then
    LOG="/tmp/fnhub_post_upgrade.log"
    if ! ( : >> "$LOG" ) 2>/dev/null; then
        LOG="/dev/null"
    fi
fi

log() {
    printf '%s [post-upgrade] %s\n' "$(date '+%F %T')" "$1" >> "$LOG" 2>/dev/null || true
    echo "[post_upgrade] $1" >&2
}

log "========== 升级后自动收尾开始 =========="
log "APP_ROOT=${APP_ROOT}  DATA_DIR=${DATA_DIR}"

# ---- 0. 开关：允许用户关掉自动下发（默认开启）----
# ⚠️ fail-safe：读不到 ⇒ 按「开启」处理（宁可多下发一次，也别让用户看到
#    「升级完样式没了」还得自己去点）。
AUTO_APPLY="1"
for f in "${DATA_DIR}/auto_apply_after_upgrade" \
         "/usr/trim/share/.restore/fnhub-guard/auto_apply_after_upgrade"; do
    [ -f "$f" ] || continue
    v=$(head -n 1 "$f" 2>/dev/null | tr -d ' \t\r\n')
    case "$v" in
        0|1) AUTO_APPLY="$v"; break ;;
    esac
done
log "升级后自动下发开关 = ${AUTO_APPLY}（1=自动下发 / 0=需手动）"

# ---- ★ v1.2.7：同步自愈 entry.file 脏数据（**先于**后台体）----
# 🔴🔴🔴🔴 事故（2026-12-04 老板 NAS 实机，老板亲自定案）：
#   历史版本往 trim_sac.entry 的 `file` 列写了 '{}'（对象），
#   而 fnOS 侧该列映射为 Go 的 **[]string**
#   ⇒ json.Unmarshal("{}") 抛 "cannot unmarshal object into Go value of type []string"
#   ⇒ **getEntryList 100% 失败** ⇒ 前端 Promise.all 整体 reject
#   ⇒ 降级成 entry:fallback:* 假图标 ⇒ **整个 fnOS 桌面所有图标点不动**。
#
# ⚠️ 为什么必须放在**这里**（同步、且先于后台体）：
#   ① 后台体开头有 `sleep 6` ⇒ 那 6 秒里桌面仍然全点不动；
#   ② 后台体的重发路径（refresh_published_shells）虽然也含自愈，
#      但那是**壳重发的副产品** ⇒ 一个壳都没有时就不会触发；
#   ③ 这只是一条 UPDATE（毫秒级）⇒ 同步跑不会堵住 appcenter。
# ⚠️ 失败不阻断升级（脏数据只影响桌面图标点击，不影响应用运行）。
if [ -f "${APP_ROOT}/ui/desktop_entry.py" ] && command -v python3 >/dev/null 2>&1; then
    ( cd "${APP_ROOT}/ui" && python3 -c "
import sys
sys.path.insert(0, '.')
try:
    import desktop_entry as de
    res = de.repair_entry_file_column()
    print('entry.file 自愈：ok=%s 残留=%s err=%s' % (
        res.get('ok'), res.get('repaired'), res.get('error') or ''))
except Exception as e:
    print('entry.file 自愈异常（忽略）：%r' % (e,))
# 🔴🔴🔴 v1.2.15：entry.open_type 自愈（规则 92.12）
#   v1.2.14 的第三个致命缺口：升级自动闭环只比「壳版本标记」，
#   老板自己重发过壳（壳版本已是当前版本）时闸门判「已是最新」⇒ 不重发
#   ⇒ entry.open_type 永远刷不成 url ⇒ 桌面点图标依旧把整个桌面顶掉。
#   ⇒ 这里**直接 UPDATE open_type**，**不卸载重装壳**
#      （重装会经 appcenter-cli uninstall 重置桌面布局 ⇒ 老板图标全没）。
try:
    import desktop_entry as de2
    res2 = de2.repair_entry_open_type()
    print('entry.open_type 自愈：ok=%s 残留=%s err=%s' % (
        res2.get('ok'), res2.get('repaired'), res2.get('error') or ''))
    # 🔴🔴🔴 v1.2.18：**app_service.type 才是权威源**（规则 92.14）。
    #   只刷 entry ⇒ appcenter 下次同步会把 open_type 覆盖回 iframe
    #   （老板 NAS 实机 2026-12-07 17:46:03 五行 updated_at 同时被刷成 iframe）。
    res3 = de2.repair_app_service_type()
    print('app_service.type 自愈：ok=%s 残留=%s err=%s' % (
        res3.get('ok'), res3.get('repaired'), res3.get('error') or ''))
except Exception as e:
    print('entry.open_type 自愈异常（忽略）：%r' % (e,))
" ) 2>&1 | while IFS= read -r _line; do log "$_line"; done
else
    log "跳过 entry.file 自愈：缺 desktop_entry.py 或 python3"
fi

# =========================================================================
# 后台执行体
# =========================================================================
# ⚠️ 写成独立脚本再 setsid 派发，而不是 `bash -c '...'`：
#    内联脚本里的引号嵌套极易被拆坏（规则 78.5 同款坑）。
#    这里用 heredoc 落盘到 guard 目录（**卸载也不会删**的位置），
#    避免 /tmp 被清理导致任务丢失。
GUARD_DIR="${FNHUB_GUARD_DIR:-/usr/trim/share/.restore/fnhub-guard}"
if ! mkdir -p "$GUARD_DIR" 2>/dev/null; then
    GUARD_DIR="${DATA_DIR}"
fi
BODY="${GUARD_DIR}/post_upgrade_body.sh"

# =========================================================================
# ★★★ v1.2.64 派发锁 —— 同一时刻只允许一个后台体
# =========================================================================
# 🔴🔴🔴 为什么需要（老板 2026-12-15 反馈「更新后个性化配置下发很慢」）：
#
#   **本脚本在升级路径上会被调用两次**，这个双派发是结构性的：
#     upgrade_callback:35  → bash install_callback
#     install_callback:370 → bash post_upgrade.sh     ← 第 1 次派发（v1.2.41 加的兜底）
#     upgrade_callback:41  → bash post_upgrade.sh     ← 第 2 次派发
#
#   ⇒ 两个后台体各自 sleep 6 → 各自等卸载还原 → 各自写 /usr/trim/www/。
#     而 fnOS 的 ngx_http_trim_recover 是「文件被改就从 www.zip 重建整个 www/」，
#     两条流水线互不设锁 ⇒ 每次重建都可能把对方刚写进去的注入擦掉，
#     **既把总时长翻了一倍，又让最终状态不确定**（谁最后写谁生效）。
#
# ★ 为什么用「时间戳 + TTL」而不是 flock：
#   派发方是**短命进程**（毫秒级返回），锁必须能跨进程存活；
#   而 flock 的 fd 会随派发进程退出一起释放 ⇒ 派发完锁就没了，挡不住第二次。
#   ⇒ 落一个时间戳文件，由**后台体**在结束时（trap EXIT）负责删除。
#
# ★ 为什么 TTL 是 300s 而不是更短：
#   后台体的最坏耗时 ≈ 6(启动) + 40(等还原) + 15(cmd/main) + 30(等socket)
#              + 13(写www) + 90(等重建) + 16(重试) + 3(收尾) ≈ 213s
#   TTL 必须盖住它，否则第一条还在跑、锁已过期 ⇒ 第二条照样能挤进来。
#   ⚠️ 也不能无限长：若后台体压根没起来（setsid 失败），锁得能自己过期，
#      否则用户这次升级永远等不到自动下发。
# =========================================================================
DISPATCH_LOCK="${GUARD_DIR}/post_upgrade.dispatch"
LOCK_TTL="${FNHUB_DISPATCH_TTL:-300}"

# 输出锁文件的年龄（秒）；文件不存在 / 内容不是纯数字 ⇒ 返回失败（当作"没有锁"）
lock_age() {
    local raw now
    [ -f "$DISPATCH_LOCK" ] || return 1
    raw=$(head -n 1 "$DISPATCH_LOCK" 2>/dev/null | awk '{print $1}')
    # ⚠️ 必须显式判空再判纯数字：`[ "$raw" -ge 0 ]` 在 raw 为空时
    #    bash 会当作 0（甚至在某些写法下报错）⇒ 会把"没有锁"误判成"刚派发过"。
    [ -n "$raw" ] || return 1
    case "$raw" in
        *[!0-9]*) return 1 ;;          # 非纯数字（旧格式/乱码）⇒ 当作没有锁
    esac
    now=$(date +%s 2>/dev/null) || return 1
    [ -n "$now" ] || return 1
    case "$now" in
        *[!0-9]*) return 1 ;;
    esac
    printf '%s' "$((now - raw))"
}

LOCK_AGE="$(lock_age 2>/dev/null || true)"
case "${LOCK_AGE:-}" in
    ''|*[!0-9]*) LOCK_AGE="" ;;        # 非数字或空 ⇒ 视为"没有锁"
esac
# 年龄落在 [0, TTL) ⇒ 说明有一个**还活着**的后台体，本次直接退出
# ⚠️ 负数（时钟回拨）也算过期：宁可多派发一次，也别让用户永远等不到
if [ -n "$LOCK_AGE" ] && [ "$LOCK_AGE" -ge 0 ] && [ "$LOCK_AGE" -lt "$LOCK_TTL" ]; then
    log "已有一个升级收尾任务在跑（${LOCK_AGE}s 前派发，TTL ${LOCK_TTL}s）⇒ 本次跳过派发（去重）"
    log "========== 升级后自动收尾跳过（已有任务在执行）=========="
    exit 0
fi

cat > "$BODY" << 'BODY_EOF'
#!/bin/bash
# 由 post_upgrade.sh 派发的后台执行体（独立进程，可安全写 www/）
set -uo pipefail
LOG="${FNHUB_DATA_DIR:-/tmp}/post_upgrade.log"
log() {
    printf '%s [post-upgrade-bg] %s\n' "$(date '+%F %T')" "$1" \
        >> "$LOG" 2>/dev/null || true
}

# ★★★ v1.2.64：本进程是这次升级**唯一**的收尾执行者 ⇒ 结束时必须交出派发锁。
#   ⚠️ 必须 trap EXIT 而不仅是正常路径 rm：
#     后台体可能被 kill（appcenter 再次安装、NAS 重启、OOM），
#     不 trap 就把锁留到 TTL 过期 ⇒ 这 5 分钟内的重装/修复都派发不进来。
#   ⚠️ INT/TERM/HUP 一起挂：被 kill 时 bash 走的是信号路径，不跑 EXIT 的普通语句。
DISPATCH_LOCK="${FNHUB_DISPATCH_LOCK:-}"
_cleanup_dispatch_lock() {
    if [ -n "${DISPATCH_LOCK:-}" ]; then
        rm -f "$DISPATCH_LOCK" 2>/dev/null || true
    fi
}
trap _cleanup_dispatch_lock EXIT INT TERM HUP

# ---- 启动等待：轮询「服务就绪」，不再固定 sleep 6 ----
# ★★★ v1.2.65 提速（老板 2026-12-15「更新后个性化配置下发很慢」）
#
# 🔴 旧写法是裸 `sleep "${FNHUB_PU_DELAY:-6}"`。问题在**固定**两个字：
#    服务若在 T+1s 就起来了，剩下 5 秒纯粹在烧用户的时间；
#    而服务若压根起不来，6 秒也不够 —— 固定等待既慢又不准。
#
# ★ 判据 = 服务**真的**起来了，三重证据任一成立：
#     ① pidfile 里的进程活着（含 /proc 判据 —— 服务是 root 跑的，
#        普通用户 `kill -0` 会拿 EPERM，只看 kill -0 会误判「没起来」）
#     ② 9910 端口在听（ss）
#     ③ gateway socket **能真连上**（不是只判 -S！）
#        🔴 卸载后残留的**冷 socket 文件**会让 `-S` 恒真 —— cmd/main 的
#           socket_ok() 注释里记的是同一个坑（文件在、没进程 listen
#           ⇒ 网关 502，判据完全被骗）。
#
# ⚠️ 必须有**下限**（FNHUB_PU_FLOOR，默认 2s）：install_callback 返回时
#    appcenter 还在做「启动应用」的收尾，过早调 refresh_published_shells
#    （内部走 appcenter-cli）会撞 `code 10500 = 运行中拒绝状态操作`。
#    2 秒是保守下限；就绪也照样等满，用这 2 秒换不撞车。
# ⚠️ 上限仍是原来的 6s（FNHUB_PU_DELAY）⇒ 最坏情况不比改前差。
RUN_DIR="${TRIM_PKGVAR:-/var/apps/${APP_NAME}/var}"
PID_FILE="${RUN_DIR}/fnhub_server.pid"
SVC_PORT="${FNHUB_PORT:-9910}"
BOOT_CAP="${FNHUB_PU_DELAY:-6}"
BOOT_FLOOR="${FNHUB_PU_FLOOR:-2}"

# 服务是否真的起来了
svc_ready() {
    local pid
    if [ -f "$PID_FILE" ]; then
        pid=$(cat "$PID_FILE" 2>/dev/null)
        case "$pid" in
            ''|*[!0-9]*) ;;
            *)
                kill -0 "$pid" 2>/dev/null && return 0
                [ -d "/proc/${pid}" ] && return 0
                ;;
        esac
    fi
    if command -v ss >/dev/null 2>&1; then
        ss -tln 2>/dev/null | grep -q ":${SVC_PORT} " && return 0
    fi
    if [ -S "${FNHUB_APP_ROOT}/fnhub.sock" ] && \
       command -v python3 >/dev/null 2>&1; then
        python3 - "${FNHUB_APP_ROOT}/fnhub.sock" <<'PYEOF' >/dev/null 2>&1
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(1)
try:
    s.connect(sys.argv[1])
except Exception:
    sys.exit(1)
finally:
    try:
        s.close()
    except Exception:
        pass
sys.exit(0)
PYEOF
        [ $? -eq 0 ] && return 0
    fi
    return 1
}

_boot_i=0
while [ "$_boot_i" -lt "$BOOT_CAP" ]; do
    if [ "$_boot_i" -ge "$BOOT_FLOOR" ] && svc_ready; then
        break
    fi
    sleep 1
    _boot_i=$((_boot_i + 1))
done
if svc_ready; then
    log "启动等待：服务已就绪（等待 ${_boot_i}s / 上限 ${BOOT_CAP}s / 下限 ${BOOT_FLOOR}s）"
else
    log "启动等待：${BOOT_CAP}s 内未见服务就绪 ⇒ 继续后续步骤（后面 cmd/main start 会再拉一次）"
fi

# ---- ① 重发落后的桌面入口壳 ----
# ⚠️ 为什么必须重发：主应用升级后，**已安装的壳**仍是旧版
#    （v1.2.2 及更早：壳里打进的是旧版 gw_proxy.py ⇒ 白屏/样式丢失复现；
#      v1.2.3 起：判据是壳的 ui/shell_version 标记，旧的同源网关壳恒判需刷新
#      ⇒ 自动重发成直连形态）。
#    壳是**无状态**的 ⇒ 重装不丢数据。
log "开始重发落后的桌面入口壳"
if [ ! -f "${FNHUB_APP_ROOT}/ui/docker_desktop.py" ]; then
    log "重发壳：找不到 docker_desktop.py，跳过"
elif ! command -v python3 >/dev/null 2>&1; then
    log "重发壳：缺 python3，跳过"
else
    # 🔴 必须在**主应用的 ui 目录**下跑：docker_desktop 依赖
    #    desktop_entry 模块（同目录）。
    ( cd "${FNHUB_APP_ROOT}/ui" && python3 -c "
import sys
sys.path.insert(0, '.')
try:
    import docker_desktop as dd
    res = dd.refresh_published_shells()
    print('shells total=%s updated=%s marked=%s skipped=%s failed=%s' % (
        res.get('total'), res.get('updated'), res.get('marked'),
        res.get('skipped'), res.get('failed')))
    for it in res.get('items') or []:
        print('  %-28s %-14s %s' % (it.get('pkgName'), it.get('action'),
                                    (it.get('message') or '')[:120]))
except Exception as e:
    print('refresh failed: %r' % (e,))
" ) >> "$LOG" 2>&1
    log "重发壳：完成"
fi

# ---- ② 重新下发个性化设置 ----
# 机制：调 index.cgi 的 /api/apply，用 **FNHUB_INTERNAL=1** 内部模式
#   —— 该模式**同步**执行 apply_to_system 且**不输出 HTTP 响应**，
#   正是「没有浏览器在场」时该用的路径。
#
# 🔴🔴🔴🔴 v1.2.41 根因修复：必须显式传 REQUEST_URI=/api/apply
#   index.cgi 的路由靠 REQUEST_URI 定位分支：
#       URI="${REQUEST_URI:-/}"   →   REL="$URI"   →   case "$REL" in ... /api/apply)
#   ⚠️ 旧版后台体只传了 REQUEST_METHOD/QUERY_STRING/CONTENT_LENGTH 等
#      **唯独没传 REQUEST_URI** ⇒ URI 落到默认的 "/" ⇒ REL="/" ⇒
#      路由进**首页分支**，输出 "fnhub: UI not found" ⇒
#      **apply_to_system 从来没被执行过** ⇒ 升级后样式一直是原生的
#      （老板 2026-12-13 实机反馈：「配置好了，软件一更新又自动恢复了」）。
#   ⇒ 现在显式传 REQUEST_URI（并附 PATH_INFO 兼容不同 CGI 解析口径）。
if [ "${FNHUB_AUTO_APPLY:-1}" != "1" ]; then
    log "升级后自动下发已关闭，跳过样式下发"
    log "========== 升级后自动收尾结束 =========="
    exit 0
fi

CGI="${FNHUB_UI_DIR}/index.cgi"
if [ ! -f "$CGI" ]; then
    log "下发样式：找不到 index.cgi，跳过"
    log "========== 升级后自动收尾结束 =========="
    exit 0
fi

# 🔴🔴 v1.2.41：先等**卸载排程的延迟还原**跑完，再下发样式（消除竞态）
#
#   时序（实测推导）：
#     T+0    卸载回调排程延迟还原（restore_deferred.sh，delay 默认 12s）
#     T+2~6  本后台体开始（v1.2.65：轮询服务就绪，下限 2s / 上限 6s）
#     T+~6   cmd/main start → socket（v1.2.65：上限 3s，且不再阻塞下发）
#     T+~6   下发样式
#   ⚠️ 若下发发生在 T+12s **之后**，卸载排程的还原就会在**之后**执行，
#      把刚下发的样式**又擦回原生** ⇒ 表现还是「升级后样式没了」。
#   ⇒ 下发前必须确认还原已完成。
#
#   判据（两个都要，因为任一都可能漏判）：
#     ① restore_pending 标记文件：uninstall_callback 排程时创建，
#        restore_deferred.sh 跑完清除 ⇒ 标记在 = 还原还没结束（最权威）。
#     ② 还原进程存活：pgrep 找 restore_deferred / restore_now。
#     两个都满足「不存在」⇒ 认为还原已结束。
#   ⚠️ 首次安装压根没排程还原 ⇒ 两个判据都不存在 ⇒ 立即通过 ✓
WAIT_RESTORE="${FNHUB_WAIT_RESTORE:-40}"
# ★ v1.2.65：guard 目录必须可覆盖，且与外层 GUARD_DIR 同一口径
#   🔴 原来这里写死 `/usr/trim/share/.restore/fnhub-guard`，而上面的
#      GUARD_DIR 用的是 `${FNHUB_GUARD_DIR:-...}` —— **同一个目录两套写法**
#      ⇒ 探针（以及任何改了 FNHUB_GUARD_DIR 的部署）只能改到锁文件所在的目录，
#      restore_pending 仍然指向硬编码路径 ⇒ 整个「等还原」逻辑在沙箱里没法测，
#      只能靠肉眼读代码（规则 109 同款：两处判定必须同源）。
GUARD_DIR2="${FNHUB_GUARD_DIR:-/usr/trim/share/.restore/fnhub-guard}"
PENDING="${GUARD_DIR2}/restore_pending"

# ★★★ v1.2.64：pending 标记的**陈旧判定**（老板 2026-12-15「下发很慢」第二条根因）
#
# 🔴 旧逻辑只看「标记文件在不在」，不看它**放了多久**。
#    而 restore_deferred.sh（v1.2.64 之前）没有 trap，被 kill 或撞上 set -u
#    就直接退出、清不掉标记 ⇒ 标记永久残留 ⇒ **之后每次升级都死等满 40 秒**。
#
# ★ 现在的口径：标记存在**且**年龄在 TTL 内 ⇒ 才算「还原还在跑」。
#    年龄超过 TTL（默认 180s）⇒ 视为陈旧，忽略它（记一条日志便于追溯）。
#    ⚠️ TTL 取 180s 的依据：restore_deferred 自身最坏耗时 = DELAY(12)
#       + SETTLE(5) + python 还原（实测秒级）≈ 30s 内必然结束；
#       留 6 倍余量足够覆盖慢盘，又远小于「用户以为卡死了」的忍耐线。
#
# ★ 解析要兼容三种历史格式，不能只认新格式：
#      "1765800000 2026-12-15 20:00:00"  ← v1.2.64 起（epoch + 人类时间）
#      "2026-12-15 20:00:00"             ← 旧版（只有人类时间，用 date -d 解析）
#      ""（空文件）                       ← 写入被截断；判不出来 ⇒ **保守当作有效**
#   最后一种要保守：漏等一次还原会让样式被擦回（用户看到"配置又没了"），
#   比多等 40 秒严重得多。
PENDING_TTL="${FNHUB_PENDING_TTL:-180}"

# 输出：0=pending 有效（还原可能还在跑）／1=pending 已陈旧或不存在
pending_is_live() {
    [ -f "$PENDING" ] || return 1

    local first ts now age
    first=$(head -n 1 "$PENDING" 2>/dev/null | awk '{print $1}')
    if [ -z "$first" ]; then
        return 0                       # 空文件 ⇒ 判不出来 ⇒ 保守当作有效
    fi

    case "$first" in
        *[!0-9]*)
            # 非纯数字 ⇒ v1.2.64 之前写的老格式（只有人类时间）。
            # ★ 用**文件 mtime** 而不是 `date -d` 去解析：
            #   `date -d` 是 GNU 扩展，macOS/BSD 的 date 不支持 ——
            #   不支持时它是**静默失败**，下面就会退化成「判不出来 ⇒ 保守判活」
            #   ⇒ 陈旧标记照样白等 40 秒，等于这个修复在 BSD 系上完全无效。
            #   而 mtime 两种系统都能取（stat -c 是 GNU，-f 是 BSD），
            #   语义也更贴切：标记放了多久 ≡ 文件多久没被写过。
            ts=$(stat -c %Y "$PENDING" 2>/dev/null || \
                 stat -f %m "$PENDING" 2>/dev/null) || ts=""
            ;;
        *)
            ts="$first"
            ;;
    esac

    if [ -z "$ts" ]; then
        return 0                       # 解析失败 ⇒ 保守当作有效
    fi
    case "$ts" in
        *[!0-9]*) return 0 ;;
    esac

    now=$(date +%s 2>/dev/null) || return 0
    case "$now" in
        ''|*[!0-9]*) return 0 ;;
    esac

    age=$((now - ts))
    if [ "$age" -gt "$PENDING_TTL" ]; then
        log "下发样式：pending 标记已陈旧（${age}s 前创建，TTL ${PENDING_TTL}s）⇒ 忽略它，不再空等"
        return 1
    fi
    return 0
}

# 是否还有延迟还原在跑：pending 有效（未陈旧）**或**进程还活着
restore_running() {
    local has_pending=0 has_proc=0
    pending_is_live && has_pending=1
    if command -v pgrep >/dev/null 2>&1; then
        pgrep -f "restore_deferred|restore_now" >/dev/null 2>&1 && has_proc=1
    elif command -v ps >/dev/null 2>&1; then
        # pgrep 缺失时的兜底（精简系统可能没有 procps 的 pgrep）
        ps -ef 2>/dev/null | grep -E "restore_deferred|restore_now" | \
            grep -v grep >/dev/null 2>&1 && has_proc=1
    fi
    [ "$has_pending" -eq 1 ] || [ "$has_proc" -eq 1 ]
}

# ★★★ v1.2.65 提速：用 pending 的 epoch 算「还剩多少」，而不是一律死等满 40 秒
#
# 🔴 旧逻辑的毛病有两处：
#   ① **没有还原也白等 3 秒** —— 循环第一轮就判「无 pending、无进程」，
#      却仍然 `sleep 3` 再 break。首次安装、以及还原早就跑完的升级，
#      这 3 秒是纯粹白烧的。
#   ② **上限是死的** —— 一律 40 秒。可 pending 里已经写了 epoch，
#      能算出它排了多久 ⇒ 剩下的时间是有数的，不该蒙着眼睛等满 40 秒。
#
# ★ 预算口径（FNHUB_RESTORE_BUDGET，默认 30s）：
#     restore_deferred 自身最坏耗时 = DELAY(12) + SETTLE(5) + python 还原 + 余量
#   ⇒ 排程已过 age 秒 ⇒ 还剩 (30 - age) 秒；再补 5 秒余量防止卡在边界上。
#   ⚠️ 只**收紧**、绝不放宽：结果取 min(WAIT_RESTORE, left+5)。
#   ⚠️ 预算已用尽（age ≥ 30）也仍给 5 秒 —— 刚到点就判「不跑了」太激进，
#      漏等一次还原会让样式被擦回（用户看到「配置又没了」），
#      比多等几秒严重得多。
RESTORE_BUDGET="${FNHUB_RESTORE_BUDGET:-30}"
RESTORE_LIMIT="$WAIT_RESTORE"
if pending_is_live; then
    _p_ts=$(head -n 1 "$PENDING" 2>/dev/null | awk '{print $1}')
    _now=$(date +%s 2>/dev/null || true)
    case "${_p_ts:-}" in ''|*[!0-9]*) _p_ts="" ;; esac
    case "${_now:-}"  in ''|*[!0-9]*) _now=""  ;; esac
    if [ -n "$_p_ts" ] && [ -n "$_now" ]; then
        _age=$((_now - _p_ts))
        [ "$_age" -lt 0 ] && _age=0          # 时钟回拨 ⇒ 当作刚排程
        _left=$((RESTORE_BUDGET - _age))
        [ "$_left" -lt 0 ] && _left=0
        _left=$((_left + 5))
        if [ "$_left" -lt "$RESTORE_LIMIT" ]; then
            RESTORE_LIMIT="$_left"
            log "下发样式：还原已排程 ${_age}s（预算 ${RESTORE_BUDGET}s）⇒ 等待上限收紧到 ${RESTORE_LIMIT}s（原 ${WAIT_RESTORE}s）"
        fi
    fi
fi

if restore_running; then
    log "下发样式：等待卸载的延迟还原完成（最多 ${RESTORE_LIMIT}s）"
    rw=0
    restore_done=0
    while [ "$rw" -lt "$RESTORE_LIMIT" ]; do
        if ! restore_running; then
            restore_done=1
            break
        fi
        sleep 1
        rw=$((rw + 1))
    done
    if [ "$restore_done" -eq 1 ]; then
        # 再等一小会儿，确保它的收尾写入（www.zip 重建）落盘
        sleep 3
        log "下发样式：延迟还原已结束（等待 ${rw}s）"
    else
        log "下发样式：等待延迟还原超时（${RESTORE_LIMIT}s），仍继续下发（后发覆盖前发）"
    fi
else
    # ★ 首次安装 / 还原早已结束 ⇒ 压根没有东西要等，也不存在「收尾落盘」
    log "下发样式：没有在途的延迟还原（首次安装或已结束）⇒ 不等待"
fi

# 确保服务在跑
if [ -x "${FNHUB_APP_ROOT}/cmd/main" ]; then
    bash "${FNHUB_APP_ROOT}/cmd/main" start >> "$LOG" 2>&1 || \
        log "提示：cmd/main start 返回异常，继续尝试下发"
fi

# 等待服务就绪
# ★★★ v1.2.65 提速：上限从 **30 秒** 收紧到 FNHUB_SOCK_WAIT（默认 3 秒）
#
# 🔴 这 30 秒是整条链路上最没道理的一段：下面的 apply 走「直接执行 index.cgi
#    的内部模式」，**压根不需要 socket**（socket 只服务网关短地址 /app/fnhub）。
#    可它却摆在 apply **前面**当阻塞步骤 ⇒ 只要 socket 起不来（端口被占、
#    冷 socket、网关未初始化），用户就得先白等 30 秒，才轮到真正要紧的下发。
#
# ★ 现在：① 上限 3 秒（就绪即走，常态 0 秒）；② 保留这条检查只为**日志可读**
#    —— socket 没起来时日志里得看得见，否则以后再排查又会绕远路。
# ⚠️ 绝不因为 socket 没就绪就跳过下发（v1.2.41 已修过这个坑，别退回去）。
SOCK_WAIT="${FNHUB_SOCK_WAIT:-3}"
waited=0
while [ "$waited" -lt "$SOCK_WAIT" ]; do
    [ -S "${FNHUB_APP_ROOT}/fnhub.sock" ] && break
    sleep 1
    waited=$((waited + 1))
done
if [ ! -S "${FNHUB_APP_ROOT}/fnhub.sock" ]; then
    # 🔴🔴 v1.2.41：**不再因此跳过下发**（旧版在这里直接 exit 0）
    #   样式下发走的是「直接执行 index.cgi 的内部模式」⇒ **压根不需要 socket**。
    #   socket 只服务于网关短地址 /app/fnhub（另一条路）。
    #   ⚠️ 旧逻辑把「socket 没起来」当成「不能下发」⇒ 在 socket 迟迟不建的
    #      机器上，升级后样式**永远**下发不了 —— 而这正是最该下发的场景。
    #   ⇒ 降级为告警，继续下发。
    log "下发样式：网关 socket 未就绪（已等 ${waited}s / 上限 ${SOCK_WAIT}s），但样式下发不依赖它，继续"
else
    log "下发样式：网关 socket 已就绪（等待 ${waited}s）"
fi

# 🔴 内部模式：同步写 www/ 且不输出 HTTP 响应。
#   本进程已是独立后台进程 ⇒ 写 www/ 不会切断任何在途连接。
#
# 🔴🔴🔴 v1.2.41 根因修复：REQUEST_URI 必须显式给 /api/apply
#   （index.cgi 靠它定位分支；缺了会落进首页分支 ⇒ apply_to_system 从不执行）
#   ⚠️ PATH_INFO 一并给上：不同 CGI 解析口径下兼容。
#
# ⚠️ 另加 FNHUB_APPLY_INTERNAL=1：让 index.cgi 能识别「这是自动下发」
#    ⇒ 输出更明确的下发结果（生效/跳过/失败计数），便于事后核对。
run_apply() {
    FNHUB_INTERNAL=1 \
    FNHUB_APPLY_INTERNAL=1 \
    REQUEST_URI="/api/apply" \
    PATH_INFO="/api/apply" \
    REQUEST_METHOD=POST \
    QUERY_STRING="" \
    CONTENT_LENGTH=0 \
    FNHUB_DATA_DIR="${FNHUB_DATA_DIR:-}" \
    FNHUB_UI_DIR="${FNHUB_UI_DIR:-}" \
    SCRIPT_NAME="/index.cgi" \
        bash "$CGI" 2>&1
}

# ★ 重试：下发可能因「服务刚起/系统盘繁忙」而失败 ⇒ 最多试 3 次。
#   ⚠️ 不能因为一次失败就放弃 —— 这是用户唯一一次「不用手动点」的机会。
attempt=1
max_attempt=3
APPLY_OUT=""
while [ "$attempt" -le "$max_attempt" ]; do
    log "下发样式：第 ${attempt}/${max_attempt} 次尝试"
    APPLY_OUT="$(run_apply)"
    printf '%s\n' "$APPLY_OUT" >> "$LOG" 2>/dev/null || true
    # 成功判定：出现「生效 N」计数，或出现「✓」标记。
    # ⚠️ 不看退出码（apply_to_system 内部各步都是容错的，退出码不可信）。
    if printf '%s' "$APPLY_OUT" | grep -qE "生效[[:space:]]*[0-9]+|✓"; then
        log "下发样式：第 ${attempt} 次成功"
        break
    fi
    # 🔴 不可重试的错误直接停：权限不足 / 找不到 CGI / 配置不存在
    #    ⇒ 重试再多次也不会成功，只是白等 3 轮。
    if printf '%s' "$APPLY_OUT" | grep -q "未获得 root 权限"; then
        log "下发样式：❌ 当前进程无 root 权限，无法写入系统目录（重试无意义，停止）"
        break
    fi
    if printf '%s' "$APPLY_OUT" | grep -q "UI not found"; then
        log "下发样式：❌ 路由未命中 /api/apply（REQUEST_URI 未生效，停止重试）"
        break
    fi
    log "下发样式：第 ${attempt} 次未见成功标记，稍后重试"
    attempt=$((attempt + 1))
    [ "$attempt" -le "$max_attempt" ] && sleep 8
done

if [ "$attempt" -gt "$max_attempt" ]; then
    log "下发样式：⚠️ ${max_attempt} 次尝试均未见成功标记（详见上方输出）"
else
    log "下发样式：完成"
fi

# ★ v1.2.65：收尾这 3 秒改成可配（FNHUB_TAIL_SETTLE）
#   它只是给 nginx 重建留的余量，没有任何后续逻辑依赖它 ⇒
#   探针里设 0 就能把「等还原 / 等 socket」的耗时段单独量出来，
#   否则每次运行都被这 3 秒淹没，测不出真实差异。
TAIL_SETTLE="${FNHUB_TAIL_SETTLE:-3}"
case "$TAIL_SETTLE" in
    ''|*[!0-9]*) TAIL_SETTLE=3 ;;
esac
[ "$TAIL_SETTLE" -gt 0 ] && sleep "$TAIL_SETTLE"
log "下发样式：已触发并完成复查"
log "========== 升级后自动收尾结束 =========="
exit 0
BODY_EOF

chmod 755 "$BODY" 2>/dev/null || true

# ★ v1.2.64：落派发锁（时间戳由后台体的 trap EXIT 负责删除）
#   ⚠️ 写在 chmod 之后：万一 heredoc 没写成功（磁盘满/guard 目录只读），
#      就不该占锁 —— 否则堵满 TTL，用户这次升级永远等不到下发。
printf '%s\n' "$(date +%s)" > "$DISPATCH_LOCK" 2>/dev/null || \
    log "提示：派发锁写入失败（${DISPATCH_LOCK}），去重能力将失效"

# =========================================================================
# 派发（铁律①：本脚本**只派发不执行**，必须立刻返回）
# =========================================================================
if command -v setsid >/dev/null 2>&1; then
    setsid nohup env \
        FNHUB_DATA_DIR="$DATA_DIR" \
        FNHUB_UI_DIR="$UI_DIR" \
        FNHUB_APP_ROOT="$APP_ROOT" \
        FNHUB_AUTO_APPLY="$AUTO_APPLY" \
        FNHUB_PU_DELAY="${FNHUB_PU_DELAY:-6}" \
        FNHUB_DISPATCH_LOCK="$DISPATCH_LOCK" \
        bash "$BODY" >> "$LOG" 2>&1 < /dev/null &
else
    nohup env \
        FNHUB_DATA_DIR="$DATA_DIR" \
        FNHUB_UI_DIR="$UI_DIR" \
        FNHUB_APP_ROOT="$APP_ROOT" \
        FNHUB_AUTO_APPLY="$AUTO_APPLY" \
        FNHUB_PU_DELAY="${FNHUB_PU_DELAY:-6}" \
        FNHUB_DISPATCH_LOCK="$DISPATCH_LOCK" \
        bash "$BODY" >> "$LOG" 2>&1 < /dev/null &
fi

log "已派发后台收尾任务（延迟 ${FNHUB_PU_DELAY:-6}s，自动下发=${AUTO_APPLY}）"
log "========== 升级后自动收尾已派发 =========="
exit 0
