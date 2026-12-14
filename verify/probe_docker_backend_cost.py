#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.30 正式探针：/api/docker/apps 的**耗时构成**与批量 inspect 收益。

老板反馈（2026-12-10）：
    「很多时候打开都加载不出来，需要刷新一下才行」

根因：/api/docker/apps 底层要跑 `docker ps` + **N 次串行 `docker inspect`** + 一次 psql
    ⇒ 实机 3~23 秒，逼近前端 25 秒超时线 ⇒ 卡片一直转圈；
    「刷新一下就好」是因为第二次 Docker daemon 已热身（CLI 连接 + 元数据缓存）。

修复：`docker_desktop._inspect_many()` —— inspect 改**批量**（1 个子进程）。

本探针用 mock docker CLI 模拟实机规模，量出：
  ① 四种典型场景的总耗时（理想 / 实机常见 / daemon 慢 / daemon 卡住）
  ② **同条件 A/B 对比**：批量 vs 逐个串行 ⇒ 批量必须显著快
     （⚠️ 不能用绝对阈值：有 ~0.6s 固定开销与容器数无关）

跑法：python3 verify/probe_docker_backend_cost.py
"""
import base64
import os
import shutil
import stat
import sys
import time

ROOT = "/Volumes/SSD-Data/trae/FnOsApp"
UI = os.path.join(ROOT, "app", "ui")
sys.path.insert(0, UI)

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 19966

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name +
          ("" if cond else "  -> " + str(extra)[:400]))


def _safe_rmtree(path):
    try:
        shutil.rmtree(path, ignore_errors=True)
    except BaseException:
        pass


# ---------------------------------------------------------------------------
# mock docker CLI
#   · DOCKERMOCK_NO_BATCH=1 ⇒ 多参数 inspect 直接报错
#     ⇒ _inspect_many 自动降级到逐个 ⇒ 复现 v1.2.30 之前的实现
# ---------------------------------------------------------------------------
def build_mock(bin_dir, n_containers, ps_delay, inspect_delay, batch=True):
    """生成 mock docker CLI。

    ⚠️ **批量 vs 逐个由参数决定**（不用环境变量）—— 因为 mock 是被
       `subprocess` spawn 的独立进程，环境变量也传得过去，但用
       「独立 bin 目录 + 独立 PATH」更简单、也更不容易踩
       「服务端进程环境快照」的坑。
    """
    os.makedirs(bin_dir, exist_ok=True)
    names = ["app%d" % i for i in range(n_containers)]
    ps_lines = []
    for i, nm in enumerate(names):
        ps_lines.append(
            '{"ID":"id%s","Names":"/%s","Image":"img:latest","State":"running",'
            '"Status":"Up 1 hour","Ports":"0.0.0.0:800%d->800%d/tcp"}'
            % (nm, nm, i % 10, i % 10))
    # ★ mock 必须支持**批量** inspect（真 docker 的行为）：
    #   `docker inspect a b c` → 返回一个 JSON 数组，元素顺序不保证。
    #   否则只会匹配第一个名字，测不出批量优化效果。
    #
    # ⚠️ JSON 里有大量双引号 —— 直接拼进 shell 会被吃掉。
    #   正解：每条 entry 用 **base64** 存，运行时 base64 -d 还原。
    # ⚠️ 逗号必须跟在内容**后面**：${out:+,} 放前面时会在 out 已非空时
    #   先展开 ⇒ 输出成 "[,{...}]" ⇒ JSON 非法（踩过这个坑）。
    entries = []
    for i, nm in enumerate(names):
        entries.append(
            '{"Id":"id%s","Name":"/%s","HostConfig":'
            '{"NetworkMode":"bridge","PortBindings":{}},'
            '"Config":{"Cmd":["x"],"Labels":{}},'
            '"NetworkSettings":{"Ports":{"800%d/tcp":[{"HostIp":"0.0.0.0",'
            '"HostPort":"800%d"}]}}}' % (nm, nm, i % 10, i % 10))
    b64_map = {}
    for nm, e in zip(names, entries):
        b64_map[nm] = base64.b64encode(e.encode()).decode()

    body = [
        '#!/bin/bash',
        'case "$1" in',
        '  ps)',
        '    sleep ' + str(ps_delay),
    ]
    for l in ps_lines:
        body.append("    echo '" + l + "'")
    body += [
        '    ;;',
        '  inspect)',
        '    sleep ' + str(inspect_delay),
        '    shift',
        '    if [ "$#" -gt 1 ]; then',
    ]
    if not batch:
        # 模拟 v1.2.30 之前的实现：批量 inspect 直接报错
        # ⇒ _inspect_many 自动降级到逐个
        body += [
            '      echo "Error: batch inspect not supported" >&2',
            '      exit 1',
        ]
    else:
        body += [
            '      out=""',
        ]
        for i, nm in enumerate(names):
            if i == 0:
                body.append('      out="$(echo ' + b64_map[nm] + ' | base64 -d)"')
            else:
                body.append('      out="${out},$(echo ' + b64_map[nm] +
                            ' | base64 -d)"')
        body += [
            '      printf "[%s]\\n" "$out"',
            '      exit 0',
        ]
    body += [
        '    fi',
        '    out=""',
        '    case "$1" in',
    ]
    for nm in names:
        body.append(
            '        ' + nm + ') out="$(echo ' + b64_map[nm] + ' | base64 -d)" ;;')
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


def measure(n, ps_d, ins_d, batch=True, port=PORT):
    """量一次 `list_containers()` 的耗时（秒）。

    ⚠️ **直接同进程调用**，不绕 HTTP。
       原因：服务端进程 spawn docker CLI 子进程时，子进程继承的是
       **服务端进程**的环境快照 ⇒ 在服务端起来之后再改 `os.environ`
       对它无效（踩过这个坑：A/B 两侧环境一模一样 ⇒ 比值失真 ⇒
       探针抓不住回归）。
       同进程调用就没有这层隔阂，量到的正是核心函数的真实耗时。

    ⚠️ 每次用**独立**的 bin 目录 + 独立 PATH ⇒ 批量 / 逐个两条路径
       环境互不干扰。
    """
    bin_dir = os.path.join(HERE, "fixtures", "dockermock", "_cost",
                           "bin_%s" % ("bulk" if batch else "serial"))
    if os.path.isdir(bin_dir):
        _safe_rmtree(bin_dir)
    build_mock(bin_dir, n, ps_d, ins_d, batch=batch)
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = bin_dir + os.pathsep + old_path
    try:
        import fnhub_server as fs
        t0 = time.time()
        items, err, hidden = fs._dd.list_containers(include_stopped=True)
        dt = time.time() - t0
        sys.stderr.write("    [耗时] %.2fs  items=%d err=%s\n"
                         % (dt, len(items), err))
        sys.stderr.flush()
        return dt
    except Exception as e:
        print("       调用失败: %s" % e)
        return None
    finally:
        os.environ["PATH"] = old_path


def main():
    print("=== 后端 /api/docker/apps 耗时构成（v1.2.30 批量 inspect） ===")
    print("（前端超时 = 25 秒；后端 _run 各自 timeout 25s/20s，psql 30s）\n")

    os.environ["FNHUB_PORT"] = str(PORT)
    os.environ["FNHUB_UI_DIR"] = UI
    os.environ["FNHUB_BIND"] = "127.0.0.1"
    import fnhub_server as fs
    # 用假的 published_map，避免 psql 依赖
    fs._dd_published_map = lambda: {}

    cases = [
        ("理想（ps 0.1s / 5 容器 inspect 0.05s）", 5, 0.1, 0.05),
        ("实机常见（ps 0.5s / 8 容器 inspect 0.3s）", 8, 0.5, 0.3),
        ("Docker daemon 慢（ps 3s / 8 容器 inspect 0.3s）", 8, 3.0, 0.3),
        ("Docker 卡住（ps 20s / 8 容器 inspect 0.3s）", 8, 20.0, 0.3),
    ]
    results = []
    for label, n, ps_d, ins_d in cases:
        dt = measure(n, ps_d, ins_d, batch=True)
        if dt is None:
            print("  %-44s 失败" % label)
            results.append((label, n, ps_d, ins_d, None))
            continue
        flag = "⚠️ 超过前端 25s 超时" if dt > 25 else "OK"
        print("  %-44s 总耗时 %6.2fs   %s" % (label, dt, flag))
        results.append((label, n, ps_d, ins_d, dt))

    # -------------------------------------------------------------------
    # 断言 1：批量 inspect 必须真的生效
    #
    # ⚠️ 判据不能用「绝对耗时 < 某常数」—— 实测有 ~0.6s 的**固定开销**
    #    （bash 启动 + psql 查「已发布」列表 + HTTP 往返），与容器数无关。
    # ⇒ 正确判据 = **同条件 A/B 对比**：
    #    同一个 mock（同样 ps 延迟、同样容器数、同样 inspect 延迟），
    #    分别跑「批量 inspect」与「逐个串行 inspect」两条路径，比耗时比。
    # -------------------------------------------------------------------
    print("\n=== 断言：批量 inspect 生效（同条件 A/B 对比）===")
    ab_cases = [
        ("理想（ps 0.1s / 5 容器 inspect 0.05s）", 5, 0.1, 0.05),
        ("实机常见（ps 0.5s / 8 容器 inspect 0.3s）", 8, 0.5, 0.3),
    ]
    for label, n, ps_d, ins_d in ab_cases:
        dt_bulk = measure(n, ps_d, ins_d, batch=True)
        dt_serial = measure(n, ps_d, ins_d, batch=False)
        if dt_bulk is None or dt_serial is None:
            check("A/B 对比可测：%s" % label, False, (dt_bulk, dt_serial))
            continue
        ratio = dt_serial / dt_bulk if dt_bulk > 0 else 99
        print("       批量 %.2fs  vs  逐个 %.2fs  ⇒ 快 %.1f 倍"
              % (dt_bulk, dt_serial, ratio))
        check("批量明显快于逐个：%s（≥1.8 倍）" % label, ratio >= 1.8,
              "实测 %.2f 倍（批量 %.2fs / 逐个 %.2fs）"
              % (ratio, dt_bulk, dt_serial))

    # -------------------------------------------------------------------
    # 断言 2：不得超前端 25 秒超时线
    # -------------------------------------------------------------------
    for label, n, ps_d, ins_d, dt in results:
        if dt is None:
            continue
        if ps_d >= 20:
            continue   # ps 本身就要 20 秒，那是 daemon 卡住，不是我们的锅
        check("未超前端 25s 超时线：%s" % label, dt < 25, "%.2fs" % dt)

    # -------------------------------------------------------------------
    # 断言 3：实机常见场景必须明显快于老实现（3.51s）
    # -------------------------------------------------------------------
    common = [r for r in results if "实机常见" in r[0]]
    if common and common[0][4] is not None:
        check("实机常见场景总耗时 < 3s（老实现是 3.51s）",
              common[0][4] < 3.0, "实测 %.2fs" % common[0][4])

    _safe_rmtree(os.path.join(HERE, "fixtures", "dockermock", "_cost"))

    print("\n=== 结果 ===")
    print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
    for f in FAIL:
        print("  FAILED: %s" % f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
