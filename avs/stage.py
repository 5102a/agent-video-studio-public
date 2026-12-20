"""Select a completed, registered preview for a stable local editor link."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

from .director import _read, _text
from .media import verify
from .project import _fields, _id


def _marker(state, project):
    # IDs are case-sensitive even on Windows. The dot separates this namespace
    # from all legacy stage-<id>.json files, including IDs shaped like hashes.
    digest = hashlib.sha256(_id(project).encode("ascii")).hexdigest()
    return state / f"stage.{digest}.json"


def current(state, project):
    marker = _marker(state, project)
    if not os.path.lexists(marker):
        marker = state / f"stage-{project}.json"
        if not os.path.lexists(marker) or marker.name not in os.listdir(state):
            return project, "当前工程"
    if marker.resolve(strict=True) != marker:
        raise ValueError("Redirected stage")
    doc = _read(marker)
    _fields(doc, {"take", "label"}, set(), "stage")
    return _id(doc["take"]), _text(doc["label"], "label")


def select(workspace, project, take, label):
    """Only registered IDs, never arbitrary HTML or remote sources."""
    root = Path(workspace).resolve(strict=True)
    state = root / ".avs-studio"
    if state.resolve() != state:
        raise ValueError("Redirected state")
    rows = {row["id"]: row for row in _read(root / "studio.json")["projects"]}
    if _id(project) not in rows or _id(take) not in rows:
        raise ValueError("Unknown project")
    row = rows[take]
    if "preview" not in row:
        raise ValueError("A registered preview is required")
    paths = [root / row[name] for name in ("project", "preview")]
    if any(p.resolve(strict=True) != p or not p.is_relative_to(root) for p in paths):
        raise ValueError("Invalid local stage")
    verify(*paths)
    payload = {"take": take, "label": _text(label, "stage")}
    state.mkdir(exist_ok=True)
    marker = _marker(state, project)
    with tempfile.TemporaryDirectory(dir=state) as folder:
        staged = Path(folder) / "update.json"
        staged.write_text(json.dumps(payload), "utf-8")
        _read(staged)  # Keep the previous choice if the new marker exceeds the reader limit.
        os.replace(staged, marker)
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("project")
    parser.add_argument("take")
    parser.add_argument("label")
    args = parser.parse_args()
    print(json.dumps(select(args.workspace, args.project, args.take, args.label)))
