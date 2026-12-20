"""Rebuild the three synthetic plates and AVS edit without a browser."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

from avs.cache import new_project
from avs.media import _run

from .land import H, W
from .scene import CUTS, FPS, IDS, Shot


def project():
    clips = {key: {"kind": "video", "path": f"{key}.mp4"} for key in IDS}
    return {
        "version": 1,
        "width": W,
        "height": H,
        "fps": FPS,
        "markers": {"near": CUTS[1], "home": CUTS[2], "first_light": 289, "title": 351},
        "assets": {**clips, "music": {"kind": "audio", "path": "sound/mix.wav"}},
        "audio": "music",
        "shots": [
            {"id": key, "asset": key, "frames": CUTS[i + 1] - CUTS[i]} for i, key in enumerate(IDS)
        ],
    }


def record(folder, index):
    """Each job owns one plate, reads no previous frames and never overwrites a take."""
    key = IDS[index]
    folder = Path(folder).resolve(strict=True)
    movie = folder / (key + ".mp4")
    if os.path.lexists(movie):
        raise FileExistsError(movie)
    shot = Shot(index)
    first, end = CUTS[index : index + 2]
    sample = [83, 188, 391][index]
    expected = hashlib.sha256(shot.frame(sample).tobytes()).hexdigest()
    with tempfile.TemporaryDirectory(dir=folder) as work:
        raw = Path(work) / "frames.rgb"
        with raw.open("xb") as f:
            for n in range(first, end):
                pixels = shot.frame(n).tobytes()
                if len(pixels) != W * H * 3:
                    raise ValueError(f"Unexpected frame size at {n}")
                if n == sample and hashlib.sha256(pixels).hexdigest() != expected:
                    raise ValueError(f"Non-repeatable artwork at {n}")
                if n % 24 == 0:
                    print(key, n, end, flush=True)
                f.write(pixels)
        if hashlib.sha256(shot.frame(sample).tobytes()).hexdigest() != expected:
            raise ValueError("Out-of-order draw changed the frame")
        temp = Path(work) / movie.name
        _run(
            "ffmpeg",
            "-nostdin",
            "-n",
            "-xerror",
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgb24",
            "-video_size",
            f"{W}x{H}",
            "-framerate",
            str(FPS),
            "-i",
            raw,
            "-an",
            "-vf",
            "scale=out_color_matrix=bt709,format=yuv420p,setsar=1",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-threads",
            "4",
            "-crf",
            "13",
            temp,
        )
        os.link(temp, movie)
    print(key, "checked", sample, expected, flush=True)


def assemble(folder):
    from avs import render, review

    folder = Path(folder)
    path, take = folder / "project.json", folder / "Evening-Crossing.mp4"
    for record_path in (path, take, folder / "review.json"):
        if os.path.lexists(record_path):
            raise FileExistsError(record_path)
    with path.open("x", encoding="utf-8") as f:
        json.dump(project(), f, indent=2)
    render(path, take)
    report = review(path, take)
    with (folder / "review.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--step", choices=[*IDS, "assemble"])
    args = parser.parse_args()
    if args.step == "assemble":
        print(json.dumps(assemble(args.output)))
    elif args.step:
        record(args.output, IDS.index(args.step))
    else:
        import wave

        from .score import render

        with new_project(args.output, args.output.parent / ".dusk-cache") as stage:
            (stage / "sound").mkdir()
            for name, audio in render().items():
                with (
                    (stage / "sound" / (name + ".wav")).open("xb") as f,
                    wave.open(f, "wb") as sink,
                ):
                    sink.setparams((2, 2, 48000, 18 * 48000, "NONE", ""))
                    sink.writeframes(audio.tobytes())
            for i in range(len(IDS)):
                record(stage, i)
            assemble(stage)


if __name__ == "__main__":
    main()
