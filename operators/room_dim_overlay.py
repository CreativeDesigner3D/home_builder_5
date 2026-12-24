"""Editable dimension overlay for walls and placed doors / windows.

While a wall or a door/window cage (or any of its generated geometry
children) is selected in a room scene, a POST_PIXEL draw handler paints
value labels on it:

- Door / window: width, height, and the offsets to each end of its
  wall; windows also show the sill height (height from floor) and a
  dashed centerline with its distance to each end of the wall.
- Wall: length and height.
- Wall obstacle: its distance to each end of the wall, down to the
  floor and up to the top of the wall.
- Floor / ceiling obstacle: its distance along the nearest wall from
  each end, and its distance off that wall's face.

Each value label sits on a ticked dimension line (orange for a
window's centerline).
- Entry door with built 3D geometry: an Open / Close button that swings
  the leaf, the quick version of the door prompts' Open Angle -- the
  same idea as Open Door mode for cabinet fronts.

Clicking a label starts a short-lived modal that captures typed input
(the placement typing grammar: inches, fractions, feet'inches");
Enter commits. Commits write through the same paths the prompts
dialogs use -- cage Dim X/Z inputs and location, wall Length / Height
inputs -- and rebuild the door/window's 3D geometry, so the overlay,
the sidebar and the dialogs can never disagree.

Architecture mirrors face_frame/dim_edit_overlay.py (which itself
mirrors viewport_hud): a permanent draw handler plus an addon-keymap
click operator that PASS_THROUGHs anything that isn't a label hit, so
selection and other tools are untouched and no persistent modal blocks
autosave. A click hit-tests the labels exactly as the draw handler last
painted them, so draw and hit-test can never drift apart -- and so a
press the active tool has already turned into a select (it runs ahead
of the add-on keymap) still lands on the label the user saw. Selection
is the only gate -- no labels draw unless a wall / opening is part of
the selection.
"""

import math

import bpy
import blf
import gpu
from mathutils import Vector
from bpy_extras import view3d_utils

from .. import hb_placement, hb_types, hb_utils, units
from .. import hb_dim_style
from ..units import inch
from ..product_libraries.common import door_window_geo

# ---- Style (matches face_frame/dim_edit_overlay.py) ----------------------

FONT_SIZE       = 12
PAD_X           = 6
PAD_Y           = 4
LABEL_BG        = (0.13, 0.13, 0.14, 0.85)
LABEL_BORDER    = (1.0, 1.0, 1.0, 0.25)
EDIT_BG         = (0.20, 0.43, 0.70, 0.95)
ACTION_BG       = (0.20, 0.43, 0.70, 0.75)   # a label that is a button
TEXT_COLOR      = (0.95, 0.95, 0.95, 1.0)
EDIT_TEXT_COLOR = (1.0, 1.0, 1.0, 1.0)
DIM_LINE_COLOR  = (0.90, 0.90, 0.90, 0.80)
CL_COLOR        = (1.0, 0.56, 0.16, 0.95)
CL_BORDER       = (1.0, 0.56, 0.16, 0.55)
CL_TEXT_COLOR   = (1.0, 0.70, 0.40, 1.0)
CL_DASH_PX      = 8
CL_TICK_PX      = 5
# Labels drawn beside their anchor, not centered on it: the wall
# height sits just left of its dim line up the wall's base point.
_LEFT_OF_ANCHOR_KINDS = {'WALL_H'}

# Window centerline dims: drawn with an orange dimension line.
_CL_KINDS = {'CAGE_CL_L', 'CAGE_CL_R'}

# Characters accepted by the typed-distance grammar (parse_typed_distance):
# digits, decimal point, fractions, feet/inch marks, embedded spaces,
# '+' / '-' compounds (155+15/16, 155-15/16).
_INPUT_CHARS = set("0123456789./-+'\" ")

# Label kinds that run a command on click instead of opening for typing.
_ACTION_KINDS = {'DOOR_OPEN'}
DOOR_OPEN_DEG = 90.0

# ---- Module state --------------------------------------------------------

_draw_handle = None
_shutdown = False
# Active edit: {'name': object name, 'kind': label kind, 'typed': str,
# 'owner': id(modal)} or None; written by the edit modal, read by the
# draw handler so the edited label renders as an input field.
_edit = None
_addon_keymaps = []
# What each viewport last painted, keyed by region pointer: the labels,
# the view they were projected in and the selection they were drawn
# for. The active tool selects on press, ahead of the add-on keymap, so
# by the time the click operator runs a press on a label that sits over
# the wall (a window's gap, sill and centerline labels) has already
# swapped the window for the wall and the labels computed from the live
# selection are the wall's. Hit-testing what was on screen, then putting
# the selection back, keeps those labels clickable.
_drawn = {}


class _DistanceParser:
    parse_typed_distance = hb_placement.PlacementMixin.parse_typed_distance
    _parse_feet_inches = hb_placement.PlacementMixin._parse_feet_inches
    _extract_number = hb_placement.PlacementMixin._extract_number
    _number_to_scene_units = hb_placement.PlacementMixin._number_to_scene_units
    typed_value = ""


_parser = _DistanceParser()


def parse_distance(text):
    """Typed string -> metres, or None. Same grammar as placement typing."""
    try:
        return _parser.parse_typed_distance(text)
    except Exception:
        return None


# ---- Gating / target collection ------------------------------------------

# Product roots that sit on (are parented to) walls. A selection inside
# one of these belongs to the product, not the wall -- without this
# check, selecting any cabinet placed on a wall walked up to the wall
# BP and painted the wall's length/height labels. Shared, because the
# room collection sorter has to draw the same line.
_PRODUCT_ROOT_TAGS = hb_utils.PRODUCT_ROOT_TAGS


def _resolve_target(obj):
    """('CAGE'|'WALL', bp_object) for ``obj`` or its nearest tagged
    ancestor, else None. A door/window cage resolves before its wall,
    so selecting an opening (or its geometry) never labels the wall;
    a placed product resolves to nothing, so the wall labels only
    show when the wall's own geometry is selected."""
    node = obj
    while node is not None:
        if node.get('IS_ENTRY_DOOR_BP') or node.get('IS_WINDOW_BP'):
            return ('CAGE', node)
        if node.get('IS_OBSTACLE'):
            if node.parent is not None and node.parent.get('IS_WALL_BP'):
                return ('OBSTACLE', node)
            # One on the floor or ceiling is measured off the wall it
            # lies nearest to (and never labels that wall).
            if node.parent is None:
                return ('FLOOR_OBSTACLE', node)
            return None
        if any(node.get(tag) for tag in _PRODUCT_ROOT_TAGS):
            return None
        if node.get('IS_WALL_BP'):
            return ('WALL', node)
        node = node.parent
    return None


def _selected_targets(context):
    """{name: (tag, obj)} resolved from the current selection (not the
    bare active object). Empty outside room scenes."""
    scene = context.scene
    if scene is None or scene.get('IS_LAYOUT_VIEW') \
            or scene.get('IS_DETAIL_VIEW'):
        return {}
    targets = {}
    # Selected objects only: the active object outlives a deselect (a
    # selection-mode switch clears the selection but leaves the wall that
    # was clicked last active), and counting it kept wall sizes on screen
    # with nothing selected.
    objs = list(getattr(context, 'selected_objects', ()) or ())
    for obj in objs:
        hit = _resolve_target(obj)
        if hit is not None:
            targets[hit[1].name] = hit
    return targets


# ---- Label collection ----------------------------------------------------

def _cage_label_targets(cage_obj):
    """[(kind, value, prefix, local_anchor)] for one door/window cage
    in cage-local space (x along the wall, z up)."""
    cage = hb_types.GeoNodeCage(cage_obj)
    if not cage.has_modifier():
        return []
    try:
        w = cage.get_input('Dim X')
        h = cage.get_input('Dim Z')
    except Exception:
        return []
    out = [
        ('CAGE_W', w, "W ", Vector((w / 2.0, 0.0, h + inch(3.0)))),
        ('CAGE_H', h, "H ", Vector((inch(3.0), 0.0, h / 2.0))),
    ]
    # An entry door with a built leaf gets an Open / Close button at
    # its centre. A cage-only door has nothing to swing, so no button.
    if cage_obj.get('IS_ENTRY_DOOR_BP'):
        opts = door_window_geo.merged_opts(cage_obj)
        if opts is not None:
            is_open = float(opts.get('open_angle', 0.0)) > 0.0
            out.append(('DOOR_OPEN', None, "Close" if is_open else "Open",
                        Vector((w / 2.0, 0.0, h / 2.0))))
    if cage_obj.get('IS_WINDOW_BP') and cage_obj.location.z > inch(0.25):
        out.append(('CAGE_SILL', cage_obj.location.z, "S ",
                    Vector((w / 2.0, 0.0, -cage_obj.location.z / 2.0))))
    wall_obj = cage_obj.parent
    if wall_obj is not None and wall_obj.get('IS_WALL_BP'):
        wall = hb_types.GeoNodeWall(wall_obj)
        if wall.has_modifier():
            try:
                wall_len = wall.get_input('Length')
            except Exception:
                wall_len = 0.0
            gap_l = cage_obj.location.x
            gap_r = wall_len - cage_obj.location.x - w
            if gap_l > inch(0.5):
                out.append(('CAGE_OFF_L', gap_l, "← ",
                            Vector((-gap_l / 2.0, 0.0, h / 2.0))))
            if gap_r > inch(0.5):
                out.append(('CAGE_OFF_R', gap_r, "→ ",
                            Vector((w + gap_r / 2.0, 0.0, h / 2.0))))
            if cage_obj.get('IS_WINDOW_BP') and wall_len > 0.0:
                # Centerline to each wall end, along the window's bottom
                # edge so the labels clear the gap labels above.
                cl_l = gap_l + w / 2.0
                cl_r = gap_r + w / 2.0
                out.append(('CAGE_CL_L', cl_l, "CL ← ",
                            Vector((w / 2.0 - cl_l / 2.0, 0.0, 0.0))))
                out.append(('CAGE_CL_R', cl_r, "CL → ",
                            Vector((w / 2.0 + cl_r / 2.0, 0.0, 0.0))))
    return out


def _obstacle_frame(obs_obj):
    """(wall_obj, wall_len, wall_h, center, w, ext) for a wall
    obstacle: its center in the wall's local space (x along the wall,
    z up), its width along the wall and its standing height. None when
    the wall can't be read."""
    from .ops_obstacles import _obstacle_size, obstacle_z_size
    wall_obj = obs_obj.parent
    if wall_obj is None or not wall_obj.get('IS_WALL_BP'):
        return None
    wall = hb_types.GeoNodeWall(wall_obj)
    if not wall.has_modifier():
        return None
    try:
        wall_len = wall.get_input('Length')
        wall_h = wall.get_input('Height')
    except Exception:
        return None
    w, h, d = _obstacle_size(obs_obj)
    ext = obstacle_z_size(h, d, obs_obj.get('OBSTACLE_TYPE', ''), 'WALL')
    center = (wall_obj.matrix_world.inverted()
              @ obs_obj.matrix_world.translation)
    return wall_obj, wall_len, wall_h, center, w, ext


def _obstacle_gaps(fr):
    """(left, right, bottom, top) clear distances from a wall obstacle's
    edges to the wall's start, end, the floor and the wall's top."""
    _wall, wall_len, wall_h, c, w, ext = fr
    return (c.x - w / 2.0, wall_len - c.x - w / 2.0,
            c.z - ext / 2.0, wall_h - c.z - ext / 2.0)


def _obstacle_label_targets(obs_obj):
    """[(kind, value, prefix, wall_local_anchor)] for a wall obstacle:
    the four clear distances, each at the middle of its dim line."""
    fr = _obstacle_frame(obs_obj)
    if fr is None:
        return []
    _wall, wall_len, wall_h, c, w, ext = fr
    left, right, bottom, top = _obstacle_gaps(fr)
    return [
        ('OBS_L', left, "← ", Vector((left / 2.0, c.y, c.z))),
        ('OBS_R', right, "→ ",
         Vector((wall_len - right / 2.0, c.y, c.z))),
        ('OBS_B', bottom, "↓ ", Vector((c.x, c.y, bottom / 2.0))),
        ('OBS_T', top, "↑ ", Vector((c.x, c.y, wall_h - top / 2.0))),
    ]


def _floor_obstacle_frame(obs_obj):
    """(wall_obj, wall_len, p, along, across, face_y, near_y) for a floor
    or ceiling obstacle, in the local space of the wall it is measured
    from: its center p, the room it takes along and across that wall,
    the wall face it lies off and its own edge nearest that face. None
    with no wall to measure from."""
    from . import ops_obstacles
    wall_obj = ops_obstacles.reference_wall(obs_obj)
    if wall_obj is None:
        return None
    wall_len = ops_obstacles._wall_length(wall_obj)
    thickness = ops_obstacles._wall_thickness(wall_obj)
    along, across = ops_obstacles._footprint_on_wall(obs_obj, wall_obj)
    p = wall_obj.matrix_world.inverted() @ obs_obj.location
    if p.y > thickness / 2.0:
        face_y, near_y = thickness, p.y - across / 2.0
    else:
        face_y, near_y = 0.0, p.y + across / 2.0
    return wall_obj, wall_len, p, along, across, face_y, near_y


def _floor_obstacle_gaps(fr):
    """(left, right, off_wall) clear distances from a floor obstacle's
    edges to each end of its wall and to the wall's face."""
    _wall, wall_len, p, along, _across, face_y, near_y = fr
    return (p.x - along / 2.0, wall_len - p.x - along / 2.0,
            abs(near_y - face_y))


def _floor_obstacle_lines(fr):
    """[(kind, value, prefix, start, end)] in the wall's local space:
    one dim line per distance, drawn at the obstacle's own height. A
    distance the obstacle has run past (it lies beyond that end of the
    wall, or into the wall) has no line."""
    _wall, wall_len, p, along, _across, face_y, near_y = fr
    left, right, off = _floor_obstacle_gaps(fr)
    rows = []
    if left >= 0.0:
        rows.append(('FOBS_L', left, "← ", Vector((0.0, p.y, p.z)),
                     Vector((left, p.y, p.z))))
    if right >= 0.0:
        rows.append(('FOBS_R', right, "→ ",
                     Vector((wall_len - right, p.y, p.z)),
                     Vector((wall_len, p.y, p.z))))
    if (near_y - face_y) * (p.y - face_y) >= 0.0:
        rows.append(('FOBS_W', off, "Off Wall ",
                     Vector((p.x, face_y, p.z)),
                     Vector((p.x, near_y, p.z))))
    return rows


def _dim_segments(context, region, rv3d, s=1.0):
    """Region-space line endpoints ``(dims, centerline)`` for each
    selected wall / door / window, drawn under its labels so every value
    reads as a dimension. A wall gets its length (above the top) and
    height (up its base point, label to the left). A door / window
    gets a ticked line for the width (above the head), height (up the
    left jamb), the gap from each wall end (at mid
    height) and a window's sill (floor to sill). A window adds its
    centerline -- dashed from below the sill to above the head -- and a
    ticked line from each wall end to it along the window's bottom
    edge, where the CL labels sit."""
    dims = []
    cls = []
    for tag, obj in _selected_targets(context).values():
        mw = obj.matrix_world

        def to2d(x, z):
            return view3d_utils.location_3d_to_region_2d(
                region, rv3d, mw @ Vector((x, 0.0, z)))

        def dim(out, x0, z0, x1, z1):
            a = to2d(x0, z0)
            b = to2d(x1, z1)
            if a is None or b is None:
                return
            d = b - a
            if d.length < 1e-6:
                return
            tick = Vector((-d.y, d.x)).normalized() * CL_TICK_PX * s
            for p in (a, b, a - tick, a + tick, b - tick, b + tick):
                out.append(tuple(p))

        if tag == 'FLOOR_OBSTACLE':
            fr = _floor_obstacle_frame(obj)
            if fr is None:
                continue
            wmw = fr[0].matrix_world
            for _kind, _value, _prefix, p0, p1 in _floor_obstacle_lines(fr):
                a = view3d_utils.location_3d_to_region_2d(
                    region, rv3d, wmw @ p0)
                b = view3d_utils.location_3d_to_region_2d(
                    region, rv3d, wmw @ p1)
                if a is None or b is None:
                    continue
                d = b - a
                if d.length < 1e-6:
                    continue
                tick = Vector((-d.y, d.x)).normalized() * CL_TICK_PX * s
                for pt in (a, b, a - tick, a + tick, b - tick, b + tick):
                    dims.append(tuple(pt))
            continue
        if tag == 'OBSTACLE':
            fr = _obstacle_frame(obj)
            if fr is None:
                continue
            wall_obj, wall_len, wall_h, c, w, ext = fr
            wmw = wall_obj.matrix_world

            def seg(x0, z0, x1, z1):
                a = view3d_utils.location_3d_to_region_2d(
                    region, rv3d, wmw @ Vector((x0, c.y, z0)))
                b = view3d_utils.location_3d_to_region_2d(
                    region, rv3d, wmw @ Vector((x1, c.y, z1)))
                if a is None or b is None:
                    return
                d = b - a
                if d.length < 1e-6:
                    return
                tick = Vector((-d.y, d.x)).normalized() * CL_TICK_PX * s
                for p in (a, b, a - tick, a + tick, b - tick, b + tick):
                    dims.append(tuple(p))

            seg(0.0, c.z, c.x - w / 2.0, c.z)
            seg(c.x + w / 2.0, c.z, wall_len, c.z)
            seg(c.x, 0.0, c.x, c.z - ext / 2.0)
            seg(c.x, c.z + ext / 2.0, c.x, wall_h)
            continue
        if tag == 'WALL':
            wall = hb_types.GeoNodeWall(obj)
            if not wall.has_modifier():
                continue
            try:
                length = wall.get_input('Length')
                height = wall.get_input('Height')
            except Exception:
                continue
            # Same anchors as _wall_label_targets.
            dim(dims, 0.0, height + inch(3.0), length, height + inch(3.0))
            dim(dims, 0.0, 0.0, 0.0, height)
            continue
        if tag != 'CAGE':
            continue
        cage = hb_types.GeoNodeCage(obj)
        if not cage.has_modifier():
            continue
        try:
            w = cage.get_input('Dim X')
            h = cage.get_input('Dim Z')
        except Exception:
            continue
        is_window = bool(obj.get('IS_WINDOW_BP'))

        dim(dims, 0.0, h + inch(3.0), w, h + inch(3.0))
        dim(dims, inch(3.0), 0.0, inch(3.0), h)
        if is_window and obj.location.z > inch(0.25):
            dim(dims, w / 2.0, -obj.location.z, w / 2.0, 0.0)

        wall_len = None
        wall_obj = obj.parent
        if wall_obj is not None and wall_obj.get('IS_WALL_BP'):
            wall = hb_types.GeoNodeWall(wall_obj)
            if wall.has_modifier():
                try:
                    wall_len = wall.get_input('Length')
                except Exception:
                    wall_len = None
        left_end = -obj.location.x
        if wall_len is not None:
            right_end = wall_len - obj.location.x
            # Same gates as the gap labels in _cage_label_targets.
            if obj.location.x > inch(0.5):
                dim(dims, left_end, h / 2.0, 0.0, h / 2.0)
            if right_end - w > inch(0.5):
                dim(dims, w, h / 2.0, right_end, h / 2.0)

        if not is_window:
            continue
        a = to2d(w / 2.0, -inch(2.0))
        b = to2d(w / 2.0, h + inch(6.0))
        if a is not None and b is not None:
            d = b - a
            length = d.length
            if length > 1e-6:
                dash = CL_DASH_PX * s
                step = d / length * dash
                n = int(length / dash)
                for i in range(0, n, 2):
                    cls.append(tuple(a + step * i))
                    cls.append(tuple(a + step * min(i + 1, length / dash)))
        if wall_len is not None and wall_len > 0.0:
            dim(cls, left_end, 0.0, w / 2.0, 0.0)
            dim(cls, w / 2.0, 0.0, right_end, 0.0)
    return dims, cls


def _wall_label_targets(wall_obj):
    wall = hb_types.GeoNodeWall(wall_obj)
    if not wall.has_modifier():
        return []
    try:
        length = wall.get_input('Length')
        height = wall.get_input('Height')
    except Exception:
        return []
    rows = [
        ('WALL_LEN', length, "L ",
         Vector((length / 2.0, 0.0, height + inch(3.0)))),
        ('WALL_H', height, "H ",
         Vector((0.0, 0.0, height / 2.0))),
    ]
    # A curved wall's L is the distance between its ends; its radius sits
    # over the middle of the arc, and typing one re-bends it.
    arc = hb_types.wall_arc_angle(wall_obj)
    if abs(arc) > 1e-5 and length > 1e-9:
        from .. import hb_wall_graph
        mx, my = hb_wall_graph.bend(length / 2.0, 0.0, length, arc)
        radius = abs(length / (2.0 * math.sin(arc / 2.0)))
        rows.append(('WALL_ARC', radius, "R ", Vector((mx, my, height + inch(9.0)))))
    return rows


def _resolve_overlap(rect, existing, gap):
    """Shift ``rect`` downward until it clears every already-placed
    label rect. In head-on views (plan view of a wall, elevation of a
    tall stack) several anchors project to the same screen point; the
    labels stack below each other instead of piling up. Applied inside
    compute_labels so drawing and click hit-testing stay identical."""
    x, y, w, h = rect
    for _ in range(16):
        hit = None
        for _name, _kind, (ex, ey, ew, eh), _text in existing:
            if x < ex + ew and ex < x + w and y < ey + eh and ey < y + h:
                hit = (ex, ey, ew, eh)
                break
        if hit is None:
            break
        y = hit[1] - h - gap
    return (x, y, w, h)


def compute_labels(context, region, rv3d):
    """[(obj_name, kind, rect, text)] for every label currently on
    screen; rect is (x, y, w, h) region-local. Overlapping labels are
    stacked vertically (see _resolve_overlap). Shared by the draw
    handler and the click operator so hits can't drift from pixels."""
    if rv3d is None:
        return []
    from . import elevation_mode
    if elevation_mode.hides_cabinet_labels(context):
        # The elevation dimensions the wall and its openings itself.
        return []
    targets = _selected_targets(context)
    if not targets:
        return []
    unit_settings = context.scene.unit_settings
    s = 1.0
    try:
        s = bpy.context.preferences.system.ui_scale
    except AttributeError:
        pass
    blf.size(0, FONT_SIZE * s)

    labels = []
    for name, (tag, obj) in targets.items():
        if tag == 'CAGE':
            rows = _cage_label_targets(obj)
            mw = obj.matrix_world
        elif tag == 'OBSTACLE':
            # Anchored in the wall's frame: the obstacle's own axes turn
            # round on the back face of a wall.
            rows = _obstacle_label_targets(obj)
            mw = obj.parent.matrix_world
        elif tag == 'FLOOR_OBSTACLE':
            # Each distance at the middle of its dim line, in the frame
            # of the wall it is measured from.
            fr = _floor_obstacle_frame(obj)
            if fr is None:
                continue
            rows = [(kind, value, prefix, (a + b) / 2.0)
                    for kind, value, prefix, a, b
                    in _floor_obstacle_lines(fr)]
            mw = fr[0].matrix_world
        else:
            rows = _wall_label_targets(obj)
            mw = obj.matrix_world
        for kind, value, prefix, local in rows:
            anchor = mw @ local
            pt = view3d_utils.location_3d_to_region_2d(region, rv3d, anchor)
            if pt is None:
                continue
            # Action labels carry their caption in the prefix and no value.
            text = prefix if value is None \
                else prefix + units.unit_to_string(unit_settings, value)
            tw, th = blf.dimensions(0, text)
            w = tw + 2 * PAD_X * s
            h = th + 2 * PAD_Y * s
            if kind in _LEFT_OF_ANCHOR_KINDS:
                rect = (pt.x - w - PAD_X * s, pt.y - h / 2.0, w, h)
            else:
                rect = (pt.x - w / 2.0, pt.y - h / 2.0, w, h)
            if rect[0] + w < 0 or rect[0] > region.width:
                continue
            if rect[1] + h < 0 or rect[1] > region.height:
                continue
            rect = _resolve_overlap(rect, labels, 2.0 * s)
            labels.append((name, kind, rect, text))
    return labels


# ---- What was on screen --------------------------------------------------

def _view_key(context, region, rv3d):
    """Everything a label's screen rect depends on besides the scene
    data itself: the viewport, its size, the view and the scene."""
    scene = context.scene
    return (region.width, region.height,
            tuple(tuple(row) for row in rv3d.perspective_matrix),
            scene.as_pointer() if scene is not None else 0)


def _remember_drawn(context, region, rv3d, labels):
    """Record what the draw handler just painted in ``region`` (see
    _drawn). An empty list is recorded too, so a cleared selection
    leaves nothing to hit."""
    if region is None or rv3d is None:
        return
    try:
        key = _view_key(context, region, rv3d)
    except Exception:
        return
    if not labels:
        _drawn.pop(region.as_pointer(), None)
        return
    act = getattr(context, 'active_object', None)
    if len(_drawn) > 8:
        _drawn.clear()
    _drawn[region.as_pointer()] = {
        'key': key,
        'labels': list(labels),
        'selected': [o.name for o in
                     (getattr(context, 'selected_objects', ()) or ())],
        'active': act.name if act is not None else None,
    }


def _drawn_snapshot(context):
    """The last paint of the clicked viewport, or None when it was
    painted from a different view (or nothing was painted)."""
    region, rv3d = context.region, context.region_data
    if region is None or rv3d is None:
        return None
    snap = _drawn.get(region.as_pointer())
    if snap is None:
        return None
    try:
        if snap['key'] != _view_key(context, region, rv3d):
            return None
    except Exception:
        return None
    return snap


def _restore_selection(context, snap):
    """Put back the selection the labels were drawn for, undoing the
    press-select that ran ahead of the click operator."""
    keep = set(snap['selected'])
    view_layer = context.view_layer
    for obj in list(getattr(context, 'selected_objects', ()) or ()):
        if obj.name not in keep:
            try:
                obj.select_set(False)
            except Exception:
                pass
    for name in keep:
        obj = bpy.data.objects.get(name)
        if obj is None or view_layer.objects.get(name) is None:
            continue
        try:
            obj.select_set(True)
        except Exception:
            pass
    act = bpy.data.objects.get(snap['active'] or "")
    if act is not None and view_layer.objects.get(act.name) is not None:
        view_layer.objects.active = act


# ---- Draw handler --------------------------------------------------------

def _draw_label_rect(shader, rect, bg, border=LABEL_BORDER):
    x, y, w, h = rect
    verts = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
    from gpu_extras.batch import batch_for_shader
    shader.uniform_float("color", bg)
    batch_for_shader(shader, 'TRI_FAN', {"pos": verts}).draw(shader)
    shader.uniform_float("color", border)
    batch_for_shader(shader, 'LINE_LOOP', {"pos": verts}).draw(shader)


def _draw():
    """Permanent POST_PIXEL callback; cheap no-op with nothing selected."""
    if _shutdown:
        return
    context = bpy.context
    area = context.area
    region = context.region
    if area is None or area.type != 'VIEW_3D':
        return
    if region is None or region.type != 'WINDOW':
        return
    labels = compute_labels(context, region, context.region_data)
    _remember_drawn(context, region, context.region_data, labels)
    if not labels:
        return
    s = 1.0
    try:
        s = bpy.context.preferences.system.ui_scale
    except AttributeError:
        pass
    font_sz = FONT_SIZE * s
    dim_pts, cl_pts = _dim_segments(context, region,
                                    context.region_data, s)

    def _paint():
        gpu.state.blend_set('ALPHA')
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        shader.bind()
        from gpu_extras.batch import batch_for_shader
        if cl_pts:
            shader.uniform_float("color", CL_COLOR)
            batch_for_shader(shader, 'LINES', {"pos": cl_pts}).draw(shader)
        # Drawing style: the value sits in a break in its line, 45 degree
        # ticks, no box (hb_dim_style). The rects stay the click targets.
        hb_dim_style.paint_groups(region, dim_pts,
                                  [label[2] for label in labels],
                                  DIM_LINE_COLOR, s)
        shader.bind()
        for name, kind, rect, text in labels:
            editing = (_edit is not None and _edit['name'] == name
                       and _edit['kind'] == kind)
            if editing:
                typed = _edit['typed']
                shown = (typed + "|") if typed else text
                blf.size(0, font_sz)
                tw, _th = blf.dimensions(0, shown)
                w = max(rect[2], tw + 2 * PAD_X * s)
                rect = (rect[0], rect[1], w, rect[3])
                _draw_label_rect(shader, rect, EDIT_BG)
                blf.color(0, *EDIT_TEXT_COLOR)
            elif kind in _ACTION_KINDS:
                # A button, not a dimension: it keeps its box.
                _draw_label_rect(shader, rect, ACTION_BG, LABEL_BORDER)
                blf.size(0, font_sz)
                blf.color(0, *TEXT_COLOR)
            else:
                hb_dim_style.label_text(
                    rect, font_sz,
                    CL_TEXT_COLOR if kind in _CL_KINDS else TEXT_COLOR, text)
                continue
            blf.position(0, rect[0] + PAD_X * s, rect[1] + PAD_Y * s, 0)
            blf.draw(0, text if not editing else shown)
        gpu.state.blend_set('NONE')

    from . import viewport_hud
    viewport_hud.paint_clear_of_panel(context, area, _paint)


# ---- Commit --------------------------------------------------------------

_OBSTACLE_KINDS = {'OBS_L', 'OBS_R', 'OBS_B', 'OBS_T'}


def _commit_obstacle(obj, kind, value):
    """Slide a wall obstacle so the typed side sits ``value`` from its
    wall end / the floor / the wall top, kept on the wall."""
    fr = _obstacle_frame(obj)
    if fr is None:
        return False
    wall_obj, wall_len, wall_h, c, w, ext = fr
    c = c.copy()
    if kind == 'OBS_L':
        c.x = value + w / 2.0
    elif kind == 'OBS_R':
        c.x = wall_len - value - w / 2.0
    elif kind == 'OBS_B':
        c.z = value + ext / 2.0
    elif kind == 'OBS_T':
        c.z = wall_h - value - ext / 2.0
    c.x = max(w / 2.0, min(c.x, wall_len - w / 2.0))
    c.z = max(ext / 2.0, c.z)
    # Parented with the wall's inverse, so location is world.
    obj.location = wall_obj.matrix_world @ c
    return True

_FLOOR_OBSTACLE_KINDS = {'FOBS_L', 'FOBS_R', 'FOBS_W'}


def _commit_floor_obstacle(obj, kind, value):
    """Slide a floor or ceiling obstacle so the typed distance holds:
    along its wall from one end, or off the wall's face. The other
    distance and its height stay."""
    from . import ops_obstacles
    fr = _floor_obstacle_frame(obj)
    if fr is None:
        return False
    left, _right, off = _floor_obstacle_gaps(fr)
    if kind == 'FOBS_L':
        ops_obstacles._place_off_wall(obj, fr[0], 'LEFT', value, off)
    elif kind == 'FOBS_R':
        ops_obstacles._place_off_wall(obj, fr[0], 'RIGHT', value, off)
    else:
        ops_obstacles._place_off_wall(obj, fr[0], 'LEFT', left, value)
    return True


def _commit(obj, kind, value):
    """Write the typed value through the same paths the prompts dialogs
    use; cage size / position edits rebuild the 3D geometry."""
    if kind == 'WALL_LEN':
        hb_types.GeoNodeWall(obj).set_input('Length', max(value, inch(1.0)))
        return True
    if kind == 'WALL_H':
        hb_types.GeoNodeWall(obj).set_input('Height', max(value, inch(6.0)))
        return True
    if kind == 'WALL_ARC':
        from . import walls
        chord = hb_types.GeoNodeWall(obj).get_input('Length')
        sign = 1.0 if hb_types.wall_arc_angle(obj) >= 0 else -1.0
        arc = walls.arc_from_radius(chord, max(value, chord / 2.0), sign)
        return walls.set_wall_arc(obj, arc)
    if kind in _OBSTACLE_KINDS:
        return _commit_obstacle(obj, kind, value)
    if kind in _FLOOR_OBSTACLE_KINDS:
        return _commit_floor_obstacle(obj, kind, value)

    cage = hb_types.GeoNodeCage(obj)
    if not cage.has_modifier():
        return False
    wall_len = None
    wall_obj = obj.parent
    if wall_obj is not None and wall_obj.get('IS_WALL_BP'):
        wall = hb_types.GeoNodeWall(wall_obj)
        if wall.has_modifier():
            try:
                wall_len = wall.get_input('Length')
            except Exception:
                wall_len = None
    width = cage.get_input('Dim X')

    if kind == 'CAGE_W':
        value = max(value, inch(4.0))
        cage.set_input('Dim X', value)
        if wall_len is not None:
            obj.location.x = max(0.0, min(obj.location.x, wall_len - value))
    elif kind == 'CAGE_H':
        cage.set_input('Dim Z', max(value, inch(4.0)))
    elif kind == 'CAGE_SILL':
        obj.location.z = max(value, 0.0)
    elif kind == 'CAGE_OFF_L':
        if wall_len is None:
            return False
        obj.location.x = max(0.0, min(value, wall_len - width))
    elif kind == 'CAGE_OFF_R':
        if wall_len is None:
            return False
        obj.location.x = max(0.0, min(wall_len - width - value,
                                      wall_len - width))
    elif kind == 'CAGE_CL_L':
        if wall_len is None:
            return False
        obj.location.x = max(0.0, min(value - width / 2.0,
                                      wall_len - width))
    elif kind == 'CAGE_CL_R':
        if wall_len is None:
            return False
        obj.location.x = max(0.0, min(wall_len - value - width / 2.0,
                                      wall_len - width))
    else:
        return False
    door_window_geo.build_geometry(obj)
    return True


# ---- Door open / close ---------------------------------------------------

class home_builder_OT_toggle_entry_door(bpy.types.Operator):
    """Swing the entry door open, or close it if it is already open.
    Writes the door's Open Angle option and rebuilds its geometry, the
    same path the door prompts use."""
    bl_idname = "home_builder.toggle_entry_door"
    bl_label = "Open / Close Entry Door"
    bl_options = {'INTERNAL', 'UNDO'}

    target_name: bpy.props.StringProperty(options={'HIDDEN'})  # type: ignore

    def execute(self, context):
        obj = bpy.data.objects.get(self.target_name)
        if obj is None or not obj.get('IS_ENTRY_DOOR_BP'):
            return {'CANCELLED'}
        opts = door_window_geo.merged_opts(obj)
        if opts is None:
            return {'CANCELLED'}
        is_open = float(opts.get('open_angle', 0.0)) > 0.0
        opts['open_angle'] = 0.0 if is_open else DOOR_OPEN_DEG
        door_window_geo.set_opts(obj, opts)
        door_window_geo.build_geometry(obj)
        if context.area:
            context.area.tag_redraw()
        return {'FINISHED'}


# ---- Edit modal ----------------------------------------------------------

class home_builder_OT_edit_room_dim_label(bpy.types.Operator):
    """Type a new value for the clicked wall / door / window label.
    Enter commits, Esc / right-click / click-away cancels."""
    bl_idname = "home_builder.edit_room_dim_label"
    bl_label = "Edit Room Dimension Label"
    bl_options = {'INTERNAL', 'UNDO'}

    target_name: bpy.props.StringProperty(options={'HIDDEN'})  # type: ignore
    # The label as shown, for a typed value that starts with + or -.
    current: bpy.props.StringProperty(options={'HIDDEN'})  # type: ignore
    kind: bpy.props.EnumProperty(
        items=[('CAGE_W', "Width", ""), ('CAGE_H', "Height", ""),
               ('CAGE_SILL', "Sill Height", ""),
               ('CAGE_OFF_L', "Offset Left", ""),
               ('CAGE_OFF_R', "Offset Right", ""),
               ('CAGE_CL_L', "Centerline From Left", ""),
               ('CAGE_CL_R', "Centerline From Right", ""),
               ('OBS_L', "Obstacle From Left", ""),
               ('OBS_R', "Obstacle From Right", ""),
               ('OBS_B', "Obstacle From Floor", ""),
               ('OBS_T', "Obstacle From Top", ""),
               ('FOBS_L', "Floor Obstacle From Left", ""),
               ('FOBS_R', "Floor Obstacle From Right", ""),
               ('FOBS_W', "Floor Obstacle Off Wall", ""),
               ('WALL_LEN', "Wall Length", ""),
               ('WALL_H', "Wall Height", ""),
               ('WALL_ARC', "Wall Radius", "")],
        options={'HIDDEN'})  # type: ignore

    def invoke(self, context, event):
        global _edit
        if bpy.data.objects.get(self.target_name) is None:
            return {'CANCELLED'}
        _edit = {'name': self.target_name, 'kind': self.kind, 'typed': "",
                 'current': self.current, 'owner': id(self)}
        context.window_manager.modal_handler_add(self)
        context.window.cursor_set('TEXT')
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        global _edit
        _edit = None
        try:
            context.window.cursor_set('DEFAULT')
        except Exception:
            pass
        if context.area:
            context.area.tag_redraw()

    def modal(self, context, event):
        global _edit
        if _edit is None or _edit.get('owner') != id(self):
            return {'CANCELLED'}

        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
                          'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'TIMER'}:
            return {'PASS_THROUGH'}

        if event.value != 'PRESS':
            return {'RUNNING_MODAL'}

        if event.type in {'RET', 'NUMPAD_ENTER'}:
            typed = _edit['typed']
            obj = bpy.data.objects.get(self.target_name)
            if not typed or hb_placement.is_unfinished_sum(typed):
                self._finish(context)
                return {'FINISHED'}
            value = parse_distance(typed)
            # 0 is meaningful here (an offset or sill can be 0), so
            # only reject unparseable input -- unlike the face-frame
            # overlay, there is no reset-to-auto concept.
            if obj is None or value is None or value < 0.0:
                self.report({'WARNING'},
                            f"Could not read '{typed}' as a distance")
                self._finish(context)
                return {'CANCELLED'}
            self._finish(context)
            _commit(obj, self.kind, value)
            return {'FINISHED'}

        if event.type in {'ESC', 'RIGHTMOUSE'}:
            self._finish(context)
            return {'CANCELLED'}

        if event.type == 'LEFTMOUSE':
            self._finish(context)
            return {'CANCELLED'}

        if event.type == 'BACK_SPACE':
            _edit['typed'] = _edit['typed'][:-1]
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        ch = event.unicode
        if ch == '=':
            # The unshifted +/= key, so a compound needs no Shift.
            ch = '+'
        if ch and ch in _INPUT_CHARS:
            _edit['typed'] = hb_placement.start_from_current(
                _edit['typed'], ch, _edit['current'])
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        return {'RUNNING_MODAL'}


# ---- Click routing (addon keymap, mirrors viewport_hud) -------------------

class home_builder_OT_room_dim_label_click(bpy.types.Operator):
    """Routes a viewport left-press to overlay labels. A press on a
    label starts the edit modal and is consumed; anything else passes
    through untouched."""
    bl_idname = "home_builder.room_dim_label_click"
    bl_label = "Room Dimension Label Click"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return (not _shutdown
                and context.area is not None
                and context.area.type == 'VIEW_3D'
                and context.region is not None
                and context.region.type == 'WINDOW'
                # A press on empty space has already deselected
                # everything by now; what was painted still counts.
                and (bool(_selected_targets(context))
                     or _drawn_snapshot(context) is not None))

    def invoke(self, context, event):
        if _edit is not None:
            # An edit is already running; its own modal handles this press.
            return {'PASS_THROUGH'}
        try:
            from . import viewport_hud
            if viewport_hud.click_hits_widget(
                    context, context.area,
                    event.mouse_region_x, event.mouse_region_y):
                return {'PASS_THROUGH'}
        except Exception:
            pass
        mx, my = event.mouse_region_x, event.mouse_region_y
        # Hit-test the labels as they were painted: the tool's own
        # press-select has already run and may have traded the window
        # for whatever lies under the label (see _drawn).
        snap = _drawn_snapshot(context)
        labels = (snap['labels'] if snap is not None
                  else compute_labels(context, context.region,
                                      context.region_data))
        for name, kind, rect, text in labels:
            x, y, w, h = rect
            if not (x <= mx <= x + w and y <= my <= y + h):
                continue
            if bpy.data.objects.get(name) is None:
                return {'PASS_THROUGH'}
            if snap is not None:
                _restore_selection(context, snap)
            if kind == 'DOOR_OPEN':
                bpy.ops.home_builder.toggle_entry_door(target_name=name)
                return {'FINISHED'}
            bpy.ops.home_builder.edit_room_dim_label(
                'INVOKE_DEFAULT', target_name=name, kind=kind,
                current=text)
            return {'FINISHED'}
        return {'PASS_THROUGH'}


# ---- Lifecycle -----------------------------------------------------------

classes = (
    home_builder_OT_toggle_entry_door,
    home_builder_OT_edit_room_dim_label,
    home_builder_OT_room_dim_label_click,
)


def _register_keymaps():
    kc = bpy.context.window_manager.keyconfigs.addon
    if not kc:
        return
    km = kc.keymaps.new(name='3D View', space_type='VIEW_3D')
    kmi = km.keymap_items.new(
        home_builder_OT_room_dim_label_click.bl_idname, 'LEFTMOUSE',
        'PRESS', any=True, head=True)
    _addon_keymaps.append((km, kmi))


def _unregister_keymaps():
    for km, kmi in _addon_keymaps:
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass
    _addon_keymaps.clear()


def register():
    global _draw_handle, _shutdown
    _shutdown = False
    for cls in classes:
        bpy.utils.register_class(cls)
    _draw_handle = bpy.types.SpaceView3D.draw_handler_add(
        _draw, (), 'WINDOW', 'POST_PIXEL')
    _register_keymaps()


def unregister():
    global _draw_handle, _shutdown, _edit
    _shutdown = True
    _edit = None
    _drawn.clear()
    _unregister_keymaps()
    if _draw_handle is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
        except Exception:
            pass
        _draw_handle = None
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
