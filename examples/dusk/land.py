"""Atmospheric layers, dappling and brush textures for the river."""

from functools import lru_cache
from math import cos, pi, sin
from random import Random

import cv2
import numpy as np
from PIL import Image, ImageDraw

W, H, PAD = 1920, 864, 230
SPAN = W + 2 * PAD
cv2.setNumThreads(1)


def noise(rng, w, h, width=SPAN, height=H):
    return cv2.resize(
        rng.standard_normal((h, w), dtype=np.float32),
        (width, height),
        interpolation=cv2.INTER_CUBIC,
    )


def rgb(code):
    return np.array(list(bytes.fromhex(code)), np.float32)


def byte(a):
    return np.clip(a, 0, 255).astype(np.uint8)


def sky(shot, height):
    rng = np.random.default_rng(56 + shot)
    y, x = np.mgrid[:height, :SPAN].astype(np.float32)
    px, py, r = ((1170, 290, 177), (1580, 38, 320), (720, 225, 0))[shot]
    distance = np.hypot(px + PAD - x, py - y)
    top, mid, horizon = (
        ("324956", "e59a62", "f7cf8a"),
        ("b55835", "f6a042", "fed28a"),
        ("102943", "597387", "f5a164"),
    )[shot]
    f = np.clip(y / height, 0, 1)
    colors = []
    for a, b, c in zip(rgb(top), rgb(mid), rgb(horizon)):
        colors.append(np.interp(f, [0, 0.60, 0.97], [a, b, c]))
    im = np.stack(colors, axis=-1).astype(np.float32)
    im += np.exp(-(distance[..., None] ** 2) / 380000) * [59, 31, 2]
    field = (
        noise(rng, 7, 9, height=height) * 0.69
        + noise(rng, 18, 24, height=height) * 0.37
        + noise(rng, 66, 75, height=height) * 0.16
        + noise(rng, 250, 200, height=height) * 0.051
    )
    im += field[..., None] * 6
    # A ragged, backlit underside to the narrow banks of cloud.
    mask = np.clip((field - 0.47) * 7, 0, 1)
    rim = np.maximum(0, mask - np.roll(mask, -4, axis=0))
    im += mask[..., None] * ([-41, -24, -18] if shot == 2 else [-35, -33, -14])
    im += rim[..., None] * [44, 18, 7]
    if r:
        radius = distance + noise(rng, 600, 180, height=height) * 0.7
        im += np.exp(-np.maximum(0, distance - r)[..., None] / 56) * [34, 30, 5]
        disc = np.clip((r - radius) * 0.8 + 0.55, 0, 1)[..., None]
        pigment = noise(rng, 48, 50, height=height) * 3 + noise(rng, 350, 120, height=height) * 2.1
        im = im * (1 - disc) + disc * (
            rgb("ffedb0") + (1 - f)[..., None] * [10, 16, 38] + pigment[..., None]
        )
        streak = noise(rng, 10, 123, height=height) + 0.27 * noise(rng, 45, 275, height=height)
        im += np.clip((streak - 1.4) * 3, 0, 1)[..., None] * disc * f[..., None] * [-17, -57, -59]
    im += noise(rng, 550, 300, height=height)[..., None] * 1.7
    return byte(im)


def trees(d, rng, x, y, h, col):
    lean = h * rng.uniform(-0.2, 0.2)
    d.line((x, y, x + lean, y - h), col, max(1, int(h * 0.045)))
    for b in range(4):
        t = 0.95 - b * 0.19
        a, v = x + lean * t, y - h * t
        rad = h * (0.05 + b * 0.038)
        d.polygon(
            [
                (a - rad, v + h * 0.18),
                (a - rad * 0.29, v + h * 0.08),
                (a, v - h * 0.06),
                (a + rad * 0.33, v + h * 0.06),
                (a + rad, v + h * 0.15),
            ],
            col,
        )


def ridge(shot, level, horizon, peaks, tint, haze):
    rng = np.random.default_rng(144 + level + shot * 8)
    rand = Random(73 + level)
    x = np.arange(SPAN, dtype=np.float32) - PAD
    elev = np.zeros(SPAN, dtype=np.float32)
    for u, h, w in peaks:
        v = np.maximum(0, 1 - np.abs((x - u) / w) ** 1.33)
        elev = np.maximum(elev, h * v**1.72)
    rough = sum(
        noise(rng, k, 2, height=1)[0] * a
        for k, a in (
            (15, 0.086),
            (34, 0.04),
            (86, 0.025),
            (201, 0.012),
            (681, 0.006),
            (1600, 0.003),
        )
    )
    elev *= 1 + rough
    line = horizon - elev
    canvas = Image.new("L", (SPAN, horizon))
    d = ImageDraw.Draw(canvas)
    for i, u in enumerate(line):
        if u < horizon - 1:
            d.line((i, float(u), i, horizon), 255)
    # Silhouettes are deliberately interrupted by outcrops and little trees.
    for i in range(0, SPAN, rand.choice((2, 3))):
        if elev[i] > 3 and rand.random() < 0.48:
            h = rand.uniform(4, 10 + 4.3 * level) * min(1, elev[i] / 40)
            trees(d, rand, i, line[i] + h * 0.24, h, 255)
    mask = np.asarray(canvas)
    y = np.arange(horizon, dtype=np.float32)[:, None]
    rock = (
        noise(rng, 19, 5, height=horizon) * 0.42
        + noise(rng, 100, 11, height=horizon) * 0.23
        + noise(rng, 510, 36, height=horizon) * 0.13
        + noise(rng, 1000, 360, height=horizon) * 0.08
    )
    bands = noise(rng, 7, 60, height=horizon)
    mist = np.clip((y / horizon - 0.56) * 2 + 0.08 * bands + 0.1 * rock, 0, 1)
    wash = np.clip((y - line[None, :]) / 90, 0, 1)
    mist *= (wash * 0.68 + 0.32) * (0.81 if level < 2 else 0.45)
    if level == 3:
        mist *= 0.35
    toned = rgb(tint) * (1 - mist[..., None]) + rgb(haze) * mist[..., None]
    toned += (rock * 14 + bands * 1.7)[..., None]
    if level < 3:
        light = np.maximum(0, np.gradient(line) * 0.76)
        if level == 1:
            light = np.maximum(0, -np.gradient(line) * 0.6)
        light = cv2.GaussianBlur(light[None, :], (49, 1), 9)
        edge = np.clip(rock + 0.17, 0, 1) * np.clip(light * 1.2, 0, 1) * (1 - mist)
        toned += edge[..., None] * [46, 26, 12]
    return byte(toned), mask


def strata(shot, horizon):
    if shot == 0:
        forms = [
            [
                (130, 380, 520),
                (490, 262, 330),
                (799, 188, 255),
                (1047, 92, 320),
                (1222, 61, 290),
                (1485, 140, 280),
                (1880, 316, 470),
            ],
            [
                (-60, 444, 530),
                (342, 256, 266),
                (638, 154, 210),
                (831, 94, 219),
                (1380, 55, 351),
                (1620, 159, 339),
                (1850, 246, 250),
            ],
            [(28, 360, 420), (402, 125, 395), (1820, 133, 425), (1999, 277, 278)],
            [(-115, 300, 492), (120, 91, 351), (2060, 125, 377)],
        ]
        colors = ["bc7850", "745452", "354752", "142e38"]
        haze = "ffcb88"
    elif shot == 1:
        forms = [
            [(0, 228, 950), (870, 127, 470), (1360, 85, 358), (2000, 194, 450)],
            [(320, 163, 520), (1190, 54, 400), (1950, 127, 364)],
            [(30, 113, 542), (2070, 87, 400)],
        ]
        colors = ["b1623f", "814634", "402d31"]
        haze = "ffc06b"
    else:
        forms = [
            [
                (-99, 309, 563),
                (411, 160, 273),
                (710, 87, 260),
                (1160, 170, 311),
                (1572, 315, 330),
                (1840, 245, 442),
            ],
            [(-25, 371, 455), (343, 115, 315), (1031, 78, 326), (1270, 125, 252), (1760, 221, 570)],
            [(36, 215, 350), (193, 98, 445), (1831, 161, 581)],
            [(0, 62, 492), (1820, 86, 468)],
        ]
        colors = ["755c60", "544e5a", "2b4150", "152d3b"]
        haze = "ebb289"
    return [ridge(shot, i, horizon, f, c, haze) for i, (f, c) in enumerate(zip(forms, colors))]


@lru_cache(maxsize=1)
def texture():
    rng = np.random.default_rng(3460)
    grain = noise(rng, W, H, W, H) * 3.8 + noise(rng, 912, 447, W, H) * 2.3
    grain += noise(rng, 193, 113, W, H) * 1.95 + noise(rng, 70, 17, W, H) * 1.4
    # Discrete flecks in the paper, never reseeded during a shot.
    grain += np.where(grain > 10, 15, 0) - np.where(grain < -10, 11, 0)
    y, x = np.mgrid[-1 : 1 : complex(H), -1 : 1 : complex(W)].astype(np.float32)
    grain -= np.maximum(0, x * x * 0.52 + y * y * 0.48 - 0.31) ** 2 * 49
    return np.repeat(np.round(grain)[..., None].astype(np.int16), 3, axis=2)


def pine():
    """Dark repoussoir. Curved knotted trunk, twig fans and separate needles."""
    rng = Random(4826)
    tree = Image.new("RGBA", (W, H))
    d = ImageDraw.Draw(tree)

    def branch(x, y, angle, size, rad, depth):
        curve = rng.uniform(-0.42, 0.42)
        for i in range(6):
            angle += curve / 6 + rng.uniform(-0.13, 0.13)
            u, v = x + cos(angle) * size / 6, y + sin(angle) * size / 6
            w = max(1, int(rad * (1 - i * 0.056)))
            d.line((x, y, u, v), "#0b2129", w)
            d.ellipse((u - w / 2, v - w / 2, u + w / 2, v + w / 2), "#0b2129")
            if rad > 9:
                d.line((x, y + w * 0.42, u, v + w * 0.42), "#314044", 2)
            x, y = u, v
        if depth:
            for a in (rng.uniform(-0.86, -0.32), rng.uniform(0.24, 0.73)):
                branch(x, y, angle + a, size * rng.uniform(0.52, 0.86), rad * 0.54, depth - 1)
        else:
            for _ in range(51):
                p = rng.uniform(-pi, 0.08)
                r = rng.uniform(18, 55)
                dx, dy = cos(p) * r, sin(p) * r * 0.55
                col = rng.choice(("#0b2129", "#102831", "#112731"))
                d.line((x, y, x + dx, y + dy), col, rng.choice((1, 2, 3)))
                if rng.random() < 0.26:
                    d.line((x + dx * 0.64, y + dy * 0.64, x + dx + 7, y + dy - 6), col, 1)

    branch(-65, 72, 0.21, 275, 43, 5)
    branch(-56, 158, -0.43, 206, 29, 5)
    return np.array(tree)
