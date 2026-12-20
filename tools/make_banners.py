"""Генерирует баннеры для превью-ссылок и миниатюры для inline-режима.

    python tools/make_banners.py [БРЕНД]

Результат — assets/banners/{scam,admin,guarantor,clean}.png (1280x640)
и thumb_*.png (256x256). Можно заменить любыми своими картинками с теми же именами.
Нужен Pillow (только для генерации, на сервере не требуется).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "assets" / "banners"
BRAND = sys.argv[1] if len(sys.argv) > 1 else "TopSafe"

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]

BG_TOP, BG_BOTTOM = (9, 46, 52), (7, 30, 36)
CYAN = (34, 211, 238)
STATUSES = {
    "scam": ("СКАМЕР", (232, 70, 48)),
    "admin": ("АДМИН БАЗЫ", (59, 140, 242)),
    "guarantor": ("ГАРАНТ", (46, 204, 140)),
    "clean": ("НЕТ В БАЗЕ", (143, 163, 168)),
}
SS = 2  # суперсэмплинг для сглаживания


def font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    raise SystemExit("Не найден жирный шрифт с кириллицей (DejaVu Sans Bold / Liberation Sans Bold)")


def shield_points(x: float, y: float, w: float, h: float) -> list[tuple[float, float]]:
    def bez(p0, p1, p2, n=24):
        return [
            (
                (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t**2 * p2[0],
                (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t**2 * p2[1],
            )
            for t in (i / n for i in range(n + 1))
        ]

    def P(fx, fy):
        return (x + fx * w, y + fy * h)

    pts = [P(0.5, 0.0), P(0.92, 0.14), P(0.92, 0.5)]
    pts += bez(P(0.92, 0.5), P(0.86, 0.82), P(0.5, 1.0))
    pts += bez(P(0.5, 1.0), P(0.14, 0.82), P(0.08, 0.5))
    pts += [P(0.08, 0.14)]
    return pts


def gradient(w: int, h: int) -> Image.Image:
    img = Image.new("RGB", (w, h))
    px = img.load()
    for yy in range(h):
        t = yy / (h - 1)
        c = tuple(int(BG_TOP[i] * (1 - t) + BG_BOTTOM[i] * t) for i in range(3))
        for xx in range(w):
            px[xx, yy] = c
    return img


def draw_symbol(d: ImageDraw.ImageDraw, status: str, cx: float, cy: float, size: float, color) -> None:
    lw = max(2, int(size * 0.11))
    if status == "scam":
        r = size * 0.28
        d.line([(cx - r, cy - r), (cx + r, cy + r)], fill=color, width=lw)
        d.line([(cx - r, cy + r), (cx + r, cy - r)], fill=color, width=lw)
    elif status == "guarantor":
        d.line([(cx - size * 0.26, cy), (cx - size * 0.06, cy + size * 0.22), (cx + size * 0.3, cy - size * 0.2)],
               fill=color, width=lw, joint="curve")
    elif status == "admin":
        pts = []
        import math
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5
            rad = size * (0.3 if i % 2 == 0 else 0.13)
            pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        d.polygon(pts, fill=color)
    else:
        f = font(int(size * 0.7))
        d.text((cx, cy), "?", font=f, fill=color, anchor="mm")


def make_banner(status: str, word: str, color) -> None:
    W, H = 1280 * SS, 640 * SS
    img = gradient(W, H)
    d = ImageDraw.Draw(img, "RGBA")

    # большой полупрозрачный щит справа
    d.polygon(shield_points(W * 0.66, H * 0.08, W * 0.34, H * 0.9), fill=(255, 255, 255, 14))

    # шапка: значок + бренд
    sh = H * 0.09
    d.polygon(shield_points(W * 0.045, H * 0.075, sh * 0.9, sh), fill=CYAN)
    d.text((W * 0.045 + sh * 1.15, H * 0.075), BRAND, font=font(int(H * 0.058)), fill=(235, 245, 247), anchor="la")
    d.text((W * 0.045 + sh * 1.15, H * 0.075 + H * 0.068), "Ваш защитник", font=font(int(H * 0.036)),
           fill=(120, 160, 168), anchor="la")

    # главное слово — подбираем размер под ширину
    size = int(H * 0.26)
    f = font(size)
    max_w = W * 0.88
    while d.textlength(word, font=f) > max_w and size > 20:
        size -= 4 * SS
        f = font(size)
    d.text((W * 0.045, H * 0.64), word, font=f, fill=color, anchor="lm")

    img.resize((1280, 640), Image.LANCZOS).save(OUT / f"{status}.png", optimize=True)


def make_thumb(status: str, color) -> None:
    S = 256 * SS
    img = Image.new("RGB", (S, S), BG_BOTTOM)
    d = ImageDraw.Draw(img, "RGBA")
    pts = shield_points(S * 0.14, S * 0.1, S * 0.72, S * 0.8)
    shield_color = {"scam": (232, 70, 48), "guarantor": (46, 204, 140), "clean": (60, 110, 120)}.get(status, CYAN)
    d.polygon(pts, fill=shield_color)
    sym_color = {"scam": (255, 255, 255), "guarantor": (255, 255, 255), "admin": (7, 30, 36), "clean": (220, 235, 238)}[status]
    draw_symbol(d, status, S * 0.5, S * 0.46, S * 0.6, sym_color)
    img.resize((256, 256), Image.LANCZOS).save(OUT / f"thumb_{status}.png", optimize=True)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for status, (word, color) in STATUSES.items():
        make_banner(status, word, color)
        make_thumb(status, color)
        print("ok", status)


if __name__ == "__main__":
    main()
