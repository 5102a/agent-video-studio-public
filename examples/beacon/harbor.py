"""Painted coastal diorama for the Beacon lighting study. All distances in scene units."""
from math import cos, pi, sin
from random import Random

import bpy
from look import paint


class Scenery:
    """Batch the painted layers into one camera-only mesh."""

    def __init__(self):
        self.vertices = []
        self.faces = []
        self.slots = {}
        self.indices = []

    def face(self, color, *points):
        start = len(self.vertices)
        self.vertices.extend(points)
        self.faces.append(tuple(range(start, len(self.vertices))))
        self.indices.append(self.slots.setdefault(color, len(self.slots)))

    def panel(self, color, x, y, z, w, h):
        self.face(color, (x-w/2, y, z), (x+w/2, y, z),
                  (x+w/2, y, z+h), (x-w/2, y, z+h))

    def strip(self, color, x, y, z, w, depth):
        self.face(color, (x-w/2, y, z), (x+w/2, y, z),
                  (x+w/2, y+depth, z), (x-w/2, y+depth, z))

    def build(self, name, distant=True):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(self.vertices, [], self.faces)
        for key in self.slots:
            material = paint(name + key, key, flat=distant) if isinstance(key, str) else key
            mesh.materials.append(material)
        mesh.polygons.foreach_set("material_index", self.indices)
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.collection.objects.link(obj)
        if distant:
            obj.visible_shadow = obj.visible_diffuse = obj.visible_glossy = False


def _emitter(name):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    source = tree.nodes.new("ShaderNodeEmission")
    tree.links.new(source.outputs[0], out.inputs["Surface"])
    return material, source


def _sky(stage, rng):
    # Separate mesh so generated Z spans exactly the hand-painted gradient.
    sky = Scenery()
    material, source = _emitter("Afterglow")
    tree = material.node_tree
    split = tree.nodes.new("ShaderNodeSeparateXYZ")
    coords = tree.nodes.new("ShaderNodeTexCoord")
    ramp = tree.nodes.new("ShaderNodeValToRGB")
    tree.links.new(coords.outputs["Generated"], split.inputs[0])
    tree.links.new(split.outputs["Z"], ramp.inputs[0])
    tree.links.new(ramp.outputs[0], source.inputs["Color"])
    stops = ramp.color_ramp.elements
    stops[0].color = (.49, .18, .26, 1)
    stops[1].color = (.003, .006, .037, 1)
    for height, color in [(1, (.54, .20, .30)), (4, (.21, .087, .25)),
                          (9, (.05, .038, .155)), (17, (.009, .015, .073))]:
        stops.new((height+6)/42).color = (*color, 1)
    sky.panel(material, 0, 48, -6, 164, 42)
    sky.build("Twilight")
    for i in range(510):
        x, z = rng.uniform(-47, 47), rng.uniform(3, 25)
        if abs(x) < 4 and z > 8:
            continue
        radius = rng.uniform(.023, .068)
        color = rng.choice(["#908AC5", "#BEB7E3", "#FFE4C9", "#8A9BD6"])
        if i % 16 == 0:
            radius = .17
            stage.face(color, *((x + radius*cos(j*pi/4) * (.25 if j%2 else .78),
                                  45, z + radius*sin(j*pi/4) * (.25 if j%2 else 1.3))
                                 for j in range(8)))
        else:
            stage.face(color, (x-radius, 45, z), (x, 45, z-radius),
                       (x+radius, 45, z), (x, 45, z+radius))
    for layer, (y, color) in enumerate([(34, "#714978"), (26, "#493968"), (21, "#33305D")]):
        def ridge(x, layer=layer):
            return (2.32 - .53*layer + .64*sin(.43*x+layer)
                    + .38*cos(.82*x-layer) + .22*sin(1.42*x) + .04*abs(x))
        for j in range(-160, 160):
            x = j * .25
            stage.face(color, (x, y, -2), (x+.25, y, -2),
                       (x+.25, y, ridge(x+.25)), (x, y, ridge(x)))


def _town(stage, rng, lamps):
    stage.strip("#202A56", 0, 1.6, -.52, 64, 18)
    for i in range(480):
        x, y = rng.uniform(-16, 16), rng.uniform(2, 13)
        stage.strip(rng.choice(["#323B72", "#424378", "#293564"]),
                    x, y, -.516 + .000005*i, rng.uniform(.07, .95), rng.uniform(.02, .09))
    for row, y in enumerate([16, 13]):
        stage.panel("#161D43", 0, y, -.54, 52, .35)
        x = -23
        while x < 23:
            width = rng.uniform(.53, 1.27)
            x += width/2 + .075
            floors = rng.randint(3, 7) if not row else rng.randint(2, 4)
            roof = floors*.28 - .19
            wall = rng.choice(["#38315B", "#433A68"] if not row else
                              ["#1B2145", "#222750", "#292850"])
            stage.panel(wall, x, y, -.19, width, floors*.28)
            if rng.random() < .7:
                stage.face("#211E43", (x-width*.59, y, roof), (x+width*.59, y, roof),
                           (x, y, roof+width*.36))
                stage.panel(wall, x+width*.3, y+.04, roof, .104, .326)
            else:
                stage.panel("#171D3B", x, y, roof, width+.06, .067)
            group = min(len(lamps)-1, int(abs(x)*.61 + rng.random()*2))
            columns = int(width/.26)
            for level in range(floors):
                for j in range(columns):
                    if rng.random() < .38:
                        continue
                    bulb = lamps[min(len(lamps)-1, group + rng.randrange(3))]
                    stage.panel(bulb, x + ((j+.5)/columns-.5)*width, y-.02,
                                -.115 + level*.28, .108, .128)
            if row and rng.random() < .67:
                for k in range(rng.randint(4, 11)):
                    stage.strip(lamps[group], x+rng.uniform(-.18, .18),
                                12.8-.36*k, -.51, rng.uniform(.075, .34), .08)
            x += width/2


def _lighthouse(stage):
    x, y = -5.7, 8.7
    stage.face("#161C40", (x-2, y, -.52), (x+1.68, y, -.52),
               (x+.89, y, -.09), (x+.38, y, .04), (x-.87, y, .04))
    for i in range(5):
        z = i*.414
        a, b = .41-i*.036, .41-(i+1)*.036
        stage.face("#9E536F" if i%2 else "#B6A4BC",
                   (x-a, y, z), (x+a, y, z), (x+b, y, z+.414), (x-b, y, z+.414))
        stage.face("#64416B" if i%2 else "#77709A", (x-a, y-.01, z),
                   (x-a*.38, y-.01, z), (x-b*.38, y-.01, z+.414), (x-b, y-.01, z+.414))
    ink = "#27224A"
    stage.panel(ink, x, y-.02, .04, .21, .38)
    stage.panel(ink, x, y-.02, 1.78, .092, .17)
    stage.panel(ink, x, y, 2.07, .88, .112)
    stage.panel("#FFD392", x, y, 2.182, .526, .38)
    for j in [-1, 0, 1]:
        stage.panel(ink, x+.263*j, y-.02, 2.182, .035, .38)
    stage.face(ink, (x-.424, y, 2.562), (x+.424, y, 2.562), (x, y, 2.864))
    stage.panel(ink, x, y, 2.84, .035, .17)


def create():
    rng = Random(2613)
    roof = Scenery()
    roof.strip("#20213E", 0, -10, -.009, 28, 11.6)
    for i in range(-10, 11):
        for j in range(9):
            roof.strip(rng.choice(["#30365B", "#32385C", "#34395E"]),
                       1.32*i, 1.6-(j+1)*1.24, 0, 1.306, 1.226)
    roof.strip("#5A5B80", 0, 1.491, .002, 28, .109)
    roof.build("Roof", distant=False)
    stage = Scenery()
    _sky(stage, rng)
    lamps, strengths = [], []
    for i in range(12):
        material, source = _emitter(f"Porch {i}")
        source.inputs["Color"].default_value = (1, rng.uniform(.42, .72), .224, 1)
        lamps.append(material)
        strengths.append(source.inputs["Strength"])
    _town(stage, rng, lamps)
    _lighthouse(stage)
    stage.build("Bay")
    animate(strengths, 0, 0)
    return strengths


def animate(state, light, time):
    """An outward wave across both shores, with gentle shimmer at full light."""
    for i, strength in enumerate(state):
        t = min(1, max(0, (light - .84*i/(len(state)-1))/.16))
        strength.default_value = .026 + t*t*(3-2*t)*(.84 + .04*sin(time*2.4+i))
