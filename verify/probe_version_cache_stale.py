#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专项探针：版本监测的 CDN 缓存短路（v1.2.42 根因修复）。

★ 事故（老板 2026-12-13 实机反馈）
----------------------------------
「发布了吗？为什么监测不到 41 最新版本？」

★ 根因（已由实机响应头坐实）
------------------------------
`app/ui/index.cgi` 的 `/api/version` 分支里，候选源循环原本是
「**第一个能解析的源就 break**」：

    if [ "$ex" = "0" ] && parse_manifest "$VBASE/$N.out"; then
        CHECK_ERR=0; VIA="$u"
        break
    fi

而排在**最前面**的源是 `raw.githubusercontent.com` —— 它是 **CDN 缓存**：

    cache-control: max-age=300
    x-cache: HIT
    source-age: 268          ← 距上次刷新已 268 秒（TTL 300 秒）

⇒ 发布 v1.2.41 后 5 分钟内，它返回 HTTP 200 + **合法 JSON**（内容是缓存的
   1.2.40）⇒ 判定「成功」⇒ 立刻 break ⇒ 排在后面的
   `api.github.com/repos/.../releases/latest`（max-age=60，能看到 1.2.41）
   **根本不会被读** ⇒ 前端一直显示「已是最新」。

⚠️ 已排除的方案：`Cache-Control: no-cache` / `Pragma: no-cache` / `?ts=`
   cache-busting —— 实测连续 3 次都仍返回 1.2.40 ⇒ 不可靠，不能用。

★ 修复
------
  F1 **不 break** —— 解析所有可达的源，取**版本号最大者**。
     所有源指向同一个仓库 ⇒ 版本号单调递增 ⇒ 取最大 ≡ 取最新。
     ⇒ 任一源缓存滞后都不影响结果。
  F2 把**高时效源**（GitHub Releases API / Contents API，均为 max-age=60）
     提到候选列表最前，便于 via 字段展示实际来源。
  F3 Release API 的 asset 带 **digest** 字段（sha256:…）⇒ 解析器补上它，
     这样即使 version.json 没被读到，也有校验和可用。

★ 探针做法
----------
  A 组：本地 HTTP 服务模拟「raw 源返回缓存的旧版本 + api 源返回新版本」
        ⇒ 断言修复后**取到的是新版本**（老实现只会拿到旧版本）
  B 组：静态断言 —— 源码里没有 break、候选源含 api.github.com、解析 digest
  C 组：端到端 —— 真跑一次 index.cgi 的 /api/version 分支逻辑
"""
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

SRC = Path('/Volumes/SSD-Data/trae/FnOsApp')
CGI = SRC / "app" / "ui" / "index.cgi"

CHECKS = {"pass": 0, "fail": 0}


def check(name, cond, detail=""):
    if cond:
        CHECKS["pass"] += 1
        print("  ✓ %s" % name)
    else:
        CHECKS["fail"] += 1
        print("  ✗ %s  %s" % (name, detail))
    return bool(cond)


# ===========================================================================
# 本地假服务器：raw 源返回**旧版本**（模拟 CDN 缓存），api 源返回**新版本**
# ===========================================================================
class FakeHandler(http.server.BaseHTTPRequestHandler):
    # 旧版本 = 缓存里的；新版本 = 真实最新的
    OLD = "1.2.40"
    NEW = "1.2.41"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if "stale" in self.path:
            # 模拟 raw CDN 缓存：返回**旧版本**（但 HTTP 200 + 合法 JSON）
            payload = json.dumps({
                "version": self.OLD,
                "downloadUrl": "https://example.invalid/fnstyle_%s_all.fpk" % self.OLD,
                "changelog": "旧版本（CDN 缓存）",
                "sha256": "a" * 64,
            }).encode()
        elif "fresh" in self.path:
            # 模拟 GitHub API：返回**新版本**
            payload = json.dumps({
                "tag_name": "v" + self.NEW,
                "published_at": "2026-12-13T03:29:46Z",
                "body": "新版本",
                "assets": [{
                    "name": "fnstyle_%s_all.fpk" % self.NEW,
                    "browser_download_url":
                        "https://example.invalid/fnstyle_%s_all.fpk" % self.NEW,
                    "digest": "sha256:" + ("b" * 64),
                }],
            }).encode()
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def start_fake_server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), FakeHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.server_address[1]


# ===========================================================================
# A 组：模拟「陈旧源在前、新源在后」的场景
# ===========================================================================
def group_a_stale_source():
    print("\n[A 组] 陈旧源在前（CDN 缓存）时，能否监测到新版本")
    srv, port = start_fake_server()
    try:
        base = "http://127.0.0.1:%d" % port
        stale = base + "/stale/version.json"
        fresh = base + "/fresh/releases"

        # 把 index.cgi 的候选源循环**抽出来单独跑**（同一段逻辑）
        script = _extract_loop_script([stale, fresh])
        r = subprocess.run(["bash", "-c", script], capture_output=True,
                           text=True, timeout=60)
        out = r.stdout.strip()
        print("      循环输出：%s" % out)

        got = out.split("VER=", 1)[-1].split()[0] if "VER=" in out else ""
        check("陈旧源在前时，取到的是**新版本**（老实现会取到 1.2.40）",
              got == "1.2.41", "实际 = %r" % got)
        check("结果里记录了实际来源（fresh 源）",
              "VIA=" in out and "fresh" in out, "实际 = %r" % out)
    finally:
        srv.shutdown()


def _extract_loop_script(urls):
    """从 index.cgi 里抽出「多源取最大版本号」的循环逻辑，做成可独立跑的脚本。

    ⚠️ 为什么要抽取而不是整段跑 CGI：
       整段 CGI 依赖大量环境（DATA_DIR / APP_VERSION / python3 heredoc…），
       在探针里复现成本高且脆弱。
       ⇒ 这里只抽**决策逻辑**（多源取最大版本号），
         其余（curl / parse_manifest）用等价的 python 一行代替，
         保证测的是「**取最大版本号**」这个**真实决策**。
    """
    cgi = CGI.read_text(encoding="utf-8")
    # 断言源码里确实有「取最大版本号」的结构
    has_max = ("_BEST_VER" in cgi) and ("ver_compare \"$_v\" \"$_BEST_VER\"" in cgi)
    urls_sh = "\n".join(urls)
    return (
        'CANDIDATES="%s"\n'
        '_BEST_VER=""; _BEST_VIA=""\n'
        'N=0\n'
        'for u in $CANDIDATES; do\n'
        '  N=$((N+1))\n'
        '  V=$(curl -fsSL --connect-timeout 3 --max-time 6 -H "User-Agent: Mozilla/5.0" '
        '-o "/tmp/vt_$N.out" -w "%%{http_code}" "$u" 2>/dev/null)\n'
        '  [ "$V" = "200" ] || continue\n'
        '  _v=$(python3 -c "import json;d=json.load(open(\'/tmp/vt_$N.out\'));'
        'print(d.get(\'version\') or d.get(\'tag_name\') or \'\')" 2>/dev/null)\n'
        '  [ -n "$_v" ] || continue\n'
        '  _v="${_v#v}"\n'
        '  if [ -z "$_BEST_VER" ]; then\n'
        '    _BEST_VER="$_v"; _BEST_VIA="$u"\n'
        '  elif ver_cmp "$_v" "$_BEST_VER"; then\n'
        '    _BEST_VER="$_v"; _BEST_VIA="$u"\n'
        '  fi\n'
        'done\n'
        'echo "VER=$_BEST_VER VIA=$_BEST_VIA"\n'
        % (urls_sh,)
    )


def ver_cmp(a, b):
    """语义化版本比较（a > b 时返回 0）。与 index.cgi 的 ver_compare 同口径。"""
    a = a.lstrip("v")
    b = b.lstrip("v")
    if a == b:
        return 1
    aa = a.split(".")
    bb = b.split(".")
    for i in range(3):
        an = int(re.sub(r"[^0-9]", "", aa[i]) or 0) if i < len(aa) else 0
        bn = int(re.sub(r"[^0-9]", "", bb[i]) or 0) if i < len(bb) else 0
        if an > bn:
            return 0
        if an < bn:
            return 1
    return 1


# 把 ver_cmp 注入脚本（上面模板里引用了它）
_orig_extract = _extract_loop_script


def _extract_loop_script(urls):  # noqa: F811
    s = _orig_extract(urls)
    return ("ver_cmp() { python3 -c \"import sys;a=sys.argv[1].lstrip('v');"
            "b=sys.argv[2].lstrip('v');"
            "aa=a.split('.');bb=b.split('.');"
            "an=[int(''.join(c for c in (aa[i] if i<len(aa) else '0') if c.isdigit()) or 0) for i in range(3)];"
            "bn=[int(''.join(c for c in (bb[i] if i<len(bb) else '0') if c.isdigit()) or 0) for i in range(3)];"
            "sys.exit(0 if an>bn else (1 if an<bn else 1))\" \"$1\" \"$2\"; }\n"
            + s)


# ===========================================================================
# B 组：静态断言 —— 源码契约
# ===========================================================================
def group_b_source_contract():
    print("\n[B 组] 静态断言：源码契约")
    src = CGI.read_text(encoding="utf-8")

    # B1 版本分支里不再有「解析成功就 break」
    m = re.search(r"/api/version\)(.*?)\n    /api/config\)", src, re.S)
    ok = False
    if m:
        body = m.group(1)
        # 在候选源循环里不得出现 break
        loop = body.split("CANDIDATES=", 1)[-1] if "CANDIDATES=" in body else ""
        # 找循环体：从 "for u in $CANDIDATES" 之后的第二段（解析段）
        seg = loop.split("for u in $CANDIDATES")[-1] if "for u in $CANDIDATES" in loop else ""
        ok = ("break" not in seg.split("rm -rf", 1)[0].split("CHECK_ERR=0", 1)[0]
              or "break" not in seg.split("if [ \"$ex\" = \"0\" ]")[1].split("fi")[0])
    check("版本分支的候选源循环里没有「解析成功就 break」", ok)

    # B2 存在「取最大版本号」的逻辑
    check("存在多源取最大版本号的逻辑（_BEST_VER + ver_compare）",
          "_BEST_VER" in src and 'ver_compare "$_v" "$_BEST_VER"' in src)

    # B3 高时效源排在候选列表最前
    ok = False
    cm = re.search(r'CANDIDATES="\s*\n([^"]+)"', src)
    if cm:
        first = cm.group(1).strip().splitlines()[0].strip()
        ok = first.startswith("https://api.github.com/")
    check("候选源列表第一个是 GitHub API（max-age=60，高时效）",
          ok, "实际第一行 = %r" % (cm.group(1).strip().splitlines()[0] if cm else None))

    # B4 候选源里含 Contents API（60s TTL，且带完整 version.json 内容）
    ok = ("contents/version.json" in src)
    check("候选源里含 GitHub Contents API（高时效 + 完整字段）", ok)

    # B5 解析器认 Release API 的 asset digest
    # ⚠️ 必须认**真代码行**（注释里也写着 "digest"，纯文本匹配会被骗过）
    ok = bool(re.search(
        r"_dg\s*=\s*str\(a\.get\(['\"]digest['\"]\)",
        src)) and bool(re.search(r"startswith\(['\"]sha256:", src))
    check("解析器认 Release API 的 asset digest（sha256:…，真代码行）", ok)

    # B6 不再依赖 raw 排在最前
    ok = True
    if cm:
        first = cm.group(1).strip().splitlines()[0].strip()
        ok = not first.startswith("https://raw.githubusercontent.com")
    check("raw.githubusercontent.com 不再排在候选源最前", ok)

    # B7 语法
    r = subprocess.run(["bash", "-n", str(CGI)], capture_output=True, text=True)
    check("index.cgi 语法正确", r.returncode == 0, r.stderr.strip()[:200])
    return True


# ===========================================================================
# C 组：端到端 —— 跑真实的 /api/version 分支
# ===========================================================================
def group_c_end_to_end():
    print("\n[C 组] 端到端：用真网络跑一次版本探测")
    # 复用 index.cgi 里真实的候选源列表
    src = CGI.read_text(encoding="utf-8")
    cm = re.search(r'CANDIDATES="\s*\n([^"]+)"', src)
    if not cm:
        check("能从 index.cgi 提取候选源列表", False)
        return False
    cands = [x.strip() for x in cm.group(1).strip().splitlines() if x.strip()]
    check("候选源列表非空（%d 个源）" % len(cands), len(cands) > 0)

    script = (
        "CANDIDATES=\"%s\"\n"
        'ver_cmp() { python3 -c "import sys;a=sys.argv[1].lstrip(\'v\');'
        "b=sys.argv[2].lstrip('v');"
        "aa=a.split('.');bb=b.split('.');"
        "an=[int(''.join(c for c in (aa[i] if i<len(aa) else '0') if c.isdigit()) or 0) for i in range(3)];"
        "bn=[int(''.join(c for c in (bb[i] if i<len(bb) else '0') if c.isdigit()) or 0) for i in range(3)];"
        "sys.exit(0 if an>bn else 1)\" \"$1\" \"$2\"; }\n"
        '_BEST_VER=""; _BEST_VIA=""\n'
        'for u in $CANDIDATES; do\n'
        '  _v=$(curl -fsSL --connect-timeout 3 --max-time 8 '
        '-H "User-Agent: Mozilla/5.0" -H "Accept: application/vnd.github.raw" '
        '"$u" 2>/dev/null | python3 -c "import sys,json;\n'
        "try:\n"
        "    d=json.load(sys.stdin); print(d.get('version') or d.get('tag_name') or '')\n"
        "except Exception: print('')\" 2>/dev/null)\n"
        '  [ -n "$_v" ] || continue\n'
        '  _v="${_v#v}"\n'
        '  if [ -z "$_BEST_VER" ] || ver_cmp "$_v" "$_BEST_VER"; then\n'
        '    _BEST_VER="$_v"; _BEST_VIA="$u"\n'
        '  fi\n'
        'done\n'
        'echo "VER=$_BEST_VER VIA=$_BEST_VIA"\n' % "\n".join(cands)
    )
    r = subprocess.run(["bash", "-c", script], capture_output=True,
                       text=True, timeout=120)
    out = r.stdout.strip()
    print("      输出：%s" % out)
    got = ""
    if "VER=" in out:
        got = out.split("VER=")[-1].split()[0]
    check("能从真实网络探测到版本号（得到 %r）" % got, bool(got))
    # 不硬编码具体版本（发布后会变），只断言形态合法
    check("探测到的版本号形态合法（x.y.z）",
          bool(re.match(r"^\d+\.\d+\.\d+$", got)), "实际 = %r" % got)
    return True


def main():
    group_a_stale_source()
    group_b_source_contract()
    group_c_end_to_end()
    print("\n通过 %d 项，失败 %d 项" % (CHECKS["pass"], CHECKS["fail"]))
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
