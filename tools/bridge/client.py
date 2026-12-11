# -*- coding: utf-8 -*-
"""Клиент AniBridge: отправляет команды в плагин (или в mock_server) и ведёт журнал сессии.

    with AniClient(log_path="renders/sessions/s1.jsonl") as ani:
        print(ani.ping())
        ani.set_mouth_open(0, 0.5)

Журнал (JSONL): каждая команда, ответ и время. Это сырьё для обучения и разбора ошибок.
"""
import json
import os
import socket
import sys
import time

from tools.bridge import protocol


class BridgeError(RuntimeError):
    pass


class StudioNotRunning(BridgeError):
    """Плагин AniBridge не отвечает: Studio не запущена, не загрузилась или плагин выключен."""


HELP_NOT_RUNNING = (
    "Studio не отвечает на {host}:{port}. Проверьте по порядку:\n"
    "  1. Studio запущена через Start-MO.bat (в Mod Organizer, StudioNEOV2 -> Run), а не напрямую, и уже полностью загрузилась.\n"
    "  2. В ней загружена сцена с Main.\n"
    "  3. В Mod Organizer включён мод [plugs]AniBridge (F5, галочка слева).\n"
    "  4. В логе BepInEx есть строка про AniBridge и 127.0.0.1:{port}.\n"
    "Быстрая проверка: python -c \"from tools.bridge.client import AniClient; print(AniClient().connect().ping())\"\n"
    "(исходная ошибка: {err})"
)


def _friendly_hook(prev):
    def hook(tp, val, tb):
        if issubclass(tp, StudioNotRunning):                 # в консоли только понятный текст, без трассировки
            print("\n" + str(val), file=sys.stderr)
            return
        prev(tp, val, tb)
    return hook


sys.excepthook = _friendly_hook(sys.excepthook)


class AniClient:
    def __init__(self, host="127.0.0.1", port=protocol.PORT, timeout=10.0, log_path=None, validate=True):
        self.host, self.port, self.timeout = host, port, timeout
        self.log_path, self.validate = log_path, validate
        self._sock = None
        self._file = None
        self._id = 0

    def connect(self):
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:                                 # отказ в соединении, таймаут и т. п.
            raise StudioNotRunning(HELP_NOT_RUNNING.format(host=self.host, port=self.port, err=e)) from None
        self._file = self._sock.makefile("rwb")
        return self

    def close(self):
        for o in (self._file, self._sock):
            try:
                if o:
                    o.close()
            except OSError:
                pass
        self._file = self._sock = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    def _log(self, rec):
        if not self.log_path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.log_path)), exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def call(self, cmd, _timeout=None, **args):
        if self._file is None:
            raise BridgeError("нет соединения: вызовите connect() или используйте with")
        if self.validate:
            errs = protocol.validate(cmd, args)
            if errs:
                raise BridgeError("; ".join(errs))
        self._id += 1
        req = {"id": self._id, "cmd": cmd}
        req.update(args)
        t0 = time.time()
        if _timeout is not None:
            self._sock.settimeout(_timeout)
        try:
            self._file.write((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            self._file.flush()
            line = self._file.readline()
        finally:
            if _timeout is not None:
                self._sock.settimeout(self.timeout)
        if not line:
            raise BridgeError("соединение закрыто плагином")
        resp = json.loads(line.decode("utf-8"))
        logged = dict(req)
        if isinstance(logged.get("plan"), list):       # план может быть большим: в журнал только размер
            logged["plan"] = f"<{len(logged['plan'])} кадров>"
        self._log({"t": t0, "dt": round(time.time() - t0, 4), "req": logged, "resp": resp})
        if not resp.get("ok"):                      # текст ошибки важнее проверки id (плагин может ответить без id)
            raise BridgeError(resp.get("error", "ошибка без текста"))
        if resp.get("id") != self._id:
            raise BridgeError(f"id ответа {resp.get('id')} не совпал с запросом {self._id}")
        return resp.get("result")

    # удобные обёртки
    def ping(self):
        return self.call("ping")

    def introspect(self, target, filter=None, limit=None):
        a = {"target": target}
        if filter:
            a["filter"] = filter
        if limit:
            a["limit"] = limit
        return self.call("introspect", **a)

    def introspect_path(self, path, filter=None, limit=None):
        a = {"path": path}
        if filter:
            a["filter"] = filter
        if limit:
            a["limit"] = limit
        return self.call("introspect_path", **a)

    def chalist(self, filter="hair", limit=None):
        a = {"filter": filter}
        if limit:
            a["limit"] = limit
        return self.call("chalist", **a)

    def find_types(self, filter, limit=None):
        a = {"filter": filter}
        if limit:
            a["limit"] = limit
        return self.call("find_types", **a)

    def list_chars(self):
        return self.call("list_chars")

    def set_mouth_open(self, char, value):
        return self.call("set_mouth_open", char=char, value=float(value))

    def set_expression(self, char, eyebrow=None, eyes=None, mouth=None):
        a = {"char": char}
        for k, v in (("eyebrow", eyebrow), ("eyes", eyes), ("mouth", mouth)):
            if v is not None:
                a[k] = v
        return self.call("set_expression", **a)

    def list_anims(self, group=None, category=None, limit=None):
        a = {}
        for k, v in (("group", group), ("category", category), ("limit", limit)):
            if v is not None:
                a[k] = v
        return self.call("list_anims", _timeout=60, **a)

    def render_sequence(self, out_dir, fps, count, plan=None, wait=True, poll=2.0, on_progress=None, timeout=None, **kw):
        """Серия кадров с фиксированным шагом времени. Плагин стартует сразу, прогресс опрашивается (sequence_status).
        kw: start_index, preroll, pad, width, height, downscale, alpha, alpha_mode.
        wait=False: вернуть ответ о старте. timeout: предел ожидания в секундах (по умолчанию 8 с на кадр), затем отмена."""
        a = {"out_dir": out_dir, "fps": int(fps), "count": int(count)}
        if plan is not None:
            a["plan"] = plan
        a.update({k: v for k, v in kw.items() if v is not None})
        start = self.call("render_sequence", _timeout=60, **a)
        if not wait:
            return start
        limit = timeout or (count + int(kw.get("preroll") or 0)) * 8 + 300
        t0, last = time.time(), -1
        while True:
            st = self.call("sequence_status", _timeout=60)
            if on_progress and st.get("done") != last:
                on_progress(st)
            last = st.get("done")
            if not st.get("running"):
                if st.get("error"):
                    raise BridgeError(f"серия прервана: {st['error']}")
                return st
            if time.time() - t0 > limit:
                self.call("sequence_cancel")
                raise BridgeError(f"серия не завершилась за {limit} с, отправлена отмена")
            time.sleep(poll)

    def pose_snapshot(self, char):
        return self.call("pose_snapshot", char=char)

    def pose_blend(self, char, frames):
        return self.call("pose_blend", char=char, frames=int(frames))

    def sequence_status(self):
        return self.call("sequence_status")

    def sequence_cancel(self):
        return self.call("sequence_cancel")

    def anim_info(self, char):
        return self.call("anim_info", char=char)

    def get_state(self, char):
        return self.call("get_state", char=char)

    def set_blink(self, char, enabled):
        return self.call("set_blink", char=char, enabled=bool(enabled))

    def set_look(self, char, eyes=None, neck=None):
        a = {"char": char}
        if eyes is not None:
            a["eyes"] = eyes
        if neck is not None:
            a["neck"] = neck
        return self.call("set_look", **a)

    def set_anim(self, char, group, category, no):
        return self.call("set_anim", char=char, group=group, category=category, no=no)

    def set_camera(self, target, angle, distance, fov=None):
        a = {"target": list(target), "angle": list(angle), "distance": float(distance)}
        if fov is not None:
            a["fov"] = float(fov)
        return self.call("set_camera", **a)

    def render_frame(self, path, width=None, height=None, alpha=None, alpha_mode=None, downscale=None, engine=None):
        a = {"path": path}
        if alpha is not None:
            a["alpha"] = bool(alpha)
        if alpha_mode:
            a["alpha_mode"] = alpha_mode
        if downscale:
            a["downscale"] = int(downscale)
        if engine:
            a["engine"] = engine
        if width:
            a["width"] = width
        if height:
            a["height"] = height
        return self.call("render_frame", **a)
