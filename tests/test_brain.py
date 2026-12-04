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


def test_emotions_file_loads_and_is_uncalibrated():
    emo = executor.load_emotions()
    assert {"neutral", "happy", "surprised"} <= set(emo)
    assert all(v is None for e in emo.values() for v in e.values())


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
    assert executor.anim_allowed(anims, 0, 0, 8)            # バイバイ
    assert not executor.anim_allowed(anims, 1, 100, 4)      # группа 1 запрещена
    assert not executor.anim_allowed(anims, 0, 5, 11)       # 脱ぐ в категории 5 не разрешена
    for name, clip in anims["clips"].items():
        assert executor.anim_allowed(anims, *clip), name
    script = {"say": "", "actions": [{"t": 0.0, "do": "gesture", "name": "wave"}]}
    f, w = executor.build_timeline(script, 10, [0.0], EMO, anims=anims)
    assert {"cmd": "set_anim", "group": 0, "category": 0, "no": 8} in f[0] and not w
    f, w = executor.build_timeline(script, 10, [0.0], EMO, anims={"clips": {"wave": [1, 100, 4]}, "allowed_ranges": []})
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


def test_shoot_picks_clip_animation_by_name(tmp_path):
    from tools.brain import shoot
    srv, _ = start_in_thread(0)
    try:
        a = shoot.build_parser().parse_args(["--name", "wave", "--seconds", "0.2", "--fps", "10", "--width", "16", "--height", "16",
                                             "--frames-dir", str(tmp_path), "--no-build", "--preroll", "0"])
        with AniClient(port=srv.port) as c:
            res = shoot.run(c, a)
        assert res["anim"] == (0, 0, 8) and srv.state.chars[0]["anim"] == [0, 0, 8]
        assert res["anim_length_s"] == 2.0
    finally:
        srv.shutdown()
        srv.server_close()
