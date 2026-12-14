#!/usr/bin/env bash
# ============================================================
# 反向验证：probe_scroll_lock.py 的断言**真的会红**，不是假绿
# ============================================================
# 目的：证明 v1.1.108 的抽屉滚动锁实现（html.mon-scroll-lock .content-scroll
#       { overflow: hidden }）是被**真断言**覆盖的，而不是「探针怎么写都绿」。
#
# 反证做法：把那条 CSS 整条去掉（模拟「忘了同步锁容器」这个真实回归）
#       ⇒ 期望 B2（overflow-y == hidden）必红
#       ⇒ 期望 B4（锁住后滚轮滚不动）必红
#       ⇒ 期望 C2/C3（解锁后恢复可滚）仍然绿（这条不该受影响）
#
# 用法：bash verify/verify_scroll_lock_revert.sh
# ============================================================
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CSS="$ROOT/app/ui/static/css/app.css"
PROBE="$ROOT/verify/probe_scroll_lock.py"
BACKUP="$(mktemp -t fnhub_scroll_lock_revert).css"

echo "=========================================="
echo "反向验证：抽屉滚动锁（v1.1.108）"
echo "=========================================="

cp "$CSS" "$BACKUP"
restore() {
  cp "$BACKUP" "$CSS"
  rm -f "$BACKUP"
  echo ""
  echo "已还原 app.css"
}
trap restore EXIT

# 找到那条规则并整条注释掉（只动这一条，不碰其它）
python3 - "$CSS" <<'PY'
import io, re, sys
p = sys.argv[1]
s = io.open(p, encoding='utf-8').read()
pat = re.compile(r'(html\.mon-scroll-lock\s+\.content-scroll\s*\{[^}]*\})', re.S)
m = pat.search(s)
if not m:
    print("!! 没找到 html.mon-scroll-lock .content-scroll 规则 —— 反向验证不成立")
    sys.exit(2)
s2 = s[:m.start()] + '/* REVERT-EXPERIMENT ' + m.group(1).replace('\n', '\n   ') + ' */' + s[m.end():]
io.open(p, 'w', encoding='utf-8').write(s2)
print("已注释掉：", m.group(1).replace('\n', ' '))
PY
if [ $? -ne 0 ]; then
  echo "❌ 反向验证不成立（规则没找到）"
  exit 2
fi

echo ""
echo "--- 跑探针（期望：B2 / B4 失败，C 组仍绿）---"
OUT="$(cd "$ROOT" && python3 "$PROBE" 2>&1)"
echo "$OUT" | grep -E "^\s+\[(PASS|FAIL)\]|通过 [0-9]+ 项|失败项|^  - " | sed 's/^/  /'

FAILCNT="$(echo "$OUT" | grep -cE "^\s+\[FAIL\]" || true)"
B2="$(echo "$OUT" | grep -cE "^\s+\[FAIL\] B2" || true)"
B4="$(echo "$OUT" | grep -cE "^\s+\[FAIL\] B4" || true)"

echo ""
echo "=========================================="
if [ "$B2" -ge 1 ] && [ "$B4" -ge 1 ] && [ "$FAILCNT" -ge 2 ]; then
  echo "✅ 反向验证成立：撤掉锁容器规则后，B2 与 B4 确实变红"
  echo "   （探针能抓住「忘了同步锁 .content-scroll」这个真实回归）"
  exit 0
else
  echo "❌ 反向验证失败：撤掉规则后没有如期变红（B2=$B2 B4=$B4 总失败=$FAILCNT）"
  echo "   ⇒ 探针是假绿，必须修断言"
  exit 1
fi
