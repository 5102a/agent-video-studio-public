"""Local-only demux, presentation timestamps and metering."""

import itertools
import json
import math
import subprocess
import tempfile
from fractions import Fraction
from threading import Timer

from .mv_eval_contracts import MV_RASTERS
from .mv_eval_l0 import loudness

# Only single-file demuxers. Never hand an untrusted playlist to a player.
INPUT = [
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    "mov,mp4,m4a,3gp,3g2,mj2,wav,flac,mp3,matroska,webm,avi",
    "-threads",
    "1",
]


def run(cmd):
    return subprocess.run(
        cmd, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=300
    ).stdout


def probe(path):
    return json.loads(
        run(
            [
                "ffprobe",
                "-v",
                "error",
                *INPUT,
                "-show_streams",
                "-show_format",
                "-show_packets",
                "-show_frames",
                "-of",
                "json",
                str(path),
            ]
        )
    )


def ffmpeg(path):
    return [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-filter_threads",
        "1",
        *INPUT,
        "-noautorotate",
        "-i",
        str(path),
    ]


def decode(path):
    run([*ffmpeg(path), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])


def tracks(info, kind):
    return [x for x in info["streams"] if x["codec_type"] == kind]


def entries(info, stream, kind):
    records = info.get("packets_and_frames", info.get(kind + "s", []))
    return [
        x for x in records if x.get("type", kind) == kind and x["stream_index"] == stream["index"]
    ]


def pts_list(info, stream):
    base = Fraction(stream["time_base"])
    frames = entries(info, stream, "frame")
    if any("pts" not in x for x in frames):
        return []
    return [int(x["pts"]) * base for x in frames]


def seconds(stream):
    if "duration_ts" in stream:
        return int(stream["duration_ts"]) * Fraction(stream["time_base"])
    return Fraction(stream.get("duration", "0"))


def inspect(log, info, digest, fps):
    videos = tracks(info, "video")
    audios = tracks(info, "audio")
    v, a = videos[0], audios[0]
    fmt = info["format"]
    brand = fmt.get("tags", {}).get("major_brand", "").strip().lower()
    is_mp4 = "mp4" in fmt["format_name"].split(",") and brand.startswith(
        ("iso", "mp4", "avc", "dash", "msnv")
    )
    dv, da = seconds(v), seconds(a)
    target = Fraction(log.duration, 1000)
    tick = Fraction(v["time_base"])
    frames = entries(info, v, "frame")
    pts = pts_list(info, v)
    errors = [abs((t - pts[0] - Fraction(i, fps)) / tick) for i, t in enumerate(pts)]
    cfr = bool(pts) and all(b > a for a, b in itertools.pairwise(pts)) and max(errors) <= 1
    cfr = cfr and v.get("avg_frame_rate") == f"{fps}/1"
    delta = max(abs(da - dv), abs(dv - target), abs(da - target))
    vr = sum(int(x["size"]) * 8 for x in entries(info, v, "packet")) / dv if dv else 0
    ar = sum(int(x["size"]) * 8 for x in entries(info, a, "packet")) / da if da else 0
    raster = v.get("width"), v.get("height")
    width, height = raster if raster in MV_RASTERS else MV_RASTERS[0]
    spec = {
        "codec_name": "h264",
        "profile": "High",
        "width": width,
        "height": height,
        "sample_aspect_ratio": "1:1",
        "field_order": "progressive",
        "pix_fmt": "yuv420p",
        "color_range": "tv",
        "color_primaries": "bt709",
        "color_transfer": "bt709",
        "color_space": "bt709",
    }
    wrong = [k for k, value in spec.items() if v.get(k) != value]
    if any(
        x.get("interlaced_frame")
        or any(
            k in x and x[k] != spec[k]
            for k in (
                "width",
                "height",
                "color_primaries",
                "color_transfer",
                "color_space",
                "pix_fmt",
                "color_range",
            )
        )
        for x in frames
    ):
        wrong.append("frame format")
    audio_spec = (
        len(audios) == 1
        and a["codec_name"] == "aac"
        and a.get("profile") == "LC"
        and int(a["sample_rate"]) == 48000
        and a["channels"] == 2
    )
    for bad, code, value, limit, unit in [
        (not is_mp4, "E_CONTAINER", brand or "unknown", "mp4", "brand"),
        (
            len(videos) != 1 or wrong,
            "E_VIDEO_SPEC",
            ",".join(wrong) or "stream count",
            "single High 1080p SDR",
            "video",
        ),
        (not cfr, "E_VFR", max(errors, default=0), 1, "tick"),
        (vr < 8000000 or ar < 192000, "E_RATE", f"{int(vr)}/{int(ar)}", "8000000/192000", "bps"),
        (not audio_spec, "E_AUDIO_SPEC", a["codec_name"], "one AAC-LC 48 kHz stereo", "audio"),
        (
            delta > 1 / Fraction(fps) or len(pts) != round(target * fps),
            "E_DURATION",
            len(pts),
            round(target * fps),
            "frames",
        ),
    ]:
        if bad:
            log.add("G08", code, value, limit, unit, whole=True)
    log.observed["G08"].update(
        frames=len(pts),
        max_pts_error_ticks=float(max(errors, default=0)),
        duration_delta_ms=float(delta * 1000),
        spec_match="G08" not in log.severe,
        pts_ticks=[int(t / tick) for t in pts],
        duration_s=str(dv),
        audio_duration_s=str(da),
    )
    if not dv or not da:
        return {"sha256": digest, "missing_reason": "no stream duration"}, pts
    video = {
        k: v.get(field, "unknown")
        for k, field in {
            "codec": "codec_name",
            "profile": "profile",
            "width": "width",
            "height": "height",
            "sar": "sample_aspect_ratio",
            "scan": "field_order",
            "fps": "avg_frame_rate",
            "time_base": "time_base",
            "pix_fmt": "pix_fmt",
            "color_range": "color_range",
            "primaries": "color_primaries",
            "transfer": "color_transfer",
            "matrix": "color_space",
        }.items()
    }
    video.update(timing="CFR" if cfr else "VFR", bitrate_bps=int(vr))
    audio = {
        "codec": a["codec_name"],
        "profile": a.get("profile", "unknown"),
        "sample_rate_hz": int(a["sample_rate"]),
        "channels": a["channels"],
        "bitrate_bps": int(ar),
    }
    return {
        "sha256": digest,
        "duration_ms": round(1000 * dv),
        "audio_duration_ms": round(1000 * da),
        "container": "mp4" if is_mp4 else fmt["format_name"],
        "video": video,
        "audio": audio,
    }, pts


def rgb_frames(path, raster=MV_RASTERS[0]):
    import numpy as np

    cmd = [
        *ffmpeg(path),
        "-map",
        "0:v:0",
        "-vf",
        "scale=in_color_matrix=bt709:in_range=tv:out_range=pc",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "-",
    ]
    width, height = raster
    size = width * height * 3
    with (
        tempfile.TemporaryFile() as err,
        subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err) as proc,
    ):
        # A stalled pipe read must also respect the subprocess deadline.
        deadline = Timer(300, proc.kill)
        deadline.start()
        try:
            while data := proc.stdout.read(size):
                if len(data) != size:
                    raise EOFError("truncated RGB frame")
                yield np.frombuffer(data, "u1").reshape(height, width, 3)
            if proc.wait(timeout=300):
                if not deadline.is_alive():
                    raise subprocess.TimeoutExpired(cmd, 300)
                raise subprocess.CalledProcessError(proc.returncode, cmd, stderr=_stderr(err))
        finally:
            deadline.cancel()
            if proc.poll() is None:
                proc.kill()


def _stderr(file):
    file.seek(0)
    return file.read(1024)


def pcm(path):
    import numpy as np

    data = run([*ffmpeg(path), "-map", "0:a:0", "-ac", "2", "-ar", "48000", "-f", "f32le", "-"])
    return np.frombuffer(data, "<f4").reshape(-1, 2).astype(float)


def meter(log, path):
    import numpy as np

    data = run(
        [
            *ffmpeg(path),
            "-map",
            "0:a:0",
            "-af",
            "ebur128=metadata=1:peak=true,ametadata=mode=print:file=-",
            "-f",
            "null",
            "-",
        ]
    )
    windows = []
    for line in data.decode().splitlines():
        if line.startswith("frame:"):
            windows.append({})
        elif line.startswith("lavfi.r128."):
            k, v = line[11:].split("=")
            windows[-1][k] = float(v)
    if not windows:
        log.pending("G07", "meter output missing")
        return
    channels = []
    # ametadata serializes linear true peaks to only three decimals. Resolve the
    # actual peaks on the same 4x libswresample grid, including the final tail.
    raw = run(
        [
            *ffmpeg(path),
            "-map",
            "0:a:0",
            "-ac",
            "2",
            "-af",
            "aresample=192000:osf=dbl",
            "-f",
            "f64le",
            "-",
        ]
    )
    samples = np.frombuffer(raw, "<f8").reshape(-1, 2)
    measured = np.max(np.abs(samples), axis=0, initial=0)
    for key in ("true_peaks_ch0", "true_peaks_ch1"):
        if all(key in w for w in windows):
            rounded = max(w[key] for w in windows)
            peak = float(measured[int(key[-1])])
            if not math.isfinite(rounded) or abs(peak - rounded) > 0.00051:
                log.pending("G07", "true peak cross-check disagrees")
            channels.append(20 * math.log10(peak) if peak > 0 else -math.inf)
    short = [w["S"] for w in windows[29:] if "S" in w]
    if len(short) != len(windows[29:]) or len(windows) < log.duration // 100:
        log.pending("G07", "missing short-term meter values")
    loudness(log, windows[-1].get("I"), short, channels)
