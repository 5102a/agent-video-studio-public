"""Reopen the six local shots with auto-execution disabled and inspect evaluated motion."""
import json
import sys
from pathlib import Path

import bpy

folder = Path(sys.argv[sys.argv.index("--")+1])
specs = json.loads((folder / "resolved.json").read_text(encoding="utf-8"))
receipts = {}
for name, shot in specs.items():
    if name not in ("dusk", "find", "reply", "lift", "rise", "dawn"):
        raise ValueError("unknown shot")
    bpy.ops.wm.open_mainfile(filepath=str(folder / "blend" / (name + ".blend")),
                             load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    rigs = {obj.name: obj for obj in scene.objects if obj.type == "ARMATURE"}
    cast = {actor for actor, item in shot["assets"].items() if item["kind"] == "character"}
    if set(rigs) != cast or scene.frame_end != shot["end"]-shot["start"]:
        raise ValueError(f"{name}: inconsistent rig or timing")
    if not scene.camera or not scene.camera.animation_data:
        raise ValueError("missing animated camera")
    samples = []
    for frame in (1, 31, 62, 93, 120):
        scene.frame_set(frame)
        row = [list(scene.camera.location)]
        for rig in rigs.values():
            if len(rig.data.bones) != 6 or not rig.animation_data:
                raise ValueError("incomplete armature")
            row.extend([list(rig.pose.bones[bone].rotation_quaternion)
                        for bone in ("Head", "Offer", "Wave")])
        samples.append(row)
    if not any(row[0] != samples[0][0] for row in samples):
        raise ValueError("missing camera motion")
    for i in range(len(rigs)):
        if not any(row[1+3*i] != samples[0][1+3*i] for row in samples):
            raise ValueError("missing head motion")
    receipts[name] = {"rigs": sorted(rigs), "frames": scene.frame_end,
                      "animated_camera": True, "objects": len(scene.objects)}
print("AUDIT=" + json.dumps(receipts))
