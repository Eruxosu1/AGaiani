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
