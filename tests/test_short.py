# -*- coding: utf-8 -*-
import json
import os
import shutil
import subprocess

import pytest
from PIL import Image

from tools.brain import director, short
from tools.clip import backdrop, sequence

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="нужен ffmpeg")

COLORS = {"idle": "gray", "talk_a": "0xff00ff", "talk_b": "0xff00ff", "talk_happy": "0xff0000", "wave": "0x00ff00", "clap": "0x0000ff"}
LOOPS = {"idle", "talk_a", "talk_b", "talk_happy"}
DURATION = {"wave": 1.2, "clap": 1.0}


def _clip(root, name, size="90x160"):
    d = root / "ani_main" / name
    d.mkdir(parents=True)
    dur = DURATION.get(name, 1.0)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c={COLORS[name]}:s={size}:d={dur}:r=15,format=yuva420p",
                    "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", str(d / "clip.webm")], check=True)
    (d / "clip.json").write_text(json.dumps({"duration_s": dur, "loop": name in LOOPS}), encoding="utf-8")


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    root = tmp_path_factory.mktemp("library")
    for n in COLORS:
        _clip(root, n)
    return str(root)


def _frame(video, t, tmp_path, name="f.png"):
    p = tmp_path / name
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(t), "-i", video, "-frames:v", "1", str(p)], check=True)
    return Image.open(p).convert("RGB")


def _dominant(px):
    r, g, b = px
    return "red" if r > 150 and g < 100 and b < 100 else "green" if g > 150 and r < 100 and b < 100 else "blue" if b > 150 and r < 100 and g < 100 \
        else "magenta" if r > 150 and b > 150 and g < 100 else "gray" if abs(r - g) < 30 and abs(g - b) < 30 and 90 < r < 170 else "other"


def test_library_clips_reads_durations_and_loop_flags(lib):
    c = short.library_clips(lib)
    assert set(c) == set(COLORS) and c["wave"]["duration"] == 1.2 and c["wave"]["loop"] is False and c["talk_a"]["loop"] is True
    assert short.library_clips(lib, "нет") == {}


def test_plan_puts_talk_clip_of_the_emotion_and_inserts_gestures_without_overlaps(lib):
    clips = short.library_clips(lib)
    slots, total, warns = short.plan_clips(short.DEMO_SCRIPT, clips)
    assert total == pytest.approx(0.3 + director.speech_seconds(short.DEMO_SCRIPT["say"]) + 1.0, abs=0.001)
    assert not warns
    assert slots[0]["clip"] == "talk_happy" and slots[0]["start"] == 0.0                   # радость с нуля: сразу talk_happy
    g = [s for s in slots if not s["loop"]]
    assert [s["clip"] for s in g] == ["wave", "clap"] and g[0]["start"] == pytest.approx(0.6) and g[0]["end"] == pytest.approx(1.8)
    for a, b in zip(slots, slots[1:]):
        assert a["end"] <= b["start"] + 1e-6 and a["end"] > a["start"]                    # без наложений и с положительной длиной
    assert slots[-1]["end"] == pytest.approx(total, abs=0.25)
    assert all(s["clip"] == "talk_happy" for s in slots if s["loop"])


def test_plan_skips_missing_and_late_gestures_and_uses_neutral_talk_for_other_emotions(lib):
    clips = short.library_clips(lib)
    script = {"say": "Коротко.", "actions": [{"t": 0.0, "do": "emotion", "name": "surprised"}, {"t": 0.5, "do": "gesture", "name": "dance"},
                                              {"t": 9.0, "do": "gesture", "name": "wave"}]}
    slots, total, warns = short.plan_clips(script, clips)
    assert len(warns) == 2 and any("dance" in w for w in warns) and any("не помещается" in w for w in warns)
    assert [s["clip"] for s in slots] == ["talk_a"] and slots[0]["end"] == pytest.approx(total)        # у surprised нет talk-клипа: нейтральный
    only_idle = {"idle": clips["idle"]}
    assert short.plan_clips({"say": "а", "actions": []}, only_idle)[0][0]["clip"] == "idle"
    with pytest.raises(SystemExit):
        short.plan_clips({"say": "а", "actions": []}, {})


def test_plan_switches_the_base_clip_when_the_emotion_changes(lib):
    clips = short.library_clips(lib)
    script = {"say": "Это достаточно длинная реплика, чтобы она шла несколько секунд подряд.",
              "actions": [{"t": 0.0, "do": "emotion", "name": "happy"}, {"t": 2.0, "do": "emotion", "name": "neutral"}]}
    slots, total, _ = short.plan_clips(script, clips)
    assert [s["clip"] for s in slots][0] == "talk_happy" and slots[-1]["clip"] in ("talk_a", "talk_b")
    assert slots[1]["start"] == pytest.approx(2.3)                                         # смена эмоции на t = 2.0 с + 0.3 с до реплики


def test_subtitles_cover_the_whole_speech_in_order():
    say = "Привет! Смотрите, что у нас новенького. Заходите, будет интересно, обещаю вам это!"
    ch = short.subtitle_chunks(say, 6.0)
    assert " ".join(t for _, _, t in ch) == say
    assert ch[0][0] == pytest.approx(0.3) and ch[-1][1] == pytest.approx(6.3)
    assert all(a[1] == pytest.approx(b[0]) for a, b in zip(ch, ch[1:])) and all(len(t) <= 34 + 12 for _, _, t in ch)


def test_backdrop_makes_a_video_of_the_right_size_and_length(tmp_path):
    out = backdrop.make_backdrop(str(tmp_path / "bg.mp4"), 1.0, "ANIMAGROSS", [(0.0, 1.0, "Привет, это проверка субтитров")], (270, 480), 10)
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_frames", "-of", "json", out],
                       capture_output=True, text=True)
    st = json.loads(r.stdout)["streams"][0]
    assert (st["width"], st["height"]) == (270, 480) and int(st["nb_frames"]) == 10


def test_sequence_shows_each_clip_only_inside_its_slot(lib, tmp_path):
    bg = backdrop.make_backdrop(str(tmp_path / "bg.mp4"), 2.0, "", [], (270, 480), 10)
    clips = short.library_clips(lib)
    slots = [{"path": clips["wave"]["path"], "start": 0.4, "end": 1.0, "loop": False},
             {"path": clips["clap"]["path"], "start": 1.0, "end": 1.6, "loop": False}]
    out = str(tmp_path / "o.mp4")
    sequence.run(sequence.build_multi_cmd("ffmpeg", bg, slots, out, width=180, pos="bc", margin=0, duration=2.0))
    at = lambda t: _dominant(_frame(out, t, tmp_path).getpixel((135, 470)))             # низ по центру: где стоит клип
    assert at(0.15) not in ("green", "blue") and at(0.7) == "green" and at(1.3) == "blue" and at(1.85) not in ("green", "blue")
    with pytest.raises(ValueError):
        sequence.build_multi_cmd("ffmpeg", bg, [], out)
    with pytest.raises(ValueError):
        sequence.build_multi_cmd("ffmpeg", bg, slots, out, pos="nowhere")


def test_demo_short_end_to_end(lib, tmp_path):
    out = str(tmp_path / "s.mp4")
    res = short.main(["--demo", "--library", lib, "--out", out, "--size", "270x480", "--fps", "10", "--width", "180"])
    assert os.path.exists(out) and os.path.exists(str(tmp_path / "s_script.json")) and not os.path.exists(str(tmp_path / "s_bg.mp4"))
    d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", out],
                             capture_output=True, text=True).stdout)
    assert d == pytest.approx(res["duration"], abs=0.3)
    px = lambda t: _dominant(_frame(out, t, tmp_path).getpixel((135, 440)))             # клип стоит с отступом 20 px от низа
    assert px(0.3) == "red" and px(1.2) == "green"                                          # talk_happy, затем wave (0.6-1.8 с)
    assert json.load(open(tmp_path / "s_script.json", encoding="utf-8"))["say"].startswith("Привет")


def test_event_goes_through_the_director_and_a_missing_library_is_explained(lib, tmp_path):
    script = {"say": "Новая фигурка!", "actions": [{"t": 0.0, "do": "emotion", "name": "happy"}, {"t": 0.2, "do": "gesture", "name": "wave"}]}
    out = str(tmp_path / "e.mp4")
    res = short.main(["вышла фигурка", "--library", lib, "--out", out, "--size", "270x480", "--fps", "10", "--dry-run"],
                     backend=lambda p, schema=None: json.dumps(script))
    assert res["slots"][0]["clip"] == "talk_happy" and any(s["clip"] == "wave" for s in res["slots"]) and res["cmd"][0] == "ffmpeg"
    with pytest.raises(SystemExit) as e:
        short.main(["--demo", "--library", str(tmp_path / "пусто"), "--out", out])
    assert "library" in str(e.value)


def test_last_gesture_is_not_cut():
    from tools.brain import short
    clips = {n: {"path": n, "duration": 4.0, "loop": n.startswith("talk")} for n in ("talk_a", "talk_b", "clap")}
    script = {"say": "а" * 52, "actions": [{"t": 3.5, "do": "gesture", "name": "clap"}]}
    slots, total, _ = short.plan_clips(script, clips)
    clap = next(s for s in slots if s["clip"] == "clap")
    assert clap["end"] - clap["start"] == pytest.approx(4.0) and total >= clap["end"]
