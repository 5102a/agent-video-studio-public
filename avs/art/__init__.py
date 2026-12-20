"""Optional visual studies. No renderer or library is loaded by the core CLI."""

import json
from functools import lru_cache
from pathlib import Path

CATALOG = {row["id"]: row for row in json.loads(
    Path(__file__).with_name("catalog.json").read_text(encoding="utf-8")
)}


@lru_cache(maxsize=128)
def font(size, bold=False):
    from PIL import ImageFont

    for file in (("arialbd.ttf", "DejaVuSans-Bold.ttf") if bold else ("arial.ttf", "DejaVuSans.ttf")):
        try:
            return ImageFont.truetype(file, int(size))
        except OSError:
            continue
    return ImageFont.load_default(size=int(size))


def draw(style, t):
    from . import paper, recipes, retro, shape
    from . import type as typography

    if style not in CATALOG or not 0 <= t < 1:
        raise ValueError("Unknown style or invalid phase")
    engine = {"type": typography, "paper": paper, "retro": retro, "shape": shape, "recipes": recipes}
    return engine[CATALOG[style]["family"]].draw(style, t)
