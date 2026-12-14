#!/bin/bash
# ==========================================================================
# 反向验证：标题栏横带（v1.1.105）
#
# 目的：证明 verify/probe_topbar_band.py 不是「假绿」——
#       把实现改坏之后，探针必须 FAIL。
#
# 每一重都先备份 → 改坏 → 跑探针 → 断言「必须红」→ 还原。
# 阈值取「该改动至少会打掉几条断言」，
# 低于阈值说明探针对该改动没覆盖 ⇒ 必须补探针，不能降阈值。
# ==========================================================================
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HTML="$ROOT/app/ui/index.html"
CSS="$ROOT/app/ui/static/css/app.css"
PROBE="$ROOT/verify/probe_topbar_band.py"

TMP="$(mktemp -d /tmp/fnhub_band_revert.XXXXXX)"
cp "$HTML" "$TMP/index.html"
cp "$CSS"  "$TMP/app.css"

restore() {
  cp "$TMP/index.html" "$HTML"
  cp "$TMP/app.css"     "$CSS"
}
trap 'restore; rm -rf "$TMP"' EXIT

run_probe() {
  # ⚠️ 输出写文件而不是走管道：
  #    探针输出几 KB，`| head -8` 会提前关闭管道 → 写端收到 SIGPIPE
  #    → 整个脚本被信号杀掉（表现为「跑到 R1 就静默退出」）。
  python3 "$PROBE" > "$TMP/probe.out" 2>&1
  echo $?
}

count_fail() {
  grep -c '\[FAIL\]' "$TMP/probe.out" 2>/dev/null || echo 0
}

show_fails() {
  # ⚠️ 不用 `| head -N`：head 提前退出会让 grep 收到 SIGPIPE，
  #    bash 自身随之被杀（表现为脚本静默中断在 R1）。
  #    改用 grep -m 自己限条数，不产生 SIGPIPE。
  grep -m "${1:-8}" '\[FAIL\]' "$TMP/probe.out" 2>/dev/null || true
}

echo "############################################################"
echo "# 反向验证：标题栏横带（v1.1.105）"
echo "############################################################"
echo

# ---------------------------------------------------------------- R1
echo "=== R1：把分隔线从 band 移回 .topbar（= 退回旧实现，线被 .wrap 限宽）==="
restore
python3 - "$HTML" "$CSS" <<'PY'
import re, sys
html_p, css_p = sys.argv[1], sys.argv[2]
css = open(css_p, encoding='utf-8').read()
css = css.replace(
    "  border-bottom: 1px solid var(--border-strong);\n"
    "  /* 线下投影：让标题栏「浮」在内容之上，进一步强化分区 */\n"
    "  box-shadow: var(--band-shadow);",
    "  /* REVERT_POINT:band-border */",
    1)
css = css.replace(
    ".topbar {\n  display: flex;",
    ".topbar {\n  /* REVERT_POINT:topbar-border */\n  border-bottom: 1px solid var(--border);\n  display: flex;",
    1)
open(css_p, 'w', encoding='utf-8').write(css)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 3）"
if [ "${N}" -ge 3 ]; then echo "✅ R1 生效"; else echo "❌ R1 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R2
echo "=== R2：把分隔线颜色改回 --border（= 老板说的「颜色区分度不足」）==="
restore
python3 - "$CSS" <<'PY'
import sys
css_p = sys.argv[1]
css = open(css_p, encoding='utf-8').read()
css = css.replace("border-bottom: 1px solid var(--border-strong);",
                  "border-bottom: 1px solid var(--border);", 1)
open(css_p, 'w', encoding='utf-8').write(css)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 8
echo "→ FAIL 数 = ${N}（期望 >= 1）"
if [ "${N}" -ge 1 ]; then echo "✅ R2 生效"; else echo "❌ R2 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R3
echo "=== R3：把 band 退回 .wrap 里面（= 旧结构，线跟着 .wrap 走）==="
restore
python3 - "$HTML" <<'PY'
import sys, re
html_p = sys.argv[1]
h = open(html_p, encoding='utf-8').read()
# 1) header 拆掉，把 topbar 挪回第一个 .wrap 里
h = h.replace('<header class="topbar-band">', '<!--REVERT_START-->', 1)
h = h.replace('</header>\n\n<div class="wrap">', '<!--REVERT_END-->\n<div class="wrap">', 1)
open(html_p, 'w', encoding='utf-8').write(h)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 10
echo "→ FAIL 数 = ${N}（期望 >= 5）"
if [ "${N}" -ge 5 ]; then echo "✅ R3 生效"; else echo "❌ R3 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R4
echo "=== R4：band 宽度限制成 1180px（= 退化回限宽，线又断了）==="
restore
python3 - "$CSS" <<'PY'
import sys
css_p = sys.argv[1]
css = open(css_p, encoding='utf-8').read()
css = css.replace(
    ".topbar-band {\n  /* 背景与内容区拉开",
    ".topbar-band {\n  max-width: 1180px;\n  margin: 0 auto;\n  /* 背景与内容区拉开",
    1)
open(css_p, 'w', encoding='utf-8').write(css)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 10
echo "→ FAIL 数 = ${N}（期望 >= 4）"
if [ "${N}" -ge 4 ]; then echo "✅ R4 生效"; else echo "❌ R4 假绿"; restore; exit 1; fi
echo

# ---------------------------------------------------------------- R5
echo "=== R5：去掉 band 背景（= 标题栏与内容区同色，区分度消失）==="
restore
python3 - "$CSS" <<'PY'
import sys
css_p = sys.argv[1]
css = open(css_p, encoding='utf-8').read()
css = css.replace("  background: var(--bg-elevated);\n"
                  "  /* 分隔线用 --border-strong",
                  "  /* 分隔线用 --border-strong", 1)
open(css_p, 'w', encoding='utf-8').write(css)
PY
run_probe > /dev/null
N="$(count_fail)"
show_fails 6
echo "→ FAIL 数 = ${N}（期望 >= 1）"
if [ "${N}" -ge 1 ]; then echo "✅ R5 生效"; else echo "❌ R5 假绿"; restore; exit 1; fi
echo

restore
echo "############################################################"
echo "# 🎉 五重反向验证全部生效（探针不是假绿）"
echo "############################################################"
