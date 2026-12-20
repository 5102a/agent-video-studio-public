"""Offline FFmpeg adapter. Projects select data, never commands or filter expressions."""

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import wave
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from fractions import Fraction
from pathlib import Path

from .project import _longform, plan

SUBPROCESS_TIMEOUT = 300
DEFAULT_TIMEOUT = SUBPROCESS_TIMEOUT
_RUN_TIMEOUT = ContextVar("avs_media_timeout", default=None)
_UNSET = object()
_JOBS_PATCH_LOCK = threading.Lock()
_JOBS_PATCHED = False


def _timeout(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError("timeout must be a positive finite number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("timeout must be a positive finite number")
    return value


def _ensure_jobs_context_propagation():
    """Make jobs.build worker threads inherit only their caller's timeout context."""
    global _JOBS_PATCHED
    if _JOBS_PATCHED:
        return
    with _JOBS_PATCH_LOCK:
        if _JOBS_PATCHED:
            return
        from . import jobs

        base = jobs.ThreadPoolExecutor
        if not getattr(base, "_avs_context_propagating", False):
            class _ContextThreadPoolExecutor(base):
                _avs_context_propagating = True

                def submit(self, fn, /, *args, **kwargs):
                    context = copy_context()
                    return super().submit(context.run, fn, *args, **kwargs)

            jobs.ThreadPoolExecutor = _ContextThreadPoolExecutor
        _JOBS_PATCHED = True


@contextmanager
def _timeout_scope(value):
    """Apply an explicit timeout to the current task without global fallback."""
    value = _timeout(value)
    _ensure_jobs_context_propagation()
    token = _RUN_TIMEOUT.set(value)
    try:
        yield value
    finally:
        _RUN_TIMEOUT.reset(token)


def _active_timeout():
    value = _RUN_TIMEOUT.get()
    return DEFAULT_TIMEOUT if value is None else value


def _run(tool, *args, timeout=_UNSET):
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    binary = shutil.which(tool)
    if not binary:
        raise ValueError(f"{tool} not found on PATH")
    command = [binary, "-v", "error", *args]
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True,
            check=False, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise subprocess.TimeoutExpired(
            command, timeout, output=exc.output, stderr=exc.stderr,
        ) from exc
    if result.returncode or result.stderr:
        raise ValueError(f"{tool}: {result.stderr.decode('utf-8', 'replace')[-1200:]}")
    return result.stdout


def _stamp(doc, hashes):
    data = json.dumps([doc, hashes], sort_keys=True, separators=(",", ":")).encode()
    return "avs-v1:" + hashlib.sha256(data).hexdigest()


def _select_frames(indices):
    """Keep the select expression shallow even at the 128-shot limit."""
    terms = [f"eq(n,{index})" for index in indices]
    if not terms:
        raise ValueError("expected frame indices")
    if len(terms) > 64:
        terms = ["(" + "+".join(terms[i:i + 8]) + ")" for i in range(0, len(terms), 8)]
    return "+".join(terms)


def _clock(frame, fps):
    seconds, ms = divmod(round(Fraction(frame * 1000, fps)), 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes // 60:02}:{minutes % 60:02}:{seconds:02},{ms:03}"


def _captions(doc):
    entries = []
    for shot in doc["shots"]:
        if "caption" in shot:
            start = _clock(shot["start"], doc["fps"])
            end = _clock(shot["end"], doc["fps"])
            entries.append(f"{len(entries)+1}\n{start} --> {end}\n{shot['caption']}\n\n")
    return "".join(entries)


def _sources(project, doc):
    root = project.resolve(strict=True).parent
    keys = {shot["asset"] for shot in doc["shots"] if "asset" in shot}
    if "audio" in doc:
        keys.add(doc["audio"])
    paths = {}
    for key in sorted(keys):
        path = (root / doc["assets"][key]["path"]).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"{key}: expected a regular file inside the project")
        paths[key] = path
    return paths


def _hashes(paths):
    hashes = {}
    for key, path in paths.items():
        with path.open("rb") as stream:
            hashes[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def _check(doc, movie, hashes, timeout=_UNSET):
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    info = json.loads(_run(
        "ffprobe", "-protocol_whitelist", "file", "-f", "mov", "-count_frames",
        "-show_streams", "-show_format", "-of", "json", movie,
        timeout=timeout,
    ))
    streams = info["streams"]
    video = streams[0]
    codecs = ["h264"]
    if "audio" in doc:
        codecs.append("aac")
    captions = _captions(doc)
    if captions:
        codecs.append("mov_text")
    duration = Fraction(doc["frames"], doc["fps"])
    # With zero-based presentation timestamps, duration also checks the end
    # of each stream. AAC priming packets may still have negative timestamps.
    if ([s["codec_name"] for s in streams] != codecs
            or video.get("start_pts") != 0
            or video["width"] != doc["width"] or video["height"] != doc["height"]
            or video["pix_fmt"] != "yuv420p"
            or video.get("nb_read_frames") != str(doc["frames"])
            or Fraction(video["avg_frame_rate"]) != doc["fps"]
            or abs(Fraction(video["duration"]) - duration) > Fraction(1, 1000)):
        raise ValueError("unexpected video format, frame count, timing or tracks")
    if "audio" in doc:
        audio = streams[1]
        if (audio.get("start_pts") != 0 or audio.get("sample_rate") != "48000"
                or not audio.get("nb_read_frames")
                or abs(Fraction(audio["duration"]) - duration) > Fraction(1, 40)):
            raise ValueError("unexpected audio timing or sample rate")
    if captions:
        decoded = _run("ffmpeg", "-nostdin", "-protocol_whitelist", "file", "-f", "mov",
                       "-i", movie, "-map", "0:s:0", "-f", "srt", "-", timeout=timeout)
        if decoded.decode("utf-8").replace("\r\n", "\n").strip() != captions.strip():
            raise ValueError("subtitle text or timing differs from the plan")
    stamp = _stamp(doc, hashes)
    if info["format"].get("tags", {}).get("comment") != stamp:
        raise ValueError("movie does not match this AVS plan")
    return {"frames": doc["frames"], "fps": doc["fps"], "width": doc["width"],
            "height": doc["height"], "codecs": codecs, "plan": stamp, "assets": hashes}


def verify(project: Path, output: Path, *, longform=False) -> dict:
    """Decode the take and check its plan ID, timing and tracks."""
    longform = _longform(longform)
    doc = plan(project, longform=True) if longform else plan(project)
    hashes = _hashes(_sources(Path(project), doc))
    return {**_check(doc, Path(output).resolve(strict=True), hashes), "output": str(output)}


def _check_source_rate(key, path, fps, *, timeout=_UNSET):
    # Each source frame occupies one project frame. Avoid implicit slow/fast motion.
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    metadata = json.loads(_run(
        "ffprobe", "-protocol_whitelist", "file", "-f", "mov", "-threads", "1",
        "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate", "-of", "json", path,
        timeout=timeout,
    ))
    streams = metadata["streams"]
    if not streams or Fraction(streams[0]["avg_frame_rate"]) != fps:
        raise ValueError(f"{key}: source fps must match the project")


def _shot_input(doc, shot, source):
    if "color" in shot:
        size = f"{doc['width']}x{doc['height']}"
        return ["-f", "lavfi", "-i", f"color=c=0x{shot['color'][1:]}:s={size}:r={doc['fps']}"]
    return ["-protocol_whitelist", "file", "-f", "mov", "-threads", "1", "-i", source]


def _shot_filter(doc, shot):
    fps, w, h = doc["fps"], doc["width"], doc["height"]
    length = shot["end"] - shot["start"]
    start = shot.get("in_frame", 0)
    return (
        f"trim=start_frame={start}:end_frame={start+length},"
        f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,"
        f"settb=1/{fps},setpts=N"
    )


def _check_shot(doc, shot, clip, *, timeout=_UNSET):
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    info = json.loads(_run(
        "ffprobe", "-protocol_whitelist", "file", "-f", "matroska", "-threads", "1",
        "-count_frames", "-show_streams", "-of", "json", clip, timeout=timeout,
    ))
    streams = info["streams"]
    if len(streams) != 1:
        raise ValueError(f"{shot['id']}: expected one video track")
    video = streams[0]
    if (video["codec_name"] != "ffv1" or video["pix_fmt"] != "yuv420p"
            or video["width"] != doc["width"] or video["height"] != doc["height"]
            or Fraction(video["avg_frame_rate"]) != doc["fps"]
            or video.get("nb_read_frames") != str(shot["end"] - shot["start"])):
        raise ValueError(f"{shot['id']}: unexpected shot format or frame count")


def _render_shot(doc, shot, source, output, *, timeout=_UNSET):
    """Write a fresh lossless picture-only intermediate and decode it before reuse."""
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    if "asset" in shot:
        _check_source_rate(shot["asset"], source, doc["fps"], timeout=timeout)
    _run("ffmpeg", "-nostdin", "-n", "-xerror", *_shot_input(doc, shot, source),
         "-map", "0:v:0", "-vf", _shot_filter(doc, shot), "-r", str(doc["fps"]),
         "-fps_mode", "cfr", "-c:v", "ffv1", "-pix_fmt", "yuv420p",
         "-map_metadata", "-1", "-map_chapters", "-1", "-f", "matroska", output,
         timeout=timeout)
    _check_shot(doc, shot, output, timeout=timeout)


def _render_segments(doc, shots, source, folder, gop, *, timeout=_UNSET):
    """Split only at FFV1 intra frames. Verify every segment before committing any."""
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    first = shots[0]
    run = {**first, "end": shots[-1]["end"]}
    ends = ",".join(str(s["end"] - first["start"]) for s in shots[:-1])
    _check_source_rate(first["asset"], source, doc["fps"], timeout=timeout)
    pattern = Path(str(folder).replace("%", "%%")) / "%d.mkv"
    _run("ffmpeg", "-nostdin", "-n", "-xerror", *_shot_input(doc, first, source),
         "-map", "0:v:0", "-vf", _shot_filter(doc, run), "-r", str(doc["fps"]),
         "-fps_mode", "cfr", "-c:v", "ffv1", "-g", str(gop), "-pix_fmt", "yuv420p",
         "-map_metadata", "-1", "-map_chapters", "-1", "-f", "segment",
         "-segment_frames", ends, "-segment_format", "matroska", "-reset_timestamps", "1",
         pattern, timeout=timeout)
    stages = [folder / f"{i}.mkv" for i in range(len(shots))]
    for shot, stage in zip(shots, stages, strict=True):
        _check_shot(doc, shot, stage, timeout=timeout)
    return stages


def _picture_runs(shots):
    """Share a decoder only across consecutive frames of the same source."""
    runs = []
    for shot in shots:
        if runs and "asset" in shot and runs[-1].get("asset") == shot["asset"]:
            prev = runs[-1]
            next_frame = prev.get("in_frame", 0) + prev["end"] - prev["start"]
            if next_frame == shot.get("in_frame", 0):
                # The original timeline still supplies captions and the plan stamp.
                runs[-1] = {**prev, "end": shot["end"]}
                continue
        runs.append(shot)
    return runs


def _encode(doc, paths, movie, hashes, *, timeout=_UNSET):
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    for key, path in paths.items():
        if doc["assets"][key]["kind"] == "video":
            _check_source_rate(key, path, doc["fps"], timeout=timeout)

    inputs = []
    filters = []
    for i, shot in enumerate(_picture_runs(doc["shots"])):
        source = paths[shot["asset"]] if "asset" in shot else None
        inputs.extend(_shot_input(doc, shot, source))
        filters.append(f"[{i}:v:0]{_shot_filter(doc, shot)}[shot{i}]")
    _finish(doc, paths, movie, hashes, inputs, filters, timeout=timeout)


def _assemble(doc, clips, paths, movie, hashes, *, timeout=_UNSET):
    """Read each occurrence independently and discard rounded Matroska timestamps."""
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    if len(clips) != len(doc["shots"]):
        raise ValueError("expected one clip per shot")
    if len(clips) > 128 and all(Path(c).parent == movie.parent for c in clips):
        fps = doc["fps"]
        listing = movie.with_suffix(".clips.txt")
        listing.write_text(
            "".join(f"file {Path(clip).name}\n" for clip in clips),
            encoding="ascii",
        )
        try:
            inputs = ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1",
                      "-threads", "1", "-i", listing]
            options = ["-map", "0:v:0", "-vf", f"settb=1/{fps},setpts=N",
                       "-r", str(fps), "-fps_mode", "cfr",
                       "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p"]
            _mux(doc, paths, movie, hashes, inputs, options, 1, timeout=timeout)
        finally:
            listing.unlink(missing_ok=True)
        return
    inputs = []
    filters = []
    for i, clip in enumerate(clips):
        inputs.extend(["-protocol_whitelist", "file", "-f", "matroska",
                       "-threads", "1", "-i", clip])
        filters.append(f"[{i}:v:0]settb=1/{doc['fps']},setpts=N[shot{i}]")
    _finish(doc, paths, movie, hashes, inputs, filters, timeout=timeout)


def _unknown_filter_option(error, option):
    name = option[1:]
    text = str(error)
    return (f"Unrecognized option '{name}'" in text
            or f"Unrecognized option '{option}'" in text
            or f"Option {name} not found" in text)


def _finish(doc, paths, movie, hashes, inputs, filters, *, timeout=_UNSET):
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    fps = doc["fps"]
    count = len(filters)
    labels = "".join(f"[shot{i}]" for i in range(count))
    filters.append(labels + f"concat=n={count}:v=1:a=0,settb=1/{fps},setpts=N[v]")
    graph = ";".join(filters)
    options = ["-map", "[v]", "-r", str(fps), "-fps_mode", "cfr",
               "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p"]
    if len(graph) > 4096:
        script = movie.with_suffix(".filter.txt")
        script.write_text(graph, encoding="utf-8")
        try:
            # FFmpeg 9 removed -filter_complex_script; current builds read the
            # graph with -/filter_complex <file>. Try that first, then fall back
            # to the legacy option for FFmpeg 6/7.
            failure = None
            for option in ("-/filter_complex", "-filter_complex_script"):
                try:
                    _mux(doc, paths, movie, hashes, inputs,
                         [option, script, *options], count, timeout=timeout)
                    return
                except ValueError as exc:
                    if not _unknown_filter_option(exc, option):
                        raise
                    failure = exc
                    movie.unlink(missing_ok=True)
            raise failure
        finally:
            script.unlink(missing_ok=True)
    options = ["-filter_complex", graph, *options]
    _mux(doc, paths, movie, hashes, inputs, options, count, timeout=timeout)


def _mux(doc, paths, movie, hashes, inputs, options, count, *, extra=(), timeout=_UNSET):
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    fps = doc["fps"]
    if "audio" in doc:
        path = paths[doc["audio"]]
        with wave.open(str(path), "rb") as sound:
            rate = sound.getframerate()
            source_samples = Fraction(sound.getnframes() * 48000, rate)
        target_samples = Fraction(doc["frames"] * 48000, fps)
        # A ceil frame budget may end up to one frame after the audio. Fill
        # only that shortfall with digital silence; larger gaps remain invalid.
        shortfall = target_samples - source_samples
        if shortfall > Fraction(48000, fps):
            raise ValueError("soundtrack is shorter than the edit")
        inputs.extend(["-protocol_whitelist", "file", "-f", "wav", "-i", path])
        samples = round(target_samples)
        audio_filter = (f"aresample=48000,apad=whole_len={samples},"
                        f"atrim=end_sample={samples}")
        options.extend(["-map", f"{count}:a:0", "-af", audio_filter,
                        "-c:a", "aac", "-b:a", "192k"])
        count += 1
    captions = _captions(doc)
    if captions:
        srt = movie.with_suffix(".srt")
        srt.write_text(captions, encoding="utf-8")
        inputs.extend(["-f", "srt", "-i", srt])
        options.extend(["-map", f"{count}:s:0", "-c:s", "mov_text"])
    _run("ffmpeg", "-nostdin", "-n", "-xerror", *inputs,
         *options, "-map_metadata", "-1", "-map_chapters", "-1", *extra,
         "-metadata", "comment=" + _stamp(doc, hashes), "-movie_timescale", "48000",
         "-movflags", "+faststart", movie,
         timeout=timeout)


def render(project: Path, output: Path, *, timeout=_UNSET, longform=False) -> dict:
    """Publish one verified take without ever replacing a previous one."""
    timeout = _active_timeout() if timeout is _UNSET else _timeout(timeout)
    longform = _longform(longform)
    project, output = Path(project), Path(output)
    if output.suffix.lower() != ".mp4" or os.path.lexists(output):
        raise ValueError("choose a fresh .mp4 output")
    doc = plan(project, longform=True) if longform else plan(project)
    paths = _sources(project, doc)
    hashes = _hashes(paths)
    with (_timeout_scope(timeout),
          tempfile.TemporaryDirectory(dir=output.parent.resolve()) as folder):
        movie = Path(folder) / "take.mp4"
        _encode(doc, paths, movie, hashes, timeout=timeout)
        receipt = _check(doc, movie, hashes)
        current = plan(project, longform=True) if longform else plan(project)
        if current != doc or _hashes(_sources(project, doc)) != hashes:
            raise ValueError("project or source changed during render")
        os.link(movie, output)
    return {**receipt, "output": str(output)}
