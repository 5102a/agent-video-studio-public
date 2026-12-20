"""Pure-Python planning, annotated inventory, physical clock and audit."""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from avs.environment import Weather
from avs.motion_plan import MotionPlan
from avs.motion_review import audit, audit_files, identity
from avs.performance import Blink, blink_track, pose
from avs.scene_map import SceneMap
from avs.staging import Staging


def shot_data():
    shots = [{"plate": "river", "start": i*60, "intent": "hear the boat",
                  "tracks": {"blink": blink_track(60, Blink(15+i, 2, 0, 5)),
                              "tilt": [[0, 0], [20, 1], [28, .85], [48, .9]]}}
             for i in range(3)]
    shots[1]["join"] = {"kind": "mist", "frames": 12}
    book = {"version": 1, "plates": {"river": {
        "actor": {"kind": "person", "state": "actor", "depth": .2, "box": [.1, .1, .5, .9]},
        "bank": {"kind": "stone", "state": "fixed", "depth": .3, "box": [.1, .4, .75, .8]},
        "distant": {"kind": "boat", "state": "mobile", "depth": .9, "box": [.6, .1, .8, .4]},
        "tied": {"kind": "boat", "state": "moored", "depth": .4, "box": [0, .4, 1, .7],
                     "anchor": "bank"},
    }}, "shots": []}
    for s in shots:
        book["shots"].append({"plate": s["plate"], "start": s["start"], "climate": "river", "cues": {
            "sail": {"role": "world", "target": "distant", "why": "cross the bay", "keep": True},
            "wake": {"role": "world", "target": "distant", "why": "stroke", "keep": True,
                         "requires": ["sail"]},
            "heave": {"role": "world", "target": "tied", "why": "line taut", "keep": False},
            "blink": {"role": "actor", "target": "actor", "why": "break gaze", "keep": True,
                          "track": "blink"},
            "tilt": {"role": "actor", "target": "actor", "why": "shelter other", "keep": True,
                         "track": "tilt"}}})
    return Staging({"fps": 24, "frames": 180, "shots": shots}), book


class PlanTest(unittest.TestCase):
    def test_support_and_depth(self):
        staging, book = shot_data()
        plan = MotionPlan(staging, book)
        self.assertEqual(plan.scene.groups("river")["boat"], ["distant", "tied"])
        self.assertEqual(plan.scene.plates["river"]["actor"].bounds(100, 200),
                         (10, 20, 50, 180))
        for ref in ("tied", "outside", None):
            bad = deepcopy(book["plates"])
            bad["river"]["tied"]["anchor"] = ref
            with self.assertRaises(ValueError):
                SceneMap(bad)
        bad = deepcopy(book["plates"])
        bad["river"]["bank"]["box"][2] = float("nan")
        with self.assertRaises(ValueError):
            SceneMap(bad)

    def test_trial_is_local_and_disables_dependents(self):
        plan = MotionPlan(*shot_data())
        row = plan.by_start[60]
        self.assertIn("wake", row.active())
        self.assertEqual(row.active(remove=["sail"], add=["heave"]),
                         {"blink", "tilt", "heave"})
        self.assertIn("sail", row.active())
        self.assertIn("heave", plan.decisions()[1]["omit"])
        for changes in [{"add": ["unknown"]}, {"add": ["sail"], "remove": ["sail"]},
                        {"add": ["wake"], "remove": ["sail"]}]:
            with self.assertRaises(ValueError):
                row.active(**changes)

    def test_unbound_or_ambiguous_data(self):
        stage, book = shot_data()
        for change in [{"why": ""}, {"target": "absent"}, {"keep": 1},
                       {"requires": ["wake"]}, {"track": "tilt2"}, {"role": "shell"}]:
            bad = deepcopy(book)
            bad["shots"][0]["cues"]["sail"].update(change)
            with self.assertRaises(ValueError):
                MotionPlan(stage, bad)
        for key, value in [("start", 2), ("plate", "stale"), ("cues", {})]:
            bad = deepcopy(book)
            bad["shots"][0][key] = value
            with self.assertRaises(ValueError):
                MotionPlan(stage, bad)

    def test_order_independent_and_consistent_bindings(self):
        staging, book = shot_data()
        row = book["shots"][0]
        row["cues"] = dict(reversed(list(row["cues"].items())))
        self.assertIn("wake", MotionPlan(staging, book).by_start[0].active())
        row["cues"]["blink"]["track"] = "tilt"
        with self.assertRaisesRegex(ValueError, "curve must match"):
            MotionPlan(staging, book)
        row["cues"]["blink"]["track"] = "blink"
        row["cues"]["sail"]["requires"] = ["wake"]
        with self.assertRaisesRegex(ValueError, "circular"):
            MotionPlan(staging, book)

    def test_camera_cannot_drive_mobile_object(self):
        stage, book = shot_data()
        cues = book["shots"][0]["cues"]
        del cues["wake"]
        cues["camera"] = cues.pop("sail")
        with self.assertRaisesRegex(ValueError, "camera role"):
            MotionPlan(stage, book)
        cues["camera"]["role"] = "camera"
        findings = audit(MotionPlan(stage, book))["findings"]
        self.assertIn({"kind": "unmotivated_hold", "shot": 1, "subject": "distant"}, findings)

    def test_world_track_and_independent_onset_groups(self):
        _, book = shot_data()
        shots, directions = [], []
        for i, onset in enumerate((1, 1, 1, 2, 16, 16, 16)):
            start = i * 60
            row = deepcopy(book["shots"][0])
            row["start"] = start
            row["cues"]["sail"]["track"] = "x"
            row["cues"]["heave"]["track"] = "flat"
            del row["cues"]["tilt"]
            directions.append(row)
            shots.append({"start": start, "plate": "river", "intent": "notice",
                              "tracks": {"blink": blink_track(60, Blink(onset, 2, 0, 5)),
                                          "x": [[0, 0], [30, i]], "flat": [[0, 0]]}})
        book["shots"] = directions
        stage = Staging({"fps": 24, "frames": len(shots)*60, "shots": shots})
        findings = audit(MotionPlan(stage, book))["findings"]
        self.assertEqual([f for f in findings if f["kind"] == "constant_action"],
                         [{"kind": "constant_action", "shot": 1, "action": "sail"}])
        self.assertEqual([(f["action"], f["shots"]) for f in findings
                          if f["kind"] == "similar_onset"],
                         [("blink", [1, 2, 3, 4]), ("blink", [5, 6, 7])])

    def test_stale_observations_are_rejected(self):
        demo = Path(__file__).resolve().parents[1] / "examples" / "window"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sheet, book = demo / "staging.json", root / "direction.json"
            movie, proof = root / "movie", root / "proof"
            book.write_bytes((demo / "direction.json").read_bytes())
            movie.write_bytes(b"first")
            data = {"observed": {}, "identity": identity(sheet, book, movie)}
            proof.write_text(json.dumps(data), encoding="utf8")
            self.assertEqual(audit_files(sheet, book, movie=movie, evidence=proof)["identity"],
                             data["identity"])
            with self.assertRaises(ValueError):
                audit_files(sheet, book, evidence=proof)
            movie.write_bytes(b"second")
            with self.assertRaisesRegex(ValueError, "stale"):
                audit_files(sheet, book, movie=movie, evidence=proof)
            movie.write_bytes(b"first")
            book.write_bytes(book.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "stale"):
                audit_files(sheet, book, movie=movie, evidence=proof)

    def test_mixed_evidence_keys(self):
        plan = MotionPlan(*shot_data())
        data = {"distant":{"state":"still"}}
        self.assertEqual(audit(plan, observed={2:data}), audit(plan, observed={"2":data}))
        with self.assertRaises(ValueError):
            audit(plan, observed={2:data, "2":data})
        for bad in [{"0":{}}, {1:{"absent":{}}}, {1:{"distant":{"state":"??"}}}]:
            with self.assertRaises(ValueError):
                audit(plan, observed=bad)

    def test_leave_dependent_together(self):
        stage, book = shot_data()
        book["shots"][0]["cues"]["sail"]["keep"] = False
        with self.assertRaisesRegex(ValueError, "required action disabled"):
            MotionPlan(stage, book)

    def test_repetition_and_missing_evidence(self):
        stage, book = shot_data()
        data = audit(MotionPlan(stage, book), observed={"2": {"distant": {"state":"still"}}})
        kinds = {row["kind"] for row in data["findings"]}
        self.assertTrue({"similar_onset", "similar_pose_sequence", "every_opportunity",
                         "still_mobile_object"} <= kinds)
        self.assertEqual(data["unmeasured"], [[1, "distant"], [3, "distant"]])
        for r in book["shots"][1:]:
            for k in ["blink", "tilt"]:
                r["cues"][k]["keep"] = False
        self.assertFalse(audit(MotionPlan(stage, book))["findings"])


class PerformanceTest(unittest.TestCase):
    def test_eye_is_not_a_loop(self):
        shot = shot_data()[0].shots[1]
        self.assertEqual(pose(shot, 78, set()).closure, 0)
        self.assertEqual(pose(shot, 78, {"blink"}).closure, 1)
        self.assertEqual(pose(shot, 88, {"blink"}).closure, 0)
        self.assertEqual(blink_track(14), [])
        self.assertEqual(len(blink_track(20, Blink(1, 3, 4, 5))), 4)
        with self.assertRaises(ValueError):
            blink_track(60, Blink(4, 2, 1, 5), Blink(10, 2, 0, 5))
        with self.assertRaises(ValueError):
            blink_track(7, Blink(3, 2, 2, 1))
        with self.assertRaises(ValueError):
            pose(shot, 90, {"unrelated", "look"})

    def test_lag_and_drain(self):
        weather = Weather(24, 95, wind=[[0, 0], [24, 1], [32, 0]],
                          rain=[[0, 1], [24, 0]], light=[[0, 0]])
        a = weather.at(24)
        self.assertTrue(a.wind > a.breeze > a.sway > 0)
        self.assertTrue(a.runoff > a.rain == 0)
        self.assertTrue(0 < weather.at(32).breeze < a.breeze)
        self.assertTrue(weather.at(94).runoff < a.runoff)
        self.assertEqual(weather.travel(17, 32),
                         weather.at(32).current-weather.at(17).current)
        self.assertEqual(a, weather.at(24))
        with self.assertRaises(ValueError):
            Weather(12, 10, rain=[[0, -1]], light=[[0, 0]], wind=[[0, 0]])
