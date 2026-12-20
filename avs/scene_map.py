"""An annotated inventory of the visible objects on each source plate.

The annotations describe the unprojected plate. A subject can be nested in
another subject's space (e.g. a boat on water or a prop held by a performer).
They describe expected behaviour, independently of the available rigs.
"""
from dataclasses import dataclass

from .project import _fields, _id


@dataclass(frozen=True)
class Subject:
    kind: str
    state: str
    depth: float
    box: tuple
    anchor: str | None

    def bounds(self, width, height):
        """Resolve a normalized LTRB box, returning a nonempty pixel ROI."""
        if type(width) is not int or type(height) is not int or min(width, height) < 1:
            raise ValueError("invalid plate dimensions")
        left, top, right, bottom = self.box
        x = min(width-1, round(left * width))
        y = min(height-1, round(top * height))
        return x, y, max(x + 1, round(right * width)), max(y + 1, round(bottom * height))


def _unit(v):
    return type(v) in (int, float) and 0 <= v <= 1


def _subject(record):
    _fields(record, {"kind", "state", "depth", "box"}, {"anchor"}, "subject")
    if record["state"] not in ("fixed", "mobile", "moored", "responsive", "actor"):
        raise ValueError("unknown subject state")
    box = record["box"]
    if (not isinstance(box, list) or len(box) != 4 or not all(map(_unit, box))
            or box[0] >= box[2] or box[1] >= box[3] or not _unit(record["depth"])):
        raise ValueError("use normalized depth and a positive LTRB box")
    anchor = _id(record["anchor"]) if "anchor" in record else None
    if record["state"] == "moored" and not anchor:
        raise ValueError("a moored subject needs a visible support or anchorage")
    return Subject(_id(record["kind"]), record["state"], record["depth"], tuple(box), anchor)


class SceneMap:
    """Resolve support links, relative depth and groups for review."""

    def __init__(self, plates):
        if not isinstance(plates, dict) or not plates:
            raise ValueError("expected plate inventories")
        self.plates = {}
        for key, rows in plates.items():
            if not isinstance(rows, dict) or not 1 <= len(rows) <= 256:
                raise ValueError("expected 1..256 subjects per plate")
            objects = {_id(name): _subject(row) for name, row in rows.items()}
            for name in objects:
                path = set()
                node = name
                while node is not None:
                    if node in path or node not in objects:
                        raise ValueError(f"{key}/{name}: broken or circular anchor {node}")
                    path.add(node)
                    node = objects[node].anchor
            self.plates[_id(key)] = objects

    def groups(self, plate):
        """Comparable objects, farthest first; never assume equal speeds."""
        subjects = self.plates[plate]
        groups = {}
        for name in sorted(subjects, key=lambda k: -subjects[k].depth):
            groups.setdefault(subjects[name].kind, []).append(name)
        return groups

    def evidence(self, plate, image):
        """Read the annotated regions. Report texture support, not object labels.

        Useful before tracking movement on a featureless patch. An unavailable
        plate fails loudly instead of silently borrowing another plate.
        """
        if image.ndim != 3 or image.shape[2] != 3 or str(image.dtype) != "uint8":
            raise ValueError("expected uint8 HxWx3")
        regions = {}
        for name, subject in self.plates[plate].items():
            x, y, r, b = subject.bounds(image.shape[1], image.shape[0])
            patch = image[y:b, x:r]
            regions[name] = {"bounds": [x, y, r, b], "kind": subject.kind,
                             "state": subject.state, "anchor": subject.anchor,
                             "texture_std": round(float(patch.std(axis=(0, 1)).mean()), 3)}
        return regions
