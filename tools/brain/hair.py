# -*- coding: utf-8 -*-
"""Причёска персонажа в Studio: разведка. Проверяет через уже имеющиеся команды плагина (introspect_path, find_types, get_member),
какие члены и методы для причёски есть в этой версии игры. Ничего не меняет в сцене.

    python -m tools.brain.hair probe          # (Studio открыта, Main в сцене) пишет renders/calibration/hair_probe.json

Результат нужен, чтобы следующим шагом написать смену причёски и цвета (через invoke/set_member, без пересборки DLL, если
методы окажутся доступны). Пришлите вывод в консоль и файл hair_probe.json.
"""
import argparse
import json
import os
import sys

from tools.bridge.client import AniClient, BridgeError
from tools.brain import shoot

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
    ap.add_argument("action", choices=["probe"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=37201)
    a = ap.parse_args(argv)
    try:
        with AniClient(a.host, a.port, timeout=90) as c:
            probe(c)
    except ConnectionRefusedError:
        raise SystemExit("Studio не отвечает: откройте Studio через Start-MO.bat, загрузите Main и повторите.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
