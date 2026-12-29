"""Import a finished local MP4 as a contiguous, editable AVS v1 timeline."""

import argparse
import json
import math
import re
import shutil
import subprocess
import wave
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from . import media
from .cache import file_hash, new_project
from .project import _number, plan

_MOV = ("-protocol_whitelist", "file", "-f", "mov")
_MAP = ("-map", "0:v:0", "-map", "0:a:0?", "-c", "copy")


def _decode(path, video, audio, fps):
    """Check presentation timestamps in decoded order, including reordered B-frames."""
    data = media._run(
        "ffprobe", *_MOV, "-show_frames", "-show_entries",
        "frame=media_type,pts,width,height,pix_fmt,sample_aspect_ratio,nb_samples,channels:"
        "frame_side_data=", "-of", "compact=p=0", path,
    )
    clock = Fraction(video["time_base"])
    frames = samples = 0
    for line in data.splitlines():
        if not line:
            continue
        row = dict(item.split("=", 1) for item in line.decode("ascii").split("|") if item)
        if row["media_type"] == "video":
            if (int(row["pts"]) * clock * fps != frames
                    or int(row["width"]) != video["width"] or int(row["height"]) != video["height"]
                    or row["pix_fmt"] != "yuv420p"
                    or row.get("sample_aspect_ratio") not in (None, "N/A", "1:1")):
                raise ValueError(f"unexpected format or non-CFR timestamp at frame {frames}")
            frames += 1
        elif row["media_type"] == "audio" and audio:
            if (int(row["pts"]) != samples or int(row["channels"]) != 2
                    or int(row["nb_samples"]) <= 0):
                raise ValueError(f"unexpected audio format or gap at sample {samples}")
            samples += int(row["nb_samples"])
        else:
            raise ValueError("unexpected decoded track")
    if (frames != int(video["nb_frames"]) or not frames
            or video["duration_ts"] * clock * fps != frames):
        raise ValueError("unexpected decoded video length")
    if audio:
        # Older decoders expose up to one final AAC block of encoder padding.
        needed = Fraction(frames * 48000, fps)
        if (not math.floor(needed) <= audio["duration_ts"] <= needed + 1024
                or not math.floor(needed) <= samples <= audio["duration_ts"] + 1024):
            raise ValueError("unexpected decoded audio length")
    return frames, samples


def _inspect(path):
    info = json.loads(media._run(
        "ffprobe", *_MOV, "-show_streams", "-show_data_hash", "sha256",
        "-show_entries", "format_tags=major_brand", "-of", "json", path,
    ))
    streams = sorted(info["streams"], key=lambda s: s["codec_type"] != "video")
    codecs = [s.get("codec_name") for s in streams]
    brand = info.get("format", {}).get("tags", {}).get("major_brand", "")
    if (not brand or brand.strip() == "qt" or codecs not in (["h264"], ["h264", "aac"])
            or any(s.get("start_pts") != 0 for s in streams)):
        raise ValueError("expected a zero-based H.264 MP4 with optional AAC and no other tracks")
    video = streams[0]
    audio = streams[1] if len(streams) == 2 else None
    rate = Fraction(video["avg_frame_rate"])
    if (rate.denominator != 1 or Fraction(video["r_frame_rate"]) != rate
            or video["pix_fmt"] != "yuv420p" or video["disposition"]["attached_pic"]
            or video.get("sample_aspect_ratio") not in (None, "1:1")
            or any(s.get("side_data_type") == "Display Matrix"
                   for s in video.get("side_data_list", []))):
        raise ValueError("expected integer CFR, square pixels and unrotated 8-bit 4:2:0 video")
    fps = _number(int(rate), 1, 120, "fps")
    _number(int(video["nb_frames"]), 1, fps * 1800, "frames")
    if audio and (audio["sample_rate"] != "48000" or audio["channels"] != 2
                  or Fraction(audio["time_base"]) != Fraction(1, 48000)):
        raise ValueError("expected stereo 48 kHz AAC")
    frames, samples = _decode(path, video, audio, fps)
    # Stream copy hashes the compressed packet payloads, independently per track.
    # Codec initialization data (SPS/PPS and AAC configuration) is stored separately.
    raw_hashes = media._run("ffmpeg", "-nostdin", "-xerror", *_MOV, "-i", path, *_MAP,
                            "-f", "streamhash", "-hash", "sha256", "-")
    hashes = _parse_stream_hashes(raw_hashes, len(streams))
    spec = {"width": video["width"], "height": video["height"], "fps": fps}
    clock = (audio["duration_ts"], samples) if audio else None
    return spec, frames, clock, hashes, [s["extradata_hash"] for s in streams]


def _parse_stream_hashes(raw: bytes, stream_count: int) -> list[bytes]:
    """Parse FFmpeg streamhash output across format_version 1 and 2 (FFmpeg 9.1+)."""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    expected_kinds = "va"[:stream_count]
    if len(lines) == stream_count and all(
        re.fullmatch(f"{i},{kind},SHA256=[0-9a-f]{{64}}".encode(), line)
        for i, (kind, line) in enumerate(zip(expected_kinds, lines, strict=True))
    ):
        return lines
    # Format version 2 uses '#' metadata headers followed by '<stream#>, <size>, <hex>'.
    version = None
    hash_alg = None
    media_types: dict[int, str] = {}
    data_lines: list[bytes] = []
    for line in lines:
        if line.startswith(b"#"):
            if m := re.fullmatch(rb"#version:\s*(\d+)", line):
                version = int(m.group(1))
            elif m := re.fullmatch(rb"#hash:\s*([A-Za-z0-9_-]+)", line):
                hash_alg = m.group(1).decode("ascii").upper()
            elif m := re.fullmatch(rb"#media_type\s+(\d+):\s*([a-z]+)", line):
                media_types[int(m.group(1))] = m.group(2).decode("ascii")
        else:
            data_lines.append(line)
    expected_types = ("video", "audio")[:stream_count]
    if (
        version == 2
        and hash_alg == "SHA256"
        and len(data_lines) == stream_count
        and all(media_types.get(i) == expected_types[i] for i in range(stream_count))
    ):
        normalized: list[bytes] = []
        for i, (kind, line) in enumerate(zip(expected_kinds, data_lines, strict=True)):
            match = re.fullmatch(rf"{i},\s*\d+,\s*([0-9a-f]{{64}})".encode(), line)
            if not match:
                raise ValueError("missing compressed stream hash")
            normalized.append(f"{i},{kind},SHA256={match.group(1).decode('ascii')}".encode())
        return normalized
    raise ValueError("missing compressed stream hash")


def _soundtrack(source, output, frames, fps):
    needed = Fraction(frames * 48000, fps)
    length = math.ceil(needed)
    # A fractional sample at the final frame boundary may need one extra PCM sample.
    pad = "apad=pad_len=1," if needed != length else ""
    media._run("ffmpeg", "-nostdin", "-n", "-xerror", *_MOV, "-i", source, "-map", "0:a:0",
               "-af", f"{pad}atrim=end_sample={length}", "-c:a", "pcm_s16le",
               "-map_metadata", "-1", output)
    with wave.open(str(output), "rb") as sound:
        if sound.getparams()[:4] != (2, 2, 48000, length):
            raise ValueError("unexpected PCM format or duration")
        sound.setpos(length - 1)
        if len(sound.readframes(1)) != 4:
            raise ValueError("truncated PCM soundtrack")


def prepare(master: Path, directory: Path, *, starts=(0,)) -> tuple[Path, Path]:
    """Create a project and verified stream-copy preview in a fresh directory."""
    master, directory = Path(master), Path(directory)
    if master.suffix.lower() != ".mp4" or not master.is_file():
        raise ValueError("expected a local MP4 file")
    directory.parent.resolve(strict=True)
    if not isinstance(starts, (tuple, list)) or not 1 <= len(starts) <= 128:
        raise ValueError("expected 1..128 shot starts")
    starts = tuple(starts)
    if (any(type(n) is not int for n in starts) or starts[0] != 0
            or any(a >= b for a, b in pairwise(starts))):
        raise ValueError("expected 1..128 strictly increasing frame starts beginning at zero")
    # No build cache. Use the source itself as the protected path for new_project.
    with new_project(directory, master) as stage:
        source, edit, preview = stage / "master.mp4", stage / "project.json", stage / "preview.mp4"
        digest = file_hash(master)
        shutil.copyfile(master, source)
        try:
            identity = _inspect(source)
        except (KeyError, ZeroDivisionError) as exc:
            raise ValueError("missing or invalid MP4 stream metadata") from exc
        spec, frames, audio = identity[:3]
        if starts[-1] >= frames:
            raise ValueError("shot starts must be inside the video")
        assets = {"master": {"kind": "video", "path": source.name}}
        shots = [{"id": f"shot-{i:03}", "asset": "master", "in_frame": start, "frames": end - start}
                 for i, (start, end) in enumerate(pairwise([*starts, frames]), 1)]
        project = {"version": 1, **spec, "assets": assets, "shots": shots}
        if audio:
            _soundtrack(source, stage / "mix.wav", frames, spec["fps"])
            assets["mix"] = {"kind": "audio", "path": "mix.wav"}
            project["audio"] = "mix"
        content = (json.dumps(project, indent=2) + "\n").encode()
        edit.write_bytes(content)
        doc = plan(edit)
        hashes = media._hashes(media._sources(edit, doc))
        if hashes["master"] != digest or edit.read_bytes() != content:
            raise ValueError("source or project changed during import")
        # Some MOV readers expose the edit-list duration rounded to milliseconds,
        # even when the final AAC packet ends a few samples later. Preserve that
        # clock when exact, and use sample precision for fractional milliseconds.
        timescale = 1000 if audio and audio[0] % 48 == 0 else 48000
        media._run("ffmpeg", "-nostdin", "-n", "-xerror", *_MOV, "-i", source, *_MAP,
                   "-map_metadata", "-1", "-map_chapters", "-1", "-movie_timescale", str(timescale),
                   "-metadata", "comment=" + media._stamp(doc, hashes),
                   "-movflags", "+faststart", preview)
        if _inspect(preview) != identity:
            raise ValueError("preview streams differ from the master")
        receipt = media.verify(edit, preview)
        if (receipt["assets"] != hashes or file_hash(master) != digest
                or edit.read_bytes() != content):
            raise ValueError("source or project changed during import")
    return directory / edit.name, directory / preview.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("master", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--starts", type=int, nargs="+", default=(0,))
    args = parser.parse_args()
    try:
        edit, preview = prepare(args.master, args.directory, starts=args.starts)
        print(json.dumps({"project": str(edit), "preview": str(preview)}))
    except (OSError, ValueError, subprocess.SubprocessError, wave.Error, EOFError,
            KeyError, ZeroDivisionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
