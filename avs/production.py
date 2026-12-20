"""Produce versioned local takes and repair only unambiguous picture defects."""
import json
import re
import shutil
import subprocess
import wave
from pathlib import Path

from . import media
from .cache import file_hash, new_project
from .director import _read, _text, direct
from .jobs import build
from .project import _fields, _id, _number
from .quality import _review


def _save(path, value):
    with path.open("x", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.write("\n")


def _snapshot(root, directory, source, name, known):
    path = (root / source).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"component outside catalog: {source}")
    digest = file_hash(path)
    if known.setdefault(source, digest) != digest:
        raise ValueError(f"component changed between takes: {source}")
    copy = directory / name
    shutil.copyfile(path, copy)
    if file_hash(copy) != digest:
        raise ValueError(f"component changed during copy: {source}")
    return copy


def _materialize(board, root, folder, choices, known):
    """Use generated file names only. Never interpolate catalog text into FFmpeg filters."""
    clips = folder / "media"
    clips.mkdir()
    doc = {key: board[key] for key in ("width", "height", "fps")}
    doc.update(version=1, assets={}, shots=[])
    videos = {}
    for shot in board["shots"]:
        key = choices[shot["id"]]
        if key not in videos:
            entry = board["components"][key]
            video_id = f"clip{len(videos)}"
            copy = _snapshot(root, clips, entry["path"], video_id+".mp4", known)
            probe = json.loads(media._run(
                "ffprobe", "-protocol_whitelist", "file", "-f", "mov", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,nb_read_frames", "-count_frames",
                "-of", "json", copy,
            ))
            streams = probe.get("streams", [])
            if (not streams or streams[0].get("nb_read_frames") != str(entry["frames"])
                    or any(streams[0].get(dim) != entry[dim] for dim in ("width", "height"))):
                raise ValueError(f"{key}: actual video differs from catalog")
            videos[key] = video_id
            doc["assets"][video_id] = {"kind": "video", "path": f"media/{copy.name}"}
        if (shot["route"] == "agent" and key == shot["selected"]
                and shot.get("sha256") != known[board["components"][key]["path"]]):
            raise ValueError(f"{key}: missing or stale agent media digest")
        cut = {"id": shot["id"], "frames": shot["frames"], "asset": videos[key]}
        if "caption" in shot:
            cut["caption"] = shot["caption"]
        doc["shots"].append(cut)
    if board.get("audio"):
        _snapshot(root, clips, board["audio"], "music.wav", known)
        doc["assets"]["music"] = {"kind": "audio", "path": "media/music.wav"}
        doc["audio"] = "music"
    project = folder / "project.json"
    _save(project, doc)
    return project


def _replacement(board, findings, history):
    """A multi-shot hold or audio issue needs a decision beyond swapping one clip."""
    shots = {shot["id"]: shot for shot in board["shots"]}
    changes = {}
    for finding in findings:
        if finding["kind"] not in ("black", "freeze", "creative") or len(finding["shots"]) != 1:
            return {}, "ambiguous_or_audio"
        key = finding["shots"][0]
        shot = shots[key]
        if not shot["motion"] and finding["kind"] != "creative":
            return {}, "possible_intentional_hold"
        tried = {row["choices"][key] for row in history}
        remaining = [c for c in shot["candidates"] if c not in tried]
        if not remaining:
            return {}, "no_alternative"
        if len(remaining) > 1:
            first, second = (board["components"][c] for c in remaining[:2])
            if first.get("priority", 0) == second.get("priority", 0):
                return {}, "tied_alternatives"
        changes[key] = remaining[0]
    return changes, "replace"


def _feedback(path, board):
    doc = _read(path)
    _fields(doc, {"fingerprint", "reviews"}, set(), "critique")
    if doc["fingerprint"] != board["fingerprint"] or not isinstance(doc["reviews"], dict):
        raise ValueError("invalid or stale critique")
    ids = {s["id"] for s in board["shots"]}
    for digest, record in doc["reviews"].items():
        _fields(record, {"verdict", "shots", "reason"}, set(), "critique entry")
        if not re.fullmatch("[0-9a-f]{64}", digest) or record["verdict"] not in (
                "pass", "replace", "hold"):
            raise ValueError("invalid critique verdict or digest")
        _text(record["reason"], "critique")
        shots = record["shots"]
        if (not isinstance(shots, list) or any(_id(s) not in ids for s in shots)
                or len(set(shots)) != len(shots)
                or (record["verdict"] == "replace") != bool(shots)):
            raise ValueError("only replacement requests must list known shots")
    return doc["reviews"]


def _take(board, root, folder, choices, known, cache, jobs, *, feedback=None):
    """Commit the review and its verified media together as one complete round."""
    with new_project(folder, cache) as tmp:
        project = _materialize(board, root, tmp, choices, known)
        movie = tmp / "video.mp4"
        built = build(project, movie, cache=cache, jobs=jobs)
        verdict = _review(project, movie, expected=built["final"]["sha256"])
        if built["final"]["sha256"] != file_hash(movie):
            raise ValueError("take changed during review")
        row = {"take": folder.name, "choices": choices, "findings": verdict["findings"],
               "shots": built["shots"], "final": built["final"], "plan": built["plan"],
               "assets": built["assets"], "seconds": built["seconds"],
               "warnings": built["warnings"]}
        if not row["findings"] and feedback is not None:
            row["critique"] = feedback.get(row["final"]["sha256"])
        _save(tmp / "review.json", row)
        return row, verdict


def produce(brief, catalog, output, *, cache, jobs=1, repairs=1, decisions=None, critique=None):
    """Bounded automatic repair. 'ready' means ready for independent creative review."""
    report, _ = _produce(brief, catalog, output, cache=cache, jobs=jobs, repairs=repairs,
                         decisions=decisions, critique=critique)
    return report


def _produce(brief, catalog, output, *, cache, jobs, repairs, decisions, critique):
    """Return the last technical review in memory only, never from a previous run."""
    verdict = None
    _number(repairs, 0, 3, "repairs")
    _number(jobs, 1, 4, "jobs")
    catalog = Path(catalog).resolve(strict=True)
    board = direct(brief, catalog, decisions=decisions)
    choices = {shot["id"]: shot["selected"] for shot in board["shots"]}
    history = []
    report = {"state": "needs_review", "reason": "selection_required",
              "fingerprint": board["fingerprint"], "rounds": history}
    feedback = _feedback(critique, board) if critique is not None else None
    known = {}
    with new_project(output, cache) as stage:
        _save(stage / "storyboard.json", board)
        for index in range(1, repairs+2):
            if board["unresolved"]:
                break
            folder = stage / f"round-{index:02}"
            try:
                row, verdict = _take(board, catalog.parent, folder, choices, known, cache, jobs,
                                     feedback=feedback)
            except (OSError, ValueError, subprocess.SubprocessError, wave.Error, EOFError,
                    KeyError, IndexError, ZeroDivisionError) as exc:
                if not history:
                    raise
                report.update(reason="repair_failed", failure=str(exc), attempted=choices)
                break
            history.append(row)
            findings = row["findings"]
            if not findings and feedback is not None:
                record = row["critique"]
                if record is None or record["verdict"] == "hold":
                    report["reason"] = "creative_review_required"
                    break
                findings = [{"kind": "creative", "shots": [k]} for k in record["shots"]]
            if not findings:
                if any(s["motion"] and s["frames"] < 2*board["fps"] for s in board["shots"]):
                    report["reason"] = "motion_window_too_short"
                    break
                reason = "checks_and_review_passed" if feedback is not None else "technical_checks_passed"
                report.update(state="ready", reason=reason, take=folder.name)
                break
            if index > repairs:
                report["reason"] = "repair_limit"
                break
            changes, reason = _replacement(board, findings, history)
            if not changes:
                report["reason"] = reason
                break
            choices = {**choices, **changes}
        _save(stage / "report.json", report)
    return report, verdict
