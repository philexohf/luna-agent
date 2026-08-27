"""生成四女神主题背景占位图（v2.27，一次性资产脚本，结果可复现）。

输出：resources/bg/{artemis,ishtar,ostara,yaoji}.png（1920×1080，抽象渐变+纹样占位，
后续可替换为设计稿——/api/resources/bg 动态列目录，换图无需改代码）。

依赖：Pillow（gleamlm 环境已装）。用法：python scripts/gen_bg_placeholders.py
"""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw

W, H = 1920, 1080
OUT_DIR = Path(__file__).resolve().parent.parent / "resources" / "bg"


def lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def v_gradient(top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGBA", (W, H))
    px = img.load()
    for y in range(H):
        c = lerp(top, bottom, y / (H - 1))
        for x in range(W):
            px[x, y] = c + (255,)
    return img


def radial_glow(img: Image.Image, cx: float, cy: float, radius: float,
                color: tuple[int, int, int], alpha: float) -> None:
    """叠加一个中心径向光晕（背景主视觉）。"""
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    steps = 90
    for i in range(steps, 0, -1):
        r = radius * (i / steps)
        a = int(alpha * 255 * (1 - i / steps) ** 1.5)
        od.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color + (a,))
    img.alpha_composite(overlay)


def draw_ring(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float,
              width: int, color: tuple[int, int, int], alpha: int = 200) -> None:
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color + (alpha,), width=width)


def artemis() -> Image.Image:
    """寒冬：暗夜冰蓝渐变 + 霜月 + 冰晶星点。"""
    img = v_gradient((18, 28, 52), (9, 15, 28))
    radial_glow(img, W * 0.72, H * 0.3, 480, (127, 178, 255), 0.3)
    d = ImageDraw.Draw(img, "RGBA")
    cx, cy, r = W * 0.72, H * 0.3, 150
    draw_ring(d, cx, cy, r, 2, (232, 238, 252), 140)
    draw_ring(d, cx, cy, r + 26, 1, (232, 238, 252), 90)
    # 霜月（圆相减得到弯月）
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(232, 238, 252, 190))
    d.ellipse([cx - r * 0.62, cy - r * 0.78, cx + r * 0.62, cy + r * 0.78],
              fill=(18, 28, 52, 255))
    # 冰晶星点（十字星）
    for sx, sy, sr in ((0.12, 0.18, 2), (0.2, 0.62, 1.5), (0.08, 0.82, 2.5),
                       (0.9, 0.12, 2), (0.85, 0.7, 1.5), (0.5, 0.1, 1.5)):
        d.ellipse([W * sx - sr, H * sy - sr, W * sx + sr, H * sy + sr],
                  fill=(232, 238, 252, 170))
        d.line([W * sx - sr * 3, H * sy, W * sx + sr * 3, H * sy],
               fill=(232, 238, 252, 120), width=1)
        d.line([W * sx, H * sy - sr * 3, W * sx, H * sy + sr * 3],
               fill=(232, 238, 252, 120), width=1)
    return img


def ishtar() -> Image.Image:
    """两河星夜：暗赭→深红渐变 + 八角星（伊什塔尔之星）。"""
    img = v_gradient((34, 24, 14), (16, 10, 7))
    radial_glow(img, W * 0.3, H * 0.36, 520, (212, 162, 76), 0.26)
    d = ImageDraw.Draw(img, "RGBA")
    # 八角星（两个错位正方形叠成）
    cx, cy, outer, inner = W * 0.3, H * 0.36, 180, 72
    gold = (222, 178, 96, 210)
    for ang in (45, 0):
        pts = []
        for k in range(4):
            a = math.radians(ang + k * 90)
            pts.append((cx + outer * math.cos(a), cy + outer * math.sin(a)))
        d.polygon(pts, outline=gold, width=3)
    for k in range(4):
        a = math.radians(45 + k * 90)
        d.ellipse([cx + inner * math.cos(a) - 8, cy + inner * math.sin(a) - 8,
                   cx + inner * math.cos(a) + 8, cy + inner * math.sin(a) + 8],
                  fill=(192, 91, 60, 220))
    # 沙丘线
    for i, y in enumerate((0.72, 0.82, 0.9)):
        d.arc([-W * 0.2, H * (y - 0.08), W * 1.2, H * (y + 0.12)], 180, 360,
              fill=(212, 162, 76, 60 + i * 20), width=2)
    return img


def ostara() -> Image.Image:
    """春日：饱和柔粉→嫩绿渐变 + 绿粉花瓣。"""
    img = v_gradient((255, 214, 230), (230, 240, 230))
    radial_glow(img, W * 0.68, H * 0.32, 480, (233, 168, 190), 0.32)
    d = ImageDraw.Draw(img, "RGBA")
    petals = [
        (0.68, 0.32, 30, (233, 150, 178, 220)), (0.6, 0.24, 18, (233, 168, 190, 180)),
        (0.76, 0.24, 22, (240, 178, 198, 180)), (0.62, 0.4, 16, (226, 170, 186, 160)),
        (0.76, 0.4, 14, (226, 180, 196, 160)),
    ]
    for cx, cy, r, col in petals:
        # 五瓣花（简化：中心圆 + 四瓣椭圆）
        d.ellipse([W * cx - r, H * cy - r, W * cx + r, H * cy + r], fill=col)
        for ang in range(0, 360, 90):
            a = math.radians(ang)
            px, py = W * cx + r * 0.9 * math.cos(a), H * cy + r * 0.9 * math.sin(a)
            d.ellipse([px - r * 0.55, py - r * 0.55, px + r * 0.55, py + r * 0.55], fill=col)
        d.ellipse([W * cx - r * 0.35, H * cy - r * 0.35, W * cx + r * 0.35, H * cy + r * 0.35],
                  fill=(255, 214, 230, 255))
    # 绿叶点
    for gx, gy, gr in ((0.14, 0.66, 26), (0.22, 0.78, 20), (0.1, 0.86, 16), (0.86, 0.7, 22)):
        d.ellipse([W * gx - gr, H * gy - gr, W * gx + gr, H * gy + gr], fill=(77, 161, 92, 160))
    return img


def yaoji() -> Image.Image:
    """巫山神女：青绿山水——黛青渐变 + 分层山峦（石青/石绿/赭石）+ 云雾 + 金箔。"""
    img = v_gradient((26, 44, 56), (13, 24, 31))
    radial_glow(img, W * 0.3, H * 0.34, 520, (74, 158, 143), 0.22)
    d = ImageDraw.Draw(img, "RGBA")
    # 分层山峦（青绿山水：远山石青 → 近山石绿，赭石点缀）
    layers = [
        (0.60, 260, (52, 110, 120, 110), "sin", 1.4),   # 远山：石青
        (0.70, 340, (64, 138, 128, 150), "sin", 2.6),   # 中景：石绿
        (0.82, 430, (32, 82, 90, 200), "sin", 3.8),     # 近山：深青
    ]
    for base, amp, col, kind, phase in layers:
        pts = [(0, H * base + amp)]
        for x in range(0, W + 80, 80):
            if kind == "sin":
                y = H * base + amp * abs(math.sin(x / 380 + phase))
            else:
                y = H * base + amp * ((x / W) * 2 - 1) ** 2
            pts.append((x, y))
        pts.append((W, H * base + amp))
        pts.append((W, H))
        pts.append((0, H))
        d.polygon(pts, fill=col)
    # 赭石小峰（近景点缀）
    for cx, amp in ((0.16, 150), (0.84, 120)):
        pts = [(W * cx - 130, H * 0.86), (W * cx, H * 0.86 - amp), (W * cx + 130, H * 0.86)]
        d.polygon(pts, fill=(193, 127, 78, 170))
    # 云雾（宣纸白半透明圆叠加）
    for cx, cy, r in ((0.28, 0.3, 46), (0.34, 0.27, 36), (0.22, 0.27, 30),
                      (0.62, 0.24, 34), (0.68, 0.21, 26), (0.72, 0.5, 40),
                      (0.66, 0.52, 30)):
        d.ellipse([W * cx - r, H * cy - r, W * cx + r, H * cy + r],
                  fill=(233, 228, 214, 120))
    # 金箔点（千里江山图点睛）
    for px, py, pr in ((0.56, 0.6, 8), (0.5, 0.66, 5), (0.63, 0.65, 6),
                       (0.3, 0.55, 4), (0.8, 0.4, 5)):
        d.ellipse([W * px - pr, H * py - pr, W * px + pr, H * py + pr],
                  fill=(217, 179, 106, 220))
    return img


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, fn in (("artemis", artemis), ("ishtar", ishtar),
                     ("ostara", ostara), ("yaoji", yaoji)):
        out = OUT_DIR / f"{name}.png"
        fn().save(out)
        print(f"生成 {out.name}（{W}×{H}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
