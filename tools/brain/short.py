# -*- coding: utf-8 -*-
"""Шорт из одного текстового события, без Studio: сценарий (LLM) -> клипы из библиотеки по времени -> видео с субтитрами.

    python -m tools.brain.short "Вышла новая фигурка в ANIMAGROSS, расскажи коротко и радостно"
    python -m tools.brain.short --demo                       # без нейросети: готовый сценарий
    python -m tools.brain.short "событие" --bg мой_ролик.mp4 # свой фон вместо сгенерированного (без субтитров)

Что происходит:
  1. Director (Ollama, по умолчанию qwen3:8b) пишет сценарий: реплика и действия (эмоции, жесты, взгляд) по времени.
  2. Клипы библиотеки (renders/library/ani_main/*/clip.webm) раскладываются по времени: пока Ани говорит, идёт «говорящий» клип
     (talk_happy при радости, talk_a/talk_b иначе); жесты сценария (wave, greet, clap, shy...) вставляются своими клипами.
  3. Фон (сгенерированный: градиент, заголовок, субтитры) и слоты накладываются ffmpeg в MP4.
Озвучки пока нет: рот двигается «говорящим» клипом без голоса.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

from tools.brain import director, executor, shoot
from tools.clip import backdrop, sequence

LIBRARY = os.path.join(shoot.ROOT, "renders", "library")
CHARACTER = "ani_main"
LEAD, TAIL = 0.3, 1.0                        # секунды до реплики и после неё
DEMO_SCRIPT = {"say": "Привет! Смотрите, что у нас новенького. Заходите, будет интересно!",
               "actions": [{"t": 0.0, "do": "emotion", "name": "happy"}, {"t": 0.3, "do": "gesture", "name": "wave"},
                           {"t": 4.5, "do": "gesture", "name": "clap"}]}


def library_clips(library=LIBRARY, character=CHARACTER):
    """{имя: {"path", "duration", "loop"}} по тому, что снято (clip.webm + clip.json)."""
    out = {}
    root = os.path.join(library, character)
    if not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name, "clip.webm")
        if os.path.isfile(p):
            meta = {}
            j = os.path.join(root, name, "clip.json")
            if os.path.isfile(j):
                with open(j, encoding="utf-8") as f:
                    meta = json.load(f)
            out[name] = {"path": p, "duration": float(meta.get("duration_s") or sequence.clip_duration(p)), "loop": bool(meta.get("loop"))}
    return out


def base_clip(emotion, clips, alt):
    """Клип на время речи: радость -> talk_happy; грусть и злость -> sad/angry (рот не говорит, но лицо верное); иначе talk_a/talk_b
    по очереди (alt = номер смены клипа). Нет нужного клипа: следующий по списку, в конце idle."""
    prefs = {"happy": ["talk_happy"], "sad": ["sad"], "angry": ["angry"]}.get(emotion, [])
    prefs += ["talk_a", "talk_b"] if alt % 2 == 0 else ["talk_b", "talk_a"]
    for n in prefs + ["idle"]:
        if n in clips:
            return n
    return None


def plan_clips(script, clips, lead=LEAD, tail=TAIL):
    """Раскладывает клипы по времени. Возвращает (слоты, длительность). Слот: {"clip", "start", "end", "loop"}.
    Жест сценария занимает свой клип целиком (в позе ожидания с обеих сторон, поэтому стыки гладкие), остальное время идёт
    говорящий клип выбранной эмоции. Жесты, которых нет в библиотеке или которые не помещаются, пропускаются (в warnings)."""
    speech = director.speech_seconds(script["say"])
    total = round(lead + speech + tail, 3)
    warnings = []
    gestures = []
    cursor = 0.0
    for a in sorted((x for x in script["actions"] if x["do"] == "gesture"), key=lambda x: x["t"]):
        name = a["name"]
        if name not in clips:
            warnings.append(f"жест «{name}» не снят в библиотеке: пропущен")
            continue
        start = max(lead + a["t"], cursor)
        end = start + clips[name]["duration"]
        if start >= total - 0.5:
            warnings.append(f"жест «{name}» на {a['t']} с не помещается: пропущен")
            continue
        total = max(total, round(end, 3))        # жест доигрывается целиком, ролик удлиняется
        gestures.append((start, end, name))
        cursor = end
    emo_at = sorted([(0.0 if x["t"] <= 0.001 else lead + x["t"], x["name"]) for x in script["actions"] if x["do"] == "emotion"])

    def emotion_at(t):
        cur = "neutral"
        for et, en in emo_at:
            if et <= t + 1e-6:
                cur = en
        return cur

    slots, t, alt = [], 0.0, 0
    bounds = [(s, e, n) for s, e, n in gestures] + [(total, total, None)]
    for gs, ge, gname in bounds:
        # промежуток [t, gs): говорящий клип, меняется при смене эмоции
        pts = sorted({t, gs} | {et for et, _ in emo_at if t < et < gs})
        for a_, b_ in zip(pts, pts[1:]):
            if b_ - a_ < 0.2:
                continue
            name = base_clip(emotion_at(a_), clips, alt)
            if name is None:
                raise SystemExit("в библиотеке нет ни talk_a, ни idle: сначала снимите библиотеку (python -m tools.brain.library)")
            if slots and slots[-1]["clip"] == name and abs(slots[-1]["end"] - a_) < 1e-6 and slots[-1].get("base"):
                slots[-1]["end"] = b_
            else:
                slots.append({"clip": name, "start": a_, "end": b_, "loop": True, "base": True})
                alt += 1
        if gname:
            slots.append({"clip": gname, "start": gs, "end": ge, "loop": False, "base": False})
            t = ge
        else:
            t = gs
    return slots, total, warnings


def subtitle_chunks(say, seconds, lead=LEAD, max_chars=34):
    """Реплика -> [(начало, конец, текст)] по предложениям/словам, время пропорционально длине."""
    words, chunks, cur = say.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if len(t) > max_chars and cur:
            chunks.append(cur)
            cur = w
        else:
            cur = t
        if re.search(r"[.!?…]$", cur) and len(cur) >= max_chars // 2:
            chunks.append(cur)
            cur = ""
    if cur:
        chunks.append(cur)
    total = sum(len(c) for c in chunks) or 1
    out, t = [], lead
    for c in chunks:
        d = seconds * len(c) / total
        out.append((round(t, 3), round(t + d, 3), c))
        t += d
    return out


def make_short(script, out, clips, title="", bg=None, size=(1080, 1920), fps=30, width=None, pos="bl", ffmpeg="ffmpeg",
               dry_run=False, log=print):
    slots, total, warnings = plan_clips(script, clips)
    for w in warnings:
        log("ВНИМАНИЕ: " + w)
    log(f"Длительность {total:.1f} с, слотов {len(slots)}:")
    for s in slots:
        log(f"  {s['start']:5.1f}-{s['end']:5.1f}  {s['clip']}{' (цикл)' if s['loop'] else ''}")
    width = width or int(size[0] * 0.90)
    own_bg = bg is not None
    tmp_bg = None
    if not own_bg:
        tmp_bg = os.path.splitext(out)[0] + "_bg.mp4"
        log("Рисую фон...")
        backdrop.make_backdrop(tmp_bg, total, title, subtitle_chunks(script["say"], director.speech_seconds(script["say"])), size, fps, ffmpeg)
        bg = tmp_bg
    cmd = sequence.build_multi_cmd(ffmpeg, bg, [{"path": clips[s["clip"]]["path"], "start": s["start"], "end": s["end"], "loop": s["loop"]}
                                                for s in slots], out, width=width, pos=pos, duration=total, loop_bg=own_bg)
    if dry_run:
        log(" ".join(cmd))
        return {"slots": slots, "duration": total, "cmd": cmd}
    log("Собираю видео...")
    sequence.run(cmd)
    if tmp_bg and os.path.exists(tmp_bg):
        os.remove(tmp_bg)
    log(f"Готово: {out}")
    return {"slots": slots, "duration": total, "out": out}


def main(argv=None, backend=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("event", nargs="?", help="событие или текст для реакции (для LLM)")
    ap.add_argument("--demo", action="store_true", help="готовый сценарий без нейросети")
    ap.add_argument("--script", default=None, help="готовый сценарий JSON (без нейросети)")
    ap.add_argument("--say", default=None, help="своя реплика вместо сочинённой нейросетью (жесты и эмоции всё равно решает режиссёр, либо --demo)")
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--title", default="ANIMAGROSS")
    ap.add_argument("--bg", default=None, help="свой фоновый ролик (будет зациклен/обрезан по длине сценария)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--size", default="1080x1920")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--width", type=int, default=None, help="ширина кадра клипа Ани в пикселях (по умолчанию 90 %% ширины видео; сама Ани занимает около 40 %% ширины клипа)")
    ap.add_argument("--pos", default="bc", help="bc (по центру внизу), bl, br, tl, tr, c")
    ap.add_argument("--library", default=LIBRARY)
    ap.add_argument("--character", default=CHARACTER)
    ap.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"))
    ap.add_argument("--dry-run", action="store_true", help="только план и команда ffmpeg")
    a = ap.parse_args(argv)
    clips = library_clips(a.library, a.character)
    if not clips:
        raise SystemExit(f"в {os.path.join(a.library, a.character)} нет клипов: сначала python -m tools.brain.library")
    if a.script:
        with open(a.script, encoding="utf-8") as f:
            script = json.load(f)
    elif a.demo:
        script = json.loads(json.dumps(DEMO_SCRIPT))
    elif a.event:
        gestures = [g for g in executor.gesture_names(executor.load_anims()) if g in clips]
        d = director.Director(backend or director.ollama_backend(a.model), list(executor.load_emotions()), gestures)
        try:
            script = d.plan(a.event)
        except director.ScriptError:
            print("Сырой ответ модели:\n" + str(d.last_raw))
            raise
    else:
        ap.error("нужно событие (текст), либо --demo, либо --script файл.json")
    if a.say:
        script["say"] = a.say
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out = a.out or os.path.join(shoot.ROOT, "renders", "shorts", f"short_{stamp}.mp4")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(os.path.splitext(out)[0] + "_script.json", "w", encoding="utf-8") as f:
        json.dump(script, f, ensure_ascii=False, indent=1)
    size = tuple(int(x) for x in a.size.lower().split("x"))
    res = make_short(script, out, clips, a.title, a.bg, size, a.fps, a.width, a.pos, a.ffmpeg, a.dry_run)
    return res


if __name__ == "__main__":
    main()
