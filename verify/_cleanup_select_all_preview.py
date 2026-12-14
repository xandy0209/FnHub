#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成「系统清理 · 全选」的浏览器验证预览页（真实 CSS + 真实 JS + 合成实机形态数据）。

⚠️ 为什么不用实机数据：
   实机数据依赖 NAS 在线、且每次扫描结果会变（958 项、safe 12 项等）
   ⇒ 长期回归需要**确定性**数据 ⇒ 这里按实机的**真实形态**合成：
     - ★ **v1.2.35：3 个分类**（app / docker / system）——
       AI 工具操作残留分类已下线（老板需求），与实机 kinds 接口一致
     - safe 项**分散在 3 个分类**（app 4 / docker 1 / system 1）
       —— 这一点是关键：只有 safe 分散，才能验证「跨分类全选」和
          「取消本类不影响别的分类」这两个作用域语义
     - caution 项集中（docker 11 / app 4 / system 3）
       —— 模拟实机 946/958 是 caution 的形态

★ mock 有两个必须做对的地方（都是 v1.2.29 预览验证时实测踩到的）：
   ① 装在 cleanup.js **之前** —— cleanup.js 在 readyState==='complete' 时立即 init()
      ⇒ loadKinds() 已用真 fetch 发出 ⇒ mock 后装就来不及（kindsMeta 为空）
   ② 必须提供 **text()** —— api() 用 r.text() 再 JSON.parse（cleanup.js:65-69）
      ⇒ 只给 json() 会抛异常并被 .catch 吞掉 ⇒ 表现为「未发现可清理的垃圾」（假绿）

用法：python3 verify/_cleanup_select_all_preview.py [输出目录]
"""
import json, os, shutil, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DST = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fnhub_cl_selall"
os.makedirs(DST, exist_ok=True)

# ---- 真实产品文件（不是副本）----
shutil.copy(f"{ROOT}/app/ui/static/css/app.css", f"{DST}/app.css")
shutil.copy(f"{ROOT}/app/ui/static/js/cleanup.js", f"{DST}/cleanup.js")

# ---- 合成实机形态数据 ----
KINDS = [
    ("app_meta_shell",         "app",    "应用元数据空壳",   "safe"),
    ("app_data_residue",       "app",    "应用数据残留",     "caution"),
    ("app_conf_residue",       "app",    "应用配置残留",     "caution"),
    ("app_home_residue",       "app",    "应用主页残留",     "caution"),
    ("docker_dangling_image",  "docker", "悬空镜像",         "safe"),
    ("docker_dangling_volume", "docker", "悬空数据卷",       "caution"),
    ("sys_log_old",            "system", "系统旧日志",       "safe"),
    ("sys_var_log_old",        "system", "系统服务日志",     "caution"),
]
GROUPS = [
    {"key": "app",    "title": "应用清理残留",     "icon": "\U0001f4e6"},
    # ⚠️ v1.2.35：AI 工具操作残留分组已下线（老板需求：去掉该清理分类）
    {"key": "docker", "title": "Docker 残留垃圾",  "icon": "\U0001f433"},
    {"key": "system", "title": "系统相关垃圾",     "icon": "\U0001f9f9"},
]

# 每类：safe 数量 / caution 数量（对齐实机：safe 分散、caution 集中）
MIX = {"app": (4, 4), "docker": (1, 11), "system": (1, 3)}

items, kinds = [], []
for kind, grp, label, risk in KINDS:
    kinds.append({"kind": kind, "group": grp, "label": label, "risk": risk})
    ns, nc = MIX[grp]
    n = ns if risk == "safe" else nc
    for i in range(n):
        items.append({
            "kind": kind, "path": "/vol1/%s/%s-%d" % (grp, kind, i),
            "label": "%s · item-%d" % (label, i), "risk": risk,
            "risk_note": "安全可回收" if risk == "safe" else "内可能包含业务数据",
            "default_checked": risk == "safe", "size": 0, "size_text": "0 B",
            "group": grp,
        })

DATA = {"items": items, "kinds": kinds, "groups": GROUPS}

MOCK = """<script>
// ★★ mock 必须装在 cleanup.js **之前**，且必须提供 **text()**（理由见文件头）
var DATA = __DATA__;
// ★ v1.2.35：请求记录表 —— 供分批执行探针断言「真的发出了 N 个请求」
//   window.__fetchLog = [{url, body, items:[...]}]
window.__fetchLog = [];
window.fetch = function (url, opt) {
  var payload;
  var bodyObj = null;
  if (opt && opt.body !== undefined) {
    try { bodyObj = JSON.parse(opt.body); } catch (e) { bodyObj = null; }
  }
  window.__fetchLog.push({
    url: String(url),
    body: bodyObj,
    items: (bodyObj && bodyObj.items) || []
  });
  if (String(url).indexOf('cleanup/kinds') >= 0) {
    payload = { success: true, kinds: DATA.kinds, groups: DATA.groups };
  } else if (String(url).indexOf('cleanup/scan') >= 0) {
    var total = DATA.items.reduce(function (a, x) { return a + (x.size || 0); }, 0);
    payload = { success: true, items: DATA.items, errors: [], count: DATA.items.length,
                elapsed: 2.1, total_size: total };
  } else if (String(url).indexOf('cleanup/execute') >= 0) {
    // ★ v1.2.35：执行接口按当批返回结果（模拟后端逐项成功）
    var n = ((bodyObj && bodyObj.items) || []).length;
    payload = { success: true, done: n, failed: 0, freed_bytes: n * 1024,
                freed_text: (n * 1024) + ' B', batches: 1,
                results: ((bodyObj && bodyObj.items) || []).map(function (it) {
                  return { kind: it.kind, path: it.path, ok: true,
                           message: '模拟成功', freed: 1024 };
                }) };
  } else if (String(url).indexOf('cleanup/history_add') >= 0) {
    payload = { success: true };
  } else {
    payload = { success: true };
  }
  var body = JSON.stringify(payload);
  return Promise.resolve({
    ok: true, status: 200,
    text: function () { return Promise.resolve(body); },
    json: function () { return Promise.resolve(payload); }
  });
};
</script>"""

HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>FnHub · 系统清理（选择语义验证预览）</title>
<link rel="stylesheet" href="app.css">
</head>
<body>
<div class="wrap">
  <section class="card" id="cleanupCard">
    <div class="cl-head">
      <h3>系统清理</h3>
      <div class="cl-head-actions">
        <span class="spacer"></span>
        <button class="btn sm" id="btnCleanupScan" type="button">开始扫描</button>
        <button class="btn sm" id="btnCleanupReset" type="button" hidden>清空勾选</button>
        <button class="btn sm danger" id="btnCleanupExec" type="button" disabled>清理选中项</button>
      </div>
    </div>
    <div class="cl-status" id="cleanupStatusLine"></div>
    <!-- ★ v1.2.32~1.2.34：真实结构
         #cleanupToolbar(flex) 下挂 #cleanupTabs 与 #clBulkGlobal（**兄弟节点**，
         全局按钮在标签行最右侧）；
         #cleanupBulk（计数 + 本类按钮）是**独立的第二行**，靠左对齐。 -->
    <div class="cl-toolbar" id="cleanupToolbar" hidden>
      <div class="cl-tabs" id="cleanupTabs"></div>
      <div class="cl-bulk-global" id="clBulkGlobal" hidden>
        <button type="button" class="btn sm" id="btnCleanupSelectAll">选择所有项目（全部）</button>
      </div>
    </div>
    <div class="cl-bulk" id="cleanupBulk" hidden>
      <span class="cl-bulk-cnt" id="clBulkCount">已选 0 / 0 项</span>
      <div class="cl-bulk-group" id="clBulkCurrent" hidden>
        <button type="button" class="btn sm" id="btnCleanupSelectCurrent">选择所有项目</button>
        <button type="button" class="btn sm" id="btnCleanupSelectCurrentSafe">选中所有安全项</button>
      </div>
    </div>
    <div id="cleanupList" class="cl-list"></div>
  </section>
</div>
__MOCK__
<script src="cleanup.js"></script>
<script>
window.addEventListener('load', function () {
  setTimeout(function () {
    try { window.FnHubCleanup.scan(); } catch (e) { console.error(e); }
  }, 80);
});
</script>
</body></html>"""

html = HTML.replace("__MOCK__", MOCK).replace("__DATA__", json.dumps(DATA, ensure_ascii=False))
open(f"{DST}/index.html", "w", encoding="utf-8").write(html)

from collections import Counter
print("[ok] 预览页已生成：%s" % DST)
print("     %d 项 / %d kinds / %d groups" % (len(items), len(kinds), len(GROUPS)))
print("     risk 分布: %s" % dict(Counter(x["risk"] for x in items)))
print("     各分类 safe 数: %s" % {g: MIX[g][0] for g in MIX})
