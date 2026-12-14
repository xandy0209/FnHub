#!/usr/bin/env bash
# ============================================================
# 反向验证：probe_scroll_layout.py 的断言**真的会红**，不是假绿
# ============================================================
# 目的：证明 v1.1.108 的核心改造（整页滚动 → 固定头 + 内容区独立滚动）
#       是被**真断言**覆盖的，而不是「探针怎么写都绿」。
#
# 反证场景（每个都是真实可能发生的回归）：
#   R1「退回整页滚动」：body 不再是固定高度的 flex 列容器
#       ⇒ A 组（文档高度 / 整页滚动）+ B 组（内容区滚动）变红
#   R2「内容区不再伸缩」：.content-scroll 的 flex:1 1 auto → 0 0 auto
#       ⇒ 内容区被内容撑高 ⇒ 整页重新出现滚动条
#   R3「标签栏跟着内容滚走」：把 .tabbar-band 挪进 .content-scroll
#       ⇒ B 组（标签栏位移）必红
#   R4「内容区冒出横向滚动条」：overflow-x: hidden → visible
#       ⇒ F 组（overflow-x）变红
#
# ⚠️ 已排除的**无效**反证（v1.1.108 实测，记录在此避免以后重复踩）：
#   · `min-height: 0` → `auto`：对 **scroll container** 是 no-op
#     （CSS Flexbox 规范：scroll container 的 automatic minimum size 恒为 0）
#     ⇒ 探针抓不到，**不是**探针假绿，是这个改动根本不改变行为。
#   · `overflow-y: auto` → `visible`：会被 CSS 规范**回算**成 auto
#     （overflow-x/y 联动：一个 visible + 另一个非 visible ⇒ visible 算作 auto）
#     ⇒ 同样不改变行为。探针后来改用 **CSSOM 声明值**（而非 computed 值）来抓它。
#
# 用法：bash verify/verify_scroll_layout_revert.sh
# ============================================================
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CSS="$ROOT/app/ui/static/css/app.css"
HTML="$ROOT/app/ui/index.html"
PROBE="$ROOT/verify/probe_scroll_layout.py"
CSS_BAK="$(mktemp -t fnhub_sl_css).css"
HTML_BAK="$(mktemp -t fnhub_sl_html).html"

echo "=========================================="
echo "反向验证：内容区独立滚动（v1.1.108）"
echo "=========================================="

cp "$CSS" "$CSS_BAK"
cp "$HTML" "$HTML_BAK"
restore() {
  cp "$CSS_BAK" "$CSS"
  cp "$HTML_BAK" "$HTML"
  rm -f "$CSS_BAK" "$HTML_BAK"
  echo ""
  echo "已还原 app.css 与 index.html"
}
trap restore EXIT

run_probe() {
  (cd "$ROOT" && python3 "$PROBE" 2>&1)
}

# 统计变红项数（不依赖具体文案）
count_red() {
  echo "$1" | grep -cE "^\s+\[FAIL\]" || true
}

# 列出变红项（用于人工确认抓对了地方）
list_red() {
  echo "$1" | grep -E "^\s+\[FAIL\]" | sed 's/^\s*\[FAIL\] //' | sed 's/ <<<.*//' | head -12 | sed 's/^/    - /'
}

############################################################
# R1：退回整页滚动
############################################################
echo ""
echo "──────── R1：退回整页滚动（body 不再固定高度）────────"
python3 - "$CSS" <<'PY'
import io, re, sys
p = sys.argv[1]
s = io.open(p, encoding='utf-8').read()
m = re.search(r'(body\s*\{[^}]*?height:\s*100dvh;[^}]*?\})', s, re.S)
if not m:
    print("!! 没找到 body 的 100dvh 规则 —— 反向验证不成立"); sys.exit(2)
new = m.group(1)
new = re.sub(r'height:\s*100dvh;', 'height: auto;', new)
new = re.sub(r'display:\s*flex;', 'display: block;', new)
new = re.sub(r'flex-direction:\s*column;', '', new)
new = re.sub(r'overflow:\s*hidden;', 'overflow: visible;', new)
io.open(p, 'w', encoding='utf-8').write(s[:m.start()] + new + s[m.end():])
print("  已把 body 退回：height:auto / display:block / overflow:visible")
PY
if [ $? -ne 0 ]; then echo "❌ R1 不成立"; exit 2; fi
OUT="$(run_probe)"
echo "$OUT" | grep -E "通过 [0-9]+ 项" | sed 's/^/  /'
R1_FAIL="$(count_red "$OUT")"
list_red "$OUT"
cp "$CSS_BAK" "$CSS"

############################################################
# R2：内容区不再伸缩
############################################################
echo ""
echo "──────── R2：内容区 flex:1 1 auto → 0 0 auto（不再伸缩）────────"
python3 - "$CSS" <<'PY'
import io, sys
p = sys.argv[1]
s = io.open(p, encoding='utf-8').read()
if "flex: 1 1 auto;" not in s:
    print("!! 没找到 flex: 1 1 auto —— 反向验证不成立"); sys.exit(2)
io.open(p, 'w', encoding='utf-8').write(s.replace("flex: 1 1 auto;", "flex: 0 0 auto;", 1))
print("  已把 .content-scroll 的 flex 改成 0 0 auto")
PY
if [ $? -ne 0 ]; then echo "❌ R2 不成立"; exit 2; fi
OUT="$(run_probe)"
echo "$OUT" | grep -E "通过 [0-9]+ 项" | sed 's/^/  /'
R2_FAIL="$(count_red "$OUT")"
list_red "$OUT"
cp "$CSS_BAK" "$CSS"

############################################################
# R3：标签栏跟着内容滚走
############################################################
echo ""
echo "──────── R3：标签栏回到内容区内（跟着滚走）────────"
python3 - "$HTML" <<'PY'
import io, re, sys
p = sys.argv[1]
s = io.open(p, encoding='utf-8').read()
m = re.search(r'\n<div class="tabbar-band">.*?\n</div>\n', s, re.S)
if not m:
    print("!! 没找到 .tabbar-band 块 —— 反向验证不成立"); sys.exit(2)
block = m.group(0)
s = s[:m.start()] + "\n" + s[m.end():]
anchor = '<div class="content-scroll">\n<div class="wrap">'
if anchor not in s:
    print("!! 没找到内容区锚点 —— 反向验证不成立"); sys.exit(2)
s = s.replace(anchor, '<div class="content-scroll">\n' + block.rstrip() + '\n<div class="wrap">', 1)
io.open(p, 'w', encoding='utf-8').write(s)
print("  已把 .tabbar-band 挪进 .content-scroll")
PY
if [ $? -ne 0 ]; then echo "❌ R3 不成立"; exit 2; fi
OUT="$(run_probe)"
echo "$OUT" | grep -E "通过 [0-9]+ 项" | sed 's/^/  /'
R3_FAIL="$(count_red "$OUT")"
list_red "$OUT"
cp "$HTML_BAK" "$HTML"

############################################################
# R4：内容区冒出横向滚动条
############################################################
echo ""
echo "──────── R4：内容区 overflow-x: hidden → visible ────────"
python3 - "$CSS" <<'PY'
import io, sys
p = sys.argv[1]
s = io.open(p, encoding='utf-8').read()
if "overflow-x: hidden;" not in s:
    print("!! 没找到 overflow-x: hidden —— 反向验证不成立"); sys.exit(2)
io.open(p, 'w', encoding='utf-8').write(s.replace("overflow-x: hidden;", "overflow-x: visible;", 1))
print("  已把 .content-scroll 的 overflow-x 改成 visible")
PY
if [ $? -ne 0 ]; then echo "❌ R4 不成立"; exit 2; fi
OUT="$(run_probe)"
echo "$OUT" | grep -E "通过 [0-9]+ 项" | sed 's/^/  /'
R4_FAIL="$(count_red "$OUT")"
list_red "$OUT"
cp "$CSS_BAK" "$CSS"

############################################################
# 结论
############################################################
echo ""
echo "=========================================="
echo "反向验证汇总："
echo "  R1 退回整页滚动       → 变红 ${R1_FAIL} 项"
echo "  R2 内容区不再伸缩    → 变红 ${R2_FAIL} 项"
echo "  R3 标签栏回到内容区内 → 变红 ${R3_FAIL} 项"
echo "  R4 内容区冒出横向滚动 → 变红 ${R4_FAIL} 项"
echo "=========================================="
if [ "${R1_FAIL}" -ge 2 ] && [ "${R2_FAIL}" -ge 1 ] && [ "${R3_FAIL}" -ge 1 ] && [ "${R4_FAIL}" -ge 1 ]; then
  echo "✅ 反向验证成立：四个回归场景都被探针抓住"
  exit 0
fi
echo "❌ 反向验证失败：有场景没被抓住"
echo "   ⇒ 探针是假绿，必须补断言"
exit 1
