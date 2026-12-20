#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.1.84 验证：超阈值告警引擎 + 通知推送配置

老板需求：
  「对于超阈值的生成告警消息，提供通过飞牛的通知消息Webhook进行推送的能力，
    同时提供通知消息的选择配置。」

本脚本验证：
  A. 告警判定口径与前端一致（>= crit 判严重、>= warn 判留意）
  B. 判定只看**数值本身**（0 是合法值、缺数据不当成正常）
  C. 缺数据的指标不产生告警（不静默漏报也不误报）
  D. 容量 / 温度取**最大值**不取平均（与 overview.js 口径一致）
  E. 通知配置：默认关闭、逐项校验、非法值被拒
  F. 选择配置：指标 / 级别 / 通道 三类可选项都能独立开关
  G. 去抖：边沿触发 + 静默期 + 等级升级立即发（不刷屏）
  H. 消息格式兼容飞书 / 钉钉 / 企业微信机器人
  I. 阈值键**真实存在**于 monitor_thresholds.SPEC（拼错 ⇒ 永不触发）
  J. 服务端接口齐备（GET/POST/test/status）
  K. 采集器已启动告警线程
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, 'app', 'ui')
sys.path.insert(0, UI)

PASS = 0
FAIL = 0

def check(label, ok, extra=''):
    global PASS, FAIL
    if ok:
        PASS += 1
        print('  ✓ %s' % label)
    else:
        FAIL += 1
        print('  ✗ %s%s' % (label, ('  → %s' % extra) if extra else ''))

def section(title):
    print('\n--- %s ---' % title)

def _strip_comments(src):
    """剥掉注释，只留真实代码。

    ⚠️ 断言源码时**必须**先剥注释 —— 解释性注释里会引用原代码字符串，
       直接 grep 会误判（比如注释里写了 `_mc.alert_status()`，
       断言「不该出现这个调用」就会假红）。
    """
    import re
    src = re.sub(r'/\*.*?\*/', ' ', src, flags=re.S)
    out = []
    for line in src.splitlines():
        s = line.strip()
        if s.startswith('#'):
            continue
        # 去掉行尾注释（注意不要误伤字符串里的 #）
        if ' #' in line:
            head, _, tail = line.partition(' #')
            if '"' not in tail and "'" not in tail:
                line = head
        out.append(line)
    return '\n'.join(out)

TMP = tempfile.mkdtemp(prefix='fnhub_alerts_')
os.environ['FNHUB_DATA_DIR'] = TMP

import monitor_alerts as ma       # noqa: E402
import monitor_thresholds as mt   # noqa: E402

print('=' * 70)
print('v1.1.84 验证：超阈值告警引擎 + 通知推送配置')
print('=' * 70)

# ---------------------------------------------------------------------------
section('A. 告警判定口径（与前端 overview.js 一致）')
# ---------------------------------------------------------------------------
CPU_OVER = {
    'cpu': {'percent': 87},
    'mem': {'percent': 10},
}
alerts = ma.evaluate(CPU_OVER)
check('CPU 87% 触发告警', len(alerts) == 1, str(alerts))
if alerts:
    a = alerts[0]
    check('级别 = warn（85 ≤ 87 < 95）', a['level'] == 'warn', a.get('level'))
    check('指标 = cpu', a['metric'] == 'cpu', a.get('metric'))
    check('记录了触发门限 85', a.get('threshold') == 85, str(a.get('threshold')))
    check('文本含数值与门限', '87' in a['text'] and '85' in a['text'], a.get('text'))

alerts = ma.evaluate({'cpu': {'percent': 96}})
check('CPU 96% 判 crit', len(alerts) == 1 and alerts[0]['level'] == 'crit',
      str(alerts))

alerts = ma.evaluate({'cpu': {'percent': 84}})
check('CPU 84% 不告警（未达 85）', len(alerts) == 0, str(alerts))

# 边界：正好等于门限应告警（>= 语义，与前端一致）
alerts = ma.evaluate({'cpu': {'percent': 85}})
check('CPU 恰好 85% 告警（>= 边界）', len(alerts) == 1, str(alerts))
alerts = ma.evaluate({'cpu': {'percent': 95}})
check('CPU 恰好 95% 判 crit（>= 边界）',
      len(alerts) == 1 and alerts[0]['level'] == 'crit', str(alerts))

# ---------------------------------------------------------------------------
section('B. 判定只看数值本身（0 是合法值）')
# ---------------------------------------------------------------------------
alerts = ma.evaluate({'cpu': {'percent': 0}})
check('CPU 0% 不告警（0 是合法值，不是缺数据）', len(alerts) == 0, str(alerts))

alerts = ma.evaluate({'cpu': {'percent': None}})
check('CPU 无数据不告警', len(alerts) == 0, str(alerts))

alerts = ma.evaluate({'cpu': {'percent': '-'}})
check('CPU 值为「-」不告警', len(alerts) == 0, str(alerts))

alerts = ma.evaluate({'cpu': {'percent': float('inf')}})
check('CPU 值为 inf 不告警（不能当成超限）', len(alerts) == 0, str(alerts))

alerts = ma.evaluate({'cpu': {}})
check('cpu 缺 percent 不告警', len(alerts) == 0, str(alerts))

# ---------------------------------------------------------------------------
section('C. 各指标独立判定')
# ---------------------------------------------------------------------------
alerts = ma.evaluate({'mem': {'percent': 86}})
check('内存超限独立触发', len(alerts) == 1 and alerts[0]['metric'] == 'mem',
      str(alerts))

alerts = ma.evaluate({'temp': {'temps': [{'name': 'CPU', 'value': 61}]}})
check('温度超限触发', len(alerts) == 1 and alerts[0]['metric'] == 'temp',
      str(alerts))

alerts = ma.evaluate({'temp': {'temps': [{'name': 'CPU', 'value': 61}],
                               'disks': [{'name': 'sda', 'value': 51}]}})
check('温度与硬盘温度分别触发',
      len(alerts) == 2
      and set(x['metric'] for x in alerts) == {'temp', 'diskTemp'},
      str(alerts))

# ---------------------------------------------------------------------------
section('D. 容量 / 温度取最大值不取平均')
# ---------------------------------------------------------------------------
alerts = ma.evaluate({'storage': {
    'disks': [{'name': 'sda', 'percent': 30}, {'name': 'sdb', 'percent': 92}]}})
check('两块盘取最高的 92% 告警（不是平均 61%）',
      len(alerts) == 1 and alerts[0]['value'] == 92.0, str(alerts))
if alerts:
    check('告警文本里带出是哪块盘', 'sdb' in alerts[0]['text'],
          alerts[0]['text'])

alerts = ma.evaluate({'temp': {'temps': [
    {'name': 'CPU', 'value': 45}, {'name': '主板', 'value': 70}]}})
check('多个温度测点取最高的 70℃',
      len(alerts) == 1 and alerts[0]['value'] == 70.0, str(alerts))

# ---------------------------------------------------------------------------
section('E. 通知配置的读写与校验')
# ---------------------------------------------------------------------------
cfg = ma.load_config()
check('默认**不启用**推送（不能一上来就往外发消息）',
      cfg['enabled'] is False, str(cfg['enabled']))
check('默认指标全开（用户填地址就能用）',
      all(cfg['metrics'][m['key']] for m in ma.METRICS), str(cfg['metrics']))
check('默认级别含 warn 与 crit',
      set(cfg['levels']) == {'warn', 'crit'}, str(cfg['levels']))

ok, msg = ma.save_config({'enabled': True, 'webhook_url': 'https://example.com/hook'})
check('保存合法配置成功', ok is True, msg)
cfg = ma.load_config()
check('enabled 已保存', cfg['enabled'] is True)
check('webhook_url 已保存', cfg['webhook_url'] == 'https://example.com/hook')

ok, msg = ma.save_config({'webhook_url': 'ftp://bad'})
check('非 http/https 地址被拒', ok is False, msg)

ok, msg = ma.save_config({'enabled': True, 'webhook_url': ''})
check('启用但没地址被拒（不能假装生效）', ok is False, msg)

ok, msg = ma.save_config({'enabled': True, 'webhook_url': 'https://x.com/h',
                           'channels': []})
check('启用但没通道被拒', ok is False, msg)

ok, msg = ma.save_config({'enabled': True, 'webhook_url': 'https://x.com/h',
                           'levels': []})
check('启用但没级别被拒', ok is False, msg)

ok, msg = ma.save_config({'enabled': True, 'webhook_url': 'https://x.com/h',
                           'metrics': {m['key']: False for m in ma.METRICS}})
check('启用但没指标被拒', ok is False, msg)

ok, msg = ma.save_config({'cooldown': -1})
check('负静默期被拒', ok is False, msg)

ok, msg = ma.save_config({'cooldown': 999999})
check('超范围静默期被拒', ok is False, msg)

ok, msg = ma.save_config({'metrics': 'not-a-dict'})
check('指标非对象被拒', ok is False, msg)

# 未提交的键保持原值（部分提交语义）
ma.save_config({'webhook_url': 'https://keep.example.com/h', 'enabled': True})
ma.save_config({'cooldown': 120})
cfg = ma.load_config()
check('部分提交时 webhook_url 保持不变',
      cfg['webhook_url'] == 'https://keep.example.com/h', cfg['webhook_url'])
check('部分提交时 cooldown 已更新', cfg['cooldown'] == 120, str(cfg['cooldown']))

# 损坏文件 → 回落默认，不抛异常
with open(os.path.join(TMP, 'monitor_alerts.json'), 'w', encoding='utf-8') as f:
    f.write('{ 这不是合法 JSON')
try:
    cfg = ma.load_config()
    check('配置文件损坏时回落默认值不抛异常', cfg is not None)
    check('损坏时 enabled = False', cfg['enabled'] is False)
except Exception as e:
    check('配置文件损坏时回落默认值不抛异常', False, str(e))

# ---------------------------------------------------------------------------
section('F. 选择配置：指标 / 级别 / 通道 可独立开关')
# ---------------------------------------------------------------------------
ma.reset_config()
ma.save_config({'enabled': True, 'webhook_url': 'https://x.com/h',
                'metrics': {'cpu': True, 'mem': False, 'cap': False,
                            'temp': True, 'diskTemp': False,
                            'diskHealth': False}})
cfg = ma.load_config()
check('只勾选的指标为 true', cfg['metrics']['cpu'] is True
      and cfg['metrics']['mem'] is False, str(cfg['metrics']))

ma.save_config({'levels': ['crit']})
cfg = ma.load_config()
check('只勾 crit 级别', cfg['levels'] == ['crit'], str(cfg['levels']))

ma.save_config({'channels': ['fnos']})
cfg = ma.load_config()
check('只勾 fnos 通道', cfg['channels'] == ['fnos'], str(cfg['channels']))

ma.save_config({'channels': ['webhook', 'fnos']})
cfg = ma.load_config()
check('两个通道都能选', set(cfg['channels']) == {'webhook', 'fnos'},
      str(cfg['channels']))

# 非法通道被丢弃
ma.save_config({'channels': ['webhook', 'bogus']})
cfg = ma.load_config()
check('非法通道被丢弃', cfg['channels'] == ['webhook'], str(cfg['channels']))

d = ma.describe()
check('describe 返回指标清单', len(d['metrics']) == len(ma.METRICS))
check('describe 返回级别清单',
      [x['key'] for x in d['levels']] == ['warn', 'crit'],
      str(d['levels']))
check('describe 返回通道清单', len(d['channels']) == 2)

# ---------------------------------------------------------------------------
section('G. 去抖：边沿触发 + 静默期 + 等级升级立即发')
# ---------------------------------------------------------------------------
st = ma.AlertState(persist=False)
now = 1000.0
check('首次超限 → 发', st.should_send('cpu', 'warn', now, 300) is True)
check('同级别重复（静默期内）→ 不发',
      st.should_send('cpu', 'warn', now + 10, 300) is False)
check('静默期过后再超限 → 发',
      st.should_send('cpu', 'warn', now + 301, 300) is True)

st2 = ma.AlertState(persist=False)
st2.should_send('cpu', 'warn', 1000.0, 300)
check('等级升级 warn → crit 立即发（不受静默期限制）',
      st2.should_send('cpu', 'crit', 1001.0, 300) is True)

st3 = ma.AlertState(persist=False)
st3.should_send('cpu', 'warn', 1000.0, 300)
st3.update_normal('cpu')
# ★ v1.1.99：回落**不解除**静默期 —— 老板原话「这类告警应该在明日如果还在再推送」
check('回到正常后仍在静默期 → 不再推送',
      st3.should_send('cpu', 'warn', 1001.0, 300) is False)
check('回到正常后但已过静默期 → 重新推送',
      st3.should_send('cpu', 'warn', 1001.0 + 300, 300) is True)

st4 = ma.AlertState(persist=False)
st4.should_send('cpu', 'warn', 1000.0, 300)
st4.mark_level('cpu', 'warn')
check('mark_level 不触发推送（未启用时不刷旧告警）',
      st4.should_send('cpu', 'warn', 1001.0, 300) is False)

# ---------------------------------------------------------------------------
section('G2. 阈值抖动不刷屏（v1.1.98 修正：降级不该重置告警状态）')
# 老板 2026-11-29 反馈：「静默期设了 86400 秒（24 小时），为什么还在推送？」
# 实机截图：15:30:41 严重 → 15:31:27 留意 → 15:32:27 严重 → 15:34:13 留意
#          → 15:34:58 留意，**5 条推送、间隔仅 46 秒**。
# 根因：老实现 `self._level[key] = level` 无条件覆盖 ⇒ 降级也改写状态 ⇒
#      下次升回 crit 被判成「等级升级」⇒ 立即推送 ⇒ 静默期被完全绕开。
CD = 86400

# --- 场景①：老板截图的抖动序列 ⇒ 只应推 1 次 ---
stj = ma.AlertState(persist=False)
tj = 1000.0
seq = [('crit', 96.3), ('warn', 91.9), ('crit', 95.4),
       ('warn', 89.9), ('warn', 86.8)]
sends = []
for lvl, _v in seq:
    tj += 46
    sends.append(stj.should_send('cpu', lvl, tj, CD))
check('★ 抖动序列（crit→warn→crit→warn→warn）只推送 1 次',
      sum(1 for x in sends if x) == 1, sends)
check('★ 抖动序列第一次仍推送（边沿触发不丢）',
      sends[0] is True, sends)

# --- 场景②：真·持续恶化（warn→crit）⇒ 仍推 2 次，设计意图不变 ---
stu = ma.AlertState(persist=False)
r1 = stu.should_send('cpu', 'warn', 1000.0, CD)
r2 = stu.should_send('cpu', 'crit', 1001.0, CD)
r3 = stu.should_send('cpu', 'warn', 1002.0, CD)
r4 = stu.should_send('cpu', 'crit', 1003.0, CD)
check('★ 真·持续恶化：边沿 + 升级 = 推送 2 次',
      r1 is True and r2 is True and r3 is False and r4 is False,
      [r1, r2, r3, r4])

# --- 场景③：持续同一级别 ⇒ 只推 1 次 ---
for lvl in ('warn', 'crit'):
    sts = ma.AlertState(persist=False)
    got = [sts.should_send('cpu', lvl, 1000.0 + i, CD) for i in range(5)]
    check('★ 持续 %s 5 次只推送 1 次' % lvl,
          sum(1 for x in got if x) == 1, got)

# --- 场景④：降级后 _level 不被改写（内部状态断言）---
stl = ma.AlertState(persist=False)
stl.should_send('cpu', 'crit', 1000.0, CD)
stl.should_send('cpu', 'warn', 1001.0, CD)   # 降级
snap = stl.snapshot()
check('★ 降级后 _level 仍记为 crit（只升不降）',
      snap['levels'].get('cpu|') == 'crit', snap['levels'])

# --- 场景⑤：回到正常后重新触发 ---
# ★ v1.1.99：语义已变更 —— 回落**不解除**静默期。
#   老板原话：「同类型的告警应该按配置的静默时间范围不再推送，
#              目前配置的是24小时，那这类告警应该在明日如果还在再推送」
#   ⇒ 回落后 24 小时内一律不再推；过静默期后才重新提醒。
stn = ma.AlertState(persist=False)
stn.should_send('cpu', 'crit', 1000.0, CD)
stn.update_normal('cpu')
check('★ 回到正常后仍在静默期 → 不再推送',
      stn.should_send('cpu', 'crit', 1001.0, CD) is False)
check('★ 回到正常后过了静默期 → 重新推送',
      stn.should_send('cpu', 'crit', 1001.0 + CD, CD) is True)

# --- 场景⑥：静默期用小值时同样生效（抖动用 60 秒静默期）---
stq = ma.AlertState(persist=False)
got = []
for i, lvl in enumerate(['crit', 'warn', 'crit', 'warn', 'crit']):
    got.append(stq.should_send('cpu', lvl, 2000.0 + i * 5, 60))
check('★ 60 秒静默期下抖动序列也只推 1 次',
      sum(1 for x in got if x) == 1, got)

# --- 场景⑦：不同指标之间互不影响 ---
stm = ma.AlertState(persist=False)
a = stm.should_send('cpu', 'crit', 1000.0, CD)
b = stm.should_send('mem', 'crit', 1000.0, CD)
check('★ 不同指标独立触发（不互相抑制）',
      a is True and b is True, [a, b])

# --- 场景⑧：完整采集循环复现（老板实机形态）---
#   ⚠️ 这一段是**端到端**模拟 monitor_collect 的采集循环：
#      evaluate → 过滤 → update_normal 回落清理 → should_send。
#      目的：验证「跌回正常再冲高」会被当成**新的一次告警**重新提醒，
#      这是合理语义（不是绕过静默期），但必须与前端文案一致。
def _simulate(values, cooldown=CD):
    """返回推送列表 [(t, value, level)]。"""
    st = ma.AlertState(persist=False)
    pushed = []
    t = 1000.0
    for v in values:
        t += 46
        if v is None:
            alerts = []
        else:
            lv = "crit" if v >= 95 else ("warn" if v >= 85 else None)
            alerts = ([{"metric": "cpu", "level": lv, "subkey": ""}] if lv else [])
        active = set("%s|%s" % (a["metric"], a["subkey"]) for a in alerts)
        for key in list(st.active_metrics()):
            if key not in active:
                st.update_normal(key.split("|", 1)[0],
                                 key.split("|", 1)[1] if "|" in key else "")
        for a in alerts:
            if st.should_send(a["metric"], a["level"], t, cooldown, a["subkey"]):
                pushed.append((t, v, a["level"]))
    return pushed

# ⑧-1 老板截图的真实序列 ⇒ 只推 1 次
_p1 = _simulate([96.3, 91.9, 95.4, 89.9, 86.8])
check('★ 实机序列（5 条抖动）端到端只推 1 次',
      len(_p1) == 1, _p1)

# ⑧-2 持续抖动 10 分钟 ⇒ 只推 1 次
_p2 = _simulate([96, 90, 97, 88, 99, 86, 95, 89, 97, 85, 93, 87])
check('★ 持续抖动 12 轮端到端只推 1 次',
      len(_p2) == 1, _p2)

# ⑧-3 持续同一级别超限 30 轮 ⇒ 只推 1 次
_p3 = _simulate([96.3] + [90.0] * 30)
check('★ 持续超限 30 轮端到端只推 1 次',
      len(_p3) == 1, _p3)

# ⑧-4 跌回正常（84 < 85）再冲高 ⇒ 仍在静默期内，不重复提醒
#      ★ v1.1.99 语义变更：回落**不解除**静默期。
#        老板原话：「这类告警应该在明日如果还在再推送」
#        ⇒ 24 小时内不再推；过静默期后才重新提醒。
#        （v1.1.98 的旧语义是「回落 ⇒ 立刻重推」，那正是老板抱怨的刷屏来源）
_p4 = _simulate([96.3, 91.9, 84.0, 96.5, 91.0])
check('★ 跌回正常再冲高 → 静默期内不重复提醒',
      len(_p4) == 1, _p4)

# ⑧-5 抖动期间 _level 不被清空（仍记住 crit）
_st5 = ma.AlertState(persist=False)
_st5.should_send('cpu', 'crit', 1000.0, CD)
_st5.should_send('cpu', 'warn', 1001.0, CD)
check('★ 抖动期间 _level 不被清空（仍记住 crit）',
      _st5.snapshot()['levels'].get('cpu|') == 'crit',
      _st5.snapshot()['levels'])

# ---------------------------------------------------------------------------
section('I. v1.1.99：静默期不再被绕过（老板实机连推 3 条的根因）')
# ---------------------------------------------------------------------------
# 老板实机截图（2026-11-29 16:35~16:36）：静默期设 86400 秒，
# 却在 31 秒内连推三条**同为「留意」**的处理器告警：
#     16:35:42 留意 92.7%
#     16:36:13 留意 92.2%
#     16:36:43 留意 87.9%
#
# 实机取证（/api/monitor/alerts/status）拿到运行时状态：
#     sent:   cpu||warn=16:36:43   cpu||crit=16:41:14
#     levels: cpu|=crit
# ⇒ 16:35:42 / 16:36:13 两条的 sent 记录**消失了**
# ⇒ 中途执行过 update_normal("cpu")，冷却记录被清掉。
#
# 三个根因分别由 I-1 / I-2 / I-3 锁住。

# --- I-1：update_normal 不再删除冷却记录（两种情况都不删） ---
_st1 = ma.AlertState(persist=False)
_st1.should_send('cap', 'warn', 1000.0, CD)
_st1.update_normal('cap', '', confirmed=False)      # 数据缺失
check('★ 数据缺失（confirmed=False）时 _sent 保留（冷却期不被清）',
      'cap||warn' in _st1.snapshot()['sent'], _st1.snapshot()['sent'])
_st1.update_normal('cap', '', confirmed=True)       # 确认回落
check('★ 确认回落（confirmed=True）时 _sent 也保留（回落不等于可以立刻再推）',
      'cap||warn' in _st1.snapshot()['sent'], _st1.snapshot()['sent'])
check('★ 确认回落后 _level 被清（算新告警周期）',
      _st1.snapshot()['levels'].get('cap|', '') == '',
      _st1.snapshot()['levels'])

# --- I-2：边沿触发分支不能再无条件发 ---
#   即使 _level 被清空（任何原因），只要推过且还在冷却期内 ⇒ 不发。
_st2 = ma.AlertState(persist=False)
_st2.should_send('cpu', 'warn', 1000.0, CD)
_st2.update_normal('cpu', '', confirmed=True)      # 清空 _level
check('★ _level 被清空后仍在冷却期 ⇒ 不再立即推送',
      _st2.should_send('cpu', 'warn', 1031.0, CD) is False)
check('★ _level 被清空但已过冷却期 ⇒ 允许再次推送',
      _st2.should_send('cpu', 'warn', 1000.0 + CD + 1, CD) is True)

# --- I-3：端到端复现「采集抖动 + 持续超限」⇒ 不得反复推送 ---
def _simulate_flap(values, cooldown=CD, flap_rounds=()):
    """模拟采集循环：某些轮次指标「没采到数」（从告警列表消失）。

    ⚠️ 与 v1.1.98 的 _simulate 区别：本版会区分「回落」与「缺数据」，
       缺数据时传 confirmed=False ⇒ 静默期记录保留。
    """
    st = ma.AlertState(persist=False)
    pushed = []
    t = 1000.0
    for i, v in enumerate(values):
        t += 46
        if v is None:
            alerts, measured = [], set()
        else:
            lv = "crit" if v >= 95 else ("warn" if v >= 85 else None)
            alerts = ([{"metric": "cpu", "level": lv, "subkey": ""}] if lv else [])
            measured = {"cpu"} if lv else {"cpu"}
        active = set("%s|%s" % (a["metric"], a["subkey"]) for a in alerts)
        for key in list(st.active_metrics()):
            if key not in active:
                st.update_normal(key.split("|", 1)[0],
                                 key.split("|", 1)[1] if "|" in key else "",
                                 confirmed=(key in measured))
        for a in alerts:
            if st.should_send(a["metric"], a["level"], t, cooldown, a["subkey"]):
                pushed.append((t, v, a["level"]))
    return pushed

# 老板实机形态：cpu 持续超限，但中间有采集抖动（值缺失）
_p1 = _simulate_flap([92.7, 92.2, None, 87.9, None, 91.0, None, 88.5])
check('★ 采集抖动 + 持续超限 ⇒ 端到端只推 1 次',
      len(_p1) == 1, _p1)

# 持续超限 30 轮，中间随机缺数据 ⇒ 只推 1 次
_p2 = _simulate_flap([None if i % 3 == 0 else 90.0 for i in range(30)])
check('★ 持续超限 30 轮（1/3 轮缺数据）⇒ 只推 1 次',
      len(_p2) == 1, _p2)

# --- I-4：真实回落（确认）后仍受静默期约束（老板原话：「明日如果还在再推送」）---
#      ⚠️ v1.1.98 的旧语义是「回落 ⇒ 立刻重推」，但那正是老板抱怨的刷屏来源。
#         v1.1.99 起：**回落不解除静默期** —— 24 小时内一律不再推，
#         只有「等级升级 warn→crit」才立即推（更严重了必须让用户知道）。
_p3 = _simulate_flap([96.3, 91.9, 84.0, 96.5, 91.0])
check('★ 确认回落再冲高 ⇒ 静默期内不再推（明日还在才推）',
      len(_p3) == 1, _p3)
# 过了静默期后再冲高 ⇒ 才重新提醒
_p3b = _simulate_flap([96.3, 91.9, 84.0, 96.5], cooldown=100)
check('★ 过静默期后（回落过）再冲高 ⇒ 重新提醒',
      len(_p3b) == 2, _p3b)

# --- I-5：mark_level 也必须「只升不降」---
_st5b = ma.AlertState(persist=False)
_st5b.mark_level('cpu', 'crit')
_st5b.mark_level('cpu', 'warn')
check('★ mark_level 只升不降（降级不覆盖 _level）',
      _st5b.snapshot()['levels'].get('cpu|') == 'crit',
      _st5b.snapshot()['levels'])

# --- I-6：去抖状态持久化（服务重启后静默期继续有效）---
import tempfile

def _safe_rmtree(path, ignore_errors=True):
    """删沙箱目录；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时目录）。
    """
    try:
        shutil.rmtree(path, ignore_errors=ignore_errors)
    except BaseException:
        pass

_tmpdir = tempfile.mkdtemp(prefix='fnhub_alert_state_')
_orig_dir = ma._data_dir
try:
    ma._data_dir = lambda: _tmpdir
    # ★ 这一段**必须**用真实持久化（persist=True）——
    #   它验证的就是「服务重启后静默期继续有效」这个核心行为。
    _st6 = ma.AlertState(persist=True)
    _st6.should_send('cpu', 'warn', 1000.0, CD)
    check('★ 推送后写出了去抖状态文件',
          os.path.isfile(os.path.join(_tmpdir, 'alert_state.json')),
          os.listdir(_tmpdir))
    # 新实例（模拟服务重启）⇒ 应恢复上次的推送记录
    _st6b = ma.AlertState(persist=True)
    check('★ 重启后恢复了上次推送记录（静默期跨重启有效）',
          'cpu||warn' in _st6b.snapshot()['sent'],
          _st6b.snapshot()['sent'])
    check('★ 重启后仍在冷却期内 ⇒ 不重复推送',
          _st6b.should_send('cpu', 'warn', 1031.0, CD) is False)
    check('★ 重启后已过冷却期 ⇒ 允许再次推送',
          _st6b.should_send('cpu', 'warn', 1000.0 + CD + 1, CD) is True)
finally:
    ma._data_dir = _orig_dir
    try:
        import shutil
        _safe_rmtree(_tmpdir, ignore_errors=True)
    except Exception:
        pass

# --- I-7：evaluate_with_status 能区分「有数据但正常」与「没数据」---
_alerts, _measured = ma.evaluate_with_status({"cpu": {"percent": 50.0}})
check('★ evaluate_with_status：cpu 有数据但正常 ⇒ measured 含 cpu',
      'cpu' in _measured, _measured)
check('★ evaluate_with_status：正常时无告警',
      not any(a.get('metric') == 'cpu' for a in _alerts), _alerts)
_alerts2, _measured2 = ma.evaluate_with_status({"cpu": {"available": False}})
check('★ evaluate_with_status：cpu 无数据 ⇒ measured 不含 cpu',
      'cpu' not in _measured2, _measured2)

# ---------------------------------------------------------------------------
section('H. 消息格式兼容飞书 / 钉钉 / 企业微信')
# ---------------------------------------------------------------------------
payload = ma.build_message([{
    'metric': 'cpu', 'label': '处理器使用率', 'level': 'warn',
    'value': 87.0, 'unit': '%', 'threshold': 85,
    'text': '处理器使用率 87.0%，已达留意门限 85%',
}], hostname='MyNAS')
check('msgtype = text', payload.get('msgtype') == 'text', str(payload.get('msgtype')))
check('有 text.content 字段',
      isinstance(payload.get('text', {}).get('content'), str)
      and payload['text']['content'], str(payload.get('text')))
content = payload['text']['content']
check('内容含主机名', 'MyNAS' in content, content[:80])
check('内容含告警文本', '87.0' in content, content[:80])
check('内容含级别标记', '留意' in content, content[:80])
check('消息可被 JSON 序列化', isinstance(json.dumps(payload, ensure_ascii=False), str))
check('空告警不生成消息', ma.build_message([]) is None)

# ---------------------------------------------------------------------------
section('I. 阈值键真实存在于 monitor_thresholds.SPEC')
# ---------------------------------------------------------------------------
spec_keys = set(mt.SPEC.keys())
for m in ma.METRICS:
    for k in (m.get('warn_key'), m.get('crit_key')):
        if k:
            check('%s 的门限键 %s 存在于 SPEC' % (m['key'], k), k in spec_keys)

# ---------------------------------------------------------------------------
section('J. 服务端接口齐备')
# ---------------------------------------------------------------------------
srv = open(os.path.join(UI, 'fnhub_server.py'), encoding='utf-8').read()
for p in ('/api/monitor/alerts', '/api/monitor/alerts/test',
          '/api/monitor/alerts/status'):
    check('路由含 %s' % p, 'p == "%s"' % p in srv)
for h in ('_handle_alerts_get', '_handle_alerts_save', '_handle_alerts_test',
          '_handle_alerts_status'):
    check('有 handler %s' % h, ('def %s(' % h) in srv)

cgi = open(os.path.join(UI, 'index.cgi'), encoding='utf-8').read()
check('index.cgi 放行了告警接口', '/api/monitor/alerts' in cgi)

# ⚠️ v1.1.84 实测踩坑：`_mc` 是**模块** monitor_collect，`_MONITOR` 才是
#    MonitorCollector 实例。实例方法写成 `_mc.alert_status()` ⇒
#    运行期报 "module 'monitor_collect' has no attribute 'alert_status'"。
#    「路由存在 + handler 存在」这种源码断言**抓不到**这种错，
#    必须断言**调用对象**是谁。
check('告警状态调用的是实例 _MONITOR 而非模块 _mc',
      '_MONITOR.alert_status()' in srv)
# ⚠️ 别用 `'x' not in src` 做这种断言 —— 注释里写了同样的字符串就会误判。
#    正解：剥掉注释后只查**真实代码行**。
_code = _strip_comments(srv)
check('未把实例方法错写成模块级调用',
      '_mc.alert_status()' not in _code,
      [l.strip() for l in _code.splitlines() if '_mc.alert_status' in l][:3])

# 端到端：真的起一个采集器实例，确认 alert_status 可调用
try:
    import importlib
    _m = importlib.import_module('monitor_collect')
    _inst = _m.MonitorCollector(interval=3)
    _st = _inst.alert_status()
    check('MonitorCollector 实例能调 alert_status()', isinstance(_st, dict), str(_st)[:120])
    check('alert_status 返回含告警状态字段', 'state' in _st, str(list(_st.keys())))
except Exception as e:
    check('MonitorCollector 实例能调 alert_status()', False, repr(e))

# ⚠️ v1.1.85：测试推送读的是**已保存**的配置（后端不接受请求体里的地址）。
#    若前端不先保存，用户「填了地址就点测试」会拿到「请先配置 Webhook 地址」。
#    ⇒ 前端必须先 POST /monitor/alerts 再 POST /monitor/alerts/test。
_tui = open(os.path.join(UI, 'static/js/thresholds-ui.js'), encoding='utf-8').read()
_test_blk = _strip_comments(_tui)
_i_save = _test_blk.find("'monitor/alerts', {")
_i_test = _test_blk.find("'monitor/alerts/test'")
check('测试推送前先保存当前表单配置',
      _i_save >= 0 and _i_test >= 0 and _i_save < _i_test,
      "save@%s test@%s" % (_i_save, _i_test))
check('测试推送复用了 collectAlerts()（不重复造配置）',
      'collectAlerts()' in _test_blk[_i_test - 800:_i_test] if _i_test > 0 else False)
check('保存失败时不再继续发测试消息',
      'throw new Error' in _test_blk[_i_test - 800:_i_test + 600] if _i_test > 0 else False)

# ---------------------------------------------------------------------------
section('K. 采集器启动了告警线程')
# ---------------------------------------------------------------------------
mc = open(os.path.join(UI, 'monitor_collect.py'), encoding='utf-8').read()
check('采集器有 _alert_loop', 'def _alert_loop(' in mc)
check('采集器启动告警线程', '_start_alerts()' in mc)
check('告警线程是独立线程', 'threading.Thread(target=self._alert_loop' in mc)
check('有 ALERT_INTERVAL 常量', 'ALERT_INTERVAL' in mc)
# ⚠️ 别写死版本号（`/version\s+= 1\.1\.59/` = 永久负债，每次升版必红，
#    还容易被当「既有失败」忽略好几轮）⇒ 改成「格式合法」+「各处彼此一致」。
_mv = re.search(r'COLLECT_VERSION\s*=\s*"([^"]+)"', mc)
check('COLLECT_VERSION 存在且格式合法',
      _mv is not None and re.match(r'^\d+\.\d+\.\d+$', _mv.group(1)),
      _mv.group(1) if _mv else '未找到')

# 5 处版本号彼此一致（manifest / index.cgi / app.js / monitor_collect / index.html）
def _pick(pat, text):
    m = re.search(pat, text)
    return m.group(1) if m else None

_v_manifest = _pick(r'(?m)^version\s*=\s*(\S+)', open(os.path.join(ROOT, 'manifest'), encoding='utf-8').read())
_v_cgi = _pick(r'APP_VERSION\s*=\s*"([^"]+)"', open(os.path.join(UI, 'index.cgi'), encoding='utf-8').read())
_v_js = _pick(r"APP_VERSION\s*=\s*'([^']+)'", open(os.path.join(UI, 'static/js/app.js'), encoding='utf-8').read())
_v_html = _pick(r'id="verPill"[^>]*>v([0-9.]+)<', open(os.path.join(UI, 'index.html'), encoding='utf-8').read())
_v_collect = _mv.group(1) if _mv else None
_versions = {'manifest': _v_manifest, 'index.cgi': _v_cgi, 'app.js': _v_js,
             'monitor_collect': _v_collect, 'index.html': _v_html}
check('5 处版本号彼此一致',
      len(set(_versions.values())) == 1 and None not in _versions.values(),
      str(_versions))

# ---------------------------------------------------------------------------
section('L. 语法检查')
# ---------------------------------------------------------------------------
for name in ('monitor_alerts.py', 'fnos_notify.py', 'monitor_collect.py',
             'fnhub_server.py'):
    r = subprocess.run([sys.executable, '-m', 'py_compile',
                        os.path.join(UI, name)], capture_output=True, text=True)
    check('%s 语法正确' % name, r.returncode == 0, r.stderr[:200])

r = subprocess.run(['bash', '-n', os.path.join(UI, 'index.cgi')],
                   capture_output=True, text=True)
check('index.cgi 语法正确', r.returncode == 0, r.stderr[:200])

# ---------------------------------------------------------------------------
section('M. 推送不会因为代理环境变量而失败')
# ---------------------------------------------------------------------------
check('push 用了绕过代理的 opener', 'ProxyHandler({})' in
      open(os.path.join(UI, 'monitor_alerts.py'), encoding='utf-8').read())

# ---------------------------------------------------------------------------
section('N. 阈值按钮区的位置约定（v1.1.85）')
# ---------------------------------------------------------------------------
# ⚠️ 老板反馈：「恢复默认门限 / 保存阈值」按钮位置不对，
#    要求挪到**阈值配置下方**（阈值分组之后、电费设置之前）。
#    这条约定必须锁死，否则以后改版式又滑回抽屉底部。
_thr = open(os.path.join(UI, 'static/js/thresholds-ui.js'), encoding='utf-8').read()
_thr_code = _strip_comments(_thr)

# 1) bodyHtml 里：按钮区必须在 tariffSectionHtml 之前
# ⚠️ 两个坑：
#    a) 必须限定在 **bodyHtml 函数体内**找 —— `tariffSectionHtml()` /
#       `alertsSectionHtml()` 的**函数定义**在文件前部，全文件 find 会命中定义。
#    b) 提取函数体**不能**用 `find('function ', start+10)` —— 函数体里有匿名
#       `function (g)`（forEach 回调），会把它当函数结束点 ⇒ 只截出前 181 字符。
#       正解：按大括号配平数出函数体范围。
def _func_body(code, name):
    """按大括号配平提取 `function name(...) {...}` 的函数体（不含函数头）。"""
    i = code.find('function ' + name)
    if i < 0:
        return ''
    j = code.find('{', i)
    if j < 0:
        return ''
    depth = 0
    for k in range(j, len(code)):
        if code[k] == '{':
            depth += 1
        elif code[k] == '}':
            depth -= 1
            if depth == 0:
                return code[j + 1:k]
    return ''

_bh = _func_body(_thr_code, 'bodyHtml')
check('找到 bodyHtml 函数体', len(_bh) > 500, 'len=%s' % len(_bh))
_i_actions = _bh.find("thr-actions-thresholds")
_i_tariff = _bh.find("tariffSectionHtml()")
_i_alerts = _bh.find("alertsSectionHtml()")
check('bodyHtml 里按钮区在电价段之前',
      _i_actions > 0 and _i_tariff > 0 and _i_actions < _i_tariff,
      'actions=%s tariff=%s' % (_i_actions, _i_tariff))
check('bodyHtml 里按钮区在告警段之前',
      _i_actions > 0 and _i_alerts > 0 and _i_actions < _i_alerts,
      'actions=%s alerts=%s' % (_i_actions, _i_alerts))

# 2) renderThresholdsOnly 必须**单独**处理按钮区
#    （它是 .thr-actions-thresholds 不是 .thr-sec ⇒ 不显式处理就会「重绘后消失」）
_rtl = _thr_code
check('renderThresholdsOnly 显式替换按钮区',
      'newActions' in _rtl and 'oldActions' in _rtl
      and "querySelector('.thr-actions-thresholds')" in _rtl,
      '')

# 3) ⚠️ 回归点：插入新分段时必须**同时跳过**电价段与告警段，
#    只跳过电价段会插进一个重复的告警段（实测分段数 7 → 8）。
check('插入新分段时跳过告警段（避免重复插入）',
      'newAlerts' in _rtl and 's === newAlerts' in _rtl,
      '')

# 4) CSS：按钮区不再有上边框（中间位置再画线会与电价区虚线叠在一起）
_css = open(os.path.join(UI, 'static/css/app.css'), encoding='utf-8').read()
_m = re.search(r'\.thr-actions-thresholds\s*\{([^}]*)\}', _css)
check('.thr-actions-thresholds 样式存在', _m is not None, '')
if _m:
    _blk = _m.group(1)
    check('.thr-actions-thresholds 去掉了上边框',
          'border-top' in _blk and 'none' in _blk, _blk.strip()[:120])

# ---------------------------------------------------------------------------
section('O. 硬盘健康：warn 级 SMART 问题也要推送（v1.1.87）')
# ---------------------------------------------------------------------------
# 老板原话：「通知中的硬盘监控通知需要对硬盘的一些不重要的警告信息也需要推送通知，
#   例如目前已有的『SMART 告警：UDMA CRC 错误 60』，类似这种都需要推送通知。」
#
# ⚠️ v1.1.84 之前只判 crit（SMART FAIL / 不可纠正错误），
#    warn 级的 SMART 计数（重映射扇区 / 待处理扇区 / UDMA CRC）全被丢掉。

def _snap(disks):
    return {'cpu': {'percent': 10}, 'mem': {'percent': 10},
            'storage': {'disks': disks, 'volumes': []},
            'temp': {'temps': [], 'disks': []}}

def _disk_alerts(disks):
    return [a for a in ma.evaluate(_snap(disks)) if a['metric'] == 'diskHealth']

# ① UDMA CRC 错误：v1.2.76 起只有「较上次巡检增长」才告警（历史累计值不告警）
al = _disk_alerts([{'name': 'sdc', 'health': 'PASSED', 'grade': 'warn',
                    'udma_crc': 61, 'udma_crc_delta': 1,
                    'reallocated_sectors': 0,
                    'pending_sectors': None, 'uncorrectable': None}])
check('UDMA CRC 较上次增长（60→61）会产生告警', len(al) == 1, str(al))
if al:
    check('UDMA CRC 告警级别 = warn', al[0]['level'] == 'warn', al[0].get('level'))
    check('UDMA CRC 告警文本含「UDMA CRC 错误 61 个（较上次 +1）」',
          'UDMA CRC 错误 61 个（较上次 +1）' in al[0]['text'], al[0].get('text'))
    check('UDMA CRC 告警含盘名 sdc', 'sdc' in al[0]['text'], al[0].get('text'))
    check('UDMA CRC 告警带 subkey（供去抖区分）',
          bool(al[0].get('subkey')), str(al[0].get('subkey')))

# ①b 历史累计值（60，未增长 / 无增量字段）→ 不告警
al = _disk_alerts([{'name': 'sdc', 'health': 'PASSED', 'grade': 'ok',
                    'udma_crc': 60, 'udma_crc_delta': 0,
                    'reallocated_sectors': 0,
                    'pending_sectors': None, 'uncorrectable': None}])
check('UDMA CRC 历史值 60（较上次未增长）不告警', len(al) == 0, str(al))
al = _disk_alerts([{'name': 'sdc', 'health': 'PASSED', 'grade': 'ok',
                    'udma_crc': 60, 'reallocated_sectors': 0,
                    'pending_sectors': None, 'uncorrectable': None}])
check('UDMA CRC 历史值 60（无增量字段/老数据）不告警', len(al) == 0, str(al))

# ② 重映射扇区 / 待处理扇区 也算 warn
al = _disk_alerts([{'name': 'sda', 'health': 'PASSED', 'grade': 'warn',
                    'udma_crc': 0, 'reallocated_sectors': 3,
                    'pending_sectors': 0, 'uncorrectable': None}])
check('重映射扇区 > 0 会产生 warn 告警',
      len(al) == 1 and al[0]['level'] == 'warn', str(al))
al = _disk_alerts([{'name': 'sda', 'health': 'PASSED', 'grade': 'warn',
                    'udma_crc': 0, 'reallocated_sectors': 0,
                    'pending_sectors': 2, 'uncorrectable': None}])
check('待处理扇区 > 0 会产生 warn 告警',
      len(al) == 1 and al[0]['level'] == 'warn', str(al))

# ③ 不可纠正错误 → crit
al = _disk_alerts([{'name': 'sdd', 'health': 'PASSED', 'grade': 'crit',
                    'udma_crc': 1, 'reallocated_sectors': 0,
                    'pending_sectors': 0, 'uncorrectable': 5}])
check('不可纠正错误 > 0 判 crit',
      len(al) == 1 and al[0]['level'] == 'crit', str(al))

# ④ SMART 自检未通过 → crit
al = _disk_alerts([{'name': 'sde', 'health': 'FAILED', 'grade': 'crit',
                    'udma_crc': 0, 'reallocated_sectors': 0,
                    'pending_sectors': 0, 'uncorrectable': None}])
check('SMART 自检未通过判 crit',
      len(al) == 1 and al[0]['level'] == 'crit', str(al))

# ⑤ ⚠️ 重映射扇区**快速增长**（grade=crit 但计数没超 0）——
#    这条信息只在 detail 文本里，若代码里写成
#    「issues 为空就 continue」，这类 crit 会**永远漏报**。
al = _disk_alerts([{'name': 'sdg', 'health': 'PASSED', 'grade': 'crit',
                    'udma_crc': 0, 'reallocated_sectors': 0,
                    'pending_sectors': 0, 'uncorrectable': None,
                    'detail': '重映射扇区增长 +12 个（3 → 15）'}])
check('重映射快速增长（只有 detail 文本）也会告警',
      len(al) == 1 and al[0]['level'] == 'crit', str(al))
if al:
    check('快速增长告警文本含增长量', '+12' in al[0]['text'], al[0].get('text'))

# ⑥ 逐盘判定：两块盘都有问题 ⇒ 两条告警（不能只报第一块）
al = _disk_alerts([
    {'name': 'sda', 'health': 'PASSED', 'grade': 'warn', 'udma_crc': 61,
     'udma_crc_delta': 1, 'reallocated_sectors': 0,
     'pending_sectors': 0, 'uncorrectable': None},
    {'name': 'sdb', 'health': 'PASSED', 'grade': 'warn', 'udma_crc': 6,
     'udma_crc_delta': 1, 'reallocated_sectors': 0,
     'pending_sectors': 0, 'uncorrectable': None},
])
check('两块盘都有问题 ⇒ 两条告警（逐盘判定）', len(al) == 2, str(len(al)))
check('两条告警的盘名不同',
      len({a.get('disk') for a in al}) == 2, str([a.get('disk') for a in al]))

# ⑦ 同一块盘多个问题 ⇒ 逐项列出（不能只报第一个）
al = _disk_alerts([{'name': 'sda', 'health': 'PASSED', 'grade': 'warn',
                    'udma_crc': 61, 'udma_crc_delta': 1,
                    'reallocated_sectors': 3,
                    'pending_sectors': 0, 'uncorrectable': None}])
check('同盘多个 SMART 问题 ⇒ 逐项列出', len(al) == 2, str(len(al)))

# ⑧ 全健康 ⇒ 不告警；休眠盘（grade=unknown）⇒ 不告警
al = _disk_alerts([{'name': 'sdf', 'health': 'PASSED', 'grade': 'ok',
                    'udma_crc': 0, 'reallocated_sectors': 0,
                    'pending_sectors': 0, 'uncorrectable': 0}])
check('全健康的盘不告警', len(al) == 0, str(al))
al = _disk_alerts([{'name': 'sdh', 'health': 'PASSED', 'grade': 'unknown',
                    'detail': '休眠中，未唤醒检测', 'udma_crc': None,
                    'reallocated_sectors': None, 'pending_sectors': None,
                    'uncorrectable': None}])
check('休眠盘（未唤醒检测）不告警', len(al) == 0, str(al))

# ⑨ 去抖键必须**两级**（metric + subkey）
#    ⚠️ 只按 metric 去重时，第二条告警会被误判成「同级别重复」而**静默丢掉**。
_st = ma.AlertState(persist=False)
_al = [{'metric': 'diskHealth', 'subkey': 'sda·重映射扇区', 'level': 'warn'},
       {'metric': 'diskHealth', 'subkey': 'sda·UDMA CRC 错误', 'level': 'warn'},
       {'metric': 'diskHealth', 'subkey': 'sdb·UDMA CRC 错误', 'level': 'warn'}]
_r1 = [_st.should_send(a['metric'], a['level'], 1000.0, 300, a['subkey'])
       for a in _al]
check('首轮：三条硬盘告警都应推送', all(_r1), str(_r1))
_r2 = [_st.should_send(a['metric'], a['level'], 1001.0, 300, a['subkey'])
       for a in _al]
check('静默期内：三条都不重复推', not any(_r2), str(_r2))
_r3 = [_st.should_send(a['metric'], a['level'], 1301.0, 300, a['subkey'])
       for a in _al]
check('过静默期后：三条都能再推', all(_r3), str(_r3))

# ⑩ 回到正常后应能重新触发（update_normal 要带 subkey）
#    ★ v1.1.99：回落不解除静默期 ⇒ 需等静默期过完才重新推
_st2 = ma.AlertState(persist=False)
_st2.should_send('diskHealth', 'warn', 1000.0, 300, 'sdc·UDMA CRC 错误')
_st2.update_normal('diskHealth', 'sdc·UDMA CRC 错误')
check('回到正常后仍受静默期约束（不立即重推）',
      _st2.should_send('diskHealth', 'warn', 1001.0, 300, 'sdc·UDMA CRC 错误') is False,
      '')
check('回到正常后过静默期 → 重新触发',
      _st2.should_send('diskHealth', 'warn', 1001.0 + 300, 300, 'sdc·UDMA CRC 错误') is True,
      '')

# ⑪ 等级升级 warn → crit 立即发（不受静默期限制）
_st3 = ma.AlertState(persist=False)
_st3.should_send('diskHealth', 'warn', 1000.0, 300, 'sdc·X')
check('warn → crit 立即推送（不受静默期限制）',
      _st3.should_send('diskHealth', 'crit', 1001.0, 300, 'sdc·X'), '')

# ⑫ 消息体里硬盘告警文案要能看出盘名与问题
_msg = ma.build_message(
    _disk_alerts([{'name': 'sdc', 'health': 'PASSED', 'grade': 'warn',
                   'udma_crc': 61, 'udma_crc_delta': 1,
                   'reallocated_sectors': 0,
                   'pending_sectors': None, 'uncorrectable': None}]),
    hostname='mynas')
check('消息体含硬盘告警', bool(_msg), '')
if _msg:
    _c = _msg['text']['content']
    check('消息体含「UDMA CRC 错误 61 个（较上次 +1）」',
          'UDMA CRC 错误 61 个（较上次 +1）' in _c, _c[:200])
    check('消息体含盘名 sdc', 'sdc' in _c, _c[:200])

# ⑬ 磁盘健康的指标描述要提到 warn 级（前端展示用）
_desc = ma.METRIC_BY_KEY['diskHealth'].get('desc', '')
check('磁盘健康描述提到 UDMA CRC（前端说明同步）',
      'UDMA CRC' in _desc, _desc)

# ---------------------------------------------------------------------------
_safe_rmtree(TMP, ignore_errors=True)
print('\n' + '=' * 70)
print('verify_alerts_notify: PASS %d / FAIL %d' % (PASS, FAIL))
if FAIL:
    sys.exit(1)
print('全部通过')
