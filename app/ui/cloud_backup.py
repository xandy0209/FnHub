#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FnHub —— ☁ 资料云备份（v1.2.72 融合 FnCloudBackup 能力）

来源：FnCloudBackup v1.3.2 的 src/backend/pb_server.py（xandy0209/FnCloudBackup）。
方案 B「真融合」：不再作为独立 fpk / 独立 HTTP 服务跑，而是由 FnHub 的
fnhub_server.py 进程内加载（BackupManager 随主服务常驻，定时调度照常工作），
API 由 index.cgi / fnhub_server 的 /api/cloudbackup/* 路由接入。

职责（与原 FnCloudBackup 一致）：
  * 管理 rclone copy 子进程（--rc 暴露实时统计，SIGINT 优雅中止、可续传）
  * 本地目录扫描 + synced 清单 diff：算出待传 / 剩余文件数 / 剩余大小
  * 定时备份（每天 HH:MM，CST，可开关）、失败/成功企微通知
  * 采样上传速度趋势（sqlite），提供 API 给 FnHub 前端
  * 首次启动自动停掉旧的 rclone-photo-backup 容器并取消其开机自启

与原版的差异（融合时**故意**去掉的部分）：
  * ❌ 自带 HTTP 服务（Handler / ReusableThreadingHTTPServer / main）：改由
       fnhub_server 分派调用（见文件末尾 FnHub 适配层）
  * ❌ 软件自动更新整段（GitHub Release 检测 → 下载 → fnOS 应用中心 RPC 升级）：
       融合后 FnHub 有自己的更新机制；若保留会把 FnCloudBackup 重新装回来。
  * ❌ gw_proxy / panel.html / 独立数据目录硬编码：前端在 FnHub 的
       「☁ 资料云备份」标签页；数据目录走 default_data_dir()（见下）。

纯 Python3 标准库；以 root 运行在 fnOS 宿主上。
"""
import argparse
import base64
import copy
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

try:
    from app_version import app_version as _fnhub_app_version
    APP_VERSION = _fnhub_app_version()
except Exception:  # pragma: no cover
    APP_VERSION = "unset"
APP_NAME = "FnHub"
DEFAULT_PORT = 18765      # rclone --rc 统计端口 = DEFAULT_RC_PORT（仅本机回环，不再监听 HTTP）
DEFAULT_RC_PORT = 18766

# 环境自检：OpenList 是否安装/运行、是否配置了存储
OPENLIST_HTTP_PORT = int(os.environ.get("PB_OPENLIST_HTTP_PORT") or 5244)
ENV_CHECK_TTL = max(0.1, float(os.environ.get("PB_ENV_CHECK_SECS") or 10))
SCHEDULER_TICK = max(0.2, float(os.environ.get("PB_SCHEDULER_TICK_SECS") or 10))

DEFAULT_CONFIG = {
    # 默认不预置任何备份目录映射：首次使用必须在面板「配置」中自行添加并保存
    # source / remote 为旧版单目录字段，保留用于兼容；实际以 mappings 为准
    "source": "",
    "remote": "",
    "mappings": [],
    "rclone_conf": "rclone.conf",
    "schedule_enabled": True,
    "schedule_time": "03:00",
    "transfers": 3,
    "checkers": 8,
    "notify_webhook": "",
    "notify_success": False,
    "legacy_container": "rclone-photo-backup",
    "auto_update": True,
}

# rclone --log-level INFO 下每个文件传输完成的行：
#   2026/12/18 22:30:35 INFO  : dir/file.jpg: Copied (new)
COPY_RE = re.compile(
    r" INFO\s*:\s*(?P<path>.+?):\s*Copied \("
    r"(?:new|replaced existing|server-side copy|server-side move|partial)\)\s*$"
)
ERROR_MARK = " ERROR : "

SCHEMA = """
CREATE TABLE IF NOT EXISTS local_files(
    mapping_id TEXT NOT NULL DEFAULT 'default',
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY(mapping_id, path)
);
CREATE TABLE IF NOT EXISTS synced_files(
    mapping_id TEXT NOT NULL DEFAULT 'default',
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    PRIMARY KEY(mapping_id, path)
);
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger TEXT,
    started_at INTEGER,
    ended_at INTEGER,
    status TEXT,
    files_total INTEGER,
    bytes_total INTEGER,
    files_done INTEGER,
    bytes_done INTEGER,
    exit_code INTEGER,
    error TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS samples(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    run_id INTEGER,
    speed REAL,
    bytes REAL,
    rem_bytes INTEGER,
    rem_files INTEGER
);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
CREATE TABLE IF NOT EXISTS meta(
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def now_ts():
    return int(time.time())


def cst_date(ts=None):
    ts = time.time() if ts is None else ts
    return time.strftime("%Y-%m-%d", time.gmtime(ts + 8 * 3600))


def cst_hhmm(ts=None):
    ts = time.time() if ts is None else ts
    return time.strftime("%H:%M", time.gmtime(ts + 8 * 3600))


def cst_hms(ts=None):
    ts = time.time() if ts is None else ts
    return time.strftime("%H:%M:%S", time.gmtime(ts + 8 * 3600))


def parse_version(v):
    """解析 semver（忽略前缀 v 与预发布后缀）→ (major, minor, patch) 或 None。"""
    m = re.match(r"^[vV]?\s*(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def mask_secret(s):
    s = s or ""
    if not s:
        return ""
    if len(s) <= 10:
        return "***"
    return s[:4] + "…" + s[-6:]


def scan_source(root):
    """扫描目录，返回 {相对路径(posix): size}。忽略符号链接/特殊文件。"""
    files = {}
    stack = [("", root)]
    while stack:
        rel_dir, abs_dir = stack.pop()
        try:
            with os.scandir(abs_dir) as it:
                for ent in it:
                    try:
                        if ent.is_dir(follow_symlinks=False):
                            sub = ent.name if not rel_dir else rel_dir + "/" + ent.name
                            stack.append((sub, ent.path))
                        elif ent.is_file(follow_symlinks=False):
                            st = ent.stat(follow_symlinks=False)
                            rel = ent.name if not rel_dir else rel_dir + "/" + ent.name
                            files[rel] = int(st.st_size)
                    except OSError:
                        continue
        except OSError:
            continue
    return files


# --------------------------------------------------------------------------
# SQLite 封装（每次操作独立连接 + 进程内锁）
# --------------------------------------------------------------------------
class DB:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        c = self._open()
        try:
            c.executescript(SCHEMA)
            self._migrate(c)
            c.commit()
        finally:
            c.close()

    def _migrate(self, c):
        """旧库升级：local_files/synced_files 增加 mapping_id 维度；runs 增加 detail 列。"""
        for tbl in ("local_files", "synced_files"):
            cols = [r[1] for r in c.execute("PRAGMA table_info(%s)" % tbl).fetchall()]
            if "mapping_id" not in cols:
                old = tbl + "_old"
                c.execute("ALTER TABLE %s RENAME TO %s" % (tbl, old))
                if tbl == "local_files":
                    c.execute(
                        "CREATE TABLE local_files(mapping_id TEXT NOT NULL DEFAULT 'default', "
                        "path TEXT NOT NULL, size INTEGER NOT NULL, PRIMARY KEY(mapping_id, path))"
                    )
                    c.execute(
                        "INSERT OR IGNORE INTO local_files(mapping_id, path, size) "
                        "SELECT 'default', path, size FROM %s" % old
                    )
                else:
                    c.execute(
                        "CREATE TABLE synced_files(mapping_id TEXT NOT NULL DEFAULT 'default', "
                        "path TEXT NOT NULL, size INTEGER NOT NULL, ts INTEGER NOT NULL, "
                        "PRIMARY KEY(mapping_id, path))"
                    )
                    c.execute(
                        "INSERT OR IGNORE INTO synced_files(mapping_id, path, size, ts) "
                        "SELECT 'default', path, size, ts FROM %s" % old
                    )
                c.execute("DROP TABLE %s" % old)
        cols = [r[1] for r in c.execute("PRAGMA table_info(runs)").fetchall()]
        if "detail" not in cols:
            c.execute("ALTER TABLE runs ADD COLUMN detail TEXT")

    def _open(self):
        c = sqlite3.connect(self.path, timeout=20)
        c.execute("PRAGMA busy_timeout=20000")
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            pass
        return c

    def q(self, sql, args=()):
        with self.lock:
            c = self._open()
            try:
                cur = c.execute(sql, args)
                rows = cur.fetchall()
                c.commit()
                return rows
            finally:
                c.close()

    def meta_get(self, k, default=None):
        rows = self.q("SELECT v FROM meta WHERE k=?", (k,))
        return rows[0][0] if rows else default

    def meta_set(self, k, v):
        self.q(
            "INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (k, str(v)),
        )

    # ---- 文件清单 ----
    def replace_local(self, mapping_id, files):
        with self.lock:
            c = self._open()
            try:
                c.execute("DELETE FROM local_files WHERE mapping_id=?", (mapping_id,))
                c.executemany(
                    "INSERT INTO local_files(mapping_id,path,size) VALUES(?,?,?)",
                    ((mapping_id, p, s) for p, s in files.items()),
                )
                c.commit()
            finally:
                c.close()

    def drop_mapping(self, mapping_id):
        with self.lock:
            c = self._open()
            try:
                c.execute("DELETE FROM local_files WHERE mapping_id=?", (mapping_id,))
                c.execute("DELETE FROM synced_files WHERE mapping_id=?", (mapping_id,))
                c.commit()
            finally:
                c.close()

    def local_stats_by_mapping(self):
        rows = self.q(
            "SELECT mapping_id, COUNT(*), COALESCE(SUM(size),0) FROM local_files GROUP BY mapping_id"
        )
        return {r[0]: {"files": int(r[1]), "bytes": int(r[2])} for r in rows}

    def local_summary(self):
        rows = self.q("SELECT COUNT(*), COALESCE(SUM(size),0) FROM local_files")
        return {"files": int(rows[0][0]), "bytes": int(rows[0][1])}

    def pending_rows(self, mapping_id):
        return self.q(
            "SELECT l.path, l.size FROM local_files l "
            "LEFT JOIN synced_files s ON s.mapping_id=l.mapping_id AND s.path=l.path "
            "WHERE l.mapping_id=? AND (s.path IS NULL OR s.size <> l.size)",
            (mapping_id,),
        )

    def pending_by_mapping(self, mapping_ids):
        out = {mid: {"files": 0, "bytes": 0} for mid in mapping_ids}
        if not mapping_ids:
            return out
        ph = ",".join("?" for _ in mapping_ids)
        rows = self.q(
            "SELECT l.mapping_id, COUNT(*), COALESCE(SUM(l.size),0) FROM local_files l "
            "LEFT JOIN synced_files s ON s.mapping_id=l.mapping_id AND s.path=l.path "
            "WHERE l.mapping_id IN (%s) AND (s.path IS NULL OR l.size <> s.size) "
            "GROUP BY l.mapping_id" % ph,
            tuple(mapping_ids),
        )
        for r in rows:
            out[r[0]] = {"files": int(r[1]), "bytes": int(r[2])}
        return out

    def pending_summary(self):
        rows = self.q(
            "SELECT COUNT(*), COALESCE(SUM(l.size),0) FROM local_files l "
            "LEFT JOIN synced_files s ON s.mapping_id=l.mapping_id AND s.path=l.path "
            "WHERE s.path IS NULL OR l.size <> s.size"
        )
        return {"files": int(rows[0][0]), "bytes": int(rows[0][1])}

    def mark_synced(self, mapping_id, path, size, ts=None):
        ts = now_ts() if ts is None else ts
        self.q(
            "INSERT INTO synced_files(mapping_id,path,size,ts) VALUES(?,?,?,?) "
            "ON CONFLICT(mapping_id,path) DO UPDATE SET size=excluded.size, ts=excluded.ts",
            (mapping_id, path, int(size), int(ts)),
        )

    def reconcile_synced(self, mapping_id, snapshot):
        """某条映射成功后：synced(mapping) = 该映射任务开始时的本地快照。"""
        with self.lock:
            c = self._open()
            try:
                c.execute("DELETE FROM synced_files WHERE mapping_id=?", (mapping_id,))
                ts = now_ts()
                c.executemany(
                    "INSERT INTO synced_files(mapping_id,path,size,ts) VALUES(?,?,?,?)",
                    ((mapping_id, p, s, ts) for p, s in snapshot.items()),
                )
                c.commit()
            finally:
                c.close()

    # ---- 任务记录 ----
    def run_create(self, trigger, started_at, files_total, bytes_total):
        with self.lock:
            c = self._open()
            try:
                cur = c.execute(
                    "INSERT INTO runs(trigger,started_at,status,files_total,bytes_total,"
                    "files_done,bytes_done) VALUES(?,?,?,?,?,0,0)",
                    (trigger, int(started_at), "running", int(files_total), int(bytes_total)),
                )
                rid = cur.lastrowid
                c.commit()
                return int(rid)
            finally:
                c.close()

    def run_update(self, run_id, **kw):
        if not kw:
            return
        if "detail" in kw and kw["detail"] is not None and not isinstance(kw["detail"], str):
            kw["detail"] = json.dumps(kw["detail"], ensure_ascii=False)
        keys = sorted(kw.keys())
        sets = ", ".join("%s=?" % k for k in keys)
        args = [kw[k] for k in keys] + [run_id]
        self.q("UPDATE runs SET %s WHERE id=?" % sets, args)

    def run_get(self, run_id):
        rows = self.q(
            "SELECT id,trigger,started_at,ended_at,status,files_total,bytes_total,"
            "files_done,bytes_done,exit_code,error,detail FROM runs WHERE id=?",
            (run_id,),
        )
        return self._run_row(rows[0]) if rows else None

    def runs_recent(self, limit=12):
        rows = self.q(
            "SELECT id,trigger,started_at,ended_at,status,files_total,bytes_total,"
            "files_done,bytes_done,exit_code,error,detail FROM runs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        )
        return [self._run_row(r) for r in rows]

    @staticmethod
    def _run_row(r):
        detail = None
        if len(r) > 11 and r[11]:
            try:
                detail = json.loads(r[11])
            except Exception:
                detail = None
        return {
            "id": r[0],
            "trigger": r[1],
            "started_at": r[2],
            "ended_at": r[3],
            "status": r[4],
            "files_total": r[5],
            "bytes_total": r[6],
            "files_done": r[7],
            "bytes_done": r[8],
            "exit_code": r[9],
            "error": r[10],
            "detail": detail or [],
        }

    # ---- 采样 ----
    def sample_add(self, ts, run_id, speed, bytes_, rem_bytes, rem_files):
        self.q(
            "INSERT INTO samples(ts,run_id,speed,bytes,rem_bytes,rem_files) VALUES(?,?,?,?,?,?)",
            (int(ts), run_id, float(speed), float(bytes_), int(rem_bytes), int(rem_files)),
        )

    def samples_prune(self, older_than):
        self.q("DELETE FROM samples WHERE ts < ?", (int(older_than),))

    def samples_since(self, since_ts, run_id=None):
        if run_id is None:
            return self.q(
                "SELECT ts,speed,rem_bytes,rem_files FROM samples WHERE ts>=? ORDER BY ts ASC",
                (int(since_ts),),
            )
        return self.q(
            "SELECT ts,speed,rem_bytes,rem_files FROM samples WHERE ts>=? AND run_id=? ORDER BY ts ASC",
            (int(since_ts), int(run_id)),
        )


# --------------------------------------------------------------------------
# 备份管理器
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 环境自检（OpenList / Docker）
# --------------------------------------------------------------------------
def _docker_bin():
    """返回 docker 可执行文件路径；PB_DOCKER_BIN 可用于测试覆盖。"""
    env = os.environ.get("PB_DOCKER_BIN")
    if env is not None:
        return env
    return shutil.which("docker") or ("/usr/bin/docker" if os.path.exists("/usr/bin/docker") else "")


def _http_get_quick(url, timeout=0.8, limit=1024):
    """本地探测 GET，绕过系统代理；失败返回 None。"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, headers={"User-Agent": "FnCloudBackup-env/%s" % APP_VERSION})
        with opener.open(req, timeout=timeout) as r:
            return r.read(limit)
    except Exception:
        return None


def _openlist_ping(port=None, timeout=0.8):
    """探测本机 OpenList 的 /ping 接口（默认 5244）。"""
    try:
        port = int(port) if port else OPENLIST_HTTP_PORT
    except (TypeError, ValueError):
        port = OPENLIST_HTTP_PORT
    raw = _http_get_quick("http://127.0.0.1:%d/ping" % port, timeout=timeout)
    if not raw:
        return {"ok": False, "port": port, "version": ""}
    txt = raw.decode("utf-8", "replace")
    low = txt.lower()
    if "pong" not in low and "openlist" not in low:
        return {"ok": False, "port": port, "version": ""}
    ver = ""
    try:
        js = json.loads(txt)
        if isinstance(js, dict) and isinstance(js.get("data"), dict):
            ver = str(js["data"].get("version") or "")
    except Exception:
        ver = ""
    return {"ok": True, "port": port, "version": ver}


def _pick_openlist_data_mount(mounts):
    """从 docker inspect 的 Mounts 中挑出 OpenList 数据目录（宿主路径）。"""
    best = (0, "")
    for mt in (mounts or []):
        if not isinstance(mt, dict):
            continue
        dest = str(mt.get("Destination") or "").rstrip("/")
        src = str(mt.get("Source") or "")
        if not dest or not src:
            continue
        score = 0
        if dest.endswith("/openlist/data"):
            score = 3
        elif dest == "/data":
            score = 2
        elif dest.endswith("/data"):
            score = 1
        if score > best[0]:
            best = (score, src)
    return best[1]


def _openlist_storage_count(data_dir):
    """只读打开 OpenList 的 SQLite 库，统计 x_storages 行数；无法读取返回 None。"""
    if not data_dir:
        return None
    cands = [os.path.join(data_dir, "data.db"),
             os.path.join(data_dir, "data", "data.db")]
    db = next((p for p in cands if os.path.isfile(p)), "")
    if not db:
        return None
    try:
        uri = "file:%s?mode=ro" % quote(db)
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            con.execute("PRAGMA query_only=ON")
            row = con.execute("SELECT COUNT(*) FROM x_storages").fetchone()
            return int(row[0]) if row else 0
        finally:
            con.close()
    except Exception:
        try:
            uri = "file:%s?mode=ro&immutable=1" % quote(db)
            con = sqlite3.connect(uri, uri=True, timeout=1.0)
            try:
                row = con.execute("SELECT COUNT(*) FROM x_storages").fetchone()
                return int(row[0]) if row else 0
            finally:
                con.close()
        except Exception:
            return None


class BackupManager:
    def __init__(self, data_dir, port, rc_port):
        self.data_dir = os.path.abspath(data_dir)
        self.log_dir = os.path.join(self.data_dir, "logs")
        os.makedirs(self.log_dir, exist_ok=True)
        self.port = int(port)
        self.rc_port = int(rc_port)

        self.lock = threading.RLock()
        self.start_lock = threading.Lock()
        self.scan_lock = threading.RLock()
        self.log_lock = threading.Lock()

        self.cfg_path = os.path.join(self.data_dir, "app-config.json")
        self.cfg = self._load_config()

        self.db = DB(os.path.join(self.data_dir, "pb.db"))

        self.state = "idle"  # idle | running | paused
        self.job = None

        self._scan_cache = {}  # mapping_id -> {files, bytes, scan_ts, elapsed}
        self._pending_cache = (0.0, None)
        self._legacy_cache = (0.0, None)
        self._env_cache = (0.0, None)
        self._env_lock = threading.Lock()
        self._stop_evt = threading.Event()

        self._app_log_path = os.path.join(self.log_dir, "app.log")

        # 上次异常退出遗留的 rclone 进程清理
        self._recover_orphan()
        if self.db.meta_get("paused") == "1":
            self.state = "paused"
        #  prune old samples (保留 8 天)
        try:
            self.db.samples_prune(now_ts() - 8 * 86400)
        except sqlite3.Error:
            pass

        # 启动后台：初始扫描 + 定时调度
        # （融合后不再有自带的「软件更新检测」—— 由 FnHub 统一负责更新）
        threading.Thread(target=self._startup_scan, daemon=True).start()
        threading.Thread(target=self._scheduler_loop, daemon=True).start()

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def _default_webhook_from_legacy(self):
        """首次运行：从旧容器 run.sh 里迁移企微 webhook 与并发数。"""
        try:
            sh = os.path.join(self.data_dir, "run.sh")
            if not os.path.isfile(sh):
                return "", 3
            txt = open(sh, "r", encoding="utf-8", errors="replace").read()
            m = re.search(r"https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[A-Za-z0-9\-]+", txt)
            webhook = m.group(0) if m else ""
            transfers = 3
            m2 = re.search(r"TRANSFERS:-(\d+)", txt)
            if m2:
                try:
                    transfers = max(1, min(16, int(m2.group(1))))
                except ValueError:
                    pass
            return webhook, transfers
        except Exception:
            return "", 3

    @staticmethod
    def _normalize_loaded_mappings(raw):
        out = []
        seen = set()
        for it in (raw or []):
            if not isinstance(it, dict):
                continue
            local = str(it.get("local") or "").strip()
            remote = str(it.get("remote") or "").strip()
            if not local or not remote:
                continue
            if local.startswith("/"):
                local = os.path.normpath(local)
            mid = str(it.get("id") or "").strip()
            if not mid or mid in seen:
                mid = "m" + secrets.token_hex(4)
                while mid in seen:
                    mid = "m" + secrets.token_hex(4)
            seen.add(mid)
            out.append({"id": mid, "local": local, "remote": remote,
                        "enabled": bool(it.get("enabled", True))})
        return out

    def _load_config(self):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        migrated = False
        if os.path.isfile(self.cfg_path):
            try:
                with open(self.cfg_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for k in DEFAULT_CONFIG:
                    if k in data and k != "mappings":
                        cfg[k] = data[k]
                if isinstance(data.get("mappings"), list):
                    cfg["mappings"] = self._normalize_loaded_mappings(data["mappings"])
                else:
                    # 旧版单目录配置（source/remote）→ 迁移为默认映射（id=default，
                    # 与旧库 local_files/synced_files 迁移后的 mapping_id 对应）
                    src = str(data.get("source") or cfg["source"]).strip()
                    rem = str(data.get("remote") or cfg["remote"]).strip()
                    ms = []
                    if src and rem:
                        ms.append({"id": "default", "local": src, "remote": rem, "enabled": True})
                    cfg["mappings"] = ms
                    migrated = True
                if cfg["mappings"]:
                    cfg["source"] = cfg["mappings"][0]["local"]
                    cfg["remote"] = cfg["mappings"][0]["remote"]
                else:
                    cfg["source"] = ""
                    cfg["remote"] = ""
                if data.get("source") != cfg["source"] or data.get("remote") != cfg["remote"]:
                    migrated = True
            except Exception as e:
                self._log_raw("load config failed: %r" % (e,))
        else:
            # 首次创建：迁移旧配置
            hook, transfers = self._default_webhook_from_legacy()
            cfg["notify_webhook"] = hook
            cfg["transfers"] = transfers
            migrated = True
        self.cfg = cfg
        if migrated:
            try:
                self._save_config()
            except Exception as e:
                self._log_raw("save migrated config failed: %r" % (e,))
        return cfg

    def _save_config(self):
        tmp = self.cfg_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.cfg_path)
        try:
            os.chmod(self.cfg_path, 0o600)
        except OSError:
            pass

    def public_config(self):
        c = copy.deepcopy(self.cfg)
        wh = c.pop("notify_webhook", "") or ""
        c["notify_webhook_masked"] = mask_secret(wh)
        c["notify_webhook_set"] = bool(wh)
        return c

    def _enabled_mappings(self):
        out = []
        for m in (self.cfg.get("mappings") or []):
            if m.get("enabled", True) and m.get("local") and m.get("remote"):
                out.append(dict(m))
        return out

    def _validate_mappings(self, raw):
        if not isinstance(raw, list):
            raise ValueError("mappings 必须是数组")
        if len(raw) > 50:
            raise ValueError("映射数量过多（最多 50 条）")
        conf_names = None
        try:
            cp = self._conf_path()
            conf_names = set()
            with open(cp, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    mm = re.match(r"^\s*\[([^\]]+)\]\s*$", line)
                    if mm:
                        conf_names.add(mm.group(1).strip())
        except Exception:
            conf_names = None
        out = []
        seen_ids = set()
        seen_pairs = set()
        for i, it in enumerate(raw):
            if not isinstance(it, dict):
                raise ValueError("第 %d 条映射格式无效" % (i + 1))
            local = str(it.get("local") or "").strip()
            remote = str(it.get("remote") or "").strip()
            if not local:
                raise ValueError("第 %d 条映射未选择本地目录" % (i + 1))
            if not local.startswith("/"):
                raise ValueError("本地目录必须是绝对路径: %s" % local)
            if ".." in local.split("/"):
                raise ValueError("本地目录不能包含 ..：%s" % local)
            local = os.path.normpath(local)
            if not remote:
                raise ValueError("第 %d 条映射未选择云端目录" % (i + 1))
            rm = re.match(r"^([A-Za-z0-9_.\-]+):(.*)$", remote)
            if not rm:
                raise ValueError("云端目录格式应为 remote:/path：%s" % remote)
            rname, rsub = rm.group(1), rm.group(2).strip()
            if rsub and not rsub.startswith("/"):
                raise ValueError("云端目录路径需以 / 开头：%s" % remote)
            if rsub == "/":
                rsub = ""
            elif rsub:
                rsub = rsub.rstrip("/") or "/"
                if rsub == "/":
                    rsub = ""
            remote = rname + ":" + rsub
            if conf_names is not None and rname not in conf_names:
                raise ValueError("rclone 配置中不存在名为 %s 的 remote" % rname)
            key = (local, remote)
            if key in seen_pairs:
                raise ValueError("存在重复映射：%s → %s" % (local, remote))
            seen_pairs.add(key)
            mid = str(it.get("id") or "").strip()
            if not mid or not re.match(r"^[A-Za-z0-9_-]{1,32}$", mid) or mid in seen_ids:
                mid = "m" + secrets.token_hex(4)
                while mid in seen_ids:
                    mid = "m" + secrets.token_hex(4)
            seen_ids.add(mid)
            out.append({"id": mid, "local": local, "remote": remote,
                        "enabled": bool(it.get("enabled", True))})
        return out

    def update_settings(self, body):
        mapping_changed = False
        scan_kick = False
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
            if "schedule_enabled" in body:
                cfg["schedule_enabled"] = bool(body["schedule_enabled"])
            if "schedule_time" in body:
                v = str(body["schedule_time"] or "").strip()
                if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
                    raise ValueError("定时时间格式应为 HH:MM")
                cfg["schedule_time"] = v
            if "transfers" in body:
                try:
                    v = int(body["transfers"])
                except (TypeError, ValueError):
                    raise ValueError("并发传输数无效")
                if not (1 <= v <= 16):
                    raise ValueError("并发传输数需在 1~16 之间")
                cfg["transfers"] = v
            if "checkers" in body:
                try:
                    v = int(body["checkers"])
                except (TypeError, ValueError):
                    raise ValueError("并发校验数无效")
                if not (1 <= v <= 32):
                    raise ValueError("并发校验数需在 1~32 之间")
                cfg["checkers"] = v
            if "notify_success" in body:
                cfg["notify_success"] = bool(body["notify_success"])
            if "notify_webhook" in body:
                v = body["notify_webhook"]
                if v is None:
                    pass
                else:
                    v = str(v).strip()
                    if v == "":
                        cfg["notify_webhook"] = ""
                    elif v.startswith("***") or "…" in v:
                        pass  # 前端回传的掩码 → 保持不变
                    else:
                        if not v.startswith("https://"):
                            raise ValueError("Webhook 需以 https:// 开头")
                        cfg["notify_webhook"] = v
            if "mappings" in body:
                new_maps = self._validate_mappings(body["mappings"])
                old_maps = cfg.get("mappings") or []
                old_norm = [{k: m.get(k) for k in ("id", "local", "remote", "enabled")} for m in old_maps]
                if old_norm != new_maps:
                    with self.lock:
                        job = self.job
                        if job is not None and not job.get("finished"):
                            raise ValueError("备份任务运行中，暂不能修改目录映射（请先暂停或停止）")
                    removed = {m["id"] for m in old_maps} - {m["id"] for m in new_maps}
                    for mid in removed:
                        try:
                            self.db.drop_mapping(mid)
                        except sqlite3.Error as e:
                            self._log("drop mapping %s failed: %r" % (mid, e))
                        self._scan_cache.pop(mid, None)
                    cfg["mappings"] = new_maps
                    if new_maps:
                        cfg["source"] = new_maps[0]["local"]
                        cfg["remote"] = new_maps[0]["remote"]
                    else:
                        cfg["source"] = ""
                        cfg["remote"] = ""
                    mapping_changed = True
                    scan_kick = True
            self.cfg = cfg
            self._save_config()
        if mapping_changed:
            self._pending_cache = (0.0, None)
            self._log("mappings updated: %d 条" % len(self.cfg.get("mappings") or []))
            if scan_kick:
                threading.Thread(target=self._rescan_enabled, daemon=True).start()
        return self.public_config()

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------
    def _log_raw(self, msg):
        try:
            with self.log_lock:
                p = os.path.join(self.log_dir, "app.log")
                try:
                    if os.path.getsize(p) > 5 * 1024 * 1024:
                        os.replace(p, p + ".1")
                except OSError:
                    pass
                with open(p, "a", encoding="utf-8") as f:
                    f.write("%s [app] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except OSError:
            pass

    def _log(self, msg):
        self._log_raw(msg)

    # ------------------------------------------------------------------
    # rclone 二进制 / 配置
    # ------------------------------------------------------------------
    def _rclone_bin(self):
        p = os.path.join(self.data_dir, "rclone")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
        src = os.path.join(self.data_dir, "rclone-linux-amd64")
        if os.path.isfile(src):
            shutil.copy2(src, p)
            try:
                os.chmod(p, 0o755)
            except OSError:
                pass
            return p
        env_bin = (os.environ.get("FNHUB_RCLONE_BIN") or "").strip()
        if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
            return env_bin
        w = shutil.which("rclone")
        if w:
            return w
        raise RuntimeError("找不到 rclone 可执行文件（%s 或 rclone-linux-amd64）" % p)

    def _conf_path(self):
        c = self.cfg.get("rclone_conf") or "rclone.conf"
        if not os.path.isabs(c):
            c = os.path.join(self.data_dir, c)
        if not os.path.isfile(c):
            raise RuntimeError("找不到 rclone 配置: %s" % c)
        return c

    # ------------------------------------------------------------------
    # 环境自检：OpenList 是否安装/运行、是否配置存储
    # ------------------------------------------------------------------
    def _openlist_container_inspect(self, name, timeout=5):
        docker = _docker_bin()
        if not docker:
            return None
        try:
            res = subprocess.run([docker, "inspect", name], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=timeout)
        except Exception:
            return None
        if res.returncode != 0:
            return None
        try:
            arr = json.loads(res.stdout.decode("utf-8", "replace"))
            if isinstance(arr, list) and arr:
                return arr[0]
        except Exception:
            pass
        return None

    def _openlist_detect(self):
        """检测 OpenList 状态：not_installed / not_running / no_storage / ok / unknown。"""
        info = {
            "state": "unknown", "installed": False, "running": False,
            "container": "", "image": "", "data_dir": "",
            "storage_count": None, "storage_checked": False,
            "version": "", "port": OPENLIST_HTTP_PORT,
            "message": "",
        }
        docker = _docker_bin()
        docker_ok = False
        docker_err = ""
        rows = []
        if docker:
            try:
                res = subprocess.run(
                    [docker, "ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.State}}"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=6)
                if res.returncode == 0:
                    docker_ok = True
                    for line in res.stdout.decode("utf-8", "replace").splitlines():
                        parts = line.strip().split("|")
                        if len(parts) < 3:
                            continue
                        nm, img, stt = parts[0].strip(), parts[1].strip(), parts[2].strip().lower()
                        if "openlist" in nm.lower() or "openlist" in img.lower():
                            rows.append({"name": nm, "image": img, "state": stt})
                else:
                    docker_err = res.stderr.decode("utf-8", "replace").strip()[:200]
            except Exception as e:
                docker_err = str(e)[:200]

        cont = None
        for r in rows:
            if r["state"] == "running":
                cont = r
                break
        if cont is None and rows:
            cont = rows[0]

        if cont is not None:
            info["installed"] = True
            info["container"] = cont["name"]
            info["image"] = cont["image"]
            running = cont["state"] == "running"
            detail = self._openlist_container_inspect(cont["name"])
            if detail is not None:
                st = detail.get("State") or {}
                running = bool(st.get("Running"))
                cfg = detail.get("Config") or {}
                info["image"] = str(cfg.get("Image") or info["image"])
                data_dir = _pick_openlist_data_mount(detail.get("Mounts"))
                info["data_dir"] = data_dir
                ports = ((detail.get("NetworkSettings") or {}).get("Ports") or {})
                host_port = 0
                for k, v in ports.items():
                    if not str(k).startswith("5244/"):
                        continue
                    if isinstance(v, list) and v:
                        try:
                            host_port = int((v[0] or {}).get("HostPort") or 0)
                        except (TypeError, ValueError):
                            host_port = 0
                if host_port:
                    info["port"] = host_port
            info["running"] = running
            if not running:
                info["state"] = "not_running"
                info["message"] = "已检测到 OpenList（%s）但当前未运行，请先启动 OpenList。" % info["container"]
                return info
            if info["data_dir"]:
                cnt = _openlist_storage_count(info["data_dir"])
                if cnt is not None:
                    info["storage_count"] = cnt
                    info["storage_checked"] = True
            # 探测端口拿版本（拿不到不影响状态）
            ping = _openlist_ping(info["port"])
            if ping.get("ok"):
                info["version"] = ping.get("version") or ""
            if info["storage_checked"] and info["storage_count"] == 0:
                info["state"] = "no_storage"
                info["message"] = "已检测到 OpenList 正在运行，但尚未配置任何存储。"
                return info
            info["state"] = "ok"
            if info["storage_count"] is not None:
                info["message"] = "OpenList 运行正常，已配置 %d 个存储。" % info["storage_count"]
            else:
                info["message"] = "已检测到 OpenList 正在运行。"
            return info

        # 没有匹配的 OpenList 容器：尝试直接探测本机端口
        ping = _openlist_ping()
        if ping.get("ok"):
            info.update({
                "state": "ok", "installed": True, "running": True,
                "port": ping.get("port") or OPENLIST_HTTP_PORT,
                "version": ping.get("version") or "",
                "message": "已检测到 OpenList 服务（端口 %s）。" % (ping.get("port") or OPENLIST_HTTP_PORT),
            })
            return info
        if docker and not docker_ok:
            info["state"] = "unknown"
            info["message"] = "无法通过 Docker 检测 OpenList 环境：%s" % (docker_err or "docker 不可用")
            return info
        info["state"] = "not_installed"
        info["message"] = "未检测到 OpenList：请先安装并运行 OpenList、添加存储，并配置对应的 rclone remote。"
        return info

    def env_status(self, force=False):
        t = time.time()
        if not force and self._env_cache[1] is not None and t - self._env_cache[0] < ENV_CHECK_TTL:
            return self._env_cache[1]
        with self._env_lock:
            t = time.time()
            if not force and self._env_cache[1] is not None and t - self._env_cache[0] < ENV_CHECK_TTL:
                return self._env_cache[1]
            try:
                ol = self._openlist_detect()
            except Exception as e:
                self._log_raw("env check failed: %r" % (e,))
                ol = {"state": "unknown", "installed": False, "running": False,
                      "container": "", "image": "", "data_dir": "", "storage_count": None,
                      "storage_checked": False, "version": "", "port": OPENLIST_HTTP_PORT,
                      "message": "环境检测失败：%s" % e}
            res = {"openlist": ol, "checked_at": int(time.time())}
            self._env_cache = (time.time(), res)
            return res

    # ------------------------------------------------------------------
    # 旧容器共存检测 / 接管
    # ------------------------------------------------------------------
    def legacy_status(self, force=False, timeout=6):
        name = (self.cfg.get("legacy_container") or "").strip()
        if not name:
            return {"available": False, "name": "", "running": False, "restart": ""}
        t = time.time()
        if not force and self._legacy_cache[1] is not None and t - self._legacy_cache[0] < 8:
            return self._legacy_cache[1]
        res = {"available": False, "name": name, "running": False, "restart": ""}
        docker = _docker_bin()
        if docker:
            try:
                out = subprocess.run(
                    [docker, "inspect", "-f", "{{.State.Running}}|{{.HostConfig.RestartPolicy.Name}}", name],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
                )
                if out.returncode == 0:
                    txt = out.stdout.decode("utf-8", "replace").strip()
                    parts = txt.split("|")
                    res["available"] = True
                    res["running"] = parts[0] == "true"
                    res["restart"] = parts[1] if len(parts) > 1 else ""
                else:
                    res["available"] = True
                    res["running"] = False
            except Exception:
                pass
        self._legacy_cache = (time.time(), res)
        return res

    def stop_legacy(self):
        """停掉旧的 rclone-photo-backup 容器并取消其开机自启。"""
        st = self.legacy_status(force=True)
        if not st.get("available") or not st.get("name"):
            if not st.get("available"):
                self._log("legacy: docker 不可用，跳过旧容器处理")
            return st
        name = st["name"]
        docker = _docker_bin()
        if st.get("running"):
            self._log("legacy: 正在停止旧容器 %s ..." % name)
            try:
                subprocess.run([docker, "stop", "-t", "20", name],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
            except Exception as e:
                self._log("legacy: docker stop failed: %r" % (e,))
        try:
            subprocess.run([docker, "update", "--restart=no", name],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            self._log("legacy: 已将 %s 的 restart policy 置为 no" % name)
        except Exception as e:
            self._log("legacy: docker update failed: %r" % (e,))
        self._legacy_cache = (0.0, None)
        return self.legacy_status(force=True)

    # ------------------------------------------------------------------
    # 扫描 / 待传统计
    # ------------------------------------------------------------------
    def _startup_scan(self):
        try:
            self.scan()
        except Exception as e:
            self._log("startup scan failed: %r" % (e,))

    def _rescan_enabled(self):
        try:
            self.scan()
        except Exception as e:
            self._log("rescan failed: %r" % (e,))

    def scan_mapping(self, mapping_id, src):
        """扫描单条映射的本地目录并写入 DB。返回 {files, bytes, scan_ts, elapsed}。"""
        src = src or ""
        if not src or not os.path.isdir(src):
            raise RuntimeError("本地目录不存在: %s" % src)
        with self.scan_lock:
            t0 = time.time()
            files = scan_source(src)
            total = sum(files.values())
            self.db.replace_local(mapping_id, files)
            ts = now_ts()
            self.db.meta_set("scan_ts", ts)
            self.db.meta_set("scan_ts:" + mapping_id, ts)
            summary = {"files": len(files), "bytes": total, "scan_ts": ts,
                       "elapsed": round(time.time() - t0, 2)}
            self._scan_cache[mapping_id] = summary
            self._pending_cache = (0.0, None)
            self._log("scan[%s] done: %s -> %d files, %d bytes, %.2fs"
                      % (mapping_id, src, len(files), total, time.time() - t0))
            return summary

    def scan(self):
        """扫描所有已启用映射；单个目录失败不影响其它，全部失败才抛错。"""
        enabled = self._enabled_mappings()
        if not enabled:
            raise RuntimeError("未配置启用的备份映射，请先在面板中添加本地目录与云端目录")
        t0 = time.time()
        per = []
        errors = []
        for m in enabled:
            try:
                s = self.scan_mapping(m["id"], m["local"])
                d = {"id": m["id"], "local": m["local"], "ok": True}
                d.update(s)
                per.append(d)
            except Exception as e:
                errors.append(str(e))
                self._log("scan[%s] failed: %s -> %s" % (m["id"], m["local"], e))
                per.append({"id": m["id"], "local": m["local"], "ok": False, "error": str(e)})
        if errors and not any(p.get("ok") for p in per):
            raise RuntimeError("；".join(errors))
        ts = self.db.meta_get("scan_ts")
        return {
            "files": sum(p.get("files", 0) for p in per if p.get("ok")),
            "bytes": sum(p.get("bytes", 0) for p in per if p.get("ok")),
            "scan_ts": int(ts) if ts else 0,
            "elapsed": round(time.time() - t0, 2),
            "mappings": per,
        }

    def pending(self):
        t, v = self._pending_cache
        if v is not None and time.time() - t < 3:
            return v
        ids = [m["id"] for m in self._enabled_mappings()]
        try:
            pm = self.db.pending_by_mapping(ids)
        except sqlite3.Error:
            pm = {}
        v = {
            "files": sum(x["files"] for x in pm.values()),
            "bytes": sum(x["bytes"] for x in pm.values()),
            "maps": pm,
        }
        self._pending_cache = (time.time(), v)
        return v

    def local_summary(self):
        """已启用映射的本地文件汇总。"""
        try:
            stats = self.db.local_stats_by_mapping()
        except sqlite3.Error:
            stats = {}
        files = 0
        bytes_ = 0
        scan_ts = 0
        for m in self._enabled_mappings():
            s = stats.get(m["id"]) or {}
            files += int(s.get("files") or 0)
            bytes_ += int(s.get("bytes") or 0)
            c = self._scan_cache.get(m["id"]) or {}
            st = int(c.get("scan_ts") or 0)
            if not st:
                try:
                    st = int(self.db.meta_get("scan_ts:" + m["id"]) or 0)
                except (sqlite3.Error, ValueError, TypeError):
                    st = 0
            if st > scan_ts:
                scan_ts = st
        return {"files": files, "bytes": bytes_, "scan_ts": scan_ts}

    # ------------------------------------------------------------------
    # 孤儿进程恢复（后端异常退出后残留的 rclone）
    # ------------------------------------------------------------------
    def _recover_orphan(self):
        pid = self.db.meta_get("active_pid")
        rid = self.db.meta_get("active_run")
        if pid:
            try:
                pid_i = int(pid)
                cmdline = open("/proc/%d/cmdline" % pid_i, "rb").read().decode("utf-8", "replace")
                if self.data_dir in cmdline and "rclone" in cmdline and "copy" in cmdline:
                    self._log("recover: 发现残留 rclone pid=%d，发送 SIGINT" % pid_i)
                    os.kill(pid_i, signal.SIGINT)
                    for _ in range(50):
                        if not os.path.exists("/proc/%d" % pid_i):
                            break
                        time.sleep(0.2)
                    else:
                        os.kill(pid_i, signal.SIGKILL)
            except Exception:
                pass
        if rid:
            try:
                self.db.run_update(int(rid), status="interrupted", ended_at=now_ts(),
                                   error="后端重启中断")
            except Exception:
                pass
        self.db.meta_set("active_pid", "")
        self.db.meta_set("active_run", "")

    # ------------------------------------------------------------------
    # 启动任务
    # ------------------------------------------------------------------
    def start(self, trigger="manual"):
        with self.start_lock:
            with self.lock:
                if self.job is not None and not self.job.get("finished"):
                    return {"ok": False, "error": "备份任务正在运行中"}
            mappings = self._enabled_mappings()
            if not mappings:
                raise RuntimeError("未配置启用的备份映射，请先在面板中添加本地目录与云端目录")
            rclone = self._rclone_bin()
            conf = self._conf_path()

            # 先停旧容器（若仍在运行），避免双份上传
            try:
                self.stop_legacy()
            except Exception as e:
                self._log("stop_legacy error: %r" % (e,))

            started = time.time()
            map_states = []
            valid_count = 0
            first_error = ""
            for m in mappings:
                ms = {
                    "id": m["id"], "local": m["local"], "remote": m["remote"],
                    "status": "pending",
                    "started_at": None, "ended_at": None, "exit_code": None,
                    "error": "", "last_error": "",
                    "snapshot": {}, "pending": {},
                    "initial_files": 0, "initial_bytes": 0,
                    "done_files": 0, "done_bytes": 0,
                    "rem_files": 0, "rem_bytes": 0,
                    "rt_speed": 0.0, "avg_speed": 0.0, "eta": None,
                    "errors": 0, "transferring": [], "last_rc": {},
                    "speed_hist": deque(), "last_stats_ts": 0.0,
                    "proc": None, "pgid": None,
                }
                try:
                    if not os.path.isdir(ms["local"]):
                        raise RuntimeError("本地目录不存在: %s" % ms["local"])
                    self.scan_mapping(ms["id"], ms["local"])
                    snapshot = self._scan_snapshot(ms["id"])
                    pending_rows = self.db.pending_rows(ms["id"])
                    pending = {p: int(s) for p, s in pending_rows}
                    ms["snapshot"] = snapshot
                    ms["pending"] = pending
                    ms["initial_files"] = len(pending)
                    ms["initial_bytes"] = sum(pending.values())
                    ms["rem_files"] = ms["initial_files"]
                    ms["rem_bytes"] = ms["initial_bytes"]
                    valid_count += 1
                except Exception as e:
                    ms["status"] = "failed"
                    ms["error"] = str(e)
                    ms["started_at"] = int(started)
                    ms["ended_at"] = now_ts()
                    if not first_error:
                        first_error = str(e)
                    self._log("run mapping %s precheck failed: %s" % (ms["id"], e))
                map_states.append(ms)
            if valid_count == 0:
                raise RuntimeError(first_error or "本地目录不存在")

            initial_files = sum(ms["initial_files"] for ms in map_states)
            initial_bytes = sum(ms["initial_bytes"] for ms in map_states)
            run_id = self.db.run_create(trigger, started, initial_files, initial_bytes)

            log_path = os.path.join(self.log_dir, "backup-%s.log" % time.strftime("%Y%m%d-%H%M%S"))
            try:
                with open(log_path, "w", encoding="utf-8") as f:
                    f.write("=== FnCloudBackup run #%d start %s CST trigger=%s mappings=%d valid=%d pending=%d files / %d bytes ===\n"
                            % (run_id, cst_date() + " " + cst_hms(), trigger, len(map_states),
                               valid_count, initial_files, initial_bytes))
                    for ms in map_states:
                        f.write("--- mapping %s: %s -> %s status=%s pending=%d files / %d bytes%s ---\n"
                                % (ms["id"], ms["local"], ms["remote"], ms["status"],
                                   ms["initial_files"], ms["initial_bytes"],
                                   (" error=" + ms["error"]) if ms["error"] else ""))
            except OSError:
                pass

            rc_pass = secrets.token_hex(8)
            job = {
                "run_id": run_id,
                "trigger": trigger,
                "started_at": started,
                "maps": map_states,
                "active": None,
                "proc": None,
                "pgid": None,
                "log_path": log_path,
                "log_pos": 0,
                "log_buf": b"",
                "rc_port": self.rc_port,
                "rc_user": "pb",
                "rc_pass": rc_pass,
                "rclone": rclone,
                "conf": conf,
                "initial_files": initial_files,
                "initial_bytes": initial_bytes,
                "done_files": 0,
                "done_bytes": 0,
                "rem_files": initial_files,
                "rem_bytes": initial_bytes,
                "rt_speed": 0.0,
                "avg_speed": 0.0,
                "eta": None,
                "last_rc": {},
                "transferring": [],
                "errors": 0,
                "stop_reason": None,
                "speed_hist": deque(),
                "last_stats_ts": 0.0,
                "last_sample_ts": 0.0,
                "last_error": "",
                "finished": False,
            }
            with self.lock:
                self.job = job
                self.state = "running"
            self.db.meta_set("paused", "0")
            self.db.meta_set("active_pid", "")
            self.db.meta_set("active_run", str(run_id))
            self._log("run #%d started trigger=%s mappings=%d valid=%d pending=%d files/%d bytes transfers=%s"
                      % (run_id, trigger, len(map_states), valid_count, initial_files,
                         initial_bytes, self.cfg.get("transfers")))
            threading.Thread(target=self._monitor, args=(job,), daemon=True).start()
            return {"ok": True, "run_id": run_id}

    def _scan_snapshot(self, mapping_id):
        with self.scan_lock:
            rows = self.db.q("SELECT path,size FROM local_files WHERE mapping_id=?", (mapping_id,))
        return {p: int(s) for p, s in rows}

    @staticmethod
    def _refresh_job_totals(job):
        maps = job["maps"]
        job["done_files"] = sum(x["done_files"] for x in maps)
        job["done_bytes"] = sum(x["done_bytes"] for x in maps)
        job["rem_files"] = sum(x["rem_files"] for x in maps)
        job["rem_bytes"] = sum(x["rem_bytes"] for x in maps)

    def _spawn_map(self, job, ms):
        cfg = self.cfg
        cmd = [
            job["rclone"], "copy", ms["local"], ms["remote"],
            "--config", job["conf"],
            "--size-only",
            "--transfers", str(int(cfg.get("transfers", 3))),
            "--checkers", str(int(cfg.get("checkers", 8))),
            "--retries", "5",
            "--low-level-retries", "10",
            "--timeout", "10m",
            "--contimeout", "60s",
            "--rc",
            "--rc-addr", "127.0.0.1:%d" % job["rc_port"],
            "--rc-user", job["rc_user"],
            "--rc-pass", job["rc_pass"],
            "--stats", "30s",
            "--stats-one-line",
            "--log-level", "INFO",
        ]
        try:
            with open(job["log_path"], "a", encoding="utf-8") as f:
                f.write("=== %s CST mapping %s start: %s -> %s ===\n"
                        % (cst_hms(), ms["id"], ms["local"], ms["remote"]))
        except OSError:
            pass
        log_fp = open(job["log_path"], "ab", buffering=0)
        try:
            proc = subprocess.Popen(
                cmd, stdout=log_fp, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, cwd=self.data_dir,
                start_new_session=True, close_fds=True,
            )
        finally:
            try:
                log_fp.close()
            except Exception:
                pass
        return proc

    def _ensure_active(self, job):
        """确保有正在运行的映射；依次把 pending 映射起来。返回是否仍有活动进程。"""
        with self.lock:
            if job.get("active") is not None:
                return True
        while True:
            if job.get("stop_reason") in ("pause", "stop"):
                for mm in job["maps"]:
                    if mm["status"] == "pending":
                        mm["status"] = "skipped"
                return False
            idx = None
            for i, ms in enumerate(job["maps"]):
                if ms["status"] == "pending":
                    idx = i
                    break
            if idx is None:
                return False
            ms = job["maps"][idx]
            try:
                proc = self._spawn_map(job, ms)
            except Exception as e:
                ms["status"] = "failed"
                ms["error"] = "启动 rclone 失败: %s" % e
                ms["started_at"] = int(time.time())
                ms["ended_at"] = now_ts()
                self._log("mapping %s spawn failed: %r" % (ms["id"], e))
                continue
            with self.lock:
                job["active"] = idx
                job["proc"] = proc
                job["pgid"] = proc.pid
                ms["proc"] = proc
                ms["pgid"] = proc.pid
                ms["status"] = "running"
                ms["started_at"] = int(time.time())
                ms["rem_files"] = ms["initial_files"]
                ms["rem_bytes"] = ms["initial_bytes"]
                ms["rt_speed"] = 0.0
                ms["errors"] = 0
                ms["transferring"] = []
                ms["last_rc"] = {}
                ms["speed_hist"] = deque()
                ms["last_stats_ts"] = 0.0
                job["last_stats_ts"] = 0.0
            try:
                self.db.meta_set("active_pid", str(proc.pid))
            except sqlite3.Error:
                pass
            self._log("run #%d mapping %d/%d started %s -> %s pid=%d pending=%d files/%d bytes"
                      % (job["run_id"], idx + 1, len(job["maps"]), ms["local"], ms["remote"],
                         proc.pid, ms["initial_files"], ms["initial_bytes"]))
            return True

    # ------------------------------------------------------------------
    # rclone rc 统计
    # ------------------------------------------------------------------
    def _rc_stats(self, job):
        # rclone v1.76 实测：/core/stats 只接受 POST（GET 返回 404 Not Found），
        # 旧版两者皆可 → POST 优先，404/405/400 时回退 GET。
        # 本机回环请求绝不能被环境变量里的 http_proxy 劫持 → 空 ProxyHandler 直连。
        url = "http://127.0.0.1:%d/core/stats" % job["rc_port"]
        tok = base64.b64encode(("%s:%s" % (job["rc_user"], job["rc_pass"])).encode()).decode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for data in (b"{}", None):
            req = urllib.request.Request(url, data=data,
                                         method="POST" if data is not None else "GET")
            req.add_header("Authorization", "Basic " + tok)
            if data is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with opener.open(req, timeout=1.5) as r:
                    return json.loads(r.read().decode("utf-8", "replace"))
            except Exception as e:
                if data is not None and getattr(e, "code", None) in (400, 404, 405):
                    continue
                return None
        return None

    # ------------------------------------------------------------------
    # 日志增量读取 + 解析
    # ------------------------------------------------------------------
    def _read_log_lines(self, job):
        """读取 job 日志新增的完整行。"""
        out = []
        try:
            with open(job["log_path"], "rb") as f:
                f.seek(job["log_pos"])
                data = f.read()
            if not data:
                return out
            job["log_pos"] += len(data)
            buf = job["log_buf"] + data
            parts = buf.split(b"\n")
            job["log_buf"] = parts.pop()  # 最后一段可能不完整
            for raw in parts:
                line = raw.decode("utf-8", "replace").rstrip("\r")
                if line:
                    out.append(line)
        except OSError:
            pass
        return out

    def _handle_log_line(self, job, ms, line):
        if ERROR_MARK in line:
            ms["last_error"] = line.strip()[-400:]
            job["last_error"] = ms["last_error"]
        m = COPY_RE.search(line)
        if not m:
            return
        rel = m.group("path").strip()
        if len(rel) >= 2 and rel[0] in ('"', "'", "`") and rel[-1] == rel[0]:
            rel = rel[1:-1]
        with self.lock:
            if rel in ms["pending"]:
                size = ms["pending"].pop(rel)
                ms["done_files"] += 1
                ms["done_bytes"] += size
                ms["rem_files"] = len(ms["pending"])
                ms["rem_bytes"] = max(0, ms["rem_bytes"] - size)
                self._refresh_job_totals(job)
                try:
                    self.db.mark_synced(ms["id"], rel, size)
                except sqlite3.Error:
                    pass

    # ------------------------------------------------------------------
    # 监控线程
    # ------------------------------------------------------------------
    def _monitor(self, job):
        """依次执行任务里的每条映射（串行：上一条 rclone 退出后才起下一条）。"""
        while True:
            if not self._ensure_active(job):
                break
            idx = job["active"]
            ms = job["maps"][idx]
            proc = ms["proc"]
            while True:
                rc = proc.poll()
                for line in self._read_log_lines(job):
                    self._handle_log_line(job, ms, line)

                t = time.time()
                if rc is None and t - job["last_stats_ts"] >= 1.0:
                    st = self._rc_stats(job)
                    if st:
                        ms["last_rc"] = st
                        tr = st.get("transferring") or []
                        rt = 0.0
                        items = []
                        for it in tr[:20]:
                            try:
                                sp = float(it.get("speedAvg") or it.get("speed") or 0)
                            except (TypeError, ValueError):
                                sp = 0.0
                            rt += sp
                            try:
                                items.append({
                                    "name": str(it.get("name") or ""),
                                    "size": int(it.get("size") or 0),
                                    "bytes": int(it.get("bytes") or 0),
                                    "percentage": float(it.get("percentage") or 0),
                                    "speed": sp,
                                })
                            except (TypeError, ValueError):
                                pass
                        ms["rt_speed"] = rt
                        ms["transferring"] = items
                        try:
                            ms["errors"] = int(st.get("errors") or 0)
                        except (TypeError, ValueError):
                            pass
                        sh = ms["speed_hist"]
                        sh.append((t, rt))
                        while sh and sh[0][0] < t - 45:
                            sh.popleft()
                    else:
                        ms["rt_speed"] = 0.0
                    job["last_stats_ts"] = t
                    job["rt_speed"] = ms["rt_speed"]
                    job["transferring"] = ms["transferring"]
                    job["errors"] = ms["errors"]
                    job["last_rc"] = ms["last_rc"]
                    # 平滑平均速率（45s 窗口，含 0 值以抑制提交等待的虚高）
                    sh = job["speed_hist"]
                    sh.append((t, job["rt_speed"]))
                    while sh and sh[0][0] < t - 45:
                        sh.popleft()
                    if sh:
                        job["avg_speed"] = sum(v for _, v in sh) / len(sh)
                    if job["rem_bytes"] <= 0:
                        job["eta"] = 0.0
                    elif job["avg_speed"] > 1024:
                        job["eta"] = job["rem_bytes"] / job["avg_speed"]
                    else:
                        job["eta"] = None

                if rc is None and t - job["last_sample_ts"] >= 2.0:
                    try:
                        rbytes = float(job["done_bytes"]) + max(
                            0.0,
                            float((ms["last_rc"] or {}).get("bytes") or 0) - float(ms["done_bytes"]),
                        )
                    except (TypeError, ValueError):
                        rbytes = float(job["done_bytes"])
                    try:
                        self.db.sample_add(int(t), job["run_id"], job["rt_speed"], rbytes,
                                           job["rem_bytes"], job["rem_files"])
                        self.db.run_update(job["run_id"], files_done=job["done_files"],
                                           bytes_done=job["done_bytes"])
                    except sqlite3.Error:
                        pass
                    job["last_sample_ts"] = t

                if rc is not None:
                    break
                time.sleep(0.25)

            # 进程已退出：把剩余日志读尽再收尾该映射
            try:
                time.sleep(0.15)
            except Exception:
                pass
            for line in self._read_log_lines(job):
                self._handle_log_line(job, ms, line)
            self._finalize_map(job, ms, rc)
            with self.lock:
                job["active"] = None
                job["proc"] = None
                job["pgid"] = None
                job["rt_speed"] = 0.0
                job["transferring"] = []
                ms["proc"] = None
            try:
                self.db.meta_set("active_pid", "")
            except sqlite3.Error:
                pass
            if job.get("stop_reason") in ("pause", "stop"):
                for mm in job["maps"]:
                    if mm["status"] == "pending":
                        mm["status"] = "skipped"
                break
        self._finalize_run(job)

    # ------------------------------------------------------------------
    # 收尾
    # ------------------------------------------------------------------
    def _finalize_map(self, job, ms, rc):
        stop_reason = job.get("stop_reason")
        status = "failed"
        error = ms.get("last_error") or ""
        # 被主动暂停/停止时，即便 rclone 以 0 退出（视版本而定），只要还有未传文件
        # 就不能算 done（否则会误 reconcile 把未传文件当已同步）。
        if rc == 0 and not (stop_reason in ("pause", "stop") and ms["pending"]):
            status = "done"
        elif stop_reason == "pause":
            status = "paused"
        elif stop_reason == "stop":
            status = "stopped"
        else:
            if not error:
                error = "rclone 退出码 %s" % rc
        if status in ("paused", "stopped") and rc == 0:
            error = ""
        ended = now_ts()
        ms["status"] = status
        ms["exit_code"] = int(rc) if rc is not None else -1
        ms["ended_at"] = ended
        ms["error"] = error
        ms["rt_speed"] = 0.0
        ms["transferring"] = []
        if status == "done":
            ms["rem_files"] = 0
            ms["rem_bytes"] = 0
        else:
            ms["rem_files"] = len(ms["pending"])
            ms["rem_bytes"] = sum(ms["pending"].values())
        self._refresh_job_totals(job)

        if status == "done":
            try:
                self.db.reconcile_synced(ms["id"], ms["snapshot"])
            except sqlite3.Error as e:
                self._log("reconcile failed [%s]: %r" % (ms["id"], e))
            # 重新扫描该映射的本地目录，刷新待传统计（任务期间新到的文件保持待传）
            try:
                self.scan_mapping(ms["id"], ms["local"])
            except Exception as e:
                self._log("post-run scan failed [%s]: %r" % (ms["id"], e))
        elif status == "failed":
            # 失败不 reconcile；已成功复制并打点的文件已在 synced_files 中
            self._pending_cache = (0.0, None)

        dur = ended - int(ms.get("started_at") or job["started_at"])
        self._log("run #%d mapping %s finished status=%s rc=%s dur=%ds done=%d files/%d bytes err=%s"
                  % (job["run_id"], ms["id"], status, rc, int(dur),
                     ms["done_files"], ms["done_bytes"], error[:160]))

    def _finalize_run(self, job):
        run_id = job["run_id"]
        ended = now_ts()
        maps = job["maps"]
        stop_reason = job.get("stop_reason")
        unfinished = [m for m in maps if m["status"] in ("paused", "stopped", "pending", "skipped", "running")]
        if all(m["status"] == "done" for m in maps):
            status = "done"
        elif stop_reason == "pause" and unfinished:
            status = "paused"
        elif stop_reason == "stop" and unfinished:
            status = "stopped"
        else:
            status = "failed"

        error = ""
        if status == "failed":
            parts = []
            for m in maps:
                if m["status"] == "failed":
                    parts.append("%s → %s：%s" % (m["local"], m["remote"], m.get("error") or "失败"))
            if not parts:
                parts.append(job.get("last_error") or "备份失败")
            error = "；".join(parts)[:1000]

        exit_code = 0 if status == "done" else -1
        for m in maps:
            if m.get("exit_code") not in (None, 0):
                exit_code = m["exit_code"]
                break

        detail = []
        for m in maps:
            detail.append({
                "id": m["id"], "local": m["local"], "remote": m["remote"],
                "status": m["status"], "files_done": m["done_files"], "bytes_done": m["done_bytes"],
                "files_total": m["initial_files"], "bytes_total": m["initial_bytes"],
                "exit_code": m.get("exit_code"), "error": m.get("error") or "",
                "started_at": m.get("started_at"), "ended_at": m.get("ended_at"),
            })

        try:
            self.db.run_update(
                run_id, ended_at=ended, status=status,
                files_done=job["done_files"], bytes_done=job["done_bytes"],
                exit_code=exit_code, error=error, detail=detail,
            )
        except sqlite3.Error:
            pass

        # 今日任务完成标记（interrupted 除外 → 重启后可自动补跑）
        if status in ("done", "failed", "paused", "stopped"):
            try:
                self.db.meta_set("last_auto_date", cst_date())
            except sqlite3.Error:
                pass

        try:
            self.db.meta_set("active_pid", "")
            self.db.meta_set("active_run", "")
        except sqlite3.Error:
            pass

        with self.lock:
            job["finished"] = True
            job["finished_at"] = ended
            job["final_status"] = status
            if self.job is job:
                self.job = None
            if status == "paused":
                self.state = "paused"
                try:
                    self.db.meta_set("paused", "1")
                except sqlite3.Error:
                    pass
            else:
                self.state = "idle"
                try:
                    self.db.meta_set("paused", "0")
                except sqlite3.Error:
                    pass
        self._pending_cache = (0.0, None)

        dur = ended - job["started_at"]
        self._log("run #%d finished status=%s exit=%s dur=%ds maps=%d done=%d files/%d bytes err=%s"
                  % (run_id, status, exit_code, int(dur), len(maps),
                     job["done_files"], job["done_bytes"], error[:200]))

        # 通知
        if status == "done":
            if self.cfg.get("notify_success"):
                try:
                    total_local = self.local_summary()["files"]
                except Exception:
                    total_local = 0
                self._notify(
                    "✅ Fn资料云备份完成\n本次上传：%s（%s 个文件 / %d 个目录）\n耗时：%s\n累计已完成：%s 个文件"
                    % (human_bytes(job["done_bytes"]), format_int(job["done_files"]),
                       len(maps), human_duration(dur), format_int(total_local))
                )
        elif status == "failed":
            tail = ""
            try:
                tail = "\n".join(self.tail_log(8))
            except Exception:
                pass
            self._notify(
                "❌ Fn资料云备份失败\n%s\n已传：%s / %s 个文件\n耗时：%s\n%s"
                % (error[:400], format_int(job["done_files"]), format_int(job["initial_files"]),
                   human_duration(dur), tail[-600:])
            )

    def _notify(self, text):
        hook = (self.cfg.get("notify_webhook") or "").strip()
        if not hook:
            self._log("notify skipped (no webhook)")
            return
        try:
            data = json.dumps({"msgtype": "text", "text": {"content": text}},
                              ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(hook, data=data,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                r.read()
            self._log("notify sent")
        except Exception as e:
            self._log("notify failed: %r" % (e,))

    # ------------------------------------------------------------------
    # 暂停 / 停止
    # ------------------------------------------------------------------
    def pause(self):
        return self._abort("pause")

    def stop_job(self):
        with self.lock:
            job = self.job
        if job is None or job.get("finished"):
            if self.state == "paused":
                with self.lock:
                    self.state = "idle"
                self.db.meta_set("paused", "0")
            return {"ok": True, "state": self.state}
        return self._abort("stop")

    def _abort(self, reason):
        with self.lock:
            job = self.job
            if job is None or job.get("finished"):
                if reason == "stop" and self.state == "paused":
                    self.state = "idle"
                    self.db.meta_set("paused", "0")
                return {"ok": True, "state": self.state}
            job["stop_reason"] = reason
            proc = job.get("proc")
            pgid = job.get("pgid")
        if proc is None:
            # 映射切换瞬间尚无活动进程：等待 monitor 线程自行收尾
            self._wait_finished(job, 5)
            return {"ok": True, "state": self.state}
        self._log("abort requested reason=%s pid=%s" % (reason, proc.pid))
        self._signal_group(pgid, signal.SIGINT)
        if not self._wait_finished(job, 15):
            self._signal_group(pgid, signal.SIGTERM)
            if not self._wait_finished(job, 5):
                self._signal_group(pgid, signal.SIGKILL)
                self._wait_finished(job, 3)
        return {"ok": True, "state": self.state}

    def _wait_finished(self, job, secs):
        deadline = time.time() + secs
        while time.time() < deadline:
            if job.get("finished"):
                return True
            time.sleep(0.15)
        return bool(job.get("finished"))

    def _signal_group(self, pgid, sig):
        try:
            os.killpg(pgid, sig)
        except Exception:
            try:
                os.kill(pgid, sig)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 调度
    # ------------------------------------------------------------------
    def _scheduler_loop(self):
        while not self._stop_evt.wait(SCHEDULER_TICK):
            try:
                self._scheduler_tick()
            except Exception as e:
                self._log("scheduler error: %r" % (e,))

    def _scheduler_tick(self):
        cfg = self.cfg
        if not cfg.get("schedule_enabled", True):
            return
        if self.state == "paused":
            return
        with self.lock:
            if self.job is not None and not self.job.get("finished"):
                return
        if not self._enabled_mappings():
            # 首次使用尚未配置映射：跳过定时，避免每天失败通知；配置保存后当天即可触发
            return
        st = str(cfg.get("schedule_time") or "03:00")
        if cst_hhmm() < st:
            return
        today = cst_date()
        if self.db.meta_get("last_auto_date") == today:
            return
        self._log("schedule trigger: today=%s >= %s" % (today, st))
        try:
            self.db.meta_set("last_auto_date", today)
            self.start("schedule")
        except Exception as e:
            self._log("schedule start failed: %r" % (e,))
            self._notify("❌ Fn资料云备份定时任务启动失败：%s" % e)

    def next_run_ts(self):
        cfg = self.cfg
        if not cfg.get("schedule_enabled", True) or self.state == "paused":
            return None
        if not self._enabled_mappings():
            return None
        st = str(cfg.get("schedule_time") or "03:00")
        try:
            hh, mm = [int(x) for x in st.split(":")]
        except ValueError:
            hh, mm = 3, 0
        t = time.time()
        # 当前 CST 日期的起点
        day0 = (int(t + 8 * 3600) // 86400) * 86400 - 8 * 3600
        cand = day0 + hh * 3600 + mm * 60
        if cand <= t or self.db.meta_get("last_auto_date") == cst_date(t):
            cand += 86400
        return int(cand)

    # ------------------------------------------------------------------
    # 查询辅助
    # ------------------------------------------------------------------
    def tail_log(self, lines=80, max_bytes=96 * 1024):
        with self.lock:
            job = self.job
            path = job["log_path"] if job else None
        if not path:
            runs = self.db.runs_recent(1)
            if runs:
                # 找最近一次 run 的日志：目录内最新的 backup-*.log
                try:
                    cands = [os.path.join(self.log_dir, f) for f in os.listdir(self.log_dir)
                             if f.startswith("backup-") and f.endswith(".log")]
                    if cands:
                        path = max(cands, key=lambda p: os.path.getmtime(p))
                except OSError:
                    path = None
        if not path or not os.path.isfile(path):
            return []
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                if size > max_bytes:
                    f.seek(size - max_bytes)
                    data = f.read()
                    data = data.split(b"\n", 1)[-1]
                else:
                    data = f.read()
            out = data.decode("utf-8", "replace").splitlines()
            return out[-int(lines):]
        except OSError:
            return []

    @staticmethod
    def _map_percent(ms):
        if ms["status"] == "done":
            return 100.0
        if ms["status"] in ("failed", "skipped") and ms["initial_bytes"] == 0:
            return 0.0
        if ms["initial_bytes"] > 0:
            pct = 100.0 * (ms["initial_bytes"] - ms["rem_bytes"]) / ms["initial_bytes"]
        elif ms["initial_files"] == 0:
            pct = 100.0 if ms["status"] in ("done", "running") else 0.0
        else:
            pct = 0.0
        try:
            rbytes = float((ms.get("last_rc") or {}).get("bytes") or 0)
        except (TypeError, ValueError):
            rbytes = 0.0
        if rbytes > 0 and ms["initial_bytes"] > 0 and (ms["rem_files"] > 0 or ms["rem_bytes"] > 0):
            pct = max(pct, min(99.0, 100.0 * rbytes / ms["initial_bytes"]))
        return max(0.0, min(100.0, pct))

    # ------------------------------------------------------------------
    # 目录浏览（本地 / 云端）
    # ------------------------------------------------------------------
    def browse_local(self, path):
        roots = [d for d in ("/vol1", "/vol2", "/vol3") if os.path.isdir(d)]
        p = (path or "").strip()
        if not p:
            p = "/"
        if not p.startswith("/"):
            return {"ok": False, "error": "路径必须是绝对路径", "path": p, "dirs": [], "roots": roots}
        p = os.path.normpath(p)
        if not os.path.isdir(p):
            return {"ok": False, "error": "目录不存在: %s" % p, "path": p, "dirs": [], "roots": roots}
        dirs = []
        try:
            with os.scandir(p) as it:
                for ent in it:
                    if ent.name.startswith("."):
                        continue
                    try:
                        if ent.is_dir(follow_symlinks=True):
                            dirs.append({"name": ent.name, "path": os.path.join(p, ent.name)})
                    except OSError:
                        continue
        except PermissionError:
            return {"ok": False, "error": "无权限读取目录: %s" % p, "path": p, "dirs": [], "roots": roots}
        except OSError as e:
            return {"ok": False, "error": "读取目录失败: %s" % e, "path": p, "dirs": [], "roots": roots}
        dirs.sort(key=lambda d: d["name"].lower())
        truncated = len(dirs) > 500
        dirs = dirs[:500]
        parent = os.path.dirname(p.rstrip("/")) or "/"
        if p == "/":
            parent = None
        return {"ok": True, "path": p, "parent": parent, "roots": roots,
                "dirs": dirs, "exists": True, "truncated": truncated}

    def _default_remote_root(self):
        for m in (self.cfg.get("mappings") or []):
            r = str(m.get("remote") or "")
            if ":" in r:
                return r.split(":", 1)[0] + ":"
        r = str(self.cfg.get("remote") or "")
        if ":" in r:
            return r.split(":", 1)[0] + ":"
        return ""

    def browse_remote(self, path):
        try:
            rclone = self._rclone_bin()
            conf = self._conf_path()
        except Exception as e:
            return {"ok": False, "error": str(e), "dirs": []}
        p = (path or "").strip()
        if not p:
            p = self._default_remote_root()
            if not p:
                return {"ok": False, "error": "未配置云端 remote", "dirs": []}
        m = re.match(r"^([A-Za-z0-9_.\-]+):(.*)$", p)
        if not m:
            return {"ok": False, "error": "云端路径格式应为 remote:/path", "path": p, "dirs": []}
        name, sub = m.group(1), m.group(2).strip()
        if sub and not sub.startswith("/"):
            sub = "/" + sub
        if sub == "/":
            sub = ""
        elif sub:
            sub = sub.rstrip("/") or "/"
            if sub == "/":
                sub = ""
        target = name + ":" + sub
        t0 = time.time()
        cmd = [rclone, "lsf", target, "--dirs-only", "--config", conf]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 timeout=30, cwd=self.data_dir)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "列举云端目录超时（OpenList/网盘响应慢），请重试", "path": target, "dirs": []}
        except Exception as e:
            return {"ok": False, "error": "列举云端目录失败: %s" % e, "path": target, "dirs": []}
        if res.returncode != 0:
            lines = [x for x in res.stderr.decode("utf-8", "replace").strip().splitlines() if x.strip()]
            msg = lines[-1] if lines else ("rclone 退出码 %s" % res.returncode)
            return {"ok": False, "error": "列举云端目录失败: %s" % msg[:300], "path": target, "dirs": []}
        names = []
        for line in res.stdout.decode("utf-8", "replace").splitlines():
            n = line.strip().rstrip("/")
            if not n or n in (".", ".."):
                continue
            if "/" in n:
                n = n.rsplit("/", 1)[-1]
            names.append(n)
        dirs = []
        for n in sorted(set(names), key=lambda x: x.lower()):
            child = (name + ":" + sub + "/" + n) if sub else (name + ":/" + n)
            dirs.append({"name": n, "path": child})
        parent = None
        if sub:
            tmp = sub.strip("/")
            if "/" in tmp:
                par = tmp.rsplit("/", 1)[0]
                parent = name + ":/" + par
            else:
                parent = name + ":"
        return {"ok": True, "path": target, "parent": parent, "roots": [name + ":"],
                "dirs": dirs, "elapsed": round(time.time() - t0, 2)}

    def status(self):
        cfg = self.cfg
        with self.lock:
            job = self.job
            state = self.state
        is_job = bool(job and not job.get("finished"))
        cfg_maps = cfg.get("mappings") or []
        try:
            local = self.local_summary()
        except Exception:
            local = {"files": 0, "bytes": 0, "scan_ts": 0}
        if is_job:
            pending = {"files": job["rem_files"], "bytes": job["rem_bytes"], "maps": {}}
        else:
            try:
                pending = self.pending()
            except sqlite3.Error:
                pending = {"files": 0, "bytes": 0, "maps": {}}
        pmaps = pending.get("maps") or {}
        try:
            lstats = self.db.local_stats_by_mapping()
        except sqlite3.Error:
            lstats = {}
        job_maps = {}
        if is_job:
            for ms in job["maps"]:
                job_maps[ms["id"]] = ms

        mappings_view = []
        first_enabled = None
        for m in cfg_maps:
            mid = m["id"]
            en = bool(m.get("enabled", True))
            mv = {
                "id": mid, "local": m["local"], "remote": m["remote"], "enabled": en,
                "exists": bool(m.get("local") and os.path.isdir(m["local"])),
                "local_files": int((lstats.get(mid) or {}).get("files") or 0),
                "local_bytes": int((lstats.get(mid) or {}).get("bytes") or 0),
                "status": "disabled" if not en else "idle",
                "initial_files": 0, "initial_bytes": 0,
                "done_files": 0, "done_bytes": 0,
                "remaining_files": 0, "remaining_bytes": 0,
                "percent": 0.0, "rt_speed": 0.0, "errors": 0,
                "error": "", "transferring": [], "active": False,
            }
            if en and first_enabled is None:
                first_enabled = m
            ms = job_maps.get(mid)
            if ms is not None:
                mv["status"] = ms["status"]
                mv["initial_files"] = ms["initial_files"]
                mv["initial_bytes"] = ms["initial_bytes"]
                mv["done_files"] = ms["done_files"]
                mv["done_bytes"] = ms["done_bytes"]
                mv["remaining_files"] = ms["rem_files"]
                mv["remaining_bytes"] = ms["rem_bytes"]
                mv["rt_speed"] = round(ms["rt_speed"], 1)
                mv["errors"] = ms["errors"]
                mv["error"] = ms.get("error") or ms.get("last_error") or ""
                mv["transferring"] = ms["transferring"][:8]
                mv["percent"] = round(self._map_percent(ms), 2)
                mv["active"] = (job.get("active") is not None
                                and job["maps"][job["active"]]["id"] == mid)
            elif en:
                pm = pmaps.get(mid) or {"files": 0, "bytes": 0}
                mv["remaining_files"] = pm["files"]
                mv["remaining_bytes"] = pm["bytes"]
                mv["percent"] = 100.0 if pm["files"] == 0 else 0.0
            mappings_view.append(mv)

        jd = None
        if is_job:
            t = time.time()
            pct = 0.0
            if job["initial_bytes"] > 0:
                pct = max(0.0, min(100.0, 100.0 * (job["initial_bytes"] - job["rem_bytes"]) / job["initial_bytes"]))
            elif job["initial_files"] == 0:
                pct = 100.0
            # 正在传大文件时：用当前映射 rclone 已传字节平滑进度（未全部完成前最多 99%）
            active_ms = None
            try:
                if job.get("active") is not None:
                    active_ms = job["maps"][job["active"]]
                done_est = float(job["done_bytes"])
                if active_ms is not None:
                    rbytes = float((active_ms.get("last_rc") or {}).get("bytes") or 0)
                    done_est = (float(job["done_bytes"]) - float(active_ms["done_bytes"])
                                + max(float(active_ms["done_bytes"]), rbytes))
            except Exception:
                done_est = float(job["done_bytes"])
            if done_est > 0 and job["initial_bytes"] > 0 and (job["rem_files"] > 0 or job["rem_bytes"] > 0):
                pct = max(pct, min(99.0, 100.0 * done_est / job["initial_bytes"]))
            if job["rem_files"] == 0 and job["rem_bytes"] == 0:
                pct = 100.0
            active_id = active_ms["id"] if active_ms is not None else None
            jd = {
                "run_id": job["run_id"],
                "trigger": job["trigger"],
                "started_at": int(job["started_at"]),
                "elapsed": round(t - job["started_at"], 1),
                "initial_files": job["initial_files"],
                "initial_bytes": job["initial_bytes"],
                "done_files": job["done_files"],
                "done_bytes": job["done_bytes"],
                "remaining_files": job["rem_files"],
                "remaining_bytes": job["rem_bytes"],
                "percent": round(pct, 2),
                "rt_speed": round(job["rt_speed"], 1),
                "avg_speed": round(job["avg_speed"], 1),
                "eta": (round(job["eta"], 1) if job["eta"] is not None else None),
                "errors": job["errors"],
                "transferring": job["transferring"][:12],
                "rclone_bytes": (job["last_rc"] or {}).get("bytes"),
                "rclone_total": (job["last_rc"] or {}).get("totalBytes"),
                "stop_reason": job["stop_reason"],
                "active_id": active_id,
                "mapping_count": len(job["maps"]),
                "done_mappings": sum(1 for m in job["maps"] if m["status"] == "done"),
            }
        runs = self.db.runs_recent(12)
        # last_run 用最近一条已结束的记录
        last_run = None
        for r in runs:
            if r["status"] != "running":
                last_run = r
                break
        try:
            legacy = self.legacy_status()
        except Exception:
            legacy = {"available": False, "name": "", "running": False}
        src = first_enabled["local"] if first_enabled else ""
        return {
            "ok": True,
            "version": APP_VERSION,
            "state": state,
            "now": int(time.time()),
            "source": {"path": src, "exists": bool(src and os.path.isdir(src))},
            "local": {"files": local["files"], "bytes": local["bytes"], "scan_ts": local["scan_ts"]},
            "pending": {"files": pending["files"], "bytes": pending["bytes"]},
            "mappings": mappings_view,
            "job": jd,
            "runs": runs,
            "last_run": last_run,
            "config": self.public_config(),
            "schedule": {
                "enabled": bool(cfg.get("schedule_enabled", True)),
                "time": cfg.get("schedule_time", "03:00"),
                "next_run": self.next_run_ts(),
                "last_auto_date": self.db.meta_get("last_auto_date", ""),
            },
            "legacy": legacy,
            "env": self.env_status(),
            "data_dir": self.data_dir,
        }

    def trend(self, minutes=30, run_id=None, max_points=400):
        now = time.time()
        minutes = max(1, min(24 * 60, int(minutes)))
        since = int(now - minutes * 60)
        rows = self.db.samples_since(since, run_id)
        n = len(rows)
        if n > max_points:
            step = n / float(max_points)
            picked = []
            i = 0.0
            while int(i) < n:
                seg = rows[int(i):min(n, int(i) + max(1, int(step)))]
                if seg:
                    ts = seg[len(seg) // 2][0]
                    sp = sum(r[1] for r in seg) / len(seg)
                    picked.append((ts, round(sp, 1)))
                i += step
            rows_out = picked
        else:
            rows_out = [(r[0], round(r[1], 1)) for r in rows]
        return {"ok": True, "minutes": minutes, "now": int(now),
                "points": [[ts, sp] for ts, sp in rows_out]}

    # ------------------------------------------------------------------
    # 退出
    # ------------------------------------------------------------------
    def shutdown(self):
        self._stop_evt.set()
        with self.lock:
            job = self.job
        if job and not job.get("finished"):
            self._abort("stop")
            # 应用被停止/系统关机：标记 interrupted，允许下次启动自动补跑
            try:
                detail = []
                for m in job.get("maps") or []:
                    detail.append({
                        "id": m["id"], "local": m["local"], "remote": m["remote"],
                        "status": "interrupted" if m["status"] in ("running", "paused", "stopped") else m["status"],
                        "files_done": m["done_files"], "bytes_done": m["done_bytes"],
                        "files_total": m["initial_files"], "bytes_total": m["initial_bytes"],
                        "exit_code": m.get("exit_code"), "error": m.get("error") or "",
                    })
                self.db.run_update(job["run_id"], status="interrupted", ended_at=now_ts(),
                                   error="应用停止", detail=detail)
                self.db.meta_set("last_auto_date", "")
            except sqlite3.Error:
                pass


def format_int(n):
    try:
        return "{:,}".format(int(n))
    except Exception:
        return str(n)


def human_bytes(n):
    try:
        n = float(n)
    except Exception:
        return "-"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024.0 or unit == "TiB":
            return ("%.2f %s" if unit != "B" else "%.0f %s") % (n, unit)
        n /= 1024.0
    return "-"


def human_duration(sec):
    try:
        sec = int(sec)
    except Exception:
        return "-"
    if sec < 60:
        return "%d 秒" % sec
    m, s = divmod(sec, 60)
    if m < 60:
        return "%d 分 %d 秒" % (m, s)
    h, m = divmod(m, 60)
    if h < 24:
        return "%d 小时 %d 分" % (h, m)
    d, h = divmod(h, 24)
    return "%d 天 %d 小时" % (d, h)


# --------------------------------------------------------------------------
# FnHub 融合适配层（v1.2.72 新增）
#
# 与原版 Handler.do_GET / do_POST 的分派一一对应（去掉 /api/update/*）：
#   GET  /ping /status /trend /log /browse/local /browse/remote
#   POST /start /pause /stop /settings /scan
# 返回 (http_code, payload_dict)；分派器（fnhub_server.py）负责写出 JSON。
# --------------------------------------------------------------------------
def _share_root():
    """FnHub 数据共享根目录（与 fnhub_server._default_log_path 同口径，不硬编码 /vol1）。"""
    for cand in ("/var/apps/fnhub/shares/fnhub",
                 "/var/apps/fnhub/share/fnhub"):
        if os.path.isdir(cand):
            return cand
    paths = os.environ.get("TRIM_DATA_SHARE_PATHS", "")
    if paths:
        first = paths.split(":")[0]
        if first and os.path.isdir(first):
            return first
    return ""


def _legacy_cloud_backup_dirs():
    """原 FnCloudBackup 数据目录候选（/volN/1000/dockers/rclone-photo-backup）。

    ⚠️ 不硬编码 /vol1：不同设备数据盘可能是 vol2/vol3。只认「确实存着原应用
       配置或清单」的目录（app-config.json / pb.db），避免误命中别的东西。
    """
    out = []
    env = os.environ.get("FNHUB_CLOUD_BACKUP_LEGACY_DIR") or ""
    if env:
        out.append(env)
    for i in range(1, 21):
        out.append("/vol%d/1000/dockers/rclone-photo-backup" % i)
    return out


def default_data_dir():
    """资料云备份的数据目录（配置 / 清单库 / rclone 配置与二进制 / 日志）。

    解析顺序：
      ① 环境变量 FNHUB_CLOUD_BACKUP_DIR（显式覆盖 / 探针测试用）
      ② **存量继承**：原 FnCloudBackup 装在 NAS 上时数据目录在
         /volN/1000/dockers/rclone-photo-backup（含 rclone 84MB、rclone.conf、
         pb.db 清单、app-config.json、已同步进度）—— 存在就沿用，零迁移
      ③ FnHub 数据共享目录 <share>/deskdata/cloud_backup（全新安装）
      ④ FnHub 运行时数据目录 <var>/cloud_backup
    """
    env = (os.environ.get("FNHUB_CLOUD_BACKUP_DIR") or "").strip()
    if env:
        return os.path.abspath(env)
    for d in _legacy_cloud_backup_dirs():
        try:
            if (os.path.isdir(d)
                    and (os.path.isfile(os.path.join(d, "app-config.json"))
                         or os.path.isfile(os.path.join(d, "pb.db")))):
                return os.path.abspath(d)
        except OSError:
            continue
    share = _share_root()
    if share:
        return os.path.abspath(os.path.join(share, "deskdata", "cloud_backup"))
    try:
        from fnhub_paths import data_dir as _fnhub_data_dir
        return os.path.abspath(os.path.join(_fnhub_data_dir(), "cloud_backup"))
    except Exception:
        return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                             "..", "var", "cloud_backup"))


def _parse_json_body(raw):
    """与旧 Handler._read_json 同语义：空体 → {}；超 256KB / 非法 JSON → ValueError。"""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    raw = raw or b""
    if len(raw) > 256 * 1024:
        raise ValueError("请求体过大")
    if not raw.strip():
        return {}
    try:
        obj = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as e:
        raise ValueError("请求体不是合法 JSON：%s" % e)
    if obj is None:
        return {}
    return obj


class CloudBackupService:
    """FnHub 侧的常驻服务门面：持有 BackupManager + API 分派。"""

    def __init__(self, data_dir=None):
        self.data_dir = os.path.abspath(data_dir or default_data_dir())
        os.makedirs(os.path.join(self.data_dir, "logs"), exist_ok=True)
        self.manager = BackupManager(self.data_dir, DEFAULT_PORT, DEFAULT_RC_PORT)

    # -- API 分派（返回 (code, payload_dict)） ---------------------------
    def handle(self, method, subpath, query="", body_raw=b""):
        m = self.manager
        p = (subpath or "/").rstrip("/") or "/"
        qs = parse_qs(query or "")
        method = (method or "GET").upper()
        try:
            if method in ("GET", "HEAD"):
                if p == "/ping":
                    return 200, {"ok": True, "app": APP_NAME, "version": APP_VERSION}
                if p == "/status":
                    return 200, m.status()
                if p == "/trend":
                    minutes = int((qs.get("minutes") or ["30"])[0])
                    rid = qs.get("run_id")
                    rid_i = int(rid[0]) if rid and rid[0] not in ("", "all", "0") else None
                    return 200, m.trend(minutes=minutes, run_id=rid_i)
                if p == "/log":
                    lines = int((qs.get("lines") or ["80"])[0])
                    lines = max(1, min(400, lines))
                    return 200, {"ok": True, "lines": m.tail_log(lines)}
                if p == "/browse/local":
                    return 200, m.browse_local((qs.get("path") or [""])[0])
                if p == "/browse/remote":
                    return 200, m.browse_remote((qs.get("path") or [""])[0])
                return 404, {"ok": False, "error": "not found"}
            if method == "POST":
                body = _parse_json_body(body_raw)
                if not isinstance(body, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                if p == "/start":
                    return 200, m.start("manual")
                if p == "/pause":
                    return 200, m.pause()
                if p == "/stop":
                    return 200, m.stop_job()
                if p == "/settings":
                    cfg = m.update_settings(body)
                    return 200, {"ok": True, "config": cfg}
                if p == "/scan":
                    with m.lock:
                        if m.job is not None and not m.job.get("finished"):
                            return 409, {"ok": False, "error": "任务运行中，暂不能重新扫描"}
                    return 200, {"ok": True, "local": m.scan()}
                return 404, {"ok": False, "error": "not found"}
            return 405, {"ok": False, "error": "不支持的请求方法"}
        except ValueError as e:
            return 400, {"ok": False, "error": str(e)}
        except RuntimeError as e:
            return 500, {"ok": False, "error": str(e)}
        except Exception as e:
            return 500, {"ok": False, "error": "服务端错误: %s" % e}

    def shutdown(self):
        return self.manager.shutdown()


# 模块级单例（fnhub_server 启动时 init_service()；测试可重置 _SERVICE = None）
_SERVICE = None
_SERVICE_ERR = ""
_SERVICE_LOCK = threading.Lock()


def init_service(data_dir=None):
    """幂等初始化：成功返回 CloudBackupService，失败返回 None（错误见 service_error()）。"""
    global _SERVICE, _SERVICE_ERR
    with _SERVICE_LOCK:
        if _SERVICE is not None:
            return _SERVICE
        try:
            _SERVICE = CloudBackupService(data_dir)
            _SERVICE_ERR = ""
        except Exception as e:  # pragma: no cover
            _SERVICE_ERR = "%s: %s" % (type(e).__name__, e)
            _SERVICE = None
        return _SERVICE


def get_service():
    if _SERVICE is not None:
        return _SERVICE
    return init_service()


def service_error():
    return _SERVICE_ERR


def shutdown():
    """主服务退出时调用：中止 rclone / 标记 interrupted / 让调度线程退出。"""
    global _SERVICE
    with _SERVICE_LOCK:
        svc = _SERVICE
    if svc is not None:
        try:
            svc.shutdown()
        except Exception:
            pass


def api_handle(method, subpath, query="", body_raw=b""):
    """供 fnhub_server 调用：返回 (code, dict)；服务不可用时 503。"""
    svc = get_service()
    if svc is None:
        return 503, {"ok": False,
                     "error": "资料云备份服务不可用：%s" % (_SERVICE_ERR or "未知原因")}
    return svc.handle(method, subpath, query, body_raw)
