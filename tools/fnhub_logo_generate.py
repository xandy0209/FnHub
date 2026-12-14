#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FnHub 新 LOGO 生成器（方案 P）—— 缩小版飞牛 LOGO + 各向汇聚的能力模块。

★ 设计原则（老板定稿要求，按时间顺序累积）
  1. **飞牛原生 LOGO 图形完全不变** —— 官方 SVG 的两个子路径
     （左上牛角 + 「飞」字连笔主体）**原坐标直接使用**，零变形、零旋转，
     只做整体等比缩放（牛头调小）。
  2. LOGO 放在**下方**，作为所有能力的**汇聚目标**。
  3. 能力模块沿用 F 款（fnhub-f.png）的真实结构：
       · 圆角方块（旋转 45°，菱形朝向）
       · 每个方块右下方跟 1~2 枚**递减小圆点**
       · 方块**自由散落**，不排成直线
  4. 每个模块的尾点**朝向牛头汇聚中心**（各方向汇入，不是单方向流）。
  5. 模块数量**不写死** —— 开放点阵，后续加能力可增删而不破坏识别。

★ 用法
  python3 tools/fnhub_logo_generate.py                        # 生成全部候选
  python3 tools/fnhub_logo_generate.py --variant p1           # 只生成 p1
  python3 tools/fnhub_logo_generate.py --sizes 64 256 1024     # 指定尺寸
"""
import argparse
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fnhub_logo_tool import (  # noqa: E402
    BRAND, VIEW_W, VIEW_H, OFFICIAL_D, parse_path, bbox, scale_to, move,
    make_tile,
)
from PIL import Image, ImageDraw  # noqa: E402

# ---- 品牌配色（采样自 fnhub-f.png：蓝调渐变，上浅下深） -------------------
GRAD_TOP = (56, 140, 214)
GRAD_BOT = (30, 88, 168)
WHITE = (255, 255, 255)

_PATHS = parse_path(OFFICIAL_D)
HORN = _PATHS[1]      # 官方牛角（bbox 0,0.02 - 8.50,13.96）
BODY = _PATHS[0]      # 官方「飞」字连笔主体


# ---- 基础图形 -------------------------------------------------------------
def rrect_pts(cx, cy, w, h, rad=0.30, n=10):
    """圆角矩形轮廓点。"""
    x0, y0, x1, y1 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
    rr = min(w, h) * rad
    pts = []
    for (ox, oy, st) in [(x1 - rr, y0 + rr, -90), (x1 - rr, y1 - rr, 0),
                         (x0 + rr, y1 - rr, 90), (x0 + rr, y0 + rr, 180)]:
        for i in range(n + 1):
            a = math.radians(st + 90 * i / n)
            pts.append((ox + rr * math.cos(a), oy + rr * math.sin(a)))
    return pts


def circle_pts(cx, cy, r, n=24):
    return [(cx + r * math.cos(2 * math.pi * i / n),
             cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def module_toward(cx, cy, size, target, ndots=2, rot=45.0, dgap=0.58, d0=0.21):
    """
    F 款的一个「能力模块」= 圆角方块 + 朝汇聚中心方向的递减小圆点。

    cx, cy   —— 方块中心
    size     —— 方块边长
    target   —— 汇聚中心 (tx, ty)（牛头凹口所在）
    ndots    —— 尾随圆点数量
    rot      —— 方块旋转角（45° ⇒ 菱形朝向，与 F 款一致）
    dgap     —— 首枚尾点与方块边缘的间距（相对 size）
    d0       —— 首枚尾点半径（相对 size）
    """
    polys = []
    sq = rrect_pts(0, 0, size, size, 0.30)
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    polys.append([(x * c - y * s + cx, x * s + y * c + cy) for (x, y) in sq])

    tx, ty = target
    dx, dy = tx - cx, ty - cy
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    d = size * 0.72 + size * dgap
    r = size * d0
    for _ in range(ndots):
        polys.append(circle_pts(cx + ux * d, cy + uy * d, r))
        d += size * (0.42 + r * 0.9)
        r *= 0.72
    return polys


def official_scaled(s, cx, cy):
    """完整飞牛 LOGO（牛角 + 飞字）整体缩放 s 后整体居中于 (cx,cy)。"""
    h = scale_to(HORN, s, s, 0, 0)
    b = scale_to(BODY, s, s, 0, 0)
    allb = bbox([h, b])
    dx = cx - (allb[0] + allb[2]) / 2 - allb[0]
    dy = cy - (allb[1] + allb[3]) / 2 - allb[1]
    return [{"polys": [move(h, dx, dy)]}, {"polys": [move(b, dx, dy)]}]


# ---- 模块布局（1024 像素坐标系，规则三角阵列 —— 避免散乱） -------------
# (x, y, 边长, 尾点数)
# 老板要求「顶部的各个点太凌乱」⇒ 改为等宽三层阵列、尾点统一 1 枚。
LAYOUT_TRIANGLE = [
    (300, 155, 88, 1),
    (455, 155, 88, 1),
    (605, 155, 88, 1),
    (375, 305, 80, 1),
    (530, 305, 80, 1),
    (452, 450, 70, 1),
]

LAYOUT_ARC = [
    (310, 145, 88, 1),
    (465, 135, 82, 1),
    (610, 155, 74, 1),
    (355, 300, 76, 1),
    (510, 290, 68, 1),
    (430, 440, 60, 1),
]

LAYOUT_WIDE = [
    (300, 150, 90, 1),
    (450, 150, 90, 1),
    (600, 150, 90, 1),
    (375, 300, 78, 1),
    (525, 300, 78, 1),
    (450, 440, 66, 1),
]

K = 44.0 / 1024.0     # 1024px → 44 逻辑坐标


# ---- 方案定义 -------------------------------------------------------------
VARIANTS = {
    # q1：规则三角阵列（3+2+1），最整齐
    "q1": dict(logo_s=0.42, logo_cx=22.5, logo_cy=28.5,
               target=(16.0, 23.8), mod_dx=-0.5, mod_dy=-0.2,
               mod_scale=1.00, rot=45.0, dgap=0.72, d0=0.20,
               layout=LAYOUT_TRIANGLE),
    # q2：弧线阵列（3+2+1 错位），稍有机感
    "q2": dict(logo_s=0.42, logo_cx=22.5, logo_cy=28.5,
               target=(16.0, 23.8), mod_dx=-0.5, mod_dy=-0.2,
               mod_scale=0.98, rot=45.0, dgap=0.72, d0=0.20,
               layout=LAYOUT_ARC),
    # q3：等宽阵列，模块更大
    "q3": dict(logo_s=0.42, logo_cx=22.5, logo_cy=28.5,
               target=(16.0, 23.8), mod_dx=-0.5, mod_dy=-0.2,
               mod_scale=0.98, rot=45.0, dgap=0.72, d0=0.20,
               layout=LAYOUT_WIDE),
    # q4：规则阵列 + 飞牛 LOGO 最小（牛头调小到位）
    "q4": dict(logo_s=0.36, logo_cx=22.5, logo_cy=28.0,
               target=(16.0, 23.8), mod_dx=-0.5, mod_dy=0.0,
               mod_scale=1.06, rot=45.0, dgap=0.68, d0=0.21,
               layout=LAYOUT_TRIANGLE),
}


def build(**kw):
    """按方案参数构造渲染组。"""
    g = official_scaled(kw["logo_s"], kw["logo_cx"], kw["logo_cy"])
    for (x, y, s, nd) in kw["layout"]:
        cx = x * K * kw["mod_scale"] + kw["mod_dx"]
        cy = y * K * kw["mod_scale"] + kw["mod_dy"]
        size = s * K * kw["mod_scale"]
        g.append({"polys": module_toward(cx, cy, size, kw["target"],
                                         ndots=nd, rot=kw["rot"],
                                         dgap=kw["dgap"], d0=kw["d0"])})
    return g


def render(groups, size=1024, fg=WHITE, cw=44.0, ch=44.0, pad=0.94, bg="tile"):
    """
    渲染：直接在 44×44 逻辑坐标系里映射 —— 不做归一化，
    保证「官方 LOGO 图形完全不变」（只整体等比居中）。
    """
    SS = 3
    W = H = size * SS
    sc = min((W * pad) / cw, (H * pad) / ch)
    ox = W / 2 - (cw / 2) * sc
    oy = H / 2 - (ch / 2) * sc

    def mask_of(gs):
        img = Image.new("L", (W, H), 0)
        dd = ImageDraw.Draw(img)
        for g in gs:
            for poly in g["polys"]:
                dd.polygon([(x * sc + ox, y * sc + oy) for (x, y) in poly],
                           fill=255)
        return img.resize((size, size), Image.LANCZOS)

    if bg == "tile":
        canvas = make_tile(size, radius_ratio=0.225, bg_top=GRAD_TOP,
                           bg_bottom=GRAD_BOT, fg=BRAND)
    elif bg is None:
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    else:
        canvas = Image.new("RGBA", (size, size), bg + (255,))

    out = canvas.copy()
    for g in groups:
        out.paste(Image.new("RGBA", (size, size), g.get("fg", fg) + (255,)),
                  (0, 0), mask_of([g]))
    return out


def render_official(size=1024):
    """官方 LOGO 原图参照（官方基色单色）。"""
    SS = 3
    W = size * SS
    H = int(size * VIEW_H / VIEW_W) * SS
    img = Image.new("L", (W, H), 0)
    dd = ImageDraw.Draw(img)
    sx = W / VIEW_W
    sy = H / VIEW_H
    for poly in (HORN, BODY):
        dd.polygon([(x * sx, y * sy) for (x, y) in poly], fill=255)
    m = img.resize((size, int(size * VIEW_H / VIEW_W)), Image.LANCZOS)
    out = Image.new("RGBA", m.size, (0, 0, 0, 0))
    out.paste(Image.new("RGBA", m.size, BRAND + (255,)), (0, 0), m)
    out.putalpha(m)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", default=None, choices=sorted(VARIANTS))
    ap.add_argument("--sizes", nargs="*", type=int,
                    default=[1024, 512, 256, 128, 64])
    ap.add_argument("--outdir", default=None)
    args = ap.parse_args()

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    outdir = args.outdir or os.path.join(here, "design_icons")
    os.makedirs(outdir, exist_ok=True)

    names = [args.variant] if args.variant else sorted(VARIANTS)
    for name in names:
        groups = build(**VARIANTS[name])
        for S in args.sizes:
            img = render(groups, size=S)
            path = os.path.join(outdir, "fnhub-%s-%d.png" % (name, S))
            img.save(path)
            print("saved", path)
    if not args.variant:
        p = os.path.join(outdir, "official-fnOS-logo.png")
        render_official(1024).save(p)
        print("saved", p)


if __name__ == "__main__":
    main()
