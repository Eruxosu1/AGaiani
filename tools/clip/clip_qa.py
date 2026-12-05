# -*- coding: utf-8 -*-
"""Автопроверка серии кадров клипа: резкие перескоки между соседними кадрами и обрезка по краям кадра.

    python -m tools.clip.clip_qa renders\\frames\\greet
Перескок: разница соседних кадров (с учётом прозрачности) намного больше, чем у соседей рядом, то есть жёсткая склейка
вместо плавного движения. Обрезка: непрозрачные пиксели касаются края кадра (низ не считается: ниже пояса кадр обрезан намеренно).
"""
import argparse
import glob
import os

import numpy as np
from PIL import Image

SMALL = (135, 240)


def _natural(paths):
    import re
    return sorted(paths, key=lambda p: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", os.path.basename(p))])


def load_small(path, size=SMALL):
    im = Image.open(path).convert("RGBA").resize(size, Image.BILINEAR)
    a = np.asarray(im).astype(np.float32)
    rgb = a[..., :3] * (a[..., 3:4] / 255.0)           # премультиплицированный цвет: прозрачный фон не шумит
    return np.concatenate([rgb, a[..., 3:4]], axis=2)


def find_jumps(diffs, ratio=2.5, floor=1.0, radius=3):
    """Индексы i, где diffs[i] (кадр i -> i+1) заметно больше соседних значений вокруг."""
    out = []
    for i, d in enumerate(diffs):
        around = [diffs[j] for j in range(max(0, i - radius), min(len(diffs), i + radius + 1)) if j != i]
        if not around:
            continue
        base = float(np.median(around))
        if d > floor and d > ratio * max(base, 0.2):
            out.append({"i": i, "diff": round(float(d), 2), "ratio": round(float(d) / max(base, 0.2), 1)})
    return out


def analyze(frames_dir, ratio=2.5, edge_alpha=24, crop_min_frames=2):
    paths = _natural(glob.glob(os.path.join(frames_dir, "*.png")))
    if len(paths) < 2:
        return {"frames": len(paths), "jumps": [], "crop": {}, "median_diff": 0.0}
    prev, diffs = None, []
    crop = {"left": 0, "right": 0, "top": 0, "bottom": 0}
    for p in paths:
        cur = load_small(p)
        al = cur[..., 3]
        if (al[:, 0] > edge_alpha).any():
            crop["left"] += 1
        if (al[:, -1] > edge_alpha).any():
            crop["right"] += 1
        if (al[0, :] > edge_alpha).any():
            crop["top"] += 1
        if (al[-1, :] > edge_alpha).any():
            crop["bottom"] += 1
        if prev is not None:
            diffs.append(float(np.abs(cur - prev).mean()))
        prev = cur
    jumps = find_jumps(diffs, ratio)
    return {"frames": len(paths), "median_diff": round(float(np.median(diffs)), 3), "jumps": jumps,
            "crop": {k: v for k, v in crop.items() if k != "bottom" and v >= crop_min_frames}}


def summary(qa):
    """Короткая строка для таблицы: что не так (пусто, если всё хорошо)."""
    parts = []
    if qa["jumps"]:
        parts.append("резкие переходы на кадрах " + ", ".join(str(j["i"]) for j in qa["jumps"][:6]))
    if qa["crop"]:
        parts.append("обрезка: " + ", ".join(f"{k} в {v} кадрах" for k, v in qa["crop"].items()))
    return "; ".join(parts)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Проверка клипа: перескоки и обрезка")
    ap.add_argument("frames_dir")
    ap.add_argument("--ratio", type=float, default=2.5)
    a = ap.parse_args()
    qa = analyze(a.frames_dir, a.ratio)
    print(f"кадров: {qa['frames']}, медианная разница соседних кадров: {qa['median_diff']}")
    print("резкие переходы:", qa["jumps"] or "нет")
    print("обрезка по краям:", qa["crop"] or "нет")
