"""Desk support legs: which is which, the curved leg's side profile and its
applied foot moulding.

The curved profile follows a shop template 21" deep at the top, 9" at the foot
and 33 3/4" high: a 1" front edge at the top, a 4" arc, a 4" arc turning
the other way, then one large arc (21 1/2" on the template) down onto a
10 1/2" straight run above the foot. Depth, foot and height are free; the
large arc's radius is worked out so the four stay joined.

A leg joined to a support frame (not sent loose) is the same template with
its top front edge as tall as the frame, so the frame dies into the leg
flush and the curve starts just below it.
"""

import math

from ...units import inch

SQUARE = 'SQUARE'
CURVED = 'CURVED'
KINDS = {
    'DeskSupportLegFaceFrameCabinet': SQUARE,
    'CurvedDeskSupportLegFaceFrameCabinet': CURVED,
}

THICKNESSES = (inch(0.75), inch(1.5))
SQUARE_MIN, SQUARE_MAX = inch(0.75), inch(6.0)

TOP_EDGE = inch(1.0)
SMALL_RADIUS = inch(4.0)
STRAIGHT_RUN = inch(10.5)
# Height of the template leg with none of its straight run left: a shorter
# leg gives up the run first, and only then squeezes the curve.
_CURVE_ONLY_HEIGHT = inch(23.25)
# Off the template: where the first small arc ends, and how far the large
# arc swings behind the straight run before it meets it (under 1/32").
_TURN = math.radians(287.846388455553 - 360.0)
_SWING = inch(21.47855066417742) * (1.0 - math.cos(
    math.radians(2.8092801536479)))

MOULDING_HEIGHT = inch(0.75)
MOULDING_PROJECTION = inch(0.5)
COVE = inch(0.25)


def kind(root):
    """SQUARE / CURVED for a desk support leg, '' for anything else."""
    return KINDS.get(root.get('CLASS_NAME', ''), '') if root else ''


def square_mesh(width, depth, height):
    """(verts, faces) of the square leg: a plain panel to the floor."""
    verts = [(x, y, z) for z in (0.0, height)
             for x, y in ((0.0, 0.0), (width, 0.0),
                          (width, -depth), (0.0, -depth))]
    return verts, [[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4],
                   [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


def nearest_thickness(width):
    return min(THICKNESSES, key=lambda t: abs(t - width))


def straight_run(height):
    """Height of the plumb front above the foot, for a leg this high."""
    return min(STRAIGHT_RUN, max(0.0, height - _CURVE_ONLY_HEIGHT))


def _arc(cx, cy, radius, start, end):
    steps = max(2, int(math.ceil(abs(end - start) / math.radians(4.0))))
    return [(cx + radius * math.cos(start + (end - start) * i / steps),
             cy + radius * math.sin(start + (end - start) * i / steps))
            for i in range(steps + 1)]


def _lean(radius):
    """How far from plumb an arc of ``radius`` meets the straight run."""
    return math.acos(1.0 - _SWING / radius)


def solve_arcs(depth, height, foot, top_edge=TOP_EDGE):
    """(turn angle, large radius, join angle, run) of the curve, or None
    when no pair of 4" arcs and one large arc fits."""
    run = straight_run(height)
    cx, cz = depth - SMALL_RADIUS, height - top_edge
    step = math.radians(0.25)
    for k in range(361):
        for sign in (1.0, -1.0):
            turn = _TURN + sign * k * step
            if not -math.pi / 2.0 <= turn <= 0.0:
                continue
            dx = cx + 2.0 * SMALL_RADIUS * math.cos(turn) - foot
            dz = cz + 2.0 * SMALL_RADIUS * math.sin(turn) - run
            radius = inch(21.5)
            for _ in range(12):
                lean = _lean(radius)
                den = 2.0 * (dx * math.cos(lean) + dz * math.sin(lean)
                             - SMALL_RADIUS)
                radius = ((dx * dx + dz * dz - SMALL_RADIUS ** 2) / den
                          if den > 1e-6 else 0.0)
                if not SMALL_RADIUS < radius < inch(400.0):
                    break
            else:
                lean = _lean(radius)
                join = math.atan2(
                    dz - radius * math.sin(lean),
                    dx - radius * math.cos(lean)) % (2.0 * math.pi)
                if turn + math.pi <= join <= math.pi + lean:
                    return turn, radius, join, run
    return None


def front_curve(depth, height, foot, top_edge=TOP_EDGE):
    """The leg's front edge as (out from the back, up) points, from the
    bottom of the top edge down to the top of the straight run."""
    cx, cz = depth - SMALL_RADIUS, height - top_edge
    arcs = solve_arcs(depth, height, foot, top_edge)
    if arcs is not None:
        turn, radius, join, run = arcs
        bx = cx + 2.0 * SMALL_RADIUS * math.cos(turn)
        bz = cz + 2.0 * SMALL_RADIUS * math.sin(turn)
        lean = _lean(radius)
        return (_arc(cx, cz, SMALL_RADIUS, 0.0, turn)
                + _arc(bx, bz, SMALL_RADIUS, turn + math.pi, join)[1:]
                + _arc(foot + radius * math.cos(lean),
                       run + radius * math.sin(lean), radius,
                       join, math.pi + lean)[1:])
    run = straight_run(height)
    # Too deep for its height: a level piece between the arcs.
    level = cz - SMALL_RADIUS
    radius = level - run
    if radius > 0.0 and foot + radius <= cx:
        return (_arc(cx, cz, SMALL_RADIUS, 0.0, -math.pi / 2.0)
                + _arc(foot + radius, run, radius, math.pi / 2.0, math.pi))
    # Next to no setback, or very short: one easy S.
    z0 = max(cz, run)
    points = []
    for i in range(25):
        t = i / 24.0
        s = t * t * (3.0 - 2.0 * t)
        points.append((depth + (foot - depth) * s, z0 + (run - z0) * t))
    return points


def top_edge_for(frame_height):
    """The plumb front at the top: 1" on a loose leg, the support frame's
    height on one joined to a frame (``frame_height`` 0 = loose)."""
    return frame_height if frame_height > TOP_EDGE else TOP_EDGE


def leg_mesh(width, depth, height, foot, base, top_edge=TOP_EDGE):
    """(verts, faces) of the leg, standing ``base`` off the floor with its
    back edge at y = 0 and its front toward -y."""
    foot = min(max(foot, inch(1.0)), depth)
    top_edge = min(max(top_edge, TOP_EDGE), height - inch(1.0))
    outline = [(0.0, 0.0), (0.0, height), (depth, height)]
    outline += front_curve(depth, height, foot, top_edge)
    if outline[-1][1] > 1e-6:
        outline.append((foot, 0.0))
    n = len(outline)
    verts = [(x, -y, base + z) for x in (0.0, width) for y, z in outline]
    faces = [list(range(n - 1, -1, -1)), list(range(n, 2 * n))]
    for i in range(n):
        j = (i + 1) % n
        faces.append([i, j, n + j, n + i])
    return verts, faces


def moulding_mesh(width, foot):
    """(verts, faces) of the moulding under the leg: past it on both sides
    and the front, flush at the back, a cove along those three top
    edges."""
    # The cove is hollow: its centre is the corner that was cut away.
    levels = [(0.0, 0.0)]
    for i in range(7):
        a = math.pi / 2.0 * i / 6.0
        levels.append((COVE * math.sin(a),
                       MOULDING_HEIGHT - COVE * math.cos(a)))
    verts, faces = [], []
    for inset, z in levels:
        out = MOULDING_PROJECTION - inset
        front = -(foot + out)
        verts += [(-out, 0.0, z), (-out, front, z),
                  (width + out, front, z), (width + out, 0.0, z)]
    for k in range(len(levels) - 1):
        a, b = 4 * k, 4 * (k + 1)
        for i in range(4):
            j = (i + 1) % 4
            faces.append([a + i, a + j, b + j, b + i])
    top = 4 * (len(levels) - 1)
    faces += [[3, 2, 1, 0], [top, top + 1, top + 2, top + 3]]
    return verts, faces
