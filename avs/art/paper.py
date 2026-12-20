"""Ten loopable paper, print and title studies, in 640 x 360 design space."""

from functools import lru_cache
from math import cos, pi, sin, sqrt, tau
from random import Random

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from . import font

SIZE = (640, 360)


def _oval(d, x, y, w, h, color, edge=None, width=1):
    d.ellipse((x-w, y-h, x+w, y+h), color, edge, width)


def _star(d, x, y, r, color, n=4):
    d.polygon([(x + cos(i*pi/n)*r*s, y + sin(i*pi/n)*r*s)
               for i in range(n*2) for s in [0.3 if i % 2 else 1]], color)


@lru_cache(maxsize=5)
def _tooth(strength):
    raw = Image.frombytes("L", SIZE, Random(7).randbytes(640*360))
    return raw.point(lambda x: 128+(x-128)*strength/128).convert("RGB")


def _grain(im, strength=8):
    return ImageChops.add(im, _tooth(strength), offset=-128)


def _sky(top, bottom):
    return ImageOps.colorize(Image.linear_gradient("L").resize(SIZE), top, bottom)


def _idea(a):
    im = Image.new("RGB", SIZE, "#fafbf8")
    d = ImageDraw.Draw(im)
    ink, blue, yellow = "#222d3d", "#247ada", "#ffe150"
    # A loose marker outline and broad translucent-looking chisel strokes.
    for i in range(-6, 7):
        w = sqrt(49-i*i)*10
        d.line((185-w, 148+i*10+8, 185+w, 148+i*10-7), yellow, 13)
    for i in range(11):
        b = pi*(0.78+i*0.145)
        x, y = cos(b), sin(b)
        r = 111 + 10*sin(2*a+i)
        d.line((185+x*91, 148+y*91, 185+x*r, 148+y*r), blue, 5)
    pts = [(154, 240), (149, 214)]
    for i in range(101):
        b = 2.13 + i*0.0516
        r = 78+1.5*sin(7*b)
        pts.append((185+r*cos(b), 148+r*sin(b)))
    d.line(pts+[(218, 220), (214, 239), (154, 240)], ink, 5, "curve")
    d.line([(175, 240), (156, 148), (179, 169), (191, 144),
            (205, 167), (219, 142), (195, 240)], ink, 4)
    for i in range(4):
        d.line((155+i*4, 250+10*i, 215-i*4, 245+10*i), ink, 6)
    d.arc((168, 267, 201, 294), 0, 180, ink, 5)
    d.text((451, 144), "AHA!", blue, font(68, True), anchor="mm")
    d.line([(301, 171), (325, 151), (350, 148), (335, 139), (350, 148),
            (339, 163)], ink, 4, "curve")
    x = 452-95*cos(a)
    y = 200-0.07*(x-350)+2*sin(x/19)
    d.line([(i, 200-0.07*(i-350)+2*sin(i/19)) for i in range(350, int(x)+1)], blue, 7)
    d.polygon([(x, y), (x+31, y+10), (x+14, y+28)], blue)
    d.polygon([(x+13, y+29), (x+32, y+8), (x+161, y+129), (x+140, y+150)],
              "#e0e8ec", ink, 3)
    d.line((x+32, y+47, x+51, y+26), blue, 13)
    d.line((x+45, y+57, x+116, y+125), "white", 6)
    return im


def _rain(a):
    im = Image.new("RGB", SIZE, "#ffefc8")
    d = ImageDraw.Draw(im)
    rng = Random(32)
    ink, gold, red = "#4d3542", "#f19c30", "#df4237"
    for i in range(950):
        x, y = rng.randrange(-60, 640), rng.randrange(365)
        d.line((x, y, x+60, y-21), rng.choice(["#aed6d7", "#c2e0d4", "#b7dada"]), 9)
    for i in range(72):
        y = (rng.randrange(400)+a*400/tau)%400-30
        x = rng.randrange(670)-y*0.12
        d.line((x, y, x-5, y+17), "#4183ae", 3)
    for i in range(240):
        x = rng.randrange(-60, 640)
        y = 313+rng.randrange(54)
        d.line((x, y, x+85, y-5), rng.choice(["#487f94", "#7ebdbd", "#f0ecca"]), 6)
    x, y = 310+25*sin(a), 215+7*sin(2*a)
    d.arc((x-145, y-7, x-38, y+75), 315, 550, gold, 19)
    for side in (-1, 1):
        h = 7*side*sin(2*a)
        _oval(d, x+21*side, 305+h, 17, 15, red, ink, 3)
    _oval(d, x, y+45, 52, 47, gold, ink, 4)
    d.polygon([(x-58, y), (x-59, y-65), (x-18, y-38), (x+24, y-38),
               (x+57, y-68), (x+58, y)], gold, ink, 4)
    _oval(d, x, y, 62, 44, gold)
    d.arc((x-62, y-44, x+62, y+44), 335, 565, ink, 4)
    for i in range(-1, 2):
        d.line((x+15*i, y-41, x+13*i, y-24), "#bc572b", 6)
    for s in (-1, 1):
        _oval(d, x+24*s, y-5, 4, 6, ink)
        _oval(d, x+35*s, y+10, 9, 5, "#ef7044")
        d.arc((x+10*s-10, y, x+10*s+10, y+18), 0, 180, ink, 3)
        for i in range(3):
            d.line((x+s*45, y+i*6, x+s*79, y-8+i*13), ink, 2)
    d.polygon([(x-7, y+2), (x+7, y+2), (x, y+10)], ink)
    d.line((x-40, y+37, x+40, y+39, x+90, y+59+9*cos(3*a)), red, 15)
    d.line((x+67, y-145, x+67, y+52), ink, 6)
    _oval(d, x+59, y+49, 16, 12, gold, ink, 3)
    for i in range(5):
        left = x-146+i*66
        arc = [(left+j, y-74-91*sqrt(max(0, 1-((i*66+j-165)/165)**2)))
               for j in range(67)]
        arc.extend((left+j, y-74-15*sin(pi*j/66)) for j in range(66, -1, -1))
        d.polygon(arc, red if i%2==0 else "#ff7451", ink, 3)
    d.line((x+19, y-174, x+19, y-164), ink, 6)
    # Exposed paper speckles in the wax.
    mask = _tooth(24).getchannel(0).point(lambda v: 116 if v>147 else 0)
    im.paste("#fff1ce", (0, 0, *SIZE), mask)
    return _grain(im, 20)


def _mist(a):
    im = Image.new("RGB", SIZE, "#f3efde")
    d = ImageDraw.Draw(im)
    _oval(d, 438, 95+8*sin(a), 38, 38, "#bf5040")
    for k, (cx, height, width, ink) in enumerate([
            (300, 166, 230, "#b4bfba"), (564, 196, 122, "#849695"),
            (154, 238, 117, "#42595b"), (9, 180, 99, "#20383c")]):
        mask = Image.new("L", SIZE)
        brush = ImageDraw.Draw(mask)
        rng = Random(16)
        for x in range(640):
            p = x+k*8*sin(a)
            r = max(0, 1-abs((p-cx)/width))
            h = height*r**0.76*(1+.09*sin(p/14)+.043*cos(p/4)+.022*sin(p))
            if h > 0:
                brush.line((x, 260-h, x, 260), rng.randrange(140, 255))
        mask = mask.filter(ImageFilter.GaussianBlur(2))
        mask = ImageChops.multiply(mask, Image.linear_gradient("L").resize(SIZE)
                                  .point(lambda v: max(0, min(255, (184-v)*4))))
        im.paste(ink, (0, 0, *SIZE), mask)
    ink = "#1f3030"
    for i in range(7):
        x, y = 269+21*i+27*sin(a), 102-7*i+14*sin(i)
        h = 6*cos(a*3+i)
        d.line((x-8, y-h, x, y+2, x+9, y-h-2), ink, 2)
    x, y = 366+67*sin(a), 274+3*cos(2*a)
    for i in range(54):
        u, v = x+rng.randrange(-149, 117), y+rng.randrange(1, 49)
        d.line((u, v, u+15+11*cos(i+2*a), v), "#aab4ae")
    d.polygon([(x-72, y-10), (x, y-4), (x+66, y-14),
               (x+44, y+1), (x-54, y+3)], ink)
    d.line((x, y, x, y-96), ink, 3)
    d.polygon([(x-3, y-93), (x-41-7*cos(a), y-30), (x-3, y-18)], "#956454")
    d.polygon([(x+4, y-75), (x+30, y-25), (x+4, y-21)], "#49595a")
    d.rectangle((53, 52, 74, 85), "#b14234")
    d.line((57, 58, 70, 58, 70, 79, 64, 79, 64, 62, 58, 62, 58, 80), "#f4dfc9", 2)
    return _grain(im)


def _forest(a):
    im = _sky("#fa765b", "#ffda78")
    d = ImageDraw.Draw(im)
    _oval(d, 334, 127+21*sin(a), 76, 76, "#fff1b3")
    for i in range(18):
        _star(d, (77*i)%640, 15+89*(i%7)/7, 3+2*sin(a+i), "#fff5ca")
    for k, color in enumerate(("#e5684d", "#b33747", "#782449", "#321e40", "#16192c")):
        mask = Image.new("L", SIZE)
        cut = ImageDraw.Draw(mask)
        shift = 16*(k+1)*sin(a)
        for x in range(640):
            y = 168+k*38 + 29*sin((x+shift)/75+k) - ((x-320)/36)**2
            cut.line((x, y, x, 360), 255)
            if (x+int(shift))%43==0 and abs(x+int(shift)-320)>90+25*k:
                h = (49+19*k)*(1.1+0.3*sin((x+int(shift))*3))
                for j in range(4):
                    w, v = h*(.09+.037*j), y-h*(1-j*.21)
                    cut.polygon([(x, v), (x+w, v+h*.39), (x-w, v+h*.39)], 255)
        if k==2:
            # The stag is part of the same unbroken sheet as the ridge.
            _oval(cut, 315, 217, 43, 18, 255)
            cut.polygon([(334, 218), (359, 167), (371, 170), (355, 221)], 255)
            cut.polygon([(354, 155), (370, 163), (390, 171), (383, 180),
                         (360, 178)], 255)
            for i in (283, 297, 338, 349):
                cut.line((i, 220, i-4, 243, i+3, 280), 255, 6)
            for side in (-1, 1):
                cut.line((364, 168, 364+side*15, 146, 364+side*23, 119), 255, 4)
                cut.line((364+side*16, 143, 364+side*32, 138, 364+side*38, 126), 255, 3)
                cut.line((364+side*17, 142, 364+side*10, 127), 255, 3)
        shadow = mask.transform(SIZE, Image.Transform.AFFINE, (1, 0, 5, 0, 1, 7))
        im.paste("#301328", (0, 0, *SIZE), shadow.filter(ImageFilter.GaussianBlur(5))
                 .point(lambda x: x*.46))
        im.paste(color, (0, 0, *SIZE), mask)
    return _grain(im)


def _aerostat(a):
    paper, ink = "#efdeb8", "#523424"
    im = Image.new("RGB", SIZE, paper)
    d = ImageDraw.Draw(im)
    for y in range(0, 360, 5):
        d.line([(x, y+2*sin(x/36+y/16)) for x in range(0, 646, 5)], "#b2946a")
    for i in range(10):
        x, y = (i*283)%770-68+48*cos(a), 45+(i*61)%250
        for j in range(8):
            r = 12+17*(1+cos(j*5))
            _oval(d, x+j*16, y-r*.35, r, r, paper, ink)
            for v in range(0, int(r), 4):
                d.arc((x+j*16-r, y-r*1.35-v, x+j*16+r, y+r*.65-v), 60, 127, ink)
    x, y = 320+54*sin(a), 130+20*cos(a)
    for i in range(4):
        u = x-65+i*43
        d.line((u, y+73, x-18+12*i, y+153), ink, 2)
    # Lines of constant longitude curve around the inflated silk panels.
    for i in range(-11, 11):
        def seam(j, v):
            return (x+108*sin(j*pi/22)*cos(v), y+100*sin(v)+34*max(0, sin(v))**6)
        points = [seam(i, v*pi/100) for v in range(-50, 51)]
        points += [seam(i+1, v*pi/100) for v in range(50, -51, -1)]
        d.polygon(points, paper if i%2 else "#c29b69", ink)
    for i in range(-93, 122, 3):
        w = 108*sqrt(max(0, 1-(i/(132 if i>0 else 100))**2))
        for side in (-1, 1):
            u = x+w*side
            d.line((u, y+i, u-w*side*(.36+.21*side), y+i+6), ink)
    d.rectangle((x-20, y+147, x+20, y+173), ink)
    for i in range(6):
        d.line((x-19, y+149+i*4, x+18, y+150+i*4), paper)
    for i in range(9):
        d.line((x-16+i*4, y+147, x-15+i*4, y+173), ink, 2)
    return _grain(im, 14)


def _pond(a):
    im = Image.new("RGB", SIZE, "#184963")
    d = ImageDraw.Draw(im)
    cream, black = "#ffedbd", "#152d3a"
    for i in range(0, 410, 39):
        for j in range(-1, 9):
            x = j*90+45*(i%2)+13*sin(a)
            for r in range(45, 5, -6):
                d.pieslice((x-r, i-r, x+r, i+r), 180, 360, "#184963", "#639294", 2)
    for x, y, r in [(49, 38, 107), (143, 26, 57), (563, 347, 109), (460, 350, 49)]:
        d.pieslice((x-r, y-r, x+r, y+r), 65, 393, "#759765", black, 3)
        for i in range(2, 13):
            d.line((x, y, x+.92*r*cos(i*.51), y+.92*r*sin(i*.51)), "#405951", 2)
    # Tail flick propagates down the centreline, keeping every scale attached.
    def body(u, v=0):
        return (134+u+29*cos(a)+v*.30,
                247-.34*u+sin(a*2+u/57)*(.00029*(350-u)**2+10)+v)
    for s in (-1, 1):
        d.polygon([body(250, s*30), body(166, s*(97+6*cos(2*a))),
                   body(227, s*78), body(276, s*35)], cream, black, 3)
        d.polygon([body(43), body(-48, s*56), body(-9, s*10), body(68)], "#f3b277", black, 2)
        for i in range(1, 9):
            d.line([body(250, s*33), body(171+i*6, s*(96-i*2))], "#a45134")
    def radius(u):
        return 63*sqrt(max(0, 1-((u-181)/181)**2))*(.38+.0023*u)
    d.polygon([body(u, s*radius(u)) for s in (-1, 1)
               for u in (range(362) if s==1 else range(361, -1, -1))], cream, black, 3)
    for i in range(4, 24):
        u = i*12
        for j in range(-4, 5):
            v = j*15+7*(i%2)
            if abs(v)+8 < radius(u):
                color = "#e64c28" if sin(u*.041+v*.031)+cos(u*.069-v*.025)>-.35 else cream
                _oval(d, *body(u, v), 12, 9, color, "#63372c")
    _oval(d, *body(310), 22, 29, "#df4225")
    for s in (-1, 1):
        _oval(d, *body(322, s*32), 9, 9, cream, black, 2)
        _oval(d, *body(324, s*32), 5, 5, black)
        d.line([body(356, s*9), body(369, s*20), body(368, s*38)], cream, 2)
    for i in range(3):
        x, y = body(402+i*19, 8*cos(i+a))
        _oval(d, x, y, 6+i*2, 6+i*2, None, cream, 2)
    return _grain(im, 14)


def _crane(a):
    lamp = Image.radial_gradient("L").resize(SIZE)
    im = ImageOps.colorize(lamp, "#ffe994", "#a23417")
    d = ImageDraw.Draw(im)
    ink, ruby, gold = "#240f18", "#92231a", "#fca635"
    for s in (0, 640):
        for i in range(9):
            r = 173-15*i
            _oval(d, s, -10, r, r*1.47, ruby if i%2 else ink, gold, 2)
    for x in range(0, 640, 25):
        _oval(d, x, 0, 14, 16, ink, ruby, 3)
        d.line((x, 14, x, 27), ink, 2)
    y = 190+11*cos(a)
    for x in (262, 302):
        d.line((x, y, x-13, 260, x+4, 311, x+35, 313), ink, 7, "curve")
        _oval(d, x-13, 260, 7, 7, ruby, ink, 3)
    d.line((282, y, 201, 390), ink, 3)
    d.polygon([(238, y-27), (111, y-25), (159, y-5), (118, y+8), (258, y+21)], ink)
    _oval(d, 279, y, 91, 39, ink)
    _oval(d, 280, y, 78, 31, ruby, gold, 2)
    xh, yh = 427+28*sin(a), 95+40*cos(a)
    d.line([(332, y), (387, y-18), (387, yh+24), (xh, yh)], ink, 19, "curve")
    d.line((xh, yh, 596, 396), ink, 2)
    _oval(d, xh, yh, 30, 21, ink)
    _oval(d, xh-3, yh-17, 16, 8, ruby)
    _oval(d, xh+11, yh-3, 6, 6, gold)
    _oval(d, xh+12, yh-3, 3, 3, ink)
    d.polygon([(xh+21, yh-8), (xh+114, yh+8), (xh+21, yh+9)], ink)
    for i in range(9):
        b = 3.38+i*.124+.35*sin(2*a)
        w = 164-i*6
        tip = (298+w*cos(b), y+w*sin(b))
        d.line([(298, y), tip], ink, 22)
        d.line([(298, y), tip], ruby, 14)
        d.line([(298, y), tip], gold, 2)
        _oval(d, *tip, 8, 8, gold, ink, 3)
    for x, v in [(298, y), (387, y-18), (387, yh+24)]:
        _oval(d, x, v, 9, 9, gold, ink, 3)
        _oval(d, x, v, 3, 3, ink)
    d.rectangle((0, 315, 640, 360), ink)
    for x in range(0, 660, 22):
        _star(d, x, 338, 9, ruby, 6)
    return _grain(im, 14)


def _folio(a):
    im = Image.new("RGB", SIZE, "#efdba7")
    d = ImageDraw.Draw(im)
    gold, red, navy = "#e6ad42", "#ae3029", "#163060"
    d.rectangle((201, 42, 439, 318), navy, red, 8)
    d.rectangle((212, 53, 428, 307), None, gold, 3)
    for s in (-1, 1):
        for k in range(4):
            x, y = 320+s*(157+45*(k%2)), 60+78*k
            path = []
            for j in range(94):
                b = j*.1
                r = 4+b*5.7
                path.append((x+s*r*cos(b), y+r*sin(b)))
            d.line(path, navy, 6)
            d.line(path, gold, 3)
            for j in range(20, 94, 9):
                u, v = path[j]
                b = j*.1+.75
                p, q = s*cos(b), sin(b)
                d.polygon([(u, v), (u+10*p-6*q, v+10*q+6*p),
                           (u+27*p, v+27*q), (u+12*p+6*q, v+12*q-6*p)],
                          "#317660" if j%2 else navy, navy)
            for j in range(8):
                _oval(d, x+12*cos(j*pi/4), y+12*sin(j*pi/4), 8, 8, red, navy, 2)
            _oval(d, x, y, 8, 8, gold, navy, 2)
        for j in range(6):
            _star(d, 320+s*(93-7*j), 74+18*j, 5+3*sin(2*a+j), gold)
    # Lombardic initial, gilded fillets and a swinging diamond pendant.
    letter = [(226, 279), (226, 260), (246, 255), (307, 80), (338, 73),
              (395, 255), (414, 259), (414, 279), (332, 279), (332, 261),
              (350, 254), (339, 218), (285, 218), (272, 254), (291, 261), (291, 279)]
    d.polygon(letter, gold, "#fff4ae", 3)
    d.polygon([(293, 193), (313, 129), (333, 193)], navy, "#fff4ae", 2)
    d.line((328, 92, 375, 259), red, 5)
    x = 314+10*sin(a)
    d.line((314, 220, x, 261), gold, 2)
    _star(d, x, 262, 18, gold)
    _star(d, x, 262, 11, red)
    for j in range(8):
        _star(d, 320+112*cos(a+j*pi/4), 180+135*sin(a+j*pi/4),
              7+6*sin(a*2+j), "#fffdd3")
    return _grain(im, 14)


def _transit(a):
    im = _sky("#050913", "#233242")
    d = ImageDraw.Draw(im)
    rng = Random(4)
    for i in range(320):
        x, y = rng.randrange(640), rng.randrange(310)
        r = rng.choice([0, 0, 0, 1])
        _oval(d, x+5*cos(a+i), y+3*sin(a+i), r+.4, r+.4, "#c1a891")
    x, y = 320+98*sin(a), 407+16*cos(a)
    for r, color in [(304, "#364357"), (300, "#787572"), (297, "#db9a60"),
                     (294, "#ffde99"), (291, "#fffbd9"), (288, "#0a101c")]:
        _oval(d, x, y, r, r, color)
    bloom = im.filter(ImageFilter.GaussianBlur(19))
    im = ImageChops.add(im, bloom, scale=1.15)
    d = ImageDraw.Draw(im)
    glow = "#fce4b7"
    u = x+116*cos(a)
    v = y-sqrt(294**2-(x-u)**2)
    d.line((u-149, v, u+149, v), "#dfad7a")
    _star(d, u, v, 16, "#ffffe6")
    for i, char in enumerate("TRANSIT"):
        d.text((320+(i-3)*(65+4*sin(a)), 193), char, glow, font(67), anchor="mm")
    d.text((320, 251), "T H E   L A S T   C R O S S I N G", "#c29d78", font(13), anchor="mm")
    return _grain(im, 5)


def _remix(a):
    im = Image.new("RGB", SIZE, "#f4d32e")
    d = ImageDraw.Draw(im)
    black, paper, pink = "#181825", "#f2eadd", "#fc405d"
    for y in range(0, 360, 10):
        for x in range(0, 350, 10):
            r = 1.9+1.75*sin(x/48+y/70+a)
            _oval(d, x, y, r, r, black)
    rng = Random(11)
    for j, color in enumerate((paper, pink)):
        d.polygon([(330+i*.39+15*j+rng.randrange(-8, 9), i) for i in range(0, 361, 4)]
                  + [(640, 360), (640, 0)], color)
    x, y = 413+18*sin(a), 182+11*cos(a)
    _oval(d, x+9, y+7, 152, 152, paper)
    _oval(d, x, y, 152, 152, black)
    for i in range(68, 152, 4):
        _oval(d, x, y, i, i, None, "#393847")
        for j in (0, 180):
            b = j+a*180/pi+i*.19
            d.arc((x-i, y-i, x+i, y+i), b, b+34, "#898994", 2)
    _oval(d, x, y, 65, 65, "#59d8cc")
    _star(d, x, y, 56, pink, 9)
    _oval(d, x+36*cos(a), y+36*sin(a), 10, 10, paper)
    _oval(d, x, y, 10, 10, black)
    for j, word in enumerate(("SIDE", "B")):
        u, v = 42+j*58, 82+j*113+8*sin(a+j)
        w = 222 if j==0 else 112
        d.polygon([(u, v), (u+w, v-13), (u+w+6, v+82), (u+4, v+95)], paper if j==0 else black)
        d.text((u+w/2, v+39), word, black if j==0 else paper, font(76, True), anchor="mm")
    for j in range(3):
        _star(d, 566+22*j, 61+32*j, 22+7*sin(a+j), paper)
    d.line((600, 256, 539, 306, 488, 258, 427, 321), "#63dbce", 12)
    return _grain(im, 20)


_SCENES = {
    "whiteboard-explainer": _idea,
    "crayon-storybook": _rain,
    "ink-wash": _mist,
    "paper-cut": _forest,
    "copperplate-engraving": _aerostat,
    "ukiyo-e": _pond,
    "shadow-puppet": _crane,
    "illuminated-manuscript": _folio,
    "cinematic-title": _transit,
    "mixed-media-era": _remix,
}


def draw(style, t):
    return _SCENES[style](tau*t)
