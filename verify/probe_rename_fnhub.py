#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probe_rename_fnhub.py —— v1.2.53 改名改造的行为级回归探针

★★★ 本探针的定位
   改名（fnstyle → fnhub）是一次**全仓标识替换**，最容易出的不是「改漏」，
   而是「改过头」和「改错语义」：
     ① 改漏 ⇒ 某个路径还是旧名 ⇒ 幽灵 bug（最难查）
     ② 改过头 ⇒ 把**老板系统里已存在**的标识也改了 ⇒ 旧数据/旧脚本失联
     ③ 改错语义 ⇒ 同名替换但**语义不同**（如配置文件改名 vs 同名复制）

⇒ 所以断言必须**行为级**：真跑、真建目录、真写文件、真读回，
   而不是查源码里有没有某个字符串。

★ 断言分组
   A 组：标识一致性（包名 / share 名 / 网关前缀 / 环境变量 全仓同源）
   B 组：★ 兼容保留清单（旧标识必须仍在，且成对出现）
   C 组：★ 数据迁移行为（真造旧目录 ⇒ 跑迁移 ⇒ 验产物 + 幂等 + 不覆盖）
   D 组：★ Docker labels 双读（旧标签容器仍能解析出新语义）
   E 组：★ 注入脚本源名与注入名一致（改名最易漏的一条）
   F 组：★ 卸载还原双认（新旧脚本名都被中和）
   G 组：★ 变异测试（把双读改回单读 ⇒ 必须判红，防假绿）

用法：
    python3 verify/probe_rename_fnhub.py
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
CMD = os.path.join(ROOT, "cmd")

PASS, FAIL = [], []
_t0 = time.time()


def ok(name, detail=""):
    PASS.append(name)
    print("  ✅ %-58s %s" % (name, detail))


def bad(name, detail=""):
    FAIL.append((name, detail))
    print("  ❌ %-58s %s" % (name, detail))


def read(rel):
    with io.open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def check(name, cond, detail=""):
    if cond:
        ok(name, detail)
    else:
        bad(name, detail)
    return bool(cond)


# ════════════════════════════════════════════════════════════════════
# A 组：标识一致性
# ════════════════════════════════════════════════════════════════════
def group_a():
    print("\n=== A 组：标识一致性（包名 / share / 网关 / 环境变量 同源）===")

    # A1 manifest appname
    man = read("manifest")
    m = re.search(r"^appname\s*=\s*(\S+)", man, re.M)
    check("A1 manifest appname = fnhub", m and m.group(1) == "fnhub",
          m.group(1) if m else "未找到")

    # A2 display_name
    m = re.search(r"^display_name\s*=\s*(\S+)", man, re.M)
    check("A2 manifest display_name = FnHub", m and m.group(1) == "FnHub",
          m.group(1) if m else "未找到")

    # A3 desktop_applaunchname 必须与 app/ui/config 的 key 一致
    m = re.search(r"^desktop_applaunchname\s*=\s*(\S+)", man, re.M)
    cfg = read("app/ui/config")
    cm = re.search(r'"(\w+\.main)"\s*:', cfg)
    check("A3 desktop_applaunchname 与 ui/config 的 key 同源",
          m and cm and m.group(1) == cm.group(1),
          "%s vs %s" % (m.group(1) if m else "?", cm.group(1) if cm else "?"))

    # A4 data-share share 名
    res = json.loads(read("config/resource"))
    names = [s.get("name") for s in res.get("data-share", {}).get("shares", [])]
    check("A4 config/resource share 名 = fnhub", names == ["fnhub"], str(names))

    # A5 privilege 用户名/组名
    priv = json.loads(read("config/privilege"))
    check("A5 config/privilege username/groupname = fnhub",
          priv.get("username") == "fnhub" and priv.get("groupname") == "fnhub",
          "%s/%s" % (priv.get("username"), priv.get("groupname")))

    # A6 网关前缀：ui/config 与 cmd/main 的 APP_NAME 必须一致
    gp = re.search(r'"gatewayPrefix"\s*:\s*"([^"]+)"', cfg)
    cmain = read("cmd/main")
    am = re.search(r'^APP_NAME="([^"]+)"', cmain, re.M)
    check("A6 gatewayPrefix == /app/<APP_NAME>",
          gp and am and gp.group(1) == "/app/" + am.group(1),
          "%s vs /app/%s" % (gp.group(1) if gp else "?", am.group(1) if am else "?"))

    # A7 网关 socket 名：ui/config 的 gatewaySocket 必须与 cmd/main 里 socket 文件名一致
    gs = re.search(r'"gatewaySocket"\s*:\s*"([^"]+)"', cfg)
    sm = re.findall(r'\$\{APP_ROOT\}/(fn\S+\.sock)', cmain)
    check("A7 gatewaySocket 与 cmd/main 的 socket 文件名一致",
          gs and sm and gs.group(1) in sm,
          "%s vs %s" % (gs.group(1) if gs else "?", set(sm)))

    # A8 环境变量：cmd/main 导出的 FNHUB_* 必须被后端读取
    srv = read("app/ui/fnhub_server.py")
    for var in ("FNHUB_PORT", "FNHUB_UI_DIR", "FNHUB_SERVER_LOG",
                "FNHUB_SOCKET", "FNHUB_GATEWAY_PREFIX"):
        check("A8 cmd/main 导出 %s" % var,
              ("export %s=" % var) in cmain and var in srv,
              "main=%s server=%s" % (("export %s=" % var) in cmain, var in srv))

    # A9 cmd/main 的 SERVER 指向的文件必须真实存在
    sm = re.search(r'^SERVER="\$\{UI_DIR\}/([^"]+)"', cmain, re.M)
    check("A9 cmd/main 的 SERVER 文件存在",
          sm and os.path.isfile(os.path.join(UI, sm.group(1))),
          sm.group(1) if sm else "?")

    # A10 后端 CGI 前缀与 ui/config 的 url 前缀同源
    cp = re.search(r'^CGI_PREFIX\s*=\s*"([^"]+)"', srv, re.M)
    up = re.search(r'"url"\s*:\s*"([^"]+)"', cfg)
    check("A10 后端 CGI_PREFIX 与 ui/config url 同源",
          cp and up and up.group(1).rstrip("/").endswith(cp.group(1).split("/")[-2]),
          "%s vs %s" % (cp.group(1) if cp else "?", up.group(1) if up else "?"))

    # A11 fnm_plugin 排除自家壳的前缀必须与 docker_desktop 的 PKG_PREFIX 一致
    dd = read("app/ui/docker_desktop.py")
    pp = re.search(r'^PKG_PREFIX\s*=\s*"([^"]+)"', dd, re.M)
    fnm = read("app/ui/fnm_plugin.py")
    like = re.search(r"app_name NOT LIKE '([^']+)'", fnm)
    # ⚠️ fnm_plugin 排除的是「所有 fnhub 前缀的行」，比 PKG_PREFIX 更宽 ——
    #    这才是对的：自家壳（fnhub-dk-*）与本包（fnhub）都要排除。
    #    ⇒ 断言方向：LIKE 前缀必须**覆盖** PKG_PREFIX。
    check("A11 fnm_plugin 排除前缀覆盖 PKG_PREFIX",
          pp and like and pp.group(1).startswith(like.group(1).rstrip("%")),
          "%s vs %s" % (like.group(1) if like else "?", pp.group(1) if pp else "?"))

    # A12 app/ui/config 里的 title 与 manifest display_name 同源
    tm = re.search(r'"title"\s*:\s*"([^"]+)"', cfg)
    dm = re.search(r"^display_name\s*=\s*(\S+)", man, re.M)
    check("A12 ui/config title == manifest display_name",
          tm and dm and tm.group(1) == dm.group(1),
          "%s vs %s" % (tm.group(1) if tm else "?", dm.group(1) if dm else "?"))


# ════════════════════════════════════════════════════════════════════
# B 组：兼容保留清单
# ════════════════════════════════════════════════════════════════════
def group_b():
    print("\n=== B 组：★ 兼容保留清单（旧标识必须仍在）===")

    # ★ v1.2.54 方案 B：注入脚本名**彻底改名**
    #   v1.2.53 是「源名保持旧名」；v1.2.54 走彻底路线 ⇒ 源名 = 注入名 = 新名。
    for name in ("fnhub-login.js", "fnhub-runtime.js"):
        p = os.path.join(UI, "static", "js", name)
        check("B1 注入脚本源文件已改新名: %s" % name, os.path.isfile(p), p)
    for name in ("fnstyle-login.js", "fnstyle-runtime.js"):
        p = os.path.join(UI, "static", "js", name)
        check("B1b 旧名源文件已消失: %s" % name, not os.path.exists(p), p)

    cgi = read("app/ui/index.cgi")
    for name in ("fnhub-login.js", "fnhub-runtime.js"):
        check("B2 index.cgi 按新名取注入源", name in cgi, name)
    # ★ 方案 B：index.cgi 必须**剥离旧名标签 + 清理旧名文件**
    check("B2b index.cgi 剥离旧名标签", "legacy_src" in cgi and "fnstyle-runtime.js" in cgi)
    check("B2c index.cgi 有 cleanup_legacy_runtime 清理函数",
          "cleanup_legacy_runtime" in cgi)

    # 双认：restore_system / restore_deferred 都要认新旧
    rs = read("cmd/restore_system.py")
    rd = read("cmd/restore_deferred.sh")
    check("B3 restore_system.py 认新旧注入脚本名",
          "fnhub-login.js" in rs and "fnstyle-login.js" in rs
          and "fnhub-runtime.js" in rs and "fnstyle-runtime.js" in rs)
    check("B4 restore_deferred.sh 认新旧注入脚本名",
          "fnhub-login.js" in rd and "fnstyle-login.js" in rd
          and "fnhub-runtime.js" in rd and "fnstyle-runtime.js" in rd)

    # NOOP 标记与中和标记（老板系统里已写入的旧文件必须能被认出）
    check("B5 __FNSTYLE_RESTORED_NOOP__ 标记保留",
          "__FNSTYLE_RESTORED_NOOP__" in rs and "__FNSTYLE_RESTORED_NOOP__" in rd)
    check("B6 __fnstyleDisabled 中和标记保留",
          "__fnstyleDisabled" in rs and "__fnstyleDisabled" in rd)

    # localStorage / DOM 键
    for tok in ("fnstyle_wallpaper", "fnstyle-login-bg", "fnstyle-login-style"):
        check("B7 保留 localStorage/DOM 键 %s" % tok,
              tok in rs or tok in rd or tok in read("app/ui/static/js/fnhub-login.js")
              or tok in read("app/ui/static/js/fnhub-runtime.js"))

    # Docker labels 双读
    dd = read("app/ui/docker_desktop.py")
    for tok in ("fnstyle.mode", "fnstyle.port", "fnstyle.title",
                "fnstyle.path", "fnstyle.external"):
        check("B8 保留 Docker label %s" % tok, tok in dd)

    # ★★ v1.2.55：GitHub 仓库地址**已改名** Fnstyle → FnHub
    #   （老板 2026-12-14 拍板「github 项目的名称也同步修改」）
    #   ⚠️ 语义翻转 ⇒ 断言必须与实现同源（规则 112）：
    #     旧断言是「仓库地址保留旧名」⇒ 现在必须断言「已是新名」。
    n_new = sum(read(r).count("xandy0209/FnHub")
                for r in ("app/ui/index.cgi", "app/ui/fnhub_server.py",
                          "verify/probe_update_url_source.py"))
    check("B9 ★ GitHub 仓库地址已改为 xandy0209/FnHub",
          n_new > 0, "%d 处" % n_new)
    n_old = sum(read(r).count("xandy0209/Fnstyle")
                for r in ("app/ui/index.cgi", "app/ui/fnhub_server.py",
                          "verify/probe_update_url_source.py"))
    check("B9b ★ 源码里不再残留旧仓库地址 xandy0209/Fnstyle",
          n_old == 0, "残留 %d 处" % n_old)
    check("B10 仓库地址未被误改成 Fnhub（大小写混写禁用）",
          "xandy0209/Fnhub" not in read("app/ui/index.cgi"))

    # systemd 单元名（旧残留单元必须仍能被识别）
    for f in ("cmd/install_callback", "cmd/uninstall_callback",
              "cmd/upgrade_callback"):
        check("B11 %s 仍识别旧 systemd 单元 fnstyle-server.service" % f,
              "fnstyle-server.service" in read(f))


# ════════════════════════════════════════════════════════════════════
# C 组：★ 数据迁移行为（真跑）
# ════════════════════════════════════════════════════════════════════
def group_c():
    print("\n=== C 组：★ 数据迁移行为（真造目录 ⇒ 真跑 ⇒ 验产物）===")

    # 隔离环境：把模块的 share 根指到临时目录
    tmp = tempfile.mkdtemp(prefix="fnhub_migrate_")
    old_root = os.path.join(tmp, "vol1", "@appshare", "fnstyle")
    new_root = os.path.join(tmp, "vol1", "@appshare", "fnhub")
    old_desk = os.path.join(old_root, "deskdata")
    new_desk = os.path.join(new_root, "deskdata")
    os.makedirs(os.path.join(old_desk, "themes"))
    os.makedirs(os.path.join(old_desk, "upload"))
    os.makedirs(os.path.join(old_desk, "fnstyle"))

    # 老配置：内容里带旧路径
    old_cfg = {
        "appTitle": "老板的标题",
        "desktopWallpaper": "/deskdata/fnstyle/desktopWallpaper.jpg",
        "loginLogo": "/deskdata/fnstyle/loginLogo.png",
    }
    with io.open(os.path.join(old_desk, "fnstyle.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(old_cfg, ensure_ascii=False, indent=2))
    with io.open(os.path.join(old_desk, "theme.json"), "w", encoding="utf-8") as f:
        f.write('{"themes":[{"id":"t1"}]}')
    with io.open(os.path.join(old_desk, "desktopWallpaper.jpg"), "wb") as f:
        f.write(b"\xff\xd8\xff\xe0FAKEJPEG")
    with io.open(os.path.join(old_desk, "fnstyle", "loginLogo.png"), "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\nFAKE")
    with io.open(os.path.join(old_desk, "themes", "a.json"), "w", encoding="utf-8") as f:
        f.write("{}")

    sys.path.insert(0, UI)
    import fnhub_paths as hp

    # 把 share 根劫持到临时目录
    orig_share_root = hp._share_root
    hp._share_root = lambda name: (
        [old_root] if name == hp.LEGACY_APP_NAME else
        [new_root] if name == hp.APP_NAME else [])

    try:
        moved = hp.migrate_legacy_data(verbose=False)
        check("C1 迁移返回非空清单", len(moved) > 0, "%d 项" % len(moved))

        # C2 ★ 主配置**改名**落地（不是同名复制！）
        check("C2 主配置改名为 fnhub.json",
              os.path.isfile(os.path.join(new_desk, "fnhub.json")),
              new_desk)
        check("C3 旧名文件未被搬成同名 fnstyle.json",
              not os.path.isfile(os.path.join(new_desk, "fnstyle.json")))

        # C4 ★ 配置内容里的资源路径已改写
        with io.open(os.path.join(new_desk, "fnhub.json"), encoding="utf-8") as f:
            migrated_cfg = json.load(f)
        check("C4 配置内容里旧路径已改写为 /deskdata/fnhub/",
              "/deskdata/fnhub/" in migrated_cfg.get("desktopWallpaper", ""),
              migrated_cfg.get("desktopWallpaper", ""))
        check("C5 配置内容里不再残留 /deskdata/fnstyle/",
              "/deskdata/fnstyle/" not in json.dumps(migrated_cfg, ensure_ascii=False))
        check("C6 配置的业务字段未被改坏",
              migrated_cfg.get("appTitle") == "老板的标题",
              migrated_cfg.get("appTitle", ""))

        # C7 其他数据项搬过去了
        check("C7 theme.json 已迁移", os.path.isfile(os.path.join(new_desk, "theme.json")))
        check("C8 themes/ 目录已迁移", os.path.isdir(os.path.join(new_desk, "themes")))
        check("C9 upload/ 目录已迁移", os.path.isdir(os.path.join(new_desk, "upload")))
        check("C10 壁纸已迁移",
              os.path.isfile(os.path.join(new_desk, "desktopWallpaper.jpg")))
        check("C11 出厂图片目录 fnstyle → fnhub",
              os.path.isdir(os.path.join(new_desk, "fnhub")))

        # C12 ★ 旧目录保留（可回滚）
        check("C12 旧目录保留未删除", os.path.isfile(os.path.join(old_desk, "fnstyle.json")))

        # C13 ★ 幂等：再跑一次不重复、不报错
        moved2 = hp.migrate_legacy_data(verbose=False)
        check("C13 迁移幂等（第二次不迁任何项）", len(moved2) == 0,
              "%d 项" % len(moved2))
        with io.open(os.path.join(new_desk, "fnhub.json"), encoding="utf-8") as f:
            again = json.load(f)
        check("C14 幂等后配置未被二次改写",
              again.get("appTitle") == "老板的标题")

        # C15 ★ 不覆盖已有数据
        with io.open(os.path.join(new_desk, "fnhub.json"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"appTitle": "新包已有配置"}, ensure_ascii=False))
        hp.migrate_legacy_data(verbose=False)
        with io.open(os.path.join(new_desk, "fnhub.json"), encoding="utf-8") as f:
            kept = json.load(f)
        check("C15 已有配置不被覆盖", kept.get("appTitle") == "新包已有配置",
              kept.get("appTitle", ""))

        # C16 无旧包目录时安全返回
        hp._share_root = lambda name: [new_root] if name == hp.APP_NAME else []
        moved3 = hp.migrate_legacy_data(verbose=False)
        check("C16 无旧包时返回空清单（不抛异常）", moved3 == [], str(moved3))

        # C17 全部异常都不外泄
        hp._share_root = lambda name: (_ for _ in ()).throw(OSError("boom"))
        try:
            hp.migrate_legacy_data(verbose=False)
            check("C17 异常被吞掉（不阻断启动）", True)
        except Exception as e:
            check("C17 异常被吞掉（不阻断启动）", False, repr(e))
    finally:
        hp._share_root = orig_share_root
        sys.path.remove(UI)
        shutil.rmtree(tmp, ignore_errors=True)


# ════════════════════════════════════════════════════════════════════
# C2 组：★★ 真实数据形状 + 嵌套改名（实机取证驱动的回归）
#
# ★ 为什么必须有这一组：
#   C 组造的是「理想形状」（主配置 + 几个 json + 几个目录），
#   但**实机真实目录**里有 C 组没覆盖的东西：
#     lib/fnstyle_theme_cache/   ← 目录名带旧名！新代码读 fnhub_theme_cache
#     update/fnstyle_update_result ← 文件名带旧名！新代码读 fnhub_update_result
#     update/fnstyle-rollback.fpk ← 回滚包带旧名
#     fnstyle_cache_state.json    ← 指纹文件带旧名
#   ⇒ 只做「整目录拷贝」的话，子项名字还是旧的 ⇒ **新代码读不到**
#   ⇒ 这一组断言「嵌套改名」必须真的发生。
#
# ★ 形状来源：2026-12-14 对 NAS 做**只读取证**拿到的真实清单
#   （/vol1/@appshare/fnstyle/deskdata/ 及其子目录）。
# ════════════════════════════════════════════════════════════════════
def _build_real_shape(old_desk):
    """按实机真实形状造旧数据目录。"""
    os.makedirs(old_desk)
    # 主配置：内容取自实机，含旧路径引用
    real_cfg = {
        "appTitle": "XandyNs - FnOS私有云存储系统",
        "desktopWallpaper": "/deskdata/fnstyle/desktopWallpaper.jpg",
        "deviceLogo": "/deskdata/fnstyle/deviceLogo.png",
        "loginBackground": "/deskdata/fnstyle/loginBackground.png",
        "loginLogo": "/deskdata/fnstyle/loginLogo.png",
        "webFavicon": "/deskdata/fnstyle/webFavicon.png",
        "nasNameDisplay": 2,
    }
    with io.open(os.path.join(old_desk, "fnstyle.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(real_cfg, ensure_ascii=False, indent=1))
    # 其它平铺文件
    for n in ("fnstyle_cache_state.json", "theme.json", "theme_list.json",
              "bg_list.json", "clean_history.json", "auto_restore",
              "restore_status.json", "server.log", "debug.log"):
        with io.open(os.path.join(old_desk, n), "w", encoding="utf-8") as f:
            f.write('{"x":1}')
    # 出厂图片目录（旧名）
    img = os.path.join(old_desk, "fnstyle")
    os.makedirs(img)
    for n in ("desktopWallpaper.jpg", "deviceLogo.png", "loginBackground.png",
              "loginLogo.png", "webFavicon.png"):
        with io.open(os.path.join(img, n), "wb") as f:
            f.write(b"JPEG")
    # ★ lib/fnstyle_theme_cache/（旧名子目录）
    lib = os.path.join(old_desk, "lib", "fnstyle_theme_cache")
    os.makedirs(lib)
    for k in ("0659720fecd2c0d3a621c9ba45c1aaee",
              "67c73ccdec650b4a1b934ff255e1ab1b",
              "80d7b47bbe9e7c877ae7157b8a53ec03",
              "857aa12f26020ff628401050b3bdc55f",
              "9c16f80143321ff61a177d25248d19b2"):
        with io.open(os.path.join(lib, k + ".json"), "w", encoding="utf-8") as f:
            f.write('[{"name":"t"}]')
    # upload/
    os.makedirs(os.path.join(old_desk, "upload", "native"))
    # docker_desktop/
    os.makedirs(os.path.join(old_desk, "docker_desktop", "build"))
    os.makedirs(os.path.join(old_desk, "docker_desktop", "keep"))
    # ★ update/（旧名文件）
    upd = os.path.join(old_desk, "update")
    os.makedirs(upd)
    for n in ("fnstyle-rollback.fpk", "fnstyle_update.log",
              "fnstyle_update_1.2.51.fpk", "fnstyle_1.2.45_all.fpk"):
        with io.open(os.path.join(upd, n), "wb") as f:
            f.write(b"FPK")
    with io.open(os.path.join(upd, "fnstyle_update_result"), "w") as f:
        f.write("ok")


def group_c2():
    print("\n=== C2 组：★★ 真实数据形状 + 嵌套改名（实机取证驱动）===")

    tmp = tempfile.mkdtemp(prefix="fnhub_real_shape_")
    old_root = os.path.join(tmp, "vol1", "@appshare", "fnstyle")
    new_root = os.path.join(tmp, "vol1", "@appshare", "fnhub")
    old_desk = os.path.join(old_root, "deskdata")
    new_desk = os.path.join(new_root, "deskdata")
    _build_real_shape(old_desk)
    os.makedirs(new_root)

    sys.path.insert(0, UI)
    import fnhub_paths as hp
    orig_share_root = hp._share_root
    hp._share_root = lambda name: (
        [old_root] if name == hp.LEGACY_APP_NAME else
        [new_root] if name == hp.APP_NAME else [])

    try:
        hp.migrate_legacy_data(verbose=False)

        # ★★ 嵌套改名 —— 缓存目录（主题快照兜底靠它）
        snapdir = os.path.join(new_desk, "lib", "fnhub_theme_cache")
        n_snap = len(os.listdir(snapdir)) if os.path.isdir(snapdir) else -1
        check("C2-1 ★ 嵌套改名 lib/fnstyle_theme_cache → lib/fnhub_theme_cache",
              os.path.isdir(snapdir))
        check("C2-2 ★ 旧名缓存子目录无残留",
              not os.path.exists(os.path.join(new_desk, "lib", "fnstyle_theme_cache")))
        check("C2-3 ★ 5 个主题快照齐全", n_snap == 5, "实际 %d" % n_snap)

        # ★★ 嵌套改名 —— update 目录（回滚包 + 结果标记）
        check("C2-4 ★ 嵌套改名 update/fnstyle_update_result → fnhub_update_result",
              os.path.isfile(os.path.join(new_desk, "update", "fnhub_update_result")))
        check("C2-5 ★ 嵌套改名 update/fnstyle-rollback.fpk → fnhub-rollback.fpk",
              os.path.isfile(os.path.join(new_desk, "update", "fnhub-rollback.fpk")))
        check("C2-6 ★ 嵌套改名 update/fnstyle_update.log → fnhub_update.log",
              os.path.isfile(os.path.join(new_desk, "update", "fnhub_update.log")))
        check("C2-7 ★ 通配符改名 fnstyle_update_1.2.51.fpk → fnhub_update_1.2.51.fpk",
              os.path.isfile(os.path.join(new_desk, "update",
                                         "fnhub_update_1.2.51.fpk")))
        check("C2-8 ★ 旧名结果标记无残留",
              not os.path.exists(os.path.join(new_desk, "update",
                                             "fnstyle_update_result")))

        # 缓存状态文件改名
        check("C2-9 缓存状态文件改名 fnstyle_cache_state.json → fnhub_cache_state.json",
              os.path.isfile(os.path.join(new_desk, "fnhub_cache_state.json")))

        # ★ 旧目录必须**原样保留**（只复制不删除）
        check("C2-10 ★ 旧目录缓存子目录原样保留",
              os.path.isdir(os.path.join(old_desk, "lib", "fnstyle_theme_cache")))
        check("C2-11 ★ 旧目录 update 文件原样保留",
              os.path.isfile(os.path.join(old_desk, "update",
                                         "fnstyle_update_result")))

        # ★ 「目录已存在时仍补跑嵌套改名」——
        #   上一次迁移可能已把 lib/ 拷过去了，而子目录名还是旧的
        lib2 = os.path.join(new_desk, "lib")
        if os.path.isdir(os.path.join(lib2, "fnhub_theme_cache")):
            shutil.rmtree(os.path.join(lib2, "fnhub_theme_cache"))
        shutil.copytree(os.path.join(old_desk, "lib", "fnstyle_theme_cache"),
                        os.path.join(lib2, "fnstyle_theme_cache"))
        hp.migrate_legacy_data(verbose=False)
        check("C2-12 ★ 目录已存在时仍补跑嵌套改名",
              os.path.isdir(os.path.join(lib2, "fnhub_theme_cache")))
        check("C2-13 ★ 补跑后旧名子目录消失",
              not os.path.exists(os.path.join(lib2, "fnstyle_theme_cache")))
    finally:
        hp._share_root = orig_share_root
        try:
            sys.path.remove(UI)
        except ValueError:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


# ════════════════════════════════════════════════════════════════════
# C3 组：★★ v1.2.54 方案 B —— 旧名注入脚本清理（行为级）
#
# 为什么这组最重要：
#   注入名改成 fnhub-*.js 后，老板系统里还留着旧的 fnstyle-*.js
#   （文件 + www.zip 条目 + index.html 标签）。
#   ⇒ 不清理 ⇒ **新旧两份同时注入** ⇒ 事件处理器重复绑定 + 样式打架
#     ⇒ 桌面个性化表现不稳定，且极难排查。
#
# ★ 必须验证三处都清：
#   www/（生效目录）+ tow/（工作副本）+ www.zip（唯一还原源）
#   ⇒ 少清 www.zip 一处 ⇒ nginx 重建会把旧文件放回来 ⇒ 清理等于没做。
# ════════════════════════════════════════════════════════════════════
def group_c3():
    print("\n=== C3 组：★★ v1.2.54 方案 B 旧名注入脚本清理 ===")

    tmp = tempfile.mkdtemp(prefix="fnhub_legacy_clean_")
    www = os.path.join(tmp, "www")
    restore = os.path.join(tmp, "restore")
    tow = os.path.join(restore, "tow")
    zpath = os.path.join(restore, "www.zip")
    os.makedirs(www)
    os.makedirs(tow)

    # ---- 造「老板系统里的旧状态」----
    # www/ 里：新旧两个脚本都在（新版部署完但旧的没清）
    for n in ("fnstyle-runtime.js", "fnstyle-login.js",
              "fnhub-runtime.js", "fnhub-login.js"):
        with open(os.path.join(www, n), "wb") as f:
            f.write(b"/* injected */")
    # tow/ 里：同上
    for n in ("fnstyle-runtime.js", "fnstyle-login.js",
              "fnhub-runtime.js", "fnhub-login.js"):
        with open(os.path.join(tow, n), "wb") as f:
            f.write(b"/* injected */")
    # www.zip 里：旧条目在（唯一还原源 ⇒ 不删它 nginx 重建会把旧文件放回来）
    import zipfile
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("index.html", b"<html><head></head><body>fn</body></html>")
        for n in ("fnstyle-runtime.js", "fnstyle-login.js",
                  "fnhub-runtime.js", "fnhub-login.js"):
            z.writestr(n, b"/* injected */")
        z.writestr("assets/index-abc.js", b"console.log(1);")

    # index.html：新旧标签都在（真实场景：旧标签没剥 + 新标签注入了）
    html_path = os.path.join(www, "index.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write('<!doctype html><html><head><title>T</title>'
                '<script src="./fnhub-runtime.js?v=aaaa"></script>'
                '<script src="./fnhub-login.js?v=bbbb"></script>'
                '<script src="./fnstyle-runtime.js?v=cccc"></script>'
                '<script src="./fnstyle-login.js"></script>'
                '<script src="/assets/index-abc.js"></script>'
                '</head><body><div id="root"></div></body></html>')

    sys.path.insert(0, UI)
    import apply_style_overrides as aso
    orig_restore = aso.RESTORE_DIR
    aso.RESTORE_DIR = restore
    try:
        # ---- ① 清理旧文件（www/）----
        n_www, lst_www = aso.cleanup_legacy_js(www)
        check("C3-1 ★ 旧名脚本从 www/ 删除", n_www == 2, "删了 %d 个：%s" % (n_www, lst_www))
        check("C3-2 ★ 新名脚本保留在 www/",
              os.path.isfile(os.path.join(www, "fnhub-runtime.js")) and
              os.path.isfile(os.path.join(www, "fnhub-login.js")))
        check("C3-3 ★ 旧名脚本确已从 www/ 消失",
              not os.path.exists(os.path.join(www, "fnstyle-runtime.js")) and
              not os.path.exists(os.path.join(www, "fnstyle-login.js")))

        # ---- ② 清理 tow/ 与 www.zip ----
        n_zt, lst_zt = aso.remove_from_zip_and_tow(aso.LEGACY_JS_NAMES)
        check("C3-4 ★ 旧名脚本从 tow/ 删除",
              not os.path.exists(os.path.join(tow, "fnstyle-runtime.js")) and
              not os.path.exists(os.path.join(tow, "fnstyle-login.js")))
        with zipfile.ZipFile(zpath, "r") as z:
            names = z.namelist()
        check("C3-5 ★ 旧名条目从 www.zip 删除",
              "fnstyle-runtime.js" not in names and
              "fnstyle-login.js" not in names, str(names))
        check("C3-6 ★ 新名条目在 www.zip 里保留",
              "fnhub-runtime.js" in names and "fnhub-login.js" in names)
        check("C3-7 ★ 其它条目未受影响",
              "index.html" in names and "assets/index-abc.js" in names)

        # ---- ③ 剥离旧标签 ----
        changed, msg = aso.ensure_index_html_tag(html_path)
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()
        check("C3-8 ★ 旧名标签被剥离",
              "fnstyle-runtime.js" not in html and "fnstyle-login.js" not in html,
              html[:200])
        check("C3-9 ★ 新名标签保留", "fnhub-runtime.js" in html and
              "fnhub-login.js" in html)

        # ---- ④ 幂等：再跑一次不应报错 ----
        n2, _ = aso.cleanup_legacy_js(www)
        check("C3-10 ★ 清理幂等（第二次 0 个）", n2 == 0, "删了 %d" % n2)
        ch2, _ = aso.ensure_index_html_tag(html_path)
        check("C3-11 ★ 标签处理幂等", ch2 is False, "changed=%r" % (ch2,))
    finally:
        aso.RESTORE_DIR = orig_restore
        try:
            sys.path.remove(UI)
        except ValueError:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


# ════════════════════════════════════════════════════════════════════
# D 组：★ Docker labels 双读（真跑）
# ════════════════════════════════════════════════════════════════════
def group_d():
    print("\n=== D 组：★ Docker labels 双读（旧标签容器仍能解析）===")

    sys.path.insert(0, UI)
    import docker_desktop as dd

    # D1 新标签
    new_labels = {"fnhub.mode": "window", "fnhub.port": "5244",
                  "fnhub.title": "新标题", "fnhub.path": "/x",
                  "fnhub.external": "https://ex.com"}
    # D2 ★ 旧标签（老板已发布的容器上带的就是这些）
    old_labels = {"fnstyle.mode": "window", "fnstyle.port": "5244",
                  "fnstyle.title": "旧标题", "fnstyle.path": "/x",
                  "fnstyle.external": "https://ex.com"}

    for tag, labels, exp_title in (("新标签", new_labels, "新标题"),
                                   ("旧标签", old_labels, "旧标题")):
        got = dd.read_mode_labels(labels)
        # ⚠️ v1.2.3 起只剩 direct 一种形态 ⇒ normalize_mode 恒返回 direct，
        #    这里断言的是「标签值确实被读到了」（而不是 mode 字面值）。
        check("D1 %s ⇒ mode 非空（标签被读到）" % tag,
              bool(got.get("mode")), str(got.get("mode")))
        check("D2 %s ⇒ port 正确" % tag, str(got.get("port")) == "5244", str(got.get("port")))
        check("D3 %s ⇒ title 正确" % tag, got.get("title") == exp_title,
              str(got.get("title")))
        check("D4 %s ⇒ path 正确" % tag, got.get("path") == "/x", str(got.get("path")))
        check("D5 %s ⇒ external 正确" % tag,
              got.get("external") == "https://ex.com", str(got.get("external")))

    # D6 新标签优先于旧标签
    both = dict(old_labels)
    both.update(new_labels)
    got = dd.read_mode_labels(both)
    check("D6 新标签优先于旧标签", got.get("title") == "新标题", str(got.get("title")))

    # D7 空 labels 不炸
    got = dd.read_mode_labels({})
    check("D7 空 labels 安全降级", isinstance(got, dict), str(got))
    got = dd.read_mode_labels(None)
    check("D8 None labels 安全降级", isinstance(got, dict), str(got))


# ════════════════════════════════════════════════════════════════════
# E 组：★ 注入脚本源名与注入名一致
# ════════════════════════════════════════════════════════════════════
def group_e():
    print("\n=== E 组：★ 注入脚本「源名 == 注入名」一致性 ===")

    cgi = read("app/ui/index.cgi")
    # E1 index.cgi 里用于取源的循环变量名
    m = re.search(r"for runtime_src in ([^\s;]+) ([^\s;]+); do", cgi)
    check("E1 index.cgi 取源循环存在", m is not None,
          (m.group(1) + " " + m.group(2)) if m else "未找到")
    if m:
        names = {m.group(1), m.group(2)}
        for n in names:
            src = os.path.join(UI, "static", "js", n)
            check("E2 取源名 %s 在包内有对应源文件" % n, os.path.isfile(src), src)

    # E3 deploy_runtime 的源目录
    m2 = re.search(r"for rel in ([^\s;]+) ([^\s;]+); do", cgi)
    check("E3 index.cgi 部署循环存在", m2 is not None,
          (m2.group(1) + " " + m2.group(2)) if m2 else "未找到")
    if m2:
        for n in {m2.group(1), m2.group(2)}:
            src = os.path.join(UI, "static", "js", n)
            check("E4 部署名 %s 在包内有对应源文件" % n, os.path.isfile(src), src)

    # E5 apply_style_overrides 的 LOGIN_JS_NAME 必须有对应源文件
    aso = read("app/ui/apply_style_overrides.py")
    m3 = re.search(r'LOGIN_JS_NAME\s*=\s*"([^"]+)"', aso)
    check("E5 apply_style_overrides 有 LOGIN_JS_NAME", m3 is not None)
    if m3:
        src = os.path.join(UI, "static", "js", m3.group(1))
        check("E6 LOGIN_JS_NAME 源文件存在", os.path.isfile(src),
              "%s -> %s" % (m3.group(1), src))

    # E7 前端注入脚本里读的配置路径必须是新名
    for js in ("fnhub-login.js", "fnhub-runtime.js"):
        txt = read("app/ui/static/js/%s" % js)
        check("E7 %s 读 deskdata/fnhub.json" % js, "deskdata/fnhub.json" in txt)
        check("E8 %s 不再读 deskdata/fnstyle.json" % js,
              "deskdata/fnstyle.json" not in txt)

    # E9 seed 配置的路径是新名
    seed = json.loads(read("app/seed/fnhub.json"))
    vals = [v for v in seed.values() if isinstance(v, str) and "deskdata" in v]
    check("E9 seed 配置的 deskdata 路径全是 /deskdata/fnhub/",
          vals and all("/deskdata/fnhub/" in v for v in vals), str(vals[:3]))

    # E10 ★ v1.2.54 方案 B：三件套复查名单必须是新名
    aw = read("app/ui/apply_worker.sh")
    check("E10 apply_worker.sh 三件套用新名",
          "fnhub-runtime.js fnhub-login.js index.html" in aw
          and "fnstyle-runtime.js fnstyle-login.js index.html" not in aw)
    check("E10b index.cgi 三件套复查用新名",
          "for rel in fnhub-runtime.js fnhub-login.js index.html; do" in cgi
          and "for rel in fnstyle-runtime.js fnstyle-login.js index.html; do" not in cgi)


# ════════════════════════════════════════════════════════════════════
# F 组：★ 卸载还原双认（真跑 restore_system.py 的中和逻辑）
# ════════════════════════════════════════════════════════════════════
def group_f():
    print("\n=== F 组：★ 卸载还原双认（新旧脚本都被中和）===")

    rs = read("cmd/restore_system.py")

    # F1 INJECTED_SCRIPTS 集合含新旧四个
    m = re.search(r"INJECTED_SCRIPTS\s*=\s*\(([^)]*)\)", rs, re.S)
    check("F1 INJECTED_SCRIPTS 定义存在", m is not None)
    if m:
        blob = m.group(1)
        for n in ("fnhub-login.js", "fnhub-runtime.js",
                  "fnstyle-login.js", "fnstyle-runtime.js"):
            check("F2 INJECTED_SCRIPTS 含 %s" % n, n in blob)

    # F3 中和后的 stub 必须清**两个**前缀的 style
    m2 = re.search(r"STUB_JS\s*=\s*b'''(.*?)'''", rs, re.S)
    check("F3 STUB_JS 定义存在", m2 is not None)
    if m2:
        blob = m2.group(1)
        check("F4 STUB_JS 清 fnhub 前缀样式", 'id^="fnhub"' in blob)
        check("F5 STUB_JS 清 fnstyle 前缀样式（旧样式残留会不卸干净）",
              'id^="fnstyle"' in blob)
        check("F6 STUB_JS 只含 ASCII（bytes 字面量不能有中文）",
              all(ord(c) < 128 for c in blob))

    # F7 zip 条目处理含旧名
    check("F7 zip 中和认 deskdata/fnstyle.json 旧条目",
          "'deskdata/fnstyle.json'" in rs)

    # F8 前端 runtime/login 的 style 清理双前缀
    for js in ("fnhub-login.js", "fnhub-runtime.js"):
        txt = read("app/ui/static/js/%s" % js)
        check("F8 %s 清理双前缀 style" % js,
              'id^="fnhub"' in txt and 'id^="fnstyle"' in txt)


# ════════════════════════════════════════════════════════════════════
# G 组：★ 变异测试（防假绿）
# ════════════════════════════════════════════════════════════════════
def group_g():
    print("\n=== G 组：★ 变异测试（把双读改回单读 ⇒ 必须判红）===")

    # G1 把 docker_desktop 的 _label_get 改成「只读新标签」⇒ D2/D3/D4/D5 必须失效
    src = os.path.join(UI, "docker_desktop.py")
    backup = src + ".mutbak"
    shutil.copy2(src, backup)
    orig = io.open(src, encoding="utf-8").read()
    try:
        # 删掉 legacy 兜底（LEGACY_LABELS.get → labels.get(legacy)）
        mutated = re.sub(
            r"\n(\s*)legacy = LEGACY_LABELS\.get\(key\)\n"
            r"\s*if legacy:\n"
            r"\s*return labels\.get\(legacy\)\n",
            "\n", orig)
        if mutated == orig:
            mutated = re.sub(
                r"\n(\s*)legacy = LEGACY_LABELS\.get\(key\)\n"
                r"(\s*)if legacy and legacy:\n"
                r"\s*return labels\.get\(legacy\)\n",
                "\n", orig)
        check("G1 变异成功（_label_get 去掉旧标签兜底）", mutated != orig)
        if mutated != orig:
            io.open(src, "w", encoding="utf-8").write(mutated)
            for m in list(sys.modules.keys()):
                if m == "docker_desktop":
                    del sys.modules[m]
            sys.path.insert(0, UI)
            import importlib
            import docker_desktop as ddm
            importlib.reload(ddm)
            got = ddm.read_mode_labels({"fnstyle.port": "5244",
                                       "fnstyle.title": "旧标题"})
            mutated_ok = (str(got.get("port")) != "5244"
                          and got.get("title") != "旧标题")
            check("G2 变异后旧标签确实解析不出来（探针会判红）", mutated_ok,
                  "port=%s title=%s" % (got.get("port"), got.get("title")))
            del sys.modules["docker_desktop"]
    finally:
        shutil.copy2(backup, src)
        os.remove(backup)
        sys.modules.pop("docker_desktop", None)

    # G3 恢复后旧标签又能解析出来
    sys.path.insert(0, UI)
    import importlib
    import docker_desktop as ddr
    importlib.reload(ddr)
    got = ddr.read_mode_labels({"fnstyle.port": "5244"})
    check("G3 恢复后旧标签仍能解析（变异是临时的）",
          str(got.get("port")) == "5244", str(got.get("port")))

    # G4 变异：把迁移的「改名」改回「同名复制」⇒ C2/C3 必须失效
    hp_path = os.path.join(UI, "fnhub_paths.py")
    backup2 = hp_path + ".mutbak"
    shutil.copy2(hp_path, backup2)
    orig2 = io.open(hp_path, encoding="utf-8").read()
    try:
        mutated2 = orig2.replace(
            'dst_name = _MIGRATE_RENAME.get(item, item)',
            'dst_name = item')
        check("G4 变异成功（迁移改回同名复制）", mutated2 != orig2)
        if mutated2 != orig2:
            io.open(hp_path, "w", encoding="utf-8").write(mutated2)
            for m in list(sys.modules.keys()):
                if m == "fnhub_paths":
                    del sys.modules[m]
            sys.path.insert(0, UI)
            import fnhub_paths as hpm
            importlib.reload(hpm)
            tmp = tempfile.mkdtemp(prefix="fnhub_mut_")
            o = os.path.join(tmp, "v", "@appshare", "fnstyle", "deskdata")
            n = os.path.join(tmp, "v", "@appshare", "fnhub", "deskdata")
            os.makedirs(o)
            with io.open(os.path.join(o, "fnstyle.json"), "w", encoding="utf-8") as f:
                f.write('{"appTitle":"x"}')
            # _share_root 返回的是 share 根（其下有 deskdata/）
            old_share = os.path.join(tmp, "v", "@appshare", "fnstyle")
            new_share = os.path.join(tmp, "v", "@appshare", "fnhub")
            hpm._share_root = lambda name: (
                [old_share] if name == "fnstyle" else
                [new_share] if name == "fnhub" else [])
            hpm.migrate_legacy_data()
            renamed_absent = (not os.path.isfile(os.path.join(n, "fnhub.json"))
                              and os.path.isfile(os.path.join(n, "fnstyle.json")))
            check("G5 变异后配置不再被改名（探针会判红）", renamed_absent,
                  "fnhub.json 存在=%s" % os.path.isfile(os.path.join(n, "fnhub.json")))
            shutil.rmtree(tmp, ignore_errors=True)
            del sys.modules["fnhub_paths"]
    finally:
        shutil.copy2(backup2, hp_path)
        os.remove(backup2)
        for m in list(sys.modules.keys()):
            if m == "fnhub_paths":
                del sys.modules[m]

    # G6 变异：把「嵌套改名」调用去掉 ⇒ C2 组必须判红
    #   （只做整目录拷贝 ⇒ lib/fnstyle_theme_cache 名字还是旧的 ⇒ 兜底失效）
    hp_path = os.path.join(UI, "fnhub_paths.py")
    backup3 = hp_path + ".mutbak3"
    shutil.copy2(hp_path, backup3)
    orig3 = io.open(hp_path, encoding="utf-8").read()
    try:
        mutated3 = orig3.replace(
            """                            _nested_rename(os.path.join(old_desk, item),
                                           dst, item, moved, verbose)""",
            """                            pass""")
        check("G6 变异成功（去掉嵌套改名调用）", mutated3 != orig3)
        if mutated3 != orig3:
            io.open(hp_path, "w", encoding="utf-8").write(mutated3)
            for m in list(sys.modules.keys()):
                if m == "fnhub_paths":
                    del sys.modules[m]
            sys.path.insert(0, UI)
            import fnhub_paths as hpm3
            importlib.reload(hpm3)
            tmp3 = tempfile.mkdtemp(prefix="fnhub_mut3_")
            o3 = os.path.join(tmp3, "v", "@appshare", "fnstyle", "deskdata")
            n3 = os.path.join(tmp3, "v", "@appshare", "fnhub", "deskdata")
            _build_real_shape(o3)
            old_share3 = os.path.join(tmp3, "v", "@appshare", "fnstyle")
            new_share3 = os.path.join(tmp3, "v", "@appshare", "fnhub")
            os.makedirs(new_share3, exist_ok=True)
            hpm3._share_root = lambda name: (
                [old_share3] if name == "fnstyle" else
                [new_share3] if name == "fnhub" else [])
            hpm3.migrate_legacy_data()
            nested_absent = (not os.path.isdir(os.path.join(n3, "lib",
                                                            "fnhub_theme_cache")))
            check("G7 变异后缓存子目录未被改名（探针会判红）", nested_absent,
                  "fnhub_theme_cache 存在=%s"
                  % os.path.isdir(os.path.join(n3, "lib", "fnhub_theme_cache")))
            shutil.rmtree(tmp3, ignore_errors=True)
            del sys.modules["fnhub_paths"]
    finally:
        shutil.copy2(backup3, hp_path)
        os.remove(backup3)
        for m in list(sys.modules.keys()):
            if m == "fnhub_paths":
                del sys.modules[m]

    # G8 变异：把「目录已存在时补跑嵌套改名」那处调用去掉 ⇒ C2-12/13 必须判红
    #   （这条路径覆盖的是「上轮已拷过去、子目录名还是旧的」的补跑场景）
    hp_path = os.path.join(UI, "fnhub_paths.py")
    backup4 = hp_path + ".mutbak4"
    shutil.copy2(hp_path, backup4)
    orig4 = io.open(hp_path, encoding="utf-8").read()
    try:
        mutated4 = orig4.replace(
            """                        if os.path.isdir(src):
                            _nested_rename(src, dst, item, moved, verbose)
                        continue""",
            """                        if os.path.isdir(src):
                            pass
                        continue""")
        check("G8 变异成功（去掉补跑分支的嵌套改名）", mutated4 != orig4)
        if mutated4 != orig4:
            io.open(hp_path, "w", encoding="utf-8").write(mutated4)
            for m in list(sys.modules.keys()):
                if m == "fnhub_paths":
                    del sys.modules[m]
            sys.path.insert(0, UI)
            import fnhub_paths as hpm4
            importlib.reload(hpm4)
            tmp4 = tempfile.mkdtemp(prefix="fnhub_mut4_")
            o4 = os.path.join(tmp4, "v", "@appshare", "fnstyle", "deskdata")
            n4 = os.path.join(tmp4, "v", "@appshare", "fnhub", "deskdata")
            _build_real_shape(o4)
            old_share4 = os.path.join(tmp4, "v", "@appshare", "fnstyle")
            new_share4 = os.path.join(tmp4, "v", "@appshare", "fnhub")
            os.makedirs(new_share4, exist_ok=True)
            hpm4._share_root = lambda name: (
                [old_share4] if name == "fnstyle" else
                [new_share4] if name == "fnhub" else [])
            hpm4.migrate_legacy_data()
            # 制造「目录已存在、子目录名还是旧的」的情形
            lib4 = os.path.join(n4, "lib")
            if os.path.isdir(os.path.join(lib4, "fnhub_theme_cache")):
                shutil.rmtree(os.path.join(lib4, "fnhub_theme_cache"))
            shutil.copytree(os.path.join(o4, "lib", "fnstyle_theme_cache"),
                            os.path.join(lib4, "fnstyle_theme_cache"))
            hpm4.migrate_legacy_data()
            not_renamed = (not os.path.isdir(os.path.join(lib4,
                                                           "fnhub_theme_cache")))
            check("G9 变异后补跑分支未生效（探针会判红）", not_renamed,
                  "fnhub_theme_cache 存在=%s"
                  % os.path.isdir(os.path.join(lib4, "fnhub_theme_cache")))
            shutil.rmtree(tmp4, ignore_errors=True)
            del sys.modules["fnhub_paths"]
    finally:
        shutil.copy2(backup4, hp_path)
        os.remove(backup4)
        for m in list(sys.modules.keys()):
            if m == "fnhub_paths":
                del sys.modules[m]

    # ---- G10 变异：把 cleanup_legacy_js 的删除逻辑去掉 ⇒ C3-1/3 必须判红 ----
    aso_path = os.path.join(UI, "apply_style_overrides.py")
    backup5 = aso_path + ".mutbak5"
    shutil.copy2(aso_path, backup5)
    orig5 = io.open(aso_path, encoding="utf-8").read()
    try:
        mutated5 = orig5.replace(
            """            if os.path.isfile(p):
                os.remove(p)
                removed.append(name)""",
            """            if False:
                os.remove(p)
                removed.append(name)""")
        check("G10 变异成功（去掉旧名文件删除）", mutated5 != orig5)
        if mutated5 != orig5:
            io.open(aso_path, "w", encoding="utf-8").write(mutated5)
            for m in list(sys.modules.keys()):
                if m == "apply_style_overrides":
                    del sys.modules[m]
            sys.path.insert(0, UI)
            import apply_style_overrides as aso5
            importlib.reload(aso5)
            tmp5 = tempfile.mkdtemp(prefix="fnhub_mut5_")
            w5 = os.path.join(tmp5, "www")
            os.makedirs(w5)
            for n in ("fnstyle-runtime.js", "fnstyle-login.js"):
                with open(os.path.join(w5, n), "wb") as f:
                    f.write(b"/* injected */")
            aso5.cleanup_legacy_js(w5)
            still_there = os.path.isfile(os.path.join(w5, "fnstyle-runtime.js"))
            check("G11 变异后旧名文件未被删除（探针会判红）", still_there,
                  "fnstyle-runtime.js 存在=%s" % still_there)
            shutil.rmtree(tmp5, ignore_errors=True)
            del sys.modules["apply_style_overrides"]
    finally:
        shutil.copy2(backup5, aso_path)
        os.remove(backup5)
        for m in list(sys.modules.keys()):
            if m == "apply_style_overrides":
                del sys.modules[m]

    # ---- G12 变异：把 www.zip 条目删除去掉 ⇒ C3-5 必须判红 ----
    #   （www.zip 是唯一还原源 ⇒ 不删它 ⇒ nginx 重建会把旧文件放回来 ⇒ 清理等于没做）
    backup6 = aso_path + ".mutbak6"
    shutil.copy2(aso_path, backup6)
    orig6 = io.open(aso_path, encoding="utf-8").read()
    try:
        mutated6 = orig6.replace(
            """                subprocess.run(['zip', '-q', '-d', restore_zip, entry],
                               cwd=RESTORE_DIR, capture_output=True)""",
            """                pass""")
        check("G12 变异成功（去掉 www.zip 条目删除）", mutated6 != orig6)
        if mutated6 != orig6:
            io.open(aso_path, "w", encoding="utf-8").write(mutated6)
            for m in list(sys.modules.keys()):
                if m == "apply_style_overrides":
                    del sys.modules[m]
            sys.path.insert(0, UI)
            import apply_style_overrides as aso6
            importlib.reload(aso6)
            tmp6 = tempfile.mkdtemp(prefix="fnhub_mut6_")
            r6 = os.path.join(tmp6, "restore")
            os.makedirs(os.path.join(r6, "tow"))
            zp6 = os.path.join(r6, "www.zip")
            import zipfile as _zf
            with _zf.ZipFile(zp6, "w") as z:
                z.writestr("fnstyle-runtime.js", b"/* injected */")
                z.writestr("index.html", b"<html></html>")
            aso6.RESTORE_DIR = r6
            aso6.remove_from_zip_and_tow(aso6.LEGACY_JS_NAMES)
            with _zf.ZipFile(zp6, "r") as z:
                names6 = z.namelist()
            zip_kept = "fnstyle-runtime.js" in names6
            check("G13 变异后 www.zip 旧条目未被删除（探针会判红）", zip_kept,
                  "条目=%s" % names6)
            shutil.rmtree(tmp6, ignore_errors=True)
            del sys.modules["apply_style_overrides"]
    finally:
        shutil.copy2(backup6, aso_path)
        os.remove(backup6)
        for m in list(sys.modules.keys()):
            if m == "apply_style_overrides":
                del sys.modules[m]

    # ---- G14 变异：把旧标签剥离去掉 ⇒ C3-8 必须判红 ----
    backup7 = aso_path + ".mutbak7"
    shutil.copy2(aso_path, backup7)
    orig7 = io.open(aso_path, encoding="utf-8").read()
    try:
        mutated7 = orig7.replace(
            """    for name in LEGACY_JS_NAMES:
        html = re.sub(r'<script[^>]*src="\\./%s(?:\\?[^"]*)?"[^>]*>\\s*</script>'
                      r'|<script[^>]*src="\\./%s(?:\\?[^"]*)?"[^>]*>' % (
                          re.escape(name), re.escape(name)),
                      '', html)""",
            """    for name in ():
        html = re.sub(r'<script[^>]*src="\\./%s(?:\\?[^"]*)?"[^>]*>\\s*</script>'
                      r'|<script[^>]*src="\\./%s(?:\\?[^"]*)?"[^>]*>' % (
                          re.escape(name), re.escape(name)),
                      '', html)""")
        check("G14 变异成功（去掉旧标签剥离）", mutated7 != orig7)
        if mutated7 != orig7:
            io.open(aso_path, "w", encoding="utf-8").write(mutated7)
            for m in list(sys.modules.keys()):
                if m == "apply_style_overrides":
                    del sys.modules[m]
            sys.path.insert(0, UI)
            import apply_style_overrides as aso7
            importlib.reload(aso7)
            tmp7 = tempfile.mkdtemp(prefix="fnhub_mut7_")
            h7 = os.path.join(tmp7, "index.html")
            with open(h7, "w", encoding="utf-8") as f:
                f.write('<html><head><title>T</title>'
                        '<script src="./fnstyle-runtime.js?v=a"></script>'
                        '<script src="/assets/index-abc.js"></script>'
                        '</head><body></body></html>')
            aso7.ensure_index_html_tag(h7)
            with open(h7, "r", encoding="utf-8") as f:
                h7txt = f.read()
            kept = "fnstyle-runtime.js" in h7txt
            check("G15 变异后旧标签未被剥离（探针会判红）", kept,
                  "残留=%s" % ("fnstyle-runtime.js" in h7txt))
            shutil.rmtree(tmp7, ignore_errors=True)
            del sys.modules["apply_style_overrides"]
    finally:
        shutil.copy2(backup7, aso_path)
        os.remove(backup7)
        for m in list(sys.modules.keys()):
            if m == "apply_style_overrides":
                del sys.modules[m]


def group_g16():
    """G16~G17：仓库改名变异（v1.2.55）。

    ★ 为什么必须有这个变异：v1.2.55 把 GitHub 仓库名从 Fnstyle 改成 FnHub。
      探针 B9/B10 断言的是「新名存在 + 旧名不残留」——
      ⇒ 如果实现没真改（改动被回滚/脚本没跑），B9b 会判红；
      ⇒ 如果改错了大小写（Fnhub），B10 会判红。
      本变异**主动把 index.cgi 改回旧名** ⇒ 探针必须判红 ⇒ 证明断言有效。
    """
    cgi_path = os.path.join(UI, "index.cgi")
    backup8 = cgi_path + ".bak_g16"
    shutil.copy2(cgi_path, backup8)
    try:
        with io.open(cgi_path, "r", encoding="utf-8") as f:
            orig8 = f.read()
        mutated8 = orig8.replace("xandy0209/FnHub", "xandy0209/Fnstyle")
        check("G16 变异成功（仓库地址改回旧名）", mutated8 != orig8)
        if mutated8 != orig8:
            io.open(cgi_path, "w", encoding="utf-8").write(mutated8)
            n_old = sum(read(r).count("xandy0209/Fnstyle")
                        for r in ("app/ui/index.cgi", "app/ui/fnhub_server.py",
                                  "verify/probe_update_url_source.py"))
            check("G17 变异后旧仓库地址残留（探针 B9b 会判红）",
                  n_old > 0, "残留 %d 处" % n_old)
    finally:
        shutil.copy2(backup8, cgi_path)
        os.remove(backup8)


def main():
    print("╔═══════════════════════════════════════════════════════════╗")
    print("║  probe_rename_fnhub.py —— 改名改造行为级回归（含 v1.2.55）║")
    print("╚═══════════════════════════════════════════════════════════╝")

    group_a()
    group_b()
    group_c()
    group_c2()
    group_c3()
    group_d()
    group_e()
    group_f()
    group_g()
    group_g16()

    total = len(PASS) + len(FAIL)
    print("\n" + "═" * 62)
    print("通过 %d 项，失败 %d 项（用时 %.1fs）"
          % (len(PASS), len(FAIL), time.time() - _t0))
    if FAIL:
        print("\n失败明细：")
        for name, detail in FAIL:
            print("  [FAIL] %s  %s" % (name, detail))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
