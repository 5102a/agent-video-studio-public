"""Compile an AVS v1 project into a deterministic, frame-indexed edit list."""

import json
import re
from pathlib import Path

MAX_PROJECT_BYTES = 1048576
MAX_SHOTS = 128
MAX_DURATION_MINUTES = 30
LONGFORM_MAX_SHOTS = 256
LONGFORM_MAX_DURATION_MINUTES = 60

try:
    from ntpath import isreserved as _reserved
except ImportError:  # Python 3.11 and 3.12
    from pathlib import PureWindowsPath

    def _reserved(part):
        return PureWindowsPath(part).is_reserved()


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key: {key}")
        obj[key] = value
    return obj


def _fields(obj, required, optional, where):
    if not isinstance(obj, dict) or not required <= obj.keys() <= required | optional:
        raise ValueError(f"{where}: invalid fields (required {sorted(required)}, "
                         f"optional {sorted(optional)})")


def _number(value, minimum, maximum, where):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{where}: expected an integer in {minimum}..{maximum}")
    return value


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError(f"invalid ID: {value!r}")
    return value


def _relative_path(path):
    """Keep project paths portable, including when validated on a POSIX host."""
    if not isinstance(path, str) or any(c in path for c in "\\:\0"):
        return False
    return all(p not in ("", ".", "..") and not p.endswith((" ", ".")) and not _reserved(p)
               for p in path.split("/"))


def _asset_path(path, kind):
    if not _relative_path(path):
        raise ValueError(f"invalid asset path: {path}")
    suffix = {"video": ".mp4", "audio": ".wav"}
    if kind not in ("audio", "video") or Path(path).suffix.lower() != suffix[kind]:
        raise ValueError("use video (.mp4) or audio (.wav)")


def _caption(caption, key):
    if (not isinstance(caption, str) or not 1 <= len(caption) <= 256
            or not caption.isprintable() or caption != caption.strip()
            or any(c in caption for c in "<>{}\\") or "-->" in caption):
        raise ValueError(f"{key}: use a single plain-text caption")


def _longform(value):
    if type(value) is not bool:
        raise ValueError("longform must be a boolean")
    return value


def plan(project: Path, *, longform=False) -> dict:
    """Check structure without opening media, executing scripts or invoking FFmpeg."""
    longform = _longform(longform)
    with Path(project).open("rb") as stream:
        data = stream.read(MAX_PROJECT_BYTES + 1)
    if len(data) > MAX_PROJECT_BYTES:
        raise ValueError("project exceeds 1 MiB")
    doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_object)
    _fields(doc, {"version", "width", "height", "fps", "shots"},
            {"markers", "assets", "audio"}, "project")
    _number(doc["version"], 1, 1, "version")
    fps = _number(doc["fps"], 1, 120, "fps")
    for dim in ("width", "height"):
        if _number(doc[dim], 2, 4096, dim) % 2:
            raise ValueError(f"{dim} must be even for yuv420p")
    limit = fps * 60 * (
        LONGFORM_MAX_DURATION_MINUTES if longform else MAX_DURATION_MINUTES)
    max_shots = LONGFORM_MAX_SHOTS if longform else MAX_SHOTS
    markers = doc.get("markers", {})
    assets = doc.get("assets", {})
    if not all(isinstance(group, dict) for group in (markers, assets)):
        raise ValueError("markers and assets must be objects")
    for key, frame in markers.items():
        _number(frame, 0, limit, _id(key))
    for key, item in assets.items():
        _fields(item, {"kind", "path"}, set(), _id(key))
        _asset_path(item["path"], item["kind"])

    def require(key, kind):
        if assets.get(_id(key), {}).get("kind") != kind:
            raise ValueError(f"unknown {kind} asset: {key}")

    if "audio" in doc:
        require(doc["audio"], "audio")
    if not isinstance(doc["shots"], list) or not 1 <= len(doc["shots"]) <= max_shots:
        raise ValueError(f"expected 1..{max_shots} shots")
    seen = set()
    start = 0
    for index, shot in enumerate(doc["shots"]):
        _fields(shot, {"id"}, {"frames", "until", "color", "asset", "in_frame", "caption"},
                f"shot {index}")
        key = _id(shot["id"])
        if key in seen:
            raise ValueError(f"duplicate shot: {key}")
        seen.add(key)
        if ("frames" in shot) == ("until" in shot):
            raise ValueError(f"{key}: choose frames or until")
        if "until" in shot:
            marker = _id(shot["until"])
            if marker not in markers:
                raise ValueError(f"{key}: unknown marker {marker}")
            end = markers[marker]
        else:
            end = start + _number(shot["frames"], 1, limit, key)
        _number(end, start + 1, limit, key)
        if ("asset" in shot) == ("color" in shot):
            raise ValueError(f"{key}: choose color or asset")
        if "asset" in shot:
            require(shot["asset"], "video")
            _number(shot.get("in_frame", 0), 0, 2**31 - 1, key)
        else:
            color = shot["color"]
            if "in_frame" in shot or not isinstance(color, str) or not re.fullmatch(
                    "#[0-9a-fA-F]{6}", color):
                raise ValueError(f"{key}: expected #RRGGBB without in_frame")
        if "caption" in shot:
            _caption(shot["caption"], key)
        shot.update(start=start, end=end)
        start = end
    return {**doc, "frames": start}
