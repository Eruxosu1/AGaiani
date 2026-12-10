# -*- coding: utf-8 -*-
"""Лист лиц клипов: по нескольку кадров каждого клипа, обрезанных до головы (на обзоре библиотеки лицо размером в несколько пикселей).

    python -m tools.clip.face_sheet happy sad angry talk_happy idle --n 8 --out renders\\face_sheet.jpg

Кадры берутся из renders\\frames\\<имя>. Голова находится по верхнему краю силуэта (альфа) первого кадра; рамка одна на весь клип.
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

from tools.clip.contact_sheet import frame_paths, pick_evenly
from tools.brain import shoot

ALPHA_THR = 20


def head_box(png_path, frac=0.20):
    """Рамка головы с плечами по силуэту: квадрат со стороной frac высоты силуэта, от верхнего края, по центру силуэта."""
    a = np.asarray(Image.open(png_path).convert("RGBA"))[..., 3] > ALPHA_THR
    ys, xs = np.where(a)
    if len(xs) == 0:
        return None
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    side = max(16, int(frac * (y1 - y0)))
    cx = int((x0 + x1) / 2)
    return (cx - side // 2, int(y0) - side // 10, cx + side // 2, int(y0) - side // 10 + side)


def face_sheet(names, frames_root, n=8, tile=128, bg=(235, 235, 235), label_w=84):
    rows = []
    for name in names:
        ps = frame_paths(os.path.join(frames_root, name))
        if not ps:
            continue
        box = head_box(ps[0])
        if box is None:
            continue
        rows.append((name, pick_evenly(ps, n), box))
    if not rows:
        return None
    sheet = Image.new("RGB", (label_w + n * tile, len(rows) * (tile + 2)), bg)
    d = ImageDraw.Draw(sheet)
    for r, (name, ps, box) in enumerate(rows):
        y = r * (tile + 2)
        d.text((4, y + 4), name, fill=(0, 0, 0))
        for k, p in enumerate(ps):
            im = Image.open(p).convert("RGBA").crop(box).resize((tile, tile), Image.BILINEAR)
            t = Image.new("RGBA", (tile, tile), bg + (255,))
            t.alpha_composite(im)
            sheet.paste(t.convert("RGB"), (label_w + k * tile, y))
    return sheet


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="+", help="имена клипов (папки в renders\\frames)")
    ap.add_argument("--frames", default=os.path.join(shoot.ROOT, "renders", "frames"))
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--out", default=os.path.join(shoot.ROOT, "renders", "face_sheet.jpg"))
    a = ap.parse_args(argv)
    sheet = face_sheet(a.names, a.frames, a.n)
    if sheet is None:
        raise SystemExit("нет кадров в " + a.frames)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    sheet.save(a.out, quality=90)
    print("Лист лиц:", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
