"""Synthetic illustration tests for the optional eyelid painter."""

import unittest

try:
    import numpy as np
except ImportError:
    np = None
else:
    from avs.art.eyelid import Eyelid


@unittest.skipIf(np is None, "NumPy is optional")
class EyelidTests(unittest.TestCase):
    def setUp(self):
        self.plate = np.full((32, 32, 3), [85, 110, 140], dtype=np.uint8)
        self.plate[8:21, 9:22] = 20
        self.plate[16, 15] = 255
        self.eye = Eyelid(((4, 18, 18, 18, 0), (9, 8, 20, 19, 1),
                           (21, 8, 20, 19, 1), (27, 18, 18, 18, 0)),
                          ((5, 5), (25, 5)), (15, 10))

    def frame(self, amount):
        im = self.plate.copy()
        self.eye.paint(im, amount)
        return im

    def test_local_closure_and_reopening(self):
        np.testing.assert_array_equal(self.frame(0), self.plate)
        half = self.frame(.5)
        self.assertGreater(half[9, 15, 2], 100)
        self.assertTrue(np.all(half[16, 15] == 255))
        shut = self.frame(1)
        self.assertLess(shut[16, 15, 2], 160)
        self.assertLess(shut[19, 15, 2], 40)
        np.testing.assert_array_equal(shut[:, :5], self.plate[:, :5])
        np.testing.assert_array_equal(shut[:, 27:], self.plate[:, 27:])
        np.testing.assert_array_equal(self.frame(.5), half)
        np.testing.assert_array_equal(self.frame(0), self.plate)

    def test_zero_lash_still_covers_eye(self):
        self.eye = Eyelid(((9, 8, 20, 19, 0), (21, 8, 20, 19, 0)),
                          self.eye.skin, self.eye.ink)
        half = self.frame(.5)
        self.assertGreater(half[9, 15, 2], 100)
        np.testing.assert_array_equal(half[16, 15], self.plate[16, 15])
        shut = self.frame(1)
        self.assertLess(shut[16, 15, 2], 160)
        self.assertGreater(shut[19, 15, 2], 100)
        np.testing.assert_array_equal(self.frame(0), self.plate)

    def test_invalid_pose(self):
        for amount in (-.1, 1.1, float("nan")):
            with self.assertRaises(ValueError):
                self.frame(amount)
        with self.assertRaises(ValueError):
            self.eye.paint(self.plate[:10], .5)
