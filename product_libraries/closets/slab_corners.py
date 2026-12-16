"""Radius corners for slab countertops set from the countertop Options.

A laminate top's finished corners follow the Options' Corners and Corner
Radius, the same as a top drawn by Add Countertops: the front corners of
each finished end, and the back ones too when the back is open (no wall
and no back splash). The part stays one board, so each corner is a live
cut taken out of it, and the radius is recorded on it
(hb_ctop_corner_radius) for whoever cuts it.
"""
import math

import bpy

from ...units import inch

ROUND_FLAG = 'IS_SLAB_CORNER_CUTTER'
PROP_CUT = 'hb_slab_corner_cut'
# An end that keeps square corners whatever the Options say: one beside a
# refrigerator (+ "left" / "right").
PROP_SQUARE = 'hb_slab_square_'
# A radius given to this slab alone, over the Options'.
PROP_RADIUS = 'hb_slab_corner_radius'
_ROUND_MOD = 'Corner Radius'
# The cut runs out past the edges it meets, and through the top.
_OUT = inch(0.25)
# Points along each quarter arc.
_SEGMENTS = 16
# A corner keeps this much straight edge between its arc and the next.
_MIN_FLAT = inch(0.125)


def _types():
    from . import types_closets
    return types_closets


def radius_for(obj):
    """The radius a seeded slab's finished corners take: its own when it
    was given one, else the countertop Options'."""
    if obj.get(_types().PROP_SLAB_SEEDED) and PROP_RADIUS in obj:
        return max(float(obj[PROP_RADIUS]), 0.0)
    return options_radius(obj)


def set_radius(obj, value):
    """Give a slab a corner radius of its own. Typing the Options' own
    radius hands it back to them."""
    if abs(value - options_radius(obj)) < 1e-6:
        if PROP_RADIUS in obj:
            del obj[PROP_RADIUS]
    else:
        obj[PROP_RADIUS] = float(value)
    sync(obj)


def can_round(obj):
    """Whether the slab has a finished corner that can take a radius."""
    return bool(corners(obj, 1.0, 1.0, 1.0))


def options_radius(obj):
    """The radius a seeded slab's finished corners take from the
    countertop Options: 0 for square corners, a Standard (stone) room,
    or a slab that did not come from the Options."""
    from ... import hb_project
    from ..frameless.operators import ops_countertop
    if not obj.get(_types().PROP_SLAB_SEEDED):
        return 0.0
    props = hb_project.get_main_scene().hb_frameless
    if not ops_countertop.uses_laminate_rules(props):
        return 0.0
    return max(float(ops_countertop.corner_radius(props)), 0.0)


def corners(obj, run, deep, radius=None):
    """(x, y, step x, step y) of each corner to round, in the slab's own
    space (x 0..run left to right, y 0 at the back to -deep at the
    front); the steps point into the top. A corner rounds where the two
    edges meeting at it are both banded: the front or an open back, and
    a finished end. An end left raw (against a tall cabinet) or one
    beside a refrigerator (PROP_SQUARE) stays square."""
    from . import materials_closets
    if radius is None:
        radius = radius_for(obj)
    if radius <= 0.0:
        return []
    banded = materials_closets._slab_band_edges(obj) or ()
    out = []
    for side, end, x, sx in (('left', 'W1', 0.0, 1.0),
                             ('right', 'W2', run, -1.0)):
        if end not in banded or obj.get(PROP_SQUARE + side):
            continue
        for edge, y, sy in (('L2', -deep, 1.0), ('L1', 0.0, -1.0)):
            if edge in banded:
                out.append((x, y, sx, sy))
    return out


def fit_radius(radius, run, deep, count_x, count_y):
    """The radius cut down so arcs sharing an edge leave a flat between
    them: count_x corners along the length, count_y along the depth."""
    r = radius
    if count_x > 1:
        r = min(r, (run - _MIN_FLAT) / count_x)
    if count_y > 1:
        r = min(r, (deep - _MIN_FLAT) / count_y)
    return min(r, run - _MIN_FLAT, deep - _MIN_FLAT)


def _add_corner(bm, x, y, sx, sy, r, z0, z1):
    """The piece outside a radius of r at corner (x, y), as a closed
    body from z0 to z1."""
    cx, cy = x + sx * r, y + sy * r
    ring = [(x - sx * _OUT, y - sy * _OUT), (cx, y - sy * _OUT), (cx, y)]
    for i in range(1, _SEGMENTS):
        a = (math.pi / 2.0) * i / _SEGMENTS
        ring.append((cx - sx * r * math.sin(a), cy - sy * r * math.cos(a)))
    ring += [(x, cy), (x - sx * _OUT, cy)]
    # Wound counter-clockwise seen from above.
    area = sum(ring[i][0] * ring[i - 1][1] - ring[i - 1][0] * ring[i][1]
               for i in range(len(ring)))
    if area > 0.0:
        ring.reverse()
    low = [bm.verts.new((px, py, z0)) for px, py in ring]
    high = [bm.verts.new((px, py, z1)) for px, py in ring]
    # Fanned from the outside corner, which sees the whole piece.
    for i in range(1, len(ring) - 1):
        bm.faces.new((low[0], low[i + 1], low[i]))
        bm.faces.new((high[0], high[i], high[i + 1]))
    count = len(ring)
    for i in range(count):
        j = (i + 1) % count
        bm.faces.new((low[i], low[j], high[j], high[i]))


def sync(obj):
    """Round the slab's finished corners, or square them again. Returns
    the radius cut (0 when none)."""
    from . import slab_joints
    from ... import hb_types
    part = hb_types.GeoNodeCutpart(obj)
    run, deep, thick = (float(part.get_input(n))
                        for n in ('Length', 'Width', 'Thickness'))
    found = corners(obj, run, deep)
    key, build, r = None, None, 0.0
    if found:
        count_x = max(sum(1 for c in found if c[1] == y)
                      for y in {c[1] for c in found})
        count_y = max(sum(1 for c in found if c[0] == x)
                      for x in {c[0] for c in found})
        r = fit_radius(radius_for(obj), run, deep, count_x, count_y)
        if r > 0.001:
            key = [run, deep, thick, r] + [v for c in found for v in c]

            def build(bm):
                for x, y, sx, sy in found:
                    _add_corner(bm, x, y, sx, sy, r, -_OUT, thick + _OUT)
        else:
            r = 0.0
    slab_joints.set_cutter(obj, ROUND_FLAG, _ROUND_MOD, PROP_CUT, key, build)
    obj['hb_ctop_corner_radius'] = r
    return r


def sync_all(scene=None):
    """Every slab that came from the countertop Options takes their
    corners again (the Options' Corners or Corner Radius changed)."""
    scene = scene or bpy.context.scene
    types = _types()
    for obj in scene.objects:
        if (types.is_slab_countertop(obj) and obj.get(types.PROP_SLAB_SEEDED)
                and not obj.get('hb_preview')):
            sync(obj)
