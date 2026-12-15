#!/bin/bash
# ---------------------------------------------------------------------------
# repair_shells.sh —— 修复桌面上**坏掉**的桌面入口壳（v1.2.5 新增）
#
# 【为什么需要这个脚本】
#   事故（2026-12-04，老板 NAS 实测）：
#     v1.2.3 之前，compute_app_version() 在设备端恒返回 "0.0.0"
#     ⇒ 壳的 ui/shell_version 被写成 "0.0.0"
#     ⇒ 版本闸门恒判「需刷新」⇒ 每次发布都卸载重装
#     ⇒ appcenter-cli uninstall **重置 user_desktop_entry 表**
#     ⇒ 老板自己摆的桌面图标全没了（反馈②）
#     ⇒ 卸载期间服务行被清 ⇒ 图标点了没反应（反馈①）
#
#   v1.2.4 修好了版本号来源，但**第三道防线**写成了
#   「版本标记异常 ⇒ 按『已是最新』处理」⇒ 坏壳永远不会被修复，
#   永远停在 0.0.0（实机证据：refresh 接口返回 skipped）。
#
#   v1.2.5 的做法：
#     · 版本闸门区分场景（repair_broken）：
#         - 交互式「发布」路径 → 坏壳放行（绝不在老板点发布时偷偷重装）
#         - 本脚本 / 「更新桌面入口」路径 → 坏壳**主动修一次**
#     · 修完 shell_version 会写成当前版本 ⇒ 再跑就是 skipped ⇒ **幂等**
#
# 【为什么不用 post_upgrade.sh】
#   post_upgrade.sh 只在 **upgrade_callback** 里被调用
#   ⇒ **首次安装**（装到一台从没装过 FnHub 的机器）不会触发
#   ⇒ 实机上 v1.2.4 就是首次安装 ⇒ 坏壳没人修。
#   ⇒ 本脚本由 install_callback 也调用一次，覆盖「首次安装」场景。
#
# 【铁律】
#   ① **必须后台派发**，绝不能同步执行
#      （安装回调里同步跑 90 秒的重发 ⇒ 安装会被 appcenter 判定超时/卡死；
#        规则 74：cmd/main 同步阻塞 31 秒就能把 appcenter start 堵死。）
#   ② **必须用 setsid** 让进程脱离当前会话（否则父进程退出时被带走）
#   ③ **失败不阻断安装**（安装本身已成功，壳修复是善后）
#   ④ **幂等**：坏壳修一次就好，再跑是 skipped
# ---------------------------------------------------------------------------
set -uo pipefail

APP_NAME="fnhub"
CMD_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_ROOT="${TRIM_APPDEST:-/var/apps/${APP_NAME}/target}"
UI_DIR="${APP_ROOT}/ui"

# ---- 数据目录（与 install_callback / post_upgrade.sh 同一口径）----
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
DATA_DIR="${SHARE_ROOT}/deskdata"
LOG="${DATA_DIR}/repair_shells.log"
mkdir -p "$DATA_DIR" 2>/dev/null || true

log() {
    printf '%s [repair-shells] %s\n' "$(date '+%F %T')" "$1" \
        >> "$LOG" 2>/dev/null || true
    echo "[repair_shells] $1" >&2
}

log "========== 坏壳修复开始 =========="
log "APP_ROOT=${APP_ROOT}"

# ---- 前置条件检查 ----
if [ ! -f "${UI_DIR}/docker_desktop.py" ]; then
    log "找不到 docker_desktop.py，跳过"
    log "========== 坏壳修复结束 =========="
    exit 0
fi
if ! command -v python3 >/dev/null 2>&1; then
    log "缺 python3，跳过"
    log "========== 坏壳修复结束 =========="
    exit 0
fi

# =========================================================================
# 后台执行体（独立脚本落盘再 setsid 派发）
# ⚠️ 写成独立文件而不是 `bash -c '...'`：内联脚本的引号嵌套极易被拆坏。
# ⚠️ 落盘位置选 guard 目录（**卸载也不会删**），避免 /tmp 被清理导致任务丢失。
# =========================================================================
GUARD_DIR="/usr/trim/share/.restore/fnhub-guard"
if ! mkdir -p "$GUARD_DIR" 2>/dev/null; then
    GUARD_DIR="${DATA_DIR}"
fi
BODY="${GUARD_DIR}/repair_shells_body.sh"

cat > "$BODY" << 'BODY_EOF'
#!/bin/bash
# 由 repair_shells.sh 派发的后台执行体
set -uo pipefail
LOG="${FNHUB_DATA_DIR:-/tmp}/repair_shells.log"
log() {
    printf '%s [repair-shells-bg] %s\n' "$(date '+%F %T')" "$1" \
        >> "$LOG" 2>/dev/null || true
}

# 等一会儿，让 install_callback 把服务彻底拉起来
sleep "${FNHUB_RS_DELAY:-8}"

# 🔴 必须在**主应用的 ui 目录**下跑：docker_desktop 依赖 desktop_entry 模块。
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
                                    (it.get('message') or '')[:140]))
except Exception as e:
    print('repair failed: %r' % (e,))
" ) >> "$LOG" 2>&1

log "========== 坏壳修复结束 =========="
exit 0
BODY_EOF

chmod 755 "$BODY" 2>/dev/null || true

# =========================================================================
# 派发（铁律①：只派发不执行，必须立刻返回）
# =========================================================================
if command -v setsid >/dev/null 2>&1; then
    setsid nohup env \
        FNHUB_DATA_DIR="$DATA_DIR" \
        FNHUB_APP_ROOT="$APP_ROOT" \
        FNHUB_RS_DELAY="${FNHUB_RS_DELAY:-8}" \
        bash "$BODY" >> "$LOG" 2>&1 < /dev/null &
else
    nohup env \
        FNHUB_DATA_DIR="$DATA_DIR" \
        FNHUB_APP_ROOT="$APP_ROOT" \
        FNHUB_RS_DELAY="${FNHUB_RS_DELAY:-8}" \
        bash "$BODY" >> "$LOG" 2>&1 < /dev/null &
fi

log "已派发坏壳修复后台任务（延迟 ${FNHUB_RS_DELAY:-8}s）"
log "========== 坏壳修复已派发 =========="
exit 0
