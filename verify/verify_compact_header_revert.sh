#!/bin/bash
# ==========================================================================
# 反向验证：顶栏 + 标签栏高度压缩（v1.1.105b）
#
# 目的：证明 verify/probe_compact_header.py 不是「假绿」——
#       把压缩改回去，探针必须 FAIL。
#
# ⚠️ 两个 bash 坑（v1.1.105 已踩过，别再踩）：
#   ① 变量名后跟全角字符 ⇒ bash 把 `$N（` 当变量名 ⇒ unbound variable ⇒ 静默退出
#      ⇒ 一律写 ${N}
#   ② `grep ... | head -N` 的 SIGPIPE ⇒ bash 自身被杀
#      ⇒ 用 grep -m N，或把输出写临时文件
# ==========================================================================
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CSS="$ROOT/app/ui/static/css/app.css"
PROBE="$ROOT/verify/probe_compact_header.py"

TMP="$(mktemp -d /tmp/fnhub_compact_revert.XXXXXX)"
cp "$CSS" "$TMP/app.css"

restore() {
  cp "$TMP/app.css" "$CSS"
}
trap 'restore; rm -rf "$TMP"' EXIT

run_probe() {
  python3 "$PROBE" > "$TMP/probe.out" 2>&1
  echo $?
}
count_fail() {
  grep -c '\[FAIL\]' "$TMP/probe.out" 2>/dev/null || echo 0
}
show_fails() {
  grep -m "${1:-8}" '\[FAIL\]' "$TMP/probe.out" 2>/dev/null || true
}

echo "############################################################"
echo "# 反向验证：顶栏 + 标签栏高度压缩（v1.1.105b）"
echo "############################################################"
echo

# ---------------------------------------------------------------- R1
echo "=== R1：把顶栏内边距与行高恢复原值（= 退回未压缩形态）==="
restore
python3 - "$CSS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
s = s.replace("  padding: 13px 1.4rem 10px;", "  padding: 1.5rem 1.4rem 1.1rem;", 1)
s = s.replace("  line-height: 1.25;\n}", "  line-height: 1.6;\n}", 1)
s = s.replace("  line-height: 1.35;\n  margin-top: .05rem;", "  line-height: 1.6;\n  margin-top: .15rem;", 1)
open(p, 'w', encoding='utf-8').write(s)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 4）"
if [ "${N}" -ge 4 ]; then echo "✅ R1 生效"; else echo "❌ R1 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R2
echo "=== R2：把标签栏内边距恢复原值（.65rem/.95rem）==="
restore
python3 - "$CSS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
s = s.replace("  padding: .42rem .9rem;", "  padding: .65rem .95rem;", 1)
open(p, 'w', encoding='utf-8').write(s)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 3）"
if [ "${N}" -ge 3 ]; then echo "✅ R2 生效"; else echo "❌ R2 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R3
echo "=== R3：去掉 .tabs 的 align-items:flex-start（= flex-stretch 循环依赖回来了）==="
restore
python3 - "$CSS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
s = s.replace("  align-items: flex-start;\n}", "}", 1)
open(p, 'w', encoding='utf-8').write(s)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 1）"
if [ "${N}" -ge 1 ]; then echo "✅ R3 生效"; else echo "❌ R3 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R4
echo "=== R4：把「应用到系统」按钮改回标准 .btn 尺寸（= 又把标签栏撑高）==="
restore
python3 - "$CSS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
s = s.replace(
    ".tab-action .btn.primary {\n  padding: .28rem .6rem;\n  font-size: .78rem;\n}",
    ".tab-action .btn.primary { /* reverted */ }", 1)
open(p, 'w', encoding='utf-8').write(s)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 2）"
if [ "${N}" -ge 2 ]; then echo "✅ R4 生效"; else echo "❌ R4 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R5
echo "=== R5：把字号压小（= 用「缩字号」冒充「压高度」，探针必须抓住）==="
restore
python3 - "$CSS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
s = s.replace("  font-size: 1.32rem;", "  font-size: 1rem;", 1)     # h1 变小
s = s.replace("  font-size: .92rem;", "  font-size: .74rem;", 1)      # tab 变小
open(p, 'w', encoding='utf-8').write(s)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 2，『字号不许被压』这条要抓住）"
if [ "${N}" -ge 2 ]; then echo "✅ R5 生效"; else echo "❌ R5 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R6
echo "=== R6：窄屏断点里把 .wrap.topbar 改回大内边距（= 窄屏顶栏反而更高）==="
restore
python3 - "$CSS" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
s = s.replace("  .wrap.topbar { padding: 11px .8rem 9px; }",
              "  .wrap.topbar { padding: 1rem .8rem .9rem; }", 1)
open(p, 'w', encoding='utf-8').write(s)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 1）"
if [ "${N}" -ge 1 ]; then echo "✅ R6 生效"; else echo "❌ R6 假绿"; restore; exit 1; fi
echo

restore
echo "############################################################"
echo "# 🎉 六重反向验证全部生效（探针不是假绿）"
echo "############################################################"
