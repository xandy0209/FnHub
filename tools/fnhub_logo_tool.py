#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FnHub LOGO 设计工具 —— 基于 fnOS 官方 LOGO 矢量路径做几何组合。

★ 为什么手绘矢量而不用 AI 生成：
  老板要求「F 款的牛角重新设计，尽量与官方的 LOGO 图标结合」。
  AI 生成只能「模仿像」，**几何不可能与官方同源**。
  ⇒ 这里直接取官方 SVG 的 path 数据，用变换 + 布尔运算组合新图形
  ⇒ 保证「结合」是**数学意义上的同源**，不是视觉上的猜测。

官方 LOGO 构成（来自 logohub 抓取的官方 SVG）：
  · 子路径 1 = 「飞」字连笔主体（横竖折阶梯）
  · 子路径 2 = 左上角**牛角**（尖端朝上的弯月）
  官方基色 #3374DB
"""
import re
import math
from PIL import Image, ImageDraw, ImageChops

# ---------------------------------------------------------------------------
# 官方 path（原文照抄，不改任何坐标）
# ---------------------------------------------------------------------------
OFFICIAL_D = (
    "M39.3916 0C39.3916 0 41.5349 4.21968 40.553 6.67786C40.0504 7.9362 38.5932 "
    "9.43611 36.9963 9.43611H16.078C13.0714 9.43611 10.6341 11.8734 10.6341 14.88V30.1955"
    "C10.6341 32.4805 12.4864 34.3329 14.7714 34.3329H20.4657C21.9489 34.3329 23.1513 "
    "33.1305 23.1513 31.6472V28.1211H27.0804C28.5636 28.1211 29.766 26.9187 29.766 "
    "25.4355V22.3563C33.1388 22.3563 36.3201 20.7885 38.3747 18.1137L38.5726 17.856H27.9514"
    "C26.4681 17.856 25.2657 19.0584 25.2657 20.5417V23.0402C25.2657 23.3609 25.0057 "
    "23.6208 24.685 23.6208H21.3367C19.8534 23.6208 18.651 24.8232 18.651 26.3065V28.7882"
    "C18.651 29.365 18.1834 29.8326 17.6066 29.8326H16.1788C15.602 29.8326 15.1344 29.365 "
    "15.1344 28.7882V14.88C15.1344 14.3589 15.5568 13.9364 16.078 13.9364H38.448C41.4546 "
    "13.9364 43.8919 11.4991 43.8919 8.4925C43.8919 5.7605 42.7596 3.15069 40.7645 "
    "1.2843L39.3916 0ZM3.33893 6.69872C2.35708 4.24054 4.50029 0.0208569 4.50029 "
    "0.0208569L3.12742 1.30516C1.13232 3.17155 0 5.78135 0 8.51335C0 11.5199 2.43732 "
    "13.9573 5.4439 13.9573H6.77373V13.9358C6.77373 12.1934 7.42685 10.6035 8.50163 "
    "9.3977C4.9625 9.10792 3.7825 7.80925 3.33893 6.69872Z"
)

BRAND = (51, 116, 219)          # fnOS 官方基色 #3374DB
VIEW_W, VIEW_H = 43.89, 34.33   # 官方 viewBox


# ---------------------------------------------------------------------------
# 极简 SVG path 解析（只支持官方 path 用到的 M / C / L / H / V / Z）
# ---------------------------------------------------------------------------
def _bez(p0, p1, p2, p3, n=24):
    out = []
    for k in range(1, n + 1):
        t = k / n
        mt = 1 - t
        out.append((mt**3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t**3 * p3[0],
                    mt**3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t**3 * p3[1]))
    return out


def parse_path(d):
    """返回多边形列表（每个子路径一个 list of (x,y)）。"""
    tok_re = re.compile(r'([A-Za-z])|(-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)')
    toks = [(m.group(1), m.group(2)) for m in tok_re.finditer(d)]
    polys, cur = [], []
    x = y = sx = sy = 0.0
    i = 0
    while i < len(toks):
        c, _ = toks[i]
        if c is None:
            i += 1
            continue
        cmd = c
        i += 1
        if cmd in "Zz":
            if cur:
                polys.append(cur)
                cur = []
            x, y = sx, sy
            continue
        need = {"M": 2, "L": 2, "C": 6, "H": 1, "V": 1}[cmd.upper()]
        vals = []
        while len(vals) < need and i < len(toks) and toks[i][0] is None:
            vals.append(float(toks[i][1]))
            i += 1
        u = cmd.upper()
        if u == "M":
            if cur:
                polys.append(cur)
                cur = []
            x, y = vals[0], vals[1]
            sx, sy = x, y
            cur = [(x, y)]
        elif u == "L":
            x, y = vals[0], vals[1]
            cur.append((x, y))
        elif u == "H":
            x = vals[0]
            cur.append((x, y))
        elif u == "V":
            y = vals[0]
            cur.append((x, y))
        elif u == "C":
            x1, y1, x2, y2, x3, y3 = vals[:6]
            cur += _bez((x, y), (x1, y1), (x2, y2), (x3, y3))
            x, y = x3, y3
    if cur:
        polys.append(cur)
    return polys


# ---------------------------------------------------------------------------
# 几何变换
# ---------------------------------------------------------------------------
def transform(poly, scale=1.0, dx=0.0, dy=0.0, rot=0.0, ox=0.0, oy=0.0):
    """先绕 (ox,oy) 旋转，再缩放，再平移。"""
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    out = []
    for (px, py) in poly:
        vx, vy = px - ox, py - oy
        rx = vx * c - vy * s + ox
        ry = vx * s + vy * c + oy
        out.append((rx * scale + dx, ry * scale + dy))
    return out


def bbox(polys):
    xs = [p[0] for poly in polys for p in poly]
    ys = [p[1] for poly in polys for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def fit_to_box(polys, box_w, box_h, cx, cy, pad_ratio=0.12):
    """把图形等比缩放并居中到 (cx,cy) 的 box_w×box_h 区域。"""
    x0, y0, x1, y1 = bbox(polys)
    gw, gh = x1 - x0, y1 - y0
    avail_w = box_w * (1 - pad_ratio * 2)
    avail_h = box_h * (1 - pad_ratio * 2)
    s = min(avail_w / gw, avail_h / gh)
    ox, oy = (x0 + x1) / 2, (y0 + y1) / 2
    out = []
    for poly in polys:
        out.append([( (p[0] - ox) * s + cx, (p[1] - oy) * s + cy) for p in poly])
    return out, s


def rounded_rect_mask(size, box, radius):
    """生成一张 mask：box=(x0,y0,x1,y1) 的圆角矩形为 True。"""
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle(list(box), radius=radius, fill=255)
    return m


def render(polys, out_w=1024, out_h=None, bg=None, fg=BRAND, cut_masks=None,
           supersample=3, canvas_w=None, canvas_h=None):
    """
    渲染图形（多边形坐标 ⇒ 像素）。

    坐标系约定：
      · 多边形坐标活在 **逻辑坐标系**（canvas_w × canvas_h）里
      · canvas_w/canvas_h 决定逻辑画布大小（默认 = 输出像素大小，即 1:1）
      · out_w/out_h 决定**最终输出的像素尺寸**
      · 两套尺寸独立 ⇒ 同一份矢量数据可渲染成 64px 或 1024px 而不失真

    bg=None      ⇒ 输出透明底（RGBA）
    fg           ⇒ 前景色
    cut_masks    ⇒ list of PIL 'L' mask（与输出同像素尺寸），从图形里「挖掉」
    """
    canvas_w = float(canvas_w or out_w)
    canvas_h = float(canvas_h if canvas_h is not None else out_w)
    out_w = int(round(out_w))
    out_h = int(round(out_h if out_h is not None else out_w))

    SS = supersample
    sx = (out_w * SS) / canvas_w
    sy = (out_h * SS) / canvas_h

    img = Image.new("L", (out_w * SS, out_h * SS), 0)
    d = ImageDraw.Draw(img)
    for poly in polys:
        d.polygon([(x * sx, y * sy) for (x, y) in poly], fill=255)
    for m in (cut_masks or []):
        img = Image.composite(Image.new("L", img.size, 0), img,
                              m.resize(img.size, Image.LANCZOS))
    img = img.resize((out_w, out_h), Image.LANCZOS)

    if bg is None:
        out = Image.new("RGBA", img.size, (0, 0, 0, 0))
        col = Image.new("RGBA", img.size, fg + (255,))
        out.paste(col, (0, 0), img)
        out.putalpha(img)
        return out
    out = Image.new("RGB", img.size, bg)
    col = Image.new("RGB", img.size, fg)
    out.paste(col, (0, 0), img)
    return out


def make_tile(size=1024, radius_ratio=0.225, bg_top=None, bg_bottom=None, fg=BRAND):
    """圆角方形底板（应用图标 tile）—— 返回 size×size 的 RGBA。"""
    S = size * 3
    tile = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    r = int(S * radius_ratio)
    if bg_top is None:
        d.rounded_rectangle([0, 0, S - 1, S - 1], r, fill=fg + (255,))
    else:
        grad = Image.new("RGB", (1, S))
        gd = ImageDraw.Draw(grad)
        for i in range(S):
            t = i / max(1, S - 1)
            gd.point((0, i), tuple(int(bg_top[k] + (bg_bottom[k] - bg_top[k]) * t) for k in range(3)))
        grad = grad.resize((S, S))
        mask = Image.new("L", (S, S), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], r, fill=255)
        tile.paste(grad, (0, 0), mask)
    if S != size:
        tile = tile.resize((size, size), Image.LANCZOS)
    return tile


# ---------------------------------------------------------------------------
# 镜像 / 组合辅助
# ---------------------------------------------------------------------------
def mirror_x(poly, axis_x=0.0):
    """水平镜像（关于 x = axis_x 竖轴）。"""
    return [(2 * axis_x - x, y) for (x, y) in poly]


def mirror_y(poly, axis_y=0.0):
    """垂直镜像（关于 y = axis_y 横轴）。"""
    return [(x, 2 * axis_y - y) for (x, y) in poly]


def rot(poly, deg, ox, oy):
    """绕 (ox,oy) 旋转 deg 度。"""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    out = []
    for (px, py) in poly:
        vx, vy = px - ox, py - oy
        out.append((vx * c - vy * s + ox, vx * s + vy * c + oy))
    return out


def scale_to(poly, sx, sy=None, ox=0.0, oy=0.0):
    """以 (ox,oy) 为原点缩放。"""
    sy = sx if sy is None else sy
    return [((x - ox) * sx + ox, (y - oy) * sy + oy) for (x, y) in poly]


def move(poly, dx, dy):
    return [(x + dx, y + dy) for (x, y) in poly]


# ---------------------------------------------------------------------------
# mask 布尔运算
# ---------------------------------------------------------------------------
def dilate(mask, r):
    """膨胀（r 为半径，像素）。"""
    from PIL import ImageFilter
    k = r * 2 + 1
    return mask.filter(ImageFilter.MaxFilter(k))


def erode(mask, r):
    """腐蚀（r 为半径，像素）。"""
    from PIL import ImageFilter
    k = r * 2 + 1
    return mask.filter(ImageFilter.MinFilter(k))


def mask_from_polys(polys, size, canvas_w, canvas_h, supersample=4):
    """把多边形渲染成 L 掩膜（255 = 在图形内）。"""
    SS = supersample
    img = Image.new("L", (size * SS, size * SS), 0)
    d = ImageDraw.Draw(img)
    sx = (size * SS) / canvas_w
    sy = (size * SS) / canvas_h
    for poly in polys:
        d.polygon([(x * sx, y * sy) for (x, y) in poly], fill=255)
    return img.resize((size, size), Image.LANCZOS)


def union(masks):
    out = masks[0].copy()
    for m in masks[1:]:
        out = ImageChops.lighter(out, m)
    return out


def subtract(a, b):
    return ImageChops.subtract(a, b)


def intersect(a, b):
    return ImageChops.darker(a, b)


# ---------------------------------------------------------------------------
# 分组渲染（每组可独立裁剪）
# ---------------------------------------------------------------------------
def render_groups(groups, out_w=1024, out_h=1024, canvas_w=None, canvas_h=None,
                  bg=None, fg=BRAND, supersample=3):
    """
    groups: list of dict
        polys   : list of polygon (该组图形)
        clip    : None 或 (x0,y0,x1,y1) 逻辑坐标矩形 —— 只保留矩形内的部分
        cut     : None 或 (x0,y0,x1,y1) 逻辑坐标矩形 —— 挖掉矩形内的部分
    所有组用同一颜色 fg 绘制，先各自裁剪，再合并成一张掩膜。
    """
    canvas_w = float(canvas_w or out_w)
    canvas_h = float(canvas_h if canvas_h is not None else out_w)
    out_w, out_h = int(out_w), int(out_h)
    SS = supersample
    W, H = out_w * SS, out_h * SS
    sx, sy = W / canvas_w, H / canvas_h

    total = Image.new("L", (W, H), 0)
    for g in groups:
        m = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(m)
        for poly in g.get("polys", []):
            d.polygon([(x * sx, y * sy) for (x, y) in poly], fill=255)
        c = _clip_box(g.get("clip"), canvas_w, canvas_h)
        if c:
            cm = Image.new("L", (W, H), 0)
            ImageDraw.Draw(cm).rectangle(
                [c[0] * sx, c[1] * sy, c[2] * sx, c[3] * sy], fill=255)
            m = ImageChops.darker(m, cm)
        ct = _clip_box(g.get("cut"), canvas_w, canvas_h)
        if ct:
            cm = Image.new("L", (W, H), 0)
            ImageDraw.Draw(cm).rectangle(
                [ct[0] * sx, ct[1] * sy, ct[2] * sx, ct[3] * sy], fill=255)
            m = ImageChops.subtract(m, cm)
        total = ImageChops.lighter(total, m)

    img = total.resize((out_w, out_h), Image.LANCZOS)
    if bg is None:
        out = Image.new("RGBA", img.size, (0, 0, 0, 0))
        out.paste(Image.new("RGBA", img.size, fg + (255,)), (0, 0), img)
        out.putalpha(img)
        return out
    out = Image.new("RGB", img.size, bg)
    out.paste(Image.new("RGB", img.size, fg), (0, 0), img)
    return out


def groups_bbox(groups, effective=False):
    """
    计算 groups 的整体 bbox。
    effective=True 时考虑 clip / cut 裁切 —— 只统计「最终可见」的部分。
    （不这样做的话，被切掉的下半截仍会占位，导致可见图形在画布上偏移）
    """
    xs, ys = [], []
    for g in groups:
        polys = g.get("polys", [])
        if not polys:
            continue
        px = [p[0] for poly in polys for p in poly]
        py = [p[1] for poly in polys for p in poly]
        x0, y0, x1, y1 = min(px), min(py), max(px), max(py)
        if effective:
            c = g.get("clip")
            if c:
                x0, y0 = max(x0, c[0]), max(y0, c[1])
                x1, y1 = min(x1, c[2]), min(y1, c[3])
            ct = g.get("cut")
            if ct:
                # 挖掉矩形 (ct0,ct1)-(ct2,ct3)，可见部分按上下左右四块分别取
                cx0, cy0, cx1, cy1 = ct
                if (x0 + x1) / 2 > (cx0 + cx1) / 2:
                    x0 = max(x0, cx1)          # 主体在右 ⇒ 左边界被切
                else:
                    x1 = min(x1, cx0)          # 主体在左 ⇒ 右边界被切
                if (y0 + y1) / 2 > (cy0 + cy1) / 2:
                    y0 = max(y0, cy1)
                else:
                    y1 = min(y1, cy0)
        if x1 < x0 or y1 < y0:
            continue
        xs += [x0, x1]; ys += [y0, y1]
    if not xs:
        return 0.0, 0.0, 0.0, 0.0
    return min(xs), min(ys), max(xs), max(ys)


def _clip_box(box, canvas_w, canvas_h):
    """把逻辑坐标矩形与画布求交；无交集返回 None。"""
    if not box:
        return None
    x0 = max(0.0, min(box[0], box[2]))
    x1 = min(canvas_w, max(box[0], box[2]))
    y0 = max(0.0, min(box[1], box[3]))
    y1 = min(canvas_h, max(box[1], box[3]))
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def measure_groups(groups, canvas_w, canvas_h, px=480, supersample=2):
    """
    用实际栅格化测量 groups 的**可见** bbox（像素级，含裁切效果）。
    返回逻辑坐标下的 (x0,y0,x1,y1)。
    """
    SS = supersample
    W = H = px * SS
    sx, sy = W / canvas_w, H / canvas_h
    img = Image.new("L", (W, H), 0)
    for g in groups:
        m = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(m)
        for poly in g.get("polys", []):
            d.polygon([(x * sx, y * sy) for (x, y) in poly], fill=255)
        c = _clip_box(g.get("clip"), canvas_w, canvas_h)
        if c:
            cm = Image.new("L", (W, H), 0)
            ImageDraw.Draw(cm).rectangle(
                [c[0] * sx, c[1] * sy, c[2] * sx, c[3] * sy], fill=255)
            m = ImageChops.darker(m, cm)
        ct = _clip_box(g.get("cut"), canvas_w, canvas_h)
        if ct:
            cm = Image.new("L", (W, H), 0)
            ImageDraw.Draw(cm).rectangle(
                [ct[0] * sx, ct[1] * sy, ct[2] * sx, ct[3] * sy], fill=255)
            m = ImageChops.subtract(m, cm)
        img = ImageChops.lighter(img, m)
    img = img.resize((px, px), Image.LANCZOS)
    bb = img.getbbox()
    if not bb:
        return 0.0, 0.0, 0.0, 0.0
    return (bb[0] / px * canvas_w, bb[1] / px * canvas_h,
            bb[2] / px * canvas_w, bb[3] / px * canvas_h)


def place_groups(groups, out_w, out_h, pad=0.80, canvas_w=None, canvas_h=None):
    """
    按**可见像素** bbox 等比缩放并居中到输出画布（返回新的 groups）。
    canvas_w/canvas_h：groups 所在的逻辑坐标系（默认用 groups 自身 bbox 推出）。
    """
    if canvas_w is None:
        # 归一化：把整体平移到原点，让画布恰好覆盖所有图形
        rx0, ry0, rx1, ry1 = groups_bbox(groups, effective=False)
        dx, dy = -rx0, -ry0
        shifted = []
        for g in groups:
            ng = dict(g)
            ng["polys"] = [[(px + dx, py + dy) for (px, py) in poly]
                           for poly in g.get("polys", [])]
            for key in ("clip", "cut"):
                if g.get(key):
                    c = g[key]
                    ng[key] = (c[0] + dx, c[1] + dy, c[2] + dx, c[3] + dy)
            shifted.append(ng)
        groups = shifted
        canvas_w = max(1e-6, rx1 - rx0)
        canvas_h = max(1e-6, ry1 - ry0)
    x0, y0, x1, y1 = measure_groups(groups, canvas_w, canvas_h)
    gw, gh = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
    s = min(out_w * pad / gw, out_h * pad / gh)
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    out = []
    for g in groups:
        ng = dict(g)
        ng["polys"] = [[((px - mx) * s + out_w / 2, (py - my) * s + out_h / 2)
                        for (px, py) in poly] for poly in g.get("polys", [])]
        for key in ("clip", "cut"):
            if g.get(key):
                c = g[key]
                ng[key] = ((c[0] - mx) * s + out_w / 2, (c[1] - my) * s + out_h / 2,
                           (c[2] - mx) * s + out_w / 2, (c[3] - my) * s + out_h / 2)
        out.append(ng)
    return out
