#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主应用版本号 —— **唯一权威来源**（v1.2.4 新增）。

🔴🔴🔴 为什么必须单独一个模块（2026-12-04 NAS 实机事故定案）：
   老板 NAS 上「桌面图标点了没反应」+「桌面图标变回刚装系统的样子」，
   根因链是：

     ① compute_app_version() 只认 ui/version.json
     ② 但 **version.json 不在 fpk 打包清单里**
        （build.sh: for entry in manifest app.tgz cmd config wizard
          ICON.PNG ICON_256.PNG）
        ⇒ NAS 上根本没有 version.json
     ③ ⇒ 版本号恒为 "0.0.0"
     ④ ⇒ 壳的 ui/shell_version 写成 "0.0.0"
     ⑤ ⇒ 版本闸门永远判「需刷新」（0.0.0 ≠ 1.2.3）
     ⑥ ⇒ 每次发布都走「卸载 + 重装」
     ⑦ ⇒ appcenter-cli uninstall 会**重置桌面布局**
        ⇒ 老板的桌面图标全没了（回到刚装系统的样子）
     ⑧ ⇒ 卸载期间服务行被清 ⇒ 桌面图标点了没反应

   ⇒ 修复要点：**版本号必须有一个「打包后一定存在」的来源**。
      本模块提供三条独立路径，任一条命中即可：

      路径 A（构建期注入，最可靠）：
        APP_VERSION 常量由 build.sh 在打包前用 sed 注入；
        ⇒ 它在 app.tgz 里，NAS 上必然存在。

      路径 B（运行时读取 index.cgi 的 APP_VERSION）：
        ui/index.cgi 在 app.tgz 里，里面有 `APP_VERSION="1.2.4"`；
        ⇒ 直接正则抠出来。index.cgi 本来就要随包分发。

      路径 C（兜底：仓库根 version.json）：
        只在开发机/本地跑时有效（NAS 上不存在）。

   ⚠️ 三条路径的**优先级不能换**：
      A > B > C。A 失败时 B 一定成功（同一份包）。
"""

import os
import re

# ---------------------------------------------------------------------------
# 路径 A：构建期注入的常量（build.sh 会替换下面这一整行）
# ---------------------------------------------------------------------------
# ⚠️ 未构建时就是占位符 —— 此时走路径 B / C。
#
# 🔴🔴 build.sh 的替换方式（必须与这里的写法**严格对应**）：
#    perl -pi -e 's/^__APP_VERSION__ = .*$/__APP_VERSION__ = "1.2.4"/'
#    ⇒ 它替换的是**整行**，所以本行的等号右边必须是一个纯占位字符串。
#    ⇒ 不能写成 `__APP_VERSION__ = "__APP_VERSION__"`（那样会变成
#       `"1.2.4" = ""1.2.4""` —— 语法错误）。
__APP_VERSION__ = "unset"

# 兜底常量（万一 A/B/C 全失败，也不要返回 "0.0.0"）
# "0.0.0" 是**灾难值**：它会让版本闸门恒判「需刷新」⇒ 无限重装循环。
_FALLBACK = "1.2.79"

_HERE = os.path.dirname(os.path.abspath(__file__))


def _from_build_constant():
    """读构建期注入的常量。

    ⚠️ 未构建（源码直跑）时它是 "unset" ⇒ 返回空串 ⇒ 走路径 B / C。
    ⚠️ **不能**把 "0.0.0" 当成有效值 —— 那是灾难值（见文件头注）。
    """
    v = (__APP_VERSION__ or "").strip()
    if v and v != "unset":
        return v
    return ""


def _from_index_cgi():
    """从 ui/index.cgi 的 `APP_VERSION="x.y.z"` 常量里读。

    为什么优先读它而不是 version.json：
      · index.cgi **在 app.tgz 里** ⇒ 装到 NAS 后必然存在；
      · version.json **不在打包清单** ⇒ NAS 上不存在。

    ⚠️ v1.2.31：源码里 index.cgi 的 `APP_VERSION` 是**构建期占位符**
       `__APP_VERSION__`（由 build.sh 整行替换成真值）。
       ⇒ 正则要求**首字符是数字**，占位符天然匹配不上 ⇒ 返回空串
       ⇒ 落到路径 C（version.json）⇒ 源码态行为不变。
       ⇒ 构建态则是真值数字 ⇒ 正常命中（这条是 NAS 上的主路径）。
    """
    for rel in ("index.cgi", os.path.join("..", "..", "app", "ui", "index.cgi")):
        try:
            p = os.path.join(_HERE, rel)
            rp = os.path.realpath(p)
            if not (rp and os.path.exists(rp)):
                continue
            with open(rp, "r", encoding="utf-8", errors="ignore") as f:
                # 只需要读前 8KB —— APP_VERSION 在文件头部
                head = f.read(8192)
            # ⚠️ 首字符必须数字：这样 `__APP_VERSION__` 占位符天然被排除
            m = re.search(r'APP_VERSION\s*=\s*["\']([0-9][^"\']*)["\']', head)
            if m:
                v = m.group(1).strip()
                # ⚠️ 必须像真版本号（x.y.z），否则视为未注入
                if v and re.match(r"^\d+\.\d+\.\d+$", v):
                    return v
        except Exception:
            continue
    return ""


def _from_version_json():
    """路径 C：仓库根 version.json（仅开发机有效）。"""
    import json
    for rel in ("version.json", os.path.join("..", "..", "version.json")):
        try:
            p = os.path.join(_HERE, rel)
            rp = os.path.realpath(p)
            if not (rp and os.path.exists(rp)):
                continue
            with open(rp, "r", encoding="utf-8") as f:
                v = (json.load(f) or {}).get("version") or ""
            v = str(v).strip()
            if v:
                return v
        except Exception:
            continue
    return ""


def app_version():
    """返回主应用版本号（字符串，形如 "1.2.4"）。

    🔴 **绝不能返回 "0.0.0"** ——
       那个值会让「桌面入口版本闸门」恒判「需刷新」
       ⇒ 每次发布都卸载重装 ⇒ 桌面布局被重置 + 图标点了没反应。
    """
    for fn in (_from_build_constant, _from_index_cgi, _from_version_json):
        try:
            v = fn()
        except Exception:
            v = ""
        if v:
            return v
    return _FALLBACK
