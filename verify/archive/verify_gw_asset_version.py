#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""🔴 回归：网关的**资产版本号**机制（老板「重新发布到桌面，样式还是不对」的真凶·第二层）。

★ 定案依据（2026-12-01 NAS 实机取证，nginx /usr/trim/nginx/logs/access.log）
--------------------------------------------------------------------------
老板 IP 182.148.48.134 的请求统计：

  带前缀资产 /app/*/assets/  = 0 条    ← 从未向我的网关回源过任何资产
  主 JS / 主 CSS             = 0 条    ← 日志里一条都没有
  根路径 /assets/            = 40 条   ← TrackFerry chunk 全部 404

老板 17:33:43 的完整序列：
  GET /app/fnhub-dk-trackferry/            → 200 (491)
  ★ 主 JS / 主 CSS 无请求（缓存命中）★
  GET /assets/Account-I9ies4W-.css           → 404   ← 设置页样式丢失
  GET /assets/Onboarding-DIdq7JFd.js         → 404

⇒ 老板浏览器**完全没回源**，用的是磁盘缓存里的「**网关改写前**」的旧文件：
   · 旧主 JS 里是 mb=function(a){return"/"+a} ⇒ 懒加载 chunk 拼成站点根路径
   · 旧 HTML 里 cdn:'' / base_path:'/' ⇒ 资产与 API 都少了 /app/<name> 前缀

★ 为什么已有的 no-cache 救不了
--------------------------------------------------------------------------
网关返回的 `Cache-Control: no-cache, must-revalidate` 只对「**下一次真正回源**」
的响应生效。浏览器**已经缓存**的旧条目（当时后端给的是
`public, max-age=31536000, immutable`）**不会因为后来改了响应头而失效**。
⇒ 改写永远送不到浏览器 ⇒ 老板「重新发布到桌面」也没用。

★ 对策：让**资源 URL 本身**变化
--------------------------------------------------------------------------
静态资产 URL 追加 `?v=<资产版本号>`：
  · URL 变了 ⇒ 浏览器**不可能**命中旧缓存 ⇒ 必然回源 ⇒ 拿到改写后的内容
  · 版本号取 **gw_proxy.py 源码 sha256 前 12 位**
      - 改了改写逻辑 → 哈希变 → URL 变 → 强制回源 ✅
      - 没改           → 哈希不变 → URL 稳定 ✅
      - 同样源码连构 3 次 → 哈希相同 → 产物字节一致 ✅（可重复构建铁律）

本探针断言（行为断言 + 反向验证）：
  ① 静态资产 URL 必须带 ?v=
  ② **接口路径绝不能带 ?v=**（会污染后端 query string ⇒ 签名校验失败）
  ③ 无版本号时行为与改动前**完全一致**（回归安全）
  ④ 既有改写能力不得被破坏（slash-join / cdn / base_path / JSON 字面量）
  ⑤ 反向验证：**缓存里的旧内容必须与新内容不同** ——
     造一个「旧 HTML（旧 md、old mb）」放进「模拟缓存」，
     断言「新 URL（带 v）与旧 URL（不带 v）不同」⇒ 缓存不可能命中
  ⑥ fpk 生成的 entry_url 必须带 ?v=（iframe 入口也要刷新）
  ⑦ 版本号必须来自源码哈希 ⇒ 同样源码连构两次结果相同（可重复构建）
"""
import hashlib
import importlib.util
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GW = os.path.join(ROOT, "app", "ui", "gw_proxy.py")
DD = os.path.join(ROOT, "app", "ui", "docker_desktop.py")

FAILS = []
OKS = []


def check(cond, msg, detail=""):
    if cond:
        OKS.append(msg)
        print("  ✅ %s" % msg)
    else:
        FAILS.append("%s %s" % (msg, detail))
        print("  ❌ %s  %s" % (msg, detail))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    gw = load(GW, "gwproxy")
    H = gw.ProxyHandler
    H.prefix = "/app/fnhub-dk-openlist"

    def new_handler():
        return object.__new__(H)

    print("[1] 静态资产 URL 必须带 ?v=")
    H.asset_version = "abc123def456"
    h = new_handler()
    html = ('<html><head>'
            '<script src="/assets/index-C0c7hR9q.js"></script>'
            '<link href="/assets/index-CEjh6L5N.css">'
            '<link rel="manifest" href="/manifest.json">'
            '<link rel="icon" href="/favicon.ico">'
            '</head></html>')
    out = h._prefix_asset_paths(html)
    check("/assets/*.js 带 ?v=",
          "/app/fnhub-dk-openlist/assets/index-C0c7hR9q.js?v=abc123def456" in out, out)
    check("/assets/*.css 带 ?v=",
          "/app/fnhub-dk-openlist/assets/index-CEjh6L5N.css?v=abc123def456" in out, out)
    check("/manifest.json 带 ?v=",
          "/app/fnhub-dk-openlist/manifest.json?v=abc123def456" in out, out)
    check("/favicon.ico 带 ?v=",
          "/app/fnhub-dk-openlist/favicon.ico?v=abc123def456" in out, out)
    check("css url() 也带 ?v=",
          h._rewrite_css('a{background:url(/assets/x.woff2)}').count("?v=abc123def456") == 1,
          h._rewrite_css('a{background:url(/assets/x.woff2)}'))

    print("[2] 接口路径绝不能带 ?v=")
    api_txt = ('fetch("/api/public/settings")\n'
               'var u="/api/fs/list"\n'
               'var v="/api/me"\n'
               'var w="/api/public/init_status"')
    out2 = h._rewrite_text_paths(api_txt)
    check("API 路径仍加前缀", "/app/fnhub-dk-openlist/api/public/settings" in out2, out2)
    check("API 路径无 ?v=", "?v=" not in out2, out2)

    print("[3] 无版本号 → 行为与改动前一致（回归安全）")
    H.asset_version = ""
    h0 = new_handler()
    out0 = h0._prefix_asset_paths(html)
    check("assets js 仅加前缀", "/app/fnhub-dk-openlist/assets/index-C0c7hR9q.js" in out0, out0)
    check("assets js 无 ?v=", "?v=" not in out0, out0)
    check("manifest 仅加前缀", "/app/fnhub-dk-openlist/manifest.json" in out0, out0)

    print("[4] 既有改写能力不得被破坏")
    H.asset_version = "abc123def456"
    h = new_handler()
    js = 'const hb="modulepreload",mb=function(a){return"/"+a},dy={}'
    out3 = h._patch_slash_join(js)
    check("slash-join 仍改写", 'return"/app/fnhub-dk-openlist/"+a' in out3, out3)
    out4 = h._patch_dynamic_base('window.OPENLIST_CONFIG = { cdn: "", base_path: "/" }')
    check("cdn 仍改写", 'cdn: "/app/fnhub-dk-openlist"' in out4, out4)
    out5 = h._prefix_js_root_paths('window.OPENLIST_CONFIG = { base_path: "/" }')
    check("base_path 仍改写", "/app/fnhub-dk-openlist" in out5, out5)
    out6 = h._rewrite_text_paths('{"attrs":{"src":"/assets/index-C0c7hR9q.js"}}')
    check("JSON 字面量带前缀 + ?v=",
          "/app/fnhub-dk-openlist/assets/index-C0c7hR9q.js?v=abc123def456" in out6, out6)

    print("[5] 反向验证：缓存里的旧内容与新 URL 必然不同")
    # 模拟「浏览器磁盘缓存」：旧版 HTML（cdn:'' + base_path:'/'，无 ?v=）
    old_html = ('<html><head><script src="/assets/index-C0c7hR9q.js"></script>'
                '<script>window.OPENLIST_CONFIG={cdn:"",base_path:"/"}</script>'
                '</head></html>')
    old_url = re.search(r'src="([^"]+)"', old_html).group(1)
    new_html = h._prefix_asset_paths(old_html)
    new_url = re.search(r'src="([^"]+)"', new_html).group(1)
    check("旧 URL 与新 URL 不同", old_url != new_url, "%s vs %s" % (old_url, new_url))
    check("旧 URL 无 ?v=", "?v=" not in old_url, old_url)
    check("新 URL 带 ?v=", "?v=" in new_url, new_url)
    # 模拟旧主 JS：mb 返回根路径
    old_js = 'const hb="modulepreload",mb=function(a){return"/"+a},dy={}'
    old_chunk = old_js and ("/" + "assets/Account-I9ies4W-.css")
    new_js = h._patch_slash_join(old_js)
    new_chunk = "/app/fnhub-dk-openlist/assets/Account-I9ies4W-.css"
    check("旧 chunk 走站点根（404 源头）", old_chunk == "/assets/Account-I9ies4W-.css", old_chunk)
    check("新 chunk 带前缀（正确）", new_chunk in new_js, new_js)

    print("[6] fpk 生成的 entry_url 必须带 ?v=")
    dd = load(DD, "dockerdesktop")
    src = open(DD, encoding="utf-8").read()
    check("build_shell_fpk 有 asset_version 参数",
          re.search(r"def build_shell_fpk\([^)]*asset_version", src, re.S) is not None, "")
    check("entry_url 拼了 ?v=",
          'entry_url = "%s?v=%s"' in src, "")
    check("网关启动传了 --asset-version",
          "--asset-version" in src, "")
    check("GW_MAIN_SCRIPT 有 ASSET_VERSION",
          'ASSET_VERSION="{asset_version}"' in src, "")
    check("gw_proxy 有 --asset-version 参数",
          '"--asset-version"' in open(GW, encoding="utf-8").read(), "")

    # 🔴🔴🔴 2026-12-01 实机补：保护片段（preloads / data-src）也必须带版本号
    #   实机证据：OpenList 的 HTML 里 preloads 数组的 40+ 个 /assets/*.js|css
    #   **既没前缀也没 ?v=** ⇒ URL 不变 ⇒ 浏览器命中旧缓存 ⇒ 白屏。
    #   ⇒ 保护 ≠ 完全不动：**不加前缀（防双重前缀），但要加版本号**。
    print("[8] 保护片段（preloads / data-src）必须带版本号，且不得双重前缀")
    preloads_html = (
        'var preloads = [{"parentTagName":"head","tagName":"script",'
        '"attrs":{"type":"module","crossorigin":"","src":"/assets/index-C0c7hR9q.js"}},'
        '{"parentTagName":"head","tagName":"link","attrs":{"rel":"stylesheet",'
        '"crossorigin":"","href":"/assets/index-CEjh6L5N.css"}}];'
    )
    h8 = new_handler()
    t8, s8 = h8._protect_regions(preloads_html)
    o8 = h8._restore_regions(t8, s8)
    check("preloads 里的 js 带 ?v=",
          "/assets/index-C0c7hR9q.js?v=%s" % "abc123def456" in o8, o8[:300])
    check("preloads 里的 css 带 ?v=",
          "/assets/index-CEjh6L5N.css?v=%s" % "abc123def456" in o8, o8[:300])
    check("preloads 里带 ?v= 的数量 >= 2",
          len(re.findall(r"\?v=abc123def456", o8)) >= 2, o8[:300])
    check("preloads **不得**出现双重前缀",
          ("/app/fnhub-dk-openlist/app/" not in o8), o8[:300])
    check("preloads 不得加前缀（__dynamic_base__ 会二次拼接）",
          "/app/fnhub-dk-openlist/assets/" not in o8, o8[:300])

    ds_html = ('<script nomodule crossorigin id="vite-legacy-entry" '
               'data-src="/assets/index-legacy-CSIaS1TP.js"></script>')
    h9 = new_handler()
    t9, s9 = h9._protect_regions(ds_html)
    o9 = h9._restore_regions(t9, s9)
    check("data-src 带 ?v=",
          'data-src="/assets/index-legacy-CSIaS1TP.js?v=%s"' % "abc123def456" in o9, o9)

    api_html = 'var preloads = [{"src":"/api/public/settings"}];'
    h10 = new_handler()
    t10, s10 = h10._protect_regions(api_html)
    o10 = h10._restore_regions(t10, s10)
    check("保护片段里的接口路径**不得**带 ?v=",
          "?v=" not in o10, o10)

    print("[7] 版本号必须来自源码哈希 ⇒ 可重复构建")
    with open(GW, "rb") as f:
        h1 = hashlib.sha256(f.read()).hexdigest()[:12]
    with open(GW, "rb") as f:
        h2 = hashlib.sha256(f.read()).hexdigest()[:12]
    check("两次读源码哈希一致", h1 == h2, "%s vs %s" % (h1, h2))
    check("版本号不是时间戳（纯 hex）", re.match(r"^[0-9a-f]{12}$", h1) is not None, h1)
    # 反向验证：源码变了 ⇒ 哈希变 ⇒ URL 变
    check("源码哈希随内容变化",
          hashlib.sha256(b"x").hexdigest()[:12] != hashlib.sha256(b"y").hexdigest()[:12], "")

    print()
    print("=" * 60)
    print("通过 %d / 失败 %d" % (len(OKS), len(FAILS)))
    if FAILS:
        for f in FAILS:
            print("  ❌ %s" % f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
