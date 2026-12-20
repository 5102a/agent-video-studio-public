"""Read timing, never caption content, into a planning sheet outside the AVS schema."""

import argparse
import json
import re
from fractions import Fraction
from pathlib import Path


def nearest(value):
    """Half a frame rounds forward. All input times are nonnegative."""
    return int(value + Fraction(1, 2))


def timestamp(value):
    match = re.fullmatch(r"(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})", value)
    if not match:
        raise ValueError("expected HH:MM:SS,mmm")
    hours, minutes, seconds, ms = map(int, match.groups())
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms


def subtitles(text, fps):
    rows = []
    previous_end = 0
    for block in re.split(r"\n[ \t]*\n+", text.strip().replace("\r\n", "\n")):
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].strip().isdigit() or lines[1].count("-->") != 1:
            raise ValueError(f"invalid SRT block {len(rows) + 1}")
        start, end = (timestamp(x.strip()) for x in lines[1].split("-->"))
        if end <= start or (rows and start < rows[-1]["start_ms"]):
            raise ValueError(f"invalid time order at block {len(rows) + 1}")
        a, b = (nearest(Fraction(ms * fps, 1000)) for ms in (start, end))
        flags = []
        if start < previous_end:
            flags.append("overlap")
        if a == b:
            flags.append("subframe")
        rows.append({"cue": int(lines[0]), "start_ms": start, "end_ms": end,
                     "start": a, "end": b, "flags": flags})
        previous_end = max(previous_end, end)
    return rows


def beats(bpm, count, offset_ms, fps):
    if bpm <= 0 or not 1 <= count <= 10000 or offset_ms < 0:
        raise ValueError("expected positive BPM, 1..10000 beats and nonnegative offset")
    rows = []
    for i in range(count):
        t = Fraction(offset_ms, 1000) + Fraction(60 * i, 1) / bpm
        frame = nearest(t * fps)
        flags = ["same_frame"] if rows and rows[-1]["frame"] == frame else []
        rows.append({"beat": i, "frame": frame, "sample_48k": nearest(t * 48000),
                     "flags": flags})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fps", type=int, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--srt", type=Path)
    source.add_argument("--bpm", type=Fraction)
    parser.add_argument("--beats", type=int)
    parser.add_argument("--offset-ms", type=int)
    args = parser.parse_args()
    if not 1 <= args.fps <= 120:
        parser.error("expected 1..120 fps")
    try:
        if args.srt:
            if args.beats is not None or args.offset_ms is not None:
                parser.error("--beats and --offset-ms require --bpm")
            rows = subtitles(args.srt.read_text(encoding="utf-8-sig"), args.fps)
        else:
            if args.beats is None:
                parser.error("--bpm requires --beats")
            rows = beats(args.bpm, args.beats, args.offset_ms or 0, args.fps)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({"fps": args.fps, "events": rows}))


if __name__ == "__main__":
    main()
