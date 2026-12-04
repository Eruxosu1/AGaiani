# -*- coding: utf-8 -*-
"""Рот по громкости голоса: WAV -> кривая открытия рта 0..1 на каждый кадр.

    python -m tools.brain.lipsync voice.wav --fps 30
Это первый шаг (по громкости). Позже заменяется виземами; интерфейс останется тем же: список float по кадрам.
"""
import argparse
import json
import math
import wave

import numpy as np


def read_wav_mono(path):
    with wave.open(path, "rb") as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"поддерживается WAV 8 или 16 бит, получено {sw * 8}")
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
    return x, sr


def mouth_curve(samples, sr, fps=30, gate=0.04, attack=0.6, release=0.25, gamma=0.7):
    """RMS по окну в один кадр, нормировка по 95-му перцентилю, шумовой порог, сглаживание (быстро открыть, медленно закрыть)."""
    hop = max(1, int(round(sr / fps)))
    n = int(np.ceil(len(samples) / hop))
    rms = np.zeros(n, dtype=np.float32)
    for i in range(n):
        seg = samples[i * hop:(i + 1) * hop]
        rms[i] = float(np.sqrt(np.mean(seg * seg))) if len(seg) else 0.0
    ref = float(np.percentile(rms, 95)) if n else 0.0
    if ref < 1e-6:
        return [0.0] * n
    v = np.clip(rms / ref, 0.0, 1.0)
    v = np.where(v < gate, 0.0, v) ** gamma
    out, prev = [], 0.0
    for x in v:
        k = attack if x > prev else release
        prev = prev + (float(x) - prev) * k
        out.append(round(prev, 4))
    return out


def synthetic_mouth(n, fps=30, seed=1):
    """Правдоподобное «говорящее» открытие рта без голоса: слоги 0.12-0.22 с с разной амплитудой, паузы между фразами.
    Кривая детерминирована по seed, начинается и заканчивается закрытым ртом (клип зацикливается без скачка)."""
    import random
    rng = random.Random(seed)
    total = n / fps
    out = [0.0] * n
    t = 0.08
    while True:
        d = rng.uniform(0.12, 0.22)
        if t + d > total - 0.15:
            break
        a = rng.uniform(0.4, 1.0)
        for i in range(n):
            x = i / fps
            if t <= x < t + d:
                out[i] = max(out[i], a * math.sin(math.pi * (x - t) / d))
        t += d + (rng.uniform(0.3, 0.6) if rng.random() < 0.12 else rng.uniform(0.03, 0.12))
    return [round(max(0.0, min(1.0, v)), 4) for v in out]


def wav_to_mouth(path, fps=30, **kw):
    s, sr = read_wav_mono(path)
    return mouth_curve(s, sr, fps, **kw)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="WAV -> кривая открытия рта")
    ap.add_argument("wav")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--out", help="сохранить JSON")
    a = ap.parse_args()
    c = wav_to_mouth(a.wav, a.fps)
    print(f"кадров: {len(c)}, среднее открытие: {sum(c) / max(1, len(c)):.2f}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(c, f)
