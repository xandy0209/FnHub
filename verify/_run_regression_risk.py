#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.39 分级回归跑批器（**不跑全量** —— 按老板反馈的教训）。

★ 背景（老板 2026-12-12 反馈）：
    「我就修改一些文本的颜色，为什么搞了这么久？」
    ⇒ 全量回归（122 探针 × 2 遍基线对比 ≈ 28 分钟）对**小改动**是巨大浪费。
    ⇒ 本轮定案：**按风险分级**。

★ 本次改动的风险面（app/ui/fnhub_server.py，**仅路由层**）：
    · `_normalize_api_path`（新增）
    · `_maybe_api_local` 改用归一路径
    · `_handle_cleanup_kinds` 补 return True
    · `_response_sent` 结构性护栏（_send / handle_one_request / _run_cgi）
    · CGI 熔断闸门
    · 请求溯源日志（默认关）

★ 分级：
    L1 必跑 —— 直接覆盖改动面的探针（cleanup 全家 + 新增路由探针）
    L2 需跑 —— 依赖服务端 HTTP 行为的探针（docker api / monitor / restart）
    L3 抽查 —— 与服务端有交集但耦合较弱的（抽 8 个）
    ✗ 跳过 —— 纯前端 UI 渲染探针（本次改动不碰前端）：

跑法：python3 verify/_run_regression_risk.py [--level L1|L2|L3|all]
"""
import re
import subprocess
import sys
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"

L1 = [
    "probe_api_route_normalize",     # ★ 本轮新增
    "probe_cleanup_module",
    "probe_cleanup_new_kinds",
    "probe_cleanup_toolbar_ui",
    "probe_cleanup_batch_ui",
    "probe_cleanup_result_color",
    "cleanup_select_all_ui",
    # v1.2.40 新增：Fn在线影视插件卡片（路由分派 + 前端渲染）
    "probe_fnm_route_fork",
    "probe_fnm_card_ui",
    # v1.2.41 新增：升级后个性化配置自动下发（REQUEST_URI 根因）
    "probe_post_upgrade_apply",
        # v1.2.42 新增：升级后 Docker 桌面壳丢失（fpk 副本不随卸载删除）
        "probe_shell_fpk_persist",
        # v1.2.43 新增：升级后壳恢复的第二层根因
        #   （副本自删 / 两路并发重发 / 老版本壳无副本可重发）
        "probe_shell_upgrade_recovery",
    # v1.2.42 新增：版本监测的 CDN 缓存短路（多源取最大版本号）
    "probe_version_cache_stale",
    # v1.2.45 新增：自动更新「卸载了没装上」⇒ 应用从列表消失
    #   （fpk 落 /tmp 被 appcenter 上传通道忽略 + 无预检闸门 + 无回滚）
    "probe_auto_update_install",
    # v1.2.46 新增：个性化设置 + 主题库卡片化（主题库并入个性化设置页，
    #   两张卡片默认收起、折叠/展开、嵌套面板激活）
    "probe_personalize_cards",
    "probe_card_fold",
    "probe_tools_tab_regression",
    # v1.2.47 新增：apply_index_html 在 nginx 重建空窗期失败
    #   （升级后除登录页外个性化全部不生效的根因 + 静默失败假绿）
    "probe_apply_index_html_blank",
    # v1.2.48 新增：次生缺陷四件套
    #   （指纹降级覆盖带 ?v= 标签 / 裸标签重复插入 /
    #    --verify-only 覆盖还原统计 / 68MB .restoring 备份残留）
    "probe_fingerprint_fallback",
    # v1.2.49 新增：nginx 异步重建用**旧快照覆盖 www/** 的竞态
    #   （这才是「升级后除了登录页外个性化全废」的真正机制）
    "probe_rebuild_overwrite_race",
    # v1.2.50 新增：包内前后端版本号打架
    #   （前端读 manifest 注入的版本、后端读自己的常量 ⇒ 两个版本号）
    "probe_version_consistency",
    # v1.2.52 新增：自动更新「下载到了 API 端点而不是安装包」
    #   （GitHub Release API 顶层 url 字段污染 ⇒ 下载到 6435 字节 JSON
    #    ⇒ 校验失败 ⇒ 界面反复回到「发现新版本」横幅）
    "probe_update_url_source",
    # v1.2.53 新增：改名改造（fnstyle → fnhub）
    #   （包名/share 名/网关前缀全改 ⇒ 数据成孤儿；且「已存在于用户环境的
    #    旧标识」必须保留 + 双读双认，否则旧壳打不开、旧数据失联）
    "probe_rename_fnhub",
]

L2 = [
    "probe_docker_desktop_api",
    "probe_fnhub_cpu_refresh",
    "probe_monitor_audit",
    "probe_monitor_deep",
    "probe_restart_recover",
]

L3 = [
    "probe_base",
    "probe_overview",
    "probe_chart_live",
    "probe_drawer_scroll",
    "probe_drawer_tariff",
    "probe_core_tiles",
    "probe_login_defaults",
    "probe_docker_port_extract",
]


def run_one(name):
    path = "%s/verify/%s.py" % (ROOT, name)
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, path], capture_output=True,
                           text=True, timeout=300, cwd=ROOT)
        out = p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        return {"name": name, "status": "TIMEOUT", "dt": time.time() - t0,
                "detail": "超过 300 秒"}
    # ★ 各探针的结尾格式**不统一**，需兼容多种（v1.2.39 踩过：
    #   「通过 N 项，失败 N 项」/「通过 N / 失败 N」/「N / N 通过」
    # ⚠️ 「N / N 通过」里的**第二个数是总数不是失败数** ⇒ 单独处理，
    #    不能套进 (npass, nfail) 的通用分支（否则 59/59 会被判成 59 失败）。
    npass = nfail = -1
    fmt = None
    for pat, kind in (
        (r"通过 (\d+) 项，失败 (\d+) 项", "pair"),
        (r"通过 (\d+) / 失败 (\d+)", "pair"),
        (r"(\d+) / (\d+) 通过", "ratio"),
    ):
        m = re.search(pat, out)
        if m:
            npass = int(m.group(1))
            if kind == "pair":
                nfail = int(m.group(2))
            else:
                total = int(m.group(2))
                nfail = total - npass
            fmt = kind
            break
    fails = re.findall(r"^  \[FAIL\] (.+)$", out, re.M)
    if npass < 0:
        status = "ERROR"
        detail = (out[-300:] or "").replace("\n", " | ")
    elif nfail == 0:
        status = "PASS"
        detail = "%d 项通过" % npass
    else:
        status = "FAIL"
        detail = "; ".join(fails[:5])
    return {"name": name, "status": status, "dt": time.time() - t0,
            "npass": npass, "nfail": nfail, "detail": detail}


def main():
    level = "L1"
    if "--level" in sys.argv:
        level = sys.argv[sys.argv.index("--level") + 1]
    groups = {"L1": L1, "L2": L2, "L3": L3}
    if level == "all":
        todo = L1 + L2 + L3
    else:
        todo = groups.get(level, L1)

    print("=" * 74)
    print("v1.2.39 分级回归 · 等级 %s · %d 个探针" % (level, len(todo)))
    print("=" * 74)
    results = []
    for i, name in enumerate(todo, 1):
        print("[%d/%d] %-34s " % (i, len(todo), name), end="", flush=True)
        r = run_one(name)
        results.append(r)
        print("%-7s %5.1fs  %s" % (r["status"], r["dt"], r["detail"][:110]))

    print("\n" + "=" * 74)
    npass = sum(1 for r in results if r["status"] == "PASS")
    nfail = sum(1 for r in results if r["status"] == "FAIL")
    nother = len(results) - npass - nfail
    print("汇总：PASS %d / FAIL %d / 其他 %d" % (npass, nfail, nother))
    for r in results:
        if r["status"] != "PASS":
            print("  [%s] %s —— %s" % (r["status"], r["name"], r["detail"][:300]))
    print("=" * 74)
    sys.exit(1 if nfail else 0)


if __name__ == "__main__":
    main()
