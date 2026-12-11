# -*- coding: utf-8 -*-
"""Причёска персонажа в Studio: разведка. Проверяет через уже имеющиеся команды плагина (introspect_path, find_types, get_member),
какие члены и методы для причёски есть в этой версии игры. Ничего не меняет в сцене.

    python -m tools.brain.hair probe          # (Studio открыта, Main в сцене) пишет renders/calibration/hair_probe.json
    python -m tools.brain.hair scan --kind 1  # перебрать номера причёски части 1 (по HairKind: 0 сзади, 1 чёлка, 2 бока, 3 дополнительная),
                                              # снять каждую, собрать лист hair_sheet_kind1.jpg; исходная причёска возвращается
    python -m tools.brain.hair set 1 12       # поставить части 1 причёску номер 12 (ChangeHair(kind, id, true))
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
from tools.brain import autoframe, calibrate as cal, executor, shoot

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
    side = 150
    cols = 8
    rows = (len(kept) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * side, rows * (side + 14)), (235, 235, 235))
    d = ImageDraw.Draw(sheet)
    for k, m in enumerate(kept):
        x, y = (k % cols) * side, (k // cols) * (side + 14)
        d.text((x + 3, y + 1), f"kind{kind} id {m['id']}", fill=(0, 0, 0))
        sheet.paste(Image.open(os.path.join(folder, m["file"])).convert("RGB").resize((side, side)), (x, y + 14))
    out = os.path.join(cal.cal_dir(base), f"hair_sheet_kind{kind}.jpg")
    sheet.save(out, quality=88)
    cal.save_json(os.path.join(folder, f"scan_kind{kind}.json"), {"kind": kind, "original": original, "kept": kept, "errors": errs[:20]})
    log(f"Лист причёсок (пришлите): {out}")
    log(f"Исходная причёска части {kind}: номер {original} (возвращена). Поставить другую: python -m tools.brain.hair set {kind} <номер>")
    return kept


def chalist(client, flt="hair"):
    """Команда плагина 0.7.0. Со старым плагином (или с Studio, запущенной до пересборки) отвечает понятным сообщением."""
    try:
        return client.call("chalist", filter=flt)
    except BridgeError as e:
        raise SystemExit(f"команда chalist недоступна ({e}). Нужен плагин 0.7.0: закройте Studio полностью, выполните "
                         "powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\build-plugin.ps1 -Deploy, затем запустите Studio через Start-MO.bat")


def list_hair(client, base=None, log=print):
    """Список причёсок из игры (ChaListControl), вместе с модами. Нужен плагин 0.7.0 (команда chalist). Пишет hair_list.json."""
    rows = chalist(client, "hair")
    cats = {}
    for r in rows:
        cats.setdefault(r["category"], []).append(r)
    cal.save_json(os.path.join(cal.cal_dir(base), "hair_list.json"), rows)
    for c, rs in cats.items():
        ids = sorted(r["id"] for r in rs)
        log(f"{c}: {len(rs)} шт., номера {ids[0]}..{ids[-1]}" + (f" (есть выше 1000: {sum(i >= 1000 for i in ids)}, из модов, вероятно)" if ids[-1] >= 1000 else ""))
    log(f"Полный список с названиями: {os.path.join(cal.cal_dir(base), 'hair_list.json')}")
    return cats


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
    ap.add_argument("action", choices=["probe", "scan", "set", "list"])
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
    try:
        with AniClient(a.host, a.port, timeout=90) as c:
            if a.action == "probe":
                probe(c)
            elif a.action == "list":
                list_hair(c)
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
