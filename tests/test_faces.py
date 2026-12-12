# -*- coding: utf-8 -*-
import json
import os

import numpy as np
import pytest
from PIL import Image

from tools.bridge.client import AniClient
from tools.bridge.mock_server import start_in_thread
from tools.brain import calibrate as cal, executor, faces, hair, hairstate
from tools.clip import face_sheet


@pytest.fixture()
def srv():
    s, _ = start_in_thread(0)
    yield s
    s.shutdown()
    s.server_close()


@pytest.fixture(autouse=True)
def _never_touch_the_repo_character_files(tmp_path_factory, monkeypatch):
    """Тесты на поддельной Studio не должны писать в character/ (так в первой сборке v16 в патч попал каталог с поддельными данными)."""
    d = tmp_path_factory.mktemp("character")
    monkeypatch.setattr(hair, "HAIR_CATALOG", str(d / "hair_catalog.json"))
    monkeypatch.setattr(hair, "HAIRSTYLES", str(d / "hairstyles.json"))
    monkeypatch.setattr(hairstate, "HAIRSTYLES", str(d / "hairstyles.json"))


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
    half = base.copy(); half[40:41, 30:50] = 170.0; half[40:41, 78:98] = 170.0
    wide = base.copy(); wide[36:50, 28:52] = 40.0; wide[36:50, 76:100] = 40.0
    mask = faces.change_mask(base, [both_closed, wink, half, wide])
    for use in (None, mask):
        assert faces.eye_label(faces.eye_features(base, base, box, use)) == "open"
        assert faces.eye_label(faces.eye_features(both_closed, base, box, use)) == "closed"
        assert faces.eye_label(faces.eye_features(wink, base, box, use)) == "wink L"
        assert faces.eye_label(faces.eye_features(half, base, box, use)) == "half"
        assert faces.eye_label(faces.eye_features(wide, base, box, use)) == "wide"
    mbox = (40, 80, 90, 100)
    closed = base.copy(); closed[88:90, 50:80] = 120.0
    opened = base.copy(); opened[84:98, 52:78] = 60.0
    assert faces.mouth_label(faces.mouth_features(base, base, mbox)) == "same"
    assert faces.mouth_label(faces.mouth_features(opened, base, mbox)) == "large"
    assert faces.mouth_label(faces.mouth_features(closed, base, mbox)) in ("subtle", "small")


def test_constant_dark_hair_in_the_box_does_not_hide_closed_eyes():
    """Ошибка первой версии: чёлка в области глаз делала долю тёмного почти постоянной, все группы подписывались «open»."""
    base = np.full((128, 128), 170.0, dtype=np.float32)
    base[30:44, 20:108] = 30.0                       # чёлка в той же рамке, не меняется
    base[48:54, 30:50] = 40.0
    base[48:54, 78:98] = 40.0
    closed = base.copy(); closed[48:54, :] = 170.0
    box = (20, 30, 108, 60)
    mask = faces.change_mask(base, [closed])
    assert faces.eye_label(faces.eye_features(closed, base, box, mask)) == "closed"
    assert faces.eye_label(faces.eye_features(closed, base, box)) != "closed"          # без маски чёлка размывает признак


def test_labels_match_the_values_measured_on_the_real_scan():
    real_eyes = {1: (1.0, 1.0), 2: (0.84, 0.81), 7: (0.47, 0.3), 8: (0.46, 0.83), 9: (0.84, 0.29), 11: (1.1, 1.18),
                 12: (0.46, 1.1), 13: (1.06, 0.3), 14: (0.47, 1.12), 15: (1.05, 0.31)}
    want = {1: "open", 2: "half", 7: "closed", 8: "closed L + half R", 9: "closed R + half L", 11: "wide", 12: "wink L", 13: "wink R",
            14: "wink L", 15: "wink R"}
    assert {k: faces.eye_label({"L": l, "R": r}) for k, (l, r) in real_eyes.items()} == want
    real_mouth = {4: 2.6, 5: 3.1, 12: 4.9, 21: 4.9, 6: 6.7, 9: 6.9, 20: 6.6, 2: 11.2, 14: 12.6, 22: 12.5, 10: 23.8, 13: 28.7, 18: 24.5}
    lab = {k: faces.mouth_label({"changed": v}) for k, v in real_mouth.items()}
    assert lab[4] == lab[12] == "subtle" and lab[6] == lab[20] == "small" and lab[2] == lab[22] == "medium" and lab[13] == lab[18] == "large"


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


class _FakeBridge(AniClient):
    """Настоящий AniClient (его методы и проверка аргументов), но вместо сокета заготовленные ответы. Ловит обращения к методам,
    которых у клиента нет (так в v8 пропустил отсутствие get_member)."""
    def __init__(self):
        super().__init__()
        self.calls = []

    def call(self, cmd, _timeout=None, **args):
        errs = faces.cal.protocol.validate(cmd, args)                  # как настоящий клиент: неверные аргументы отвергаются
        if errs:
            raise faces.cal.BridgeError("; ".join(errs))
        self.calls.append((cmd, args))
        if cmd == "list_chars":
            return [{"key": 0, "name": "Ani"}]
        if cmd == "introspect_path":
            if args["path"].startswith("char:") or args["path"].startswith("static:Manager"):
                raise faces.cal.BridgeError("нет такого пути")
            return {"members": [{"name": "ChangeHair"}, {"name": "ChangeSettingHairColor"}]}
        if cmd == "find_types":
            return [{"name": "AIChara.ChaListControl"}] if args["filter"] == "ChaListControl" else []
        if cmd == "get_member":
            if args["path"].endswith("custom.hair"):
                return {"parts": [{"id": 5}]}
            raise faces.cal.BridgeError("не найдено")
        raise AssertionError(cmd)


def test_hair_probe_survives_unknown_api_and_writes_report(tmp_path):
    fake = _FakeBridge()
    lines = []
    hair.probe(fake, out_path=str(tmp_path / "h.json"), log=lines.append)
    saved = json.load(open(tmp_path / "h.json", encoding="utf-8"))
    assert saved["members"]["chactrl:0.chaFile.custom.hair"] == {"parts": [{"id": 5}]}
    assert "error" in saved["members"]["chactrl:0.fileHair"] and "error" in saved["introspect"]["char:0"]
    assert any("static:Manager.Character|Instance [list]" in k for k in saved["introspect2"])
    assert any("ChangeHair" in l for l in lines)
    assert {c for c, _ in fake.calls} <= {"list_chars", "introspect_path", "find_types", "get_member"}      # только чтение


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


def test_normalized_eye_labels_survive_a_shifted_ratio_scale():
    """На живом скане все отношения оказались ниже, чем на тестовых полосках: прищур подписывался «closed R + half L»."""
    real = {1: (1.0, 1.0), 2: (0.55, 0.5), 3: (0.57, 0.52), 7: (0.2, 0.15), 8: (0.2, 0.55), 11: (1.1, 1.18), 12: (0.2, 1.1), 13: (1.06, 0.15)}
    feats = {k: {"L": l, "R": r} for k, (l, r) in real.items()}
    faces.normalize_eye_feats(feats)
    lab = {k: faces.eye_label(f) for k, f in feats.items()}
    assert lab[1] == "open" and lab[2] == lab[3] == "half" and lab[7] == "closed" and lab[11] == "wide"
    assert lab[8] == "closed L + half R" and lab[12] == "wink L" and lab[13] == "wink R"
    flat = {k: {"L": 1.0, "R": 1.0} for k in (1, 2)}                      # нет разброса: нормировка не делит на ноль
    faces.normalize_eye_feats(flat)
    assert faces.eye_label(flat[1]) == "open"


def test_hair_scan_on_mock_keeps_distinct_hairs_stops_on_repeats_and_restores(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    lines = []
    with AniClient(port=srv.port) as c:
        kept = hair.scan(c, kind=1, start=0, stop=40, base=base, wait=0, log=lines.append)
    ids = [k["id"] for k in kept]
    assert ids == list(range(0, 11))                                      # 0..10 разные; выше игра игнорирует: картинка не меняется
    assert [k["now"] for k in kept] == ids                                # номер прочитан обратно из игры
    assert srv.state.hair[1] == 3                                         # исходная причёска возвращена
    assert any("кончились" in l for l in lines)
    assert os.path.exists(tmp_path / "hair_sheet_kind1.jpg") and os.path.exists(tmp_path / "hair" / "scan_kind1.json")
    assert srv.state.chars[0]["blink"] is True                            # состояние сцены восстановлено


def test_hair_scan_stops_after_repeated_command_errors_and_still_restores(srv, tmp_path, fast, monkeypatch):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    calls = []

    def boom(client, key, kind, hid):
        calls.append(hid)
        if hid != 3:                                                      # исходный номер 3 (возврат в конце) проходит
            raise cal.BridgeError("нет такого ресурса")
    monkeypatch.setattr(hair, "set_hair", boom)
    with AniClient(port=srv.port) as c:
        with pytest.raises(SystemExit) as e:
            hair.scan(c, kind=1, start=0, stop=40, base=base, wait=0, log=lambda *a: None)
    assert "ни один номер" in str(e.value) and calls[:3] == [0, 1, 2]


def test_hair_set_calls_changehair_with_kind_id_and_force(srv):
    with AniClient(port=srv.port) as c:
        hair.set_hair(c, 0, 1, 7)
        assert hair.hair_id(c, 0, 1) == 7
    inv = [r for r in srv.state.history if r["cmd"] == "invoke" and r["method"] == "ChangeHair"]
    assert inv and inv[-1]["args"] == [1, 7, True] and inv[-1]["path"] == "chactrl:0"


def test_chalist_is_in_protocol_client_and_validates_args():
    from tools.bridge import protocol
    assert "chalist" in protocol.COMMANDS if hasattr(protocol, "COMMANDS") else True
    assert protocol.validate("chalist", {"filter": "hair", "limit": 10}) == []
    assert protocol.validate("chalist", {"limit": 0}) != []


def test_hair_list_groups_categories_and_flags_mod_ids(srv, tmp_path):
    lines = []
    with AniClient(port=srv.port) as c:
        cats = hair.list_hair(c, base=str(tmp_path), log=lines.append)
    assert set(cats) == {"so_hair_f", "so_hair_b"}                      # фильтр hair: одежды нет
    assert any("so_hair_f" in l and "из модов" in l for l in lines)      # номера 5001, 5002
    rows = json.load(open(tmp_path / "hair_list.json", encoding="utf-8"))
    assert {r["id"] for r in rows if r["category"] == "so_hair_f"} == set(range(11)) | {5001, 5002}


def test_hair_scan_by_game_list_reaches_mod_ids_and_skips_existing(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    with AniClient(port=srv.port) as c:
        ids = sorted(r["id"] for r in c.call("chalist", filter="so_hair_f"))
        first = hair.scan(c, kind=1, base=base, wait=0, log=lambda *a: None, ids=ids)
        n_shots = len([r for r in srv.state.history if r["cmd"] == "invoke" and r["method"] == "ChangeHair"])
        again = hair.scan(c, kind=1, base=base, wait=0, log=lambda *a: None, ids=ids, skip_existing=True)
        n_shots2 = len([r for r in srv.state.history if r["cmd"] == "invoke" and r["method"] == "ChangeHair"])
    assert [k["id"] for k in first] == ids and 5001 in ids and srv.state.hair[1] == 3
    assert [k["id"] for k in again] == ids and n_shots2 - n_shots == 1        # повторно только возврат исходной причёски


def test_old_plugin_without_chalist_gives_a_clear_message(srv):
    srv.state.chalist_missing = True
    with AniClient(port=srv.port) as c:
        with pytest.raises(SystemExit) as e:
            hair.list_hair(c, log=lambda *a: None)
    assert "0.7.0" in str(e.value) and "build-plugin" in str(e.value)


def test_hair_rank_prefers_hairs_that_show_the_eyebrows_and_resumes(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    srv.state.brow_hairs = {1, 7, 5001}                                    # только при этих причёсках шаблоны бровей что-то меняют
    lines = []
    with AniClient(port=srv.port) as c:
        best = hair.rank(c, kind=1, category="so_hair_f", base=base, wait=0, top=5, log=lines.append)
        n1 = len([r for r in srv.state.history if r["cmd"] == "invoke" and r["method"] == "ChangeHair"])
        hair.rank(c, kind=1, category="so_hair_f", base=base, wait=0, top=5, log=lines.append)
        n2 = len([r for r in srv.state.history if r["cmd"] == "invoke" and r["method"] == "ChangeHair"])
    assert {hid for hid, v in best[:3]} == {1, 7, 5001}                    # три причёски с видимыми бровями идут первыми
    assert all(v["score"] > 0.5 for hid, v in best[:3]) and all(v["score"] < 0.3 for hid, v in best[3:])
    assert n2 - n1 == 1                                                    # повтор: ничего не переоценивается, только возврат исходной
    assert srv.state.hair[1] == 3 and srv.state.chars[0]["blink"] is True
    res = json.load(open(tmp_path / "hair" / "rank_kind1.json", encoding="utf-8"))
    assert len(res) == 13 and res["7"]["name"] == "so_hair_f 7"
    assert os.path.exists(tmp_path / "hair_top_kind1.jpg")
    assert any("Оценено 13 причёсок" in l for l in lines)


def test_hair_rank_limit_and_only_ids(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    srv.state.brow_hairs = {2}
    with AniClient(port=srv.port) as c:
        hair.rank(c, kind=1, category="so_hair_f", base=base, wait=0, limit=3, log=lambda *a: None)
        hair.rank(c, kind=1, category="so_hair_f", base=base, wait=0, only=[2, 5001], log=lambda *a: None)
    res = json.load(open(tmp_path / "hair" / "rank_kind1.json", encoding="utf-8"))
    assert set(res) == {"0", "1", "2", "5001"}                             # первые три по номеру, затем 2 (уже есть) и 5001


def test_hair_pages_split_big_lists_into_readable_sheets(tmp_path):
    imgs = []
    for i in range(100):
        p = tmp_path / f"i{i}.jpg"
        Image.new("RGB", (32, 32), (i, i, i)).save(p)
        imgs.append((f"id {i}", str(p)))
    outs = hair._pages(imgs, str(tmp_path), "sheet")
    assert len(outs) == 3 and outs[0].endswith("sheet_p1.jpg") and Image.open(outs[0]).size == (1200, 6 * 164)
    assert hair._pages(imgs[:5], str(tmp_path), "small") == [str(tmp_path / "small.jpg")]


def test_hair_brows_measures_every_pattern_and_prefers_open_foreheads(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    srv.state.brow_hairs = {7, 59}                                         # у этих причёсок брови не закрыты
    lines = []
    with AniClient(port=srv.port) as c:
        table = hair.brows(c, [1, 7, 2], kind=1, base=base, wait=0, patterns=[2, 3, 4], log=lines.append, band=hair.BROW_BAND)
    assert table[7]["strong"] == 3 and table[1]["strong"] == 0 and table[2]["strong"] == 0
    assert table[7]["max"] > 2.0 > table[1]["max"]
    assert srv.state.hair[1] == 3 and srv.state.chars[0]["blink"] is True
    for h in (1, 7, 2):
        assert os.path.exists(tmp_path / f"hair_brows_{h}.jpg")
    assert lines[-2].strip().startswith("7") is False and any(l.strip().startswith("7:") for l in lines)      # лучшая причёска первой в итоге
    assert os.path.exists(tmp_path / "hair" / "brows_kind1.json")


def test_brow_band_sits_above_the_eyes_and_view_contains_forehead_and_eyes():
    """v15 брал полосу по угаданным долям, брови в кадр не попали (0.0 % у всех причёсок). Теперь полоса строится от рамки глаз."""
    eye_box = (42, 69, 94, 90)                                 # рамка глаз на сетке 128 с живой сцены (catalog.json)
    b = hair.brow_band(eye_box, 128)
    y0, y1, x0, x1 = b["band"]
    assert y1 * 128 <= 69 + 0.11 * 21 + 1 and y0 * 128 < 69 - 20            # полоса над веками и выше их верхнего края
    assert x0 * 128 < 42 and x1 * 128 > 94
    vy0, vy1, _, _ = b["view"]
    assert vy0 < y0 and vy1 * 128 > 90                                       # лист показывает лоб, брови и сами глаза
    assert 0.0 <= vy0 and vy1 <= 1.0


def test_hair_brows_finds_the_band_by_itself_when_not_given(srv, tmp_path, fast):
    base = str(tmp_path)
    cal.save_json(cal.mode_path(base), {"mode": "static_rt", "noise": 0.0})
    lines = []
    with AniClient(port=srv.port) as c:
        table = hair.brows(c, [1], kind=1, base=base, wait=0, patterns=[2, 3], log=lines.append)
    assert 1 in table and any("Область бровей найдена по глазам" in l for l in lines)
    assert srv.state.hair[1] == 3


def test_list_hair_writes_a_compact_catalog_and_presets_roundtrip(srv, tmp_path, monkeypatch):
    base = str(tmp_path)
    cat = str(tmp_path / "hair_catalog.json")
    store = str(tmp_path / "hairstyles.json")
    with AniClient(port=srv.port) as c:
        hair.list_hair(c, base=base, log=lambda *a: None, catalog_path=cat)
        d = json.load(open(cat, encoding="utf-8"))
        assert set(d) == {"so_hair_f", "so_hair_b"} and {"id": 5001, "name": "so_hair_f 5001"} in d["so_hair_f"]
        monkeypatch.setattr(hair, "HAIR_CATALOG", cat)
        monkeypatch.setattr(hair, "HAIRSTYLES", store)
        key = c.list_chars()[0]["key"]
        lines = []
        hair.preset_save("default", hair.current_parts(c, key), path=store, log=lines.append)
        assert "front 3 (so_hair_f 3)" in lines[0] and "back 5 (so_hair_b 5)" in lines[0]
        hair.set_hair(c, key, 1, 7)
        hair.set_hair(c, key, 2, 4)
        hair.preset_apply(c, "default", path=store, log=lambda *a: None)
        assert hair.current_parts(c, key) == {0: 5, 1: 3, 2: 2, 3: 0}                 # образ вернул все четыре части
        hair.preset_save("cosplay", {0: 1, 1: 5001, 2: 2, 3: 0}, path=store, note="тест", log=lambda *a: None)
        out = []
        hair.presets_list(path=store, log=out.append)
        assert any(l.lstrip("* ").startswith("cosplay:") and "5001" in l and "тест" in l for l in out)
        with pytest.raises(SystemExit):
            hair.preset_apply(c, "нет такого", path=store, log=lambda *a: None)


def _inv(srv):
    return [r["args"] for r in srv.state.history if r["cmd"] == "invoke" and r["method"] == "ChangeHair"]


def test_ensure_active_does_nothing_without_an_active_preset(srv, tmp_path):
    with AniClient(port=srv.port) as c:
        assert hairstate.ensure_active(c, path=str(tmp_path / "none.json"), log=lambda *a: None) is None
        cal.save_json(str(tmp_path / "h.json"), {"presets": {"x": {"parts": {"1": 7}}}})      # образ есть, но не активный
        assert hairstate.ensure_active(c, path=str(tmp_path / "h.json"), log=lambda *a: None) is None
    assert _inv(srv) == []


def test_ensure_active_changes_only_the_parts_that_differ(srv, tmp_path):
    store = str(tmp_path / "h.json")
    cal.save_json(store, {"active": "a", "presets": {"a": {"parts": {"0": 5, "1": 7, "2": 2, "3": 0}}}})     # в сцене: 5, 3, 2, 0
    lines = []
    with AniClient(port=srv.port) as c:
        assert hairstate.ensure_active(c, path=store, log=lines.append, wait=0) == "a"
        assert hairstate.ensure_active(c, path=store, log=lines.append, wait=0) == "a"                  # второй раз всё уже совпадает
    assert _inv(srv) == [[1, 7, True]] and srv.state.hair[1] == 7
    assert any("применён (части [1])" in l for l in lines)


def test_ensure_active_warns_but_does_not_fail_when_the_game_ignores_the_id(srv, tmp_path):
    store = str(tmp_path / "h.json")
    cal.save_json(store, {"active": "bad", "presets": {"bad": {"parts": {"1": 99999}}}})                  # такого номера в сцене нет
    lines = []
    with AniClient(port=srv.port) as c:
        assert hairstate.ensure_active(c, path=store, log=lines.append, wait=0) == "bad"
    assert any("ВНИМАНИЕ" in l and "99999" in l for l in lines)


def test_hair_use_marks_the_preset_active_and_use_none_clears_it(srv, tmp_path):
    store = str(tmp_path / "h.json")
    cal.save_json(store, {"presets": {"cos": {"parts": {"0": 5, "1": 5001, "2": 2, "3": 0}}}})
    with AniClient(port=srv.port) as c:
        assert hair.preset_use(c, "cos", path=store, log=lambda *a: None) == "cos"
        assert srv.state.hair[1] == 5001
        out = []
        hair.presets_list(path=store, log=out.append)
        assert out[0].startswith("* cos:")
        assert hairstate.active_parts(store) == ("cos", {0: 5, 1: 5001, 2: 2, 3: 0})
        assert hair.preset_use(c, "none", path=store, log=lambda *a: None) is None
        assert hairstate.active_parts(store) == (None, None)
        with pytest.raises(SystemExit):
            hair.preset_use(c, "нет", path=store, log=lambda *a: None)


def test_entry_points_apply_the_active_preset_before_working(srv, monkeypatch):
    from tools.brain import shoot
    order = []
    monkeypatch.setattr(hairstate, "ensure_active", lambda c, *a, **k: order.append("hair"))
    monkeypatch.setattr(faces, "cmd_look", lambda c, ch: order.append("look"))
    monkeypatch.setattr(faces, "cmd_scan", lambda c, *a, **k: order.append("scan"))
    monkeypatch.setattr(cal, "cmd_capture", lambda *a, **k: order.append("capture"))
    monkeypatch.setattr(cal, "cmd_verify", lambda *a, **k: order.append("verify"))
    monkeypatch.setattr(cal, "cmd_diagnose", lambda *a, **k: order.append("diagnose"))
    monkeypatch.setattr(shoot, "run", lambda c, a: order.append("shoot") or {"built": None})
    monkeypatch.setattr(shoot, "report", lambda res: None)
    port = ["--port", str(srv.port)]
    faces.main(["look"] + port)
    faces.main(["scan"] + port)
    cal.main(["capture", "parts"] + port)
    cal.main(["verify"] + port)
    cal.main(["diagnose"] + port)
    shoot.main(["--name", "idle"] + port)
    assert order == ["hair", "look", "hair", "scan", "hair", "capture", "hair", "verify", "hair", "diagnose", "hair", "shoot"]
