# -*- coding: utf-8 -*-
"""Калибровка эмоций лица: программа сама узнаёт, какие шаблоны бровей, глаз и рта дают какую эмоцию.

Studio и модель-критик (qwen2.5vl:7b в Ollama) работают по очереди (видеокарта 8 ГБ), поэтому шагов четыре:

    1. (Studio открыта, Main в сцене)  python -m tools.brain.calibrate capture parts
    2. (Studio закрыта, Ollama запущена) python -m tools.brain.calibrate judge parts
    3. (Studio открыта)                python -m tools.brain.calibrate capture combos
    4. (Studio закрыта)                python -m tools.brain.calibrate judge combos        -> character/emotions.json
    python -m tools.brain.calibrate diagnose    # (Studio открыта) ПЕРВЫМ ДЕЛОМ: найти режим съёмки, в котором лицо реагирует на шаблоны
    python -m tools.brain.calibrate status      # где остановились и что делать дальше
    python -m tools.brain.calibrate reset       # сбросить эмоции (кроме neutral) в null перед повторной калибровкой
    python -m tools.brain.calibrate set happy --eyes 3 --mouth 5   # назначить эмоцию вручную по листу parts_sheet_*.jpg
    python -m tools.brain.calibrate verify      # (Studio открыта) лицо для каждой заданной эмоции на одном листе
    python -m tools.brain.calibrate critic --probe   # перебрать способы вызова Ollama и модели с «зрением», записать лучшую связку (critic.json)
    python -m tools.brain.calibrate critic      # проверить Ollama и модель-критик (версия, модель, видеопамять, зрение, различение лиц)
    (при повторе добавьте --redo к capture, чтобы переснять уже снятые картинки)

parts: крупный план лица для каждого шаблона по отдельности (остальное нейтрально); модель оценивает эмоции 0..10.
combos: лучшие кандидаты складываются в сочетания (брови, глаза, рот), снимаются и оцениваются; побеждает сочетание
с самой чёткой нужной эмоцией. Всё лежит в renders/calibration/; в конце лист emotions_sheet.jpg для проверки глазами.
"""
import argparse
import base64
import io
import itertools
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request

import numpy as np
from PIL import Image, ImageDraw

from tools.bridge import protocol
from tools.bridge.client import AniClient, BridgeError
from tools.brain import autoframe, director, executor, hairstate, shoot

EMOTIONS = ["happy", "sad", "angry", "surprised", "thinking", "shy"]
RATE_KEYS = EMOTIONS + ["sleepy", "neutral"]
PARTS = ("eyebrow", "eyes", "mouth")
STATE_KEY = {"eyebrow": "eyebrow_ptn", "eyes": "eyes_ptn", "mouth": "mouth_ptn"}
BG = (190, 190, 190)

PAIR_PROMPT = """Two close-ups of the same 3D female character's face. The LEFT image is the neutral reference. The RIGHT image is a test face with a changed expression. Describe ONLY the RIGHT face by comparing it with the left one.
Choose the ONE label that fits the right face best: happy, sad, angry, surprised, thinking, shy, sleepy, neutral, other.
Use "neutral" only if the right face looks the same as the left. Use "other" for odd or playful faces that fit none of the emotions (for example a tongue sticking out or a pout).
Also rate the intensity from 0 to 10 (how clear the expression is) and describe the mouth and eyes.
Reply with ONE JSON object only, exactly in this form: {"label": "happy", "intensity": 7, "mouth": "closed|open|tongue", "eyes": "open|half|closed|wink"}"""

def cal_dir(base=None):
    return base or os.path.join(shoot.ROOT, "renders", "calibration")


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- число шаблонов
def probe_count(client, char, part, limit):
    """Сколько шаблонов у части лица: ставим 0, 1, 2 ... пока игра принимает и возвращает то же число."""
    n = 0
    for p in range(limit):
        try:
            client.set_expression(char, **{part: p})
        except BridgeError:
            break
        if client.get_state(char).get(STATE_KEY[part]) != p:
            break
        n = p + 1
    client.set_expression(char, eyebrow=0, eyes=0, mouth=0)
    return n


def count_patterns(client, char, limits=None):
    lim = {"eyebrow": 40, "eyes": 60, "mouth": 100, **(limits or {})}
    counts = {}
    try:
        n = client.call("invoke", path=f"chactrl:{char}", method="GetEyesPtnNum")
        counts["eyes"] = int(n)
    except (BridgeError, TypeError, ValueError):
        counts["eyes"] = probe_count(client, char, "eyes", lim["eyes"])
    for part in ("eyebrow", "mouth"):
        counts[part] = probe_count(client, char, part, lim[part])
    return counts


def parts_jobs(counts):
    jobs = [{"id": "base", "eyebrow": 0, "eyes": 0, "mouth": 0}]
    for part in PARTS:
        for p in range(1, counts[part]):
            j = {"id": f"{part}_{p}", "eyebrow": 0, "eyes": 0, "mouth": 0}
            j[part] = p
            jobs.append(j)
    return jobs


# ---------------------------------------------------------------- снимок лица
def gray_small(path, size=128):
    return np.asarray(Image.open(path).convert("L").resize((size, size), Image.BILINEAR)).astype(np.float32)


def face_delta(a, b, level=8):
    """Насколько два снимка лица различаются: доля пикселей (в процентах), яркость которых изменилась больше чем на level.
    Средняя разница по кадру не годится: язык или смена глаз занимают несколько процентов кадра и тонут в среднем (проверено на живой Studio)."""
    return float(100.0 * (np.abs(a - b) > level).mean())


EXTRA_KEYS = ("look_eyes", "look_neck", "mouth_open")


def apply_extras(client, char, expr):
    """Непрерывные добавки к выражению: взгляд (номера шаблонов глаз и шеи Studio) и открытие рта 0..1. Ключи опциональны;
    если предыдущий снимок что-то менял, а этот нет, прежнее значение возвращается (взгляд запоминается при первом изменении)."""
    if expr.get("look_eyes") is not None or expr.get("look_neck") is not None:
        if getattr(client, "_look_base", None) is None:
            st = client.get_state(char)
            client._look_base = (st.get("look_eyes_ptn"), st.get("look_neck_ptn"))
        client.set_look(char, eyes=expr.get("look_eyes"), neck=expr.get("look_neck"))
    elif getattr(client, "_look_base", None) is not None:
        client.set_look(char, eyes=client._look_base[0], neck=client._look_base[1])
        client._look_base = None
    if expr.get("mouth_open") is not None:
        client.set_mouth_open(char, float(expr["mouth_open"]))
        client._mouth_dirty = True
    elif getattr(client, "_mouth_dirty", False):
        client.set_mouth_open(char, 0.0)
        client._mouth_dirty = False


def shoot_face(client, char, expr, out_file, work_dir, frame=(720, 1280), settle=0.4):
    """Ставит выражение, снимает крупный план лица в out_file. Возвращает (доля персонажа в кадре, серая картинка)."""
    client.set_expression(char, eyebrow=expr["eyebrow"], eyes=expr["eyes"], mouth=expr["mouth"])
    apply_extras(client, char, expr)
    time.sleep(settle)                                       # шаблоны лица переходят плавно
    tmp = os.path.join(work_dir, "frame.png")
    client.render_frame(tmp, frame[0], frame[1], alpha=True, downscale=2)
    covered = crop_face(tmp, out_file)
    return covered, gray_small(out_file)


# ---------------------------------------------------------------- крупный план лица
def fit_face_camera(client, char, work_dir, size=(270, 480), fill=0.30, head_units=2.1, face_down=0.5):
    """Камера на лицо: голову находим по верхнему краю силуэта; размер головы берём из масштаба кадра
    (1 единица мира около 10 см, голова около 2.1 единицы); голова занимает долю fill высоты кадра."""
    os.makedirs(work_dir, exist_ok=True)
    cam0 = autoframe.camera_from_state(client.get_state(char)["camera"])
    J_ref, fov_ref = autoframe.measure_jacobian(client, cam0, work_dir, size)
    J = autoframe.scale_jacobian(J_ref, fov_ref, cam0["fov"])
    autoframe.set_cam(client, cam0)
    probe = os.path.join(work_dir, "face_probe.png")
    client.render_frame(probe, size[0], size[1], alpha=True, downscale=1)
    b = autoframe.alpha_bbox(probe)
    if not b:
        raise SystemExit("в кадре нет персонажа: загрузите Main")
    W, H = size
    head_px = head_units * abs(float(J[1, 1]))
    if head_px < 4:
        raise SystemExit("не удалось оценить размер головы по масштабу кадра")
    alpha = np.asarray(Image.open(probe).convert("RGBA"))[..., 3] > autoframe.ALPHA_THR
    band = alpha[b[1]: b[1] + max(2, int(head_px))]
    cols = np.where(band.any(axis=0))[0]
    cx = (cols[0] + cols[-1]) / 2 if len(cols) else (b[0] + b[2]) / 2
    fy = b[1] + face_down * head_px
    dw = np.linalg.solve(J, np.array([W / 2 - cx, H / 2 - fy]))
    zoom = fill * H / head_px
    fov = 2 * math.degrees(math.atan(math.tan(math.radians(cam0["fov"]) / 2) / zoom))
    cam = {**cam0, "target": [cam0["target"][0] + float(dw[0]), cam0["target"][1] + float(dw[1]), cam0["target"][2]],
           "fov": max(4.0, min(60.0, fov))}
    return cam, cam0


def crop_face(png_path, out_path, side=512, zoom=1.5):
    """Центральный квадрат кадра (камера наведена на лицо), увеличенный в zoom раз к центру, на сером фоне, JPEG.
    Возвращает долю непрозрачных пикселей."""
    im = Image.open(png_path).convert("RGBA")
    w, h = im.size
    s = int(min(w, h) / zoom)
    box = ((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s)
    sq = im.crop(box).resize((side, side), Image.BILINEAR)
    bg = Image.new("RGBA", (side, side), BG + (255,))
    bg.alpha_composite(sq)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    bg.convert("RGB").save(out_path, quality=92)
    return float((np.asarray(sq)[..., 3] > autoframe.ALPHA_THR).mean())


def _restore(client, char, cam0):
    client.set_expression(char, eyebrow=0, eyes=0, mouth=0)
    client.set_blink(char, True)
    autoframe.set_cam(client, cam0)


# ---------------------------------------------------------------- режимы съёмки лица
# Мимика зависит от того, как игра обновляется во время съёмки (проверено на живой Studio: при speed=0 и в начальной позе лицо
# замирало). Какой режим работает, программа выясняет сама (diagnose) и записывает в mode.json.
MODES = {
    "idle_rt": {"anim": "idle", "step": False, "doc": "ожидание, реальное время (Ани качается: помеха учитывается)"},
    "static_rt": {"anim": "initial", "step": False, "doc": "начальная поза, реальное время"},
    "idle_step": {"anim": "idle", "step": True, "doc": "ожидание, фиксированный шаг времени (одна фаза у каждого снимка)"},
    "init_step": {"anim": "initial", "step": True, "doc": "начальная поза, фиксированный шаг времени"},
}
DEFAULT_MODE = "idle_rt"          # режим первого прогона, в нём лицо работало
STEP_FPS = 30
PROBE_EXPRS = [{"eyes": 4}, {"eyes": 8}, {"eyes": 12}, {"mouth": 10}, {"mouth": 18}, {"mouth": 30}, {"eyebrow": 8}]


def mode_path(base=None):
    return os.path.join(cal_dir(base), "mode.json")


def load_mode(base=None):
    m = load_json(mode_path(base))
    if m and m.get("mode") in MODES:
        return m
    return {"mode": DEFAULT_MODE, "noise": 0.0, "default": True}


class FaceShooter:
    """Снимает крупный план лица в выбранном режиме. Реальное время: set_expression, пауза, render_frame. Фиксированный шаг:
    анимация запускается заново (одна и та же фаза), выражение ставится, и render_sequence прокручивает settle секунд игрового
    времени без съёмки (preroll), снимая один кадр."""

    def __init__(self, client, char, anims, mode, work, frame=(720, 1280), settle=0.4, fps=STEP_FPS):
        self.client, self.char, self.mode, self.work = client, char, mode, work
        self.frame, self.settle, self.fps = frame, settle, fps
        self.spec = MODES[mode]
        clip = executor.resolve_clip(anims, self.spec["anim"])
        self.anim, self.token = clip["anim"], clip["name"]

    def prepare(self):
        shoot.verify_anim(self.client, self.anim, self.token)
        self.client.set_anim(self.char, *self.anim)
        time.sleep(0.8)

    def shoot(self, expr, out_file):
        os.makedirs(self.work, exist_ok=True)
        if not self.spec["step"]:
            return shoot_face(self.client, self.char, expr, out_file, self.work, self.frame, self.settle)
        c = self.client
        c.set_anim(self.char, *self.anim)
        c.set_expression(self.char, eyebrow=expr["eyebrow"], eyes=expr["eyes"], mouth=expr["mouth"])
        apply_extras(c, self.char, expr)
        seq = os.path.join(self.work, "seq")
        c.render_sequence(seq, self.fps, 1, preroll=max(1, int(round(self.settle * self.fps))), width=self.frame[0],
                          height=self.frame[1], downscale=2, alpha=True, poll=0.3)
        covered = crop_face(os.path.join(seq, "00000.png"), out_file)
        return covered, gray_small(out_file)


def _zero():
    return {"eyebrow": 0, "eyes": 0, "mouth": 0}


def diagnose(client, char, out_dir, base=None, modes=None, frame=(720, 1280), settle=0.4, log=print):
    """Пробует каждый режим съёмки на заведомо сильных выражениях. Для режима: шум (два снимка нейтрального лица подряд),
    сигнал (наибольшее отличие сильного выражения от нейтрального), совпало ли выражение при чтении обратно из игры.
    Отличие снимков: доля изменившихся пикселей в процентах (face_delta). Режим годен, если сигнал не меньше max(0.5, 3 шума).
    Из годных с малым шумом предпочитается самый простой (реальное время без шага: быстрее); иначе лучшее отношение сигнала к шуму; запись в mode.json."""
    anims = executor.load_anims()
    work = os.path.join(out_dir, "_work")
    os.makedirs(work, exist_ok=True)
    names = modes or list(MODES)
    FaceShooter(client, char, anims, "idle_rt", work, frame, settle).prepare()
    cam, cam0 = fit_face_camera(client, char, work)
    log(f"Камера на лице: fov {cam['fov']:.1f}, цель {[round(v, 2) for v in cam['target']]}")
    rows = []
    try:
        autoframe.set_cam(client, cam)
        client.set_blink(char, False)
        for name in names:
            log(f"\nРежим {name}: {MODES[name]['doc']}")
            sh = FaceShooter(client, char, anims, name, work, frame, settle)
            try:
                sh.prepare()
                bf_a, bf_b = os.path.join(out_dir, f"{name}_base.jpg"), os.path.join(out_dir, f"{name}_base2.jpg")
                _, ga = sh.shoot(_zero(), bf_a)
                _, gb = sh.shoot(_zero(), bf_b)
                noise = face_delta(ga, gb)
                best, best_f, applied, tried = 0.0, None, 0, 0
                for k, part in enumerate(PROBE_EXPRS):
                    expr = {**_zero(), **part}
                    f = os.path.join(out_dir, f"{name}_probe{k}.jpg")
                    try:
                        _, g = sh.shoot(expr, f)
                        st = client.get_state(char)
                    except BridgeError:
                        continue
                    tried += 1
                    applied += all(st.get(STATE_KEY[p]) == v for p, v in part.items())
                    d = face_delta(g, ga)
                    if d > best:
                        best, best_f = d, f
            except (BridgeError, SystemExit) as e:
                log(f"  режим не удался: {e}")
                rows.append({"mode": name, "usable": False, "error": str(e)})
                continue
            usable = best >= max(0.5, 3 * noise)
            rows.append({"mode": name, "noise": round(noise, 2), "signal": round(best, 2), "applied": f"{applied}/{tried}",
                         "usable": usable, "score": round(best / (noise + 0.3), 2), "base": bf_a, "best": best_f})
            log(f"  шум {noise:.2f} %, сигнал {best:.2f} % изменившихся пикселей, выражение принято игрой {applied} из {tried}: {'ГОДЕН' if usable else 'лицо не реагирует'}")
    finally:
        _restore(client, char, cam0)
        try:
            client.set_anim(char, *executor.resolve_clip(anims, "idle")["anim"])
        except (BridgeError, SystemExit):
            pass
    sheet_rows = [r for r in rows if r.get("base")]
    if sheet_rows:
        side = 256
        sheet = Image.new("RGB", (2 * side, side * len(sheet_rows)), (255, 255, 255))
        d = ImageDraw.Draw(sheet)
        for i, r in enumerate(sheet_rows):
            for j, key in enumerate(("base", "best")):
                if r.get(key):
                    sheet.paste(Image.open(r[key]).convert("RGB").resize((side, side)), (j * side, i * side))
            d.text((4, i * side + 2), f"{r['mode']} noise {r['noise']} signal {r['signal']} " + ("OK" if r["usable"] else "no"), fill=(255, 255, 0))
        save_to = os.path.join(cal_dir(base), "diagnose_sheet.jpg")
        sheet.save(save_to, quality=88)
        log(f"\nЛист (слева нейтральное лицо, справа самое сильное выражение; пришлите его): {save_to}")
    order = list(MODES)
    good = [r for r in rows if r.get("usable")]
    quiet = [r for r in good if r["noise"] <= 0.3]
    good = sorted(quiet, key=lambda r: order.index(r["mode"])) if quiet else sorted(good, key=lambda r: -r["score"])
    save_json(os.path.join(cal_dir(base), "diagnose.json"), rows)
    if not good:
        log("\nНи один режим не заставил лицо реагировать. Пришлите diagnose_sheet.jpg и вывод: следующим шагом будет другой способ (плагин).")
        return None
    top = good[0]
    choice = {"mode": top["mode"], "noise": top["noise"], "signal": top["signal"],
              "dup_thr": round(max(0.15, 2 * top["noise"]), 2), "vis_thr": round(max(0.5, 3 * top["noise"]), 2)}
    save_json(mode_path(base), choice)
    log(f"\nВыбран режим {top['mode']} (шум {top['noise']} %, сигнал {top['signal']} %). Записано: {mode_path(base)}")
    log("Дальше: python -m tools.brain.calibrate capture parts --redo")
    return choice


def capture_parts(client, char, out_dir, limits=None, frame=(720, 1280), settle=0.4, dup_thr=0.15, dup_run=6, vis_thr=0.5,
                  redo=False, log=print, shooter=None, known_counts=None):
    """Снимает по одному шаблону каждой части лица (остальное нейтрально). Анимация заморожена. Конец списка находится по картинкам:
    три подряд снимка, неотличимых от уже снятых той же части, значит шаблоны кончились (игра принимает любые номера и повторяет
    последний или идёт по кругу). Часть, ни один шаблон которой не меняет картинку заметно (брови под чёлкой), считается невидимой."""
    known = known_counts or {}                           # число шаблонов, которое сообщила игра (для глаз): без остановки по картинкам
    lim = {"eyebrow": 60, "eyes": 60, "mouth": 120, **(limits or {})}
    lim.update({k: v for k, v in known.items() if v})
    os.makedirs(os.path.join(out_dir, "_work"), exist_ok=True)
    work = os.path.join(out_dir, "_work")
    shot = shooter.shoot if shooter else (lambda expr, f: shoot_face(client, char, expr, f, work, frame, settle))
    cam, cam0 = fit_face_camera(client, char, work)
    log(f"Камера на лице: fov {cam['fov']:.1f}, цель {[round(v, 2) for v in cam['target']]}")
    manifest, info = [], {}
    try:
        autoframe.set_cam(client, cam)
        client.set_blink(char, False)
        time.sleep(0.8)                                       # волосы успокаиваются
        bf = os.path.join(out_dir, "base.jpg")
        _, base_g = shot(_zero(), bf)
        manifest.append({"id": "base", "eyebrow": 0, "eyes": 0, "mouth": 0, "file": "base.jpg", "delta": 0.0})
        for part in PARTS:
            seen, entries, dups, max_delta = [base_g], [], 0, 0.0
            for p in range(1, lim[part]):
                expr = {"eyebrow": 0, "eyes": 0, "mouth": 0}
                expr[part] = p
                try:
                    client.set_expression(char, **expr)
                except BridgeError:
                    break
                f = os.path.join(out_dir, f"{part}_{p}.jpg")
                _, g = shot(expr, f)
                is_dup = any(face_delta(g, o) < dup_thr for o in seen)
                dups = dups + 1 if is_dup else 0
                delta = face_delta(g, base_g)
                entries.append({"id": f"{part}_{p}", **expr, "file": os.path.basename(f), "delta": round(delta, 2), "dup": is_dup})
                seen.append(g)
                max_delta = max(max_delta, delta)
                if dups >= dup_run and part not in known:
                    break
            if part in known:                                # игра назвала число шаблонов: берём все (глаза отличаются мелкими деталями век)
                visible = True
            else:
                if dups >= dup_run:                          # хвост из повторов не нужен
                    entries = entries[:-dup_run]
                entries = [e for e in entries if not (e["dup"] and e["delta"] < dup_thr)]  # одинаковые с нейтральным тоже
                visible = max_delta >= vis_thr
            info[part] = {"count": len(entries) + 1, "visible": visible, "max_delta": round(max_delta, 2)}
            log(f"  {part}: шаблонов {len(entries) + 1}{' (число сообщила игра)' if part in known else ''}, {'виден' if visible else 'НЕ ВИДЕН на лице (скрыт волосами или не меняет картинку)'} (наибольшее отличие {max_delta:.1f} %)")
            if visible:
                manifest += [{k: v for k, v in e.items() if k != "dup"} for e in entries]
    finally:
        _restore(client, char, cam0)
    return manifest, info


def capture(client, char, jobs, out_dir, frame=(720, 1280), settle=0.4, redo=False, log=print, shooter=None):
    """Снимает лицо для каждого задания (брови, глаза, рот), возвращает манифест. Камера, моргание и анимация восстанавливаются."""
    work = os.path.join(out_dir, "_work")
    os.makedirs(work, exist_ok=True)
    shot = shooter.shoot if shooter else (lambda expr, f: shoot_face(client, char, expr, f, work, frame, settle))
    cam, cam0 = fit_face_camera(client, char, work)
    log(f"Камера на лице: fov {cam['fov']:.1f}, цель {[round(v, 2) for v in cam['target']]}")
    manifest, low = [], 0
    try:
        autoframe.set_cam(client, cam)
        client.set_blink(char, False)
        time.sleep(0.8)
        for i, j in enumerate(jobs, 1):
            f = os.path.join(out_dir, j["id"] + ".jpg")
            if redo or not os.path.exists(f):
                covered, _ = shot(j, f)
                if covered < 0.25:
                    low += 1
            manifest.append({**j, "file": os.path.basename(f)})
            if i % 10 == 0 or i == len(jobs):
                log(f"  снято {i} из {len(jobs)}")
    finally:
        _restore(client, char, cam0)
    if low > len(jobs) // 2:
        log("Внимание: на большинстве снимков мало персонажа в кадре (камера на лицо наведена неточно): проверьте картинки в " + out_dir)
    return manifest


# ---------------------------------------------------------------- модель-критик
def parse_scores(text):
    """Ответ критика -> оценки по эмоциям. Понимает два вида: выбор метки {"label", "intensity"} (основной) и таблицу оценок."""
    d = director.extract_json(text)
    out = {}
    if "label" in d:
        label = str(d.get("label", "")).strip().lower()
        try:
            inten = max(0.0, min(10.0, float(d.get("intensity", 5))))
        except (TypeError, ValueError):
            inten = 5.0
        out = {k: 0.0 for k in RATE_KEYS}
        if label == "neutral":
            out["neutral"] = 10.0
        elif label in out:
            out[label] = inten
        out["_label"] = label if label in RATE_KEYS or label == "other" else "other"
        for k in ("mouth", "eyes"):
            if d.get(k) is not None:
                out["_" + k] = str(d[k])
        return out
    for k in RATE_KEYS:
        v = d.get(k, 0)
        try:
            out[k] = max(0.0, min(10.0, float(v)))
        except (TypeError, ValueError):
            out[k] = 0.0
    return out


OLLAMA_URL = "http://127.0.0.1:11434"


def ollama_get(path, base_url=OLLAMA_URL, timeout=10):
    with urllib.request.urlopen(base_url + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


CRITIC_VARIANTS = [("generate", "json"), ("generate", None), ("chat", None), ("chat", "json")]


def critic_cfg_path(base=None):
    return os.path.join(cal_dir(base), "critic.json")


def load_critic_cfg(base=None):
    return load_json(critic_cfg_path(base), None) or {}


def ollama_ask(model="qwen2.5vl:7b", base_url=OLLAMA_URL, timeout=300, cpu=False, api="generate", fmt="json", num_ctx=None):
    """Функция (путь_к_картинке, запрос) -> текст ответа модели. cpu=True: считать на процессоре (когда видеокарту занимает Studio).
    api: generate или chat (у некоторых связок версия Ollama + модель работает только один из них); fmt: json (принудительный JSON,
    у части моделей даёт пустой ответ {}) или None (свободный текст, JSON достаём сами)."""
    def ask(path, prompt):
        with open(path, "rb") as f:
            img = base64.b64encode(f.read()).decode("ascii")
        opts = {"temperature": 0}
        if cpu:
            opts["num_gpu"] = 0
        if num_ctx:
            opts["num_ctx"] = num_ctx
        body = {"model": model, "stream": False, "options": opts, "keep_alive": "10m"}
        if api == "chat":
            body["messages"] = [{"role": "user", "content": prompt, "images": [img]}]
        else:
            body.update({"prompt": prompt, "images": [img]})
        if fmt:
            body["format"] = fmt
        req = urllib.request.Request(base_url + f"/api/{api}", json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d["message"]["content"] if api == "chat" else d["response"]
    ask.json_mode = fmt == "json"
    ask.variant = (model, api, fmt)
    return ask


def ollama_vision_backend(model=None, url=None, timeout=300, cpu=False, prompt=None, base=None, api=None, fmt="cfg"):
    """Функция путь_к_картинке -> текст ответа модели (запрос по умолчанию: сравнение с нейтральным лицом).
    Модель и способ вызова берутся из critic.json (результат `critic --probe`), если не заданы явно."""
    prompt = prompt or PAIR_PROMPT
    cfg = load_critic_cfg(base)
    model = model or cfg.get("model") or "qwen2.5vl:7b"
    use = cfg if cfg.get("model") == model else {}
    api = api or use.get("api", "generate")
    fmt = use.get("fmt", "json") if fmt == "cfg" else fmt
    base_url = (url or OLLAMA_URL + "/api/generate").rsplit("/api/", 1)[0]
    ask = ollama_ask(model, base_url, timeout, cpu, api, fmt)
    return lambda path: ask(path, prompt)


def make_pair(ref_path, test_path, out_path, side=384):
    """Слева нейтральное лицо (эталон), справа проверяемое: модель сравнивает, а не оценивает вслепую."""
    a = Image.open(ref_path).convert("RGB").resize((side, side))
    b = Image.open(test_path).convert("RGB").resize((side, side))
    im = Image.new("RGB", (side * 2 + 6, side), (255, 255, 255))
    im.paste(a, (0, 0))
    im.paste(b, (side + 6, 0))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    im.save(out_path, quality=92)
    return out_path


def judge(manifest, folder, scores_path, backend, retries=2, log=print, reference=None):
    """Оценивает каждую картинку манифеста; результат дописывается в файл (можно прерывать и продолжать).
    reference: путь к нейтральному лицу; тогда критик видит пару (эталон слева, проверяемое справа)."""
    scores = load_json(scores_path, {})
    todo = [m for m in manifest if m["id"] not in scores]
    for i, m in enumerate(todo, 1):
        if reference and m["id"] == "base":                 # сам эталон по определению нейтральный
            scores[m["id"]] = {**{k: 0.0 for k in RATE_KEYS}, "neutral": 10.0, "_label": "neutral"}
            save_json(scores_path, scores)
            continue
        err = None
        src = os.path.join(folder, m["file"])
        if reference:
            src = make_pair(reference, src, os.path.join(folder, "_pairs", m["id"] + ".jpg"))
        for _ in range(retries + 1):
            try:
                scores[m["id"]] = parse_scores(backend(src))
                err = None
                break
            except director.ScriptError as e:
                err = str(e)
        if err:
            scores[m["id"]] = {k: 0.0 for k in RATE_KEYS}
            scores[m["id"]]["_error"] = err
        save_json(scores_path, scores)
        if i % 5 == 0 or i == len(todo):
            log(f"  оценено {i} из {len(todo)}")
    return scores


def parts_sheets(manifest, folder, out_dir, cols=8, tile=170):
    """Листы со всеми снятыми шаблонами (по одному на часть лица): подпись часть, номер, доля изменившихся пикселей.
    Их можно просто прислать: по листу видно, какой номер что делает. Возвращает список путей."""
    base = next((m for m in manifest if m["id"] == "base"), None)
    paths = []
    for part in PARTS:
        items = [m for m in manifest if m["id"].startswith(part + "_")]
        if not items:
            continue
        tiles = ([("base", os.path.join(folder, base["file"]))] if base else []) + \
                [(f"{part} {m[part]} ({m.get('delta', 0):.1f}%)", os.path.join(folder, m["file"])) for m in items]
        rows = (len(tiles) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * tile, rows * (tile + 14)), (235, 235, 235))
        d = ImageDraw.Draw(sheet)
        for k, (label, f) in enumerate(tiles):
            x, y = (k % cols) * tile, (k // cols) * (tile + 14)
            d.text((x + 3, y + 1), label, fill=(0, 0, 0))
            if os.path.exists(f):
                sheet.paste(Image.open(f).convert("RGB").resize((tile, tile)), (x, y + 14))
        p = os.path.join(out_dir, f"parts_sheet_{part}.jpg")
        sheet.save(p, quality=88)
        paths.append(p)
    return paths


# ---------------------------------------------------------------- выбор сочетаний
def propose(parts_scores, manifest, emotions=EMOTIONS, topk=3, min_gain=0.5, parts=PARTS):
    """По оценкам отдельных шаблонов: для каждой эмоции лучшие кандидаты по каждой части и предварительное сочетание.
    Шаблон считается полезным, только если оценка нужной эмоции выше, чем у нейтрального лица, хотя бы на min_gain."""
    base = parts_scores.get("base", {})
    by_part = {p: [] for p in PARTS}
    for m in manifest:
        for p in PARTS:
            if m["id"].startswith(p + "_"):
                by_part[p].append((m[p], m["id"]))
    result = {}
    for e in emotions:
        gain0 = base.get(e, 0.0)
        cand, prov = {}, {}
        for p in PARTS:
            if p not in parts:                                  # часть не видна на лице: остаётся нейтральной
                cand[p], prov[p] = [0], 0
                continue
            ranked = sorted(((parts_scores.get(i, {}).get(e, 0.0), ptn) for ptn, i in by_part[p]), reverse=True)
            good = [(s, ptn) for s, ptn in ranked if s >= gain0 + min_gain][:topk]
            cand[p] = [0] + [ptn for _, ptn in good]
            prov[p] = good[0][1] if good else 0
        result[e] = {"candidates": cand, "provisional": prov}
    return result


def combo_id(t):
    return f"c_{t[0]}_{t[1]}_{t[2]}"


def combo_jobs(proposal, max_per_emotion=27):
    seen, jobs = set(), []
    for e, p in proposal.items():
        c = p["candidates"]
        triples = list(itertools.product(c["eyebrow"], c["eyes"], c["mouth"]))[:max_per_emotion]
        prov = (p["provisional"]["eyebrow"], p["provisional"]["eyes"], p["provisional"]["mouth"])
        if prov not in triples:
            triples.insert(0, prov)
        for t in triples:
            if t not in seen:
                seen.add(t)
                jobs.append({"id": combo_id(t), "eyebrow": t[0], "eyes": t[1], "mouth": t[2]})
    return jobs


def finalize(proposal, combo_scores, previous=None, min_margin=2.0):
    """Для каждой эмоции выбирает сочетание с наибольшим отрывом нужной оценки от остальных (нейтральное и сонное считаются тоже)."""
    out = {}
    for e, p in proposal.items():
        c = p["candidates"]
        best = None
        for t in itertools.product(c["eyebrow"], c["eyes"], c["mouth"]):
            s = combo_scores.get(combo_id(t))
            if not s or "_error" in s:
                continue
            margin = s.get(e, 0.0) - max(v for k, v in s.items() if k != e and not k.startswith("_"))
            if best is None or margin > best[0]:
                best = (margin, t, s.get(e, 0.0))
        if best is None:
            pr = p["provisional"]
            out[e] = {"eyebrow": pr["eyebrow"], "eyes": pr["eyes"], "mouth": pr["mouth"], "score": None, "margin": None, "confidence": "low"}
            continue
        margin, t, score = best
        out[e] = {"eyebrow": t[0], "eyes": t[1], "mouth": t[2], "score": round(score, 1), "margin": round(margin, 1),
                  "confidence": "ok" if margin >= min_margin else "low"}
    return out


def write_emotions(result, path=None, accept_low=False):
    """Пишет только уверенные результаты; неуверенные остаются null (клип с такой эмоцией library пропустит), чтобы не снимать мусор.
    accept_low=True записывает и неуверенные."""
    path = path or executor.EMOTIONS_PATH
    d = load_json(path, {})
    d["_status"] = "neutral 0/0/0 подтверждено; остальные подобраны tools/brain/calibrate.py (qwen2.5vl оценил крупные планы); null: надёжного выражения не найдено; проверьте renders/calibration/emotions_sheet.jpg"
    for e, v in result.items():
        if v["confidence"] == "ok" or accept_low:
            d[e] = {"eyebrow": v["eyebrow"], "eyes": v["eyes"], "mouth": v["mouth"],
                    "confidence": v["confidence"], "score": v["score"], "margin": v["margin"]}
        else:
            d[e] = {"eyebrow": None, "eyes": None, "mouth": None}
    save_json(path, d)


def emotions_sheet(result, combo_manifest, folder, out_path, base_file=None, accept_low=False):
    files = {m["id"]: m["file"] for m in combo_manifest}
    tiles = [("neutral 0/0/0", base_file)] if base_file else []       # подписи латиницей: шрифт PIL по умолчанию не знает кириллицу
    for e, v in result.items():
        f = files.get(combo_id((v["eyebrow"], v["eyes"], v["mouth"])))
        used = v["confidence"] == "ok" or accept_low
        tiles.append((f"{e} {v['eyebrow']}/{v['eyes']}/{v['mouth']} " + ("ok" if v["confidence"] == "ok" else "low")
                      + ("" if used else " (not saved)"), f))
    side = 256
    sheet = Image.new("RGB", (side * max(1, len(tiles)), side + 16), (235, 235, 235))
    d = ImageDraw.Draw(sheet)
    for k, (label, f) in enumerate(tiles):
        d.text((k * side + 4, 2), label, fill=(0, 0, 0))
        if f and os.path.exists(os.path.join(folder, f)):
            sheet.paste(Image.open(os.path.join(folder, f)).convert("RGB").resize((side, side)), (k * side, 16))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path, quality=90) if out_path.lower().endswith((".jpg", ".jpeg")) else sheet.save(out_path)
    return out_path


# ---------------------------------------------------------------- команды
def stage_paths(stage, base=None):
    b = cal_dir(base)
    return {"dir": os.path.join(b, stage), "manifest": os.path.join(b, f"{stage}_manifest.json"),
            "scores": os.path.join(b, f"{stage}_scores.json"), "base": b}


def invalidate(stage, base=None):
    """Пересъёмка делает старые оценки недействительными: оценки привязаны к номерам снимков, а картинки новые."""
    b = cal_dir(base)
    names = {"parts": ["parts_manifest.json", "parts_scores.json", "combos_manifest.json", "combos_scores.json", "proposal.json", "emotions_sheet.jpg"],
             "combos": ["combos_manifest.json", "combos_scores.json", "emotions_sheet.jpg"]}[stage]
    for n in names:
        p = os.path.join(b, n)
        if os.path.exists(p):
            os.remove(p)


def cmd_capture(stage, client, char=None, base=None, redo=False, log=print):
    sp = stage_paths(stage, base)
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    char = char if char is not None else chars[0]["key"]
    anims = executor.load_anims()
    mode = load_mode(base)
    shooter = FaceShooter(client, char, anims, mode["mode"], os.path.join(sp["dir"], "_work"))
    log(f"Режим съёмки: {mode['mode']} ({MODES[mode['mode']]['doc']})")
    if mode.get("default"):
        log("  (режим не выбирался; если лицо не реагирует на шаблоны, выполните: python -m tools.brain.calibrate diagnose)")
    shooter.prepare()
    invalidate(stage, base)
    if stage == "parts":
        known = {}
        try:                                                 # игра сообщает только число шаблонов глаз; у бровей и рта конец ищется по картинкам
            known["eyes"] = int(client.call("invoke", path=f"chactrl:{char}", method="GetEyesPtnNum"))
        except (BridgeError, TypeError, ValueError):
            pass
        manifest, info = capture_parts(client, char, sp["dir"], redo=redo, log=log, shooter=shooter, known_counts=known,
                                       dup_thr=max(0.15, mode.get("dup_thr", 0.15)), vis_thr=max(0.5, mode.get("vis_thr", 0.5)))
        save_json(os.path.join(sp["base"], "counts.json"), info)
        if not any(v["visible"] for v in info.values()):
            raise SystemExit("ни одна часть лица не меняет картинку: выполните diagnose (python -m tools.brain.calibrate diagnose) и проверьте камеру на лице (renders/calibration/parts/base.jpg)")
    else:
        parts_scores = load_json(stage_paths("parts", base)["scores"])
        pman = load_json(stage_paths("parts", base)["manifest"])
        if not parts_scores or not pman:
            raise SystemExit("сначала выполните шаги parts (capture и judge)")
        info = load_json(os.path.join(sp["base"], "counts.json"), {})
        visible = tuple(p for p in PARTS if info.get(p, {"visible": True}).get("visible", True))
        proposal = propose(parts_scores, pman, parts=visible)
        save_json(os.path.join(sp["base"], "proposal.json"), proposal)
        jobs = combo_jobs(proposal)
        jobs.insert(0, {"id": "base", "eyebrow": 0, "eyes": 0, "mouth": 0})
        log(f"Сочетаний для проверки: {len(jobs)}")
        manifest = capture(client, char, jobs, sp["dir"], redo=redo, log=log, shooter=shooter)
    save_json(sp["manifest"], manifest)
    if stage == "parts":
        sheets = parts_sheets(manifest, sp["dir"], sp["base"])
        log("Листы со всеми шаблонами (их можно прислать для выбора на глаз):\n  " + "\n  ".join(sheets))
    try:                                                         # вернуть позу ожидания (калибровке она больше не нужна)
        client.set_anim(char, *executor.resolve_clip(anims, "idle")["anim"])
    except BridgeError:
        pass
    nxt = "judge parts" if stage == "parts" else "judge combos"
    log(f"\nГотово: {sp['dir']}. Теперь закройте Studio, запустите Ollama и выполните:\n  python -m tools.brain.calibrate {nxt}")
    return manifest


def cmd_diagnose(client, char=None, base=None, log=print):
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    char = char if char is not None else chars[0]["key"]
    return diagnose(client, char, os.path.join(cal_dir(base), "diagnose"), base=base, log=log)


def cmd_judge(stage, backend, base=None, log=print, emotions_path=None, accept_low=False):
    sp = stage_paths(stage, base)
    manifest = load_json(sp["manifest"])
    if not manifest:
        raise SystemExit(f"нет {sp['manifest']}: сначала capture {stage}")
    ref = os.path.join(sp["dir"], "base.jpg")
    scores = judge(manifest, sp["dir"], sp["scores"], backend, log=log, reference=ref if os.path.exists(ref) else None)
    if stage == "parts":
        log("\nГотово. Откройте Studio с Main и выполните:\n  python -m tools.brain.calibrate capture combos")
        return scores
    proposal = load_json(os.path.join(sp["base"], "proposal.json"))
    result = finalize(proposal, scores)
    write_emotions(result, emotions_path, accept_low)
    base_file = next((m["file"] for m in manifest if m["id"] == "base"), None)
    sheet = emotions_sheet(result, manifest, sp["dir"], os.path.join(sp["base"], "emotions_sheet.jpg"), base_file, accept_low)
    log("\nРезультат (в character/emotions.json записаны только уверенные, остальные null):")
    for e, v in result.items():
        mark = "записано" if (v["confidence"] == "ok" or accept_low) else "не записано: надёжного выражения не найдено"
        log(f"  {e}: брови {v['eyebrow']}, глаза {v['eyes']}, рот {v['mouth']}  (оценка {v['score']}, отрыв {v['margin']}) {mark}")
    log(f"Лист для проверки глазами (пришлите его): {sheet}")
    return result


def _shape_image(path, kind, color, n=1):
    im = Image.new("RGB", (256, 256), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for i in range(n):
        x = 30 + i * (200 // max(1, n))
        box = [x, 80, x + (60 if n > 1 else 140), 80 + (60 if n > 1 else 140)]
        (d.ellipse if kind == "circle" else d.rectangle)(box, fill=color)
    im.save(path)
    return path


def critic_selftest(ask, work_dir, parts_dir=None, log=print):
    """Видит ли модель картинки и различает ли лица: простые фигуры (цвет, число), затем пара «нейтральное лицо - лицо с наибольшим
    отличием» из уже снятых снимков parts (если есть). ask(путь, запрос) -> текст. Возвращает словарь итогов."""
    os.makedirs(work_dir, exist_ok=True)
    # в режиме JSON запрос обязан просить JSON: иначе модель, которой запретили свободный текст, отвечает пустым {} (ложное «не видит»)
    jm = getattr(ask, "json_mode", False)
    q_color = 'What color is the shape? Reply with JSON like {"answer": "<color>"}.' if jm else "What color is the shape? Answer with one word."
    q_count = 'How many shapes are in the image? Reply with JSON like {"answer": <number>}.' if jm else "How many shapes are in the image? Answer with a digit."
    checks = [
        ("красный круг: цвет", _shape_image(os.path.join(work_dir, "t1.png"), "circle", (220, 20, 20)), q_color, "red"),
        ("синий квадрат: цвет", _shape_image(os.path.join(work_dir, "t2.png"), "rect", (20, 40, 220)), q_color, "blue"),
        ("три круга: число", _shape_image(os.path.join(work_dir, "t3.png"), "circle", (20, 160, 40), 3), q_count, "3"),
    ]
    ok = 0
    answers = []
    for name, path, prompt, want in checks:
        try:
            ans = str(ask(path, prompt)).strip().lower()
        except Exception as e:                                  # сервер или модель недоступны
            log(f"  {name}: ошибка запроса ({e})")
            continue
        answers.append(ans)
        good = want in ans
        ok += good
        log(f"  {name}: ответ {ans[:40]!r} {'верно' if good else 'НЕВЕРНО'}")
    res = {"shapes_ok": ok, "shapes_total": len(checks), "vision": ok >= 2 and len(set(answers)) > 1}
    # лица: нужны снимки parts
    res["faces"] = None
    if parts_dir and os.path.exists(os.path.join(parts_dir, "base.jpg")):
        man = load_json(os.path.join(os.path.dirname(parts_dir.rstrip("\\/")), "parts_manifest.json"), [])
        strongest = max((m for m in man if m["id"] != "base" and m.get("delta") is not None), key=lambda m: m["delta"], default=None)
        if strongest:
            base = os.path.join(parts_dir, "base.jpg")
            same = make_pair(base, base, os.path.join(work_dir, "pair_same.jpg"))
            diff = make_pair(base, os.path.join(parts_dir, strongest["file"]), os.path.join(work_dir, "pair_diff.jpg"))
            try:
                s_same = parse_scores(ask(same, PAIR_PROMPT))
                s_diff = parse_scores(ask(diff, PAIR_PROMPT))
                res["faces"] = {"same": s_same.get("_label"), "strongest": strongest["id"], "diff": s_diff.get("_label"),
                                "discriminates": s_same.get("_label") == "neutral" and s_diff.get("_label") not in (None, "neutral")}
                log(f"  лица: одинаковая пара -> {s_same.get('_label')}, {strongest['id']} (самое сильное отличие) -> {s_diff.get('_label')} "
                    f"{'различает' if res['faces']['discriminates'] else 'НЕ РАЗЛИЧАЕТ'}")
            except (director.ScriptError, Exception) as e:
                log(f"  лица: ошибка ({e})")
    return res


def cmd_critic(model="qwen2.5vl:7b", cpu=False, base=None, base_url=OLLAMA_URL, get=None, ask=None, log=print):
    """Проверка критика: версия Ollama, список моделей, видеопамять, зрение модели, различение лиц. Studio не нужна."""
    get = get or (lambda p: ollama_get(p, base_url))
    try:
        ver = get("/api/version").get("version")
        tags = get("/api/tags").get("models", [])
    except Exception as e:
        raise SystemExit(f"Ollama не отвечает ({e}): запустите Ollama (приложение или ollama serve)")
    names = [m.get("name") for m in tags]
    log(f"Ollama {ver}. Модели: {', '.join(names) if names else 'нет ни одной'}")
    if model not in names and (model + ":latest") not in names:
        raise SystemExit(f"Модели {model} нет в Ollama (после переустановки её нужно загрузить заново): ollama pull {model}")
    det = next((m.get("details", {}) for m in tags if m.get("name") == model), {})
    log(f"Модель {model}: {det.get('parameter_size', '?')}, квантование {det.get('quantization_level', '?')}, семейство {det.get('family', '?')}")
    cfg = load_critic_cfg(base)
    use = cfg if cfg.get("model") == model else {}
    ask = ask or ollama_ask(model, base_url, cpu=cpu, api=use.get("api", "generate"), fmt=use.get("fmt", "json"))
    work = os.path.join(cal_dir(base), "critic_test")
    t0 = time.time()
    res = critic_selftest(ask, work, os.path.join(cal_dir(base), "parts"), log=log)
    res["seconds"] = round(time.time() - t0, 1)
    try:
        ps = get("/api/ps").get("models", [])
        m = next((x for x in ps if x.get("name") == model), None)
        if m and m.get("size"):
            frac = 100.0 * m.get("size_vram", 0) / m["size"]
            res["vram_percent"] = round(frac)
            log(f"Модель в видеопамяти: {frac:.0f} % ({'на видеокарте' if frac > 90 else 'частично или целиком на процессоре: оценка будет медленной'})")
    except Exception:
        pass
    verdict = []
    if not res["vision"]:
        verdict.append("модель НЕ видит картинки как надо (простые фигуры определены неверно): выполните python -m tools.brain.calibrate critic --probe (проверит способы вызова и другие модели); переустановка не требуется, пока проба не скажет иное")
    if res["faces"] and not res["faces"]["discriminates"]:
        verdict.append("модель не различает нейтральное лицо и лицо с наибольшим отличием: оценке доверять нельзя, выбирайте шаблоны по листам parts_sheet_*.jpg")
    log("\nИтог: " + ("; ".join(verdict) if verdict else "критик в порядке (видит картинки" + (", различает лица)" if res["faces"] else "; лица не проверялись: нет снимков parts)")))
    res["ok"] = not verdict
    return res


VISION_HINTS = ("vl", "gemma3", "gemma4", "llava", "minicpm-v", "moondream", "llama3.2-vision", "mistral-small3")


def cmd_probe(model="qwen2.5vl:7b", extra_models=None, cpu=False, base=None, base_url=OLLAMA_URL, get=None, factory=None, log=print):
    """Пробует способы вызова (generate/chat, с JSON-форматом и без) для модели и для других установленных моделей с «зрением»,
    на простых фигурах и на лицах. Лучший записывается в critic.json: judge берёт модель и способ оттуда. Studio не нужна."""
    get = get or (lambda p: ollama_get(p, base_url))
    try:
        names = [m.get("name") for m in get("/api/tags").get("models", [])]
    except Exception as e:
        raise SystemExit(f"Ollama не отвечает ({e}): запустите Ollama (приложение или ollama serve)")
    factory = factory or (lambda m, api, fmt: ollama_ask(m, base_url, cpu=cpu, api=api, fmt=fmt))
    cand = [model] + [m for m in (extra_models if extra_models is not None else names)
                      if m != model and any(h in m.lower() for h in VISION_HINTS) and "cpu" not in m.lower()]
    cand = [m for m in cand if m in names or m + ":latest" in names]
    if not cand:
        raise SystemExit(f"Нет подходящих моделей (нужна {model}: ollama pull {model})")
    log("Проверяю модели: " + ", ".join(cand) + " (каждая загружается в видеопамять, это несколько минут)")
    rows = []
    for m in cand:
        for api, fmt in CRITIC_VARIANTS:
            t0 = time.time()
            try:
                r = critic_selftest(factory(m, api, fmt), os.path.join(cal_dir(base), "critic_test", f"{m.replace(':', '_')}_{api}_{fmt}"),
                                    os.path.join(cal_dir(base), "parts"), log=lambda *a: None)
            except Exception as e:
                log(f"  {m} {api} {fmt or 'text'}: ошибка ({e})")
                continue
            faces = r.get("faces")
            row = {"model": m, "api": api, "fmt": fmt, "shapes": f"{r['shapes_ok']}/{r['shapes_total']}", "vision": r["vision"],
                   "faces": None if faces is None else bool(faces["discriminates"]), "seconds": round(time.time() - t0, 1),
                   "score": r["shapes_ok"] + (3 if faces and faces["discriminates"] else 0) + (1 if r["vision"] else 0)}
            rows.append(row)
            log(f"  {m:24s} {api:8s} {fmt or 'text':5s} фигуры {row['shapes']}  лица: "
                f"{'не проверялись' if row['faces'] is None else ('различает' if row['faces'] else 'НЕ различает')}  ({row['seconds']} с)")
    save_json(os.path.join(cal_dir(base), "critic_probe.json"), rows)
    good = sorted([r for r in rows if r["vision"]], key=lambda r: (-r["score"], r["seconds"]))
    if not good:
        log("\nИтог: ни одна связка не видит картинки. Пришлите этот вывод; пока выбирайте шаблоны по листам parts_sheet_*.jpg и `set`.")
        return None
    top = good[0]
    save_json(critic_cfg_path(base), {"model": top["model"], "api": top["api"], "fmt": top["fmt"], "faces": top["faces"]})
    log(f"\nЛучшая связка: {top['model']}, /api/{top['api']}, формат {top['fmt'] or 'свободный текст'}. Записано: {critic_cfg_path(base)}")
    if top["faces"] is False:
        log("Но лица она не различает: оценке эмоций доверять нельзя, выбирайте шаблоны по листам parts_sheet_*.jpg (set / verify).")
    return top


def cmd_set(emotion, eyebrow=0, eyes=0, mouth=0, path=None, log=print, look_eyes=None, look_neck=None, mouth_open=None):
    """Назначает эмоции номера шаблонов вручную (например по листу parts_sheet_*.jpg). Имя эмоции любое, кроме neutral."""
    if emotion == "neutral":
        raise SystemExit("neutral задан (0/0/0) и не меняется")
    if not emotion or emotion.startswith("_"):
        raise SystemExit("нужно имя эмоции, например: python -m tools.brain.calibrate set happy --eyes 3 --mouth 5")
    for name, v in (("eyebrow", eyebrow), ("eyes", eyes), ("mouth", mouth)):
        if not isinstance(v, int) or v < 0:
            raise SystemExit(f"{name}: нужен номер шаблона (целое число не меньше 0), получено {v!r}")
    for name, v in (("look_eyes", look_eyes), ("look_neck", look_neck)):
        if v is not None and (not isinstance(v, int) or v < 0):
            raise SystemExit(f"{name}: нужен номер шаблона взгляда (целое число не меньше 0), получено {v!r}")
    if mouth_open is not None and not 0.0 <= float(mouth_open) <= 1.0:
        raise SystemExit(f"mouth_open: нужно число от 0 до 1, получено {mouth_open!r}")
    path = path or executor.EMOTIONS_PATH
    d = load_json(path, {})
    d[emotion] = {"eyebrow": eyebrow, "eyes": eyes, "mouth": mouth, "confidence": "manual", "score": None, "margin": None}
    extra = {"look_eyes": look_eyes, "look_neck": look_neck, "mouth_open": None if mouth_open is None else float(mouth_open)}
    d[emotion].update({k: v for k, v in extra.items() if v is not None})
    save_json(path, d)
    tail = "".join(f", {k} {v}" for k, v in d[emotion].items() if k in EXTRA_KEYS)
    log(f"{emotion}: брови {eyebrow}, глаза {eyes}, рот {mouth}{tail} (назначено вручную). Проверить на лице: python -m tools.brain.calibrate verify")
    return d[emotion]


def verify_sheet(entries, folder, out_path, side=256, cols=6):
    """Лист: лицо для каждой эмоции (имя и номера шаблонов латиницей), не больше cols в ряд: одна строка из 14 лиц получалась шириной
    3500 пикселей и при просмотре ужималась."""
    cols = max(1, min(cols, len(entries)))
    rows = (len(entries) + cols - 1) // cols
    sheet = Image.new("RGB", (side * cols, max(1, rows) * (side + 16)), (235, 235, 235))
    d = ImageDraw.Draw(sheet)
    for k, (label, f) in enumerate(entries):
        x, y = (k % cols) * side, (k // cols) * (side + 16)
        d.text((x + 4, y + 2), label, fill=(0, 0, 0))
        if f and os.path.exists(os.path.join(folder, f)):
            sheet.paste(Image.open(os.path.join(folder, f)).convert("RGB").resize((side, side)), (x, y + 16))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path, quality=90)
    return out_path


def cmd_verify(client, char=None, base=None, path=None, log=print, only=None):
    """Снимает лицо для каждой эмоции из character/emotions.json (кроме ещё не заданных) и собирает лист (Studio открыта)."""
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    char = char if char is not None else chars[0]["key"]
    emo = executor.load_emotions(path) if path else executor.load_emotions()
    jobs = [{"id": "emo_neutral", "eyebrow": 0, "eyes": 0, "mouth": 0}]
    if only:
        unknown = [n for n in only if n not in emo]
        if unknown:
            raise SystemExit(f"нет эмоций: {', '.join(unknown)}; есть: {', '.join(emo)}")
    for name, v in emo.items():
        if only and name not in only:
            continue
        if name != "neutral" and all(v.get(k) is not None for k in PARTS):
            jobs.append({"id": f"emo_{name}", "eyebrow": v["eyebrow"], "eyes": v["eyes"], "mouth": v["mouth"],
                         **{k: v[k] for k in EXTRA_KEYS if v.get(k) is not None}})
    if len(jobs) == 1:
        raise SystemExit("в emotions.json нет заданных эмоций: назначьте set или выполните калибровку")
    folder = os.path.join(cal_dir(base), "verify")
    mode = load_mode(base)
    shooter = FaceShooter(client, char, executor.load_anims(), mode["mode"], os.path.join(folder, "_work"))
    shooter.prepare()
    manifest = capture(client, char, jobs, folder, redo=True, log=log, shooter=shooter)
    entries = [(f"{m['id'][4:]} {m['eyebrow']}/{m['eyes']}/{m['mouth']}" + "".join(f" {k[:6]}={m[k]}" for k in EXTRA_KEYS if k in m), m["file"])
               for m in manifest]
    out = verify_sheet(entries, folder, os.path.join(cal_dir(base), "emotions_check.jpg"))
    try:
        client.set_anim(char, *executor.resolve_clip(executor.load_anims(), "idle")["anim"])
    except BridgeError:
        pass
    log(f"Лист для проверки (пришлите его): {out}")
    return out


def cmd_unset(names, path=None, library_path=None, log=print):
    """Удаляет эмоции из emotions.json (пробные варианты вроде sad_b). neutral и эмоции, на которые ссылается клип библиотеки,
    не удаляются: клип остался бы без лица. Возвращает список удалённых."""
    path = path or executor.EMOTIONS_PATH
    d = load_json(path, {})
    from tools.brain import library
    used = {c["emotion"] for c in (library.load_library(library_path) if library_path else library.load_library())["clips"] if c.get("emotion")}
    removed = []
    for n in names:
        if n == "neutral":
            log("neutral не удаляется (базовое лицо)")
        elif n not in d:
            log(f"{n}: такой эмоции нет, пропускаю")
        elif n in used:
            log(f"{n}: на неё ссылается клип библиотеки, не удаляю (сначала поменяйте значения: set {n} ...)")
        else:
            del d[n]
            removed.append(n)
    if removed:
        save_json(path, d)
    log(f"Удалено: {', '.join(removed) or 'ничего'}. Осталось: {', '.join(k for k in d if not k.startswith('_'))}")
    return removed


def cmd_reset(path=None, log=print):
    """Сбрасывает все эмоции кроме neutral в null (неудачная калибровка не должна влиять на съёмку: library пропустит такие клипы)."""
    path = path or executor.EMOTIONS_PATH
    d = load_json(path, {})
    for k in list(d):
        if not k.startswith("_") and k != "neutral":
            d[k] = {"eyebrow": None, "eyes": None, "mouth": None}
    save_json(path, d)
    log("Эмоции сброшены (кроме neutral): клипы с эмоциями будут пропускаться, пока калибровка не повторится.")
    return d


def cmd_status(base=None, log=print):
    b = cal_dir(base)
    steps = [("parts_manifest.json", "capture parts"), ("parts_scores.json", "judge parts"),
             ("combos_manifest.json", "capture combos"), ("combos_scores.json", "judge combos")]
    for fname, name in steps:
        ok = os.path.exists(os.path.join(b, fname))
        log(f"{'[x]' if ok else '[ ]'} {name}")
        if not ok:
            where = "Studio открыта" if name.startswith("capture") else "Studio закрыта, Ollama запущена"
            log(f"Дальше: python -m tools.brain.calibrate {name}   ({where})")
            return name
    log("Калибровка завершена: character/emotions.json и renders/calibration/emotions_sheet.jpg")
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Калибровка эмоций лица Ани", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("action", choices=["capture", "judge", "status", "reset", "diagnose", "set", "verify", "critic", "unset"])
    ap.add_argument("stage", nargs="?", help="parts или combos (для capture и judge); имя эмоции (для set), список имён через запятую (для unset)")
    ap.add_argument("--eyebrow", type=int, default=0, help="для set: номер шаблона бровей")
    ap.add_argument("--eyes", type=int, default=0, help="для set: номер шаблона глаз")
    ap.add_argument("--mouth", type=int, default=0, help="для set: номер шаблона рта")
    ap.add_argument("--only", default=None, help="для verify: только эти эмоции через запятую (neutral всегда)")
    ap.add_argument("--look-eyes", type=int, default=None, help="для set: номер шаблона взгляда (глаза)")
    ap.add_argument("--look-neck", type=int, default=None, help="для set: номер шаблона поворота головы")
    ap.add_argument("--mouth-open", type=float, default=None, help="для set: открытие рта 0..1 поверх шаблона рта")
    ap.add_argument("--model", default=None, help="модель-критик (по умолчанию из critic.json, иначе qwen2.5vl:7b)")
    ap.add_argument("--probe", action="store_true", help="для critic: перебрать способы вызова и установленные модели с «зрением», записать лучший")
    ap.add_argument("--models", help="для critic --probe: список моделей через запятую (по умолчанию все подходящие из ollama list)")
    ap.add_argument("--cpu", action="store_true", help="модель считает на процессоре (можно при открытой Studio, но медленно)")
    ap.add_argument("--redo", action="store_true", help="переснять уже снятые картинки")
    ap.add_argument("--accept-low", action="store_true", help="записать и неуверенные результаты (по умолчанию они остаются null)")
    ap.add_argument("--char", type=int)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    a = ap.parse_args(argv)
    if a.action == "status":
        return cmd_status()
    if a.action == "reset":
        return cmd_reset()
    if a.action == "diagnose":
        with AniClient(a.host, a.port, timeout=90) as c:
            hairstate.ensure_active(c)
            return cmd_diagnose(c, a.char)
    cfg_model = load_critic_cfg().get("model")
    a.model = a.model or cfg_model or "qwen2.5vl:7b"
    if a.action == "critic":
        if a.probe:
            return cmd_probe(a.model, [m.strip() for m in a.models.split(",")] if a.models else None, a.cpu)
        return cmd_critic(a.model, a.cpu)
    if a.action == "verify":
        with AniClient(a.host, a.port, timeout=90) as c:
            hairstate.ensure_active(c)
            return cmd_verify(c, a.char, only=[x.strip() for x in a.only.split(",")] if a.only else None)
    if a.action == "unset":
        if not a.stage:
            ap.error("unset: укажите имена через запятую, например: unset surprised_b,sad_b")
        cmd_unset([x.strip() for x in a.stage.split(",")])
        return 0
    if a.action == "set":
        return cmd_set(a.stage, a.eyebrow, a.eyes, a.mouth, look_eyes=a.look_eyes, look_neck=a.look_neck, mouth_open=a.mouth_open)
    if a.stage not in ("parts", "combos"):
        ap.error("нужен этап: parts или combos")
    if a.action == "capture":
        with AniClient(a.host, a.port, timeout=90) as c:
            hairstate.ensure_active(c)
            return cmd_capture(a.stage, c, a.char, redo=a.redo)
    try:
        return cmd_judge(a.stage, ollama_vision_backend(a.model, cpu=a.cpu), accept_low=a.accept_low)
    except urllib.error.URLError as e:
        raise SystemExit(f"Ollama недоступна ({e.reason}): запустите Ollama и проверьте, что есть модель {a.model} (ollama list)")


if __name__ == "__main__":
    main()
