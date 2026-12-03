# -*- coding: utf-8 -*-
"""Диагностика камеры и съёмки кадра: выясняет, как называются члены реальной камеры Studio и куда
GameScreenShot сохраняет файлы (Mod Organizer может перенаправлять новые файлы в папку overwrite).

    python -m tools.bridge.diag_capture --game-root E:\\uTorria\\Downloads\\MOHS2
Пришлите renders\\diag\\diag.md (и cameraCtrl.md, если он есть).
"""
import argparse
import os
import time

from tools.bridge import protocol
from tools.bridge.client import AniClient, BridgeError

SS_FIELDS = ["savePath", "modeARGB", "capRate", "capExMode", "excuteCapture", "excuteCaptureEx", "enabled"]
IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp")


def scan_new_images(roots, since, seconds=90, skip=("Mods", "downloads")):
    """Ищет картинки, изменённые после since. Mods и downloads пропускаются (огромные, MO пишет в overwrite)."""
    found, deadline = [], time.time() + seconds
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, dn, fn in os.walk(root):
            dn[:] = [d for d in dn if d not in skip]
            if time.time() > deadline:
                return found, True
            for f in fn:
                if f.lower().endswith(IMG_EXT):
                    p = os.path.join(dp, f)
                    try:
                        if os.path.getmtime(p) >= since:
                            found.append(p)
                    except OSError:
                        pass
    return found, False


def fmt_members(res, only_data=False):
    lines = [f"тип: {res.get('type')}"]
    for m in res.get("members", []):
        if only_data and m["kind"] == "method":
            continue
        lines.append(f"- {m['kind']} {m['name']} : {m['sig']}  [{m.get('declaring')}]")
    return lines


def run(client, out_dir, game_root, wait=4.0, scan_seconds=90):
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    md = ["# Диагностика камеры и съёмки", ""]

    # 1. реальная камера
    md.append("## Камера: studio:cameraCtrl")
    try:
        res = client.introspect_path("studio:cameraCtrl", limit=800)
        with open(os.path.join(out_dir, "cameraCtrl.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(fmt_members(res)) + "\n")
        key = ("camera", "target", "fov", "angle", "dir", "pos", "rot", "zoom", "field")
        md += [l for l in fmt_members(res, only_data=True)
               if l.startswith("тип") or any(k in l.lower() for k in key)]
    except BridgeError as e:
        md.append(f"ошибка: {e}")
    md.append("")

    md.append("## Данные камеры: studio:cameraCtrl.cameraData")
    try:
        md += fmt_members(client.introspect_path("studio:cameraCtrl.cameraData", limit=200))
    except BridgeError as e:
        md.append(f"ошибка: {e}")
    md.append("")

    # 2. объект съёмки
    md.append("## Съёмка: studio:gameScreenShot")
    try:
        res = client.introspect_path("studio:gameScreenShot", limit=800)
        md += [l for l in fmt_members(res, only_data=False)
               if "Capture" in l or "Screen" in l or l.startswith("тип") or "path" in l.lower() or "mode" in l.lower()]
    except BridgeError as e:
        md.append(f"ошибка: {e}")
    md.append("")
    md.append("### Значения")
    for name in SS_FIELDS:
        try:
            md.append(f"- {name} = {client.call('get_member', path='studio:gameScreenShot.' + name)}")
        except BridgeError as e:
            md.append(f"- {name}: ошибка {e}")
    fname = None
    try:
        fname = client.call("invoke", path="studio:gameScreenShot", method="CreateCaptureFileName")
        md.append(f"- CreateCaptureFileName() = {fname}")
    except BridgeError as e:
        md.append(f"- CreateCaptureFileName: ошибка {e}")
    md.append("")

    # 3. пробуем способы съёмки
    t0 = time.time()
    abs1 = os.path.join(out_dir, "try_capture_abs.png")
    abs2 = os.path.join(out_dir, "try_unitycapture_abs.png")
    variants = [("Capture(абсолютный путь)", "Capture", abs1, abs1),
                ("UnityCapture(абсолютный путь)", "UnityCapture", abs2, abs2)]
    if isinstance(fname, str):
        variants.insert(1, ("Capture(имя от CreateCaptureFileName)", "Capture", fname, None))
    md.append("## Способы съёмки")
    md.append("| Способ | Вызов | Файл по указанному пути |")
    md.append("|---|---|---|")
    for title, method, arg, check in variants:
        try:
            client.call("invoke", path="studio:gameScreenShot", method=method, args=[arg])
            call = "OK"
        except BridgeError as e:
            call = f"ошибка: {e}"
        time.sleep(wait)
        ex = "нет данных" if check is None else ("есть" if os.path.exists(check) else "нет")
        md.append(f"| {title} | {call} | {ex} |")
    md.append("")

    # 4. куда мог уйти файл
    md.append("## Новые картинки после начала проверки")
    roots = [game_root, out_dir, os.environ.get("TEMP", ""), os.path.expanduser("~\\Documents")]
    found, cut = scan_new_images([r for r in roots if r], t0 - 1, scan_seconds)
    if not found:
        md.append("не найдено" + (" (поиск остановлен по времени)" if cut else ""))
    for p in found[:30]:
        try:
            from tools.bridge.selftest import alpha_stats
            info = alpha_stats(p)
        except Exception as e:
            info = f"не прочитана: {e}"
        md.append(f"- {p} ({os.path.getsize(p)} байт) {info}")
    if cut:
        md.append("(поиск остановлен по времени, список может быть неполным)")
    return "\n".join(md) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Диагностика камеры и съёмки кадра")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    ap.add_argument("--game-root", default=r"E:\uTorria\Downloads\MOHS2")
    ap.add_argument("--out", default=os.path.join("renders", "diag"))
    a = ap.parse_args()
    with AniClient(a.host, a.port, timeout=60, log_path=os.path.join(a.out, "session.jsonl")) as c:
        text = run(c, a.out, a.game_root)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "diag.md"), "w", encoding="utf-8") as f:
        f.write(text)
    print(text)
    print(f"Готово. Пришлите файл: {a.out}\\diag.md")
