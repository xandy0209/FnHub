#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.30 实机 UI 验证：Docker 应用列表加载（借容器通道打 NAS 本机 9910）。

⚠️ 为什么必须借容器：fnhub 服务监听 NAS 本机 **9910**（零鉴权，鉴权在
   fnOS 网关层），**外部访问不到** ⇒ 只能从 NAS 内网侧发起请求。
   ⇒ 用 `postgres:15` 容器挂 /vol1，起一个脚本，用 /dev/tcp 连 172.17.0.1:9910。

本探针验证三件事（实机）：
  ① /api/docker/apps 冷/热耗时（冷 = 采集，热 = 命中 5 秒 TTL 缓存）
  ② 返回的 items 数量与字段完整性（批量 inspect 没漏容器、端口读得到）
  ③ 落地文件含本轮改动的关键标记

跑法：python3 verify/_nas_docker_ui_probe.py
"""
import json
import os
import subprocess
import sys
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.expanduser("~/.workbuddy/skills/fnos-cli/scripts/fnos-cli")
PROFILE = "home"
PROBE_DIR = "/vol1/1000/.nas-probe"

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  -> " + str(extra)[:500]))


def cli(*args):
    return subprocess.run([CLI, "--profile", PROFILE] + list(args),
                          capture_output=True, text=True, timeout=180)


def nas_fetch(path):
    """取回 NAS 上的一个文件内容（唯一可靠通道：RPC file.download）。"""
    r = subprocess.run([sys.executable, os.path.join(HERE, "nas_fetch_api.py"),
                        "--profile", PROFILE, "--fetch", path],
                       capture_output=True, text=True, timeout=180)
    return r.stdout


def run_on_nas(script_body, out_name="fnst_probe_out.txt", timeout=60):
    """在 NAS 容器里跑一段 bash，把输出写到 /vol1/1000/<out_name> 再取回。"""
    local_sh = "/tmp/fnst_probe.sh"
    with open(local_sh, "w") as f:
        f.write(script_body)
    cli("file", "mkdir", PROBE_DIR, "--yes")
    cli("file", "upload", PROBE_DIR, local_sh, "--overwrite", "replace", "--yes")
    cli("docker", "container", "rm", "fnst_probe", "--yes")
    r = cli("docker", "container", "create",
            "--image", "postgres:15", "--name", "fnst_probe",
            "--mount", "/vol1:/hostvol", "--mount", "/vol1:/vol1",
            "--mount", "/usr:/hostusr", "--mount", "/run:/run",
            "--mount", "/var:/hostvar",
            "--cmd", "/bin/bash /hostvol/1000/.nas-probe/fnst_probe.sh",
            "--start", "--yes")
    time.sleep(timeout)
    out = nas_fetch("/vol1/1000/" + out_name)
    cli("docker", "container", "rm", "fnst_probe", "--yes")
    cli("file", "rm", PROBE_DIR + "/fnst_probe.sh", "--yes")
    cli("file", "rm", "/vol1/1000/" + out_name, "--yes")
    os.remove(local_sh)
    return out


def api_timing(path, tag):
    """在 NAS 内网侧调一次 API，返回 (耗时毫秒, 响应体)。"""
    body = (
        '#!/bin/bash\n'
        'OUT=/hostvol/1000/fnst_probe_out.txt\n'
        '{\n'
        'exec 3<>/dev/tcp/172.17.0.1/9910\n'
        'T0=$(date +%%s%%N)\n'
        'printf "GET %s HTTP/1.0\\r\\nHost: 127.0.0.1\\r\\n'
        'Connection: close\\r\\n\\r\\n" >&3\n'
        'timeout 60 head -c 400000 <&3\n'
        'T1=$(date +%%s%%N)\n'
        '} > $OUT 2>&1\n'
        'echo "" >> $OUT\n'
        'echo "ELAPSED_MS=$(( (T1-T0)/1000000 ))" >> $OUT\n' % path
    )
    raw = run_on_nas(body)
    ms = None
    payload = ""
    for ln in raw.split("\n"):
        if ln.startswith("ELAPSED_MS="):
            ms = int(ln.split("=")[1])
    i = raw.find("\r\n\r\n")
    if i < 0:
        # ⚠️ 实机实测：响应经 nas_fetch 传输后 CR 会被剥掉 ⇒ 分隔符是 \n\n
        i = raw.find("\n\n")
    if i >= 0:
        payload = raw[i + (4 if raw[i:i + 4] == "\r\n\r\n" else 2):]
    j = payload.find("{")
    k = payload.rfind("}")
    d = None
    if j >= 0 and k > j:
        try:
            d = json.loads(payload[j:k + 1])
        except Exception:
            d = None
    return ms, d, raw


def main():
    print("=== v1.2.30 实机验证：Docker 应用列表加载 ===\n")

    # ---------- ① 冷/热耗时 ----------
    print("--- ① /api/docker/apps 冷/热耗时 ---")
    ms1, d1, raw1 = api_timing("/api/docker/apps", "cold")
    print("       冷启动耗时: %s ms" % ms1)
    ms2, d2, raw2 = api_timing("/api/docker/apps", "warm")
    print("       热启动耗时: %s ms" % ms2)

    check("①1 冷启动接口可用（返回合法 JSON）",
          d1 is not None and d1.get("success") is True,
          (d1 or {}).get("error"))
    check("①2 冷启动耗时 < 3000ms（老实现是 3.5 秒）",
          ms1 is not None and ms1 < 3000, "%s ms" % ms1)
    check("①3 热启动（命中 5 秒 TTL 缓存）耗时 ≤ 冷启动",
          (ms1 is not None and ms2 is not None and ms2 <= ms1),
          "冷 %s / 热 %s" % (ms1, ms2))

    if d1:
        items = d1.get("items") or []
        print("       容器数: %d  隐藏辅助组件: %d"
              % (len(items), d1.get("hiddenCount") or 0))
        check("①4 返回了容器列表", len(items) > 0, len(items))
        # 批量 inspect 的关键：每个容器都要有 name / state
        no_name = [i for i in items if not i.get("name")]
        check("①5 每个容器都有 name（批量 inspect 没漏）",
              not no_name, no_name[:3])
        no_state = [i for i in items if not i.get("state")]
        check("①6 每个容器都有 state", not no_state, no_state[:3])
        # 端口读得到（批量 inspect 的 NetworkSettings + HostConfig 都读了）
        with_port = [i for i in items if i.get("ports")]
        print("       有端口的容器: %s"
              % [i["name"] for i in with_port])
        check("①7 至少一个容器读到端口映射（批量 inspect 数据完整）",
              len(with_port) > 0, [i["name"] for i in items])
        # published / externalUrl 实时算
        published = [i for i in items if i.get("published")]
        with_url = [i for i in items if i.get("externalUrl")]
        check("①8 published 标记实时算出（不缓存）",
              len(published) > 0, [i["name"] for i in items])
        check("①9 externalUrl 实时算出（不缓存）",
              len(with_url) > 0, [i["name"] for i in items])
        # helper 过滤仍生效
        hidden = d1.get("hidden") or []
        check("①10 辅助组件容器被隐藏", len(hidden) > 0, hidden)

    # ---------- ② 落地文件含本轮改动 ----------
    print("\n--- ② 落地文件含 v1.2.30 改动标记 ---")
    script = (
        '#!/bin/bash\n'
        'APP=/hostusr/local/apps/@appcenter/fnhub/ui\n'
        'OUT=/hostvol/1000/fnst_probe_out.txt\n'
        '{\n'
        'echo "=== docker_desktop.py ==="\n'
        'grep -c "_inspect_many" $APP/docker_desktop.py 2>/dev/null\n'
        'grep -c "分级降级" $APP/docker_desktop.py 2>/dev/null\n'
        'grep -c "want = set" $APP/docker_desktop.py 2>/dev/null\n'
        'echo "=== fnhub_server.py ==="\n'
        'grep -c "DOCKER_APPS_CACHE_TTL" $APP/fnhub_server.py 2>/dev/null\n'
        'grep -c "_docker_apps_cache_clear" $APP/fnhub_server.py 2>/dev/null\n'
        'echo "=== docker-desktop.js ==="\n'
        'grep -c "LOAD_RETRY_MAX" $APP/static/js/docker-desktop.js 2>/dev/null\n'
        'grep -c "startLoadTicker" $APP/static/js/docker-desktop.js 2>/dev/null\n'
        'grep -c "renderLoadError" $APP/static/js/docker-desktop.js 2>/dev/null\n'
        'grep -c "btnDockerRetry" $APP/static/js/docker-desktop.js 2>/dev/null\n'
        'echo "=== 版本号 ==="\n'
        'grep -o "APP_VERSION = .[0-9.]*." $APP/static/js/app.js 2>/dev/null\n'
        '} > $OUT 2>&1\n'
    )
    raw = run_on_nas(script)
    print("       " + raw.replace("\n", "\n       ").rstrip())
    counts = {}
    for ln in raw.split("\n"):
        ln = ln.strip()
        if ln.isdigit():
            counts.setdefault("nums", []).append(int(ln))
    nums = counts.get("nums", [])
    check("②1 docker_desktop.py 含 _inspect_many（批量实现）",
          len(nums) >= 3 and nums[0] >= 1, nums[:3])
    check("②2 docker_desktop.py 含分级降级说明",
          len(nums) >= 3 and nums[1] >= 1, nums[:3])
    check("②3 docker_desktop.py 含名字白名单校验",
          len(nums) >= 3 and nums[2] >= 1, nums[:3])
    check("②4 fnhub_server.py 含 TTL 缓存",
          len(nums) >= 5 and nums[3] >= 1, nums[:5])
    check("②5 fnhub_server.py 含清缓存调用",
          len(nums) >= 5 and nums[4] >= 3, nums[:5])
    check("②6 docker-desktop.js 含 LOAD_RETRY_MAX",
          len(nums) >= 6 and nums[5] >= 1, nums[:6])
    check("②7 docker-desktop.js 含 startLoadTicker（进度计时）",
          len(nums) >= 7 and nums[6] >= 1, nums[:7])
    check("②8 docker-desktop.js 含 renderLoadError",
          len(nums) >= 8 and nums[7] >= 1, nums[:8])
    check("②9 docker-desktop.js 含 btnDockerRetry（重试按钮）",
          len(nums) >= 9 and nums[8] >= 1, nums[:9])
    check("②10 落地版本号是 1.2.30", "1.2.30" in raw, raw[-200:])

    # ---------- ③ 零残留 ----------
    print("\n--- ③ 零残留复查 ---")
    r = cli("docker", "container", "ls", "--all")
    try:
        conts = json.loads(r.stdout)
    except Exception:
        conts = []
    if isinstance(conts, dict):
        conts = conts.get("items", [])
    names = []
    for c in conts:
        names.append(",".join(c.get("Names", [])))
    probe_left = [n for n in names if "fnst" in n or "fnr" in n]
    print("       容器: %s" % names)
    check("③1 无残留探针容器", not probe_left, probe_left)

    print("\n=== 结果 ===")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    for f in FAIL:
        print("  FAILED: %s" % f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
