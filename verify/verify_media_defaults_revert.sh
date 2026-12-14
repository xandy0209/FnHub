#!/usr/bin/env bash
# =============================================================================
# 「图片与壁纸」默认路径 —— 反向验证（v1.1.99）
#
# 目的：证明 probe_media_defaults.py 的断言**真的会红**，不是假绿。
#
# ⚠️ 记忆铁律：探针的反向验证必须是「行为断言」，
#    只查源码字符串会假绿（老实现的函数定义一直在，只是不被调用）。
#
# 三重反向验证：
#   R1 撤掉前端 media 分支的 DEFAULTS 兜底 → 缺 key 时输入框为空 ⇒ 应 FAIL ≥ 10
#   R2 撤掉 renderPreviews 的 DEFAULTS 兜底 → 缩略图显示「无」 ⇒ 应 FAIL ≥ 5
#   R3 撤掉后端 GET /api/config 的补齐逻辑 → 补齐断言红 ⇒ 应 FAIL ≥ 2
#
# 用法：bash verify/verify_media_defaults_revert.sh
# =============================================================================
set -u

ROOT="/Volumes/SSD-Data/trae/FnOsApp"
PORT="${FNHUB_PORT:-19931}"
JS="$ROOT/app/ui/static/js/app.js"
CGI="$ROOT/app/ui/index.cgi"

BACKUP=$(mktemp -d)
cp "$JS"  "$BACKUP/app.js"
cp "$CGI" "$BACKUP/index.cgi"

restore() {
  cp "$BACKUP/app.js"  "$JS"
  cp "$BACKUP/index.cgi" "$CGI"
  rm -rf "$BACKUP"
  echo ""
  echo "--- 已还原 ---"
}
trap restore EXIT

run_probe() {
  ( cd "$ROOT" && FNHUB_PORT="$PORT" python3 verify/probe_media_defaults.py 2>&1 )
}

FAILED=0
expect_fail() {
  local label="$1"; local min="$2"; local out="$3"
  local n
  n=$(printf '%s' "$out" | grep -c '^  ✗' || true)
  if [ "$n" -ge "$min" ]; then
    echo "  ✓ $label → FAIL=${n}（≥ ${min}，断言确实会红）"
  else
    echo "  ✗ $label → 只红 ${n} 项（期望 ≥ ${min}）—— 探针是假绿！"
    FAILED=1
  fi
  printf '%s\n' "$out" | grep '^  ✗' | head -6 | sed 's/^/       /'
}

echo "=============================================="
echo "R1 撤掉前端 media 分支的 DEFAULTS 兜底"
echo "=============================================="
python3 - "$JS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
before = s
s = s.replace(
  "          var mediaVal = (raw === undefined || raw === null)\n"
  "              ? (DEFAULTS[f.key] === undefined ? '' : DEFAULTS[f.key])\n"
  "              : raw;",
  "          var mediaVal = raw;")
if s == before:
    print("!! 没找到 media 分支的 DEFAULTS 兜底")
    sys.exit(2)
open(p, 'w', encoding='utf-8').write(s)
PY
OUT=$(run_probe)
expect_fail "撤掉 media 分支兜底" 10 "$OUT"

echo ""
echo "=============================================="
echo "R2 撤掉 renderPreviews 的 DEFAULTS 兜底"
echo "=============================================="
cp "$BACKUP/app.js" "$JS"
python3 - "$JS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
before = s
s = s.replace(
  "      var url = (raw === undefined || raw === null)\n"
  "          ? (DEFAULTS[f.key] || '')\n"
  "          : (raw || '');",
  "      var url = raw || '';")
if s == before:
    print("!! 没找到 renderPreviews 的 DEFAULTS 兜底")
    sys.exit(2)
open(p, 'w', encoding='utf-8').write(s)
PY
OUT=$(run_probe)
expect_fail "撤掉 renderPreviews 兜底" 5 "$OUT"

echo ""
echo "=============================================="
echo "R3 撤掉后端 GET /api/config 的补齐逻辑"
echo "=============================================="
cp "$BACKUP/app.js" "$JS"
python3 - "$CGI" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
before = s
# ⚠️ 缩进必须与 index.cgi 里的 heredoc **完全一致**（实测是 4 空格）
s = s.replace(
  "for k, v in seed.items():\n    if k not in cfg:\n        cfg[k] = v\n",
  "for k, v in seed.items():\n    pass\n")
if s == before:
    print("!! 没找到后端补齐逻辑")
    sys.exit(2)
open(p, 'w', encoding='utf-8').write(s)
PY
OUT=$(run_probe)
expect_fail "撤掉后端补齐" 1 "$OUT"

echo ""
echo "=============================================="
if [ "$FAILED" -eq 0 ]; then
  echo "🎉 三重反向验证全部生效（探针不是假绿）"
else
  echo "🚨 有反向验证未生效 —— 探针存在假绿"
fi
echo "=============================================="
exit $FAILED
