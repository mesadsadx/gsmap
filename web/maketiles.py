#!/usr/bin/env python3
"""maketiles.py — нарезать карту Тейвата в пирамиду тайлов.

Базовый файл `web/maps/teyvat_7.2.webp` — 11264×9728. При зуме больше 100%
браузер растягивает эти пиксели, и карта мылится. Поэтому рядом строится
пирамида: 25% / 50% / 100% / 200%, каждая — нарезанная на тайлы по 512 px.

    25%  — обзор всего Тейвата (быстрый первый кадр, 4 тайла в память)
    50%  — средний зум
    100% — нативное разрешение исходника
    200% — увеличенное с повышением резкости (Lanczos + unsharp), резко до ~200%

Тайлы режутся из исходника, а не из увеличенной копии: каждый тайл получает
небольшой запас по краям, поэтому на стыках нет швов и «мыла» в 2×2 пикселя.

    python3 web/maketiles.py                # всё, ~2 минуты
    python3 web/maketiles.py --scales 1,2   # только нужные уровни
    python3 web/maketiles.py --tile 512 --quality 82

Результат: web/tiles/<scale>%/<x>_<y>.webp + web/tiles/index.json
Каталог в .gitignore — это производные данные, не распространяются.
"""
import argparse
import json
import math
import os
import shutil
import sys
import time

try:
    from PIL import Image, ImageFilter
except ImportError:
    sys.exit("нужен Pillow: python3 -m pip install pillow")

Image.MAX_IMAGE_PIXELS = None       # 109 Мпикс — не бомба, это карта

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "maps", "teyvat_7.2.webp")
LOWRES = os.path.join(HERE, "maps", "teyvat_7.2_lo.webp")
OUT = os.path.join(HERE, "tiles")

# Единый файл для дальнего плана: при зуме ниже TILE_MIN_S в index.html
# рисуется он, а не тайлы. 27 МБ исходника браузеру для этого не нужны.
LOWRES_SCALE = 0.25

# Уровни: множитель к исходнику -> коэффициент повышения резкости.
# sharp == 0 — уровень только уменьшается, unsharp не нужен и только шумит.
LEVELS = {
    0.25: 0.0,
    0.5: 0.0,
    1.0: 0.0,
    2.0: 1.2,
}


def scale_dir(scale):
    return "%.2f" % scale


def tile_rects(out_w, out_h, tile, bleed):
    """Прямоугольники вывода: (x, y, w, h, src_pad_ok)."""
    nx = math.ceil(out_w / tile)
    ny = math.ceil(out_h / tile)
    for ty in range(ny):
        for tx in range(nx):
            x, y = tx * tile, ty * tile
            w = min(tile, out_w - x)
            h = min(tile, out_h - y)
            if w <= 0 or h <= 0:
                continue
            yield tx, ty, x, y, w, h, bleed


def build_level(src, base_w, base_h, scale, sharp, tile, quality, workers_hint=0):
    lw = max(1, round(base_w * scale))
    lh = max(1, round(base_h * scale))
    d = os.path.join(OUT, scale_dir(scale))
    os.makedirs(d, exist_ok=True)

    # Запас по краям в пикселях ИСХОДНИКА: хватает, чтобы Lanczos не тянулся
    # к отсутствующим данным на границе тайла.
    pad = max(2, int(round(6 / max(scale, 0.01))))
    n = 0
    t0 = time.time()
    for tx, ty, x, y, w, h, _bleed in tile_rects(lw, lh, tile, 0):
        sx0 = max(0, int(math.floor(x / scale)) - pad)
        sy0 = max(0, int(math.floor(y / scale)) - pad)
        sx1 = min(base_w, int(math.ceil((x + w) / scale)) + pad)
        sy1 = min(base_h, int(math.ceil((y + h) / scale)) + pad)

        crop = src.crop((sx0, sy0, sx1, sy1))
        # целевой размер = размер выреза в масштабе уровня
        tw = max(1, int(round((sx1 - sx0) * scale)))
        th = max(1, int(round((sy1 - sy0) * scale)))
        up = crop.resize((tw, th), Image.LANCZOS)

        # вырезаем нужное окно из увеличенного (компенсируем pad)
        ox = int(round(x - sx0 * scale))
        oy = int(round(y - sy0 * scale))
        piece = up.crop((ox, oy, ox + w, oy + h))

        if sharp > 0 and (w > 8 and h > 8):
            piece = piece.filter(ImageFilter.UnsharpMask(
                radius=2.0, percent=int(60 * sharp), threshold=2))

        piece.save(os.path.join(d, f"{tx}_{ty}.webp"),
                   "WEBP", quality=quality, method=4)
        n += 1

    total = 0
    for fn in os.listdir(d):
        if fn.endswith(".webp"):
            total += os.path.getsize(os.path.join(d, fn))

    print(f"  {scale_dir(scale):>4}×  {lw}×{lh}  тайлов {n:4d}  "
          f"{total / 1e6:6.1f} МБ  {time.time() - t0:5.1f} c")
    return {"scale": scale, "w": lw, "h": lh, "tile": tile,
            "nx": math.ceil(lw / tile), "ny": math.ceil(lh / tile),
            "bytes": total, "tiles": n}


def main():
    ap = argparse.ArgumentParser(description="пирамида тайлов карты")
    ap.add_argument("--scales", default="0.25,0.5,1,2",
                    help="через запятую; проект поддерживает 0.25, 0.5, 1, 2")
    ap.add_argument("--tile", type=int, default=512)
    ap.add_argument("--quality", type=int, default=82)
    ap.add_argument("--clean", action="store_true", help="удалить web/tiles перед сборкой")
    ap.add_argument("--no-lowres", action="store_true",
                    help="не пересобирать maps/teyvat_7.2_lo.webp")
    args = ap.parse_args()

    if not os.path.exists(SRC):
        sys.exit(f"нет исходника: {SRC}")
    if args.clean and os.path.isdir(OUT):
        shutil.rmtree(OUT)

    want = [float(s) for s in args.scales.split(",") if s.strip()]
    for s in want:
        if s not in LEVELS:
            sys.exit(f"уровень {s} не поддержан; есть: {sorted(LEVELS)}")

    print(f"исходник {SRC}")
    src = Image.open(SRC)
    src.load()
    if src.mode != "RGB":
        src = src.convert("RGB")
    base_w, base_h = src.size
    print(f"  {base_w}×{base_h}")

    os.makedirs(OUT, exist_ok=True)
    os.makedirs(os.path.join(OUT, scale_dir(max(want))), exist_ok=True)

    metas = []
    for s in sorted(want):
        metas.append(build_level(src, base_w, base_h, s, LEVELS[s],
                                 args.tile, args.quality))

    index = {
        "_note": "производные данные карты; собирается web/maketiles.py",
        "src": os.path.basename(SRC),
        "base": {"w": base_w, "h": base_h},
        "tile": args.tile,
        "levels": metas,
    }

    if not args.no_lowres:
        lw = max(1, round(base_w * LOWRES_SCALE))
        lh = max(1, round(base_h * LOWRES_SCALE))
        lo = src.resize((lw, lh), Image.LANCZOS)
        lo.save(LOWRES, "WEBP", quality=80, method=5)
        index["lowres"] = {"file": os.path.basename(LOWRES), "w": lw, "h": lh,
                           "bytes": os.path.getsize(LOWRES)}
        print(f"  фон     {lw}×{lh}  {os.path.getsize(LOWRES) / 1e6:6.2f} МБ")

    with open(os.path.join(OUT, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
    total = sum(m["bytes"] for m in metas)
    print(f"готово: {len(metas)} уровней, {total / 1e6:.1f} МБ, "
          f"{os.path.join(OUT, 'index.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
