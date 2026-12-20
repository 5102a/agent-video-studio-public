"""Moving water with a reflected bank, sky glints and local bow waves."""

from math import cos, sin

import cv2
import numpy as np

from .land import H, W, byte, noise, rgb


class Water:
    def __init__(self, shot, line):
        self.line = line
        self.shot = shot
        self.h = H - line
        # Depth and falloff are constant across a scanline. Only the two
        # OpenCV remap coordinates need dense, contiguous grids.
        self.y = np.arange(self.h, dtype=np.float32)[:, None]
        self.x = np.broadcast_to(np.arange(W, dtype=np.float32), (self.h, W)).copy()
        self.depth = (self.y + 2) / self.h
        rng = np.random.default_rng(319 + shot)
        self.fields = []
        for m, n, speed, weight in [
            (25, 69, 0.91, 0.50),
            (44, 162, 1.46, 0.51),
            (108, 303, 2.06, 0.29),
        ]:
            a, b = [noise(rng, m, n, W, self.h) for _ in range(2)]
            self.fields.append((a, b, speed, weight))
        self.dist = (self.h - 1) * np.sqrt(self.depth)
        self.dist -= self.dist[0, 0]
        self.dist = np.broadcast_to(self.dist, self.x.shape).copy()
        self.axis = [1170, 1580, 735][shot]
        fall = [
            ("d69357", "24424a", "0c2631"),
            ("c57a3b", "663834", "152831"),
            ("855b4c", "234457", "0b2432"),
        ][shot]
        haze = np.clip((self.depth - 0.36) / 0.76, 0, 1)[..., None]
        light = np.exp(-self.depth * 6.1)[..., None]
        self.base = (rgb(fall[1]) * (1 - haze) + rgb(fall[2]) * haze) * (1 - light) + light * rgb(
            fall[0]
        )
        self.tint = [rgb("ffbb60"), rgb("ffac48"), rgb("c78050")][shot]
        self.luma = [rgb("fff4bd"), rgb("ffe598"), rgb("ffb567")][shot]
        self.lens = [1, 0.98, 0.26][shot]
        self.ratio = (0.78 - self.depth * 0.6)[..., None]
        self.base *= 1 - self.ratio
        self.amp = 2.7 + 33 * self.depth
        self.radius = (58 + 176 * self.depth + (shot == 1) * 171) * 1.34

    def shade(self, shore, t, cx):
        # Advect three independent quadrature pairs. Perspective compresses the
        # far waves and leaves a broken path of sky colour across the troughs.
        p = np.zeros_like(self.x)
        q = np.zeros_like(p)
        for a, b, speed, weight in self.fields:
            ph = t * speed
            p += (a * cos(ph) + b * sin(ph)) * weight
            q += (b * cos(ph) - a * sin(ph)) * weight
        p = cv2.remap(p, self.x, self.dist, cv2.INTER_LINEAR)
        q = cv2.remap(q, self.x, self.dist, cv2.INTER_LINEAR)
        z = self.depth
        ripple = p * 0.60 + q * 0.36
        amp = self.amp
        self.dx = (p + 0.33 * q) * amp
        self.dy = q * amp * 0.21
        opposite = cv2.remap(
            shore,
            self.x + self.dx,
            self.line - 1 - self.y * 0.92 + self.dy,
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        )
        out = opposite * self.ratio + self.base
        # Match the mixed float32 / integer promotion before rounding.
        for channel, gain in enumerate((16, 14, 11)):
            out[..., channel] += np.multiply(ripple, gain, dtype=np.float64)
        smear = self.x - cx + self.dx * 1.9
        pool = np.exp(-np.square(smear / self.radius))
        core = np.clip((q * 0.73 - p * 0.51 - 0.17) * 4, 0, 1)
        fleck = np.clip((q - p * 0.94 - 1.05) * 5, 0, 1)
        reflect = pool * (0.34 + core * 0.45 + fleck * 0.18) * self.lens
        glints = fleck * pool * self.lens * 0.66
        remaining = 1 - reflect
        for channel in range(3):
            plane = out[..., channel]
            plane *= remaining
            plane += self.tint[channel] * reflect
            plane += self.luma[channel] * glints
        # Distinct warm windows scatter below the town.
        if self.shot == 2:
            radiance = np.clip((opposite[:, :, 0].astype(np.float32) - 138) / 110, 0, 1) * (
                self.x > 984
            )
            out += (radiance * 0.65)[..., None] * rgb("f98524")
            fade = max(0, min(1, (t - 1.45) * 0.72))
            if fade:
                lights = 0.36 * core + fleck
                tint = rgb("ff983c")
                for x0, y0 in [(1180, 145), (1540, 102), (1790, 190)]:
                    drift = (self.x - x0 + self.dx * 2.1) / (23 + z * 32)
                    path = np.exp(-(drift ** 2) - self.y / y0)
                    strength = path * lights * fade
                    for channel in range(3):
                        out[..., channel] += strength * tint[channel]
        return byte(out)

    def wake(self, water, t, hull, x, y, scale, lantern):
        z = self.y + self.line - y
        xx = (self.x - x - self.dx * 0.36) / scale
        below = z >= 0
        height = np.maximum(0, z) / scale
        shadow = cv2.remap(
            hull,
            500 + xx + self.dx / scale,
            797 - height + self.dy / scale * 1.2,
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
        )
        a = shadow[:, :, 3].astype(np.float32) / 255 * below * np.exp(-height / 490)
        out = np.empty_like(water, dtype=np.float32)
        transmission = 1 - a * 0.76
        for channel in range(3):
            out[..., channel] = (
                water[..., channel] * transmission + shadow[..., channel] * a * 0.65
            )
        glint = (
            np.exp(-(((xx - 320 + self.dx / scale) / (18 + height * 0.14)) ** 2) - height / 142)
            * below
        )
        glint *= 1.1 + np.clip(self.dy / 4, -0.9, 0.6)
        for channel, color in enumerate(rgb("ff9639")):
            out[..., channel] += glint * color * lantern
        # A shallow V following the bow, widening and losing foam astern.
        behind = 373 - xx
        side = z / scale + 12 - 0.087 * behind
        trail = np.clip((behind + 24) / 65, 0, 1) * np.clip((1480 - behind) / 1140, 0, 1)
        w = 4 + 0.007 * np.maximum(0, behind)
        crest = np.exp(
            -np.square((side + self.dy * 0.58 / scale + np.sin(xx * 0.033 + t * 5) * 2) / w)
        )
        spray = np.clip(0.65 + np.sin(xx * 0.12 + t * 4 + self.dy * 0.36) * 0.46, 0.12, 1)
        crest *= np.clip((xx + 224) / 620, 0, 1)
        foam = crest * spray * trail * 0.86
        remaining = 1 - foam
        for channel, color in enumerate(rgb("ffdf9f" if self.shot < 2 else "afc9bc")):
            out[..., channel] *= remaining
            out[..., channel] += foam * color
        contact = np.exp(-np.square((z / scale + 3 + self.dy * 0.15) / 15)) * np.clip(
            (374 - np.abs(xx)) / 90, 0, 1
        )
        out *= 1 - contact[..., None] * 0.56
        return byte(out)
