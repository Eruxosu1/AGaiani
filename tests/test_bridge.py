import json
import pytest

from tools.bridge import protocol
from tools.bridge.client import AniClient, BridgeError
from tools.bridge.mock_server import start_in_thread
from tools.bridge import probe_api


@pytest.fixture()
def server():
    srv, _ = start_in_thread(0)
    yield srv
    srv.shutdown()
    srv.server_close()


def test_validate_ok_and_errors():
    assert protocol.validate("set_mouth_open", {"char": 0, "value": 0.5}) == []
    assert protocol.validate("set_mouth_open", {"char": 0, "value": 1.5})
    assert protocol.validate("set_mouth_open", {"char": 0})
    assert protocol.validate("set_mouth_open", {"char": 0, "value": 0.1, "x": 1})
    assert protocol.validate("nope", {})
    assert protocol.validate("set_mouth_open", {"char": True, "value": 0.1})  # bool не int


def test_catalog_mentions_all_commands():
    txt = protocol.catalog_text()
    for name in protocol.COMMANDS:
        assert name in txt


def test_ping_and_calls(server, tmp_path):
    log = tmp_path / "s.jsonl"
    with AniClient(port=server.port, log_path=str(log)) as c:
        assert c.ping()["protocol"] == protocol.VERSION
        assert c.list_chars()[0]["key"] == 0
        assert c.set_mouth_open(0, 0.7) == 0.7
        c.set_expression(0, eyebrow=2, mouth=3)
        assert server.state.chars[0]["expression"] == {"eyebrow": 2, "eyes": 0, "mouth": 3}
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 4 and lines[0]["req"]["cmd"] == "ping" and lines[0]["resp"]["ok"]


def test_errors(server):
    with AniClient(port=server.port) as c:
        with pytest.raises(BridgeError):
            c.set_mouth_open(5, 0.1)          # нет персонажа 5 (ошибка от сервера)
        with pytest.raises(BridgeError):
            c.call("set_mouth_open", char=0, value=9.0)   # ошибка проверки на клиенте
        assert c.ping()                        # соединение после ошибки живо


def test_render_frame(server, tmp_path):
    from PIL import Image
    p = tmp_path / "f" / "0.png"
    with AniClient(port=server.port) as c:
        c.render_frame(str(p), 32, 48)
    im = Image.open(p)
    assert im.size == (32, 48) and im.mode == "RGBA"


def test_probe_writes_report(server, tmp_path):
    with AniClient(port=server.port) as c:
        rep = probe_api.probe(c, str(tmp_path / "probe"))
    assert (tmp_path / "probe" / "summary.md").exists()
    assert any(k.startswith("ChaControl/") for k in rep["found"])
    assert (tmp_path / "probe" / "ChaControl.mouth.json").exists()


def test_selftest_on_mock(server, tmp_path):
    from tools.bridge import selftest
    with AniClient(port=server.port) as c:
        rep, frames = selftest.run(c, str(tmp_path / "st"))
    txt = rep.text()
    assert "ОШИБКА" not in txt and "СБОЙ" not in txt
    assert {"mouth0", "mouth1", "face1", "cam_fov"} <= set(frames)
    assert any(r[0].startswith("альфа-канал") and "alpha_min" in r[2] for r in rep.rows)


def test_selftest_without_chars(server, tmp_path):
    from tools.bridge import selftest
    server.state.chars.clear()
    with AniClient(port=server.port) as c:
        rep, frames = selftest.run(c, str(tmp_path / "st"))
    assert "загрузите Main" in rep.text() and not frames


def test_frame_diff_and_alpha(tmp_path):
    from PIL import Image
    from tools.bridge import selftest
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(a)
    Image.new("RGBA", (4, 4), (255, 255, 255, 255)).save(b)
    assert selftest.frame_diff(str(a), str(a)) == 0
    assert selftest.frame_diff(str(a), str(b)) > 0
    st = selftest.alpha_stats(str(a))
    assert st["transparent_pct"] == 100.0
    Image.new("RGB", (4, 4)).save(tmp_path / "c.png")
    assert "нет альфа" in selftest.alpha_stats(str(tmp_path / "c.png"))["alpha"]


def test_diag_capture_on_mock(server, tmp_path):
    from tools.bridge import diag_capture
    root = tmp_path / "game"
    root.mkdir()
    txt = diag_capture.run(AniClient(port=server.port).connect(), str(tmp_path / "d"), str(root), wait=0, scan_seconds=5)
    assert "studio:cameraCtrl" in txt and "Способы съёмки" in txt
    assert (tmp_path / "d" / "cameraCtrl.md").exists()


def test_scan_new_images_finds_fresh_and_skips_mods(tmp_path):
    import os
    import time
    from tools.bridge import diag_capture
    (tmp_path / "Mods").mkdir()
    (tmp_path / "Mods" / "old.png").write_bytes(b"x")
    (tmp_path / "cap").mkdir()
    new = tmp_path / "cap" / "new.png"
    new.write_bytes(b"x")
    found, cut = diag_capture.scan_new_images([str(tmp_path)], time.time() - 5, 5)
    assert str(new) in found and not any("Mods" in f for f in found) and not cut


def test_diag_screencap_on_mock(server, tmp_path):
    from tools.bridge import diag_screencap
    with AniClient(port=server.port) as c:
        text, members = diag_screencap.run(c, str(tmp_path / "ds"))
    assert "Screencap.ScreenshotManager" in text and "TakeScreenshot" in text
    assert "CaptureAlphaMode" in text and "Проба прозрачности" in text
    assert "alpha_min" in text or "ошибка" in text
    assert "ScreenshotManager" in members


def test_render_frame_new_args(server, tmp_path):
    p = tmp_path / "x.png"
    with AniClient(port=server.port) as c:
        c.render_frame(str(p), 32, 32, alpha=True, alpha_mode="composite", downscale=2, engine="screencap")
        with pytest.raises(BridgeError):
            c.render_frame(str(p), engine="nope")
        with pytest.raises(BridgeError):
            c.render_frame(str(p), downscale=9)
    assert p.exists()


def test_render_sequence_validation():
    ok = {"out_dir": "x", "fps": 30, "count": 2, "plan": [[{"cmd": "set_mouth_open", "char": 0, "value": 0.5}], []]}
    assert protocol.validate("render_sequence", ok) == []
    bad_cases = [
        {**ok, "plan": [[], [], []]},                                              # длиннее count
        {**ok, "plan": [[{"cmd": "render_frame", "path": "a"}], []]},              # съёмка внутри плана
        {**ok, "plan": [[{"cmd": "set_mouth_open", "char": 0, "value": 7}], []]},  # неверное значение
        {**ok, "plan": [["не объект"], []]},
        {**ok, "fps": 0},
    ]
    for bad in bad_cases:
        assert protocol.validate("render_sequence", bad), bad


def test_render_sequence_on_mock(server, tmp_path):
    plan = [[{"cmd": "set_mouth_open", "char": 0, "value": v}] for v in (0.0, 0.5, 1.0)]
    with AniClient(port=server.port, log_path=str(tmp_path / "log.jsonl")) as c:
        r = c.render_sequence(str(tmp_path / "seq"), 30, 3, plan=plan, width=16, height=16, pad=3)
        assert r["done"] == 3 and not r["running"]
        assert server.state.chars[0]["mouth_open"] == 1.0
    assert sorted(p.name for p in (tmp_path / "seq").glob("*.png")) == ["000.png", "001.png", "002.png"]
    assert "<3 кадров>" in (tmp_path / "log.jsonl").read_text(encoding="utf-8")


def test_catalog_anims_on_mock(server, tmp_path):
    from tools.bridge import catalog_anims
    with AniClient(port=server.port) as c:
        text, items = catalog_anims.run(c, str(tmp_path / "an"))
    assert len(items) > 50 and "待機" in text and (tmp_path / "an" / "anims.json").exists()


def test_error_without_id_is_reported_as_error(tmp_path):
    """Плагин может ответить ошибкой без id (таймаут): клиент должен показать текст ошибки, а не «id не совпал»."""
    import json
    import socketserver
    import threading

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            self.rfile.readline()
            self.wfile.write((json.dumps({"id": None, "ok": False, "error": "таймаут: Studio не ответила вовремя"}) + "\n").encode())

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with AniClient(port=srv.server_address[1]) as c:
            with pytest.raises(BridgeError, match="таймаут"):
                c.ping()
    finally:
        srv.shutdown()
        srv.server_close()


def test_render_sequence_progress_callback(server, tmp_path):
    seen = []
    with AniClient(port=server.port) as c:
        c.render_sequence(str(tmp_path / "s"), 30, 2, width=16, height=16, on_progress=seen.append, poll=0.01)
        assert c.anim_info(0)["state"]["length"] == 2.0
    assert seen and seen[-1]["done"] == 2


def test_pose_commands_validation_and_mock(server):
    assert protocol.validate("pose_snapshot", {"char": 0}) == []
    assert protocol.validate("pose_blend", {"char": 0, "frames": 6}) == []
    assert protocol.validate("pose_blend", {"char": 0, "frames": 0})
    with AniClient(port=server.port) as c:
        assert c.pose_snapshot(0) is True and c.pose_blend(0, 5) is True


def test_connect_to_closed_port_gives_friendly_error():
    import socket
    from tools.bridge.client import StudioNotRunning
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                              # порт свободен: никто не слушает
    with pytest.raises(StudioNotRunning) as ei:
        AniClient(port=port, timeout=2).connect()
    msg = str(ei.value)
    assert "Start-MO.bat" in msg and "AniBridge" in msg and str(port) in msg
    assert isinstance(ei.value, BridgeError)               # существующие обработчики BridgeError продолжают работать


def test_excepthook_prints_only_the_message_for_studio_not_running(capsys):
    import sys
    from tools.bridge.client import StudioNotRunning
    try:
        raise StudioNotRunning("Studio не отвечает: проверьте")
    except StudioNotRunning:
        sys.excepthook(*sys.exc_info())
    err = capsys.readouterr().err
    assert "Studio не отвечает" in err and "Traceback" not in err
