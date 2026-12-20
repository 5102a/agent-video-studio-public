import unittest
from itertools import pairwise

from avs.staging import Staging

try:
    import numpy as np

    from avs.art.atmosphere import flight, transition
except ModuleNotFoundError as exc:
    if exc.name not in {"cv2", "numpy"}:
        raise
    np = None


class StagingTests(unittest.TestCase):
    def sheet(self):
        return {"fps": 24, "frames": 120, "shots": [
            {"start": 0, "plate": "near", "intent": "listen",
                 "tracks": {"blink": [[8, 0], [12, 1], [14, 1], [20, 0]]}},
            {"start": 60, "plate": "far", "intent": "respond", "join": {"kind": "mist", "frames": 12}},
            {"start": 96, "plate": "wide", "intent": "leave"},
        ]}

    def test_seek_and_handles(self):
        stage = Staging(self.sheet())
        a, b, c = stage.shots
        self.assertEqual(stage.at(59), (a, None, 1.))
        self.assertEqual(stage.at(60), (b, a, .5/12))
        self.assertEqual(stage.at(72), (b, None, 1.))
        self.assertEqual(stage.at(96), (c, None, 1.))
        self.assertEqual([a.value("blink", n) for n in [10, 14, 70, 0, 10]],
                         [.5, 1, 0, 0, .5])
        for f in (-1, 120, True):
            with self.assertRaises(ValueError):
                stage.at(f)

    def test_onset_stats_are_not_an_edit(self):
        stage = Staging(self.sheet())
        report = stage.rhythm([0, 2.5, 2.74, 3.99], .1)
        self.assertEqual(report["near_cut"], [2.5, 3.99])
        self.assertEqual(report["near_midpoint"], [2.74, 3.99])
        self.assertEqual(stage.starts, (0, 60, 96))
        self.assertEqual(stage.rhythm([])["vocals"], 0)
        for bad in ([float("nan")], [5], [-.5], [True]):
            with self.assertRaises(ValueError):
                stage.rhythm(bad)

    def test_reject_ambiguous_or_unplayable_sheet(self):
        for i, data in [(0, {"start": 1}), (1, {"start": 0}),
                        (0, {"join": {"kind": "ink", "frames": 2}}),
                        (1, {"join": {"kind": "mist", "frames": 37}}),
                        (1, {"join": {"kind": "script", "frames": 2}}),
                        (0, {"tracks": {"a": [[0, 1], [0, 0]]}}),
                        (0, {"tracks": {"a": [[60, 1]]}}),
                        (0, {"tracks": {"a": [[5, float("inf")]]}})]:
            doc = self.sheet()
            doc["shots"][i].update(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                Staging(doc)


@unittest.skipIf(np is None, "optional visual dependencies")
class AtmosphereTests(unittest.TestCase):
    def test_monotone_mattes_and_endpoints(self):
        a = np.zeros((63, 98, 3), np.uint8)
        b = a + 255
        for kind in ["ink", "mist", "dissolve"]:
            frames = [transition(a, b, kind, i/8) for i in range(9)]
            self.assertTrue(np.array_equal(frames[0], a))
            self.assertTrue(np.array_equal(frames[-1], b))
            self.assertTrue(all((x <= y).all() for x, y in pairwise(frames)))
            self.assertTrue(np.array_equal(transition(a, b, kind, .5), frames[4]))

    def test_flight_repeatable(self):
        def view(t):
            a = np.full((180, 320, 3), 220, np.uint8)
            flight(a, t, origin=(-40, 125), destination=(370, 105), seconds=4, span=24)
            return a
        a = view(2.)
        self.assertFalse(np.array_equal(a, view(2.25)))
        self.assertTrue(np.array_equal(a, view(2.)))
