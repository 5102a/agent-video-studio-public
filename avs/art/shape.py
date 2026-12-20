"""Eleven independent, phase-addressable illustrations for the style gallery."""

from math import cos, pi, sin, tau
from random import Random

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from . import font


def _circle(x, y, r, a):
    return x + r * cos(a), y + r * sin(a)


def _oval(d, x, y, w, h, color, edge=None, width=1):
    d.ellipse((x - w, y - h, x + w, y + h), color, edge, width)


def _gradient(top, bottom):
    strip = Image.new("RGB", (1, 2))
    strip.putdata([top, bottom])
    return strip.resize((640, 360), Image.Resampling.BILINEAR)


def _star(d, x, y, r, n, color, a=0, ratio=.28):
    d.polygon([_circle(x, y, r if i % 2 == 0 else r * ratio, a + i*pi/n)
               for i in range(2*n)], color)


def _glass(a):
    ink = "#110e24"
    im = Image.new("RGB", (640, 360), ink)
    d = ImageDraw.Draw(im)
    colors = ["#35398c", "#2379b9", "#0fc0bd", "#ca3761", "#f38338", "#ffcf65"]
    rng = Random(387)
    for ring, (r, s, base) in enumerate([(0, 49, 4), (49, 118, 2), (118, 141, 4),
                                        (141, 191, 0), (191, 260, 1), (260, 400, 0)]):
        for j in range(24):
            b = j * tau / 24
            offset = (-1)**ring * pi / 48
            p, q = [_circle(320, 180, r, b + k + offset) for k in (0, pi/12)]
            u, v = [_circle(320, 180, s, b + k - offset) for k in (0, pi/12)]
            for pts, idx in [([p, q, v], base), ([p, u, v], base+1)]:
                if ring == 1 and j % 2:
                    idx += 1
                d.polygon(pts, colors[idx], ink, 3)
            if ring in (2, 4):
                x, y = _circle(320, 180, (s+r)/2, b+pi/24)
                _oval(d, x, y, 6, 6, "#fff2a2", ink, 2)
    for j in range(12):
        b = j*tau/12
        x, y = _circle(320, 180, 78, b)
        pts = [_circle(320, 180, 19, b), _circle(x, y, 19, b+pi/2),
               _circle(320, 180, 121, b), _circle(x, y, 19, b-pi/2)]
        d.polygon(pts, "#c32556", ink, 4)
        _oval(d, x, y, 7, 7, "#ffbf60", ink, 2)
    _oval(d, 320, 180, 28, 28, "#ffd667", ink, 5)
    for _ in range(2800):
        x, y = rng.randrange(640), rng.randrange(360)
        d.point((x, y), rng.choice(["#feefbd", "#241432"]))
    glow = Image.new("RGB", im.size)
    light = ImageDraw.Draw(glow)
    for i in range(3):
        x, y = _circle(320, 180, 134, a+i*tau/3)
        _oval(light, x, y, 55, 55, "#ffae45")
        _star(d, x, y, 15, 4, "#ffffdb", ratio=.14)
    return ImageChops.screen(im, glow.filter(ImageFilter.GaussianBlur(48)))


def _miniature(a):
    rng = Random(92)
    im = Image.new("RGB", (640, 360), "#9eba58")
    d = ImageDraw.Draw(im)
    for _ in range(800):
        x, y = rng.randrange(640), rng.randrange(360)
        _oval(d, x, y, 4, 2, rng.choice(["#9cb556", "#b8c565"]))
    for y in (48, 123, 302, 373):
        for x in range(-20, 690, 65):
            x += rng.randint(-12, 12)
            _oval(d, x+12, y, 26, 8, "#69844a")
            if rng.random() < .54:
                d.rectangle((x-18, y-27, x+19, y), "#ffe4aa")
                d.polygon([(x-18,y), (x-28,y-9), (x-28,y-36), (x-18,y-27)], "#b68b69")
                d.polygon([(x-31,y-35), (x+10,y-35), (x+23,y-23), (x-21,y-23)],
                          rng.choice(["#983e34", "#526983", "#dc5a32"]))
                for i in (-11, 3):
                    d.rectangle((x+i,y-17,x+i+7,y-8), "#315263")
            else:
                for j in (0, 18, 31):
                    h = rng.randint(20, 42)
                    d.rectangle((x+j-2,y-16,x+j+2,y), "#763d27")
                    _oval(d, x+j, y-h/2-8, 11, h/2, "#326443")
                    _oval(d, x+j-3, y-h/2-12, 8, h*.38, "#68a442")
    d.rectangle((0,156,640,215), "#927b64")
    for x in range(0,640,10):
        d.rectangle((x,164,x+4,206), "#4d433e")
    for y in (171,198):
        d.line((0,y,640,y), "#e2dacf", 4)
    for i in range(7):
        x = int((a/tau*840 - i*120) % 840) - 100
        d.rounded_rectangle((x-46,177,x+59,207), 7, "#554536")
        d.rounded_rectangle((x-54,153,x+54,195), 6, "#e83827", "#7d2721", 2)
        d.rectangle((x-53,177,x+53,189), "#ffeaaa")
        for j in range(-47,46,16):
            d.rectangle((x+j,178,x+j+11,186), "#18394b")
        d.rounded_rectangle((x-54,149,x+54,174), 6, "#faf7e5", "#b7b6af", 2)
        for j in (-32,14):
            d.rectangle((x+j,154,x+j+18,167), "#c4c5be")
    mask = Image.new("L", (1,360))
    mask.putdata([min(255, int(255*(abs(y-182)/145)**2)) for y in range(360)])
    return Image.composite(im.filter(ImageFilter.GaussianBlur(6)), im, mask.resize(im.size))


def _geometry(a):
    im = Image.new("RGB", (640, 360), "#10132c")
    d = ImageDraw.Draw(im)
    for j in range(126):
        b = j*tau/126
        r = 98 + 32*sin(5*b+a)
        x, y = _circle(320, 180, r, b)
        color = tuple(int(153+96*cos(3*b+a+i)) for i in (0, 2.1, 4.2))
        pts = []
        for k in range(65):
            u = k*tau/64
            dx, dy = 89*cos(u), 34*sin(u)
            v = b*3 + a
            pts.append((x+dx*cos(v)-dy*sin(v), y+dx*sin(v)+dy*cos(v)))
        d.line(pts, color)
    for i in range(72):
        x, y = _circle(320, 180, 233 + 13*cos(6*i*tau/72+a), i*tau/72)
        _oval(d, x, y, 2, 2, "#fee1a9")
    return im


def _particles(a):
    im = Image.new("RGB", (640,360), "#050817")
    d = ImageDraw.Draw(im)
    rng = Random(106)
    for _ in range(4400):
        u = rng.random()*tau
        b = u+a
        r = 18 + 275*rng.random()**1.6
        b += r*.015
        x = 320+r*cos(b)
        y = 180+r*(.37*sin(b)-.21*cos(b)) + rng.gauss(0, 12)
        color = rng.choice(("#31b9dc","#254e97","#97eaff") if sin(3*u) < .42
                           else ("#ff7055","#ffba6a","#fff2bd"))
        if rng.random() < .1:
            s = 1.2 + sin(b)
            _oval(d, x, y, s, s, color)
        else:
            d.point((x,y), color)
    haze = im.filter(ImageFilter.GaussianBlur(5))
    return ImageChops.add(im, ImageChops.add(haze, haze))


def _organic(a):
    im = _gradient((255,239,210), (245,194,188))
    d = ImageDraw.Draw(im)
    for x,y,r,c in [(52,300,135,"#a6c9aa"), (610,52,140,"#c4afdb"),
                    (355,177,151,"#e77d83"), (289,164,120,"#ffb286"),
                    (302,169,84,"#ffe8aa"), (310,158,45,"#fbf5db")]:
        b = a+r
        pts = []
        for i in range(128):
            u = i*tau/128
            w = r*(1+.14*sin(3*u+b)+.08*cos(5*u-a))
            pts.append((x+1.25*w*cos(u)+15*cos(b), y+w*sin(u)+9*sin(b)))
        d.polygon(pts, c)
    for j in range(19):
        b = j*2.4
        x, y = 320 + 251*cos(b), 180 + 145*sin(b) + 11*sin(b+a)
        r = 8 + 5*cos(4*b+a)
        _oval(d,x,y,r,r,"#fff6df")
    return im.filter(ImageFilter.GaussianBlur(1.5))


def _comic(a):
    ink = "#190e27"
    im = Image.new("RGB", (640,360), "#fb4366")
    d = ImageDraw.Draw(im)
    for i in range(25):
        b = i*tau/25 + .035*sin(a)
        d.polygon([(320,180), _circle(320,180,420,b), _circle(320,180,420,b+.13)], "#a92061")
    for y in range(0,365,10):
        for x in range(y%20//2,645,10):
            r = 2+sin((x+y)*.018+a)
            _oval(d,x,y,r,r,ink)
    for r, c in [(228,ink), (211,"#ffdc32"), (174,"#fff2c8")]:
        pts = []
        for i in range(30):
            b = i*tau/30
            w = r*(1+.07*sin(a*2))*(1+.08*cos(7*b+a))*(.63 if i%2 else 1)
            pts.append((320+1.47*w*cos(b),180+.83*w*sin(b)))
        d.polygon(pts,c)
    label = Image.new("RGBA", im.size)
    pen = ImageDraw.Draw(label)
    f = font(round(110+9*sin(2*a)), True)
    for x, y, c in [(327,191, "#16cee0"), (320,180,"#fff8e6")]:
        pen.text((x,y), "POP!", c, f, anchor="mm", stroke_width=6, stroke_fill=ink)
    label = label.rotate(8+4*cos(a), Image.Resampling.BILINEAR)
    im.paste(label, mask=label)
    return im


def _vector(a):
    im = Image.new("RGB", (640,360), "#a9e6e6")
    d = ImageDraw.Draw(im)
    _oval(d,455,115,74,74,"#ffbe37")
    for j in range(4):
        x = (j*208+a/tau*832)%832-90
        y = 49 + j%2*52
        _oval(d,x,y,34,20,"#fff9e6")
        d.rounded_rectangle((x-64,y-4,x+55,y+16), 10, "#fff9e6")
    d.polygon([(0,84),(208,206),(377,153),(640,220),(640,360),(0,360)], "#4db7b7")
    d.polygon([(0,149),(204,225),(640,155),(640,360),(0,360)], "#227886")
    d.rectangle((0,226,640,360),"#27b7c6")
    x,y = 300+59*sin(a), 254+6*cos(2*a)
    navy = "#143554"
    d.line((x,y,x,y-202), navy, 5)
    d.polygon([(x-7,y-193),(x-7,y-31),(x-134,y-31)],"#fb5c41")
    d.polygon([(x+7,y-163),(x+7,y-31),(x+122,y-31)],"#fff6dc")
    d.polygon([(x+7,y-163),(x+7,y-31),(x+31,y-31)],"#fdca73")
    d.polygon([(x,y-199),(x+46,y-191+5*sin(3*a)),(x,y-179)], navy)
    d.polygon([(x-143,y-19),(x+147,y-19),(x+109,y+16),(x-110,y+16)],navy)
    for i in range(3):
        y = 266+i*40
        pts = [(x,y+9*sin(x/28+a*(i+1))) for x in range(0,645,4)]
        d.polygon(pts+[(640,360),(0,360)],["#109cae","#106884",navy][i])
        for j in range(5):
            x = (j*150-750*a/tau)%750 - 55
            d.rounded_rectangle((x,y+19,x+44,y+23),2,"#a9e6e6")
    return im


def _guochao(a):
    gold, red, ink = "#f1cd83", "#c72f26", "#112f38"
    im = Image.new("RGB", (640,360), "#f5dfb4")
    d = ImageDraw.Draw(im)
    _oval(d,386,155,128,128,red)
    for j in range(4):
        y = 54+j*51
        x = (j%2)*479-25 + 26*sin(a+j)
        for i in range(4):
            d.arc((x+42*i,y-25,x+42*i+62,y+13), 178, 345, "#bc883b", 2)
        d.line((x-30,y+12,x+187,y+12), "#bc883b", 2)
    for j, color in enumerate(["#438579","#1e6364", ink]):
        for i in range(-1,8):
            x = i*105+42*(j%2)+12*sin(a+j)
            y = 258 + 49*j + 25*cos(i*1.9+j)
            for r in range(109,0,-12):
                _oval(d,x,y+54,r,r,color,gold,2)
    for x,y,k in [(174,106,.47), (330,161,1)]:
        up = 84+49*cos(2*a+k)
        y += 12*sin(a+k)
        def wing(points, color, x=x, y=y, k=k):
            d.polygon([(x+k*u,y+k*v) for u,v in points],color,ink,1)
        for i in range(7):
            wing([(-35,9),(-155+i*14,-up+i*3),(-82+i*10,-28),(0,8)],ink)
        wing([(-111,-up*.71),(-63,-up*.61),(0,1),(-19,17)],"#fff5d8")
        for dy in (4,10):
            d.line((x-32*k,y+5*k,x-156*k,y+dy*k),ink,2)
        wing([(-91,3),(-28,-7),(18,-5),(89,-29),(98,-22),(39,7),(-15,19)],"#fff6da")
        wing([(87,-30),(136,-29),(88,-21)],ink)
        _oval(d,x+85*k,y-27*k,10*k,6*k,ink)
        _oval(d,x+85*k,y-31*k,6*k,3*k,red)
        wing([(-63,9),(-103,up*.64),(-41,up*.52),(13,0)],"#ffefca")
        for j in range(5):
            wing([(-84+j*11,up*.46),(-113+j*16,up*.82),(-44+j*7,up*.36)],ink)
    return im


def _painterly(a):
    im = _gradient((61,72,130), (255,171,97))
    d = ImageDraw.Draw(im)
    rng = Random(47)
    for _ in range(1800):
        x, y = rng.randrange(640), rng.randrange(224)
        b = sin(x*.018+y*.026+a)*.68
        color = rng.choice(["#767ba1","#aa8b9e","#dc9992"] if y<130 else
                           ["#fab379","#ffce86","#de8875"])
        d.line((x,y,*_circle(x,y,rng.randint(5,36),b)), color,rng.randint(1,5))
    _oval(d,412,146,41,41,"#ffefa1")
    for j in range(3):
        for x in range(0,640,3):
            h = int(175+19*j+16*sin(x*.013+j*3)+6*cos(x*.048)+rng.random()*6)
            d.line((x,h,x,229),["#97648a","#635480","#364268"][j],4)
    d.rectangle((0,225,640,360),"#475988")
    for _ in range(1950):
        x, y = rng.randrange(640), rng.randrange(225,360)
        glitter = abs(x-408) < rng.random()*(y-160)*.55
        c = rng.choice(["#ffe795","#e8955d","#ffba70"] if glitter else
                       ["#236084","#7479a1","#2d396a","#b2829d"])
        x += 12*sin(y*.22+a)
        d.line((x,y,x+rng.randrange(5,33),y+1),c,rng.randint(1,4))
    for x,y,h in [(70,353,210),(178,346,175),(128,350,325)]:
        for _ in range(530):
            u = rng.random()
            px = x + rng.gauss(0,1)*h*.052*(1-u**3)+9*u*sin(a+u*4)
            py = y-h*u
            d.line((px,py,px+3,py-14),rng.choice(["#102e44","#1a3840","#26514f","#122337"]),5)
    return im


def _anime(a):
    ink = "#291f40"
    im = _gradient((54,73,154),(251,149,147))
    d = ImageDraw.Draw(im)
    for i in range(12):
        x = (i*81 - 972*a/tau)%972 - 166
        y = 28+31*(i%9)
        d.polygon([(x-108,y),(x-17,y-9),(x+16,y-20),(x+116,y)], "#ffbead")
        d.line((x-44,y-7,x+21,y-19,x+93,y-6), "#fff0cc",3)
    for i in range(40):
        x = (i*18-720*a/tau)%720-31
        y = 294+32*cos(i*15)
        d.rectangle((x,y,x+22,360), "#50456e")
        d.line((x+4,y,x+4,y-21),"#50456e",2)
        for j in range(3):
            d.rectangle((x+5,y+8+j*9,x+10,y+10+j*9),"#fbaf82")
    x,y = 305+44*sin(a),177+22*cos(a)
    def cel(pts, c, edge=ink):
        d.polygon([(x+u,y+v) for u,v in pts],c,edge,2)
    cel([(-94,-18),(-188,-100),(-133,-100),(35,-16)], "#ae364c")
    cel([(-185,-19),(-207,-79),(-169,-77),(-113,-21)], "#eb4c3c")
    cel([(-30,-15),(3,-57),(61,-57),(109,-19)],"#80dbea")
    cel([(22,-53),(54,-53),(32,-25),(-4,-25)],"#e4ffff",None)
    cel([(-197,-21),(132,-31),(171,-9),(155,19),(71,38),(-41,25),(-192,-4)],"#f7523a")
    cel([(-125,2),(104,17),(157,7),(152,17),(75,34),(-49,21)],"#982d46",None)
    cel([(-194,-19),(129,-28),(145,-18),(-129,-10)],"#ffe79e",None)
    cel([(42,4),(-77,111),(-151,107),(-49,3)],"#ff5940")
    cel([(-53,7),(-88,47),(-6,15)],"#ffbf7a",None)
    cel([(-110,68),(-47,79),(-63,93),(-122,83)],"#ffefc9",None)
    for b in (a*7, a*7+pi):
        d.line((x+173,y-4,x+173+13*cos(b),y-4+73*sin(b)),ink,5)
    _oval(d,x+173,y-4,14,9,"#ffe496",ink,2)
    return im


def _rubber(a):
    ink, paper = "#211b19", "#fff1ce"
    im = Image.new("RGB",(640,360),"#f1d6a2")
    d = ImageDraw.Draw(im)
    for j in range(3):
        for i in range(-1,13):
            x = i*70 - (a/tau*140)%140
            if (i+j)%2:
                d.rectangle((x,270+j*30,x+70,300+j*30),"#9f7850")
    _oval(d,320,300,107,13, ink)
    x,y = 320+24*sin(a),158-15*cos(2*a)
    for k in (-1,1):
        lift = max(0,k*sin(a))*43
        foot = 320+k*66+27*cos(a)*k
        d.line([(x+23*k+23*k*sin(pi*i/20)+(foot-x-23*k)*i/20,
                 y+43+(289-lift-y-43)*i/20) for i in range(21)],ink,13)
        _oval(d,foot+9,288-lift,43,17,paper,ink,5)
        d.arc((foot-30,273-lift,foot+46,297-lift),10,170,ink,2)
        hand = y-49+62*k*sin(a)
        d.line([(x+k*(56+118*i/32),y+5+52*sin(i*pi/32)+(hand-y)*i/32)
                for i in range(33)],ink,13)
        _oval(d,x+k*174,hand,25,25,paper,ink,4)
        for j in (-1,0,1):
            _oval(d,x+k*174+j*15,hand-20+abs(j)*5,10,15,paper,ink,3)
    _oval(d,x,y,87,87,ink)
    _oval(d,x,y,77,76,"#e69445",paper,4)
    d.line((x,y-78,x+13,y-110,x+48,y-114),ink,9)
    for k in (-1,1):
        ex = x+k*23+6*sin(a)
        _oval(d,ex,y-17,19,34,paper,ink,3)
        _oval(d,ex+3,y-15,10,22,ink)
        d.polygon([(ex,y-15),(ex+14,y-29),(ex+14,y-15)],paper)
    _oval(d,x+2,y+10,14,9,ink)
    d.chord((x-42,y+2,x+42,y+58),0,180,ink)
    _oval(d,x,y+48,19,7,"#f07555")
    for k in (-1,1):
        _star(d,320+k*245,117+26*k*cos(a),26+8*sin(a),4,ink,k*a)
    return im


_STYLES = {
    "stained-glass": _glass,
    "tilt-shift-miniature": _miniature,
    "generative-geometry": _geometry,
    "particle-field": _particles,
    "soft-organic": _organic,
    "comic-pop": _comic,
    "flat-vector": _vector,
    "guochao": _guochao,
    "painterly": _painterly,
    "cel-anime-80s": _anime,
    "rubber-hose": _rubber,
}


def draw(style, t):
    return _STYLES[style](t*tau)
