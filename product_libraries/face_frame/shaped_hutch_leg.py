"""Shaped hutch legs: a dropped upper end cut to a decorative profile.

In place of the straight leg (side and end stile both running down to the
counter), the end stile stops at the box and the side carries on alone,
cut to the shop template's curve and standing on an applied foot moulding.
The side stays one board. Below the box it reaches the front of the face
frame; above, it is cut back to sit behind the end stile as any side does.

The template is a leg 12" deep and 17 1/2" from the box bottom down to the
moulding. The cutout keeps its shape and is scaled in depth and height to
the leg it is cut in. Only a finished end takes one: the moulding runs
past the leg on both sides, which a paneled end or a wall leaves no room
for.
"""

import math

import bmesh
import bpy

from ... import hb_utils
from ...units import inch
from . import support_leg

FOOT_HEIGHT = support_leg.MOULDING_HEIGHT
FOOT_PROJECTION = support_leg.MOULDING_PROJECTION
# Shorter than this there is no leg to shape.
MIN_LEG = inch(4.0)

ROLE_FOOT = 'HUTCH_LEG_FOOT'
ROLE_CUTTER = 'HUTCH_LEG_CUTTER'
MOD_NAME = 'Shaped Hutch Leg'
SIDE_KEY = 'hb_hutch_leg_side'

_DEPTH, _HEIGHT = 12.0, 17.5
# The large curve: half an ellipse centred on the leg's front edge.
_CURVE_BACK, _CURVE_HALF = 8.868, 7.723
_CURVE_END = 1.25           # back from the front where it stops
_STEP_TOP, _STEP_BOTTOM = 2.1314, 1.25      # up from the leg's bottom
# The rounded toe below the step.
_TOE_X, _TOE_Z, _TOE_R = 1.147, 0.103, 1.152


def _on(cab, side):
    return bool(getattr(cab, f'{side.lower()}_shaped_hutch_leg', False))


def blocked(cab, side):
    """Why an end asked for a shaped leg keeps its straight one: 'ENDS'
    (not a finished end), 'ANGLED', 'SHORT', or '' when it takes it or
    was not asked for one."""
    side = side.lower()
    if (cab.cabinet_type != 'UPPER' or not _on(cab, side)
            or not getattr(cab, f'extend_{side}_end_down', False)):
        return ''
    from . import island_pair
    if (getattr(cab, f'{side}_finished_end_condition') != 'FINISHED'
            or island_pair.applied_end(cab.id_data, side.upper())):
        return 'ENDS'
    if (cab.unlock_left_depth or cab.unlock_right_depth
            or getattr(cab, f'extend_back_{side}', 0.0)):
        return 'ANGLED'
    if getattr(cab, f'extend_{side}_end_down_amount') - FOOT_HEIGHT < MIN_LEG:
        return 'SHORT'
    return ''


def active(cab, side):
    """True when this end is built with a shaped leg."""
    side = side.lower()
    return (cab.cabinet_type == 'UPPER' and _on(cab, side)
            and getattr(cab, 'corner_type', 'NONE') == 'NONE'
            and bool(getattr(cab, f'extend_{side}_end_down', False))
            and not blocked(cab, side))


def leg_outline(depth, height):
    """The leg's front edge as (back from the front, up from the bottom),
    from the box bottom down to the toe."""
    sx, sz = depth / _DEPTH, height / _HEIGHT
    end = math.pi - math.asin(_CURVE_END / _CURVE_BACK)
    points = []
    steps = 48
    for i in range(steps + 1):
        t = end * i / steps
        points.append((_CURVE_BACK * math.sin(t),
                       _HEIGHT - _CURVE_HALF * (1.0 - math.cos(t))))
    points[-1] = (_CURVE_END, _STEP_TOP)
    points.append((_CURVE_END, _STEP_BOTTOM))
    start = math.atan2(_STEP_BOTTOM - _TOE_Z, _TOE_X - _CURVE_END)
    stop = math.atan2(-_TOE_Z, _TOE_X)
    for i in range(1, 13):
        a = start + (stop - start) * i / 12
        points.append((_TOE_X - _TOE_R * math.cos(a),
                       _TOE_Z + _TOE_R * math.sin(a)))
    points[-1] = (0.0, 0.0)
    return [(x * sx, z * sz) for x, z in points]


def _cut_loop(depth, height, frame, top):
    """What comes off the side board, as a closed loop in the same frame:
    everything in front of the leg's edge, and the ``frame`` thickness in
    front of the box above it."""
    outline = leg_outline(depth, height)
    clear = inch(1.5)
    i = next(i for i, (x, _z) in enumerate(outline) if x > frame)
    (x0, z0), (x1, z1) = outline[i - 1], outline[i]
    at = z0 + (z1 - z0) * (frame - x0) / (x1 - x0)
    return ([(frame, top + clear), (frame, at)] + outline[i:]
            + [(-clear, 0.0), (-clear, top + clear)])


def _find(root, role, side):
    return next((c for c in root.children if c.get('hb_part_role') == role
                 and c.get(SIDE_KEY) == side), None)


def _remove(obj):
    if obj is None:
        return
    mesh = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if mesh is not None and mesh.users == 0:
        bpy.data.meshes.remove(mesh)


def _mesh_child(root, role, side, name):
    obj = _find(root, role, side)
    if obj is None:
        obj = hb_utils.new_object(name, bpy.data.meshes.new(name))
        for coll in root.users_collection:
            coll.objects.link(obj)
            break
        obj.parent = root
        obj['hb_part_role'] = role
        obj[SIDE_KEY] = side
    return obj


def _fill(obj, verts, faces):
    obj.data.clear_geometry()
    obj.data.from_pydata(verts, [], faces)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def apply(root, layout, side, part):
    """Shape one end's side board ``part`` and stand it on its moulding,
    or take both off an end that has a straight leg."""
    from . import solver_face_frame as solver
    from ...hb_types import GeoNodeCutpart
    if not solver.has_shaped_leg(layout, side) or part is None:
        _remove(_find(root, ROLE_FOOT, side))
        cutter = _find(root, ROLE_CUTTER, side)
        if cutter is not None:
            mod = part.modifiers.get(MOD_NAME) if part is not None else None
            if mod is not None:
                part.modifiers.remove(mod)
            _remove(cutter)
        return

    left = side == 'LEFT'
    pos = (solver.left_side_position if left
           else solver.right_side_position)(layout)
    length, width, thickness = (solver.left_side_dims if left
                                else solver.right_side_dims)(layout)
    depth = width + layout.fft
    front = pos[1] - depth
    x0 = pos[0] if left else pos[0] - thickness
    height = solver.ends_down_drop(layout, side) - FOOT_HEIGHT

    if not part.get('IS_MANUAL_PART'):
        GeoNodeCutpart(part).set_input('Width', depth)

    cutter = _mesh_child(root, ROLE_CUTTER, side,
                         'Hutch Leg Cutter ' + side.title())
    cutter.display_type = 'WIRE'
    cutter.hide_viewport = True
    cutter.hide_render = True
    loop = _cut_loop(depth, height, layout.fft, length)
    n = len(loop)
    verts = [(x, front + back, pos[2] + up)
             for x in (x0 - inch(1.0), x0 + thickness + inch(1.0))
             for back, up in loop]
    faces = [list(range(n)), list(range(2 * n - 1, n - 1, -1))]
    faces += [[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)]
    _fill(cutter, verts, faces)
    mod = part.modifiers.get(MOD_NAME)
    if mod is None:
        mod = part.modifiers.new(name=MOD_NAME, type='BOOLEAN')
        mod.operation = 'DIFFERENCE'
        mod.solver = 'EXACT'
    if mod.object is not cutter:
        mod.object = cutter

    foot = _mesh_child(root, ROLE_FOOT, side,
                       'Hutch Leg Foot ' + side.title())
    foot['IS_FINISHED'] = True
    foot.hide_viewport = part.hide_viewport
    foot.hide_render = part.hide_render
    foot.location = (x0, pos[1], pos[2] - FOOT_HEIGHT)
    _fill(foot, *support_leg.moulding_mesh(thickness, depth))
