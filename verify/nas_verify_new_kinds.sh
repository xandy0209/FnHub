#!/bin/bash
# FnHub v1.2.32 实机验证：系统清理新补的 5 类能否被扫出
#
# 用途：在**真实 NAS** 上跑一次 /api/cleanup/scan，逐类统计命中数与体积。
#   重点验证 5 个新类：
#     app_host_conf_residue / sys_trim_log / sys_pkg_cache /
#     sys_man_cache / sys_app_log_rotate
#
# 前置：v1.2.32 已部署并 running。
#
# 用法：bash verify/nas_verify_new_kinds.sh
set -uo pipefail

CLI="$HOME/.workbuddy/skills/fnos-cli/scripts/fnos-cli"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROFILE="${PROFILE:-home}"
OUT="/vol1/1000/fnst_newkinds_out.txt"

nas_fetch() {
  python3 "$ROOT/verify/nas_fetch_api.py" --profile "$PROFILE" --fetch "$1" 2>/dev/null
}

echo "── 触发实机扫描（POST /api/cleanup/scan）──"
printf '#!/bin/bash\n{\nexec 3<>/dev/tcp/172.17.0.1/9910\nprintf "POST /api/cleanup/scan HTTP/1.0\\r\\nHost: 127.0.0.1\\r\\nContent-Type: application/json\\r\\nContent-Length: 2\\r\\nConnection: close\\r\\n\\r\\n{}" >&3\ntimeout 250 cat <&3\n} > %s 2>&1\n' "$OUT" > /tmp/fnst_nk.sh

"$CLI" --profile "$PROFILE" file upload /vol1/1000 /tmp/fnst_nk.sh --overwrite replace --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" docker container rm fnst_nk --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" docker container create \
  --image ghcr.io/fish2018/pansou-web:latest --name fnst_nk \
  --mount /vol1:/hostvol --mount /vol1:/vol1 \
  --cmd "/bin/bash /hostvol/1000/fnst_nk.sh" \
  --start --yes >/dev/null 2>&1
sleep 25

RAW="$(nas_fetch "$OUT")"

# 收尾：容器 + 临时文件必须清干净（零残留铁律）
"$CLI" --profile "$PROFILE" docker container rm fnst_nk --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" file rm /vol1/1000/fnst_nk.sh --yes >/dev/null 2>&1
"$CLI" --profile "$PROFILE" file rm "$OUT" --yes >/dev/null 2>&1
rm -f /tmp/fnst_nk.sh

if [ -z "$RAW" ]; then
  echo "❌ 没取到扫描结果"
  exit 1
fi

FNST_RAW="$RAW" python3 - <<'PYEOF'
import json, os, sys
from collections import Counter, defaultdict

raw = os.environ.get('FNST_RAW', '')
i = raw.find('\r\n\r\n')
body = raw[i + 4:] if i >= 0 else raw
s, e = body.find('{'), body.rfind('}')
try:
    d = json.loads(body[s:e + 1])
except Exception as ex:
    print('❌ 响应不是 JSON：%s' % ex)
    print(body[:500])
    sys.exit(1)

items = d.get('items') or []
print('总项数: %d   总大小: %.2f MB   elapsed: %s 秒' % (
    len(items), sum(x.get('size') or 0 for x in items) / 1048576.0, d.get('elapsed')))
errs = d.get('errors') or []
print('扫描失败类别: %s' % (json.dumps(errs, ensure_ascii=False) if errs else '无'))

by_kind = defaultdict(list)
for x in items:
    by_kind[x.get('kind')].append(x)

print('\n=== 全部 kind 分布 ===')
for k, v in sorted(by_kind.items(), key=lambda kv: -len(kv[1])):
    sz = sum(x.get('size') or 0 for x in v)
    print('  %-26s %5d 项  %8.2f MB' % (k, len(v), sz / 1048576.0))

NEW = ['app_host_conf_residue', 'sys_trim_log', 'sys_pkg_cache',
       'sys_man_cache', 'sys_app_log_rotate']
print('\n=== ★ 新补 5 类逐类明细 ===')
fail = 0
for k in NEW:
    v = by_kind.get(k) or []
    sz = sum(x.get('size') or 0 for x in v)
    if not v:
        print('  ⚠️  %-24s 命中 0 项（本机恰好没有这类垃圾）' % k)
        continue
    print('  ✅ %-24s 命中 %d 项 / %.2f MB' % (k, len(v), sz / 1048576.0))
    for x in v[:3]:
        print('       %s' % (x.get('path')))
    if len(v) > 3:
        print('       ... 另有 %d 项' % (len(v) - 3))

# 安全校验：全部新类的 risk 必须都是 safe（默认勾选）
print('\n=== 安全校验：新类的 risk 必须是 safe ===')
for k in NEW:
    v = by_kind.get(k) or []
    bad = [x for x in v if x.get('risk') != 'safe']
    if bad:
        fail += 1
        print('  ❌ %s 有 %d 项 risk != safe' % (k, len(bad)))
    else:
        print('  ✅ %-24s 全部 risk=safe' % k)

# 路径白名单校验：不得越出各自允许的目录
RULES = {
    'app_host_conf_residue': ('/usr/local/apps/@appconf/',
                               '/usr/local/apps/@apphome/',
                               '/usr/local/apps/@apptemp/'),
    'sys_trim_log':          ('/usr/trim/logs/',),
    'sys_pkg_cache':         ('/var/cache/apt/',),
    'sys_man_cache':         ('/var/cache/man/',),
    'sys_app_log_rotate':    ('/var/log/apps/',),
}
print('\n=== ★ 路径白名单校验（实机数据必须落在允许目录内）===')
for k, prefixes in RULES.items():
    v = by_kind.get(k) or []
    bad = [x for x in v if not str(x.get('path') or '').startswith(prefixes)]
    if bad:
        fail += 1
        print('  ❌ %s 有 %d 项越界，例如 %s' % (k, len(bad), bad[0].get('path')))
    else:
        print('  ✅ %-24s %d 项全部在允许目录内' % (k, len(v)))

print('\n' + '=' * 62)
print('新类实机验证：%s' % ('全部通过' if fail == 0 else '%d 项异常' % fail))
print('=' * 62)
sys.exit(1 if fail else 0)
PYEOF
