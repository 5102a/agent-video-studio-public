"""Estimate shot rhythm, composition and motion from a trusted local video."""

import argparse
import json
import math
import os
import statistics
import subprocess
import tempfile
from collections import Counter
from operator import sub
from pathlib import Path

from .media import _run


def _probe(movie):
    metadata = json.loads(_run(
        "ffprobe", "-protocol_whitelist", "file", "-select_streams", "V:0",
        "-show_entries", "stream=width,height,duration:stream_side_data=rotation:format=duration",
        "-of", "json", movie,
    ))
    if not metadata.get("streams"):
        raise ValueError("expected a video track")
    video = metadata["streams"][0]
    duration = float(video.get("duration", metadata.get("format", {}).get("duration", "nan")))
    w, h = video["width"], video["height"]
    if not (0 < duration <= 1800 and 0 < w <= 8192 and 0 < h <= 8192 and w*h <= 34000000):
        raise ValueError("expected finite video up to 30 minutes and 34 megapixels")
    if any(s.get("rotation", 0) % 180 for s in video.get("side_data_list", [])):
        w, h = h, w
    return duration, w, h


def _appearance(frame, w, h):
    # A coarse palette and the center of light in the middle sample.
    palette = Counter()
    total = x = y = 0
    for i, (r, g, b) in enumerate(zip(*[iter(frame)] * 3)):
        palette[(r >> 4, g >> 4, b >> 4)] += 1
        light = 54*r + 183*g + 19*b
        total += light
        x += light * (i % w + 0.5)
        y += light * (i // w + 0.5)
    return {
        "palette": ["#" + bytes(c*16 + 8 for c in rgb).hex()
                    for rgb, _ in palette.most_common(3)],
        "brightness": round(total / (w*h*256*255), 4),
        "light_center": [round(x/(w*total), 3), round(y/(h*total), 3)] if total else None,
    }


def _differences(stream, size):
    previous = stream.read(size)
    while frame := stream.read(size):
        if frame == previous:
            # Keep the time step for cut detection without visiting zero deltas.
            yield b"", 0.0
            continue
        diff = bytes(map(abs, map(sub, frame, previous)))
        yield diff, sum(diff) / (size*255)
        previous = frame


def _timeline(stream, w, h, fps, duration):
    size = w*h*3
    changes = _differences(stream, size)
    diff, score = next(changes, (None, None))
    heat = [0] * (w*h)
    cuts, spans = [], []
    start, count, motion, last = 0, 1, 0.0, 0.0
    while diff is not None:
        following, ahead = next(changes, (None, None))
        # A shared background dilutes a layout change. Require a spike relative
        # to BOTH neighboring differences so steady motion stays in the shot.
        spike = (count > 1 and ahead is not None and score >= 0.045
                 and (score >= 2.5 * max(last, ahead)
                      or (score >= 2 * max(last, ahead) and score >= 1.5 * (last + ahead))))
        major = score >= 0.35 or (score >= 0.16 and (start == count-1 or score >= 1.7*last))
        if spike or major:
            cuts.append({"time": count/fps, "score": round(score, 4)})
            spans.append((start, count, motion))
            start, motion = count, 0.0
        else:
            motion += score
            for i, (r, g, b) in enumerate(zip(*[iter(diff)] * 3)):
                heat[i] += r + g + b
        last = score
        diff, score = following, ahead
        count += 1
    if not (count-1 < duration*fps <= count+1):
        raise ValueError("sample count differs from reported video duration")
    spans.append((start, count, motion))
    shots = []
    for start, stop, motion in spans:
        middle = (start+stop)//2
        stream.seek(middle*size)
        end = duration if stop == count else stop/fps
        shots.append({
            "start": start/fps, "end": end, "duration": round(end-start/fps, 6),
            "sample": middle/fps, "motion": round(motion/(stop-start-1), 5)
            if stop-start > 1 else None,
            **_appearance(stream.read(size), w, h),
        })
    peak = max(heat) or 1
    pixels = bytes(c for value in heat for c in (round(255*value/peak), round(180*value/peak), 0))
    return shots, cuts, pixels, count


def _sheet(directory, name, frames, columns, w, h):
    raw = directory / (name + ".rgb")
    with raw.open("xb") as stream:
        for frame in frames:
            stream.write(frame)
    rows = math.ceil(raw.stat().st_size / (w*h*3*columns))
    _run("ffmpeg", "-nostdin", "-n", "-f", "rawvideo", "-pixel_format", "rgb24",
         "-video_size", f"{w}x{h}", "-i", raw, "-vf",
         f"scale=iw*3:ih*3:flags=neighbor,tile={columns}x{rows}:padding=3",
         "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", directory / name)


def _spread(count, limit):
    if count <= limit:
        return list(range(count))
    return [round(i*(count-1)/(limit-1)) for i in range(limit)]


def analyze(movie: Path, output: Path) -> dict:
    """Read a local video and publish a new directory of advisory visual references."""
    movie, output = Path(movie).resolve(strict=True), Path(output)
    if not movie.is_file() or os.path.lexists(output):
        raise ValueError("choose a regular input file and a fresh output directory")
    before = movie.stat()
    duration, width, height = _probe(movie)
    scale = 96/max(width, height)
    w, h = max(1, round(width*scale)), max(1, round(height*scale))
    fps = 8 if duration <= 600 else 4 if duration <= 1200 else 2
    size = w*h*3
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        stage = Path(folder)
        raw = stage / "samples.rgb"
        _run("ffmpeg", "-nostdin", "-n", "-xerror", "-protocol_whitelist", "file",
             "-threads", "2", "-i", movie, "-map", "0:V:0", "-vf",
             f"setpts=PTS-STARTPTS,fps={fps}:round=up,scale={w}:{h}:flags=area,setsar=1",
             "-frames:v", "4802", "-pix_fmt", "rgb24", "-f", "rawvideo", raw)
        if raw.stat().st_size < size or raw.stat().st_size % size:
            raise ValueError("no complete video samples")
        files = {"overview": "overview.png", "motion": "motion.png"}
        with raw.open("rb") as stream:
            shots, cuts, heat, count = _timeline(stream, w, h, fps, duration)

            def frames(indices):
                for index in indices:
                    stream.seek(index*size)
                    yield stream.read(size)

            overview = _spread(count, 24)
            _sheet(stage, files["overview"], frames(overview), min(len(overview), 4), w, h)
            _sheet(stage, files["motion"], [heat], 1, w, h)
            selected = _spread(len(cuts), 16)
            if selected:
                indices = [int(cuts[i]["time"]*fps)+offset for i in selected for offset in (-1, 0)]
                files["cuts"] = "cuts.png"
                _sheet(stage, files["cuts"], frames(indices), 2, w, h)
        after = movie.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("movie changed during analysis")
        report = {
            "version": 1, "source": movie.name, "duration": duration,
            "width": width, "height": height,
            "samples": {"fps": fps, "count": count, "width": w, "height": h},
            "shots": shots, "cuts": cuts, "files": files,
            "overview_times": [i/fps for i in overview], "cut_rows": selected,
            "recipe": {
                "median_shot_seconds": statistics.median(s["duration"] for s in shots),
                "cuts_per_minute": round(len(cuts)*60/duration, 2),
                "rhythm_seconds": [s["duration"] for s in shots],
                "motion_curve": [s["motion"] for s in shots],
                "color_sequence": [s["palette"][0] for s in shots],
            },
        }
        (stage / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        output.mkdir()
        for name in [*files.values(), "report.json"]:
            os.link(stage / name, output / name)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("movie", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(analyze(args.movie, args.output)))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"reference failed: {exc}\n")
