#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.2.53 改名施工脚本：技术标识 fnstyle → fnhub。

★★ 为什么必须脚本化：
   全仓 47 个文件、1146 处出现（fnstyle / Fnstyle / FNSTYLE / FnStyle 四种形态），
   手工改必漏 ⇒ 漏一处就是「改了名字但某个路径还是旧的」这种幽灵 bug。

★ 三类处理（不能一刀切）：
   ① **主体改名**   fnstyle → fnhub、Fnstyle → Fnhub、FNSTYLE → FNHUB、
                     FnStyle → FnHub
   ② **兼容保留**   注入到系统 www/ 的脚本名、localStorage 键、用户自配的
                     Docker labels —— 这些**已经存在于老板的系统里**，
                     改名会让旧数据失联 ⇒ 必须保留旧名 + 同时认新名。
   ③ **显示名**     manifest display_name + UI 标题 + 标签文案。

用法：
   python3 tools/rename_to_fnhub.py --apply     # 真改
   python3 tools/rename_to_fnhub.py --dry-run   # 只报告
   python3 tools/rename_to_fnhub.py --check     # 改完核对残留
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

OLD_PKG = "fnstyle"
NEW_PKG = "fnhub"

# ---------------------------------------------------------------------------
# ① 主体改名：形态对照表
# ---------------------------------------------------------------------------
FORM_MAP = [
    (r"FnStyle", "FnHub"),
    (r"FNSTYLE", "FNHUB"),
    (r"Fnstyle", "Fnhub"),
    (r"fnstyle", "fnhub"),
]

# ---------------------------------------------------------------------------
# ② 兼容保留清单：这些字符串**必须原样保留**（旧数据/旧系统里已存在）
#
#    · fnstyle_wallpaper / fnstyle-login-bg
#      ⇒ localStorage 键（壁纸、登录页背景）。老板浏览器里已有 ⇒ 改名后读不到。
#    · fnstyle-login-style / fnstyle_wallpaper / fnstyle-
#      ⇒ 注入的 <style> id 前缀，还原脚本靠它识别并删除。
#    · fnstyle.mode / fnstyle.port / fnstyle.title / fnstyle.path / fnstyle.external
#      ⇒ 用户手动配的 Docker labels（docker run -l fnstyle.port=5244）。
#        老板已发布的容器带旧标签 ⇒ 新标签读不到 ⇒ 必须双读。
#
# ★ v1.2.54 方案 B：`fnstyle-login.js` / `fnstyle-runtime.js` **移出**本清单
#   —— 注入脚本名彻底改名。
#   ⚠️ 但**卸载还原链**（cmd/restore_system.py / cmd/restore_deferred.sh /
#     cmd/uninstall_callback）里仍须出现旧名 ⇒ 那是「认旧名做中和」，
#     不是「保留旧标识做注入」，性质不同。
#     ⇒ 还原链文件不走本脚本的替换（见 KEEP_LEGACY_REFERENCES）。
# ---------------------------------------------------------------------------
COMPAT_TOKENS = [
    "fnstyle-login-style",
    "fnstyle_wallpaper",
    "fnstyle-login-bg",
    "fnstyle.mode",
    "fnstyle.port",
    "fnstyle.title",
    "fnstyle.path",
    "fnstyle.external",
    "__fnstyleDisabled",
    "__FNSTYLE_RESTORED_NOOP__",
]

# ★★ v1.2.54 方案 B：卸载还原链**必须继续认旧名**
#   （老板系统里已写入旧文件 + 旧版 zip 里也有旧条目 ⇒ 不认就卸不干净）
#   ⇒ 这些文件里的旧脚本名一律保留，不参与替换。
KEEP_LEGACY_REFERENCES = (
    "cmd/restore_system.py",
    "cmd/restore_deferred.sh",
    "cmd/uninstall_callback",
    "cmd/uninstall_init",
)

# ---------------------------------------------------------------------------
# ②bis ★★ 仓库地址保护：`xandy0209/FnHub` 是 **GitHub 仓库名**，不是软件标识
#    ⇒ 本脚本改的是「软件标识」，**仓库地址不由本脚本碰**
#    ⇒ 仓库地址必须原样保留
#
# ★ v1.2.55：仓库名本身已由**另一个脚本**（tools/rename_repo_to_fnhub.py）
#   从 Fnstyle 改成 FnHub ⇒ 本清单同步更新为新名。
#   ⚠️ 语义没变：**仓库地址仍然不由「软件改名」脚本碰**
#      （仓库地址与软件标识是两码事 —— 软件标识改的是包名/网关前缀/数据目录）。
# ---------------------------------------------------------------------------
REPO_TOKENS = [
    "xandy0209/FnHub",
]

# ---------------------------------------------------------------------------
# 文件类型白名单（要改的）
# ---------------------------------------------------------------------------
SCAN_EXT = (".py", ".sh", ".cgi", ".html", ".json", ".js", ".css")
SKIP_DIRS = {".git", ".workbuddy", "__pycache__", ".preview-data", "tools"}

# ★★ v1.2.53：无扩展名但**必须**改名的文件（第一版按扩展名白名单 ⇒ 全漏）
#   · cmd/ 下的 fnOS 生命周期脚本（包名 / 环境变量 / seed 路径 / guard 目录）
#   · config/ 下的 data-share share 名与运行账号
#   · app/ui/config（桌面入口权威配置：gatewaySocket / gatewayPrefix / url）
EXTRA_SCAN = (
    "cmd/main",
    "cmd/install_callback",
    "cmd/uninstall_callback",
    "cmd/upgrade_callback",
    "cmd/config_callback",
    "cmd/config_init",
    "cmd/install_init",
    "cmd/uninstall_init",
    "cmd/upgrade_init",
    "config/resource",
    "config/privilege",
    "app/ui/config",
    "manifest",
)

# 特殊文件（文件名本身含 fnstyle）⇒ 也要改名
RENAME_FILES = {
    "app/ui/fnstyle_server.py": "app/ui/fnhub_server.py",
    "app/seed/fnstyle.json": "app/seed/fnhub.json",
    # ★ v1.2.54 方案 B：注入脚本源文件名**也改名**
    #   （源名 == 注入名 == fnhub-*，三者一致）
    "app/ui/static/js/fnstyle-runtime.js": "app/ui/static/js/fnhub-runtime.js",
    "app/ui/static/js/fnstyle-login.js": "app/ui/static/js/fnhub-login.js",
}

# ★★ v1.2.53 → v1.2.54：注入脚本源文件名**已改为新名**（方案 B）
#   v1.2.53 时刻意保留旧名（源名 == 注入名 == fnstyle-*），
#   因为旧名已在老板系统里且 index.html 仍在引用。
#   ★ v1.2.54 方案 B 走彻底路线：
#     ① 源名 → fnhub-*.js
#     ② 注入名 → fnhub-*.js
#     ③ apply 时**剥离旧标签 + 删除旧文件**（www / tow / www.zip 三处）
#   ⇒ KEEP_OLD_NAME 现在为空。
KEEP_OLD_NAME = ()


def iter_files():
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, ROOT)
            if rel in ("version.json",):
                continue
            if rel in EXTRA_SCAN or rel.endswith(SCAN_EXT):
                yield p, rel


def apply_text(text, rel=None):
    """对文本做主体改名；命中兼容清单的片段**保护不改**。

    做法：先把兼容片段换成占位符，改完再还原。

    ★ v1.2.54：卸载还原链文件（KEEP_LEGACY_REFERENCES）里的
      旧脚本名**必须原样保留**（认旧名做中和）⇒ 这些文件整份跳过替换。
    """
    if rel in KEEP_LEGACY_REFERENCES:
        return text

    protected = {}

    def protect(m):
        key = "\x00P%d\x00" % len(protected)
        protected[key] = m.group(0)
        return key

    for tok in COMPAT_TOKENS + REPO_TOKENS:
        text = re.sub(re.escape(tok), protect, text)

    for old, new in FORM_MAP:
        text = text.replace(old, new)

    for key, val in protected.items():
        text = text.replace(key, val)
    return text


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "--dry-run"

    if mode == "--check":
        return check()

    total_files = 0
    total_hits = 0
    for p, rel in iter_files():
        raw = open(p, encoding="utf-8").read()
        new = apply_text(raw, rel)
        if new == raw:
            continue
        n = sum(raw.count(o) for o, _ in FORM_MAP)
        total_files += 1
        total_hits += n
        if mode == "--apply":
            open(p, "w", encoding="utf-8").write(new)
            print("  改 %-52s %d 处" % (rel, n))
        else:
            print("  [dry] %-48s %d 处" % (rel, n))

    print("\n%s：%d 个文件、%d 处"
          % ("已改名" if mode == "--apply" else "待改名", total_files, total_hits))

    if mode == "--apply":
        print("\n--- 重命名文件 ---")
        for old, new in RENAME_FILES.items():
            op = os.path.join(ROOT, old)
            np = os.path.join(ROOT, new)
            if os.path.exists(op):
                if os.path.exists(np):
                    os.remove(op)
                    print("  ⚠️ 目标已存在，删除源: %s" % old)
                else:
                    os.rename(op, np)
                    print("  ✅ %s → %s" % (old, new))
    return 0


def check():
    """核对：主体改名是否彻底、兼容清单是否完好。"""
    print("=== ① 主体残留检查（应只剩下兼容清单里的）===")
    left = {}
    for p, rel in iter_files():
        raw = open(p, encoding="utf-8").read()
        # 去掉兼容片段后再找残留
        probe = raw
        for tok in COMPAT_TOKENS + REPO_TOKENS:
            probe = probe.replace(tok, "")
        n = 0
        for old, _ in FORM_MAP:
            n += probe.count(old)
        if n:
            left[rel] = n
    if left:
        for rel, n in sorted(left.items(), key=lambda x: -x[1]):
            print("  ❌ %-50s %d 处" % (rel, n))
        print("\n合计残留 %d 处 ⇒ 需人工核对" % sum(left.values()))
    else:
        print("  ✅ 无残留")

    print("\n=== ② 兼容清单完整性 ===")
    all_text = ""
    for p, rel in iter_files():
        try:
            all_text += open(p, encoding="utf-8").read()
        except Exception:
            pass
    for tok in COMPAT_TOKENS:
        cnt = all_text.count(tok)
        flag = "✅" if cnt > 0 else "❌ 丢失！"
        print("  %s %-32s %d 处" % (flag, tok, cnt))

    print("\n=== ③ 新标识就位检查 ===")
    for tok in ("fnhub", "FnHub", "FNHUB"):
        cnt = all_text.count(tok)
        print("  %s %-10s %d 处" % ("✅" if cnt > 0 else "❌", tok, cnt))

    print("\n=== ④ 文件名检查 ===")
    for old, new in RENAME_FILES.items():
        print("  %s 旧名已消失: %s" % ("✅" if not os.path.exists(os.path.join(ROOT, old)) else "❌", old))
        print("  %s 新名已存在: %s" % ("✅" if os.path.exists(os.path.join(ROOT, new)) else "❌", new))
    for keep in KEEP_OLD_NAME:
        print("  %s 刻意保留旧名: %s" % ("✅" if os.path.exists(os.path.join(ROOT, keep)) else "❌", keep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
