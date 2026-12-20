"""Verify a local AVS take and index review frames in contact-sheet order."""

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from avs import media, plan, review
from avs.cache import file_hash

MAX_TILES = 36


def _samples(doc, at):
    frames = set()
    for n in at:
        if type(n) is not int or not 0 <= n < doc["frames"]:
            raise ValueError(f"--at requires frame numbers in 0..{doc['frames'] - 1}")
        frames.add(n)
    for shot in doc["shots"]:
        start, end = shot["start"], shot["end"]
        frames.update((start, (start + end) // 2, end - 1))
    shots = iter(doc["shots"])
    shot = next(shots)
    samples = []
    for frame in sorted(frames):
        while frame >= shot["end"]:
            shot = next(shots)
        samples.append({"frame": frame, "shot": shot["id"]})
    return samples


def _jpeg(movie, samples, columns, rows):
    # Only validated integers enter the filter. The output name never reaches FFmpeg.
    select = "+".join(f"eq(n,{sample['frame']})" for sample in samples)
    filters = (
        f"select='{select}',"
        "scale=320:320:force_original_aspect_ratio=decrease:force_divisible_by=2,"
        "setsar=1,"
        f"tile={columns}x{rows}:nb_frames={len(samples)}:padding=4:color=gray"
    )
    data = media._run(
        "ffmpeg", "-nostdin", "-xerror", "-protocol_whitelist", "file", "-f", "mov",
        "-i", movie, "-map", "0:v:0", "-vf", filters, "-frames:v", "1",
        "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe", "-",
    )
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ValueError("no complete contact sheet decoded")
    return data


def evidence(project, movie, at=(), sheet=None):
    doc = plan(project)
    samples = _samples(doc, at)
    if sheet is not None:
        if sheet.suffix.lower() != ".jpg" or os.path.lexists(sheet):
            raise ValueError("choose a fresh .jpg output")
        if len(samples) > MAX_TILES:
            raise ValueError(f"sheet limit is {MAX_TILES} frames, omit --sheet for JSON only")

    movie = movie.resolve(strict=True)
    digest = file_hash(movie)
    result = review(project, movie)
    if media._stamp(doc, result["assets"]) != result["plan"]:
        raise ValueError("project changed during review")
    if sheet is not None:
        columns = math.ceil(math.sqrt(len(samples)))
        rows = math.ceil(len(samples) / columns)
        data = _jpeg(movie, samples, columns, rows)
    if file_hash(movie) != digest:
        raise ValueError("movie changed during review")
    if sheet is not None:
        with tempfile.TemporaryDirectory(dir=sheet.parent.resolve(strict=True)) as folder:
            staged = Path(folder) / "sheet.jpg"
            staged.write_bytes(data)
            os.link(staged, sheet)
        result["sheet"] = {"path": str(sheet), "columns": columns, "rows": rows}
    return {**result, "sha256": digest, "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("movie", type=Path)
    parser.add_argument("--at", type=int, nargs="+", action="extend", default=[],
                        help="additional zero-based frame numbers")
    parser.add_argument("--sheet", type=Path, help=f"new .jpg, up to {MAX_TILES} frames")
    args = parser.parse_args()
    try:
        result = evidence(args.project, args.movie, args.at, args.sheet)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError,
            EOFError, ZeroDivisionError, KeyError, IndexError) as exc:
        parser.exit(1, f"evidence failed: {exc}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
