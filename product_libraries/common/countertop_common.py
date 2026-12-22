"""
Countertop pieces both product libraries share: how an island is grouped
into one slab, and the finishing every new top needs.

An island is rarely a single cabinet. It is a row of them, usually with a
second row back to back behind it, and often with a dishwasher or a
beverage centre standing between two of them. Sizing a top to each
cabinet in turn gives an island as many separate slabs as it has boxes,
with a hole wherever an appliance sits -- an appliance is not a cabinet,
so nothing claimed that stretch.

So members are grouped first. Two members belong to the same island when
their footprints touch, and grouping is transitive, which is what lets a
back row bridge a gap the front row has: a dishwasher between two base
cabinets is spanned even if the dishwasher itself were left out, because
the run behind touches both sides of it.

The group's top is one slab over the union of the footprints, measured in
the frame of one member so a rotated island stays square to itself
rather than to the world.

A range is deliberately not an island member. It gets no countertop --
the same rule the wall runs follow -- so it does not join a group, and an
island split by one comes out as two tops, which is correct.

The library's own countertop module owns the overhang and thickness
settings and passes them in; nothing here reads a property group.

A top is not stuck with the rectangle it was measured into. The outline
it was built from is kept on the object, and the slab is rebuilt from
that outline whenever it changes -- which is what lets an island top be
pushed out over a seating overhang, or cut back around a corner, without
the cabinets underneath having to pretend to be that shape.

Every top also goes through finish(), which stamps the right-click menu
and lays down UVs. The UVs matter more than they look: a procedural
material reads the UV output of a Texture Coordinate node, and a mesh
with NO uv layer hands that node (0, 0) at every point -- so the whole
slab samples a single spot of the texture and renders as one flat
colour. That is why a countertop used to need unwrapping by hand
before its material would show.
"""

import math

import bmesh
import bpy
from mathutils import Vector

from ... import hb_types
from ... import hb_utils

MENU_ID = 'HOME_BUILDER_MT_countertop_commands'

# Footprints closer than this count as touching. Wide enough for a
# filler or a scribe gap, far short of any real separation between two
# islands.
JOIN_GAP = 0.0254          # 1 inch

# Appliances that stand under a countertop and so belong to the island.
# A range is excluded on purpose (see the module docstring); anything
# taller than the cabinets, a refrigerator, is excluded by height.
UNDER_COUNTER_MARGIN = 4 * 0.0254

# The top's shape, held on the object so it survives a rebuild and a
# file round trip. OUTLINE is a flat list of local XY pairs going round
# the slab; TOP is the local Z of its underside and THICKNESS its depth.
# An ID property can hold a flat list of floats and not much else, which
# is why the outline is stored the way it is.
OUTLINE_KEY = 'ct_outline'
TOP_KEY = 'ct_top_z'
THICKNESS_KEY = 'ct_thickness'

# How each outline corner is finished, three floats per corner in outline
# order: (kind, size back along the edge before it, size on along the
# edge after it). A radius uses the first size as its radius. The corner
# the user drags stays the sharp one; the slab is built from the outline
# with these applied, so moving an edge carries its clipped or rounded
# corners along instead of flattening them into plain points.
CORNERS_KEY = 'ct_corners'
CORNER_SHARP = 0
CORNER_CLIP = 1
CORNER_RADIUS = 2

# Optional per-edge data, one float per corner for the edge leaving it
# (corner i -> corner i + 1). A top that uses it -- a wood top marks which
# edges are finished -- carries it as a fourth field on each corner
# tuple, and every shape edit hands it on: an edge split in two, or a
# step put into one, gives the new edges the value of the edge they came
# from. Tops without the key get plain three-field corners.
EDGES_KEY = 'ct_edges'

# A built-up top: a deck on strips under its front, middle and back,
# laminated after. A dict of local sizes (see _add_buildup); the slab
# then becomes the deck and the strips are built under it. Only a square
# outline is built up for now -- any other shape stays one solid slab.
BUILDUP_KEY = 'ct_buildup'

# A splash standing on the top at its back edge, and at each end where
# the top runs into a wall. A dict of local sizes (see _add_splash).
SPLASH_KEY = 'ct_splash'
# The pieces of a built-up top or splash stand this far apart, so each
# stays its own closed solid: faces lying on each other would leave the
# sink cut's boolean nothing clean to work with.
PIECE_GAP = 1e-4
# Field joints across a top (local x), the drawbolts that pull each
# joint together (local x, y pairs, refreshed on every rebuild), and how
# a laminate top was laid out (its construction, edge and ends).
JOINTS_KEY = 'ct_joints'
DRAWBOLTS_KEY = 'ct_drawbolts'
LAMINATE_KEY = 'ct_laminate'
# Every drawbolt pocket cut in the underside (local x, y, angle), its own
# joints' and those of a top butting it: what the mesh was last cut with.
BOLT_POCKETS_KEY = 'ct_bolt_pockets'

# Degrees of arc per segment of a rounded corner.
ARC_STEP_DEG = 7.5

# Two outline points closer than this are the same corner.
POINT_TOL = 1e-6


def footprint(obj):
    """World-space XY corners of an object's cage.

    The cage runs local X 0..dim_x and local Y 0..-dim_y -- the body
    hangs off the origin line towards the front, which is the same
    convention the wall runs use.
    """
    cage = hb_types.GeoNodeCage(obj)
    dim_x = cage.get_input('Dim X')
    dim_y = cage.get_input('Dim Y')
    corners = [(0.0, 0.0), (dim_x, 0.0), (dim_x, -dim_y), (0.0, -dim_y)]
    return [obj.matrix_world @ Vector((x, y, 0.0)) for x, y in corners]


def _bounds(points):
    xs = [p.x for p in points]
    ys = [p.y for p in points]
    return min(xs), max(xs), min(ys), max(ys)


def _touching(a_pts, b_pts, gap):
    """Do two footprints touch or overlap, within gap?

    Compared as world-axis boxes. Two islands at an angle to each other
    could in principle be called touching when they only pass close by,
    but they would have to be within an inch to do it.
    """
    ax0, ax1, ay0, ay1 = _bounds(a_pts)
    bx0, bx1, by0, by1 = _bounds(b_pts)
    return (ax0 - gap <= bx1 and bx0 - gap <= ax1
            and ay0 - gap <= by1 and by0 - gap <= ay1)


def group_members(members, gap=JOIN_GAP):
    """Split island members into connected groups by touching footprint.

    Returns a list of lists, each in the order the members came in.
    """
    prints = [footprint(m) for m in members]
    groups = []
    unassigned = set(range(len(members)))
    while unassigned:
        seed = min(unassigned)
        unassigned.discard(seed)
        group = [seed]
        frontier = [seed]
        while frontier:
            i = frontier.pop()
            for j in sorted(unassigned):
                if _touching(prints[i], prints[j], gap):
                    unassigned.discard(j)
                    group.append(j)
                    frontier.append(j)
        groups.append([members[i] for i in sorted(group)])
    return groups


def _faces_opposite(a, b):
    """True when b is turned roughly 180 degrees from a -- the back-to-
    back island, whose far side is another front rather than a back."""
    delta = abs((a.matrix_world.to_euler().z - b.matrix_world.to_euler().z))
    delta = delta % (2.0 * math.pi)
    return abs(delta - math.pi) < 0.2


def create_group_countertop(context, members, overhang_front, overhang_sides,
                            overhang_back, thickness, library,
                            cabinets=None):
    """One slab over a whole island. Returns the new object, or None.

    ``members`` are the cabinets and under-counter appliances of one
    island; ``cabinets`` are just the cabinets, which is what sets the
    height -- a dishwasher is shorter than the boxes beside it and must
    not pull the top down.
    """
    if not members:
        return None
    cabinets = cabinets or members
    anchor = cabinets[0]
    to_local = anchor.matrix_world.inverted()

    # Every footprint in the anchor's frame, so a rotated island is
    # measured square to itself.
    local = []
    for member in members:
        local.extend(to_local @ p for p in footprint(member))
    x0, x1, y0, y1 = _bounds(local)

    # The anchor's own body runs to -Y, so local -Y is a front. The
    # far side is a front too when anything faces the other way.
    back_overhang = (overhang_front
                     if any(_faces_opposite(anchor, m) for m in members)
                     else overhang_back)
    x0 -= overhang_sides
    x1 += overhang_sides
    y0 -= overhang_front
    y1 += back_overhang

    top = None
    for cab in cabinets:
        cage = hb_types.GeoNodeCage(cab)
        corner = cab.matrix_world @ Vector((0.0, 0.0, cage.get_input('Dim Z')))
        z = (to_local @ corner).z
        top = z if top is None else max(top, z)
    if top is None:
        return None

    obj = hb_utils.new_object('Countertop',
                               bpy.data.meshes.new('Countertop'))
    obj.parent = anchor
    obj.matrix_parent_inverse.identity()
    obj['IS_COUNTERTOP'] = True
    context.scene.collection.objects.link(obj)
    # The measured rectangle is only where the top STARTS. It is stored
    # as an outline and the slab built from that, so reshaping it later
    # is the same operation as building it now.
    obj[TOP_KEY] = float(top)
    obj[THICKNESS_KEY] = float(thickness)
    set_outline(obj, ((x0, y0), (x1, y0), (x1, y1), (x0, y1)))
    obj['MENU_ID'] = MENU_ID
    obj['HB_COUNTERTOP_LIB'] = library
    rebuild(obj)
    return obj


# Degrees of arc per piece of a countertop following a curved wall.
CURVED_STEP_DEG = 3.0


def create_curved_countertop(context, wall_obj, cabinets, overhang_front,
                             overhang_sides, overhang_back, thickness,
                             has_left_conn, has_right_conn, library):
    """A top over cabinets fanned along a curved wall. Its back follows
    the wall face, its front a ring clear of the frontmost cabinet face,
    and its ends run straight out from the circle's centre, square to the
    arc like the cabinet sides. Stored as an outline like any other top,
    so it can still be reshaped and cut for sinks. Ends meeting another
    wall get no side overhang."""
    from ... import hb_wall_graph
    from ...operators import walls as hb_walls
    if not cabinets:
        return None
    length = hb_types.GeoNodeWall(wall_obj).get_input('Length')
    arc = hb_types.wall_arc_angle(wall_obj)
    stations, fronts, top = [], [], None
    for cab in cabinets:
        cage = hb_types.GeoNodeCage(cab)
        dim_x, dim_y = cage.get_input('Dim X'), cage.get_input('Dim Y')
        m = cab.matrix_world
        for x, y in ((0.0, 0.0), (dim_x, 0.0), (dim_x, -dim_y),
                     (0.0, -dim_y), (dim_x / 2.0, -dim_y)):
            s, off = hb_walls.curved_wall_station(wall_obj, m @ Vector((x, y, 0.0)))
            stations.append(s)
            if y:
                fronts.append(off)
        z = cab.location.z + cage.get_input('Dim Z')
        top = z if top is None else max(top, z)
    front_y = min(fronts) - overhang_front
    back_y = overhang_back
    # Side overhang measured along the front edge, the one a hand meets
    r = length / (2.0 * math.sin(arc / 2.0))
    per_station = abs(arc) / length * abs(r - front_y)
    side = overhang_sides / per_station if per_station > 1e-9 else overhang_sides
    s0 = min(stations) - (0.0 if has_left_conn else side)
    s1 = max(stations) + (0.0 if has_right_conn else side)
    count = max(1, int(math.ceil(abs(arc) * (s1 - s0) / length
                                 / math.radians(CURVED_STEP_DEG))))
    xs = [s0 + (s1 - s0) * i / count for i in range(count + 1)]
    # The pieces between points cut across the arc; set the back that
    # far into the wall so they never leave a sliver against its face
    piece = abs(arc) * (s1 - s0) / length / count
    back_y += abs(r - back_y) * (1.0 - math.cos(piece / 2.0))
    back = [hb_wall_graph.bend(x, back_y, length, arc) for x in xs]
    front = [hb_wall_graph.bend(x, front_y, length, arc) for x in reversed(xs)]

    obj = hb_utils.new_object('Countertop', bpy.data.meshes.new('Countertop'))
    obj.parent = wall_obj
    obj['IS_COUNTERTOP'] = True
    context.scene.collection.objects.link(obj)
    obj[TOP_KEY] = float(top)
    obj[THICKNESS_KEY] = float(thickness)
    set_outline(obj, [tuple(p) for p in back + front])
    obj['MENU_ID'] = MENU_ID
    obj['HB_COUNTERTOP_LIB'] = library
    rebuild(obj)
    return obj


def outline_of(obj):
    """The top's outline as a list of local (x, y) corners."""
    flat = obj.get(OUTLINE_KEY) or []
    return [(flat[i], flat[i + 1]) for i in range(0, len(flat) - 1, 2)]


def corners_of(obj):
    """One (kind, size_before, size_after) per outline corner, plus the
    edge value leaving it when the top keeps per-edge data."""
    count = len(outline_of(obj))
    flat = list(obj.get(CORNERS_KEY) or [])
    edges = obj.get(EDGES_KEY)
    edges = list(edges) if edges is not None else None
    out = []
    for i in range(count):
        j = i * 3
        if j + 2 < len(flat):
            c = (int(round(flat[j])), float(flat[j + 1]), float(flat[j + 2]))
        else:
            c = (CORNER_SHARP, 0.0, 0.0)
        if edges is not None:
            c = c + (float(edges[i]) if i < len(edges) else 0.0,)
        out.append(c)
    return out


def _extras(corner):
    """The per-edge fields of a corner tuple, if any."""
    return tuple(corner[3:]) if corner is not None else ()


def sharp_like(corner):
    """A sharp corner that keeps ``corner``'s edge data -- what a point
    inserted along that corner's edge gets."""
    return (CORNER_SHARP, 0.0, 0.0) + _extras(corner)


def dedupe_shape(points, corners=None):
    """Drop corners that repeat the one before, wrapping round the end.

    A drag that pushes one edge onto its neighbour would otherwise leave
    a zero-length edge behind, and a face built on one of those is a
    face with no area. A dropped corner takes its finish with it -- the
    survivor keeps whichever finish it already had -- and the survivor
    takes over the dropped corner's edge, and with it that edge's data.
    """
    corners = list(corners) if corners is not None else None
    pts, cns = [], []
    for i, (x, y) in enumerate(points):
        if pts and (abs(pts[-1][0] - x) < POINT_TOL
                    and abs(pts[-1][1] - y) < POINT_TOL):
            if corners is not None and i < len(corners):
                head = (cns[-1] if cns[-1][0] != CORNER_SHARP
                        else corners[i])
                cns[-1] = tuple(head[:3]) + _extras(corners[i])
            continue
        pts.append((float(x), float(y)))
        cns.append(corners[i] if corners is not None and i < len(corners)
                   else (CORNER_SHARP, 0.0, 0.0))
    while len(pts) > 1 and (abs(pts[0][0] - pts[-1][0]) < POINT_TOL
                            and abs(pts[0][1] - pts[-1][1]) < POINT_TOL):
        pts.pop()
        cns.pop()
    return pts, cns


def set_outline(obj, points, corners=None):
    """Store an outline and, optionally, how each corner is finished.

    Without ``corners`` every corner is left sharp.
    """
    pts, cns = dedupe_shape(points, corners)
    flat = []
    for x, y in pts:
        flat.extend((x, y))
    obj[OUTLINE_KEY] = flat
    if corners is not None and cns and len(cns[0]) > 3:
        obj[EDGES_KEY] = [float(c[3]) for c in cns]
    if corners is None or all(c[0] == CORNER_SHARP for c in cns):
        if CORNERS_KEY in obj:
            del obj[CORNERS_KEY]
        return
    flat = []
    for c in cns:
        flat.extend((float(c[0]), float(c[1]), float(c[2])))
    obj[CORNERS_KEY] = flat


def signed_area(points):
    """Twice the signed area: positive when the outline runs
    anticlockwise."""
    total = 0.0
    for i, a in enumerate(points):
        b = points[(i + 1) % len(points)]
        total += a[0] * b[1] - b[0] * a[1]
    return total


def _segments_cross(p1, p2, p3, p4):
    """Do segments p1p2 and p3p4 properly cross (touching ends aside)?"""
    def orient(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    d1 = orient(p3, p4, p1)
    d2 = orient(p3, p4, p2)
    d3 = orient(p1, p2, p3)
    d4 = orient(p1, p2, p4)
    eps = 1e-12
    return ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and \
           ((d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps))


def is_simple(points, min_area=1e-6):
    """Is the outline one solid piece: no edge crossing another, and
    some area to it? A drag that folds the slab over itself is refused
    rather than built."""
    count = len(points)
    if count < 3 or abs(signed_area(points)) / 2.0 < min_area:
        return False
    for i in range(count):
        a, b = points[i], points[(i + 1) % count]
        for j in range(i + 2, count):
            if i == 0 and j == count - 1:
                continue
            c, d = points[j], points[(j + 1) % count]
            if _segments_cross(a, b, c, d):
                return False
    return True


def _unit(dx, dy):
    length = math.hypot(dx, dy)
    if length < 1e-12:
        return None, 0.0
    return (dx / length, dy / length), length


def corner_tangents(points, corners):
    """How far each corner's finish reaches along its two edges, clamped
    so neighbouring finishes on one edge never run past each other.

    Returns one (reach_before, reach_after) per corner. A radius is
    turned into its tangent length here, which is what the edges see.
    """
    count = len(points)
    want = []
    for i in range(count):
        kind, s0, s1 = (corners[i] if i < len(corners)
                        else (CORNER_SHARP, 0, 0))[:3]
        if kind == CORNER_CLIP:
            want.append([max(0.0, s0), max(0.0, s1)])
        elif kind == CORNER_RADIUS:
            c = points[i]
            u0, _ = _unit(points[i - 1][0] - c[0], points[i - 1][1] - c[1])
            u1, _ = _unit(points[(i + 1) % count][0] - c[0],
                          points[(i + 1) % count][1] - c[1])
            if u0 is None or u1 is None:
                want.append([0.0, 0.0])
                continue
            cos_t = max(-1.0, min(1.0, u0[0] * u1[0] + u0[1] * u1[1]))
            theta = math.acos(cos_t)
            if theta < 1e-3 or theta > math.pi - 1e-3:
                want.append([0.0, 0.0])      # straight or folded: nothing to round
                continue
            t = max(0.0, s0) / math.tan(theta / 2.0)
            want.append([t, t])
        else:
            want.append([0.0, 0.0])

    # Each edge i -> i+1 is shared by corner i's "after" reach and corner
    # i+1's "before" reach. Keep a sliver of straight edge between them.
    for i in range(count):
        j = (i + 1) % count
        _, length = _unit(points[j][0] - points[i][0],
                          points[j][1] - points[i][1])
        total = want[i][1] + want[j][0]
        limit = length * 0.999
        if total > limit and total > 0.0:
            k = limit / total
            want[i][1] *= k
            want[j][0] *= k
    # A radius needs the same tangent on both sides; take the smaller.
    for i in range(count):
        kind = corners[i][0] if i < len(corners) else CORNER_SHARP
        if kind == CORNER_RADIUS:
            t = min(want[i])
            want[i] = [t, t]
    return [tuple(w) for w in want]


def expand_outline(points, corners):
    """The slab's real outline: the dragged corners with each finish cut
    in -- a clip becomes two points, a radius a run of arc points."""
    return expand_outline_edges(points, corners)[0]


def expand_outline_edges(points, corners):
    """expand_outline, plus the edge value of every edge of the result.

    An edge that is part of a design edge keeps that edge's value; the
    short edges a clip or a radius adds take the larger of the two edges
    they join, so a clipped corner between a finished edge and an
    unfinished one is finished. Without per-edge data every value is 0.
    """
    count = len(points)

    def value(i):
        c = corners[i % count] if (i % count) < len(corners) else None
        extra = _extras(c)
        return float(extra[0]) if extra else 0.0

    if count < 3:
        return list(points), [value(i) for i in range(count)]
    reach = corner_tangents(points, corners)
    out, vals = [], []
    for i in range(count):
        c = points[i]
        kind = corners[i][0] if i < len(corners) else CORNER_SHARP
        joint = max(value(i - 1), value(i))
        r0, r1 = reach[i]
        if kind == CORNER_SHARP or (r0 < POINT_TOL and r1 < POINT_TOL):
            out.append(c)
            vals.append(value(i))
            continue
        u0, _ = _unit(points[i - 1][0] - c[0], points[i - 1][1] - c[1])
        u1, _ = _unit(points[(i + 1) % count][0] - c[0],
                      points[(i + 1) % count][1] - c[1])
        if u0 is None or u1 is None:
            out.append(c)
            vals.append(value(i))
            continue
        p0 = (c[0] + u0[0] * r0, c[1] + u0[1] * r0)
        p1 = (c[0] + u1[0] * r1, c[1] + u1[1] * r1)
        if kind == CORNER_CLIP:
            out.extend((p0, p1))
            vals.extend((joint, value(i)))
            continue
        # Radius: the arc centre sits on the bisector, square to both
        # tangent points.
        bis, _ = _unit(u0[0] + u1[0], u0[1] + u1[1])
        cos_t = max(-1.0, min(1.0, u0[0] * u1[0] + u0[1] * u1[1]))
        theta = math.acos(cos_t)
        if bis is None or theta < 1e-3:
            out.extend((p0, p1))
            vals.extend((joint, value(i)))
            continue
        radius = r0 * math.tan(theta / 2.0)
        dist = radius / math.sin(theta / 2.0)
        centre = (c[0] + bis[0] * dist, c[1] + bis[1] * dist)
        a0 = math.atan2(p0[1] - centre[1], p0[0] - centre[0])
        a1 = math.atan2(p1[1] - centre[1], p1[0] - centre[0])
        sweep = a1 - a0
        while sweep > math.pi:
            sweep -= 2.0 * math.pi
        while sweep < -math.pi:
            sweep += 2.0 * math.pi
        steps = max(2, int(math.ceil(abs(math.degrees(sweep)) / ARC_STEP_DEG)))
        for s in range(steps + 1):
            a = a0 + sweep * s / steps
            out.append((centre[0] + math.cos(a) * radius,
                        centre[1] + math.sin(a) * radius))
            vals.append(joint if s < steps else value(i))
    pts, cns = dedupe_shape(out, [(CORNER_SHARP, 0.0, 0.0, v) for v in vals])
    return pts, [c[3] for c in cns]


def built_outline(obj):
    """The outline the slab is actually built on, finishes applied."""
    return expand_outline(outline_of(obj), corners_of(obj))


# ---------------------------------------------------------------------------
# Shape edits
#
# Each takes an outline and its corner finishes and returns new ones,
# leaving the inputs alone, so an interactive drag can recompute from the
# shape it started with on every mouse move rather than compounding.
# ---------------------------------------------------------------------------

SHARP = (CORNER_SHARP, 0.0, 0.0)


def set_edge_value(corners, index, value):
    """Set the edge data on the edge leaving corner ``index``."""
    cns = list(corners)
    i = index % len(cns)
    cns[i] = tuple(cns[i][:3]) + (float(value),)
    return cns


def edge_normal(points, index):
    """Outward unit normal of edge ``index`` (index -> index + 1)."""
    a = points[index % len(points)]
    b = points[(index + 1) % len(points)]
    u, length = _unit(b[0] - a[0], b[1] - a[1])
    if u is None:
        return None
    n = (u[1], -u[0])
    return n if signed_area(points) > 0.0 else (-n[0], -n[1])


def _cross(d0, d1):
    return d0[0] * d1[1] - d0[1] * d1[0]


def _line_hit(a0, da, b0, db):
    """Where two 2D lines cross, or None when they run parallel."""
    ua, _ = _unit(*da)
    ub, _ = _unit(*db)
    if ua is None or ub is None or abs(_cross(ua, ub)) < 1e-6:
        return None
    cross = _cross(da, db)
    dx, dy = b0[0] - a0[0], b0[1] - a0[1]
    t = (dx * db[1] - dy * db[0]) / cross
    return (a0[0] + da[0] * t, a0[1] + da[1] * t)


def slide_edge(points, corners, index, delta):
    """Push edge ``index`` out (delta > 0) or in along its normal.

    A neighbour meeting the edge at an angle keeps its line and the
    shared corner lands where the lines now cross -- a rectangle stays a
    rectangle, an angled end keeps its angle. A neighbour running
    straight on from the edge (the two halves of a split edge) has no
    crossing, so a square step is put in there instead: that is what
    turns part of a front edge into an offset, a bump-out or, pulled
    from an end, the leg of an L.

    Returns (points, corners, new index of the edge).
    """
    count = len(points)
    index %= count
    n = edge_normal(points, index)
    if n is None or abs(delta) < 1e-12:
        return list(points), list(corners), index
    nxt = (index + 1) % count
    prev = (index - 1) % count
    after = (nxt + 1) % count
    a, b = points[index], points[nxt]
    ma = (a[0] + n[0] * delta, a[1] + n[1] * delta)
    mb = (b[0] + n[0] * delta, b[1] + n[1] * delta)
    edge_dir = (b[0] - a[0], b[1] - a[1])
    prev_dir = (a[0] - points[prev][0], a[1] - points[prev][1])
    next_dir = (points[after][0] - b[0], points[after][1] - b[1])
    hit_a = _line_hit(ma, edge_dir, points[prev], prev_dir)
    hit_b = _line_hit(ma, edge_dir, points[after], next_dir)

    # What stands in for a, and for b.
    if hit_a is None:
        a_pts, a_cns = [a, ma], [corners[index], sharp_like(corners[index])]
    else:
        a_pts, a_cns = [hit_a], [corners[index]]
    if hit_b is None:
        b_pts, b_cns = [mb, b], [sharp_like(corners[index]), corners[nxt]]
    else:
        b_pts, b_cns = [hit_b], [corners[nxt]]

    new_pts, new_cns = [], []
    edge_at = None
    for i in range(count):
        if i == index:
            new_pts += a_pts
            new_cns += a_cns
            edge_at = len(new_pts) - 1
            if nxt != 0:
                new_pts += b_pts
                new_cns += b_cns
        elif i == nxt:
            if nxt == 0:
                # The closing edge: b's stand-ins lead the list so point
                # 0 stays where it was in the order.
                new_pts += b_pts
                new_cns += b_cns
        else:
            new_pts.append(points[i])
            new_cns.append(corners[i])
    return new_pts, new_cns, edge_at


def length_moves_end(points, index, tol=1e-5):
    """Which end of edge ``index`` moves when its length is typed: True
    for its second corner, False for its first.

    An edge running front to back moves at the front, so the back stays
    on the wall. One running side to side keeps the end that is on the
    outside of the top (a leg keeps its outer side), else its left."""
    count = len(points)
    a, b = points[index % count], points[(index + 1) % count]
    if abs(b[1] - a[1]) > abs(b[0] - a[0]):
        return b[1] < a[1]
    xs = [p[0] for p in points]

    def outside(p):
        return min(p[0] - min(xs), max(xs) - p[0]) < tol

    if outside(a) != outside(b):
        return outside(a)
    return b[0] > a[0]


def edge_length_move(points, index, move_end, length):
    """The edit that makes edge ``index`` ``length`` long, moving its
    second corner (``move_end``) or its first along the edge's own line.

    Returns ('EDGE', i, delta) -- slide_edge on the neighbour at that end
    -- or ('CORNER', i, length) where the neighbour runs straight on, so
    the corner between them slides instead. None for an edge with no
    length."""
    count = len(points)
    index %= count
    nxt = (index + 1) % count
    fixed, moved = (index, nxt) if move_end else (nxt, index)
    a, b = points[fixed], points[moved]
    u, now = _unit(b[0] - a[0], b[1] - a[1])
    if u is None:
        return None
    beside = nxt if move_end else (index - 1) % count
    n = edge_normal(points, beside)
    if n is None:
        return None
    reach = u[0] * n[0] + u[1] * n[1]
    if abs(reach) < 1e-6:
        return 'CORNER', moved, length
    return 'EDGE', beside, (length - now) * reach


def split_edge(points, corners, index, point):
    """Put a new sharp corner on edge ``index`` at the spot nearest
    ``point``. Returns (points, corners, index of the new corner), or
    the inputs and None when the spot is on top of an existing end."""
    count = len(points)
    index %= count
    a, b = points[index], points[(index + 1) % count]
    u, length = _unit(b[0] - a[0], b[1] - a[1])
    if u is None:
        return list(points), list(corners), None
    t = (point[0] - a[0]) * u[0] + (point[1] - a[1]) * u[1]
    if t <= POINT_TOL * 10 or t >= length - POINT_TOL * 10:
        return list(points), list(corners), None
    p = (a[0] + u[0] * t, a[1] + u[1] * t)
    pts = list(points[:index + 1]) + [p] + list(points[index + 1:])
    cns = (list(corners[:index + 1]) + [sharp_like(corners[index])]
           + list(corners[index + 1:]))
    return pts, cns, index + 1


def is_straight_through(points, index):
    """Does the outline run straight on through corner ``index``? True
    for a corner that only splits an edge."""
    count = len(points)
    c = points[index % count]
    p = points[(index - 1) % count]
    q = points[(index + 1) % count]
    u0, _ = _unit(c[0] - p[0], c[1] - p[1])
    u1, _ = _unit(q[0] - c[0], q[1] - c[1])
    if u0 is None or u1 is None:
        return False
    return abs(_cross(u0, u1)) < 1e-6 and (u0[0] * u1[0] + u0[1] * u1[1]) > 0.0


def move_corner(points, corners, index, point):
    """Move one corner, angling the two edges that meet there."""
    pts = list(points)
    pts[index % len(pts)] = (float(point[0]), float(point[1]))
    return pts, list(corners)


def remove_corner(points, corners, index):
    """Take a corner out; its two edges join straight across. None when
    that would leave fewer than three."""
    if len(points) <= 3:
        return None
    index %= len(points)
    pts = list(points[:index]) + list(points[index + 1:])
    cns = list(corners[:index]) + list(corners[index + 1:])
    return pts, cns


def set_corner_finish(corners, index, kind, size_before, size_after=None):
    cns = list(corners)
    if size_after is None:
        size_after = size_before
    i = index % len(cns)
    cns[i] = ((kind, float(size_before), float(size_after))
              if kind != CORNER_SHARP else SHARP) + _extras(cns[i])
    return cns


def finish_point(points, corners, index):
    """Where to draw the grip for a corner's finish: the middle of its
    clip line or arc. None for a sharp corner."""
    count = len(points)
    kind = corners[index][0]
    if kind == CORNER_SHARP:
        return None
    reach = corner_tangents(points, corners)[index]
    c = points[index]
    u0, _ = _unit(points[index - 1][0] - c[0], points[index - 1][1] - c[1])
    u1, _ = _unit(points[(index + 1) % count][0] - c[0],
                  points[(index + 1) % count][1] - c[1])
    if u0 is None or u1 is None:
        return None
    p0 = (c[0] + u0[0] * reach[0], c[1] + u0[1] * reach[0])
    p1 = (c[0] + u1[0] * reach[1], c[1] + u1[1] * reach[1])
    mid = ((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)
    if kind == CORNER_RADIUS:
        bis, _ = _unit(u0[0] + u1[0], u0[1] + u1[1])
        cos_t = max(-1.0, min(1.0, u0[0] * u1[0] + u0[1] * u1[1]))
        theta = math.acos(cos_t)
        if bis is not None and theta > 1e-3:
            radius = reach[0] * math.tan(theta / 2.0)
            dist = radius / math.sin(theta / 2.0)
            return (c[0] + bis[0] * (dist - radius),
                    c[1] + bis[1] * (dist - radius))
    return mid


def has_outline(obj):
    return len(outline_of(obj)) >= 3


def ensure_outline(obj):
    """Give a top an outline if it has none. True when one is there.

    Tops built before the outline existed are boxes, and a box is fully
    described by the mesh it already carries: its footprint is the
    rectangle, and its Z range the underside and the thickness. Seeding
    from that means an old job can be reshaped without being rebuilt,
    and the seeded shape is exactly the slab that was already there.
    """
    if has_outline(obj):
        return True
    mesh = getattr(obj, 'data', None)
    if mesh is None or len(mesh.vertices) < 8:
        return False
    xs = [v.co.x for v in mesh.vertices]
    ys = [v.co.y for v in mesh.vertices]
    zs = [v.co.z for v in mesh.vertices]
    thickness = max(zs) - min(zs)
    if thickness <= 0.0:
        return False
    obj[TOP_KEY] = float(min(zs))
    obj[THICKNESS_KEY] = float(thickness)
    set_outline(obj, ((min(xs), min(ys)), (max(xs), min(ys)),
                      (max(xs), max(ys)), (min(xs), max(ys))))
    return True


def rebuild(obj, follow=True):
    """Rewrite the slab's mesh from its stored outline. True if built.

    Writes into the existing mesh datablock, so the material the top is
    already wearing survives being reshaped. With ``follow``, tops whose
    drawbolt pockets this changes (one it butts, say) are recut too.
    """
    points = built_outline(obj)
    if len(points) < 3:
        return False
    top = float(obj.get(TOP_KEY, 0.0))
    thickness = float(obj.get(THICKNESS_KEY, 0.0))
    if thickness <= 0.0:
        return False

    bm = bmesh.new()
    # Strips and splash stand on the design rectangle, so a radius cut
    # into a corner keeps them.
    rect = _square_rect(outline_of(obj))
    buildup = _dict(obj.get(BUILDUP_KEY))
    splash = _dict(obj.get(SPLASH_KEY)) if rect else {}
    deck = float(buildup.get('deck', 0.0)) if buildup and rect else 0.0
    xs = [x for x, _y in points]
    ranges = piece_ranges(obj, min(xs), max(xs))
    last = len(ranges) - 1
    half = PIECE_GAP / 2.0
    for i, (a, b) in enumerate(ranges):
        lo = a + (half if i > 0 else 0.0)
        hi = b - (half if i < last else 0.0)
        poly = clip_x(points, lo, hi) if last else points
        if len(poly) < 3:
            continue
        piece = ((max(rect[0], lo), min(rect[1], hi), rect[2], rect[3])
                 if rect else None)
        if 0.0 < deck < thickness:
            _add_slab(bm, poly, top + thickness - deck, top + thickness)
            _add_buildup(bm, piece, top, thickness - deck,
                         buildup_piece_spec(obj, i, last))
        else:
            _add_slab(bm, poly, top, top + thickness)
        if splash:
            _add_splash(bm, piece, top + thickness,
                        piece_spec(splash, i, last, -1.0))
    flat = []
    for x, y in drawbolts(obj):
        flat.extend((x, y))
    if flat:
        obj[DRAWBOLTS_KEY] = flat
    elif DRAWBOLTS_KEY in obj:
        del obj[DRAWBOLTS_KEY]
    bm.normal_update()
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    cut_for_sinks(obj)
    cut_for_bolts(obj)
    apply_world_uvs(obj)
    if follow and obj.get(LAMINATE_KEY):
        sync_bolts()
    return True


def _dict(value):
    if value is None:
        return {}
    try:
        return value.to_dict()
    except AttributeError:
        return dict(value)


def _square_rect(points):
    """(x0, x1, y0, y1) when the outline is a rectangle square to its
    own axes, else None."""
    if len(points) != 4:
        return None
    xs = sorted({round(x, 6) for x, _y in points})
    ys = sorted({round(y, 6) for _x, y in points})
    if len(xs) != 2 or len(ys) != 2:
        return None
    return xs[0], xs[1], ys[0], ys[1]


def design_rect(obj):
    """The top's outline as (x0, x1, y0, y1) when it is a square
    rectangle, else None."""
    return _square_rect(outline_of(obj))


def joints_of(obj):
    """The field joints across the top, as local x, left to right."""
    return sorted(float(x) for x in (obj.get(JOINTS_KEY) or []))


def set_joints(obj, joints):
    if joints:
        obj[JOINTS_KEY] = [float(x) for x in sorted(joints)]
    elif JOINTS_KEY in obj:
        del obj[JOINTS_KEY]


def piece_ranges(obj, x0, x1):
    """The (x0, x1) span of each piece the field joints cut the top in."""
    cuts = [x for x in joints_of(obj) if x0 + 1e-3 < x < x1 - 1e-3]
    edges = [x0] + cuts + [x1]
    return list(zip(edges[:-1], edges[1:]))


def piece_spec(spec, index, last, joint):
    """A build spec for one piece: a side that is a field joint gets
    ``joint`` in place of the top's own end, and no corner radius."""
    out = dict(spec)
    if index > 0:
        out['left'] = joint
        out['radius_left'] = 0.0
    if index < last:
        out['right'] = joint
        out['radius_right'] = 0.0
    return out


def buildup_piece_spec(obj, index, last):
    """The strip spec for one piece of a built-up top. A field joint and
    an end that butts another top's front edge get a strip across under
    them like a finished end, for the draw bolts to land in, with a
    square corner."""
    spec = piece_spec(_dict(obj.get(BUILDUP_KEY)), index, last, -1.0)
    lam = _dict(obj.get(LAMINATE_KEY))
    for side, end in (('left', index == 0), ('right', index == last)):
        if end and lam.get(side) == 'JOIN':
            spec[side] = -1.0
            spec['radius_' + side] = 0.0
    return spec


def clip_x(points, lo, hi):
    """The part of a polygon between x = lo and x = hi."""
    def clip(pts, keep, cross):
        out = []
        for i, cur in enumerate(pts):
            prev = pts[i - 1]
            if keep(cur):
                if not keep(prev):
                    out.append(cross(prev, cur))
                out.append(cur)
            elif keep(prev):
                out.append(cross(prev, cur))
        return out

    def at(xv):
        def cross(p, q):
            t = (xv - p[0]) / (q[0] - p[0])
            return (xv, p[1] + (q[1] - p[1]) * t)
        return cross
    pts = clip(list(points), lambda p: p[0] >= lo - 1e-9, at(lo))
    if pts:
        pts = clip(pts, lambda p: p[0] <= hi + 1e-9, at(hi))
    return dedupe_shape(pts)[0]


def y_span_at(points, x):
    """(y_min, y_max) where the line x crosses the outline, or None."""
    ys = []
    count = len(points)
    for i in range(count):
        p, q = points[i], points[(i + 1) % count]
        if (p[0] - x) * (q[0] - x) > 0.0 or abs(q[0] - p[0]) < 1e-9:
            continue
        t = (x - p[0]) / (q[0] - p[0])
        ys.append(p[1] + (q[1] - p[1]) * t)
    return (min(ys), max(ys)) if ys else None


_DB_IN = 0.0254


def drawbolt_offsets(depth):
    """Where the drawbolts go across a joint ``depth`` deep, measured
    from its front, from the shop's spacing table (looked up at the
    table row at or below the depth):

    - under 7": one drawbolt, centered
    - 7" to 11-1/2": two, 2" in from front and back
    - 11-1/2" and deeper (rows every 3"): 3-1/2" in from the front,
      then 6" on center, the last one 2" from the back (3" after the
      one before it on the odd rows)
    """
    d = depth / _DB_IN
    if d < 7.0 - 1e-6:
        return [depth / 2.0]
    if d < 11.5 - 1e-6:
        row = min(float(math.floor(d + 1e-6)), 10.0)
        return [2.0 * _DB_IN, (row - 2.0) * _DB_IN]
    row = 11.5 + 3.0 * math.floor((d - 11.5) / 3.0 + 1e-6)
    last = row - 2.0
    offs = []
    x = 3.5
    while x <= last + 1e-6:
        offs.append(x)
        x += 6.0
    if last - offs[-1] > 1e-6:
        offs.append(last)
    return [o * _DB_IN for o in offs]


# The pocket a drawbolt is let into the underside with: a round hole
# either side of the joint and a slot between them for the bolt.
BOLT_HOLE_RADIUS = 0.6875 * _DB_IN
BOLT_HOLE_OFFSET = 1.375 * _DB_IN       # joint to the hole's center
BOLT_SLOT_HALF = 0.1875 * _DB_IN
BOLT_DEPTH = 0.875 * _DB_IN


def bolts_on(obj):
    """Whether the joints of a laminate top are drawn up with drawbolts;
    they are unless it was switched off."""
    return bool(_dict(obj.get(LAMINATE_KEY)).get('draw_bolts', True))


def is_slab_product(obj):
    """Whether obj is a slab countertop built with the countertop Options:
    a part with a cut size, not a drawn mesh."""
    return bool(obj.get('hb_loose_kind') == 'COUNTERTOP'
                and obj.get('hb_slab_from_options')
                and not obj.get('hb_preview'))


def is_countertop(obj):
    """Whether obj is a countertop over cabinets, drawn or a product."""
    return (bool(obj.get('IS_COUNTERTOP')) and obj.type == 'MESH'
            or is_slab_product(obj))


def countertop_root(obj):
    """The countertop obj is, or is a part of (a product's backsplash or
    end splash), else None."""
    while obj is not None:
        if obj.get('IS_COUNTERTOP') or obj.get('hb_loose_kind') == 'COUNTERTOP':
            return obj
        obj = obj.parent
    return None


def countertop_pieces(top):
    """The countertop with every piece of it that shows."""
    return [top] + [o for o in top.children_recursive
                    if o.type == 'MESH' and not o.hide_viewport]


def laminate_tops(scene=None):
    scene = scene or bpy.context.scene
    return [o for o in scene.objects if o.get('IS_COUNTERTOP')
            and o.type == 'MESH' and o.get(LAMINATE_KEY)]


def _tops_beside(obj):
    """The other laminate tops in the top's own room, whichever room is
    open (a drawing of the top is built with its page open)."""
    scenes = obj.users_scene
    scene = (bpy.context.scene if bpy.context.scene in scenes or not scenes
             else scenes[0])
    return [o for o in laminate_tops(scene) if o is not obj]


def _across(points, x):
    """(x, y) of the drawbolts across a joint at ``x``."""
    span = y_span_at(points, x)
    if span is None:
        return []
    return [(x, span[0] + off) for off in drawbolt_offsets(span[1] - span[0])]


def field_bolts(obj):
    """(x, y) of every drawbolt across the top's field joints, local."""
    if not bolts_on(obj):
        return []
    points = built_outline(obj)
    return [p for x in joints_of(obj) for p in _across(points, x)]


def _butt_ends(obj):
    """(bolts, direction) of each end that butts another top: the bolts'
    local (x, y) and +1 / -1 for the way the end faces."""
    lam = _dict(obj.get(LAMINATE_KEY))
    points = built_outline(obj)
    if len(points) < 3:
        return []
    xs = [x for x, _y in points]
    return [(_across(points, x), sign)
            for side, x, sign in (('left', min(xs), -1.0),
                                  ('right', max(xs), 1.0))
            if lam.get(side) == 'JOIN']


def _inside(points, x, y):
    found = False
    for i, (x1, y1) in enumerate(points):
        x0, y0 = points[i - 1]
        if (y0 > y) != (y1 > y) and x < x0 + (x1 - x0) * (y - y0) / (y1 - y0):
            found = not found
    return found


def _landed(top, bolts, sign, other):
    """The bolts of ``top``'s end that reach into ``other``'s edge, as
    (x, y, angle) in ``other``'s space."""
    to_other = world_matrix(other).inverted() @ world_matrix(top)
    under = to_other @ Vector((0.0, 0.0, float(top.get(TOP_KEY, 0.0))))
    if abs(under.z - float(other.get(TOP_KEY, 0.0))) > 0.125 * _DB_IN:
        return []
    points = built_outline(other)
    if len(points) < 3:
        return []
    way = to_other.to_3x3() @ Vector((sign, 0.0, 0.0))
    reach, back = BOLT_HOLE_OFFSET, 0.5 * _DB_IN
    out = []
    for x, y in bolts:
        p = to_other @ Vector((x, y, 0.0))
        if (_inside(points, p.x + way.x * reach, p.y + way.y * reach)
                and not _inside(points, p.x - way.x * back,
                                p.y - way.y * back)):
            out.append((p.x, p.y, math.atan2(way.y, way.x)))
    return out


def end_bolts(obj):
    """(x, y) of the drawbolts where the top's ends butt another top.
    Switching them off on either top leaves the joint without."""
    ends = _butt_ends(obj) if bolts_on(obj) else []
    if not ends:
        return []
    off = [o for o in _tops_beside(obj) if not bolts_on(o)]
    return [p for bolts, sign in ends
            if not any(_landed(obj, bolts, sign, o) for o in off)
            for p in bolts]


def mate_bolts(obj):
    """(x, y, angle) of the drawbolts other tops bring to this one's
    edge, local: the other half of each is let into this top."""
    if not obj.get(LAMINATE_KEY) or not bolts_on(obj):
        return []
    return [p for other in _tops_beside(obj) if bolts_on(other)
            for bolts, sign in _butt_ends(other)
            for p in _landed(other, bolts, sign, obj)]


def drawbolts(obj):
    """(x, y) of every drawbolt across the top's own joints, local:
    its field joints and the ends that butt another top."""
    return field_bolts(obj) + end_bolts(obj)


def bolt_pockets(obj):
    """(x, y, angle) of every pocket in the top's underside."""
    return [(x, y, 0.0) for x, y in drawbolts(obj)] + mate_bolts(obj)


def _pocket_outline(x, y, angle):
    """One drawbolt pocket seen from above, counterclockwise."""
    steps = 16
    open_at = math.asin(BOLT_SLOT_HALF / BOLT_HOLE_RADIUS)
    pts = []
    for cx, start in ((BOLT_HOLE_OFFSET, math.pi + open_at),
                      (-BOLT_HOLE_OFFSET, open_at)):
        sweep = 2.0 * math.pi - 2.0 * open_at
        for i in range(steps + 1):
            a = start + sweep * i / steps
            pts.append((cx + BOLT_HOLE_RADIUS * math.cos(a),
                        BOLT_HOLE_RADIUS * math.sin(a)))
    c, s = math.cos(angle), math.sin(angle)
    return [(x + px * c - py * s, y + px * s + py * c) for px, py in pts]


def _flat_pockets(pockets):
    return [round(v, 5) for p in pockets for v in p]


def cut_for_bolts(obj):
    """Let the drawbolt pockets into the top's underside."""
    pockets = bolt_pockets(obj)
    if not pockets:
        if BOLT_POCKETS_KEY in obj:
            del obj[BOLT_POCKETS_KEY]
        return 0
    obj[BOLT_POCKETS_KEY] = _flat_pockets(pockets)
    under = float(obj.get(TOP_KEY, 0.0))
    depth = min(BOLT_DEPTH, float(obj.get(THICKNESS_KEY, 0.0)) * 0.75)
    bm = bmesh.new()
    for pocket in pockets:
        _add_slab(bm, _pocket_outline(*pocket), under - 0.25 * _DB_IN,
                  under + depth)
    cut_mesh = bpy.data.meshes.new('Drawbolt Pockets')
    bm.to_mesh(cut_mesh)
    bm.free()
    # Cut on a stand-in wearing the same mesh, so a hidden top and any
    # cuts made by hand on the top itself are left as they are.
    scene = bpy.context.scene
    cutter = bpy.data.objects.new('Drawbolt Pockets', cut_mesh)
    stand_in = bpy.data.objects.new('Drawbolt Cut', obj.data)
    try:
        for o in (cutter, stand_in):
            scene.collection.objects.link(o)
        mod = stand_in.modifiers.new('Drawbolts', 'BOOLEAN')
        mod.operation = 'DIFFERENCE'
        mod.object = cutter
        mod.solver = 'EXACT'
        bm = bmesh.new()
        bm.from_object(stand_in, bpy.context.evaluated_depsgraph_get())
        if bm.faces:
            bm.to_mesh(obj.data)
            obj.data.update()
        bm.free()
    finally:
        bpy.data.objects.remove(stand_in, do_unlink=True)
        bpy.data.objects.remove(cutter, do_unlink=True)
        bpy.data.meshes.remove(cut_mesh)
    return len(pockets)


def sync_bolts(scene=None):
    """Recut every laminate top whose drawbolt pockets no longer match
    the tops around it."""
    for top in laminate_tops(scene):
        want = _flat_pockets(bolt_pockets(top))
        have = list(top.get(BOLT_POCKETS_KEY) or [])
        if len(want) != len(have) or any(
                abs(a - b) > 1e-4 for a, b in zip(want, have)):
            rebuild(top, follow=False)


def auto_joints(x0, x1, max_length, seams=(), keepouts=(), clear=0.0,
                min_piece=12 * 0.0254):
    """Field joints that keep every piece of a top running x0 to x1 no
    longer than ``max_length``: as few pieces as that allows, each joint
    on the seam nearest an even split, clear of every keepout (x0, x1)
    by ``clear``. Off a seam when none fits, stepped out of the way of
    a keepout where it can be."""
    length = x1 - x0
    if max_length <= 0.0 or length <= max_length + 1e-6:
        return []
    count = int(math.ceil(length / max_length - 1e-9))

    def blocked(x):
        return any(k0 - clear < x < k1 + clear for k0, k1 in keepouts)

    joints = []
    prev = x0
    for k in range(1, count):
        target = x0 + length * k / count
        left = count - k
        lo = max(prev + min_piece, x1 - left * max_length)
        hi = min(prev + max_length, x1 - min_piece)
        ok = [x for x in seams
              if lo - 1e-6 <= x <= hi + 1e-6 and not blocked(x)]
        if ok:
            joint = min(ok, key=lambda x: abs(x - target))
        else:
            joint = min(max(target, lo), hi)
            for k0, k1 in sorted(keepouts):
                if blocked(joint):
                    for cand in (k0 - clear, k1 + clear):
                        if lo - 1e-6 <= cand <= hi + 1e-6:
                            joint = cand
                            break
        joints.append(joint)
        prev = joint
    return joints


def _add_slab(bm, points, z0, z1):
    lower = [bm.verts.new((x, y, z0)) for x, y in points]
    upper = [bm.verts.new((x, y, z1)) for x, y in points]
    bm.faces.new(list(reversed(lower)))
    bm.faces.new(upper)
    count = len(points)
    for i in range(count):
        j = (i + 1) % count
        bm.faces.new((lower[i], lower[j], upper[j], upper[i]))


def _add_box(bm, x0, x1, y0, y1, z0, z1):
    if x1 - x0 <= 1e-6 or y1 - y0 <= 1e-6 or z1 - z0 <= 1e-6:
        return
    _add_slab(bm, ((x0, y0), (x1, y0), (x1, y1), (x0, y1)), z0, z1)


def buildup_boxes(rect, spec):
    """(role, x0, x1, y0, y1) of each strip under a built-up deck.

    The front strip runs under the front edge, the back strip stands
    'back_gap' in from the back, and a middle strip is centred between
    them. Along the top each strip stops 'left' / 'right' in from that
    end; an end given -1 is finished and gets a strip across under it,
    and the front strip there stops short of a corner radius. The front
    is the top's -Y side. With 'back_finished' the back is a finished
    edge too: the back strip runs flush under it ('back_gap' 0) and
    stops short of the back corner radius like the front one. Where the
    back strip stands off a wall, the strip under a finished end runs on
    past it to the back edge, so no gap shows at that end.
    """
    x0, x1, y0, y1 = rect
    front_w = float(spec.get('front', 0.0))
    back_w = float(spec.get('back', 0.0))
    mid_w = float(spec.get('middle', 0.0))
    end_w = float(spec.get('end', front_w))
    back_gap = float(spec.get('back_gap', 0.0))
    left = float(spec.get('left', -1.0))
    right = float(spec.get('right', -1.0))
    g = PIECE_GAP
    sx0 = x0 + max(left, 0.0)
    sx1 = x1 - max(right, 0.0)
    fx0 = sx0 + (float(spec.get('radius_left', 0.0)) if left < 0.0 else 0.0)
    fx1 = sx1 - (float(spec.get('radius_right', 0.0)) if right < 0.0 else 0.0)
    front_back = y0 + front_w
    back_front = y1 - back_gap - back_w
    bx0, bx1 = (fx0, fx1) if spec.get('back_finished') else (sx0, sx1)
    end_back = back_front - g
    if back_gap > 1e-6 and not spec.get('back_finished'):
        end_back = y1
        if left < 0.0:
            bx0 = x0 + end_w + g
        if right < 0.0:
            bx1 = x1 - end_w - g
    boxes = [('FRONT', fx0, fx1, y0, front_back),
             ('BACK', bx0, bx1, back_front, y1 - back_gap)]
    # Across under a finished end, behind the front strip.
    ix0, ix1 = sx0, sx1
    if left < 0.0:
        boxes.append(('END', x0, x0 + end_w, front_back + g, end_back))
        ix0 = x0 + end_w + g
    if right < 0.0:
        boxes.append(('END', x1 - end_w, x1, front_back + g, end_back))
        ix1 = x1 - end_w - g
    if mid_w > 0.0 and back_front - front_back > mid_w + 1e-6:
        mid = (front_back + back_front) / 2.0
        boxes.append(('MIDDLE', ix0, ix1, mid - mid_w / 2.0,
                      mid + mid_w / 2.0))
    return [b for b in boxes if b[2] - b[1] > 1e-6 and b[4] - b[3] > 1e-6]


def _add_buildup(bm, rect, z0, height, spec):
    """The strips under a built-up top's deck, z0 up by ``height``."""
    z1 = z0 + height - PIECE_GAP
    for _role, x0, x1, y0, y1 in buildup_boxes(rect, spec):
        _add_box(bm, x0, x1, y0, y1, z0, z1)


def splash_boxes(rect, spec):
    """(role, x0, x1, y0, y1) of each splash on a top: one along its back
    (+Y) edge, and one across each end that runs into a wall. 'left' /
    'right' are how far in from that end the wall face is, -1 for an end
    with no wall. The back splash runs wall face to wall face; an end
    splash runs from the front edge to the back splash, or on past it to
    the wall with 'overlap', so either can go through at the corner.
    'back' False (a finished back) leaves the back splash off, and an end
    splash then runs the full depth."""
    x0, x1, y0, y1 = rect
    th = float(spec.get('thickness', 0.0))
    left = float(spec.get('left', -1.0))
    right = float(spec.get('right', -1.0))
    g = PIECE_GAP
    bx0 = x0 + max(left, 0.0)
    bx1 = x1 - max(right, 0.0)
    has_back = spec.get('back', True)
    boxes = [('BACK', bx0, bx1, y1 - th, y1)] if has_back else []
    end_y1 = (y1 - th - g if has_back and not spec.get('overlap')
              else y1)
    if left >= 0.0:
        boxes.append(('END', bx0, bx0 + th, y0, end_y1))
    if right >= 0.0:
        boxes.append(('END', bx1 - th, bx1, y0, end_y1))
    return boxes


def _add_splash(bm, rect, z0, spec):
    """The splash standing on the top at z0, 'height' tall."""
    z0 += PIECE_GAP
    z1 = z0 + float(spec.get('height', 0.0))
    for _role, x0, x1, y0, y1 in splash_boxes(rect, spec):
        _add_box(bm, x0, x1, y0, y1, z0, z1)


def cut_for_sinks(obj):
    """The sinks under a top cut their openings through it."""
    try:
        from . import appliance_geo
    except Exception:
        return 0
    return appliance_geo.cut_sink_openings(obj, world_matrix(obj))


def world_matrix(obj):
    """obj.matrix_world, computed rather than read.

    The cached value is stale for an object parented moments ago, and
    every top here is exactly that.
    """
    if obj.parent is None:
        return obj.matrix_basis.copy()
    return obj.parent.matrix_world @ obj.matrix_parent_inverse @ obj.matrix_basis


def apply_world_uvs(obj):
    """Box-project the mesh in world space, 1 UV unit = 1 metre.

    World rather than object space so neighbouring tops share one
    continuous run of stone or tile instead of each restarting the
    pattern at its own corner. Each face takes the plane its normal
    points along, which keeps the top's projection from smearing down
    the edge band.
    """
    mesh = obj.data
    mw = world_matrix(obj)
    rot = mw.to_3x3()
    bm = bmesh.new()
    bm.from_mesh(mesh)
    uv_layer = bm.loops.layers.uv.verify()
    for face in bm.faces:
        normal = rot @ face.normal
        axis = max(range(3), key=lambda i: abs(normal[i]))
        for loop in face.loops:
            co = mw @ loop.vert.co
            if axis == 2:
                loop[uv_layer].uv = (co.x, co.y)
            elif axis == 0:
                loop[uv_layer].uv = (co.y, co.z)
            else:
                loop[uv_layer].uv = (co.x, co.z)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def finish(obj, library):
    """Everything a freshly built countertop still needs: its own
    right-click menu, the library that built it (so the menu can offer
    that library's cut command), and UVs."""
    obj['MENU_ID'] = MENU_ID
    obj['HB_COUNTERTOP_LIB'] = library
    cut_for_sinks(obj)
    apply_world_uvs(obj)
    return obj


def is_under_counter(obj, cabinet_top):
    """Does this appliance belong under an island's countertop?

    Anything reaching no higher than the cabinets beside it, except a
    range, which carries its own top.
    """
    if not obj.get('IS_APPLIANCE') or obj.get('APPLIANCE_TYPE') == 'RANGE':
        return False
    try:
        cage = hb_types.GeoNodeCage(obj)
        top = obj.matrix_world.translation.z + cage.get_input('Dim Z')
    except Exception:
        return False
    return top <= cabinet_top + UNDER_COUNTER_MARGIN
