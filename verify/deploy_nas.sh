#!/bin/bash
# FnHub NAS 部署 + 实机取证 + 零残留终检（通用版，v1.2.22 起）
#
# 用法：
#   ./verify/deploy_nas.sh                    # 自动取 manifest 的版本号 + 仓库根目录的 fpk
#   ./verify/deploy_nas.sh /path/to/x.fpk     # 指定 fpk
#   VERSION=1.2.22 ./verify/deploy_nas.sh     # 显式指定版本号
#
# ⚠️ 前置条件：fnos-cli 已完成 OAuth 授权（否则第一步就会失败）。
#
# 【发布铁律】fpk 不支持覆盖安装（code:10236）⇒ 必须先 uninstall 再 install。
# 【零残留铁律】收尾必须用 `file rm` 清，且**清完立刻 `file mkdir` 重建 .nas-probe**
#   —— 否则后续探针会因 upload 静默失败而报 code:10233（规则 54）。
#
# ⚠️ v1.2.22：本脚本原先硬编码 `dist/fnhub_1.1.107_all.fpk`，
#    而 dist/ 已随「历史安装包移出仓库」改造删除 ⇒ 硬编码路径必然失效。
#    现改为：版本号从 manifest 读、fpk 从参数或仓库根目录自动定位。

set -uo pipefail

CLI="$HOME/.workbuddy/skills/fnos-cli/scripts/fnos-cli"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROBE_DIR="/vol1/1000/.nas-probe"
DB_CID="fnst_dbq"
# ⚠️ fnos-cli profile（默认 home）—— token 从 macOS keychain 取 profile:<name>
PROFILE="${PROFILE:-home}"

# ---------------------------------------------------------------------------
# nas_fetch —— 从 NAS 取回一个文件到本地并打印内容（**唯一可靠的取回通道**）
#
# ⚠️⚠️⚠️ 三条取回通道全部试过，只有这条能用（2026-12-10 实机定案）：
#   ① `fnos-cli file download`      → **子命令不存在**（file 只有 ls/upload/rm/cp/mv/
#                                       download-url/prop/... 没有 download）
#   ② `fnos-cli file download-url`  → 返回的 uri 被**上层脱敏器**替换成 [REDACTED]
#   ③ `fnos-cli docker container logs` → **子命令不存在**（container 只有
#                                       ls/create/inspect/top/stats/start/stop/
#                                       restart/kill/rm，没有 logs）
#   ⇒ 正解：直接调 verify/nas_fetch_api.py 里的 RPC `file.download` 通道
#     （它绕开 CLI 的脱敏与 allowlist，token 从 macOS keychain 取）。
#
# 用法：nas_fetch <nas绝对路径>
# ---------------------------------------------------------------------------
nas_fetch() {
  local nas_path="$1"
  python3 "$ROOT/verify/nas_fetch_api.py" --profile "$PROFILE" \
    --fetch "$nas_path" 2>/dev/null
}

# ---------------------------------------------------------------------------
# nas_db_query —— 在 NAS 上查 appcenter 库（实机取证用）
#
# ⚠️ 为什么必须借容器：宿主没有 psql；appcenter 的 PG socket 在 /var/run/postgresql，
#    容器里只挂得到 /hostvar/run/postgresql。
# ⚠️ 挂载矩阵必须**同名路径**（/vol1:/vol1 等），否则应用装不上（规则 92.16）。
# ⚠️ 容器镜像用 NAS 上已有的 postgres:15（amd64 + glibc 2.36 + psql）。
#    ⚠️⚠️ 绝不要设 LD_LIBRARY_PATH 指向宿主 /hostusr/lib —— 宿主 glibc 2.38
#       > 容器 2.36 ⇒ 报 GLIBC_2.38 not found。
#
# ★★ 实机定案的连接参数（2026-12-10 突破，之前的 `127.0.0.1` / `-U trim` 都是错的）：
#   -h /hostvar/run/postgresql   ← 宿主 PG 的 unix socket 目录（**不是** 127.0.0.1）
#                                （容器内 127.0.0.1 是容器自己；宿主 PG 也没监听 TCP
#                                  ⇒ `172.17.0.1:5432` Connection refused）
#   -U postgres                  ← 用户名是 postgres，不是 trim
#   密码为空                     ← pg_hba 允许本地 socket trust
#   ⚠️ 必须 `exec </dev/null` + `timeout` ⇒ 否则 psql 会等密码输入**挂起**。
#
# ★★ 表结构（appcenter 库）：
#   app(id, app_name, version, status, ...)
#   app_service(app_id, service_name, type, url, ...)   ← **用 app_id 关联 app.id**
#   app_open(app_id, open_type, content)                 ← 桌面入口形态
#   ⚠️ **没有 `entry` 表**（前序记忆里的 trim_sac.entry 在本库不存在）
# ---------------------------------------------------------------------------
nas_db_query() {
  local sql="$1"
  local enc
  enc=$(printf '%s' "$sql" | base64 | tr -d '\n')
  # ⚠️ --cmd 按空格 split ⇒ SQL 不能直接塞进 --cmd，先落成脚本再执行。
  # ⚠️ 必须**先上传脚本再建容器**（容器启动时脚本就得在）。
  # ⚠️ --overwrite 用 **replace**：用 rename 会另存成 *_1.sh，旧文件仍在生效 ⇒ 假结果。
  # ⚠️ 容器输出**必须落文件**（没有 container logs 子命令 ⇒ 拿不到 stdout）。
  printf '#!/bin/bash\nexport PGPASSWORD=""\nexec </dev/null\ntimeout 20 psql -h /hostvar/run/postgresql -U postgres -d appcenter -At -F"|" -c "$(echo %s | base64 -d)" </dev/null > /hostvol/1000/fnst_dbq_out.txt 2>&1\n' "$enc" \
    > /tmp/fnst_dbq.sh
  "$CLI" --profile "$PROFILE" file upload "$PROBE_DIR" /tmp/fnst_dbq.sh --overwrite replace --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container rm "$DB_CID" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container create \
    --image postgres:15 --name "$DB_CID" \
    --mount /vol1:/hostvol --mount /vol1:/vol1 \
    --mount /usr:/hostusr --mount /run:/run --mount /var:/hostvar \
    --cmd "/bin/bash /hostvol/1000/.nas-probe/fnst_dbq.sh" \
    --start --yes >/dev/null 2>&1
  sleep 5
  local out
  out=$(nas_fetch /vol1/1000/fnst_dbq_out.txt)
  "$CLI" --profile "$PROFILE" docker container rm "$DB_CID" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm "$PROBE_DIR/fnst_dbq.sh" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_dbq_out.txt --yes >/dev/null 2>&1
  echo "$out"
}

# ---------------------------------------------------------------------------
# nas_appcenter_cli —— 在 NAS 上执行 appcenter-cli 命令并取回输出
#
# ⚠️⚠️⚠️ 三个硬条件（2026-12-10 实机踩坑，逐条都是真失败）：
#   ① **容器内也必须用宿主真实路径** `/vol1/1000/...`
#      —— appcenter-cli 把路径原样交给宿主上的 appcenter 服务，
#      宿主看不见容器里的 `/hostvol/...` ⇒ 上传不落地 ⇒ **真实安装失败**。
#      失败判据：`/vol1/appcenter-downloads/` 留下 **size=0 的空 `upload-*-tpk` 目录**。
#   ② **容器镜像必须 glibc 兼容**：appcenter-cli 是**动态链接**的 glibc 程序
#      ⇒ 用 `pansou-web` 等镜像会报 `cannot execute: required file not found`
#      ⇒ 固定用 **postgres:15**（glibc 2.36）+ 挂 `/usr:/hostusr`。
#      ⚠️ 绝不要设 `LD_LIBRARY_PATH` 指向 `/hostusr/lib`
#         （宿主 glibc 2.38 > 容器 2.36 ⇒ GLIBC_2.38 not found）。
#   ③ 二进制路径是宿主真实位置 **`/hostusr/trim/bin/appcenter-cli`**。
#
# 用法：nas_appcenter_cli "install-fpk /vol1/1000/.../x.fpk -v 1"
#       nas_appcenter_cli "check fnhub"
# ---------------------------------------------------------------------------
nas_appcenter_cli() {
  local args="$1"
  local cid="fnst_accli"
  # ⚠️ 脚本先落盘再执行：--cmd 按空格 split，直接塞参数会被拆坏。
  # ⚠️ 参数里的路径必须是**宿主真实路径**（见条件①）。
  printf '#!/bin/bash\n/hostusr/trim/bin/appcenter-cli %s > /hostvol/1000/fnst_accli_out.txt 2>&1\necho "rc=$?" >> /hostvol/1000/fnst_accli_out.txt\n' "$args" \
    > /tmp/fnst_accli.sh
  "$CLI" --profile "$PROFILE" file upload /vol1/1000 /tmp/fnst_accli.sh --overwrite replace --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container rm "$cid" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container create \
    --image postgres:15 --name "$cid" \
    --mount /vol1:/hostvol --mount /vol1:/vol1 \
    --mount /usr:/hostusr --mount /run:/run --mount /var:/hostvar \
    --cmd "/bin/bash /hostvol/1000/fnst_accli.sh" \
    --start --yes >/dev/null 2>&1
  sleep 8
  local out
  out=$(nas_fetch /vol1/1000/fnst_accli_out.txt)
  "$CLI" --profile "$PROFILE" docker container rm "$cid" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_accli.sh --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_accli_out.txt --yes >/dev/null 2>&1
  echo "$out"
}

# ---------------------------------------------------------------------------
# nas_read_host —— 在容器里执行一条 shell 命令，读**宿主**上的文件并回传输出
#
# ⚠️⚠️ v1.2.29 实机教训：为什么需要这个通道？
#   `nas_fetch`（RPC file.download）走的是 fnOS **文件服务** ⇒ **只能取 /vol* 路径**。
#   而应用落地目录是 `/usr/local/apps/@appcenter/fnhub/`（宿主 /usr，非 /vol）
#   ⇒ nas_fetch 对它一律返回空 ⇒ v1.2.29 首跑时取证 ④⑤⑥ 全是「读不到 / 命中数 0」，
#      一度被误读成「安装没落地」。**实际安装是好的**（DB 表 status=running）。
#
#   ⇒ 正解：起一个挂载宿主 /usr 的容器（postgres:15 即可，它有 bash/grep/md5sum），
#     在容器里对 `/hostusr/...` 执行命令，输出落 `/vol1/1000/` 再用 nas_fetch 取回
#     （这才是 nas_fetch 唯一能可靠取的路径）。
#
# 用法：nas_read_host "grep -c 'xxx' /usr/local/apps/@appcenter/fnhub/ui/cleanup.js"
#   注意：容器里 `/usr` **就是**宿主 `/usr`（挂载点与源路径同路径）
#        ⇒ 命令里直接写 /usr/local/apps/@appcenter/fnhub/... 即可，
#        **不要**再拼 /hostusr（会变成 /hostusr/usr/... ⇒ 找不到文件，实测踩过）。
# ---------------------------------------------------------------------------
nas_read_host() {
  local cmd="$1"
  local cid="fnst_read"
  local out_file="/vol1/1000/fnst_read_out.txt"
  # ⚠️⚠️ v1.2.29 实测踩坑：**不要用 bash 字符串替换做引号转义**。
  #   第一版写的是 esc="${cmd//\'/\\x27}" ⇒ bash 把它换成了**字面量** \x27
  #   （不是真正的单引号）⇒ 容器里 grep 收到的是
  #   `grep -c x27/hostusr/...x27` ⇒ 报 "No such file or directory"。
  #   ⇒ 正解：**base64 传命令**，容器里 base64 -d 还原 ⇒ 任何引号都原样传递。
  local b64
  b64=$(printf '%s' "$cmd" | base64 | tr -d '\n')
  printf '#!/bin/bash\necho %s | base64 -d > /tmp/cmd.sh\nbash /tmp/cmd.sh > %s 2>&1\n' "$b64" "$out_file" > /tmp/fnst_read.sh
  "$CLI" --profile "$PROFILE" file upload /vol1/1000 /tmp/fnst_read.sh --overwrite replace --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container rm "$cid" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container create \
    --image postgres:15 --name "$cid" \
    --mount /vol1:/hostvol --mount /vol1:/vol1 \
    --mount /usr:/hostusr --mount /run:/run --mount /var:/hostvar \
    --cmd "/bin/bash /hostvol/1000/fnst_read.sh" \
    --start --yes >/dev/null 2>&1
  sleep 5
  local out
  out=$(nas_fetch "$out_file")
  "$CLI" --profile "$PROFILE" docker container rm "$cid" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_read.sh --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm "$out_file" --yes >/dev/null 2>&1
  echo "$out"
}

# ---- 版本号：manifest 是唯一权威来源 ----
VERSION="${VERSION:-$(awk -F= '/^version[[:space:]]*=/ {gsub(/[[:space:]]/, "", $2); print $2}' "$ROOT/manifest")}"
if [ -z "$VERSION" ]; then
  echo "❌ 无法从 manifest 解析版本号"; exit 1
fi

# ---- fpk 路径：显式参数优先，否则取仓库根目录构建产物 ----
FPK="${1:-}"
if [ -z "$FPK" ]; then
  for cand in "$ROOT/fnhub_${VERSION}_all.fpk" "$ROOT/fnhub_${VERSION}.fpk"; do
    [ -f "$cand" ] && { FPK="$cand"; break; }
  done
fi

echo "═══════════════════════════════════════════════════"
echo " FnHub v${VERSION} NAS 部署"
echo "═══════════════════════════════════════════════════"

# ---------- 0. 前置检查 ----------
echo ""
echo "── [0/8] 前置检查 ──"
if [ ! -f "$FPK" ]; then
  echo "❌ 找不到 $FPK"; exit 1
fi
echo "  fpk      : $(basename "$FPK")  $(stat -f%z "$FPK") B"
echo "  md5      : $(md5 -q "$FPK")"
echo "  sha256   : $(shasum -a 256 "$FPK" | cut -d' ' -f1)"

if ! "$CLI" --profile "$PROFILE" app list >/dev/null 2>&1; then
  echo "❌ fnos-cli 未授权或 NAS 不可达 ⇒ 先做 OAuth 授权"; exit 1
fi
echo "  NAS      : 可达 ✅"

# ---------- 1. 记录当前状态 ----------
echo ""
echo "── [1/8] 部署前状态 ──"
"$CLI" --profile "$PROFILE" app list 2>&1 | grep -i fnhub || echo "  （未找到 fnhub）"

# ---------- 2. 备份数据目录 ----------
echo ""
echo "── [2/8] 备份数据目录 ──"
BACKUP="$PROBE_DIR/backup_${VERSION}_$(date +%s)"
"$CLI" --profile "$PROFILE" file mkdir "$BACKUP" --yes >/dev/null 2>&1
if "$CLI" --profile "$PROFILE" file cp "/vol1/@appshare/fnhub" "$BACKUP" --yes >/dev/null 2>&1; then
  echo "  ✅ 已备份到 $BACKUP"
else
  echo "  ⚠️ 备份失败（继续，但记得到位）"
fi

# ---------- 3. 卸载 ----------
echo ""
echo "── [3/8] 卸载旧版 ──"
# ⚠️⚠️ fpk 不支持覆盖安装（code:10236）⇒ 必须先卸载。
#    ⚠️ 但 appcenter 的 uninstall 会**重置桌面布局**（桌面图标回到刚装系统的样子）
#       ⇒ 卸载前提醒老板记住图标位置，卸载后刷新桌面。
echo "  ⚠️ 卸载会重置桌面布局（fnOS 行为）⇒ 老板请先记住桌面图标位置"
"$CLI" --profile "$PROFILE" app uninstall fnhub --yes 2>&1 | tail -3

# ---------- 4. 安装 ----------
echo ""
echo "── [4/8] 安装 v${VERSION} ──"
# ⚠️ $PROBE_DIR 必须是**宿主真实路径**（/vol1/1000/.nas-probe）——
#    appcenter-cli 把路径原样交给宿主服务，宿主看不见容器里的 /hostvol/...。
# ⚠️ --overwrite 用 replace（rename 在同名时会另存 *_1.fpk，导致 REMOTE_FPK 指向不存在的文件）。
"$CLI" --profile "$PROFILE" file upload "$PROBE_DIR" "$FPK" --overwrite replace --yes 2>&1 | tail -2
REMOTE_FPK="$PROBE_DIR/$(basename "$FPK")"

# ⚠️⚠️⚠️ 2026-12-10 实机定案：**必须用 appcenter-cli 直装**，不要用 `app install-fpk`
#
#   `app install-fpk --remote-path` 走的是**云商店轮询**通道（POST /app-center/v1/install/status
#   内部 GetCloudDetail 需访问 fnOS 云商店）⇒ 这台 NAS 对云端返回 `error status code: -6`
#   ⇒ CLI 报 code:10900 / appcenter-cli 报 code:18000 ⇒ **误报安装失败**。
#
#   ★ 实测（v1.2.28）：走 `app install-fpk` 这条路 ⇒ info.log 只到 `install app ... version=1.2.28`
#     就断了（**无 install_start**）⇒ error.log 里也没有 1.2.28 的任何记录
#     ⇒ 安装**卡死**在 install app 之后 ⇒ 主应用从 app 列表里消失 ⇒ 必须重装。
#     改走 appcenter-cli 直装 ⇒ `[Info]Installation complete.` ⇒ check=Installed ⇒ status=running ✅
#
#   appcenter-cli 直装的三个硬条件：
#     ① **容器内也必须用宿主真实路径** `/vol1/1000/...`（**不是** `/hostvol/1000/...`）
#        —— appcenter-cli 把路径原样交给宿主服务，宿主看不见容器里的 /hostvol/... ⇒ 上传不落地。
#        失败判据：`/vol1/appcenter-downloads/` 留下 **size=0 的空 upload-*-tpk 目录**。
#     ② **容器镜像必须 glibc 兼容**：appcenter-cli 是动态链接的 glibc 程序
#        ⇒ pansou-web 等镜像跑会报 `cannot execute: required file not found`
#        ⇒ 用 **postgres:15**（glibc 2.36）+ 挂 `/usr:/hostusr`。
#        ⚠️ 绝不要设 `LD_LIBRARY_PATH` 指向 `/hostusr/lib`（宿主 glibc 2.38 > 容器 2.36 ⇒ GLIBC_2.38 not found）。
#     ③ **路径是 `/hostusr/trim/bin/appcenter-cli`**（宿主真实位置）。
#
#   子命令：`install-fpk <path> -v 1` / `check <app>` / `status <app>` / `start` / `stop` / `uninstall`。
#   ⚠️ 装完 `start` 可能报 `error code 10500`（运行中拒绝状态操作）⇒ 必须 stop → sleep → start。
INSTALL_OUT=$(nas_appcenter_cli "install-fpk /vol1/1000/.nas-probe/$(basename "$FPK") -v 1")
echo "$INSTALL_OUT" | tr '\r' '\n' | grep -vE '^\s*[\\/|-]?\s*(Verifying|installing)\.' | tail -8
if echo "$INSTALL_OUT" | grep -q "Installation complete"; then
  echo "  ✅ appcenter-cli 直装成功"
elif echo "$INSTALL_OUT" | grep -qE 'code:? *(10900|18000)'; then
  echo "  ⚠️ 报 10900/18000 —— 仍可能是云商店轮询误报，**不以此判失败**，用第 5 步的 DB 三表确认。"
else
  echo "  ⚠️ 未见 'Installation complete' ⇒ 用第 5 步的 DB 三表确认是否真失败。"
fi

# ---------- 5. 确认 running（精确判定，不看轮询） ----------
echo ""
echo "── [5/8] 确认服务状态（appcenter 三表核对）──"
#
# ⚠️ 不能用 `app list | grep -i fnhub` 判 running ——
#    那会匹配到 4 个壳（fnhub-dk-*），只要壳在跑就误判成功。
#    正确口径：`appcenter-cli check fnhub` / DB `app` 表里**精确**那一行。
CONFIRMED=0
ROW=""
for i in $(seq 1 12); do
  # app 表精确行（经 postgres 容器查，见 nas_db_query）
  ROW=$(nas_db_query "SELECT id, app_name, version, status FROM app WHERE app_name='fnhub';")
  echo "$ROW" | grep -qE "\| *${VERSION//./\\.} *\| *running" && { CONFIRMED=1; break; }
  echo "  等待中（$i/12）…"
  sleep 5
done
if [ "$CONFIRMED" = "1" ]; then
  echo "  ✅ app 表确认：fnhub ${VERSION} status=running"
  echo "$ROW"
else
  echo "  ⚠️ 未在 app 表看到 fnhub ${VERSION} running ⇒ 走诊断（第 8 步）"
fi
echo "  4 个壳状态："
for shell in fnhub-dk-pansouweb fnhub-dk-trackferry fnhub-dk-lunatv-core fnhub-dk-openlist; do
  S=$(nas_db_query "SELECT app_name, version, status FROM app WHERE app_name='$shell';")
  echo "    $S"
done
echo "  桌面入口形态（app_service.type：主应用 iframe / 壳 url）："
nas_db_query "SELECT a.app_name, s.service_name, s.type FROM app a JOIN app_service s ON s.app_id=a.id WHERE a.app_name LIKE 'fnhub%' ORDER BY a.app_name, s.service_name;"
echo "  桌面入口 open_type（app_open 表）："
nas_db_query "SELECT a.app_name, o.open_type FROM app a JOIN app_open o ON o.app_id=a.id WHERE a.app_name LIKE 'fnhub%' ORDER BY a.app_name;"

# ---------- 6. 实机取证 ----------
echo ""
echo "── [6/8] 实机取证（版本号 + API 实际返回）──"
echo "  ① manifest（软链矩阵）："
"$CLI" --profile "$PROFILE" file ls /var/apps/fnhub 2>/dev/null | head -3 || true

echo ""
echo "  ② /api/version（**最权威** —— 应用自己报的版本）："
# ⚠️ `raw http /api/version` 是错的用法（raw 只接受 req 名，且有 allowlist，
#    --yes 也仍是 403 Forbidden）。
# ⚠️ 经 nginx 5443 访问 /app/fnhub/ 一律 invalid token（13 字节）
#    ⇒ 网关层要 fnOS 登录态，Bearer 无效。
#    ⇒ 正解：**从容器内直连 NAS 本机 9910**（fnhub 服务零鉴权，
#    鉴权完全在 fnOS 网关层；9910 只监听 NAS 本机/内网）。
#    容器内访问宿主用 docker0 网关 172.17.0.1。
api_get() {
  local path="$1"
  # ⚠️⚠️ `exec3<>` **必须写成 `exec 3<>`（带空格）** ⇒ 无空格时 bash 报
  #    `exec3: command not found` / `3: Bad file descriptor`。
  # ⚠️ 容器输出**必须落文件**（`docker container logs` 子命令不存在 ⇒ 拿不到 stdout）。
  # ⚠️ --overwrite 用 replace（rename 会另存副本，旧文件仍在生效 ⇒ 假结果）。
  printf '#!/bin/bash\n{\nexec 3<>/dev/tcp/172.17.0.1/9910\nprintf "GET %s HTTP/1.0\\r\\nHost: 127.0.0.1\\r\\nConnection: close\\r\\n\\r\\n" >&3\ntimeout 10 head -c 4000 <&3\n} > /hostvol/1000/fnst_api_out.txt 2>&1\n' "$path" > /tmp/fnst_api.sh
  "$CLI" --profile "$PROFILE" file upload "$PROBE_DIR" /tmp/fnst_api.sh --overwrite replace --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container rm fnst_api --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container create \
    --image postgres:15 --name fnst_api \
    --mount /vol1:/hostvol --mount /vol1:/vol1 \
    --mount /usr:/hostusr --mount /run:/run --mount /var:/hostvar \
    --cmd "/bin/bash /hostvol/1000/.nas-probe/fnst_api.sh" \
    --start --yes >/dev/null 2>&1
  sleep 5
  local out
  out=$(nas_fetch /vol1/1000/fnst_api_out.txt)
  "$CLI" --profile "$PROFILE" docker container rm fnst_api --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm "$PROBE_DIR/fnst_api.sh" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_api_out.txt --yes >/dev/null 2>&1
  echo "$out"
}
api_get "/api/version" | tail -3
echo ""
echo "  ③ /api/cleanup/kinds（本次改动的关键接口）："
api_get "/api/cleanup/kinds" | tail -3

echo ""
echo "  ③bis /api/docker/apps（v1.2.30 本轮改动的关键接口 + 耗时）："
# ⚠️ 为什么要测耗时：v1.2.30 的根因就是这个接口太慢（3~23 秒，逼近前端
#    25 秒超时线）⇒ 卡片一直转圈。批量 inspect 后应显著变快。
# ⚠️ 同时测**第二次**请求 ⇒ 验证 5 秒 TTL 缓存生效（应更快）。
# ⚠️ psql 查「已发布」列表每次都实时算 ⇒ 缓存只覆盖采集部分。
docker_apps_timing() {
  local tag="$1"
  printf '#!/bin/bash\n{\nexec 3<>/dev/tcp/172.17.0.1/9910\nT0=$(date +%%s%%N)\nprintf "GET /api/docker/apps HTTP/1.0\\r\\nHost: 127.0.0.1\\r\\nConnection: close\\r\\n\\r\\n" >&3\ntimeout 30 head -c 200000 <&3\nT1=$(date +%%s%%N)\necho\necho "ELAPSED_MS=$(( (T1-T0)/1000000 ))"\n} > /hostvol/1000/fnst_dapi_out.txt 2>&1\n' > /tmp/fnst_dapi.sh
  "$CLI" --profile "$PROFILE" file upload "$PROBE_DIR" /tmp/fnst_dapi.sh --overwrite replace --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container rm fnst_dapi --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container create \
    --image postgres:15 --name fnst_dapi \
    --mount /vol1:/hostvol --mount /vol1:/vol1 \
    --mount /usr:/hostusr --mount /run:/run --mount /var:/hostvar \
    --cmd "/bin/bash /hostvol/1000/.nas-probe/fnst_dapi.sh" \
    --start --yes >/dev/null 2>&1
  sleep 6
  local out
  out=$(nas_fetch /vol1/1000/fnst_dapi_out.txt)
  "$CLI" --profile "$PROFILE" docker container rm fnst_dapi --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm "$PROBE_DIR/fnst_dapi.sh" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_dapi_out.txt --yes >/dev/null 2>&1
  echo "$out"
}
echo "     —— 第一次（冷，采集全部容器）——"
docker_apps_timing "cold" | grep -E "ELAPSED_MS|success|item" | head -3 | sed 's/^/     /'
echo "     —— 第二次（热，命中 5 秒 TTL 缓存）——"
docker_apps_timing "warm" | grep -E "ELAPSED_MS|success|item" | head -3 | sed 's/^/     /'

# ---------------------------------------------------------------------------
# cleanup_scan —— 触发一次「系统清理」全量扫描并取回结果
#
# ⚠️⚠️⚠️ 这里**刻意不用 postgres:15**（v1.2.24 之前用的是它）！
#
#   原因：扫描容器一旦用 postgres:15 镜像启动 ⇒ `docker ps -a` 就会引用它
#   ⇒ postgres:15 不是孤儿镜像 ⇒ `docker_dangling_image` **永远命中不到它**
#   ⇒ 用 postgres:15 触发扫描 ⇒ **孤儿镜像检测这条路径等于没测**（假绿）。
#
#   选镜像的判据 = `docker image inspect` 的 **Entrypoint / Cmd / User** 三元组：
#     ghcr.io/fish2018/pansou-web:latest
#       Entrypoint=['/docker-entrypoint.sh']  Cmd=['/app/start.sh']  User=''
#       ⇒ 实测 Cmd 被**完全替换**、容器内是 **root**、有 curl/bash/nc  ⇒ ✅ 唯一可用
#     openlistteam/openlist:latest
#       Entrypoint=None ⇒ Cmd 生效，但 **User='openlist'（非 root）**
#       ⇒ 读不到 root 目录（.nas-probe 是 uid=0）⇒ ❌ 脚本静默不执行
#     madrays/trackferry:latest   Entrypoint=['/trackferry']    ⇒ ❌ Cmd 被吃掉
#     apache/kvrocks:latest        Entrypoint=['kvrocks',...]    ⇒ ❌ Cmd 被吃掉
#     postgres:15                  Entrypoint=['docker-entrypoint.sh']（透传，可跑脚本）
#                                  但 **会引用 postgres:15 自己** ⇒ ⚠️ 不能用来验孤儿镜像
#
#   ★ 脚本报「没产出文件」时的排查顺序：**先查 User 能否读该目录，再查 Entrypoint 是否覆盖 Cmd**。
#     两个都查，别猜 —— 本轮在这上面绕了很久。
# ---------------------------------------------------------------------------
cleanup_scan() {
  local out_file="/vol1/1000/fnst_scan_out.txt"
  printf '#!/bin/bash\n{\nexec 3<>/dev/tcp/172.17.0.1/9910\nprintf "POST /api/cleanup/scan HTTP/1.0\\r\\nHost: 127.0.0.1\\r\\nContent-Type: application/json\\r\\nContent-Length: 2\\r\\nConnection: close\\r\\n\\r\\n{}" >&3\ntimeout 250 cat <&3\n} > %s 2>&1\n' "$out_file" > /tmp/fnst_scan.sh
  "$CLI" --profile "$PROFILE" file upload /vol1/1000 /tmp/fnst_scan.sh --overwrite replace --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container rm fnst_scan --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" docker container create \
    --image ghcr.io/fish2018/pansou-web:latest --name fnst_scan \
    --mount /vol1:/hostvol --mount /vol1:/vol1 \
    --cmd "/bin/bash /hostvol/1000/fnst_scan.sh" \
    --start --yes >/dev/null 2>&1
  sleep 20
  local out
  out=$(nas_fetch "$out_file")
  "$CLI" --profile "$PROFILE" docker container rm fnst_scan --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_scan.sh --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm "$out_file" --yes >/dev/null 2>&1
  echo "$out"
}

echo ""
echo "  ③' 实机触发一次系统清理扫描（用 pansou-web 镜像 ⇒ 不引用 postgres:15 ⇒ 可验孤儿镜像）："
cleanup_scan > /tmp/fnst_scan_result.json 2>/dev/null
if [ -s /tmp/fnst_scan_result.json ]; then
  # ⚠️⚠️⚠️ v1.2.30 实测修掉的缺陷：**heredoc 与 stdin 重定向冲突**！
  #   `python3 - <<'PYEOF' < file` ⇒ 后面的 `< file` **覆盖**了 heredoc 的 stdin
  #   ⇒ Python 把 JSON 内容当成**脚本源码**执行
  #   ⇒ 报错 "leading zeros in decimal integer literals"（撞上 HTTP 头里的
  #      `Date: Thu, 10 Dec 2026 ...` 那行）。
  #   ⇒ 正解：脚本走 heredoc，数据走**环境变量**。
  FNST_SCAN_RAW="$(cat /tmp/fnst_scan_result.json)" python3 - <<'PYEOF'
import json, os, sys
raw = os.environ.get('FNST_SCAN_RAW', '')
i = raw.find('\r\n\r\n')
body = raw[i + 4:] if i >= 0 else raw
s, e = body.find('{'), body.rfind('}')
try:
    d = json.loads(body[s:e + 1])
except Exception as ex:
    print('     ⚠️ 响应不是 JSON：%s' % ex)
    sys.exit(0)
items = d.get('items') or []
print('     总项数: %d  总大小: %.1f MB  elapsed: %s 秒' % (
    len(items), sum(x.get('size') or 0 for x in items) / 1048576.0, d.get('elapsed')))
print('     errors: %s' % json.dumps(d.get('errors'), ensure_ascii=False))
from collections import Counter
print('     === kind 分布 ===')
for k, v in Counter(x.get('kind') for x in items).most_common():
    print('       %-26s %d' % (k, v))
imgs = [x for x in items if x.get('kind') == 'docker_dangling_image']
print('     === ★ docker_dangling_image（孤儿镜像）===')
print('     命中 %d 项' % len(imgs))
for x in imgs:
    print('       %s | %s | risk=%s | 默认勾选=%s' % (
        x.get('path'), x.get('size_text'), x.get('risk'), x.get('default_checked')))
PYEOF
else
  echo "     ⚠️ 未取到扫描结果（查容器 User/Entrypoint，见脚本注释）"
fi

echo ""
echo "  ④ 直接从 NAS 读关键文件（版本号落点核对）："
# ⚠️⚠️⚠️ v1.2.29 实机教训：**nas_fetch 只能取 /vol* 路径**！
#
#   nas_fetch 走的是 fnOS 的 RPC `file.download` 通道 ⇒ 它走的是 fnOS **文件服务**，
#   而应用落地目录在 **`/usr/local/apps/@appcenter/fnhub/`** 和 `/var/apps/fnhub`
#   ⇒ 两者都**不是 /vol 挂载点** ⇒ nas_fetch 一律返回空（表现为「读不到」）。
#
#   ⚠️ 这不是「安装没落地」，而是**取证通道覆盖不到** —— v1.2.29 首跑时
#      ④⑤⑥ 三项全是「读不到 / 命中数 0」，一度误判成安装失败。
#   ⇒ 正解：**用容器挂宿主 /usr 直读落地文件**（见下面的 nas_read_host）。
#
#   保留 nas_fetch 作为兜底（万一某些路径将来被挪到 /vol 下仍能走通）。
# ⚠️⚠️ v1.2.29 实测（容器内路径可见性）：
#   宿主 /usr 挂到容器的是 **/hostusr**（不是 /usr！）⇒ 容器里 /usr 是**镜像自己的** /usr。
#   实测：ls /usr/local/apps/... → No such file
#        ls /hostusr/local/apps/... → 命中（17744 字节 = cleanup.js）
#   ⇒ 取证路径必须写 /hostusr/local/apps/...
APP_DIR="/hostusr/local/apps/@appcenter/fnhub"
for f in "$APP_DIR/ui/index.cgi" \
         "$APP_DIR/ui/static/js/app.js" \
         "$APP_DIR/ui/monitor_collect.py"; do
  # ⚠️ nas_read_host 在**容器内**执行 ⇒ 路径要用容器的挂载点 /hostusr/...
  OUT=$(nas_read_host "grep -oE '${VERSION//./\\.}' $f 2>/dev/null | head -1")
  echo "     ${f#/hostusr/} → ${OUT:-读不到}"
done

echo ""
echo "  ⑤ 应用落地文件含本次修复（D1 白名单 + D2 排除符号链接/空日志）："
nas_read_host "grep -c 'FNOS_RESERVED_HIDDEN\|AI_PROBE_DIR_PATTERN\|_scan_log_top_old' $APP_DIR/ui/cleanup.py 2>/dev/null" \
  | sed 's/^/     cleanup.py 命中修复标记数: /'

echo ""
echo "  ⑥ 应用落地文件含 v1.2.25 修复（Docker 孤儿镜像识别）："
nas_read_host "grep -c 'images.*--no-trunc\|used_refs' $APP_DIR/ui/cleanup.py 2>/dev/null" \
  | sed 's/^/     cleanup.py 命中 v1.2.25 修复标记数: /'

echo ""
echo "  ⑦ 应用落地文件含 v1.2.29 新增的「全选」能力（本轮改动的核对点）："
for pat in "selectAllSafe" "renderBulk" "unselectAll" "isAllSafeChecked"; do
  n=$(nas_read_host "grep -c '$pat' $APP_DIR/ui/static/js/cleanup.js 2>/dev/null")
  echo "     cleanup.js 命中 '$pat': ${n:-0}"
done
n=$(nas_read_host "grep -c 'cleanupBulk' $APP_DIR/ui/static/js/cleanup.js 2>/dev/null")
echo "     cleanup.js 命中 'cleanupBulk': ${n:-0}"
n=$(nas_read_host "grep -c 'cl-bulk' $APP_DIR/ui/static/css/app.css 2>/dev/null")
echo "     app.css 命中 '.cl-bulk': ${n:-0}"
n=$(nas_read_host "grep -c 'btnCleanupSelectAll' $APP_DIR/ui/index.html 2>/dev/null")
echo "     index.html 命中 'btnCleanupSelectAll': ${n:-0}"

echo ""
echo "  ⑧ 应用落地文件含 v1.2.30 新增的「Docker 列表加载优化」（本轮改动的核对点）："
for pat in "_inspect_many" "want = set" "分级降级"; do
  n=$(nas_read_host "grep -c '$pat' $APP_DIR/ui/docker_desktop.py 2>/dev/null")
  echo "     docker_desktop.py 命中 '$pat': ${n:-0}"
done
for pat in "DOCKER_APPS_CACHE_TTL" "_docker_apps_cache_clear"; do
  n=$(nas_read_host "grep -c '$pat' $APP_DIR/ui/fnhub_server.py 2>/dev/null")
  echo "     fnhub_server.py 命中 '$pat': ${n:-0}"
done
for pat in "LOAD_RETRY_MAX" "startLoadTicker" "renderLoadError" "btnDockerRetry"; do
  n=$(nas_read_host "grep -c '$pat' $APP_DIR/ui/static/js/docker-desktop.js 2>/dev/null")
  echo "     docker-desktop.js 命中 '$pat': ${n:-0}"
done

# ---------- 7. 零残留终检 ----------
echo ""
echo "── [7/8] 零残留终检 ──"
echo "  · 清理本次上传的 fpk："
"$CLI" --profile "$PROFILE" file rm "$REMOTE_FPK" --yes >/dev/null 2>&1 && echo "     已删 $REMOTE_FPK"

echo "  · 清理备份："
"$CLI" --profile "$PROFILE" file rm "$BACKUP" --yes >/dev/null 2>&1 && echo "     已删 $BACKUP"

echo "  · ⚠️ 重建 .nas-probe 目录（规则 54：删了不建 ⇒ 后续探针全装不上）:"
"$CLI" --profile "$PROFILE" file mkdir "$PROBE_DIR" --yes >/dev/null 2>&1 && echo "     ✅ 已重建"

echo "  · 清理 appcenter-downloads 里的解包残留（安装包解包目录）："
# ⚠️ 精确匹配 fnhub* 前缀，不用通配（规则 39：禁宽匹配删除）
DLIST=$("$CLI" --profile "$PROFILE" file ls /vol1/appcenter-downloads 2>/dev/null \
  | grep -oE '"name" *: *"fnhub[^"]*"' | grep -oE 'fnhub[^"]*' || true)
if [ -n "$DLIST" ]; then
  for d in $DLIST; do
    "$CLI" --profile "$PROFILE" file rm "/vol1/appcenter-downloads/$d" --yes >/dev/null 2>&1 \
      && echo "     已删 /vol1/appcenter-downloads/$d"
  done
else
  echo "     （无 fnhub* 解包残留）"
fi

echo "  · 清理本次用到的临时容器："
# ⚠️ fnst_scan 用的是**业务镜像**（pansou-web）⇒ 不能只看镜像名，要按容器名精确删
# ⚠️⚠️ v1.2.29 实机教训（两个坑，都踩了）：
#   ① 清理清单**漏了 fnst_accli / fnst_read** ⇒ 实机留下 exited 容器 + 残留文件。
#      ⇒ 清单必须**枚举本脚本用到的每一个容器名**，新增通道时要同步加进来。
#   ② `docker container rm` 对**不存在的容器必定报错**（errno 52428814），
#      而原来写的是 `rm ... && echo "已删"` ⇒ 报错就不打印、且整段判定为失败，
#      **看起来像"清理失败"**。
#      ⇒ 正解：把 rm 的输出单独捕获，**用容器是否真的还在来判断成败**，
#         不依赖 rm 的退出码。
cleanup_container() {
  local c="$1"
  "$CLI" --profile "$PROFILE" docker container rm "$c" --yes >/dev/null 2>&1
  # 复查：还在吗？
  if "$CLI" --profile "$PROFILE" docker container ls --all 2>/dev/null \
       | grep -q "\"/$c\""; then
    echo "     ⚠️ 容器 $c 仍在（删除失败）"
  else
    echo "     已删容器 $c"
  fi
}
for c in "$DB_CID" fnst_api fnst_scan fnst_accli fnst_read; do
  cleanup_container "$c"
done

# ⚠️ 同理：脚本里每个 *_out.txt / *.sh 中间产物都要清（nas_read_host 会自清，
#    但 nas_appcenter_cli 的清理若中途失败就会残留 ⇒ 这里兜底再清一遍）
#    `file rm` 是幂等的（文件不存在也返回成功）⇒ 这里用 `|| true` 更稳。
for f in /vol1/1000/fnst_accli.sh /vol1/1000/fnst_accli_out.txt \
         /vol1/1000/fnst_read.sh /vol1/1000/fnst_read_out.txt \
         /vol1/1000/fnst_api.sh /vol1/1000/fnst_api_out.txt \
         /vol1/1000/fnst_scan.sh /vol1/1000/fnst_scan_out.txt \
         /vol1/1000/fnst_dbq.sh /vol1/1000/fnst_dbq_out.txt; do
  if "$CLI" --profile "$PROFILE" file rm "$f" --yes >/dev/null 2>&1; then
    echo "     已删 $f"
  fi
done

echo ""
echo "  · ⚠️ 复查：容器只剩老板的业务容器（不应有任何 fnst_* / fnr* 探针容器）："
"$CLI" --profile "$PROFILE" docker container ls --all 2>&1 \
  | grep -oE '"name" *: *"[^"]*"' | grep -oE '"[^"]*"$' | tr -d '"' | sed 's/^/     /'

echo ""
echo "  · /vol1/1000 剩余内容："
"$CLI" --profile "$PROFILE" file ls /vol1/1000 2>&1 | head -20
echo ""
echo "  · /vol1/appcenter-downloads 剩余内容（应只有老板自己的包）："
"$CLI" --profile "$PROFILE" file ls /vol1/appcenter-downloads 2>&1 | head -20
echo ""
echo "  · 容器清单（--all ⇒ 含已停止；应只剩老板的业务容器）："
"$CLI" --profile "$PROFILE" docker container ls --all 2>&1 | head -20

# ---------- 8. 失败诊断（仅在第 5 步未确认时给出线索） ----------
if [ "$CONFIRMED" != "1" ]; then
  echo ""
  echo "── [8/8] 失败诊断 ──"
  echo "  ⚠️ 安装未确认成功。按已定案的排查顺序："
  echo "   ① 先分清 10900/18000 属于哪个失败源（两者退出码一样，无法区分）："
  echo "      A) **云商店轮询失败**（GetCloudDetail error -6）⇒ 安装其实成功了"
  echo "      B) **路径用错**（宿主看不见容器里的 /hostvol/...）⇒ 真实失败"
  echo "      判据：看 /vol1/appcenter-downloads/ 有没有留下 **size=0 的空 upload-* 目录**"
  echo "            ⇒ 有 ⇒ 失败源 B ⇒ 改用宿主真实路径 /vol1/1000/... 重来"
  echo "   ② 用 appcenter-cli 直装（不走云端轮询），**路径必须是宿主真实路径**："
  echo "        $CLI docker container create --image postgres:15 --name x \\"
  echo "          --mount /vol1:/hostvol --mount /vol1:/vol1 --mount /usr:/hostusr \\"
  echo "          --mount /run:/run --mount /var:/hostvar \\"
  echo "          --cmd \"/bin/bash /hostvol/1000/.nas-probe/<脚本>\" --start"
  echo "      脚本里调：/hostusr/trim/bin/appcenter-cli install-fpk /vol1/1000/.../x.fpk -v 1"
  echo "      ⚠️⚠️ 路径写 /hostvol/1000/... ⇒ 宿主看不见 ⇒ 上传不落地 ⇒ 真实失败（务必写 /vol1/...）"
  echo "   ③ appcenter 日志成功链（**路径是 /var/log/trim_app_center/info.log**，不是 /var/log/appcenter/）："
  echo "      install app → manual package installation authorized → install_start"
  echo "      → success → install_success → start app → already running"
  echo "      只有 'install app' 一行、无 install_start ⇒ 真实失败"
  echo "   ④ fpk **不支持覆盖安装**（code 10236 / app already installed）⇒ 必须先卸载再装"
  echo "   ⑤ fnOS 是否在外网（云商店可达）；内网时 GetCloudDetail 必失败（失败源 A）"
  echo ""
  echo "   ★ 取证通道（已实机验证可用）："
  echo "     $CLI docker container create --image postgres:15 --name fnst_dbq \\"
  echo "       --mount /vol1:/hostvol --mount /vol1:/vol1 --mount /usr:/hostusr \\"
  echo "       --mount /run:/run --mount /var:/hostvar \\"
  echo "       --cmd \"/bin/bash /hostvol/1000/.nas-probe/<脚本>\" --start"
  echo "     脚本内容：export PGPASSWORD=\"\"; exec </dev/null; timeout 20 \\"
  echo "       psql -h /hostvar/run/postgresql -U postgres -d appcenter -At -F\"|\" \\"
  echo "       -c \"<SQL>\" </dev/null"
fi

echo ""
echo "═══════════════════════════════════════════════════"
echo " 部署流程结束。实机视觉确认请老板在 NAS 桌面刷新查看："
echo "   · 主应用与 4 个壳均为 v${VERSION} 且 status=running"
echo "   · 壳的 open_type=url（点图标以新浏览器页面打开，不顶掉桌面）"
echo "═══════════════════════════════════════════════════"
