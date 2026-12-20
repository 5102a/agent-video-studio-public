"""Trusted Blender scene. Arguments after -- are a resolved shot, fresh folder and mode."""
import json
import math
import re
import sys
from pathlib import Path

import bpy
from mathutils import Vector

# Blender runs the copied scene as a script. Limit the sibling import path
# and bytecode policy to the three modules bundled with this shot.
previous_bytecode = sys.dont_write_bytecode
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.dont_write_bytecode = True
    import actors
    import harbor
    from look import paint
finally:
    sys.path.pop(0)
    sys.dont_write_bytecode = previous_bytecode

sin, cos, tau = math.sin, math.cos, math.tau


def ease(t, a, b):
    u = max(0, min(1, (t-a)/(b-a)))
    return u*u*(3-2*u)


def bell(t, center, width):
    return 1-ease(abs(t-center), 0, width)


def mesh(name, vertices, faces, mat):
    data = bpy.data.meshes.new(name)
    data.from_pydata(vertices, [], faces)
    data.materials.append(mat)
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    return obj


def shadow(x):
    for i, color in enumerate(("#323953", "#282D49", "#1C203B")):
        r = .72 - .1*i
        points = [(x+r*cos(j*tau/40), .02+.52*r*sin(j*tau/40), .004+i*.001)
                  for j in range(40)]
        mesh("Contact", points, [tuple(range(40))], paint("Shade", color, flat=True))


def star(color):
    points = [(0, -.32, 0), (0, .32, 0)]
    faces = []
    for i in range(10):
        a = tau*i/10
        r = .52 if i%2 else 1
        points.append((r*sin(a), 0, r*cos(a)))
        j = (i+1)%10+2
        faces.extend([(0, j, i+2), (1, i+2, j)])
    gem = mesh("Beacon", points, faces, paint("Honey", color, flat=True))
    gem.data.materials.append(paint("Sunlight", "#FFF5AC", flat=True))
    for f in gem.data.polygons:
        f.material_index = int(f.index % 4 in (0, 3))
    # Little 3D diamonds trace the updraft.
    dust = []
    gold = paint("Fireflies", "#FFE992", flat=True)
    for i in range(18):
        piece = mesh("Stardust", [(0, 0, 1.6), (0, 0, -1.6), (-1, 0, 0),
                                 (0, -1, 0), (1, 0, 0), (0, 1, 0)],
                     [(pole, j+2, (j+1)%4+2) for pole in (0, 1) for j in range(4)], gold)
        dust.append(piece)
    return gem, dust


def keys(obj, frame, *props):
    for prop in props:
        obj.keyframe_insert(data_path=prop, frame=frame)


def perform(actor, t, frame):
    left = actor.side > 0
    # A first look down, a glance across the roof, then a shared upward gaze.
    reach = (.77*ease(t, 5.1, 7.9)+.23*ease(t, 15, 17.5) if left
             else .32*ease(t, 11, 12.9)+.68*ease(t, 15.2, 17.5))
    reach -= .93*ease(t, 20.5, 22.5)
    wave = (0 if left else (.83+.13*sin(t*10))*bell(t, 12.6, 1.9))
    wave += (.85+.12*sin(t*8+actor.side))*bell(t, 27.65+actor.side*.32, 1.85)
    beat = .11*sin(t*2.1+actor.side)
    turn = -.27*bell(t, 2.4, 1.9)+.24*ease(t, 3, 4.9)
    turn -= .38*bell(t, 7.2 if left else 12.1, 2.4)
    nod = -.22*bell(t, 3, 2) - .27*bell(t, 6.5 if left else 10.3, 2.2)
    nod -= .15*bell(t, 16.7, 1.8)
    nod += .31*ease(t, 19, 22) - .23*ease(t, 27.5, 29.7)
    if not left:
        nod += .10*sin(t*7)*bell(t, 13.6, 1.3)
    blink = max(bell(t, u+.23*actor.side, .14) for u in (1.8, 4, 6.3, 9.3, 11.6, 14, 17, 19, 26, 29))
    bounce = .019*sin(3*t+actor.side)-.053*bell(t, 18.5, .65)+.058*bell(t, 19.5, .64)
    actors.pose(actor, nod=nod+beat*.27, turn=actor.side*(turn+beat), reach=reach,
                wave=wave, blink=blink, bounce=bounce)
    for bone in actor.rig.pose.bones:
        keys(bone, frame, "location" if bone.name == "Body" else "rotation_quaternion")
    for eye in actor.eyes:
        keys(eye, frame, "scale")


def sparkle(gem, dust, cast, t, frame):
    share = ease(t, 15.7, 18.1)
    base = Vector((0, -.06, 1.53))
    if "pip" in cast and share < 1:
        base = (actors.palm(cast["pip"]) + Vector((0, -.035, .22))).lerp(base, share)
    rise = ease(t, 18.95, 23.5)
    position = base + Vector((.26*sin(t*3)*sin(rise*math.pi), 0, 2.02*rise+.054*sin(4*t)))
    size = ease(t, 5.5, 6.65)*(.16+.11*share+.10*rise+.016*sin(6*t))
    gem.location = position
    gem.scale = (max(.0001, size),)*3
    gem.rotation_euler = (0, .14*sin(3.5*t), .38*sin(3*t)+tau*rise)
    keys(gem, frame, "location", "scale", "rotation_euler")
    for i, part in enumerate(dust):
        u = (i*.618+t*.55) % 1
        a = i*2.4+t*1.36
        radius = (1.1 + 1.95*u)*size
        part.location = position + Vector((radius*cos(a), -.14, radius*sin(a)-.48*u*rise))
        part.scale = (max(.0001, size*.095*sin(u*math.pi)**2),)*3
        keys(part, frame, "location", "scale")
    return position


def photograph(camera, preset, u, target, frame):
    s = ease(u, 0, 1)
    shots = {
        "wide": ((-.68+1.04*s, -9.1+2*s, 2.45-.57*s), (0, 0, 1.28), 42),
        "orange": ((.5+.52*s, -4.8+.52*s, 1.74), (-.98, 0, 1.35+.13*s), 43),
        "jade": ((-.68-.44*s, -4.8-.42*s, 1.76), (1.18, 0, 1.47), 45),
        "pair": ((.42-.78*s, -6.63+.9*s, 1.87-.55*s), (0, 0, 1.37+.43*s), 39),
        "sky": ((-.48+.8*s, -4.25-1.65*s, target.z-.38),
                (0, 0, target.z+.18-.3*s), 55),
        "crane": ((-.35+.74*s, -8.42-1.86*s, 1.46+1.18*s), (0, 0, 1.98-.23*s), 38),
    }
    position, focus, camera.data.lens = shots[preset]
    camera.location = position
    camera.rotation_euler = (Vector(focus)-camera.location).to_track_quat("-Z", "Y").to_euler()
    keys(camera, frame, "location", "rotation_euler")


def scene_for(spec, preview):
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 6
    scene.cycles.use_denoising = False
    scene.cycles.use_adaptive_sampling = False
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 16
    scene.render.use_persistent_data = True
    scene.render.resolution_x, scene.render.resolution_y = spec["width"], spec["height"]
    scene.render.resolution_percentage = 65 if preview else 100
    scene.render.fps = spec["fps"]
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.compression = 10
    scene.render.use_overwrite = False
    scene.render.use_file_extension = True
    scene.view_settings.view_transform = "Standard"
    scene.world.cycles.sampling_method = "NONE"
    state = harbor.create()
    cast = {}
    spark = None
    for name, asset in spec["assets"].items():
        p = asset["params"]
        if asset["kind"] == "character":
            cast[name] = actors.create(name, p["shape"], p["color"], p["x"], p["yaw"])
            shadow(p["x"])
        if asset["kind"] == "prop":
            spark = star(p["color"])
    bpy.ops.object.camera_add()
    camera = scene.camera = bpy.context.object
    camera.data.clip_start = .02
    camera.data.clip_end = 180
    scene.frame_start, scene.frame_end = 1, spec["end"]-spec["start"]
    # Each named action samples five seconds of the same continuous performance.
    actions = ("blackout", "discover", "beckon", "share", "release", "celebrate")
    offset = 5 * actions.index(spec["action"])
    for frame in range(1, scene.frame_end+1):
        t = offset + (frame-1)/spec["fps"]
        for actor in cast.values():
            perform(actor, t, frame)
        bpy.context.view_layer.update()
        position = sparkle(*spark, cast, t, frame) if spark else Vector((0, 0, 0))
        photograph(camera, spec["camera"], (frame-1)/(scene.frame_end-1), position, frame)
        harbor.animate(state, 1-ease(t, .3, 1.75)+ease(t, 25, 28.65), t)
        for light in state:
            keys(light, frame, "default_value")
    scene.frame_set(1)
    return scene


def main():
    config, folder, mode, *frames = sys.argv[sys.argv.index("--")+1:]
    output = Path(folder).resolve()
    output.mkdir(parents=True, exist_ok=False)
    specs = json.loads(Path(config).read_text(encoding="utf-8"))
    for name, spec in specs.items():
        if not re.fullmatch(r"[a-z]{1,32}", name) or name != spec["id"]:
            raise ValueError("invalid shot name")
        scene = scene_for(spec, mode == "preview")
        scene.render.filepath = str(output / (name + "_####"))
        if mode == "blend":
            scene.render.filepath = "//frames/" + name + "_####"
            bpy.ops.wm.save_as_mainfile(filepath=str(output / (name+".blend")), compress=True)
        elif mode == "preview":
            for frame in frames:
                scene.frame_set(int(frame))
                scene.render.filepath = str(output / f"{name}_{int(frame):04d}.png")
                bpy.ops.render.render(write_still=True)
        elif mode == "render":
            bpy.ops.render.render(animation=True)
        else:
            raise ValueError("unknown mode")
        bpy.ops.wm.read_factory_settings(use_empty=False)


if __name__ == "__main__":
    main()
