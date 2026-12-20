"""Side-on canal skiff. Coordinates are in units of 1/300 hull length."""
from functools import lru_cache
from math import cos, sin, tau
from random import Random

import cv2
import numpy as np

PERIOD = 3.2
_S = 3
_ORIGIN = (270, 128)


def _brush(layer):
    def paint(rgb, points, size=0):
        pts = np.rint((np.asarray(points) + _ORIGIN) * _S).astype(np.int32)
        ink = (*rgb[::-1], 255)
        if size:
            cv2.polylines(layer, [pts], False, ink, max(1, round(size * _S)))
        else:
            cv2.fillPoly(layer, [pts], ink)
    return paint


@lru_cache(maxsize=1)
def _hull():
    sheet = np.zeros((156 * _S, 450 * _S, 4), np.uint8)
    p = _brush(sheet)
    rand = Random(239).uniform
    dark = (46, 50, 49)
    reed = (163, 134, 93)
    p(dark, [(-149,-33),(-99,-25),(84,-25),(150,-37),(131,-5),
             (106,0),(-115,0),(-134,-6)])
    p((97,78,62), [(-145,-31),(-64,-22),(89,-24),(141,-34),
                   (124,-23),(58,-17),(-110,-17)])
    # The rear opening is seen in three-quarter view. The woven mat
    # overlaps its edge and darkens towards the gunwale.
    p((36,39,39), [(-58,-21),(-56,-43),(-51,-56),(-44,-62),
                   (-34,-63),(-15,-54),(-10,-20)])
    p((112,89,60), [(-57,-21),(-56,-44),(-50,-57),(-43,-62),
                    (-50,-51),(-52,-40),(-53,-22)])
    for i in range(43):
        u = i / 42
        left = -41 + 17 * (1 - (1-u)**3)
        right = 59 + 22 * (1 - (1-u)**3)
        y = -63 + i
        light = rand(-12,13) + 36 * (1-u)**3 - 34*u
        p(tuple(round(c+light) for c in (116,105,84)),
          [(left,y),(left+19,y-.8),(18,y+.3),(right,y-1)],1.3)
        for _ in range(6):
            x = rand(left,right-8)
            p(reed if rand(-1,1) > 0 else (77,73,63),
              [(x,y),(x+rand(1,9),y-.3)],.3)
    for x in (-41,-30,-4,3,30,54,59):
        pts = [(x,-63),(x+8,-59),(x+15,-49),(x+18,-38),(x+19,-21)]
        p(dark,pts,2)
        p(reed,[(a-1,b) for a,b in pts],.65)
    p(dark,[(-22,-20),(-22,-35),(-17,-52),(-15,-24),(82,-26),
            (83,-19),(45,-14),(-59,-16)])
    p((75,64,54), [(-149,-32),(-114,-24),(-45,-19),(57,-19),
                    (113,-25),(149,-36),(132,-12),(63,-7),(-87,-7),(-135,-12)])
    for i in range(170):
        x = rand(-132,120)
        y = rand(-17,-5) - 12*(x/150)**4
        p((52,51,48) if i%3 else (114,93,73),[(x,y),(x+rand(1,12),y-.35)],.4)
    for depth in (0,7,14):
        rim = [(x,-19-15*(x/150)**4 + depth) for x in range(-148+depth,150-depth,6)]
        p(dark,rim,2.3)
        p((169,140,103) if not depth else (94,81,64),
          [(x,y-1) for x,y in rim],.8)
    for x in (-132,-125,-60,-21,77,117):
        y = -20-15*(x/150)**4
        p(dark,[(x,y-4),(x-2,y+9)],2.8)
        p(reed,[(x-1,y-4),(x-3,y+3)],.7)
    p((148,119,82),[(111,-26),(116,-29),(120,-24),(122,-11),(128,-6),(133,-6)],1.6)
    return sheet


def _crew(sheet, a):
    p = _brush(sheet)
    # The sweep turns in depth. Both grips are on the same projected shaft.
    reach, drop = 56-32*cos(a), 34+10*sin(a)
    hip = -105-3*cos(a-.55)
    neck = -99-11*cos(a-.17)
    top = -73 + 4*cos(a)**2 + 2*sin(a)
    coat = (49,64,67)
    shade = (38,46,49)
    straw = (180,143,92)
    p(shade,[(hip-8,-47),(hip+8,-47),(-88,-31),(-84,-25),(-94,-25),
             (hip,-37),(-111,-25),(-120,-25)])
    p(coat,[(neck-7,top),(neck+5,top),(hip+7,-52),(hip+13,-40),
            (hip+5,-41),(hip-7,-38),(hip-15,-40),(hip-10,-51)])
    p((83,94,89),[(neck-6,top),(neck-2,top+2),(hip-7,-50),
                  (hip-5,-45),(hip-12,-41)])
    p(shade,[(neck-3,top+9),(hip-1,-51),(hip+6,-44),(hip-3,-48)])
    p((106,76,54),[(neck-6,top-12),(neck+5,top-11),(neck+7,top-5),
                   (neck+5,top-5),(neck+4,top-1),(neck+1,top-1),(neck,top+3),(neck-5,top)])
    p(shade,[(neck-7,top-10),(neck+5,top-9),(neck-2,top-6),(neck-5,top)])
    p((106,82,51),[(neck-17,top-8),(neck-2,top-19),(neck+17,top-7),(neck+1,top-6)])
    p(straw,[(neck-17,top-9),(neck-2,top-20),(neck+16,top-9),(neck-3,top-11)])
    for i in range(-14,16,4):
        p((137,105,65),[(neck-2,top-19),(neck+i,top-10)],.55)
    p((213,182,130),[(neck-17,top-9),(neck-4,top-11),(neck+17,top-8)],1)
    p(shade,[(-114,-24),(-114,-34)],3)
    def shaft(u):
        return -114+reach*u, -31-drop*u
    p((75,58,44),[shaft(.68),shaft(-1)],2.4)
    p(straw,[shaft(.68),shaft(-.95)],.7)
    x,y = shaft(-1)
    bx,by = shaft(-.69)
    p((81,64,50),[(bx,by-1),(x,y-3),(x-2,y+2),(bx,by+1)])
    for u,offset,color in ((.58,4,shade),(.37,-3,coat)):
        hx,hy = shaft(u)
        sx,sy = neck+offset,top+5
        ex,ey = (sx+hx)*.5-4, (sy+hy)*.5+8-3*sin(a)
        p(color,[(sx-4,sy-3),(sx+3,sy-2),(ex+3,ey-4),(hx,hy-3),
                 (hx-1,hy+3),(ex,ey+6),(ex-4,ey+4)])
        p((106,106,91),[(sx-4,sy-2),(ex-4,ey+3),(ex,ey+4)],1.1)
        p((151,108,70),[(hx-2,hy-2),(hx+2,hy-2),(hx+2,hy+1),(hx,hy+2),(hx-2,hy+1)])
    return x,y


def _travel(t):
    a = tau*t/PERIOD
    return .105*t + .009*(1-cos(a))


def draw(im, t, *, x, y, width, direction=1):
    """Paint onto uint8 BGR. x is the centre at t=0, y the waterline."""
    if direction not in (-1,1) or width <= 0:
        raise ValueError("Expected positive width and direction ±1")
    a = tau*t/PERIOD
    scale = width / 300
    cx = x + direction*width*_travel(t)
    height, length = im.shape[:2]
    left, right = max(0,int(cx-width)), min(length,int(cx+width)+1)
    upper, lower = max(0,int(y-118*scale)), min(height,int(y+100*scale)+1)
    if left >= right or upper >= lower:
        return
    layer = _hull().copy()
    blade, depth = _crew(layer,a)
    p = _brush(layer)
    foam = (211,211,186)
    for i in range(10):
        start = -143 - 7*i
        rise = i*.85 + sin(3*i+t*3)
        p(foam if i%3 else (83,102,98),
          [(start,rise),(start-12,rise+.2),(start-40+i,rise+3)],.7)
    for i in range(5):
        p(foam,[(126+i*2,-3+i*.6),(117-i*3,i*.9),(74-i*10,i+1)],.55)
    # Rings left at the catch and release stay behind in world coordinates.
    for phase, contact in ((0,-138),(.5,-202)):
        age = (t/PERIOD-phase)%1
        rx = contact - 300*(_travel(t)-_travel(t-age*PERIOD))
        if age < .55:
            radius = 6+age*83
            for j in range(4):
                angles = np.linspace(j*1.57+t*.5,j*1.57+t*.5+1.03-age,12)
                p(foam,[(rx+radius*cos(b),3+.15*radius*sin(b)) for b in angles],
                  1.3-2*age)
    if depth > 0:
        p(foam,[(blade-8,depth),(blade,depth-1),(blade+12,depth)],1)
    layer = cv2.GaussianBlur(layer, (7,7), max(.95,1.15/scale))
    # Sample directly at subpixel positions to avoid stepping in long glides.
    u = ((np.arange(left,right)[None,:]-cx)*direction/scale).astype(np.float32)
    v = ((np.arange(upper,lower)[:,None]-y)/scale).astype(np.float32)
    bob = .85*sin(a-.4) + .48*sin(3.7*t) + u*.006*cos(a)
    target = im[upper:lower,left:right]
    def over(xx, yy, opacity):
        mapx, mapy = np.broadcast_arrays((xx+_ORIGIN[0])*_S,(yy+_ORIGIN[1])*_S)
        pixels = cv2.remap(layer,mapx,mapy,cv2.INTER_LINEAR)
        alpha = opacity[...,None]
        target[:] = np.clip(target*(1-alpha*pixels[:,:,3:]/255)
                            + pixels[:,:,:3]*alpha,0,255)
    wave = np.sin(.95*v+3*t+.04*u) + .55*np.sin(2.7*v-2*t)
    over(u+wave*(1+.07*v), -v*1.24-bob+wave*2,
         np.clip(.42-v*.005+.085*wave,0,.50)*(v>0))
    over(u,v-bob,np.where(v<0,.82,np.maximum(.41,.82-v*.07)).astype(np.float32))
