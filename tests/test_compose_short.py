import os
import shutil
import subprocess

import pytest

import compose_short as cs


def test_cmd_decoder_before_clip_input():
    cmd = cs.build_cmd("ffmpeg", "bg.mp4", "clip.webm", "out.mp4")
    i = cmd.index("clip.webm")
    assert cmd[i - 1] == "-i" and cmd[i - 2] == "libvpx-vp9" and cmd[i - 3] == "-c:v"
    assert "-stream_loop" in cmd[:i]


def test_positions_and_options():
    fc = cs.build_cmd("ffmpeg", "b.mp4", "c.webm", "o.mp4", width=601, pos="bl", margin=10, start=2, fade=0.5)[
        cs.build_cmd("ffmpeg", "b.mp4", "c.webm", "o.mp4").index("-filter_complex") + 1]
    assert "scale=600:-2" in fc          # ширина стала чётной
    assert "overlay=10:H-h-10" in fc     # левый нижний угол
    assert "fade=t=in:st=2:d=0.5:alpha=1" in fc
    assert "enable='gte(t,2)'" in fc


def test_bad_pos():
    with pytest.raises(ValueError):
        cs.build_cmd("ffmpeg", "b", "c", "o", pos="zz")


def test_no_audio_flag():
    assert "0:a?" in cs.build_cmd("ffmpeg", "b", "c", "o", audio=True)
    cmd = cs.build_cmd("ffmpeg", "b", "c", "o", audio=False)
    assert "0:a?" not in cmd


def test_resolve_clip(tmp_path):
    d = tmp_path / "lib" / "ani_main" / "idle"
    d.mkdir(parents=True)
    (d / "clip.webm").write_bytes(b"x")
    assert cs.resolve_clip("idle", str(tmp_path / "lib"), "ani_main").endswith("clip.webm")
    with pytest.raises(SystemExit):
        cs.resolve_clip("nope", str(tmp_path / "lib"), "ani_main")


def _has_vp9():
    if not shutil.which("ffmpeg"):
        return False
    r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    return "libvpx-vp9" in r.stdout and "libx264" in r.stdout


@pytest.mark.skipif(not _has_vp9(), reason="нужен ffmpeg с libvpx-vp9 и libx264")
def test_end_to_end_keeps_alpha(tmp_path):
    PIL = pytest.importorskip("PIL.Image")
    bg = tmp_path / "bg.mp4"
    clip = tmp_path / "clip.webm"
    out = tmp_path / "out.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x480:r=10:d=2", "-pix_fmt", "yuv420p",
                    str(bg)], capture_output=True, check=True)
    # клип 100x200: левая половина прозрачная, правая синяя
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                    "color=c=0x0000FF:s=100x200:r=10:d=1,format=rgba,"
                    "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lt(X,50),0,255)'",
                    "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", str(clip)], capture_output=True, check=True)
    cmd = cs.build_cmd("ffmpeg", str(bg), str(clip), str(out), width=100, pos="bl", margin=0, audio=False)
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]
    png = tmp_path / "f.png"
    subprocess.run(["ffmpeg", "-y", "-i", str(out), "-frames:v", "1", str(png)], capture_output=True, check=True)
    im = PIL.open(png).convert("RGB")
    left = im.getpixel((20, 480 - 100))    # над прозрачной половиной: виден красный фон
    right = im.getpixel((80, 480 - 100))   # над синей половиной
    assert left[0] > 200 and left[2] < 60, left
    assert right[2] > 200 and right[0] < 60, right
