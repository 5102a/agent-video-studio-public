"""Beacon lighting study: twelve bars at 96 BPM, two bars per shot."""

import argparse
import sys
import wave
from array import array
from math import exp, sin, sqrt, tau
from pathlib import Path
from random import Random

RATE = 48_000
FRAMES = 30 * RATE
BEAT = 60 / 96

# Bass and three sustained voices. The minor opening resolves to C major.
HARMONY = [
    (45, 52, 60, 71), (41, 52, 57, 60),
    (38, 53, 60, 64), (43, 50, 59, 64),
    (36, 52, 59, 67), (45, 52, 60, 67),
    (41, 52, 57, 60), (43, 50, 60, 69),
    (40, 55, 59, 62), (43, 53, 59, 69),
    (36, 52, 57, 67), (36, 52, 55, 62),
]

# Start beat, stereo position, spacing in beats, MIDI pitches.
PHRASES = [
    (2, 0, 1, (64, 60)),
    (8.5, -0.5, 0.5, (69, 76)),
    (11, -0.5, 1, (72, 71)),
    (14, -0.4, 0.5, (67, 69)),
    (16, 0.5, 0.5, (76, 79)),
    (18, -0.5, 0.5, (72, 76)),
    (20, 0.45, 0.5, (76, 81)),
    (22, -0.35, 0.5, (79, 76)),
    (24, -0.24, 1, (65, 69, 72, 76)),
    (28, 0.14, 0.5, (67, 69, 72, 74, 79, 81)),
    (32, 0, 1, (83, 79, 76)),
    (36, -0.15, 0.25, (62, 67, 71, 74, 79, 81, 83, 86)),
    (39, 0.25, 0.5, (83, 79)),
    (40, 0, 1, (76, 72, 69, 67)),
    (44, 0, 0.5, (60, 67, 72)),
]


def tone(pitch, pluck):
    step = tau * 440 * 2 ** ((pitch - 69) / 12) / RATE
    length = 2 if pluck else 3
    for i in range(length * RATE):
        t = i / RATE
        x = step * i
        if pluck:
            # A soft mallet strike, followed by a pair of slightly detuned tines.
            sound = sin(x) + 0.43 * sin(x * 1.003) + 0.32 * sin(x * 2.01) * exp(-4 * t)
            yield sound * exp(-2.65 * t) * min(1, t / 0.007, (length - t) / 0.1)
        else:
            sound = sin(x) + 0.48 * sin(x * 0.997) + 0.21 * sin(x * 2)
            yield sound * min(1, t / 0.38, (length - t) / 0.65)


def power_down():
    # The harbour's electrical hum winds down by an octave in one second.
    for i in range(RATE):
        t = i / RATE
        phase = tau * (130 * t - 32.5 * t * t)
        yield (sin(phase) + 0.25 * sin(2 * phase)) * (1 - t) ** 2


def breeze(seconds, rng, cutoff):
    # Two low-pass stages soften the hiss. Remove the slow drift underneath.
    first = second = drift = 0
    count = round(seconds * RATE)
    for i in range(count):
        first += cutoff * (rng.uniform(-1, 1) - first)
        second += cutoff * (first - second)
        drift += 0.012 * (second - drift)
        yield (second - drift) * sin(tau * i / (2 * count)) ** 2


def compose():
    left, right = (array("f", [0]) * FRAMES for _ in range(2))
    rng = Random(96)

    def add(seconds, samples, level, pan):
        left_gain, right_gain = level * sqrt(1 - pan), level * sqrt(1 + pan)
        for i, sample in enumerate(samples, round(seconds * RATE)):
            if i >= FRAMES:
                break
            left[i] += left_gain * sample
            right[i] += right_gain * sample

    add(0, power_down(), 0.17, 0)

    # Distant surf, then a swell gathering between the hands and rising overhead.
    for side in (-1, 1):
        for j in range(6):
            add(j * 4.6 + rng.random(), breeze(5, rng, 0.085), 0.21, side)
        add(16.5, breeze(5.2, rng, 0.06), 0.34, side)
        add(20.8, breeze(3.4, rng, 0.15), 0.25, side)

    for bar, chord in enumerate(HARMONY):
        level = (0.055, 0.06, 0.07, 0.085, 0.105, 0.085)[bar // 2]
        for j, pitch in enumerate(chord):
            gain = level * (1.6 if j == 0 else 1)
            pan = (0, -0.52, 0.47, -0.19)[j]
            add(bar * 4 * BEAT, tone(pitch, False), gain, pan)

    for start, pan, gap, melody in PHRASES:
        for j, pitch in enumerate(melody):
            level = 0.18 if pitch >= 80 or start < 8 else 0.24
            add((start + gap * j) * BEAT, tone(pitch, True), level, pan)

    # A travelling ripple of window lights around the final cadence.
    for j, pitch in enumerate((72, 76, 79, 84, 79, 76)):
        add(25.2 + j * 0.29, tone(pitch, True), 0.075, -0.75 + j * 0.3)

    delay = round(BEAT * RATE * 0.75)
    for i in range(delay, FRAMES):
        left[i] += 0.21 * right[i - delay]
        right[i] += 0.21 * left[i - delay]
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
            fade = min(1, (FRAMES - 1 - i) / (1.6 * RATE))
            gain = scale * sin(fade * tau / 4) ** 2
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
