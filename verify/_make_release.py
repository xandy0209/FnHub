#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""创建/校验 GitHub Release（fnhub）。

★ 为什么不用 python urllib 直连 api.github.com：
  本机代理（127.0.0.1:50033）只放行 api.github.com / uploads.github.com，
  但**要求特定 UA/认证路径** ⇒ python urllib 直连会 403。
  ⇒ 正解：**用 `gh` CLI**（代理 + keyring 认证 + UA 都已处理好）。

★ ⚠️ 两个踩过的坑：
  ① `python3 - <<'PY' > /tmp/body.json` —— shell 重定向与脚本内的文件写入
     **互相打架** ⇒ 文件内容被覆盖 ⇒ API 返回 HTTP 400 "Problems parsing JSON"。
     ⇒ 用 `gh` 后这个问题自然消失（notes 走文件参数）。
  ② 钥匙串里的 `gh:github.com` 条目里存的**不是** GitHub token
     （实测是 Grafana 的 `go-k...` ⇒ API 返 401 Bad credentials）。
     ⇒ 真正的 token 由 `gh` 自己管（`gh auth token`，`gh` 不在 PATH，
        在 ~/bin）。

用法：
    export PATH="/Users/xandy0416/bin:$PATH"
    python3 verify/_make_release.py 1.2.39
    python3 verify/_make_release.py 1.2.39 --check-only
"""
import json
import os
import subprocess
import sys

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
REPO = "xandy0209/FnHub"
GH = "/Users/xandy0416/bin/gh"


def gh(*args, check=True):
    env = dict(os.environ)
    env["PATH"] = "/Users/xandy0416/bin:" + env.get("PATH", "")
    p = subprocess.run([GH] + list(args), capture_output=True, text=True,
                       env=env, cwd=ROOT, timeout=600)
    if check and p.returncode != 0:
        print("[fail] gh %s ⇒ %s" % (" ".join(args), p.stderr.strip()[:500]))
        sys.exit(1)
    return p


def main():
    ver = sys.argv[1] if len(sys.argv) > 1 else "1.2.39"
    check_only = "--check-only" in sys.argv
    tag = "v%s" % ver
    fpk = os.path.join(ROOT, "fnhub_%s_all.fpk" % ver)

    # ---- 1. 查是否已存在 ----
    p = gh("release", "view", tag, "--repo", REPO, "--json",
           "id,tagName,url,assets,targetCommitish", check=False)
    if p.returncode == 0:
        d = json.loads(p.stdout)
        print("[skip] Release 已存在")
        print("     url   :", d.get("url"))
        print("     target:", d.get("targetCommitish"))
        for a in d.get("assets", []):
            print("     asset : %s  size=%s" % (a.get("name"), a.get("size")))
        if check_only:
            return
        if not os.path.isfile(fpk):
            print("[fail] 本地找不到 %s" % fpk)
            sys.exit(1)
        names = [a.get("name") for a in d.get("assets", [])]
        if os.path.basename(fpk) in names:
            print("[ok] asset 已存在，无需重新上传")
            return
        print("[todo] 需要补传 asset")
        gh("release", "upload", tag, fpk, "--repo", REPO, "--clobber")
        print("[ok] asset 已补传")
        return

    # ---- 2. 创建 ----
    if check_only:
        print("[info] Release 不存在：%s" % tag)
        return
    if not os.path.isfile(fpk):
        print("[fail] 本地找不到 %s" % fpk)
        sys.exit(1)

    with open(os.path.join(ROOT, "version.json"), encoding="utf-8") as f:
        vj = json.load(f)      # noqa: F841 —— 仅保留是为了以后回验 version.json 与 release 一致
    notes_file = "/tmp/fnhub_release_notes_%s.md" % ver
    with open(notes_file, "w", encoding="utf-8") as f:
        # ★★★ 严禁把 changelog 写进 Release 正文（老板 2026-12-15 定稿：
        #     「GitHub 发行版页面以后每个版本都不显示更新内容详情」）。
        #     ⚠️ 这个脚本**原来就是把 vj["changelog"] 写进去的** ⇒ 正是老板两次质问
        #        「为什么还有更新说明」的根源之一，已于 2026-12-16（v1.2.67）修掉。
        # ⚠️ 也**不能留空**：body 为空时 GitHub 会**自动回填该 tag 的 commit 信息**
        #    到页面顶部（v1.2.58 / 63 / 65 / 66 全部踩过）。
        # ⚠️ HTML 注释占位同样不行：会被当原文转义，页面上看得见 `&lt;!-- --&gt;`。
        # ⇒ 唯一有效：零宽空格 U+200B —— 页面那块彻底空白、肉眼无字符、不回填。
        #   细则见 RELEASE_RULES.md 第一节。
        f.write("\u200b")
    try:
        gh("release", "create", tag, "--repo", REPO,
           "--title", "v%s" % ver,
           "--notes-file", notes_file,
           "--target", "main",
           fpk)
    finally:
        try:
            os.unlink(notes_file)
        except Exception:
            pass

    # ---- 3. 回验 ----
    d = json.loads(gh("release", "view", tag, "--repo", REPO, "--json",
                      "id,tagName,url,assets,targetCommitish").stdout)
    print("\n[ok] Release 已创建")
    print("     url   :", d.get("url"))
    print("     target:", d.get("targetCommitish"))
    local_size = os.path.getsize(fpk)
    for a in d.get("assets", []):
        same = "✅" if a.get("size") == local_size else "⚠️"
        print("     asset : %s  size=%s %s" % (a.get("name"), a.get("size"), same))

    # ---- 4. 正文闸门：必须恰好是零宽空格（否则页面会显形）----
    body = gh("release", "view", tag, "--repo", REPO, "--json", "body").stdout
    body = (json.loads(body).get("body") or "")
    if body == "\u200b":
        print("     body  : U+200B（页面不显示任何说明）✅")
    else:
        print("     body  : %r ❌ 不是零宽空格 ⇒ 页面可能出现更新说明或 commit 回填！"
              % body[:60])
        print("             修法：gh release edit %s --notes $'\\u200b'" % tag)
        sys.exit(1)


if __name__ == "__main__":
    main()
