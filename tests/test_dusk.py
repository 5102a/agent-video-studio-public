"""Offline checks for the optional evening crossing example."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from avs import plan

DRAWING = all(importlib.util.find_spec(k) for k in ("PIL", "cv2", "numpy"))


@unittest.skipUnless(DRAWING, "Dusk drawing dependencies")
class DuskTests(unittest.TestCase):
    def test_time_and_intent(self):
        from examples.dusk.film import project
        from examples.dusk.scene import CUTS, Shot

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "project.json"
            path.write_text(json.dumps(project()), encoding="utf-8")
            actual = plan(path)
        self.assertEqual([s["start"] for s in actual["shots"]], list(CUTS[:-1]))
        self.assertEqual(actual["frames"], 18 * actual["fps"])
        self.assertEqual(CUTS[-1], actual["frames"])
        self.assertLess(CUTS[2], actual["markers"]["first_light"])
        self.assertLess(actual["markers"]["first_light"], actual["markers"]["title"])
        # Reject accidental use of the previous shot's out point.
        with self.assertRaises(ValueError):
            Shot(0).frame(CUTS[1])

    def test_water_is_independent_of_previous_frames(self):
        import numpy as np

        from examples.dusk.land import H, W
        from examples.dusk.river import Water

        line = 538
        river = Water(2, line)
        shore = np.full((line, W, 3), (162, 120, 80), dtype=np.uint8)
        boat = np.full((850, 1000, 4), (97, 120, 87, 125), dtype=np.uint8)

        def water(t):
            surface = river.shade(shore, t, 735 - 3 * t)
            return river.wake(surface, t, boat, 693., 650., 0.46, 0.25)

        first = water(3.1)
        self.assertEqual(first.shape, (H - line, W, 3))
        self.assertEqual(first.dtype, np.uint8)
        self.assertFalse(np.array_equal(first, water(0.5)))
        self.assertTrue(np.array_equal(first, water(3.1)))

    def test_vessel_and_windows_are_separate_layers(self):
        import numpy as np

        from examples.dusk import vessel, village

        before = np.asarray(vessel.paint(8))
        lit = np.asarray(vessel.paint(9))
        self.assertGreater(lit[585, 820, 1], before[585, 820, 1])
        self.assertTrue(np.array_equal(before, np.asarray(vessel.paint(8))))
        houses, lamps = (np.asarray(layer) for layer in village.render())
        self.assertEqual(houses.shape, lamps.shape)
        self.assertFalse(houses[685:, :, 3].any())
        self.assertFalse(lamps[685:, :, 3].any())
        self.assertTrue(lamps[:685, :, 3].any())
