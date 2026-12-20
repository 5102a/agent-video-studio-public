"""Pendulum Wave: eight bars of synthetic music at 120 BPM, in D major."""

import argparse
import sys
import wave
from array import array
from math import cos, exp, sin, sqrt, tau
from pathlib import Path
from random import Random

RATE = 48_000
BEAT = 0.5
FRAMES = RATE * 16

# Bass, sustained voicing, and eight eighth-note slots for the glass melody.
BARS = [
    (31, (54, 59, 62, 69), (74, 0, 0, 69, 0, 71, 0, 0)),
    (33, (52, 57, 61, 66), (73, 0, 76, 0, 0, 69, 0, 73)),
    (35, (54, 57, 61, 62), (78, 0, 74, 71, 0, 73, 74, 0)),
    (30, (52, 57, 62, 66), (69, 74, 0, 76, 78, 0, 81, 0)),
    (31, (54, 59, 62, 69), (83, 0, 81, 78, 0, 74, 71, 0)),
    (33, (52, 57, 62, 66), (69, 73, 76, 0, 81, 0, 76, 73)),
    (38, (54, 57, 61, 64), (74, 0, 0, 69, 0, 76, 0, 0)),
    (26, (54, 57, 62, 66), (74, 0, 0, 0, 0, 0, 0, 0)),
]


def note(pitch, duration, voice):
    step = tau * 440 * 2 ** ((pitch - 69) / 12) / RATE
    for i in range(round(duration * RATE)):
        t = i / RATE
        x = step * i
        release = min(1, (duration - t) / 0.12)
        if voice == "glass":
            # Slightly inharmonic upper modes die away before the fundamental.
            tone = sin(x) + 0.36 * exp(-4 * t) * sin(2.008 * x)
            tone += 0.16 * exp(-13 * t) * sin(4.12 * x)
            yield min(1, t / 0.005) * exp(-3.3 * t) * tone * release
        elif voice == "bass":
            tone = sin(x) + 0.34 * sin(2 * x) + 0.1 * sin(3 * x)
            yield min(1, t / 0.038) * exp(-1.2 * t) * tone * release
        else:
            swell = min(1, t / 0.32, (duration - t) / 0.53)
            yield swell * (sin(x) + sin(1.003 * x) + 0.24 * sin(2 * x)) / 2


def drum(kind, rng):
    previous = 0
    for i in range(RATE // 3):
        t = i / RATE
        if kind == "kick":
            yield sin(tau * (54 * t + 2.2 * (1 - exp(-48 * t)))) * exp(-19 * t)
        else:
            noise = rng.uniform(-1, 1)
            yield (noise - previous) * min(1, t / 0.002) * exp(-55 * t)
            previous = noise


def compose():
    left, right = (array("f", [0]) * FRAMES for _ in range(2))
    rng = Random(120)

    def add(beat, samples, gain, pan=0):
        start = round(beat * BEAT * RATE)
        left_gain, right_gain = gain * sqrt(1 - pan), gain * sqrt(1 + pan)
        for i, sample in enumerate(samples, start):
            if i >= FRAMES:
                break
            left[i] += left_gain * sample
            right[i] += right_gain * sample

    for bar, (bass, chord, melody) in enumerate(BARS):
        beat = 4 * bar
        moving = 2 <= bar < 6
        for j, pitch in enumerate(chord):
            add(beat, note(pitch, 2.45, "pad"), 0.082, (-1) ** j * 0.54)
        for j, pitch in enumerate(melody):
            if pitch:
                gain = 0.31 if j == 0 else 0.21 if j % 2 == 0 else 0.15
                pan = 0.53 * sin((beat + j / 2) * tau / 5)
                add(beat + j / 2, note(pitch, 1.9, "glass"), gain, pan)
        if bar in (2, 6):
            add(beat, note(melody[0] + 12, 2, "glass"), 0.09, -0.45)

        add(beat, note(bass, 1.48 if moving else 2, "bass"), 0.39)
        if moving:
            add(beat + 3, note(bass + 12, 0.47, "bass"), 0.19)
            add(beat + 2, drum("kick", rng), 0.3)
            for j in range(4):
                add(beat + j + 0.5, drum("hat", rng), 0.045 + 0.022 * (j % 2),
                    (-1) ** j * 0.4)
        if bar < 7:
            add(beat, drum("kick", rng), 0.42 if moving else 0.22)

    # Crossed dotted-eighth echoes and short, asymmetric room reflections.
    delay = round(0.75 * BEAT * RATE)
    for i in range(delay, FRAMES):
        left[i] += 0.23 * right[i - delay]
        right[i] += 0.23 * left[i - delay]
    for track, lag in ((left, 2039), (right, 2857)):
        for i in range(lag, FRAMES):
            track[i] += 0.12 * track[i - lag]
    return left, right


def render(path):
    if path.suffix.lower() != ".wav":
        raise ValueError("Choose a new .wav file")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as file:
        tracks = compose()
        scale = 0.8 * 32767 / max(max(map(abs, track)) for track in tracks)
        pcm = array("h")
        for i, pair in enumerate(zip(*tracks)):
            fade = min(1, i / 240, (FRAMES - 1 - i) / RATE)
            gain = scale * (1 - cos(fade * tau / 2)) / 2
            pcm.extend(round(sample * gain) for sample in pair)
        if sys.byteorder != "little":
            pcm.byteswap()
        with wave.open(file, "wb") as output:
            output.setparams((2, 2, RATE, FRAMES, "NONE", "not compressed"))
            output.writeframes(pcm)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    render(parser.parse_args().output)
