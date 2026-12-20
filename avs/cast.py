"""Resolve a data-only 3D cast against the AVS frame timeline."""

import json
import math
from pathlib import Path

from .project import _fields, _id, _number, _object, plan


def _scalar_type(value, where):
    if type(value) in (str, bool):
        return type(value)
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return "number"
    raise ValueError(f"{where}: expected a string, boolean or finite number")


def _expect(value, kind, where):
    if not isinstance(value, kind):
        # Report malformed JSON values consistently with the project parser.
        expected = "array" if kind is list else "object"
        raise ValueError(f"{where}: expected JSON {expected}")  # noqa: TRY004


def _validate_assets(assets):
    _expect(assets, dict, "assets")
    for name, asset in assets.items():
        _fields(asset, {"kind", "version", "params"}, set(), _id(name))
        if asset["kind"] not in ("character", "set", "prop"):
            raise ValueError(f"{name}: expected character, set or prop")
        if type(asset["version"]) is not int or asset["version"] < 1:
            raise ValueError(f"{name}: expected a positive integer version")
        _expect(asset["params"], dict, f"{name}.params")
        for key, value in asset["params"].items():
            _scalar_type(value, f"{name}.{_id(key)}")


def _shot_assets(shot_id, shot, assets):
    uses = shot["uses"]
    _expect(uses, list, f"{shot_id}.uses")
    selected = {}
    for name in uses:
        if _id(name) not in assets or name in selected:
            raise ValueError(f"{shot_id}: unknown or repeated asset {name}")
        asset = assets[name]
        selected[name] = {**asset, "params": asset["params"].copy()}
    if sum(asset["kind"] == "set" for asset in selected.values()) != 1:
        raise ValueError(f"{shot_id}: use exactly one set")

    overrides = shot.get("overrides", {})
    _expect(overrides, dict, f"{shot_id}.overrides")
    for name, changes in overrides.items():
        if name not in selected or not isinstance(changes, dict):
            raise ValueError(f"{shot_id}: invalid override for {name}")
        params = selected[name]["params"]
        for key, value in changes.items():
            where = f"{shot_id}.{name}.{key}"
            if key not in params:
                raise ValueError(f"{where}: undeclared parameter")
            if _scalar_type(value, where) != _scalar_type(params[key], where):
                raise ValueError(f"{where}: override changes parameter type")
            params[key] = value
    return selected


def resolve_cast(path: Path, project: Path) -> dict[str, dict]:
    """Return independent shot descriptions in project order, without loading media."""
    timeline = plan(project)
    with Path(path).open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("cast exceeds 1 MiB")
    doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_object)
    _fields(doc, {"version", "assets", "shots"}, set(), "cast")
    _number(doc["version"], 1, 1, "cast version")
    _validate_assets(doc["assets"])
    shots = doc["shots"]
    if not isinstance(shots, dict) or shots.keys() != {s["id"] for s in timeline["shots"]}:
        raise ValueError("cast shot IDs must match project shot IDs")

    result = {}
    for edit in timeline["shots"]:
        key = edit["id"]
        shot = shots[key]
        _fields(shot, {"uses", "camera", "action"}, {"overrides"}, key)
        result[key] = {
            "id": key, "start": edit["start"], "end": edit["end"],
            "fps": timeline["fps"], "width": timeline["width"], "height": timeline["height"],
            "camera": _id(shot["camera"]), "action": _id(shot["action"]),
            "assets": _shot_assets(key, shot, doc["assets"]),
        }
    return result
