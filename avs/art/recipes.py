"""Seekable 640 x 360 RGB motion studies. All times are shot-local phases."""

from functools import wraps
from itertools import pairwise
from math import cos, exp, hypot, sin, tau
from random import Random

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from . import font

_SIZE = (1280, 720)  # Draw paths at double resolution.
_INK = "#11142c"
_PAPER = "#fff4da"
_LIME = "#d5ff59"
_CORAL = "#ff603d"
_MINT = "#62f7da"


def _shot(paint):
    @wraps(paint)
    def frame(t, *args, **kwargs):
        if not 0 <= t < 1:
            raise ValueError("expected 0 <= t < 1")
        return paint(t, *args, **kwargs).resize((640, 360), Image.Resampling.LANCZOS)
    return frame


def _ease(u):
    u = min(1, max(0, u))
    return u * u * (3 - 2 * u)


def _sky(top, bottom):
    ramp = Image.linear_gradient("L").resize(_SIZE)
    return ImageOps.colorize(ramp, top, bottom)


def _dot(d, x, y, r, color=None, outline=None, width=2):
    d.ellipse((x - r, y - r, x + r, y + r), color, outline, width)


def _word(d, pos, text, size, color, bold=True):
    face = font(size, bold)
    x0, y0, x1, y1 = d.textbbox((0, 0), text, font=face)
    d.text((pos[0] - (x1 + x0) / 2, pos[1] - (y1 + y0) / 2), text, color, face)


@_shot
def reveal(t, text="BLOOM", stagger=.055):
    image = _sky("#6122be", "#311281")
    d = ImageDraw.Draw(image)
    for i in range(19):
        x = 64 + 64 * i
        height = 74 + 46 * sin(8 * t + i * .4)
        d.line((x, 102, x, 102 + height), "#9754fb", 5)
    face = font(252, True)
    widths = [face.getlength(c) + 5 for c in text]
    x = (1280 - sum(widths)) / 2
    strip = Image.new("L", (1280, 218))
    letters = ImageDraw.Draw(strip)
    for i, (letter, width) in enumerate(zip(text, widths)):
        u = _ease((t - stagger * i) / .26)
        letters.text((x, 209 + (1 - u) * 230), letter, 255, face, anchor="ls")
        x += width
    image.paste(_PAPER, (0, 255, 1280, 473), strip)
    d.line((98, 484, 1182, 484), "#a579ef", 3)
    _dot(d, 98 + 1084 * _ease(t / .65), 484, 12, _LIME)
    _word(d, (640, 587), "IN SEASON", 32, _LIME)
    return image


@_shot
def stretch(t, lag=.23, color=_CORAL):
    if not 0 <= lag <= .43:
        raise ValueError("expected lag in [0, .43]")
    image = Image.new("RGB", _SIZE, _PAPER)
    d = ImageDraw.Draw(image)
    for x in range(120, 1170, 40):
        h = 40 if x % 200 == 120 else 15
        d.line((x, 570, x, 570 + h), _INK, 4)
    for i, shade in enumerate((_INK, "#ffa040", color)):
        phase = t - i * .045
        left = 100 + 808 * _ease((phase - lag) / .48)
        right = 370 + 808 * _ease(phase / .48)
        y = 335 - i * 27
        d.rounded_rectangle((left, y, right, y + 206), 103, shade)
        if i == 2:
            d.line((left + 86, y + 103, right - 73, y + 103), _PAPER, 15)
            d.line([(right - 130, y + 45), (right - 71, y + 103),
                    (right - 130, y + 161)], _PAPER, 15, joint="curve")
    _word(d, (249, 162), "ELASTIC", 64, _INK)
    return image


@_shot
def morph(t, lobes=5):
    image = _sky("#ffb699", "#ff7459")
    d = ImageDraw.Draw(image)
    # Same polar samples for the disk, rounded square and flower.
    for i, color in enumerate(("#c33748", "#f94432", _PAPER, _INK)):
        a = 3 * ((t - i * .022) % 1)
        k = int(a)
        u = _ease(a - k)
        points = []
        for j in range(300):
            theta = tau * j / 300
            radii = (202, 184 / (cos(theta)**8 + sin(theta)**8)**.125,
                     186 + 66 * cos(lobes * theta), 202)
            r = radii[k] * (1 - u) + radii[k + 1] * u
            angle = theta + tau * t
            points.append((538 + i * 65 + r * cos(angle), 388 - i * 20 + r * sin(angle)))
        d.polygon(points, color)
    _dot(d, 733, 328, 63, "#ffc582")
    return image


@_shot
def cursor(t, label="Play", click=.4):
    image = _sky("#dbf9dc", "#84e6cd")
    d = ImageDraw.Draw(image)
    for x in range(40, 1280, 48):
        for y in range(24, 720, 48):
            _dot(d, x, y, 2, "#57b5a7")
    u = _ease((t - click + .35) / .32) - _ease((t - click - .23) / .35)
    x, y = 1090 - 276 * u, 653 - 238 * u
    push = 18 * exp(-((t - click) / .05)**2)
    d.rounded_rectangle((337, 256, 943, 504), 122, _INK)
    d.rounded_rectangle((337, 230 + push, 943, 474 + push), 122,
                        _LIME if t >= click else _PAPER, _INK, 8)
    d.polygon([(439, 305 + push), (439, 399 + push), (512, 352 + push)], _INK)
    _word(d, (675, 352 + push), label, 104, _INK)
    if click < t < click + .24:
        p = (t - click) / .24
        _dot(d, 814, 415, 30 + 184 * p, outline="white", width=round(13 * (1 - p)))
    d.polygon([(x, y), (x + 141, y + 86), (x + 84, y + 99), (x + 56, y + 153)],
              _INK, "white", 8)
    return image


def _horizon(night):
    sky, sea, sun = (("#11104b", "#694ed4", _MINT) if night else
                     ("#ff7c50", "#ffce85", _PAPER))
    image = _sky(sky, sea)
    d = ImageDraw.Draw(image)
    _dot(d, 640, 320, 143, sun)
    for i in range(12):
        y = 370 + i * 30
        d.rectangle((0, y, 1280, y + 10 + i * 2), sky)
        span = 115 - 7 * i + 18 * sin(i * 2)
        d.line((640 - span, y, 640 + span, y), sun, 6)
    return image


@_shot
def portal(t, sides=6):
    if sides < 3:
        raise ValueError("portal needs at least three sides")
    image = _horizon(True)
    d = ImageDraw.Draw(image)
    # The apothem must clear every corner even on the last frame of a 12-frame take.
    outer = (hypot(640, 360) + 10) / cos(tau / (2 * sides))
    radius = 47 + (outer - 47) * min(1, t * 12 / 11)**2
    for scale in (3.3, 2.45, 1.84, 1.4, 1.12, 1):
        ring = []
        for i in range(sides):
            a = tau * i / sides + t * .85 + .24 * scale
            ring.append((640 + scale * radius * cos(a), 360 + scale * radius * sin(a)))
        d.line(ring + ring[:1], _MINT if scale == 1 else "#b29cff", 16 if scale == 1 else 5)
    mask = Image.new("L", _SIZE)
    ImageDraw.Draw(mask).polygon(ring, 255)
    image.paste(_horizon(False), mask=mask)
    return image


@_shot
def wipe(t, slope=.42):
    image = _horizon(False)
    pad = 360 * abs(slope) + 90
    x = -pad + (1280 + 2 * pad) * _ease(t)
    def edge(y):
        return x + slope * (360 - y)
    mask = Image.new("L", _SIZE)
    ImageDraw.Draw(mask).polygon([(0, 0), (edge(0), 0), (edge(720), 720), (0, 720)], 255)
    image.paste(_horizon(True), mask=mask)
    d = ImageDraw.Draw(image)
    for gap, width, color in ((0, 30, _PAPER), (46, 10, _INK), (66, 4, _INK)):
        d.line((edge(0) + gap, 0, edge(720) + gap, 720), color, width)
    return image


@_shot
def particle_type(t, text="DUST", seed=17):
    image = _sky("#0a1130", "#392378")
    d = ImageDraw.Draw(image)
    mask = Image.new("L", _SIZE)
    _word(ImageDraw.Draw(mask), (640, 360), text, 365, 255)
    rng = Random(seed)
    for x in range(0, 1280, 9):
        for y in range(0, 720, 9):
            if mask.getpixel((x, y)) < 128:
                continue
            a = rng.random() * tau
            r = rng.uniform(85, 600)
            progress = _ease((t - rng.uniform(0, .28)) / .34)
            spread = r * (1 - progress)
            color = rng.choice((_MINT, "#abc7ff", "white", "#a776ff"))
            _dot(d, x + spread * cos(a), y + spread * sin(a), rng.uniform(2, 6), color)
    return image


@_shot
def emitter(t, count=900, seed=35):
    image = _sky("#140e2a", "#40173b")
    d = ImageDraw.Draw(image)
    rng = Random(seed)
    for _ in range(count):
        age = (t + rng.random()) % 1
        vx, vy = rng.uniform(-640, 640), rng.uniform(820, 1470)
        x = 640 + vx * age
        y = 645 - vy * age + 1060 * age**2
        color = rng.choice(("#ff4138", "#fa7191", "#ffb344", _PAPER))
        r = rng.uniform(1, 10) * (1 - age)
        d.line((x, y, x - .02 * vx, y + .02 * (vy - 2120 * age)), color, int(r + 1))
    image = Image.blend(image, image.filter(ImageFilter.GaussianBlur(14)), .22)
    _dot(ImageDraw.Draw(image), 640, 645, 32, _PAPER)
    return image


@_shot
def counter(t, start=0, end=100, unit="%"):
    image = Image.new("RGB", _SIZE, _INK)
    d = ImageDraw.Draw(image)
    progress = _ease(t / .85)
    for i in range(81):
        angle = tau * (.39 + .72 * i / 80)
        r = 240 if i % 10 else 215
        d.line((640 + r * cos(angle), 360 + r * sin(angle),
                640 + 293 * cos(angle), 360 + 293 * sin(angle)),
               _LIME if i < progress * 81 else "#414364", 10)
    value = round(start + (end - start) * progress)
    _word(d, (640, 357), f"{value}{unit}", 142, _PAPER)
    _word(d, (640, 570), "CAPACITY", 29, _LIME)
    return image


@_shot
def stroke(t, turns=3, color=_CORAL):
    image = Image.new("RGB", _SIZE, "#f0eadc")
    d = ImageDraw.Draw(image)
    for x in range(0, 1280, 64):
        d.line((x, 0, x, 720), "#dbd6cb", 2)
    for y in range(0, 720, 64):
        d.line((0, y, 1280, y), "#dbd6cb", 2)
    path = []
    for j in range(601):
        a = tau * j / 600
        path.append((640 + 475 * cos(a), 360 + 217 * sin(turns * a + .65)))
    d.line(path, "#cfc6b6", 12)
    lengths = [hypot(b[0] - a[0], b[1] - a[1]) for a, b in pairwise(path)]
    remaining = sum(lengths) * _ease(t / .93)
    visible = [path[0]]
    for a, b, length in zip(path, path[1:], lengths):
        if remaining < length:
            u = remaining / length
            visible.append((a[0] + u * (b[0] - a[0]), a[1] + u * (b[1] - a[1])))
            break
        visible.append(b)
        remaining -= length
    d.line(visible, color, 29, joint="curve")
    _dot(d, *visible[-1], 31, _INK)
    _dot(d, *visible[-1], 13, _PAPER)
    return image


@_shot
def loop(t, petals=12):
    image = _sky("#102840", "#074a4b")
    d = ImageDraw.Draw(image)
    for i in range(petals):
        angle = tau * (i / petals + t)
        radius = 153 + 36 * sin(angle * 3 + t * tau)
        x, y = 640 + radius * cos(angle), 360 + radius * sin(angle)
        _dot(d, x, y, 129, outline=_MINT, width=5)
        _dot(d, x, y, 12, _PAPER)
    _dot(d, 640, 360, 49, _LIME)
    return image


@_shot
def shader(t, strength=22, text="ECHO"):
    # Displace each horizontal strip and offset color channels before grading.
    field = Image.new("L", _SIZE)
    _word(ImageDraw.Draw(field), (640, 360), text, 329, 240)
    warped = Image.new("L", _SIZE)
    for y in range(0, 720, 4):
        dx = round(strength * (sin(y / 41 + tau * t) + .3 * cos(y / 14 - tau * t)))
        warped.paste(field.crop((0, y, 1280, y + 3)), (dx, y))
    rgb = []
    for shift, floor in ((-18, 21), (0, 12), (18, 48)):
        plane = Image.new("L", _SIZE)
        plane.paste(warped, (shift, 0))
        rgb.append(plane.point(lambda v, floor=floor: min(255, floor + v)))
    image = Image.merge("RGB", rgb)
    shade = Image.radial_gradient("L").resize(_SIZE).point(lambda v: v * v // 420)
    image.paste(_INK, (0, 0, *_SIZE), shade)
    return image


@_shot
def trail(t, samples=64, span=.29):
    if samples < 2:
        raise ValueError("trail needs at least two samples")
    image = _sky("#131033", "#321459")
    d = ImageDraw.Draw(image)
    for j in range(samples):
        u = j / (samples - 1)
        angle = tau * (t - span * (1 - u))
        x, y = 640 + 451 * cos(angle), 360 + 190 * sin(2 * angle)
        color = (int(64 + 180 * u), int(27 + 190 * u**3), int(100 + 144 * u))
        _dot(d, x, y, 12 + 69 * u, color)
    _dot(d, x, y, 68, _PAPER)
    _dot(d, x, y, 28, _INK)
    return image


@_shot
def beat(t, beats=(0, .2, .4, .5, .6, .8)):
    if not beats:
        raise ValueError("beat needs at least one onset")
    image = Image.new("RGB", _SIZE, "#ff5439")
    d = ImageDraw.Draw(image)
    for i in range(29):
        delay = abs(i - 14) * .009
        age = min((t - b - delay) % 1 for b in beats)
        pulse = exp(-13 * age)
        x = 108 + i * 38
        height = 23 + (86 + 140 * cos(i * .44)**2) * pulse
        d.rounded_rectangle((x, 360 - height, x + 24, 360 + height), 12,
                            _PAPER if pulse > .46 else _INK)
    for b in beats:
        _dot(d, 120 + 1040 * b, 624, 9, _INK)
    _dot(d, 120 + 1040 * t, 624, 15, _PAPER)
    return image


@_shot
def pseudo_3d(t, layers=15, twist=.14):
    image = _sky("#ffdc9e", "#ff987a")
    d = ImageDraw.Draw(image)
    d.ellipse((312, 560, 968, 661), "#df775c")
    # Orthographic projection. Stack horizontal slabs from bottom to top.
    for j in range(layers):
        angle = tau * t + twist * j
        y = 527 - 335 * j / max(1, layers - 1)
        corners = [(640 + 316 * cos(angle + i * tau / 4),
                    y + 89 * sin(angle + i * tau / 4)) for i in range(4)]
        for a, b in zip(corners, corners[1:] + corners[:1]):
            if a[0] > b[0]:
                light = (a[1] - b[1]) / 126
                side = (59 + round(27 * light), 25, 151 + round(56 * light))
                d.polygon([a, b, (b[0], b[1] + 16), (a[0], a[1] + 16)], side)
        d.polygon(corners, "#a58bfe" if j < layers - 1 else _PAPER)
    return image


RECIPES = {
    "reveal": reveal, "stretch": stretch, "morph": morph, "cursor": cursor,
    "portal": portal, "wipe": wipe, "particle-type": particle_type,
    "emitter": emitter, "counter": counter, "stroke": stroke, "loop": loop,
    "shader": shader, "trail": trail, "beat": beat, "pseudo-3d": pseudo_3d,
}


def draw(style, t):
    """Render one default example. Use RECIPES[style](t, **options) to customize."""
    return RECIPES[style](t)
