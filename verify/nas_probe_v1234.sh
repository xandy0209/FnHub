#!/bin/bash
# ---------------------------------------------------------------------------
# v1.2.34 实机取证（NAS 落地文件层）
#
# 验证 NAS 上真实落地的文件里，新功能代码**确实存在**：
#   ① 卡片标题栏点击折叠（card-fold.js）
#   ② 系统清理选择按钮布局（index.html / app.css / cleanup.js）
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
APP_DIR="/usr/local/apps/@appcenter/fnhub"
CID="fnst_v1234"

cleanup() {
  "$CLI" --profile "$PROFILE" docker container rm "$CID" --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_v1234.sh --yes >/dev/null 2>&1
  "$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_v1234_out.txt --yes >/dev/null 2>&1
}
trap cleanup EXIT

cat > /tmp/fnst_v1234_body.sh <<'BODY'
#!/bin/bash
APP=/hostusr/local/apps/@appcenter/fnhub/ui
echo "=== [A] 卡片标题栏点击折叠（card-fold.js）==="
F="$APP/static/js/card-fold.js"
echo "card-fold.js 存在：$([ -f "$F" ] && echo YES || echo NO)"
echo "标题栏通路（isInteractive 函数）：$(grep -c 'function isInteractive' "$F" 2>/dev/null)"
echo "directHeader（精确取直接子级 header）：$(grep -c 'function directHeader' "$F" 2>/dev/null)"
echo "标题栏标记 data-card-head-clickable：$(grep -c 'data-card-head-clickable' "$F" 2>/dev/null)"
echo "旧按钮通路仍在（data-card-fold）：$(grep -c 'data-card-fold' "$F" 2>/dev/null)"
echo
echo "=== [B] 标题栏 hover 反馈（app.css）==="
C="$APP/static/css/app.css"
echo ".cl-bulk-global（全局按钮组样式）：$(grep -c '^\.cl-bulk-global {' "$C" 2>/dev/null)"
echo ".cl-bulk-global[hidden] 显式声明：$(grep -c '\.cl-bulk-global\[hidden\]' "$C" 2>/dev/null)"
echo "header[data-card-head-clickable] 规则：$(grep -c 'data-card-head-clickable' "$C" 2>/dev/null)"
echo
echo "=== [C] 系统清理选择按钮布局（index.html）==="
H="$APP/index.html"
echo "clBulkGlobal 在工具条内：$(grep -c 'id="clBulkGlobal"' "$H" 2>/dev/null)"
echo "cleanupBulk 独立第二行：$(grep -c '<div class="cl-bulk" id="cleanupBulk"' "$H" 2>/dev/null)"
echo "★ 旧元素 clBulkThis 已移除：$(grep -c 'id="clBulkThis"' "$H" 2>/dev/null)"
echo
echo "=== [D] 安全项按钮双向化（cleanup.js）==="
J="$APP/static/js/cleanup.js"
echo "unselectCurrentSafe（撤销本类安全项）：$(grep -c 'function unselectCurrentSafe' "$J" 2>/dev/null)"
echo "取消态文案「取消选择所有安全项」：$(grep -c '取消选择所有安全项' "$J" 2>/dev/null)"
echo "选中态文案「选中所有安全项」：$(grep -c '选中所有安全项' "$J" 2>/dev/null)"
echo "★ 旧死代码 askConfirmWord 已清除：$(grep -c 'askConfirmWord' "$J" 2>/dev/null)"
echo "★ 旧死代码 selectAllCaution 已清除：$(grep -c 'selectAllCaution' "$J" 2>/dev/null)"
BODY

b64=$(base64 < /tmp/fnst_v1234_body.sh | tr -d '\n')
printf '#!/bin/bash\necho %s | base64 -d > /tmp/body.sh\nbash /tmp/body.sh > /hostvol/1000/fnst_v1234_out.txt 2>&1\n' "$b64" > /tmp/fnst_v1234.sh

"$CLI" --profile "$PROFILE" file upload /vol1/1000 /tmp/fnst_v1234.sh --overwrite replace --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" docker container rm "$CID" --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" docker container create \
  --image postgres:15 --name "$CID" \
  --mount /vol1:/hostvol --mount /vol1:/vol1 \
  --mount /usr:/hostusr --mount /run:/run --mount /var:/hostvar \
  --cmd "/bin/bash /hostvol/1000/fnst_v1234.sh" \
  --start --yes >/dev/null 2>&1
sleep 6

echo "════════ FnHub v1.2.34 实机落地取证 ════════"
python3 "$ROOT/verify/nas_fetch_api.py" --profile "$PROFILE" \
  --fetch /vol1/1000/fnst_v1234_out.txt 2>/dev/null
echo "════════════════════════════════════════════"
