"""Pendulum wave. Run in a fresh Blender 5.2 background session.

Pass -- OUTPUT_DIRECTORY for wave_0001.png through wave_0192.png.
Optional frame numbers after the directory render only those previews.
"""
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

FPS, SECONDS, COUNT = 24, 8, 13
PITCH, RADIUS = .048, .022
ANGLE = math.radians(24)
TAU = math.tau
scene = bpy.context.scene


def gradient(graph, factor, stops):
    ramp = graph.nodes.new("ShaderNodeValToRGB")
    graph.links.new(factor, ramp.inputs[0])
    colors = ramp.color_ramp.elements
    for i, (position, rgb) in enumerate(stops):
        item = colors[i] if i < 2 else colors.new(position)
        item.position = position
        item.color = (*rgb, 1)
    return ramp.outputs[0]


def studio(name, colors, metal=False):
    """Stylized studio lights evaluated on the true curved surface."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    graph = mat.node_tree
    graph.nodes.clear()
    new = graph.nodes.new
    link = graph.links.new
    geo = new("ShaderNodeNewGeometry")

    def dot(direction):
        vec = new("ShaderNodeVectorMath")
        vec.operation = "DOT_PRODUCT"
        link(geo.outputs["Normal"], vec.inputs[0])
        vec.inputs[1].default_value = Vector(direction).normalized()
        scale = new("ShaderNodeMapRange")
        scale.inputs["From Min"].default_value = -1
        link(vec.outputs["Value"], scale.inputs[0])
        return scale.outputs[0]

    color = gradient(graph, dot((-.96, .05, .75)), colors)
    for direction, width, tint in [
        ((-.86, -.12, .55), 290, (1.3, 1.5, 1.6, 1)),
        ((.16, -.97, .27), 88, (.22, .55, .65, 1)),
        ((-.45, -.26, -.91), 70, (.10, .17, .19, 1)),
    ]:
        power = new("ShaderNodeMath")
        power.operation = "POWER"
        link(dot(direction), power.inputs[0])
        power.inputs[1].default_value = width * (2 if metal else 1)
        mix = new("ShaderNodeMixRGB")
        mix.blend_type = "ADD"
        link(power.outputs[0], mix.inputs[0])
        link(color, mix.inputs[1])
        mix.inputs[2].default_value = tint
        color = mix.outputs[0]

    emit = new("ShaderNodeEmission")
    link(color, emit.inputs[0])
    link(emit.outputs[0], new("ShaderNodeOutputMaterial").inputs[0])
    return mat


def setup():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.use_denoising = False
    scene.cycles.use_adaptive_sampling = False
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 16
    scene.render.use_persistent_data = True
    scene.render.resolution_x, scene.render.resolution_y = 1280, 720
    scene.render.resolution_percentage = 100
    scene.render.fps = FPS
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.compression = 12
    scene.render.use_overwrite = False
    scene.view_settings.view_transform = "Standard"
    world = scene.world
    world.cycles.sampling_method = "NONE"
    graph = world.node_tree
    graph.nodes.clear()
    new = graph.nodes.new
    coords = new("ShaderNodeTexCoord")
    separate = new("ShaderNodeSeparateXYZ")
    graph.links.new(coords.outputs["Window"], separate.inputs[0])
    sky = gradient(graph, separate.outputs["Y"], [
        (0, (.001, .003, .008)), (.62, (.005, .020, .031)),
        (1, (.002, .007, .014))])
    bg = new("ShaderNodeBackground")
    graph.links.new(sky, bg.inputs[0])
    graph.links.new(bg.outputs[0], new("ShaderNodeOutputWorld").inputs[0])
    bpy.ops.object.camera_add()
    scene.camera = bpy.context.object
    scene.camera.data.lens = 58
    scene.camera.data.clip_start = .01


def build():
    jade = studio("Sea glass", [
        (0, (.08, .62, .58)), (.22, (.025, .24, .24)),
        (.46, (.001, .018, .025)), (.64, (.004, .08, .10)),
        (.86, (.034, .47, .43)), (1, (.73, 1, .92))])
    orange = studio("Amber", [
        (0, (.80, .25, .045)), (.22, (.65, .12, .018)),
        (.46, (.083, .008, .002)), (.64, (.45, .044, .003)),
        (.86, (1, .30, .05)), (1, (1, .80, .42))])
    wire = studio("Brushed steel", [
        (0, (.08, .18, .23)), (.25, (.32, .49, .53)),
        (.45, (.035, .055, .065)), (.65, (.13, .22, .26)),
        (.82, (.7, .84, .89)), (1, (.11, .18, .24))], metal=True)
    rigs = []
    for index in range(COUNT):
        cycles = 7 + .5 * index
        # Small-angle pendulum period with the leading amplitude correction.
        period = SECONDS / cycles
        length = 9.81 * (period / (TAU * (1 + ANGLE**2 / 16)))**2
        pivot = bpy.data.objects.new(f"Pivot {index:02}", None)
        scene.collection.objects.link(pivot)
        pivot.location.x = PITCH * (index - (COUNT - 1) / 2)
        rigs.append((pivot, cycles))

        def attach(material, parent=pivot):
            obj = bpy.context.object
            obj.parent = parent
            obj.data.materials.append(material)
            for poly in obj.data.polygons:
                poly.use_smooth = True

        bpy.ops.mesh.primitive_uv_sphere_add(
            segments=64, ring_count=32, radius=RADIUS, location=(0, 0, -length))
        attach(jade if index else orange)
        for sign in (-1, 1):
            # Two threads constrain each bob to its own vertical plane.
            offset = sign * .019
            bpy.ops.mesh.primitive_cylinder_add(
                vertices=12, radius=.00048, depth=math.hypot(length, offset),
                location=(offset / 2, 0, -length / 2),
                rotation=(0, math.atan2(offset, length), 0))
            attach(wire)
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=32, radius=.005, depth=.004,
            location=(0, 0, -length + RADIUS))
        attach(wire)
    return rigs


def pose(rigs, time):
    for pivot, cycles in rigs:
        phase = TAU * cycles * time / SECONDS
        swing = math.sin(phase)
        # First nonlinear correction, preserving the turning angles.
        pivot.rotation_euler.x = ANGLE * swing * (1 + ANGLE**2 * (1 - swing**2) / 48)
    azimuth = math.radians(46 - 16 * math.sin(math.pi * time / SECONDS)**2)
    target = Vector((-.067, 0, -.219))
    camera = scene.camera
    camera.location = target + Vector((-math.sin(azimuth), -math.cos(azimuth), .135)) * 1.14
    camera.rotation_euler = (target - camera.location).to_track_quat("-Z", "Y").to_euler()


def main():
    directory, *previews = sys.argv[sys.argv.index("--") + 1:]
    output = Path(directory).resolve()
    frames = list(map(int, previews)) if previews else range(1, FPS * SECONDS + 1)
    output.mkdir(exist_ok=True, parents=True)
    paths = [output / f"wave_{frame:04}.png" for frame in frames]
    if len(set(paths)) != len(paths) or any(path.exists() for path in paths):
        raise FileExistsError("Choose fresh frame paths")
    setup()
    rigs = build()
    for frame, path in zip(frames, paths):
        scene.frame_set(frame)
        pose(rigs, (frame - 1) / FPS)
        scene.render.filepath = str(path)
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
