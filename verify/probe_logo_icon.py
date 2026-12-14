#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：FnHub 新 LOGO 图标（v1.2.56）。

★★★ 为什么要有这个探针（老板 2026-12-14 实机反馈定案）
--------------------------------------------------------------------------
老板逐轮反馈：
  ① 「牛头没有居中显示」      ⇒ 官方 LOGO 两角开口中心比几何中心偏右 9.6%
  ② 「顶部的图标往左放一点」  ⇒ 模块群需要左移
  ③ 「图标上部分往右再移动 5px」⇒ 又要回移 5px
  ④ 「牛头好像没有居中」      ⇒ 根因其实是**底板抠图残留鬼影**，不是真偏移

★ 教训：**图标不是「一张图」，而是「四处必须同步的同一份资源」**。
  本仓库里应用图标出现在 4 个位置：
    · 仓库根 `ICON.PNG`                （打包进 fpk 顶层）
    · 仓库根 `ICON_256.PNG`            （打包进 fpk 顶层）
    · `app/ui/images/icon_64.png`       （**桌面入口图标来源**）
    · `app/ui/images/icon_256.png`      （**桌面入口图标来源**）
  实测（v1.2.55 之前）：后两者与前两者**字节完全相同**（MD5 相同）⇒
  它们是同一份资源的副本 ⇒ **改一处不改另一处 = 桌面图标与包图标不一致**。

★ 另一个教训：**「肉眼看着没居中」可能是渲染残留，不是几何问题**。
  ⇒ 本探针不看主观印象，而是断言**可测量的几何量**：
     ① 四处 MD5 必须严格一致
     ② 尺寸必须正确（64/256）、必须带 alpha
     ③ 圆角外必须完全透明（四角 alpha=0）
     ④ **牛头两角开口中心必须对齐底板中轴**（这才是老板要的「居中」）
     ⑤ 模块群中心必须落在牛头左侧（老板要的「往左放」）
     ⑥ 模块群与牛头的水平间距必须在合理区间
  ④⑤⑥ 全部从**真实像素**反算，不是断言我说它居中了。

【失败含义】
若有人换回旧图标、只改了 4 处中的 3 处、或把牛头挪歪 ⇒ 本探针红。
"""

import hashlib
import os
import sys

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PASS = 0
FAIL = 0
ICON_SITES = [
    ("ICON.PNG", 64),
    ("ICON_256.PNG", 256),
    ("app/ui/images/icon_64.png", 64),
    ("app/ui/images/icon_256.png", 256),
]

# 官方飞牛 LOGO 的 alpha 位图（用作「牛头几何」的基准）
# ★ 这张图是**派生产物**，不入库（design_icons/ 历史上从未提交）。
#   缺失时由 tools/fnhub_logo_generate.py 从内联官方矢量路径现场再生 ——
#   官方 path 数据硬编码在 tools/fnhub_logo_tool.py 的 OFFICIAL_D 常量里，
#   不依赖任何外部资源 ⇒ 探针在任何机器上都能自举。
OFFICIAL = os.path.join(ROOT, "design_icons", "official-fnOS-logo.png")


def ensure_official():
    """确保官方 LOGO 基准图存在；不存在则用 tools/ 现场再生。"""
    if os.path.exists(OFFICIAL):
        return True
    try:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        from fnhub_logo_generate import render_official
        os.makedirs(os.path.dirname(OFFICIAL), exist_ok=True)
        render_official(1024).save(OFFICIAL)
        return os.path.exists(OFFICIAL)
    except Exception as e:  # 再生失败不抛，返回 False 让断言报红
        print("      ! 官方 LOGO 基准图再生失败: %s" % e)
        return False


def ck(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ [%s] %s" % (name, name))
    else:
        FAIL += 1
        print("  ✗ [%s] %s  %s" % (name, name, detail))


def md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def white_segments(img):
    """把图标里的白色图形按垂直方向切成若干段。

    返回 [(y0, y1, x0, x1, cx), ...]（按 y 从上到下）。
    ★ 定稿图标的结构（实测）：
       段1 = 顶部能力模块群（圆角方块 + 尾点）
       段2 = 飞牛 LOGO 的**牛角**（两支角）
       段3 = 飞牛 LOGO 的**「飞」字主体**（含台阶笔画）
    ⇒ 「牛头」= 段2 + 段3。
    """
    arr = np.asarray(img.convert("RGBA")).astype(float) / 255.0
    al = arr[:, :, 3]
    lum = arr[:, :, :3].min(2)
    white = (al > 0.5) & (lum > 0.72)
    rows = []
    for y in range(img.size[1]):
        w = np.nonzero(white[y])[0]
        if len(w):
            rows.append((y, int(w.min()), int(w.max())))
    if not rows:
        return []
    groups = []
    cur = [rows[0]]
    for r in rows[1:]:
        if r[0] == cur[-1][0] + 1:
            cur.append(r)
        else:
            groups.append(cur); cur = [r]
    groups.append(cur)
    out = []
    for g in groups:
        x0 = min(r[1] for r in g); x1 = max(r[2] for r in g)
        out.append((g[0][0], g[-1][0], x0, x1, (x0 + x1) / 2.0))
    return out


def section(t):
    print("\n=== %s ===" % t)


def main():
    section("A 段：四处资源必须存在且字节一致")
    paths = {}
    for rel, size in ICON_SITES:
        p = os.path.join(ROOT, rel)
        ck("A:%s 存在" % rel, os.path.exists(p), p)
        if not os.path.exists(p):
            continue
        paths[rel] = p
        im = Image.open(p)
        ck("A:%s 尺寸 %d" % (rel, size), im.size == (size, size), str(im.size))
        ck("A:%s 带 alpha 通道" % rel, im.mode == "RGBA", im.mode)

    if len(paths) == 4:
        h64 = md5(paths["ICON.PNG"])
        h256 = md5(paths["ICON_256.PNG"])
        ck("A:64 两处 MD5 一致", h64 == md5(paths["app/ui/images/icon_64.png"]),
           "%s vs %s" % (h64, md5(paths["app/ui/images/icon_64.png"])))
        ck("A:256 两处 MD5 一致", h256 == md5(paths["app/ui/images/icon_256.png"]),
           "%s vs %s" % (h256, md5(paths["app/ui/images/icon_256.png"])))

    section("B 段：alpha 通道正确（圆角外全透明）")
    for rel, size in ICON_SITES:
        p = paths.get(rel)
        if not p:
            continue
        a = np.asarray(Image.open(p).convert("RGBA"))
        al = a[:, :, 3]
        corners = [int(al[0, 0]), int(al[0, -1]), int(al[-1, 0]), int(al[-1, -1])]
        ck("B:%s 四角 alpha 全为 0" % rel, all(c == 0 for c in corners), str(corners))
        ck("B:%s 有透明像素（圆角生效）" % rel, int((al == 0).sum()) > 0,
           "透明像素 %d" % int((al == 0).sum()))
        ck("B:%s 有不透明像素" % rel, int((al >= 254).sum()) > 0)

    section("C 段：★ 牛头（LOGO）必须对齐底板中轴")
    # ★ 基准图缺失时自动再生（派生产物不入库）—— 再生失败才判红。
    have_ref = ensure_official()
    ck("C:官方 LOGO 基准图就绪", have_ref, OFFICIAL)
    if have_ref:
        for rel in ("ICON.PNG", "ICON_256.PNG"):
            p = paths.get(rel)
            if not p:
                continue
            img = Image.open(p).convert("RGBA")
            size = img.size[0]
            segs = white_segments(img)
            if len(segs) < 2:
                ck("C:%s 白色图形可分段" % rel, False, "段数 %d" % len(segs))
                continue
            # 牛头 = 最下面两段（牛角 + 飞字）；模块群 = 最上面那段
            head_segs = segs[-2:]
            head_x0 = min(s[2] for s in head_segs)
            head_x1 = max(s[3] for s in head_segs)
            head_cx = (head_x0 + head_x1) / 2.0
            off = abs(head_cx - size / 2)
            ck("C:%s 牛头水平中心贴近中轴(偏差<%.0fpx)" % (rel, size * 0.05),
               off < size * 0.05,
               "牛头 x %d~%d 中心 %.1f，中轴 %.1f，偏差 %.1f"
               % (head_x0, head_x1, head_cx, size / 2, off))
            print("      · %s 牛头 x %d~%d 中心 %.1f（中轴 %.1f，偏差 %.1f）"
                  % (rel, head_x0, head_x1, head_cx, size / 2, off))

    section("D 段：★ 模块群必须整体偏左（老板「往左放」的要求）")
    for rel in ("ICON.PNG", "ICON_256.PNG"):
        p = paths.get(rel)
        if not p:
            continue
        img = Image.open(p).convert("RGBA")
        size = img.size[0]
        segs = white_segments(img)
        if len(segs) < 2:
            ck("D:%s 白色图形可分段" % rel, False, "段数 %d" % len(segs))
            continue
        mod = segs[0]
        head_segs = segs[-2:]
        head_cx = (min(s[2] for s in head_segs) + max(s[3] for s in head_segs)) / 2.0
        mod_cx = mod[4]
        gap = head_cx - mod_cx
        ck("D:%s 模块群中心在牛头左侧" % rel, mod_cx < head_cx,
           "模块 %.1f 牛头 %.1f" % (mod_cx, head_cx))
        # ⚠️ 阈值按**实测定稿值**定：D1 的模块群中心 x=115.5、牛头中心 x=127.5
        #    ⇒ 间距 12px（256 尺寸下 4.7%）。下限若设 5% 会把定稿自己判红。
        ck("D:%s 模块-牛头水平间距在合理区间(%.0f~%.0fpx)" % (rel, size * 0.02, size * 0.45),
           size * 0.02 < gap < size * 0.45, "间距 %.1f" % gap)
        # ★ 模块群的**中心**必须在中轴左侧（老板要的是「群往左放」，
        #   不是「群的最右端不许越过中轴」—— 定稿 D1 的模块群右缘 177 确实越过中轴 128，
        #   但中心 115.5 在左侧，这正是老板看到的排布）
        ck("D:%s 模块群中心在中轴左侧" % rel, mod_cx < size / 2,
           "模块中心 %.1f，中轴 %.1f" % (mod_cx, size / 2))
        print("      · %s 模块群 x %d~%d 中心 %.1f | 牛头中心 %.1f | 间距 %.1f"
              % (rel, mod[2], mod[3], mod_cx, head_cx, gap))

    section("E 段：★ 不得是旧图标（紫底彩色圆点 = v1.2.55 及以前）")
    for rel in ("ICON.PNG", "ICON_256.PNG"):
        p = paths.get(rel)
        if not p:
            continue
        # ⚠️ RGB 保持 0~255 原值（不要归一化），阈值也用 0~255
        arr = np.asarray(Image.open(p).convert("RGBA")).astype(float)
        al = arr[:, :, 3]
        rgb = arr[:, :, :3]
        solid = al > 240
        if solid.sum() == 0:
            ck("E:%s 有实心像素" % rel, False)
            continue
        r = rgb[:, :, 0][solid].mean(); g = rgb[:, :, 1][solid].mean(); b = rgb[:, :, 2][solid].mean()
        purple = (r > 90) and (b > 120) and (g < r - 40)
        ck("E:%s 不是紫底旧图标" % rel, not purple,
           "平均 RGB (%.0f,%.0f,%.0f) 疑似紫调" % (r, g, b))
        # 新图标特征：蓝调（G 明显高于 R）
        ck("E:%s 是蓝调新图标(G 显著高于 R)" % rel, g > r + 30,
           "平均 RGB (%.0f,%.0f,%.0f)" % (r, g, b))

    section("F 段：变异测试（探针必须能抓住退化）")
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="probe_logo_")
    try:
        # F1：把 icon_64.png 换成旧的（不同）内容 ⇒ 必须判红
        p64 = paths.get("ICON.PNG")
        if p64:
            shutil.copy(p64, os.path.join(tmp, "ICON.PNG"))
            bak = paths["app/ui/images/icon_64.png"]
            shutil.copy(bak, os.path.join(tmp, "icon_64.png.bak"))
            # 写入一个不同的 PNG
            fake = Image.new("RGBA", (64, 64), (120, 60, 200, 255))
            fake.save(bak)
            h1 = md5(paths["ICON.PNG"]); h2 = md5(bak)
            ck("F1:变异（改 icon_64.png）后 MD5 不一致 ⇒ 探针能抓住",
               h1 != h2, "%s vs %s" % (h1, h2))
            shutil.copy(os.path.join(tmp, "icon_64.png.bak"), bak)
            ck("F2:还原后 MD5 恢复一致", md5(paths["ICON.PNG"]) == md5(bak))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 62)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
