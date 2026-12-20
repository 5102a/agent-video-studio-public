"""The river gate at dusk. Separate pigment and lamplight plates."""

from itertools import pairwise
from math import cos, pi, sin
from random import Random

from PIL import Image, ImageDraw, ImageFilter


def render():
    rng = Random(873)
    roll = rng.randint
    base = Image.new("RGBA", (2000, 700))
    lamps = Image.new("RGBA", base.size)
    ink, light = ImageDraw.Draw(base), ImageDraw.Draw(lamps)
    dark, blue, slate = "#102733", "#183342", "#395565"
    clear = (0, 0, 0, 0)

    # Occlude the lamps behind each new roof, branch or mullion.
    def line(points, color=dark, width=2):
        ink.line(points, color, width)
        light.line(points, clear, width)

    def shape(points, color):
        ink.polygon(points, color)
        light.polygon(points, clear)

    def rect(x, y, w, h, color=dark, lit=None):
        box = (x, y, x + w, y + h)
        ink.rectangle(box, color)
        light.rectangle(box, lit or clear)

    def oval(x, y, a, b, color, lit=None):
        box = (x - a, y - b, x + a, y + b)
        ink.ellipse(box, color)
        light.ellipse(box, lit or clear)

    def lantern(x, y):
        line([(x, y), (x, y + 37)])
        rect(x - 5, y + 6, 10, 21)
        oval(x, y + 16, 9, 11, "#633d39", "#ff6835")
        oval(x, y + 16, 5, 10, "#854c3c", "#ffb64a")
        rect(x - 2, y + 9, 3, 13, "#975741", "#ffe291")
        rect(x - 1, y + 27, 2, 9, dark, "#dd5d32")

    def tree(x, y, scale, shade, rim, willow=False):
        def at(u, v):
            return x + u * scale, y - v * scale

        shape([at(-10, 0), at(5, 0), at(-3, 56), at(15, 114), at(-13, 68), at(-15, 48)], shade)
        for u, v in [(-51, 73), (55, 90), (-25, 97), (25, 112), (-2, 128)]:
            line([at(-8, 48), at(u * 0.72, v - 19), at(u, v)], shade, int(6 * scale))
            if willow:
                for _ in range(18):
                    a = u + roll(-32, 30)
                    length = roll(21, 81)
                    line(
                        [at(a - 7 * t + 5 * t * t, v - length * t) for t in (0, 0.3, 0.65, 1)],
                        shade,
                        roll(1, 4),
                    )
            for _ in range(42):
                a, b = roll(-32, 32), roll(-14, 15)
                px, py = at(u + a, v + b - a * a * 0.008)
                color = rim if b > 6 and roll(0, 3) else shade
                oval(px, py, roll(5, 17) * scale, roll(3, 11) * scale, color)
                for _ in range(4):
                    oval(
                        px + roll(-16, 16) * scale,
                        py + roll(-10, 10) * scale,
                        3 * scale,
                        2 * scale,
                        color,
                    )

    def roof(x, y, w, h, ridge, lift):
        # The ridge broadens into swept corners. A second arc catches skylight.
        def edge(t):
            return (x + w * t, y - lift * (abs(t) ** 4) - 4 * abs(t))

        ts = [i / 40 for i in range(-40, 41)]
        eave = [edge(t) for t in ts]
        top = [(x - ridge, y - h), (x + ridge, y - h)]
        shape(top + eave[::-1], blue)
        for i in range(-int(w // 6), int(w // 6) + 1):
            t = i * 6 / w
            line([(x + ridge * t, y - h), edge(t)], "#2a4554", 1)
        for s in (-1, 1):
            line(
                [
                    (x + s * ridge, y - h),
                    (x + s * w * 0.79, y - lift * 0.65 - 6),
                    edge(s),
                    (x + s * (w + 3), y - lift - 11),
                ],
                dark,
                4,
            )
        line(top, dark, 6)
        line([(x - ridge, y - h - 3), (x + ridge, y - h - 3)], "#546e78")
        line(eave, dark, 8)
        line([(a, b - 4) for a, b in eave], slate, 2)

    # Seven eaves with an open bell at either end and a ringed finial.
    x = 1500
    line([(x, 60), (x, 132)], blue, 3)
    for i in range(7):
        oval(x, 76 + i * 6, 3 + i, 2, blue)
    oval(x, 67, 4, 5, blue)
    for k in range(7):
        y, r = 159 + k * 52, 33 + k * 4
        rect(x - r, y, 2 * r, 58, "#4b6371")
        rect(x + r // 3, y, r - r // 3, 58, "#304958")
        rect(x - r, y, 2 * r, 11, blue)
        for f in (-1, -0.34, 0.34, 1):
            rect(x + f * r - 2, y, 4, 51, blue)
        for f in (-0.68, 0, 0.68):
            a = x + f * r
            rect(
                a - 6, y + 14, 12, 18, blue, "#ffc372" if f == 0 or (k % 3 == 0 and f < 0) else None
            )
            line([(a, y + 14), (a, y + 32)], dark)
        rect(x - r - 9, y + 36, 2 * r + 18, 5)
        rect(x - r - 11, y + 24, 2 * r + 22, 2, blue)
        for a in range(x - r - 9, x + r + 11, 9):
            rect(a, y + 24, 1, 12, blue)
        w = r + 31
        for s in (-1, 1):
            a = x + s * (w - 4)
            line([(a, y - 17), (a, y - 4)], dark, 1)
            oval(a, y - 4, 2, 3, dark)
        roof(x, y, w, 46 if k == 0 else 20, 3 if k == 0 else r - 2, 12)

    def house(x, y, w, high=False, pale=False):
        left = x - w // 2
        wall = "#82959a" if pale else "#67808a"
        rect(left, y, w, 648 - y, wall)
        rect(left, y, w // 5, 648 - y, slate)
        rect(left, y, w, 10, "#314c5a")
        shape([(left, y), (left + w * 0.42, y), (left + w * 0.23, y + 42), (left, y + 42)], slate)
        for level in [y + 16, 590] if high else [y + 15]:
            tall = level >= 575
            h = 43 if tall else 26
            n = max(2, int(w * 0.70 / 25))
            for j in range(n):
                a = left + w - 15 - (n - j) * 24
                rect(a - 2, level - 3, 24, h + 7, blue)
                warm = rng.choice(["#ffb35f", "#ffdb8a", "#ed8650", None, None])
                rect(a, level, 18, h, dark, warm)
                rect(a + 7, level, 2, h)
                rect(a, level + 6, 18, 2)
                rect(a, level + h - 6, 18, 1)
            if high and not tall:
                for a in range(left, left + w, 13):
                    rect(a, level + 31, 2, 14)
                rect(left - 4, level + 30, w + 8, 3)
                rect(left - 4, level + 44, w + 8, 6)
        if high:
            roof(x, 583, w * 0.57, 20, w * 0.47, 8)
        roof(x, y, w * 0.62, w * 0.22 + 9, w * 0.39, 11)
        for a in (left + 3, left + w - 6):
            rect(a, y + 3, 4, 639 - y, blue)
        if w >= 154:
            lantern(left + 15, 583 if high else y + 2)
            lantern(left + w - 16, 583 if high else y + 2)

    def gable(x, y, w):
        # Stepped fire wall, with a small circular attic window.
        rect(x - w, y + 53, w * 2, 590 - y, "#78909a")
        for s in (-1, 1):
            for i in range(3):
                a = x + s * w * (i + 1) / 3
                b = y + i * 19
                rect(min(x, a), b, abs(a - x), 74 - i * 19, "#78909a")
                line([(x + s * w * i / 3, b), (a + s * 4, b - 2)], dark, 7)
        oval(x, y + 36, 11, 11, blue)
        for i in (-6, 0, 6):
            rect(x + i, y + 29, 1, 14, slate)
        for i in (-17, 17):
            rect(x + i - 8, y + 70, 16, 29, blue)

    for a, scale in [
        (550, 0.94),
        (705, 1.25),
        (929, 1.55),
        (1013, 1.28),
        (1260, 1.54),
        (1411, 1.38),
        (1632, 1.85),
        (1810, 1.62),
        (1974, 1.35),
    ]:
        tree(a, 626, scale, "#304f5b", "#44616b")
    house(740, 517, 123)
    house(1152, 480, 175, True)
    gable(1325, 457, 61)
    house(1490, 490, 210, True)
    house(1865, 464, 174, True)
    tree(984, 641, 1.30, blue, slate)
    tree(1667, 635, 1.53, blue, slate)
    tree(435, 652, 0.92, blue, slate, True)
    house(561, 566, 131)
    house(701, 582, 176, pale=True)
    gable(827, 492, 54)
    tree(912, 649, 0.64, dark, blue)
    house(1053, 505, 163, True, True)
    house(1188, 575, 144)
    tree(1159, 647, 1.11, dark, blue, True)
    tree(1276, 646, 0.78, dark, blue)
    house(1390, 535, 137, pale=True)
    gable(1512, 515, 52)
    tree(1609, 650, 0.95, dark, blue, True)
    house(1759, 496, 179, True)
    house(1915, 592, 159, pale=True)
    tree(1848, 651, 0.96, blue, slate)
    tree(1988, 660, 1.14, dark, blue)

    # Masonry courses, descending quay steps and short mooring posts.
    rect(373, 639, 1627, 45)
    for row in range(3):
        a = 377
        while a < 2000:
            length = roll(32, 77)
            rect(a, 641 + row * 13, length - 3, 10, rng.choice([blue, "#223e4c", "#294452"]))
            a += length
    rect(374, 636, 1626, 5, slate)
    for a in (464, 489, 772, 936, 1216, 1374, 1528, 1647, 1850):
        rect(a, 613, 8, 63)
        rect(a - 1, 612, 10, 3, slate)
    for a in (807, 1250, 1556):
        for i in range(6):
            rect(a - i * 5, 637 + i * 8, 67 + i * 10, 7, blue)
            rect(a - i * 5, 637 + i * 8, 67 + i * 10, 2, slate)

    def arch(rx, ry):
        return [(217 + rx * cos(i * pi / 72), 685 - ry * sin(i * pi / 72)) for i in range(73)]

    deck = [(9, 674), (157, 545), (189, 533), (245, 533), (276, 543), (416, 629), (478, 633)]
    shape(deck + [(478, 684)] + arch(106, 112) + [(9, 684)], "#304957")
    line(arch(112, 117), dark, 13)
    line(arch(122, 127), "#58707a", 5)
    inner, outer = arch(110, 115), arch(124, 129)
    for i in range(0, 73, 4):
        line([inner[i], outer[i]], blue)
    line(deck, blue, 9)
    line([(a, b - 4) for a, b in deck], "#647d85", 3)
    line([(a, b - 21) for a, b in deck], slate, 5)
    for (a, b), (c, d) in pairwise(deck):
        count = max(1, round((c - a) / 33))
        for j in range(count):
            u, v = a + (c - a) * j / count, b + (d - b) * j / count
            rect(u - 3, v - 28, 6, 31, blue)
            oval(u, v - 28, 4, 4, slate)
    for a, b in [(151, 546), (278, 544), (428, 629)]:
        rect(a - 2, b - 61, 4, 61)
        rect(a - 6, b - 62, 28, 3)
        lantern(a + 17, b - 60)

    glow = Image.new("RGBA", base.size, "#ff8936")
    glow.putalpha(
        lamps.getchannel("A").filter(ImageFilter.GaussianBlur(13)).point(lambda v: v * 0.73)
    )
    glow.alpha_composite(lamps)
    for layer in (base, glow):
        layer.paste(clear, (0, 685, 2000, 700))
    return base, glow
