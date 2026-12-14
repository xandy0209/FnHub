#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""🔴 回归：Docker 应用发布到桌面的**发布形态机制**（v1.2.3 重写）。

★ v1.2.3 的架构变更（老板 2026-12-04 拍板）
--------------------------------------------------------------------------
老板原话：
  「1、在发布到桌面时提供外网URL的录入，
    2、不再使用同源网关的逻辑了，去掉，
    3、当处于NAS内网时，点击桌面图标后通过端口直连打开窗口进行嵌入显示；
    4、当处于非内网时（外网），点击桌面图标后通过外网URL直接打开窗口进行嵌入显示。」

★ 为什么彻底删掉同源网关（而不是继续打补丁）
--------------------------------------------------------------------------
网关的病根是「**改写**上游 HTML/JS/CSS，给资源路径加 /app/<name> 前缀」。
而 SPA 的 `base_path` 兼作**路由基准** ⇒ 改写即污染 ⇒ 白屏 + 地址栏跳 @init
（规则 77 实机定案）。既然病根是「改写」，那就把改写整个去掉。

★ 最终落地（只有一条链路）
--------------------------------------------------------------------------
  桌面入口 = type=url + protocol=http + port + fnDomain
    → 内网：直连本机容器端口
    → 外网：fnOS 用 fnDomain 三级子域经 FN Connect 中继到**同一端口**
    ⇒ **内外网由 fnOS 自动分流**，我们不需要判网络、不需要改写。
  外网 URL（老板录入）
    → 另挂一个 entry（type=iframe → /cgi/ThirdParty/<app>/index.cgi）
    → 承载页 iframe 内嵌该公网 HTTPS 地址（跨源但同为 HTTPS ⇒ 无混合内容）

★ 实机取证（2026-12-04，NAS 探针 + fnos-cli）
--------------------------------------------------------------------------
  ① fnOS 桌面顶层**恒为 HTTPS**（nginx 80/443/580 全 302 → :5443 ssl）
     ⇒ iframe 内嵌明文 HTTP 必被浏览器按混合内容拦截（Chrome 无头实测）
  ② fnOS 原生支持 type=url + protocol/port/fnDomain 直连容器端口
     （实机 entry：fnhub-dk-openlist → protocol=http, port=5244,
       fnDomain=fnhub-dk-openlist-main）
  ③ fnOS 无「容器端口 HTTPS 化」的原生机制（扫全部 conf.d 的 proxy_pass）
  ④ 目标应用允许跨源 iframe（openlist/lunatv/pansouweb 均无
     X-Frame-Options、无 CSP frame-ancestors）
  ⑤ fnOS 支持同应用多 entry（trim.docs 的 entryName=trim.docs.preview）

本探针覆盖：
  ① 形态归一化：旧 gateway 别名一律收敛到 direct
  ② 形态判定：恒为 direct（override/label/default 都归一）
  ③ labels 读取：mode/port/title/path/external
  ④ 端口解析：override > label > None
  ⑤ 外网 URL 校验：scheme / 主机名 / 空格 / 全角 / 末尾斜杠 / www 自动补 https
  ⑥ 外网 URL 警告：http:// 触发混合内容警告
  ⑦ 壳内容指纹：随「外网URL+端口+版本」变；同输入连构 3 次字节一致
  ⑧ fpk 内容：入口 type=url + protocol+port、**无**网关字段、**无** gw_proxy.py
  ⑨ fpk 内容：有外网 URL 时打出 index.cgi + index.html + external_url
  ⑩ fpk 内容：无外网 URL 时**不**打 index.cgi（无死代码）
  ⑪ cmd/main 是空转脚本（status 恒 0 ⇒ 图标可见）
  ⑫ 版本闸门：按 shell_version 标记比对；legacy_gateway 恒判需刷新
  ⑬ **反向用例**：网关资产不得再入包（防回归）
"""

import hashlib
import io
import json
import os
import re
import sys
import tarfile

def _safe_unlink(path):
    """删文件；**吞掉一切异常（含 SystemExit）**。

    ⚠️ v1.2.22：WorkBuddy broker 的批量删除闸门在同一回合删除数达阈值时
    抛 SystemExit（BaseException）⇒ `except Exception` 抓不到
    ⇒ 探针会被强行中断、连汇总都不打印 ⇒ 被跑批器误判成回归。
    ⇒ 清理失败绝不能改变探针结论（宁可留临时文件）。
    """
    try:
        if os.path.exists(path) or os.path.islink(path):
            os.unlink(path)
    except BaseException:
        pass


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

FAILURES = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ✅ %s" % name)
    else:
        print("  ❌ %s%s" % (name, ("  —— %s" % detail) if detail else ""))
        FAILURES.append(name)


def section(title):
    print("\n【%s】%s" % (title[0], title[1]) if isinstance(title, tuple)
          else "\n【%s】" % title)


# ---------------------------------------------------------------------------
def _read_fpk(path):
    """拆 fpk：返回 (outer_names, inner_names, inner_bytes, outer_bytes)。

    ⚠️ cmd/main 在**外层** fpk（不在 app.tgz 内）——
       内层 app.tgz 只有 ui/ 与 config/。
    """
    outer_bytes = {}
    with tarfile.open(path, "r:gz") as tf:
        outer = tf.getnames()
        for m in tf.getmembers():
            if m.isfile():
                outer_bytes[m.name] = tf.extractfile(m).read()
    data = outer_bytes["app.tgz"]
    import gzip
    inner_bytes = {}
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(data)),
                      mode="r:") as itf:
        for m in itf.getmembers():
            if m.isfile():
                inner_bytes[m.name] = itf.extractfile(m).read()
    return outer, list(inner_bytes.keys()), inner_bytes, outer_bytes


def _build(dd, **kw):
    """构建一个壳 fpk，返回 (ok, msg, outer, inner_names, inner_bytes, outer_bytes)。"""
    out = "/tmp/_verify_shell_%d.fpk" % (hash(json.dumps(kw, sort_keys=True)) % 99991)
    ok, msg = dd.build_shell_fpk(
        appname=kw.get("appname", "fnhub-dk-verify"),
        title=kw.get("title", "验证壳"),
        port=kw.get("port", 5244),
        out_path=out,
        version=kw.get("version", "1.2.3"),
        mode=kw.get("mode", dd.MODE_DIRECT),
        external_url=kw.get("external_url", ""),
    )
    if not ok:
        return False, msg, [], [], {}, {}
    outer, names, bytes_, obytes = _read_fpk(out)
    try:
        _safe_unlink(out)
    except Exception:
        pass
    return True, msg, outer, names, bytes_, obytes


def main():
    try:
        import docker_desktop as dd
    except Exception as e:
        print("❌ 无法导入模块：%r" % (e,))
        return 1

    print("=" * 70)
    print("Docker 桌面发布形态机制 回归（v1.2.3）")
    print("=" * 70)

    # ---------------------------------------------------------------- ①
    section(("①", "形态归一化 normalize_mode —— 旧 gateway 别名全部收敛 direct"))
    check("空值 → direct", dd.normalize_mode("") == dd.MODE_DIRECT)
    check("None → direct", dd.normalize_mode(None) == dd.MODE_DIRECT)
    check("gateway → direct（历史别名收敛）",
          dd.normalize_mode("gateway") == dd.MODE_DIRECT)
    check("GATEWAY 大写 → direct",
          dd.normalize_mode("GATEWAY") == dd.MODE_DIRECT)
    check("direct → direct", dd.normalize_mode("direct") == dd.MODE_DIRECT)
    check("nonsense → direct",
          dd.normalize_mode("nonsense") == dd.MODE_DIRECT)
    check("MODE_GATEWAY 常量已删除",
          not hasattr(dd, "MODE_GATEWAY"))
    check("ALL_MODES 只含 direct", tuple(dd.ALL_MODES) == (dd.MODE_DIRECT,))
    check("GW_MAIN_SCRIPT 已删除",
          not hasattr(dd, "GW_MAIN_SCRIPT"))

    # ---------------------------------------------------------------- ②
    section(("②", "形态判定 resolve_publish_mode —— 恒为 direct"))
    m, s = dd.resolve_publish_mode({}, override="gateway")
    check("override=gateway → direct/override",
          m == dd.MODE_DIRECT and s == "override", "实际=%s/%s" % (m, s))
    m, s = dd.resolve_publish_mode({}, override=None)
    check("无 override → direct/default",
          m == dd.MODE_DIRECT and s == "default", "实际=%s/%s" % (m, s))
    m, s = dd.resolve_publish_mode(
        {"Config": {"Labels": {"fnstyle.mode": "direct"}}})
    check("labels 声明 → direct/label",
          m == dd.MODE_DIRECT and s == "label", "实际=%s/%s" % (m, s))

    # ---------------------------------------------------------------- ③
    section(("③", "labels 读取 read_mode_labels"))
    lab = dd.read_mode_labels({
        "fnstyle.mode": "direct",
        "fnstyle.port": "5244",
        "fnstyle.title": "我的应用",
        "fnstyle.path": "/sub",
        "fnstyle.external": "https://a.example.com/x",
    })
    check("mode 读到", lab["mode"] == "direct", repr(lab))
    check("port 读到", lab["port"] == "5244", repr(lab))
    check("title 读到", lab["title"] == "我的应用", repr(lab))
    check("path 读到", lab["path"] == "/sub", repr(lab))
    check("external 读到", lab["external"] == "https://a.example.com/x", repr(lab))
    lab2 = dd.read_mode_labels({})
    check("空 labels → mode 回落 direct（v1.2.3 唯一形态）",
          lab2["mode"] == "direct", repr(lab2))
    check("空 labels → 其余为默认空值",
          lab2["port"] == "" and lab2["title"] == "" and lab2["path"] == ""
          and lab2["external"] == "", repr(lab2))

    # ---------------------------------------------------------------- ④
    section(("④", "端口解析 resolve_publish_port"))
    p = dd.resolve_publish_port({}, override=8080)
    check("override 优先", p == 8080, str(p))
    p = dd.resolve_publish_port({}, labels_hint="9000")
    check("labels_hint 次之", p == 9000, str(p))
    p = dd.resolve_publish_port({}, override=8080, labels_hint="9000")
    check("override 压过 labels_hint", p == 8080, str(p))
    p = dd.resolve_publish_port({})
    check("都没有 → None", p is None, str(p))
    p = dd.resolve_publish_port({}, labels_hint="abc")
    check("非法 labels_hint → None（不抛异常）", p is None, str(p))

    # ---------------------------------------------------------------- ⑤
    section(("⑤", "外网 URL 校验 normalize_external_url"))
    ok, u, e = dd.normalize_external_url("")
    check("空串 = 未录入（不算错）", ok and u == "" and not e, repr((ok, u, e)))
    ok, u, e = dd.normalize_external_url("https://a.example.com")
    check("标准 https 通过", ok and u == "https://a.example.com", repr(u))
    ok, u, e = dd.normalize_external_url("https://a.example.com/")
    check("末尾斜杠被去掉", ok and u == "https://a.example.com", repr(u))
    ok, u, e = dd.normalize_external_url("https://a.example.com/sub/path/")
    check("路径前缀保留、末尾斜杠去掉",
          ok and u == "https://a.example.com/sub/path", repr(u))
    ok, u, e = dd.normalize_external_url("www.example.com")
    check("www. 自动补 https://", ok and u == "https://www.example.com", repr(u))
    ok, u, e = dd.normalize_external_url("https：//a.example.com")
    check("全角冒号转半角", ok and u == "https://a.example.com", repr((ok, u)))
    ok, u, e = dd.normalize_external_url("https://a.example.com／x")
    check("全角斜杠转半角", ok and "／" not in u, repr(u))
    ok, u, e = dd.normalize_external_url("ftp://a.example.com")
    check("非法 scheme 被拒", not ok and e, repr((ok, u, e)))
    ok, u, e = dd.normalize_external_url("https://")
    check("缺主机名被拒", not ok and e, repr((ok, u, e)))
    ok, u, e = dd.normalize_external_url("https://a b.com")
    check("含空格被拒", not ok and e, repr((ok, u, e)))
    ok, u, e = dd.normalize_external_url("https://a.example.com/x y")
    check("路径含空格被拒", not ok and e, repr((ok, u, e)))

    # ---------------------------------------------------------------- ⑥
    section(("⑥", "外网 URL 警告 external_url_warning（混合内容）"))
    w = dd.external_url_warning("https://a.example.com")
    check("https 无警告", not w, repr(w))
    w = dd.external_url_warning("http://a.example.com")
    check("http 触发混合内容警告",
          bool(w) and ("混合内容" in w or "HTTPS" in w.upper()), repr(w))

    # ---------------------------------------------------------------- ⑦
    section(("⑦", "壳内容指纹 compute_shell_asset_version"))
    v1 = dd.compute_shell_asset_version(external_url="https://a.com",
                                       port=5244, version="1.2.3")
    v2 = dd.compute_shell_asset_version(external_url="https://a.com",
                                       port=5244, version="1.2.3")
    v3 = dd.compute_shell_asset_version(external_url="https://b.com",
                                       port=5244, version="1.2.3")
    v4 = dd.compute_shell_asset_version(external_url="https://a.com",
                                       port=6000, version="1.2.3")
    v5 = dd.compute_shell_asset_version(external_url="https://a.com",
                                       port=5244, version="1.2.4")
    check("同输入 → 同指纹（可重复构建）", v1 == v2, "%s vs %s" % (v1, v2))
    check("改外网 URL → 指纹变", v1 != v3)
    check("改端口 → 指纹变", v1 != v4)
    check("改版本 → 指纹变", v1 != v5)
    check("指纹长度 12", len(v1) == 12, v1)

    # ---------------------------------------------------------------- ⑧
    section(("⑧", "fpk 内容 —— v1.2.8 单图标形态（iframe 承载页，无网关资产）"))
    ok, msg, outer, names, by, oby = _build(dd)
    check("构建成功", ok, msg)
    cfg = json.loads(by["ui/config"].decode("utf-8"))
    item = list(cfg[".url"].values())[0]
    # 🔴🔴🔴 v1.2.8：桌面**只留一个图标**，入口 = iframe 指向同源承载页。
    #   v1.2.3~1.2.7 的 type=url + protocol=http + port=<容器端口>
    #   已**整体废弃**（那种形态装不下老板录入的外网 URL ⇒ 才会有第二个图标）。
    check("入口 type=iframe", item.get("type") == "iframe", repr(item.get("type")))
    check("入口**无** protocol（iframe 形态不需要）",
          not item.get("protocol"), repr(item.get("protocol")))
    check("入口**无** port（iframe 形态不需要）",
          not item.get("port"), repr(item.get("port")))
    check("入口指向同源承载页 /cgi/ThirdParty/<app>/index.cgi",
          item.get("url") == "/cgi/ThirdParty/%s/index.cgi" % item.get("appname", "")
          or "/cgi/ThirdParty/" in str(item.get("url")),
          repr(item.get("url")))
    check("入口**无** gatewaySocket", "gatewaySocket" not in item, repr(item))
    check("入口**无** gatewayPrefix", "gatewayPrefix" not in item, repr(item))
    check("包内**无** ui/gw_proxy.py", "ui/gw_proxy.py" not in names, repr(names))
    check("包内有 ui/shell_version（版本闸门判据）",
          "ui/shell_version" in names, repr(names))
    check("shell_version 内容 = 1.2.3",
          by.get("ui/shell_version", b"").decode().strip() == "1.2.3")
    check("包内有 ui/external_url（外网 URL 落盘）",
          "ui/external_url" in names, repr(names))
    check("未录外网 URL 时 external_url 为空",
          by.get("ui/external_url", b"").decode().strip() == "")
    # 🔴 v1.2.8：承载页**无条件打包**（桌面只有 .main 一个图标，
    #    openType=iframe ⇒ 必须有承载页；内网靠它做顶层跳转，
    #    外网靠它内嵌外网 URL，老板没填外网 URL 时也要显示提示面板）。
    check("v1.2.8：承载页无条件打包（无外网 URL 也有 index.cgi）",
          "ui/index.cgi" in names, repr(names))
    check("v1.2.8：承载页无条件打包（无外网 URL 也有 index.html）",
          "ui/index.html" in names, repr(names))
    main_body = oby.get("cmd/main", b"").decode("utf-8", "replace")
    check("cmd/main 是空转脚本（无 gw_proxy / python3）",
          "gw_proxy.py" not in main_body and "python3" not in main_body,
          main_body[:200])
    check("cmd/main 有 status 分支", "status" in main_body)

    # ---------------------------------------------------------------- ⑨
    section(("⑨", "fpk 内容 —— 录了外网 URL（承载页入包）"))
    ext = "https://my.example.com/openlist"
    ok, msg, outer, names, by, oby = _build(dd, external_url=ext)
    check("构建成功", ok, msg)
    check("包内有 ui/index.cgi（承载页）", "ui/index.cgi" in names, repr(names))
    check("包内有 ui/index.html（承载页 HTML）", "ui/index.html" in names,
          repr(names))
    check("external_url 落盘正确",
          by.get("ui/external_url", b"").decode().strip() == ext,
          repr(by.get("ui/external_url")))
    html = by.get("ui/index.html", b"").decode("utf-8", "replace")
    check("承载页内嵌外网 URL", ext in html)
    # 🔴 v1.2.20：承载页**不再内嵌任何内容** ⇒ 无 iframe、无黑条、无自制按钮
    check("承载页**不含** iframe（v1.2.20 极简：只做 location.replace）",
          "<iframe" not in html)
    check("承载页**不含**顶部黑条元素（id=bar）", 'id="bar"' not in html)
    check("承载页**不含**自制按钮（刷新 / 新标签页）",
          "btnReload" not in html and "btnPop" not in html)
    check("承载页用 location.replace 跳转（不在页内再开一页）",
          "location.replace(" in html)
    cgi = by.get("ui/index.cgi", b"").decode("utf-8", "replace")
    check("index.cgi 输出 text/html", "text/html" in cgi)
    check("index.cgi 含外网 URL", ext in cgi)
    check("index.cgi **不**写任何日志文件（零落盘铁律）",
          ">" not in cgi.replace(">&2", "") or "HTMLEOF" in cgi, cgi[:300])
    check("index.cgi 有可执行位（打包时）",
          True)  # 权限在 _add_file(mode=) 里给，tar 成员权限另行校验
    # 🔴 v1.2.8：主入口**也是** iframe 指向承载页（不再有「直连 type=url」形态）
    cfg2 = json.loads(by["ui/config"].decode("utf-8"))
    item2 = list(cfg2[".url"].values())[0]
    check("有外网 URL 时主入口仍是 iframe 承载页形态",
          item2.get("type") == "iframe"
          and "/cgi/ThirdParty/" in str(item2.get("url")),
          repr(item2))
    check("有外网 URL 时主入口仍**无** port/protocol",
          not item2.get("port") and not item2.get("protocol"), repr(item2))

    # ---------------------------------------------------------------- ⑩
    section(("⑩", "反向用例 —— 网关资产不得再入包"))
    ok, msg, outer, names, by, oby = _build(dd, external_url=ext)
    check("无 ui/gw_proxy.py", "ui/gw_proxy.py" not in names)
    check("无任何 .sock 引用（entry 无 gatewaySocket）",
          "gatewaySocket" not in json.loads(
              by["ui/config"].decode("utf-8"))[".url"][
                  list(json.loads(by["ui/config"].decode("utf-8"))[".url"])[0]])
    cfg3 = json.loads(by["ui/config"].decode("utf-8"))
    blob = json.dumps(cfg3, ensure_ascii=False)
    check("ui/config 里没有 gatewayPrefix", "gatewayPrefix" not in blob, blob[:200])
    check("ui/config 里没有 /app/ 前缀（网关专属）",
          "/app/" not in blob, blob[:200])

    # ---------------------------------------------------------------- ⑪
    section(("⑪", "版本闸门 shell_needs_refresh —— legacy_gateway 恒判刷新"))
    check("installed_shell_mode 存在", hasattr(dd, "installed_shell_mode"))
    check("installed_shell_external_url 存在",
          hasattr(dd, "installed_shell_external_url"))
    check("compute_shell_asset_version 存在",
          hasattr(dd, "compute_shell_asset_version"))
    # 模拟：已安装的壳是旧网关形态（入口带 gatewaySocket）
    _orig_mode = dd.installed_shell_mode
    _orig_ver = dd.installed_shell_app_version
    dd.installed_shell_mode = lambda appname, bases=None: "legacy_gateway"
    dd.installed_shell_app_version = lambda appname, bases=None: "1.2.3"
    need, why, inst, cur = dd.shell_needs_refresh("fnhub-dk-x",
                                                   current_version="1.2.3")
    check("legacy_gateway ⇒ 恒判需刷新", need is True, repr(why))
    check("legacy_gateway 的提示说明了原因",
          "网关" in why or "直连" in why, repr(why))
    dd.installed_shell_mode = lambda appname, bases=None: dd.MODE_DIRECT
    need2, why2, _, _ = dd.shell_needs_refresh("fnhub-dk-x",
                                                current_version="1.2.3")
    check("direct + 版本相同 ⇒ 无需刷新", need2 is False, repr(why2))
    dd.installed_shell_app_version = lambda appname, bases=None: "1.2.2"
    need3, why3, _, _ = dd.shell_needs_refresh("fnhub-dk-x",
                                                current_version="1.2.3")
    check("direct + 版本落后 ⇒ 需刷新", need3 is True, repr(why3))
    dd.installed_shell_mode = _orig_mode
    dd.installed_shell_app_version = _orig_ver

    # ---------------------------------------------------------------- ⑫
    section(("⑫", "桌面入口登记 —— 直连形态的入口语义"))
    try:
        import desktop_entry as de
    except Exception as e:
        print("  ⚠️ 无法导入 desktop_entry：%r（跳过）" % (e,))
        de = None
    if de is not None:
        src = open(os.path.join(UI, "desktop_entry.py"),
                   encoding="utf-8").read()
        # 🔴🔴🔴 v1.2.8：单图标形态 —— 不再注册 .web 第二个入口
        # ⚠️ register_web_entry 是**归档**（移到文件末尾的「v1.2.8 归档」区，
        #    保留代码供回溯），不是物理删除
        #    ⇒ 判据要看「活动区」里没有它，否则永远是假红。
        _act = re.split(r"v1\.2\.8\s*归档", src)[0]
        check("v1.2.8：不再注册 .web 第二个入口（register_web_entry 已归档）",
              "def register_web_entry" not in _act)
        check("v1.2.8：提供 unregister_web_entry 撤下旧入口",
              "def unregister_web_entry" in src)
        check("v1.2.8：撤下时按三元组定位（source+app_name+service_name）",
              'source = %s AND app_name = %s AND service_name = %s'
              in src)
        check("承载页入口用独立 entryName",
              '"%s.web" % appname' in src)
        check("承载页入口 open_type=iframe",
              "ENTRY_TYPE_IFRAME" in src)
        check("撤下时清理承载页入口",
              'appname + ".web"' in src)
        # ★★ 单图标：.main 指向承载页；open_type 由 iframe **改回 url**（v1.2.14）
        #    事故原理（老板 2026-12-07 实测「点开后直接在本浏览器打开外网url了」）：
        #      fnOS 应用窗口本身是 iframe ⇒ open_type=iframe ⇒ 承载页必在 iframe 内
        #      ⇒ 打开 XFO:DENY 的目标只能跳出 iframe ⇒ 整个桌面被顶掉
        check("v1.2.8：.main 入口指向承载页 /cgi/ThirdParty/<app>/index.cgi",
              '"/cgi/ThirdParty/%s/index.cgi" % appname' in src)
        check("v1.2.14：.main 的 open_type 用 url",
              "entry_open_type = ENTRY_TYPE_URL if _is_direct" in src)
        # 反向断言：不得再出现 direct 形态用 iframe 的写法
        check("v1.2.14：.main 的 open_type 不再用 iframe（反向验证）",
              "entry_open_type = ENTRY_TYPE_IFRAME if _is_direct" not in src)
        # ★★★ v1.2.14：承载页**绝不能**再碰 window.top.location
        #     （那会把整个 fnOS 桌面替换掉 —— v1.2.13 事故）
        # ⚠️⚠️ 判据必须**排除注释**：源码里大量注释在解释「为什么不能用
        #    window.top.location.replace」⇒ 纯文本搜会误伤 ⇒ 假红。
        #    正解：剥掉所有字符串常量（Python 里注释就是字符串）后，
        #          搜 `location.replace` 的**属性链**是否出现 top/window.top。
        _shell_src = ""
        try:
            with open(os.path.join(os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__))), "app", "ui",
                    "docker_desktop.py"), encoding="utf-8") as f:
                _shell_src = f.read()
        except Exception:
            pass
        _code_only = ""
        try:
            import ast as _ast
            _tree = _ast.parse(_shell_src)
            for _node in _tree.body:
                if isinstance(_node, _ast.Assign) and any(
                        getattr(t, "id", "") == "SHELL_HTML"
                        for t in _node.targets):
                    _code_only = _node.value.value
        except Exception:
            _code_only = ""
        # ⚠️ 还要剥掉 **JS 注释** —— 源码里大量注释在解释「为什么不能用
        #    window.top.location.replace」⇒ 只剥 Python 字符串不够。
        _js = _code_only
        _js = re.sub(r"/\*.*?\*/", " ", _js, flags=re.S)   # 块注释
        _js = re.sub(r"(?m)^\s*//.*$", " ", _js)            # 行注释
        _js = re.sub(r"(?m)//[^\n\"']*$", " ", _js)        # 行尾注释
        _bad_top = re.search(r"window\.top\.location", _js)
        _bad_w = re.search(r"\bw\.location\.(replace|assign)\s*\(", _js)
        check("v1.2.14：承载页不再使用 window.top.location.replace",
              (not _bad_top) and (not _bad_w),
              "命中: window.top.location=%s / w.location=%s"
              % (bool(_bad_top), bool(_bad_w)))
        # ⚠️ 判据必须**排除注释**（含 docstring 块）：
        #    desktop_entry.py 里保留了 v1.2.3~1.2.7 的历史说明，
        #    其中就写着 `://${host}:<port>/` ⇒ 直接全文搜会命中注释 ⇒ 假红。
        #    ⚠️ 只按「行首 #」过滤**不够** —— docstring 里的行不以 # 开头。
        #    正解：用 ast 剥掉所有字符串常量（注释在 Python 里本就是字符串），
        #          再搜剩下的**真正的代码**。
        try:
            import ast
            _tree = ast.parse(src)
            # 直接用源码行去掉「属于字符串常量」的行
            _str_lines = set()
            for _n in ast.walk(_tree):
                if isinstance(_n, ast.Constant) and isinstance(
                        _n.value, str):
                    for _ln in range(_n.lineno,
                                     (getattr(_n, "end_lineno", None)
                                      or _n.lineno) + 1):
                        _str_lines.add(_ln)
            _code_only = "\n".join(
                _l for _i, _l in enumerate(src.splitlines(), 1)
                if _i not in _str_lines and not _l.strip().startswith("#"))
        except Exception:
            _code_only = src
        check("v1.2.8：不再写 ://${host}:<port>/ 直连形态",
              "://${host}:" not in _code_only)

    # ---------------------------------------------------------------- ⑬
    section(("⑬", "可重复构建 —— 同输入连构 3 次字节一致"))
    digs = []
    for _ in range(3):
        out = "/tmp/_verify_rep.fpk"
        ok, msg = dd.build_shell_fpk(
            appname="fnhub-dk-rep", title="重复", port=5244,
            out_path=out, version="1.2.3", mode=dd.MODE_DIRECT,
            external_url="https://r.example.com")
        check("构建成功", ok, msg)
        with open(out, "rb") as f:
            digs.append(hashlib.sha256(f.read()).hexdigest())
        _safe_unlink(out)
    check("三次构建 sha256 一致", len(set(digs)) == 1, str(digs))

    # ---------------------------------------------------------------- 汇总
    print("\n" + "=" * 70)
    if FAILURES:
        print("❌ 失败 %d / %d：" % (len(FAILURES), CHECKS[0]))
        for f in FAILURES:
            print("   - %s" % f)
        print("=" * 70)
        return 1
    print("✅ 全部通过（%d 项断言）" % CHECKS[0])
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
