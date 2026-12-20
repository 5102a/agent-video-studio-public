import unittest

try:
    import cv2 as cv
    import numpy as np
except ImportError:
    cv = None

from avs.environment import Weather
from avs.motion_plan import MotionPlan
from avs.scene_map import SceneMap
from avs.staging import Staging


@unittest.skipIf(cv is None, "optional raster dependencies")
class CompositeTests(unittest.TestCase):
    def test_pose_and_camera_trials(self):
        from avs.art.composite import Compositor, Layer
        shots = [{"start": 0, "plate": "a", "intent": "enter", "tracks": {"zoom":[[0,1],[7,2]]}},
                 {"start": 8, "plate": "b", "intent": "wait", "join": {"kind":"dissolve","frames":4}}]
        subjects = {"boat": {"kind": "boat", "depth": .35, "state": "mobile", "box": [0,0,1,1]}}
        stage = Staging({"fps": 24, "frames": 16, "shots": shots})
        plan = MotionPlan(stage, {"version": 1, "plates": {"a":subjects, "b":subjects},
            "shots": [{"start": s["start"], "plate": s["plate"], "climate": "home", "cues": {
                "camera": {"target": "boat", "role": "camera", "keep": True, "why": "track it"},
                "hull": {"target": "boat", "role": "world", "keep": True, "why": "sail"}}}
                   for s in shots]})
        fields = {"home":Weather(24,16,wind=[[0,0]],rain=[[0,0]],light=[[0,0]])}
        orig = np.zeros((24,32,3), np.uint8)
        def paint(img, f, lens):
            img[4:20,8:17] = 100 if f.plate == "a" else 200
        with self.assertRaises(ValueError):
            Compositor(plan, fields, (32,24), lambda f: orig)
        movie = Compositor(plan, fields, (32,24), lambda f: orig,
                           local=[Layer(("hull",),paint)])
        mid = movie.render(6)
        self.assertFalse(np.array_equal(mid,movie.render(6,{1:{"remove":["camera"]}})))
        self.assertFalse(movie.render(6,{1:{"remove":["hull"]}}).any())
        self.assertTrue(100 < movie.render(9)[11,12,0] < 200)
        from avs.art.ablation import Trial, difference
        trial = Trial(1, "hull", 4, 7)
        pairs = list(trial.pairs(plan, movie.render))
        self.assertEqual([p[0] for p in pairs], [4, 5, 6])
        self.assertTrue(all(difference(x,y)[0] > 0 for _,x,y in pairs))
        self.assertTrue(all(not y.any() for _,_,y in pairs))
        with self.assertRaises(ValueError):
            Trial(1, "missing", 1, 4).validate(plan)
        self.assertFalse(orig.any())
        self.assertTrue(np.array_equal(mid,movie.render(6)))
        with self.assertRaises(ValueError):
            movie.render(6, {3:{"remove":["hull"]}})

    def test_window_example_holds_second_reaction(self):
        from examples.window.study import make
        movie = make()
        first = movie.render(51)
        static_a = movie.render(51, {1: {"remove":["blink"]}})
        self.assertFalse(np.array_equal(first, static_a))
        second = movie.render(117)
        self.assertTrue(np.array_equal(second, movie.render(117, {2: {"remove":["blink"]}})))
        self.assertFalse(np.array_equal(second, movie.render(117, {2: {"add":["blink"]}})))
        self.assertTrue(np.array_equal(first, movie.render(51)))

    def test_competing_scales_are_unknown(self):
        from avs.art.composite import Camera
        from avs.art.trajectory import Tracker, travel
        src = np.zeros((100,200,3), np.uint8)
        rng = np.random.default_rng(5)
        # Achromatic samples isolate peak ambiguity from rounding differences
        # between colour-to-gray conversions before and after spatial sampling.
        src[20:60,20:60] = rng.integers(0,256,(40,40,1),dtype=np.uint8)
        subject = SceneMap({"s":{"a":{"kind": "marker","state": "mobile","depth": .2,
                                            "box": [.1,.2,.3,.6]}}}).plates["s"]["a"]
        track = Tracker(src, subject, margin=160, scales=(1.,.5))
        src[30:50,140:160] = cv.resize(src[20:60,20:60],(20,20),interpolation=cv.INTER_AREA)
        m = track.locate(src,Camera(1.,0.,0.))
        self.assertAlmostEqual(m["separation"],0,places=4)
        self.assertEqual(travel([m]*4)["state"],"unknown")
        only_second = track.locate(src[:,100:].copy(), Camera(1.,-100.,0.))
        self.assertAlmostEqual(only_second["x"],150)
        self.assertGreater(only_second["separation"],.5)

    def test_single_excursion_with_tied_distances(self):
        from avs.art.trajectory import travel
        for a, b in [((2, 0), (0, 2)), ((0, 2), (2, 0))]:
            points = [(0, 0)] * 3 + [a, (1, 0), b]
            result = travel({"x": x, "y": y, "confidence": .95, "separation": .4} for x, y in points)
            self.assertEqual(result["state"], "unknown")
            self.assertEqual(result["reason"], "single_excursion")

    def test_world_position_with_moving_camera(self):
        from avs.art.composite import Camera
        from avs.art.trajectory import Tracker, travel
        scene = SceneMap({"a":{"boat":{"kind": "ship","state": "mobile","depth": .4,
                                                 "box": [.25,.2,.5,.5]}}})
        ref = np.zeros((100,160,3),np.uint8)
        chip = np.random.default_rng(2).integers(20,225,(30,40,3),dtype=np.uint8)
        ref[20:50,40:80] = chip
        self.assertGreater(scene.evidence("a",ref)["boat"]["texture_std"],10)
        track = Tracker(ref,scene.plates["a"]["boat"],margin=60)
        def measure(dx, pan):
            image = np.zeros_like(ref)
            image[20:50,40+pan+dx:80+pan+dx] = chip
            return track.locate(image,Camera(1,pan,0))
        self.assertEqual(travel([measure(0,j) for j in range(7)])["state"],"still")
        result=travel([measure(2*j,-j) for j in range(7)])
        self.assertEqual((result["state"],result["dx"]),("moving",12))
        self.assertEqual(travel([None]*5)["state"],"unknown")
        outlier = [measure(0, 0)]*5 + [measure(15, 0)] + [measure(0, 0)]*3
        self.assertEqual(travel(outlier)["state"], "unknown")
        self.assertEqual(travel([measure(0,0),None,None,None])["state"],"unknown")
