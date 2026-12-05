import os

import numpy as np
import pytest
from PIL import Image

from tools.bridge.client import AniClient
from tools.bridge.mock_server import start_in_thread
from tools.brain import autoframe, library, shoot
from tools.clip import contact_sheet


def _frames(folder, n, w=54, h=96):
    os.makedirs(folder, exist_ok=True)
    for i in range(n):
        arr = np.zeros((h, w, 4), np.uint8)
        arr[10:90, 5 + i % 20:25 + i % 20] = (200, 100, 100, 255)
        Image.fromarray(arr).save(os.path.join(folder, f"{i:05d}.png"))


@pytest.fixture()
def srv():
    s, _ = start_in_thread(0)
    yield s
    s.shutdown()
    s.server_close()


def test_auto_every_limits_sheet_to_target():
    assert contact_sheet.auto_every(20) == 1
    assert contact_sheet.auto_every(156) == 5            # как у greet: 156 кадров -> 32 на листе
    assert contact_sheet.auto_every(140) == 5
    assert all(len(range(0, n, contact_sheet.auto_every(n))) <= 32 for n in (1, 31, 32, 33, 64, 65, 500))


def test_clip_sheet_writes_file_and_handles_empty(tmp_path):
    _frames(str(tmp_path / "f"), 70)
    out = contact_sheet.clip_sheet(str(tmp_path / "f"), str(tmp_path / "sheets" / "a.png"))
    assert os.path.exists(out)
    im = Image.open(out)
    assert im.size[0] == 8 * 120                         # 8 колонок
    assert contact_sheet.clip_sheet(str(tmp_path / "none"), str(tmp_path / "x.png")) is None


def test_pick_evenly_includes_first_and_last():
    paths = [str(i) for i in range(100)]
    got = contact_sheet.pick_evenly(paths, 12)
    assert len(got) == 12 and got[0] == "0" and got[-1] == "99"
    assert contact_sheet.pick_evenly(paths[:5], 12) == paths[:5]


def test_overview_sheet_skips_missing_clips(tmp_path):
    _frames(str(tmp_path / "idle"), 30)
    _frames(str(tmp_path / "wave"), 50)
    rows = [("idle", str(tmp_path / "idle")), ("ghost", str(tmp_path / "ghost")), ("wave", str(tmp_path / "wave"))]
    sheet = contact_sheet.overview_sheet(rows, per_row=6, thumb=(40, 70), label_w=50)
    assert sheet.size == (50 + 6 * 40, 2 * (70 + 4))
    out = contact_sheet.save_overview(rows, str(tmp_path / "o" / "ov.jpg"), per_row=6, thumb=(40, 70))
    assert os.path.getsize(out) > 0
    assert contact_sheet.save_overview([("x", str(tmp_path / "none"))], str(tmp_path / "n.jpg")) is None


def test_progress_prints_only_quarter_steps(capsys):
    cb = shoot.make_progress("greet")
    for done in range(0, 157, 2):
        cb({"done": done, "total": 156, "seconds": done})
    lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
    assert len(lines) == 3 and "25%" in lines[0] and "50%" in lines[1] and "75%" in lines[2]
    cb = shoot.make_progress("x", quiet=True)
    cb({"done": 100, "total": 100, "seconds": 1})
    assert capsys.readouterr().out == ""


def test_shoot_makes_sheet_and_reports_time(tmp_path, srv):
    base = ["--frames-dir", str(tmp_path / "renders" / "frames"), "--no-build", "--settle", "0", "--width", "16", "--height", "16",
            "--fps", "10", "--port", str(srv.port), "--seconds", "2.0"]
    a = shoot.build_parser().parse_args(["--name", "t1"] + base)
    with AniClient(port=srv.port) as c:
        res = shoot.run(c, a)
    assert res["sheet"] and os.path.exists(res["sheet"]) and os.path.basename(os.path.dirname(res["sheet"])) == "sheets"
    assert not [f for f in os.listdir(res["out_dir"]) if not f.endswith(".png")]      # лист не лежит среди кадров клипа
    a = shoot.build_parser().parse_args(["--name", "t2", "--no-sheet"] + base)
    with AniClient(port=srv.port) as c:
        assert shoot.run(c, a).get("sheet") is None
    a = shoot.build_parser().parse_args(["--name", "t3", "--quiet"] + base)
    with AniClient(port=srv.port) as c:
        assert shoot.run(c, a).get("sheet") is None


def test_library_overview_from_existing_frames(tmp_path):
    _frames(str(tmp_path / "idle"), 20)
    out = library.overview([{"name": "idle"}, {"name": "wave"}], frames_root=str(tmp_path), out=str(tmp_path / "ov.jpg"))
    assert os.path.exists(out)
    assert library.overview([{"name": "wave"}], frames_root=str(tmp_path), out=str(tmp_path / "ov2.jpg")) is None


def test_autoframe_explicit_angle_is_applied_and_still_converges(srv):
    import tempfile
    logs = []
    with AniClient(port=srv.port) as c:
        res = autoframe.run(c, [{"name": "idle", "anim": "idle"}], tempfile.mkdtemp(), fps=10, log=logs.append,
                            angle=autoframe.FRONT_ANGLE)
    assert srv.state.camera["angle"] == list(autoframe.FRONT_ANGLE)
    assert res["camera"]["angle"] == list(autoframe.FRONT_ANGLE)
    assert any("Углы камеры заданы" in str(l) for l in logs)
    assert res["ok"]


def test_autoframe_keeps_studio_angle_by_default(srv):
    import tempfile
    srv.state.camera["angle"] = [3.0, 203.5, 0.0]
    with AniClient(port=srv.port) as c:
        res = autoframe.run(c, [{"name": "idle", "anim": "idle"}], tempfile.mkdtemp(), fps=10, log=lambda *a: None)
    assert res["camera"]["angle"] == [3.0, 203.5, 0.0]
