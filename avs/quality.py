"""Advisory technical checks on a verified local take."""

import re
from pathlib import Path

from . import media
from .cache import file_hash
from .project import _longform, plan

_MIN_SECONDS = {"black": 0.5, "freeze": 2, "silence": 1}
_EVENT = re.compile(r"lavfi\.(?:freezedetect\.)?(black|freeze|silence)_(start|end)=(\S+)")


def _intervals(movie, track, filters, duration):
    # Only detector metadata goes to stdout. Decoded media stays inside FFmpeg.
    data = media._run(
        "ffmpeg", "-nostdin", "-xerror", "-protocol_whitelist", "file", "-f", "mov",
        "-i", movie, "-map", f"0:{track}:0", f"-{track}f", filters, "-f", "null", "-",
    )
    starts = {}
    for line in data.decode("utf-8", "replace").splitlines():
        event = _EVENT.fullmatch(line)
        if not event:
            continue
        kind, edge, value = event.groups()
        if edge == "start":
            starts[kind] = float(value)
        elif kind in starts:
            yield kind, starts.pop(kind), min(float(value), duration)
    # If no subsequent frame carries the end tag, the interval reaches EOF.
    for kind, start in starts.items():
        yield kind, start, duration


def review(project: Path, output: Path, *, longform=False) -> dict:
    """Verify first, then report possible holds, blackouts and silence in seconds."""
    longform = _longform(longform)
    if longform:
        return _review(project, output, longform=True)
    return _review(project, output)


def _review(project, output, *, expected=None, longform=False):
    longform = _longform(longform)
    movie = Path(output).resolve(strict=True)
    digest = file_hash(movie)
    if expected is not None and digest != expected:
        raise ValueError("take changed before review")
    receipt = media.verify(project, output, longform=True) if longform else media.verify(project, output)
    doc = plan(project, longform=True) if longform else plan(project)
    if media._stamp(doc, receipt["assets"]) != receipt["plan"]:
        raise ValueError("project changed during review")
    fps = doc["fps"]
    duration = doc["frames"] / fps
    # Start tracking freezes early so the last frame of a two-second hold
    # triggers detection even at 1 fps. Apply the actual minimum below.
    tracks = {"v": "blackdetect=pic_th=0.98:pix_th=0.10,freezedetect=n=-60dB:d=1,"
                   "metadata=mode=print:file=-"}
    if "audio" in doc:
        tracks["a"] = "silencedetect=n=-50dB:d=1,ametadata=mode=print:file=-"

    findings = []
    for track, filters in tracks.items():
        for kind, start, end in _intervals(movie, track, filters, duration):
            # FFmpeg prints rounded timestamps. Restore frame boundaries at cuts.
            if track == "v":
                start, end = round(start * fps) / fps, round(end * fps) / fps
            if end - start + 1e-9 < _MIN_SECONDS[kind]:
                continue
            shots = [s["id"] for s in doc["shots"]
                     if s["start"] / fps < end and s["end"] / fps > start]
            findings.append({"kind": kind, "start": start, "end": end, "shots": shots})
    if Path(output).resolve(strict=True) != movie or file_hash(movie) != digest:
        raise ValueError("movie changed during review")
    findings.sort(key=lambda item: (item["start"], item["kind"]))
    return {**receipt, "findings": findings}
