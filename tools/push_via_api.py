#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 GitHub Git Data API 发布本地提交（绕过被代理拦截的 git smart-HTTP 通道）。

背景
----
本机代理（127.0.0.1:50033）**只放行 api.github.com / uploads.github.com**，
CONNECT 到 github.com:443 会返回 502 ⇒ `git push` 走不通
（`git ls-remote` 反而能通，因为代理对 User-Agent: git/* 白名单放行 GET，
但 POST `git-receive-pack` 被掐断 ⇒ 报 "Empty reply from server"）。

判断通道
--------
    P=$https_proxy
    curl -x $P -s -o /dev/null -w 'api=%{http_code}\\n' --max-time 12 https://api.github.com
    curl -x $P -s -o /dev/null -w 'gh=%{http_code}\\n'  --max-time 12 https://github.com
    · api=200 且 gh=000/502 ⇒ 用本脚本
    · api 也不通 ⇒ 等网络恢复

前置
----
· token 具备写权限（`permissions.push == true`）。
· **传输层用 `gh api` 代理**（不是 python urllib）——
  python urllib 直连 api.github.com 会 403（代理要求特定 UA/认证路径）；
  gh 已处理好代理 + keyring 认证 + UA。

流程
----
blob（并发上传）→ tree（自底向上、完整重建）→ commit（带父链）→ ref（force）

要点
----
1. **tree 必须完整重建**（不能只传变更文件），否则远程缺文件。
   本脚本用 `git ls-tree` 读本地每个 tree 的完整条目，逐层组装 ⇒
   远程 tree 与本地 tree 字节一致（内容寻址）。
2. **blob 并发上传**：288 个 blob 串行调用会超时 ⇒ 线程池 8 并发。
3. **commit SHA 与本地不一致是正常的**：GitHub API 规范化时会剥掉
   message 的**尾随换行**，而 `git commit -m` 生成的 message 带尾 `\n`
   ⇒ 同样内容建出来的 SHA 必然不同。**内容一致即可**，不必强行对齐 SHA。
4. `PATCH refs` 必须带 `"force": true`，否则非快进更新被拒（422）。
5. `PATCH ref` **不会触发 GitHub Actions**（没有 push 事件）。

用法
----
    printf '%s' "$PAT" > /tmp/.ghtok && chmod 600 /tmp/.ghtok
    # 或： gh auth token > /tmp/.ghtok
    export PATH="/Users/xandy0416/bin:$PATH"     # gh 不在 PATH（在 ~/bin）
    python3 tools/push_via_api.py --repo xandy0209/FnHub --branch main
    python3 tools/push_via_api.py --repo xandy0209/FnHub --branch main --dry-run
    rm -f /tmp/.ghtok
"""
import argparse
import base64
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

TOKEN_FILE = "/tmp/.ghtok"
API_TMPL = "https://api.github.com/repos/%s"


def sh(args, binary=False):
    p = subprocess.run(args, capture_output=True)
    if p.returncode != 0:
        raise SystemExit("命令失败: %s\n%s"
                         % (" ".join(args),
                            p.stderr.decode("utf-8", "replace")[:600]))
    return p.stdout if binary else p.stdout.decode("utf-8", "replace")


class GitHub:
    def __init__(self, repo, token):
        self.api = API_TMPL % repo
        self.token = token

    def call(self, method, path, payload=None):
        url = path if path.startswith("http") else self.api + path
        args = ["gh", "api", "-X", method, url]
        if method != "GET":
            args += ["-H", "Content-Type: application/json"]
        data = None
        if payload is not None:
            args += ["--input", "-"]
            data = json.dumps(payload).encode("utf-8")
        p = subprocess.run(args, input=data, capture_output=True)
        if p.returncode != 0:
            raise SystemExit("gh api %s %s 失败:\n%s"
                             % (method, path,
                                p.stderr.decode("utf-8", "replace")[:800]))
        body = p.stdout.decode("utf-8", "replace")
        return json.loads(body) if body.strip() else {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="xandy0209/FnHub")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--base", default="origin/main",
                    help="已推送的基线（默认 origin/main）")
    ap.add_argument("--token-file", default=TOKEN_FILE)
    ap.add_argument("--dry-run", action="store_true",
                    help="只创建 commit，不移动 ref")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    if not os.path.exists(args.token_file):
        raise SystemExit("找不到 token 文件 %s\n"
                         "  gh auth token > %s" % (args.token_file, args.token_file))
    token = open(args.token_file, encoding="utf-8").read().strip()
    gh = GitHub(args.repo, token)

    # 1. 待发布提交（旧 → 新）
    fmt = "%H%x09%T%x09%an%x09%ae%x09%aI%x09%cn%x09%ce%x09%cI%x09%s"
    raw = sh(["git", "log", "--reverse", "--format=" + fmt,
              "%s..%s" % (args.base, args.branch)])
    rows = [l.split("\t") for l in raw.splitlines() if l.strip()]
    if not rows:
        raise SystemExit("没有待发布的提交（%s..%s 为空）" % (args.base, args.branch))
    print("待发布提交 %d 条" % len(rows))

    # 2. 远程 head
    remote_head = gh.call("GET", "/git/ref/heads/%s" % args.branch)["object"]["sha"]
    print("远程 head: %s" % remote_head)

    # 3. 收集所有 blob（递归展开所有 tree）
    all_blobs = {}

    def walk(tree_sha):
        for line in sh(["git", "ls-tree", tree_sha]).splitlines():
            if not line.strip():
                continue
            meta, path = line.split("\t", 1)
            mode, otype, sha = meta.split(" ", 2)
            if otype == "tree":
                walk(sha)
            elif otype == "blob":
                all_blobs[sha] = path

    for r in rows:
        walk(r[1])
    print("涉及 blob %d 个" % len(all_blobs))

    # 4. 并发上传 blob
    done = {"n": 0}

    def upload(item):
        sha, path = item
        content = sh(["git", "cat-file", "blob", sha], binary=True)
        r = gh.call("POST", "/git/blobs", {
            "content": base64.b64encode(content).decode("ascii"),
            "encoding": "base64",
        })
        if r["sha"] != sha:
            raise SystemExit("blob sha 不一致 local=%s remote=%s (%s)"
                             % (sha, r["sha"], path))
        done["n"] += 1
        if done["n"] % 50 == 0:
            print("   blob %d/%d" % (done["n"], len(all_blobs)), flush=True)

    print("上传 blob ...", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        list(ex.map(upload, sorted(all_blobs.items())))
    print("blob 上传完成: %d" % done["n"])

    # 5. 逐层重建 tree（完整树，不带 base_tree）
    tree_cache = {}

    def resolve_tree(tree_sha):
        if tree_sha in tree_cache:
            return tree_cache[tree_sha]
        entries = []
        for line in sh(["git", "ls-tree", tree_sha]).splitlines():
            if not line.strip():
                continue
            meta, path = line.split("\t", 1)
            mode, otype, sha = meta.split(" ", 2)
            if otype == "tree":
                entries.append({"path": path, "mode": mode, "type": "tree",
                                "sha": resolve_tree(sha)})
            else:
                entries.append({"path": path, "mode": mode, "type": "blob",
                                "sha": sha})
        r = gh.call("POST", "/git/trees", {"tree": entries})
        if r["sha"] != tree_sha:
            print("  ⚠️ tree sha 不一致 local=%s remote=%s" % (tree_sha, r["sha"]))
        tree_cache[tree_sha] = r["sha"]
        return r["sha"]

    # 6. 逐条创建 commit
    parent = remote_head
    created = []
    for r in rows:
        (sha, tree, an, ae, ad, cn, ce, cd, subject) = r[:9]
        rtree = resolve_tree(tree)
        c = gh.call("POST", "/git/commits", {
            "message": subject,
            "tree": rtree,
            "parents": [parent],
            "author": {"name": an, "email": ae, "date": ad},
            "committer": {"name": cn, "email": ce, "date": cd},
        })
        created.append({"local": sha, "remote": c["sha"], "subject": subject})
        parent = c["sha"]
        print("  %s -> %s  %s" % (sha[:8], c["sha"][:8], subject[:60]))

    # 7. 移动 ref
    if args.dry_run:
        print("\n[dry-run] 未移动 ref（--dry-run）")
    else:
        gh.call("PATCH", "/git/refs/heads/%s" % args.branch,
                {"sha": parent, "force": True})
        print("\n已移动 %s -> %s" % (args.branch, parent))

    print(json.dumps({"local_head": rows[-1][0], "remote_head": parent,
                       "dry_run": args.dry_run,
                       "created": created}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
