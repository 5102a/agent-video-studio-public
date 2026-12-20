"""Camera-compensated checks for an annotated, mostly rigid subject.

Use the original template, not a previous match, to limit drift. Caller must
exclude dissolves, titles, cuts and occlusions. Unknown means inspect the
actual frames; a low-quality match is not evidence that an object stopped.
"""
import math

import cv2 as cv
import numpy as np


class Tracker:
    def __init__(self, plate, subject, *, margin, scales=(1.,)):
        h, w = plate.shape[:2]
        x, y, r, b = subject.bounds(w, h)
        if min(r-x, b-y) < 5 or type(margin) is not int or not 0 <= margin <= max(w, h):
            raise ValueError("invalid subject or search region")
        self.area = (max(0, x-margin), max(0, y-margin),
                     min(w, r+margin), min(h, b+margin))
        patch = cv.cvtColor(plate[y:b, x:r], cv.COLOR_BGR2GRAY)
        self.templates = []
        for a in scales:
            if not .1 <= a <= 4:
                raise ValueError("invalid search scale")
            chip = cv.resize(patch, (max(1,round((r-x)*a)), max(1,round((b-y)*a))),
                             interpolation=cv.INTER_AREA)
            if chip.std() >= 2 and min(chip.shape) >= 5:
                self.templates.append(chip)

    def locate(self, image, lens):
        left, top, right, bottom = self.area
        # Crop to the visible source region *before* matching. Invalid borders
        # must not win against a weaker, but visible, shifted copy of the hull.
        h0, w0 = image.shape[:2]
        left = max(left, math.ceil(-lens.x/lens.scale))
        top = max(top, math.ceil(-lens.y/lens.scale))
        right = min(right, math.floor((w0-1-lens.x)/lens.scale)+1)
        bottom = min(bottom, math.floor((h0-1-lens.y)/lens.scale)+1)
        if left >= right or top >= bottom:
            return None
        matrix = lens.matrix()
        matrix[:, 2] += matrix[:, :2] @ np.float32([left, top])
        roi = cv.warpAffine(cv.cvtColor(image, cv.COLOR_BGR2GRAY), matrix,
                            (right-left, bottom-top), flags=cv.WARP_INVERSE_MAP | cv.INTER_LINEAR)
        # A score competes with all scales, except other fits of the same object.
        best = None
        matches = []
        for chip in self.templates:
            h, w = chip.shape
            if h > roi.shape[0] or w > roi.shape[1]:
                continue
            scores = cv.matchTemplate(roi, chip, cv.TM_CCOEFF_NORMED)
            _, peak, _, (x, y) = cv.minMaxLoc(scores)
            if not math.isfinite(peak):
                continue
            matches.append((scores, w, h))
            if best is None or peak > best[0]:
                best = peak, x+w/2, y+h/2, w, h
        if best is None:
            return None
        peak, cx, cy, width, height = best
        rival = -1.
        for scores, w, h in matches:
            x, y = cx-w/2, cy-h/2
            rx, ry = max(width,w)/2, max(height,h)/2
            scores[max(0,math.ceil(y-ry)):math.floor(y+ry)+1,
                   max(0,math.ceil(x-rx)):math.floor(x+rx)+1] = -1
            rival = max(rival, float(scores.max()))
        return {"x": left+cx, "y": top+cy, "width": width, "confidence": peak,
                    "separation": peak-rival}


def travel(observations, *, confidence=.65, separation=.07, tolerance=2.):
    """Describe the span over reliable samples in source-plate pixels."""
    if (not 0 <= confidence <= 1 or not 0 <= separation <= 2
            or not math.isfinite(tolerance) or tolerance < 0):
        raise ValueError("invalid tracking thresholds")
    points = list(observations)
    good = [p for p in points if p and p["confidence"] >= confidence
            and p["separation"] >= separation]
    out = {"state": "unknown", "samples": points, "accepted": len(good)}
    if len(good) < max(3, math.ceil(.7*len(points))):
        return out
    x, y = ([p[k] for p in good] for k in ("x", "y"))
    span = math.hypot(max(x)-min(x), max(y)-min(y))
    if span > tolerance:
        # Only a unique axis extremum can shrink the bounding box on removal.
        # Check all four candidates so tied distances cannot bias the verdict.
        extremes = {axis.index(edge(axis)) for axis in (x, y) for edge in (min, max)}
        for i in extremes:
            xs, ys = x[:i] + x[i+1:], y[:i] + y[i+1:]
            if math.hypot(max(xs)-min(xs), max(ys)-min(ys)) <= tolerance:
                return dict(out, reason="single_excursion")
    out.update(state="moving" if span > tolerance else "still",
               dx=x[-1]-x[0], dy=y[-1]-y[0], span=span)
    return out
