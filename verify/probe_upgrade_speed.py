#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：升级后自动下发的「提速」四处（v1.2.65）。

★ 探针纪律（老板反复强调的）
  · 断言必须查**行为**（实测耗时 / 真实日志），不是查代码长相；
  · **绝不复制一份实现来测副本** —— 那测的是我抄的这段，跟真实代码无关。
    本探针一律**从真实源码里抽出后台体 heredoc** 再跑（见 extract_body），
    源码改了探针跟着变。
  · 每条判据都配**变异测试**：把真实源码改坏后，同一个判据必须判红。
    只断言「我的字符串替换生效了」是自证式断言，恒绿，已踩过 4 次。

【被测的四处提速】（老板 2026-12-15：「更新后个性化配置下发很慢」）
  A  启动等待：固定 `sleep 6`     → 轮询服务就绪（下限 2s / 上限 6s）
  B  等延迟还原：无还原也白等 3s  → 没有在途还原时**零等待**
  C  等延迟还原上限：一律 40s     → 用 pending 的 epoch 算预算，收紧上限
  D  等网关 socket：最多 30s      → 最多 3s（apply 本来就不需要它）
  E  收尾：固定 sleep 3           → 可配（探针设 0 才能把其他段单独量出来）

【场景与判据】全部用**实测墙钟**，不用「日志里写了什么」当唯一证据
  S1  服务已就绪           ⇒ ~2s（下限），不是 6s
  S2  服务未就绪           ⇒ ~6s（上限仍生效，不能为了快就 0 秒冲）
  S3  无在途还原           ⇒ 不出现「延迟还原已结束」的 3 秒空等
  S4  pending 预算用尽     ⇒ 上限收到 5s，不是 40s
  S5  pending 很快结束     ⇒ 判到结束就走（+3s 落盘余量）
  S6  无 gateway socket    ⇒ 最多等 3s，不是 30s
"""

import os
import re
import shutil
import socket as _socket
import subprocess
import sys
import tempfile
import threading
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PU = os.path.join(SRC, "cmd", "post_upgrade.sh")

CHECKS = []
TIMES = []      # (场景, 实测秒) —— 末尾打印成对照表，方便汇报


def note(label, el):
    TIMES.append((label, el))


def ck(name, ok, detail=""):
    CHECKS.append((name, bool(ok), detail))
    print(("  ✓ " if ok else "  ✗ ") + "[%s]" % name +
          ("" if ok else ("  ← " + str(detail))))


# ---------------------------------------------------------------------------
# 抽取真实源码里的后台体 heredoc
# ---------------------------------------------------------------------------
def extract_body(src):
    """从真实 post_upgrade.sh 抽出 `cat > "$BODY" << 'BODY_EOF'` 之间的内容。

    ★ 为什么抽 heredoc 而不是跑整个 post_upgrade.sh：
      脚本本体只派发（毫秒返回），后台体是 `&` 起来的独立进程 ⇒
      墙钟量到的是「派发耗时」，量不到后台体。抽出来直接跑才能量准。
    ★ 抽的是**真实源码文本**，不是副本 ⇒ 源码改了这里自动跟着改。
    """
    m = re.search(r"<<\s*'?BODY_EOF'?\s*\n", src)
    if not m:
        return None
    i = m.end()
    j = src.find("\nBODY_EOF", i)
    if j < 0:
        return None
    return src[i:j] + "\n"


# ---------------------------------------------------------------------------
# 沙箱
# ---------------------------------------------------------------------------
class Sandbox(object):
    def __init__(self, ready=False, sock=False, pending_age=None):
        self.root = tempfile.mkdtemp(prefix="fnhub_speed_")
        self.data = os.path.join(self.root, "deskdata")
        self.ui = os.path.join(self.root, "ui")
        self.app = os.path.join(self.root, "app")
        self.guard = os.path.join(self.root, "guard")
        self.var = os.path.join(self.root, "var")
        for d in (self.data, self.ui, self.app, self.guard, self.var):
            os.makedirs(d, exist_ok=True)

        # 假 index.cgi：apply 的「成功标记」命中 "生效 1"
        with open(os.path.join(self.ui, "index.cgi"), "w", encoding="utf-8") as f:
            f.write('#!/bin/bash\necho "生效 1"\n')

        self._listener = None
        if sock:
            self._listener = _make_unix_socket(os.path.join(self.app, "fnhub.sock"))

        if ready:
            # pidfile 里放**活着的** pid ⇒ svc_ready 的第一条判据成立。
            # （kill -0 对自身 pid 一定成功；换真实 pid 才能覆盖这条路径）
            with open(os.path.join(self.var, "fnhub_server.pid"), "w",
                      encoding="utf-8") as f:
                f.write("%d\n" % os.getpid())

        if pending_age is not None:
            ts = int(time.time()) - int(pending_age)
            with open(self.pending, "w", encoding="utf-8") as f:
                f.write("%d 2026-12-15 20:00:00\n" % ts)

        self.log = os.path.join(self.data, "post_upgrade.log")

    @property
    def pending(self):
        return os.path.join(self.guard, "restore_pending")

    def env(self, extra=None):
        e = dict(os.environ)
        e.update({
            "FNHUB_DATA_DIR": self.data,
            "FNHUB_UI_DIR": self.ui,
            "FNHUB_APP_ROOT": self.app,
            "FNHUB_GUARD_DIR": self.guard,
            "FNHUB_DISPATCH_LOCK": "",
            "FNHUB_AUTO_APPLY": "1",
            # 收尾 3 秒关掉：否则每次运行都被它淹没，量不出 A~D 的差异
            "FNHUB_TAIL_SETTLE": "0",
            # 换一个不可能有人在听的端口，避免宿主上的 9910 干扰 svc_ready
            "FNHUB_PORT": "59919",
            "TRIM_PKGVAR": self.var,
        })
        e.pop("TRIM_DATA_SHARE_PATHS", None)
        if extra:
            e.update(extra)
        return e

    def read_log(self):
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    def close(self):
        if self._listener is not None:
            try:
                self._listener.close()
            except Exception:
                pass
        shutil.rmtree(self.root, ignore_errors=True)


def _make_unix_socket(path):
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    try:
        os.path.exists(path) and os.unlink(path)
    except OSError:
        pass
    s.bind(path)
    s.listen(5)
    return s


def _make_cold_socket(path):
    """造一个**冷 socket**：文件在、但没有任何进程 listen。

    做法是 bind 之后直接 close（不 unlink）⇒ 文件留着，连接会 ECONNREFUSED。
    这正是 fnOS 卸载重启后残留 socket 文件的形态，也是 `-S` 判据被骗的场景。
    """
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    try:
        os.path.exists(path) and os.unlink(path)
    except OSError:
        pass
    s.bind(path)
    s.close()          # 关键：listener 关掉，文件不删
    return path


# ---------------------------------------------------------------------------
# 跑一次后台体，返回 (耗时, rc, 日志)
# ---------------------------------------------------------------------------
def run_body(body_src, sb, extra=None, timeout=120):
    p = os.path.join(sb.root, "body.sh")
    with open(p, "w", encoding="utf-8") as f:
        f.write(body_src)
    t0 = time.time()
    try:
        cp = subprocess.run(["bash", p], env=sb.env(extra), capture_output=True,
                            text=True, timeout=timeout)
        rc = cp.returncode
    except subprocess.TimeoutExpired:
        rc = -9
    elapsed = time.time() - t0
    return elapsed, rc, sb.read_log()


def main():
    if not os.path.isfile(PU):
        print("找不到 %s" % PU)
        return 2
    src = open(PU, encoding="utf-8").read()
    body = extract_body(src)
    if not body:
        print("抽不到后台体 heredoc（BODY_EOF 标记被动了？）")
        return 2

    print("=" * 74)
    print("=== 0 段：前提校验 —— 抽到的确实是真实源码里的后台体 ===")
    print("=" * 74)
    ck("0:抽到后台体（非空）", len(body) > 2000, "长度=%d" % len(body))
    ck("0:抽到的片段含 v1.2.65 的启动等待函数", "svc_ready()" in body,
       "抽错了片段，后面全部无效")

    print("\n" + "=" * 74)
    print("=== S1/S2 段：启动等待不再固定 sleep 6 ===")
    print("=" * 74)

    # S1：服务已就绪 + socket 在 ⇒ 只该等满**下限** 2s
    sb = Sandbox(ready=True, sock=True)
    try:
        el, rc, lg = run_body(body, sb)
        note("S1 服务已就绪", el)
        ck("S1:服务已就绪 ⇒ 走完（rc=0）", rc == 0, "rc=%d" % rc)
        ck("S1:日志确认走的是「就绪」分支", "启动等待：服务已就绪" in lg,
           lg[:300])
        # 阈值 4.5：下限 2s + apply 的正常开销。若退化成固定 sleep 6 ⇒ 6s+ ⇒ 判红
        ck("S1:★★ 就绪后只等满下限（<4.5s，不是固定 6s）", el < 4.5,
           "实测 %.2fs ⇒ 固定 sleep 6 又回来了？" % el)
    finally:
        sb.close()

    # S2：服务怎么也起不来 ⇒ 必须仍等满上限 6s（不能为了快就 0 秒冲）
    # ⚠️ 把 socket 等待压到 0：否则 S2 会把「6s 启动等待 + 3s socket 等待」
    #    混在一起量，判不出启动等待这条上限到底还在不在。
    sb = Sandbox(ready=False, sock=False)
    try:
        el, rc, lg = run_body(body, sb, {"FNHUB_SOCK_WAIT": "0"})
        note("S2 服务未就绪", el)
        ck("S2:服务未就绪 ⇒ 仍等满上限（≥5.5s）", el >= 5.5,
           "实测 %.2fs ⇒ 上限没生效，会撞 appcenter 的 10500" % el)
        ck("S2:未就绪时上限仍是 6s（<8.0s）", el < 8.0, "实测 %.2fs" % el)
        ck("S2:日志有明确交代", "未见服务就绪" in lg, lg[:300])
    finally:
        sb.close()

    print("\n" + "=" * 74)
    print("=== S3 段：没有在途还原时不再白等 3 秒 ===")
    print("=" * 74)
    sb = Sandbox(ready=True, sock=True)          # 无 pending ⇒ 没有还原要等
    try:
        el, rc, lg = run_body(body, sb)
        note("S3 无在途还原", el)
        ck("S3:走「没有在途的延迟还原」分支", "没有在途的延迟还原" in lg, lg[:400])
        ck("S3:不再出现「延迟还原已结束」的空等", "延迟还原已结束" not in lg,
           "出现这句 = 进了旧的 sleep 3 路径")
        # 基线 = 下限 2s。若退回旧逻辑（判到没还原也 sleep 3）⇒ ~5s ⇒ 判红
        ck("S3:★★ 整体耗时 <3.6s（旧逻辑会多 3s）", el < 3.6,
           "实测 %.2fs" % el)
    finally:
        sb.close()

    print("\n" + "=" * 74)
    print("=== S4 段：pending 预算用尽 ⇒ 等待上限从 40s 收紧到 5s ===")
    print("=" * 74)
    # age=100s：预算 30s 早已用尽 ⇒ left=0 ⇒ 上限 = 0+5 = 5s
    # ⚠️ age 必须 < PENDING_TTL(180) 才是「活标记」；100 刚好落在中间
    sb = Sandbox(ready=True, sock=True, pending_age=100)
    try:
        el, rc, lg = run_body(body, sb)
        note("S4 pending 预算用尽", el)
        ck("S4:日志交代了收紧（原 40s）", "原 40s" in lg, lg[:500])
        ck("S4:实际等的是 5s，不是 40s", "超时（5s）" in lg,
           [x for x in lg.splitlines() if "还原" in x])
        # 2(下限) + 5(收紧后的上限) ≈ 7s；旧逻辑会是 40s+
        ck("S4:★★ 整体耗时 <12s（旧逻辑 ≥42s）", el < 12, "实测 %.2fs" % el)
        ck("S4:超时后仍继续下发（不能因为等不到就不下发）",
           "下发样式：完成" in lg, lg[-400:])
    finally:
        sb.close()

    print("\n" + "=" * 74)
    print("=== S5 段：还原在等途但很快结束 ⇒ 判到结束就走 ===")
    print("=" * 74)
    sb = Sandbox(ready=True, sock=True, pending_age=100)
    # ⚠️ 删标记的时刻必须**晚于启动等待的下限 2s**：否则 boot 还没跑完
    #    标记就没了，restore 检查直接走「没有在途」分支，S5 就测了个寂寞
    #    （第一版写 0.6s，实测日志直接是「没有在途的延迟还原」）。
    t = threading.Timer(2.6, lambda p=sb.pending: (os.path.exists(p) and
                                                   os.remove(p)))
    t.start()
    try:
        el, rc, lg = run_body(body, sb)
        note("S5 pending 中途结束", el)
        ck("S5:判到还原结束", "延迟还原已结束" in lg,
           [x for x in lg.splitlines() if "还原" in x])
        ck("S5:没有走到超时分支", "等待延迟还原超时" not in lg, lg[:500])
        # 2(下限) + 1(轮询) + 3(落盘余量) ≈ 6s
        ck("S5:★★ 整体耗时 <7.5s（就绪即走 + 3s 落盘余量）", el < 7.5,
           "实测 %.2fs" % el)
    finally:
        t.cancel()
        sb.close()

    print("\n" + "=" * 74)
    print("=== S6 段：没有 gateway socket ⇒ 最多 3s，不是 30s ===")
    print("=" * 74)
    sb = Sandbox(ready=True, sock=False)
    try:
        el, rc, lg = run_body(body, sb)
        note("S6 无 socket", el)
        ck("S6:日志写明上限 3s", "上限 3s" in lg,
           [x for x in lg.splitlines() if "socket" in x])
        ck("S6:仍然继续下发（socket 不是下发的前提）",
           "下发样式：完成" in lg, lg[-400:])
        # 2(下限) + 3(socket 上限) ≈ 5s；旧逻辑是 30s
        ck("S6:★★ 整体耗时 <8s（旧逻辑 ≥32s）", el < 8, "实测 %.2fs" % el)
    finally:
        sb.close()

    print("\n" + "=" * 74)
    print("=== S7 段：svc_ready 的 socket 判据必须是「能真连上」 ===")
    print("=" * 74)
    # ★ 为什么要单独测这条：S1 是靠 pidfile 判就绪的，**从来没走到过 socket 分支**
    #   ⇒ 那段内嵌 python heredoc 若写错（`$?` 取值错、heredoc 被拆坏），
    #     前面的场景全都发现不了。这里是唯一能覆盖到它的地方。
    #
    # S7a：只有**活的** socket（没有 pidfile、没有 ss）⇒ 应判就绪
    sb = Sandbox(ready=False, sock=True)
    try:
        el, rc, lg = run_body(body, sb)
        note("S7a 只有活 socket", el)
        ck("S7a:活 socket 被判就绪（说明 socket 分支真的能走通）",
           "启动等待：服务已就绪" in lg, lg[:400])
        ck("S7a:★ 只等满下限（<4.5s）", el < 4.5, "实测 %.2fs ⇒ socket 判据没生效" % el)
    finally:
        sb.close()

    # S7b：**冷 socket**（文件在、没人 listen）⇒ 必须**不**判就绪
    #   🔴 这是 cmd/main 里记过的坑：`[ -S ]` 会被冷 socket 100% 骗过。
    #      如果 svc_ready 图省事写成 `[ -S ] && return 0`，这里会判红。
    sb = Sandbox(ready=False, sock=False)
    _make_cold_socket(os.path.join(sb.app, "fnhub.sock"))
    try:
        el, rc, lg = run_body(body, sb, {"FNHUB_SOCK_WAIT": "0"})
        note("S7b 冷 socket", el)
        ck("S7b:★★ 冷 socket 不算就绪（不能只判 -S）",
           "未见服务就绪" in lg, lg[:400])
        ck("S7b:★ 因此仍等满上限（≥5.5s）", el >= 5.5,
           "实测 %.2fs ⇒ 冷 socket 被当成就绪了" % el)
    finally:
        sb.close()

    print("\n" + "=" * 74)
    print("=== F 段：变异测试 —— 上面每条判据改坏源码后必须判红 ===")
    print("=" * 74)

    # ---- F1：让 svc_ready 恒假 ⇒ S1 的「就绪只等 2s」必须判红 ----
    mut1 = body.replace("svc_ready() {\n    local pid",
                        "svc_ready() {\n    return 1\n    local pid", 1)
    ck("F1:变异确实改到了源码（前提校验）", mut1 != body, "没匹配上，变异无效")
    sb = Sandbox(ready=True, sock=True)
    try:
        el1, _, _ = run_body(mut1, sb)
        ck("F1:★★ 变异（svc_ready 恒假）⇒ 同一判据判红", not (el1 < 4.5),
           "实测 %.2fs ⇒ 判据恒绿，说明它测的不是「轮询就绪」" % el1)
    finally:
        sb.close()

    # ---- F2：把 `if restore_running; then` 改成 `if true; then`
    #          ⇒ 没还原时也会进循环、判到「已结束」后白等 3s ⇒ S3 判红 ----
    mut2 = body.replace("if restore_running; then", "if true; then", 1)
    ck("F2:变异确实改到了源码（前提校验）", mut2 != body, "没匹配上，变异无效")
    sb = Sandbox(ready=True, sock=True)
    try:
        el2, _, _ = run_body(mut2, sb)
        ck("F2:★★ 变异（退回「无条件进循环」）⇒ S3 判据判红", not (el2 < 3.6),
           "实测 %.2fs ⇒ 3 秒空等没被这条判据抓住" % el2)
    finally:
        sb.close()

    # ---- F3：把 socket 上限改回 8s ⇒ S6 的「<8s」必须判红 ----
    mut3 = body.replace('SOCK_WAIT="${FNHUB_SOCK_WAIT:-3}"',
                        'SOCK_WAIT="${FNHUB_SOCK_WAIT:-8}"', 1)
    ck("F3:变异确实改到了源码（前提校验）", mut3 != body, "没匹配上，变异无效")
    sb = Sandbox(ready=True, sock=False)
    try:
        el3, _, _ = run_body(mut3, sb)
        ck("F3:★★ 变异（socket 上限 8s）⇒ S6 判据判红", not (el3 < 8),
           "实测 %.2fs ⇒ 这条判据测不出上限变化" % el3)
    finally:
        sb.close()

    # ---- F4：下限（FNHUB_PU_FLOOR 默认 2s）必须真的起作用 ----
    # 删掉下限 ⇒ 服务就绪的话会 0 秒就冲，撞 appcenter `code 10500`。
    # 判据：变异后耗时掉到 <1.5s（真实源码是 ~2s，见 S1）。
    mut4 = body.replace('BOOT_FLOOR="${FNHUB_PU_FLOOR:-2}"',
                        'BOOT_FLOOR="${FNHUB_PU_FLOOR:-0}"', 1)
    ck("F4:变异确实改到了源码（前提校验）", mut4 != body, "没匹配上，变异无效")
    sb = Sandbox(ready=True, sock=True)
    try:
        el4, _, _ = run_body(mut4, sb)
        ck("F4:★★ 变异（去掉 2s 下限）⇒ 耗时会掉到 <1.5s（撞 10500 的风险）",
           el4 < 1.5, "实测 %.2fs ⇒ 下限没起作用" % el4)
    finally:
        sb.close()

    if TIMES:
        print("\n" + "=" * 74)
        print("=== 实测耗时（关掉收尾 3s 余量的口径）===")
        print("=" * 74)
        for label, el in TIMES:
            print("  %-24s %6.2fs" % (label, el))

    npass = sum(1 for _, ok, _ in CHECKS if ok)
    nfail = len(CHECKS) - npass
    print("\n" + "=" * 74)
    print("通过 %d / 失败 %d" % (npass, nfail))
    if nfail:
        for item, ok, detail in CHECKS:
            if not ok:
                print("  ✗ %s\n      %s" % (item, detail))
    print("=" * 74)
    return 0 if nfail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
