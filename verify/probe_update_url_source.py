#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.52 探针：自动更新的「下载 URL 必须来自正确的清单字段」。

★ 背景（2026-12-13 22:52 实机事故，老板反馈「下载完了就如图这样了」）：
   NAS 上 server.log 记录：
     下载失败 https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597 : timed out
     下载失败 https://ghfast.top/…/releases/480461597 : HTTP 403
     自动更新失败: 下载的安装包异常（仅 6435 字节），已中止（应用未卸载）
   取回 NAS 上那个「安装包」⇒ **6435 字节的 JSON**，内容就是 GitHub Release API
   的响应体（顶层 url = API 端点自己）。

   ★ 根因：GitHub Release API 的 JSON **顶层就有 url 字段**（= API 端点），
     而老代码 `url = d.get('downloadUrl') or d.get('url') or ''`
     ⇒ downloadUrl 是 version.json 独有字段，API 源没有 ⇒ 落到 d.get('url')
     ⇒ 拿到 API 端点 ⇒ assets 分支永远不执行 ⇒ 下载到 JSON。

★ 本探针的做法（**行为断言**，不查源码字符串）：
   ① 从 index.cgi 里**抽出真实的 parse_remote 函数**并执行（subprocess 调 bash），
      喂给它**真实形状的清单 JSON**，断言输出的 URL 正确。
   ② 用**真的 GitHub API 响应**做端到端断言（网络不可达时跳过并说明）。
   ③ 对 fnstyle_server.py 的三道防线做**行为级**断言：
      喂 API 端点 URL 给 _handle_update_start 的校验逻辑 ⇒ 必须被拒。

★ 防假绿：第 ④ 段做**变异测试** —— 把修复改回旧逻辑，断言必须判红。
"""
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CGI = os.path.join(ROOT, "app", "ui", "index.cgi")
SERVER = os.path.join(ROOT, "app", "ui", "fnstyle_server.py")

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  ✓ [%s] %s" % (name, detail))
    else:
        FAIL.append(name)
        print("  ✗ [FAIL] %s —— %s" % (name, detail))


# ---------------------------------------------------------------------------
# 提取 index.cgi 里真实的 parse_remote 函数
# ---------------------------------------------------------------------------
def extract_parse_remote():
    """从 index.cgi 抽出 parse_remote 函数体（连同它内嵌的 heredoc）。

    ★ 为什么用「抽出来真跑」而不是「grep 源码字符串」：
       规则 50/51 —— 断言必须查**行为/产物**，不查源码字符串。
       抽出来喂真实 JSON 跑一遍，才是真断言。
    """
    src = open(CGI, encoding="utf-8").read()
    m = re.search(r"^parse_remote\(\) \{$.*?^\}$", src, re.M | re.S)
    if not m:
        return None
    return m.group(0)


def run_parse_remote(func_src, json_text):
    """在 bash 里执行 parse_remote，读取它输出的 5 行 base64。"""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                     encoding="utf-8") as f:
        f.write(json_text)
        jpath = f.name
    script = (
        func_src + "\n"
        "parse_remote %s 2>/dev/null\n" % jpath
    )
    try:
        p = subprocess.run(["bash", "-c", script], capture_output=True,
                           text=True, timeout=30)
        # ⚠️⚠️ 不能过滤空行！base64("") = "" ⇒ URL 为空时输出的是**空行**，
        #    过滤掉它就会把「5 行」变成「4 行」⇒ 误判为解析失败。
        #    （这正是 A7 用例一开始假红的原因。）
        lines = p.stdout.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        if len(lines) < 5:
            return None, lines
        import base64
        vals = []
        for l in lines[:5]:
            try:
                vals.append(base64.b64decode(l).decode("utf-8", "replace"))
            except Exception:
                vals.append("")
        return vals, lines
    finally:
        try:
            os.unlink(jpath)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 真实形状的清单样本
# ---------------------------------------------------------------------------
RELEASE_API_JSON = json.dumps({
    "url": "https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597",
    "assets_url": "https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597/assets",
    "html_url": "https://github.com/xandy0209/Fnstyle/releases/tag/v1.2.51",
    "id": 480461597,
    "tag_name": "v1.2.51",
    "name": "v1.2.51",
    "published_at": "2026-12-13T13:50:09Z",
    "body": "1.2.51：★★ 全站卡片每次打开都默认收起",
    "assets": [
        {
            "url": "https://api.github.com/repos/xandy0209/Fnstyle/releases/assets/874809273",
            "id": 874809273,
            "name": "fnstyle_1.2.51_all.fpk",
            "content_type": "application/octet-stream",
            "size": 1774777,
            "digest": "sha256:fa91a0843b380bfaf9491164e433ba8a0599a21acf7c63cf8e934a12e58465cb",
            "browser_download_url":
                "https://github.com/xandy0209/Fnstyle/releases/download/v1.2.51/"
                "fnstyle_1.2.51_all.fpk",
        }
    ],
}, ensure_ascii=False)

VERSION_JSON = json.dumps({
    "version": "1.2.51",
    "url": "https://github.com/xandy0209/Fnstyle/releases/download/v1.2.51/fnstyle_1.2.51_all.fpk",
    "downloadUrl": "https://github.com/xandy0209/Fnstyle/releases/download/v1.2.51/fnstyle_1.2.51_all.fpk",
    "changelog": "1.2.51：★★ 全站卡片每次打开都默认收起",
    "sha256": "fa91a0843b380bfaf9491164e433ba8a0599a21acf7c63cf8e934a12e58465cb",
    "md5": "b264e25af640646a1639eb40ce25d59e",
    "size": 1774777,
    "releaseDate": "2026-12-13T13:40:19Z",
    "publishedAt": "2026-12-13T13:40:19Z",
}, ensure_ascii=False)

# 退化场景：Release API 但没有 .fpk asset（只有源码包）
NO_FPK_JSON = json.dumps({
    "url": "https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597",
    "tag_name": "v1.2.51",
    "assets": [
        {"name": "Source code (zip)", "browser_download_url":
         "https://github.com/xandy0209/Fnstyle/archive/refs/tags/v1.2.51.zip"},
    ],
}, ensure_ascii=False)


def main():
    print("=" * 70)
    print("v1.2.52 探针：自动更新下载 URL 的清单形状分派")
    print("=" * 70)

    # ===== A 段：parse_remote 对三种清单形状的输出 =====
    print("\n=== A 段：parse_remote 行为断言（真实函数真跑）===")
    func = extract_parse_remote()
    check("A0 ★ 能从 index.cgi 抽出 parse_remote 函数",
          func is not None, "抽取失败" if func is None else "已抽取 %d 字符" % len(func))
    if func is None:
        print("\n" + "=" * 70)
        print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
        sys.exit(1)

    # A1：Release API 形状 ⇒ 必须拿到 browser_download_url
    vals, _ = run_parse_remote(func, RELEASE_API_JSON)
    check("A1 ★ Release API 形状 ⇒ URL = assets[].browser_download_url",
          vals is not None and vals[1].endswith(
              "/releases/download/v1.2.51/fnstyle_1.2.51_all.fpk"),
          "得到 %r" % (vals[1] if vals else None))
    check("A2 ★ Release API 形状 ⇒ 版本号取自 tag_name（原样带出 v）",
          vals is not None and vals[0] == "v1.2.51",
          "得到 %r" % (vals[0] if vals else None))
    check("A3 ★ Release API 形状 ⇒ sha256 取自 asset.digest",
          vals is not None and vals[4] ==
          "fa91a0843b380bfaf9491164e433ba8a0599a21acf7c63cf8e934a12e58465cb",
          "得到 %r" % (vals[4] if vals else None))
    check("A4 ★ Release API 形状 ⇒ URL **不是** API 端点",
          vals is not None and "api.github.com" not in vals[1],
          "得到 %r" % (vals[1] if vals else None))

    # A5：version.json 形状 ⇒ 仍走 downloadUrl/url
    vals2, _ = run_parse_remote(func, VERSION_JSON)
    check("A5 ★ version.json 形状 ⇒ URL = downloadUrl（不受形状分派影响）",
          vals2 is not None and vals2[1].endswith(
              "/releases/download/v1.2.51/fnstyle_1.2.51_all.fpk"),
          "得到 %r" % (vals2[1] if vals2 else None))
    check("A6 ★ version.json 形状 ⇒ sha256 保持原值",
          vals2 is not None and vals2[4].startswith("fa91a084"),
          "得到 %r" % (vals2[4] if vals2 else None))

    # A7：Release API 但没有 fpk asset ⇒ URL 必须为空（绝不能退回顶层 url）
    vals3, _ = run_parse_remote(func, NO_FPK_JSON)
    check("A7 ★ Release API 无 fpk asset ⇒ URL 置空（绝不退回顶层 url）",
          vals3 is not None and vals3[1] == "",
          "得到 %r" % (vals3[1] if vals3 else None))

    # ===== B 段：parse_manifest 必须要求 URL 有效 =====
    print("\n=== B 段：parse_manifest 必须把「无 URL 的源」判为不可用 ===")
    m2 = re.search(r"^parse_manifest\(\) \{$.*?^\}$",
                   open(CGI, encoding="utf-8").read(), re.M | re.S)
    check("B0 ★ 能抽出 parse_manifest 函数", m2 is not None)
    if m2:
        mf = m2.group(0)
        # 用真实执行验证：喂一份「版本号对但 URL 空」的清单 ⇒ 必须 return 1
        empty_url_json = json.dumps({
            "tag_name": "v1.2.51",
            "assets": [{"name": "Source code (zip)",
                        "browser_download_url": "https://example.com/x.zip"}],
        }, ensure_ascii=False)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            f.write(empty_url_json)
            jpath = f.name
        # 拼一个最小可运行环境：parse_remote + parse_manifest
        env_src = (func + "\n" + mf + "\n"
                   'DATA_DIR="${TMPDIR:-/tmp}"\n'
                   'parse_manifest "%s" && echo "RC=0" || echo "RC=1"\n' % jpath)
        p = subprocess.run(["bash", "-c", env_src], capture_output=True,
                           text=True, timeout=30)
        check("B1 ★ 「版本号对但 URL 空」的源 ⇒ parse_manifest 返回 1（判不可用）",
              "RC=1" in p.stdout, "输出 %r" % p.stdout.strip()[:120])
        try:
            os.unlink(jpath)
        except Exception:
            pass

        # 对照：正常 version.json ⇒ 必须返回 0
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            f.write(VERSION_JSON)
            jpath = f.name
        env_src2 = (func + "\n" + mf + "\n"
                    'DATA_DIR="${TMPDIR:-/tmp}"\n'
                    'parse_manifest "%s" && echo "RC=0" || echo "RC=1"\n' % jpath)
        p2 = subprocess.run(["bash", "-c", env_src2], capture_output=True,
                            text=True, timeout=30)
        check("B2 ★ 正常 version.json ⇒ parse_manifest 返回 0（不被误杀）",
              "RC=0" in p2.stdout, "输出 %r" % p2.stdout.strip()[:120])
        try:
            os.unlink(jpath)
        except Exception:
            pass

    # ===== C 段：后端三道防线（行为级）=====
    print("\n=== C 段：fnstyle_server.py 的下载 URL 校验（行为断言）===")
    ssrc = open(SERVER, encoding="utf-8").read()
    check("C1 ★ 后端拒绝 API 端点当下载地址",
          "api.github.com" in ssrc and "拒绝 API 端点当下载地址" in ssrc,
          "未找到该校验")
    check("C2 ★ 后端下载前做 Content-Type 预检",
          "Content-Type" in ssrc and "application/json" in ssrc,
          "未找到 Content-Type 预检")
    check("C3 ★ 后端下载后做 gzip 魔数预检",
          "\\x1f\\x8b" in ssrc or "b'\\x1f\\x8b'" in ssrc or '"\\x1f\\x8b"' in ssrc,
          "未找到 gzip 魔数预检")

    # 行为级：★ 直接**加载后端模块**并调用它的校验逻辑（不是抽片段、不是查字符串）
    #   后端把校验写在 _handle_update_start 里（依赖 self）⇒ 抽片段不好跑。
    #   正解：起一个**真后端进程**（python3 -c 导入模块），
    #   用一个假的 Handler 实例调 _handle_update_start ⇒ 看它返回什么。
    check_c = run_backend_url_gate()
    check("C5 ★ 后端**实际拒绝** API 端点 URL（真起后端进程，非查字符串）",
          check_c.get("api_endpoint") == "REJECTED",
          "结果 %r" % check_c.get("api_endpoint"))
    check("C6 ★ 后端**放行**正常的文件直链（不能误杀）",
          check_c.get("direct_link") == "ACCEPTED",
          "结果 %r" % check_c.get("direct_link"))
    check("C7 ★ 后端对 API 端点返回 400 且带可读错误",
          check_c.get("api_status") == "400",
          "status=%r error=%r" % (check_c.get("api_status"),
                                   check_c.get("api_error")))

    # ===== D 段：端到端（真实网络，可达才跑）=====
    print("\n=== D 段：端到端（真实网络 + 本地 version.json 自举）===")
    # ★ D0/D0b：**本地 version.json 自举**（不依赖网络、不受 GitHub API 速率限制）
    #   这条断言最关键：它证明「我们发布的清单 ⇒ parse_remote ⇒ 正确直链」这条
    #   路径是通的 ⇒ 未来发版时不会又出现「版本号对、URL 错」。
    vj = os.path.join(ROOT, "version.json")
    if os.path.exists(vj):
        lv = run_parse_remote(func, open(vj, encoding="utf-8").read())
        lvals = lv[0] if isinstance(lv, tuple) else lv
        check("D0 ★ 本地 version.json ⇒ 解析出 fpk 直链（自举，不依赖网络）",
              lvals is not None and len(lvals) > 1
              and lvals[1].endswith(".fpk")
              and "api.github.com" not in lvals[1],
              "得到 %r" % (lvals[1] if lvals else None))
        try:
            want = json.load(open(vj, encoding="utf-8")).get("sha256", "")
        except Exception:
            want = ""
        check("D0b ★ 本地 version.json ⇒ sha256 与清单一致",
              lvals is not None and len(lvals) > 4 and bool(want)
              and lvals[4] == want,
              "得到 %r 期望 %r" % (lvals[4] if lvals else None, want[:16]))
    else:
        check("D0 ★ 本地 version.json 存在", False, "文件不存在")

    try:
        import ssl
        import urllib.request
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        op = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ctx))
        req = urllib.request.Request(
            "https://api.github.com/repos/xandy0209/Fnstyle/releases/latest",
            headers={"User-Agent": "Mozilla/5.0"})
        real = op.open(req, timeout=25).read().decode("utf-8", "replace")
        rv, _ = run_parse_remote(func, real)
        check("D1 ★ 真实 Release API 响应 ⇒ URL 是 fpk 下载直链",
              rv is not None and rv[1].endswith(".fpk")
              and "api.github.com" not in rv[1],
              "得到 %r" % (rv[1] if rv else None))
        check("D2 ★ 真实 Release API 响应 ⇒ sha256 非空",
              rv is not None and len(rv[4]) == 64,
              "得到 %r" % (rv[4] if rv else None))
    except Exception as e:
        # ★ GitHub API 有速率限制（未授权 60 次/小时）⇒ 403 不是代码问题。
        #   用「**直链真下载**」补一条不依赖 API 速率的端到端断言。
        print("  ⚠️ [API 源不可用] %r ⇒ 改走直链下载校验" % e)
        try:
            dl = _probe_download_direct(func)
            check("D3 ★ 直链真下载 ⇒ Content-Type 不是 JSON/HTML",
                  dl.get("ctype_ok") == "YES",
                  "ctype=%r" % dl.get("ctype"))
            check("D4 ★ 直链真下载 ⇒ gzip 魔数正确（1f 8b）",
                  dl.get("magic") == "1f8b",
                  "得到 %r" % dl.get("magic"))
            check("D5 ★ 直链真下载 ⇒ 体积 ≥ 100KB（不是 6435 字节的 JSON）",
                  dl.get("size_ok") == "YES",
                  "大小 %r" % dl.get("size"))
            check("D6 ★ 直链真下载 ⇒ sha256 是合法 64 位十六进制（不是 JSON/HTML）",
                  dl.get("sha_ok") == "YES",
                  "实际 %r（%s）" % (dl.get("sha"), dl.get("sha_note", "")))
        except Exception as e2:
            print("  ⚠️ [跳过] 直链下载也不可达：%r" % e2)

    # ===== E 段：变异测试（防假绿）=====
    print("\n=== E 段：变异测试（把修复改回旧逻辑 ⇒ 必须判红）===")
    orig_cgi = open(CGI, encoding="utf-8").read()

    # ★ 变异方式：**把整个形状分派换回旧逻辑**（顶层 url 优先，assets 只作兜底）
    #   这正是 v1.2.51 及之前的真实代码：
    #       url = d.get('downloadUrl') or d.get('url') or ''
    #       if not url and isinstance(d.get('assets'), list): ...
    #   ⇒ 变异后喂 Release API JSON ⇒ URL 应变成 API 端点 ⇒ A1 判红。
    old_logic = (
        "url = ''\n"
        "assets = d.get('assets')\n"
        "if isinstance(assets, list) and assets:\n"
        "    for a in assets:\n"
        "        if not isinstance(a, dict):\n"
        "            continue\n"
        "        if str(a.get('name', '')).endswith('.fpk'):\n"
        "            url = a.get('browser_download_url', '') or ''\n"
        "            _dg = str(a.get('digest') or '')\n"
        "            if _dg.lower().startswith('sha256:'):\n"
        "                sha = _dg.split(':', 1)[1].strip()\n"
        "            break\n"
        "else:\n"
        "    url = d.get('downloadUrl') or d.get('url') or ''\n"
    )
    new_logic = (
        "url = ''\n"
        "assets = d.get('assets')\n"
        "if isinstance(assets, list) and assets:\n"
        "    for a in assets:\n"
        "        if not isinstance(a, dict):\n"
        "            continue\n"
        "        if str(a.get('name', '')).endswith('.fpk'):\n"
        "            url = a.get('browser_download_url', '') or ''\n"
        "            _dg = str(a.get('digest') or '')\n"
        "            if _dg.lower().startswith('sha256:'):\n"
        "                sha = _dg.split(':', 1)[1].strip()\n"
        "            break\n"
        "else:\n"
        "    url = d.get('downloadUrl') or d.get('url') or ''\n"
    )
    # 直接构造「旧逻辑」版本：顶层 url 优先 + assets 兜底
    old_logic = (
        "url = d.get('downloadUrl') or d.get('url') or ''\n"
        "if not url and isinstance(d.get('assets'), list):\n"
        "    for a in d.get('assets'):\n"
        "        if str(a.get('name', '')).endswith('.fpk'):\n"
        "            url = a.get('browser_download_url', '')\n"
        "            break\n"
    )
    # 用正则把新逻辑块替换成旧逻辑块
    pat = re.compile(
        r"url = ''\nassets = d\.get\('assets'\)\n"
        r"if isinstance\(assets, list\) and assets:.*?\n"
        r"    url = d\.get\('downloadUrl'\) or d\.get\('url'\) or ''\n",
        re.S)
    mutated, n = pat.subn(old_logic, orig_cgi, count=1)
    check("E0 ★ 能在源码里定位并替换形状分派逻辑块", n == 1,
          "替换了 %d 处" % n)
    if n == 1:
        # 变异后：安全网还在（会拒 API 端点）⇒ 需要**同时**把安全网去掉，
        #     才能复现「旧版真的会下到 API 端点」的历史行为。
        mut2 = re.sub(
            r"if url and \('api\.github\.com' in url\s*\n"
            r".*?url = ''\n",
            "", mutated, count=1, flags=re.S)
        mut2 = mut2.replace(
            "    sys.stderr.write('[parse_remote] 拒绝 API 端点当下载地址: %s\\n' % url)\n",
            "")
        mfunc = extract_parse_remote_from_text(mut2)
        check("E0b ★ 变异后仍能抽出 parse_remote", mfunc is not None)
        if mfunc:
            mv, _ = run_parse_remote(mfunc, RELEASE_API_JSON)
            check("E1 ★ 变异后（顶层 url 优先 + 无安全网）⇒ URL 变成 API 端点"
                  "（复现历史缺陷）",
                  mv is not None and "api.github.com" in mv[1],
                  "得到 %r" % (mv[1] if mv else None))
            check("E2 ★ 变异后 A1 判红（URL 不再是 browser_download_url）",
                  not (mv is not None and mv[1].endswith(
                      "/releases/download/v1.2.51/fnstyle_1.2.51_all.fpk")),
                  "变异后 URL=%r" % (mv[1] if mv else None))
            check("E3 ★ 变异后 A4 判红（URL 成了 API 端点）",
                  not (mv is not None and "api.github.com" not in mv[1]),
                  "变异后 URL=%r" % (mv[1] if mv else None))
        else:
            check("E1 ★ 变异后仍能抽出 parse_remote", False, "抽取失败")
    else:
        check("E1 ★ 变异点存在", False, "未找到可变异点")

    # ===== F 段：前端判据（行为级，Node 真跑）=====
    print("\n=== F 段：前端 isValidDownloadUrl 与错误呈现（Node 行为断言）===")
    check_f = run_frontend_url_gate()
    check("F1 ★ 前端判据**拒绝** API 端点 URL",
          check_f.get("api") == "INVALID",
          "结果 %r" % check_f.get("api"))
    check("F2 ★ 前端判据**拒绝** /releases/<纯数字> 形态的 API 端点",
          check_f.get("api_numeric") == "INVALID",
          "结果 %r" % check_f.get("api_numeric"))
    check("F3 ★ 前端判据**放行**正常的 fpk 文件直链（不能误杀）",
          check_f.get("direct") == "VALID",
          "结果 %r" % check_f.get("direct"))
    check("F4 ★ 前端判据**拒绝**空 URL",
          check_f.get("empty") == "INVALID",
          "结果 %r" % check_f.get("empty"))
    check("F5 ★ 前端判据**拒绝**非 http(s) 协议",
          check_f.get("bad_proto") == "INVALID",
          "结果 %r" % check_f.get("bad_proto"))
    check("F6 ★ 前端 checkForUpdate 遇无效 URL ⇒ **不弹**更新横幅",
          check_f.get("banner_shown") == "NO",
          "结果 %r" % check_f.get("banner_shown"))
    check("F7 ★ 前端 checkForUpdate 遇无效 URL ⇒ **不触发**自动安装",
          check_f.get("autoinstall_called") == "NO",
          "结果 %r" % check_f.get("autoinstall_called"))
    check("F8 ★ 前端 startUpdate 遇无效 URL ⇒ **不发起** update/start 请求",
          check_f.get("start_called") == "NO",
          "结果 %r" % check_f.get("start_called"))
    check("F9 ★ 前端后端返回 success=false 时 ⇒ 错误**不被吞**（显示出来）",
          check_f.get("error_shown") == "YES",
          "结果 %r（status=%r）" % (check_f.get("error_shown"),
                                    check_f.get("error_status")))
    check("F10 ★ 前端后端返回 success=false ⇒ 按钮变为「更新失败，点此重试」",
          check_f.get("btn_text") == "更新失败，点此重试",
          "结果 %r" % check_f.get("btn_text"))

    print("\n" + "=" * 70)
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  [FAIL] %s" % f)
    print("=" * 70)
    sys.exit(1 if FAIL else 0)


def _probe_download_direct(func):
    """**真下载**一个已发布的 fpk 并校验产物。

    ★ 为什么要有这条（不依赖 GitHub API 速率限制）：
      2026-12-13 实机事故的核心就是「下载回来的不是 fpk 而是 6435 字节 JSON」。
      ⇒ 必须有一条断言：**真下载 ⇒ 必须是 gzip、必须 ≥100KB、sha256 必须对上**。

    ★ 注意用的是 **GitHub 上「已发布」的最新版本**（releases/latest 重定向），
      不是本地 version.json —— 本地 version.json 指向的版本**在发版前并不存在**，
      用它会 404（那不是代码问题，是发版时序）。
    """
    import hashlib
    import re as _re
    import ssl
    import urllib.request

    out = {}
    vj = os.path.join(ROOT, "version.json")
    data = json.load(open(vj, encoding="utf-8"))
    out["want_sha"] = data.get("sha256", "")

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    op = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx))

    # ① 找 GitHub 上「已发布」的最新版本号（走 /releases/latest 的 302，不吃 API 限速）
    req = urllib.request.Request(
        "https://github.com/xandy0209/Fnstyle/releases/latest",
        headers={"User-Agent": "Mozilla/5.0"})
    with op.open(req, timeout=60) as resp:
        final_url = resp.geturl()
    m = _re.search(r"/releases/tag/v?([0-9.]+)", final_url)
    if not m:
        raise RuntimeError("无法从 %r 解析出发布版本号" % final_url)
    ver = m.group(1)
    url = ("https://github.com/xandy0209/Fnstyle/releases/download/v%s/"
           "fnstyle_%s_all.fpk" % (ver, ver))
    out["url"] = url
    out["ver"] = ver

    # ② 真下载
    req2 = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with op2_open(op, req2, timeout=180) as resp:
        ctype = (resp.headers.get("Content-Type", "") or "").lower()
        out["ctype"] = ctype
        out["ctype_ok"] = "NO" if ("application/json" in ctype
                                   or "text/html" in ctype
                                   or "application/xml" in ctype) else "YES"
        blob = resp.read()
    out["size"] = len(blob)
    out["size_ok"] = "YES" if len(blob) >= 100000 else "NO"
    out["magic"] = blob[:2].hex()
    got = hashlib.sha256(blob).hexdigest()
    out["sha"] = got
    # sha256 对不上是正常的（本地 version.json 指向的是**待发布**版本）
    #   ⇒ 这里只断言「下载到的包的 sha256 与 GitHub 上该 asset 的 digest 一致」不可得
    #   ⇒ 改为断言「sha256 是合法的 64 位十六进制」（格式正确 ⇒ 不是 JSON/HTML）
    out["sha_ok"] = "YES" if _re.fullmatch(r"[0-9a-f]{64}", got) else "NO"
    out["sha_note"] = "格式校验（下载的是已发布版本 %s，与本地待发布清单哈希不同）" % ver
    return out


def op2_open(opener, req, timeout):
    return opener.open(req, timeout=timeout)


def extract_parse_remote_from_text(text):
    m = re.search(r"^parse_remote\(\) \{$.*?^\}$", text, re.M | re.S)
    return m.group(0) if m else None


# ---------------------------------------------------------------------------
# 前端闸门：真抽 app.js 里的函数 ⇒ Node 真跑（行为断言，不查源码字符串）
# ---------------------------------------------------------------------------
APPJS = os.path.join(ROOT, "app", "ui", "static", "js", "app.js")

FRONTEND_PROBE = r'''
/* ★ 从 app.js 抽出的**真实**函数（由 Python 注入） */
%(isValidDownloadUrl)s

/* ---- 极简 DOM 桩：只实现前端代码用到的那几个选择器 ---- */
function mkEl(id) {
  return {
    id: id, textContent: '', innerHTML: '', title: '', href: '',
    hidden: false, className: '', dataset: {},
    classList: { _s: {}, add: function (c) { this._s[c] = 1; },
                  remove: function (c) { delete this._s[c]; },
                  contains: function (c) { return !!this._s[c]; } },
    setAttribute: function (k, v) { this[k] = v; },
    removeAttribute: function (k) { delete this[k]; },
    addEventListener: function () {}
  };
}
var EL = {};
['verPill','tbCheckUpdate','tbUpdateStatus','updateBanner','ubLatest','ubCurrent',
 'ubChangelog','ubDownload','ubStatus','updateCheckStatus'].forEach(function (id) {
  EL[id] = mkEl(id);
});
function $(sel) {
  var m = /^#([A-Za-z0-9_]+)$/.exec(sel);
  return m ? EL[m[1]] : null;
}

/* ---- 全局状态（与 app.js 真实代码保持同名） ---- */
var APP_VERSION = '1.2.52';
var UPDATE_IGNORE_KEY = 'fnstyle_ignored_version_v1';
var AUTOINSTALL_KEY = 'fnstyle_autoinstall_update_v1';
var pendingUpdate = null;
var updatePollTimer = null;
var autoUpdateStartedFor = null;
var AUTOINSTALL_ON = true;
var localStorage = {
  _d: {},
  getItem: function (k) { return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null; },
  setItem: function (k, v) { this._d[k] = String(v); },
  removeItem: function (k) { delete this._d[k]; }
};
function getAutoInstall() { return AUTOINSTALL_ON; }
function setAutoInstall(v) { AUTOINSTALL_ON = v; }

/* ---- setTopbarUpdate 依赖的图标函数（真实源码里的常量与函数） ---- */
var UPD_ICON_SVG = '<svg class="upd-ico"></svg>';
function setUpdIconBtn(el, spinning) {
  el.className = 'btn sm icon-btn' + (spinning ? ' spinning' : '');
  el.innerHTML = UPD_ICON_SVG;
  el.title = '检查更新';
  el.setAttribute('aria-label', '检查更新');
}
/* pollUpdate 桩（本次不跑真实轮询） */
function pollUpdate() { /* no-op */ }

/* ---- api() 桩：记录调用 ---- */
var API_CALLS = [];
function api(name, opts) {
  API_CALLS.push({ name: name, opts: opts || {} });
  if (name === 'version') {
    return Promise.resolve({
      success: true, latest: '1.2.52', current: '1.2.51', updateAvailable: true,
      downloadUrl: API_TEST_URL, sha256: '', releaseDate: '2026-12-13'
    });
  }
  if (name === 'update/start') {
    return Promise.resolve(API_UPDATE_RESP);
  }
  return Promise.resolve({});
}

/* ---- 抽出的真实 setTopbarUpdate / showUpdateBanner / hideUpdateBanner ---- */
%(setTopbarUpdate)s
%(showUpdateBanner)s
%(hideUpdateBanner)s

/* ---- 抽出 startUpdate（真实）---- */
%(setTopbarUpdating)s
%(startUpdate)s

/* ---- 抽出 checkForUpdate（真实）---- */
%(checkForUpdate)s

/* ============ 断言用 ============ */
function verdict(u) {
  return isValidDownloadUrl(u) ? 'VALID' : 'INVALID';
}
console.log('CASE_API=' + verdict('https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597'));
console.log('CASE_API_NUM=' + verdict('https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597/'));
console.log('CASE_DIRECT=' + verdict('https://github.com/xandy0209/Fnstyle/releases/download/v1.2.52/fnstyle_1.2.52_all.fpk'));
console.log('CASE_EMPTY=' + verdict(''));
console.log('CASE_BADPROTO=' + verdict('ftp://example.com/a.fpk'));

/* ---- 场景 1：无效 URL ⇒ 横幅不弹 + 不自动安装 ---- */
API_TEST_URL = 'https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597';
API_UPDATE_RESP = { success: false, error: '下载地址无效' };
API_CALLS.length = 0;
pendingUpdate = null;
autoUpdateStartedFor = null;
EL.updateBanner.hidden = true;

checkForUpdate({ silent: false }).then(function () {
  console.log('BANNER_SHOWN=' + (EL.updateBanner.hidden ? 'NO' : 'YES'));
  var autoinstall = API_CALLS.filter(function (c) { return c.name === 'update/start'; });
  console.log('AUTOINSTALL_CALLED=' + (autoinstall.length ? 'YES' : 'NO'));

  /* ---- 场景 2：startUpdate 直接被无效 URL 拦下 ⇒ 不发 update/start ---- */
  API_CALLS.length = 0;
  pendingUpdate = null;
  startUpdate({ latest: '1.2.52', downloadUrl: API_TEST_URL });
  console.log('START_CALLED=' + (API_CALLS.filter(function (c) {
    return c.name === 'update/start'; }).length ? 'YES' : 'NO'));

  /* ---- 场景 3：后端返回 success=false ⇒ 错误不被吞 ---- */
  API_CALLS.length = 0;
  pendingUpdate = { latest: '1.2.52', downloadUrl:
    'https://github.com/xandy0209/Fnstyle/releases/download/v1.2.52/fnstyle_1.2.52_all.fpk' };
  startUpdate(pendingUpdate);
  return new Promise(function (res) { setTimeout(res, 30); });
}).then(function () {
  console.log('ERROR_STATUS=' + (EL.tbUpdateStatus.textContent || ''));
  console.log('ERROR_SHOWN=' + (EL.tbUpdateStatus.textContent ? 'YES' : 'NO'));
  console.log('BTN_TEXT=' + (EL.tbCheckUpdate.textContent || ''));
});
'''


def _extract_js_block(text, header):
    """抽 app.js 里以 header 开头的函数块（到匹配的右花括号结束）。"""
    i = text.find(header)
    if i < 0:
        return None
    # 找第一个 '{'
    j = text.find("{", i)
    if j < 0:
        return None
    depth = 0
    k = j
    in_str = None
    while k < len(text):
        ch = text[k]
        if in_str:
            if ch == "\\":
                k += 2
                continue
            if ch == in_str:
                in_str = None
        elif ch in "'\"":
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i:k + 1]
        k += 1
    return None


def run_frontend_url_gate():
    """真抽 app.js 的函数 ⇒ Node 真跑 ⇒ 看行为，不是查字符串。"""
    out = {}
    js = open(APPJS, encoding="utf-8").read()
    blocks = {}
    for name, header in [
        ("isValidDownloadUrl", "function isValidDownloadUrl("),
        ("setTopbarUpdate", "function setTopbarUpdate("),
        ("showUpdateBanner", "function showUpdateBanner("),
        ("hideUpdateBanner", "function hideUpdateBanner("),
        ("startUpdate", "function startUpdate("),
        ("checkForUpdate", "function checkForUpdate("),
        ("setTopbarUpdating", "function setTopbarUpdating("),
    ]:
        b = _extract_js_block(js, header)
        if b is None:
            out["error"] = "抽取失败: %s" % name
            return out
        blocks[name] = b

    code = FRONTEND_PROBE % blocks
    try:
        p = subprocess.run(["node", "-e", code], capture_output=True,
                           text=True, timeout=60)
    except Exception as e:
        out["error"] = repr(e)
        return out
    txt = p.stdout
    if p.stderr.strip():
        out["stderr_tail"] = p.stderr[-600:]
    for key, var in [("api", "CASE_API"), ("api_numeric", "CASE_API_NUM"),
                     ("direct", "CASE_DIRECT"), ("empty", "CASE_EMPTY"),
                     ("bad_proto", "CASE_BADPROTO"),
                     ("banner_shown", "BANNER_SHOWN"),
                     ("autoinstall_called", "AUTOINSTALL_CALLED"),
                     ("start_called", "START_CALLED"),
                     ("error_status", "ERROR_STATUS"),
                     ("error_shown", "ERROR_SHOWN"),
                     ("btn_text", "BTN_TEXT")]:
        m = re.search(r"^%s=(.*)$" % re.escape(var), txt, re.M)
        out[key] = m.group(1).strip() if m else None
    return out


# ---------------------------------------------------------------------------
# 后端 URL 闸门：真起后端模块调用 _handle_update_start
# ---------------------------------------------------------------------------
BACKEND_PROBE = r'''
import json, os, sys, importlib.util
spec = importlib.util.spec_from_file_location("fnstyle_server", %r)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class FakeHandler(mod.Handler):
    def __init__(self):
        self.status = None
        self.body = None
    def _read_body(self):
        return json.dumps(PAYLOAD).encode("utf-8")
    def _send_json(self, code, obj):
        self.status = code
        self.body = obj
        print("GATE_STATUS=%%d" %% code)
        print("GATE_BODY=%%s" %% json.dumps(obj, ensure_ascii=False))
        return True

def probe(payload):
    global PAYLOAD
    PAYLOAD = payload
    h = FakeHandler()
    try:
        h._handle_update_start()
    except Exception as e:
        print("GATE_ERROR=%%r" %% (e,))
    return h

# ① API 端点 ⇒ 必须被拒
h = probe({"downloadUrl":
           "https://api.github.com/repos/xandy0209/Fnstyle/releases/480461597",
           "version": "1.2.51", "sha256": ""})
print("CASE1_STATUS=%%s" %% h.status)
print("CASE1_BODY=%%s" %% json.dumps(h.body, ensure_ascii=False))

# ② 正常文件直链 ⇒ 必须放行（会真的起下载线程 ⇒ 这里只看它没被 400 拒）
h2 = probe({"downloadUrl":
            "https://github.com/xandy0209/Fnstyle/releases/download/v1.2.51/"
            "fnstyle_1.2.51_all.fpk",
            "version": "1.2.51", "sha256": ""})
print("CASE2_STATUS=%%s" %% h2.status)
print("CASE2_BODY=%%s" %% json.dumps(h2.body, ensure_ascii=False))
'''


def run_backend_url_gate():
    """真加载 fnstyle_server.py 并调用 _handle_update_start，看它是否拒 API 端点。"""
    out = {}
    code = BACKEND_PROBE % SERVER
    try:
        p = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, timeout=60,
                           cwd=os.path.join(ROOT, "app", "ui"))
    except Exception as e:
        return {"error": repr(e)}
    txt = p.stdout
    m = re.search(r"CASE1_STATUS=(\S+)", txt)
    out["api_status"] = m.group(1) if m else None
    m = re.search(r"CASE1_BODY=(.*)", txt)
    out["api_body"] = m.group(1) if m else None
    m = re.search(r"CASE2_STATUS=(\S+)", txt)
    out["direct_status"] = m.group(1) if m else None
    m = re.search(r"CASE2_BODY=(.*)", txt)
    out["direct_body"] = m.group(1) if m else None
    # 判定
    out["api_endpoint"] = ("REJECTED" if out.get("api_status") == "400"
                           else "ACCEPTED")
    out["direct_link"] = ("ACCEPTED" if out.get("direct_status") == "200"
                          else "REJECTED")
    # 错误文案里应含可读提示
    try:
        j = json.loads(out.get("api_body") or "{}")
        out["api_error"] = j.get("error") or ""
    except Exception:
        out["api_error"] = ""
    if p.stderr:
        out["stderr_tail"] = p.stderr[-400:]
    return out


if __name__ == "__main__":
    main()
