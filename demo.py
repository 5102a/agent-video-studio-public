"""Render the Python scene or a palette timing fixture. No network or model required."""
import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from scene import FPS, HEIGHT, WIDTH, frames

MAX_FRAMES = FPS * 30


def palette(path):
    """One solid color per shot, useful for testing cut positions."""
    with path.open("rb") as source:
        data = source.read(65537)
    if len(data) > 65536:
        raise ValueError("plan exceeds 64 KiB")
    plan = json.loads(data)
    if not isinstance(plan, dict) or set(plan) != {"shots"}:
        raise ValueError("expected a shots object")
    shots = plan["shots"]
    if not isinstance(shots, list) or not shots:
        raise ValueError("expected a nonempty list of shots")
    total = 0
    for shot in shots:
        if not isinstance(shot, dict) or set(shot) != {"color", "frames"}:
            raise ValueError("each shot needs color and frames")
        color, count = shot["color"], shot["frames"]
        if not isinstance(color, str) or not re.fullmatch("#[a-fA-F0-9]{6}", color):
            raise ValueError("expected #RRGGBB")
        if type(count) is not int or count < 1 or total + count > MAX_FRAMES:
            raise ValueError("use positive integer frames and at most 30 seconds total")
        total += count
        pixel = bytes.fromhex(color[1:])
        frame = pixel * (WIDTH * HEIGHT)
        for _ in range(count):
            yield frame


def render(sequence, output):
    if output.suffix.lower() != ".mp4" or os.path.lexists(output):
        raise ValueError("choose a new .mp4 file")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("install ffmpeg with libx264 and add it to PATH")
    # Stage on the destination volume. A hard link publishes only a complete
    # encode and fails if another process claimed the output in the meantime.
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        raw = Path(folder) / "frames.rgb"
        movie = Path(folder) / "preview.mp4"
        count = 0
        with raw.open("wb") as stream:
            for count, frame in enumerate(sequence, start=1):
                if count > MAX_FRAMES or len(frame) != WIDTH * HEIGHT * 3:
                    raise ValueError(f"invalid RGB frame or duration at frame {count}")
                stream.write(frame)
        if not count:
            raise ValueError("the scene produced no frames")
        subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-n", "-f", "rawvideo",
             "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS),
             "-i", str(raw), "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", str(movie)],
            check=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        os.link(movie, output)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, nargs="?", help="optional JSON palette fixture")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        sequence = frames() if args.plan is None else palette(args.plan)
        count = render(sequence, args.output)
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError) as error:
        parser.exit(1, f"render failed — {error}\n")
    print(json.dumps({"frames": count, "fps": FPS, "output": str(args.output)}))


if __name__ == "__main__":
    main()
