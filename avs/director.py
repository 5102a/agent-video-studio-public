"""Plan shots from a local brief and a catalog of declared media properties."""

import hashlib
import json
import re
from pathlib import Path

from .project import _asset_path, _caption, _fields, _id, _number, _object


def _read(path):
    with Path(path).open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError(f"{path} exceeds 1 MiB")
    try:
        return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_object)
    except RecursionError as exc:
        raise ValueError(f"{path}: excessive JSON nesting") from exc


def _text(value, where):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{where}: expected nonempty printable text")
    return value


def _tags(tags, key):
    if not isinstance(tags, list) or not tags or len({_id(t) for t in tags}) != len(tags):
        raise ValueError(f"{key}: expected nonempty, unique tag IDs")


def _format(item):
    _number(item["fps"], 1, 120, "fps")
    for dim in ("width", "height"):
        if _number(item[dim], 2, 4096, dim) % 2:
            raise ValueError(f"{dim} must be even for yuv420p")


def _brief(doc):
    _fields(doc, {"version", "title", "width", "height", "fps", "frames", "beats"},
            set(), "brief")
    _number(doc["version"], 1, 1, "version")
    _text(doc["title"], "title")
    _format(doc)
    beats = doc["beats"]
    if not isinstance(beats, list) or not 1 <= len(beats) <= 128:
        raise ValueError("expected 1..128 beats")
    _number(doc["frames"], len(beats), doc["fps"] * 60 * 30, "frames")
    seen = set()
    for index, beat in enumerate(beats):
        _fields(beat, {"id", "intent", "tags"}, {"weight", "motion", "caption"},
                f"beat {index}")
        key = _id(beat["id"])
        if key in seen:
            raise ValueError(f"duplicate beat: {key}")
        seen.add(key)
        _text(beat["intent"], key)
        _tags(beat["tags"], key)
        _number(beat.get("weight", 1), 1, 2**31 - 1, f"{key} weight")
        if type(beat.get("motion", False)) is not bool:
            raise ValueError(f"{key}: motion must be boolean")
        if "caption" in beat:
            _caption(beat["caption"], key)


def _catalog(doc):
    _fields(doc, {"version", "components"}, {"audio"}, "catalog")
    _number(doc["version"], 1, 1, "version")
    if "audio" in doc:
        _asset_path(doc["audio"], "audio")
    if not isinstance(doc["components"], dict) or not doc["components"]:
        raise ValueError("components must be an object")
    for key, item in doc["components"].items():
        _fields(item, {"path", "tags", "frames", "fps", "width", "height", "description"},
                {"priority"}, _id(key))
        _asset_path(item["path"], "video")
        _text(item["description"], key)
        _tags(item["tags"], key)
        _format(item)
        _number(item["frames"], 1, 2**31 - 1, f"{key} frames")
        _number(item.get("priority", 0), 0, 2**31 - 1, f"{key} priority")


def _allocate(frames, weights):
    """Clamp sub-frame quotas first, then use largest remainders in brief order."""
    result = [1] * len(weights)
    remaining = sorted(range(len(weights)), key=weights.__getitem__, reverse=True)
    total = sum(weights)
    while frames * weights[remaining[-1]] < total:
        total -= weights[remaining.pop()]
        frames -= 1
    remainders = {}
    for i in remaining:
        result[i], remainders[i] = divmod(frames * weights[i], total)
    extra = frames - sum(result[i] for i in remaining)
    for i in sorted(remaining, key=lambda i: (-remainders[i], i))[:extra]:
        result[i] += 1
    return result


def _choices(path, fingerprint, beats):
    if path is None:
        return {}
    doc = _read(path)
    _fields(doc, {"fingerprint", "choices"}, set(), "decisions")
    if doc["fingerprint"] != fingerprint:
        raise ValueError("stale decisions fingerprint")
    choices = doc["choices"]
    if not isinstance(choices, dict) or choices.keys() - {b["id"] for b in beats}:
        raise ValueError("expected choices keyed by known beat IDs")
    for key, choice in choices.items():
        _fields(choice, {"component", "reason"}, {"sha256"}, key)
        if "sha256" in choice and (not isinstance(choice["sha256"], str)
                                  or not re.fullmatch("[0-9a-f]{64}", choice["sha256"])):
            raise ValueError("invalid media digest")
        _id(choice["component"])
        _text(choice["reason"], key)
    return choices


def direct(brief: Path, catalog: Path, *, decisions: Path | None = None) -> dict:
    """Return a frame timeline and any ties needing review, without opening media."""
    doc = _read(brief)
    _brief(doc)
    library = _read(catalog)
    _catalog(library)
    encoded = json.dumps([doc, library], ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    fingerprint = hashlib.sha256(encoded).hexdigest()
    beats = doc["beats"]
    choices = _choices(decisions, fingerprint, beats)
    lengths = _allocate(doc["frames"], [b.get("weight", 1) for b in beats])
    components = library["components"]
    priorities = {k: item.get("priority", 0) for k, item in components.items()}
    ordered = sorted(components, key=lambda k: (-priorities[k], k))
    tags = {k: set(item["tags"]) for k, item in components.items()}
    shots = []
    unresolved = []
    start = 0
    for beat, frames in zip(beats, lengths):
        key = beat["id"]
        required = set(beat["tags"])
        candidates = []
        for name in ordered:
            item = components[name]
            if (item["fps"] == doc["fps"] and item["frames"] >= frames
                    and item["width"] * doc["height"] == doc["width"] * item["height"]
                    and required <= tags[name]):
                candidates.append(name)
        if not candidates:
            raise ValueError(f"{key}: no matching component for {frames} frames")
        if key in choices:
            selected = choices[key]["component"]
            if selected not in candidates:
                raise ValueError(f"{key}: {selected} is not an eligible candidate")
            route, reason = "agent", choices[key]["reason"]
        elif len(candidates) > 1 and priorities[candidates[0]] == priorities[candidates[1]]:
            selected = None
            route, reason = "review", "Multiple components share the highest priority"
            unresolved.append(key)
        else:
            selected = candidates[0]
            route, reason = "rule", "Unique highest priority among eligible components"
        shot = {"id": key, "intent": beat["intent"], "start": start, "end": start + frames,
                "frames": frames, "motion": beat.get("motion", False), "candidates": candidates,
                "selected": selected, "route": route, "reason": reason}
        if "sha256" in choices.get(key, {}):
            shot["sha256"] = choices[key]["sha256"]
        if "caption" in beat:
            shot["caption"] = beat["caption"]
        shots.append(shot)
        start += frames
    return {"title": doc["title"], "width": doc["width"], "height": doc["height"],
            "fps": doc["fps"], "frames": doc["frames"], "audio": library.get("audio"),
            "fingerprint": fingerprint, "components": components, "shots": shots,
            "unresolved": unresolved}
