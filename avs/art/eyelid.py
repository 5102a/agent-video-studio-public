"""Local eyelid painting on a fresh illustration plate. Requires NumPy only."""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Eyelid:
    """Ordered (x, upper y, lower y, shut y, lash radius) knots in plate pixels.

    Skin samples run left to right. Ink and skin coordinates refer to the
    untouched plate. Pixel channel order is preserved, including BGR.
    """

    knots: tuple[tuple[float, ...], ...]
    skin: tuple[tuple[int, int], ...]
    ink: tuple[int, int]

    def paint(self, image: np.ndarray, amount: float) -> None:
        """Occlude the original eye in place. Start each frame from a copy."""
        if not 0 <= amount <= 1:
            raise ValueError("Closure must be in [0, 1]")
        if amount == 0:
            return
        xs, upper, lower, shut, radius = np.asarray(self.knots, dtype=float).T
        h, w, _ = image.shape
        if (np.any(np.diff(xs) <= 0) or np.any(upper > shut)
                or np.any(shut > lower) or np.any(radius < 0)
                or xs[0] < 0 or xs[-1] >= w or upper.min() < 0 or lower.max() >= h):
            raise ValueError("Invalid eyelid contours")
        x = np.arange(int(xs[0]), int(xs[-1]) + 1)
        y0 = max(0, int(upper.min() - 3 * radius.max() - 2))
        y1 = min(h, int(lower.max() + 3 * radius.max() + 3))
        y = np.arange(y0, y1)[:, None]
        roi = image[y0:y1, x[0]:x[-1]+1]
        top, base, closed, r = (np.interp(x, xs, a) for a in (upper, lower, shut, radius))
        lid = top + (closed - top) * amount
        rim = base + (closed - base) * amount
        samples = np.asarray(self.skin)
        sx, sy = samples.T
        ix, iy = self.ink
        if (not (0 <= ix < w and 0 <= iy < h)
                or np.any(sx < 0) or np.any(sx >= w) or np.any(np.diff(sx) <= 0)
                or np.any(sy < 0) or np.any(sy >= h)):
            raise ValueError("Invalid eyelid samples")
        colors = image[sy, sx].astype(float)
        skin = np.stack([np.interp(x, sx, c) for c in colors.T], axis=-1)
        ink = image[iy, ix].astype(float)

        # Repaint the swept region with a feathered edge, preserving the
        # unoccluded iris and glint at their exact original coordinates.
        def ramp(a):
            return np.clip(a, 0, 1)

        envelope = ramp((y - top + 2*r + 2.8)/2) * ramp((base + r + 2.5 - y)/2)
        opening = ramp(y - lid + .5) * ramp(rim - y + .5) * ramp(rim - lid)
        # A lash may taper away while the eye still needs skin coverage.
        strength = min(1., amount * 5)
        coverage = ramp(np.maximum(base - top, r * 2))
        mask = (envelope * (1 - opening) * strength * coverage)[..., None]
        depth = ramp((y - top) / np.maximum(1., base - top))
        tone = skin * (.96 + .08 * depth[..., None])
        # Reuse nearby paper grain to keep the repainted area in the plate.
        source = image[np.clip(y + y1 - y0, 0, h - 1), x].astype(float)
        grain = source - np.roll(source, 1, axis=1)
        tone += np.clip(grain, -7, 7) * .32
        # A faint fold follows the upper lid with a shorter excursion.
        fold = top + .22 * (lid - top) - r
        shade = .105 * amount * np.exp(-.5 * ((y - fold) / .95)**2)
        tone += (ink - tone) * shade[..., None]
        painted = roi + (tone - roi) * mask

        # A soft contact shadow and a tapered ink stroke travel with the lid.
        d = y - lid
        shadow = .22 * np.exp(-.5 * ((d - .45*r) / (r + 1.2))**2)
        lash = .94 * np.exp(-.5 * (d / (.41 + .49*r))**2)
        contact = ramp(1.8 * r + .6 - np.abs(d))
        line = ((lash + shadow * (1 - lash)) * strength * ramp(r * 2) * contact)[..., None]
        roi[:] = np.clip(np.rint(painted + (ink - painted) * line), 0, 255)
