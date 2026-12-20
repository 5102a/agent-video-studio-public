"""Synthetic dusk crossing study. Three contiguous shots at 24 fps. Render by absolute frame."""

from functools import lru_cache
from math import cos, sin
from random import Random

import cv2
import numpy as np
from PIL import Image, ImageDraw

from . import land, vessel, village
from .land import PAD, H, W, byte, texture
from .river import Water

FPS = 24
CUTS = (0, 132, 252, 432)
IDS = ("crossing", "bow", "lights")


def ease(t, start, end):
    x = max(0, min(1, (t - start) / (end - start)))
    return x * x * (3 - 2 * x)


def over(base, layer, x, y, alpha=1.0):
    x, y = round(x), round(y)
    a, b = max(0, -x), max(0, -y)
    c, d = min(layer.shape[1], base.shape[1] - x), min(layer.shape[0], base.shape[0] - y)
    if c <= a or d <= b:
        return
    part = layer[b:d, a:c]
    dst = base[y + b : y + d, x + a : x + c]
    opacity = part[:, :, 3, None].astype(np.float32) * (alpha / 255)
    dst[:] = dst * (1 - opacity) + part[:, :, :3] * opacity


def crop(arr, offset):
    return cv2.getRectSubPix(
        arr, (W, arr.shape[0]), (PAD + offset + (W - 1) * 0.5, (arr.shape[0] - 1) * 0.5)
    )


def halo(base, x, y, radius, light):
    r = int(radius * 2)
    a, b = max(0, int(x) - r), max(0, int(y) - r)
    c, d = min(base.shape[1], int(x) + r), min(base.shape[0], int(y) + r)
    if a < c and b < d:
        v, u = np.mgrid[b:d, a:c].astype(np.float32)
        s = np.exp(-np.hypot(u - x, v - y) * 3 / radius)
        base[b:d, a:c] = byte(base[b:d, a:c] + s[..., None] * light)


def birds(im, t, shot):
    rng = Random(17)
    for i in range(11 if shot == 0 else 7):
        size = rng.uniform(7, 21)
        x = (1500 if shot == 0 else 960) + i * 43 - t * (105 if shot == 0 else 57) + 30 * sin(i)
        y = (171 if shot == 0 else 208) - i * 5 + 37 * sin(i * 12.08) + 14 * sin(i + t * 0.71)
        if i > 5:
            y += (i - 5) * 20
        s = 0.5 + 0.5 * sin(t * (6 + size / 9) + i * 1.4)
        h = 1.04 * s - 0.52
        pts = [
            (x - size, y - h * size),
            (x - size * 0.53, y - size * (h * 0.62 + 0.17)),
            (x, y),
            (x + size * 0.48, y - size * (h * 0.54 + 0.08)),
            (x + size, y - size * h * 0.69),
            (x + size * 0.39, y - size * (h * 0.43 - 0.09)),
            (x, y + size * 0.17),
            (x - size * 0.5, y - size * (h * 0.5 + 0.02)),
        ]
        cv2.fillPoly(
            im, [np.rint(np.array(pts) * 16).astype(np.int32)], (30, 37, 38), cv2.LINE_AA, 4
        )


@lru_cache(maxsize=1)
def lettering():
    # A neutral geometric colophon, held back until the lanterns have settled.
    plate = Image.new("RGBA", (256, 436))
    d = ImageDraw.Draw(plate)
    for x, top, bottom in ((40, 32, 220), (104, 84, 284), (168, 140, 216)):
        d.rounded_rectangle((x, top, x + 28, bottom), 8, fill="#ffedbd")
    d.rectangle((148, 345, 195, 403), fill="#c23822")
    d.rectangle((151, 348, 192, 400), outline="#ffcf94", width=2)
    d.ellipse((162, 366, 182, 386), fill="#ffe0ab")
    out = np.array(plate)
    rng = np.random.default_rng(55)
    n = land.noise(rng, 145, 322, 256, 436)
    out[:, :, 3] = byte(out[:, :, 3] * np.clip(1.12 + n * 0.22, 0, 1))
    return out


def spray(img, t, trans):
    """Backlit drops on short ballistic arcs released by the bow."""
    rng = Random(246)
    a, b = trans @ [870, 792, 1]
    for _ in range(114):
        span = rng.uniform(0.24, 0.61)
        age = (t + rng.random()) % span
        px = a + rng.uniform(-31, 33) - age * rng.uniform(210, 455)
        py = b + 50 + rng.uniform(-6, 11) + 430 * age * (age - span)
        if 0 < py < H and 0 < px < W:
            r = rng.uniform(0.3, 2.15) * sin(3.14159 * age / span)
            cv2.circle(
                img,
                (int(px * 16), int(py * 16)),
                max(1, int(r * 16)),
                (255, 224, 152),
                -1,
                cv2.LINE_AA,
                4,
            )


class Shot:
    def __init__(self, idx):
        self.idx = idx
        self.line = (557, 376, 538)[idx]
        self.sky = land.sky(idx, self.line)
        self.hills = land.strata(idx, self.line)
        self.water = Water(idx, self.line)
        if idx == 2:
            town, lights = village.render()
            self.lights = cv2.resize(np.asarray(lights), (1000, 350), interpolation=cv2.INTER_AREA)
            self.town = cv2.resize(np.asarray(town), (1000, 350), interpolation=cv2.INTER_AREA)
            self.bough = land.pine()[:510, :1020].copy()
        texture()

    def bank(self, t):
        cam = t * (5 if self.idx == 0 else 13 if self.idx == 1 else 3)
        field = crop(self.sky, cam)
        for i, (colors, mask) in enumerate(self.hills):
            pos = cam * (1.6 + i * 0.86)
            view = crop(colors, pos)
            opacity = crop(mask, pos)
            # Cross-fade only the sub-pixel ridge edge.
            core = cv2.compare(opacity, 255, cv2.CMP_EQ)
            cv2.copyTo(view, core, field)
            edge = np.where((opacity > 0) & (opacity < 255))
            weight = opacity[edge][:, None] / 255.0
            field[edge] = field[edge] * (1 - weight) + view[edge] * weight
        if self.idx == 2:
            x = 1002 - 5.6 * t
            over(field, self.town, x, self.line - 342)
            for left, right, at in [
                (0, 271, 2.6),
                (271, 468, 2.1),
                (468, 640, 1.76),
                (640, 790, 1.54),
                (790, 1000, 2.25),
            ]:
                k = ease(t, at, at + 0.7)
                if k == 0:
                    continue
                over(
                    field,
                    self.lights[:, left:right],
                    x + left,
                    self.line - 342,
                    k * (0.964 + 0.036 * sin(t * 4 + left)),
                )
                if left > 0:
                    halo(
                        field,
                        x + (left + right) / 2,
                        self.line - 42,
                        124,
                        np.array([44, 18, 4]) * k,
                    )
        if self.idx != 1:
            birds(field, t, self.idx)
        return field

    def frame(self, frame):
        idx = self.idx
        if not CUTS[idx] <= frame < CUTS[idx + 1]:
            raise ValueError("frame outside shot")
        t = (frame - CUTS[idx]) / FPS
        u = t / ((CUTS[idx + 1] - CUTS[idx]) / FPS)
        field = self.bank(t)
        x = (539 + 471 * u, 193 + 543 * u, 551 + 558 * u - 63 * u * u)[idx]
        y = (694 + 4 * u, 701 - 17 * u, 671 - 59 * u)[idx] + 2.5 * sin(frame * 0.083)
        scale = (0.586 + 0.044 * u, 2.22 - 0.24 * u, 0.468 - 0.134 * u)[idx]
        resolution = 3 if idx == 1 else 2
        detailed = np.asarray(vessel.paint(frame / FPS, idx == 2, resolution))
        boat = cv2.resize(detailed, (1000, 850), interpolation=cv2.INTER_AREA)
        # Local reflection uses the boat's own plane; only the hull rocks.
        light = (
            0.035
            + 0.91 * ease(frame / FPS, 8.29, 8.76)
            + 0.11 * ease(frame / FPS, 8.45, 8.60) * (1 - ease(frame / FPS, 8.60, 9.12))
        )
        water = self.water.shade(
            field, t, self.water.axis - t * (5 if idx == 0 else 13 if idx == 1 else 3)
        )
        water = self.water.wake(water, t, boat, x, y, scale, light)
        img = np.concatenate((field, water), axis=0)
        deg = 1.11 * sin(frame * 0.061) + 0.27 * cos(frame * 0.148)
        trans = cv2.getRotationMatrix2D((500, 810), deg, scale)
        trans[:, 2] += [x - 500, y - 810]
        mapping = trans.copy()
        if idx == 1:
            mapping[:, :2] /= resolution
            source = detailed
        else:
            source = boat
        layer = cv2.warpAffine(source, mapping, (W, H), flags=cv2.INTER_LINEAR)
        left, right = max(0, int(x - 520 * scale)), min(W, int(x + 520 * scale))
        top, bottom = max(0, int(y - 830 * scale)), min(H, int(y + 50 * scale))
        over(img, layer[top:bottom, left:right], left, top)
        lx, ly = trans @ [820 + 4 * sin(frame / FPS * 2.8), 585, 1]
        halo(img, lx, ly, 91 * scale, np.array([165, 89, 19]) * light)
        if idx == 1:
            spray(img, t, trans)
        if idx == 2:
            over(img, self.bough, -325 - int(t * 17), -107)
            if t >= 4.1:
                k = ease(t, 4.1, 5.55)
                over(img, lettering(), 283, 158, k)
        return cv2.add(img, texture(), dtype=cv2.CV_8U)
