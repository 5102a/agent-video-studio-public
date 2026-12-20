"""Procedural instrument, retro display and material studies for the AVS gallery."""

from math import cos, pi, sin, tau

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from . import font

SIZE = (640, 360)
X, Y = np.meshgrid(np.arange(640, dtype=np.float32), np.arange(360, dtype=np.float32))


def _rgb(r, g, b):
    return Image.fromarray(np.clip(np.stack((r, g, b), axis=-1), 0, 255).astype("uint8"))


def _sky(*colors):
    ramp = Image.new("RGB", (1, len(colors)))
    for row, color in enumerate(colors):
        ImageDraw.Draw(ramp).point((0, row), color)
    return ramp.resize(SIZE, Image.Resampling.BILINEAR)


def _glow(im, radius):
    return ImageChops.add(im, im.filter(ImageFilter.GaussianBlur(radius)))


def _disc(d, x, y, r, fill=None, outline=None, width=1):
    d.ellipse((x-r, y-r, x+r, y+r), fill, outline, width)


def _blueprint(t):
    im = _sky("#083777", "#1159a4", "#07367b")
    d = ImageDraw.Draw(im)
    ink, line, gold = "#edfcff", "#82cef6", "#ffdc74"
    for i in range(0, 641, 16):
        color = "#3679b5" if i % 80 == 0 else "#1c5da3"
        d.line((i, 0, i, 360), color)
        d.line((0, i, 640, i), color)

    def polar(r, a):
        return 279 + r*cos(a), 178 + r*sin(a)

    for r in (76, 97, 112, 118, 137, 140):
        _disc(d, 279, 178, r, outline=ink if r in (112, 140) else line)
    for i in range(120):
        a = i*tau/120
        d.line([polar(121, a), polar(133 if i % 5 == 0 else 127, a)], line)
    for i in range(8):
        a = i*pi/4
        x, y = polar(104, a)
        _disc(d, x, y, 5, outline=ink)
        d.line((x-3, y, x+3, y), ink)
    # The inner vertices of the iris run on a common cam.
    s = .5-.5*cos(tau*t)
    r = 23 + 41*s
    for i in range(8):
        a = i*pi/4 + s*.36
        blade = [polar(r, a), polar(r, a+pi/4), polar(97, a+1.51)]
        blade.extend(polar(97, a+1.51-j*pi/48) for j in range(1, 13))
        d.polygon(blade, "#2164a0" if i % 2 else "#124888", ink)
    d.line((73, 178, 455, 178), line)
    d.line((279, 18, 279, 340), line)
    _disc(d, 279, 178, r, outline=gold, width=2)
    for y in (38, 318):
        d.line((60, y, 264, y), line)
        d.line((62, y+5, 72, y-5), ink, 2)
    d.line((67, 38, 67, 318), ink)
    d.rectangle((41, 165, 94, 190), "#104581")
    d.text((67, 178), "140.0", ink, font(14), anchor="mm")
    for y, label, pt in [(82, "CAM RING", (387, 119)), (228, "IRIS", (279+r, 178))]:
        d.line([pt, (465, y), (590, y)], gold)
        _disc(d, *pt, 3, gold)
        d.text((472, y-23), label, ink, font(16, True))
    d.text((473, 236), f"{r:.1f} mm", gold, font(18))
    return im


def _hud(t):
    im = Image.new("RGB", SIZE, "#020816")
    d = ImageDraw.Draw(im)
    cyan = "#38e5e2"
    for i in range(9):
        r = 56+16*i
        d.ellipse((320-r, 304-r*.22, 320+r, 304+r*.22), outline="#106578" if i%3 == 0 else "#093340")
    for i in range(18):
        a = i*pi/9+tau*t
        d.arc((163, 271, 477, 337), a*180/pi, a*180/pi+12, cyan, 2)
    cy = 161+7*sin(tau*t)
    for i in range(120):
        a = i*tau/120
        r = 144 if i%5 else 154
        d.line((320+138*cos(a), cy+138*sin(a), 320+r*cos(a), cy+r*sin(a)), "#226481")
    # Rotate a sampled sphere in longitude, then tilt it about the screen X axis.
    for j in range(-28, 29):
        lat = j*pi/58
        for i in range(120):
            lon = i*tau/120
            a = lon+tau*t
            x, z = cos(lat)*sin(a), cos(lat)*cos(a)
            y, z = .94*sin(lat)-.342*z, .342*sin(lat)+.94*z
            if z < 0:
                continue
            land = sin(4*lon+3*lat)+cos(7*lat-2*lon)+.6*sin(11*lon-9*lat)
            u, v = 320+115*x, cy+115*y
            if land > .42:
                d.rectangle((u, v, u+2, v+2), cyan if z>.36 else "#138abb")
            elif i%5 == 0 or j%4 == 0:
                d.point((u, v), "#428eaa")
    _disc(d, 320, cy, 116, outline="#149daa")
    for i in range(3):
        start = t*360+120*i
        d.arc((191, cy-129, 449, cy+129), start, start+65, cyan, 3)
    for x in (65, 515):
        for k in range(24):
            w = int(6+48*(sin(k*.33+x+tau*t)**6))
            d.rectangle((x, 90+k*6, x+w, 92+k*6), "#ed7848" if k%8 == 0 else "#137899")
    return _glow(im, 5)


def _platform(t):
    im = _sky("#4899ea", "#68def0", "#ffe9a6").resize((160, 90))
    d = ImageDraw.Draw(im)
    for i in range(5):
        x = (i*43-215*t)%215-30
        y = 13+i%3*8
        for u, r in [(0, 5), (7, 8), (16, 4)]:
            _disc(d, x+u, y-r, r, "#fff7ce")
        d.rectangle((x-4, y-5, x+19, y), "#fff7ce")
    for depth, c in enumerate(("#52b5c5", "#188a95")):
        for i in range(9):
            x = i*24-22
            y = 34+depth*15+int(9*sin(i*7+depth))
            d.rounded_rectangle((x, y, x+28, 98), 12, c)
            d.line((x+5, y+9, x+5, y+17), "#8cdccd", 2)
    for x, w, y in [(-1, 49, 64), (63, 33, 59), (110, 52, 64)]:
        d.rectangle((x, y, x+w, 90), "#582f58")
        for i in range(x+1, x+w-4, 6):
            for j in range(y+6, 91, 6):
                d.rectangle((i, j, i+4, j+4), "#a65751" if (i+j)%4 else "#cf7950")
        for i, c in enumerate(("#243545", "#c9ff68", "#68c645", "#297853")):
            d.rectangle((x, y+2*i, x+w, y+2*i+1), c)
    for i in range(5):
        x, y = 52+14*i, 36-int(16*sin(i*pi/4))
        w = round(1+2*abs(cos(tau*t+i*.6)))
        d.ellipse((x-w, y-4, x+w, y+4), "#ffd939", "#aa4b28")
        d.line((x, y-2, x, y+1), "#fff7ae")
    # A scarfed kitten hops between ledges.
    x = round(21+47*(1-cos(tau*t)))
    y = round(63-5*sin(tau*t)**2-28*abs(sin(2*tau*t)))
    sprite = ("xx.......xx", "xox.....xox", "xooxxxxxoox", "xooooooooox",
              "xooxoooxoox", "xooxoooxoox", "xooowwwooox", ".xwwxwxwwx.",
              "xxrrrrrrrxx", "..xowwwox..", "..xowwwox..", "..xx...xx..")
    colors = {"x": "#2a1a3a", "o": "#ff8936", "w": "#fff1ce", "r": "#f2313d"}
    for j, row in enumerate(sprite):
        for i, key in enumerate(row):
            if key != ".":
                u = x+2*i
                v = y-24+2*j
                d.rectangle((u, v, u+1, v+1), colors[key])
    return im.resize(SIZE, Image.Resampling.NEAREST)


def _island(t):
    im = _sky("#1c2157", "#6558ae", "#f599a7").resize((320, 180))
    d = ImageDraw.Draw(im)
    for i in range(60):
        d.point((i*97%320, i*i*7%100), "#ffdfd7")
    _disc(d, 238, 46, 23, "#ffd6a1")
    y = 105+round(3*sin(tau*t))
    for k in range(26, -1, -1):
        color = "#282144" if k>20 else "#573860" if k>6 else "#228d80"
        d.polygon([(63,y+k), (160,y-43+k), (257,y+k), (160,y+43+k)], color if k else "#69d18e")
    for i in range(1, 19):
        x = 65+10*i
        h = y+43-round(abs(160-x)*.44)
        d.line((x,h+6,x,h+22), "#36234d", 2)
    d.polygon([(124,y+27), (145,y+36), (145,180), (124,180)], "#43cadd")
    for i in range(9):
        h = (i*6+round(t*54))%54
        d.line((124, y+27+h, 145, y+36+h), "#adfafa", 2)
    for x, h in [(99,-7), (119,-15), (203,-12), (221,0), (183,17), (135,11)]:
        d.rectangle((x-2,y+h-15,x+2,y+h), "#5c334a")
        for j in range(3):
            v = y+h-6-j*7
            w = 11-j*2
            d.polygon([(x-w,v), (x,v-18), (x+w,v)], "#12536a")
            d.polygon([(x,v-18), (x+w,v), (x,v-3)], "#269e90")
    for i in range(57):
        w = 13-i//12
        d.line((159-w,y-i,159+w,y-i), "#e65355" if i//11%2 else "#fff3d0")
        d.line((159-w,y-i,155,y-i), "#9f3759" if i//11%2 else "#bfacc4")
    d.rectangle((150,y-69,168,y-57), "#ffec76", "#352445", 2)
    d.polygon([(146,y-69),(159,y-79),(172,y-69)], "#ec5058")
    for x in (154,163):
        d.line((x,y-69,x,y-57), "#352445")
    u = 159+172*cos(tau*t)
    v = y-63+19*sin(tau*t)
    ImageDraw.Draw(im,"RGBA").polygon([(159,y-63),(u,v-17),(u,v+17)], (255,245,152,108))
    return im.resize(SIZE, Image.Resampling.NEAREST)


def _tape(t):
    im = _sky("#544484", "#e96783", "#ffaf64", "#ffec94")
    d = ImageDraw.Draw(im)
    _disc(d, 423, 156, 75, "#fff1a6")
    for layer, color in enumerate(("#9c4e75", "#563662", "#211b43")):
        ridge = [(x, 214+layer*43+36*sin(.015*x+layer*4)+12*cos(x*.037+layer))
                 for x in range(0, 660, 12)]
        d.polygon(ridge+[(660,360),(0,360)], color)
    for x, y, scale in [(517,123, .35), (324,171,.5), (173,107,1)]:
        x += 43*scale*sin(tau*t)
        y -= 19*scale*cos(tau*t+x*.02)

        def point(i, j, x=x, y=y, scale=scale):
            return x+i*scale, y+j*scale

        for w, c in [(51,"#732b47"), (40,"#ffc86d"), (29,"#d33f4c"), (14,"#ffab59")]:
            d.ellipse([point(-w,-53),point(w,47)], c)
            d.polygon([point(-w*.8,25),point(w*.8,25),point(w*.23,65),point(-w*.23,65)], c)
        for i in (-1,1):
            d.line([point(i*12,64),point(i*7,79)], "#411531", 2)
        d.rectangle([point(-9,77),point(9,89)], "#411531")
    d.text((56, 38), "PLAY  >", "white", font(23,True))
    d.text((429, 292), f"SP  00:04:{int(t*30):02d}", "white", font(18,True))

    # Barrel warp, tracking slip, chroma delay and scan lines.
    u, v = (X-320)/320, (Y-180)/180
    curve = .943+.047*(u*u+v*v)
    slip = np.exp(-((v+1.1-2.2*t)*36)**2)
    ix = (320+320*u*curve+11*slip+1.3*np.sin(v*48+tau*t)).astype("int32")
    iy = (180+180*v*curve).astype("int32")
    data = np.asarray(im)[iy.clip(0,359), ix.clip(0,639)]
    data[:,:,0] = np.roll(data[:,:,0], 3, axis=1)
    light = (.93+.13*np.cos(Y*pi))*(1-.22*(u*u+v*v))
    light[(ix<0)|(iy<0)|(ix>639)|(iy>359)] = 0
    noise = np.random.default_rng(int(t*48)).standard_normal(X.shape, dtype=np.float32)
    return _rgb(*(channel*light+noise*(8+28*slip) for channel in data.transpose(2,0,1)))


def _ascii(t):
    # Project torus surface samples into character cells with a depth buffer.
    u, v = np.meshgrid(np.arange(230)*tau/230, np.arange(90)*tau/90)
    a = .82+.5*sin(tau*t)
    b = tau*t
    x, y, z = (2+np.cos(v))*np.cos(u), (2+np.cos(v))*np.sin(u), np.sin(v)
    nx, ny, nz = np.cos(v)*np.cos(u), np.cos(v)*np.sin(u), np.sin(v)

    def rotate(x, y, z):
        y, z = y*cos(a)-z*sin(a), y*sin(a)+z*cos(a)
        return x*cos(b)-y*sin(b), y*cos(b)+x*sin(b), z

    x, y, z = rotate(x, y, z)
    nx, ny, nz = rotate(nx, ny, nz)
    brightness = np.clip((.55-.21*nx-.35*ny+.26*nz)*9, 0, 9).astype(int)
    cols = (53+x*8.6/(1-z/14)).astype(int)
    rows = (18+y*5.1/(1-z/14)).astype(int)
    cell = rows.clip(0, 35)*106+cols.clip(0, 105)
    depth = np.full(106*36, -10.)
    np.maximum.at(depth, cell, z)
    visible = depth[cell] == z
    grid = np.zeros_like(depth, dtype=int)
    grid[cell[visible]] = brightness[visible]+1
    im = Image.new("RGB", SIZE, "#010902")
    d = ImageDraw.Draw(im)
    face = font(10,True)
    for i, ch in enumerate(" .:-=+*ox#@"):
        if i == 0:
            continue
        glyph = Image.new("RGB", (8,12))
        ImageDraw.Draw(glyph).text((4,5), ch, (5+i*13,70+i*18,24+i*10), face, anchor="mm")
        mask = glyph.convert("L")
        for index in np.flatnonzero(grid==i):
            im.paste(glyph, (int(index%106)*6, int(index//106)*10), mask)
    d.text((23,21), "> mesh.spin()", "#52c66a", font(14))
    d.text((23,316), "ready >" + ("_" if t%0.5 < .25 else ""), "#74ed87", font(14))
    return _glow(im, 2)


def _glitch(t):
    base = Image.new("L", SIZE)
    d = ImageDraw.Draw(base)
    for i in range(16):
        r = 57+i*7
        a = tau*t+i*.043
        d.polygon([(320+r*cos(a+j*pi/3), 180+r*sin(a+j*pi/3)) for j in range(6)],
                  outline=85+i*6, width=2)
    d.rectangle((0,118,639,242), 0)
    d.text((320,178), "ECHO", 255, font(136,True), anchor="mm")
    pixels = np.asarray(base)
    rng = np.random.default_rng(int(t*20))
    dx = np.zeros(360, dtype=int)
    for i in range(24):
        row = int(rng.integers(360))
        dx[row:row+int(rng.integers(1,11))] = rng.integers(-54,55)
    split = int(5+9*sin(3*tau*t)**4)
    col = np.arange(640)-dx[:,None]
    row = np.arange(360)[:,None]
    im = _rgb(pixels[row,(col-split)%640], pixels[row,(col+split)%640], pixels[row,col%640])
    d = ImageDraw.Draw(im)
    for i in range(45):
        x, y = int(rng.integers(640)), int(rng.integers(360))
        d.rectangle((x,y,x+int(rng.integers(8,96)),y+i%4), ("#ff135b","#19fcff","#2012f7")[i%3])
    return im


def _neon(t):
    im = _sky("#100a37", "#59127b", "#fc427e")
    d = ImageDraw.Draw(im)
    for i in range(90):
        d.point((i*137%640, i*i*11%157), "#b294dc")
    for j in range(-92,93):
        y = 134+j-10*sin(tau*t)
        if j>0 and j%15 < j*.1:
            continue
        r = (92**2-j*j)**.5
        d.line((320-r,y,320+r,y), (255, int(135-j*1.21), int(89+j*.55)))
    for side in (0, 1):
        for layer in range(2):
            ridge = [(abs(640*side-i*29), 103+layer*51+10*i+27*sin(i*2+side+layer))
                     for i in range(11)]
            d.polygon(ridge+[(320,225),(640*side,225)], "#260e54" if not layer else "#100935")
            d.line(ridge, "#da39af", 2)
    d.rectangle((0,225,640,359), "#0d0631")
    d.line((0,225,640,225), "#f970b4", 2)
    for i in range(-12,13):
        d.line((320+i*19,226,320+i*104,360), "#398ff2", 2)
    for i in range(9):
        y = 219+6*24**((i+((t*3)%1))%9/9)
        d.line((0,y,640,y), "#7454ed", 2)
    return ImageChops.add(im, im.filter(ImageFilter.GaussianBlur(6)), scale=1.48)


def _glass(t):
    # Orthographic lens. Trace a ray through both spherical interfaces
    # to a striped backdrop, with grazing reflection and a softbox glint.
    a = tau*t
    bg = _sky("#ffc3b0", "#fff5d9", "#9ce1d9")
    d = ImageDraw.Draw(bg)
    for i in range(-6, 16):
        x = i*67+26*sin(a)
        d.polygon([(x,360),(x+26,360),(x+216,0),(x+190,0)],
                  ("#275eb4","#f77b60","#194773")[i%3])
    rgb = np.asarray(bg).astype(np.float32)
    for cx, cy, radius in [(118,93+20*sin(a),50), (531,263-23*sin(a),59),
                           (320+46*cos(a),178+25*sin(a),127)]:
        u, v = (X-cx)/radius, (Y-cy)/radius
        rr = u*u+v*v
        hit = rr < 1
        x, y = u[hit], v[hit]
        r = np.sqrt(rr[hit]).clip(.0001,1)
        z = np.sqrt(1-r*r)
        incident = np.arcsin(r)
        bend = 2*np.arcsin(r/1.47)-incident
        travel = np.sin(bend)+(1.36-np.cos(bend))*np.tan((bend-incident).clip(-1.42,0))
        sx = (cx+radius*x*travel/r).astype(int)%640
        sy = (cy+radius*y*travel/r).astype(int)%360
        reflection = .035+.965*(1-z)**5
        glint = np.exp(-((x+.35)**2*35+(y+.56)**2*270))
        rim = np.exp(-((r-.89)*37)**2)*np.clip((x+y)*.8,0,1)
        rgb[hit] = (rgb[sy,sx]*(1-reflection[:,None]) +
                    (reflection*244+glint*220+rim*159)[:,None])
    return Image.fromarray(rgb.clip(0,255).astype("uint8"))


def _toy(t):
    # Orthographic ellipsoids, shaded at the visible surface with
    # inverse-transpose normals for nonuniform scaling.
    rgb = np.asarray(_sky("#80d5d4", "#c6f6e3", "#77d2ce")).astype(np.float32)
    a = t*tau
    bounce = .5-.5*cos(a)
    x = 315+45*sin(a)
    y = 214-57*bounce
    shadow = np.exp(-((X-x)/107)**2-((Y-290)/15)**2)
    rgb *= 1-(.32-.15*bounce)*shadow[:,:,None]

    def part(cx, cy, w, h, color):
        left, top = max(0,int(cx-w)), max(0,int(cy-h))
        patch = np.s_[top:int(cy+h+1),left:int(cx+w+1)]
        u = (X[patch]-cx)/w
        v = (Y[patch]-cy)/h
        disc = 1-u*u-v*v
        nz = np.sqrt(disc.clip(0,1))
        nx, ny = u*(h/w)**.5, v*(w/h)**.5
        length = np.sqrt(nx*nx+ny*ny+nz*nz)
        diffuse = ((-.46*nx-.68*ny+.57*nz)/length).clip(0,1)
        spec = ((-.26*nx-.39*ny+.88*nz)/length).clip(0,1)**23
        shade = .73+.29*diffuse+.05*v
        highlight = 47*spec+22*(1-nz)**3
        alpha = (disc*min(w,h)*.5).clip(0,1)
        for channel, value in enumerate(color):
            plane = rgb[patch][:,:,channel]
            plane += (value*shade+highlight-plane)*alpha

    yellow = (255,198,39)
    orange = (255,110,27)
    part(x-106,y-27,32,24,yellow)
    part(x,y,119,73,yellow)
    part(x-32,y-6-17*sin(2*a),61,37,(255,218,69))
    part(x+49,y-67,77,75,yellow)
    part(x+117,y-53,44,19,orange)
    part(x+117,y-40,37,11,(231,84,19))
    part(x+62,y-79,11,13,(39,34,54))
    part(x+59,y-83,3,4,(255,255,255))
    part(x+38,y-52,14,8,(255,138,83))
    return Image.fromarray(rgb.clip(0,255).astype("uint8"))


def _liquid(t):
    # Domain-warped height field, with normals derived from surface gradients.
    a = tau*t
    u, v = (X-320)/95, (Y-180)/95
    p = u+.69*np.sin(2*v+a)+.33*np.cos(2*u-v-a)
    q = v+.53*np.cos(u-2*v+a)+.24*np.sin(3*u+v+a)
    height = np.sin(2*p+q+a)+.7*np.cos(p-2*q-a)+.24*np.sin(4*q+p)
    ny, nx = np.gradient(height*23)
    length = np.sqrt(1+nx*nx+ny*ny)
    light = (.5*nx-.62*ny+.6)/length
    gloss = np.maximum(0,(.28*nx-.34*ny+.897)/length)**36
    phase = height*2.4+light*3.3
    gain = 99+59*light
    return _rgb(*(gain*(1+.82*np.cos(phase+offset))+gloss*192+floor
                  for offset, floor in ((.9,15), (3.7,12), (5.5,56))))


_SCENES = {
    "blueprint": _blueprint,
    "hologram-hud": _hud,
    "pixel-game": _platform,
    "pixel-diorama": _island,
    "crt-vhs": _tape,
    "terminal-ascii": _ascii,
    "glitch-digital": _glitch,
    "synthwave-neon": _neon,
    "glass-material": _glass,
    "soft-3d-toy": _toy,
    "liquid-shader": _liquid,
}


def draw(style, t):
    """Render one independently seekable RGB frame at phase t."""
    return _SCENES[style](t)
