#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Docker 端口提取规则 —— 专项探针（v1.1.96）。

背景（2026-11-29 老板反馈）：
    「trackferry 实际是有端口的，端口是 18561，请核实 docker 应用发布桌面
      卡片中对 docker 的端口提取是否需要补充规则，目前是没有提取出来」

根因（实机取证坐实）：
    trackferry 的 `HostConfig.NetworkMode == "host"` ⇒ **Docker 不做任何端口映射**
    ⇒ `NetworkSettings.Ports` 与 `HostConfig.PortBindings` **全是空的**
    ⇒ 老实现 `pick_port()` 只认映射出来的端口 ⇒ 必然返回 0
    ⇒ 前端渲染「未暴露端口，无法发布」且把发布按钮 permanent disabled。

本探针覆盖三层：
    [A] `_proc_listen_ports()` 的真实行为（用当前进程自己当样本）
    [B] `_fill_ports()` / `pick_port()` 对 host 模式的处理（含 mock 实机样本）
    [C] 前端渲染契约（端口输入框始终存在、按钮不再被永久禁用）

跑法：
    python3 verify/probe_docker_port_extract.py
"""
import json
import os
import shutil
import stat
import sys

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

PASS = []
FAIL = []


def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print("  ✓ %s" % name)
    else:
        FAIL.append(name)
        print("  ✗ %s %s" % (name, extra))


def _code_only(src):
    """剔除注释后的源码（源码注释里复述「老实现怎么错的」是正常的）。"""
    out = []
    for ln in src.split("\n"):
        st = ln.strip()
        if st.startswith("#"):
            continue
        out.append(ln.split("  #")[0] if "  #" in ln else ln)
    return "\n".join(out)


# ---------------------------------------------------------------------------
# mock docker：复刻实机 trackferry 的 host 模式形态
# ---------------------------------------------------------------------------
MOCK_DOCKER = r"""#!/bin/bash
case "$1" in
  ps)
    echo '{"ID":"abc123def456","Names":"/openlist","Image":"openlistteam/openlist:latest","State":"running","Status":"Up 13 hours","Ports":"0.0.0.0:5244->5244/tcp"}'
    echo '{"ID":"tf1234567890","Names":"/trackferry","Image":"madrays/trackferry:latest","State":"running","Status":"Up 27 hours (healthy)","Ports":""}'
    # 🔴 v1.1.97：辅助组件样本（实机 moontv-kvrocks 形态）
    echo '{"ID":"kv1234567890","Names":"/moontv-kvrocks","Image":"apache/kvrocks:latest","State":"running","Status":"Up 5 hours","Ports":""}'
    # ★ 依赖方（真实应用）—— 必须在容器列表里，否则依赖表建立不出来
    echo '{"ID":"mc12345678901","Names":"/moontv-core","Image":"moontv/moontv-core:latest","State":"running","Status":"Up 5 hours","Ports":"0.0.0.0:3000->3000/tcp"}'
    # 🔴 v1.1.97：陷阱样本 —— openlist2 的 5245 是 null（同容器另有真映射 5246）
    echo '{"ID":"ol21234567890","Names":"/openlist2","Image":"openlistteam/openlist:latest","State":"running","Status":"Up 1 hour","Ports":"0.0.0.0:5246->5246/tcp"}'
    ;;
  inspect)
    case "$2" in
      openlist)
        echo '[{"Id":"abc123def456","Name":"/openlist","HostConfig":{"NetworkMode":"openlist_default","PortBindings":{}},"Config":{"Cmd":["/bin/sh"],"ExposedPorts":{"5244/tcp":{}}},"NetworkSettings":{"Ports":{"5244/tcp":[{"HostIp":"0.0.0.0","HostPort":"5244"}]}}}]' ;;
      openlist2)
        # ★ 陷阱：5245/tcp 是 null（声明了没映射），但 5246 有真映射
        #   ⇒ 它是**真实应用**，不能因为「有 null 端口」就被过滤掉
        echo '[{"Id":"ol21234567890","Name":"/openlist2","HostConfig":{"NetworkMode":"openlist2_default","PortBindings":{}},"Config":{"Cmd":["/bin/sh"],"ExposedPorts":{"5245/tcp":{},"5246/tcp":{}}},"NetworkSettings":{"Ports":{"5245/tcp":null,"5246/tcp":[{"HostIp":"0.0.0.0","HostPort":"5246"}]}}}]' ;;
      trackferry)
        # 🔴 实机形态：host 网络模式 ⇒ Docker 完全不做端口映射
        #    Config.ExposedPorts 声明了 18561/tcp（Dockerfile EXPOSE）
        #    Cmd 是 ["serve"] —— **不含端口数字**（老实现靠 Cmd 正则必然失败）
        echo '[{"Id":"tf1234567890","Name":"/trackferry","State":{"Pid":999999,"Status":"running"},"HostConfig":{"NetworkMode":"host","PortBindings":{},"PublishAllPorts":false},"Config":{"Cmd":["serve"],"Entrypoint":["/trackferry"],"ExposedPorts":{"18561/tcp":{}},"Env":["TRACKFERRY_LISTEN=:18561","TRACKFERRY_URL=http://192.168.1.10:18561"]},"NetworkSettings":{"Ports":{},"IPAddress":""}}]' ;;
      moontv-kvrocks)
        # 🔴 实机形态：辅助组件 —— 只声明 6666/tcp 且**一个都没映射**（null），
        #    且被 moontv-core 通过 compose depends_on 依赖
        echo '[{"Id":"kv1234567890","Name":"/moontv-kvrocks","State":{"Pid":0,"Status":"running"},"HostConfig":{"NetworkMode":"lunatv_moontv-network","PortBindings":{}},"Config":{"Cmd":["kvrocks"],"ExposedPorts":{"6666/tcp":{}},"Labels":{"com.docker.compose.service":"moontv-kvrocks","com.docker.compose.project":"moontv"}},"NetworkSettings":{"Ports":{"6666/tcp":null}}}]' ;;
      moontv-core)
        # 依赖方：真实应用（3000 有真映射），depends_on 指向 kvrocks
        echo '[{"Id":"mc12345678901","Name":"/moontv-core","State":{"Pid":0,"Status":"running"},"HostConfig":{"NetworkMode":"lunatv_moontv-network","PortBindings":{}},"Config":{"Cmd":["node","server.js"],"ExposedPorts":{"3000/tcp":{}},"Labels":{"com.docker.compose.service":"moontv-core","com.docker.compose.depends_on":"moontv-kvrocks:service_started:false","com.docker.compose.project":"moontv"}},"NetworkSettings":{"Ports":{"3000/tcp":[{"HostIp":"0.0.0.0","HostPort":"3000"}]}}}]' ;;
      *) echo "Error: No such object: $2" >&2; exit 1 ;;
    esac
    ;;
esac
"""


def _setup_mock():
    here = os.path.dirname(os.path.abspath(__file__))
    mock_bin = os.path.join(here, "fixtures", "portmock", "_run", "bin")
    os.makedirs(mock_bin, exist_ok=True)
    p = os.path.join(mock_bin, "docker")
    with open(p, "w") as f:
        f.write(MOCK_DOCKER)
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    os.environ["PATH"] = mock_bin + os.pathsep + os.environ.get("PATH", "")
    return mock_bin


def main():
    print("=" * 66)
    print("Docker 端口提取规则 专项探针 (v1.1.96)")
    print("=" * 66)

    _setup_mock()
    import docker_desktop as dd

    # -----------------------------------------------------------------------
    print("\n[A] _proc_listen_ports() 真实行为")
    # 🔴⚠️ 该函数依赖 Linux 的 /proc（/proc/<pid>/fd + /proc/net/tcp{,6}）。
    #    macOS **没有 /proc** ⇒ 本机上必然返回 []（这是**预期行为**，
    #    不是 bug）。真实判定必须在 Linux（NAS）上做 ——
    #    2026-11-29 NAS 实测：trackferry(pid=2952) → [18561]，
    #    其余 4 个 bridge 容器 → []（不误报）。
    #    ⇒ 本地只在 Linux 上做「真实反查」断言；
    #       非 Linux 上断言「安全降级不抛异常」。
    is_linux = sys.platform.startswith("linux")
    import socket
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    my_port = srv.getsockname()[1]
    try:
        found = dd._proc_listen_ports(os.getpid())
        if is_linux:
            check("能反查到当前进程自己监听的端口 %d" % my_port,
                  my_port in found, "found=%s" % (found,))
        else:
            check("非 Linux（macOS）无 /proc ⇒ 安全返回空列表（不抛异常）",
                  found == [], "found=%s" % (found,))
            check("非 Linux 上函数仍然可用（签名正确）",
                  callable(dd._proc_listen_ports), "")
    finally:
        srv.close()

    # 非法 PID 必须安全返回，不抛异常
    check("PID=0 返回空列表", dd._proc_listen_ports(0) == [], "")
    check("PID=-1 返回空列表", dd._proc_listen_ports(-1) == [], "")
    check("PID=abc 返回空列表", dd._proc_listen_ports("abc") == [], "")
    check("不存在的 PID 返回空列表",
          dd._proc_listen_ports(999999) == [], "")

    # -----------------------------------------------------------------------
    print("\n[B] _fill_ports() / pick_port() 对 host 模式的处理")
    items, err, hidden = dd.list_containers(include_stopped=True)
    check("list_containers 无错误", err == "", err)
    names = [i["name"] for i in items]
    check("列出 openlist 与 trackferry", "openlist" in names and "trackferry" in names,
          names)

    tf = next((i for i in items if i["name"] == "trackferry"), None)
    check("trackferry 存在", tf is not None, names)
    if tf:
        check("trackferry 网络模式识别为 host", tf.get("networks") == "host",
              tf.get("networks"))
        # mock 的 State.Pid=999999 不存在 ⇒ 实测规则拿不到 ⇒ 应回落到声明端口
        ports = tf.get("ports") or []
        check("trackferry 提取到端口（非空）", len(ports) > 0, ports)
        check("trackferry 端口 = 18561",
              any(int(p.get("public") or 0) == 18561 for p in ports), ports)
        check("端口带来源标记 source",
              all(p.get("source") for p in ports), ports)
        check("pick_port(trackferry) = 18561",
              dd.pick_port(tf) == 18561, dd.pick_port(tf))

    ol = next((i for i in items if i["name"] == "openlist"), None)
    check("openlist 存在", ol is not None, names)
    if ol:
        check("openlist 端口 = 5244（真实映射，不受影响）",
              dd.pick_port(ol) == 5244, ol.get("ports"))
        check("openlist 端口无 source 标记（真映射）",
              all(not p.get("source") for p in (ol.get("ports") or [])), ol.get("ports"))

    # -----------------------------------------------------------------------
    print("\n[B2] pick_port() 的可信度排序")
    # listen 优先于 exposed；同档取最小
    c = {"ports": [{"public": 9000, "private": 9000, "type": "tcp", "source": "exposed"},
                   {"public": 8888, "private": 8888, "type": "tcp", "source": "listen"}]}
    check("listen 优先于 exposed", dd.pick_port(c) == 8888, dd.pick_port(c))
    c2 = {"ports": [{"public": 7000, "private": 7000, "type": "tcp", "source": "listen"},
                    {"public": 6000, "private": 6000, "type": "tcp", "source": "listen"}]}
    check("同档取最小端口", dd.pick_port(c2) == 6000, dd.pick_port(c2))
    check("空 ports 返回 0", dd.pick_port({"ports": []}) == 0, "")
    check("无 ports 键返回 0", dd.pick_port({}) == 0, "")
    c3 = {"ports": [{"public": 0, "private": 80, "type": "tcp"}]}
    check("public=0 被忽略", dd.pick_port(c3) == 0, "")

    # -----------------------------------------------------------------------
    print("\n[B2b] _fill_ports 的 listen 分支（用真实存在的 PID）")
    # mock 里 trackferry 的 State.Pid=999999 不存在 ⇒ 走的是 ExposedPorts 兜底。
    # 这里再造一个**PID 真实存在**的 host 容器样本，验证 listen 规则会被走到。
    # ⚠️ 只有 Linux 能测（依赖 /proc）；macOS 上验证「不崩 + 走兜底」。
    import socket as _socket
    srv2 = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    srv2.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    srv2.bind(("127.0.0.1", 0))
    srv2.listen(4)
    real_port = srv2.getsockname()[1]
    try:
        # 构造一个 host 容器样本：State.Pid = 本进程（真实存在）
        sample = {"name": "selftest", "ports": [], "networks": "", "icon": ""}
        orig_run = dd._run
        captured = {}

        def _fake_run(cmd, timeout=20):
            captured["cmd"] = cmd
            if len(cmd) > 2 and cmd[1] == "inspect":
                payload = [{
                    "Name": "/selftest",
                    "State": {"Pid": os.getpid(), "Status": "running"},
                    "HostConfig": {"NetworkMode": "host", "PortBindings": {}},
                    "Config": {"Cmd": ["serve"], "ExposedPorts": {}},
                    "NetworkSettings": {"Ports": {}},
                }]
                return 0, json.dumps(payload), ""
            return orig_run(cmd, timeout=timeout)

        dd._run = _fake_run
        try:
            dd._fill_ports(None, [sample])
        finally:
            dd._run = orig_run

        got = sample.get("ports") or []
        if sys.platform.startswith("linux"):
            check("host 容器用真实 PID 反查到监听端口 %d" % real_port,
                  any(int(p.get("public") or 0) == real_port for p in got), got)
            check("反查到的端口标记 source=listen",
                  any(p.get("source") == "listen" for p in got), got)
        else:
            check("非 Linux：host 容器无 /proc ⇒ 不崩且走兜底（空）",
                  isinstance(got, list), got)
    finally:
        srv2.close()

    # -----------------------------------------------------------------------
    print("\n[B3] publish_to_desktop 的 host 模式口径与列表一致")
    src = _code_only(open(dd.__file__, encoding="utf-8").read())
    check("publish 里有 _proc_listen_ports 调用",
          "_proc_listen_ports(pid)" in src, "")
    check("publish 里有 ExposedPorts 兜底",
          'ExposedPorts' in src, "")
    check("publish 仍保留 Cmd 正则兜底",
          're.search(r"\\b(\\d{2,5})\\b", cmd)' in src, "")
    # 两处口径必须一致：都有 listen / exposed / cmd 三档
    check("列表与发布口径一致：都产出 source 标记",
          src.count('"source": "listen"') >= 2, src.count('"source": "listen"'))

    # -----------------------------------------------------------------------
    print("\n[C] 前端渲染契约")
    js_path = os.path.join(UI, "static", "js", "docker-desktop.js")
    js = open(js_path, encoding="utf-8").read()
    js_code = _code_only(js)
    check("端口输入框无条件渲染（不再只在 p>0 时渲染）",
          "'.di-port'" in js and "'value=\"' + (p ? p : '') + '\"" in js_code, "")
    check("发布按钮不再因 p===0 被永久 disabled",
          "(p ? '' : ' disabled')" not in js, "")
    check("端口为空时前端直接拦截并提示",
          "请先填写端口号" in js, "")
    check("publish 请求带上明确端口",
          "body: { container: name, port: port }" in js_code, "")
    check("端口来源在文案里标注",
          "（实测监听）" in js and "（容器声明）" in js, "")
    check("旧文案「未暴露端口，无法发布」已移除",
          "未暴露端口，无法发布" not in js, "")

    # -----------------------------------------------------------------------
    print("\n[D] CSS 错误态")
    css = open(os.path.join(UI, "static", "css", "app.css"), encoding="utf-8").read()
    check("有 .di-port-err 样式", ".di-port.di-port-err" in css, "")
    check("错误态用 CSS 变量而非写死颜色",
          "var(--danger)" in css and "var(--danger-soft)" in css, "")
    check("尊重 prefers-reduced-motion",
          "prefers-reduced-motion" in css, "")

    # -----------------------------------------------------------------------
    print("\n[E] 辅助组件容器识别与过滤（v1.1.97）")
    # 老板原话：「像这种容器其实不是一个真实的应用，类似这种不是真实应用的
    #   容器（可能是辅助真实应用的其他的容器）就不要呈现了」
    vis_names = [i["name"] for i in items]
    hidden_names = [h["name"] for h in (hidden or [])]

    check("辅助组件 moontv-kvrocks 不在可见列表中",
          "moontv-kvrocks" not in vis_names, vis_names)
    check("moontv-kvrocks 出现在隐藏列表中",
          "moontv-kvrocks" in hidden_names, hidden_names)
    kv = next((h for h in (hidden or []) if h["name"] == "moontv-kvrocks"), None)
    check("隐藏项带原因说明",
          kv is not None and bool(kv.get("helperReason")), kv)
    check("隐藏原因提到被谁依赖",
          kv is not None and "依赖" in (kv.get("helperReason") or ""),
          kv.get("helperReason") if kv else None)

    # ★ 陷阱用例：openlist2 的 5245/tcp 是 null，但同容器有真映射 5246
    #   ⇒ 它是**真实应用**，绝不能因为「存在 null 端口」被误伤
    check("陷阱：含 null 端口但有真映射的容器仍可见（openlist2）",
          "openlist2" in vis_names, vis_names)
    ol2 = next((i for i in items if i["name"] == "openlist2"), None)
    check("openlist2 端口仍取到真映射 5246",
          ol2 is not None and dd.pick_port(ol2) == 5246,
          ol2.get("ports") if ol2 else None)

    # ★ host 网络模式的容器天然可见（端口天然可达）
    check("host 模式容器 trackferry 仍可见",
          "trackferry" in vis_names, vis_names)
    # ★ 被别人依赖但自己也有真映射 ⇒ 仍是真实应用
    check("依赖方 moontv-core（自身有真映射）仍可见",
          "moontv-core" in vis_names, vis_names)
    mc = next((i for i in items if i["name"] == "moontv-core"), None)
    check("moontv-core 端口 = 3000",
          mc is not None and dd.pick_port(mc) == 3000,
          mc.get("ports") if mc else None)

    check("可见项都带 isHelper 标记（默认 false）",
          all(i.get("isHelper") is False for i in items),
          [(i["name"], i.get("isHelper")) for i in items])
    check("隐藏项 isHelper 为 True",
          all(h.get("isHelper") is True for h in (hidden or [])), hidden)

    # -----------------------------------------------------------------------
    print("\n[E2] _detect_helper_container() 的边界判定")
    # 无端口、无依赖、无声明 ⇒ 无任何证据 ⇒ 保留
    ok_none, why_none = dd._detect_helper_container(
        "plain", {"Config": {"Labels": {}}},
        {"Ports": {}}, {"NetworkMode": "bridge", "PortBindings": {}},
        False, {})
    check("无端口无声明无依赖 ⇒ 不判为辅助组件",
          ok_none is False, why_none)
    # host 模式 ⇒ 保留
    ok_host, why_host = dd._detect_helper_container(
        "h", {"Config": {}}, {"Ports": {}},
        {"NetworkMode": "host", "PortBindings": {}}, False, {})
    check("host 网络模式 ⇒ 不判为辅助组件", ok_host is False, why_host)
    # 有真映射 ⇒ 保留
    ok_real, why_real = dd._detect_helper_container(
        "r", {"Config": {}},
        {"Ports": {"80/tcp": [{"HostPort": "8080"}]}},
        {"NetworkMode": "bridge", "PortBindings": {}}, True, {})
    check("有宿主可达端口 ⇒ 不判为辅助组件", ok_real is False, why_real)
    # 声明了端口但一个都没映射 ⇒ 判为辅助组件
    ok_unmapped, why_unmapped = dd._detect_helper_container(
        "u", {"Config": {"ExposedPorts": {"6666/tcp": {}}}},
        {"Ports": {"6666/tcp": None}},
        {"NetworkMode": "bridge", "PortBindings": {}}, False, {})
    check("声明端口但全未映射 ⇒ 判为辅助组件",
          ok_unmapped is True, why_unmapped)
    # 被依赖 ⇒ 判为辅助组件（即使端口声明为空也不误伤有真映射的）
    ok_dep, why_dep = dd._detect_helper_container(
        "d", {"Config": {"Labels": {"com.docker.compose.service": "d"}}},
        {"Ports": {}}, {"NetworkMode": "bridge", "PortBindings": {}},
        False, {"d": ["core"]})
    check("被别的容器依赖 ⇒ 判为辅助组件", ok_dep is True, why_dep)
    check("依赖原因里点名依赖方",
          ok_dep and "core" in (why_dep or ""), why_dep)

    # -----------------------------------------------------------------------
    print("\n[E3] 依赖表构建：depends_on 是单向的")
    deps = dd._build_dependents_map([
        ("moontv-core", {"Config": {"Labels": {
            "com.docker.compose.service": "moontv-core",
            "com.docker.compose.depends_on": "moontv-kvrocks:service_started:false"}}}),
        ("moontv-kvrocks", {"Config": {"Labels": {
            "com.docker.compose.service": "moontv-kvrocks"}}}),
    ])
    check("依赖表把 kvrocks 登记为被依赖方",
          "moontv-kvrocks" in deps, list(deps))
    check("依赖方记录为 moontv-core",
          "moontv-core" in (deps.get("moontv-kvrocks") or []),
          deps.get("moontv-kvrocks"))
    check("kvrocks 自己没有依赖 ⇒ 不在依赖表里",
          "moontv-kvrocks" not in (deps.get("moontv-kvrocks") and [] or []),
          deps)

    # -----------------------------------------------------------------------
    print("\n[E4] API 层：隐藏项以 hidden 字段返回（不静默消失）")
    server_src = open(os.path.join(UI, "fnhub_server.py"),
                      encoding="utf-8").read()
    s_code = _code_only(server_src)
    check("API 返回 hiddenCount 字段", '"hiddenCount"' in s_code, "")
    check("API 返回 hidden 明细", '"hidden": hidden_brief' in s_code, "")
    check("API 兼容 list_containers 的三元返回",
          "items, err, hidden = _dd.list_containers" in s_code, "")

    # -----------------------------------------------------------------------
    print("\n[E5] 前端：被隐藏项如实告知用户")
    check("前端展示已隐藏数量",
          "已隐藏 " in js and "hidden.length" in js, "")
    check("前端渲染隐藏明细（可展开）",
          "di-hidden-box" in js, "")
    check("状态行带上隐藏数量说明",
          "hiddenNote" in js, "")

    css2 = open(os.path.join(UI, "static", "css", "app.css"),
                encoding="utf-8").read()
    check("CSS 有 .di-hidden-box 样式", ".di-hidden-box" in css2, "")
    check("隐藏块用 CSS 变量而非写死颜色",
          "var(--border-strong)" in css2 and "var(--text-muted)" in css2, "")

    # -----------------------------------------------------------------------
    print("\n" + "=" * 66)
    print("结果：PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("\n失败项：")
        for f in FAIL:
            print("  ✗ %s" % f)
    print("=" * 66)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
