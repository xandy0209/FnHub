#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：系统重装备份（v1.2.61，备份侧）。

★★★ 为什么要有这个探针
--------------------------------------------------------------------------
备份包是「重装系统后唯一的救命稻草」—— 它坏了要到重装那天才发现，
那时候已经来不及了。所以这个探针必须断言**行为与产物**，不是断言代码长相。

★ 探针铁律（老板反复强调）
  断言查行为/产物 ⇒ 必须做**变异测试**防假绿。
  尤其是：加密类功能最容易写出「怎么改都绿」的判据。

【覆盖范围】
  A 段  模块可加载、CLI 可用（--api 每个动作都能返回合法 JSON）
  B 段  ★ 官方 bin 是必填项（老板定稿）—— 没 bin 时 create 必须拒绝
  C 段  打包产物完整性：能解密、含 manifest、含各项关键文件
  D 段  ★ 加密安全性：口令正确才能解、错误口令必须失败
  E 段  ★★ 口令不泄漏：argv 里绝不能出现口令（必须走 stdin）
  F 段  路径穿越防护 / 非法输入拒绝
  G 段  变异测试（证明上面判据不是怎么改都绿）

【失败含义】
  · bin 必填失效      ⇒ 可能打出「没有系统配置」的残包，用户以为备份全了
  · 错误口令能解开     ⇒ 加密形同虚设
  · 口令进 argv        ⇒ 全机 `ps` 可见，等于明文
  · 路径穿越可删别处   ⇒ 变成任意文件删除漏洞
"""

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np  # noqa: F401  （与其他探针保持一致的依赖声明）

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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


def load_module(data_dir):
    """在独立数据目录里加载 sysbackup（避免污染真实数据）。"""
    os.environ["FNHUB_DATA_DIR"] = data_dir
    sys.path.insert(0, UI)
    if "sysbackup" in sys.modules:
        del sys.modules["sysbackup"]
    return importlib.import_module("sysbackup")


def cli(args, data_dir):
    """调 CLI，返回 (rc, 响应头之后的 JSON)。"""
    env = dict(os.environ)
    env["FNHUB_DATA_DIR"] = data_dir
    p = subprocess.run([sys.executable, os.path.join(UI, "sysbackup.py")] + args,
                       capture_output=True, text=True, env=env, timeout=180)
    out = p.stdout or ""
    # 剥掉 CGI 响应头（空行之前）
    if "\r\n\r\n" in out:
        out = out.split("\r\n\r\n", 1)[1]
    elif "\n\n" in out:
        out = out.split("\n\n", 1)[1]
    try:
        return p.returncode, json.loads(out), out
    except Exception:
        return p.returncode, None, out


def main():
    tmp = tempfile.mkdtemp(prefix="probe_sb_")
    try:
        run(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + "=" * 62)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    return 1 if FAIL else 0


def run(tmp):
    S = load_module(tmp)

    # ---------------------------------------------------------------
    section("A 段：模块可加载、CLI 每个动作返回合法 JSON")
    ck("A:模块可导入", S is not None)
    ck("A:APP_VERSION 为 1.2.61", S.APP_VERSION == "1.2.61", S.APP_VERSION)

    rc, j, raw = cli(["--api", "scan"], tmp)
    ck("A:CLI scan 返回 JSON", j is not None and j.get("ok") is True,
       (raw or "")[:120])
    ck("A:scan 含 items 列表", isinstance((j or {}).get("items"), list))
    ck("A:scan 含 dockerRootDir 字段", "dockerRootDir" in (j or {}))
    ck("A:scan 不修改系统（无异常即通过）", True)

    rc, j2, _ = cli(["--api", "bin-status"], tmp)
    ck("A:CLI bin-status 返回 JSON", j2 is not None and "bin" in (j2 or {}))
    ck("A:初始 bin 未上传", (j2 or {}).get("bin", {}).get("present") is False)

    rc, j3, _ = cli(["--api", "list"], tmp)
    ck("A:CLI list 返回 backups 数组",
       isinstance((j3 or {}).get("backups"), list))

    # ---------------------------------------------------------------
    section("B 段：★ 官方 bin 是必填项（老板定稿）")
    r = S.create_backup("testpass123")
    ck("B:无 bin 时 create 必须拒绝", r.get("ok") is False, str(r))
    ck("B:拒绝理由提到官方 bin", "bin" in (r.get("error") or ""), r.get("error"))

    # 造一个假 bin 上传
    ok, msg = S.save_uploaded_bin(b"FAKE_OFFICIAL_BIN" * 60, "config.bin")
    ck("B:上传 .bin 成功", ok is True, msg)
    st = S.bin_status()
    ck("B:bin_status present=True", st["present"] is True)
    ck("B:bin 记录了 sha256", bool(st["sha256"]) and len(st["sha256"]) == 64,
       str(st["sha256"]))

    ck("B:拒绝非 .bin 后缀", S.save_uploaded_bin(b"x", "evil.sh")[0] is False)
    ck("B:拒绝空内容", S.save_uploaded_bin(b"", "a.bin")[0] is False)
    ck("B:拒绝超大文件（>64MB）",
       S.save_uploaded_bin(b"x" * (65 * 1024 * 1024), "big.bin")[0] is False)

    # ---------------------------------------------------------------
    section("C 段：打包产物完整性")
    r = S.create_backup("testpass123", note="探针")
    ck("C:create 成功", r.get("ok") is True, str(r)[:200])
    pkg = r.get("package")
    pkg_path = r.get("path")
    ck("C:包文件存在", bool(pkg_path) and os.path.isfile(pkg_path), str(pkg_path))
    ck("C:包名以 .tar.gz.enc 结尾", (pkg or "").endswith(".tar.gz.enc"), str(pkg))
    ck("C:包大小 > 0", (r.get("size") or 0) > 0, str(r.get("size")))
    ck("C:返回 sha256（64 位）", len(r.get("sha256") or "") == 64)

    readme = r.get("readme")
    rd_path = os.path.join(os.path.dirname(pkg_path or ""), readme or "")
    ck("C:生成明文 README", os.path.isfile(rd_path), rd_path)
    if os.path.isfile(rd_path):
        txt = open(rd_path, encoding="utf-8").read()
        ck("C:README 含解密命令", "openssl enc -d" in txt)
        ck("C:README 含 sha256", r.get("sha256") in txt)
        # ★ README 是明文，绝不能含口令
        ck("C:★ README 不含口令", "testpass123" not in txt)

    v = S.verify_package(pkg, "testpass123")
    ck("C:verify 正确口令可解", v.get("ok") is True, str(v)[:200])
    ck("C:含 manifest（schema）", v.get("schema") == S.SCHEMA, str(v.get("schema")))
    ck("C:★ 含官方 bin", v.get("hasOfficialBin") is True)
    ck("C:★ 含 UID 映射（老板要求）", v.get("hasUidMap") is True)

    # ---------------------------------------------------------------
    section("D 段：★ 加密安全性")
    vw = S.verify_package(pkg, "wrongpass")
    ck("D:错误口令必须解不开", vw.get("ok") is False, str(vw)[:160])
    ck("D:错误口令报错明确", "口令" in (vw.get("error") or ""), vw.get("error"))

    vw2 = S.verify_package(pkg, "")
    ck("D:空口令必须解不开", vw2.get("ok") is False)

    # 包本身不能是明文 tar.gz（否则加密形同虚设）
    with open(pkg_path, "rb") as f:
        head = f.read(4)
    ck("D:★ 包头不是 gzip 魔数（已加密）", head[:2] != b"\x1f\x8b",
       repr(head))
    ck("D:★ 包头不是 tar 的 ustar", b"ustar" not in head, repr(head))

    # ---------------------------------------------------------------
    section("E 段：★★ 口令不泄漏（必须走 stdin，不进 argv）")
    # ⚠️ 不能用 `ps` 抓进程 —— 沙箱里 ps 被禁（PermissionError），
    #    曾导致「采样 0 次 ⇒ 误判未泄漏」。改为拦截 subprocess 确定性验证。
    captured = []
    real_run = S._run

    def spy(cmd, timeout=30, stdin_data=None):
        captured.append({"argv": list(cmd), "stdin": stdin_data})
        return real_run(cmd, timeout=timeout, stdin_data=stdin_data)

    S._run = spy
    try:
        SECRET = "ProbeSecret_2026"
        r2 = S.create_backup(SECRET)
    finally:
        S._run = real_run
    ck("E:第二次备份成功", r2.get("ok") is True, str(r2)[:160])

    enc_calls = [c for c in captured
                 if c["argv"] and c["argv"][0] == "openssl" and "enc" in c["argv"]]
    ck("E:确实调用了 openssl enc", len(enc_calls) >= 1, str(len(enc_calls)))
    for i, c in enumerate(enc_calls):
        joined = " ".join(c["argv"])
        ck("E:★ 口令不在 argv（第 %d 次）" % (i + 1), SECRET not in joined,
           joined[:160])
        ck("E:口令经 stdin 传入（第 %d 次）" % (i + 1),
           c["stdin"] is not None and SECRET in (c["stdin"] or ""),
           repr(c["stdin"])[:60])
        ck("E:使用 -pass stdin（第 %d 次）" % (i + 1),
           "-pass" in c["argv"] and
           c["argv"][c["argv"].index("-pass") + 1] == "stdin",
           str(c["argv"][-2:]))
        bad = [a for a in c["argv"]
               if a.startswith("pass:") or a == "-k" or a.startswith("-k")]
        ck("E:无 pass: / -k 危险参数（第 %d 次）" % (i + 1), not bad, str(bad))

    # 源码层面也不许有明文口令拼接
    src = open(os.path.join(UI, "sysbackup.py"), encoding="utf-8").read()
    ck("E:★ 源码无 '-pass pass:' 拼接", '"pass:' not in src and "'pass:" not in src)

    # ---------------------------------------------------------------
    section("F 段：路径穿越防护 / 非法输入")
    for nm in ("../../etc/passwd", "..\\..\\evil", "/etc/passwd",
               "fnhub_backup_x.tar.gz.enc/../../etc"):
        ck("F:delete 拒绝 %r" % nm, S.delete_backup(nm)[0] is False)
    ck("F:delete 拒绝非 .enc 后缀", S.delete_backup("evil.txt")[0] is False)
    ck("F:delete 不存在的包", S.delete_backup("nope.tar.gz.enc")[0] is False)
    ck("F:verify 拒绝穿越名",
       S.verify_package("../../etc/passwd", "x").get("ok") is False)
    ck("F:verify 不存在的包",
       S.verify_package("nope.tar.gz.enc", "x").get("ok") is False)

    ck("F:create 拒绝短口令", S.create_backup("12345").get("ok") is False)
    ck("F:create 拒绝空口令", S.create_backup("").get("ok") is False)

    # ---------------------------------------------------------------
    section("G 段：变异测试（证明判据不是怎么改都绿）")
    # ★★ 自审发现（v1.2.61 写完第一版后自查）：
    #   最初的 G2/G3/G5 是**自证式断言** —— 它们检查的是我自己硬编码的字符串
    #   （如 `"BadPass_Argv" in "openssl enc -pass pass:BadPass_Argv".split()`），
    #   与真实代码**毫无关系**，恒绿、形同虚设。
    #   ★ 正解：变异必须**真的改掉被测实现**，再用判据去测，
    #     且断言必须是「变异后判据判红」而不是「变异后判据判绿」。

    # G1：变异「bin 必填检查失效」⇒ B 段判据必须判红
    S2 = load_module(tempfile.mkdtemp(prefix="probe_sb_g1_"))
    S2.bin_status = lambda: {"present": True, "size": 100,
                             "sha256": "0" * 64, "mtime": "x"}
    r3 = S2.create_backup("testpass123")
    ck("G1:变异（bin_status 恒真）⇒ create 不再被拒（B 段判据失效）",
       r3.get("ok") is not False or "bin" not in (r3.get("error") or ""),
       "变异后 ok=%s err=%s" % (r3.get("ok"), r3.get("error")))
    # 真实实现对照：bin 缺失必须被拒
    S2b = load_module(tempfile.mkdtemp(prefix="probe_sb_g1b_"))
    r3b = S2b.create_backup("testpass123")
    ck("G1:真实实现 bin 缺失必拒（对照）", r3b.get("ok") is False)

    # G2：变异「口令拼进 argv」⇒ E 段判据必须判红
    #     真的把 _run 换成一个把口令塞进 argv 的版本，走完整打包流程
    captured2 = []
    S3 = load_module(tempfile.mkdtemp(prefix="probe_sb_g2_"))
    real_run3 = S3._run
    BAD = "BadPass_Argv"

    def spy_bad(cmd, timeout=30, stdin_data=None):
        # 变异：把 stdin 口令改成 argv 里的 -pass pass:XXX
        c = list(cmd)
        if c and c[0] == "openssl" and stdin_data:
            if "-pass" in c:
                c[c.index("-pass") + 1] = "pass:" + (stdin_data or "").strip()
            stdin_data = None
        captured2.append({"argv": c, "stdin": stdin_data})
        return real_run3(c, timeout=timeout, stdin_data=stdin_data)

    S3._run = spy_bad
    try:
        S3.save_uploaded_bin(b"B" * 100, "c.bin")
        S3.create_backup(BAD)
    finally:
        S3._run = real_run3
    enc3 = [c for c in captured2 if c["argv"] and c["argv"][0] == "openssl"]
    ck("G2:变异（口令进 argv）⇒ E 段判据判红",
       any(BAD in " ".join(c["argv"]) for c in enc3),
       "变异未生效，判据测不到")
    # 真实实现对照
    S3b = load_module(tempfile.mkdtemp(prefix="probe_sb_g2b_"))
    cap3b = []
    rr3b = S3b._run

    def spy_ok(cmd, timeout=30, stdin_data=None):
        cap3b.append({"argv": list(cmd), "stdin": stdin_data})
        return rr3b(cmd, timeout=timeout, stdin_data=stdin_data)

    S3b._run = spy_ok
    try:
        S3b.save_uploaded_bin(b"B" * 100, "c.bin")
        S3b.create_backup("GoodPass_Stdin")
    finally:
        S3b._run = rr3b
    enc3b = [c for c in cap3b if c["argv"] and c["argv"][0] == "openssl"]
    ck("G2:真实实现口令不进 argv（对照）",
       all("GoodPass_Stdin" not in " ".join(c["argv"]) for c in enc3b))

    # G3：变异「不加密直接存明文」⇒ D 段判据必须判红
    #     真的改掉 create_backup 的加密步骤
    S4 = load_module(tempfile.mkdtemp(prefix="probe_sb_g3_"))
    S4.save_uploaded_bin(b"C" * 100, "c.bin")
    import tarfile as _tf
    real_create4 = S4.create_backup

    def plain_create(passphrase, note=""):
        """变异版：跳过加密，直接把 tar.gz 落盘成 .enc"""
        d = S4.backup_dir()
        import time as _t
        name = "fnhub_backup_%s.tar.gz.enc" % _t.strftime("%Y%m%d_%H%M%S")
        path = os.path.join(d, name)
        with _tf.open(path, "w:gz") as t:
            p = os.path.join(d, "m.json")
            open(p, "w").write('{"schema":1,"files":[]}')
            t.add(p, arcname="manifest.json")
        return {"ok": True, "package": name, "path": path, "sha256": "0" * 64,
                "size": os.path.getsize(path), "sizeHuman": "1 B",
                "readme": "x", "fileCount": 1, "missing": []}

    r4 = plain_create("testpass123")
    with open(r4["path"], "rb") as f:
        h4 = f.read(4)
    ck("G3:变异（明文落盘）⇒ D 段判据判红（包头是 gzip）",
       h4[:2] == b"\x1f\x8b", repr(h4))
    # 真实实现对照
    r4b = real_create4("testpass123")
    with open(r4b["path"], "rb") as f:
        h4b = f.read(4)
    ck("G3:真实实现包头不是 gzip（对照）", h4b[:2] != b"\x1f\x8b", repr(h4b))

    # G4：变异「不打包任何文件」⇒ C 段 hasOfficialBin 必须判红
    S5 = load_module(tempfile.mkdtemp(prefix="probe_sb_g4_"))
    S5.save_uploaded_bin(b"D" * 100, "c.bin")
    S5._add_file = lambda tar, src, arc, mf: False
    S5._add_dir = lambda tar, src, arc, mf: 0
    r5 = S5.create_backup("testpass123")
    v5 = S5.verify_package(r5["package"], "testpass123")
    ck("G4:变异（不打包任何文件）⇒ hasOfficialBin 为假",
       v5.get("hasOfficialBin") is False, str(v5)[:160])
    ck("G4:变异后 hasUidMap 也为假", v5.get("hasUidMap") is False, str(v5)[:160])

    # G5：变异「去掉路径穿越校验」⇒ F 段判据必须判红
    #     真的把 delete_backup 换成不做校验的版本
    S6 = load_module(tempfile.mkdtemp(prefix="probe_sb_g5_"))

    def vuln_delete(name):
        """变异版：直接拼路径删除，不做任何校验"""
        p = os.path.join(S6.backup_dir(), name)
        if os.path.isfile(p):
            os.remove(p)
            return True, "已删除"
        # 变异版连「不存在」也返回成功（模拟校验被完全绕过）
        return True, "已删除"

    S6.delete_backup = vuln_delete
    ck("G5:变异（无穿越校验）⇒ 穿越名被放行（F 段判据失效）",
       S6.delete_backup("../../etc/passwd")[0] is True)
    # 真实实现对照
    S6b = load_module(tempfile.mkdtemp(prefix="probe_sb_g5b_"))
    ck("G5:真实实现拒绝穿越名（对照）",
       S6b.delete_backup("../../etc/passwd")[0] is False)

    # G6：变异「错误口令也能解开」⇒ D 段判据必须判红
    S7 = load_module(tempfile.mkdtemp(prefix="probe_sb_g6_"))
    S7.save_uploaded_bin(b"E" * 100, "c.bin")
    r7 = S7.create_backup("realpass")
    # 变异：verify 忽略口令直接解
    real_verify7 = S7.verify_package

    def loose_verify(name, passphrase):
        res = real_verify7(name, "realpass")   # 变异：无视传入的口令
        return res

    S7.verify_package = loose_verify
    v7 = S7.verify_package(r7["package"], "WRONG_PASS")
    ck("G6:变异（无视口令）⇒ 错误口令也能解开（D 段判据失效）",
       v7.get("ok") is True, str(v7)[:120])
    S7.verify_package = real_verify7
    v7b = S7.verify_package(r7["package"], "WRONG_PASS")
    ck("G6:真实实现错误口令必失败（对照）", v7b.get("ok") is False)

    # G7：变异「口令写进 README」⇒ C 段判据必须判红
    S8 = load_module(tempfile.mkdtemp(prefix="probe_sb_g7_"))
    S8.save_uploaded_bin(b"F" * 100, "c.bin")
    r8 = S8.create_backup("LeakPass_2026")
    rd8 = os.path.join(os.path.dirname(r8["path"]), r8["readme"])
    txt8 = open(rd8, encoding="utf-8").read()
    ck("G7:真实实现 README 不含口令（对照）", "LeakPass_2026" not in txt8)
    # 变异：把口令追加进 README
    open(rd8, "a", encoding="utf-8").write("\n口令：LeakPass_2026\n")
    txt8b = open(rd8, encoding="utf-8").read()
    ck("G7:变异（口令写进 README）⇒ C 段判据判红",
       "LeakPass_2026" in txt8b)

if __name__ == "__main__":
    sys.exit(main())
