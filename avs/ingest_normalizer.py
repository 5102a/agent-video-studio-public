"""Frame-indexed ingest for verified local MP4 assets in hybrid renders.

Count actual CFR frames before selecting a half-open span. Stream the selected
frames to the RGB compositor. Only shots that rewind need a lossless spool.
"""

from __future__ import annotations

import itertools
import json
import shutil
import subprocess
import tempfile
import threading
import zlib
from collections.abc import Iterator
from contextlib import closing, nullcontext
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from . import media
from .contracts import ContractError


def _input(path: Path) -> list[str]:
    # Force the MOV demuxer, disable external track references and exclude
    # attached pictures. Only the separate 48 kHz master feeds the encoders.
    return [
        "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
        "-err_detect", "explode", "-i", str(path), "-map", "0:V:0", "-an", "-sn", "-dn",
    ]


def _cfr(fps: int) -> str:
    return f"setpts=PTS-STARTPTS,fps=fps={fps}:start_time=0:round=near:eof_action=round"


def count_frames(path: Path, fps: int) -> int:
    """Count after the same timestamp filter used for ingest, including VFR EOF."""
    try:
        progress = media._run(
            "ffmpeg", "-nostdin", "-xerror", *_input(path),
            "-vf", _cfr(fps), "-fps_mode", "passthrough", "-progress", "pipe:1",
            "-nostats", "-f", "null", "-",
        )
        counts = [int(s[6:]) for s in progress.splitlines() if s.startswith(b"frame=")]
        if not counts or counts[-1] < 1 or b"progress=end" not in progress:
            raise ValueError("no complete CFR frames")
        return counts[-1]
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ContractError(
            f"{path.name}: cannot decode video: {exc}", code="prerendered_clip_decode_failed"
        ) from exc


def frame_indices(shot: dict[str, Any], available: int, target_len: int) -> list[int]:
    """Sample at floor(t * speed) using exact decimal ratios, then extend the sequence."""
    start = shot["in_frame"]
    end = available if shot.get("out_frame") is None else shot["out_frame"]
    if not 0 <= start < end <= available:
        raise ContractError(
            f"shot {shot['shot_id']}: [{start}, {end}) outside {available} CFR frames",
            code="prerendered_clip_frame_out_of_bounds",
        )
    speed = Fraction(str(shot["speed"]))
    p, q = speed.numerator, speed.denominator
    length = ((end - start) * q + p - 1) // p
    policy = shot["loop_policy"]
    if policy == "once" and target_len > length:
        raise ContractError(
            f"shot {shot['shot_id']}: once requires {target_len} frames, got {length} after speed",
            code="prerendered_clip_too_short",
        )
    indices = []
    for t in range(target_len):
        if t < length:
            pos = t
        elif policy == "loop":
            pos = t % length
        elif policy == "ping_pong" and length > 1:
            cycle = 2 * (length - 1)
            pos = min(t % cycle, cycle - t % cycle)
        else:  # hold_last or a single-frame ping_pong
            pos = length - 1
        indices.append(start + pos * p // q)
    return indices


def _picture_filters(path: Path, shot: dict[str, Any], width: int, height: int) -> list[str]:
    # dar includes non-square SAR and is evaluated after FFmpeg autorotation.
    # Convert to square pixels before centering. Pad RGB *after* grading to
    # keep the matte black regardless of exposure or contrast.
    cover = shot["fit"] == "cover"
    fit = "max" if cover else "min"
    w = f"max(2,2*round({fit}({width},{height}*dar)/2))"
    h = f"max(2,2*round({fit}({height},{width}/dar)/2))"
    info = json.loads(media._run(
        "ffprobe", "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
        "-select_streams", "V:0", "-show_entries", "stream=color_primaries,color_transfer",
        "-of", "json", str(path),
    ))
    stream = info["streams"][0]
    # scale handles YCbCr matrix/range conversion. Convert tagged SDR primaries
    # and transfer functions as well, assuming BT.709 for unspecified fields.
    cs = "colorspace=all=bt709:format=yuv420p:range=tv:ispace=bt709"
    if stream.get("color_primaries") in (None, "unknown"):
        cs += ":iprimaries=bt709"
    if stream.get("color_transfer") in (None, "unknown"):
        cs += ":itrc=bt709"
    filters = [
        f"scale=w='{w}':h='{h}':out_color_matrix=bt709:out_range=tv",
        "setsar=1", "format=yuv420p", cs,
    ]
    if cover:
        filters.append(f"crop={width}:{height}:(iw-ow)/2:(ih-oh)/2:exact=1")
    grade = shot.get("color_grade", {})
    contrast = float(grade.get("contrast", 1))
    saturation = float(grade.get("saturation", 1))
    if contrast != 1:
        filters.append(f"eq=contrast={contrast}")
    if saturation != 1:
        # hue keeps neutral chroma at 128 even at zero saturation.
        filters.append(f"hue=s={saturation}")
    filters.extend(["scale=in_color_matrix=bt709:out_range=pc", "format=rgb24"])
    gain = 2 ** float(grade.get("exposure_ev", 0))
    tint = grade.get("tint_hex")
    if gain != 1 or tint:
        # A bounded 20% multiplicative tint preserves black. White tint is neutral.
        rgb = bytes.fromhex(tint[1:]) if tint else (255, 255, 255)
        filters.append("lutrgb=" + ":".join(
            f"{channel}=val*{gain * (0.8 + 0.2 * value / 255):.10f}"
            for channel, value in zip("rgb", rgb)
        ))
    if not cover:
        filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black")
    return filters


def _decode(path: Path, filters: list[str], frame_size: int) -> Iterator[bytes]:
    binary = shutil.which("ffmpeg")
    if not binary:
        raise ValueError("ffmpeg missing")
    cmd = [
        binary, "-v", "error", "-nostdin", "-xerror", *_input(path),
        "-vf", ",".join(filters), "-fps_mode", "passthrough",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        timer = threading.Timer(media._active_timeout(), proc.kill)
        timer.daemon = True
        timer.start()
        try:
            assert proc.stdout is not None
            while data := proc.stdout.read(frame_size):
                if len(data) != frame_size:
                    raise ValueError("incomplete RGB frame")
                yield data
            if proc.wait() or err.tell():
                err.seek(0)
                raise ValueError(f"ffmpeg decode failed: {err.read(600).decode('utf-8', 'replace')}")
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()


def clip_frames(
    path: Path, shot: dict[str, Any], indices: list[int], *,
    width: int, height: int, fps: int, temp_dir: Path, budget_bytes: int,
) -> Iterator[np.ndarray]:
    """Yield one RGB frame per planned index without buffering the entire clip."""
    first, last = indices[0], max(indices)
    rewind = any(b < a for a, b in itertools.pairwise(indices))
    try:
        filters = [
            _cfr(fps), f"trim=start_frame={first}:end_frame={last + 1}",
            *_picture_filters(path, shot, width, height),
        ]
        offsets: dict[int, tuple[int, int]] = {}
        pos = 0
        with (
            (tempfile.NamedTemporaryFile(dir=temp_dir) if rewind else nullcontext()) as cache,
            closing(_decode(path, filters, width * height * 3)) as decoded,
        ):
            for index, raw in enumerate(decoded, first):
                if pos == len(indices) or index != indices[pos]:
                    continue
                if cache is not None:
                    packed = zlib.compress(raw, level=1)
                    if cache.tell() + len(packed) > budget_bytes:
                        raise ContractError("clip spool exceeds disk budget", code="disk_budget_exceeded")
                    offsets[index] = cache.tell(), len(packed)
                    cache.write(packed)
                frame = np.frombuffer(raw, np.uint8).reshape(height, width, 3)
                while pos < len(indices) and indices[pos] == index:
                    yield frame
                    pos += 1
            while pos < len(indices):
                index = indices[pos]
                if cache is None or index not in offsets:
                    raise ValueError(f"missing CFR frame {index}")
                offset, size = offsets[index]
                cache.seek(offset)
                raw = zlib.decompress(cache.read(size))
                frame = np.frombuffer(raw, np.uint8).reshape(height, width, 3)
                while pos < len(indices) and indices[pos] == index:
                    yield frame
                    pos += 1
    except ContractError:
        raise
    except (ValueError, OSError, subprocess.SubprocessError, zlib.error, KeyError, IndexError) as exc:
        raise ContractError(
            f"shot {shot['shot_id']}: cannot decode {path.name}: {exc}",
            code="prerendered_clip_decode_failed",
        ) from exc
