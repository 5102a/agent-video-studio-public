"""Local checks for the optional raster animation."""
import unittest

try:
    import numpy as np

    from avs.art import rowing
except ModuleNotFoundError as exc:
    if exc.name not in {"cv2", "numpy"}:
        raise
    np = None


@unittest.skipIf(np is None, "requires numpy and OpenCV")
class RowingTests(unittest.TestCase):
    def frame(self, t, x=400, direction=1):
        canvas = np.full((280, 801, 3), 195, dtype=np.uint8)
        rowing.draw(canvas, t, x=x, y=150, width=300, direction=direction)
        return canvas

    def test_random_seek_and_mirror(self):
        a = self.frame(1.24)
        b = self.frame(.25)
        self.assertFalse(np.array_equal(a, b))
        np.testing.assert_array_equal(a, self.frame(1.24))
        np.testing.assert_array_equal(a[:, ::-1], self.frame(1.24, direction=-1))
        self.assertTrue(np.any(a[175:] != 195))

    def test_cropped_and_offscreen(self):
        full = self.frame(.6)
        edge = self.frame(.6, x=0)
        np.testing.assert_array_equal(full[:, 400:], edge[:, :401])
        self.assertTrue(np.all(self.frame(0, x=-500) == 195))

    def test_stroke_and_coast(self):
        distances = np.diff([rowing._travel(i * rowing.PERIOD / 96) for i in range(97)])
        self.assertTrue(np.all(distances > 0))
        self.assertGreater(distances[:48].sum(), distances[48:].sum())
        self.assertAlmostEqual(distances.sum(), .105 * rowing.PERIOD)
        pose = rowing._hull().copy()
        catch = rowing._crew(pose, np.pi / 2)
        recovery = rowing._crew(pose, 3 * np.pi / 2)
        self.assertGreater(catch[1], 0)
        self.assertLess(recovery[1], 0)
