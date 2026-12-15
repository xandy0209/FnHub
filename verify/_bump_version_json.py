#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""升版：把**全部 7 处**版本号定点替换到目标版本（**不重排、不重新序列化**）。

★★ 为什么必须「枚举全部 9 个键」而不是「只改这次变了的键」
   v1.2.24~v1.2.27 四次升版只改了 version/url/downloadUrl/changelog/sha256/md5/size
   **七个** ⇒ 漏掉了 v1.1.100 起就有的 releaseDate / publishedAt
   ⇒ 前端「发布日期」显示为空（v1.2.28 修复的正是这个回归）。
   ⇒ 本脚本**先断言基线就是 9 键**，再逐键定点替换，漏了会立刻报错。

★ 另一个教训（v1.2.29 实测）：
   `git checkout -- version.json` 会把**版本号/changelog 一起还原**（不只还原坏的那次编辑）
   ⇒ 改完 version.json 千万别顺手 checkout 它。

★★★ v1.2.31 新增：版本号**不止 version.json 一处**
   实机事故（2026-12-10）：v1.2.30 升版时**漏改了 index.cgi 的 APP_VERSION**
   ⇒ NAS 上 `/api/version` 返回 current="1.2.29"
   ⇒ 页面顶部胶囊 v1.2.30、更新横幅却写「（当前 v1.2.29）」⇒ 同页两个版本号打架
   ⇒ 且「立即更新」会把已经是 1.2.30 的包再装一遍。

   ⇒ 正解：**升版脚本一次性同步全部 7 处**，漏任何一处直接报错退出。
      （7 处清单见 VERSION_SITES；由 verify/probe_version_consistency.py 独立复核）

用法：python3 verify/_bump_version_json.py <目标版本> <fpk 路径>
"""
import datetime
import json
import os
import re
import subprocess
import sys
from collections import OrderedDict

EXPECTED_KEYS = ["version", "url", "downloadUrl", "changelog",
                 "sha256", "md5", "size", "releaseDate", "publishedAt"]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# 版本号的全部硬编码点 —— **升版必须全部同步**
# ⚠️ index.cgi 的 APP_VERSION 现在是**构建期占位符**（`__APP_VERSION__`）
#    ⇒ 升版时**不需要**改它（build.sh 会注入）⇒ 这一处标 None 表示「跳过」。
#    ⚠️ 但**源码里若被写成真值**（历史遗留），仍要同步 ——
#    否则 build.sh 的整行替换会匹配不到、且页面显示矛盾。
# ---------------------------------------------------------------------------
VERSION_SITES = [
    # (标签, 相对路径, 行正则, 替换模板)  —— 模板里 {v} 是版本号
    ("manifest.version",      "manifest",                   r'^(version\s*=\s*)([0-9][^\s#]*)',      r'\g<1>%s'),
    ("index.html ver-pill",   "app/ui/index.html",          r'(id="verPill"[^>]*>\s*v)([0-9][^<]*)(<)', r'\g<1>%s\g<3>'),
    ("app.js APP_VERSION",    "app/ui/static/js/app.js",    r"(var\s+APP_VERSION\s*=\s*')([^']*)(')", r'\g<1>%s\g<3>'),
    ("monitor_collect",       "app/ui/monitor_collect.py",  r'(^COLLECT_VERSION\s*=\s*")([^"]*)(")', r'\g<1>%s\g<3>'),
    ("app_version fallback",  "app/ui/app_version.py",      r'(^_FALLBACK\s*=\s*")([^"]*)(")',      r'\g<1>%s\g<3>'),
    # ★ v1.2.63 补：sysbackup.py 自带的 APP_VERSION（写进备份包 manifest 的 appVersion）
    #   之前漏在这里 ⇒ 升版后 probe_sysbackup 的 A 段（与 manifest.version 比对）会红
    ("sysbackup APP_VERSION", "app/ui/sysbackup.py",        r'(^APP_VERSION\s*=\s*")([^"]*)(")',    r'\g<1>%s\g<3>'),
]

# ⚠️ 构建期注入点 —— **升版脚本不改**，由 build.sh 在打包时注入
#
# ★ 为什么必须跳过 index.cgi（v1.2.31 定案）：
#   它的源码值是**占位符** `__APP_VERSION__`，真值由 build.sh 注入。
#   若升版脚本把它改成真值 ⇒
#     ① 破坏「源码不写死版本号」契约（源码态 _from_index_cgi 会误命中）；
#     ② 下次升版又要改一次 ⇒ 版本号在源码里反复横跳。
#   ⇒ 同步脚本**只改真值点**，构建期点一律跳过。
BUILD_INJECTED_SITES = [
    ("index.cgi APP_VERSION", "app/ui/index.cgi", r'^APP_VERSION\s*=\s*"([^"]*)"'),
]



def die(msg):
    print("[fail] %s" % msg)
    sys.exit(1)


def sync_version_sites(ver):
    """把其余 6 处硬编码版本号同步到 ver（version.json 由主流程处理）。

    ★ 逐文件**整行定点替换**，绝不「打平→重新序列化」
      （那会破坏 JSON/JS 的跨行结构）。

    ⚠️ 幂等：已经是目标值的点原样保留（不报错）——
       允许「先手工改一处、再跑脚本补齐其余」的用法。
    """
    changed, skipped, missing = [], [], []
    for label, rel, pat, tmpl in VERSION_SITES:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            missing.append("%s (%s 不存在)" % (label, rel))
            continue
        raw = open(p, encoding="utf-8").read()
        m = re.search(pat, raw, re.M)
        if not m:
            missing.append("%s (%s 里匹配不到)" % (label, rel))
            continue
        cur = m.group(2)
        if cur == ver:
            skipped.append("%s 已是 %s" % (label, ver))
            continue
        new_raw, n = re.subn(pat, tmpl % ver, raw, count=1, flags=re.M)
        if n != 1:
            missing.append("%s 替换了 %d 次（期望 1）" % (label, n))
            continue
        open(p, "w", encoding="utf-8").write(new_raw)
        changed.append("%s: %s → %s" % (label, cur, ver))

    print("[ok] 版本号同步：改 %d 处 / 已一致 %d 处" % (len(changed), len(skipped)))
    for c in changed:
        print("     · %s" % c)
    for s in skipped:
        print("     · %s" % s)
    if missing:
        die("以下版本号点没匹配上：%s" % missing)

    # ★ 构建期注入点：必须是**占位符**（不是真值）
    #    若被写成真值 ⇒ 说明有人手改了它 ⇒ 会破坏「构建期注入」契约。
    for label, rel, pat in BUILD_INJECTED_SITES:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            die("构建期注入点不存在：%s" % rel)
        m = re.search(pat, open(p, encoding="utf-8").read(), re.M)
        if not m:
            die("构建期注入点 %s 里匹配不到 APP_VERSION" % rel)
        if m.group(1) != "__APP_VERSION__":
            die("构建期注入点 %s 的值是 %r（应为占位符 __APP_VERSION__）"
                "—— 请把它还原成占位符，版本号由 build.sh 注入"
                % (rel, m.group(1)))
        print("     · %s 保持构建期占位符（由 build.sh 注入）" % label)
    return changed


def main():
    if len(sys.argv) < 3:
        die("用法：python3 _bump_version_json.py <版本> <fpk>")
    ver, fpk = sys.argv[1], sys.argv[2]

    # ⚠️⚠️ v1.2.50 修：必须用 ROOT 拼绝对路径。
    #    原实现 `p = "version.json"` 是**相对当前工作目录**的 ⇒
    #    在仓库根跑找不到、在 verify/ 跑读到的是另一个文件 ⇒ 行为不可预期。
    p = os.path.join(ROOT, "version.json")
    raw = open(p, encoding="utf-8").read()
    data = json.loads(raw, object_pairs_hook=OrderedDict)

    # ★ 基线断言：必须是完整 9 键
    if list(data.keys()) != EXPECTED_KEYS:
        die("version.json 键集合不是预期的 9 键：%s" % list(data.keys()))
    print("[ok] 基线 9 键齐全")

    sha = subprocess.run(["shasum", "-a", "256", fpk],
                         capture_output=True, text=True).stdout.split()[0]
    md5 = subprocess.run(["md5", "-q", fpk],
                         capture_output=True, text=True).stdout.strip()
    size = str(subprocess.run(["wc", "-c", fpk],
                              capture_output=True, text=True).stdout.split()[0])
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # changelog 从 manifest 读（唯一权威来源，避免两处写不同）
    mf = open(os.path.join(ROOT, "manifest"), encoding="utf-8").read()
    import re
    m = re.search(r"^changelog\s*=\s*(.*)$", mf, re.M)
    if not m:
        die("manifest 里解析不出 changelog")
    changelog = m.group(1).strip()

    base = "https://github.com/xandy0209/FnHub/releases/download/v%s/fnhub_%s_all.fpk" % (ver, ver)
    repl = OrderedDict([
        ("version", json.dumps(ver)),
        ("url", json.dumps(base)),
        ("downloadUrl", json.dumps(base)),
        ("changelog", json.dumps(changelog, ensure_ascii=False)),
        ("sha256", json.dumps(sha)),
        ("md5", json.dumps(md5)),
        ("size", size),
        ("releaseDate", json.dumps(now)),
        ("publishedAt", json.dumps(now)),
    ])

    seen = {k: 0 for k in repl}
    out = []
    for ln in raw.split("\n"):
        s = ln.strip()
        hit = None
        for k in repl:
            if s.startswith('"%s"' % k):
                hit = k
                break
        if hit:
            indent = ln[:len(ln) - len(ln.lstrip())]
            # ⚠️ 末键（publishedAt）不能带尾逗号，否则 JSON 非法
            tail = "" if hit == "publishedAt" else ","
            ln = '%s"%s": %s%s' % (indent, hit, repl[hit], tail)
            seen[hit] += 1
        out.append(ln)
    open(p, "w", encoding="utf-8").write("\n".join(out))

    # ★ 复核：仍是 9 键、值全对
    d2 = json.loads(open(p, encoding="utf-8").read(), object_pairs_hook=OrderedDict)
    if list(d2.keys()) != EXPECTED_KEYS:
        die("替换后键集合变了：%s" % list(d2.keys()))
    for k in repl:
        if seen[k] != 1:
            die("键 %s 替换了 %d 次（期望 1 次）" % (k, seen[k]))
        if str(d2[k]) != str(repl[k].strip('"')) and k != "changelog":
            die("键 %s 值不符：%r != %r" % (k, d2[k], repl[k]))
    if not d2["changelog"].startswith(ver + "："):
        die("changelog 开头不是 %s：%s" % (ver, d2["changelog"][:40]))
    if not d2["releaseDate"] or not d2["publishedAt"]:
        die("releaseDate/publishedAt 为空")

    print("[ok] version.json 已升到 %s，9 键全部就位" % ver)
    print("     sha256 = %s" % sha)
    print("     md5    = %s" % md5)
    print("     size   = %s" % size)
    print("     releaseDate = publishedAt = %s" % now)

    # ★★ 同步其余 6 处硬编码版本号（v1.2.31 新增）
    #    ⚠️ 必须在 version.json 写完之后做 ⇒ 出错时两个文件状态一致，
    #       不会出现「version.json 已升、其它处没升」的半吊子状态。
    sync_version_sites(ver)

    # ★ 最终自检：全部**真值点**必须等于 ver（不等 ⇒ 直接失败）
    bad = []
    for label, rel, pat, _tmpl in VERSION_SITES:
        fp = os.path.join(ROOT, rel)
        if not os.path.exists(fp):
            continue
        mm = re.search(pat, open(fp, encoding="utf-8").read(), re.M)
        if not mm:
            continue
        got = mm.group(2)
        if got != ver:
            bad.append("%s=%r（期望 %s）" % (label, got, ver))
    if bad:
        die("版本号同步后仍不一致：%s" % bad)
    print("[ok] 全部真值版本号点已一致：%s" % ver)


if __name__ == "__main__":
    main()
