# -*- coding: utf-8 -*-
"""生成 v1.2.58 定稿图标：亮青底 + V4 蓝紫渐变模块 + 白色牛头 + 模块群右移 5px。

★ 落地方式：在**现有位图**上反解覆盖率再重绘，不重新生成。
  原因：现有 ICON_256.PNG 不是 tools/fnhub_logo_generate.py 任何变体的产物
  （实测几何 IoU 仅 0.08~0.09）⇒ 重新生成会改掉老板 v1.2.56 定稿的布局。

★ 两个尺寸分别处理（实测 64px **不是** 256px 的任何标准下采样：
  LANCZOS 的 alpha 最接近但 RGB maxdiff=255；连通域 256 有 22 个、64 只有 9 个）
  · 256px：在原位图上反解 cov → 换色 → 模块层右移 5px
  · 64px ：从 256 的 cov 下采样（LANCZOS）→ 换色，alpha 用 64 原图的
           ⇒ 7 个模块在 64px 下物理粘连成 5 个连通域，
             所以着色**不按连通域**而按「归一化位置最近的方块」，
             保证 7 色在两个尺寸下都完整。

★ 铁律：alpha 通道零改动（底板圆角形状 = v1.2.56 定稿）。
"""
import numpy as np
from PIL import Image

GRAD_TOP = (140, 226, 255)
GRAD_BOT = (56, 168, 246)
HEAD_FG = (255, 255, 255)
MODS = [(24, 84, 214), (56, 74, 218), (88, 66, 222), (120, 58, 226),
        (150, 52, 230), (180, 48, 234), (206, 46, 238)]
SHIFT_256 = 5.0
Y_SPLIT_256 = 150


def load(p):
    return np.asarray(Image.open(p).convert("RGBA")).astype(float)


def fit_bg(a):
    al = a[:, :, 3]; rgb = a[:, :, :3]; H, W = al.shape
    ys, cols = [], []
    for y in range(H):
        m = (al[y] >= 250) & (rgb[y, :, 0] < 100)
        if m.sum() >= 8:
            ys.append(y); cols.append(np.median(rgb[y][m], axis=0))
    ys = np.array(ys, float); cols = np.array(cols, float)
    yy = np.arange(H, dtype=float)
    bg = np.zeros((H, W, 3))
    for k in range(3):
        bg[:, :, k] = np.polyval(np.polyfit(ys, cols[:, k], 1), yy)[:, None]
    return bg


def solve_cov(a, bg):
    cov = np.clip((a[:, :, 0] - bg[:, :, 0]) / (255.0 - bg[:, :, 0]), 0.0, 1.0)
    cov[a[:, :, 3] < 250] = 0.0
    return cov


def components(mask):
    from collections import deque
    H, W = mask.shape
    lab = np.zeros((H, W), dtype=int); n = 0; boxes = []
    for y in range(H):
        for x in range(W):
            if mask[y, x] and lab[y, x] == 0:
                n += 1; q = deque([(y, x)]); lab[y, x] = n
                y0 = y1 = y; x0 = x1 = x; area = 0
                while q:
                    cy, cx = q.popleft(); area += 1
                    y0 = min(y0, cy); y1 = max(y1, cy); x0 = min(x0, cx); x1 = max(x1, cx)
                    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < H and 0 <= nx < W and mask[ny, nx] and lab[ny, nx] == 0:
                            lab[ny, nx] = n; q.append((ny, nx))
                boxes.append(dict(id=n, area=area, y0=y0, y1=y1 + 1, x0=x0, x1=x1 + 1))
    return lab, boxes


def split_layers(cov, y_split):
    lab, boxes = components(cov > 0.5)
    mod = np.zeros(cov.shape, bool); head = np.zeros(cov.shape, bool)
    for b in boxes:
        m = lab == b["id"]
        (head if b["y0"] >= y_split else mod).__ior__(m)
    return cov * mod, cov * head, boxes


def shift_right(layer, px):
    if px == 0:
        return layer.copy()
    i = int(np.floor(px)); f = px - i
    out = np.zeros_like(layer)
    if i > 0:
        out[:, i:] = layer[:, :-i]
    else:
        out = layer.copy()
    if f > 1e-6:
        sh = np.zeros_like(out); sh[:, 1:] = out[:, :-1]
        out = (1 - f) * out + f * sh
    return out


def ds(layer, size):
    im = Image.fromarray((np.clip(layer, 0, 1) * 255).astype(np.uint8), "L")
    return np.asarray(im.resize((size, size), Image.LANCZOS)).astype(float) / 255.0


def color_map(size, centers256):
    s = 256.0 / size
    yy, xx = np.mgrid[0:size, 0:size]
    X = (xx + 0.5) * s; Y = (yy + 0.5) * s
    d = [(X - cx) ** 2 + (Y - cy) ** 2 for cx, cy in centers256]
    return np.array(MODS, float)[np.argmin(np.stack(d, 0), 0)]


def compose(size, a_orig, mod_cov, head_cov, centers256):
    H = W = size
    t = (np.arange(H, dtype=float) / max(1, H - 1))[:, None]
    img = np.zeros((H, W, 3))
    for k in range(3):
        img[:, :, k] = GRAD_TOP[k] + (GRAD_BOT[k] - GRAD_TOP[k]) * t
    c = head_cov[:, :, None]
    img = img * (1 - c) + np.array(HEAD_FG, float) * c
    cm = mod_cov[:, :, None]
    img = img * (1 - cm) + color_map(size, centers256) * cm
    out = np.zeros((H, W, 4), dtype=np.uint8)
    out[:, :, :3] = np.clip(img, 0, 255)
    out[:, :, 3] = a_orig[:, :, 3].astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def main():
    a256 = load("ICON_256.PNG")
    bg = fit_bg(a256)
    cov = solve_cov(a256, bg)
    cov_mod, cov_head, boxes = split_layers(cov, Y_SPLIT_256)
    big = sorted([b for b in boxes if b["area"] > 200 and b["y0"] < Y_SPLIT_256],
                 key=lambda b: (b["y0"], b["x0"]))
    assert len(big) == 7, len(big)
    centers = [((b["x0"] + b["x1"]) / 2.0 + SHIFT_256, (b["y0"] + b["y1"]) / 2.0) for b in big]
    mod_s = shift_right(cov_mod, SHIFT_256)

    out256 = compose(256, a256, mod_s, cov_head, centers)
    a64 = load("ICON.PNG")
    out64 = compose(64, a64, ds(mod_s, 64), ds(cov_head, 64), centers)

    for im, src, tag in ((out256, a256, "256"), (out64, a64, "64")):
        al_n = np.asarray(im)[:, :, 3].astype(int)
        al_o = src[:, :, 3].astype(int)
        d = int(np.abs(al_n - al_o).max())
        assert d == 0, "%s alpha 差异 %d" % (tag, d)
        print("%s: alpha 最大差 = %d（底板形状零改动 ✅）" % (tag, d))

    out256.save("/tmp/logotest/OUT_256.png")
    out64.save("/tmp/logotest/OUT_64.png")
    print("已生成 /tmp/logotest/OUT_256.png / OUT_64.png")


if __name__ == "__main__":
    main()
