"""Composition of a plate or independent rendered frames with local motion.

Layer functions come from trusted Python. Data can select registered actions
only. Source layers draw on fresh plate copies, screen layers draw after the
camera. No previous render affects the current frame.
"""
from collections.abc import Callable
from dataclasses import dataclass

import cv2 as cv
import numpy as np

from ..environment import Conditions
from ..motion_plan import Direction
from .atmosphere import transition


@dataclass(frozen=True)
class Camera:
    scale: float
    x: float
    y: float

    def matrix(self):
        return np.float32([[self.scale, 0., self.x], [0., self.scale, self.y]])

    def point(self, x, y):
        return round(self.x + self.scale*x), round(self.y + self.scale*y)


def camera(shot, frame, source_size, output_size):
    """Fill frame without letterboxing. This same transform registers QA crops."""
    width, height = source_size
    w, h = output_size
    zoom = shot.value("zoom", frame, 1.)
    cx, cy = (shot.value(axis, frame, .5) for axis in ("cx", "cy"))
    if not 1 <= zoom or not 0 <= cx <= 1 or not 0 <= cy <= 1:
        raise ValueError("invalid camera")
    scale = max(w / width, h / height) * zoom
    x = min(0., max(w - width*scale, w/2 - cx*width*scale))
    y = min(0., max(h - height*scale, h/2 - cy*height*scale))
    return Camera(scale, x, y)


@dataclass(frozen=True)
class Frame:
    direction: Direction
    active: frozenset
    n: int
    fps: int
    weather: Conditions
    current: float

    @property
    def local(self):
        return (self.n - self.direction.shot.start) / self.fps

    @property
    def plate(self):
        return self.direction.shot.plate


@dataclass(frozen=True)
class Layer:
    """Actions sharing a drawing pass, in explicit occlusion order."""
    actions: tuple[str, ...]
    draw: Callable


class Compositor:
    def __init__(self, plan, weather, size, source, *, local=(), screen=(), finish=None):
        self.plan, self.weather = plan, weather
        self.size = tuple(size)
        if len(self.size) != 2 or any(type(x) is not int or not 1 <= x <= 4096 for x in size):
            raise ValueError("invalid render size")
        self.source, self.finish = source, finish
        self.local, self.screen = tuple(local), tuple(screen)
        names = ["camera"]
        for layer in self.local + self.screen:
            names.extend(layer.actions)
        if len(names) != len(set(names)):
            raise ValueError("duplicate action binding")
        for row in plan.by_start.values():
            field = weather.get(row.climate)
            if field is None or field.fps != plan.staging.fps:
                raise ValueError(f"shot {row.number}: invalid climate or rate")
            field.at(plan.staging.frames-1)
            missing = set(row.cues) - set(names)
            if missing:
                raise ValueError(f"shot {row.number}: unbound actions {sorted(missing)}")

    def _compose(self, shot, n, trial):
        row = self.plan.by_start[shot.start]
        active = row.active(**trial.get(row.number, {}))
        field = self.weather[row.climate]
        f = Frame(row, active, n, self.plan.staging.fps, field.at(n),
                  field.travel(shot.start, n))
        plate = self.source(f)
        if (not isinstance(plate, np.ndarray) or plate.ndim != 3 or plate.dtype != np.uint8
                or plate.shape[2] != 3 or min(plate.shape) == 0):
            raise ValueError(f"shot {row.number}: source must return uint8 BGR")
        plate = plate.copy()
        t = n if "camera" in active else shot.start
        lens = camera(shot, t, plate.shape[1::-1], self.size)
        for layer in self.local:
            if active.intersection(layer.actions):
                layer.draw(plate, f, lens)
        if lens.scale == 1. and plate.shape[1::-1] == self.size:
            image = plate
        else:
            image = cv.warpAffine(plate, lens.matrix(), self.size,
                                  flags=cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)
        for layer in self.screen:
            if active.intersection(layer.actions):
                layer.draw(image, f, lens)
        if self.finish:
            self.finish(image, f, lens)
        return image

    def render(self, n, trial=None):
        """Trial example: {3: {"remove": ["camera"]}}. Never edit the source plan."""
        stage = self.plan.staging
        trial = {} if trial is None else trial
        for index, change in trial.items():
            if type(index) is not int or not 1 <= index <= len(stage.shots):
                raise ValueError("unknown trial shot")
            self.plan.by_start[stage.starts[index-1]].active(**change)
        current, previous, phase = stage.at(n)
        new = self._compose(current, n, trial)
        if previous is None:
            return new
        old = self._compose(previous, n, trial)
        return transition(old, new, current.transition, phase)
