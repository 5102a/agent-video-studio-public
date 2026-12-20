"""Mix six optional local voice recordings into a new, independently editable take."""
import argparse
import shutil
from pathlib import Path

from avs import build, verify
from avs.cache import new_project
from avs.media import _run

# Timings in milliseconds. Offset the pair's question and answer within one shot.
CUES = (1650, 6350, 10900, 15450, 17080, 26000)


def mix(score, dialogue, dest):
    inputs = ["-f", "wav", "-i", score]
    filters = ["[0:a]volume=0.52[bed]"]
    for n, start in enumerate(CUES, 1):
        inputs.extend(["-f", "wav", "-i", dialogue / f"{n:02}.wav"])
        # Gently lift both voices, with a short metallic reflection and a 12% stereo bias.
        pitch = 51200 if n % 2 else 53800
        pan = "0.88*c0|c1=0.74*c0" if n % 2 == 0 else "0.74*c0|c1=0.88*c0"
        filters.append(
            f"[{n}:a]aresample=48000,asetrate={pitch},aresample=48000,"
            "highpass=f=120,acompressor=threshold=0.14:ratio=3:attack=8:release=80:makeup=1.8,"
            f"aecho=0.9:0.94:26:0.18,pan=stereo|c0={pan},adelay={start}:all=1[v{n}]"
        )
    labels = "".join(f"[v{i}]" for i in range(1, 7))
    filters.append(f"[bed]{labels}amix=inputs=7:normalize=0:duration=first,"
                   "alimiter=limit=0.9:level=false:latency=true[mix]")
    _run("ffmpeg", "-nostdin", "-n", "-xerror", *inputs, "-filter_complex", ";".join(filters),
         "-map", "[mix]", "-ar", "48000", "-c:a", "pcm_s16le", dest)


def dub(base, dialogue, output, cache):
    verify(base / "project.json", base / "beacon.mp4")
    with new_project(output, cache) as stage:
        for name in ("project.json", "cast.json", "resolved.json"):
            shutil.copyfile(base / name, stage / name)
        media = stage / "media"
        media.mkdir()
        for name in ("dusk", "find", "reply", "lift", "rise", "dawn"):
            shutil.copyfile(base / "media" / f"{name}.mp4", media / f"{name}.mp4")
        mix(base / "media/music.wav", dialogue, media / "music.wav")
        result = build(stage / "project.json", stage / "beacon.mp4", cache=cache)
    return {**result, "output": str(output / "beacon.mp4")}


if __name__ == "__main__":
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("base", "dialogue", "output", "cache"):
        parser.add_argument(field, type=Path)
    print(json.dumps(dub(**vars(parser.parse_args()))))
