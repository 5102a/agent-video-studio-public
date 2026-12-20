import importlib.util
import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from avs import plan
from avs.art import CATALOG, draw
from avs.gallery import gallery
from avs.media import _run
from avs.study import study

HAS_ART = bool(importlib.util.find_spec("PIL") and importlib.util.find_spec("numpy"))


class GalleryTests(unittest.TestCase):
    def test_catalog_sources(self):
        root = Path(__file__).resolve().parents[1]
        reference = root / "third_party/garden-skills/skills/motion-showreel/references/styles"
        ids = {s.stem for s in reference.glob("*.md")} - {"INDEX", "_template"}
        self.assertEqual(len(ids), 43)
        self.assertEqual({key for key, v in CATALOG.items() if v["family"] != "recipes"}, ids)
        self.assertEqual(len(CATALOG), 58)

    @unittest.skipUnless(HAS_ART, "Optional art dependencies")
    def test_seekable_studies(self):
        for key in CATALOG:
            with self.subTest(style=key):
                first = draw(key, 0)
                other = draw(key, .42)
                self.assertEqual(first.size, (640, 360))
                self.assertNotEqual(first.tobytes(), other.tobytes())
                self.assertEqual(first.tobytes(), draw(key, 0).tobytes())

    @unittest.skipUnless(HAS_ART, "Optional art dependencies")
    def test_portal_clears_the_old_scene_at_the_shortest_duration(self):
        from PIL import Image

        from avs.art.recipes import _horizon, portal

        day = _horizon(False).resize((640, 360), Image.Resampling.LANCZOS)
        for sides in (3, 4, 6):
            with self.subTest(sides=sides):
                self.assertNotEqual(portal(0, sides).tobytes(), day.tobytes())
                self.assertEqual(portal(11 / 12, sides).tobytes(), day.tobytes())

    @unittest.skipUnless(HAS_ART, "Optional art dependencies")
    def test_reel_retains_frame_rate_between_fractional_seconds(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "short"
            gallery(target, ["portal", "loop", "counter"], frames=14)
            stream = json.loads(_run("ffprobe", "-count_frames", "-show_streams", "-of", "json",
                                     target / "reel.mp4"))["streams"][0]
            self.assertEqual(stream["nb_read_frames"], "42")
            self.assertEqual(Fraction(stream["avg_frame_rate"]), 24)
            self.assertEqual(Fraction(stream["duration"]), Fraction(42, 24))

    @unittest.skipUnless(HAS_ART, "Optional art dependencies")
    def test_render_and_study_a_silent_reference(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "studies"
            report = gallery(target, ["minimal-ui", "portal", "stroke"], frames=24)
            self.assertEqual(report["frames"], 72)
            self.assertEqual(plan(target / "project.json")["frames"], 72)
            self.assertTrue((target / "compare.jpg").is_file())
            self.assertTrue((target / "index.html").is_file())
            info = study(target / "reel.mp4", Path(d) / "analysis")
            self.assertEqual(info["warnings"], ["no_audio"])
            with self.assertRaises(ValueError):
                gallery(target)
