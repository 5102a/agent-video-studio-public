"""Compile reasons, roles and explicit omissions against an AVS staging sheet."""
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

from .project import _caption, _fields, _id, _number
from .scene_map import SceneMap
from .staging import Shot


@dataclass(frozen=True)
class Cue:
    name: str
    target: str
    role: str
    why: str
    keep: bool
    requires: tuple
    track: str | None


@dataclass(frozen=True)
class Direction:
    number: int
    shot: Shot
    climate: str
    subjects: dict
    cues: dict

    def active(self, *, add=(), remove=()):
        """One variable at a time for auditions; suppress dependent motions too."""
        add, remove = set(add), set(remove)
        if add & remove or not (add | remove) <= self.cues.keys():
            raise ValueError("unknown or contradictory trial changes")
        enabled = set()
        for name, cue in self.cues.items():
            if (cue.keep or name in add) and name not in remove:
                if set(cue.requires) <= enabled:
                    enabled.add(name)
                elif name in add:
                    raise ValueError(f"{name}: enable its dependencies for this trial")
        return frozenset(enabled)


def _cue(name, obj, shot, subjects, declared):
    _fields(obj, {"target", "role", "why", "keep"}, {"requires", "track"}, "cue")
    target = _id(obj["target"])
    if target not in subjects or type(obj["keep"]) is not bool:
        raise ValueError(f"{name}: unknown subject or non-boolean decision")
    _caption(obj["why"], "action rationale")
    role = obj["role"]
    if role not in ("actor", "world", "camera", "accent"):
        raise ValueError(f"{name}: invalid role")
    if name == "camera" and role != "camera":
        raise ValueError("camera: built-in camera requires the camera role")
    req = obj.get("requires", [])
    if (not isinstance(req, list) or any(_id(label) not in declared for label in req)
            or len(set(req)) != len(req)):
        raise ValueError(f"{name}: dependencies must refer to distinct declared cues")
    track = _id(obj["track"]) if "track" in obj else None
    if track and track not in shot.tracks:
        raise ValueError(f"{name}: missing local curve {track}")
    if name in ("blink", "look", "breath", "tilt"):
        if track != name:
            raise ValueError(f"{name}: performance curve must match its action")
        lower = -1 if name == "breath" else 0
        if any(not lower <= value <= 1 for _, value in shot.tracks[name]):
            raise ValueError(f"{name}: invalid performance curve range")
    return Cue(_id(name), target, role, obj["why"], obj["keep"], tuple(req), track)


class MotionPlan:
    """Use Staging for all timing. A change of shot order invalidates decisions."""

    def __init__(self, staging, book):
        _fields(book, {"version", "plates", "shots"}, set(), "direction")
        _number(book["version"], 1, 1, "version")
        self.staging = staging
        self.scene = SceneMap(book["plates"])
        rows = book["shots"]
        if not isinstance(rows, list) or len(rows) != len(staging.shots):
            raise ValueError("provide one direction per shot")
        self.by_start = {}
        for number, (shot, row) in enumerate(zip(staging.shots, rows), 1):
            _fields(row, {"start", "plate", "climate", "cues"}, set(), "direction entry")
            if (_number(row["start"], 0, staging.frames-1, "start") != shot.start
                    or row["plate"] != shot.plate or shot.plate not in self.scene.plates):
                raise ValueError(f"shot {number}: stale direction or missing inventory")
            subjects = self.scene.plates[shot.plate]
            if not isinstance(row["cues"], dict) or len(row["cues"]) > 256:
                raise ValueError("expected named decisions")
            declared = row["cues"]
            specs = {name: _cue(name, obj, shot, subjects, declared)
                     for name, obj in declared.items()}
            graph = TopologicalSorter({k: v.requires for k, v in specs.items()})
            try:
                cues = {k: specs[k] for k in graph.static_order()}
            except CycleError as exc:
                raise ValueError(f"shot {number}: circular action dependency") from exc
            for cue in cues.values():
                if cue.keep and any(not cues[k].keep for k in cue.requires):
                    raise ValueError(f"{cue.name}: required action disabled")
            unassigned = {k for k, v in subjects.items() if v.state != "fixed"}
            unassigned -= {cue.target for cue in cues.values()}
            if unassigned:
                raise ValueError(f"shot {number}: motion or hold not decided for {sorted(unassigned)}")
            self.by_start[shot.start] = Direction(number, shot, _id(row["climate"]), subjects, cues)

    def decisions(self):
        """A renderer-independent shot list that also explains held poses."""
        return [{"shot": row.number, "start": row.shot.start, "end": row.shot.end,
                 "plate": row.shot.plate, "intent": row.shot.intent,
                 "climate": row.climate,
                 "keep": {c.name: c.why for c in row.cues.values() if c.keep},
                 "omit": {c.name: c.why for c in row.cues.values() if not c.keep}}
                for row in self.by_start.values()]
