"""Full-raster SDR flash screening. Counts completion times, never reuses a leg."""

from collections import deque

import numpy as np

SRGB = np.arange(256, dtype=np.float64) / 255
# Map decoded BT.709 R'G'B' to sRGB and linear light with the same primaries.
LIGHT = np.where(SRGB < 0.081, SRGB / 4.5, ((SRGB + 0.099) / 1.099) ** (1 / 0.45)).astype("f")
ENCODED = np.where(LIGHT <= 0.0031308, 12.92 * LIGHT, 1.055 * LIGHT ** (1 / 2.4) - 0.055).astype(
    "f"
)
COEFF = (0.2126, 0.7152, 0.0722)


def luma(rgb, table=LIGHT):
    return sum(w * table[rgb[..., i]] for i, w in enumerate(COEFF))


class Counter:
    def __init__(self):
        self.recent = deque()
        self.maximum = 0
        self.hits = []

    def update(self, t, mask):
        while self.recent and t - self.recent[0][0] >= 1:
            self.recent.popleft()
        if not mask.any():
            return
        # Packed bitplanes retain exact pixel identity, including isolated pixels.
        bits = np.packbits(mask)
        self.recent.append((t, bits))
        if len(self.recent) <= min(3, self.maximum):
            return
        counts = np.unpackbits(np.stack([m for _, m in self.recent]), axis=1).sum(
            axis=0, dtype=np.uint16
        )
        count = int(counts.max())
        self.maximum = max(self.maximum, count)
        if count > 3:
            self.hits.append((t, count, int(counts.argmax())))


class Flash:
    def __init__(self):
        self.general = Counter()
        self.red = Counter()
        self.level = None
        self.uv = None
        self.unknown = False

    def brightness(self, t, y):
        if self.level is None:
            self.level = y.copy()
            self.prev = y
            self.direction = np.zeros(y.shape, "i1")
            self.pending = np.zeros(y.shape, "i1")
            return
        # Start a new monotone leg at each extremum. A leg can qualify only once.
        rising = y > self.prev
        falling = y < self.prev
        turn = (rising & (self.direction < 0)) | (falling & (self.direction > 0))
        np.copyto(self.level, self.prev, where=turn)
        self.direction[rising] = 1
        self.direction[falling] = -1
        qualifying = (np.abs(y - self.level) >= 0.10) & (np.minimum(y, self.level) < 0.8)
        if qualifying.any():
            pair = qualifying & (self.pending == -self.direction)
            self.general.update(t, pair)
            np.copyto(self.pending, self.direction, where=qualifying)
            self.pending[pair] = 0
            self.level[qualifying] = np.nan
        self.prev = y

    def color(self, t, r, g, b):
        total = r + g + b
        red = (total > 0) & (r >= 0.8 * total)
        x = 0.4124564 * r + 0.3575761 * g + 0.1804375 * b
        y = 0.2126729 * r + 0.7151522 * g + 0.072175 * b
        z = 0.0193339 * r + 0.119192 * g + 0.9503041 * b
        den = x + 15 * y + 3 * z
        black = den == 0
        den[black] = 1
        u, v = 4 * x / den, 9 * y / den
        if self.uv is None:
            self.uv = (u, v, red, black)
            self.origin = (u.copy(), v.copy(), red.copy())
            self.du = np.zeros_like(u)
            self.dv = np.zeros_like(v)
            self.pu = np.zeros_like(u)
            self.pv = np.zeros_like(v)
            return
        a, b, sat, dark = self.uv
        self.unknown |= bool(((black & sat) | (dark & red)).any())
        ou, ov, os = self.origin
        du, dv = u - a, v - b
        turn = ((du * self.du + dv * self.dv) < 0) | dark
        for new, old in ((ou, a), (ov, b), (os, sat)):
            np.copyto(new, old, where=turn)
        changed = (du != 0) | (dv != 0)
        np.copyto(self.du, du, where=changed)
        np.copyto(self.dv, dv, where=changed)
        xu, xv = u - ou, v - ov
        leg = (os | red) & ~(black | dark) & (xu * xu + xv * xv > 0.04)
        if leg.any():
            pair = leg & ((xu * self.pu + xv * self.pv) < 0)
            self.red.update(t, pair)
            np.copyto(self.pu, xu, where=leg)
            np.copyto(self.pv, xv, where=leg)
            self.pu[pair] = self.pv[pair] = 0
            ou[leg] = np.nan
        self.uv = (u, v, red, black)

    def frame(self, t, rgb):
        r, g, b = (LIGHT[rgb[..., i]] for i in range(3))
        self.brightness(t, 0.2126 * r + 0.7152 * g + 0.0722 * b)
        # Achromatic frames have one chromaticity. Preserve the last one as
        # the origin, then track the entire colour trajectory, including ramps
        # that cross the saturation threshold only on their final frame.
        if self.uv is None and np.array_equal(r, g) and np.array_equal(g, b):
            self.last_rgb = rgb
            return
        if self.uv is None and hasattr(self, "last_rgb"):
            self.color(t, *(LIGHT[self.last_rgb[..., i]] for i in range(3)))
        self.color(t, r, g, b)

    def finish(self, log):
        for label, counter in (("general", self.general), ("red", self.red)):
            log.observed["G04"]["max_" + label + "_per_s"] = counter.maximum
            for t, count, pixel in counter.hits:
                log.add(
                    "G04",
                    "E_FLASH_RISK",
                    count,
                    3,
                    label + "/s",
                    max(0, t * 1000 - 999),
                    t * 1000 + 1,
                    asset=f"pixel-{pixel}",
                    whole=True,
                )
        if self.unknown:
            log.pending("G04", "undefined chromaticity next to saturated red")
        log.observed["G04"]["area_review"] = "all pixels, no area exemption"
