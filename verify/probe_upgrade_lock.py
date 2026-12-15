#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：升级后自动下发的「去重 / 互斥 / 陈旧标记」三处刚性修复（v1.2.64）。

★★★ 为什么要有这个探针
--------------------------------------------------------------------------
老板 2026-12-15 反馈：「当软件更新后其中个性化配置下发很慢，并不是安装完成后
立马就下发了」。核实后定位到三条根因，本探针逐条断言修复真的**生效在行为上**：

  ① 双派发 —— upgrade_callback 经 install_callback 调了一次 post_upgrade.sh，
     自己又调了一次 ⇒ 两个后台体并行写 /usr/trim/www/，各触发一次 nginx 重建，
     互相用自己那一刻的 www.zip 覆盖整个 www/ ⇒ 时长翻倍 + 最终状态不确定。
     ⇒ 修复：post_upgrade.sh 加时间戳派发锁（TTL 300s，后台体 trap EXIT 释放）。

  ② apply 无互斥 —— 自动下发与手动「应用到系统」可同时跑。
     ⇒ 修复：apply_to_system 入口加 flock（等锁上限 150s，拿不到也照常执行）。

  ③ pending 标记永久残留 —— restore_deferred.sh 没有 trap，被 kill 或撞上
     `set -u` 就清不掉 restore_pending ⇒ 之后每次升级死等满 40 秒。
     ⇒ 修复：补 trap（EXIT/INT/TERM/HUP）+ 标记写 epoch + 读取方按 TTL 判陈旧。

★ 探针纪律（老板反复强调的）
  · 断言必须查**行为**，不是查代码长相；
  · **绝不能复制一份实现来测副本** —— 那测的是我抄的这段，跟真实代码无关。
    本探针一律**从真实源码里抽取函数/片段**再跑（见 extract_bash_func /
    extract_marked_block），源码改了探针跟着变。
  · 每条判据都配**变异测试**：改坏真实源码后，同一个判据必须判红。
    只断言「我的字符串替换生效了」是自证式断言，恒绿，已踩过 4 次。

【覆盖范围】
  A 段  lock_age() 行为：无锁 / 新鲜 / 过期 / 空文件 / 乱码 / 时钟回拨
  B 段  ★ 派发去重端到端：真跑两次 post_upgrade.sh，第二次必须跳过
  C 段  pending_is_live() 行为：新格式新鲜/陈旧、旧格式新鲜/陈旧、空、乱码
  D 段  ★ restore_deferred 的 trap：正常退出与 SIGTERM 都必须清掉 pending
  E 段  ★ apply 的 flock 片段：两个并发进程必须串行进入临界区
  F 段  变异测试（证明 A~E 的判据不是怎么改都绿）

【失败含义】
  · B 红 ⇒ 双派发没修掉，升级后仍会两条流水线互相擦写
  · D 红 ⇒ 标记会残留，用户下次升级又白等 40 秒
  · E 红 ⇒ apply 仍可并发写 www/，nginx 重建互相覆盖
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CMD = os.path.join(ROOT, "cmd")
UI = os.path.join(ROOT, "app", "ui")

PASS = 0
FAIL = 0


def ck(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ [%s]" % name)
    else:
        FAIL += 1
        print("  ✗ [%s]  %s" % (name, detail))


def section(t):
    print("\n=== %s ===" % t)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------------------
# 从真实 bash 源码里抽取 `name() { ... }` 整段（花括号配平）
# ---------------------------------------------------------------------------
# ★ 为什么不复制一份写死在探针里：
#   写死一份等于测「我抄的这段」，跟产线代码是否真改了毫无关系。
#   抽取的话，产线把函数删了/改名了/改逻辑了，探针立刻抽不到或行为变。
def extract_bash_func(src, name):
    m = re.search(r"^%s\(\)\s*\{\s*$" % re.escape(name), src, re.M)
    if not m:
        return None
    i = m.start()
    depth = 0
    for ln in src[i:].splitlines(True):
        depth += ln.count("{") - ln.count("}")
        if depth == 0 and ln.rstrip().endswith("}"):
            return src[i:src.index(ln, i) + len(ln)]
    return None


# 从带 `>>> XXX_BEGIN` / `<<< XXX_END` 标记的源码里抽片段
def extract_marked_block(src, tag):
    b = ">>> %s_BEGIN" % tag
    e = "<<< %s_END" % tag
    i = src.find(b)
    if i < 0:
        return None
    j = src.find(e, i)
    if j < 0:
        return None
    return src[src.index("\n", i) + 1:src.rindex("\n", i, j)]


def sh(script, env=None, timeout=40, cwd=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    p = subprocess.run(["bash", "-c", script], capture_output=True,
                       text=True, env=e, timeout=timeout, cwd=cwd)
    return p.returncode, (p.stdout or ""), (p.stderr or "")


def wait_lines(path, want, timeout=8.0):
    """轮询等文件行数达到 want（最多 timeout 秒）。

    ★ 为什么不能写完 sh() 就直接读：setsid 派发是 `&` 后台执行，
      探针的 subprocess.run 只等 bash 主进程返回，后台子进程可能还没
      执行到 printf。固定 sleep 又违反「瞬时态必须轮询」的纪律。
    """
    end = time.time() + timeout
    n = 0
    while time.time() < end:
        if os.path.isfile(path):
            try:
                n = len(open(path, encoding="utf-8").read().splitlines())
            except OSError:
                n = 0
            if n >= want:
                return n
        time.sleep(0.05)
    return n


def make_flock_stub(bindir):
    """造一个 flock(1) 的替身（本机 macOS 没有 util-linux 的 flock）。

    ★ 为什么这不是「测我自己写的实现」：
      验证的是 **index.cgi 那段 bash 的调用契约** —— fd 号用对没有、
      `-w N` 是否真的会等、`-u` 是否真的解锁、fd 关闭时序对不对。
      锁的底层语义由 `fcntl.flock()`（内核 flock(2)）保证，
      跟 Linux 上 flock(1) 走的是同一个系统调用 ⇒ 语义等价。
    ⚠️ 子进程能操作父进程的 fd 9，是因为 bash 的 `exec 9>>` 没设 CLOEXEC，
       fd 会继承给子进程 —— 真 flock(1) 也是靠这一点工作的。
    """
    p = os.path.join(bindir, "flock")
    with open(p, "w", encoding="utf-8") as f:
        f.write('''#!/usr/bin/env python3
import fcntl, sys, time
a = sys.argv[1:]
wait_s = 0.0
unlock = False
fd = None
i = 0
while i < len(a):
    if a[i] in ("-w", "--wait", "-W", "--timeout"):
        wait_s = float(a[i + 1]); i += 2; continue
    if a[i] in ("-u", "--unlock"):
        unlock = True; i += 1; continue
    if a[i].startswith("-"):
        i += 1; continue
    fd = int(a[i]); i += 1
if fd is None:
    sys.exit(2)
try:
    if unlock:
        fcntl.flock(fd, fcntl.LOCK_UN)
        sys.exit(0)
    end = time.time() + wait_s if wait_s > 0 else None
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sys.exit(0)
        except OSError:
            if end is not None and time.time() >= end:
                sys.exit(1)
            time.sleep(0.05)
except Exception:
    sys.exit(1)
''')
    os.chmod(p, 0o755)
    return p


def main():
    tmp = tempfile.mkdtemp(prefix="probe_upglock_")
    try:
        run(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + "=" * 62)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    return 1 if FAIL else 0


def run(tmp):
    post_src = read(os.path.join(CMD, "post_upgrade.sh"))
    rest_src = read(os.path.join(CMD, "restore_deferred.sh"))
    cgi_src = read(os.path.join(UI, "index.cgi"))

    # 公共的 log 打桩：真实函数会调 log，探针里让它落到临时文件
    stub = 'set -uo pipefail\nLOG="%s/plog"\nlog() { printf "%%s\\n" "$1" >> "$LOG"; }\n' % tmp

    # =====================================================================
    section("A 段：lock_age() —— 派发锁的年龄计算")

    f_lock = extract_bash_func(post_src, "lock_age")
    ck("A:能从真实源码抽取 lock_age()", bool(f_lock), "抽不到 ⇒ 函数被改名/删了")

    if f_lock:
        def lock_age_of(content, mtime_age=None):
            """把 content 写进锁文件，返回 lock_age 的输出（'NONE' 表示判据说没锁）。"""
            lp = os.path.join(tmp, "a_lock")
            if os.path.exists(lp):
                os.remove(lp)
            if content is not None:
                with open(lp, "w", encoding="utf-8") as f:
                    f.write(content)
            script = stub + f_lock + (
                '\nDISPATCH_LOCK="%s"\n'
                'if a=$(lock_age 2>/dev/null); then printf "LIVE:%%s" "$a"; '
                'else printf "NONE"; fi\n' % lp)
            rc, out, err = sh(script)
            return out.strip()

        # ① 没有锁文件 ⇒ 判「无锁」
        ck("A:无锁文件 ⇒ 判无锁", lock_age_of(None) == "NONE", )

        # ② 刚写的锁 ⇒ 判有锁，年龄约 0
        r = lock_age_of("%d\n" % int(time.time()))
        ck("A:刚写的锁 ⇒ 判有锁且年龄≈0",
           r.startswith("LIVE:") and r != "NONE" and int(r.split(":")[1]) <= 3, r)

        # ③ 100 秒前的锁 ⇒ 年龄≈100（证明真的按时间算，不是恒 0）
        r = lock_age_of("%d\n" % (int(time.time()) - 100))
        ck("A:100s 前的锁 ⇒ 年龄≈100",
           r.startswith("LIVE:") and 98 <= int(r.split(":")[1]) <= 104, r)

        # ④ 空文件 ⇒ 判无锁（★ 关键：`[ "" -ge 0 ]` 在 bash 里可能当 0 ⇒ 会误判成"刚派发过"）
        ck("A:空锁文件 ⇒ 判无锁（不能误判成刚派发）",
           lock_age_of("\n") == "NONE", lock_age_of("\n"))

        # ⑤ 乱码 ⇒ 判无锁
        ck("A:非数字内容 ⇒ 判无锁", lock_age_of("abc def\n") == "NONE",
           lock_age_of("abc def\n"))

        # ⑥ 旧格式人类时间 ⇒ 判无锁（读不出 epoch 就当没有锁，让这次派发放行）
        ck("A:旧格式人类时间 ⇒ 判无锁",
           lock_age_of("2026-12-15 20:00:00\n") == "NONE",
           lock_age_of("2026-12-15 20:00:00\n"))

        # ⑦ 时钟回拨（锁时间在未来）⇒ 年龄为负，仍然输出数字，
        #    由调用方判 [0, TTL) ⇒ 负数不放行 ⇒ 不会卡住用户
        r = lock_age_of("%d\n" % (int(time.time()) + 500))
        ck("A:未来时间的锁 ⇒ 输出负年龄（由调用方判为过期）",
           r.startswith("LIVE:-"), r)

    # =====================================================================
    section("B 段：★★ 派发去重端到端 —— 真跑两次 post_upgrade.sh")

    # 造沙箱：GUARD_DIR 指到临时目录，PATH 里塞一个假 setsid 拦住真派发
    gd = os.path.join(tmp, "guard")
    os.makedirs(gd, exist_ok=True)
    fakebin = os.path.join(tmp, "fakebin")
    os.makedirs(fakebin, exist_ok=True)
    dispatched = os.path.join(tmp, "dispatched.log")
    # 假 setsid：只记录「有人要派发」，不执行被派发的命令
    with open(os.path.join(fakebin, "setsid"), "w", encoding="utf-8") as f:
        f.write('#!/bin/bash\nprintf "dispatch\\n" >> "%s"\n'
                'exit 0\n' % dispatched)
    os.chmod(os.path.join(fakebin, "setsid"), 0o755)

    env_pu = {
        "PATH": fakebin + ":" + os.environ.get("PATH", ""),
        "FNHUB_GUARD_DIR": gd,
        "FNHUB_DATA_DIR": os.path.join(tmp, "data"),
        "FNHUB_UI_DIR": os.path.join(tmp, "ui_none"),
        "FNHUB_APP_ROOT": os.path.join(tmp, "app_none"),
        "FNHUB_AUTO_APPLY": "1",
        "FNHUB_PU_DELAY": "0",
    }
    os.makedirs(env_pu["FNHUB_DATA_DIR"], exist_ok=True)

    script_pu = 'bash "%s"' % os.path.join(CMD, "post_upgrade.sh")

    rc1, out1, err1 = sh(script_pu, env_pu, timeout=120)
    lockp = os.path.join(gd, "post_upgrade.dispatch")
    n1 = wait_lines(dispatched, 1, timeout=8)
    ck("B:第一次调用 ⇒ 确实派发了", n1 == 1, "dispatch 次数=%d" % n1)
    ck("B:第一次调用 ⇒ 落下派发锁", os.path.isfile(lockp), "锁文件 %s 不存在" % lockp)
    ck("B:第一次调用 ⇒ 正常返回 0", rc1 == 0, "rc=%d err=%s" % (rc1, err1[-200:]))

    rc2, out2, err2 = sh(script_pu, env_pu, timeout=120)
    n2 = wait_lines(dispatched, 1, timeout=3)
    ck("B:★★ 第二次调用 ⇒ 被去重，没有再派发", n2 == 1,
       "dispatch 次数从 1 变成 %d ⇒ 双派发没修掉" % n2)
    ck("B:第二次调用 ⇒ 日志里明确写了跳过",
       "跳过派发" in ((out2 or "") + (err2 or "")) or "已有任务在执行" in ((out2 or "") + (err2 or "")),
       ((out2 or "") + (err2 or ""))[-300:])
    ck("B:第二次调用 ⇒ 返回 0（不阻断升级）", rc2 == 0, "rc=%d" % rc2)

    # 锁过期后必须能重新派发（否则用户这次升级永远等不到下发）
    old = int(time.time()) - 100000
    with open(lockp, "w", encoding="utf-8") as f:
        f.write("%d\n" % old)
    rc3, out3, err3 = sh(script_pu, env_pu, timeout=120)
    n3 = wait_lines(dispatched, 2, timeout=8)
    ck("B:锁过期后 ⇒ 重新派发（不能永久卡死）", n3 == 2,
       "dispatch 次数=%d（期望 2）" % n3)

    # ★ 后台体的 trap 释放：直接跑后台体脚本本身，验证它退出时会删锁
    body = os.path.join(gd, "post_upgrade_body.sh")
    ck("B:后台体脚本已落盘", os.path.isfile(body), body)
    if os.path.isfile(body):
        with open(lockp, "w", encoding="utf-8") as f:
            f.write("%d\n" % int(time.time()))
        env_bg = {
            "FNHUB_DATA_DIR": env_pu["FNHUB_DATA_DIR"],
            "FNHUB_UI_DIR": env_pu["FNHUB_UI_DIR"],
            "FNHUB_APP_ROOT": env_pu["FNHUB_APP_ROOT"],
            "FNHUB_AUTO_APPLY": "0",          # 让后台体在重发壳之后提前退出
            "FNHUB_PU_DELAY": "0",
            "FNHUB_DISPATCH_LOCK": lockp,
            "PATH": fakebin + ":" + os.environ.get("PATH", ""),
        }
        rc4, out4, err4 = sh('bash "%s"' % body, env_bg, timeout=90)
        ck("B:★ 后台体正常退出 ⇒ 自己把派发锁删了", not os.path.isfile(lockp),
           "锁文件还在 ⇒ 下次升级会被误去重，最长堵 300 秒")

    # =====================================================================
    section("C 段：pending_is_live() —— 陈旧的 restore_pending 必须被忽略")

    f_pending = extract_bash_func(post_src, "pending_is_live")
    ck("C:能从真实源码抽取 pending_is_live()", bool(f_pending),
       "抽不到 ⇒ 函数被改名/删了")

    if f_pending:
        def live_of(content, mtime_age=0):
            """content=None ⇒ 不建文件；mtime_age ⇒ 把文件 mtime 往前推若干秒
            （老格式标记没有 epoch，实现是按 mtime 判年龄的，不推就永远是"刚写"）。"""
            pp = os.path.join(tmp, "c_pending")
            if os.path.exists(pp):
                os.remove(pp)
            if content is not None:
                with open(pp, "w", encoding="utf-8") as f:
                    f.write(content)
                if mtime_age:
                    t = time.time() - mtime_age
                    os.utime(pp, (t, t))
            script = stub + f_pending + (
                '\nPENDING="%s"\nPENDING_TTL="180"\n'
                'if pending_is_live; then printf "LIVE"; else printf "STALE"; fi\n' % pp)
            rc, out, err = sh(script)
            return out.strip()

        # ① 没有标记 ⇒ 不活（首次安装不应白等）
        ck("C:无 pending 标记 ⇒ 判不活（首次安装立即通过）",
           live_of(None) == "STALE", live_of(None))

        # ② 新格式·10 秒前 ⇒ 活
        now = int(time.time())
        ck("C:新格式·10s 前 ⇒ 判活",
           live_of("%d 2026-12-15 20:00:00\n" % (now - 10)) == "LIVE")

        # ③ 新格式·1000 秒前 ⇒ 陈旧（★ 这是「白等 40 秒」的修复点）
        ck("C:★★ 新格式·1000s 前 ⇒ 判陈旧（不再空等 40 秒）",
           live_of("%d 2026-12-15 20:00:00\n" % (now - 1000)) == "STALE",
           "陈旧标记仍被判活 ⇒ 每次升级都会白等满 40 秒")

        # ④ 新格式·179 秒前 ⇒ 仍活（TTL 边界内）
        ck("C:新格式·179s 前 ⇒ 仍在 TTL 内，判活",
           live_of("%d x\n" % (now - 179)) == "LIVE")

        # ⑤ 新格式·181 秒前 ⇒ 陈旧（边界另一侧）
        ck("C:新格式·181s 前 ⇒ 刚过 TTL，判陈旧",
           live_of("%d x\n" % (now - 181)) == "STALE")

        # ⑥ 老格式人类时间·刚写 ⇒ 活（兼容 v1.2.64 之前写的标记）
        just = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 5))
        ck("C:老格式人类时间·刚写 ⇒ 判活（向后兼容）",
           live_of(just + "\n") == "LIVE", live_of(just + "\n"))

        # ⑦ 老格式人类时间·文件很久没被写 ⇒ 陈旧
        #   ★ 老格式的内容里没有 epoch，实现是按 **mtime** 判年龄的
        #     （不用 `date -d`：那是 GNU 扩展，BSD 的 date 不支持且静默失败）。
        oldt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 5000))
        ck("C:老格式·文件 5000s 没被写过 ⇒ 判陈旧",
           live_of(oldt + "\n", mtime_age=5000) == "STALE",
           "老格式残留在 BSD/Linux 上都必须能判陈旧")

        # ⑧ 老格式·刚写（mtime 也是现在）⇒ 活，证明 ⑦ 不是恒定判陈旧
        ck("C:老格式·刚写 ⇒ 判活（证明 ⑦ 不是恒定判陈旧）",
           live_of(oldt + "\n") == "LIVE")

        # ⑨ 空文件 ⇒ 保守判活（漏等一次还原会让样式被擦回，比多等 40s 严重）
        ck("C:空标记文件 ⇒ 保守判活（判不出来就不能跳过）",
           live_of("\n") == "LIVE", live_of("\n"))

        # ⑩ 乱码 ⇒ 保守判活
        ck("C:乱码标记 ⇒ 保守判活", live_of("zzz\n") == "LIVE", live_of("zzz\n"))

    # =====================================================================
    section("D 段：★★ restore_deferred 的 trap —— 异常退出也必须清掉 pending")

    rd = os.path.join(tmp, "rd")
    os.makedirs(rd, exist_ok=True)
    pending = os.path.join(rd, "restore_pending")

    env_rd = {
        "FNHUB_GUARD_DIR": rd,
        "FNHUB_WWW": os.path.join(tmp, "no_www"),
        "FNHUB_RESTORE_ROOT": os.path.join(tmp, "no_restore"),
        "FNHUB_DATA_DIR": os.path.join(tmp, "no_data"),
        "FNHUB_RESTORE_DELAY": "0",
        "FNHUB_RESTORE_SETTLE": "0",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",   # ★ 去掉 fakebin：这里不能拦 python3
    }

    # ① 正常跑完 ⇒ pending 被清
    with open(pending, "w", encoding="utf-8") as f:
        f.write("%d x\n" % int(time.time()))
    rc, out, err = sh('bash "%s"' % os.path.join(CMD, "restore_deferred.sh"),
                      env_rd, timeout=90)
    ck("D:正常跑完 ⇒ pending 被清掉", not os.path.isfile(pending),
       "rc=%d pending 还在" % rc)

    # ② 中途被 SIGTERM ⇒ pending 也必须被清（这条是旧版最致命的缺口）
    with open(pending, "w", encoding="utf-8") as f:
        f.write("%d x\n" % int(time.time()))
    env_rd_slow = dict(env_rd)
    env_rd_slow["FNHUB_RESTORE_DELAY"] = "30"   # 卡在 sleep 里，好让我们 kill 它
    p = subprocess.Popen(["bash", os.path.join(CMD, "restore_deferred.sh")],
                         env={**os.environ, **env_rd_slow},
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    # 轮询等它真的起来（不 sleep 死等，看日志文件出现）
    for _ in range(60):
        if os.path.isfile(os.path.join(rd, "restore_now.log")):
            break
        time.sleep(0.05)
    time.sleep(0.3)
    alive = p.poll() is None
    p.terminate()                 # SIGTERM
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait(timeout=10)
    ck("D:被 SIGTERM 前进程确实活着（前提校验）", alive, "进程已自行退出，本用例无效")
    ck("D:★★ 被 SIGTERM 打断 ⇒ pending 仍被清掉", not os.path.isfile(pending),
       "pending 残留 ⇒ 之后每次升级都会白等满 40 秒")

    # =====================================================================
    section("E 段：★★ apply 的 flock 片段 —— 两个并发进程必须串行进入临界区")

    blk = extract_marked_block(cgi_src, "FNHUB_APPLY_LOCK")
    ck("E:能从 index.cgi 抽取 apply 锁片段", bool(blk), "标记行被改动 ⇒ 抽不到")

    # ★ macOS 没有 util-linux 的 flock(1)，本机行为验证要靠替身。
    #   替身走的是 fcntl.flock()（内核 flock(2)），与 Linux 上 flock(1)
    #   是同一个系统调用 ⇒ 锁语义等价，验证的是 bash 那边的调用契约。
    has_real_flock = shutil.which("flock") is not None
    ebin = os.path.join(tmp, "ebin")
    os.makedirs(ebin, exist_ok=True)
    make_flock_stub(ebin)
    print("  · 本机%s flock(1)，E 段用 fcntl.flock 替身验证调用契约"
          % ("有" if has_real_flock else "没有"))

    if blk:
        # 用真实片段 + 一个可观测的临界区（往同一文件追加 begin/end），
        # 两个进程并发跑，若互斥成立，日志一定是 begin end begin end 交替，
        # 绝不会出现 begin begin ... end end（嵌套）。
        crit = os.path.join(tmp, "e_crit.log")
        lockf = os.path.join(tmp, ".apply.lock")
        one = stub + (
            '\nDATA_DIR="%s"\nlog_debug() { :; }\n'
            'APPLY_LOCK_WAIT="60"\n' % tmp) + blk + (
            '\nprintf "begin %%s\\n" "$$" >> "%s"\n'
            'sleep 0.6\n'
            'printf "end %%s\\n" "$$" >> "%s"\n' % (crit, crit))

        with open(os.path.join(tmp, "e_one.sh"), "w", encoding="utf-8") as f:
            f.write(one + "\n")
        e_env = {"PATH": ebin + ":" + os.environ.get("PATH", "")}
        procs = [subprocess.Popen(["bash", os.path.join(tmp, "e_one.sh")],
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  env={**os.environ, **e_env})
                 for _ in range(2)]
        for q in procs:
            q.wait(timeout=90)

        lines = [x for x in open(crit, encoding="utf-8").read().splitlines() if x.strip()] \
            if os.path.isfile(crit) else []
        # 串行 ⇒ 一定是 4 行，且形状是 begin/end/begin/end（允许任一线程先）
        shape = [x.split()[0] for x in lines]
        ck("E:两个并发进程都进了临界区", len(lines) == 4, "实际 %d 行：%r" % (len(lines), lines))
        ck("E:★★ 临界区没有嵌套（说明 flock 真的互斥）",
           shape == ["begin", "end", "begin", "end"],
           "形状=%r ⇒ 两个进程同时进了临界区" % (shape,))
        # 两个 begin 必须来自不同 pid（否则是同一个进程跑了两遍）
        pids = {x.split()[1] for x in lines if x.startswith("begin")}
        ck("E:两个 begin 来自不同进程（前提校验）", len(pids) == 2, "pids=%r" % (pids,))

        # 锁文件应当被创建在 DATA_DIR 下
        ck("E:锁文件落在 DATA_DIR 下", os.path.isfile(lockf), lockf)

        # ★ 降级路径：flock 完全不存在时，这段必须**不阻断**（照常进临界区）
        #   NAS 若没有 util-linux，apply 不能因此完全不干活。
        crit2 = os.path.join(tmp, "e_crit_nolock.log")
        two = stub + (
            '\nDATA_DIR="%s"\nlog_debug() { :; }\n'
            'APPLY_LOCK_WAIT="1"\n' % tmp) + blk + (
            '\nprintf "ran\\n" >> "%s"\n' % crit2)
        with open(os.path.join(tmp, "e_two.sh"), "w", encoding="utf-8") as f:
            f.write(two + "\n")
        # PATH 只留系统目录 ⇒ 一定找不到 flock
        sh('bash "%s"' % os.path.join(tmp, "e_two.sh"),
           {"PATH": "/usr/bin:/bin"}, timeout=60)
        ck("E:★ flock 缺失时降级为不加锁，但仍要执行（不能因此不下发）",
           os.path.isfile(crit2) and "ran" in open(crit2, encoding="utf-8").read(),
           "flock 缺失时整段直接跳过了 ⇒ NAS 上若没 util-linux 就永远不下发")

        # ★ 锁文件**不可写**时也不能中止 —— 这是最危险的降级：
        #   bash 非交互模式下 `exec 9>>` 重定向失败有「直接退出」的风险，
        #   那会让 apply 整段中止（比不加锁糟得多）。
        #   用 /dev/null/xxx 造一个必然打不开的路径（/dev/null 不是目录）。
        crit3 = os.path.join(tmp, "e_crit_unwritable.log")
        three = stub + (
            '\nDATA_DIR="/dev/null"\nlog_debug() { :; }\n'
            'APPLY_LOCK_WAIT="1"\n') + blk + (
            '\nprintf "ran\\n" >> "%s"\n' % crit3)
        with open(os.path.join(tmp, "e_three.sh"), "w", encoding="utf-8") as f:
            f.write(three + "\n")
        rc3, out3, err3 = sh('bash "%s"' % os.path.join(tmp, "e_three.sh"),
                             {"PATH": ebin + ":/usr/bin:/bin"}, timeout=60)
        ck("E:★★ 锁文件不可写时不能中止 apply（exec 重定向失败的风险）",
           os.path.isfile(crit3) and "ran" in open(crit3, encoding="utf-8").read(),
           "rc=%d err=%s ⇒ 锁打不开就把整个 apply 弄死了" % (rc3, (err3 or "")[-200:]))

    # =====================================================================
    section("F 段：变异测试 —— 上面每条判据改坏源码后必须判红")

    # ---- F1：把派发锁 TTL 改成 0 ⇒ 锁恒过期 ⇒ B 段「第二次被去重」必须判红 ----
    mut = post_src.replace('LOCK_TTL="${FNHUB_DISPATCH_TTL:-300}"',
                           'LOCK_TTL="0"', 1)
    ck("F1:变异确实改到了源码（前提校验）", mut != post_src, "替换没命中")

    def dedup_judge(script_body):
        """跑两次，返回 dispatch 次数。判据 = 「第二次没有再派发」。"""
        d2 = os.path.join(tmp, "f1_dispatch")
        fb = os.path.join(tmp, "f1bin")
        os.makedirs(fb, exist_ok=True)
        with open(os.path.join(fb, "setsid"), "w", encoding="utf-8") as f:
            f.write('#!/bin/bash\nprintf "d\\n" >> "%s"\nexit 0\n' % d2)
        os.chmod(os.path.join(fb, "setsid"), 0o755)
        gp = os.path.join(tmp, "f1guard")
        if os.path.isdir(gp):
            shutil.rmtree(gp)
        os.makedirs(gp, exist_ok=True)
        pp = os.path.join(tmp, "f1_post.sh")
        with open(pp, "w", encoding="utf-8") as f:
            f.write(script_body)
        e = {"PATH": fb + ":" + os.environ.get("PATH", ""),
             "FNHUB_GUARD_DIR": gp,
             "FNHUB_DATA_DIR": os.path.join(tmp, "f1data"),
             "FNHUB_UI_DIR": os.path.join(tmp, "f1ui"),
             "FNHUB_APP_ROOT": os.path.join(tmp, "f1app"),
             "FNHUB_PU_DELAY": "0"}
        os.makedirs(e["FNHUB_DATA_DIR"], exist_ok=True)
        # ★ 第一次等 1 行（派发是 & 后台，必须轮询），第二次等 2 行；
        #   若去重生效，第二次永远等不到第 2 行 ⇒ 4 秒后返回 1 ⇒ 判据成立。
        sh('bash "%s"' % pp, e, timeout=120)
        wait_lines(d2, 1, timeout=8)
        sh('bash "%s"' % pp, e, timeout=120)
        wait_lines(d2, 2, timeout=4)
        return len(open(d2, encoding="utf-8").read().splitlines()) \
            if os.path.isfile(d2) else 0

    real_n = dedup_judge(post_src)
    mut_n = dedup_judge(mut)
    real_judge = (real_n == 1)          # 真实源码：第二次没再派发
    mut_judge = (mut_n == 1)            # ★ 与 A/B 段**同一个判据**
    ck("F1:真实源码 ⇒ 判据为真（对照）", real_judge is True, "dispatch=%d" % real_n)
    ck("F1:变异（TTL=0）⇒ 同一判据判红",
       mut_judge is False, "dispatch=%d ⇒ 判据抓不住双派发" % mut_n)
    # ---- F2：删掉 pending 的 TTL 判定 ⇒ C 段「陈旧判 STALE」必须判红 ----
    #   变异：把 `if [ "$age" -gt "$PENDING_TTL" ]` 改成永不成立
    mut2 = post_src.replace('if [ "$age" -gt "$PENDING_TTL" ]; then',
                            'if false; then', 1)
    ck("F2:变异确实改到了源码（前提校验）", mut2 != post_src, "替换没命中")

    f_p2 = extract_bash_func(mut2, "pending_is_live")
    ck("F2:变异后仍能抽到函数（前提校验）", bool(f_p2), "变异破坏了函数结构")

    def stale_judge(func_src):
        """判据 = 「1000 秒前的标记被判为 STALE」。与 C 段完全同一个口径。"""
        pp = os.path.join(tmp, "f2_pending")
        with open(pp, "w", encoding="utf-8") as f:
            f.write("%d x\n" % (int(time.time()) - 1000))
        script = stub + func_src + (
            '\nPENDING="%s"\nPENDING_TTL="180"\n'
            'if pending_is_live; then printf "LIVE"; else printf "STALE"; fi\n' % pp)
        rc, out, err = sh(script)
        return out.strip() == "STALE"

    ck("F2:真实源码 ⇒ 陈旧标记判 STALE（对照）",
       stale_judge(f_pending) is True, "真实实现没判陈旧")
    ck("F2:变异（去掉 TTL 判定）⇒ 同一判据判红",
       stale_judge(f_p2) is False, "判据抓不住残留标记 ⇒ C 段是假绿")

    # ---- F3：删掉 restore_deferred 的 trap ⇒ D 段「SIGTERM 后清 pending」必须判红 ----
    mut3 = rest_src.replace("trap _cleanup_pending EXIT INT TERM HUP", "true", 1)
    ck("F3:变异确实改到了源码（前提校验）", mut3 != rest_src, "替换没命中")

    def term_judge(src_body):
        d3 = os.path.join(tmp, "f3rd")
        if os.path.isdir(d3):
            shutil.rmtree(d3)
        os.makedirs(d3, exist_ok=True)
        pg = os.path.join(d3, "restore_pending")
        with open(pg, "w", encoding="utf-8") as f:
            f.write("%d x\n" % int(time.time()))
        sp = os.path.join(tmp, "f3_rd.sh")
        with open(sp, "w", encoding="utf-8") as f:
            f.write(src_body)
        e = {"FNHUB_GUARD_DIR": d3,
             "FNHUB_WWW": os.path.join(tmp, "no_www"),
             "FNHUB_RESTORE_ROOT": os.path.join(tmp, "no_restore"),
             "FNHUB_DATA_DIR": os.path.join(tmp, "no_data"),
             "FNHUB_RESTORE_DELAY": "30"}
        pr = subprocess.Popen(["bash", sp], env={**os.environ, **e},
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
        for _ in range(80):
            if os.path.isfile(os.path.join(d3, "restore_now.log")):
                break
            time.sleep(0.05)
        time.sleep(0.3)
        pr.terminate()
        try:
            pr.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pr.kill()
            pr.wait(timeout=10)
        return not os.path.isfile(pg)      # True = pending 被清掉了

    ck("F3:真实源码 ⇒ SIGTERM 后 pending 被清（对照）",
       term_judge(rest_src) is True, "真实实现没清 pending")
    ck("F3:变异（删掉 trap）⇒ 同一判据判红",
       term_judge(mut3) is False, "判据抓不住残留标记 ⇒ D 段是假绿")


if __name__ == "__main__":
    sys.exit(main())
