# -*- coding: utf-8 -*-
"""纯标准库 SVG → PNG 光栅化（Docker 桌面入口图标的 SVG 兜底）。

为什么要有这个模块
------------------
NAS（fnOS）上没有任何 SVG 渲染器（实测无 rsvg-convert / cairo / Chrome），
而越来越多的现代 Web 应用**只提供一个 SVG favicon**（如 MusicHub 的
`/favicon.svg`：没有 .ico、没有任何 PNG，且所有未知路径都回退成 index.html）。
老逻辑遇到 SVG 只能跳过 ⇒ 最终降级成 16×16 纯蓝占位图 ⇒ 桌面图标是
一张空白蓝图（老板 2026-12-18 反馈「musichub 发布到桌面的图标是一片空白蓝」）。

本模块用纯标准库（xml / math / zlib / struct）把常见图标类 SVG 渲染成
RGBA PNG。**只是兜底**：PNG / ICO 能直接拿到的路径完全不受影响。

支持的 SVG 子集（覆盖绝大多数图标）
----------------------------------
* 根元素：`viewBox`（或数字型 width/height）；非方形按比例居中、透明留边
* 形状：`rect`(含 rx/ry 圆角)、`circle`、`ellipse`、`line`、`polyline`、
  `polygon`、`path`（M/L/H/V/C/S/Q/T/A/Z，绝对+相对，曲线/圆弧转折线）
* 容器：`g`（继承 fill/stroke 等属性、累积 opacity）、`defs` 跳过
* 渐变：`linearGradient` / `radialGradient`（objectBoundingBox 与
  userSpaceOnUse；x1/y1/x2/y2、cx/cy/r、stop offset / stop-color / stop-opacity）
* 样式：fill / fill-opacity / fill-rule / stroke / stroke-width /
  stroke-opacity / opacity / style 内联声明
* 颜色：#rgb / #rgba / #rrggbb / #rrggbbaa / rgb() / rgba() / 常用命名色
* 变换：translate / scale / rotate / matrix / skewX / skewY（逐层累积）

不支持的（优雅降级：忽略对应元素；整体解析不了就返回 None）
----------------------------------------------------------
* `<style>` / class 选择器、clipPath / mask / filter、text、image、use、外链资源
* 抗锯齿用 2×2 超采样 + 像素中心覆盖（图标尺寸下足够平滑）
"""
from __future__ import print_function

import math
import re
import struct
import zlib
import xml.etree.ElementTree as ET

__all__ = ["svg_to_png"]

# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

_NAMED_COLORS = {
    "black": (0, 0, 0), "white": (255, 255, 255),
    "red": (255, 0, 0), "lime": (0, 255, 0), "blue": (0, 0, 255),
    "yellow": (255, 255, 0), "cyan": (0, 255, 255), "aqua": (0, 255, 255),
    "magenta": (255, 0, 255), "fuchsia": (255, 0, 255),
    "silver": (192, 192, 192), "gray": (128, 128, 128), "grey": (128, 128, 128),
    "maroon": (128, 0, 0), "olive": (128, 128, 0), "green": (0, 128, 0),
    "purple": (128, 0, 128), "teal": (0, 128, 128), "navy": (0, 0, 128),
    "orange": (255, 165, 0), "gold": (255, 215, 0), "pink": (255, 192, 203),
    "brown": (165, 42, 42), "coral": (255, 127, 80), "crimson": (220, 20, 60),
    "indigo": (75, 0, 130), "violet": (238, 130, 238), "tomato": (255, 99, 71),
    "skyblue": (135, 206, 235), "steelblue": (70, 130, 180),
    "dodgerblue": (30, 144, 255), "royalblue": (65, 105, 225),
    "forestgreen": (34, 139, 34), "seagreen": (46, 139, 87),
    "darkgreen": (0, 100, 0), "darkblue": (0, 0, 139),
    "darkgray": (169, 169, 169), "darkgrey": (169, 169, 169),
    "lightgray": (211, 211, 211), "lightgrey": (211, 211, 211),
    "whitesmoke": (245, 245, 245), "snow": (255, 250, 250),
    "beige": (245, 245, 220), "ivory": (255, 255, 240),
    "transparent": None,
}

_PRES_KEYS = (
    "fill", "fill-opacity", "fill-rule",
    "stroke", "stroke-opacity", "stroke-width",
    "color",
)

_SKIP_TAGS = {
    "defs", "lineargradient", "radialgradient", "stop", "title", "desc",
    "metadata", "style", "clippath", "mask", "pattern", "filter", "symbol",
    "marker", "script", "text", "tspan", "image",
}


def _local(tag):
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _num(v, default=0.0):
    if v is None:
        return default
    s = str(v).strip()
    m = re.match(r"^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", s)
    if not m:
        return default
    try:
        return float(m.group(0))
    except Exception:
        return default


def _clamp01(v):
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _parse_color(raw):
    """颜色字符串 → (r, g, b, a) 0..255；'none'/无法识别 → None。"""
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if not s or s in ("none", "transparent"):
        return None
    if s == "currentcolor":
        return (0, 0, 0, 255)
    if s.startswith("#"):
        h = s[1:]
        try:
            if len(h) == 3:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 255)
            if len(h) == 4:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16),
                        int(h[3] * 2, 16))
            if len(h) == 6:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
            if len(h) == 8:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16),
                        int(h[6:8], 16))
        except Exception:
            return None
        return None
    m = re.match(r"^rgba?\(([^)]*)\)$", s)
    if m:
        parts = [p.strip() for p in re.split(r"[,/\s]+", m.group(1).strip()) if p.strip()]
        if len(parts) < 3:
            return None
        vals = []
        for p in parts[:3]:
            try:
                if p.endswith("%"):
                    vals.append(int(round(float(p[:-1]) * 2.55)))
                else:
                    vals.append(int(round(float(p))))
            except Exception:
                return None
        a = 255
        if len(parts) >= 4:
            try:
                ap = parts[3]
                af = float(ap[:-1]) / 100.0 if ap.endswith("%") else float(ap)
                a = int(round(_clamp01(af) * 255))
            except Exception:
                a = 255
        return (max(0, min(255, vals[0])), max(0, min(255, vals[1])),
                max(0, min(255, vals[2])), max(0, min(255, a)))
    rgb = _NAMED_COLORS.get(s)
    if rgb is None:
        return None
    return (rgb[0], rgb[1], rgb[2], 255)


# ---------------------------------------------------------------------------
# 2D 仿射矩阵：(a, b, c, d, e, f) → x' = a*x + c*y + e, y' = b*x + d*y + f
# ---------------------------------------------------------------------------

_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mat_mul(m1, m2):
    """先应用 m2，再应用 m1。"""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (a1 * a2 + c1 * b2,
            b1 * a2 + d1 * b2,
            a1 * c2 + c1 * d2,
            b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1,
            b1 * e2 + d1 * f2 + f1)


def _apply(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


_TF_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")


def _parse_transform(text):
    if not text:
        return _IDENTITY
    m = _IDENTITY
    for mm in _TF_RE.finditer(text):
        name = mm.group(1).lower()
        args = [_num(v) for v in re.split(r"[,\s]+", mm.group(2).strip()) if v]
        t = None
        if name == "translate" and args:
            t = (1.0, 0.0, 0.0, 1.0, args[0], args[1] if len(args) > 1 else 0.0)
        elif name == "scale" and args:
            sx = args[0]
            sy = args[1] if len(args) > 1 else sx
            t = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif name == "rotate" and args:
            ang = math.radians(args[0])
            ca, sa = math.cos(ang), math.sin(ang)
            if len(args) >= 3:
                cx, cy = args[1], args[2]
                t = _mat_mul((1.0, 0.0, 0.0, 1.0, cx, cy),
                             _mat_mul((ca, sa, -sa, ca, 0.0, 0.0),
                                      (1.0, 0.0, 0.0, 1.0, -cx, -cy)))
            else:
                t = (ca, sa, -sa, ca, 0.0, 0.0)
        elif name == "matrix" and len(args) >= 6:
            t = tuple(args[:6])
        elif name == "skewx" and args:
            t = (1.0, 0.0, math.tan(math.radians(args[0])), 1.0, 0.0, 0.0)
        elif name == "skewy" and args:
            t = (1.0, math.tan(math.radians(args[0])), 0.0, 1.0, 0.0, 0.0)
        if t is not None:
            m = _mat_mul(m, t)
    return m


# ---------------------------------------------------------------------------
# path d 解析（转成折线子路径）
# ---------------------------------------------------------------------------

_PATH_TOK_RE = re.compile(
    r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _arc_to_points(x1, y1, rx, ry, phi_deg, large, sweep, x2, y2):
    """SVG 端点式圆弧 → 折线点列表（不含起点）。"""
    if abs(x1 - x2) < 1e-12 and abs(y1 - y2) < 1e-12:
        return []
    rx, ry = abs(rx), abs(ry)
    if rx < 1e-9 or ry < 1e-9:
        return [(x2, y2)]
    phi = math.radians(phi_deg % 360.0)
    cp, sp = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2.0, (y1 - y2) / 2.0
    x1p = cp * dx + sp * dy
    y1p = -sp * dx + cp * dy
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        sl = math.sqrt(lam)
        rx *= sl
        ry *= sl
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = 0.0
    if den > 1e-12:
        coef = math.sqrt(max(0.0, num / den))
        if bool(large) == bool(sweep):
            coef = -coef
    cxp = coef * rx * y1p / ry
    cyp = -coef * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2.0
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2.0

    def _ang(ux, uy, vx, vy):
        dot = ux * vx + uy * vy
        ln = math.hypot(ux, uy) * math.hypot(vx, vy)
        if ln < 1e-12:
            return 0.0
        a = math.acos(max(-1.0, min(1.0, dot / ln)))
        return -a if (ux * vy - uy * vx) < 0 else a

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    th1 = _ang(1.0, 0.0, ux, uy)
    dth = _ang(ux, uy, vx, vy)
    if not sweep and dth > 0:
        dth -= 2 * math.pi
    elif sweep and dth < 0:
        dth += 2 * math.pi
    n = max(4, min(64, int(math.ceil(abs(dth) / (math.pi / 12.0)))))
    pts = []
    for i in range(1, n + 1):
        th = th1 + dth * i / float(n)
        ex, ey = rx * math.cos(th), ry * math.sin(th)
        pts.append((cp * ex - sp * ey + cx, sp * ex + cp * ey + cy))
    pts[-1] = (x2, y2)
    return pts


def _parse_path(d):
    """d → [(points, closed)]，全部折线化（曲线 16 段、圆弧按角度细分）。"""
    if not d:
        return []
    toks = _PATH_TOK_RE.findall(d)
    i, n = 0, len(toks)
    subs = []
    cur_pts = None
    cx = cy = 0.0
    sx = sy = 0.0
    last_cmd = ""
    last_ctrl = None
    cmd = ""

    def _flush(closed_not_used=False):
        nonlocal cur_pts
        if cur_pts and len(cur_pts) >= 1:
            subs.append([cur_pts, False])
        cur_pts = None

    def _read(k):
        nonlocal i
        vals = []
        try:
            while len(vals) < k and i < n:
                t = toks[i]
                if re.match(r"^[A-Za-z]$", t):
                    break
                vals.append(float(t))
                i += 1
        except Exception:
            return None
        if len(vals) < k:
            return None
        return vals

    while i < n:
        t = toks[i]
        if re.match(r"^[A-Za-z]$", t):
            cmd = t
            i += 1
            if cmd in "Zz":
                if cur_pts is not None:
                    subs.append([cur_pts, True])
                    cur_pts = None
                cx, cy = sx, sy
                last_cmd = "Z"
                last_ctrl = None
                continue
        elif not cmd:
            break
        else:
            # 重复上一次命令：M 之后隐式 L
            if cmd in "Mm":
                cmd = "L" if cmd == "M" else "l"

        rel = cmd.islower()
        C = cmd.upper()
        if C == "M":
            v = _read(2)
            if v is None:
                break
            _flush()
            px = v[0] + (cx if rel else 0.0)
            py = v[1] + (cy if rel else 0.0)
            cx, cy = px, py
            sx, sy = px, py
            cur_pts = [(cx, cy)]
            last_cmd = "M"
            last_ctrl = None
        elif C == "L":
            v = _read(2)
            if v is None:
                break
            cx = v[0] + (cx if rel else 0.0)
            cy = v[1] + (cy if rel else 0.0)
            if cur_pts is None:
                cur_pts = [(cx, cy)]
            else:
                cur_pts.append((cx, cy))
            last_ctrl = None
        elif C == "H":
            v = _read(1)
            if v is None:
                break
            cx = v[0] + (cx if rel else 0.0)
            if cur_pts is None:
                cur_pts = [(cx, cy)]
            else:
                cur_pts.append((cx, cy))
            last_ctrl = None
        elif C == "V":
            v = _read(1)
            if v is None:
                break
            cy = v[0] + (cy if rel else 0.0)
            if cur_pts is None:
                cur_pts = [(cx, cy)]
            else:
                cur_pts.append((cx, cy))
            last_ctrl = None
        elif C in ("C", "S", "Q", "T"):
            if C == "C":
                v = _read(6)
                if v is None:
                    break
                x1, y1 = v[0] + (cx if rel else 0.0), v[1] + (cy if rel else 0.0)
                x2, y2 = v[2] + (cx if rel else 0.0), v[3] + (cy if rel else 0.0)
                x3, y3 = v[4] + (cx if rel else 0.0), v[5] + (cy if rel else 0.0)
                p0 = (cx, cy)
                steps = 16
                for s in range(1, steps + 1):
                    u = s / float(steps)
                    mu = 1.0 - u
                    px = (mu ** 3) * p0[0] + 3 * mu * mu * u * x1 + 3 * mu * u * u * x2 + u ** 3 * x3
                    py = (mu ** 3) * p0[1] + 3 * mu * mu * u * y1 + 3 * mu * u * u * y2 + u ** 3 * y3
                    if cur_pts is None:
                        cur_pts = [(p0[0], p0[1])]
                    cur_pts.append((px, py))
                last_ctrl = (x2, y2)
                cx, cy = x3, y3
            elif C == "S":
                v = _read(4)
                if v is None:
                    break
                x2, y2 = v[0] + (cx if rel else 0.0), v[1] + (cy if rel else 0.0)
                x3, y3 = v[2] + (cx if rel else 0.0), v[3] + (cy if rel else 0.0)
                p0 = (cx, cy)
                if last_cmd in ("C", "S") and last_ctrl:
                    x1, y1 = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
                else:
                    x1, y1 = cx, cy
                steps = 16
                for s in range(1, steps + 1):
                    u = s / float(steps)
                    mu = 1.0 - u
                    px = mu ** 3 * p0[0] + 3 * mu * mu * u * x1 + 3 * mu * u * u * x2 + u ** 3 * x3
                    py = mu ** 3 * p0[1] + 3 * mu * mu * u * y1 + 3 * mu * u * u * y2 + u ** 3 * y3
                    if cur_pts is None:
                        cur_pts = [(p0[0], p0[1])]
                    cur_pts.append((px, py))
                last_ctrl = (x2, y2)
                cx, cy = x3, y3
            elif C == "Q":
                v = _read(4)
                if v is None:
                    break
                x1, y1 = v[0] + (cx if rel else 0.0), v[1] + (cy if rel else 0.0)
                x2, y2 = v[2] + (cx if rel else 0.0), v[3] + (cy if rel else 0.0)
                p0 = (cx, cy)
                steps = 12
                for s in range(1, steps + 1):
                    u = s / float(steps)
                    mu = 1.0 - u
                    px = mu * mu * p0[0] + 2 * mu * u * x1 + u * u * x2
                    py = mu * mu * p0[1] + 2 * mu * u * y1 + u * u * y2
                    if cur_pts is None:
                        cur_pts = [(p0[0], p0[1])]
                    cur_pts.append((px, py))
                last_ctrl = (x1, y1)
                cx, cy = x2, y2
            elif C == "T":
                v = _read(2)
                if v is None:
                    break
                x2, y2 = v[0] + (cx if rel else 0.0), v[1] + (cy if rel else 0.0)
                p0 = (cx, cy)
                if last_cmd in ("Q", "T") and last_ctrl:
                    x1, y1 = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
                else:
                    x1, y1 = cx, cy
                steps = 12
                for s in range(1, steps + 1):
                    u = s / float(steps)
                    mu = 1.0 - u
                    px = mu * mu * p0[0] + 2 * mu * u * x1 + u * u * x2
                    py = mu * mu * p0[1] + 2 * mu * u * y1 + u * u * y2
                    if cur_pts is None:
                        cur_pts = [(p0[0], p0[1])]
                    cur_pts.append((px, py))
                last_ctrl = (x1, y1)
                cx, cy = x2, y2
        elif C == "A":
            v = _read(7)
            if v is None:
                break
            rx, ry, rot, large, sweep = v[0], v[1], v[2], int(v[3]), int(v[4])
            ex = v[5] + (cx if rel else 0.0)
            ey = v[6] + (cy if rel else 0.0)
            pts = _arc_to_points(cx, cy, rx, ry, rot, large, sweep, ex, ey)
            if cur_pts is None:
                cur_pts = [(cx, cy)]
            cur_pts.extend(pts)
            cx, cy = ex, ey
            last_ctrl = None
        else:
            break
        last_cmd = C
    if cur_pts and len(cur_pts) >= 1:
        subs.append([cur_pts, False])
    return [(pts, closed) for pts, closed in subs if pts]


# ---------------------------------------------------------------------------
# 图元（全部在「设备像素坐标」下）：rrect / ellipse / poly
# ---------------------------------------------------------------------------

def _axis_aligned(m):
    return abs(m[1]) < 1e-9 and abs(m[2]) < 1e-9


def _rrect_poly(cx, cy, hw, hh, r, m=None, n=8):
    """圆角矩形 → 折线点（可选再乘用户变换矩阵）。"""
    r = max(0.0, min(r, hw, hh))
    if r <= 1e-9:
        pts = [(cx - hw, cy - hh), (cx + hw, cy - hh),
               (cx + hw, cy + hh), (cx - hw, cy + hh)]
    else:
        pts = []
        corners = [
            (cx + hw - r, cy - hh + r, -math.pi / 2, 0.0),
            (cx + hw - r, cy + hh - r, 0.0, math.pi / 2),
            (cx - hw + r, cy + hh - r, math.pi / 2, math.pi),
            (cx - hw + r, cy - hh + r, math.pi, 1.5 * math.pi),
        ]
        for ccx, ccy, a0, a1 in corners:
            for i in range(n + 1):
                a = a0 + (a1 - a0) * i / float(n)
                pts.append((ccx + r * math.cos(a), ccy + r * math.sin(a)))
    if m is not None:
        pts = [_apply(m, x, y) for x, y in pts]
    return pts


def _ellipse_poly(cx, cy, rx, ry, m=None, n=48):
    pts = []
    for i in range(n):
        a = 2 * math.pi * i / float(n)
        pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    if m is not None:
        pts = [_apply(m, x, y) for x, y in pts]
    return pts


def _prim_bbox(prim):
    kind = prim[0]
    if kind == "rrect":
        _, cx, cy, hw, hh, _r = prim
        return (cx - hw, cy - hh, cx + hw, cy + hh)
    if kind == "ellipse":
        _, cx, cy, rx, ry = prim
        return (cx - rx, cy - ry, cx + rx, cy + ry)
    xs = []
    ys = []
    for pts, _closed in prim[1]:
        for x, y in pts:
            xs.append(x)
            ys.append(y)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _num_attr(el, key, default):
    v = el.attrib.get(key)
    if v is None:
        return default
    return _num(v, default)


def _build_shape(tag, el, m):
    """把 SVG 元素转成设备空间图元；不支持的返回 None。"""
    if tag == "rect":
        x = _num_attr(el, "x", 0.0)
        y = _num_attr(el, "y", 0.0)
        w = _num_attr(el, "width", 0.0)
        h = _num_attr(el, "height", 0.0)
        if w <= 0 or h <= 0:
            return None
        rx_raw = el.attrib.get("rx")
        ry_raw = el.attrib.get("ry")
        if rx_raw is None and ry_raw is None:
            rx = ry = 0.0
        elif rx_raw is None:
            rx = ry = max(0.0, _num(ry_raw))
        elif ry_raw is None:
            rx = ry = max(0.0, _num(rx_raw))
        else:
            rx, ry = max(0.0, _num(rx_raw)), max(0.0, _num(ry_raw))
        rx = min(rx, w / 2.0)
        ry = min(ry, h / 2.0)
        if _axis_aligned(m):
            x0, y0 = _apply(m, x, y)
            x1, y1 = _apply(m, x + w, y + h)
            X0, X1 = min(x0, x1), max(x0, x1)
            Y0, Y1 = min(y0, y1), max(y0, y1)
            cx, cy = (X0 + X1) / 2.0, (Y0 + Y1) / 2.0
            hw, hh = (X1 - X0) / 2.0, (Y1 - Y0) / 2.0
            rdx = rx * abs(m[0])
            rdy = ry * abs(m[3])
            if abs(rdx - rdy) < 0.02 or rdx < 1e-9:
                return ("rrect", cx, cy, hw, hh, max(rdx, rdy))
            # rx != ry 的椭圆角：退化成折线
            pts = []
            corners = [
                (x + w - rx, y + ry, -math.pi / 2, 0.0),
                (x + w - rx, y + h - ry, 0.0, math.pi / 2),
                (x + rx, y + h - ry, math.pi / 2, math.pi),
                (x + rx, y + ry, math.pi, 1.5 * math.pi),
            ]
            for ccx, ccy, a0, a1 in corners:
                for i in range(9):
                    a = a0 + (a1 - a0) * i / 8.0
                    pts.append((ccx + rx * math.cos(a), ccy + ry * math.sin(a)))
            pts = [_apply(m, px_, py_) for px_, py_ in pts]
            return ("poly", [(pts, True)])
        # 带旋转/斜切的圆角矩形 → 折线
        pts = _rrect_poly(x + w / 2.0, y + h / 2.0, w / 2.0, h / 2.0, max(rx, ry))
        pts = [_apply(m, px_, py_) for px_, py_ in pts]
        return ("poly", [(pts, True)])
    if tag in ("circle", "ellipse"):
        cx = _num_attr(el, "cx", 0.0)
        cy = _num_attr(el, "cy", 0.0)
        if tag == "circle":
            rx = ry = _num_attr(el, "r", 0.0)
        else:
            rx = _num_attr(el, "rx", 0.0)
            ry = _num_attr(el, "ry", 0.0)
        if rx <= 0 or ry <= 0:
            return None
        if _axis_aligned(m):
            cx2, cy2 = _apply(m, cx, cy)
            return ("ellipse", cx2, cy2, rx * abs(m[0]), ry * abs(m[3]))
        pts = _ellipse_poly(cx, cy, rx, ry, m)
        return ("poly", [(pts, True)])
    if tag == "line":
        x1, y1 = _num_attr(el, "x1", 0.0), _num_attr(el, "y1", 0.0)
        x2, y2 = _num_attr(el, "x2", 0.0), _num_attr(el, "y2", 0.0)
        return ("poly", [([_apply(m, x1, y1), _apply(m, x2, y2)], False)])
    if tag in ("polyline", "polygon"):
        nums = [_num(v) for v in re.split(r"[\s,]+", (el.attrib.get("points") or "").strip()) if v]
        pts = []
        for i in range(0, len(nums) - 1, 2):
            pts.append(_apply(m, nums[i], nums[i + 1]))
        if not pts:
            return None
        return ("poly", [(pts, tag == "polygon")])
    if tag == "path":
        subs = _parse_path(el.attrib.get("d") or "")
        if not subs:
            return None
        out = []
        for pts, closed in subs:
            out.append(([_apply(m, x, y) for x, y in pts], closed))
        return ("poly", out)
    return None


# ---------------------------------------------------------------------------
# 渐变
# ---------------------------------------------------------------------------

def _parse_stops(el):
    stops = []
    for ch in list(el):
        if _local(ch.tag) != "stop":
            continue
        off_raw = ch.attrib.get("offset")
        off = None
        if off_raw is not None:
            s = str(off_raw).strip()
            if s.endswith("%"):
                off = _num(s[:-1], 0.0) / 100.0
            else:
                off = _num(s, 0.0)
            off = _clamp01(off)
        col_raw = ch.attrib.get("stop-color")
        op_raw = ch.attrib.get("stop-opacity")
        style = ch.attrib.get("style")
        if style:
            for decl in style.split(";"):
                if ":" in decl:
                    k, v = decl.split(":", 1)
                    k = k.strip().lower()
                    if k == "stop-color":
                        col_raw = v.strip()
                    elif k == "stop-opacity":
                        op_raw = v.strip()
        rgba = _parse_color(col_raw if col_raw is not None else "black")
        if rgba is None:
            rgba = (0, 0, 0, 255)
        op = _clamp01(_num(op_raw, 1.0)) if op_raw is not None else 1.0
        stops.append([off, (rgba[0] / 255.0, rgba[1] / 255.0, rgba[2] / 255.0,
                            (rgba[3] / 255.0) * op)])
    if not stops:
        return []
    if stops[0][0] is None:
        stops[0][0] = 0.0
    if stops[-1][0] is None:
        stops[-1][0] = 1.0
    last = 0.0
    for st in stops:
        if st[0] is None:
            st[0] = last
        else:
            last = st[0]
    stops.sort(key=lambda x: x[0])
    return [(o, c) for o, c in stops]


def _collect_gradients(root):
    grads = {}
    for el in root.iter():
        tag = _local(el.tag)
        if tag not in ("lineargradient", "radialgradient"):
            continue
        gid = (el.attrib.get("id") or "").strip()
        if not gid:
            continue
        g = {"type": "linear" if tag == "lineargradient" else "radial",
             "units": (el.attrib.get("gradientUnits") or "objectBoundingBox").strip(),
             "stops": _parse_stops(el)}
        if g["type"] == "linear":
            g["x1"] = el.attrib.get("x1", "0%")
            g["y1"] = el.attrib.get("y1", "0%")
            g["x2"] = el.attrib.get("x2", "100%")
            g["y2"] = el.attrib.get("y2", "0%")
        else:
            g["cx"] = el.attrib.get("cx", "50%")
            g["cy"] = el.attrib.get("cy", "50%")
            g["r"] = el.attrib.get("r", "50%")
            g["fx"] = el.attrib.get("fx")
            g["fy"] = el.attrib.get("fy")
        grads[gid] = g
    return grads


def _grad_coord(raw, default_frac, base, span):
    """渐变坐标：支持 0.5 / 50% / 12（objectBoundingBox 下数字=比例）。"""
    if raw is None:
        return base + default_frac * span
    s = str(raw).strip()
    if s.endswith("%"):
        return base + _num(s[:-1], default_frac * 100.0) / 100.0 * span
    # userSpaceOnUse 下是绝对坐标；objectBoundingBox 下是 0..1 比例
    return base + _num(s, default_frac) * span


def _grad_user_coord(raw, default):
    if raw is None:
        return default
    s = str(raw).strip()
    if s.endswith("%"):
        return _num(s[:-1], default) / 100.0
    return _num(s, default)


def _build_paint(raw, grads, bbox, m, alpha_scale):
    """返回 (rgb, a) 常量，或 callable(px,py)->(r,g,b,a)；无填充返回 None。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.lower() == "none":
        return None
    ml = re.match(r"^url\(\s*#([^)]+)\s*\)$", s, re.I)
    if ml:
        g = grads.get(ml.group(1))
        if not g or not g["stops"]:
            return None
        if bbox is None:
            return None
        bx0, by0, bx1, by1 = bbox
        bw, bh = bx1 - bx0, by1 - by0
        stops = g["stops"]
        user = g["units"] == "userSpaceOnUse"
        if g["type"] == "linear":
            if user:
                x1, y1 = _grad_user_coord(g["x1"], 0.0), _grad_user_coord(g["y1"], 0.0)
                x2, y2 = _grad_user_coord(g["x2"], 1.0), _grad_user_coord(g["y2"], 0.0)
                p0 = _apply(m, x1, y1)
                p1 = _apply(m, x2, y2)
            else:
                p0 = (_grad_coord(g["x1"], 0.0, bx0, bw), _grad_coord(g["y1"], 0.0, by0, bh))
                p1 = (_grad_coord(g["x2"], 1.0, bx0, bw), _grad_coord(g["y2"], 0.0, by0, bh))
            dx, dy = p1[0] - p0[0], p1[1] - p0[1]
            den = dx * dx + dy * dy
            if den < 1e-12:
                c = stops[-1][1]
                return (c[0], c[1], c[2], c[3] * alpha_scale)
            ox, oy = p0
        else:
            if user:
                cx = _grad_user_coord(g["cx"], 0.5)
                cy = _grad_user_coord(g["cy"], 0.5)
                r = _grad_user_coord(g["r"], 0.5)
                cdev = _apply(m, cx, cy)
                # userSpaceOnUse 下半径按矩阵缩放近似
                sc = math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))
                ccx, ccy, rr = cdev[0], cdev[1], r * sc
            else:
                ccx = _grad_coord(g["cx"], 0.5, bx0, bw)
                ccy = _grad_coord(g["cy"], 0.5, by0, bh)
                rr = _grad_coord(g["r"], 0.5, 0.0, math.sqrt((bw * bw + bh * bh) / 2.0))
            if rr <= 1e-9:
                c = stops[-1][1]
                return (c[0], c[1], c[2], c[3] * alpha_scale)
        # LUT（32 级足够图标尺寸）
        lut_n = 32
        lut = []
        si = 0
        for k in range(lut_n + 1):
            t = k / float(lut_n)
            while si < len(stops) - 1 and t > stops[si + 1][0]:
                si += 1
            if si >= len(stops) - 1:
                c = stops[-1][1]
            elif t <= stops[0][0]:
                c = stops[0][1]
            else:
                o0, c0 = stops[si]
                o1, c1 = stops[si + 1]
                f = 0.0 if o1 <= o0 else (t - o0) / (o1 - o0)
                c = (c0[0] + (c1[0] - c0[0]) * f,
                     c0[1] + (c1[1] - c0[1]) * f,
                     c0[2] + (c1[2] - c0[2]) * f,
                     c0[3] + (c1[3] - c0[3]) * f)
            lut.append(c)
        if g["type"] == "linear":
            inv = 1.0 / den
            ox_, oy_, dx_, dy_ = ox, oy, dx * inv, dy * inv

            def _lin(px, py):
                t = (px - ox_) * dx_ + (py - oy_) * dy_
                if t <= 0.0:
                    c = lut[0]
                elif t >= 1.0:
                    c = lut[lut_n]
                else:
                    fi = t * lut_n
                    i0 = int(fi)
                    f = fi - i0
                    c0, c1 = lut[i0], lut[i0 + 1]
                    c = (c0[0] + (c1[0] - c0[0]) * f, c0[1] + (c1[1] - c0[1]) * f,
                         c0[2] + (c1[2] - c0[2]) * f, c0[3] + (c1[3] - c0[3]) * f)
                return (c[0], c[1], c[2], c[3] * alpha_scale)
            return _lin

        inv_r = 1.0 / rr

        def _rad(px, py):
            t = math.hypot(px - ccx, py - ccy) * inv_r
            if t <= 0.0:
                c = lut[0]
            elif t >= 1.0:
                c = lut[lut_n]
            else:
                fi = t * lut_n
                i0 = int(fi)
                f = fi - i0
                c0, c1 = lut[i0], lut[i0 + 1]
                c = (c0[0] + (c1[0] - c0[0]) * f, c0[1] + (c1[1] - c0[1]) * f,
                     c0[2] + (c1[2] - c0[2]) * f, c0[3] + (c1[3] - c0[3]) * f)
            return (c[0], c[1], c[2], c[3] * alpha_scale)
        return _rad
    rgba = _parse_color(s)
    if rgba is None:
        return None
    a = (rgba[3] / 255.0) * alpha_scale
    if a <= 0.0:
        return None
    return (rgba[0] / 255.0, rgba[1] / 255.0, rgba[2] / 255.0, a)


# ---------------------------------------------------------------------------
# 光栅化
# ---------------------------------------------------------------------------

def _rrect_sdf(prim, px, py):
    _k, cx, cy, hw, hh, r = prim
    qx = abs(px - cx) - hw + r
    qy = abs(py - cy) - hh + r
    mx = qx if qx > 0.0 else 0.0
    my = qy if qy > 0.0 else 0.0
    mn = qx if qx > qy else qy
    if mn > 0.0:
        mn = 0.0
    return math.hypot(mx, my) + mn - r


def _prim_inside(prim, px, py, evenodd):
    kind = prim[0]
    if kind == "rrect":
        return _rrect_sdf(prim, px, py) <= 0.0
    if kind == "ellipse":
        _, cx, cy, rx, ry = prim
        dx = (px - cx) / rx
        dy = (py - cy) / ry
        return dx * dx + dy * dy <= 1.0
    # poly
    winding = 0
    cross = 0
    for pts, _closed in prim[1]:
        n = len(pts)
        if n < 2:
            continue
        x1, y1 = pts[-1]
        for j in range(n):
            x2, y2 = pts[j]
            if y1 <= py:
                if y2 > py:
                    cr = (x2 - x1) * (py - y1) - (px - x1) * (y2 - y1)
                    if cr > 0.0:
                        winding += 1
                    if x1 + (py - y1) * (x2 - x1) / (y2 - y1) > px:
                        cross += 1
            else:
                if y2 <= py:
                    cr = (x2 - x1) * (py - y1) - (px - x1) * (y2 - y1)
                    if cr < 0.0:
                        winding -= 1
                    if x1 + (py - y1) * (x2 - x1) / (y2 - y1) > px:
                        cross += 1
            x1, y1 = x2, y2
    if evenodd:
        return (cross & 1) == 1
    return winding != 0


def _prim_stroke_hit(prim, px, py, hw):
    kind = prim[0]
    if kind == "rrect":
        return abs(_rrect_sdf(prim, px, py)) <= hw
    if kind == "ellipse":
        _, cx, cy, rx, ry = prim
        dx = (px - cx) / rx
        dy = (py - cy) / ry
        dist = (math.hypot(dx, dy) - 1.0) * (rx if rx < ry else ry)
        return abs(dist) <= hw
    hw2 = hw * hw
    for pts, closed in prim[1]:
        n = len(pts)
        if n < 2:
            continue
        last = n if closed else n - 1
        for i in range(last):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % n]
            dx = x2 - x1
            dy = y2 - y1
            if abs(dx) < 1e-12 and abs(dy) < 1e-12:
                qx, qy = px - x1, py - y1
                if qx * qx + qy * qy <= hw2:
                    return True
                continue
            t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            qx = x1 + t * dx - px
            qy = y1 + t * dy - py
            if qx * qx + qy * qy <= hw2:
                return True
    return False


def _render_prim(buf, S, prim, fill_fn, stroke_fn, stroke_hw_dev, evenodd, SS):
    bb = _prim_bbox(prim)
    if bb is None:
        return
    x0, y0, x1, y1 = bb
    pad = stroke_hw_dev if stroke_fn is not None else 0.0
    ix0 = max(0, int(math.floor(x0 - pad)))
    ix1 = min(S - 1, int(math.ceil(x1 + pad)))
    iy0 = max(0, int(math.floor(y0 - pad)))
    iy1 = min(S - 1, int(math.ceil(y1 + pad)))
    if ix0 > ix1 or iy0 > iy1:
        return
    n_s = SS * SS
    sstep = 1.0 / float(SS)
    offs = [(i + 0.5) * sstep for i in range(SS)]
    has_fill = fill_fn is not None
    has_stroke = stroke_fn is not None and stroke_hw_dev > 0.0
    kind = prim[0]
    inside_test = _prim_inside
    stroke_test = _prim_stroke_hit

    for iy in range(iy0, iy1 + 1):
        row_base = iy * S
        for ix in range(ix0, ix1 + 1):
            sr = sg = sb = sa = 0.0
            for oy in offs:
                py = iy + oy
                for ox in offs:
                    px = ix + ox
                    a_out = 0.0
                    r_out = g_out = b_out = 0.0
                    if has_fill and inside_test(prim, px, py, evenodd):
                        c = fill_fn(px, py)
                        a_out = c[3]
                        r_out = c[0] * a_out
                        g_out = c[1] * a_out
                        b_out = c[2] * a_out
                    if has_stroke and stroke_test(prim, px, py, stroke_hw_dev):
                        c2 = stroke_fn(px, py)
                        a2 = c2[3]
                        inv = 1.0 - a2
                        r_out = c2[0] * a2 + r_out * inv
                        g_out = c2[1] * a2 + g_out * inv
                        b_out = c2[2] * a2 + b_out * inv
                        a_out = a2 + a_out * inv
                    sr += r_out
                    sg += g_out
                    sb += b_out
                    sa += a_out
            if sa > 1e-9:
                inv_n = 1.0 / n_s
                a_s = sa * inv_n
                r_s = sr * inv_n
                g_s = sg * inv_n
                b_s = sb * inv_n
                idx = (row_base + ix) * 4
                inv_a = 1.0 - a_s
                buf[idx] = r_s + buf[idx] * inv_a
                buf[idx + 1] = g_s + buf[idx + 1] * inv_a
                buf[idx + 2] = b_s + buf[idx + 2] * inv_a
                buf[idx + 3] = a_s + buf[idx + 3] * inv_a


class _Ctx(object):
    def __init__(self, grads, S):
        self.grads = grads
        self.S = S
        self.items = []          # (prim, fill_fn, stroke_fn, hw_dev, evenodd)


def _collect(el, props, m, ctx, depth=0):
    if depth > 40:
        return
    tag = _local(el.tag)
    if not tag or tag in _SKIP_TAGS:
        return
    p = dict(props)
    for k in _PRES_KEYS:
        if k in el.attrib:
            p[k] = str(el.attrib[k]).strip()
    if "opacity" in el.attrib:
        p["_opacity"] = p.get("_opacity", 1.0) * _clamp01(_num(el.attrib.get("opacity"), 1.0))
    style = el.attrib.get("style")
    if style:
        for decl in style.split(";"):
            if ":" not in decl:
                continue
            k, v = decl.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k in _PRES_KEYS:
                p[k] = v
            elif k == "opacity":
                p["_opacity"] = p.get("_opacity", 1.0) * _clamp01(_num(v, 1.0))
    m2 = _mat_mul(m, _parse_transform(el.attrib.get("transform") or ""))
    if tag in ("g", "a", "switch", "svg"):
        for ch in list(el):
            _collect(ch, p, m2, ctx, depth + 1)
        return
    prim = _build_shape(tag, el, m2)
    if prim is None:
        return
    opacity = _clamp01(p.get("_opacity", 1.0))
    fill_raw = p.get("fill", "black")
    stroke_raw = p.get("stroke", "none")
    fop = _clamp01(_num(p.get("fill-opacity"), 1.0))
    sop = _clamp01(_num(p.get("stroke-opacity"), 1.0))
    rule = (p.get("fill-rule") or "nonzero").strip().lower()
    evenodd = rule == "evenodd"
    bb = _prim_bbox(prim)
    fill_fn = _build_paint(fill_raw, ctx.grads, bb, m2, fop * opacity)
    stroke_fn = _build_paint(stroke_raw, ctx.grads, bb, m2, sop * opacity)
    if isinstance(fill_fn, tuple):
        _fc = fill_fn
        fill_fn = (lambda px, py, _c=_fc: _c)
    if isinstance(stroke_fn, tuple):
        _sc = stroke_fn
        stroke_fn = (lambda px, py, _c=_sc: _c)
    sw_dev = 0.0
    if stroke_fn is not None:
        det = abs(m2[0] * m2[3] - m2[1] * m2[2])
        scale = math.sqrt(det) if det > 1e-12 else 1.0
        sw_dev = _num(p.get("stroke-width"), 1.0) * scale
        if sw_dev <= 0.0:
            stroke_fn = None
    if fill_fn is None and stroke_fn is None:
        return
    ctx.items.append((prim, fill_fn, stroke_fn, sw_dev, evenodd))


def _encode_png(width, height, rows):
    """rows: 每个元素是长度 width*4 的 RGBA bytes（无 filter 字节）。"""
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def svg_to_png(svg_bytes, size=256, supersample=2):
    """SVG 字节 → size×size RGBA PNG 字节；解析不了/空图返回 None。

    纯标准库实现，不依赖 PIL / cairo / 外部进程（NAS 上这些都没有）。
    """
    if not svg_bytes:
        return None
    try:
        text = svg_bytes.decode("utf-8", "replace") if isinstance(svg_bytes, bytes) else str(svg_bytes)
    except Exception:
        return None
    # 去掉 BOM / 前后空白
    text = text.lstrip("\ufeff \t\r\n")
    if "<svg" not in text.lower():
        return None
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except Exception:
        return None
    if _local(root.tag) != "svg":
        return None
    # 视口
    vb = None
    vb_raw = root.attrib.get("viewBox")
    if vb_raw:
        vals = [_num(v) for v in re.split(r"[,\s]+", vb_raw.strip()) if v]
        if len(vals) == 4 and vals[2] > 0 and vals[3] > 0:
            vb = (vals[0], vals[1], vals[2], vals[3])
    if vb is None:
        w = _num(root.attrib.get("width"), 0.0)
        h = _num(root.attrib.get("height"), 0.0)
        if w > 0 and h > 0:
            vb = (0.0, 0.0, w, h)
        else:
            # 既没有 viewBox 也没有数字尺寸（例如 <svg><rect/></svg>）→ 拒绝
            return None
    vx, vy, vw, vh = vb
    S = int(size)
    try:
        # 原始渲染分辨率 = S（SS 由 supersample 控制）
        scale = min(S / vw, S / vh)
        ox = (S - vw * scale) / 2.0 - vx * scale
        oy = (S - vh * scale) / 2.0 - vy * scale
        m_root = (scale, 0.0, 0.0, scale, ox, oy)
        grads = _collect_gradients(root)
        ctx = _Ctx(grads, S)
        root_props = {"fill": "black", "stroke": "none",
                      "_opacity": _clamp01(_num(root.attrib.get("opacity"), 1.0))}
        for k in _PRES_KEYS:
            if k in root.attrib:
                root_props[k] = str(root.attrib[k]).strip()
        for ch in list(root):
            _collect(ch, root_props, m_root, ctx)
        if not ctx.items:
            return None
        buf = [0.0] * (S * S * 4)
        SS = max(1, int(supersample))
        for prim, fill_fn, stroke_fn, sw_dev, evenodd in ctx.items:
            _render_prim(buf, S, prim, fill_fn, stroke_fn, sw_dev, evenodd, SS)
    except Exception:
        return None
    # 预乘 → 直通 alpha
    rows = []
    for y in range(S):
        row = bytearray(S * 4)
        base = y * S * 4
        for x in range(S):
            i = base + x * 4
            a = buf[i + 3]
            o = x * 4
            if a > 1e-6:
                inv = 1.0 / a
                r = buf[i] * inv
                g = buf[i + 1] * inv
                b = buf[i + 2] * inv
                row[o] = 0 if r <= 0 else (255 if r >= 1 else int(round(r * 255)))
                row[o + 1] = 0 if g <= 0 else (255 if g >= 1 else int(round(g * 255)))
                row[o + 2] = 0 if b <= 0 else (255 if b >= 1 else int(round(b * 255)))
                row[o + 3] = 255 if a >= 1 else int(round(a * 255))
            else:
                row[o] = row[o + 1] = row[o + 2] = row[o + 3] = 0
        rows.append(bytes(row))
    return _encode_png(S, S, rows)
