# -*- coding: utf-8 -*-
"""Исполнитель: сценарий Director + кривая рта -> покадровый план -> команды AniBridge.

Таблица эмоций character/emotions.json: эмоция -> номера шаблонов лица. Пока значение null, эмоция
«не откалибрована»: исполнитель пропускает её и сообщает об этом в warnings (номера узнаёт probe_api.py + Critic).
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EMOTIONS_PATH = os.path.join(ROOT, "character", "emotions.json")


def load_emotions(path=EMOTIONS_PATH):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return {k: v for k, v in d.items() if not k.startswith("_")}


LOOK_PATH = os.path.join(ROOT, "character", "look.json")
ANIMS_PATH = os.path.join(ROOT, "character", "anims.json")


def load_anims(path=ANIMS_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


CAMERA_PATH = os.path.join(ROOT, "character", "camera.json")


def load_camera(path=CAMERA_PATH):
    """Рамка кадра: {target, angle, distance, fov} или None, если не задана (значения null)."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    cam = {k: d.get(k) for k in ("target", "angle", "distance", "fov")}
    return cam if all(v is not None for v in cam.values()) else None


def save_camera(cam, path=CAMERA_PATH, note=None):
    d = {"_status": note or "рамка кадра для всех клипов (подобрана tools/brain/autoframe.py)",
         "target": [round(float(v), 3) for v in cam["target"]], "angle": [round(float(v), 3) for v in cam["angle"]],
         "distance": round(float(cam["distance"]), 3), "fov": round(float(cam["fov"]), 3)}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.write("\n")


def anim_allowed(anims, group, category, no):
    """Только анимации из белого списка (SFW): диапазоны allowed_ranges."""
    return any(g == group and c == category and lo <= no <= hi for g, c, lo, hi in anims.get("allowed_ranges", []))


def resolve_clip(anims, name, personality=None):
    """Имя клипа -> {"anim": (группа, категория, номер), "name": ожидаемая подстрока названия в игре, "loop": bool} или None.
    Клипы с полем personal берутся из блока выбранного характера (по умолчанию anims['personality'])."""
    c = anims.get("clips", {}).get(name)
    if not c:
        return None
    if "anim" in c:
        triple = tuple(c["anim"])
    else:
        p = personality or anims.get("personality")
        base = anims.get("personalities", {}).get(p)
        if base is None:
            raise ValueError(f"неизвестный характер {p}; есть {sorted(anims.get('personalities', {}))}")
        triple = (0, 0, base + c["personal"])
    return {"anim": triple, "name": c.get("name"), "loop": bool(c.get("loop"))}


def gesture_names(anims):
    """Жесты для режиссёра: все клипы кроме ожидания и простых стоек."""
    return [k for k in anims.get("clips", {}) if k not in ("idle", "initial") and not k.startswith("stand")]


def load_emotions(path=EMOTIONS_PATH):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return {k: v for k, v in d.items() if not k.startswith("_")}


LOOK_PATH = os.path.join(ROOT, "character", "look.json")
ANIMS_PATH = os.path.join(ROOT, "character", "anims.json")


def load_anims(path=ANIMS_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def anim_allowed(anims, group, category, no):
    """Только анимации из белого списка (SFW): диапазоны allowed_ranges."""
    return any(g == group and c == category and lo <= no <= hi for g, c, lo, hi in anims.get("allowed_ranges", []))




def load_look(path=LOOK_PATH):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return {k: v for k, v in d.items() if not k.startswith("_")}


def build_timeline(script, fps, mouth, emotions, total_s=None, look=None, anims=None):
    """Возвращает (frames, warnings): frames[i] = список команд {cmd, ...args без char} для кадра i."""
    warnings = []
    n = len(mouth)
    if total_s is not None:
        n = max(n, int(round(total_s * fps)))
    frames = [[] for _ in range(n)]
    t_cursor = 0.0
    for a in script["actions"]:
        t = a["t"] + (t_cursor if a["do"] == "pause" else 0.0)
        i = min(n - 1, int(round(t * fps))) if n else 0
        if a["do"] == "pause":
            t_cursor += a["seconds"]
            continue
        if a["do"] == "emotion":
            e = emotions.get(a["name"], {})
            args = {k: e[k] for k in ("eyebrow", "eyes", "mouth") if e.get(k) is not None}
            if not args:
                warnings.append(f"эмоция {a['name']} не откалибрована (все значения null): пропущена")
                continue
            frames[i].append({"cmd": "set_expression", **args})
            lk = {k[5:]: e[k] for k in ("look_eyes", "look_neck") if e.get(k) is not None}      # взгляд эмоции (необязателен)
            if lk:
                frames[i].append({"cmd": "set_look", **lk})
            if e.get("mouth_open") is not None:
                frames[i].append({"cmd": "set_mouth_open", "value": float(e["mouth_open"])})
        elif a["do"] == "gesture":
            clip = resolve_clip(anims, a["name"]) if anims else None
            if not clip or not anim_allowed(anims, *clip["anim"]):
                warnings.append(f"жест {a['name']}: нет в белом списке анимаций (character/anims.json), пропущен")
                continue
            g, c, n = clip["anim"]
            frames[i].append({"cmd": "set_anim", "group": g, "category": c, "no": n})
        elif a["do"] == "look":
            lk = (look or {}).get(a["mode"], {})
            args = {k: lk[k] for k in ("eyes", "neck") if lk.get(k) is not None}
            if not args:
                warnings.append(f"взгляд {a['mode']} не откалиброван (номера шаблонов null): пропущен")
                continue
            frames[i].append({"cmd": "set_look", **args})
    for i, v in enumerate(mouth):
        frames[i].append({"cmd": "set_mouth_open", "value": float(v)})
    return frames, warnings


def run_frames(client, char, frames, out_dir=None, width=None, height=None, pad=5):
    """Выполняет план кадр за кадром. Если задан out_dir, после каждого кадра снимает PNG.
    ВНИМАНИЕ: время анимации тела здесь не ведётся: это проверка лица и рта на статичной позе.
    Покадровый ход анимации даст команда плагина render_sequence (этап D3)."""
    done = 0
    for i, cmds in enumerate(frames):
        for c in cmds:
            args = {k: v for k, v in c.items() if k != "cmd"}
            client.call(c["cmd"], char=char, **args)
        if out_dir:
            client.render_frame(os.path.join(out_dir, f"{i:0{pad}d}.png"), width, height)
        done += 1
    return done
