#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# FN定制化配置 —— 独立 HTTP 服务
#
# 背景（2026-11-11 实测）：
#   fnOS 网关的 /cgi/ThirdParty/<pkg>/index.cgi 路径**强制校验 token**，
#   无 token 一律返回 "invalid token"（连 /app/<prefix> 走 gateway_socket 也一样）。
#   → QLink2Desktop 这类「反代到某个 URL」的桌面入口无法直接指向 fnhub 的 CGI。
#
# 解法：
#   本服务在独立端口（默认 9910，即 manifest 里的 service_port）上直接跑
#   index.cgi，把 HTTP 请求翻译成标准 CGI 环境变量。
#   index.cgi 本身零鉴权，鉴权完全在 fnOS 网关层，所以这里不需要 token。
#
# 设计要点：
#   1. URI 原样透传给 CGI（保留 /cgi/ThirdParty/fnhub/index.cgi/ 前缀），
#      CGI 内部自己剥前缀，前端 app.js 的相对路径 'api/' 也就自动对上。
#   2. 静态资源（/static/、/images/、/index.html）由本服务直接提供，
#      不经过 CGI（快，且 CGI 只认 /api/... 路由）。
#   3. 单进程 ThreadingHTTPServer，够用（这是配置工具，不是高并发服务）。
#   4. 不用第三方依赖，NAS 上只有 python3 标准库。
# ---------------------------------------------------------------------------
import io
import hashlib
import json
import os
import posixpath
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ----------------------------- 监控采集模块 -----------------------------
# 系统监控（存储 / 处理器内存显卡 / 温度散热 / 能耗）由独立模块采集，
# 本服务只负责把缓存快照吐给前端 —— 采集在后台线程里做，HTTP 请求不阻塞。
#
# ⚠️ 采集模块与本文件同级（app/ui/monitor_collect.py），import 失败时降级为
#    「监控不可用」，绝不能因此让整个应用起不来。
_MONITOR = None
_MONITOR_IMPORT_ERROR = ""
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import monitor_collect as _mc
    _MONITOR = _mc.MonitorCollector(interval=3)
except Exception as _e:  # pragma: no cover
    _MONITOR_IMPORT_ERROR = str(_e)
    log_line = "[monitor] 采集模块加载失败：%s" % _e
    print(log_line, flush=True)

# 历史序列的可用范围（秒）。与 fnmonitor 的 _RANGE_SECONDS 一致。
# all=0 表示查询保留期内全部。
_RANGE_SECONDS = {
    "10m": 600, "1h": 3600, "6h": 21600,
    "24h": 86400, "7d": 604800, "all": 0,
}

# 系统清理模块（系统工具 → 系统清理卡片）。
# ⚠️ import 失败必须降级为「清理不可用」，绝不能让整个应用起不来。
_CLEANUP = None
_CLEANUP_IMPORT_ERROR = ""
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cleanup as _cleanup
    _CLEANUP = _cleanup
except Exception as _e:  # pragma: no cover
    _CLEANUP_IMPORT_ERROR = str(_e)
    print("[cleanup] 清理模块加载失败：%s" % _e, flush=True)

# Fn在线影视插件（fnm-lite）模块（系统工具 → Fn在线影视插件卡片）。
# ⚠️ import 失败必须降级为「该能力不可用」，绝不能让整个应用起不来。
_FNM = None
_FNM_IMPORT_ERROR = ""
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import fnm_plugin as _fnm
    _FNM = _fnm
except Exception as _e:  # pragma: no cover
    _FNM_IMPORT_ERROR = str(_e)
    print("[fnm-plugin] 能力模块加载失败：%s" % _e, flush=True)

# 资料云备份模块（☁ 资料云备份标签页）。
# 由 FnCloudBackup v1.3.2 融合而来（方案 B）：BackupManager 在本进程内常驻运行，
# 不再有独立进程/自带 HTTP 服务；数据目录自动继承存量 FnCloudBackup 目录。
# ⚠️ import 失败必须降级为「该能力不可用」，绝不能让整个应用起不来。
_CLOUD_BACKUP = None
_CLOUD_BACKUP_IMPORT_ERROR = ""
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cloud_backup as _cloud_backup
    _CLOUD_BACKUP = _cloud_backup
except Exception as _e:  # pragma: no cover
    _CLOUD_BACKUP_IMPORT_ERROR = str(_e)
    print("[cloud-backup] 资料云备份模块加载失败：%s" % _e, flush=True)

# ----------------------------- 路径配置 -----------------------------
UI_DIR = os.environ.get("FNHUB_UI_DIR", "/var/apps/fnhub/target/ui")
CGI_SCRIPT = os.path.join(UI_DIR, "index.cgi")
STATIC_ROOT = UI_DIR

# ------------------------- 网关短地址（/app/fnhub） -------------------------
# fnOS 允许应用自带 HTTP 服务并注册到系统网关：应用在自己的 target 目录里监听一个
# unix socket，网关把 /app/<appname>/* 整段反代过去（鉴权由网关做）。
# Fndesk 就是这么拿到 https://host:8443/app/fndesk 的，QLink2Desktop 同理。
#
# 不注册 socket 的话只能走 /cgi/ThirdParty/<pkg>/index.cgi/ 这条 CGI 统一入口，
# 地址又长又没法改 —— 因为 /cgi 是分发器独占的前缀，应用无权改成 /fnhub。
#
# ⚠️ 网关**不会**剥掉前缀，转过来的请求路径仍是 /app/fnhub/api/config，
#    所以 Handler 里要自己 strip 再路由（见 _strip_gateway_prefix）。
GATEWAY_PREFIX = (os.environ.get("FNHUB_GATEWAY_PREFIX") or "/app/fnhub").rstrip("/")
# 放在 target 根目录，和 Fndesk 的 /var/apps/fndesk/target/fndesk.sock 保持一致
DEFAULT_SOCK = os.path.join(os.path.dirname(UI_DIR.rstrip("/")), "fnhub.sock")
# 默认**不**开 socket：短地址由独立的壳应用 fnhubshort 负责（它独占 /app/fnhub），
# 本应用若也声明同一前缀会与之冲突。只有显式 set FNHUB_SOCKET 时才监听。
SOCK_FILE = os.environ.get("FNHUB_SOCKET") or None


def _default_log_path():
    """日志默认落点：与 index.cgi 共用同一套 share 目录解析规则。

    ⚠️ 不要硬编码 /vol1 —— 不同设备的系统盘可能是 vol2/vol3。
    fnOS 安装时为 config/resource 声明的 data-share 建了软链
    /var/apps/<app>/shares/<name> -> /volN/@appshare/<app>，这个在任何设备上都成立。
    """
    for cand in ("/var/apps/fnhub/shares/fnhub",
                 "/var/apps/fnhub/share/fnhub"):
        if os.path.isdir(cand):
            return os.path.join(cand, "deskdata", "server.log")
    paths = os.environ.get("TRIM_DATA_SHARE_PATHS", "")
    if paths:
        first = paths.split(":")[0]
        if first and os.path.isdir(first):
            return os.path.join(first, "deskdata", "server.log")
    return "/vol1/@appshare/fnhub/deskdata/server.log"


LOG_FILE = os.environ.get("FNHUB_SERVER_LOG") or _default_log_path()
PORT = int(os.environ.get("FNHUB_PORT", "9910"))
BIND = os.environ.get("FNHUB_BIND", "0.0.0.0")
MAX_BODY = 64 * 1024 * 1024  # 64MB，主题包上传可能较大

# CGI 前缀：CGI 内部靠它剥前缀，必须原样保留
CGI_PREFIX = "/cgi/ThirdParty/fnhub/index.cgi"

# ------------------------- CGI 兜底熔断（v1.2.39） -------------------------
# ★★★ 实机 CPU 风暴的第二道防线。
#   根因修复（_normalize_api_path）已经让 /api/* 都走本地路由；
#   但**万一将来又出现新的路径形态**漏到 CGI 兜底，
#   「每请求 fork 一个 bash」的代价会**再次**打满 CPU（实机：460~660 次/秒）。
#   ⇒ 这里加一道**通用闸门**：短时间内 CGI 兜底请求异常密集 ⇒ 熔断返回 503，
#     不再 fork bash。宁可让请求失败，也不能让 CPU 被打满。
#
# ★ 熔断阈值：1 秒内同一路径超过 CGI_RATE_LIMIT 次 ⇒ 熔断 CGI_RATE_COOLDOWN 秒。
#   实机风暴是 460+ 次/秒 ⇒ 阈值 50 能在一秒内就掐住。
CGI_RATE_LIMIT = 50
CGI_RATE_WINDOW = 1.0
CGI_RATE_COOLDOWN = 30.0
_cgi_rate = {}          # path -> [timestamps]
_cgi_circuit = {}       # path -> 熔断解除时间戳
_cgi_rate_lock = threading.Lock()

# ------------------------- 请求来源溯源（v1.2.39） -------------------------
# ★★★ 实机事故后仍有一个未钉死的问题：「谁在高频请求 /api/cleanup/kinds？」
#   前端源码已确认**没有** cleanup/kinds 的定时轮询（只有切 tab 时调一次），
#   ⇒ 源头在反代规则（lucky）还是外部客户端，光看代码看不出来。
#
# ⇒ 这里加一个**可开关**的溯源日志：
#     · 默认**关闭**（FNHUB_TRACE_REQUESTS=1 才开）⇒ 零开销、零磁盘占用
#     · 开启后也**只记录「异常密集」的路径**（1 秒内 > CGI_RATE_LIMIT 次）
#       ⇒ 正常流量不写日志 ⇒ 磁盘不会被刷爆
#     · 记录内容：远端 IP / User-Agent / Referer / 路径 / 命中次数
#
# ★ 为什么必须能关：
#   这个日志在实机上 460~660 次/秒 ⇒ 每秒几百行 ⇒ 若忘了关，
#   一天能写几百 MB ⇒ 反过来把 NAS 磁盘打满。
#   ⇒ 默认关 + 只记异常路径，两重保险。
TRACE_REQUESTS = os.environ.get("FNHUB_TRACE_REQUESTS", "") in ("1", "true", "yes")
_trace_lock = threading.Lock()
_trace_counts = {}       # (path, addr, ua) -> [timestamps]
_TRACE_SAMPLE_WINDOW = 5.0


def _trace_request(path, addr, ua, referer):
    """溯源日志：只在**异常密集**时记录一次（防止刷爆磁盘）。"""
    if not TRACE_REQUESTS:
        return
    now = time.time()
    key = (path, addr, ua)
    with _trace_lock:
        arr = _trace_counts.setdefault(key, [])
        arr.append(now)
        while arr and now - arr[0] > _TRACE_SAMPLE_WINDOW:
            arr.pop(0)
        n = len(arr)
    if n == CGI_RATE_LIMIT + 1:
        # 刚好越过阈值 ⇒ 记一行，之后同一窗口内不再记
        log("[v1.2.39] ★ 请求溯源：%s 次数=%d/%ds  addr=%s ua=%r referer=%r"
            % (path, n, int(_TRACE_SAMPLE_WINDOW), addr, ua, referer))
    elif n > CGI_RATE_LIMIT + 1:
        # 已记过 ⇒ 更新计数（用最后一行体现增长）
        with _trace_lock:
            arr = _trace_counts.get(key)
            if arr:
                arr[-1] = now


def _cgi_circuit_open(path, now):
    """该路径当前是否处于熔断状态。"""
    with _cgi_rate_lock:
        until = _cgi_circuit.get(path)
    return bool(until and now < until)


def _cgi_rate_allow(path, now):
    """记一次 CGI 兜底请求；返回 False 表示**应当熔断**（别再 fork bash）。"""
    with _cgi_rate_lock:
        until = _cgi_circuit.get(path)
        if until and now < until:
            return False
        if until:
            _cgi_circuit.pop(path, None)
        arr = _cgi_rate.setdefault(path, [])
        arr.append(now)
        # 只保留窗口内的记录
        while arr and now - arr[0] > CGI_RATE_WINDOW:
            arr.pop(0)
        if len(arr) > CGI_RATE_LIMIT:
            _cgi_circuit[path] = now + CGI_RATE_COOLDOWN
            _cgi_rate.pop(path, None)
            return False
    return True

_log_lock = threading.Lock()


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with _log_lock:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass


def guess_type(path):
    ext = os.path.splitext(path)[1].lower()
    return {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
        ".webp": "image/webp",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".txt": "text/plain; charset=utf-8",
    }.get(ext, "application/octet-stream")


def safe_join(root, url_path):
    """把 URL 路径安全地映射到 root 下的文件路径，防目录穿越。"""
    p = urllib.parse.urlsplit(url_path).path
    p = urllib.parse.unquote(p)
    p = posixpath.normpath(p)
    if p.startswith(".."):
        return None
    # normpath 之后 leading slash 已被去掉
    full = os.path.join(root, p.lstrip("/"))
    real_root = os.path.realpath(root)
    real_full = os.path.realpath(full)
    if real_full != real_root and not real_full.startswith(real_root + os.sep):
        return None
    return full


# ------------------------- 自动更新（零人工介入） -------------------------
# 设计：前端检测到新版本后，后端在 NAS 侧后台完成
#   「下载 fpk → 校验 → 调用 trim-cli 静默安装 → 应用中心重启服务」。
# 浏览器/ CGI 都无法执行系统安装命令，所以这一步必须在本 Python 服务里做。
#
# ⚠️ 已知约束（需在设备上确认）：
#   1. 本服务需有足够权限运行 `trim-cli app install-fpk`（通常随应用以 root/特权用户运行）。
#   2. fnOS 的 fpk 多为「装新版覆盖旧版」；若 install-fpk 拒绝已安装的同名包，
#      则回退到 uninstall + install，并先备份 share 里的 fnhub.json（配置在 share 目录，
#      不在应用包内，正常不会被清，这里再做一层保险）。
#   3. 安装会触发应用中心重启本服务，UPDATE_STATE（内存态）随之消失属正常，
#      前端靠轮询 /api/update/status 感知进度，重启后自动重新检查即显示「已是最新」。
UPDATE_STATE = {
    "phase": "idle",        # idle | downloading | verifying | installing | restarting | done | error
    "progress": 0,          # 下载进度 0-100
    "version": "",
    "message": "",
    "error": "",
}
_UPDATE_LOCK = threading.Lock()

# 🔴🔴🔴 v1.2.45 致命修复：**更新包不能放 /tmp**
#
# ★ 实机事故（2026-12-13 13:53，老板反馈「自动更新后给卸载了，然后没有自动安装」）：
#   时间线（实机日志坐实）：
#     13:53:35  应用自己的版本检查发现 1.2.44（自动安装开关默认开启 ⇒ 前端自动触发）
#     13:53:47  uninstall fnhub 开始（系统样式被还原）
#     13:53:48~57  appcenter-downloads 下产生 5 个**空的** upload-XXXXXXX-tpk 目录
#                 ⇒ 5 次上传尝试，每次都失败在「解包之前」
#     13:53:59  卸载完成 ⇒ **主应用从应用列表消失，只剩 4 个壳**
#   ⇒ 卸载成功、安装失败、**无任何回滚** ⇒ 应用直接消失。
#
# ★ 根因（不是 fpk 坏了 —— 同一天 14:00 用 install-fpk --remote-path
#   /vol1/1000/xxx.fpk 装同一个包**完全成功**，还解包出了 fnhub-1.2.44-tpk）：
#   ① **appcenter-cli 的上传通道看不见 /tmp**（它是服务端行为，
#      会把本地 fpk 上传给 appcenter 服务端；/tmp 不是应用中心的数据卷）
#      ⇒ 上传的是空文件 ⇒ 解包失败 ⇒ 5 次重试全败。
#   ② 旧实现把 fpk 放在 `_UPDATE_DIR = TMPDIR or "/tmp"`。
#   ③ 卸载与安装是**非原子**两步，中间失败 ⇒ 卸载了却没装上。
#
# ★ 修复（三条同时上）：
#   ① fpk 改存**应用中心可见的持久路径**（data-share 下），不用 /tmp。
#      —— 与 docker_desktop 的 KEEP_DIR 同一套路（那条路 v1.2.43 实测成功）。
#   ② **先验证、后卸载**：卸载前必须确认 fpk 文件真实存在且大小 > 0，
#      否则**绝不卸载**（宁可这次不更新，也不能把应用卸掉）。
#   ③ **回滚**：卸载后安装失败 ⇒ 自动用旧版包重装；都失败 ⇒ 明确报错。
#
# ⚠️ 为什么不能用 /tmp：appcenter-cli 的上传通道只认**数据卷**上的文件。
#   实测 /vol1/1000/xxx.fpk 可传，/tmp/xxx.fpk 传出去是空文件。
_UPD_FPK_DIR_CANDIDATES = (
    # data-share 下（跨升级幸存，应用中心可见）—— 首选
    "/vol1/@appshare/fnhub/deskdata/update",
    "/var/apps/fnhub/shares/fnhub/deskdata/update",
)
_UPDATE_DIR = os.environ.get("TMPDIR") or "/tmp"

# ---------------------- Docker 应用发布到桌面（系统工具）----------------------
# 「Docker 应用发布到桌面」能力模块。
# 🔴 导入失败**绝不能**让整个服务起不来（监控等其它功能要照常工作）——
#    与 monitor_collect 的处理方式一致：降级为「该能力不可用」。
_dd = None
_DD_IMPORT_ERROR = ""
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import docker_desktop as _dd
except Exception as _e:  # pragma: no cover
    _DD_IMPORT_ERROR = str(_e)
    print("[docker-desktop] 能力模块加载失败：%s" % _e, flush=True)


def _dd_pkg_name(container_name):
    """容器名 → 壳应用包名（与 docker_desktop.publish_to_desktop 保持一致）。"""
    if _dd is None:
        return ""
    return _dd.PKG_PREFIX + _dd.safe_appname(container_name)


# ---------------------------------------------------------------------------
# 🔴🔴🔴 v1.2.30：Docker 应用列表的**短 TTL 缓存**
#
# 老板实测（2026-12-10）：「很多时候打开都加载不出来，需要刷新一下才行」。
# 根因：/api/docker/apps 底层要跑 `docker ps` + N 次 `docker inspect` + 一次
#       psql，实机耗时 3~25 秒（Docker daemon 慢时更久）⇒ 逼近前端 25 秒
#       超时线 ⇒ 卡片一直转圈到超时。「刷新一下就好」是因为第二次 Docker
#       daemon 已热身（CLI 连接 + 元数据缓存）。
#
# ⇒ 缓存 5 秒：同时刻的重复请求只跑一次重活。
# ⚠️ 缓存**只存采集结果**（items / hidden），「是否已发布」「外网 URL」
#    每次实时算 —— 它们在发布/撤下后会变，缓存会导致按钮状态不对。
# ---------------------------------------------------------------------------
DOCKER_APPS_CACHE_TTL = 5.0
_DOCKER_APPS_CACHE = {"ts": 0.0, "payload": None}
_DOCKER_APPS_CACHE_LOCK = threading.Lock()


def _docker_apps_cache_get():
    """取缓存的采集结果；过期或无缓存返回 None。"""
    with _DOCKER_APPS_CACHE_LOCK:
        payload = _DOCKER_APPS_CACHE.get("payload")
        ts = _DOCKER_APPS_CACHE.get("ts", 0.0)
        if not payload:
            return None
        if (time.time() - ts) >= DOCKER_APPS_CACHE_TTL:
            return None
        return payload


def _docker_apps_cache_set(items, hidden):
    with _DOCKER_APPS_CACHE_LOCK:
        _DOCKER_APPS_CACHE["payload"] = (items, hidden)
        _DOCKER_APPS_CACHE["ts"] = time.time()


def _docker_apps_cache_clear():
    """发布/撤下/更新入口后必须清缓存 —— 容器状态可能变了。"""
    with _DOCKER_APPS_CACHE_LOCK:
        _DOCKER_APPS_CACHE["payload"] = None
        _DOCKER_APPS_CACHE["ts"] = 0.0


def _dd_published_map():
    """返回 {包名: True} —— 哪些壳应用**真的在桌面上有图标**。

    🔴🔴 判据演进（2026-11-29 实测踩坑）：
       ① 最初用「应用目录存在」判定 → 不准。应用装上了、appcenter 三张表都对了，
          但 trim_sac.entry / user_desktop_entry 缺行 ⇒ 桌面**没有图标**，
          前端却显示「已在桌面」→ 用户点不到。
       ② 现在改为查 trim_sac.entry 表里有同名 app_name ⇒ 这才是「桌面上有图标」
          的真实判据（entry 是桌面图标的唯一来源）。
       ③ 同时保留目录判据作为兜底（DB 不可用时不至于全显示未发布）。
    """
    out = {}
    if _dd is None:
        return out
    # 兜底：应用目录存在
    for base in ("/var/apps", "/usr/local/apps/@appcenter"):
        try:
            if not os.path.isdir(base):
                continue
            for name in os.listdir(base):
                if name.startswith(_dd.PKG_PREFIX):
                    out[name] = True
        except Exception:
            continue
    # 权威判据：trim_sac.entry 里有登记
    try:
        import desktop_entry as de
        res = de.list_desktop_entries()
        if res.get("success"):
            for it in res.get("items") or []:
                nm = it.get("appName") or ""
                if nm.startswith(_dd.PKG_PREFIX):
                    out[nm] = True
    except Exception:
        pass
    return out


def _dd_list_published():
    """已发布的壳应用清单（给前端展示用）。

    标题优先取 trim_sac.entry.title（用户在卡片里自定义过的名字），
    取不到再退回包名后缀。
    """
    titles = {}
    try:
        import desktop_entry as de
        res = de.list_desktop_entries()
        if res.get("success"):
            for it in res.get("items") or []:
                nm = it.get("appName") or ""
                if nm.startswith(_dd.PKG_PREFIX) if _dd else False:
                    t = (it.get("title") or "").strip()
                    if t:
                        titles[nm] = t
    except Exception:
        pass
    names = sorted(_dd_published_map().keys())
    out = []
    for n in names:
        fallback = n[len(_dd.PKG_PREFIX):] if _dd else n
        out.append({"pkgName": n, "title": titles.get(n) or fallback})
    return out


def _json_safe(obj):
    """把对象里的 inf / nan 递归替换成 None，保证能序列化成**合法 JSON**。

    ⚠️ v1.1.59：json.dumps 默认 allow_nan=True，会输出裸的 `Infinity` / `NaN`
    —— 浏览器 JSON.parse 会直接抛 SyntaxError，整个前端模块静默失败。
    这里做一层兜底：任何 inf / nan 都降级成 null。

    同时把 dict 的非字符串键转成字符串（JSON 只接受字符串键）。
    """
    import math
    if isinstance(obj, float):
        if math.isinf(obj) or math.isnan(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return dict((str(k), _json_safe(v)) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def _update_set(**kw):
    with _UPDATE_LOCK:
        for k, v in kw.items():
            if k in UPDATE_STATE:
                UPDATE_STATE[k] = v


def _download_any(urls, dest, progress_cb):
    """依次尝试候选下载地址（任一成功即返回字节数）；失败时抛异常。

    🔴🔴🔴 v1.2.52 加固（实机事故 2026-12-13 22:52）：
       老实现只要 HTTP 200 就把响应体**原样写进 dest** ⇒ 下载到 API 端点时
       写进去的是 **JSON**（6435 字节）⇒ 后面的大小校验拦住了（没造成卸载，
       这要归功于 v1.2.45 的预检闸门）⇒ 但老板看到的只是「反复提示有新版、
       点更新永远失败」，完全不知道发生了什么。
    ⇒ 现在加三道：
       ① **Content-Type 预检**：非二进制/JSON 的响应**直接跳过该源**；
       ② **gzip 魔数预检**：下载完先验首 2 字节是不是 1f 8b，
          不是 ⇒ 判定「下到的不是安装包」⇒ 换下一个源（而不是硬撑到后面）；
       ③ **大小下限**：安装包至少 100KB（fpk 实测 1.7MB）。
    """
    last_err = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                # ★ v1.2.52 ①：Content-Type 预检 —— JSON/HTML 一律不收
                ctype = (resp.headers.get("Content-Type", "") or "").lower()
                if ("application/json" in ctype or "text/html" in ctype
                        or "application/xml" in ctype):
                    raise RuntimeError(
                        "该地址返回的是 %s（不是安装包），已跳过" % ctype)
                total = int(resp.headers.get("Content-Length", "0") or "0")
                # ★ v1.2.52 ③：体积上限 —— 远大于正常 fpk 的响应一律可疑
                if total and total > 200 * 1024 * 1024:
                    raise RuntimeError("响应体积异常（%d 字节），已跳过" % total)
                got = 0
                with open(dest, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if total:
                            progress_cb(min(100, got * 100 // total))
            # ★ v1.2.52 ②：gzip 魔数预检 —— fpk 是 gzip 包（首两字节 1f 8b）
            try:
                with open(dest, "rb") as f:
                    magic = f.read(2)
            except Exception:
                magic = b""
            if magic != b"\x1f\x8b":
                raise RuntimeError(
                    "下载到的不是安装包（%d 字节，非 gzip），已跳过" % got)
            if got < 100000:
                raise RuntimeError("下载到的文件过小（%d 字节），已跳过" % got)
            return got
        except Exception as e:
            last_err = e
            log("下载失败 %s : %s" % (url, e))
            try:
                os.remove(dest)
            except Exception:
                pass
    raise last_err or RuntimeError("所有下载地址均失败")


def _sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(65536), b""):
            h.update(blk)
    return h.hexdigest()


def _find_config_backup():
    """定位 share 目录下的 fnhub.json，返回 (src, dst) 用于备份/恢复。"""
    candidates = []
    paths = os.environ.get("TRIM_DATA_SHARE_PATHS", "")
    if paths:
        for p in paths.split(":"):
            if p and os.path.isdir(p):
                candidates.append(p)
    for c in ("/var/apps/fnhub/shares/fnhub",
             "/var/apps/fnhub/share/fnhub"):
        if os.path.isdir(c):
            candidates.append(c)
    for base in candidates:
        src = os.path.join(base, "deskdata", "fnhub.json")
        if os.path.isfile(src):
            dst = os.path.join(_UPDATE_DIR, "fnhub_config_backup.json")
            return src, dst
    return None, None


def _recover_fpk_from_tpk(appname, out_dir):
    """从 appcenter 的 ``-tpk`` 解包残留里**回收**一个 fpk（回滚用）。

    🔴🔴🔴 v1.2.45：实机事故（2026-12-13 13:53 自动更新卸载后没装上）
       的善后手段 —— 新版装不上时，得有**旧版包**能把应用救回来。
       而 fnOS 安装后**不保留原始 fpk**，磁盘上唯一的旧版形态就是
       appcenter 解包出来的 ``/vol*/appcenter-downloads/<pkg>-<ver>-tpk/``
       （实测就是 fpk 的完整解包形态：manifest / app.tgz / cmd / config /
       wizard / ICON*.PNG）⇒ 重新 tar 回去即可原样重装。

       与 docker_desktop 的 -tpk 回收同一套机制（v1.2.43 验证过）。

    ⇒ 返回 fpk 路径；找不到返回 ""。
    """
    import glob as _glob
    import tarfile as _tarfile
    pats = ("/vol*/appcenter-downloads/%s-*-tpk" % appname,)
    dirs = []
    for pat in pats:
        try:
            dirs.extend(_glob.glob(pat))
        except Exception:
            continue
    # 按 mtime 倒序 ⇒ 优先用最新的那个
    def _mt(p):
        try:
            return os.path.getmtime(p)
        except Exception:
            return 0
    dirs.sort(key=_mt, reverse=True)
    for d in dirs:
        try:
            if not os.path.isfile(os.path.join(d, "manifest")):
                continue
            if not os.path.isfile(os.path.join(d, "app.tgz")):
                continue
            os.makedirs(out_dir, exist_ok=True)
            out = os.path.join(out_dir, "%s-rollback.fpk" % appname)
            names = []
            for root, subdirs, files in os.walk(d):
                subdirs.sort()
                for fn in sorted(files):
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, d)
                    names.append((rel, full))
            names.sort()
            with _tarfile.open(out, "w:gz") as tf:
                for rel, full in names:
                    ti = tf.gettarinfo(full, arcname=rel)
                    ti.uid = ti.gid = 0
                    ti.uname = ti.gname = "root"
                    ti.mtime = 0
                    with open(full, "rb") as f:
                        tf.addfile(ti, f)
            if os.path.getsize(out) > 0:
                log("已从 -tpk 残留回收回滚包：%s（源 %s）" % (out, d))
                return out
        except Exception as e:
            log("回收 -tpk 失败（%s）：%r" % (d, e))
            continue
    return ""


def _resolve_update_persist_dir():
    """解析「应用中心可见」的更新持久目录（放 fpk / 日志 / 结果标记）。

    🔴🔴🔴 v1.2.45：为什么不能用 /tmp（实机事故 2026-12-13 13:53 的根因）：
       appcenter-cli 的上传通道会把本地 fpk **上传**给 appcenter 服务端，
       而服务端只认**数据卷上的文件** ⇒ /tmp 里的文件传出去是**空文件**
       ⇒ 解包失败 ⇒ 5 次重试全败（实机证据：appcenter-downloads 下留下
       5 个**空的** upload-XXXXXXX-tpk 目录）⇒ 卸载成功、安装失败 ⇒ 应用消失。
       ⇒ 更新包必须放在 data-share（应用中心数据卷）下。

    ⇒ 优先 data-share；都没有时退回 /tmp（宁可慢也不能崩）。
    """
    for d in _UPD_FPK_DIR_CANDIDATES:
        try:
            if os.path.isdir(os.path.dirname(d)) or os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
                # 必须**可写**才算数（否则下载会失败）
                probe = os.path.join(d, ".wtest")
                with open(probe, "w") as f:
                    f.write("1")
                os.remove(probe)
                return d
        except Exception:
            continue
    return _UPDATE_DIR


def _launch_detached_installer(fpk, version):
    """完全脱离本服务会话地执行安装，确保本服务被杀也不影响安装继续。

    ⚠️ 两个关键点（1.1.10/1.1.11 实测教训）：
    1. 安装工具——NAS 本机没有 trim-cli（那是官方远程管理 CLI，装在电脑端）；
       本机预装的是 appcenter-cli（/usr/local/bin/appcenter-cli）。且
       install-fpk 对已安装应用是空操作（只输出 installed 不换包），
       升级必须先 uninstall 再 install-fpk。
       对策：脚本内 command -v 解析 appcenter-cli，失败则直接用
       /usr/local/bin/appcenter-cli 绝对路径兜底。
    2. 结果回传——脚本成败要写结果标记文件，/api/update/status 读到
       error 标记时把 restarting 改判为 error，前端才能正确显示失败并可重试。

    🔴🔴🔴 v1.2.45 重大加固（实机事故：2026-12-13 13:53 自动更新把应用
    卸载了却没装上 ⇒ 主应用从应用列表消失）：
       ① **卸载前必须验证 fpk 真实可用**（存在 + 非空 + 可读）
          —— 不通过就**直接退出，绝不卸载**。
       ② **卸载后安装失败 ⇒ 自动回滚**：用旧版 fpk 重装；
          旧版包也没有 ⇒ 至少把失败原因写清楚，让前端能提示用户手动装。
       ③ 日志与结果标记改写**持久路径**（原来在 /tmp，
          卸载时可能被清 ⇒ 事后查不到任何线索，这是本次事故查不快的直接原因）。
    """
    # 🔴 v1.2.45：日志与结果标记改放**持久路径**（原来在 /tmp，卸载即失）
    persist_dir = _resolve_update_persist_dir()
    log_path = os.path.join(persist_dir, "fnhub_update.log")
    result_path = os.path.join(persist_dir, "fnhub_update_result")
    script_path = os.path.join(persist_dir, "fnhub_updater.sh")
    try:
        if os.path.exists(result_path):
            os.remove(result_path)
    except Exception:
        pass
    # 配置备份（仅 uninstall+install 回退路径需要）
    cfg_src, cfg_dst = _find_config_backup()
    backup = ""
    restore = ""
    if cfg_src:
        backup = "cp -f '%s' '%s' 2>/dev/null || true; " % (cfg_src, cfg_dst)
        restore = "cp -f '%s' '%s' 2>/dev/null || true; " % (cfg_dst, cfg_src)
    # 1.1.13 实测教训：install-fpk 在卸载后的全新安装必须 --volume 指定存储卷
    #（否则报 Use --volume ...，且 CLI 退出码仍为 0 → 假成功）。
    # 对策：卸载前从 target 软链解析原安装卷；装回时优先原卷，
    # 成败以「安装目录真实存在」为准，不信任 RC；失败则逐卷重试。
    script = (
        "#!/bin/bash\n"
        "FPK='%s'\nLOG='%s'\nVER='%s'\nRESULT='%s'\n"
        "echo \"[$(date)] bootstrap update to $VER\" >> \"$LOG\"\n"
        "CLI=\"$(command -v appcenter-cli 2>/dev/null || true)\"\n"
        "if [ -z \"$CLI\" ]; then CLI=\"/usr/trim/bin/appcenter-cli\"; fi\n"
        "if [ ! -x \"$CLI\" ]; then CLI=\"/usr/local/bin/appcenter-cli\"; fi\n"
        "if [ ! -x \"$CLI\" ]; then\n"
        "  echo \"[$(date)] 致命：找不到 appcenter-cli（PATH=$PATH）\" >> \"$LOG\"\n"
        "  echo \"error:找不到 appcenter-cli，无法执行自动安装\" > \"$RESULT\"\n"
        "  exit 1\n"
        "fi\n"
        "echo \"[$(date)] cli: $CLI\" >> \"$LOG\"\n"
        # 🔴🔴🔴 v1.2.45 预检闸门：**卸载前**必须确认 fpk 真实可用。
        #   实机事故（2026-12-13 13:53）：旧实现直接把 /tmp 里的 fpk 丢给
        #   appcenter-cli，而 appcenter 的上传通道**看不见 /tmp**
        #   ⇒ 上传空文件 ⇒ 解包失败 ⇒ 卸载成功、安装失败 ⇒ 应用消失。
        #   ⇒ 这里先验「存在 + 非空 + 是 gzip」，不通过就**直接退出，绝不卸载**。
        "if [ ! -f \"$FPK\" ]; then\n"
        "  echo \"[$(date)] 预检失败：更新包不存在（$FPK）—— 中止，不卸载\" >> \"$LOG\"\n"
        "  echo \"error:更新包不存在，已中止更新（应用未卸载）\" > \"$RESULT\"\n"
        "  exit 2\n"
        "fi\n"
        "FSZ=\"$(wc -c < \"$FPK\" 2>/dev/null || echo 0)\"\n"
        "if [ \"$FSZ\" -lt 100000 ]; then\n"
        "  echo \"[$(date)] 预检失败：更新包过小（${FSZ} 字节）—— 中止，不卸载\" >> \"$LOG\"\n"
        "  echo \"error:更新包损坏（仅 ${FSZ} 字节），已中止更新（应用未卸载）\" > \"$RESULT\"\n"
        "  exit 2\n"
        "fi\n"
        # ⚠️ 魔数检测必须容忍 od 的可变分隔（实测 od -An -tx1 输出「1f  8b」是
        #    **两个空格**，写成 grep "1f 8b" 会永远不匹配 ⇒ 真实 fpk 也被当坏包
        #    拦下 ⇒ 永远装不上）。⇒ 去掉所有空白再比对。
        "if ! head -c 2 \"$FPK\" | od -An -N2 -tx1 | tr -d ' \\n' | grep -qi '^1f8b'; then\n"
        "  echo \"[$(date)] 预检失败：不是 gzip 包 —— 中止，不卸载\" >> \"$LOG\"\n"
        "  echo \"error:更新包格式异常，已中止更新（应用未卸载）\" > \"$RESULT\"\n"
        "  exit 2\n"
        "fi\n"
        "echo \"[$(date)] 预检通过：fpk ${FSZ} 字节，位于 $FPK\" >> \"$LOG\"\n"
        "VOL=''\n"
        "TGT=\"$(readlink -f /var/apps/fnhub/target 2>/dev/null || true)\"\n"
        "case \"$TGT\" in /vol[0-9]*) VOL=\"${TGT#/vol}\"; VOL=\"${VOL%%%%/*}\";; esac\n"
        "echo \"[$(date)] 原安装卷: ${VOL:-未知}（$TGT）\" >> \"$LOG\"\n"
        "%s"  # backup（卸载前把配置备份出来）
        # 🔴🔴🔴 v1.2.45 **实机实测补充**：安装前必须清掉**同名**的 -tpk 解包残留。
        #   appcenter 把 fpk 解包到 /vol*/appcenter-downloads/<pkg>-<ver>-tpk/，
        #   同名残留会让下一次安装直接报 `code:10233`（解包目录已存在），
        #   而 install-fpk **退出码仍是 0** ⇒ 只看退出码会把失败当成功。
        #   （与 v1.2.43 docker_desktop.py 的 _clean_downloads_residue 同思路。）
        #   ⚠️ 安全边界：只删「目录名以 fnhub- 开头且以 -tpk 结尾」的，
        #      **不碰** fnhub-dk-* 那些壳的残留（它们以 fnhub-dk 开头，
        #      但 fnhub- 也会匹配到 ⇒ 用精确边界再排除一层）。
        "for d in /vol*/appcenter-downloads/fnhub-*-tpk; do\n"
        "  case \"$(basename \"$d\")\" in\n"
        "    fnhub-dk-*) continue ;;   # 壳的残留，不动\n"
        "  esac\n"
        "  rm -rf \"$d\" 2>/dev/null && echo \"[$(date)] 清理同名 -tpk 残留：$d\" >> \"$LOG\"\n"
        "done\n"
        "echo \"[$(date)] uninstall fnhub\" >> \"$LOG\"\n"
        "yes 2>/dev/null | timeout 300 \"$CLI\" uninstall fnhub >> \"$LOG\" 2>&1 || true\n"
        "echo \"[$(date)] install-fpk\" >> \"$LOG\"\n"
        "if [ -n \"$VOL\" ]; then\n"
        "  timeout 600 \"$CLI\" install-fpk \"$FPK\" --volume \"$VOL\" >> \"$LOG\" 2>&1\n"
        "else\n"
        "  timeout 600 \"$CLI\" install-fpk \"$FPK\" >> \"$LOG\" 2>&1\n"
        "fi\n"
        # 🔴🔴🔴 v1.2.45 **实机实测修正**（2026-12-13 06:31 真机日志坐实）：
        #   原判定用「安装目录存在」：[ -d /var/apps/fnhub ] ||
        #   [ -d /usr/local/apps/@appcenter/fnhub ]
        #   ⇒ 但这台 fnOS 上**这两个路径都不存在**（真实安装位置是
        #     /vol1/@appmeta/<app>，见实机 find 结果）⇒ 安装明明成功
        #     （日志明确打了 [Info]Installation complete.），却被判成失败
        #     ⇒ 误触发回滚 ⇒ 前端报「请手动安装」—— 假失败。
        #   ⇒ 改成**权威判据**：`appcenter-cli list` 里出现 fnhub
        #     （与 v1.2.43 docker_desktop.py 的 _app_still_installed 同思路），
        #     目录检查降级为**兜底**（多路径都试，都不行才认失败）。
        "ok=0\n"
        "check_installed() {\n"
        # 权威判据：应用中心已装列表里有 fnhub
        "  timeout 60 \"$CLI\" list 2>/dev/null | grep -qE '(^|[^A-Za-z0-9_-])fnhub([^A-Za-z0-9_-]|$)' && return 0\n"
        # 兜底：已知可能的安装位置（不同 fnOS 版本路径不同）
        "  for d in /var/apps/fnhub /usr/local/apps/@appcenter/fnhub /usr/local/apps/fnhub /vol*/@appmeta/fnhub; do\n"
        "    [ -d \"$d\" ] && return 0\n"
        "  done\n"
        "  return 1\n"
        "}\n"
        "for v in \"$VOL\" 1 2 3 4; do\n"
        "  [ -z \"$v\" ] && continue\n"
        "  if check_installed; then ok=1; break; fi\n"
        "  echo \"[$(date)] 未检出安装痕迹，重试 --volume $v\" >> \"$LOG\"\n"
        "  timeout 600 \"$CLI\" install-fpk \"$FPK\" --volume \"$v\" >> \"$LOG\" 2>&1\n"
        "done\n"
        # ⚠️ 装完再等一次：appcenter 的 list 刷新有秒级滞后（docker_desktop.py 实测）
        "  if [ \"$ok\" -ne 1 ] && check_installed; then ok=1; fi\n"
        # 🔴🔴🔴 v1.2.45 回滚：卸载后安装失败 ⇒ 应用已经消失
        #   ⇒ 必须救回来。实机事故（2026-12-13 13:53）就是这么变成「应用没了」的。
        #   ⇒ ① 先用**旧版包**重装（若有留存副本）；
        #     ② 再试「不带 --volume」的默认安装；
        #     ③ 都失败 ⇒ 明确报错（前端提示用户手动装），不再沉默。
        "if [ \"$ok\" -ne 1 ]; then\n"
        "  echo \"[$(date)] ★ 新版安装失败 ⇒ 启动回滚\" >> \"$LOG\"\n"
        "  OLD=\"$(ls -1t \"$(dirname \"$FPK\")\"/fnhub_*.fpk 2>/dev/null | grep -v \"$(basename \"$FPK\")\" | head -1)\"\n"
        "  if [ -n \"$OLD\" ] && [ -s \"$OLD\" ]; then\n"
        "    echo \"[$(date)] 回滚：尝试用旧版包重装 $OLD\" >> \"$LOG\"\n"
        "    for v in \"$VOL\" 1 2 3 4; do\n"
        "      [ -z \"$v\" ] && continue\n"
        "      timeout 600 \"$CLI\" install-fpk \"$OLD\" --volume \"$v\" >> \"$LOG\" 2>&1\n"
        "      if check_installed; then\n"
        "        ok=1; echo \"[$(date)] 回滚成功（$OLD，卷 $v）\" >> \"$LOG\"; break\n"
        "      fi\n"
        "    done\n"
        "  else\n"
        "    echo \"[$(date)] 无旧版包可回滚，尝试默认安装\" >> \"$LOG\"\n"
        "    timeout 600 \"$CLI\" install-fpk \"$FPK\" >> \"$LOG\" 2>&1\n"
        "    if check_installed; then ok=1; fi\n"
        "  fi\n"
        "fi\n"
        "%s"  # restore（装好后把配置放回去）
        "if [ \"$ok\" -eq 1 ]; then\n"
        "  echo \"[$(date)] updater exit ok\" >> \"$LOG\"\n"
        "  echo ok > \"$RESULT\"\n"
        "  exit 0\n"
        "else\n"
        "  echo \"[$(date)] updater exit 失败：重试各卷 + 回滚后仍未安装成功\" >> \"$LOG\"\n"
        "  echo \"error:自动安装失败且回滚失败，请到应用中心手动安装最新版本\" > \"$RESULT\"\n"
        # ⚠️ 必须**非 0 退出**：否则调用方（前端/守护）看不出失败，
        #    只能靠读 RESULT 文件；而 RESULT 之前写在 /tmp，卸载即失 ⇒ 彻底失联。
        "  exit 1\n"
        "fi\n"
    ) % (fpk, log_path, version, result_path, backup, restore)
    with open(script_path, "w") as f:
        f.write(script)
    os.chmod(script_path, 0o755)
    log("启动脱离会话安装脚本: %s" % script_path)
    # start_new_session=True 在 POSIX 上等价于 setsid：让安装脚本成为新会话首领，
    # 本服务（父进程）被应用中心重启杀掉也不影响安装继续。无需依赖 setsid 二进制。
    env = dict(os.environ)
    # 应用中心启动的本服务 PATH 精简 → 前置兜底（appcenter-cli 在 /usr/local/bin）
    env["PATH"] = "/usr/local/bin:/usr/trim/bin:" + env.get("PATH", "")
    subprocess.Popen(
        ["bash", script_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, env=env,
        start_new_session=True,
    )


def _update_worker(url, version, sha256):
    try:
        # 🔴 v1.2.45：下载到**持久路径**（应用中心可见），不用 /tmp
        #    （实机事故 2026-12-13：/tmp 的 fpk 上传给 appcenter 时是空文件
        #     ⇒ 解包失败 ⇒ 卸载成功、安装失败 ⇒ 主应用消失）
        try:
            _upd_dir = _resolve_update_persist_dir()
        except Exception:
            _upd_dir = _UPDATE_DIR
        fpk = os.path.join(_upd_dir, "fnhub_update_%s.fpk" % version)

        # 🔴 v1.2.45：**先留旧版包**（回滚料）
        #    实机事故（2026-12-13 13:53）：新版装不上时，应用已经卸载了，
        #    而 fnOS 安装后不保留原始 fpk ⇒ 没有旧版包就**救不回来**。
        #    ⇒ 在卸载之前，从 appcenter 的 -tpk 残留里回收一份旧版包。
        try:
            _rb = _recover_fpk_from_tpk("fnhub", _upd_dir)
            if _rb:
                _update_set(message="已备份旧版本安装包（用于失败回滚）…")
        except Exception as e:
            log("备份旧版包失败（忽略）：%r" % (e,))
        _update_set(phase="downloading", progress=0, version=version,
                    message="正在下载更新包…", error="")
        # 下载候选：原地址 + jsDelivr 多镜像互换 + gh 代理兜底
        import re as _re
        cands = [url]
        if "jsdelivr.net" in url:
            for h in ("fastly.jsdelivr.net", "gcore.jsdelivr.net",
                      "testingcf.jsdelivr.net", "cdn.jsdelivr.net"):
                alt = _re.sub(r"https://[a-z0-9.]*jsdelivr\.net",
                              "https://" + h, url, count=1)
                if alt not in cands:
                    cands.append(alt)
        cands.append("https://ghfast.top/" + url)
        cands.append("https://gh-proxy.com/" + url)
        cands.append("https://ghproxy.net/" + url)
        cands.append("https://github.moeyy.xyz/" + url)
        cands.append("https://ghproxy.cc/" + url)
        _download_any(cands, fpk, lambda p: _update_set(progress=p))
        _update_set(phase="verifying", message="正在校验安装包…")
        # 🔴 v1.2.45：**下载后必须校验文件真实完整**，否则宁可报错也别往下走。
        #    （半截文件会让安装脚本在「已卸载」之后才发现装不上 ⇒ 应用消失。）
        try:
            _sz = os.path.getsize(fpk)
        except Exception:
            _sz = 0
        if _sz < 100000:
            raise RuntimeError("下载的安装包异常（仅 %d 字节），已中止（应用未卸载）" % _sz)
        # gzip 完整性自检（tarfile 会报 BadGzipFile）
        try:
            import tarfile as _tf
            with _tf.open(fpk, "r:gz") as _t:
                _names = _t.getnames()
            if not _names:
                raise RuntimeError("安装包内容为空")
            if "manifest" not in _names:
                raise RuntimeError("安装包缺少 manifest")
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError("安装包不是有效的 fpk（%s），已中止（应用未卸载）" % e)
        if sha256:
            actual = _sha256_of(fpk)
            if actual.lower() != sha256.lower():
                raise RuntimeError("校验失败：期望 %s 实际 %s" % (sha256[:12], actual[:12]))
        _update_set(phase="installing", progress=100, message="正在静默安装更新（无需操作）…")
        _launch_detached_installer(fpk, version)
        # 给安装脚本一点时间启动，随后标记即将重启
        time.sleep(3)
        _update_set(phase="restarting", message="更新已应用，服务即将重启…")
    except Exception as e:
        _update_set(phase="error", error=str(e), message="更新失败：%s" % e)
        log("自动更新失败: %s" % e)


class Handler(BaseHTTPRequestHandler):
    server_version = "fnhub/1.0"
    protocol_version = "HTTP/1.1"

    # ★★ v1.2.39：本次请求的响应是否已经发出（类属性兜底 + 实例级覆盖）。
    #   ★ 为什么要这个标记：
    #     `do_GET` 的分派「靠返回值决定要不要继续往下走」，
    #     任何 handler 漏一个 `return True` ⇒ 请求就会漏进 CGI 兜底
    #     ⇒ **fork 一个 bash 进程** ⇒ 实机 460~660 次/秒 的 fork 风暴。
    #   ★ 怎么防：
    #     响应一旦发出（`_send` 里置位），`_run_cgi` 入口就**拒绝**再 fork
    #     ⇒ 漏 return 的后果从「CPU 打满」降级为「这次响应被跳过」。
    _response_sent = False

    # ---------------- 基础工具 ----------------
    def handle_one_request(self):
        # ★ v1.2.39：**每个请求**重置「响应已发出」标记。
        #   ⚠️ 不能放在 setup() 里 —— setup() 是**按连接**调用的，
        #     而 protocol_version = HTTP/1.1 会 keep-alive 复用连接
        #     ⇒ 第二个请求会误判「上一个请求已发过响应」⇒ 被护栏误拦。
        #   ⇒ handle_one_request() 才是**按请求**调用。
        self._response_sent = False
        BaseHTTPRequestHandler.handle_one_request(self)

    def log_message(self, fmt, *args):
        pass  # 自己记录

    def _strip_gateway_prefix(self):
        """剥掉网关前缀，让同一个 Handler 既伺候 9910 直连、也伺候 /app/fnhub。

        实测 fnOS 网关转发时不剥前缀：浏览器请求 /app/fnhub/api/config，
        应用收到的是 /app/fnhub/api/config（可对照 Fndesk 的 access.log）。
        所以这里自己剥，下游所有路由逻辑完全不用改。
        """
        p = self.path or "/"
        pre = GATEWAY_PREFIX
        if pre and (p == pre or p.startswith(pre + "/") or p.startswith(pre + "?")):
            p = p[len(pre):] or "/"
            if not p.startswith("/"):
                p = "/" + p
            self.path = p

    def _send_json(self, code, obj):
        try:
            # ⚠️ v1.1.59 修复（致命）：json.dumps 默认 allow_nan=True，
            #    会把 float('inf') / float('nan') 写成裸的 `Infinity` / `NaN`
            #    —— 这**不是合法 JSON**，浏览器 JSON.parse 直接抛 SyntaxError
            #    → 前端整个模块静默失败（实测：电价面板显示「读取失败」）。
            #    allow_nan=False 会在遇到这类值时抛异常 → 这里统一降级成 null。
            body = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode(
                "utf-8", "replace")
        except Exception:
            try:
                body = json.dumps(_json_safe(obj), ensure_ascii=False,
                                  allow_nan=False).encode("utf-8", "replace")
            except Exception:
                body = b"{}"
        self._send(code, body, "application/json; charset=utf-8")

    def _normalize_api_path(self):
        """把请求路径归一成**裸**的 /api/... 形态，供 _maybe_api_local 匹配。

        ★★★ v1.2.39 修复（实机 CPU 风暴根因）：
          实机事故（2026-12-12）：fnhub 后端以 **每秒 460~660 次**的速率
          fork bash CGI 子进程，4 核 J3455 被 fork/exec 打满（load 20），
          而进程列表里每个都「看起来不忙」。

          故障链条（逐环实测）：
            ① 客户端高频请求 /api/cleanup/kinds
            ② 路径**带前缀**到达 9910（/cgi/ThirdParty/fnhub/index.cgi/api/...）
            ③ `_maybe_api_local()` 用 `p == "/api/cleanup/kinds"` **精确字符串匹配**
               ⇒ 带前缀时匹配不上 ⇒ 掉进「CGI 兜底」
            ④ CGI 兜底 = **每请求 fork 一个完整 bash CGI 进程**
               （bash CGI 内部还会再 curl 一次 9910 的干净路径，
                 干净路径 16ms 就能返回 ⇒ 外层却付了一整个 bash 进程的代价）
            ⇒ 纯净路径本该**毫秒级直答**，却叠成了进程风暴。

        ⇒ 修法：**匹配前先归一路径**（剥 CGI 前缀 / 网关前缀 / 尾斜杠），
          让**所有**形态的 /api/* 都走 Python 本地路由。

        ★ 为什么不能只放宽匹配：
          即使「带前缀」也能匹配上，若实现方式是「再拼回前缀去查表」，
          仍要靠字符串比较逐条试 ⇒ 慢且脆。**归一一次、比对一次**最省。
        ★ 为什么尾斜杠也要归一：
          `p.rstrip("/")` 原本只在这里做，而 `/api/cleanup/kinds/`（带尾斜杠）
          与 `/api/cleanup/kinds` 语义相同 ⇒ 必须等价。
        """
        p = (self.path or "/").split("?", 1)[0]
        # ① 剥 CGI 前缀（/cgi/ThirdParty/fnhub/index.cgi）——
        #    ⚠️ 这里**必须**剥：它才是风暴的真正来源。
        if p.startswith(CGI_PREFIX):
            p = p[len(CGI_PREFIX):] or "/"
        # ② 剥网关前缀（/app/fnhub）—— 正常路径已被 _strip_gateway_prefix 剥过，
        #    这里再剥一次是为了兜住「前缀套前缀」的形态。
        pre = GATEWAY_PREFIX
        if pre and (p == pre or p.startswith(pre + "/")):
            p = p[len(pre):] or "/"
        # ③ 归一：补前导斜杠、去尾斜杠（根路径保持 /）
        if not p.startswith("/"):
            p = "/" + p
        while len(p) > 1 and p.endswith("/"):
            p = p[:-1]
        return p

    def _maybe_api_local(self):
        """拦截由本 Python 服务直接处理的 /api/* 端点（不走 CGI）。

        返回 True 表示已处理。这样「下载/安装/重启」这类需要本地系统权限的动作
        就能在本服务里完成，浏览器与 CGI 都无法执行系统安装命令。

        ★ v1.2.39：**匹配前先归一路径**（见 _normalize_api_path）——
          原实现用裸 `self.path` 精确匹配 ⇒ 带前缀的请求匹配不上
          ⇒ 掉进 bash CGI 兜底 ⇒ 实机 fork 风暴打满 CPU。
        """
        p = self._normalize_api_path()
        if p == "/api/update/status":
            with _UPDATE_LOCK:
                st = dict(UPDATE_STATE)
            # 安装脚本的结果标记：脚本失败时状态不会自然离开 restarting
            # （服务没被重启），必须依据标记把 phase 改判为 error。
            if st.get("phase") == "restarting":
                # 🔴 v1.2.45：结果标记改放**持久路径**（原来在 /tmp，
                #    卸载时被清 ⇒ 事后连失败原因都查不到）。
                #    ⇒ 同时兼容旧位置（老版本留下的标记）。
                for _d in (_resolve_update_persist_dir(), _UPDATE_DIR):
                    try:
                        with open(os.path.join(_d, "fnhub_update_result")) as f:
                            r = f.read().strip()
                        if r.startswith("error"):
                            st["phase"] = "error"
                            st["error"] = r.split("error:", 1)[1] or "安装脚本失败"
                            st["message"] = "更新失败"
                        break
                    except Exception:
                        continue
            self._send_json(200, st)
            return True
        if p == "/api/update/start" and self.command == "POST":
            return self._handle_update_start()
        if p == "/api/monitor":
            return self._handle_monitor()
        if p == "/api/monitor/history":
            return self._handle_monitor_history()
        if p == "/api/monitor/thresholds":
            if self.command == "POST":
                return self._handle_thresholds_save()
            return self._handle_thresholds_get()
        if p == "/api/monitor/alerts":
            if self.command == "POST":
                return self._handle_alerts_save()
            return self._handle_alerts_get()
        if p == "/api/monitor/alerts/test":
            if self.command == "POST":
                return self._handle_alerts_test()
            return self._handle_alerts_get()
        if p == "/api/monitor/alerts/status":
            return self._handle_alerts_status()
        if p == "/api/power/stats":
            return self._handle_power_stats()
        if p == "/api/power/daily":
            return self._handle_power_daily()
        if p == "/api/power/tariff":
            if self.command == "POST":
                return self._handle_tariff_save()
            return self._handle_tariff_get()
        if p == "/api/storage/scan":
            return self._handle_storage_scan()
        if p == "/api/storage/history":
            return self._handle_storage_history()
        # ---------- Docker 应用发布到桌面（系统工具）----------
        if p == "/api/docker/apps":
            return self._handle_docker_apps()
        if p == "/api/docker/publish":
            if self.command == "POST":
                return self._handle_docker_publish()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        if p == "/api/docker/desktop-list":
            return self._handle_docker_desktop_list()
        if p == "/api/docker/refresh":
            if self.command == "POST":
                return self._handle_docker_refresh()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        if p == "/api/docker/unpublish":
            if self.command == "POST":
                return self._handle_docker_unpublish()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        # ---------- 系统清理（系统工具 → 系统清理卡片）----------
        if p == "/api/cleanup/scan":
            return self._handle_cleanup_scan()
        if p == "/api/cleanup/execute":
            if self.command == "POST":
                return self._handle_cleanup_execute()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        # ★ v1.2.35：批量执行（服务端切批，前端一次请求搞定上千项）
        if p == "/api/cleanup/execute_batch":
            if self.command == "POST":
                return self._handle_cleanup_execute_batch()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        if p == "/api/cleanup/kinds":
            return self._handle_cleanup_kinds()
        if p == "/api/cleanup/scope":
            if self.command == "POST":
                return self._handle_cleanup_scope_save()
            return self._handle_cleanup_scope_get()
        if p == "/api/cleanup/history":
            return self._handle_cleanup_history()
        # ★ v1.2.35：写一条合并后的清理历史（前端分批执行后调用）
        if p == "/api/cleanup/history_add":
            if self.command == "POST":
                return self._handle_cleanup_history_add()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        # ---------- Fn在线影视插件（fnm-lite，系统工具）----------
        if p == "/api/fnm/status":
            return self._handle_fnm_status()
        if p == "/api/fnm/install":
            if self.command == "POST":
                return self._handle_fnm_install()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        if p == "/api/fnm/upgrade":
            if self.command == "POST":
                return self._handle_fnm_upgrade()
            self._send_json(405, {"success": False, "error": "该接口需要 POST"})
            return True
        # ---------- 资料云备份（☁ 资料云备份标签页）----------
        # 统一入口：/api/cloudbackup/<sub> 交给 cloud_backup.CloudBackupService.handle
        #   GET/HEAD：query 透传（trend?minutes=…&run_id=…、log?lines=…、browse/*?path=…）
        #   POST：原始请求体字节透传（settings/start/pause/stop/scan），由模块自己解析校验
        if p == "/api/cloudbackup" or p.startswith("/api/cloudbackup/"):
            return self._handle_cloud_backup(p)
        return False

    def _handle_cloud_backup(self, p):
        if _CLOUD_BACKUP is None:
            self._send_json(503, {"ok": False, "error": "资料云备份模块不可用：%s"
                                  % (_CLOUD_BACKUP_IMPORT_ERROR or "未知原因")})
            return True
        sub = p[len("/api/cloudbackup"):] or "/"
        raw_path = self.path or "/"
        query = raw_path.split("?", 1)[1] if "?" in raw_path else ""
        body = b""
        if self.command == "POST":
            try:
                body = self._read_body()
            except Exception as e:
                self._send_json(400, {"ok": False, "error": "读取请求体失败: %s" % e})
                return True
        if self.command not in ("GET", "HEAD", "POST"):
            self._send_json(405, {"ok": False, "error": "不支持的方法"})
            return True
        try:
            code, obj = _CLOUD_BACKUP.api_handle(self.command, sub, query, body)
        except Exception as e:  # pragma: no cover
            code, obj = 500, {"ok": False, "error": "服务端错误: %s" % e}
        self._send_json(code, obj)
        return True

    def _handle_storage_scan(self):
        """手动触发一次硬盘巡检（POST）。

        巡检要跑 smartctl，耗时可达十几秒，所以只接受 POST 明确触发，
        不做 GET 侧的隐式巡检。
        """
        if _MONITOR is None or _mc is None:
            self._send_json(503, {"success": False, "error": "监控模块不可用"})
            return True
        try:
            result = _mc.storage_scan_now()
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        ok = bool(result and result.get("ok"))
        self._send_json(200 if ok else 400, {
            "success": ok,
            "result": result,
            "error": "" if ok else (result or {}).get("error", "巡检失败"),
        })
        return True

    def _handle_storage_history(self):
        """单盘巡检历史：GET /api/storage/history?dev=sda&serial=XXX&limit=60"""
        if _MONITOR is None or _mc is None:
            self._send_json(503, {"success": False, "error": "监控模块不可用"})
            return True
        q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        dev = (q.get("dev", [""])[0] or "").strip()
        serial = (q.get("serial", [""])[0] or "").strip()
        try:
            limit = int(q.get("limit", ["60"])[0] or 60)
        except Exception:
            limit = 60
        if not dev:
            self._send_json(400, {"success": False, "error": "缺少 dev 参数"})
            return True
        try:
            rows = _mc.storage_disk_history(dev, limit, serial=serial)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        self._send_json(200, {"success": True, "dev": dev, "serial": serial,
                              "history": rows})
        return True

    # ================= Docker 应用发布到桌面（系统工具） =================
    def _handle_docker_apps(self):
        """列出 NAS 上的 Docker 容器（运行中 + 已停止都列出）。

        🔴🔴🔴 v1.2.30：加了**短 TTL 缓存**（老板实测「打开就加载不出来，
        要刷新一下才行」）。

        根因：底层要跑 `docker ps` + N 次 `docker inspect` + 一次 psql，
        实机上耗时 3~25 秒（Docker daemon 慢时更久）⇒ 逼近前端 25 秒
        超时线 ⇒ 卡片一直转圈。而「刷新一下就好」是因为第二次 Docker
        daemon 已热身。

        ⇒ 缓存 5 秒：同一时刻的重复请求（页面多处触发 / 用户狂点刷新）
          只跑一次重活；超过 5 秒自动重新采集，不会拿到过期数据。
        ⇒ 缓存**只存采集结果**（items/hidden），「是否已发布」和
          「外网 URL」每次实时算 —— 这两项在发布/撤下后会变，
          缓存它们会导致按钮状态不对（规则：可配置项不做常量快照）。
        """
        if _dd is None:
            self._send_json(503, {"success": False, "available": False,
                                  "error": "Docker 桌面发布能力不可用：%s"
                                          % (_DD_IMPORT_ERROR or "未知原因"),
                                  "items": []})
            return True
        now = time.time()
        cached = _docker_apps_cache_get()
        if cached:
            items, hidden = cached
        else:
            try:
                items, err, hidden = _dd.list_containers(include_stopped=True)
            except Exception as e:
                self._send_json(500, {"success": False, "error": str(e)})
                return True
            if err:
                self._send_json(503, {"success": False, "available": False,
                                      "error": err, "items": []})
                return True
            _docker_apps_cache_set(items, hidden)
        # 标注每个容器是否已被发布到桌面
        published = _dd_published_map()
        for it in items:
            pkg = _dd_pkg_name(it.get("name") or "")
            it["published"] = published.get(pkg, False)
            it["pkgName"] = pkg
            it["suggestPort"] = _dd.pick_port(it)
            # 🔴 v1.2.3：回填已发布壳的外网 URL ⇒ 前端输入框预填，
            #    重新发布时不会把老板录的地址弄丢。
            it["externalUrl"] = ""
            if it["published"]:
                try:
                    it["externalUrl"] = _dd.installed_shell_external_url(pkg)
                except Exception:
                    it["externalUrl"] = ""
        # 🔴 2026-11-29：被隐藏的辅助组件容器（老板要求「不是真实应用的容器
        #    就不要呈现」）—— 只给名称与原因，不给端口等发布信息。
        hidden_brief = [{
            "name": h.get("name") or "",
            "image": h.get("image") or "",
            "reason": h.get("helperReason") or "",
        } for h in (hidden or [])]
        self._send_json(200, {"success": True, "available": True,
                              "count": len(items), "items": items,
                              "hiddenCount": len(hidden_brief),
                              "hidden": hidden_brief})
        return True

    def _handle_docker_publish(self):
        """把指定 Docker 容器发布到 fnOS 桌面（POST）。

        请求体：{"container": "openlist", "title": "可选显示名", "port": 5244,
                "externalUrl": "可选外网 URL（https://…）"}

        🔴 v1.2.3：内网走 fnOS 原生直连（protocol+port+fnDomain 自动分流内外网），
        外网 URL 作为「外部入口」备选，写进壳的 ui/external_url 并生成承载页。
        """
        try:
            body = self._read_json_body()
        except Exception as e:
            self._send_json(400, {"success": False, "error": "请求体解析失败：%s" % e})
            return True
        container = str((body or {}).get("container") or "").strip()
        if not container:
            self._send_json(400, {"success": False, "error": "缺少 container 参数"})
            return True
        if _dd is None:
            self._send_json(503, {"success": False,
                                  "error": "Docker 桌面发布能力不可用：%s"
                                          % (_DD_IMPORT_ERROR or "未知原因")})
            return True
        title = str((body or {}).get("title") or "").strip()
        port_raw = (body or {}).get("port")
        port = None
        if port_raw not in (None, "", "0", 0):
            try:
                port = int(port_raw)
            except Exception:
                self._send_json(400, {"success": False, "error": "端口参数非法"})
                return True
        # 🔴🔴🔴 v1.2.3：外网 URL（可选）—— 非空时作为「外部入口」备选。
        #    校验失败直接拦下（错误信息由 normalize_external_url 给出）。
        external_url = str((body or {}).get("externalUrl")
                           or (body or {}).get("external_url") or "").strip()
        if external_url:
            try:
                ok, norm_url, err = _dd.normalize_external_url(external_url)
            except Exception as e:
                self._send_json(400, {"success": False,
                                      "error": "外网 URL 校验失败：%s" % e})
                return True
            if not ok:
                self._send_json(400, {"success": False, "error": err,
                                      "field": "externalUrl"})
                return True
            external_url = norm_url
        # 🔴 v1.2.3：发布形态已统一为直连（direct）。
        #    保留 mode 入参只为兼容旧前端/旧调用 —— 任何取值都会被归一到 direct。
        mode = str((body or {}).get("mode") or "").strip() or None
        try:
            result = _dd.publish_to_desktop(container, title=title, port=port,
                                            mode=mode, external_url=external_url)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        code = 200 if result.get("success") else 400
        # 🔴 v1.2.30：发布后清缓存 —— 容器状态与「已发布」标记都可能变了
        _docker_apps_cache_clear()
        self._send_json(code, result)
        return True
    def _handle_docker_desktop_list(self):
        """已发布的 Docker 桌面入口列表（供前端标注「已在桌面」）。"""
        items = _dd_list_published()
        self._send_json(200, {"success": True, "items": items})
        return True

    def _handle_docker_unpublish(self):
        """把已发布的桌面入口撤下（POST）：{"pkgName": "fnhub-dk-openlist"}。

        只撤「桌面入口」，**不动**同名 Docker 容器与其数据。
        """
        try:
            body = self._read_json_body()
        except Exception as e:
            self._send_json(400, {"success": False, "error": "请求体解析失败：%s" % e})
            return True
        pkg = str((body or {}).get("pkgName") or "").strip()
        if not pkg:
            self._send_json(400, {"success": False, "error": "缺少 pkgName 参数"})
            return True
        if _dd is None:
            self._send_json(503, {"success": False,
                                  "error": "Docker 桌面发布能力不可用：%s"
                                          % (_DD_IMPORT_ERROR or "未知原因")})
            return True
        try:
            ok, msg = _dd.uninstall_app(pkg, clean_db=True)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        self._send_json(200 if ok else 400,
                        {"success": bool(ok),
                         "message": ("已撤下桌面入口：%s"
                                     "（同名 Docker 容器与数据未受影响）" % pkg)
                                    if ok else (msg or "撤下失败"),
                         "detail": msg})
        # 🔴 v1.2.30：撤下后清缓存（「已发布」标记会变）
        _docker_apps_cache_clear()
        return True

    # ---------------- 系统清理 ----------------
    # ⚠️ 清理模块的所有风险判定都在**服务端**完成：
    #    default_checked 由后端按 risk 置位 ⇒ 绕过 UI 直接调 API
    #    也拿不到「默认勾选高风险项」的权力。
    def _cleanup_unavailable(self):
        self._send_json(503, {
            "success": False,
            "error": "系统清理能力不可用：%s"
                     % (_CLEANUP_IMPORT_ERROR or "未知原因")})
        return True

    def _handle_cleanup_scan(self):
        """扫描垃圾（GET，只读）。

        可选 query：?kinds=kind1,kind2 —— 只扫指定类别。
        ★ 本接口**只读**，不碰任何写操作。
        """
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        q = urllib.parse.parse_qs(self.path.split("?", 1)[1]
                                  if "?" in self.path else "")
        kinds = None
        raw = (q.get("kinds", [""])[0] or "").strip()
        if raw:
            kinds = [k.strip() for k in raw.split(",") if k.strip()]
        try:
            res = _CLEANUP.api_scan(kinds)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        self._send_json(200, res)
        return True

    def _handle_cleanup_execute(self):
        """执行清理（POST，写）。

        body: {"items": [{"kind": "...", "path": "...", "arg": "..."}, ...],
               "no_history": true}
        ⚠️ 每项在删除前会再校验一次保护名单 + 路径形态（后端强制）。
        ★ v1.2.35：body 带 `no_history: true` 时本批**不写历史**
          （前端分批执行用；汇总后由 /api/cleanup/history_add 写一条）。
        """
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        try:
            body = self._read_json_body()
        except Exception as e:
            self._send_json(400, {"success": False, "error": "请求体解析失败：%s" % e})
            return True
        items = (body or {}).get("items")
        if not isinstance(items, list):
            self._send_json(400, {"success": False, "error": "缺少 items 参数"})
            return True
        no_history = bool((body or {}).get("no_history"))
        try:
            res = _CLEANUP.api_execute(items, no_history=no_history)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        self._send_json(200, res)
        return True

    def _handle_cleanup_execute_batch(self):
        """★ v1.2.35：批量清理执行（POST）。

        body: {"items": [{"kind": "...", "path": "...", "arg": "..."}, ...]}
        ⚠️ 每项在删除前会再校验一次保护名单 + 路径形态（后端强制）。
        ★ 与 /api/cleanup/execute 的区别：**服务端切批**执行，
          前端一次请求即可清理上千项，历史合并为一条记录。
        """
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        try:
            body = self._read_json_body()
        except Exception as e:
            self._send_json(400, {"success": False, "error": "请求体解析失败：%s" % e})
            return True
        items = (body or {}).get("items")
        if not isinstance(items, list):
            self._send_json(400, {"success": False, "error": "缺少 items 参数"})
            return True
        try:
            res = _CLEANUP.api_execute_batch(items)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        self._send_json(200, res)
        return True

    def _handle_cleanup_kinds(self):
        """类别元信息（GET）。

        🔴🔴🔴 v1.2.39：**必须**在成功路径返回 True（详见下方注释）。
        """
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        try:
            self._send_json(200, _CLEANUP.api_kinds())
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        # 🔴🔴🔴 v1.2.39：**根因修复** —— 这里原来**漏了 return True**。
        #
        # 实机事故（2026-12-12，老板报障）：fnhub 后端以 **每秒 460~660 次**
        # 的速率疯狂 fork bash CGI 子进程，4 核 J3455 被 fork/exec 打满
        # （load 20），进程列表里每个都「看起来不忙」；被处理的请求
        # **全是 GET /api/cleanup/kinds**。
        #
        # ★ 故障链条（逐环实测坐实，探针见 verify/probe_api_route_normalize.py）：
        #   ① `_handle_cleanup_kinds` 成功路径发完 JSON 后**隐式返回 None**
        #      （return True 只写在 except 分支里）
        #   ② `do_GET` 的分派**靠返回值**决定要不要往下走：
        #          if self._maybe_api_local(): return
        #          if self._serve_static():   return
        #          self._run_cgi()          ← 落进来 ⇒ fork bash
        #      None 是 falsy ⇒ 请求**漏进 CGI 兜底** ⇒ fork 一个 bash
        #   ③ bash CGI 内部（第 2580 行）会 **curl 127.0.0.1:9910/api/cleanup/kinds**
        #      ⇒ 又回到 ①② ⇒ **又 fork 一个 bash** ⇒ **自递归 fork 链**
        #      ⇒ 每个 HTTP 请求 fork 出**一串** bash，而不是 1 个
        #   ⇒ 叠成 460~660 次/秒 的进程风暴 + /tmp/fnhub_cleanup.<pid> 堆积
        #
        # ⚠️ 注意：这个问题**与路径前缀无关** —— 裸路径 /api/cleanup/kinds
        #    同样会漏。老板报的「治本：剥掉网关/CGI 前缀再比对」只能治**另一半**，
        #    真正让 CPU 打满的是这个漏 return。
        return True

    def _handle_cleanup_history_add(self):
        """★ v1.2.35：追加一条合并后的清理历史（POST，写）。

        body: {done, failed, freed, items:[...], batches, batch_total}
        ★ 前端分批执行完成后调用 ⇒ 历史里只留**一条**总记录
          （老板拍板：批量清理不刷屏）。
        """
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        try:
            body = self._read_json_body()
        except Exception as e:
            self._send_json(400, {"success": False, "error": "请求体解析失败：%s" % e})
            return True
        try:
            res = _CLEANUP.api_history_add(body or {})
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        self._send_json(200, res)
        return True

    def _handle_cleanup_scope_get(self):
        """读取扫描范围配置（GET）。"""
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        try:
            self._send_json(200, _CLEANUP.api_scope_get())
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    def _handle_cleanup_scope_save(self):
        """保存扫描范围配置（POST）。"""
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        try:
            body = self._read_json_body()
        except Exception as e:
            self._send_json(400, {"success": False, "error": "请求体解析失败：%s" % e})
            return True
        try:
            res = _CLEANUP.api_scope_save((body or {}).get("scope")
                                          if isinstance(body, dict) else {})
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        self._send_json(200, res)
        return True

    def _handle_cleanup_history(self):
        """清理历史（GET）。"""
        if _CLEANUP is None:
            return self._cleanup_unavailable()
        try:
            self._send_json(200, _CLEANUP.api_history())
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    # ================= Fn在线影视插件（fnm-lite） =================
    def _fnm_unavailable(self):
        self._send_json(503, {
            "success": False,
            "error": "Fn在线影视插件模块不可用：%s" % (_FNM_IMPORT_ERROR or "未知原因"),
        })
        return True

    def _handle_fnm_status(self):
        """插件状态总览（GET）：已装版本 / 最新版本 / 能否更新 / 依赖是否就绪。"""
        if _FNM is None:
            return self._fnm_unavailable()
        try:
            self._send_json(200, _FNM.api_status())
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    def _handle_fnm_install(self):
        """一键安装（POST）：后台线程下载 → 校验 → appcenter-cli 安装。"""
        if _FNM is None:
            return self._fnm_unavailable()
        try:
            self._send_json(200, _FNM.api_install())
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    def _handle_fnm_upgrade(self):
        """一键升级（POST）：后台线程下载 → 校验 → 卸载旧版 → 装新版。"""
        if _FNM is None:
            return self._fnm_unavailable()
        try:
            self._send_json(200, _FNM.api_upgrade())
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    def _handle_docker_refresh(self):
        """刷新桌面上**落后的**桌面入口（POST）：{"pkgName": "可选"}。

        🔴 v1.2.0 产品化新增：
           壳应用 fpk 内部会打进一份**版本标记** ui/shell_version。
           主应用升级后版本号变，但已安装的壳还是**旧的那份**
           ⇒ 客户机上「OpenList 点开白屏 / 样式丢失」会复现，而客户完全不知情。

           🔴 v1.2.3：判据从「gw_proxy.py 哈希」换成「ui/shell_version 标记」
              （网关形态已删除，壳里不再有 gw_proxy.py）。
              旧的同源网关壳恒判「需刷新」⇒ 会被重发成直连形态。

           本接口 = 手动版的「升级后自动重发」，供用户自助，
           也是升级时自动重发失败后的兜底入口。

           请求体 pkgName 为空 ⇒ 刷新全部落后的壳。
           dry_run=true ⇒ 只报告将要做什么，不实际改动。
        """
        if _dd is None:
            self._send_json(503, {"success": False,
                                  "error": "Docker 桌面发布能力不可用：%s"
                                          % (_DD_IMPORT_ERROR or "未知原因")})
            return True
        try:
            body = self._read_json_body()
        except Exception:
            body = {}
        pkg = str((body or {}).get("pkgName") or "").strip()
        dry = bool((body or {}).get("dryRun"))
        try:
            res = _dd.refresh_published_shells(dry_run=dry,
                                               only=[pkg] if pkg else None)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        updated = res.get("updated") or []
        failed = res.get("failed") or []
        skipped = res.get("skipped") or []
        # ★ v1.2.64：新增 marked —— 壳内容与安装包一致，只改了版本标记（免重装）。
        #   对用户来说等价于「已是最新」，但要说清楚，别让人以为什么都没做。
        marked = res.get("marked") or []
        if failed:
            msg = "部分桌面入口刷新失败：%s" % "、".join(failed)
        elif updated:
            msg = "已刷新 %d 个桌面入口：%s" % (len(updated), "、".join(updated))
        elif marked:
            msg = ("%d 个桌面入口内容无变化，已只更新版本标记（免重装）：%s"
                   % (len(marked), "、".join(marked)))
        elif skipped:
            msg = "所有桌面入口已是最新，无需刷新"
        else:
            msg = "没有需要刷新的桌面入口"
        self._send_json(200 if not failed else 400,
                        {"success": not failed,
                         "message": msg,
                         "updated": updated,
                         "marked": marked,
                         "skipped": skipped,
                         "failed": failed,
                         "items": res.get("items") or [],
                         "dryRun": dry})
        # 🔴 v1.2.30：更新入口后清缓存（「已发布」标记会变）
        _docker_apps_cache_clear()
        return True

    def _handle_monitor(self):
        """系统监控数据：直接返回后台采集线程的缓存快照。

        ⚠️ 绝不在这里现场采集 —— CPU 使用率与 RAPL 功耗都需要差分，
        单次 HTTP 请求里根本算不出来；且现场采集会阻塞页面。
        """
        if _MONITOR is None:
            self._send_json(503, {
                "success": False,
                "available": False,
                "error": "监控采集模块不可用：%s" % (_MONITOR_IMPORT_ERROR or "未知原因"),
            })
            return True
        snap = _MONITOR.snapshot()
        if not snap:
            # 采集线程刚起来、还没跑完第一轮：给前端一个明确的「预热中」
            self._send_json(200, {
                "success": True, "available": False,
                "warming": True,
                "message": "监控数据采集中，请稍候…",
            })
            return True
        snap["success"] = True
        snap["available"] = True
        self._send_json(200, snap)
        return True

    def _handle_monitor_history(self):
        """处理器历史序列：GET /api/monitor/history?metric=cpu&range=1h

        也支持多指标一次取回：?metrics=cpu,load1&range=1h
        （抽屉里两张图要同时画，一次往返比两次快）。

        返回格式对齐 fnmonitor 的 /api/history：
          单指标 → {"metric": "cpu", "range": "1h", "points": [[ts, v], ...]}
          多指标 → {"range": "1h", "series": {"cpu": [[ts,v],...], "load1": [...]}}

        ⚠️ 实时兜底：历史为空或最新点过旧时，附加当前实时值 ——
        后台每 60 秒才写一条，页面刚打开时常常一条历史都还没有，
        没有兜底的话趋势图会一直空着。
        """
        if _MONITOR is None or _mc is None:
            self._send_json(503, {"success": False, "error": "监控模块不可用"})
            return True

        q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        range_ = (q.get("range", ["1h"])[0] or "1h").strip()
        if range_ not in _RANGE_SECONDS:
            range_ = "1h"

        metric = (q.get("metric", [""])[0] or "").strip()
        metrics_raw = (q.get("metrics", [""])[0] or "").strip()
        names = []
        if metrics_raw:
            names = [m.strip() for m in metrics_raw.split(",") if m.strip()]
        elif metric:
            names = [metric]
        if not names:
            self._send_json(400, {"success": False,
                                   "error": "缺少 metric 或 metrics 参数"})
            return True
        # 只放行已知指标，避免把 history 表当成任意查询入口
        allowed = ("cpu", "load1", "mem", "temp", "temp_mb", "power")
        names = [n for n in names if n in allowed]
        if not names:
            self._send_json(400, {"success": False, "error": "不支持的指标名"})
            return True

        try:
            import history_collect
        except Exception:
            history_collect = None

        snap = _MONITOR.snapshot()
        series = {}
        for name in names:
            pts = []
            if history_collect is not None:
                try:
                    pts = history_collect.query_history(name, range_)
                except Exception:
                    pts = []
            pts = self._append_live(pts, name, snap)
            series[name] = pts

        if len(names) == 1 and metric:
            self._send_json(200, {"success": True, "metric": names[0],
                                  "range": range_, "points": series[names[0]]})
        else:
            self._send_json(200, {"success": True, "range": range_, "series": series})
        return True

    def _append_live(self, pts, metric, snap):
        """历史为空或最新点过旧时，附加当前实时值（对齐 fnmonitor 的兜底）。"""
        try:
            live = self._live_value(metric, snap)
            if live is None:
                return pts
            now = time.time()
            latest = pts[-1][0] if pts else 0
            if now - latest > 60:
                return list(pts) + [[now, round(float(live), 2)]]
        except Exception:
            pass
        return pts

    def _live_value(self, metric, snap):
        """从最新实时快照取指定指标的当前值。"""
        try:
            if not snap:
                return None
            if metric == "cpu":
                return (snap.get("cpu") or {}).get("percent")
            if metric == "load1":
                load = (snap.get("cpu") or {}).get("loadavg") or []
                return load[0] if load else None
            if metric == "mem":
                return (snap.get("mem") or {}).get("percent")
            if metric == "temp":
                return (snap.get("temp") or {}).get("cpuTemp")
            if metric == "temp_mb":
                return (snap.get("temp") or {}).get("mbTemp")
            if metric == "power":
                pw = snap.get("power") or {}
                return pw.get("total") if pw.get("ok") else None
        except Exception:
            pass
        return None

    def _handle_power_stats(self):
        """用电量与电费统计：GET /api/power/stats

        以历史库里的 power 指标（整机瓦数）梯形积分成 kWh，
        口径与 fnmonitor 的能耗统计一致。

        ⚠️ v1.1.57：电费不再只有一个标量单价。
           启用了阶梯+分时电价（power_tariff）后，本月电费按
           「谷段/平段拆分 + 阶梯判定」计算，与国网账单口径一致。
        """
        try:
            import history_collect
        except Exception:
            history_collect = None

        snap = _MONITOR.snapshot() if _MONITOR is not None else None
        uptime = (snap or {}).get("uptimeSeconds")

        # ⚠️ v1.1.57 修正：这里的 rate 参数**取不到**真实电价。
        #   monitor_collect 的 estimation_params 只有
        #   tdp_w / disk_typical_w / nic_fixed_w / base_w 四个字段，
        #   **不含电价** → params.get("rate_yuan_per_kwh") 恒为 None
        #   → 整段逻辑恒回落硬编码 0.6（v1.1.56 及之前都是死代码）。
        #   ⚠️ v1.1.63：电价统一由 power_tariff 模块负责 ——
        #   单一可配置单价（默认 0.5224 = 成都最低档），不分阶梯/时段/地区。
        try:
            import power_tariff as pt
            tcfg = pt.load_config()
        except Exception:
            tcfg = None
        rate = 0.6
        if tcfg:
            try:
                rate = float(tcfg.get("rate"))
            except Exception:
                rate = 0.6

        if history_collect is None:
            self._send_json(200, {
                "success": False,
                "error": "历史库模块不可用",
            })
            return True

        try:
            stats = history_collect.energy_stats(rate, uptime)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True

        stats["success"] = True
        self._send_json(200, stats)
        return True

    def _handle_tariff_get(self):
        """读取电价配置与内置地区表：GET /api/power/tariff"""
        try:
            import power_tariff as pt
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        try:
            data = pt.describe()
            data["success"] = True
            self._send_json(200, data)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    def _handle_tariff_save(self):
        """保存电价配置：POST /api/power/tariff

        ⚠️ v1.1.63：body = {"rate": 0.5224}
           （v1.1.62 及之前是 region / enabled / valley_start / valley_end /
             rate_override / proj_rate / voltage / overrides —— 全部废弃）
        """
        try:
            import power_tariff as pt
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True

        body = self._read_json_body()
        if not isinstance(body, dict):
            self._send_json(400, {"success": False, "error": "请求体格式错误"})
            return True

        ok, msg = pt.save_config(body)
        if not ok:
            self._send_json(400, {"success": False, "error": msg})
            return True
        data = pt.describe()
        data["success"] = True
        data["message"] = msg
        self._send_json(200, data)
        return True

    def _handle_thresholds_get(self):
        """读取系统监控阈值门限配置：GET /api/monitor/thresholds

        ⚠️ v1.1.79：阈值门限从各文件的硬编码常量收拢到 monitor_thresholds.py，
           这是唯一权威来源。本接口返回完整的门限清单（含默认值、区间、说明），
           供前端配置抽屉渲染表单。
        """
        try:
            import monitor_thresholds as mt
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        try:
            data = mt.describe()
            data["success"] = True
            self._send_json(200, data)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    def _handle_thresholds_save(self):
        """保存系统监控阈值门限配置：POST /api/monitor/thresholds

        body = {"cpuWarn": 80, "cpuCrit": 90, ...}（只提交要改的键即可）
        ⚠️ v1.1.79：body 里也可以带 {"__reset": true} 表示恢复默认。
        """
        try:
            import monitor_thresholds as mt
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True

        body = self._read_json_body()
        if not isinstance(body, dict):
            self._send_json(400, {"success": False, "error": "请求体格式错误"})
            return True

        if body.get("__reset"):
            ok, msg = mt.reset_config()
        else:
            ok, msg = mt.save_config(body)
        if not ok:
            self._send_json(400, {"success": False, "error": msg})
            return True
        data = mt.describe()
        data["success"] = True
        data["message"] = msg
        self._send_json(200, data)
        return True

    # ---------------- 告警通知（v1.1.84） ----------------

    def _handle_alerts_get(self):
        """读取告警通知配置：GET /api/monitor/alerts

        ⚠️ v1.1.84：老板需求「对于超阈值的生成告警消息，
           提供通过飞牛的通知消息Webhook进行推送的能力，
           同时提供通知消息的选择配置。」
           本接口返回「可选项清单 + 当前配置」，
           前端据此渲染配置表单（新增选项不必改前端）。
        """
        try:
            import monitor_alerts as ma
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        try:
            data = ma.describe()
            data["success"] = True
            self._send_json(200, data)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
        return True

    def _handle_alerts_save(self):
        """保存告警通知配置：POST /api/monitor/alerts

        body = {
          "enabled": true,
          "webhook_url": "https://...",
          "webhook_secret": "",
          "channels": ["webhook"],
          "levels": ["warn", "crit"],
          "metrics": {"cpu": true, "mem": true, ...},
          "cooldown": 300
        }
        ⚠️ 只提交要改的键即可（未提交的键保持原值）。
        """
        try:
            import monitor_alerts as ma
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True

        body = self._read_json_body()
        if not isinstance(body, dict):
            self._send_json(400, {"success": False, "error": "请求体格式错误"})
            return True

        if body.get("__reset"):
            ok, msg = ma.reset_config()
        else:
            ok, msg = ma.save_config(body)
        if not ok:
            self._send_json(400, {"success": False, "error": msg})
            return True
        data = ma.describe()
        data["success"] = True
        data["message"] = msg
        self._send_json(200, data)
        return True

    def _handle_alerts_test(self):
        """测试推送：POST /api/monitor/alerts/test

        发一条**测试消息**（不含真实告警），用于验证 Webhook 地址是否可用。
        ⚠️ 必须在配置里勾选「Webhook 通道」且填了地址才发得出去。
        """
        try:
            import monitor_alerts as ma
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True

        cfg = ma.load_config()
        if not cfg.get("webhook_url"):
            self._send_json(400, {"success": False,
                                  "error": "请先配置 Webhook 地址"})
            return True

        payload = ma.build_message([{
            "metric": "test",
            "label": "测试消息",
            "level": "warn",
            "value": None,
            "unit": "",
            "threshold": None,
            "text": "这是一条 FnHub 测试消息 —— 收到即说明 Webhook 通道配置正确。",
        }])
        results = []
        ok_any = False
        for ch in (cfg.get("channels") or ["webhook"]):
            if ch == "webhook":
                ok, msg = ma.send_webhook(cfg.get("webhook_url") or "", payload,
                                          cfg.get("webhook_secret") or "")
            elif ch == "fnos":
                ok, msg = ma.send_fnos(payload)
            else:
                ok, msg = False, "未知通道：%s" % ch
            results.append({"channel": ch, "ok": ok, "message": msg})
            if ok:
                ok_any = True
        self._send_json(200 if ok_any else 400, {
            "success": ok_any,
            "error": "" if ok_any else "；".join(
                "%s: %s" % (r["channel"], r["message"]) for r in results
                if not r["ok"]),
            "results": results,
        })
        return True

    def _handle_alerts_status(self):
        """告警推送状态：GET /api/monitor/alerts/status

        返回最近一次判定的告警数、推送结果、通道状态。
        ⚠️ 这让用户能确认「告警到底推没推出去」——
           推送是**看不见**的操作，没有状态回显会让人完全无从确认。
        """
        try:
            import monitor_alerts as ma
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        if _MONITOR is None or _mc is None:
            self._send_json(503, {"success": False, "error": "监控模块不可用"})
            return True
        try:
            # ⚠️ `_mc` 是**模块** monitor_collect，`_MONITOR` 才是 MonitorCollector 实例。
            #    `alert_status` 是实例方法 ⇒ 必须调 `_MONITOR`，写成 `_mc.alert_status()`
            #    会报 "module 'monitor_collect' has no attribute 'alert_status'"。
            st = _MONITOR.alert_status()
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e)})
            return True
        try:
            import fnos_notify
            st["fnos"] = fnos_notify.status()
        except Exception:
            st["fnos"] = {"available": False, "detail": "fnOS 通知模块不可用"}
        cfg = ma.load_config()
        st["enabled"] = bool(cfg.get("enabled"))
        st["channels"] = cfg.get("channels") or []
        self._send_json(200, st)
        return True

    def _handle_power_daily(self):
        """每日用电量聚合：GET /api/power/daily?days=30

        数据来源 = daily_summary 归档表 + 水位线后的实时尾段
        （对齐 fnmonitor 的 daily_rows），积分口径 = 瞬时功率 × 采样间隔。

        ⚠️ v1.1.53：不再补齐「空天为 0」——对齐 fnmonitor，
           无数据的天返回 kwh=null + has_data=false，前端不画柱。
        """
        try:
            import history_collect
        except Exception:
            history_collect = None

        if history_collect is None:
            self._send_json(200, {
                "success": False,
                "error": "历史库模块不可用",
                "days": [],
            })
            return True

        try:
            days = 30
            parts = urllib.parse.urlparse(self.path).query.split("&")
            for kv in parts:
                if kv.startswith("days="):
                    try:
                        days = max(1, min(400, int(kv[5:])))
                    except Exception:
                        pass
        except Exception:
            days = 30

        # ⚠️ v1.1.63：统一用配置里的**单一单价**折算各天电费，
        #   与本月总账口径完全一致（v1.1.57 那套「阶梯下的综合均价」
        #   已随阶梯模型一起废弃）。
        eff_rate = None
        try:
            import power_tariff as pt
            tcfg = pt.load_config()
            eff_rate = float(tcfg.get("rate"))
        except Exception:
            eff_rate = None

        try:
            result = history_collect.daily_energy(0.6, days, eff_rate=eff_rate)
        except Exception as e:
            self._send_json(500, {"success": False, "error": str(e), "days": []})
            return True

        result["success"] = True
        self._send_json(200, result)
        return True

    def _handle_update_start(self):
        body = self._read_body()
        payload = {}
        try:
            if body:
                payload = json.loads(body.decode("utf-8", "replace"))
        except Exception:
            payload = {}
        url = (payload.get("downloadUrl") or "").strip()
        version = (payload.get("version") or "").strip()
        sha256 = (payload.get("sha256") or "").strip()
        if not url or not version:
            self._send_json(400, {"success": False, "error": "缺少 downloadUrl 或 version"})
            return True
        # 🔴🔴🔴 v1.2.52 第三道防线：下载 URL **必须是文件直链**，不能是 API 端点。
        #   ★ 实机事故（2026-12-13 22:52）：前端传来的 downloadUrl 是
        #     https://api.github.com/repos/xandy0209/FnHub/releases/480461597
        #     （GitHub Release API 的**顶层 url** 字段 = API 端点自己）
        #     ⇒ 下载它得到 **6435 字节的 JSON**（Release 响应体）
        #     ⇒ 校验失败 ⇒ 自动更新中止 ⇒ 老板看到的现象是
        #       「下载完了就如图这样了」（横幅反复出现、永远不装上）。
        #   ⇒ 后端也必须独立校验：**不信任前端传进来的 URL**。
        #     （前端已修，但后端是最后一道闸门，两边都要拦。）
        if ("api.github.com" in url
                or ("/releases/" in url
                    and url.rstrip("/").split("/")[-1].isdigit())):
            log("拒绝 API 端点当下载地址（v1.2.52 安全网）: %s" % url)
            self._send_json(400, {"success": False,
                                  "error": "下载地址无效（指向 API 接口而非安装包），请重新检查更新"})
            return True
        with _UPDATE_LOCK:
            if UPDATE_STATE["phase"] not in ("idle", "done", "error"):
                self._send_json(409, {"success": False, "error": "已有更新任务进行中"})
                return True
            UPDATE_STATE["phase"] = "queued"
            UPDATE_STATE["message"] = "已接收更新请求"
            UPDATE_STATE["version"] = version
        threading.Thread(target=_update_worker, args=(url, version, sha256),
                         daemon=True).start()
        self._send_json(200, {"success": True, "phase": "queued"})
        return True

    def _redirect_bare_prefix(self):
        """把不带尾斜杠的 /app/fnhub 跳到 /app/fnhub/。

        ⚠️ 这一跳是必需的：页面用**相对路径**引资源（static/css/app.css）。
        浏览器把「/app/fnhub」当作文件，相对路径会解析成 /app/static/...；
        只有以斜杠结尾才会解析成 /app/fnhub/static/...。
        少了这一跳，手输短地址会打开一个没有任何样式的空壳页。
        """
        if (self.path or "") == GATEWAY_PREFIX:
            self.send_response(302)
            self.send_header("Location", GATEWAY_PREFIX + "/")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return True
        return False

    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8", "replace")
        # ★★ v1.2.39：标记「响应已发出」。
        #   这是**本质化护栏**的关键状态：只要响应已经写给客户端，
        #   就**绝不允许**再走 CGI 分支（那会 fork bash 并二次写响应）。
        #   ⇒ 即使将来又有人漏了 `return True`，
        #     后果也只是「这次响应被跳过」，而不是「CPU 被 fork 打满」。
        self._response_sent = True
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return b""
        if n > MAX_BODY:
            n = MAX_BODY
        buf = io.BytesIO()
        remaining = n
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            buf.write(chunk)
            remaining -= len(chunk)
        return buf.getvalue()

    def _read_json_body(self):
        """读请求体并解析成 JSON 对象；解析失败返回 None。"""
        raw = self._read_body()
        if not raw:
            return None
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return None
        return obj

    # ---------------- 静态文件 ----------------
    def _serve_static(self):
        """返回 True 表示已处理。"""
        path = self.path
        # 根路径 → index.html
        if path in ("/", ""):
            path = "/index.html"
        # 去掉查询串
        path = path.split("?", 1)[0]

        # QLink2Desktop 抓图标时固定请求 /favicon.ico，
        # 而本页面的图标是 images/icon_64.png —— 这里做个映射。
        if path == "/favicon.ico":
            path = "/images/icon_64.png"

        # /api/... 一律走 CGI
        if path.startswith("/api/") or path.startswith(CGI_PREFIX):
            return False

        # 兼容前端可能用的 /static/... 以及裸路径
        full = safe_join(STATIC_ROOT, path)
        if not full or not os.path.isfile(full):
            return False

        ctype = guess_type(full)
        try:
            with open(full, "rb") as f:
                data = f.read()
        except Exception as e:
            self._send(500, "read failed: %s" % e)
            return True

        self._send(200, data, ctype)
        return True

    # ---------------- CGI ----------------
    @staticmethod
    def _base_cgi_env():
        """CGI 进程的基础环境变量（宿主环境透传白名单）。

        ⚠️ 这里必须从 os.environ 透传，不能凭空造一个 env：
          1. index.cgi 靠 TRIM_DATA_SHARE_PATHS / shares 软链定位数据目录。
             环境被清空后它只能退化到 /vol1 —— 系统盘不是 vol1 的设备上
             独立 HTTP 服务(9910)会「桌面内嵌能用、反代入口全空」。
          2. CGI 内部要调用 python3 / cat / chmod / cp，没有 PATH 会找不到命令。
          3. LANG/TZ 影响中文输出与时间戳。
        """
        env = {}
        for k, v in os.environ.items():
            if k.startswith("TRIM_") or k.startswith("FNHUB_"):
                env[k] = v
        for k in ("PATH", "LANG", "LC_ALL", "LANGUAGE", "HOME", "TZ", "TMPDIR"):
            if k in os.environ:
                env[k] = os.environ[k]
        env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        return env

    def _run_cgi(self):
        # ★★★ v1.2.39：**结构性护栏** —— 响应已发出就**绝不**再 fork bash。
        #   实机事故：`/api/cleanup/kinds` 的 handler 漏了 `return True`
        #   ⇒ 请求漏进 CGI 兜底 ⇒ fork bash ⇒ bash 内部又 curl 回 9910
        #   ⇒ 又漏 ⇒ **自递归 fork 链** ⇒ 460~660 次/秒 打满 4 核 CPU。
        #   ⇒ 这里「响应已发出」就是硬闸门：漏 return 的后果从
        #     「CPU 被 fork 打满」降级为「本次不再 fork」。
        if getattr(self, "_response_sent", False):
            log("[v1.2.39] ⚠️ 响应已发出但仍走到 CGI 兜底（疑似 handler 漏 return）：%s"
                % (self.path or ""))
            return
        # ★ v1.2.39：**熔断闸门** —— 短时间内 CGI 兜底请求异常密集 ⇒ 不再 fork bash。
        #   实机事故：460~660 次/秒的 fork 风暴把 4 核打满（load 20）。
        #   ⇒ 这里宁可返回 503，也不能让 CPU 再被打满（详见 CGI_RATE_LIMIT 注释）。
        _now = time.time()
        _path = (self.path or "/").split("?", 1)[0]
        if _cgi_circuit_open(_path, _now) or not _cgi_rate_allow(_path, _now):
            self._send_json(503, {
                "success": False,
                "error": "CGI 请求过于频繁，服务已熔断保护（请稍后重试）",
            })
            return
        body = self._read_body()
        uri = self.path
        env = self._base_cgi_env()
        env.update({
            "GATEWAY_INTERFACE": "CGI/1.1",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "SERVER_SOFTWARE": self.server_version,
            "SERVER_NAME": self.headers.get("Host", "localhost"),
            "SERVER_PORT": str(PORT),
            "REQUEST_METHOD": self.command,
            "REQUEST_URI": uri,
            "SCRIPT_NAME": CGI_PREFIX,
            "SCRIPT_FILENAME": CGI_SCRIPT,
            "PATH_INFO": "",
            "QUERY_STRING": urllib.parse.urlsplit(uri).query,
            "DOCUMENT_ROOT": STATIC_ROOT,
            "REMOTE_ADDR": self.client_address[0],
            "REMOTE_USER": os.environ.get("TRIM_USERNAME", "admin"),
            "HTTPS": "on",
            "HTTP_HOST": self.headers.get("Host", "localhost"),
            "CONTENT_LENGTH": str(len(body)),
        })
        ct = self.headers.get("Content-Type")
        if ct:
            env["CONTENT_TYPE"] = ct
        for k, v in self.headers.items():
            if k.lower() in ("cookie", "user-agent", "accept", "accept-language",
                             "referer", "origin", "x-requested-with",
                             "x-access-code", "x-device-id", "x-access-source"):
                env["HTTP_" + k.upper().replace("-", "_")] = v

        try:
            proc = subprocess.run(
                ["/bin/bash", CGI_SCRIPT],
                input=body,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            self._send(504, "CGI timeout")
            return
        except Exception as e:
            self._send(500, "CGI failed: %s" % e)
            return

        out = proc.stdout or b""
        err = proc.stderr or b""
        if err:
            log("CGI stderr: %s" % err.decode("utf-8", "replace")[:800])

        # CGI 自己输出完整 HTTP 头（Status: 200 OK\r\n...）还是裸 body？
        head, sep, rest = out.partition(b"\r\n\r\n")
        if not sep:
            head, sep, rest = out.partition(b"\n\n")
        status = 200
        headers = {}
        if sep:
            # 逐行解析所有头，不假设首行一定是 Status 或 HTTP/。
            # CGI 的头格式有三种，本次修复前只认第三种：
            #   1) "HTTP/1.1 200 OK"  -> 状态行在首行
            #   2) "Status: 200 OK"   -> 状态行在首行（CGI 规范写法）
            #   3) "Content-Type: ..." -> 首行就是普通头（index.cgi 的 / 分支就是这种）
            # 只解析第 3 种时会把首行当普通头丢掉，后面所有头也都解析不到，
            # 最终 Content-Type 丢失 -> 被降级成 text/plain。
            for line in head.split(b"\n"):
                line = line.decode("latin-1").strip()
                if not line or ":" not in line:
                    continue
                k, v = line.split(":", 1)
                k = k.strip()
                v = v.strip()
                if k.lower() == "status":
                    # "Status: 200 OK" -> 取状态码
                    try:
                        status = int(v.split()[0])
                    except Exception:
                        status = 200
                    continue
                if k.lower() == "content-type":
                    headers[k] = v
                    continue
                if k.lower() == "content-length":
                    continue
                headers[k] = v
        else:
            rest = out

        # CGI 已经给了 Content-Length 就别重复（由 _send 统一按字节数算）
        headers.pop("Content-Length", None)

        # Content-Type 必须尊重 CGI 自己给的值。
        # 历史 bug：这里无条件 pop 掉 Content-Type，再靠 body 首字符是不是 { 或 [ 猜类型
        #   -> HTML / CSS / JS 全被降级成 text/plain，配合 nosniff 头，
        #      浏览器直接拒绝解析（页面显示成纯文本源码，CSS/JS 完全不执行）。
        #   2026-11-12 修复。
        ctype = headers.pop("Content-Type", "").strip()
        if not ctype:
            # CGI 没给 Content-Type 才兜底猜：JSON -> json，其余 -> 纯文本
            ctype = "application/json; charset=utf-8"
            try:
                txt = rest[:1].decode("utf-8")
                if txt not in ("{", "["):
                    ctype = "text/plain; charset=utf-8"
            except Exception:
                ctype = "text/plain; charset=utf-8"

        # CGI 的 Status 行形如 "Status: 200 OK"，status 已单独解析，
        # headers 里残留的 Status 不能原样透传给浏览器。
        headers.pop("Status", None)

        self._send(status, rest, ctype, headers)

    # ---------------- 动词分发 ----------------
    # 每个动词入口先剥网关前缀（/app/fnhub），下游 _serve_static / _run_cgi 无感。
    # GET/HEAD 先做一次「裸前缀 → 带尾斜杠」的 302（见 _redirect_bare_prefix）。
    def do_GET(self):
        if self._redirect_bare_prefix():
            return
        self._strip_gateway_prefix()
        # ★ v1.2.39：请求来源溯源（默认关；开启后只记异常密集的路径）
        _trace_request(
            (self.path or "/").split("?", 1)[0],
            self.client_address[0] if self.client_address else "-",
            self.headers.get("User-Agent", "-"),
            self.headers.get("Referer", "-"),
        )
        if self._maybe_api_local():
            return
        if self._serve_static():
            return
        self._run_cgi()

    def do_HEAD(self):
        if self._redirect_bare_prefix():
            return
        self._strip_gateway_prefix()
        if self._serve_static():
            return
        self._run_cgi()

    def do_POST(self):
        self._strip_gateway_prefix()
        if self._maybe_api_local():
            return
        self._run_cgi()

    def do_PUT(self):
        self._strip_gateway_prefix()
        self._run_cgi()

    def do_DELETE(self):
        self._strip_gateway_prefix()
        self._run_cgi()

    def do_OPTIONS(self):
        self._strip_gateway_prefix()
        self._send(204, b"", "text/plain",
                   {"Allow": "GET,POST,PUT,DELETE,OPTIONS"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    address_family = socket.AF_INET


class UnixServer(socketserver.ThreadingUnixStreamServer):
    """同一套 Handler 再挂到一个 unix socket 上（供 fnOS 网关反代）。

    ⚠️ 不能直接继承 http.server.HTTPServer：它的 server_bind() 里硬编码了
       AF_INET，绑不上 unix socket。所以走 socketserver 的 UnixStreamServer。
    """

    daemon_threads = True

    def get_request(self):
        req, _ = super().get_request()
        # BaseHTTPRequestHandler 会读 client_address[0]（日志/地址串），补个占位
        return req, ("127.0.0.1", 0)


def main():
    if not os.path.isfile(CGI_SCRIPT):
        log("❌ CGI 不存在: %s" % CGI_SCRIPT)
        sys.exit(1)

    # ---- ★★ v1.2.53：旧包（fnstyle）数据迁移 ----
    #   改名 ⇒ data-share 的 share 名变了 ⇒ 老板的老配置留在旧目录，
    #   新应用读不到 ⇒ 表现为「装完配置全空」。
    #   ⚠️ 幂等（已迁移过直接跳过）、失败静默（不阻断启动）。
    #   ⚠️ install_callback 里已在播种**之前**跑过一次；这里是双保险，
    #      覆盖「服务被单独拉起」等不走安装回调的路径。
    try:
        sys.path.insert(0, UI_DIR)
        import fnhub_paths as _hp
        _moved = _hp.migrate_legacy_data(verbose=False)
        if _moved:
            log("  旧数据迁移 : %d 项已从 fnstyle 迁入（详见安装日志）" % len(_moved))
    except Exception as e:
        log("  ⚠️ 旧数据迁移跳过（不影响启动）: %s" % e)

    srv = Server((BIND, PORT), Handler)
    log("FnHub HTTP 服务已启动 http://%s:%d/" % (BIND, PORT))
    log("  静态根目录 : %s" % STATIC_ROOT)
    log("  CGI 脚本   : %s" % CGI_SCRIPT)

    # ---- 系统监控采集线程 ----
    # 后台每 3 秒刷新一次缓存，/api/monitor 只读缓存。
    # 采集失败不影响主服务（线程内已做异常兜底）。
    if _MONITOR is not None:
        try:
            _MONITOR.start()
            log("  系统监控   : 已启动（周期 %ds）" % _MONITOR.interval)
        except Exception as e:
            log("  ⚠️ 监控采集线程启动失败: %s" % e)
    else:
        log("  ⚠️ 系统监控 : 采集模块不可用（%s）" % (_MONITOR_IMPORT_ERROR or "未知原因"))

    # ---- 资料云备份（方案 B：进程内常驻，调度线程由模块自己拉起）----
    if _CLOUD_BACKUP is not None:
        try:
            _cb_svc = _CLOUD_BACKUP.init_service()
            if _cb_svc is not None:
                log("  资料云备份 : 已启动（数据目录 %s）" % _cb_svc.data_dir)
            else:
                log("  ⚠️ 资料云备份 : 初始化失败（%s）"
                    % (_CLOUD_BACKUP.service_error() or "未知原因"))
        except Exception as e:
            log("  ⚠️ 资料云备份 : 初始化异常 %s" % e)
    else:
        log("  ⚠️ 资料云备份 : 模块不可用（%s）"
            % (_CLOUD_BACKUP_IMPORT_ERROR or "未知原因"))

    # ---- 网关 socket（可选；默认关闭，见 SOCK_FILE 说明）----
    unix_srv = None
    if not SOCK_FILE:
        log("  网关 socket : 未启用（短地址由 fnhubshort 壳应用提供）")
    else:
        try:
            parent = os.path.dirname(SOCK_FILE) or "."
            if not os.path.isdir(parent):
                raise OSError("父目录不存在: %s" % parent)
            # 上次异常退出会留下 socket 文件，bind 会报 Address already in use
            if os.path.exists(SOCK_FILE):
                try:
                    os.unlink(SOCK_FILE)
                except OSError:
                    pass
            unix_srv = UnixServer(SOCK_FILE, Handler)
            try:
                # 网关 worker 不是 root，必须让所有人可连（Fndesk 的 sock 也是 777）
                os.chmod(SOCK_FILE, 0o777)
            except OSError:
                pass
            threading.Thread(target=unix_srv.serve_forever, daemon=True).start()
            log("  网关 socket : %s  (前缀 %s)" % (SOCK_FILE, GATEWAY_PREFIX))
        except OSError as e:
            # 起不来不影响 9910 直连与 CGI 长地址，只是用不上短地址
            unix_srv = None
            log("  ⚠️ 网关 socket 监听失败（短地址不可用，长地址照常）: %s" % e)

    # SIGTERM 默认直接终止进程，finally 不会跑 → socket 文件会留在磁盘上，
    # 网关就会连到一个死 socket（表现为桌面入口打不开）。
    # cmd/main stop 发的正是 SIGTERM，所以必须自己转成正常退出。
    def _graceful(signum, frame):
        log("收到信号 %d，准备退出" % signum)
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _graceful)
        except (ValueError, OSError):
            pass

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # 资料云备份先优雅收尾：中止运行中的 rclone（SIGINT，允许断点续传）并落盘状态。
        # ⚠️ 必须放在「服务已停止」日志之前，且异常不能阻断其余清理。
        if _CLOUD_BACKUP is not None:
            try:
                _CLOUD_BACKUP.shutdown()
            except Exception as e:
                log("  ⚠️ 资料云备份收尾异常: %s" % e)
        log("服务已停止")
        for s in (srv, unix_srv):
            if s is not None:
                try:
                    s.server_close()
                except Exception:
                    pass
        # 进程退出后 socket 文件必须删掉，否则网关会连到一个死 socket 上
        if unix_srv is not None:
            try:
                os.unlink(SOCK_FILE)
            except OSError:
                pass


if __name__ == "__main__":
    main()
