"""Spokes: a clockwork marimba in G, two bars per shot at 96 BPM."""

import argparse
import sys
import wave
from array import array
from math import exp, sin, sqrt, tau
from pathlib import Path
from tempfile import TemporaryDirectory

from avs.media import _run
from examples.wave.score import RATE, note

FRAMES = 20 * RATE
STEP = RATE * 5 // 16  # eighth note
CUES = (350, 5350, 10250, 15350)
# Bass and mallet strikes per bar. The apparent reversal flips the rising figure.
BARS = (
    (43, (67, 74, 0, 71, 0, 0, 69, 0)),
    (38, (66, 0, 0, 69, 0, 74, 76, 0)),
    (40, (64, 0, 67, 0, 71, 0, 74, 0)),
    (36, (64, 0, 67, 0, 72, 0, 76, 0)),
    (36, (76, 0, 72, 0, 67, 0, 64, 0)),
    (38, (74, 0, 69, 0, 66, 0, 62, 0)),
    (40, (67, 71, 0, 74, 0, 0, 76, 0)),
    (43, (74, 0, 0, 71, 0, 67, 0, 0)),
)


def strike(pitch, tick=False):
    step = tau * 440 * 2 ** ((pitch - 69) / 12) / RATE
    for i in range(RATE // 20 if tick else RATE):
        t = i / RATE
        phase = step * i
        if tick:
            yield (sin(phase) + 0.45 * sin(2.41 * phase)) * exp(-155 * t)
        else:
            # A bar's high modes fall away almost immediately after the attack.
            attack = 0.38 * sin(4 * phase) + 0.14 * sin(9.2 * phase)
            yield min(1, t / 0.002) * (sin(phase) * exp(-7 * t) + attack * exp(-45 * t))


def compose():
    tracks = [array("f", [0]) * FRAMES for _ in range(2)]

    def add(slot, samples, gain, pan=0):
        sides = gain * sqrt(1 - pan), gain * sqrt(1 + pan)
        for i, value in enumerate(samples, slot * STEP):
            if i >= FRAMES:
                break
            tracks[0][i] += value * sides[0]
            tracks[1][i] += value * sides[1]

    for bar, (bass, melody) in enumerate(BARS):
        start = bar * 8
        add(start, note(bass, 1.6, "bass"), 0.22)
        if bar < 7:
            add(start + 4, note(bass + 7, 0.72, "bass"), 0.12)
        for j, pitch in enumerate(melody):
            slot = start + j
            if slot < 61:
                add(slot, strike(86 if j % 2 else 78, tick=True), 0.041, (-1) ** j * 0.5)
            if pitch:
                accent = slot % 16 == 0 or slot == 61
                add(slot, strike(pitch), 0.26 if accent else 0.15, (pitch - 70) / 24)
    add(61, note(43, 0.9, "bass"), 0.18)
    add(61, strike(79), 0.095, 0.35)

    pcm = array("h")
    scale = 0.78 * 32767 / max(max(map(abs, channel)) for channel in tracks)
    for i, pair in enumerate(zip(*tracks)):
        gain = scale * min(1, (FRAMES - 1 - i) / (RATE * 0.32))
        pcm.extend(round(gain * x) for x in pair)
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm.tobytes()


def write_wav(path, pcm):
    if len(pcm) != FRAMES * 4:
        raise ValueError("Expected exactly 20 seconds of stereo s16 audio")
    with path.open("xb") as file, wave.open(file, "wb") as output:
        output.setparams((2, 2, RATE, FRAMES, "NONE", "not compressed"))
        output.writeframes(pcm)


def narrate(bed, voices):
    inputs = ["-f", "wav", "-i", bed]
    filters = ["[0:a]volume=0.21[bed]"]
    for n, start in enumerate(CUES, 1):
        path = voices / f"{n:02}.wav"
        with wave.open(str(path), "rb") as source:
            seconds = source.getnframes() / source.getframerate()
        tempo = max(1, seconds / 3.85)
        if not 0 < seconds or tempo > 1.4:
            raise ValueError(f"Check speech duration for {path}: {seconds:.2f}s")
        inputs.extend(["-f", "wav", "-i", path])
        filters.append(
            f"[{n}:a]aresample=48000,atempo={tempo:.6f},highpass=f=95,"
            "acompressor=threshold=0.12:ratio=3:attack=8:release=85:makeup=1.9,"
            f"pan=stereo|c0=c0|c1=c0,adelay={start}:all=1[v{n}]"
        )
    filters.append("[bed][v1][v2][v3][v4]amix=inputs=5:normalize=0:duration=first,"
                   "alimiter=limit=0.9:level=false:latency=true[mix]")
    return _run("ffmpeg", "-nostdin", "-xerror", *inputs, "-filter_complex", ";".join(filters),
                "-map", "[mix]", "-ar", str(RATE), "-ac", "2", "-f", "s16le", "pipe:1")


def render(output, voices=None):
    if output.suffix.lower() != ".wav" or output.exists():
        raise ValueError("Choose a new .wav file")
    output.parent.mkdir(parents=True, exist_ok=True)
    pcm = compose()
    if voices is not None:
        with TemporaryDirectory(dir=output.parent) as temp:
            bed = Path(temp) / "bed.wav"
            write_wav(bed, pcm)
            pcm = narrate(bed, voices.resolve(strict=True))
    write_wav(output, pcm)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--voices", type=Path)
    render(**vars(parser.parse_args()))
