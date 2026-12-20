"""Film-time weather shared by props, rain, actors and water.

Units: wind and light -1..1, rain 0..1, flow in source pixels per second,
swell in radians. All frames share the same physical clock even across cuts.
"""
from dataclasses import dataclass
from math import exp

from .project import _number
from .staging import _curve


@dataclass(frozen=True, slots=True)
class Conditions:
    wind: float
    breeze: float
    sway: float
    rain: float
    runoff: float
    light: float
    drift: float
    current: float
    swell: float


def _signal(keys, frames):
    """Evaluate Staging's ease-in/out in a single chronological pass."""
    i = 0
    for frame in range(frames):
        while i + 1 < len(keys) and frame >= keys[i+1][0]:
            i += 1
        left, a = keys[i]
        if frame <= left or i+1 == len(keys):
            yield a
        else:
            right, b = keys[i+1]
            u = (frame-left)/(right-left)
            yield a + (b-a)*u*u*(3-2*u)


class Weather:
    """Bake simple forced responses once, then sample arbitrary frames in O(1).

    Light materials follow the breeze. Larger masses follow with a longer
    time constant. Wet surfaces continue to drain when the shower ends.
    """
    def __init__(self, fps, frames, *, wind, rain, light, flow=0.):
        self.fps = _number(fps, 1, 120, "fps")
        _number(frames, 1, 1800 * fps, "weather frames")
        if type(flow) not in (float, int) or not -10000 <= flow <= 10000:
            raise ValueError("invalid flow")
        channels = {}
        for name, curve in (("wind", wind), ("rain", rain), ("light", light)):
            points = _curve(curve, frames)
            lo = 0 if name == "rain" else -1
            if any(not lo <= x <= 1 for _, x in points):
                raise ValueError(f"{name}: out of range")
            channels[name] = points
        signals = zip(*(_signal(channels[k], frames) for k in ("wind","rain","light")))
        dt = 1. / fps
        fast, slow, drain = [1-exp(-dt/tau) for tau in (.14, .82, 1.9)]
        breeze = sway = channels["wind"][0][1]
        runoff = channels["rain"][0][1]
        drift = current = swell = 0.
        self._states = []
        for force, intensity, illumination in signals:
            breeze += (force-breeze) * fast
            sway += (breeze-sway) * slow
            runoff += (intensity-runoff) * (fast if intensity > runoff else drain)
            self._states.append(Conditions(force, breeze, sway, intensity, runoff,
                                           illumination, drift, current, swell))
            drift += breeze * dt
            current += (flow + .4 * sway) * dt
            swell += (1.64 + .41 * abs(sway) + .21 * runoff) * dt

    def at(self, frame):
        return self._states[_number(frame, 0, len(self._states)-1, "weather frame")]

    def travel(self, start, frame):
        """Water displacement since an object entered this shot."""
        return self.at(frame).current - self.at(start).current
