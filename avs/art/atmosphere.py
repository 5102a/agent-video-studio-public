"""Optional BGR animation layers. Only absolute time and explicit inputs affect a frame."""
from functools import lru_cache
from math import cos, isfinite, pi, sin
from random import Random

import cv2 as cv
import numpy as np


def flight(image, elapsed, *, origin, destination, seconds, span=38, count=5,
           color=(55, 51, 42), seed=23):
    """Project a loose flock along a flight path, delaying following birds.

    The first bird travels from origin to destination in seconds. Put the
    endpoints outside the frame for entries and exits. span is in pixels.
    """
    if (type(count) is not int or not 1 <= count <= 128 or not isfinite(elapsed)
            or not 0 < seconds <= 1800 or not 0 < span <= 4096):
        raise ValueError("invalid flight parameters")
    x0, y0 = origin
    x1, y1 = destination
    direction = 1 if x1 >= x0 else -1
    rng = Random(seed)
    for i in range(count):
        depth, delay, height, phase = (rng.random() for _ in range(4))
        t = elapsed - i * (.18 + delay * .13)
        u = t / seconds
        if not 0 <= u <= 1:
            continue
        cycle = t * (2.2 + .9 * depth) + phase
        glide = max(0., min(1., (cos(t * 1.7 - phase * 3) + .18) * 2))
        flap = (1 - glide) * sin(2 * pi * cycle) + glide * .22
        bank = .45 * sin(5*u - phase)
        r = span * (.36 + .19*depth) * (1 - .24*u)
        x = x0 + (x1-x0)*u
        y = (y0 + (y1-y0)*u - span * 1.8*sin(pi*u) + span*(height-.5)*min(4,i)
             + r*(.10*flap + .28*sin(t*2.1+phase)))
        shade = tuple(min(255, round(v + 26*(1-depth))) for v in color)

        def feather(pts, x=x, y=y, r=r, shade=shade):
            points = [(round(x + direction*r*a), round(y + r*b)) for a, b in pts]
            cv.fillPoly(image, [np.int32(points)], shade, cv.LINE_AA)

        feather([(.46, -.04), (.19, -.13), (-.31, -.04), (-.61, -.16),
                 (-.47, 0), (-.6, .14), (-.27, .06), (.15, .09)])
        for side in (-1, 1):
            reach = .68 + side * bank * .34
            tip = .80 * flap + side * bank * .57
            # A bent elbow, long primary feathers and a narrow trailing edge.
            feather([(.14, 0), (.09 + side*reach*.58, -.3 - tip*.37),
                     (-.14 + side*reach, -tip),
                     (.01 + side*reach*.51, -.12 - tip*.38), (-.17, .03)])


@lru_cache(maxsize=4)
def _field(kind, width, height):
    # Produce one time-independent threshold map; no per-frame flicker.
    grid = np.random.default_rng(513)
    y, x = np.indices((height, width), np.float32)
    x, y = x/width, y/height
    if kind == "ink":
        distance = np.hypot((x-.435)*width/height, y-.42)
    else:
        distance = x + .07*np.sin(y*5)
    for size, amp in [(5, .052), (13, .027), (33, .013), (96, .006)]:
        tile = grid.standard_normal((size, size), dtype=np.float32)
        distance += amp * cv.resize(tile, (width, height), interpolation=cv.INTER_CUBIC)
    return cv.normalize(distance, None, 0., 1., cv.NORM_MINMAX)


def transition(previous, current, kind, phase):
    """Composite two BGR frames with an eased, spatial or direct cut."""
    if (previous.shape != current.shape or not 0 <= phase <= 1
            or kind not in ("cut", "dissolve", "ink", "mist")):
        raise ValueError("invalid frames, transition or phase")
    if kind == "cut" or phase == 1:
        return current
    if phase == 0:
        return previous
    if kind == "dissolve":
        u = phase*phase*(3-2*phase)
        return cv.addWeighted(previous, 1-u, current, u, 0)
    h, w = current.shape[:2]
    soft = .085 if kind == "ink" else .27
    x = np.clip((phase*(1+soft)-_field(kind,w,h))/soft, 0, 1)
    alpha = (x*x*(3-2*x))[:, :, None]
    return (previous*(1-alpha) + current*alpha + .5).astype(np.uint8)
