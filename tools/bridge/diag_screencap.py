# -*- coding: utf-8 -*-
"""Диагностика Screenshot Manager (даёт прозрачный фон, режим Composite) и пробы прозрачности собственным методом.

    python -m tools.bridge.diag_screencap
Пришлите renders\\diag_screencap\\screencap.md (и screencap_members.md рядом).
"""
import argparse
import os

from tools.bridge import protocol
from tools.bridge.client import AniClient, BridgeError

KEYWORDS = ("capture", "screenshot", "render", "take", "write", "encode", "alpha", "resolution", "rate", "upscal", "downscal", "hotkey", "key")


def run(client, out_dir):
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    md = ["# Диагностика Screenshot Manager", ""]
    members_md = []

    md.append("## Найденные типы")
    cands = []
    for flt in ("ScreenshotManager", "Screencap", "VideoExport"):
        try:
            res = client.find_types(flt, limit=60)
        except BridgeError as e:
            md.append(f"- {flt}: ошибка {e}")
            continue
        md.append(f"### {flt}: {len(res)}")
        for t in res:
            md.append(f"- {t['name']}  [{t['assembly']}]")
            if t["name"].endswith("ScreenshotManager") and t["name"] not in cands:
                cands.append(t["name"])
    md.append("")

    for name in cands:
        md.append(f"## {name}")
        try:
            res = client.introspect_path(f"plugin:{name}", limit=800)
        except BridgeError as e:
            md.append(f"экземпляр не найден: {e}")
            try:
                res = client.introspect(name, limit=800)
                md.append("(показаны члены самого типа)")
            except BridgeError as e2:
                md.append(f"тип не прочитан: {e2}")
                continue
        mem = res.get("members", [])
        members_md.append(f"## {name}")
        members_md += [f"- {m['kind']} {m['name']} : {m['sig']}  [{m.get('declaring')}]" for m in mem]
        md.append("Методы и поля по теме съёмки:")
        for m in mem:
            low = m["name"].lower()
            if any(k in low for k in KEYWORDS) or "ConfigEntry" in m["sig"]:
                md.append(f"- {m['kind']} {m['name']} : {m['sig']}")
        md.append("")
        md.append("Текущие значения настроек (ConfigEntry):")
        for m in mem:
            if "ConfigEntry" in m["sig"] and m["kind"] in ("field", "property"):
                try:
                    v = client.call("get_member", path=f"plugin:{name}|{m['name']}.Value")
                except BridgeError as e:
                    v = f"ошибка: {e}"
                md.append(f"- {m['name']} = {v}")
        md.append("")

    # проба: прозрачность собственным методом при modeARGB=true
    md.append("## Проба прозрачности: CreatePngScreen с modeARGB=true")
    try:
        from tools.bridge.selftest import alpha_stats
        old = client.call("get_member", path="studio:gameScreenShot.modeARGB")
        client.call("set_member", path="studio:gameScreenShot.modeARGB", value=True)
        try:
            p = os.path.join(out_dir, "argb_try.png")
            client.render_frame(p, 540, 960, alpha=True)
            md.append(f"- результат: {alpha_stats(p)}")
        finally:
            client.call("set_member", path="studio:gameScreenShot.modeARGB", value=bool(old))
    except Exception as e:
        md.append(f"- ошибка: {e}")
    return "\n".join(md) + "\n", "\n".join(members_md) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Диагностика Screenshot Manager")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    ap.add_argument("--out", default=os.path.join("renders", "diag_screencap"))
    a = ap.parse_args()
    with AniClient(a.host, a.port, timeout=90, log_path=os.path.join(a.out, "session.jsonl")) as c:
        text, members = run(c, a.out)
    with open(os.path.join(a.out, "screencap.md"), "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.path.join(a.out, "screencap_members.md"), "w", encoding="utf-8") as f:
        f.write(members)
    print(text)
    print(f"Готово. Пришлите файл: {a.out}\\screencap.md")
