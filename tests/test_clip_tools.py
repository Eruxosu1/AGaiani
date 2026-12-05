import os

import numpy as np
import pytest
from PIL import Image

from tools.clip import clip_qa, contact_sheet


def _frames(tmp_path, xs, w=270, h=480, box=60, y0=100, y1=380):
    for i, x in enumerate(xs):
        arr = np.zeros((h, w, 4), np.uint8)
        arr[y0:y1, x:x + box] = (200, 100, 100, 255)
        Image.fromarray(arr).save(tmp_path / f"{i:05d}.png")


def test_qa_clean_motion_has_no_jumps(tmp_path):
    _frames(tmp_path, [20 + 3 * i for i in range(40)])
    qa = clip_qa.analyze(str(tmp_path))
    assert qa["frames"] == 40 and qa["jumps"] == [] and qa["crop"] == {}
    assert clip_qa.summary(qa) == ""


def test_qa_finds_hard_cut(tmp_path):
    xs = [20 + 3 * i for i in range(20)] + [150 + 3 * i for i in range(20)]       # на кадре 20 телепорт
    _frames(tmp_path, xs)
    qa = clip_qa.analyze(str(tmp_path))
    assert [j["i"] for j in qa["jumps"]] == [19]
    assert "19" in clip_qa.summary(qa)


def test_qa_ignores_a_fast_but_smooth_motion_peak(tmp_path):
    xs, x = [], 20
    for i in range(40):
        x += 2 + (i // 5)                                  # плавное ускорение
        xs.append(min(x, 200))
    _frames(tmp_path, xs)
    assert clip_qa.analyze(str(tmp_path))["jumps"] == []


def test_qa_detects_crop_on_sides_and_top_but_not_bottom(tmp_path):
    _frames(tmp_path, [0] * 10, y0=0, y1=480)               # прижат к левому и верхнему краю, и вниз до края
    qa = clip_qa.analyze(str(tmp_path))
    assert "left" in qa["crop"] and "top" in qa["crop"] and "bottom" not in qa["crop"]
    assert "обрезка" in clip_qa.summary(qa)


def test_qa_few_frames(tmp_path):
    _frames(tmp_path, [10])
    assert clip_qa.analyze(str(tmp_path))["jumps"] == []


def test_find_jumps_needs_local_contrast():
    flat = [5.0] * 20
    assert clip_qa.find_jumps(flat) == []
    spike = flat[:10] + [40.0] + flat[11:]
    assert [j["i"] for j in clip_qa.find_jumps(spike)] == [10]


def test_contact_sheet_layout(tmp_path):
    _frames(tmp_path, [10 * i for i in range(7)])
    paths = sorted(str(p) for p in tmp_path.glob("*.png"))
    sheet = contact_sheet.make_sheet(paths, cols=3, thumb=(90, 160))
    assert sheet.size == (270, 3 * (160 + 14)) and sheet.mode == "RGB"
