"""Hand-drawn junk, local waterline (500,810). All lengths in design units."""

from itertools import pairwise
from math import cos, sin
from random import Random

from PIL import Image, ImageDraw

INK = "#131d26"
DARK = "#201c23"


class Pen:
    """Preserve sub-pixel motion through one vector-to-raster conversion."""

    def __init__(self, image, resolution):
        self.d = ImageDraw.Draw(image)
        self.factor = resolution

    def scaled(self, points):
        if isinstance(points[0], tuple):
            points = [n for pair in points for n in pair]
        return [round(v * self.factor) for v in points]

    def polygon(self, points, color):
        self.d.polygon(self.scaled(points), color)

    def line(self, points, color, width):
        self.d.line(self.scaled(points), color, round(width * self.factor))

    def ellipse(self, points, color):
        self.d.ellipse(self.scaled(points), color)

    def rectangle(self, points, color):
        self.d.rectangle(self.scaled(points), color)


def sail(d, x, bottom, w, height, phase, night, rng):
    """Bamboo battens define the camber of each individually sewn panel."""
    top = bottom - height
    tilt = height * 0.061

    def mast(y):
        return x - tilt * (bottom - y) / height

    d.line((x, 745, mast(top) - 3, top - 36), DARK, max(7, int(w * 0.036)))
    d.line((x + 4, 745, mast(top) + 1, top - 34), "#bf8053", 2)
    rib = []
    for j, (left, right, a, b) in enumerate(
        [
            (-0.12, 0.48, 0.10, 0.00),
            (-0.21, 0.66, 0.21, 0.095),
            (-0.27, 0.76, 0.334, 0.216),
            (-0.31, 0.80, 0.46, 0.351),
            (-0.32, 0.82, 0.585, 0.49),
            (-0.30, 0.80, 0.708, 0.624),
            (-0.28, 0.76, 0.822, 0.754),
            (-0.22, 0.69, 0.925, 0.870),
            (-0.16, 0.58, 1, 0.99),
        ]
    ):
        row = []
        for k in range(39):
            u = k / 38
            y = top + height * (a + u * (b - a) + 0.015 * sin(u * 3.14159))
            offset = w * (left + (right - left) * u)
            row.append((mast(y) + offset + w * 0.009 * sin(phase + j * 0.22) * u, y))
        rib.append(row)
    palette = (
        ["#69232c", "#902e33", "#a23530", "#7f2730", "#ae4334"]
        if night
        else ["#aa3022", "#cd3822", "#d8401e", "#c4321b", "#dd4a22"]
    )
    for j, (a, b) in enumerate(pairwise(rib)):
        bow = w * (0.018 + 0.012 * sin(phase + j * 0.48))
        middle = [((p[0] + q[0]) / 2 + bow, (p[1] + q[1]) / 2) for p, q in zip(a, b)]
        edge = [middle[-1]]
        d.polygon(a + edge + b[::-1] + [middle[0]], palette[(j + 1) % 5])
        d.polygon(a[:11] + b[10::-1], "#591d28" if night else "#96241e")
        d.polygon(a[11:15] + b[14:10:-1], "#772730" if night else "#ac281b")
        d.polygon([a[0], a[-1], middle[-1], b[-1], b[-2], a[-4]], "#c55b36" if night else "#f78537")
        d.polygon([a[0], a[12], b[6], b[0]], "#461f2a" if night else "#7b211d")
        for idx in (4, 10, 13, 21, 30, 36):
            d.line([a[idx], middle[idx], b[idx]], "#612027" if night else "#a62d1a", 1)
        for _ in range(36):
            k = rng.randrange(14, 37)
            fraction = rng.random()
            px, py = a[k]
            xx, yy = b[k]
            d.line(
                (
                    px + (xx - px) * fraction,
                    py + (yy - py) * fraction,
                    px + (xx - px) * fraction + 2,
                    py + (yy - py) * fraction + 3,
                ),
                rng.choice(["#932d24", "#713027"] if night else ["#e55b29", "#a02b20"]),
                1,
            )
    for j, row in enumerate(rib):
        d.line(row, "#321f22", 4 if j in (0, 8) else 2)
        d.line([(a, b + 2) for a, b in row], "#ad4e2d" if night else "#f88939", 1)
        d.ellipse((row[0][0] - 5, row[0][1] - 3, row[0][0] + 6, row[0][1] + 3), DARK)
    d.line([p[0] for p in rib], INK, 2)
    d.line([p[12] for p in rib], "#381e21", 6)
    d.line([p[13] for p in rib], "#6f2720", 2)
    for j in (1, 3, 5, 7):
        d.line([rib[j][0], (x - w * 0.49, bottom + 27), (x - 24, 733)], DARK, 2)
    d.line([rib[-1][0], rib[-1][-1], (x + w * 0.5, 729)], DARK, 3)
    head = mast(top) - 3
    d.line([(head, top - 30), rib[0][-1]], INK, 2)
    d.line([(head, top - 30), (x - 15, 721)], INK, 3)
    flag = [
        (head - i * 3, top - 27 + sin(i * 0.17 - phase * 2) * i * 0.18 + 0.16 * i)
        for i in range(51)
    ]
    d.polygon(
        flag + [(a, b + 12 - i * 0.2) for i, (a, b) in reversed(list(enumerate(flag)))], "#ae2820"
    )


def paint(t, night=False, resolution=1):
    img = Image.new("RGBA", (1000 * resolution, 850 * resolution))
    d = Pen(img, resolution)
    rng = Random(853)
    for a, b in [
        ((48, 686), (375, 289)),
        ((96, 717), (440, 70)),
        ((440, 70), (958, 660)),
        ((723, 265), (900, 696)),
        ((354, 697), (724, 266)),
    ]:
        d.line((a, b), INK, 2)
    sail(d, 477, 648, 342, 549, t * 2, night, rng)
    sail(d, 747, 644, 177, 346, t * 2 + 0.9, night, rng)
    d.polygon(
        [
            (56, 687),
            (180, 721),
            (420, 736),
            (724, 728),
            (922, 682),
            (965, 652),
            (919, 730),
            (874, 785),
            (782, 811),
            (201, 811),
            (135, 791),
            (90, 738),
        ],
        INK,
    )
    for j in range(7):
        p = [
            (105 + j * 8, 719 + j * 12),
            (265, 750 + j * 9),
            (544, 762 + j * 7),
            (793, 739 + j * 9),
            (931 - j * 10, 693 + j * 13),
        ]
        d.line(
            p, ["#6e3730", "#a4522d", "#3d2b2a", "#584038", "#37272a", "#2d2628", "#222229"][j], 4
        )
    d.polygon([(864, 709), (969, 649), (931, 726), (883, 773)], "#722c20")
    d.polygon(
        [(883, 712), (953, 669), (928, 717), (891, 751)], "#a44827" if not night else "#703320"
    )
    d.ellipse((899, 697, 927, 717), "#ffd17e")
    d.ellipse((908, 697, 924, 714), INK)
    d.line(
        [(40, 681), (169, 718), (351, 732), (550, 736), (729, 725), (899, 689), (974, 643)], INK, 9
    )
    d.line(
        [(41, 676), (169, 713), (351, 727), (550, 731), (729, 720), (899, 684), (973, 638)],
        "#ca8140",
        3,
    )
    for k in range(36):
        x = 179 + k * 18
        y = 732 - ((x - 485) / 63) ** 2
        d.line((x, y, x - 1, y + 8), "#ad6836", 2)
    # Low bamboo canopy with woven slats and a single warm cabin.
    d.polygon([(207, 717), (221, 646), (505, 667), (495, 737)], "#392729")
    for k in range(17):
        x = 233 + k * 15
        d.rectangle(
            (x, 661 + k * 0.68, x + 10, 705 + k * 0.65),
            "#ffbb5e" if k in (3, 4, 6, 7, 13) else "#714331",
        )
        d.line((x + 5, 657, x + 5, 720), INK, 2)
    for y in (676, 696):
        d.line((213, y, 503, y + 10), "#311d1d", 3)
    d.polygon(
        [
            (191, 654),
            (203, 620),
            (230, 596),
            (273, 589),
            (452, 608),
            (501, 625),
            (524, 667),
            (451, 657),
            (266, 647),
        ],
        DARK,
    )
    for i in range(14):
        d.line(
            [(205, 640 - i), (233, 614 - i), (265, 605 - i), (449, 623 - i), (485, 636 - i)],
            rng.choice(["#50372b", "#7e5232", "#42312c"]),
            2,
        )
    for x in (230, 271, 295, 420, 478, 501):
        d.line((x, 654, x - 4, 729), INK, 6)
    d.line([(184, 650), (253, 642), (495, 658), (532, 668)], "#c28144", 3)
    # Oarsman leaning into the sweep at the stern.
    dx = 6 * cos(t * 1.8)
    d.line([(48, 824), (144, 659), (187 + dx, 588)], INK, 7)
    d.polygon(
        [
            (114, 709),
            (124, 664),
            (131 + dx, 612),
            (154 + dx, 590),
            (173 + dx, 630),
            (161, 667),
            (183, 718),
            (156, 715),
            (142, 682),
            (132, 711),
        ],
        INK,
    )
    d.ellipse((136 + dx, 573, 164 + dx, 608), INK)
    d.polygon([(111 + dx, 590), (148 + dx, 566), (183 + dx, 587)], "#161c22")
    d.line((112 + dx, 588, 148 + dx, 564, 183 + dx, 585), "#bd7b47", 2)
    d.line([(142 + dx, 616), (174 + dx, 639), (170 + dx, 617)], INK, 10)
    d.line((101, 715, 48, 664, 32, 671), INK, 5)
    for x in (531, 562, 605, 650, 691, 734, 811, 837):
        d.line((x, 691 - (x - 600) * 0.062, x, 746 - (x - 600) * 0.08), INK, 5)
    d.line([(494, 698), (710, 691), (862, 676)], INK, 4)
    d.line([(763, 634), (833, 695), (852, 715)], DARK, 3)
    d.polygon([(500, 732), (745, 711), (851, 703), (807, 735), (507, 749)], "#241f21")
    for x, y, r in [(622, 717, 26), (598, 726, 16), (681, 711, 19)]:
        d.ellipse((x - r - 11, y + 9, x + r + 6, y + 21), "#121e23")
        d.polygon(
            [(x - r, y - 16), (x + r, y - 16), (x + r - 5, y + 17), (x - r + 5, y + 17)], "#372727"
        )
        d.ellipse((x - r, y - 20, x + r, y - 12), "#98603b")
        d.ellipse((x - r + 3, y - 18, x + r - 2, y - 13), "#271f22")
        for i in range(6):
            u = x - r + 5 + i * (r - 5) * 0.4
            d.line((u, y - 11, u + (x - u) * 0.25, y + 14), "#5e3424", 2)
        for i in (0, 8):
            d.line((x - r + 3, y - i, x + r - 3, y - i), "#141d22", 2)
    for j in range(18):
        u = 540 + 3 * j
        d.line((u, 729, u + 8, 729 - rng.uniform(4, 14)), "#806043", 2)
    for i in range(120):
        x = rng.uniform(200, 840)
        y = rng.uniform(757, 801) - max(0, x - 705) * 0.12
        d.line((x, y, x + rng.uniform(2, 13), y - 0.4), rng.choice(["#1e2930", "#47302b"]), 0.65)
    # A suspended bow lantern swings against the hull roll.
    lx, ly = 820 + 4 * sin(t * 2.8), 585
    d.line((865, 700, 857, 519, 798, 514), DARK, 6)
    d.line((819, 516, lx, ly - 25), INK, 2)
    d.line((856, 542, 860, 625), "#c2632b", 2)
    d.ellipse((lx - 20, ly - 25, lx + 20, ly + 25), "#e35320")
    d.ellipse((lx - 13, ly - 23, lx + 13, ly + 22), "#ffb63b")
    d.ellipse((lx - 8, ly - 19, lx + 8, ly + 18), "#fff2a5")
    if t < 8.62:
        s = min(1, (8.62 - t) / 0.27)
        d.ellipse((lx - 18 * s, ly - 24 * s, lx + 18 * s, ly + 24 * s), "#bd4623")
        d.ellipse((lx - 11 * s, ly - 20 * s, lx + 13 * s, ly + 20 * s), "#ee8640")
    for y in (-16, -7, 4, 14):
        d.line((lx - 17, ly + y, lx + 17, ly + y), "#e89033", 1)
    for y in (-26, 22):
        d.rectangle((lx - 10, ly + y, lx + 10, ly + y + 4), DARK)
    d.line((lx, ly + 25, lx + 2, ly + 46), "#991d17", 4)
    return img
