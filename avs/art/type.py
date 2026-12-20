"""Eleven original looping motion studies, sampled directly at a phase."""

from functools import lru_cache
from math import cos, sin, tau
from random import Random

from PIL import Image, ImageChops, ImageDraw

from . import font


def _disc(d, x, y, r, color=None, outline=None, width=1):
    d.ellipse((x-r, y-r, x+r, y+r), color, outline, width)


def _text(d, x, y, word, size, color, anchor="lm", bold=True):
    d.text((x, y), word, color, font=font(size, bold), anchor=anchor)


@lru_cache(maxsize=1)
def _paper():
    # Fixed ink coverage, independent of frame order.
    noise = Random(861).randbytes(640 * 360)
    return Image.frombytes("L", (640, 360), noise).point(lambda i: 225+i//9).convert("RGB")


def _swiss(im, d, a):
    red, black = "#f03316", "#151514"
    im.paste("#f5f2e8", (0, 0, 640, 360))
    d.polygon([(268, 360), (476, 0), (640, 0), (640, 360)], red)
    x, y = 485 + 16*sin(a), 150 + 20*cos(a)
    _disc(d, x, y, 142, black)
    for r in range(52, 140, 5):
        _disc(d, x, y, r, outline="#343433")
        for angle in (0, 180):
            start = angle + 360*a/tau + r/4
            d.arc((x-r, y-r, x+r, y+r), start, start+30, "#646460")
    _disc(d, x, y, 45, "#f5f2e8")
    _disc(d, x+28*cos(a), y+28*sin(a), 10, red)
    _disc(d, x, y, 5, black)
    _text(d, 26, 78, "Jazz", 110, black)
    _text(d, 30, 174, "Basel", 89, black)
    d.line((35, 240, 293, 240), black, 3)
    _text(d, 35, 267, "Freitag", 19, black)
    _text(d, 292, 267, "20.00", 19, black, "rm")
    _text(d, 35, 316, "Stadtcasino", 18, black, bold=False)


def _brutal(im, d, a):
    acid, ink = "#d0ff00", "#100f12"
    d.rectangle((0, 0, 640, 360), ink)
    for row in range(3):
        strip = Image.new("L", (820, 180))
        pen = ImageDraw.Draw(strip)
        pen.text((410, 90), "LOUD", 255 if row == 1 else 0, font=font(166, True),
                 anchor="mm", stroke_width=3, stroke_fill=255)
        strip = strip.crop(strip.getbbox()).resize((585, 106))
        offset = round(57*sin(a+row*2.1))
        im.paste(acid, (27+offset, 8+row*118, 612+offset, 114+row*118), strip)
    x, y = 484+55*cos(a), 181+68*sin(a)
    points = []
    for i in range(32):
        angle = tau*i/32+a
        radius = 79 if i % 2 else 52
        points.append((x+radius*cos(angle), y+radius*sin(angle)))
    d.polygon(points, "#fa4284")
    _text(d, x, y-2, "!", 84, ink, "mm")


def _riso(im, d, a):
    paper, blue, pink = "#ffedcc", "#1845ab", "#ff5e59"
    d.rectangle((0, 0, 640, 360), paper)
    x, y = 422+42*sin(a), 113+32*cos(a)
    _disc(d, x, y, 90, pink)
    for i in range(0, 640, 6):
        for j in range(18, 192, 6):
            if (i-x)**2+(j-y)**2 < 86**2:
                _disc(d, i, j, j/115, paper)
    for k in range(3):
        u = 102+k*46+42*sin(a+k/4)
        v = 70+19*sin(a+k)
        d.line([(u-13, v-7), (u-5, v-6), (u, v), (u+7, v-8), (u+14, v-9)], blue, 3)
    ridge = [(0, 221), (114, 186), (224, 123), (247, 97), (281, 97), (369, 175),
             (454, 205), (528, 202), (640, 228), (640, 360), (0, 360)]
    d.polygon([(u+4, v-3) for u, v in ridge], pink)
    d.polygon(ridge, blue)
    d.polygon([(174, 157), (248, 97), (280, 97), (335, 148), (282, 123),
               (297, 153), (262, 124), (222, 171), (238, 128)], paper)
    for row in range(14):
        wave = [(u, 222+row*11+6*sin(u/38+a+row*.4)) for u in range(0, 646, 4)]
        d.line(wave, pink if row % 4 == 1 else paper, 3+row//4)
        center = round(x+17*sin(a+row*3))
        d.line(wave[(center-54)//4:(center+54)//4], pink, 7)
    im.paste(ImageChops.multiply(im, _paper()))


def _collage(im, d, a):
    ink, ivory = "#27221f", "#fff6de"
    d.rectangle((0, 0, 640, 360), "#669ea4")
    rng = Random(26)
    edge = [(222+u//2+rng.randrange(17), u) for u in range(0, 368, 5)]
    d.polygon([(0, 0), *edge, (0, 360)], "#e9dfc7")
    for y in range(6, 360, 7):
        for start in (0, 97, 194):
            d.line((start, y, start+rng.randrange(46, 90), y), "#aa9c85", 2)
    _disc(d, 376, 166, 141+9*sin(a), "#fc5729")
    for i in range(16):
        b = tau*i/16+a/4
        d.line([(376+r*cos(b), 166+r*sin(b)) for r in (147, 198)], "#f7ce40", 4)
    top = [(u, 106-u*.07+rng.randrange(10)) for u in range(68, 571, 5)]
    base = [(u, 290-u*.07+rng.randrange(11)) for u in range(570, 67, -5)]
    d.polygon(top+base, ivory)
    # A cut-paper eye with an independently tracking iris.
    for h, color in ((77, ink), (64, "#dedbd1")):
        d.polygon([(320+181*cos(b), 180-14*cos(b)+h*sin(b)*abs(sin(b))**.4)
                   for b in (tau*j/128 for j in range(128))], color)
    x = 319+60*sin(a)
    _disc(d, x, 179, 55, ink)
    for k in range(85):
        b = tau*k/85
        d.line([(x+r*cos(b), 179+r*sin(b)) for r in (24, rng.randrange(36, 53))], "#aba99d", 2)
    _disc(d, x-14, 164, 10, ivory)
    d.polygon([(459, 195), (407, 282), (450, 271), (421, 353), (522, 233), (472, 244),
               (509, 190)], "#ffcc24")
    for k, ch in enumerate("LOOK"):
        u, v = 63+k*49, 269+8*cos(k*4+a)
        d.rectangle((u, v, u+46, v+50), ink if k % 2 else "#ffcc24")
        _text(d, u+23, v+24, ch, 37, ivory if k % 2 else ink, "mm")
    im.paste(ImageChops.multiply(im, _paper()))


def _deco(im, d, a):
    gold, teal, dark = "#e5b86c", "#0e4247", "#091f2b"
    d.rectangle((0, 0, 640, 360), dark)
    for i in range(41):
        angle = tau*(i-20)/88
        d.line((320, 255, 320+500*sin(angle), 255-500*cos(angle)), "#715d40", 1)
    for r in (182, 176, 156):
        _disc(d, 320, 228, r, outline=gold, width=2)
    _disc(d, 320, 216+24*cos(a), 133, gold)
    for y in range(150, 323, 9):
        d.line((0, y, 640, y), dark, 3)
    for j in range(-4, 5):
        x = 320+j*78
        y = [49, 148, 202, 135, 174][abs(j)] + 6*sin(a+abs(j))
        d.line((x, y-34, x, y), gold, 3)
        for w, offset in ((12, 0), (23, 21), (37, 41)):
            d.rectangle((x-w, y+offset, x+w, 360), teal, gold, 2)
        for i in range(-2, 3):
            d.line((x+i*11, y+54+abs(i)*9, x+i*11, 360), gold, 3)
        _disc(d, x, y-34, 3+2*sin(a+abs(j)), "#fff9ce")
    for y in range(235, 365, 11):
        d.polygon([(0, y), (320, y+66), (640, y), (640, 360), (0, 360)], dark)
        d.line([(0, y), (320, y+66), (640, y)], gold, 2)


def _line(im, d, a):
    ink = "#272c35"
    d.rectangle((0, 0, 640, 360), "#fff7e6")
    _disc(d, 285, 178, 136, "#ffcf94")
    # One continuous cubic stroke follows a sleeping cat from tail to whiskers.
    tip = 120+32*sin(a)
    path = [(0, 293)]
    for x1, y1, x2, y2, x3, y3 in [
        (41, 293, 115, 330, tip, 211),
        (tip, 113, 38, 177, 78, 215),
        (122, 255, 115, 293, 167, 292),
        (104, 111, 258, 33, 339, 168),
        (335, 72, 346, 92, 382, 145),
        (391, 142, 408, 143, 419, 146),
        (466, 76, 460, 94, 452, 185),
        (491, 248, 384, 280, 335, 222),
        (304, 188, 336, 152, 348, 191),
        (362, 206, 371, 198, 378, 191),
        (389, 214, 405, 215, 416, 191),
        (431, 206, 437, 195, 440, 188),
        (479, 188, 471, 299, 269, 292),
        (164, 288, 316, 235, 343, 282),
        (356, 313, 448, 284, 640, 302),
    ]:
        x0, y0 = path[-1]
        for i in range(1, 29):
            u = i/28
            v = 1-u
            path.append((v**3*x0+3*v*v*u*x1+3*v*u*u*x2+u**3*x3,
                         v**3*y0+3*v*v*u*y1+3*v*u*u*y2+u**3*y3))
    d.line(path, ink, 4, joint="curve")
    x, y = 501+40*sin(a), 87+22*cos(2*a)
    w = 28+13*sin(4*a)
    d.line([(x+w*sin(b), y+20*sin(2*b)-13*abs(sin(b)))
            for b in (tau*k/100 for k in range(101))], "#d65132", 4)


def _morph(im, d, a):
    d.rectangle((0, 0, 640, 360), "#492891")
    # Map a six-petal bloom to a heart with the same winding and vertex count.
    for k, color in enumerate(("#673aba", "#8754eb", "#fa73b3", "#ffad89", "#fff386")):
        f = .5-.5*cos(a-.18*(4-k))
        points = []
        for i in range(240):
            b = tau*i/240
            r = 110+30*cos(6*b+a)
            u, v = r*sin(b), -r*cos(b)
            x = 140*sin(b)**3
            y = -8*(13*cos(b)-5*cos(2*b)-2*cos(3*b)-cos(4*b))-16
            size = 1.85-.245*k
            points.append((320+size*(u+(x-u)*f), 180+size*(v+(y-v)*f)))
        d.polygon(points, color)
    for i in range(8):
        b = i*tau/8+a
        x, y = 320+245*cos(b), 180+141*sin(b)
        r = 10+5*cos(3*b+a)
        d.polygon([(x-r, y), (x-2, y-2), (x, y-r*1.5), (x+2, y-2), (x+r, y),
                   (x+2, y+2), (x, y+r*1.5), (x-2, y+2)], "#fffbe3")


def _player(im, d, a):
    navy, green = "#132e32", "#00a586"
    d.rectangle((0, 0, 640, 360), "#dbf2ed")
    for i in range(12, 0, -1):
        d.rounded_rectangle((74-i, 61-i, 566+i, 314+i), 28+i,
                            (193+2*i, 223+i, 215+i))
    d.rounded_rectangle((70, 45, 570, 305), 29, "white")
    d.rounded_rectangle((98, 73, 178, 153), 16, navy)
    for i in range(7):
        h = 15+10*sin(a+i*.8)
        d.rounded_rectangle((112+i*8, 113-h, 116+i*8, 113+h), 2, "#7afacf")
    _text(d, 199, 97, "Low Tide", 26, navy)
    _text(d, 200, 130, "Ocean recordings", 16, "#587676", bold=False)
    _disc(d, 509, 113, 30, green)
    for x in (500, 512):
        d.rounded_rectangle((x, 102, x+6, 124), 2, "white")
    fraction = .49-.30*cos(a)
    for i in range(74):
        x = 99+i*6
        h = 6+abs(26*sin(i*.16+a)*cos(i*.43-a))
        d.rounded_rectangle((x, 214-h, x+3, 214+h), 2, green if i/74 < fraction else "#cae2df")
    seconds = round(210*fraction)
    _text(d, 98, 268, f"{seconds//60}:{seconds%60:02d}", 14, navy)
    _text(d, 541, 268, "3:30", 14, "#587676", "rm")


def _keynote(im, d, a):
    d.rectangle((0, 0, 640, 360), "#06060f")
    for i in range(98):
        b = i*tau/98
        x = 463+94*cos(b)
        y = 180+105*sin(b)
        w = 55+32*cos(3*b+a)
        h = 54+36*sin(2*b+a)
        light = .5+.5*cos(b*2+a)
        color = (round(82+124*light), round(61+154*light), 250)
        d.ellipse((x-w, y-h, x+w, y+h), outline=color)
    _text(d, 42, 117, "S P A T I A L   A U D I O", 13, "#bdabfc")
    _text(d, 38, 177, "Orbit.", 79, "#fafaff")
    _text(d, 43, 237, "Sound in every direction.", 18, "#aaaaC0", bold=False)


def _city(im, d, a):
    d.rectangle((0, 0, 640, 360), "#e0edff")
    for i in range(-11, 12):
        for s in (-1, 1):
            d.line((320+52*i, 0, 320+52*i+s*720, 360), "#c6dff8")

    def block(x, y, w, h, colors):
        top, left, right = colors
        d.polygon([(x-w, y), (x, y+w/2), (x, y+w/2+h), (x-w, y+h)], left)
        d.polygon([(x+w, y), (x, y+w/2), (x, y+w/2+h), (x+w, y+h)], right)
        d.polygon([(x-w, y), (x, y-w/2), (x+w, y), (x, y+w/2)], top)

    block(320, 195, 262, 22, ("#92c2ff", "#5582eb", "#3349a0"))
    for u in range(5):
        for v in range(5):
            x, y = 320+(u-v)*51, 93+(u+v)*25.5
            block(x, y, 47, 5, ("#ecf7ff", "#a1c2ed", "#7c9ee6"))
            height = 12+round((45+42*sin(a+u+v))*min(1, (u+v+1)/4))
            colors = (("#ffeb93", "#ffb546", "#fa7544") if u == v
                      else ("#a9fff2", "#25d0c0", "#007b94"))
            block(x, y-height, 31, height, colors)
            for z in range(10, height-3, 10):
                d.line((x+5, y-z+13, x+26, y-z+2), "#e4fffd", 2)


def _data(im, d, a):
    d.rectangle((0, 0, 640, 360), "#161d33")
    _text(d, 42, 44, "Hourly demand", 25, "#ffffff")
    _text(d, 590, 44, "MWh", 15, "#afbad2", "rm")
    for i in range(5):
        y = 293-i*49
        d.line((73, y, 592, y), "#38435d")
        _text(d, 59, y, str(i*25), 13, "#afbad2", "rm")
    for i in range(7):
        _text(d, 73+86*i, 317, f"{4*i:02}:00", 12, "#afbad2", "mm")
    pointer = round(255-146*cos(a))
    for k, color in ((1, "#56f4d5"), (0, "#ee89d2")):
        points = []
        for i in range(517):
            b = tau*i/516
            value = 29+31*k+14*sin(2*b+a+k)+9*cos(3*b-a)-6*cos(b)
            points.append((73+i, 293-value*1.96))
        if k:
            for x, y in points[::4]:
                d.line((x, y, x, 292), "#254255")
        d.line(points, color, 4, joint="curve")
        x, y = points[pointer]
        if k:
            d.line((x, y, x, 293), color, 2)
            d.rounded_rectangle((x-25, y-45, x+25, y-13), 8, color)
            _text(d, x, y-29, str(round((293-y)/1.96)), 17, "#161d33", "mm")
        _disc(d, x, y, 6, "#161d33", color, 3)


_STUDIES = {
    "swiss-editorial": _swiss,
    "kinetic-brutalist": _brutal,
    "risograph-print": _riso,
    "editorial-collage": _collage,
    "art-deco": _deco,
    "one-line": _line,
    "concept-morph": _morph,
    "minimal-ui": _player,
    "dark-keynote": _keynote,
    "isometric-infographic": _city,
    "data-motion": _data,
}


def draw(style, t):
    """Return one 640 x 360 RGB frame at absolute loop phase t."""
    image = Image.new("RGB", (640, 360))
    _STUDIES[style](image, ImageDraw.Draw(image), tau*t)
    return image
