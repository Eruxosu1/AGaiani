# -*- coding: utf-8 -*-
"""Наложение нескольких клипов Ани по очереди на одно видео (WebM с прозрачностью читается декодером libvpx-vp9).

Слот: {"path": к clip.webm, "start": сек, "end": сек, "loop": клип зацикливается на всю длину слота}. Вне слота клип не виден.
Используется tools/brain/short.py; отдельно: build_multi_cmd() возвращает команду ffmpeg для проверки (--dry-run в short.py).
"""
import json
import os
import subprocess

try:
    from tools.clip.compose_short import POSITIONS
except ImportError:                                                          # запуск как скрипта из tools/clip
    from compose_short import POSITIONS


def clip_duration(clip_path, ffprobe="ffprobe"):
    """Длительность клипа: из соседнего clip.json (duration_s), иначе ffprobe."""
    j = os.path.join(os.path.dirname(clip_path), "clip.json")
    if os.path.isfile(j):
        with open(j, encoding="utf-8") as f:
            d = json.load(f).get("duration_s")
        if d:
            return float(d)
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", clip_path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        raise SystemExit(f"не удалось узнать длительность клипа {clip_path}")


def build_multi_cmd(ffmpeg, bg, slots, out, width=620, pos="bl", margin=20, crf=20, duration=None, loop_bg=False):
    """Команда ffmpeg (список аргументов): слоты накладываются по очереди; итог обрезается до duration (если задана)."""
    if pos not in POSITIONS:
        raise ValueError(f"pos должен быть одним из: {', '.join(POSITIONS)}")
    if not slots:
        raise ValueError("нет слотов для наложения")
    x, y = (e.format(m=int(margin)) for e in POSITIONS[pos])
    width -= width % 2                                                       # для H.264 ширина чётная
    cmd = [ffmpeg, "-y"]
    if loop_bg:
        cmd += ["-stream_loop", "-1"]
    cmd += ["-i", bg]
    chains, last = [], "0:v"
    for k, s in enumerate(slots, 1):
        if s["end"] <= s["start"]:
            raise ValueError(f"слот {k}: конец раньше начала")
        if s.get("loop"):
            cmd += ["-stream_loop", "-1"]
        cmd += ["-t", f"{s['end'] - s['start']:.3f}", "-c:v", "libvpx-vp9", "-i", s["path"]]
        chains.append(f"[{k}:v]scale={width}:-2,format=yuva420p,setpts=PTS-STARTPTS+{s['start']:.3f}/TB[a{k}]")
        chains.append(f"[{last}][a{k}]overlay={x}:{y}:eof_action=pass:enable='between(t,{s['start']:.3f},{s['end']:.3f})'[v{k}]")
        last = f"v{k}"
    chains.append(f"[{last}]format=yuv420p[v]")
    cmd += ["-filter_complex", ";".join(chains), "-map", "[v]", "-map", "0:a?", "-c:a", "aac", "-b:a", "192k",
            "-c:v", "libx264", "-crf", str(crf), "-preset", "medium", "-movflags", "+faststart"]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += [out]
    return cmd


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit("ffmpeg не собрал видео:\n" + (r.stderr or "")[-800:])
    return r
