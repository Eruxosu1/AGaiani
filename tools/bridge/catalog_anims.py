# -*- coding: utf-8 -*-
"""Каталог анимаций Studio: что можно подать в set_anim (группа, категория, номер, имя).

    python -m tools.bridge.catalog_anims
Пришлите renders\\anims\\anims.md. Полный список лежит рядом в anims.json (большой, присылать не нужно).
Имена в игре японские; в отчёте есть подборка по словам «стоя, ожидание, жест, рука, голова».
"""
import argparse
import json
import os
from collections import OrderedDict

from tools.bridge import protocol
from tools.bridge.client import AniClient, BridgeError

# корни слов: стоять, ожидание, idle, рука, махать, указать, думать, удивление, радость, говорить, поклон, голова
KEYWORDS = ["立", "待機", "アイドル", "idle", "stand", "手", "振", "指", "考", "驚", "喜", "話", "会話", "お辞儀", "首", "wave", "talk"]


def build_report(items):
    groups = OrderedDict()
    for it in items:
        groups.setdefault((it["group"], it["category"]), []).append(it)
    md = ["# Каталог анимаций Studio", "", f"Всего: {len(items)}",
          "(В каталоге есть откровенные анимации, например группа 1. Программа запускает только белый список character/anims.json.)", "",
          "## Группы и категории (первые 12 имён)"]
    for (g, c), lst in sorted(groups.items()):
        names = ", ".join(f"{i['no']}:{i['name']}" for i in lst[:12])
        md.append(f"- группа {g}, категория {c}: {len(lst)} шт.  {names}")
    md += ["", "## Подборка по словам (до 120)"]
    hits = [i for i in items if i.get("name") and any(k in i["name"].lower() for k in KEYWORDS)]
    for i in hits[:120]:
        md.append(f"- {i['group']} {i['category']} {i['no']}: {i['name']}")
    if len(hits) > 120:
        md.append(f"(ещё {len(hits) - 120} в anims.json)")
    return "\n".join(md) + "\n"


def run(client, out_dir):
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    try:
        items = client.list_anims(limit=20000)
    except BridgeError as e:
        text = f"# Каталог анимаций\n\nlist_anims не сработала: {e}\n\n"
        try:
            res = client.introspect("Studio.Info", filter="anim", limit=100)
            text += "Члены Studio.Info по слову anim:\n" + "\n".join(
                f"- {m['kind']} {m['name']} : {m['sig']}" for m in res.get("members", [])) + "\n"
        except BridgeError as e2:
            text += f"introspect Studio.Info тоже не сработал: {e2}\n"
        return text, []
    with open(os.path.join(out_dir, "anims.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    return build_report(items), items


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Каталог анимаций Studio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    ap.add_argument("--out", default=os.path.join("renders", "anims"))
    a = ap.parse_args()
    with AniClient(a.host, a.port, timeout=60) as c:
        text, _ = run(c, a.out)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "anims.md"), "w", encoding="utf-8") as f:
        f.write(text)
    print(text[:3000])
    print(f"Готово. Пришлите файл: {a.out}\\anims.md")
