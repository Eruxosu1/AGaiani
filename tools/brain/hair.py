# -*- coding: utf-8 -*-
"""Причёска персонажа в Studio: разведка. Проверяет через уже имеющиеся команды плагина (introspect_path, find_types, get_member),
какие члены и методы для причёски есть в этой версии игры. Ничего не меняет в сцене.

    python -m tools.brain.hair probe          # (Studio открыта, Main в сцене) пишет renders/calibration/hair_probe.json
    python -m tools.brain.hair scan --kind 1  # перебрать номера причёски части 1 (по HairKind: 0 сзади, 1 чёлка, 2 бока, 3 дополнительная),
                                              # снять каждую, собрать лист hair_sheet_kind1.jpg; исходная причёска возвращается
    python -m tools.brain.hair set 1 12       # поставить части 1 причёску номер 12 (ChangeHair(kind, id, true))
    python -m tools.brain.hair rank --kind 1 --category so_hair_f [--limit 30]   # оценить причёски по видимости бровей, лист лучших
    python -m tools.brain.hair brows --kind 1 --only-ids 7,59,56,3,0   # для выбранных причёсок: ВСЕ шаблоны бровей, листы hair_brows_<id>.jpg
    python -m tools.brain.hair preset-save --name default [--note "..."]   # сохранить образ (4 части) в character/hairstyles.json: из игры или --back/--front/--side/--option
    python -m tools.brain.hair use --name default                          # сделать образ активным: он ставится сам при каждой съёмке (--name none: снять)
    python -m tools.brain.hair preset-apply --name default                 # поставить сохранённый образ;  presets: список образов
    python -m tools.brain.hair top --kind 1   # (Studio не нужна) таблица и лист лучших по уже снятым оценкам
    python -m tools.brain.hair list           # (плагин 0.7.0) список причёсок из игры по категориям, с модами и названиями
    python -m tools.brain.hair scan --kind 1 --category so_hair_f [--only-new]   # снять все номера категории из списка игры

Результат нужен, чтобы следующим шагом написать смену причёски и цвета (через invoke/set_member, без пересборки DLL, если
методы окажутся доступны). Пришлите вывод в консоль и файл hair_probe.json.
"""
import argparse
import json
import os
import sys
import time

from PIL import Image, ImageDraw

from tools.bridge.client import AniClient, BridgeError
from tools.brain import autoframe, calibrate as cal, executor, hairstate, shoot

OUT = os.path.join(shoot.ROOT, "renders", "calibration", "hair_probe.json")
READ_PATHS = ["chactrl:{k}.chaFile.custom.hair", "chactrl:{k}.chaFile.custom.hair.parts", "chactrl:{k}.fileCustom.hair",
              "chactrl:{k}.fileHair"]
# второй этап: какие поля у файла причёски, где лежит список доступных причёсок (ChaListControl) и как до него добраться
INTROSPECT_PATHS = [("chactrl:{k}.chaFile.custom.hair", None), ("static:AIChara.ChaFileHair+PartsInfo", None),
                    ("static:AIChara.ChaListControl", "category"), ("static:AIChara.ChaListDefine+CategoryNo", "hair"),
                    ("static:Manager.Character|Instance", "list"), ("static:Manager.Character|Instance", "chara")]
TYPE_FILTERS = ["ChaListControl", "ChaFileHair", "CategoryNo", "Manager.Character", "ChaFileDefine+HairKind"]


def get_member(client, path):
    return client.call("get_member", path=path)


def _try(fn, *a, **k):
    try:
        return fn(*a, **k)
    except BridgeError as e:
        return {"error": str(e)}
    except Exception as e:                                    # noqa: BLE001: разведка не должна падать на странном ответе
        return {"error": f"{type(e).__name__}: {e}"}


def _names(res, key_hints=("name", "member", "method")):
    """Короткий список имён из ответа introspect_path (формат может отличаться между версиями: ищем строки в словарях)."""
    out = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in key_hints and isinstance(v, str):
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                if isinstance(v, str):
                    out.append(v)
                else:
                    walk(v)
    walk(res)
    return sorted(set(out))


KIND_NAMES = {0: "back", 1: "front", 2: "side", 3: "option"}     # по ChaFileDefine.HairKind; проверяется по снимкам


def hair_id(client, key, kind):
    return client.call("get_member", path=f"chactrl:{key}.chaFile.custom.hair.parts[{kind}].id")


def set_hair(client, key, kind, hid):
    """ChangeHair(kind, id, forceChange): часть причёски kind заменяется причёской номер id."""
    return client.call("invoke", path=f"chactrl:{key}", method="ChangeHair", args=[int(kind), int(hid), True])


def _pages(items, out_dir, stem, per_page=48, cols=8, side=150):
    """items: [(подпись, путь к картинке)]. Листы по per_page штук: один лист из сотен плиток нельзя разглядеть."""
    outs = []
    for p in range(0, len(items), per_page):
        chunk = items[p:p + per_page]
        rows = (len(chunk) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * side, rows * (side + 14)), (235, 235, 235))
        d = ImageDraw.Draw(sheet)
        for k, (label, path) in enumerate(chunk):
            x, y = (k % cols) * side, (k // cols) * (side + 14)
            d.text((x + 3, y + 1), label, fill=(0, 0, 0))
            sheet.paste(Image.open(path).convert("RGB").resize((side, side)), (x, y + 14))
        out = os.path.join(out_dir, f"{stem}.jpg" if len(items) <= per_page else f"{stem}_p{p // per_page + 1}.jpg")
        sheet.save(out, quality=88)
        outs.append(out)
    return outs


def rank(client, kind=1, category="so_hair_f", base=None, wait=0.8, brows=(4, 7), only=None, limit=None, top=30, fill=0.30,
         max_errors=5, log=print):
    """Для каждой причёски категории: нейтральное лицо и шаблоны бровей brows. Оценка = наибольшая доля пикселей (%), которые
    меняются при смене бровей: большая оценка значит, что причёска открывает брови и они играют в выражениях. Результат
    складывается в hair/rank_kind<K>.json по мере съёмки; повторный запуск продолжает с места остановки (Ctrl+C безопасен).
    Лист лучших: hair_top_kind<K>.jpg (слева нейтральное, справа сильнее всего меняющее брови). Исходная причёска возвращается."""
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    key = chars[0]["key"]
    folder = os.path.join(cal.cal_dir(base), "hair")
    os.makedirs(folder, exist_ok=True)
    rows = [r for r in chalist(client, category) if r["category"] == category]
    if not rows:
        raise SystemExit(f"категория {category} не найдена: выполните hair list и возьмите имя оттуда")
    names = {r["id"]: r.get("name") for r in rows}
    ids = sorted(names)
    if only:
        ids = [i for i in ids if i in set(only)]
    path = os.path.join(folder, f"rank_kind{kind}.json")
    res = cal.load_json(path, {}) or {}
    todo = [i for i in ids if str(i) not in res]
    if limit:
        todo = todo[:limit]
    log(f"Причёсок в категории {category}: {len(ids)}, уже оценено {len(ids) - len([i for i in ids if str(i) not in res])}, "
        f"сейчас оценю {len(todo)} (около {max(1, int(len(todo) * (wait + 1.4 * (1 + len(brows))) / 60))} мин). Ctrl+C безопасен: снятое сохраняется.")
    original = hair_id(client, key, kind)
    mode = cal.load_mode(base)
    shooter = cal.FaceShooter(client, key, executor.load_anims(), mode["mode"], os.path.join(folder, "_work"))
    shooter.prepare()
    cam, cam0 = cal.fit_face_camera(client, key, os.path.join(folder, "_work"), fill=fill)
    errors = 0
    try:
        autoframe.set_cam(client, cam)
        client.set_blink(key, False)
        for n, hid in enumerate(todo, 1):
            try:
                set_hair(client, key, kind, hid)
                errors = 0
            except BridgeError as e:
                errors += 1
                res[str(hid)] = {"error": str(e), "score": -1.0, "name": names.get(hid)}
                if errors >= max_errors:
                    log(f"Команда отклонена {max_errors} раз подряд (последнее: {e}); останавливаюсь.")
                    break
                continue
            time.sleep(wait)
            f0 = os.path.join(folder, f"rank_k{kind}_{hid}_b0.jpg")
            _, g0 = shooter.shoot({"eyebrow": 0, "eyes": 0, "mouth": 0}, f0)
            deltas, best = {}, (0.0, None)
            for b in brows:
                fb = os.path.join(folder, f"rank_k{kind}_{hid}_b{b}.jpg")
                _, g = shooter.shoot({"eyebrow": b, "eyes": 0, "mouth": 0}, fb)
                deltas[str(b)] = round(cal.face_delta(g, g0), 2)
                if deltas[str(b)] >= best[0]:
                    best = (deltas[str(b)], b)
            res[str(hid)] = {"score": best[0], "best_brow": best[1], "delta": deltas, "name": names.get(hid)}
            if n % 10 == 0:
                cal.save_json(path, res)
                log(f"  оценено {n} из {len(todo)}")
    finally:
        cal.save_json(path, res)
        try:
            set_hair(client, key, kind, original)
        except BridgeError as e:
            log(f"не удалось вернуть исходную причёску {original}: {e}; верните вручную: python -m tools.brain.hair set {kind} {original}")
        cal._restore(client, key, cam0)
    return report(kind, base=base, top=top, log=log)


BROW_BAND = (0.12, 0.40, 0.18, 0.82)          # запасная полоса (y0, y1, x0, x1 в долях снимка), если область глаз найти не удалось


def brow_band(eye_box, grid=128):
    """По рамке глаз (x0, y0, x1, y1 на сетке grid x grid) строит две полосы в долях снимка (y0, y1, x0, x1):
    band: над веками, где лежат брови (по ней считается оценка); view: лоб, брови и глаза (для листа).
    Положение определяется по снимкам, а не по угаданным долям: при угаданной полосе (v15) брови в кадр не попали."""
    x0, y0, x1, y1 = eye_box
    h, w = max(1, y1 - y0), max(1, x1 - x0)
    def frac(ya, yb, xa, xb):
        return (max(0.0, ya) / grid, min(grid, yb) / grid, max(0.0, xa) / grid, min(grid, xb) / grid)
    return {"band": frac(y0 - 1.2 * h, y0 + 0.1 * h, x0 - 0.1 * w, x1 + 0.1 * w),
            "view": frac(y0 - 2.2 * h, y1 + 0.5 * h, x0 - 0.2 * w, x1 + 0.2 * w)}


def _band(g, band=BROW_BAND):
    h, w = g.shape
    y0, y1, x0, x1 = band
    return g[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def brows(client, ids, kind=1, base=None, wait=0.8, patterns=None, fill=0.30, log=print, band=None, view=None):
    """Для каждой причёски из ids снимает нейтральное лицо и ВСЕ шаблоны бровей (patterns; по умолчанию те, что нашла калибровка),
    меряет, насколько каждый шаблон меняет верх лица (доля пикселей, %). Складка на переносице видна при любой причёске, поэтому
    оценка хорошей причёски: много шаблонов с заметным изменением. Лист на причёску: hair_brows_<id>.jpg (верх лица по шаблонам)."""
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    key = chars[0]["key"]
    if patterns is None:
        from tools.brain import faces
        patterns = [b for b in faces.valid_ids(base)["eyebrow"] if b != 0]
    folder = os.path.join(cal.cal_dir(base), "hair")
    os.makedirs(folder, exist_ok=True)
    original = hair_id(client, key, kind)
    mode = cal.load_mode(base)
    shooter = cal.FaceShooter(client, key, executor.load_anims(), mode["mode"], os.path.join(folder, "_work"))
    shooter.prepare()
    cam, cam0 = cal.fit_face_camera(client, key, os.path.join(folder, "_work"), fill=fill)
    log(f"Причёсок {len(ids)}, шаблонов бровей {len(patterns)}: {patterns}. Около {max(1, int(len(ids) * (wait + 1.4 * (1 + len(patterns))) / 60))} мин.")
    table = {}
    try:
        autoframe.set_cam(client, cam)
        client.set_blink(key, False)
        if band is None:                                               # область глаз по разнице «открыты / закрыты» на исходной причёске
            from tools.brain import faces
            _, ga = shooter.shoot({"eyebrow": 0, "eyes": 0, "mouth": 0}, os.path.join(folder, "_work", "eyes_open.jpg"))
            _, gb = shooter.shoot({"eyebrow": 0, "eyes": 7, "mouth": 0}, os.path.join(folder, "_work", "eyes_closed.jpg"))
            box = faces.region_box(ga, [gb])
            if box:
                bands = brow_band(box, ga.shape[0])
                band, view = bands["band"], bands["view"]
                log(f"Область бровей найдена по глазам: полоса {tuple(round(v, 2) for v in band)} (доли снимка)")
            else:
                band, view = BROW_BAND, (0.0, 0.5, 0.0, 1.0)
                log("Область глаз не найдена (шаблон глаз 7 не меняет картинку): беру запасную полосу, оценка приблизительна")
        view = view or band
        for hid in ids:
            set_hair(client, key, kind, hid)
            time.sleep(wait)
            f0 = os.path.join(folder, f"brows_k{kind}_{hid}_b0.jpg")
            _, g0 = shooter.shoot({"eyebrow": 0, "eyes": 0, "mouth": 0}, f0)
            deltas, files = {}, {0: f0}
            for b in patterns:
                fb = os.path.join(folder, f"brows_k{kind}_{hid}_b{b}.jpg")
                _, g = shooter.shoot({"eyebrow": b, "eyes": 0, "mouth": 0}, fb)
                deltas[b] = round(cal.face_delta(_band(g, band), _band(g0, band)), 2)
                files[b] = fb
            table[hid] = {"max": max(deltas.values()), "strong": sum(v >= 2.0 for v in deltas.values()), "delta": deltas}
            side_w, side_h, cols = 220, 120, 5
            items = [(f"b{b} {deltas.get(b, 0):.1f}%", files[b]) for b in [0] + patterns]
            rows_n = (len(items) + cols - 1) // cols
            sheet = Image.new("RGB", (cols * side_w, rows_n * (side_h + 14)), (235, 235, 235))
            d = ImageDraw.Draw(sheet)
            y0, y1, x0, x1 = view
            for k, (label, p) in enumerate(items):
                x, y = (k % cols) * side_w, (k // cols) * (side_h + 14)
                d.text((x + 3, y + 1), f"hair {hid} {label}", fill=(0, 0, 0))
                im = Image.open(p).convert("RGB")
                w, h = im.size
                sheet.paste(im.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h))).resize((side_w, side_h)), (x, y + 14))
            sheet.save(os.path.join(cal.cal_dir(base), f"hair_brows_{hid}.jpg"), quality=88)
            log(f"  причёска {hid}: наибольшее изменение {table[hid]['max']:.1f} %, заметных шаблонов {table[hid]['strong']} из {len(patterns)}")
    finally:
        try:
            set_hair(client, key, kind, original)
        except BridgeError as e:
            log(f"не удалось вернуть исходную причёску {original}: {e}; верните вручную: python -m tools.brain.hair set {kind} {original}")
        cal._restore(client, key, cam0)
    cal.save_json(os.path.join(cal.cal_dir(base), "hair", f"brows_kind{kind}.json"), {str(k): v for k, v in table.items()})
    log("\nИтог (больше заметных шаблонов бровей = выразительнее эмоции):")
    for hid, v in sorted(table.items(), key=lambda kv: (-kv[1]["strong"], -kv[1]["max"])):
        log(f"  {hid:>10}: заметных {v['strong']:>2} из {len(patterns)}, максимум {v['max']:.1f} %")
    log("Листы по причёскам: " + ", ".join(os.path.join(cal.cal_dir(base), f"hair_brows_{h}.jpg") for h in table))
    return table


def report(kind=1, base=None, top=30, log=print):
    """Таблица и лист лучших причёсок по hair/rank_kind<K>.json (Studio не нужна)."""
    folder = os.path.join(cal.cal_dir(base), "hair")
    res = cal.load_json(os.path.join(folder, f"rank_kind{kind}.json"), {}) or {}
    ok = sorted(((int(k), v) for k, v in res.items() if v.get("score", -1) >= 0), key=lambda kv: -kv[1]["score"])
    if not ok:
        raise SystemExit("нет оценок: сначала python -m tools.brain.hair rank")
    best = ok[:top]
    log(f"Оценено {len(ok)} причёсок; лучшие по видимости бровей (доля меняющихся пикселей, %):")
    for hid, v in best:
        log(f"  {hid:>10}  {v['score']:5.2f}  брови {v['best_brow']}  {v.get('name') or ''}")
    side, cols = 200, 3
    rows_n = (len(best) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * 2 * side, rows_n * (side + 14)), (235, 235, 235))
    d = ImageDraw.Draw(sheet)
    for k, (hid, v) in enumerate(best):
        x, y = (k % cols) * 2 * side, (k // cols) * (side + 14)
        d.text((x + 3, y + 1), f"id {hid}  score {v['score']:.2f}  brow {v['best_brow']}", fill=(0, 0, 0))
        for j, suffix in enumerate(("b0", f"b{v['best_brow']}")):
            p = os.path.join(folder, f"rank_k{kind}_{hid}_{suffix}.jpg")
            if os.path.exists(p):
                sheet.paste(Image.open(p).convert("RGB").resize((side, side)), (x + j * side, y + 14))
    out = os.path.join(cal.cal_dir(base), f"hair_top_kind{kind}.jpg")
    sheet.save(out, quality=88)
    log(f"Лист лучших (пришлите): {out}")
    return best


def scan(client, kind=1, start=0, stop=80, base=None, wait=1.0, same_run=6, max_errors=3, log=print, ids=None, skip_existing=False):
    """Перебирает номера причёски части kind: ставит, ждёт загрузки, снимает голову крупно. Останавливается, когда игра перестаёт
    менять картинку (same_run одинаковых подряд: номера кончились) или команда падает max_errors раз подряд. Исходные номера
    возвращаются. Результат: renders/calibration/hair/kind<K>_<id>.jpg и лист hair_sheet_kind<K>.jpg."""
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    key = chars[0]["key"]
    folder = os.path.join(cal.cal_dir(base), "hair")
    os.makedirs(folder, exist_ok=True)
    original = hair_id(client, key, kind)
    what = f"{len(ids)} номеров из списка игры" if ids is not None else f"{start}..{stop}"
    log(f"Часть {kind} ({KIND_NAMES.get(kind, '?')}): сейчас причёска номер {original}. Перебираю {what}; исходная вернётся.")
    mode = cal.load_mode(base)
    anims = executor.load_anims()
    shooter = cal.FaceShooter(client, key, anims, mode["mode"], os.path.join(folder, "_work"))
    shooter.prepare()
    cam, cam0 = cal.fit_face_camera(client, key, os.path.join(folder, "_work"), fill=0.24)
    kept, prev, same, errors, errs = [], None, 0, 0, []
    zero = {"eyebrow": 0, "eyes": 0, "mouth": 0}
    try:
        autoframe.set_cam(client, cam)
        client.set_blink(key, False)
        for hid in (ids if ids is not None else range(start, stop + 1)):
            f = os.path.join(folder, f"kind{kind}_{hid}.jpg")
            if skip_existing and os.path.exists(f):
                kept.append({"id": hid, "file": os.path.basename(f), "now": None})          # уже снято раньше
                continue
            try:
                set_hair(client, key, kind, hid)
                errors = 0
            except BridgeError as e:
                errors += 1
                errs.append(f"{hid}: {e}")
                if errors >= max_errors:
                    log(f"Команда отклонена {max_errors} раза подряд (последнее: {e}); останавливаюсь.")
                    break
                continue
            time.sleep(wait)
            _, g = shooter.shoot(zero, f)
            if ids is None and prev is not None and cal.face_delta(g, prev) < 0.1:
                same += 1
                if same >= same_run:
                    log(f"{same_run} одинаковых подряд, номера, похоже, кончились на {kept[-1]['id']}.")
                    break
                continue                                    # дубль: в лист не берём (номер не меняет картинку)
            same = 0
            prev = g
            kept.append({"id": hid, "file": os.path.basename(f), "now": hair_id(client, key, kind)})
            if len(kept) % 10 == 0:
                log(f"  снято {len(kept)} причёсок (номер {hid})")
    finally:
        try:
            set_hair(client, key, kind, original)
        except BridgeError as e:
            log(f"не удалось вернуть исходную причёску {original}: {e}; верните вручную: python -m tools.brain.hair set {kind} {original}")
        cal._restore(client, key, cam0)
    if not kept:
        raise SystemExit("ни один номер не дал картинку: " + ("; ".join(errs[:3]) or "проверьте Studio"))
    outs = _pages([(f"kind{kind} id {m['id']}", os.path.join(folder, m["file"])) for m in kept], cal.cal_dir(base), f"hair_sheet_kind{kind}")
    cal.save_json(os.path.join(folder, f"scan_kind{kind}.json"), {"kind": kind, "original": original, "kept": kept, "errors": errs[:20]})
    log("Листы причёсок: " + ", ".join(outs) + (" (по 48 штук на лист; для выбора лучше `hair rank`)" if len(outs) > 1 else ""))
    log(f"Исходная причёска части {kind}: номер {original} (возвращена). Поставить другую: python -m tools.brain.hair set {kind} <номер>")
    return kept


HAIR_CATALOG = os.path.join(shoot.ROOT, "character", "hair_catalog.json")
HAIRSTYLES = hairstate.HAIRSTYLES
KIND_CATEGORY = {0: "so_hair_b", 1: "so_hair_f", 2: "so_hair_s", 3: "so_hair_o"}    # соответствие частей и категорий; чёлка (1) подтверждена снимками


def catalog_names(path=None):
    """{категория: {номер: название}} из character/hair_catalog.json (пусто, если hair list ещё не запускали)."""
    d = cal.load_json(path or HAIR_CATALOG, {}) or {}
    return {c: {int(r["id"]): r.get("name") for r in rows} for c, rows in d.items()}


def chalist(client, flt="hair"):
    """Команда плагина 0.7.0. Со старым плагином (или с Studio, запущенной до пересборки) отвечает понятным сообщением."""
    try:
        return client.call("chalist", filter=flt)
    except BridgeError as e:
        raise SystemExit(f"команда chalist недоступна ({e}). Нужен плагин 0.7.0: закройте Studio полностью, выполните "
                         "powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\build-plugin.ps1 -Deploy, затем запустите Studio через Start-MO.bat")


def list_hair(client, base=None, log=print, catalog_path=None):
    """Список причёсок из игры (ChaListControl), вместе с модами. Нужен плагин 0.7.0 (команда chalist). Пишет hair_list.json."""
    rows = chalist(client, "hair")
    cats = {}
    for r in rows:
        cats.setdefault(r["category"], []).append(r)
    cal.save_json(os.path.join(cal.cal_dir(base), "hair_list.json"), rows)
    # компактный каталог в репозиторий: номера и названия четырёх частей причёски, чтобы позже выбирать образ (косплей и т. п.) без игры
    compact = {c: [{"id": r["id"], "name": r.get("name")} for r in sorted(rs, key=lambda r: r["id"])]
               for c, rs in cats.items() if c in KIND_CATEGORY.values()}
    catalog_path = catalog_path or HAIR_CATALOG
    cal.save_json(catalog_path, compact)
    log(f"Каталог номеров и названий для репозитория: {catalog_path}")
    for c, rs in cats.items():
        ids = sorted(r["id"] for r in rs)
        log(f"{c}: {len(rs)} шт., номера {ids[0]}..{ids[-1]}" + (f" (есть выше 1000: {sum(i >= 1000 for i in ids)}, из модов, вероятно)" if ids[-1] >= 1000 else ""))
    log(f"Полный список с названиями: {os.path.join(cal.cal_dir(base), 'hair_list.json')}")
    return cats


def current_parts(client, key):
    return {k: hair_id(client, key, k) for k in KIND_CATEGORY}


def preset_save(name, parts, path=None, note=None, log=print):
    """Сохраняет именованный образ: номера четырёх частей причёски (0 сзади, 1 чёлка, 2 бока, 3 дополнительная)."""
    path = path or HAIRSTYLES
    d = cal.load_json(path, {"presets": {}}) or {"presets": {}}
    d.setdefault("presets", {})[name] = {"parts": {str(k): int(v) for k, v in parts.items()}, **({"note": note} if note else {})}
    cal.save_json(path, d)
    names = catalog_names()
    shown = ", ".join(f"{KIND_NAMES[k]} {v}" + (f" ({names[KIND_CATEGORY[k]][v]})" if names.get(KIND_CATEGORY[k], {}).get(v) else "")
                      for k, v in sorted(parts.items()))
    log(f"Образ «{name}» сохранён: {shown}. Применить: python -m tools.brain.hair preset-apply --name {name}")


def preset_apply(client, name, path=None, log=print):
    d = (cal.load_json(path or HAIRSTYLES, {}) or {}).get("presets", {})
    if name not in d:
        raise SystemExit(f"образа «{name}» нет; есть: {', '.join(d) or 'ничего не сохранено'}")
    key = client.list_chars()[0]["key"]
    for k, v in sorted(d[name]["parts"].items(), key=lambda kv: int(kv[0])):
        set_hair(client, key, int(k), int(v))
    time.sleep(1.0)
    now = current_parts(client, key)
    bad = {k: (d[name]["parts"][str(k)], v) for k, v in now.items() if str(k) in d[name]["parts"] and int(d[name]["parts"][str(k)]) != v}
    log(f"Образ «{name}» применён." + (f" Не совпало (ожидалось, стало): {bad}" if bad else ""))
    return now


def preset_use(client, name, path=None, log=print):
    """Делает образ активным (запоминается в hairstyles.json) и ставит его. Дальше он ставится сам в начале съёмки и калибровки.
    name = none: снять активный образ (съёмка идёт с причёской, которая сейчас в сцене)."""
    path = path or HAIRSTYLES
    d = cal.load_json(path, {"presets": {}}) or {"presets": {}}
    if name.lower() == "none":
        d.pop("active", None)
        cal.save_json(path, d)
        log("Активный образ снят: съёмка будет идти с той причёской, что в сцене.")
        return None
    if name not in (d.get("presets") or {}):
        raise SystemExit(f"образа «{name}» нет; есть: {', '.join(d.get('presets') or {}) or 'ничего не сохранено'}")
    preset_apply(client, name, path=path, log=log)
    d["active"] = name
    cal.save_json(path, d)
    log(f"Образ «{name}» теперь активный: shoot, calibrate и faces ставят его сами при каждом запуске.")
    return name


def presets_list(path=None, log=print):
    full = cal.load_json(path or HAIRSTYLES, {}) or {}
    d = full.get("presets", {})
    names = catalog_names()
    for n, v in d.items():
        parts = ", ".join(f"{KIND_NAMES[int(k)]} {i}" + (f" ({names[KIND_CATEGORY[int(k)]][i]})" if names.get(KIND_CATEGORY[int(k)], {}).get(i) else "")
                          for k, i in sorted(v["parts"].items(), key=lambda kv: int(kv[0])))
        log(("* " if full.get("active") == n else "  ") + f"{n}: {parts}" + (f" - {v['note']}" if v.get("note") else ""))
    if not d:
        log("образов пока нет: python -m tools.brain.hair preset-save --name default (сохранит текущую причёску из игры)")
    return d


def probe(client, out_path=OUT, log=print):
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    key = chars[0]["key"]
    rep = {"chars": chars, "char_key": key, "introspect": {}, "types": {}, "members": {}}
    for path in (f"chactrl:{key}", f"char:{key}"):
        res = _try(client.introspect_path, path, filter="hair", limit=300)
        rep["introspect"][path] = res
        names = _names(res)
        log(f"{path} (фильтр hair): " + (", ".join(names[:40]) if names else json.dumps(res, ensure_ascii=False)[:300]))
    for flt in TYPE_FILTERS:
        res = _try(client.find_types, flt, limit=15)
        rep["types"][flt] = res
        log(f"типы «{flt}»: " + json.dumps(res, ensure_ascii=False)[:300])
    rep["introspect2"] = {}
    for tmpl, flt in INTROSPECT_PATHS:
        path = tmpl.format(k=key)
        res = _try(client.introspect_path, path, filter=flt, limit=200)
        rep["introspect2"][f"{path} [{flt}]"] = res
        names = _names(res)
        log(f"{path} [{flt}]: " + (", ".join(names[:30]) if names else json.dumps(res, ensure_ascii=False)[:200]))
    for tmpl in READ_PATHS:
        path = tmpl.format(k=key)
        res = _try(get_member, client, path)
        rep["members"][path] = res
        log(f"{path}: " + json.dumps(res, ensure_ascii=False)[:300])
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    log(f"\nПолный отчёт: {out_path} (пришлите его)")
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["probe", "scan", "set", "list", "rank", "top", "brows", "preset-save", "preset-apply", "presets", "use"])
    ap.add_argument("--name", default=None, help="для preset-save / preset-apply: имя образа (default, cosplay_... )")
    ap.add_argument("--note", default=None)
    ap.add_argument("--back", type=int, default=None, help="для preset-save: номер задней части (иначе берётся из игры)")
    ap.add_argument("--front", type=int, default=None)
    ap.add_argument("--side", type=int, default=None)
    ap.add_argument("--option", type=int, default=None)
    ap.add_argument("--top", type=int, default=30, help="для rank/top: сколько лучших показать")
    ap.add_argument("--limit", type=int, default=None, help="для rank: оценить не больше N причёсок за запуск")
    ap.add_argument("--brows", default="4,7", help="для rank: шаблоны бровей для проверки")
    ap.add_argument("--only-ids", default=None, help="для rank: только эти номера через запятую")
    ap.add_argument("--category", default=None, help="для scan: категория из `hair list` (например so_hair_f): снять все её номера, включая моды")
    ap.add_argument("--only-new", action="store_true", help="для scan: пропустить номера, снимки которых уже есть")
    ap.add_argument("nums", nargs="*", type=int, help="для set: часть и номер причёски")
    ap.add_argument("--kind", type=int, default=1)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--stop", type=int, default=80)
    ap.add_argument("--wait", type=float, default=1.0, help="для scan: пауза после смены причёски, с")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=37201)
    a = ap.parse_args(argv)
    if a.action == "top":
        report(a.kind, top=a.top)
        return 0
    if a.action == "presets":
        presets_list()
        return 0
    if a.action == "preset-save":
        if not a.name:
            raise SystemExit("preset-save: укажите имя: --name default")
        given = {0: a.back, 1: a.front, 2: a.side, 3: a.option}
        parts = {k: v for k, v in given.items() if v is not None}
        if len(parts) < 4:                                   # недостающие части читаем из игры
            try:
                with AniClient(a.host, a.port, timeout=90) as c:
                    cur = current_parts(c, c.list_chars()[0]["key"])
            except ConnectionRefusedError:
                raise SystemExit("Studio не отвечает: либо откройте её (тогда недостающие части возьмутся из игры), либо задайте все четыре: --back N --front N --side N --option N")
            parts = {**cur, **parts}
        preset_save(a.name, parts, note=a.note)
        return 0
    try:
        with AniClient(a.host, a.port, timeout=90) as c:
            if a.action == "probe":
                probe(c)
            elif a.action == "list":
                list_hair(c)
            elif a.action == "use":
                if not a.name:
                    raise SystemExit("use: укажите образ: --name default (или --name none, чтобы снять активный)")
                preset_use(c, a.name)
            elif a.action == "preset-apply":
                if not a.name:
                    raise SystemExit("preset-apply: укажите имя: --name default")
                preset_apply(c, a.name)
            elif a.action == "brows":
                if not a.only_ids:
                    raise SystemExit("brows: укажите причёски: brows --only-ids 7,59,56,3,0")
                brows(c, [int(x) for x in a.only_ids.split(",")], a.kind, wait=min(a.wait, 0.8) if a.wait == 1.0 else a.wait)
            elif a.action == "rank":
                rank(c, a.kind, a.category or "so_hair_f", wait=min(a.wait, 0.8) if a.wait == 1.0 else a.wait,
                     brows=tuple(int(x) for x in a.brows.split(",")),
                     only=[int(x) for x in a.only_ids.split(",")] if a.only_ids else None, limit=a.limit, top=a.top)
            elif a.action == "scan":
                ids = None
                if a.category:
                    rows = [r for r in chalist(c, a.category) if r["category"] == a.category]
                    if not rows:
                        raise SystemExit(f"категория {a.category} не найдена: выполните hair list и возьмите имя оттуда")
                    ids = sorted(r["id"] for r in rows)
                scan(c, a.kind, a.start, a.stop, wait=a.wait, ids=ids, skip_existing=a.only_new)
            else:
                if len(a.nums) != 2:
                    raise SystemExit("set: нужны часть и номер, например: set 1 12")
                key = c.list_chars()[0]["key"]
                set_hair(c, key, a.nums[0], a.nums[1])
                print(f"часть {a.nums[0]}: теперь номер {hair_id(c, key, a.nums[0])}")
    except ConnectionRefusedError:
        raise SystemExit("Studio не отвечает: откройте Studio через Start-MO.bat, загрузите Main и повторите.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
