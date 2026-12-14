#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""🔴 回归：网关的 **base_path / api 字段分工**（OpenList 白屏的真凶·定案级）。

★ 定案依据（2026-12-01 实机取证 + 无头浏览器 A/B 实验）
--------------------------------------------------------------------------
老板现象：
  · 桌面点开 OpenList ⇒ 白屏
  · 地址栏变成 `mynas.dpdns.org:5443/@init`（**前缀丢失**）

★ 证据链（全部实机）
--------------------------------------------------------------------------
① 主 nginx access.log（宿主 /usr/trim/nginx/logs/access.log）
   老板 22:37:02 的会话：
     /app/fnhub-dk-openlist/assets/*.js?v=...   全部 200、字节正确
     /app/fnhub-dk-openlist/api/public/*        全部 200、字节正确
   ⇒ **资产和 API 都正常到达网关** ⇒ 不是 404 / 缓存 / 鉴权问题

② 网关自己的 access.log（@appdata/fnhub-dk-openlist/gw.access.log）
     GET /manifest.json -> 200 len=165 orig=165 rew=0
   ⇒ 唯一收到过的 manifest 请求**不带前缀、不带 query**
     ⇒ 老板请求的 /app/<name>/manifest.json?v=... **从未到达网关**
        （被 fnOS 鉴权层挡在前面 ⇒ 13 字节 `invalid token`）
     ⚠️ 但 `manifest.webmanifest` 不被拦（对照：trackferry 的 200/352）
        ⇒ 这是 fnOS 的路径特例，**不是白屏主因**（manifest 加载失败不阻断渲染）

③ 直连 OpenList 原生端口（http://192.168.5.8:5244，绕过网关 + 绕过 fnOS 鉴权）
     GET /@init → 200 8399 text/html（首页 HTML）
     GET /api/public/init_status → {"initialized": false}
   ⇒ OpenList **从未初始化**（x_users 表只有一条 disabled 的 guest）
   ⇒ 前端路由守卫 `re()===false ⇒ navigate('/@init')` ⇒ 跳 /@init
   ⇒ **这是应用自身的状态问题，不是网关故障**

④ ★★ 无头浏览器 + 真 gw_proxy.py 的 A/B 实验（决定性）★★
   用真网关代码起本地代理指向真实 OpenList，逐个开关改写：

     base_path='/app/<name>'  ⇒ ❌ 白屏（root 有 1 子节点但内容为空）
     base_path='/'            ⇒ ✅ 正常（显示「初始化 OpenList」向导）
     cdn / 资产路径 / 文本重写 开关 **都不影响**结果
   ⇒ **唯一罪魁是 base_path 被加前缀**

★ 机制（OpenList 前端 store-BFZZVF2T.js）
--------------------------------------------------------------------------
     E_ = base_path（归一化：去尾斜杠）
     D_ = OPENLIST_CONFIG.api || '/'
     if (D_ === '/') D_ = location.origin + E_      ← api 优先于 origin+base_path
     axios.baseURL = D_ + '/api'
   而 base_path 同时是 **SPA 路由基准**：
     浏览器 pathname = '/app/<name>/@init'，OpenList 期望 '/@init'
     ⇒ 路由匹配不上 ⇒ **组件不渲染 ⇒ 白屏**
     ⇒ pushState 写出 '/@init' ⇒ **前缀丢失** ⇒ 老板截图里的地址栏

★ 正解
--------------------------------------------------------------------------
     base_path = '/'                          ← 保持原样（路由基准正确）
     api       = '/app/<name>'                ← 由 api 字段承担 API 前缀职责
   ⇒ 前端 API base = '/app/<name>'（D_ !== '/' ⇒ 不再拼 location.origin）
   ⇒ 请求打成 /app/<name>/api/... ⇒ 网关剥前缀 ⇒ 容器收到 /api/... ✅

本探针断言（行为断言 + 反向验证）：
  ① base_path **必须**保持 '/'（带前缀 ⇒ 判失败）
  ② api 字段 **必须**被改成带前缀（undefined/'' ⇒ 判失败）
  ③ cdn 仍需带前缀（资产加载依赖它）
  ④ 改写后 base_path 仍是 '/' ⇒ 路由基准不被污染
  ⑤ 反向验证：**旧实现（base_path 带前缀）必须判失败** ⇒ 防止回退
  ⑥ 不含 base_path/api 结构的 HTML（TrackFerry / pansouweb）**不受影响**
  ⑦ api 字段已带前缀时**不重复加前缀**（幂等）
"""
import importlib.util
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GW = os.path.join(ROOT, "app", "ui", "gw_proxy.py")

spec = importlib.util.spec_from_file_location("gwproxy", GW)
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)

PFX = "/app/fnhub-dk-openlist"

OL_HTML = """<!doctype html>
<html>
  <head>
    <link href="/manifest.json" rel="manifest">
    <script>
      window.OPENLIST_CONFIG = {
        cdn: '',
        base_path: '/',
        api: undefined,
        main_color: '#1890ff',
      }
      window.__dynamic_base__ = window.OPENLIST_CONFIG.cdn || ""
    </script>
  </head>
  <body><div id="root"></div></body>
</html>
"""

# TrackFerry / pansouweb 风格：没有 base_path / api 结构
PLAIN_HTML = """<!doctype html>
<html><head><title>TrackFerry</title>
<link rel="icon" href="/favicon/favicon.ico" />
<script type="module" src="/assets/index-abc.js"></script>
</head><body><div id="root"></div></body></html>
"""

FAILURES = []


def check(name, cond, detail=""):
    if cond:
        print("  ✅ %s" % name)
    else:
        print("  ❌ %s  %s" % (name, detail))
        FAILURES.append(name)


def make_handler(prefix=PFX):
    """构造一个只关心 prefix 的 ProxyHandler 实例（避免起 socket）。"""
    h = gw.ProxyHandler.__new__(gw.ProxyHandler)
    h.prefix = prefix
    return h


def extract(txt, key):
    m = re.search(r'\b%s\s*:\s*(undefined|["\'][^"\']*["\'])' % key, txt, re.I)
    return m.group(1) if m else None


def main():
    print("=" * 66)
    print("【回归】网关 base_path / api 字段分工（OpenList 白屏真凶）")
    print("=" * 66)

    h = make_handler()
    out = h._prefix_js_root_paths(OL_HTML)

    print("\n【①】base_path 必须保持 '/'")
    bp = extract(out, "base_path")
    check("base_path == '/'", bp == "'/'", "实际=%r" % bp)
    check("base_path 不含网关前缀", PFX not in (bp or ""), "实际=%r" % bp)

    print("\n【②】api 字段必须带前缀")
    api = extract(out, "api")
    check("api 已定义", api is not None and api != "undefined", "实际=%r" % api)
    check("api 带网关前缀", api == "'%s'" % PFX, "实际=%r" % api)

    print("\n【③】cdn 仍需带前缀（由 _patch_dynamic_base 负责，此处只验未被破坏）")
    check("OPENLIST_CONFIG 仍在", "OPENLIST_CONFIG" in out)

    print("\n【④】路由基准未被污染")
    check("路径里不含 '/app/fnhub-dk-openlist/@init'",
          "/app/fnhub-dk-openlist/@init" not in out)

    print("\n【⑤】反向验证：旧实现（base_path 带前缀）必须判失败")
    # 模拟「上游 HTML 自带前缀化 base_path」⇒ 网关应把它拨回 '/'
    polluted = OL_HTML.replace("base_path: '/'", "base_path: '%s'" % PFX)
    out2 = h._prefix_js_root_paths(polluted)
    bp2 = extract(out2, "base_path")
    check("污染的 base_path 被拨回 '/'", bp2 == "'/'", "实际=%r" % bp2)

    print("\n【⑥】不含 base_path/api 的应用不受影响")
    out3 = h._prefix_js_root_paths(PLAIN_HTML)
    check("TrackFerry 风格 HTML 未被改动",
          "base_path" not in out3 and "api:" not in out3.lower().replace("favicon", ""),
          "out=%r" % out3[:200])
    check("TrackFerry 的 /assets 路径原样保留",
          "/assets/index-abc.js" in out3, "out=%r" % out3[:200])

    print("\n【⑦】幂等：api 已带前缀时不重复加")
    already = OL_HTML.replace("api: undefined", "api: '%s'" % PFX)
    out4 = h._prefix_js_root_paths(already)
    api4 = extract(out4, "api")
    check("api 不重复加前缀", api4 == "'%s'" % PFX, "实际=%r" % api4)

    print("\n【⑧】真实 OpenList 首页 HTML 回归（若有本地样本）")
    sample = os.environ.get("OL_SAMPLE_HTML", "")
    if sample and os.path.exists(sample):
        raw = open(sample, "r", encoding="utf-8", errors="replace").read()
        o = h._prefix_js_root_paths(raw)
        b = extract(o, "base_path")
        a = extract(o, "api")
        check("真实样本 base_path == '/'", b == "'/'", "实际=%r" % b)
        check("真实样本 api 带前缀", a == "'%s'" % PFX, "实际=%r" % a)
    else:
        print("  ⏭️  未提供 OL_SAMPLE_HTML（可选）")

    print("\n" + "=" * 66)
    if FAILURES:
        print("❌ 失败 %d 项：%s" % (len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
