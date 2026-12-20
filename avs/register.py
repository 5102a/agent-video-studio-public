"""Import an edited take and its referenced files into an independent workspace."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .cache import _writer
from .director import _read, _text
from .media import _run, _select_frames, _sources, verify
from .project import _fields, _id, _number, plan


def _stills(movie, timeline):
    """Decode dense edits once. Seek separately for sparse or irregular timestamps."""
    fps = timeline["fps"]
    frames = [(s["start"] + s["end"] - 1) // 2 for s in timeline["shots"]]
    paths = [movie.parent / f"still-{i}.jpg" for i in range(len(frames))]
    if len(frames) >= 4 and timeline["frames"] <= min(len(frames) * fps * 2, 4096):
        # image2 expands percent signs in the entire output path.
        with tempfile.TemporaryDirectory(dir=movie.parent) as tmp:
            pattern = Path(tmp.replace("%", "%%")) / "still-%d.jpg"
            select = _select_frames(frames)
            try:
                _run("ffmpeg", "-nostdin", "-n", "-xerror", "-threads", "1", "-i", movie,
                     "-vf", f"select='({select})*lt(abs(t*{fps}-n),0.0001)',scale=360:-2",
                     "-fps_mode", "passthrough", "-q:v", "3", "-start_number", "0", pattern)
            except (ValueError, subprocess.TimeoutExpired):
                pass  # Discard partial results before using the original seek path.
            else:
                batch = [Path(tmp) / path.name for path in paths]
                if all(path.is_file() and path.stat().st_size for path in batch):
                    for source, dest in zip(batch, paths, strict=True):
                        source.rename(dest)
                    return paths
    for frame, path in zip(frames, paths, strict=True):
        _run("ffmpeg", "-nostdin", "-n", "-ss", str(frame / fps),
             "-i", movie, "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "3", path)
        if not path.is_file():
            raise ValueError("Could not extract shot thumbnail")
    return paths


def register(workspace, project, *, key, title, category, preview=None, tracks=None,
             poster_frame=None):
    """Copy a trusted project without exposing its parent folder to the service."""
    _id(key)
    _text(title, key)
    _text(category, key)
    root, project = Path(workspace).resolve(), Path(project).resolve(strict=True)
    root.mkdir(parents=True, exist_ok=True)
    index = root / "studio.json"
    target = root / f"project-{key}"
    with _writer(root / ".register.lock"), tempfile.TemporaryDirectory(dir=root) as tmp:
        if os.path.lexists(target) or index.is_symlink():
            raise ValueError("Choose a new project ID and a regular manifest")
        doc = _read(index) if index.exists() else {"version": 1, "projects": []}
        _fields(doc, {"version", "projects"}, set(), "workspace")
        entries = doc["projects"]
        if (doc["version"] != 1 or not isinstance(entries, list) or len(entries) >= 64
                or any(entry["id"] == key for entry in entries)):
            raise ValueError("Invalid workspace, project limit reached or ID already registered")
        stage = Path(tmp) / "project"
        stage.mkdir()
        edit = stage / "project.json"
        shutil.copyfile(project, edit)
        timeline = plan(edit)
        if poster_frame is not None:
            if not preview:
                raise ValueError("A poster frame requires a preview")
            _number(poster_frame, 0, timeline["frames"] - 1, "poster frame")
        copied = set()
        for asset, source in _sources(project, timeline).items():
            path = timeline["assets"][asset]["path"]
            if path in copied:
                continue
            dest = stage / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            copied.add(path)
        entry = {"id": key, "title": title, "category": category,
                 "project": f"{target.name}/project.json"}
        if preview:
            art = stage / "_studio"
            art.mkdir()
            movie = art / "preview.mp4"
            shutil.copyfile(preview, movie)
            verify(edit, movie)
            entry["preview"] = f"{target.name}/_studio/preview.mp4"
            entry["stills"] = {}
            for shot, path in zip(timeline["shots"], _stills(movie, timeline), strict=True):
                entry["stills"][shot["id"]] = f"{target.name}/_studio/{path.name}"
            cover = timeline["frames"] * 54 // 100 if poster_frame is None else poster_frame
            _run("ffmpeg", "-nostdin", "-n", "-ss", str(cover / timeline["fps"]),
                 "-i", movie, "-frames:v", "1", "-q:v", "2", art / "poster.jpg")
            if not (art / "poster.jpg").is_file():
                raise ValueError("Could not extract preview poster")
            entry["poster"] = f"{target.name}/_studio/poster.jpg"
        if tracks:
            from .edit_export import _channels

            if not preview or tracks.keys() - {"voice", "music", "sfx"}:
                raise ValueError("Tracks require a preview and supported roles")
            entry["tracks"] = {}
            for role, source in tracks.items():
                dest = art / (role + ".wav")
                shutil.copyfile(source, dest)
                _channels(dest, timeline, True)
                entry["tracks"][role] = f"{target.name}/_studio/{role}.wav"
        entries.append(entry)
        update = Path(tmp) / "studio.json"
        update.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        _read(update)  # Enforce the catalog reader's byte limit before publishing either path.
        if os.path.lexists(target):
            raise FileExistsError(target)
        staged = stage.stat()
        stage.rename(target)
        try:
            os.replace(update, index)
        except OSError:
            # A sharing violation can leave the new directory occupying its ID.
            # Roll back only our own unpublished tree while holding the writer lock.
            if (update.is_file() and target.resolve() == target and not stage.exists()
                    and os.path.samestat(staged, target.stat())):
                target.rename(stage)
            raise
    return entry
