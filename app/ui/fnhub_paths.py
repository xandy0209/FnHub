#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# FnHub —— 运行时路径解析（单一权威来源）
#
# 背景（v1.2.22 代码清理）
#   此前 **5 个模块各自抄了一份逐字符相同的 `_data_dir()`**：
#     · app/ui/history_collect.py      _data_dir()
#     · app/ui/monitor_thresholds.py   _data_dir()
#     · app/ui/power_tariff.py         _data_dir()
#     · app/ui/monitor_collect.py      _storage_data_dir()
#     · app/ui/monitor_alerts.py       _data_dir()
#
#   5 份实现完全相同（已用脚本逐字符比对确认），每份 13 行 ⇒ 65 行纯重复。
#   问题不是"行数多"，而是**口径会漂**：
#   将来要改解析顺序（比如加一个新环境变量、或调整 var 目录探测路径），
#   必须**同时改 5 处**，漏改任何一处就会出现
#   「阈值配置写进了 A 目录、告警状态写进了 B 目录」的诡异 bug。
#   ⇒ 抽成单一权威来源，本模块是唯一实现，其余模块一律引用。
#
# 解析顺序（与原 5 份实现完全一致，未做任何行为变更）
#   ① 环境变量 FNHUB_DATA_DIR → TRIM_PKGVAR（fnOS 应用中心注入）
#   ② 固定候选路径（按顺序取第一个存在且是目录的）
#        /var/apps/fnhub/var
#        /usr/local/apps/@appcenter/fnhub/var
#        <本文件所在目录>/../var
#   ③ 兜底 /tmp
#
# ⚠️ 兼容性约定
#   本模块**不改变**任何调用点的函数名与签名 ——
#   各模块仍保留自己的 `_data_dir()` / `_storage_data_dir()` 薄封装，
#   只是把实现委托给这里。
#   原因：`verify/verify_alerts_notify.py` 会 monkeypatch
#   `monitor_alerts._data_dir`（直接替换模块属性）来验证去抖状态持久化，
#   若直接把调用点改成 `fnhub_paths.data_dir()`，
#   该 monkeypatch 就会**失效** ⇒ 回归变成假绿。
#   ⇒ 保留薄封装 = 保留可替换点，同时消除重复实现。
# ---------------------------------------------------------------------------

import os

# 应用名（fnOS 应用中心里的包名）。写死是为了避免各模块再各自拼路径。
APP_NAME = "fnhub"

# 候选目录清单（按优先级）。
# ★ 前两个是 fnOS 标准安装位置；第三个是「相对本文件」的开发态兜底，
#   保证本地跑（仓库内 app/ui/）与 NAS 上跑（/usr/local/apps/@appcenter/fnhub/ui/）
#   都能找到 var 目录。
_CANDIDATE_DIRS = (
    "/var/apps/%s/var" % APP_NAME,
    "/usr/local/apps/@appcenter/%s/var" % APP_NAME,
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "var"),
)

# 环境变量优先级（fnOS 应用中心注入 TRIM_PKGVAR；
# FNHUB_DATA_DIR 是本应用自定义的显式覆盖口，优先级更高）。
_ENV_KEYS = ("FNHUB_DATA_DIR", "TRIM_PKGVAR")

# 兜底目录：以上全都不存在时用它（保证调用方永远拿得到一个可写路径，
# 至少 /tmp 一定可写 ⇒ 不会因为拿不到目录而整条链路挂掉）。
_FALLBACK_DIR = "/tmp"


def data_dir():
    """返回本应用的运行时数据目录（绝对路径）。

    返回值一定存在且是目录；实在找不到时返回 "/tmp"。
    """
    for key in _ENV_KEYS:
        p = os.environ.get(key)
        if p and os.path.isdir(p):
            return p
    for cand in _CANDIDATE_DIRS:
        try:
            if os.path.isdir(cand):
                return os.path.abspath(cand)
        except Exception:
            continue
    return _FALLBACK_DIR


def data_path(*parts):
    """拼接数据目录下的子路径（parts 可为多个片段，自动用 os.path.join 连接）。

    例：data_path("monitor_alerts.json") → "<数据目录>/monitor_alerts.json"
    """
    return os.path.join(data_dir(), *parts)


# ---------------------------------------------------------------------------
# ★★ v1.2.53 改名数据迁移（fnstyle → fnhub）
#
# ★ 为什么需要：
#   应用的技术标识（包名）改了 ⇒ config/resource 里 data-share 的 share 名
#   从 `fnstyle` 变成 `fnhub` ⇒ 数据落点从
#       /volN/@appshare/fnstyle/deskdata/   ⇒
#       /volN/@appshare/fnhub/deskdata/
#   ⇒ 老板的**主题库 / 个性化配置 / 上传图片 / 壁纸**全留在旧目录，
#     新应用读不到 ⇒ 等于「升级后配置全废」。
#
# ★ 处置原则：
#   ① **只复制，不删除**旧目录 —— 旧目录留着可回滚（万一迁移出错还能捞回来）。
#   ② 只在「新目录为空 或 不存在」时迁移 ⇒ 绝不覆盖已有数据。
#   ③ 迁移失败**静默降级**（不抛异常）⇒ 迁移不是应用的启动前置条件。
#   ④ 幂等：已迁移过则跳过 ⇒ 每次启动调用都安全。
# ---------------------------------------------------------------------------

# 旧包名 → 新包名（仅用于数据目录迁移）
LEGACY_APP_NAME = "fnstyle"
APP_NAME = "fnhub"

# 需要一起迁移的子目录/文件（相对 deskdata）
# ★★ 关键：主配置**要改名**（fnstyle.json → fnhub.json），不是同名复制！
#   新代码读的是 ${DATA_DIR}/fnhub.json（index.cgi CFG_FILE / server 都是），
#   旧目录里躺的是 fnstyle.json ⇒ 同名复制过去新应用**读不到配置**。
#   ⇒ 用 _MIGRATE_RENAME 表声明「改名迁移」，其余同名复制。
_MIGRATE_ITEMS = (
    "fnstyle.json",          # 个性化配置（主配置）★ 走改名迁移
    "fnhub.json",            # 新版配置（若旧目录里已有）★ 走改名迁移
    "desktopWallpaper.jpg",  # 壁纸
    "desktopWallpaper.png",
    "loginBackground.png",
    "loginBackground.jpg",
    "loginLogo.png",
    "loginLogo.jpg",
    "deviceLogo.png",
    "webFavicon.png",
    "webfavicon.ico",
    "theme.json",            # 主题库（当前生效）
    "theme_list.json",       # 主题库源清单
    "bg_list.json",          # 壁纸库清单
    "default_themes.json",
    "themes",                # 主题库目录
    "lib",                   # 主题库缓存（内含 fnhub_theme_cache/…，见 _NESTED_RENAME）
    "fnstyle",               # ★ 出厂默认图片目录（旧名）→ 落到新名 fnhub
    "upload",                # 上传图片（★ 实际目录名是 upload，不是 uploads）
    "docker_desktop",        # Docker 桌面壳记录
    "update",                # ★ 更新目录：回滚 fpk + 更新日志/结果标记
    "monitor_alerts.json",   # 告警去抖状态
    "monitor_thresholds.json",
    "cleanup_scope.json",
    "clean_history.json",
    "auto_restore",          # 卸载自动还原开关
    "system_baseline",       # 人工排查用的原生基线副本
    "restore_status.json",   # 卸载还原自检结果
    "fnstyle_cache_state.json",  # 资源指纹（诊断用）★ 走改名迁移
    "fnhub_cache_state.json",    # 新版资源指纹（若旧目录里已有）
)

# ★★ 「改名迁移」映射：旧文件名 → 新文件名
#   （只搬数据目录内的**用户数据**；系统级 /usr/trim/www/ 下的文件名不动，
#     那部分由 restore_system.py / restore_deferred.sh 负责中和）
_MIGRATE_RENAME = {
    "fnstyle.json": "fnhub.json",
    "fnhub.json": "fnhub.json",
    "fnstyle": "fnhub",          # 出厂默认图片目录
    "fnstyle_cache_state.json": "fnhub_cache_state.json",
    "fnhub_cache_state.json": "fnhub_cache_state.json",
}

# ★★ 「嵌套改名迁移」映射：目录 → { 旧子目录名: 新子目录名 }
#   实机取证（NAS @appshare/fnstyle/deskdata/lib/）发现：
#     旧目录里躺的是 lib/fnstyle_theme_cache/
#     而新代码读的是      lib/fnhub_theme_cache/   （index.cgi:2808）
#   ⇒ 只把 lib 整目录拷过去不够，**子目录名也得改**，
#     否则「远程拉不到主题库时回退出厂快照」的兜底直接失效。
#   同理 update/ 目录里的旧名文件（fnstyle-rollback.fpk / fnstyle_update_result）
#   也要改名 ⇒ 新代码的 /api/update/status 才读得到结果标记。
_NESTED_RENAME = {
    "lib": {"fnstyle_theme_cache": "fnhub_theme_cache"},
    "update": {
        "fnstyle-rollback.fpk": "fnhub-rollback.fpk",
        "fnstyle_update.log": "fnhub_update.log",
        "fnstyle_update_result": "fnhub_update_result",
        "fnstyle_update_*.fpk": "fnhub_update_*.fpk",
    },
}


def _share_root(name):
    """找某个 share 名的实际落点（vol1..volN 都要试，不写死 vol1）。"""
    import glob as _glob
    cands = []
    for vol in sorted(_glob.glob("/vol*")):
        p = os.path.join(vol, "@appshare", name)
        if os.path.isdir(p):
            cands.append(p)
    # 标准安装位置的软链（fnOS 建的）
    for p in ("/var/apps/%s/shares/%s" % (APP_NAME, APP_NAME),
              "/var/apps/%s/share/%s" % (APP_NAME, APP_NAME)):
        if os.path.isdir(p):
            cands.append(p)
    return cands


def _rewrite_config_paths(text):
    """把配置 JSON 里的旧资源路径改写成新路径。

    ★★★ 为什么必须改内容（不只是改文件名）：
      老配置里写的是 "/deskdata/fnstyle/desktopWallpaper.jpg"，
      而 www/ 下的资源目录现在是 "/deskdata/fnhub/" ⇒ 不改就是**全部 404**
      ⇒ 壁纸/LOGO/背景全裂。

    ★ 只替换 /deskdata/fnstyle/ 这一段路径前缀，不动其它内容
      （避免误伤 URL 里的 fnstyle 字样）。
    """
    return (text
            .replace("/deskdata/fnstyle/", "/deskdata/fnhub/")
            .replace('"deskdata/fnstyle/', '"deskdata/fnhub/'))


def _nested_rename(src_dir, dst_dir, item, moved, verbose=False):
    """目录迁移后的「嵌套改名」：把子项里的旧名改成新名。

    ★ 为什么必须做（实机取证 2026-12-14）：
      旧目录 lib/ 里躺的是 `fnstyle_theme_cache/`，
      而新代码读的是 `fnhub_theme_cache/`（index.cgi:2808 主题快照兜底）。
      只把 lib 整目录拷过去 ⇒ 子目录名还是旧的 ⇒ **兜底失效**。

      同理 update/ 里躺的是 `fnstyle_update_result`，
      而 /api/update/status 读的是 `fnhub_update_result`
      ⇒ 结果标记读不到 ⇒ 安装失败时前端显示不出错误。

    ★ 规则：
      ① 只改**名字**，不动内容；
      ② 目标已存在同名项 ⇒ 跳过（不覆盖）；
      ③ 改完把旧名项删除（仅限本次刚复制的副本，不碰旧目录原件）。
    """
    import glob as _glob
    import os as _os
    mapping = _NESTED_RENAME.get(item) or {}
    if not mapping:
        return
    # ★★★ 关键：改名的对象是**新目录里的副本**（dst_dir），不是旧目录原件！
    #   旧目录必须原样保留（可回滚）⇒ 绝不能动 src_dir。
    for old_name, new_name in mapping.items():
        try:
            if "*" in old_name:
                matches = sorted(_glob.glob(_os.path.join(dst_dir, old_name)))
                for m in matches:
                    base = _os.path.basename(m)
                    _os.rename(m, _os.path.join(
                        dst_dir,
                        base.replace(old_name.split("*")[0], new_name.split("*")[0])))
                continue
            s = _os.path.join(dst_dir, old_name)
            d = _os.path.join(dst_dir, new_name)
            if not _os.path.exists(s):
                continue
            if _os.path.exists(d):
                continue
            _os.rename(s, d)
            moved.append("%s/%s → %s/%s" % (item, old_name, item, new_name))
            if verbose:
                print("[migrate] %s" % moved[-1])
        except Exception as e:
            if verbose:
                print("[migrate] 嵌套改名跳过 %s/%s：%r" % (item, old_name, e))


def migrate_legacy_data(verbose=False):
    """把旧包（fnstyle）的数据目录迁移到新包（fnhub）名下。

    ★ **只复制不删除**；新目录已有内容则**跳过**；全程不抛异常。
    ★ 主配置**改名**迁移（fnstyle.json → fnhub.json）并**改写内容里的资源路径**。
    返回迁移了哪些项的列表（空列表 = 无需迁移）。
    """
    import shutil
    moved = []
    try:
        old_roots = _share_root(LEGACY_APP_NAME)
        new_roots = _share_root(APP_NAME)
        if not old_roots:
            return moved
        for old_root in old_roots:
            old_desk = os.path.join(old_root, "deskdata")
            if not os.path.isdir(old_desk):
                continue
            for new_root in new_roots:
                new_desk = os.path.join(new_root, "deskdata")
                try:
                    os.makedirs(new_desk, exist_ok=True)
                except Exception:
                    continue
                for item in _MIGRATE_ITEMS:
                    src = os.path.join(old_desk, item)
                    dst_name = _MIGRATE_RENAME.get(item, item)
                    dst = os.path.join(new_desk, dst_name)
                    if not os.path.exists(src):
                        continue
                    # 新目录已有同名项 ⇒ 不覆盖（保护已有数据）
                    if os.path.exists(dst):
                        # ★★★ 但「嵌套改名」仍要跑：
                        #   上一次迁移可能已把 lib/ 拷过去了，而**子目录名还是旧的**
                        #   （fnstyle_theme_cache）⇒ 这一轮不补改名，兜底永远失效。
                        #   _nested_rename 内部逐项判断「目标不存在才改」⇒ 安全幂等。
                        if os.path.isdir(src):
                            _nested_rename(src, dst, item, moved, verbose)
                        continue
                    try:
                        if os.path.isdir(src):
                            shutil.copytree(src, dst)
                            # ★★ 目录还要做「嵌套改名」：
                            #    lib/fnstyle_theme_cache → lib/fnhub_theme_cache
                            #    update/fnstyle_update_result → update/fnhub_update_result
                            _nested_rename(os.path.join(old_desk, item),
                                           dst, item, moved, verbose)
                        else:
                            shutil.copy2(src, dst)
                            # ★ 配置文件额外做「路径改写」
                            if dst_name.endswith(".json"):
                                try:
                                    with open(dst, "r", encoding="utf-8") as f:
                                        raw = f.read()
                                    fixed = _rewrite_config_paths(raw)
                                    if fixed != raw:
                                        with open(dst, "w", encoding="utf-8") as f:
                                            f.write(fixed)
                                except Exception:
                                    pass
                        moved.append("%s → %s" % (item, dst))
                        if verbose:
                            print("[migrate] %s" % moved[-1])
                    except Exception as e:
                        if verbose:
                            print("[migrate] 跳过 %s：%r" % (item, e))
    except Exception as e:
        if verbose:
            print("[migrate] 整体失败（不影响启动）：%r" % e)
    return moved


if __name__ == "__main__":
    # 手工自检：直接跑本文件可打印当前解析到的数据目录。
    print(data_dir())
    print("旧数据迁移：%s" % (migrate_legacy_data(verbose=True) or "无需迁移"))
