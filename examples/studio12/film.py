"""Edit the M6 screenshot tour. Requires Pillow and FFmpeg.

python -B -m examples.studio12.film AVS-Studio.png fresh-directory [--portrait]
Use a caller-provided 3842 x 1890 synthetic or tool capture. Set speech.json
to an installed local voice or local recordings before synthesizing narration.
Place the 12-second narration and score mix at fresh-directory/mix.wav before assembly.
"""

import argparse
import hashlib
import json
import tempfile
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from avs.media import _run

FPS, LENGTH = 24, 96
INK, PAPER, APRICOT = "#101118", "#fff5e7", "#ffac72"
# Bounds in the 1360-wide reference view. The third target is the completed
# render of the synthetic wave study. The adjacent job is a quality check.
TARGETS = ((10, 135, 208, 194), (250, 534, 386, 619), (1135, 316, 1348, 371))
TITLES = ("Select project", "Focus shot", "Review render")
NOTES = ("Project library  /  synthetic study", "Shot sequence  /  01", "Render queue  /  wave study")
CLICKS = (42, 30, 72)


def ease(t, start, end):
    u = min(1, max(0, (t - start) / (end - start)))
    return u * u * (3 - 2 * u)


def interpolate(a, b, u):
    return tuple(x + (y - x) * u for x, y in zip(a, b))


@lru_cache
def font(size):
    return ImageFont.load_default(size=size)


def pointer(picture, x, y, age):
    """Antialias the click ripple and arrow together on a local transparent tile."""
    tile = Image.new("RGBA", (384, 384))
    pen = ImageDraw.Draw(tile)
    if 0 <= age < 16:
        phase = age / 16
        r = 30 + 145 * (1 - (1 - phase) ** 2)
        pen.ellipse((192-r, 192-r, 192+r, 192+r),
                    outline=(255, 200, 140, round(255 * (1-phase))), width=9)
    scale = 3 * (1 - .22 * max(0, 1 - abs(age) / 4))
    points = [(0, 0), (3, 35), (11, 27), (18, 41), (25, 37), (18, 24), (30, 23)]
    path = [(192 + a * scale, 192 + b * scale) for a, b in points]
    pen.polygon(path, PAPER)
    pen.line(path + path[:1], INK, width=6, joint="curve")
    tile = tile.resize((128, 128), Image.Resampling.LANCZOS)
    if age > 5:
        tile.putalpha(tile.getchannel("A").point(lambda p: round(p * (1-ease(age, 5, 18)))))
    picture.paste(tile, (round(x)-64, round(y)-64), tile)


class Tour:
    def __init__(self, screen, portrait):
        if screen.size != (3842, 1890):
            raise ValueError("Expected the 3842 × 1890 M6 AVS-Studio.png capture")
        self.screen = screen.convert("RGB")
        self.portrait = portrait
        self.size = (720, 1280) if portrait else (1280, 720)
        self.viewport = (40, 286, 640, 800) if portrait else (370, 68, 852, 554)
        self.label_box = (42, 76, 636, 190) if portrait else (68, 100, 284, 438)
        _, _, w, h = self.viewport
        self.mask = Image.new("L", (w, h))
        ImageDraw.Draw(self.mask).rounded_rectangle((0, 0, w-1, h-1), 22, fill=255)
        glow = Image.radial_gradient("L").resize((112, 112))
        self.base = Image.new("RGB", self.size, INK)
        for xy, color in [((0, 0), "#302133"), ((1, 1), "#183039")]:
            light = glow.crop((56-56*xy[0], 56-56*xy[1], 112-56*xy[0], 112-56*xy[1]))
            self.base = Image.composite(self.base, Image.new("RGB", self.size, color),
                                        light.resize(self.size))

    def camera(self, part, t):
        # (center x, center y, visible width). First establish the panel, then
        # move to the clicked project or to the first shot's matching preview.
        if self.portrait:
            keys = [
                ((210, 263, 420), (121, 172, 242), (130, 185, 260)),
                ((345, 449, 352), (324, 522, 226), (670, 280, 506)),
                ((1150, 316, 420), (1238, 337, 244), (1242, 337, 236)),
            ]
        else:
            keys = [
                ((495, 322, 990), (187, 157, 374), (386, 252, 772)),
                ((501, 466, 595), (338, 556, 296), (671, 274, 641)),
                ((916, 322, 888), (1180, 326, 360), (1200, 328, 320)),
            ]
        wide, focus, end = keys[part]
        click = CLICKS[part]
        pose = interpolate(wide, focus, ease(t, -4, click-3))
        return interpolate(pose, end, ease(t, click+5, 101))

    def detail(self, part, t):
        _, _, w, h = self.viewport
        cx, cy, span = self.camera(part, t)
        scale = w / span
        left = max(0, min(cx - span/2, 1360-span))
        top = max(0, min(cy - h/(2*scale), 1360*self.screen.height/self.screen.width-h/scale))
        area = (left, top, left + span, top + h/scale)
        box = tuple(min(v*self.screen.width/1360, limit)
                    for v, limit in zip(area, self.screen.size * 2))
        image = self.screen.resize((w, h), Image.Resampling.BICUBIC, box=box)
        x1, y1, x2, y2 = TARGETS[part]
        a, b = (x1-left)*scale, (y1-top)*scale
        c, d = (x2-left)*scale, (y2-top)*scale
        age = t - CLICKS[part]
        strength = ease(age, -25, -5) * (1 - ease(age, 6, 19))
        if strength:
            highlight = Image.new("L", image.size, round(120 * strength))
            bounds = (a-3, b-3, c+3, d+3)
            ImageDraw.Draw(highlight).rounded_rectangle(bounds, 13, fill=0)
            image.paste(INK, (0, 0, w, h), highlight)
            ImageDraw.Draw(image, "RGBA").rounded_rectangle(
                bounds, 13, outline=(255, 174, 110, round(255*strength)), width=3)
        if age < 18:
            # Start inside the panel and settle in the negative space of the row.
            u = ease(age, -CLICKS[part], -3)
            x, y = interpolate((w*.64, h*.72), (a+.76*(c-a), b+.56*(d-b)), u)
            pointer(image, x+90*ease(age, 5, 18), y+50*ease(age, 5, 18), age)
        return image

    def frame(self, part, t):
        if not (0 <= part < 3 and 0 <= t < LENGTH):
            raise ValueError("Unknown part or local frame")
        image = self.base.copy()
        x, y, w, h = self.viewport
        image.paste(self.detail(part, t), (x, y), self.mask)
        pen = ImageDraw.Draw(image)
        pen.rounded_rectangle((x, y, x+w-1, y+h-1), 22, outline="#534952", width=2)
        left, top, width, _ = self.label_box
        pen.text((left, top), "AVS Studio", PAPER, font(30), anchor="lt")
        if self.portrait:
            index, title, note = (left+546, top), (left, 142), (left, 226)
            rail = (left, 1122, width)
        else:
            index, title, note = (left, 224), (left, 330), (left, 424)
            rail = (left, 519, 246)
        pen.text(index, f"0{part+1}", APRICOT, font(54 if self.portrait else 74), anchor="lt")
        pen.text(title, TITLES[part], PAPER, font(58), anchor="lt")
        pen.text(note, NOTES[part], "#dcc8c0", font(24), anchor="lt")
        x, y, span = rail
        unit = (span-24)//3
        for i in range(3):
            extent = min(1, max(0, part-i+(t+1)/LENGTH))
            pen.rounded_rectangle((x, y, x+unit, y+5), 3, fill="#51444c")
            if extent:
                pen.rounded_rectangle((x, y, x+round(unit*extent), y+5), 3, fill=APRICOT)
            x += unit+12
        return image


def encode(tour, part, output):
    """Check sequential vs direct and out-of-order access before encoding."""
    w, h = tour.size
    key = CLICKS[part]
    expected = hashlib.sha256(tour.frame(part, key).tobytes()).digest()
    with tempfile.TemporaryDirectory(dir=output.parent) as staging:
        raw = Path(staging) / "frames.rgb"
        with raw.open("xb") as stream:
            for t in range(LENGTH):
                pixels = tour.frame(part, t).tobytes()
                if t == key and hashlib.sha256(pixels).digest() != expected:
                    raise ValueError(f"Frame mismatch in part {part+1} at {key}")
                stream.write(pixels)
        if hashlib.sha256(tour.frame(part, key).tobytes()).digest() != expected:
            raise ValueError("Out-of-order frame mismatch")
        _run("ffmpeg", "-nostdin", "-n", "-f", "rawvideo", "-pixel_format", "rgb24",
             "-video_size", f"{w}x{h}", "-framerate", str(FPS), "-i", str(raw),
             "-an", "-vf", "setsar=1", "-c:v", "libx264", "-preset", "fast",
             "-crf", "14", "-pix_fmt", "yuv420p", "-threads", "4", str(output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("screen", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--portrait", action="store_true")
    args = parser.parse_args()
    speech = json.loads(Path(__file__).with_name("speech.json").read_text(encoding="utf-8"))
    segments = speech["segments"]
    if [s["id"] for s in segments] != ["project", "shot", "job"] or any(
        s["end_ms"] != 4000*(i+1) for i, s in enumerate(segments)
    ):
        raise ValueError("Expected three four-second chapters in speech.json")
    with Image.open(args.screen) as screen:
        tour = Tour(screen, args.portrait)
    dest = args.directory.absolute()
    dest.mkdir(parents=True, exist_ok=False)
    assets = {"mix": {"kind": "audio", "path": "mix.wav"}}
    shots, boxes = [], []
    x, y, w, h = tour.label_box
    for part, segment in enumerate(segments):
        name, filename = segment["id"], f"part{part+1}.mp4"
        encode(tour, part, dest / filename)
        assets[name] = {"kind": "video", "path": filename}
        shots.append({"id": name, "asset": name, "frames": LENGTH, "caption": segment["text"]})
        boxes.append({"shot": name, "start": part*LENGTH, "end": (part+1)*LENGTH,
                      "x": x, "y": y, "width": w, "height": h})
    project = {"version": 1, "width": tour.size[0], "height": tour.size[1], "fps": FPS,
               "assets": assets, "audio": "mix", "shots": shots}
    for filename, data in [("project.text.json", {"boxes": boxes}), ("project.json", project)]:
        with (dest / filename).open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")


if __name__ == "__main__":
    main()
