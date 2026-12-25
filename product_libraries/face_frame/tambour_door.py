"""Tambour doors: a face frame opening closed by slats that roll up into the
cabinet.

The slats run across the opening behind the face frame, their ends in a
track routed into the cabinet sides, over a taller rail with a finger pull
along its bottom front edge. The track goes up behind the frame, turns back
under the top and, where the door is longer than the cabinet is deep, down
the back. Enough slats are built to fill the opening above the rail and keep
the top one out of sight behind the frame, so no partial slat shows.

The slats and the rail are plain meshes rebuilt with the opening's other
fronts. The opening's swing_percent rolls the door up.
"""

import math

import bpy

from ... import hb_utils
from ...units import inch

ROLE_SLATS = 'TAMBOUR_DOOR_SLATS'
ROLE_RAIL = 'TAMBOUR_DOOR_RAIL'
ROLES = (ROLE_SLATS, ROLE_RAIL)

# The product's limits: the widest opening, the least rail above it.
MAX_OPENING_WIDTH = inch(39.0)
MIN_RAIL_ABOVE = inch(3.0)
# What the opening records for the drawings and checks to read (meters).
RAIL_ABOVE_KEY = 'HB_TAMBOUR_RAIL_ABOVE'

TRACK_RADIUS = inch(2.0)        # centerline of its turns
TRACK_CLEAR = inch(0.25)        # track to the top and to the back
END_PLAY = inch(1.0 / 16.0)     # each slat end, in the track
EDGE_RADIUS = inch(0.125)       # both front edges of a slat
PULL_HEIGHT = inch(0.5)
PULL_DEPTH = inch(0.375)


def _slat_outline(width, thickness):
    """(out, up) outline of a slat about its centre, ``out`` toward the
    room, the two front edges eased."""
    hw, ht = width / 2.0, thickness / 2.0
    r = min(EDGE_RADIUS, hw * 0.9, thickness * 0.9)
    points = [(-ht, hw), (-ht, -hw)]
    for start, cz in ((-90.0, -hw + r), (0.0, hw - r)):
        for i in range(4):
            a = math.radians(start + 30.0 * i)
            points.append((ht - r + r * math.cos(a), cz + r * math.sin(a)))
    return points


def _rail_outline(height, thickness):
    """(out, up) outline of the bottom rail about the middle of its bottom,
    the finger pull coved out of the front."""
    ht = thickness / 2.0
    depth = min(PULL_DEPTH, thickness * 0.6)
    up = min(PULL_HEIGHT, height * 0.6)
    points = [(-ht, height), (-ht, 0.0)]
    for i in range(7):
        a = math.radians(15.0 * i)
        points.append((ht - depth * math.cos(a), up * math.sin(a)))
    points.append((ht, height))
    return points


def _path(length, z0, y0, y_back, z_top):
    """(y, z, angle) on the track's centerline, ``length`` up from the
    bottom of the opening. ``angle`` turns from 0 going up, through 90
    degrees running back, to 180 going down."""
    radius = max(min(TRACK_RADIUS, (y_back - y0) / 2.0, z_top - z0),
                 inch(0.25))
    quarter = radius * math.pi / 2.0
    up = z_top - radius - z0
    across = max(y_back - y0 - 2.0 * radius, 0.0)
    if length <= up:
        return y0, z0 + length, 0.0
    length -= up
    if length <= quarter:
        a = length / radius
        return (y0 + radius * (1.0 - math.cos(a)),
                z_top - radius * (1.0 - math.sin(a)), a)
    length -= quarter
    if length <= across:
        return y0 + radius + length, z_top, math.pi / 2.0
    length -= across
    if length <= quarter:
        a = length / radius
        return (y_back - radius * (1.0 - math.sin(a)),
                z_top - radius * (1.0 - math.cos(a)), math.pi / 2.0 + a)
    length -= quarter
    return y_back, z_top - radius - length, math.pi


def slat_count(opening_height, op):
    """Slats above the rail: the opening filled, and one more behind the
    frame."""
    above = max(opening_height - op.tambour_rail_height, 0.0)
    return int(math.floor(above / op.tambour_slat_width + 1e-4)) + 1


def _extrude(outlines, x0, x1):
    """One mesh of closed (y, z) outlines run from x0 to x1."""
    verts, faces = [], []
    for loop in outlines:
        b, n = len(verts), len(loop)
        verts += [(x, y, z) for x in (x0, x1) for y, z in loop]
        faces += [list(range(b, b + n)),
                  list(range(b + 2 * n - 1, b + n - 1, -1))]
        faces += [[b + i, b + n + i, b + n + (i + 1) % n, b + (i + 1) % n]
                  for i in range(n)]
    return verts, faces


def _part(opening, role, name, verts, faces):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = hb_utils.new_object(name, mesh)
    for coll in opening.users_collection:
        coll.objects.link(obj)
        break
    obj.parent = opening
    obj['hb_part_role'] = role
    obj['IS_FINISHED'] = True
    return obj


def _rail_above(rect, layout, bay_index):
    """Width of the frame member over the opening."""
    if rect.get('mid_rail_top'):
        return rect['mid_rail_top']
    if bay_index is None:
        return 0.0
    return layout.bays[bay_index]['top_rail_width']


def build(opening, layout, rect, op, bay_index):
    """The slats and rail of a tambour door in ``rect``. The caller has
    removed the last ones."""
    from . import solver_face_frame as solver
    z0 = rect['reveal_bottom']
    height = rect['cage_dim_z'] - rect['reveal_top'] - z0
    above = _rail_above(rect, layout, bay_index)
    opening[RAIL_ABOVE_KEY] = above
    if height <= op.tambour_rail_height or rect['cage_dim_x'] <= inch(2.0):
        return
    # The cage stops at a mid rail; the space behind it is open up to the
    # shelf that sits on top of it.
    z_top = rect['cage_dim_z']
    if rect.get('mid_rail_top'):
        z_top += max(above - solver._backing_thickness_for_role(
            layout, solver._AXIS_TO_BACKING_ROLE['H']), 0.0)
    half = max(op.tambour_track_width, op.tambour_slat_thickness) / 2.0
    y0 = op.tambour_track_setback + half
    y_back = max(rect['cage_dim_y'] - TRACK_CLEAR - half, y0 + inch(1.0))
    z_top -= TRACK_CLEAR + half

    rail_h = op.tambour_rail_height
    # The rail stays on the straight run: up to where the track turns.
    straight = z_top - min(TRACK_RADIUS, (y_back - y0) / 2.0) - z0
    travel = max(min(height, straight - rail_h), 0.0) * op.swing_percent

    slat = _slat_outline(op.tambour_slat_width, op.tambour_slat_thickness)
    loops = []
    for i in range(slat_count(height, op)):
        y, z, a = _path(rail_h + travel + (i + 0.5) * op.tambour_slat_width,
                        z0, y0, y_back, z_top)
        ca, sa = math.cos(a), math.sin(a)
        loops.append([(y - out * ca + up * sa, z + out * sa + up * ca)
                      for out, up in slat])
    into = max(op.tambour_track_depth - END_PLAY, 0.0)
    _part(opening, ROLE_SLATS, 'Tambour Door Slats',
          *_extrude(loops, -into, rect['cage_dim_x'] + into))

    rail = [(y0 - out, z0 + travel + up) for out, up in
            _rail_outline(rail_h, op.tambour_rail_thickness)]
    _part(opening, ROLE_RAIL, 'Tambour Door Rail',
          *_extrude([rail], END_PLAY, rect['cage_dim_x'] - END_PLAY))
