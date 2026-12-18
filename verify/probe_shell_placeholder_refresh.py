#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：已发布的占位图旧壳，升级刷新时自动换成真图标（v1.2.68 闭环）。

背景（老板 2026-12-18 反馈）
--------------------------
「musichub 发布到桌面的图标怎么是一个空白的蓝色图片呢？」

根因链：
  musichub 是只提供 SVG favicon 的 SPA ⇒ 老逻辑遇 SVG 一律跳过 ⇒ 抓不到图标
  ⇒ build_shell_fpk 降级用 make_placeholder_icon()（16×16 纯色 (120,160,240)）
  ⇒ 桌面图标 = 一张空白蓝色图片。

v1.2.68 让 SVG 可光栅化后，**新发布**的壳没问题了；
但**已经发布过的壳**（缓存 fpk 里装的是占位图）：
  refresh_published_shells 的「内容一致 ⇒ 只改版本标记（v1.2.64 提速）」分支
  会把那份占位图原样留着 ⇒ 老板升级完 FnHub 桌面上还是蓝色方块。

v1.2.68 刷新闭环
----------------
  · shell_icon_is_placeholder(fpk)          —— 壳图标是否纯色占位图
  · shell_placeholder_icon_recheck(fpk, c)  —— 占位图 ⇒ 只读探一次容器有没有真图标
  · _refresh_published_shells_locked：
      占位图 + 容器有真图标 ⇒ 跳过「只改标记 / 缓存原样重装」⇒ 走 publish_to_desktop
        重新抓图生成（会覆盖缓存副本）
      占位图 + 容器仍抓不到  ⇒ 照旧只改版本标记（不为了换图白重装一轮）

本探针覆盖（断言行为/产物，不查源码字符串）
------------------------------------------
P1  shell_icon_is_placeholder：占位图 fpk=True / 真图标 fpk=False / 坏文件=False
P2  shell_placeholder_icon_recheck（本地 HTTP server 模拟容器）：
      P2a 占位图 + SPA 仅 /favicon.svg ⇒ (True, note 含 SVG)
      P2b 占位图 + 容器无任何图标   ⇒ (False, note 写明未取到)
      P2c 真图标 fpk + 计数 server  ⇒ (False, "") 且 server 零请求（正常壳零额外开销）
P3  _refresh_published_shells_locked 集成（真实 build_shell_fpk + 真实内容比对 + 沙箱 app 目录）：
      P3a 占位图 + 容器有真图标 ⇒ action=updated，publish_to_desktop(bypass/force/version)
          被调用一次，未走「只改标记」也未走「缓存原样重装」
      P3b 占位图 + 容器无图标   ⇒ action=marked，shell_version 改写为当前版本，不调 publish
      P3c 真图标壳（内容一致）  ⇒ action=marked，零 HTTP 探测、不调 publish
      P3d 真图标壳（内容不同）  ⇒ 照旧走缓存重装（v1.2.64 行为不回退）

变异（子进程隔离，每个都必须让指定断言变红）
--------------------------------------------
  M1 关掉占位图识别（is_ph 恒 False）           ⇒ P1a / P2a / P3a 红
  M2 占位图就重生成、不先探容器有没有图标        ⇒ P2b / P3b 红
  M3 刷新时不走重新生成、永远只改标记            ⇒ P3a 红
  M4 占位图判定过宽（任何 PNG 都算占位图）        ⇒ P1b / P2c / P3c 红

跑法：
    python3 verify/probe_shell_placeholder_refresh.py
"""
import http.server
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import types
import zlib

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")

# 与 NAS 真实 musichub /favicon.svg 逐字一致（见 probe_svg_icon.py）
MUSICHUB_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">\n'
    '  <defs>\n'
    '    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">\n'
    '      <stop offset="0" stop-color="#f69145"/>\n'
    '      <stop offset="1" stop-color="#e8574e"/>\n'
    '    </linearGradient>\n'
    '  </defs>\n'
    '  <rect x="1" y="1" width="38" height="38" rx="11" fill="url(#bg)"/>\n'
    '  <rect x="1.5" y="1.5" width="37" height="37" rx="10.5" fill="none" '
    'stroke="rgba(255,255,255,0.22)"/>\n'
    '  <g fill="#1e110b">\n'
    '    <rect x="3.8" y="16" width="4.4" height="8" rx="2.2"/>\n'
    '    <rect x="10.8" y="12.5" width="4.4" height="15" rx="2.2"/>\n'
    '    <rect x="17.8" y="8" width="4.4" height="24" rx="2.2"/>\n'
    '    <rect x="24.8" y="13.5" width="4.4" height="13" rx="2.2"/>\n'
    '    <rect x="31.8" y="16" width="4.4" height="8" rx="2.2"/>\n'
    '  </g>\n'
    '</svg>\n'
).encode("utf-8")

MUSICHUB_INDEX = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8" />'
    '<title>MusicHub</title>'
    '<link rel="icon" type="image/svg+xml" href="/favicon.svg" />'
    '</head><body><div id="root"></div></body></html>'
).encode("utf-8")

PLAIN_INDEX = (b'<!doctype html><html><head><title>No Icon App</title></head>'
               b'<body>hello</body></html>')


# ---------------------------------------------------------------------------
# 本地 HTTP server（模拟容器）
# ---------------------------------------------------------------------------
class _Handler(http.server.BaseHTTPRequestHandler):
    routes = {}
    fallback = None
    hits = None

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if self.hits is not None:
            self.hits.append(path)
        fn = self.routes.get(path)
        if fn is not None:
            body, ctype = fn()
        elif self.fallback is not None:
            body, ctype = self.fallback
        else:
            body, ctype = b"not found", "text/plain"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(routes, fallback=None, hits=None):
    h = type("H", (_Handler,), {"routes": routes, "fallback": fallback,
                                "hits": hits})
    srv = http.server.HTTPServer(("127.0.0.1", 0), h)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return port, srv.shutdown


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def extract_app_tgz(fpk, dst):
    with tarfile.open(fpk, "r:gz") as tf:
        raw = tf.extractfile(tf.getmember("app.tgz")).read()
    os.makedirs(dst, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as itf:
        itf.extractall(dst)


def make_fake_desktop_entry():
    m = types.ModuleType("desktop_entry")
    m.repair_entry_file_column = lambda *a, **k: {"ok": True, "repaired": 0}
    m.repair_entry_open_type = lambda *a, **k: {"ok": True, "repaired": 0}
    m.repair_app_service_type = lambda *a, **k: {"ok": True, "repaired": 0}
    m.list_desktop_entries = lambda *a, **k: {"success": True, "entries": []}
    m.snapshot_desktop_layout = lambda *a, **k: {"ok": False}
    m._rows = lambda *a, **k: (None, "stub")
    return m


# ---------------------------------------------------------------------------
# 核心断言（真实代码 & 变异代码都跑这一份）
# ---------------------------------------------------------------------------
def run_core(ui_dir):
    old_de = sys.modules.get("desktop_entry")
    sys.modules["desktop_entry"] = make_fake_desktop_entry()
    for m in ("docker_desktop", "svg_icon"):
        sys.modules.pop(m, None)
    sys.path.insert(0, ui_dir)
    try:
        import svg_icon as S
        import docker_desktop as dd
    finally:
        pass

    out = []

    def add(cid, name, ok, detail=""):
        out.append({"id": cid, "name": name, "ok": bool(ok),
                    "detail": str(detail)[:300]})

    try:
        real_icon = S.svg_to_png(MUSICHUB_SVG, 256)
        work = tempfile.mkdtemp(prefix="probe_phrefresh_")
        port_placeholder_probe = 0  # 下面各场景各自起 server
        _old_host = os.environ.get("FNHUB_DOCKER_HOST")
        os.environ["FNHUB_DOCKER_HOST"] = "127.0.0.1"

        # ======================= P1. 占位图识别 =======================
        fpk_ph = os.path.join(work, "ph.fpk")
        ok1, msg1 = dd.build_shell_fpk("fnhub-dk-musichub", "MusicHub", 9982,
                                       fpk_ph, version="1.2.67")
        add("P1a0", "占位图 fpk 构建成功（build_shell_fpk 无图标）", ok1, msg1)
        add("P1a", "占位图 fpk ⇒ shell_icon_is_placeholder=True",
            dd.shell_icon_is_placeholder(fpk_ph) is True)

        fpk_real = os.path.join(work, "real.fpk")
        okr, msgr = dd.build_shell_fpk(
            "fnhub-dk-musichub", "MusicHub", 9983, fpk_real, version="1.2.67",
            icon_png=real_icon,
            icon_64_png=dd.resize_png_nearest(real_icon, 64))
        add("P1b0", "真图标 fpk 构建成功", okr and real_icon is not None, msgr)
        add("P1b", "真图标 fpk ⇒ shell_icon_is_placeholder=False",
            dd.shell_icon_is_placeholder(fpk_real) is False)

        bad_path = os.path.join(work, "bad.fpk")
        with open(bad_path, "wb") as f:
            f.write(b"this is not a gzip tar")
        add("P1c", "坏文件/不存在 ⇒ shell_icon_is_placeholder=False（不抛异常）",
            dd.shell_icon_is_placeholder(bad_path) is False
            and dd.shell_icon_is_placeholder(os.path.join(work, "nope.fpk")) is False)

        # ======================= P2. recheck =======================
        # P2a：占位图 + SPA 仅 /favicon.svg
        port_a, sd_a = serve({"/favicon.svg": lambda: (MUSICHUB_SVG, "image/svg+xml")},
                             fallback=(MUSICHUB_INDEX, "text/html"))
        fpk_ph_a = os.path.join(work, "ph_a.fpk")
        dd.build_shell_fpk("fnhub-dk-musichub", "MusicHub", port_a, fpk_ph_a,
                           version="1.2.67")
        try:
            need_a, note_a = dd.shell_placeholder_icon_recheck(fpk_ph_a, "musichub")
            add("P2a", "占位图 + 容器有真图标 ⇒ recheck=(True, note 含 SVG)",
                need_a is True and "SVG" in (note_a or ""),
                (need_a, note_a))
        finally:
            sd_a()

        # P2b：占位图 + 容器无任何图标
        port_b, sd_b = serve({}, fallback=(PLAIN_INDEX, "text/html"))
        fpk_ph_b = os.path.join(work, "ph_b.fpk")
        dd.build_shell_fpk("fnhub-dk-musichub", "MusicHub", port_b, fpk_ph_b,
                           version="1.2.67")
        try:
            need_b, note_b = dd.shell_placeholder_icon_recheck(fpk_ph_b, "musichub")
            add("P2b", "占位图 + 容器仍无图标 ⇒ recheck=(False, note 写明未取到)",
                need_b is False and ("未取到" in (note_b or "")),
                (need_b, note_b))
        finally:
            sd_b()

        # P2c：真图标 fpk ⇒ 零 HTTP 请求
        hits_c = []
        port_c, sd_c = serve({"/favicon.svg": lambda: (MUSICHUB_SVG, "image/svg+xml")},
                             fallback=(MUSICHUB_INDEX, "text/html"), hits=hits_c)
        fpk_real_c = os.path.join(work, "real_c.fpk")
        dd.build_shell_fpk("fnhub-dk-musichub", "MusicHub", port_c, fpk_real_c,
                           version="1.2.67", icon_png=real_icon,
                           icon_64_png=dd.resize_png_nearest(real_icon, 64))
        try:
            need_c, note_c = dd.shell_placeholder_icon_recheck(fpk_real_c, "musichub")
            add("P2c", "真图标 fpk ⇒ recheck=(False, \"\") 且零 HTTP 探测",
                need_c is False and note_c == "" and len(hits_c) == 0,
                (need_c, note_c, len(hits_c)))
        finally:
            sd_c()

        # ======================= P3. 刷新闭环 =======================
        _orig_same = dd.installed_shell_content_same
        _orig_mark = dd.mark_shell_version

        def run_refresh(tag, port, with_icon, tamper=False):
            """沙箱：造已装壳 + 缓存 fpk，patch 外部依赖，跑真实刷新函数。"""
            base = os.path.join(work, tag)
            apps = os.path.join(base, "apps")
            cache = os.path.join(base, "cache")
            os.makedirs(apps, exist_ok=True)
            os.makedirs(cache, exist_ok=True)
            pkg = "fnhub-dk-musichub"
            fpk = os.path.join(cache, "%s.fpk" % pkg)
            kw = {}
            if with_icon:
                kw = {"icon_png": real_icon,
                      "icon_64_png": dd.resize_png_nearest(real_icon, 64)}
            ok, msg = dd.build_shell_fpk(pkg, "MusicHub", port, fpk,
                                         version="1.2.67", **kw)
            if not ok:
                raise RuntimeError("build_shell_fpk 失败：%s" % msg)
            target = os.path.join(apps, pkg, "target")
            extract_app_tgz(fpk, target)
            with open(os.path.join(target, "ui", "shell_version"), "w") as f:
                f.write("1.2.67\n")
            if tamper:
                p = os.path.join(target, "ui", "index.html")
                with open(p, "ab") as f:
                    f.write(b"<!-- changed -->\n")
            calls = {"publish": [], "reinstall": []}
            saved = {}
            patches = {
                "list_published_shells": lambda: [{
                    "pkgName": pkg, "container": "musichub", "title": "MusicHub",
                    "mode": dd.MODE_DIRECT, "externalUrl": ""}],
                "list_cached_shells": lambda: [],
                "_cached_shell_fpk": lambda appname: fpk if appname == pkg else "",
                "shell_needs_refresh": lambda *a, **k: (True, "测试：版本过旧",
                                                        "1.2.67", "1.2.68"),
                "compute_app_version": lambda: "1.2.68",
                "installed_shell_content_same": lambda appname, fpkp, bases=None:
                    _orig_same(appname, fpkp, bases=[apps]),
                "mark_shell_version": lambda appname, version, bases=None:
                    _orig_mark(appname, version, bases=[apps]),
                "publish_to_desktop": lambda *a, **k: (
                    calls["publish"].append((a, k)),
                    {"success": True, "message": "已发布(沙箱)"})[1],
                "reinstall_shell_from_cache": lambda *a, **k: (
                    calls["reinstall"].append((a, k)),
                    (True, "已重装(沙箱)"))[1],
            }
            for k, v in patches.items():
                saved[k] = getattr(dd, k)
                setattr(dd, k, v)
            try:
                rep = dd._refresh_published_shells_locked()
            finally:
                for k, v in saved.items():
                    setattr(dd, k, v)
            item = (rep.get("items") or [{}])[0]
            with open(os.path.join(target, "ui", "shell_version")) as f:
                sv = f.read().strip()
            return rep, item, calls, sv

        # P3a：占位图 + 容器有真图标 ⇒ 重新生成
        hits_a3 = []
        port_a3, sd_a3 = serve({"/favicon.svg": lambda: (MUSICHUB_SVG, "image/svg+xml")},
                               fallback=(MUSICHUB_INDEX, "text/html"), hits=hits_a3)
        try:
            rep, item, calls, sv = run_refresh("p3a", port_a3, with_icon=False)
            pub = calls["publish"]
            ok_args = False
            if len(pub) == 1:
                a, k = pub[0]
                ok_args = (a and a[0] == "musichub"
                           and k.get("bypass_version_gate") is True
                           and k.get("force") is True
                           and k.get("version") == "1.2.68"
                           and k.get("mode") == dd.MODE_DIRECT)
            add("P3a1", "占位图旧壳 + 容器有真图标 ⇒ action=updated 且 publish_to_desktop 调 1 次",
                item.get("action") == "updated" and len(pub) == 1,
                (item.get("action"), len(pub), item.get("message")))
            add("P3a2", "publish 参数正确（bypass_version_gate/force/version=1.2.68/direct）",
                ok_args, pub)
            add("P3a3", "未走「只改标记」（shell_version 仍 1.2.67）、未走缓存原样重装",
                sv == "1.2.67" and len(calls["reinstall"]) == 0,
                (sv, len(calls["reinstall"])))
            add("P3a4", "过程真的只读探测了容器图标（HTTP 请求 > 0）",
                len(hits_a3) > 0, len(hits_a3))
        finally:
            sd_a3()

        # P3b：占位图 + 容器无图标 ⇒ 只改标记
        port_b3, sd_b3 = serve({}, fallback=(PLAIN_INDEX, "text/html"))
        try:
            rep, item, calls, sv = run_refresh("p3b", port_b3, with_icon=False)
            add("P3b", "占位图旧壳 + 容器仍无图标 ⇒ action=marked，不改重装，shell_version→1.2.68",
                item.get("action") == "marked" and not calls["publish"]
                and not calls["reinstall"] and sv == "1.2.68",
                (item.get("action"), len(calls["publish"]), sv,
                 item.get("message")))
        finally:
            sd_b3()

        # P3c：真图标壳（内容一致）⇒ 只改标记且零 HTTP 探测
        hits_c3 = []
        port_c3, sd_c3 = serve({"/favicon.svg": lambda: (MUSICHUB_SVG, "image/svg+xml")},
                               fallback=(MUSICHUB_INDEX, "text/html"), hits=hits_c3)
        try:
            rep, item, calls, sv = run_refresh("p3c", port_c3, with_icon=True)
            add("P3c", "真图标壳（内容一致）⇒ action=marked、零 HTTP 探测、不调 publish",
                item.get("action") == "marked" and not calls["publish"]
                and not calls["reinstall"] and len(hits_c3) == 0 and sv == "1.2.68",
                (item.get("action"), len(hits_c3), sv))
        finally:
            sd_c3()

        # P3d：真图标壳（内容不同）⇒ 照旧缓存重装（v1.2.64 行为）
        rep, item, calls, sv = run_refresh("p3d", 9984, with_icon=True, tamper=True)
        add("P3d", "真图标壳（内容不同）⇒ 照旧走缓存原样重装（不调 publish）",
            item.get("action") == "updated" and len(calls["reinstall"]) == 1
            and not calls["publish"],
            (item.get("action"), len(calls["reinstall"]), len(calls["publish"])))
    finally:
        try:
            shutil.rmtree(work, ignore_errors=True)
        except Exception:
            pass
        if _old_host is None:
            os.environ.pop("FNHUB_DOCKER_HOST", None)
        else:
            os.environ["FNHUB_DOCKER_HOST"] = _old_host
        if old_de is not None:
            sys.modules["desktop_entry"] = old_de
    return out


# ---------------------------------------------------------------------------
# 变异器（只改临时副本）
# ---------------------------------------------------------------------------
def _replace_once(src, old, new, tag):
    if old not in src:
        raise RuntimeError("%s 变异器失效：找不到目标代码" % tag)
    return src.replace(old, new, 1)


def mut_kill_placeholder_detect(ui_dir):
    """M1：占位图识别失灵 —— shell_icon_is_placeholder 恒 False（退回 v1.2.64 只改标记）。"""
    p = os.path.join(ui_dir, "docker_desktop.py")
    src = open(p, encoding="utf-8").read()
    old = ("    try:\n"
           "        import tarfile as _tarfile\n"
           "        data = b\"\"\n"
           "        with _tarfile.open(fpk_path, \"r:gz\") as tf:")
    src = _replace_once(src, old,
                        "    return False\n"
                        "    try:\n"
                        "        import tarfile as _tarfile\n"
                        "        data = b\"\"\n"
                        "        with _tarfile.open(fpk_path, \"r:gz\") as tf:",
                        "M1")
    open(p, "w", encoding="utf-8").write(src)


def mut_regen_without_probe(ui_dir):
    """M2：占位图就重生成，不先问容器有没有真图标。"""
    p = os.path.join(ui_dir, "docker_desktop.py")
    src = open(p, encoding="utf-8").read()
    old = "    if icon_big:\n        return True, ("
    src = _replace_once(src, old, "    if True:\n        return True, (", "M2")
    open(p, "w", encoding="utf-8").write(src)


def mut_refresh_always_mark(ui_dir):
    """M3：刷新函数无视 recheck 结论，永远只改版本标记。"""
    p = os.path.join(ui_dir, "docker_desktop.py")
    src = open(p, encoding="utf-8").read()
    old = ("                if not _regen_for_icon:\n"
           "                    _ok_m, _msg_m = mark_shell_version(pkg, cur_app)")
    src = _replace_once(src, old,
                        "                if True:\n"
                        "                    _ok_m, _msg_m = mark_shell_version(pkg, cur_app)",
                        "M3")
    open(p, "w", encoding="utf-8").write(src)


def mut_placeholder_too_wide(ui_dir):
    """M4：占位图判定过宽 —— 任何能解码的 PNG 都算占位图。"""
    p = os.path.join(ui_dir, "docker_desktop.py")
    src = open(p, encoding="utf-8").read()
    old = ("                if row[i:i + 4] != first:\n"
           "                    return False\n")
    src = _replace_once(src, old,
                        "                if False:\n"
                        "                    return False\n", "M4")
    open(p, "w", encoding="utf-8").write(src)


MUTATIONS = [
    ("M1", "占位图识别失灵（is_ph 恒 False）", mut_kill_placeholder_detect,
     ["P1a", "P2a", "P3a1"]),
    ("M2", "占位图就重生成、不先探容器", mut_regen_without_probe,
     ["P2b", "P3b"]),
    ("M3", "刷新时永远只改标记", mut_refresh_always_mark, ["P3a1"]),
    ("M4", "占位图判定过宽（任何 PNG 都算）", mut_placeholder_too_wide,
     ["P1b", "P2c", "P3c"]),
]


def _child(ui_dir):
    res = run_core(ui_dir)
    print("RESULT_JSON:" + json.dumps(res, ensure_ascii=False))
    return 0


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--emit-json":
        return _child(sys.argv[2])

    print("探针 UI 目录: %s" % UI)
    real = run_core(UI)
    passed = 0
    failed = []
    for it in real:
        if it["ok"]:
            passed += 1
            print("  ✓ [%s] %s" % (it["id"], it["name"]))
        else:
            failed.append(it)
            print("  ✗ [%s] %s  %s" % (it["id"], it["name"], it["detail"]))

    print("\n=== 变异测试（防假绿：每个变异都必须让指定断言变红）===")
    mut_fail = []
    for name, desc, mutator, expect_red in MUTATIONS:
        tmp = tempfile.mkdtemp(prefix="probe_phrefresh_%s_" % name)
        try:
            ui_copy = os.path.join(tmp, "ui")
            shutil.copytree(UI, ui_copy,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc",
                                                          ".DS_Store"))
            mutator(ui_copy)
            proc = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "--emit-json", ui_copy],
                capture_output=True, text=True, timeout=240)
            line = ""
            for ln in proc.stdout.splitlines():
                if ln.startswith("RESULT_JSON:"):
                    line = ln[len("RESULT_JSON:"):]
            if not line:
                print("  ✗ %s 子进程没产出结果 rc=%s" % (name, proc.returncode))
                print(proc.stderr[-500:])
                mut_fail.append((name, "no-json"))
                continue
            res = json.loads(line)
            res_map = {r["id"]: r["ok"] for r in res}
            red = sorted([cid for cid, ok in res_map.items() if not ok])
            hit = [cid for cid in expect_red if cid in red]
            ok_red = len(hit) == len(expect_red)
            mostly_ok = (len(res) - len(red)) >= len(res) // 2
            print("  --- %s %s ---" % (name, desc))
            print("      变红断言: %s" % (", ".join(red) if red else "（无）"))
            print("  %s [%s-1] 指定断言变红（期望 %s）"
                  % ("✓" if ok_red else "✗", name, "/".join(expect_red)))
            print("  %s [%s-2] 多数断言仍通过（%d/%d）"
                  % ("✓" if mostly_ok else "✗", name, len(res) - len(red), len(res)))
            if not ok_red:
                mut_fail.append((name, "expect %s red, got %s" % (expect_red, red)))
            if not mostly_ok:
                mut_fail.append((name, "too many red: %s" % red))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    total_pass = passed + (len(MUTATIONS) * 2 - len(mut_fail))
    total_fail = len(failed) + len(mut_fail)
    print("\n" + "=" * 62)
    print("结果：通过 %d 项 / 失败 %d 项" % (total_pass, total_fail))
    if failed or mut_fail:
        print("失败明细：")
        for it in failed:
            print("  ✗ [%s] %s  %s" % (it["id"], it["name"], it["detail"]))
        for n, d in mut_fail:
            print("  ✗ 变异 %s：%s" % (n, d))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
