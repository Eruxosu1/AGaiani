# -*- coding: utf-8 -*-
"""Контактный лист: много кадров клипа на одной картинке (удобно смотреть и присылать).

    python -m tools.clip.contact_sheet renders\\frames\\greet --every 6 --cols 10 --out renders\\greet_sheet.png
Прозрачность показывается на светло-сером фоне.
"""
import argparse
import glob
import math
import os

from PIL import Image, ImageDraw

from tools.clip.clip_qa import _natural


def make_sheet(paths, cols=10, thumb=(144, 256), labels=None, bg=(235, 235, 235)):
    rows = (len(paths) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * thumb[0], rows * (thumb[1] + 14)), bg)
    d = ImageDraw.Draw(sheet)
    for k, p in enumerate(paths):
        im = Image.open(p).convert("RGBA").resize(thumb, Image.BILINEAR)
        tile = Image.new("RGBA", thumb, bg + (255,))
        tile.alpha_composite(im)
        x, y = (k % cols) * thumb[0], (k // cols) * (thumb[1] + 14)
        sheet.paste(tile.convert("RGB"), (x, y + 14))
        d.text((x + 3, y + 1), (labels[k] if labels else os.path.splitext(os.path.basename(p))[0]), fill=(0, 0, 0))
    return sheet


def frame_paths(frames_dir):
    return _natural(glob.glob(os.path.join(frames_dir, "*.png")))


def auto_every(count, target=32):
    """Шаг выборки кадров, чтобы на листе было не больше target кадров."""
    return max(1, int(math.ceil(count / float(target))))


def clip_sheet(frames_dir, out, target=32, cols=8, thumb=(120, 213)):
    """Лист одного клипа: до target кадров, равномерно по времени. Возвращает путь или None, если кадров нет."""
    paths = frame_paths(frames_dir)
    if not paths:
        return None
    paths = paths[::auto_every(len(paths), target)]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    make_sheet(paths, cols, thumb).save(out)
    return out


def pick_evenly(paths, n):
    """n кадров равномерно от первого до последнего."""
    if len(paths) <= n:
        return list(paths)
    return [paths[int(round(i * (len(paths) - 1) / (n - 1)))] for i in range(n)]


def overview_sheet(rows, per_row=12, thumb=(80, 142), bg=(235, 235, 235), label_w=84):
    """Обзор библиотеки одной картинкой: строка на клип. rows = [(имя, папка_с_кадрами)]. Папки без кадров пропускаются."""
    items = [(name, pick_evenly(frame_paths(d), per_row)) for name, d in rows]
    items = [(n, ps) for n, ps in items if ps]
    if not items:
        return None
    row_h = thumb[1] + 4
    sheet = Image.new("RGB", (label_w + per_row * thumb[0], len(items) * row_h), bg)
    d = ImageDraw.Draw(sheet)
    for r, (name, ps) in enumerate(items):
        y = r * row_h
        d.text((4, y + 4), name, fill=(0, 0, 0))
        for k, p in enumerate(ps):
            im = Image.open(p).convert("RGBA").resize(thumb, Image.BILINEAR)
            tile = Image.new("RGBA", thumb, bg + (255,))
            tile.alpha_composite(im)
            sheet.paste(tile.convert("RGB"), (label_w + k * thumb[0], y))
    return sheet


def save_overview(rows, out, **kw):
    """Сохраняет обзор (.jpg получается самым лёгким для пересылки); возвращает путь или None."""
    sheet = overview_sheet(rows, **kw)
    if sheet is None:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    if out.lower().endswith((".jpg", ".jpeg")):
        sheet.save(out, quality=85)
    else:
        sheet.save(out)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Контактный лист кадров")
    ap.add_argument("frames_dir")
    ap.add_argument("--every", type=int, default=6)
    ap.add_argument("--cols", type=int, default=10)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    paths = frame_paths(a.frames_dir)[::a.every]
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.frames_dir)), os.path.basename(os.path.abspath(a.frames_dir)) + "_sheet.png")
    make_sheet(paths, a.cols).save(out)
    print(f"Готово: {out} ({len(paths)} кадров)")
