# -*- coding: utf-8 -*-
"""Поддельная Studio: тот же протокол, что у плагина AniBridge, но без игры.
Нужна, чтобы отлаживать «мозг» (Director/Executor) и тесты без запуска Studio.

    python -m tools.bridge.mock_server            # слушает 127.0.0.1:37201
"""
import json
import socketserver
import threading

from tools.bridge import protocol


class _State:
    def __init__(self):
        self.chars = {0: {"name": "MockAni", "expression": {"eyebrow": 0, "eyes": 0, "mouth": 0},
                          "mouth_open": 0.0, "blink": True, "look": {},
                          "anim": None}}
        self.camera = {"target": [0, 10, 0], "angle": [15, 180, 0], "distance": 25.0, "fov": 23.0}
        self.members = {}
        self.hair = {0: 5, 1: 3, 2: 2, 3: 0}      # номера частей причёски (как parts[kind].id)
        self.brow_hairs = set()                    # номера чёлки, при которых шаблоны бровей видны (остальные скрывают брови)
        self.hair_ids = set(range(0, 11)) | {5001, 5002}      # допустимые номера чёлки (5001, 5002 «из мода»); остальные игнорируются (худший случай)
        self.frames = 0
        self.limits = {"eyebrow": 8, "eyes": 16, "mouth": 20}
        self.face_ok = None           # None: лицо реагирует всегда; иначе набор режимов вида 'idle_rt', 'initial_step' (как в настоящей игре: не во всех режимах)
        self.sway = False             # True: в ожидании в реальном времени кадры различаются (голова качается)
        self.subtle_eyes = False      # True: шаблоны глаз почти не меняют картинку (мелкие детали век): ловушка для остановки по повторам
        self.clamp = False            # True: как у настоящей игры, любые номера принимаются, а лицо повторяет последний шаблон
        self.seq = {"running": False, "done": 0, "total": 0, "error": None, "out_dir": None, "seconds": 0.0}
        self.history = []
        self.lock = threading.RLock()


def _anim_catalog():
    """Похоже на каталог игры: группа 0, категория 0: блоки по 12 для шести характеров; категории 1, 2, 5 частично."""
    out = []
    kinds = ["初期ポーズ", "待機", "肯定", "否定", "放置", "考える", "驚く00", "驚く01", "バイバイ", "無反応", "恥ずかしい", "登場"]
    for k, p in enumerate(["無感情", "おおらか", "自信家", "わがまま", "ものぐさ", "ポジティブ"]):
        for j, kind in enumerate(kinds):
            out.append({"group": 0, "category": 0, "no": 12 * k + j, "name": kind if j == 0 else f"{p}：{kind}"})
    out += [{"group": 0, "category": 1, "no": i, "name": f"立ち{i + 1}"} for i in range(14)]
    out += [{"group": 0, "category": 2, "no": 16, "name": "拍手"}, {"group": 0, "category": 2, "no": 17, "name": "話しを聞く1"}]
    out += [{"group": 0, "category": 5, "no": 0, "name": "周りを見る1"}, {"group": 0, "category": 5, "no": 6, "name": "片手上げて挨拶"},
            {"group": 0, "category": 5, "no": 11, "name": "запрещённая (тест)"}, {"group": 1, "category": 100, "no": 4, "name": "запрещённая группа (тест)"}]
    return out


def _render_rect(st, w, h, width_units, kind="rt"):
    """Модель кадра: «персонаж» это прямоугольник x in [-w/2, w/2], y in [2, 14.5] (низ обрезается кадром, как у настоящего); камера смотрит на target, изображение по x зеркальное
    (как при повороте камеры на 180 градусов). Нужен, чтобы проверять autoframe без игры."""
    import math
    from PIL import Image, ImageDraw
    cam = st.camera
    tx, ty = cam["target"][0], cam["target"][1]
    scale = h / (2 * cam["distance"] * math.tan(math.radians(cam["fov"]) / 2))
    def px(x, y):
        return (w / 2 - (x - tx) * scale, h / 2 - (y - ty) * scale)
    x0, y0 = px(width_units / 2, 14.5)
    x1, y1 = px(-width_units / 2, 2.0)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([x0, y0, x1, y1], fill=(200, 120, 120, 255))
    e = dict(st.chars[0]["expression"]) if 0 in st.chars else {"eyes": 0, "mouth": 0}
    if st.clamp:
        e = {k: min(v, st.limits[k] - 1) for k, v in e.items()}
    if st.face_ok is not None and 0 in st.chars:
        pose = "initial" if st.chars[0]["anim"] == [0, 0, 0] else "idle"
        if f"{pose}_{kind}" not in st.face_ok:
            e = {"eyebrow": 0, "eyes": 0, "mouth": 0}
    pose_now = "initial" if (0 in st.chars and st.chars[0]["anim"] == [0, 0, 0]) else "idle"
    jitter = 14 * (st.frames % 3) if (st.sway and kind == "rt" and pose_now == "idle") else 0
    g = 20 + 9 * e["eyes"] + jitter                                          # «лицо»: яркость головы зависит от глаз, нижней части («рот») от рта; брови не видны (чёлка)
    gm = 20 + 11 * e["mouth"]
    hy = y0 + 0.35 * (y1 - y0)
    d.rectangle([x0, y0, x1, hy], fill=(g, g, g, 255))      # «голова»: верхняя часть силуэта, габариты не меняются
    if st.hair[1] != 3:                                        # «чёлка»: полоса у верха головы, яркость зависит от номера причёски
        hg = {5001: 230, 5002: 250}.get(st.hair[1], 30 + 14 * st.hair[1])
        d.rectangle([x0, y0, x1, y0 + 0.12 * (hy - y0)], fill=(hg, hg, hg, 255))
    if e.get("eyebrow") and st.hair[1] in st.brow_hairs:               # брови видны только при «открытой» чёлке (в верхней трети снимка)
        bg = 20 + 15 * e["eyebrow"]
        d.rectangle([x0 + 0.1 * (x1 - x0), y0 + 0.03 * (hy - y0), x0 + 0.9 * (x1 - x0), y0 + 0.10 * (hy - y0)], fill=(bg, bg, bg, 255))
    d.rectangle([x0 + 0.3 * (x1 - x0), y0 + 0.25 * (hy - y0), x0 + 0.7 * (x1 - x0), y0 + 0.5 * (hy - y0)], fill=(gm, gm, gm, 255))
    return im


def _char(st, req):
    c = st.chars.get(req["char"])
    if c is None:
        raise KeyError(f"нет персонажа {req['char']}")
    return c


def handle(st, req):
    cmd = req.get("cmd")
    args = {k: v for k, v in req.items() if k not in ("id", "cmd")}
    errs = protocol.validate(cmd, args)
    if errs:
        raise ValueError("; ".join(errs))
    with st.lock:
        st.history.append(req)
        if cmd == "ping":
            return {"plugin": "MockStudio", "version": "mock", "protocol": protocol.VERSION}
        if cmd == "introspect":
            return {"target": req["target"], "note": "mock",
                    "members": [{"kind": "method", "name": "Change" + req.get("filter", "X") + "Ptn", "sig": "void (int, bool)"},
                                {"kind": "field", "name": "mouthPtn", "sig": "Int32"}]}
        if cmd == "list_anims":
            items = _anim_catalog()
            return [i for i in items if req.get("group", i["group"]) == i["group"] and req.get("category", i["category"]) == i["category"]]
        if cmd == "render_sequence":
            import os
            from PIL import Image
            n, pad, start = req["count"], req.get("pad", 5), req.get("start_index", 0)
            w, h = req.get("width", 64), req.get("height", 64)
            plan = req.get("plan") or []
            os.makedirs(req["out_dir"], exist_ok=True)
            for i in range(n):
                for op in (plan[i] if i < len(plan) else []):
                    handle(st, {k: v for k, v in op.items()})
                import math as _m
                wu = 2.5 + 2.5 * _m.sin(_m.pi * i / max(1, n - 1))            # «руки» расходятся и сходятся
                _render_rect(st, w, h, wu, "step").save(os.path.join(req["out_dir"], f"{start + i:0{pad}d}.png"))
                st.frames += 1
            st.seq = {"running": False, "done": n, "total": n, "error": None, "out_dir": req["out_dir"], "seconds": 0.0}
            return {"started": True, "count": n}
        if cmd in ("pose_snapshot", "pose_blend"):
            _char(st, req)
            return True
        if cmd == "sequence_status":
            return st.seq
        if cmd == "sequence_cancel":
            return True
        if cmd == "anim_info":
            _char(st, req)
            return {"state": {"length": 2.0, "normalizedTime": 0.25, "loop": True}, "in_transition": False, "speed": 1.0}
        if cmd == "find_types":
            return [{"name": "Screencap.ScreenshotManager", "assembly": "Mock"}]
        if cmd == "introspect_path":
            return {"type": "Mock.Type", "members": [
                {"kind": "field", "name": "savePath", "sig": "String", "declaring": "Mock"},
                {"kind": "field", "name": "CaptureAlphaMode", "sig": "ConfigEntry`1", "declaring": "Mock"},
                {"kind": "method", "name": "TakeScreenshot", "sig": "Void ()", "declaring": "Mock"}]}
        if cmd == "chalist" and getattr(st, "chalist_missing", False):
            raise ValueError("команда chalist не реализована в плагине (в протоколе status=planned); используйте invoke/set_member")
        if cmd == "chalist":
            flt = (req.get("filter") or "").lower()
            cats = {"so_hair_f": sorted(st.hair_ids), "so_hair_b": list(range(0, 31)), "so_top": [0, 1]}
            return [{"category": c, "category_no": 100 + i, "id": hid, "name": f"{c} {hid}", "info": {"Id": hid}}
                    for i, (c, ids) in enumerate(cats.items()) if flt in c for hid in ids][:req.get("limit", 3000)]
        if cmd == "list_chars":
            return [{"key": k, "name": c["name"]} for k, c in st.chars.items()]
        if cmd == "get_member":
            import re as _re
            hm = _re.match(r"^chactrl:\d+\.chaFile\.custom\.hair\.parts\[(\d)\]\.id$", req["path"])
            if hm:
                return st.hair[int(hm.group(1))]
            return st.members.get(req["path"])
        if cmd == "set_member":
            st.members[req["path"]] = req["value"]
            return True
        if cmd == "invoke":
            if req.get("method") == "ChangeHair" and len(req.get("args") or []) == 3:
                kind, hid, _force = req["args"]
                if hid in st.hair_ids:
                    st.hair[kind] = hid
                return None
            return 16 if req.get("method") == "GetEyesPtnNum" else None
        if cmd == "set_expression":
            c = _char(st, req)
            for k, n in st.limits.items():
                if k in req and req[k] >= n and not st.clamp:
                    raise ValueError(f"шаблон {k} {req[k]} вне диапазона 0..{n - 1}")
            for k in ("eyebrow", "eyes", "mouth"):
                if k in req:
                    c["expression"][k] = req[k]
            return c["expression"]
        if cmd == "set_mouth_open":
            _char(st, req)["mouth_open"] = req["value"]
            return req["value"]
        if cmd == "set_blink":
            _char(st, req)["blink"] = req["enabled"]
            return req["enabled"]
        if cmd == "set_look":
            _char(st, req)["look"] = {k: req[k] for k in ("eyes", "neck") if k in req}
            return True
        if cmd == "get_state":
            c = _char(st, req)
            return {"eyebrow_ptn": c["expression"]["eyebrow"], "eyes_ptn": c["expression"]["eyes"],
                    "mouth_ptn": c["expression"]["mouth"], "mouth_open_max": c["mouth_open"],
                    "eyes_blink": c["blink"], "look_eyes_ptn": c["look"].get("eyes", 0),
                    "look_neck_ptn": c["look"].get("neck", 0),
                    "camera": {"target": st.camera.get("target", [0, 1, 0]), "angle": st.camera.get("angle", [0, 0, 0]),
                               "distance": st.camera.get("distance", 3.0), "fov": st.camera.get("fov", 23.0)}}
        if cmd == "set_anim":
            _char(st, req)["anim"] = [req["group"], req["category"], req["no"]]
            return True
        if cmd == "set_camera":
            st.camera.update({k: req[k] for k in ("target", "angle", "distance", "fov") if k in req})
            return st.camera
        if cmd == "load_scene":
            return {"loaded": req["path"]}
        if cmd == "render_frame":
            from PIL import Image
            import os
            w, h = req.get("width", 64), req.get("height", 64)
            os.makedirs(os.path.dirname(os.path.abspath(req["path"])), exist_ok=True)
            _render_rect(st, w, h, 3.0).save(req["path"])
            st.frames += 1
            return {"path": req["path"], "width": w, "height": h}
    raise ValueError(f"mock: не реализовано {cmd}")


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        for raw in self.rfile:
            raw = raw.strip()
            if not raw:
                continue
            rid = None
            try:
                req = json.loads(raw.decode("utf-8"))
                rid = req.get("id")
                resp = {"id": rid, "ok": True, "result": handle(self.server.state, req)}
            except Exception as e:  # ошибка команды не должна ронять сервер
                resp = {"id": rid, "ok": False, "error": str(e)}
            self.wfile.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()


class MockServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port=protocol.PORT):
        super().__init__(("127.0.0.1", port), _Handler)
        self.state = _State()

    @property
    def port(self):
        return self.server_address[1]


def start_in_thread(port=0):
    """port=0: свободный порт. Возвращает (server, thread); остановка: server.shutdown(); server.server_close()."""
    srv = MockServer(port)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, th


if __name__ == "__main__":
    s = MockServer()
    print(f"MockStudio слушает 127.0.0.1:{s.port} (Ctrl+C: стоп)")
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass
