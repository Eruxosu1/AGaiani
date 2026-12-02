#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
compose_short.py: наложить клип Ани (WebM с прозрачностью) на видео, например на промо-ролик ANIMAGROSS.

Клип берётся из библиотеки по имени (renders/library/<персонаж>/<имя>/clip.webm) или по прямому пути.
Если клип короче ролика, он зацикливается. Звук ролика сохраняется. Итог: MP4 (H.264, yuv420p).

Запуск (из корня проекта):
    python tools/clip/compose_short.py promo.mp4 --clip idle --out renders/first_short.mp4
    python tools/clip/compose_short.py promo.mp4 --clip wave --pos bl --width 600 --start 1.5 --fade 0.4 --out renders/s.mp4
    python tools/clip/compose_short.py promo.mp4 --clip idle --out renders/s.mp4 --dry-run   (только показать команду ffmpeg)

Важно: прозрачный WebM нужно читать декодером libvpx-vp9 (ключ -c:v libvpx-vp9 перед входом), иначе
ffmpeg теряет альфа-канал и вместо прозрачности получается чёрный фон. Скрипт это делает сам.
"""
import argparse
import os
import shlex
import shutil
import subprocess

# позиции: x и y выражения overlay (W,H: размер ролика; w,h: размер Ани; M: отступ)
POSITIONS = {
    "br": ("W-w-{m}", "H-h-{m}"),
    "bl": ("{m}", "H-h-{m}"),
    "bc": ("(W-w)/2", "H-h-{m}"),
    "tr": ("W-w-{m}", "{m}"),
    "tl": ("{m}", "{m}"),
    "c": ("(W-w)/2", "(H-h)/2"),
}


def resolve_clip(clip, library, character):
    """Имя клипа из библиотеки или путь к .webm -> существующий путь к файлу."""
    if os.path.isfile(clip):
        return clip
    p = os.path.join(library, character, clip, "clip.webm")
    if os.path.isfile(p):
        return p
    raise SystemExit(f"Клип не найден: {clip} (искал файл {clip} и {p}). "
                     f"Соберите его: python tools/clip/build_clip.py <кадры> --name {clip}")


def build_cmd(ffmpeg, bg, clip_path, out, width=540, pos="br", margin=40, start=0.0, fade=0.0,
              crf=20, audio=True):
    """Собирает команду ffmpeg (список аргументов)."""
    if pos not in POSITIONS:
        raise ValueError(f"pos должен быть одним из: {', '.join(POSITIONS)}")
    if width < 16:
        raise ValueError("width слишком мал")
    x, y = (e.format(m=int(margin)) for e in POSITIONS[pos])
    width -= width % 2  # чётная ширина нужна H.264
    chain = f"[1:v]scale={width}:-2,format=yuva420p"
    if start > 0:
        chain += f",setpts=PTS+{start}/TB"
    if fade > 0:
        chain += f",fade=t=in:st={start}:d={fade}:alpha=1"
    chain += "[ani]"
    enable = f":enable='gte(t,{start})'" if start > 0 else ""
    chain += f";[0:v][ani]overlay={x}:{y}:shortest=1{enable},format=yuv420p[v]"
    cmd = [ffmpeg, "-y", "-i", bg, "-stream_loop", "-1", "-c:v", "libvpx-vp9", "-i", clip_path,
           "-filter_complex", chain, "-map", "[v]"]
    if audio:
        cmd += ["-map", "0:a?", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-c:v", "libx264", "-crf", str(crf), "-preset", "medium", "-movflags", "+faststart", "-shortest", out]
    return cmd


def main():
    ap = argparse.ArgumentParser(description="Наложить клип Ани (WebM с альфой) на видео")
    ap.add_argument("bg", help="видео, на которое накладываем (промо-ролик)")
    ap.add_argument("--clip", required=True, help="имя клипа из библиотеки (idle, wave...) или путь к .webm")
    ap.add_argument("--out", required=True, help="итоговый .mp4")
    ap.add_argument("--width", type=int, default=540, help="ширина Ани в пикселях (по умолчанию 540)")
    ap.add_argument("--pos", default="br", choices=list(POSITIONS), help="br, bl, bc, tr, tl, c")
    ap.add_argument("--margin", type=int, default=40, help="отступ от края, px")
    ap.add_argument("--start", type=float, default=0.0, help="через сколько секунд Ани появляется")
    ap.add_argument("--fade", type=float, default=0.0, help="плавное появление, секунд")
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--no-audio", action="store_true", help="не переносить звук ролика")
    ap.add_argument("--library", default=os.path.join("renders", "library"))
    ap.add_argument("--character", default="ani_main")
    ap.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"))
    ap.add_argument("--dry-run", action="store_true", help="только показать команду")
    a = ap.parse_args()

    if not os.path.isfile(a.bg):
        raise SystemExit(f"Видео не найдено: {a.bg}")
    clip_path = resolve_clip(a.clip, a.library, a.character)
    cmd = build_cmd(a.ffmpeg, a.bg, clip_path, a.out, a.width, a.pos, a.margin, a.start, a.fade,
                    a.crf, not a.no_audio)
    if a.dry_run:
        print(" ".join(shlex.quote(c) if " " in c else c for c in cmd))
        return
    if not shutil.which(a.ffmpeg) and not os.path.isfile(a.ffmpeg):
        raise SystemExit("ffmpeg не найден: добавьте в PATH или задайте переменную FFMPEG / параметр --ffmpeg")
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    if r.returncode != 0:
        print(r.stderr[-1500:])
        raise SystemExit(f"ffmpeg завершился с ошибкой ({r.returncode})")
    print(f"Готово: {a.out}")


if __name__ == "__main__":
    main()
