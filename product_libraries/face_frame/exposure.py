"""Side exposure detection for face frame cabinets.

For each face-frame cabinet, computes per-side exposure state
(UNEXPOSED / PARTIAL / EXPOSED) and a dishwasher-adjacent flag by
walking parent-wall siblings and comparing Z-bands. Then resolves the
finished-end-condition per side per the priority rule (dishwasher
wins, then partial, then full, then unexposed) - but only on sides
that still have the auto flag enabled.

Wall-edge handling is intentionally simple: a cabinet sitting at the
parent wall's start or end is treated as UNEXPOSED on that side
(perpendicular wall / corner case). A free-standing cabinet whose end
face sits flush against a wall face (peninsula) is likewise UNEXPOSED
on that side, with the wall scribe.

Back exposure is reduced to UNEXPOSED-when-wall-parented; partial
backs don't show up in practice.
"""
import math

import bpy
from contextlib import contextmanager
from mathutils import Vector

from ... import hb_types, hb_utils, units
from . import types_face_frame
from . import end_shelf_ends


# Abutment / wall-edge tolerance. Matches the value used by the
# placement auto-merge so neighbor-finding agrees on what counts as
# touching.
EPS = 1e-4

# Auto scribe amounts for unfinished sides. Wall-against gets the
# larger value because real walls aren't straight and need room to
# scribe the side panel to. Neighbor-against gets a small gap to
# absorb face-frame stack-up across the run without crushing.
_WALL_SCRIBE = units.inch(0.5)
_NEIGHBOR_SCRIBE = units.inch(0.25)


# ---------------------------------------------------------------------------
# Neighbor probing (parent-wall siblings)
# ---------------------------------------------------------------------------

# The neighbour searches below each walk the whole scene, and a placement
# asks several of them. Inside a scene_scan() block the roots they care
# about are collected once and reused; outside one, they scan live.
# Nothing inside the block adds or removes cabinet roots - the recalcs
# it triggers are suspended and rebuild parts, not roots.
class _SceneScan:

    def __init__(self):
        self._carcasses = None
        self._walls = None

    def _collect(self):
        carcasses = []
        walls = []
        for obj in bpy.context.scene.objects:
            if 'IS_WALL_BP' in obj:
                walls.append(obj)
            elif _is_face_frame_carcass(obj):
                carcasses.append(obj)
        self._carcasses = carcasses
        self._walls = walls

    def carcasses(self):
        if self._carcasses is None:
            self._collect()
        return self._carcasses

    def walls(self):
        if self._walls is None:
            self._collect()
        return self._walls


_scan = None


@contextmanager
def scene_scan():
    global _scan
    outer = _scan
    if outer is None:
        _scan = _SceneScan()
    try:
        yield
    finally:
        if outer is None:
            _scan = None


def _scene_carcasses():
    if _scan is not None:
        return _scan.carcasses()
    return [obj for obj in bpy.context.scene.objects
            if _is_face_frame_carcass(obj)]


def _scene_walls():
    if _scan is not None:
        return _scan.walls()
    return [obj for obj in bpy.context.scene.objects if 'IS_WALL_BP' in obj]


def _is_face_frame_carcass(obj):
    """True when obj is a face-frame cabinet root with a real carcass
    (BASE / TALL / UPPER / LAP_DRAWER). Filters out PANEL roots, which
    share the TAG_CABINET_CAGE marker but are standalone applied panels
    parented to a cabinet - they don't participate in exposure.
    """
    if not obj.get(types_face_frame.TAG_CABINET_CAGE):
        return False
    return obj.face_frame_cabinet.cabinet_type != 'PANEL'


ARC_TOUCH = units.inch(1.0 / 16.0)


def _on_curved_wall(obj):
    parent = obj.parent
    return (parent is not None and parent.get('IS_WALL_BP')
            and hb_types.is_curved_wall(parent))


def _arc_span(obj):
    """(lo, hi) stations a box standing on its curved parent wall takes
    along it (see walls.curved_wall_half_span), or None."""
    from ...operators import walls as hb_walls
    wall = obj.parent
    try:
        cage = hb_types.GeoNodeCage(obj)
        w = cage.get_input('Dim X')
        d = abs(cage.get_input('Dim Y'))
    except Exception:
        return None
    if not w:
        return None
    back = (wall.matrix_world @ obj.matrix_parent_inverse
            @ obj.matrix_basis @ Vector((w / 2.0, 0.0, 0.0)))
    centre, _off = hb_walls.curved_wall_station(wall, back)
    half = hb_walls.curved_wall_half_span(wall, w, d)
    return centre - half, centre + half


def _arc_side_exposure(cab_obj, side):
    """_side_exposure on a curved wall: cabinets there fan along the arc,
    so a side is covered when a neighbour's run of stations meets its
    own (their back or front corners touch), or at the wall's ends."""
    span = _arc_span(cab_obj)
    if span is None:
        return ('EXPOSED', False, False)
    edge = span[0] if side == 'left' else span[1]
    wall_length = _wall_length(cab_obj.parent)
    if edge <= ARC_TOUCH or (wall_length is not None
                             and edge >= wall_length - ARC_TOUCH):
        return ('UNEXPOSED', False, True)
    z0 = cab_obj.location.z
    z1 = z0 + cab_obj.face_frame_cabinet.height
    state = 'EXPOSED'
    for sib in cab_obj.parent.children:
        if sib is cab_obj or not _is_face_frame_carcass(sib):
            continue
        other = _arc_span(sib)
        if other is None:
            continue
        if abs((other[1] if side == 'left' else other[0]) - edge) > ARC_TOUCH:
            continue
        s0 = sib.location.z
        s1 = s0 + sib.face_frame_cabinet.height
        if s1 <= z0 + EPS or s0 >= z1 - EPS:
            continue
        if s0 <= z0 + EPS and s1 >= z1 - EPS:
            return ('UNEXPOSED', False, False)
        state = 'PARTIAL'
    return (state, False, False)


def _on_back_face(obj):
    """True for a direct child of a straight wall standing on the wall's
    back face: turned 180 degrees, so it runs the other way along it."""
    parent = obj.parent
    if parent is None or not parent.get('IS_WALL_BP'):
        return False
    turn = abs(math.remainder(obj.rotation_euler.z, 2.0 * math.pi))
    return (abs(turn - math.pi) < 0.1
            and not hb_types.is_curved_wall(parent))


def _face_xy(obj):
    """obj's location along and out from the wall face it stands on, seen
    from in front of that face: its own location on a wall's front, the
    same reading taken from the far end on its back."""
    x, y = obj.location.x, obj.location.y
    if not _on_back_face(obj):
        return x, y
    try:
        wall = hb_types.GeoNodeWall(obj.parent)
        return (wall.get_input('Length') - x,
                wall.get_input('Thickness') - y)
    except Exception:
        return x, y


def _run_siblings(obj):
    """The other children of obj's parent that stand on the same face."""
    back = _on_back_face(obj)
    return [sib for sib in obj.parent.children
            if sib is not obj and _on_back_face(sib) == back]


def _neighbor_xspan(obj):
    """(x_min, x_max) along the face obj stands on (_face_xy), or None if
    obj is neither a face-frame carcass cabinet nor an appliance.
    Cabinets and appliances grow +X from there. Applied panels are
    excluded - see _is_face_frame_carcass.
    """
    x = _face_xy(obj)[0]
    if _is_face_frame_carcass(obj):
        return (x, x + obj.face_frame_cabinet.width)
    if obj.get('IS_APPLIANCE'):
        try:
            w = hb_types.GeoNodeObject(obj).get_input('Dim X')
        except Exception:
            return None
        return (x, x + w)
    return None


def _neighbor_zspan(obj):
    """(z_min, z_max) in parent-wall local space, or None for unrecognized
    children. Face frame cabinets read height from face_frame_cabinet;
    appliances read Dim Z from their GeoNodeObject input. Applied panels
    are excluded - see _is_face_frame_carcass.
    """
    z = obj.location.z
    if _is_face_frame_carcass(obj):
        return (z, z + obj.face_frame_cabinet.height)
    if obj.get('IS_APPLIANCE'):
        try:
            h = hb_types.GeoNodeObject(obj).get_input('Dim Z')
        except Exception:
            return None
        return (z, z + h)
    return None


def _is_dishwasher(obj):
    return bool(obj.get('IS_APPLIANCE')) and obj.get('APPLIANCE_TYPE') == 'DISHWASHER'


def _is_hood(obj):
    return bool(obj.get('IS_APPLIANCE')) and obj.get('APPLIANCE_TYPE') == 'HOOD'


def _union_zcoverage(bands, z_min, z_max):
    """Union the given [z0, z1] bands clamped to [z_min, z_max] and
    return total covered length. Caller compares to (z_max - z_min) to
    classify FULL / PARTIAL / NONE.
    """
    clamped = []
    for (a, b) in bands:
        a = max(a, z_min)
        b = min(b, z_max)
        if b > a:
            clamped.append((a, b))
    if not clamped:
        return 0.0
    clamped.sort()
    merged = [clamped[0]]
    for (a, b) in clamped[1:]:
        ma, mb = merged[-1]
        if a <= mb + EPS:
            merged[-1] = (ma, max(mb, b))
        else:
            merged.append((a, b))
    return sum(b - a for (a, b) in merged)


# ---------------------------------------------------------------------------
# Per-side detection
# ---------------------------------------------------------------------------

def _wall_length(parent_obj):
    """Read the parent wall's Length input. None if parent isn't a
    GeoNodeWall (e.g. cabinet floating free).
    """
    if parent_obj is None:
        return None
    try:
        return hb_types.GeoNodeWall(parent_obj).get_input('Length')
    except Exception:
        return None


# End-against-wall abutment tolerances (peninsula anchor). Placement
# lands the end exactly flush; the gap tolerance absorbs manual nudges.
# Lateral overlap keeps a cabinet merely passing near a wall's end
# from reading as anchored to it.
_WALL_GAP_TOL = units.inch(0.125)
_WALL_LATERAL_TOL = units.inch(0.5)


def _end_abuts_wall(cab_obj, side):
    """True when a cabinet's left/right end face sits flush against a
    wall face - a free-standing run's peninsula anchor, or the corner
    beside a cabinet on a wall's back face. That end is covered by the
    wall, so it reads UNEXPOSED with the wall scribe.
    """
    if cab_obj.parent is not None and not _on_back_face(cab_obj):
        return False
    return _end_face_on_wall(cab_obj, side)


def _end_face_on_wall(cab_obj, side):
    """True when cab_obj's left/right end face lies on some wall's face,
    facing into it, with real overlap along it."""
    if not _is_face_frame_carcass(cab_obj):
        return False
    cp = cab_obj.face_frame_cabinet
    mw = hb_utils.world_matrix(cab_obj)
    # End face in plan: local x = 0 (left) or width (right), running
    # from the back plane (y=0) to the front (y=-depth).
    end_x = 0.0 if side == 'left' else cp.width
    p0w = mw @ Vector((end_x, 0.0, 0.0))
    p1w = mw @ Vector((end_x, -cp.depth, 0.0))
    p0 = Vector((p0w.x, p0w.y))
    p1 = Vector((p1w.x, p1w.y))
    n_local = Vector((-1.0, 0.0, 0.0)) if side == 'left' else Vector((1.0, 0.0, 0.0))
    n3 = mw.to_3x3() @ n_local
    end_normal = Vector((n3.x, n3.y))
    if end_normal.length < 1e-6:
        return False
    end_normal.normalize()

    cab_z0 = mw.translation.z
    cab_z1 = cab_z0 + cp.height

    for wall_obj in _scene_walls():
        try:
            wall = hb_types.GeoNodeWall(wall_obj)
            if not wall.has_modifier():
                continue
            length = wall.get_input('Length')
            thickness = wall.get_input('Thickness')
            height = wall.get_input('Height')
        except Exception:
            continue
        wm = hb_utils.world_matrix(wall_obj)
        wall_z0 = wm.translation.z
        # Z overlap so a pony wall doesn't anchor an upper above it.
        if cab_z0 >= wall_z0 + height - EPS or cab_z1 <= wall_z0 + EPS:
            continue
        # Front face (local y=0, outward -Y) and back face (+Y).
        for face_y, ny in ((0.0, -1.0), (thickness, 1.0)):
            f0 = wm @ Vector((0.0, face_y, 0.0))
            f1 = wm @ Vector((length, face_y, 0.0))
            a0 = Vector((f0.x, f0.y))
            a1 = Vector((f1.x, f1.y))
            axis = a1 - a0
            if axis.length < 1e-6:
                continue
            axis_n = axis.normalized()
            w3 = wm.to_3x3() @ Vector((0.0, ny, 0.0))
            face_normal = Vector((w3.x, w3.y))
            if face_normal.length < 1e-6:
                continue
            face_normal.normalize()
            # The end must face INTO the wall face.
            if end_normal.dot(face_normal) > -0.7:
                continue
            # Both end-face corners on the wall-face plane...
            if (abs((p0 - a0).dot(face_normal)) > _WALL_GAP_TOL
                    or abs((p1 - a0).dot(face_normal)) > _WALL_GAP_TOL):
                continue
            # ...with real lateral overlap of the wall segment.
            t0 = (p0 - a0).dot(axis_n)
            t1 = (p1 - a0).dot(axis_n)
            lo, hi = min(t0, t1), max(t0, t1)
            if min(hi, axis.length) - max(lo, 0.0) >= _WALL_LATERAL_TOL:
                return True
    return False


# 45-degree corner sink abutment. The sink meets a straight run only
# along its front-corner edge (the recess closes itself there), so
# adjacency is a point-on-end-face test rather than the face-to-face /
# edge-coincidence checks used elsewhere.
_CS_GAP_TOL = units.inch(0.125)


def end_meets_wall(cab_obj, side, tol=None):
    """True when cab_obj's ``side`` ('LEFT' / 'RIGHT', any case) end is
    at the end of the wall run it stands on - the end a wall stile goes
    on. Read on the face the cabinet stands on: a front-face cabinet
    reaches the wall's start or end; a back-face one sits against the
    wall it meets there (a back face's ends are not the wall's ends).
    """
    side = side.lower()
    parent = cab_obj.parent
    if parent is None or not parent.get('IS_WALL_BP'):
        return False
    if _on_back_face(cab_obj):
        return _end_abuts_wall(cab_obj, side)
    tol = EPS if tol is None else tol
    x = _face_xy(cab_obj)[0]
    if side == 'left':
        at_end = x <= tol
    else:
        length = _wall_length(parent)
        at_end = (length is not None
                  and x + cab_obj.face_frame_cabinet.width >= length - tol)
    return at_end and _wall_end_closed(cab_obj, side)


def _wall_end_closed(cab_obj, side):
    """True when another wall meets the end of the wall cab_obj stands on
    at its ``side`` ('left' = the wall's start). An open wall end has
    nothing past it, so a cabinet flush with it reads like any open end,
    the same as on a wall's back face (_end_abuts_wall)."""
    try:
        wall = hb_types.GeoNodeWall(cab_obj.parent)
        if wall.get_connected_wall(side, include_loop_seam=True) is not None:
            return True
    except Exception:
        return True
    # A wall butting into the middle of another is not joined to it.
    return _end_face_on_wall(cab_obj, side)


def _zspans_overlap(obj_a, obj_b):
    a0 = hb_utils.world_matrix(obj_a).translation.z
    a1 = a0 + obj_a.face_frame_cabinet.height
    b0 = hb_utils.world_matrix(obj_b).translation.z
    b1 = b0 + obj_b.face_frame_cabinet.height
    return a0 < b1 - EPS and b0 < a1 - EPS


def _sink_front_corner(sink_obj, side):
    """World-space XY front corner of a corner sink's plan footprint on
    the given side (local (0, -depth) for left, (width, -depth) for
    right). This is the edge a closing neighbor's end face meets.
    """
    sp = sink_obj.face_frame_cabinet
    lx = 0.0 if side == 'left' else sp.width
    w = hb_utils.world_matrix(sink_obj) @ Vector((lx, -sp.depth, 0.0))
    return Vector((w.x, w.y))


def _end_face_hits_point(cab_obj, side, pt):
    """True when world-XY point pt lies on cab_obj's left/right end
    face (back corner to front corner in plan) within tolerance.
    """
    cp = cab_obj.face_frame_cabinet
    mw = hb_utils.world_matrix(cab_obj)
    end_x = 0.0 if side == 'left' else cp.width
    p0w = mw @ Vector((end_x, 0.0, 0.0))
    p1w = mw @ Vector((end_x, -cp.depth, 0.0))
    p0 = Vector((p0w.x, p0w.y))
    p1 = Vector((p1w.x, p1w.y))
    axis = p1 - p0
    length = axis.length
    if length < 1e-6:
        return False
    axis_n = axis / length
    d = pt - p0
    lateral = d.dot(axis_n)
    if lateral < -_CS_GAP_TOL or lateral > length + _CS_GAP_TOL:
        return False
    perp = abs(d.x * -axis_n.y + d.y * axis_n.x)
    return perp <= _CS_GAP_TOL


def _abutting_corner_sink(cab_obj, side):
    """The committed 45-degree corner sink whose front corner lies on
    cab_obj's side end face, or None. Covers both walls of the corner -
    the sink is only parented to one of them, so the sibling scan in
    _side_exposure never sees it from the other.
    """
    for obj in _scene_carcasses():
        if not obj.get('HB_CORNER_SINK_45') or obj is cab_obj:
            continue
        if not _zspans_overlap(cab_obj, obj):
            continue
        for sink_side in ('left', 'right'):
            if _end_face_hits_point(
                    cab_obj, side, _sink_front_corner(obj, sink_side)):
                return obj
    return None


def _corner_sink_closing_neighbors(sink_obj, side):
    """Carcass cabinets whose end face passes through the given side's
    front corner of a 45-degree corner sink - the runs that close the
    recess on that side.
    """
    corner = _sink_front_corner(sink_obj, side)
    hits = []
    for obj in _scene_carcasses():
        if obj is sink_obj or obj.get('HB_CORNER_SINK_45'):
            continue
        if not _zspans_overlap(sink_obj, obj):
            continue
        for cab_side in ('left', 'right'):
            if _end_face_hits_point(obj, cab_side, corner):
                hits.append(obj)
                break
    return hits


# ---------------------------------------------------------------------------
# Corner cabinet arm ends
# ---------------------------------------------------------------------------

# A corner arm meets a neighbouring run end to end; placement lands the
# two ends on the same point and the tolerance absorbs manual nudges.
# Matches the tolerance the placement stile-type detection uses for the
# same meeting points.
_CORNER_MEET_TOL = units.inch(1.0)


def _is_corner_cabinet(obj):
    """True for the L-shaped corner cabinets (pie cut / diagonal). Their
    open ends are the two arm ends sitting on different walls, so the
    axis-aligned sibling scan can't reason about them.
    """
    cab = getattr(obj, 'face_frame_cabinet', None)
    if cab is None:
        return False
    return getattr(cab, 'corner_type', 'NONE') != 'NONE'


def _end_meet_point(obj, side):
    """World-XY point where obj's given end meets an abutting run - that
    end's corner on the wall line. A straight carcass meets at its back
    corner (local (0, 0) left, (width, 0) right); a corner cabinet's
    left arm runs out along -Y and meets at (0, -depth), its right arm
    at (width, 0).
    """
    cab = obj.face_frame_cabinet
    if side == 'left':
        local = (Vector((0.0, -cab.depth, 0.0)) if _is_corner_cabinet(obj)
                 else Vector((0.0, 0.0, 0.0)))
    else:
        local = Vector((cab.width, 0.0, 0.0))
    w = hb_utils.world_matrix(obj) @ local
    return Vector((w.x, w.y))


def _meeting_end_neighbor(cab_obj, side, corners_only=False):
    """Carcass cabinet whose own end meets cab_obj's given end, or None.

    Works across parent walls: a corner cabinet is parented to one wall
    while its other arm runs along the perpendicular one, so neither run
    shows up in the other's sibling scan. Z-spans must overlap so an
    upper never reads as covering the base below it.
    """
    pt = _end_meet_point(cab_obj, side)
    for obj in _scene_carcasses():
        if obj is cab_obj:
            continue
        if corners_only and not _is_corner_cabinet(obj):
            continue
        if not _zspans_overlap(cab_obj, obj):
            continue
        for other_side in ('left', 'right'):
            if (_end_meet_point(obj, other_side) - pt).length <= _CORNER_MEET_TOL:
                return obj
    return None


# ---------------------------------------------------------------------------
# Toe kick continuation
# ---------------------------------------------------------------------------

def _reaches_kick_band(z0, kick_h, lo, hi):
    """True when a neighbour spanning [lo, hi] reaches down into the toe
    kick band [z0, z0 + kick_h] of a cabinet standing at z0 - i.e. it
    stands on the same floor rather than hanging above the kick."""
    top = z0 + max(kick_h, EPS * 10.0)
    return lo < top - EPS and hi > z0 + EPS


def _same_facing(obj_a, obj_b):
    """True when two cabinets face the same way (their local +X axes
    agree in plan). Keeps a back-to-back island run, whose back corner
    can land on ours, from reading as a run continuing past our end."""
    xa = hb_utils.world_matrix(obj_a).to_3x3() @ Vector((1.0, 0.0, 0.0))
    xb = hb_utils.world_matrix(obj_b).to_3x3() @ Vector((1.0, 0.0, 0.0))
    a = Vector((xa.x, xa.y))
    b = Vector((xb.x, xb.y))
    if a.length < 1e-6 or b.length < 1e-6:
        return False
    return a.normalized().dot(b.normalized()) > 0.99


def kick_continues_past_end(cab_obj, side):
    """True when the toe kick line carries on past cab_obj's given end
    ('left' / 'right'), so a finish kick there should run out to the
    cabinet's edge to meet it. That's the case when the end is closed
    by a wall, or when another floor-standing cabinet meets the end -
    a run neighbour on the same wall, a corner cabinet's arm end, or a
    45-degree corner sink's closing corner.

    False when nothing carrying a kick meets the end: an appliance, an
    open gap, or the face of a blind corner cabinet the end butts
    against. The finish kick then stops flush with the side's outer
    face rather than running on into the scribe gap. (An end butting
    a square-on run's face is settled first by finish_kick_corner,
    which turns the kick into that run's.)
    """
    if not _is_face_frame_carcass(cab_obj):
        return True
    cab = cab_obj.face_frame_cabinet
    kick_h = getattr(cab, 'toe_kick_height', 0.0)
    parent = cab_obj.parent

    if parent is None or _on_back_face(cab_obj):
        if _end_abuts_wall(cab_obj, side):
            return True
    if parent is not None:
        cab_x = _face_xy(cab_obj)[0]
        if not _on_back_face(cab_obj):
            if side == 'left' and cab_x <= EPS:
                return True
            wall_length = _wall_length(parent)
            if (side == 'right' and wall_length is not None
                    and cab_x + cab.width >= wall_length - EPS):
                return True
        # Run neighbour on the same wall: its near edge lands on ours.
        cab_z = cab_obj.location.z
        target_x = cab_x if side == 'left' else cab_x + cab.width
        for sib in _run_siblings(cab_obj):
            if not _is_face_frame_carcass(sib):
                continue
            xspan = _neighbor_xspan(sib)
            if xspan is None:
                continue
            sib_near_x = xspan[1] if side == 'left' else xspan[0]
            if abs(sib_near_x - target_x) > EPS:
                continue
            zspan = _neighbor_zspan(sib)
            if zspan is not None and _reaches_kick_band(
                    cab_z, kick_h, zspan[0], zspan[1]):
                return True

    # Neighbours the sibling scan can't see: a corner cabinet reaching
    # over from the perpendicular wall, or (off-wall) another island
    # cabinet whose end meets ours.
    pt = _end_meet_point(cab_obj, side)
    z0 = hb_utils.world_matrix(cab_obj).translation.z
    corner_self = _is_corner_cabinet(cab_obj)
    for obj in _scene_carcasses():
        if obj is cab_obj:
            continue
        corner_other = _is_corner_cabinet(obj)
        if parent is not None and not (corner_self or corner_other):
            continue
        o_z0 = hb_utils.world_matrix(obj).translation.z
        if not _reaches_kick_band(
                z0, kick_h, o_z0, o_z0 + obj.face_frame_cabinet.height):
            continue
        for other_side in ('left', 'right'):
            if (_end_meet_point(obj, other_side) - pt).length > _CORNER_MEET_TOL:
                continue
            if corner_self or corner_other:
                return True
            if other_side != side and _same_facing(cab_obj, obj):
                return True

    if parent is not None and _abutting_corner_sink(cab_obj, side) is not None:
        return True
    return False


def end_kick_inset_closure(cab_obj, side, setback):
    """Where a floor-standing run neighbour on the same wall closes
    cab_obj's inset end ('left' / 'right'), or None. Returns a dict in
    cab_obj's own space:

      y         front face of the neighbour's sub kick
      finish_t  thickness of the finish kick on that face (0 = none)
      gap       from cab_obj's end to the neighbour's side panel

    Applies when the neighbour covers the end back to within
    ``setback`` of the cabinet front - nothing of the end shows behind
    the toe kick line, so the recess at that end only needs to run back
    to the neighbour's kick, where a filler in line with that kick
    closes it. A shallower neighbour that leaves more of the end
    showing than the setback does not count; the inset stays open the
    full depth.
    """
    if not _is_face_frame_carcass(cab_obj):
        return None
    parent = cab_obj.parent
    if parent is None or _is_corner_cabinet(cab_obj):
        return None
    cab = cab_obj.face_frame_cabinet
    kick_h = getattr(cab, 'toe_kick_height', 0.0)
    cab_x, cab_y = _face_xy(cab_obj)
    cab_z = cab_obj.location.z
    target_x = cab_x if side == 'left' else cab_x + cab.width
    own_front = _side_front_y(cab_obj, side)
    other_side = 'right' if side == 'left' else 'left'
    for sib in _run_siblings(cab_obj):
        if not _is_face_frame_carcass(sib):
            continue
        if _is_corner_cabinet(sib):
            continue
        xspan = _neighbor_xspan(sib)
        if xspan is None:
            continue
        sib_near_x = xspan[1] if side == 'left' else xspan[0]
        if abs(sib_near_x - target_x) > EPS:
            continue
        zspan = _neighbor_zspan(sib)
        if zspan is None or not _reaches_kick_band(
                cab_z, kick_h, zspan[0], zspan[1]):
            continue
        # Fronts are at negative Y; how far the neighbour's front sits
        # behind ours is the part of our end left showing.
        sib_front = _side_front_y(sib, other_side)
        if sib_front - own_front > setback + EPS:
            continue
        sib_cab = sib.face_frame_cabinet
        face = sib_front + getattr(sib_cab, 'toe_kick_setback', 0.0)
        finish_t = 0.0
        if getattr(sib_cab, 'include_finish_toe_kick', False):
            finish_t = getattr(sib_cab, 'finish_toe_kick_thickness', 0.0)
        # The neighbour's side stands its scribe in from the shared
        # edge; a finished end has no scribe gap to cross.
        gap = 0.0
        if getattr(sib_cab, other_side + '_finished_end_condition',
                   '') == 'UNFINISHED':
            gap = max(0.0, getattr(sib_cab, other_side + '_scribe', 0.0))
        return {
            'y': face - cab_y,
            'finish_t': max(0.0, finish_t),
            'gap': gap,
        }
    return None


def finish_kick_reach_stale(cab_obj):
    """True when a neighbour change since the cabinet last built moves
    where its finish kick should end. The solver records, per end it
    had to decide, how the kick ended; this re-asks the scene for those
    ends. A notched-kick cabinet with no full record was built before
    the record existed and rebuilds once to pick it up."""
    recorded = cab_obj.get(FINISH_KICK_REACH_KEY)
    corners = cab_obj.get(FINISH_KICK_CORNER_KEY)
    try:
        recorded = list(recorded)
        corners = [float(v) for v in corners]
    except (TypeError, ValueError):
        return _finish_kick_planes(cab_obj) is not None
    if len(recorded) != 2 or len(corners) != 6:
        return _finish_kick_planes(cab_obj) is not None
    for i, (side, value) in enumerate(zip(('left', 'right'), recorded)):
        if value not in (0, 1, 2, 3):
            continue
        corner = finish_kick_corner(cab_obj, side)
        if value == 2:
            if corner is None:
                return True
            was = corners[i * 3:i * 3 + 3]
            if (abs(corner['back_x'] - was[0]) > 1e-6
                    or abs(corner['front_x'] - was[1]) > 1e-6
                    or bool(corner['miter']) != bool(was[2])):
                return True
            continue
        if corner is not None:
            return True
        if value in (0, 1) and bool(value) != kick_continues_past_end(
                cab_obj, side):
            return True
    return False


def finish_kick_corner_partners(cab_obj):
    """Cabinets whose finish kick meets cab_obj's at a corner - the ones
    it met when it last built and the ones it meets now - so a change
    on either side of a corner refreshes the other."""
    found = []
    names = str(cab_obj.get(FINISH_KICK_CORNER_WITH_KEY, '')).split('|')
    for name in names:
        obj = bpy.data.objects.get(name) if name else None
        if obj is not None and obj is not cab_obj and obj not in found:
            found.append(obj)
    for side in ('left', 'right'):
        try:
            corner = finish_kick_corner(cab_obj, side)
        except Exception:
            corner = None
        if corner is not None and corner['partner'] not in found:
            found.append(corner['partner'])
    return found


# ---------------------------------------------------------------------------
# Finish kick corners
# ---------------------------------------------------------------------------
# Where two runs meet square at an inside corner with one run's end
# butted against the other's front - a blind corner, a voided corner,
# or a plain L where one run stops at the other's face - the two finish
# kicks run on to the corner and mitre together there, the way they're
# fitted on site. Each kick's back face ends on the other's back face
# and its front face on the other's front face, so the two cut faces
# meet on the diagonal. When the butted run's kick carries on past the
# meeting (a run butting the middle of another's face) the butting
# kick just runs to the other's front face instead.

_KICK_CORNER_BUTT_TOL = units.inch(1.0)
_KICK_CORNER_FLOOR_TOL = units.inch(0.5)


def _finish_kick_planes(obj):
    """(front_y, back_y) in obj's local space of its finish toe kick
    board's front and back faces, or None when obj carries no notched
    kick finish a corner could mitre against. Corner cabinets, corner
    sinks and angled-front cabinets resolve their kicks their own way
    and stay out."""
    if not _is_face_frame_carcass(obj):
        return None
    if obj.get('IS_LEG_PRODUCT'):
        return _leg_kick_planes(obj)
    if _is_corner_cabinet(obj) or obj.get('HB_CORNER_SINK_45'):
        return None
    cab = obj.face_frame_cabinet
    if cab.cabinet_type not in ('BASE', 'TALL', 'LAP_DRAWER'):
        return None
    if getattr(cab, 'toe_kick_type', 'NOTCH') != 'NOTCH':
        return None
    if not getattr(cab, 'include_finish_toe_kick', False):
        return None
    if (getattr(cab, 'unlock_left_depth', False)
            or getattr(cab, 'unlock_right_depth', False)):
        return None
    back = -cab.depth + cab.toe_kick_setback
    return (back - cab.finish_toe_kick_thickness, back)


def leg_has_finish_kick(obj):
    """True when a leg product builds a recessed finish kick: one it
    owns both faces of or stands between runs, with a kick and the
    finish option on (LegProductFaceFrameCabinet's tkfin_visible)."""
    leg = getattr(obj, 'leg_product', None)
    cab = obj.face_frame_cabinet
    if leg is None or leg.is_column or leg.toe_kick_height <= 0.0:
        return False
    from . import support_leg
    if support_leg.kind(obj):
        return False        # one panel to the floor: no kick at all
    if leg.toe_kick_setback < cab.face_frame_thickness:
        return False        # flush kick: no facing
    if not (leg.only_stile
            or leg.finish_type in ('FINISH_BOTH', 'INTERMEDIATE')):
        return False
    return (cab.include_finish_toe_kick
            and cab.finish_toe_kick_thickness > 0.0)


def _leg_kick_planes(obj):
    """(front_y, back_y) of a leg product's finish kick facing, or None."""
    if not leg_has_finish_kick(obj):
        return None
    cab = obj.face_frame_cabinet
    back = -cab.depth + obj.leg_product.toe_kick_setback
    return (back - cab.finish_toe_kick_thickness, back)


def _plan_axis(mw, x, y):
    w = mw.to_3x3() @ Vector((x, y, 0.0))
    v = Vector((w.x, w.y))
    if v.length < 1e-9:
        return None
    return v.normalized()


def _end_butts_front(obj, side, other):
    """True when obj's given end face sits against other's front face:
    both end corners on other's front plane, the end facing into it,
    and the two overlapping along other's width."""
    cab = obj.face_frame_cabinet
    ocab = other.face_frame_cabinet
    mw = hb_utils.world_matrix(obj)
    omw = hb_utils.world_matrix(other)
    end_x = 0.0 if side == 'left' else cab.width
    out = _plan_axis(mw, -1.0 if side == 'left' else 1.0, 0.0)
    front_n = _plan_axis(omw, 0.0, -1.0)
    if out is None or front_n is None or out.dot(front_n) > -0.99:
        return False
    oinv = omw.inverted_safe()
    lo = hi = None
    for y in (0.0, -cab.depth):
        p = oinv @ (mw @ Vector((end_x, y, 0.0)))
        if abs(p.y + ocab.depth) > _KICK_CORNER_BUTT_TOL:
            return False
        lo = p.x if lo is None else min(lo, p.x)
        hi = p.x if hi is None else max(hi, p.x)
    return (min(hi, ocab.width) - max(lo, 0.0)) > -_KICK_CORNER_BUTT_TOL


def _kick_lines_local_x(cab_obj, other, planes):
    """Local X in cab_obj's space of other's kick front and back faces
    (other square to cab_obj, so each is a line x = constant)."""
    inv = hb_utils.world_matrix(cab_obj).inverted_safe()
    omw = hb_utils.world_matrix(other)
    front = (inv @ (omw @ Vector((0.0, planes[0], 0.0)))).x
    back = (inv @ (omw @ Vector((0.0, planes[1], 0.0)))).x
    return front, back


def _back_covers_end(coverer, obj, side):
    """True when coverer's back plane lies at or past obj's given end
    (in obj's local X): its body fills the corner beyond that end, so
    obj's kick between the end and the corner is out of sight."""
    inv = hb_utils.world_matrix(obj).inverted_safe()
    back_x = (inv @ (hb_utils.world_matrix(coverer)
                     @ Vector((0.0, 0.0, 0.0)))).x
    if side == 'left':
        return back_x <= _KICK_CORNER_BUTT_TOL
    return back_x >= obj.face_frame_cabinet.width - _KICK_CORNER_BUTT_TOL


def _angled_kick_corner(cab_obj, side, own, other, planes):
    """(back_x, front_x, True) where cab_obj's finish kick meets other's
    at an angled corner, or None.

    Two runs turned at any angle (a 135 or a 136.5 corner off an angled
    wall) whose fronts meet at the given end: each kick runs on to where
    its front face crosses the other's front face, and its back face to
    where the back faces cross, so the two boards meet in a mitre on the
    corner's bisector - an inside corner and an outside one alike.
    """
    cab = cab_obj.face_frame_cabinet
    ocab = other.face_frame_cabinet
    mw = hb_utils.world_matrix(cab_obj)
    omw = hb_utils.world_matrix(other)
    edge = 0.0 if side == 'left' else cab.width
    corner = mw @ Vector((edge, -cab.depth, 0.0))
    meets = False
    for o_edge in (0.0, ocab.width):
        p = omw @ Vector((o_edge, -ocab.depth, 0.0))
        if (Vector((p.x, p.y)) - Vector((corner.x, corner.y))).length \
                <= _KICK_CORNER_BUTT_TOL:
            meets = True
            break
    if not meets:
        return None
    inv = mw.inverted_safe()

    def crossing(own_y, other_y):
        # other's kick line (a face at other_y) in our space, crossed
        # with our face line y = own_y.
        a = inv @ (omw @ Vector((0.0, other_y, 0.0)))
        b = inv @ (omw @ Vector((1.0, other_y, 0.0)))
        dy = b.y - a.y
        if abs(dy) < 1e-9:
            return None
        return a.x + (own_y - a.y) * (b.x - a.x) / dy

    front_x = crossing(own[0], planes[0])
    back_x = crossing(own[1], planes[1])
    if front_x is None or back_x is None:
        return None
    # A crossing far from the end is two runs that only touch at a
    # corner, not a kick turning it.
    reach = max(abs(front_x - edge), abs(back_x - edge))
    if reach > cab.depth:
        return None
    return (back_x, front_x, True)


def finish_kick_corner(cab_obj, side):
    """How cab_obj's finish kick ends where it meets a square-on run's
    kick at an inside corner, or a run turned at any other angle whose
    front meets this end (see _angled_kick_corner), or None when that
    end meets no such kick.

    Returns {'partner', 'back_x', 'front_x', 'miter'}: the local X where
    the kick's back face and front face end. miter is True when both
    kicks turn the corner and meet on the diagonal, False when this
    kick butts the face of one that carries on past it (then back_x ==
    front_x).
    """
    own = _finish_kick_planes(cab_obj)
    if own is None:
        return None
    cab = cab_obj.face_frame_cabinet
    mw = hb_utils.world_matrix(cab_obj)
    x_axis = _plan_axis(mw, 1.0, 0.0)
    if x_axis is None:
        return None
    z0 = mw.translation.z
    edge = 0.0 if side == 'left' else cab.width
    out = -1.0 if side == 'left' else 1.0
    best = None
    for obj in _scene_carcasses():
        if obj is cab_obj:
            continue
        planes = _finish_kick_planes(obj)
        if planes is None:
            continue
        omw = hb_utils.world_matrix(obj)
        if abs(omw.translation.z - z0) > _KICK_CORNER_FLOOR_TOL:
            continue
        o_axis = _plan_axis(omw, 1.0, 0.0)
        if o_axis is None:
            continue
        if abs(o_axis.dot(x_axis)) < 0.99:
            # Fronts meeting corner to corner - at any angle, a square
            # voided corner included - mitre on the bisector.
            result = _angled_kick_corner(cab_obj, side, own, obj, planes)
            if result is not None:
                dist = abs(result[0] - edge)
                if best is None or dist < best[0]:
                    best = (dist, obj, result)
                continue
        if abs(o_axis.dot(x_axis)) > 0.02:
            continue
        front_x, back_x = _kick_lines_local_x(cab_obj, obj, planes)
        # Inside corner: heading out past this end, the other kick's
        # front face comes before its back face.
        if out * (back_x - front_x) <= 0.0:
            continue
        ocab = obj.face_frame_cabinet
        reach = out * (back_x - edge)
        if reach > ocab.depth + _KICK_CORNER_BUTT_TOL:
            continue
        # A cabinet narrower than the corner it sits in keeps its kick.
        if reach < -(cab.width - _KICK_CORNER_BUTT_TOL):
            continue
        result = None
        if _end_butts_front(cab_obj, side, obj):
            # Our end against their front: mitre when our body hides
            # their kick from the meeting on to their nearer end, else
            # butt their front face.
            if any(_back_covers_end(cab_obj, obj, o_side)
                   for o_side in ('left', 'right')):
                result = (back_x, front_x, True)
            else:
                result = (front_x, front_x, False)
        elif reach >= -(ocab.depth + _KICK_CORNER_BUTT_TOL):
            # Their end against our front, their body over our end.
            butts = any(_end_butts_front(obj, o_side, cab_obj)
                        for o_side in ('left', 'right'))
            if butts and _back_covers_end(obj, cab_obj, side):
                result = (back_x, front_x, True)
        if result is None:
            continue
        dist = abs(result[0] - edge)
        if best is None or dist < best[0]:
            best = (dist, obj, result)
    if best is None:
        return None
    _dist, obj, (back_x, front_x, miter) = best
    return {'partner': obj, 'back_x': back_x, 'front_x': front_x,
            'miter': miter}


def leg_kick_corner(leg_obj, side):
    """finish_kick_corner for a leg product's kick facing when it mitres
    there, else None (a leg's facing only ever mitres or stops)."""
    try:
        corner = finish_kick_corner(leg_obj, side)
    except Exception:
        return None
    if corner is None or not corner['miter']:
        return None
    return corner


def _leg_corner_value(corners):
    value, partners = [], []
    for side in ('LEFT', 'RIGHT'):
        c = corners.get(side)
        if c is None:
            value.extend((0.0, 0.0, 0.0))
            partners.append('')
        else:
            value.extend((float(c['back_x']), float(c['front_x']), 1.0))
            partners.append(c['partner'].name)
    return value, '|'.join(partners)


def stamp_leg_kick_corners(leg_obj, corners):
    """Record the corners a leg's kick facing mitred at when it built.
    corners: {'LEFT'|'RIGHT': leg_kick_corner result}."""
    value, partners = _leg_corner_value(corners)
    try:
        current = leg_obj.get(FINISH_KICK_CORNER_KEY)
        if (current is None or len(current) != 6
                or any(abs(a - b) > 1e-9 for a, b in zip(current, value))):
            leg_obj[FINISH_KICK_CORNER_KEY] = value
        if leg_obj.get(FINISH_KICK_CORNER_WITH_KEY) != partners:
            leg_obj[FINISH_KICK_CORNER_WITH_KEY] = partners
    except Exception:
        pass


def leg_kick_corner_stale(leg_obj):
    """True when the corners a leg's finish kick meets now differ from
    the ones it mitred at when it last built. A leg with a finish kick
    and no record rebuilds once to pick it up."""
    if not leg_has_finish_kick(leg_obj):
        return False
    recorded = leg_obj.get(FINISH_KICK_CORNER_KEY)
    try:
        recorded = [float(v) for v in recorded]
    except (TypeError, ValueError):
        return True
    if len(recorded) != 6:
        return True
    corners = {}
    for side in ('LEFT', 'RIGHT'):
        corner = leg_kick_corner(leg_obj, side.lower())
        if corner is not None:
            corners[side] = corner
    value, _partners = _leg_corner_value(corners)
    return any(abs(a - b) > 1e-6 for a, b in zip(recorded, value))


# Object ID-prop the solver stamps with [left, right] finish kick
# reach: 1 = ran to the cabinet edge, 0 = stopped at the side, 2 = met
# a square-on run's kick at a corner, 3 = a shown end running to the
# edge, -1 = that end doesn't depend on its neighbours.
FINISH_KICK_REACH_KEY = 'hb_finish_kick_reach'
# [left back x, left front x, left mitred, right ...] of the ends
# stamped 2 (zeros elsewhere), so a partner moving re-ends the kick.
FINISH_KICK_CORNER_KEY = 'hb_finish_kick_corner'
# 'left|right' names of the cabinets those corner ends met.
FINISH_KICK_CORNER_WITH_KEY = 'hb_finish_kick_corner_with'


# How far a neighbor's front may sit behind this side's front before
# the step reads as an exposed strip of the side.
_DEPTH_TOL = units.inch(0.125)


def _side_front_y(cab_obj, side):
    """Front plane Y of one end of a face-frame carcass, out from the
    wall face it stands on (_face_xy). An unlocked side depth (angled front) wins over the
    cabinet depth at that end."""
    cab = cab_obj.face_frame_cabinet
    depth = cab.depth
    if getattr(cab, f'unlock_{side}_depth', False):
        depth = getattr(cab, f'{side}_depth', depth)
    return _face_xy(cab_obj)[1] - depth


def _side_exposure(cab_obj, side):
    """Returns (exposure_state, dishwasher_adjacent, wall_edge).

    wall_edge is True only when UNEXPOSED was reached by hitting the
    parent wall's start/end - it's the signal _resolve_scribe uses to
    pick 0.5" (wall) vs. 0.25" (neighbor) on unfinished sides. PARTIAL
    and EXPOSED never carry wall_edge=True since the early-return
    happens before the neighbor loop.
    """
    # Corner cabinets are L-shaped and their two open ends sit on
    # different walls. The sibling scan below only ever sees one wall's
    # children, and it reads the left arm end as the wall start, so
    # corners resolve by meeting point instead: an end another run
    # meets is covered, an end nothing meets is open to the room.
    if _is_corner_cabinet(cab_obj):
        if _meeting_end_neighbor(cab_obj, side) is not None:
            return ('UNEXPOSED', False, False)
        return ('EXPOSED', False, False)

    parent = cab_obj.parent
    if parent is None:
        # Free-standing (island / peninsula): an end flush against a
        # wall face is the peninsula anchor - covered, wall scribe.
        if _end_abuts_wall(cab_obj, side):
            return ('UNEXPOSED', False, True)
        return ('EXPOSED', False, False)

    # Committed 45-degree corner sink: the axis-aligned checks below
    # can't reason about its rotated footprint. A side reads covered
    # (unfinished) when a neighbor's end face meets that side's front
    # corner - the run that closes the recess; open to the room until
    # then.
    if cab_obj.get('HB_CORNER_SINK_45'):
        if _corner_sink_closing_neighbors(cab_obj, side):
            return ('UNEXPOSED', False, False)
        return ('EXPOSED', False, False)

    if _on_curved_wall(cab_obj):
        return _arc_side_exposure(cab_obj, side)

    cab = cab_obj.face_frame_cabinet
    cab_x = _face_xy(cab_obj)[0]
    cab_z = cab_obj.location.z
    cab_w = cab.width
    cab_h = cab.height

    if _on_back_face(cab_obj):
        # A wall's ends are where its front face's corners are, not its
        # back's: go by the wall the end stands against.
        if _end_abuts_wall(cab_obj, side):
            return ('UNEXPOSED', False, True)
    else:
        # The wall's start or end, when another wall meets it there.
        if end_meets_wall(cab_obj, side):
            return ('UNEXPOSED', False, True)

    target_x = cab_x if side == 'left' else cab_x + cab_w
    own_front = _side_front_y(cab_obj, side)
    other_side = 'right' if side == 'left' else 'left'
    bands = []
    # Bands from neighbors that reach at least as far forward as this
    # side. A shallower cabinet beside a deeper one leaves the front of
    # the deeper side showing, so it only counts toward PARTIAL.
    full_depth_bands = []
    dishwasher_seen = False
    hood_seen = False

    for sib in _run_siblings(cab_obj):
        xspan = _neighbor_xspan(sib)
        if xspan is None:
            continue
        # Sibling's near edge must coincide with our side's X.
        sib_near_x = xspan[1] if side == 'left' else xspan[0]
        if abs(sib_near_x - target_x) > EPS:
            continue
        zspan = _neighbor_zspan(sib)
        if zspan is None:
            continue
        # A range hood's cage runs from the upper-cabinet base to the
        # ceiling, but the hood itself never hides the side beside it
        # (canopy and duct cover are narrower and shallower than the
        # cage). It doesn't count as coverage; it leaves the side at
        # least partially open so the auto pick finishes it.
        if _is_hood(sib):
            hood_seen = True
            continue
        bands.append(zspan)
        if (not _is_face_frame_carcass(sib) or sib.get('IS_LEG_PRODUCT')
                or _side_front_y(sib, other_side) <= own_front + _DEPTH_TOL):
            full_depth_bands.append(zspan)
        if _is_dishwasher(sib):
            dishwasher_seen = True

    if not bands:
        if hood_seen:
            return ('PARTIAL', False, False)
        # No collinear sibling: a 45-degree corner sink whose front
        # corner meets this end face still covers the side (the side
        # faces the closed corner recess) - unfinished, neighbor
        # scribe.
        if _abutting_corner_sink(cab_obj, side) is not None:
            return ('UNEXPOSED', False, False)
        # A corner cabinet reaching over from the perpendicular wall is
        # not a sibling either, so its arm end closing this side never
        # shows up in the scan above.
        if _meeting_end_neighbor(cab_obj, side, corners_only=True) is not None:
            return ('UNEXPOSED', False, False)
        return ('EXPOSED', False, False)

    full_coverage = _union_zcoverage(full_depth_bands, cab_z, cab_z + cab_h)
    if full_coverage >= cab_h - EPS:
        return ('UNEXPOSED', dishwasher_seen, False)
    coverage = _union_zcoverage(bands, cab_z, cab_z + cab_h)
    if coverage > EPS or hood_seen:
        return ('PARTIAL', dishwasher_seen, False)
    return ('EXPOSED', False, False)


# Back-to-back abutment tolerances. A cabinet placed against the back of
# another run sits with its carcass back plane flush against that run's
# back plane; these decide when two back faces read as the same plane.
_BACK_GAP_TOL = units.inch(0.125)    # plane separation along the normal
_BACK_LATERAL_TOL = units.inch(0.5)  # min lateral overlap to count


def _back_face_segment(cab_obj):
    """World-space back face of a free-standing face-frame carcass.

    Returns (p0, p1, outward_normal) as XY-plane mathutils Vectors, or
    None for wall-parented cabinets and non-carcass roots. The back-to-
    back case only arises between free-standing island runs, which may
    be gathered in a cabinet group.
    """
    parent = cab_obj.parent
    while parent is not None and parent.get('IS_CAGE_GROUP'):
        parent = parent.parent
    if parent is not None:
        return None
    if not _is_face_frame_carcass(cab_obj):
        return None
    cp = cab_obj.face_frame_cabinet
    mw = hb_utils.world_matrix(cab_obj)
    # Carcass origin is back-left; depth extrudes -Y toward the front, so
    # the back edge runs local (0,0) to (width,0) and the outward back
    # normal is local +Y (pointing away from the carcass interior).
    bl = mw @ Vector((0.0, 0.0, 0.0))
    br = mw @ Vector((cp.width, 0.0, 0.0))
    p0 = Vector((bl.x, bl.y))
    p1 = Vector((br.x, br.y))
    n3 = mw.to_3x3() @ Vector((0.0, 1.0, 0.0))
    normal = Vector((n3.x, n3.y))
    if normal.length > 1e-6:
        normal.normalize()
    return (p0, p1, normal)


def _backs_coincident(seg_a, seg_b):
    """True when two back-face segments sit back-to-back: same world
    plane, opposing outward normals, enough lateral overlap.
    """
    p0a, p1a, na = seg_a
    p0b, p1b, nb = seg_b
    # Opposing normals: the carcasses face into each other.
    if na.dot(nb) > -0.999:
        return False
    # Same plane: b's near endpoint sits on a's back line within tol.
    if abs((p0b - p0a).dot(na)) > _BACK_GAP_TOL:
        return False
    # Lateral overlap measured along a's back edge.
    axis = p1a - p0a
    length = axis.length
    if length < 1e-6:
        return False
    axis = axis / length
    tb0 = (p0b - p0a).dot(axis)
    tb1 = (p1b - p0a).dot(axis)
    b_lo, b_hi = min(tb0, tb1), max(tb0, tb1)
    overlap = min(length, b_hi) - max(0.0, b_lo)
    return overlap >= _BACK_LATERAL_TOL


def _find_back_abutting_cabinets(cab_obj):
    """Free-standing face-frame carcass cabinets whose back face is flush
    against cab_obj's back face. Empty for wall-parented cabinets: the
    back-to-back case only happens off-wall. Grouped cabinets are left
    out too; their back exposure is settled by having a parent.
    """
    if cab_obj.parent is not None:
        return []
    seg = _back_face_segment(cab_obj)
    if seg is None:
        return []
    hits = []
    for obj in _scene_carcasses():
        if obj is cab_obj or obj.parent is not None:
            continue
        other = _back_face_segment(obj)
        if other is None:
            continue
        if _backs_coincident(seg, other):
            hits.append(obj)
    return hits


def _back_exposure(cab_obj):
    """UNEXPOSED when the cabinet is wall-parented (back to the wall) or
    when its carcass back is flush against another free-standing run
    (island placed back-to-back). EXPOSED otherwise.
    """
    if cab_obj.parent is not None:
        return 'UNEXPOSED'
    if _find_back_abutting_cabinets(cab_obj):
        return 'UNEXPOSED'
    return 'EXPOSED'


# ---------------------------------------------------------------------------
# Finish-type resolution + per-cabinet recalc
# ---------------------------------------------------------------------------

def _resolve_finish_type(scene_props, exposure_state, dishwasher_adjacent,
                         side='left'):
    """Priority rule: dishwasher beats partial beats fully-exposed
    beats unexposed. Returns a value from FIN_END_ITEMS.

    The dishwasher branch reads the scene preference rather than a
    hardwired FLUSH_X, so shops that don't run a flush fin next to a
    dishwasher can pick a different type (or Unfinished for none).

    EXPOSED resolves per side: BACK reads the scene's
    default_finished_back_type, L/R the default_finished_end_type --
    a shop often runs a different treatment on an exposed island
    back than on exposed ends.
    """
    if dishwasher_adjacent:
        return scene_props.dishwasher_finished_end_type
    if exposure_state == 'PARTIAL':
        return 'FINISHED'
    if exposure_state == 'EXPOSED':
        if side == 'back':
            return scene_props.default_finished_back_type
        return scene_props.default_finished_end_type
    return 'UNFINISHED'


def _resolve_scribe(state, dishwasher, wall_edge, finish):
    """Auto scribe rule, keyed on the RESOLVED finish type: the solver
    only reads the typed scribe on UNFINISHED sides, so every other
    type zeroes out (avoids stale numbers in the UI when the dropdown
    shows a non-UNFINISHED type). On an UNFINISHED side, a dishwasher
    counts as a neighbor (0.25" stack-up gap); otherwise wall-edge
    UNEXPOSED gets 0.5" and neighbor-driven UNEXPOSED gets 0.25".
    """
    if finish != 'UNFINISHED':
        return 0.0
    if dishwasher:
        return _NEIGHBOR_SCRIBE
    if state == 'UNEXPOSED':
        return _WALL_SCRIBE if wall_edge else _NEIGHBOR_SCRIBE
    return 0.0


def _apply_side(cab, side, state, dishwasher, wall_edge, scene_props):
    """Writes exposure / dishwasher flags unconditionally, then (only
    when auto is on) writes finish_end_condition and scribe. Auto gets
    re-armed last because the per-side update callbacks on the finish
    enum and on scribe both flip it off when they fire.
    """
    setattr(cab, f'{side}_exposure', state)
    if side != 'back':
        setattr(cab, f'{side}_dishwasher_adjacent', dishwasher)
    if not getattr(cab, f'{side}_finish_end_auto'):
        return
    finish = _resolve_finish_type(scene_props, state, dishwasher, side)
    if side != 'back' and end_shelf_ends.unit_on(cab.id_data, side):
        # Open shelves cover this end but leave it showing.
        finish = 'FINISHED'
    setattr(cab, f'{side}_finished_end_condition', finish)
    if side != 'back':
        setattr(cab, f'{side}_scribe',
                _resolve_scribe(state, dishwasher, wall_edge, finish))
        if finish == 'FLUSH_X':
            # Seed the amount from the scene default so the prefs field
            # actually drives what auto-pick produces (the per-cabinet
            # prop's own 4" default was the only source before). Manual
            # edits survive: a user edit flips auto off, and this whole
            # block is gated on auto above.
            setattr(cab, f'{side}_flush_x_amount',
                    scene_props.default_flush_x_amount)
    setattr(cab, f'{side}_finish_end_auto', True)


def recalc_cabinet_exposure(cab_obj):
    """Recompute exposure (+ dishwasher flag) for all three sides of one
    cabinet, then auto-pick finish type and scribe per side where
    allowed. PANEL roots are skipped - they're applied panels, not
    carcass cabinets, and their per-side props don't drive visible
    geometry.
    """
    if not _is_face_frame_carcass(cab_obj):
        return
    # Leg products pass the carcass test (cabinet_type BASE) so they
    # stay visible to the neighbor coverage scan - but their finish is
    # the leg_product.finish_type (auto_leg_finish_type), NOT the
    # cabinet finished-end conditions. Stamping conditions here put an
    # un-removable finished-end callout on legs in the 2D drawings
    # (the Leg Properties UI only exposes finish_type), e.g. a leg
    # beside a dishwasher carrying a '4\" FLUSH FIN' note nothing
    # could clear. Skip the stamp; legs keep their neighbor role.
    if cab_obj.get('IS_LEG_PRODUCT'):
        sync_leg_floor(cab_obj)
        # Its finish kick still follows a kick it mitres with at a
        # corner, which may have just moved or appeared.
        if leg_kick_corner_stale(cab_obj):
            types_face_frame.recalculate_face_frame_cabinet(cab_obj)
        return
    cab = cab_obj.face_frame_cabinet
    scene_props = bpy.context.scene.hb_face_frame

    for side in ('left', 'right'):
        state, dishwasher, wall_edge = _side_exposure(cab_obj, side)
        _apply_side(cab, side, state, dishwasher, wall_edge, scene_props)

    # Back has no scribe column on the props so wall_edge is irrelevant;
    # pass False to keep the signature uniform.
    back_state = _back_exposure(cab_obj)
    _apply_side(cab, 'back', back_state, False, False, scene_props)

    # An end combined with the run behind is settled here, after the
    # auto pick has had its say: the covered end goes back to
    # Unfinished and the carrier's panel is re-measured. Moving the two
    # runs apart drops the arrangement rather than leaving a panel
    # hanging off the end of one.
    from . import island_pair
    island_pair.sync(cab_obj)

    # Where the finish kick ends follows the neighbours too, and a
    # pinned side writes nothing above that would rebuild the cabinet.
    if finish_kick_reach_stale(cab_obj):
        types_face_frame.recalculate_face_frame_cabinet(cab_obj)


# ---------------------------------------------------------------------------
# Placement / sweep entry points
# ---------------------------------------------------------------------------

def _find_immediate_face_frame_neighbors(cab_obj):
    """Returns (left, right) face-frame carcass siblings abutting cab_obj.
    Used by the placement hook to refresh neighbors whose facing side
    just changed state. PANEL roots are skipped.
    """
    if cab_obj.parent is None:
        return (None, None)
    if _on_curved_wall(cab_obj):
        span = _arc_span(cab_obj)
        left = right = None
        for sib in (cab_obj.parent.children if span else ()):
            if sib is cab_obj or not _is_face_frame_carcass(sib):
                continue
            other = _arc_span(sib)
            if other is None:
                continue
            if abs(other[1] - span[0]) <= ARC_TOUCH:
                left = sib
            elif abs(other[0] - span[1]) <= ARC_TOUCH:
                right = sib
        return (left, right)
    cab_x = _face_xy(cab_obj)[0]
    cab_w = cab_obj.face_frame_cabinet.width
    left = None
    right = None
    for sib in _run_siblings(cab_obj):
        if not _is_face_frame_carcass(sib):
            continue
        xspan = _neighbor_xspan(sib)
        if xspan is None:
            continue
        if abs(xspan[1] - cab_x) <= EPS:
            left = sib
        elif abs(xspan[0] - (cab_x + cab_w)) <= EPS:
            right = sib
    return (left, right)


def _find_immediate_face_frame_neighbors_of_point(obj, target_x):
    """Returns face-frame cabinets on the same wall face as obj whose
    left or right edge touches target_x. Used by the appliance placement
    hook where the placed object isn't itself a cabinet.
    """
    hits = []
    if obj.parent is None:
        return hits
    for sib in _run_siblings(obj):
        if not _is_face_frame_carcass(sib):
            continue
        xspan = _neighbor_xspan(sib)
        if xspan is None:
            continue
        if abs(xspan[1] - target_x) <= EPS or abs(xspan[0] - target_x) <= EPS:
            hits.append(sib)
    return hits


# ID-prop on a leg whose Stile to Floor follows where it stands. New legs
# get it when they are placed; it goes the moment the user sets Stile to
# Floor, and a leg without it is never changed.
LEG_FLOOR_AUTO_KEY = 'hb_leg_floor_auto'
_leg_floor_syncing = False


def leg_stands_at_island(leg_obj):
    """True for a leg away from the walls: neither on one nor with an end
    against one."""
    node = leg_obj.parent
    while node is not None:
        if node.get('IS_WALL_BP'):
            return False
        node = node.parent
    return not (_end_face_on_wall(leg_obj, 'left')
                or _end_face_on_wall(leg_obj, 'right'))


def mark_leg_floor_auto(leg_obj):
    """Let a newly placed leg's Stile to Floor follow where it stands.
    Desk support legs have no toe kick and stay out."""
    from . import support_leg
    if leg_obj.get('IS_LEG_PRODUCT') and not support_leg.kind(leg_obj):
        leg_obj[LEG_FLOOR_AUTO_KEY] = True


def leg_floor_set(leg_obj):
    """Stile to Floor was written: by the user unless a sync is running."""
    if not _leg_floor_syncing and LEG_FLOOR_AUTO_KEY in leg_obj:
        del leg_obj[LEG_FLOOR_AUTO_KEY]


def sync_leg_floor(leg_obj):
    """Stile to Floor at an island, a recessed toe kick at a wall, on a leg
    that still follows where it stands."""
    global _leg_floor_syncing
    if not leg_obj.get(LEG_FLOOR_AUTO_KEY):
        return
    want = leg_stands_at_island(leg_obj)
    if leg_obj.leg_product.is_column == want:
        return
    _leg_floor_syncing = True
    try:
        leg_obj.leg_product.is_column = want
    finally:
        _leg_floor_syncing = False


def auto_leg_finish_type(leg_obj):
    """Pick a leg product's finish_type from its left/right exposure.

    Rules, in order:
    - A dishwasher beside the leg wins: finish the side OPPOSITE it
      (the dishwasher butts against the leg, so the show face points
      away). One dishwasher -> a single finished side; a dishwasher on
      each side -> FINISH_BOTH.
    - Otherwise a side counts as open (needs finish) when EXPOSED /
      PARTIAL; UNEXPOSED behind a cabinet / wall does not. Both open ->
      FINISH_BOTH, one open -> finish that side, neither -> INTERMEDIATE
      (a filler buried between cabinets).

    Uses the same sibling-abutment scan as cabinet side exposure, so it
    only sees neighbours on a shared parent wall; a free-standing
    (unparented) leg reports both sides exposed -> FINISH_BOTH.
    """
    le_state, le_dishwasher, _ = _side_exposure(leg_obj, 'left')
    re_state, re_dishwasher, _ = _side_exposure(leg_obj, 'right')

    # Dishwasher takes priority: the dishwasher butts against the leg
    # on that side, so the visible finished panel faces AWAY from it -
    # finish the OPPOSITE side. A dishwasher on each side -> FINISH_BOTH.
    if le_dishwasher or re_dishwasher:
        if le_dishwasher and re_dishwasher:
            return 'FINISH_BOTH'
        return 'FINISH_RIGHT' if le_dishwasher else 'FINISH_LEFT'

    # No dishwasher: open sides (EXPOSED / PARTIAL) get finished;
    # UNEXPOSED (cabinet / wall) doesn't.
    left_open = le_state != 'UNEXPOSED'
    right_open = re_state != 'UNEXPOSED'
    if left_open and right_open:
        return 'FINISH_BOTH'
    if left_open:
        return 'FINISH_LEFT'
    if right_open:
        return 'FINISH_RIGHT'
    return 'INTERMEDIATE'


def auto_floating_shelf_finish(shelf_obj):
    """(finish_left, finish_right) for a floating shelf from its end
    exposure. An end is finished (gets a closed panel) when EXPOSED /
    PARTIAL - open to view - and left open when a cabinet / wall covers
    it (UNEXPOSED). Uses the same vertical-overlap sibling scan as
    cabinet side exposure, so only neighbours at the shelf's height
    count; a free-standing shelf finishes both ends.
    """
    left_finished = _side_exposure(shelf_obj, 'left')[0] != 'UNEXPOSED'
    right_finished = _side_exposure(shelf_obj, 'right')[0] != 'UNEXPOSED'
    return (left_finished, right_finished)


def auto_end_shelves_side(shelves_obj):
    """The side end shelves open to from where they sit: away from the
    one cabinet beside them, or away from the one covered end. None when
    neither end settles it (between two cabinets, or standing alone)."""
    left, right = _find_immediate_face_frame_neighbors(shelves_obj)
    if (left is None) != (right is None):
        return 'RIGHT' if right is None else 'LEFT'
    open_left, open_right = auto_floating_shelf_finish(shelves_obj)
    if open_left != open_right:
        return 'LEFT' if open_left else 'RIGHT'
    return None


def auto_end_shelves_rail(shelves_obj):
    """The top rail height of the cabinet end shelves stand against, read
    from its nearest bay, or None with no cabinet beside them."""
    left, right = _find_immediate_face_frame_neighbors(shelves_obj)
    for cab, last in ((left, True), (right, False)):
        if cab is None:
            continue
        bays = sorted((c for c in cab.children
                       if c.get(types_face_frame.TAG_BAY_CAGE)),
                      key=lambda c: c.get('hb_bay_index', 0))
        if bays:
            height = bays[-1 if last else 0].face_frame_bay.top_rail_width
            if height > 0.0:
                return height
    return None


def _refit_cabinet_group_of(obj):
    """Refit the cabinet group cage obj belongs to, if any."""
    from ..common import cabinet_groups
    cabinet_groups.refit_group_of(obj)


def recalc_with_neighbors(cab_obj):
    """Placement convenience: recalc this cabinet, the immediate L/R
    face-frame neighbors whose facing side just changed coverage, and
    any free-standing run cab_obj was placed back-to-back against -
    those cabinets' backs just became unexposed.
    """
    # cab_obj may have just been placed or moved: every world-space read
    # below goes through hb_utils.world_matrix, so no depsgraph pass is
    # needed first.
    # A cabinet placed or moved inside a cabinet group stretches the
    # group cage to cover it again. World transforms don't change.
    _refit_cabinet_group_of(cab_obj)
    from . import overall_depth
    with scene_scan(), types_face_frame.suspend_recalc():
        overall_depth.settle(cab_obj)
        recalc_cabinet_exposure(cab_obj)
        left, right = _find_immediate_face_frame_neighbors(cab_obj)
        if left is not None:
            recalc_cabinet_exposure(left)
        if right is not None:
            recalc_cabinet_exposure(right)
        for back_neighbor in _find_back_abutting_cabinets(cab_obj):
            recalc_cabinet_exposure(back_neighbor)
        # 45-degree corner sink adjacency runs outside the sibling
        # scan: refresh the sink a just-placed run now closes, or -
        # when cab_obj IS the sink - the runs its front corners meet.
        if cab_obj.get('HB_CORNER_SINK_45'):
            for side in ('left', 'right'):
                for neighbor in _corner_sink_closing_neighbors(
                        cab_obj, side):
                    recalc_cabinet_exposure(neighbor)
        else:
            for side in ('left', 'right'):
                sink = _abutting_corner_sink(cab_obj, side)
                if sink is not None:
                    recalc_cabinet_exposure(sink)
        # Corner cabinets meet runs on the perpendicular wall, which the
        # sibling scan can't reach from either end.
        for side in ('left', 'right'):
            neighbor = _meeting_end_neighbor(
                cab_obj, side, corners_only=not _is_corner_cabinet(cab_obj))
            if neighbor is not None:
                recalc_cabinet_exposure(neighbor)
        # Finish kicks meeting at a square corner follow each other.
        for partner in finish_kick_corner_partners(cab_obj):
            recalc_cabinet_exposure(partner)


def recalc_after_appliance_placement(app_obj):
    """Placement hook for appliances. Refreshes any face-frame cabinet
    whose side now abuts the placed appliance.
    """
    _refit_cabinet_group_of(app_obj)
    parent = app_obj.parent
    if parent is None:
        return
    xspan = _neighbor_xspan(app_obj)
    if xspan is None:
        return
    touched = set()
    for x in xspan:
        for sib in _find_immediate_face_frame_neighbors_of_point(app_obj, x):
            touched.add(sib)
    if not touched:
        return
    with scene_scan(), types_face_frame.suspend_recalc():
        for sib in touched:
            recalc_cabinet_exposure(sib)


def recalc_all_cabinet_exposure(context):
    """Sweep every face-frame carcass cabinet in the scene. Re-arms auto
    on all sides before computing so a prior manual override doesn't
    survive a user-initiated Recalculate request. PANEL roots are
    skipped.
    """
    from .operators import ops_placement
    with scene_scan(), types_face_frame.suspend_recalc():
        cabs = list(_scene_carcasses())
        for obj in cabs:
            # Wall end stiles follow the same ends as the wall scribe.
            ops_placement.refresh_wall_stile_types(obj)
        for obj in cabs:
            cp = obj.face_frame_cabinet
            cp.left_finish_end_auto = True
            cp.right_finish_end_auto = True
            cp.back_finish_end_auto = True
        for obj in cabs:
            recalc_cabinet_exposure(obj)
