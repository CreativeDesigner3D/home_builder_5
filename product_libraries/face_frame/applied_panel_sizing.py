"""Applied-panel frame sizing.

Pass 1: computes rail and stile widths for an applied panel so it
reads as a visual continuation of the cabinet front. For PANELED with
a 5-piece door style, factors door overlay + door stile/rail widths
into the panel widths so the panel + door together would have looked
like one continuous frame had a door been mounted on the side. For
SLAB doors, no door style, or WORKING_FF / FALSE_FF (where the
"panel" is an applied face frame, not a panel), copies cabinet face
frame widths to the panel directly.

Gated by Face_Frame_Cabinet_Props.panel_frame_auto. When False, the
panel's stored widths stand and this module is a no-op.

Pass 2 (deferred): mirror the parent cabinet's bay-split structure
onto the panel - auto mid rails for horizontal splits, auto mid stile
for wide bays.
"""
import bpy

from ... import hb_types
from ... import hb_utils
from ... import units
from . import island_pair
from . import panel_beside_base
from . import style_options
from . import types_face_frame


def _resolve_door_style(cab_obj):
    """cabinet -> active cabinet style (by STYLE_NAME custom prop)
    -> door style (by name string into scene's door_styles pool).
    Returns the door style PropertyGroup or None if any link is
    missing / empty.
    """
    style_name = cab_obj.get('STYLE_NAME')
    if not style_name:
        return None
    from .props_hb_face_frame import get_style_props
    scene_props = get_style_props()
    cab_style = None
    for cs in scene_props.cabinet_styles:
        if cs.name == style_name:
            cab_style = cs
            break
    if cab_style is None:
        return None
    door_style_name = cab_style.door_style
    if not door_style_name or door_style_name == 'NONE':
        return None
    for ds in scene_props.door_styles:
        if ds.name == door_style_name:
            return ds
    return None


# Root prop, per side, carrying a rear-inset kick's notch for an applied
# END panel: [kick height, depth measured from the panel's back edge].
# Stamped by the cabinet recalc (which has the layout) before the notch
# pass; absent or zero when the end needs no rear cut.
REAR_KICK_NOTCH_KEY = 'HB_REAR_KICK_NOTCH_%s'


def rear_kick_inset_active(cab):
    """True when a straight cabinet's toe kick is recessed at the back
    (Face_Frame_Cabinet_Props.inset_toe_kick_rear): its applied back
    then stops at the kick top instead of covering the band."""
    if (cab.cabinet_type not in ('BASE', 'TALL')
            or getattr(cab, 'corner_type', 'NONE') != 'NONE'):
        return False
    # Bun feet under the back corners recess the back of the kick too,
    # and a cabinet open underneath has no kick at the back to cover.
    from . import solver_face_frame as solver
    if solver.caster_type(cab):
        return True     # on casters: nothing underneath to cover
    if cab.toe_kick_type == 'BUN_FEET':
        if getattr(cab, 'bun_feet_open', False):
            return True
        if {'BACK_LEFT', 'BACK_RIGHT'} & set(solver.bun_foot_corners(cab)):
            return True
    return (getattr(cab, 'inset_toe_kick_rear', 0.0) > 0.0
            and cab.toe_kick_type in ('NOTCH', 'LOOSE', 'LOOSE_FLUSH',
                                      'BUN_FEET'))


def _toe_kick_band(cab, side):
    """Bottom-rail growth needed for Base/Tall cabinets where the
    applied panel spans the full cabinet height (floor to top) and
    the bottom rail has to visually cover the toe-kick band so the
    panel's frame opening doesn't drop into the recess. Uppers and
    PANEL cabinets have no toe kick. A side with an inset toe kick
    holds its panel up at the bay bottom instead (see
    applied_panel_geometry), so there is no kick band to cover.
    """
    if cab.cabinet_type not in ('BASE', 'TALL'):
        return 0.0
    if side == 'LEFT' and cab.inset_toe_kick_left > 0:
        return 0.0
    if side == 'RIGHT' and cab.inset_toe_kick_right > 0:
        return 0.0
    # A rear-inset kick recesses the back, so an applied back stops at the
    # kick top (solver.applied_back_segments) with no band to cover.
    if side == 'BACK' and rear_kick_inset_active(cab):
        return 0.0
    # A floating cabinet's applied back stops at the kick top too
    # (solver.back_floats) unless an end stile runs to the floor.
    if (side == 'BACK' and cab.toe_kick_type == 'FLOATING'
            and not cab.extend_left_stile_to_floor
            and not cab.extend_right_stile_to_floor):
        return 0.0
    return cab.toe_kick_height


def _stile_widths(cab, side):
    """Returns (panel_left_stile, panel_right_stile) for a panel on the
    given side, sourced from the cabinet's same-side face frame stile.

    The panel sits behind the face frame, which extends forward by
    face_frame_thickness. At the corner, the visible "vertical frame"
    is face_frame edge + panel's facing stile - so the panel's facing
    stile is the cabinet stile minus fft, making the visible corner
    width read as the cabinet stile dim. The panel's outer stile (the
    one against the wall) sees no face frame in front of it so takes
    the full cabinet stile width.

    BACK has no face frame on the back to sit behind, so neither stile
    gets the fft deduction. The back panel is rotated pi around Z, so
    its panel-left edge maps to the cabinet's right side and vice
    versa - each end of the back panel mirrors the cabinet stile it
    abuts.
    """
    fft = cab.face_frame_thickness
    if side == 'LEFT':
        return cab.left_stile_width, cab.left_stile_width - fft
    if side == 'RIGHT':
        return cab.right_stile_width - fft, cab.right_stile_width
    # BACK
    return cab.right_stile_width, cab.left_stile_width


def _end_bay_rails(cab_obj, side):
    """(top, bottom) rail widths of the face frame beside a LEFT / RIGHT
    applied panel: the end bay's own rail where it has been set apart
    from the cabinet (unlocked on the bay), else the cabinet's. A bay
    can carry a deeper top rail than the cabinet default (an oversized
    upper top rail), and the panel has to line up with that one."""
    cab = cab_obj.face_frame_cabinet
    top, bottom = cab.top_rail_width, cab.bottom_rail_width
    if side not in ('LEFT', 'RIGHT'):
        return top, bottom
    bays = sorted(
        [c for c in cab_obj.children
         if c.get(types_face_frame.TAG_BAY_CAGE)],
        key=lambda b: b.face_frame_bay.bay_index)
    if not bays:
        return top, bottom
    bay = (bays[0] if side == 'LEFT' else bays[-1]).face_frame_bay
    if getattr(bay, 'unlock_top_rail', False) and not cab.unlock_top_rail:
        top = bay.top_rail_width
    if (getattr(bay, 'unlock_bottom_rail', False)
            and not cab.unlock_bottom_rail):
        bottom = bay.bottom_rail_width
    return top, bottom


def _removed_rail_front_start(cab_obj, side):
    """How far above the bay bottom the lowest front beside a LEFT /
    RIGHT applied panel starts, when the end bay's bottom rail has been
    removed: the opening then runs to the bay bottom, so the front is
    placed by its own bottom overlay and not by a rail. None when the
    rail is there, or when an open / appliance opening at the bottom
    leaves no front to line up with."""
    if side not in ('LEFT', 'RIGHT'):
        return None
    bays = sorted(
        [c for c in cab_obj.children
         if c.get(types_face_frame.TAG_BAY_CAGE)],
        key=lambda b: b.face_frame_bay.bay_index)
    if not bays:
        return None
    index = 0 if side == 'LEFT' else len(bays) - 1
    if not bays[index].face_frame_bay.remove_bottom:
        return None
    from . import solver_face_frame as solver
    layout = solver.FaceFrameLayout(cab_obj)
    if index >= len(layout.bays):
        return None
    leaves = solver.bay_openings(layout, index)['leaves']
    if not leaves:
        return None
    low = min(leaf['cage_z'] for leaf in leaves)
    row = [leaf for leaf in leaves if leaf['cage_z'] - low < 1e-5]
    # The opening at the panel's end of the row.
    row.sort(key=lambda leaf: leaf['cage_x'], reverse=(side == 'RIGHT'))
    opening = bpy.data.objects.get(row[0]['obj_name'])
    if opening is None:
        return None
    op = opening.face_frame_opening
    if op.front_type in solver._NO_OVERLAY_FRONT_TYPES:
        return None
    return -solver.front_overlay(
        row[0], cab_obj.face_frame_cabinet, op, 'bottom')


def _match_cabinet_widths(cab, side, rails=None):
    """Rails match cabinet face frame; stiles come from _stile_widths
    so the facing stile is reduced by face_frame_thickness like the
    5-piece path. Used for WORKING_FF, FALSE_FF, and PANELED with a
    non-5-piece (or absent) door style. Bottom rail extended by the
    toe-kick band for Base/Tall.
    """
    left_stile, right_stile = _stile_widths(cab, side)
    top, bottom = rails or (cab.top_rail_width, cab.bottom_rail_width)
    return {
        'top_rail_width':    top,
        'bottom_rail_width': bottom + _toe_kick_band(cab, side),
        'left_stile_width':  left_stile,
        'right_stile_width': right_stile,
    }


def _match_5_piece_door(cab, door_style, side, rails=None, front_start=None):
    """5-piece PANELED sizing rule.

    Rails: the cabinet's rail is partly covered by door overlay;
    adding the door's own rail width back reconstructs the visible
    rail in panel-only form. Same logic for the bottom rail, plus
    the toe-kick band for Base/Tall.
    ``front_start`` (see _removed_rail_front_start) replaces the
    cabinet-rail part where the front has no bottom rail.

    Stiles: the panel reads as a door leaf on the cabinet side, sized
    from the DOOR style's stile width (cabinet face-frame stiles vary
    per side -- wall / end / refrigerator stiles -- and matching them
    made the paneled end read wider than the doors next to it). The
    panel's front edge stops face_frame_thickness short of the cabinet
    front (the FF edge provides that last 3/4" -- see
    applied_panel_geometry), so the FACING stile deducts fft and the
    visible corner reads as the full door stile: a 3" door stile =
    3/4" FF edge + 2.25" panel stile. The outer (wall-side) stile has
    no FF in front of it and keeps the full door stile width, except on
    a combined island end (see resolve_panel_sizing).
    """
    rail = door_style.rail_width
    cab_top, cab_bottom = rails or (cab.top_rail_width,
                                    cab.bottom_rail_width)
    top_rail = cab_top - cab.default_top_overlay + rail
    if front_start is None:
        front_start = cab_bottom - cab.default_bottom_overlay
    bottom_rail = front_start + rail + _toe_kick_band(cab, side)
    stile = door_style.stile_width
    fft = cab.face_frame_thickness
    if side == 'LEFT':
        left_stile, right_stile = stile, stile - fft
    elif side == 'RIGHT':
        left_stile, right_stile = stile - fft, stile
    else:  # BACK: no face frame at either end (mid-stile rule
        # overrides both in resolve_panel_sizing anyway).
        left_stile = right_stile = stile
    return {
        'top_rail_width':    top_rail,
        'bottom_rail_width': bottom_rail,
        'left_stile_width':  left_stile,
        'right_stile_width': right_stile,
    }


def resolve_panel_sizing(cab_obj, side, panel_condition):
    """Returns the dict of widths to write to the panel, or None when
    auto is off (caller should skip writes).
    """
    cab = cab_obj.face_frame_cabinet
    if not cab.panel_frame_auto:
        return None
    rails = _end_bay_rails(cab_obj, side)
    if panel_condition in ('WORKING_FF', 'FALSE_FF'):
        sizes = _match_cabinet_widths(cab, side, rails)
    else:
        # PANELED: 5-piece door drives the rail formula for all three
        # sides including BACK. SLAB or missing door style falls back to
        # the match-cabinet path.
        door_style = _resolve_door_style(cab_obj)
        if door_style is None or door_style.door_type != '5_PIECE':
            sizes = _match_cabinet_widths(cab, side, rails)
        else:
            sizes = _match_5_piece_door(
                cab, door_style, side, rails,
                _removed_rail_front_start(cab_obj, side))
    # The back panel has no cabinet face frame at its ends to align to,
    # so its left/right stiles match the mid stiles - a uniform stile
    # width reads cleanly across the whole back. LEFT/RIGHT panels keep
    # the corner-aligned widths from _stile_widths.
    if side == 'BACK':
        msw = _mid_stile_width_for_panel(cab_obj, cab, side)
        sizes['left_stile_width'] = msw
        sizes['right_stile_width'] = msw
    else:
        # A combined island end dies into the far run's face frame, so
        # its far stile gives up that thickness like the facing one.
        far_fft = island_pair.far_face_frame(cab_obj, side)
        if far_fft > 0.0:
            outer = f'{side.lower()}_stile_width'
            sizes[outer] = max(0.0, sizes[outer] - far_fft)
        beside = panel_beside_base.plan(cab_obj, side)
        if beside is not None:
            sizes['bottom_rail_width'] = panel_beside_base.bottom_rail(
                beside, sizes['bottom_rail_width'])
    return sizes


def apply_panel_sizing(cab_obj, panel_obj, side, panel_condition):
    """Write computed widths to the panel. Stiles render from
    cabinet-level left/right_stile_width, but rails render from each
    bay's own top/bottom_rail_width - so we mirror the rail values to
    every bay as well. Style assignment uses the same pattern (see
    Face_Frame_Cabinet_Style._apply_face_frame_sizes_to_cabinet_inner).
    Wrapped in suspend_recalc so multiple writes coalesce into one
    panel recalc at exit.
    """
    sizes = resolve_panel_sizing(cab_obj, side, panel_condition)
    if sizes is None:
        return
    panel_props = panel_obj.face_frame_cabinet
    with types_face_frame.suspend_recalc():
        # Respect per-part unlocks: a rail/stile the user unlocked + overrode
        # on the applied panel's own face frame must survive a host-cabinet
        # recalc (which re-runs this auto-size). Locked parts keep following
        # the auto-calc. Mirrors _apply_face_frame_sizes_to_cabinet_inner.
        # Stiles render from the panel cabinet level, rails from each bay,
        # so each write is gated by the unlock flag at its own level.
        if not panel_props.unlock_top_rail:
            panel_props.top_rail_width = sizes['top_rail_width']
        if not panel_props.unlock_bottom_rail:
            panel_props.bottom_rail_width = sizes['bottom_rail_width']
        if not panel_props.unlock_left_stile:
            panel_props.left_stile_width = sizes['left_stile_width']
        if not panel_props.unlock_right_stile:
            panel_props.right_stile_width = sizes['right_stile_width']
        for child in panel_obj.children_recursive:
            if not child.get(types_face_frame.TAG_BAY_CAGE):
                continue
            bay = child.face_frame_bay
            if not bay.unlock_top_rail:
                bay.top_rail_width = sizes['top_rail_width']
            if not bay.unlock_bottom_rail:
                bay.bottom_rail_width = sizes['bottom_rail_width']


# ---------------------------------------------------------------------------
# Toe-kick corner notch on the panel's bottom rail + facing stile
# ---------------------------------------------------------------------------

# Which stile is "facing" (room-side) on a side panel. BACK has no facing
# stile - no notch on back panels.
_FACING_STILE_ROLE = {
    'LEFT':  types_face_frame.PART_ROLE_RIGHT_STILE,
    'RIGHT': types_face_frame.PART_ROLE_LEFT_STILE,
}


def panel_facing_stile_role(side):
    """Role of the panel stile that faces the cabinet front, or
    None for a BACK panel (which has no front-facing stile)."""
    return _FACING_STILE_ROLE.get(side)


def panel_front_stile_to_floor(panel_obj, side):
    """True when the panel's own front stile runs to the floor.

    The kick notch only ever cuts the panel's front-bottom corner, so
    the facing stile is the only one it can free: dropped to the floor
    it stands in the kick recess as a leg instead of being cut back,
    and only the bottom rail behind it stays notched. The flag is the
    panel's own extend_*_stile_to_floor, written by Toggle Stile to
    Floor on that stile."""
    role = _FACING_STILE_ROLE.get(side)
    if role is None:
        return False
    props = getattr(panel_obj, 'face_frame_cabinet', None)
    if props is None:
        return False
    if role == types_face_frame.PART_ROLE_RIGHT_STILE:
        return props.extend_right_stile_to_floor
    return props.extend_left_stile_to_floor

# CPM_CORNERNOTCH Flip X / Flip Y / Flip Z values per side, per part.
# These pick which corner of the part the notch removes. The cabinet
# side panel uses (False, True, False); panel parts have different
# rotations so the right combination has to be determined empirically.
# Starting values match the cabinet side; refine after visual check.
_NOTCH_FLIPS_BOTTOM_RAIL = {
    'LEFT':  (True, False, False),
    'RIGHT': (False, False, False),
}
_NOTCH_FLIPS_FACING_STILE = {
    'LEFT':  (False, True, False),
    'RIGHT': (False, True, False),
}

# Face frame thickness for the panel parts (3/4" standard).
_PANEL_PART_THICKNESS = 0.75 * 0.0254  # meters
# The notch's Route Depth. A cut exactly as deep as the part is thick
# leaves a zero-thickness skin on the drawn members of a profiled
# paneled end, so the notch reads as not cut; overcut to go clean through.
_PANEL_NOTCH_ROUTE_DEPTH = 2.0 * _PANEL_PART_THICKNESS

# Set on paneled-end members drawn as trimmed boxes (see
# props_hb_face_frame.trim_inset_frame_members).
_INSET_FRAME_MEMBER_TAG = 'HB_INSET_FRAME_MEMBER'
# [vertices, faces] of that box; the member's profile strips follow it.
_INSET_FRAME_BOX_KEY = 'HB_INSET_FRAME_BOX'


def _drawn_box(part_obj):
    """(vertices, faces) of a drawn member's box, without the profile
    strips that follow it in the mesh."""
    me = part_obj.data
    box = part_obj.get(_INSET_FRAME_BOX_KEY)
    if box is None:
        return len(me.vertices), len(me.polygons)
    return int(box[0]), int(box[1])


def _drawn_end_overhang(part_obj, at_max):
    """How far a member's drawn mesh runs past its cutpart length at one
    end (the local X max end when at_max, else the X = 0 end). A rail of
    a profiled paneled end reaches into the stile beside it by the
    profile width, and that stile is drawn that much narrower than its
    width setting. 0 for a member drawn from its cutpart."""
    if (not part_obj.get(_INSET_FRAME_MEMBER_TAG) or part_obj.type != 'MESH'
            or not part_obj.data.vertices):
        return 0.0
    try:
        length = float(hb_types.GeoNodeCutpart(part_obj).get_input('Length'))
    except Exception:
        return 0.0
    xs = [v.co.x for v in part_obj.data.vertices[:_drawn_box(part_obj)[0]]]
    return max(0.0, (max(xs) - length) if at_max else -min(xs))


# Bottom rail of a profiled paneled end: [x, height] of the corner its
# drawn box leaves out at its X = 0 end. Read by apply_drawn_end_cut.
_DRAWN_END_CUT_KEY = 'HB_DRAWN_END_CUT'


def apply_drawn_end_cut(rail_obj):
    """Redraw a trimmed bottom rail with its X = 0 end notched as its
    HB_DRAWN_END_CUT says, or as a whole box when it has none. The corner
    notch modifier can't cut that end exactly: it spans the origin +/- X,
    and the drawn end is past the origin."""
    if (not rail_obj.get(_INSET_FRAME_MEMBER_TAG) or rail_obj.type != 'MESH'
            or not rail_obj.data.vertices):
        return
    cut = rail_obj.get(_DRAWN_END_CUT_KEY)
    me = rail_obj.data
    box_v, box_f = _drawn_box(rail_obj)
    if cut is None and box_v == 8:
        return
    box = [tuple(v.co) for v in me.vertices[:box_v]]
    # The profile strips stay as they are.
    strip_v = [tuple(v.co) for v in me.vertices[box_v:]]
    strip_f = [tuple(i - box_v for i in p.vertices)
               for p in me.polygons[box_f:]]
    lo = [min(v[i] for v in box) for i in range(3)]
    hi = [max(v[i] for v in box) for i in range(3)]
    if cut is not None and lo[0] < cut[0] < hi[0] and 0.0 < cut[1] < hi[1]:
        outline = [(cut[0], lo[1]), (hi[0], lo[1]), (hi[0], hi[1]),
                   (lo[0], hi[1]), (lo[0], cut[1]), (cut[0], cut[1])]
    else:
        outline = [(lo[0], lo[1]), (hi[0], lo[1]), (hi[0], hi[1]),
                   (lo[0], hi[1])]
    n = len(outline)
    verts = [(x, y, z) for z in (lo[2], hi[2]) for (x, y) in outline]
    # Split the L's two caps into quads, so they shade and draw flat.
    caps = [(0, 1, 2, 5), (2, 3, 4, 5)] if n == 6 else [(0, 1, 2, 3)]
    faces = [tuple(reversed(c)) for c in caps]
    faces += [tuple(i + n for i in c) for c in caps]
    faces += [(i, (i + 1) % n, (i + 1) % n + n, i + n) for i in range(n)]
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(me)
    if strip_f:
        bm.faces.ensure_lookup_table()
        bmesh.ops.delete(bm, geom=bm.faces[box_f:], context='FACES')
    inward = bm.calc_volume(signed=True) < 0.0
    bm.free()
    if me.users > 1:
        rail_obj.data = me = me.copy()
    me.clear_geometry()
    if inward:
        faces = [f[::-1] for f in faces]
    if _INSET_FRAME_BOX_KEY in rail_obj:
        rail_obj[_INSET_FRAME_BOX_KEY] = [len(verts), len(faces)]
    faces += [tuple(i + len(verts) for i in f) for f in strip_f]
    verts += strip_v
    me.from_pydata(verts, [], faces)
    attr = (me.attributes.get('material_index')
            or me.attributes.new('material_index', 'INT', 'FACE'))
    attr.data.foreach_set('value', [0] * len(faces))
    me.update()


def _set_drawn_end_cut(rail_obj, flips, active, rail_cut, kick):
    """Record and draw the X = 0 end's cut of a bottom rail. Each rail
    has one notch that cuts that end (Flip X off); the other is left to
    the corner notch, which measures the far end exactly."""
    if flips[0]:
        return
    over = _drawn_end_overhang(rail_obj, at_max=False)
    if active and over > 0.0 and -over + _NOTCH_EPS < rail_cut < over:
        rail_obj[_DRAWN_END_CUT_KEY] = [rail_cut, kick]
    elif _DRAWN_END_CUT_KEY in rail_obj:
        del rail_obj[_DRAWN_END_CUT_KEY]
    apply_drawn_end_cut(rail_obj)


def _rail_notch_x(rail_obj, rail_cut, flips):
    """Notch (active, X) for a bottom rail whose cut, measured off its
    cutpart end, is rail_cut. On a profiled paneled end the rail is drawn
    past that end, under a stile drawn narrower by the same amount, so
    the real cut is that much longer. With Flip X on the corner notch
    measures X from the drawn far end, so the cut is exact. With it off
    the notch spans the origin +/- X: a cut at least as long as the
    overhang clears the end, and a shorter one is drawn instead
    (_set_drawn_end_cut)."""
    over = _drawn_end_overhang(rail_obj, at_max=bool(flips[0]))
    cut = rail_cut + over
    if flips[0]:
        return cut > _NOTCH_EPS, cut
    return rail_cut > _NOTCH_EPS, rail_cut

# Mid stile threshold. Panel regions wider than this get an
# auto-generated vertical splitter at their center.
_MID_STILE_WIDTH_THRESHOLD = 21.0 * 0.0254


# ---------------------------------------------------------------------------
# X-Frame End braces
# ---------------------------------------------------------------------------
# 3/4" x 3" solid lumber X applied within the panel frame, held 1/4"
# back of the frame face. Built as one wipe-and-rebuild mesh part
# tagged X_BRACE_TAG; the two bars are plain intersecting prisms (the
# real part half-laps them, which reads identically from outside).
X_BRACE_TAG = 'IS_X_FRAME_BRACE'
_X_BAR_WIDTH = 3.0 * 0.0254
_X_FACE_SETBACK = 0.25 * 0.0254


def _clip_poly_half_plane(poly, p, n):
    """Sutherland-Hodgman step: keep the part of ``poly`` (list of
    (x, z) tuples) on the +``n`` side of the line through ``p``."""
    out = []
    m = len(poly)
    for i in range(m):
        a = poly[i]
        b = poly[(i + 1) % m]
        da = (a[0] - p[0]) * n[0] + (a[1] - p[1]) * n[1]
        db = (b[0] - p[0]) * n[0] + (b[1] - p[1]) * n[1]
        if da >= 0.0:
            out.append(a)
        if (da >= 0.0) != (db >= 0.0):
            t = da / (da - db)
            out.append((a[0] + (b[0] - a[0]) * t,
                        a[1] + (b[1] - a[1]) * t))
    return out


def _diagonal_axis(x0, z0, x1, z1, flip):
    """Start point, unit direction and unit normal of one opening
    diagonal in (x, z); ``flip`` picks the other diagonal. None when
    the opening is degenerate."""
    import math
    if flip:
        a, b = (x0, z1), (x1, z0)
    else:
        a, b = (x0, z0), (x1, z1)
    dx, dz = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dz)
    if length < 1e-6:
        return None
    ux, uz = dx / length, dz / length
    return a, b, (ux, uz), (-uz, ux)


def _diagonal_bar_poly(x0, z0, x1, z1, flip, bar_w):
    """Convex (x, z) polygon of one X bar: a ``bar_w``-wide strip along
    the opening diagonal, clipped to the opening rectangle (so the bar
    ends land as angled cuts against the frame, like the catalog
    drawing). ``flip`` picks the other diagonal."""
    axis = _diagonal_axis(x0, z0, x1, z1, flip)
    if axis is None:
        return []
    a, b, (ux, uz), (nx, nz) = axis
    h = bar_w / 2.0
    # Overshoot the strip past both corners; the rectangle clip owns
    # the end cuts.
    ex, ez = ux * bar_w, uz * bar_w
    poly = [
        (a[0] - ex + nx * h, a[1] - ez + nz * h),
        (b[0] + ex + nx * h, b[1] + ez + nz * h),
        (b[0] + ex - nx * h, b[1] + ez - nz * h),
        (a[0] - ex - nx * h, a[1] - ez - nz * h),
    ]
    for p, n in (((x0, z0), (1.0, 0.0)), ((x1, z0), (-1.0, 0.0)),
                 ((x0, z0), (0.0, 1.0)), ((x0, z1), (0.0, -1.0))):
        poly = _clip_poly_half_plane(poly, p, n)
        if not poly:
            return []
    return poly


def apply_panel_x_frame(cab_obj, panel_obj, side):
    """Build / refresh the X-Frame braces on an applied panel.

    Wipe-and-rebuild on every host recalc (like the split structure):
    the previous brace part is removed, and rebuilt only while the
    panel's ``panel_x_frame`` flag is on -- toggling off cleans up.
    The opening rectangle is analytic (panel dims minus the frame
    widths apply_panel_sizing just wrote), the bar front sits
    _X_FACE_SETBACK behind the frame face and the bar runs back to the
    cabinet side so no gap shows from an angle. The brace takes the
    cabinet style's finish material.
    """
    panel_props = panel_obj.face_frame_cabinet
    for child in list(panel_obj.children):
        if child.get(X_BRACE_TAG):
            mesh = child.data
            bpy.data.objects.remove(child, do_unlink=True)
            if mesh is not None and getattr(mesh, 'users', 0) == 0:
                bpy.data.meshes.remove(mesh)
    if not getattr(panel_props, 'panel_x_frame', False):
        return

    width = panel_props.width
    height = panel_props.height
    depth = panel_props.depth
    x0 = panel_props.left_stile_width
    x1 = width - panel_props.right_stile_width
    top_w, bottom_w = _frame_rail_widths(panel_props)
    z0 = bottom_w
    z1 = height - top_w
    if x1 - x0 < _X_BAR_WIDTH or z1 - z0 < _X_BAR_WIDTH:
        return

    y_front = -depth + _X_FACE_SETBACK
    y_back = 0.0   # against the cabinet side / wall plane
    # One bar runs through; the crossing bar is cut into two segments
    # that butt against it. Two full intersecting prisms would share
    # coplanar front faces where they cross and z-fight in the
    # viewport, reading as an overlap instead of a joint.
    polys = []
    through = _diagonal_bar_poly(x0, z0, x1, z1, False, _X_BAR_WIDTH)
    if len(through) >= 3:
        polys.append(through)
    crossing = _diagonal_bar_poly(x0, z0, x1, z1, True, _X_BAR_WIDTH)
    axis = _diagonal_axis(x0, z0, x1, z1, False)
    if len(crossing) >= 3 and axis is not None and through:
        a, _b, _u, (nx, nz) = axis
        h = _X_BAR_WIDTH / 2.0
        for sign in (1.0, -1.0):
            p = (a[0] + nx * h * sign, a[1] + nz * h * sign)
            seg = _clip_poly_half_plane(crossing, p, (nx * sign, nz * sign))
            if len(seg) >= 3:
                polys.append(seg)
    elif len(crossing) >= 3:
        polys.append(crossing)

    verts, faces = [], []
    for poly in polys:
        base = len(verts)
        count = len(poly)
        verts.extend((px, y_front, pz) for px, pz in poly)
        verts.extend((px, y_back, pz) for px, pz in poly)
        faces.append(tuple(range(base, base + count)))
        faces.append(tuple(reversed(range(base + count, base + 2 * count))))
        for i in range(count):
            j = (i + 1) % count
            faces.append((base + i, base + j,
                          base + count + j, base + count + i))
    if not verts:
        return

    mesh = bpy.data.meshes.new(f"{panel_obj.name}_XBrace")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    # Consistent outward normals regardless of the winding math above.
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()

    obj = hb_utils.new_object(f"{panel_obj.name} X Brace", mesh)
    obj[X_BRACE_TAG] = True
    obj['IS_CABINET_PART'] = True
    obj['MENU_ID'] = 'HOME_BUILDER_MT_face_frame_part_commands'
    obj.parent = panel_obj
    for coll in panel_obj.users_collection:
        coll.objects.link(obj)
    try:
        from ...molding import adapters as _molding_adapters
        mat = _molding_adapters.finish_material(cab_obj)
        if mat is not None:
            mesh.materials.append(mat)
    except Exception:
        pass

# Applied-panel opening count by panel width: one opening up to 20",
# then one extra
# opening (and thus one extra mid stile) at roughly every 18" step,
# capped at 8 openings. Mid-stile count is openings - 1.
_PANEL_OPENING_WIDTH_BREAKS = (
    20.0 * 0.0254,   # <= -> 1 opening
    38.0 * 0.0254,   # <= -> 2
    56.0 * 0.0254,   # <= -> 3
    74.0 * 0.0254,   # <= -> 4
    92.0 * 0.0254,   # <= -> 5
    110.0 * 0.0254,  # <= -> 6
    128.0 * 0.0254,  # <= -> 7
)                    #  > last -> 8


def _panel_opening_qty(width):
    """Number of openings a real-bay applied panel of this width gets
    (per the width ladder above). Mid stiles = result - 1."""
    for i, brk in enumerate(_PANEL_OPENING_WIDTH_BREAKS):
        if width <= brk:
            return i + 1
    return len(_PANEL_OPENING_WIDTH_BREAKS) + 1


def apply_panel_toe_kick_notch(cab_obj, panel_obj, side):
    """Add or refresh a 'Notch Front Bottom' CPM_CORNERNOTCH on the
    panel's bottom rail and facing stile so the panel cleanly clears
    a NOTCH-type toe kick recess. Active only when the parent cabinet
    is BASE/TALL with toe_kick_type == 'NOTCH'; otherwise the modifier
    is left in place (lazily added) but hidden. BACK panels have no
    front to clear and take their own end cuts instead - see
    _apply_back_panel_kick_notches.

    X (depth) differs per part: the facing stile sits at the front of
    the panel and gets the full toe_kick_setback. The bottom rail
    starts BEHIND the facing stile, so its notch only has to remove
    what's left over after the stile took the front portion -
    setback minus the facing stile width.

    Y (height) is the same for both: toe_kick_height.
    """
    if side == 'BACK':
        _apply_back_panel_kick_notches(cab_obj, panel_obj)
        return
    cab = cab_obj.face_frame_cabinet
    # A stile dropped to the floor fills the toe-kick recess on that end, so
    # the panel's parts must NOT be notched there. side LEFT/RIGHT maps to the
    # cabinet's same-side end stile. (toe_kick_type == 'NOTCH' below already
    # excludes FLUSH, where the stile is always to-floor.)
    # Leg products keep their toe kick on the leg_product propgroup (and
    # is_column / only_stile suppress it), not on the cabinet-level
    # toe-kick fields - so the applied-panel notch must follow those,
    # else it stays notched even when the leg's toe kick height is 0.
    is_leg = bool(cab_obj.get('IS_LEG_PRODUCT'))
    if is_leg:
        leg = cab_obj.leg_product
        active = ((not leg.is_column) and (not leg.only_stile)
                  and leg.toe_kick_height > 0.0)
    else:
        stile_to_floor = (cab.extend_left_stile_to_floor if side == 'LEFT'
                          else cab.extend_right_stile_to_floor)
        # A side toe-kick inset holds the panel up at the bay bottom
        # (applied_panel_geometry), so there is no kick recess for the
        # panel's parts to clear on that side.
        side_inset = (cab.inset_toe_kick_left if side == 'LEFT'
                      else cab.inset_toe_kick_right)
        active = (
            cab.cabinet_type in ('BASE', 'TALL')
            and cab.toe_kick_type == 'NOTCH'
            and not stile_to_floor
            and side_inset <= 0
        )
        # Stopped over a base cabinet, the panel never reaches the kick.
        beside = panel_beside_base.heights(cab_obj, side)
        if beside is not None and beside['mode'] == 'FINISHED_SIDE':
            active = False

    facing_role = _FACING_STILE_ROLE.get(side)
    if facing_role is None:
        return

    bottom_rail = None
    facing_stile = None
    for c in panel_obj.children_recursive:
        role = c.get('hb_part_role')
        if role == types_face_frame.PART_ROLE_BOTTOM_RAIL:
            bottom_rail = c
        elif role == facing_role:
            facing_stile = c

    # Facing stile width: read what apply_panel_sizing actually wrote
    # to the panel (door-stile rule for 5-piece PANELED, cabinet-stile
    # rule otherwise, plus any per-part user override) - facing element
    # is the right stile for LEFT panels, the left stile for RIGHT.
    panel_props = panel_obj.face_frame_cabinet
    facing_width = (panel_props.right_stile_width if side == 'LEFT'
                    else panel_props.left_stile_width)
    if is_leg:
        setback = cab_obj.leg_product.toe_kick_setback
        kick = (0.0 if cab_obj.leg_product.is_column
                else cab_obj.leg_product.toe_kick_height)
    else:
        setback = cab.toe_kick_setback
        kick = cab.toe_kick_height
    # The panel's front edge stops face_frame_thickness short of the
    # cabinet front (the FF edge covers that last 3/4" - see
    # applied_panel_geometry), so the STILE's notch measured from the
    # panel's own front is the setback LESS fft: its notch face lands
    # exactly on the kick plane.
    #
    # The BOTTOM RAIL runs BETWEEN the stiles, so it already starts
    # facing_width behind the panel's front edge: its share is whatever
    # is left of that same cut once the facing stile has taken its
    # width, not a fresh cut measured off the panel front. A facing
    # stile at least as wide as the cut - the usual case, a 2 1/4"
    # stile against a 3" setback less a 3/4" frame - puts the rail's
    # front face on the kick plane already and leaves it whole. The
    # finish kick board stands in front of that face, not in a pocket
    # behind it.
    fft = cab.face_frame_thickness
    stile_depth = max(0.0, setback - fft)

    # Axis mapping differs by part because their local rotations
    # differ. Bottom rail: X = depth-into-the-rail, Y = kick height.
    # Facing stile: rotated such that X = kick height, Y = depth - the
    # same notch corner but the part's local X axis points up the
    # stile instead of along the rail.
    # A facing stile set to the floor fills the recess on this end
    # itself, so it keeps its full length and only the rail behind it
    # is notched.
    stile_notched = active and not panel_front_stile_to_floor(
        panel_obj, side)

    parts = []
    if bottom_rail is not None:
        rail_on, rail_x = _rail_notch_x(
            bottom_rail, stile_depth - facing_width,
            _NOTCH_FLIPS_BOTTOM_RAIL[side])
        parts.append((
            bottom_rail,
            _NOTCH_FLIPS_BOTTOM_RAIL[side],
            rail_x,       # X = depth
            kick,         # Y = height
            active and rail_on,
        ))
        _set_drawn_end_cut(bottom_rail, _NOTCH_FLIPS_BOTTOM_RAIL[side],
                           active, stile_depth - facing_width, kick)
    if facing_stile is not None:
        parts.append((
            facing_stile,
            _NOTCH_FLIPS_FACING_STILE[side],
            kick,         # X = height (stile runs vertically)
            stile_depth,  # Y = depth
            stile_notched,
        ))

    for part_obj, flips, x_val, y_val, part_active in parts:
        _ensure_and_drive_notch(part_obj, part_active, x_val, y_val, flips)

    _apply_panel_far_kick_notch(cab_obj, panel_obj, side,
                                bottom_rail, facing_role)


# The far-end notch removes the same corner at the other end of the
# panel, so the rail's cut moves to its other end (Flip X inverted from
# the near table) and the stile's depth is taken the other way along
# the panel (Flip Y inverted). Same caveat as the near-end table: these
# pick a corner and were derived rather than eyeballed.
_FAR_NOTCH_FLIPS_BOTTOM_RAIL = {
    'LEFT':  (False, False, False),
    'RIGHT': (True, False, False),
}
_FAR_NOTCH_FLIPS_END_STILE = (False, False, False)

_FAR_NOTCH_MOD_NAME = 'Notch Rear Bottom'

# A share this small is float noise off two props that cancel - a 2 1/4"
# stile against a 3" setback less a 3/4" frame lands a couple of
# nanometres off zero, not on it. Below this the member is left whole
# rather than carrying a modifier that cuts nothing.
_NOTCH_EPS = 1e-6


def _apply_panel_far_kick_notch(cab_obj, panel_obj, side, bottom_rail,
                                facing_role):
    """Notch the FAR end of a panel that carries a combined island end.

    A combined end runs past the other run's face frame as well as its
    own, so it crosses two toe kicks. The near one is the front notch
    above; this is the other, and it belongs to the far run - its kick
    height and setback, and its gates. That matters most when the two
    runs disagree: this cabinet's own stile carried to the floor turns
    the near notch off, and used to take the far one with it even
    though the far run still had a recess to clear.

    The far end's stile is the one the front notch does not touch, and
    the bottom rail is cut at its other end. Left inactive rather than
    absent so separating an end squares the panel again.
    """
    kick, setback, far_fft = island_pair.far_end_notch(cab_obj, side)
    active = kick > 0.0 and setback > 0.0

    # The panel's far edge stops one face-frame thickness short of the
    # far run's front, the same way its near edge does of this
    # cabinet's, so the stile's share of the setback is that much less.
    stile_depth = max(0.0, setback - far_fft)

    # Otherwise the far end is the cabinet's back, which a rear-inset
    # kick recesses: the same corner, cut to the depth the recalc worked
    # out from this panel's own back edge.
    if not active:
        rear = cab_obj.get(REAR_KICK_NOTCH_KEY % side)
        if rear is not None and len(rear) == 2:
            kick, stile_depth = float(rear[0]), float(rear[1])
            active = kick > 0.0 and stile_depth > _NOTCH_EPS

    far_role = (types_face_frame.PART_ROLE_LEFT_STILE
                if facing_role == types_face_frame.PART_ROLE_RIGHT_STILE
                else types_face_frame.PART_ROLE_RIGHT_STILE)
    far_stile = None
    for c in panel_obj.children_recursive:
        if c.get('hb_part_role') == far_role:
            far_stile = c
            break

    panel_props = panel_obj.face_frame_cabinet
    far_width = (panel_props.left_stile_width
                 if far_role == types_face_frame.PART_ROLE_LEFT_STILE
                 else panel_props.right_stile_width)

    if far_stile is not None:
        _ensure_and_drive_notch(
            far_stile, active,
            kick,          # X = height (stile runs up)
            stile_depth,   # Y = depth along the panel
            _FAR_NOTCH_FLIPS_END_STILE,
            name=_FAR_NOTCH_MOD_NAME, create_if_missing=active)
    if bottom_rail is not None:
        # The rail starts behind the far stile, so it only clears what
        # is left of the cut once that stile took its width - and the
        # cut here is stile_depth, measured from the panel's far edge
        # like the stile's is. The front notch adds a face frame
        # thickness on top of its share so this cabinet's finish kick
        # board can seat in the pocket; the far end takes no such
        # board, so adding it there just cut past the kick.
        # A stile wider than the cut clears the whole recess by itself
        # and the rail is left whole, which is the common case: a panel
        # stile is usually wider than the setback less a frame.
        rail_on, rail_run = _rail_notch_x(
            bottom_rail, stile_depth - far_width,
            _FAR_NOTCH_FLIPS_BOTTOM_RAIL[side])
        _ensure_and_drive_notch(
            bottom_rail, active and rail_on,
            rail_run,      # X = run along the rail
            kick,          # Y = height
            _FAR_NOTCH_FLIPS_BOTTOM_RAIL[side],
            name=_FAR_NOTCH_MOD_NAME,
            create_if_missing=active and rail_on)
        _set_drawn_end_cut(bottom_rail, _FAR_NOTCH_FLIPS_BOTTOM_RAIL[side],
                           active, stile_depth - far_width, kick)


# Back-panel end notches ride their own modifiers so each end can be
# driven independently; the front-facing path only ever needs one cut.
_BACK_NOTCH_MOD_NAME = {
    'LEFT':  'Notch Left Bottom',
    'RIGHT': 'Notch Right Bottom',
}

# The back panel is rotated pi around Z, so its local X = 0 edge sits
# at the cabinet's RIGHT side and its far edge at the cabinet's LEFT
# (see _stile_widths). Flip X picks the end of the part the notch
# removes: False = the local X = 0 end, True = the far end.
_BACK_NOTCH_FLIPS_BOTTOM_RAIL = {
    'LEFT':  (True, False, False),
    'RIGHT': (False, False, False),
}
_BACK_NOTCH_FLIPS_END_STILE = (False, True, False)

# Panel stile role at each cabinet end, and the panel prop holding its
# width - mirrored, since the back panel faces the other way.
_BACK_END_STILE_ROLE = {
    'LEFT':  types_face_frame.PART_ROLE_RIGHT_STILE,
    'RIGHT': types_face_frame.PART_ROLE_LEFT_STILE,
}
_BACK_END_STILE_WIDTH_PROP = {
    'LEFT':  'right_stile_width',
    'RIGHT': 'left_stile_width',
}


def _apply_back_panel_kick_notches(cab_obj, panel_obj):
    """Notch the bottom ends of a finished / paneled BACK so it
    follows an inset toe kick.

    A side toe-kick inset holds that end's kick in from the cabinet
    face, and the panel on that END is held up at the bay bottom so
    the inset kick stays visible beneath it (applied_panel_geometry).
    The back panel runs the full width floor to top, so with nothing
    taken off it drops past the inset kick and reads as a leg standing
    beside it instead of stopping where the kick does. Removing
    (inset x kick height) from each inset end puts the back's bottom
    edge on the kick's own footprint - the same cut the ends get, on
    the axis the back runs along.

    The cut is split between the end stile (taken for its full width)
    and the bottom rail behind it (the rest of the inset), the same
    division the front-facing notch uses. An end whose stile runs to
    the floor fills the recess itself and keeps both parts whole.
    """
    if cab_obj.get('IS_LEG_PRODUCT'):
        return
    cab = cab_obj.face_frame_cabinet
    kick = cab.toe_kick_height
    # A rear-inset kick holds the whole back up at the kick top, so there
    # is no band left at its ends to cut.
    buildable = (cab.cabinet_type in ('BASE', 'TALL')
                 and cab.toe_kick_type != 'FLOATING'
                 and kick > 0.0
                 and not rear_kick_inset_active(cab))

    bottom_rail = None
    stiles = {}
    for c in panel_obj.children_recursive:
        role = c.get('hb_part_role')
        if role == types_face_frame.PART_ROLE_BOTTOM_RAIL:
            bottom_rail = c
        elif role in (types_face_frame.PART_ROLE_LEFT_STILE,
                      types_face_frame.PART_ROLE_RIGHT_STILE):
            stiles[role] = c

    panel_props = panel_obj.face_frame_cabinet
    for end in ('LEFT', 'RIGHT'):
        if end == 'LEFT':
            inset = cab.inset_toe_kick_left
            to_floor = cab.extend_left_stile_to_floor
        else:
            inset = cab.inset_toe_kick_right
            to_floor = cab.extend_right_stile_to_floor
        active = buildable and inset > 0.0 and not to_floor
        stile_width = getattr(panel_props,
                              _BACK_END_STILE_WIDTH_PROP[end], 0.0)
        name = _BACK_NOTCH_MOD_NAME[end]

        stile = stiles.get(_BACK_END_STILE_ROLE[end])
        if stile is not None:
            _ensure_and_drive_notch(
                stile, active,
                kick,                    # X = height (stile runs up)
                stile_width,             # Y = the stile's full width
                _BACK_NOTCH_FLIPS_END_STILE,
                name=name, create_if_missing=active)
        if bottom_rail is not None:
            # The rail starts behind the end stile, so it only clears
            # what is left of the inset once the stile took its width.
            rail_on, rail_run = _rail_notch_x(
                bottom_rail, inset - stile_width,
                _BACK_NOTCH_FLIPS_BOTTOM_RAIL[end])
            _ensure_and_drive_notch(
                bottom_rail, active and rail_on,
                rail_run,                # X = run along the rail
                kick,                    # Y = height
                _BACK_NOTCH_FLIPS_BOTTOM_RAIL[end],
                name=name,
                create_if_missing=active and rail_on)
            _set_drawn_end_cut(
                bottom_rail, _BACK_NOTCH_FLIPS_BOTTOM_RAIL[end],
                active, inset - stile_width, kick)


def _ensure_and_drive_notch(part_obj, active, x_val, y_val, flips,
                            name='Notch Front Bottom',
                            create_if_missing=True):
    """Lazily add the named corner notch on part_obj, then refresh ALL
    inputs (including Flip X/Y/Z) and toggle visibility every recalc.
    Caller pre-computes x_val (depth) and y_val (height) since they
    differ per part.

    create_if_missing=False leaves a part alone when it has never
    carried this notch and does not need one now - used by the back
    panel, whose end notches are the exception rather than the rule.
    """
    mod = part_obj.modifiers.get(name)
    if mod is None:
        if not create_if_missing:
            return
        wrapper = hb_types.GeoNodeCutpart(part_obj)
        cpm = wrapper.add_part_modifier('CPM_CORNERNOTCH', name)
        mod = cpm.mod
    if mod.node_group is None:
        return
    if not active:
        x_val = y_val = 0.0
        route = 0.0
    else:
        route = _PANEL_NOTCH_ROUTE_DEPTH
    ng = mod.node_group
    for input_name, value in (
        ('X', x_val),
        ('Y', y_val),
        ('Route Depth', route),
        ('Flip X', flips[0]),
        ('Flip Y', flips[1]),
        ('Flip Z', flips[2]),
    ):
        node_input = ng.interface.items_tree.get(input_name)
        if node_input is not None:
            hb_utils.set_gn_input(mod, node_input.identifier, value)
    mod.show_viewport = active
    mod.show_render = active



# ---------------------------------------------------------------------------
# Pass 2: panel split structure (mid rails + mid stiles)
# ---------------------------------------------------------------------------

def _strip_panel_carcass_parts(panel_obj):
    """Remove any MID_DIVISION / PARTITION_SKIN parts from a panel root.
    Panels carry no carcass, so these are always spurious - left over
    from older builds where insert_bay seeded them onto the panel."""
    stale = (types_face_frame.PART_ROLE_MID_DIVISION,
             types_face_frame.PART_ROLE_PARTITION_SKIN)
    for child in list(panel_obj.children):
        if child.get('hb_part_role') in stale:
            mesh = child.data
            bpy.data.objects.remove(child, do_unlink=True)
            if mesh is not None and getattr(mesh, 'users', 0) == 0:
                bpy.data.meshes.remove(mesh)


# Default opening front per finished-end condition. PANELED reads as a
# quiet panel; FALSE_FF carries fixed decorative fronts ("non-working
# fronts"); WORKING_FF carries real doors. Per-opening overrides made
# through the standard opening UI are preserved across recalcs while
# the condition is unchanged (see the preserve/reapply pass below).
_CONDITION_FRONT_TYPE = {
    'PANELED':    'INSET_PANEL',
    'FALSE_FF':   'FALSE_FRONT',
    'WORKING_FF': 'DOOR',
}

# Per-opening settings carried across the wipe-and-rebuild alongside the
# front type: door hinging and pull choices made through the opening UI
# (Double doors with No Pull must not come back as a single right-hinged
# door with a pull on the next host recalc). front_type goes first.
_PRESERVED_OPENING_PROPS = (
    'front_type', 'inset_panel_type', 'hinge_side', 'door_mechanism',
    'bifold_fold_side', 'bifold_pull', 'door_look_divisions', 'door_look_direction', 'door_look_top_height',
    'is_tilt_out', 'pull_override',
    'pull_override_category', 'false_front_pull', 'pull_location_override',
    'pull_location_distance', 'hardware_kind', 'hardware_manufacturer', 'hardware_sku',
    'hardware_description', 'hardware_drilling',
)
# The door / drawer front style assigned to an opening's own front.
_PRESERVED_OPENING_KEYS = ('hb_front_door_style', 'hb_front_drawer_style')


def apply_panel_split_structure(cab_obj, panel_obj, side,
                                condition='PANELED'):
    """Build the panel's internal opening tree.

    Decisions:
      1. Mid rail: only if the source bay (bay 0 for LEFT, last for
         RIGHT, none for BACK) has a door-over-door H-split. Width
         per the standard formula: 2*door_rail + bay_mid_rail -
         (top_overlay + bottom_overlay). Z-position locked to match
         the cabinet's mid rail in absolute cabinet space.
      2. Mid stile, NO mid rails: a panel >= 21" wide builds as TWO
         REAL BAYS -- the mid stile is a true bay divider, so the
         cabinet prompts read "2 bays" and per-bay editing works.
         (Was an in-bay V-split historically; converted by request.
         Existing single-bay panels migrate on their next recalc.)
      3. Mid stile, WITH mid rails (rail-matched LEFT / RIGHT
         panels): unchanged -- one bay, full-width H-split rail(s),
         and any leaf region >= 21" wide gets a centered in-bay
         V-split, each region checked independently. A bay divider
         runs full height and would cut the matched rail, so the
         rail look stays split-tree based.

    Bay quantity is reconciled in place (insert_bay / delete_bay), so
    a panel flips structure cleanly when a rail appears or disappears
    on the source cabinet. Trees are wipe-and-rebuild on every call;
    openings default their front to the condition's entry in
    _CONDITION_FRONT_TYPE, and per-opening front overrides are
    captured before the wipe and reapplied after (same condition
    only), so rebuilding stays idempotent.

    Gated by cab.panel_frame_auto.
    """
    if not cab_obj.face_frame_cabinet.panel_frame_auto:
        return
    panel_bay_obj = _find_panel_bay(panel_obj)
    if panel_bay_obj is None:
        return

    # Self-heal: panels have no carcass, so MID_DIVISION / PARTITION_SKIN
    # parts are always spurious. insert_bay historically seeded them onto
    # applied panels; strip any so panels built before the
    # _create_mid_parts_at guard converge to a clean state on recalc.
    _strip_panel_carcass_parts(panel_obj)

    panel_props = panel_obj.face_frame_cabinet
    # Manual mode: the user has pinned this panel's openings - via insert /
    # delete bay or an Opening-mode H / V split (both flip panel_split_auto
    # off). Leave the whole opening tree untouched so those edits survive
    # the host recalc; only the carcass-part strip above runs. Frame widths
    # still flow through apply_panel_sizing, gated separately by
    # panel_frame_auto.
    if not panel_props.panel_split_auto:
        return

    rails = _detect_panel_mid_rails(cab_obj, side, panel_bay_obj)
    # Explicit row override: N stacked rows with mid rails between,
    # replacing the cabinet's rail-matched rows. Row heights come from
    # the panel's per-row list (bottom-up; the top row absorbs the
    # remainder), so drafters can lay out wainscot-style ends that
    # differ from the cabinet's own splits.
    rows_override = getattr(panel_props, 'panel_horizontal_rows', 0)
    # Beside a base cabinet the end can be built another way, which sets
    # the rail at the base cabinet's top and what is under it.
    beside = (panel_beside_base.plan(cab_obj, side)
              if side in ('LEFT', 'RIGHT') else None)
    if beside is not None and beside['mode'] != 'FINISHED_SIDE':
        rows_override = 0
    if rows_override > 0:
        rails = _manual_row_rails(panel_props, rows_override)
    elif beside is not None:
        rails = panel_beside_base.fit_rails(
            beside, rails, _panel_bay_z(cab_obj, panel_bay_obj))
    wide = panel_props.width >= _MID_STILE_WIDTH_THRESHOLD
    # Openings scale with width when the panel splits into real bays
    # (no rail-matched H-split in play); see the width ladder above.
    n_open = _panel_opening_qty(panel_props.width)
    # Explicit user override of the vertical-division count (the
    # ladder's count couldn't be changed before - removing the mid
    # stile never merged the columns back). 0 = automatic. On a
    # rail-matched panel the columns are in-bay V-splits, which build
    # a single centered stile - so >2 clamps to 2 there (desired_qty
    # stays 1; add_mid_stile below carries the choice).
    override = getattr(panel_props, 'panel_vertical_bays', 0)
    if override > 0:
        n_open = override
        wide = override > 1
    # X-Frame End: one open frame -- no rail-matched H-splits and no
    # width-ladder columns. The X braces themselves are separate parts
    # built by apply_panel_x_frame after this pass.
    if getattr(panel_props, 'panel_x_frame', False):
        rails = []
        n_open = 1
        wide = False

    # Default front per condition; per-opening overrides survive a
    # same-condition rebuild (captured before the wipe, reapplied
    # after). Keyed by (bay_index, opening_index) - opening_index is
    # only unique within one bay's tree. A condition flip re-defaults
    # everything. The inset panel texture (Beadboard / Shiplap /
    # V-Groove) rides along: picking it in Opening mode fires this
    # very rebuild, which used to hand back a plain panel unless Auto
    # Openings was off (portal #0a4d7148).
    default_front = _CONDITION_FRONT_TYPE.get(condition, 'INSET_PANEL')
    prev_condition = panel_obj.get(
        types_face_frame.TAG_APPLIED_PANEL_CONDITION)
    preserved_fronts = {}
    if prev_condition == condition:
        for c in panel_obj.children_recursive:
            if (c.get(types_face_frame.TAG_OPENING_CAGE)
                    and not c.get(panel_beside_base.LOWER_OPENING_TAG)):
                op = c.face_frame_opening
                preserved_fronts[_opening_key(c)] = {
                    name: getattr(op, name)
                    for name in _PRESERVED_OPENING_PROPS}
                preserved_fronts[_opening_key(c)].update(
                    (key, c[key]) for key in _PRESERVED_OPENING_KEYS
                    if key in c)
    panel_obj[types_face_frame.TAG_APPLIED_PANEL_CONDITION] = condition

    # Bay quantity: real-bay mid stile only when no rails are in play.
    # insert_bay / delete_bay manage their own recalc guards and were
    # built to run on a live cabinet -- call them OUTSIDE the suspend
    # block. insert_bay clones the anchor bay's tree, which is fine:
    # every bay tree is wiped + rebuilt below.
    desired_qty = n_open if not rails else 1
    bays = _sorted_panel_bays(panel_obj)
    pcab = types_face_frame._wrap_cabinet(panel_obj)
    while len(bays) < desired_qty:
        pcab.insert_bay(len(bays) - 1, 'AFTER')
        bays = _sorted_panel_bays(panel_obj)
    while len(bays) > desired_qty:
        pcab.delete_bay(len(bays) - 1)
        bays = _sorted_panel_bays(panel_obj)

    add_mid_stile = wide and desired_qty == 1

    # All mutation inside suspend_recalc so intermediate prop writes
    # don't trigger panel recalcs that would run the size redistributor
    # against a half-built tree and overwrite locked sizes with
    # share-of-remainder values. One panel recalc fires at exit.
    with types_face_frame.suspend_recalc():
        # The bay divider renders at the panel's own mid_stile_widths;
        # match it to the door-style stile so a real-bay stile prints
        # at the same width the in-bay V-split used. A user-unlocked
        # entry (Set Width on the stile) holds its value, mirroring
        # apply_panel_sizing's unlock_* gating. The panel-level mid
        # stile override sets the stiles independent of the rails.
        stile_w = _mid_stile_width_for_panel(
            cab_obj, cab_obj.face_frame_cabinet, side)
        if getattr(panel_props, 'panel_mid_stile_override', False):
            stile_w = panel_props.panel_mid_stile_width
        for entry in panel_props.mid_stile_widths:
            if not entry.unlock:
                entry.width = stile_w

        # Manual rows: write the computed auto-equal heights (and the
        # default rail widths) back so the dialog displays the
        # calculated values next to the override checkboxes.
        if rows_override > 0:
            default_rail = panel_props.panel_row_rail_width
            for e, v in zip(panel_props.panel_row_heights,
                            _manual_row_heights(panel_props,
                                                rows_override)):
                if not e.override and abs(e.height - v) > 1e-6:
                    e.height = v
                if (not e.rail_override
                        and abs(e.rail_width - default_rail) > 1e-6):
                    e.rail_width = default_rail

        # Column widths: sync the list to the built column count, then
        # auto-equal / override exactly like the rows. Real-bay columns
        # apply through the bay widths (the redistributor honors the
        # locks); the in-bay V-split case sizes its first opening below.
        n_cols = desired_qty if desired_qty > 1 else (
            2 if add_mid_stile else 1)
        col_entries = panel_props.panel_col_widths
        while len(col_entries) < n_cols:
            col_entries.add()
        while len(col_entries) > n_cols:
            col_entries.remove(len(col_entries) - 1)
        vsplit_first_size = None
        if n_cols > 1:
            eff_cols = _manual_col_widths(panel_props, n_cols, stile_w)
            for e, v in zip(col_entries, eff_cols):
                if not e.override and abs(e.width - v) > 1e-6:
                    e.width = v
            if desired_qty > 1:
                for bay_obj, e in zip(bays, col_entries):
                    bp = bay_obj.face_frame_bay
                    if e.override:
                        if not bp.unlock_width:
                            bp.unlock_width = True
                        if abs(bp.width - e.width) > 1e-6:
                            with types_face_frame.bay_anchors_off():
                                bp.width = e.width
                    elif bp.unlock_width:
                        bp.unlock_width = False
            elif add_mid_stile and any(e.override for e in col_entries):
                # Two V-split columns: sizing the first opening fixes
                # both (the second takes the remainder).
                vsplit_first_size = eff_cols[0]

        for bay_obj in bays:
            _wipe_bay_tree(bay_obj)
            if not rails and not add_mid_stile:
                _create_opening_under(bay_obj, child_index=0,
                                      opening_index=0,
                                      front_type=default_front)
                continue
            _build_panel_tree(
                bay_obj, rails, add_mid_stile, cab_obj, side,
                front_type=default_front, mid_stile_w=stile_w,
                vsplit_first_size=vsplit_first_size,
            )

        # Reapply per-opening overrides (same-condition rebuild
        # only; keys are stable while the structure is unchanged).
        if preserved_fronts:
            for c in panel_obj.children_recursive:
                if (not c.get(types_face_frame.TAG_OPENING_CAGE)
                        or c.get(panel_beside_base.LOWER_OPENING_TAG)):
                    continue
                op = c.face_frame_opening
                prev = preserved_fronts.get(_opening_key(c))
                if not prev:
                    continue
                for name in _PRESERVED_OPENING_PROPS:
                    val = prev[name]
                    if val != getattr(op, name):
                        setattr(op, name, val)
                for key in _PRESERVED_OPENING_KEYS:
                    if key in prev:
                        c[key] = prev[key]


def _opening_key(opening_obj):
    """Stable identity for an opening across a same-structure rebuild:
    (owning bay index, opening_index). opening_index alone collides -
    each bay's tree numbers its openings from 0."""
    bay_index = -1
    node = opening_obj.parent
    while node is not None:
        if node.get(types_face_frame.TAG_BAY_CAGE):
            bay_index = node.face_frame_bay.bay_index
            break
        node = node.parent
    return (bay_index, opening_obj.face_frame_opening.opening_index)


def _sorted_panel_bays(panel_obj):
    """The panel's bay cages in bay-index order."""
    return sorted(
        [c for c in panel_obj.children
         if c.get(types_face_frame.TAG_BAY_CAGE)],
        key=lambda b: b.face_frame_bay.bay_index,
    )


def _find_panel_bay(panel_obj):
    for c in panel_obj.children:
        if c.get(types_face_frame.TAG_BAY_CAGE):
            return c
    return None


def _bay_top_child(bay_obj):
    """The single top-level opening or split node under the bay."""
    kids = [c for c in bay_obj.children
            if (c.get(types_face_frame.TAG_OPENING_CAGE)
                or c.get(types_face_frame.TAG_SPLIT_NODE))]
    return kids[0] if len(kids) == 1 else None


def _manual_rail_widths(panel_props, rows):
    """Per-rail widths for an explicit row count, bottom-up: entry i's
    rail sits ABOVE row i (rows 0..N-2). Rails without the override
    follow the panel's default mid rail width."""
    default_w = panel_props.panel_row_rail_width
    entries = panel_props.panel_row_heights
    out = []
    for i in range(rows - 1):
        e = entries[i] if i < len(entries) else None
        if e is not None and e.rail_override:
            out.append(max(e.rail_width, units.inch(0.5)))
        else:
            out.append(default_w)
    return out


def _frame_rail_widths(panel_props):
    """(top, bottom) rail widths the panel's frame is actually built
    with. Rails render from the bay's own widths, which a user can
    unlock and change apart from the panel-level values, so the rows
    must be measured against those or the leftover lands in the
    top row."""
    panel_obj = panel_props.id_data
    bays = _sorted_panel_bays(panel_obj) if panel_obj else []
    if bays:
        bay = bays[0].face_frame_bay
        return bay.top_rail_width, bay.bottom_rail_width
    return panel_props.top_rail_width, panel_props.bottom_rail_width


def _manual_row_heights(panel_props, rows):
    """Effective bottom-up row opening heights for an explicit row
    count: rows flagged override hold their typed height, the rest
    share the remaining frame opening equally (auto-calculated)."""
    min_h = units.inch(1.0)
    top_w, bottom_w = _frame_rail_widths(panel_props)
    open_h = (panel_props.height - top_w - bottom_w
              - sum(_manual_rail_widths(panel_props, rows)))
    entries = panel_props.panel_row_heights
    fixed = 0.0
    n_auto = 0
    vals = []
    for i in range(rows):
        e = entries[i] if i < len(entries) else None
        if e is not None and e.override:
            v = max(e.height, min_h)
            vals.append(v)
            fixed += v
        else:
            vals.append(None)
            n_auto += 1
    share = max((open_h - fixed) / n_auto, min_h) if n_auto else min_h
    return [share if v is None else v for v in vals]


def _manual_col_widths(panel_props, n_cols, stile_w):
    """Effective left-to-right column opening widths, same
    auto/override model as the row heights."""
    min_w = units.inch(1.0)
    open_w = (panel_props.width - panel_props.left_stile_width
              - panel_props.right_stile_width - (n_cols - 1) * stile_w)
    entries = panel_props.panel_col_widths
    fixed = 0.0
    n_auto = 0
    vals = []
    for i in range(n_cols):
        e = entries[i] if i < len(entries) else None
        if e is not None and e.override:
            v = max(e.width, min_w)
            vals.append(v)
            fixed += v
        else:
            vals.append(None)
            n_auto += 1
    share = max((open_w - fixed) / n_auto, min_w) if n_auto else min_w
    return [share if v is None else v for v in vals]


def _manual_row_rails(panel_props, rows):
    """Synthesized mid-rail entries for an explicit row count, in the
    same {'z_bottom', 'splitter_width'} shape _detect_panel_mid_rails
    produces (panel-bay-local Z, sorted top to bottom). Rows are
    measured bottom-up as opening heights; the topmost region closes
    the frame so its rail entry is implicit."""
    rail_ws = _manual_rail_widths(panel_props, rows)
    heights = _manual_row_heights(panel_props, rows)
    rails = []
    z = 0.0
    for h, rail_w in zip(heights[:-1], rail_ws):
        z += h
        rails.append({'z_bottom': z, 'splitter_width': rail_w})
        z += rail_w
    rails.sort(key=lambda r: r['z_bottom'], reverse=True)
    return rails


def _panel_bay_z(cab_obj, panel_bay_obj):
    """Z of the panel's bay bottom in the host cabinet's frame: the
    bay's own offset plus the applied panel root's, which is not 0 when
    the panel starts above the floor (side kick inset) or below the
    box (an upper's face frame dropped past the cabinet bottom). A
    standalone panel is its own host, so only the bay offset counts."""
    z = panel_bay_obj.location.z
    cur = panel_bay_obj.parent
    while cur is not None and cur is not cab_obj:
        if cur.get(types_face_frame.TAG_APPLIED_PANEL_SIDE):
            if cur.parent is cab_obj:
                z += cur.location.z
            break
        cur = cur.parent
    return z


def _detect_panel_mid_rails(cab_obj, side, panel_bay_obj):
    """Walk the source side's face frame and return a list of panel
    mid rails to render, sorted top to bottom by Z (descending).

    Each entry: {'z_bottom': panel-bay-local Z of the rail's bottom
    edge, 'splitter_width': the rail's height}.

    Two categories of mid rails are detected:
      1. Cabinet-level rail between two DOOR-front openings stacked
         vertically in the source bay (door-over-door split). Width
         per the standard formula = 2*door_rail + bay_mid_rail - 2*overlay,
         because the visible band combines both doors' rails plus the
         exposed portion of the cabinet's bay mid rail.
      2. Per-door mid rails - any door whose 5-piece style has
         Add Mid Rail set (manually or auto-added because front_length
         > 45.5"). Width = the door style's mid rail width.

    BACK panels: no per-door rails (no door-side correspondence). The
    cabinet-level case requires a stacked split in a bay, which BACK
    panels don't mirror.
    """
    if side == 'BACK':
        return []
    cab_bays = sorted(
        [c for c in cab_obj.children if c.get(types_face_frame.TAG_BAY_CAGE)],
        key=lambda b: b.face_frame_bay.bay_index,
    )
    if not cab_bays:
        return []
    source_bay_obj = cab_bays[0] if side == 'LEFT' else cab_bays[-1]

    rails = []
    cab_rail = _detect_cabinet_level_mid_rail(
        cab_obj, source_bay_obj, panel_bay_obj
    )
    if cab_rail is not None:
        rails.append(cab_rail)

    rails.extend(_detect_door_mid_rails(
        cab_obj, source_bay_obj, panel_bay_obj
    ))

    # Sort top to bottom (descending Z).
    rails.sort(key=lambda r: r['z_bottom'], reverse=True)
    return rails


def _detect_cabinet_level_mid_rail(cab_obj, source_bay_obj, panel_bay_obj):
    """The bay's top-level H-split between two DOOR fronts gives a
    cabinet-level mid rail; so does doors over an appliance opening
    (a refrigerator cabinet), where the rail lines up with the doors'
    bottom rail over the opening's top rail. Returns None if the bay
    isn't shaped that way.
    """
    top = _bay_top_child(source_bay_obj)
    if top is None or not top.get(types_face_frame.TAG_SPLIT_NODE):
        return None
    split = top.face_frame_split
    if split.axis != 'H':
        return None
    kids = [c for c in top.children
            if c.get(types_face_frame.TAG_OPENING_CAGE)]
    if len(kids) != 2:
        return None
    kids.sort(key=lambda c: c.get('hb_split_child_index', 0))
    fronts = [c.face_frame_opening.front_type for c in kids]
    over_appliance = fronts == ['DOOR', 'APPLIANCE']
    if not (over_appliance or fronts == ['DOOR', 'DOOR']):
        return None

    # Source mid rail bottom Z, cabinet-local. Parent-chain sum reads
    # the values just written by the cabinet's recalc dispatch (which
    # ran before _reconcile_applied_panels); matrix_world here would
    # be stale until the next depsgraph evaluation.
    source_mid_rail_z = _find_source_mid_rail_z(top, cab_obj)
    if source_mid_rail_z is None:
        source_mid_rail_z = (
            source_bay_obj.location.z
            + kids[-1].face_frame_opening.size
        )

    cab = cab_obj.face_frame_cabinet
    door_rail = _door_rail_width(cab_obj)

    if over_appliance:
        # No door below: the opening's top rail shows full height, and
        # the band runs from its bottom edge to the top of the doors'
        # bottom rail.
        return {
            'z_bottom': max(0.0, source_mid_rail_z - _panel_bay_z(cab_obj, panel_bay_obj)),
            'splitter_width': max(
                0.0, split.splitter_width + door_rail
                - cab.default_bottom_overlay),
        }

    # Panel rail aligns with the visible band the door layout produces:
    # cabinet mid rail bottom + top_overlay (where bottom door's top
    # rail sits) - door_rail (so the panel rail's bottom edge matches
    # the door's bottom rail top edge). Collapses to mid_rail + overlay
    # for SLAB doors (door_rail = 0).
    panel_z_cab_local = (
        source_mid_rail_z
        + cab.default_top_overlay
        - door_rail
    )
    panel_z_bay_local = panel_z_cab_local - _panel_bay_z(cab_obj, panel_bay_obj)

    splitter_width = (
        2 * door_rail
        + split.splitter_width
        - cab.default_top_overlay
        - cab.default_bottom_overlay
    )

    return {
        'z_bottom': max(0.0, panel_z_bay_local),
        'splitter_width': max(0.0, splitter_width),
    }


_AUTO_MID_RAIL_DOOR_HEIGHT = (45.5 + 1.0 / 64.0) * 0.0254  # door length above which 5-piece auto-adds a mid rail


def _detect_door_mid_rails(cab_obj, source_bay_obj, panel_bay_obj):
    """Derive door mid rails from each rendered DOOR's Length (off
    the GeoNodeCutpart modifier, which _update_fronts_in_opening
    sets during the same recalc, BEFORE _reconcile_applied_panels)
    combined with the cabinet's door style settings.

    Avoided two earlier approaches that fail during a cabinet recalc:
      - reading CPM_5PIECEDOOR inputs on the door: the style modifier
        propagates AFTER the panel reconcile, so it isn't there yet.
      - computing door height from the cage's Dim Z: the cage extends
        beyond the FF opening by perimeter reveals, which vary per
        opening; the math compounds errors.

    Mirrored doors (Left/Right halves of a divided opening) share a
    Z; dedupe so a single mid rail spawns.
    """
    door_style = _resolve_door_style(cab_obj)
    if door_style is None or door_style.door_type != '5_PIECE':
        return []
    mid_rail_width = door_style.mid_rail_width
    if mid_rail_width <= 0:
        return []
    # Series that never auto-add a rail on a tall door: the panel has to
    # match its neighbouring doors, so it doesn't derive one either.
    auto_allowed = style_options.auto_mid_rail_allowed(
        door_style.front_series, door_style.front_panel)

    found = {}  # rounded z_cab key -> rail dict
    for door_obj in source_bay_obj.children_recursive:
        if door_obj.get('hb_part_role') != 'DOOR':
            continue

        length = _read_cutpart_length(door_obj)
        if length is None or length <= 0:
            continue

        # A frame set on the door itself (Set Door Frame) places its own
        # mid rails, or none.
        own = _locked_door_mid_rails(door_obj, door_style, length)
        if own is not None:
            bottom = _z_in_cabinet(door_obj, cab_obj)
            for z, height in own:
                rail_z = bottom + z
                found.setdefault(round(rail_z, 5), {
                    'z_bottom': max(0.0, rail_z - _panel_bay_z(
                        cab_obj, panel_bay_obj)),
                    'splitter_width': height,
                })
            continue

        auto = auto_allowed and length > _AUTO_MID_RAIL_DOOR_HEIGHT
        if not (auto or door_style.add_mid_rail):
            continue

        # Auto-added mid rails are always centered; manual rails honor
        # the style's center_mid_rail toggle.
        if auto or door_style.center_mid_rail:
            rail_center_in_door = length / 2.0
        else:
            rail_center_in_door = door_style.mid_rail_location

        # Door bottom Z in cab-local coords - parent-chain walk
        # (door's local origin sits at its bottom edge).
        door_bottom_cab = _z_in_cabinet(door_obj, cab_obj)
        rail_bottom_cab = (
            door_bottom_cab + rail_center_in_door - mid_rail_width / 2.0
        )

        key = round(rail_bottom_cab, 5)
        if key in found:
            continue
        z_bay_local = rail_bottom_cab - _panel_bay_z(cab_obj, panel_bay_obj)
        found[key] = {
            'z_bottom': max(0.0, z_bay_local),
            'splitter_width': mid_rail_width,
        }
    return list(found.values())


def _z_in_cabinet(obj, cab_obj):
    """obj's origin height in the cabinet, summed up the parent chain."""
    z = 0.0
    while obj is not None and obj is not cab_obj:
        z += obj.location.z
        obj = obj.parent
    return z


def _locked_door_mid_rails(door_obj, door_style, length):
    """[(bottom from the door's bottom edge, height)] of the mid rails a
    door carries by its own locked frame, or None when it follows its
    style."""
    from ..common import door_builder
    from .props_hb_face_frame import _front_frame_store
    store = _front_frame_store(door_obj)
    if not store.get('HB_FRAME_FRAME_LOCKED'):
        return None
    part = hb_types.GeoNodeCutpart(door_obj)
    try:
        width = part.get_input('Width')
        thickness = part.get_input('Thickness')
    except Exception:
        return None
    plan = door_style.front_build_plan(width, length, thickness,
                                       frame_store=store,
                                       front_stamps=door_obj)
    if plan['too_small']:
        return []
    return [(p['z'][0] * length + p['z'][1], p['h'][0] * length + p['h'][1])
            for p in door_builder.door_layout(plan['info'])
            if p['key'] == 'mid_rail']


def _read_cutpart_length(door_obj):
    """Return the door's Length input from its GeoNodeCutpart modifier
    (door height). None if not present.
    """
    for m in door_obj.modifiers:
        if m.type != 'NODES' or m.node_group is None:
            continue
        if m.node_group.name != 'GeoNodeCutpart':
            continue
        it = m.node_group.interface.items_tree.get('Length')
        if it is None:
            return None
        try:
            return hb_utils.get_gn_input(m, it.identifier)
        except Exception:
            return None
    return None


def _door_rail_width(cab_obj):
    door_style = _resolve_door_style(cab_obj)
    if door_style is not None and door_style.door_type == '5_PIECE':
        return door_style.rail_width
    return 0.0


def _find_source_mid_rail_z(split_node_obj, cab_obj):
    """Find the rendered BAY_MID_RAIL part for split_node_obj and
    return its Z in cabinet-local coords (= rail's bottom edge per
    _create_bay_mid_rail's contract). Returns None when no such part
    exists.

    Walks the parent chain summing local Z rather than reading
    matrix_world. The cabinet recalc positions parts via direct
    obj.location writes; matrix_world doesn't reflect those until the
    next depsgraph evaluation, so during the same recalc pass it
    returns stale (often zero) world coords.
    """
    for c in cab_obj.children_recursive:
        if c.get('hb_part_role') != 'BAY_MID_RAIL':
            continue
        if c.parent is not split_node_obj:
            continue
        z_acc = 0.0
        o = c
        while o is not None and o is not cab_obj:
            z_acc += o.location.z
            o = o.parent
        return z_acc
    return None


def _wipe_bay_tree(bay_obj):
    """Delete every descendant of the bay - opening cages, split nodes,
    AND everything parented under them (front pivots, fronts, interior
    items, etc.). Removing only the opening leaves its child pivots /
    fronts orphaned at world origin since they keep their world-space
    location after losing the parent transform.

    Walks the full descendant set and deletes in reverse so deeper
    objects unparent before their ancestors, same pattern as
    types_face_frame._remove_root_with_children.
    """
    descendants = list(bay_obj.children_recursive)
    for obj in reversed(descendants):
        if obj.name in bpy.data.objects:
            bpy.data.objects.remove(obj, do_unlink=True)


def _create_opening_under(parent_obj, child_index, opening_index,
                          size=0.0, unlock_size=False, front_type='INSET_PANEL'):
    """Create one FaceFrameOpening parented to parent_obj."""
    op = types_face_frame.FaceFrameOpening()
    op.create('Opening')
    op.obj.parent = parent_obj
    op.obj['hb_split_child_index'] = child_index
    op_props = op.obj.face_frame_opening
    op_props.opening_index = opening_index
    # unlock_size before size for the same reason as in
    # _build_v_split_region - see comment there.
    op_props.unlock_size = unlock_size
    op_props.size = size
    op_props.front_type = front_type
    return op.obj


def _create_split_node_under(parent_obj, child_index, axis, splitter_width):
    """Create one Split Node empty parented to parent_obj."""
    node = hb_utils.new_object('Split Node', None)
    bpy.context.scene.collection.objects.link(node)
    node.empty_display_type = 'PLAIN_AXES'
    node.empty_display_size = 0.001
    node[types_face_frame.TAG_SPLIT_NODE] = True
    node.parent = parent_obj
    node['hb_split_child_index'] = child_index
    sp = node.face_frame_split
    sp.axis = axis
    sp.splitter_width = splitter_width
    sp.add_backing = False
    return node


def _build_panel_tree(panel_bay_obj, rails, add_mid_stile, cab_obj, side,
                      front_type='INSET_PANEL', mid_stile_w=None,
                      vsplit_first_size=None):
    """Construct the panel's opening tree.

    `rails` is a list of {'z_bottom', 'splitter_width'} dicts in
    panel-bay-local coords, sorted top to bottom (descending Z).
    Empty list -> single leaf region (or V-split if add_mid_stile).

    With N rails the tree is N nested H-splits: outermost H-split for
    the topmost rail, each subsequent rail's H-split nested inside
    the previous H-split's bottom child. Each H-split's bottom child
    has `size` locked to that rail's bay-local Z (= distance from bay
    bottom to the rail's bottom edge), which is how the rail lands at
    the right height.

    Each leaf region (every H-split's top child + the innermost
    H-split's bottom child) gets a V-split when add_mid_stile is True,
    otherwise a single opening.
    """
    cab = cab_obj.face_frame_cabinet
    if mid_stile_w is None:
        mid_stile_w = _mid_stile_width_for_panel(cab_obj, cab, side)

    op_counter = [0]
    def next_op_idx():
        v = op_counter[0]
        op_counter[0] = v + 1
        return v

    def make_leaf_region(parent, child_index, size, unlock):
        if add_mid_stile:
            _build_v_split_region(parent, child_index=child_index,
                                  mid_stile_w=mid_stile_w,
                                  size=size, unlock_size=unlock,
                                  next_op_idx=next_op_idx,
                                  front_type=front_type,
                                  first_size=vsplit_first_size)
        else:
            _create_opening_under(parent, child_index=child_index,
                                  opening_index=next_op_idx(),
                                  size=size, unlock_size=unlock,
                                  front_type=front_type)

    if not rails:
        make_leaf_region(panel_bay_obj, child_index=0,
                         size=0.0, unlock=False)
        return

    # Walk rails top-to-bottom, nesting H-splits.
    current_parent = panel_bay_obj
    current_child_idx = 0
    parent_locked_size = 0.0
    parent_unlock = False

    for i, rail in enumerate(rails):
        is_last = (i == len(rails) - 1)
        h_split = _create_split_node_under(
            current_parent, child_index=current_child_idx,
            axis='H', splitter_width=rail['splitter_width'],
        )
        # If this H-split was placed as a locked-size bottom child of
        # an outer H-split, apply the lock here. Sets the H-split's
        # own size in its parent's frame - separate from its splitter
        # width (which goes on the H-split's children).
        if parent_unlock:
            h_split.face_frame_split.unlock_size = True
            h_split.face_frame_split.size = parent_locked_size

        # Top child of this H-split = region above this rail.
        make_leaf_region(h_split, child_index=0, size=0.0, unlock=False)

        if is_last and rail.get('beside_base'):
            # Under the rail beside a base cabinet: one opening, with a
            # flat unfinished panel or nothing in it.
            lower = _create_opening_under(
                h_split, child_index=1, opening_index=next_op_idx(),
                size=rail['z_bottom'], unlock_size=True,
                front_type=('INSET_PANEL' if rail['beside_base'] == 'FILL_IN'
                            else 'NONE'))
            lower[panel_beside_base.LOWER_OPENING_TAG] = rail['beside_base']
        elif is_last:
            make_leaf_region(h_split, child_index=1,
                             size=rail['z_bottom'], unlock=True)
        else:
            # Bottom child is the next H-split; descend.
            current_parent = h_split
            current_child_idx = 1
            parent_locked_size = rail['z_bottom']
            parent_unlock = True


def _build_v_split_region(parent_obj, child_index, mid_stile_w,
                          size, unlock_size, next_op_idx,
                          front_type='INSET_PANEL', first_size=None):
    """Build a V-split + 2 opening children, attached to parent_obj at
    child_index. size + unlock_size are applied to the SPLIT NODE (so
    the parent containing the V-split is sized correctly when its
    container - e.g. H-split - decides positions). ``first_size`` locks
    the first (left) opening's width; the second takes the remainder.
    """
    v = _create_split_node_under(
        parent_obj, child_index=child_index,
        axis='V', splitter_width=mid_stile_w,
    )
    sp = v.face_frame_split
    # unlock_size before size: setting size first while unlock_size is
    # still False makes the redistributor (on the panel-recalc fired by
    # the size write) treat this node as unlocked and clobber the value
    # with share-of-remainder.
    sp.unlock_size = unlock_size
    sp.size = size
    _create_opening_under(v, child_index=0, opening_index=next_op_idx(),
                          size=(first_size or 0.0),
                          unlock_size=first_size is not None,
                          front_type=front_type)
    _create_opening_under(v, child_index=1, opening_index=next_op_idx(),
                          front_type=front_type)


def _mid_stile_width_for_panel(cab_obj, cab, side):
    """Mid stile sits in open panel field with no face frame edge in
    front of it, so its visible width is its actual width - no fft
    deduction. Source from the active door style's stile width when
    available (the mid stile reads as a continuation of the 5-piece
    door pattern); for SLAB / no door style, fall back to the cabinet's
    left_stile_width.
    """
    door_style = _resolve_door_style(cab_obj)
    if door_style is not None and door_style.door_type == '5_PIECE':
        return door_style.stile_width
    return cab.left_stile_width
