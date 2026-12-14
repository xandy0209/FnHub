#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FnHub —— 系统清理模块（系统工具 → 系统清理卡片）

能力：对飞牛 NAS 上的各类垃圾做**分类扫描**，按风险分级**逐项勾选**后清理。

设计依据（对齐 CowButler v1.0.5x 的成熟做法，本项目约束下裁剪）：
  1. **扫描只读 / 执行才写** —— scan API 不碰写操作，execute API 才删。
  2. **风险判定在服务端** —— default_checked 由本模块按 risk 置位。
     => 绕过 UI 直接调 API 也删不掉高风险项。
  3. **逐类串行扫描** —— 单类失败不影响整体；每类有独立超时。
  4. **勾选键 = category + path** —— 同路径不同类别互不干扰。
  5. **默认只勾 safe** —— risk 只有 safe / caution 两级。

四大清理分组（对应老板点名的四类）：
  A. 应用清理残留  —— 已卸载应用留下的空壳与数据包
  B. AI 工具操作残留 —— 助手在 NAS 上留下的临时文件/缓存
  C. Docker 残留垃圾  —— 悬空镜像/卷/构建缓存/容器日志/已停止容器
  D. 系统相关垃圾   —— 系统日志/临时文件/崩溃转储/旧安装包等

⚠️ 安全铁律（照 ops 规则 39 事故教训）：
  - **禁止「遍历全盘删同名目录」** => 判占用必须按应用名跨全部 @app* 扫 /proc/*/exe。
  - **删除目标必须逐个列出、白名单化**，禁止模式化 rm -rf。
  - **保护路径黑名单**（/var/apps 本体、当前应用自身、@appshare 正常数据）。
"""

import json
import os
import re
import shutil
import subprocess
import time

APP_NAME = "fnhub"
PKG = "fnhub"

# ---------------------------------------------------------------------------
# 分组定义（前端按 group 分组展示；后端按 kind 扫描）
#
# ★ 分类只用两个维度：group（展示分组）+ kind（扫描类别）。
#   勾选键 = kind + path（同 kind 不同 path 独立）。
# ---------------------------------------------------------------------------
GROUPS = [
    {"key": "app", "title": "应用清理残留", "icon": "📦"},
    # ⚠️ v1.2.35：**AI 工具操作残留**分组已移除（老板需求：去掉该清理分类）。
    #    ⇒ 对应的 4 个 kind（ai_probe_dir / ai_probe_fpk / ai_tmp_out /
    #      ai_shell_scratch）也一并从 KINDS / KIND_ORDER / SCANNERS /
    #      KIND_TIMEOUT 中摘掉 ⇒ 标签页不再出现，扫描不再产出该类项。
    #    ★ 扫描器函数（scan_ai_residue 等）**保留定义但不调用**：
    #      万一将来要恢复，只要把 4 个 kind 加回 KIND_ORDER 即可，
    #      且能立刻确认当时的行为没变（比重新实现安全）。
    {"key": "docker", "title": "Docker 残留垃圾", "icon": "🐳"},
    {"key": "system", "title": "系统相关垃圾", "icon": "🧹"},
]

# kind -> (group, 中文标签, 风险等级)
# 风险等级：
#   safe     —— 可放心清理，默认勾选
#   caution  —— 需人工判断，**默认不勾**（前端只给 safe 默认勾）
KINDS = {
    # ---- A 应用清理残留 ----
    "app_meta_shell": ("app", "应用元数据空壳", "safe"),
    "app_data_residue": ("app", "应用数据残留", "caution"),
    "app_conf_residue": ("app", "应用配置残留", "caution"),
    "app_home_residue": ("app", "应用主页残留", "caution"),
    "appcenter_download": ("app", "安装包解包残留", "safe"),
    "appcenter_upload": ("app", "安装上传统计残留", "safe"),
    "app_shares_orphan": ("app", "应用数据共享孤儿", "caution"),
    # ★ v1.2.32：宿主侧卸载残留（@appconf 有而 @appcenter 无 ⇒ 已卸载）
    "app_host_conf_residue": ("app", "宿主配置残留", "safe"),
    # ⚠️ v1.2.35：AI 组 4 个 kind 已移除（老板需求：去掉该清理分类）
    #    —— ai_probe_dir / ai_probe_fpk / ai_tmp_out / ai_shell_scratch
    #    ⇒ 不在 KINDS 里 ⇒ 扫描不产出、api_kinds 不返回、
    #      执行期 _path_allowed 也永不会被问到这 4 类。
    # ---- C Docker 残留垃圾 ----
    "docker_dangling_image": ("docker", "悬空镜像", "safe"),
    "docker_dangling_volume": ("docker", "悬空数据卷", "caution"),
    "docker_build_cache": ("docker", "构建缓存", "safe"),
    "docker_stopped": ("docker", "已停止容器", "caution"),
    "docker_logs": ("docker", "容器日志文件", "safe"),
    "docker_dead_dirs": ("docker", "Docker 空壳目录", "safe"),
    # ---- D 系统相关垃圾 ----
    "sys_tmp_old": ("system", "系统临时文件", "safe"),
    "sys_log_old": ("system", "系统旧日志", "safe"),
    "sys_coredump": ("system", "崩溃转储", "safe"),
    "sys_var_tmp": ("system", "/var/tmp 临时文件", "safe"),
    "sys_fpk_old": ("system", "旧版 fpk 安装包", "safe"),
    "sys_var_log_old": ("system", "系统服务日志", "caution"),
    # ★ v1.2.32：实机侦察补上的四类（宿主真实路径，此前完全未覆盖）
    "sys_trim_log": ("system", "fnOS 服务日志", "safe"),
    "sys_pkg_cache": ("system", "软件包缓存", "safe"),
    "sys_man_cache": ("system", "手册页缓存", "safe"),
    "sys_app_log_rotate": ("system", "应用日志轮转", "safe"),
}

KIND_ORDER = [
    "app_meta_shell", "app_data_residue", "app_conf_residue", "app_home_residue",
    "appcenter_download", "appcenter_upload", "app_shares_orphan",
    "app_host_conf_residue",
    # ⚠️ v1.2.35：AI 组 4 个 kind 已移除（老板需求：去掉该清理分类）
    "docker_dangling_image", "docker_dangling_volume", "docker_build_cache",
    "docker_stopped", "docker_logs", "docker_dead_dirs",
    "sys_tmp_old", "sys_log_old", "sys_coredump", "sys_var_tmp",
    "sys_fpk_old", "sys_var_log_old",
    "sys_trim_log", "sys_pkg_cache", "sys_man_cache", "sys_app_log_rotate",
]

# ---------------------------------------------------------------------------
# 保护路径（**永不删除**）—— 硬红线
#
# ⚠️ ops 规则 39 事故：2026-11-30 清理脚本把老板 5 个官方应用真身删了，
#    进程 exe 变 (deleted) => NAS 重启全挂。
# ⇒ 下列路径前缀一律不作为删除目标。
# ---------------------------------------------------------------------------
PROTECTED_PREFIXES = [
    "/var/apps",
    "/usr/local/apps/@appcenter",
    "/usr/local/apps/@appconf",
    "/usr/local/apps/@apphome",
    "/usr/local/apps/@appdata",
    "/usr/local/apps/@appmeta",
    "/usr/local/apps/@apptemp",
    "/usr/trim",
    "/etc",
    "/usr/bin",
    "/usr/sbin",
    "/bin",
    "/sbin",
    "/lib",
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/boot",
    "/root/.ssh",
]

# 自己的名字（无论在哪都保护）
SELF_NAMES = {PKG, PKG + "-dk-" + "x"}

# ---------------------------------------------------------------------------
# fnOS 系统约定目录（**永不删除**，任何 kind 都一样）
#
# ⚠️ 实机事故（2026-12-10 部署验证）：`.@#local` 是 fnOS 自己在
#    /volN/<用户>/ 下建的本地目录（实测 drwx------ root root），
#    原实现「凡 `.` 开头目录都算助手探针残留」⇒ 把它标成 safe +
#    默认勾选 ⇒ 用户一勾就删掉 fnOS 自己的目录。
# ⇒ 这类**系统约定名**进黑名单，任何 kind 都不许列为删除目标。
# ---------------------------------------------------------------------------
FNOS_RESERVED_HIDDEN = {
    ".@#local",
    ".@",
    ".@recycle",
    ".@trash",
    ".@apphome",
    ".@appdata",
}

# ---------------------------------------------------------------------------
# 助手探针目录**命名白名单**（路径形态白名单 ⇒ 比黑名单关键）
#
# ⚠️ 教训同 D1：判定「是不是我的残留」必须靠**形态白名单**，
#    不能靠「同目录下 + 隐藏目录」这种宽口径 ⇒ 宁可漏报也不误删。
# ---------------------------------------------------------------------------
AI_PROBE_DIR_PATTERN = re.compile(
    r"^\.(nas-probe|fnprobe|fn-style-probe|workbuddy-probe|agent-probe|probe)"
    r"[\w.-]*$",
    re.I,
)


def _is_ai_probe_dir_name(name):
    """目录名是否属于助手探针目录白名单。"""
    if not name:
        return False
    if name in FNOS_RESERVED_HIDDEN:
        return False
    return bool(AI_PROBE_DIR_PATTERN.match(name))

# 这些 @appshare 子目录是**应用正常数据**，绝不能当垃圾
SHARES_KEEP_SUBPATHS = ("fnhub",)

# 扫描时默认排除的路径片段（任何 item 的 path 含之则跳过）
DEFAULT_EXCLUDES = [
    "/docker/containers",
    "/docker/volumes",
    "/docker/image",
    "/docker/overlay2",
    "/docker/network",
    "/docker/buildkit",
    "/docker/plugins",
    "/docker/runtimes",
    "/docker/swarm",
    "/docker/tmp",
]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def run_cmd(cmd, timeout=6):
    """执行命令，返回 (rc, stdout, stderr)。不抛异常。"""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except FileNotFoundError:
        return 127, "", "命令不存在: %s" % (cmd[0] if cmd else "?")
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时(%ss)" % timeout
    except Exception as e:  # pragma: no cover
        return 1, "", str(e)


def _is_self_app_basename(base):
    """basename 是否是**自家应用/壳**的目录名（用于「自身永不可删」判定）。

    ★★★ v1.2.37 修复（实机事故：「4 项未能清理：appcenter_download 受保护路径」）：
       原实现是 `base.startswith(PKG + "-dk-")` ⇒ **前缀匹配过宽** ⇒
       把 appcenter-downloads 里的**解包残留目录**也当成了「自家壳」而保护：

           /vol1/appcenter-downloads/fnhub-dk-openlist-1.2.36-tpk
                                  ^^^^^^^^^^^^^^^^^^^ 前缀命中 ⇒ 被保护

       ⇒ 后果：appcenter_download 这一类**扫描得到、列表里看得见、执行必被拒**。
       （与 v1.2.36 的「豁免没贯穿删除器」同属「看得见却删不掉」家族。）

       ⇒ 修正：自家壳的**目录名必须精确等于包名**（fnhub-dk-openlist），
         不能带版本/后缀尾巴（-1.2.36-tpk / _1.2.36_all-tpk …）。
         ★ 判定拆成两段：
           ① base == PKG（主应用本体）
           ② base 以 `fnhub-dk-` 开头**且**尾部不是「版本/后缀形态」
              （即 basename 里 `fnhub-dk-` 之后的部分**不含** `-<数字>` 或 `_`）
         ⇒ 放行 fnhub-dk-openlist-1.2.36-tpk（尾部带 -1.2.36）
         ⇒ 保住 fnhub-dk-openlist（尾部是纯名字）
    """
    if not base:
        return False
    if base in SELF_NAMES:
        return True
    if base == PKG:
        return True
    if base.startswith(PKG + "-dk-"):
        tail = base[len(PKG) + len("-dk-"):]
        if not tail:
            return False
        # ★ 尾部若带版本/构建后缀（-1.2.36 / _1.2.36_all / -1.2.36-tpk）⇒ 不是壳目录名
        if re.search(r"[-_]\d", tail):
            return False
        return True
    return False


def is_protected(path):
    """该路径是否受保护（永不删除）。"""
    if not path:
        return True
    # ⚠️ 路径穿越：必须在归一化**之前**判。
    #    否则 abspath() 会把 `..` 消掉，穿越检查形同虚设。
    if ".." in str(path).split("/"):
        return True
    try:
        ap = os.path.abspath(path)
    except Exception:
        return True
    if not ap or ap == "/":
        return True
    for p in PROTECTED_PREFIXES:
        if ap == p or ap.startswith(p + "/"):
            return True
    base = os.path.basename(ap)
    if _is_self_app_basename(base):
        return True
    # ⚠️ fnOS 系统约定目录（.@#local 等）⇒ 任何 kind 都不得当删除目标
    if base in FNOS_RESERVED_HIDDEN:
        return True
    return False


# ---------------------------------------------------------------------------
# ★ v1.2.32：**按 kind 的保护豁免**
#
# ⚠️ 为什么需要：某些新类别的目标路径**本来就落在 PROTECTED_PREFIXES 里**：
#   - /usr/trim/logs/        → "/usr/trim" 在保护名单里（fnOS 本体资源）
#   - /usr/local/apps/@appconf/ → 宿主应用本体所在，在保护名单里
#   - /var/cache/apt/        → "/var" 不在保护名单，但 /etc 等在
#
# ⇒ 这些类必须能删「精确指定的单个文件/目录」，但**不能**放宽全局红线。
# ⇒ 做法：**不改 is_protected**（它仍是全局红线），
#    而是加一个「该 kind 下这个 path 是否豁免保护」的判定，
#    且**必须同时**通过 _path_allowed() 的形态白名单（双保险）。
# ---------------------------------------------------------------------------

# ★ 宿主应用根路径抽成常量 ⇒ 探针可在沙箱里替换。
HOST_APP_ROOT = "/usr/local/apps"

# ★★ 豁免前缀 → 允许的最大**层级深度**（相对前缀）。
#   0 = 只能是前缀下的一个文件/目录（如 /usr/trim/logs/x.log）
#   1 = 允许一层子目录（如 /var/cache/apt/archives/x.deb、/var/cache/man/pt_BR/index.db）
# ⇒ 层级上限是第二道保险：即使前缀被误放宽，也删不到更深的东西。
KIND_PROTECT_EXEMPT = {
    # kind -> (允许的路径前缀元组, 最大层级深度)
    "sys_trim_log": (("/usr/trim/logs/",), 0),
    "sys_pkg_cache": (("/var/cache/apt/",), 1),
    "sys_man_cache": (("/var/cache/man/",), 1),
    "sys_app_log_rotate": (("/var/log/apps/",), 0),
    "app_host_conf_residue": (
        (HOST_APP_ROOT + "/@appconf/",
         HOST_APP_ROOT + "/@apphome/",
         HOST_APP_ROOT + "/@apptemp/"), 0),
}


def is_protected_for_kind(path, kind):
    """该 path 在**这个 kind** 下是否受保护。

    ★ is_protected() 是全局红线（任何 kind 都不得删）。
    ★ 本函数只对**明确列在 KIND_PROTECT_EXEMPT 里**的 kind 开一个精确豁免口，
      且豁免范围限定在「具体前缀 + 有限层级」⇒ 不会把红线整体打开。
    ★ 豁免也不绕过形态校验：_path_allowed() 仍会独立把关（第三道）。

    ★★★ v1.2.36 补强（实机事故：「扫描得到但执行必被拒」）：
       原实现走豁免前缀时**直接 return False**，⇒ 跳过了 is_protected() 里的
       **绝对红线**（SELF_NAMES 自身目录 / FNOS_RESERVED_HIDDEN fnOS 约定目录）。
       ⇒ 一旦把删除器改成用本函数判定，就等于给「删掉 fnhub 自身目录」
         「删掉 .@#local」开了口子。
       ⇒ 修正：**绝对红线永不可豁免**，豁免只针对「路径前缀红线」这一类。
    """
    entry = KIND_PROTECT_EXEMPT.get(kind)
    if not entry:
        return is_protected(path)

    # ★★★ 绝对红线（永不可豁免）—— 与路径前缀无关的三条：
    #   ① 路径穿越
    #   ② 自身目录（SELF_NAMES：fnhub / fnhub-dk-*）
    #   ③ fnOS 系统约定目录（FNOS_RESERVED_HIDDEN：.@#local / .@trash …）
    # ⇒ 先独立判这三条，再谈前缀豁免。
    if not path:
        return True
    seg = str(path).split("/")
    if ".." in seg:
        return True
    try:
        ap = os.path.abspath(path)
    except Exception:
        return True
    if not ap or ap == "/":
        return True
    base = os.path.basename(ap)
    if _is_self_app_basename(base):
        return True
    if base in FNOS_RESERVED_HIDDEN:
        return True

    prefixes, max_depth = entry
    for p in prefixes:
        if path.startswith(p):
            rest = path[len(p):]
            if not rest:
                return True
            # ★ 层级不得超过该 kind 的上限
            depth = rest.count("/")
            if depth > max_depth:
                return True
            return False
    return is_protected(path)


def dir_size(path, max_files=20000):
    """目录体积（字节）。带文件数上限，避免大目录拖死扫描。"""
    total = 0
    n = 0
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        for f in files:
            try:
                st = os.lstat(os.path.join(root, f))
                total += st.st_size
            except OSError:
                continue
            n += 1
            if n >= max_files:
                return total, n, True
    return total, n, False


def human_size(n):
    """字节 -> 人类可读。"""
    try:
        n = float(n or 0)
    except Exception:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    if i == 0:
        return "%d %s" % (int(n), units[i])
    return "%.1f %s" % (n, units[i])


def list_volumes():
    """列出 fnOS 存储池挂载点（/volN）。

    ⚠️ 必须以 /proc/mounts 的**挂载点**为准，不能 glob 扫 /vol[0-9]*：
    系统盘在磁盘根下也有 /vol00 普通目录，glob 会把它当存储池收进来
    （ops 规则 78）。另排除 vol00 与只读挂载。
    """
    out = []
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 4:
                    continue
                mp = parts[1].replace("\\040", " ")
                if not re.match(r"^/vol[1-9][0-9]*$", mp):
                    continue
                opts = parts[3]
                if "ro" in opts.split(","):
                    continue
                if mp not in out:
                    out.append(mp)
    except Exception:
        # 兜底（非 Linux / 读不到 mounts）
        for p in sorted(glob_volumes()):
            out.append(p)
    return sorted(out)


def glob_volumes():
    """兜底：glob 扫 /volN（排除 vol00）。"""
    import glob as _g
    out = []
    for p in _g.glob("/vol[0-9]*"):
        b = os.path.basename(p)
        if b == "vol00":
            continue
        if os.path.isdir(p):
            out.append(p)
    return out


def list_installed_apps():
    """列出已安装应用名集合（用于判「残留」）。

    数据源：/var/apps/<name> 目录（即 fnOS 应用中心的安装清单）。
    ⚠️ 软链矩阵：/var/apps/<app>/ 下各子目录是指向 @app* 的软链，
       os.path.isdir 对未解的软链可能返回 False ⇒ 这里只取**名字**，
       存在性用 os.path.exists 判断（exists 会跟随软链）。
    """
    names = set()
    try:
        for n in os.listdir("/var/apps"):
            if n.startswith("."):
                continue
            if os.path.exists(os.path.join("/var/apps", n)):
                names.add(n)
    except Exception:
        pass
    return names


def proc_exe_apps():
    """从 /proc/*/exe 反查「正在被进程占用」的应用名集合。

    ⚠️ ops 规则 39/ops 70 教训：判目录是否被占用**不能只看一个位置**
       （trim.docs 的 docservice / FileConverter 进程 exe 在 @appmeta）
       ⇒ 必须跨全部 @app* 位置查，且**按应用名**匹配。
    ⚠️ 本模块以 root 运行，能读到别人进程的 exe。
    """
    used = set()
    bases = ("/usr/local/apps/@appcenter", "/usr/local/apps/@appconf",
             "/usr/local/apps/@apphome", "/usr/local/apps/@appdata",
             "/usr/local/apps/@appmeta", "/usr/local/apps/@apptemp",
             "/vol1/@appmeta", "/vol1/@appdata")
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                exe = os.readlink("/proc/%s/exe" % pid)
            except OSError:
                continue
            if not exe or "(deleted)" in exe:
                continue
            for b in bases:
                if exe.startswith(b + "/"):
                    rest = exe[len(b) + 1:]
                    nm = rest.split("/")[0]
                    if nm:
                        used.add(nm)
                    break
    except Exception:
        pass
    return used


# ---------------------------------------------------------------------------
# 扫描器 —— 四大分组
#
# 每个扫描器返回 items 列表，item 结构：
#   {path, label, kind, size, size_text, risk, risk_note, default_checked, detail}
#
# ⚠️ 所有扫描器都必须：
#   - 只读，不写不删
#   - 逐个路径判定保护（is_protected）
#   - 跳过「仍被进程占用」的应用
#   - 单类失败返回空列表而不抛异常
# ---------------------------------------------------------------------------
def _mk_item(kind, path, label, size, risk, note="", detail="", checked=None):
    """构造一个扫描结果项。"""
    if risk not in ("safe", "caution"):
        risk = "caution"
    if checked is None:
        checked = (risk == "safe")
    return {
        "path": path,
        "label": label,
        "kind": kind,
        "size": int(size or 0),
        "size_text": human_size(size),
        "risk": risk,
        "risk_note": note,
        # ★ default_checked 由服务端按 risk 决定 ⇒ 前端无权放开高风险项
        "default_checked": bool(checked),
        "detail": detail,
    }


def scan_app_residue():
    """A 组：应用清理残留。

    扫已卸载应用留下的 @app* 空壳与 appcenter-downloads/upload 目录。
    ⚠️ 判「已卸载」= 不在 /var/apps 里 **且** 不被任何进程占用。
    """
    items = []
    installed = list_installed_apps()
    busy = proc_exe_apps()

    # --- @appmeta 空壳（应用中心元数据，卸载后常留）---
    for vol in list_volumes():
        meta = os.path.join(vol, "@appmeta")
        if not os.path.isdir(meta):
            continue
        try:
            entries = os.listdir(meta)
        except OSError:
            continue
        for name in entries:
            if name.startswith("."):
                continue
            p = os.path.join(meta, name)
            if is_protected(p):
                continue
            if name in installed or name in busy:
                continue
            sz, _, _ = dir_size(p, max_files=2000)
            items.append(_mk_item(
                "app_meta_shell", p, "应用元数据空壳 · %s" % name, sz, "safe",
                note="已卸载应用留下的元数据目录",
                detail="目录 %s" % p,
            ))

    # --- appcenter-downloads 里的解包残留 + upload 时间戳目录 ---
    for vol in list_volumes():
        dl = os.path.join(vol, "appcenter-downloads")
        if not os.path.isdir(dl):
            continue
        try:
            entries = sorted(os.listdir(dl))
        except OSError:
            continue
        for name in entries:
            if name.startswith("."):
                continue
            p = os.path.join(dl, name)
            if not os.path.isdir(p):
                continue
            if name == "upload":
                # upload/ 下是每次上传生成的空目录
                try:
                    subs = sorted(os.listdir(p))
                except OSError:
                    continue
                for s in subs:
                    sp = os.path.join(p, s)
                    if is_protected(sp):
                        continue
                    sz, _, _ = dir_size(sp, max_files=500)
                    items.append(_mk_item(
                        "appcenter_upload", sp, "安装上传统计残留 · %s" % s, sz, "safe",
                        note="上传/删除操作留下的空目录",
                        detail="目录 %s" % sp,
                    ))
                continue
            # <pkg>-<ver>-tpk 解包目录
            sz, _, _ = dir_size(p, max_files=5000)
            items.append(_mk_item(
                "appcenter_download", p, "安装包解包残留 · %s" % name, sz, "safe",
                note="应用中心安装时解包产生，可安全删除",
                detail="目录 %s" % p,
            ))
    return items


def scan_ai_residue():
    """B 组：AI 工具操作残留。

    范围：助手（阿策）在 NAS 上留下的探针目录、探针 fpk、临时输出、脚本草稿。
    ⚠️ **绝不碰**助手的正式安装目录与用户数据（@appshare/fnhub 下的 deskdata 等）。

    ⚠️⚠️ **v1.2.35 已下线**（老板需求：去掉「AI 工具操作残留」清理分类）。
    #   该 kind 已从 KINDS / KIND_ORDER / SCANNERS 中移除 ⇒ 本函数**永不调用**。
    #   ★ 代码保留是为了「将来要恢复时行为完全不变」，但**必须显式下线**：
    #     这里的 ai_probe_dir / ai_probe_fpk / ai_tmp_out 已不在 KINDS 里，
    #     一旦误接线，产出的项会因 kind 未知而无法执行（静默失效）。
    #   ⇒ 保留定义 + 加守卫（直接返回空），万一被误调用也**不会产出无效项**。
    """
    return []
    # ↓↓↓ 以下为保留的历史实现（已下线，不可达）↓↓↓
    items = []
    # 1) 探针临时目录（.nas-probe 等）与探针 fpk
    for vol in list_volumes():
        try:
            users = sorted(os.listdir(vol))
        except OSError:
            continue
        for u in users:
            up = os.path.join(vol, u)
            if not os.path.isdir(up):
                continue
            # 隐藏目录（探针约定以 . 开头）
            try:
                entries = sorted(os.listdir(up))
            except OSError:
                continue
            for name in entries:
                if not name.startswith("."):
                    continue
                # ⚠️★★ 必须是**命名白名单**：不能「凡 `.` 开头就算探针残留」。
                #    实机事故：`.@#local` 是 fnOS 自己的目录，原实现会把它
                #    标成 safe + 默认勾选 ⇒ 一勾就删掉系统目录。
                if not _is_ai_probe_dir_name(name):
                    continue
                p = os.path.join(up, name)
                if is_protected(p):
                    continue
                sz, _, _ = dir_size(p, max_files=3000)
                items.append(_mk_item(
                    "ai_probe_dir", p, "助手探针临时目录 · %s/%s" % (u, name), sz, "safe",
                    note="助手验证 NAS 功能时留下的临时目录",
                    detail="目录 %s" % p,
                ))
            # 助手留下的 fpk 包（fnhub_*.fpk / probe*.fpk）
            try:
                files = sorted(os.listdir(up))
            except OSError:
                continue
            for f in files:
                if not f.endswith(".fpk"):
                    continue
                low = f.lower()
                if not (low.startswith("fnhub") or "probe" in low):
                    continue
                p = os.path.join(up, f)
                if is_protected(p):
                    continue
                try:
                    sz = os.path.getsize(p)
                except OSError:
                    continue
                items.append(_mk_item(
                    "ai_probe_fpk", p, "助手安装包 · %s/%s" % (u, f), sz, "safe",
                    note="助手安装验证留下的安装包",
                    detail="文件 %s" % p,
                ))

    # 2) 助手的临时输出目录（应用自身 var 下的临时区）
    for real in _self_var_roots():
        if not os.path.isdir(real):
            continue
        for sub in ("tmp", "scratch", "out", "work"):
            p = os.path.join(real, sub)
            if not os.path.isdir(p) or is_protected(p):
                continue
            sz, _, _ = dir_size(p, max_files=3000)
            items.append(_mk_item(
                "ai_tmp_out", p, "助手临时输出 · %s" % sub, sz, "safe",
                note="助手运行产生的临时输出目录",
                detail="目录 %s" % p,
            ))
    return items


# ---------------------------------------------------------------------------
# Docker 相关
# ---------------------------------------------------------------------------
def docker_cli():
    """定位 docker 可执行文件（fnOS 上可能是 /usr/local/bin/docker 等）。"""
    cands = ["/usr/local/bin/docker", "/usr/bin/docker", "/usr/sbin/docker",
             "/usr/local/apps/docker/target/bin/docker"]
    for c in cands:
        if os.path.exists(c):
            return c
    p = shutil.which("docker")
    if p:
        return p
    return None


def docker_available():
    cli = docker_cli()
    if not cli:
        return False, "未找到 docker 命令"
    rc, out, err = run_cmd([cli, "version", "--format", "{{.Server.Version}}"], timeout=8)
    if rc != 0:
        return False, "Docker 服务未运行"
    return True, out.strip()


def _parse_docker_size(s):
    """解析 docker 的 Size 输出（'1.2GB' / '512MB' / '0B'）。"""
    s = (s or "").strip().upper()
    m = re.match(r"^([0-9.]+)\s*([A-Z]*)$", s)
    if not m:
        return 0
    try:
        val = float(m.group(1))
    except ValueError:
        return 0
    unit = m.group(2) or "B"
    mul = {"": 1, "B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3,
           "TB": 1024 ** 4}.get(unit, 1)
    return int(val * mul)


def _docker_volume_size(name):
    """取卷的占用体积（docker volume inspect 拿 Mountpoint 后 du）。"""
    rc, out, _ = run_cmd([docker_cli(), "volume", "inspect", name], timeout=10)
    if rc != 0:
        return 0
    try:
        obj = json.loads(out)
        mp = obj[0].get("Mountpoint") if isinstance(obj, list) and obj else ""
    except Exception:
        return 0
    if not mp or not os.path.isdir(mp):
        return 0
    sz, _, _ = dir_size(mp, max_files=3000)
    return sz


def _docker_container_size(cid):
    """取已停止容器的可写层体积（docker inspect GraphDriver）。"""
    rc, out, _ = run_cmd([docker_cli(), "inspect", cid], timeout=10)
    if rc != 0:
        return 0
    try:
        obj = json.loads(out)
        drv = obj[0].get("GraphDriver", {}) if isinstance(obj, list) and obj else {}
        return int(drv.get("Data", {}).get("SizeRw", 0) or 0)
    except Exception:
        return 0


def _parse_buildcache_size(dfv):
    """从 `docker system df -v` 输出里取 Build Cache 总体积。

    ⚠️ `docker system df`（不带 -v）**不算 shared 缓存** ⇒ 数字偏小；
       这里用 -v 的逐条数据求和。
    """
    total = 0
    in_cache = False
    for line in (dfv or "").splitlines():
        if "Build Cache" in line:
            in_cache = True
            continue
        if not in_cache:
            continue
        ls = line.strip()
        if not ls:
            continue
        if ls.startswith(("Shared", "Unique")):
            continue
        parts = ls.split()
        if len(parts) >= 2:
            for tok in reversed(parts):
                v = _parse_docker_size(tok)
                if v > 0:
                    total += v
                    break
    return total


def _scan_docker_dangling_image():
    """C 组：悬空镜像（**独立扫描器**）。

    ⚠️⚠️ 实机教训（2026-12-10，两条）：
    #
    # ① **不能用 `docker images -f dangling=true`**：
    #    dangling=true 的语义是「<none>:<none>」⇒ **有 tag 但没有任何容器使用的镜像
    #    完全不会被命中**（实测加 `-a` 也一样返回空）。
    #    实测样本：`postgres:15`（462MB，Containers=0，业务容器无一使用）
    #      ⇒ 老实现扫不到它 ⇒ 462MB 悬空镜像在页面上根本不出现。
    #    ⇒ 改成：取全量镜像（`images -a --no-trunc`），减去「被任意容器引用」的镜像。
    #
    # ② **必须用镜像 ID 比对，不能只比名字**：
    #    `docker ps` 的 `{{.Image}}` 列会把 `:latest` **省略** ⇒
    #    容器写的是 `apache/kvrocks`，而镜像列表是 `apache/kvrocks:latest`
    #    ⇒ 名字比对不匹配 ⇒ **业务镜像被误判成孤儿镜像**。
    #    实机事故：apache/kvrocks（162MB，业务容器 lunatv-kvrocks 在用）
    #    被扫成「悬空镜像 · apache/kvrocks:latest」。
    #    ⇒ 正解：`docker ps -a --no-trunc` 在 --no-trunc 下给**完整 sha256 镜像 ID**
    #    ⇒ 与镜像列表的 ID 直接比对，零歧义。
    #
    # ⚠️ 判定「被容器引用」必须用 `docker ps -a`（**含已停止容器**）——
    #    已停止容器仍引用着镜像，删了镜像会导致该容器无法启动。
    """
    items = []
    ok, _msg = docker_available()
    if not ok:
        return items

    used_ids = set()
    used_names = set()
    rc_u, out_u, _ = run_cmd([docker_cli(), "ps", "-a", "--no-trunc",
                              "--format", "{{.Image}}"], timeout=15)
    if rc_u == 0:
        for line in out_u.splitlines():
            ref = line.strip()
            if not ref:
                continue
            if ref.startswith("sha256:"):
                used_ids.add(ref.split(":", 1)[1][:12])
            else:
                # 名字形态：同时记下带/不带 tag 两种写法
                used_names.add(ref)
                if ":" not in ref:
                    used_names.add(ref + ":latest")
                else:
                    used_names.add(ref.split(":", 1)[0])

    seen_img = set()
    rc, out, _ = run_cmd([docker_cli(), "images", "-a", "--no-trunc",
                          "--format", "{{.ID}}\t{{.Repository}}\t{{.Tag}}\t{{.Size}}"],
                         timeout=25)
    if rc == 0:
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            iid, repo, tag, size = parts[0], parts[1], parts[2], parts[3]
            # iid 形如 sha256:<64hex> ⇒ 取 12 位短 ID（docker rmi 认）
            short = iid.split(":")[-1][:12]
            if not re.match(r"^[a-z0-9]{6,64}$", short):
                continue
            repo_full = "%s:%s" % (repo, tag)
            is_dangling = (repo == "<none>" or tag == "<none>")
            if not is_dangling:
                # 有 tag：只有**没有任何容器引用**它才算孤儿镜像
                if short in used_ids:
                    continue
                if repo_full in used_names:
                    continue
                if repo in used_names:
                    continue
            # 同一镜像多个 tag ⇒ 按 image ID 去重（删一次即全删）
            if short in seen_img:
                continue
            seen_img.add(short)
            sz = _parse_docker_size(size)
            items.append(_mk_item(
                "docker_dangling_image", "image:%s" % short,
                "悬空镜像 · %s" % (short if is_dangling else repo_full),
                sz, "safe",
                note=("无标签的悬空层镜像" if is_dangling
                      else "有标签但没有任何容器使用（孤儿镜像）"),
                detail="镜像 ID %s" % short,
            ))
    return items


def _docker_volume_sizes_batch(names):
    """批量取卷大小：一次 `system df -v` 拿全量 SIZE 列。

    ⚠️⚠️ 实机教训（2026-12-10）：**不能逐个卷 du**。
    #   逐个 `volume inspect` + 对 Mountpoint 做 dir_size(du) ⇒
    #   实机 875 个悬空卷 ⇒ 整段跑不完 ⇒ 30 秒超时 ⇒ **整组 Docker 结果全丢**
    #   （实机事故：errors 里出现 {"kind":"docker_dangling_image","error":"扫描超时"}）。
    #
    # ⇒ 正解：`docker system df -v` 一次输出全部卷的 SIZE（LINKS=0 即悬空），
    #   0.2 秒搞定；个别卷没出现在 df 输出里就退化为 0。
    """
    sizes = {}
    rc, out, _ = run_cmd([docker_cli(), "system", "df", "-v"], timeout=30)
    if rc != 0:
        return sizes
    in_vol = False
    seen_header = False
    for line in out.splitlines():
        if "Local Volumes space usage" in line:
            in_vol = True
            continue
        if in_vol:
            # ⚠️⚠️ 实机坑：`Local Volumes space usage` 后面**有一个空行**
            #    （真实 docker 输出就是这样）⇒ 不能遇空行就 break，
            #    否则一个卷都解析不到（探针曾因此返回空 dict）。
            if not line.strip():
                continue
            if line.startswith("Build cache"):
                break
            parts = line.split()
            # 段标题行：VOLUME NAME  LINKS  SIZE
            if len(parts) >= 2 and parts[0] == "VOLUME":
                seen_header = True
                continue
            if len(parts) >= 3 and parts[1].isdigit():
                sizes[parts[0]] = _parse_docker_size(parts[2])
    return sizes


def _scan_docker_dangling_volume():
    """C 组：悬空数据卷（**独立扫描器**）。

    ⚠️ 这一段曾经是**整组最慢**的：每个卷都 `volume inspect` + 对 Mountpoint 做 du
    ⇒ 实机 875 个悬空卷 ⇒ 跑不完 ⇒ 超时 ⇒ 拖垮同组其它 kind。
    ⇒ 现在大小走 `docker system df -v`（一次拿全量），inspect 批量做。
    """
    items = []
    ok, _msg = docker_available()
    if not ok:
        return items
    rc, out, _ = run_cmd([docker_cli(), "volume", "ls", "-f", "dangling=true",
                          "--format", "{{.Name}}"], timeout=15)
    if rc != 0:
        return items
    names = [n.strip() for n in out.splitlines() if n.strip()]
    if not names:
        return items

    sizes = _docker_volume_sizes_batch(names)

    # ⚠️ 批量 inspect：一次查全部（实测 875 个只要 ~1 秒）；
    #    分批以防命令行过长（ARG_MAX）。
    mountpoints = {}
    BATCH = 120
    for i in range(0, len(names), BATCH):
        chunk = names[i:i + BATCH]
        rc_i, out_i, _ = run_cmd([docker_cli(), "volume", "inspect"] + chunk,
                                 timeout=30)
        if rc_i != 0:
            continue
        try:
            objs = json.loads(out_i)
        except Exception:
            continue
        if not isinstance(objs, list):
            continue
        for o in objs:
            if isinstance(o, dict) and o.get("Name"):
                mountpoints[o["Name"]] = o.get("Mountpoint", "")

    for name in names:
        sz = sizes.get(name, 0)
        mp = mountpoints.get(name, "")
        items.append(_mk_item(
            "docker_dangling_volume", "volume:%s" % name,
            "悬空数据卷 · %s" % name, sz, "caution",
            note="卷内可能有数据，删除后不可恢复",
            detail=("卷名 %s（挂载点 %s）" % (name, mp) if mp
                    else "卷名 %s" % name),
        ))
    return items


def _scan_docker_stopped():
    """C 组：已停止容器（**独立扫描器**）。

    ⚠️ 批量 inspect 取可写层大小（逐个 inspect 慢；实测一批很快）。
    """
    items = []
    ok, _msg = docker_available()
    if not ok:
        return items
    rc, out, _ = run_cmd([docker_cli(), "ps", "-a", "--filter", "status=exited",
                          "--filter", "status=created",
                          "--format", "{{.ID}}\t{{.Names}}\t{{.Status}}"], timeout=15)
    if rc != 0:
        return items
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        rows.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))
    if not rows:
        return items

    # 批量 inspect（一次查全部停止容器）
    sizes = {}
    try:
        rc_i, out_i, _ = run_cmd([docker_cli(), "inspect"] +
                                 [r[0] for r in rows], timeout=30)
        if rc_i == 0:
            objs = json.loads(out_i)
            if isinstance(objs, list):
                for o in objs:
                    if not isinstance(o, dict):
                        continue
                    cid = (o.get("Id") or "")[:12]
                    drv = o.get("GraphDriver", {}) or {}
                    sizes[cid] = int(drv.get("Data", {}).get("SizeRw", 0) or 0)
    except Exception:
        sizes = {}

    for cid, cname, cstat in rows:
        items.append(_mk_item(
            "docker_stopped", "container:%s" % cid,
            "已停止容器 · %s" % cname, sizes.get(cid[:12], 0), "caution",
            note="容器内可能有未导出的数据",
            detail="%s（%s）" % (cname, cstat),
        ))
    return items


def _scan_docker_logs():
    """C 组：容器日志文件（**独立扫描器**）。"""
    items = []
    for vol in list_volumes():
        root = os.path.join(vol, "docker", "containers")
        if not os.path.isdir(root):
            continue
        try:
            cids = os.listdir(root)
        except OSError:
            continue
        for cid in cids:
            lf = os.path.join(root, cid, "%s-json.log" % cid)
            if not os.path.isfile(lf):
                continue
            try:
                sz = os.path.getsize(lf)
            except OSError:
                continue
            if sz <= 0:
                continue
            items.append(_mk_item(
                "docker_logs", lf, "容器日志文件 · %s" % cid[:12], sz, "safe",
                note="容器 stdout/stderr 日志，删除不影响容器运行",
                detail="文件 %s" % lf,
            ))
    return items


def _scan_docker_build_cache():
    """C 组：构建缓存（**独立扫描器**，整体一项）。"""
    items = []
    ok, _msg = docker_available()
    if not ok:
        return items
    rc, out, _ = run_cmd([docker_cli(), "system", "df", "-v"], timeout=25)
    if rc == 0:
        sz = _parse_buildcache_size(out)
        if sz > 0:
            items.append(_mk_item(
                "docker_build_cache", "docker:buildcache",
                "Docker 构建缓存", sz, "safe",
                note="可重建的构建缓存；清理需带 -a 才能回收 shared 缓存",
                detail="docker system df -v 统计值",
            ))
    return items


def scan_docker():
    """C 组：Docker 残留垃圾（**兼容入口**）。

    ★ 只做**只读**探测：列镜像/卷/容器，不执行任何 prune。
    prune 属写操作，统一走 execute 阶段。

    ⚠️ v1.2.26 起：**实际调度走 SCANNERS 里按 kind 拆开的独立扫描器**
    （_scan_docker_dangling_image / _scan_docker_dangling_volume /
      _scan_docker_stopped / _scan_docker_logs / _scan_docker_build_cache）。
    本函数仅保留给老调用方与探针用（返回全部 kind 的合并结果）。
    """
    items = []
    items.extend(_scan_docker_dangling_image())
    items.extend(_scan_docker_dangling_volume())
    items.extend(_scan_docker_stopped())
    items.extend(_scan_docker_logs())
    items.extend(_scan_docker_build_cache())
    return items


# ---------------------------------------------------------------------------
# D 组：系统相关垃圾
# ---------------------------------------------------------------------------
# 临时文件「多少天算旧」
TMP_AGE_DAYS = 7
LOG_AGE_DAYS = 30
FPK_AGE_DAYS = 30


def _age_days(path):
    """路径最后修改时间距今天数（天）。取不到返回 -1。"""
    try:
        st = os.lstat(path)
    except OSError:
        return -1
    return int((time.time() - st.st_mtime) / 86400)


def _scan_old_files_under(root, kind, label_prefix, max_depth=2, max_files=800):
    """列出目录**内部**超过 N 天的普通文件（目录自身不够老时用）。

    ⚠️ 为什么需要这一层：目录的 mtime 只反映「最后一次增删改」，
       一个今天被 touch 过、但里面躺着三个月前文件的目录，
       按「目录 mtime」判定会整个漏掉 ⇒ 垃圾永远清不掉。
    ⇒ 目录整体不够老时，**下钻**把里面的老文件单独列出来。

    限深 2 层 + 限文件数，避免在大目录上卡住。
    """
    out = []
    if not os.path.isdir(root) or os.path.islink(root):
        return out
    base_depth = root.rstrip("/").count("/")
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        if dirpath.count("/") - base_depth >= max_depth:
            dirnames[:] = []
        for f in filenames:
            n += 1
            if n > max_files:
                return out
            p = os.path.join(dirpath, f)
            if is_protected(p):
                continue
            try:
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
            except OSError:
                continue
            age = _age_days(p)
            if age < TMP_AGE_DAYS:
                continue
            try:
                sz = os.path.getsize(p)
            except OSError:
                continue
            out.append(_mk_item(
                kind, p, "%s · %s" % (label_prefix, f), sz, "safe",
                note="超过 %d 天未修改" % TMP_AGE_DAYS,
                detail="%s（%d 天前）" % (p, age),
            ))
    return out


def scan_system():
    """D 组：系统相关垃圾。

    ⚠️ 全部**只读**扫描，且只列具体路径，不做通配批量删除。
    """
    items = []

    # --- /tmp 下超过 N 天的文件 ---
    tmp = "/tmp"
    if os.path.isdir(tmp):
        try:
            names = sorted(os.listdir(tmp))
        except OSError:
            names = []
        for n in names:
            p = os.path.join(tmp, n)
            if is_protected(p):
                continue
            age = _age_days(p)
            try:
                is_dir = os.path.isdir(p) and not os.path.islink(p)
            except OSError:
                is_dir = False
            if age < TMP_AGE_DAYS:
                # 目录自身不够老 ⇒ 下钻找里面的老文件（否则永远清不掉）
                if is_dir:
                    items.extend(_scan_old_files_under(
                        p, "sys_tmp_old", "临时目录内旧文件 · %s" % n))
                continue
            try:
                if is_dir:
                    sz, _, _ = dir_size(p, max_files=2000)
                else:
                    sz = os.path.getsize(p)
            except OSError:
                continue
            items.append(_mk_item(
                "sys_tmp_old", p, "系统临时文件 · %s" % n, sz, "safe",
                note="超过 %d 天未修改的临时文件" % TMP_AGE_DAYS,
                detail="%s（%d 天前）" % (p, age),
            ))

    # --- /var/tmp 下的旧文件 ---
    vtmp = "/var/tmp"
    if os.path.isdir(vtmp):
        try:
            names = sorted(os.listdir(vtmp))
        except OSError:
            names = []
        for n in names:
            p = os.path.join(vtmp, n)
            if is_protected(p):
                continue
            age = _age_days(p)
            try:
                is_dir = os.path.isdir(p) and not os.path.islink(p)
            except OSError:
                is_dir = False
            if age < TMP_AGE_DAYS:
                if is_dir:
                    items.extend(_scan_old_files_under(
                        p, "sys_var_tmp", "/var/tmp 目录内旧文件 · %s" % n))
                continue
            if is_dir:
                # 目录整体够老 ⇒ 整目录一条（体积大、一次清干净）
                sz, _, _ = dir_size(p, max_files=2000)
                items.append(_mk_item(
                    "sys_var_tmp", p, "/var/tmp 旧目录 · %s" % n, sz, "safe",
                    note="超过 %d 天未修改" % TMP_AGE_DAYS,
                    detail="%s（%d 天前）" % (p, age),
                ))
                continue
            try:
                sz = os.path.getsize(p)
            except OSError:
                continue
            items.append(_mk_item(
                "sys_var_tmp", p, "/var/tmp 旧文件 · %s" % n, sz, "safe",
                note="超过 %d 天未修改" % TMP_AGE_DAYS,
                detail="%s（%d 天前）" % (p, age),
            ))

    # --- 崩溃转储 ---
    cdump = "/var/lib/systemd/coredump"
    if os.path.isdir(cdump):
        try:
            names = sorted(os.listdir(cdump))
        except OSError:
            names = []
        for n in names:
            p = os.path.join(cdump, n)
            if is_protected(p):
                continue
            try:
                sz = os.path.getsize(p)
            except OSError:
                continue
            items.append(_mk_item(
                "sys_coredump", p, "崩溃转储 · %s" % n, sz, "safe",
                note="进程崩溃产生的 core dump",
                detail="文件 %s" % p,
            ))

    # --- 旧日志（/var/log 下超过 N 天的普通文件）---
    items.extend(_scan_log_top_old("/var/log"))

    # --- 旧版 fpk 安装包（各卷根与用户目录）---
    for vol in list_volumes():
        roots = [vol] + [os.path.join(vol, u) for u in _list_user_dirs(vol)]
        for root in roots:
            if not os.path.isdir(root):
                continue
            try:
                names = sorted(os.listdir(root))
            except OSError:
                continue
            for n in names:
                if not n.endswith(".fpk"):
                    continue
                p = os.path.join(root, n)
                if is_protected(p):
                    continue
                age = _age_days(p)
                if age < FPK_AGE_DAYS:
                    continue
                try:
                    sz = os.path.getsize(p)
                except OSError:
                    continue
                items.append(_mk_item(
                    "sys_fpk_old", p, "旧版安装包 · %s" % n, sz, "safe",
                    note="超过 %d 天未修改的 fpk 安装包" % FPK_AGE_DAYS,
                    detail="%s（%d 天前）" % (p, age),
                ))
    return items


def _list_user_dirs(vol):
    """列出卷下的普通用户目录（数字名，如 /vol1/1000）。"""
    out = []
    try:
        for n in os.listdir(vol):
            if not n.isdigit():
                continue
            p = os.path.join(vol, n)
            if os.path.isdir(p):
                out.append(n)
    except OSError:
        pass
    return out


# ---------------------------------------------------------------------------
# A 组补充：@appdata / @appconf / @apphome / @appshare 残留
#
# ⚠️ ops 规则 47 / 84.8：卸载残留共 **4 处** = @appmeta / @appconf /
#    @apphome / @appdata，外加 @appshare 的数据目录。
#    判「已卸载」= 不在 /var/apps 且**不被任何进程占用**。
#
# ⚠️ 宿主 `/usr/local/apps/@app*` 是**应用本体**所在（正在运行的应用在那儿有
#    真实数据）⇒ 一律在 PROTECTED_PREFIXES 里，不扫不删。
#    只扫**卷下**的 /volN/@app* （卸载残留真正落的位置）。
# ---------------------------------------------------------------------------
def _pkg_base(pkg):
    """包名归一：fnhub-dk-lunatv-core -> fnhub。"""
    p = (pkg or "").strip()
    if "-dk-" in p:
        return p.split("-dk-", 1)[0]
    return p


def _pkg_installed(pkg, installed, busy):
    """该包名是否**仍在运行/已安装**。

    比对要宽松：@appmeta 目录名是完整包名（fnhub-dk-lunatv-core），
    而 /var/apps 下可能是基础名（fnhub）⇒ 两边都试。
    """
    if not pkg:
        return True
    if pkg in installed or pkg in busy:
        return True
    base = _pkg_base(pkg)
    for s in (installed, busy):
        for name in s:
            if name == base or _pkg_base(name) == base:
                return True
    return False


def _scan_app_pkg_dirs():
    """扫卷下 @appdata / @appconf / @apphome 的卸载残留。"""
    out = []
    installed = list_installed_apps()
    busy = proc_exe_apps()
    spec = (
        ("app_data_residue", "@appdata", "应用数据残留", "caution",
         "已卸载应用留下的数据目录，内容可能含业务数据"),
        ("app_conf_residue", "@appconf", "应用配置残留", "caution",
         "已卸载应用留下的配置目录"),
        ("app_home_residue", "@apphome", "应用主页残留", "caution",
         "已卸载应用留下的主页目录"),
    )
    for vol in list_volumes():
        for kind, dirname, title, risk, note in spec:
            root = os.path.join(vol, dirname)
            if not os.path.isdir(root):
                continue
            try:
                entries = sorted(os.listdir(root))
            except OSError:
                continue
            for name in entries:
                if name.startswith("."):
                    continue
                p = os.path.join(root, name)
                if is_protected(p) or not os.path.isdir(p):
                    continue
                if _pkg_installed(name, installed, busy):
                    continue
                sz, _, _ = dir_size(p, max_files=3000)
                out.append(_mk_item(
                    kind, p, "%s · %s" % (title, name), sz, risk,
                    note=note,
                    detail="目录 %s" % p,
                ))
    return out


def _scan_shares_orphan():
    """扫 /volN/@appshare 下的孤儿应用目录。

    ⚠️ @appshare 是**用户数据**目录（deskdata / upload 等）⇒ 一律 caution、
       默认不勾；且当前应用自身的目录绝不列入。
    """
    out = []
    installed = list_installed_apps()
    busy = proc_exe_apps()
    for vol in list_volumes():
        root = os.path.join(vol, "@appshare")
        if not os.path.isdir(root):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            if name.startswith("."):
                continue
            p = os.path.join(root, name)
            if is_protected(p) or not os.path.isdir(p):
                continue
            # 当前应用本体永远保留
            if name == PKG or name.startswith(PKG + "-dk-"):
                continue
            if _pkg_installed(name, installed, busy):
                continue
            sz, _, _ = dir_size(p, max_files=3000)
            out.append(_mk_item(
                "app_shares_orphan", p, "应用数据共享孤儿 · %s" % name, sz, "caution",
                note="已卸载应用留下的共享数据目录，可能含用户数据",
                detail="目录 %s" % p,
            ))
    return out


# ---------------------------------------------------------------------------
# A 组补充：宿主 /usr/local/apps/@app* 下的卸载残留
#
# ★★ v1.2.32 新增（实机侦察发现）：
#   宿主 @appcenter 有 11 项，宿主 @appconf 有 13 项
#   ⇒ 差集（qlink2desktop / qlink2d.openlist1-179634）就是**已卸载应用的残留**。
#
# ⚠️⚠️⚠️ 为什么这一类**极危**、判据必须极严：
#   宿主 /usr/local/apps/@app* 是**应用本体所在**（正在运行的应用真身在那儿）
#   ⇒ 判错一个名字就等于**删掉在跑的应用**（ops 规则 39 的老事故就是这么来的）。
#   ⇒ 因此采用**双重证据**（rules 3 铁律）：
#     证据① 目录名在 @appconf/@apphome/@apptemp 里有，但**不在 @appcenter 里**
#            （@appcenter 才是「应用已安装」的权威清单）
#     证据② 该名字**不被任何进程占用**（/proc/*/exe 不指向它）
#   ⇒ 两个证据都满足才列出；任一不满足 ⇒ 一律放过。
#
# ⚠️ PROTECTED_PREFIXES 里含 "/usr/local/apps/@appconf" 等 ⇒ is_protected()
#    会直接判保护 ⇒ 必须在 _path_allowed() 里为本 kind **单独开白名单**，
#    否则后端会拒绝删除（前端能看见但删不掉）。
# ---------------------------------------------------------------------------
HOST_APP_DIRS = ("@appconf", "@apphome", "@apptemp")


def _host_installed_names():
    """宿主 @appcenter 下的应用名集合（= 已安装应用的权威清单）。"""
    names = set()
    root = os.path.join(HOST_APP_ROOT, "@appcenter")
    if not os.path.isdir(root):
        return names
    try:
        for n in os.listdir(root):
            if n.startswith("."):
                continue
            if os.path.isdir(os.path.join(root, n)):
                names.add(n)
    except OSError:
        pass
    return names


def _scan_host_conf_residue():
    """宿主侧卸载残留：@appconf/@apphome/@apptemp 里有、@appcenter 里没有的目录。

    ⚠️ 双证据判据（见上方注释）：
       ① 在宿主 @app* 目录里，但不在 @appcenter（已安装权威清单）里
       ② 不被任何进程占用
    ⇒ 两者都满足才列出。
    """
    out = []
    installed = _host_installed_names()
    busy = proc_exe_apps()
    seen = set()
    for dirname in HOST_APP_DIRS:
        root = os.path.join(HOST_APP_ROOT, dirname)
        if not os.path.isdir(root):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            if name.startswith("."):
                continue
            # 证据①：必须**不在**已安装清单里
            if name in installed:
                continue
            # 证据②：必须不被任何进程占用
            if name in busy:
                continue
            # 当前应用本体永远保留
            if name == PKG or name.startswith(PKG + "-dk-"):
                continue
            p = os.path.join(root, name)
            if not os.path.isdir(p):
                continue
            key = (dirname, name)
            if key in seen:
                continue
            seen.add(key)
            sz, _, _ = dir_size(p, max_files=2000)
            out.append(_mk_item(
                "app_host_conf_residue", p,
                "宿主%s残留 · %s" % (dirname, name), sz, "safe",
                note="已卸载应用留下的宿主目录（@appcenter 中无此应用）",
                detail="目录 %s" % p,
            ))
    return out


# ---------------------------------------------------------------------------
# B 组补充：助手脚本草稿
# ---------------------------------------------------------------------------
# 助手在 NAS 上留下的临时脚本/文本草稿的特征文件名。
# ⚠️ **按文件名特征 + 路径双限定**，绝不按「同目录即是我的」粗暴处理
#    （ops 规则 84.9：老板可能往里塞业务备份）。
AI_SCRATCH_PATTERNS = (
    re.compile(r"^probe[\w.-]*\.(sh|py|txt|log|json)$", re.I),
    re.compile(r"^r\d+[\w.-]*\.(sh|py|txt|log|json)$", re.I),
    re.compile(r"^cleanup_[\w.-]*\.(sh|py)$", re.I),
    re.compile(r"^nas_[\w.-]*\.(sh|py|txt)$", re.I),
    re.compile(r"^probe.*\.sh$", re.I),
)


def _scan_ai_shell_scratch():
    """助手脚本草稿：特征命名的 .sh/.py/.txt 残留。

    扫两处：卷下用户目录根、卷下 docker 目录（探针最爱扔的地方，
    但**只认特征文件名**，不碰 docker 系统目录）。

    ⚠️⚠️ **v1.2.35 已下线**（老板需求：去掉「AI 工具操作残留」清理分类）。
    #   ai_shell_scratch 已从 KINDS / KIND_ORDER / SCANNERS 中移除
    #   ⇒ 本函数**永不调用**；保留定义是为了将来恢复时行为不变。
    #   ⇒ 同样加下线守卫：误调用时返回空，不产出 kind 未知的无效项。
    """
    return []
    # ↓↓↓ 以下为保留的历史实现（已下线，不可达）↓↓↓
    out = []
    seen = set()
    for vol in list_volumes():
        roots = [os.path.join(vol, u) for u in _list_user_dirs(vol)]
        roots.append(os.path.join(vol, "docker"))
        for root in roots:
            if not os.path.isdir(root):
                continue
            try:
                names = sorted(os.listdir(root))
            except OSError:
                continue
            for n in names:
                low = n.lower()
                if not any(p.match(low) for p in AI_SCRATCH_PATTERNS):
                    continue
                p = os.path.join(root, n)
                if is_protected(p) or p in seen:
                    continue
                if not os.path.isfile(p):
                    continue
                seen.add(p)
                try:
                    sz = os.path.getsize(p)
                except OSError:
                    continue
                out.append(_mk_item(
                    "ai_shell_scratch", p, "助手脚本草稿 · %s" % n, sz, "caution",
                    note="助手验证 NAS 功能时留下的临时脚本/文本",
                    detail="文件 %s" % p,
                ))
    return out


# ---------------------------------------------------------------------------
# C 组补充：Docker 空壳目录
# ---------------------------------------------------------------------------
# Docker 自身的系统目录（这些**绝不能**当垃圾删）
DOCKER_SYS_DIRS = {
    "containers", "volumes", "image", "overlay2", "network", "buildkit",
    "plugins", "runtimes", "swarm", "engine-id", "tmp",
}


def _scan_docker_dead_dirs():
    """扫 /volN/docker 下的**空壳目录**。

    ⚠️ 判据极严：必须是 ① 不在 docker 系统目录名单里 ② **完全空目录**
       （无任何条目）③ 不在受保护名单里。⇒ 有任何一点内容就不动。
    """
    out = []
    for vol in list_volumes():
        root = os.path.join(vol, "docker")
        if not os.path.isdir(root):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            if name in DOCKER_SYS_DIRS or name.startswith("."):
                continue
            p = os.path.join(root, name)
            if is_protected(p) or not os.path.isdir(p):
                continue
            try:
                if os.listdir(p):
                    continue  # 非空 => 不动
            except OSError:
                continue
            out.append(_mk_item(
                "docker_dead_dirs", p, "Docker 空壳目录 · %s" % name, 0, "safe",
                note="空目录，无任何内容",
                detail="目录 %s" % p,
            ))
    return out


# ---------------------------------------------------------------------------
# D 组补充：/var/log 子目录下的旧日志
# ---------------------------------------------------------------------------
def _scan_log_top_old(vlog="/var/log"):
    """扫 <vlog>/ 顶层的旧日志文件（普通文件、非常规链接、非 0 字节）。

    ⚠️ 实机教训（2026-12-10）：
       - /var/log/README 是**符号链接**（-> ../../usr/share/doc/systemd/README.logs）
         ⇒ 旧实现把它当「旧日志」列出来标 safe + 默认勾选。
       - /var/log/samba/log.rpcd_* 是 **0 字节占位文件** ⇒ 同样是噪声。
    ⇒ 判据：① 非常规链接 ② 体积 > 0 ③ 超过 LOG_AGE_DAYS。

    ⚠️ root 参数可注入 ⇒ 探针能在沙箱里验证上述两条判据。
    """
    out = []
    if not os.path.isdir(vlog):
        return out
    try:
        names = sorted(os.listdir(vlog))
    except OSError:
        return out
    for n in names:
        p = os.path.join(vlog, n)
        if is_protected(p):
            continue
        if os.path.isdir(p):
            continue
        try:
            if os.path.islink(p):
                continue
            if not os.path.isfile(p):
                continue
        except OSError:
            continue
        age = _age_days(p)
        if age < LOG_AGE_DAYS:
            continue
        try:
            sz = os.path.getsize(p)
        except OSError:
            continue
        # ⚠️ 0 字节文件不是「垃圾」（samba log.rpcd_* 即如此）
        if sz <= 0:
            continue
        out.append(_mk_item(
            "sys_log_old", p, "系统旧日志 · %s" % n, sz, "safe",
            note="超过 %d 天未修改的日志文件" % LOG_AGE_DAYS,
            detail="%s（%d 天前）" % (p, age),
        ))
    return out


def _scan_var_log_old(vlog="/var/log"):
    """扫 /var/log/<子目录>/ 下超过 N 天的普通文件。

    ⚠️ 只处理**子目录里的普通文件**，不碰 /var/log 顶层的系统日志文件
       （那部分由 sys_log_old 负责），也不碰子目录本身。
    ⚠️ 同样排除符号链接与 0 字节占位文件（见 _scan_log_top_old 的说明）。
    """
    out = []
    if not os.path.isdir(vlog):
        return out
    try:
        subs = sorted(os.listdir(vlog))
    except OSError:
        return out
    for name in subs:
        d = os.path.join(vlog, name)
        if not os.path.isdir(d) or os.path.islink(d):
            continue
        if is_protected(d):
            continue
        try:
            files = sorted(os.listdir(d))
        except OSError:
            continue
        for f in files:
            p = os.path.join(d, f)
            if is_protected(p):
                continue
            try:
                if not os.path.isfile(p) or os.path.islink(p):
                    continue
            except OSError:
                continue
            age = _age_days(p)
            if age < LOG_AGE_DAYS:
                continue
            try:
                sz = os.path.getsize(p)
            except OSError:
                continue
            # ⚠️ 0 字节占位文件不是垃圾（samba log.rpcd_* 即如此）
            if sz <= 0:
                continue
            out.append(_mk_item(
                "sys_var_log_old", p, "系统服务日志 · %s/%s" % (name, f), sz, "caution",
                note="%s 下超过 %d 天未修改的日志" % (name, LOG_AGE_DAYS),
                detail="%s（%d 天前）" % (p, age),
            ))
    return out


# ---------------------------------------------------------------------------
# ★★ v1.2.32 新增：实机侦察补上的四类系统垃圾
#
# 为什么补：原有 23 类**完全没覆盖**以下宿主真实路径（实机 2026-12-10 查证）：
#   /usr/trim/logs/        36 个文件 · 1.6MB  ← fnOS 自身服务日志
#   /var/cache/apt/        5 个文件 · 120MB   ← APT 包下载缓存（最大一块）
#   /var/cache/man/        54 个文件 · 2.1MB  ← man 页索引缓存
#   /var/log/apps/*.gz     114 个文件 · 217KB ← 应用日志轮转归档
#
# ⚠️ 四类**判据一律只认文件名形态 + 明确扩展名**，绝不按目录整体清空：
#   - sys_trim_log       只认 `*_YYYY-MM-DD.log` 形态的**带日期**日志
#   - sys_pkg_cache      只认 pkgcache.bin / srcpkgcache.bin / archives/*.deb
#   - sys_man_cache      只认 /var/cache/man/<locale>/ 下的 index.db + CACHEDIR.TAG
#   - sys_app_log_rotate  只认 /var/log/apps/ 下的 *.gz（**当前活跃 .log 不动**）
# ---------------------------------------------------------------------------

# fnOS 自身日志里「带日期后缀」的形态：xxx_2026-12-04.log
TRIM_DATED_LOG_RE = re.compile(r"^.+_\d{4}-\d{2}-\d{2}\.log$")

# 应用日志轮转归档：xxx.log-20261203.gz
APP_LOG_ROTATE_RE = re.compile(r"^.+\.log-\d{8}\.gz$")

# APT 包缓存里可安全删的文件名（都是「可重新下载/可重建」的东西）
PKG_CACHE_FILES = ("pkgcache.bin", "srcpkgcache.bin")
PKG_CACHE_ARCHIVE_EXT = ".deb"


def _scan_trim_log(logroot="/usr/trim/logs"):
    """fnOS 自身服务日志里**带日期后缀**的老日志。

    ⚠️ 判据（实机 2026-12-10）：
       /usr/trim/logs 下 36 个文件，绝大多数是**正在写的活跃日志**
       （dockermgr.log / network_service.log 等，mtime 就是今天）
       ⇒ 绝不能按 mtime 清 ⇒ 只认「文件名带日期后缀」这一形态：
          upnp_service_2026-12-03.log / upnp_service_2026-12-04.log
       ⇒ 这类是 logrotate 切出来的历史副本，删了不影响当前日志。
    """
    out = []
    if not os.path.isdir(logroot):
        return out
    try:
        names = sorted(os.listdir(logroot))
    except OSError:
        return out
    for n in names:
        if not TRIM_DATED_LOG_RE.match(n):
            continue
        p = os.path.join(logroot, n)
        if is_protected_for_kind(p, "sys_trim_log"):
            continue
        try:
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            sz = os.path.getsize(p)
        except OSError:
            continue
        # 0 字节不是垃圾
        if sz <= 0:
            continue
        age = _age_days(p)
        out.append(_mk_item(
            "sys_trim_log", p, "fnOS 历史日志 · %s" % n, sz, "safe",
            note="带日期后缀的历史日志副本，当前日志不受影响",
            detail="%s（%d 天前）" % (p, age),
        ))
    return out


def _scan_pkg_cache(cacheroot="/var/cache/apt"):
    """APT 软件包缓存：pkgcache.bin / srcpkgcache.bin / archives/*.deb。

    ⚠️ 全部是**可重新下载 / 可重建**的东西：
       - pkgcache.bin / srcpkgcache.bin ⇒ apt 自动重建的元数据索引
       - archives/*.deb             ⇒ 已安装包的安装包副本（apt-get clean 的标准目标）
    ⚠️ archives/partial/ 正在下载 ⇒ **跳过**；archives/lock 是锁文件 ⇒ 跳过。
    """
    out = []
    if not os.path.isdir(cacheroot):
        return out
    # ① 顶层的 pkgcache.bin / srcpkgcache.bin
    try:
        names = sorted(os.listdir(cacheroot))
    except OSError:
        names = []
    for n in names:
        if n not in PKG_CACHE_FILES:
            continue
        p = os.path.join(cacheroot, n)
        if is_protected_for_kind(p, "sys_pkg_cache"):
            continue
        try:
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            sz = os.path.getsize(p)
        except OSError:
            continue
        if sz <= 0:
            continue
        out.append(_mk_item(
            "sys_pkg_cache", p, "APT 包索引缓存 · %s" % n, sz, "safe",
            note="apt 元数据索引，可自动重建",
            detail="文件 %s" % p,
        ))
    # ② archives/ 下的 .deb 安装包
    arch = os.path.join(cacheroot, "archives")
    if os.path.isdir(arch):
        try:
            anames = sorted(os.listdir(arch))
        except OSError:
            anames = []
        for n in anames:
            if not n.endswith(PKG_CACHE_ARCHIVE_EXT):
                continue
            p = os.path.join(arch, n)
            if is_protected_for_kind(p, "sys_pkg_cache"):
                continue
            try:
                if not os.path.isfile(p) or os.path.islink(p):
                    continue
                sz = os.path.getsize(p)
            except OSError:
                continue
            if sz <= 0:
                continue
            out.append(_mk_item(
                "sys_pkg_cache", p, "APT 安装包缓存 · %s" % n, sz, "safe",
                note="已安装包的安装包副本，可安全删除",
                detail="文件 %s" % p,
            ))
    return out


def _scan_man_cache(cacheroot="/var/cache/man"):
    """man 页索引缓存：/var/cache/man/<locale>/index.db 与 CACHEDIR.TAG。

    ⚠️ 只认 index.db + CACHEDIR.TAG 两个文件名 ⇒ 不碰同目录下其它东西。
    """
    out = []
    if not os.path.isdir(cacheroot):
        return out
    try:
        locales = sorted(os.listdir(cacheroot))
    except OSError:
        return out
    for loc in locales:
        d = os.path.join(cacheroot, loc)
        if not os.path.isdir(d) or os.path.islink(d):
            continue
        try:
            files = sorted(os.listdir(d))
        except OSError:
            continue
        for f in files:
            if f not in ("index.db", "CACHEDIR.TAG"):
                continue
            p = os.path.join(d, f)
            if is_protected_for_kind(p, "sys_man_cache"):
                continue
            try:
                if not os.path.isfile(p) or os.path.islink(p):
                    continue
                sz = os.path.getsize(p)
            except OSError:
                continue
            if sz <= 0:
                continue
            out.append(_mk_item(
                "sys_man_cache", p, "手册页缓存 · %s/%s" % (loc, f), sz, "safe",
                note="man 页索引缓存，可自动重建",
                detail="文件 %s" % p,
            ))
    return out


def _scan_app_log_rotate(logroot="/var/log/apps"):
    """应用日志的**轮转归档**（*.log-YYYYMMDD.gz）。

    ⚠️ 只删 .gz 归档，**当前活跃的 .log 一律不动**
       （实机：/var/log/apps 下 62 个活跃 .log + 114 个轮转 .gz）。
    """
    out = []
    if not os.path.isdir(logroot):
        return out
    try:
        names = sorted(os.listdir(logroot))
    except OSError:
        return out
    for n in names:
        if not APP_LOG_ROTATE_RE.match(n):
            continue
        p = os.path.join(logroot, n)
        if is_protected_for_kind(p, "sys_app_log_rotate"):
            continue
        try:
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            sz = os.path.getsize(p)
        except OSError:
            continue
        if sz <= 0:
            continue
        age = _age_days(p)
        out.append(_mk_item(
            "sys_app_log_rotate", p, "应用日志轮转 · %s" % n, sz, "safe",
            note="已压缩的历史日志归档，当前日志不受影响",
            detail="%s（%d 天前）" % (p, age),
        ))
    return out


# ---------------------------------------------------------------------------
# 扫描调度
# ---------------------------------------------------------------------------
# kind -> 扫描器函数**列表**（一个函数可产出多个 kind 的结果）。
# ⚠️ 扫描器实现里一次扫描会产出多个 kind ⇒ 这里用列表 + 结果缓存，
#    保证「同一个扫描器在一次 scan_all 里只跑一次」。
# ---------------------------------------------------------------------------
SCANNERS = {
    "app_meta_shell": [scan_app_residue],
    "app_data_residue": [_scan_app_pkg_dirs],
    "app_conf_residue": [_scan_app_pkg_dirs],
    "app_home_residue": [_scan_app_pkg_dirs],
    "appcenter_download": [scan_app_residue],
    "appcenter_upload": [scan_app_residue],
    "app_shares_orphan": [_scan_shares_orphan],
    "app_host_conf_residue": [_scan_host_conf_residue],
    # ⚠️ v1.2.35：AI 组 4 个 kind 已移除（老板需求：去掉该清理分类）
    #    ⇒ 扫描器函数 scan_ai_residue / _scan_ai_shell_scratch **保留定义**
    #      但不再被 SCANNERS 引用 ⇒ 永不执行。
    # ⚠️ v1.2.26：Docker 组按 kind **拆成独立扫描器**。
    #    原因（实机事故）：870 个悬空卷的 inspect+du 会跑很久，
    #    混在同一个 scan_docker() 里 ⇒ 第一个 kind 就把 30 秒预算耗光
    #    ⇒ docker_dangling_image 报「扫描超时」⇒ **整组 Docker 结果全丢**。
    #    ⇒ 每个 kind 各跑各的，各有独立超时，互不影响。
    "docker_dangling_image": [_scan_docker_dangling_image],
    "docker_dangling_volume": [_scan_docker_dangling_volume],
    "docker_build_cache": [_scan_docker_build_cache],
    "docker_stopped": [_scan_docker_stopped],
    "docker_logs": [_scan_docker_logs],
    "docker_dead_dirs": [_scan_docker_dead_dirs],
    "sys_tmp_old": [scan_system],
    "sys_var_tmp": [scan_system],
    "sys_coredump": [scan_system],
    "sys_log_old": [scan_system],
    "sys_fpk_old": [scan_system],
    "sys_var_log_old": [_scan_var_log_old],
    # ★ v1.2.32：四类新扫描（各有独立超时，单类卡住不影响其它）
    "sys_trim_log": [_scan_trim_log],
    "sys_pkg_cache": [_scan_pkg_cache],
    "sys_man_cache": [_scan_man_cache],
    "sys_app_log_rotate": [_scan_app_log_rotate],
}

# 每类的独立超时（秒）—— 单类卡住不影响其它类
KIND_TIMEOUT = {
    # ⚠️ v1.2.26：Docker 各 kind 拆开扫描后，超时按**各自实际耗时**给。
    #    镜像/容器/日志：只跑 1~2 条 docker 命令 ⇒ 20 秒足够。
    #    悬空卷：每个卷要 inspect + du ⇒ 实机 870 个 ⇒ 给足 240 秒。
    "docker_build_cache": 40,
    "docker_dangling_image": 20,
    "docker_dangling_volume": 240,
    "docker_stopped": 20,
    "docker_logs": 25,
    "docker_dead_dirs": 20,
    "app_meta_shell": 30,
    "app_data_residue": 40,
    "app_conf_residue": 40,
    "app_home_residue": 40,
    "appcenter_download": 30,
    "appcenter_upload": 20,
    "app_shares_orphan": 30,
    "app_host_conf_residue": 30,
    # ⚠️ v1.2.35：AI 组 4 个 kind 已移除（老板需求：去掉该清理分类）
    "sys_tmp_old": 25,
    "sys_var_tmp": 15,
    "sys_coredump": 15,
    "sys_log_old": 20,
    "sys_fpk_old": 25,
    "sys_var_log_old": 25,
    "sys_trim_log": 20,
    "sys_pkg_cache": 20,
    "sys_man_cache": 20,
    "sys_app_log_rotate": 25,
}


def scan_all(kinds=None):
    """扫描所有（或指定）类别，返回 (items, errors)。

    ★ 逐类独立执行，单类异常不影响整体（对齐 CowButler 的串行 + try/catch）。
    ★ 每类有独立超时（线程池 + 等待，避免单类挂死拖垮整个扫描）。
    ★ 同一扫描器在一次调用里只跑一次（结果缓存复用）。
    """
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FTimeout

    target = list(kinds) if kinds else list(KIND_ORDER)
    # 去重 + 保序
    seen = set()
    ordered = []
    for k in target:
        if k in KINDS and k not in seen:
            seen.add(k)
            ordered.append(k)

    out = []
    errors = []
    cache = {}   # 扫描器函数 -> 结果列表

    def _run_scanner(fn, kind):
        key = id(fn)
        if key in cache:
            return cache[key]
        with ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(fn)
            try:
                res = fut.result(timeout=KIND_TIMEOUT.get(kind, 20))
            except FTimeout:
                cache[key] = []
                raise
        cache[key] = list(res or [])
        return cache[key]

    for kind in ordered:
        fns = SCANNERS.get(kind) or []
        if not fns:
            continue
        try:
            items = []
            for fn in fns:
                items.extend(_run_scanner(fn, kind))
            out.extend([i for i in items if i.get("kind") == kind])
        except FTimeout:
            errors.append({"kind": kind, "error": "扫描超时"})
            continue
        except Exception as e:
            errors.append({"kind": kind, "error": str(e)[:120]})
            continue
    return out, errors


# ---------------------------------------------------------------------------
# 执行侧路径白名单（★ 关键防线）
#
# ⚠️ 光靠 is_protected 不够：那只是「黑名单」，
#    恶意 path（/etc/xxx 之外的自定义路径）仍可能被删。
# ⇒ 每类垃圾的删除目标都有**固定的路径形态**，
#    与扫描器产出的路径一一对应 ⇒ 传不对形态的 path 一律拒绝。
# ---------------------------------------------------------------------------
def _vol_prefixes():
    """当前可用的卷前缀列表（含兜底 glob）。"""
    v = list_volumes()
    if not v:
        v = list(glob_volumes())
    return v


def _under_vol(path, sub):
    """path 是否形如 /volN/<sub>/...

    ⚠️ 两边都 realpath 后比较：某些系统 /var 本身是软链
       （macOS 的 /var -> /private/var）⇒ 只归一化一侧会永远对不上。
    """
    try:
        rp = os.path.realpath(path)
    except Exception:
        rp = path
    for v in _vol_prefixes():
        pre = os.path.join(v, sub)
        try:
            rpre = os.path.realpath(pre)
        except Exception:
            rpre = pre
        if rp == rpre or rp.startswith(rpre + "/"):
            return True
    return False


def _self_var_roots():
    """助手自身 var 目录的真实路径集合（去重）。

    ⚠️ var 目录的落点在不同机器上不一样（/var/apps/<pkg>/var 是软链矩阵，
       真实落在卷上的 @appdata/<pkg>/var）⇒ 一律 realpath 后比较。
    """
    roots = []
    cands = ["/var/apps/%s/var" % PKG,
             "/usr/local/apps/@appdata/%s" % PKG,
             "/usr/local/apps/@appdata/%s/var" % PKG]
    for v in _vol_prefixes():
        cands.append(os.path.join(v, "@appdata", PKG))
        cands.append(os.path.join(v, "@appdata", PKG, "var"))
    for c in cands:
        try:
            real = os.path.realpath(c)
        except Exception:
            continue
        if real and real not in roots:
            roots.append(real)
    return roots


def _under_vol_user_hidden(path):
    """path 是否形如 /volN/<用户名>/.<隐藏名>（助手探针目录）。"""
    for v in _vol_prefixes():
        try:
            users = os.listdir(v)
        except OSError:
            continue
        for u in users:
            if not u.isdigit():
                continue
            base = os.path.join(v, u)
            try:
                entries = os.listdir(base)
            except OSError:
                continue
            for name in entries:
                if name.startswith("."):
                    p = os.path.join(base, name)
                    if path == p or path.startswith(p + "/"):
                        return True
    return False


def _path_allowed(kind, path):
    """该 kind 下，这个 path 是否是**合法的删除目标形态**。

    返回 (bool, reason)。
    """
    # ---- Docker 命令类：走 docker CLI，不碰宿主文件 ⇒ 无路径形态要求 ----
    # ⚠️ 必须放在最前面：它们的 path 是 "image:xxx" / "volume:xxx" 这种
    #    **非绝对路径**标识符，若走到下面的「路径非法」分支会被误拒。
    if kind in ("docker_dangling_image", "docker_dangling_volume",
                "docker_stopped", "docker_build_cache"):
        return True, ""

    # ⚠️⚠️ 宿主 @app* 残留：**必须放在 is_protected 之前**。
    #    宿主 /usr/local/apps/@appconf 等在 PROTECTED_PREFIXES 里（应用本体所在）
    #    ⇒ 默认会被 is_protected 判保护 ⇒ 删不掉。
    #    但本 kind 的目标**已经过双重证据筛选**（不在 @appcenter + 不被进程占用）
    #    ⇒ 只放行「恰好在某个宿主 @app* 目录下的单层子目录」，其余一律拒绝。
    if kind == "app_host_conf_residue":
        if ".." in path.split("/"):
            return False, "路径含 ..，拒绝"
        for d in HOST_APP_DIRS:
            prefix = os.path.join(HOST_APP_ROOT, d) + "/"
            if path.startswith(prefix):
                rest = path[len(prefix):]
                # 只允许单层子目录（不含 /）
                if rest and "/" not in rest:
                    return True, ""
                return False, "仅允许宿主 @app* 下的单层子目录"
        return False, "仅允许宿主 /usr/local/apps/@app*/<应用名>"

    if not path or not path.startswith("/"):
        return False, "路径非法"
    # ⚠️★★ 路径穿越检查必须**在归一化之前**对原始字符串做！
    #    is_protected 内部用了 os.path.abspath()，它会把 `..` 消掉 ⇒
    #    "/vol1/@appdata/x/../../../tmp/evil" 归一后是 "/tmp/evil"（不受保护）
    #    ⇒ 若只看归一结果，穿越检查就是死代码，攻击者可跨目录删除。
    if ".." in path.split("/"):
        return False, "路径含 ..，拒绝"
    # ★ v1.2.32：按 kind 判定保护豁免（is_protected 仍是全局红线，
    #   只是对明确列出的 kind + 精确前缀 + 单层路径开一个口子）。
    if is_protected_for_kind(path, kind):
        return False, "受保护路径"

    if kind == "app_meta_shell":
        return (_under_vol(path, "@appmeta"), "需为 /volN/@appmeta/<应用名>")
    if kind == "app_data_residue":
        return (_under_vol(path, "@appdata"), "需为 /volN/@appdata/<应用名>")
    if kind == "app_conf_residue":
        return (_under_vol(path, "@appconf"), "需为 /volN/@appconf/<应用名>")
    if kind == "app_home_residue":
        return (_under_vol(path, "@apphome"), "需为 /volN/@apphome/<应用名>")
    if kind == "app_shares_orphan":
        return (_under_vol(path, "@appshare"), "需为 /volN/@appshare/<应用名>")
    if kind == "appcenter_download":
        return (_under_vol(path, "appcenter-downloads"),
                "需为 /volN/appcenter-downloads/<包名>")
    if kind == "appcenter_upload":
        if not _under_vol(path, "appcenter-downloads/upload"):
            return False, "需为 /volN/appcenter-downloads/upload/<时间戳>"
        name = os.path.basename(path)
        if not re.match(r"^\d{14}$", name):
            return False, "仅允许 14 位时间戳目录"
        return True, ""
    # ⚠️ v1.2.35：AI 组 4 个 kind（ai_probe_dir / ai_probe_fpk /
    #    ai_tmp_out / ai_shell_scratch）已移除（老板需求：去掉该清理分类）
    #    ⇒ 这里的执行期校验分支**一并移除**：
    #      留着会让后来者以为这些 kind 还能被清理。
    #    ★ 安全边界**不受影响**：这 4 类已不在 KINDS 里，
    #      execute_one 一进门就 `if kind not in KINDS: return False`。
    if kind == "docker_logs":
        if not path.endswith("-json.log"):
            return False, "需为容器日志文件"
        for v in _vol_prefixes():
            pre = os.path.join(v, "docker", "containers")
            if path.startswith(pre + "/"):
                return True, ""
        return False, "需位于 /volN/docker/containers/ 下"
    if kind == "docker_dead_dirs":
        for v in _vol_prefixes():
            pre = os.path.join(v, "docker")
            if path.startswith(pre + "/"):
                rest = path[len(pre) + 1:]
                if rest and "/" not in rest:
                    if rest in DOCKER_SYS_DIRS:
                        return False, "Docker 系统目录不可删除"
                    return True, ""
        return False, "需为 /volN/docker/<空目录>"
    if kind == "sys_tmp_old":
        return (path.startswith("/tmp/") and path != "/tmp/",
                "需为 /tmp/ 下的文件或目录")
    if kind == "sys_var_tmp":
        return (path.startswith("/var/tmp/") and path != "/var/tmp/",
                "需为 /var/tmp/ 下的文件")
    if kind == "sys_coredump":
        return (path.startswith("/var/lib/systemd/coredump/"),
                "需为崩溃转储目录下的文件")
    if kind == "sys_log_old":
        if not path.startswith("/var/log/"):
            return False, "需为 /var/log/ 下的文件"
        if path.count("/") != 3:
            return False, "仅处理 /var/log 顶层的日志文件"
        return True, ""
    if kind == "sys_var_log_old":
        if not path.startswith("/var/log/"):
            return False, "需为 /var/log/ 下的文件"
        if path.count("/") != 4:
            return False, "仅处理 /var/log/<子目录>/ 下的文件"
        return True, ""
    if kind == "sys_fpk_old":
        if not path.endswith(".fpk"):
            return False, "需为 .fpk 安装包"
        for v in _vol_prefixes():
            if path.startswith(v + "/"):
                return True, ""
            for u in _list_user_dirs(v):
                if path.startswith(os.path.join(v, u) + "/"):
                    return True, ""
        return False, "需位于卷根或用户目录下"

    # ---- ★ v1.2.32：四类新系统垃圾的路径形态校验（防御纵深）----
    if kind == "sys_trim_log":
        if not path.startswith("/usr/trim/logs/"):
            return False, "需为 /usr/trim/logs/ 下的文件"
        if path.count("/") != 4:
            return False, "仅处理 /usr/trim/logs/ 顶层的文件"
        if not TRIM_DATED_LOG_RE.match(os.path.basename(path)):
            return False, "仅允许带日期后缀的历史日志（*_YYYY-MM-DD.log）"
        return True, ""
    if kind == "sys_pkg_cache":
        if path.startswith("/var/cache/apt/archives/"):
            if not path.endswith(PKG_CACHE_ARCHIVE_EXT):
                return False, "仅允许 archives/ 下的 .deb 安装包"
            if path.count("/") != 5:
                return False, "仅处理 archives/ 顶层的文件"
            return True, ""
        if path.startswith("/var/cache/apt/"):
            if os.path.basename(path) not in PKG_CACHE_FILES:
                return False, "仅允许 pkgcache.bin / srcpkgcache.bin"
            return True, ""
        return False, "需为 /var/cache/apt/ 下的包缓存文件"
    if kind == "sys_man_cache":
        if not path.startswith("/var/cache/man/"):
            return False, "需为 /var/cache/man/ 下的文件"
        if path.count("/") != 5:
            return False, "仅处理 /var/cache/man/<locale>/ 下的文件"
        if os.path.basename(path) not in ("index.db", "CACHEDIR.TAG"):
            return False, "仅允许 index.db / CACHEDIR.TAG"
        return True, ""
    if kind == "sys_app_log_rotate":
        if not path.startswith("/var/log/apps/"):
            return False, "需为 /var/log/apps/ 下的文件"
        if path.count("/") != 4:
            return False, "仅处理 /var/log/apps/ 顶层的文件"
        if not APP_LOG_ROTATE_RE.match(os.path.basename(path)):
            return False, "仅允许轮转归档（*.log-YYYYMMDD.gz）"
        return True, ""

    return False, "未知类别"


# ---------------------------------------------------------------------------
# 执行器
#
# ⚠️⚠️⚠️ **执行必须按 kind 精确分派**（CowButler 1.0.52 的教训：
#   它原先用 `docker:xxx` 这种**从来不存在的路径**做匹配 ⇒ Docker 项永远空转）。
#   ⇒ 这里**禁止**用「路径前缀」「展示文案」做通用删除，一律走 kind 分派表。
#
# ⚠️ 每类删除前**再次**校验保护路径 ⇒ 即便前端传了恶意 path 也会被拒。
# ---------------------------------------------------------------------------
def _delete_path(path, kind=""):
    """删除一个文件或目录（带保护校验）。返回 (ok, message)。

    ★★★ v1.2.36 修复（实机事故：「有 4 项未能清理：受保护路径，拒绝删除」）：
       原实现用 `is_protected(path)`（**全局红线**）判定 ⇒ 与「按 kind 豁免」
       所在的 `_path_allowed()` **不是同一套判定** ⇒ 豁免**没有贯穿到删除器**。
       ⇒ 后果：豁免类（app_host_conf_residue / sys_trim_log）**扫描得到、
         列表里看得见、但执行必被拒** ⇒ 老板看到「有 N 项未能清理：受保护路径」。

       ⇒ 修正：**删除器也走按 kind 的豁免判定**（is_protected_for_kind），
         且该函数内部已把「绝对红线」（自身目录 / fnOS 约定目录 / 路径穿越）
         设为**永不可豁免** ⇒ 放宽的只是「路径前缀红线」这一类，
         不会顺带删掉 fnhub 自己或 fnOS 的约定目录。
    """
    if not path:
        return False, "路径为空"
    # ★ 按 kind 判定：没有 kind 的调用点（历史兼容）退回全局红线。
    if kind:
        if is_protected_for_kind(path, kind):
            return False, "受保护路径，拒绝删除"
    elif is_protected(path):
        return False, "受保护路径，拒绝删除"
    if not os.path.exists(path):
        return True, "目标已不存在"
    try:
        if os.path.islink(path) or os.path.isfile(path):
            os.remove(path)
        elif os.path.isdir(path):
            shutil.rmtree(path)
        else:
            return False, "不支持的类型"
    except PermissionError:
        return False, "权限不足"
    except OSError as e:
        return False, str(e)[:120]
    return True, "已删除"


def execute_one(kind, path, arg=""):
    """按 kind 精确执行单项清理。返回 (ok, message, freed_bytes)。"""
    if kind not in KINDS:
        return False, "未知类别: %s" % kind, 0

    # ---- Docker 类：走 docker 命令，不直接删宿主文件 ----
    if kind == "docker_dangling_image":
        iid = (arg or path or "").split(":", 1)[-1]
        if not re.match(r"^[a-z0-9]{6,64}$", iid or ""):
            return False, "镜像 ID 非法", 0
        rc, out, err = run_cmd([docker_cli(), "rmi", "-f", iid], timeout=40)
        if rc != 0:
            return False, (err or out or "删除镜像失败").strip()[:160], 0
        return True, "镜像已删除", 0

    if kind == "docker_dangling_volume":
        name = (arg or path or "").split(":", 1)[-1]
        if not name or "/" in name:
            return False, "卷名非法", 0
        rc, out, err = run_cmd([docker_cli(), "volume", "rm", name], timeout=40)
        if rc != 0:
            return False, (err or out or "删除卷失败").strip()[:160], 0
        return True, "数据卷已删除", 0

    if kind == "docker_stopped":
        cid = (arg or path or "").split(":", 1)[-1]
        if not re.match(r"^[a-z0-9]{6,64}$", cid or ""):
            return False, "容器 ID 非法", 0
        rc, out, err = run_cmd([docker_cli(), "rm", cid], timeout=40)
        if rc != 0:
            return False, (err or out or "删除容器失败").strip()[:160], 0
        return True, "容器已删除", 0

    if kind == "docker_build_cache":
        # ★ 必须带 -a！CowButler 1.0.52 血的教训：
        #   不带 -a 时 `docker builder prune` 只打印 "Total: 0B" 什么都不删，
        #   页面却说清理成功、再扫还在（实测 -f 删 0B / -af 回收 1.281 GB）。
        rc, out, err = run_cmd([docker_cli(), "builder", "prune", "-a", "-f"], timeout=120)
        txt = (out or "") + (err or "")
        freed = _parse_prune_freed(txt)
        if rc != 0:
            return False, (err or out or "构建缓存清理失败").strip()[:160], freed
        return True, "构建缓存已清理（含 shared 缓存）", freed

    if kind == "docker_logs":
        # 容器日志文件：直接删文件（不影响容器运行）
        ok0, why = _path_allowed(kind, path)
        if not ok0:
            return False, why or "日志路径非法", 0
        try:
            sz = os.path.getsize(path)
        except OSError:
            sz = 0
        ok, msg = _delete_path(path, kind)
        return ok, msg, (sz if ok else 0)

    # ---- 文件系统类：逐项删除 ----
    ok0, why = _path_allowed(kind, path)
    if not ok0:
        return False, why or "路径形态不匹配", 0
    try:
        sz = dir_size(path, max_files=5000)[0] if os.path.isdir(path) \
            else os.path.getsize(path)
    except OSError:
        sz = 0
    # ★ v1.2.36：必须带 kind ⇒ 删除器才知道能不能走「按 kind 豁免」。
    ok, msg = _delete_path(path, kind)
    return ok, msg, (sz if ok else 0)


def _parse_prune_freed(text):
    """从 `docker builder prune` 输出里解析回收量。"""
    m = re.search(r"Total:\s*([0-9.]+\s*[A-Za-z]+)", text or "")
    if not m:
        return 0
    return _parse_docker_size(m.group(1))


# ---------------------------------------------------------------------------
# 范围配置 + 清理历史（持久化）
# ---------------------------------------------------------------------------
def _data_dir():
    """应用数据目录（与 index.cgi 的 DATA_DIR 同源：shares 软链优先）。"""
    for p in ("/var/apps/%s/shares/%s" % (PKG, PKG),
              "/var/apps/%s/share/%s" % (PKG, PKG)):
        if os.path.isdir(p):
            return os.path.join(p, "deskdata")
    env = os.environ.get("TRIM_DATA_SHARE_PATHS", "")
    if env:
        first = env.split(":")[0]
        if first and os.path.isdir(first):
            return os.path.join(first, "deskdata")
    return "/vol1/@appshare/%s/deskdata" % PKG


SCOPE_FILE = "cleanup_scope.json"
HISTORY_FILE = "clean_history.json"
SCOPE_MAX_BYTES = 64 * 1024


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read(SCOPE_MAX_BYTES)
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else default
    except Exception:
        return default


def _write_json(path, obj):
    d = os.path.dirname(path)
    try:
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def get_scope():
    """读取扫描范围配置。"""
    obj = _read_json(os.path.join(_data_dir(), SCOPE_FILE), {})
    return {
        "scan_roots": obj.get("scan_roots") or [],
        "exclude_paths": obj.get("exclude_paths") or [],
        "clean_default_mode": obj.get("clean_default_mode") or "conservative",
        "auto_scan_on_enter": bool(obj.get("auto_scan_on_enter", True)),
    }


def save_scope(obj):
    """保存扫描范围配置（白名单化字段）。"""
    roots = []
    for r in (obj.get("scan_roots") or [])[:64]:
        r = str(r).strip()
        if r.startswith("/") and r not in roots:
            roots.append(r)
    excl = []
    for r in (obj.get("exclude_paths") or [])[:64]:
        r = str(r).strip()
        if r.startswith("/") and r not in excl:
            excl.append(r)
    mode = obj.get("clean_default_mode")
    if mode not in ("conservative", "aggressive"):
        mode = "conservative"
    data = {
        "scan_roots": roots,
        "exclude_paths": excl,
        "clean_default_mode": mode,
        "auto_scan_on_enter": bool(obj.get("auto_scan_on_enter", True)),
    }
    ok = _write_json(os.path.join(_data_dir(), SCOPE_FILE), data)
    return ok, data


def append_history(record):
    """追加一条清理历史（保留最近 100 条）。"""
    p = os.path.join(_data_dir(), HISTORY_FILE)
    obj = _read_json(p, {"list": []})
    lst = obj.get("list")
    if not isinstance(lst, list):
        lst = []
    lst.insert(0, record)
    obj["list"] = lst[:100]
    _write_json(p, obj)
    return True


def get_history():
    """读取清理历史。"""
    obj = _read_json(os.path.join(_data_dir(), HISTORY_FILE), {"list": []})
    lst = obj.get("list")
    return lst if isinstance(lst, list) else []


# ===========================================================================
# 对外 API 入口
#
# 与 CowButler 的返回结构对齐：
#   scan    -> {success, items, total_size, total_size_text, errors, groups}
#   execute -> {success, freed_bytes, freed_text, done, failed, results}
#
# ★ 扫描只读；执行才写。
# ★ 风险判定（default_checked）在服务端完成，前端无权放开高风险项。
# ===========================================================================
def _group_meta():
    """分组元信息（含每个分组的统计）。"""
    return [{"key": g["key"], "title": g["title"], "icon": g["icon"]}
            for g in GROUPS]


def api_scan(kinds=None):
    """扫描接口（只读）。

    kinds: 可选，只扫指定类别（None = 全扫）。
    """
    t0 = time.time()
    try:
        items, errors = scan_all(kinds)
    except Exception as e:
        return {"success": False, "error": "扫描失败: %s" % str(e)[:160],
                "items": [], "errors": [], "groups": _group_meta()}

    total = sum(int(i.get("size") or 0) for i in items)
    # 按分组统计
    stat = {}
    for i in items:
        g = (KINDS.get(i.get("kind")) or ("", "", ""))[0]
        st = stat.setdefault(g, {"count": 0, "size": 0})
        st["count"] += 1
        st["size"] += int(i.get("size") or 0)
    for g in stat:
        stat[g]["size_text"] = human_size(stat[g]["size"])

    return {
        "success": True,
        "items": items,
        "count": len(items),
        "total_size": total,
        "total_size_text": human_size(total),
        "groups": _group_meta(),
        "group_stat": stat,
        "errors": errors,
        "elapsed": round(time.time() - t0, 1),
    }


# ★★ v1.2.35：单次请求允许的最大清理项数。
#
#   背景：v1.2.23 初始版设的上限是 **500**，那时实机只有 937 项 ⇒ 够用。
#   v1.2.33 新增「选择所有项目（全部）」后，实机扫描已达 **1439 项**
#   ⇒ 点一次「全部」必然撞上限，报「清理失败：单次清理项过多」。
#   ⇒ 这是**新功能撞旧护栏**，不是误操作 ⇒ 护栏要随规模上调。
#
#   ⚠️ 这条上限**只防「一次请求塞爆 CGI」的滥用**，**不是安全护栏**：
#      真正的安全边界是下面 execute_one 里**逐项的二次校验**
#      （保护名单 + 路径形态 + kind 分派），与总项数无关。
#      ⇒ 放大上限**不会**放宽任何删除权限。
#
#   ⚠️⚠️ **为什么不能无限大**：执行是**串行**的，而 Docker 类每项都要
#      fork 一次 docker 进程（约 0.3~1 秒/项）⇒ 1439 项全是最慢类型时
#      总耗时可达 **700+ 秒**。
#      而 index.cgi 的转发 curl 是 `--max-time 180` ⇒ 单批必须能在
#      **180 秒内跑完**，否则 curl 先超时、但服务端仍在继续删 ⇒
#      前端拿到「服务未就绪」而实际已删了一半（状态不可知）。
#      ⇒ **单批上限必须按「最慢类型 × 180 秒」反推**，而不是随便取整。
#
#   ⇒ 取 200：即使 200 项全是 Docker（200 × 1s = 200s）也接近上限，
#     而实测中 Docker 类占比极低（实机 1439 项里绝大多数是文件删除），
#     ⇒ 实际耗时远低于上限。
MAX_ITEMS_PER_CALL = 200


def api_execute(items):
    """执行接口（写）。

    items: [{"kind": ..., "path": ..., "arg": ...}, ...]
    ★ 每项在删除前会**再校验一次**保护名单 + 路径形态。
    ★ 逐项执行、逐项记录成功失败 ⇒ 失败不影响其它项。
    """
    if not isinstance(items, list):
        return {"success": False, "error": "参数格式错误"}
    if len(items) > MAX_ITEMS_PER_CALL:
        return {"success": False, "error": "单次清理项过多"}

def _execute_items(items):
    """逐项执行清理，返回 (results, done, failed, freed)。

    ★ 每项在删除前会**再校验一次**保护名单 + 路径形态。
    ★ 逐项执行、逐项记录成功失败 ⇒ 失败不影响其它项。
    """
    results = []
    freed = 0
    done = 0
    failed = 0
    for it in items:
        if not isinstance(it, dict):
            failed += 1
            results.append({"kind": "", "path": "", "ok": False,
                            "message": "项格式错误", "freed": 0})
            continue
        kind = str(it.get("kind") or "")
        path = str(it.get("path") or "")
        arg = str(it.get("arg") or "")
        try:
            ok, msg, fb = execute_one(kind, path, arg)
        except Exception as e:
            ok, msg, fb = False, "执行异常: %s" % str(e)[:120], 0
        if ok:
            done += 1
            freed += int(fb or 0)
        else:
            failed += 1
        results.append({
            "kind": kind, "path": path, "ok": bool(ok),
            "message": msg, "freed": int(fb or 0),
            "freed_text": human_size(fb),
        })
    return results, done, failed, freed


def _write_history(results, done, failed, freed, extra=None):
    """把一次清理的结果写入历史（保留最近 100 条）。"""
    rec = {
        "time": int(time.time()),
        "done": done, "failed": failed,
        "freed": freed, "freed_text": human_size(freed),
        "items": [{"kind": r["kind"], "path": r["path"], "ok": r["ok"],
                    "message": r["message"]} for r in results[:50]],
    }
    if isinstance(extra, dict):
        rec.update(extra)
    try:
        append_history(rec)
    except Exception:
        pass
    return rec


def api_execute(items, no_history=False):
    """执行接口（写）。

    items: [{"kind": ..., "path": ..., "arg": ...}, ...]
    ★ 每项在删除前会**再校验一次**保护名单 + 路径形态。
    ★ 逐项执行、逐项记录成功失败 ⇒ 失败不影响其它项。

    ★★ v1.2.35：新增 `no_history` 开关。
    #   前端分批执行时传 True ⇒ 各批**不写历史**，
    #   由前端汇总后调 api_history_add 写**一条合并记录**
    #   （老板拍板：批量清理历史只留一条，不刷屏）。
    """
    if not isinstance(items, list):
        return {"success": False, "error": "参数格式错误"}
    if len(items) > MAX_ITEMS_PER_CALL:
        return {"success": False, "error": "单次清理项过多"}

    results, done, failed, freed = _execute_items(items)
    if not no_history:
        _write_history(results, done, failed, freed)

    return {
        "success": True,
        "done": done, "failed": failed,
        "freed_bytes": freed,
        "freed_text": human_size(freed),
        "results": results,
    }


def api_history_add(obj):
    """★ v1.2.35：追加一条清理历史（合并记录用）。

    前端分批执行完成后，把各批结果汇总成**一条**历史写进来。
    入参：{done, failed, freed, items:[{kind,path,ok,message}], batches, batch_total}
    """
    if not isinstance(obj, dict):
        return {"success": False, "error": "参数格式错误"}
    items = obj.get("items")
    if not isinstance(items, list):
        items = []
    clean = []
    for it in items[:50]:
        if not isinstance(it, dict):
            continue
        clean.append({
            "kind": str(it.get("kind") or ""),
            "path": str(it.get("path") or ""),
            "ok": bool(it.get("ok")),
            "message": str(it.get("message") or "")[:160],
        })
    freed = int(obj.get("freed") or 0)
    done = int(obj.get("done") or 0)
    failed = int(obj.get("failed") or 0)
    extra = {}
    if obj.get("batches"):
        extra["batches"] = int(obj.get("batches") or 0)
    if obj.get("batch_total"):
        extra["batch_total"] = int(obj.get("batch_total") or 0)
    rec = _write_history(clean, done, failed, freed, extra=extra)
    return {"success": True, "record": rec}


def _chunk_by_kind(items, limit):
    """把待执行项切成若干批，**同一 kind 的项尽量不跨批**。

    ★ 为什么按 kind 分组切批（而不是简单顺序切片）：
    #   顺序切片会把同一 kind 拦腰截断 ⇒ 同一类残留被拆到两批里，
    #   一旦第二批失败，前面的批次已经把同类删了一半 ⇒ 语义割裂、难排查。
    #   ⇒ 先按 kind 聚合，某个 kind 自身就超限时再按顺序拆它。
    """
    groups = []
    by_kind = {}
    order = []
    for it in items:
        kind = str(it.get("kind") or "") if isinstance(it, dict) else ""
        if kind not in by_kind:
            by_kind[kind] = []
            order.append(kind)
        by_kind[kind].append(it)
    for kind in order:
        lst = by_kind[kind]
        while len(lst) > limit:
            groups.append(lst[:limit])
            lst = lst[limit:]
        if lst:
            groups.append(lst)
    # ★ 批次过多时把不足 limit 的小批**合并**（减少往返），
    #   但不跨越 kind 边界。
    merged = []
    for g in groups:
        if merged:
            last_kind = str(merged[-1][0].get("kind") or "") \
                if isinstance(merged[-1][0], dict) else ""
            this_kind = str(g[0].get("kind") or "") if isinstance(g[0], dict) else ""
            if (last_kind == this_kind and
                    len(merged[-1]) + len(g) <= limit):
                merged[-1].extend(g)
                continue
        merged.append(list(g))
    return merged


def api_execute_batch(items):
    """★ v1.2.35：批量执行接口（写）。

    ★ 为什么要它：v1.2.23 起的单次上限 500 项，在实机 1439 项下被
    #   「选择所有项目（全部）」必然撞穿 ⇒ 报「清理失败：单次清理项过多」。
    #   ⇒ 本接口在**服务端**把大批切成小批顺序执行，
    #     前端只需发一次请求，历史也天然是**一条合并记录**。

    ★ 安全边界不变：每一项仍然走 execute_one 的**二次校验**
    #   （保护名单 + 路径形态 + kind 分派），与批大小无关。
    ★ 单批异常**不中断**后续批次 ⇒ 最大化清理成功率。
    """
    if not isinstance(items, list):
        return {"success": False, "error": "参数格式错误"}
    if not items:
        return {"success": False, "error": "没有要清理的项"}
    # ★ 总项数硬上限：防止畸形/恶意请求一次性触发上万次删除。
    if len(items) > MAX_ITEMS_PER_CALL * 4:
        return {"success": False, "error": "单次清理项过多"}

    batches = _chunk_by_kind(items, MAX_ITEMS_PER_CALL)
    all_results = []
    total_done = 0
    total_failed = 0
    total_freed = 0
    batch_reports = []
    for idx, batch in enumerate(batches):
        try:
            res, done, failed, freed = _execute_items(batch)
        except Exception as e:
            # ★ 单批整体异常也不中断后续批次
            res, done, failed, freed = [], 0, len(batch), 0
            batch_reports.append({
                "index": idx + 1, "total": len(batches),
                "count": len(batch), "done": 0, "failed": failed,
                "error": "批次执行异常: %s" % str(e)[:120],
            })
            total_failed += failed
            continue
        all_results.extend(res)
        total_done += done
        total_failed += failed
        total_freed += int(freed or 0)
        batch_reports.append({
            "index": idx + 1, "total": len(batches),
            "count": len(batch), "done": done, "failed": failed,
        })

    # ★ 历史**合并成一条**（老板拍板：批量清理只留一条记录）
    _write_history(all_results, total_done, total_failed, total_freed,
                   extra={"batches": len(batches), "batch_total": len(items)})

    return {
        "success": True,
        "done": total_done, "failed": total_failed,
        "freed_bytes": total_freed,
        "freed_text": human_size(total_freed),
        "batches": len(batches),
        "batch_reports": batch_reports,
        "results": all_results,
    }


def api_scope_get():
    """读取范围配置。"""
    return {"success": True, "scope": get_scope()}


def api_scope_save(obj):
    """保存范围配置。"""
    ok, data = save_scope(obj if isinstance(obj, dict) else {})
    return {"success": bool(ok), "scope": data,
            "error": "" if ok else "配置保存失败"}


def api_history():
    """读取清理历史。"""
    lst = get_history()
    for r in lst:
        if isinstance(r, dict) and "freed_text" not in r:
            r["freed_text"] = human_size(r.get("freed", 0))
    return {"success": True, "list": lst}


def api_kinds():
    """返回类别元信息（前端渲染分组与标签用）。"""
    out = []
    for k in KIND_ORDER:
        g, title, risk = KINDS[k]
        out.append({"kind": k, "group": g, "label": title, "risk": risk})
    return {"success": True, "kinds": out, "groups": _group_meta()}
