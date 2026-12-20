"""Two rigid, bone-parented wind-up performers. All angles in radians."""
from types import SimpleNamespace

import bmesh
import bpy
from look import paint
from mathutils import Euler, Quaternion, Vector

UPPER = .35
LOWER = .37
BONE = .10


def _skeleton(name, side):
    rig = bpy.data.objects.new(name, bpy.data.armatures.new(name))
    bpy.context.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    bones = rig.data.edit_bones

    def joint(label, point, parent=None):
        bone = bones.new(label)
        # All rest axes match model axes, including the forearms.
        bone.head = point
        bone.tail = Vector(point) + Vector((0, BONE, 0))
        if parent:
            bone.parent = bones[parent]

    joint('Body', (0, 0, .42))
    joint('Head', (0, 0, 1.20), 'Body')
    for arm, sign in [('Offer', side), ('Wave', -side)]:
        joint(arm, (.425 * sign, -.03, .99), 'Body')
        joint(arm + 'Elbow', (.425 * sign, -.03, .99 - UPPER), arm)
    bpy.ops.object.mode_set(mode='OBJECT')
    rig.select_set(False)
    return rig


def create(name, kind, color, x, yaw):
    round_head = kind == 'round'
    side = 1 if round_head else -1
    rig = _skeleton(name, side)
    rig.location.x = x
    rig.rotation_euler.z = yaw
    eyes = []
    enamel = paint(name + ' enamel', color)
    ceramic = paint(name + ' porcelain', '#FFF2D6')
    rubber = paint(name + ' joints', '#23324A')
    glass = paint(name + ' display', '#0F1A31')
    brass = paint(name + ' trim', '#F7B455' if round_head else '#54BFB1')
    led = paint(name + ' light', '#FFF5B5' if round_head else '#ACFFFA', flat=True)
    blush = paint(name + ' rose', '#FF8294', flat=True)

    def part(label, parent, pos, radii, material, bevel=None):
        mesh = bpy.data.meshes.new(name + ' ' + label)
        bm = bmesh.new()
        if bevel is None:
            bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=20, radius=1)
        else:
            bmesh.ops.create_cube(bm, size=2)
        bmesh.ops.scale(bm, vec=Vector(radii), verts=list(bm.verts))
        bm.normal_update()
        bm.to_mesh(mesh)
        bm.free()
        for face in mesh.polygons:
            face.use_smooth = True
        mesh.materials.append(material)
        obj = bpy.data.objects.new(mesh.name, mesh)
        bpy.context.collection.objects.link(obj)
        obj.parent = rig
        obj.location = pos
        if parent:
            obj.parent_type = 'BONE'
            obj.parent_bone = parent
            # Blender measures bone-parent offsets from the bone's tail.
            obj.location.y -= BONE
        if bevel is not None:
            edge = obj.modifiers.new('Rounded corners', 'BEVEL')
            edge.width = bevel
            edge.segments = 6
            edge.harden_normals = True
            obj.modifiers.new('Soft edges', 'WEIGHTED_NORMAL')
        return obj

    for sign in (-1, 1):
        foot = sign * .197
        part('Sole', None, (foot, -.044, .054), (.172, .245, .054), rubber, .045)
        part('Boot', None, (foot, -.052, .157), (.173, .25, .109), enamel, .095)
        part('Ankle', None, (foot, 0, .32), (.102, .116, .15), rubber, .062)
        part('Gaiter', 'Body', (foot, 0, -.017), (.132, .14, .094), ceramic, .06)
    part('Jacket', 'Body', (0, 0, .36), (.392, .31, .375), enamel,
         None if round_head else .16)
    part('Collar', 'Body', (0, 0, .694), (.25, .22, .1), rubber, .07)
    part('Bib', 'Body', (0, -.26, .36), (.255, .074, .207), ceramic,
         None if round_head else .067)
    part('Socket', 'Body', (0, -.327, .373), (.108, .03, .108), rubber,
         None if round_head else .027)
    part('Power', 'Body', (0, -.35, .373), (.066, .017, .066), led,
         None if round_head else .016)

    for arm, sign in [('Offer', side), ('Wave', -side)]:
        elbow = arm + 'Elbow'
        part('Bearing', arm, (0, 0, 0), (.127, .13, .13), rubber)
        part('Sleeve', arm, (0, 0, -.171), (.113, .111, .147), ceramic, .089)
        part('Hinge', elbow, (0, 0, 0), (.098, .102, .105), rubber)
        part('Rivet', elbow, (0, -.094, 0), (.054, .017, .054), brass)
        part('Cuff', elbow, (0, 0, -.164), (.124, .123, .135), enamel, .081)
        hand = part('Mitten', elbow, (0, 0, -LOWER), (.138, .137, .141), ceramic)
        part('Thumb', elbow, (0, -.102, -.312), (.071, .074, .082), ceramic)
        if arm == 'Offer':
            palm_obj = hand

    def head(label, pos, radii, material, bevel=None):
        return part(label, 'Head', pos, radii, material, bevel)

    if round_head:
        head('Dome', (0, 0, .43), (.645, .458, .518), enamel)
        head('Rim', (0, -.314, .432), (.555, .165, .389), ceramic)
        head('Visor', (0, -.343, .432), (.529, .159, .363), glass)
        head('Aerial', (0, 0, 1.0), (.022, .022, .135), rubber)
        head('Beacon', (0, 0, 1.137), (.076, .076, .076), led)
    else:
        head('Cabinet', (0, 0, .438), (.615, .403, .452), enamel, .203)
        head('Rim', (0, -.338, .434), (.55, .107, .366), ceramic, .105)
        head('Visor', (0, -.386, .434), (.513, .092, .331), glass, .09)
        for sign in (-1, 1):
            rod = head('Receiver', (sign * .402, 0, .943), (.032, .032, .14), rubber)
            rod.rotation_euler.y = sign * .34
            head('Tip', (sign * .449, 0, 1.073), (.058, .058, .058), led, .032)

    for sign in (-1, 1):
        head('Ear', (sign * .621, 0, .412), (.106, .19, .194), rubber,
             None if round_head else .081)
        head('Cap', (sign * .693, 0, .412), (.065, .147, .149), brass,
             None if round_head else .058)
        eye = head('Eye', (sign * .194, -.496 if round_head else -.487, .471),
                   (.062, .025, .114), led, None if round_head else .024)
        eyes.append(eye)
        head('Freckles', (sign * .321, -.452 if round_head else -.485, .335),
             (.069, .02, .032), blush)
        smile = head('Smile', (sign * .034, -.495 if round_head else -.488, .316),
                     (.048, .015, .016), led)
        smile.rotation_euler.y = -sign * .40

    actor = SimpleNamespace(rig=rig, side=side, eyes=eyes, hand=palm_obj)
    pose(actor, nod=0, turn=0, reach=0, wave=0, blink=0, bounce=0)
    return actor


def pose(actor, *, nod, turn, reach, wave, blink, bounce):
    """Positive nod looks up. Positive turn looks right in the front view."""
    bones = actor.rig.pose.bones
    bones['Body'].location.z = bounce
    bones['Head'].rotation_quaternion = Euler((-nod, 0, turn)).to_quaternion()
    for eye in actor.eyes:
        eye.scale.z = 1 - .89 * blink

    def swing(arm, heading, shoulder, forearm):
        # Rotate in a vertical plane. Both angles are measured from down.
        axis = Vector((heading[1], -heading[0], 0)).normalized()
        bones[arm].rotation_quaternion = Quaternion(axis, shoulder)
        bones[arm + 'Elbow'].rotation_quaternion = Quaternion(axis, forearm - shoulder)

    swing('Offer', (.795 * actor.side, -.607), .22 + 1.26 * reach, .36 + 1.72 * reach)
    swing('Wave', (-actor.side, -.26), .22 + 1.75 * wave, .33 + 2.43 * wave)


def palm(actor):
    """Call after view_layer.update(). Return world-space top of offer mitten."""
    return actor.hand.matrix_world.translation + Vector((0, 0, .14))
