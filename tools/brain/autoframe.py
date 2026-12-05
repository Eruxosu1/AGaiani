# -*- coding: utf-8 -*-
"""Автоподбор кадра: программа снимает клипы в низком разрешении, измеряет объединение всех поз (руки, голова, жесты)
и подбирает камеру так, чтобы ничего не обрезалось по бокам и сверху (низ можно: кадр до пояса или бёдер), а персонаж был максимально крупным.

    python -m tools.brain.autoframe                 # подобрать и показать
    python -m tools.brain.autoframe --save          # подобрать и записать character/camera.json
Как работает: камера Studio сдвигается на пробный шаг, по смещению персонажа в кадре программа узнаёт, как мировые координаты
связаны с пикселями (углы камеры знать не нужно), затем считает масштаб и сдвиг и проверяет результат повторной съёмкой.
"""
import argparse
import math
import os

import numpy as np
from PIL import Image

from tools.bridge import protocol
from tools.bridge.client import AniClient
from tools.brain import executor, shoot
from tools.clip.clip_qa import _natural

ALPHA_THR = 16
FRONT_ANGLE = (0.0, 180.0, 0.0)      # Studio по умолчанию смотрит на персонажа спереди при yaw 180 (из первого опроса камеры: 15, 180, 0)


def alpha_bbox(path, thr=ALPHA_THR):
    """(x0, y0, x1, y1) непрозрачной области в пикселях или None."""
    a = np.asarray(Image.open(path).convert("RGBA"))[..., 3] > thr
    if not a.any():
        return None
    cols, rows = np.where(a.any(axis=0))[0], np.where(a.any(axis=1))[0]
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def union_bbox(paths):
    bs = [b for b in (alpha_bbox(p) for p in paths) if b]
    if not bs:
        return None
    return min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)


def camera_from_state(state_cam):
    d = state_cam["distance"]
    dist = abs(d[2]) if isinstance(d, list) else abs(float(d))
    return {"target": list(state_cam["target"]), "angle": list(state_cam["angle"]), "distance": dist, "fov": float(state_cam["fov"])}


def set_cam(client, cam):
    client.set_camera(cam["target"], cam["angle"], cam["distance"], cam["fov"])


def measure_jacobian(client, cam, out_dir, size, step=1.0, fovs=(45.0, 60.0)):
    """Связь камеры с кадром: матрица 2x2 (пикселей на единицу мира для центра по горизонтали и верхнего края персонажа).
    Мерится на широком обзоре, где персонаж виден целиком (иначе обрезанный верх не сдвигается); возвращает (J, fov измерения)."""
    W, H = size
    last = None
    for fov_ref in fovs:
        def point(shift):
            c = {**cam, "fov": fov_ref, "target": [cam["target"][0] + shift[0], cam["target"][1] + shift[1], cam["target"][2]]}
            set_cam(client, c)
            p = os.path.join(out_dir, "jac.png")
            client.render_frame(p, W, H, alpha=True, downscale=1)
            b = alpha_bbox(p)
            if not b:
                raise SystemExit("в кадре нет персонажа: загрузите Main и проверьте камеру")
            return b
        b0 = point((0, 0))
        last = b0
        if b0[1] <= 1 or b0[0] <= 1 or b0[2] >= W - 1:          # персонаж упирается в край: берём ещё более широкий обзор
            continue
        def vec(b):
            return np.array([(b[0] + b[2]) / 2, b[1]])           # центр по горизонтали, верхний край (низ кадром обрезан)
        base = vec(b0)
        jx = (vec(point((step, 0))) - base) / step
        jy = (vec(point((0, step))) - base) / step
        set_cam(client, cam)
        J = np.stack([jx, jy], axis=1)
        if abs(np.linalg.det(J)) < 1e-6:
            raise SystemExit("не удалось определить связь камеры с кадром (персонаж не сдвигается)")
        return J, fov_ref
    set_cam(client, cam)
    raise SystemExit(f"персонаж не помещается в кадр даже при fov {fovs[-1]} (рамка {last}): проверьте сцену и камеру")


def scale_jacobian(J_ref, fov_ref, fov):
    """Смещение в пикселях обратно пропорционально tan(fov/2)."""
    return J_ref * (math.tan(math.radians(fov_ref) / 2) / math.tan(math.radians(fov) / 2))


def plan_camera(cam, bbox, size, J, margin=0.05, min_zoom=0.5, max_zoom=1.4):
    """Новая камера: центр по горизонтали, верх с отступом margin, ширина не больше (1 - 2 margin) кадра."""
    W, H = size
    x0, y0, x1, y1 = bbox
    z = (W * (1 - 2 * margin)) / max(1.0, (x1 - x0))
    if x0 <= 1 or x1 >= W - 1:                           # упёрлись в бок: измеренная ширина занижена, уменьшаем сильнее
        z = min(z, 0.75)
    z = max(min_zoom, min(max_zoom, z))
    px = W / 2 - (x0 + x1) / 2                           # сдвиг до масштабирования
    py = (margin * H - H / 2) / z + H / 2 - y0
    if y0 <= 1:                                          # верх обрезан: его настоящее положение выше, добавляем запас
        py += 0.08 * H
    dw = np.linalg.solve(J, np.array([px, py]))
    fov = 2 * math.degrees(math.atan(math.tan(math.radians(cam["fov"]) / 2) / z))
    fov = max(8.0, min(70.0, fov))
    new = {**cam, "target": [cam["target"][0] + float(dw[0]), cam["target"][1] + float(dw[1]), cam["target"][2]], "fov": fov}
    return new, z


def satisfied(bbox, size, margin, tol=0.015):
    W, H = size
    x0, y0, x1, y1 = bbox
    return (x0 >= (margin - tol) * W and x1 <= W * (1 - margin + tol) and y0 >= (margin - tol) * H
            and y0 <= (margin + 0.08) * H                 # и запас над головой не чрезмерный
            and (x1 - x0) >= 0.60 * W)                   # и персонаж не слишком мелкий


def shoot_union(client, clips, out_dir, size, fps, char=None):
    """Снять клипы в низком разрешении и вернуть объединение рамок всех кадров."""
    paths = []
    for entry in clips:
        argv = ["--name", entry["name"], "--anim-name", entry.get("anim", entry["name"]), "--fps", str(fps), "--width", str(size[0]),
                "--height", str(size[1]), "--downscale", "1", "--no-build", "--no-camera", "--frames-dir", out_dir, "--settle", "0.5", "--quiet"]
        if entry.get("personality"):
            argv += ["--personality", entry["personality"]]
        if entry.get("wrap_idle"):
            argv += ["--wrap-idle", str(entry["wrap_idle"])]
        if entry.get("talk"):
            argv += ["--talk"]
        if char is not None:
            argv += ["--char", str(char)]
        a = shoot.build_parser().parse_args(argv)
        res = shoot.run(client, a)
        paths += _natural([os.path.join(res["out_dir"], f) for f in os.listdir(res["out_dir"]) if f.endswith(".png")])
    return union_bbox(paths)


def unique_anims(entries):
    seen, out = set(), []
    for e in entries:
        k = (e.get("anim", e["name"]), e.get("personality"))
        if k not in seen:
            seen.add(k)
            out.append(e)
    return out


def run(client, entries, out_dir, size=(270, 480), fps=10, margin=0.05, rounds=5, char=None, log=print, angle=None):
    os.makedirs(out_dir, exist_ok=True)
    chars = client.list_chars()
    char = char if char is not None else chars[0]["key"]
    cam = camera_from_state(client.get_state(char)["camera"])
    start = dict(cam)
    if angle is not None:                                  # явный ракурс вместо того, что случайно стоит в Studio
        cam["angle"] = [float(v) for v in angle]
        set_cam(client, cam)
        log(f"Углы камеры заданы: {cam['angle']} (в Studio было {[round(v, 1) for v in start['angle']]})")
    clips = unique_anims(entries)
    J_ref, fov_ref = measure_jacobian(client, cam, out_dir, size)
    log(f"Связь камеры с кадром измерена при fov {fov_ref:.0f}: {J_ref.round(1).tolist()} пикселей на единицу")
    history = []
    for r in range(1, rounds + 1):
        set_cam(client, cam)
        bbox = shoot_union(client, clips, out_dir, size, fps, char)
        if not bbox:
            raise SystemExit("в кадрах нет персонажа")
        ok = satisfied(bbox, size, margin)
        log(f"Круг {r}: рамка {bbox}, fov {cam['fov']:.1f}, цель {[round(v, 2) for v in cam['target']]}: {'подходит' if ok else 'подгоняю'}")
        history.append({"round": r, "bbox": bbox, "camera": dict(cam), "ok": ok})
        if ok:
            break
        cam, z = plan_camera(cam, bbox, size, scale_jacobian(J_ref, fov_ref, cam["fov"]), margin)
        set_cam(client, cam)
    else:
        set_cam(client, cam)
    return {"camera": cam, "start": start, "history": history, "ok": history[-1]["ok"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Автоподбор кадра для клипов Ани")
    ap.add_argument("--save", action="store_true", help="записать character/camera.json")
    ap.add_argument("--angle", nargs=3, type=float, metavar=("PITCH", "YAW", "ROLL"), help="явные углы камеры (иначе берутся текущие из Studio)")
    ap.add_argument("--front", action="store_true", help="фронтальный ракурс: углы %s (то есть как у Studio по умолчанию без поворота мышью)" % (list(FRONT_ANGLE),))
    ap.add_argument("--margin", type=float, default=0.05)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--out", default=os.path.join("renders", "autoframe"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    a = ap.parse_args(argv)
    from tools.brain import library
    entries = library.load_library()["clips"]
    out = a.out if os.path.isabs(a.out) else os.path.join(shoot.ROOT, a.out)
    with AniClient(a.host, a.port, timeout=60) as c:
        res = run(c, entries, out, margin=a.margin, rounds=a.rounds, angle=a.angle or (FRONT_ANGLE if a.front else None))
    cam = res["camera"]
    print(f"Камера: цель {[round(v, 2) for v in cam['target']]}, углы {[round(v, 1) for v in cam['angle']]}, "
          f"расстояние {cam['distance']:.1f}, fov {cam['fov']:.1f}; {'всё помещается' if res['ok'] else 'не удалось уложиться за отведённые круги'}")
    if a.save:
        executor.save_camera(cam)
        print("Записано: character/camera.json (клипы будут сниматься с этой рамкой)")
    return res


if __name__ == "__main__":
    main()
