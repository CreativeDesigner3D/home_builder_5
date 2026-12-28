"""Bun feet: short turned or shaped feet set under the corners of a
cabinet that stands on them instead of on a plain toe kick.

Every style is a profile table: ``profile`` is (z, h) in inches, z up
from the floor to the top of the foot at its stock ``height``, h the
half-width of the section at that height. Consecutive rows at the same z
make a step (a flat shoulder). The section decides how h is drawn:

    ROUND  -- a turning: circle of radius h
    RECT   -- square / rectangular block: half-widths (h + dx, h + dy)
    TAPER  -- block tapered on its two inner faces only: the two outer
              faces stay plumb and the inner ones lean in, so the foot
              reads square from the front and the side

Meshes are built straight into a part's local box: x in [0, width],
y in [0, depth], z in [0, height] (width runs along the cabinet front).
``outer_x`` / ``outer_y`` say which side of the box faces out of the
cabinet ('MIN' or 'MAX'); only the TAPER section is handed, the others
are symmetric. The foot is stretched in z to the height asked for and
kept at its stock footprint.
"""

import math

import bmesh
import mathutils

from ...units import inch


# Stamped on a part whose mesh carries the foot; the cutpart box is
# kept as the size carrier with its display hidden.
STATIC_TAG = 'HB_STATIC_BUN_FOOT'
STYLE_TAG = 'HB_BUN_FOOT_STYLE'

RING_SEGMENTS = 48
SMOOTH_ANGLE = math.radians(35.0)

# Square Tulip and Tulip share one shape; Tulip is the same foot cut to
# a 4 x 2-1/2 rectangle.
_TULIP_PROFILE = (
    (0.0, 0.808), (0.376, 0.827), (0.749, 0.877), (1.117, 0.957),
    (1.274, 1.004), (1.428, 1.065), (1.574, 1.137), (1.713, 1.22),
    (1.848, 1.316), (2.072, 1.502), (2.182, 1.575), (2.296, 1.635),
    (2.415, 1.682), (2.541, 1.718), (2.667, 1.74), (2.798, 1.75),
    (2.928, 1.746), (3.015, 1.731), (3.098, 1.704), (3.178, 1.663),
    (3.25, 1.609), (3.313, 1.545), (3.365, 1.472), (3.402, 1.395),
    (3.43, 1.309), (3.571, 1.309), (3.594, 1.246), (3.641, 1.202),
    (3.704, 1.185), (3.77, 1.202), (3.817, 1.246), (3.839, 1.309),
    (3.995, 1.309), (4.003, 1.411), (4.024, 1.476), (4.057, 1.538),
    (4.107, 1.595), (4.166, 1.639), (4.231, 1.669), (4.304, 1.686),
    (4.377, 1.687), (4.448, 1.672), (4.517, 1.643), (4.575, 1.601),
    (4.625, 1.547),
)

# Keys are stable identifiers (append only -- files store the key).
STYLES = {
    'NOUVEAU': {
        'name': "Nouveau", 'section': 'RECT', 'height': 4.0,
        'profile': (
            (0.0, 1.125), (2.562, 1.906), (2.562, 1.813), (2.656, 1.813),
            (2.736, 1.641), (2.906, 1.563), (3.048, 1.421), (3.245, 1.421),
            (3.331, 1.506), (3.388, 1.584), (3.408, 1.875), (3.5, 1.875),
            (3.5, 2.0), (4.0, 2.0),
        ),
    },
    'APEX': {
        'name': "Apex", 'section': 'TAPER', 'height': 4.0,
        'profile': ((0.0, 0.6875), (4.0, 1.375)),
    },
    'SQUARE_LILLE': {
        'name': "Square Lille", 'section': 'RECT', 'height': 4.5,
        'profile': (
            (0.0, 1.238), (0.019, 1.307), (0.088, 1.382), (0.239, 1.396),
            (0.343, 1.373), (0.443, 1.32), (0.501, 1.269), (0.587, 1.134),
            (0.702, 1.118), (0.744, 1.04), (0.811, 0.988), (0.897, 0.966),
            (0.983, 0.981), (1.34, 1.288), (1.495, 1.404), (1.658, 1.511),
            (1.826, 1.607), (2.0, 1.693), (2.36, 1.831), (2.736, 1.924),
            (2.962, 1.943), (3.185, 1.92), (3.295, 1.893), (3.506, 1.808),
            (3.603, 1.751), (3.781, 1.612), (3.85, 1.624), (3.875, 1.773),
            (3.942, 1.882), (3.989, 1.926), (4.101, 1.984), (4.166, 1.998),
            (4.294, 1.989), (4.411, 1.935), (4.5, 1.845),
        ),
    },
    'CRAFTSMAN': {
        'name': "Craftsman", 'section': 'ROUND', 'height': 4.5,
        'profile': (
            (0.0, 0.888), (0.091, 0.912), (0.25, 0.985), (0.315, 1.069),
            (0.39, 1.215), (0.602, 1.215), (0.723, 1.34), (0.855, 1.446),
            (1.004, 1.537), (1.161, 1.606), (1.324, 1.655), (1.494, 1.682),
            (1.667, 1.687), (1.836, 1.669), (2.005, 1.63), (2.165, 1.569),
            (2.316, 1.489), (2.456, 1.389), (2.583, 1.271), (2.802, 1.271),
            (2.847, 1.096), (2.887, 1.037), (2.94, 0.973), (3.009, 0.925),
            (3.089, 0.898), (3.171, 0.892), (3.25, 0.904), (3.326, 0.939),
            (3.39, 0.979), (3.472, 1.122), (3.687, 1.122), (3.702, 1.277),
            (3.726, 1.322), (3.763, 1.355), (3.811, 1.375), (4.5, 1.375),
        ),
    },
    'KENSINGTON': {
        'name': "Kensington", 'section': 'RECT', 'height': 4.5,
        'profile': (
            (0.0, 1.34), (0.352, 1.425), (0.711, 1.479), (1.073, 1.5),
            (1.152, 1.496), (1.304, 1.463), (1.378, 1.434), (1.699, 1.235),
            (1.905, 1.16), (2.124, 1.13), (2.149, 1.235), (2.213, 1.319),
            (2.257, 1.35), (2.357, 1.379), (2.412, 1.377), (2.512, 1.34),
            (2.586, 1.267), (2.626, 1.167), (2.884, 1.251), (3.124, 1.375),
            (3.25, 1.375), (3.25, 1.5), (4.5, 1.5),
        ),
    },
    'TULIP': {
        'name': "Tulip", 'section': 'RECT', 'height': 4.625,
        'dx': 0.25, 'dy': -0.5,
        'profile': _TULIP_PROFILE,
    },
    'SQUARE_TULIP': {
        'name': "Square Tulip", 'section': 'RECT', 'height': 4.625,
        'profile': _TULIP_PROFILE,
    },
    'FURNITURE': {
        'name': "Furniture", 'section': 'ROUND', 'height': 4.625,
        'profile': (
            (0.0, 0.813), (0.478, 0.873), (0.713, 0.925), (0.945, 0.993),
            (1.168, 1.077), (1.387, 1.177), (1.595, 1.291), (2.106, 1.627),
            (2.231, 1.684), (2.359, 1.723), (2.491, 1.745), (2.623, 1.75),
            (2.756, 1.737), (2.886, 1.706), (3.007, 1.661), (3.124, 1.599),
            (3.228, 1.525), (3.374, 1.381), (3.524, 1.38), (3.553, 1.318),
            (3.653, 1.265), (3.713, 1.262), (3.769, 1.28), (3.851, 1.355),
            (3.999, 1.355), (4.037, 1.446), (4.093, 1.523), (4.169, 1.587),
            (4.257, 1.628), (4.352, 1.648), (4.449, 1.643), (4.541, 1.615),
            (4.625, 1.565),
        ),
    },
}

DEFAULT_STYLE = 'NOUVEAU'


# Casters stand in the same corner slots as bun feet, under a cabinet
# left open underneath. Keys are stable (files store them). Inches:
# overall height floor to the underside of the cabinet, mounting plate
# footprint (width along the cabinet front, depth front to back), wheel
# diameter and tread width. ``lock`` adds the brake pedal at the front;
# ``leveler`` adds the padded leveling foot beside the wheel. ``swing`` is
# the room the wheel needs around the middle of the plate to turn all the
# way round (it trails 5/8" behind the pivot), ``blocking`` the depth of
# the boards the plate is screwed to.
CASTERS = {
    'LOCKING': {
        'name': "Standard Locking", 'height': 3.875,
        'plate': (1.6875, 1.6875), 'wheel': 2.875, 'tread': 1.0,
        'lock': True, 'leveler': False, 'swing': 2.15625, 'blocking': 3.0,
    },
    'NON_LOCKING': {
        'name': "Standard Non-Locking", 'height': 3.875,
        'plate': (1.6875, 1.6875), 'wheel': 2.875, 'tread': 1.0,
        'lock': False, 'leveler': False, 'swing': 2.15625, 'blocking': 3.0,
        # Set higher or lower on the cabinet by the blocking above it,
        # behind a bottom rail that comes down to the reveal asked for.
        'adjusts': True,
    },
    # Set down on its leveling pad, which lifts the wheel 3/8" off the
    # floor: 3-5/8" floor to plate standing, 3-1/4" when rolled.
    'HEAVY_DUTY': {
        'name': "Heavy Duty (HDC)", 'height': 3.625,
        'plate': (3.375, 3.9375), 'wheel': 2.0, 'tread': 1.25,
        'lock': False, 'leveler': True, 'wheel_lift': 0.375,
        'blocking': 5.0,
    },
}
# Blocking is layers of 1/4", 1/2" and 3/4" plywood.
BLOCKING_STEP = inch(0.25)
BLOCKING_STOCK_STEPS = 3
CASTER_TAG = 'HB_CASTER'


def is_caster(style_key):
    return style_key in CASTERS


def caster_adjusts(style_key):
    """True for a caster whose bottom rail and reveal to the floor are
    set on the cabinet, its own height staying what it is."""
    return bool(CASTERS.get(style_key, {}).get('adjusts'))


def caster_swing(style_key):
    """Room a caster needs around the middle of its plate to turn, or 0
    for one that isn't checked."""
    return inch(CASTERS.get(style_key, {}).get('swing', 0.0))


def wheel_top(style_key):
    c = CASTERS[style_key]
    return inch(c['wheel'] + c.get('wheel_lift', 0.0))


def blocking_depth(style_key):
    return inch(CASTERS[style_key]['blocking'])


def stock_layers(thickness):
    """The plywood, thickest first, that adds up to ``thickness`` in the
    fewest pieces; () when none does."""
    steps = int(round(thickness / BLOCKING_STEP))
    if steps < 1 or abs(steps * BLOCKING_STEP - thickness) > inch(1.0 / 64.0):
        return ()
    count = -(-steps // BLOCKING_STOCK_STEPS)
    whole, extra = divmod(steps, count)
    return tuple((whole + (i < extra)) * BLOCKING_STEP for i in range(count))


def caster_items():
    """EnumProperty items for the cabinet's caster option."""
    return [('NONE', "None", "No casters")] + [
        (key, c['name'], "") for key, c in CASTERS.items()]


def style_items():
    """EnumProperty items, in display order."""
    return [(key, s['name'], "") for key, s in STYLES.items()]


def _style(style_key):
    return STYLES.get(style_key) or STYLES[DEFAULT_STYLE]


def stock_height(style_key):
    """The foot's (or caster's) stock height (meters)."""
    if style_key in CASTERS:
        return inch(CASTERS[style_key]['height'])
    return inch(_style(style_key)['height'])


def footprint(style_key):
    """(width, depth) of the foot's widest section (meters); width runs
    along the cabinet front."""
    if style_key in CASTERS:
        w, d = CASTERS[style_key]['plate']
        return inch(w), inch(d)
    s = _style(style_key)
    h = max(r for _z, r in s['profile'])
    if s['section'] == 'TAPER':
        return inch(2.0 * h), inch(2.0 * h)
    return (inch(2.0 * (h + s.get('dx', 0.0))),
            inch(2.0 * (h + s.get('dy', 0.0))))


def _ring(style, h, width, depth):
    """One section of the foot as a closed loop of (x, y) in the box,
    for the canonical hand (outer faces at x = 0 and y = 0)."""
    sec = style['section']
    cx, cy = width / 2.0, depth / 2.0
    if sec == 'ROUND':
        return [(cx + h * math.cos(a), cy + h * math.sin(a))
                for a in (2.0 * math.pi * i / RING_SEGMENTS
                          for i in range(RING_SEGMENTS))]
    if sec == 'TAPER':
        x0, x1, y0, y1 = 0.0, 2.0 * h, 0.0, 2.0 * h
    else:
        hx = h + inch(style.get('dx', 0.0))
        hy = h + inch(style.get('dy', 0.0))
        x0, x1, y0, y1 = cx - hx, cx + hx, cy - hy, cy + hy
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def build_bun_foot(mesh, style_key, height, outer_x='MIN', outer_y='MIN'):
    """Regenerate ``mesh`` as a ``style_key`` foot filling the box
    [0, width] x [0, depth] x [0, height] (width / depth from
    ``footprint``). The profile is stretched to ``height``."""
    style = _style(style_key)
    width, depth = footprint(style_key)
    zscale = height / inch(style['height'])

    bm = bmesh.new()
    rings = []
    for z, h in style['profile']:
        z = inch(z) * zscale
        rings.append([bm.verts.new((x, y, z))
                      for x, y in _ring(style, inch(h), width, depth)])
    for lower, upper in zip(rings, rings[1:]):
        n = len(lower)
        for j in range(n):
            k = (j + 1) % n
            bm.faces.new((lower[j], lower[k], upper[k], upper[j]))
    bm.faces.new(list(reversed(rings[0])))
    bm.faces.new(rings[-1])
    # Steps leave coincident rings at a shoulder's inner edge only when
    # the profile repeats a row; merge any doubles so the shell is clean.
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-6)

    flip_x = outer_x == 'MAX'
    flip_y = outer_y == 'MAX'
    if flip_x or flip_y:
        for v in bm.verts:
            x, y, z = v.co
            v.co = (width - x if flip_x else x,
                    depth - y if flip_y else y, z)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    for f in bm.faces:
        f.smooth = True
    bm.to_mesh(mesh)
    bm.free()
    # Turnings and curved block faces shade smooth; the block's corners
    # and shoulders stay crisp.
    try:
        mesh.set_sharp_from_angle(angle=SMOOTH_ANGLE)
    except AttributeError:
        pass
    mesh.update()


def _box(bm, x0, x1, y0, y1, z0, z1):
    bmesh.ops.create_cube(bm, size=1.0, matrix=mathutils.Matrix.LocRotScale(
        ((x0 + x1) / 2.0, (y0 + y1) / 2.0, (z0 + z1) / 2.0), None,
        (x1 - x0, y1 - y0, z1 - z0)))


def _cylinder(bm, radius, length, center, axis):
    """A closed cylinder; ``axis`` 'X' (a wheel) or 'Z' (a post / pad)."""
    rot = (mathutils.Euler((0.0, math.pi / 2.0, 0.0)).to_matrix().to_4x4()
           if axis == 'X' else mathutils.Matrix.Identity(4))
    mat = mathutils.Matrix.Translation(center) @ rot
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False,
                          segments=RING_SEGMENTS // 2, radius1=radius,
                          radius2=radius, depth=length, matrix=mat)


def build_caster(mesh, caster_key, height):
    """Regenerate ``mesh`` as a plate caster filling the box
    [0, width] x [0, depth] x [0, height]: mounting plate at the top,
    swivel fork, wheel on the floor; the brake pedal faces the front
    (y = 0), and a heavy duty caster carries its leveling pad beside
    the wheel. The plate stays 1/4" thick; the fork takes up any
    difference between ``height`` and the stock height."""
    c = CASTERS[caster_key]
    width, depth = footprint(caster_key)
    plate = inch(0.25)
    wheel_r = inch(c['wheel']) / 2.0
    tread = inch(c['tread'])
    cx, cy = width / 2.0, depth / 2.0
    if c['leveler']:
        cy = depth - inch(0.5)     # wheel at the back, pad in the middle
    top = height
    bm = bmesh.new()
    # Mounting plate.
    _box(bm, 0.0, width, 0.0, depth, top - plate, top)
    # Swivel bearing under the plate.
    _cylinder(bm, min(width, depth) * 0.3, inch(0.25),
              (width / 2.0, depth / 2.0, top - plate - inch(0.125)), 'Z')
    # Fork: two cheeks either side of the wheel, from the axle up.
    gap = tread / 2.0 + inch(0.06)
    cheek = inch(0.125)
    fork_y = min(wheel_r * 0.7, cy, depth - cy)
    for side in (-1.0, 1.0):
        x0 = cx + side * gap
        x1 = x0 + side * cheek
        _box(bm, min(x0, x1), max(x0, x1), cy - fork_y, cy + fork_y,
             wheel_r + inch(c.get('wheel_lift', 0.0)) - inch(0.25), top - plate - inch(0.25))
    # Wheel on the floor (held off it by a leveling pad that is down).
    lift = inch(c.get('wheel_lift', 0.0))
    _cylinder(bm, wheel_r, tread, (cx, cy, wheel_r + lift), 'X')
    if c['lock']:
        # Brake pedal in front of the wheel, just under the plate.
        _box(bm, cx - inch(0.4), cx + inch(0.4), 0.0, inch(0.45),
             top - plate - inch(0.85), top - plate - inch(0.5))
    if c['leveler']:
        # Leveling foot: threaded post down to a padded disc on the floor.
        px, py = width / 2.0, depth / 2.0
        pad_r = inch(0.9)
        _cylinder(bm, inch(0.25), top - plate - inch(0.5),
                  (px, py, inch(0.5) + (top - plate - inch(0.5)) / 2.0), 'Z')
        _cylinder(bm, pad_r, inch(0.5), (px, py, inch(0.25)), 'Z')
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


# ----------------------------------------------------------------------
# Cutpart hand-off
# ----------------------------------------------------------------------
def _cutpart_mod(obj):
    mod_name = getattr(getattr(obj, 'home_builder', None), 'mod_name', '')
    mod = obj.modifiers.get(mod_name) if mod_name else None
    if mod is not None:
        return mod
    for mod in obj.modifiers:
        if (mod.type == 'NODES' and mod.node_group
                and mod.node_group.name == 'GeoNodeCutpart'):
            return mod
    return None


_FOOT_PREFIX = 'Bun Foot '
_CASTER_PREFIX = 'Caster '


def _name_for_kind(obj, caster):
    """Name the corner part for what it is (part lists, cut lists and
    the inspector show it): 'Caster Front Left' on casters, 'Bun Foot
    Front Left' on feet. Only the generated prefix is swapped, so a
    name typed by hand is left alone."""
    old, new = ((_FOOT_PREFIX, _CASTER_PREFIX) if caster
                else (_CASTER_PREFIX, _FOOT_PREFIX))
    if obj.name.startswith(old):
        obj.name = new + obj.name[len(old):]


def fit_cutpart(obj, style_key, height, outer_x='MIN', outer_y='MIN'):
    """Draw a foot into an unrotated cutpart: the cutpart keeps the box
    (Length = width along X, Width = depth along Y, Thickness = height
    along Z) for downstream reads, its display is hidden and the mesh
    carries the foot. Rebuilt only when the style, height or hand
    changed. Returns the (width, depth) the box was sized to."""
    from ... import hb_types
    width, depth = footprint(style_key)
    part = hb_types.GeoNodeCutpart(obj)
    part.set_input('Length', width)
    part.set_input('Width', depth)
    part.set_input('Thickness', height)

    caster = style_key in CASTERS
    if caster:
        # A caster is the same on every corner: the pedal faces front.
        outer_x = outer_y = 'MIN'
    sig = '%s|%.6f|%s|%s' % (style_key, height, outer_x, outer_y)
    if caster:
        sig += '|%.6f|%.6f|%g' % (width, depth,
                                  CASTERS[style_key]['wheel'])
    if obj.get(STATIC_TAG) != sig or len(obj.data.vertices) == 0:
        if caster:
            build_caster(obj.data, style_key, height)
        else:
            build_bun_foot(obj.data, style_key, height, outer_x, outer_y)
        obj[STATIC_TAG] = sig
    if caster:
        obj[CASTER_TAG] = style_key
        if STYLE_TAG in obj:
            del obj[STYLE_TAG]
    else:
        obj[STYLE_TAG] = style_key
        if CASTER_TAG in obj:
            del obj[CASTER_TAG]
    _name_for_kind(obj, caster)
    mod = _cutpart_mod(obj)
    if mod is not None:
        mod.show_viewport = False
        mod.show_render = False
    return width, depth


def caster_material():
    """Dark grey finish shared by every caster (not the cabinet wood)."""
    import bpy
    mat = bpy.data.materials.get('HB Caster')
    if mat is None:
        mat = bpy.data.materials.new('HB Caster')
        mat.diffuse_color = (0.06, 0.06, 0.06, 1.0)
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get('Principled BSDF')
        if bsdf is not None:
            bsdf.inputs['Base Color'].default_value = (0.06, 0.06, 0.06, 1.0)
            bsdf.inputs['Roughness'].default_value = 0.45
    return mat


def set_material(obj, mat):
    """The hidden cutpart can't paint the foot; put the finish on the
    mesh's own slot."""
    if mat is None or obj.type != 'MESH':
        return
    me = obj.data
    if len(me.materials) == 0:
        me.materials.append(mat)
    else:
        me.materials[0] = mat
