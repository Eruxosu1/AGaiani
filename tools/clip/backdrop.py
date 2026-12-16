# -*- coding: utf-8 -*-
"""Фон для шорта без чужого ролика: анимированный градиент, заголовок и субтитры. Кадры рисует Pillow и отдаёт в ffmpeg (H.264).

    python tools/clip/backdrop.py --out renders/backdrop.mp4 --seconds 8 --title ANIMAGROSS --sub "Привет! Смотрите, что у нас новенького!"

Шрифт: Windows (Arial, Segoe UI), Linux (DejaVu), macOS (Arial); без шрифта с кириллицей текст не рисуется (будет предупреждение).
"""
import argparse
import os
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONTS_BOLD = ["C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/Library/Fonts/Arial Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"]
FONTS_REG = ["C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
             "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"]


def load_font(size, bold=False):
    for p in (FONTS_BOLD if bold else FONTS_REG):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return None


def wrap_text(draw, text, font, max_w):
    """Перенос по словам под ширину max_w (в пикселях)."""
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def text_overlay(size, text, font, y, box=True, fill=(255, 255, 255, 255), pad=28, max_w_frac=0.86, align_x=0.5):
    """Прозрачный слой с текстом (по центру по ширине) и подложкой; возвращает RGBA-картинку размера size."""
    W, H = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    if font is None:
        return layer
    lines = wrap_text(d, text, font, int(W * max_w_frac) - 2 * pad)
    lh = int(font.size * 1.25)
    tw = max((d.textlength(l, font=font) for l in lines), default=0)
    bw, bh = int(tw + 2 * pad), int(lh * len(lines) + pad)
    x0 = int((W - bw) * align_x)
    if box and lines:
        d.rounded_rectangle([x0, y, x0 + bw, y + bh], radius=36, fill=(10, 10, 30, 150))
    for i, l in enumerate(lines):
        w = d.textlength(l, font=font)
        d.text(((W - w) / 2 + 2, y + pad // 2 + i * lh + 2), l, font=font, fill=(0, 0, 0, 160))
        d.text(((W - w) / 2, y + pad // 2 + i * lh), l, font=font, fill=fill)
    return layer


def gradient(size, c1=(40, 18, 96), c2=(12, 120, 160), period=2.0):
    """Вертикальный градиент в period раз выше кадра: окно скользит вниз, фон медленно «течёт»."""
    W, H = size
    n = int(H * period)
    t = (np.sin(np.linspace(0, 2 * np.pi, n, endpoint=False)) + 1) / 2
    col = np.array(c1)[None, :] * (1 - t)[:, None] + np.array(c2)[None, :] * t[:, None]
    return np.repeat(col[:, None, :], W, axis=1).astype(np.uint8)


def make_backdrop(out, seconds, title="", subs=(), size=(1080, 1920), fps=30, ffmpeg="ffmpeg", crf=20, log=print):
    """Рисует фон и пишет MP4. subs: [(начало, конец, текст)]. Возвращает путь out."""
    W, H = size
    n = max(1, int(round(seconds * fps)))
    g = gradient(size)
    font_t = load_font(max(24, W // 11), bold=True)
    font_s = load_font(max(18, W // 20))
    if font_t is None:
        log("ВНИМАНИЕ: не найден шрифт с кириллицей (Arial, Segoe UI, DejaVu): текст на фоне не нарисуется")
    title_layer = text_overlay(size, title, font_t, int(H * 0.05), box=False) if title else None
    sub_layers = [(s, e, text_overlay(size, t, font_s, int(H * 0.17))) for s, e, t in subs]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", str(crf), "-preset", "fast", "-movflags", "+faststart", out]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for i in range(n):
            t = i / fps
            off = int(i * (g.shape[0] - H) / max(1, n))                      # окно по градиенту
            frame = Image.fromarray(g[off:off + H]).convert("RGBA")
            if title_layer is not None:
                frame.alpha_composite(title_layer)
            for s, e, layer in sub_layers:
                if s <= t < e:
                    frame.alpha_composite(layer)
            p.stdin.write(frame.convert("RGB").tobytes())
        p.stdin.close()
        err = p.stderr.read().decode("utf-8", "replace")
        if p.wait() != 0:
            raise SystemExit(f"ffmpeg не собрал фон: {err[-400:]}")
    except BrokenPipeError:
        raise SystemExit("ffmpeg закрылся раньше времени: " + p.stderr.read().decode("utf-8", "replace")[-400:])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--title", default="")
    ap.add_argument("--sub", action="append", default=[], help="субтитр (можно несколько), показываются по очереди поровну")
    ap.add_argument("--size", default="1080x1920")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"))
    a = ap.parse_args(argv)
    W, H = (int(x) for x in a.size.lower().split("x"))
    step = a.seconds / max(1, len(a.sub))
    subs = [(i * step, (i + 1) * step, t) for i, t in enumerate(a.sub)]
    make_backdrop(a.out, a.seconds, a.title, subs, (W, H), a.fps, a.ffmpeg)
    print("Фон:", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
