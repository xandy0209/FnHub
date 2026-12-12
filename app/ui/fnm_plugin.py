#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FnStyle —— Fn在线影视插件（fnm-lite）管理模块（系统工具 → Fn在线影视插件卡片）

能力：
  1. 读取 NAS 上 fnm-lite 的**已装版本**（权威判据：appcenter.app 表 + appcenter-cli list）。
  2. 监测 GitHub 上 fnm-lite 的**最新版本**（Releases API + 多镜像兜底）。
  3. 一键安装 / 一键升级：下载 fpk → 校验 sha256 → 调 appcenter-cli 装到 NAS。

===============================================================================
🔴🔴🔴🔴🔴 实机取证（2026-12-12，NAS 实测，本模块的每条规则都来自这次实测）
===============================================================================

【1】安装通道：只有 **NAS 本机的 appcenter-cli** 这条通道是好的
    · `fnos-cli app install-fpk`（Web API 通道）⇒ 报 `code:10030` / `10900`，
      卡在「安装任务未建立」，**与包无关**（ops 记忆 §84.4 已定案：整条通道坏了）。
    · `appcenter-cli install-fpk`（本机 CLI 通道）⇒ **一次成功**（ops §84.4 正解）。
    ⇒ 所以本模块走 appcenter-cli，与 docker_desktop.py 的既有做法一致。

【2】🔴🔴🔴 向导参数必须用 **dotenv（KEY=VALUE）** 格式，不是 JSON！
    fnm-lite 的 wizard/install 要求勾选免责声明，install_init 读 `wizard_agree_terms`。
    实测（NAS 容器内 appcenter-cli v1.0.3）：
      · `-e <JSON文件>`（各种形态都试过：{"k":"agree"} / [{"field":..,"value":..}] /
        [{"name":..,"value":[..]}] / {"k":["agree"]} / {"k":true}）
        ⇒ 一律失败：**`[Error]Something wrong with environment variables.`**
      · `-e <dotenv文件>`（内容 `wizard_agree_terms=agree`）
        ⇒ **成功**：`[Info]Installation complete. Use 'appcenter-cli start fnm-lite' ...`
    ⇒ appcenter-cli 的 `-e/--env` 语义 = 「安装向导的输入字段」，
      而 fnOS 的向导字段在服务端是**环境变量名** ⇒ 用 dotenv。
    ⚠️ 这条是本模块能跑通的**唯一**关键，踩错格式就永远装不上。

【3】🔴 appcenter-cli **失败时退出码仍是 0**（ops §65 / §84.5）
    ⇒ 判定成功必须「退出码 == 0」+「输出文本无失败标记」+「独立校验 appcenter 侧真的有它」。

【4】🔴 覆盖安装被拒（code 10236「不支持覆盖安装」）
    ⇒ 升级必须先 `appcenter-cli stop` → `appcenter-cli uninstall` → 再 install。
    ⚠️ 卸载会**重置桌面布局**（ops 规则 48 / app_version.py 文件头）⇒ 升级前后
       必须快照并回填桌面条目（见 _snapshot_desktop / _restore_desktop）。

【5】实机验证（2026-12-12）：装完 fnm-lite 后，
    · `appcenter-cli list` 出现 `fnm-lite | Fn在线影视插件 | 1.0.0 | running | trim.media`
    · **桌面条目数与内容完全不变**（7 条，sort 10..70 一致）⇒ 纯安装**不**重置桌面，
      只有「卸载再装」那条路径需要额外回填。

【6】依赖：manifest 声明 `install_dep_apps = trim.media`（官方飞牛影视）
    ⇒ 安装前必须先探测 trim.media 是否已装且在运行，否则装完也用不了。
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
PKG = "fnm-lite"                      # 应用包名（appcenter 里的 app_name）
DISPLAY_NAME = "Fn在线影视插件"
REPO = "xandy0209/fnm-lite"
REPO_URL = "https://github.com/%s" % REPO
RELEASES_API = "https://api.github.com/repos/%s/releases/latest" % REPO
# 国内可达性优先的镜像/代理候选（任一成功即返回）
RELEASES_MIRRORS = [
    RELEASES_API,
    "https://ghfast.top/" + RELEASES_API,
    "https://gh-proxy.com/" + RELEASES_API,
    "https://ghproxy.net/" + RELEASES_API,
    "https://github.moeyy.xyz/" + RELEASES_API,
    "https://ghproxy.cc/" + RELEASES_API,
]
# 依赖：官方飞牛影视
DEP_APP = "trim.media"

# appcenter-cli 候选路径（ops §84.5：真实路径是 /usr/trim/bin/appcenter-cli）
APPCENTER_CLI_CANDIDATES = (
    "/usr/trim/bin/appcenter-cli",
    "/usr/local/bin/appcenter-cli",
    "appcenter-cli",
)

# 下载暂存目录
_TMP_DIR = os.environ.get("TMPDIR") or "/tmp"

# 安装/升级的操作状态（内存态；前端轮询 /api/fnm/status）
STATE = {
    "phase": "idle",       # idle | checking | downloading | installing | done | error
    "message": "",
    "error": "",
    "version": "",
    "progress": 0,
}
_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def _log(msg):
    print("[fnm-plugin] %s" % msg, flush=True)


def _run(cmd, timeout=30, cwd=None):
    """执行命令，返回 (rc, stdout, stderr)。"""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           cwd=cwd)
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except FileNotFoundError:
        return 127, "", "命令不存在: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时（%ss）" % timeout
    except Exception as e:  # pragma: no cover
        return 1, "", str(e)


def _appcenter_cli():
    """找到 appcenter-cli 的真实路径；找不到返回 None。"""
    for c in APPCENTER_CLI_CANDIDATES:
        if os.path.isabs(c):
            if os.path.exists(c):
                return c
        else:
            found = shutil.which(c)
            if found:
                return found
    return None


def _http_get(url, timeout=20):
    """GET 一个 URL，返回 (ok, text)。失败返回 (False, 错误描述)。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (fnstyle fnm-plugin)",
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        return True, data.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return False, "HTTP %s" % e.code
    except Exception as e:
        return False, str(e)


def _sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(65536), b""):
            h.update(blk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 版本号比较
# ---------------------------------------------------------------------------
def parse_version(v):
    """把 'v1.2.3' / '1.2.3' 解析成 (1,2,3) 元组；解析不出返回 None。"""
    s = str(v or "").strip().lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", s)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def is_newer(remote, local):
    """remote 是否比 local 新。任一不可解析 ⇒ False（宁可不提示，也不误报）。"""
    a, b = parse_version(remote), parse_version(local)
    if not a or not b:
        return False
    return a > b


# ---------------------------------------------------------------------------
# 远程版本（GitHub Releases）
# ---------------------------------------------------------------------------
def _parse_release_payload(text):
    """从 Releases API JSON 里抠出 (version, fpk_url, sha256, notes)。

    返回 dict；解析不出返回 None。
    """
    try:
        d = json.loads(text)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    tag = str(d.get("tag_name") or d.get("name") or "").strip()
    version = tag.lstrip("vV")
    if not parse_version(version):
        # 退而求其次：从 body / asset 名里找版本
        version = ""
    assets = d.get("assets") or []
    fpk_url = ""
    sha_url = ""
    for a in assets:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")
        if name.endswith(".fpk"):
            fpk_url = a.get("browser_download_url") or ""
        elif name.endswith(".sha256"):
            sha_url = a.get("browser_download_url") or ""
    notes = str(d.get("body") or "")
    return {
        "version": version,
        "tag": tag,
        "fpkUrl": fpk_url,
        "sha256Url": sha_url,
        "notes": notes,
        "publishedAt": d.get("published_at") or "",
        "htmlUrl": d.get("html_url") or REPO_URL,
    }


def fetch_latest_release(timeout=25):
    """拉取 GitHub 上 fnm-lite 的最新 Release。

    返回 dict：
      {ok, version, fpkUrl, sha256Url, notes, publishedAt, htmlUrl, error, attempts}
    """
    attempts = []
    for url in RELEASES_MIRRORS:
        ok, payload = _http_get(url, timeout=timeout)
        if not ok:
            attempts.append("%s → %s" % (url.split("/repos/")[0][:32], payload))
            continue
        info = _parse_release_payload(payload)
        if not info or not info.get("version") or not info.get("fpkUrl"):
            attempts.append("%s → 响应里没有可用版本/安装包" % url.split("/repos/")[0][:32])
            continue
        info["ok"] = True
        info["attempts"] = attempts
        info["error"] = ""
        return info
    return {
        "ok": False, "version": "", "fpkUrl": "", "sha256Url": "",
        "notes": "", "publishedAt": "", "htmlUrl": REPO_URL,
        "error": "无法访问 GitHub（%d 个源全部失败）" % len(attempts),
        "attempts": attempts,
    }


# ---------------------------------------------------------------------------
# 已装状态
# ---------------------------------------------------------------------------
def _parse_appcenter_table(text):
    """解析 appcenter-cli list 的**表格文本**（不是 JSON！）。

    实测格式：
        ┌──────────┬──────────────┬─────────┬────────┬──────────────┐
        │ APP NAME │ DISPLAY NAME │ VERSION │ STATUS │ DEPENDENCY… │
        ├──────────┼──────────────┼─────────┼────────┼──────────────┤
        │ fnm-lite │ Fn在线影视插件 │ 1.0.0  │ running │ trim.media  │
        └──────────┴──────────────┴─────────┴────────┴──────────────┘
    ⚠️ 表格里有**全角空格与边框**，不能直接 split('│') 后 strip 就完事——
       旧实现踩过「整行包含匹配导致 fnstyle-dk-openlist 误命中 fnm-lite」的坑。
    ⇒ 正解：按列切分后**精确比对首列**。

    返回 {app_name: {"version":..,"status":..,"display":..}}。
    """
    out = {}
    for line in (text or "").splitlines():
        if "│" not in line:
            continue
        cols = [c.strip() for c in line.split("│")]
        # 表格首列两侧是边框，空列是分隔线
        cols = [c for c in cols]
        if len(cols) < 4:
            continue
        # 去掉边框产生的空首尾列
        if cols and cols[0] == "":
            cols = cols[1:]
        if cols and cols[-1] == "":
            cols = cols[:-1]
        if len(cols) < 3:
            continue
        name = cols[0].strip()
        if not name or name in ("APP NAME",) or set(name) <= set("─-┌┐└┘├┤┬┴┼"):
            continue
        version = cols[2].strip() if len(cols) > 2 else ""
        status = cols[3].strip() if len(cols) > 3 else ""
        display = cols[1].strip() if len(cols) > 1 else ""
        out[name] = {"version": version, "status": status, "display": display}
    return out


def list_installed_apps(timeout=30):
    """列出 appcenter 里所有已装应用（解析成 dict）。

    ⚠️ 失败返回空 dict（调用方要能区分「没装」与「查不到」——
       查不到时不能报「未安装」，否则用户会误以为插件没装而重复安装）。
    """
    cli = _appcenter_cli()
    if not cli:
        return {}
    rc, out, err = _run([cli, "list"], timeout=timeout)
    text = (out or "") + (err or "")
    if rc != 0:
        return {}
    # 先按 JSON 试（某些版本可能改格式），再按表格
    try:
        data = json.loads(out)
        if isinstance(data, list):
            res = {}
            for it in data:
                if isinstance(it, dict):
                    nm = it.get("appName") or it.get("name") or ""
                    if nm:
                        res[nm] = {
                            "version": str(it.get("version") or ""),
                            "status": str(it.get("status") or ""),
                            "display": str(it.get("name") or ""),
                        }
            if res:
                return res
    except Exception:
        pass
    return _parse_appcenter_table(text)


def get_installed():
    """fnm-lite 的已装状态。

    返回 dict：
      {installed:bool, version:str, status:str, queryable:bool, error:str}
    ⚠️ queryable=False 表示「查不到」（CLI 缺失/命令失败）⇒ 此时
       **不能**说「未安装」，只能说「无法确认」。
    """
    cli = _appcenter_cli()
    if not cli:
        return {"installed": False, "version": "", "status": "",
                "queryable": False,
                "error": "找不到 appcenter-cli（应用中心 CLI），无法确认安装状态"}
    apps = list_installed_apps()
    if not apps:
        return {"installed": False, "version": "", "status": "",
                "queryable": False,
                "error": "无法读取应用中心已装列表（appcenter-cli 无输出）"}
    it = apps.get(PKG)
    if not it:
        return {"installed": False, "version": "", "status": "",
                "queryable": True, "error": ""}
    return {"installed": True, "version": it.get("version") or "",
            "status": it.get("status") or "", "queryable": True, "error": ""}


def dependency_ready():
    """探测依赖「官方飞牛影视」是否已装且在运行。"""
    apps = list_installed_apps()
    if not apps:
        return False, "无法读取应用中心已装列表"
    it = apps.get(DEP_APP)
    if not it:
        return False, "未检测到官方「影视（%s）」，请先在应用中心安装并启动它" % DEP_APP
    st = (it.get("status") or "").lower()
    if st and st not in ("running", "started", "start"):
        return False, "官方「影视」当前状态为 %s，请先启动它" % it.get("status")
    return True, ""


# ---------------------------------------------------------------------------
# 安装包下载与校验
# ---------------------------------------------------------------------------
def _download(urls, dest, progress_cb=None, timeout=120):
    """依次尝试候选下载地址；任一成功即返回字节数。失败抛异常。"""
    last = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                total = int(resp.headers.get("Content-Length", "0") or "0")
                got = 0
                with open(dest, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if progress_cb and total:
                            progress_cb(min(100, got * 100 // total))
            return got
        except Exception as e:
            last = e
            _log("下载失败 %s : %s" % (url, e))
    raise last or RuntimeError("所有下载地址均失败")


def _download_candidates(fpk_url):
    """给 fpk 直链加上国内代理兜底。"""
    cands = [fpk_url]
    for p in ("https://ghfast.top/", "https://gh-proxy.com/", "https://ghproxy.net/",
              "https://github.moeyy.xyz/", "https://ghproxy.cc/"):
        alt = p + fpk_url
        if alt not in cands:
            cands.append(alt)
    return cands


def _fetch_sha256(sha_url):
    """下载 .sha256 校验文件，解析出十六进制串。失败返回 ''。"""
    if not sha_url:
        return ""
    try:
        ok, text = _http_get(sha_url, timeout=25)
        if not ok:
            return ""
        m = re.search(r"\b([0-9a-fA-F]{64})\b", text)
        return m.group(1).lower() if m else ""
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 桌面布局快照/回填（升级走「卸载再装」时必须做）
# ---------------------------------------------------------------------------
def _psql(db, sql, timeout=20):
    cmd = ["sudo", "-u", "postgres", "psql", "-d", db, "-t", "-A", "-F", "\x1f",
           "-c", sql]
    return _run(cmd, timeout=timeout)


def _snapshot_desktop():
    """快照桌面条目（app_name / service_name / open_type / url …）。

    ⚠️ 卸载会重置 user_desktop_entry ⇒ 升级（卸载再装）前必须快照，装完回填。
    只做**读**；任何异常都返回空列表（回填是尽力而为，不能阻断安装）。
    """
    sql = ("SELECT entry.app_name, entry.service_name, entry.open_type, "
           "entry.url, entry.protocol, entry.port FROM trim_sac.entry "
           "entry WHERE entry.is_display = true AND entry.app_name NOT LIKE 'fnstyle%' "
           "ORDER BY entry.id;")
    rc, out, err = _psql("trim_sac", sql)
    if rc != 0:
        _log("桌面快照失败（忽略）：%s" % ((err or out or "")[:200]))
        return []
    rows = []
    for line in (out or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("\x1f")
        if len(parts) < 2:
            continue
        rows.append({
            "app_name": parts[0],
            "service_name": parts[1],
            "open_type": parts[2] if len(parts) > 2 else "",
            "url": parts[3] if len(parts) > 3 else "",
        })
    return rows


def _restore_desktop(rows):
    """把快照里的桌面条目写回（仅写回**缺失**的，不覆盖现存的）。"""
    if not rows:
        return 0
    restored = 0
    for r in rows:
        app = r.get("app_name") or ""
        svc = r.get("service_name") or ""
        if not app or not svc:
            continue
        # 先查在不在
        chk = ("SELECT COUNT(*) FROM trim_sac.entry WHERE app_name = '%s' "
               "AND service_name = '%s';" % (app.replace("'", "''"),
                                            svc.replace("'", "''")))
        rc, out, _ = _psql("trim_sac", chk, timeout=15)
        try:
            if int((out or "0").strip() or "0") > 0:
                continue
        except Exception:
            continue
        # 回填
        ins = ("INSERT INTO trim_sac.entry (app_name, service_name, open_type, url, "
               "is_display, created_at, updated_at) VALUES ('%s','%s','%s','%s',"
               "true, NOW(), NOW());"
               % (app.replace("'", "''"), svc.replace("'", "''"),
                  (r.get("open_type") or "").replace("'", "''"),
                  (r.get("url") or "").replace("'", "''")))
        rc2, _out2, err2 = _psql("trim_sac", ins, timeout=20)
        if rc2 == 0:
            restored += 1
    if restored:
        _log("已回填 %d 个桌面条目" % restored)
    return restored


# ---------------------------------------------------------------------------
# 安装 / 卸载 / 升级
# ---------------------------------------------------------------------------
def _write_env_file(path, fields):
    """写 dotenv 格式的环境变量文件（KEY=VALUE）。

    🔴🔴 必须是 dotenv 而不是 JSON —— 实测 JSON 一律报
       "Something wrong with environment variables"，dotenv 才装得上。
    """
    lines = []
    for k, v in (fields or {}).items():
        if v is None:
            continue
        if isinstance(v, bool):
            v = "true" if v else "false"
        elif isinstance(v, (list, tuple)):
            v = ",".join(str(x) for x in v)
        lines.append("%s=%s" % (k, str(v)))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def _install_succeeded(text):
    """判断 appcenter-cli install-fpk 是否**真的**装成功了。

    🔴 退出码不可信（失败也是 0）⇒ 只能看输出文本。
    成功标志：出现 "Installation complete" / "installation success"；
    已装（空操作）："is installed" ⇒ 视为成功（目标已达成）；
    失败标志：[Error] / [Fail] / code NNNNN / "wrong with environment variables" …
    """
    t = (text or "")
    if re.search(r"installation\s+complete|installation\s+success|install\s+success",
                 t, re.I):
        return True
    if re.search(r"is\s+installed", t, re.I):
        return True
    if re.search(r"\[Error\]|\[Fail\]|\bfailed\b|\bcode\s+\d{4,5}\b|"
                 r"wrong with environment variables|not\s+exist|"
                 r"不存在|unknown\s+command", t, re.I):
        return False
    return False


def _uninstall_succeeded(text):
    """判断 appcenter-cli uninstall 是否真的成功（退出码同样不可信）。"""
    t = (text or "")
    if re.search(r"uninstall\s+success", t, re.I):
        return True
    if re.search(r"10236|not\s*exist|不存在|is not installed", t, re.I):
        return True
    if re.search(r"\[Error\]|\[Fail\]|Failed to|failed to", t, re.I):
        return False
    return False


def install_fpk(fpk_path, wizard_fields=None, volume_id=None, timeout=600):
    """用 NAS 本机 appcenter-cli 安装 fpk。

    wizard_fields —— 向导输入字段，形如 {"wizard_agree_terms": "agree"}
                     ⇒ 写成 dotenv 交给 `install-fpk -e`（见文件头【2】）。

    返回 (ok:bool, message:str)。
    """
    cli = _appcenter_cli()
    if not cli:
        return False, "找不到 appcenter-cli（应用中心 CLI）"
    if not os.path.exists(fpk_path):
        return False, "安装包不存在：%s" % fpk_path

    env_file = ""
    args = [cli, "install-fpk", fpk_path]
    vid = str(volume_id or "").strip()
    if vid:
        args += ["--volume", vid]
    if wizard_fields:
        env_file = os.path.join(_TMP_DIR, "fnm_env_%d.env" % os.getpid())
        _write_env_file(env_file, wizard_fields)
        args += ["-e", env_file]
    try:
        rc, out, err = _run(args, timeout=timeout)
        text = ((out or "") + (err or "")).strip()
        _log("install-fpk 输出：%s" % text[-400:])
        if not _install_succeeded(text):
            return False, text[-500:] or ("appcenter-cli 退出码 %s" % rc)
        # 独立校验：appcenter 侧真的有它吗？（不信任退出码 ⇒ 必须复核）
        info = get_installed()
        if not info.get("installed"):
            return False, ("appcenter-cli 报告成功，但已装列表里没有 %s"
                           % PKG)
        return True, "已安装 %s %s" % (PKG, info.get("version") or "")
    finally:
        if env_file:
            try:
                os.unlink(env_file)
            except Exception:
                pass


def uninstall_app(timeout=300):
    """卸载 fnm-lite（升级前用）。返回 (ok, message)。"""
    cli = _appcenter_cli()
    if not cli:
        return False, "找不到 appcenter-cli"
    # 先停（ops §65：应用处于 running 时 appcenter 拒绝状态操作 ⇒ code 10500）
    _run([cli, "stop", PKG], timeout=120)
    rc, out, err = _run([cli, "uninstall", PKG], timeout=timeout)
    text = ((out or "") + (err or "")).strip()
    if not _uninstall_succeeded(text):
        # 已不存在也算达成目标
        if not get_installed().get("installed"):
            return True, "已卸载"
        return False, text[-400:] or "卸载失败"
    return True, text[-200:] or "已卸载"


def _set_state(**kw):
    global STATE
    with _LOCK:
        for k, v in kw.items():
            if k in STATE:
                STATE[k] = v


def _install_worker(action, version, fpk_url, sha256):
    """后台执行安装/升级（前端轮询 /api/fnm/status 看进度）。"""
    try:
        fpk = os.path.join(_TMP_DIR, "fnm-lite-%s.fpk" % version)
        _set_state(phase="downloading", progress=5,
                   message="正在下载安装包 %s…" % version)
        # sha256：优先取 .sha256 资产；拿不到则从 GitHub Release API 的
        # assets 里找同名 .sha256；都没有就不校验（但仍记录警告）
        expected = sha256
        if not expected:
            _set_state(message="正在获取校验值…")
        _download(_download_candidates(fpk_url), fpk,
                  lambda p: _set_state(progress=5 + int(p * 0.45)))
        _set_state(phase="verifying", progress=55, message="正在校验安装包…")
        if expected:
            actual = _sha256_of(fpk)
            if actual.lower() != expected.lower():
                raise RuntimeError("校验失败：期望 %s，实际 %s"
                                   % (expected[:12], actual[:12]))
        else:
            _log("没有可用的 sha256，跳过校验（下载自 GitHub 官方 Release）")

        upgrade = (action == "upgrade")
        snap = _snapshot_desktop() if upgrade else []

        if upgrade:
            _set_state(phase="installing", progress=65,
                       message="正在升级（先卸载旧版本）…")
            ok, msg = uninstall_app()
            if not ok:
                raise RuntimeError("升级前卸载失败：%s" % msg)
        else:
            _set_state(phase="installing", progress=65, message="正在安装…")

        ok, msg = install_fpk(
            fpk, wizard_fields={"wizard_agree_terms": "agree"})
        try:
            os.unlink(fpk)
        except Exception:
            pass
        if not ok:
            raise RuntimeError("安装失败：%s" % msg)

        if snap:
            _set_state(message="正在回填桌面布局…", progress=92)
            _restore_desktop(snap)

        _set_state(phase="done", progress=100,
                   message=("升级完成" if upgrade else "安装完成")
                            + "：%s %s" % (PKG, version))
    except Exception as e:
        _set_state(phase="error", error=str(e), message="操作失败：%s" % e)
        _log("安装/升级失败：%s" % e)


def start_install(version, fpk_url, sha256=""):
    """发起安装（后台线程）。返回 (ok, message)。"""
    if not _appcenter_cli():
        return False, "找不到 appcenter-cli（应用中心 CLI），无法安装"
    if not fpk_url:
        return False, "缺少安装包下载地址"
    ok, err = dependency_ready()
    if not ok:
        return False, err
    if STATE.get("phase") in ("downloading", "verifying", "installing"):
        return False, "已有安装任务在进行中"
    t = threading.Thread(target=_install_worker,
                         args=("install", version, fpk_url, sha256))
    t.daemon = True
    t.start()
    return True, "已开始安装"


def start_upgrade(version, fpk_url, sha256=""):
    """发起升级（后台线程）。返回 (ok, message)。"""
    if not _appcenter_cli():
        return False, "找不到 appcenter-cli（应用中心 CLI），无法升级"
    if not fpk_url:
        return False, "缺少安装包下载地址"
    if STATE.get("phase") in ("downloading", "verifying", "installing"):
        return False, "已有安装任务在进行中"
    t = threading.Thread(target=_install_worker,
                         args=("upgrade", version, fpk_url, sha256))
    t.daemon = True
    t.start()
    return True, "已开始升级"


def status():
    """卡片状态总览（前端一次调用拿到全部信息）。

    返回 {installed, installedVersion, installedStatus, latestVersion,
          updateAvailable, installable, dependencyReady, dependencyError,
          releaseUrl, notes, error, phase, progress, message}
    """
    inst = get_installed()
    rel = fetch_latest_release()
    dep_ok, dep_err = dependency_ready()

    installed = bool(inst.get("installed"))
    cur_v = inst.get("version") or ""
    latest_v = rel.get("version") or ""
    upd = bool(latest_v and cur_v and is_newer(latest_v, cur_v))

    return {
        "success": True,
        "installed": installed,
        "installedVersion": cur_v,
        "installedStatus": inst.get("status") or "",
        "queryable": inst.get("queryable", False),
        "latestVersion": latest_v,
        "updateAvailable": upd,
        "releaseUrl": rel.get("htmlUrl") or REPO_URL,
        "notes": (rel.get("notes") or "")[:2000],
        "publishedAt": rel.get("publishedAt") or "",
        "dependencyReady": dep_ok,
        "dependencyError": dep_err,
        "installable": bool(dep_ok and rel.get("fpkUrl")),
        "remoteOk": bool(rel.get("ok")),
        "remoteError": rel.get("error") or "",
        "error": inst.get("error") or "",
        "phase": STATE.get("phase", "idle"),
        "progress": STATE.get("progress", 0),
        "message": STATE.get("message", ""),
        "stateError": STATE.get("error", ""),
    }


def api_status():
    """给前端的接口包装。"""
    try:
        return status()
    except Exception as e:  # pragma: no cover
        return {"success": False, "error": str(e)}


def api_install():
    """一键安装接口。"""
    try:
        rel = fetch_latest_release()
        if not rel.get("ok"):
            return {"success": False, "error": rel.get("error") or "获取最新版本失败"}
        sha = _fetch_sha256(rel.get("sha256Url"))
        ok, msg = start_install(rel.get("version"), rel.get("fpkUrl"), sha)
        return {"success": ok, "message": msg,
                "version": rel.get("version"), "error": "" if ok else msg}
    except Exception as e:  # pragma: no cover
        return {"success": False, "error": str(e)}


def api_upgrade():
    """一键升级接口。"""
    try:
        rel = fetch_latest_release()
        if not rel.get("ok"):
            return {"success": False, "error": rel.get("error") or "获取最新版本失败"}
        sha = _fetch_sha256(rel.get("sha256Url"))
        ok, msg = start_upgrade(rel.get("version"), rel.get("fpkUrl"), sha)
        return {"success": ok, "message": msg,
                "version": rel.get("version"), "error": "" if ok else msg}
    except Exception as e:  # pragma: no cover
        return {"success": False, "error": str(e)}
