#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统清理模块 —— 专项探针（v1.2.23 起，v1.2.35 更新）。

背景：
    老板要求在本软件的系统工具标签页新增「系统清理」卡片，能清理飞牛 NAS 上的
    垃圾（原本四类：应用清理残留 / AI 工具操作残留 / Docker 残留垃圾 /
    系统相关垃圾），并提供分类选择。
    ★ **v1.2.35：AI 工具操作残留分类已下线**（老板需求：去掉该清理分类）
      ⇒ 现为 **3 组 × 24 个 kind**。

本探针在**本地沙箱**（临时目录模拟卷结构）里验证后端 cleanup.py 的关键契约：
    [A] 分类覆盖   —— 现存 3 大组 × 24 个 kind 全部有扫描实现与执行分派
    [B] 扫描只读   —— scan 全程不改盘
    [C] 风险在服务端 —— default_checked 由后端按 risk 置位，高风险项默认不勾
    [D] 保护路径   —— /var/apps、本应用自身、宿主 @app* 一律不可删
    [E] 路径形态白名单 —— 传不对形态的 path 一律拒绝（防跨目录删除）
    [F] 路径穿越   —— `..` 在归一化之前就被拦下
    [G] 精确分派   —— 执行按 kind 走，不靠「展示文案 / 路径前缀」猜
    [H] 清理闭环   —— 执行后再扫，目标确实消失（不是「报告成功、再扫还在」）

跑法：
    python3 verify/probe_cleanup_module.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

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
        print("  ✗ %s  %s" % (name, extra))


def section(title):
    print("\n=== %s ===" % title)


# ---------------------------------------------------------------------------
# 沙箱：模拟一个 vol1
# ---------------------------------------------------------------------------
VOL = None


def mkd(rel):
    full = os.path.join(VOL, rel)
    os.makedirs(full, exist_ok=True)
    return full


def mkf(rel, content="x"):
    full = os.path.join(VOL, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as f:
        f.write(content)
    return full


def build_sandbox():
    """搭出各类垃圾的样本。

    ⚠️ 目录必须建成**真目录**：早期把空壳建成普通文件，导致扫描器
       （它只认目录）不命中 —— 那是测试样本的问题，不是代码的问题。
    """
    global VOL
    VOL = tempfile.mkdtemp(prefix="probe_cl_")
    vol = VOL
    # --- A 应用卸载残留 ---
    mkd("@appmeta/gone-app")
    mkd("@appdata/gone-app/data"); mkf("@appdata/gone-app/data/x", "d")
    mkd("@appconf/gone-app")
    mkd("@apphome/gone-app")
    mkd("@appshare/gone-app/deskdata")
    # --- 正在运行的应用（**不该**被当成残留）---
    mkd("@appmeta/fnhub-dk-live")
    # --- B AI 工具操作残留 ---
    mkd("1000/.nas-probe/x")
    # ⚠️ fnOS 系统约定目录（**不该**被当成探针残留）
    #    实机事故 2026-12-10：`.@#local` 是 fnOS 自己在用户目录下建的目录，
    #    原实现「凡 `.` 开头就算探针残留」⇒ 标 safe + 默认勾选 ⇒ 一勾就删系统目录。
    mkd("1000/.@#local/x")
    mkd("1000/.@recycle/x")
    mkf("1000/fnhub_1.2.0_all.fpk", "f")
    mkf("1000/probe152.sh", "#!/bin/sh")
    # --- 老板自己的业务文件（**不该**被当成垃圾）---
    mkf("1000/mydata.txt", "keep")
    # --- 助手自身 var（软链形态，模拟 fnOS 的软链矩阵）---
    # ⚠️ 必须造出**真实软链**：助手 var 在 fnOS 上是指向卷上 @appdata 的软链，
    #    _self_var_roots() 靠 realpath 解出真实落点 ⇒ 不造软链测不到。
    mkd("@appdata/fnhub/var/tmp")
    try:
        os.symlink(os.path.join(vol, "@appdata", "fnhub", "var"),
                   os.path.join(vol, "selfvar"))
    except OSError:
        pass
    # --- A 应用中心残留 ---
    mkd("appcenter-downloads/foo-1.0-tpk/a")
    mkd("appcenter-downloads/upload/20261209123456")
    # --- C Docker 残留 ---
    mkd("docker/overlay2")          # 系统目录，不该命中
    mkd("docker/deadshell")         # 空壳目录，应命中
    mkd("docker/myapp/data")        # 非空目录，不该命中
    return vol


def install_fakes(C):
    """把卷枚举 / 应用清单 / 数据目录替换成沙箱版本。"""
    C.list_volumes = lambda: [VOL]
    C.glob_volumes = lambda: [VOL]
    C.list_installed_apps = lambda: {"fnhub-dk-live"}
    C.proc_exe_apps = lambda: {"fnhub-dk-live"}
    # 数据目录也指向沙箱 —— 否则 save_scope 会往真实路径写盘
    C._data_dir = lambda: VOL
    # 助手自身 var 根：沙箱里用真实软链模拟 fnOS 的软链矩阵
    C._self_var_roots = lambda: [os.path.realpath(
        os.path.join(VOL, "@appdata", "fnhub", "var"))]


def main():
    import cleanup as C

    section("[A] 分类覆盖：3 组 × 全部 kind")
    group_keys = [g["key"] for g in C.GROUPS]
    # ★ v1.2.35：AI 组已下线（老板需求：去掉该清理分类）⇒ 3 组
    check("分组为 3 大组（app/docker/system，AI 组已下线）",
          group_keys == ["app", "docker", "system"], group_keys)
    check("kind 总数 = 24（v1.2.35 移除 AI 组 4 类后）", len(C.KINDS) == 24, len(C.KINDS))
    # ★ v1.2.35：AI 组已彻底移除
    check("AI 组 4 个 kind 已不在 KINDS 里",
          not any(k.startswith("ai_") for k in C.KINDS),
          sorted(k for k in C.KINDS if k.startswith("ai_")))
    check("AI 组 4 个 kind 已不在 KIND_ORDER 里",
          not any(k.startswith("ai_") for k in C.KIND_ORDER),
          sorted(k for k in C.KIND_ORDER if k.startswith("ai_")))
    check("AI 组 4 个 kind 已不在 SCANNERS 里",
          not any(k.startswith("ai_") for k in C.SCANNERS),
          sorted(k for k in C.SCANNERS if k.startswith("ai_")))
    check("AI 组 4 个 kind 已不在 KIND_TIMEOUT 里",
          not any(k.startswith("ai_") for k in C.KIND_TIMEOUT),
          sorted(k for k in C.KIND_TIMEOUT if k.startswith("ai_")))
    check("每个 kind 都在 KIND_ORDER 里",
          set(C.KINDS) == set(C.KIND_ORDER),
          set(C.KINDS) ^ set(C.KIND_ORDER))
    missing_scanner = [k for k in C.KINDS if k not in C.SCANNERS]
    check("每个 kind 都有扫描器", not missing_scanner, missing_scanner)
    missing_timeout = [k for k in C.KINDS if k not in C.KIND_TIMEOUT]
    check("每个 kind 都有独立超时", not missing_timeout, missing_timeout)

    vol = build_sandbox()
    try:
        install_fakes(C)

        section("[A2] 每个 kind 都有执行路径白名单")
        # ⚠️ 必须用**沙箱真实卷路径**测（_vol_prefixes 已被替换成 tmp 目录）。
        legal = {
            "app_meta_shell": VOL + "/@appmeta/x",
            "app_data_residue": VOL + "/@appdata/x",
            "app_conf_residue": VOL + "/@appconf/x",
            "app_home_residue": VOL + "/@apphome/x",
            "app_shares_orphan": VOL + "/@appshare/x",
            "appcenter_download": VOL + "/appcenter-downloads/x",
            "appcenter_upload": VOL + "/appcenter-downloads/upload/20260101000000",
            # ⚠️ v1.2.35：AI 组 4 类（ai_probe_dir / ai_probe_fpk /
            #    ai_tmp_out / ai_shell_scratch）已下线 ⇒ 白名单样本一并移除。
            #    （它们已不在 C.KINDS 里，本就不会被遍历到；
            #      留着会让人以为还能清理。）
            "docker_dangling_image": "image:abc123",
            "docker_dangling_volume": "volume:abc",
            "docker_stopped": "container:abc123",
            "docker_build_cache": "docker:buildcache",
            "docker_logs": VOL + "/docker/containers/abc/abc-json.log",
            "docker_dead_dirs": VOL + "/docker/deadshell",
            "sys_tmp_old": "/tmp/x",
            "sys_var_tmp": "/var/tmp/x",
            "sys_coredump": "/var/lib/systemd/coredump/x",
            "sys_log_old": "/var/log/messages",
            "sys_var_log_old": "/var/log/apt/x.log",
            "sys_fpk_old": VOL + "/app.fpk",
            # ★ v1.2.32 新增的 5 类（v1.2.33 补齐欠账：之前漏进白名单样本）
            #   形态必须与扫描器判据一致：
            #   sys_trim_log       只认 *_YYYY-MM-DD.log
            "sys_trim_log": "/usr/trim/logs/upnp_service_2026-12-03.log",
            #   sys_pkg_cache      只认 pkgcache.bin / srcpkgcache.bin / archives/*.deb
            "sys_pkg_cache": "/var/cache/apt/pkgcache.bin",
            #   sys_man_cache      只认 /var/cache/man/<locale>/index.db
            "sys_man_cache": "/var/cache/man/pt_BR/index.db",
            #   sys_app_log_rotate 只认 *.log-YYYYMMDD.gz（当前活跃 .log 不动）
            "sys_app_log_rotate": "/var/log/apps/foo.log-20261203.gz",
            #   app_host_conf_residue 宿主 @appconf|@apphome|@apptemp 下的残留目录
            "app_host_conf_residue": "/usr/local/apps/@appconf/oldapp",
        }
        unhandled = []
        for k in C.KINDS:
            p = legal.get(k)
            if p is None:
                unhandled.append((k, "缺少合法样本"))
                continue
            ok, why = C._path_allowed(k, p)
            if not ok:
                unhandled.append((k, why))
        check("每个 kind 都有执行路径白名单", not unhandled, unhandled)
        section("[B] 扫描命中 + 只读性")
        before = snapshot(VOL)
        items, errs = C.scan_all()
        after = snapshot(VOL)
        check("扫描无报错", not errs, errs)
        check("扫描过程未改盘（只读）", before == after)

        by = {}
        for it in items:
            by.setdefault(it["kind"], []).append(os.path.basename(it["path"]))

        expect_hit = {
            "app_meta_shell": "gone-app",
            "app_data_residue": "gone-app",
            "app_conf_residue": "gone-app",
            "app_home_residue": "gone-app",
            "app_shares_orphan": "gone-app",
            # ⚠️ v1.2.35：AI 组 3 类期望命中已下线（老板需求：去掉该分类）
            "appcenter_download": "foo-1.0-tpk",
            "appcenter_upload": "20261209123456",
            "docker_dead_dirs": "deadshell",
        }
        for kind, want in expect_hit.items():
            got = by.get(kind, [])
            check("命中 %s -> %s" % (kind, want), want in got, got)

        # ★ v1.2.35：AI 组已下线 ⇒ 扫描结果里**不应出现**任何 ai_ 类项。
        #   （正向验证下线生效，而不只是「旧断言不再失败」）
        ai_hits = sorted(k for k in by if k.startswith("ai_"))
        check("扫描结果不含任何 AI 类项（AI 组已下线）", not ai_hits, ai_hits)

        section("[C] 误报防护：运行中应用 / 用户文件 / 非空目录 / Docker 系统目录")
        leaks = []
        for kind, names in by.items():
            for bad in ("fnhub-dk-live", "mydata.txt", "myapp", "overlay2"):
                if bad in names:
                    leaks.append((kind, bad))
        check("零误报（运行中应用 / 用户文件 / 非空目录 / Docker 系统目录）",
              not leaks, leaks)

        section("[D] 风险判定在服务端")
        safe_on = [i for i in items
                   if i["risk"] == "safe" and not i["default_checked"]]
        caution_on = [i for i in items
                      if i["risk"] == "caution" and i["default_checked"]]
        check("safe 项默认勾选", not safe_on, safe_on[:2])
        check("caution 项默认不勾选", not caution_on, caution_on[:2])
        # 直接构造也要成立
        i1 = C._mk_item("sys_tmp_old", "/tmp/a", "x", 1, "safe")
        i2 = C._mk_item("app_data_residue", "/vol1/@appdata/a", "x", 1, "caution")
        check("_mk_item 按 risk 置位 default_checked",
              i1["default_checked"] is True and i2["default_checked"] is False)

        section("[E] 保护路径不可删")
        protected = ["/var/apps", "/var/apps/fnhub", "/usr/local/apps/@appcenter/x",
                     "/usr/local/apps/@appdata/x", "/usr/local/apps/@appconf/x",
                     "/usr/local/apps/@apphome/x", "/usr/local/apps/@appmeta/x",
                     "/etc", "/usr/bin", "/proc/1", "/boot/x",
                     "/vol1/1000/fnhub-dk-x", "/vol1/1000/fnhub"]
        bad = [p for p in protected if not C.is_protected(p)]
        check("保护名单覆盖 %d 条" % len(protected), not bad, bad)
        ok, msg, _ = C.execute_one("sys_tmp_old", "/etc/passwd")
        check("execute_one 拒绝 /etc/passwd", not ok, msg)
        ok, msg, _ = C.execute_one("app_data_residue", "/var/apps/fnhub")
        check("execute_one 拒绝 /var/apps/fnhub", not ok, msg)

        section("[F] 路径形态白名单 + 路径穿越")
        shape_cases = [
            ("app_meta_shell", VOL + "/@appmeta/foo", True),
            ("app_meta_shell", VOL + "/@appdata/foo", False),
            ("appcenter_upload", VOL + "/appcenter-downloads/upload/20261209123456", True),
            ("appcenter_upload", VOL + "/appcenter-downloads/upload/abc", False),
            ("docker_dead_dirs", VOL + "/docker/overlay2", False),
            ("docker_logs", VOL + "/docker/containers/abc/abc-json.log", True),
            ("docker_logs", VOL + "/docker/containers/abc/other.log", False),
            ("sys_log_old", "/var/log/messages", True),
            ("sys_log_old", "/var/log/apt/history.log", False),
            ("sys_var_log_old", "/var/log/apt/history.log", True),
            ("sys_var_log_old", "/var/log/messages", False),
        ]
        for kind, path, want in shape_cases:
            got, why = C._path_allowed(kind, path)
            check("形态 %s %s" % (kind, path), got == want, "got=%s %s" % (got, why))
        # 路径穿越：必须在归一化之前拦
        trav = ["/vol1/@appdata/x/../../../etc/passwd", "/tmp/../etc/shadow",
                "/vol1/../../root/.ssh/id_rsa"]
        for path in trav:
            ok, msg, _ = C.execute_one("app_data_residue", path)
            check("穿越被拒 %s" % path, not ok, msg)
        check("is_protected 自身也拦 `..`",
              C.is_protected("/tmp/../etc/shadow") is True)

        section("[G] 执行按 kind 精确分派")
        # docker 类不得被「通用文件删除」分支吞掉
        ok, msg, _ = C.execute_one("docker_dangling_image", "image:NOTVALID!!")
        check("非法镜像 ID 被拒", not ok, msg)
        ok, msg, _ = C.execute_one("docker_dangling_volume", "volume:a/b")
        check("非法卷名被拒", not ok, msg)
        ok, msg, _ = C.execute_one("docker_stopped", "container:XYZ")
        check("非法容器 ID 被拒", not ok, msg)
        ok, msg, _ = C.execute_one("evil_kind", "/tmp/x")
        check("未知 kind 被拒", not ok, msg)
        # 构建缓存必须带 -a（CowButler 1.0.52 的坑）
        src = open(os.path.join(UI, "cleanup.py"), encoding="utf-8").read()
        check("builder prune 带 -a（否则 shared 缓存删不掉）",
              '"builder", "prune", "-a", "-f"' in src)

        section("[H] 清理闭环：执行后再扫，目标确实消失")
        # ⚠️ 只有**默认勾选的 safe 类**会被执行；caution 类默认不勾 ⇒ 应仍在。
        #    这正是设计意图（高风险项要人工确认），不是残留 bug。
        safe_kinds = [k for k, (_, _, risk) in C.KINDS.items() if risk == "safe"]
        picked = [i for i in items if i["default_checked"]
                  and i["path"].startswith(VOL)]
        res = C.api_execute([{"kind": i["kind"], "path": i["path"]} for i in picked])
        check("执行无失败", res["failed"] == 0,
              [r for r in res["results"] if not r["ok"]][:2])
        items2, _ = C.scan_all()
        by2 = {}
        for it in items2:
            by2.setdefault(it["kind"], []).append(os.path.basename(it["path"]))
        still_safe = []
        for kind, want in expect_hit.items():
            if kind in safe_kinds and want in by2.get(kind, []):
                still_safe.append((kind, want))
        check("safe 类清理后再扫：目标已消失（不是「报告成功、再扫还在」）",
              not still_safe, still_safe)
        # caution 类因为默认不勾，应当仍在（未被误删）
        caution_kept = []
        for kind, want in expect_hit.items():
            if kind not in safe_kinds and want not in by2.get(kind, []):
                caution_kept.append((kind, want))
        check("caution 类未被误删（默认不勾，须人工确认）",
              not caution_kept, caution_kept)

        section("[H2] ★ v1.2.35 分批执行的历史合并语义")
        # ★ 前端分批时各批传 no_history=true ⇒ 不写历史；
        #   全部批次结束后由前端汇总调 api_history_add 写**一条**合并记录。
        hist_path = os.path.join(C._data_dir(), C.HISTORY_FILE)
        # 清掉历史起点，便于精确计数
        before_len = len(C.get_history())
        # ① no_history=True ⇒ 不写历史
        dummy = [{"kind": "app_meta_shell", "path": VOL + "/@appmeta/x"}]
        C.api_execute(dummy, no_history=True)
        check("★ api_execute(no_history=True) 不写历史",
              len(C.get_history()) == before_len,
              "before=%d after=%d" % (before_len, len(C.get_history())))
        # ② no_history=False（默认）⇒ 写历史
        C.api_execute(dummy)
        check("api_execute（默认）仍写历史",
              len(C.get_history()) == before_len + 1,
              "before=%d after=%d" % (before_len, len(C.get_history())))
        # ③ api_history_add ⇒ 写一条带批次信息的合并记录
        n_before = len(C.get_history())
        r = C.api_history_add({
            "done": 1500, "failed": 20, "freed": 1536000,
            "items": [{"kind": "sys_tmp_old", "path": "/tmp/x",
                       "ok": True, "message": "模拟成功"}],
            "batches": 8, "batch_total": 1520,
        })
        lst = C.get_history()
        check("api_history_add 写入成功", r.get("success") is True, r)
        check("★ api_history_add 只写一条（历史不刷屏）",
              len(lst) == n_before + 1,
              "before=%d after=%d" % (n_before, len(lst)))
        rec = lst[0] if lst else {}
        check("★ 合并记录含总项数 done=1500", rec.get("done") == 1500, rec.get("done"))
        check("★ 合并记录含总失败数 failed=20", rec.get("failed") == 20, rec.get("failed"))
        check("★ 合并记录含批次信息 batches=8", rec.get("batches") == 8, rec.get("batches"))
        check("★ 合并记录含 batch_total=1520", rec.get("batch_total") == 1520, rec.get("batch_total"))
        check("★ 合并记录含回收量", rec.get("freed") == 1536000, rec.get("freed"))

        section("[H3] ★★ v1.2.36 按 kind 豁免的**端到端**贯通（实机事故回归）")
        # ★★★ 事故现象（2026-12-12 实机）：
        #   「有 4 项未能清理：app_host_conf_residue 受保护路径，拒绝删除」
        #   ⇒ 扫描得到、列表看得见，但**执行必被拒**。
        #   根因：豁免只作用在 _path_allowed()（第一道），
        #        而 _delete_path() 用的是全局红线 is_protected()（第三道）
        #        ⇒ **豁免没贯穿到删除器**。
        # ★ 本段断言「豁免类**真的删得掉**」+「豁免**不打开**自我保护口子」。
        #   （此前探针只测 _path_allowed ⇒ 漏掉了这条断链。）

        # --- 搭一个宿主 @app* 沙箱（替换 HOST_APP_ROOT）---
        host_root = os.path.join(VOL, "hostapps")
        for d in ("@appconf", "@apphome", "@apptemp", "@appcenter", "@appdata"):
            os.makedirs(os.path.join(host_root, d), exist_ok=True)
        # 已卸载应用的残留（应能删）
        gone_app = os.path.join(host_root, "@appconf", "qlink2d.gone")
        os.makedirs(gone_app, exist_ok=True)
        with open(os.path.join(gone_app, "leftover.cfg"), "w") as f:
            f.write("x")
        # ★ 绝对红线样本：自身目录 / 自身壳 / fnOS 约定目录（**绝不可删**）
        for bad_name in ("fnhub", "fnhub-dk-x", ".@#local"):
            os.makedirs(os.path.join(host_root, "@appconf", bad_name),
                        exist_ok=True)
        # ★ sys_trim_log 沙箱（另一个受影响的 kind）
        trim_root = os.path.join(VOL, "trim")
        os.makedirs(os.path.join(trim_root, "logs"), exist_ok=True)
        trim_log = os.path.join(trim_root, "logs", "upnp_service_2026-12-03.log")
        with open(trim_log, "w") as f:
            f.write("old dated log")

        old_root = C.HOST_APP_ROOT
        old_dirs = C.HOST_APP_DIRS
        old_protected = list(C.PROTECTED_PREFIXES)
        try:
            C.HOST_APP_ROOT = host_root
            C.HOST_APP_DIRS = ("@appconf", "@apphome", "@apptemp")
            # ★ 豁免前缀是**模块加载时**算出来的 ⇒ 必须一并替换，
            #   否则 KIND_PROTECT_EXEMPT 里还指着旧的 /usr/local/apps。
            old_exempt = dict(C.KIND_PROTECT_EXEMPT)
            C.KIND_PROTECT_EXEMPT["app_host_conf_residue"] = (
                tuple(os.path.join(host_root, d) + "/"
                      for d in C.HOST_APP_DIRS), 0)
            C.KIND_PROTECT_EXEMPT["sys_trim_log"] = (
                (os.path.join(trim_root, "logs") + "/",), 0)
            # ★★★★★ 关键：必须**同时替换全局红线**（PROTECTED_PREFIXES）！
            #   PROTECTED_PREFIXES 里写的是**绝对路径** /usr/local/apps/@appconf、
            #   /usr/trim ⇒ 沙箱路径（VOL 下的临时目录）压根不触发全局红线
            #   ⇒ 本段初版是**假绿**：把 _delete_path 改回 is_protected()
            #     探针照样全绿（测不出「豁免没贯穿到删除器」这条断链）。
            #   ⇒ 沙箱必须**同时**被塞进全局红线，两套判定才会真正分叉。
            C.PROTECTED_PREFIXES = list(old_protected) + [
                os.path.join(host_root, d) for d in
                ("@appconf", "@apphome", "@apptemp", "@appcenter", "@appdata")
            ] + [trim_root]

            # ★★ 自检（**防假绿**）：先证明沙箱确实落在全局红线内，
            #   且「豁免判定」与「全局红线」结论**相反** —— 否则下面所有断言都是空转。
            check("★★ 自检：沙箱 @appconf 路径**确实落在全局红线内**（否则本段假绿）",
                  C.is_protected(gone_app) is True,
                  "is_protected=%s" % C.is_protected(gone_app))
            check("★★ 自检：豁免判定与全局红线**结论相反**（本段才有效）",
                  C.is_protected_for_kind(gone_app, "app_host_conf_residue") is False,
                  "for_kind=%s" % C.is_protected_for_kind(
                      gone_app, "app_host_conf_residue"))
            check("★★ 自检：沙箱 trim 日志**确实落在全局红线内**",
                  C.is_protected(trim_log) is True,
                  "is_protected=%s" % C.is_protected(trim_log))

            # ① ★ 豁免类**真的删得掉**（这是本次事故的核心断言）
            ok, msg, freed = C.execute_one("app_host_conf_residue", gone_app)
            check("★ 豁免类能真的删掉（不再报「受保护路径」）",
                  ok, msg)
            check("★ 豁免类删除后目标确实消失",
                  not os.path.exists(gone_app), gone_app)

            # ①-b ★ sys_trim_log 同根同源 ⇒ 端到端也必须删得掉
            #   （_path_allowed 对本 kind 硬编码了 /usr/trim/logs/ 形态，
            #     沙箱路径过不了那一关 ⇒ 这里直接测删除器这一道）
            ok_t, msg_t = C._delete_path(trim_log, "sys_trim_log")
            check("★ sys_trim_log 豁免类也能真的删掉", ok_t, msg_t)
            check("★ sys_trim_log 删除后目标确实消失",
                  not os.path.exists(trim_log), trim_log)

            # ② ★★ 绝对红线**永不可豁免**（防止把修复做成安全漏洞）
            for bad_name, why in (
                    ("fnhub", "自身目录"),
                    ("fnhub-dk-x", "自身壳"),
                    (".@#local", "fnOS 约定目录")):
                p = os.path.join(host_root, "@appconf", bad_name)
                ok2, msg2, _ = C.execute_one("app_host_conf_residue", p)
                check("★ 豁免**不放开**%s（%s）" % (why, bad_name),
                      (not ok2) and os.path.isdir(p), msg2)

            # ③ 豁免**不放宽**层级上限（单层子目录）
            deep = os.path.join(host_root, "@appconf", "a", "b")
            os.makedirs(deep, exist_ok=True)
            ok3, msg3, _ = C.execute_one("app_host_conf_residue", deep)
            check("★ 豁免不放宽层级上限（多层子目录被拒）",
                  (not ok3) and os.path.isdir(deep), msg3)
            check("★ 豁免判定本身也不放宽层级上限",
                  C.is_protected_for_kind(deep, "app_host_conf_residue") is True)

            # ④ 豁免**不放宽**到别的前缀
            other = os.path.join(host_root, "@appcenter", "x")
            os.makedirs(other, exist_ok=True)
            ok4, msg4, _ = C.execute_one("app_host_conf_residue", other)
            check("★ 豁免不放宽到非豁免前缀", not ok4, msg4)
            check("★ 豁免判定也不放宽到非豁免前缀",
                  C.is_protected_for_kind(other, "app_host_conf_residue") is True)

            # ⑤ 路径穿越仍被拦（豁免路径下）
            trav = os.path.join(host_root, "@appconf", "a", "..", "..", "..", "etc")
            ok5, msg5, _ = C.execute_one("app_host_conf_residue", trav)
            check("★ 豁免路径下的穿越仍被拦", not ok5, msg5)
            check("★ 豁免判定也拦路径穿越",
                  C.is_protected_for_kind(trav, "app_host_conf_residue") is True)
        finally:
            C.HOST_APP_ROOT = old_root
            C.HOST_APP_DIRS = old_dirs
            C.PROTECTED_PREFIXES = old_protected
            C.KIND_PROTECT_EXEMPT.clear()
            C.KIND_PROTECT_EXEMPT.update(old_exempt)

        # ⑥ ★ 所有豁免 kind 的豁免前缀**必须**能被删除器兑现
        #   （= 豁免表与删除器判定一致 ⇒ 不会再出现「看得到删不掉」）
        for kind, (prefixes, _depth) in C.KIND_PROTECT_EXEMPT.items():
            for pre in prefixes:
                probe = os.path.join(pre, "probe_target")
                check("★ 豁免前缀 %s（%s）不被豁免判定拦" % (pre, kind),
                      C.is_protected_for_kind(probe, kind) is False,
                      "for_kind=%s" % C.is_protected_for_kind(probe, kind))
        # ⑥-b ★★ 两个**真正需要豁免**的 kind（其前缀本身在全局红线里）
        #   ⇒ 必须验证「全局红线拦得住、豁免判定放得过」这对分叉成立，
        #     否则「豁免」其实没生效，删除器改不改都一个样（= 假绿）。
        for kind, pre in (("app_host_conf_residue",
                           "/usr/local/apps/@appconf/"),
                          ("sys_trim_log", "/usr/trim/logs/")):
            probe = os.path.join(pre, "probe_target")
            check("★★ %s 的豁免前缀**确实被全局红线覆盖**" % kind,
                  C.is_protected(probe) is True,
                  "is_protected=%s" % C.is_protected(probe))
            check("★★ %s 的豁免判定**确实能放行**" % kind,
                  C.is_protected_for_kind(probe, kind) is False,
                  "for_kind=%s" % C.is_protected_for_kind(probe, kind))

        section("[H4] ★★★ v1.2.37 自家壳「前缀匹配过宽」误判（实机事故回归）")
        # ★★★ 事故现象（2026-12-12 实机）：
        #   「有 4 项未能清理：appcenter_download 受保护路径」
        #   ⇒ 实机被拒的正是 4 个壳的解包残留目录：
        #      /vol1/appcenter-downloads/fnhub-dk-{openlist,trackferry,
        #                                     lunatv-core,pansouweb}-1.2.36-tpk
        # 根因：is_protected() 用 `base.startswith(PKG + "-dk-")` 判定「自家壳」
        #      ⇒ **前缀匹配过宽** ⇒ 解包残留目录（basename 也以 fnhub-dk- 开头）
        #         被当成「自家壳目录」而保护
        #      ⇒ 后果：appcenter_download 扫描得到、列表可见、**执行必被拒**。
        #
        # ★ 修复：自家壳的目录名必须**精确等于包名**（fnhub-dk-openlist），
        #   不能带版本/后缀尾巴（-1.2.36-tpk / _1.2.36_all-tpk …）。
        #
        # ⚠️ 本段必须**独立于卷前缀**判定（is_protected 不依赖卷），
        #    所以直接用字面路径断言即可。

        # ① ★★ 解包残留**必须放行**（这 4 个是老板实机报的）
        for shell in ("openlist", "trackferry", "lunatv-core", "pansouweb"):
            residue = "/vol1/appcenter-downloads/fnhub-dk-%s-1.2.36-tpk" % shell
            check("★★ 解包残留 %s **不被保护**（误判修复）" % shell,
                  C.is_protected(residue) is False,
                  "is_protected=%s" % C.is_protected(residue))
            check("★★ 解包残留 %s 不被豁免判定拦" % shell,
                  C.is_protected_for_kind(residue, "appcenter_download") is False,
                  "for_kind=%s" % C.is_protected_for_kind(
                      residue, "appcenter_download"))
        # 主应用自身的解包残留同理
        check("★★ 主应用解包残留 fnhub_1.2.36_all-tpk 不被保护",
              C.is_protected("/vol1/appcenter-downloads/fnhub_1.2.36_all-tpk")
              is False)

        # ② ★★★ 自家壳目录**必须仍然受保护**（修复不能打开自我删除口子）
        for shell in ("openlist", "trackferry", "lunatv-core", "pansouweb"):
            for d in ("@appcenter", "@appdata", "@appmeta", "@appconf",
                      "@apphome", "@appshare"):
                p = "/vol1/%s/fnhub-dk-%s" % (d, shell)
                check("★★ 自家壳目录 %s/fnhub-dk-%s **仍受保护**" % (d, shell),
                      C.is_protected(p) is True,
                      "is_protected=%s" % C.is_protected(p))
        for p in ("/usr/local/apps/@appcenter/fnhub",
                  "/vol1/@appdata/fnhub",
                  "/usr/local/apps/@appcenter/fnhub-dk-x"):
            check("★★ 自身目录 %s **仍受保护**" % p,
                  C.is_protected(p) is True,
                  "is_protected=%s" % C.is_protected(p))

        # ③ ★★ 端到端：appcenter_download 的解包残留**真的删得掉**
        #   （沙箱：造卷前缀 + 造真实的解包残留目录）
        old_vols = C._vol_prefixes
        try:
            C._vol_prefixes = lambda: [VOL]
            residue = os.path.join(VOL, "appcenter-downloads",
                                   "fnhub-dk-openlist-1.2.36-tpk")
            os.makedirs(residue, exist_ok=True)
            with open(os.path.join(residue, "leftover.bin"), "w") as f:
                f.write("x")
            ok_r, msg_r, _ = C.execute_one("appcenter_download", residue)
            check("★★ 解包残留端到端**真的删得掉**（不再报「受保护路径」）",
                  ok_r, msg_r)
            check("★★ 解包残留删除后目标确实消失",
                  not os.path.exists(residue), residue)
            # 自查：若上一步是因「路径形态」被拒而非「受保护」，本断言要能区分
            check("★★ 解包残留不是被「受保护路径」拒的（而是真删掉了）",
                  msg_r != "受保护路径", msg_r)

            # ④ ★★★ 自家壳目录端到端**依然删不掉**（不被误放行）
            shell_dir = os.path.join(VOL, "@appdata", "fnhub-dk-openlist")
            os.makedirs(shell_dir, exist_ok=True)
            ok_s, msg_s, _ = C.execute_one("app_data_residue", shell_dir)
            check("★★ 自家壳目录端到端**依然删不掉**",
                  (not ok_s) and os.path.isdir(shell_dir), msg_s)
        finally:
            C._vol_prefixes = old_vols

        # ⑤ ★★ 其他红线不得被这次修复放宽
        for p in ("/vol1/1000/.@#local", "/vol1/1000/.@trash",
                  "/vol1/1000/.@recycle", "/etc/passwd", "/usr/trim/logs/x.log",
                  "/usr/local/apps/@appcenter/fnhub-dk-openlist"):
            check("★★ 红线 %s 未被放宽" % p, C.is_protected(p) is True,
                  "is_protected=%s" % C.is_protected(p))

        section("[J] 实机缺陷回归：fnOS 约定目录 / 符号链接 / 0 字节占位")
        # --- D1：fnOS 系统约定目录不得被列为探针残留 ---
        reserved_hits = [(i["kind"], os.path.basename(i["path"]))
                         for i in items
                         if os.path.basename(i["path"]) in (".@#local", ".@recycle")]
        check("fnOS 约定目录（.@#local 等）零命中",
              not reserved_hits, reserved_hits)
        check("is_protected 拦下 .@#local",
              C.is_protected("/vol1/1000/.@#local") is True)
        check("is_protected 拦下 .@recycle",
              C.is_protected("/vol1/1000/.@recycle") is True)
        # ★ v1.2.35：AI 组已下线 ⇒ 原「_path_allowed 拒掉非白名单隐藏目录」
        #   这条断言（针对 ai_probe_dir）已无对象。
        #   ⇒ 改为验证**更强**的性质：**任何已下线/未知 kind 都不能删任何东西**，
        #     且 .@#local 这类系统目录绝不会出现在任何扫描结果里。
        ok, msg, _ = C.execute_one("ai_probe_dir", VOL + "/1000/.@#local")
        check("已下线的 kind（ai_probe_dir）execute_one 直接拒删", not ok, msg)
        check("已下线的 kind 不在 KINDS 里（无法被分派）",
              "ai_probe_dir" not in C.KINDS)
        check("沙箱里的 .@#local 未被删除",
              os.path.isdir(os.path.join(VOL, "1000", ".@#local")))

        # --- D2：符号链接 / 0 字节文件不得被列为旧日志 ---
        logroot = os.path.join(VOL, "varlog")
        os.makedirs(logroot, exist_ok=True)
        # 旧日志（正常文件，够老）
        old_log = os.path.join(logroot, "messages")
        with open(old_log, "w") as f:
            f.write("old log content")
        # 0 字节占位
        open(os.path.join(logroot, "log.rpcd_empty"), "w").close()
        # 符号链接
        try:
            os.symlink("../../usr/share/doc/systemd/README.logs",
                       os.path.join(logroot, "README"))
            has_link = True
        except OSError:
            has_link = False
        # 造老时间戳
        old_ts = time.time() - 90 * 86400
        for p in (old_log, os.path.join(logroot, "log.rpcd_empty"),
                  os.path.join(logroot, "README")):
            try:
                os.utime(p, (old_ts, old_ts))
            except OSError:
                pass
        top = C._scan_log_top_old(logroot)
        top_names = [os.path.basename(i["path"]) for i in top]
        check("旧日志正常文件命中", "messages" in top_names, top_names)
        check("0 字节占位文件不命中 sys_log_old",
              "log.rpcd_empty" not in top_names, top_names)
        if has_link:
            check("符号链接不命中 sys_log_old",
                  "README" not in top_names, top_names)
        else:
            check("符号链接不命中 sys_log_old（无法造链接，跳过）", True)
        # 子目录同样规则
        os.makedirs(os.path.join(logroot, "samba"), exist_ok=True)
        sub_old = os.path.join(logroot, "samba", "log.old")
        with open(sub_old, "w") as f:
            f.write("x")
        sub_empty = os.path.join(logroot, "samba", "log.rpcd_zero")
        open(sub_empty, "w").close()
        for p in (sub_old, sub_empty):
            try:
                os.utime(p, (old_ts, old_ts))
            except OSError:
                pass
        sub = C._scan_var_log_old(logroot)
        sub_names = [os.path.basename(i["path"]) for i in sub]
        check("子目录旧日志正常文件命中", "log.old" in sub_names, sub_names)
        check("子目录 0 字节占位不命中 sys_var_log_old",
              "log.rpcd_zero" not in sub_names, sub_names)

        section("[I] 范围配置白名单化")
        ok, data = C.save_scope({"scan_roots": ["/vol1", "relative", "/vol1"],
                                 "exclude_paths": ["nope", "/vol2"],
                                 "clean_default_mode": "bogus",
                                 "unknown_field": "x"})
        check("save_scope 成功", ok)
        check("路径白名单：只留绝对路径", data["scan_roots"] == ["/vol1"],
              data["scan_roots"])
        check("去重生效", data["exclude_paths"] == ["/vol2"], data["exclude_paths"])
        check("非法 mode 回落 conservative",
              data["clean_default_mode"] == "conservative",
              data["clean_default_mode"])
        check("未知字段被丢弃", "unknown_field" not in data, list(data))

        # ---------------------------------------------------------------
        # [K] Docker 悬空镜像：孤儿镜像（有 tag 但无容器使用）必须能命中
        #
        # ⚠️ 实机事故（2026-12-10）：老实现用 `docker images -f dangling=true`
        #    ⇒ dangling=true 语义是「<none>:<none>」
        #    ⇒ **有 tag 但无容器使用的镜像扫不到**
        #    实测样本 postgres:15（462MB, Containers=0）⇒ 页面上根本不出现。
        # ⇒ 这里用假 docker CLI 复现该场景。
        # ---------------------------------------------------------------
        section("[K] Docker 孤儿镜像识别（实机事故回归）")

        fake_bin = mkd("fakebin")
        fake_docker = os.path.join(fake_bin, "docker")
        # 模拟实测输出：
        #   6 个镜像，其中 postgres:15 无任何容器引用（孤儿）
        #   lunatv / kvrocks 等被业务容器引用
        images_out = (
            "sha256:bdd6fd4d1bd3e1745aeb2662c738cc2a139a1b62ebb95c9fa3580520d491c93b\tmadrays/trackferry\tlatest\t24.2MB\n"
            "sha256:fa54b64892b3a17304dc9036b6fe2a47b4ecec5ac5170a6ce9b3405fc1d447d6\tpostgres\t15\t462MB\n"
            "sha256:be3a58307e4eee03012bf915c432bc85f2e9ac555b9520584a265d5ebd0e5333\topenlistteam/openlist\tlatest\t189MB\n"
            "sha256:15f589bb3163e2ce4e4f17865667933762b817c0aeae62ee4ff0456944ef6c02\tghcr.io/szemeng76/lunatv\tlatest\t296MB\n"
            "sha256:2b7ba0e441f721d7ea7cd83a5a225390549ef97b3e0943e71a5b8107ad5ab544\tapache/kvrocks\tlatest\t162MB\n"
            "sha256:deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef\t<none>\t<none>\t12MB\n"
        )
        ps_out = (
            "sha256:bdd6fd4d1bd3e1745aeb2662c738cc2a139a1b62ebb95c9fa3580520d491c93b\n"
            "sha256:be3a58307e4eee03012bf915c432bc85f2e9ac555b9520584a265d5ebd0e5333\n"
            "sha256:15f589bb3163e2ce4e4f17865667933762b817c0aeae62ee4ff0456944ef6c02\n"
            "sha256:2b7ba0e441f721d7ea7cd83a5a225390549ef97b3e0943e71a5b8107ad5ab544\n"
        )
        # ⚠️ 实机坑：`docker ps`（**不带** --no-trunc）的 Image 列会**省略 :latest**
        #    ⇒ 容器写 apache/kvrocks，镜像列表是 apache/kvrocks:latest
        #    ⇒ 名字比对不匹配 ⇒ 业务镜像被误判成孤儿镜像（实机命中过 kvrocks）
        ps_out_plain = (
            "madrays/trackferry\n"
            "openlistteam/openlist\n"
            "ghcr.io/szemeng76/lunatv\n"
            "apache/kvrocks\n"
        )
        with open(fake_docker, "w") as f:
            f.write(
                "#!/bin/bash\n"
                "# ⚠️ `docker ps --no-trunc` 给完整 sha256；不带时给名字（省略 :latest）\n"
                'if [ "$1" = "ps" ]; then\n'
                '  case " $* " in *" --no-trunc "*) cat <<\'EOF\'\n%sEOF\n;;'
                ' *) cat <<\'EOF\'\n%sEOF\n;; esac\n'
                "  exit 0\n"
                "fi\n"
                'if [ "$1" = "images" ]; then cat <<\'EOF\'\n%sEOF\nexit 0; fi\n'
                'if [ "$1" = "volume" ]; then exit 0; fi\n'
                'if [ "$1" = "system" ]; then echo "Build Cache  0  0  0B  0B"; exit 0; fi\n'
                'if [ "$1" = "version" ]; then echo "28.5.2"; exit 0; fi\n'
                "exit 0\n" % (ps_out, ps_out_plain, images_out)
            )
        os.chmod(fake_docker, 0o755)

        orig_docker_cli = C.docker_cli
        orig_run_cmd = C.run_cmd
        try:
            C.docker_cli = lambda: fake_docker
            # run_cmd 走真实 subprocess，脚本已 mock 好输出
            C.run_cmd = orig_run_cmd
            items = C.scan_docker()
        finally:
            C.docker_cli = orig_docker_cli
            C.run_cmd = orig_run_cmd

        by_img = {}
        for it in items:
            if it["kind"] == "docker_dangling_image":
                by_img[it["path"]] = it
        # postgres:15 无容器引用 ⇒ 必须命中
        check("孤儿镜像 postgres:15 被识别为悬空镜像",
              "image:fa54b64892b3" in by_img, list(by_img))
        # 被容器引用的镜像 ⇒ 不能命中
        check("被容器引用的 trackferry 不算悬空",
              not any("bdd6fd4d1bd3" in p for p in by_img), list(by_img))
        check("被容器引用的 lunatv 不算悬空",
              not any("15f589bb3163" in p for p in by_img), list(by_img))
        check("被容器引用的 kvrocks 不算悬空",
              not any("2b7ba0e441f7" in p for p in by_img), list(by_img))
        # 无 tag 的悬空层镜像 ⇒ 也必须命中
        check("无 tag 悬空层镜像被识别",
              "image:deadbeefdead" in by_img, list(by_img))
        check("悬空镜像项均为 safe 且默认勾选",
              all(by_img[p]["risk"] == "safe" for p in by_img), by_img)

        # --- 回归：`docker ps` 不带 --no-trunc（名字省略 :latest）时不能误报 ---
        # ⚠️ 实机事故：kvrocks（业务容器 lunatv-kvrocks 在用）被扫成「悬空镜像」
        #    根因：ps 给 apache/kvrocks，images 给 apache/kvrocks:latest ⇒ 名字不匹配
        fake_docker2 = os.path.join(fake_bin, "docker_plain")
        with open(fake_docker2, "w") as f:
            f.write(
                "#!/bin/bash\n"
                'if [ "$1" = "ps" ]; then cat <<\'EOF\'\n%sEOF\nexit 0; fi\n'
                'if [ "$1" = "images" ]; then cat <<\'EOF\'\n%sEOF\nexit 0; fi\n'
                'if [ "$1" = "volume" ]; then exit 0; fi\n'
                'if [ "$1" = "system" ]; then echo "Build Cache  0  0  0B  0B"; exit 0; fi\n'
                'if [ "$1" = "version" ]; then echo "28.5.2"; exit 0; fi\n'
                "exit 0\n" % (ps_out_plain, images_out)
            )
        os.chmod(fake_docker2, 0o755)
        try:
            C.docker_cli = lambda: fake_docker2
            items2 = C.scan_docker()
        finally:
            C.docker_cli = orig_docker_cli

        by_img2 = {i["path"]: i for i in items2
                   if i["kind"] == "docker_dangling_image"}
        check("[回归] ps 省略 :latest 时 kvrocks 不被误判为悬空",
              not any("2b7ba0e441f7" in p for p in by_img2), list(by_img2))
        check("[回归] ps 省略 :latest 时 trackferry 不被误判为悬空",
              not any("bdd6fd4d1bd3" in p for p in by_img2), list(by_img2))
        check("[回归] ps 省略 :latest 时真孤儿 postgres:15 仍被命中",
              "image:fa54b64892b3" in by_img2, list(by_img2))

        # ---------------------------------------------------------------
        # [L] Docker 各 kind 必须**独立扫描器**（v1.2.26 实机事故回归）
        #
        # ⚠️ 实机事故：870+ 个悬空卷的 inspect+du 跑不完 ⇒ 30 秒超时
        #    ⇒ errors 里出现 {"kind":"docker_dangling_image","error":"扫描超时"}
        #    ⇒ **整组 Docker 结果全丢**（镜像/容器/日志/构建缓存一个都没出来）。
        # ⇒ 根因：5 个 docker kind 共用同一个 scan_docker()，共用一份超时预算。
        # ⇒ 修复：每个 kind 一个独立扫描器，各跑各的。
        # ---------------------------------------------------------------
        section("[L] Docker 各 kind 独立扫描器（整组超时事故回归）")
        docker_kinds = ["docker_dangling_image", "docker_dangling_volume",
                        "docker_build_cache", "docker_stopped", "docker_logs"]
        for k in docker_kinds:
            fns = C.SCANNERS.get(k) or []
            check("%s 有独立扫描器（不共用 scan_docker）" % k,
                  bool(fns) and C.scan_docker not in fns, fns)
        check("五个 docker kind 的扫描器互不相同",
              len({id(fns[0]) for k in docker_kinds
                   for fns in [C.SCANNERS.get(k) or []]}) == 5,
              {k: (C.SCANNERS.get(k) or [None])[0] for k in docker_kinds})
        check("悬空卷超时给足（≥120 秒，否则 875 个卷跑不完）",
              C.KIND_TIMEOUT.get("docker_dangling_volume", 0) >= 120,
              C.KIND_TIMEOUT.get("docker_dangling_volume"))
        check("镜像扫描超时收紧（≤30 秒，它只需 2 条 docker 命令）",
              C.KIND_TIMEOUT.get("docker_dangling_image", 999) <= 30,
              C.KIND_TIMEOUT.get("docker_dangling_image"))

        # --- 批量卷大小解析（system df -v 的 Local Volumes 段）---
        dfv = (
            "Images space usage:\n"
            "REPOSITORY   TAG   IMAGE ID   CREATED   SIZE\n"
            "\n"
            "Local Volumes space usage:\n"
            "\n"
            "VOLUME NAME     LINKS     SIZE\n"
            "volA            0         1.5MB\n"
            "volB            0         0B\n"
            "volC            1         2GB\n"
            "\n"
            "Build cache usage: 0B\n"
            "\n"
            "CACHE ID   CACHE TYPE   SIZE   CREATED   LAST USED   USAGE   SHARED\n"
        )
        # 直接用假的 run_cmd 验证解析逻辑
        # ⚠️ argv[0] 是 docker 可执行文件路径 ⇒ 判定要看 argv[1:3]
        orig_rc = C.run_cmd
        try:
            C.run_cmd = lambda argv, timeout=10: (
                (0, dfv, "") if (len(argv) > 2 and argv[1] == "system"
                                 and argv[2] == "df") else (1, "", ""))
            got = C._docker_volume_sizes_batch(["volA", "volB"])
        finally:
            C.run_cmd = orig_rc
        check("system df -v 卷大小解析：volA=1.5MB",
              got.get("volA") == int(1.5 * 1024 * 1024), got)
        check("system df -v 卷大小解析：volB=0", got.get("volB") == 0, got)
        check("system df -v 解析不到的不给默认值",
              "volZZ" not in got, got)

    finally:
        shutil.rmtree(VOL, ignore_errors=True)

    # -----------------------------------------------------------------------
    # [M] 前端「全选」能力（v1.2.29 新增）
    #
    # ★★ 为什么必须做**行为级**断言（而不是静态文本断言）：
    #   全选是**安全关键**行为 —— 一旦误把 caution 项也勾上，
    #   用户点一次「确认清理」就永久删掉 880+ 个数据卷（实机 937 项里 914 项 caution）。
    #   ⇒ 必须真跑 cleanup.js，断言「全选后 caution 项仍全部未勾」。
    #
    # 做法：Node + 最小 DOM 桩加载**真实的** app/ui/static/js/cleanup.js，
    #   通过 window.FnHubCleanup._test 驱动全选（见 verify/cleanup_select_all_harness.js）。
    # -----------------------------------------------------------------------
    section("[M] 前端全选能力（行为级：只勾 safe，绝不碰 caution）")
    harness = os.path.join(ROOT, "verify", "cleanup_select_all_harness.js")
    # ★ v1.2.33：新增「选择语义」行为级探针（本类 vs 全局作用域 / 取消语义 / 不弹 prompt）
    harness2 = os.path.join(ROOT, "verify", "cleanup_select_semantics_harness.js")
    js = os.path.join(UI, "static", "js", "cleanup.js")

    if not shutil.which("node"):
        check("Node 可用（用于跑前端行为级探针）", False, "node 不在 PATH")
    else:
        for tag, hpath in (("前端全选", harness), ("选择语义", harness2)):
            try:
                proc = subprocess.run(["node", hpath, js],
                                      capture_output=True, text=True, timeout=60)
                out = proc.stdout or ""
                # 逐条把 harness 的 ✓ / ✗ 搬进本探针的计数
                for line in out.splitlines():
                    line = line.strip()
                    if line.startswith("✓ "):
                        check(tag + " · " + line[2:].strip(), True)
                    elif line.startswith("✗ "):
                        check(tag + " · " + line[2:].strip(), False, "harness 失败")
                # ★ 判定用 returncode 为主判据（harness 失败时 exit 1）；
                #   末行文案各 harness 不同（「通过 N / 失败 0」vs「通过」），
                #   用 endswith("通过") 会误判 ⇒ 只做辅助校验
                check(tag + " harness 全部通过",
                      proc.returncode == 0 and ("失败 0" in out or out.strip().endswith("通过")),
                      (proc.stderr or "")[-300:])
            except Exception as exc:
                check(tag + " harness 执行", False, repr(exc))

    # 静态断言：HTML/CSS/JS 三处都必须有对应结构（防「只改了 JS 忘了改 HTML」）
    idx = os.path.join(UI, "index.html")
    html = open(idx, encoding="utf-8").read()
    check("index.html 有全选工具条容器 #cleanupBulk", 'id="cleanupBulk"' in html)
    check("index.html 有计数元素 #clBulkCount", 'id="clBulkCount"' in html)
    # ★ v1.2.33：按钮组重新划分 ⇒ 断言新结构（旧的 #clBulkThis 复选框已移除）
    check("index.html 有本类按钮组容器 #clBulkCurrent", 'id="clBulkCurrent"' in html)
    check("index.html 有全局按钮组容器 #clBulkGlobal", 'id="clBulkGlobal"' in html)
    check("index.html 有本类全选按钮 #btnCleanupSelectCurrent",
          'id="btnCleanupSelectCurrent"' in html)
    check("index.html 有本类安全项按钮 #btnCleanupSelectCurrentSafe",
          'id="btnCleanupSelectCurrentSafe"' in html)
    check("index.html 有全局全选按钮 #btnCleanupSelectAll",
          'id="btnCleanupSelectAll"' in html)
    check("★ 旧的 #clBulkThis 复选框已移除（v1.2.33）",
          'id="clBulkThis"' not in html)
    check("★ 旧的 caution 全选按钮已移除（v1.2.33）",
          'id="btnCleanupSelectCautionThis"' not in html and
          'id="btnCleanupSelectAllCaution"' not in html)
    # ★ v1.2.34：全局按钮挪到标签行右侧 ⇒ #clBulkGlobal 是 #cleanupToolbar 的子节点，
    #   而 #cleanupBulk（按钮行）已移出工具条、独立成第二行。
    # ⚠️ 用**区间判定**而不是正则 `.*?</div>\s*<div`：
    #   正则里的 `</div>` 会先撞上 #clBulkGlobal 内层的 </div> ⇒ 误判。
    #   结束锚点用「下一个 <div class="cl-bulk"」—— 它正好是工具条的下一个兄弟。
    m_tb = re.search(r'id="cleanupToolbar"[^>]*>', html)
    tb_body = None
    if m_tb:
        rest = html[m_tb.end():]
        m_end = re.search(r'<div class="cl-bulk" id="cleanupBulk"', rest)
        if m_end:
            tb_body = rest[:m_end.start()]
    check("★ v1.2.34：全局按钮组 #clBulkGlobal 在 #cleanupToolbar 内（标签行右侧）",
          tb_body is not None and 'id="clBulkGlobal"' in tb_body)
    check("★ v1.2.34：按钮行 #cleanupBulk 已**移出** #cleanupToolbar（独立第二行）",
          tb_body is not None and 'id="cleanupBulk"' not in tb_body)
    check("★ v1.2.34：按钮行容器带 .cl-bulk（不再嵌在工具条里）",
          re.search(r'<div class="cl-bulk" id="cleanupBulk"', html) is not None)

    css = open(os.path.join(UI, "static", "css", "app.css"), encoding="utf-8").read()
    check("app.css 有 .cl-bulk 工具条样式", ".cl-bulk {" in css)
    check("★ v1.2.34：app.css 有 .cl-bulk-global（全局按钮组）",
          ".cl-bulk-global {" in css)
    check("★ v1.2.34：.cl-bulk-global[hidden] 显式声明（display:flex 会盖掉 UA 规则）",
          ".cl-bulk-global[hidden]" in css)

    js_src = open(js, encoding="utf-8").read()
    check("cleanup.js 实现 selectAllSafe", "function selectAllSafe" in js_src)
    check("cleanup.js 实现 renderBulk", "function renderBulk" in js_src)
    check("cleanup.js 的全选只筛 safe（用 risk !== 'caution'）",
          "risk !== 'caution'" in js_src)
    check("cleanup.js 暴露 _test 供行为级探针驱动",
          "_test:" in js_src)
    # ★ v1.2.34：安全项按钮的取消态
    check("★ v1.2.34：cleanup.js 实现 unselectCurrentSafe（撤销本类安全项）",
          "function unselectCurrentSafe" in js_src)
    check("★ v1.2.34：安全项按钮有取消态文案「取消选择所有安全项」",
          "取消选择所有安全项" in js_src)
    check("★ v1.2.34：安全项按钮默认文案「选中所有安全项」",
          "选中所有安全项" in js_src)

    # -----------------------------------------------------------------------
    # [N] 前端「全选」能力 —— 浏览器级端到端交互验证
    #
    # ★ 为什么 harness（Node + DOM 桩）还不够？
    #   harness 验的是**函数级**行为；这一层验的是**真实点击 → 真实 DOM 状态**
    #   ⇒ 能抓到「事件没绑上」「按钮 hidden 逻辑写反」「切换分类后勾选丢失」
    #     「计数口径不对」这类只有真点击才暴露的问题。
    #
    # ★ 用合成数据（按实机真实形态：safe 分散在 4 个分类）——
    #   只有 safe 分散，才能验证「跨分类全选」与「取消本类不影响别的分类」。
    # -----------------------------------------------------------------------
    section("[N] 前端全选能力（浏览器级：真实点击 → 真实 DOM 状态）")
    ui_probe = os.path.join(ROOT, "verify", "cleanup_select_all_ui.py")
    if not shutil.which("python3"):
        check("python3 可用（用于跑浏览器级探针）", False, "python3 不在 PATH")
    else:
        try:
            proc = subprocess.run([sys.executable, ui_probe],
                                  capture_output=True, text=True, timeout=300)
            out = proc.stdout or ""
            for line in out.splitlines():
                line = line.strip()
                if line.startswith("✓ "):
                    check("前端全选(UI) · " + line[2:].strip(), True)
                elif line.startswith("✗ "):
                    check("前端全选(UI) · " + line[2:].strip(), False, "UI 探针失败")
            check("前端全选(UI) 探针全部通过",
                  proc.returncode == 0 and "全部通过" in out,
                  (proc.stderr or "")[-400:])
        except Exception as exc:
            check("前端全选(UI) 探针执行", False, repr(exc))

    print("\n" + "=" * 60)
    print("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAIL: %s" % f)
        return 1
    print("全部通过 ✅")
    return 0


def snapshot(root):
    """目录树快照（路径 -> (类型, 大小)）。用于验证「扫描不改盘」。"""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            p = os.path.join(dirpath, d)
            out[p] = ("dir", 0)
        for f in filenames:
            p = os.path.join(dirpath, f)
            try:
                out[p] = ("file", os.path.getsize(p))
            except OSError:
                out[p] = ("file", -1)
    return out


if __name__ == "__main__":
    sys.exit(main())
