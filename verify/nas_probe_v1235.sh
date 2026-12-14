#!/bin/bash
# ---------------------------------------------------------------------------
# v1.2.35 实机取证（NAS 落地文件层）
#
# 验证 NAS 上真实落地的文件里，本轮两项改动**确实存在**：
#   ① 「单次清理项过多」修复 —— 前端自动分批 + 后端切批/合并历史接口
#   ② 「AI 工具操作残留」分类下线 —— 分组 4→3、kind 28→24
#
# ⚠️ 为什么不能只看版本号：版本号只证明「装的是这个包」，
#    不证明「包里的文件里有这段代码」⇒ 必须落地取证。
#
# ⚠️ 取回通道：容器挂宿主 /usr 直读落地文件（nas_read_host 同款通道）
# ---------------------------------------------------------------------------
set -uo pipefail

CLI="$HOME/.workbuddy/skills/fnos-cli/scripts/fnos-cli"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROFILE="${PROFILE:-home}"
CID="fnst_v1235"

cleanup() {
  "$CLI" --profile "$PROFILE" docker container rm "$CID" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_v1235.sh --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_v1235_out.txt --yes >/dev/null 2>&1
}
trap cleanup EXIT

cat > /tmp/fnst_v1235_body.sh <<'BODY'
#!/bin/bash
APP=/hostusr/local/apps/@appcenter/fnhub/ui
PY="$APP/cleanup.py"

echo "=== [A] 后端：单批上限与切批接口（cleanup.py）==="
echo "MAX_ITEMS_PER_CALL 常量：$(grep -c 'MAX_ITEMS_PER_CALL = 200' "$PY" 2>/dev/null)"
echo "★ 旧上限 500 已移除：$(grep -c 'len(items) > 500' "$PY" 2>/dev/null)"
echo "_chunk_by_kind（按 kind 聚合切批）：$(grep -c 'def _chunk_by_kind' "$PY" 2>/dev/null)"
echo "api_execute_batch（服务端切批）：$(grep -c 'def api_execute_batch' "$PY" 2>/dev/null)"
echo "api_history_add（写合并历史）：$(grep -c 'def api_history_add' "$PY" 2>/dev/null)"
echo "no_history 开关：$(grep -c 'no_history' "$PY" 2>/dev/null)"

echo
echo "=== [B] 后端：AI 工具操作残留分类已下线（cleanup.py）==="
echo "★ GROUPS 里 ai 分组已移除：$(grep -c '"key": "ai"' "$PY" 2>/dev/null)"
echo "★ KINDS 里 ai_probe_dir 已移除：$(grep -c '"ai_probe_dir": (' "$PY" 2>/dev/null)"
echo "★ KINDS 里 ai_probe_fpk 已移除：$(grep -c '"ai_probe_fpk": (' "$PY" 2>/dev/null)"
echo "★ KINDS 里 ai_tmp_out 已移除：$(grep -c '"ai_tmp_out": (' "$PY" 2>/dev/null)"
echo "★ KINDS 里 ai_shell_scratch 已移除：$(grep -c '"ai_shell_scratch": (' "$PY" 2>/dev/null)"
echo "★ KIND_ORDER 里 AI 四类已移除：$(grep -c '"ai_probe_dir", "ai_probe_fpk", "ai_tmp_out", "ai_shell_scratch"' "$PY" 2>/dev/null)"
echo "★ SCANNERS 里 AI 四类已移除：$(grep -c '"ai_probe_dir": \[\|"ai_probe_fpk": \[\|"ai_tmp_out": \[\|"ai_shell_scratch": \[' "$PY" 2>/dev/null)"
echo "★ KIND_TIMEOUT 里 AI 四类已移除：$(grep -c '"ai_probe_dir": 25' "$PY" 2>/dev/null)"
echo "★ _path_allowed 里 AI 分支已移除：$(grep -c 'ai_probe_dir\|ai_shell_scratch' "$PY" 2>/dev/null) 处 AI 字样（含注释）"
echo "扫描器下线守卫 scan_ai_residue：$(grep -A14 '^def scan_ai_residue' "$PY" 2>/dev/null | grep -c 'return \[\]')"
echo "扫描器下线守卫 _scan_ai_shell_scratch：$(grep -A14 '^def _scan_ai_shell_scratch' "$PY" 2>/dev/null | grep -c 'return \[\]')"

echo
echo "=== [C] 前端：自动分批执行（cleanup.js）==="
J="$APP/static/js/cleanup.js"
echo "BATCH_LIMIT = 200：$(grep -c 'BATCH_LIMIT = 200' "$J" 2>/dev/null)"
echo "chunkByKind（按 kind 聚合切批）：$(grep -c 'function chunkByKind' "$J" 2>/dev/null)"
echo "executeInBatches（逐批执行）：$(grep -c 'function executeInBatches' "$J" 2>/dev/null)"
echo "writeMergedHistory（写合并历史）：$(grep -c 'function writeMergedHistory' "$J" 2>/dev/null)"
echo "各批 no_history=true：$(grep -c 'no_history: true' "$J" 2>/dev/null)"
echo "分批进度文案：$(grep -c '批（' "$J" 2>/dev/null)"
echo "★ 单批失败不中断（batchErrors）：$(grep -c 'batchErrors' "$J" 2>/dev/null)"
echo "★ 清理完成文案：$(grep -c '清理完成：成功' "$J" 2>/dev/null)"

echo
echo "=== [D] 路由：execute_batch / history_add（index.cgi + fnhub_server.py）==="
C="$APP/index.cgi"
S="$APP/fnhub_server.py"
echo "index.cgi 白名单含 execute_batch：$(grep -c '/api/cleanup/execute_batch' "$C" 2>/dev/null)"
echo "index.cgi 白名单含 history_add：$(grep -c '/api/cleanup/history_add' "$C" 2>/dev/null)"
echo "index.cgi POST 判定含 execute_batch：$(grep -c 'CL_PATH" = "/execute_batch' "$C" 2>/dev/null)"
echo "server 路由 _handle_cleanup_execute_batch：$(grep -c '_handle_cleanup_execute_batch' "$S" 2>/dev/null)"
echo "server 路由 _handle_cleanup_history_add：$(grep -c '_handle_cleanup_history_add' "$S" 2>/dev/null)"
echo "server 透传 no_history：$(grep -c 'no_history' "$S" 2>/dev/null)"

echo
echo "=== [E] 版本号（落地 manifest / app_version）==="
echo "manifest version：$(grep -E '^version[[:space:]]*=' /hostusr/local/apps/@appcenter/fnhub/manifest 2>/dev/null | head -1)"
echo "APP_VERSION（index.cgi）：$(grep -E '^APP_VERSION=' "$C" 2>/dev/null | head -1)"
BODY

b64=$(base64 < /tmp/fnst_v1235_body.sh | tr -d '\n')
printf '#!/bin/bash\necho %s | base64 -d > /tmp/body.sh\nbash /tmp/body.sh > /hostvol/1000/fnst_v1235_out.txt 2>&1\n' "$b64" > /tmp/fnst_v1235.sh

"$CLI" --profile "$PROFILE" file upload /vol1/1000 /tmp/fnst_v1235.sh --overwrite replace --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" docker container rm "$CID" --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" docker container create \
  --image postgres:15 --name "$CID" \
  --mount /vol1:/hostvol --mount /vol1:/vol1 \
  --mount /usr:/hostusr --mount /run:/run --mount /var:/hostvar \
  --cmd "/bin/bash /hostvol/1000/fnst_v1235.sh" \
  --start --yes >/dev/null 2>&1
sleep 6

echo "════════ FnHub v1.2.35 实机落地取证 ════════"
python3 "$ROOT/verify/nas_fetch_api.py" --profile "$PROFILE" \
  --fetch /vol1/1000/fnst_v1235_out.txt 2>/dev/null
echo "════════════════════════════════════════════"
