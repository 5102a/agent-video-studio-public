"""Advisory pulse and energy measurements for a trusted local soundtrack."""

import argparse
import array
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
from itertools import pairwise
from pathlib import Path

from . import media

_RATE = 8000
_LIMIT = 1800 * _RATE
_HOP = _RATE // 100  # 10 ms
_FORMATS = "wav,mov,mp3,flac,ogg,aac,matroska,aiff"


def _decode(source):
    if not source.is_file() or source.stat().st_size > 4 * 1024**3:
        raise ValueError("expected a regular media file up to 4 GiB")
    raw = media._run(
        "ffmpeg", "-nostdin", "-xerror", "-protocol_whitelist", "file",
        "-format_whitelist", _FORMATS, "-i", source, "-map", "0:a:0",
        "-af", f"aresample={_RATE},atrim=end_sample={_LIMIT + 1}",
        "-ac", "1", "-ar", str(_RATE), "-f", "s16le", "-",
    )
    if not raw or len(raw) > 2 * _LIMIT:
        raise ValueError("expected nonempty audio up to 30 minutes")
    return raw


def _envelope(raw, *, treble=False):
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    levels = []
    for i in range(0, len(samples), _HOP):
        window = samples[i:i + _HOP]
        if treble and len(window) >= 4:
            # Third differences attenuate sustained bass under drum attacks.
            window = [a - 3*b + 3*c - d for a, b, c, d in
                      zip(window, window[1:], window[2:], window[3:])]
        levels.append(math.sqrt(sum(x*x for x in window) / len(window)) / 32768)
    return levels


def _onsets(levels):
    # Reject near-silence, sustained tones and repeated rises on one attack.
    floor = max(0.005, max(levels) * 0.05)
    hits = []
    for i, level in enumerate(levels):
        # Sample zero has no preceding context. Keep it as a candidate for
        # an immediate downbeat, but do not let a bed already playing at the
        # file boundary suppress the first measured rise.
        if level < floor or (hits and hits[-1] != 0 and i - hits[-1] < 12):
            continue
        previous = levels[max(0, i - 5):i]
        if level > 1.6 * max(previous, default=0):
            hits.append(i)
    return hits


def _pulse(hits, requested):
    """Find adjacent, similarly spaced transients, without filling missing beats."""
    if len(hits) < 5:
        return None, 0.0, []
    gaps = [b - a for a, b in pairwise(hits)]
    # A local mode tolerates rounding of non-integral beat intervals.
    if requested is None:
        counts = [0] * 103
        for gap in gaps:
            if gap < len(counts):
                counts[gap] += 1
        period = max(range(30, 101), key=lambda p: (
            sum(counts[p-2:p+3]), counts[p], -abs(p - 50)))
    else:
        period = 6000 / requested
    matched = [i for i, gap in enumerate(gaps) if abs(gap - period) <= 2]
    confidence = len(matched) / len(gaps)
    if len(matched) < 4 or confidence < 0.65:
        return None, confidence, []
    measured = 6000 / statistics.mean(gaps[i] for i in matched)
    if requested is None and not 60 <= measured <= 200:
        return None, confidence, []
    selected = sorted({j for i in matched for j in (i, i + 1)})
    return requested or round(measured, 3), confidence, [hits[i] for i in selected]


def _layered_pulse(raw, levels, hits, requested):
    """Follow consecutive attacks a beat apart, skipping intervening notes."""
    high = _onsets(_envelope(raw, treble=True))
    # Prefer the full-band timing when the two detections nearly coincide.
    occupied = {i + d for i in hits for d in range(-2, 3)}
    merged = sorted(hits + [i for i in high if i not in occupied and levels[i] >= 0.005])
    if len(merged) < 8:
        return None
    # Index actual events rather than ideal grid locations, so
    # a missing beat ends the chain instead of inventing a timestamp.
    nearby = {i + d: i for d in (-2, 2, -1, 1, 0) for i in merged}
    peaks = {i: max(levels[i:i+6]) for i in merged}
    periods = range(30, 101) if requested is None else [6000 / requested]
    best = None
    best_weight = 0
    for period in periods:
        paths = {}
        for i in merged:
            prev = nearby.get(round(i - period))
            if prev is None or abs(i - prev - period) > 2:
                paths[i] = (i, 1, peaks[i], None)
                continue
            start, count, weight, _ = paths[prev]
            count += 1
            weight += peaks[i]
            paths[i] = (start, count, weight, prev)
            coverage = (i - start) / (merged[-1] - merged[0])
            if count < 8 or count < len(merged) * 0.3 or coverage < 0.65:
                continue
            measured = 6000 * (count - 1) / (i - start)
            if weight > best_weight and 60 <= measured <= 200:
                best_weight = weight
                best = (requested or round(measured, 3), coverage, paths, i)
    if best is None:
        return None
    bpm, confidence, paths, end = best
    chain = []
    while end is not None:
        chain.append(end)
        end = paths[end][3]
    return bpm, confidence, chain[::-1]


def _accents(levels, beats, duration):
    if not beats:
        return []
    peaks = [max(levels[i:i+6]) for i in beats]
    threshold = 1.35 * statistics.median(peaks)
    accents = []
    for i, peak in zip(beats, peaks):
        if peak < threshold:
            continue
        # Measure contiguous quiet on either side of a fixed 100 ms attack.
        left = i
        while left > 0 and left > i - 100 and levels[left-1] < 0.01:
            left -= 1
        right = i + 10
        while right < min(len(levels), i + 110) and levels[right] < 0.01:
            right += 1
        accents.append({
            "time_s": i / 100, "peak_rms": round(peak, 5),
            "quiet_before_s": (i - left) / 100,
            "quiet_after_s": round(max(0, min(duration, right / 100) - (i + 10) / 100), 6),
        })
    return accents


def _sections(levels, duration):
    sections = []
    samples = round(duration * _RATE)
    for i in range(0, len(levels), 400):
        chunk = levels[i:i+400]
        count = min(len(chunk) * _HOP, samples - i * _HOP)
        last = count - (len(chunk) - 1) * _HOP
        energy = _HOP * math.fsum(x*x for x in chunk[:-1]) + last * chunk[-1]**2
        rms = math.sqrt(energy / count)
        sections.append({"start_s": i / 100, "end_s": min(duration, i / 100 + 4),
                         "rms": round(rms, 6)})
    complete = [s for s in sections if s["end_s"] - s["start_s"] == 4]
    dips, highs = [], []
    if len(complete) >= 3:
        baseline = max(0.005, statistics.median(s["rms"] for s in complete))
        for i, section in enumerate(complete):
            energy = section["rms"]
            if energy >= 1.4 * baseline:
                highs.append(section)
            if (0 < i < len(complete) - 1 and 0.001 <= energy <= 0.6 * baseline
                    and min(complete[i-1]["rms"], complete[i+1]["rms"]) > 1.5 * energy):
                dips.append(section)
    return sections, dips, highs


def _plots(raw):
    plots = {}
    with tempfile.TemporaryDirectory() as tmp:
        pcm = Path(tmp) / "audio.pcm"
        pcm.write_bytes(raw.ljust(2 * 1200, b"\0"))  # At least one sample per pixel.
        for name, graph in (
            ("waveform.png", "showwavespic=s=1200x320:colors=0x4fe4c2"),
            ("spectrum.png", "showspectrumpic=s=1200x512:legend=0:scale=log"),
        ):
            image = media._run(
                "ffmpeg", "-nostdin", "-protocol_whitelist", "file",
                "-f", "s16le", "-ar", str(_RATE), "-ac", "1", "-i", pcm,
                "-filter_complex", graph, "-frames:v", "1", "-threads:v", "1",
                "-c:v", "png", "-f", "image2pipe", "-",
            )
            if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError(f"could not generate {name}")
            plots[name] = image
    return plots


def analyze(source: Path, output: Path, *, bpm=None) -> dict:
    """Analyze stream 0:a:0 and publish evidence only to a new directory."""
    if bpm is not None and (type(bpm) not in (float, int) or not 60 <= bpm <= 200):
        raise ValueError("expected BPM between 60 and 200")
    output = Path(output)
    if os.path.lexists(output):
        raise FileExistsError(output)
    raw = _decode(Path(source).resolve(strict=True))
    duration = len(raw) / (2 * _RATE)
    levels = _envelope(raw)
    hits = _onsets(levels)
    tempo, confidence, beats = _pulse(hits, bpm)
    method = "adjacent"
    if not beats and max(levels) >= 0.005:
        layered = _layered_pulse(raw, levels, hits, bpm)
        if layered:
            method = "layered"
            tempo, confidence, beats = layered
    warnings = []
    if len(raw) < 2400:
        warnings.append("plots_padded_to_150ms")
    if not beats:
        warnings.append("near_silence" if max(levels) < 0.005 else "insufficient_pulse")
    sections, dips, highs = _sections(levels, duration)
    plots = _plots(raw)
    report = {
        "duration_s": duration, "requested_bpm": bpm, "bpm": tempo,
        "method": method, "confidence": round(confidence, 4),
        "first_beat_s": beats[0] / 100 if beats else None,
        "beats_s": [i / 100 for i in beats],
        "strong_beats": _accents(levels, beats, duration),
        "sections": sections, "interlude_candidates": dips, "climax_candidates": highs,
        "warnings": warnings, "plots": list(plots),
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, image in plots.items():
        with (output / name).open("xb") as handle:
            handle.write(image)
    with (output / "rhythm.json").open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, allow_nan=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--bpm", type=float)
    args = parser.parse_args()
    try:
        print(json.dumps(analyze(args.source, args.output, bpm=args.bpm), allow_nan=False))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
