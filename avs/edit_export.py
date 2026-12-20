"""Export a frame range and optional full-length WAV stems as a fresh v1 take."""

import json
import math
import shutil
import wave
from fractions import Fraction
from pathlib import Path

from . import media
from .cache import new_project
from .jobs import build
from .project import _number, plan
from .sound import RATE, _real


def _cut(doc, start, end):
    _number(start, 0, doc["frames"] - 1, "start")
    _number(end, start + 1, doc["frames"], "end")
    shots = []
    for shot in doc["shots"]:
        left, right = max(start, shot["start"]), min(end, shot["end"])
        if left >= right:
            continue
        part = {k: shot[k] for k in ("id", "caption", "color", "asset") if k in shot}
        if "asset" in part:
            part["in_frame"] = shot.get("in_frame", 0) + left - shot["start"]
        shots.append({**part, "frames": right - left})
    return {k: doc[k] for k in ("version", "width", "height", "fps")} | {
        "shots": shots, "assets": {},
    }


def _channels(path, doc, stem):
    if not isinstance(path, Path) or path.suffix.lower() != ".wav" or not path.is_file():
        raise ValueError("expected a local WAV file")
    try:
        with wave.open(str(path), "rb") as sound:
            channels, width, rate, count = sound.getparams()[:4]
            if stem and (channels not in (1, 2) or width != 2 or rate != RATE):
                raise ValueError("expected 48 kHz mono or stereo 16-bit PCM stems")
            if count * doc["fps"] < doc["frames"] * rate:
                raise ValueError("soundtrack is shorter than the edit")
            # Check the end even for muted stems and short preview selections.
            sound.setpos(count - 1)
            if len(sound.readframes(1)) != width * channels:
                raise ValueError("truncated WAV")
            return channels
    except (wave.Error, EOFError) as exc:
        raise ValueError("invalid PCM WAV") from exc


def _mix(sources, start, end, fps, output):
    offset = round(Fraction(start * RATE, fps))
    # v1 requires full coverage, then trims to the nearest sample for AAC.
    length = math.ceil(Fraction((end - start) * RATE, fps))
    inputs, filters, labels = [], [], []
    for i, (path, db, channels) in enumerate(sources):
        inputs.extend(["-protocol_whitelist", "file", "-f", "wav", "-i", path.resolve()])
        stereo = "pan=stereo|c0=c0|c1=c0" if channels == 1 else "aformat=channel_layouts=stereo"
        label = f"[t{i}]"
        filters.append(
            f"[{i}:a:0]aresample={RATE},{stereo},"
            f"atrim=start_sample={offset}:end_sample={offset + length},asetpts=N/SR/TB,"
            f"volume={10 ** (db / 20)}{label}"
        )
        labels.append(label)
    # Rounding the in-point and duration separately can leave one missing sample.
    filters.append("".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=shortest,"
                   f"apad=pad_len=1,atrim=end_sample={length}[out]")
    media._run("ffmpeg", "-nostdin", "-n", "-xerror", *inputs, "-filter_complex",
               ";".join(filters), "-map", "[out]", "-c:a", "pcm_s16le", output)
    with wave.open(str(output), "rb") as sound:
        if sound.getparams()[:4] != (2, 2, RATE, length):
            raise ValueError("unexpected mix format or duration")


def export(project: Path, tracks: dict[str, Path], gains: dict, start: int, end: int,
           target: Path, cache: Path) -> dict:
    """Publish [start, end) with the selected stems replacing any original mix."""
    doc = plan(project)
    cut = _cut(doc, start, end)
    if (not isinstance(tracks, dict) or not isinstance(gains, dict)
            or not tracks.keys() <= {"music", "voice", "sfx"} or gains.keys() != tracks.keys()):
        raise ValueError("expected matching voice, music or sfx tracks and gains")
    sources = []
    for role, path in sorted(tracks.items()):
        channels = _channels(path, doc, True)
        if gains[role] is not None:
            sources.append((path, _real(gains[role], -36, 6, role), channels))

    selected = {**doc, "shots": cut["shots"]}
    if tracks:
        selected.pop("audio", None)
    paths = media._sources(project, selected)
    if "audio" in selected:
        original = paths.pop(selected["audio"])
        sources.append((original, 0, _channels(original, doc, False)))

    with new_project(target, cache) as stage:
        for index, (key, source) in enumerate(paths.items()):
            name = f"clip-{index}.mp4"
            shutil.copyfile(source, stage / name)
            cut["assets"][key] = {"kind": "video", "path": name}
        if sources:
            index = 0
            key = "mix"
            while key in cut["assets"]:
                index += 1
                key = f"mix-{index}"
            _mix(sources, start, end, doc["fps"], stage / "mix.wav")
            cut["assets"][key] = {"kind": "audio", "path": "mix.wav"}
            cut["audio"] = key
        edit = stage / "project.json"
        edit.write_text(json.dumps(cut, ensure_ascii=False, indent=2), encoding="utf-8")
        report = build(edit, stage / "video.mp4", cache=cache, jobs=2)
    return {"state": "succeeded", "frames": report["frames"], "sha256": report["final"]["sha256"],
            "reused": sum(s["state"] != "built" for s in report["shots"]),
            "total": len(report["shots"])}
