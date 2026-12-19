#!/bin/bash
# ---------------------------------------------------------------------------
# FN定制化配置 —— 后端 CGI
#
# 纯 bash 实现（fnOS 宿主不保证有 python3 / jq）。
# 路由（全部相对 /cgi/ThirdParty/fnhub/index.cgi/）：
#   GET  /api/config              读取本应用的个性化配置（JSON）
#   POST /api/config              写入配置（body = {key: value, ...}）
#   POST /api/apply               把当前配置应用到 fnOS 系统（不写 FnDesk）
#   GET  /api/fndesk-config       读取 FnDesk 当前配置（只读，用于对比/导入）
#   GET  /api/theme-libs          读取主题库源列表
#   POST /api/theme-libs          保存主题库源列表
#   GET  /api/themes              读取已缓存的主题数据
#   POST /api/themes              合并写入主题数据
#   GET  /api/proxy?url=...       跨域代理（拉远程 theme.json / bg_list）
#   GET  /api/proxy-json?url=...  带 _meta 元信息的跨域代理（新增主题库时用）
#   POST /api/upload              上传图片/视频（multipart）
#   GET  /api/monitor            系统监控数据（转发到本机 9910 监控服务）
#   GET  /api/file?name=...       读取已上传文件
#   DELETE /api/file?name=...     删除已上传文件
# ---------------------------------------------------------------------------
set -uo pipefail

# ------------------------- 版本与更新检查 -------------------------
# ⚠️ 必须与 manifest 的 version 保持一致（自动更新靠它判断「是否比线上新」）。
#
# 🔴🔴🔴 v1.2.31：**改为构建期注入，不再人工改**。
#   事故（2026-12-10 实机）：升 v1.2.30 时**漏改了本行** ⇒ 装到 NAS 后
#   `/api/version` 返回 current="1.2.29" ⇒ 页面顶部胶囊显示 v1.2.30、
#   更新横幅却写「（当前 v1.2.29）」⇒ 同页两个版本号打架，
#   且「立即更新」会把已经是 1.2.30 的包再装一遍。
#
#   ★ 为什么这是**机制性缺陷**而非偶发疏忽：
#     · 版本号散落在 **7 个文件**里；
#     · build.sh 原本只注入 app_version.py，本行靠人工；
#     · 升版脚本 `_bump_version_json.py` 只管 version.json 的 9 个键；
#     · 且**没有任何探针检查版本号一致性** ⇒ 漏改一路溜到实机。
#   ⇒ 正解：build.sh 对本文件做**同样的整行 perl 替换**，
#     并由 verify/probe_version_consistency.py 兜底（7 处必须全等）。
#
# ⚠️ 源码里写占位符 `__APP_VERSION__`，由 build.sh 在**打包副本**里替换。
#    ⚠️ 源码本身不能写真值 —— 直接跑源码（开发机）时它会是非法版本号。
APP_VERSION="__APP_VERSION__"

# ----------------------------- 路径配置 -----------------------------
# APP_ROOT 是 fnOS 安装后创建的标准软链：
#   /var/apps/<pkg>/target -> /volN/@appcenter/<pkg>
# 安装时 app/ 这一层会被剥掉，所以实际内容是 <target>/ui/...
APP_NAME="fnhub"
APP_ROOT="/var/apps/${APP_NAME}/target"
UI_DIR="${APP_ROOT}/ui"
STATIC_DIR="${UI_DIR}/static"
# ⚠️ v1.1.99：出厂默认配置目录（seed/）。
#   install_callback 会把 seed/ 播种到 data-share；
#   这里用它给「缺失的 key」补出厂默认值（GET /api/config 的读时补齐）。
#   注意：install 时 app/ 这一层会被剥掉，seed 在 <target>/seed/。
SEED_DIR="${APP_ROOT}/seed"

# ---- 数据共享目录（跨设备可移植，勿硬编码 /vol1）----
# ⚠️ 不同设备的系统盘可能是 vol2 / vol3，甚至存在多卷，
#    硬编码 /vol1 会让本应用在别的机器上装完就读不到数据。
# fnOS 安装时会为 config/resource 里声明的 data-share 建立软链：
#     /var/apps/<app>/shares/<name> -> /volN/@appshare/<app>
# 这个软链在任何设备上都成立，是首选的稳定入口。
# 解析优先级：shares 软链 → TRIM_DATA_SHARE_PATHS → /vol1（老设备兜底）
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
UPLOAD_DIR="${DATA_DIR}/upload"
LIB_DIR="${DATA_DIR}/lib"
CFG_FILE="${DATA_DIR}/fnhub.json"
THEME_FILE="${DATA_DIR}/theme.json"
THEME_LIB_FILE="${DATA_DIR}/theme_list.json"
BG_LIB_FILE="${DATA_DIR}/bg_list.json"

# FnDesk 侧的真实路径（用于「从 FnDesk 导入」；对方未安装时应优雅降级）
if [ -d "/var/apps/fndesk/shares/fndesk" ]; then
    FND_SHARE="/var/apps/fndesk/shares/fndesk/deskdata"
else
    FND_SHARE="/vol1/@appshare/fndesk/deskdata"
fi
FND_CFG="${FND_SHARE}/fnhub.json"
FND_THEME="${FND_SHARE}/theme.json"
FND_THEME_LIB="${FND_SHARE}/theme_list.json"
# ---------------------------------------------------------------------------
# 系统生效侧（fnOS 桌面/登录页真正读取的位置）
#
# ⚠️ 关键机制（2026-11-10 实测）：
#   /usr/trim/www/            ← nginx 对外提供，URL = /deskdata/fnhub/xxx
#   /usr/trim/share/.restore/  ← fnOS 的「系统还原点」目录
#       ├── www.zip            ← 真正的还原源（sysrestore_service 每次从这里解压）
#       └── tow/               ← www.zip 的解压工作副本
#   /usr/trim/bin/sysrestore_service
#                             ← 守护进程，每秒把 www.zip 的内容还原回 /usr/trim/www/
#
#   所以：只 cp 图片到 /usr/trim/www/deskdata/ 会在 1 秒内被还原回旧图！
#   必须三处同时更新：www.zip（源）→ tow/（副本）→ www/（生效）
# ---------------------------------------------------------------------------
SYS_WWW="/usr/trim/www"
SYS_DESKDATA="${SYS_WWW}/deskdata"
SYS_FNHUB="${SYS_DESKDATA}/fnhub"
RESTORE_DIR="/usr/trim/share/.restore"
RESTORE_ZIP="${RESTORE_DIR}/www.zip"
RESTORE_TOW="${RESTORE_DIR}/tow"


# ----------------------------- 工具函数 -----------------------------
mkdir -p "$DATA_DIR" "$UPLOAD_DIR" "$LIB_DIR" 2>/dev/null

json_escape() {
    # 转义 JSON 字符串里的特殊字符
    local s=$1
    s=${s//\\/\\\\}
    s=${s//\"/\\\"}
    s=${s//$'\n'/\\n}
    s=${s//$'\r'/\\r}
    s=${s//$'\t'/\\t}
    printf '%s' "$s"
}

# 从 JSON 中取某个顶层字符串键的值（够用即可，不追求完整 JSON 解析）
# 用法: json_get_str <file> <key>
json_get_str() {
    local file=$1 key=$2
    [ -f "$file" ] || return 1
    sed -n "s/.*\"${key}\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p" "$file" | head -1
}

# 从 JSON 中取某个顶层非字符串键的值（数字/布尔）
json_get_raw() {
    local file=$1 key=$2
    [ -f "$file" ] || return 1
    sed -n "s/.*\"${key}\"[[:space:]]*:[[:space:]]*\\([^,}[:space:]]*\\).*/\\1/p" "$file" | head -1
}

# 把一个扁平 JSON 对象解析成 "key<TAB>value" 行（value 保留原始 JSON 字面量）
# 与 json_parse_kv 同源，只是数据来自文件而非 stdin。
json_flatten() {
    local file=${1:-/dev/stdin}
    json_parse_kv < "$file"
}

# 批量把 key<TAB>value 合并进一个扁平 JSON 对象文件（单次重建，不会互相覆盖）
# 用法: json_merge_file <target.json> <kv.tsv>
json_merge_file() {
    local target=$1 kvfile=$2
    local tmp="${target}.merge.$$"
    [ -f "$target" ] || echo '{}' > "$target"
    # 注意：这里不要屏蔽 stderr，出错时需要知道原因
    if ! awk -f "${UI_DIR}/json_tool.awk" -v mode=merge "$target" "$kvfile" > "$tmp"; then
        return 1
    fi
    if [ ! -s "$tmp" ]; then
        # awk 没产出内容（可能是脚本路径错误或输入异常）
        rm -f "$tmp"
        return 1
    fi
    # ⚠️ mv 会用临时文件的权限取代目标文件权限。
    # awk 生成的临时文件受 umask 影响通常是 600，
    # 直接 mv 会把原本 644 的配置文件变成 600 —— 之后写进 www.zip
    # 就会让 nginx（www-data）读不到 → 403。
    chmod 644 "$tmp" 2>/dev/null
    # ★ v1.1.99：写入审计（配置溯源）。
    #   ⚠️ 必须在 mv **之前**记录写前的 key 数 —— mv 之后就只剩写后的了。
    #   背景：2026-11-29 实机上配置曾被写成只剩 5 个媒体字段
    #   （其余 16 项全丢，属主 root，mtime 16:29:36），
    #   但应用内 4 条写入路径全部排除后仍无结论 ⇒ 需要**留痕**。
    local before_cnt after_cnt
    before_cnt=$(cfg_count_keys "$target" 2>/dev/null)
    mv -f "$tmp" "$target"
    after_cnt=$(cfg_count_keys "$target" 2>/dev/null)
    cfg_audit "$before_cnt" "$after_cnt" "$kvfile"
    return 0
}

# 配置写入审计：写一行到 deskdata/config_audit.log
#
# ⚠️ v1.1.99 新增。目的是「下一次配置异常时能立刻定位写入者」，
#    而不是像这次一样靠猜（应用内 4 条写入路径全部排除后仍无结论）。
#
# ⚠️ 审计必须覆盖**所有**写配置的路径（json_merge_file / json_set /
#    normalize_cfg_file_nulls / apply 流程），否则还是有盲区。
cfg_audit() {
    local before="$1" after="$2" kvfile="$3"
    local keys pid parent
    keys=$(cut -f1 "$kvfile" 2>/dev/null | tr '\n' ',' | sed 's/,$//')
    pid=$$
    parent=$(awk '{print $4}' /proc/$pid/stat 2>/dev/null)
    {
        printf '%s pid=%s ppid=%s keys=[%s] total=%s→%s\n' \
            "$(date '+%F %T')" "$pid" "${parent:-?}" "$keys" "${before:-?}" "${after:-?}"
    } >> "${DATA_DIR}/config_audit.log" 2>/dev/null || true
    # ★ 异常告警：key 数减少 ⇒ 说明有东西在「删配置」，必须显眼
    if [ -n "$before" ] && [ -n "$after" ] && [ "$after" -lt "$before" ]; then
        {
            printf '%s ⚠️⚠️ WARN key 数减少：%s → %s（pid=%s ppid=%s keys=[%s]）\n' \
                "$(date '+%F %T')" "$before" "$after" "$pid" "${parent:-?}" "$keys"
        } >> "${DATA_DIR}/config_audit.log" 2>/dev/null || true
    fi
}

# 统计一个扁平 JSON 对象的 key 数（不依赖 jq，python3 缺失时返回空）
cfg_count_keys() {
    local f="$1"
    [ -f "$f" ] || return 1
    if command -v python3 >/dev/null 2>&1; then
        python3 - "$f" 2>/dev/null <<'PY'
import json, sys
try:
    with open(sys.argv[1], encoding='utf-8') as fh:
        d = json.load(fh)
    print(len(d) if isinstance(d, dict) else 0)
except Exception:
    print("")
PY
    fi
}

# 解析一个 JSON 请求体（从 stdin），输出 "key<TAB>value" 行。
# value 保留原始 JSON 字面量（字符串带引号，数字不带）。
# 能正确处理：字符串内的逗号、转义引号、\uXXXX。
json_parse_kv() {
    awk -f "${UI_DIR}/json_tool.awk" -v mode=parse
}

# 把 "key": value 写进一个扁平 JSON 对象文件（单键版本，内部走批量合并）
#
# 用法: json_set <file> <key> <raw_value>
json_set() {
    local file=$1 key=$2 value=$3
    local kv="${file}.kv.$$"
    printf '%s\t%s\n' "$key" "$value" > "$kv"
    json_merge_file "$file" "$kv"
    local rc=$?
    rm -f "$kv"
    return $rc
}

# ---- 开关类字段的 null 归一化目标值 ----
#
# 格式：<key><TAB><value>
#
# ⚠️⚠️ 这个值必须等于**该字段在 runtime 里的缺省行为**，
#    不是 UI 上的 offValue！两者对不同字段并不相同：
#
#      字段            runtime 缺省              UI offValue
#      Fndesk_taskbar  num(x,0)  → 0 = 关闭       0 = 关闭   ✓ 相同
#      nasNameDisplay  num(x,2)  → 2 = 隐藏       2 = 隐藏   ✓ 相同
#
#    ⚠️ v1.1.81：nasNameDisplay 的 runtime 缺省由 1（显示）改为 2（隐藏）
#    （老板需求「登录框名字默认为隐藏」），与 UI offValue 恰好相同。
#
#    ⚠️ 但**语义仍不相同**，绝不能因此就把两者混用：
#      offValue  = 「用户主动关掉」的结果值
#      nullValue = 「没配置时」的缺省行为
#    将来若把 nasNameDisplay 的 runtime 缺省改回 1（显示），
#    这里必须**跟着改回 1**，否则 null 会被写成 2，
#    等于把用户「显示名字」的行为反转成「隐藏名字」，是回归。
#
#    所以这里的语义统一为：**null = 该字段在 runtime 下的缺省行为**，
#    保证「界面显示什么」与「实际生效什么」永远一致。
#    （前端 app.js 的字段定义里 nullValue 必须与此表保持同步）
#
SWITCH_NULL_DEFAULTS="
Fndesk_taskbar	0
nasNameDisplay	2
autoRestoreOnUninstall	1
"

# 把 kv 文件里值为字面量 null 的字段归一化
# 参数: <kv.tsv 文件>
# 返回: 0=有字段被归一化；1=无需归一化（文件原样）
#
# ⚠️⚠️ 必须**逐行原样保留**，只替换命中 null 的那一行的值。
#    早前一版实现把「命中 null 的行」单独写进 .fixed 再整file替换，
#    结果同批次里其他字段（如 appTitle、loginOpacity）全被丢弃 ——
#    一次保存就把用户的整份配置洗白。绝对不要那样写。
normalize_null_values() {
    local kvf="$1"
    [ -f "$kvf" ] || return 1
    local out="${kvf}.fixed" key val off changed=0
    : > "$out"
    while IFS=$'\t' read -r key val; do
        [ -z "$key" ] && continue
        if [ "$val" = "null" ]; then
            off=$(printf '%s\n' "$SWITCH_NULL_DEFAULTS" | awk -F'\t' -v k="$key" '$1==k{print $2; exit}')
            if [ -n "$off" ]; then
                printf '%s\t%s\n' "$key" "$off" >> "$out"
                changed=1
                continue
            fi
        fi
        # 非 null，或该 key 没有登记默认值 → 原样保留
        printf '%s\t%s\n' "$key" "$val" >> "$out"
    done < "$kvf"
    mv -f "$out" "$kvf"
    return $((1 - changed))
}

# ---------------------------------------------------------------------------
# 归一化**存量配置文件**里的 null 值
#
# 参数: <json 文件路径>
#
# ⚠️ 为什么需要这一步（2026-11-13 实测，用户反馈「所有配置都没生效」）：
#   normalize_null_values 只作用于 **POST /api/config 的本次提交批次**。
#   但用户的脏数据是**早就写进 CFG_FILE 的存量**（比如早期版本的
#   saveField 把 NaN 序列化成 null 写进去的）。
#   而「应用到系统」复制的是 CFG_FILE 这个存量文件 ——
#   ⇒ 用户点「应用到系统」时，null 原样被复制到系统，
#     runtime 判 `num(null, 0) !== 1` ⇒ 开关不生效。
#   ⇒ 必须在 apply 之前对存量文件做一次归一化。
#
# ⚠️⚠️⚠️ 必须用**纯文本原地替换**，绝对不能「打平 → 重新序列化」！
#
#   实测踩坑（2026-11-13 v6 首版）：
#     最初实现是 json_flatten(整个文件) → 逐行处理 → json_merge_file 写回。
#     而 json_tool.awk 的 parse_obj 是**逐行记录**处理多行 JSON 的，
#     遇到 `"someList": [\n "/vol2/1000/Music"\n ]` 这种**跨行数组**，
#     数组值会被截断成 `[`，重新序列化后变成
#         "someList": [,
#         "    \"/vol2/1000/Music\"": "",
#         "  ]": ""
#     ⇒ **配置文件被写坏成非法 JSON**（用户配置直接报废）。
#
#   正解：只对「值为 null 的那一个键」做定点文本替换，
#         其余字节一个都不碰 —— 用 sed 的精确匹配即可。
# ---------------------------------------------------------------------------
normalize_cfg_file_nulls() {
    local cfgf="$1"
    [ -f "$cfgf" ] || return 1
    local key val off changed=0
    local bak="${cfgf}.normbak.$$"

    for key in $(printf '%s\n' "$SWITCH_NULL_DEFAULTS" | awk -F'\t' '{print $1}'); do
        off=$(printf '%s\n' "$SWITCH_NULL_DEFAULTS" | awk -F'\t' -v k="$key" '$1==k{print $2; exit}')
        [ -n "$off" ] || continue
        # 只在「该键的值确实是 null」时才替换
        #   匹配 "key": null （允许任意空白，不允许跨行）
        #   ⚠️ 末尾必须有 ($) 分支 —— 否则「null 在行尾」（单字段配置、
        #      文件最后一行就是它）这种形态匹配不上，会漏掉最常见的场景。
        if grep -qE "\"${key}\"[[:space:]]*:[[:space:]]*null([,}[:space:]]|$)" "$cfgf" 2>/dev/null; then
            cp -f "$cfgf" "$bak" 2>/dev/null
            # 用 awk 做逐行精确替换（避免 sed 的转义地狱，且能保持原行格式）
            awk -v k="$key" -v v="$off" '
                BEGIN { done = 0 }
                {
                    if (!done) {
                        # 只替换 "key": null 这一处；key 前的引号必须紧邻
                        pat = "\"" k "\"[[:space:]]*:[[:space:]]*null"
                        if ($0 ~ pat) {
                            gsub(pat, "\"" k "\": " v)
                            done = 1
                        }
                    }
                    print
                }
            ' "$cfgf" > "${cfgf}.norm.$$" 2>/dev/null
            if [ -s "${cfgf}.norm.$$" ]; then
                chmod 644 "${cfgf}.norm.$$" 2>/dev/null
                # ★ v1.1.99：归一化也是写配置 ⇒ 也要审计
                #   （它在 apply 流程里原地改 CFG_FILE）
                local nc_before nc_after
                nc_before=$(cfg_count_keys "$cfgf" 2>/dev/null)
                mv -f "${cfgf}.norm.$$" "$cfgf"
                nc_after=$(cfg_count_keys "$cfgf" 2>/dev/null)
                cfg_audit "$nc_before" "$nc_after" "${cfgf}.normbak"
                changed=1
                log_debug "配置归一化：$key null → $off"
            else
                rm -f "${cfgf}.norm.$$" 2>/dev/null
            fi
            [ -f "$bak" ] && rm -f "$bak"
        fi
    done

    rm -f "${cfgf}.norm.$$" 2>/dev/null
    return $((1 - changed))
}

http_json() {
    local code=$1 body=$2
    # ⚠️ Content-Length 必须是「字节数」而不是「字符数」。
    # bash 的 ${#body} 是字符数，中文 UTF-8 每字 3 字节，
    # 用字符数当长度会让浏览器提前截断响应 → JSON 解析失败。
    local blen
    blen=$(printf '%s' "$body" | wc -c | tr -d ' ')
    printf 'Status: %s\r\n' "$code"
    printf 'Content-Type: application/json; charset=utf-8\r\n'
    printf 'Cache-Control: no-store\r\n'
    printf 'Access-Control-Allow-Origin: *\r\n'
    printf 'Content-Length: %s\r\n\r\n' "$blen"
    printf '%s' "$body"
}

# 输出一个 JSON 文件的内容（Content-Length 用字节数）
http_json_file() {
    local code=$1 file=$2
    local blen
    blen=$(wc -c < "$file" 2>/dev/null | tr -d ' ')
    [ -z "$blen" ] && blen=0
    printf 'Status: %s\r\n' "$code"
    printf 'Content-Type: application/json; charset=utf-8\r\n'
    printf 'Cache-Control: no-store\r\n'
    printf 'Access-Control-Allow-Origin: *\r\n'
    printf 'Content-Length: %s\r\n\r\n' "$blen"
    cat "$file"
}

# 输出一个 JSON 文件，但**剥掉 UTF-8 BOM**
#
# 为什么需要（2026-11-13 实测）：
#   远程壁纸库源里，有的带 BOM、有的不带 —— 例如
#     bg_test.json / bg_jy0812.json  → 无 BOM
#     bg_jy0813.json                  → 带 BOM（EF BB BF）
#   前端 JSON.parse() 遇到 BOM 会直接抛
#     "Unexpected UTF-8 BOM (decode using utf-8-sig)"
#   ⇒ 带 BOM 的库源一个都加载不出来，且后端日志看不出任何异常
#     （http_json_file 是 cat 原样输出，不做校验）。
#
# 剥离方式：用 sed 删掉行首的 BOM 字节序列（EF BB BF），
#   只影响**第一行**开头，正好是 BOM 所在位置，不会误伤正文。
http_json_file_nobom() {
    local code=$1 file=$2
    local tmp="${file}.nobom.$$"
    if sed '1s/^\xEF\xBB\xBF//' "$file" > "$tmp" 2>/dev/null; then
        http_json_file "$code" "$tmp"
    else
        http_json_file "$code" "$file"
    fi
    rm -f "$tmp" 2>/dev/null
}

# ---------------------------------------------------------------------------
# 外链媒体资源 → 本地化
# ---------------------------------------------------------------------------
#
# 为什么必须有这一步（2026-11-13 实测定位到的真根因）：
#
#   主题库里的图片全是**外链 URL**，例如
#     https://fndesk.imcq.top/images/theme/高达00_t1.png
#   前端把它写进配置后，apply 流程会做：
#     ① resolve_apply_list  → 取 basename  = "高达00_t1.png"
#     ② resolve_resource_src → 在本地目录里找这个文件
#     ③ 找不到 → **该资源被跳过**（return 2）
#   ⇒ 系统侧 /usr/trim/www/deskdata/fnhub/ 里的老文件原封不动，
#     而原生 JS 里写死的引用路径也没变 ⇒ **用户看到「应用主题没生效」**。
#
#   同时原生 JS 里的路径是 `/deskdata/fnhub/loginLogo.png` 这种固定名，
#   与外链资源的文件名完全对不上 —— 就算把外链原样写进 fnhub.json，
#   桌面 SPA 也只认它自己那几个固定路径。
#
#   ⇒ 正解：**先把外链下载到本地、按原生写死的固定名落盘，
#     再把配置字段改成对应的本地路径**。
#     这样 apply 流程的既有逻辑（原样同步文件 + 同步原生 JS 路径）就自然生效。
#
# ⚠️⚠️ 落地文件名的铁律（2026-11-13 实测）：
#
#   落地名必须与**原生 JS 里写死的路径完全一致**：
#     /deskdata/fnhub/loginLogo.png
#     /deskdata/fnhub/loginBackground.png
#     /deskdata/fnhub/deviceLogo.png
#     /deskdata/fnhub/desktopWallpaper.jpg
#     /deskdata/fnhub/webFavicon.png
#
#   为什么不能沿用外链自己的文件名（如「高达00_t1.png」）：
#     实测（2026-11-13）—— path 同步机制会把原生 JS 里的写死路径
#     改写成配置里的实际文件名，于是 JS 变成
#       /deskdata/fnhub/钢之炼金术师_t1.png?v=...
#     而 apply 的资源同步按 basename 去本地找「钢之炼金术师_t1.png」，
#     本地根本没有这个文件（外链从没被下载过）⇒ **资源被跳过**。
#     ⇒ JS 指向 404 地址 ⇒ 浏览器什么都不显示 ⇒ 「应用主题没生效」。
#
#   ⇒ 所以：**下载到固定名**，配置里写 `/deskdata/fnhub/loginLogo.png`，
#     原生 JS 的写死路径就与实际文件严丝合缝，不需要任何路径同步。
#
# ⚠️ 视频壁纸例外：
#   主题库里 t2（登录页背景）/ t4（桌面壁纸）有 mp4 动态壁纸。
#   mp4 内容存成 .png 会导致浏览器按图片解码 → 播放失败。
#   ⇒ 视频另存为 `<固定名>.mp4`（如 desktopWallpaper.mp4），
#     并把配置与原生 JS 的引用一起切到该路径。
#     （原生 JS 的路径同步逻辑按「字段语义标记」识别，
#       desktopWallpaper 这个标记在 desktopWallpaper.mp4 里同样命中 ⇒ 自动同步）
#
# 参数: <url> <目标文件名（不含扩展名）>
# 返回: 0=下载成功并已落盘（输出实际文件名到 stdout）；1=失败
# ---------------------------------------------------------------------------

# 媒体字段 → 原生写死的固定文件名（不含扩展名）
media_local_stem() {
    case "$1" in
        loginBackground)  printf 'loginBackground' ;;
        loginLogo)        printf 'loginLogo' ;;
        deviceLogo)       printf 'deviceLogo' ;;
        webFavicon)       printf 'webFavicon' ;;
        desktopWallpaper) printf 'desktopWallpaper' ;;
        *)                printf '' ;;
    esac
}

# 从 URL 里推断扩展名（只认常见图片/视频格式）
media_ext_from_url() {
    local u="$1"
    local ext="${u##*/}"
    ext="${ext%%\?*}"
    case "$ext" in
        *.png)  printf 'png'  ;;
        *.jpg|*.jpeg) printf 'jpg' ;;
        *.gif)  printf 'gif'  ;;
        *.webp) printf 'webp' ;;
        *.bmp)  printf 'bmp' ;;
        *.svg)  printf 'svg' ;;
        *.mp4)  printf 'mp4'  ;;
        *.webm) printf 'webm' ;;
        *.mov)  printf 'mov'  ;;
        *)      printf ''    ;;
    esac
}

# 判断内容是不是「真实的媒体文件」而不是 HTML 错误页
#
# ⚠️ 用**魔数（magic number）**判定，而不是「首字节不是 0a/7b」——
#    早期实现用 case "$head" in 0a*|7b*) 排除，
#    但 0a（换行）和 7b（{）都是合法二进制文件可能出现的首字节 ⇒ 误杀。
#
# 现在按文件类型分别核对魔数：
#   PNG   89504e47
#   JPEG  ffd8ff
#   GIF   47494638
#   WEBP  RIFF....WEBP
#   BMP   424d
#   MP4   ....ftyp
#   WEBM/MOV ....ftyp (EBML 头 1a45dfa3)
media_is_valid() {
    local f="$1" ext="$2"
    local head
    head=$(head -c 16 "$f" 2>/dev/null | od -An -tx1 2>/dev/null | tr -d ' \n')
    [ -z "$head" ] && return 1
    case "$ext" in
        png)  case "$head" in 89504e47*) return 0 ;; esac ;;
        jpg)  case "$head" in ffd8ff*)   return 0 ;; esac ;;
        gif)  case "$head" in 47494638*|4749463[9a]*) return 0 ;; esac ;;
        bmp)  case "$head" in 424d*)     return 0 ;; esac ;;
        svg)  head=$(head -c 200 "$f" 2>/dev/null | tr -d ' \r\n' | head -c 300); case "$head" in *'<svg'*|*'<?xml'*) return 0 ;; esac ;;
        webp) case "$head" in 52494646*57454250*) return 0 ;; esac ;;
        mp4|webm|mov)
            # ISO BMFF：第 5~8 字节是 ftyp（4 字节 = 8 个 hex 字符）
            # ⚠️ 「????」只匹配**一个**字符，4 字节要写 8 个 ?；
            #    写错会导致所有 mp4 都被判为非法 ⇒ 视频壁纸永远下载不下来。
            case "$head" in ????????66747970*) return 0 ;; esac
            # WebM/Matroska：EBML 头 1a45dfa3
            case "$head" in 1a45dfa3*) return 0 ;; esac
            ;;
    esac
    return 1
}

# 下载外链媒体到本地
#
# 参数: <url> <目标文件名（不含扩展名）>
# 返回: 0=成功（stdout 输出实际落地文件名）；1=失败
download_media_to_local() {
    local url="$1" stem="$2"
    local dest_dir="${DATA_DIR}/fnhub"

    [ -z "$url" ] && return 1
    [ -z "$stem" ] && return 1

    mkdir -p "$dest_dir" 2>/dev/null || return 1

    # 从 URL 推断扩展名；推断不出来就当图片 png
    local ext
    ext=$(media_ext_from_url "$url")
    [ -z "$ext" ] && ext="png"

    # 视频与图片的固定扩展名不同：
    #   登录背景 / 桌面壁纸 → 视频用 mp4，图片用 png/jpg
    #   其余（LOGO / favicon）→ 恒为 png
    case "$stem" in
        loginBackground|desktopWallpaper)
            case "$ext" in
                mp4|webm|mov) : ;;
                *) ext="png" ;;
            esac
            ;;
        *)
            # LOGO / favicon 只接受静态图片
            case "$ext" in
                mp4|webm|mov) return 1 ;;
                jpg|jpeg) ext="jpg" ;;
                png|gif|webp|bmp|svg) : ;;
                *) ext="png" ;;
            esac
            ;;
    esac

    local dest="${dest_dir}/${stem}.${ext}"
    local tmp="${dest}.dl.$$"
    local src_tag="${dest}.src"

    # ⚠️⚠️⚠️ 幂等判定必须用「来源 URL」，不能用「文件是否存在」（2026-11-13 实测踩坑）：
    #
    #   早期实现是「文件已存在且非空 → 直接复用，不下载」：
    #     第一次应用主题「高达00」→ 下载 → 落地 loginLogo.png
    #     第二次应用主题「钢之炼金术师」→ **文件名一样（loginLogo.png）**
    #       → 命中「已存在」⇒ 跳过下载 ⇒ **旧图还在** ⇒ 换主题看起来没反应
    #
    #   ⇒ 正解：落地文件旁边存一个 sidecar（<文件>.src）记录来源 URL，
    #     URL 相同才复用；URL 不同 ⇒ 重新下载覆盖。
    #     换主题（URL 变）→ 重下 ✓；同一主题重复点应用（URL 不变）→ 复用 ✓
    if [ -s "$dest" ] && [ -f "$src_tag" ]; then
        local old_src
        old_src=$(cat "$src_tag" 2>/dev/null)
        if [ "$old_src" = "$url" ]; then
            printf '%s' "$(basename "$dest")"
            return 0
        fi
        # URL 变了 ⇒ 换个临时名下载，避免覆盖失败时旧文件也没了
        tmp="${dest}.dl.$$"
    fi

    # ⚠️ URL 里的中文要 percent-encode：
    #    主题库文件名含中文（如「高达00_t1.png」），
    #    实测 curl 7.88 直接传原始 UTF-8 也能通（服务端宽容），
    #    但部分服务器会 400 ⇒ 统一先编码更稳。
    local enc
    enc=$(url_encode "$url")

    curl -sL --max-time 120 \
         -H 'User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36' \
         -H 'Accept: image/avif,image/webp,image/apng,image/*,*/*;q=0.8' \
         -o "$tmp" "$enc" 2>/dev/null </dev/null

    if [ ! -s "$tmp" ]; then
        rm -f "$tmp" 2>/dev/null
        return 1
    fi
    # 校验确实是图片/视频，不是 HTML 错误页 / JSON 报错
    if ! media_is_valid "$tmp" "$ext"; then
        rm -f "$tmp" 2>/dev/null
        return 1
    fi

    mv -f "$tmp" "$dest" 2>/dev/null || { rm -f "$tmp" 2>/dev/null; return 1; }
    chmod 644 "$dest" 2>/dev/null
    # 记录来源 URL（供下次幂等判定用，见上面的说明）
    printf '%s' "$url" > "$src_tag" 2>/dev/null
    chmod 644 "$src_tag" 2>/dev/null
    printf '%s' "$(basename "$dest")"
    return 0
}

# URL percent-encode（只编码非 ASCII 且不在安全字符集里的部分）
# 用 python3（fnOS 自带），失败则原样返回
url_encode() {
    local u="$1"
    if command -v python3 >/dev/null 2>&1; then
        python3 -c '
import sys, urllib.parse
print(urllib.parse.quote(sys.argv[1], safe=":/?#[]@!$&()*+,;=%"))' "$u" 2>/dev/null </dev/null && return 0
    fi
    printf '%s' "$u"
}

# 把 KV 文件里的外链媒体 URL 换成本地路径
#
# 参数: <KV 文件>  （每行 key<TAB>value，value 是 JSON 字符串字面量）
# 返回: 0=有本地化发生；1=没有
#
# ⚠️⚠️⚠️ 为什么不能用 `while IFS=$'\t' read -r key val`（2026-11-13 实测踩坑）：
#   bash 的 read 会把 IFS 里的 TAB 当作**空白字符**处理：
#     · 行首/行尾的 IFS 空白被折叠
#     · 连续 IFS 空白被压缩成一个
#   而 KV 的 value 是个 JSON 字符串字面量（`"https://..."`），
#   实测 read 出来的结果是：
#     key=[loginLogo	"h]   val=[tp://127.0.0.1:18099/src.png"]
#   ⇒ key 里混进了 TAB 和半个引号 ⇒ 后续所有 case 判断全部落空
#   ⇒ **一个资源都没被本地化，且没有任何报错**（静默失效，最难查）。
#
#   ⇒ 正解：用 `cut` 按 TAB 切开第 1 个字段作为 key、其余整体作为 value。
#     cut 只做字节切分，不做任何空白折叠，行为完全可预测。
localize_external_media() {
    local kv="$1"
    local line key val url stem fname local_path changed=0

    [ -f "$kv" ] || return 1

    while IFS= read -r line || [ -n "$line" ]; do
        [ -z "$line" ] && continue
        # ---- 用 cut 切分：第 1 段是 key，其余整体是 value ----
        key=$(printf '%s' "$line" | cut -f1)
        val=$(printf '%s' "$line" | cut -f2-)
        [ -z "$key" ] && continue
        [ "$key" = "$line" ] && continue      # 没有 TAB ⇒ 不是 KV 行
        stem=$(media_local_stem "$key")
        [ -z "$stem" ] && continue
        # 只处理值是 JSON 字符串字面量的行
        case "$val" in
            '"'*'"') ;;
            *) continue ;;
        esac
        # 取出裸值（去掉首尾引号）
        url="${val#\"}"
        url="${url%\"}"
        # 只处理 http/https 外链
        case "$url" in
            http://*|https://*) ;;
            *) continue ;;
        esac
        fname=$(download_media_to_local "$url" "$stem")
        if [ $? -eq 0 ] && [ -n "$fname" ]; then
            local_path="/deskdata/fnhub/${fname}"
            # 用 awk 精确重写该行（key 里的正则特殊字符不用转义，比 sed 安全）
            if kv_replace_line "$kv" "$key" "\"$local_path\"" 2>/dev/null; then
                log_debug "外链资源已本地化：$key ← $url → $local_path"
                changed=1
            fi
        else
            log_debug "外链资源下载失败（保留原 URL）：$key ← $url"
        fi
    done < "$kv"

    [ "$changed" = "1" ] && return 0
    return 1
}

# 精确重写 KV 文件里某一行（key<TAB>value → key<TAB>新value）
#
# ⚠️ 为什么不用 sed：
#    sed 的 s|^\(${key}\)\t.*$| 里，key 若含正则特殊字符（. + * ? [ ] 等）
#    会被当作正则元字符解析；主题名/字段名里出现这些字符就会匹配错行。
#    awk 用「字符串精确比较」，没有这个问题。
#
# 参数: <KV 文件> <key> <新值（含引号的 JSON 字面量）>
kv_replace_line() {
    local kv="$1" key="$2" newval="$3"
    local tmp="${kv}.kvr.$$"
    awk -F'\t' -v k="$key" -v nv="$newval" '
        BEGIN { OFS="\t" }
        { if ($1 == k) { print k, nv; done=1 } else { print $1, $2 } }
        END { if (!done) exit 3 }
    ' "$kv" > "$tmp" 2>/dev/null
    local rc=$?
    if [ $rc -ne 0 ] || [ ! -s "$tmp" ]; then
        rm -f "$tmp" 2>/dev/null
        return 1
    fi
    # 条数必须一致（防止误删/误增行）
    local a b
    a=$(wc -l < "$kv" | tr -d ' ')
    b=$(wc -l < "$tmp" | tr -d ' ')
    if [ "$a" != "$b" ]; then
        rm -f "$tmp" 2>/dev/null
        return 1
    fi
    mv -f "$tmp" "$kv" 2>/dev/null || { rm -f "$tmp" 2>/dev/null; return 1; }
    return 0
}

ok() {
    local msg extra
    msg=$(json_escape "$1")
    extra="${2:-}"
    http_json "200 OK" "{\"success\":true,\"message\":\"${msg}\"${extra}}"
}

fail() {
    local msg
    msg=$(json_escape "$1")
    http_json "200 OK" "{\"success\":false,\"message\":\"${msg}\"}"
}

# ---------------------------------------------------------------------------
# apply_to_system —— 把配置真正应用到 fnOS 系统
#
# 背景：FnDesk 的「配置应用」动作（POST /api/update-data）会把资源落到
# /usr/trim/www/ 与还原点，但依赖 FnDesk 登录态。
# 我们独立实现这一段，避免依赖 FnDesk。
#
# 处理三处（顺序重要）：
#   1. RESTORE_ZIP  www.zip  ← 真正的还原源，必须先更新
#   2. RESTORE_TOW  tow/     ← www.zip 的工作副本
#   3. SYS_FNHUB  www/     ← 对外生效目录
#
# 资源清单（兜底）：fnhub.json + loginBackground.png / loginLogo.png /
#           deviceLogo.png / desktopWallpaper.jpg / webFavicon.png
#
# ⚠️ 这只是「配置读不出来时」的兜底。
#    正常路径是 resolve_apply_list() —— 从配置里解析「实际引用的文件名」，
#    否则前端新上传的图片（文件名带 fnhub_ 前缀）永远不在清单里，
#    点「应用到系统」时根本不会被同步到系统侧。
# ---------------------------------------------------------------------------
APPLY_RESOURCES="fnhub.json loginBackground.png loginLogo.png deviceLogo.png desktopWallpaper.jpg webFavicon.png"

# 配置里哪些 key 指向图片资源（值形如 /deskdata/fnhub/xxx.png）
RESOURCE_FIELDS="loginBackground loginLogo deviceLogo desktopWallpaper webFavicon"

# ---------------------------------------------------------------------------
# 资源源解析 —— 决定「哪个文件会被应用到系统」
#
# 背景（2026-11-11 实测修复）：
#   原实现把资源源硬编码为 FnDesk 目录（${FND_SHARE}/fnhub/），
#   导致个性化中心自己上传/导入的图片永远不会被应用——
#   点「应用到系统」时，落到系统的仍是 FnDesk 那套文件。
#
# 现在按优先级依次查找，找到第一个就用它：
#   1) 本应用的 fnhub/          ← 用户在界面上编辑/预览的主副本（最高优先）
#   2) 本应用的 upload/fnhub/   ← 从 FnDesk 导入 / 上传的副本
#   3) 本应用的 lib/fnhub/       ← 主题库缓存
#   4) FnDesk 的 fnhub/          ← 回落：FnDesk 原有的资源
#
# ⚠️ 顺序为什么是这样（2026-11-11 实测）：
#   导入时资源会同时落在 fnhub/ 和 upload/fnhub/，两者内容相同，
#   所以 MD5 校验一直看不出问题。但一旦用户在界面上改了图（差异标记法验证），
#   排在前面的 upload/ 旧副本就会把新改的盖掉 —— 表现为「改了没反应」。
#   用户编辑的落点是 fnhub/，所以它必须排第一。
#
# fnhub.json 特殊：优先用本应用自己的配置（这才是用户在个性化中心里改的），
# 找不到才回落 FnDesk 的。
# ---------------------------------------------------------------------------
resolve_resource_src() {
    local name="$1"
    if [ "$name" = "fnhub.json" ]; then
        if [ -f "${CFG_FILE}" ]; then printf '%s' "${CFG_FILE}"; return 0; fi
        if [ -f "${FND_CFG}" ]; then printf '%s' "${FND_CFG}"; return 0; fi
        return 1
    fi
    local p
    for p in "${DATA_DIR}/fnhub/${name}" \
             "${UPLOAD_DIR}/fnhub/${name}" \
             "${UPLOAD_DIR}/${name}" \
             "${LIB_DIR}/fnhub/${name}" \
             "${FND_SHARE}/fnhub/${name}"; do
        if [ -f "$p" ]; then printf '%s' "$p"; return 0; fi
    done
    return 1
}

# ---------------------------------------------------------------------------
# 从配置里解析「实际要应用的资源文件名」
#
# 背景（2026-11-11 实测）：
#   原实现用硬编码清单 APPLY_RESOURCES（loginLogo.png 等固定名），
#   但前端上传的图会存成 fnhub_loginLogo_xxx.png 并把配置里的
#   loginLogo 字段改成这个新文件名 —— 新文件不在固定清单里，
#   于是点「应用到系统」时它永远不会被同步到系统侧，
#   表现为「上传了新图，系统还是旧图」。
#
# 现在改为：从 fnhub.json 里读出各资源字段的**实际文件名**，
# 拼成最终清单；读不到的字段再退回固定清单兜底。
# ---------------------------------------------------------------------------
resolve_apply_list() {
    local list="fnhub.json"
    local f name
    for f in $RESOURCE_FIELDS; do
        name=""
        # 配置值形如 "/deskdata/fnhub/loginLogo.png" → 取 basename
        if [ -f "${CFG_FILE}" ]; then
            name=$(json_get_str "${CFG_FILE}" "$f" 2>/dev/null)
            if [ -n "$name" ]; then
                name=$(basename "$name")
            fi
        fi
        # 配置里没有 / 字段为空 → 退回固定名
        if [ -z "$name" ]; then
            case "$f" in
                loginBackground)     name="loginBackground.png" ;;
                loginLogo)           name="loginLogo.png" ;;
                deviceLogo)          name="deviceLogo.png" ;;
                desktopWallpaper)    name="desktopWallpaper.jpg" ;;
                webFavicon)          name="webFavicon.png" ;;
            esac
        fi
        [ -z "$name" ] && continue
        # 去重
        case " $list " in
            *" $name "*) ;;
            *) list="$list $name" ;;
        esac
    done
    printf '%s' "$list"
}

# 判断当前 CGI 是否以 root 身份运行（fnOS 的 config/privilege 声明 run-as: root）
is_root() {
  [ "$(id -u 2>/dev/null || echo 0)" = "0" ]
}

# ---------------------------------------------------------------------------
# apply_index_html —— 把「网站标题 / 描述」写进 fnOS 桌面页 index.html
#
# 背景（2026-11-10 实测，用户反馈「配置了网站标题但实际没变化」）：
#   fnOS 的 index.html 里，标题是**写死的字面量**，不是从 fnhub.json 读的：
#
#     <title>飞牛 fnOS</title>                                  ← 静态标题
#     <meta property="og:title" content="Stone‘s Wish">        ← 字面量
#     <meta property="og:site_name" content="Stone‘s Wish">    ← 字面量
#     document.title="Stone‘s Wish"                            ← 字面量（JS 改写）
#
#   那段 JS 是 FnDesk 魔改时写进去的：
#     window.addEventListener('load',()=>{const e=['5ddd.com','fnos.net'],
#       h=location.hostname,m=!e.some(d=>h.includes(d));
#       m&&setTimeout(()=>{document.title="Stone‘s Wish"},500)})
#
#   也就是说：**只改 fnhub.json 的 appTitle 对浏览器标签页标题没有任何影响**，
#   除非同时改写 HTML 里的这几处字面量。
#
#   ⚠️ 其中 <title> 是「首屏」标题（浏览器标签页立即显示的就是它），
#      og:title / document.title 只影响分享卡片和 JS 延迟改写。
#      2026-11-11 补上了 <title> 的替换，避免首屏仍显示「飞牛 fnOS」。
#
# 本函数：从配置取 appTitle / appTitle2 / web_desc，
#         改写 index.html 中的对应字面量，然后三处同改（zip / tow / www）。
#
# ⚠★ 调用时机：本函数会写 /usr/trim/www/index.html → 触发 fnOS nginx 停启重建。
#    所以**绝不能**在 CGI 主进程输出 HTTP 响应之前调用它
#    （否则 nginx 重启会把当前连接切断 → 浏览器 "Failed to fetch"）。
#    现在的做法是：主进程只回响应，真正写入由 apply_worker.sh 在独立后台进程里做。
# ---------------------------------------------------------------------------
# 把字符串安全地嵌进 JS 字符串字面量（转义引号、反斜杠、换行）
js_escape() {
    local s=$1
    s=${s//\\/\\\\}
    s=${s//\'/\\\'}
    s=${s//\"/\\\"}
    s=${s//$'\n'/\\n}
    s=${s//$'\r'/\\r}
    printf '%s' "$s"
}

# 把字符串安全地嵌进 HTML 属性值（转义 & " < >）
#
# ⚠️ bash 的 ${var//pat/repl} 里，repl 中的 & 会被解释为「匹配的文本」，
#    所以 ${s//&/\&amp;} 实测会变成 \&amp;（多一个反斜杠）。
#    正确写法是用带引号的字符串做替换值（bash 不会把 & 当锚点）：
#      ${s//&/"&amp;"}
html_escape() {
    local s=$1
    s=${s//&/"&amp;"}
    s=${s//\"/"&quot;"}
    s=${s//</"&lt;"}
    s=${s//>/"&gt;"}
    printf '%s' "$s"
}

# 把字符串安全地嵌进 sed 的**替换串**
#
# ⚠️ sed 的替换串里 & 有特殊含义（表示「整个匹配」），
#    所以转义后的实体（&quot; &amp; &lt; &gt;）必须再把 & 转义成 \&，
#    否则替换结果会被截断（实测："My \"Home\"" 只留下 "My "）。
#    同时替换串里的 / 也要转义（这里用 # 作分隔符，主要防 & 和 #）。
# 把字符串安全地嵌进 sed 的**替换串**
#
# ⚠️ sed 替换串里有两个特殊字符：
#    &  → 表示「整个匹配」，必须转义成 \&
#    \  → 表示反向引用（\1 \n 等），必须转义成 \\
#    另外分隔符 # 也要转义
#
# ⚠️ 但「是否要转义 \」取决于值来自哪里：
#    - HTML 属性值：经过 html_escape 后含 &quot; &amp; 等实体，
#      这些实体里没有 \，所以 \\ 的转义是多余的但无害（实体不含 \）。
#    - JS 字面量：js_escape 已经产出 \" 这样的 JS 转义，
#      这时如果再把 \ 转义成 \\，sed 输出会变成 \\\" —— JS 语义就错了。
#      实测 \ 在 sed 替换串里后跟普通字符（如 \"）时是安全的，
#      只有 \1 \n 这类反向引用才需要转义。
#
# 所以这里只转义 & 和 #，不动 \。JS 与 HTML 两条路径都能正确输出。
sed_repl_escape() {
    local s=$1
    # ⚠️ sed 替换串里有两个特殊字符：
    #    &  → 表示「整个匹配」，必须转义成 \&
    #    \  → 会被吃掉（\" 变成 "），必须转义成 \\，让 sed 输出 \
    #    另外分隔符 # 也要转义
    #
    # ⚠️ 顺序很重要：
    #    1) 先把 \ 转义成 \\（否则 js_escape 产出的 JS 转义 \" 会丢反斜杠）
    #    2) 再把 & 转义成 \&（这一步会引入新的 \，不能再回头转义）
    #    3) 最后转义分隔符 #
    s=${s//\\/\\\\}
    s=${s//&/"\\&"}
    s=${s//#/\\#}
    printf '%s' "$s"
}

# 读取配置里的字符串值（正确处理转义引号）
#
# ⚠️ 不用 json_get_str：它的 sed 正则 `\"\\([^\"]*\\)\"` 遇到值里有转义引号
#    （\"）时会提前截断（实测 "My \"Home\"" 只取到 "My \"）。
#    json_tool.awk 的 parse 模式是逐字符扫描，能正确处理。
#
# 用法: json_get_str_safe <file> <key>     → 输出去掉外层引号的原始值
json_get_str_safe() {
    local file=$1 key=$2
    [ -f "$file" ] || return 1
    awk -f "${UI_DIR}/json_tool.awk" -v mode=parse "$file" 2>/dev/null \
    | awk -F'\t' -v k="$key" '
        $1 == k {
            v = $2
            # 去掉 JSON 字面量的外层引号，并解开转义
            if (v ~ /^".*"$/) {
                v = substr(v, 2, length(v) - 2)
                gsub(/\\"/, "\"", v)
                gsub(/\\\\/, "\\", v)
                gsub(/\\n/, "\n", v)
                gsub(/\\r/, "\r", v)
                gsub(/\\t/, "\t", v)
            }
            print v
            exit
        }'
}

# 改写一份 index.html 副本里的标题/描述字面量
# 参数: <html 文件路径>
# 依赖: 配置里的 appTitle / appTitle2 / web_desc
rewrite_index_html() {
    local html="$1"
    [ -f "$html" ] || return 1

    local title title2 desc favicon
    title=$(json_get_str_safe "${CFG_FILE}" "appTitle" 2>/dev/null)
    title2=$(json_get_str_safe "${CFG_FILE}" "appTitle2" 2>/dev/null)
    desc=$(json_get_str_safe "${CFG_FILE}" "web_desc" 2>/dev/null)
    favicon=$(json_get_str_safe "${CFG_FILE}" "webFavicon" 2>/dev/null)

    # ⚠️ v1.2.47 修复：原顺序是「appTitle 空 → 直接 return 1」，把下一行的
    #   「退回 appTitle2」变成了死代码 ⇒ 只要 appTitle 为空，apply_index_html
    #   就整体失败 ⇒ index.html 拿不到运行时脚本标签 ⇒ 桌面端个性化全失效。
    #   正确顺序：先退回 appTitle2，两个都空才算无标题可用。
    if [ -z "$title" ]; then
        # appTitle 为空时退回 appTitle2
        title="$title2"
    fi
    # ⚠️ 两个都空时**不能**直接失败 —— 标题只是锦上添花，
    #   而这一段还负责注入 fnhub-runtime.js / fnhub-login.js 的
    #   <script> 标签（桌面端个性化的加载入口）⇒ 失败 = 功能不可用。
    #   改为用占位标题继续，让脚本标签照常注入。
    if [ -z "$title" ]; then
        title="飞牛 fnOS"
        log_debug "rewrite_index_html: 配置里 appTitle / appTitle2 都为空，使用默认标题"
    fi

    local jt ht hd
    jt=$(js_escape "$title")
    ht=$(sed_repl_escape "$(html_escape "$title")")
    hd=$(sed_repl_escape "$(html_escape "$desc")")
    # JS 替换串里的 & 同样要转义
    jt=$(sed_repl_escape "$jt")

    # ---- favicon / og:image 指向的应该是「网页 favicon」，不是「设备 LOGO」----
    #
    # 背景（2026-11-11 取证）：
    #   fnOS 的 index.html 里写死的是
    #     <link rel="icon" href="/deskdata/fnhub/deviceLogo.png?v=...">
    #     <meta property="og:image" content="/deskdata/fnhub/deviceLogo.png">
    #   而配置里有两个独立字段：
    #     webFavicon  → 网页 favicon（浏览器标签页图标）
    #     deviceLogo  → 设备 LOGO（登录页/桌面用）
    #   FnDesk 自己也是靠正则替换这两个标签来改 favicon 的。
    #   ⇒ 不改的话，用户在「网页 favicon」里换了图，浏览器标签页仍是旧的设备 LOGO。
    local fav_attr=""
    if [ -n "$favicon" ]; then
        # favicon 是路径（/deskdata/fnhub/xxx.png），不含 HTML 实体，
        # 直接做 sed 替换串转义即可（& \ # 三个特殊字符）。
        fav_attr=$(sed_repl_escape "$favicon")
    fi

    local tmp="${html}.rw.$$"
    # 用 sed 逐处替换。HTML 是单行长文本，sed 的 s/// 处理单行足够。
    #
    # ⚠️ <title> 标签也必须一起改：
    #   浏览器标签页首屏显示的是 <title>，而不是 og:title。
    #   fnOS 桌面页写死的是 <title>飞牛 fnOS</title>，
    #   只有 og:title / document.title 被改 → 首屏仍显示「飞牛 fnOS」，
    #   要等 500ms 后 JS 改写才变成用户配置的标题。
    #   所以这里把 <title> 也纳入替换范围。
    sed \
      -e "s#<title>[^<]*</title>#<title>${ht}</title>#g" \
      -e "s#<meta property=\"og:title\" content=\"[^\"]*\">#<meta property=\"og:title\" content=\"${ht}\">#g" \
      -e "s#<meta property=\"og:site_name\" content=\"[^\"]*\">#<meta property=\"og:site_name\" content=\"${ht}\">#g" \
      -e "s#<meta property=\"og:description\" content=\"[^\"]*\">#<meta property=\"og:description\" content=\"${hd}\">#g" \
      -e "s#document\.title=\"[^\"]*\"#document.title=\"${jt}\"#g" \
      "$html" > "$tmp" 2>/dev/null

    # favicon 单独一轮（需要配置值，可能为空）
    if [ -n "$fav_attr" ]; then
        sed \
          -e "s#<link rel=\"icon\" href=\"[^\"]*\">#<link rel=\"icon\" href=\"${fav_attr}\">#g" \
          -e "s#<meta property=\"og:image\" content=\"[^\"]*\">#<meta property=\"og:image\" content=\"${fav_attr}\">#g" \
          "$tmp" > "$tmp.fav" 2>/dev/null
        if [ -s "$tmp.fav" ]; then
            mv -f "$tmp.fav" "$tmp"
        else
            rm -f "$tmp.fav" 2>/dev/null
        fi
    fi

    [ -s "$tmp" ] || { rm -f "$tmp"; return 1; }

    # ---- 注入 FnHub 运行时脚本 ----
    #
    # 为什么需要（2026-11-13 取证）：
    #   fnOS 原生代码里**根本没有** fnhub.json 的消费端
    #   （实测纯净基线 raw/assets/ 里 '/deskdata/fnhub' 出现 0 次）。
    #   桌面壁纸、隐藏登录框名字、图标排序、点击音效、任务栏置底、
    #   隐藏系统图标这些项在原生里没有任何消费端 ——
    #   它们原本由 FnDesk 的 fndesk.js 实现，而该脚本已被彻底清理。
    #   ⇒ 必须自己注入等价实现。
    #
    # 两个脚本的分工（v4 架构）：
    #   fnhub-runtime.js → 桌面侧（壁纸/音效/任务栏/图标）
    #   fnhub-login.js    → 登录页侧（LOGO/背景/卡片样式/标题/设备LOGO）
    #
    # ★ v1.2.54 方案 B：注入脚本名**彻底改名**（fnstyle-* → fnhub-*）。
    #   ⇒ 必须同时做三件事，缺一不可：
    #     ① 注入新名标签；
    #     ② **剥离 index.html 里的旧名标签**（带 ?v= 与裸标签都要剥）；
    #     ③ **删除 www/ 里的旧名文件**（见 cleanup_legacy_runtime）。
    #   ⚠️ 只做 ① 而不做 ②③ ⇒ 旧 fnstyle-*.js 残留且仍被引用
    #     ⇒ **新旧两份同时注入** ⇒ 事件处理器重复绑定 + 样式打架
    #     ⇒ 桌面个性化表现不稳定。
    #
    # ⚠️ 关键：两个脚本都放在 /assets/ **之外**（www 根目录）。
    #   因为 fnOS 对 /assets/* 下发 "max-age=1209600, immutable"，
    #   而这些脚本需要能随版本更新被浏览器重新拉取。
    #
    # 注入位置：<title> 之前 —— 先于主包加载，以便尽早监听 DOM 变化。
    #
    # ⚠️ v13b：script 标签带内容指纹 ?v=<md5>。
    #   原因（2026-11-13 用户实测「升级后没生效」）：runtime 响应头只有 etag、
    #   没有 cache-control，浏览器按启发式策略缓存；裸 URL 的文件内容变了
    #   页面也感知不到。带上 ?v=<md5> 后内容一变 URL 就变 ⇒ 任何一次页面
    #   加载（无需强刷）都必然拉到最新文件。
    #   幂等：先删掉旧标签（带或不带 ?v= 都算旧），再插入带新指纹的标签。
    # ★ v1.2.54 方案 B：**先剥离旧名标签**（fnstyle-runtime.js / fnstyle-login.js）
    #   —— 旧标签在老板系统里存在（v1.2.53 之前注入的），
    #   而旧脚本文件也会被 cleanup_legacy_runtime 删除
    #   ⇒ 不剥离就是「标签指向已删除文件」⇒ 浏览器 404 + 新旧两份并存风险。
    #   剥离两种形态：带 ?v=<md5> 指纹的、裸的。
    for legacy_src in fnstyle-runtime.js fnstyle-login.js; do
        sed -E -e "s#<script src=\"\./${legacy_src}\?v=[0-9a-f]+\"></script>##" \
               -e "s#<script src=\"\./${legacy_src}\"></script>##" \
               "$tmp" > "$tmp.lg" 2>/dev/null
        # ⚠️ 用退出码判断 sed 是否成功（不能用 `-s` 判断非空）：
        #   若 index.html 里只有那一个旧标签，剥离后内容为空 ⇒ `-s` 为假
        #   ⇒ 剥离被丢弃 ⇒ 旧标签仍留着。
        if [ $? -eq 0 ] && [ -f "$tmp.lg" ]; then
            mv -f "$tmp.lg" "$tmp"
        else
            rm -f "$tmp.lg" 2>/dev/null
        fi
    done

    for runtime_src in fnhub-runtime.js fnhub-login.js; do
        local src_file="${UI_DIR}/static/js/${runtime_src}"
        local rt_ver=""
        if [ -f "$src_file" ] && command -v md5sum >/dev/null 2>&1; then
            rt_ver="$(md5sum "$src_file" 2>/dev/null | awk '{print $1}')"
        fi
        # 🔴🔴🔴 2026-12-13 修复：指纹拿不到时**不得用裸标签覆盖已有标签**。
        #   实机症状（容器内复现 / md5sum 或源文件不可用时）：
        #     原生 index.html 里的 <script src="./fnstyle-runtime.js?v=<md5>">
        #     被 sed 删掉，再插入裸标签 <script src="./fnstyle-runtime.js">；
        #     ⇒ URL 不变 ⇒ 浏览器继续用旧缓存 ⇒ 「升级后桌面个性化没生效」
        #     （内容其实已更新，浏览器拿不到）。
        #   实测还观察到 index.html 里同时出现 3 个 fnhub 标签
        #   （runtime?v= + login?v= + 裸 login.js）⇒ 标签堆积、重复执行。
        #
        #   ⇒ 策略：**保留原有带指纹的标签，一个字节都不动**。
        #      只有在能算出指纹、或 html 里本来就没有该标签时，才注入。
        if [ -z "$rt_ver" ]; then
            # 已有带 ?v= 的标签 ⇒ 保持原样（指纹仍能破除缓存）
            if grep -q "src=\"\./${runtime_src}?v=" "$tmp" 2>/dev/null; then
                log_debug "rewrite_index_html: ${runtime_src} 指纹不可用，保留原有带 ?v= 标签"
                continue
            fi
            # 已有裸标签 ⇒ 也保持原样，避免引入「无指纹裸标签」这种弱引用
            if grep -q "src=\"\./${runtime_src}\"" "$tmp" 2>/dev/null; then
                log_debug "rewrite_index_html: ${runtime_src} 指纹不可用，保留原有裸标签"
                continue
            fi
            log_debug "rewrite_index_html: ${runtime_src} 指纹不可用且无既有标签，注入裸标签"
        fi
        local runtime_tag="<script src=\"./${runtime_src}\"></script>"
        if [ -n "$rt_ver" ]; then
            runtime_tag="<script src=\"./${runtime_src}?v=${rt_ver}\"></script>"
        fi
        # 先删除旧标签（v13b 前 = 裸 src；v13b 后 = 带 ?v=<md5>）
        sed -E -e "s#<script src=\"\./${runtime_src}\?v=[0-9a-f]+\"></script>##" \
               -e "s#<script src=\"\./${runtime_src}\"></script>##" \
               "$tmp" > "$tmp.rt2" 2>/dev/null
        if [ -s "$tmp.rt2" ]; then
            mv -f "$tmp.rt2" "$tmp"
        else
            rm -f "$tmp.rt2" 2>/dev/null
        fi
        # 再在 <title> 前插入新标签
        sed -e "s#<title>#${runtime_tag}<title>#" "$tmp" > "$tmp.rt" 2>/dev/null
        if [ -s "$tmp.rt" ]; then
            mv -f "$tmp.rt" "$tmp"
        else
            rm -f "$tmp.rt" 2>/dev/null
        fi
    done

    # mv 会用临时文件权限取代目标权限 → 先 chmod
    chmod 644 "$tmp" 2>/dev/null
    mv -f "$tmp" "$html"
    return 0
}

# 把改写后的 index.html 同步到三处（zip 源 / tow 副本 / www 生效目录）
#
# 🔴🔴🔴 v1.2.47 根因修复：**必须等 nginx 重建空窗期结束**。
#
# 根因（2026-12-13 实机取证，老板反馈「升级后除了登录页，其他个性化配置都没下发」）：
#   fnOS 的 ngx_http_trim_recover 在 www/ 任何文件被改动时：
#       stop nginx → 从 www.zip 重建整个 www/ → start nginx
#   实测（200ms 采样，容器挂载宿主 www/）：**重建期间整个 www/ 目录被清空**，
#   index.html / fnhub-runtime.js / fnhub-login.js **全部消失约 3 秒**。
#
#   apply_to_system 的执行顺序：
#       第 0 步 apply_style_overrides  写 zip → 触发重建（空窗开始）
#       第 1 步 stage_zip_resources    写 zip → 触发重建
#       第 2 步 apply_index_html       ← ⚠️ 正好撞在空窗里
#   ⇒ 旧代码第 1161 行 `[ -f "$src_html" ] || return 2` 直接失败，
#     **index.html 从未被注入 <script src="./fnhub-runtime.js">** ⇒
#     桌面端个性化（壁纸/音效/图标/任务栏）**全部不生效**；
#     而登录页走**独立脚本** fnhub-login.js（由 apply_style_overrides 单独部署）
#     ⇒ 登录页正常 ⇒ 完全吻合老板「除了登录页被下发，其他都没有」的现象。
#
#   ⚠️ 更糟的是它**静默失败**：`if apply_index_html; then ... fi` 没有 else，
#     既不记日志也不计入 failed ⇒ 下发日志报「生效 10 / 失败 0」**假绿**
#     （手动 apply 报「生效 11」，差的正好是 index.html 这一项）。
#
# 修复：
#   ① 等 www/index.html 重新出现（最长 30s）—— 覆盖重建空窗期；
#   ② 仍失败时记日志（log_debug）+ 返回非 0 ⇒ 不再假绿。
# =========================================================================
# ★★★ v1.2.65（方案 B）：www/ 落盘合并 —— 整条 apply 只触发**一次** nginx 重建
# =========================================================================
# 🔴🔴🔴 实测（老板 NAS 2026-12-15 debug.log，一次 apply 共 13 秒）：
#   20:43:18  apply_one_resource 写 www/       → 重建①
#   20:43:22  apply_index_html 等「重建完成（3s）」
#   20:43:22  deploy_runtime 写 www/ 6 处      → 重建②
#   20:43:29  三件套复查等「重建完成（4s）」    → 重建③
#   ⇒ **13 秒里 10 秒是 3 次重建，真正写文件只占 3 秒。**
#
# 根因：fnOS 的 ngx_http_trim_recover 用 inotify 盯 /usr/trim/www/，
#   任何写入都会 stop nginx → 从 www.zip 重建整个 www/ → start。
#   而 apply 的每一步都顺手写一次 www/ ⇒ 每步各引发一次重建。
#
# 改法：管线里**一次都不写 www/**，只写 www.zip + tow/（这两处不在监控目录，
#   不触发重建）；所有要落到 www/ 的路径登记进清单，收尾一次性落盘
#   ⇒ 只触发一次重建。落盘后仍由 verify_and_repair_triple 做最终一致性校验。
#
# ⚠️ 降级开关 FNHUB_APPLY_WWW_BATCH=0 ⇒ 退回「每步即时写 www/」的老路径。
#   老路径正是 v1.2.47 出假绿事故那条，保留它以便线上出问题时一键回退。
# =========================================================================
WWW_DEFER="${FNHUB_APPLY_WWW_BATCH:-1}"
WWW_PENDING=""

# 登记一个待落盘路径（相对 $SYS_WWW / $RESTORE_TOW 的同一套相对路径）。
# 以 "!" 开头 = 待删除。
www_pending_add() {
    [ "$WWW_DEFER" = "1" ] || return 1
    case " $WWW_PENDING " in
        *" $1 "*) return 0 ;;
    esac
    WWW_PENDING="$WWW_PENDING $1"
    return 0
}

www_pending_del() {
    www_pending_add "!$1"
}

# 一次性把待落盘清单从 tow/ 同步到 www/（**最多触发一次 nginx 重建**）。
#
# 🔴🔴🔴 v1.2.65 关键认识：不能写成「一轮 cp 到底」。
#
#   fnOS 的 ngx_http_trim_recover 用 inotify 盯 www/：**第一次**写入就
#   stop nginx → 从 www.zip 重建整个 www/ → start。重建期间 www/ 被清空
#   约 3 秒 ⇒ 这一轮里后面的每一个 cp 都会打在空目录上失败。
#   所以必须做成「多轮自校正」：每轮把还没对齐的条目补一遍，直到全部对齐
#   —— 重建结束后 www/ 是从**已更新的 zip** 重建出来的，
#   内容与 tow/ 逐字节相同 ⇒ `cmp -s` 直接通过 ⇒ 一轮就收工。
#
#   ⚠️ 这也意味着：重建才是真正的落盘机制，cp 只是「触发器 + 兜底」
#      （万一这台机器的 inotify 没生效，cp 本身就完成了落盘）。
#
# 返回 0 = 清单里每一项都已对齐；1 = 多轮后仍有残留（调用方计入 failed）。
www_flush() {
    [ "$WWW_DEFER" = "1" ] || return 0
    if [ -z "$WWW_PENDING" ]; then
        log_debug "www_flush：无待落盘文件 ⇒ 不触发重建"
        return 0
    fi
    local round=0 max_round=5
    local rel src dst pend
    while [ "$round" -lt "$max_round" ]; do
        round=$((round + 1))
        # 等 www/ 从重建空窗期恢复（第一轮写入后可能立刻就空窗了）
        local w=0
        while [ ! -d "$SYS_WWW" ]; do
            if [ "$w" -ge 30 ]; then
                log_debug "www_flush：www/ 目录持续不存在（重建未恢复），放弃落盘"
                return 1
            fi
            sleep 1
            w=$((w + 1))
        done
        pend=""
        for rel in $WWW_PENDING; do
            case "$rel" in
                '!'*)
                    # 待删除项：重建不会删「zip 里没有的旧文件」（它只覆盖不清理）
                    # ⇒ 必须显式删。删失败就留到下一轮。
                    rel="${rel#!}"
                    [ -f "$SYS_WWW/$rel" ] || continue
                    rm -f "$SYS_WWW/$rel" 2>/dev/null || pend="$pend !$rel"
                    continue
                    ;;
            esac
            src="$RESTORE_TOW/$rel"
            dst="$SYS_WWW/$rel"
            if [ ! -f "$src" ]; then
                # tow/ 里没有 ⇒ 无从落盘。这属于「上游没写成功」，
                # 不是本函数的错，但必须可见（否则又是假绿）。
                log_debug "www_flush：tow/ 里没有 $rel，无法落盘"
                continue
            fi
            # 已经逐字节一致 ⇒ 不用再写（重建后必然走到这个分支）
            if [ -f "$dst" ] && cmp -s "$src" "$dst" 2>/dev/null; then
                continue
            fi
            mkdir -p "$(dirname "$dst")" 2>/dev/null
            if cp -f "$src" "$dst" 2>/dev/null; then
                chmod 644 "$dst" 2>/dev/null
                continue
            fi
            pend="$pend $rel"
        done
        if [ -z "$pend" ]; then
            log_debug "www_flush：清单全部对齐（第 ${round} 轮；共 $(printf '%s' "$WWW_PENDING" | wc -w | tr -d ' ') 项）"
            return 0
        fi
        # 有残留 ⇒ 大概率重建正在跑 ⇒ 等它恢复后再补一轮
        log_debug "www_flush：第 ${round} 轮仍有未落盘条目:${pend}"
        sleep 2
    done
    log_debug "www_flush：${max_round} 轮后仍未完全落盘:${pend}"
    return 1
}

apply_index_html() {
    local src_html="${SYS_WWW}/index.html"
    local tow_html="${RESTORE_TOW}/index.html"

    # ★★★ v1.2.65 批量落盘：读**tow/** 的基线，不读 www/
    #
    # 🔴 老逻辑先死等 www/index.html 回来（最多 30s），因为前一步写 www/ 会
    #    触发重建。可我们本来就不该在前一步写 www/ —— 那 30s 是在等自己造的
    #    空窗期。改为读 tow/（工作副本，与 zip 同源）后，这段等待彻底消失。
    #    实测这一段原来是 3s（20:43:22「等待 nginx 重建完成（3s）」）。
    #
    # ⚠️ tow/ 里没有时从 www.zip 取一份（zip 是唯一还原源，一定最新）。
    #    取不到 ⇒ 返回失败，绝不拿 www/ 里可能过期的内容凑数。
    if [ "$WWW_DEFER" = "1" ]; then
        if [ ! -f "$tow_html" ]; then
            mkdir -p "$RESTORE_TOW" 2>/dev/null
            if [ -f "$RESTORE_ZIP" ] && command -v unzip >/dev/null 2>&1; then
                unzip -p "$RESTORE_ZIP" index.html > "$tow_html" 2>/dev/null || \
                    rm -f "$tow_html" 2>/dev/null
            fi
        fi
        if [ -f "$tow_html" ]; then
            src_html="$tow_html"
            log_debug "apply_index_html: 基线取 tow/index.html（不读 www/，不触发重建）"
        else
            log_debug "apply_index_html: tow/ 与 www.zip 都取不到 index.html，放弃"
            return 2
        fi
    else
        # ---- ① 等 nginx 重建空窗期结束（www/index.html 消失 → 重建完成 → 回来）----
        local waited=0
        while [ ! -f "$src_html" ]; do
            if [ "$waited" -ge 30 ]; then
                log_debug "apply_index_html: 等待 www/index.html 重建超时（${waited}s），放弃"
                return 2
            fi
            [ "$waited" -eq 0 ] && log_debug "apply_index_html: www/index.html 处于 nginx 重建空窗期，等待恢复…"
            sleep 1
            waited=$((waited + 1))
        done
        [ "$waited" -gt 0 ] && log_debug "apply_index_html: 等待 nginx 重建完成（${waited}s）"
    fi

    # 先在一份临时副本上改动（v1.2.65：源可能是 tow/，不再是 www/）
    local work="/tmp/.fnhub_html.$$"
    cp -f "$src_html" "$work" 2>/dev/null || {
        log_debug "apply_index_html: 复制 www/index.html 到临时文件失败"
        return 1
    }
    if ! rewrite_index_html "$work"; then
        log_debug "apply_index_html: rewrite_index_html 失败（配置里的 appTitle 为空或 sed 失败）"
        rm -f "$work"
        return 1
    fi

    # 1) zip 源（真正的还原源，必须先更新）
    #
    # ⚠️ v1.2.47：zip 写入失败必须**可见**。
    #   旧代码 `2>/dev/null` 把 zip 的错误全部吞掉 ⇒ zip 没更新也照样往下走，
    #   最终 nginx 从**旧 zip** 重建 www/ ⇒ 刚写的内容 1 秒后消失，
    #   而下发日志照样报「✓」（假绿）。
    local zip_ok=0
    if [ -f "$RESTORE_ZIP" ] && command -v zip >/dev/null 2>&1; then
        local stage="/tmp/.fnhub_htmlzip.$$"
        rm -rf "$stage"
        mkdir -p "$stage" 2>/dev/null
        cp -f "$work" "$stage/index.html" 2>/dev/null
        if [ -f "$stage/index.html" ]; then
            if ( cd "$stage" && zip -q "$RESTORE_ZIP" "index.html" ) 2>/dev/null; then
                zip_ok=1
            else
                log_debug "apply_index_html: zip 写入 www.zip 失败（index.html 未更新到还原源）"
            fi
        else
            log_debug "apply_index_html: stage 目录里没有 index.html，zip 写入跳过"
        fi
        rm -rf "$stage"
    else
        log_debug "apply_index_html: www.zip 不存在或系统无 zip 命令，跳过还原源更新"
    fi
    # 2) 工作副本 tow/
    local tow_ok=0
    if [ -d "$RESTORE_TOW" ]; then
        cp -f "$work" "${RESTORE_TOW}/index.html" 2>/dev/null && tow_ok=1
    fi
    # 3) 生效目录 www/
    #
    # ★ v1.2.65 批量落盘：只登记，不写 www/（写 www/ 会触发重建，见上方说明）。
    # ⚠️ tow 都没写成功时不能登记 —— 否则 www_flush 会拿旧内容当新内容。
    if [ "$WWW_DEFER" = "1" ]; then
        if [ "$tow_ok" -ne 1 ]; then
            log_debug "apply_index_html: tow/ 写入失败，无法登记落盘"
            rm -f "$work"
            return 1
        fi
        www_pending_add "index.html"
    else
        cp -f "$work" "$src_html" 2>/dev/null
        chmod 644 "$src_html" 2>/dev/null
    fi
    [ -f "${RESTORE_TOW}/index.html" ] && chmod 644 "${RESTORE_TOW}/index.html" 2>/dev/null

    rm -f "$work"

    # 4) 延时复查已移到后台（spawn_restore_recheck）
    #
    # ⚠️ 竞态：sysrestore_service 每秒把 www.zip 的内容解压回 /usr/trim/www/。
    #    如果 zip 更新失败（或 zip 里有旧条目），刚写入的 www/index.html
    #    会被立刻还原成旧标题 —— 表现为「点了应用但没变化」。
    #
    #    之前是在这里 sleep 2 后前台复查，但这会让 /api/apply 总耗时超过 4 秒，
    #    是「Failed to fetch」的第二重风险（网关/浏览器等待超时）。
    #    现在改为：apply_to_system 返回响应后，由后台脚本延时 3 秒再复查一次。
    #    —— 响应立刻返回，HTML 在 3 秒内也会稳定下来。
    #
    # ⚠️ v1.2.47：zip 写失败 ⇒ 返回非 0（不再假绿）。
    #   只写 www/ 而 zip 没更新 ⇒ nginx 重建后立刻回退 ⇒ 桌面端脚本标签丢失。
    #   此时必须让 apply_to_system 把它计入 failed，而不是报「✓」。
    if [ "$zip_ok" -ne 1 ]; then
        return 3
    fi
    return 0
}

# ---------------------------------------------------------------------------
# 登录框样式（毛玻璃 / 透明度 / 位置）—— v4 运行时注入
#
# ⚠️⚠️ v4 架构变更（2026-11-13 血泪教训）：
#
#   【v3 的做法（已废弃）】
#     直接改写 assets/login-form-*.css，在末尾追加 .gradient-border 覆盖规则。
#     问题：**文件名不变，内容变了**。
#
#   【fnOS 的缓存契约 —— 关键】
#     /usr/trim/nginx/conf/conf.d/html_nocache.conf：
#         location ~ ^/assets/* {
#             add_header cache-control "max-age=1209600, immutable";
#         }
#     ⇒ 14 天 + immutable ⇒ 浏览器**连条件请求都不发**。
#
#   【v3 踩的坑（已决定性复现）】
#     违反 immutable 契约 ⇒ 浏览器 14 天内一直用旧版：
#       ① 换图/调位置后点「应用到系统」→ 页面毫无变化
#       ② 卸载 FnHub 后服务端已恢复纯净版 → 浏览器仍是旧版
#          ⇒ 表现为「登录页 LOGO 破图 + 卡片跑到 60vw + 背景变深蓝灰」
#     实测：注入 11/10 版 assets → LOGO naturalWidth 80→0、卡片 left 500→932
#
#   【为什么不能改 nginx】
#     `nginx -t` 会从**加密的** /usr/trim/share/.restore/ng.conf.zip
#     重建整个 /usr/trim/nginx/conf/ 目录
#     ⇒ 实测：写进 conf.d/*.conf 与 nginx.conf 的改动下次 nginx -t 就消失
#     ⇒ 这条路完全堵死。
#
#   【v4 的做法】
#     ① **完全不碰 /assets/ 下的任何文件**
#     ② 把 fnhub-login.js 部署到 www 根目录（**不在 /assets/ 下**）
#        —— 该路径不带 immutable 头，可被浏览器重新拉取
#     ③ 由 index.html 以 <script src="./fnhub-login.js"> 引入
#     ④ 脚本运行时用 DOM API 设置 LOGO / 背景 / 卡片样式 / 标题
#     ⇒ 不违反任何缓存契约；改配置刷新即生效；卸载后刷新即恢复原生
#
#   详细设计见同目录 apply_style_overrides.py 顶部注释。
# ---------------------------------------------------------------------------
apply_style_overrides() {
    local script="${UI_DIR}/apply_style_overrides.py"
    [ -f "$script" ] || { log_debug "样式改写脚本不存在: $script"; return 2; }
    command -v python3 >/dev/null 2>&1 || { log_debug "python3 不可用"; return 2; }

    # 配置源：本应用的 fnhub.json（用户在界面上改的）
    local cfg="${CFG_FILE}"
    [ -f "$cfg" ] || cfg="${FND_CFG}"
    [ -f "$cfg" ] || { log_debug "找不到 fnhub.json，跳过样式改写"; return 2; }

    local out
    # ★ v1.2.65 批量落盘：这一步是整条链路上**唯一还会写 www/ 的脏活**
    #   （部署 fnhub-login.js、给 index.html 插 <script> 标签、删旧名脚本）。
    #   🔴 它写 www/ 就触发重建 ①；后面所有步骤再写一次就是重建 ②③。
    #   ⇒ 改为把 **tow/ 当目标目录**传给它：
    #       · 它读写都发生在 tow/（与 zip 同源的工作副本，等价于 www/）
    #       · 它内部 sync_zip_tow(www=tow) 的 relpath 仍算得出正确 zip 条目
    #       · 它自己那步「同步 tow」退化成 tow→tow，无害
    #   ⇒ 全流程一次都不碰 www/，收尾 www_flush 统一落一次盘。
    #   ⚠️ 只有 tow 看起来是完整镜像（有 assets/ 且有 index.html）才敢这么做；
    #      否则退回老路径（直接对 www/ 操作）。
    local so_dir="$SYS_WWW"
    if [ "$WWW_DEFER" = "1" ] && [ -d "${RESTORE_TOW}/assets" ] && \
       [ -f "${RESTORE_TOW}/index.html" ]; then
        so_dir="$RESTORE_TOW"
        log_debug "样式改写：目标目录改用 tow/（避免触发 nginx 重建）"
    fi
    out=$(python3 "$script" "$so_dir" "$cfg" --log "${DATA_DIR}/style_override.log" 2>&1)
    local rc=$?
    if [ $rc -ne 0 ]; then
        log_debug "样式改写失败(rc=$rc): $(printf '%s' "$out" | tr '\n' ' ')"
        return 1
    fi
    # ★ 批量落盘：这一步动过的 www/ 侧路径必须登记，否则 www 会是旧内容
    if [ "$WWW_DEFER" = "1" ] && [ "$so_dir" = "$RESTORE_TOW" ]; then
        www_pending_add "fnhub-login.js"
        # index.html 由下一步 apply_index_html 覆盖改写并再次登记 ⇒ 这里不重复登记
        # 旧名注入脚本：这一步在 tow 侧删了，www 侧由 cleanup_legacy_runtime 登记删除
    fi
    # 逐行写进 debug.log，便于事后核对
    printf '%s' "$out" | while IFS= read -r line; do
        [ -n "$line" ] && log_debug "$line"
    done
    return 0
}

# ---------------------------------------------------------------------------
# apply_title_overrides —— 审计 assets 里的标题硬编码残留（v4）
#
# 背景（2026-11-11 三方取证，用户反馈「在飞牛页面显示的标题和
#       不在飞牛页面显示的标题不一样」）：
#
#   fnOS 桌面的标签页标题有 **三个** 写入方在互相覆盖：
#
#   ① index.html 的 <title> 字面量
#      由 apply_index_html() 改写（= 配置里的 appTitle）
#      ⇒ 首屏 / 未登录（登录页）显示这个
#
#   ② 桌面 SPA 主包 assets/index-*.js 里的 R3()
#      e?document.title=`Stone‘s Wish`:document.title=t
#      ⇒ **登录进桌面后，SPA 加载时把标题覆盖成硬编码字符串**
#      原始 fnOS 版本这里写的是 `${主机名} - ${品牌}`，
#      是 FnDesk 魔改时替换成了当年写死的值。
#      ⇒ 这就是「同一个站点两个标题」的根因。
#
#   ③ fndesk.js 的 visibilitychange 监听（FnDesk 的双标题语义）
#      ⇒ appTitle = 标签页可见时；appTitle2 = 切走时。
#      用户切标签页时标题会跳变，且 appTitle2 在本应用 UI 里没有输入框。
#
# ⚠️⚠️ v4 架构变更（2026-11-13 血泪教训）：
#   v3 曾在这里**改写 bundle**（assets/index-*.js）来把 ② 改成动态读取。
#   但 assets/* 是 immutable 的 ⇒ 浏览器 14 天不重拉 ⇒
#   「改了没反应」+「卸载后仍显示旧值」。
#
#   v4 改为：**标题统一由 fnhub-login.js 运行时接管**
#     · MutationObserver 监听 <title> 变化，原生 R3() 改了就改回来
#     · visibilitychange 时也维持配置值
#   ⇒ 完全不碰 assets/。
#
#   本函数现在只做**审计**：检查 assets/ 下是否还残留 FnDesk 时代的
#   标题硬编码，有则报告（提示从 raw/ 纯净基线回退）。
#
# ⚠⚠️ 绝不能改 bundle 的文件名：
#   bundle 被 193 个 chunk 以 from"./index-D1auxRov.js" 引用，
#   文件名里的 hash 是构建产物，改名 = 整个桌面白屏。
# ---------------------------------------------------------------------------
apply_title_overrides() {
    local script="${UI_DIR}/patch_title_overrides.py"
    [ -f "$script" ] || { log_debug "标题改写脚本不存在: $script"; return 2; }
    command -v python3 >/dev/null 2>&1 || { log_debug "python3 不可用"; return 2; }
    local out
    out=$(python3 "$script" "${SYS_WWW}" --log "${DATA_DIR}/title_override.log" 2>&1)
    local rc=$?
    if [ $rc -ne 0 ]; then
        log_debug "标题改写失败(rc=$rc): $(printf '%s' "$out" | tr '\n' ' ')"
        return 1
    fi
    printf '%s' "$out" | while IFS= read -r line; do
        [ -n "$line" ] && log_debug "$line"
    done
    return 0
}

# ---------------------------------------------------------------------------
# 资源缓存时间戳刷新（破浏览器缓存）
#
# ⚠️⚠️ 为什么必须有这一步（2026-11-13 实测取证）：
#
#   fnOS 原生 JS 里个性化图片的引用 URL 被 FnDesk 当年写死了固定时间戳：
#     /deskdata/fnhub/loginBackground.png?v=1794315021351
#   实测解码 = 2026-11-10 20:50:21（FnDesk 注入那一刻），是**常量**。
#
#   ⇒ 用户在 FnHub 里换了新图 → 服务端文件确实换了，
#     但浏览器请求的还是那个老 URL → 命中本地缓存 → 继续显示旧图。
#   ⇒ 表现就是「配置应用到系统没生效」，而 apply 日志全是绿的。
#
#   （fnhub.json 自身没这问题：主包 R3() 用的是动态时间戳。）
#
#   本步骤把 assets/*.js 里这些 ?v= 统一刷新为当前时间戳，
#   并同步到 tow/ 与 www.zip（还原源）三处。
#   详见同目录 patch_cache_bust.py 顶部注释。
# ---------------------------------------------------------------------------
apply_cache_bust() {
    local script="${UI_DIR}/patch_cache_bust.py"
    [ -f "$script" ] || { log_debug "缓存刷新脚本不存在: $script"; return 2; }
    command -v python3 >/dev/null 2>&1 || { log_debug "python3 不可用"; return 2; }
    local out
    # ⚠️ 必须用 export：在 $( ) 内做「VAR=x cmd」的前缀赋值，
    #    该变量不会出现在命令替换子进程的环境里（非交互式 shell 的行为）。
    #    之前写成 FNHUB_DATA_DIR="${DATA_DIR}" python3 ... 导致
    #    状态文件路径落到了 /tmp ⇒ 指纹永远读不到 ⇒ 缓存永不刷新。
    export FNHUB_DATA_DIR="${DATA_DIR}"
    export FNHUB_CFG_FILE="${CFG_FILE}"
    # ★ v1.2.65 批量落盘：脚本以「第一个参数」为**读源目录**（它只审计 + 记指纹，
    #   不改写 assets —— v4 起由 fnhub-login.js 运行时接管）。
    #   ⇒ 读源用 tow/ 比读 www/ 更对：tow/ 就是本次流程刚写好的工作副本，
    #     不会落在重建空窗期里（老路径实测要等 3s「assets 回来」）。
    #   ⚠️ tow 里没有 assets/ 时退回 www/（保守，绝不因此跳过这一步）。
    local bust_dir="$SYS_WWW"
    if [ "$WWW_DEFER" = "1" ] && [ -d "${RESTORE_TOW}/assets" ]; then
        bust_dir="$RESTORE_TOW"
    fi
    out=$(python3 "$script" "$bust_dir" --log "${DATA_DIR}/cache_bust.log" 2>&1)
    local rc=$?
    if [ $rc -ne 0 ]; then
        log_debug "缓存刷新失败(rc=$rc): $(printf '%s' "$out" | tr '\n' ' ')"
        return 1
    fi
    printf '%s' "$out" | while IFS= read -r line; do
        [ -n "$line" ] && log_debug "$line"
    done
    return 0
}

# ---------------------------------------------------------------------------
# 批量写入 www.zip（还原源）
#
# 背景（2026-11-11 实测）：
#   原实现里 apply_one_resource() 对**每个**资源都单独调一次
#   `zip -q "$RESTORE_ZIP" ...`。www.zip 有 45MB，每次 zip 都要重写整个归档，
#   8 个资源 = 8 次重写，既慢又让归档长时间处于「半更新」状态。
#
# 现在改为：把所有资源先 stage 到一个目录，最后**一次** zip 调用写完。
#
# 参数: <资源名列表（空格分隔）>
# 返回: 0=已写入（APPLY_ZIP_STAGED 指向 stage 目录）；1=未写入
# ---------------------------------------------------------------------------
stage_zip_resources() {
    local list="$1"
    local name src
    APPLY_ZIP_STAGED=""
    [ -f "$RESTORE_ZIP" ] || return 1
    command -v zip >/dev/null 2>&1 || return 1

    local stage="/tmp/.fnhub_zipstage.$$"
    rm -rf "$stage" 2>/dev/null
    mkdir -p "$stage/deskdata/fnhub" 2>/dev/null || return 1

    local staged=0
    for name in $list; do
        src=$(resolve_resource_src "$name") || continue
        [ -f "$src" ] || continue
        cp -f "$src" "$stage/deskdata/fnhub/${name}" 2>/dev/null || continue
        chmod 644 "$stage/deskdata/fnhub/${name}" 2>/dev/null
        staged=$((staged+1))
        # fnhub.json 在 zip 里有两个位置，www/deskdata/fnhub.json 是 fnOS 读取的
        if [ "$name" = "fnhub.json" ]; then
            cp -f "$src" "$stage/deskdata/fnhub.json" 2>/dev/null
            chmod 644 "$stage/deskdata/fnhub.json" 2>/dev/null
        fi
    done

    if [ "$staged" -eq 0 ]; then
        rm -rf "$stage" 2>/dev/null
        return 1
    fi

    # ⚠️⚠️ 必须用 `zip -r` 加**整个 deskdata 目录**，不能只加文件条目！
    #
    # 根因（2026-11-13 实测，症状：所有个性化配置「应用到系统」后全部不生效）：
    #   fnOS 的 nginx 用 ngx_http_trim_recover 从 www.zip 重建 www/ 时，
    #   **只认 zip 里显式存在的目录条目**。
    #   而 `zip file1 file2`（不带 -r）**只写文件条目、不写目录条目**。
    #   ⇒ zip 里没有 "deskdata/" 和 "deskdata/fnhub/" 这两个目录条目
    #   ⇒ 重建时无法识别路径边界，deskdata/fnhub/xxx.png 被**平铺到 www 根目录**
    #   ⇒ 浏览器请求 /deskdata/fnhub/loginLogo.png → 404
    #   ⇒ 注入脚本 fetch('deskdata/fnhub.json') → 404 → 拿不到配置 → 全部配置不生效
    #
    #   实测佐证：
    #     www.zip 里 deskdata/ 目录条目缺失 ⇒ www/ 根目录散落着 loginLogo.png 等
    #     补上目录条目后重建 ⇒ www/deskdata/fnhub/ 路径完全正确
    #
    # 用 -r 加目录即可自动带上目录条目；.keep 占位保证空目录也会被记录。
    ( cd "$stage" && touch "deskdata/fnhub/.keep" 2>/dev/null )

    # 一次性写入（-q 静默，失败不输出到 stdout）
    if ( cd "$stage" && zip -q -r "$RESTORE_ZIP" "deskdata" ) 2>/dev/null; then
        :
    else
        rm -rf "$stage" 2>/dev/null
        return 1
    fi

    APPLY_ZIP_STAGED="$stage"
    return 0
}

# 把单个资源从 FnDesk 数据目录同步到系统侧三处
# 参数: <文件名>
apply_one_resource() {
    local name="$1"
    # 源路径按优先级解析：本应用 upload/fnhub → 本应用 fnhub → lib/fnhub → FnDesk
    local src
    src=$(resolve_resource_src "$name") || return 2
    [ -f "$src" ] || return 2
    local n=0
    # 1) 还原源 www.zip —— 由 apply_to_system 批量一次性写入（见 stage_zip_resources）
    #    这里不再单独调 zip：每次 zip 都要重写 45MB 归档，8 个资源逐个更新
    #    既是性能浪费，也会让 zip 处于「半更新」状态更久。
    #    本函数只负责 tow/ 与 www/ 两处即时生效。
    if [ -n "${APPLY_ZIP_STAGED:-}" ] && [ -f "$APPLY_ZIP_STAGED" ]; then
        n=$((n+1))
    fi
    # 2) 还原点工作副本 tow/
    #    ⚠️ 必须先 mkdir -p：目录不存在时 cp 会静默失败（2>/dev/null 吞掉错误），
    #    症状是 tow/ 里缺文件 → 后续 nginx 重建从 tow 恢复时又丢内容。
    mkdir -p "$RESTORE_TOW/deskdata/fnhub" 2>/dev/null
    cp -f "$src" "$RESTORE_TOW/deskdata/fnhub/${name}" 2>/dev/null && n=$((n+1))
    [ "$name" = "fnhub.json" ] && cp -f "$src" "$RESTORE_TOW/deskdata/fnhub.json" 2>/dev/null
    # 3) 对外生效目录 www/
    #
    # ★ v1.2.65 批量落盘：只登记，不写 www/。
    #   🔴 每个资源都写一次 www/ ⇒ 每写一次就触发一次 nginx 重建。
    #      8 个资源虽然被 inotify 去抖合并，但只要中间有一步进了空窗期，
    #      后面的 cp 就打在空目录上失败（v1.2.47 假绿事故的同款机制）。
    #   ⇒ 全流程一次都不写 www/，收尾由 www_flush 统一落盘（一次重建搞定）。
    if [ "$WWW_DEFER" = "1" ]; then
        www_pending_add "deskdata/fnhub/${name}"
        # fnhub.json 在 www 里有第二个位置（fnOS 读的那份）
        [ "$name" = "fnhub.json" ] && www_pending_add "deskdata/fnhub.json"
        n=$((n+1))
    else
        mkdir -p "$SYS_FNHUB" 2>/dev/null
        cp -f "$src" "$SYS_FNHUB/${name}" 2>/dev/null && n=$((n+1))
        [ "$name" = "fnhub.json" ] && cp -f "$src" "$SYS_DESKDATA/fnhub.json" 2>/dev/null
    fi
    # 4) 强制权限 644 —— 关键！
    #    cp 会保留源文件权限；若源是 700（仅 root 可读），
    #    nginx worker（www-data）就读不到 → 403。
    #    （批量落盘模式下 www/ 侧权限由 www_flush 统一 chmod）
    if [ "$WWW_DEFER" = "1" ]; then
        chmod 644 "${RESTORE_TOW}/deskdata/fnhub/${name}" 2>/dev/null
        [ "$name" = "fnhub.json" ] && chmod 644 "${RESTORE_TOW}/deskdata/fnhub.json" 2>/dev/null
    else
        chmod 644 "${SYS_FNHUB}/${name}" 2>/dev/null
        [ "$name" = "fnhub.json" ] && chmod 644 "${SYS_DESKDATA}/fnhub.json" 2>/dev/null
        chmod 644 "${RESTORE_TOW}/deskdata/fnhub/${name}" 2>/dev/null
        [ "$name" = "fnhub.json" ] && chmod 644 "${RESTORE_TOW}/deskdata/fnhub.json" 2>/dev/null
    fi
    return 0
}

# ---------------------------------------------------------------------------
# 部署 FnHub 运行时脚本到三处（www / tow / www.zip）
#
# 运行时脚本放在应用的 static/js/ 下（随 fpk 一起分发），
# apply 时复制到 www/ 根目录（index.html 里用 ./fnhub-runtime.js 引用）。
#
# ⚠️ 三处必须同改：
#   www.zip 是唯一还原源，sysrestore_service 每秒把它解压回 www/。
#   只写 www/ ⇒ 1 秒后被还原 → 404 → 运行时失效。
#
# ⚠️ v4 架构（2026-11-13）：两个脚本都部署，且**都放在 www 根目录
#    （不在 /assets/ 下）**。
#   原因：fnOS 对 /assets/* 下发 "max-age=1209600, immutable"，
#   而这些脚本需要能被浏览器重新拉取（随应用升级更新）。
#   /assets/ 之外的路径没有 immutable 头 ⇒ 天然可重验证。
# ---------------------------------------------------------------------------
deploy_runtime() {
    local n=0
    local rel
    local failed=0

    for rel in fnhub-runtime.js fnhub-login.js; do
        local src="${UI_DIR}/static/js/${rel}"
        if [ ! -f "$src" ]; then
            log_debug "运行时脚本不存在，跳过: $src"
            failed=1
            continue
        fi

        # 1) www.zip 还原源
        #
        # ⚠️ v1.2.47：zip 写失败必须可见（旧代码 2>/dev/null 吞掉错误 ⇒ 假绿）。
        if [ -f "$RESTORE_ZIP" ] && command -v zip >/dev/null 2>&1; then
            local stage="/tmp/.fnhub_rtzip.$$"
            rm -rf "$stage"; mkdir -p "$stage" 2>/dev/null
            cp -f "$src" "${stage}/${rel}" 2>/dev/null
            if [ -f "${stage}/${rel}" ]; then
                # ⚠️ zip 条目名取决于 cwd + 相对路径 ⇒ 必须在 stage 里执行
                if ( cd "$stage" && zip -q "$RESTORE_ZIP" "$rel" ) 2>/dev/null; then
                    n=$((n+1))
                else
                    log_debug "运行时脚本 zip 写入失败（还原源未更新）: $rel"
                    failed=1
                fi
            else
                log_debug "运行时脚本 stage 准备失败: $rel"
                failed=1
            fi
            rm -rf "$stage"
        else
            log_debug "运行时脚本无法写入 www.zip（zip 不存在或无 zip 命令）: $rel"
            failed=1
        fi

        # 2) tow/ 工作副本
        if [ -d "$RESTORE_TOW" ]; then
            if cp -f "$src" "${RESTORE_TOW}/${rel}" 2>/dev/null; then
                n=$((n+1))
                chmod 644 "${RESTORE_TOW}/${rel}" 2>/dev/null
            else
                log_debug "运行时脚本写入 tow/ 失败: $rel"
                failed=1
            fi
        fi

        # 3) www/ 生效目录
        #
        # ★ v1.2.65 批量落盘：只登记，不写 www/。
        #   老逻辑在这里 **轮询等 www/ 目录恢复**（最多 30s）—— 等的正是
        #   前面几步写 www/ 自己造出来的重建空窗期（实测这段 3s）。
        #   全流程不写 www/ ⇒ 这里根本没有等待的必要。
        if [ "$WWW_DEFER" = "1" ]; then
            www_pending_add "$rel"
            n=$((n+1))
        else
            # ⚠️ v1.2.47：**写 www/ 会触发 nginx 重建，www/ 会被整个清空约 3 秒**
            #   （实测 200ms 采样，见 apply_index_html 上方说明）。
            #   ⇒ 若此刻正好落在空窗期，cp 会失败（目录不存在）⇒ 运行时脚本丢失。
            #   ⇒ 必须等 www/ 目录恢复后再写。
            local w=0
            while [ ! -d "$SYS_WWW" ]; do
                if [ "$w" -ge 30 ]; then
                    log_debug "运行时脚本写入 www/ 失败：目录持续不存在（nginx 重建未恢复）: $rel"
                    failed=1
                    break
                fi
                sleep 1
                w=$((w + 1))
            done
            if [ -d "$SYS_WWW" ]; then
                if cp -f "$src" "${SYS_WWW}/${rel}" 2>/dev/null; then
                    n=$((n+1))
                    chmod 644 "${SYS_WWW}/${rel}" 2>/dev/null
                else
                    log_debug "运行时脚本写入 www/ 失败: $rel"
                    failed=1
                fi
            fi
        fi
    done

    log_debug "运行时脚本已部署（$n 处）"
    # ⚠️ v1.2.47：**失败必须返回非 0**。
    #   旧代码永远 return 0 ⇒ 三处全失败也报「✓ FnHub 运行时」（假绿）。
    if [ "$failed" -ne 0 ]; then
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# ★ v1.2.54 方案 B：清理旧名注入脚本（fnstyle-*.js）
#
# 为什么必须清（不是"顺手"）：
#   老板系统里已经存在 v1.2.53 之前注入的 fnstyle-runtime.js / fnstyle-login.js。
#   v1.2.54 起注入名改成 fnhub-*.js ⇒ 三处会同时出现新旧两份：
#     www/    旧文件仍在（nginx 从旧 www.zip 重建回来）
#     tow/    旧副本仍在
#     www.zip 旧条目仍在（**唯一还原源** ⇒ 不删它，nginx 重建会把旧文件放回来）
#   ⇒ 旧标签（若 index.html 里没剥干净）+ 旧文件 ⇒ 新旧两份同时注入
#     ⇒ 事件处理器重复绑定（壁纸闪两次、音效双响）+ 样式互相覆盖
#     ⇒ 桌面个性化表现不稳定，且极难排查。
#
# ★ 三处都要清，缺一不可：
#   www.zip 删条目 ⇒ 用 `zip -d`（**不能重打包**，见 restore_system.py 的取证：
#             www.zip 有 1404 个加密条目，zipfile 读一个就崩）
#   tow/ 与 www/ 删文件
#
# ⚠️ 顺序：必须**在 deploy_runtime 之后**执行（先写新的，再删旧的），
#   避免删除动作触发 nginx 重建时把新文件也带没了。
#   ⚠️ 删 www/ 下的文件**同样会触发 ngx_http_trim_recover 重建**（13 秒），
#   所以清理放在最后，等三件套复查之前。
# ---------------------------------------------------------------------------
cleanup_legacy_runtime() {
    local legacy="fnstyle-runtime.js fnstyle-login.js"
    local rel n=0

    # ---- ① www.zip 删条目（唯一还原源，最关键）----
    if [ -f "$RESTORE_ZIP" ] && command -v zip >/dev/null 2>&1; then
        # ⚠️ 条目名可能是 `fnstyle-runtime.js` 也可能是 `./fnstyle-runtime.js`
        #   （restore_system.py 的 norm_entry 就是为此而生）
        #   ⇒ 先用 unzip -l 探测**实际条目名**，再按实际名删除。
        #   ⚠️ unzip -l 对加密条目也能列出（不解压）⇒ 安全。
        local listing entry
        listing="$(unzip -l "$RESTORE_ZIP" 2>/dev/null)" || listing=""
        local delnames=""
        for rel in $legacy; do
            entry="$(printf '%s\n' "$listing" | awk -v r="$rel" '$NF ~ r"$" {print $NF}' | head -1)"
            [ -z "$entry" ] && continue
            # 删除后复核（zip -d 对不存在的条目返回非 0，但其余仍会删
            #   ⇒ 不能用退出码判成败 ⇒ 事后重列确认）
            ( cd "$RESTORE_DIR" && zip -q -d "$RESTORE_ZIP" "$entry" ) >/dev/null 2>&1
            if unzip -l "$RESTORE_ZIP" 2>/dev/null | awk -v r="$rel" '$NF ~ r"$" {f=1} END{exit f?0:1}'; then
                log_debug "cleanup_legacy_runtime: www.zip 里 ${rel} 仍存在，删除失败"
            else
                n=$((n + 1))
            fi
        done
    else
        log_debug "cleanup_legacy_runtime: www.zip 不存在或无 zip 命令，跳过 zip 清理"
    fi

    # ---- ② tow/ 工作副本 ----
    if [ -d "$RESTORE_TOW" ]; then
        for rel in $legacy; do
            if [ -f "${RESTORE_TOW}/${rel}" ]; then
                rm -f "${RESTORE_TOW}/${rel}" 2>/dev/null && n=$((n + 1))
            fi
        done
    fi

    # ---- ③ www/ 生效目录 ----
    #
    # ★ v1.2.65 批量落盘：不在这里删 www/，改为登记待删。
    #   🔴 删 www/ 下的文件**同样会触发 ngx_http_trim_recover 重建**（13 秒）。
    #      「先写新文件触发一次重建 + 再删旧文件触发一次重建」= 两次重建，
    #      而这两件事完全可以塞进同一次 inotify 去抖窗口里做完。
    #   ⚠️ 重建只「覆盖」不「清理」—— zip 里没有的旧文件不会自动消失，
    #      所以这一项**必须**显式删，不能指望重建代替。
    if [ "$WWW_DEFER" = "1" ]; then
        for rel in $legacy; do
            www_pending_del "$rel"
            n=$((n + 1))
        done
    else
        # ⚠️ 必须等目录存在（nginx 重建空窗期）。
        local w=0
        while [ ! -d "$SYS_WWW" ]; do
            [ "$w" -ge 30 ] && break
            sleep 1
            w=$((w + 1))
        done
        if [ -d "$SYS_WWW" ]; then
            for rel in $legacy; do
                if [ -f "${SYS_WWW}/${rel}" ]; then
                    rm -f "${SYS_WWW}/${rel}" 2>/dev/null && n=$((n + 1))
                fi
            done
        fi
    fi

    log_debug "cleanup_legacy_runtime: 已清理旧名注入脚本 ${n} 处"
    return 0
}

# ---------------------------------------------------------------------------
# 🔴🔴🔴 三件套复查与修复（2026-12-13 新增）
#
# ★ 为什么必须有这一步（实机取证，非猜测）
# ------------------------------------------
# fnOS 的 ngx_http_trim_recover 用 inotify 监控 /usr/trim/www/：
#   任何文件被改动 ⇒ stop nginx ⇒ **从 www.zip 重建整个 www/** ⇒ start nginx。
#
# 实测（200ms 高频采样，容器挂载宿主 www/）：
#   **重建耗时 13 秒以上**（不是注释里写的 2 秒）——
#   69MB 的 zip + 1404 个加密条目要逐个解压。
#
# ★ 竞态（这就是「升级后除了登录页外个性化全废」的真正机制）
# -------------------------------------------------------
#   T+0s   apply_style_overrides 写 www/  ⇒ 触发**重建 R1**
#   T+1s   apply_index_html      写 zip+tow+www  ⇒ 触发**重建 R2**
#   T+3s   deploy_runtime        写 zip+tow+www  ⇒ 触发**重建 R3**
#   T+13s  R1 解压完成 ⇒ **用 T+0s 时刻的旧 zip 快照覆盖整个 www/**
#          ⇒ 18:33:04/05 我们写进去的正确内容被覆盖成旧值！
#
#   实测症状（2026-12-13 18:33 一轮完整实机升级）：
#     post_upgrade.log 报「生效 11 / 跳过 0 / 失败 0」（**假绿**）
#     www/fnhub-runtime.js = 727 字节（NOOP 占位符）
#     www/index.html         = 4817 字节（只有裸 login 标签、无指纹）
#     而 tow/ 与 www.zip 内**完全正确**（46047 / 4955 双指纹标签）
#   ⇒ zip 是对的、tow 是对的，**只有 www/ 被 nginx 的重建覆盖了**。
#
#   为什么只有登录页还正常？
#     fnhub-login.js 由 apply_style_overrides 单独部署到 www/ 根目录，
#     它的 20649 字节内容**恰好是 R1 快照里也有的**（登录页脚本更早被部署）；
#     而 fnhub-runtime.js 的 46047 字节真内容只有最新 zip 里才有
#     （R1 的旧快照里它是 727 的 NOOP）。
#
# ★ 旧代码为什么没兜住
# ------------------
#   · apply_worker.sh 的收尾复查只遍历 $LIST（**图片资源**），
#     **完全没查 runtime.js / login.js / index.html**；
#   · 而且它固定 `sleep 4` 就开始查 —— 而重建要 13 秒 ⇒ 查的是半成品；
#   · 升级自动下发路径（post_upgrade.sh）**根本不走 apply_worker.sh**，
#     结尾只有一句 `sleep 3; log "已触发并完成复查"` —— **没有任何实际校验**。
#
# ★ 本函数做什么
# --------------
#   ① 等重建真正完成（轮询 www/ 三件套内容是否与 zip 一致，最长 90s）；
#   ② 不一致 ⇒ 从 zip（唯一还原源）取真内容重写 www/；
#   ③ 重写会再次触发重建 ⇒ 再等一次；
#   ④ 把结果写进 debug.log，并**计入 failed**（不再假绿）。
#
#   放在 index.cgi 内部模式的收尾处 ⇒ 手动 apply 与升级自动下发**两条路径都覆盖**。
# ---------------------------------------------------------------------------

# www/ 三件套内容是否与 zip 内一致（zip 是唯一还原源）
triple_matches_zip() {
    local z="$RESTORE_ZIP"
    local w="$SYS_WWW"
    local rel
    [ -f "$z" ] || return 1
    [ -d "$w" ] || return 1
    for rel in fnhub-runtime.js fnhub-login.js index.html; do
        [ -f "$w/$rel" ] || return 1
        unzip -p "$z" "$rel" 2>/dev/null | cmp -s - "$w/$rel" 2>/dev/null || return 1
    done
    return 0
}

# 等重建完成（轮询，替代固定 sleep）
wait_rebuild_done() {
    local waited=0
    local max_wait=90
    while [ "$waited" -lt "$max_wait" ]; do
        if triple_matches_zip; then
            [ "$waited" -gt 0 ] && log_debug "三件套复查：重建完成（等待 ${waited}s）"
            return 0
        fi
        sleep 2
        waited=$((waited + 2))
    done
    return 1
}

# 从 zip 取真内容重写 www/ 三件套；返回被修正的个数
repair_triple_from_zip() {
    local w="$SYS_WWW"
    local rel tmpf
    local fixed=0
    for rel in fnhub-runtime.js fnhub-login.js index.html; do
        tmpf="/tmp/.fnhub_chk.$$.${rel}"
        unzip -p "$RESTORE_ZIP" "$rel" > "$tmpf" 2>/dev/null || {
            rm -f "$tmpf" 2>/dev/null; continue; }
        [ -s "$tmpf" ] || { rm -f "$tmpf" 2>/dev/null; continue; }
        if ! cmp -s "$tmpf" "$w/$rel" 2>/dev/null; then
            cp -f "$tmpf" "$w/$rel" 2>/dev/null && {
                chmod 644 "$w/$rel" 2>/dev/null
                fixed=$((fixed + 1))
            }
        fi
        rm -f "$tmpf" 2>/dev/null
    done
    printf '%s' "$fixed"
}

# 入口：等重建 → 比对 → 修正 → 再等一次
# 返回 0 = 一致（或已修正成功）；1 = 仍不一致（⇒ 计入 failed）
verify_and_repair_triple() {
    local w="$SYS_WWW"
    local fixed
    [ -f "$RESTORE_ZIP" ] || { log_debug "三件套复查：www.zip 不存在，跳过"; return 0; }
    [ -d "$w" ] || { log_debug "三件套复查：www/ 不存在，跳过"; return 0; }

    if ! wait_rebuild_done; then
        log_debug "三件套复查：等待重建完成超时（90s），开始强制修正"
    fi

    if triple_matches_zip; then
        log_debug "三件套复查：✓ www/ 三件套与 www.zip 一致"
        return 0
    fi

    log_debug "三件套复查：www/ 三件套与 www.zip 不一致（被 nginx 重建覆盖），强制修正"
    fixed="$(repair_triple_from_zip)"
    if [ "$fixed" -gt 0 ]; then
        log_debug "三件套复查：已修正 $fixed 个文件，等待二次重建"
        wait_rebuild_done
    fi

    if triple_matches_zip; then
        log_debug "三件套复查：✓ 修正后一致"
        return 0
    fi
    log_debug "三件套复查：✗ 修正后仍不一致（www.zip 内容本身可能不完整）"
    return 1
}

# 执行完整应用流程
# 参数: <是否输出明细>
#
# ⚠★⚠★ 关键约束一：stdout 只能出现「HTTP 响应头 + 响应体」。
#    CGI 网关（trim_cgi）要求 stdout 的第一个字节就是 "Status:"，
#    任何写在头之前的内容都会让网关判定「这不是合法 CGI 响应」
#    → 直接断连 → 浏览器侧表现为 fetch() 抛 "Failed to fetch"。
#
#    历史教训（2026-11-11）：这里原本用 printf 把明细行打到 stdout，
#    导致「应用到系统」永远报错，而 SSH 直跑 CGI 却「全绿」——
#    因为 SSH 直跑不经过网关解析。这是最典型的假绿。
#
#    因此：所有明细一律输出到 stderr（>&2），或写进日志文件。
#
# ⚠★⚠★ 关键约束二（真正的根因，2026-11-11 定位）：
#    本函数会写 /usr/trim/www/（对外生效目录）。而 fnOS 的 nginx 内置
#    自研模块 ngx_http_trim_recover，用 inotify 监控 /usr/trim/www/：
#    一旦该目录下任何文件被修改，就 stop trim_nginx → 从 www.zip 重建
#    整个 www/ → start trim_nginx。约 2 秒，期间**所有在途连接被切断**，
#    浏览器侧就是 fetch() 抛 "Failed to fetch"，
#    且 nginx access.log 里查不到该请求（worker 被杀时日志还没落盘）。
#
#    ⇒ 所以本函数**只能在响应发出之后**运行：
#      正常模式：/api/apply 先回响应，再由 apply_worker.sh 独立后台调用本函数；
#      内部模式：FNHUB_INTERNAL=1 时本函数独占执行（此时父连接已结束）。
# ------------------------------------------------------------------
apply_to_system() {
    local verbose="${1:-0}"
    local applied=0 skipped=0 failed=0
    local list=""

    # ------------------------------------------------------------------
    # ★★★ v1.2.64：apply 互斥锁
    # 🔴🔴🔴 为什么需要（老板 2026-12-15：「更新后个性化配置下发很慢」）：
    #
    #   apply 会写 /usr/trim/www/ 并写 www.zip，而 fnOS 的
    #   ngx_http_trim_recover 是「文件被改就从 www.zip 重建整个 www/」。
    #   升级路径上**可能存在两个下发者**：
    #     · post_upgrade.sh 后台体（自动下发）
    #     · apply_worker.sh 后台体（浏览器里点「应用到系统」触发的）
    #   两条流水线互不设锁 ⇒ 各自触发一次 nginx 重建（每次 13 秒），
    #   而且后写的重建会**用自己那一刻的 www.zip** 覆盖整个 www/，
    #   把对方刚写进去的注入擦掉 ⇒ 时长翻倍 + 最终状态不确定。
    #
    # ★ 为什么在**函数入口**加锁而不是只在自动下发路径加：
    #   手动点「应用」与自动下发是两条独立入口，锁必须盖住**所有**写 www/ 的路径，
    #   否则一条加锁一条不加，等于没加。
    #
    # ★ 为什么是「等锁」而不是「拿不到就跳过」：
    #   跳过会返回空计数 ⇒ 上游（post_upgrade 后台体）判「未见成功标记」
    #   ⇒ sleep 8 后重试 ⇒ 用户白白多等 8 秒。等锁则是排队，总时长更短。
    #   但必须有上限：锁等待超过 FNHUB_APPLY_LOCK_WAIT（默认 150s）
    #   ⇒ 记一条告警后**照常执行**（宁可重复写，也不要完全不写）。
    #
    # ★ flock 不可用时降级：不阻断下发（老系统可能没有 util-linux）。
    # ------------------------------------------------------------------
    # >>> FNHUB_APPLY_LOCK_BEGIN —— 探针从这里抽片段做并发互斥断言，
    #     改这段时不要动标记行，否则 probe_upgrade_lock 会抽不到。
    local APPLY_LOCK APPLY_LOCK_WAIT APPLY_LOCK_HELD
    APPLY_LOCK="${DATA_DIR}/.apply.lock"
    APPLY_LOCK_WAIT="${FNHUB_APPLY_LOCK_WAIT:-150}"
    APPLY_LOCK_HELD=0
    if command -v flock >/dev/null 2>&1; then
        mkdir -p "$(dirname "$APPLY_LOCK")" 2>/dev/null || true
        # ★ 先探测可写，再 exec 打开 fd：
        #   ① bash 按顺序处理重定向，`exec 9>>f 2>/dev/null` 里打开 fd 9
        #      失败时 stderr **还没**被重定向 ⇒ 错误信息会漏到 CGI 的 stderr；
        #   ② 非交互 shell 下 exec 重定向失败有「直接退出」的风险 ——
        #      那会让 apply 在锁文件不可写时**整段中止**，比不加锁更糟。
        #      放进 if 条件后 bash 不当致命错误（已实测），但仍要预检兜一层。
        if ( : >> "$APPLY_LOCK" ) 2>/dev/null && \
           exec 9>>"$APPLY_LOCK" 2>/dev/null; then
            if flock -w "$APPLY_LOCK_WAIT" 9 2>/dev/null; then
                APPLY_LOCK_HELD=1
            else
                log_debug "[apply] 等锁 ${APPLY_LOCK_WAIT}s 超时，仍继续执行（宁可重复写，也不能完全不写）"
            fi
        else
            # ⚠️ 保留裸 stderr 版本给 log_debug（它自己会写日志文件，不污染响应体）
            log_debug "[apply] 无法打开锁文件 ${APPLY_LOCK}，跳过互斥"
        fi
    fi
    # <<< FNHUB_APPLY_LOCK_END

    # 动态清单：从配置解析实际引用的文件名（前端新上传的图也能生效）
    list=$(resolve_apply_list)
    # 兜底：配置完全读不出来时用固定清单
    [ -z "$list" ] && list="$APPLY_RESOURCES"
    for r in $APPLY_RESOURCES; do
        case " $list " in
            *" $r "*) ;;
            *) list="$list $r" ;;
        esac
    done

    # ---- 第 0 步：登录框样式改写（毛玻璃 / 透明度 / 位置）----
    #
    # 这三项在 fnOS 里不是配置驱动的，必须直接改写系统 CSS 才生效，
    # 详见 apply_style_overrides() 上方的取证说明。
    #
    # ⚠★⚠️ 必须排在最前面（2026-11-11 实测踩坑）：
    #   第 1 步 stage_zip_resources 写 www.zip 会触发 nginx 的
    #   ngx_http_trim_recover —— 它会 stop nginx 并**从 www.zip 重建整个 www/**，
    #   重建期间 /usr/trim/www/assets/ 是空的。
    #   若样式改写排在后面，此时 glob('assets/login-form-*.css') 会返回空，
    #   报「找不到 assets/login-form-*.css」而静默失败。
    #   排在最前面：改写时 www/ 完整 → 改写后的 CSS 进 zip →
    #   随后的资源写入不会碰 assets/ 条目 → nginx 重建后 CSS 仍是改写后的版本。
    STYLE_OK=0
    if apply_style_overrides; then
        STYLE_OK=1
        applied=$((applied + 1))
        [ "$verbose" = "1" ] && printf '  ✓ 登录框样式（毛玻璃/透明度/位置）\n' >&2
    else
        [ "$verbose" = "1" ] && printf '  - 登录框样式（未生效，见 debug.log）\n' >&2
    fi

    # ---- 第 0.5 步：桌面标签页标题统一 ----
    #
    # 必须在第 1 步（写 www.zip）之前：
    #   写 zip 会触发 nginx 停启、从 zip 重建整个 www/，
    #   重建期间 assets/ 是空的 → 此时改写找不到 bundle 会静默失败。
    #
    # 为什么需要这一步：
    #   桌面标签页标题有三个写入方在互相覆盖 ——
    #     ① index.html 的 <title>（由第 2 步 apply_index_html 负责）
    #     ② 桌面 SPA 主包里的 R3()（**硬编码** FnDesk 当年值，会覆盖 ①）
    #     ③ fndesk.js 的 visibilitychange（双标题语义，切标签页会跳变）
    #   只改 ① 的话，登录进桌面后标题就变回硬编码值 ⇒ 用户反馈的
    #   「在飞牛页面显示的标题和不在飞牛页面显示的标题不一样」。
    TITLE_OK=0
    if apply_title_overrides; then
        TITLE_OK=1
        applied=$((applied + 1))
        [ "$verbose" = "1" ] && printf '  ✓ 桌面标题统一（标签页/登录页一致）\n' >&2
    else
        [ "$verbose" = "1" ] && printf '  - 桌面标题统一（未生效，见 debug.log）\n' >&2
    fi

    # ---- 第 0.6 步：（资源缓存刷新已移到第 2 步之后）----
    # 缓存刷新的指纹依赖「资源文件的最终内容」，
    # 必须等所有资源都写入 www/ 之后再算，否则指纹算的是旧内容。

    # ---- 第 0.4 步：存量配置 null 归一化（必须在第 1 步之前）----
    #
    # ⚠️ 必须在 stage_zip_resources 之前：
    #   第 1 步会把 CFG_FILE（存量配置）复制进 www.zip 并落到系统。
    #   存量里的 null 若不先清掉，就会原样进系统 ⇒ 开关不生效。
    #
    #   （POST 时的归一化只管「本次提交」，
    #     用户早就存在的脏数据只能在这里补。）
    NORMALIZED=0
    if normalize_cfg_file_nulls "${CFG_FILE}"; then
        NORMALIZED=1
        [ "$verbose" = "1" ] && printf '  ✓ 配置 null 值归一化\n' >&2
    fi

    # ---- 第 1 步：批量写入 www.zip（还原源），一次 zip 调用完成所有资源 ----
    # 必须在改 tow/ 与 www/ 之前完成：zip 是唯一还原源，
    # 若 zip 里还是旧内容，sysrestore_service 会在 1 秒内把 www/ 还原回去。
    stage_zip_resources "$list" || log_debug "批量写 www.zip 失败或无资源"

    for name in $list; do
        if apply_one_resource "$name"; then
            applied=$((applied+1))
            [ "$verbose" = "1" ] && printf '  ✓ %s\n' "$name" >&2
        else
            case $? in
                2) skipped=$((skipped+1)); [ "$verbose" = "1" ] && printf '  - %s (源不存在)\n' "$name" >&2 ;;
                *) failed=$((failed+1));  [ "$verbose" = "1" ] && printf '  ✗ %s (失败)\n' "$name" >&2 ;;
            esac
        fi
    done

    # 清理 stage 目录
    [ -n "${APPLY_ZIP_STAGED:-}" ] && rm -rf "$APPLY_ZIP_STAGED" 2>/dev/null
    APPLY_ZIP_STAGED=""

    # ---- 第 2 步：同步更新 index.html 里的标题/描述字面量 ----
    # 浏览器标签页标题读的是 HTML 里的写死字面量，不是 fnhub.json。
    # 不做这一步，用户改了「网站标题」也不会有任何可见变化。
    #
    # ⚠️⚠️ v1.2.47：这一项**同时负责注入两个运行时脚本的 <script> 标签**
    #   （fnhub-runtime.js / fnhub-login.js，带 ?v=<md5> 指纹）。
    #   ⇒ 它失败 = 桌面端个性化**整体失效**（登录页走独立脚本，所以还正常）。
    #   ⇒ 失败必须计入 failed（否则下发日志报「生效 10 / 失败 0」假绿）。
    HTML_OK=0
    if apply_index_html; then
        HTML_OK=1
        applied=$((applied + 1))
        [ "$verbose" = "1" ] && printf '  ✓ index.html (标题/描述)\n' >&2
    else
        failed=$((failed + 1))
        [ "$verbose" = "1" ] && printf '  ✗ index.html (标题/描述 + 运行时脚本标签) — 失败\n' >&2
    fi

    # ---- 第 2.5 步：部署 FnHub 运行时脚本 ----
    #
    # 桌面壁纸 / 隐藏登录框名字 / 图标排序 / 点击音效 / 任务栏置底 /
    # 隐藏系统图标 —— 这些项在 fnOS 原生代码里没有任何消费端，
    # 由本应用自带的 fnhub-runtime.js 兑现（替代已被删除的 fndesk.js）。
    #
    # ⚠️ 排在资源写入之后：它会写 www.zip，触发 nginx 从 zip 重建 www/。
    #   若排在前面，重建期间 assets/ 是空的，
    #   后面的标题改写与缓存刷新就会「找不到文件」而静默失败
    #   （2026-11-13 实测踩坑）。
    if deploy_runtime; then
        applied=$((applied + 1))
        [ "$verbose" = "1" ] && printf '  ✓ FnHub 运行时（桌面壁纸/图标/音效/任务栏）\n' >&2
    else
        # ⚠️ v1.2.47：失败要计入 failed（旧版只打一行提示，计数仍是「失败 0」⇒ 假绿）
        failed=$((failed + 1))
        [ "$verbose" = "1" ] && printf '  ✗ FnHub 运行时（部署失败，见 debug.log）\n' >&2
    fi

    # ---- 第 2.6 步：★ v1.2.54 清理旧名注入脚本（fnstyle-*.js）----
    #
    # 方案 B：注入名改成 fnhub-*.js 后，老板系统里还留着旧的
    #   fnstyle-runtime.js / fnstyle-login.js（文件 + index.html 标签）。
    #   ⇒ 不清 ⇒ 新旧两份同时注入 ⇒ 事件处理器重复绑定 + 样式打架。
    #
    # ⚠️ 排在 deploy_runtime 之后（先写新的再删旧的）；
    #   ⚠️ 删 www/ 下的文件**同样会触发 nginx 重建**（13 秒），
    #   所以后台复查（verify_and_repair_triple）能覆盖到这次重建。
    cleanup_legacy_runtime
    [ "$verbose" = "1" ] && printf '  ✓ 旧版注入脚本已清理（fnstyle-*.js）\n' >&2

    # ---- 第 3 步：资源缓存时间戳刷新（破浏览器缓存）----
    #
    # ⚠️ 必须排在最后：指纹依赖「资源文件的最终内容」，
    #   必须等所有资源都写入 www/ 之后再算。
    #
    # 没有这一步：用户在 FnHub 换了新图 → 服务端文件换了，
    # 但浏览器请求的 URL 里的 ?v= 是写死的旧时间戳 → 命中缓存 → 显示旧图。
    BUST_OK=0
    if apply_cache_bust; then
        BUST_OK=1
        applied=$((applied + 1))
        [ "$verbose" = "1" ] && printf '  ✓ 资源缓存刷新（换图立即生效）\n' >&2
    else
        [ "$verbose" = "1" ] && printf '  - 资源缓存刷新（未生效，见 debug.log）\n' >&2
    fi

    # ---- 第 3 步：不再在此处做后台复查 ----
    #
    # ⚠★⚠★ 历史包袱清理（2026-11-11）：
    #   原来这里会 spawn_restore_recheck（延时 3 秒复查），
    #   但真正的根因是 —— 写 /usr/trim/www/ 会触发 nginx 的
    #   ngx_http_trim_recover 模块停启 nginx，把当前 CGI 连接切断。
    #   复查逻辑已整体挪到 apply_worker.sh（独立后台进程）里：
    #   响应先发给浏览器 → worker 再写 www/ → 触发 nginx 重建 → 最后校验。
    #   这里保留原调用会与 worker 抢写，故移除。

    # ---- 第 4 步：★ v1.2.65 批量落盘（整条 apply 只触发**一次** nginx 重建）----
    #
    # 🔴 为什么必须放在这里（不能更早也不能更晚）：
    #   更早 ⇒ 后面还有步骤要写 tow/zip，落盘的内容不是最终态；
    #   更晚 ⇒ 后面的 verify_and_repair_triple 会去等一个还没开始的重建，
    #          空等 90 秒后误判「不一致」。
    #
    # ★ 落盘之后 www/ 由 nginx 从**已更新好的 zip** 重建出来，
    #   所以紧随其后的 verify_and_repair_triple 拿到的就是正确结果。
    if [ "$WWW_DEFER" = "1" ]; then
        if www_flush; then
            log_debug "[apply] 批量落盘：完成（清单:${WWW_PENDING}）"
        else
            # ⚠️ 不许静默：落盘没成 ⇒ 计入 failed（宁可报错也不能报假绿）
            failed=$((failed + 1))
            log_debug "[apply] 批量落盘：✗ 未完全成功（清单:${WWW_PENDING}）"
        fi
    fi

    APPLIED_COUNT="$applied"
    SKIPPED_COUNT="$skipped"
    FAILED_COUNT="$failed"

    # ★ v1.2.64：释放 apply 互斥锁（函数唯一出口，所以只需在这里放一次）
    #   先 flock -u 显式解锁，再关 fd 9 —— 只关 fd 依赖内核释放，
    #   在某些实现里要等最后一次 dup 关闭才真正解锁，显式 -u 更确定。
    if [ "${APPLY_LOCK_HELD:-0}" = "1" ]; then
        flock -u 9 2>/dev/null || true
    fi
    exec 9>&- 2>/dev/null || true

    return 0
}

# 写一行到调试日志（不污染 stdout）
log_debug() {
    printf '%s [fnhub] %s\n' "$(date '+%F %T')" "$1" >> "${DATA_DIR}/debug.log" 2>/dev/null
}

# ---------------------------------------------------------------------------
# 启动后台应用进程（apply_worker.sh）
#
# ⚠★⚠★ 这是「Failed to fetch」修复的核心（2026-11-11）：
#
#   fnOS 的 nginx 内置自研模块 ngx_http_trim_recover，用 inotify 监控
#   /usr/trim/www/ 目录。一旦该目录下任何文件被修改，它会：
#       stop trim_nginx.service → 从 www.zip 重建整个 www/ → start
#   全程约 2 秒，期间所有在途连接（含 CGI 自己这条）被切断 →
#   浏览器 fetch() 抛 "Failed to fetch"，且 access.log 里查不到该请求。
#
#   所以顺序必须是：
#       1) CGI 先把 HTTP 响应写给浏览器并结束
#       2) 后台 worker 再去写 www/（触发 nginx 重建，此时已无人受害）
#
#   用 setsid + nohup 让 worker 完全脱离 CGI 进程组，
#   避免 CGI 退出时被连带杀掉。
# ---------------------------------------------------------------------------
spawn_apply_worker() {
    local list="$1"
    local script="${UI_DIR}/apply_worker.sh"
    [ -f "$script" ] || { log_debug "应用脚本不存在: $script"; return 1; }

    FNHUB_LIST="$list" \
    FNHUB_DATA_DIR="$DATA_DIR" \
    FNHUB_ZIP="$RESTORE_ZIP" \
    FNHUB_TOW="$RESTORE_TOW" \
    FNHUB_WWW="$SYS_WWW" \
    FNHUB_SYS_FNHUB="$SYS_FNHUB" \
    FNHUB_SYS_DESKDATA="$SYS_DESKDATA" \
    FNHUB_CFG="$CFG_FILE" \
    FNHUB_UPLOAD="$UPLOAD_DIR" \
    FNHUB_LIB="$LIB_DIR" \
    FNHUB_FND="$FND_SHARE" \
    FNHUB_FND_CFG="$FND_CFG" \
    setsid nohup bash "$script" >/dev/null 2>&1 &

    disown 2>/dev/null
    log_debug "已启动后台应用进程（列表: $list）"
    return 0
}

read_body() {
    # 读取 POST body。
    #
    # ⚠️ 不能只用 CONTENT_LENGTH 做 head -c：fnOS 的 CGI 网关在某些情况下
    # 会把「请求体 + 上一次响应」一起喂给 stdin（HTTP keep-alive 复用连接时
    # 尤其明显），导致解析出多余字段（success/message 混进配置）。
    #
    # 策略：优先按 CONTENT_LENGTH 精确读取；若读到的内容里出现了第二个
    # JSON 对象的起始特征（}, {），说明有粘连，只保留第一段。
    local len=${CONTENT_LENGTH:-0}
    local raw
    if [ "$len" -gt 0 ] 2>/dev/null; then
        raw=$(head -c "$len" 2>/dev/null)
    else
        raw=$(cat 2>/dev/null)
    fi
    # 去掉粘连的后续 JSON 片段
    #
    # ⚠️ 历史 bug（2026-11-12 修复）：
    #   旧逻辑只按 { } 深度找「第一个完整对象」的结束位置就截断。
    #   对数组 body（如 POST /api/themes 的 [{"ID":0,...},{...}]）来说，
    #   第一个 } 就让 depth 归零 → 只保留 "[{...}"，
    #   后面的对象和结尾的 ] 全被砍掉 → 存盘后 JSON 非法 → 前端解析失败。
    #   现在改成同时跟踪 [] 深度：只有「对象深度与数组深度都归零」才截断，
    #   并且数组要等 ] 出现才算完整。
    printf '%s' "$raw" | awk '
        {
            s = $0
            depth = 0; bdepth = 0; inq = 0; end = 0
            n = length(s)
            for (i = 1; i <= n; i++) {
                c = substr(s, i, 1)
                if (inq) {
                    if (c == "\\") { i++; continue }
                    if (c == "\"") inq = 0
                    continue
                }
                if (c == "\"") { inq = 1; continue }
                if (c == "{") depth++
                if (c == "}") {
                    depth--
                    if (depth < 0) depth = 0
                }
                if (c == "[") bdepth++
                if (c == "]") {
                    bdepth--
                    if (bdepth < 0) bdepth = 0
                }
                # 顶层是一个完整 JSON 值（对象或数组）时才截断
                if (depth == 0 && bdepth == 0) {
                    # 数组必须等到 ]，对象必须等到 }
                    if (c == "}" || c == "]") { end = i; break }
                }
            }
            if (end > 0) { print substr(s, 1, end); exit }
            print s
        }
    '
}

# 从 query string 中取参数值
# 用法: query_get <query_string> <key>
query_get() {
    local q=$1 k=$2 rest seg
    rest=$q
    while [ -n "$rest" ]; do
        case "$rest" in
            *'&'*) seg="${rest%%&*}"; rest="${rest#*&}" ;;
            *)      seg="$rest"; rest="" ;;
        esac
        case "$seg" in
            "$k="*) printf '%s' "${seg#*=}"; return 0 ;;
        esac
    done
    return 1
}

# URL 解码（%XX 与 +）
url_decode() {
    local s=$1
    s=$(printf '%b' "${s//%/\\x}")
    printf '%s' "${s//+/ }"
}

# --------------------------- 版本与更新检查 ---------------------------
# 服务端拉取远程版本清单（避开浏览器 CORS），与本地安装版本比较，
# 返回 updateAvailable，由前端弹出更新提醒横幅。
#
# 远程清单可由环境变量覆盖（便于自托管 / 本地测试）：
#   FNHUB_VERSION_URL → 单一清单地址（默认走下方多镜像候选列表，不再用单一 GitHub raw）
#   默认候选（按国内可达性优先）：jsDelivr 镜像 → ghproxy 代理 → GitHub raw → GitHub Releases API
#   任一条成功即返回；全部失败则 CHECK_ERR=1（后端仍返回 200 JSON，前端据 checkError 提示网络不可达）。
# 清单 JSON 两种形状都认：
#   ① version.json：      {version, releaseDate, downloadUrl, changelog}
#   ② GitHub API：        {tag_name, published_at, body, assets[].browser_download_url}
# ---------------------------------------------------------------------------

# 语义化版本比较：返回 0 表示 $1 > $2（忽略开头的 v）
ver_compare() {
  local a="${1#v}" b="${2#v}"
  [ "$a" = "$b" ] && return 1
  local IFS='.'
  local aa=($a) bb=($b)
  local i an bn
  for i in 0 1 2; do
    an="${aa[i]:-0}"; an="${an//[^0-9]/}"; an=$(( ${an:-0} + 0 ))
    bn="${bb[i]:-0}"; bn="${bn//[^0-9]/}"; bn=$(( ${bn:-0} + 0 ))
    if [ "$an" -gt "$bn" ]; then return 0; fi
    if [ "$an" -lt "$bn" ]; then return 1; fi
  done
  return 1
}

# 解析远程清单（参数 $1=JSON 文件路径），输出 **5 行 base64**（每行一个字段）
# ⚠️ 必须用「文件路径参数」而非 stdin 传 JSON：
#    若写成 `parse_remote < "$tmp"`，外层 `< "$tmp"` 重定向会覆盖函数内
#    `python3 - <<'PY'` 的 heredoc stdin，导致 python 把 JSON 当成脚本执行而报错。
#
# ★ v1.1.99 修 BUG：原来用 **TAB 分隔**单行输出。
#   但 changelog 是多行文本（老板要求的详尽 changelog 里满是换行）⇒
#   `'\t'.join(...)` 会把一个字段拆成多行 ⇒ shell 侧 `cut -f4` 只拿到第一行，
#   **后面的行串到 R_SHA / 后续字段** ⇒ 实机 `/api/version` 返回
#   `latest` = 整段 changelog、`sha256` = 换行后的乱码 ⇒
#   **自动更新的 sha256 校验必然失败**（v1.1.99 实机实测复现）。
#   正解：**逐字段 base64 编码后一行一个** ⇒ 任意内容（含换行/TAB）都不会串位。
parse_remote() {
  python3 - "$1" <<'PY'
import sys, json, base64
try:
    with open(sys.argv[1], encoding='utf-8', errors='replace') as f:
        raw = f.read()
except Exception:
    sys.exit(1)
try:
    d = json.loads(raw)
except Exception:
    sys.exit(1)
if not isinstance(d, dict):
    sys.exit(1)
ver = d.get('version') or d.get('tag_name') or ''
date = d.get('releaseDate') or d.get('published_at') or ''
note = d.get('changelog') or d.get('body') or ''
sha = d.get('sha256') or ''

# 🔴🔴🔴 v1.2.52：**按清单形状分派取下载 URL**（这是本版修的头号 bug）
#
# ★ 实机事故（2026-12-13 22:52，老板反馈「下载完了就如图这样了 · 不能自动更新」）：
#   NAS 上 server.log 明确记录：
#     下载失败 https://api.github.com/repos/xandy0209/FnHub/releases/480461597 : timed out
#     下载失败 https://ghfast.top/…/releases/480461597 : HTTP 403
#     自动更新失败: 下载的安装包异常（仅 6435 字节），已中止（应用未卸载）
#   ★ 取回 NAS 上那个「安装包」一看 —— **6435 字节的 JSON**，
#     内容是 GitHub Release API 的响应体：
#       {"url":"https://api.github.com/repos/xandy0209/FnHub/releases/480461597", …}
#
# ★★ 根因（不是网络问题，是**取错字段**）：
#   GitHub Release API 的 JSON **顶层就有一个 `url` 字段**，
#   它的值是 **API 端点自己**（releases/480461597），不是文件下载直链。
#   而老代码的取值顺序是：
#       url = d.get('downloadUrl') or d.get('url') or ''
#       if not url and isinstance(d.get('assets'), list):   ← 永远进不去
#           url = a.get('browser_download_url', '')
#   ⇒ `downloadUrl` 是**我们 version.json 独有**的字段，Release API 没有
#     ⇒ 落到 `d.get('url')` ⇒ 拿到 API 端点 ⇒ **assets 分支永远不执行**
#     ⇒ 下载 API 端点得到 JSON（6435 字节）⇒ 校验失败 ⇒ 自动更新中止。
#
# ★ 为什么以前没炸：GitHub API 是**兜底源**（候选列表第 1 位，但只有
#   raw/CDN 源都不可达时才轮到它）⇒ 平时走 version.json（有 downloadUrl）
#   一直是对的 ⇒ **版本号取对了、URL 取错了**，属"静默错源"。
#   v1.2.41「多源取最大版本号」把 GitHub API 提到第 1 位后，
#   一旦它可达就会**稳定复现**。
#
# ⇒ 正解：**按形状分派**，而不是靠字段名撞运气。
#   · 有 `assets` 列表 ⇒ 这是 **GitHub Release API 形状** ⇒ 只能从 assets 取
#   · 否则 ⇒ 这是 **version.json 形状** ⇒ 取 downloadUrl / url
url = ''
assets = d.get('assets')
if isinstance(assets, list) and assets:
    # ── 形状 A：GitHub Release API ──
    # ⚠️ 这个形状下**绝不能**看顶层 `url`（那是 API 端点自己）。
    for a in assets:
        if not isinstance(a, dict):
            continue
        if str(a.get('name', '')).endswith('.fpk'):
            # ★ 只认 browser_download_url（真正的文件直链）；
            #   asset 的 `url` 也是 API 端点（releases/assets/<id>）⇒ 同样不能用。
            url = a.get('browser_download_url', '') or ''
            # 🔴🔴🔴 v1.2.42：GitHub Release API 的 asset 带 **digest** 字段
            #   （形如 "sha256:abc123…"）⇒ 这是**唯一**能在不读 version.json
            #   的情况下拿到校验和的来源 ⇒ 不取就白白浪费一个高质量源。
            _dg = str(a.get('digest') or '')
            if _dg.lower().startswith('sha256:'):
                sha = _dg.split(':', 1)[1].strip()
            break
    # ⚠️ 找不到 .fpk asset ⇒ 留空（⇒ 上层判为该源不可用，顺延到下一个源）
    #   绝不能退化成顶层 url（那是 API 端点）。
else:
    # ── 形状 B：version.json（我们自己的清单）──
    # 同时认 downloadUrl 与 url（version.json 两个字段都写同一地址，
    # 但外部自托管清单可能只给其中一个）。
    url = d.get('downloadUrl') or d.get('url') or ''

# ★★ v1.2.52 安全网：**下载 URL 必须是文件直链**，不能是 API 端点 / JSON 接口。
#   判定：GitHub 的 API 端点一定带 /api.github.com/ 或 /releases/<纯数字>。
#   命中 ⇒ 直接判定该源**不可用**（返回空 URL ⇒ 上层顺延到下一个源），
#   而不是把一个「下载下来是 JSON」的地址交给下载器。
if url and ('api.github.com' in url
            or ('/releases/' in url and url.rstrip('/').split('/')[-1].isdigit())):
    sys.stderr.write('[parse_remote] 拒绝 API 端点当下载地址: %s\n' % url)
    url = ''
# 逐字段 base64（utf-8）⇒ 换行 / TAB / 引号都安全
for v in (ver, url, date, note, sha):
    sys.stdout.write(base64.b64encode(str(v).encode('utf-8')).decode('ascii') + "\n")
PY
}

# 解析已下载到本地的清单文件；成功则填充 R_VERSION/R_URL/R_DATE/R_NOTE/R_SHA，返回 0
parse_manifest() {
  R_VERSION=""; R_URL=""; R_DATE=""; R_NOTE=""; R_SHA=""
  local tmp="$1"
  [ -s "$tmp" ] || return 1
  # 首字节必须是 JSON（5b='[' / 7b='{' / ef=BOM），否则视为无效响应
  local first="$(head -c 1 "$tmp" 2>/dev/null | od -An -tx1 2>/dev/null | tr -d ' \n')"
  case "$first" in 5b|7b|ef) ;; *) return 1 ;; esac
  # ★ v1.1.99：parse_remote 现在输出 **5 行 base64**（每行一个字段）
  #   ⇒ 用 sed -n 'Np' 按行取，再 base64 -d 解码。
  #   （原来用 `cut -fN` 拆 TAB 单行，changelog 含换行时会串位 —— 见 parse_remote 注释）
  #   ⚠️ 用 5 个独立变量而非数组：避免 heredoc + 数组展开在老 bash 上的边界问题。
  local out
  out="$(parse_remote "$tmp" 2>/dev/null)"
  [ -z "$out" ] && return 1
  R_VERSION="$(printf '%s\n' "$out" | sed -n '1p' | base64 -d 2>/dev/null)"
  R_URL="$(printf '%s\n' "$out" | sed -n '2p' | base64 -d 2>/dev/null)"
  R_DATE="$(printf '%s\n' "$out" | sed -n '3p' | base64 -d 2>/dev/null)"
  R_NOTE="$(printf '%s\n' "$out" | sed -n '4p' | base64 -d 2>/dev/null)"
  R_SHA="$(printf '%s\n' "$out" | sed -n '5p' | base64 -d 2>/dev/null)"
  # 统一去掉版本号前导的 v（GitHub tag 多为 v1.2.0，version.json 多为 1.2.0），
  # 前端展示时统一用 'v' + latest，避免重复前缀。
  R_VERSION="${R_VERSION#v}"
  # 仅接受形如 x.y.z 的版本号；远程若返回错误页/非 JSON（如代理拦截页），
  # 此处直接否决，避免把垃圾值带进 ver_compare 触发算术错误。
  case "$R_VERSION" in
    [0-9]*.[0-9]*.[0-9]*) : ;;
    *) return 1 ;;
  esac
  # 🔴🔴🔴 v1.2.52 第二道防线：**下载 URL 必须有效**，否则该源判为不可用。
  #   ★ 为什么必须在这里拦（不能只靠 parse_remote 内部）：
  #     parse_remote 已能正确取 URL，但「取不到 .fpk asset」「URL 被安全网拒绝」
  #     这两种情况仍会产出**空 URL**。
  #     而老逻辑只校验版本号 ⇒ 一个「版本号对、URL 空」的源会被当成**有效源**，
  #     甚至因为版本号最大而**胜出** ⇒ 最终 downloadUrl 是空的
  #     ⇒ 前端点「立即更新」⇒ 服务端拿空 URL 去下载 ⇒ 必然失败。
  #   ⇒ 这里**必须有 URL 才算该源可用** ⇒ 顺延到下一个源继续找。
  [ -n "$R_URL" ] || return 1
  return 0
}

# 拉取并解析单个远程清单（串行模式 / 自托管单源用）；成功返回 0
get_remote_version() {
  R_VERSION=""; R_URL=""; R_DATE=""; R_NOTE=""; R_SHA=""
  local url="$1"
  [ -z "$url" ] && return 1
  local tmp="${DATA_DIR}/.vercheck.$$"
  curl -fsSL --connect-timeout 3 --max-time 6 \
      -H 'User-Agent: Mozilla/5.0' -o "$tmp" "$url" 2>/dev/null \
      || { rm -f "$tmp"; return 1; }
  parse_manifest "$tmp"
  local rc=$?
  rm -f "$tmp"
  return $rc
}

# --------------------------- 路由分发 ---------------------------
REQ_METHOD="${REQUEST_METHOD:-GET}"
URI="${REQUEST_URI:-/}"
QUERY="${QUERY_STRING:-}"

# 剥掉 /cgi/ThirdParty/fnhub/index.cgi 前缀，得到相对路径
REL="$URI"
case "$REL" in
    */index.cgi/*) REL="/${REL#*/index.cgi/}" ;;
    */index.cgi)   REL="/" ;;
    *)             REL="/${REL#/}" ;;
esac
REL="${REL%%\?*}"
[ -z "$REL" ] && REL="/"

case "$REL" in
    /api/version)
        # 检查远程最新版本，与本地安装版本比较，返回是否可更新。
        # 附带逐源诊断（attempts：每个候选的 curl 退出码 / HTTP 状态码），
        # 用于在网络受限环境（内地 NAS）精确定位"哪个源、以何种方式失败"。
        CUR="$APP_VERSION"
        R_VERSION=""; R_URL=""; R_DATE=""; R_NOTE=""; R_SHA=""; CHECK_ERR=1
        VIA=""
        ATTEMPTS=""
        # 🔴🔴🔴 v1.2.42：多源取最大版本号时用的「当前最优」缓存。
        #   ⚠️ set -u 下必须先给默认值，否则 CGI 整体崩（前端表现为"检查失败"）。
        _BEST_VER=""; _BEST_URL=""; _BEST_DATE=""; _BEST_NOTE=""
        _BEST_SHA=""; _BEST_VIA=""
        # ⚠️ set -u 下必须先给默认值：NAS 生产环境不会设置该变量，
        #    直接引用会导致 unbound variable 使 CGI 整体崩溃（前端表现为"检查失败"）
        FNHUB_VERSION_URL="${FNHUB_VERSION_URL:-}"
        if [ -n "$FNHUB_VERSION_URL" ]; then
            # 自托管 / 测试：仅用单一清单地址（串行）
            for u in $FNHUB_VERSION_URL; do
                if get_remote_version "$u"; then CHECK_ERR=0; VIA="$u"; break; fi
                ATTEMPTS="${ATTEMPTS}${u}	exit=99	http=0
"
            done
        else
            # 默认**并行**探测所有候选（总耗时≈单源超时），按以下优先级取首个成功者。
            # 排序原则：实时性优先 —— raw 与 gh 反代直读 GitHub，无 CDN 滞后，排前面。
            #
            # ★ v1.2.0 修：**移除 jsDelivr 源**（两个硬伤，都会导致「更新后拿不到新版本」）：
            #   ① **@main 的缓存 TTL = 7 天**（max-age=604800）
            #      ⇒ 升级后 7 天内这些源一直返回旧 version.json
            #      ⇒ 旧 sha256 与新安装包不匹配 ⇒ 自动更新在校验那一步失败。
            #   ② **@<tag> 的缓存是 immutable（1 年）且随 tag 首次索引锁定内容**
            #      ⇒ 移动过 tag 的话，缓存会**永久**指向旧提交。
            #      ⚠️ 连 purge API 也救不回来（走代理还会 502）。
            #   ⇒ jsDelivr「能访问但内容陈旧」比「访问失败」更危险
            #      （失败会顺延到下一个源，陈旧会被当成有效答案）。
            #
            # 替代：GitHub Releases API（无需鉴权，读的是 Release 的最新版本，
            #       **不受任何 CDN 缓存影响**，且能拿到 asset 的真实大小）。
            # 保留 raw + 4 个 gh 反代（TTL 60~300s，走 main 分支 ⇒ 无 immutable 问题）。
            #
            # 🔴🔴🔴 v1.2.42 根因修复（老板 2026-12-13 实机反馈「监测不到 41 版本」）：
            #   老实现是「**第一个能解析的源就 break**」⇒ 而排在最前面的
            #   raw.githubusercontent.com 是 **CDN 缓存**（cache-control: max-age=300，
            #   实测 x-cache: HIT / source-age: 268）⇒ 发布后 5 分钟内它仍返回
            #   **旧版本号**（HTTP 200 + 合法 JSON ⇒ 判定「成功」）
            #   ⇒ 后面真正能看到新版的 api.github.com（max-age=60）**根本不会被读**。
            #
            #   正解：**不 break —— 解析所有可达的源，取版本号最大者**。
            #   ⇒ 任一源缓存滞后都不影响结果（取最大只会更「新」，不会更旧）。
            #   ⇒ 同时把「高时效源」排在前面，便于在 via 字段里展示实际来源。
            #
            # ⚠️ 取最大值的正确性：所有源都指向**同一个仓库**的同一个版本，
            #    版本号只会单调递增 ⇒ 取最大值 ≡ 取最新版。
            #    （不会出现某源报了个假的高版本号：解析层已强制 x.y.z 形态。）
            CANDIDATES="
https://api.github.com/repos/xandy0209/FnHub/releases/latest
https://api.github.com/repos/xandy0209/FnHub/contents/version.json?ref=main
https://raw.githubusercontent.com/xandy0209/FnHub/main/version.json
https://ghfast.top/https://raw.githubusercontent.com/xandy0209/FnHub/main/version.json
https://gh-proxy.com/https://raw.githubusercontent.com/xandy0209/FnHub/main/version.json
https://ghproxy.net/https://raw.githubusercontent.com/xandy0209/FnHub/main/version.json
https://github.moeyy.xyz/https://raw.githubusercontent.com/xandy0209/FnHub/main/version.json
https://ghproxy.cc/https://raw.githubusercontent.com/xandy0209/FnHub/main/version.json"
            VBASE="${DATA_DIR}/.verprobe.$$"
            mkdir -p "$VBASE" 2>/dev/null || VBASE="/tmp/.verprobe.$$"
            N=0
            for u in $CANDIDATES; do
                N=$((N+1))
                (
                    code="$(curl -fsSL --connect-timeout 3 --max-time 6 \
                        -H 'User-Agent: Mozilla/5.0' \
                        -H 'Accept: application/vnd.github.raw' \
                        -o "$VBASE/$N.out" \
                        -w '%{http_code}' "$u" 2>/dev/null)"
                    echo "$?" > "$VBASE/$N.exit"
                    echo "${code:-0}" > "$VBASE/$N.http"
                ) &
            done
            wait
            N=0
            for u in $CANDIDATES; do
                N=$((N+1))
                ex="$(cat "$VBASE/$N.exit" 2>/dev/null)"
                hc="$(cat "$VBASE/$N.http" 2>/dev/null)"
                ex="${ex:-99}"; hc="${hc:-0}"
                ATTEMPTS="${ATTEMPTS}${u}	exit=${ex}	http=${hc}
"
                # 🔴🔴🔴 v1.2.42：**不 break** —— 逐个解析，取版本号最大者。
                if [ "$ex" = "0" ] && parse_manifest "$VBASE/$N.out"; then
                    _v="$R_VERSION"
                    if [ -z "$_BEST_VER" ]; then
                        _BEST_VER="$_v"; _BEST_URL="$R_URL"; _BEST_DATE="$R_DATE"
                        _BEST_NOTE="$R_NOTE"; _BEST_SHA="$R_SHA"; _BEST_VIA="$u"
                    elif ver_compare "$_v" "$_BEST_VER"; then
                        # ver_compare 返回 0 表示「大于」⇒ 换新的
                        _BEST_VER="$_v"; _BEST_URL="$R_URL"; _BEST_DATE="$R_DATE"
                        _BEST_NOTE="$R_NOTE"; _BEST_SHA="$R_SHA"; _BEST_VIA="$u"
                    fi
                fi
            done
            if [ -n "${_BEST_VER:-}" ]; then
                R_VERSION="$_BEST_VER"; R_URL="$_BEST_URL"; R_DATE="$_BEST_DATE"
                R_NOTE="$_BEST_NOTE"; R_SHA="$_BEST_SHA"; VIA="$_BEST_VIA"
                CHECK_ERR=0
            fi
            rm -rf "$VBASE"
        fi
        # 诊断日志：NAS 上可直接 cat <data-share>/deskdata/version_check.log 查看每次探测结果
        #
        # ⚠️ v1.1.75 修复：原来写死 /tmp/fnhub_version_check.log，
        #    而该文件一旦被别的身份（root）先创建，CGI 以另一身份追加时
        #    就会报 "Permission denied" 并刷进 server.log 的 CGI stderr。
        #    /tmp 是全局共享目录、文件名又太通用，容易和别人撞车。
        #    改写到本应用**自有**的数据目录（DATA_DIR 由 fnOS 分配、属主稳定），
        #    并做多路径兜底：DATA_DIR → /var/apps/<app>/var → /tmp。
        VLOG_FILE=""
        for _vp in "${DATA_DIR}/version_check.log" \
                   "/var/apps/${APP_NAME}/var/version_check.log"; do
            _vd="$(dirname "$_vp")"
            if [ -d "$_vd" ] && [ -w "$_vd" ]; then VLOG_FILE="$_vp"; break; fi
        done
        [ -n "${VLOG_FILE}" ] || VLOG_FILE="/tmp/fnhub_version_check.log"
        {
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] check: err=$CHECK_ERR via=$VIA"
            printf '%s' "$ATTEMPTS" | sed 's/^/    /'
        } >> "${VLOG_FILE}" 2>/dev/null
        AVAIL=0
        if [ "$CHECK_ERR" = "0" ] && [ -n "$R_VERSION" ] && ver_compare "$R_VERSION" "$CUR"; then
            AVAIL=1
        fi
        BODY="$(FN_V_CURRENT="$CUR" FN_V_LATEST="$R_VERSION" FN_V_URL="$R_URL" \
            FN_V_DATE="$R_DATE" FN_V_NOTE="$R_NOTE" FN_V_AVAIL="$AVAIL" \
            FN_V_ERR="$CHECK_ERR" FN_V_SHA="$R_SHA" FN_V_VIA="$VIA" \
            FN_V_ATTEMPTS="$ATTEMPTS" \
            python3 - <<'PY'
import json, os
attempts = []
for line in os.environ.get("FN_V_ATTEMPTS", "").splitlines():
    parts = line.split("\t")
    if not parts or not parts[0].strip():
        continue
    d = {"url": parts[0].strip()}
    for kv in parts[1:]:
        if "=" in kv:
            k, v = kv.split("=", 1)
            try:
                d[k.strip()] = int(v.strip())
            except ValueError:
                d[k.strip()] = v.strip()
    attempts.append(d)
print(json.dumps({
    "current": os.environ.get("FN_V_CURRENT", ""),
    "latest": os.environ.get("FN_V_LATEST", ""),
    "updateAvailable": os.environ.get("FN_V_AVAIL", "0") == "1",
    "checkError": os.environ.get("FN_V_ERR", "1") == "1",
    "via": os.environ.get("FN_V_VIA", ""),
    "attempts": attempts,
    "downloadUrl": os.environ.get("FN_V_URL", ""),
    "sha256": os.environ.get("FN_V_SHA", ""),
    "releaseDate": os.environ.get("FN_V_DATE", ""),
    "changelog": os.environ.get("FN_V_NOTE", ""),
}, ensure_ascii=False))
PY
        )"
        [ -z "$BODY" ] && BODY="{\"current\":\"$CUR\",\"latest\":\"$R_VERSION\",\"updateAvailable\":$AVAIL,\"checkError\":$CHECK_ERR,\"via\":\"$VIA\"}"
        http_json "200 OK" "$BODY"
        exit 0
        ;;

    /api/config)
        if [ "$REQ_METHOD" = "GET" ]; then
            [ -f "$CFG_FILE" ] || { echo '{}' > "$CFG_FILE"; chmod 644 "$CFG_FILE"; }
            # ⚠️ v1.1.99（老板反馈「图片和壁纸中的各个图片默认路径为什么没有显示，
            #   默认显示的为空」）：
            #   存量配置可能**缺 key**（例如配置文件被重写/污染过），
            #   直接原样输出 ⇒ 前端拿不到值 ⇒ 界面显示为空。
            #   正解：**用出厂默认补齐缺失的 key**（只补缺失，不覆盖用户已有值）。
            #   ★ 补齐结果是「读时补」—— **不写回磁盘**，
            #     避免把出厂默认当成用户数据持久化（用户真正保存时才落盘）。
            #
            #   实现用 python3（fnOS 自带）：json_tool.awk 的 parse 模式
            #   **不支持跨行数组**（如 FndeskMenu），走 awk 会解析失败。
            #   python3 不可用时回退到原始文件，绝不返回空。
            _CFG_OUT="${DATA_DIR}/.cfg_out.$$"
            if command -v python3 >/dev/null 2>&1; then
                python3 - "$CFG_FILE" "${SEED_DIR}/fnhub.json" > "$_CFG_OUT" 2>/dev/null <<'PY'
import json, sys
cfg_path, seed_path = sys.argv[1], sys.argv[2]


def load(p):
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


cfg = load(cfg_path)
seed = load(seed_path)
# 只补**缺失**的 key：用户已有值（含 null / 空串）一律保留
for k, v in seed.items():
    if k not in cfg:
        cfg[k] = v
print(json.dumps(cfg, ensure_ascii=False, indent=2))
PY
            fi
            if [ -s "$_CFG_OUT" ]; then
                # 显式输出头（Content-Length 用字节数），避免网关截断
                http_json_file "200 OK" "$_CFG_OUT"
                rm -f "$_CFG_OUT"
            else
                # 补齐失败（python3 不可用 / 配置损坏）⇒ 回退原始文件，绝不返回空
                rm -f "$_CFG_OUT"
                http_json_file "200 OK" "$CFG_FILE"
            fi
            exit 0
        fi
        # POST：body 形如 {"key": value, ...}，批量写入
        BODY=$(read_body)
        # 诊断：记录原始 body 与解析结果（可用 FNHUB_DEBUG=1 关闭）
        if [ "${FNHUB_DEBUG:-0}" = "1" ]; then
            {
                echo "=== ts=$(date '+%F %T') pid=$$ ==="
                echo "CONTENT_LENGTH=[${CONTENT_LENGTH:-unset}]"
                echo "CONTENT_TYPE=[${CONTENT_TYPE:-unset}]"
                echo "BODY_BYTES=$(printf '%s' "$BODY" | wc -c | tr -d ' ')"
                echo "BODY_RAW=[$BODY]"
                echo "--- parsed ---"
                printf '%s' "$BODY" | json_parse_kv 2>&1
                echo "--- end ---"
            } >> "${DATA_DIR}/debug.log" 2>&1
        fi
        [ -z "$BODY" ] && { fail "请求体为空"; exit 0; }
        [ -f "$CFG_FILE" ] || echo '{}' > "$CFG_FILE"

        # 解析请求体为 key<TAB>value（正确处理字符串里的逗号与转义引号）
        KV="${CFG_FILE}.kv.$$"
        printf '%s' "$BODY" | json_parse_kv > "$KV"

        # 过滤掉空值（保留 "0"、"-1" 这类合法值）
        grep -v '^$' "$KV" | awk -F'\t' 'length($1)>0 && length($2)>0' > "${KV}.clean"
        CNT=$(wc -l < "${KV}.clean" | tr -d ' ')

        # ---- null 值规范化（2026-11-13 新增）----
        #
        # 症状：某个开关字段（Fndesk_taskbar）在配置里是 null，
        #       界面上却因为「null → 回退默认值」显示成「开启」——
        #       界面在骗人，实际 runtime 判 `num(null,0) !== 1` → 不生效。
        #
        # 成因：前端 saveField 里 `if (f.numeric) val = parseInt(val, 10)`，
        #       当 val 为 null/undefined 时 parseInt 得 NaN，
        #       JSON.stringify({k: NaN}) → {"k":null} ⇒ 后端原样写入 null。
        #
        # 这里在服务端兜底：null 一律按该字段的 **runtime 缺省行为** 归一化
        #（见 SWITCH_NULL_DEFAULTS 表）。
        # 注意：不能用 offValue —— offValue 是「用户主动关掉」的结果值，
        #       而 runtime 缺省是「没配置时」的行为，两者语义不同。
        #       （v1.1.81 起 nasNameDisplay 的两者恰好都是 2，
        #        但只要任一侧改动，这里都必须跟着改表，不能靠巧合。）
        normalize_null_values "${KV}.clean" || true

        # ---- 外链媒体资源本地化（2026-11-13 新增）----
        #
        # 主题库里的图片都是外链 URL，直接写进配置会导致 apply 流程
        # 找不到本地文件 → 资源被跳过 → 系统里毫无变化。
        # 这里先把外链下载到本地（按固定名落盘），再把配置改成本地路径。
        if [ "$CNT" -gt 0 ]; then
            localize_external_media "${KV}.clean" || true
        fi

        # ---- appTitle 与 appTitle2 联动（2026-11-11）----
        #
        # FnDesk 原版是「双标题」语义：
        #   appTitle  = 标签页可见时的标题
        #   appTitle2 = 切到别的标签页时（隐藏时）的标题
        # 但本应用已按用户要求改成「统一成单一标题」——
        #   · bundle 的 R3() 改成动态读 appTitle
        #   · fndesk.js 的 visibilitychange 两个分支都用 appTitle
        # 而 appTitle2 在 UI 上没有输入框 ⇒ 用户无法控制它，
        # 留着旧值「Stone‘s Wish」只会造成配置自相矛盾。
        #
        # 所以：**用户改 appTitle 时，同步覆盖 appTitle2**，
        # 保证配置文件里两个字段始终一致，将来若恢复双标题语义也不会错乱。
        if grep -q '^appTitle	' "${KV}.clean" 2>/dev/null; then
            AT_VAL=$(awk -F'\t' '$1=="appTitle"{print $2; exit}' "${KV}.clean")
            if [ -n "$AT_VAL" ]; then
                # 值形如 "MyNas"（已带引号的 JSON 字符串字面量）
                printf 'appTitle2\t%s\n' "$AT_VAL" >> "${KV}.clean"
                CNT=$((CNT + 1))
            fi
        fi

        if [ "$CNT" -gt 0 ]; then
            if json_merge_file "$CFG_FILE" "${KV}.clean"; then
                # ---- 卸载还原开关：把用户选择同步到独立标记文件 ----
                # 卸载回调以 root 运行，可能读不到/来不及读 CFG_FILE
                #（卸载时 data-share 可能已被清理），所以额外落一份纯文本
                # 标记，内容只有 0 / 1。读取优先级见 uninstall_callback。
                AR_VAL=$(awk -F'\t' '$1=="autoRestoreOnUninstall"{gsub(/[^0-9]/,"",$2);print $2; exit}' "${KV}.clean" 2>/dev/null)
                if [ "$AR_VAL" = "0" ] || [ "$AR_VAL" = "1" ]; then
                    printf '%s\n' "$AR_VAL" > "${DATA_DIR}/auto_restore" 2>/dev/null || true
                    chmod 644 "${DATA_DIR}/auto_restore" 2>/dev/null || true
                fi
                rm -f "$KV" "${KV}.clean"
                ok "配置已保存（$CNT 项）"
            else
                rm -f "$KV" "${KV}.clean"
                fail "配置写入失败"
            fi
        else
            rm -f "$KV" "${KV}.clean"
            fail "请求体没有可解析的键值"
        fi
        exit 0
        ;;

    /api/fndesk-config)
        if [ -f "$FND_CFG" ]; then
            http_json_file "200 OK" "$FND_CFG"
        else
            http_json "200 OK" '{}'
        fi
        exit 0
        ;;

    # ------------------------------------------------------------------
    # /api/sync  已移除（2026-11-10，用户要求）
    #
    # 原功能：把本应用配置写回 FnDesk 的 fnhub.json + theme_list.json，
    #           再调用 apply_to_system 应用到系统。
    #
    # 移除原因：个性化中心与 FnDesk 应完全解耦 —— 改本应用不该动 FnDesk 的数据，
    #           也不需要「先同步再应用」两步。直接用 /api/apply 即可生效。
    #
    # 如需恢复：把本应用的配置单向导入 FnDesk（只读 FnDesk，不写回），
    #           用 /api/fndesk-config + /api/config 组合即可，不要写 FnDesk。
    # ------------------------------------------------------------------

    /api/apply)
        # 只做「应用到系统」，不重写 FnDesk 配置
        # 供前端在用户改完 FnDesk 侧配置后单独触发
        if ! is_root; then
            fail "未获得 root 权限，无法写入系统目录"
            exit 0
        fi

        # ⚠★⚠★ 内部模式（由 apply_worker.sh 以 FNHUB_INTERNAL=1 调起）
        #
        #   此时父进程（浏览器那次请求）已经拿到响应并结束，
        #   所以这里可以放心地直接写 /usr/trim/www/ —— 触发 nginx 重建
        #   不会切断任何在途连接。
        #
        #   内部模式不输出 HTTP 响应（响应由外层已发完）。
        if [ "${FNHUB_INTERNAL:-0}" = "1" ]; then
            apply_to_system 1
            # 🔴🔴🔴 2026-12-13：等 nginx 重建完成后复查三件套。
            #   这是「升级后除了登录页外个性化全废」的**最后一道防线** ——
            #   nginx 的重建是异步的（实测 13 秒以上），
            #   会用重建开始那一刻的旧 zip 快照**覆盖**我们刚写进 www/ 的内容。
            #   实测症状：日志报「生效 11 / 失败 0」（假绿），
            #   而 www/runtime.js 变回 727(NOOP)、index.html 变回无指纹的裸标签。
            #   ⚠️ 放在这里 ⇒ 手动 apply 与升级自动下发**两条路径都覆盖**。
            if verify_and_repair_triple; then
                log_debug "三件套复查：通过"
            else
                log_debug "三件套复查：✗ 最终状态仍不一致（计入失败）"
                FAILED_COUNT="$(( ${FAILED_COUNT:-0} + 1 ))"
            fi
            log_debug "内部模式完成：生效 $APPLIED_COUNT / 跳过 $SKIPPED_COUNT / 失败 $FAILED_COUNT"
            # 🔴🔴 v1.2.41：把结果**打到 stdout**（不是只进 debug.log）。
            #   post_upgrade.sh 的后台体靠这一行判定「下发是否成功」⇒
            #   缺了它，重试逻辑看不到任何成功标记 ⇒ 永远重试到耗尽。
            #   ⚠️ 只在「自动下发」场景打印（FNHUB_APPLY_INTERNAL=1），
            #      避免污染 apply_worker.sh 的正常输出。
            if [ "${FNHUB_APPLY_INTERNAL:-0}" = "1" ]; then
                printf 'FNHUB_APPLY_RESULT 生效 %s / 跳过 %s / 失败 %s\n' \
                    "${APPLIED_COUNT:-0}" "${SKIPPED_COUNT:-0}" "${FAILED_COUNT:-0}"
            fi
            exit 0
        fi

        # ---- 正常模式：先把响应发给浏览器，再让后台去写 www/ ----
        #
        # 绝不能在这里直接调 apply_to_system：那会写 /usr/trim/www/，
        # 触发 nginx 的 ngx_http_trim_recover 模块停启 nginx，
        # 把当前这条 CGI 连接切断 → 浏览器 fetch() 抛 "Failed to fetch"。
        #
        # 正确顺序：响应先走 → 后台 worker 再写。
        APPLY_LIST=$(resolve_apply_list)
        [ -z "$APPLY_LIST" ] && APPLY_LIST="$APPLY_RESOURCES"
        for r in $APPLY_RESOURCES; do
            case " $APPLY_LIST " in
                *" $r "*) ;;
                *) APPLY_LIST="$APPLY_LIST $r" ;;
            esac
        done

        ok "正在应用到 fnOS 系统…"
        spawn_apply_worker "$APPLY_LIST"
        exit 0
        ;;

    /api/theme-libs)
        if [ "$REQ_METHOD" = "GET" ]; then
            [ -f "$THEME_LIB_FILE" ] || echo '[]' > "$THEME_LIB_FILE"
            http_json_file "200 OK" "$THEME_LIB_FILE"
            exit 0
        fi
        BODY=$(read_body)
        if [ -n "$BODY" ]; then
            printf '%s' "$BODY" > "$THEME_LIB_FILE.tmp.$$" && chmod 644 "$THEME_LIB_FILE.tmp.$$" && mv -f "$THEME_LIB_FILE.tmp.$$" "$THEME_LIB_FILE"
            ok "主题库源列表已保存"
        else
            fail "请求体为空"
        fi
        exit 0
        ;;

    /api/themes)
        if [ "$REQ_METHOD" = "GET" ]; then
            [ -f "$THEME_FILE" ] || echo '[]' > "$THEME_FILE"
            http_json_file "200 OK" "$THEME_FILE"
            exit 0
        fi
        BODY=$(read_body)
        if [ -n "$BODY" ]; then
            printf '%s' "$BODY" > "$THEME_FILE.tmp.$$" && chmod 644 "$THEME_FILE.tmp.$$" && mv -f "$THEME_FILE.tmp.$$" "$THEME_FILE"
            ok "主题数据已保存"
        else
            fail "请求体为空"
        fi
        exit 0
        ;;

    /api/proxy)
        # 跨域代理：拉远程 JSON（theme.json / bg_list 等）
        URL=$(query_get "$QUERY" url)
        if [ -z "$URL" ]; then
            fail "缺少 url 参数"
            exit 0
        fi
        URL=$(url_decode "$URL")
        case "$URL" in
            http://*|https://*) ;;
            *) fail "仅支持 http/https"; exit 0 ;;
        esac
        RESP_FILE="${LIB_DIR}/proxy.$$"
        curl -sL --max-time 30 -H 'User-Agent: Mozilla/5.0' -o "$RESP_FILE" "$URL" 2>/dev/null

        # ★ 主题库「默认进行加载」的离线兜底：
        #   真机首次打开时若外链超时 / 返回 HTML 错误页，旧版会让主题库
        #   直接变空且不再重试。这里先校验远程内容确实是 JSON，失败则
        #   回退到安装时播种的出厂快照（按 URL 的 md5 命名，与 seed/theme_cache
        #   及 preview.py 的 cache_key 完全一致）。
        #   首字节：5b='['、7b='{'、ef=UTF-8 BOM（后面 nobom 会剥掉）。
        #   没有 od 的环境退化为「文件非空即有效」，保持原行为。
        VALID=0
        if [ -s "$RESP_FILE" ]; then
            FIRST="$(head -c 1 "$RESP_FILE" 2>/dev/null | od -An -tx1 2>/dev/null | tr -d ' \n')"
            case "$FIRST" in
                5b|7b|ef|'') VALID=1 ;;
            esac
        fi
        if [ "$VALID" != "1" ]; then
            CLEAN_URL="$(printf '%s' "$URL" | sed 's/[?&]v=[0-9]*$//')"
            SNAP_KEY="$(printf '%s' "$CLEAN_URL" | md5sum 2>/dev/null | awk '{print $1}')"
            if [ -z "$SNAP_KEY" ] && command -v python3 >/dev/null 2>&1; then
                SNAP_KEY="$(CLEAN_URL="$CLEAN_URL" python3 -c 'import os,hashlib;print(hashlib.md5(os.environ["CLEAN_URL"].encode()).hexdigest())' 2>/dev/null)"
            fi
            SNAP_FILE="${LIB_DIR}/fnhub_theme_cache/${SNAP_KEY}.json"
            if [ -n "$SNAP_KEY" ] && [ -s "$SNAP_FILE" ]; then
                cp -f "$SNAP_FILE" "$RESP_FILE" 2>/dev/null
                log_debug "proxy 远程不可用，回退出厂快照 ${SNAP_KEY}.json：$URL"
            fi
        fi
        if [ ! -s "$RESP_FILE" ]; then
            rm -f "$RESP_FILE"
            fail "远程拉取失败：$URL"
            exit 0
        fi
        # ⚠️ 必须剥 BOM：远程壁纸库源里有的带 UTF-8 BOM（实测 bg_jy0813.json），
        #    前端 JSON.parse 遇到 BOM 会直接抛 "Unexpected UTF-8 BOM"。
        http_json_file_nobom "200 OK" "$RESP_FILE"
        rm -f "$RESP_FILE"
        exit 0
        ;;

    /api/proxy-json)
        # 带元信息的跨域代理（对齐 FnDesk 的 api/proxy-json）
        #
        # FnDesk 前端在新增主题库时调这个端点，期待返回体里带 _meta，
        # 但 FnDesk 的实现只是原样透传，而所有远程主题库都是纯数组、
        # 不含 _meta —— 那条分支实际从未生效（死代码）。
        # 这里由 lib_meta.py 负责补齐：数组 → 到官方清单 theme_list.json
        # 按 URL 匹配出 {name,desc,from} 后合并进 _meta。
        URL=$(query_get "$QUERY" url)
        if [ -z "$URL" ]; then
            fail "缺少 url 参数"
            exit 0
        fi
        URL=$(url_decode "$URL")
        case "$URL" in
            http://*|https://*) ;;
            *) fail "仅支持 http/https"; exit 0 ;;
        esac
        RESP_FILE="${LIB_DIR}/proxyjson.$$"
        if [ -x /usr/bin/python3 ] && [ -f "${UI_DIR}/lib_meta.py" ]; then
            /usr/bin/python3 "${UI_DIR}/lib_meta.py" "$URL" > "$RESP_FILE" 2>/dev/null
        else
            # 没有 python3 时退化为普通代理（无 _meta）
            curl -sL --max-time 30 -H 'User-Agent: Mozilla/5.0' -o "$RESP_FILE" "$URL" 2>/dev/null
        fi
        if [ ! -s "$RESP_FILE" ]; then
            rm -f "$RESP_FILE"
            fail "远程拉取失败：$URL"
            exit 0
        fi
        # 同 /api/proxy：剥掉 UTF-8 BOM，否则前端 JSON.parse 会失败
        http_json_file_nobom "200 OK" "$RESP_FILE"
        rm -f "$RESP_FILE"
        exit 0
        ;;

    /api/monitor)
        # 系统监控数据（存储 / 处理器内存显卡 / 温度散热 / 能耗）
        #
        # ⚠️ 为什么这里要转发到 9910 而不是自己采集：
        #   采集逻辑在 monitor_collect.py（Python 标准库实现），需要后台线程做
        #   CPU / RAPL 功耗的差分采样。fnOS 直连 CGI 这条路径（/cgi/ThirdParty/...）
        #   不经过 Python 服务，采集能力拿不到 —— 所以统一转发给本机 9910。
        #   9910 就是本应用自己起的 HTTP 服务，同机直连不受影响。
        #
        # 临时文件放 TMPDIR（不用 DATA_DIR）：CGI 可能在应用未完全初始化时
        # 被调用，那时 share 目录未必可写。
        MON_URL="http://127.0.0.1:9910/api/monitor"
        MON_FILE="${TMPDIR:-/tmp}/fnhub_monitor.$$"
        if curl -s --max-time 8 -o "$MON_FILE" "$MON_URL" 2>/dev/null && [ -s "$MON_FILE" ]; then
            http_json_file_nobom "200 OK" "$MON_FILE"
        else
            http_json "503 Service Unavailable" '{"success":false,"available":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
        fi
        rm -f "$MON_FILE"
        exit 0
        ;;

    /api/monitor/history)
        # 处理器历史序列（趋势图数据源）：?metric=cpu&range=1h
        # 或多指标一次取回：?metrics=cpu,load1&range=1h
        # 同样转发给本机 9910 —— 历史库在采集服务那边（CGI 进程不持有连接）。
        MH_METRIC=$(query_get "$QUERY" metric)
        MH_METRIC=$(url_decode "$MH_METRIC")
        MH_METRICS=$(query_get "$QUERY" metrics)
        MH_METRICS=$(url_decode "$MH_METRICS")
        MH_RANGE=$(query_get "$QUERY" range)
        MH_RANGE=$(url_decode "$MH_RANGE")
        [ -z "$MH_RANGE" ] && MH_RANGE=1h
        case "$MH_RANGE" in
            10m|1h|6h|24h|7d|all) ;;
            *) MH_RANGE=1h ;;
        esac
        MH_URL="http://127.0.0.1:9910/api/monitor/history?range=${MH_RANGE}"
        if [ -n "$MH_METRIC" ]; then
            MH_URL="${MH_URL}&metric=${MH_METRIC}"
        fi
        if [ -n "$MH_METRICS" ]; then
            MH_URL="${MH_URL}&metrics=${MH_METRICS}"
        fi
        MH_FILE="${TMPDIR:-/tmp}/fnhub_mhist.$$"
        if curl -s --max-time 15 -o "$MH_FILE" "$MH_URL" 2>/dev/null && [ -s "$MH_FILE" ]; then
            http_json_file_nobom "200 OK" "$MH_FILE"
        else
            http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
        fi
        rm -f "$MH_FILE"
        exit 0
        ;;

    /api/monitor/thresholds)
        # 系统监控阈值门限配置：GET 读 / POST 写
        # 同样转发给本机 9910 —— 配置文件的读写在采集服务那边（要 root 才能写 var 目录）。
        TH_FILE="${TMPDIR:-/tmp}/fnhub_th.$$"
        if [ "$REQ_METHOD" = "POST" ]; then
            TH_BODY="$(read_body)"
            if [ -z "$TH_BODY" ]; then
                http_json "400 Bad Request" '{"success":false,"error":"请求体为空"}'
                rm -f "$TH_FILE"
                exit 0
            fi
            printf '%s' "$TH_BODY" > "$TH_FILE.req"
            if curl -s --max-time 15 -X POST \
                   -H "Content-Type: application/json" \
                   --data-binary "@$TH_FILE.req" \
                   -o "$TH_FILE" "http://127.0.0.1:9910/api/monitor/thresholds" 2>/dev/null && [ -s "$TH_FILE" ]; then
                http_json_file_nobom "200 OK" "$TH_FILE"
            else
                http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
            fi
            rm -f "$TH_FILE" "$TH_FILE.req"
        else
            if curl -s --max-time 15 -o "$TH_FILE" "http://127.0.0.1:9910/api/monitor/thresholds" 2>/dev/null && [ -s "$TH_FILE" ]; then
                http_json_file_nobom "200 OK" "$TH_FILE"
            else
                http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
            fi
            rm -f "$TH_FILE"
        fi
        exit 0
        ;;

    /api/monitor/alerts|/api/monitor/alerts/test|/api/monitor/alerts/status)
        # ⚠️ v1.1.84：超阈值告警通知配置。
        #   GET  /api/monitor/alerts         读配置
        #   POST /api/monitor/alerts         写配置
        #   POST /api/monitor/alerts/test    测试推送
        #   GET  /api/monitor/alerts/status  推送状态
        #   同样转发给本机 9910 —— 告警判定与推送都在采集服务那边跑
        #   （采集服务常驻，浏览器关了也能推）。
        AL_PATH="${REL#/api/monitor}"
        AL_URL="http://127.0.0.1:9910/api/monitor${AL_PATH}"
        AL_FILE="${TMPDIR:-/tmp}/fnhub_al.$$"
        if [ "$REQ_METHOD" = "POST" ]; then
            AL_BODY="$(read_body)"
            printf '%s' "$AL_BODY" > "$AL_FILE.req"
            if [ -s "$AL_FILE.req" ]; then
                if curl -s --max-time 20 -X POST \
                       -H "Content-Type: application/json" \
                       --data-binary "@$AL_FILE.req" \
                       -o "$AL_FILE" "$AL_URL" 2>/dev/null && [ -s "$AL_FILE" ]; then
                    http_json_file_nobom "200 OK" "$AL_FILE"
                else
                    http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
                fi
            else
                http_json "400 Bad Request" '{"success":false,"error":"请求体为空"}'
            fi
            rm -f "$AL_FILE" "$AL_FILE.req"
        else
            if curl -s --max-time 15 -o "$AL_FILE" "$AL_URL" 2>/dev/null && [ -s "$AL_FILE" ]; then
                http_json_file_nobom "200 OK" "$AL_FILE"
            else
                http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
            fi
            rm -f "$AL_FILE"
        fi
        exit 0
        ;;

    /api/cleanup/scan|/api/cleanup/execute|/api/cleanup/execute_batch|/api/cleanup/kinds|/api/cleanup/scope|/api/cleanup/history|/api/cleanup/history_add)
        # 系统清理（系统工具 → 系统清理卡片）
        #
        # ⚠️ 为什么转发到 9910 而不是 CGI 自己实现：
        #   清理逻辑在 cleanup.py（Python 标准库实现），需要线程池并发扫描、
        #   原子写、docker CLI 调用 —— 纯 bash 做不了。
        #   所以统一转发给本机 9910 的 Python 服务（同 /api/storage/* 的做法）。
        #
        # ⚠️ 扫描是**只读**的，但耗时可能到几十秒 ⇒ 超时给足。
        CL_PATH="${REL#/api/cleanup}"
        CL_URL="http://127.0.0.1:9910/api/cleanup${CL_PATH}"
        CL_FILE="${TMPDIR:-/tmp}/fnhub_cleanup.$$"

        if [ "$CL_PATH" = "/execute" ] || [ "$CL_PATH" = "/execute_batch" ] || [ "$CL_PATH" = "/history_add" ] || [ "$CL_PATH" = "/scope" ]; then
            # 这些是写接口：必须 POST + 转发 body
            if [ "$REQ_METHOD" != "POST" ]; then
                http_json "405 Method Not Allowed" '{"success":false,"error":"该接口仅支持 POST"}'
                rm -f "$CL_FILE"
                exit 0
            fi
            CL_BODY=$(read_body)
            if curl -s --max-time 180 -X POST \
                 -H "Content-Type: application/json" \
                 --data-binary "$CL_BODY" \
                 -o "$CL_FILE" "$CL_URL" 2>/dev/null && [ -s "$CL_FILE" ]; then
                http_json_file_nobom "200 OK" "$CL_FILE"
            else
                http_json "503 Service Unavailable" '{"success":false,"error":"清理服务未就绪，请确认应用服务已启动"}'
            fi
        else
            # 只读接口：GET 直接转发（scan 支持 ?kinds=...）
            case "$REL" in
                /api/cleanup/scan)
                    CL_KINDS=$(query_get "$QUERY" kinds)
                    CL_KINDS=$(url_decode "$CL_KINDS")
                    case "$CL_KINDS" in
                        ""|*"/"*".."*|*","*".."*) : ;;
                        *) CL_URL="${CL_URL}?kinds=${CL_KINDS}" ;;
                    esac
                    ;;
            esac
            if curl -s --max-time 180 -o "$CL_FILE" "$CL_URL" 2>/dev/null && [ -s "$CL_FILE" ]; then
                http_json_file_nobom "200 OK" "$CL_FILE"
            else
                http_json "503 Service Unavailable" '{"success":false,"error":"清理服务未就绪，请确认应用服务已启动"}'
            fi
        fi
        rm -f "$CL_FILE"
        exit 0
        ;;

    /api/fnm/status|/api/fnm/install|/api/fnm/upgrade)
        # Fn在线影视插件（fnm-lite）—— 系统工具 → Fn在线影视插件卡片。
        #
        # ⚠️ 为什么转发到 9910 而不是 CGI 自己实现：
        #   安装链路要调 NAS 本机的 appcenter-cli、下载 fpk、校验 sha256、
        #   还要跑 psql 快照桌面布局 —— 纯 bash 做不了。
        #   所以统一转发给本机 9910 的 Python 服务（同 /api/cleanup/* 的做法）。
        #
        # ⚠️ install/upgrade 是写接口：必须 POST + 转发 body。
        FNM_PATH="${REL#/api/fnm}"
        FNM_URL="http://127.0.0.1:9910/api/fnm${FNM_PATH}"
        FNM_FILE="${TMPDIR:-/tmp}/fnhub_fnm.$$"

        if [ "$FNM_PATH" = "/install" ] || [ "$FNM_PATH" = "/upgrade" ]; then
            if [ "$REQ_METHOD" != "POST" ]; then
                http_json "405 Method Not Allowed" '{"success":false,"error":"该接口仅支持 POST"}'
                rm -f "$FNM_FILE"
                exit 0
            fi
            FNM_BODY=$(read_body)
            # ⚠️ 超时给足（120s）：服务端会先拉 GitHub 最新 Release 清单
            #    （多镜像兜底，最坏情况每个源都等满超时）⇒ 可能到 60s+.
            if curl -s --max-time 180 -X POST \
                 -H "Content-Type: application/json" \
                 --data-binary "$FNM_BODY" \
                 -o "$FNM_FILE" "$FNM_URL" 2>/dev/null && [ -s "$FNM_FILE" ]; then
                http_json_file_nobom "200 OK" "$FNM_FILE"
            else
                http_json "503 Service Unavailable" '{"success":false,"error":"插件服务未就绪，请确认应用服务已启动"}'
            fi
        else
            # 只读接口（status）：GET 直接转发
            if curl -s --max-time 90 -o "$FNM_FILE" "$FNM_URL" 2>/dev/null && [ -s "$FNM_FILE" ]; then
                http_json_file_nobom "200 OK" "$FNM_FILE"
            else
                http_json "503 Service Unavailable" '{"success":false,"error":"插件服务未就绪，请确认应用服务已启动"}'
            fi
        fi
        rm -f "$FNM_FILE"
        exit 0
        ;;

    /api/storage/scan)
        # 手动触发一次硬盘巡检（POST）。巡检要跑 smartctl，耗时可达十几秒，
        # 所以统一转发给本机 9910 的采集服务执行。
        SCAN_URL="http://127.0.0.1:9910/api/storage/scan"
        SCAN_FILE="${TMPDIR:-/tmp}/fnhub_scan.$$"
        if [ "$REQ_METHOD" = "POST" ] && \
           curl -s --max-time 120 -X POST -o "$SCAN_FILE" "$SCAN_URL" 2>/dev/null && [ -s "$SCAN_FILE" ]; then
            http_json_file_nobom "200 OK" "$SCAN_FILE"
        else
            http_json "405 Method Not Allowed" '{"success":false,"error":"巡检接口仅支持 POST"}'
        fi
        rm -f "$SCAN_FILE"
        exit 0
        ;;

    /api/storage/history)
        # 单盘巡检历史：?dev=sda&serial=XXX&limit=60
        HIST_DEV=$(query_get "$QUERY" dev)
        HIST_DEV=$(url_decode "$HIST_DEV")
        HIST_SERIAL=$(query_get "$QUERY" serial)
        HIST_SERIAL=$(url_decode "$HIST_SERIAL")
        HIST_LIMIT=$(query_get "$QUERY" limit)
        [ -z "$HIST_LIMIT" ] && HIST_LIMIT=60
        case "$HIST_DEV" in
            ""|*"/"*|*".."*) http_json "400 Bad Request" '{"success":false,"error":"缺少或非法的 dev 参数"}'; exit 0 ;;
        esac
        HIST_URL="http://127.0.0.1:9910/api/storage/history?dev=${HIST_DEV}&serial=${HIST_SERIAL}&limit=${HIST_LIMIT}"
        HIST_FILE="${TMPDIR:-/tmp}/fnhub_hist.$$"
        if curl -s --max-time 15 -o "$HIST_FILE" "$HIST_URL" 2>/dev/null && [ -s "$HIST_FILE" ]; then
            http_json_file_nobom "200 OK" "$HIST_FILE"
        else
            http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
        fi
        rm -f "$HIST_FILE"
        exit 0
        ;;

    /api/power/stats)
        # 用电统计：今日 / 本月 / 本月预计 / 全年估算 + 电价
        #
        # ⚠️ v1.1.51 新增：之前前端直接请求 '/api/power/stats'（绝对路径），
        #   在 fnOS iframe 嵌入场景下会打到 fnOS 主站根路径 —— 表现为
        #   能耗卡片右栏四格全是「--」、标题栏「本月预估电费」也是「--」，
        #   但后端 9910 实测完全正常（典型的「后端没问题、前端 URL 写错」）。
        #   现在前端改成相对路径 BASE + 'power/stats'（与 monitor / storage 一致），
        #   这里补上对应路由，转发给本机 9910 —— 采集服务才有历史库与功耗采样。
        PWS_URL="http://127.0.0.1:9910/api/power/stats"
        PWS_FILE="${TMPDIR:-/tmp}/fnhub_pstats.$$"
        if curl -s --max-time 15 -o "$PWS_FILE" "$PWS_URL" 2>/dev/null && [ -s "$PWS_FILE" ]; then
            http_json_file_nobom "200 OK" "$PWS_FILE"
        else
            http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
        fi
        rm -f "$PWS_FILE"
        exit 0
        ;;

    /api/power/daily)
        # 每日用电柱状图：?days=30（按天聚合，一天只变一次）
        # 同样转发给本机 9910 —— 历史库在采集服务那边（CGI 进程不持有连接）。
        PD_DAYS=$(query_get "$QUERY" days)
        PD_DAYS=$(url_decode "$PD_DAYS")
        case "$PD_DAYS" in
            ""|*[!0-9]*) PD_DAYS=30 ;;
        esac
        [ "$PD_DAYS" -gt 400 ] && PD_DAYS=400
        PDO_URL="http://127.0.0.1:9910/api/power/daily?days=${PD_DAYS}"
        PDO_FILE="${TMPDIR:-/tmp}/fnhub_pdaily.$$"
        if curl -s --max-time 15 -o "$PDO_FILE" "$PDO_URL" 2>/dev/null && [ -s "$PDO_FILE" ]; then
            http_json_file_nobom "200 OK" "$PDO_FILE"
        else
            http_json "503 Service Unavailable" '{"success":false,"error":"监控服务未就绪，请确认应用服务已启动"}'
        fi
        rm -f "$PDO_FILE"
        exit 0
        ;;

    /api/file)
        NAME=$(query_get "$QUERY" name)
        NAME=$(url_decode "$NAME")
        # 防目录穿越
        case "$NAME" in
            *..*|/*) fail "非法文件名"; exit 0 ;;
        esac
        # 查找顺序：data/fnhub/（用户编辑的主副本，最高优先）→ upload/ 根 →
        #           upload/fnhub/（FnDesk 导入旧副本）→ lib/fnhub/ → FnDesk 原件
        #
        # ⚠️ 为什么 data/fnhub/ 必须排第一（2026-11-13 实测修复）：
        #   旧顺序把 upload/ 副本排在前面。用户在界面里改图后，新图落在
        #   data/fnhub/ 并同步到系统侧 /usr/trim/www/deskdata/fnhub/，
        #   而 upload/fnhub/ 里的旧副本会把预览盖回去 ——
        #   表现为「配置页缩略图是旧图，登录页/桌面却是新图」
        #   （实测：loginLogo.png 配置页显示 Windows logo 旧副本 90378cbd，
        #    登录页实际是新图 66a8fa74）。
        #   与 resolve_resource_src（应用到系统）的顺序保持一致。
        FILE=""
        for cand in "${DATA_DIR}/fnhub/${NAME}" \
                    "${UPLOAD_DIR}/${NAME}" \
                    "${UPLOAD_DIR}/fnhub/${NAME}" \
                    "${LIB_DIR}/fnhub/${NAME}" \
                    "${FND_SHARE}/fnhub/${NAME}"; do
            if [ -f "$cand" ]; then FILE="$cand"; break; fi
        done
        if [ "$REQ_METHOD" = "DELETE" ]; then
            if [ -z "$FILE" ]; then fail "文件不存在：$NAME"; exit 0; fi
            rm -f "$FILE" && ok "已删除" || fail "删除失败"
            exit 0
        fi
        if [ -z "$FILE" ] || [ ! -f "$FILE" ]; then
            fail "文件不存在：$NAME"
            exit 0
        fi
        # 直接输出文件内容（供 <img src> / <video src> 使用）
        case "$FILE" in
            *.png)  CT="image/png" ;;
            *.jpg|*.jpeg) CT="image/jpeg" ;;
            *.gif)  CT="image/gif" ;;
            *.webp) CT="image/webp" ;;
            *.svg)  CT="image/svg+xml" ;;
            *.ico)  CT="image/x-icon" ;;
            *.mp4)  CT="video/mp4" ;;
            *.webm) CT="video/webm" ;;
            *.json) CT="application/json; charset=utf-8" ;;
            *)      CT="application/octet-stream" ;;
        esac
        FSIZE=$(wc -c < "$FILE" | tr -d ' ')
        printf 'Status: 200 OK\r\n'
        printf 'Content-Type: %s\r\n' "$CT"
        printf 'Content-Length: %s\r\n' "$FSIZE"
        printf 'Cache-Control: no-cache\r\n\r\n'
        cat "$FILE"
        exit 0
        ;;

    /api/upload)
        # 上传：支持两种方式
        #   A) 原始二进制 body：POST /api/upload?field=loginLogo&name=logo.png
        #      Content-Type: application/octet-stream
        #   B) multipart/form-data（兼容浏览器 FormData）
        FIELD=""; FNAME=""
        BOUNDARY=$(printf '%s' "${CONTENT_TYPE:-}" | sed -n 's/.*boundary=//p' | tr -d '"')

        if [ -n "$BOUNDARY" ]; then
            # ---------- 方式 B：multipart ----------
            TMPF=$(mktemp /tmp/fnhub_up.XXXXXX)
            cat > "$TMPF"
            # 第 1 段是 field，第 2 段是文件
            FIELD=$(awk -v b="--$BOUNDARY" '
                index($0, b) == 1 { part++; next }
                part == 1 && index($0, "name=\"field\"") {
                    s = $0
                    sub(/^.*name="field"[ \t]*/, "", s)
                    print s
                    exit
                }
            ' "$TMPF" | tr -d '\r\n')
            FNAME=$(awk -v b="--$BOUNDARY" '
                index($0, b) == 1 { part++; next }
                part == 2 && index($0, "name=\"filename\"") {
                    s = $0
                    sub(/^.*filename="/, "", s)
                    sub(/".*$/, "", s)
                    print s
                    exit
                }
            ' "$TMPF" | tr -d '\r\n')
            # 提取第 2 段的文件内容（跳过 multipart 头，取到下一个边界之前）
            awk -v b="--$BOUNDARY" '
                index($0, b) == 1 { part++; inbody = 0; next }
                part == 2 {
                    if (!inbody) {
                        if ($0 == "") inbody = 1
                    } else {
                        printf "%s\n", $0
                    }
                }
            ' "$TMPF" > "${UPLOAD_DIR}/.raw.$$"
            rm -f "$TMPF"
            RAWFILE="${UPLOAD_DIR}/.raw.$$"
        else
            # ---------- 方式 A：原始二进制 ----------
            FIELD=$(query_get "$QUERY" field)
            FNAME=$(query_get "$QUERY" name)
            RAWFILE="${UPLOAD_DIR}/.raw.$$"
            cat > "$RAWFILE"
        fi

        [ -z "$FIELD" ] && FIELD="loginBackground"
        if [ -z "$FNAME" ]; then
            rm -f "$RAWFILE"
            fail "缺少文件名"
            exit 0
        fi

        # 统一文件名规则：与 FnDesk 的 deskdata 命名保持一致
        SAFE=$(basename "$FNAME" | tr -d '/\\' | tr -cd 'A-Za-z0-9._-')
        if [ -z "$SAFE" ] || [ "$SAFE" = "." ] || [ "$SAFE" = ".." ]; then
            EXT="${FNAME##*.}"
            case "$EXT" in
                [A-Za-z0-9]*) SAFE="upload.${EXT}" ;;
                *)          SAFE="upload.bin" ;;
            esac
        fi
        # 加上时间戳避免同名覆盖
        SAFE="fnhub_${SAFE}"

        if [ ! -s "$RAWFILE" ]; then
            rm -f "$RAWFILE"
            fail "上传内容为空"
            exit 0
        fi

        # 图片只落到本应用的 upload 目录（独立存储，不写 FnDesk）
        mv -f "$RAWFILE" "${UPLOAD_DIR}/${SAFE}"

        # 路径统一用 /deskdata/fnhub/xxx（fnOS 桌面静态目录可直接解析）
        URL="/deskdata/fnhub/${SAFE}"
        PREVIEW="/cgi/ThirdParty/fnhub/index.cgi/api/file?name=${SAFE}"
        json_set "$CFG_FILE" "$FIELD" "\"${URL}\""
        ok "上传成功：$SAFE" ",\"data\":{\"field\":\"${FIELD}\",\"name\":\"${SAFE}\",\"url\":\"${URL}\",\"preview\":\"${PREVIEW}\"}}"
        exit 0
        ;;

    # -----------------------------------------------------------------------
    # 重装系统备份（v1.2.61）
    #   全部交给 sysbackup.py 处理 —— bash 里拼 JSON 太容易出错，
    #   且采集逻辑需要遍历目录/调 docker，用 Python 更可靠。
    #   ★ 恢复侧见下面的 restore-preview / restore-apply（v1.2.63）。
    # -----------------------------------------------------------------------
    /api/sysbackup/scan)
        python3 "${UI_DIR}/sysbackup.py" --api scan 2>/dev/null || \
            fail "扫描失败（sysbackup.py 不可用）"
        exit 0
        ;;

    /api/sysbackup/bin-status)
        python3 "${UI_DIR}/sysbackup.py" --api bin-status 2>/dev/null || \
            fail "读取 bin 状态失败"
        exit 0
        ;;

    /api/sysbackup/upload-bin)
        # 原始二进制 body（不用 multipart —— multipart 解析二进制易出错）
        # 文件名从 query 的 ?name= 取，用于校验 .bin 后缀
        SB_NAME=$(query_get "$QUERY" name)
        SB_NAME=$(url_decode "$SB_NAME")
        SB_RAW=$(mktemp /tmp/fnhub_sb_bin.XXXXXX)
        cat > "$SB_RAW" 2>/dev/null
        if [ ! -s "$SB_RAW" ]; then
            rm -f "$SB_RAW"
            fail "上传内容为空"
            exit 0
        fi
        python3 "${UI_DIR}/sysbackup.py" --api upload-bin --file "$SB_RAW" \
            --name "$SB_NAME" 2>/dev/null || { rm -f "$SB_RAW"; fail "保存 bin 失败"; }
        rm -f "$SB_RAW"
        exit 0
        ;;

    /api/sysbackup/create)
        # ★ 口令必须走 stdin —— 拼进命令行会在 ps 里对全机可见
        SB_RAW=$(cat 2>/dev/null)
        SB_TMP=$(mktemp /tmp/fnhub_sb_req.XXXXXX)
        printf '%s' "$SB_RAW" > "$SB_TMP"
        python3 "${UI_DIR}/sysbackup.py" --api create --file "$SB_TMP" \
            2>/dev/null || { rm -f "$SB_TMP"; fail "备份失败（sysbackup.py 不可用）"; }
        rm -f "$SB_TMP"
        exit 0
        ;;

    /api/sysbackup/list)
        python3 "${UI_DIR}/sysbackup.py" --api list 2>/dev/null || \
            fail "读取备份列表失败"
        exit 0
        ;;

    /api/sysbackup/delete)
        SB_RAW=$(cat 2>/dev/null)
        SB_TMP=$(mktemp /tmp/fnhub_sb_req.XXXXXX)
        printf '%s' "$SB_RAW" > "$SB_TMP"
        python3 "${UI_DIR}/sysbackup.py" --api delete --file "$SB_TMP" \
            2>/dev/null || { rm -f "$SB_TMP"; fail "删除失败"; }
        rm -f "$SB_TMP"
        exit 0
        ;;

    /api/sysbackup/verify)
        # 校验备份包能否解开（恢复前先确认包没坏）
        SB_RAW=$(cat 2>/dev/null)
        SB_TMP=$(mktemp /tmp/fnhub_sb_req.XXXXXX)
        printf '%s' "$SB_RAW" > "$SB_TMP"
        python3 "${UI_DIR}/sysbackup.py" --api verify --file "$SB_TMP" \
            2>/dev/null || { rm -f "$SB_TMP"; fail "校验失败"; }
        rm -f "$SB_TMP"
        exit 0
        ;;

    # -----------------------------------------------------------------------
    # 重装系统恢复（v1.2.63）
    #   ★ preview 只读：解密 + 校验 + 生成计划，**绝不写任何系统文件**
    #   ★ apply 才写，且只写白名单目标（daemon.json / compose / systemd），
    #     fstab 等一律只做差异提示 —— 这些约束在 sysbackup.py 里做，
    #     CGI 只负责把请求体递进去、把 JSON 原样吐出来。
    # -----------------------------------------------------------------------
    /api/sysbackup/restore-preview)
        # ★ 口令在请求体里 → 必须走 stdin/文件，不能拼到命令行（ps 可见）
        SB_RAW=$(cat 2>/dev/null)
        SB_TMP=$(mktemp /tmp/fnhub_sb_req.XXXXXX)
        printf '%s' "$SB_RAW" > "$SB_TMP"
        python3 "${UI_DIR}/sysbackup.py" --api restore-preview --file "$SB_TMP" \
            2>/dev/null || { rm -f "$SB_TMP"; fail "恢复预览失败（sysbackup.py 不可用）"; }
        rm -f "$SB_TMP"
        exit 0
        ;;

    /api/sysbackup/restore-apply)
        SB_RAW=$(cat 2>/dev/null)
        SB_TMP=$(mktemp /tmp/fnhub_sb_req.XXXXXX)
        printf '%s' "$SB_RAW" > "$SB_TMP"
        python3 "${UI_DIR}/sysbackup.py" --api restore-apply --file "$SB_TMP" \
            2>/dev/null || { rm -f "$SB_TMP"; fail "恢复执行失败（sysbackup.py 不可用）"; }
        rm -f "$SB_TMP"
        exit 0
        ;;

    /api/sysbackup/download)
        # 下载备份包 / README（README 是明文，可直接给用户看）
        SB_NAME=$(query_get "$QUERY" name)
        SB_NAME=$(url_decode "$SB_NAME")
        case "$SB_NAME" in
            *..*|*/*|*\\*) fail "非法文件名"; exit 0 ;;
        esac
        SB_DIR=$(python3 -c 'import sys;sys.path.insert(0,"'"$UI_DIR"'");import sysbackup;print(sysbackup.backup_dir())' 2>/dev/null)
        SB_FILE="${SB_DIR}/${SB_NAME}"
        if [ ! -f "$SB_FILE" ]; then
            fail "文件不存在：$SB_NAME"
            exit 0
        fi
        case "$SB_NAME" in
            *.txt) SB_CT="text/plain; charset=utf-8" ;;
            *)     SB_CT="application/octet-stream" ;;
        esac
        SB_LEN=$(wc -c < "$SB_FILE" | tr -d ' ')
        printf 'Content-Type: %s\r\n' "$SB_CT"
        printf 'Content-Disposition: attachment; filename="%s"\r\n' "$SB_NAME"
        printf 'Content-Length: %s\r\n\r\n' "$SB_LEN"
        cat "$SB_FILE"
        exit 0
        ;;

    /api/cloudbackup|/api/cloudbackup/*)
        # ☁ 资料云备份（☁ 资料云备份标签页）—— 转发给本机 9910 的 Python 服务。
        #   备份引擎（BackupManager）跑在 fnhub_server 进程内（方案 B），
        #   CGI 只做薄转发：GET 保留 query 直转；写接口必须 POST 并透传 body。
        CB_PATH="${REL#/api/cloudbackup}"
        CB_URL="http://127.0.0.1:9910/api/cloudbackup${CB_PATH}"
        CB_FILE="${TMPDIR:-/tmp}/fnhub_cloudbackup.$$"

        case "$CB_PATH" in
            /start|/pause|/stop|/settings|/scan)
                if [ "$REQ_METHOD" != "POST" ]; then
                    http_json "405 Method Not Allowed" '{"ok":false,"error":"该接口仅支持 POST"}'
                    rm -f "$CB_FILE"
                    exit 0
                fi
                CB_BODY=$(read_body)
                if curl -s --max-time 180 -X POST \
                     -H "Content-Type: application/json" \
                     --data-binary "$CB_BODY" \
                     -o "$CB_FILE" "$CB_URL" 2>/dev/null && [ -s "$CB_FILE" ]; then
                    http_json_file_nobom "200 OK" "$CB_FILE"
                else
                    http_json "503 Service Unavailable" '{"ok":false,"error":"资料云备份服务未就绪，请确认应用服务已启动"}'
                fi
                ;;
            *)
                # 只读接口：ping / status / trend / log / browse/*
                if [ -n "$QUERY" ]; then
                    CB_URL="${CB_URL}?${QUERY}"
                fi
                if curl -s --max-time 180 -o "$CB_FILE" "$CB_URL" 2>/dev/null && [ -s "$CB_FILE" ]; then
                    http_json_file_nobom "200 OK" "$CB_FILE"
                else
                    http_json "503 Service Unavailable" '{"ok":false,"error":"资料云备份服务未就绪，请确认应用服务已启动"}'
                fi
                ;;
        esac
        rm -f "$CB_FILE"
        exit 0
        ;;

    /)
        # 静态首页
        if [ -f "${UI_DIR}/index.html" ]; then
            printf 'Content-Type: text/html; charset=utf-8\r\n\r\n'
            cat "${UI_DIR}/index.html"
        else
            printf 'Content-Type: text/plain; charset=utf-8\r\n\r\n'
            printf 'fnhub: UI not found\n'
        fi
        exit 0
        ;;

    *)
        # 其余路径当静态文件（REL 相对于 UI_DIR，如 /static/css/app.css）
        SAFE=$(printf '%b' "${REL//%/\\x}" | tr -cd 'A-Za-z0-9._/-')
        case "$SAFE" in
            *..*) fail "非法路径"; exit 0 ;;
        esac
        FILE="${UI_DIR}${SAFE}"
        if [ -f "$FILE" ]; then
            case "$FILE" in
                *.html) CT="text/html; charset=utf-8" ;;
                *.css)  CT="text/css; charset=utf-8" ;;
                *.js)   CT="application/javascript; charset=utf-8" ;;
                *.json) CT="application/json; charset=utf-8" ;;
                *.png)  CT="image/png" ;;
                *.jpg|*.jpeg) CT="image/jpeg" ;;
                *.svg)  CT="image/svg+xml" ;;
                *.ico)  CT="image/x-icon" ;;
                *.webp) CT="image/webp" ;;
                *)      CT="application/octet-stream" ;;
            esac
            printf 'Content-Type: %s\r\n' "$CT"
            printf 'Cache-Control: no-cache\r\n\r\n'
            cat "$FILE"
        else
            fail "Not Found：$REL"
        fi
        exit 0
        ;;
esac
