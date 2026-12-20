"""Pulse — an eight-second synthetic portrait sleeve for the Pendulum Wave study."""
import argparse
import json
import shutil
import struct
import sys
import wave
import zlib
from array import array
from math import cos, sin, sqrt, tau
from pathlib import Path

from avs import build
from avs.cache import Cache, file_hash, new_project
from avs.media import _run

W, H, FPS, RATE = 540, 960, 24, 48000
COUNT = 8 * FPS
INK, CREAM, CORAL = (28, 14, 45), (255, 239, 211), (255, 83, 96)


def excerpt(source, target):
    length = 8 * RATE
    with wave.open(str(source), "rb") as wav:
        if wav.getparams()[:3] != (2, 2, RATE):
            raise ValueError("expected stereo PCM16 at 48 kHz")
        pcm = array("h", wav.readframes(length))
    if len(pcm) != 2 * length:
        raise ValueError("expected at least eight seconds of audio")
    if sys.byteorder != "little":
        pcm.byteswap()
    for i in range(RATE):
        gain = (1 - cos(tau * i / (2 * RATE))) / 2
        for channel in (1, 2):
            index = -2 * i - channel
            pcm[index] = round(pcm[index] * gain)
    with target.open("xb") as stream, wave.open(stream, "wb") as wav:
        wav.setparams((2, 2, RATE, length, "NONE", "not compressed"))
        samples = pcm[:]
        if sys.byteorder != "little":
            samples.byteswap()
        wav.writeframes(samples)
    return pcm


def envelope(pcm):
    """One stereo RMS reading per frame, with a short release."""
    size = 2 * RATE // FPS
    levels = []
    previous = 0
    for i in range(0, len(pcm), size):
        rms = sqrt(sum(x*x for x in pcm[i:i+size]) / size)
        previous = max(rms, previous * 0.88)
        levels.append(previous)
    peak = max(1, max(levels))
    return [v / peak for v in levels]


def mix(a, b, t):
    return tuple(round(x + (y-x)*t) for x, y in zip(a, b))


def disc(canvas, x, y, radius, color):
    """Paint scanlines on a double-resolution RGB canvas."""
    x, y, r = round(x*2), round(y*2), round(radius*2)
    for dy in range(-r, r+1):
        dx = int(sqrt(r*r - dy*dy))
        start = ((y+dy)*2*W + x-dx)*3
        rgb = color(dy/r) if callable(color) else color
        canvas[start:start+3*(2*dx+1)] = bytes(rgb)*(2*dx+1)


def sleeve(levels, frame):
    energy = levels[frame]
    phase = tau * frame / len(levels)
    canvas = bytearray(bytes(INK) * (4*W*H))
    # Five hand-set dot matrix glyphs.
    glyphs = [(30,17,17,30,16,16,16), (17,17,17,17,17,17,14), (16,16,16,16,16,16,31),
              (15,16,16,14,1,1,30), (31,16,16,30,16,16,31)]
    for k, rows in enumerate(glyphs):
        for j, row in enumerate(rows):
            for i in range(5):
                if row & (16 >> i):
                    disc(canvas, 110+10*(7*k+i), 111+10*j, 4, CREAM)

    def polar(angle, distance, size, color):
        disc(canvas, 270+cos(angle)*distance, 473+sin(angle)*distance, size, color)

    disc(canvas, 270, 473, 158, (16, 8, 31))
    for r in range(154, 74, -8):
        disc(canvas, 270, 473, r, (61, 36, 75))
        disc(canvas, 270, 473, r-1, (16, 8, 31))
    highlight = mix((251, 141, 135), CREAM, energy)
    disc(canvas, 270, 473, 62+10*energy, lambda t: mix(highlight, CORAL, (1+t)/2))
    disc(canvas, 270, 473, 8, INK)
    polar(2*phase, 47, 4, CREAM)
    for i in range(96):
        angle = tau*i/96 - tau/4 + phase
        # A pair of mirrored trails carries each transient around the rim.
        lag = min(i, 96-i)
        amplitude = levels[frame-lag] if frame >= lag else 0
        distance = 172 + 54*amplitude + 9*energy
        polar(angle, 169, 1.5, (156, 96, 139))
        polar(angle, distance, 2+3*amplitude, mix(CORAL, highlight, amplitude))
    polar(phase-tau/4, 251, 7, CREAM)
    for i in range(0, len(levels), 3):
        x = 81 + 6*(i//3)
        for j in range(-round(7*levels[i]), round(7*levels[i])+1):
            disc(canvas, x, 812+j*5, 1.8, CORAL if i <= frame else (113, 74, 123))
    return canvas


def png(canvas):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag+data))
    header = struct.pack(">IIBBBBB", 2*W, 2*H, 8, 2, 0, 0, 0)
    rows = b"".join(b"\0"+canvas[i:i+6*W] for i in range(0, len(canvas), 6*W))
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR", header)+chunk(b"IDAT", zlib.compress(rows, 1))+chunk(b"IEND", b"")


def encode(path, levels):
    # Cache.run supplies a fresh temporary staging directory.
    for i in range(COUNT):
        (path.parent / f"{i:03}.png").write_bytes(png(sleeve(levels, i)))
    _run("ffmpeg", "-nostdin", "-n", "-xerror", "-framerate", str(FPS),
         "-i", path.parent / "%03d.png", "-vf", f"scale={W}:{H}:flags=lanczos",
         "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", path)
    frames = _run("ffprobe", "-count_frames", "-select_streams", "v:0",
                  "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", path)
    if frames.strip() != str(COUNT).encode():
        raise ValueError("incomplete waveform video")


def produce(source, output, cache):
    with new_project(output, cache) as stage:
        receipt = _produce(source, stage, cache)
    return {**receipt, "output": str(output / "pulse.mp4")}


def _produce(source, output, cache):
    audio = output / "score.wav"
    levels = envelope(excerpt(source, audio))
    signature = {"recipe": "pulse-v1", "audio": file_hash(audio), "source": file_hash(Path(__file__)),
                 "tools": _run("ffmpeg", "-version").decode("utf-8", "replace")}
    item = Cache(cache).run(signature, ".mp4", lambda path: encode(path, levels))
    video = output / "waveform.mp4"
    with item.path.open("rb") as src, video.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    if file_hash(video) != item.digest:
        raise ValueError("waveform changed during delivery")
    doc = {"version": 1, "width": W, "height": H, "fps": FPS, "audio": "score",
           "assets": {"score": {"kind": "audio", "path": audio.name},
                      "wave": {"kind": "video", "path": video.name}},
           "markers": {"drums": COUNT//2},
           "shots": [{"id": "glass", "asset": "wave", "until": "drums"},
                     {"id": "rhythm", "asset": "wave", "in_frame": COUNT//2, "frames": COUNT//2}]}
    project = output / "project.json"
    with project.open("x", encoding="utf-8") as stream:
        json.dump(doc, stream, indent=2)
    receipt = build(project, output / "pulse.mp4", cache=cache, jobs=2)
    return {**receipt, "waveform": {"key": item.key, "state": item.state, "sha256": item.digest}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("score", type=Path)
    parser.add_argument("output", type=Path, help="new project directory")
    parser.add_argument("--cache", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(produce(args.score, args.output, args.cache)))
