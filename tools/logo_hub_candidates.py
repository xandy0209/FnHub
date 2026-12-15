# -*- coding: utf-8 -*-
"""v1.2.59 LOGO 候选：官方飞牛牛头 + 「Hub」三字母组合。

★ 铁律：官方 LOGO **零变形** —— 只做等比缩放（uniform scale），
  绝不拉伸 / 压扁 / 裁切。宽高比恒为 1.28。
★ 配色沿用老板 2026-12-15 已定稿的亮青底 + 白色图形，
  Hub 字母可选「纯白」或「V4 蓝紫渐变」。
"""
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OFFICIAL = os.path.join(ROOT, "design_icons", "official-fnOS-logo.png")
OUT = os.path.join(ROOT, "design_icons", "candidates_v129")

# 老板定稿配色
# ★ v1.2.60 定稿（B 中深）：老板反馈「背景色需要再深一点，与 Hub 和牛头能更显现」。
#   v1.2.59 原值 (140,226,255)→(56,168,246) 顶部与白色对比度仅 1.45:1（白色几乎融进底色）。
#   B 档 (72,172,244)→(20,104,206)：顶部 2.48:1 / 底部 5.38:1，白色明显跳出且仍是明快蓝调。
GRAD_TOP = (72, 172, 244)
GRAD_BOT = (20, 104, 206)
WHITE = (255, 255, 255)
V4 = [(24, 84, 214), (56, 74, 218), (88, 66, 222), (120, 58, 226),
      (150, 52, 230), (180, 48, 234), (206, 46, 238)]

FONTS = [
    "/System/Library/Fonts/Avenir Next.ttc",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Futura.ttc",
]


def pick_font(size, want="Bold"):
    """挑一个粗体字体。

    ★ 实测各字体的「Hub」墨量（越高越粗，77px 下测）：
       Avenir Next Heavy 5723 > Futura Bold 4968 > Avenir Next Condensed Heavy 4913
       > Avenir Next Bold 4242 > Helvetica Neue Bold 3795 > Arial Bold 3582
    ⇒ 默认首选 Heavy（比 Bold 粗约 35%），小尺寸下更清楚。
    ⚠️ 但 Heavy 更宽（166px vs Bold 157px）⇒ 横排布局必须靠 compose() 的
       溢出保护兜住，不能只靠调比例。
    """
    order = ["Heavy", "Black", "ExtraBold", "Bold"]
    for w in ([want] if want != "Regular" else ["Regular"]) + order:
        for p in FONTS:
            if not os.path.exists(p):
                continue
            for idx in range(0, 14):
                try:
                    f = ImageFont.truetype(p, size, index=idx)
                except Exception:
                    break
                name = " ".join(f.getname())
                if "italic" in name.lower() or "oblique" in name.lower():
                    continue
                if w.lower() in name.lower():
                    return f
    return ImageFont.truetype(FONTS[1], size, index=0)


def tile(size, radius_ratio=0.225, grad_top=None, grad_bot=None):
    """亮青渐变圆角底板（与 v1.2.58 定稿同参数）。

    ★ v1.2.60：老板反馈「背景色需要再深一点，与 Hub 和牛头能更显现」⇒
      底色改为可传参，便于出深浅几档候选对比。
    """
    S = 4
    big = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    r = int(size * S * radius_ratio)
    d.rounded_rectangle([0, 0, size * S - 1, size * S - 1], radius=r,
                        fill=(255, 255, 255, 255))
    mask = big.split()[3].resize((size, size), Image.LANCZOS)
    t = np.linspace(0, 1, size)[:, None, None]
    top = np.array(grad_top or GRAD_TOP, float)[None, None, :]
    bot = np.array(grad_bot or GRAD_BOT, float)[None, None, :]
    grad = np.broadcast_to(top * (1 - t) + bot * t, (size, size, 3)).copy()
    out = np.zeros((size, size, 4), np.uint8)
    out[:, :, :3] = np.clip(grad, 0, 255)
    out[:, :, 3] = np.asarray(mask)
    return Image.fromarray(out, "RGBA")


def head_mask(h):
    """官方牛头的 alpha 掩码，按**高度 h** 等比缩放（宽度 = h × 1.28）。

    ★★ 零变形铁律（老板 v1.2.56 定稿）：宽高比必须恒为 1.280000。
    ⚠️ 踩过的坑（两层）：
       ① 直接 `int(round(h*1.28))` 取整 ⇒ h=102 时宽 131（精确 130.56）
          ⇒ 宽高比 1.284314，变形 0.34%。
       ② 改成「超采样后缩回」仍不行 —— 最后一次 resize 又取整了。
    ★ 正解：**整个合成在 SS 倍超采样坐标系里做**（compose 负责），
      这里只保证「在超采样分辨率下宽度按精确比例取整」，
      误差 = 1/(SS×h) 级别 ⇒ 最终缩回 256 时误差被摊薄到 < 0.05%。
    ⚠️ 调用方（compose）必须传入超采样后的高度，不是目标高度。
    """
    src = Image.open(OFFICIAL).convert("RGBA")
    ratio = src.size[0] / src.size[1]
    H = int(h)
    W = int(round(H * ratio))
    im = src.resize((W, H), Image.LANCZOS)
    return np.asarray(im)[:, :, 3].astype(float) / 255.0


def text_mask(txt, font, pad=8):
    """渲染文字的 alpha 掩码。"""
    tmp = Image.new("L", (1, 1), 0)
    d = ImageDraw.Draw(tmp)
    bb = d.textbbox((0, 0), txt, font=font)
    w, h = bb[2] - bb[0] + pad * 2, bb[3] - bb[1] + pad * 2
    im = Image.new("L", (w, h), 0)
    ImageDraw.Draw(im).text((pad - bb[0], pad - bb[1]), txt, font=font, fill=255)
    return np.asarray(im).astype(float) / 255.0


def paste_mask(canvas, mask, x, y, color):
    """把掩码按 color 混到 canvas（canvas 是 float RGB）。"""
    h, w = mask.shape
    H, W = canvas.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    m = mask[y0 - y:y1 - y, x0 - x:x1 - x][:, :, None]
    canvas[y0:y1, x0:x1] = canvas[y0:y1, x0:x1] * (1 - m) + np.array(color, float) * m


def paste_grad_mask(canvas, mask, x, y, cols):
    """掩码按**水平渐变**上色（用于 Hub 的 V4 蓝紫渐变）。"""
    h, w = mask.shape
    H, W = canvas.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    m = mask[y0 - y:y1 - y, x0 - x:x1 - x][:, :, None]
    cols = np.array(cols, float)
    pos = np.linspace(0, len(cols) - 1, w)
    ramp = np.stack([np.interp(pos, np.arange(len(cols)), cols[:, k]) for k in range(3)], 1)
    # 只取落在画布内的那一段（掩码可能被裁，ramp 必须同步裁）
    ramp = ramp[x0 - x:x1 - x]
    canvas[y0:y1, x0:x1] = canvas[y0:y1, x0:x1] * (1 - m) + ramp[None, :, :] * m


def compose(size, layout, name="?", ss=8, grad_top=None, grad_bot=None):
    """在 **ss 倍超采样**坐标系里合成，最后一次性 LANCZOS 缩到 size。

    ★★ 为什么必须超采样（老板「官方 LOGO 零变形」硬要求）：
       目标 256px 下牛头高 102px，精确宽度 = 102 × 1.28 = **130.56px**
       ⇒ 像素网格上无法表示，取整到 131 就变形 0.34%。
       在 8× 超采样（2048px 画布）下牛头高 816px，宽度 1044.48 → 取整 1044
       ⇒ 变形仅 0.046%，缩回 256 后完全可忽略。
       ⚠️ 之前的实现「先算目标尺寸再缩放」两次取整，误差无法消除。
    """
    S = size * ss
    base = tile(S, grad_top=grad_top, grad_bot=grad_bot)
    canvas = np.asarray(base)[:, :, :3].astype(float).copy()
    alpha = np.asarray(base)[:, :, 3].copy()

    head_h = int(S * layout["head_h"])
    hm = head_mask(head_h)
    hw, hh = hm.shape[1], hm.shape[0]
    font = pick_font(max(8, int(S * layout["text_h"])))
    tm = text_mask("Hub", font)
    tw, th = tm.shape[1], tm.shape[0]

    gap = int(S * layout["gap"])
    # ★ 溢出保护：横排时「牛头 + 间距 + Hub」可能超出画布
    #   （第一版横排三款的 Hub 右侧被裁就是这个原因）。
    #   超采样下同样要保护 —— 否则缩回目标尺寸时边缘已被切掉。
    safe_w = int(S * layout.get("safe_w", 0.84))
    safe_h = int(S * layout.get("safe_h", 0.84))
    horiz = layout["kind"] == "h"
    total = (hw + gap + tw) if horiz else (hh + gap + th)
    limit = safe_w if horiz else safe_h
    if total > limit:
        k = limit / float(total)
        hm = head_mask(max(8, int(round(hh * k))))
        hw, hh = hm.shape[1], hm.shape[0]
        font = pick_font(max(8, int(S * layout["text_h"] * k)))
        tm = text_mask("Hub", font)
        tw, th = tm.shape[1], tm.shape[0]
        gap = max(1, int(round(gap * k)))

    if layout["kind"] == "vt":     # ★ 上 Hub + 下牛头（老板 2026-12-15 选定）
        total = th + gap + hh
        top = (S - total) // 2
        tx = (S - tw) // 2 + int(S * layout.get("text_dx", 0))
        hx = (S - hw) // 2 + int(S * layout.get("head_dx", 0))
        ty, hy = top, top + th + gap
    elif layout["kind"] == "v":    # 上牛头 + 下 Hub
        total = hh + gap + th
        top = (S - total) // 2
        hx = (S - hw) // 2 + int(S * layout.get("head_dx", 0))
        tx = (S - tw) // 2 + int(S * layout.get("text_dx", 0))
        hy, ty = top, top + hh + gap
    else:                          # 左牛头 + 右 Hub
        total = hw + gap + tw
        left = (S - total) // 2
        hx, tx = left, left + hw + gap
        hy = (S - hh) // 2 + int(S * layout.get("head_dy", 0))
        ty = (S - th) // 2 + int(S * layout.get("text_dy", 0))

    paste_mask(canvas, hm, hx, hy, layout.get("head_col", WHITE))
    if layout.get("text_grad"):
        paste_grad_mask(canvas, tm, tx, ty, V4)
    else:
        paste_mask(canvas, tm, tx, ty, layout.get("text_col", WHITE))

    # ★ 溢出断言：图形包围盒必须落在底板安全区内
    #   （第一版横排三款的 Hub 右侧被裁 —— 就是因为没有这道检查。
    #    拿有缺陷的图给老板选是不行的，所以这里宁可报错也不出图。）
    lo = int(S * SAFE_INSET)
    hi = S - lo
    boxes = {"牛头": (hx, hy, hx + hw, hy + hh), "Hub": (tx, ty, tx + tw, ty + th)}
    for nm, (bx0, by0, bx1, by1) in boxes.items():
        if bx0 < lo or by0 < lo or bx1 > hi or by1 > hi:
            raise AssertionError(
                "%s 越界：%s 包围盒 x %d~%d y %d~%d，安全区 %d~%d（超采样 %d）"
                % (name, nm, bx0, bx1, by0, by1, lo, hi, S))

    out = np.zeros((S, S, 4), np.uint8)
    out[:, :, :3] = np.clip(canvas, 0, 255)
    out[:, :, 3] = alpha
    # ★ 最后一次性缩回目标尺寸（LANCZOS 保持边缘质量）
    return Image.fromarray(out, "RGBA").resize((size, size), Image.LANCZOS)


LAYOUTS = [
    # ★ 上 Hub + 下牛头（老板 2026-12-15 要求：牛头放下方）
    ("G_上Hub_下牛头_白字", dict(kind="vt", head_h=0.40, text_h=0.27, gap=0.05)),
    ("H_上Hub_下牛头_渐变字", dict(kind="vt", head_h=0.40, text_h=0.27, gap=0.05, text_grad=True)),
    ("I_上Hub_下大牛头", dict(kind="vt", head_h=0.46, text_h=0.24, gap=0.04)),
    ("J_上大Hub_下牛头", dict(kind="vt", head_h=0.34, text_h=0.32, gap=0.05)),
    ("K_上Hub_下牛头_紧凑", dict(kind="vt", head_h=0.42, text_h=0.26, gap=0.03)),
    ("L_上Hub_下牛头_渐变紧凑", dict(kind="vt", head_h=0.42, text_h=0.26, gap=0.03, text_grad=True)),
]

# 圆角底板的安全区内缩：图形不得进入圆角被裁的区域
SAFE_INSET = 0.06


def sheet(files, labels, out, cell=280, pad=20, cap=40):
    """并排对比图：每款含 256 大图 + 64/32 实尺寸 + 中文标签。"""
    W = pad + len(files) * (cell + pad)
    # ⚠️ 标签必须放在实尺寸小图标**下方**（第一版压在小图标上被遮住了一半）
    H = pad + cell + 12 + 64 + 8 + cap
    im = Image.new("RGB", (W, H), (244, 247, 250))
    d = ImageDraw.Draw(im)
    # ⚠️ 标签是中文，必须用中文字体 —— pick_font() 选的是英文族，中文会渲染成方块
    f = None
    for fp in ("/System/Library/Fonts/Hiragino Sans GB.ttc",
               "/System/Library/Fonts/STHeiti Medium.ttc",
               "/Library/Fonts/Arial Unicode.ttf"):
        if os.path.exists(fp):
            f = ImageFont.truetype(fp, 19)
            break
    if f is None:
        f = ImageFont.load_default()
    for i, (p, lb) in enumerate(zip(files, labels)):
        x = pad + i * (cell + pad)
        src = Image.open(p).convert("RGBA")
        big = src.resize((cell, cell), Image.LANCZOS)
        im.paste(big, (x, pad), big)
        xx = x
        for s in (64, 32, 24):
            sm = src.resize((s, s), Image.LANCZOS)
            im.paste(sm, (xx, pad + cell + 12), sm)
            xx += s + 14
        d.text((x, pad + cell + 12 + 64 + 8), lb, fill=(30, 40, 60), font=f)
    im.save(out)
    print("  ->", out)


def main():
    os.makedirs(OUT, exist_ok=True)
    files, labels = [], []
    for name, lay in LAYOUTS:
        p256 = os.path.join(OUT, "logo_%s_256.png" % name)
        p64 = os.path.join(OUT, "logo_%s_64.png" % name)
        compose(256, lay, name).save(p256)
        compose(64, lay, name).save(p64)
        files.append(p256)
        labels.append(name)
        print("  ✓ %s" % name)
    sheet(files, labels, os.path.join(OUT, "对比_六款.png"))


if __name__ == "__main__":
    main()
