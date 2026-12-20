"""Local recipe for the synthetic Pendulum Wave study. Review the sources and launcher first."""

import argparse
import json
import os
import platform
import shutil
import sys
import wave
from fractions import Fraction
from pathlib import Path

from avs import build, plan
from avs.cache import Cache, file_hash, new_project
from avs.media import _run
from avs.tools import BLENDER, launch, version

HERE = Path(__file__).resolve().parent
SOURCES = {"intro": "intro/index.html", "outro": "outro/index.html",
           "score": "score.py", "hero": "pendulums.py"}
HF = ["--fps", "24", "--quality", "high", "--workers", "1", "--no-browser-gpu", "--strict"]
ENCODE = ["-frames:v", "192", "-an", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p"]


def _check_video(path, count):
    info = json.loads(_run(
        "ffprobe", "-protocol_whitelist", "file", "-f", "mov", "-count_frames",
        "-show_streams", "-of", "json", path,
    ))
    video, = info["streams"]
    if (video["codec_name"] != "h264" or video["pix_fmt"] != "yuv420p"
            or (video["width"], video["height"]) != (1280, 720)
            or Fraction(video["avg_frame_rate"]) != 24
            or video.get("nb_read_frames") != str(count)
            or abs(Fraction(video["duration"]) - Fraction(count, 24)) > Fraction(1, 1000)):
        raise ValueError(f"expected {count} frames of H.264 720p24: {path}")


def _render(name, source, output, hf, blender):
    if name == "score":
        launch([sys.executable, "-I", "-B"], source, output)
        with wave.open(str(output), "rb") as audio:
            if (audio.getparams()[:5] != (2, 2, 48000, 768000, "NONE")
                    or len(audio.readframes(768001)) != 768000 * 4):
                raise ValueError("expected 16 seconds of stereo 48 kHz PCM16")
    elif name == "hero":
        frames = output.parent / "frames"
        launch(blender, "--python", source, "--", frames, timeout=1860)
        _run("ffmpeg", "-nostdin", "-n", "-xerror", "-framerate", "24",
             "-start_number", "1", "-i", frames / "wave_%04d.png", *ENCODE, output)
        _check_video(output, 192)
    else:
        launch(hf, "lint", source.parent)
        launch(hf, "render", source.parent, "--output", output, *HF, timeout=1860)
        _check_video(output, 96)


def _sources(media, cache, agent):
    if agent:
        launcher = [sys.executable, "-I", "-B", agent]
        hf, blender = [*launcher, "hyperframes"], [*launcher, "blender"]
    else:
        hf, blender = ["hyperframes"], ["blender", *BLENDER]
    video = {
        "launcher": file_hash(agent) if agent else "PATH",
        "ffmpeg": _run("ffmpeg", "-version").decode("utf-8", "replace").split()[2],
        "toolchain": os.environ.get("AVS_WAVE_TOOLCHAIN", ""),
    }
    cards = {**video, "hyperframes": version(hf), "args": HF}
    settings = {
        "intro": cards, "outro": cards,
        "hero": {**video, "blender": version(blender), "args": BLENDER, "encode": ENCODE},
        "score": {"python": platform.python_version(), "pcm": [48000, 2, 16]},
    }
    receipts = {}
    for name, relative in SOURCES.items():
        print(f"{name}: checking cache", file=sys.stderr, flush=True)
        source = HERE / relative
        signature = {"recipe": "wave-v1", "name": name, "sha256": file_hash(source),
                     "settings": settings[name]}
        suffix = ".wav" if name == "score" else ".mp4"

        def produce(output, name=name, relative=relative, source=source, signature=signature):
            print(f"{name}: rendering", file=sys.stderr, flush=True)
            snapshot = output.parent / relative
            snapshot.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, snapshot)
            if file_hash(snapshot) != signature["sha256"]:
                raise ValueError(f"source changed: {source}")
            _render(name, snapshot, output, hf, blender)

        artifact = cache.run(signature, suffix, produce)
        target = media / (name + suffix)
        shutil.copyfile(artifact.path, target)
        if file_hash(target) != artifact.digest:
            raise ValueError(f"copy mismatch: {target}")
        receipts[name] = {"key": artifact.key, "state": artifact.state, "sha256": artifact.digest}
        print(f"{name}: {artifact.state}", file=sys.stderr, flush=True)
    return receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--video-agent", type=Path, required=os.name == "nt",
                        help="reviewed VideoAgent video.py launcher")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    output, cache = args.output_dir, args.cache
    if not 1 <= args.jobs <= 4:
        parser.error("jobs must be 1 to 4")
    agent = args.video_agent.resolve(strict=True) if args.video_agent else None
    inputs = [HERE / p for p in ["project.json", *SOURCES.values()]]
    expected = [file_hash(p) for p in inputs]
    with new_project(output, cache) as stage:
        media = stage / "media"
        media.mkdir(parents=True)
        project = stage / "project.json"
        shutil.copyfile(HERE / "project.json", project)
        plan(project)
        sources = _sources(media, Cache(cache), agent)
        receipt = build(project, stage / "wave.mp4", cache=cache, jobs=args.jobs)
        if [file_hash(p) for p in inputs] != expected:
            raise ValueError("wave sources changed during production")
    receipt["output"] = str(output / "wave.mp4")
    print(json.dumps({"sources": sources, "build": receipt}))


if __name__ == "__main__":
    main()
