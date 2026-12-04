# -*- coding: utf-8 -*-
"""Самопроверка управления Ани на живой Studio (или на mock): двигает рот, мимику, камеру, снимает кадры,
проверяет, что значения приняты, кадры различаются и есть ли прозрачность. Пишет отчёт selftest.md.

    python -m tools.bridge.selftest              # из D:\\AGaiani; Studio открыта, Main в сцене
Пришлите файл renders\\selftest\\selftest.md (и при желании сами кадры рядом).
"""
import argparse
import os
import traceback

import numpy as np
from PIL import Image

from tools.bridge import protocol
from tools.bridge.client import AniClient, BridgeError


def alpha_stats(path):
    im = Image.open(path)
    info = {"size": im.size, "mode": im.mode}
    if im.mode != "RGBA":
        info["alpha"] = "нет альфа-канала (режим " + im.mode + ")"
        return info
    a = np.asarray(im)[:, :, 3]
    info.update({"alpha_min": int(a.min()), "alpha_max": int(a.max()),
                 "transparent_pct": round(float((a == 0).mean()) * 100, 1),
                 "opaque_pct": round(float((a == 255).mean()) * 100, 1)})
    return info


def frame_diff(p1, p2):
    a = np.asarray(Image.open(p1).convert("RGBA")).astype(np.int16)
    b = np.asarray(Image.open(p2).convert("RGBA")).astype(np.int16)
    if a.shape != b.shape:
        return None
    return round(float(np.abs(a - b).mean()), 4)


class Report:
    def __init__(self):
        self.rows = []

    def step(self, name, fn):
        try:
            detail = fn()
            self.rows.append((name, "OK", str(detail)))
            return detail
        except BridgeError as e:
            self.rows.append((name, "ОШИБКА", str(e)))
        except Exception as e:  # самопроверка не должна падать целиком
            self.rows.append((name, "СБОЙ", f"{e}\n{traceback.format_exc(limit=2)}"))
        return None

    def text(self):
        out = ["# Отчёт selftest", "", "| Шаг | Результат | Детали |", "|---|---|---|"]
        for n, r, d in self.rows:
            out.append(f"| {n} | {r} | {d.replace(chr(10), ' ').replace('|', '/')} |")
        return "\n".join(out) + "\n"


def run(client, out_dir, char=None):
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    rep = Report()
    frames = {}

    def shot(name):
        p = os.path.join(out_dir, name + ".png")
        r = client.render_frame(p, 540, 960, alpha=True)
        frames[name] = p
        return r

    rep.step("ping", client.ping)
    chars = rep.step("list_chars", client.list_chars) or []
    if char is None and chars:
        char = chars[0]["key"]
    if char is None:
        rep.rows.append(("персонаж", "ОШИБКА", "в сцене нет персонажей: загрузите Main"))
        return rep, frames
    st0 = rep.step("get_state (исходное)", lambda: client.get_state(char))

    # рот
    rep.step("рот закрыт 0.0", lambda: client.set_mouth_open(char, 0.0))
    rep.step("mouth_open после 0.0 (должно быть 0)", lambda: client.get_state(char).get("mouth_open"))
    rep.step("кадр mouth0 (540x960, alpha)", lambda: shot("mouth0"))
    rep.step("рот открыт 1.0", lambda: client.set_mouth_open(char, 1.0))
    rep.step("mouth_open после 1.0 (должно быть 1)", lambda: client.get_state(char).get("mouth_open"))
    rep.step("кадр mouth1", lambda: shot("mouth1"))
    if "mouth0" in frames and "mouth1" in frames:
        rep.step("разница кадров mouth0/mouth1 (>0: рот виден)", lambda: frame_diff(frames["mouth0"], frames["mouth1"]))
    rep.step("рот обратно 0.0", lambda: client.set_mouth_open(char, 0.0))

    # лицо
    rep.step("набор шаблонов: брови 1, глаза 1, рот 1",
             lambda: {k: v for k, v in client.set_expression(char, eyebrow=1, eyes=1, mouth=1).items()
                      if k in ("eyebrow_ptn", "eyes_ptn", "mouth_ptn")})
    rep.step("кадр face1", lambda: shot("face1"))
    if "mouth0" in frames and "face1" in frames:
        rep.step("разница кадров mouth0/face1 (>0: лицо меняется)", lambda: frame_diff(frames["mouth0"], frames["face1"]))
    rep.step("число шаблонов глаз", lambda: client.call("invoke", path=f"chactrl:{char}", method="GetEyesPtnNum"))
    rep.step("лицо обратно в 0", lambda: client.set_expression(char, eyebrow=0, eyes=0, mouth=0) and "ok")

    # моргание
    rep.step("моргание выкл", lambda: client.set_blink(char, False))
    rep.step("моргание вкл", lambda: client.set_blink(char, True))

    # камера
    cam = (st0 or {}).get("camera") if isinstance(st0, dict) else None
    if isinstance(cam, dict) and all(isinstance(cam.get(k), (list, int, float)) for k in ("target", "angle", "distance", "fov")):
        dist = abs(cam["distance"][2]) if isinstance(cam["distance"], list) else abs(float(cam["distance"]))
        rep.step("камера: fov +10", lambda: client.set_camera(cam["target"], cam["angle"], dist, cam["fov"] + 10))
        rep.step("кадр cam_fov", lambda: shot("cam_fov"))
        if "mouth0" in frames and "cam_fov" in frames:
            rep.step("разница кадров mouth0/cam_fov (>0: камера слушается)", lambda: frame_diff(frames["mouth0"], frames["cam_fov"]))
        rep.step("камера обратно", lambda: client.set_camera(cam["target"], cam["angle"], dist, cam["fov"]))
    else:
        rep.rows.append(("камера", "ПРОПУЩЕНО", f"get_state не вернул camera: {cam}"))

    # прозрачность первого кадра
    if "mouth0" in frames:
        rep.step("альфа-канал кадра mouth0", lambda: alpha_stats(frames["mouth0"]))
    return rep, frames


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Самопроверка управления Ани")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    ap.add_argument("--out", default=os.path.join("renders", "selftest"))
    ap.add_argument("--char", type=int, default=None)
    a = ap.parse_args()
    with AniClient(a.host, a.port, timeout=90, log_path=os.path.join(a.out, "session.jsonl")) as c:
        rep, _ = run(c, a.out, a.char)
    with open(os.path.join(a.out, "selftest.md"), "w", encoding="utf-8") as f:
        f.write(rep.text())
    print(rep.text())
    print(f"Готово. Пришлите файл: {a.out}\\selftest.md")
