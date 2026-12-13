#!/bin/bash
# ---------------------------------------------------------------------------
# apply_worker.sh —— 「应用到系统」的实际执行者（独立后台进程）
#
# ⚠★⚠★ 为什么必须是独立进程（2026-11-11 血泪教训）：
#
#   fnOS 的 nginx 内置自研模块 ngx_http_trim_recover，用 inotify 监控
#   /usr/trim/www/ 目录。一旦该目录下任何文件被修改，它会：
#       1) stop trim_nginx.service
#       2) 从 /usr/trim/share/.restore/www.zip 重建整个 www/
#       3) start trim_nginx.service
#   全程约 2 秒，期间**所有在途连接（包括 CGI 自己这条）被切断**。
#
#   浏览器侧：fetch() 抛 "Failed to fetch"（网络层错误，非 4xx/5xx）。
#   nginx access.log：查不到该请求 —— worker 被杀时日志还没落盘。
#   ★ 这才是「POST /api/apply 从未出现在 access.log」的真正原因。
#
#   所以：**凡是会写 /usr/trim/www/ 的动作，都必须发生在 HTTP 响应发出之后**，
#   且必须运行在完全脱离 CGI 进程的独立后台进程里（setsid + nohup）。
#
# 用法（由 index.cgi 启动，环境变量传参）：
#   FNSTYLE_LIST="..." FNSTYLE_DATA_DIR=... bash apply_worker.sh
#
# 本脚本所有输出写日志文件，绝不污染 stdout。
# ---------------------------------------------------------------------------
set -u

# 应用 UI 目录：用 /var/apps/<app>/target 软链，跨设备/跨卷通用。
# （不要写死 /usr/local/apps/@appcenter/... —— 那是当前这台机器的安装位置，
#   别的设备 install_type / 存储卷不同时路径会变。）
UI_DIR="${FNSTYLE_UI_DIR:-/var/apps/fnstyle/target/ui}"

LOG_DIR="${FNSTYLE_DATA_DIR:-}"
LOG="${LOG_DIR}/apply_worker.log"
log() {
    printf '%s [apply-worker] %s\n' "$(date '+%F %T')" "$1" >> "$LOG" 2>/dev/null
}
[ -z "$LOG_DIR" ] && exit 1
: >> "$LOG" 2>/dev/null

log "===== 后台应用开始 ====="

# ---------------------------------------------------------------------------
# 关键：不在 worker 里复制一份 apply 逻辑（会与 index.cgi 分叉），
# 而是让 index.cgi 以「内部模式」再跑一遍自己 —— 复用同一份代码，
# 保证 HTML 标题改写等逻辑永远一致。
#
# 内部模式：环境变量 FNSTYLE_INTERNAL=1 时，index.cgi 只执行 apply 流程，
# 不输出 HTTP 响应（响应由外层 CGI 提前发给浏览器了）。
# ---------------------------------------------------------------------------
CGI="${UI_DIR}/index.cgi"
if [ ! -f "$CGI" ]; then
    log "❌ 找不到 index.cgi：$CGI"
    exit 1
fi

FNSTYLE_INTERNAL=1 \
FNSTYLE_LIST="${FNSTYLE_LIST:-}" \
FNSTYLE_DATA_DIR="${FNSTYLE_DATA_DIR:-}" \
FNSTYLE_ZIP="${FNSTYLE_ZIP:-}" \
FNSTYLE_TOW="${FNSTYLE_TOW:-}" \
FNSTYLE_WWW="${FNSTYLE_WWW:-}" \
FNSTYLE_SYS_FNSTYLE="${FNSTYLE_SYS_FNSTYLE:-}" \
FNSTYLE_SYS_DESKDATA="${FNSTYLE_SYS_DESKDATA:-}" \
FNSTYLE_CFG="${FNSTYLE_CFG:-}" \
FNSTYLE_UPLOAD="${FNSTYLE_UPLOAD:-}" \
FNSTYLE_LIB="${FNSTYLE_LIB:-}" \
FNSTYLE_FND="${FNSTYLE_FND:-}" \
FNSTYLE_FND_CFG="${FNSTYLE_FND_CFG:-}" \
REQUEST_METHOD=POST \
REQUEST_URI="/cgi/ThirdParty/fnstyle/index.cgi/api/apply" \
SCRIPT_NAME="/cgi/ThirdParty/fnstyle/index.cgi" \
PATH_INFO="/api/apply" \
QUERY_STRING="" \
CONTENT_LENGTH=0 \
CONTENT_TYPE="" \
SERVER_PROTOCOL=HTTP/1.1 \
SERVER_NAME=127.0.0.1 \
SERVER_PORT=8443 \
HTTP_HOST=127.0.0.1:8443 \
REMOTE_ADDR=127.0.0.1 \
HTTPS=on \
bash "$CGI" >> "$LOG" 2>&1

RC=$?
log "index.cgi 内部模式退出码=$RC"

# ---------------------------------------------------------------------------
# 收尾校验：nginx 重建 www/ 是从 www.zip 恢复的。
# 若 zip 写失败或内容不全，www/ 里的改动会在 nginx 重启后丢失。
#
# 🔴🔴🔴 2026-12-13 实机取证：重建远比"2 秒"慢，且**必须复查三件套**。
#
#   ① 重建耗时实测（200ms 采样，容器挂载宿主 www/）：
#      写 www/ ⇒ 触发 ngx_http_trim_recover ⇒ stop nginx
#      ⇒ 从 www.zip 解压重建整个 www/（69MB zip，1404 个加密条目）
#      ⇒ start nginx
#      实测**从触发到重建完成需要 13 秒以上**（不是注释里写的 2 秒）。
#      旧代码固定 `sleep 4` ⇒ 复查时重建**还没结束** ⇒ 复查到的是半成品。
#
#   ② 旧代码只复查 $LIST 里的**图片资源**，
#      **完全没查 fnstyle-runtime.js / fnstyle-login.js / index.html**
#      —— 而这三个恰恰是被重建覆盖掉的文件！
#      实测症状：post_upgrade.log 报「生效 11 / 失败 0」（假绿），
#      但 www/ 里 runtime.js=727(NOOP)、index.html=4817(裸标签、无指纹)，
#      而 tow/ 与 www.zip 内**完全正确**（46047 / 4955 双指纹标签）。
#      ⇒ 桌面端个性化（壁纸/音效/图标/任务栏）全废，只有登录页正常。
#
#   ⇒ 修复：等待改为**轮询到重建真正完成**，且复查范围补上三件套。
# ---------------------------------------------------------------------------

# ---- ① 等待重建完成（轮询，替代固定 sleep 4）----
# 判据：www/ 下三件套的**内容**与 zip 内一致 ⇒ 重建已落地。
# 最长等 90 秒（实测 13 秒，留足余量）。
wait_rebuild() {
    local waited=0
    local max_wait=90
    while [ "$waited" -lt "$max_wait" ]; do
        if rebuild_consistent; then
            [ "$waited" -gt 0 ] && log "重建完成（等待 ${waited}s）"
            return 0
        fi
        sleep 2
        waited=$((waited + 2))
    done
    log "⚠ 等待重建完成超时（${max_wait}s），继续复查"
    return 1
}

# www/ 三件套内容是否与 zip 内一致
rebuild_consistent() {
    local z="$FNSTYLE_ZIP"
    local w="$FNSTYLE_WWW"
    [ -f "$z" ] || return 1
    for rel in fnstyle-runtime.js fnstyle-login.js index.html; do
        [ -f "$w/$rel" ] || return 1
        unzip -p "$z" "$rel" 2>/dev/null | cmp -s - "$w/$rel" 2>/dev/null || return 1
    done
    return 0
}

wait_rebuild

LIST="${FNSTYLE_LIST:-}"
DATA_DIR="${FNSTYLE_DATA_DIR:-}"
UPLOAD="${FNSTYLE_UPLOAD:-}"
LIB="${FNSTYLE_LIB:-}"
FND="${FNSTYLE_FND:-}"
CFG="${FNSTYLE_CFG:-}"
FND_CFG="${FNSTYLE_FND_CFG:-}"
SYS_FNSTYLE="${FNSTYLE_SYS_FNSTYLE:-}"
SYS_DESKDATA="${FNSTYLE_SYS_DESKDATA:-}"

resolve_src() {
    local name="$1" p
    if [ "$name" = "fnstyle.json" ]; then
        if [ -f "$CFG" ]; then printf '%s' "$CFG"; return 0; fi
        if [ -f "$FND_CFG" ]; then printf '%s' "$FND_CFG"; return 0; fi
        return 1
    fi
    for p in "$DATA_DIR/fnstyle/$name" \
             "$UPLOAD/fnstyle/$name" \
             "$UPLOAD/$name" \
             "$LIB/fnstyle/$name" \
             "$FND/fnstyle/$name"; do
        if [ -f "$p" ]; then printf '%s' "$p"; return 0; fi
    done
    return 1
}

fixed=0
for name in $LIST; do
    src=$(resolve_src "$name") || continue
    [ -f "$src" ] || continue
    tgt="$SYS_FNSTYLE/${name}"
    [ "$name" = "fnstyle.json" ] && tgt="$SYS_DESKDATA/fnstyle.json"
    [ -f "$tgt" ] || { log "⚠ 重建后文件缺失，重写：$name"; cp -f "$src" "$tgt" 2>/dev/null; chmod 644 "$tgt" 2>/dev/null; fixed=$((fixed+1)); continue; }
    if ! cmp -s "$src" "$tgt"; then
        log "⚠ 重建后内容不一致，重写：$name"
        cp -f "$src" "$tgt" 2>/dev/null
        chmod 644 "$tgt" 2>/dev/null
        fixed=$((fixed+1))
    fi
done

if [ "$fixed" -eq 0 ]; then
    log "✅ 校验通过：nginx 重建后内容一致"
else
    log "已修正 $fixed 个文件"
fi

# ---------------------------------------------------------------------------
# 🔴🔴🔴 三件套专项复查（2026-12-13 新增）
#
# 背景：上面那个循环只遍历 $LIST（图片资源），
#   **完全没检查 fnstyle-runtime.js / fnstyle-login.js / index.html**
#   —— 而这三个恰恰是「升级后除了登录页外个性化全废」时被覆盖掉的文件。
#
#   实机症状（2026-12-13 18:33 一轮完整升级）：
#     post_upgrade.log 报「生效 11 / 跳过 0 / 失败 0」（假绿）
#     www/fnstyle-runtime.js = 727 字节（NOOP 占位符）
#     www/index.html         = 4817 字节（只有裸 login 标签、无指纹）
#     而 tow/ 与 www.zip 内**完全正确**（46047 / 4955 双指纹标签）
#   ⇒ 说明：zip 是对的，tow 是对的，**只有 www/ 被 nginx 的重建覆盖了**。
#
#   ⇒ 这里从 **zip（唯一还原源）** 取真内容，比对 www/，不一致就重写。
# ---------------------------------------------------------------------------
RUNTIME_DIR="${FNSTYLE_UI_DIR:-/var/apps/fnstyle/target/ui}"
ZIP_FILE="${FNSTYLE_ZIP:-/usr/trim/share/.restore/www.zip}"
WWW_DIR2="${FNSTYLE_WWW:-/usr/trim/www}"

if [ -f "$ZIP_FILE" ] && [ -d "$WWW_DIR2" ]; then
    log "复查三件套（runtime.js / login.js / index.html）…"
    triple_fixed=0
    for rel in fnstyle-runtime.js fnstyle-login.js index.html; do
        # 从 zip 取真内容（zip 是唯一还原源）
        tmpf="/tmp/.fnstyle_chk.$$.${rel}"
        if ! unzip -p "$ZIP_FILE" "$rel" > "$tmpf" 2>/dev/null; then
            rm -f "$tmpf" 2>/dev/null
            continue
        fi
        if [ ! -s "$tmpf" ]; then
            rm -f "$tmpf" 2>/dev/null
            continue
        fi
        if ! cmp -s "$tmpf" "$WWW_DIR2/$rel" 2>/dev/null; then
            log "⚠ 三件套重建后不一致，重写：$rel"
            cp -f "$tmpf" "$WWW_DIR2/$rel" 2>/dev/null
            chmod 644 "$WWW_DIR2/$rel" 2>/dev/null
            triple_fixed=$((triple_fixed + 1))
        fi
        rm -f "$tmpf" 2>/dev/null
    done
    if [ "$triple_fixed" -eq 0 ]; then
        log "✅ 三件套校验通过：与 www.zip 一致"
    else
        log "已修正三件套 $triple_fixed 个文件"
        # ⚠ 重写 www/ 会**再次触发** nginx 重建 ⇒ 必须再等一次，
        #   否则这次重写也会被随后的重建覆盖掉。
        wait_rebuild
    fi
else
    log "（跳过三件套复查：www.zip 或 www/ 不存在）"
fi

# ---------------------------------------------------------------------------
# 登录框 CSS 的专项复查（2026-11-11 新增）
#
# 登录框样式（毛玻璃/透明度/位置）不是靠复制资源文件实现的，
# 而是由 apply_style_overrides.py 改写 assets/login-form-*.css 的内容。
# nginx 重建 www/ 是从 www.zip 恢复的 —— 如果那时 zip 写入失败或条目不全，
# 改写出来的样式会在 1 秒内被还原成旧值，表现为「应用了但没变化」。
#
# 这里在 nginx 停启完成后再跑一次改写脚本（幂等），确保最终状态正确。
# ---------------------------------------------------------------------------
STYLE_SCRIPT="${UI_DIR}/apply_style_overrides.py"
WWW_DIR="${FNSTYLE_WWW:-/usr/trim/www}"
if [ -f "$STYLE_SCRIPT" ] && [ -f "$CFG" ]; then
    log "复查登录框样式改写…"
    python3 "$STYLE_SCRIPT" "$WWW_DIR" "$CFG" \
        --log "${FNSTYLE_DATA_DIR}/style_override.log" >> "$LOG" 2>&1
    log "登录框样式复查退出码=$?"
else
    log "（跳过登录框样式复查：脚本或配置不存在）"
fi

# ---------------------------------------------------------------------------
# 桌面标题的专项复查（2026-11-11 新增）
#
# 桌面标签页标题有两个写入方在写 www/ 下的文件：
#   · assets/index-*.js（桌面 SPA 主包）里的 R3()
#   · fndesk.js 的 visibilitychange 监听
# nginx 重建 www/ 是从 www.zip 恢复的 —— 如果那时 zip 写入失败或条目不全，
# 改写出来的标题逻辑会在 1 秒内被还原成 FnDesk 的硬编码值，
# 表现为「登录进桌面后标题又变回 Stone‘s Wish」。
#
# 这里在 nginx 停启完成后再跑一次标题改写脚本（幂等），确保最终状态正确。
# ---------------------------------------------------------------------------
TITLE_SCRIPT="${UI_DIR}/patch_title_overrides.py"
if [ -f "$TITLE_SCRIPT" ]; then
    log "复查桌面标题统一…"
    python3 "$TITLE_SCRIPT" "$WWW_DIR" \
        --log "${FNSTYLE_DATA_DIR}/title_override.log" >> "$LOG" 2>&1
    log "桌面标题复查退出码=$?"
else
    log "（跳过桌面标题复查：脚本不存在）"
fi

log "===== 后台应用结束 ====="
exit 0
