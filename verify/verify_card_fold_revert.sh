#!/usr/bin/env bash
# =============================================================================
# 卡片折叠 —— 反向验证（v1.1.95）
#
# 目的：证明 probe_card_fold.py 的断言**真的会红**，不是假绿。
#
# ⚠️ 记忆铁律：探针的反向验证必须是「行为断言」，
#    只查源码字符串会假绿（老实现的函数定义一直在，只是不被调用）。
#
# 三重反向验证：
#   R1  撤掉 JS 实现   → 折叠按钮点了没反应 ⇒ 应 FAIL ≥ 5
#   R2  撤掉 CSS 规则   → 加了 folded 类但 body 不隐藏 ⇒ 应 FAIL ≥ 4
#   R3  把 panel-tools 移出 .wrap → 卡片宽度对不上 ⇒ 应 FAIL ≥ 3
#
# 用法：bash verify/verify_card_fold_revert.sh
# =============================================================================
set -u

ROOT="/Volumes/SSD-Data/trae/FnOsApp"
PORT="${FNHUB_PORT:-19931}"
HTML="$ROOT/app/ui/index.html"
CSS="$ROOT/app/ui/static/css/app.css"
JS="$ROOT/app/ui/static/js/card-fold.js"

BACKUP=$(mktemp -d)
cp "$HTML" "$BACKUP/index.html"
cp "$CSS" "$BACKUP/app.css"
cp "$JS"  "$BACKUP/card-fold.js"

restore() {
  cp "$BACKUP/index.html" "$HTML"
  cp "$BACKUP/app.css"    "$CSS"
  cp "$BACKUP/card-fold.js" "$JS"
  rm -rf "$BACKUP"
  echo ""
  echo "--- 已还原 ---"
}
trap restore EXIT

run_probe() {
  ( cd "$ROOT" && FNHUB_PORT="$PORT" python3 verify/probe_card_fold.py 2>&1 )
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
  printf '%s\n' "$out" | grep '^  ✗' | head -8 | sed 's/^/       /'
}

echo "=============================================="
echo "R1 撤掉 JS 实现（card-fold.js 变空）"
echo "=============================================="
: > "$JS"
OUT=$(run_probe)
expect_fail "撤掉 JS" 5 "$OUT"

echo ""
echo "=============================================="
echo "R2 撤掉 CSS 折叠规则"
echo "=============================================="
cp "$BACKUP/card-fold.js" "$JS"
python3 - "$CSS" <<'PY'
import sys, re
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
s = s.replace('.card.folded > .body { display: none; }', '/* REVERTED */')
s = s.replace('.card.folded > header { border-bottom: none; }', '/* REVERTED */')
open(p, 'w', encoding='utf-8').write(s)
PY
OUT=$(run_probe)
expect_fail "撤掉 CSS" 4 "$OUT"

echo ""
echo "=============================================="
echo "R3 把 panel-tools 移出 .wrap（还原宽度 bug）"
echo "=============================================="
cp "$BACKUP/app.css" "$CSS"
python3 - "$HTML" <<'PY'
import sys, re
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
# 找到 panel-tools 整块，搬到 </body> 前（wrap 之外）
m = re.search(r'  <!-- ====================== 面板四：系统工具 ======================.*?</div>\n  </div>\n', s, re.S)
if not m:
    print("!! 没找到 panel-tools 块")
    sys.exit(2)
block = m.group(0)
s = s.replace(block, '')
s = s.replace('</body>', block + '</body>')
open(p, 'w', encoding='utf-8').write(s)
PY
OUT=$(run_probe)
expect_fail "移出 .wrap" 3 "$OUT"

echo ""
echo "=============================================="
echo "R4 撤掉「默认收缩」支持（v1.1.99）"
echo "=============================================="
cp "$BACKUP/index.html" "$HTML"
python3 - "$JS" <<'PY'
import sys, re
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
# 把「没有历史记录时用卡片声明的默认值」这条逻辑去掉
# ⇒ readState 恒返回 false ⇒ 默认展开 ⇒ 「默认收缩」的断言必须红
before = s
s = s.replace("    if (!has) v = defaultFolded(card);", "    if (!has) v = false;")
if s == before:
    print("!! 没找到要撤掉的默认折叠逻辑")
    sys.exit(2)
open(p, 'w', encoding='utf-8').write(s)
PY
OUT=$(run_probe)
expect_fail "撤掉默认收缩" 8 "$OUT"

echo ""
echo "=============================================="
if [ "$FAILED" -eq 0 ]; then
  echo "🎉 四重反向验证全部生效（探针不是假绿）"
else
  echo "🚨 有反向验证未生效 —— 探针存在假绿"
fi
echo "=============================================="
exit $FAILED
