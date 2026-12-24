#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FnHub v1.2.80 —— 主题库数据一次性迁移：清掉 FnDesk 官方主题库，只用自有库源。

背景：
    v1.2.80 起软件主题库只使用自有库源（FnHub_Styles.json）。
    但安装回调的播种是「不存在才复制」，老机器上升级时旧的官方数据会原样留着
    （5 条官方库源 + 31 个官方出厂主题 + 5 个官方快照 + 官方壁纸库清单）。
    本脚本在升级时把这些官方遗留清掉，并把自有库源/出厂主题补上。

跑法（install_callback 播种之后调用）：
    python3 theme_migrate.py <DATA_DIR> [SEED_DIR]

只跑一次：完成后在 DATA_DIR 写标记 `.theme_own_migrated_v1`，之后再运行直接跳过。
幂等：中途失败可重跑（不写标记 ⇒ 下次继续）。
不动 fnhub.json（当前生效的个性化配置不受影响）。
"""
import hashlib
import json
import os
import sys

NEW_URL = "https://style.xandy.dpdns.org/FnHub_Styles.json"
NEW_LIB = {
    "name": "FnHub 默认主题库",
    "desc": "软件默认主题 · 80后的一代人",
    "from": "FnHub",
    "url": NEW_URL,
}
# 老版本内置/官方清单里的库源域名（全部视为官方遗留）
LEGACY_HOSTS = (
    "fndesk.imcq.top",
    "fndesk-theme-eo.1020300.xyz",
    "u18aa701a12.admin49.top",
)
# 旧版 80 后库源地址（已由 NEW_URL 取代）
LEGACY_URLS = ("https://style.xandy.dpdns.org/theme_80s.json",)
# 官方出厂主题 ID（0~30）
OFFICIAL_IDS = set(str(i) for i in range(0, 31))
# 自有出厂主题 ID（由 seed/default_themes.json 补入）
OWN_THEME_ID = "8001"
MARKER = ".theme_own_migrated_v1"


def norm(u):
    if not u:
        return ""
    u = str(u).strip()
    if "?v=" in u:
        u = u.split("?v=", 1)[0]
    if u.endswith("?"):
        u = u[:-1]
    return u.lower()


def load(p, fallback):
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def save(p, obj):
    tmp = p + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, p)


def is_legacy_lib(lib):
    if not isinstance(lib, dict):
        return True
    u = norm(lib.get("url"))
    if any(h in u for h in LEGACY_HOSTS):
        return True
    if any(u == norm(x) for x in LEGACY_URLS):
        return True
    if u == norm(NEW_URL):
        return True          # 自有库源统一重写为正名
    return False


def migrate(data_dir, seed_dir):
    """返回变更说明列表（空列表 = 无需变更或已迁移过）。"""
    if not data_dir or not os.path.isdir(data_dir):
        return ["数据目录不存在，跳过：%s" % data_dir]
    marker = os.path.join(data_dir, MARKER)
    if os.path.exists(marker):
        return []

    changes = []

    # 1) 主题库源清单：删官方/旧库源，确保自有库源在首位且只有一条
    lp = os.path.join(data_dir, "theme_list.json")
    libs = load(lp, [])
    if not isinstance(libs, list):
        libs = []
    kept = [l for l in libs if not is_legacy_lib(l)]
    removed = len(libs) - len(kept)
    new_libs = [dict(NEW_LIB)] + kept
    if not os.path.exists(lp) or new_libs != libs:
        save(lp, new_libs)
        changes.append("theme_list.json：移除 %d 条官方/旧库源，写入自有库源" % removed)

    # 2) 主题缓存：删官方出厂主题（ID 0~30）与旧 80 后主题，补入出厂主题
    tp = os.path.join(data_dir, "theme.json")
    cur = load(tp, [])
    if not isinstance(cur, list):
        cur = []
    kept_t = [t for t in cur
              if isinstance(t, dict)
              and str(t.get("ID")) not in OFFICIAL_IDS
              and str(t.get("ID")) != OWN_THEME_ID]
    removed_t = len(cur) - len(kept_t)

    seed_t = load(os.path.join(seed_dir, "default_themes.json"), []) if seed_dir else []
    if not isinstance(seed_t, list):
        seed_t = []
    merged = []
    seen = set()
    for t in list(seed_t) + kept_t:
        if not isinstance(t, dict):
            continue
        key = str(t.get("ID"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(t)
    if not os.path.exists(tp) or merged != cur:
        save(tp, merged)
        changes.append("theme.json：移除 %d 个官方主题，写入出厂主题（%d 个）" % (removed_t, len(merged)))

    # 3) 出厂快照：删掉旧的官方/旧地址快照（只保留自有库源快照）
    snap_dir = os.path.join(data_dir, "lib", "fnhub_theme_cache")
    keep_key = hashlib.md5(NEW_URL.encode("utf-8")).hexdigest()
    removed_s = 0
    if os.path.isdir(snap_dir):
        for fn in os.listdir(snap_dir):
            if not fn.endswith(".json") or fn == keep_key + ".json":
                continue
            try:
                os.remove(os.path.join(snap_dir, fn))
                removed_s += 1
            except OSError:
                pass
    if removed_s:
        changes.append("lib/fnhub_theme_cache：清掉 %d 个旧库源快照" % removed_s)

    # 4) 壁纸库清单：官方壁纸源清空
    bp = os.path.join(data_dir, "bg_list.json")
    old_bg = load(bp, None)
    if old_bg != []:
        save(bp, [])
        changes.append("bg_list.json：清空官方壁纸库源")

    # 完成标记（只有全部成功才写；异常时不写，下次重跑）
    save(marker, {"version": "1.2.80", "ownLibUrl": NEW_URL})
    return changes


def main():
    data_dir = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("FNHUB_DATA_DIR", "")
    seed_dir = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("FNHUB_SEED_DIR", "")
    try:
        changes = migrate(data_dir, seed_dir)
    except Exception as e:  # 迁移失败不阻断安装
        print("[theme_migrate] 迁移异常（不阻断安装）：%r" % (e,))
        return 0
    if changes:
        for c in changes:
            print("[theme_migrate] %s" % c)
    else:
        print("[theme_migrate] 无需迁移（已迁移过或数据已为新格式）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
