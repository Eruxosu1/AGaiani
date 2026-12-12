# -*- coding: utf-8 -*-
"""Каталог выражений лица: полное сканирование сочетаний шаблонов, группировка по похожести, листы для выбора на глаз.

    python -m tools.brain.faces scan            # (Studio открыта) снять все сочетания глаз x рот x (несколько бровей), можно прерывать и продолжать
    python -m tools.brain.faces catalog         # (Studio не нужна) сгруппировать снятое по похожести, собрать листы catalog_*.jpg
    python -m tools.brain.faces look            # (Studio открыта) лист: взгляд (глаза, шея) и открытие рта 0..1
    python -m tools.brain.faces name happy_wink --eyebrow 0 --eyes 13 --mouth 2 [--look-eyes N --look-neck N --mouth-open 0.3]

Откуда берутся номера шаблонов: из parts_manifest.json (его даёт calibrate capture parts): номера, которые на самом деле
меняют картинку. Брови по умолчанию 0, 4, 7 (чёлка скрывает остальные), `--brows all` берёт все видимые.
Группировка не использует нейросеть: области глаз и рта находятся по тому, где картинка меняется от шаблонов, группы строятся
по самим пикселям (k-средних), подписи на листах эвристические (по доле тёмных пикселей) и латиницей.
"""
import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

from tools.bridge.client import AniClient, BridgeError
from tools.brain import calibrate as cal, executor, hairstate

SCAN_BROWS = [0, 4, 7]
LEVEL = 8                        # порог изменения яркости (как в calibrate.face_delta)


def scan_dir(base=None):
    return os.path.join(cal.cal_dir(base), "scan")


# ---------------------------------------------------------------- сканирование
def valid_ids(base=None):
    """Номера шаблонов, которые реально меняют картинку: по parts_manifest.json."""
    man = cal.load_json(os.path.join(cal.cal_dir(base), "parts_manifest.json"))
    if not man:
        raise SystemExit("нет parts_manifest.json: сначала python -m tools.brain.calibrate capture parts")
    ids = {p: [0] for p in cal.PARTS}
    for m in man:
        nz = [p for p in cal.PARTS if m.get(p)]
        if len(nz) == 1 and m[nz[0]] not in ids[nz[0]]:
            ids[nz[0]].append(m[nz[0]])
    return {p: sorted(v) for p, v in ids.items()}


def scan_jobs(ids, brows=None):
    brows = SCAN_BROWS if brows is None else brows
    brows = [b for b in brows if b in ids["eyebrow"]] or [0]
    jobs = [{"id": "base", "eyebrow": 0, "eyes": 0, "mouth": 0}]
    for b in brows:
        for e in ids["eyes"]:
            for m in ids["mouth"]:
                jobs.append({"id": f"s_{b}_{e}_{m}", "eyebrow": b, "eyes": e, "mouth": m})
    return jobs


def cmd_scan(client, char=None, brows=None, redo=False, base=None, log=print):
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    char = char if char is not None else chars[0]["key"]
    ids = valid_ids(base)
    jobs = scan_jobs(ids, ids["eyebrow"] if brows == "all" else brows)
    folder = scan_dir(base)
    done = sum(os.path.exists(os.path.join(folder, j["id"] + ".jpg")) for j in jobs)
    log(f"Сочетаний: {len(jobs) - 1} (глаз {len(ids['eyes'])}, рот {len(ids['mouth'])}), уже снято {max(0, done - (1 if done else 0))}; "
        f"примерно {max(1, int((len(jobs) - done) * 1.3 / 60))} мин. Можно прервать (Ctrl+C) и запустить снова: снятое не повторяется.")
    mode = cal.load_mode(base)
    shooter = cal.FaceShooter(client, char, executor.load_anims(), mode["mode"], os.path.join(folder, "_work"))
    log(f"Режим съёмки: {mode['mode']}")
    shooter.prepare()
    man = cal.capture(client, char, jobs, folder, redo=redo, log=log, shooter=shooter)
    cal.save_json(os.path.join(folder, "scan_manifest.json"), man)
    try:
        client.set_anim(char, *executor.resolve_clip(executor.load_anims(), "idle")["anim"])
    except BridgeError:
        pass
    log(f"Готово: {folder}. Дальше (Studio не нужна): python -m tools.brain.faces catalog")
    return man


# ---------------------------------------------------------------- признаки и группы
def region_box(base_g, imgs, pad=3, lo=0.5, hi=99.5):
    """Прямоугольник, где шаблоны меняют картинку (с отсечением редких выбросов). None, если ничего не меняется."""
    m = np.zeros(base_g.shape, bool)
    for g in imgs:
        m |= np.abs(g - base_g) > LEVEL
    ys, xs = np.where(m)
    if len(xs) < 4:
        return None
    h, w = base_g.shape
    x0, x1 = np.percentile(xs, [lo, hi])
    y0, y1 = np.percentile(ys, [lo, hi])
    return (max(0, int(x0) - pad), max(0, int(y0) - pad), min(w, int(x1) + pad + 1), min(h, int(y1) + pad + 1))


def _crop(g, box):
    x0, y0, x1, y1 = box
    return g[y0:y1, x0:x1]


def change_mask(base_g, imgs):
    """Пиксели, которые хотя бы один шаблон меняет: постоянные тёмные части (чёлка, волосы у щёк) в признаки не попадают."""
    m = np.zeros(base_g.shape, bool)
    for g in imgs:
        m |= np.abs(g - base_g) > LEVEL
    return m


def dark_frac(g, box, thr, mask=None):
    c = _crop(g, box)
    if mask is None:
        return float((c < thr).mean()) if c.size else 0.0
    mm = _crop(mask, box)
    return float(((c < thr) & mm).sum() / max(1, mm.sum()))


def eye_features(g, base_g, box, mask=None, thr=100):
    """Тёмное (радужка, ресницы) в левой и правой половине области глаз относительно нейтрального лица, только по меняющимся
    пикселям. Проверено на живых снимках: закрыт 0.3-0.5, прищур около 0.8, открыт 1.0, широко 1.1 и больше."""
    x0, y0, x1, y1 = box
    xm = (x0 + x1) // 2
    out = {}
    for side, b in (("L", (x0, y0, xm, y1)), ("R", (xm, y0, x1, y1))):
        out[side] = round(dark_frac(g, b, thr, mask) / (dark_frac(base_g, b, thr, mask) + 1e-3), 2)
    return out


def normalize_eye_feats(feats, min_range=0.15):
    """Добавляет к признакам oL, oR: степень открытия 0 (самый закрытый шаблон сцены) .. 1 (нейтральный). Абсолютные пороги плохо
    переносятся между снимками (проверено: на живом скане прищур выглядел как «закрыт + прищур»), а самый закрытый шаблон в
    наборе есть всегда. Если разброс слишком мал, берутся исходные отношения."""
    for side in ("L", "R"):
        lo = min(min(f[side] for f in feats.values()), 1.0)
        for f in feats.values():
            f["o" + side] = round((f[side] - lo) / (1.0 - lo), 2) if (1.0 - lo) >= min_range else f[side]
    return feats


def eye_label(f):
    """closed / wink L|R / closed + half / half / wide / open. Если есть oL, oR (степень открытия по сцене), решает она."""
    l, r = f.get("oL", f["L"]), f.get("oR", f["R"])
    closed_t, open_t = (0.3, 0.9) if "oL" in f else (0.6, 0.95)
    if l < closed_t and r < closed_t:
        return "closed"
    if l < closed_t:
        return "wink L" if r >= open_t else "closed L + half R"
    if r < closed_t:
        return "wink R" if l >= open_t else "closed R + half L"
    if f["L"] > 1.07 and f["R"] > 1.07:
        return "wide"
    if l < open_t and r < open_t:
        return "half"
    return "open"


def mouth_features(g, base_g, box, mask=None, thr=105):
    return {"dark": round(dark_frac(g, box, thr, mask), 3), "changed": round(cal.face_delta(_crop(g, box), _crop(base_g, box)), 1)}


def mouth_label(f):
    """По размеру изменения относительно нейтрального рта (тёмная доля рта на этих снимках различает плохо: волосы у щёк)."""
    c = f["changed"]
    if c < 1.0:
        return "same"
    if c < 5.5:
        return "subtle"
    if c < 10.0:
        return "small"
    if c < 18.0:
        return "medium"
    return "large"


def kmeans(X, k, iters=40):
    """Детерминированные k-средних: начальные центры по самой дальней точке, начиная с первой строки."""
    n = len(X)
    k = max(1, min(k, n))
    cent = [X[0]]
    for _ in range(1, k):
        d = np.min([((X - c) ** 2).sum(1) for c in cent], axis=0)
        cent.append(X[int(d.argmax())])
    C = np.array(cent)
    lab = np.zeros(n, int)
    for _ in range(iters):
        lab = ((X[:, None, :] - C[None]) ** 2).sum(2).argmin(1)
        newC = np.array([X[lab == j].mean(0) if (lab == j).any() else C[j] for j in range(k)])
        if np.allclose(newC, C):
            break
        C = newC
    lab = ((X[:, None, :] - C[None]) ** 2).sum(2).argmin(1)
    return lab, C


def _patch(g, box, size):
    im = Image.fromarray(np.clip(_crop(g, box), 0, 255).astype(np.uint8)).resize(size, Image.BILINEAR)
    return np.asarray(im, dtype=np.float32).ravel() / 255.0


def cluster_part(ids, grays, base_g, box, k, labeler, featurer, patch_size, mask=None, post=None):
    """ids: номера шаблонов; grays: id -> серая картинка. Возвращает (признаки, группы)."""
    feats = {i: featurer(grays[i], base_g, box, mask) for i in ids}
    if post:
        post(feats)
    X = np.array([_patch(grays[i], box, patch_size) for i in ids])
    lab, C = kmeans(X, k)
    clusters = []
    for j in range(int(lab.max()) + 1):
        members = [ids[t] for t in range(len(ids)) if lab[t] == j]
        if not members:
            continue
        idx = [t for t in range(len(ids)) if lab[t] == j]
        medoid = ids[idx[int(((X[idx] - C[j]) ** 2).sum(1).argmin())]]
        labels = [labeler(feats[m]) for m in members]
        clusters.append({"id": len(clusters), "label": max(set(labels), key=labels.count), "members": members, "medoid": medoid})
    return feats, clusters


def _grid(tiles, labels, cols, side, bg=(235, 235, 235)):
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * side, rows * (side + 14)), bg)
    d = ImageDraw.Draw(sheet)
    for k, (t, lab) in enumerate(zip(tiles, labels)):
        x, y = (k % cols) * side, (k // cols) * (side + 14)
        d.text((x + 3, y + 1), lab, fill=(0, 0, 0))
        if t is not None:
            sheet.paste(t.convert("RGB").resize((side, side)), (x, y + 14))
    return sheet


def catalog(base=None, k_eyes=7, k_mouth=8, log=print):
    """Группирует снятые сочетания по похожести и собирает листы. Studio не нужна."""
    folder = scan_dir(base)
    man = cal.load_json(os.path.join(folder, "scan_manifest.json"))
    if not man:
        raise SystemExit("нет scan_manifest.json: сначала python -m tools.brain.faces scan")
    have = {m["id"]: m for m in man if os.path.exists(os.path.join(folder, m["file"]))}
    if "base" not in have:
        raise SystemExit("нет снимка base: повторите scan")

    def img(i):
        return Image.open(os.path.join(folder, have[i]["file"])).convert("RGB")

    def gray(i):
        return cal.gray_small(os.path.join(folder, have[i]["file"]), 128)

    base_g = gray("base")
    eyes_ids = sorted({m["eyes"] for m in have.values() if m["eyebrow"] == 0 and m["mouth"] == 0 and m["eyes"] and f"s_0_{m['eyes']}_0" in have})
    mouth_ids = sorted({m["mouth"] for m in have.values() if m["eyebrow"] == 0 and m["eyes"] == 0 and m["mouth"] and f"s_0_0_{m['mouth']}" in have})
    if not eyes_ids or not mouth_ids:
        raise SystemExit("мало снимков: scan не дошёл даже до одиночных шаблонов глаз и рта")
    eg = {e: gray(f"s_0_{e}_0") for e in eyes_ids}
    mg = {m: gray(f"s_0_0_{m}") for m in mouth_ids}
    eb = region_box(base_g, list(eg.values()))
    mb = region_box(base_g, list(mg.values()))
    if eb is None or mb is None:
        raise SystemExit("шаблоны не меняют картинку: проверьте снимки в " + folder)
    ef, ec = cluster_part(eyes_ids, eg, base_g, eb, k_eyes, eye_label, eye_features, (32, 12), change_mask(base_g, list(eg.values())),
                        post=normalize_eye_feats)
    mf, mc = cluster_part(mouth_ids, mg, base_g, mb, k_mouth, mouth_label, mouth_features, (24, 16), change_mask(base_g, list(mg.values())))
    brows = sorted({m["eyebrow"] for m in have.values()})
    out = {"regions": {"eyes": eb, "mouth": mb}, "eyes": {"features": ef, "clusters": ec},
           "mouth": {"features": mf, "clusters": mc}, "brows": brows, "scanned": len(have) - 1}
    cal.save_json(os.path.join(folder, "catalog.json"), out)

    def combo(b, e, m):
        return have.get(f"s_{b}_{e}_{m}")

    # общий обзор: строки = группы глаз, столбцы = группы рта, в клетке сочетание их типичных представителей
    side, lab_w = 150, 130
    ov = Image.new("RGB", (lab_w + len(mc) * side, 16 + len(ec) * side), (235, 235, 235))
    d = ImageDraw.Draw(ov)
    d.text((3, 3), "eyes \\ mouth", fill=(0, 0, 0))
    for ci, c in enumerate(mc):
        d.text((lab_w + ci * side + 3, 3), f"m{c['id']} {c['label']} ({len(c['members'])})", fill=(0, 0, 0))
    for ri, r in enumerate(ec):
        y = 16 + ri * side
        d.text((3, y + 4), f"e{r['id']} {r['label']} ({len(r['members'])})", fill=(0, 0, 0))
        d.text((3, y + 18), "eyes " + ",".join(str(m) for m in r["members"][:6]), fill=(90, 90, 90))
        for ci, c in enumerate(mc):
            m = combo(0, r["medoid"], c["medoid"])
            if m:
                ov.paste(img(m["id"]).resize((side, side)), (lab_w + ci * side, y))
                d.text((lab_w + ci * side + 3, y + 2), f"0/{r['medoid']}/{c['medoid']}", fill=(0, 0, 0))
    path = os.path.join(cal.cal_dir(base), "catalog_overview.jpg")
    ov.save(path, quality=88)
    log(f"Обзор (пришлите): {path}")

    def part_sheet(clusters, ids_to_file, box, name, per_row=12, side=96):
        rows = []
        for c in clusters:
            for t in range(0, len(c["members"]), per_row):
                rows.append((c, c["members"][t:t + per_row], t == 0))
        sheet = Image.new("RGB", (per_row * side + 120, len(rows) * (side + 12)), (235, 235, 235))
        d = ImageDraw.Draw(sheet)
        pad = 6
        x0, y0, x1, y1 = box
        crop_box = (max(0, x0 - pad) * 4, max(0, y0 - pad) * 4, (x1 + pad) * 4, (y1 + pad) * 4)       # 128 -> 512
        for r, (c, members, first) in enumerate(rows):
            y = r * (side + 12)
            if first:
                d.text((4, y + 4), f"{name[0]}{c['id']} {c['label']}", fill=(0, 0, 0))
            for t, mem in enumerate(members):
                f = ids_to_file(mem)
                if f in have:
                    im = img(f).crop(crop_box)
                    sheet.paste(im.resize((side, int(side * im.height / max(1, im.width)))), (120 + t * side, y + 12))
                d.text((120 + t * side + 2, y), str(mem), fill=(0, 0, 0))
        return sheet

    part_sheet(ec, lambda e: f"s_0_{e}_0", eb, "eyes").save(os.path.join(cal.cal_dir(base), "catalog_eyes.jpg"), quality=88)
    part_sheet(mc, lambda m: f"s_0_0_{m}", mb, "mouth").save(os.path.join(cal.cal_dir(base), "catalog_mouth.jpg"), quality=88)
    log(f"Группы глаз ({len(ec)}): " + "; ".join(f"e{c['id']} {c['label']}: {c['members']}" for c in ec))
    log(f"Группы рта ({len(mc)}): " + "; ".join(f"m{c['id']} {c['label']}: {c['members']}" for c in mc))
    if len(brows) > 1:
        tl = [img(f"s_{b}_0_0") if f"s_{b}_0_0" in have else None for b in brows]
        _grid(tl, [f"brow {b}" for b in brows], min(len(brows), 6), 170).save(os.path.join(cal.cal_dir(base), "catalog_brows.jpg"), quality=88)
    return out


# ---------------------------------------------------------------- взгляд и открытие рта
LOOK_RANGE = 8
OPEN_VALUES = [0.25, 0.5, 0.75, 1.0]


def look_jobs(n=LOOK_RANGE):
    z = {"eyebrow": 0, "eyes": 0, "mouth": 0}
    jobs = [{"id": "base", **z}]
    jobs += [{"id": f"look_eyes_{k}", **z, "look_eyes": k} for k in range(n)]
    jobs += [{"id": f"look_neck_{k}", **z, "look_neck": k} for k in range(n)]
    jobs += [{"id": f"open_{v}", **z, "mouth_open": v} for v in OPEN_VALUES]
    return jobs


def cmd_look(client, char=None, base=None, log=print):
    chars = client.list_chars()
    if not chars:
        raise SystemExit("В сцене Studio нет персонажей: загрузите Main.")
    char = char if char is not None else chars[0]["key"]
    folder = os.path.join(cal.cal_dir(base), "look")
    mode = cal.load_mode(base)
    shooter = cal.FaceShooter(client, char, executor.load_anims(), mode["mode"], os.path.join(folder, "_work"))
    shooter.prepare()
    jobs = look_jobs()
    try:
        man = cal.capture(client, char, jobs, folder, redo=True, log=log, shooter=shooter)
    except BridgeError as e:
        raise SystemExit(f"игра отклонила команду взгляда или рта: {e}")
    finally:
        try:
            cal.apply_extras(client, char, {})                    # вернуть взгляд и рот
            client.set_anim(char, *executor.resolve_clip(executor.load_anims(), "idle")["anim"])
        except BridgeError:
            pass
    tiles = [Image.open(os.path.join(folder, m["file"])) for m in man]
    labels = [m["id"].replace("look_", "").replace("_", " ") for m in man]
    out = os.path.join(cal.cal_dir(base), "look_sheet.jpg")
    _grid(tiles, labels, 8, 160).save(out, quality=88)
    log(f"Лист взгляда и открытия рта (пришлите): {out}")
    log("Подписи: «eyes N» номер шаблона взгляда глаз, «neck N» поворота головы, «open V» открытие рта поверх шаблона.")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["scan", "catalog", "look", "name"])
    ap.add_argument("emotion", nargs="?", help="для name: имя выражения")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=37201)
    ap.add_argument("--char", type=int, default=None)
    ap.add_argument("--brows", default=None, help="для scan: номера бровей через запятую или all (по умолчанию 0,4,7)")
    ap.add_argument("--redo", action="store_true")
    ap.add_argument("--eyebrow", type=int, default=0)
    ap.add_argument("--eyes", type=int, default=0)
    ap.add_argument("--mouth", type=int, default=0)
    ap.add_argument("--look-eyes", type=int, default=None)
    ap.add_argument("--look-neck", type=int, default=None)
    ap.add_argument("--mouth-open", type=float, default=None)
    ap.add_argument("--k-eyes", type=int, default=7)
    ap.add_argument("--k-mouth", type=int, default=8)
    a = ap.parse_args(argv)
    if a.action == "catalog":
        catalog(k_eyes=a.k_eyes, k_mouth=a.k_mouth)
        return 0
    if a.action == "name":
        if not a.emotion:
            ap.error("name: нужно имя, например: name happy_wink --eyes 13 --mouth 2")
        cal.cmd_set(a.emotion, a.eyebrow, a.eyes, a.mouth, look_eyes=a.look_eyes, look_neck=a.look_neck, mouth_open=a.mouth_open)
        return 0
    try:
        with AniClient(a.host, a.port, timeout=90) as c:
            hairstate.ensure_active(c)
            if a.action == "scan":
                brows = "all" if a.brows == "all" else ([int(x) for x in a.brows.split(",")] if a.brows else None)
                cmd_scan(c, a.char, brows, a.redo)
            else:
                cmd_look(c, a.char)
    except ConnectionRefusedError:
        raise SystemExit("Studio не отвечает: откройте Studio через Start-MO.bat, загрузите Main и повторите.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
