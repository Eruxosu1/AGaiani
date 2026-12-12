# -*- coding: utf-8 -*-
"""Автосъёмка клипа: программа сама снимает серию кадров в Studio и собирает клип в библиотеку.

    python -m tools.brain.shoot --name idle --loop                 # длина = длине анимации в Studio (цикл без шва)
    python -m tools.brain.shoot --name wave --wrap-idle 0.6        # ожидание, жест, ожидание
    python -m tools.brain.shoot --name talk_a --anim-name idle --talk --seed 1 --loop
    python -m tools.brain.shoot --name voice1 --anim-name idle --wav voice.wav
Шаги: проверка анимации (белый список SFW + название в игре) -> анимация -> серия кадров с фиксированным шагом 1/fps
-> tools/clip/build_clip.py. Studio должна быть запущена с плагином AniBridge, персонаж в сцене.
Кадры: renders/frames/<имя>/.
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import time

from tools.bridge import protocol
from tools.bridge.client import AniClient
from tools.brain import executor, hairstate, lipsync
from tools.clip import clip_qa, contact_sheet

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make_plan(char, frames):
    """frames[i] = список команд без char -> план для render_sequence (с char в каждой команде)."""
    return [[{**c, "char": char} for c in cmds] for cmds in frames]


def clear_pngs(folder):
    os.makedirs(folder, exist_ok=True)
    for p in glob.glob(os.path.join(folder, "*.png")):
        os.remove(p)


def make_progress(label, quiet=False, step=25):
    """Компактный прогресс: строка на каждые step % (вместо строки на каждые два кадра)."""
    state = {"next": step}

    def cb(st):
        if quiet:
            return
        total = st.get("total") or 0
        done = st.get("done") or 0
        pct = 100.0 * done / total if total else 0
        if done < total and pct >= state["next"]:
            print(f"  {label}: {int(pct)}% ({done}/{total}, {st.get('seconds')} с)", flush=True)
            while state["next"] <= pct:
                state["next"] += step
    return cb


def resolve_anim(a, anims):
    """-> (тройка, ожидаемая подстрока названия) или (None, None). Только из белого списка SFW."""
    if a.anim:
        triple, token = tuple(a.anim), None
    else:
        key = a.anim_name or (a.name if a.name in anims["clips"] else None)
        if not key:
            return None, None
        clip = executor.resolve_clip(anims, key, a.personality)
        if clip is None:
            raise SystemExit(f"нет анимации {key} в character/anims.json; есть {sorted(anims['clips'])}")
        triple, token = clip["anim"], clip["name"]
    if not executor.anim_allowed(anims, *triple):
        raise SystemExit(f"анимация {triple} вне белого списка SFW (character/anims.json): отказ")
    return triple, token


def verify_anim(client, triple, token):
    """Сверяет номер с каталогом игры: название должно содержать ожидаемую подстроку."""
    g, c, n = triple
    for it in client.list_anims(group=g, category=c):
        if it["no"] == n:
            name = it.get("name") or ""
            if token and token not in name:
                raise SystemExit(f"анимация {triple} в игре называется {name!r}, ожидалось {token!r}: отказ")
            return name
    raise SystemExit(f"в каталоге игры нет анимации {triple}")


def measure_length(client, char, a):
    """Длина текущей анимации аниматора в секундах (после паузы на переход)."""
    time.sleep(a.settle)
    try:
        info = client.anim_info(char)
        return (info.get("state") or {}).get("length")
    except Exception:
        return None


def run(client, a):
    """Возвращает словарь с итогами: кадры, предупреждения, путь, длина анимации, код сборки клипа, шов цикла."""
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    char = a.char if a.char is not None else chars[0]["key"]
    anims = executor.load_anims()
    emotions = executor.load_emotions()
    if a.emotion not in emotions:
        raise SystemExit(f"неизвестная эмоция {a.emotion}; есть {sorted(emotions)}")

    anim, token = resolve_anim(a, anims)
    anim_name = verify_anim(client, anim, token) if anim else None
    wrap = float(a.wrap_idle or 0) if anim and not a.wav else 0.0
    idle = executor.resolve_clip(anims, "idle", a.personality)["anim"] if wrap else None

    cam = None if a.no_camera else executor.load_camera()
    if cam and not a.dry_run:
        client.set_camera(cam["target"], cam["angle"], cam["distance"], cam["fov"])

    # длина анимации (и пауза на переход) нужны только для настоящей съёмки
    length = None
    if anim and not a.dry_run:
        client.set_anim(char, *anim)
        length = measure_length(client, char, a)

    sec = a.seconds
    if a.wav:
        mouth_src = lipsync.wav_to_mouth(a.wav, a.fps)
        n_main = len(mouth_src)
    else:
        mouth_src = None
        if sec in (None, "auto"):
            if anim and length:
                sec = length
            elif a.dry_run:
                sec = 3.0
            elif anim:
                raise SystemExit("не удалось узнать длину анимации (anim_info); задайте --seconds вручную")
            else:
                sec = 3.0
        n_main = int(round(float(sec) * a.fps))
    if n_main < 1:
        raise SystemExit("нечего снимать: задайте --seconds или --wav")

    pad = int(round(wrap * a.fps))
    total = n_main + 2 * pad
    if a.talk and mouth_src is None:
        mouth_src = lipsync.synthetic_mouth(n_main, a.fps, a.seed)
    mouth = ([0.0] * pad + list(mouth_src) + [0.0] * pad) if mouth_src else []

    script = {"say": "", "actions": [{"t": 0.0, "do": "emotion", "name": a.emotion}]}
    frames, warnings = executor.build_timeline(script, a.fps, mouth, emotions, total_s=total / a.fps,
                                               look=executor.load_look(), anims=anims)
    frames = (frames + [[] for _ in range(total)])[:total] if len(frames) < total else frames[:total]
    blend = int(round(a.blend * a.fps)) if pad and a.blend > 0 else 0

    def transition(triple):
        """Смена анимации; с blend: запомнить позу, сменить, плавно подмешивать старую позу."""
        g, c, n = triple
        ops = [{"cmd": "pose_snapshot"}] if blend else []
        ops.append({"cmd": "set_anim", "group": g, "category": c, "no": n})
        if blend:
            ops.append({"cmd": "pose_blend", "frames": blend})
        return ops

    if pad:
        frames[pad].extend(transition(anim))
        frames[pad + n_main].extend(transition(idle))
    plan = make_plan(char, frames)

    out_dir = os.path.join(ROOT if not os.path.isabs(a.frames_dir) else "", a.frames_dir, a.name)
    result = {"char": char, "count": total, "out_dir": out_dir, "warnings": warnings, "built": None, "anim": anim,
              "anim_game_name": anim_name, "anim_length_s": length, "seam": None, "qa": None, "blend_frames": blend}
    if a.dry_run:
        return result

    clear_pngs(out_dir)
    if pad:                                            # клип начинается в позе ожидания
        client.set_anim(char, *idle)
        time.sleep(a.settle)
    preroll = a.preroll if a.preroll is not None else (20 if anim else 0)
    t0 = time.time()
    client.render_sequence(out_dir, a.fps, total, plan=plan, preroll=preroll, width=a.width, height=a.height,
                           downscale=a.downscale, on_progress=make_progress(a.name, a.quiet))
    result["shoot_seconds"] = round(time.time() - t0, 1)
    result["frames_written"] = len(glob.glob(os.path.join(out_dir, "*.png")))
    result["qa"] = clip_qa.analyze(out_dir)
    if not a.no_sheet and not a.quiet:                 # лист клипа: одна лёгкая картинка вместо сотни кадров
        sheet_dir = os.path.join(ROOT if not os.path.isabs(a.frames_dir) else "", os.path.dirname(a.frames_dir) or "renders", "sheets")
        result["sheet"] = contact_sheet.clip_sheet(out_dir, os.path.join(sheet_dir, a.name + ".png"))
    if not a.no_build:
        cmd = [sys.executable, os.path.join(ROOT, "tools", "clip", "build_clip.py"), out_dir, "--name", a.name,
               "--fps", str(a.fps), "--emotion", a.emotion]
        if a.loop:
            cmd.append("--loop")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}        # иначе русский вывод в другой кодировке и шов не разобрать
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        result["built"] = p.returncode
        result["build_output"] = (p.stdout + p.stderr).strip()
        m = re.search(r"Шов цикла:\s*([0-9.]+)", result["build_output"])
        if m:
            result["seam"] = float(m.group(1))
    return result


def build_parser():
    ap = argparse.ArgumentParser(description="Автосъёмка клипа Ани")
    ap.add_argument("--name", required=True, help="имя клипа: idle, talk_a, wave ...")
    ap.add_argument("--seconds", default=None, help="число секунд или auto (по умолчанию auto: длина анимации, без анимации 3)")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--emotion", default="neutral")
    ap.add_argument("--anim", nargs=3, type=int, metavar=("GROUP", "CATEGORY", "NO"),
                    help="анимация по номерам (только из белого списка; название в игре не проверяется)")
    ap.add_argument("--anim-name", help="имя из character/anims.json (idle, wave, think ...); по умолчанию то же, что --name")
    ap.add_argument("--personality", help="характер анимаций: neutral, easygoing, confident, willful, lazy, positive")
    ap.add_argument("--wrap-idle", type=float, default=0.0, help="секунд ожидания до и после жеста")
    ap.add_argument("--blend", type=float, default=0.25, help="секунд плавного перехода между анимациями (0: резкая смена); работает с --wrap-idle")
    ap.add_argument("--no-camera", action="store_true", help="не менять камеру Studio (иначе берётся character/camera.json)")
    ap.add_argument("--wav", help="голос: рот по громкости, длина клипа по файлу")
    ap.add_argument("--talk", action="store_true", help="говорящий рот без голоса (синтетический, зацикливается)")
    ap.add_argument("--seed", type=int, default=1, help="вариант синтетической речи")
    ap.add_argument("--loop", action="store_true", help="проверить шов цикла при сборке")
    ap.add_argument("--preroll", type=int, default=None, help="шагов времени до первого кадра (по умолчанию 20 с анимацией, 0 без)")
    ap.add_argument("--settle", type=float, default=0.7, help="пауза на переход аниматора, секунд")
    ap.add_argument("--width", type=int)
    ap.add_argument("--height", type=int)
    ap.add_argument("--downscale", type=int)
    ap.add_argument("--char", type=int)
    ap.add_argument("--frames-dir", default=os.path.join("renders", "frames"))
    ap.add_argument("--no-build", action="store_true", help="только кадры, без сборки клипа")
    ap.add_argument("--no-sheet", action="store_true", help="не делать контактный лист клипа")
    ap.add_argument("--quiet", action="store_true", help="без прогресса и листа (для вложенных запусков, например автоподбора камеры)")
    ap.add_argument("--dry-run", action="store_true", help="показать план, ничего не снимать")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    return ap


def report(res):
    print(f"Кадров: {res['count']}, папка: {res['out_dir']}")
    if res.get("anim"):
        print(f"Анимация: {res['anim']} ({res.get('anim_game_name')}), длина в Studio: {res.get('anim_length_s')}")
    for w in res["warnings"]:
        print("предупреждение:", w)
    if res.get("blend_frames"):
        print(f"Плавный переход между анимациями: {res['blend_frames']} кадров")
    if res.get("qa"):
        qa = res["qa"]
        print("Проверка кадров:", clip_qa.summary(qa) or "резких переходов и обрезки нет")
    if res.get("shoot_seconds") and res.get("count"):
        print(f"Съёмка: {res['shoot_seconds']} с, {res['shoot_seconds'] / res['count']:.2f} с на кадр")
    if res.get("sheet"):
        print(f"Лист клипа: {res['sheet']}")
    if res.get("built") is not None:
        print(res["build_output"])


def main(argv=None):
    a = build_parser().parse_args(argv)
    with AniClient(a.host, a.port, timeout=60, log_path=os.path.join("renders", "sessions", f"shoot_{a.name}.jsonl")) as c:
        hairstate.ensure_active(c)
        res = run(c, a)
    report(res)
    if res.get("built") not in (None, 0):
        raise SystemExit(f"сборка клипа не удалась (код {res['built']})")
    return res


if __name__ == "__main__":
    main()
