"""Compare a single optional layer or actor beat with timings held constant."""
from dataclasses import dataclass

import cv2 as cv
import numpy as np

from ..project import _number


@dataclass(frozen=True)
class Trial:
    """A controlled intervention on one shot, in shot-local frames."""
    shot: int
    action: str
    start: int
    end: int

    def validate(self, plan):
        staged = plan.staging
        i = _number(self.shot, 1, len(staged.shots), "trial shot")
        shot = staged.shots[i-1]
        length = shot.end - shot.start
        _number(self.start, 0, length-1, "trial start")
        _number(self.end, self.start+1, length, "trial end")
        row = plan.by_start[shot.start]
        on = row.active(add=(self.action,))
        off = row.active(remove=(self.action,))
        if on - off != {self.action}:
            raise ValueError("choose a leaf action; dependent actions would also change")
        return shot

    def pairs(self, plan, render):
        """Yield (frame number, action on, action off) before lossy encoding."""
        shot = self.validate(plan)
        for n in range(shot.start+self.start, shot.start+self.end):
            a = render(n, {self.shot: {"add": [self.action]}})
            b = render(n, {self.shot: {"remove": [self.action]}})
            if a.shape != b.shape or a.dtype != np.uint8 or b.dtype != np.uint8:
                raise ValueError("trial render mismatch")
            yield n, a, b


def difference(a, b, threshold=3):
    """Return a changed-pixel count and bounds, never an aesthetic verdict."""
    _number(threshold, 0, 254, "threshold")
    mask = (cv.absdiff(a, b).max(axis=2) > threshold).astype(np.uint8)
    return cv.countNonZero(mask), cv.boundingRect(mask)
