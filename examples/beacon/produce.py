"""Build the Beacon lighthouse lighting study from local Blender and music sources."""
import argparse
import json
import re
import shutil
import sys
import wave
from fractions import Fraction
from pathlib import Path

from avs import build
from avs.cache import Cache, file_hash, new_project
from avs.cast import resolve_cast
from avs.media import _run
from avs.tools import BLENDER, launch, version

HERE = Path(__file__).resolve().parent
PROJECT = HERE / "project.json"
SCENE = ("scene.py", "actors.py", "look.py", "harbor.py")
ACTIONS = {
    "blackout": {"pip", "moss"}, "discover": {"pip", "spark"},
    "beckon": {"moss"}, "share": {"pip", "moss", "spark"},
    "release": {"spark"}, "celebrate": {"pip", "moss", "spark"},
}
CAMERAS = {"wide", "orange", "jade", "pair", "sky", "crane"}


def breakdown(cast):
    shots = resolve_cast(cast, PROJECT)
    for shot in shots.values():
        assets = shot["assets"]
        action = shot["action"]
        if (action not in ACTIONS or shot["camera"] not in CAMERAS
                or set(assets) != ACTIONS[action] | {"harbor"}
                or (shot["end"]-shot["start"], shot["fps"]) != (120, 24)):
            raise ValueError(f"{shot['id']}: unexpected cast, camera or duration")
        for name, asset in assets.items():
            p = asset["params"]
            kind = {"harbor": "set", "spark": "prop"}.get(name, "character")
            if kind != asset["kind"] or (kind == "set" and p):
                raise ValueError(f"{name}: wrong asset type or properties")
            if kind == "set":
                continue
            if not re.fullmatch("#[a-fA-F0-9]{6}", str(p.get("color", ""))):
                raise ValueError(f"{name}: invalid color")
            if kind == "prop" and set(p) != {"color"}:
                raise ValueError("unexpected prop properties")
            if kind == "character" and (
                set(p) != {"shape", "color", "x", "yaw"}
                or p["shape"] != ("round" if name == "pip" else "square")
                or any(type(p[k]) not in (float, int) or abs(p[k]) > 4 for k in ("x", "yaw"))
            ):
                raise ValueError(f"{name}: invalid rig settings")
    return shots


def _video(blender, spec, output):
    folder = output.parent
    name = spec["id"]
    for source in SCENE:
        shutil.copyfile(HERE / source, folder / source)
    packet = folder / "resolved.json"
    packet.write_text(json.dumps({name: spec}), encoding="utf-8")
    frames = folder / "frames"
    launch(blender, "--python", folder / "scene.py", "--", packet, frames, "render", timeout=420)
    _run("ffmpeg", "-nostdin", "-n", "-xerror", "-framerate", str(spec["fps"]),
         "-start_number", "1", "-i", frames / (name + "_%04d.png"), "-an", "-c:v",
         "libx264", "-crf", "14", "-pix_fmt", "yuv420p", output)
    info = json.loads(_run("ffprobe", "-count_frames", "-show_streams", "-of", "json", output))
    stream, = info["streams"]
    if (stream.get("nb_read_frames") != str(spec["end"]-spec["start"])
            or Fraction(stream["avg_frame_rate"]) != spec["fps"]
            or (stream["width"], stream["height"]) != (spec["width"], spec["height"])):
        raise ValueError(f"incomplete shot: {name}")


def _sound(output):
    launch([sys.executable, "-I", "-B"], HERE / "music.py", output)
    with wave.open(str(output), "rb") as music:
        if (music.getparams()[:5] != (2, 2, 48000, 1440000, "NONE")
                or len(music.readframes(1440000)) != 5760000):
            raise ValueError("incomplete score")


def produce(args):
    shots = breakdown(args.cast)
    agent = args.video_agent
    blender = ([sys.executable, "-I", "-B", agent, "blender"] if agent
               else ["blender", *BLENDER])
    store = Cache(args.cache)
    tools = {"blender": version(blender), "launcher": file_hash(agent) if agent else "PATH",
             "encoder": _run("ffmpeg", "-version").decode("utf-8", "replace")}
    files = [PROJECT, args.cast, *(HERE / name for name in (*SCENE, "music.py"))]
    initial = {f: file_hash(f) for f in files}
    results = {}
    with new_project(args.output, args.cache) as stage:
        media = stage / "media"
        media.mkdir()
        shutil.copyfile(PROJECT, stage / "project.json")
        shutil.copyfile(args.cast, stage / "cast.json")
        packet = stage / "resolved.json"
        packet.write_text(json.dumps(shots, indent=2), encoding="utf-8")
        if args.blends:
            launch(blender, "--python", HERE / "scene.py", "--", packet,
                   stage / "blend", "blend", timeout=420)

        def materialize(key, signature, suffix, render):
            print(f"{key}: starting", file=sys.stderr, flush=True)

            def checked(output):
                render(output)
                if any(file_hash(f) != digest for f, digest in initial.items()):
                    raise ValueError("sources changed during production")

            artifact = store.run(signature, suffix, checked)
            target = media / (key + suffix)
            shutil.copyfile(artifact.path, target)
            if file_hash(target) != artifact.digest:
                raise ValueError("source copy mismatch")
            results[key] = {"key": artifact.key, "state": artifact.state, "sha256": artifact.digest}
            print(f"{key}: {artifact.state}", file=sys.stderr, flush=True)

        for key, shot in shots.items():
            deps = [p for p in SCENE if p != "actors.py" or {"pip", "moss"} & shot["assets"].keys()]
            signature = {"recipe": "beacon-v1", "tools": tools, "shot": shot,
                         "sources": {p: initial[HERE / p] for p in deps}}
            materialize(key, signature, ".mp4",
                        lambda path, spec=shot: _video(blender, spec, path))
        materialize("music", {"recipe": "beacon-music-v1", "source": initial[HERE / "music.py"],
                              "python": sys.version}, ".wav", _sound)
        receipt = build(stage / "project.json", stage / "beacon.mp4", cache=args.cache, jobs=args.jobs)
        if any(file_hash(f) != digest for f, digest in initial.items()):
            raise ValueError("sources changed during production")
    receipt["output"] = str(args.output / "beacon.mp4")
    return {"sources": results, "build": receipt}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--cast", type=Path, default=HERE / "cast.json")
    parser.add_argument("--video-agent", type=Path)
    parser.add_argument("--blends", action="store_true")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=1)
    print(json.dumps(produce(parser.parse_args())))
