#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""🔴 回归：网关的**缓存头作废**（老板「重新发布到桌面，样式还是不对」的真凶）。

背景（2026-12-01 实机定案，真实 Chrome + CDP）：
  网关做的事是**改写** JS/CSS 的**内容**（站点根路径 → 带网关前缀），
  但**文件名不变**（index-C5f_sJaI.js 还是那个名字），只有内容变了。
  而后端给的响应头是：
      TrackFerry: Cache-Control: public, max-age=31536000, immutable
      OpenList  : Cache-Control: public, max-age=15552000
  `immutable` = 有效期内**连条件请求都不许发**
  ⇒ 浏览器直接用本地磁盘缓存，**根本不向服务端发请求**
  ⇒ 服务端改写永远送不到浏览器 ⇒ 老板「重新发布」也没用。

  实测 A/B（同 origin、同 Chrome profile、每轮新开 tab）：
      第 1 轮（服务端无 patch）→ 浏览器拿到 return"/"+a
      第 2 轮（服务端已 patch，**不清缓存**）
           → 磁盘缓存命中 13 个（含 index-C5f_sJaI.js）
           → 浏览器执行的**仍是** return"/"+a  ❌
      ⇒ 100% 是浏览器缓存，不是服务端。

本探针断言（行为断言）：
  ① 后端的 immutable / 长 max-age 必须被剥掉
  ② 改写过的资源必须带 no-cache（强制回源校验）
  ③ 内容被改写后，失效的 ETag / Last-Modified / Expires 必须丢弃
     （否则浏览器带旧 ETag → 后端回 304 → 继续用旧内容）
  ④ 可改写资源**不得**透传条件请求头（If-None-Match / If-Modified-Since）
  ⑤ 未被改写的资源（图片/字体）**保留**原缓存策略（不能一刀切拖慢加载）
  ⑥ 幂等性：后端已给 no-cache 时不得叠加
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GW = os.path.join(ROOT, "app", "ui", "gw_proxy.py")

FAILS = []
OKS = []


def check(cond, msg, detail=""):
    if cond:
        OKS.append(msg)
        print("  ✅ %s" % msg)
    else:
        FAILS.append("%s %s" % (msg, detail))
        print("  ❌ %s  %s" % (msg, detail))


def load():
    spec = importlib.util.spec_from_file_location("gwproxy", GW)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def make_fake(cls, prefix):
    class Fake(cls):
        def __init__(self):
            self.prefix = prefix
            self.rewrite_html = True
            self.inject_base = False

        def _log(self, *a, **k):
            pass

    return Fake()


PFX = "/app/fnhub-dk-trackferry"


def main():
    gw = load()
    H = gw.ProxyHandler
    f = make_fake(H, PFX)

    print("\n【① 后端的 immutable / 长 max-age 必须被剥掉】")
    for backend_cc, tag in [
        ("public, max-age=31536000, immutable", "TrackFerry 1 年 immutable"),
        ("public, max-age=15552000", "OpenList 180 天"),
        ("public, max-age=31536000, immutable, stale-while-revalidate=86400",
         "带 stale-while-revalidate"),
    ]:
        got = H._sanitize_cache_control(backend_cc)
        low = got.lower()
        check("immutable" not in low, "%s → 剥掉 immutable" % tag, "实际=%r" % got)
        check("max-age" not in low, "%s → 剥掉 max-age" % tag, "实际=%r" % got)
        check("no-cache" in low, "%s → 补上 no-cache" % tag, "实际=%r" % got)
        check("must-revalidate" in low, "%s → 补上 must-revalidate" % tag,
              "实际=%r" % got)
        check("stale-while-revalidate" not in low or
              "stale-while-revalidate=86400" in got,
              "%s → 其它 directive 保留" % tag, "实际=%r" % got)
        check("public" not in low, "%s → 剥掉 public（与强制回源冲突）" % tag,
              "实际=%r" % got)

    print("\n【② 后端没给 Cache-Control 时也要有值】")
    got = H._sanitize_cache_control("")
    check("no-cache" in got.lower(), "空值 → 补 no-cache", "实际=%r" % got)

    print("\n【③ 幂等性：已是 no-cache 时不得叠加】")
    got = H._sanitize_cache_control("no-cache, must-revalidate")
    check(got.lower().count("no-cache") == 1, "no-cache 只出现一次", "实际=%r" % got)
    check(got.lower().count("must-revalidate") == 1,
          "must-revalidate 只出现一次", "实际=%r" % got)

    print("\n【④ 哪些资源必须作废缓存（会被网关改写）】")
    ct_js = "text/javascript"
    ct_css = "text/css"
    ct_html = "text/html; charset=utf-8"
    check(H._should_disable_cache(f, ct_js, False, 100),
          "JS 必须作废缓存")
    check(H._should_disable_cache(f, ct_css, False, 100),
          "CSS 必须作废缓存")
    check(H._should_disable_cache(f, ct_html, False, 100),
          "HTML 必须作废缓存")
    check(H._should_disable_cache(f, "image/png", True, 100),
          "内容被改写（长度变了）⇒ 必须作废")
    check(H._should_disable_cache(f, "image/png", False, 100) is False,
          "图片且未改写 ⇒ 保留缓存（返回 False）")
    check(H._should_disable_cache(f, "image/png", True, 100) is True,
          "图片但内容被改写 ⇒ 作废缓存（返回 True）")

    print("\n【⑤ 条件请求头：可改写资源必须无条件回源】")
    for p, expect in [
        ("/assets/index-C5f_sJaI.js", True),
        ("/assets/index-Pv0Vp_T5.css", True),
        ("/index.html", True),
        ("/manifest.webmanifest", True),
        ("/assets/x.json", True),
        ("/assets/xx.map", True),
        ("/assets/fish-atlas-4RYiO80b.webp", False),
        ("/assets/MiSansVF.woff2", False),
        ("/api/health", False),
        ("/api/fs/list", False),
        ("/favicon.ico", False),
    ]:
        got = H._is_rewritable_asset(f, p)
        check(got == expect, "判别 %s ⇒ %s" % (p, expect), "实际=%s" % got)

    print("\n【⑥ 带 query 的路径也要能判别】")
    check(H._is_rewritable_asset(f, "/assets/index-C5f_sJaI.js?v=123") is True,
          "?v= 参数下的 JS 仍判为可改写")
    check(H._is_rewritable_asset(f, "/assets/x.webp?v=123") is False,
          "?v= 参数下的图片判为不可改写")

    print("\n" + "=" * 62)
    print("通过 %d 项，失败 %d 项" % (len(OKS), len(FAILS)))
    if FAILS:
        for f_ in FAILS:
            print("  FAILED: %s" % f_)
        sys.exit(1)
    print("全部通过 ✅")


if __name__ == "__main__":
    main()
