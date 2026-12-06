import json
import os

import numpy as np
import pytest
from PIL import Image

from tools.bridge.client import AniClient
from tools.bridge.mock_server import start_in_thread
from tools.brain import calibrate as cal
from tools.brain import director, executor


@pytest.fixture()
def srv():
    s, _ = start_in_thread(0)
    yield s
    s.shutdown()
    s.server_close()


def test_count_patterns_probes_until_game_refuses(srv):
    with AniClient(port=srv.port) as c:
        counts = cal.count_patterns(c, 0)
        assert counts == {"eyes": 16, "eyebrow": 8, "mouth": 20}
        st = c.get_state(0)
        assert (st["eyebrow_ptn"], st["eyes_ptn"], st["mouth_ptn"]) == (0, 0, 0)        # лицо возвращено в нейтральное


def test_probe_count_stops_when_readback_differs():
    class Fake:
        def __init__(self):
            self.v = 0

        def set_expression(self, char, **kw):
            self.v = list(kw.values())[0] % 5                 # игра «заворачивает» номер по кругу

        def get_state(self, char):
            return {"eyebrow_ptn": self.v}
    assert cal.probe_count(Fake(), 0, "eyebrow", 50) == 5


def test_parts_jobs_cover_each_pattern_once_and_keep_others_neutral():
    jobs = cal.parts_jobs({"eyebrow": 3, "eyes": 4, "mouth": 2})
    ids = [j["id"] for j in jobs]
    assert ids == ["base", "eyebrow_1", "eyebrow_2", "eyes_1", "eyes_2", "eyes_3", "mouth_1"]
    for j in jobs:
        assert sum(1 for p in cal.PARTS if j[p] != 0) <= 1


def test_parse_scores_clamps_and_fills_missing():
    s = cal.parse_scores('```json\n{"happy": 15, "sad": "3", "angry": -2, "zzz": 1}\n```')
    assert s["happy"] == 10.0 and s["sad"] == 3.0 and s["angry"] == 0.0 and s["surprised"] == 0.0
    with pytest.raises(director.ScriptError):
        cal.parse_scores("не json")


def test_judge_is_resumable_and_survives_bad_answers(tmp_path):
    manifest = [{"id": "a", "file": "a.jpg"}, {"id": "b", "file": "b.jpg"}, {"id": "c", "file": "c.jpg"}]
    calls = []

    def backend(path):
        calls.append(os.path.basename(path))
        if path.endswith("b.jpg"):
            return "мусор"
        return json.dumps({"happy": 7, "neutral": 1})
    sp = str(tmp_path / "scores.json")
    s = cal.judge(manifest, str(tmp_path), sp, backend, retries=1, log=lambda *a: None)
    assert s["a"]["happy"] == 7.0 and "_error" in s["b"] and s["c"]["neutral"] == 1.0
    assert calls.count("b.jpg") == 2                          # одна повторная попытка
    n = len(calls)
    cal.judge(manifest, str(tmp_path), sp, backend, log=lambda *a: None)
    assert len(calls) == n                                    # уже оценённое не оценивается заново


def _scores(manifest, rules):
    """rules: {id: {эмоция: оценка}} поверх базового нуля."""
    out = {}
    for m in manifest:
        out[m["id"]] = {k: 0.0 for k in cal.RATE_KEYS}
        out[m["id"]]["neutral"] = 5.0
        out[m["id"]].update(rules.get(m["id"], {}))
    return out


def test_propose_picks_helpful_patterns_and_defaults_to_neutral_otherwise():
    jobs = cal.parts_jobs({"eyebrow": 4, "eyes": 5, "mouth": 6})
    scores = _scores(jobs, {"mouth_3": {"happy": 8}, "mouth_5": {"happy": 6}, "eyes_2": {"happy": 4}, "eyes_4": {"sad": 7}})
    prop = cal.propose(scores, jobs, emotions=["happy", "sad", "angry"])
    assert prop["happy"]["provisional"] == {"eyebrow": 0, "eyes": 2, "mouth": 3}
    assert prop["happy"]["candidates"]["mouth"] == [0, 3, 5]                 # 0 всегда среди кандидатов
    assert prop["sad"]["provisional"] == {"eyebrow": 0, "eyes": 4, "mouth": 0}
    assert prop["angry"]["provisional"] == {"eyebrow": 0, "eyes": 0, "mouth": 0}   # ничего не помогает: нейтрально


def test_min_gain_ignores_patterns_not_better_than_neutral_face():
    jobs = cal.parts_jobs({"eyebrow": 2, "eyes": 2, "mouth": 3})
    scores = _scores(jobs, {"base": {"happy": 3}, "mouth_1": {"happy": 3.2}, "mouth_2": {"happy": 6}})
    prop = cal.propose(scores, jobs, emotions=["happy"], min_gain=0.5)
    assert prop["happy"]["candidates"]["mouth"] == [0, 2]                    # 3.2 это не заметнее базового 3


def test_combo_jobs_dedupes_across_emotions_and_includes_provisional():
    prop = {"happy": {"candidates": {"eyebrow": [0], "eyes": [0, 2], "mouth": [0, 3]}, "provisional": {"eyebrow": 0, "eyes": 2, "mouth": 3}},
            "sad": {"candidates": {"eyebrow": [0], "eyes": [0, 2], "mouth": [0]}, "provisional": {"eyebrow": 0, "eyes": 2, "mouth": 0}}}
    jobs = cal.combo_jobs(prop)
    ids = [j["id"] for j in jobs]
    assert len(ids) == len(set(ids))
    assert "c_0_2_3" in ids and "c_0_2_0" in ids and "c_0_0_0" in ids


def test_finalize_prefers_clearest_emotion_margin_and_marks_low_confidence():
    prop = {"happy": {"candidates": {"eyebrow": [0, 1], "eyes": [0, 2], "mouth": [0, 3]}, "provisional": {"eyebrow": 1, "eyes": 2, "mouth": 3}},
            "sad": {"candidates": {"eyebrow": [0], "eyes": [0], "mouth": [0]}, "provisional": {"eyebrow": 0, "eyes": 0, "mouth": 0}}}
    base = {k: 0.0 for k in cal.RATE_KEYS}
    cs = {"c_1_2_3": {**base, "happy": 7, "surprised": 6},         # отрыв 1
          "c_0_2_3": {**base, "happy": 8, "surprised": 2},         # отрыв 6: лучше
          "c_0_0_0": {**base, "neutral": 9, "sad": 1, "happy": 0}}
    res = cal.finalize(prop, cs)
    assert (res["happy"]["eyebrow"], res["happy"]["eyes"], res["happy"]["mouth"]) == (0, 2, 3)
    assert res["happy"]["margin"] == 6.0 and res["happy"]["confidence"] == "ok"
    assert res["sad"]["confidence"] == "low"                          # грусти нет ни в одном сочетании
    res2 = cal.finalize(prop, {})                                     # нет оценок вообще: предварительные значения, низкая уверенность
    assert res2["happy"]["confidence"] == "low" and res2["happy"]["mouth"] == 3


def test_write_emotions_keeps_neutral_and_format_for_executor(tmp_path):
    p = tmp_path / "emotions.json"
    p.write_text(json.dumps({"_status": "x", "neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0}, "happy": {"eyebrow": None, "eyes": None, "mouth": None}}), encoding="utf-8")
    cal.write_emotions({"happy": {"eyebrow": 1, "eyes": 2, "mouth": 3, "confidence": "ok", "score": 8.0, "margin": 6.0}}, str(p))
    emo = executor.load_emotions(str(p))
    assert emo["neutral"] == {"eyebrow": 0, "eyes": 0, "mouth": 0}
    script = {"say": "", "actions": [{"t": 0.0, "do": "emotion", "name": "happy"}]}
    frames, warns = executor.build_timeline(script, 10, [0.0], emo)
    assert frames[0][0] == {"cmd": "set_expression", "eyebrow": 1, "eyes": 2, "mouth": 3} and not warns       # лишние поля не мешают


def test_crop_face_returns_centered_square_on_gray(tmp_path):
    arr = np.zeros((1280, 720, 4), np.uint8)
    arr[400:900, 200:520] = (200, 120, 120, 255)
    Image.fromarray(arr).save(tmp_path / "f.png")
    covered = cal.crop_face(str(tmp_path / "f.png"), str(tmp_path / "o.jpg"), side=256)
    im = Image.open(tmp_path / "o.jpg")
    assert im.size == (256, 256) and 0.2 < covered < 0.6
    assert abs(im.getpixel((2, 2))[0] - 190) < 6                       # прозрачность заменена серым фоном


def test_fit_face_camera_moves_to_head_and_zooms_in(srv, tmp_path):
    with AniClient(port=srv.port) as c:
        cam, cam0 = cal.fit_face_camera(c, 0, str(tmp_path))
    assert cam["fov"] < cam0["fov"] / 1.2                              # приблизились (голова занимает 30 % высоты кадра)
    assert cam["target"][1] > cam0["target"][1]                        # цель поднялась к голове (верх силуэта выше центра кадра)
    assert cam["angle"] == cam0["angle"] and cam["distance"] == cam0["distance"]


def test_capture_stage_parts_end_to_end_on_mock(srv, tmp_path):
    lines = []
    with AniClient(port=srv.port) as c:
        man = cal.cmd_capture("parts", c, base=str(tmp_path), log=lines.append)
    ids = [m["id"] for m in man]
    assert ids[0] == "base" and len(ids) == 1 + 7 + 15 + 19            # брови 8, глаза 16, рот 20 без нулевых
    assert all(os.path.exists(tmp_path / "parts" / m["file"]) for m in man)
    assert srv.state.chars[0]["blink"] is True                          # моргание возвращено
    assert srv.state.chars[0]["expression"] == {"eyebrow": 0, "eyes": 0, "mouth": 0}
    assert cal.cmd_status(str(tmp_path), log=lambda *a: None) == "judge parts"


def test_full_calibration_flow_on_mock_with_fake_critic(srv, tmp_path):
    """capture parts -> judge parts -> capture combos -> judge combos -> emotions.json.
    Подставной критик: рот 3 = улыбка, брови 2 = злость; сочетания с ними оцениваются соответственно."""
    def critic(path):
        name = os.path.basename(path)
        d = {k: 0 for k in cal.RATE_KEYS}
        d["neutral"] = 5
        if name in ("mouth_3.jpg", "c_0_0_3.jpg", "c_0_0_3.jpg"):
            d.update(happy=8, neutral=1)
        if name in ("eyebrow_2.jpg", "c_2_0_0.jpg"):
            d.update(angry=8, neutral=1)
        if name == "c_2_0_3.jpg":                           # и улыбка, и злость: путаница, хуже чистых вариантов
            d.update(happy=4, angry=4, neutral=1)
        return json.dumps(d)
    out = tmp_path / "emotions.json"
    out.write_text(json.dumps({"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0}}), encoding="utf-8")
    quiet = lambda *a: None
    with AniClient(port=srv.port) as c:
        cal.cmd_capture("parts", c, base=str(tmp_path), log=quiet)
        assert cal.cmd_status(str(tmp_path), log=quiet) == "judge parts"
        cal.cmd_judge("parts", critic, base=str(tmp_path), log=quiet, emotions_path=str(out))
        assert cal.cmd_status(str(tmp_path), log=quiet) == "capture combos"
        man = cal.cmd_capture("combos", c, base=str(tmp_path), log=quiet)
    assert man[0]["id"] == "base" and any(m["id"] == "c_0_0_3" for m in man)
    result = cal.cmd_judge("combos", critic, base=str(tmp_path), log=quiet, emotions_path=str(out))
    assert (result["happy"]["eyebrow"], result["happy"]["eyes"], result["happy"]["mouth"]) == (0, 0, 3)
    assert (result["angry"]["eyebrow"], result["angry"]["eyes"], result["angry"]["mouth"]) == (2, 0, 0)
    assert result["happy"]["confidence"] == "ok" and result["sad"]["confidence"] == "low"       # грусть критик нигде не увидел
    emo = executor.load_emotions(str(out))
    assert emo["neutral"] == {"eyebrow": 0, "eyes": 0, "mouth": 0} and emo["happy"]["mouth"] == 3
    assert (tmp_path / "emotions_sheet.jpg").exists()
    assert cal.cmd_status(str(tmp_path), log=quiet) is None
