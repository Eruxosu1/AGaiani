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
    covered = cal.crop_face(str(tmp_path / "f.png"), str(tmp_path / "o.jpg"), side=256, zoom=1.0)
    im = Image.open(tmp_path / "o.jpg")
    assert im.size == (256, 256) and 0.2 < covered < 0.6
    assert cal.crop_face(str(tmp_path / "f.png"), str(tmp_path / "o2.jpg"), side=256, zoom=1.5) > covered      # приближение: лицо крупнее
    assert abs(im.getpixel((2, 2))[0] - 190) < 6                       # прозрачность заменена серым фоном


def test_fit_face_camera_moves_to_head_and_zooms_in(srv, tmp_path):
    with AniClient(port=srv.port) as c:
        cam, cam0 = cal.fit_face_camera(c, 0, str(tmp_path))
    assert cam["fov"] < cam0["fov"] / 1.2                              # приблизились (голова занимает 30 % высоты кадра)
    assert cam["target"][1] > cam0["target"][1]                        # цель поднялась к голове (верх силуэта выше центра кадра)
    assert cam["angle"] == cam0["angle"] and cam["distance"] == cam0["distance"]


def test_capture_stage_parts_end_to_end_on_mock(srv, tmp_path):
    cal.save_json(cal.mode_path(str(tmp_path)), {"mode": "static_rt", "noise": 0.0})
    lines = []
    with AniClient(port=srv.port) as c:
        man = cal.cmd_capture("parts", c, base=str(tmp_path), log=lines.append)
    ids = [m["id"] for m in man]
    assert ids[0] == "base" and len(ids) == 1 + 15 + 19              # брови не видны («чёлка»): их нет; глаза 16, рот 20 без нулевых
    assert not any(i.startswith("eyebrow") for i in ids)
    info = json.load(open(tmp_path / "counts.json", encoding="utf-8"))
    assert info["eyebrow"]["visible"] is False and info["eyes"]["visible"] and info["mouth"]["count"] == 20
    assert all(os.path.exists(tmp_path / "parts" / m["file"]) for m in man)
    assert any("НЕ ВИДЕН" in l for l in lines)
    assert not any(r["cmd"] == "set_member" and r["path"].endswith("animator.speed") for r in srv.state.history)    # аниматор не трогаем: мимика идёт через него
    poses = [(r["group"], r["category"], r["no"]) for r in srv.state.history if r["cmd"] == "set_anim"]
    assert poses[0] == (0, 0, 0) and poses[-1] == (0, 0, 61)           # съёмка в статичной начальной позе, потом снова ожидание
    assert srv.state.chars[0]["blink"] is True
    assert srv.state.chars[0]["expression"] == {"eyebrow": 0, "eyes": 0, "mouth": 0}
    assert cal.cmd_status(str(tmp_path), log=lambda *a: None) == "judge parts"


def test_capture_parts_finds_the_end_when_game_repeats_last_pattern(srv, tmp_path):
    """Как у настоящей игры: любой номер принимается и читается обратно, но лицо повторяет последний шаблон. Конец ищется по картинкам."""
    srv.state.clamp = True
    with AniClient(port=srv.port) as c:
        man = cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    info = json.load(open(tmp_path / "counts.json", encoding="utf-8"))
    assert info["eyes"]["count"] == 16 and info["mouth"]["count"] == 20      # а не пределы подсчёта (60 и 120)
    ids = [m["id"] for m in man]
    assert "mouth_19" in ids and "mouth_20" not in ids and "eyes_15" in ids and "eyes_16" not in ids


def test_capture_parts_uses_few_renders_when_part_invisible(srv, tmp_path):
    with AniClient(port=srv.port) as c:
        cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    shot = [r for r in srv.state.history if r["cmd"] == "render_frame" and "frame.png" in r["path"]]
    assert len(shot) < 1 + 4 + 15 + 20 + 10                            # у бровей хвост из трёх повторов, а не 60 снимков


def test_full_calibration_flow_on_mock_with_fake_critic(srv, tmp_path):
    """capture parts -> judge parts -> capture combos -> judge combos -> emotions.json.
    Подставной критик: рот 3 = улыбка, глаза 2 = злость; путаница (и то и другое) оценивается хуже чистых вариантов."""
    def critic(path):
        name = os.path.basename(path)
        d = {k: 0 for k in cal.RATE_KEYS}
        d["neutral"] = 5
        if name in ("mouth_3.jpg", "c_0_0_3.jpg"):
            d.update(happy=8, neutral=1)
        if name in ("eyes_2.jpg", "c_0_2_0.jpg"):
            d.update(angry=8, neutral=1)
        if name == "c_0_2_3.jpg":
            d.update(happy=4, angry=4, neutral=1)
        return json.dumps(d)
    out = tmp_path / "emotions.json"
    out.write_text(json.dumps({"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0},
                               "sad": {"eyebrow": 5, "eyes": 5, "mouth": 5}}), encoding="utf-8")      # старый мусор должен исчезнуть
    quiet = lambda *a: None
    with AniClient(port=srv.port) as c:
        cal.cmd_capture("parts", c, base=str(tmp_path), log=quiet)
        assert cal.cmd_status(str(tmp_path), log=quiet) == "judge parts"
        cal.cmd_judge("parts", critic, base=str(tmp_path), log=quiet, emotions_path=str(out))
        assert cal.cmd_status(str(tmp_path), log=quiet) == "capture combos"
        man = cal.cmd_capture("combos", c, base=str(tmp_path), log=quiet)
    assert man[0]["id"] == "base" and any(m["id"] == "c_0_0_3" for m in man)
    assert not any(m["id"].startswith("c_") and m["id"].split("_")[1] != "0" for m in man)     # брови не комбинируются: их не видно
    result = cal.cmd_judge("combos", critic, base=str(tmp_path), log=quiet, emotions_path=str(out))
    assert (result["happy"]["eyebrow"], result["happy"]["eyes"], result["happy"]["mouth"]) == (0, 0, 3)
    assert (result["angry"]["eyebrow"], result["angry"]["eyes"], result["angry"]["mouth"]) == (0, 2, 0)
    assert result["happy"]["confidence"] == "ok" and result["sad"]["confidence"] == "low"
    emo = executor.load_emotions(str(out))
    assert emo["neutral"] == {"eyebrow": 0, "eyes": 0, "mouth": 0} and emo["happy"]["mouth"] == 3
    assert emo["sad"] == {"eyebrow": None, "eyes": None, "mouth": None}     # неуверенное не записывается, старое стёрто
    assert (tmp_path / "emotions_sheet.jpg").exists()
    assert cal.cmd_status(str(tmp_path), log=quiet) is None


def test_write_emotions_accept_low_flag(tmp_path):
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0}}), encoding="utf-8")
    res = {"happy": {"eyebrow": 0, "eyes": 1, "mouth": 2, "confidence": "low", "score": 4.0, "margin": 1.0}}
    cal.write_emotions(res, str(p))
    assert executor.load_emotions(str(p))["happy"] == {"eyebrow": None, "eyes": None, "mouth": None}
    cal.write_emotions(res, str(p), accept_low=True)
    assert executor.load_emotions(str(p))["happy"]["eyes"] == 1


def test_propose_ignores_invisible_parts():
    jobs = cal.parts_jobs({"eyebrow": 3, "eyes": 3, "mouth": 3})
    scores = _scores(jobs, {"eyebrow_1": {"angry": 9}, "eyes_1": {"angry": 6}})
    prop = cal.propose(scores, jobs, emotions=["angry"], parts=("eyes", "mouth"))
    assert prop["angry"]["provisional"] == {"eyebrow": 0, "eyes": 1, "mouth": 0}         # брови 1 (9 баллов) проигнорированы


def test_reset_clears_all_but_neutral(tmp_path):
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"_status": "x", "neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0},
                             "happy": {"eyebrow": 0, "eyes": 0, "mouth": 18}, "sad": {"eyebrow": 0, "eyes": 12, "mouth": 90}}), encoding="utf-8")
    cal.cmd_reset(str(p), log=lambda *a: None)
    emo = executor.load_emotions(str(p))
    assert emo["neutral"] == {"eyebrow": 0, "eyes": 0, "mouth": 0}
    assert emo["happy"] == {"eyebrow": None, "eyes": None, "mouth": None} and emo["sad"]["eyes"] is None


def test_recapture_invalidates_stale_scores_and_later_stages(srv, tmp_path):
    """Оценки привязаны к номерам снимков: после пересъёмки старые оценки не должны использоваться (так было в первом повторном прогоне)."""
    for n in ("parts_manifest.json", "parts_scores.json", "combos_manifest.json", "combos_scores.json", "proposal.json", "emotions_sheet.jpg"):
        (tmp_path / n).write_text("{}", encoding="utf-8")
    with AniClient(port=srv.port) as c:
        cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    assert not (tmp_path / "parts_scores.json").exists() and not (tmp_path / "combos_scores.json").exists()
    assert not (tmp_path / "proposal.json").exists() and (tmp_path / "parts_manifest.json").exists()        # манифест новый
    for n in ("combos_manifest.json", "combos_scores.json"):
        (tmp_path / n).write_text("{}", encoding="utf-8")
    cal.invalidate("combos", str(tmp_path))
    assert not (tmp_path / "combos_scores.json").exists() and (tmp_path / "parts_manifest.json").exists()


def test_capture_refuses_when_initial_pose_name_mismatches(srv, tmp_path, monkeypatch):
    anims = executor.load_anims()
    bad = {**anims, "clips": {**anims["clips"], "initial": {"anim": [0, 0, 0], "name": "НЕТ_ТАКОГО"}}}
    monkeypatch.setattr(executor, "load_anims", lambda *a, **k: bad)
    cal.save_json(cal.mode_path(str(tmp_path)), {"mode": "static_rt", "noise": 0.0})
    with AniClient(port=srv.port) as c:
        with pytest.raises(SystemExit, match="ожидалось"):
            cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    assert srv.state.chars[0]["anim"] is None


def test_sheet_labels_are_ascii(tmp_path):
    res = {"happy": {"eyebrow": 0, "eyes": 1, "mouth": 2, "confidence": "low", "score": 3.0, "margin": 0.5}}
    Image.new("RGB", (64, 64)).save(tmp_path / "b.jpg")
    Image.new("RGB", (64, 64)).save(tmp_path / "c.jpg")
    out = cal.emotions_sheet(res, [{"id": "c_0_1_2", "file": "c.jpg"}], str(tmp_path), str(tmp_path / "s.jpg"), "b.jpg")
    assert os.path.exists(out)
    src = open(cal.__file__, encoding="utf-8").read()
    seg = src[src.index("def emotions_sheet"):src.index("# ---------------------------------------------------------------- команды")]
    assert "НЕТ" not in seg                                                # кириллицы в подписях листа нет (иначе квадратики)


def test_diagnose_picks_the_mode_in_which_the_face_reacts(srv, tmp_path):
    """Как в живой Studio: в реальном времени лицо работает только в ожидании, в шаге времени только в начальной позе."""
    srv.state.face_ok = {"idle_rt", "initial_step"}
    lines = []
    with AniClient(port=srv.port) as c:
        res = cal.cmd_diagnose(c, base=str(tmp_path), log=lines.append)
    rows = {r["mode"]: r for r in json.load(open(tmp_path / "diagnose.json", encoding="utf-8"))}
    assert rows["idle_rt"]["usable"] and rows["init_step"]["usable"]
    assert not rows["static_rt"]["usable"] and not rows["idle_step"]["usable"]
    assert res["mode"] in ("idle_rt", "init_step") and cal.load_mode(str(tmp_path))["mode"] == res["mode"]
    assert os.path.exists(tmp_path / "diagnose_sheet.jpg")
    assert srv.state.chars[0]["blink"] is True and srv.state.chars[0]["expression"] == {"eyebrow": 0, "eyes": 0, "mouth": 0}
    assert srv.state.chars[0]["anim"] == [0, 0, 61]                      # после проверки снова ожидание


def test_diagnose_reports_when_no_mode_works_and_keeps_old_choice(srv, tmp_path):
    srv.state.face_ok = set()
    lines = []
    with AniClient(port=srv.port) as c:
        assert cal.cmd_diagnose(c, base=str(tmp_path), log=lines.append) is None
    assert not os.path.exists(cal.mode_path(str(tmp_path)))
    assert any("Ни один режим" in l for l in lines)


def test_capture_uses_the_chosen_step_mode(srv, tmp_path):
    srv.state.face_ok = {"initial_step"}
    cal.save_json(cal.mode_path(str(tmp_path)), {"mode": "init_step", "noise": 0.0})
    with AniClient(port=srv.port) as c:
        man = cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    assert len(man) > 20 and any(r["cmd"] == "render_sequence" for r in srv.state.history)
    info = json.load(open(tmp_path / "counts.json", encoding="utf-8"))
    assert info["eyes"]["visible"] and info["mouth"]["visible"]


def test_default_mode_without_diagnose_is_the_one_that_worked_first():
    assert cal.load_mode("/nonexistent-dir")["mode"] == "idle_rt"


def test_face_delta_sees_a_small_change_that_the_mean_difference_misses():
    """Язык на живой Studio занимал около 4 % кадра: средняя разница была 0.95 при пороге 1.5, и лицо считалось неподвижным."""
    a = np.full((128, 128), 120.0, dtype=np.float32)
    b = a.copy()
    b[40:48, 50:80] += 60                                               # небольшая область (около 1.5 % кадра)
    assert float(np.abs(a - b).mean()) < 1.5
    assert cal.face_delta(a, b) > 1.0 and cal.face_delta(a, a + 2) == 0.0       # шум яркости не считается


def test_diagnose_prefers_the_quiet_simple_mode_when_several_work(srv, tmp_path):
    srv.state.face_ok = {"idle_rt", "initial_rt", "idle_step", "initial_step"}
    srv.state.sway = True                                               # в ожидании в реальном времени голова качается
    with AniClient(port=srv.port) as c:
        res = cal.cmd_diagnose(c, base=str(tmp_path), log=lambda *a: None)
    assert res["mode"] == "static_rt"                                   # idle_rt качается (шум), static_rt быстрее шаговых


# ------------------------------------------------------------------ v6: число глаз из игры, листы, пара-критик, set и verify
def test_known_eye_count_is_not_cut_short_by_subtle_differences(srv, tmp_path):
    """Живой случай: шаблонов глаз 16, но различия мелкие, и остановка по повторам нашла только 3. Число из игры должно побеждать."""
    srv.state.subtle_eyes = True
    with AniClient(port=srv.port) as c:
        man = cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    ids = [m["id"] for m in man]
    assert all(f"eyes_{n}" in ids for n in range(1, 16))
    info = json.load(open(tmp_path / "counts.json", encoding="utf-8"))
    assert info["eyes"]["count"] == 16 and info["eyes"]["visible"] is True


def test_adaptive_stop_for_other_parts_needs_six_repeats(srv, tmp_path):
    srv.state.clamp = True
    with AniClient(port=srv.port) as c:
        cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    shots = [r for r in srv.state.history if r["cmd"] == "render_frame" and "frame.png" in r["path"]]
    assert len(shots) < 1 + 15 + 6 + 19 + 6 + 8 + 6 + 10           # хвосты по шесть повторов, а не сотни снимков


def test_parts_sheets_one_per_visible_part_with_ascii_labels(srv, tmp_path):
    with AniClient(port=srv.port) as c:
        cal.cmd_capture("parts", c, base=str(tmp_path), log=lambda *a: None)
    names = sorted(p.name for p in tmp_path.glob("parts_sheet_*.jpg"))
    assert names == ["parts_sheet_eyes.jpg", "parts_sheet_mouth.jpg"]             # брови не видны: листа нет
    im = Image.open(tmp_path / "parts_sheet_eyes.jpg")
    assert im.size[0] == 8 * 170 and im.size[1] >= 2 * 184


def test_parse_scores_label_format_and_legacy_format():
    s = cal.parse_scores('{"label": "Happy", "intensity": 8, "mouth": "open", "eyes": "closed"}')
    assert s["happy"] == 8.0 and s["neutral"] == 0.0 and s["_label"] == "happy" and s["_mouth"] == "open"
    n = cal.parse_scores('{"label": "neutral", "intensity": 3}')
    assert n["neutral"] == 10.0 and sum(v for k, v in n.items() if not k.startswith("_") and k != "neutral") == 0
    o = cal.parse_scores('{"label": "other", "intensity": 9}')
    assert o["neutral"] == 0.0 and o["_label"] == "other"                          # язык: ни нейтрально, ни эмоция
    assert cal.parse_scores('{"label": "ужас", "intensity": 5}')["_label"] == "other"
    old = cal.parse_scores('{"happy": 7, "neutral": 1}')
    assert old["happy"] == 7.0 and "_label" not in old


def test_judge_with_reference_sends_pairs_and_marks_base_neutral(tmp_path):
    for n in ("base", "a"):
        Image.new("RGB", (64, 64), (100, 100, 100)).save(tmp_path / f"{n}.jpg")
    seen = []

    def backend(path):
        seen.append(path)
        return json.dumps({"label": "happy", "intensity": 6})
    manifest = [{"id": "base", "file": "base.jpg"}, {"id": "a", "file": "a.jpg"}]
    s = cal.judge(manifest, str(tmp_path), str(tmp_path / "s.json"), backend, log=lambda *a: None, reference=str(tmp_path / "base.jpg"))
    assert s["base"]["neutral"] == 10.0 and s["a"]["happy"] == 6.0
    assert len(seen) == 1 and os.path.basename(seen[0]) == "a.jpg" and "_pairs" in seen[0]
    pair = Image.open(seen[0])
    assert pair.size == (384 * 2 + 6, 384)                                         # эталон слева, проверяемое справа


def test_set_writes_manual_entries_and_validates(tmp_path):
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0}}), encoding="utf-8")
    cal.cmd_set("happy", 0, 3, 5, str(p), log=lambda *a: None)
    cal.cmd_set("playful", 0, 0, 13, str(p), log=lambda *a: None)                  # новое имя эмоции допустимо
    emo = executor.load_emotions(str(p))
    assert emo["happy"] == {"eyebrow": 0, "eyes": 3, "mouth": 5, "confidence": "manual", "score": None, "margin": None}
    assert emo["playful"]["mouth"] == 13
    for bad in (("neutral", 0, 0, 0), ("", 0, 0, 0), ("sad", -1, 0, 0)):
        with pytest.raises(SystemExit):
            cal.cmd_set(*bad, path=str(p), log=lambda *a: None)
    script = {"say": "", "actions": [{"t": 0.0, "do": "emotion", "name": "happy"}]}
    frames, warns = executor.build_timeline(script, 10, [0.0], emo)
    assert frames[0][0] == {"cmd": "set_expression", "eyebrow": 0, "eyes": 3, "mouth": 5} and not warns


def test_verify_makes_sheet_for_calibrated_emotions_only(srv, tmp_path):
    p = tmp_path / "e.json"
    p.write_text(json.dumps({"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0},
                             "happy": {"eyebrow": 0, "eyes": 3, "mouth": 5}, "sad": {"eyebrow": None, "eyes": None, "mouth": None}}), encoding="utf-8")
    with AniClient(port=srv.port) as c:
        out = cal.cmd_verify(c, base=str(tmp_path), path=str(p), log=lambda *a: None)
    assert os.path.exists(out)
    assert sorted(f.name for f in (tmp_path / "verify").glob("emo_*.jpg")) == ["emo_happy.jpg", "emo_neutral.jpg"]
    assert Image.open(out).size[0] == 2 * 256
    emptyp = tmp_path / "empty.json"
    emptyp.write_text(json.dumps({"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0}}), encoding="utf-8")
    with AniClient(port=srv.port) as c:
        with pytest.raises(SystemExit, match="нет заданных"):
            cal.cmd_verify(c, base=str(tmp_path), path=str(emptyp), log=lambda *a: None)


def test_cli_accepts_set_with_emotion_as_stage_and_rejects_bad_stage(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(cal, "cmd_set", lambda *a, **k: calls.append(a))
    cal.main(["set", "happy", "--eyes", "3", "--mouth", "5"])
    assert calls == [("happy", 0, 3, 5)]
    with pytest.raises(SystemExit):
        cal.main(["capture", "nonsense"])


# ------------------------------------------------------------------ критик: самопроверка Ollama и модели
def _fake_get(models, version="0.9.9", ps=None):
    def get(path):
        if path == "/api/version":
            return {"version": version}
        if path == "/api/tags":
            return {"models": models}
        if path == "/api/ps":
            return {"models": ps or []}
        raise AssertionError(path)
    return get


MODEL = {"name": "qwen2.5vl:7b", "details": {"parameter_size": "8.3B", "quantization_level": "Q4_K_M", "family": "qwen25vl"}}


def _good_ask(path, prompt):
    n = os.path.basename(path)
    if "pair_same" in n:
        return json.dumps({"label": "neutral", "intensity": 0})
    if "pair_diff" in n:
        return json.dumps({"label": "other", "intensity": 8})
    return {"t1.png": "Red", "t2.png": "blue.", "t3.png": "3"}[n]


def _parts_dir(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    Image.new("RGB", (64, 64), (120, 120, 120)).save(d / "base.jpg")
    Image.new("RGB", (64, 64), (200, 50, 50)).save(d / "mouth_13.jpg")
    (tmp_path / "parts_manifest.json").write_text(json.dumps([
        {"id": "base", "file": "base.jpg", "delta": 0.0}, {"id": "mouth_13", "file": "mouth_13.jpg", "delta": 4.1},
        {"id": "mouth_2", "file": "mouth_2.jpg", "delta": 0.6}]), encoding="utf-8")


def test_critic_ok_when_model_sees_shapes_and_tells_faces_apart(tmp_path):
    _parts_dir(tmp_path)
    lines = []
    res = cal.cmd_critic(base=str(tmp_path), get=_fake_get([MODEL], ps=[{"name": "qwen2.5vl:7b", "size": 6e9, "size_vram": 6e9}]),
                         ask=_good_ask, log=lines.append)
    assert res["ok"] and res["vision"] and res["faces"]["discriminates"] and res["faces"]["strongest"] == "mouth_13"
    text = "\n".join(lines)
    assert "Ollama 0.9.9" in text and "Q4_K_M" in text and "на видеокарте" in text and "критик в порядке" in text


def test_critic_reports_blind_model(tmp_path):
    _parts_dir(tmp_path)
    res = cal.cmd_critic(base=str(tmp_path), get=_fake_get([MODEL]), ask=lambda p, q: json.dumps({"label": "neutral", "intensity": 10}), log=lambda *a: None)
    assert not res["ok"] and not res["vision"]


def test_critic_reports_model_that_cannot_tell_faces_apart(tmp_path):
    _parts_dir(tmp_path)

    def ask(path, prompt):
        if "pair" in os.path.basename(path):
            return json.dumps({"label": "neutral", "intensity": 10})           # на всё отвечает «нейтрально» (как в первом повторном прогоне)
        return _good_ask(path, prompt)
    lines = []
    res = cal.cmd_critic(base=str(tmp_path), get=_fake_get([MODEL]), ask=ask, log=lines.append)
    assert res["vision"] and not res["faces"]["discriminates"] and not res["ok"]
    assert any("parts_sheet" in l for l in lines)                              # подсказка: выбирать по листам


def test_critic_without_parts_still_checks_vision(tmp_path):
    res = cal.cmd_critic(base=str(tmp_path), get=_fake_get([MODEL]), ask=lambda p, q: {"t1.png": "red", "t2.png": "blue", "t3.png": "3"}[os.path.basename(p)],
                         log=lambda *a: None)
    assert res["ok"] and res["faces"] is None


def test_critic_fails_clearly_when_ollama_down_or_model_missing(tmp_path):
    def down(path):
        raise OSError("connection refused")
    with pytest.raises(SystemExit, match="Ollama не отвечает"):
        cal.cmd_critic(base=str(tmp_path), get=down, ask=_good_ask, log=lambda *a: None)
    with pytest.raises(SystemExit, match="ollama pull qwen2.5vl:7b"):                 # пустой список после переустановки
        cal.cmd_critic(base=str(tmp_path), get=_fake_get([]), ask=_good_ask, log=lambda *a: None)
    with pytest.raises(SystemExit, match="ollama pull"):
        cal.cmd_critic(base=str(tmp_path), get=_fake_get([{"name": "qwen2.5:7b"}]), ask=_good_ask, log=lambda *a: None)


def test_critic_warns_about_cpu_fallback(tmp_path):
    lines = []
    cal.cmd_critic(base=str(tmp_path), get=_fake_get([MODEL], ps=[{"name": "qwen2.5vl:7b", "size": 6e9, "size_vram": 1e9}]),
                   ask=lambda p, q: {"t1.png": "red", "t2.png": "blue", "t3.png": "3"}[os.path.basename(p)], log=lines.append)
    assert any("процессоре" in l for l in lines)


# ---------------------------------------------------------------- Ollama: способы вызова и проба
class _FakeOllama:
    """Поддельный сервер Ollama: запоминает запросы; ведёт себя как у пользователя: с format=json отвечает пустым {}."""
    def __init__(self, empty_with_json=True):
        import http.server, threading
        outer = self
        self.requests = []
        self.empty_with_json = empty_with_json

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append((self.path, body))
                txt = "{}" if (body.get("format") == "json" and outer.empty_with_json) else "blue"
                out = {"message": {"content": txt}} if self.path.endswith("/chat") else {"response": txt}
                data = json.dumps(out).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


def test_ollama_ask_builds_generate_and_chat_requests(tmp_path):
    img = tmp_path / "a.png"
    Image.new("RGB", (8, 8), (0, 0, 255)).save(img)
    fo = _FakeOllama()
    try:
        assert cal.ollama_ask("m", fo.url, api="generate", fmt=None)(str(img), "q") == "blue"
        assert cal.ollama_ask("m", fo.url, api="chat", fmt=None, num_ctx=4096)(str(img), "q") == "blue"
        assert cal.ollama_ask("m", fo.url, api="generate", fmt="json")(str(img), "q") == "{}"
    finally:
        fo.close()
    (p1, b1), (p2, b2), (p3, b3) = fo.requests
    assert p1 == "/api/generate" and "format" not in b1 and b1["images"] and b1["prompt"] == "q"
    assert p2 == "/api/chat" and b2["messages"][0]["images"] and b2["options"]["num_ctx"] == 4096 and "format" not in b2
    assert p3 == "/api/generate" and b3["format"] == "json"


def test_selftest_in_json_mode_asks_for_json_instead_of_one_word(tmp_path):
    """Ошибка v6: запрос «ответь одним словом» при принудительном JSON давал {} и ложное «не видит картинки»."""
    seen = []
    def ask(path, prompt):
        seen.append(prompt)
        return json.dumps({"answer": {"t1.png": "red", "t2.png": "blue", "t3.png": 3}[os.path.basename(path)]})
    ask.json_mode = True
    res = cal.critic_selftest(ask, str(tmp_path / "w"), log=lambda *a: None)
    assert res["vision"] and all("JSON" in q for q in seen)


def test_probe_finds_the_working_call_style_and_judge_uses_it(tmp_path):
    img = tmp_path / "x.png"
    Image.new("RGB", (8, 8)).save(img)
    fo = _FakeOllama()                                                  # generate+json: пусто; без формата: слова
    names = [{"name": "qwen2.5vl:7b"}, {"name": "llama3.1:8b"}]
    lines = []
    try:
        factory = lambda m, api, fmt: cal.ollama_ask(m, fo.url, api=api, fmt=fmt)
        # «модель» отвечает по номеру картинки, чтобы фигуры были опознаны, когда ответ не пустой
        def wrap(m, api, fmt):
            inner = cal.ollama_ask(m, fo.url, api=api, fmt=fmt)
            def ask(path, prompt):
                r = inner(path, prompt)
                return r if r == "{}" else {"t1.png": "red", "t2.png": "blue", "t3.png": "3"}.get(os.path.basename(path), '{"label": "neutral"}')
            ask.json_mode = inner.json_mode
            return ask
        top = cal.cmd_probe(base=str(tmp_path), get=lambda p: {"models": names}, factory=wrap, log=lines.append)
    finally:
        fo.close()
    assert top["fmt"] is None and top["api"] in ("generate", "chat")
    assert [m for m in lines if "llama3.1" in m] == []                  # не «зрячие» модели не пробуются
    cfg = cal.load_critic_cfg(str(tmp_path))
    assert cfg["model"] == "qwen2.5vl:7b" and cfg["fmt"] is None
    back = cal.ollama_vision_backend(base=str(tmp_path))                # judge возьмёт записанный способ
    fo2 = _FakeOllama(empty_with_json=False)
    try:
        back2 = cal.ollama_vision_backend(url=fo2.url + "/api/generate", base=str(tmp_path))
        back2(str(img))
    finally:
        fo2.close()
    assert "format" not in fo2.requests[0][1]


def test_probe_reports_when_nothing_sees(tmp_path):
    lines = []
    ask_blank = lambda m, api, fmt: (lambda p, q: "{}")
    assert cal.cmd_probe(base=str(tmp_path), get=lambda p: {"models": [{"name": "qwen2.5vl:7b"}]}, factory=ask_blank, log=lines.append) is None
    assert any("ни одна связка" in l for l in lines) and not os.path.exists(cal.critic_cfg_path(str(tmp_path)))


def test_verify_only_selected_emotions_in_a_grid(srv, tmp_path, fast_sleep=None):
    p = tmp_path / "emotions.json"
    cal.save_json(str(p), {"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0},
                           **{n: {"eyebrow": 0, "eyes": i, "mouth": 2} for i, n in enumerate(["a", "b", "c", "d", "e", "f", "g", "h"], 1)}})
    cal.save_json(cal.mode_path(str(tmp_path)), {"mode": "static_rt", "noise": 0.0})
    with AniClient(port=srv.port) as c:
        out = cal.cmd_verify(c, base=str(tmp_path), path=str(p), log=lambda *a: None, only=["b", "g"])
        assert Image.open(out).size == (256 * 3, 272)                                  # neutral + b + g в одном ряду
        out = cal.cmd_verify(c, base=str(tmp_path), path=str(p), log=lambda *a: None)
        assert Image.open(out).size == (256 * 6, 2 * 272)                              # 9 лиц: два ряда по 6, а не одна строка в 2300 пикселей
        with pytest.raises(SystemExit) as e:
            cal.cmd_verify(c, base=str(tmp_path), path=str(p), log=lambda *a: None, only=["b", "нет"])
        assert "нет эмоций" in str(e.value)


def test_unset_removes_trial_emotions_but_protects_neutral_and_clip_emotions(tmp_path):
    p = str(tmp_path / "emotions.json")
    lib = str(tmp_path / "library.json")
    cal.save_json(p, {"_status": "x", "neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0},
                      "sad": {"eyebrow": 6, "eyes": 5, "mouth": 12}, "sad_b": {"eyebrow": 6, "eyes": 3, "mouth": 21},
                      "shy_b": {"eyebrow": 8, "eyes": 10, "mouth": 9}})
    cal.save_json(lib, {"clips": [{"name": "sad", "anim": "idle", "emotion": "sad"}, {"name": "idle", "anim": "idle"}]})
    lines = []
    removed = cal.cmd_unset(["sad_b", "shy_b", "sad", "neutral", "нет"], path=p, library_path=lib, log=lines.append)
    assert removed == ["sad_b", "shy_b"]
    left = json.load(open(p, encoding="utf-8"))
    assert set(left) == {"_status", "neutral", "sad"}                           # служебные ключи и защищённые эмоции на месте
    assert any("на неё ссылается клип" in l for l in lines) and any("neutral не удаляется" in l for l in lines)
