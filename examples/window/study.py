"""A separate two-shot animation that imports no film-specific code or media."""
import json
from math import cos, sin
from pathlib import Path

import cv2 as cv
import numpy as np

from avs.art.ablation import Trial, difference
from avs.art.composite import Compositor, Layer
from avs.director import _read
from avs.environment import Weather
from avs.motion_plan import MotionPlan
from avs.motion_review import audit
from avs.performance import pose
from avs.staging import Staging

HERE = Path(__file__).resolve().parent
SIZE = (480, 270)
AA = cv.LINE_AA
INK = (46, 36, 27)


def background():
    y = np.indices(SIZE[::-1], np.float32)[0]
    sky = np.stack([128 + .19*y, 157 + .25*y, 220 + .12*y], axis=2).astype('uint8')
    cv.circle(sky, (205, 148), 56, (188, 231, 255), -1, AA)
    for j in range(3):
        pts = [(s, int(166+17*j+14*sin(s*.022+j)+9*cos(s*.011+j))) for s in range(0,481,3)]
        cv.fillPoly(sky, [np.int32(pts + [(480,270),(0,270)])],
                    [(133,143,147), (104,112,110), (86,84,72)][j], AA)
    for a,b in [((0,0),(480,18)), ((0,0),(30,270)), ((445,0),(480,270)), ((0,231),(480,270))]:
        cv.rectangle(sky, a,b,INK,-1)
    cv.line(sky,(30,227),(445,227),(104,154,203),3,AA)
    cv.ellipse(sky,(341,222),(80,47),0,0,360,INK,-1,AA)
    cv.ellipse(sky,(314,161),(54,46),0,0,360,INK,-1,AA)
    cv.fillPoly(sky,[np.int32([(263,153),(264,100),(309,137)]),
                     np.int32([(328,130),(367,98),(365,158)])], INK,AA)
    for dx in (-1,1):
        for j in range(3):
            cv.line(sky,(314+dx*31,172+j*5),(314+dx*74,165+j*11),INK,1,AA)
    cv.line(sky,(310,173),(317,173),(120,150,198),2,AA)
    eyes(sky, 0.)
    return sky


def strip(im, frame, lens):
    # The cord responds more slowly than its almost weightless paper tag.
    angle = .42 * frame.weather.sway
    x, y = 131 + 57*sin(angle), 18 + 57*cos(angle)
    cv.line(im,(131,18),(round(x),round(y)), INK,2,AA)
    cv.circle(im,(round(x),round(y)),10,(59,90,135),-1,AA)
    left, right = [], []
    for j in range(28):
        k = j/27
        bend = angle + frame.weather.breeze * (1.05*k+.25)
        x, y = x+3.8*sin(bend), y+3.8*cos(bend)
        for side, path in ((-1,left),(1,right)):
            path.append((round(x+8*side*cos(bend)),round(y-8*side*sin(bend))))
    cv.fillPoly(im, [np.int32(left+right[::-1])], (47,75,193),AA)
    cv.polylines(im, [np.int32(left)], False,(93,145,238),1,AA)


def cat(im, frame, lens):
    p = pose(frame.direction.shot, frame.n, frame.active)
    eyes(im, p.closure)


def eyes(im, closure):
    for x in (291,335):
        cv.rectangle(im, (x-13,145), (x+13,167), INK,-1)
        h = round((1-closure)*8)
        cv.ellipse(im,(x,156),(11,h),0,0,360,(94,200,255),-1,AA)
        if h:
            cv.ellipse(im,(x-3,156),(2,h),0,0,360,INK,-1,AA)


def make():
    stage = Staging(_read(HERE/'staging.json'))
    plan = MotionPlan(stage, _read(HERE/'direction.json'))
    field = Weather(stage.fps, stage.frames, wind=[[0,0],[31,.98],[48,.6],[66,-.5],
                    [79,.12],[104,0]], rain=[[0,0]],light=[[0,0]])
    art = background()
    return Compositor(plan, {"yard":field}, SIZE, lambda frame: art,
                      local=[Layer(("strip",),strip),Layer(("blink",),cat)])


def main():
    movie = make()
    before = movie.render(51)
    movie.render(142)
    if not np.array_equal(before, movie.render(51)):
        raise ValueError("state leaked across shots")
    report = audit(movie.plan)
    for number in (1,2):
        trial = Trial(number, "blink", 0, 64)
        changed = [n for n,a,b in trial.pairs(movie.plan,movie.render) if difference(a,b)[0]]
        print(json.dumps({"shot":number, "affected":changed, "chosen":number in
                          report["usage"]["blink"]["used"]}))


if __name__ == "__main__":
    main()
