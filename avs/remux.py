"""Reuse an AVS H.264 track only for edits with identical picture dependencies."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from itertools import islice
from pathlib import Path

from . import media
from .cache import file_hash
from .project import _longform

LIMIT = 12000
LONGFORM_LIMIT = 432000


def _previous(store, runs, final):
    # Journals are hints, never evidence. Reconstruct the complete old cache
    # key using today's ordered shot keys, tools and recipe. Bound directory I/O.
    with os.scandir(runs) as entries:
        for entry in islice(entries, 32):
            if not entry.name.endswith(".jsonl") or not entry.is_file(follow_symlinks=False):
                continue
            try:
                with store.checked(Path(entry.path)).open("rb") as log:
                    plan = json.loads(log.readline(4096))["plan"]
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                continue
            if (isinstance(plan, str) and plan != final["plan"]
                    and re.fullmatch(r"avs-v1:[0-9a-f]{64}", plan)):
                prior = store.lookup({**final, "plan": plan}, ".mp4")
                if prior.state == "hit":
                    return prior, plan
    return None


def _box(file, start, end, name):
    """Find one direct child. Only accept ordinary bounded 32-bit MP4 boxes."""
    while start + 8 <= end:
        file.seek(start)
        header = file.read(8)
        size = int.from_bytes(header[:4], "big")
        if size < 8 or start + size > end:
            break
        if header[4:] == name:
            return start + 8, start + size
        start += size
    raise ValueError("unsupported AVS MP4 layout")


def _header(movie):
    with movie.open("rb") as file:
        start, end = _box(file, 0, movie.stat().st_size, b"moov")
        clock, limit = _box(file, start, end, b"mvhd")
        file.seek(clock)
        head = file.read(24)
        if limit - clock < 24 or len(head) < 24 or head[0] not in (0, 1):
            raise ValueError("unknown movie header")
        offset = 12 if head[0] == 0 else 20
        scale = int.from_bytes(head[offset:offset+4], "big")
        for name in (b"trak", b"mdia", b"minf", b"stbl", b"stsd"):
            start, end = _box(file, start, end, name)
        if not scale or not 114 <= end - start <= 4096:
            raise ValueError("unsupported sample description")
        file.seek(start)
        desc = file.read(end - start)
        if (desc[4:8] != (1).to_bytes(4, "big") or desc[12:16] != b"avc1"
                or int.from_bytes(desc[8:12], "big") != len(desc)-8
                or _box(file, start+94, end, b"btrt") != (end-12, end)):
            raise ValueError("expected one AVC sample entry ending in btrt")
        return scale, desc, end


def _packets(movie):
    # Stream-hash packet boundaries, time base, DTS, PTS, duration, size and SHA-256.
    binary = shutil.which("ffmpeg")
    if not binary:
        raise ValueError("ffmpeg not found on PATH")
    timeout = media._active_timeout()
    command = [
        binary, "-v", "error", "-nostdin", "-xerror", "-copyts",
        "-protocol_whitelist", "file", "-f", "mov", "-i", str(movie),
        "-map", "0:v:0", "-c:v", "copy", "-copytb", "1",
        "-f", "framehash", "-hash", "sha256", "-",
    ]
    digest = hashlib.sha256()
    total_bytes = 0
    timed_out = threading.Event()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=errors, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def expire():
            timed_out.set()
            process.kill()

        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        try:
            while chunk := process.stdout.read(65536):
                digest.update(chunk)
                total_bytes += len(chunk)
            process.stdout.close()
            process.wait()
        finally:
            timer.cancel()
            if process.stdout is not None and not process.stdout.closed:
                process.stdout.close()
            if process.poll() is None:
                process.kill()
                process.wait()
        if timed_out.is_set():
            raise subprocess.TimeoutExpired(command, timeout)
        errors.seek(0)
        stderr = errors.read()
        if process.returncode or stderr:
            detail = stderr.decode("utf-8", "replace")[-1200:]
            raise ValueError(f"ffmpeg: {detail}")
        if not total_bytes:
            raise ValueError("empty packet hash stream")
    return digest.digest()


def _copy(source, old_plan, target, doc, paths, hashes):
    info = json.loads(media._run(
        "ffprobe", "-protocol_whitelist", "file", "-f", "mov", "-show_entries",
        "stream=codec_name:format_tags=comment", "-of", "json", source))
    codecs = ["h264"] + (["aac"] if "audio" in doc else [])
    if media._captions(doc):
        codecs.append("mov_text")
    if ([s["codec_name"] for s in info["streams"]] != codecs
            or info["format"]["tags"]["comment"] != old_plan):
        return False
    scale, desc, _ = _header(source)
    inputs = ["-protocol_whitelist", "file", "-f", "mov", "-i", source]
    options = ["-map", "0:v:0", "-c:v", "copy", "-movie_timescale", str(scale)]
    media._mux(doc, paths, target, hashes, inputs, options, 1,
               extra=["-map_metadata:s:v:0", "0:s:v:0"])
    new_scale, current, end = _header(target)
    if (scale != new_scale or desc[:-4] != current[:-4] or _packets(source) != _packets(target)):
        return False
    # Stream copy can fill in avgBitrate where libx264 CRF left zero.
    # Restore only this field of the verified, otherwise identical video entry.
    if desc[-4:] != current[-4:]:
        if desc[-4:] != bytes(4) or current[-4:] != current[-8:-4]:
            return False
        with target.open("r+b") as file:
            file.seek(end - 4)
            file.write(desc[-4:])
    media._check(doc, target, hashes)
    return True


def reuse_picture(store, runs, final, clips, stage, doc, paths, hashes, *, longform=False):
    """Leave the normal compose path untouched on a miss or incompatible muxer."""
    longform = _longform(longform)
    # Bound the pair of packet reports to a few MiB.
    if doc["frames"] > (LONGFORM_LIMIT if longform else LIMIT):
        return False
    try:
        previous = _previous(store, runs, final)
        if previous is None:
            return False
        prior, old_plan = previous
        distinct = {clip.key: clip for clip in clips}
        if prior.path.stat().st_size > sum(c.path.stat().st_size for c in distinct.values()):
            return False
        with tempfile.TemporaryDirectory(dir=stage.parent) as folder:
            source = Path(folder) / "source.mp4"
            target = Path(folder) / "take.mp4"
            shutil.copyfile(prior.path, source)
            if file_hash(source) != prior.digest:
                return False
            if not _copy(source, old_plan, target, doc, paths, hashes):
                return False
            for clip in distinct.values():
                if file_hash(clip.path) != clip.digest:
                    return False
            target.rename(stage)
            return True
    except (OSError, ValueError, LookupError, TypeError, ZeroDivisionError, subprocess.SubprocessError):
        if stage.exists():
            raise
        return False
