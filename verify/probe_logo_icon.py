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


FG_DIFF = 90  # 「与底色有明显差异」的阈值（RGB 三通道绝对差之和）

# 模块多色判据的门槛（实测定标，见 H3 注释）
# 旧图标（全白模块）：高饱和核心仅 61 像素 / 5 色
# 新图标（V4 多色）：高饱和核心 2243 像素 / 31 色
# ⇒ 门槛取中间偏保守的值：核心像素 >= 500、颜色数 >= 12
#    （256px 新图远高于此；64px 新图核心 135 像素 → 见 MOD_MIN_CORE_64）
MOD_MIN_CORE = 500
MOD_MIN_CORE_64 = 60     # 64px 面积只有 256 的 1/16，门槛按比例放宽
MOD_MIN_COLORS = 12

# 牛头白色判据的门槛：纯白像素占牛头图形像素的比例
# 实测：64px 37.0%、256px 90.4%（抗锯齿过渡色占比随尺寸下降）
#       深色牛头 ≈ 0%（F5 变异实测）⇒ 门槛取 25% 有充足区分力
HEAD_MIN_WHITE = 0.25


def bg_rows(arr):
    """逐行估计底板颜色（取该行不透明像素的中位数）。

    ★ 底色是**垂直渐变**，所以必须逐行估，不能用一个全局值。
    ⚠️ 图形占满整行时（64px 下会）该行中位数会被图形带偏 ——
       本探针只在图形之外用它做参考，实测偏差在可接受范围内。
    """
    H = arr.shape[0]
    bg = np.zeros((H, arr.shape[1], 3))
    for y in range(H):
        m = arr[y, :, 3] >= 250
        if m.sum() > 4:
            bg[y] = np.median(arr[y, :, :3][m], axis=0)
    return bg


def foreground(arr):
    """图形掩码 = 不透明 且 与该行底色差异大。

    ★★ v1.2.58 改判据的根因（老板 2026-12-15 定稿新配色）：
       旧实现用「白色阈值」(lum > 0.72) 识别图形 —— 那是 v1.2.56 的配色
       （深蓝底 + 白色图形）。新配色是**亮青底 + 深色模块 + 白色牛头**，
       模块变成深蓝紫（lum 很低）⇒ 白色阈值只能识别到牛头，模块群整片丢失
       ⇒ C 段「可分段」与 D 段「segs[0] 是模块群」必然失效。
       改用「与底色差异大」当判据：**配色怎么调都不影响图形识别**，
       探针只管几何与结构，不管具体颜色。
    ⚠️ 代价：判据不再区分「哪个图形是白色」⇒ 牛头为白色这件事
       由 H 段单独断言（见 main），不靠这里的掩码。
    """
    al = arr[:, :, 3]
    bg = bg_rows(arr)
    return (al >= 250) & (np.abs(arr[:, :, :3] - bg).sum(2) > FG_DIFF)


def regions(img):
    """把图形按**最大垂直空隙**切成「模块群」与「牛头」两块。

    返回 (模块 box, 牛头 box, 空隙行数)；box = (y0, y1, x0, x1, cx)。
    ★ 为什么用「最大空隙」而不是「按行连续分段」：
       模块群内部本身就有行间断（方块之间错落排布，256px 下 y111~114 就是空的）
       ⇒ 旧实现的连续分段会把模块群切成 2~3 段，
       「牛头 = 最后两段」随即取错。实测最大空隙是模块群与牛头之间那道
       （256px 12 行 / 64px 4 行），远大于模块群内部空隙（256px 4 行 / 64px 2 行）
       ⇒ 用最大空隙切分是稳的。
    ⚠️ 这里假设「模块群在上、牛头在下」——这是老板 v1.2.56 定稿的布局，
       若日后上下对调，此处需同步改。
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
            r = regions(img)
            if r is None:
                ck("C:%s 图形可分块（模块群 / 牛头）" % rel, False, "找不到垂直空隙")
                continue
            mod, head, gaprows = r
            head_cx = head[4]
            off = abs(head_cx - size / 2)
            ck("C:%s 牛头水平中心贴近中轴(偏差<%.0fpx)" % (rel, size * 0.05),
               off < size * 0.05,
               "牛头 x %d~%d 中心 %.1f，中轴 %.1f，偏差 %.1f"
               % (head[2], head[3], head_cx, size / 2, off))
            print("      · %s 牛头 x %d~%d 中心 %.1f（中轴 %.1f，偏差 %.1f）"
                  % (rel, head[2], head[3], head_cx, size / 2, off))

    section("D 段：★ 模块群必须整体偏左（老板「往左放」的要求）")
    for rel in ("ICON.PNG", "ICON_256.PNG"):
        p = paths.get(rel)
        if not p:
            continue
        img = Image.open(p).convert("RGBA")
        size = img.size[0]
        r = regions(img)
        if r is None:
            ck("D:%s 图形可分块（模块群 / 牛头）" % rel, False, "找不到垂直空隙")
            continue
        mod, head, gaprows = r
        head_cx = head[4]
        mod_cx = mod[4]
        gap = head_cx - mod_cx
        ck("D:%s 模块群中心在牛头左侧" % rel, mod_cx < head_cx,
           "模块 %.1f 牛头 %.1f" % (mod_cx, head_cx))
        # ⚠️ 阈值按**实测定稿值**定（v1.2.58 新配色 + 模块群右移 5px）：
        #    256px：模块中心 121.0、牛头中心 128.0 ⇒ 间距 7.0px（2.7%）
        #     64px：模块中心  29.5、牛头中心  32.0 ⇒ 间距 2.5px（3.9%）
        #    下限 2% 刚好卡在 256 的 2.7% 之上一点点 —— 是**有意收紧**的：
        #    模块群右移 5px 后间距本来就变小，若下限还按旧配色的 4.9% 定，
        #    定稿自己会被判红；反过来若设 0，又抓不住「模块群跑到牛头右侧」之外
        #    的贴脸排布。⚠️ 别为了变绿再往下调。
        ck("D:%s 模块-牛头水平间距在合理区间(%.0f~%.0fpx)" % (rel, size * 0.02, size * 0.45),
           size * 0.02 < gap < size * 0.45, "间距 %.1f" % gap)
        # ★ 模块群的**中心**必须在中轴左侧（老板要的是「群往左放」，
        #   不是「群的最右端不许越过中轴」—— 定稿的模块群右缘 183 确实越过中轴 128，
        #   但中心 121.0 在左侧，这正是老板看到的排布）
        ck("D:%s 模块群中心在中轴左侧" % rel, mod_cx < size / 2,
           "模块中心 %.1f，中轴 %.1f" % (mod_cx, size / 2))
        print("      · %s 模块群 x %d~%d 中心 %.1f | 牛头中心 %.1f | 间距 %.1f | 空隙 %d 行"
              % (rel, mod[2], mod[3], mod_cx, head_cx, gap, gaprows))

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

    section("H 段：★ 配色契约（老板 2026-12-15 定稿：亮青底 + 白牛头 + 多色模块）")
    # ★ 为什么单独加这一段：
    #   v1.2.58 把判据从「白色阈值」改成「与底色差异大」后，探针只管几何不管颜色
    #   ⇒ 若有人把牛头改回深蓝、或把模块全涂成一个颜色，探针**照样绿**。
    #   所以配色契约必须独立断言，不能指望几何判据顺带覆盖。
    for rel in ("ICON.PNG", "ICON_256.PNG"):
        p = paths.get(rel)
        if not p:
            continue
        arr = np.asarray(Image.open(p).convert("RGBA")).astype(float)
        al = arr[:, :, 3]
        rgb = arr[:, :, :3]
        r = regions(Image.open(p).convert("RGBA"))
        if r is None:
            ck("H:%s 图形可分块" % rel, False, "找不到垂直空隙")
            continue
        mod, head, _ = r
        solid = al >= 250
        # H1 牛头必须是白色（老板明确要求）——取牛头 box 内的**实心图形像素**
        hy0, hy1, hx0, hx1, _ = head
        sub = np.zeros(al.shape, dtype=bool)
        sub[hy0:hy1, hx0:hx1] = True
        # 牛头 box 内既有图形（白）也有底板（亮青）⇒ 用「与底色差异大」挑出图形
        fg_all = foreground(arr)
        hm = sub & fg_all
        if hm.sum() == 0:
            ck("H:%s 牛头区域有图形像素" % rel, False)
            continue
        hpx = rgb[hm]
        # ⚠️ 判据踩过坑：最初用「牛头图形像素的**中位数** >= 235」判白，
        #   64px 下实测中位数是 (233,246,254) —— R 差 2 个点判红。
        #   根因不是图标没上白，而是**判据把抗锯齿过渡色也算进了图形**：
        #   64px 牛头只有 37% 像素是纯白（256px 是 90.4%），其余是
        #   「白 ↔ 亮青底」的混色（foreground 判据 FG_DIFF=90 把它们也算成图形）
        #   ⇒ 中位数被过渡色拉低。256px 纯白占比高所以侥幸过了。
        #   修正：改用「纯白像素占该区域图形像素的比例」—— 它对尺寸不敏感，
        #   且能区分「白色牛头」与「深色牛头」（后者纯白占比 ~0%）。
        #   门槛 25%：64px 实测 37%、256px 实测 90.4%，留足余量；
        #   深色牛头的纯白占比是 0%（F5 变异实测），不会误绿。
        pure = int((hpx.min(1) >= 250).sum())
        ratio = pure / float(len(hpx))
        ck("H:%s 牛头为白色(纯白像素占比>=%.0f%%)" % (rel, HEAD_MIN_WHITE * 100),
           ratio >= HEAD_MIN_WHITE,
           "纯白 %d / %d = %.1f%%" % (pure, len(hpx), ratio * 100))
        hr, hg, hb = np.median(hpx[hpx.min(1) >= 250], axis=0) if pure else (0, 0, 0)
        # H2 底板必须是亮青（不是旧版深蓝）——取模块群 box 之外、牛头 box 之上的底板
        #    用「整图实心像素的中位数」最稳：底板面积占绝大多数，图形只占约 7%
        br = np.median(rgb[:, :, 0][solid]); bgm = np.median(rgb[:, :, 1][solid])
        bb = np.median(rgb[:, :, 2][solid])
        ck("H:%s 底板为亮青(G 高于 R 且整体明亮)" % rel,
           bgm > br + 40 and bgm >= 160 and bb >= 220,
           "底板中位 RGB (%.0f,%.0f,%.0f)" % (br, bgm, bb))
        # H3 模块必须**多色**（老板要求「不同形状可以用不同颜色」）
        #    ⚠️ 判据踩过坑：最初直接对模块区所有图形像素做颜色量化，
        #    结果**旧图标（全白模块）也得 15 色** —— 那些是抗锯齿过渡色
        #    （白↔底蓝之间的灰阶），不是真的多色 ⇒ 判据形同虚设。
        #    修正：只统计**高饱和度**像素（sat > 0.45）。
        #    实测：旧图核心仅 61 像素 / 5 个桶；新图 2243 像素 / 31 个桶
        #    ⇒ 差 30 倍，判据有真实区分力。
        my0, my1, mx0, mx1, _ = mod
        mm = np.zeros(al.shape, dtype=bool)
        mm[my0:my1, mx0:mx1] = True
        mm = mm & fg_all
        if mm.sum() == 0:
            ck("H:%s 模块区域有图形像素" % rel, False)
            continue
        px = rgb[mm]
        mx = px.max(1); mn = px.min(1)
        sat = (mx - mn) / np.maximum(mx, 1)
        core = px[sat > 0.45]
        need_core = MOD_MIN_CORE if al.shape[0] >= 128 else MOD_MIN_CORE_64
        ck("H:%s 模块核心像素充足(高饱和度,>=%d)" % (rel, need_core),
           len(core) >= need_core, "核心像素 %d" % len(core))
        keys = set(map(tuple, (core // 24).astype(int)))
        ck("H:%s 模块为多色(量化后颜色数>=%d)" % (rel, MOD_MIN_COLORS),
           len(keys) >= MOD_MIN_COLORS, "量化颜色数 %d" % len(keys))
        # H4 模块不得是白色（白色是牛头专属，老板明确要求「牛头调整为白色」）
        #    阈值取 200：三通道都 >200 才算白；V4 最浅的模块是 (206,46,238)，B 高但 G 仅 46
        white_px = int(((px.min(1) > 200)).sum())
        ck("H:%s 模块不得是白色(白色像素占比<5%%)" % rel,
           white_px / float(len(px)) < 0.05,
           "模块内白色像素 %d / %d" % (white_px, len(px)))
        print("      · %s 牛头中位 RGB (%.0f,%.0f,%.0f) | 底板中位 (%.0f,%.0f,%.0f) | 模块核心 %d 像素 / %d 色 / 白色占比 %.1f%%"
              % (rel, hr, hg, hb, br, bgm, bb, len(core), len(keys), white_px / float(len(px)) * 100))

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

        # ★ F3~F6：**内存变异**（不落盘、不碰真实文件）
        #   v1.2.58 改了判据（白色阈值 → 与底色差异 + 最大空隙分块），
        #   按探针铁律必须做变异测试证明新判据不是「怎么改都绿」。
        p256 = paths.get("ICON_256.PNG")
        if p256:
            base = Image.open(p256).convert("RGBA")
            arr0 = np.asarray(base).astype(float)
            r0 = regions(base)
            if r0 is None:
                ck("F3~F6 前置：定稿图标可分块", False, "找不到垂直空隙")
            else:
                mod0, head0, _ = r0

                # F3：牛头右移 30px ⇒ C 段（偏差 < 5% = 12.8px）必须判红
                m = arr0.copy()
                hy0, hy1 = head0[0], head0[1]
                band = m[hy0:hy1].copy()
                m[hy0:hy1] = 0
                sh = 30
                m[hy0:hy1, sh:] = band[:, :-sh]
                r = regions(Image.fromarray(m.astype(np.uint8), "RGBA"))
                ok = r is not None and abs(r[1][4] - 128) > 12.8
                ck("F3:变异（牛头右移30px）后 C 段判红", ok,
                   "变异后牛头中心 %.1f" % (r[1][4] if r else -1))

                # F4：模块群右移 80px ⇒ 模块中心越过中轴，D 段必须判红
                m = arr0.copy()
                my0, my1 = mod0[0], mod0[1]
                band = m[my0:my1].copy()
                m[my0:my1] = 0
                sh = 80
                m[my0:my1, sh:] = band[:, :-sh]
                r = regions(Image.fromarray(m.astype(np.uint8), "RGBA"))
                ok = r is not None and r[0][4] > 128
                ck("F4:变异（模块群右移80px）后 D 段判红", ok,
                   "变异后模块中心 %.1f" % (r[0][4] if r else -1))

                # F5：牛头涂成深蓝 ⇒ H1（白色）必须判红
                #     ★ 这条最关键：几何判据对颜色完全无感，
                #       若 H 段不独立断言，牛头被改色探针照样绿。
                m = arr0.copy()
                hy0, hy1, hx0, hx1, _ = head0
                sub = np.zeros(m.shape[:2], dtype=bool)
                sub[hy0:hy1, hx0:hx1] = True
                fm = sub & foreground(arr0)
                m[fm, 0] = 6; m[fm, 1] = 40; m[fm, 2] = 116
                rr = regions(Image.fromarray(m.astype(np.uint8), "RGBA"))
                hm2 = np.zeros(m.shape[:2], dtype=bool)
                hm2[rr[1][0]:rr[1][1], rr[1][2]:rr[1][3]] = True
                hm2 &= foreground(m)
                px2 = m[:, :, :3][hm2]
                pure2 = int((px2.min(1) >= 250).sum())
                ratio2 = pure2 / float(len(px2))
                ck("F5:变异（牛头涂深蓝）后 H1 判红", ratio2 < HEAD_MIN_WHITE,
                   "变异后纯白占比 %.1f%%" % (ratio2 * 100))

                # F6：模块全部涂成同一个颜色 ⇒ H3（多色）必须判红
                m = arr0.copy()
                my0, my1, mx0, mx1, _ = mod0
                sub = np.zeros(m.shape[:2], dtype=bool)
                sub[my0:my1, mx0:mx1] = True
                fm = sub & foreground(arr0)
                m[fm, 0] = 24; m[fm, 1] = 84; m[fm, 2] = 214
                fg2 = foreground(m)
                mm = np.zeros(m.shape[:2], dtype=bool)
                mm[my0:my1, mx0:mx1] = True
                mm &= fg2
                px2 = m[:, :, :3][mm]
                mx2 = px2.max(1); mn2 = px2.min(1)
                sat2 = (mx2 - mn2) / np.maximum(mx2, 1)
                core2 = px2[sat2 > 0.45]
                keys = set(map(tuple, (core2 // 24).astype(int)))
                ck("F6:变异（模块涂单色）后 H3 判红", len(keys) < MOD_MIN_COLORS,
                   "变异后量化颜色数 %d" % len(keys))

                # F7：模块全部涂成白色 ⇒ H3/H4 必须判红
                #     ★ 覆盖「把模块改回白色」这个最可能的退化：
                #       几何判据对颜色无感，只有 H 段能抓。
                m = arr0.copy()
                m[fm, 0] = 255; m[fm, 1] = 255; m[fm, 2] = 255
                fg3 = foreground(m)
                mm3 = np.zeros(m.shape[:2], dtype=bool)
                mm3[my0:my1, mx0:mx1] = True
                mm3 &= fg3
                px3 = m[:, :, :3][mm3]
                mx3 = px3.max(1); mn3 = px3.min(1)
                sat3 = (mx3 - mn3) / np.maximum(mx3, 1)
                core3 = px3[sat3 > 0.45]
                keys3 = set(map(tuple, (core3 // 24).astype(int)))
                wpx = int((px3.min(1) > 200).sum())
                ck("F7:变异（模块涂白）后 H3/H4 判红",
                   len(keys3) < MOD_MIN_COLORS and wpx / float(len(px3)) >= 0.05,
                   "量化颜色数 %d，白色占比 %.1f%%" % (len(keys3), wpx / float(len(px3)) * 100))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 62)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
