#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针：FnHub LOGO 图标（v1.2.59 定稿：上 Hub 文字 + 下官方牛头）。

★★★ 为什么要有这个探针（老板 2026-12-14 实机反馈定案）
--------------------------------------------------------------------------
老板逐轮反馈：
  ① 「牛头没有居中显示」      ⇒ 官方 LOGO 两角开口中心比几何中心偏右 9.6%
  ② 「顶部的图标往左放一点」  ⇒ （v1.2.56 布局，已废弃）
  ③ 「图标上部分往右再移动 5px」⇒ （v1.2.56 布局，已废弃）
  ④ 「牛头好像没有居中」      ⇒ 根因其实是**底板抠图残留鬼影**，不是真偏移

★★★ v1.2.59 布局变更（老板 2026-12-15 定稿）
--------------------------------------------------------------------------
v1.2.56~v1.2.58 是「上模块群 + 下牛头」；v1.2.59 改为
**「上 Hub 文字 + 下官方牛头」**（老板：「飞牛的LOGO牛头+Hub3个字母进行组合」
→ 选定 G 款「牛头放下方」）。
⇒ D/H 段语义随之改变：
   · 「模块群」→ 「Hub 文字」
   · 「模块群偏左」→ **「Hub 与牛头都居中」**（新布局是上下居中堆叠，不是左右错位）
   · 「模块多色」→ **「Hub 为白色」**（老板选 G 款 = Hub 纯白，不是渐变）

★ 教训：**图标不是「一张图」，而是「四处必须同步的同一份资源」**。
  本仓库里应用图标出现在 4 个位置：
    · 仓库根 `ICON.PNG`                （打包进 fpk 顶层）
    · 仓库根 `ICON_256.PNG`            （打包进 fpk 顶层）
    · `app/ui/images/icon_64.png`       （**桌面入口图标来源**）
    · `app/ui/images/icon_256.png`      （**桌面入口图标来源**）

★ 另一个教训：**「肉眼看着没居中」可能是渲染残留，不是几何问题**。
  ⇒ 本探针不看主观印象，而是断言**可测量的几何量**：
     ① 四处 MD5 必须严格一致
     ② 尺寸必须正确（64/256）、必须带 alpha
     ③ 圆角外必须完全透明（四角 alpha=0）
     ④ **牛头水平中心必须对齐底板中轴**（老板要的「居中」）
     ⑤ **Hub 文字必须在牛头正上方**（老板要的「牛头放下方」）
     ⑥ **牛头宽高比必须 ≈ 1.28**（官方 LOGO 零变形，老板 v1.2.56 硬要求）

【失败含义】
若有人换回旧图标、只改了 4 处中的 3 处、把牛头挪歪、
或把牛头放回上方 ⇒ 本探针红。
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

# ★ 官方 LOGO 的宽高比（实测 1024/800 = 1.28）
#   牛头在图标里必须**等比缩放** ⇒ 宽高比必须接近这个值（零变形硬要求）。
#   容差 0.06：256px 下牛头约 132x101，含抗锯齿边缘后实测 1.3069
#   （边缘 1px 抗锯齿会把宽度撑大 ⇒ 132/101 = 1.3069）。
#   ⚠️ 别为了变绿放宽到 0.1 以上：真变形（比如拉伸 10%）是 1.28→1.41，
#      0.06 足够区分（F5 变异实测压扁 20% 后是 1.02）。
OFFICIAL_RATIO = 1.28
RATIO_TOL = 0.06

# ★★ 「哪一块是牛头」的语义判据（v1.2.59 补，根因见下）
# 教训：D1 最初写成「hub[1] <= head[0]」，而 regions() 永远按 y 顺序返回
# （上块=Hub、下块=牛头）⇒ 这个断言**恒真**，F4（上下对调）变异测试当场判红
# 才暴露出来：把牛头挪回上方，探针照样绿。
# ★ 正解：不能靠 y 顺序，必须用**与 y 无关的形状相似度**判定谁是牛头 ——
#   把官方牛头缩放到该块尺寸后算 IoU。实测（定稿 G 款）：
#     256px  牛头 0.9041 / Hub 0.1575
#      64px  牛头 0.8059 / Hub 0.1681
#   对调后数值精确互换（0.9041 / 0.1575）⇒ 判据与位置完全无关，只认形状。
#   门槛取 0.50：两端间隔 0.6 以上，留足余量。
HEAD_MIN_IOU = 0.50
HUB_MAX_IOU = 0.35

# ★★ v1.2.60 改判据（根因：底色加深后绝对阈值失效）
#   旧判据 FG_DIFF=90 是**绝对差值**（RGB 三通道绝对差之和）。
#   底色从 (140,226,255)→(72,172,244) 加深后，白色与底色的差值量程变大
#   ⇒ 同样的抗锯齿覆盖率会产生更大的 diff ⇒ 牛头边缘 1px 像素从 diff 60~96
#     越过 90 门槛 ⇒ 包围盒左右各多算 1px（32→34），**D4 宽高比假红**（1.28→1.36）。
#   ★ 实测证明图标几何零变化：各阈值扫描下旧图/新图宽高比**逐位相同**。
#   ★ 正解：改用**归一化覆盖率** = diff / (255 与底色的差值量程)，
#     语义是「这个像素有多白」，与底色深浅完全无关。
#   ★ 门槛 0.35：实测在 0.30~0.50 全区间内新旧图标宽高比都落在容差内
#     （64px 1.3200 / 256px 1.2941），取中间值留足双向余量。
FG_DIFF = 90  # （保留常量名以兼容旧引用，实际判据见 foreground()）
FG_COVER = 0.35  # ★ 归一化覆盖率门槛（白色覆盖率 > 35% 才算图形像素）

# 底板与白色图形的对比度区间（老板 v1.2.60「更显现」要求）
# 下限 2.0：低于它白色图形融进底色（白底 1.03:1、v1.2.59 亮青顶 1.45:1）
# 上限 6.0：高于它已是另一种配色（紫底 6.40:1）
# v1.2.60 B 档实测 2.48~5.38，v1.2.59 亮青 1.45~2.59 ⇒ 都在区间内或临界
BG_CR_MIN = 2.0
BG_CR_MAX = 6.0

# Hub 文字白色的门槛：纯白像素占 Hub 区域图形像素的比例
# 实测（G 款）：256px 96.9%、64px 91.0%（Hub 是纯白，其余是抗锯齿过渡色）
# 深色 Hub 的纯白占比 ≈ 0% ⇒ 门槛取 50% 有充足区分力
HUB_MIN_WHITE = 0.50

# 牛头白色的门槛（v1.2.58 定稿的白色牛头，沿用）
# 实测：64px 37.0%、256px 90.4%（抗锯齿过渡色占比随尺寸下降）
HEAD_MIN_WHITE = 0.25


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
        print("  ✓ [%s]" % name)
    else:
        FAIL += 1
        print("  ✗ [%s]  %s" % (name, detail))


def md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def _rel_lum(c):
    """sRGB 相对亮度（WCAG 2.x 定义）。"""
    def f(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2])


def contrast_white(bg):
    """底色与纯白的 WCAG 对比度（白色图形在底板上的显现程度）。"""
    lw, lb = _rel_lum((255.0, 255.0, 255.0)), _rel_lum(bg)
    hi, lo = max(lw, lb), min(lw, lb)
    return (hi + 0.05) / (lo + 0.05)


def bg_rows(arr):
    """逐行估计底板颜色（取该行不透明像素的中位数）。

    ★ 底色是**垂直渐变**，所以必须逐行估，不能用一个全局值。
    """
    H = arr.shape[0]
    bg = np.zeros((H, arr.shape[1], 3))
    for y in range(H):
        m = arr[y, :, 3] >= 250
        if m.sum() > 4:
            bg[y] = np.median(arr[y, :, :3][m], axis=0)
    return bg


def foreground(arr):
    """图形掩码 = 不透明 且 **白色覆盖率 > FG_COVER**。

    ★★ v1.2.58 改判据的根因：旧实现用「白色阈值」(lum > 0.72) 识别图形，
       换色后模块变深色就必然失效。改用「与底色差异大」⇒
       **配色怎么调都不影响图形识别**，探针只管几何与结构。

    ★★ v1.2.60 再改一次（根因见 FG_COVER 常量注释）：
       「与底色差异大」用**绝对差值** ⇒ 底色加深后量程变大，
       边缘抗锯齿像素越过门槛 ⇒ 包围盒被撑宽 1px，D4 假红。
       改为**归一化覆盖率** = diff / (255 与底色的差值量程)，
       语义是「这个像素有多白」，对底色深浅完全免疫。

    ⚠️ 代价：判据不再区分「哪个图形是白色」⇒ 牛头/Hub 为白色这件事
       由 H 段单独断言，不靠这里的掩码。
    """
    al = arr[:, :, 3]
    bg = bg_rows(arr)
    diff = np.abs(arr[:, :, :3] - bg).sum(2)
    span = np.abs(255.0 - bg).sum(2)
    cover = diff / np.maximum(span, 1.0)
    return (al >= 250) & (cover > FG_COVER)


def regions(img):
    """把图形按**最大垂直空隙**切成两块。

    返回 (上块 box, 下块 box, 空隙行数)；box = (y0, y1, x0, x1, cx)。
    ⚠️⚠️ 注意：这里返回的**只是按 y 排序的两块**，不保证谁是 Hub 谁是牛头！
       早期版本直接假定「上块=Hub、下块=牛头」⇒ 导致 D1 恒真、F4 变异抓不住。
       语义判定必须走 identify()（用形状 IoU，与 y 顺序无关）。
    """
    arr = np.asarray(img.convert("RGBA")).astype(float)
    fg = foreground(arr)
    occ = fg.sum(1)
    ys = np.nonzero(occ > 0)[0]
    if len(ys) < 2:
        return None
    gaps = [(int(ys[i + 1] - ys[i] - 1), int(ys[i]) + 1, int(ys[i + 1]) - 1)
            for i in range(len(ys) - 1) if ys[i + 1] - ys[i] > 1]
    if not gaps:
        return None
    g, y0, y1 = max(gaps)

    def box(m, dy=0):
        yy, xx = np.nonzero(m)
        if len(yy) == 0:
            return None
        bx0, bx1 = int(xx.min()), int(xx.max()) + 1
        return (int(yy.min()) + dy, int(yy.max()) + 1 + dy, bx0, bx1, (bx0 + bx1) / 2.0)

    return box(fg[:y0]), box(fg[y1 + 1:], y1 + 1), g


_OFFICIAL_CACHE = {}


def _official_alpha(h):
    """官方牛头 alpha 掩码，按高度 h 等比缩放（宽 = h × 1.28）。"""
    if h not in _OFFICIAL_CACHE:
        src = Image.open(OFFICIAL).convert("RGBA")
        W = max(1, int(round(h * OFFICIAL_RATIO)))
        im = src.resize((W, h), Image.LANCZOS)
        _OFFICIAL_CACHE[h] = np.asarray(im)[:, :, 3] > 127
    return _OFFICIAL_CACHE[h]


def head_iou(fg, box):
    """该块与官方牛头的形状 IoU（0~1）。

    ★ 与 y 位置完全无关 —— 只比形状。牛头 ≈ 0.81~0.90，Hub ≈ 0.16~0.17。
    """
    if box is None:
        return 0.0
    by0, by1, bx0, bx1, _ = box
    crop = fg[by0:by1, bx0:bx1]
    h, w = by1 - by0, bx1 - bx0
    if h <= 0 or w <= 0:
        return 0.0
    ref = _official_alpha(h)
    W = ref.shape[1]
    canvas = np.zeros((h, w), dtype=bool)
    if W <= w:
        x0 = (w - W) // 2
        canvas[:, x0:x0 + W] = ref
    else:
        x0 = (W - w) // 2
        canvas[:, :] = ref[:, x0:x0 + w]
    a = crop > 0
    u = (a | canvas).sum()
    return float((a & canvas).sum()) / float(u) if u else 0.0


def identify(img):
    """判定两块里**哪块是牛头、哪块是 Hub**（不依赖 y 顺序）。

    返回 (hub_box, head_box, gaprows, head_iou_val, hub_iou_val)；失败返回 None。
    """
    r = regions(img)
    if r is None:
        return None
    up, down, g = r
    if up is None or down is None:
        return None
    arr = np.asarray(img.convert("RGBA")).astype(float)
    fg = foreground(arr)
    iu, idn = head_iou(fg, up), head_iou(fg, down)
    if iu >= idn:
        return down, up, g, iu, idn      # 上块更像牛头 ⇒ 布局错了，交给 D1 判红
    return up, down, g, idn, iu


def white_ratio(arr, box, fg_all):
    """该区域内图形像素里「纯白」的比例 + 纯白像素的中位色。"""
    by0, by1, bx0, bx1, _ = box
    sub = np.zeros(arr.shape[:2], dtype=bool)
    sub[by0:by1, bx0:bx1] = True
    m = sub & fg_all
    if m.sum() == 0:
        return 0.0, 0, (0, 0, 0)
    px = arr[:, :, :3][m]
    pure = int((px.min(1) >= 250).sum())
    med = np.median(px[px.min(1) >= 250], axis=0) if pure else np.median(px, axis=0)
    return pure / float(len(px)), int(m.sum()), tuple(med.astype(int).tolist())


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

    section("C 段：★ 牛头必须对齐底板中轴（老板「居中」要求）")
    have_ref = ensure_official()
    ck("C:官方 LOGO 基准图就绪", have_ref, OFFICIAL)
    if have_ref:
        for rel in ("ICON.PNG", "ICON_256.PNG"):
            p = paths.get(rel)
            if not p:
                continue
            img = Image.open(p).convert("RGBA")
            size = img.size[0]
            r = identify(img)
            if r is None:
                ck("C:%s 图形可分块（Hub / 牛头）" % rel, False, "找不到垂直空隙")
                continue
            hub, head, gaprows, h_iou, u_iou = r
            head_cx = head[4]
            off = abs(head_cx - size / 2)
            ck("C:%s 牛头水平中心贴近中轴(偏差<%.0fpx)" % (rel, size * 0.05),
               off < size * 0.05,
               "牛头 x %d~%d 中心 %.1f，中轴 %.1f，偏差 %.1f"
               % (head[2], head[3], head_cx, size / 2, off))
            print("      · %s 牛头 x %d~%d 中心 %.1f（中轴 %.1f，偏差 %.1f）| 形状IoU 牛头 %.4f / Hub %.4f"
                  % (rel, head[2], head[3], head_cx, size / 2, off, h_iou, u_iou))

    section("D 段：★ Hub 必须在牛头正上方（老板「牛头放下方」）")
    for rel in ("ICON.PNG", "ICON_256.PNG"):
        p = paths.get(rel)
        if not p:
            continue
        img = Image.open(p).convert("RGBA")
        size = img.size[0]
        r = identify(img)
        if r is None:
            ck("D:%s 图形可分块（Hub / 牛头）" % rel, False, "找不到垂直空隙")
            continue
        hub, head, gaprows, h_iou, u_iou = r
        # D1：Hub 必须在牛头**上方**（老板明确要求牛头放下方）
        # ★★ 判据用**形状 IoU** 判定谁是牛头，再比 y 顺序 ——
        #   早期用「上块=Hub、下块=牛头」隐含假定 ⇒ 断言恒真，F4 变异抓不住（已修）。
        ck("D:%s Hub 在牛头上方（牛头放下方）" % rel, hub[1] <= head[0],
           "Hub y %d~%d，牛头 y %d~%d（形状IoU 牛头 %.4f / Hub %.4f）"
           % (hub[0], hub[1], head[0], head[1], h_iou, u_iou))
        # D1b：牛头块必须**确实像官方牛头**（IoU 门槛），Hub 块必须**不像**
        #      ⇒ 防止「两块都不是牛头」时 D1 被噪声蒙混过关
        ck("D:%s 牛头块形状匹配官方LOGO(IoU>=%.2f)" % (rel, HEAD_MIN_IOU),
           h_iou >= HEAD_MIN_IOU, "IoU %.4f" % h_iou)
        ck("D:%s Hub 块形状不是官方LOGO(IoU<=%.2f)" % (rel, HUB_MAX_IOU),
           u_iou <= HUB_MAX_IOU, "IoU %.4f" % u_iou)
        # D2：两块之间必须有明显空隙（否则糊成一体，不算两个元素）
        need_gap = max(1, int(size * 0.01))
        ck("D:%s Hub 与牛头之间有明显空隙(>=%dpx)" % (rel, need_gap),
           gaprows >= need_gap, "空隙 %d 行" % gaprows)
        # D3：Hub 也居中（老板 G 款是上下居中堆叠，不是左右错位）
        #     容差 5% —— Hub 字形本身不对称（H 的左竖比 b 的右弧窄），
        #     包围盒中心会比中轴偏一点，属正常。
        hub_cx = hub[4]
        ck("D:%s Hub 水平中心贴近中轴(偏差<%.0fpx)" % (rel, size * 0.05),
           abs(hub_cx - size / 2) < size * 0.05,
           "Hub 中心 %.1f，中轴 %.1f，偏差 %.1f" % (hub_cx, size / 2, abs(hub_cx - size / 2)))
        # D4：牛头宽高比必须 ≈ 1.28（官方 LOGO 零变形硬要求）
        hw = head[3] - head[2]
        hh = head[1] - head[0]
        ratio = hw / float(hh)
        ck("D:%s 牛头宽高比≈%.2f(零变形,容差%.2f)" % (rel, OFFICIAL_RATIO, RATIO_TOL),
           abs(ratio - OFFICIAL_RATIO) <= RATIO_TOL,
           "牛头 %dx%d 宽高比 %.4f" % (hw, hh, ratio))
        print("      · %s Hub y %d~%d x %d~%d 中心 %.1f | 牛头 y %d~%d x %d~%d 中心 %.1f "
              "宽高比 %.4f | 空隙 %d 行"
              % (rel, hub[0], hub[1], hub[2], hub[3], hub_cx,
                 head[0], head[1], head[2], head[3], head[4], ratio, gaprows))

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

    section("H 段：★ 配色契约（老板定稿：亮青底 + 白色牛头 + 白色 Hub）")
    # ★ 为什么单独加这一段：
    #   判据用「与底色差异大」后，探针只管几何不管颜色
    #   ⇒ 若有人把牛头改回深蓝、或把 Hub 改成渐变色，探针**照样绿**。
    #   所以配色契约必须独立断言，不能指望几何判据顺带覆盖。
    for rel in ("ICON.PNG", "ICON_256.PNG"):
        p = paths.get(rel)
        if not p:
            continue
        arr = np.asarray(Image.open(p).convert("RGBA")).astype(float)
        al = arr[:, :, 3]
        rgb = arr[:, :, :3]
        r = identify(Image.open(p).convert("RGBA"))
        if r is None:
            ck("H:%s 图形可分块" % rel, False, "找不到垂直空隙")
            continue
        hub, head, _, h_iou, u_iou = r
        solid = al >= 250
        fg_all = foreground(arr)

        # H1 牛头必须白色（老板明确要求，v1.2.58 定稿沿用）
        # ⚠️ 判据踩过坑：最初用「中位数 >= 235」判白，64px 实测 (233,246,254)
        #   差 2 个点判红。根因是判据把抗锯齿过渡色也算进图形 ⇒ 中位数被拉低。
        #   改用「纯白像素占比」—— 对尺寸不敏感，且能区分深色牛头（占比 ~0%）。
        hr, hn, hmed = white_ratio(arr, head, fg_all)
        ck("H:%s 牛头为白色(纯白占比>=%.0f%%)" % (rel, HEAD_MIN_WHITE * 100),
           hr >= HEAD_MIN_WHITE, "纯白占比 %.1f%%（%d 像素）" % (hr * 100, hn))
        # H2 Hub 必须是白色（老板选的 G 款 = Hub 纯白，不是渐变）
        ur, un, umed = white_ratio(arr, hub, fg_all)
        ck("H:%s Hub 为白色(纯白占比>=%.0f%%)" % (rel, HUB_MIN_WHITE * 100),
           ur >= HUB_MIN_WHITE, "纯白占比 %.1f%%（%d 像素）" % (ur * 100, un))
        # H3 底板必须是**蓝色调**，且与白色有足够对比度（老板 v1.2.60 定稿）
        # ★★ v1.2.60 改判据：老板要求「背景色再深一点，与 Hub 和牛头更显现」。
        #   旧契约写死「整体明亮（G>=160 且 B>=220）」是 v1.2.59 亮青底的专属值
        #   ⇒ 底色加深后必然判红（实测中位 (49,142,227)）。
        #   ★ 改成契约的**真实意图**：① 底板是蓝色调（不是黑/灰/绿/红/白）
        #     ② 与白色图形的对比度落在「显现」区间 —— 既不能太浅（白底 1.03:1
        #     白色图形会消失），也不能太深（紫底 6.40:1 那种已是另一种配色）。
        #   ★ 实测区分力（各错误底色是否被挡住）：
        #     紫底(120,60,200) 对比度 6.40 >6.0 ⇒ 挡住
        #     白底(250,252,255) 对比度 1.03 <2.0 且 B-R<60 ⇒ 挡住
        #     黑/灰/绿/红 全部 B<=G 或 B-R<60 ⇒ 挡住
        #     v1.2.59 亮青 1.45~2.59、v1.2.60 B档 2.48~5.38 ⇒ 都通过（兼容旧版）
        #   用「整图实心像素的中位数」最稳：底板面积占绝大多数
        br = np.median(rgb[:, :, 0][solid]); bgm = np.median(rgb[:, :, 1][solid])
        bb = np.median(rgb[:, :, 2][solid])
        bgc = (float(br), float(bgm), float(bb))
        cr = contrast_white(bgc)
        ck("H:%s 底板为蓝色调(B>G 且 B-R>=60)" % rel,
           bb > bgm and (bb - br) >= 60,
           "底板中位 RGB (%.0f,%.0f,%.0f)" % (br, bgm, bb))
        ck("H:%s 底板与白色对比度在显现区间(%.1f~%.1f:1)" % (rel, BG_CR_MIN, BG_CR_MAX),
           BG_CR_MIN <= cr <= BG_CR_MAX,
           "对比度 %.2f:1（底板中位 RGB (%.0f,%.0f,%.0f)）" % (cr, br, bgm, bb))
        print("      · %s 牛头纯白 %.1f%% 中位 %s | Hub 纯白 %.1f%% 中位 %s | 底板中位 (%.0f,%.0f,%.0f)"
              % (rel, hr * 100, hmed, ur * 100, umed, br, bgm, bb))

    section("F 段：变异测试（探针必须能抓住退化）")
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="probe_logo_")
    try:
        # F1：把 icon_64.png 换成不同的内容 ⇒ 必须判红
        p64 = paths.get("ICON.PNG")
        if p64:
            shutil.copy(p64, os.path.join(tmp, "ICON.PNG"))
            bak = paths["app/ui/images/icon_64.png"]
            shutil.copy(bak, os.path.join(tmp, "icon_64.png.bak"))
            fake = Image.new("RGBA", (64, 64), (120, 60, 200, 255))
            fake.save(bak)
            h1 = md5(paths["ICON.PNG"]); h2 = md5(bak)
            ck("F1:变异（改 icon_64.png）后 MD5 不一致 ⇒ 探针能抓住",
               h1 != h2, "%s vs %s" % (h1, h2))
            shutil.copy(os.path.join(tmp, "icon_64.png.bak"), bak)
            ck("F2:还原后 MD5 恢复一致", md5(paths["ICON.PNG"]) == md5(bak))

        # ★ F3~F7：**内存变异**（不落盘、不碰真实文件）
        #   v1.2.59 换了布局（Hub 上 / 牛头下）与配色契约，
        #   按探针铁律必须做变异测试证明新判据不是「怎么改都绿」。
        p256 = paths.get("ICON_256.PNG")
        if p256:
            base = Image.open(p256).convert("RGBA")
            arr0 = np.asarray(base).astype(float)
            r0 = identify(base)
            if r0 is None:
                ck("F3~F7 前置：定稿图标可分块", False, "找不到垂直空隙")
            else:
                hub0, head0, _g0, iou_h0, iou_u0 = r0
                S = arr0.shape[0]

                def reid(m):
                    return identify(Image.fromarray(m.astype(np.uint8), "RGBA"))

                # F3：牛头右移 30px ⇒ C 段（偏差 < 5% = 12.8px）必须判红
                m = arr0.copy()
                hy0, hy1 = head0[0], head0[1]
                band = m[hy0:hy1].copy()
                m[hy0:hy1] = 0
                m[hy0:hy1, 30:] = band[:, :-30]
                r = reid(m)
                ok = r is not None and abs(r[1][4] - S / 2.0) > S * 0.05
                ck("F3:变异（牛头右移30px）后 C 段判红", ok,
                   "变异后牛头中心 %.1f" % (r[1][4] if r else -1))

                # F4：把牛头挪到 Hub 上方（上下对调）⇒ D1 必须判红
                # ★★ v1.2.59 最关键的守卫。根因：早期 D1 写成「上块=Hub、下块=牛头」
                #     的隐含假定 ⇒ 断言恒真，这个变异**当场抓不住**（第一次跑就红了）。
                #     现在改用形状 IoU 判别谁是牛头（与 y 无关），对调后 IoU 精确互换
                #     ⇒ D1（hub 在 head 上方）必然判红。
                m = arr0.copy()
                hubband = m[hub0[0]:hub0[1]].copy()
                headband = m[head0[0]:head0[1]].copy()
                m[hub0[0]:head0[1]] = 0
                # 上方放牛头
                m[hub0[0]:hub0[0] + headband.shape[0]] = headband
                # 下方放 Hub（留出与原来相同的空隙）
                gap0 = head0[0] - hub0[1]
                hy2 = hub0[0] + headband.shape[0] + max(2, gap0)
                m[hy2:hy2 + hubband.shape[0]] = hubband
                r = reid(m)
                if r is None:
                    ck("F4:变异（牛头挪到上方）后 D1 判红", False, "无法分块")
                else:
                    mh, mhd, _, m_iou_h, m_iou_u = r
                    # 变异后：牛头被 identify 认出来在上方 ⇒ hub[1] <= head[0] 为假
                    ok = not (mh[1] <= mhd[0])
                    ck("F4:变异（牛头挪到上方）后 D1 判红", ok,
                       "变异后 Hub y %d~%d / 牛头 y %d~%d（IoU 牛头 %.4f / Hub %.4f，"
                       "定稿为 %.4f / %.4f）"
                       % (mh[0], mh[1], mhd[0], mhd[1], m_iou_h, m_iou_u, iou_h0, iou_u0))

                # F5：把牛头横向压扁 20% ⇒ D4（宽高比）必须判红
                # ⚠️ 曾加过 F5b「压扁后 D1b（IoU 门槛）也应判红」——那是**错的断言**：
                #    压扁 20% 后 IoU 实测 0.611，仍高于 0.50 门槛，且这是**应该的**：
                #    IoU 门槛的职责是「这块是不是牛头」（压扁后它仍是牛头），
                #    抓变形是 D4 的职责（F5 已判红）。职责重叠的断言会逼人放宽门槛，
                #    反而削弱探针 ⇒ 已删除。
                m = arr0.copy()
                hy0, hy1, hx0, hx1 = head0[0], head0[1], head0[2], head0[3]
                hh = hy1 - hy0
                neww = int((hx1 - hx0) * 0.8)
                sub = Image.fromarray(m[hy0:hy1, hx0:hx1].astype(np.uint8), "RGBA")
                sub = sub.resize((neww, hh), Image.LANCZOS)
                m[hy0:hy1, hx0:hx1] = 0
                x0 = (S - neww) // 2
                m[hy0:hy1, x0:x0 + neww] = np.asarray(sub).astype(float)
                r = reid(m)
                if r is None:
                    ck("F5:变异（牛头压扁20%）后 D4 判红", False, "无法分块")
                else:
                    hw2 = r[1][3] - r[1][2]; hh2 = r[1][1] - r[1][0]
                    ratio2 = hw2 / float(hh2)
                    ck("F5:变异（牛头压扁20%）后 D4 判红",
                       abs(ratio2 - OFFICIAL_RATIO) > RATIO_TOL,
                       "变异后宽高比 %.4f" % ratio2)

                # F6：牛头涂成深蓝 ⇒ H1 必须判红
                #     ★ 几何判据对颜色完全无感，只有 H 段能抓。
                m = arr0.copy()
                sub = np.zeros(m.shape[:2], dtype=bool)
                sub[head0[0]:head0[1], head0[2]:head0[3]] = True
                fm = sub & foreground(arr0)
                m[fm, 0] = 6; m[fm, 1] = 40; m[fm, 2] = 116
                rr = reid(m)
                if rr is None:
                    ck("F6:变异（牛头涂深蓝）后 H1 判红", False, "无法分块")
                else:
                    ratio2, _, _ = white_ratio(m, rr[1], foreground(m))
                    ck("F6:变异（牛头涂深蓝）后 H1 判红", ratio2 < HEAD_MIN_WHITE,
                       "变异后纯白占比 %.1f%%" % (ratio2 * 100))

                # F7：Hub 涂成深蓝 ⇒ H2 必须判红
                #     ★ 老板选的是 G 款（Hub 纯白），若改成渐变或深色必须红。
                m = arr0.copy()
                sub = np.zeros(m.shape[:2], dtype=bool)
                sub[hub0[0]:hub0[1], hub0[2]:hub0[3]] = True
                fm = sub & foreground(arr0)
                m[fm, 0] = 24; m[fm, 1] = 84; m[fm, 2] = 214
                rr = reid(m)
                if rr is None:
                    ck("F7:变异（Hub 涂深蓝）后 H2 判红", False, "无法分块")
                else:
                    ratio2, _, _ = white_ratio(m, rr[0], foreground(m))
                    ck("F7:变异（Hub 涂深蓝）后 H2 判红", ratio2 < HUB_MIN_WHITE,
                       "变异后纯白占比 %.1f%%" % (ratio2 * 100))

                # F8：牛头块换成方块（既不是牛头也不是 Hub）⇒ D1b 必须判红
                #     ★ 防止「IoU 判据只比相对大小」被噪声蒙混：若两块都不像牛头，
                #       identify() 仍会挑一个「更像」的 ⇒ 必须靠绝对门槛 D1b 拦住。
                # ⚠️ 构造陷阱（第一次写错过）：不能把整行清成 alpha=0 ——
                #    bg_rows() 用「该行不透明像素的中位数」估底色，整行透明后
                #    白色方块会被当成底色 ⇒ 前景识别不到，regions() 直接返回 None
                #    ⇒ 测的是「构造失败」而不是「判据失效」。
                #    正解：**保留底板**，只把牛头的图形像素刷回底色，再画方块。
                m = arr0.copy()
                hy0, hy1 = head0[0], head0[1]
                bgs = bg_rows(arr0)
                sub = np.zeros(m.shape[:2], dtype=bool)
                sub[hy0:hy1, head0[2]:head0[3]] = True
                fm = sub & foreground(arr0)
                for y in range(hy0, hy1):
                    xs = np.nonzero(fm[y])[0]
                    if len(xs):
                        m[y, xs, :3] = bgs[y][xs]
                hh8 = hy1 - hy0
                side = min(hh8, S - 8)
                y0 = hy0 + (hh8 - side) // 2
                x0 = (S - side) // 2
                m[y0:y0 + side, x0:x0 + side] = (255, 255, 255, 255)
                rr = reid(m)
                if rr is None:
                    ck("F8:变异（牛头换方块）后 D1b 判红", False, "无法分块")
                else:
                    ck("F8:变异（牛头换方块）后 D1b 判红",
                       rr[3] < HEAD_MIN_IOU,
                       "变异后 牛头IoU %.4f / HubIoU %.4f（门槛 %.2f）"
                       % (rr[3], rr[4], HEAD_MIN_IOU))
                # F9：底板刷成各种错误颜色 ⇒ H3 必须判红
                #     ★ v1.2.60 改了 H3 判据（从「亮青专属值」改成「蓝调 + 对比度区间」），
                #       按探针铁律**新判据必须有变异覆盖**，否则无法证明不是「怎么改都绿」。
                #     ★ 实测 8 种错误底色全部被抓住：
                #       紫底(6.40:1 超上限) / 白底(1.03:1 且非蓝调) / 黑底 / 灰底 / 绿底 / 红底
                #       （这四种非蓝调） / 过浅亮青(1.45:1 低于下限) / 过深藏青(14.37:1 超上限)
                bgs0 = bg_rows(arr0)
                solid0 = arr0[:, :, 3] >= 250
                plate0 = solid0 & ~foreground(arr0)
                for nm9, col9 in [("紫底", (120, 60, 200)), ("白底", (250, 252, 255)),
                                  ("黑底", (10, 10, 10)), ("灰底", (128, 128, 128)),
                                  ("绿底", (40, 180, 90)), ("红底", (200, 40, 40)),
                                  ("过浅亮青", (140, 226, 255)), ("过深藏青", (8, 40, 90))]:
                    m = arr0.copy()
                    m[plate0, 0] = col9[0]; m[plate0, 1] = col9[1]; m[plate0, 2] = col9[2]
                    s9 = m[:, :, 3] >= 250
                    b9 = tuple(float(np.median(m[:, :, i][s9])) for i in range(3))
                    blue9 = b9[2] > b9[1] and (b9[2] - b9[0]) >= 60
                    cr9 = contrast_white(b9)
                    cr_ok9 = BG_CR_MIN <= cr9 <= BG_CR_MAX
                    ck("F9:变异（底板刷%s）后 H3 判红" % nm9,
                       not (blue9 and cr_ok9),
                       "底板(%.0f,%.0f,%.0f) 蓝调=%s 对比度=%.2f:1 区间内=%s"
                       % (b9[0], b9[1], b9[2], blue9, cr9, cr_ok9))

                # F10：把底板刷回 v1.2.59 亮青 ⇒ 必须判红（老板已明确要更深）
                #      ★ 这条守卫的是「老板的定稿意图」而非「技术正确性」：
                #        v1.2.59 亮青是合法的蓝调，但对比度 1.45:1 低于下限
                #        ⇒ 若有人改回亮青，H3 必须红。
                m = arr0.copy()
                m[plate0, 0] = 140; m[plate0, 1] = 226; m[plate0, 2] = 255
                s10 = m[:, :, 3] >= 250
                b10 = tuple(float(np.median(m[:, :, i][s10])) for i in range(3))
                cr10 = contrast_white(b10)
                ck("F10:变异（底板改回 v1.2.59 亮青）后 H3 判红",
                   not (BG_CR_MIN <= cr10 <= BG_CR_MAX),
                   "变异后底板(%.0f,%.0f,%.0f) 对比度 %.2f:1（下限 %.1f）"
                   % (b10[0], b10[1], b10[2], cr10, BG_CR_MIN))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 62)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
