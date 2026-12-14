#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证 FnHub 自动更新检查（GET /api/version）。

直接驱动 app/ui/index.cgi，用本地 HTTP 服务模拟三种场景：
  ① 远程版本高于本地   → updateAvailable=true，latest 与 downloadUrl/changelog 透传
  ② 远程版本等于本地   → updateAvailable=false
  ③ 远程不可达（网络失败）→ 静默降级，updateAvailable=false，不报错、不崩溃
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CGI = os.path.join(ROOT, "app", "ui", "index.cgi")
# ★ v1.2.31：跑的是「注入真值版本号的 index.cgi 副本」（模拟 NAS 上的构建产物）
_PREPARED_CGI = None

results = []


def rec(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("  ✓ " if ok else "  ✗ ") + name + (("  —— " + detail) if detail else ""))


class Srv(BaseHTTPRequestHandler):
    payload = b"{}"

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(Srv.payload)

    def log_message(self, *a, **k):
        pass


def free_port():
    s = HTTPServer(("127.0.0.1", 0), Srv)
    port = s.server_address[1]
    s.server_close()
    return port


def _prepared_cgi():
    """返回一份「注入真值版本号」的 index.cgi 副本路径（模拟 NAS 上的构建产物）。

    ⚠️ v1.2.31：源码里 index.cgi 的 APP_VERSION 是**构建期占位符**
       `__APP_VERSION__`（真值由 build.sh 在打包副本里注入）
       ⇒ 直接跑源码会返回 current="__APP_VERSION__" ⇒ 版本比较全失效。
    ⇒ 正解：探针复制一份副本、把占位符替换成 manifest.version，再跑它。
       ⚠️ 副本必须放在**同一目录**（index.cgi 内部按相对路径找 ui/ 下的文件）。
    """
    global _PREPARED_CGI
    if _PREPARED_CGI and os.path.exists(_PREPARED_CGI):
        return _PREPARED_CGI
    src = CGI
    with open(src, encoding="utf-8") as f:
        content = f.read()
    ver = _manifest_version()
    if "__APP_VERSION__" in content and ver:
        content = content.replace('APP_VERSION="__APP_VERSION__"',
                                  'APP_VERSION="%s"' % ver)
    dst = os.path.join(os.path.dirname(src), ".update_check_cgi.tmp")
    with open(dst, "w", encoding="utf-8") as f:
        f.write(content)
    _PREPARED_CGI = dst
    return dst


def _manifest_version():
    """读 manifest 的 version（版本号权威来源）。"""
    try:
        with open(os.path.join(ROOT, "manifest"), encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("version"):
                    return line.strip().split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


def run_cgi(version_url, api_url):
    """调用 index.cgi 的 /api/version，返回解析后的 JSON（失败返回 None）。"""
    env = dict(os.environ)
    env.update({
        "REQUEST_METHOD": "GET",
        "REQUEST_URI": "/api/version",
        "QUERY_STRING": "",
        "PATH_INFO": "/api/version",
        "SCRIPT_NAME": "/cgi/ThirdParty/fnhub/index.cgi",
        "TRIM_DATA_SHARE_PATHS": "/tmp/fnhub_vercheck_share",
        "FNHUB_VERSION_URL": version_url,
    })
    # 保证 curl/python3 在 PATH 里
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    os.makedirs("/tmp/fnhub_vercheck_share/deskdata", exist_ok=True)
    p = subprocess.run(
        ["/bin/bash", _prepared_cgi()],
        env=env,
        capture_output=True,
        timeout=60,
    )
    out = p.stdout.decode("utf-8", "replace")
    # 取最后一个空行之后的内容作为 body
    if "\r\n\r\n" in out:
        body = out.split("\r\n\r\n", 1)[1]
    elif "\n\n" in out:
        body = out.split("\n\n", 1)[1]
    else:
        body = out
    body = body.strip()
    try:
        return json.loads(body)
    except Exception:
        return None


def main():
    if not os.path.isfile(CGI):
        print("✗ 找不到 CGI: " + CGI)
        sys.exit(1)

    # 读取本地当前版本
    #
    # ⚠️ v1.2.31：源码里 index.cgi 的 APP_VERSION 已改为**构建期占位符**
    #    `__APP_VERSION__`（真值由 build.sh 在打包副本里注入）
    #    ⇒ 直接抠会拿到占位符 ⇒ 版本比较全失效 ⇒ 探针假红。
    # ⇒ 正解：抠到占位符时**回退到 manifest 的 version**（版本号的权威来源）。
    cur = "unknown"
    with open(CGI, encoding="utf-8") as f:
        for line in f:
            if line.strip().startswith('APP_VERSION='):
                cur = line.strip().split("=", 1)[1].strip().strip('"')
                break
    if cur == "__APP_VERSION__":
        # 构建期占位符 ⇒ 取 manifest.version
        cur = _manifest_version() or cur
        print("（index.cgi 是构建期占位符 ⇒ 改用 manifest.version）")
    print("本地安装版本 APP_VERSION = %s\n" % cur)

    # ---------- 动态派生的「更高版本」 ----------
    # ★ v1.2.0 修：原来场景 1 把远程版本硬编码成 "1.2.0"，
    #   本地版本升到 1.2.0 后「远程 == 本地」⇒ updateAvailable=false ⇒ 断言失败。
    #   根因 = **测试固件里的版本号会过期**（产品代码没坏）。
    #   修法 = 全部动态派生：远程版本 = 本地版本 + 1 个 patch，
    #   断言里的期望值也跟着走 ⇒ 以后升版永不再犯。
    def bump_patch(v, n=1):
        """把 x.y.z 的 patch +n，返回字符串。解析失败则原样返回。"""
        try:
            parts = str(v).split(".")
            if len(parts) != 3:
                return v
            return "%s.%s.%d" % (parts[0], parts[1], int(parts[2]) + n)
        except Exception:
            return v

    newer = bump_patch(cur, 1)      # 场景 1：远程高于本地
    newer2 = bump_patch(cur, 2)     # 场景 4：再高一档，避免与场景 1 撞值

    # ---------- 场景 ①：远程版本更高 ----------
    print("[场景1] 远程版本 %s（高于本地 %s）" % (newer, cur))
    remote = {
        "version": newer,
        "releaseDate": "2026-12-01",
        "downloadUrl": "https://example.com/fnhub_%s_all.fpk" % newer,
        "changelog": "测试变更说明",
    }
    Srv.payload = json.dumps(remote).encode("utf-8")
    port = free_port()
    httpd = HTTPServer(("127.0.0.1", port), Srv)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        r = run_cgi("http://127.0.0.1:%d/version.json" % port,
                    "http://127.0.0.1:9/")
    finally:
        httpd.shutdown()
    rec("返回合法 JSON 且含 updateAvailable", isinstance(r, dict) and "updateAvailable" in r,
        str(r)[:120] if r is not None else "解析失败")
    rec("updateAvailable == true", bool(r and r.get("updateAvailable")))
    rec("latest == %s" % newer, bool(r and r.get("latest") == newer),
        "latest=%s" % (r or {}).get("latest"))
    rec("current == %s" % cur, bool(r and r.get("current") == cur),
        "current=%s" % (r or {}).get("current"))
    rec("downloadUrl 透传", bool(r and r.get("downloadUrl") == remote["downloadUrl"]))
    rec("changelog 透传", bool(r and r.get("changelog") == remote["changelog"]))
    rec("releaseDate 透传", bool(r and r.get("releaseDate") == remote["releaseDate"]))

    # ---------- 场景 ②：远程版本等于本地 ----------
    print("\n[场景2] 远程版本 %s（等于本地）" % cur)
    Srv.payload = json.dumps({
        "version": cur,
        "downloadUrl": "https://example.com/x.fpk",
        "changelog": "noop",
    }).encode("utf-8")
    port = free_port()
    httpd = HTTPServer(("127.0.0.1", port), Srv)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        r = run_cgi("http://127.0.0.1:%d/version.json" % port, "http://127.0.0.1:9/")
    finally:
        httpd.shutdown()
    rec("updateAvailable == false", bool(r and r.get("updateAvailable") is False))
    rec("latest == %s" % cur, bool(r and r.get("latest") == cur))

    # ---------- 场景 ③：网络失败（不可达） ----------
    print("\n[场景3] 远程不可达（连接被拒端口 + API 也不可达）")
    r = run_cgi("http://127.0.0.1:9/version.json", "http://127.0.0.1:9/")
    rec("未崩溃且返回合法 JSON", isinstance(r, dict), str(r)[:120] if r is not None else "解析失败")
    rec("updateAvailable == false（静默降级）", bool(r and r.get("updateAvailable") is False))
    rec("checkError == true（全部源不可达）", bool(r and r.get("checkError") is True))
    rec("current 仍回显本地版本 %s" % cur, bool(r and r.get("current") == cur))

    # ---------- 场景 ④：GitHub Releases API 形状兜底 ----------
    print("\n[场景4] 远程为 GitHub Releases API 形状（tag_name + assets）")
    api_body = {
        "tag_name": "v%s" % newer2,
        "published_at": "2026-12-10T00:00:00Z",
        "body": "通过 Releases API 下发",
        "assets": [
            {"name": "readme.txt", "browser_download_url": "https://example.com/readme.txt"},
            {"name": "fnhub_%s_all.fpk" % newer2,
             "browser_download_url": "https://example.com/fnhub_%s_all.fpk" % newer2},
        ],
    }
    Srv.payload = json.dumps(api_body).encode("utf-8")
    port = free_port()
    httpd = HTTPServer(("127.0.0.1", port), Srv)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        r = run_cgi("http://127.0.0.1:%d/releases/latest" % port,
                    "http://127.0.0.1:9/never")
    finally:
        httpd.shutdown()
    rec("updateAvailable == true", bool(r and r.get("updateAvailable")))
    rec("latest 解析为 %s（去 v）" % newer2, bool(r and r.get("latest") == newer2),
        "latest=%s" % (r or {}).get("latest"))
    rec("downloadUrl 取 .fpk 附件", bool(r and r.get("downloadUrl") ==
                                          "https://example.com/fnhub_%s_all.fpk" % newer2))

    # ---------- 场景 ⑤：多行 changelog（v1.1.99 实机 bug 复现）----------
    # 根因：旧版 parse_remote 用 TAB 分隔单行输出 5 字段，
    #       而 changelog 是**多行文本** ⇒ 一行拆成多行 ⇒ 字段串位
    #       ⇒ 实机 /api/version 的 latest 变成整段 changelog、
    #          sha256 变成乱码 ⇒ 自动更新的哈希校验必然失败。
    print("\n[场景5] 远程 changelog 含多行（v1.1.99 实机 bug 复现场景）")
    multi_note = ("1.1.99：告警静默期彻底修复（三层根因）\n"
                  "\n"
                  "【一】根因三层：\n"
                  "① update_normal 误清 _sent；\n"
                  "② should_send 边沿分支无条件发；\n"
                  "③ 去抖状态不持久化。\n"
                  "\n"
                  "【二】监控页四张卡片默认收缩。\n"
                  "【三】「图片与壁纸」默认路径显示修复。")
    multi = {
        "version": "9.9.9",
        "releaseDate": "2026-11-29T18:20:00+08:00",
        "downloadUrl": "https://example.com/fnhub_9.9.9_all.fpk",
        "changelog": multi_note,
        "sha256": "f" * 64,
    }
    Srv.payload = json.dumps(multi, ensure_ascii=False).encode("utf-8")
    port = free_port()
    httpd = HTTPServer(("127.0.0.1", port), Srv)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        r = run_cgi("http://127.0.0.1:%d/version.json" % port,
                    "http://127.0.0.1:9/never")
    finally:
        httpd.shutdown()
    rec("返回合法 JSON", isinstance(r, dict), str(r)[:120] if r is not None else "解析失败")
    rec("latest 精确等于 9.9.9（未被 changelog 污染）",
        bool(r and r.get("latest") == "9.9.9"),
        "latest=%r" % (r or {}).get("latest", "")[:80])
    rec("downloadUrl 未串位",
        bool(r and r.get("downloadUrl") == multi["downloadUrl"]),
        "downloadUrl=%r" % (r or {}).get("downloadUrl", "")[:80])
    rec("releaseDate 未串位",
        bool(r and r.get("releaseDate") == multi["releaseDate"]),
        "releaseDate=%r" % (r or {}).get("releaseDate", "")[:80])
    rec("sha256 未串位（必须是 64 位 hex）",
        bool(r and r.get("sha256") == "f" * 64),
        "sha256=%r" % (r or {}).get("sha256", "")[:80])
    rec("changelog 完整保留多行内容",
        bool(r and r.get("changelog") == multi_note),
        "changelog 长度=%s" % len((r or {}).get("changelog", "") or ""))

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print("\n===== 自动更新检查验证：%d/%d 通过 =====" % (passed, total))
    sys.exit(0 if passed == total else 1)


# ⚠️ v1.2.22：跑完必须清沙箱（原先完全不清 ⇒ /tmp 一直堆残留）。
import atexit  # noqa: E402
import shutil  # noqa: E402


def _atexit_cleanup():
    """删沙箱与临时 CGI 副本（吞掉一切异常，含 SystemExit）。"""
    try:
        shutil.rmtree('/tmp/fnhub_vercheck_share', ignore_errors=True)
    except BaseException:
        pass
    # ★ v1.2.31：删掉注入用的 index.cgi 副本（别留在源码目录里）
    global _PREPARED_CGI
    try:
        if _PREPARED_CGI and os.path.exists(_PREPARED_CGI):
            os.unlink(_PREPARED_CGI)
    except BaseException:
        pass


atexit.register(_atexit_cleanup)

if __name__ == "__main__":
    main()
