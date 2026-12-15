import json
import math
import struct
import wave

import pytest

from tools.bridge.client import AniClient
from tools.bridge.mock_server import start_in_thread
from tools.brain import director, executor, lipsync

EMO = {"neutral": {"eyebrow": None, "eyes": None, "mouth": None},
       "happy": {"eyebrow": 1, "eyes": 2, "mouth": 3}}
GEST = ["wave", "point"]


def make_wav(path, segs, sr=16000):
    """segs: [(секунды, амплитуда 0..1)] -> синус 220 Гц нужной громкости."""
    data = []
    for sec, amp in segs:
        for i in range(int(sec * sr)):
            data.append(int(32767 * amp * math.sin(2 * math.pi * 220 * i / sr)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(struct.pack("<%dh" % len(data), *data))


def test_lipsync_open_on_sound_closed_on_silence(tmp_path):
    p = tmp_path / "v.wav"
    make_wav(p, [(0.5, 0.0), (0.5, 0.8), (0.5, 0.0)])
    c = lipsync.wav_to_mouth(str(p), fps=30)
    assert abs(len(c) - 45) <= 1
    assert max(c[:10]) < 0.05           # тишина: рот закрыт
    assert min(c[18:29]) > 0.5         # звук: рот открыт
    assert c[-1] < 0.1                  # снова тишина
    assert all(0.0 <= v <= 1.0 for v in c)


def test_lipsync_all_silent(tmp_path):
    p = tmp_path / "s.wav"
    make_wav(p, [(0.3, 0.0)])
    assert set(lipsync.wav_to_mouth(str(p))) == {0.0}


def test_extract_json_variants():
    assert director.extract_json('текст ```json\n{"a": 1}\n``` ещё') == {"a": 1}
    with pytest.raises(director.ScriptError):
        director.extract_json("нет json")
    with pytest.raises(director.ScriptError):
        director.extract_json('{"a": ')


def test_validate_script_rejects_bad():
    ok = {"say": "Привет", "actions": [{"t": 0, "do": "emotion", "name": "happy"}]}
    assert director.validate_script(ok, EMO, GEST)["actions"][0]["name"] == "happy"
    for bad in (
        {"say": "x", "actions": [{"t": 0, "do": "emotion", "name": "rage"}]},
        {"say": "x", "actions": [{"t": 1, "do": "gesture", "name": "wave"}, {"t": 0.5, "do": "look", "mode": "none"}]},
        {"say": "x", "actions": [{"t": 0, "do": "fly"}]},
        {"say": "x" * 1000, "actions": []},
        {"say": "x", "actions": [{"t": 0, "do": "pause", "seconds": 99}]},
        {"say": "x", "actions": [{"t": 0, "do": "invoke", "name": "x"}]},   # LLM не может звать произвольное
    ):
        with pytest.raises(director.ScriptError):
            director.validate_script(bad, EMO, GEST)


def test_director_retries_then_succeeds():
    answers = iter(["не json", json.dumps({"say": "Привет", "actions": [{"t": 0, "do": "gesture", "name": "wave"}]})])
    seen = []

    def backend(prompt):
        seen.append(prompt)
        return next(answers)

    d = director.Director(backend, EMO, GEST)
    s = d.plan("новая фигурка")
    assert s["actions"][0]["name"] == "wave"
    assert len(seen) == 2 and "отклонён" in seen[1]


def test_director_gives_up():
    d = director.Director(lambda p: "мусор", EMO, GEST, retries=1)
    with pytest.raises(director.ScriptError):
        d.plan("x")


def test_timeline_and_warnings():
    script = {"say": "", "actions": [{"t": 0.0, "do": "emotion", "name": "happy"},
                                     {"t": 0.1, "do": "emotion", "name": "neutral"},
                                     {"t": 0.2, "do": "gesture", "name": "wave"}]}
    frames, warns = executor.build_timeline(script, 10, [0.0, 0.5, 1.0, 0.2], EMO)
    assert frames[0][0] == {"cmd": "set_expression", "eyebrow": 1, "eyes": 2, "mouth": 3}
    assert [c["value"] for f in frames for c in f if c["cmd"] == "set_mouth_open"] == [0.0, 0.5, 1.0, 0.2]
    assert any("neutral" in w for w in warns) and any("wave" in w for w in warns)


def test_emotions_file_neutral_known_others_uncalibrated():
    emo = executor.load_emotions()
    assert {"neutral", "happy", "surprised"} <= set(emo)
    assert emo["neutral"] == {"eyebrow": 0, "eyes": 0, "mouth": 0}      # подтверждено get_state
    for k, e in emo.items():                                   # остальные: либо ещё не откалиброваны (null), либо номера шаблонов
        if k != "neutral":
            vals = [e[p] for p in ("eyebrow", "eyes", "mouth")]
            assert all(v is None for v in vals) or all(isinstance(v, int) and v >= 0 for v in vals), (k, e)


def test_end_to_end_with_mock(tmp_path):
    wav = tmp_path / "v.wav"
    make_wav(wav, [(0.2, 0.0), (0.4, 0.7)])
    mouth = lipsync.wav_to_mouth(str(wav), fps=10)
    script = director.validate_script(
        {"say": "Привет", "actions": [{"t": 0, "do": "emotion", "name": "happy"}]}, EMO, GEST)
    frames, _ = executor.build_timeline(script, 10, mouth, EMO)
    srv, _ = start_in_thread(0)
    try:
        with AniClient(port=srv.port) as c:
            n = executor.run_frames(c, 0, frames, out_dir=str(tmp_path / "fr"), width=16, height=16)
        assert n == len(mouth)
        assert srv.state.chars[0]["expression"]["mouth"] == 3
        assert srv.state.frames == n
        assert len(list((tmp_path / "fr").glob("*.png"))) == n
    finally:
        srv.shutdown()
        srv.server_close()


def test_director_cli_prints_script(capsys):
    fake = lambda p: json.dumps({"say": "Привет", "actions": [{"t": 0, "do": "gesture", "name": "wave"}]})
    director.main(["новая фигурка"], backend=fake)
    out = json.loads(capsys.readouterr().out)
    assert out["say"] == "Привет" and out["actions"][0]["name"] == "wave"


def test_fit_to_speech_trims_tail_pause_and_clamps_time():
    s = {"say": "Привет!", "actions": [{"t": 0, "do": "emotion", "name": "happy"},
                                       {"t": 8.0, "do": "gesture", "name": "wave"},
                                       {"t": 9.0, "do": "pause", "seconds": 2.0}]}
    out = director.fit_to_speech(s)
    assert [a["do"] for a in out["actions"]] == ["emotion", "gesture"]
    assert out["actions"][1]["t"] == 1.5      # короткая реплика ~1.5 с


def test_director_plan_applies_fit():
    ans = json.dumps({"say": "Привет", "actions": [{"t": 6, "do": "look", "mode": "camera"},
                                                   {"t": 7, "do": "pause", "seconds": 2}]})
    s = director.Director(lambda p: ans, EMO, GEST).plan("x")
    assert len(s["actions"]) == 1 and s["actions"][0]["t"] <= 1.5


def test_look_uses_table_or_warns():
    script = {"say": "", "actions": [{"t": 0.0, "do": "look", "mode": "camera"}]}
    f, w = executor.build_timeline(script, 10, [0.0], EMO, look={"camera": {"eyes": 1, "neck": 2}})
    assert f[0][0] == {"cmd": "set_look", "eyes": 1, "neck": 2} and not w
    f, w = executor.build_timeline(script, 10, [0.0], EMO, look=executor.load_look())
    assert any("не откалиброван" in x for x in w)


def test_shoot_dry_run_and_full_run_on_mock(tmp_path):
    from tools.brain import shoot
    srv, _ = start_in_thread(0)
    try:
        a = shoot.build_parser().parse_args(["--name", "t1", "--seconds", "0.4", "--fps", "10", "--width", "32", "--height", "32",
                                             "--frames-dir", str(tmp_path / "fr"), "--no-build"])
        with AniClient(port=srv.port) as c:
            res = shoot.run(c, a)
            assert res["count"] == 4 and res["frames_written"] == 4
        assert len(list((tmp_path / "fr" / "t1").glob("*.png"))) == 4
        a.dry_run = True
        a.name = "t2"
        with AniClient(port=srv.port) as c:
            assert shoot.run(c, a)["count"] == 4
        assert not (tmp_path / "fr" / "t2").exists()
    finally:
        srv.shutdown()
        srv.server_close()


def test_shoot_uses_wav_length_and_mouth(tmp_path):
    from tools.brain import shoot
    wav = tmp_path / "v.wav"
    make_wav(wav, [(0.2, 0.0), (0.3, 0.8)])
    srv, _ = start_in_thread(0)
    try:
        a = shoot.build_parser().parse_args(["--name", "talk", "--wav", str(wav), "--fps", "10", "--width", "16", "--height", "16",
                                             "--frames-dir", str(tmp_path / "fr"), "--no-build"])
        with AniClient(port=srv.port) as c:
            res = shoot.run(c, a)
        assert res["count"] == 5
        assert srv.state.chars[0]["mouth_open"] > 0.3     # последний кадр: голос звучит
    finally:
        srv.shutdown()
        srv.server_close()


def test_anim_whitelist_and_gesture_mapping():
    anims = executor.load_anims()
    assert executor.anim_allowed(anims, 0, 0, 68)           # ポジティブ バイバイ
    assert not executor.anim_allowed(anims, 1, 100, 4)      # группа 1 запрещена
    assert not executor.anim_allowed(anims, 0, 5, 11)       # категория 5: разрешены только перечисленные номера
    assert not executor.anim_allowed(anims, 0, 0, 72)       # блок シャン не включён
    for name in anims["clips"]:
        for p in anims["personalities"]:
            c = executor.resolve_clip(anims, name, p)
            assert executor.anim_allowed(anims, *c["anim"]), (name, p)
    assert executor.resolve_clip(anims, "wave")["anim"] == (0, 0, 68)                  # характер по умолчанию: positive
    assert executor.resolve_clip(anims, "wave", "neutral")["anim"] == (0, 0, 8)
    assert executor.resolve_clip(anims, "greet")["anim"] == (0, 5, 6)
    assert executor.resolve_clip(anims, "нет такого") is None
    with pytest.raises(ValueError):
        executor.resolve_clip(anims, "wave", "нет такого характера")
    names = executor.gesture_names(anims)
    assert "idle" not in names and "initial" not in names and "wave" in names and not any(n.startswith("stand") for n in names)
    script = {"say": "", "actions": [{"t": 0.0, "do": "gesture", "name": "wave"}]}
    f, w = executor.build_timeline(script, 10, [0.0], EMO, anims=anims)
    assert {"cmd": "set_anim", "group": 0, "category": 0, "no": 68} in f[0] and not w
    bad = {"personality": "positive", "personalities": {"positive": 61}, "clips": {"wave": {"anim": [1, 100, 4], "name": "x"}}, "allowed_ranges": []}
    f, w = executor.build_timeline(script, 10, [0.0], EMO, anims=bad)
    assert not any(c["cmd"] == "set_anim" for c in f[0]) and any("белом списке" in x for x in w)


def test_shoot_refuses_non_whitelisted_anim(tmp_path):
    from tools.brain import shoot
    srv, _ = start_in_thread(0)
    try:
        a = shoot.build_parser().parse_args(["--name", "x", "--anim", "1", "100", "4", "--seconds", "0.2", "--fps", "10",
                                             "--frames-dir", str(tmp_path), "--no-build"])
        with AniClient(port=srv.port) as c:
            with pytest.raises(SystemExit, match="белого списка"):
                shoot.run(c, a)
        assert srv.state.chars[0]["anim"] is None
    finally:
        srv.shutdown()
        srv.server_close()


def _shoot(argv, tmp_path, srv):
    from tools.brain import shoot
    base = ["--frames-dir", str(tmp_path), "--no-build", "--settle", "0", "--width", "16", "--height", "16", "--fps", "10",
            "--port", str(srv.port)]
    a = shoot.build_parser().parse_args(argv + base)
    with AniClient(port=srv.port) as c:
        return shoot.run(c, a)


@pytest.fixture()
def srv():
    s, _ = start_in_thread(0)
    yield s
    s.shutdown()
    s.server_close()


def test_shoot_picks_clip_animation_and_auto_length(tmp_path, srv):
    res = _shoot(["--name", "wave", "--preroll", "0"], tmp_path, srv)
    assert res["anim"] == (0, 0, 68) and res["anim_game_name"] == "ポジティブ：バイバイ"
    assert res["anim_length_s"] == 2.0 and res["count"] == 20             # 2.0 с * 10 к/с: длина берётся из анимации
    assert srv.state.chars[0]["anim"] == [0, 0, 68]


def test_shoot_personality_changes_block(tmp_path, srv):
    res = _shoot(["--name", "idle", "--personality", "neutral"], tmp_path, srv)
    assert res["anim"] == (0, 0, 1) and "無感情" in res["anim_game_name"]


def test_shoot_wrap_idle_returns_to_idle(tmp_path, srv):
    res = _shoot(["--name", "wave", "--wrap-idle", "0.2"], tmp_path, srv)
    assert res["count"] == 2 + 20 + 2                                     # ожидание, жест 2.0 с, ожидание
    assert srv.state.chars[0]["anim"] == [0, 0, 61]                       # в конце снова ожидание
    calls = [(r["group"], r["category"], r["no"]) for r in srv.state.history if r["cmd"] == "set_anim"]
    assert calls == [(0, 0, 68), (0, 0, 61), (0, 0, 68), (0, 0, 61)]      # измерение, старт в ожидании, жест, возврат


def test_shoot_refuses_name_mismatch(tmp_path, srv):
    from tools.brain import shoot
    anims = executor.load_anims()
    bad = {**anims, "clips": {**anims["clips"], "wave": {"personal": 7, "name": "НЕТ_ТАКОГО_СЛОВА"}}}
    orig = executor.load_anims
    executor.load_anims = lambda *a, **k: bad
    try:
        with pytest.raises(SystemExit, match="ожидалось"):
            _shoot(["--name", "wave"], tmp_path, srv)
    finally:
        executor.load_anims = orig
    assert srv.state.chars[0]["anim"] is None


def test_shoot_refuses_forbidden_numbers(tmp_path, srv):
    for triple in (["1", "100", "4"], ["0", "5", "11"]):
        with pytest.raises(SystemExit, match="белого списка"):
            _shoot(["--name", "x", "--anim"] + triple + ["--seconds", "0.2"], tmp_path, srv)
    assert srv.state.chars[0]["anim"] is None


def test_shoot_talk_mouth_and_loop_closed_ends(tmp_path, srv):
    res = _shoot(["--name", "talk", "--anim-name", "idle", "--talk", "--seed", "3", "--seconds", "1.5"], tmp_path, srv)
    assert res["count"] == 15
    mouths = [r["value"] for r in srv.state.history if r["cmd"] == "set_mouth_open"]
    assert len(mouths) == 15 and mouths[0] == 0.0 and mouths[-1] == 0.0 and max(mouths) > 0.3


def test_synthetic_mouth_deterministic_and_closed():
    a = lipsync.synthetic_mouth(140, 30, 1)
    assert a == lipsync.synthetic_mouth(140, 30, 1) and a != lipsync.synthetic_mouth(140, 30, 2)
    assert len(a) == 140 and a[0] == 0.0 and a[-1] == 0.0 and all(0.0 <= v <= 1.0 for v in a) and max(a) > 0.4


def test_shoot_dry_run_does_not_touch_game(tmp_path, srv):
    from tools.brain import shoot
    a = shoot.build_parser().parse_args(["--name", "wave", "--dry-run", "--seconds", "1", "--fps", "10", "--frames-dir", str(tmp_path),
                                         "--settle", "0"])
    with AniClient(port=srv.port) as c:
        res = shoot.run(c, a)
    assert res["count"] == 10 and srv.state.chars[0]["anim"] is None and not (tmp_path / "wave").exists()


def test_library_runs_all_clips_and_survives_failure(tmp_path, srv):
    from tools.brain import library
    entries = [{"name": "idle", "anim": "idle", "loop": True}, {"name": "bad", "anim": "wave", "wrap_idle": 0.1},
               {"name": "oops", "anim": "нет_такого_клипа"}]
    common = ["--frames-dir", str(tmp_path), "--no-build", "--settle", "0", "--width", "16", "--height", "16", "--fps", "10",
              "--port", str(srv.port)]
    lines = []
    with AniClient(port=srv.port) as c:
        rows = library.run(c, entries, common, log=lines.append)
    names = [r[0] for r in rows]
    assert names == ["idle", "bad", "oops"]
    assert rows[2][3].startswith("отказ")
    assert all(r[3].startswith(("OK", "проверить")) for r in rows[:2])
    assert "| idle |" in library.table(rows)
    with AniClient(port=srv.port) as c:
        only = library.run(c, entries, common, only={"idle"}, log=lines.append)
    assert [r[0] for r in only] == ["idle"]


def test_library_json_is_consistent_with_whitelist():
    from tools.brain import library
    anims = executor.load_anims()
    lib = library.load_library()
    names = [c["name"] for c in lib["clips"]]
    assert len(names) == len(set(names))
    for c in lib["clips"]:
        key = c.get("anim", c["name"])
        assert executor.resolve_clip(anims, key, c.get("personality")) is not None, c
        assert executor.anim_allowed(anims, *executor.resolve_clip(anims, key, c.get("personality"))["anim"]), c


def test_library_clip_emotions_exist_in_emotions_json():
    """Жест, привязанный к эмоции, которой нет в emotions.json, снимался бы с нейтральным лицом или не снимался вовсе."""
    from tools.brain import library
    emotions = executor.load_emotions()
    for c in library.load_library()["clips"]:
        if c.get("emotion"):
            assert c["emotion"] in emotions, c
    bound = {c["name"]: c["emotion"] for c in library.load_library()["clips"] if c.get("emotion")}
    assert bound["surprised"] == "surprised" and bound["shy"] == "shy" and bound["think"] == "thinking" and bound["wave"] == "happy"


def test_wrap_idle_adds_snapshot_blend_ops_in_order(tmp_path, srv):
    res = _shoot(["--name", "wave", "--wrap-idle", "0.2", "--blend", "0.2"], tmp_path, srv)
    assert res["blend_frames"] == 2
    seq = [(r["cmd"], r.get("no", r.get("frames"))) for r in srv.state.history if r["cmd"] in ("pose_snapshot", "set_anim", "pose_blend")]
    assert seq == [("set_anim", 68), ("set_anim", 61),                                   # измерение длины, старт в ожидании
                   ("pose_snapshot", None), ("set_anim", 68), ("pose_blend", 2),         # ожидание -> жест
                   ("pose_snapshot", None), ("set_anim", 61), ("pose_blend", 2)]         # жест -> ожидание


def test_blend_zero_means_hard_cut(tmp_path, srv):
    _shoot(["--name", "wave", "--wrap-idle", "0.2", "--blend", "0"], tmp_path, srv)
    assert not any(r["cmd"] in ("pose_snapshot", "pose_blend") for r in srv.state.history)


def test_camera_json_is_applied_unless_disabled(tmp_path, srv):
    cam = {"target": [0.5, 9.0, 0], "angle": [10, 180, 0], "distance": 30.0, "fov": 28.0}
    orig = executor.load_camera
    executor.load_camera = lambda *a, **k: cam
    try:
        _shoot(["--name", "idle"], tmp_path, srv)
        assert srv.state.camera["fov"] == 28.0 and srv.state.camera["distance"] == 30.0
        srv.state.camera["fov"] = 23.0
        _shoot(["--name", "idle", "--no-camera"], tmp_path, srv)
        assert srv.state.camera["fov"] == 23.0
    finally:
        executor.load_camera = orig


def test_camera_json_roundtrip_and_null_means_unset(tmp_path):
    p = tmp_path / "camera.json"
    assert executor.load_camera(str(p)) is None
    cam = {"target": [0.1234567, 10, 0], "angle": [15, 180, 0], "distance": 25, "fov": 31.23456}
    executor.save_camera(cam, str(p))
    got = executor.load_camera(str(p))
    assert got["fov"] == 31.235 and got["target"][0] == 0.123
    assert executor.load_camera() is None or isinstance(executor.load_camera(), dict)    # файл в репозитории: null = не задано


def test_shoot_reports_qa(tmp_path, srv):
    res = _shoot(["--name", "idle"], tmp_path, srv)
    assert res["qa"]["frames"] == 20 and "crop" in res["qa"]


@pytest.mark.skipif(__import__("shutil").which("ffmpeg") is None, reason="нужен ffmpeg")
def test_build_output_encoding_and_seam_parsed(tmp_path, srv):
    from tools.brain import shoot
    a = shoot.build_parser().parse_args(["--name", "enc_test", "--anim-name", "idle", "--loop", "--settle", "0", "--width", "64",
                                         "--height", "64", "--fps", "10", "--seconds", "1", "--frames-dir", str(tmp_path / "fr"),
                                         "--port", str(srv.port)])
    try:
        with AniClient(port=srv.port) as c:
            res = shoot.run(c, a)
        assert res["built"] == 0 and res["seam"] is not None              # русский вывод build_clip разобран в UTF-8
        assert "Шов цикла" in res["build_output"]
    finally:
        import shutil
        shutil.rmtree(os.path.join(shoot.ROOT, "renders", "library", "ani_main", "enc_test"), ignore_errors=True)


def test_library_status_reports_problems_from_qa():
    from tools.brain import library
    from tools.clip import clip_qa
    qa = {"frames": 30, "median_diff": 1.0, "jumps": [{"i": 14, "diff": 20.0, "ratio": 9.0}], "crop": {"left": 12}}
    s = clip_qa.summary(qa)
    assert "14" in s and "left" in s and clip_qa.summary({"jumps": [], "crop": {}}) == ""


import os   # noqa: E402  (для теста кодировки)


def test_library_status_includes_qa_problems(tmp_path, srv, monkeypatch):
    """Проблемы, найденные автопроверкой кадров, попадают в статус клипа в таблице (проверка не зависит от кадров поддельной Studio)."""
    from tools.brain import library, shoot
    from tools.clip import clip_qa
    fake = {"frames": 20, "median_diff": 1.0, "jumps": [{"i": 7, "diff": 30.0, "ratio": 9.0}], "crop": {"left": 12}}
    monkeypatch.setattr(clip_qa, "analyze", lambda *a, **k: fake)
    common = ["--frames-dir", str(tmp_path), "--no-build", "--settle", "0", "--width", "16", "--height", "16", "--fps", "10",
              "--port", str(srv.port), "--no-sheet"]
    with AniClient(port=srv.port) as c:
        rows = library.run(c, [{"name": "idle", "anim": "idle"}], common, log=lambda *a: None)
    assert rows[0][3].startswith("проверить") and "7" in rows[0][3] and "left" in rows[0][3]


def test_library_skips_clips_with_uncalibrated_emotion_and_shoots_calibrated(tmp_path, srv, monkeypatch):
    from tools.brain import library
    emo = {"neutral": {"eyebrow": 0, "eyes": 0, "mouth": 0}, "happy": {"eyebrow": None, "eyes": None, "mouth": None},
           "sad": {"eyebrow": 1, "eyes": 2, "mouth": 3}}
    monkeypatch.setattr(executor, "load_emotions", lambda *a, **k: emo)
    common = ["--frames-dir", str(tmp_path), "--no-build", "--settle", "0", "--width", "16", "--height", "16", "--fps", "10",
              "--port", str(srv.port), "--no-sheet"]
    entries = [{"name": "happy", "anim": "idle", "emotion": "happy"}, {"name": "sad", "anim": "idle", "emotion": "sad"},
               {"name": "idle", "anim": "idle"}]
    with AniClient(port=srv.port) as c:
        rows = library.run(c, entries, common, log=lambda *a: None)
    assert rows[0][3].startswith("ждёт калибровки эмоции happy")
    assert not rows[1][3].startswith("ждёт") and rows[2][0] == "idle"
    assert any(r["cmd"] == "set_expression" and (r["eyebrow"], r["eyes"], r["mouth"]) == (1, 2, 3) for r in srv.state.history)


# ---------------------------------------------------------------- режиссёр: схема, нормализация, сравнение моделей
def test_script_schema_forbids_unknown_actions_emotions_and_gestures():
    sch = director.script_schema(EMO, GEST)
    json.dumps(sch)                                                         # сериализуется
    kinds = {v["properties"]["do"]["enum"][0]: v for v in sch["properties"]["actions"]["items"]["anyOf"]}
    assert set(kinds) == {"emotion", "gesture", "look", "pause"}            # do только из четырёх, не "say"
    assert set(kinds["emotion"]["properties"]["name"]["enum"]) == set(EMO)
    assert set(kinds["gesture"]["properties"]["name"]["enum"]) == set(GEST)
    assert kinds["look"]["properties"]["mode"]["enum"] == list(director.LOOK_MODES)
    assert sch["required"] == ["say", "actions"] and "t" in kinds["emotion"]["required"]


def test_normalize_fixes_field_names_and_drops_speech_actions_but_not_unknown_names():
    raw = {"text": "Привет!", "actions": [
        {"type": "speak", "text": "Привет"},                                # речь в действиях: убирается
        {"action": "Expression", "time": "0,5", "emotion": " Happy "},      # другое имя поля, строка времени, регистр
        {"start": 1.5, "do": "animation", "gesture": "wave"}]}
    out = director.normalize_script(raw)
    assert out["say"] == "Привет!" and [a["do"] for a in out["actions"]] == ["emotion", "gesture"]
    assert out["actions"][0] == {"do": "emotion", "t": 0.5, "name": "happy"} and out["actions"][1]["t"] == 1.5
    s = director.validate_script(out, EMO, GEST)
    assert s["actions"][1]["name"] == "wave"
    with pytest.raises(director.ScriptError):                                # смысл не угадывается
        director.validate_script(director.normalize_script({"say": "", "actions": [{"do": "emotion", "t": 0, "name": "excited"}]}), EMO, GEST)


def test_director_repair_prompt_carries_the_rejection_reason_and_passes_schema():
    seen = []

    def backend(prompt, schema=None):
        seen.append((prompt, schema))
        if len(seen) == 1:
            return json.dumps({"say": "Привет", "actions": [{"t": 0, "do": "emotion", "name": "excited"}]})
        return json.dumps({"say": "Привет", "actions": [{"t": 0, "do": "emotion", "name": "happy"}]})
    backend.wants_schema = True
    s = director.Director(backend, EMO, GEST).plan("x")
    assert s["actions"][0]["name"] == "happy" and len(seen) == 2
    assert "excited" in seen[1][0] and "Прошлый ответ был отклонён" in seen[1][0]
    assert seen[0][1]["required"] == ["say", "actions"]                      # схема передана
    plain = []
    director.Director(lambda p: plain.append(p) or json.dumps({"say": "", "actions": []}), EMO, GEST).plan("x")
    assert len(plain) == 1                                                   # обычный бэкенд работает без схемы


class _OllamaServer:
    """Поддельная Ollama: запоминает тела запросов; reject(body) -> True даёт HTTP 400 (как у моделей без think или схемы)."""
    def __init__(self, reject=lambda b: False, answer='{"say": "ок", "actions": []}'):
        import http.server, threading
        outer = self
        self.bodies = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.bodies.append(body)
                if reject(body):
                    self.send_response(400); self.end_headers(); self.wfile.write(b'{"error": "unsupported"}'); return
                data = json.dumps({"response": answer}).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/api/generate"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def test_ollama_backend_sends_schema_and_think_false_then_degrades_on_400():
    sch = director.script_schema(EMO, GEST)
    srv = _OllamaServer()
    try:
        assert director.ollama_backend("m", srv.url)("p", schema=sch) == '{"say": "ок", "actions": []}'
    finally:
        srv.close()
    b = srv.bodies[0]
    assert b["format"] == sch and b["think"] is False and b["options"]["temperature"] == 0.7 and b["stream"] is False

    srv = _OllamaServer(reject=lambda b: "think" in b)                        # модель без поддержки think
    try:
        director.ollama_backend("m", srv.url)("p", schema=sch)
    finally:
        srv.close()
    assert len(srv.bodies) == 2 and "think" not in srv.bodies[1] and srv.bodies[1]["format"] == sch

    srv = _OllamaServer(reject=lambda b: "think" in b or isinstance(b["format"], dict))     # и без схемы
    try:
        director.ollama_backend("m", srv.url)("p", schema=sch)
    finally:
        srv.close()
    assert len(srv.bodies) == 3 and srv.bodies[2]["format"] == "json" and "think" not in srv.bodies[2]

    srv = _OllamaServer(reject=lambda b: True)                               # совсем не работает: ошибка доходит до вызывающего
    try:
        with pytest.raises(Exception):
            director.ollama_backend("m", srv.url)("p")
    finally:
        srv.close()


def test_director_cli_compares_models_and_survives_one_failure(capsys):
    good = json.dumps({"say": "Привет, смотрите!", "actions": [{"t": 0, "do": "emotion", "name": "happy"}, {"t": 0.5, "do": "gesture", "name": "wave"}]})

    def factory(m):
        return (lambda p: good) if m == "good" else (lambda p: "мусор без json")
    director.main(["событие", "--models", "good,bad"], backend_factory=factory)
    out = capsys.readouterr().out
    assert "=== good ===" in out and "=== bad ===" in out and "ОШИБКА" in out
    assert "| good |" in out and "| ок |" in out and "| ошибка |" in out
    assert "0.5  gesture  wave" in out


def test_director_cli_prints_raw_answer_when_the_model_fails(capsys):
    with pytest.raises(director.ScriptError):
        director.main(["событие"], backend=lambda p: '{"say": "x", "actions": [{"t": 0, "do": "dance", "name": "x"}]}')
    assert "Сырой ответ модели" in capsys.readouterr().out
