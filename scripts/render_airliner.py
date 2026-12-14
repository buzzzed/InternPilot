"""Render six transparent studio views with bpy 5.1 and Pillow in an isolated art environment."""

import math
import sys
from math import cos, pi, sin
from pathlib import Path

import bpy
from mathutils import Vector
from PIL import Image

out = Path(__file__).resolve().parents[1] / "web/src/gateway/art"
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 12
scene.cycles.max_bounces = 4
scene.cycles.use_denoising = True
scene.render.film_transparent = True
scene.render.resolution_x, scene.render.resolution_y = 1320, 984
scene.render.resolution_percentage = int(sys.argv[1]) if len(sys.argv) > 1 else 100
scene.render.image_settings.color_mode = "RGBA"
scene.world = bpy.data.worlds.new("Hangar")
scene.world.color = (0.42, 0.49, 0.65)
scene.view_settings.view_transform = "AgX"
scene.view_settings.look = "AgX - Medium High Contrast"


def paint(name, rgb, metal=0, rough=0.27):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    node = m.node_tree.nodes.get("Principled BSDF")
    node.inputs["Base Color"].default_value = (*rgb, 1)
    node.inputs["Metallic"].default_value = metal
    node.inputs["Roughness"].default_value = rough
    return m


white = paint("Porcelain", (0.82, 0.87, 0.95), 0.24)
silver = paint("Aluminium", (0.43, 0.52, 0.64), 0.68)
chrome = paint("Lip", (0.75, 0.81, 0.87), 0.84, 0.18)
glass = paint("Glazing", (0.006, 0.019, 0.036), 0.43, 0.14)
black = paint("Intake", (0.006, 0.009, 0.015), 0.12, 0.4)
blue = paint("Night", (0.007, 0.045, 0.09), 0.34)
ice = paint("Glacier", (0.02, 0.58, 0.84), 0.24)
steel = paint("Titanium", (0.08, 0.105, 0.15), 0.7)


def mesh(name, verts, faces, mat, smooth=True):
    data = bpy.data.meshes.new(name)
    data.from_pydata(verts, [], faces)
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    data.materials.append(mat)
    for face in data.polygons:
        face.use_smooth = smooth
    return obj


def loft(name, rings, mat):
    n = len(rings[0])
    faces = [
        (j * n + k, j * n + (k + 1) % n, (j + 1) * n + (k + 1) % n, (j + 1) * n + k)
        for j in range(len(rings) - 1)
        for k in range(n)
    ]
    return mesh(name, [v for r in rings for v in r], faces, mat)


def body(name, profile, mat, y=0, z=0):
    return loft(
        name,
        [[(x, y + r * cos(i * pi / 48), z + h + r * sin(i * pi / 48)) for i in range(96)] for x, r, h in profile],
        mat,
    )


def ball(name, xyz, scale, mat):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, location=xyz)
    o = bpy.context.object
    o.name = name
    o.scale = scale
    o.data.materials.append(mat)
    for f in o.data.polygons:
        f.use_smooth = True
    return o


profile = [
    (-10, 0.035, 0.55),
    (-9.45, 0.17, 0.50),
    (-8.7, 0.32, 0.43),
    (-7.6, 0.55, 0.30),
    (-6.5, 0.75, 0.16),
    (-5.4, 0.88, 0.05),
    (-4.5, 0.92, 0),
    (6.5, 0.92, 0),
    (7.1, 0.9, -0.01),
    (7.55, 0.86, -0.035),
    (7.9, 0.81, -0.065),
    (8.28, 0.73, -0.115),
    (8.62, 0.615, -0.20),
    (8.96, 0.51, -0.27),
    (9.33, 0.409, -0.316),
    (9.66, 0.304, -0.337),
    (9.87, 0.197, -0.35),
    (9.98, 0.09, -0.35),
    (10, 0.001, -0.35),
]
body("Fuselage", profile, white)


def skin(x, a, sign, lift=0.005):
    for (x0, r0, h0), (x1, r1, h1) in zip(profile, profile[1:], strict=False):
        if x0 <= x <= x1:
            t = (x - x0) / (x1 - x0)
            r = r0 + t * (r1 - r0) + lift
            return (x, sign * r * cos(a), h0 + t * (h1 - h0) + r * sin(a))
    raise ValueError(x)


def strip(name, xs, limits, sign, mat, lift=0.005):
    verts = [skin(x, lo + (hi - lo) * j / 24, sign, lift) for x in xs for lo, hi in [limits(x)] for j in range(25)]
    faces = [(k, k + 1, k + 26, k + 25) for k in range(len(verts) - 25) if k % 25 != 24]
    mesh(name, verts, faces, mat)


def foil(side, stations, vertical=False):
    rings = []
    for span, front, chord, h, thick in stations:
        ring = []
        for i in range(64):
            angle = pi * i / 32
            u = 0.5 - 0.5 * cos(angle)
            v = thick * sin(angle) * (1.3 - 0.8 * u)
            ring.append((front - u * chord, v if vertical else side * span, span if vertical else h + v))
        rings.append(ring)
    obj = loft("Stabilizer" if vertical else "Airfoil", rings, blue if vertical else white)
    obj.data.materials.append(chrome)
    obj.data.materials.append(ice)
    obj.data.materials.append(silver)
    for f in obj.data.polygons:
        u = f.index % 64
        if f.index // 64 == len(stations) - 2:
            f.material_index = 2
        elif min(u, 64 - u) < 5:
            f.material_index = 1
        elif not vertical and 22 < u < 42:
            f.material_index = 3


foil(
    1,
    [
        (0.48, -5.6, 3.88, 0, 0.14),
        (1.04, -6.73, 2.87, 0, 0.13),
        (3.18, -8.5, 1.29, 0, 0.046),
        (3.29, -8.62, 1.16, 0, 0.01),
    ],
    True,
)
for side in (-1, 1):
    # Paint follows the taper into the tail.
    xs = [-9.85 + i * 19.8 / 260 for i in range(261)]

    def line(x):
        return -0.36 + 1.93 * min(1, max(0, (-x - 3.85) / 4.4)) ** 2

    strip("Keel", xs, lambda x: (-pi / 2, line(x)), side, blue)
    strip("Pinstripe", xs, lambda x: (line(x), min(pi / 2, line(x) + 0.064)), side, ice, 0.009)
    for j in range(42):
        x = 7.22 - j * 0.30
        if min(abs(x - door) for door in (6.05, 1.22, -4.23)) < 0.26:
            continue
        ball("Window", skin(x, 0.12, side), (0.071, 0.023, 0.097), glass)
    for x in (6.05, 1.22, -4.23):
        for width, m, lift in ((0.182, silver, 0.008), (0.159, white, 0.014)):
            strip("Door", [x - width, x + width], lambda x: (-0.30, 0.324), side, m, lift)
        ball("Port", skin(x, 0.12, side, 0.016), (0.055, 0.014, 0.075), glass)
    # Wraparound cockpit with three separate panes.
    for start, end in ((0.02, 0.55), (0.575, 1.015), (1.044, 1.47)):
        verts = []
        for j in range(21):
            t = start + (end - start) * j / 20
            for k in range(9):
                v = k / 8
                verts.append(skin(8.94 - 0.54 * t * t - 0.31 * v, pi / 2 - t * (0.87 - 0.26 * v), side, 0.013))
        mesh("Windshield", verts, [(k, k + 1, k + 10, k + 9) for k in range(180) if k % 9 < 8], glass)
    foil(
        side,
        [
            (0.45, 2.16, 5.54, -0.32, 0.28),
            (3.6, 0.16, 3.42, -0.14, 0.175),
            (7.9, -2.53, 1.42, 0.44, 0.075),
            (9.12, -3.36, 0.74, 0.84, 0.042),
            (9.55, -3.82, 0.43, 1.31, 0.026),
            (9.78, -4.16, 0.16, 1.84, 0.009),
        ],
    )
    foil(side, [(0.1, -6.8, 2.35, 0.45, 0.12), (3.25, -8.96, 0.78, 0.86, 0.049), (3.5, -9.24, 0.51, 0.92, 0.012)])
    y = side * 3.67
    z = -0.985
    ball("Pylon", (0.39, y, -0.405), (1.23, 0.128, 0.47), silver)

    def lathe(name, points, m, y=y, z=z):
        body(name, [(x, r, 0) for x, r in points], m, y, z)

    lathe("Cowl", [(-0.39, 0.59), (-0.12, 0.715), (0.45, 0.79), (1.18, 0.798), (1.54, 0.761), (1.64, 0.73)], blue)
    lathe("Intake", [(1.64, 0.73), (1.72, 0.69), (1.73, 0.648), (1.66, 0.606), (1.58, 0.60)], chrome)
    lathe("Bypass", [(1.58, 0.60), (1.2, 0.59), (1.19, 0.001)], black)
    lathe("Exhaust", [(-0.82, 0.38), (-0.39, 0.56), (-0.39, 0.59)], steel)
    lathe("Trim", [(1.40, 0.778), (1.47, 0.772)], ice)
    lathe("Spinner", [(1.22, 0.152), (1.34, 0.132), (1.45, 0.001)], silver)
    for j in range(20):
        fan = []
        for k in range(9):
            r = 0.128 + k * 0.057
            for v in (0, 1):
                a = j * pi / 10 + 0.52 * r * r + 0.28 * v
                fan.append((1.27 - 0.05 * v, y + r * cos(a), z + r * sin(a)))
        mesh("Fan", fan, [(i, i + 1, i + 3, i + 2) for i in range(0, 16, 2)], steel)


def aim(o, target):
    o.rotation_euler = (Vector(target) - o.location).to_track_quat("-Z", "Y").to_euler()


for pos, energy, size, color in [
    ((5, -8, 14), 3400, 12, (1, 0.97, 0.91)),
    ((-5, 9, 7), 4200, 10, (0.51, 0.79, 1)),
    ((9, -2, -7), 900, 9, (0.55, 0.76, 1)),
    ((-10, -4, 2), 1450, 6, (0.72, 0.88, 1)),
]:
    bpy.ops.object.light_add(type="AREA", location=pos)
    light = bpy.context.object
    light.data.energy = energy
    light.data.size = size
    light.data.color = color
    aim(light, (0, 0, 0))

bpy.ops.object.camera_add()
camera = scene.camera = bpy.context.object
camera.data.type = "ORTHO"
views = [
    ("climb", (0, 0, 0.3), (13, -31, 19), 24, -26),
    ("engine", (0.6, -3.68, -0.9), (36, -12, 4), 4.7, -9),
    ("wing", (-1, -5, 0.35), (-15, -15, 21), 13, 15),
    ("nose", (7.95, 0, 0.08), (18, -30, 9), 6.6, -10),
    ("tail", (-7.9, 0, 1.35), (-13, -28, 9), 8.6, -5),
    ("cruise", (0, 0, 0.1), (23, -26, 6), 22, -19),
]
for name, target, axis, width, bank in views:
    camera.location = Vector(target) + Vector(axis)
    aim(camera, target)
    camera.rotation_euler.rotate_axis("Z", math.radians(bank))
    camera.data.ortho_scale = width
    scene.render.filepath = f"/tmp/pilot-{name}.png"
    bpy.ops.render.render(write_still=True)
    Image.open(scene.render.filepath).save(out / f"jet-{name}.webp", quality=92)
