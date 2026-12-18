#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# FnHub —— 系统重装备份（v1.2.61，备份侧）
#
# 背景（老板 2026-12-15 需求）
#   「NAS 每次出问题重装系统后，原系统安装的 docker 应用、软件、系统相关配置
#     都需要重新搞一次」⇒ 希望「备份 + 一键恢复」。
#
# ★ 调研结论（实测，非猜测）
#   老板 NAS：`docker info | grep "Docker Root Dir"` = **/vol1/docker**（数据盘）
#   ⇒ 镜像/容器/卷数据重装后**不丢**（/vol1 不被格式化）
#   ⇒ 备份包只需 MB 级（实测 compose 目录共 3.7MB + 壳 fpk 456KB）
#   ⇒ **唯一会丢的关键文件是 /etc/docker/daemon.json**
#      它记录 data-root=/vol1/docker；丢了它 Docker 回落 /var/lib/docker
#      ⇒ 表现为「容器全部消失」（这正是老板说的「要重新搞一次」的真凶）
#
# ★ 官方已有能力，不要重复造
#   fnOS「系统设置 → 备份和还原 → 系统配置」导出 bin，覆盖：
#     用户/用户组、存储空间挂载顺序、共享协议、防火墙、SSH、DDNS
#   明确**不含**：网络设置、端口、飞牛账号、FN Connect、UPS、应用数据、Docker 配置
#   ⇒ 系统设置类配置**由官方 bin 负责**（老板定稿：向导里做成**必填项**）
#   ⇒ FnHub 绝不自己去 dump fnOS 私有数据库 —— 格式私有且随版本变，
#      硬编码进第三方应用，fnOS 一升级就可能写坏系统。
#
# ★ 本模块的边界
#   只做**备份侧**（v1.2.61）。恢复向导是 v1.2.62，需要真实环境验证过才敢发。
#
# ★ 加密（老板定稿方案 A：口令不存盘）
#   openssl enc -aes-256-cbc -pbkdf2 -iter 100000
#   口令经 **stdin** 传入 ⇒ 不出现在进程列表（ps 抓不到）
#   ⚠️ 口令不存盘 ⇒ 丢了就解不开。这是老板明确选的（包要能放心放外部存储/网盘）。
#
# ★ 产出两个文件
#   fnhub_backup_<ts>.tar.gz.enc   加密包（含 manifest.json 与全部数据）
#   fnhub_backup_<ts>.README.txt   **明文**说明（万一 FnHub 自己没装回来，
#                                  老板还能照着做；内含校验和，不含任何密钥）
# ---------------------------------------------------------------------------

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time

# 同目录公共模块（运行时数据目录解析的单一权威来源）。
# ⚠️ 必须带回退：部分验证脚本用 importlib.spec_from_file_location 载入本文件，
#    那时 sys.path 里没有本目录。
try:
    from fnhub_paths import data_dir
except Exception:  # pragma: no cover
    def data_dir():
        for k in ("FNHUB_DATA_DIR", "TRIM_PKGVAR"):
            p = os.environ.get(k)
            if p and os.path.isdir(p):
                return p
        for c in ("/var/apps/fnhub/var",
                  "/usr/local/apps/@appcenter/fnhub/var"):
            if os.path.isdir(c):
                return c
        return "/tmp"


APP_VERSION = "1.2.68"
SCHEMA = 1  # 备份包格式版本；恢复侧遇到更高版本必须拒绝而不是瞎解

# ---------------------------------------------------------------------------
# 采集清单
# ---------------------------------------------------------------------------
# ★ 每项 = (包内相对路径, 源路径, 是否必需, 说明)
#   「必需」= 缺了它恢复就不完整 ⇒ 备份时记录 missing，界面标黄但不阻断
#   （老板的 NAS 未必每项都有；阻断会让功能在别人机器上完全不可用）

DOCKER_DAEMON_JSON = "/etc/docker/daemon.json"

# 自建 systemd 服务目录。★ 抽成常量而不是两处各写一遍字符串：
#   备份侧（create_backup）与恢复侧（restore_apply）必须看同一个目录，
#   否则改了备份侧漏改恢复侧 ⇒ 备份了却还原到别处，探针也测不到。
SYSTEMD_DIR = "/etc/systemd/system"

# compose 项目根目录（docker compose ls 的 CONFIG FILES 都在这些目录里）。
# ⚠️ 不能写死单一路径：老板 NAS 是 /vol1/1000/dockers，社区也有别的写法
#    ⇒ 以 `docker compose ls` 的实际输出为准，这里只是兜底扫描。
COMPOSE_FALLBACK_DIRS = (
    "/vol1/1000/dockers",
    "/vol1/docker",
)

# FnHub 自己造的 Docker 桌面入口壳（fnhub-dk-*）的 fpk 存放目录。
# ★ 壳装在 /var/apps/（系统盘）⇒ 重装会没；但 fpk 在数据盘
#   ⇒ 备份后能用 docker_desktop 的能力重新生成壳，桌面入口可恢复。
SHELL_FPK_DIRS = (
    "/vol1/@appshare/fnhub/deskdata/docker_desktop",
    "/vol2/@appshare/fnhub/deskdata/docker_desktop",
)

# 系统配置文件（标准 Linux 路径，格式稳定 ⇒ 备份无风险）
# ⚠️ /etc/fstab **只记录不自动写回** —— 重装后磁盘 UUID 可能变（尤其换系统盘），
#    直接覆盖 fstab 会导致系统起不来。恢复侧只做差异提示。
SYSTEM_FILES = (
    ("etc/fstab", "/etc/fstab", False, "挂载表（只记录，恢复时仅做差异提示）"),
    ("etc/hosts", "/etc/hosts", False, "本机域名映射"),
    ("etc/crontab", "/etc/crontab", False, "系统级定时任务"),
    ("etc/resolv.conf", "/etc/resolv.conf", False, "DNS 配置（可能被 NetworkManager 接管）"),
    ("systemd/custom-services.tar", None, False, "自建 systemd 服务（/etc/systemd/system）"),
)

# 备份包默认落点（数据盘 ⇒ 重装不丢）
BACKUP_SUBDIR = "sysbackup"
BIN_SUBDIR = "sysbackup/bin"       # 上传的官方 bin 暂存处
MAX_BACKUPS = 10                    # 保留最近 N 份，超出自动清理最旧的


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _run(cmd, timeout=30, stdin_data=None):
    """执行命令，返回 (rc, stdout, stderr)。

    ★ stdin_data：口令等敏感数据必须走这里，**不能**拼进命令行
      （命令行参数在 `ps aux` 里对全机可见）。
    """
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           input=stdin_data)
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except FileNotFoundError:
        return 127, "", "命令不存在: %s" % (cmd[0] if cmd else "?")
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时（%ss）" % timeout
    except Exception as e:  # pragma: no cover
        return 1, "", str(e)


def _docker_cli():
    """定位 docker 可执行文件（与 docker_desktop.py 保持同一套候选）。"""
    for c in ("/usr/local/apps/docker/target/bin/docker", "/usr/bin/docker",
              "/usr/local/bin/docker", "docker"):
        if os.path.isabs(c):
            if os.path.exists(c):
                return c
        else:
            rc, out, _ = _run(["which", c], timeout=5)
            if rc == 0 and out.strip():
                return out.strip()
    return None


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0
    return "%.1f GB" % n


def _du(path):
    """目录/文件总字节数（跟随符号链接统计实际内容）。"""
    total = 0
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    for root, dirs, files in os.walk(path):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return total


# ---------------------------------------------------------------------------
# 采集
# ---------------------------------------------------------------------------
def docker_root_dir():
    """读 Docker Root Dir。返回 (值, 错误说明)。

    ★ 这是判断「重装会不会丢容器数据」的唯一依据。
    """
    cli = _docker_cli()
    if not cli:
        return None, "找不到 docker 可执行文件"
    rc, out, err = _run([cli, "info", "--format", "{{.DockerRootDir}}"], timeout=25)
    if rc != 0:
        return None, (err.strip() or out.strip() or "docker info 失败")
    return out.strip() or None, None


def compose_projects():
    """列出 compose 项目。返回 (列表, 错误说明)。

    每项 = {"name":..., "config":..., "dir":..., "status":...}
    ★ 用 `docker compose ls --all --format json` 拿全部（含已停止的）。
    """
    cli = _docker_cli()
    if not cli:
        return [], "找不到 docker 可执行文件"
    rc, out, err = _run([cli, "compose", "ls", "--all", "--format", "json"], timeout=30)
    if rc != 0:
        return [], (err.strip() or out.strip() or "docker compose ls 失败")
    raw = out.strip()
    if not raw:
        return [], None
    try:
        data = json.loads(raw)
    except Exception:
        # 老版本可能不支持 --format json ⇒ 退回文本解析
        return _compose_projects_text(cli)
    items = []
    for it in (data if isinstance(data, list) else [data]):
        if not isinstance(it, dict):
            continue
        cfg = it.get("ConfigFiles") or it.get("configFiles") or ""
        # 多个配置文件用逗号分隔 ⇒ 取第一个的目录作为项目目录
        first = cfg.split(",")[0].strip() if cfg else ""
        items.append({
            "name": it.get("Name") or it.get("name") or "",
            "config": cfg,
            "dir": os.path.dirname(first) if first else "",
            "status": it.get("Status") or it.get("status") or "",
        })
    return items, None


def _compose_projects_text(cli):
    """兜底：解析 `docker compose ls` 的文本输出。"""
    rc, out, err = _run([cli, "compose", "ls", "--all"], timeout=30)
    if rc != 0:
        return [], (err.strip() or out.strip() or "docker compose ls 失败")
    items = []
    for ln in out.splitlines()[1:]:  # 跳过表头
        parts = ln.split()
        if len(parts) < 3:
            continue
        name, status = parts[0], parts[1]
        cfg = parts[-1]
        items.append({
            "name": name, "config": cfg,
            "dir": os.path.dirname(cfg) if cfg.startswith("/") else "",
            "status": status,
        })
    return items, None


def container_snapshot():
    """容器快照（docker ps -a + inspect）。返回 (列表, 错误说明)。

    ★ 用途：恢复侧的**兜底重建** —— 极端情况下 daemon.json 与 compose 都丢了，
      还能靠这份快照手工重建容器（镜像/卷在数据盘上，不会丢）。
    """
    cli = _docker_cli()
    if not cli:
        return [], "找不到 docker 可执行文件"
    rc, out, err = _run([cli, "ps", "-a", "--format", "{{json .}}"], timeout=25)
    if rc != 0:
        return [], (err.strip() or out.strip() or "docker ps 失败")
    items = []
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            items.append(json.loads(ln))
        except Exception:
            continue
    return items, None


def uid_map():
    """记录 UID/GID 映射（老板明确要求）。

    ★★ 为什么必须记（社区实测踩过的坑）：
      fnOS 用户目录名**就是 UID**（/vol1/1000、/vol1/1001）。
      重装后若建用户顺序变了，`1000` 会变成别人
      ⇒ 出现「A 用户看到 B 用户的文件」。
      官方 bin 能还原用户，但保险起见留一份映射表，
      恢复侧用它与当前系统比对，**逐条报告 UID 是否漂移**。
    """
    rc, out, err = _run(["getent", "passwd"], timeout=15)
    if rc != 0:
        return {"users": [], "groups": [], "error": err.strip() or "getent 失败"}
    users = []
    for ln in out.splitlines():
        p = ln.split(":")
        if len(p) < 7:
            continue
        try:
            uid = int(p[2]); gid = int(p[3])
        except ValueError:
            continue
        # 只记真实用户（UID >= 1000）与 root；系统内置账号对恢复无意义
        if uid < 1000 and uid != 0:
            continue
        users.append({"name": p[0], "uid": uid, "gid": gid,
                      "home": p[5], "shell": p[6]})
    rc2, out2, err2 = _run(["getent", "group"], timeout=15)
    groups = []
    if rc2 == 0:
        for ln in out2.splitlines():
            p = ln.split(":")
            if len(p) < 4:
                continue
            try:
                gid = int(p[2])
            except ValueError:
                continue
            if gid < 1000 and gid != 0:
                continue
            groups.append({"name": p[0], "gid": gid, "members": p[3]})
    return {"users": users, "groups": groups, "error": None}


def installed_apps():
    """已装应用清单（/var/apps/*）。返回 (列表, 错误说明)。

    ★ 用途：恢复侧生成「缺失应用」引导清单 —— 官方 bin 只还原应用**设置**，
      **不自动安装应用**（官方文档原文），所以重装后必须逐个重装。
    """
    base = "/var/apps"
    if not os.path.isdir(base):
        return [], "/var/apps 不存在"
    apps = []
    try:
        names = sorted(os.listdir(base))
    except OSError as e:
        return [], str(e)
    for nm in names:
        d = os.path.join(base, nm)
        if not os.path.isdir(d):
            continue
        item = {"name": nm, "path": d}
        # 版本号优先读 manifest
        mf = os.path.join(d, "manifest")
        if os.path.isfile(mf):
            try:
                with open(mf, "r", encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        if ln.strip().startswith("version"):
                            item["version"] = ln.split("=", 1)[1].strip()
                            break
            except OSError:
                pass
        # 记录是否软链（软链指向数据盘 ⇒ 重装不丢；指向系统盘 ⇒ 会丢）
        try:
            item["realpath"] = os.path.realpath(d)
        except OSError:
            pass
        apps.append(item)
    return apps, None


# ---------------------------------------------------------------------------
# SSD 读写缓存检测
# ---------------------------------------------------------------------------
# ★★ 为什么这块要特别小心（v1.2.62 改）：
#
#   官方《如何使用 SSD 缓存加速》明确警告「读写缓存若未卸载直接迁移，
#   可能导致存储空间损坏且不可修复」⇒ 漏报的后果是**数据全丢**。
#
#   ★ 但官方文档**从未公开缓存在磁盘上的路径**（只讲了创建/分配/删除流程）。
#     v1.2.61 我按猜的 3 个路径探测，探测不到就**把警告整个隐藏** ——
#     ⇒ 「确实没有缓存」与「有缓存但我没猜中路径」在界面上**长得一模一样**。
#     ⇒ 对**任何**有缓存的机器，警告都大概率不显示 = 这个警告形同虚设。
#
#   ⇒ 正解：不做「猜路径」这种不可靠的探测，而是**永远显示**，
#     只区分两种状态：
#       · detected   明确命中（哪怕只是可疑迹象）⇒ 强警告，必须先卸载
#       · unknown    探测不到 ⇒ **照样显示提示**，要求用户自行到
#                   「存储空间管理 → SSD 缓存加速」确认
#     ★ 绝不提供「已确认没有缓存」这种绿灯 —— FnHub 没有能力做出这个保证。
#       （老板 2026-12-15 明确要求：探测不到也要显示那行提示。）
CACHE_PROBE_PATHS = (
    "/vol1/@ssd-cache",
    "/vol1/@cache",
    "/vol2/@ssd-cache",
    "/vol2/@cache",
    "/var/lib/trim/cache",
)

# dm-cache / bcache 是读写缓存的底层实现。
# 只读探测这几个命令的输出里有没有缓存设备名 —— 命中即判定 detected。
CACHE_PROBE_CMDS = (
    (["dmsetup", "status"], "cache"),
    (["lsblk", "-o", "NAME,FSTYPE,TYPE"], "cache"),
)


def ssd_cache_hint():
    """检测 SSD 读写缓存。返回 dict —— **永远不是「确认没有」**。

    返回结构：
      {"state": "detected" | "unknown", "paths": [...], "evidence": [...]}

    ★ state 只有两种取值，**没有 "none"**：
      · detected  命中了缓存迹象（路径或设备名）⇒ 前端必须强警告
      · unknown   没查到任何迹象 ⇒ 前端**照样要提示**用户自行确认

    ⚠️ 为什么 unknown 也要提示：官方没公开缓存路径 ⇒ 探测能力天然不完整。
      如果 unknown 时不提示，等于把「我没查到」伪装成「没有缓存」，
      而漏报的代价是官方说的「存储空间损坏且不可修复」。
    """
    paths, evidence = [], []

    for p in CACHE_PROBE_PATHS:
        try:
            if os.path.exists(p):
                paths.append(p)
        except OSError:
            # 权限/IO 异常同样**不能**当成「没有缓存」
            pass

    for cmd, kw in CACHE_PROBE_CMDS:
        rc, out, _err = _run(cmd, timeout=10)
        if rc != 0 or not out:
            continue
        for ln in out.splitlines():
            if kw in ln.lower():
                evidence.append("%s → %s" % (cmd[0], ln.strip()[:120]))
                break

    state = "detected" if (paths or evidence) else "unknown"
    return {"state": state, "paths": paths, "evidence": evidence}


# ---------------------------------------------------------------------------
# 备份目录与官方 bin 暂存
# ---------------------------------------------------------------------------
def backup_dir():
    d = os.path.join(data_dir(), BACKUP_SUBDIR)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = os.path.join("/tmp", BACKUP_SUBDIR)
        os.makedirs(d, exist_ok=True)
    return d


def bin_dir():
    d = os.path.join(data_dir(), BIN_SUBDIR)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = os.path.join("/tmp", BIN_SUBDIR)
        os.makedirs(d, exist_ok=True)
    return d


def bin_status():
    """官方 bin 暂存状态。返回 dict。

    ★ 老板定稿：官方 bin 是**必填项** ⇒ create 时没有 bin 必须直接拒绝。
    """
    d = bin_dir()
    p = os.path.join(d, "official_config.bin")
    if not os.path.isfile(p):
        return {"present": False, "size": 0, "sha256": None, "mtime": None}
    st = os.stat(p)
    return {
        "present": True,
        "size": st.st_size,
        "sha256": _sha256(p),
        "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
    }


def save_uploaded_bin(data, filename=""):
    """保存上传的官方 bin。返回 (ok, message)。

    ★ 只接受 .bin 后缀 + 体积上限，防止误传别的东西占满磁盘。
    """
    if not data:
        return False, "上传内容为空"
    if len(data) > 64 * 1024 * 1024:
        return False, "文件过大（超过 64MB），这不是官方配置 bin 吧？"
    if filename and not filename.lower().endswith(".bin"):
        return False, "只接受 .bin 文件（官方导出的系统配置）"
    d = bin_dir()
    p = os.path.join(d, "official_config.bin")
    tmp = p + ".part"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)          # 原子替换，避免写一半被读
    except OSError as e:
        return False, "写入失败：%s" % e
    st = bin_status()
    return True, "已上传（%s，sha256 %s…）" % (_human(st["size"]), (st["sha256"] or "")[:16])


# ---------------------------------------------------------------------------
# 扫描（备份前的预览，界面上让老板先看清要打包什么）
# ---------------------------------------------------------------------------
def scan():
    """扫描将要备份的内容。返回 dict（可直接 JSON 序列化）。

    ★ 绝不修改任何系统文件 —— 全程只读。
    """
    root, root_err = docker_root_dir()
    projects, proj_err = compose_projects()
    items = []
    total = 0
    missing = []

    # ① Docker daemon.json —— 最关键的一项
    if os.path.isfile(DOCKER_DAEMON_JSON):
        sz = os.path.getsize(DOCKER_DAEMON_JSON)
        total += sz
        items.append({"key": "docker_daemon", "path": DOCKER_DAEMON_JSON,
                      "size": sz, "required": True, "present": True,
                      "note": "★ 丢失后容器会全部\"消失\""})
    else:
        missing.append({"key": "docker_daemon", "path": DOCKER_DAEMON_JSON,
                        "note": "未找到 —— 若 Docker 存储在数据盘，此文件通常存在"})
        items.append({"key": "docker_daemon", "path": DOCKER_DAEMON_JSON,
                      "size": 0, "required": True, "present": False,
                      "note": "未找到"})

    # ② compose 项目目录
    for p in projects:
        d = p.get("dir") or ""
        if d and os.path.isdir(d):
            sz = _du(d)
            total += sz
            items.append({"key": "compose", "path": d, "size": sz,
                          "required": True, "present": True,
                          "note": "compose 项目：%s" % p.get("name", "")})
        else:
            missing.append({"key": "compose", "path": d or p.get("config", ""),
                            "note": "项目 %s 的目录不存在" % p.get("name", "")})

    # ③ FnHub 壳 fpk
    for d in SHELL_FPK_DIRS:
        if os.path.isdir(d):
            sz = _du(d)
            total += sz
            items.append({"key": "shell_fpk", "path": d, "size": sz,
                          "required": False, "present": True,
                          "note": "FnHub 桌面入口壳（重装后可重新生成）"})

    # ④ 系统文件
    for rel, src, req, note in SYSTEM_FILES:
        if src is None:
            continue
        if os.path.isfile(src):
            sz = os.path.getsize(src)
            total += sz
            items.append({"key": "system", "path": src, "size": sz,
                          "required": req, "present": True, "note": note})
        else:
            items.append({"key": "system", "path": src, "size": 0,
                          "required": req, "present": False, "note": note + "（不存在）"})

    # ⑤ systemd 自建服务
    sd = SYSTEMD_DIR
    custom = []
    if os.path.isdir(sd):
        try:
            for fn in os.listdir(sd):
                if fn.endswith(".service"):
                    fp = os.path.join(sd, fn)
                    # 排除指向 /lib/systemd 的软链（那是发行版自带的，不是用户自建）
                    if os.path.islink(fp):
                        try:
                            tgt = os.readlink(fp)
                        except OSError:
                            continue
                        if tgt.startswith("/lib/") or tgt.startswith("/usr/lib/"):
                            continue
                    custom.append(fp)
        except OSError:
            pass
    if custom:
        sz = sum(os.path.getsize(p) for p in custom if os.path.isfile(p))
        total += sz
        items.append({"key": "systemd", "path": sd, "size": sz,
                      "required": False, "present": True,
                      "note": "自建 systemd 服务 %d 个" % len(custom)})

    # ⑥ UID 映射（老板明确要求记录）
    um = uid_map()
    items.append({"key": "uid_map", "path": "getent passwd/group",
                  "size": 0, "required": True, "present": not um.get("error"),
                  "note": "UID/GID 映射（%d 用户 / %d 组）"
                          % (len(um.get("users", [])), len(um.get("groups", [])))})

    # ⑦ 应用清单
    apps, apps_err = installed_apps()
    items.append({"key": "apps", "path": "/var/apps", "size": 0,
                  "required": True, "present": not apps_err,
                  "note": "已装应用 %d 个（恢复时逐个引导重装）" % len(apps)})

    # ⑧ 容器快照
    cs, cs_err = container_snapshot()
    items.append({"key": "containers", "path": "docker ps -a", "size": 0,
                  "required": False, "present": not cs_err,
                  "note": "容器快照 %d 个（兜底重建用）" % len(cs)})

    # ⑨ 官方 bin（必填）
    bs = bin_status()
    items.append({"key": "official_bin", "path": "官方系统配置 bin",
                  "size": bs["size"], "required": True, "present": bs["present"],
                  "note": "★ 必填 —— 官方「系统设置 → 备份和还原 → 系统配置」导出"})

    return {
        "ok": True,
        "appVersion": APP_VERSION,
        "schema": SCHEMA,
        "dockerRootDir": root,
        "dockerRootErr": root_err,
        # ★ 重装会不会丢容器数据：Root Dir 在 /vol* 即数据盘 ⇒ 不丢
        "dockerDataOnDataDisk": bool(root and root.startswith("/vol")),
        "composeCount": len(projects),
        "composeErr": proj_err,
        "projects": projects,
        "items": items,
        "missing": missing,
        "totalSize": total,
        "totalHuman": _human(total),
        "bin": bs,
        # ★ v1.2.62：改成三态结构（state 只有 detected/unknown，没有 none）
        "ssdCache": ssd_cache_hint(),
        "appsCount": len(apps),
        "containersCount": len(cs),
        "uidUsers": len(um.get("users", [])),
    }


# ---------------------------------------------------------------------------
# 打包与加密
# ---------------------------------------------------------------------------
README_TEMPLATE = """FnHub 系统重装备份包
======================================================================
备份时间 : %(ts)s
FnHub    : v%(app)s
格式版本 : schema %(schema)d
包文件   : %(pkg)s
包大小   : %(size)s
SHA256   : %(sha)s
包内明文清单校验 : manifest.json 内含各文件 sha256

⚠️ 本 README 是**明文**，不含任何密钥。
   包内容用 AES-256-CBC + PBKDF2(100000) 加密，
   口令由备份时输入，**FnHub 不保存** ⇒ 口令丢了就解不开。

----------------------------------------------------------------------
怎么解密（万一 FnHub 没装回来，照这个做）
----------------------------------------------------------------------
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 \\
      -in %(pkg)s -out backup.tar.gz
  tar tzf backup.tar.gz        # 查看内容
  tar xzf backup.tar.gz -C /tmp/backup_extract

----------------------------------------------------------------------
包内有什么
----------------------------------------------------------------------
  manifest.json          元信息 + 每项的 sha256（**解密后**才可读）
  official/official_config.bin   官方「系统配置」导出（用户/存储空间/共享协议/防火墙/SSH/DDNS）
  docker/daemon.json     ★ Docker 存储路径配置 —— 丢了它容器会全部"消失"
  docker/compose/        docker compose 项目目录（按项目名）
  docker/containers.json 容器快照（兜底重建用）
  shell/fpk/             FnHub 桌面入口壳的 fpk
  system/                fstab / hosts / crontab / resolv.conf / systemd 服务
  system/uid_map.json    ★ UID/GID 映射 —— 重装后建用户顺序变了会出现「A 看到 B 的文件」
  apps/installed.json    已装应用清单（恢复时逐个引导重装）

----------------------------------------------------------------------
★ 恢复注意事项（先读这段再动手）
----------------------------------------------------------------------
1. /etc/fstab **只记录、绝不自动覆盖** —— 重装后磁盘 UUID 可能变，
   直接覆盖 fstab 会导致系统起不来。
2. /etc/docker/daemon.json 写回前必须先备份现有文件，并原子替换。
3. 官方 bin 的「应用设置」只还原设置，**不自动安装应用**
   —— 需先在应用商店装好应用，还原才生效。
4. 官方 bin 建议**系统版本一致**时还原；跨版本可能个别项失效。
5. 若启用了 SSD 读写缓存，重装前**必须先卸载缓存**
   —— 官方警告：未卸载直接迁移可能导致存储空间损坏且不可修复。
6. Docker Root Dir 若在数据盘（/volN），镜像/容器/卷数据重装后**不丢**，
   只需还原 daemon.json 即可让容器重新出现。
"""


def _safe_name(s):
    """把项目名/路径转成安全的包内文件名（防路径穿越）。"""
    out = []
    for ch in str(s):
        if ch.isalnum() or ch in "-_.":
            out.append(ch)
        else:
            out.append("_")
    name = "".join(out).strip("._") or "unnamed"
    return name[:120]


def _add_file(tar, src, arcname, manifest_files):
    """加入单个文件并记录 sha256。"""
    if not os.path.isfile(src):
        return False
    tar.add(src, arcname=arcname, recursive=False)
    manifest_files.append({
        "arc": arcname,
        "src": src,
        "size": os.path.getsize(src),
        "sha256": _sha256(src),
    })
    return True


def _add_dir(tar, src, arcname, manifest_files):
    """加入整个目录（跳过符号链接指向系统盘的情况，照实拷贝）。

    ⚠️ 不 follow 符号链接 —— compose 目录里若有软链到别处，
       跟随会把大体积数据（如媒体库）误打进备份包。
    """
    if not os.path.isdir(src):
        return 0
    n = 0
    for root, dirs, files in os.walk(src):
        # 不跟随目录软链
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for fn in files:
            fp = os.path.join(root, fn)
            if os.path.islink(fp):
                # 软链只记录不打包（恢复侧按需重建）
                manifest_files.append({
                    "arc": None, "src": fp, "symlink": os.readlink(fp),
                    "note": "符号链接未打包",
                })
                continue
            rel = os.path.relpath(fp, src)
            arc = os.path.join(arcname, rel)
            try:
                tar.add(fp, arcname=arc, recursive=False)
            except (OSError, tarfile.TarError):
                continue
            manifest_files.append({
                "arc": arc, "src": fp, "size": os.path.getsize(fp),
                "sha256": _sha256(fp),
            })
            n += 1
    return n


def create_backup(passphrase, note=""):
    """执行备份。返回 dict。

    ★★ 老板定稿：官方 bin 是**必填项** —— 没有 bin 直接拒绝，不打包。
    ★ 口令经 stdin 传给 openssl，不出现在进程列表。
    """
    if not passphrase or len(passphrase) < 6:
        return {"ok": False, "error": "口令至少 6 位"}

    bs = bin_status()
    if not bs["present"]:
        return {"ok": False,
                "error": "官方系统配置 bin 未上传 —— 这是必填项。"
                         "请先到「系统设置 → 备份和还原 → 系统配置」导出并上传。"}

    scan_res = scan()
    ts = time.strftime("%Y%m%d_%H%M%S")
    bdir = backup_dir()
    pkg_name = "fnhub_backup_%s.tar.gz.enc" % ts
    pkg_path = os.path.join(bdir, pkg_name)
    readme_path = os.path.join(bdir, "fnhub_backup_%s.README.txt" % ts)

    tmpdir = tempfile.mkdtemp(prefix="fnhub_sb_")
    manifest_files = []
    try:
        tar_path = os.path.join(tmpdir, "backup.tar.gz")
        # ---- 1. 打包 ----
        with tarfile.open(tar_path, "w:gz") as tar:
            # 官方 bin（必填项，已确认存在）
            bin_src = os.path.join(bin_dir(), "official_config.bin")
            _add_file(tar, bin_src, "official/official_config.bin", manifest_files)

            # Docker daemon.json
            _add_file(tar, DOCKER_DAEMON_JSON, "docker/daemon.json", manifest_files)

            # compose 项目（按项目名建子目录，避免同名文件互相覆盖）
            projects, _ = compose_projects()
            for p in projects:
                d = p.get("dir") or ""
                if not d or not os.path.isdir(d):
                    continue
                arc = "docker/compose/%s" % _safe_name(p.get("name") or os.path.basename(d))
                _add_dir(tar, d, arc, manifest_files)

            # 容器快照
            cs, cs_err = container_snapshot()
            cs_path = os.path.join(tmpdir, "containers.json")
            with open(cs_path, "w", encoding="utf-8") as f:
                json.dump({"items": cs, "error": cs_err}, f, ensure_ascii=False, indent=1)
            _add_file(tar, cs_path, "docker/containers.json", manifest_files)

            # FnHub 壳 fpk
            for d in SHELL_FPK_DIRS:
                if os.path.isdir(d):
                    _add_dir(tar, d, "shell/fpk", manifest_files)

            # 系统文件
            for rel, src, req, note2 in SYSTEM_FILES:
                if src is None:
                    continue
                _add_file(tar, src, "system/%s" % rel, manifest_files)

            # systemd 自建服务
            sd = SYSTEMD_DIR
            if os.path.isdir(sd):
                for fn in sorted(os.listdir(sd)):
                    if not fn.endswith(".service"):
                        continue
                    fp = os.path.join(sd, fn)
                    if os.path.islink(fp):
                        try:
                            tgt = os.readlink(fp)
                        except OSError:
                            continue
                        if tgt.startswith("/lib/") or tgt.startswith("/usr/lib/"):
                            continue
                    _add_file(tar, fp, "system/systemd/%s" % _safe_name(fn), manifest_files)

            # UID 映射（老板明确要求）
            um = uid_map()
            um_path = os.path.join(tmpdir, "uid_map.json")
            with open(um_path, "w", encoding="utf-8") as f:
                json.dump(um, f, ensure_ascii=False, indent=1)
            _add_file(tar, um_path, "system/uid_map.json", manifest_files)

            # 应用清单
            apps, apps_err = installed_apps()
            ap_path = os.path.join(tmpdir, "installed.json")
            with open(ap_path, "w", encoding="utf-8") as f:
                json.dump({"apps": apps, "error": apps_err}, f, ensure_ascii=False, indent=1)
            _add_file(tar, ap_path, "apps/installed.json", manifest_files)

            # manifest.json（放最后，包含以上全部文件的 sha256）
            manifest = {
                "schema": SCHEMA,
                "appVersion": APP_VERSION,
                "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                "note": note or "",
                "dockerRootDir": scan_res.get("dockerRootDir"),
                "dockerDataOnDataDisk": scan_res.get("dockerDataOnDataDisk"),
                "composeCount": scan_res.get("composeCount"),
                "appsCount": scan_res.get("appsCount"),
                "containersCount": scan_res.get("containersCount"),
                "officialBinSha256": bs["sha256"],
                "files": manifest_files,
                "missing": scan_res.get("missing"),
            }
            mf_path = os.path.join(tmpdir, "manifest.json")
            with open(mf_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=1)
            tar.add(mf_path, arcname="manifest.json", recursive=False)

        # ---- 2. 加密（口令走 stdin）----
        rc, out, err = _run(
            ["openssl", "enc", "-aes-256-cbc", "-salt", "-pbkdf2", "-iter", "100000",
             "-in", tar_path, "-out", pkg_path + ".part", "-pass", "stdin"],
            timeout=300, stdin_data=passphrase + "\n")
        if rc != 0 or not os.path.isfile(pkg_path + ".part"):
            return {"ok": False, "error": "加密失败：%s" % (err.strip() or out.strip() or "未知错误")}
        os.replace(pkg_path + ".part", pkg_path)   # 原子替换

        # ---- 3. 明文 README ----
        sha = _sha256(pkg_path)
        size = os.path.getsize(pkg_path)
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write(README_TEMPLATE % {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "app": APP_VERSION,
                "schema": SCHEMA,
                "pkg": pkg_name,
                "size": _human(size),
                "sha": sha,
            })

        # ---- 4. 清理旧备份 ----
        _prune_old()

        return {
            "ok": True,
            "package": pkg_name,
            "path": pkg_path,
            "readme": os.path.basename(readme_path),
            "size": size,
            "sizeHuman": _human(size),
            "sha256": sha,
            "fileCount": len([x for x in manifest_files if x.get("arc")]),
            "missing": scan_res.get("missing"),
            "dockerDataOnDataDisk": scan_res.get("dockerDataOnDataDisk"),
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _prune_old():
    """保留最近 MAX_BACKUPS 份，超出删除最旧的（含对应 README）。"""
    d = backup_dir()
    try:
        pkgs = sorted([f for f in os.listdir(d) if f.endswith(".tar.gz.enc")])
    except OSError:
        return
    while len(pkgs) > MAX_BACKUPS:
        old = pkgs.pop(0)
        try:
            os.remove(os.path.join(d, old))
        except OSError:
            pass
        rd = old.replace(".tar.gz.enc", ".README.txt")
        try:
            os.remove(os.path.join(d, rd))
        except OSError:
            pass


def list_backups():
    """列出已有备份包。"""
    d = backup_dir()
    out = []
    try:
        names = sorted(os.listdir(d), reverse=True)
    except OSError:
        return out
    for fn in names:
        if not fn.endswith(".tar.gz.enc"):
            continue
        p = os.path.join(d, fn)
        try:
            st = os.stat(p)
        except OSError:
            continue
        rd = fn.replace(".tar.gz.enc", ".README.txt")
        out.append({
            "name": fn,
            "size": st.st_size,
            "sizeHuman": _human(st.st_size),
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            "readme": rd if os.path.isfile(os.path.join(d, rd)) else None,
        })
    return out


def delete_backup(name):
    """删除指定备份包（校验文件名，防路径穿越）。"""
    if not name or "/" in name or "\\" in name or ".." in name:
        return False, "非法文件名"
    if not name.endswith(".tar.gz.enc"):
        return False, "不是备份包文件"
    d = backup_dir()
    p = os.path.join(d, name)
    if not os.path.isfile(p):
        return False, "文件不存在"
    try:
        os.remove(p)
        rd = os.path.join(d, name.replace(".tar.gz.enc", ".README.txt"))
        if os.path.isfile(rd):
            os.remove(rd)
    except OSError as e:
        return False, "删除失败：%s" % e
    return True, "已删除"


def verify_package(name, passphrase):
    """校验备份包能否解开且 manifest 完整。返回 dict。

    ★ 这个接口是给「恢复前先验证备份没坏」用的，
      也是探针验证「加密可解 / 错误口令解不开」的唯一入口。
    """
    if not name or "/" in name or "\\" in name or ".." in name:
        return {"ok": False, "error": "非法文件名"}
    p = os.path.join(backup_dir(), name)
    if not os.path.isfile(p):
        return {"ok": False, "error": "文件不存在"}
    tmpdir = tempfile.mkdtemp(prefix="fnhub_ver_")
    try:
        out_tar = os.path.join(tmpdir, "b.tar.gz")
        rc, so, se = _run(
            ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "100000",
             "-in", p, "-out", out_tar, "-pass", "stdin"],
            timeout=300, stdin_data=(passphrase or "") + "\n")
        if rc != 0 or not os.path.isfile(out_tar) or os.path.getsize(out_tar) == 0:
            return {"ok": False, "error": "解密失败（口令错误或包损坏）"}
        try:
            with tarfile.open(out_tar, "r:gz") as tar:
                names = tar.getnames()
                mf = None
                for m in tar.getmembers():
                    if m.name == "manifest.json":
                        f = tar.extractfile(m)
                        if f:
                            mf = json.loads(f.read().decode("utf-8", "replace"))
                        break
        except (tarfile.TarError, OSError) as e:
            return {"ok": False, "error": "解包失败：%s" % e}
        if mf is None:
            return {"ok": False, "error": "包内缺少 manifest.json"}
        return {
            "ok": True,
            "entries": len(names),
            "schema": mf.get("schema"),
            "appVersion": mf.get("appVersion"),
            "createdAt": mf.get("createdAt"),
            "dockerRootDir": mf.get("dockerRootDir"),
            "fileCount": len(mf.get("files", [])),
            "hasOfficialBin": any(n.startswith("official/") for n in names),
            "hasDaemonJson": "docker/daemon.json" in names,
            "hasUidMap": "system/uid_map.json" in names,
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 恢复（v1.2.63）
# ---------------------------------------------------------------------------
# ★★★ 这一块是**写系统关键文件**，安全性要求与备份侧完全不同。
#
#   【范围铁律】（宁可少做，绝不写错）
#     · daemon.json    原子写回 + **写前必备份原文件**
#     · compose 项目    还原到原路径，**已存在且非空则不覆盖**
#     · systemd 服务    只拷贝不 enable / 不 start
#     · /etc/fstab     **只做差异提示，绝不写回**
#     · hosts/crontab/resolv.conf  只做差异提示
#     · 官方 bin        只引导用户手动导入（FnHub 不解析其格式）
#     · UID 映射 / 应用清单  只报告，不改系统
#
#   【为什么 fstab 绝不写回】
#     重装后磁盘 UUID 极可能变（尤其换过盘）。拿旧 fstab 覆盖 ⇒ 系统起不来
#     ⇒ 比不恢复严重得多。只提示差异，由用户自己判断。

# 允许写回的目标 —— **白名单，不在表里的一律拒绝**。
# ★ 为什么用白名单不用黑名单：黑名单永远漏（/etc/shadow、/boot、SSH 密钥…）。
RESTORE_ALLOWED_TARGETS = {
    "docker/daemon.json": "/etc/docker/daemon.json",
}

# 绝对禁止写入的路径前缀（即使白名单被误配也必须拦住）
# ★ v1.2.63：把 fstab 之外的三项系统文件也纳进来 ——
#   它们只做「差异提示」，本来就**永远不该被写**。
#   白名单是第一道闸；这里是第二道 —— 万一以后有人往白名单里塞了它们，
#   或者 RESTORE_DIFF_ONLY 的实现被改成写回，这里必须拦住。
RESTORE_DENY_PREFIXES = (
    "/etc/fstab", "/etc/hosts", "/etc/crontab", "/etc/resolv.conf",
    "/boot", "/etc/shadow", "/etc/passwd", "/etc/sudoers",
    "/etc/ssh", "/root", "/proc", "/sys", "/dev",
)

# 只做差异提示、绝不写回
RESTORE_DIFF_ONLY = (
    "system/etc/fstab",
    "system/etc/hosts",
    "system/etc/crontab",
    "system/etc/resolv.conf",
)

# systemd 服务只拷贝到该目录，**不 enable 不 start**
RESTORE_SYSTEMD_DIR = "/etc/systemd/system"

MAX_RESTORE_BYTES = 512 * 1024 * 1024   # 解包总字节上限（防 zip 炸弹）


def _path_denied(dst):
    """该目标路径是否属于绝对禁区。

    ★★ 必须**两边都做 realpath** —— 这是冒烟测试抓出来的真缺陷：
       macOS / 部分系统上 /etc 是软链（/etc → /private/etc），
       只对 dst 做 realpath 会得到 /private/etc/fstab，
       而 RESTORE_DENY_PREFIXES 里的 "/etc/fstab" 永远匹配不上
       ⇒ 禁区形同虚设 ⇒ 恢复时真会去覆盖 /etc/fstab（系统起不来）。
       NAS 上 /etc 是实体目录，realpath 前后一样，加了不损失。
    """
    try:
        real = os.path.realpath(dst)
    except OSError:
        return True                      # 判不出来 ⇒ 当作禁区，宁拒绝
    for pre in RESTORE_DENY_PREFIXES:
        try:
            rp = os.path.realpath(pre)
        except OSError:
            rp = pre
        # 原始写法与 realpath 后的写法都要认（软链两个方向都可能出现）
        for base in (pre, rp):
            base = base.rstrip("/") or "/"
            if real == base or real.startswith(base + "/"):
                return True
    return False


def _safe_member(name):
    """tar 成员名安全检查 —— 拒绝绝对路径与上跳。

    ★★ 这是 tar 解包的经典漏洞面（CVE 家族「tar path traversal」）：
      备份包虽然是自家产的，但**包可以被用户替换/篡改后上传**，
      恶意成员名 `../../etc/passwd` 会让解包写到目标目录之外。
      ⇒ 必须在解包**之前**逐成员校验，不能依赖 tarfile 的默认行为。
    """
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    parts = name.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        return False
    # 驱动器盘符（防御性，Linux 上用不到）
    if len(parts[0]) == 2 and parts[0][1] == ":":
        return False
    return True


def _extract_verified(tar_path, dest, expect):
    """把 tar 解到 dest，逐成员校验路径安全；返回 (展开映射, 错误)。

    expect = manifest 里的 files 列表（用于核对 sha256，防包被篡改）
    """
    want = {}
    for it in (expect or []):
        arc = it.get("arc")
        if arc:
            want[arc] = it.get("sha256") or ""

    total, got = 0, {}
    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            for m in tar.getmembers():
                if not _safe_member(m.name):
                    return {}, "包内存在非法路径（拒绝解包）：%s" % m.name
                if not (m.isfile() or m.isdir()):
                    # 软链/设备文件一律不解（恢复用不到，且是提权面）
                    continue
                total += max(0, m.size)
                if total > MAX_RESTORE_BYTES:
                    return {}, "解包内容超过 %s 上限（疑似异常包）" % _human(MAX_RESTORE_BYTES)
                fp = os.path.join(dest, m.name)
                # 双重校验：拼出来的真实路径必须在 dest 之内
                real = os.path.realpath(fp)
                if not (real == os.path.realpath(dest) or
                        real.startswith(os.path.realpath(dest) + os.sep)):
                    return {}, "包内路径逃逸出解包目录：%s" % m.name
                if m.isdir():
                    os.makedirs(fp, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(fp), exist_ok=True)
                f = tar.extractfile(m)
                if f is None:
                    continue
                with open(fp, "wb") as out:
                    shutil.copyfileobj(f, out)
                got[m.name] = _sha256(fp)
    except (tarfile.TarError, OSError) as e:
        return {}, "解包失败：%s" % e

    # ★ 校验 sha256：包内容必须与 manifest 一致（防篡改/损坏）
    bad = []
    for arc, sha in want.items():
        if not sha:
            continue
        if arc not in got:
            bad.append("%s（缺文件）" % arc)
        elif got[arc] != sha:
            bad.append("%s（sha256 不符）" % arc)
    if bad:
        return got, "包内容校验失败：%s" % "；".join(bad[:5])
    return got, None


def _decrypt_to_tar(name, passphrase, dest_dir):
    """解密备份包到 dest_dir。返回 (tar 路径, 错误)。"""
    if not name or "/" in name or "\\" in name or ".." in name:
        return None, "非法文件名"
    src = os.path.join(backup_dir(), name)
    if not os.path.isfile(src):
        return None, "文件不存在"
    out_tar = os.path.join(dest_dir, "backup.tar.gz")
    rc, so, se = _run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "100000",
         "-in", src, "-out", out_tar, "-pass", "stdin"],
        timeout=600, stdin_data=(passphrase or "") + "\n")
    if rc != 0 or not os.path.isfile(out_tar) or os.path.getsize(out_tar) == 0:
        return None, "解密失败（口令错误或包损坏）"
    return out_tar, None


def _diff_text(cur_path, new_path, limit=3):
    """对比两个文本文件，返回人类可读的差异摘要（只读，不写）。

    ★ 只比「有效行」—— 空行与 `#` 注释行一律忽略。
      原因：/etc/hosts 的注释是发行版自带的说明文字，
      跟「我的配置有没有丢」毫无关系；把它们算进差异
      会让每台机器都显示一堆红字，用户就学会无视这个提示了。
    """
    def load(p):
        if not os.path.isfile(p):
            return None
        out = []
        try:
            for ln in open(p, encoding="utf-8", errors="replace").read().splitlines():
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue          # 空行 / 注释不算差异
                out.append(s)
        except OSError:
            return None
        return out

    a = load(cur_path)
    b = load(new_path)
    exists = a is not None
    a = a or []
    sb = set(b or [])
    sa = set(a)
    only_new = [x for x in (b or []) if x not in sa]
    only_cur = [x for x in a if x not in sb]
    return {
        "currentExists": exists,
        "identical": a == (b or []),
        "onlyInBackup": only_new[:limit],
        "onlyInCurrent": only_cur[:limit],
        "moreBackup": max(0, len(only_new) - limit),
        "moreCurrent": max(0, len(only_cur) - limit),
    }


def _compose_target(pn, mf):
    """算出 compose 项目 pn 应该还原到哪个**目录**。

    ★★ 这个函数存在的原因是冒烟测试抓到的真缺陷：
       manifest.files[].src 记的是**每个文件的完整原路径**
       （如 /vol1/1000/dockers/immich/docker-compose.yml），不是项目目录。
       旧实现直接拿这条 src 当 target ⇒ 还原时把文件写到
       `/…/immich/docker-compose.yml/docker-compose.yml`
       ⇒ 建出一个名叫 docker-compose.yml 的**目录**，项目彻底还原不了，
         而且「目标已存在且非空」的判断也永远为假（拿文件路径 isdir 恒 False）。
       正解：按 `/<项目名>/` 切一刀，只保留它前面的部分。
    """
    for it in (mf.get("files") or []):
        s = (it.get("src") or "").rstrip("/")
        if not s:
            continue
        needle = "/" + pn + "/"
        idx = (s + "/").find(needle)
        if idx >= 0:
            return (s + "/")[:idx] + "/" + pn
    # 找不到原路径（重装后可能变了）⇒ 退到数据盘默认 dockers 目录
    return os.path.join(data_dir(), "dockers", pn)


def restore_preview(name, passphrase):
    """恢复预览：解密 → 校验 → 生成计划。**绝不写任何系统文件。**

    返回的 items 每项含：
      key / title / kind / target / action / willWrite / note / conflict
    action ∈ {"write", "copy", "diff", "manual", "skip"}
    """
    tmpdir = tempfile.mkdtemp(prefix="fnhub_rest_")
    try:
        tar_path, err = _decrypt_to_tar(name, passphrase, tmpdir)
        if err:
            return {"ok": False, "error": err}

        # 先读 manifest（不解全部，避免无谓开销）
        try:
            with tarfile.open(tar_path, "r:gz") as tar:
                mf = None
                for m in tar.getmembers():
                    if m.name == "manifest.json":
                        f = tar.extractfile(m)
                        if f:
                            mf = json.loads(f.read().decode("utf-8", "replace"))
                        break
        except (tarfile.TarError, OSError) as e:
            return {"ok": False, "error": "解包失败：%s" % e}
        if mf is None:
            return {"ok": False, "error": "包内缺少 manifest.json"}

        # ★ schema 只接受 <= 当前版本（更高版本可能有本版不懂的新语义）
        sch = mf.get("schema")
        if not isinstance(sch, int) or sch > SCHEMA:
            return {"ok": False,
                    "error": "备份包格式版本 %r 高于本版支持的 %d，"
                             "请升级 FnHub 后再恢复" % (sch, SCHEMA)}

        ex_dir = os.path.join(tmpdir, "x")
        os.makedirs(ex_dir, exist_ok=True)
        got, err = _extract_verified(tar_path, ex_dir, mf.get("files"))
        if err:
            return {"ok": False, "error": err}

        items = []
        names = sorted(got.keys())

        # ---- ① daemon.json ----
        d_rel = "docker/daemon.json"
        if d_rel in got:
            dst = RESTORE_ALLOWED_TARGETS[d_rel]
            items.append({
                "key": "daemon", "title": "Docker 存储路径配置（daemon.json）",
                "kind": "daemon", "target": dst, "action": "write", "willWrite": True,
                "critical": True,
                "note": "★ 写回它容器才会重新出现。写入前会先备份现有文件。",
                "conflict": os.path.isfile(dst),
            })

        # ---- ② compose 项目 ----
        proj = {}
        for n in names:
            if not n.startswith("docker/compose/"):
                continue
            rest = n[len("docker/compose/"):]
            if not rest or rest.endswith("/"):
                continue
            pn = rest.split("/")[0]
            proj.setdefault(pn, []).append(rest)
        for pn in sorted(proj):
            target = _compose_target(pn, mf)
            exists = os.path.isdir(target) and bool(os.listdir(target))
            items.append({
                "key": "compose:" + pn, "title": "compose 项目：%s" % pn,
                "kind": "compose", "target": target,
                "action": "skip" if exists else "copy",
                "willWrite": not exists,
                "files": len(proj[pn]),
                "conflict": exists,
                "note": ("目标已存在且非空 ⇒ 不覆盖，请自行比对" if exists
                         else "还原到原路径"),
            })

        # ---- ③ systemd 自建服务 ----
        sd = [n for n in names if n.startswith("system/systemd/")]
        if sd:
            items.append({
                "key": "systemd", "title": "自建 systemd 服务（%d 个）" % len(sd),
                "kind": "systemd", "target": RESTORE_SYSTEMD_DIR,
                "action": "copy", "willWrite": True, "files": len(sd),
                "conflict": False,
                "note": "只拷贝文件，不 enable、不 start —— 是否启用由你决定",
            })

        # ---- ④ 只做差异提示的 ----
        for rel in RESTORE_DIFF_ONLY:
            if rel not in got:
                continue
            base = rel[len("system/"):]           # etc/fstab
            cur = "/" + base
            newp = os.path.join(ex_dir, rel)
            items.append({
                "key": "diff:" + base, "title": "差异对比：%s" % cur,
                # ★ target 留空：title 里已经有路径了，再显示一次是噪音
                "kind": "diff", "target": "", "action": "diff",
                "willWrite": False, "conflict": False,
                "diff": _diff_text(cur, newp),
                "note": "★ 只提示差异，不会写入",
            })

        # ---- ⑤ 官方 bin（手动导入）----
        if any(n.startswith("official/") for n in names):
            items.append({
                "key": "official", "title": "官方系统配置（official_config.bin）",
                "kind": "manual", "target": "", "action": "manual",
                "willWrite": False, "conflict": False,
                "note": "★ 需要你手动导入：系统设置 → 备份和还原 → 系统配置 → 导入。"
                        "FnHub 不解析官方格式，只负责把文件还给你。",
            })

        # ---- ⑥ UID 漂移报告 ----
        if "system/uid_map.json" in got:
            try:
                old = json.load(open(os.path.join(ex_dir, "system/uid_map.json"),
                                     encoding="utf-8"))
            except (OSError, ValueError):
                old = {"users": []}
            cur = uid_map()
            drift = _uid_drift(old, cur)
            items.append({
                "key": "uid", "title": "用户 UID 映射比对",
                "kind": "uid", "target": "", "action": "report",
                "willWrite": False, "conflict": False,
                "drift": drift,
                "note": ("★ 发现 UID 漂移 —— 会造成「A 用户看到 B 用户的文件」，"
                         "请核对后再信任恢复结果" if drift["hasDrift"]
                         else "UID 映射与当前系统一致"),
            })

        # ---- ⑦ 应用清单（只报告缺失）----
        if "apps/installed.json" in got:
            try:
                ap = json.load(open(os.path.join(ex_dir, "apps/installed.json"),
                                    encoding="utf-8"))
            except (OSError, ValueError):
                ap = {"apps": []}
            old_apps = [a.get("name") for a in (ap.get("apps") or []) if a.get("name")]
            now_apps, _e = installed_apps()
            now_names = set(a.get("name") for a in now_apps)
            missing = [a for a in old_apps if a not in now_names]
            items.append({
                "key": "apps", "title": "应用清单比对",
                "kind": "apps", "target": "", "action": "report",
                "willWrite": False, "conflict": False,
                "missingApps": missing,
                "oldCount": len(old_apps), "nowCount": len(now_apps),
                "note": ("缺 %d 个应用，请先在应用商店装好再导入官方配置"
                         "（官方 bin 只还原设置，不装应用）" % len(missing)
                         if missing else "应用清单一致"),
            })

        # ---- ⑧ FnHub 桌面入口壳 fpk ----
        shells = [n for n in names if n.startswith("shell/fpk/")]
        if shells:
            items.append({
                "key": "shell", "title": "FnHub 桌面入口壳（%d 个文件）" % len(shells),
                "kind": "shell", "target": "", "action": "report",
                "willWrite": False, "conflict": False,
                "note": "壳会在你重新发布 Docker 应用时自动重建；这里只做备份留存",
            })

        write_n = len([i for i in items if i["willWrite"]])
        return {
            "ok": True,
            "package": name,
            "schema": sch,
            "appVersion": mf.get("appVersion"),
            "createdAt": mf.get("createdAt"),
            "note": mf.get("note") or "",
            "dockerRootDir": mf.get("dockerRootDir"),
            "items": items,
            "willWriteCount": write_n,
            "fileCount": len([n for n in names if got.get(n)]),
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _uid_drift(old, now):
    """比对 UID 映射，返回漂移报告。**只读，不改系统。**"""
    old_u = {u.get("name"): u.get("uid") for u in (old.get("users") or [])}
    now_u = {u.get("name"): u.get("uid") for u in (now.get("users") or [])}
    moved, gone, added = [], [], []
    for nm, uid in old_u.items():
        if nm not in now_u:
            gone.append({"name": nm, "oldUid": uid})
        elif now_u[nm] != uid:
            moved.append({"name": nm, "oldUid": uid, "nowUid": now_u[nm]})
    for nm, uid in now_u.items():
        if nm not in old_u:
            added.append({"name": nm, "nowUid": uid})
    # ★ 最危险的一种：UID 号被**换个用户占用**（A 的号给了 B）
    reused = []
    now_by_uid = {u: n for n, u in now_u.items()}
    for nm, uid in old_u.items():
        occ = now_by_uid.get(uid)
        if occ and occ != nm:
            reused.append({"uid": uid, "oldName": nm, "nowName": occ})
    return {
        "hasDrift": bool(moved or gone or reused),
        "moved": moved, "gone": gone, "added": added, "reused": reused,
    }


def _atomic_write(dst, data):
    """原子写文件：先写同目录临时文件再 os.replace。

    ★ 为什么必须原子：daemon.json 写到一半被中断 ⇒ Docker 起不来 ⇒ 全站容器挂掉。
      os.replace 在同文件系统内是原子操作。
    """
    d = os.path.dirname(dst) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".fnhub_rest_", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def restore_apply(name, passphrase, keys=None):
    """执行恢复。keys = 用户勾选的项（None = 全部 willWrite 的项）。

    ★★ 安全约束（每一条都有对应探针断言）：
      ① 只写 RESTORE_ALLOWED_TARGETS 白名单 + compose/systemd 目录
      ② 任何目标落在 RESTORE_DENY_PREFIXES 一律拒绝
      ③ daemon.json 写入前必须先把现有文件备份到 .fnhub-bak-<ts>
      ④ fstab 等 diff-only 项**永不写入**（即使被勾选）
      ⑤ 原子替换，不产生半截文件
    """
    if not passphrase:
        return {"ok": False, "error": "需要口令才能解密备份包"}
    tmpdir = tempfile.mkdtemp(prefix="fnhub_resta_")
    try:
        tar_path, err = _decrypt_to_tar(name, passphrase, tmpdir)
        if err:
            return {"ok": False, "error": err}
        try:
            with tarfile.open(tar_path, "r:gz") as tar:
                mf = None
                for m in tar.getmembers():
                    if m.name == "manifest.json":
                        f = tar.extractfile(m)
                        if f:
                            mf = json.loads(f.read().decode("utf-8", "replace"))
                        break
        except (tarfile.TarError, OSError) as e:
            return {"ok": False, "error": "解包失败：%s" % e}
        if mf is None:
            return {"ok": False, "error": "包内缺少 manifest.json"}
        sch = mf.get("schema")
        if not isinstance(sch, int) or sch > SCHEMA:
            return {"ok": False, "error": "备份包格式版本过高，请升级 FnHub"}

        ex_dir = os.path.join(tmpdir, "x")
        os.makedirs(ex_dir, exist_ok=True)
        got, err = _extract_verified(tar_path, ex_dir, mf.get("files"))
        if err:
            return {"ok": False, "error": err}

        sel = set(keys) if keys else None
        def want(k):
            return sel is None or k in sel

        done, skipped, failed = [], [], []
        ts = time.strftime("%Y%m%d_%H%M%S")

        # ---- ① daemon.json ----
        d_rel = "docker/daemon.json"
        if d_rel in got and want("daemon"):
            dst = RESTORE_ALLOWED_TARGETS[d_rel]
            if _path_denied(dst):
                failed.append({"key": "daemon", "error": "目标路径在禁区，拒绝写入"})
            else:
                bak = None
                try:
                    if os.path.isfile(dst):
                        bak = "%s.fnhub-bak-%s" % (dst, ts)
                        shutil.copy2(dst, bak)
                    data = open(os.path.join(ex_dir, d_rel), "rb").read()
                    _atomic_write(dst, data)
                    done.append({"key": "daemon", "target": dst,
                                 "backup": bak, "bytes": len(data),
                                 "note": "需重启 Docker 服务才生效（FnHub 不会替你重启）"})
                except OSError as e:
                    failed.append({"key": "daemon", "error": str(e)})

        # ---- ② compose 项目 ----
        proj = {}
        for n in got:
            if not n.startswith("docker/compose/"):
                continue
            rest = n[len("docker/compose/"):]
            if not rest:
                continue
            pn = rest.split("/")[0]
            proj.setdefault(pn, []).append(rest)
        for pn in sorted(proj):
            key = "compose:" + pn
            if not want(key):
                continue
            target = _compose_target(pn, mf)
            if _path_denied(target):
                failed.append({"key": key, "error": "目标路径在禁区，拒绝写入"})
                continue
            # ★ 已存在且非空 ⇒ 绝不覆盖（可能用户已经有新数据）
            if os.path.isdir(target) and os.listdir(target):
                skipped.append({"key": key, "target": target,
                                "reason": "目标已存在且非空，未覆盖"})
                continue
            try:
                n_cp = 0
                for rel in proj[pn]:
                    fp = os.path.join(ex_dir, "docker/compose", rel)
                    if not os.path.isfile(fp):
                        continue
                    out = os.path.join(target, os.path.relpath(
                        rel, pn).replace(os.sep, "/"))
                    if _path_denied(out):
                        continue
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    shutil.copy2(fp, out)
                    n_cp += 1
                done.append({"key": key, "target": target, "files": n_cp})
            except OSError as e:
                failed.append({"key": key, "error": str(e)})

        # ---- ③ systemd（只拷贝，不 enable/start）----
        if want("systemd"):
            sd = [n for n in got if n.startswith("system/systemd/")]
            if sd:
                n_cp = 0
                for rel in sd:
                    fp = os.path.join(ex_dir, rel)
                    if not os.path.isfile(fp):
                        continue
                    out = os.path.join(RESTORE_SYSTEMD_DIR, os.path.basename(rel))
                    if _path_denied(out):
                        continue
                    try:
                        os.makedirs(RESTORE_SYSTEMD_DIR, exist_ok=True)
                        shutil.copy2(fp, out)
                        n_cp += 1
                    except OSError as e:
                        failed.append({"key": "systemd", "error": str(e)})
                        break
                if n_cp:
                    done.append({"key": "systemd", "target": RESTORE_SYSTEMD_DIR,
                                 "files": n_cp,
                                 "note": "只拷贝，未 enable / 未 start —— 是否启用由你决定"})

        # ---- ④ diff-only：明确记录「没有写」----
        for rel in RESTORE_DIFF_ONLY:
            if rel in got:
                skipped.append({"key": "diff:" + rel[len("system/"):],
                                "reason": "安全策略：只提示差异，绝不写回"})

        # ---- ⑤ 官方 bin / UID / 应用：只报告 ----
        for k, why in (("official", "需手动导入官方系统配置"),
                       ("uid", "只报告 UID 漂移，不改系统"),
                       ("apps", "只报告缺失应用，不自动安装"),
                       ("shell", "壳会在重新发布时自动重建")):
            skipped.append({"key": k, "reason": why})

        # ★ 恢复完成后若 daemon.json 变了，提示重启（不代劳）
        docker_changed = any(d.get("key") == "daemon" for d in done)

        return {
            "ok": True,
            "package": name,
            "done": done, "skipped": skipped, "failed": failed,
            "dockerNeedsRestart": docker_changed,
            "finishedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "failedCount": len(failed),
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI 入口（index.cgi 通过 --api <动作> 调用）
# ---------------------------------------------------------------------------
# ★ 为什么用 Python 直接输出 JSON：bash 里拼 JSON 极易在中文/引号上出错，
#   而采集逻辑要遍历目录、调 docker、算 sha256 —— Python 更可靠。
# ★ 输出必须是**单行 JSON**（CGI 响应体），错误也用 JSON 返回而不是抛异常，
#   否则前端拿到的会是 Python traceback。

def _emit(obj, code=200):
    body = json.dumps(obj, ensure_ascii=False)
    # ⚠️ Content-Length 必须是**字节数**不是字符数（中文 3 字节/字）
    blen = len(body.encode("utf-8"))
    sys.stdout.write("Status: %s\r\n" % ("200 OK" if code == 200 else "500 Internal Server Error"))
    sys.stdout.write("Content-Type: application/json; charset=utf-8\r\n")
    sys.stdout.write("Cache-Control: no-store\r\n")
    sys.stdout.write("Access-Control-Allow-Origin: *\r\n")
    sys.stdout.write("Content-Length: %d\r\n\r\n" % blen)
    sys.stdout.write(body)
    sys.stdout.flush()


def _read_json_file(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="sysbackup")
    ap.add_argument("--api", required=True,
                    choices=["scan", "bin-status", "upload-bin", "create",
                             "list", "delete", "verify",
                             "restore-preview", "restore-apply"])
    ap.add_argument("--file", default="")
    ap.add_argument("--name", default="")
    args = ap.parse_args(argv)

    try:
        act = args.api
        if act == "scan":
            _emit(scan())
        elif act == "bin-status":
            _emit({"ok": True, "bin": bin_status()})
        elif act == "upload-bin":
            if not args.file or not os.path.isfile(args.file):
                _emit({"ok": False, "error": "未收到文件"})
                return 0
            with open(args.file, "rb") as f:
                data = f.read()
            ok, msg = save_uploaded_bin(data, args.name)
            _emit({"ok": ok, "message": msg, "bin": bin_status()})
        elif act == "create":
            req = _read_json_file(args.file)
            pw = req.get("passphrase") or ""
            res = create_backup(pw, note=req.get("note") or "")
            # 绝不把口令回显到响应里
            res.pop("passphrase", None)
            _emit(res)
        elif act == "list":
            _emit({"ok": True, "backups": list_backups()})
        elif act == "delete":
            req = _read_json_file(args.file)
            ok, msg = delete_backup(req.get("name") or "")
            _emit({"ok": ok, "message": msg})
        elif act == "verify":
            req = _read_json_file(args.file)
            res = verify_package(req.get("name") or "", req.get("passphrase") or "")
            _emit(res)
        elif act == "restore-preview":
            req = _read_json_file(args.file)
            res = restore_preview(req.get("name") or "",
                                  req.get("passphrase") or "")
            res.pop("passphrase", None)      # 绝不回显口令
            _emit(res)
        elif act == "restore-apply":
            req = _read_json_file(args.file)
            keys = req.get("keys")
            if keys is not None and not isinstance(keys, list):
                _emit({"ok": False, "error": "keys 必须是数组"})
                return 0
            res = restore_apply(req.get("name") or "",
                                req.get("passphrase") or "", keys)
            res.pop("passphrase", None)
            _emit(res)
        else:
            _emit({"ok": False, "error": "未知动作：%s" % act})
        return 0
    except Exception as e:  # pragma: no cover - 兜底，绝不让 traceback 进响应
        _emit({"ok": False, "error": "内部错误：%s" % e}, code=500)
        return 1


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
