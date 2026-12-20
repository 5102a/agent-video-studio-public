"""Synthetic dusk crossing: an 18-second cue. Render with NumPy and SciPy into a new directory."""

import argparse
import wave
from math import tau
from pathlib import Path

import numpy as np
from scipy import signal

RATE = 48_000
N = 18 * RATE

# Seconds, MIDI pitch, touch, sounding time, initial slide (semitones).
# A–B–D opens the phrase. At the windows it returns an octave higher.
NOTES = [
    (0.24, 50, 0.65, 3.6, 0),
    (0.51, 57, 0.88, 2.2, 0),
    (1.28, 59, 0.61, 1.4, -0.64),
    (1.74, 62, 0.93, 3.0, -0.09),
    (3.18, 66, 0.77, 1.6, 0),
    (3.87, 64, 0.53, 0.86, 0.43),
    (4.32, 59, 0.87, 2.5, -0.14),
    # Leave room for the passing hull, then answer on the lower strings.
    (5.62, 47, 0.59, 2.9, 0),
    (6.91, 54, 0.64, 1.9, 0),
    (7.38, 57, 0.78, 1.7, -0.37),
    (8.47, 62, 0.52, 0.42, 0),
    (8.66, 64, 0.84, 1.7, -0.74),
    (9.64, 57, 0.46, 1.5, 0),
    (10.44, 50, 0.58, 2.4, 0),
    (10.68, 62, 0.72, 2.3, 0.15),
    (11.61, 66, 0.52, 1.8, 0),
    (12.13, 69, 0.84, 2.1, 0),
    (12.88, 71, 0.57, 0.94, -0.72),
    (13.32, 74, 0.75, 2.2, 0),
    (14.27, 69, 0.47, 1.9, 0.26),
    (14.91, 50, 0.61, 3.0, 0),
    (15.04, 62, 0.78, 2.9, -0.18),
]

# Overlapping bow changes and an open fifth at the title.
BOWS = [
    (0, 4.6, (38, 45, 54)),
    (3.48, 3.86, (35, 42, 50)),
    (6.55, 2.86, (31, 50, 59)),
    (8.46, 2.8, (33, 52, 57)),
    (10.26, 3.58, (31, 47, 54)),
    (13.02, 2.59, (33, 52, 62)),
    (14.74, 3.14, (38, 45, 54)),
]


def clock(seconds):
    return np.arange(round(seconds * RATE)) / RATE


def fade(x):
    return np.sin(np.clip(x, 0, 1) * tau / 4) ** 2


def place(track, start, mono, pan):
    i = round(start * RATE)
    part = track[i : i + len(mono)]
    part += mono[: len(part), None] * np.sqrt([1 - pan, 1 + pan])


def noise(rng, count, lo, hi):
    sos = signal.butter(2, [lo, hi], "bandpass", fs=RATE, output="sos")
    x = signal.sosfilt(sos, rng.standard_normal(count))
    return x / x.std()


def phase(t, pitch, drift):
    return tau * 440 / RATE * np.cumsum(2 ** ((pitch - 69 + drift) / 12))


def pluck(rng, pitch, touch, length, slide):
    t = clock(length)
    # Pressure settles after the release, followed by slow left-hand vibrato.
    drift = slide * np.exp(-9 * t) + 0.055 * np.exp(-42 * t)
    drift += 0.054 * fade((t - 0.16) / 0.45) * np.sin(tau * (4.5 * t + 0.18 * t**2))
    x = phase(t, pitch, drift)
    point = rng.uniform(0.14, 0.27)
    stiffness = rng.uniform(0.000035, 0.00009)
    y = np.zeros_like(t)
    for k in range(1, 17):
        weight = np.sin(np.pi * point * k) / (np.sin(np.pi * point) * k**1.53)
        damping = 0.93 + (pitch - 47) * 0.016 + (0.046 / touch) * k**1.87
        mode = x * k * np.sqrt(1 + stiffness * (k * k - 1))
        y += weight * np.exp(-damping * t) * np.sin(mode + rng.uniform(-0.3, 0.3))
    y *= fade(t / 0.004) * (0.78 + 0.22 * np.cos(0.0028 * x))
    # Nail brushing the winding, then the short woody bridge resonance.
    a = t[:3600]
    brush = noise(rng, len(a), 1250, 5100) + noise(rng, len(a), 340, 720)
    y[: len(a)] += 0.08 * brush * np.exp(-86 * a) * fade(a / 0.001)
    return touch * y * fade((length - t) / 0.21)


def strings(track, rng):
    for start, duration, pitches in BOWS:
        t = clock(duration)
        env = fade(t / 0.86) * fade((duration - t) / 1.08)
        for pitch, gain, pan in zip(pitches, (0.25, 0.149, 0.119), (0.04, -0.42, 0.51)):
            for side in (-1, 1):
                speed = rng.uniform(4.35, 5.63)
                drift = 0.029 * side + 0.043 * np.sin(tau * speed * t + rng.uniform(0, tau))
                x = phase(t, pitch, drift) + rng.uniform(0, tau)
                y = sum(np.sin(k * x) / k**1.43 for k in range(1, 10))
                y += 0.032 * noise(rng, len(t), 650, 2900)
                place(track, start, 0.6 * gain * env * y, pan + side * 0.14)


def music():
    rng = np.random.default_rng(417)
    track = np.zeros((N, 2))
    for start, pitch, touch, length, slide in NOTES:
        pan = -0.16 + (pitch - 62) * 0.012
        place(track, start, pluck(rng, pitch, touch, length, slide), pan)
    strings(track, rng)
    # Diffuse reflections after the direct sound, with a darker late tail.
    t = clock(2.8)
    send = track.mean(axis=1)
    for channel in track.T:
        ir = noise(rng, len(t), 120, 5400) * fade((t - 0.028) / 0.045) * np.exp(-2.8 * t)
        ir = ir / np.linalg.norm(ir)
        channel += 0.26 * signal.fftconvolve(send, ir)[:N]
    return track


def water():
    rng = np.random.default_rng(781)
    track = np.zeros((N, 2))
    t = clock(18)
    wake = fade((t - 4.73) / 2.3) * fade((11.4 - t) / 2.8)
    for side, channel in enumerate(track.T):
        swell = 0.8 + 0.2 * np.sin(1.77 * t + side) + 2.1 * wake
        channel += swell * (0.016 * noise(rng, N, 96, 380) + 0.006 * noise(rng, N, 660, 3500))
    # Each lap advances along the hull. Small air cavities ring briefly in its foam.
    for start in (0.67, 2.39, 4.16, 5.29, 5.94, 6.58, 7.55, 7.92, 8.79, 9.86, 11.75, 14.06, 15.82):
        near = wake[round(start * RATE)]
        pan = rng.uniform(-0.8, 0.8) * (1 - near) + near * (start - 7.5) * 0.29
        u = clock(rng.uniform(0.47, 1.2))
        lap = noise(rng, len(u), 320, rng.uniform(1600, 4500))
        gain = 0.029 + 0.047 * near
        place(track, start, gain * lap * fade(u / 0.091) * np.exp(-5.7 * u), pan)
        for _ in range(round(16 + 36 * near)):
            a = clock(0.054)
            f = 420 * 2 ** rng.uniform(0, 3.2)
            ring = np.sin(tau * f * (a + 2.9 * a * a)) * np.exp(-(0.105 * f + 47) * a)
            place(
                track,
                start + rng.exponential(0.17),
                gain * ring * fade(a / 0.001),
                pan + rng.uniform(-0.17, 0.17),
            )
    for start, pan, force in ((5.73, -0.51, 0.11), (5.82, -0.48, 0.05), (9.26, 0.53, 0.08)):
        u = clock(0.31)
        wood = sum(
            np.sin(tau * f * u) * np.exp(-d * u) for f, d in ((154, 23), (391, 47), (933, 88))
        )
        place(track, start, force * wood * fade(u / 0.002), pan)
    return track


def loudness(mix):
    # 48 kHz BS.1770 K-weighting and overlapping 400 ms energy windows.
    shelf = ([1.53512486, -2.69169619, 1.19839281], [1, -1.69065929, 0.73248077])
    high_pass = ([1, -2, 1], [1, -1.99004745, 0.99007225])
    x = signal.lfilter(*shelf, mix, axis=0)
    x = signal.lfilter(*high_pass, x, axis=0)
    power = (x * x).sum(axis=1).reshape(-1, RATE // 10).mean(axis=1)
    blocks = np.convolve(power, np.ones(4) / 4, "valid")
    active = blocks[blocks > 10 ** ((-70 + 0.691) / 10)]
    return -0.691 + 10 * np.log10(active[active > active.mean() / 10].mean())


def render():
    t = clock(18)
    envelope = (fade(t / 0.19) * fade((18 - t) / 1.32))[:, None]
    score, lake = music() * envelope, water() * envelope
    mix = score + lake
    gain = 10 ** ((-17 - loudness(mix)) / 20)
    # Share a smooth peak ceiling across the stems, preserving the stereo image.
    peak = np.maximum.reduce([np.abs(x).max(axis=1) for x in (mix, score, lake)])
    for _ in range(2):
        scale = gain / (1 + (peak * gain / 0.81) ** 8) ** 0.125
        gain *= 10 ** ((-17 - loudness(mix * scale[:, None])) / 20)
    a, b = (np.rint(x * scale[:, None] * 32767).astype("<i2") for x in (score, lake))
    return {"music": a, "water": b, "mix": a + b}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    directory.mkdir(parents=True, exist_ok=False)
    for name, audio in render().items():
        with (directory / f"{name}.wav").open("xb") as stream, wave.open(stream, "wb") as out:
            out.setparams((2, 2, RATE, N, "NONE", "not compressed"))
            out.writeframes(audio.tobytes())


if __name__ == "__main__":
    main()
