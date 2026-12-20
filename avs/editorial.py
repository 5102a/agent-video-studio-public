"""Run M5 repairs with local, digest-bound independent review."""

import argparse
import copy
import json
import subprocess
import tempfile
import wave
from pathlib import Path

from .cache import file_hash
from .director import direct
from .inspect_take import _inspect
from .production import _feedback, _produce, _replacement, _save, _take
from .project import _number, plan


def _request(folder, board, row, loop, lufs, verdict):
    evidence = folder / "evidence"
    project, movie = folder / "project.json", folder / "video.mp4"
    report = _inspect(project, movie, evidence, loop=loop, lufs=lufs,
                      reviewed=(row["final"]["sha256"], verdict))
    if report["sha256"] != row["final"]["sha256"] or report["review"]["plan"] != row["plan"]:
        raise ValueError("inspection differs from build")
    shots = []
    for shot in board["shots"]:
        item = {k: shot[k] for k in ("id", "intent", "start", "end", "motion")}
        component = row["choices"][item["id"]]
        item.update(component=component, description=board["components"][component]["description"])
        shots.append(item)
    request = {"fingerprint": board["fingerprint"], "sha256": report["sha256"],
               "title": board["title"], "fps": board["fps"], "shots": shots,
               "movie": str(movie), "sheet": str(evidence / "feed.jpg"),
               "report": str(evidence / "report.json"), "unchecked": report["unchecked"],
               "findings": report["review"]["findings"], "loop": report["loop"],
               "audio": report["audio"], "text_flags": [r for r in report["text"] if r["flags"]],
               "motion": [{"shot": r["shot"], "low_motion": r["low_motion"],
                           "flash_count": len(r["flashes"])} for r in report["motion"]]}
    _save(evidence / "request.json", request)
    return request


def _opinion(request, board, reviewer, feedback):
    digest = request["sha256"]
    if reviewer is None:
        return feedback.get(digest)
    answer = reviewer(copy.deepcopy(request))
    if answer is None:
        return None
    # Reuse the full M5 schema, size limit and shot eligibility checks.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "opinion.json"
        _save(path, answer)
        records = _feedback(path, board)
    if set(records) != {digest}:
        raise ValueError("expected exactly the reviewed version")
    return records[digest]


def _initial_hashes(board, row, project):
    # The first take was materialized by produce. Keep its media pins for _take.
    known = {}
    for shot in plan(project)["shots"]:
        key = row["choices"][shot["id"]]
        known[board["components"][key]["path"]] = row["assets"][shot["asset"]]
    if board.get("audio"):
        known[board["audio"]] = row["assets"]["music"]
    return known


def editorial(brief, catalog, output, *, cache, jobs=1, repairs=1, decisions=None,
              critique=None, reviewer=None, loop=False, lufs=None):
    """Inspect each distinct take once. Only an explicit bound pass can mark it ready."""
    _number(repairs, 0, 3, "repairs")
    if reviewer is not None and critique is not None:
        raise ValueError("choose either reviewer or critique")
    catalog = Path(catalog).resolve(strict=True)
    output = Path(output).absolute()
    board = direct(brief, catalog, decisions=decisions)
    fingerprint = board["fingerprint"]
    # Keep the unreviewed M5 receipt pending, including for technically clean movies.
    with tempfile.TemporaryDirectory() as tmp:
        empty = Path(tmp) / "empty.json"
        _save(empty, {"fingerprint": fingerprint, "reviews": {}})
        seed, verdict = _produce(brief, catalog, output, cache=cache, jobs=jobs,
                                 decisions=decisions, repairs=0, critique=empty)
    history = seed["rounds"]
    result = {"state": "needs_review", "verdict": "hold", "reason": seed["reason"],
              "fingerprint": fingerprint, "rounds": history}
    seen = set()
    known = {}
    feedback = {}
    while history:
        row = history[-1]
        folder = output / row["take"]
        digest = row["final"]["sha256"]
        if digest in seen:
            result["reason"] = "repeated_take"
            break
        seen.add(digest)
        try:
            if len(history) == 1:
                if json.loads((output / "storyboard.json").read_bytes()) != board:
                    raise ValueError("selection changed")
                known = _initial_hashes(board, row, folder / "project.json")
            request = _request(folder, board, row, loop, lufs, verdict)
            row["request"] = f"{folder.name}/evidence/request.json"
        except (ValueError, OSError, KeyError, IndexError, subprocess.SubprocessError,
                RecursionError, ZeroDivisionError) as exc:
            result.update(reason="inspection_failed", error=type(exc).__name__)
            break

        findings = row["findings"]
        if not findings:
            try:
                if critique is not None and not feedback:
                    feedback = _feedback(critique, board)
                record = _opinion(request, board, reviewer, feedback)
                if file_hash(folder / "video.mp4") != digest:
                    raise ValueError("movie changed during review")
            except Exception as exc:  # noqa: BLE001 - isolate failures in injected review code
                # Callback failures must preserve the verified take and never imply approval.
                result.update(reason="review_failed", error=type(exc).__name__)
                break
            row["critique"] = record
            if record is None or record["verdict"] == "hold":
                result["reason"] = "creative_review_required"
                break
            if record["verdict"] == "pass":
                if any(s["motion"] and s["frames"] < 2 * board["fps"] for s in board["shots"]):
                    result["reason"] = "motion_window_too_short"
                else:
                    result.update(state="ready", verdict="pass", reason="checks_and_review_passed",
                                  take=folder.name, sha256=digest)
                break
            findings = [{"kind": "creative", "shots": [key]} for key in record["shots"]]

        if len(history) > repairs:
            result["reason"] = "repair_limit"
            break
        changes, reason = _replacement(board, findings, history)
        if not changes:
            result["reason"] = reason
            break
        next_folder = output / f"round-{len(history)+1:02}"
        try:
            following, verdict = _take(board, catalog.parent, next_folder,
                                       {**row["choices"], **changes}, known, cache, jobs)
        except (OSError, ValueError, subprocess.SubprocessError, wave.Error, EOFError,
                KeyError, IndexError, ZeroDivisionError) as exc:
            result.update(reason="repair_failed", error=type(exc).__name__)
            break
        history.append(following)
    _save(output / "editorial.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("brief", "catalog", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--decisions", type=Path)
    parser.add_argument("--critique", type=Path)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--repairs", type=int, default=1)
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--lufs", type=float)
    args = parser.parse_args()
    try:
        result = editorial(**vars(args))
    except (OSError, ValueError, subprocess.SubprocessError, wave.Error, EOFError,
            KeyError, IndexError, RecursionError, ZeroDivisionError) as exc:
        parser.exit(1, f"editorial failed: {exc}\n")
    print(json.dumps(result))
    return 0 if result["state"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
