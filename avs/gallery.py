"""Build the AVS motion gallery without a web service or browser runtime."""
import argparse
import hashlib
import html
import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .art import CATALOG, draw
from .media import _run


def _study(key, folder, frames):
    def sample(index):
        image = draw(key, index / frames)
        if image.size != (640, 360) or image.mode != "RGB":
            raise ValueError(f"{key}: expected 640x360 RGB")
        return image

    pos = round(frames * .42)
    expected = sample(pos).tobytes()
    cover = folder / (key + ".jpg")
    video = folder / (key + ".mp4")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        raw = Path(tmp) / "frames.rgb"
        with raw.open("xb") as stream:
            for i in range(frames):
                image = sample(i)
                if i == pos:
                    if image.tobytes() != expected:
                        raise ValueError(f"{key}: inconsistent seeking")
                    image.save(cover, quality=93)
                stream.write(image.tobytes())
        if sample(pos).tobytes() != expected:
            raise ValueError(f"{key}: state leaked across draws")
        _run("ffmpeg", "-nostdin", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", "640x360", "-r", "24", "-i", raw, "-an", "-c:v", "libx264",
             "-threads", "2", "-crf", "16", "-pix_fmt", "yuv420p", "-movflags", "+faststart", video)
    return dict(CATALOG[key], frames=frames, sample=pos,
                rgb_sha256=hashlib.sha256(expected).hexdigest(),
                sha256=hashlib.sha256(video.read_bytes()).hexdigest())


def _publish(stage, items):
    from PIL import Image

    doc = {"version": 1, "width": 640, "height": 360, "fps": 24,
           "assets": {}, "shots": []}
    cards = []
    for num, row in enumerate(items, 1):
        key = row["id"]
        doc["assets"][key] = {"kind": "video", "path": key + ".mp4"}
        doc["shots"].append({"id": key, "asset": key, "frames": row["frames"]})
        title, hint, use = (html.escape(row[k]) for k in ("title", "hint", "use"))
        kind = "动效" if row["family"] == "recipes" else "风格"
        cards.append(f'<article data-kind="{kind}"><video muted loop playsinline controls preload="none" '
                     f'poster="{key}.jpg" src="{key}.mp4"></video><span>{num:02d}</span>'
                     f'<h2>{title}</h2><p>{hint} · {use}</p><code>{key}</code></article>')
    template = Path(__file__).with_name("art").joinpath("gallery.html").read_text("utf-8")
    (stage / "index.html").write_text(template.replace("<!--cards-->", "".join(cards)), "utf-8")
    (stage / "catalog.json").write_text(json.dumps(items, ensure_ascii=False, indent=2), "utf-8")
    (stage / "project.json").write_text(json.dumps(doc, indent=2), "utf-8")
    if len(items) == 3:
        compare = Image.new("RGB", (1936, 360), "#111319")
        for index, item in enumerate(items):
            with Image.open(stage / (item["id"] + ".jpg")) as cover:
                compare.paste(cover, (index * 648, 0))
        compare.save(stage / "compare.jpg", quality=95)
    playlist = stage / "list.txt"
    # ffconcat otherwise accumulates each container's millisecond rounding.
    frames = start_us = 0
    with playlist.open("x", encoding="ascii") as listing:
        for item in items:
            frames += item["frames"]
            end_us = round(frames * 1_000_000 / doc["fps"])
            listing.write(f"file '{item['id']}.mp4'\nduration {end_us - start_us}us\n")
            start_us = end_us
    _run("ffmpeg", "-nostdin", "-n", "-f", "concat", "-safe", "1", "-i", playlist,
         "-c", "copy", "-movflags", "+faststart", stage / "reel.mp4")
    playlist.unlink()


def gallery(output, keys=(), *, frames=48, jobs=2):
    output = Path(output)
    keys = list(keys or CATALOG)
    if os.path.lexists(output) or not 12 <= frames <= 240 or not 1 <= jobs <= 4:
        raise ValueError("choose a new directory, 12..240 frames and 1..4 workers")
    if len(keys) != len(set(keys)) or any(k not in CATALOG for k in keys):
        raise ValueError("choose distinct catalog ids")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent.resolve()) as tmp:
        stage = Path(tmp) / "gallery"
        stage.mkdir()
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            items = list(pool.map(lambda key: _study(key, stage, frames), keys))
        _publish(stage, items)
        if os.path.lexists(output):
            raise FileExistsError(output)
        stage.rename(output)
    return {"count": len(items), "frames": frames * len(items), "directory": str(output)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--only", nargs="+", choices=CATALOG)
    parser.add_argument("--frames", type=int, default=48)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    print(json.dumps(gallery(args.output, args.only, frames=args.frames, jobs=args.jobs)))
