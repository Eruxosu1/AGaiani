# -*- coding: utf-8 -*-
"""Контактный лист: много кадров клипа на одной картинке (удобно смотреть и присылать).

    python -m tools.clip.contact_sheet renders\\frames\\greet --every 6 --cols 10 --out renders\\greet_sheet.png
Прозрачность показывается на светло-сером фоне.
"""
import argparse
import glob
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


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Контактный лист кадров")
    ap.add_argument("frames_dir")
    ap.add_argument("--every", type=int, default=6)
    ap.add_argument("--cols", type=int, default=10)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    paths = _natural(glob.glob(os.path.join(a.frames_dir, "*.png")))[::a.every]
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.frames_dir)), os.path.basename(os.path.abspath(a.frames_dir)) + "_sheet.png")
    make_sheet(paths, a.cols).save(out)
    print(f"Готово: {out} ({len(paths)} кадров)")
