"""Where a wood top's seam lines up with the cabinets around it.

A seam wants to land where two cabinets meet, so it is carried on both
sides. The edges offered are the sides of every cabinet the top sits on
or stands against, read in the top's own frame.
"""

import math

from mathutils import Vector

from ... import hb_placement, hb_types
from ...units import inch
from ..common import countertop_common
from . import wood_top_shape

# How close a cabinet has to come, up or across, to count as under or
# beside the top.
_REACH = inch(1.0)
# A seam this close to either end of the top is no seam.
END_CLEAR = inch(1.0)


def _local_box(cage):
    c = hb_types.GeoNodeCage(cage)

    def span(dim, mirror):
        size = c.get_input(dim)
        flipped = c.has_input(mirror) and c.get_input(mirror)
        return (-size, 0.0) if flipped else (0.0, size)

    return (span('Dim X', 'Mirror X'), span('Dim Y', 'Mirror Y'),
            span('Dim Z', 'Mirror Z'))


def _footprints(top, outline, scene):
    """Plan corners, in the top's frame, of each cabinet under or beside
    the top."""
    x0, x1, y0, y1 = wood_top_shape.bounds(outline)
    z0, z1 = 0.0, float(top.wood_top.thickness)
    inv = countertop_common.world_matrix(top).inverted_safe()
    for obj in scene.objects:
        if not any(m in obj for m in hb_placement.CABINET_MARKERS):
            continue
        try:
            xs, ys, zs = _local_box(obj)
        except Exception:
            continue
        m = inv @ countertop_common.world_matrix(obj)
        base = [m @ Vector((x, y, zs[0]))
                for x, y in ((xs[0], ys[0]), (xs[1], ys[0]),
                             (xs[1], ys[1]), (xs[0], ys[1]))]
        low = min(p.z for p in base)
        high = (m @ Vector((xs[0], ys[0], zs[1]))).z
        if low > z1 + _REACH or high < z0 - _REACH:
            continue
        if (min(p.x for p in base) > x1 + _REACH
                or max(p.x for p in base) < x0 - _REACH
                or min(p.y for p in base) > y1 + _REACH
                or max(p.y for p in base) < y0 - _REACH):
            continue
        yield [(p.x, p.y) for p in base]


def seam_stops(top, outline, scene, direction):
    """Where a seam running along ``direction`` (a unit vector in the
    top's frame) meets a cabinet's side: distances along the normal
    (direction[1], -direction[0]), sorted. Stops too near either end of
    the top are left out."""
    if len(outline) < 3:
        return []
    n = (direction[1], -direction[0])
    along = [p[0] * n[0] + p[1] * n[1] for p in outline]
    low, high = min(along) + END_CLEAR, max(along) - END_CLEAR
    out = []
    for corners in _footprints(top, outline, scene):
        for i, a in enumerate(corners):
            b = corners[(i + 1) % len(corners)]
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            if length < 1e-6:
                continue
            cross = ((b[0] - a[0]) * direction[1]
                     - (b[1] - a[1]) * direction[0]) / length
            if abs(cross) > 0.01:      # not running with the seam
                continue
            at = a[0] * n[0] + a[1] * n[1]
            if low - 1e-6 <= at <= high + 1e-6 \
                    and not any(abs(at - v) < inch(1.0 / 32) for v in out):
                out.append(at)
    return sorted(out)


def snapped(point, direction, stops, reach):
    """``point`` moved across the seam onto the nearest stop within
    ``reach``, and whether it moved onto one."""
    n = (direction[1], -direction[0])
    at = point[0] * n[0] + point[1] * n[1]
    near = min(stops, key=lambda v: abs(v - at), default=None)
    if near is None or abs(near - at) > reach:
        return point, False
    d = near - at
    return (point[0] + n[0] * d, point[1] + n[1] * d), True
