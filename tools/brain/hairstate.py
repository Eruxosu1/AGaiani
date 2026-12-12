# -*- coding: utf-8 -*-
"""Активный образ причёски. Причёска, поставленная через ChangeHair, живёт только в открытой сцене Studio: после перезапуска
Studio возвращается причёска карточки. Чтобы все клипы и калибровки снимались с одной и той же причёской, образ из
character/hairstyles.json, помеченный активным (`hair use --name ...`), автоматически ставится в начале съёмки
(shoot, calibrate capture/verify/diagnose, faces scan/look). Если активного образа нет, ничего не происходит."""
import json
import os
import time

from tools.bridge.client import BridgeError

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HAIRSTYLES = os.path.join(ROOT, "character", "hairstyles.json")


def load(path=None):
    try:
        with open(path or HAIRSTYLES, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def active_parts(path=None):
    """(имя, {часть: номер}) активного образа или (None, None)."""
    d = load(path)
    name = d.get("active")
    p = (d.get("presets") or {}).get(name) if name else None
    if not p:
        return None, None
    return name, {int(k): int(v) for k, v in p["parts"].items()}


def _parts_now(client, key, kinds):
    return {k: client.call("get_member", path=f"chactrl:{key}.chaFile.custom.hair.parts[{k}].id") for k in kinds}


def ensure_active(client, path=None, log=print, wait=1.5):
    """Ставит активный образ, если части в сцене отличаются. Возвращает имя образа или None. Сбой не прерывает работу,
    но сообщается явно (клипы получились бы с другой причёской)."""
    name, parts = active_parts(path)
    if not name:
        return None
    try:
        chars = client.list_chars()
        if not chars:
            return None
        key = chars[0]["key"]
        cur = _parts_now(client, key, parts)
        diff = {k: v for k, v in parts.items() if cur.get(k) != v}
        if not diff:
            return name
        for k, v in sorted(diff.items()):
            client.call("invoke", path=f"chactrl:{key}", method="ChangeHair", args=[k, v, True])
        time.sleep(wait)
        after = _parts_now(client, key, diff)
        bad = {k: (diff[k], after.get(k)) for k in diff if after.get(k) != diff[k]}
        if bad:
            log(f"ВНИМАНИЕ: образ «{name}» применился не полностью (ожидалось, стало): {bad}")
        else:
            log(f"Причёска: образ «{name}» применён (части {sorted(diff)}).")
    except BridgeError as e:
        log(f"ВНИМАНИЕ: не удалось применить образ «{name}»: {e}. Съёмка продолжится с текущей причёской.")
    return name
