"""Stereo sample-domain defects and independent A/V alignment."""

from fractions import Fraction

import numpy as np

from .mv_eval_l0 import sync_decision
from .mv_eval_media import entries, tracks


def correlate(reference, output, start):
    """Earliest peak of zero-mean normalized correlation over complete 1s windows."""
    size = 48000
    x = reference[start : start + size]
    lo = max(start - 24000, 0)
    y = output[lo : start + size + 24000]
    if len(x) != size or len(y) < size:
        return None
    x = x - x.mean(axis=0)
    energy = (x * x).sum()
    if energy <= 1e-12:
        return None
    n = 1 << (len(y) + size - 2).bit_length()
    cross = np.fft.irfft(np.fft.rfft(y, n, axis=0) * np.fft.rfft(x[::-1], n, axis=0), n, axis=0)
    cross = cross[size - 1 : len(y)].sum(axis=1)

    def sums(data):
        cumulative = np.vstack((np.zeros(2), np.cumsum(data, axis=0)))
        return cumulative[size:] - cumulative[:-size]

    var = (sums(y * y) - sums(y) ** 2 / size).sum(axis=1)
    corr = cross / np.sqrt(np.maximum(1e-24, var * energy))
    i = int(np.argmax(corr))
    peak = float(corr[i])
    runner = float(np.max(corr[np.abs(np.arange(len(corr)) - i) >= 2400], initial=-1))
    if peak < 0.8 or peak - runner < 0.1:
        return None
    return lo + i - start, peak, runner


def anchors(log, rows, pts, verified, ref, out, audio_start):
    times = []
    residuals = []
    peaks = []
    seen = set()
    for row in rows:
        t = Fraction(row["video_time"])
        start = row["window_start_ms"]
        i = row["frame"]
        if (
            row["id"] not in verified
            or i >= len(pts)
            or t * 1000 >= log.duration
            or not start <= t * 1000 <= start + 1000
            or start + 1000 != row["window_end_ms"]
            or start in seen
            or i in {p["frame"] for p in peaks}
        ):
            continue
        match = correlate(ref, out, 48 * start)
        if match is None:
            continue
        seen.add(start)
        offset, peak, runner = match
        times.append(t)
        residuals.append(1000 * (pts[i] - t - audio_start - Fraction(offset, 48000)))
        peaks.append({"frame": i, "offset_samples": offset, "peak": peak, "runner": runner})
    log.observed["G02"]["correlations"] = peaks
    if len(peaks) != len(rows):
        log.pending("G02", "unverified render marker or ambiguous reference window")
    sync_decision(log, times, residuals)


def packet_gaps(log, info, origin):
    stream = tracks(info, "audio")[0]
    tick = Fraction(stream["time_base"])
    end = Fraction(0)
    gaps = []
    for pkt in entries(info, stream, "packet"):
        if "pts" not in pkt or "duration" not in pkt:
            log.pending("G05", "missing packet timing")
            return
        start = (int(pkt["pts"]) * tick - origin) * 1000
        if start - end >= 20:
            gaps.append((end, start))
        end = max(end, start + int(pkt["duration"]) * tick * 1000)
    if log.duration - end >= 20:
        gaps.append((end, log.duration))
    for a, b in gaps:
        log.add("G05", "E_DROPOUT", b - a, 20, "ms", a, b, whole=b - a >= 500)
    log.observed["G05"]["missing_packet_ms"] = float(sum(b - a for a, b in gaps))


def runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(a), int(b)) for a, b in edges.reshape(-1, 2)]


def check_pcm(log, ref, out):
    n = min(len(out), len(ref)) // 480
    if not n:
        log.pending("G05", "no complete 10 ms window")
        return
    clips = []
    pops = gap = 0
    if np.max(np.abs(out)) <= 0.001:
        log.add("G05", "E_DROPOUT", log.duration, 500, "ms", whole=True)
    for channel in range(2):
        x = out[:, channel]
        y = ref[:, channel]

        def rms(signal):
            return np.sqrt(np.mean(signal[: n * 480].reshape(n, 480) ** 2, axis=1))

        for a, b in runs((rms(y) >= 0.01) & (rms(x) <= 0.001)):
            if b - a >= 5:
                gap = max(gap, (b - a) * 10)
                log.add(
                    "G05",
                    "E_DROPOUT",
                    (b - a) * 10,
                    50,
                    "ms",
                    a * 10,
                    b * 10,
                    asset=f"ch{channel}",
                    whole=b - a >= 50,
                )
        if len(x) >= 3:
            triples = np.lib.stride_tricks.sliding_window_view(x, 3)
            for a, b in runs(
                (np.abs(x[1:-1]) >= 0.999)
                & (np.min(np.abs(triples), axis=1) >= 0.999)
                & (np.ptp(triples, axis=1) <= 0.001)
            ):
                clips.append((a, b + 2))
        jumps = np.flatnonzero(np.abs(np.diff(x)) >= 0.8) + 1
        for i in map(int, jumps):
            if i < 241 or i + 241 > min(len(x), len(y)):
                continue
            if (
                max(np.mean(x[i - 241 : i - 1] ** 2), np.mean(x[i + 1 : i + 241] ** 2)) < 0.001
                and np.max(np.abs(np.diff(y[i - 241 : i + 241]))) < 0.8
            ):
                pops += 1
                log.add(
                    "G05",
                    "E_POP",
                    float(abs(x[i] - x[i - 1])),
                    0.8,
                    "FS",
                    Fraction(i - 1, 48),
                    Fraction(i + 1, 48),
                    asset=f"ch{channel}",
                )
    clusters = []
    for a, b in sorted(clips):
        if clusters and a - clusters[-1][1] < 960:
            clusters[-1][1] = max(b, clusters[-1][1])
        else:
            clusters.append([a, b])
    for a, b in clusters:
        log.add(
            "G05",
            "E_CLIP",
            b - a,
            3,
            "samples",
            Fraction(a, 48),
            Fraction(b, 48),
            whole=len(clusters) >= 3,
        )
    log.observed["G05"].update(gap_ms=gap, clip_clusters=len(clusters), pops=pops)
