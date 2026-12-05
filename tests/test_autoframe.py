import tempfile

import numpy as np
import pytest
from PIL import Image

from tools.bridge.client import AniClient
from tools.bridge.mock_server import start_in_thread
from tools.brain import autoframe

ENTRIES = [{"name": "idle", "anim": "idle"}, {"name": "wave", "anim": "wave", "wrap_idle": 0.1}]


@pytest.mark.parametrize("start", [
    {"fov": 14.0, "target": [0.8, 10.5, 0]},     # слишком близко и сбоку: обрезан со всех сторон
    {"fov": 40.0, "target": [-1.0, 7.0, 0]},     # слишком далеко
    {"fov": 23.0, "target": [0, 13.0, 0]},       # слишком много места над головой
    {"fov": 60.0, "target": [0, 9, 0]},
    {"fov": 23.0, "target": [0, 10, 0]},         # уже хорошо
])
def test_autoframe_converges_from_bad_cameras(start):
    srv, _ = start_in_thread(0)
    try:
        srv.state.camera.update(start)
        with AniClient(port=srv.port) as c:
            res = autoframe.run(c, ENTRIES, tempfile.mkdtemp(), fps=10, log=lambda *a: None)
        assert res["ok"], res["history"]
        W, H = 270, 480
        x0, y0, x1, y1 = res["history"][-1]["bbox"]
        assert x0 > 0.03 * W and x1 < 0.97 * W and y0 > 0.03 * H           # ничего не обрезано по бокам и сверху
        assert (x1 - x0) >= 0.6 * W                                         # и персонаж не мелкий
    finally:
        srv.shutdown()
        srv.server_close()


def test_autoframe_good_camera_needs_one_round():
    srv, _ = start_in_thread(0)
    try:
        with AniClient(port=srv.port) as c:
            res = autoframe.run(c, ENTRIES, tempfile.mkdtemp(), fps=10, log=lambda *a: None)
        assert len(res["history"]) == 1 and res["camera"]["fov"] == 23.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_scale_jacobian_inverse_to_tan_half_fov():
    J = np.array([[10.0, 0.0], [0.0, 10.0]])
    import math
    half = autoframe.scale_jacobian(J, 60.0, 30.0)
    assert abs(half[0, 0] - 10.0 * math.tan(math.radians(30)) / math.tan(math.radians(15))) < 1e-9
    assert np.allclose(autoframe.scale_jacobian(J, 45.0, 45.0), J)


def test_plan_camera_zooms_out_when_saturated_and_keeps_margins_logic():
    J = np.array([[47.0, 0.0], [0.0, 48.0]])
    cam = {"target": [0, 10, 0], "angle": [15, 180, 0], "distance": 25.0, "fov": 14.0}
    new, z = autoframe.plan_camera(cam, (0, 0, 270, 480), (270, 480), J)            # упёрлись во всё
    assert z <= 0.75 and new["fov"] > 14.0                                          # отъехали
    dw = np.array(new["target"][:2]) - np.array(cam["target"][:2])
    py = (J @ dw)[1]
    top_after = ((0 + py) - 240) * z + 240                                          # где окажется верх после сдвига и отъезда
    assert 20 <= top_after <= 120                                                   # верх в кадре с отступом, без чрезмерного запаса


def test_alpha_bbox_and_empty(tmp_path):
    arr = np.zeros((100, 80, 4), np.uint8)
    arr[10:60, 5:30] = (1, 2, 3, 255)
    Image.fromarray(arr).save(tmp_path / "a.png")
    Image.fromarray(np.zeros((10, 10, 4), np.uint8)).save(tmp_path / "e.png")
    assert autoframe.alpha_bbox(str(tmp_path / "a.png")) == (5, 10, 30, 60)
    assert autoframe.alpha_bbox(str(tmp_path / "e.png")) is None
    assert autoframe.union_bbox([str(tmp_path / "a.png"), str(tmp_path / "e.png")]) == (5, 10, 30, 60)


def test_unique_anims_dedupes_same_animation_different_name():
    e = [{"name": "idle", "anim": "idle"}, {"name": "talk_a", "anim": "idle", "talk": True},
         {"name": "talk_b", "anim": "idle", "personality": "neutral"}, {"name": "wave", "anim": "wave"}]
    assert [x["name"] for x in autoframe.unique_anims(e)] == ["idle", "talk_b", "wave"]
