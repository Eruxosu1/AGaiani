# -*- coding: utf-8 -*-
"""Библиотека клипов Ани одной командой: снимает всё из character/library.json и собирает в renders/library.

    python -m tools.brain.library                      # все клипы
    python -m tools.brain.library --only idle,wave     # выбранные
    python -m tools.brain.library --skip-existing      # пропустить уже собранные
Ошибка одного клипа не останавливает остальные. В конце таблица: клип, кадры, шов цикла, статус.
"""
import argparse
import json
import os

from tools.bridge import protocol
from tools.bridge.client import AniClient
from tools.brain import executor, hairstate, shoot

ROOT = shoot.ROOT
LIBRARY_PATH = os.path.join(ROOT, "character", "library.json")


def load_library(path=LIBRARY_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def clip_args(entry, common):
    """Элемент library.json -> список аргументов shoot."""
    argv = ["--name", entry["name"], "--anim-name", entry.get("anim", entry["name"])]
    if entry.get("personality"):
        argv += ["--personality", entry["personality"]]
    if entry.get("loop"):
        argv.append("--loop")
    if entry.get("talk"):
        argv += ["--talk", "--seed", str(entry.get("seed", 1))]
    if entry.get("wrap_idle"):
        argv += ["--wrap-idle", str(entry["wrap_idle"])]
    if entry.get("emotion"):
        argv += ["--emotion", entry["emotion"]]
    if entry.get("seconds"):
        argv += ["--seconds", str(entry["seconds"])]
    return argv + common


def exists(name, lib_root=None):
    base = lib_root or os.path.join(ROOT, "renders", "library")
    return os.path.exists(os.path.join(base, "ani_main", name, "clip.json"))


def run(client, entries, common, only=None, skip_existing=False, lib_root=None, log=print):
    rows = []
    for e in entries:
        name = e["name"]
        if only and name not in only:
            continue
        if skip_existing and exists(name, lib_root):
            rows.append((name, "-", "-", "пропущено (уже есть)"))
            continue
        emo = e.get("emotion")
        if emo and emo != "neutral":
            v = executor.load_emotions().get(emo)
            if not v or all(v.get(k) is None for k in ("eyebrow", "eyes", "mouth")):
                rows.append((name, "-", "-", f"ждёт калибровки эмоции {emo} (python -m tools.brain.calibrate status)"))
                continue
        log(f"=== {name} ===")
        try:
            a = shoot.build_parser().parse_args(clip_args(e, common))
            res = shoot.run(client, a)
            if res.get("sheet"):
                log(f"  лист: {res['sheet']}")
            ok = res.get("built") in (None, 0)
            seam = res.get("seam")
            status = "OK" if ok else f"сборка не удалась ({res.get('built')})"
            if ok and e.get("loop") and seam is not None and seam > 3:
                status = f"OK, но шов цикла заметен ({seam})"
            problems = shoot.clip_qa.summary(res["qa"]) if res.get("qa") else ""
            if problems:
                status = (status if status != "OK" else "проверить") + ": " + problems
            rows.append((name, res["count"], "-" if seam is None else seam, status))
        except SystemExit as ex:
            rows.append((name, "-", "-", f"отказ: {ex}"))
        except Exception as ex:                      # один клип не должен ронять остальные
            rows.append((name, "-", "-", f"ошибка: {ex}"))
    return rows


def overview(entries, frames_root=None, out=None):
    """Обзорный лист всей библиотеки (строка на клип) из уже снятых кадров renders/frames/<имя>."""
    root = frames_root or os.path.join(ROOT, "renders", "frames")
    out = out or os.path.join(ROOT, "renders", "library_overview.jpg")
    rows = [(e["name"], os.path.join(root, e["name"])) for e in entries]
    return shoot.contact_sheet.save_overview(rows, out)


def table(rows):
    out = ["| Клип | Кадров | Шов цикла | Статус |", "|---|---|---|---|"]
    out += [f"| {n} | {c} | {s} | {st} |" for n, c, s, st in rows]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Снять библиотеку клипов Ани")
    ap.add_argument("--only", help="имена через запятую")
    ap.add_argument("--skip-existing", action="store_true")
    ap.add_argument("--overview-only", action="store_true", help="ничего не снимать, только обновить renders/library_overview.jpg")
    ap.add_argument("--downscale", type=int, help="1: быстрее, но края хуже; по умолчанию из Screenshot Manager")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    a = ap.parse_args(argv)
    lib = load_library()
    if a.overview_only:
        out = overview(lib["clips"])
        print(f"Обзор библиотеки: {out}" if out else "кадров в renders/frames нет")
        return []
    common = ["--host", a.host, "--port", str(a.port)]
    if a.downscale:
        common += ["--downscale", str(a.downscale)]
    only = set(a.only.split(",")) if a.only else None
    with AniClient(a.host, a.port, timeout=60, log_path=os.path.join("renders", "sessions", "library.jsonl")) as c:
        hairstate.ensure_active(c)                # без этого клипы снимались с причёской карточки
        rows = run(c, lib["clips"], common, only, a.skip_existing)
    print("\n" + table(rows))
    out = overview(lib["clips"])
    if out:
        print(f"Обзор библиотеки (пришлите этот файл): {out}")
    for k, v in lib.get("pending", {}).items():
        print(f"не снято: {k}: {v}")
    return rows


if __name__ == "__main__":
    main()
