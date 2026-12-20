"""Synthetic, local-only tests of the optional OpenCV compositor."""
import unittest

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None


@unittest.skipIf(cv2 is None, "requires OpenCV and NumPy")
class CutoutTests(unittest.TestCase):
    def setUp(self):
        from avs.art.cutout import Cutout

        self.clean = np.full((9, 9, 3), 20, np.uint8)
        self.art = np.full_like(self.clean, 255)
        self.art[4, 6] = (220, 120, 20)
        self.mask = np.zeros((9, 9), np.uint8)
        self.mask[4, 6] = 255
        self.prepare = Cutout.prepare

    def test_grip_and_holdout(self):
        layer = self.prepare(self.clean, self.art, self.mask)
        target = self.art.copy()
        layer.paint(target, (4, 4), 90)
        expected = self.clean.copy()
        expected[2, 4] = self.art[4, 6]
        np.testing.assert_array_equal(target, expected)

        front = np.zeros_like(self.mask)
        front[2, 4] = 255
        protected = self.prepare(self.clean, self.art, self.mask, front)
        target = self.art.copy()
        protected.paint(target, (4, 4), 90)
        expected[2, 4] = self.art[2, 4]
        np.testing.assert_array_equal(target, expected)

    def test_subpixel_matte_and_seek(self):
        layer = self.prepare(self.clean, self.art, self.mask)
        target = self.clean.copy()
        for angle in (0, 90, 0):
            layer.paint(target, (4, 4), angle, offset=(.5, 0))
        expected = self.clean.copy()
        expected[4, 6:8] = (120, 70, 20)
        np.testing.assert_array_equal(target, expected)

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            self.prepare(self.clean, self.art, self.mask[:-1])
        with self.assertRaises(ValueError):
            self.prepare(self.clean, self.art.astype(np.float32), self.mask)
