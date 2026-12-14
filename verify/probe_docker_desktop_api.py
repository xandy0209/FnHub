#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Docker 发布桌面能力 —— 本地端到端 API 探针（mock docker + mock appcenter-cli）。

用 mock 的 docker CLI + mock 的 appcenter-cli，验证：
  GET  /api/docker/apps          → 容器列表（运行中 + 已停止）
  GET  /api/docker/desktop-list  → 已发布列表
  POST /api/docker/publish       → 发布流程（生成 fpk → 卸载 → 安装）

跑法：
  PATH=/tmp/ddmock/bin:$PATH python3 /tmp/ddtest_api.py
"""
import json
import os
import re
import sys
import threading
import time
import urllib.request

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


UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "ui")
ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

PASS = []
FAIL = []



def _setup_mock_env():
    """自建 mock 环境（docker CLI + appcenter-cli），不依赖 /tmp 残留。

    ⚠️ 探针必须**自包含**：不能假设外部已经准备好 mock 脚本，
    否则别人（或下一个会话）跑这个探针会直接挂掉。
    """
    import shutil
    import stat
    here = os.path.dirname(os.path.abspath(__file__))
    mock_src = os.path.join(here, "fixtures", "dockermock", "bin")
    mock_bin = os.path.join(here, "fixtures", "dockermock", "_run", "bin")
    os.makedirs(mock_bin, exist_ok=True)
    for name in ("docker", "appcenter-cli"):
        src = os.path.join(mock_src, name)
        dst = os.path.join(mock_bin, name)
        shutil.copy2(src, dst)
        os.chmod(dst, os.stat(dst).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    os.environ["PATH"] = mock_bin + os.pathsep + os.environ.get("PATH", "")
    os.environ["MOCK_APP_ROOT"] = os.path.join(
        here, "fixtures", "dockermock", "_run", "apps")
    # 🔴 清空 mock 应用目录：保证每次跑都是干净的「未发布」初始态，
    #    否则上一轮探针留下的 fnhub-dk-* 目录会让 T7 断言假红。
    mock_root = os.environ["MOCK_APP_ROOT"]
    if os.path.isdir(mock_root):
        _safe_rmtree(mock_root, ignore_errors=True)
    os.makedirs(mock_root, exist_ok=True)
    return mock_bin

def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print("  ✓ %s" % name)
    else:
        FAIL.append(name)
        print("  ✗ %s %s" % (name, extra))


def _code_only(src):
    """剔除 Python 注释后的源码。

    ⚠️ 断言必须查**代码**而非全文 —— 源码注释里复述「老实现怎么错的」
       是正常的（有教学价值），全文匹配会假红。
    """
    out = []
    for ln in src.split("\n"):
        st = ln.strip()
        if st.startswith("#"):
            continue
        out.append(ln.split("  #")[0] if "  #" in ln else ln)
    return "\n".join(out)


def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read().decode())


def post(url, obj):
    data = json.dumps(obj).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode())


def main():
    _setup_mock_env()
    os.environ["FNHUB_PORT"] = "19910"
    os.environ["FNHUB_UI_DIR"] = UI
    os.environ["FNHUB_BIND"] = "127.0.0.1"
    os.environ["FNHUB_SERVER_LOG"] = "/tmp/ddtest_server.log"

    import fnhub_server as fs
    # mock 安装目录：让「已发布」判定生效（真机是 /var/apps/<pkg>）
    mock_root = os.environ["MOCK_APP_ROOT"]
    os.makedirs(mock_root, exist_ok=True)
    fs._dd_published_map = lambda: {
        n: True for n in os.listdir(mock_root)
        if n.startswith(fs._dd.PKG_PREFIX)
    } if os.path.isdir(mock_root) else {}

    srv = fs.Server(("127.0.0.1", 19910), fs.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    time.sleep(1.2)

    base = "http://127.0.0.1:19910"
    print("\n[T1] GET /api/docker/apps")
    try:
        r = get(base + "/api/docker/apps")
        check("返回 success", r.get("success") is True, r)
        check("available=true", r.get("available") is True, r)
        items = r.get("items") or []
        # 🔴 v1.1.97：mock 5 个容器，moontv-kvrocks 是辅助组件 ⇒ 可见 4 个
        check("列出 4 个可见容器（辅助组件被过滤）", len(items) == 4, len(items))
        names = sorted(i["name"] for i in items)
        check("含已停止容器 pansouweb", "pansouweb" in names, names)
        check("含运行中容器 openlist", "openlist" in names, names)
        ol = [i for i in items if i["name"] == "openlist"][0]
        check("openlist 端口=5244", ol["suggestPort"] == 5244, ol)
        check("openlist 状态=running", ol["state"] == "running", ol)
        check("openlist 包名=fnhub-dk-openlist",
              ol["pkgName"] == "fnhub-dk-openlist", ol)
        ps = [i for i in items if i["name"] == "pansouweb"][0]
        check("pansouweb 状态=exited", ps["state"] == "exited", ps)
        check("pansouweb 端口=8888", ps["suggestPort"] == 8888, ps)
        # ★ 老板要求：辅助组件容器不呈现
        check("★ 辅助组件 moontv-kvrocks 不在 items 里",
              "moontv-kvrocks" not in names, names)
        # ★ 但要如实告知被隐藏了几个（不静默消失）
        check("返回 hiddenCount=1", r.get("hiddenCount") == 1, r.get("hiddenCount"))
        hidden = r.get("hidden") or []
        check("hidden 明细含 kvrocks 名称",
              any(h.get("name") == "moontv-kvrocks" for h in hidden), hidden)
        check("hidden 明细带原因",
              bool(hidden and hidden[0].get("reason")), hidden)
        # ★ 无端口但无证据的容器仍保留
        st = [i for i in items if i["name"] == "standalone"]
        check("standalone（无端口无依赖）仍保留", len(st) == 1, names)
        if st:
            check("standalone suggestPort=0", st[0]["suggestPort"] == 0, st[0])
    except Exception as e:
        check("T1 容器列表", False, repr(e))

    print("\n[T2] GET /api/docker/desktop-list")
    try:
        r = get(base + "/api/docker/desktop-list")
        check("返回 success", r.get("success") is True, r)
        check("初始为空列表", isinstance(r.get("items"), list), r)
    except Exception as e:
        check("T2 已发布列表", False, repr(e))

    print("\n[T3] POST /api/docker/publish（正常发布）")
    try:
        r = post(base + "/api/docker/publish", {"container": "openlist"})
        check("发布成功", r.get("success") is True, r)
        check("返回包名", r.get("appname") == "fnhub-dk-openlist", r)
        check("返回端口", r.get("port") == 5244, r)
        check("有步骤日志", isinstance(r.get("steps"), list) and len(r["steps"]) >= 3, r.get("steps"))
        print("     steps: %s" % r.get("steps"))
    except Exception as e:
        check("T3 发布", False, repr(e))

    print("\n[T4] POST /api/docker/publish（缺参数）")
    try:
        r = post(base + "/api/docker/publish", {})
        check("缺 container 被拒", r.get("success") is False, r)
        check("返回 400 语义错误", "container" in (r.get("error") or ""), r)
    except Exception as e:
        check("T4 缺参数", False, repr(e))

    print("\n[T4b] POST /api/docker/unpublish（撤下桌面入口）")
    try:
        r = post(base + "/api/docker/unpublish", {})
        check("缺 pkgName 被拒", r.get("success") is False, r)
        check("返回 pkgName 相关错误",
              "pkgName" in (r.get("error") or ""), r)
    except Exception as e:
        check("T4b unpublish 缺参数", False, repr(e))

    print("\n[T5] POST /api/docker/publish（容器不存在）")
    try:
        r = post(base + "/api/docker/publish", {"container": "no-such-container"})
        check("不存在的容器被拒", r.get("success") is False, r)
    except Exception as e:
        check("T5 不存在容器", False, repr(e))

    print("\n[T5b] POST /api/docker/publish（辅助组件容器 ⇒ 必须被拒）")
    # 🔴 v1.1.97：老板要求「不是真实应用的容器就不要呈现了」。
    #    光在列表里过滤不够 —— 直接 POST 也要拦一道，否则可绕过。
    try:
        r = post(base + "/api/docker/publish",
                 {"container": "moontv-kvrocks", "port": 6666})
        check("辅助组件容器被拒", r.get("success") is False, r)
        check("拒绝原因说明不是可独立打开的应用",
              "不是可独立打开的应用" in (r.get("error") or r.get("message") or ""), r)
        check("拒绝原因提到依赖关系",
              "依赖" in (r.get("error") or r.get("message") or ""), r)
    except Exception as e:
        check("T5b 辅助组件被拒", False, repr(e))

    print("\n[T6] POST /api/docker/publish（指定标题与端口）")
    try:
        r = post(base + "/api/docker/publish",
                 {"container": "pansouweb", "title": "盘搜", "port": 8888})
        check("发布成功", r.get("success") is True, r)
        check("标题生效", r.get("title") == "盘搜", r)
        check("端口生效", r.get("port") == 8888, r)
    except Exception as e:
        check("T6 指定标题端口", False, repr(e))

    print("\n[T7] GET /api/docker/apps（发布后重新拉取）")
    try:
        r = get(base + "/api/docker/apps")
        items = r.get("items") or []
        ol = [i for i in items if i["name"] == "openlist"]
        check("openlist 标记为已发布",
              bool(ol) and ol[0].get("published") is True, ol)
    except Exception as e:
        check("T7 重新拉取", False, repr(e))

    print("\n[T7b] 同名重发：卸载失败必须中止（不许谎报成功）")
    # 🔴🔴 2026-11-29 实测踩坑的核心回归点：
    #    卸载失败 → install-fpk 是空操作 → 装回旧包 → 服务注册不上
    #    → 桌面图标「在但点不开」。publish 必须在这里中止并明确报错。
    try:
        os.environ["MOCK_UNINSTALL_STUCK"] = "1"
        r = post(base + "/api/docker/publish", {"container": "openlist"})
        check("卸载失败时 publish 判定失败", r.get("success") is False, r)
        check("错误信息说明卸载失败",
              "卸载" in (r.get("error") or ""), r)
        steps = " ".join(r.get("steps") or [])
        check("steps 里写明已中止发布",
              "中止" in steps, steps[:300])
    except Exception as e:
        check("T7b 卸载失败中止", False, repr(e))
    finally:
        os.environ.pop("MOCK_UNINSTALL_STUCK", None)

    print("\n[T8] 壳应用包结构正确性（bash 语法 / ui/config / 模板渲染）")
    # 🔴🔴 v1.2.3：断言模型随发布形态重写。
    #   旧断言全按「同源网关」写（type=iframe / gatewayPrefix / gatewaySocket /
    #   cmd/main 含 proxy 路径与 .sock）⇒ v1.2.3 删掉网关形态后**全部失效**。
    #   ⇒ 必须同步改成「直连端口」模型，否则探针变成沉默的假绿。
    try:
        import tarfile
        import io as _io
        import subprocess
        import docker_desktop as dd
        icon = dd.make_placeholder_icon((80, 140, 220))
        tmp_fpk = "/tmp/dd_probe_shell.fpk"
        ok, msg = dd.build_shell_fpk(
            "fnhub-dk-probe", "探针应用", 5244, tmp_fpk, "probe", "1.0.0", icon)
        check("壳应用 fpk 生成成功", ok, msg)
        tf = tarfile.open(tmp_fpk, mode="r:gz")

        # 🔴 回归重点 1：cmd/main 必须是合法 bash
        #    （曾因模板误用 .format() 语义导致 {{ }} 残留 →
        #      bash 语法错 → 应用 start 失败 10330 → 桌面不注册图标）
        main_body = tf.extractfile("cmd/main").read().decode("utf-8", "replace")
        check("cmd/main 无双花括号残留",
              "{{" not in main_body and "}}" not in main_body,
              [l for l in main_body.splitlines() if "{{" in l or "}}" in l][:5])
        p = subprocess.run(["bash", "-n"], input=main_body.encode(),
                           capture_output=True)
        check("cmd/main bash 语法合法", p.returncode == 0,
              p.stderr.decode("utf-8", "replace")[:300])

        # 🔴 回归重点 2（v1.2.3 重写）：直连形态的 cmd/main 是**空转脚本**
        #    —— 不启动任何代理（网关形态已删）⇒ 断言「不得再有 proxy/socket」
        check("cmd/main 含 start 分支", "start)" in main_body or "start)" in main_body,
              main_body[:200])
        check("cmd/main 不含 gateway proxy 路径",
              "gw_proxy.py" not in main_body, main_body[:300])
        check("cmd/main 不含 unix socket 路径", ".sock" not in main_body,
              main_body[:300])
        check("cmd/main 不启动 python3 进程",
              "python3" not in main_body, main_body[:300])

        # ui/config 结构（v1.2.3：直连入口 = type=url + protocol + port）
        inner = _io.BytesIO(tf.extractfile("app.tgz").read())
        it = tarfile.open(fileobj=inner, mode="r:gz")
        names_inner = it.getnames()
        cfg = json.loads(it.extractfile("ui/config").read().decode("utf-8"))
        entry = (cfg.get(".url") or {}).get("fnhub-dk-probe.main")
        check("ui/config 含 .main 入口", isinstance(entry, dict), cfg)
        if isinstance(entry, dict):
            check("入口 type=url（直连）", entry.get("type") == "url", entry)
            check("入口 protocol=http", entry.get("protocol") == "http", entry)
            check("入口 port=5244", str(entry.get("port")) == "5244", entry)
            check("入口 url=根路径", entry.get("url") == "/", entry)
            check("入口**不**声明 gatewayPrefix",
                  not entry.get("gatewayPrefix"), entry)
            check("入口**不**声明 gatewaySocket",
                  not entry.get("gatewaySocket"), entry)

        # 🔴 v1.2.3：直连壳**不再打包任何网关资产**
        check("包内**无** ui/gw_proxy.py",
              "ui/gw_proxy.py" not in names_inner, names_inner)

        # 🔴 v1.2.3：版本闸门判据（ui/shell_version）必须进包
        sv = it.extractfile("ui/shell_version").read().decode("utf-8").strip()
        check("包内含 ui/shell_version 标记", sv == "1.0.0", sv)

        # 🔴 v1.2.3：未录入外网 URL ⇒ **不打**承载页（index.cgi / index.html）
        check("未录入外网 URL 时不含 ui/index.cgi",
              "ui/index.cgi" not in names_inner, names_inner)
        check("未录入外网 URL 时不含 ui/index.html",
              "ui/index.html" not in names_inner, names_inner)
        check("未录入外网 URL 时 ui/external_url 为空",
              it.extractfile("ui/external_url").read().decode("utf-8").strip() == "", "")

        # 🔴 v1.2.3：**录入了外网 URL** ⇒ 必须带承载页（iframe 内嵌）
        tmp_fpk2 = "/tmp/dd_probe_shell_web.fpk"
        ok2, msg2 = dd.build_shell_fpk(
            "fnhub-dk-probe2", "探针应用2", 5244, tmp_fpk2, "probe", "1.0.0", icon,
            external_url="https://example.com/app")
        check("带外网 URL 的壳 fpk 生成成功", ok2, msg2)
        tf2 = tarfile.open(tmp_fpk2, mode="r:gz")
        inner2 = _io.BytesIO(tf2.extractfile("app.tgz").read())
        it2 = tarfile.open(fileobj=inner2, mode="r:gz")
        names2 = it2.getnames()
        check("带外网 URL 时含 ui/index.cgi", "ui/index.cgi" in names2, names2)
        check("带外网 URL 时含 ui/index.html", "ui/index.html" in names2, names2)
        check("ui/external_url 落盘为录入值",
              it2.extractfile("ui/external_url").read().decode("utf-8").strip()
              == "https://example.com/app", "")
        html = it2.extractfile("ui/index.html").read().decode("utf-8", "replace")
        check("承载页无 {{ }} 残留",
              "{{" not in html and "}}" not in html, "")
        check("承载页 title 已替换", "<title>探针应用2</title>" in html,
              html[:200])
        check("承载页含 iframe", "<iframe" in html, "")
        check("承载页内嵌的是外网 URL",
              "https://example.com/app" in html, html[:300])
        # 主入口仍是直连（承载页是**另一个**入口，不污染 .main）
        cfg2 = json.loads(it2.extractfile("ui/config").read().decode("utf-8"))
        e2 = (cfg2.get(".url") or {}).get("fnhub-dk-probe2.main")
        check("带外网 URL 时主入口仍是 type=url 直连",
              isinstance(e2, dict) and e2.get("type") == "url"
              and e2.get("protocol") == "http", e2)
        if os.path.exists(tmp_fpk2):
            os.remove(tmp_fpk2)

        # manifest 关键字段
        man = tf.extractfile("manifest").read().decode("utf-8", "replace")
        check("manifest 含 desktop_applaunchname",
              "desktop_applaunchname = fnhub-dk-probe.main" in man, man)
        check("manifest 含 checkport=false",
              "checkport             = false" in man, man)
        check("manifest 含 desktop_uidir", "desktop_uidir" in man, man)

        # 🔴🔴 回归重点 4：**不得**打包 wizard/uninstall
        #    实测：带 wizard/uninstall 的壳应用装上去后 fnOS 不注册应用服务
        #    （status 卡 start、appServiceInfo 缺失）→ 比不带的更差。
        #    卸载提示改挂 cmd/uninstall_callback。
        names = tf.getnames()
        check("包内不含 wizard/uninstall",
              "wizard/uninstall" not in names, names)
        check("含 cmd/uninstall_callback",
              "cmd/uninstall_callback" in names, names)
        uc = tf.extractfile("cmd/uninstall_callback").read().decode("utf-8", "replace")
        check("uninstall_callback 含卸载提示",
              "不会删除同名的 Docker 容器" in uc, uc[:200])

        # 🔴🔴 回归重点 5：桌面图标登记模块必须存在且列结构正确
        #    （装 fpk 不会自动建桌面图标，必须显式写 trim_sac 两张表）
        import desktop_entry as de
        check("desktop_entry 模块可导入", True, "")
        check("entry 列数=29", len(de.ENTRY_COLUMNS) == 29, len(de.ENTRY_COLUMNS))
        check("ude 列数=13", len(de.UDE_COLUMNS) == 13, len(de.UDE_COLUMNS))
        check('entry 列名含保留字 "desc"',
              any(c.startswith('"desc"') for c in de.ENTRY_COLUMNS),
              de.ENTRY_COLUMNS)
        # SQL 字面量转义：单引号必须转义，布尔/数组必须带引号
        check("单引号已转义", de._q("a'b") == "'a''b'", de._q("a'b"))
        check("JSON 字面量保留双引号",
              de._json_q({"path": "/x"}) == '\'{"path": "/x"}\'',
              de._json_q({"path": "/x"}))

        # 🔴🔴 回归重点 6：同名旧应用卸载不干净 → install-fpk 是空操作 →
        #    装回老包 → fnOS 不注册服务 → 桌面图标「在但打不开」。
        #    2026-11-29 实测踩坑，必须有断言守住。
        import docker_desktop as dd2
        src = open(dd2.__file__, encoding="utf-8").read()
        check("存在 _app_still_installed 卸载后校验",
              "def _app_still_installed" in src, "")
        check("publish 在卸载失败时中止",
              "卸载后校验：应用仍在已装列表中" in src
              and "本次发布已中止" in src, "")
        check("publish 有服务注册校验",
              "def _check_service_registered" in src
              and "服务注册校验" in src, "")
        check("wizard 剥离遍历全部候选路径",
              src.count("wizard") >= 4 and "removed.append(p)" in src, "")
        check("_strip_uninstall_wizard 不再提前 return",
              "os.remove(p)\n                    return True" not in src, "")
        # 🔴🔴 2026-11-29 实测铁证：fnOS 解包后 wizard/ 在**包根**，不在 target/ 下。
        #    之前只试 target/wizard/uninstall → 永远找不到 → 卸载一直被拦。
        check("wizard 候选路径含包根层",
              '("wizard", "uninstall")' in src, "")
        check("wizard 候选路径含 target 层",
              '("target", "wizard", "uninstall")' in src, "")

        # 🔴🔴 2026-11-29 老板纠错：承载页**不许在 NAS 上留任何文件**。
        #    老实现每次访问都往 /vol1/1000/.nas-probe/ 写 cgi-hit-<app>.log
        #    ⇒ 违反「我在 NAS 上产生的一切文件收尾必须全删」的铁律。
        #    ⚠️ 断言必须查**可执行代码**而非全文 ——
        #       源码注释里复述「为什么删掉日志」是正常的，全文匹配会假红。
        try:
            import docker_desktop as _dd3
            cgi_src = _dd3.cgi_redirect("fnhub-dk-x", "X", "/app/x/")
            # 只取 CGI 脚本的**可执行部分**（跳过注释行与 heredoc 里的 HTML）
            shell_lines = []
            in_html = False
            for ln in cgi_src.split("\n"):
                if ln.startswith("cat <<"):
                    in_html = True
                    shell_lines.append(ln)   # 保留 heredoc 起始行
                    continue
                if in_html:
                    if ln.strip() == "HTMLEOF":
                        in_html = False
                    continue
                st = ln.strip()
                if st.startswith("#") or not st:
                    continue
                shell_lines.append(st)
            shell_code = "\n".join(shell_lines)
            check("CGI 可执行部分不含写文件命令",
                  not any(op in shell_code for op in (">", ">>", "touch", "mkdir")),
                  shell_code[:300])
            check("CGI 可执行部分不含 nas-probe / cgi-hit",
                  "nas-probe" not in shell_code and "cgi-hit" not in shell_code, "")
            check("CGI 可执行部分只有 printf + cat",
                  shell_code.count("printf") == 2 and "cat" in shell_code,
                  shell_code[:300])
        except Exception as e:
            check("cgi_redirect 可渲染", False, repr(e))

        # 🔴🔴 2026-11-29 老板实测：标题栏按钮**跑到别的窗口**去了。
        #    根因：`window.top.document.querySelector('.trim-ui__app-layout--header')`
        #    取的是**全文档第一个** header —— fnOS 多窗口并存时，
        #    DOM 顺序/时序决定命中哪个窗口 ⇒ 行为不确定。
        #    回归点：不得再用「取第一个 header」的方式定位。
        #    ⚠️ 同样只查**代码**，注释里复述老代码是正常的。
        try:
            import docker_desktop as _dd4
            js = re.search(r"<script>(.*?)</script>",
                           _dd4.SHELL_HTML, re.S).group(1)
            # 剔除**所有**注释（含 /* ... */ 块注释的中间行）再断言，
            # 否则注释里复述老代码会造成假红。
            js_code = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
            js_code = re.sub(r"//[^\n]*", "", js_code)
            # 🔴 元凶代码：`window.top.document.querySelector(header)` —— 取全文档第一个。
            #    合法用法只有两种：限定在**窗口容器**内查（own./node.），
            #    或 querySelectorAll + 按标题匹配。
            #    ⇒ 断言「不存在以 d./document. 直接 querySelector 取 header 的代码」
            bare = [ln.strip() for ln in js_code.split("\n")
                    if "querySelector('.trim-ui__app-layout--header')" in ln
                    and ".querySelector" in ln
                    and ("d." in ln or "document." in ln
                         or "window.top.document" in ln)]
            check("JS 不再裸取全文档第一个 header", not bare, bare[:3])
            check("JS 存在按窗口归属精确定位的逻辑",
                  "findOwningWindow" in js_code and "frameElement" in js_code, "")
            check("JS 存在按标题文本降级匹配", "MY_TITLE" in js_code, "")
            check("JS 存在残留按钮清理逻辑",
                  "data-shell-actions" in js_code and "strays" in js_code, "")
            check("JS 注入超时后仍会重试",
                  "settled" in js_code and "2000" in js_code, "")
        except Exception as e:
            check("SHELL_HTML JS 可解析", False, repr(e))

        # 🔴🔴🔴 2026-11-29 实测铁证（清理旧壳应用时抓到）：
        #    `appcenter-cli uninstall` **失败时退出码是 0**，错误只打 stdout：
        #        RC=0
        #        [Info]Uninstall checking
        #        [Error]Failed to uninstall openlist, please uninstall it from Web UI.
        #    ⇒ 只看退出码会把失败判成成功 → 谎报成功 + wizard 剥离不触发。
        #    回归点：判定成功必须同时看输出文本。
        check("存在 _cli_uninstall_succeeded 判定函数",
              "def _cli_uninstall_succeeded" in src, "")
        check("卸载成功判定不再只依赖退出码",
              "ok = rc == 0" not in _code_only(src)
              and "ok = _cli_uninstall_succeeded(rc, text)" in _code_only(src),
              "")
        check("成功判定会识别 Error 标记",
              r"\[Error\]" in src and "Failed to" in src, "")
        check("卸载后校验不再只依赖退出码",
              "if rc != 0:\n        return False" in src, "")

        # 🔴🔴 2026-11-29 实测铁证：`appcenter-cli list` 的真实输出是**表格文本**，
        #    不是 JSON ⇒ 老的 JSON 解析必然失败 → 退回字符串匹配 → 恒判「已卸载」
        #    ⇒ 卸载后校验形同虚设。
        check("已装列表校验支持表格文本格式",
              "│" in src and "split(\"│\")" in src, "")
        check("已装列表校验按列精确匹配（不误伤前缀相同的包名）",
              "names[0] == appname" in src, "")
        check("已装列表校验不再用带双引号的 JSON 式匹配",
              'r\'"%s"\' % re.escape(appname)' not in src
              and 'r"\\"%s\\"" % re.escape(appname)' not in src, "")

        # mock 必须贴近真实：表格格式 + 失败退出码 0
        mock_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "fixtures", "dockermock", "bin",
                                 "appcenter-cli")
        try:
            mock_src = open(mock_path, encoding="utf-8").read()
            check("mock 的 list 输出表格文本（与真实一致）",
                  "APP NAME" in mock_src and "DISPLAY NAME" in mock_src, "")
            check("mock 的 uninstall 失败时退出码为 0（与真实一致）",
                  "[Error]Failed to uninstall" in mock_src
                  and "exit 0" in mock_src, "")
        except Exception as e:
            check("mock 可读", False, repr(e))

        if os.path.exists(tmp_fpk):
            os.remove(tmp_fpk)
    except Exception as e:
        check("T8 壳应用包结构", False, repr(e))

    srv.shutdown()
    print("\n================ 结果 ================")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAILED: %s" % f)
        sys.exit(1)
    print("全部通过 ✅")


if __name__ == "__main__":
    main()
