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


def load_look(path=LOOK_PATH):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return {k: v for k, v in d.items() if not k.startswith("_")}


def build_timeline(script, fps, mouth, emotions, total_s=None, look=None):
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
        elif a["do"] == "gesture":
            warnings.append(f"жест {a['name']}: каталог анимаций ещё не сопоставлен, пропущен")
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
