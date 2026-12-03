# -*- coding: utf-8 -*-
"""Самоисследование API: программа сама спрашивает плагин, что в игре можно крутить, и пишет отчёт.

    python -m tools.bridge.probe_api --out renders/api_probe
Результат: по JSON на каждую тему (лицо, рот, взгляд, моргание, анимация, камера, съёмка) и summary.md.
Эти файлы читает человек или нейросеть, чтобы заполнить character/emotions.json и реализовать команды.
"""
import argparse
import json
import os

from tools.bridge import protocol
from tools.bridge.client import AniClient, BridgeError

TARGETS = ["ChaControl", "OCIChar", "ChaFileStatus", "Studio.Studio"]
TOPICS = {
    "eyebrow": "Eyebrow", "eyes": "Eyes", "mouth": "Mouth", "look": "Look", "blink": "Blink",
    "anim": "Anim", "camera": "Camera", "screenshot": "Screenshot", "state": "Status",
}


def probe(client, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    report = {"ping": client.ping(), "chars": client.list_chars(), "found": {}}
    for tgt in TARGETS:
        for topic, flt in TOPICS.items():
            try:
                r = client.introspect(tgt, filter=flt, limit=300)
            except BridgeError as e:
                report["found"][f"{tgt}/{topic}"] = {"error": str(e)}
                continue
            members = r.get("members", []) if isinstance(r, dict) else []
            report["found"][f"{tgt}/{topic}"] = {"count": len(members)}
            if members:
                with open(os.path.join(out_dir, f"{tgt}.{topic}.json"), "w", encoding="utf-8") as f:
                    json.dump(r, f, ensure_ascii=False, indent=1)
    lines = ["# Отчёт probe_api", "", f"Плагин: {report['ping']}", f"Персонажи: {report['chars']}", "",
             "| Тип / тема | Найдено членов |", "|---|---|"]
    for k, v in report["found"].items():
        lines.append(f"| {k} | {v.get('count', v.get('error'))} |")
    with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Исследовать API Studio через AniBridge")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=protocol.PORT)
    ap.add_argument("--out", default=os.path.join("renders", "api_probe"))
    a = ap.parse_args()
    with AniClient(a.host, a.port, log_path=os.path.join(a.out, "session.jsonl")) as c:
        rep = probe(c, a.out)
    print(f"Готово: {a.out}\\summary.md")
