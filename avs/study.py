"""Measure a reference and relate visual cuts to detected musical events."""
import argparse
import json
import math
from bisect import bisect_left
from itertools import pairwise
from pathlib import Path

from . import reference, rhythm
from .cache import file_hash
from .media import _run


def _stream(source, selector):
    info = json.loads(_run(
        "ffprobe", "-protocol_whitelist", "file", "-select_streams", selector,
        "-show_entries", "stream=index,start_time", "-of", "json", source,
    ))
    return next(iter(info["streams"]), None)


def _relations(cuts, beats):
    """Match the closest measured beat, retaining the first on ties."""
    ordered = all(a <= b for a, b in pairwise(beats))
    relations = []
    for cut in cuts:
        t = cut["time"]
        if not ordered:
            event = min(beats, key=lambda x: abs(x - t))
        elif not beats:
            event = None
        else:
            i = bisect_left(beats, t)
            if i and (i == len(beats) or t - beats[i-1] <= beats[i] - t):
                i -= 1
            event = beats[i]
        relations.append({"cut_s": t, "nearest_beat_s": event,
                          "offset_s": round(t - event, 4) if event is not None else None})
    return relations


def study(source, output, *, bpm=None):
    source, output = Path(source).resolve(strict=True), Path(output)
    if not source.is_file():
        raise ValueError("A local reference is required")
    digest = file_hash(source)
    output.mkdir(parents=True, exist_ok=False)
    visual = reference.analyze(source, output / "picture")
    audio, beats, warnings = None, [], ["no_audio"]
    track = _stream(source, "a:0")
    if track is not None:
        audio = rhythm.analyze(source, output / "sound", bpm=bpm)
        warnings = list(audio["warnings"])
        # Both analyzers start at their own first sample. Express measured
        # beats on the picture clock before choosing the closest one.
        video = _stream(source, "V:0")
        try:
            delay = float(track["start_time"]) - float(video["start_time"])
        except (KeyError, TypeError, ValueError):
            delay = None
        if delay is None or not math.isfinite(delay):
            warnings.append("unknown_av_start_offset")
        else:
            beats = [round(t + delay, 6) for t in audio["beats_s"]]
    relations = _relations(visual["cuts"], beats)
    if digest != file_hash(source):
        raise ValueError("Reference changed during analysis")
    recipe = {**visual["recipe"], "source_sha256": digest, "timing": relations,
              "picture_step_s": 1 / visual["samples"]["fps"],
              "bpm": audio["bpm"] if audio else None,
              "warnings": warnings}
    with (output / "recipe.json").open("x", encoding="utf-8") as f:
        json.dump(recipe, f, indent=2, allow_nan=False)
    return recipe


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--bpm", type=float)
    print(json.dumps(study(**vars(parser.parse_args()))))
