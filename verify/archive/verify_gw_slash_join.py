#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""🔴 回归：网关的「根路径拼接函数」改写（懒加载 chunk 样式丢失的修复）。

背景（2026-12-01 实机定位，TrackFerry 设置页完全没样式）：
  Rolldown 打包的 SPA 主 bundle 里 preload helper 长这样：
      const mb = function(a){ return "/" + a },
            nl = function(s, r, o){ ... if (b = mb(b), ...) ... T.href = b; ... }
  而 __vite__mapDeps 里是**相对路径** ["assets/Account-I9ies4W-.css"]
  ⇒ mb 拼成 "/assets/Account-I9ies4W-.css"（**站点根**，丢网关前缀）
  ⇒ 浏览器请求 https://host:5443/assets/... ⇒ 到不了 app 的网关 socket
  ⇒ 实机：站点根 /assets/xxx.css 返回 **404** ⇒ CSS 拿不到 ⇒ 懒加载路由没样式
  （JS chunk 走 import("./x.js") 按模块 URL 解析 ⇒ 正常 ⇒ 功能在、样式没了）

★ 老板提供的**决定性对照截图**（2026-12-01 14:32）：
  · 直连 `http://100.86.179.77:18561/#/account` → **设置页样式完全正常**
    （mb 拼出 /assets/... ⇒ 请求打到容器本身 ⇒ 200 ✅）
  · 经 fnOS 网关 `https://host:5443/app/fnhub-dk-trackferry/` → **设置页样式全丢**
    （同一个 mb、同一份 bundle ⇒ 请求打到 fnOS 站点根 ⇒ 404 ❌）
  ⇒ 同一份前端代码、两种访问路径、结果不同
  ⇒ **问题 100% 在网关前缀，不在 TrackFerry 前端**（本探针据此锁定修法）

本探针断言（**行为断言**，不是文本匹配）：
  ① 改写后，preload helper 拼出的 CSS URL 必须**含网关前缀**且**单斜杠**
  ② 拼出的 URL 必须能对应到 mapDeps 里的真实资源名
  ③ 误伤防护：非「返回根路径」形态的 "/"+ 拼接**不得被改**
  ④ HTML 改写不受影响（首页 CSS 仍带前缀）
  ⑤ 对**其它打包形态**（Vite 标准 __vitePreload / import.meta.url）不得误改
"""
import importlib.util
import os
import re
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
    """造一个只借改写方法的实例（不碰 socket / 网络）。"""

    class Fake(cls):
        def __init__(self):
            self.prefix = prefix
            self.rewrite_html = True
            self.inject_base = False

        def _log(self, *a, **k):
            pass

    return Fake()


# ── 真实 TrackFerry 主 bundle 的关键片段（从 NAS 实机抓取，2026-12-01）────
REAL_FRAG = (
    'const __vite__mapDeps=(i,m=__vite__mapDeps,d=(m.f||(m.f=['
    '"assets/Onboarding-DIdq7JFd.js","assets/LinkAccount-UlAnc_Ek.js",'
    '"assets/Library-CUJyQ_Sv.js","assets/Search-C41foyH-.js",'
    '"assets/Account-Dab6gXTV.js","assets/Account-I9ies4W-.css"])))=>i.map(i=>d[i]);'
    'const hb="modulepreload",mb=function(a){return"/"+a},dy={},'
    'nl=function(s,r,o){let d=Promise.resolve();if(r&&r.length>0){'
    'd=p(r.map(b=>{if(b=mb(b),b in dy)return;dy[b]=!0;'
    'const x=b.endsWith(".css"),g=x?\'[rel="stylesheet"]\':"";'
    'if(document.querySelector(`link[href="${b}"]${g}`))return;'
    'const T=document.createElement("link");if(T.rel=x?"stylesheet":"modulepreload",'
    'x||(T.as="script"),T.crossOrigin="",T.href=b,document.head.appendChild(T),x)'
    'return new Promise((U,V)=>{T.addEventListener("load",U)})}))}'
    'return d.then(h=>s())}'
)

# ── 真实 TrackFerry 首页 HTML（实机抓取）────────────────────────────────
REAL_HTML = (
    '<!doctype html>\n<html lang="zh-CN">\n  <head>\n'
    '    <meta charset="UTF-8" />\n'
    '    <link rel="icon" href="/favicon/favicon.ico" sizes="32x32" />\n'
    '    <link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials" />\n'
    '    <title>TrackFerry</title>\n'
    '    <script type="module" crossorigin src="/assets/index-C5f_sJaI.js"></script>\n'
    '    <link rel="stylesheet" crossorigin href="/assets/index-Pv0Vp_T5.css">\n'
    '  </head>\n  <body>\n    <div id="root"></div>\n  </body>\n</html>\n'
)

PFX = "/app/fnhub-dk-trackferry"


def extract_join_prefix(txt):
    """从改写后的 bundle 里提取「根路径拼接函数」返回的前缀。"""
    m = re.search(r'return\s*(["\'])([^"\']*)\1\s*\+', txt)
    return m.group(2) if m else None


def main():
    gw = load()
    H = gw.ProxyHandler
    f = make_fake(H, PFX)

    print("\n【① 懒加载 CSS 的 URL 必须带网关前缀】")
    out = H._patch_slash_join(f, REAL_FRAG)
    pre = extract_join_prefix(out)
    check(pre is not None, "能从改写结果里提取到拼接前缀")
    if pre is not None:
        check(pre.startswith(PFX), "拼接前缀以网关前缀开头", "实际=%r" % pre)
        check(pre.endswith("/"), "拼接前缀以斜杠结尾（避免双斜杠）", "实际=%r" % pre)
        check("//" not in pre, "拼接前缀内无双斜杠", "实际=%r" % pre)
        # 行为断言：拼出的最终 URL
        for dep in ["assets/Account-I9ies4W-.css", "assets/Account-Dab6gXTV.js"]:
            url = pre + dep
            check(url == PFX + "/" + dep,
                  "mb(%r) 拼出正确 URL" % dep, "实际=%r" % url)
            check(url.startswith(PFX + "/"), "拼出 URL 带前缀且单斜杠", "实际=%r" % url)

    print("\n【② mapDeps 数组本身不得被破坏】")
    check('"assets/Account-I9ies4W-.css"' in out,
          "mapDeps 里的相对路径保持原样（只改拼接函数，不动数组）")
    check(out.count("assets/Account-I9ies4W-.css") == 1,
          "mapDeps 项未被重复改写")

    print("\n【③ 误伤防护：非「返回根路径」形态不得被改】")
    cases = [
        ('let p="/"+c;', 'let p="/"+c;'),
        ('foo("/"+bar);', 'foo("/"+bar);'),
        ('x=a+"/"+b;', 'x=a+"/"+b;'),
        ('const u="/api/login";', 'const u="/api/login";'),
        ('const q=`${base}/`+x;', 'const q=`${base}/`+x;'),
        ('return "/" ;', 'return "/" ;'),
    ]
    for src, expect in cases:
        got = H._patch_slash_join(f, src)
        check(got == expect, "不改：%s" % src, "实际=%s" % got)

    print("\n【④ HTML 改写不受影响】")
    html_out = H._rewrite_html(f, REAL_HTML.encode("utf-8"),
                                "text/html; charset=utf-8").decode("utf-8")
    check(PFX + "/assets/index-Pv0Vp_T5.css" in html_out,
          "首页 CSS 仍带前缀")
    check(PFX + "/assets/index-C5f_sJaI.js" in html_out,
          "主 JS 仍带前缀")
    check('href="/assets/index-Pv0Vp_T5.css"' not in html_out,
          "首页 CSS 不再是站点根裸路径")

    print("\n【⑤ 其它打包形态不得被误改】")
    # 标准 Vite：__vitePreload 用 import.meta.url / new URL，不含 return"/"+
    vite_frag = ('const __vitePreload=(base,deps)=>{const d=Promise.all(deps.map('
                 'd=>import.meta.ɵunstablePreload(d,base)))};'
                 'const assetsURL=new URL("/assets/",import.meta.url).href;')
    got = H._patch_slash_join(f, vite_frag)
    check(got == vite_frag, "标准 Vite bundle 完全不改")

    # 已有前缀的拼接函数（幂等性）：再改一次不应重复加前缀
    twice = H._patch_slash_join(f, out)
    check(twice.count(PFX) == out.count(PFX),
          "重复改写不叠加前缀（幂等）", "多出=%d" % (twice.count(PFX) - out.count(PFX)))

    print("\n【⑥ 改写后 bundle 仍是合法 JS 的关键：拼接函数结构完整】")
    m = re.search(r'mb\s*=\s*function\(a\)\{return([^}]*)\}', out)
    check(m is not None, "mb 函数结构完整（未被截断）")
    if m:
        check("+" in m.group(1), "mb 仍保留 + 拼接运算符", "实际=%r" % m.group(1))

    print("\n" + "=" * 60)
    print("通过 %d 项，失败 %d 项" % (len(OKS), len(FAILS)))
    if FAILS:
        for f_ in FAILS:
            print("  FAILED: %s" % f_)
        sys.exit(1)
    print("全部通过 ✅")


if __name__ == "__main__":
    main()
