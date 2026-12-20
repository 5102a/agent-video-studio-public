"""Frame-accurate visual staging, independent of subtitle and vocal cues.

The visual sheet feeds a source renderer. It never executes scene data or
changes an AVS project's media timing.
"""
from bisect import bisect_right
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

from .project import _caption, _fields, _id, _number


@dataclass(frozen=True)
class Shot:
    start: int
    end: int
    plate: str
    intent: str
    transition: str
    overlap: int
    tracks: dict

    def value(self, name, frame, default=0.0):
        """Sample a track in global frames. Hold its ends during a transition."""
        keys = self.tracks.get(name)
        if not keys:
            return default
        t = frame - self.start
        if t <= keys[0][0]:
            return keys[0][1]
        for (left, a), (right, b) in pairwise(keys):
            if t <= right:
                u = (t - left) / (right - left)
                return a + (b - a) * u * u * (3 - 2 * u)
        return keys[-1][1]


def _curve(points, length):
    if not isinstance(points, list) or not points:
        raise ValueError("expected a list of [local frame, value] pairs")
    parsed = []
    for pair in points:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("expected a pair")
        t, x = pair
        _number(t, parsed[-1][0] + 1 if parsed else 0, length - 1, "keyframe")
        if type(x) not in (int, float) or not -1e9 <= x <= 1e9:
            raise ValueError("invalid key value")
        parsed.append((t, x))
    return tuple(parsed)


class Staging:
    """Compile absolute cut frames and local performance keys for random access."""

    def __init__(self, sheet):
        _fields(sheet, {"fps", "frames", "shots"}, set(), "staging")
        self.fps = _number(sheet["fps"], 1, 120, "fps")
        self.frames = _number(sheet["frames"], 1, self.fps * 1800, "frames")
        rows = sheet["shots"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= self.frames:
            raise ValueError("expected one or more shots")
        starts = []
        for row in rows:
            _fields(row, {"start", "plate", "intent"}, {"tracks", "join"}, "shot")
            starts.append(_number(row["start"], starts[-1]+1 if starts else 0,
                                  self.frames-1 if starts else 0, "start"))
        self.starts = tuple(starts)
        shots = []
        for i, (row, end) in enumerate(zip(rows, starts[1:] + [self.frames])):
            length = end - starts[i]
            _caption(row["intent"], "intent")
            join = row.get("join", {})
            if "join" in row:
                _fields(join, {"kind", "frames"}, set(), "join")
                if not i or join["kind"] not in ("dissolve", "ink", "mist"):
                    raise ValueError("invalid incoming transition")
                _number(join["frames"], 2, length, "transition length")
            tracks = row.get("tracks", {})
            if not isinstance(tracks, dict) or not all(isinstance(k, str) for k in tracks):
                raise ValueError("tracks must map string names to curves")
            shots.append(Shot(starts[i], end, _id(row["plate"]), row["intent"],
                              join.get("kind", "cut"), join.get("frames", 0),
                              {_id(k): _curve(v, length) for k, v in tracks.items()}))
        self.shots = tuple(shots)

    def at(self, frame):
        """Return incoming shot, optional outgoing shot and incoming phase.

        During a transition the previous renderer gets extra tail frames.
        The transition occupies the incoming shot, never extra timeline time.
        """
        _number(frame, 0, self.frames - 1, "frame")
        index = bisect_right(self.starts, frame) - 1
        shot = self.shots[index]
        elapsed = frame - shot.start
        if elapsed >= shot.overlap:
            return shot, None, 1.
        return shot, self.shots[index - 1], (elapsed + .5) / shot.overlap

    def rhythm(self, vocal_seconds, window=.25):
        """Count vocal onsets close to a cut. Not an aesthetic score."""
        times = list(vocal_seconds)
        if (type(window) not in (int, float) or not 0 <= window <= self.frames / self.fps
                or any(type(t) not in (int, float) or not 0 <= t < self.frames / self.fps
                       for t in times)):
            raise ValueError("invalid time or window")
        lengths = [s.end - s.start for s in self.shots]

        def matched(mid):
            edges = [(s.start + mid * s.overlap) / self.fps for s in self.shots[1:]]
            result = []
            for t in times:
                j = bisect_right(edges, t)
                if any(abs(u-t) <= window + 1e-9 for u in edges[max(0,j-1):j+1]):
                    result.append(t)
            return result

        return {"shots": len(lengths), "mean_s": self.frames / len(lengths) / self.fps,
                    "median_s": median(lengths) / self.fps, "at_most_2s": sum(
                        n <= 2*self.fps for n in lengths),
                    "joins": sum(bool(s.overlap) for s in self.shots), "window_s": window,
                    "vocals": len(times), "near_cut": matched(0), "near_midpoint": matched(.5)}
