"""Art-directed key, fill and edge lights on actual surface normals for CPU animation."""

import bpy


def linear(code):
    return tuple((int(code[i:i+2], 16) / 255)**2.2 for i in (1, 3, 5))


def paint(name, hexcolor, *, flat=False):
    material = bpy.data.materials.new(name)
    base = linear(hexcolor)
    material.diffuse_color = (*base, 1)
    material.use_nodes = True
    graph = material.node_tree
    graph.nodes.clear()
    node = graph.nodes.new
    link = graph.links.new
    emission = node("ShaderNodeEmission")
    emission.inputs[0].default_value = (*base, 1)
    link(emission.outputs[0], node("ShaderNodeOutputMaterial").inputs[0])
    if flat:
        return material
    geo = node("ShaderNodeNewGeometry")

    def dot(a, b):
        op = node("ShaderNodeVectorMath")
        op.operation = "DOT_PRODUCT"
        link(a, op.inputs[0])
        if isinstance(b, tuple):
            op.inputs[1].default_value = b
        else:
            link(b, op.inputs[1])
        return op.outputs["Value"]

    normal = geo.outputs["Normal"]
    light = dot(normal, (-.56, -.55, .62))
    ramp = node("ShaderNodeValToRGB")
    link(light, ramp.inputs[0])
    colors = ramp.color_ramp.elements
    shade = tuple(.27*c+k for c, k in zip(base, (.012, .014, .045)))
    colors[0].color = (*shade, 1)
    colors[1].color = (*(c * 1.02 + .01 for c in base), 1)
    colors.new(.58).color = (*(c * .83 + .004 for c in base), 1)
    color = ramp.outputs[0]

    def accent(value, tint, exponent):
        power = node("ShaderNodeMath")
        power.operation = "POWER"
        maximum = node("ShaderNodeMath")
        maximum.operation = "MAXIMUM"
        maximum.inputs[1].default_value = 0
        link(value, maximum.inputs[0])
        link(maximum.outputs[0], power.inputs[0])
        power.inputs[1].default_value = exponent
        mix = node("ShaderNodeMixRGB")
        mix.blend_type = "ADD"
        link(power.outputs[0], mix.inputs[0])
        link(color, mix.inputs[1])
        mix.inputs[2].default_value = (*tint, 1)
        return mix.outputs[0]

    color = accent(dot(normal, (-.46, -.74, .49)), (.68, .57, .45), 62)
    color = accent(dot(normal, (.85, .12, .51)), (.19, .40, .58), 5)
    edge = node("ShaderNodeMath")
    edge.operation = "SUBTRACT"
    edge.inputs[0].default_value = 1
    link(dot(normal, geo.outputs["Incoming"]), edge.inputs[1])
    color = accent(edge.outputs[0], (.23, .24, .38), 4)
    link(color, emission.inputs[0])
    return material
