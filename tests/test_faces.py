# -*- coding: utf-8 -*-
import json
import os

import numpy as np
import pytest
from PIL import Image

from tools.bridge.client import AniClient
from tools.bridge.mock_server import start_in_thread
from tools.brain import calibrate as cal, executor, faces, hair
from tools.clip import face_sheet


@pytest.fixture()
def srv():
    s, _ = start_in_thread(0)
    yield s
    s.shutdown()
    s.server_close()


@pytest.fixture()
def fast(monkeypatch):
    monkeypatch.setattr(cal.time, "sleep", lambda s: None)


def test_eye_and_mouth_labels_from_synthetic_faces():
    base = np.full((128, 128), 170.0, dtype=np.float32)
    base[40:46, 30:50] = 40.0                       # левый глаз
    base[40:46, 78:98] = 40.0                       # правый глаз
    box = (20, 30, 108, 56)
    both_closed = np.full_like(base, 170.0)
    wink = base.copy(); wink[40:46, 30:50] = 170.0
    half = base.copy(); half[40:43, 30:50] = 170.0; half[40:43, 78:98] = 170.0
    wide = base.copy(); wide[36:50, 28:52] = 40.0; wide[36:50, 76:100] = 40.0
    assert faces.eye_label(faces.eye_features(base, base, box)) == "open"
    assert faces.eye_label(faces.eye_features(both_closed, base, box)) == "closed"
    assert faces.eye_label(faces.eye_features(wink, base, box)) == "wink L"
    assert faces.eye_label(faces.eye_features(half, base, box)) == "half"
    assert faces.eye_label(faces.eye_features(wide, base, box)) == "wide"
    mbox = (40, 80, 90, 100)
    closed = base.copy(); closed[88:90, 50:80] = 120.0
    opened = base.copy(); opened[84:98, 52:78] = 60.0
    assert faces.mouth_label(faces.mouth_features(base, base, mbox)) == "same"
    assert faces.mouth_label(faces.mouth_features(opened, base, mbox)) == "open"
    assert faces.mouth_label(faces.mouth_features(closed, base, mbox)) in ("closed", "slightly open")


def test_kmeans_is_deterministic_and_separates_obvious_groups():
    rng = np.random.RandomState(0)
    X = np.vstack([rng.normal(0, 0.05, (6, 4)), rng.normal(1, 0.05, (6, 4)), rng.normal(2, 0.05, (6, 4))])
    l1, _ = faces.kmeans(X, 3)
    l2, _ = faces.kmeans(X, 3)
    assert (l1 == l2).all() and len(set(l1[:6])) == len(set(l1[6:12])) == 1 and len(set(l1)) == 3


def test_scan_then_catalog_on_mock(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    with AniClient(port=srv.port) as c:
        cal.cmd_capture("parts", c, base=base, log=lambda *a: None)
        lines = []
        man = faces.cmd_scan(c, base=base, log=lines.append)
    assert len(man) == 1 + 16 * 20 and man[0]["id"] == "base"             # все глаза (с нулевым) x все рты (с нулевым)
    assert all(os.path.exists(tmp_path / "scan" / m["file"]) for m in man)
    again = []
    with AniClient(port=srv.port) as c:
        faces.cmd_scan(c, base=base, log=again.append)
    assert any("уже снято 320" in l or "уже снято 319" in l for l in again)  # снятое не повторяется
    res = faces.catalog(base=base, k_eyes=5, k_mouth=6, log=lambda *a: None)
    for part, k in (("eyes", 5), ("mouth", 6)):
        cl = res[part]["clusters"]
        members = [m for c in cl for m in c["members"]]
        assert 1 < len(cl) <= k and len(members) == len(set(members))
        assert all(c["medoid"] in c["members"] for c in cl)
    for f in ("catalog.json",):
        assert os.path.exists(tmp_path / "scan" / f)
    for f in ("catalog_overview.jpg", "catalog_eyes.jpg", "catalog_mouth.jpg"):
        assert os.path.exists(tmp_path / f) and Image.open(tmp_path / f).size[0] > 300


def test_catalog_needs_scan_first(tmp_path):
    with pytest.raises(SystemExit):
        faces.catalog(base=str(tmp_path), log=lambda *a: None)


def test_look_sheet_applies_and_restores_extras(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    with AniClient(port=srv.port) as c:
        out = faces.cmd_look(c, base=base, log=lambda *a: None)
    assert os.path.exists(out)
    hist = [(r["cmd"], r.get("eyes"), r.get("neck"), r.get("value")) for r in srv.state.history if r["cmd"] in ("set_look", "set_mouth_open")]
    assert ("set_mouth_open", None, None, 1.0) in hist and any(h[0] == "set_look" and h[1] == 3 for h in hist)
    assert srv.state.chars[0]["mouth_open"] == 0.0                         # рот возвращён
    assert srv.state.chars[0]["look"] == {"eyes": 0, "neck": 0}            # взгляд возвращён к исходному


def test_set_stores_look_and_mouth_open_and_timeline_emits_them(tmp_path):
    path = str(tmp_path / "emotions.json")
    cal.save_json(path, {"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0}})
    cal.cmd_set("sly", 0, 13, 20, path=path, look_eyes=2, look_neck=1, mouth_open=0.3, log=lambda *a: None)
    cal.cmd_set("plain", 0, 1, 2, path=path, log=lambda *a: None)
    d = json.load(open(path, encoding="utf-8"))
    assert d["sly"]["look_eyes"] == 2 and d["sly"]["look_neck"] == 1 and d["sly"]["mouth_open"] == 0.3
    assert "look_eyes" not in d["plain"] and "mouth_open" not in d["plain"]
    with pytest.raises(SystemExit):
        cal.cmd_set("bad", 0, 1, 2, path=path, mouth_open=1.5, log=lambda *a: None)
    script = {"actions": [{"t": 0.0, "do": "emotion", "name": "sly"}, {"t": 0.5, "do": "emotion", "name": "plain"}]}
    frames, warns = executor.build_timeline(script, 10, [0.0] * 10, executor.load_emotions(path))
    cmds0 = [c["cmd"] for c in frames[0]]
    assert cmds0[:3] == ["set_expression", "set_look", "set_mouth_open"] and not warns
    assert [c["cmd"] for c in frames[5]] == ["set_expression", "set_mouth_open"]      # у plain добавок нет; set_mouth_open здесь от липсинка


def test_hair_probe_survives_unknown_api_and_writes_report(tmp_path):
    class Fake:
        def list_chars(self):
            return [{"key": 0, "name": "Ani"}]
        def introspect_path(self, path, filter=None, limit=None):
            if path.startswith("char:"):
                raise cal.BridgeError("нет такого пути")
            return {"members": [{"name": "ChangeHair"}, {"name": "ChangeSettingHairColor"}]}
        def find_types(self, flt, limit=None):
            return [{"type": "ChaListControl"}] if flt == "ChaListControl" else []
        def get_member(self, path):
            if path.endswith("fileHair"):
                return {"parts": [{"id": 5}]}
            raise cal.BridgeError("не найдено")
    lines = []
    rep = hair.probe(Fake(), out_path=str(tmp_path / "h.json"), log=lines.append)
    saved = json.load(open(tmp_path / "h.json", encoding="utf-8"))
    assert saved["members"]["chactrl:0.fileHair"] == {"parts": [{"id": 5}]}
    assert "error" in saved["members"]["chactrl:0.fileCustom.hair"] and "error" in saved["introspect"]["char:0"]
    assert any("ChangeHair" in l for l in lines)


def test_face_sheet_crops_the_head_for_each_clip(tmp_path):
    for name in ("happy", "sad"):
        d = tmp_path / name
        d.mkdir()
        for i in range(4):
            im = Image.new("RGBA", (200, 400), (0, 0, 0, 0))
            body = Image.new("RGBA", (60, 300), (200, 100, 100, 255))
            im.paste(body, (70, 50))
            im.paste(Image.new("RGBA", (30, 30), (255 - 20 * i, 0, 0, 255)), (85, 50))     # «лицо» меняется по кадрам
            im.save(d / f"{i:05d}.png")
    sheet = face_sheet.face_sheet(["happy", "sad", "missing"], str(tmp_path), n=3, tile=64)
    assert sheet.size == (84 + 3 * 64, 2 * 66)
    assert face_sheet.face_sheet(["missing"], str(tmp_path)) is None
