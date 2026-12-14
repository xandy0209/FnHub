#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.30 行为级探针：Docker 应用列表加载慢的修复（后端侧）。

老板反馈（2026-12-10）：
    「很多时候打开都加载不出来，需要刷新一下才行」

根因（已用 verify/_docker_backend_cost.py 量化）：
    /api/docker/apps 底层要跑 `docker ps` + **N 次串行 `docker inspect`** + 一次 psql
    ⇒ 实机 3~23 秒，逼近前端 25 秒超时线 ⇒ 卡片一直转圈到超时；
    「刷新一下就好」是因为第二次 Docker daemon 已热身。

修复（三件套之①）：
    A. `docker_desktop._inspect_many()` —— inspect 改**批量**（1 个子进程）
       + **分级降级**（批量失败/数量对不上 ⇒ 逐个补跑 ⇒ 永不丢容器）
    B. `fnhub_server` 加**短 TTL 缓存**（5 秒，只存采集结果 items/hidden）
       + publish / unpublish / refresh 三个写操作后清缓存

本探针覆盖：
  [A] 批量 inspect 优先（只跑 1 个子进程，不是 N 个）
  [B] 批量失败 ⇒ 降级逐个，结果仍完整（不丢容器）
  [C] 批量返回数量对不上 ⇒ 缺失的逐个补跑
  [D] 批量返回**顺序不保证** ⇒ 按 Name 建索引仍全部对上
  [E] 批量返回里**夹带别的容器** ⇒ 名字对不上必须丢弃
  [F] 批量返回非法 JSON ⇒ 降级逐个
  [G] 缓存 TTL 内第二次请求 ⇒ 不重跑 list_containers
  [H] 缓存过期后 ⇒ 重新采集
  [I] publish / unpublish / refresh 三个写操作 ⇒ 缓存被清
  [J] published / externalUrl **不缓存** ⇒ 每次实时算（规则：可配置项不做常量快照）

跑法：python3 verify/probe_docker_load_perf.py
"""
import base64
import json
import os
import shutil
import stat
import sys
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  -> " + str(extra)[:500]))


def _safe_rmtree(path):
    try:
        shutil.rmtree(path, ignore_errors=True)
    except BaseException:
        pass


# ---------------------------------------------------------------------------
# mock docker CLI：可配置批量行为，并把每次调用记到日志文件里
# ---------------------------------------------------------------------------
CALL_LOG = {"path": ""}


def build_mock(bin_dir, names, batch_mode="ok", batch_payload=None):
    """生成 mock docker CLI。

    batch_mode:
      ok        批量返回全部（顺序打乱）
      fail      批量直接报错（rc=1）
      partial   批量只返回一部分（数量对不上）
      alien     批量里夹带别的容器（Name 对不上）
      badjson   批量返回非法 JSON
      empty     批量返回空数组
    """
    os.makedirs(bin_dir, exist_ok=True)
    entries = {}
    for nm in names:
        entries[nm] = (
            '{"Id":"id-%s","Name":"/%s",'
            '"HostConfig":{"NetworkMode":"bridge","PortBindings":{}},'
            '"Config":{"Cmd":["x"],"Labels":{}},'
            '"NetworkSettings":{"Ports":{"80/tcp":[{"HostIp":"0.0.0.0",'
            '"HostPort":"8080"}]}}}' % (nm, nm))
    b64 = {nm: base64.b64encode(e.encode()).decode()
           for nm, e in entries.items()}

    def emit(nm):
        return '$(echo ' + b64[nm] + ' | base64 -d)'

    case_lines = []
    for nm in names:
        case_lines.append(
            '        ' + nm + ') out="${out}${out:+,}' + emit(nm) + '" ;;')

    # 批量分支的行为
    # ⚠️ 拼接 JSON 里的双引号会被 shell 吃掉 ⇒ 每条 entry 用 base64 存，
    #    运行时 base64 -d 还原；**一条一行**赋值，避免多层引号嵌套出错。
    if batch_mode == "ok":
        # 顺序**故意打乱** ⇒ 验证「不保证顺序」时是否仍能全对上
        bulk_names = list(names)[::-1]
    elif batch_mode == "partial":
        bulk_names = list(names)[:max(1, len(names) - 1)]
    elif batch_mode == "alien":
        alien = ('{"Id":"alien","Name":"/not-a-real-container",'
                 '"HostConfig":{"NetworkMode":"bridge","PortBindings":{}},'
                 '"Config":{"Cmd":["x"],"Labels":{}},'
                 '"NetworkSettings":{"Ports":{}}}')
        bulk_names = ["__alien__"]
        b64["__alien__"] = base64.b64encode(alien.encode()).decode()
    elif batch_mode == "badjson":
        bulk_names = ["__badjson__"]
        b64["__badjson__"] = base64.b64encode(b"not-json-at-all").decode()
    elif batch_mode == "empty":
        bulk_names = []
    else:  # fail
        bulk_names = None

    body = [
        '#!/bin/bash',
        '# 记录每次调用：模式 + 参数个数 + 参数列表',
        'LOG="' + CALL_LOG["path"] + '"',
        'echo "$1|$#" >> "$LOG"',
        'case "$1" in',
        '  ps)',
        '    for n in ' + " ".join(names) + '; do',
        '      echo \'{"ID":"id-","Names":"/$n","Image":"img:latest",'
        '"State":"running","Status":"Up 1 hour","Ports":""}\'',
        '    done',
        '    ;;',
        '  inspect)',
    ]
    if bulk_names is None:
        body += [
            '    shift',
            '    if [ "$#" -gt 1 ]; then',
            '      echo "Error: batch inspect not supported" >&2',
            '      exit 1',
            '    fi',
        ]
    else:
        body += [
            '    shift',
            '    if [ "$#" -gt 1 ]; then',
            '      out=""',
        ]
        for i, nm in enumerate(bulk_names):
            # ⚠️ 逗号必须跟在**内容后面**：${out:+,} 是「out 非空则替换成 ,」，
            #    放在内容前面时它在 out 已非空（上一轮已赋值）的情况下先展开
            #    ⇒ 输出变成 "[,{...}]" ⇒ JSON 非法 ⇒ 误判为批量失败。
            if i == 0:
                body.append('      out="$(echo ' + b64[nm] + ' | base64 -d)"')
            else:
                body.append('      out="${out},$(echo ' + b64[nm] +
                            ' | base64 -d)"')
        body += [
            '      printf "[%s]\\n" "$out"',
            '      exit 0',
            '    fi',
        ]
    body += [
        '    out=""',
        '    case "$1" in',
    ]
    body += case_lines
    body += [
        '      *) echo "Error: No such object: $1" >&2; exit 1 ;;',
        '    esac',
        '    printf "[%s]\\n" "$out"',
        '    ;;',
        'esac',
        '',
    ]
    p = os.path.join(bin_dir, "docker")
    with open(p, "w") as f:
        f.write("\n".join(body))
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return p


def read_calls():
    try:
        with open(CALL_LOG["path"]) as f:
            return [ln.strip() for ln in f if ln.strip()]
    except Exception:
        return []


def count_inspect_calls(calls):
    return len([c for c in calls if c.startswith("inspect|")])


def count_batch_calls(calls):
    """批量调用 = inspect 且参数个数 > 1。"""
    n = 0
    for c in calls:
        if not c.startswith("inspect|"):
            continue
        parts = c.split("|")
        try:
            argc = int(parts[1]) - 1
        except Exception:
            argc = 0
        if argc > 1:
            n += 1
    return n


def count_single_calls(calls):
    n = 0
    for c in calls:
        if not c.startswith("inspect|"):
            continue
        parts = c.split("|")
        try:
            argc = int(parts[1]) - 1
        except Exception:
            argc = 0
        if argc == 1:
            n += 1
    return n


# ---------------------------------------------------------------------------
def run_case(title, names, batch_mode, expect_bulk=True, expect_single=0):
    print("\n--- %s ---" % title)
    here = os.path.dirname(os.path.abspath(__file__))
    bin_dir = os.path.join(here, "fixtures", "dockermock", "_perf", "bin")
    if os.path.isdir(bin_dir):
        _safe_rmtree(bin_dir)
    CALL_LOG["path"] = os.path.join(here, "fixtures", "dockermock",
                                   "_perf", "calls.log")
    os.makedirs(os.path.dirname(CALL_LOG["path"]), exist_ok=True)
    if os.path.exists(CALL_LOG["path"]):
        os.remove(CALL_LOG["path"])
    build_mock(bin_dir, names, batch_mode=batch_mode)

    import docker_desktop as dd
    cli = os.path.join(bin_dir, "docker")

    # 直接调 _inspect_many（绕开 list_containers 的 ps 解析）
    res = dd._inspect_many(cli, names, timeout=20)
    calls = read_calls()
    bulk = count_batch_calls(calls)
    single = count_single_calls(calls)
    print("       返回 %d 个 / 请求 %d 个；批量调用 %d 次，逐个 %d 次"
          % (len(res), len(names), bulk, single))
    return res, bulk, single


def main():
    print("=== v1.2.30 行为级探针：Docker 列表加载慢修复（后端） ===\n")
    names = ["alpha", "beta", "gamma", "delta"]

    # ---------- [A] 批量优先 ----------
    res, bulk, single = run_case("[A] 批量 inspect 优先（4 个容器只跑 1 个子进程）",
                                 names, "ok")
    check("A1 返回全部 4 个容器", len(res) == 4, sorted(res.keys()))
    check("A2 批量调用恰好 1 次", bulk == 1, "bulk=%d" % bulk)
    check("A3 逐个调用 0 次（不是 O(N)）", single == 0, "single=%d" % single)
    check("A4 每个容器都能按 Name 索引到（顺序打乱也不影响）",
          all(n in res for n in names), sorted(res.keys()))
    check("A5 数据内容正确（端口被读出）",
          res.get("alpha", {}).get("NetworkSettings", {})
          .get("Ports", {}).get("80/tcp", [{}])[0].get("HostPort") == "8080",
          res.get("alpha"))

    # ---------- [B] 批量失败 ⇒ 降级逐个 ----------
    res, bulk, single = run_case("[B] 批量失败 ⇒ 降级逐个，结果不丢容器",
                                 names, "fail")
    check("B1 降级后仍返回全部 4 个容器", len(res) == 4, sorted(res.keys()))
    check("B2 批量调用 1 次（试过）", bulk == 1, "bulk=%d" % bulk)
    check("B3 逐个补跑 4 次", single == 4, "single=%d" % single)

    # ---------- [C] 批量数量对不上 ⇒ 缺失的逐个补跑 ----------
    res, bulk, single = run_case("[C] 批量只返回 3/4 ⇒ 缺失的逐个补跑",
                                 names, "partial")
    check("C1 最终返回全部 4 个容器（不丢）", len(res) == 4, sorted(res.keys()))
    check("C2 只补跑缺失的那 1 个", single == 1, "single=%d" % single)

    # ---------- [D] 批量夹带别的容器 ----------
    res, bulk, single = run_case("[D] 批量返回里夹带别的容器 ⇒ 名字对不上必须丢弃",
                                 names, "alien")
    check("D1 外来容器不进入结果", "not-a-real-container" not in res,
          sorted(res.keys()))
    check("D2 真实容器仍全部补齐（逐个降级兜底）", len(res) == 4,
          sorted(res.keys()))

    # ---------- [E] 批量非法 JSON ⇒ 降级逐个 ----------
    res, bulk, single = run_case("[E] 批量返回非法 JSON ⇒ 降级逐个",
                                 names, "badjson")
    check("E1 降级后仍返回全部 4 个容器", len(res) == 4, sorted(res.keys()))
    check("E2 逐个补跑 4 次", single == 4, "single=%d" % single)

    # ---------- [F] 空名字 / 空列表 ----------
    import docker_desktop as dd
    r = dd._inspect_many("docker", [], timeout=5)
    check("F1 空列表返回空字典（不调用子进程）", r == {}, r)
    r = dd._inspect_many("docker", [None, "", None], timeout=5)
    check("F2 空名字被过滤", r == {}, r)

    # =======================================================================
    # 缓存相关：直接打 fnhub_server 的函数
    # =======================================================================
    print("\n=== 缓存段：短 TTL + 写操作清缓存 ===")
    os.environ.setdefault("FNHUB_UI_DIR", UI)
    import fnhub_server as fs

    # 用假的 list_containers 计数
    calls = {"n": 0}

    def fake_list(include_stopped=True):
        calls["n"] += 1
        return ([{"name": "alpha", "state": "running"}], None, [])

    orig_list = fs._dd.list_containers
    orig_pub = fs._dd_published_map
    fs._dd.list_containers = fake_list
    fs._dd_published_map = lambda: {}

    class FakeHandler(object):
        """只提供 _send_json 的假 handler。"""
        def __init__(self):
            self.out = None

        def _send_json(self, code, payload):
            self.out = (code, payload)

    def call_apps():
        h = FakeHandler()
        fs.Handler._handle_docker_apps(h)
        return h.out

    try:
        # ---------- [G] TTL 内第二次不重跑 ----------
        fs._docker_apps_cache_clear()
        calls["n"] = 0
        code, payload = call_apps()
        check("G1 首次请求成功", code == 200 and payload.get("success") is True,
              (code, payload))
        check("G2 首次请求跑了一次 list_containers", calls["n"] == 1,
              "n=%d" % calls["n"])
        code2, payload2 = call_apps()
        check("G3 TTL 内第二次请求**不重跑** list_containers", calls["n"] == 1,
              "n=%d" % calls["n"])
        check("G4 两次返回内容一致", payload.get("count") == payload2.get("count"),
              (payload.get("count"), payload2.get("count")))

        # ---------- [H] 过期后重新采集 ----------
        calls["n"] = 0
        old_ttl = fs.DOCKER_APPS_CACHE_TTL
        fs.DOCKER_APPS_CACHE_TTL = 0.01
        time.sleep(0.05)
        code3, payload3 = call_apps()
        check("H1 缓存过期后重新采集", calls["n"] == 1, "n=%d" % calls["n"])
        fs.DOCKER_APPS_CACHE_TTL = old_ttl

        # ---------- [J] published / externalUrl 不进缓存 ----------
        # ⚠️ published_map 的 key 是**壳包名**（fnhub-dk-<容器名>），
        #    不是容器名 —— 之前这里写成容器名，导致 published 永远 False。
        fs._docker_apps_cache_clear()
        calls["n"] = 0
        pub_state = {"on": False}
        pkg_key = "fnhub-dk-alpha"
        fs._dd_published_map = lambda: ({pkg_key: True} if pub_state["on"]
                                         else {})
        fs._dd.installed_shell_external_url = lambda pkg: "https://ext/%s" % pkg
        code4, p4 = call_apps()
        it4 = p4["items"][0]
        check("J1 首次：未发布", it4.get("published") is False, it4)
        check("J2 首次：无外网 URL", it4.get("externalUrl") == "", it4)
        pub_state["on"] = True
        code5, p5 = call_apps()   # 命中缓存（不重跑 list_containers）
        it5 = p5["items"][0]
        check("J3 命中缓存但 published 实时更新为 True",
              it5.get("published") is True, it5)
        check("J4 命中缓存但 externalUrl 实时算出",
              it5.get("externalUrl") == "https://ext/%s" % pkg_key, it5)
        check("J5 命中缓存时 list_containers 未重跑", calls["n"] == 1,
              "n=%d" % calls["n"])

        # ---------- [I] 三处写操作清缓存 ----------
        for fname, label in (("_handle_docker_publish", "publish"),
                             ("_handle_docker_unpublish", "unpublish"),
                             ("_handle_docker_refresh", "refresh")):
            fn = getattr(fs.Handler, fname)
            fs._docker_apps_cache_set([{"name": "alpha"}], [])
            check("I0 %s 前缓存非空" % label,
                  fs._docker_apps_cache_get() is not None)
            h = FakeHandler()
            try:
                # 造一个能走到「清缓存」那一行的假环境
                if fname == "_handle_docker_publish":
                    h._read_json_body = lambda: {"container": "alpha"}
                    fs._dd.publish_to_desktop = lambda *a, **k: {
                        "success": True}
                elif fname == "_handle_docker_unpublish":
                    h._read_json_body = lambda: {"pkgName": "fnhub-dk-alpha"}
                    fs._dd.uninstall_app = lambda *a, **k: (True, "ok")
                else:
                    h._read_json_body = lambda: {}
                    fs._dd.refresh_published_shells = lambda *a, **k: {
                        "updated": [], "failed": [], "skipped": [], "items": []}
                fn(h)
            except Exception as e:
                check("I1 %s 调用未抛异常" % label, False, e)
                continue
            check("I1 %s 之后缓存被清空" % label,
                  fs._docker_apps_cache_get() is None,
                  fs._docker_apps_cache_get())
    finally:
        fs._dd.list_containers = orig_list
        fs._dd_published_map = orig_pub
        try:
            fs._docker_apps_cache_clear()
        except BaseException:
            pass

    # ---------- 清理临时目录 ----------
    _safe_rmtree(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "fixtures", "dockermock", "_perf"))

    print("\n=== 结果 ===")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    for f in FAIL:
        print("  FAILED: %s" % f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
