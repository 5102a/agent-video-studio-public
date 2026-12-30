"""Offline music normalization, beat/section analysis, and bilingual lyrics alignment.

Produces strictly validated ``music_timeline.v1`` JSON documents without any
network calls or external API keys. Normalizes any trusted local audio into a
workspace-local 48 kHz stereo PCM16 WAV and anchors lyrics to
``audio.normalized_sha256``.
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import wave
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import media, rhythm
from .contracts import (
    MUSIC_TIMELINE_SCHEMA_VERSION,
    ContractError,
    atomic_write_json,
    resolve_workspace_relpath,
    sha256_file,
    validate_music_timeline,
    validate_workspace_root,
)
from .receipt import utc_now_iso

TOOL_NAME = "avs.music_analyze"
TOOL_VERSION = "0.1.0"
ANALYSIS_SAMPLE_RATE_HZ = 48000
HOP_LENGTH = 512
FRAME_LENGTH = 2048
HOP_MS = round(HOP_LENGTH * 1000 / ANALYSIS_SAMPLE_RATE_HZ)  # 11 ms
ENERGY_STEP_MS = 10
DETERMINISTIC_SEED = 42
_AUDIO_FORMAT_WHITELIST = "wav,mp3,flac,ogg,aac,mov,matroska,aiff"
_AUDIO_EXTENSIONS = (".wav", ".mp3", ".flac", ".ogg", ".aac", ".m4a")
_LYRIC_EXTENSIONS = (".lrc", ".srt")

_LRC_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_LRC_OFFSET_RE = re.compile(r"^\[offset\s*:\s*([+-]?\d+)\]$", re.IGNORECASE)
_LRC_META_RE = re.compile(r"^\[[a-zA-Z]{2,8}\s*:[^\]]*\]$")
_SRT_RANGE_RE = re.compile(
    r"^\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _sanitize_source_id(relpath: str) -> str:
    stem = Path(relpath).stem
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not cleaned:
        cleaned = "audio_source"
    if not cleaned[0].isalnum():
        cleaned = "a" + cleaned
    return cleaned[:64]


def _default_normalized_relpath(out_relpath: str) -> str:
    p = Path(out_relpath)
    name = f"{p.stem}_48k.wav"
    if p.parent == Path("."):
        return name
    return (p.parent / name).as_posix()


def _normalize_audio_to_48k_wav(source_path: Path, target_path: Path) -> dict[str, Any]:
    """Convert local audio to deterministic 48 kHz stereo PCM16 WAV atomically."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".avs_norm_", suffix=".wav", dir=str(target_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.unlink(missing_ok=True)
        media._run(
            "ffmpeg",
            "-nostdin",
            "-n",
            "-xerror",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            _AUDIO_FORMAT_WHITELIST,
            "-i",
            str(source_path),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "2",
            "-ar",
            str(ANALYSIS_SAMPLE_RATE_HZ),
            "-c:a",
            "pcm_s16le",
            "-map_metadata",
            "-1",
            "-f",
            "wav",
            str(tmp_path),
        )
        with wave.open(str(tmp_path), "rb") as wav:
            channels = wav.getnchannels()
            sampwidth = wav.getsampwidth()
            rate = wav.getframerate()
            total_samples = wav.getnframes()
        if channels != 2 or sampwidth != 2 or rate != ANALYSIS_SAMPLE_RATE_HZ or total_samples < 1:
            raise ContractError(
                f"normalized WAV unexpected params: ch={channels}, width={sampwidth}, "
                f"rate={rate}, frames={total_samples}",
                code="audio_normalize_failed",
            )
        os.replace(tmp_path, target_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    duration_ms = max(1, round(Fraction(total_samples * 1000, ANALYSIS_SAMPLE_RATE_HZ)))
    return {
        "channels": channels,
        "sample_rate_hz": rate,
        "total_samples": total_samples,
        "duration_ms": duration_ms,
        "normalized_sha256": sha256_file(target_path),
    }


def _measure_loudness(wav_path: Path) -> dict[str, Any]:
    """Measure EBU R128 integrated loudness, LRA, and true peak via FFmpeg."""
    try:
        data = media._run(
            "ffmpeg",
            "-nostdin",
            "-xerror",
            "-protocol_whitelist",
            "file",
            "-f",
            "wav",
            "-i",
            str(wav_path),
            "-map",
            "0:a:0",
            "-af",
            "apad=pad_dur=0.1,ebur128=metadata=1:peak=true,ametadata=mode=print:file=-",
            "-f",
            "null",
            "-",
        )
        i_vals = re.findall(rb"(?m)^lavfi\.r128\.I=([-\d.]+)", data)
        lra_vals = re.findall(rb"(?m)^lavfi\.r128\.LRA=([-\d.]+)", data)
        peaks = re.findall(rb"(?m)^lavfi\.r128\.true_peaks_ch\d+=([\d.]+)", data)
        level = float(i_vals[-2]) if len(i_vals) >= 5 else (float(i_vals[-1]) if i_vals else None)
        if level is not None and (not math.isfinite(level) or level <= -70.0 or level > 0.0):
            level = None
        lra = float(lra_vals[-2]) if len(lra_vals) >= 5 else (float(lra_vals[-1]) if lra_vals else None)
        if lra is not None and (not math.isfinite(lra) or lra < 0.0 or lra > 60.0):
            lra = None
        peak = max((float(p) for p in peaks), default=0.0)
        dbtp = 20.0 * math.log10(peak) if peak > 0.0 else None
        if dbtp is not None:
            dbtp = max(-96.0, min(6.0, round(dbtp, 3)))
        return {
            "integrated_lufs": None if level is None else round(level, 3),
            "true_peak_dbtp": dbtp,
            "lra_lu": None if lra is None else round(lra, 3),
            "method": "ffmpeg_ebur128",
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        # Pure PCM peak fallback
        with wave.open(str(wav_path), "rb") as wav:
            raw = wav.readframes(wav.getnframes())
        samples = array.array("h")
        samples.frombytes(raw)
        if sys.byteorder == "big":
            samples.byteswap()
        peak = max((abs(s) for s in samples), default=0) / 32768.0
        dbtp = max(-96.0, min(6.0, round(20.0 * math.log10(peak), 3))) if peak > 0 else None
        return {
            "integrated_lufs": None,
            "true_peak_dbtp": dbtp,
            "lra_lu": None,
            "method": "pcm_peak_fallback",
        }


def _normalize_curve(values: list[float], *, percentile: float = 99.0) -> list[float]:
    if not values:
        return [0.0]
    ordered = sorted(max(0.0, float(v)) for v in values)
    idx = min(len(ordered) - 1, max(0, round((percentile / 100.0) * (len(ordered) - 1))))
    scale = ordered[idx]
    if scale <= 1e-12:
        scale = ordered[-1]
    if scale <= 1e-12:
        return [0.0] * len(values)
    return [round(min(1.0, max(0.0, float(v) / scale)), 4) for v in values]


def _resample_curve_to_grid(
    values: list[float],
    src_step_s: float,
    duration_ms: int,
    step_ms: int = ENERGY_STEP_MS,
) -> list[float]:
    count = max(1, math.ceil(duration_ms / step_ms))
    if not values:
        return [0.0] * count
    n = len(values)
    if n == 1:
        v = round(min(1.0, max(0.0, float(values[0]))), 4)
        return [v] * count
    out: list[float] = []
    for i in range(count):
        t_s = (i * step_ms) / 1000.0
        pos = t_s / src_step_s
        lo = min(n - 1, max(0, math.floor(pos)))
        hi = min(n - 1, lo + 1)
        frac = pos - lo
        val = values[lo] * (1.0 - frac) + values[hi] * frac
        out.append(round(min(1.0, max(0.0, float(val))), 4))
    return out


def _isolated_numba_cache_dir() -> Path:
    """Derive a per-environment Numba cache dir to prevent stale ABI collisions."""
    import importlib.metadata
    import platform

    try:
        numba_ver = importlib.metadata.version("numba")
    except importlib.metadata.PackageNotFoundError:
        numba_ver = "unknown"
    try:
        llvmlite_ver = importlib.metadata.version("llvmlite")
    except importlib.metadata.PackageNotFoundError:
        llvmlite_ver = "unknown"
    uid = os.getuid() if hasattr(os, "getuid") else 0
    sig = f"{uid}:{sys.executable}:{platform.python_version()}:{platform.machine()}:{numba_ver}:{llvmlite_ver}"
    tag = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]
    cache_dir = Path(tempfile.gettempdir()) / f"avs-numba-cache-{tag}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _analyze_with_librosa(
    wav_path: Path,
    duration_ms: int,
    *,
    bpm_hint: float | None = None,
) -> dict[str, Any]:
    """Run deterministic offline audio analysis with librosa + soundfile at 48 kHz."""
    if "NUMBA_CACHE_DIR" not in os.environ:
        os.environ["NUMBA_CACHE_DIR"] = str(_isolated_numba_cache_dir())

    import librosa
    import numpy as np
    import soundfile as sf

    data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    if sr != ANALYSIS_SAMPLE_RATE_HZ:
        raise ContractError(f"expected 48000 Hz normalized WAV, got {sr}", code="audio_rate_mismatch")
    y = np.mean(data, axis=1).astype(np.float32)

    stft_mag = np.abs(
        librosa.stft(y, n_fft=FRAME_LENGTH, hop_length=HOP_LENGTH, center=True)
    )
    freqs = librosa.fft_frequencies(sr=sr, n_fft=FRAME_LENGTH)
    rms_raw = librosa.feature.rms(S=stft_mag, frame_length=FRAME_LENGTH, hop_length=HOP_LENGTH)[0]
    onset_env = librosa.onset.onset_strength(
        y=y, sr=sr, hop_length=HOP_LENGTH, aggregate=np.median
    )

    low_mask = freqs < 250.0
    mid_mask = (freqs >= 250.0) & (freqs < 2500.0)
    high_mask = freqs >= 2500.0
    low_raw = np.sqrt(np.mean(stft_mag[low_mask, :] ** 2, axis=0)) if np.any(low_mask) else np.zeros_like(rms_raw)
    mid_raw = np.sqrt(np.mean(stft_mag[mid_mask, :] ** 2, axis=0)) if np.any(mid_mask) else np.zeros_like(rms_raw)
    high_raw = np.sqrt(np.mean(stft_mag[high_mask, :] ** 2, axis=0)) if np.any(high_mask) else np.zeros_like(rms_raw)

    # Beat tracking
    start_bpm = float(bpm_hint) if bpm_hint is not None else 120.0
    peak_signal = float(np.max(np.abs(y))) if y.size else 0.0
    beat_times_ms: list[int] = []
    beat_strengths: list[float] = []
    bpm_value = start_bpm
    bpm_confidence = 0.0

    if peak_signal > 1e-4 and float(np.max(onset_env)) > 1e-6:
        tempo_est, beat_frames = librosa.beat.beat_track(
            onset_envelope=onset_env,
            sr=sr,
            hop_length=HOP_LENGTH,
            start_bpm=start_bpm,
            tightness=100,
            trim=False,
        )
        if np.ndim(tempo_est) > 0:
            bpm_raw = float(tempo_est[0]) if len(tempo_est) else start_bpm
        else:
            bpm_raw = float(tempo_est)

        if len(beat_frames) >= 2:
            # Refine each beat frame to the nearest local onset peak within ±2 hops
            refined_frames: list[int] = []
            max_idx = len(onset_env) - 1
            for bf in beat_frames:
                bf_i = int(bf)
                lo = max(0, bf_i - 2)
                hi = min(max_idx, bf_i + 2)
                local_peak = lo + int(np.argmax(onset_env[lo : hi + 1]))
                if onset_env[local_peak] > onset_env[bf_i] * 1.15:
                    refined_frames.append(local_peak)
                else:
                    refined_frames.append(bf_i)

            # Deduplicate and keep within [0, duration_ms]
            norm_onset = _normalize_curve(onset_env.tolist())
            raw_times_s = librosa.frames_to_time(refined_frames, sr=sr, hop_length=HOP_LENGTH)
            prev_ms = -1
            for bf_i, t_s in zip(refined_frames, raw_times_s, strict=True):
                t_ms = round(float(t_s) * 1000.0)
                if 0 <= t_ms <= duration_ms and t_ms > prev_ms:
                    beat_times_ms.append(t_ms)
                    beat_strengths.append(norm_onset[min(bf_i, len(norm_onset) - 1)])
                    prev_ms = t_ms

            if len(beat_times_ms) >= 3:
                diffs = np.diff(np.array(beat_times_ms, dtype=np.float64))
                med_diff = float(np.median(diffs))
                if med_diff > 0:
                    measured_bpm = 60000.0 / med_diff
                    # Trust median inter-beat interval when close to tracker estimate
                    if 20.0 <= measured_bpm <= 300.0:
                        bpm_value = measured_bpm
                    elif 20.0 <= bpm_raw <= 300.0:
                        bpm_value = bpm_raw
                    rel_std = float(np.std(diffs) / med_diff)
                    bpm_confidence = max(0.0, min(1.0, round(1.0 - min(1.0, rel_std * 3.0), 4)))
            elif 20.0 <= bpm_raw <= 300.0:
                bpm_value = bpm_raw
                bpm_confidence = 0.5

    if not beat_times_ms:
        # Synthesize steady fallback beat grid if audio is pure drone/silence
        bpm_value = max(20.0, min(300.0, bpm_value))
        period_ms = 60000.0 / bpm_value
        k = 0
        while True:
            t_ms = round(k * period_ms)
            if t_ms > duration_ms:
                break
            beat_times_ms.append(t_ms)
            beat_strengths.append(0.25)
            k += 1
        bpm_confidence = 0.1

    src_step_s = HOP_LENGTH / float(sr)
    values = _resample_curve_to_grid(_normalize_curve(rms_raw.tolist()), src_step_s, duration_ms)
    onset_curve = _resample_curve_to_grid(_normalize_curve(onset_env.tolist()), src_step_s, duration_ms)
    low_curve = _resample_curve_to_grid(_normalize_curve(low_raw.tolist()), src_step_s, duration_ms)
    mid_curve = _resample_curve_to_grid(_normalize_curve(mid_raw.tolist()), src_step_s, duration_ms)
    high_curve = _resample_curve_to_grid(_normalize_curve(high_raw.tolist()), src_step_s, duration_ms)

    return {
        "backend": "librosa",
        "backend_version": getattr(librosa, "__version__", "unknown"),
        "bpm": round(float(bpm_value), 3),
        "bpm_confidence": round(float(bpm_confidence), 4),
        "beat_times_ms": beat_times_ms,
        "beat_strengths": beat_strengths,
        "energy_values": values,
        "onset_strength": onset_curve,
        "band_energy": {"low": low_curve, "mid": mid_curve, "high": high_curve},
    }


def _analyze_with_stdlib_fallback(
    wav_path: Path,
    duration_ms: int,
    *,
    bpm_hint: float | None = None,
) -> dict[str, Any]:
    """Pure-stdlib fallback using avs.rhythm pulse detection when librosa is absent."""
    raw_8k = rhythm._decode(wav_path)
    levels = rhythm._envelope(raw_8k)
    treble = rhythm._envelope(raw_8k, treble=True)
    hits = rhythm._onsets(levels)
    requested = bpm_hint if (bpm_hint is not None and 60.0 <= bpm_hint <= 200.0) else None
    tempo, confidence, beat_ticks = rhythm._pulse(hits, requested)
    if not beat_ticks and levels and max(levels) >= 0.005:
        layered = rhythm._layered_pulse(raw_8k, levels, hits, requested)
        if layered:
            tempo, confidence, beat_ticks = layered

    bpm_value = float(tempo) if tempo is not None else float(bpm_hint or 120.0)
    bpm_value = max(20.0, min(300.0, bpm_value))
    bpm_confidence = max(0.0, min(1.0, float(confidence)))

    norm_levels = _normalize_curve(levels)
    norm_treble = _normalize_curve(treble)
    # Approximate onset strength from positive first differences of RMS envelope
    onset_raw = [0.0] + [max(0.0, levels[i] - levels[i - 1]) for i in range(1, len(levels))]
    norm_onset = _normalize_curve(onset_raw)

    # Low band proxy: smoothed RMS minus treble
    low_raw = [max(0.0, lv - 0.5 * tr) for lv, tr in zip(levels, treble, strict=True)]
    mid_raw = [0.5 * (lv + tr) for lv, tr in zip(levels, treble, strict=True)]
    norm_low = _normalize_curve(low_raw)
    norm_mid = _normalize_curve(mid_raw)

    beat_times_ms: list[int] = []
    beat_strengths: list[float] = []
    if beat_ticks:
        for tick in beat_ticks:
            t_ms = int(tick * 10)
            if 0 <= t_ms <= duration_ms:
                beat_times_ms.append(t_ms)
                beat_strengths.append(norm_levels[min(tick, len(norm_levels) - 1)])
    else:
        period_ms = 60000.0 / bpm_value
        k = 0
        while True:
            t_ms = round(k * period_ms)
            if t_ms > duration_ms:
                break
            beat_times_ms.append(t_ms)
            idx = min(len(norm_levels) - 1, t_ms // 10)
            beat_strengths.append(norm_levels[idx] if norm_levels else 0.25)
            k += 1

    values = _resample_curve_to_grid(norm_levels, 0.01, duration_ms)
    onset_curve = _resample_curve_to_grid(norm_onset, 0.01, duration_ms)
    low_curve = _resample_curve_to_grid(norm_low, 0.01, duration_ms)
    mid_curve = _resample_curve_to_grid(norm_mid, 0.01, duration_ms)
    high_curve = _resample_curve_to_grid(norm_treble, 0.01, duration_ms)

    return {
        "backend": "avs.rhythm",
        "backend_version": TOOL_VERSION,
        "bpm": round(bpm_value, 3),
        "bpm_confidence": round(bpm_confidence, 4),
        "beat_times_ms": beat_times_ms,
        "beat_strengths": beat_strengths,
        "energy_values": values,
        "onset_strength": onset_curve,
        "band_energy": {"low": low_curve, "mid": mid_curve, "high": high_curve},
    }


def _build_beats_and_downbeats(
    beat_times_ms: list[int],
    beat_strengths: list[float],
    low_curve: list[float],
    fps: int,
    total_frames: int,
    bpm_confidence: float,
    beats_per_bar: int = 4,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Construct beat_event[] and downbeat_event[] with bar-phase alignment."""
    if not beat_times_ms:
        return [], []

    # Choose downbeat phase in 0..beats_per_bar-1 maximizing low-end + onset strength
    phase_scores = [0.0] * beats_per_bar
    for idx, (t_ms, strength) in enumerate(zip(beat_times_ms, beat_strengths, strict=True)):
        c_idx = min(len(low_curve) - 1, max(0, t_ms // ENERGY_STEP_MS))
        low_e = low_curve[c_idx] if low_curve else 0.0
        phase_scores[idx % beats_per_bar] += strength + 1.2 * low_e
    # Tie-break toward phase 0 (first beat = bar 0 beat 1)
    best_phase = 0
    best_score = phase_scores[0]
    for p in range(1, beats_per_bar):
        if phase_scores[p] > best_score * 1.05:
            best_score = phase_scores[p]
            best_phase = p

    beats: list[dict[str, Any]] = []
    downbeats: list[dict[str, Any]] = []
    bar_counter = 0
    for idx, (t_ms, strength) in enumerate(zip(beat_times_ms, beat_strengths, strict=True)):
        shifted = idx - best_phase
        beat_in_bar = (shifted % beats_per_bar) + 1
        is_db = beat_in_bar == 1
        if idx > 0 and is_db:
            bar_counter += 1
        frame = min(total_frames - 1, max(0, round(Fraction(t_ms * fps, 1000))))
        conf = round(max(0.0, min(1.0, 0.5 * bpm_confidence + 0.5 * strength)), 4)
        beats.append(
            {
                "index": idx,
                "time_ms": int(t_ms),
                "frame": int(frame),
                "bar_index": int(bar_counter),
                "beat_in_bar": int(beat_in_bar),
                "is_downbeat": bool(is_db),
                "strength": round(max(0.0, min(1.0, float(strength))), 4),
                "confidence": conf,
            }
        )
        if is_db:
            downbeats.append(
                {
                    "bar_index": int(bar_counter),
                    "beat_index": int(idx),
                    "time_ms": int(t_ms),
                    "frame": int(frame),
                    "confidence": conf,
                }
            )
    return beats, downbeats


def _segment_sections(
    energy_values: list[float],
    downbeats: list[dict[str, Any]],
    duration_ms: int,
    fps: int,
    total_frames: int,
) -> list[dict[str, Any]]:
    """Segment the track into contiguous musical sections with frozen 7-label enum."""
    def _mean_peak(s_ms: int, e_ms: int) -> tuple[float, float]:
        i0 = min(len(energy_values) - 1, max(0, s_ms // ENERGY_STEP_MS))
        i1 = min(len(energy_values), max(i0 + 1, math.ceil(e_ms / ENERGY_STEP_MS)))
        chunk = energy_values[i0:i1]
        if not chunk:
            return 0.0, 0.0
        mean_e = sum(chunk) / len(chunk)
        peak_e = max(chunk)
        return round(min(1.0, max(0.0, mean_e)), 4), round(min(1.0, max(0.0, peak_e)), 4)

    if duration_ms < 4000 or total_frames < 12:
        mean_e, peak_e = _mean_peak(0, duration_ms)
        return [
            {
                "id": "sec_001",
                "label": "verse",
                "start_ms": 0,
                "end_ms": duration_ms,
                "start_frame": 0,
                "end_frame": total_frames,
                "mean_energy": mean_e,
                "peak_energy": peak_e,
                "confidence": 0.7,
            }
        ]

    # Build candidate boundaries aligned to downbeats (or 4s blocks if sparse)
    min_sec_ms = max(2500, min(6000, duration_ms // 6))
    candidates_ms = [0]
    if len(downbeats) >= 4:
        # Take bar-aligned candidate split points spaced at least min_sec_ms apart
        for db in downbeats:
            t_ms = db["time_ms"]
            if t_ms - candidates_ms[-1] >= min_sec_ms and duration_ms - t_ms >= min_sec_ms:
                candidates_ms.append(t_ms)
    else:
        target_n = min(6, max(2, round(duration_ms / 7500)))
        for k in range(1, target_n):
            candidates_ms.append(round(duration_ms * k / target_n))
    candidates_ms.append(duration_ms)

    # Compute per-block mean energy and merge adjacent low-contrast blocks when > 6
    blocks: list[tuple[int, int]] = [
        (candidates_ms[i], candidates_ms[i + 1]) for i in range(len(candidates_ms) - 1)
    ]
    while len(blocks) > 6:
        # Merge the adjacent pair with smallest energy difference
        best_merge = 0
        best_diff = float("inf")
        for i in range(len(blocks) - 1):
            m1, _ = _mean_peak(*blocks[i])
            m2, _ = _mean_peak(*blocks[i + 1])
            diff = abs(m1 - m2)
            if diff < best_diff:
                best_diff = diff
                best_merge = i
        merged = (blocks[best_merge][0], blocks[best_merge + 1][1])
        blocks[best_merge : best_merge + 2] = [merged]

    # Also ensure at least 4 sections for >= 24s tracks if there are energy transitions
    block_stats = [_mean_peak(s, e) for s, e in blocks]
    means = [m for m, _ in block_stats]
    max_mean = max(means) if means else 0.0
    med_mean = sorted(means)[len(means) // 2] if means else 0.0

    labels: list[str] = []
    n = len(blocks)
    for i, (m_e, _) in enumerate(block_stats):
        if n == 1:
            label = "verse"
        elif i == 0:
            label = "intro" if (m_e <= med_mean * 1.05 or n >= 3) else "verse"
        elif i == n - 1:
            label = "outro" if (m_e <= max_mean * 0.92 or n >= 3) else "chorus"
        else:
            next_e = block_stats[i + 1][0] if i + 1 < n else m_e
            prev_e = block_stats[i - 1][0] if i > 0 else m_e
            if max_mean > 0 and m_e >= max_mean * 0.85:
                label = "chorus"
            elif max_mean > 0 and m_e < med_mean * 0.65 and prev_e > m_e * 1.2:
                label = "interlude"
            elif i + 1 < n and next_e >= max_mean * 0.85 and m_e > prev_e and m_e < next_e * 0.92:
                label = "pre_chorus"
            elif "chorus" in labels and i >= n - 2:
                label = "bridge"
            else:
                label = "verse"
        labels.append(label)

    # Convert to contiguous frame ranges [0, total_frames)
    sections: list[dict[str, Any]] = []
    cur_frame = 0
    for idx, ((s_ms, e_ms), (mean_e, peak_e), label) in enumerate(
        zip(blocks, block_stats, labels, strict=True), start=1
    ):
        if idx == len(blocks):
            end_frame = total_frames
            end_ms = duration_ms
        else:
            raw_ef = round(Fraction(e_ms * fps, 1000))
            remaining = len(blocks) - idx
            end_frame = max(cur_frame + 1, min(total_frames - remaining, raw_ef))
            end_ms = max(s_ms + 1, min(duration_ms - remaining, e_ms))
        sections.append(
            {
                "id": f"sec_{idx:03d}",
                "label": label,
                "start_ms": int(s_ms),
                "end_ms": int(end_ms),
                "start_frame": int(cur_frame),
                "end_frame": int(end_frame),
                "mean_energy": mean_e,
                "peak_energy": peak_e,
                "confidence": 0.8,
            }
        )
        cur_frame = end_frame
    return sections


def _detect_language_tag(lines: list[dict[str, Any]]) -> str | None:
    if not lines:
        return None
    joined = " ".join(
        part
        for item in lines
        for part in (item.get("text", ""), item.get("translation") or "")
    )
    has_cjk = bool(_CJK_RE.search(joined))
    has_latin = bool(_LATIN_RE.search(joined))
    if has_cjk and has_latin:
        return "zh-CN+en"
    if has_cjk:
        return "zh-CN"
    if has_latin:
        return "en"
    return None


def _find_section_id(frame: int, sections: list[dict[str, Any]]) -> str | None:
    for sec in sections:
        if sec["start_frame"] <= frame < sec["end_frame"]:
            return sec["id"]
    return sections[-1]["id"] if sections else None


def parse_lrc(
    text: str,
    *,
    duration_ms: int,
    fps: int,
    total_frames: int,
    sections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Parse LRC lyrics with same-timestamp bilingual merging."""
    offset_ms = 0
    raw_entries: list[tuple[int, int, str]] = []
    seq = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_off = _LRC_OFFSET_RE.fullmatch(line)
        if m_off:
            offset_ms = int(m_off.group(1))
            continue
        stamps = list(_LRC_TIME_RE.finditer(line))
        if not stamps:
            if _LRC_META_RE.fullmatch(line):
                continue
            continue
        lyric_text = _LRC_TIME_RE.sub("", line).strip()
        if not lyric_text:
            continue
        for m in stamps:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) * 100
            elif len(frac) == 2:
                ms = int(frac) * 10
            else:
                ms = int(frac[:3])
            t_ms = max(0, (mins * 60 + secs) * 1000 + ms + offset_ms)
            raw_entries.append((t_ms, seq, lyric_text))
            seq += 1

    raw_entries.sort(key=lambda item: (item[0], item[1]))
    # Merge consecutive entries with identical (or <= 20 ms) start_ms as bilingual pair
    merged: list[dict[str, Any]] = []
    for t_ms, _, content in raw_entries:
        if t_ms >= duration_ms:
            continue
        if (
            merged
            and abs(t_ms - merged[-1]["start_ms"]) <= 20
            and merged[-1]["translation"] is None
        ):
            merged[-1]["translation"] = content[:512]
        else:
            merged.append({"start_ms": t_ms, "text": content[:512], "translation": None})

    lines: list[dict[str, Any]] = []
    for idx, item in enumerate(merged, start=1):
        start_ms = item["start_ms"]
        if idx < len(merged):
            next_start = merged[idx]["start_ms"]
            end_ms = min(duration_ms, max(start_ms + 250, next_start))
        else:
            end_ms = min(duration_ms, max(start_ms + 250, min(duration_ms, start_ms + 4000)))
        if end_ms <= start_ms:
            end_ms = start_ms + 1
        start_frame = min(total_frames - 1, max(0, round(Fraction(start_ms * fps, 1000))))
        end_frame = min(total_frames, max(start_frame + 1, round(Fraction(end_ms * fps, 1000))))
        if end_frame <= start_frame:
            continue
        lines.append(
            {
                "index": len(lines) + 1,
                "id": f"lyr_{len(lines) + 1:03d}",
                "start_ms": int(start_ms),
                "end_ms": int(end_ms),
                "start_frame": int(start_frame),
                "end_frame": int(end_frame),
                "text": item["text"],
                "translation": item["translation"],
                "section_id": _find_section_id(start_frame, sections),
            }
        )
    return lines


def parse_srt(
    text: str,
    *,
    duration_ms: int,
    fps: int,
    total_frames: int,
    sections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Parse SRT lyrics with multi-line bilingual splitting."""
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    parsed: list[tuple[int, int, str, str | None]] = []
    for block in blocks:
        rows = [r.strip() for r in block.splitlines() if r.strip()]
        if len(rows) < 2:
            continue
        time_idx = None
        m = None
        for idx, row in enumerate(rows):
            m = _SRT_RANGE_RE.match(row)
            if m:
                time_idx = idx
                break
        if time_idx is None or m is None:
            continue
        sh, sm, ss, sms, eh, em, es, ems = (int(g) for g in m.groups())
        start_ms = ((sh * 3600 + sm * 60 + ss) * 1000) + sms
        end_ms = ((eh * 3600 + em * 60 + es) * 1000) + ems
        if start_ms >= duration_ms:
            continue
        end_ms = min(duration_ms, max(start_ms + 1, end_ms))
        body_rows = [
            _HTML_TAG_RE.sub("", r).strip() for r in rows[time_idx + 1 :]
        ]
        body_rows = [r for r in body_rows if r]
        if not body_rows:
            continue
        primary = body_rows[0][:512]
        translation = " ".join(body_rows[1:])[:512] if len(body_rows) > 1 else None
        parsed.append((start_ms, end_ms, primary, translation))

    parsed.sort(key=lambda item: (item[0], item[1]))
    lines: list[dict[str, Any]] = []
    for start_ms, end_ms, primary, translation in parsed:
        start_frame = min(total_frames - 1, max(0, round(Fraction(start_ms * fps, 1000))))
        end_frame = min(total_frames, max(start_frame + 1, round(Fraction(end_ms * fps, 1000))))
        if end_frame <= start_frame:
            continue
        lines.append(
            {
                "index": len(lines) + 1,
                "id": f"lyr_{len(lines) + 1:03d}",
                "start_ms": int(start_ms),
                "end_ms": int(end_ms),
                "start_frame": int(start_frame),
                "end_frame": int(end_frame),
                "text": primary,
                "translation": translation,
                "section_id": _find_section_id(start_frame, sections),
            }
        )
    return lines


def analyze_music(
    workspace: str | Path,
    audio_relpath: str,
    out_relpath: str,
    *,
    lyrics_relpath: str | None = None,
    normalized_relpath: str | None = None,
    fps: int = 24,
    bpm_hint: float | None = None,
    prefer_librosa: bool = True,
) -> dict[str, Any]:
    """Normalize local audio to 48 kHz WAV and emit frozen ``music_timeline.v1`` JSON."""
    if type(fps) is not int or not (1 <= fps <= 120):
        raise ContractError("fps must be an integer between 1 and 120", code="invalid_fps")
    if bpm_hint is not None and (
        type(bpm_hint) is bool
        or type(bpm_hint) not in (int, float)
        or not math.isfinite(bpm_hint)
        or not (20.0 <= bpm_hint <= 300.0)
    ):
        raise ContractError("bpm_hint must be in [20, 300]", code="invalid_bpm_hint")

    root = validate_workspace_root(workspace)
    audio_path = resolve_workspace_relpath(
        root, audio_relpath, must_exist=True, expect_file=True, extensions=_AUDIO_EXTENSIONS
    )
    out_path = resolve_workspace_relpath(
        root, out_relpath, must_exist=False, expect_file=True, extensions=(".json",)
    )
    norm_rel = normalized_relpath or _default_normalized_relpath(out_relpath)
    norm_path = resolve_workspace_relpath(
        root, norm_rel, must_exist=False, expect_file=True, extensions=(".wav",)
    )

    lyric_path: Path | None = None
    lyric_format = "none"
    lyric_sha: str | None = None
    if lyrics_relpath is not None:
        lyric_path = resolve_workspace_relpath(
            root, lyrics_relpath, must_exist=True, expect_file=True, extensions=_LYRIC_EXTENSIONS
        )
        lyric_format = lyric_path.suffix.lower().lstrip(".")
        lyric_sha = sha256_file(lyric_path)

    source_sha = sha256_file(audio_path)
    norm_info = _normalize_audio_to_48k_wav(audio_path, norm_path)
    loudness = _measure_loudness(norm_path)
    duration_ms = norm_info["duration_ms"]
    total_samples = norm_info["total_samples"]
    total_frames = max(1, math.ceil(Fraction(total_samples * fps, ANALYSIS_SAMPLE_RATE_HZ)))

    analysis: dict[str, Any]
    if prefer_librosa:
        try:
            analysis = _analyze_with_librosa(norm_path, duration_ms, bpm_hint=bpm_hint)
        except ImportError:
            analysis = _analyze_with_stdlib_fallback(norm_path, duration_ms, bpm_hint=bpm_hint)
    else:
        analysis = _analyze_with_stdlib_fallback(norm_path, duration_ms, bpm_hint=bpm_hint)

    beats, downbeats = _build_beats_and_downbeats(
        analysis["beat_times_ms"],
        analysis["beat_strengths"],
        analysis["band_energy"]["low"],
        fps,
        total_frames,
        analysis["bpm_confidence"],
    )
    sections = _segment_sections(
        analysis["energy_values"], downbeats, duration_ms, fps, total_frames
    )

    lyric_lines: list[dict[str, Any]] = []
    if lyric_path is not None:
        raw_text = lyric_path.read_bytes().decode("utf-8-sig")
        if lyric_format == "lrc":
            lyric_lines = parse_lrc(
                raw_text,
                duration_ms=duration_ms,
                fps=fps,
                total_frames=total_frames,
                sections=sections,
            )
        else:
            lyric_lines = parse_srt(
                raw_text,
                duration_ms=duration_ms,
                fps=fps,
                total_frames=total_frames,
                sections=sections,
            )

    config = {
        "analysis_sample_rate_hz": ANALYSIS_SAMPLE_RATE_HZ,
        "hop_length": HOP_LENGTH,
        "hop_ms": HOP_MS,
        "frame_length": FRAME_LENGTH,
        "bpm_hint": None if bpm_hint is None else float(bpm_hint),
        "deterministic_seed": DETERMINISTIC_SEED,
    }
    config_fingerprint = hashlib.sha256(
        json.dumps(
            {"tool": TOOL_NAME, "backend": analysis["backend"], "config": config},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    timeline: dict[str, Any] = {
        "schema_version": MUSIC_TIMELINE_SCHEMA_VERSION,
        "generator": {
            "tool": TOOL_NAME,
            "tool_version": TOOL_VERSION,
            "backend": analysis["backend"],
            "backend_version": str(analysis["backend_version"]),
            "generated_at": utc_now_iso(),
            "config_fingerprint": config_fingerprint,
            "config": config,
        },
        "audio": {
            "source_id": _sanitize_source_id(audio_relpath),
            "source_relpath": audio_relpath,
            "source_sha256": source_sha,
            "normalized_relpath": norm_rel,
            "normalized_sha256": norm_info["normalized_sha256"],
            "sample_rate_hz": ANALYSIS_SAMPLE_RATE_HZ,
            "channels": norm_info["channels"],
            "total_samples": total_samples,
            "duration_ms": duration_ms,
            "loudness": loudness,
        },
        "timing": {
            "fps": fps,
            "total_frames": total_frames,
            "bpm": analysis["bpm"],
            "bpm_confidence": analysis["bpm_confidence"],
            "first_beat_ms": beats[0]["time_ms"] if beats else None,
            "time_signature": {"numerator": 4, "denominator": 4},
            "tempo_map": [
                {
                    "start_ms": 0,
                    "end_ms": duration_ms,
                    "start_frame": 0,
                    "end_frame": total_frames,
                    "bpm": analysis["bpm"],
                    "confidence": analysis["bpm_confidence"],
                }
            ],
        },
        "beats": beats,
        "downbeats": downbeats,
        "energy_curve": {
            "step_ms": ENERGY_STEP_MS,
            "normalization": "percentile99_0_1",
            "values": analysis["energy_values"],
            "onset_strength": analysis["onset_strength"],
            "band_energy": analysis["band_energy"],
        },
        "sections": sections,
        "lyrics": {
            "aligned_audio_sha256": norm_info["normalized_sha256"],
            "source_format": lyric_format,
            "source_relpath": lyrics_relpath,
            "source_sha256": lyric_sha,
            "language": _detect_language_tag(lyric_lines),
            "lines": lyric_lines,
        },
    }

    check = validate_music_timeline(timeline)
    if not check["ok"]:
        raise ContractError(
            "generated music_timeline.v1 failed validation: " + "; ".join(check["errors"]),
            code="timeline_validation_failed",
            errors=check["errors"],
        )

    atomic_write_json(out_path, timeline)
    return timeline
