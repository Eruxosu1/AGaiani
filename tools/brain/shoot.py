# -*- coding: utf-8 -*-
"""Автосъёмка клипа: программа сама снимает серию кадров в Studio и собирает клип в библиотеку.

    python -m tools.brain.shoot --name idle --seconds 3 --loop
    python -m tools.brain.shoot --name wave --seconds 2.5 --anim 0 1 0 --emotion happy
    python -m tools.brain.shoot --name talk_a --wav voice.wav          # рот по громкости голоса
Шаги: (анимация) -> (эмоция) -> render_sequence с фиксированным шагом 1/fps -> tools/clip/build_clip.py.
Studio должна быть запущена с плагином AniBridge, персонаж в сцене. Кадры: renders/frames/<имя>/.
"""
import argparse
import glob
import os
import subprocess
import sys
import time

from tools.bridge import protocol
from tools.bridge.client import AniClient
from tools.brain import executor, lipsync

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make_plan(char, frames):
    """frames[i] = список команд без char -> план для render_sequence (с char в каждой команде)."""
    return [[{**c, "char": char} for c in cmds] for cmds in frames]


def clear_pngs(folder):
    os.makedirs(folder, exist_ok=True)
    for p in glob.glob(os.path.join(folder, "*.png")):
        os.remove(p)


def progress(st):
    print(f"  снято {st.get('done')} из {st.get('total')} ({st.get('seconds')} с)", flush=True)


def run(client, a):
    """Возвращает словарь с итогами: кадры, предупреждения, путь, код сборки клипа."""
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    char = a.char if a.char is not None else chars[0]["key"]

    mouth = lipsync.wav_to_mouth(a.wav, a.fps) if a.wav else []
    count = len(mouth) if mouth else int(round(a.seconds * a.fps))
    if count < 1:
        raise SystemExit("нечего снимать: задайте --seconds или --wav")

    script = {"say": "", "actions": [{"t": 0.0, "do": "emotion", "name": a.emotion}]}
    emotions = executor.load_emotions()
    if a.emotion not in emotions:
        raise SystemExit(f"неизвестная эмоция {a.emotion}; есть {sorted(emotions)}")
    anims = executor.load_anims()
    anim = tuple(a.anim) if a.anim else None
    if not anim and a.anim_name:
        if a.anim_name not in anims["clips"]:
            raise SystemExit(f"нет анимации {a.anim_name} в character/anims.json; есть {sorted(anims['clips'])}")
        anim = tuple(anims["clips"][a.anim_name])
    if not anim and a.name in anims["clips"]:
        anim = tuple(anims["clips"][a.name])          # клип idle, wave и т.д. берёт одноимённую анимацию
    if anim and not executor.anim_allowed(anims, *anim):
        raise SystemExit(f"анимация {anim} вне белого списка SFW (character/anims.json): отказ")
    frames, warnings = executor.build_timeline(script, a.fps, mouth, emotions, total_s=count / a.fps,
                                               look=executor.load_look(), anims=anims)
    plan = make_plan(char, frames)

    out_dir = os.path.join(ROOT if not os.path.isabs(a.frames_dir) else "", a.frames_dir, a.name)
    result = {"char": char, "count": count, "out_dir": out_dir, "warnings": warnings, "built": None, "anim": anim}
    if a.dry_run:
        return result

    clear_pngs(out_dir)
    if anim:
        client.set_anim(char, *anim)
        time.sleep(0.7)                                # дать аниматору перейти на новую анимацию
        try:
            info = client.anim_info(char)
            result["anim_length_s"] = (info.get("state") or {}).get("length")
        except Exception:                              # длина нужна только для подсказки
            result["anim_length_s"] = None
    preroll = a.preroll if a.preroll is not None else (20 if anim else 0)
    client.render_sequence(out_dir, a.fps, count, plan=plan, preroll=preroll, width=a.width, height=a.height,
                           downscale=a.downscale, on_progress=progress)
    result["frames_written"] = len(glob.glob(os.path.join(out_dir, "*.png")))
    if not a.no_build:
        cmd = [sys.executable, os.path.join(ROOT, "tools", "clip", "build_clip.py"), out_dir, "--name", a.name,
               "--fps", str(a.fps), "--emotion", a.emotion]
        if a.loop:
            cmd.append("--loop")
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        result["built"] = p.returncode
        result["build_output"] = (p.stdout + p.stderr).strip()
    return result


def build_parser():
    ap = argparse.ArgumentParser(description="Автосъёмка клипа Ани")
    ap.add_argument("--name", required=True, help="имя клипа: idle, talk_a, wave ...")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--emotion", default="neutral")
    ap.add_argument("--anim", nargs=3, type=int, metavar=("GROUP", "CATEGORY", "NO"), help="анимация из catalog_anims (только из белого списка)")
    ap.add_argument("--anim-name", help="имя из character/anims.json (idle, wave, think ...); по умолчанию то же, что --name")
    ap.add_argument("--wav", help="голос: рот двигается по громкости, длина клипа по файлу")
    ap.add_argument("--loop", action="store_true", help="проверить шов цикла при сборке")
    ap.add_argument("--preroll", type=int, default=None, help="шагов времени до первого кадра (по умолчанию 20 с анимацией, 0 без)")
    ap.add_argument("--width", type=int)
    ap.add_argument("--height", type=int)
    ap.add_argument("--downscale", type=int)
    ap.add_argument("--char", type=int)
    ap.add_argument("--frames-dir", default=os.path.join("renders", "frames"))
    ap.add_argument("--no-build", action="store_true", help="только кадры, без сборки клипа")
    ap.add_argument("--dry-run", action="store_true", help="показать план, ничего не снимать")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    with AniClient(a.host, a.port, timeout=60, log_path=os.path.join("renders", "sessions", f"shoot_{a.name}.jsonl")) as c:
        res = run(c, a)
    print(f"Кадров: {res['count']}, папка: {res['out_dir']}, анимация: {res.get('anim')}")
    if res.get("anim_length_s"):
        print(f"Длина анимации в Studio: {res['anim_length_s']:.2f} с (для цикла снимайте ровно столько: --seconds {res['anim_length_s']:.2f})")
    for w in res["warnings"]:
        print("предупреждение:", w)
    if res.get("built") is not None:
        print(res["build_output"])
        if res["built"] != 0:
            raise SystemExit(f"сборка клипа не удалась (код {res['built']})")
    return res


if __name__ == "__main__":
    main()
