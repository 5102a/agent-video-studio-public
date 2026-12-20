"""Author performance as separate decisions. A rig never schedules itself."""
from dataclasses import dataclass
from math import isfinite

from .project import _number


@dataclass(frozen=True)
class Blink:
    """Local frames from a *motivated* onset, with an asymmetric recovery."""
    onset: int
    close: int
    hold: int
    reopen: int
    amount: float = 1.

    def keys(self, frames):
        _number(self.onset, 0, frames-1, "blink start")
        for key, minimum in (("close", 1), ("hold", 0), ("reopen", 1)):
            _number(getattr(self, key), minimum, frames-1, key)
        if type(self.amount) not in (float, int) or not 0 < self.amount <= 1:
            raise ValueError("expected closure in (0,1]")
        shut = self.onset + self.close
        lift = shut + self.hold
        end = lift + self.reopen
        if end >= frames:
            raise ValueError("blink exceeds the shot")
        frameset = [[self.onset, 0.], [shut, self.amount]]
        if self.hold:
            frameset.append([lift, self.amount])
        return frameset + [[end, 0.]]


def blink_track(frames, *events):
    """Emit a Staging curve, or an empty list when the actor holds their gaze."""
    keys = []
    for event in events:
        if keys and event.onset <= keys[-1][0]:
            raise ValueError("overlapping or unordered blinks")
        keys.extend(event.keys(frames))
    return keys


@dataclass(frozen=True)
class Pose:
    closure: float
    look: float
    breath: float
    tilt: float
    hair: float


def pose(shot, frame, active, *, breeze=0.):
    """Resolve only requested channels. Neutral is distinct from a missing rig.

    Blink keys describe a lifetime, not a loop. Look, breath and tilt may
    sustain their last pose. Wind influences loose hair, never the hand.
    """
    if not isfinite(breeze) or abs(breeze) > 1:
        raise ValueError("invalid breeze")

    def channel(name, low=0.):
        if name not in active:
            return 0.
        if name not in shot.tracks:
            raise ValueError(f"unbound performance: {name}")
        value = shot.value(name, frame)
        if not low <= value <= 1:
            raise ValueError(f"invalid {name} value")
        return value

    return Pose(channel("blink"), channel("look"), channel("breath", -1.),
                channel("tilt"), breeze if "hair" in active else 0.)
