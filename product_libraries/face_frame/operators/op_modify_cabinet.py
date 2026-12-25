"""Modal operator: drag bay/opening boundaries on face frame cabinets.

Slice 1: bay edges only. Hover to highlight a mid-stile centerline,
LMB-drag to resize the two adjacent bays, LMB-release commits and
auto-locks the new widths via the bay-width property setter.

Visual overlay (POST_PIXEL):
- All editable boundary candidates drawn as faint vertical lines.
- The hovered or active boundary drawn brighter and thicker.
- Locked bays get a subtle tint over their FF rectangle plus a small
  padlock glyph at the top-right corner.
- During a drag, dimension text is drawn over the two affected bays
  showing the current width, plus the offset near the cursor.
- Snap markers appear when the cursor is near a fractional inch
  increment or aligns with another boundary's FF X across the scene.

Numeric input (typed digits / fraction / inches mark) overrides the
cursor-driven offset until cleared. Tab cycles snap modes (off / coarse
/ fine). Shift disables snap. Enter commits the modal session; Esc /
RMB cancels the active drag if there is one, otherwise the session.
"""
import bpy
import gpu
import blf
import math
import traceback
from bpy.app.handlers import persistent
from mathutils import Vector
from gpu_extras.batch import batch_for_shader
from bpy_extras import view3d_utils

from .. import solver_face_frame as solver
from .. import types_face_frame
from .. import end_shelf_ends
from .... import hb_types
from .... import hb_utils
from .... import hb_icons
from ....units import inch


# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------
HIT_TOLERANCE_PX = 12.0
SNAP_PX = 8.0
SNAP_FRACTIONS = (inch(1.0), inch(0.5), inch(0.25), inch(0.125))
MIN_BAY_WIDTH = inch(2.0)
MIN_OPENING_SIZE = inch(1.0)
# Two cabinets whose ends are this close are butted: one joint handle
# between them instead of two coinciding end handles.
BUTT_TOL = inch(0.0625)
# Cabinets whose backs sit this close (along the run's depth axis) are
# on the same run -- the ones a move snaps to and a stretch stops at.
RUN_PLANE_TOL = inch(4.0)
# A moved cabinet's end snaps to another cabinet's end inside this many
# pixels.
MOVE_SNAP_PX = 14.0
# Radius of the move handle at a cabinet's centre (unscaled px).
MOVE_HANDLE_R = 13.0
# How far the cursor must travel off the grab point before the typed-
# value target switches sides. Keeps the active opening stable under
# jitter; the user flips it by dragging decisively the other way.
ACTIVE_DIR_DEADZONE = inch(0.25)
LOCK_TINT = (0.95, 0.55, 0.10, 0.10)        # warm tint for locked bays
# Crisp warm outline around a locked rect -- the faint fill alone washes
# out over light cabinet faces; the border makes 'pinned' read at a glance.
LOCK_OUTLINE = (0.95, 0.60, 0.15, 0.55)
# Dark backing chip behind the padlock glyph so it reads over any surface
# (same contrast idea as the dim-label pills).
LOCK_CHIP = (0.13, 0.13, 0.14, 0.85)
HOVER_LINE = (1.00, 0.85, 0.20, 1.00)
ACTIVE_LINE = (1.00, 0.65, 0.10, 1.00)
GHOST_LINE = (0.85, 0.85, 0.85, 0.35)
DIM_TEXT = (1.00, 1.00, 1.00, 1.00)
SNAP_MARKER = (0.40, 0.85, 1.00, 1.00)
LOCK_GLYPH = (1.00, 0.85, 0.20, 1.00)
# The opening the typed value will set: cool fill + bright label, so
# it reads as 'this is what changes' against the plain DIM_TEXT sibling.
ACTIVE_TINT = (0.20, 0.70, 1.00, 0.18)
ACTIVE_DIM_TEXT = (0.40, 0.90, 1.00, 1.00)
# Cool border around the active rect -- pairs with ACTIVE_TINT the way
# LOCK_OUTLINE pairs with LOCK_TINT.
ACTIVE_OUTLINE = (0.35, 0.80, 1.00, 0.90)


# ---------------------------------------------------------------------------
# Snapshot helpers
# ---------------------------------------------------------------------------
def _member_is_cabinet(obj):
    return bool(obj.get(types_face_frame.TAG_CABINET_CAGE))


def _member_width(obj):
    """Member width — cabinet width prop for cages, Dim X for appliances."""
    if _member_is_cabinet(obj):
        return obj.face_frame_cabinet.width
    return hb_types.GeoNodeObject(obj).get_input('Dim X')


def _member_is_locked(obj):
    """Locked members hold their width during a group resize. Appliances
    are always locked (their physical width doesn't flex)."""
    if _member_is_cabinet(obj):
        return bool(obj.face_frame_cabinet.lock_width)
    return True


def _member_set_width(obj, w):
    """Write a new width. No-op for appliances (they're locked)."""
    if _member_is_cabinet(obj):
        obj.face_frame_cabinet.width = w


def _row_key(obj):
    """Bucket members into rows by rotation around Z. 0 and pi are the
    two cases that matter for islands (front row vs back row); anything
    else rounds to the nearest pi/4 step so an angled run also groups
    cleanly with itself.
    """
    rot_z = obj.rotation_euler.z
    quantum = math.pi / 4
    key = round(rot_z / quantum) * quantum
    # Normalize to [-pi, pi] so e.g. 2pi and 0 share a key.
    while key > math.pi:
        key -= 2 * math.pi
    while key <= -math.pi:
        key += 2 * math.pi
    return round(key, 4)


class GroupLayout:
    """Minimal layout adapter so the solver's FF-plane helpers (which
    expect a FaceFrameLayout) can be reused for a cabinet group.

    The group cage stands in for a cabinet: its local +X is the run
    direction, its local +Z is up, its outer face is at local y =
    -dim_y (matching the Mirror-Y cage convention). The basis-building
    helpers in solver_face_frame only read dim_x, dim_y, is_angled,
    and the blind offsets — keeping this class to that subset is
    enough to make ff_local_to_world / mouse_to_ff_local /
    face_frame_world_basis behave correctly for groups.

    dim_x is computed live from the sum of member cabinet widths
    rather than re-read from the cage's Dim X input, so the FF basis
    tracks edits made during a drag even if the cage modifier hasn't
    been refreshed yet.
    """

    def __init__(self, group_obj):
        geo = hb_types.GeoNodeObject(group_obj)
        # dim_x = widest row's total width, summing cabinets AND
        # appliances. Earlier version summed cabinets only, which made
        # the GROUP_OUTER_RIGHT drag line land short by the appliance's
        # width. Bucketing by rotation handles front-back island runs:
        # each row sums independently, and the widest wins.
        members = [c for c in group_obj.children
                   if c.get(types_face_frame.TAG_CABINET_CAGE)
                   or c.get('IS_APPLIANCE')]
        row_totals = {}
        for m in members:
            key = _row_key(m)
            row_totals[key] = row_totals.get(key, 0.0) + _member_width(m)
        if row_totals:
            self.dim_x = max(row_totals.values())
        else:
            self.dim_x = geo.get_input('Dim X')
        self.dim_y = geo.get_input('Dim Y')
        self.dim_z = geo.get_input('Dim Z')
        self.is_angled = False
        self.angled_multi = False
        self.blind_offset_left = 0.0
        self.blind_offset_right = 0.0
        self.ff_inset_left = 0.0
        self.ff_inset_right = 0.0
        # Cabinets only (no appliances) for CABINET_BOUNDARY records -
        # those record adjacent face-frame cabinet pairs the user can
        # drag between. Appliances are locked and don't participate.
        self.cabinets = sorted(
            [c for c in group_obj.children
             if c.get(types_face_frame.TAG_CABINET_CAGE)],
            key=lambda c: c.location.x,
        )


def group_boundary_records(group_obj, layout):
    """Boundary records for a Grab Cabinet Group session.

    Phase A: only CABINET_BOUNDARY records (between adjacent member
    cabinets). Group outer-edge drags (which would distribute a
    delta across unlocked members based on face_frame_cabinet.lock_
    width) land in a follow-up edit.

    cabinet_obj on each record is the group itself — the FF basis used
    for screen projection is the group's frame, not any one member's.
    """
    # Bucket every member by row using rotation around Z. CABINET_
    # BOUNDARY records only make sense within a single row (a "boundary"
    # between a front-row and back-row cabinet isn't a thing — they're
    # not spatially adjacent along either row's run). Walking each row
    # left-to-right in group-local X, the running_x accumulates over
    # ALL members (cabinets AND appliances) so the boundary ff_x lands
    # at the actual cabinet-cabinet abutment. Boundaries are only
    # emitted between consecutive face-frame cabinets within a row;
    # appliance-adjacent edges are skipped because appliances can't
    # absorb a width shift.
    rows_by_key = {}
    for m in group_obj.children:
        if not (m.get(types_face_frame.TAG_CABINET_CAGE)
                or m.get('IS_APPLIANCE')):
            continue
        w = _member_width(m)
        rot = m.rotation_euler.z
        is_back = abs(abs(rot) - math.pi) < 0.1
        leading_offset = w if is_back else 0.0
        left_gx = m.location.x - leading_offset
        rows_by_key.setdefault(_row_key(m), []).append({
            'obj': m,
            'width': w,
            'left_gx': left_gx,
        })

    edge_index = 0
    for row_entries in rows_by_key.values():
        row_entries.sort(key=lambda e: e['left_gx'])
        # running_x advances by every member's width so cabinet
        # boundaries land at the right group-local X even when an
        # appliance sits between two cabinets.
        running_x = row_entries[0]['left_gx']
        for i in range(len(row_entries) - 1):
            running_x += row_entries[i]['width']
            left = row_entries[i]['obj']
            right = row_entries[i + 1]['obj']
            if not (_member_is_cabinet(left) and _member_is_cabinet(right)):
                continue
            ff_z_high = min(left.face_frame_cabinet.height,
                            right.face_frame_cabinet.height)
            yield {
                'kind': 'CABINET_BOUNDARY',
                'axis': 'X',
                'primary_sign': 1.0,
                'cabinet_obj': group_obj,
                'edge_index': edge_index,
                'left_cab_name': left.name,
                'right_cab_name': right.name,
                'ff_x': running_x,
                'ff_z_low': 0.0,
                'ff_z_high': ff_z_high,
                'locked_left': bool(left.face_frame_cabinet.lock_width),
                'locked_right': bool(right.face_frame_cabinet.lock_width),
            }
            edge_index += 1

    # Outer right edge of the group. Dragging grows / shrinks the
    # group; unlocked member cabinets absorb the delta proportionally
    # by their current width, locked ones hold.
    yield {
        'kind': 'GROUP_OUTER_RIGHT',
        'axis': 'X',
        'primary_sign': 1.0,
        'cabinet_obj': group_obj,
        'ff_x': layout.dim_x,
        'ff_z_low': 0.0,
        'ff_z_high': layout.dim_z,
    }
    # Outer left edge. Same distribution math, plus a group translation
    # so the right edge stays put while the left moves.
    yield {
        'kind': 'GROUP_OUTER_LEFT',
        'axis': 'X',
        'primary_sign': -1.0,
        'translate': True,
        'translate_axis': 'X',
        'cabinet_obj': group_obj,
        'ff_x': 0.0,
        'ff_z_low': 0.0,
        'ff_z_high': layout.dim_z,
    }


def _refit_cabinet_group_of(obj):
    from ...common import cabinet_groups
    return cabinet_groups.refit_group_of(obj)


def _collect_group_boundaries(group_obj):
    """Build the (boundary, layout) list for a single cabinet group.

    Mirrors _collect_boundaries' shape but scoped to one group, using
    GroupLayout instead of FaceFrameLayout.
    """
    if group_obj is None or not group_obj.get('IS_CAGE_GROUP'):
        return []
    layout = GroupLayout(group_obj)
    return [(b, layout) for b in group_boundary_records(group_obj, layout)]


def _iter_face_frame_cabinets(scene):
    for obj in scene.objects:
        if obj.get(types_face_frame.TAG_CABINET_CAGE):
            yield obj


def _snapshot_session(scene):
    """Capture per-bay widths, cabinet widths, and the matching lock
    flags for every face-frame cabinet in the scene. Used to roll back
    on Esc - covers any grab variant's edits without per-variant
    bookkeeping.
    """
    snap = {'bays': {}, 'cabinets': {}}
    for cab in _iter_face_frame_cabinets(scene):
        bays = sorted(
            [c for c in cab.children if c.get(types_face_frame.TAG_BAY_CAGE)],
            key=lambda c: c.get('hb_bay_index', 0),
        )
        snap['bays'][cab.name] = [
            {
                'bay_name': b.name,
                'width': b.face_frame_bay.width,
                'unlock_width': b.face_frame_bay.unlock_width,
            }
            for b in bays
        ]
        snap['cabinets'][cab.name] = {
            'width': cab.face_frame_cabinet.width,
            'lock_width': cab.face_frame_cabinet.lock_width,
            'location': cab.location.copy(),
        }
    return snap


def _restore_session(snap):
    """Restore per-bay widths, cabinet widths, and the matching lock
    flags from a snapshot. Cabinets restored before bays so the
    cabinet-level recalc fires once with the correct outer width,
    rather than running per-bay and triggering a redistribution
    against a still-stale cabinet width.
    """
    for cab_name, state in snap.get('cabinets', {}).items():
        cab = bpy.data.objects.get(cab_name)
        if cab is None:
            continue
        cp = cab.face_frame_cabinet
        # Restore lock_width first so the width setter doesn't see
        # an inconsistent intermediate state.
        cp.lock_width = state['lock_width']
        cp.width = state['width']
        if 'location' in state:
            cab.location = state['location']
    for cab_name, bay_states in snap.get('bays', {}).items():
        cab = bpy.data.objects.get(cab_name)
        if cab is None:
            continue
        # The whole row at once, as system writes: one at a time each
        # width would lock its bay, share out the rest or free a neighbor.
        guard = id(cab)
        with types_face_frame.suspend_recalc():
            types_face_frame._DISTRIBUTING_WIDTHS.add(guard)
            try:
                for state in bay_states:
                    bay = bpy.data.objects.get(state['bay_name'])
                    if bay is None:
                        continue
                    bp = bay.face_frame_bay
                    bp.width = state['width']
                    bp.unlock_width = state['unlock_width']
            finally:
                types_face_frame._DISTRIBUTING_WIDTHS.discard(guard)
            types_face_frame.recalculate_face_frame_cabinet(cab)


# ---------------------------------------------------------------------------
# Boundary collection
# ---------------------------------------------------------------------------
def _collect_boundaries(scene, collector):
    """Walk every face-frame cabinet and gather boundary records using
    the supplied collector function (one per grab-operator variant).
    Returns list of (boundary, layout) tuples."""
    out = []
    for cab in _iter_face_frame_cabinets(scene):
        layout = solver.FaceFrameLayout(cab)
        for b in collector(cab, layout):
            out.append((b, layout))
    return out


# ---- Cabinets mode: runs of cabinets ----------------------------------------------
# A cabinet is moved by its centre and stretched by its ends. Cabinets
# that sit side by side on one wall are a run: a moved cabinet snaps its
# ends to theirs, a stretched end stops where the next one starts, and
# where two are butted the end handles become one joint that shifts
# width from one to the other.

class ApplianceLayout:
    """What the grab's projection helpers read off a cabinet layout, for
    a freestanding appliance (dishwasher, range, refrigerator...): its
    box from the cage's Dim inputs, front at -Y like a cabinet's."""
    is_angled = False
    angled_multi = False
    ff_inset_left = 0.0
    ff_inset_right = 0.0

    def __init__(self, obj):
        geo = hb_types.GeoNodeObject(obj)
        self.dim_x = geo.get_input('Dim X')
        self.dim_y = geo.get_input('Dim Y')
        self.dim_z = geo.get_input('Dim Z')


def _iter_grab_appliances(scene):
    """Appliances that stand in a run: not the countertop ones (a
    cooktop sits in the top) and not the microwave / hood blocks a
    cabinet builds under itself."""
    for obj in scene.objects:
        if not obj.get('IS_APPLIANCE') or not obj.get('APPLIANCE_TYPE'):
            continue
        if obj.get('IS_COUNTERTOP_APPLIANCE'):
            continue
        if not obj.visible_get():
            continue
        yield obj


def _run_entry(cab, layout):
    mw = cab.matrix_world
    rot = mw.to_3x3()
    return {
        'obj': cab,
        'layout': layout,
        'origin': mw.translation.copy(),
        'x': (rot @ Vector((1.0, 0.0, 0.0))).normalized(),
        'y': (rot @ Vector((0.0, 1.0, 0.0))).normalized(),
        'dim_x': layout.dim_x,
        'z_low': mw.translation.z,
        'z_high': mw.translation.z + layout.dim_z,
        # Angled and corner fronts do not run along their own X.
        'straight': not layout.is_angled,
        # An appliance moves and is stopped against, but its width is
        # its own: it has no ends to stretch and joins no joint.
        'appliance': isinstance(layout, ApplianceLayout),
    }


def _run_members(scene):
    """[(obj, layout)] of everything a run is made of: face frame
    cabinets and freestanding appliances."""
    out = [(c, solver.FaceFrameLayout(c))
           for c in _iter_face_frame_cabinets(scene)]
    for obj in _iter_grab_appliances(scene):
        try:
            out.append((obj, ApplianceLayout(obj)))
        except Exception:
            continue            # a cage without its Dim inputs
    return out


def _same_run(a, b):
    """b faces the same way as a and stands against the same wall."""
    if a['x'].dot(b['x']) < 0.999:
        return False
    return abs((b['origin'] - a['origin']).dot(a['y'])) < RUN_PLANE_TOL


def _z_overlap(a, b):
    return min(a['z_high'], b['z_high']) - max(a['z_low'], b['z_low']) > inch(1.0)


def _span_in(a, b):
    """b's (left, right) along a's X, measured from a's origin."""
    p = (b['origin'] - a['origin']).dot(a['x'])
    return p, p + b['dim_x']


def run_neighbors(entries, a, overlap_z=True):
    """[(entry, left, right)] of the cabinets on a's run."""
    out = []
    for b in entries:
        if b is a or not b['straight'] or not _same_run(a, b):
            continue
        if overlap_z and not _z_overlap(a, b):
            continue
        left, right = _span_in(a, b)
        out.append((b, left, right))
    return out


def _collect_cabinet_mode(scene):
    """Boundary records for Cabinets mode: each cabinet's outer edges and
    a move handle at its centre, with the two end handles of a butted
    pair folded into one joint, and a free end's stretch stopped at the
    next cabinet on the run."""
    cabs = _run_members(scene)
    entries = [_run_entry(c, l) for c, l in cabs]
    by_name = {e['obj'].name: e for e in entries}
    joints = []
    folded = set()
    for a in entries:
        if not a['straight'] or a['appliance']:
            continue
        for b, left, _right in run_neighbors(entries, a):
            if b['appliance']:
                continue        # a cabinet against an appliance: its end stops there
            if abs(left - a['dim_x']) <= BUTT_TOL:
                joints.append((a, b))
                folded.add((a['obj'].name, 'OUTER_RIGHT'))
                folded.add((b['obj'].name, 'OUTER_LEFT'))
    out = []
    for cab, layout in cabs:
        a = by_name[cab.name]
        edges = (() if a['appliance']
                 else solver.editable_boundaries_cabinet(cab, layout))
        for rec in edges:
            if (cab.name, rec['kind']) in folded:
                continue
            if a['straight'] and rec['kind'] in ('OUTER_RIGHT', 'OUTER_LEFT'):
                stop = _free_end_stop(entries, a, rec['kind'])
                if stop is not None:
                    rec['max_value'] = cab.face_frame_cabinet.width + stop
            out.append((rec, layout))
        if a['straight']:
            ff_x = 0.5 * a['dim_x'] - layout.ff_inset_left
            out.append(({
                'kind': 'CABINET_MOVE',
                'axis': 'X',
                'primary_sign': 1.0,
                'cabinet_obj': cab,
                'ff_x': ff_x,
                'ff_z_low': 0.5 * layout.dim_z,
                'ff_z_high': 0.5 * layout.dim_z,
            }, layout))
    for a, b in joints:
        layout = a['layout']
        out.append(({
            'kind': 'CABINET_JOINT',
            'axis': 'X',
            'primary_sign': 1.0,
            'cabinet_obj': a['obj'],
            'left_cab_name': a['obj'].name,
            'right_cab_name': b['obj'].name,
            'ff_x': a['dim_x'] - layout.ff_inset_left,
            'ff_z_low': max(0.0, b['z_low'] - a['z_low']),
            'ff_z_high': min(layout.dim_z, b['z_high'] - a['z_low']),
        }, layout))
    return out


def _free_end_stop(entries, a, kind):
    """How far a's end can stretch before it meets the next cabinet on
    its run, or None when nothing is in the way."""
    gaps = []
    for _b, left, right in run_neighbors(entries, a):
        if kind == 'OUTER_RIGHT' and left >= a['dim_x'] - BUTT_TOL:
            gaps.append(left - a['dim_x'])
        elif kind == 'OUTER_LEFT' and right <= BUTT_TOL:
            gaps.append(-right)
    return max(0.0, min(gaps)) if gaps else None


WALL_OPENING_TAGS = ('IS_ENTRY_DOOR_BP', 'IS_WINDOW_BP')
# A door or window has to reach this far into a cabinet's height to
# count against it -- a window that only meets a base's countertop
# line does not.
OPENING_Z_TOL = inch(0.25)


def _wall_of(obj):
    parent = obj.parent
    return parent if parent is not None and parent.get('IS_WALL_BP') else None


def wall_targets(a):
    """Run positions (along a's X, from a's origin) a's ends snap to on
    the wall it stands on: the wall's two ends, and the sides of every
    door and window whose height meets the cabinet's. [] for a cabinet
    not on a wall, or not running along it."""
    wall = _wall_of(a['obj'])
    if wall is None:
        return []
    try:
        length = hb_types.GeoNodeWall(wall).get_input('Length')
    except Exception:
        return []
    mw = wall.matrix_world
    wall_x = (mw.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
    if abs(wall_x.dot(a['x'])) < 0.999:
        return []

    def run(x, z=0.0):
        return (mw @ Vector((x, 0.0, z)) - a['origin']).dot(a['x'])

    out = [run(0.0), run(length)]
    for child in wall.children:
        if not any(child.get(t) for t in WALL_OPENING_TAGS):
            continue
        try:
            geo = hb_types.GeoNodeObject(child)
            width = geo.get_input('Dim X')
            height = geo.get_input('Dim Z')
        except Exception:
            continue
        z0 = (mw @ Vector((0.0, 0.0, child.location.z))).z
        z1 = z0 + height
        if not (a['z_low'] + OPENING_Z_TOL < z1
                and z0 < a['z_high'] - OPENING_Z_TOL):
            continue
        x0 = child.location.x
        out.extend((run(x0), run(x0 + width)))
    return out


def _move_targets(scene, cab):
    """Where cab's ends can snap while it moves: the ends of every other
    cabinet on its run, base or wall, and the ends of its wall and the
    sides of the doors and windows in its way, along cab's X from its
    origin."""
    entries = [_run_entry(c, l) for c, l in _run_members(scene)]
    a = next((e for e in entries if e['obj'] is cab), None)
    if a is None:
        return [], 0.0
    targets = []
    # End shelves finishing its ends move with it.
    own = [unit for _side, unit in end_shelf_ends.units(cab)]
    for b, left, right in run_neighbors(entries, a, overlap_z=False):
        if b['obj'] not in own:
            targets.extend((left, right))
    targets.extend(wall_targets(a))
    return targets, a['dim_x']


def edge_targets(cab, layout, kind, basis):
    """FF-local values (in the frozen drag basis) a free end's handle
    snaps to so the cabinet's own side -- not its face frame, which a
    scribe sets in -- lands on a wall end or a door or window side."""
    a = _run_entry(cab, layout)
    if not a['straight']:
        return []
    origin_w, x_axis_w, _z, _n = basis
    out = []
    for t in wall_targets(a):
        ff = (a['origin'] + a['x'] * t - origin_w).dot(x_axis_w)
        if kind == 'OUTER_RIGHT':
            out.append(ff - layout.ff_inset_right)
        else:
            out.append(ff + layout.ff_inset_left)
    return out


# ---------------------------------------------------------------------------
# Screen-space projection helpers
# ---------------------------------------------------------------------------
def _ff_to_screen(region, rv3d, cabinet_obj, layout, ff_x, ff_z):
    """Project an FF-local point to 2D screen coords. Returns Vector or
    None if the point is behind the camera or off-region."""
    world = solver.ff_local_to_world(cabinet_obj, layout, ff_x, ff_z)
    co2d = view3d_utils.location_3d_to_region_2d(region, rv3d, world)
    return co2d


def _boundary_endpoints_ff(b):
    """Return the two FF-local endpoints of a boundary's drawn line as
    pairs (ff_x, ff_z). Vertical lines (axis 'X') span ff_z; horizontal
    lines (axis 'Z') span ff_x."""
    if b['axis'] == 'X':
        return (b['ff_x'], b['ff_z_low']), (b['ff_x'], b['ff_z_high'])
    return (b['ff_x_low'], b['ff_z']), (b['ff_x_high'], b['ff_z'])


def _boundary_screen_distance(region, rv3d, b, layout, mouse_xy):
    """Distance in pixels from mouse_xy to the boundary's drawn line
    segment, axis-aware. Returns +inf if not projectable."""
    p1_ff, p2_ff = _boundary_endpoints_ff(b)
    a = _ff_to_screen(region, rv3d, b['cabinet_obj'], layout,
                      p1_ff[0], p1_ff[1])
    z = _ff_to_screen(region, rv3d, b['cabinet_obj'], layout,
                      p2_ff[0], p2_ff[1])
    if a is None or z is None:
        return float('inf')
    p = Vector((mouse_xy[0], mouse_xy[1]))
    seg = z - a
    seg_len2 = seg.length_squared
    if seg_len2 < 1e-6:
        return (p - a).length
    t = max(0.0, min(1.0, (p - a).dot(seg) / seg_len2))
    proj = a + seg * t
    return (p - proj).length


# ---------------------------------------------------------------------------
# Snap math
# ---------------------------------------------------------------------------
def _proposed_point_for_snap(b, proposed):
    """FF-local point at which to evaluate snapping. For axis 'X' the
    proposed value is the new ff_x and we evaluate at ff_z_low; for
    axis 'Z' the proposed value is the new ff_z and we evaluate at
    ff_x_low. Returns (ff_x, ff_z)."""
    if b['axis'] == 'X':
        return (proposed, b['ff_z_low'])
    return (b['ff_x_low'], proposed)


def _other_anchor_point_ff(other_b):
    """A reference (ff_x, ff_z) on `other_b` to align against. For
    axis 'X' boundaries we use (ff_x, ff_z_low); for axis 'Z' we use
    (ff_x_low, ff_z)."""
    if other_b['axis'] == 'X':
        return (other_b['ff_x'], other_b['ff_z_low'])
    return (other_b['ff_x_low'], other_b['ff_z'])


def _snap_offset(proposed, region, rv3d, b, layout,
                 all_boundaries, snap_mode):
    """Axis-aware snap. `proposed` is on b's drag axis (ff_x or ff_z).
    Returns (snapped, snap_kind | None).

    Alignment snap uses the screen-axis matching the drag axis: vertical
    boundaries align by screen X, horizontal boundaries by screen Y.
    """
    if snap_mode == 'OFF':
        return proposed, None
    cabinet_obj = b['cabinet_obj']
    self_pt = _proposed_point_for_snap(b, proposed)
    proj_self = _ff_to_screen(region, rv3d, cabinet_obj, layout,
                              self_pt[0], self_pt[1])
    drag_screen_axis = 'x' if b['axis'] == 'X' else 'y'
    # 1. Alignment to other boundaries on the SAME drag axis. Same-axis
    # only because cross-axis alignment isn't meaningful (aligning a
    # vertical line's screen.y to a horizontal line's anchor projects
    # to whatever the horizontal line's left endpoint happens to be —
    # not a target the user could reason about). It also caused visible
    # flicker on vertical drags: every BAY_EDGE / MID_STILE in the
    # scene has its alignment anchor at its ff_z_low, all clustered at
    # bay-bottom level, so dragging through that band rapidly switches
    # between dozens of near-identical targets.
    if proj_self is not None:
        best = None
        best_dist = SNAP_PX
        for other_b, other_layout in all_boundaries:
            if other_b is b:
                continue
            if other_b['axis'] != b['axis']:
                continue
            opt = _other_anchor_point_ff(other_b)
            other_screen = _ff_to_screen(
                region, rv3d, other_b['cabinet_obj'], other_layout,
                opt[0], opt[1])
            if other_screen is None:
                continue
            d = abs(getattr(other_screen, drag_screen_axis)
                    - getattr(proj_self, drag_screen_axis))
            if d < best_dist:
                best_dist = d
                best = (other_b, other_layout, opt)
        if best is not None:
            other_b, other_layout, opt = best
            other_world = solver.ff_local_to_world(
                other_b['cabinet_obj'], other_layout, opt[0], opt[1])
            origin_w, x_axis_w, z_axis_w, _n = solver.face_frame_world_basis(
                cabinet_obj, layout)
            if b['axis'] == 'X':
                snapped = (other_world - origin_w).dot(x_axis_w)
            else:
                snapped = (other_world - origin_w).dot(z_axis_w)
            return snapped, ('ALIGN', other_b)
    # 2. Fractional inch snap
    fractions = SNAP_FRACTIONS if snap_mode == 'FINE' else SNAP_FRACTIONS[:2]
    best_frac = None
    best_frac_dist = float('inf')
    for f in fractions:
        snapped = round(proposed / f) * f
        d = abs(proposed - snapped)
        if d < best_frac_dist:
            best_frac_dist = d
            best_frac = snapped
    if best_frac is not None and proj_self is not None:
        snap_pt = _proposed_point_for_snap(b, best_frac)
        proj_snap = _ff_to_screen(region, rv3d, cabinet_obj, layout,
                                  snap_pt[0], snap_pt[1])
        if proj_snap is not None and (proj_snap - proj_self).length < SNAP_PX:
            return best_frac, ('FRACTION', best_frac)
    return proposed, None


# ---------------------------------------------------------------------------
# GPU draw
# ---------------------------------------------------------------------------
def _draw_line_2d(shader, p1, p2, color, width=1.0):
    if p1 is None or p2 is None:
        return
    gpu.state.line_width_set(width)
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, 'LINES',
                             {"pos": [(p1.x, p1.y), (p2.x, p2.y)]})
    batch.draw(shader)


def _draw_quad_2d(shader, corners, color):
    """corners: 4 Vector2 in CCW order. Filled quad."""
    if any(c is None for c in corners):
        return
    shader.uniform_float("color", color)
    verts = [(c.x, c.y) for c in corners]
    indices = [(0, 1, 2), (0, 2, 3)]
    batch = batch_for_shader(
        shader, 'TRIS', {"pos": verts}, indices=indices)
    batch.draw(shader)


def _draw_quad_outline(shader, corners, color, width=1.5):
    """corners: 4 Vector2 in CCW order. Border only."""
    if any(c is None for c in corners):
        return
    gpu.state.line_width_set(width)
    shader.uniform_float("color", color)
    verts = [(c.x, c.y) for c in corners]
    batch = batch_for_shader(shader, 'LINE_LOOP', {"pos": verts})
    batch.draw(shader)


def _draw_disc_2d(shader, cx, cy, r, color, segs=16):
    """Filled circle -- backing chip for glyphs."""
    pts = [(cx, cy)]
    for i in range(segs + 1):
        a = 2.0 * math.pi * i / segs
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, 'TRI_FAN', {"pos": pts})
    batch.draw(shader)


def _draw_padlock(shader, x, y, color, size=10.0):
    """GPU padlock anchored at the top-right corner of its body rect
    (callers position off that anchor, so it is kept stable). Pass a
    pre-scaled ``size`` (10 * ui_scale). Draws a dark backing chip for
    contrast, the body, a keyhole, and a thick shackle arc."""
    bw = size
    bh = size * 0.7
    bx = x - bw
    by = y - bh
    body_cx = bx + bw * 0.5
    body_cy = by + bh * 0.5
    # The add-on's lock icon on a dark chip, centred where the drawn
    # glyph's body was so the click targets stay where they were.
    icon_px = size * 1.6
    _draw_disc_2d(shader, body_cx, body_cy, size * 1.15, LOCK_CHIP)
    if hb_icons.draw_icon('lock', (body_cx - icon_px / 2.0,
                                   body_cy - icon_px / 2.0,
                                   icon_px, icon_px), color,
                          size=16):
        return
    # Fallback: the drawn padlock, when the icon files are missing.
    body = [
        Vector((bx, by)),
        Vector((bx + bw, by)),
        Vector((bx + bw, by + bh)),
        Vector((bx, by + bh)),
    ]
    _draw_quad_2d(shader, body, color)
    # Keyhole: small dark dot just below body centre.
    _draw_disc_2d(shader, body_cx, body_cy + bh * 0.08, bw * 0.14,
                  LOCK_CHIP, segs=10)
    # Shackle: half-circle above the body, thick enough to read at a
    # glance and sized to the body.
    shader.uniform_float("color", color)
    cx = body_cx
    cy = by + bh
    r = bw * 0.34
    segs = 12
    pts = []
    for i in range(segs + 1):
        a = math.pi * (i / segs)  # 0..pi (left-to-right over the top)
        pts.append((cx + r * math.cos(math.pi - a), cy + r * math.sin(a)))
    gpu.state.line_width_set(max(2.0, size * 0.2))
    batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": pts})
    batch.draw(shader)


def _bay_rect_screen(region, rv3d, cabinet_obj, layout, bay_idx):
    """Four-corner FF rect of a bay in screen space (CCW from bottom-
    left). Returns list of Vector2 or None if any corner fails to
    project."""
    x0 = solver.bay_x_position(layout, bay_idx)
    x1 = x0 + layout.bays[bay_idx]['width']
    z0 = solver.bay_bottom_z(layout, bay_idx)
    z1 = solver.bay_top_z(layout, bay_idx)
    corners = []
    for ff_x, ff_z in ((x0, z0), (x1, z0), (x1, z1), (x0, z1)):
        c = _ff_to_screen(region, rv3d, cabinet_obj, layout, ff_x, ff_z)
        if c is None:
            return None
        corners.append(c)
    return corners


# Label pill styling -- dark background + faint border behind each dim
# value so it reads over busy geometry (same treatment as the bay /
# opening size labels and hb_placement's placement dims).
_LABEL_BG = (0.13, 0.13, 0.14, 0.85)
_LABEL_BORDER = (1.0, 1.0, 1.0, 0.25)
_LABEL_PAD_X = 6.0
_LABEL_PAD_Y = 4.0


def _draw_text(x, y, text, color, size=12):
    """Centered dim label on a dark pill, scaled by the UI scale."""
    try:
        s = bpy.context.preferences.system.ui_scale
    except AttributeError:
        s = 1.0
    font_id = 0
    blf.size(font_id, size * s)
    w, h = blf.dimensions(font_id, text)
    half_w = w / 2 + _LABEL_PAD_X * s
    half_h = h / 2 + _LABEL_PAD_Y * s
    verts = ((x - half_w, y - half_h), (x + half_w, y - half_h),
             (x + half_w, y + half_h), (x - half_w, y + half_h))
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float("color", _LABEL_BG)
    batch_for_shader(shader, 'TRI_FAN', {"pos": verts}).draw(shader)
    shader.uniform_float("color", _LABEL_BORDER)
    batch_for_shader(shader, 'LINE_LOOP', {"pos": verts}).draw(shader)
    blf.color(font_id, *color)
    blf.position(font_id, x - w / 2, y - h / 2, 0)
    blf.draw(font_id, text)


def _format_inches(meters):
    """Display helper: convert meters back to a fractional-inch string
    for dimension labels."""
    inches = meters / 0.0254
    whole = int(inches)
    frac = inches - whole
    sixteenths = round(frac * 16)
    if sixteenths == 16:
        whole += 1
        sixteenths = 0
    if sixteenths == 0:
        return f"{whole}\""
    # reduce
    g = math.gcd(sixteenths, 16)
    return f"{whole} {sixteenths // g}/{16 // g}\""


def _opening_rect_screen(region, rv3d, cabinet_obj, layout, leaf_rect, bay_index):
    """Four-corner FF rect of an opening leaf in screen space (CCW from
    bottom-left). leaf_rect is one entry from bay_openings()['leaves'].
    Coords come back in BAY-local; convert to FF-local via the bay's
    cage origin."""
    cage_left_x, _ = solver._cage_x_bounds(layout, bay_index)
    cage_bottom_z = (solver.bay_bottom_z(layout, bay_index)
                     + layout.bays[bay_index]['bottom_rail_width'])
    x0 = cage_left_x + leaf_rect['cage_x']
    x1 = x0 + leaf_rect['cage_dim_x']
    z0 = cage_bottom_z + leaf_rect['cage_z']
    z1 = z0 + leaf_rect['cage_dim_z']
    corners = []
    for ff_x, ff_z in ((x0, z0), (x1, z0), (x1, z1), (x0, z1)):
        c = _ff_to_screen(region, rv3d, cabinet_obj, layout, ff_x, ff_z)
        if c is None:
            return None
        corners.append(c)
    return corners


def _draw_callback(op, context):
    # The boundaries belong to the room they were collected in.
    if bpy.context.scene.name != op._scene_name:
        return
    # A draw that raises would repeat every redraw; drop the frame and
    # leave the GPU state clean instead.
    try:
        _draw_callback_impl(op, context)
    except Exception:
        traceback.print_exc()
    finally:
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set('NONE')


def _draw_callback_impl(op, context):
    region = context.region
    rv3d = context.region_data
    if region is None or rv3d is None:
        return
    try:
        s = bpy.context.preferences.system.ui_scale
    except AttributeError:
        s = 1.0
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    # Reset clickable-lock targets for this draw pass. Modal LMB-press
    # scans this list before falling through to boundary picking.
    op._lock_targets = []
    # 1. Locked-bay tints + padlock glyphs
    for cab in _iter_face_frame_cabinets(context.scene):
        layout = solver.FaceFrameLayout(cab)
        bay_objs = sorted(
            [c for c in cab.children if c.get(types_face_frame.TAG_BAY_CAGE)],
            key=lambda c: c.get('hb_bay_index', 0),
        )
        for i, bay in enumerate(bay_objs):
            if bay.face_frame_bay.unlock_width:
                corners = _bay_rect_screen(region, rv3d, cab, layout, i)
                if corners is not None:
                    _draw_quad_2d(shader, corners, LOCK_TINT)
                    # Crisp border on top of the faint fill so the
                    # pinned region reads over light cabinet faces.
                    _draw_quad_outline(shader, corners, LOCK_OUTLINE, 1.5)
                    # Bay locks sit centered on the bay's top edge so
                    # they're spatially distinct from opening locks
                    # (which hug the right edge). Average both top
                    # corners to stay correct under perspective skew.
                    top_left = corners[3]
                    top_right = corners[2]
                    top_center_x = 0.5 * (top_left.x + top_right.x)
                    top_center_y = 0.5 * (top_left.y + top_right.y)
                    # _draw_padlock's (x, y) is the body's top-right.
                    # Shift right by bw/2 so body centers on the top
                    # edge; inset below so shackle clears rail. All
                    # UI-scale relative like the glyph itself.
                    icon_anchor_x = top_center_x + 5.0 * s
                    icon_anchor_y = top_center_y - 4.0 * s
                    _draw_padlock(shader, icon_anchor_x, icon_anchor_y,
                                  LOCK_GLYPH, size=10.0 * s)
                    op._lock_targets.append({
                        'kind': 'BAY',
                        'target_name': bay.name,
                        'cx': icon_anchor_x - 5.0 * s,
                        'cy': icon_anchor_y - 3.5 * s,
                    })
            # Locked-opening tints + padlock glyphs (per-leaf)
            leaves = solver.bay_openings(layout, i).get('leaves', [])
            for leaf in leaves:
                leaf_obj = bpy.data.objects.get(leaf['obj_name'])
                if leaf_obj is None:
                    continue
                if not leaf_obj.face_frame_opening.unlock_size:
                    continue
                corners = _opening_rect_screen(
                    region, rv3d, cab, layout, leaf, i)
                if corners is None:
                    continue
                _draw_quad_2d(shader, corners, LOCK_TINT)
                _draw_quad_outline(shader, corners, LOCK_OUTLINE, 1.5)
                # Opening locks hang on the right edge, vertically
                # centered on the opening. Pairs with bay locks
                # (top-center) so the two kinds never collide.
                bottom_right = corners[1]
                top_right = corners[2]
                right_edge_x = 0.5 * (bottom_right.x + top_right.x)
                right_mid_y = 0.5 * (bottom_right.y + top_right.y)
                # _draw_padlock's (x, y) is the body's top-right.
                # Inset inboard from the right edge; shift up by bh/2
                # so body centers on right_mid_y. UI-scale relative.
                icon_anchor_x = right_edge_x - 4.0 * s
                icon_anchor_y = right_mid_y + 3.5 * s
                _draw_padlock(shader, icon_anchor_x, icon_anchor_y,
                              LOCK_GLYPH, size=10.0 * s)
                op._lock_targets.append({
                    'kind': 'OPENING',
                    'target_name': leaf['obj_name'],
                    'cx': icon_anchor_x - 5.0 * s,
                    'cy': icon_anchor_y - 3.5 * s,
                })
    # 2. Boundary lines
    for b, layout in op._boundaries:
        if b['kind'] == 'CABINET_MOVE':
            _draw_move_handle(shader, region, rv3d, b, layout, s,
                              (op._drag_boundary is b)
                              or (op._hover_boundary is b))
            continue
        p1_ff, p2_ff = _boundary_endpoints_ff(b)
        a = _ff_to_screen(region, rv3d, b['cabinet_obj'], layout,
                          p1_ff[0], p1_ff[1])
        z = _ff_to_screen(region, rv3d, b['cabinet_obj'], layout,
                          p2_ff[0], p2_ff[1])
        is_active = (op._drag_boundary is b) or (op._hover_boundary is b)
        if is_active:
            # Soft glow underlay + solid core: the hovered/dragged
            # boundary pops without the hard neon of a single fat line.
            _draw_line_2d(shader, a, z,
                          (ACTIVE_LINE[0], ACTIVE_LINE[1],
                           ACTIVE_LINE[2], 0.22), 7.0 * s)
            _draw_line_2d(shader, a, z, ACTIVE_LINE, 2.5 * s)
        else:
            _draw_line_2d(shader, a, z, GHOST_LINE, max(1.0, 1.0 * s))
    # 3. Drag dimensions + snap marker
    if op._drag_active and op._drag_boundary is not None:
        b = op._drag_boundary
        layout = op._drag_layout
        cab = b['cabinet_obj']
        snap = op._drag_snapshot or []
        if b['kind'] == 'CABINET_MOVE':
            moved = snap[0]['value'] if snap else 0.0
            scr = _ff_to_screen(region, rv3d, cab, layout,
                                b['ff_x'], b['ff_z_low'])
            if scr is not None:
                _draw_text(scr.x, scr.y - 28.0 * s,
                           ("\u2192 " if moved >= 0 else "\u2190 ")
                           + _format_inches(abs(moved)), DIM_TEXT, size=14)
        elif b['kind'] == 'CABINET_JOINT':
            # Both cabinets' widths, each over its own cabinet.
            for st in snap:
                obj = bpy.data.objects.get(st['name'])
                if obj is None:
                    continue
                lay = solver.FaceFrameLayout(obj)
                scr = _ff_to_screen(
                    region, rv3d, obj, lay,
                    0.5 * lay.dim_x - lay.ff_inset_left, 0.5 * lay.dim_z)
                if scr is not None:
                    _draw_text(scr.x, scr.y,
                               _format_inches(obj.face_frame_cabinet.width),
                               DIM_TEXT, size=14)
        elif b['kind'] in ('OUTER_RIGHT', 'OUTER_LEFT',
                         'OUTER_TOP', 'OUTER_BOTTOM',
                         'TOE_KICK'):
            # Single-neighbor drag: one label at the boundary's
            # midpoint showing the current cabinet dim.
            cur = getattr(cab.face_frame_cabinet, b['dim_attr'])
            if b['axis'] == 'X':
                mid_pt = (b['ff_x'], 0.5 * (b['ff_z_low'] + b['ff_z_high']))
            else:
                mid_pt = (0.5 * (b['ff_x_low'] + b['ff_x_high']), b['ff_z'])
            scr = _ff_to_screen(region, rv3d, cab, layout,
                                mid_pt[0], mid_pt[1])
            if scr is not None:
                _draw_text(scr.x, scr.y, _format_inches(cur),
                           DIM_TEXT, size=14)
        elif b['kind'] == 'BAY_HANDLE':
            # Per-bay handle: label the bay's current attr value at the
            # boundary midpoint.
            bay_obj = bpy.data.objects.get(b['bay_obj_name'])
            if bay_obj is not None:
                cur = getattr(bay_obj.face_frame_bay, b['attr'])
                mid_pt = (0.5 * (b['ff_x_low'] + b['ff_x_high']), b['ff_z'])
                scr = _ff_to_screen(region, rv3d, cab, layout,
                                    mid_pt[0], mid_pt[1])
                if scr is not None:
                    _draw_text(scr.x, scr.y, _format_inches(cur),
                               DIM_TEXT, size=14)
        elif b['kind'] == 'BAY_EDGE':
            # The bay the typed value sets is the one dragged toward
            # (snapshot[0] is the LEFT bay); tint + brighten it.
            active_left = op._active_is_primary()
            active_idx = (b['left_bay_idx'] if active_left
                          else b['right_bay_idx'])
            for bay_idx in (b['left_bay_idx'], b['right_bay_idx']):
                is_active = (bay_idx == active_idx)
                if is_active:
                    corners = _bay_rect_screen(region, rv3d, cab,
                                               layout, bay_idx)
                    if corners is not None:
                        _draw_quad_2d(shader, corners, ACTIVE_TINT)
                        _draw_quad_outline(shader, corners,
                                           ACTIVE_OUTLINE, 2.0)
                x0 = solver.bay_x_position(layout, bay_idx)
                x1 = x0 + layout.bays[bay_idx]['width']
                zmid = 0.5 * (solver.bay_bottom_z(layout, bay_idx)
                              + solver.bay_top_z(layout, bay_idx))
                cx_ff = 0.5 * (x0 + x1)
                scr = _ff_to_screen(region, rv3d, cab, layout, cx_ff, zmid)
                if scr is not None:
                    _draw_text(scr.x, scr.y,
                               _format_inches(layout.bays[bay_idx]['width']),
                               ACTIVE_DIM_TEXT if is_active else DIM_TEXT,
                               size=17 if is_active else 14)
        else:
            # MID_STILE / MID_RAIL: label the two affected children's
            # current size at their rect centers. The opening the typed
            # value will set (the side the user dragged toward) is tinted
            # and labelled bright; its sibling stays plain.
            active_primary = op._active_is_primary()
            active_name = None
            if len(snap) == 2:
                active_name = (snap[0]['name'] if active_primary
                               else snap[1]['name'])
            for state in snap:
                obj = bpy.data.objects.get(state['name'])
                if obj is None:
                    continue
                is_active = (state['name'] == active_name)
                pg = (obj.face_frame_opening
                      if obj.get(types_face_frame.TAG_OPENING_CAGE)
                      else obj.face_frame_split)
                # For label placement: project a point near the
                # boundary's centerline biased toward each child. Use
                # the matrix_world of the child's cage if it has one,
                # otherwise fall back to a midpoint along the boundary.
                if obj.get(types_face_frame.TAG_OPENING_CAGE):
                    # Find this leaf in any bay - bay_index is on the
                    # boundary record.
                    bi = b['bay_index']
                    leaves = solver.bay_openings(layout, bi).get('leaves', [])
                    leaf_match = next(
                        (lf for lf in leaves
                         if lf['obj_name'] == state['name']), None)
                    if leaf_match is None:
                        continue
                    cage_left_x, _ = solver._cage_x_bounds(layout, bi)
                    cage_bottom_z = (
                        solver.bay_bottom_z(layout, bi)
                        + layout.bays[bi]['bottom_rail_width'])
                    if is_active:
                        # Fill the active opening so the user sees exactly
                        # which rectangle their typed value resizes.
                        corners = _opening_rect_screen(
                            region, rv3d, cab, layout, leaf_match, bi)
                        if corners is not None:
                            _draw_quad_2d(shader, corners, ACTIVE_TINT)
                            _draw_quad_outline(shader, corners,
                                               ACTIVE_OUTLINE, 2.0)
                    cx_ff = (cage_left_x + leaf_match['cage_x']
                             + leaf_match['cage_dim_x'] * 0.5)
                    cz_ff = (cage_bottom_z + leaf_match['cage_z']
                             + leaf_match['cage_dim_z'] * 0.5)
                    scr = _ff_to_screen(region, rv3d, cab, layout,
                                        cx_ff, cz_ff)
                    if scr is not None:
                        _draw_text(scr.x, scr.y,
                                   _format_inches(pg.size),
                                   ACTIVE_DIM_TEXT if is_active else DIM_TEXT,
                                   size=17 if is_active else 14)
        # Snap marker
        if op._snap_kind is not None:
            if b['kind'] == 'CABINET_MOVE':
                # On the end that snapped, at the cabinet's top.
                edge = op._snap_kind[1] if op._snap_kind[0] == 'END' else 0.0
                marker_pt = (edge - layout.ff_inset_left, layout.dim_z)
            elif b['axis'] == 'X':
                marker_pt = (b['ff_x'], b['ff_z_high'])
            else:
                marker_pt = (b['ff_x_high'], b['ff_z'])
            scr = _ff_to_screen(region, rv3d, cab, layout,
                                marker_pt[0], marker_pt[1])
            if scr is not None:
                # Filled diamond with a white rim -- the outline-only
                # marker vanished over light faces.
                r = 6.0 * s
                pts = [(scr.x, scr.y + r), (scr.x + r, scr.y),
                       (scr.x, scr.y - r), (scr.x - r, scr.y)]
                shader.uniform_float("color", SNAP_MARKER)
                batch = batch_for_shader(shader, 'TRI_FAN', {"pos": pts})
                batch.draw(shader)
                gpu.state.line_width_set(1.5)
                shader.uniform_float("color", (1.0, 1.0, 1.0, 0.9))
                batch = batch_for_shader(shader, 'LINE_LOOP', {"pos": pts})
                batch.draw(shader)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


def _draw_move_handle(shader, region, rv3d, b, layout, s, hot):
    """The move handle: the move icon on a chip at the cabinet's
    centre, lit while hovered or dragged."""
    c = _ff_to_screen(region, rv3d, b['cabinet_obj'], layout,
                      b['ff_x'], b['ff_z_low'])
    if c is None:
        return
    r = MOVE_HANDLE_R * s
    chip = ((ACTIVE_LINE[0], ACTIVE_LINE[1], ACTIVE_LINE[2], 0.95)
            if hot else LOCK_CHIP)
    _draw_disc_2d(shader, c.x, c.y, r, chip, segs=24)
    color = (0.08, 0.08, 0.09, 1.0) if hot else (1.0, 1.0, 1.0, 0.92)
    px = r * 1.5
    if not hb_icons.draw_icon('move', (c.x - px / 2.0, c.y - px / 2.0, px, px),
                              color, size=16):
        _draw_line_2d(shader, (c.x - r * 0.6, c.y), (c.x + r * 0.6, c.y),
                      color, 2.0 * s)


# ---------------------------------------------------------------------------
# Modal operator: shared mixin + per-scope subclasses
# ---------------------------------------------------------------------------
# The grab UX — hover-pick a boundary, drag with snap, auto-lock,
# click-to-unlock — is identical regardless of which boundaries the
# operator exposes. Subclasses set BOUNDARY_COLLECTOR to a function
# that yields the relevant boundary records for that scope (face frame
# internals, cabinet outer dims, walls, etc. as the pattern grows).
class _GrabBaseMixin:
    """Shared modal lifecycle, GPU draw, snap, drag, commit, and
    click-to-unlock machinery for grab-style operators.

    Subclasses must set:
      BOUNDARY_COLLECTOR — callable(cabinet_obj, layout) -> iterable of
                           boundary records.
    Subclasses must also set bl_idname / bl_label / bl_description /
    bl_options on themselves.
    """
    BOUNDARY_COLLECTOR = None
    # A grab left switched on outlives many edits, so rolling them all
    # back on Esc undoes work the user thought was done. Those grabs
    # keep their edits on Esc and push an undo step per edit instead.
    ESC_KEEPS_EDITS = False
    PUSH_UNDO_PER_EDIT = False

    # Subclasses can override _collect to scope boundary collection to
    # a specific object (e.g. a cabinet group) instead of iterating
    # every face-frame cabinet in the scene. Default returns the
    # scene-wide list via the existing per-cabinet collector.
    def _collect(self):
        return _collect_boundaries(bpy.context.scene, self.BOUNDARY_COLLECTOR)


    # Session state
    _session_snapshot = None
    _draw_handle = None
    _boundaries = None
    _hover_boundary = None
    _drag_boundary = None
    _drag_layout = None
    _drag_snapshot = None       # bay_widths list at drag start
    _drag_active = False
    _drag_origin_ff = 0.0          # cursor pos on drag axis at click
    _drag_origin_boundary = 0.0    # boundary's drag-axis value at click
    _drag_basis = None             # cached FF basis (origin, x, z, normal)
    _snap_mode = 'COARSE'       # OFF | COARSE | FINE
    _snap_disabled_temp = False # Shift held
    _snap_kind = None
    _typed = ''
    _typing = False
    _active_dir = 1   # +1/-1: latched drag direction picking the typed target
    _lock_targets = None        # list[dict] populated by draw, consumed by LMB
    _scene_name = ''            # the room the boundaries were collected in

    @classmethod
    def poll(cls, context):
        return hb_utils.is_room_scene(context.scene) and any(
            o.get(types_face_frame.TAG_CABINET_CAGE)
            for o in context.scene.objects
        )

    # ---- Lifecycle ----

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            self.report({'WARNING'}, "Run from a 3D Viewport")
            return {'CANCELLED'}
        self._scene_name = context.scene.name
        self._session_snapshot = _snapshot_session(context.scene)
        self._boundaries = self._collect()
        if not self._boundaries:
            self.report({'INFO'}, "No editable boundaries found")
            return {'CANCELLED'}
        self._draw_handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_callback, (self, context), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        # bl_label leads so the mode is identified up front. Area
        # header (top of viewport) is more visible than the workspace
        # status bar; matches the draw_walls / change_room_size
        # convention. Mention click-to-unlock since the lock-icon
        # affordance is otherwise only discoverable by experiment.
        esc_hint = ("Esc: done" if self.ESC_KEEPS_EDITS
                    else "Esc / RMB: cancel")
        context.area.header_text_set(
            f"{self.bl_label}  |  LMB: drag boundary or click lock"
            f" to unlock  |  Type: numeric  |  Tab: cycle snap"
            f"  |  Shift: hold to disable snap  |  Enter: confirm"
            f"  |  {esc_hint}"
        )
        context.window.cursor_modal_set('SCROLL_XY')
        context.area.tag_redraw()
        # Register with the HUD's modal registry so the Disable button
        # can ask us to exit. Cleared in _cleanup.
        from ....operators.viewport_hud import register_active_modal, raise_panels
        register_active_modal(self)
        # This handler was added after the panels': put them back on top.
        raise_panels()
        self._exit_requested = False
        self._exit_timer = None
        _live_grabs.add(self)
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        # Blender calls this when it ends the modal itself (file load,
        # window close); without it the draw handler outlives the file.
        self._cleanup(context)

    def _cleanup(self, context):
        _live_grabs.discard(self)
        from ....operators.viewport_hud import unregister_active_modal
        unregister_active_modal(self)
        if self._draw_handle is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(
                    self._draw_handle, 'WINDOW')
            except Exception:
                pass
            self._draw_handle = None
        try:
            if context.area is not None:
                context.area.header_text_set(None)
        except Exception:
            pass
        try:
            if context.window is not None:
                context.window.cursor_modal_restore()
        except Exception:
            pass
        if context.area:
            context.area.tag_redraw()

    # ---- Undo ----

    def _forget_scene_refs(self):
        """Drop every cached object reference. Undo and redo free the
        objects the boundary records point at, and the next redraw
        would read them. An in-progress drag is abandoned as-is."""
        self._boundaries = []
        self._hover_boundary = None
        self._drag_active = False
        self._drag_boundary = None
        self._drag_layout = None
        self._drag_snapshot = None
        self._drag_basis = None
        self._snap_kind = None
        self._typing = False
        self._typed = ''
        self._lock_targets = []

    def _refresh_after_undo(self):
        self._boundaries = self._collect()
        # Esc must not roll back past the undo.
        self._session_snapshot = _snapshot_session(bpy.context.scene)

    def _push_undo(self):
        if not self.PUSH_UNDO_PER_EDIT:
            return
        try:
            bpy.ops.ed.undo_push(message=self.bl_label)
        except Exception:
            traceback.print_exc()

    # ---- Boundary picking ----

    LOCK_ICON_HIT_TOL = 14.0

    def _handle_lock_click(self, context, event):
        """Scan the lock-icon screen positions recorded by the most
        recent draw pass. If the click lands within tolerance, unset the
        corresponding unlock flag (which fires the prop's update callback
        and triggers a recalc), refresh boundaries, and report True.

        Returns False if no icon was hit (caller should fall through to
        boundary picking).
        """
        targets = self._lock_targets or []
        if not targets:
            return False
        mx, my = event.mouse_region_x, event.mouse_region_y
        best = None
        # Tolerance tracks the UI scale like the glyph it targets.
        try:
            ui_s = bpy.context.preferences.system.ui_scale
        except AttributeError:
            ui_s = 1.0
        best_d2 = (self.LOCK_ICON_HIT_TOL * ui_s) ** 2
        for t in targets:
            dx = mx - t['cx']
            dy = my - t['cy']
            d2 = dx * dx + dy * dy
            if d2 < best_d2:
                best_d2 = d2
                best = t
        if best is None:
            return False
        obj = bpy.data.objects.get(best['target_name'])
        if obj is None:
            return True  # consumed; nothing to do
        if best['kind'] == 'BAY':
            obj.face_frame_bay.unlock_width = False
        else:
            obj.face_frame_opening.unlock_size = False
        # Boundaries change because freshly-unlocked children re-share
        # their sibling space; the icon also disappears.
        self._boundaries = self._collect()
        self._push_undo()
        return True

    def _pick_boundary(self, context, event):
        region = context.region
        rv3d = context.region_data
        if region is None or rv3d is None:
            return None
        mxy = (event.mouse_region_x, event.mouse_region_y)
        best = None
        best_d = HIT_TOLERANCE_PX
        try:
            ui_s = bpy.context.preferences.system.ui_scale
        except AttributeError:
            ui_s = 1.0
        for b, layout in self._boundaries:
            d = _boundary_screen_distance(region, rv3d, b, layout, mxy)
            if b['kind'] == 'CABINET_MOVE':
                # Anywhere on the chip counts; an edge line under the
                # cursor still wins over the chip's rim.
                d = max(0.0, d - (MOVE_HANDLE_R - 2.0) * ui_s)
                if d > 0.0:
                    continue
                d = HIT_TOLERANCE_PX - 0.01
            if d < best_d:
                best_d = d
                best = (b, layout)
        return best

    # ---- Drag mechanics ----

    # ---- Snapshot helpers (axis-aware, kind-dispatched) ----

    @staticmethod
    def _snapshot_neighbors(b):
        """Snapshot the affected neighbor(s) for a drag, keyed by kind.

        Returns a list of dicts. Length 2 for paired-neighbor kinds
        (BAY_EDGE, MID_STILE, MID_RAIL). Length 1 for single-neighbor
        kinds (OUTER_RIGHT, OUTER_LEFT, OUTER_TOP, TOE_KICK,
        BAY_HANDLE) where only one value changes — no paired sibling
        to compensate.
        """
        cab = b['cabinet_obj']

        if b['kind'] == 'CABINET_BOUNDARY':
            out = []
            for nm in (b['left_cab_name'], b['right_cab_name']):
                obj = bpy.data.objects.get(nm)
                if obj is None:
                    continue
                cp = obj.face_frame_cabinet
                out.append({
                    'kind': 'CABINET_WIDTH',
                    'name': obj.name,
                    'attr': 'width',
                    'unlock_attr': 'lock_width',
                    'value': cp.width,
                    'unlock': cp.lock_width,
                })
            return out

        if b['kind'] in ('GROUP_OUTER_RIGHT', 'GROUP_OUTER_LEFT'):
            group = cab  # 'cabinet_obj' on group records is the group itself
            # Collect every group member - face frame cabinets AND
            # appliances - and bucket by row using rotation around Z.
            # Within each row, sort spatially left-to-right in group-local
            # X (which depends on rotation: front-row location.x is the
            # cab's left edge, back-row location.x is the right edge).
            members = [c for c in group.children
                       if c.get(types_face_frame.TAG_CABINET_CAGE)
                       or c.get('IS_APPLIANCE')]
            rows_by_key = {}
            for m in members:
                w = _member_width(m)
                rot = m.rotation_euler.z
                # leading_offset: distance from spatial-left-edge-in-
                # group-local to the cab's location.x. 0 for front
                # (location.x sits at left edge), width for back
                # (location.x sits at right edge because rotated 180).
                is_back = abs(abs(rot) - math.pi) < 0.1
                leading_offset = w if is_back else 0.0
                left_gx = m.location.x - leading_offset
                rows_by_key.setdefault(_row_key(m), []).append({
                    'obj': m,
                    'width': w,
                    'left_gx': left_gx,
                    'is_back': is_back,
                })
            rows = []
            for key in sorted(rows_by_key.keys()):
                entries = sorted(rows_by_key[key], key=lambda e: e['left_gx'])
                rows.append({
                    'rotation_key': key,
                    'is_back_row': entries[0]['is_back'],
                    'start_gx': entries[0]['left_gx'],
                    'member_names': [e['obj'].name for e in entries],
                    'orig_widths': [e['width'] for e in entries],
                    'orig_locations':
                        [e['obj'].location.copy() for e in entries],
                    'orig_locks': [_member_is_locked(e['obj']) for e in entries],
                    'is_appliance': [not _member_is_cabinet(e['obj'])
                                     for e in entries],
                })
            state = {
                'kind': 'GROUP_DISTRIBUTE',
                'name': group.name,
                'rows': rows,
                'orig_group_world_loc':
                    group.matrix_world.translation.copy(),
                'orig_group_location': group.location.copy(),
            }
            if b.get('translate'):
                state['translate'] = True
                state['grow_sign'] = b.get('primary_sign', 1.0)
            return [state]

        if b['kind'] == 'BAY_EDGE':
            bay_objs = sorted(
                [c for c in cab.children
                 if c.get(types_face_frame.TAG_BAY_CAGE)],
                key=lambda c: c.get('hb_bay_index', 0),
            )
            out = []
            for idx in (b['left_bay_idx'], b['right_bay_idx']):
                if idx < len(bay_objs):
                    bp = bay_objs[idx].face_frame_bay
                    out.append({
                        'kind': 'BAY',
                        'name': bay_objs[idx].name,
                        'attr': 'width',
                        'unlock_attr': 'unlock_width',
                        'value': bp.width,
                        'unlock': bp.unlock_width,
                    })
            return out

        if b['kind'] == 'BAY_HANDLE':
            bay_obj = bpy.data.objects.get(b['bay_obj_name'])
            if bay_obj is None:
                return []
            bp = bay_obj.face_frame_bay
            state = {
                'kind': 'BAY',
                'name': bay_obj.name,
                'attr': b['attr'],
                'unlock_attr': b['unlock_attr'],
                'value': getattr(bp, b['attr']),
                'unlock': getattr(bp, b['unlock_attr']),
                'min_value': b.get('min_value'),
            }
            # Compensate: a paired attribute on the same bay that
            # absorbs the drag so a constraint stays satisfied (e.g.
            # upper bay top edge: top_offset shrinks while height
            # grows so bay_bottom_z stays put).
            if 'compensate_attr' in b:
                state['compensate_attr'] = b['compensate_attr']
                state['compensate_unlock_attr'] = b['compensate_unlock_attr']
                state['compensate_sign'] = b['compensate_sign']
                state['compensate_min_value'] = b['compensate_min_value']
                state['compensate_value'] = getattr(bp, b['compensate_attr'])
                state['compensate_unlock'] = getattr(
                    bp, b['compensate_unlock_attr'])
            return [state]

        if b['kind'] == 'CABINET_MOVE':
            return [{
                'kind': 'CABINET_MOVE',
                'name': cab.name,
                'value': 0.0,           # how far it has moved
                'unlock': None,
                'orig_world_loc': cab.matrix_world.translation.copy(),
                'orig_location': cab.location.copy(),
            }]

        if b['kind'] == 'CABINET_JOINT':
            # The left cabinet grows by what the right one gives up; the
            # right one moves with the joint so its far end stays put.
            out = []
            for nm, translate in ((b['left_cab_name'], False),
                                  (b['right_cab_name'], True)):
                obj = bpy.data.objects.get(nm)
                if obj is None:
                    return []
                state = {
                    'kind': 'CABINET_DIM',
                    'name': obj.name,
                    'dim': 'width',
                    'value': obj.face_frame_cabinet.width,
                    'unlock': None,
                }
                if translate:
                    state.update({
                        'translate': True,
                        'translate_axis': 'X',
                        'grow_sign': -1.0,
                        'orig_world_loc': obj.matrix_world.translation.copy(),
                        'orig_location': obj.location.copy(),
                    })
                out.append(state)
            return out

        if b['kind'] in ('OUTER_RIGHT', 'OUTER_LEFT',
                         'OUTER_TOP', 'OUTER_BOTTOM',
                         'TOE_KICK'):
            dim_attr = b['dim_attr']
            state = {
                'kind': 'CABINET_DIM',
                'name': cab.name,
                'dim': dim_attr,
                'value': getattr(cab.face_frame_cabinet, dim_attr),
                'unlock': None,
                # A free end stops at the next cabinet on the run.
                'max_value': b.get('max_value'),
            }
            # Translate companion: dragging the LEFT or BOTTOM edge
            # also moves the cabinet's location so the opposite edge
            # stays put. translate_axis selects which FF basis axis to
            # translate along (matched against the cached drag basis
            # at write time).
            if b.get('translate'):
                state['translate'] = True
                state['translate_axis'] = b['translate_axis']
                state['grow_sign'] = b.get('primary_sign', 1.0)
                state['orig_world_loc'] = cab.matrix_world.translation.copy()
                state['orig_location'] = cab.location.copy()
            return [state]

        # MID_STILE / MID_RAIL: tree children
        if b['kind'] == 'MID_STILE':
            primary = b['left_child_name']
            secondary = b['right_child_name']
        else:
            primary = b['top_child_name']
            secondary = b['bottom_child_name']
        out = []
        for nm in (primary, secondary):
            obj = bpy.data.objects.get(nm)
            if obj is None:
                continue
            pg = (obj.face_frame_opening
                  if obj.get(types_face_frame.TAG_OPENING_CAGE)
                  else obj.face_frame_split)
            out.append({
                'kind': 'TREE_CHILD',
                'name': nm,
                'value': pg.size,
                'unlock': pg.unlock_size,
            })
        return out

    def _write_neighbor(self, state, new_value, write_unlock, delta=None):
        """Apply a new value to one snapshot record. Auto-lock semantics
        vary by kind:
          BAY        - explicitly set the unlock flag named by the
                       state, then write the attribute. If the state
                       carries a compensate_attr, compute the
                       compensating value from delta and write it too
                       (with its own auto-lock).
          CABINET_DIM- write the named dim. If translate is set, also
                       shift cab.location along the cached drag basis
                       so the opposite edge stays put.
          TREE_CHILD - explicit unlock_size = True alongside size write
        """
        obj = bpy.data.objects.get(state['name'])
        if obj is None:
            return
        if state['kind'] == 'BAY':
            bp = obj.face_frame_bay
            unlock_attr = state['unlock_attr']
            if write_unlock and not getattr(bp, unlock_attr):
                setattr(bp, unlock_attr, True)
            # A dragged edge already sizes the bays both sides of it.
            with types_face_frame.bay_anchors_off():
                setattr(bp, state['attr'], new_value)
            # Compensate write: derive new value from the same delta
            # that drove the primary so the constraint stays satisfied.
            if 'compensate_attr' in state and delta is not None:
                c_attr = state['compensate_attr']
                c_unlock_attr = state['compensate_unlock_attr']
                c_sign = state['compensate_sign']
                c_orig = state['compensate_value']
                c_new = c_orig + c_sign * delta
                if write_unlock and not getattr(bp, c_unlock_attr):
                    setattr(bp, c_unlock_attr, True)
                setattr(bp, c_attr, c_new)
            return
        if state['kind'] == 'CABINET_DIM':
            cab_props = obj.face_frame_cabinet
            setattr(cab_props, state['dim'], new_value)
            if state.get('translate') and self._drag_basis is not None:
                # delta along the drag axis = (new - orig) / grow_sign
                grow_sign = state['grow_sign']
                if abs(grow_sign) < 1e-9:
                    return
                delta_axis = (new_value - state['value']) / grow_sign
                origin_w, x_axis_w, z_axis_w, _n = self._drag_basis
                axis_w = x_axis_w if state['translate_axis'] == 'X' \
                    else z_axis_w
                world_delta = axis_w * delta_axis
                new_world_loc = state['orig_world_loc'] + world_delta
                if obj.parent is not None:
                    parent_inv = obj.parent.matrix_world.inverted_safe()
                    obj.location = parent_inv @ new_world_loc
                else:
                    obj.location = new_world_loc
            return
        if state['kind'] == 'CABINET_WIDTH':
            cp = obj.face_frame_cabinet
            unlock_attr = state['unlock_attr']
            if write_unlock and not getattr(cp, unlock_attr):
                setattr(cp, unlock_attr, True)
            setattr(cp, state['attr'], new_value)
            return
        # Tree child
        pg = (obj.face_frame_opening
              if obj.get(types_face_frame.TAG_OPENING_CAGE)
              else obj.face_frame_split)
        if write_unlock and not pg.unlock_size:
            pg.unlock_size = True
        pg.size = new_value

    @staticmethod
    def _restore_neighbor(state):
        """Restore one snapshot record to its pre-drag value."""
        obj = bpy.data.objects.get(state['name'])
        if obj is None:
            return
        if state['kind'] == 'BAY':
            bp = obj.face_frame_bay
            unlock_attr = state['unlock_attr']
            with types_face_frame.bay_anchors_off():
                setattr(bp, unlock_attr, state['unlock'])
                setattr(bp, state['attr'], state['value'])
            if 'compensate_attr' in state:
                setattr(bp, state['compensate_unlock_attr'],
                        state['compensate_unlock'])
                setattr(bp, state['compensate_attr'],
                        state['compensate_value'])
            return
        if state['kind'] == 'CABINET_DIM':
            setattr(obj.face_frame_cabinet, state['dim'], state['value'])
            if state.get('translate') and 'orig_location' in state:
                obj.location = state['orig_location']
            return
        if state['kind'] == 'CABINET_MOVE':
            obj.location = state['orig_location']
            return
        if state['kind'] == 'CABINET_WIDTH':
            cp = obj.face_frame_cabinet
            setattr(cp, state['unlock_attr'], state['unlock'])
            setattr(cp, state['attr'], state['value'])
            return
        if state['kind'] == 'GROUP_DISTRIBUTE':
            # Restore every row's member widths and locations, then the
            # group's translation and the cage's Dim X.
            orig_totals = []
            for row in state['rows']:
                for name, w, loc in zip(row['member_names'],
                                        row['orig_widths'],
                                        row['orig_locations']):
                    m = bpy.data.objects.get(name)
                    if m is None:
                        continue
                    _member_set_width(m, w)
                    m.location = loc.copy()
                orig_totals.append(sum(row['orig_widths']))
            group = obj  # obj was looked up from state['name'] above
            if state.get('translate'):
                group.location = state['orig_group_location'].copy()
            try:
                hb_types.GeoNodeObject(group).set_input(
                    'Dim X', max(orig_totals) if orig_totals else 0.0)
            except Exception:
                pass
            return
        pg = (obj.face_frame_opening
              if obj.get(types_face_frame.TAG_OPENING_CAGE)
              else obj.face_frame_split)
        pg.unlock_size = state['unlock']
        pg.size = state['value']

    # ---- Drag lifecycle ----

    def _drag_axis_value(self, b, ff_x, ff_z):
        """Project the FF-local point onto the boundary's drag axis."""
        return ff_x if b['axis'] == 'X' else ff_z

    def _boundary_axis_value(self, b):
        """Current value of the boundary along its drag axis."""
        return b['ff_x'] if b['axis'] == 'X' else b['ff_z']

    def _apply_group_distribute(self, state, width_delta):
        """Distribute a total-group-width delta across each row's
        unlocked members, reposition every member spatially left-to-
        right in group-local X, and (for LEFT-edge drags) translate
        the group so its world-space right edge stays put.

        Each row (front cabinets, back cabinets) distributes the SAME
        width_delta independently. Within a row, unlocked face-frame
        cabinets absorb proportionally to their original width;
        appliances and lock_width=True cabinets hold their width but
        still get repositioned so they remain abutting their neighbors.

        Row geometry depends on rotation: front-row cabinets have
        location.x at their spatial-left edge in group-local, back-row
        cabinets have location.x at their spatial-right edge
        (rotated 180 around Z, so cab-local origin maps to the right
        end in group-local). leading_offset captures that.
        """
        max_new_total = 0.0
        for row in state['rows']:
            orig_widths = row['orig_widths']
            orig_locks = row['orig_locks']
            unlocked = [i for i, lk in enumerate(orig_locks) if not lk]

            if unlocked:
                weights = [orig_widths[i] for i in unlocked]
                total_weight = sum(weights)
                row_delta = width_delta
                if total_weight > 1e-9:
                    # Clamp so no unlocked drops below MIN_BAY_WIDTH.
                    floor = None
                    for i, w in zip(unlocked, weights):
                        if w > 1e-9:
                            f = ((MIN_BAY_WIDTH - orig_widths[i])
                                 * total_weight / w)
                            floor = f if floor is None else max(floor, f)
                    if floor is not None and row_delta < floor:
                        row_delta = floor
                    new_widths = list(orig_widths)
                    for i, w in zip(unlocked, weights):
                        share = (w / total_weight) * row_delta
                        new_widths[i] = orig_widths[i] + share
                else:
                    new_widths = list(orig_widths)
            else:
                # All locked: row width is fixed. Members still need
                # repositioning if their relative order shifts, but in
                # practice their absolute positions don't move.
                new_widths = list(orig_widths)

            is_back_row = row['is_back_row']
            running_gx = row['start_gx']
            for i, name in enumerate(row['member_names']):
                m = bpy.data.objects.get(name)
                if m is None:
                    continue
                if new_widths[i] != orig_widths[i]:
                    _member_set_width(m, new_widths[i])
                leading_offset = new_widths[i] if is_back_row else 0.0
                new_loc = row['orig_locations'][i].copy()
                new_loc.x = running_gx + leading_offset
                m.location = new_loc
                running_gx += new_widths[i]
            max_new_total = max(max_new_total, running_gx - row['start_gx'])

        group = bpy.data.objects.get(state['name'])
        if group is None:
            return

        if state.get('translate') and self._drag_basis is not None:
            # World-space right edge stays put; group shifts along its
            # frozen +X axis by the shrinkage amount (max across rows).
            # Use the front row's shrinkage by default - typical islands
            # have aligned front+back so row deltas match.
            orig_total = max(
                (sum(r['orig_widths']) for r in state['rows']),
                default=0.0,
            )
            shift = orig_total - max_new_total
            origin_w, x_axis_w, _z, _n = self._drag_basis
            new_world_loc = state['orig_group_world_loc'] + x_axis_w * shift
            if group.parent is not None:
                parent_inv = group.parent.matrix_world.inverted_safe()
                group.location = parent_inv @ new_world_loc
            else:
                group.location = new_world_loc

        # Sync cage Dim X to the widest row's total. For aligned
        # islands all rows match; for misaligned the cage tracks the
        # outermost extent.
        try:
            hb_types.GeoNodeObject(group).set_input('Dim X', max_new_total)
        except Exception:
            pass


    def _start_drag(self, context, event, b, layout):
        region = context.region
        rv3d = context.region_data
        hit = solver.mouse_to_ff_local(
            b['cabinet_obj'], layout, region, rv3d,
            (event.mouse_region_x, event.mouse_region_y))
        if hit is None:
            return False
        ff_x, ff_z, _w = hit
        self._drag_boundary = b
        self._drag_layout = layout
        self._drag_origin_ff = self._drag_axis_value(b, ff_x, ff_z)
        self._drag_origin_boundary = self._boundary_axis_value(b)
        # Freeze the FF basis for the duration of the drag. For drags
        # that translate the cabinet (OUTER_LEFT) this keeps cursor
        # projection in a stable reference frame; otherwise the
        # cabinet would move underneath the cursor and cursor_delta
        # would compound.
        self._drag_basis = solver.face_frame_world_basis(
            b['cabinet_obj'], layout)
        self._drag_active = True
        self._drag_snapshot = self._snapshot_neighbors(b)
        if b['kind'] == 'CABINET_MOVE':
            self._move_targets, self._move_dim_x = _move_targets(
                context.scene, b['cabinet_obj'])
        self._edge_targets = []
        if b['kind'] in ('OUTER_LEFT', 'OUTER_RIGHT') \
                and not isinstance(layout, ApplianceLayout):
            try:
                self._edge_targets = edge_targets(
                    b['cabinet_obj'], layout, b['kind'], self._drag_basis)
            except Exception:
                self._edge_targets = []
        # Seed the typed-value target from which side of the boundary
        # the user grabbed, so a type-without-drag still has a sensible
        # target. _apply_drag refines this live from the drag direction.
        center = b.get('ff_z') if b.get('axis') == 'Z' else b.get('ff_x')
        grabbed = ff_z if b.get('axis') == 'Z' else ff_x
        self._active_dir = (1 if center is None or grabbed >= center
                            else -1)
        return True

    def _active_is_primary(self):
        """Whether the latched drag direction targets the PRIMARY
        snapshot entry (snapshot[0]) for a paired drag.

        Primary is the TOP child for a MID_RAIL (axis Z, +Z side) and
        the LEFT child / LEFT bay for a MID_STILE / BAY_EDGE (axis X,
        -X side), so primary sits on the positive axis side iff the
        drag axis is Z. The user sets the opening they drag toward, so
        a positive latched direction targets the positive-side child.
        Single-neighbor drags have no secondary, so always primary.
        """
        b = self._drag_boundary
        if b is None or not self._drag_snapshot \
                or len(self._drag_snapshot) < 2:
            return True
        primary_positive = (b.get('axis') == 'Z')
        return (self._active_dir > 0) == primary_positive

    def _apply_drag(self, context, event):
        if not self._drag_active:
            return
        region = context.region
        rv3d = context.region_data
        b = self._drag_boundary
        layout = self._drag_layout
        cab = b['cabinet_obj']
        # Use the frozen drag basis. mouse_to_ff_local would re-derive
        # the basis from the cabinet's current matrix_world, which is
        # mid-update for translate-style drags.
        hit = solver.mouse_to_ff_local_with_basis(
            region, rv3d,
            (event.mouse_region_x, event.mouse_region_y),
            self._drag_basis)
        if hit is None:
            return
        ff_x_now, ff_z_now, _w = hit
        cursor_axis_now = self._drag_axis_value(b, ff_x_now, ff_z_now)
        cursor_delta = cursor_axis_now - self._drag_origin_ff
        # Latch the typed-value target to the drag direction once the
        # cursor clears the deadzone (jitter-stable; flip by dragging
        # the other way). Carries the cursor-side seed until then.
        if abs(cursor_delta) > ACTIVE_DIR_DEADZONE:
            self._active_dir = 1 if cursor_delta > 0 else -1
        # Anchor proposed position on the boundary's drag-start value,
        # not its live value. Reading the live value compounds movement
        # across mousemoves: each pass would add cursor_delta on top of
        # the previously applied delta, producing visible jitter when
        # snap is engaged.
        proposed_axis = self._drag_origin_boundary + cursor_delta
        # Numeric override (typed): treat the typed value as the absolute
        # new size of the primary neighbor. Convert to a proposed axis
        # value via the sign convention used below.
        if self._typing and self._typed:
            try:
                snap = self._drag_snapshot or []
                primary_orig = snap[0]['value'] if snap else 0.0
                sign = b.get('primary_sign', 1.0)
                typed_size = self._parse_typed(self._typed)
                # Direction-selected target: the typed value sizes the
                # opening the user dragged toward. A paired drag
                # conserves the two openings' summed size, so 'set the
                # secondary to T' == 'set the primary to total - T' -
                # express the goal as a primary target and reuse the
                # existing primary math below.
                if len(snap) == 2 and not self._active_is_primary():
                    total = snap[0]['value'] + snap[1]['value']
                    primary_target = total - typed_size
                else:
                    primary_target = typed_size
                # Positive primary-growth delta = sign * (new - orig)
                # along the drag axis, so:
                proposed_axis = (self._drag_origin_boundary
                                 + sign * (primary_target - primary_orig))
            except ValueError:
                return
        snap_mode = 'OFF' if (self._snap_disabled_temp or self._typing) \
            else self._snap_mode
        if b['kind'] == 'CABINET_MOVE':
            self._apply_move(context, b, cursor_delta, snap_mode)
            return
        # A free end snaps to its wall's ends and the doors and windows
        # first; then to the other boundaries, as before.
        wall_hit = (self._snap_edge(context, proposed_axis)
                    if snap_mode != 'OFF' else None)
        if wall_hit is not None:
            snapped_axis, snap_kind = wall_hit, ('WALL', wall_hit)
        else:
            snapped_axis, snap_kind = _snap_offset(
                proposed_axis, region, rv3d, b, layout,
                self._boundaries, snap_mode)
        delta = snapped_axis - self._drag_origin_boundary
        self._snap_kind = snap_kind

        # Group outer-edge drags use N-way distribution across member
        # cabinets, gated by face_frame_cabinet.lock_width. State on
        # the snapshot is a single GROUP_DISTRIBUTE record carrying
        # original widths and locations, so the math is anchored on
        # drag-start values and stays drift-free across refreshes.
        if b['kind'] in ('GROUP_OUTER_RIGHT', 'GROUP_OUTER_LEFT'):
            if not self._drag_snapshot:
                return
            state = self._drag_snapshot[0]
            primary_sign = b.get('primary_sign', 1.0)
            # width_delta = total change to group width. RIGHT: +cursor
            # delta = +growth. LEFT: +cursor delta = -growth (right edge
            # stays put, left moves in).
            self._apply_group_distribute(state, primary_sign * delta)
            self._boundaries = self._collect()
            for nb, nl in self._boundaries:
                if (nb['cabinet_obj'] is b['cabinet_obj']
                        and nb['kind'] == b['kind']):
                    self._drag_boundary = nb
                    self._drag_layout = nl
                    break
            return

        # Apply with clamp. Sign convention: positive delta along the
        # drag axis grows the PRIMARY neighbor and shrinks the SECONDARY.
        # For MID_RAIL the primary is the TOP child and the drag axis
        # is +ff_z. Moving the boundary up (positive delta) should
        # SHRINK the top child, not grow it. Flip primary growth sign
        # for MID_RAIL so the math stays consistent.
        primary_sign = b.get('primary_sign', 1.0)
        if not self._drag_snapshot:
            return
        state0 = self._drag_snapshot[0]
        primary_orig = state0['value']
        single_neighbor = (len(self._drag_snapshot) == 1)
        # Default minimum if the boundary record didn't supply its own.
        if b['kind'] in ('BAY_EDGE', 'OUTER_RIGHT', 'OUTER_LEFT',
                         'OUTER_TOP', 'OUTER_BOTTOM', 'BAY_HANDLE',
                         'CABINET_BOUNDARY', 'CABINET_JOINT'):
            default_min = MIN_BAY_WIDTH
        elif b['kind'] == 'TOE_KICK':
            default_min = 0.0
        else:
            default_min = MIN_OPENING_SIZE
        primary_min = state0.get('min_value')
        if primary_min is None:
            primary_min = default_min

        if single_neighbor:
            # Possibly-compound clamp: enforce primary_min, and (if
            # present) the compensate attr's own min, by clamping
            # delta to the most restrictive feasible range.
            has_compensate = ('compensate_attr' in state0)
            # primary_sign * delta >= primary_min - primary_orig
            if primary_sign > 0:
                lower = (primary_min - primary_orig) / primary_sign
                if delta < lower:
                    delta = lower
            elif primary_sign < 0:
                upper = (primary_min - primary_orig) / primary_sign
                if delta > upper:
                    delta = upper
            if has_compensate:
                c_orig = state0['compensate_value']
                c_sign = state0['compensate_sign']
                c_min = state0['compensate_min_value']
                if c_sign > 0:
                    lower = (c_min - c_orig) / c_sign
                    if delta < lower:
                        delta = lower
                elif c_sign < 0:
                    upper = (c_min - c_orig) / c_sign
                    if delta > upper:
                        delta = upper
            # A free end stops where the next cabinet starts.
            primary_max = state0.get('max_value')
            if primary_max is not None:
                if primary_sign > 0:
                    delta = min(delta, (primary_max - primary_orig) / primary_sign)
                elif primary_sign < 0:
                    delta = max(delta, (primary_max - primary_orig) / primary_sign)
            new_primary = primary_orig + primary_sign * delta
            new_secondary = None
        else:
            # Paired-neighbor (BAY_EDGE, MID_STILE, MID_RAIL).
            secondary_orig = self._drag_snapshot[1]['value']
            sec_min = self._drag_snapshot[1].get('min_value')
            if sec_min is None:
                sec_min = default_min
            new_primary = primary_orig + primary_sign * delta
            new_secondary = secondary_orig - primary_sign * delta
            if new_primary < primary_min:
                shortfall = primary_min - new_primary
                new_primary = primary_min
                new_secondary -= shortfall
            if new_secondary < sec_min:
                shortfall = sec_min - new_secondary
                new_secondary = sec_min
                new_primary -= shortfall
                if new_primary < primary_min:
                    new_primary = primary_min
        # Write. write_unlock = True so each affected child auto-locks
        # (no-op for CABINET_DIM kind).
        self._write_neighbor(state0, new_primary, True, delta=delta)
        if not single_neighbor:
            self._write_neighbor(
                self._drag_snapshot[1], new_secondary, True)
        # Refresh boundaries — splitter centerlines shift as sizes
        # change. Re-link the drag boundary to the freshly collected
        # record matching the same edge / split / gap.
        self._boundaries = self._collect()
        for nb, nl in self._boundaries:
            if nb['cabinet_obj'] is not cab or nb['kind'] != b['kind']:
                continue
            same = False
            if b['kind'] == 'BAY_EDGE':
                same = nb.get('edge_index') == b.get('edge_index')
            elif b['kind'] == 'CABINET_BOUNDARY':
                same = nb.get('edge_index') == b.get('edge_index')
            elif b['kind'] == 'CABINET_JOINT':
                same = nb.get('right_cab_name') == b.get('right_cab_name')
            elif b['kind'] in ('OUTER_RIGHT', 'OUTER_LEFT',
                               'OUTER_TOP', 'OUTER_BOTTOM',
                               'TOE_KICK'):
                # One of each kind per cabinet (matching kind + cabinet
                # already checked above is sufficient).
                same = True
            elif b['kind'] == 'BAY_HANDLE':
                same = (
                    nb.get('bay_obj_name') == b.get('bay_obj_name')
                    and nb.get('attr') == b.get('attr')
                )
            else:
                same = (
                    nb.get('split_node_name') == b.get('split_node_name')
                    and nb.get('splitter_index') == b.get('splitter_index')
                )
            if same:
                self._drag_boundary = nb
                self._drag_layout = nl
                break

    def _apply_move(self, context, b, cursor_delta, snap_mode):
        """Slide the cabinet along its run by the cursor (or the typed
        distance, toward the side dragged), its ends snapping flush to
        the other cabinets' ends on the run."""
        state = self._drag_snapshot[0] if self._drag_snapshot else None
        if state is None or self._drag_basis is None:
            return
        cab = b['cabinet_obj']
        delta = cursor_delta
        self._snap_kind = None
        if self._typing and self._typed:
            try:
                delta = self._active_dir * self._parse_typed(self._typed)
            except ValueError:
                return
        elif snap_mode != 'OFF':
            delta, self._snap_kind = self._snap_move(context, b, delta)
        state['value'] = delta
        _origin, x_axis_w, _z, _n = self._drag_basis
        world = state['orig_world_loc'] + x_axis_w * delta
        if cab.parent is not None:
            cab.location = cab.parent.matrix_world.inverted_safe() @ world
        else:
            cab.location = world
        self._boundaries = self._collect()
        for nb, nl in self._boundaries:
            if nb['cabinet_obj'] is cab and nb['kind'] == 'CABINET_MOVE':
                self._drag_boundary = nb
                self._drag_layout = nl
                break

    def _snap_edge(self, context, proposed):
        """The edge target within MOVE_SNAP_PX on screen of a free end
        at `proposed`, or None."""
        targets = getattr(self, '_edge_targets', None) or []
        if not targets or self._drag_basis is None:
            return None
        region, rv3d = context.region, context.region_data
        origin_w, x_axis_w, _z, _n = self._drag_basis
        at = origin_w + x_axis_w * proposed
        a = view3d_utils.location_3d_to_region_2d(region, rv3d, at)
        z = view3d_utils.location_3d_to_region_2d(region, rv3d,
                                                  at + x_axis_w * 0.1)
        if a is None or z is None or (z - a).length < 1e-6:
            return None
        reach = MOVE_SNAP_PX / ((z - a).length / 0.1)
        best = None
        for t in targets:
            d = abs(t - proposed)
            if d < reach and (best is None or d < best[0]):
                best = (d, t)
        return best[1] if best else None

    def _snap_move(self, context, b, delta):
        """(delta, snap) with the nearer end flush to another cabinet's
        end when one is within MOVE_SNAP_PX on screen."""
        targets = getattr(self, '_move_targets', None) or []
        if not targets:
            return delta, None
        region, rv3d = context.region, context.region_data
        origin_w, x_axis_w, _z, _n = self._drag_basis
        mid = (self._drag_snapshot[0]['orig_world_loc']
               + x_axis_w * (delta + 0.5 * self._move_dim_x))
        a = view3d_utils.location_3d_to_region_2d(region, rv3d, mid)
        z = view3d_utils.location_3d_to_region_2d(region, rv3d,
                                                  mid + x_axis_w * 0.1)
        if a is None or z is None or (z - a).length < 1e-6:
            return delta, None
        reach = MOVE_SNAP_PX / ((z - a).length / 0.1)
        best = None
        for t in targets:
            for edge in (0.0, self._move_dim_x):
                d = abs(t - (edge + delta))
                if d < reach and (best is None or d < best[0]):
                    best = (d, t - edge, edge)
        if best is None:
            return delta, None
        return best[1], ('END', best[2])

    def _end_drag(self, commit):
        if not self._drag_active:
            return
        dragged = (self._drag_boundary or {}).get('cabinet_obj')
        if not commit:
            for state in (self._drag_snapshot or []):
                self._restore_neighbor(state)
            self._boundaries = self._collect()
        # A resize can move a group member's edge past the group cage;
        # refit the cage (world transforms are kept) and re-read the
        # boundaries, whose group layout caches the cage size.
        if dragged is not None and _refit_cabinet_group_of(dragged):
            self._boundaries = self._collect()
        # A drag that leaves a row or stack locked all the way across
        # frees a neighbor, so a later resize has somewhere to go.
        if commit:
            edited = [bpy.data.objects.get(st['name'])
                      for st in (self._drag_snapshot or [])
                      if st['kind'] == 'TREE_CHILD'
                      or (st['kind'] == 'BAY' and st.get('attr') == 'width')]
            if types_face_frame.free_a_locked_neighbor(edited):
                self._boundaries = self._collect()
        self._drag_active = False
        self._drag_boundary = None
        self._drag_layout = None
        self._drag_snapshot = None
        self._drag_basis = None
        self._snap_kind = None
        self._typing = False
        self._typed = ''
        if commit:
            self._push_undo()

    @staticmethod
    def _parse_typed(s):
        """Parse a numeric string in inches: '12', '12.5', '12 1/2',
        '12-1/2'. Returns meters."""
        s = s.strip().replace('-', ' ')
        if not s:
            raise ValueError("empty")
        parts = s.split()
        total = 0.0
        for part in parts:
            if '/' in part:
                num, den = part.split('/')
                total += float(num) / float(den)
            else:
                total += float(part)
        return inch(total)

    # ---- Modal event router ----

    def modal(self, context, event):
        # An exception here ends the operator without _cleanup, which
        # leaves the HUD registry, draw handler, and modal cursor behind
        # and makes Move unusable until restart. Always tear down.
        try:
            if context.scene.name != self._scene_name:
                # Grab belongs to a room: it ends on a drawing page. One
                # left switched on takes up another room's boundaries.
                self._forget_scene_refs()
                if (not self.ESC_KEEPS_EDITS
                        or not hb_utils.is_room_scene(context.scene)):
                    self._cleanup(context)
                    return {'FINISHED', 'PASS_THROUGH'}
                self._scene_name = context.scene.name
                self._refresh_after_undo()
            return self._modal_impl(context, event)
        except Exception:
            traceback.print_exc()
            try:
                self._cleanup(context)
            except Exception:
                traceback.print_exc()
            return {'CANCELLED'}

    def _modal_impl(self, context, event):
        # External exit request from the HUD: commit any in-progress drag
        # (Enter semantics, not Esc) and tear down. The wake-up timer
        # added by request_exit_active_grab is consumed here.
        if getattr(self, '_exit_requested', False):
            self._exit_requested = False
            if self._drag_active:
                self._end_drag(commit=True)
            timer = getattr(self, '_exit_timer', None)
            if timer is not None:
                try:
                    context.window_manager.event_timer_remove(timer)
                except Exception:
                    pass
                self._exit_timer = None
            self._cleanup(context)
            return {'FINISHED'}

        if event.type == 'MOUSEMOVE':
            self._snap_disabled_temp = event.shift
            if self._drag_active:
                self._apply_drag(context, event)
            else:
                pick = self._pick_boundary(context, event)
                self._hover_boundary = pick[0] if pick else None
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            # Pass clicks on HUD widgets through to the viewport HUD's
            # modal listener. The HUD sits further down the modal stack;
            # without this gate the grab modal eats every LMB before it
            # can reach a HUD button (e.g. Disable Grab Cabinet).
            try:
                from ....operators.viewport_hud import click_hits_widget
                if click_hits_widget(context, context.area,
                                     event.mouse_region_x,
                                     event.mouse_region_y):
                    return {'PASS_THROUGH'}
            except Exception:
                pass
            # Lock-icon click takes priority over boundary picking. The
            # icons are tiny so we use a generous square tolerance.
            if self._handle_lock_click(context, event):
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            pick = self._pick_boundary(context, event)
            if pick is not None:
                b, layout = pick
                self._start_drag(context, event, b, layout)
                context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self._drag_active:
                self._end_drag(commit=True)
                context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'TAB' and event.value == 'PRESS':
            self._snap_mode = {
                'OFF': 'COARSE',
                'COARSE': 'FINE',
                'FINE': 'OFF',
            }[self._snap_mode]
            self.report({'INFO'}, f"Snap: {self._snap_mode}")
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        # Numeric input during a drag
        if self._drag_active and event.value == 'PRESS':
            # Top-row AND numpad digits. The extraction below pulls
            # the digit straight out of 'NUMPAD_0' (event.type[-1]
            # is '0'), so numpad keys need no separate mapping.
            if event.type in ('ZERO', 'ONE', 'TWO', 'THREE', 'FOUR',
                              'FIVE', 'SIX', 'SEVEN', 'EIGHT', 'NINE',
                              'NUMPAD_0', 'NUMPAD_1', 'NUMPAD_2',
                              'NUMPAD_3', 'NUMPAD_4', 'NUMPAD_5',
                              'NUMPAD_6', 'NUMPAD_7', 'NUMPAD_8',
                              'NUMPAD_9'):
                digit = event.type[-1] if event.type[-1].isdigit() \
                    else {'ZERO': '0', 'ONE': '1', 'TWO': '2',
                          'THREE': '3', 'FOUR': '4', 'FIVE': '5',
                          'SIX': '6', 'SEVEN': '7', 'EIGHT': '8',
                          'NINE': '9'}[event.type]
                self._typed += digit
                self._typing = True
                self._apply_drag(context, event)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in ('PERIOD', 'NUMPAD_PERIOD'):
                self._typed += '.'
                self._typing = True
                return {'RUNNING_MODAL'}
            if event.type in ('SLASH', 'NUMPAD_SLASH'):
                self._typed += '/'
                self._typing = True
                return {'RUNNING_MODAL'}
            if event.type == 'SPACE':
                self._typed += ' '
                self._typing = True
                return {'RUNNING_MODAL'}
            if event.type == 'BACK_SPACE':
                self._typed = self._typed[:-1]
                if not self._typed:
                    self._typing = False
                self._apply_drag(context, event)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}

        if event.type in ('RET', 'NUMPAD_ENTER') and event.value == 'PRESS':
            if self._drag_active:
                self._end_drag(commit=True)
            self._cleanup(context)
            return {'FINISHED'}

        if event.type in ('ESC', 'RIGHTMOUSE') and event.value == 'PRESS':
            if self._drag_active:
                # Cancel just this drag, stay in session
                self._end_drag(commit=False)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if self.ESC_KEEPS_EDITS:
                self._cleanup(context)
                return {'FINISHED'}
            # Otherwise cancel session: roll back everything
            _restore_session(self._session_snapshot)
            self._cleanup(context)
            return {'CANCELLED'}

        # Undo (or any other shortcut) mid-drag would pull the objects
        # out from under the drag. Hold them until the drag ends.
        if (self._drag_active and event.value == 'PRESS'
                and (event.ctrl or event.oskey)):
            return {'RUNNING_MODAL'}

        return {'PASS_THROUGH'}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------
def _bay_only_boundaries(cabinet_obj, layout):
    """Bay-scoped subset of the face-frame boundary set: bay edges
    (widths) and bay top/bottom handles (heights, kick, top offset).
    Mid stiles and mid rails - opening-level boundaries - are left to
    Grab Face Frame."""
    for b in solver.editable_boundaries_v1(cabinet_obj, layout):
        if b['kind'] in ('BAY_EDGE', 'BAY_HANDLE'):
            yield b


def _opening_height_boundaries(cabinet_obj, layout):
    """Opening-height subset of the face-frame boundary set: mid rails
    only (the horizontal H-split boundaries whose drag resizes the two
    adjacent openings' heights). Bay edges / handles live in Grab Bays;
    mid stiles (opening widths) stay in Grab Face Frame."""
    for b in solver.editable_boundaries_v1(cabinet_obj, layout):
        if b['kind'] == 'MID_RAIL':
            yield b


class hb_face_frame_OT_grab_opening(_GrabBaseMixin, bpy.types.Operator):
    """Modal: grab mid rails only - drag vertically to shift height
    between the two adjacent openings."""
    bl_idname = "hb_face_frame.grab_opening"
    bl_label = "Grab Openings"
    bl_description = (
        "Click and drag mid rails to shift height between the two "
        "adjacent openings. Click a lock icon to unlock. Enter to "
        "confirm, Esc to cancel. Selecting and right-clicking keep "
        "working while it is on"
    )
    bl_options = {'REGISTER', 'UNDO'}
    BOUNDARY_COLLECTOR = staticmethod(_opening_height_boundaries)


class hb_face_frame_OT_grab_bay(_GrabBaseMixin, bpy.types.Operator):
    """Modal: grab bay boundaries only - bay edges to redistribute
    width, bay top/bottom handles to change bay heights."""
    bl_idname = "hb_face_frame.grab_bay"
    bl_label = "Grab Bays"
    bl_description = (
        "Click and drag bay edges to redistribute width between bays, "
        "or a bay's top / bottom edge to change its height. Click a "
        "lock icon to unlock. Enter to confirm, Esc to cancel"
    )
    bl_options = {'REGISTER', 'UNDO'}
    BOUNDARY_COLLECTOR = staticmethod(_bay_only_boundaries)


class hb_face_frame_OT_grab_face_frame(_GrabBaseMixin, bpy.types.Operator):
    """Modal: grab face frame internals — bay edges, mid stiles, and
    mid rails — to resize bays and openings."""
    bl_idname = "hb_face_frame.grab_face_frame"
    bl_label = "Grab Face Frame"
    bl_description = (
        "Click and drag face-frame boundaries (bay edges, mid stiles, "
        "mid rails) to resize bays and openings. Click a lock icon to "
        "unlock. Enter to confirm, Esc to cancel"
    )
    bl_options = {'REGISTER', 'UNDO'}
    BOUNDARY_COLLECTOR = staticmethod(solver.editable_boundaries_v1)


class hb_face_frame_OT_grab_cabinet(_GrabBaseMixin, bpy.types.Operator):
    """Modal: grab cabinet-level dims — outer right edge (width), outer
    top edge (height), and bay edges."""
    bl_idname = "hb_face_frame.grab_cabinet"
    bl_label = "Grab Cabinet"
    bl_description = (
        "Click and drag the cabinet's outer edges to resize overall "
        "width / height, or drag bay edges to redistribute width "
        "between bays. Enter to confirm, Esc to cancel"
    )
    bl_options = {'REGISTER', 'UNDO'}
    BOUNDARY_COLLECTOR = staticmethod(solver.editable_boundaries_cabinet)


class hb_face_frame_OT_grab_cabinet_group(_GrabBaseMixin, bpy.types.Operator):
    """Modal: grab boundaries between member cabinets in a cabinet
    group. Drag a boundary to shift width between the two adjacent
    cabinets. Same modal mechanics as Grab Cabinet (snap, type-to-set,
    Esc to cancel, click-to-unlock) — scope is just the active group
    instead of the whole scene.

    Phase A: only inter-cabinet boundaries (CABINET_BOUNDARY). Group
    outer-edge drags with lock_width-aware distribution land in a
    follow-up.
    """
    bl_idname = "hb_face_frame.grab_cabinet_group"
    bl_label = "Grab Cabinet Group"
    bl_description = (
        "Click and drag boundaries between cabinets in the group to "
        "shift width between them. Locked cabinets hold their width. "
        "Enter to confirm, Esc to cancel"
    )
    bl_options = {'REGISTER', 'UNDO'}
    # Group scope is resolved via _collect; BOUNDARY_COLLECTOR is
    # unused in this subclass but the mixin tolerates None.

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and bool(obj.get('IS_CAGE_GROUP'))

    def invoke(self, context, event):
        # Capture the active group up front so _collect doesn't depend
        # on the active object staying selected across modal events.
        self._scope_group = context.active_object
        if (self._scope_group is None
                or not self._scope_group.get('IS_CAGE_GROUP')):
            self.report({'WARNING'}, "Active object isn't a cabinet group")
            return {'CANCELLED'}
        return super().invoke(context, event)

    def _collect(self):
        return _collect_group_boundaries(self._scope_group)


# Which boundaries each selection mode can grab. One grab covers all of
# them: the mode you are already in says what you are working on, so it
# should decide what is draggable too, rather than making the user pick
# a matching grab from a row of four and keep the two in step by hand.
_MODE_COLLECTORS = {
    'Cabinets': solver.editable_boundaries_cabinet,
    'Bays': _bay_only_boundaries,
    'Openings': _opening_height_boundaries,
    'Face Frame': solver.editable_boundaries_v1,
}


def current_mode(scene):
    props = getattr(scene, 'hb_face_frame', None)
    return getattr(props, 'face_frame_selection_mode', None) if props else None


def collector_for_mode(scene):
    """Boundary collector for the scene's current selection mode, or
    None when that mode has nothing to grab."""
    return _MODE_COLLECTORS.get(current_mode(scene))


def mode_is_grabbable(scene):
    return collector_for_mode(scene) is not None


class hb_face_frame_OT_grab(_GrabBaseMixin, bpy.types.Operator):
    """Modal: grab whatever the current selection mode works on.

    Cabinets gives outer edges and bay edges, Bays gives bay
    boundaries, Openings gives mid rails, Face Frame gives rails and
    stiles. Switching selection mode while this is running changes what
    is draggable, because the collector is resolved per collection
    rather than fixed when the operator starts."""
    bl_idname = "hb_face_frame.grab"
    bl_label = "Grab"
    bl_description = (
        "Drag the edges the current selection mode owns: cabinet outer "
        "edges, bay boundaries, opening mid rails, or face frame "
        "members. Switch mode to change what is draggable. Each drag "
        "and unlock is its own undo step. Enter or Esc to finish"
    )
    # No 'UNDO': it pushes one step per edit instead of one at the end.
    bl_options = {'REGISTER'}
    ESC_KEEPS_EDITS = True
    PUSH_UNDO_PER_EDIT = True

    @classmethod
    def poll(cls, context):
        return (mode_is_grabbable(context.scene)
                and _GrabBaseMixin.poll.__func__(cls, context))

    _last_mode = None

    def invoke(self, context, event):
        self._last_mode = current_mode(context.scene)
        return super().invoke(context, event)

    def _over_a_handle(self, context, event):
        """True when the cursor is on something this grab owns -- a
        boundary or a lock icon. Everything else is not ours."""
        if self._pick_boundary(context, event) is not None:
            return True
        targets = self._lock_targets or []
        if not targets:
            return False
        try:
            ui_s = bpy.context.preferences.system.ui_scale
        except AttributeError:
            ui_s = 1.0
        tol2 = (self.LOCK_ICON_HIT_TOL * ui_s) ** 2
        mx, my = event.mouse_region_x, event.mouse_region_y
        return any((mx - t['cx']) ** 2 + (my - t['cy']) ** 2 <= tol2
                   for t in targets)

    def _modal_impl(self, context, event):
        # The boundary list is cached and only refreshed on the events
        # that invalidate it, so a mode change has to say so -- without
        # this the grab keeps offering the previous mode's handles and
        # looks broken until it is toggled off and on again.
        mode = current_mode(context.scene)
        if mode != self._last_mode:
            self._last_mode = mode
            self._boundaries = self._collect()
            self._hover_boundary = None
            if context.area:
                context.area.tag_redraw()

        # Grab is a mode you leave switched on, so it may only claim
        # the events it actually needs. Anything that is not a drag
        # goes straight through: selecting a bay, right-clicking it
        # for its properties, swapping its configuration -- all of
        # that has to keep working while grab is live, or the mode is
        # unusable for anything except dragging.
        if not self._drag_active:
            if event.type == 'RIGHTMOUSE':
                return {'PASS_THROUGH'}
            if (event.type == 'LEFTMOUSE'
                    and event.value in ('PRESS', 'RELEASE')
                    and not self._over_a_handle(context, event)):
                return {'PASS_THROUGH'}

        return super()._modal_impl(context, event)

    def _collect(self):
        scene = bpy.context.scene
        if current_mode(scene) == 'Cabinets':
            return _collect_cabinet_mode(scene)
        collector = collector_for_mode(scene)
        if collector is None:
            return []
        return _collect_boundaries(scene, collector)


# Running grab operators, so undo/redo can reach them. Undo frees every
# object their cached boundary records point at.
_live_grabs = set()


@persistent
def _grabs_undo_pre(scene, *args):
    for op in list(_live_grabs):
        try:
            op._forget_scene_refs()
        except Exception:
            _live_grabs.discard(op)


@persistent
def _grabs_undo_post(scene, *args):
    for op in list(_live_grabs):
        try:
            op._refresh_after_undo()
        except Exception:
            traceback.print_exc()


_UNDO_HANDLERS = (
    (bpy.app.handlers.undo_pre, _grabs_undo_pre),
    (bpy.app.handlers.redo_pre, _grabs_undo_pre),
    (bpy.app.handlers.undo_post, _grabs_undo_post),
    (bpy.app.handlers.redo_post, _grabs_undo_post),
)


classes = (
    hb_face_frame_OT_grab,
    hb_face_frame_OT_grab_opening,
    hb_face_frame_OT_grab_bay,
    hb_face_frame_OT_grab_face_frame,
    hb_face_frame_OT_grab_cabinet,
    hb_face_frame_OT_grab_cabinet_group,
)
_register_classes, _unregister_classes = bpy.utils.register_classes_factory(
    classes)


def register():
    _register_classes()
    for handlers, fn in _UNDO_HANDLERS:
        if fn not in handlers:
            handlers.append(fn)


def unregister():
    for handlers, fn in _UNDO_HANDLERS:
        if fn in handlers:
            handlers.remove(fn)
    _live_grabs.clear()
    _unregister_classes()
