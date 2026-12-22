"""Closet starter operators: modal placement, selection-mode toggle,
bay insert/delete, delete, and properties popups.

Placement ports the face_frame place-cabinet modal's core wall
path: a preview cage with an array modifier previews the bays, the cage
parents to the wall under the cursor, width auto-fills the gap between
neighbors (shared PlacementMixin gap detection), W/numbers type a width,
Up/Down set bay quantity, Left/Right type gap-edge offsets, R rotates in
free placement, and GPU dims annotate width + gap offsets. Face-frame
extras (corner snap, island facing, window centering, recess) are
intentionally not ported - closets don't need them yet.
"""
import bpy
import json
import math
import os
from mathutils import Matrix, Vector

from .... import hb_types, hb_placement, hb_snap, units
from ...frameless.operators.ops_placement import (toggle_cabinet_color,
                                                  WallObjectPlacementMixin)
# Shared wall detection (raycast + nearest-wall floor fallback). Lives in
# face_frame today; promote to hb_placement if a third library needs it.
from ...face_frame.operators.ops_placement import _detect_wall
from .. import const_closets as const
from .. import types_closets
from ...common import door_labels as DL
from .. import drawer_boxes_closets
from .. import slab_corners, slab_joints
from .. import materials_closets
from .. import drop_dims_closets

# Per-opening box-system choices: "Use Default" (defer to the project
# setting) plus every box system. Held at module scope so the enum
# item strings stay alive for the property.
_DRAWER_BOX_OVERRIDE_ITEMS = [
    ('DEFAULT', "Use Default", "Use the project drawer box setting"),
] + list(drawer_boxes_closets.BOX_TYPES)

_BAY_QTY_MIN = const.MIN_BAY_QTY
_BAY_QTY_MAX = const.MAX_BAY_QTY
# How many divisions one opening can be split by. The prior library
# drew up to nine openings across a splitter, which is eight divisions.
_MAX_DIVISIONS = 8
# Cursor must cross the wall centerline by this much before the
# placement side flips (mirrors face_frame's hysteresis).
_FRONT_BACK_HYSTERESIS = 0.05
_PLAN_VIEW_THRESHOLD = 0.999
_SNAP_GREEN = (0.30, 0.95, 0.40, 1.0)


def _apply_finish(root_obj):
    """Assign the closets material selection (scene dropdowns) to every
    cutpart under the starter; while no closet material resolves (e.g.
    missing assets library) fall back to the active cabinet style's
    finish via the shared face_frame helper. Best-effort: failure
    leaves parts unfinished rather than failing placement."""
    try:
        from .. import materials_closets
        if materials_closets.apply_to_starter(root_obj):
            return
    except Exception:
        pass
    try:
        from ...face_frame.types_face_frame import apply_active_finish_to_product
        apply_active_finish_to_product(root_obj)
    except Exception:
        pass


def _apply_selection_shading(context, root_obj, keep_active=True):
    """Run the selection-mode shading pass scoped to one starter so
    freshly created objects land already shaded for the current mode
    (face_frame does the same after placement). toggle_mode deselects
    everything, so restore the active selection after."""
    if root_obj is None:
        return
    try:
        bpy.ops.hb_closets.toggle_mode(search_obj_name=root_obj.name)
        if keep_active:
            root_obj.select_set(True)
            context.view_layer.objects.active = root_obj
    except RuntimeError:
        pass


def _settle_new_opening(context, root_obj, keep_active=True):
    """Finish and shade what an opening split has just made.

    A shelf dropped in by hand goes through the same two passes on the
    way in, and a shelf put in under an accessory has to as well: the
    new shelf needs the run's finish on it and the new segment needs
    the shading of whatever selection mode is on, or neither shows up
    until something else on screen happens to run those passes.
    """
    if root_obj is None:
        return
    _apply_finish(root_obj)
    _apply_selection_shading(context, root_obj, keep_active=keep_active)
    _redraw_viewports(context)


def _redraw_viewports(context):
    """Ask every 3D view to draw again. Selection shading and a new
    opening cage are both changes Blender does not always notice on
    its own, so the viewport can otherwise sit on the old picture
    until the person moves the mouse over it."""
    try:
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
    except Exception:
        pass


def _clearance_obstacles(scene, exclude_obj, z0, z1):
    """Plan-view obstacles for island clearance: wall bodies and every
    cabinet/closet root that overlaps the island's height band. Each
    entry is (world->local matrix, x_min, x_max, y_min, y_max, label)
    describing an oriented rectangle in its own local frame."""
    out = []
    for obj in scene.objects:
        if obj is exclude_obj or obj.get('hb_preview'):
            continue
        if 'IS_WALL_BP' in obj:
            try:
                g = hb_types.GeoNodeWall(obj)
                length = g.get_input('Length')
                thickness = g.get_input('Thickness')
            except Exception:
                continue
            out.append((obj.matrix_world.inverted(),
                        0.0, length, 0.0, thickness, "wall"))
        elif any(m in obj for m in hb_placement.CABINET_MARKERS):
            try:
                g = hb_types.GeoNodeObject(obj)
                w = g.get_input('Dim X')
                d = g.get_input('Dim Y')
                h = g.get_input('Dim Z')
            except Exception:
                continue
            oz = obj.matrix_world.translation.z
            if not (z0 < oz + h - 1e-4 and oz < z1 - 1e-4):
                continue
            out.append((obj.matrix_world.inverted(),
                        0.0, w, -d, 0.0, "closet"))
    return out


def _ray_rect_distance(origin, direction, rect):
    """Distance along a plan ray to an oriented rectangle, or None.
    Slab test in the rectangle's local XY frame."""
    inv, x0, x1, y0, y1, _label = rect
    o = inv @ origin
    d = inv.to_3x3() @ direction
    t_min, t_max = 0.0, 1e9
    for axis, lo, hi in ((0, x0, x1), (1, y0, y1)):
        dv = d[axis]
        ov = o[axis]
        if abs(dv) < 1e-9:
            if ov < lo or ov > hi:
                return None
            continue
        ta = (lo - ov) / dv
        tb = (hi - ov) / dv
        if ta > tb:
            ta, tb = tb, ta
        t_min = max(t_min, ta)
        t_max = min(t_max, tb)
        if t_min > t_max:
            return None
    return t_min if t_min >= 0.0 else None


_ISLAND_SIDES = ('FRONT', 'RIGHT', 'BACK', 'LEFT')


def _island_clearances(cage_obj, width, depth, z0, height, scene):
    """Nearest clearance per island side, measured in plan from three
    points along each face outward to walls and other closets. Returns
    {side: (distance, label) | None} - None when a side is open past
    the search reach."""
    mw = cage_obj.matrix_world
    x_axis = (mw.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
    y_axis = (mw.to_3x3() @ Vector((0.0, 1.0, 0.0))).normalized()
    x_axis.z = y_axis.z = 0.0
    obstacles = _clearance_obstacles(scene, cage_obj, z0, z0 + height)
    inset = min(units.inch(2.0), width / 4.0, depth / 4.0)
    faces = {
        'FRONT': (-y_axis, [(x, -depth) for x in
                            (inset, width / 2.0, width - inset)]),
        'BACK': (y_axis, [(x, 0.0) for x in
                          (inset, width / 2.0, width - inset)]),
        'LEFT': (-x_axis, [(0.0, -y) for y in
                           (inset, depth / 2.0, depth - inset)]),
        'RIGHT': (x_axis, [(width, -y) for y in
                           (inset, depth / 2.0, depth - inset)]),
    }
    result = {}
    for side, (normal, points) in faces.items():
        best = None
        best_label = ""
        for px, py in points:
            origin = mw @ Vector((px, py, 0.0))
            origin.z = 0.0
            for rect in obstacles:
                t = _ray_rect_distance(origin, normal, rect)
                if t is not None and t <= const.CLEARANCE_MAX_REACH:
                    if best is None or t < best:
                        best = t
                        best_label = rect[5]
        result[side] = (best, best_label) if best is not None else None
    return result


def _detect_corner_closet_neighbor(root_obj):
    """Find closet starters on adjacent perpendicular walls that meet
    root_obj at its wall's corners. Returns a list of
    ``(neighbor, placed_end, gap)`` tuples - one per qualifying end, so
    a closet filling a wall between two occupied corners yields both -
    where ``placed_end`` is which end of the placed starter faces that
    corner ('LEFT' = its low-x end) and ``gap`` is the current distance
    between that end and the neighbor's intrusion boundary on this
    wall. Empty list when nothing qualifies.

    Adapted from face_frame's _detect_blind_corner_neighbor, reduced to
    what closets need: square (~90 deg) corners only, closet-starter
    neighbors only. L-shelf corner units resolve the corner themselves,
    so they never qualify as a neighbor. Gates mirror face_frame: the
    neighbor must share a height band with the placed starter and have
    a footprint corner near the wall corner (a far closet on the same
    adjacent wall projects the same intrusion, so intrusion alone can't
    disambiguate), and the placed starter's corner-side edge must sit at
    the wall end or at the intrusion boundary (within 1")."""
    matches = []
    wall = root_obj.parent
    if wall is None or 'IS_WALL_BP' not in wall:
        return matches
    try:
        wall_geo = hb_types.GeoNodeWall(wall)
        wall_length = wall_geo.get_input('Length')
    except Exception:
        return matches

    sp = root_obj.hb_closet_starter
    cab_left = root_obj.location.x
    cab_right = cab_left + sp.width
    our_z0 = root_obj.matrix_world.translation.z
    our_z1 = our_z0 + sp.height

    EDGE_TOL = units.inch(1.0)
    ANGLE_TOL_DEG = 5.0
    CORNER_NEAR_TOL = units.inch(8.0)
    Z_TOL = units.inch(0.25)
    our_inv = wall.matrix_world.inverted()

    for direction in ('left', 'right'):
        adj_node = wall_geo.get_connected_wall(direction=direction,
                                               include_loop_seam=True)
        if adj_node is None:
            continue

        # Square-corner gate on the walls' length axes.
        a_axis = wall.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
        b_axis = adj_node.obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
        a_axis.z = 0.0
        b_axis.z = 0.0
        if a_axis.length < 1e-8 or b_axis.length < 1e-8:
            continue
        a_axis.normalize()
        b_axis.normalize()
        cos = max(-1.0, min(1.0, a_axis.dot(b_axis)))
        if abs(math.degrees(math.acos(cos)) - 90.0) > ANGLE_TOL_DEG:
            continue

        corner_local = Vector(
            (wall_length if direction == 'right' else 0.0, 0.0))
        best_obj = None
        best_intrusion = 0.0
        for child in adj_node.obj.children:
            if child.get('obj_x') or child.get('IS_2D_ANNOTATION'):
                continue
            if types_closets.TAG_STARTER_CAGE not in child:
                continue
            if str(child.get('CLASS_NAME', '')).startswith('LShelf'):
                continue
            try:
                geo = hb_types.GeoNodeObject(child)
                child_w = geo.get_input('Dim X')
                child_d = geo.get_input('Dim Y')
                child_h = geo.get_input('Dim Z')
            except Exception:
                continue
            child_z0 = child.matrix_world.translation.z
            if not (our_z0 < child_z0 + child_h - Z_TOL
                    and child_z0 < our_z1 - Z_TOL):
                continue
            local_corners = [
                Vector((0.0, 0.0, 0.0)),
                Vector((child_w, 0.0, 0.0)),
                Vector((0.0, -child_d, 0.0)),
                Vector((child_w, -child_d, 0.0)),
            ]
            corners_our = [our_inv @ (child.matrix_world @ c)
                           for c in local_corners]
            if min((c.xy - corner_local).length
                   for c in corners_our) > CORNER_NEAR_TOL:
                continue
            if direction == 'left':
                intrusion = max(
                    (c.x for c in corners_our if c.x > 0), default=0.0)
            else:
                intrusion = max(
                    (wall_length - c.x for c in corners_our
                     if c.x < wall_length),
                    default=0.0)
            if intrusion > best_intrusion:
                best_intrusion = intrusion
                best_obj = child
        if best_obj is None:
            continue

        if direction == 'left':
            gap = cab_left - best_intrusion
            qualifies = (cab_left <= EDGE_TOL or abs(gap) <= EDGE_TOL)
        else:
            gap = (wall_length - best_intrusion) - cab_right
            qualifies = (cab_right >= wall_length - EDGE_TOL
                         or abs(gap) <= EDGE_TOL)
        if not qualifies:
            continue
        placed_end = 'LEFT' if direction == 'left' else 'RIGHT'
        matches.append((best_obj, placed_end, max(gap, 0.0)))
    return matches


# ---------------------------------------------------------------------------
# Selection mode toggle
# ---------------------------------------------------------------------------
class hb_closets_OT_toggle_mode(bpy.types.Operator):
    """Apply visibility/highlighting for the current closet selection
    mode. Mirrors the face_frame toggle_mode operator, scoped to
    closet-tagged objects."""
    bl_idname = "hb_closets.toggle_mode"
    bl_label = "Toggle Closet Selection Mode"
    bl_description = "Highlight objects matching the current closet selection mode"

    search_obj_name: bpy.props.StringProperty(name="Search Object Name", default="")  # type: ignore

    MODE_TAGS = {
        'Starters': types_closets.TAG_STARTER_CAGE,
        'Bays': types_closets.TAG_BAY_CAGE,
        'Openings': types_closets.TAG_OPENING_CAGE,
    }
    # A corner unit's stand-ins for a bay and an opening show in the
    # same modes as the real ones.
    MODE_EXTRA_TAGS = {
        'Bays': types_closets.TAG_CORNER_BAY_CAGE,
        'Openings': types_closets.TAG_CORNER_OPENING_CAGE,
    }

    def _matches_mode(self, obj, mode):
        if mode == 'Parts':
            # Parts render at default color (the execute() off-path), but
            # the mode is still readable for selection scoping elsewhere.
            return False
        tag = self.MODE_TAGS.get(mode)
        if tag is None:
            return False
        extra = self.MODE_EXTRA_TAGS.get(mode)
        return tag in obj or (extra is not None and extra in obj)

    def _toggle_one(self, obj, mode):
        # Never touch scene geometry outside the closet hierarchy.
        if any(t in obj for t in ('IS_WALL_BP', 'IS_ENTRY_DOOR_BP',
                                  'IS_WINDOW_BP', 'IS_CUTTING_OBJ',
                                  'IS_2D_ANNOTATION')):
            return
        if obj.get('hb_part_role') in (
                types_closets.PART_ROLE_ACCESSORY,
                types_closets.PART_ROLE_ACCESSORY_BLOCK):
            # The block is a stand-in for a model that is not
            # installed: it is red so that it reads as missing at a
            # glance, and this pass does not get to paint that out.
            # The cage is the accessory itself - the box a person
            # clicks on and sees selected. This pass hides every cage
            # it does not recognise, and it recognises starters, bays
            # and openings only, so an accessory left to it would be
            # hidden in every mode and never brought back.
            return
        if types_closets.find_starter_root(obj) is None:
            return
        if self._matches_mode(obj, mode):
            toggle_cabinet_color(obj, True,
                                 type_name=self.MODE_TAGS.get(mode, ''),
                                 dont_show_parent=False)
        else:
            toggle_cabinet_color(obj, False,
                                 type_name=self.MODE_TAGS.get(mode, ''))
            # That pass hands every part back the plain colour, which
            # would paint out the fixed shelves and the finished ends.
            # They are put back afterwards so the marking survives a
            # change of selection mode.
            marker = types_closets.part_marker_color(obj)
            if marker is not None:
                obj.color = marker

    def execute(self, context):
        props = context.scene.hb_closets
        mode = props.closet_selection_mode
        # Master toggle off (or Parts mode) routes everything through the
        # "not highlighted" branch: parts at default render, cages hidden.
        if not props.closet_selection_mode_enabled or mode == 'Parts':
            mode = '__off__'

        if self.search_obj_name and self.search_obj_name in bpy.data.objects:
            root_obj = bpy.data.objects[self.search_obj_name]
            self._toggle_one(root_obj, mode)
            for child in root_obj.children_recursive:
                self._toggle_one(child, mode)
        else:
            for obj in context.scene.objects:
                self._toggle_one(obj, mode)

        bpy.ops.object.select_all(action='DESELECT')
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Placement modal
# ---------------------------------------------------------------------------
def _flip_bay_swing(bay):
    """LEFT<->RIGHT flip of a bay-wide front's swing, the front face's
    and a double island's back face's alike; DOUBLE, LIFT_UP and empty
    values pass through unchanged."""
    bp = bay.hb_closet_bay
    for attr in ('door_swing', 'back_door_swing'):
        swing = getattr(bp, attr)
        if swing == 'LEFT':
            setattr(bp, attr, 'RIGHT')
        elif swing == 'RIGHT':
            setattr(bp, attr, 'LEFT')


def _clear_front_open_state(opening, role):
    """Hand a front back to the opening's open percentage by dropping the
    answer a click in Open Door mode left on it."""
    key = ('hb_door_open' if role == types_closets.PART_ROLE_DOOR
           else 'hb_drawer_open')
    for child in opening.children:
        if child.get('hb_part_role') == role and key in child:
            del child[key]


def _flip_opening_swing(opening):
    """LEFT<->RIGHT flip of an opening's door swing; DOUBLE and no-door
    openings pass through unchanged."""
    op = opening.hb_closet_opening
    if op.door_swing == 'LEFT':
        op.door_swing = 'RIGHT'
    elif op.door_swing == 'RIGHT':
        op.door_swing = 'LEFT'


def _mirror_starter_config(root):
    """Flip a duplicated starter's configuration left<->right: reverse
    the bay order (bay widths and contents travel with their bays) and
    flip every LEFT/RIGHT door swing, bay-wide and per-opening. Shared
    panels, rods, shelves, and fronts regenerate on the recalc."""
    bays = sorted(
        [c for c in root.children if c.get(types_closets.TAG_BAY_CAGE)],
        key=lambda c: c.get('hb_bay_index', 0))
    n = len(bays)
    for i, bay in enumerate(bays):
        bay['hb_bay_index'] = n - 1 - i
        bay.hb_closet_bay.bay_index = n - 1 - i
        _flip_bay_swing(bay)
        for child in bay.children:
            if child.get(types_closets.TAG_OPENING_CAGE):
                _flip_opening_swing(child)
    types_closets.recalculate_closet_starter(root)


def _dispatch_name_for_starter(src):
    """Library name whose class matches the source root's CLASS_NAME,
    so duplicate-mode lookups resolve to the same starter class."""
    cls_name = src.get('CLASS_NAME', '')
    for name, cls in types_closets.CLOSET_NAME_DISPATCH.items():
        if cls.__name__ == cls_name:
            return name
    return None


# Stack highlight: while a hanging starter is over a base or tall
# starter, the top it will stand on is washed in the snap colour and
# outlined, and a dimension stands up off it reading the bay height the
# stack will get - so it is plain before the click what happens.
STACK_COLOR = (0.30, 0.85, 0.45, 1.0)
STACK_FILL = (0.30, 0.85, 0.45, 0.28)


def _stack_is_tall(base):
    cls = types_closets.WRAP_CLASS_REGISTRY.get(base.get('CLASS_NAME', ''))
    return cls is not None and cls.default_closet_type == 'TALL'


def _stack_top_of_base(base):
    """Root-local Z of what a stack stands on: a base starter's
    countertop top, or a tall starter's panel top - its accent shelf's
    top when it carries one."""
    bsp = base.hb_closet_starter
    if _stack_is_tall(base):
        st = types_closets.run_sizes(base).shelf_thickness
        if bsp.add_top_accent_shelf:
            # A stepped run's accent shelf is cut in pieces at their own
            # tops; a stack stands on the highest of them.
            tops = [c.location.z + st for c in base.children
                    if c.get('hb_part_role')
                    == types_closets.PART_ROLE_ACCENT_SHELF
                    and not c.hide_viewport]
            if tops:
                return max(tops)
        return bsp.height + (st if bsp.add_top_accent_shelf else 0.0)
    return bsp.height + (bsp.countertop_thickness
                         if bsp.include_countertop else 0.0)


def _stack_tall_span(context, base):
    """Run height for a hanging starter stacked on a tall starter: the
    tallest 32mm-system height between the tall's top and the top of
    the wall it stands against, less the installation clearance (no
    wall: the default hanging bay height), no taller than the system
    builds. 0.0 when there is not room for the smallest panel."""
    bottom = (base.matrix_world
              @ Vector((0.0, 0.0, _stack_top_of_base(base)))).z
    wall = base.parent
    room = None
    if wall is not None and 'IS_WALL_BP' in wall:
        try:
            wall_h = float(hb_types.GeoNodeWall(wall).get_input('Height')
                           or 0.0)
        except Exception:
            wall_h = 0.0
        if wall_h > 0.0:
            room = ((wall.matrix_world
                     @ Vector((0.0, 0.0, wall_h))).z - bottom
                    - const.STACK_CEILING_CLEARANCE)
    if room is None:
        room = context.scene.hb_closets.hanging_panel_height
    span = const.snap_system_height_down(
        min(room, const.PANEL_HEIGHT_MAX_MM / 1000.0))
    return span if span >= const.PANEL_MIN_HEIGHT - 1e-6 else 0.0


def _stack_quad(base):
    """World corners of the base's top, at countertop height."""
    bsp = base.hb_closet_starter
    z = _stack_top_of_base(base)
    mw = base.matrix_world
    w, d = bsp.width, bsp.depth
    return [mw @ Vector(c) for c in ((0.0, 0.0, z), (w, 0.0, z),
                                     (w, -d, z), (0.0, -d, z))]


def _draw_stack_highlight(op):
    quad = getattr(op, '_stack_quad_world', None)
    if not quad:
        return
    try:
        import gpu
        from gpu_extras.batch import batch_for_shader
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('NONE')
        shader.bind()
        pts = [tuple(v) for v in quad]
        shader.uniform_float("color", STACK_FILL)
        batch_for_shader(shader, 'TRIS', {"pos": pts},
                         indices=((0, 1, 2), (0, 2, 3))).draw(shader)
        gpu.state.line_width_set(3.0)
        shader.uniform_float("color", STACK_COLOR)
        batch_for_shader(shader, 'LINE_LOOP', {"pos": pts}).draw(shader)
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set('NONE')
    except Exception:
        pass


def _stack_on_countertop(context, root, base):
    """Fit a hanging starter that was placed over a base starter down
    to the base's countertop: every bay takes the tallest 32mm-system
    height that fits between the hanging top and the countertop, and
    the panels extend the remainder so they stand on the countertop.
    A backsplash on the base is turned off: the panels stand where it
    would run. Nothing is linked - changing the base later leaves this
    as it is."""
    bsp = base.hb_closet_starter
    if bsp.include_backsplash:
        bsp.include_backsplash = False
    context.view_layer.update()
    top_of_base = bsp.height + (bsp.countertop_thickness
                                if bsp.include_countertop else 0.0)
    ctop_z = (base.matrix_world @ Vector((0.0, 0.0, top_of_base))).z
    sp = root.hb_closet_starter
    top_z = (root.matrix_world @ Vector((0.0, 0.0, sp.height))).z
    span = top_z - ctop_z
    bay_h = const.snap_system_height_down(span)
    if bay_h < const.PANEL_MIN_HEIGHT:
        return False
    with types_closets.suspend_recalc():
        for bay in root.children:
            if not bay.get(types_closets.TAG_BAY_CAGE):
                continue
            bp = bay.hb_closet_bay
            bp.unlock_height = True
            bp.height = bay_h
        sp.extend_panels_to_countertop = True
        sp.extend_panel_amount = max(span - bay_h, 0.0)
    types_closets.recalculate_closet_starter(root)
    return True


def _match_corner_footprint(root, base):
    """A corner stacked on a tall corner takes its footprint: size,
    wing depths and the wall its back partition stands against, so the
    two read as one unit."""
    sp = root.hb_closet_starter
    bsp = base.hb_closet_starter
    with types_closets.suspend_recalc():
        sp.width = bsp.width
        sp.depth = bsp.depth
        sp.l_left_depth = bsp.l_left_depth
        sp.l_right_depth = bsp.l_right_depth
        sp.l_back_width = bsp.l_back_width
        sp.l_flip_partition = bsp.l_flip_partition


def _stack_on_tall(context, root, span, base):
    """Fit a hanging starter that was placed on top of a tall starter:
    the run and every bay take the stack height, so the whole unit
    stands on the tall's top (its accent shelf, when it has one). The
    two stay whole units - each keeps its own top and bottom - and
    nothing is linked."""
    sp = root.hb_closet_starter
    # A hanging run grows down from its top on a height change; this
    # one was placed by its bottom, so it must stay standing on the tall.
    z = root.location.z
    with types_closets.suspend_recalc():
        sp.height = span
        for bay in root.children:
            if not bay.get(types_closets.TAG_BAY_CAGE):
                continue
            bp = bay.hb_closet_bay
            bp.unlock_height = True
            bp.height = span
    root['hb_last_height'] = span
    # Remembered so later height edits keep it standing on the tall
    # rather than hanging it down into it.
    root[types_closets.STACKED_ON_KEY] = base.name
    types_closets.recalculate_closet_starter(root)
    root.location.z = z


class hb_closets_OT_place_starter(bpy.types.Operator,
                                  hb_placement.PlacementMixin):
    """Place a closet starter. On a wall the width fills the available
    gap; W or numbers type a width, Up/Down set bay quantity, Left/Right
    type gap-edge offsets, R rotates in free placement, click places,
    Right-click or Esc cancels."""
    bl_idname = "hb_closets.place_starter"
    bl_label = "Place Closet Starter"
    bl_options = {'UNDO'}

    starter_name: bpy.props.StringProperty(
        name="Starter Name", default="Base")  # type: ignore
    bay_qty: bpy.props.IntProperty(
        name="Bay Quantity", default=4,
        min=_BAY_QTY_MIN, max=_BAY_QTY_MAX)  # type: ignore
    source_starter_name: bpy.props.StringProperty(
        name="Source Starter Name",
        description="When set, duplicate this existing starter root "
                    "instead of building a new starter from defaults",
        default="")  # type: ignore
    mirror: bpy.props.BoolProperty(
        name="Mirror",
        description="Duplicate mode only: flip the copy left-to-right "
                    "(bay order and door swings)",
        default=False)  # type: ignore
    discard_source: bpy.props.BoolProperty(
        name="Discard Source",
        description="Duplicate mode only: remove the source when the "
                    "placement ends (a closet loaded from the library)",
        default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    # Live modal state; reset per session in invoke().
    _preview_cage = None
    _array_modifier = None
    _source_obj = None   # duplicate mode: starter root being copied
    _cabinet_width: float = 0.0
    _cabinet_depth: float = 0.0
    _cabinet_height: float = 0.0
    _is_hanging: bool = False
    _fill_mode: bool = True
    _auto_bay_qty: bool = True
    _place_on_front: bool = True
    _free_rotation_z: float = 0.0
    _gap_snap = None
    _gap_wall = None
    _gap_left_boundary: float = 0.0
    _gap_right_boundary: float = 0.0
    _left_offset = None
    _right_offset = None

    # ---------------- lifecycle ----------------

    def invoke(self, context, event):
        # Duplicate mode: resolve the source starter and derive its
        # library name from the stored class so downstream lookups
        # (corner / island / hanging flags) match the source.
        self._source_obj = None
        if self.source_starter_name:
            src = bpy.data.objects.get(self.source_starter_name)
            if src is None or not src.get(types_closets.TAG_STARTER_CAGE):
                self.report({'WARNING'},
                            f"Source starter not found: "
                            f"{self.source_starter_name}")
                return {'CANCELLED'}
            name = _dispatch_name_for_starter(src)
            if name is None:
                self.report({'WARNING'},
                            "Cannot duplicate: unknown starter class")
                return {'CANCELLED'}
            self._source_obj = src
            self.starter_name = name
        cls = types_closets.get_starter_class(self.starter_name)
        if cls is None:
            self.report({'WARNING'}, f"Unknown starter: {self.starter_name}")
            return {'CANCELLED'}

        scene_props = context.scene.hb_closets
        cls_inst = cls()
        self._is_hanging = not cls.floor_mounted
        self._is_corner = bool(getattr(cls, 'is_corner', False))
        # Island placement extras (clearance dims / aisle detents /
        # typed clearance) key off this.
        self._is_island = 'Island' in self.starter_name
        self._is_island_double = 'Double' in self.starter_name
        self._active_clearance_side = 'FRONT'
        self._suppress_detents = False
        self._clearance_anchor = None   # (location, clearance) at typing start
        self._last_clearances = {}
        self._detent_hit = set()
        if self._is_corner:
            # Corner units are fixed-footprint singles: no gap fill, no
            # bay tiling. An L unit is the room's Corner Closet Size
            # square; a corner filler is square to the base depth plus
            # its board (reference Corner_Closet / corner filler Dim X = Y).
            if getattr(cls, 'is_filler', False):
                size = (float(scene_props.default_base_panel_depth)
                        + const.CORNER_FILLER_WIDTH)
            else:
                size = float(scene_props.default_corner_closet_size)
            self._cabinet_width = size
            self._cabinet_depth = size
            self._corner_free_size = (size, size)
            self.bay_qty = 1
        else:
            self._cabinet_width = scene_props.default_closet_width
            self._cabinet_depth = (
                cls.default_depth if cls.default_depth is not None
                else cls_inst._default_depth_for_type(scene_props)
                if hasattr(cls_inst, '_default_depth_for_type')
                else scene_props.default_panel_depth)
        # Auto-fill widths picked up over a wall reset to this off-wall
        # (typed widths persist - they clear fill mode).
        self._default_free_width = self._cabinet_width
        if not self._is_corner:
            # Derive the initial bay count from the width (target 42",
            # no bay > 42"); fill mode recomputes it per wall gap.
            self.bay_qty = types_closets.auto_bay_qty(self._cabinet_width)
        self._cabinet_height = cls_inst.default_height(scene_props)
        # An island drops at its own width even pointed at a wall, as
        # the reference version dropped one (drop_island: fill_on False);
        # F still stretches it.
        self._fill_mode = not self._is_corner and not self._is_island
        self._auto_bay_qty = not self._is_corner
        if self._source_obj is not None:
            # Seed from the source's real dimensions and bay count.
            # Fill starts OFF (the copy keeps its size); F toggles
            # fill-the-gap in the modal. Bay count is pinned so a
            # fill stretches the copied bays rather than re-deriving
            # a quantity. _default_free_width keeps off-wall resets
            # at the source width too.
            sp = self._source_obj.hb_closet_starter
            self._cabinet_width = sp.width
            self._cabinet_depth = sp.depth
            self._cabinet_height = sp.height
            self._default_free_width = self._cabinet_width
            self._fill_mode = False
            self._auto_bay_qty = False
            self.bay_qty = max(1, min(_BAY_QTY_MAX, sum(
                1 for c in self._source_obj.children
                if c.get(types_closets.TAG_BAY_CAGE))))
        self._place_on_front = True
        self._free_rotation_z = 0.0
        self._gap_snap = None
        self._gap_wall = None
        self._left_offset = None
        self._right_offset = None

        self._create_preview_cage(context)

        cage_obj = self._preview_cage.obj
        cursor_loc = context.scene.cursor.location
        cage_obj.location.x = cursor_loc.x
        cage_obj.location.y = cursor_loc.y
        if self._source_obj is not None:
            # Keep the source's mounting height (custom hang heights)
            # instead of the scene default.
            cage_obj.location.z =                 self._source_obj.matrix_world.translation.z
        else:
            cage_obj.location.z = self._mount_z(scene_props)

        self.init_placement(context)
        if self.region is None:
            self._delete_preview()
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        self.register_placement_object(cage_obj)
        self.add_placement_dim_handler(context)

        context.window_manager.modal_handler_add(self)
        self._update_header(context)
        return {'RUNNING_MODAL'}

    def _mount_z(self, scene_props):
        if self._is_hanging:
            return scene_props.hanging_top_height - self._cabinet_height
        return 0.0

    def _create_preview_cage(self, context):
        """Wireframe cage: one bay cell arrayed bay_qty times, extending
        -Y from origin like the starter itself. HB_CURRENT_DRAW_OBJ keeps
        it out of hb_snap raycasts."""
        cage = hb_types.GeoNodeCage()
        cage.create('ClosetPlacementPreview')
        cage.set_input('Dim X', self._cabinet_width / max(self.bay_qty, 1))
        cage.set_input('Dim Y', self._cabinet_depth)
        cage.set_input('Dim Z', self._cabinet_height)
        cage.set_input('Mirror Y', True)

        mod = cage.obj.modifiers.new(name='BayQty', type='ARRAY')
        mod.use_relative_offset = True
        mod.relative_offset_displace = (1, 0, 0)
        mod.use_constant_offset = False
        mod.count = self.bay_qty

        cage.obj.display_type = 'WIRE'
        cage.obj.show_in_front = True
        cage.obj['HB_CURRENT_DRAW_OBJ'] = True

        self._preview_cage = cage
        self._array_modifier = mod

    def _update_cage(self):
        if self._preview_cage is None:
            return
        cell_width = self._cabinet_width / max(self.bay_qty, 1)
        self._preview_cage.set_input('Dim X', cell_width)
        if self._array_modifier is not None:
            self._array_modifier.count = self.bay_qty

    def _delete_preview(self):
        if self._preview_cage is not None:
            obj = self._preview_cage.obj
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except ReferenceError:
                pass
        self._preview_cage = None
        self._array_modifier = None
        self.placement_objects = []

    def cancel(self, context):
        # The window manager can end the modal without an event (file
        # load, window closed): never leave the highlight drawing, nor a
        # library closet's hidden source behind.
        self._clear_stack_highlight()
        self.remove_placement_dim_handler()
        try:
            self._discard_library_source()
        except Exception:
            pass

    def _discard_library_source(self):
        """Remove a library closet's appended source once its placement
        is over - it was only there to be copied."""
        src = self._source_obj
        if not self.discard_source or src is None:
            return
        try:
            if src.name in bpy.data.objects:
                types_closets._remove_part_tree(src)
        except ReferenceError:
            pass
        self._source_obj = None

    def _cancel(self, context):
        self._discard_library_source()
        self._clear_stack_highlight()
        self.remove_placement_dim_handler()
        self._delete_preview()
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')
        return {'CANCELLED'}

    # ---------------- typed input integration ----------------

    def get_default_typing_target(self):
        return hb_placement.TypingTarget.WIDTH

    def on_typed_value_changed(self):
        if not self.typed_value:
            return
        parsed = self.parse_typed_distance()
        if parsed is None:
            return
        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed > 0:
                self._apply_width(parsed, fill_mode=False)
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            if parsed >= 0 and self._gap_wall is not None:
                old = self._left_offset
                self._left_offset = parsed
                self._reposition_with_offsets(bpy.context)
                self._left_offset = old
            elif (parsed >= 0 and self._gap_wall is None
                    and getattr(self, '_is_island', False)):
                self._apply_island_clearance(bpy.context, parsed)
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            if parsed >= 0 and self._gap_wall is not None:
                old = self._right_offset
                self._right_offset = parsed
                self._reposition_with_offsets(bpy.context)
                self._right_offset = old

    def apply_typed_value(self):
        parsed = self.parse_typed_distance()
        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed is not None and parsed > 0:
                self._apply_width(parsed, fill_mode=False)
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            if parsed is not None and parsed >= 0 and self._gap_wall is not None:
                self._left_offset = parsed
                self._right_offset = None
                self._gap_snap = None
                self._reposition_with_offsets(bpy.context)
            elif (parsed is not None and parsed >= 0
                    and self._gap_wall is None
                    and getattr(self, '_is_island', False)):
                self._apply_island_clearance(bpy.context, parsed)
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            if parsed is not None and parsed >= 0 and self._gap_wall is not None:
                self._right_offset = parsed
                self._left_offset = None
                self._gap_snap = None
                self._reposition_with_offsets(bpy.context)
        self.stop_typing()

    def _unfilled_width(self):
        """The width a drop goes back to with fill off: a copy's own
        width, else the starter's default."""
        if self._source_obj is not None:
            return self._source_obj.hb_closet_starter.width
        return self._default_free_width

    def _apply_width(self, width, fill_mode):
        """Set the preview width. fill_mode=False is the typed path (the
        next wall hover must not overwrite it); True is the auto-fill
        path where width follows the wall gap."""
        if getattr(self, '_is_corner', False):
            return  # fixed footprint
        if abs(width - self._cabinet_width) < 1e-5 and fill_mode == self._fill_mode:
            return
        self._cabinet_width = width
        self._fill_mode = fill_mode
        if self._auto_bay_qty:
            new_qty = types_closets.auto_bay_qty(width)
            if new_qty != self.bay_qty:
                self.bay_qty = new_qty
        self._update_cage()
        if not fill_mode and self.hit_location is not None:
            self._position_from_hit(bpy.context)

    def _handle_offset_arrow(self, context, side):
        """Left/Right arrow: start typing a gap-edge offset."""
        target = (hb_placement.TypingTarget.OFFSET_X if side == 'LEFT'
                  else hb_placement.TypingTarget.OFFSET_RIGHT)
        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.typed_value:
                self.apply_typed_value()
            self.typed_value = ""
            self.typing_target = target
            self.placement_state = hb_placement.PlacementState.TYPING
        else:
            self.start_typing(target)
        self._update_header(context)

    def _reposition_with_offsets(self, context):
        """Place the cage using per-side effective offsets from the
        true gap edges: a typed offset wins on ITS side; the other side
        keeps its automatic inside-corner pull-off. In fill mode the
        offsets TRIM the fill, so the starter shrinks and still reaches
        each side's effective edge; a typed width is preserved and only
        shifts (anchored to the typed side)."""
        if self._gap_wall is None:
            return
        if self._left_offset is None and self._right_offset is None:
            return
        gap_start = self._gap_left_boundary
        gap_end = self._gap_right_boundary
        left = (self._left_offset if self._left_offset is not None
                else getattr(self, '_auto_left_inset', 0.0))
        right = (self._right_offset if self._right_offset is not None
                 else getattr(self, '_auto_right_inset', 0.0))
        span = max(gap_end - gap_start - left - right, units.inch(1.0))
        if self._fill_mode:
            width = span
            self._apply_width(width, fill_mode=True)
        else:
            width = min(self._cabinet_width, span)
        if self._right_offset is not None and self._left_offset is None:
            placement_x = gap_end - right - width
        else:
            placement_x = gap_start + left
        self._place_cage_on_wall(context, self._gap_wall, placement_x, width,
                                 gap_start, gap_end)

    def _corner_insets(self, wall, wall_geo, wall_length, wall_thickness,
                       on_front=None):
        """(left, right) automatic pull-offs for INSIDE corners on the
        placement side. A connected wall only earns the pull-off when
        it extends into the half-space the closet occupies (front:
        -Y; back: beyond the wall thickness) - outside corners and
        open ends need no relief. Tested via the connected wall's far
        endpoint in this wall's local frame, so any wall angle works."""
        if on_front is None:
            on_front = self._place_on_front
        insets = [0.0, 0.0]
        inv = wall.matrix_world.inverted()
        for i, direction in enumerate(('left', 'right')):
            try:
                node = wall_geo.get_connected_wall(
                    direction=direction, include_loop_seam=True)
                if node is None:
                    continue
                adj = node.obj
                adj_len = hb_types.GeoNodeWall(adj).get_input('Length')
                a = inv @ adj.matrix_world.translation
                b = inv @ (adj.matrix_world
                           @ Vector((adj_len, 0.0, 0.0)))
                corner = Vector((0.0 if direction == 'left'
                                 else wall_length, 0.0, 0.0))
                far = a if (a - corner).length > (b - corner).length else b
                if on_front:
                    inside = far.y < -1e-4
                else:
                    inside = far.y > wall_thickness + 1e-4
                if inside:
                    insets[i] = const.CORNER_PULL_OFF
            except Exception:
                continue
        return insets

    def _opening_insets(self, wall, gap_start, gap_end, z0, height):
        """(left, right) automatic 1/2" pull-offs where the gap edge is
        the casing of a door or window beside the run - the reference held a
        closet that far off one unless an offset was typed
        (left/right_window_door_offset). Only an
        opening the run actually meets counts: one a low run passes
        under does not bound it."""
        tol = units.inch(0.25)
        insets = [0.0, 0.0]
        for child in wall.children:
            if not ('IS_ENTRY_DOOR_BP' in child or 'IS_WINDOW_BP' in child):
                continue
            try:
                geo = hb_types.GeoNodeObject(child)
                w = geo.get_input('Dim X')
                h = geo.get_input('Dim Z')
            except Exception:
                continue
            cz = child.location.z
            if not (z0 < cz + h and cz < z0 + height):
                continue
            x0 = child.location.x
            if abs(gap_start - (x0 + w)) <= tol:
                insets[0] = const.CORNER_PULL_OFF
            if abs(gap_end - x0) <= tol:
                insets[1] = const.CORNER_PULL_OFF
        return insets

    # ---------------- positioning ----------------

    def _position_from_hit(self, context):
        if self.hit_location is None:
            return
        base = self._stack_target()
        if base is not None:
            self._position_stacked(context, base)
            return
        self._set_stack_base(context, None)
        wall = _detect_wall(self, context)
        if wall is not None:
            self._position_on_wall(context, wall)
            return
        self._position_free(context)

    # -- Stacking a hanging starter over a base or tall starter ---------
    # With the cursor over a base or tall starter, a hanging starter
    # snaps onto it: same wall, side, left edge and width. Over a base,
    # its bays are sized down to the 32mm height that fits between its
    # top and the base's countertop, and its panels extend the rest of
    # the way down to sit on the countertop. Over a tall, the whole
    # unit sits on the tall's top and rises to the tallest 32mm height
    # that fits under the top of the wall.

    def _stack_target(self):
        """The base starter under the cursor, when a hanging starter is
        being placed over one; else None. An upper corner unit stacks
        on a tall corner unit only, and a run only on a run."""
        if not self._is_hanging or self.source_starter_name:
            return None
        corner = bool(getattr(self, '_is_corner', False))
        obj = self.hit_object
        while obj is not None and not obj.get(types_closets.TAG_STARTER_CAGE):
            obj = obj.parent
        if obj is None or obj is self._preview_cage.obj:
            return None
        cls = types_closets.WRAP_CLASS_REGISTRY.get(obj.get('CLASS_NAME', ''))
        if cls is None or bool(getattr(cls, 'is_corner', False)) != corner:
            return None
        if corner and getattr(cls, 'is_filler', False):
            return None
        if cls.default_closet_type == 'TALL':
            if _stack_tall_span(bpy.context, obj) <= 0.0:
                return None
            return obj
        if corner:
            return None
        if not cls.has_countertop or cls.default_closet_type != 'BASE':
            return None
        return obj

    def _fit_corner_preview(self, width, depth):
        """A corner's footprint is fixed, so the stack sets it directly:
        the tall corner's when over one, the free size again off it."""
        self._cabinet_width = width
        self._cabinet_depth = depth
        if self._preview_cage is not None:
            self._preview_cage.set_input('Dim X', width)
            self._preview_cage.set_input('Dim Y', depth)

    def _set_stack_base(self, context, base):
        name = base.name if base is not None else ""
        if name == getattr(self, '_stack_base_name', ""):
            return
        self._stack_base_name = name
        if base is not None:
            self._stack_quad_world = _stack_quad(base)
            if getattr(self, '_stack_handle', None) is None:
                self._stack_handle = bpy.types.SpaceView3D.draw_handler_add(
                    _draw_stack_highlight, (self,), 'WINDOW', 'POST_VIEW')
        else:
            self._clear_stack_highlight()
            if self._preview_cage is not None:
                self._preview_cage.set_input('Dim Z', self._cabinet_height)
            free = getattr(self, '_corner_free_size', None)
            if getattr(self, '_is_corner', False) and free is not None:
                self._fit_corner_preview(*free)
        self._update_header(context)
        if context.area is not None:
            context.area.tag_redraw()

    def _clear_stack_highlight(self):
        self._stack_quad_world = None
        handle = getattr(self, '_stack_handle', None)
        if handle is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
            except Exception:
                pass
        self._stack_handle = None

    def _position_stacked(self, context, base):
        cage_obj = self._preview_cage.obj
        if cage_obj.parent is not base.parent:
            cage_obj.parent = base.parent
            cage_obj.matrix_parent_inverse = base.matrix_parent_inverse.copy()
        cage_obj.location.x = base.location.x
        cage_obj.location.y = base.location.y
        cage_obj.rotation_euler = base.rotation_euler.copy()
        tall = _stack_is_tall(base)
        if tall:
            # On top of the tall: the cage stands on it at stack height.
            span = _stack_tall_span(context, base)
            cage_obj.location.z = base.location.z + _stack_top_of_base(base)
            self._preview_cage.set_input('Dim Z', span)
        else:
            cage_obj.location.z = (base.location.z
                                   + self._mount_z(context.scene.hb_closets))
            self._preview_cage.set_input('Dim Z', self._cabinet_height)
        if getattr(self, '_is_corner', False):
            self._fit_corner_preview(base.hb_closet_starter.width,
                                     base.hb_closet_starter.depth)
        else:
            self._apply_width(base.hb_closet_starter.width, fill_mode=True)
        self._place_on_front = abs(base.rotation_euler.z) < 1e-3
        self._gap_wall = None
        self._set_stack_base(context, base)
        self._stack_quad_world = _stack_quad(base)
        # Up off the countertop's front-left corner to the hanging top,
        # labelled with the bay height the stack will get.
        mw = base.matrix_world
        bsp = base.hb_closet_starter
        z0 = _stack_top_of_base(base)
        if not tall:
            span = (self._mount_z(context.scene.hb_closets)
                    + self._cabinet_height - z0)
        bay_h = const.snap_system_height_down(span)
        self._placement_dim_specs = []
        if span > 0.0:
            text = "Stacks on %s: bays %s" % (
                "tall" if tall else "countertop",
                units.unit_to_string(context.scene.unit_settings, bay_h))
            self._placement_dim_specs.append(hb_placement.PlacementDimSpec(
                mw @ Vector((0.0, -bsp.depth, z0)),
                mw @ Vector((0.0, -bsp.depth, z0 + span)),
                text, STACK_COLOR))
        if context.area is not None:
            context.area.tag_redraw()

    def _position_corner_on_wall(self, context, wall, wall_length, cursor_x):
        """A corner L unit or corner filler on a wall follows the cursor
        along it the way the reference version's drop_corner did: the cursor
        is its left edge; it snaps to the left end of the free gap under
        the cursor, to the gap's center, to the right end when it would
        run past it, or else to the grid, and butts against a
        closet or cabinet beside it rather than running into it. In the
        right half of the wall it turns -90 so its wings hug that end;
        in the left half it stands square with its corner at its left
        edge."""
        cage_obj = self._preview_cage.obj
        size = self._cabinet_width
        try:
            wall_thickness = hb_types.GeoNodeWall(wall).get_input('Thickness')
        except Exception:
            wall_thickness = 0.0
        try:
            gap_start, gap_end, _snap = self.find_placement_gap_by_side(
                wall, cursor_x, size, True, wall_thickness,
                object_z_start=cage_obj.location.z,
                object_height=self._preview_cage.get_input('Dim Z'),
                object_depth=self._preview_cage.get_input('Dim Y'),
                exclude_obj=cage_obj)
        except Exception:
            gap_start = gap_end = None
        if gap_start is None:
            gap_start, gap_end = 0.0, wall_length
        gap_width = gap_end - gap_start

        # Snapping the way the reference's drop_corner did: the cursor is the
        # unit's LEFT edge on the snap grid. Within 5" of the left end
        # of the gap it pulls to it; running past the right end it stops
        # there (before the center is tried, or a short wall could never
        # take it in its right corner); with the cursor within 5" of the
        # gap's center it centers; anywhere else it stands where the
        # cursor is.
        tol = units.inch(5.0)
        grid_x = hb_snap.snap_value_to_grid(
            cursor_x, context.scene.unit_settings)
        if (cursor_x - gap_start) < tol:
            self._gap_snap = 'LEFT'
        elif gap_end - (grid_x + size) <= 0.0:
            self._gap_snap = 'RIGHT'
        elif abs((gap_start + gap_end) / 2.0 - cursor_x) < tol:
            self._gap_snap = 'CENTER'
        else:
            self._gap_snap = None

        if self._gap_snap == 'LEFT':
            placement_x = gap_start
        elif self._gap_snap == 'RIGHT':
            placement_x = gap_end - size
        elif self._gap_snap == 'CENTER':
            placement_x = gap_start + (gap_width - size) / 2.0
        else:
            placement_x = grid_x
        # Never past what it butts against (a gap narrower than the unit
        # leaves it at the gap's left end).
        placement_x = max(gap_start, min(placement_x, gap_end - size))

        # Over a window, cabinet or closet it clears in height, the
        # unit centers on it instead (reference drop_corner).
        over = self._center_target(wall, wall_thickness,
                                   cage_obj.location.z,
                                   self._preview_cage.get_input('Dim Z'))
        # Held inside the free gap there; where it does not fit the
        # unit keeps the placement worked out above.
        found = (self._centered_x(wall, over, size, True)
                 if over is not None else None)
        if found is not None:
            placement_x, gap_start, gap_end = found
            self._gap_snap = 'CENTER'

        cage_obj.location.y = 0.0
        if self._corner_turns_right(wall, wall_length, wall_thickness,
                                    placement_x, size):
            cage_obj.location.x = placement_x + size
            cage_obj.rotation_euler = (0, 0, math.radians(-90))
        else:
            cage_obj.location.x = placement_x
            cage_obj.rotation_euler = (0, 0, 0)
        self._gap_wall = None
        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_thickness, gap_start, gap_end,
            placement_x, size)
        if context.area is not None:
            context.area.tag_redraw()

    def _corner_turns_right(self, wall, wall_length, wall_thickness,
                            placement_x, size):
        """True when a corner unit at `placement_x` stands with its back
        corner toward the wall's right end (turned -90) rather than its
        left. Against one end of the wall it always faces that end,
        however short the wall is. Reaching both ends it takes the one
        where another wall turns in. Anywhere else it turns in the right
        half of the wall, as the reference's drop_corner did (left edge
        past half the wall's length)."""
        tol = units.inch(0.125)
        at_left = placement_x <= tol
        at_right = placement_x + size >= wall_length - tol
        if at_left != at_right:
            return at_right
        if at_left and at_right:
            # Corner units only go on the front of a wall, whichever
            # side the cursor was last on.
            left, right = self._corner_insets(
                wall, hb_types.GeoNodeWall(wall), wall_length,
                wall_thickness, on_front=True)
            return right > 0.0 and left <= 0.0
        return placement_x > wall_length / 2.0

    # -- Centering a starter over what is under it ----------------------
    # Over a cabinet, appliance, window or closet on the wall that it
    # clears in height, any starter - base, tall or hanging - and a
    # corner unit centers itself on that thing at its default width
    # rather than filling the gap (reference drop_starter / drop_corner: a
    # cage under the cursor with no height collision snaps the drop to
    # the cage's center).

    _CENTER_MARKERS = hb_placement.CABINET_MARKERS | {'IS_WINDOW_BP'}

    def _center_target(self, wall, wall_thickness, z_start, height):
        """The wall-hung object under the cursor a starter or corner
        centers on, or None."""
        if self._preview_cage is None or getattr(self, '_is_island', False):
            return None
        # A corner unit only goes on the front of a wall.
        on_front = (True if getattr(self, '_is_corner', False)
                    else self._place_on_front)
        obj = self.hit_object
        while obj is not None and obj.parent is not wall:
            obj = obj.parent
        if (obj is None or obj is self._preview_cage.obj
                or not any(m in obj for m in self._CENTER_MARKERS)):
            return None
        try:
            geo = hb_types.GeoNodeObject(obj)
            width = float(geo.get_input('Dim X'))
            obj_h = float(geo.get_input('Dim Z'))
        except Exception:
            return None
        if width <= 0.0:
            return None
        if 'IS_WINDOW_BP' not in obj:
            # Only something on the side being placed on; a window goes
            # through the wall, so it counts from either side.
            if (obj.location.y < wall_thickness / 2.0) != on_front:
                return None
        z0 = obj.location.z
        if z_start < z0 + obj_h - 1e-4 and z0 < z_start + height - 1e-4:
            return None   # they clash in height
        return obj

    def _centered_x(self, wall, target, width, on_front):
        """Where a unit `width` wide centered on `target` goes, held
        inside the free gap at that spot so it never runs into what is
        beside it - or None when the gap is narrower than the unit,
        which leaves the usual placement to it."""
        geo = hb_types.GeoNodeObject(target)
        t_width = float(geo.get_input('Dim X'))
        # A cabinet hung on the back of the wall is rotated about its
        # right end, so its left edge is its origin less its width.
        t_x = target.location.x
        if abs(target.rotation_euler.z) > 1e-3 and 'IS_WINDOW_BP' not in target:
            t_x -= t_width
        placement_x = t_x + (t_width - width) / 2.0
        cage = self._preview_cage
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_thickness = wall_geo.get_input('Thickness')
            wall_length = wall_geo.get_input('Length')
        except Exception:
            wall_thickness = wall_length = 0.0
        try:
            gap_start, gap_end, _snap = self.find_placement_gap_by_side(
                wall, t_x + t_width / 2.0, width, on_front, wall_thickness,
                object_z_start=cage.obj.location.z,
                object_height=cage.get_input('Dim Z'),
                object_depth=cage.get_input('Dim Y'),
                exclude_obj=cage.obj)
        except Exception:
            gap_start = gap_end = None
        if gap_start is None:
            gap_start, gap_end = 0.0, wall_length
        if gap_end - gap_start < width - 1e-6:
            return None
        return (max(gap_start, min(placement_x, gap_end - width)),
                gap_start, gap_end)

    def _position_centered_over(self, context, wall, target):
        """Center the starter on `target` at its default width. In fill
        mode too: the reference tested the cage under the cursor before its fill
        branch, so pointing at one centered rather than filled. False
        when it does not fit there, and nothing is changed."""
        width = (self._unfilled_width() if self._fill_mode
                 else self._cabinet_width)
        found = self._centered_x(wall, target, width, self._place_on_front)
        if found is None:
            return False
        placement_x, gap_start, gap_end = found
        if self._fill_mode:
            self._apply_width(width, fill_mode=True)
        width = self._cabinet_width
        self._gap_wall = None
        self._gap_snap = 'CENTER'
        self._place_cage_on_wall(context, wall, placement_x, width,
                                 gap_start, gap_end)
        return True

    def _update_place_on_front(self, context, wall, local_hit_y, wall_thickness):
        """Which side of the wall the cursor is on, with hysteresis. In a
        plan view the raycast often hits the wall TOP face, so project
        the cursor to the floor plane for a usable Y signal."""
        from bpy_extras import view3d_utils
        from mathutils.geometry import intersect_line_plane
        wall_center_y = wall_thickness / 2.0
        region = self.region
        rv3d = region.data if region is not None else None
        if rv3d is None:
            return
        cursor_y = local_hit_y
        if abs(rv3d.view_matrix[2][2]) > _PLAN_VIEW_THRESHOLD:
            view_origin = view3d_utils.region_2d_to_origin_3d(
                region, rv3d, self.mouse_pos)
            view_dir = view3d_utils.region_2d_to_vector_3d(
                region, rv3d, self.mouse_pos)
            floor_point = intersect_line_plane(
                view_origin, view_origin + view_dir * 10000,
                Vector((0, 0, 0)), Vector((0, 0, 1)))
            if floor_point is not None:
                cursor_y = (wall.matrix_world.inverted() @ floor_point).y
        if cursor_y < wall_center_y - _FRONT_BACK_HYSTERESIS:
            self._place_on_front = True
        elif cursor_y > wall_center_y + _FRONT_BACK_HYSTERESIS:
            self._place_on_front = False

    def _position_on_wall(self, context, wall):
        """Parent the cage to the wall; fill or snap within the gap
        between neighbors (shared PlacementMixin gap detection). Corner
        L units skip the gap logic entirely: they snap to the nearer
        wall END and orient so their wings hug both walls (the L fits
        either corner by rotation alone - origin AT the corner, 0 deg
        for the left end, -90 for the right)."""
        cage_obj = self._preview_cage.obj
        if getattr(self, '_is_corner', False):
            try:
                wall_geo = hb_types.GeoNodeWall(wall)
                wall_length = wall_geo.get_input('Length')
            except Exception:
                wall_length = 0.0
            if cage_obj.parent is not wall:
                cage_obj.parent = wall
                cage_obj.matrix_parent_inverse.identity()
            local_hit = wall.matrix_world.inverted() @ self.hit_location
            cage_obj.location.z = self._mount_z(context.scene.hb_closets)
            self._position_corner_on_wall(context, wall, wall_length,
                                          local_hit.x)
            return
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_thickness = wall_geo.get_input('Thickness')
            wall_length = wall_geo.get_input('Length')
        except Exception:
            wall_thickness = 0.0
            wall_length = 0.0

        if cage_obj.parent is not wall:
            cage_obj.parent = wall
            cage_obj.matrix_parent_inverse.identity()

        local_hit = wall.matrix_world.inverted() @ self.hit_location
        cursor_x = local_hit.x
        cage_obj.location.z = self._mount_z(context.scene.hb_closets)

        self._update_place_on_front(context, wall, local_hit.y, wall_thickness)

        cabinet_height = self._preview_cage.get_input('Dim Z')
        cabinet_depth = self._preview_cage.get_input('Dim Y')
        over = self._center_target(wall, wall_thickness,
                                   cage_obj.location.z, cabinet_height)
        if (over is not None
                and self._position_centered_over(context, wall, over)):
            return
        try:
            result = self.find_placement_gap_by_side(
                wall, cursor_x, self._cabinet_width,
                self._place_on_front, wall_thickness,
                object_z_start=cage_obj.location.z,
                object_height=cabinet_height,
                object_depth=cabinet_depth,
                exclude_obj=cage_obj,
            )
        except Exception:
            result = (None, None, None)
        gap_start, gap_end, _snap_x = result
        if gap_start is None:
            gap_start = 0.0
            gap_end = wall_length

        self._gap_left_boundary = gap_start
        self._gap_right_boundary = gap_end
        self._gap_wall = wall

        # Automatic 1/2" pull-off at bare INSIDE corners so the closet
        # clears the return wall. Only when the gap edge IS the wall
        # end (a corner neighbor's intrusion has already moved the edge
        # - the clearance dialog owns that case) AND the connected wall
        # turns into the placement side (_corner_insets). Stored per
        # side so a typed offset on one end replaces its own pull-off
        # while the other end keeps its automatic one. Only a fill
        # takes it: the reference pulled off an inside corner in its fill branch
        # alone (get_fill_offset), and a starter snapped or set down
        # at its own width goes right to the wall.
        try:
            auto_left, auto_right = self._corner_insets(
                wall, wall_geo, wall_length, wall_thickness)
        except Exception:
            auto_left = auto_right = 0.0
        if not self._fill_mode:
            auto_left = auto_right = 0.0
        if gap_start > 1e-6:
            auto_left = 0.0
        if gap_end < wall_length - 1e-6:
            auto_right = 0.0
        # The same 1/2" off a door or window casing the gap stops at.
        try:
            open_left, open_right = self._opening_insets(
                wall, gap_start, gap_end, cage_obj.location.z,
                cabinet_height)
        except Exception:
            open_left = open_right = 0.0
        auto_left = max(auto_left, open_left)
        auto_right = max(auto_right, open_right)
        self._auto_left_inset = auto_left
        self._auto_right_inset = auto_right

        # Typed offset owns positioning once set (measured from the
        # TRUE gap edge; per-side merge with the automatic pull-offs
        # happens in _reposition_with_offsets).
        if self._left_offset is not None or self._right_offset is not None:
            self._gap_snap = None
            self._reposition_with_offsets(context)
            return

        gap_start += auto_left
        gap_end -= auto_right

        gap_width = max(gap_end - gap_start, units.inch(1.0))

        # Snapping the way the reference's drop_starter did: the cursor is the
        # closet's LEFT edge (as the room sees it, so the wall's far end
        # on its back face). Within 5" of the left end of the gap it
        # pulls to it; with the cursor within 5" of the gap's center it
        # centers; reaching the right end it stops there; anywhere else
        # it stands on the scene's snap grid. Fill mode pins to
        # gap_start.
        tol = units.inch(5.0)
        gap_center = (gap_start + gap_end) / 2
        if self._fill_mode:
            self._gap_snap = None
            self._apply_width(gap_width, fill_mode=True)
            placement_x = gap_start
            width = gap_width
        else:
            width = min(self._cabinet_width, gap_width)
            grid_x = hb_snap.snap_value_to_grid(
                cursor_x, context.scene.unit_settings)
            if self._place_on_front:
                free_x = grid_x
                at_left = (cursor_x - gap_start) < tol
                at_right = gap_end - (free_x + width) <= 0.0
            else:
                free_x = grid_x - width
                at_left = (gap_end - cursor_x) < tol
                at_right = free_x - gap_start <= 0.0
            if at_left:
                self._gap_snap = 'LEFT' if self._place_on_front else 'RIGHT'
            elif abs(gap_center - cursor_x) < tol:
                self._gap_snap = 'CENTER'
            elif at_right:
                self._gap_snap = 'RIGHT' if self._place_on_front else 'LEFT'
            else:
                self._gap_snap = None
            if self._gap_snap == 'LEFT':
                placement_x = gap_start
            elif self._gap_snap == 'RIGHT':
                placement_x = gap_end - width
            elif self._gap_snap == 'CENTER':
                placement_x = gap_start + (gap_width - width) / 2
            else:
                placement_x = max(gap_start, min(free_x, gap_end - width))

        self._place_cage_on_wall(context, wall, placement_x, width,
                                 gap_start, gap_end)

    def _place_cage_on_wall(self, context, wall, placement_x, width,
                            gap_start, gap_end):
        """Write the cage transform for a wall placement and refresh the
        dim overlay. Back side: rotate pi around Z and offset by width
        (rotation about the origin shifts the geometry) + thickness."""
        cage_obj = self._preview_cage.obj
        try:
            wall_thickness = hb_types.GeoNodeWall(wall).get_input('Thickness')
        except Exception:
            wall_thickness = 0.0
        if self._place_on_front:
            cage_obj.location.x = placement_x
            cage_obj.location.y = 0.0
            cage_obj.rotation_euler = (0, 0, 0)
        else:
            cage_obj.location.x = placement_x + width
            cage_obj.location.y = wall_thickness
            cage_obj.rotation_euler = (0, 0, math.pi)

        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_thickness,
            gap_start, gap_end, placement_x, width)
        if context.area is not None:
            context.area.tag_redraw()

    def _position_free(self, context):
        """Off-wall: follow the cursor on the floor grid with the free
        rotation applied (R rotates; no automatic alignment). Hanging
        starters keep their mount height. A wall hover's auto-fill
        width resets to the library default out here (typed widths
        stick). Islands additionally snap their clearances to standard
        aisle widths (Shift bypasses) and draw live clearance dims on
        all four sides, with the opening faces labeled."""
        cage_obj = self._preview_cage.obj
        if cage_obj.parent is not None:
            world = cage_obj.matrix_world.copy()
            cage_obj.parent = None
            cage_obj.matrix_world = world
        self._gap_wall = None
        self._gap_snap = None

        is_island = getattr(self, '_is_island', False)
        if (self._fill_mode and not getattr(self, '_is_corner', False)):
            default_w = getattr(self, '_default_free_width', None)
            if default_w and abs(self._cabinet_width - default_w) > 1e-6:
                self._apply_width(default_w, fill_mode=True)

        snapped = hb_snap.snap_vector_to_grid(Vector(self.hit_location))
        cage_obj.location.x = snapped.x
        cage_obj.location.y = snapped.y
        cage_obj.location.z = self._mount_z(context.scene.hb_closets)
        cage_obj.rotation_euler = (0, 0, self._free_rotation_z)

        if is_island:
            self._apply_island_detents(context)

        unit_settings = context.scene.unit_settings
        z_dim = cage_obj.location.z + self._cabinet_height + units.inch(4.0)
        wm = cage_obj.matrix_world
        s = wm @ Vector((0.0, 0.0, 0.0))
        e = wm @ Vector((self._cabinet_width, 0.0, 0.0))
        s.z = e.z = z_dim
        self._placement_dim_specs = [hb_placement.PlacementDimSpec(
            s, e, units.unit_to_string(unit_settings, self._cabinet_width),
            None)]
        if is_island:
            self._placement_dim_specs += self._island_clearance_dims(context)
        if context.area is not None:
            context.area.tag_redraw()

    def _island_current_clearances(self, context):
        cage_obj = self._preview_cage.obj
        return _island_clearances(
            cage_obj, self._cabinet_width, self._cabinet_depth,
            cage_obj.location.z, self._cabinet_height, context.scene)

    def _apply_island_detents(self, context):
        """Nudge the island so a clearance near a standard aisle width
        lands exactly on it - per axis, using that axis's nearer side.
        Shift (recorded on mousemove) bypasses."""
        self._detent_hit = set()
        if self._suppress_detents:
            return
        cage_obj = self._preview_cage.obj
        clearances = self._island_current_clearances(context)
        mw = cage_obj.matrix_world
        x_axis = (mw.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
        y_axis = (mw.to_3x3() @ Vector((0.0, 1.0, 0.0))).normalized()
        normals = {'FRONT': -y_axis, 'BACK': y_axis,
                   'LEFT': -x_axis, 'RIGHT': x_axis}
        for pair in (('LEFT', 'RIGHT'), ('FRONT', 'BACK')):
            candidates = [(clearances[s][0], s) for s in pair
                          if clearances.get(s) is not None]
            if not candidates:
                continue
            dist, side = min(candidates)
            for detent in const.AISLE_DETENTS:
                if abs(dist - detent) <= const.AISLE_SNAP_ENGAGE:
                    delta = dist - detent
                    move = normals[side] * delta
                    cage_obj.location.x += move.x
                    cage_obj.location.y += move.y
                    self._detent_hit.add(side)
                    break

    def _island_clearance_dims(self, context):
        """One dim per side, from the face center out to the obstacle
        it measured. Detent-snapped sides draw green; the arrow-active
        side carries a marker so typed clearances have a visible
        target. Opening faces are labeled (Front - and Back on double
        islands) so the facing reads at a glance; a labeled face with
        nothing in reach still gets a short marker."""
        cage_obj = self._preview_cage.obj
        clearances = self._island_current_clearances(context)
        self._last_clearances = clearances
        mw = cage_obj.matrix_world
        w, d = self._cabinet_width, self._cabinet_depth
        x_axis = (mw.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
        y_axis = (mw.to_3x3() @ Vector((0.0, 1.0, 0.0))).normalized()
        centers = {'FRONT': (Vector((w / 2.0, -d, 0.0)), -y_axis),
                   'BACK': (Vector((w / 2.0, 0.0, 0.0)), y_axis),
                   'LEFT': (Vector((0.0, -d / 2.0, 0.0)), -x_axis),
                   'RIGHT': (Vector((w, -d / 2.0, 0.0)), x_axis)}
        facing = {'FRONT': "Front"}
        if getattr(self, '_is_island_double', False):
            facing['BACK'] = "Back"
        z_dim = cage_obj.location.z + units.inch(1.0)
        unit_settings = context.scene.unit_settings
        specs = []
        for side, (local, normal) in centers.items():
            entry = clearances.get(side)
            prefix = facing.get(side, "")
            if entry is None:
                if prefix:
                    # No obstacle in reach: short marker so the facing
                    # still reads.
                    s = mw @ local
                    e = s + normal * units.inch(18.0)
                    s.z = e.z = z_dim
                    specs.append(hb_placement.PlacementDimSpec(
                        s, e, prefix, None))
                continue
            dist, label = entry
            s = mw @ local
            e = s + normal * dist
            s.z = e.z = z_dim
            text = units.unit_to_string(unit_settings, dist)
            if prefix:
                text = f"{prefix} {text}"
            if side == self._active_clearance_side:
                text = f"> {text} <"
            color = _SNAP_GREEN if side in self._detent_hit else None
            specs.append(hb_placement.PlacementDimSpec(s, e, text, color))
        return specs

    def _handle_island_arrow(self, context, step):
        """Left/Right arrow while placing an island: cycle the active
        clearance side and start typing its distance."""
        idx = _ISLAND_SIDES.index(self._active_clearance_side)
        self._active_clearance_side = _ISLAND_SIDES[(idx + step)
                                                    % len(_ISLAND_SIDES)]
        entry = (self._last_clearances or {}).get(
            self._active_clearance_side)
        anchor_clear = entry[0] if entry else None
        self._clearance_anchor = (
            self._preview_cage.obj.location.copy(), anchor_clear)
        if self.placement_state == hb_placement.PlacementState.TYPING:
            self.typed_value = ""
            self.typing_target = hb_placement.TypingTarget.OFFSET_X
        else:
            self.start_typing(hb_placement.TypingTarget.OFFSET_X)
        self._position_free(context)
        self._update_header(context)

    def _apply_island_clearance(self, context, value):
        """Move the island along the active side's normal so that
        side's clearance equals the typed value, measured from the
        typing-anchor position (so live keystrokes don't compound)."""
        if self._clearance_anchor is None:
            return
        anchor_loc, anchor_clear = self._clearance_anchor
        if anchor_clear is None:
            return
        cage_obj = self._preview_cage.obj
        cage_obj.location = anchor_loc.copy()
        mw = cage_obj.matrix_world
        x_axis = (mw.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
        y_axis = (mw.to_3x3() @ Vector((0.0, 1.0, 0.0))).normalized()
        normals = {'FRONT': -y_axis, 'BACK': y_axis,
                   'LEFT': -x_axis, 'RIGHT': x_axis}
        normal = normals[self._active_clearance_side]
        delta = anchor_clear - value
        move = normal * delta
        cage_obj.location.x += move.x
        cage_obj.location.y += move.y
        # Refresh dims without re-reading the cursor.
        self._placement_dim_specs = self._placement_dim_specs[:1]
        self._placement_dim_specs += self._island_clearance_dims(context)
        if context.area is not None:
            context.area.tag_redraw()

    def _build_dim_specs_on_wall(self, context, wall, wall_thickness,
                                 gap_start, gap_end, placement_x, width):
        """Total width 4" above the cage top; left/right gap offsets 8"
        above. Snap green flags an engaged edge/center snap."""
        cage_obj = self._preview_cage.obj
        z_top = cage_obj.location.z + self._cabinet_height
        z_total = z_top + units.inch(4.0)
        z_offset = z_top + units.inch(8.0)
        y_dim = (-units.inch(2.0) if self._place_on_front
                 else wall_thickness + units.inch(2.0))
        wm = wall.matrix_world
        unit_settings = context.scene.unit_settings
        specs = []

        total_color = _SNAP_GREEN if self._gap_snap else None
        offset_color = _SNAP_GREEN if self._gap_snap == 'CENTER' else None
        s = wm @ Vector((placement_x, y_dim, z_total))
        e = wm @ Vector((placement_x + width, y_dim, z_total))
        specs.append(hb_placement.PlacementDimSpec(
            s, e, units.unit_to_string(unit_settings, width), total_color))

        left_offset = placement_x - gap_start
        if left_offset > units.inch(0.5):
            s = wm @ Vector((gap_start, y_dim, z_offset))
            e = wm @ Vector((placement_x, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, left_offset),
                offset_color))

        right_offset = gap_end - (placement_x + width)
        if right_offset > units.inch(0.5):
            s = wm @ Vector((placement_x + width, y_dim, z_offset))
            e = wm @ Vector((gap_end, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, right_offset),
                offset_color))
        return specs

    # ---------------- header ----------------

    def _update_header(self, context):
        title = (f"{self.starter_name} Starter" if self._source_obj is None
                 else ("Duplicate Mirror " if self.mirror else "Duplicate ")
                 + self._source_obj.name)
        bay_label = f"{self.bay_qty} bay" + ("" if self.bay_qty == 1 else "s")
        mode = "auto" if self._auto_bay_qty else "manual"
        width_str = units.unit_to_string(
            context.scene.unit_settings, self._cabinet_width)
        stack = getattr(self, '_stack_base_name', "")
        if stack and self.placement_state !=                 hb_placement.PlacementState.TYPING:
            hb_placement.draw_header_text(
                context,
                f"{title}  -  stacks on {stack}  -  "
                f"{bay_label} ({mode})  -  width: {width_str}  -  "
                "Up/Down: bays   Click: place   Esc: cancel")
            return
        if self.placement_state == hb_placement.PlacementState.TYPING:
            typed = self.get_typed_display_string()
            label = {
                hb_placement.TypingTarget.WIDTH: "Width",
                hb_placement.TypingTarget.OFFSET_X: "Offset (left)",
                hb_placement.TypingTarget.OFFSET_RIGHT: "Offset (right)",
            }.get(self.typing_target, "Value")
            if (getattr(self, '_is_island', False)
                    and self._gap_wall is None
                    and self.typing_target
                    == hb_placement.TypingTarget.OFFSET_X):
                side = self._active_clearance_side.title()
                label = f"Clearance ({side})"
            hb_placement.draw_header_text(
                context,
                f"{title}  -  {label}: {typed}  -  "
                "Enter: apply   Esc: cancel typing   Backspace: delete")
        else:
            hb_placement.draw_header_text(
                context,
                f"{title}  -  {bay_label} ({mode})  -  "
                f"width: {width_str}  -  "
                + ("" if getattr(self, '_is_corner', False)
                   else "F: fill gap (%s)   "
                   % ("on" if self._fill_mode else "off"))
                + "W/numbers: width   Up/Down: bays   Left/Right: gap offset   "
                "R: rotate   Click/Enter: place   Esc: cancel")

    # ---------------- modal ----------------

    def modal(self, context, event):
        if self._preview_cage is None:
            return self._cancel(context)

        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        if (event.type == 'W' and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            # W takes fill off, so until a width is typed the starter
            # drops at its default width (reference drop_starter: W clears
            # fill_on).
            if self._fill_mode and not getattr(self, '_is_corner', False):
                self._apply_width(self._unfilled_width(), fill_mode=False)
            self.start_typing(hb_placement.TypingTarget.WIDTH)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        if (event.type == 'R' and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            self._free_rotation_z = (
                self._free_rotation_z + math.radians(90)) % math.radians(360)
            self._position_from_hit(context)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # 'F' toggles fill-the-gap on every starter drop, as the prior
        # library's F did. A new starter starts filling and F drops it
        # back to the default width; a copy starts at the source's
        # width and F stretches it to the wall gap (bay count pinned -
        # the copied bays widen), F again restores the source width.
        if (event.type == 'F' and event.value == 'PRESS'
                and not getattr(self, '_is_corner', False)
                and self.placement_state == hb_placement.PlacementState.PLACING):
            if self._fill_mode:
                self._apply_width(self._unfilled_width(), fill_mode=False)
            else:
                self._fill_mode = True
                if self.hit_location is not None:
                    self._position_from_hit(context)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        if (event.type in hb_placement.NUMBER_KEYS
                and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._cancel(context)

        # Enter places, so width and offsets can be typed and committed
        # without the mouse (while typing, Enter first applies the value).
        if (event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER'}
                and event.value == 'PRESS'):
            starter_name = self.starter_name
            from_library = self._source_obj is not None
            self._clearance_dialog = False
            result = self._finalize(context)
            # Shift+click goes straight on to placing another of the
            # same starter, corner or island (reference drop_starter /
            # drop_corner / drop_island: event.shift re-runs the drop).
            # Started from a timer, once this placement's undo step is
            # pushed, so the next preview cage is not caught in it; and
            # not at all when the corner clearance dialog is up, which
            # the next drop would close unapplied.
            if (event.shift and result == {'FINISHED'}
                    and not from_library and not self._clearance_dialog):
                # A timer runs with no window or view of its own, so the
                # drop is handed back the viewport this one ran in.
                window, area = context.window, context.area
                region = (next((r for r in area.regions
                                if r.type == 'WINDOW'), None)
                          if area is not None else None)

                def _place_next(name=starter_name):
                    try:
                        with bpy.context.temp_override(
                                window=window, area=area, region=region):
                            bpy.ops.hb_closets.place_starter(
                                'INVOKE_DEFAULT', starter_name=name)
                    except (RuntimeError, ReferenceError, TypeError):
                        pass
                    return None
                bpy.app.timers.register(_place_next, first_interval=0.01)
            return result

        if event.type == 'UP_ARROW' and event.value == 'PRESS':
            new_qty = min(self.bay_qty + 1, _BAY_QTY_MAX)
            if new_qty != self.bay_qty:
                self.bay_qty = new_qty
                self._auto_bay_qty = False
                self._update_cage()
                self._update_header(context)
            return {'RUNNING_MODAL'}

        if event.type == 'DOWN_ARROW' and event.value == 'PRESS':
            new_qty = max(self.bay_qty - 1, _BAY_QTY_MIN)
            if new_qty != self.bay_qty:
                self.bay_qty = new_qty
                self._auto_bay_qty = False
                self._update_cage()
                self._update_header(context)
            return {'RUNNING_MODAL'}

        if event.type == 'LEFT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='LEFT')
            elif getattr(self, '_is_island', False):
                self._handle_island_arrow(context, step=-1)
            return {'RUNNING_MODAL'}

        if event.type == 'RIGHT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='RIGHT')
            elif getattr(self, '_is_island', False):
                self._handle_island_arrow(context, step=1)
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            if (self.placement_state == hb_placement.PlacementState.TYPING
                    and self.typing_target in (
                        hb_placement.TypingTarget.OFFSET_X,
                        hb_placement.TypingTarget.OFFSET_RIGHT)):
                return {'RUNNING_MODAL'}
            self._suppress_detents = event.shift
            cage_obj = self._preview_cage.obj
            cage_obj.hide_set(True)
            try:
                self.update_snap(context, event)
            finally:
                cage_obj.hide_set(False)
            self._position_from_hit(context)

        return {'RUNNING_MODAL'}

    # ---------------- commit ----------------

    def _finalize(self, context):
        """Capture the cage transform, delete it, build the real starter
        there, and push the placed width through the prop update path."""
        self._clear_stack_highlight()
        self.remove_placement_dim_handler()
        cage_obj = self._preview_cage.obj
        captured_parent = cage_obj.parent
        captured_world = cage_obj.matrix_world.copy()
        captured_local_loc = cage_obj.location.copy()
        captured_local_rot = cage_obj.rotation_euler.copy()
        captured_width = self._cabinet_width
        captured_bay_qty = self.bay_qty
        self._delete_preview()

        if self._source_obj is not None:
            if self.discard_source:
                source = self._source_obj
                try:
                    result = self._finalize_duplicate(
                        context, captured_parent, captured_world,
                        captured_local_loc, captured_local_rot,
                        captured_width)
                finally:
                    self._discard_library_source()
                # The library source was appended hidden, and the copy
                # carries that over: show the placed closet. Parts the
                # closet switches off use hide_viewport, not this.
                placed = context.view_layer.objects.active
                if (placed is not None and placed is not source
                        and placed.get(types_closets.TAG_STARTER_CAGE)):
                    for obj in [placed] + list(placed.children_recursive):
                        try:
                            obj.hide_set(False)
                        except RuntimeError:
                            pass
                return result
            return self._finalize_duplicate(
                context, captured_parent, captured_world,
                captured_local_loc, captured_local_rot, captured_width)

        cls = types_closets.get_starter_class(self.starter_name)
        try:
            starter = cls()
            starter.create_starter(f"{self.starter_name} Closet",
                                   captured_bay_qty)
        except Exception as e:
            self.report({'ERROR'}, f"Starter creation failed: {e}")
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}

        root = starter.obj
        if captured_parent is not None:
            root.parent = captured_parent
            root.matrix_parent_inverse.identity()
            root.location = captured_local_loc
            root.rotation_euler = captured_local_rot
        else:
            root.matrix_world = captured_world

        # Resize through the update callback so the solver relays out.
        root.hb_closet_starter.width = captured_width

        base = bpy.data.objects.get(getattr(self, '_stack_base_name', ""))
        if base is not None:
            if _stack_is_tall(base):
                span = _stack_tall_span(context, base)
                if span > 0.0:
                    if getattr(self, '_is_corner', False):
                        _match_corner_footprint(root, base)
                    _stack_on_tall(context, root, span, base)
            else:
                _stack_on_countertop(context, root, base)

        _apply_finish(root)

        for o in context.selected_objects:
            o.select_set(False)
        root.select_set(True)
        context.view_layer.objects.active = root
        _apply_selection_shading(context, root)

        # Adjacent perpendicular closets at this wall's corners: pop the
        # clearance dialog so the user sets the access gap + bridge
        # shelves per occupied end (face_frame's blind-corner flow; one
        # dialog covers both ends when the closet fills the wall between
        # two neighbors). Corner L units resolve the corner themselves -
        # skip. Silent when nothing qualifies: placement just finishes.
        if not getattr(self, '_is_corner', False):
            matches = _detect_corner_closet_neighbor(root)
            if matches:
                kwargs = {'closet_name': root.name}
                clearance = getattr(context.scene.hb_closets,
                                    'corner_clearance', None)
                for neighbor, placed_end, gap in matches:
                    k = placed_end.lower()
                    if clearance is not None:
                        kwargs[f'clearance_{k}'] = clearance
                    kwargs[f'has_{k}'] = True
                    kwargs[f'neighbor_{k}'] = neighbor.name
                    kwargs[f'gap_{k}'] = gap
                try:
                    bpy.ops.hb_closets.set_corner_clearance(
                        'INVOKE_DEFAULT', **kwargs)
                    # Shift+click must not start the next drop over it.
                    self._clearance_dialog = True
                except RuntimeError:
                    pass

        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')
        width_str = units.unit_to_string(
            context.scene.unit_settings, captured_width)
        self.report({'INFO'},
                    f"Placed {self.starter_name} starter ({width_str})")
        return {'FINISHED'}

    def _finalize_duplicate(self, context, captured_parent, captured_world,
                            captured_local_loc, captured_local_rot,
                            captured_width):
        """Commit for duplicate mode: deep-copy the source hierarchy at
        the cage transform, keeping every bay config and finish (the
        fresh-build path - create_starter + _apply_finish - is
        skipped). Only the position-driven corner-clearance dialog
        still runs."""
        src = self._source_obj
        if src is None or src.name not in bpy.data.objects:
            self.report({'ERROR'}, "Source starter no longer exists")
            hb_placement.clear_header_text(context)
            context.window.cursor_set('DEFAULT')
            return {'CANCELLED'}

        try:
            root = hb_placement.duplicate_object_hierarchy(context, src)
        except Exception:
            root = None
        if root is None:
            self.report({'ERROR'}, "Duplicate failed")
            hb_placement.clear_header_text(context)
            context.window.cursor_set('DEFAULT')
            return {'CANCELLED'}

        if captured_parent is not None:
            root.parent = captured_parent
            root.matrix_parent_inverse.identity()
            root.location = captured_local_loc
            root.rotation_euler = captured_local_rot
        else:
            root.parent = None
            root.matrix_world = captured_world

        # Mirror before the width push so the fill recalc lays out the
        # already-flipped bay order. Both steps ride the one solve at
        # the end of the block.
        with types_closets.suspend_recalc():
            if self.mirror:
                _mirror_starter_config(root)

            # Fill-the-gap commit: push the gap width through the prop
            # update path so the copied bays stretch proportionally.
            if abs(captured_width - root.hb_closet_starter.width) > 1e-5:
                root.hb_closet_starter.width = captured_width

        for o in context.selected_objects:
            o.select_set(False)
        root.select_set(True)
        context.view_layer.objects.active = root
        _apply_selection_shading(context, root)

        # Same corner handling as a fresh placement - driven by the
        # drop position, not by how the starter was built.
        if not getattr(self, '_is_corner', False):
            matches = _detect_corner_closet_neighbor(root)
            if matches:
                kwargs = {'closet_name': root.name}
                clearance = getattr(context.scene.hb_closets,
                                    'corner_clearance', None)
                for neighbor, placed_end, gap in matches:
                    k = placed_end.lower()
                    if clearance is not None:
                        kwargs[f'clearance_{k}'] = clearance
                    kwargs[f'has_{k}'] = True
                    kwargs[f'neighbor_{k}'] = neighbor.name
                    kwargs[f'gap_{k}'] = gap
                try:
                    bpy.ops.hb_closets.set_corner_clearance(
                        'INVOKE_DEFAULT', **kwargs)
                    # Shift+click must not start the next drop over it.
                    self._clearance_dialog = True
                except RuntimeError:
                    pass

        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')
        self.report({'INFO'},
                    ("Duplicated (mirrored) " if self.mirror
                     else "Duplicated ") + src.name)
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Bay insert / delete
# ---------------------------------------------------------------------------
class hb_closets_OT_insert_bay(bpy.types.Operator):
    """Insert a bay next to the active bay."""
    bl_idname = "hb_closets.insert_bay"
    bl_label = "Insert Closet Bay"
    bl_options = {'UNDO'}

    direction: bpy.props.EnumProperty(
        name="Direction",
        items=[('BEFORE', "Left", "Insert to the left of this bay"),
               ('AFTER', "Right", "Insert to the right of this bay")],
        default='AFTER')  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.find_bay_cage(context.active_object) is not None

    def execute(self, context):
        bay = types_closets.find_bay_cage(context.active_object)
        root = types_closets.find_starter_root(bay)
        if bay is None or root is None:
            return {'CANCELLED'}
        if len(_starter_bays(root)) >= const.MAX_BAY_QTY:
            self.report({'WARNING'}, "A closet holds at most %d bays"
                        % const.MAX_BAY_QTY)
            return {'CANCELLED'}
        starter = types_closets._wrap_starter(root)
        new_bay = starter.insert_bay(bay.get('hb_bay_index', 0),
                                     self.direction)
        if new_bay is not None:
            _apply_finish(root)
            _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_change_number_of_openings(bpy.types.Operator):
    """Change how many bays (openings) the closet has, keeping its
    overall width: bays are added or taken off at the right end and
    the width is shared between them evenly (the reference version's Change Number of
    Openings)"""
    bl_idname = "hb_closets.change_number_of_openings"
    bl_label = "Change Number of Openings"
    bl_options = {'UNDO'}

    qty: bpy.props.IntProperty(
        name="Number of Openings", default=1,
        min=1, max=const.MAX_BAY_QTY)  # type: ignore

    @classmethod
    def poll(cls, context):
        root = types_closets.find_starter_root(context.active_object)
        if root is None:
            return False
        cls_ = types_closets.WRAP_CLASS_REGISTRY.get(
            root.get('CLASS_NAME', ''))
        # A corner unit or filler is one bay by what it is.
        return not getattr(cls_, 'is_corner', False) and bool(
            _starter_bays(root))

    def invoke(self, context, event):
        root = types_closets.find_starter_root(context.active_object)
        n = len(_starter_bays(root))
        if n > const.MAX_BAY_QTY:
            # An older run can have more; the dialog cannot show its
            # count, and OK would delete bays.
            self.report({'WARNING'},
                        "This closet has %d bays, more than the %d the "
                        "dialog handles - delete bays one at a time "
                        "instead" % (n, const.MAX_BAY_QTY))
            return {'CANCELLED'}
        self.qty = max(1, n)
        return context.window_manager.invoke_props_dialog(self, width=260)

    def draw(self, context):
        self.layout.prop(self, 'qty')

    def execute(self, context):
        root = types_closets.find_starter_root(context.active_object)
        if root is None:
            return {'CANCELLED'}
        if len(_starter_bays(root)) > const.MAX_BAY_QTY:
            self.report({'WARNING'}, "This closet has more than %d bays"
                        % const.MAX_BAY_QTY)
            return {'CANCELLED'}
        sp = root.hb_closet_starter
        width = float(sp.width)
        starter = types_closets._wrap_starter(root)
        want = max(1, min(int(self.qty), const.MAX_BAY_QTY))
        while len(_starter_bays(root)) < want:
            n = len(_starter_bays(root))
            if starter.insert_bay(n - 1, 'AFTER') is None:
                break
        while len(_starter_bays(root)) > want:
            n = len(_starter_bays(root))
            if not starter.delete_bay(n - 1):
                break
        # Evenly across the width the closet had: unlocked bays share it.
        # Writing a bay's width here would read as an edit and lock the
        # bay at that value again.
        with types_closets.suspend_recalc():
            for bay in _starter_bays(root):
                bay.hb_closet_bay.unlock_width = False
            sp.width = width
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_delete_bay(bpy.types.Operator):
    """Delete the active bay (the remaining bays absorb its width)."""
    bl_idname = "hb_closets.delete_bay"
    bl_label = "Delete Closet Bay"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return types_closets.find_bay_cage(context.active_object) is not None

    def execute(self, context):
        bay = types_closets.find_bay_cage(context.active_object)
        root = types_closets.find_starter_root(bay)
        if bay is None or root is None:
            return {'CANCELLED'}
        n_bays = sum(1 for c in root.children
                     if c.get(types_closets.TAG_BAY_CAGE))
        if n_bays <= 1:
            # Deleting the only bay would leave an empty shell, so the
            # command degrades to deleting the starter (same path as
            # the right-click Delete Starter command).
            name = root.name
            types_closets.delete_starter(root)
            self.report({'INFO'}, f"Deleted starter {name}")
            return {'FINISHED'}
        starter = types_closets._wrap_starter(root)
        if not starter.delete_bay(bay.get('hb_bay_index', 0)):
            self.report({'WARNING'}, "A starter needs at least one bay")
            return {'CANCELLED'}
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Interior parts
# ---------------------------------------------------------------------------
class hb_closets_OT_add_part(bpy.types.Operator,
                             hb_placement.PlacementMixin):
    """Modal add-part: hover an opening to preview the part at the cursor
    height (snapped), GPU dims show the clearances below/above, click to
    place and keep adding, Right-click or Esc to finish."""
    bl_idname = "hb_closets.add_part"
    bl_label = "Add Closet Part"
    bl_options = {'UNDO'}

    part_type: bpy.props.EnumProperty(
        name="Part Type",
        items=[('FIXED_SHELF', "Fixed Shelf", "Fixed shelf at a set height"),
               ('ROD', "Closet Rod", "Closet rod at a set height"),
               ('ROLLOUT', "Rollout Tray",
                "One pull-out tray at a set height")],
        default='FIXED_SHELF')  # type: ignore

    _preview = None
    _opening = None
    _event = None
    _refused = None

    def _make_preview(self, opening):
        if self.part_type == 'ROLLOUT':
            return self._make_rollout_preview(opening)
        if opening.get(types_closets.TAG_CORNER_OPENING_CAGE):
            # A fixed shelf in a corner is an L shelf, built like its
            # top and bottom; it divides the corner when put down.
            if self.part_type != 'FIXED_SHELF':
                return None
            root = types_closets.find_starter_root(opening)
            return (types_closets.add_l_divider_preview(root)
                    if root is not None else None)
        if self.part_type == 'ROD':
            obj = types_closets.add_rod(opening, const.ROD_TOP_OFFSET)
        else:
            obj = types_closets.add_fixed_shelf(opening, 0.0)
        # Previews are invisible to the split reconciler; the flag comes
        # off on commit, which is when a fixed shelf splits its opening.
        obj['hb_preview'] = 1
        return obj

    def _make_rollout_preview(self, opening):
        """One more tray in the opening, held at a 4" height and at a
        height of its own, the way the reference version dropped a single
        rollout (one 4" tray at the cursor). The
        opening's tray count owns the trays, so the preview is the
        newest one the count makes."""
        def _trays():
            return {c for c in opening.children if c.get('hb_rollout')
                    and c.get('hb_part_role')
                    == types_closets.PART_ROLE_DRAWER_BOX}

        op = opening.hb_closet_opening
        if op.rollout_qty >= 12:
            return None
        # The trays already there, so the one the count adds is told
        # apart by being new rather than by its index (an index can tie
        # with an older tray's after one has been taken out).
        before = _trays()
        op.rollout_qty += 1
        root = types_closets.find_starter_root(opening)
        if root is not None:
            types_closets.recalculate_closet_starter(root)
        added = _trays() - before
        if not added:
            op.rollout_qty -= 1
            return None
        tray = added.pop()
        tray[types_closets.PROP_TRAY_HEIGHT] = const.ROLLOUT_HEIGHT
        tray[types_closets.PROP_UNLOCK_TRAY_HEIGHT] = 1
        tray[types_closets.PROP_UNLOCK_TRAY_Z] = 1
        tray['hb_preview'] = 1
        return tray

    def _drop_preview(self):
        if self._preview is not None:
            try:
                if (self._preview.get('hb_rollout')
                        and self._opening is not None):
                    # The tray count made it, so the count gives it up;
                    # it is the newest tray, the one a lower count drops.
                    op = self._opening.hb_closet_opening
                    op.rollout_qty = max(0, op.rollout_qty - 1)
                # Tree remove: a preview part may have grown children
                # (rod hangers) that a bare remove would strand.
                types_closets._remove_part_tree(self._preview)
            except ReferenceError:
                pass
        self._preview = None
        self._opening = None

    def _update_wall_rod(self, context):
        """No opening under the cursor: a rod goes on the bare wall as a
        free 25" rod at the cursor on the wall face (reference
        drop_closet_rod), gridded along the wall and up it."""
        wall = None
        if self._event is not None:
            hidden = []
            if self._preview is not None:
                for o in [self._preview] + list(
                        self._preview.children_recursive):
                    if not o.hide_get():
                        o.hide_set(True)
                        hidden.append(o)
            try:
                self.update_snap(context, self._event)
            finally:
                for o in hidden:
                    o.hide_set(False)
            if self.hit_location is not None:
                wall = _detect_wall(self, context)
        if wall is None:
            return
        if (self._preview is None
                or not self._preview.get(types_closets.PROP_WALL_ROD)
                or self._preview.parent is not wall):
            root_prev = (types_closets.find_starter_root(self._opening)
                         if self._opening else None)
            self._drop_preview()
            if root_prev is not None:
                types_closets.recalculate_closet_starter(root_prev)
            self._preview = types_closets.add_wall_rod(wall, preview=True)
        length = types_closets.WALL_ROD_LENGTH
        local = wall.matrix_world.inverted() @ Vector(self.hit_location)
        grid = const.ACCESSORY_DROP_GRID
        x = round((local.x - length / 2.0) / grid) * grid
        z = round(local.z / grid) * grid
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_len = float(wall_geo.get_input('Length') or 0.0)
            wall_h = float(wall_geo.get_input('Height') or 0.0)
        except Exception:
            wall_len = wall_h = 0.0
        if wall_len > 0.0:
            x = max(0.0, min(x, max(wall_len - length, 0.0)))
        if wall_h > 0.0:
            z = max(const.ROD_RADIUS, min(z, wall_h - const.ROD_RADIUS))
        # Against the wall face (reference: Dim Y 0, From Rear / From Front
        # 0) - its centreline a radius off it, as layout_wall_rod
        # holds it; the rod's own dialog stands it off the wall
        # afterwards.
        self._preview.location = (x, -const.ROD_RADIUS, z)
        self._preview.rotation_euler = (0.0, 0.0, 0.0)
        wm = wall.matrix_world
        y_dim = -const.ROD_RADIUS
        self._placement_dim_specs = [hb_placement.PlacementDimSpec(
            wm @ Vector((x, y_dim, 0.0)), wm @ Vector((x, y_dim, z)),
            units.unit_to_string(context.scene.unit_settings, z), None)]
        if context.area is not None:
            context.area.tag_redraw()

    def _opening_interior_h(self, opening):
        try:
            return hb_types.GeoNodeCage(opening).get_input('Dim Z')
        except Exception:
            return 0.0

    def _paint_rod(self, locked):
        """Mark the rod preview while it sits locked at the standard
        drop under the shelf above; plain otherwise."""
        if self._preview is None:
            return
        color = (types_closets.lock_shelf_color() if locked
                 else const.PLAIN_PART_COLOR)
        for obj in (self._preview, *self._preview.children_recursive):
            obj.color = color

    def _resolve_opening_under_cursor(self, context):
        return _opening_under_cursor(
            context, self.region, self.mouse_pos,
            corners=self.part_type == 'FIXED_SHELF')

    def _update_preview(self, context):
        """Move the preview into the opening under the cursor at the
        cursor's opening-local height, then relay the starter out so the
        preview part sizes itself like a committed part."""
        resolved = self._resolve_opening_under_cursor(context)
        if resolved is None:
            if self.part_type == 'ROD':
                self._update_wall_rod(context)
            return
        opening, local_z = resolved[0], resolved[1]
        if opening is not self._opening or self._preview is None:
            # An opening that already turned the part away (a full
            # stack of trays) is left alone while the cursor stays on
            # it, rather than asked again on every move.
            if self._preview is None and opening is self._refused:
                return
            had_preview = self._preview is not None
            root_prev = (types_closets.find_starter_root(self._opening)
                         if self._opening and had_preview else None)
            self._drop_preview()
            if root_prev is not None:
                types_closets.recalculate_closet_starter(root_prev)
            self._opening = opening
            self._preview = self._make_preview(opening)
            if self._preview is None:
                self._refused = opening
                return
            self._refused = None

        interior_h = self._opening_interior_h(opening)
        # 32mm system: shelf/rod locations land on system holes. The
        # hole lattice is defined from the BAY interior bottom, so add
        # the segment offset before snapping and remove it after -
        # holes stay aligned across split segments.
        seg_bottom = opening.get('hb_seg_bottom', 0.0)
        z = const.snap_system_hole(seg_bottom + local_z) - seg_bottom
        z = max(0.0, min(z, interior_h))
        corner = bool(opening.get(types_closets.TAG_CORNER_OPENING_CAGE))
        if corner:
            # An L shelf lands on a system hole like any fixed shelf,
            # a shelf clear of the shelves above and below.
            st = types_closets.run_sizes(opening).shelf_thickness
            root = types_closets.find_starter_root(opening)
            z = max(st, min(local_z, interior_h - 2.0 * st))
            z_root = types_closets.snap_l_divider_z(
                root, opening.location.z + z,
                opening.location.z + st,
                opening.location.z + interior_h - 2.0 * st)
            self._preview[types_closets.PROP_L_DIVIDER_Z] = float(z_root)
        elif self.part_type == 'ROD':
            # As the reference dropped a rod: the cursor height on the scene's
            # 1" grid rather than the hole lattice (a rod hangs from
            # cups, not on a system hole), and within 5" of the top of
            # the opening it jumps to the standard drop under the shelf
            # or top above (2.145"). It never rises past that drop
            # either: a rod closer to the shelf above than its cups
            # allow cannot be hung, so it takes the lock colour there.
            z_hang = interior_h - const.ROD_TOP_OFFSET
            w0 = opening.matrix_world.translation.z
            z = hb_snap.snap_value_to_grid(
                w0 + local_z, context.scene.unit_settings) - w0
            z = max(0.0, min(z, interior_h))
            if z_hang > 0.0 and (z > interior_h - units.inch(5.0)
                                 or z > z_hang):
                z = z_hang
            self._paint_rod(z_hang > 0.0 and abs(z - z_hang) < 1e-6)
            # Stored as distance from the opening top (rods ride the top).
            self._preview['hb_z_offset'] = float(interior_h - z)
            self._preview['hb_anchor_top'] = 1
        elif self.part_type == 'ROLLOUT':
            # The tray's bottom on the hole the cursor is at, kept
            # inside the opening.
            z = max(0.0, min(z, interior_h - const.ROLLOUT_HEIGHT))
            self._preview[types_closets.PROP_TRAY_Z] = float(z)
        else:
            self._preview['hb_z_offset'] = float(z)
            self._preview['hb_anchor_top'] = 0

        root = types_closets.find_starter_root(opening)
        if root is not None:
            types_closets.recalculate_closet_starter(root)

        # Clearance dims: below (opening bottom -> part) and above
        # (part -> opening top) at the front of the opening.
        wm = opening.matrix_world
        try:
            depth = hb_types.GeoNodeCage(opening).get_input('Dim Y')
        except Exception:
            depth = 0.0
        x_dim = units.inch(2.0)
        y_dim = -depth - units.inch(1.0)
        z_part = self._preview.location.z
        if corner:
            # The L shelf stands in the unit, not in the opening.
            z_part -= opening.location.z
        unit_settings = context.scene.unit_settings
        specs = []
        if self.part_type == 'FIXED_SHELF':
            # A fixed shelf is set out by its height off the floor - the
            # figure the elevations print beside it - rather than by the
            # room under it in the opening.
            top = wm @ Vector((x_dim, y_dim, z_part))
            if top.z > units.inch(0.5):
                specs.append(hb_placement.PlacementDimSpec(
                    Vector((top.x, top.y, 0.0)), top,
                    units.unit_to_string(unit_settings, top.z), None))
        elif z_part > units.inch(0.5):
            specs.append(hb_placement.PlacementDimSpec(
                wm @ Vector((x_dim, y_dim, 0.0)),
                wm @ Vector((x_dim, y_dim, z_part)),
                units.unit_to_string(unit_settings, z_part), None))
        if interior_h - z_part > units.inch(0.5):
            specs.append(hb_placement.PlacementDimSpec(
                wm @ Vector((x_dim, y_dim, z_part)),
                wm @ Vector((x_dim, y_dim, interior_h)),
                units.unit_to_string(unit_settings, interior_h - z_part),
                None))
        self._placement_dim_specs = specs
        if context.area is not None:
            context.area.tag_redraw()

    def invoke(self, context, event):
        self.init_placement(context)
        if self.region is None:
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        self.add_placement_dim_handler(context)
        label = {'ROD': "closet rod",
                 'ROLLOUT': "rollout tray"}.get(self.part_type,
                                               "fixed shelf")
        where = ("an opening or a bare wall" if self.part_type == 'ROD'
                 else "an opening")
        hb_placement.draw_header_text(
            context,
            f"Add {label}: hover {where}, click to place "
            "(keeps adding), Right-click/Esc to finish")
        context.window.cursor_set('CROSSHAIR')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _finish(self, context, keep_last):
        if not keep_last:
            root = (types_closets.find_starter_root(self._opening)
                    if self._opening else None)
            self._drop_preview()
            if root is not None:
                types_closets.recalculate_closet_starter(root)
        self.remove_placement_dim_handler()
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')
        return {'FINISHED'} if keep_last else {'CANCELLED'}

    def modal(self, context, event):
        context.area.tag_redraw()

        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        if event.type == 'MOUSEMOVE':
            # Plane-based resolution only needs the mouse position; no
            # raycast, so no hide/unhide dance around the preview.
            self.mouse_pos = Vector((event.mouse_region_x,
                                     event.mouse_region_y))
            # Kept for the wall raycast a rod off every opening takes;
            # an event is only good during the call that got it.
            self._event = event
            try:
                self._update_preview(context)
            finally:
                self._event = None
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if (self._preview is not None and self._opening is None
                    and self._preview.get(types_closets.PROP_WALL_ROD)):
                # A free rod on the wall: it stays as it is, hangers
                # and all, and a fresh one follows the cursor on.
                rod = self._preview
                del rod['hb_preview']
                types_closets.layout_wall_rod(rod)
                self._preview = types_closets.add_wall_rod(
                    rod.parent, preview=True)
                self._preview.location = rod.location.copy()
                return {'RUNNING_MODAL'}
            if (self._preview is not None and self._opening is not None
                    and self._preview.get(
                        types_closets.PROP_L_DIVIDER_PREVIEW)):
                # A corner's L shelf: put down where the preview stood,
                # dividing the opening it was over. The openings are new
                # after that, so the next move finds the cursor's again.
                opening = self._opening
                z = float(self._preview.get(
                    types_closets.PROP_L_DIVIDER_Z, 0.0))
                root = types_closets.find_starter_root(opening)
                self._drop_preview()
                if root is not None:
                    types_closets.add_l_divider(root, opening, z)
                    _apply_finish(root)
                    _apply_selection_shading(context, root,
                                             keep_active=False)
                return {'RUNNING_MODAL'}
            if self._preview is not None and self._opening is not None:
                # Commit: the preview IS the part. Clearing the preview
                # flag lets the reconciler adopt a fixed shelf as a
                # SPLITTER on the recalc below (the opening divides into
                # two segments). Then start a fresh preview to keep adding.
                committed_opening = self._opening
                if 'hb_preview' in self._preview:
                    del self._preview['hb_preview']
                if (self._preview.get('hb_part_role')
                        == types_closets.PART_ROLE_FIXED_SHELF):
                    # A dropped fixed shelf is a lock shelf (as in the reference), so it
                    # can be unlocked back onto clips.
                    self._preview[types_closets.PROP_SHELF_LOCKED] = 1
                if self.part_type == 'ROD':
                    self._paint_rod(False)
                root = types_closets.find_starter_root(committed_opening)
                if root is not None and self.part_type != 'ROD':
                    _apply_finish(root)
                if root is not None:
                    types_closets.recalculate_closet_starter(root)
                _apply_selection_shading(context, root, keep_active=False)
                self._preview = self._make_preview(committed_opening)
                if root is not None:
                    types_closets.recalculate_closet_starter(root)
            return {'RUNNING_MODAL'}

        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            return self._finish(context, keep_last=False)

        if hb_snap.event_is_pass_through(event):
            return {'PASS_THROUGH'}

        return {'RUNNING_MODAL'}


def _held_adj_count(qty, held):
    """The adjustable shelf count a dialog stands for: what the field
    says, or - while the field still shows the clamped figure of an
    opening saved with more shelves than it offers - the opening's own
    count, left alone (as _held_drawer_count does for drawers)."""
    if held > const.ADJ_SHELF_QTY_MAX and qty == const.ADJ_SHELF_QTY_MAX:
        return held
    return qty


class hb_closets_OT_add_adj_shelves(bpy.types.Operator):
    """Set the adjustable shelf count for the active opening (shelves
    space themselves evenly)."""
    bl_idname = "hb_closets.add_adj_shelves"
    bl_label = "Adjustable Shelves"
    bl_options = {'UNDO'}

    # The reference had twelve shelf slots.
    qty: bpy.props.IntProperty(name="Shelf Quantity", default=3,
                               min=0, max=12)  # type: ignore
    # The count the opening had when the dialog opened. One saved with
    # more shelves than the field allows keeps its count until the
    # field is changed (_held_adj_count).
    held_qty: bpy.props.IntProperty(
        default=0, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    unlock_qty: bpy.props.BoolProperty(
        name="Shelf Quantity",
        description="Hold the count typed here instead of following "
                    "the opening's height (one shelf per foot)",
        default=False)  # type: ignore
    # A shelf on clips is cut narrower than the opening so it drops
    # in, and can be held back from the front edge. Both figures come
    # from the room until this opening takes one over.
    unlock_clip_gap: bpy.props.BoolProperty(
        name="Clip Gap",
        description="Set this opening's shelf clip gap here instead "
                    "of following the room",
        default=False)  # type: ignore
    clip_gap: bpy.props.FloatProperty(
        name="Clip Gap",
        description="How much narrower than the opening each shelf is "
                    "cut, per side, so it drops onto its clips",
        default=const.SHELF_CLIP_GAP, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    unlock_setback: bpy.props.BoolProperty(
        name="Setback",
        description="Set this opening's shelf setback here instead of "
                    "following the room",
        default=False)  # type: ignore
    setback: bpy.props.FloatProperty(
        name="Setback",
        description="How far back from the front edge of the opening "
                    "each shelf stops",
        default=const.SHELF_SETBACK, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.find_opening_cage(context.active_object) is not None

    def invoke(self, context, event):
        opening = types_closets.find_opening_cage(context.active_object)
        # The count follows the opening's height until its padlock is
        # closed on a typed figure; either way the field shows what
        # the opening would get right now.
        op = opening.hb_closet_opening
        self.unlock_qty = bool(op.unlock_adj_qty)
        existing = int(op.adj_shelf_qty)
        self.held_qty = (existing if self.unlock_qty and existing
                         else types_closets.default_adj_shelf_qty(opening))
        self.qty = min(self.held_qty, const.ADJ_SHELF_QTY_MAX)
        room = context.scene.hb_closets
        # A figure the opening has not taken over reads back as the
        # room's, so there is something to see before unlocking it.
        self.unlock_clip_gap = bool(op.unlock_shelf_clip_gap)
        self.clip_gap = float(
            op.shelf_clip_gap if op.unlock_shelf_clip_gap
            else room.shelf_clip_gap)
        self.unlock_setback = bool(op.unlock_shelf_setback)
        self.setback = float(
            op.shelf_setback if op.unlock_shelf_setback
            else room.shelf_setback)
        return context.window_manager.invoke_props_dialog(self, width=250)

    def draw(self, context):
        col = self.layout.column(align=True)
        _locked_field(col, self, 'qty', 'unlock_qty',
                      text="Shelf Quantity")
        if self.unlock_qty and self.qty > const.ADJ_SHELF_QTY_WARN:
            row = col.row()
            row.alert = True
            row.label(text="Must be less than %d"
                      % (const.ADJ_SHELF_QTY_WARN + 1), icon='ERROR')
        held = _held_adj_count(self.qty, self.held_qty)
        if self.unlock_qty and held > self.qty:
            col.label(text="This opening has %d shelves; leave the "
                           "count at %d to keep them"
                           % (held, self.qty), icon='INFO')
        col = self.layout.column(align=True)
        _locked_field(col, self, 'clip_gap', 'unlock_clip_gap',
                      text="Clip Gap")
        _locked_field(col, self, 'setback', 'unlock_setback',
                      text="Setback")

    def execute(self, context):
        opening = types_closets.find_opening_cage(context.active_object)
        if opening is None:
            return {'CANCELLED'}
        op = opening.hb_closet_opening
        op.unlock_adj_qty = self.unlock_qty
        held = _held_adj_count(self.qty, self.held_qty)
        if not (self.unlock_qty and held > const.ADJ_SHELF_QTY_MAX):
            op.adj_shelf_qty = (
                self.qty if self.unlock_qty
                else types_closets.default_adj_shelf_qty(opening))
        op.unlock_shelf_clip_gap = self.unlock_clip_gap
        op.shelf_clip_gap = self.clip_gap
        op.unlock_shelf_setback = self.unlock_setback
        op.shelf_setback = self.setback
        types_closets.clear_other_interiors(opening, 'ADJ_SHELVES')
        root = types_closets.find_starter_root(opening)
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


def _opening_for_insert(obj):
    """Resolve the opening an insert/config command targets from one
    object. On double islands a bay has FRONT and BACK openings - prefer
    the one obj lives under, falling back to the FRONT opening."""
    opening = types_closets.find_opening_cage(obj)
    if opening is not None and not obj.get(types_closets.TAG_BAY_CAGE):
        return opening
    bay = types_closets.find_bay_cage(obj)
    if bay is None:
        return opening
    openings = [c for c in bay.children
                if c.get(types_closets.TAG_OPENING_CAGE)]
    for c in openings:
        if c.get(types_closets.PROP_OPENING_SIDE, 'FRONT') == 'FRONT':
            return c
    return openings[0] if openings else opening


def _active_opening_for_insert(context):
    return _opening_for_insert(context.active_object)


def _selection_pool(context):
    """Selected objects + the active object (a right-click menu command
    runs on the active object, but shift-selected cages stay selected)."""
    pool = list(context.selected_objects)
    active = context.active_object
    if active is not None and active not in pool:
        pool.append(active)
    return pool


def _selected_openings(context):
    """Distinct target openings across the whole selection, so a config
    command applies to every shift-selected opening (or bay), not just
    the active one."""
    openings = []
    for obj in _selection_pool(context):
        opening = _opening_for_insert(obj)
        if opening is not None and opening not in openings:
            openings.append(opening)
    return openings


def _selected_bays(context):
    """Distinct bay cages across the whole selection (any selected
    object under a bay maps to that bay)."""
    bays = []
    for obj in _selection_pool(context):
        bay = types_closets.find_bay_cage(obj)
        if bay is not None and bay not in bays:
            bays.append(bay)
    return bays


def _reselect_cages(context, cages):
    """Restore a multi-cage selection after the shading pass
    (toggle_mode deselects everything). A config change can rebuild
    segment cages, so dead references are skipped."""
    for o in list(context.selected_objects):
        o.select_set(False)
    alive = []
    for cage in cages:
        try:
            cage.select_set(True)
            alive.append(cage)
        except (ReferenceError, RuntimeError):
            continue
    if alive:
        context.view_layer.objects.active = alive[0]


class _ClosetInsertDialog:
    """Shared plumbing for the opening-config insert dialogs."""

    # Which interior this dialog stands in the opening, if any. Naming
    # one is what makes the command replace whatever the opening was
    # already holding instead of building on top of it.
    interior_kind = None

    @classmethod
    def poll(cls, context):
        return types_closets.find_opening_cage(context.active_object) is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=250)

    def _commit(self, context, values):
        """Write a dialog's settings onto the active opening and redraw.

        Keys are field names on the opening's settings group, so a
        subclass names what it is setting rather than reaching for a
        storage key."""
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        for name, value in values.items():
            setattr(opening.hb_closet_opening, name, value)
        types_closets.clear_other_interiors(opening, self.interior_kind)
        root = types_closets.find_starter_root(opening)
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


def _drawer_fronts(opening):
    """A drawer bank's fronts, bottom drawer first. Rollout tray
    fronts share the role but not the bank."""
    return sorted(
        [c for c in opening.children
         if c.get('hb_part_role')
         == types_closets.PART_ROLE_DRAWER_FRONT
         and not c.get('hb_rollout')],
        key=lambda o: o.get('hb_drawer_index', 0))


def _read_drawer_front_heights(opening, qty):
    """What the drawers in a bank are holding, bottom drawer first, as
    (equal, standard size) pairs. A drawer nobody has sized is equal -
    it takes its share of the bank - and reads back as the standard
    size nearest the share it got, so unticking the box starts from
    what is on screen rather than from a default."""
    out = []
    for front in _drawer_fronts(opening)[:qty]:
        equal = not front.get(types_closets.PROP_UNLOCK_FRONT_HEIGHT, 0)
        key = const.nearest_drawer_front_height(
            float(front.get(types_closets.PROP_FRONT_HEIGHT,
                            const.DRAWER_FRONT_HEIGHT)))
        out.append((equal, key))
    return out


def _pin_drawer_front_heights(opening, sizes):
    """Hand each drawer in a bank the size it was given, or put it back
    on the share the bank works out for itself.

    A drawer holding a size of its own is held at it and the drawers
    still sharing absorb the difference. This is the same flag the
    viewport height label sets, so a height typed on screen and a size
    picked here mean the same thing to the solve."""
    for front, (equal, key) in zip(_drawer_fronts(opening), sizes):
        if equal:
            front[types_closets.PROP_UNLOCK_FRONT_HEIGHT] = 0
        else:
            front[types_closets.PROP_FRONT_HEIGHT] = \
                const.drawer_front_height(key)
            front[types_closets.PROP_UNLOCK_FRONT_HEIGHT] = 1


def _rollout_trays(opening):
    """A stack's pull-out trays, bottom tray first."""
    return sorted(
        [c for c in opening.children
         if c.get('hb_part_role') == types_closets.PART_ROLE_DRAWER_BOX
         and c.get('hb_rollout')],
        key=lambda o: o.get('hb_rollout_index', 0))


def _read_rollout_trays(opening, qty):
    """What the trays in a stack are holding, bottom tray first, as
    (equal, height, placed, location) rows. A tray nobody has sized is
    equal and reads back the height it was given; one nobody has placed
    reads back where the spacing put it. Either way a box unticked here
    starts from what is on screen rather than from a default."""
    out = []
    for tray in _rollout_trays(opening)[:qty]:
        out.append((
            not tray.get(types_closets.PROP_UNLOCK_TRAY_HEIGHT, 0),
            float(tray.get(types_closets.PROP_TRAY_HEIGHT,
                           const.ROLLOUT_HEIGHT)),
            bool(tray.get(types_closets.PROP_UNLOCK_TRAY_Z, 0)),
            float(tray.get(types_closets.PROP_TRAY_Z, 0.0))))
    return out


def _pin_rollout_trays(opening, rows):
    """Hand each tray in a stack the height and the location it was
    given, or put it back on what the stack works out for itself.

    A tray holding a height is held at it and the trays still sharing
    absorb the difference; a tray holding a location stands there and
    the rest keep their even spacing."""
    for tray, row in zip(_rollout_trays(opening), rows):
        equal, height, placed, z = row
        if equal:
            tray[types_closets.PROP_UNLOCK_TRAY_HEIGHT] = 0
        else:
            tray[types_closets.PROP_TRAY_HEIGHT] = height
            tray[types_closets.PROP_UNLOCK_TRAY_HEIGHT] = 1
        if placed:
            tray[types_closets.PROP_TRAY_Z] = z
            tray[types_closets.PROP_UNLOCK_TRAY_Z] = 1
        else:
            tray[types_closets.PROP_UNLOCK_TRAY_Z] = 0


# The most drawers the dialogs offer. Older jobs can hold more.
_DRAWER_QTY_MAX = 8


def _held_drawer_count(qty, held):
    """The drawer count a dialog stands for: what the field says, or -
    while the field still shows the clamped figure of a bank saved with
    more drawers than it offers - the bank's own count, left alone."""
    if held > _DRAWER_QTY_MAX and qty == _DRAWER_QTY_MAX:
        return held
    return qty


def _drawer_stack_height(opening):
    """Floor to the top of the shelf over a drawer bank, as it stands
    (reference Drawer Stack Height: the top shelf's height plus 3/4"). That
    is the cap shelf of a bank not filling its opening, or the shelf
    the opening stops under when it fills it. None with no bank."""
    if opening is None or not int(opening.hb_closet_opening.drawer_qty):
        return None
    st = types_closets.run_sizes(opening).shelf_thickness
    cap = next((c for c in opening.children
                if c.get(types_closets.PROP_DRAWER_CAP)), None)
    if cap is not None:
        return float(cap.matrix_world.translation.z) + st
    h = _opening_seg_height(opening)
    if h is None:
        return None
    return float(opening.matrix_world.translation.z) + h + st


def _draw_drawer_stack_height(layout, context, opening):
    height = _drawer_stack_height(opening)
    if height is None:
        return
    row = layout.row()
    row.enabled = False
    row.label(text="Drawer Stack Height: " + units.unit_to_string(
        context.scene.unit_settings, height))


class hb_closets_OT_add_drawers(_ClosetInsertDialog, bpy.types.Operator):
    """Set the drawer stack for the active opening (fronts stack from
    the bottom; each drawer gets a box behind its front). Filling the
    opening, the fronts divide it between them; not filling it, each
    front stands at the size it is given and a fixed shelf caps the
    stack with the space above left open."""
    bl_idname = "hb_closets.add_drawers"
    bl_label = "Add Drawers"
    bl_options = {'UNDO'}
    interior_kind = 'DRAWERS'

    # The reference offered one to eight drawers.
    qty: bpy.props.IntProperty(name="Drawer Quantity", default=3,
                               min=0, max=8)  # type: ignore
    # The count the opening had when the dialog opened. A bank saved
    # with more drawers than the field allows keeps its count until the
    # field is changed (_count).
    held_qty: bpy.props.IntProperty(
        default=0, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    def _count(self):
        return _held_drawer_count(self.qty, self.held_qty)
    fill: bpy.props.BoolProperty(
        name="Fill Opening",
        description="Divide the whole opening between the drawers - a "
                    "drawer given a height of its own holds it and the "
                    "rest share what is left. Off, every drawer stands "
                    "at the height set below and a fixed shelf caps "
                    "the stack",
        default=True)  # type: ignore
    clear_first: bpy.props.BoolProperty(
        name="Clear Opening First",
        description="Strip the opening (rods, shelves, doors) before "
                    "the drawers go in - the Change Opening entry sets "
                    "this",
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    drawer_box: bpy.props.EnumProperty(
        name="Drawer Box",
        items=_DRAWER_BOX_OVERRIDE_ITEMS,
        default='DEFAULT')  # type: ignore
    stretcher_width: bpy.props.FloatProperty(
        name="Drawer Stretcher Width",
        description="How far back from the front the stretcher "
                    "between one drawer and the next runs",
        default=const.DRAWER_STRETCHER_WIDTH, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    # Per-drawer sizes (front_1..front_10; the first `qty` are shown
    # and used). A drawer left equal takes an equal share of the
    # opening; unticking it holds that drawer at a standard size and
    # lets the drawers still sharing absorb the difference.
    for _i in range(1, 11):
        __annotations__['front_%d_equal' % _i] = bpy.props.BoolProperty(
            name="Equal", default=True,
            description="Let this drawer take an equal share of the bank "
                        "instead of holding a size of its own")
        __annotations__['front_%d_height' % _i] = bpy.props.EnumProperty(
            name="Drawer Height",
            items=const.DRAWER_FRONT_HEIGHT_ITEMS,
            default=const.DRAWER_FRONT_HEIGHT_KEY,
            description="Height this drawer's front is held at")
    del _i

    def invoke(self, context, event):
        opening = _active_opening_for_insert(context)
        if opening is not None:
            op = opening.hb_closet_opening
            # An opening with no bank yet opens on the count that fills
            # it, as the reference version's Drawers Filled did.
            self.held_qty = (int(op.drawer_qty)
                             or types_closets.default_drawer_qty(opening))
            self.qty = min(self.held_qty, _DRAWER_QTY_MAX)
            self.drawer_box = op.drawer_box_override or 'DEFAULT'
            self.stretcher_width = float(op.drawer_stretcher_width)
            pairs = _read_drawer_front_heights(opening, self._count())
            for i, (equal, key) in enumerate(pairs, 1):
                setattr(self, 'front_%d_equal' % i, equal)
                setattr(self, 'front_%d_height' % i, key)
            # A bank whose every front is holding a size of its own is
            # not filling the opening - it stops under its cap shelf -
            # so the dialog reads back that way.
            if pairs:
                self.fill = any(equal for equal, _k in pairs)
        return context.window_manager.invoke_props_dialog(self, width=330)

    def _sizes(self):
        """The bank as the dialog has it, bottom drawer first. A bank
        not filling the opening holds every front at its own size. A
        bank filling the opening with every drawer holding a size has
        nothing left to share out the rest, so its top drawer takes it
        up - otherwise the bank would stop short under its cap shelf
        with Fill Opening ticked."""
        sizes = [(self.fill and bool(getattr(self, 'front_%d_equal' % i)),
                  getattr(self, 'front_%d_height' % i))
                 for i in range(1, self._count() + 1)]
        if self._top_takes_rest(sizes):
            sizes[-1] = (True, sizes[-1][1])
        return sizes

    def _top_takes_rest(self, sizes):
        return bool(self.fill and sizes
                    and not any(equal for equal, _k in sizes))

    def _heights(self, context):
        """What each front in the bank will measure, worked out the way
        the solve works it out: a drawer holding a size measures that
        size, and the ones sharing divide what is left of the opening
        equally."""
        opening = _active_opening_for_insert(context)
        sizes = self._sizes()
        if opening is None:
            return [const.drawer_front_height(key)
                    for _equal, key in sizes]
        span = types_closets.drawer_front_span(opening, self._count())
        return types_closets._distribute_front_heights(
            span, [(const.drawer_front_height(key), not equal)
                   for equal, key in sizes])

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Drawers", icon='SNAP_VOLUME')
        col = box.column(align=True)
        col.prop(self, 'qty')
        col.prop(self, 'drawer_box')
        col.prop(self, 'stretcher_width')
        col.prop(self, 'fill')
        # The bank as it is built now (reference Drawer Stack Height).
        _draw_drawer_stack_height(box, context,
                                  _active_opening_for_insert(context))

        # A row per drawer, top drawer first and numbered from the top
        # the way the shop counts them. The bank is still stored and
        # built bottom drawer first (front_1 is the bottom), so only
        # the rows are turned over here. Filling the opening, a drawer
        # sharing it reads back
        # the height it is getting and one holding a size shows the
        # size instead, the ones still sharing taking up the
        # difference. Not filling it, every drawer is a size to set.
        if self._count() > self.qty:
            box.label(text="This bank has %d drawers; leave the count "
                           "at %d to keep them" % (self._count(), self.qty),
                      icon='INFO')
        if self.qty <= 0:
            return
        heights = self._heights(context)
        unit = context.scene.unit_settings
        box = layout.box()
        box.label(text="Drawer Heights", icon='MESH_GRID')
        col = box.column(align=True)
        for n, i in enumerate(range(self._count(), 0, -1), 1):
            row = col.row(align=True)
            row.label(text="Drawer %d" % n)
            if not self.fill:
                row.prop(self, 'front_%d_height' % i, text="")
                continue
            row.prop(self, 'front_%d_equal' % i, text="")
            if getattr(self, 'front_%d_equal' % i):
                row.label(text=units.unit_to_string(unit, heights[i - 1]))
            else:
                row.prop(self, 'front_%d_height' % i, text="")
        if not self.fill:
            box.label(text="A fixed shelf caps the stack; the space "
                           "above stays open", icon='INFO')
        elif not any(getattr(self, 'front_%d_equal' % i)
                     for i in range(1, self._count() + 1)):
            box.label(text="Drawer 1 takes up the rest of the opening",
                      icon='INFO')
        # A bank of drawers all holding sizes that add up to more than
        # the opening is squeezed to fit; say so rather than let the
        # sizes on screen read as what gets built.
        opening = _active_opening_for_insert(context)
        if opening is not None:
            span = types_closets.drawer_front_span(opening, self._count())
            wanted = sum(const.drawer_front_height(key)
                         for equal, key in self._sizes() if not equal)
            sharing = sum(1 for equal, _k in self._sizes() if equal)
            if wanted + sharing * const.MIN_DRAWER_FRONT > span + 1e-4:
                box.label(text="Sizes are more than the opening holds",
                          icon='ERROR')

    def execute(self, context):
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        if self.clear_first:
            # Change Opening semantics: the drawers replace whatever
            # the opening was holding, rods and doors included.
            types_closets.clear_opening_contents(opening)
        opening.hb_closet_opening.drawer_qty = self._count()
        opening.hb_closet_opening.drawer_stretcher_width = \
            self.stretcher_width
        # 'Use Default' clears the per-opening override so the box system
        # follows the project setting again.
        if self.drawer_box and self.drawer_box != 'DEFAULT':
            opening.hb_closet_opening.drawer_box_override = self.drawer_box
        else:
            opening.hb_closet_opening.property_unset('drawer_box_override')
        types_closets.clear_other_interiors(opening, self.interior_kind)
        root = types_closets.find_starter_root(opening)

        # The fronts have to be standing there before they can be told
        # what to hold, and the quantity just set is what decides how
        # many of them there are. Build the bank, then size it. The
        # bank fills the opening it is put in: the shelf above stays
        # where it is, and the drawers still sharing take up whatever
        # the sized ones leave.
        types_closets.recalculate_closet_starter(root)
        _pin_drawer_front_heights(opening, self._sizes())

        types_closets.recalculate_closet_starter(root)
        if not self.fill and self._count() > 0:
            # Not filling, the bank stops under a shelf that divides the
            # opening: the space above becomes an opening of its own.
            types_closets.split_above_drawer_bank(opening)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


_BOX_LABELS = {b[0]: b[1] for b in drawer_boxes_closets.BOX_TYPES}


def _box_size_names(tag):
    """(height name, length name) parsed from a box size tag such as
    'H251 L350'. WOOD/NONE map to a plain readout."""
    if not tag or tag in ('NONE', ''):
        return ('None', 'None')
    if tag == 'WOOD':
        return ('Wood', 'Wood')
    height_name = length_name = ""
    for part in str(tag).split():
        if part.startswith('H'):
            height_name = part[1:]
        elif part.startswith('L'):
            length_name = part[1:]
    return (height_name or '-', length_name or '-')


class hb_closets_OT_drawer_accessory(bpy.types.Operator):
    """Drawer Options for the selected drawer front: the current box
    system and its size names, a per-drawer box-system and size override,
    and a fitted jewelry tray. The tray choice also goes to every other
    selected drawer front, so a stack of drawers gets trays in one go;
    the overrides stay the active drawer's own."""
    bl_idname = "hb_closets.drawer_accessory"
    bl_label = "Drawer Options"
    bl_options = {'UNDO'}

    box_override: bpy.props.EnumProperty(
        name="Override Drawer Type",
        items=_DRAWER_BOX_OVERRIDE_ITEMS,
        default='DEFAULT')  # type: ignore
    override_depth: bpy.props.FloatProperty(
        name="Depth", default=0.0, min=0.0,
        unit='LENGTH', precision=4,
        description="Size the box from this depth instead of the "
                    "opening's - it still steps to a standard slide "
                    "length. A wood box is built to this depth as typed "
                    "(0 = from the opening)")  # type: ignore
    override_height: bpy.props.FloatProperty(
        name="Height", default=0.0, min=0.0,
        unit='LENGTH', precision=4,
        description="Size the box from this height instead of the "
                    "opening's - it still steps to a standard box "
                    "height (0 = from the opening)")  # type: ignore
    grain: bpy.props.EnumProperty(
        name="Grain",
        description="Which way the grain runs on this drawer front, "
                    "instead of following the room",
        items=materials_closets.GRAIN_OVERRIDE_ITEMS,
        default='DEFAULT')  # type: ignore
    jewelry_tray: bpy.props.EnumProperty(
        name="Jewelry Tray",
        items=types_closets.JEWELRY_TRAY_COLOR_ITEMS,
        default='NONE')  # type: ignore
    resize_to_fit: bpy.props.BoolProperty(
        name="Resize drawer to fit tray",
        description="Adjust this drawer's width so the tray fits",
        default=False)  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.get('hb_part_role')
                == types_closets.PART_ROLE_DRAWER_FRONT)

    def _front(self, context):
        obj = context.active_object
        if (obj is not None and obj.get('hb_part_role')
                == types_closets.PART_ROLE_DRAWER_FRONT):
            return obj
        return None

    def _other_fronts(self, context, front):
        """The other selected drawer fronts, which take the tray too."""
        return [o for o in (getattr(context, 'selected_objects', None) or ())
                if o is not front and o.get('hb_part_role')
                == types_closets.PART_ROLE_DRAWER_FRONT]

    def _write_tray(self, front):
        if self.jewelry_tray and self.jewelry_tray != 'NONE':
            front[types_closets.PROP_JEWELRY_TRAY] = self.jewelry_tray
        elif types_closets.PROP_JEWELRY_TRAY in front:
            del front[types_closets.PROP_JEWELRY_TRAY]

    def _write_all(self, context, front):
        """Write the dialog onto the active front and its tray onto the
        other selected fronts; returns every closet root touched."""
        self._write_front(front)
        roots = []
        for obj in [front] + self._other_fronts(context, front):
            if obj is not front:
                self._write_tray(obj)
            root = types_closets.find_starter_root(obj)
            if root is not None and root not in roots:
                roots.append(root)
        return roots

    def invoke(self, context, event):
        front = self._front(context)
        if front is not None:
            self.box_override = (
                front.get(types_closets.PROP_FRONT_BOX_OVERRIDE, '')
                or 'DEFAULT')
            self.override_depth = float(
                front.get(types_closets.PROP_BOX_DEPTH_OVERRIDE, 0.0))
            self.override_height = float(
                front.get(types_closets.PROP_BOX_HEIGHT_OVERRIDE, 0.0))
            self.jewelry_tray = (
                front.get(types_closets.PROP_JEWELRY_TRAY, '') or 'NONE')
            self.grain = (
                front.get(types_closets.PROP_FRONT_GRAIN, '') or 'DEFAULT')
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        layout = self.layout
        front = self._front(context)

        box = layout.box()
        if front is not None:
            resolved = front.get(types_closets.PROP_BOX_TYPE_RESOLVED, '')
            row = box.row()
            row.label(text="Current Drawer:")
            row.label(text=_BOX_LABELS.get(resolved, "-"))
        row = box.row()
        row.label(text="Override Drawer Type:")
        row.prop(self, 'box_override', text="")
        row = box.row(align=True)
        row.label(text="Override Size:")
        row.prop(self, 'override_depth')
        row.prop(self, 'override_height')
        if front is not None:
            h_name, l_name = _box_size_names(
                front.get(types_closets.PROP_BOX_SIZE_TAG, ''))
            row = box.row()
            row.label(text="Height Name:")
            row.label(text=h_name)
            row = box.row()
            row.label(text="Length Name:")
            row.label(text=l_name)
            open_h_mm = round(
                float(front.get(types_closets.PROP_OPEN_HEIGHT, 0.0))
                / 0.001, 1)
            row = box.row()
            row.label(text="Opening Height:")
            row.label(text=str(open_h_mm) + " mm")
            warning = front.get(types_closets.PROP_BOX_WARNING, '')
            if warning:
                box.label(text=warning, icon='ERROR')

        # Left on Use Default this front runs the way its opening
        # does, and the opening's own default is the room's, so the
        # readout names whichever of the two is speaking for it.
        room = context.scene.hb_closets
        row = box.row(align=True)
        row.label(text="Grain:")
        row.prop(self, 'grain', text="")
        if self.grain == 'DEFAULT':
            shared = ''
            if front is not None:
                opening = types_closets.find_opening_cage(front)
                if opening is not None:
                    shared = opening.hb_closet_opening.drawer_grain
            if shared in ('VERTICAL', 'HORIZONTAL'):
                source, value = "Opening", shared.capitalize()
            else:
                source = "Room"
                value = ("Vertical"
                         if room.closet_drawer_vertical_grain
                         else "Horizontal")
            row = box.row()
            row.label(text="")
            row.label(text="%s: %s" % (source, value))

        box = layout.box()
        row = box.row()
        row.label(text="Jewelry Tray:")
        row.prop(self, 'jewelry_tray', text="")
        others = len(self._other_fronts(context, front))
        if others:
            box.label(text="Also sets the tray on %d other selected "
                           "drawer%s" % (others, "" if others == 1 else "s"),
                      icon='INFO')
        if front is not None and self.jewelry_tray != 'NONE':
            inside = float(front.get('hb_inside_w', 0.0))
            depth = float(front.get('hb_open_depth', 0.0))
            bay_w = float(front.get(types_closets.PROP_TRAY_BAY_W, 0.0))
            box_d = float(front.get(types_closets.PROP_TRAY_BOX_D, 0.0))
            name = types_closets.jewelry_tray_name(
                self.jewelry_tray, inside, depth, bay_w, box_d)
            if name:
                box.label(text="Tray: " + name)
            elif self.jewelry_tray in types_closets.JEWELRY_TRAY_CONTOUR:
                # A contour kit is ruled out by the box length, which a
                # width change cannot fix.
                why = types_closets.contour_tray_size(bay_w, box_d)[1]
                box.label(text=why or "No contour tray fits this drawer.",
                          icon='ERROR')
            else:
                box.label(text="Drawer size not valid for this tray.",
                          icon='ERROR')
                box.prop(self, 'resize_to_fit')

    def _write_front(self, front):
        """Store the dialog's overrides and tray choice on the front,
        clearing each when it is left at its default."""
        # Box-system override (Use Default clears it).
        if self.box_override and self.box_override != 'DEFAULT':
            front[types_closets.PROP_FRONT_BOX_OVERRIDE] = self.box_override
        elif types_closets.PROP_FRONT_BOX_OVERRIDE in front:
            del front[types_closets.PROP_FRONT_BOX_OVERRIDE]
        # Size overrides (0 clears them).
        if self.override_depth > 0.0:
            front[types_closets.PROP_BOX_DEPTH_OVERRIDE] = self.override_depth
        elif types_closets.PROP_BOX_DEPTH_OVERRIDE in front:
            del front[types_closets.PROP_BOX_DEPTH_OVERRIDE]
        if self.override_height > 0.0:
            front[types_closets.PROP_BOX_HEIGHT_OVERRIDE] = self.override_height
        elif types_closets.PROP_BOX_HEIGHT_OVERRIDE in front:
            del front[types_closets.PROP_BOX_HEIGHT_OVERRIDE]
        # Grain (Use Default clears it back to the room's setting).
        if self.grain and self.grain != 'DEFAULT':
            front[types_closets.PROP_FRONT_GRAIN] = self.grain
        elif types_closets.PROP_FRONT_GRAIN in front:
            del front[types_closets.PROP_FRONT_GRAIN]
        # Jewelry tray.
        self._write_tray(front)

    def check(self, context):
        """Live re-solve: apply the current choices and rebuild so the
        readouts (current drawer, size names, tray) update as edited."""
        front = self._front(context)
        if front is None:
            return False
        for root in self._write_all(context, front):
            types_closets.recalculate_closet_starter(root)
            # Grain is a material choice, so the run has to be
            # re-finished for the change to show while the dialog is
            # still open.
            _apply_finish(root)
        return True

    def execute(self, context):
        front = self._front(context)
        if front is None:
            return {'CANCELLED'}
        own = types_closets.find_starter_root(front)
        for root in self._write_all(context, front):
            types_closets.recalculate_closet_starter(root)
            # A drawer too small/large for the tray can size itself to
            # fit (the active one, which the dialog's readout is about).
            if self.resize_to_fit and root is own:
                types_closets.resize_for_jewelry_tray(front)
            _apply_finish(root)
            _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_resize_drawer_for_tray(bpy.types.Operator):
    """Resize the selected drawer's width so its assigned jewelry tray
    fits. A single-bay closet grows overall; a multi-bay closet resizes
    just this bay and lets the others redistribute."""
    bl_idname = "hb_closets.resize_drawer_for_tray"
    bl_label = "Resize Drawer to Fit Tray"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None
                and obj.get('hb_part_role')
                == types_closets.PART_ROLE_DRAWER_FRONT
                and bool(obj.get(types_closets.PROP_JEWELRY_TRAY, '')))

    def execute(self, context):
        front = context.active_object
        changed = types_closets.resize_for_jewelry_tray(front)
        root = types_closets.find_starter_root(front)
        if root is not None:
            _apply_finish(root)
            _apply_selection_shading(context, root)
        if not changed:
            self.report({'INFO'}, "Drawer already fits the tray.")
        return {'FINISHED'}


class hb_closets_OT_add_doors(_ClosetInsertDialog, bpy.types.Operator):
    """Add a door front to the active opening. No dialog - the menu
    entries bake the swing in, the tilt-out hamper among them; picking a
    different entry replaces the existing fronts. Delete Part on a door
    removes it."""
    bl_idname = "hb_closets.add_doors"
    bl_label = "Add Door"
    bl_options = {'UNDO'}

    swing: bpy.props.EnumProperty(
        name="Swing",
        items=[('NONE', "None", "Remove doors"),
               ('LEFT', DL.LEFT_SWING, "Single door hinged left"),
               ('RIGHT', DL.RIGHT_SWING, "Single door hinged right"),
               ('DOUBLE', DL.DOUBLE, "Pair of doors"),
               ('LIFT_UP', DL.LIFT_UP, "Single top-hinged lift-up door"),
               ('TILT_OUT', "Tilt Out Hamper",
                "Single bottom-hinged front that tilts out, with a wire "
                "basket behind it")],
        default='LEFT')  # type: ignore
    side: bpy.props.EnumProperty(
        name="Side",
        description="Face of the bay a bay-wide front hangs on (a double "
                    "island has a back face too)",
        items=[('FRONT', "Front", ""), ('BACK', "Back", "")],
        default='FRONT')  # type: ignore

    def invoke(self, context, event):
        # Direct action, no dialog (menu entries carry the props).
        return self.execute(context)

    def execute(self, context):
        swing = '' if self.swing == 'NONE' else self.swing
        obj = context.active_object
        # Right-clicked a BAY cage -> doors span the whole bay; an
        # OPENING cage -> doors scope to that opening (segment).
        if obj is not None and obj.get(types_closets.TAG_BAY_CAGE):
            bay = types_closets.find_bay_cage(obj)
            root = types_closets.find_starter_root(bay)
            if bay is None or root is None:
                return {'CANCELLED'}
            # The bay's front relays the run out itself, so the whole
            # write burst is held to the one solve at the end.
            with types_closets.suspend_recalc():
                bp = bay.hb_closet_bay
                if self.side == 'BACK':
                    bp.back_door_swing = swing
                else:
                    bp.door_swing = swing
                # Bay-wide doors supersede opening doors on their side;
                # door openings get default adjustable shelves behind
                # them (seed_door_shelves skips occupied ones).
                for op in bay.children:
                    if (op.get(types_closets.TAG_OPENING_CAGE)
                            and op.get(types_closets.PROP_OPENING_SIDE,
                                       'FRONT') == self.side):
                        op.hb_closet_opening.door_swing = ''
                        if swing and swing != 'TILT_OUT':
                            types_closets.seed_door_shelves(op)
                types_closets.recalculate_closet_starter(root)
            _apply_finish(root)
            _apply_selection_shading(context, root)
            return {'FINISHED'}
        # Door openings get default adjustable shelves behind them
        # (skipped for hampers and occupied openings).
        if swing and swing != 'TILT_OUT':
            opening = _active_opening_for_insert(context)
            if opening is not None:
                types_closets.seed_door_shelves(opening)
        return self._commit(context, {
            'door_swing': swing,
        })


class hb_closets_OT_add_cubbies(_ClosetInsertDialog, bpy.types.Operator):
    """Set the cubby grid for the active opening (1x1 removes it). The
    grid can take a band at the bottom or the top of the opening rather
    than the whole of it, which leaves the rest of the opening free."""
    bl_idname = "hb_closets.add_cubbies"
    bl_label = "Cubbies"
    bl_options = {'UNDO'}
    interior_kind = 'CUBBIES'

    cols: bpy.props.IntProperty(name="Columns", default=3, min=1, max=12)  # type: ignore
    rows: bpy.props.IntProperty(name="Rows", default=3, min=1, max=12)  # type: ignore
    setback: bpy.props.FloatProperty(
        name="Setback",
        description="How far the cubby divisions and shelves sit back "
                    "from the front edge of the opening",
        default=const.CUBBY_SETBACK, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    placement: bpy.props.EnumProperty(
        name="Placement",
        description="Whether the grid takes a band of the opening or "
                    "the whole of it",
        items=const.CUBBY_PLACEMENT_ITEMS, default='BOTTOM')  # type: ignore
    cubby_height: bpy.props.FloatProperty(
        name="Cubby Height",
        description="How tall the band of cubbies stands",
        default=const.CUBBY_HEIGHT, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore

    def invoke(self, context, event):
        opening = _active_opening_for_insert(context)
        if opening is not None:
            op = opening.hb_closet_opening
            # One by one is no grid at all, so the dialog opens on the
            # standard 3x3 rather than showing the empty state back.
            if op.cubby_cols > 1 or op.cubby_rows > 1:
                self.cols = int(op.cubby_cols)
                self.rows = int(op.cubby_rows)
                # A grid reads back where it was put and how tall its
                # band stands, so either can be changed afterwards
                # (reference Cubbies). A band whose capping shelf has gone
                # since - or a grid from before this was recorded -
                # fills its opening, and reads back that way.
                if types_closets.cubby_band_cap(opening) is not None:
                    self.placement = op.cubby_placement
                    self.cubby_height = float(op.cubby_height)
                else:
                    self.placement = 'FILL'
            else:
                self.cols = 3
                self.rows = 3
                self.placement = 'BOTTOM'
            self.setback = float(op.cubby_setback)
        return context.window_manager.invoke_props_dialog(self, width=250)

    def draw(self, context):
        col = self.layout.column(align=True)
        col.prop(self, 'cols')
        col.prop(self, 'rows')
        col.prop(self, 'setback')
        col = self.layout.column(align=True)
        col.prop(self, 'placement')
        if self.placement != 'FILL':
            col.prop(self, 'cubby_height')

    def execute(self, context):
        values = {'cubby_cols': self.cols,
                  'cubby_rows': self.rows,
                  'cubby_setback': self.setback,
                  'cubby_placement': 'FILL'}
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        banded = types_closets.cubby_band_cap(opening) is not None
        if self.placement == 'FILL' and not banded:
            return self._commit(context, values)
        root = types_closets.find_starter_root(opening)
        # The band is capped by a lock shelf as the reference's Cubbies were - a
        # splitting shelf in a whole segment, one cut to the column in
        # a divided one. Only an opening with no room for the band and
        # its shelf takes the grid whole (apply_cubbies). A band already
        # in is resized or moved (edit_cubbies).
        target = types_closets.edit_cubbies(
            opening, self.cols, self.rows, self.setback,
            self.placement, self.cubby_height)
        if target is None or root is None:
            return {'CANCELLED'}
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


_TOO_MANY_DIVISIONS = (
    "This row has more divisions than the dialog can hold - drag them "
    "or delete some instead")


def _bay_interior_width(bay):
    """The width a bay's divisions are measured across (its cage)."""
    try:
        return float(hb_types.GeoNodeCage(bay).get_input('Dim X'))
    except Exception:
        return 0.0


class hb_closets_OT_divide_opening(bpy.types.Operator):
    """Split the active opening left and right into columns. Each column
    is an opening of its own and takes its own contents; deleting a
    division merges the columns either side of it back together."""
    bl_idname = "hb_closets.divide_opening"
    bl_label = "Divide Opening"
    bl_options = {'UNDO'}

    qty: bpy.props.IntProperty(
        name="Divisions",
        description="How many divisions to stand in the opening. One "
                    "more column than that comes out of it",
        default=1, min=1, max=_MAX_DIVISIONS)  # type: ignore
    # One entry per column. A column that is sharing takes an equal cut
    # of whatever the columns holding a width leave behind, which is the
    # way the prior library had it - and for the same reason the last
    # sharing column cannot be turned off: something has to take up the
    # slack when the run is resized.
    widths: bpy.props.FloatVectorProperty(
        name="Width",
        description="Width of a column that is holding its own size",
        size=_MAX_DIVISIONS + 1, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    share: bpy.props.BoolVectorProperty(
        name="Share",
        description="Let this column take an equal cut of what is left "
                    "over instead of holding a width of its own",
        size=_MAX_DIVISIONS + 1,
        default=(True,) * (_MAX_DIVISIONS + 1))  # type: ignore
    # Re-open a division already in (the reference reopened its splitter's
    # prompts on right-click): the group of the division named here -
    # or of the right-clicked division or column - is edited in place
    # rather than a new one put inside the opening.
    edit: bpy.props.BoolProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    target_div: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    # Read once on invoke so the dialog can show what the sharing
    # columns work out to. Never read by execute, which measures the
    # opening again - the operator has to work run from a script too.
    _span = 0.0
    _pt = 0.0

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is not None and obj.get('hb_part_role') == \
                types_closets.PART_ROLE_DIVISION:
            return True
        return _active_opening_for_insert(context) is not None

    def _edit_group(self, context):
        """(bay, every division in the bay, the group's divisions) when
        editing one, else None."""
        obj = (bpy.data.objects.get(self.target_div)
               if self.target_div else None)
        if obj is None:
            active = context.active_object
            if not self.edit and (
                    active is None or active.get('hb_part_role')
                    != types_closets.PART_ROLE_DIVISION):
                return None
            obj = types_closets.division_to_edit(active)
        if obj is None or obj.parent is None:
            return None
        bay = obj.parent
        divs = [c for c in bay.children
                if c.get('hb_part_role') == types_closets.PART_ROLE_DIVISION]
        return bay, divs, types_closets.division_group_members(divs, obj)

    def _solve(self, span, pt):
        """Width of every column, left to right."""
        n = int(self.qty) + 1
        sharing = [bool(self.share[i]) for i in range(n)]
        if not any(sharing):
            sharing[n - 1] = True
        out = [0.0] * n
        held = 0.0
        for i in range(n):
            if not sharing[i]:
                out[i] = max(float(self.widths[i]), 0.0)
                held += out[i]
        rest = [i for i in range(n) if sharing[i]]
        each = (span - int(self.qty) * pt - held) / len(rest)
        for i in rest:
            out[i] = each
        return out

    def _length_text(self, context, value):
        try:
            return bpy.utils.units.to_string(
                context.scene.unit_settings.system, 'LENGTH', value,
                precision=4)
        except Exception:
            return "%.4f" % value

    def invoke(self, context, event):
        group = self._edit_group(context)
        if group is not None and group[2]:
            # Opened on what is there: how many divisions, the span
            # they share and each column's width, sharing or held.
            bay, divs, members = group
            if len(members) > _MAX_DIVISIONS:
                # An older file's row is read as one set, nested
                # divisions and all; more than the dialog holds could
                # only be shown by dropping some, so it is not opened.
                self.report({'WARNING'}, _TOO_MANY_DIVISIONS)
                return {'CANCELLED'}
            self.target_div = members[0].name
            self._pt = float(types_closets.run_sizes(bay).panel_thickness)
            bay_w = _bay_interior_width(bay)
            x0, x1 = types_closets.division_group_span(
                divs, members, bay_w, self._pt)
            self._span = x1 - x0
            self.qty = len(members)
            now = types_closets.division_group_widths(
                divs, members, bay_w, self._pt)
            share = [bool(v) for v in members[0].get(
                types_closets.PROP_DIV_SHARE, ())]
            if len(share) != len(now):
                # An older division has no columns written down: equal
                # ones read as sharing, anything else as held.
                equal = max(now) - min(now) < 1e-4
                share = [equal] * len(now)
            for i in range(_MAX_DIVISIONS + 1):
                self.share[i] = share[i] if i < len(share) else True
                self.widths[i] = now[i] if i < len(now) else now[-1]
            return context.window_manager.invoke_props_dialog(
                self, width=320)
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        try:
            self._span = float(
                hb_types.GeoNodeCage(opening).get_input('Dim X'))
        except Exception:
            self._span = 0.0
        self._pt = float(types_closets.run_sizes(opening).panel_thickness)
        # Everything starts sharing, so the dialog opens on an even
        # split. A column only shows a field once it is taken off
        # sharing, and it starts from the even split so the number in
        # front of the user is the one already on the screen.
        even = self._solve(self._span, self._pt)
        for i in range(_MAX_DIVISIONS + 1):
            self.share[i] = True
            self.widths[i] = even[0]
        return context.window_manager.invoke_props_dialog(self, width=320)

    def check(self, context):
        return True

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'qty')
        widths = self._solve(self._span, self._pt)
        sharing = sum(1 for i in range(int(self.qty) + 1) if self.share[i])
        col = layout.column(align=True)
        for i in range(int(self.qty) + 1):
            row = col.row(align=True)
            if self.share[i] and sharing == 1:
                row.label(text="", icon='BLANK1')
            else:
                row.prop(self, 'share', index=i, text="")
            row.label(text="Column %d Width:" % (i + 1))
            if self.share[i]:
                row.label(text=self._length_text(context, widths[i]))
            else:
                row.prop(self, 'widths', index=i, text="")
        if min(widths) < const.DIVISION_MIN_WIDTH:
            layout.label(text="That leaves a column too narrow to build",
                         icon='ERROR')

    def _columns(self):
        """(share, widths) for the group's columns as the dialog has
        them - the last sharing one stands in when none is."""
        n = int(self.qty) + 1
        share = [bool(self.share[i]) for i in range(n)]
        if not any(share):
            share[n - 1] = True
        return share, [float(self.widths[i]) for i in range(n)]

    def _execute_edit(self, context, group):
        """Re-lay a division group already in: the same divisions moved
        when the count is unchanged, otherwise the group taken out and
        put back in with the new count, keeping its number so the
        groups inside its columns still stand inside them."""
        bay, divs, members = group
        if len(members) > _MAX_DIVISIONS:
            self.report({'WARNING'}, _TOO_MANY_DIVISIONS)
            return {'CANCELLED'}
        root = types_closets.find_starter_root(bay)
        if root is None:
            return {'CANCELLED'}
        pt = float(types_closets.run_sizes(bay).panel_thickness)
        x0, x1 = types_closets.division_group_span(
            divs, members, _bay_interior_width(bay), pt)
        widths = self._solve(x1 - x0, pt)
        if min(widths) < const.DIVISION_MIN_WIDTH:
            self.report({'WARNING'},
                        "The opening is too narrow to divide that far")
            return {'CANCELLED'}
        share, held = self._columns()
        g = types_closets._div_group(members[0])
        if members[0].get(types_closets.PROP_DIV_GROUP) is None:
            # Older divisions taken on as a group are numbered below
            # every group already in the bay: anything put inside one
            # of their columns since came after them.
            g = min([types_closets._div_group(d) for d in divs
                     if d.get(types_closets.PROP_DIV_GROUP) is not None]
                    + [0]) - 2
        # The dialog opens on the group's own count, so only a count the
        # person changed rebuilds the divisions; otherwise the same ones
        # are moved.
        if len(members) != int(self.qty):
            new = []
            x = x0
            for i in range(int(self.qty)):
                x += widths[i]
                new.append(types_closets.add_division(members[0], x))
                x += pt
            for div in members:
                types_closets._remove_part_tree(div)
            members = [d for d in new if d is not None]
        types_closets.set_division_group(members, g, share, held)
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}

    def execute(self, context):
        group = self._edit_group(context)
        if group is not None and group[2]:
            return self._execute_edit(context, group)
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        root = types_closets.find_starter_root(opening)
        if root is None:
            return {'CANCELLED'}
        try:
            span = float(hb_types.GeoNodeCage(opening).get_input('Dim X'))
        except Exception:
            span = 0.0
        pt = float(types_closets.run_sizes(opening).panel_thickness)
        widths = self._solve(span, pt)
        if min(widths) < const.DIVISION_MIN_WIDTH:
            self.report({'WARNING'},
                        "The opening is too narrow to divide that far")
            return {'CANCELLED'}
        # Divisions are placed against the bay, so they are measured
        # from the left edge of the opening rather than from zero - an
        # opening that is already a column does not start at the panel.
        x = float(opening.get('hb_seg_left', 0.0))
        bay = types_closets.find_bay_cage(opening)
        g = types_closets.next_division_group(bay) if bay else 0
        new = []
        for i in range(int(self.qty)):
            x += widths[i]
            new.append(types_closets.add_division(opening, x))
            x += pt
        # Remembered as one group, so it can be opened again and its
        # equal columns stay equal when the bay is resized.
        share, held = self._columns()
        types_closets.set_division_group(
            [d for d in new if d is not None], g, share, held)
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_split_opening(bpy.types.Operator):
    """Split the active opening top and bottom with a fixed shelf at a
    set height. Each part is an opening of its own and takes its own
    contents - the same split a fixed shelf from the library makes,
    typed in rather than placed with the mouse."""
    bl_idname = "hb_closets.split_opening"
    bl_label = "Split with Fixed Shelf"
    bl_options = {'UNDO'}

    height: bpy.props.FloatProperty(
        name="Opening Below",
        description="Room under the shelf, from the bottom of the "
                    "opening. Snaps to the nearest system hole",
        default=0.0, min=0.0, unit='LENGTH',
        precision=4)  # type: ignore

    @classmethod
    def poll(cls, context):
        opening = _active_opening_for_insert(context)
        if opening is None:
            return False
        if opening.get(types_closets.TAG_CORNER_OPENING_CAGE):
            cls.poll_message_set(
                "Place a corner shelf from the library instead")
            return False
        return True

    @staticmethod
    def _interior_h(opening):
        try:
            return float(hb_types.GeoNodeCage(opening).get_input('Dim Z'))
        except Exception:
            return 0.0

    @staticmethod
    def _snap(opening, z):
        # Holes are laid out from the bay interior bottom, so snap in
        # bay terms and come back to the opening.
        seg_bottom = float(opening.get('hb_seg_bottom', 0.0))
        return const.snap_system_hole(seg_bottom + z) - seg_bottom

    def invoke(self, context, event):
        opening = _active_opening_for_insert(context)
        h = self._interior_h(opening)
        st = float(types_closets.run_sizes(opening).shelf_thickness)
        self.height = max(0.0, self._snap(opening, (h - st) / 2.0))
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'height')
        opening = _active_opening_for_insert(context)
        if opening is not None:
            h = self._interior_h(opening)
            st = float(types_closets.run_sizes(opening).shelf_thickness)
            z = self._snap(opening, self.height)
            unit_settings = context.scene.unit_settings
            layout.label(text="Opening Above: " + units.unit_to_string(
                unit_settings, max(0.0, h - z - st)))

    def execute(self, context):
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        root = types_closets.find_starter_root(opening)
        if root is None:
            return {'CANCELLED'}
        h = self._interior_h(opening)
        st = float(types_closets.run_sizes(opening).shelf_thickness)
        z = self._snap(opening, float(self.height))
        if z < const.SYSTEM_PITCH or z + st > h - const.SYSTEM_PITCH:
            self.report({'WARNING'},
                        "Put the shelf inside the opening, clear of its "
                        "top and bottom")
            return {'CANCELLED'}
        shelf = types_closets.add_fixed_shelf(opening, z)
        # A lock shelf, like one dropped from the library, so it can be
        # put back on clips later.
        shelf[types_closets.PROP_SHELF_LOCKED] = 1
        _apply_finish(root)
        types_closets.recalculate_closet_starter(root)
        _apply_selection_shading(context, root, keep_active=False)
        return {'FINISHED'}


class hb_closets_OT_add_rollouts(_ClosetInsertDialog, bpy.types.Operator):
    """Set the pull-out (rollout) trays for the active opening. A tray
    stands the given Rollout Height and the stack is spaced evenly (0
    quantity removes them); a tray can hold a height and a location of
    its own while the rest of the stack carries on sharing."""
    bl_idname = "hb_closets.add_rollouts"
    bl_label = "Rollout Trays"
    bl_options = {'UNDO'}
    interior_kind = 'ROLLOUTS'

    qty: bpy.props.IntProperty(name="Quantity",
                               default=const.ROLLOUT_DEFAULT_QTY,
                               min=0, max=12)  # type: ignore
    rollout_height: bpy.props.FloatProperty(
        name="Rollout Height",
        description="Height of a tray that is sharing the stack "
                    "rather than holding a height of its own",
        default=const.ROLLOUT_HEIGHT,
        unit='LENGTH', precision=4)  # type: ignore
    # Per-tray height and location (tray_1..tray_12; the first `qty` are
    # shown and used). A tray left equal stands the stack's height and
    # takes the spacing the stack works out; unticking either box holds
    # that tray and lets the rest carry on sharing.
    for _i in range(1, 13):
        __annotations__['tray_%d_equal' % _i] = bpy.props.BoolProperty(
            name="Equal", default=True,
            description="Let tray %d stand the stack's height instead "
                        "of holding a height of its own" % _i)
        __annotations__['tray_%d_height' % _i] = bpy.props.FloatProperty(
            name="Tray %d Height" % _i,
            description="Height tray %d is held at" % _i,
            default=const.ROLLOUT_HEIGHT, min=0.0,
            unit='LENGTH', precision=4)
        __annotations__['tray_%d_placed' % _i] = bpy.props.BoolProperty(
            name="Set Location", default=False,
            description="Stand tray %d at a location of its own "
                        "instead of at the spacing the stack works "
                        "out" % _i)
        __annotations__['tray_%d_z' % _i] = bpy.props.FloatProperty(
            name="Tray %d Location" % _i,
            description="How far tray %d stands above the bottom of "
                        "the opening" % _i,
            default=0.0, min=0.0, unit='LENGTH', precision=4)
    del _i

    def invoke(self, context, event):
        opening = _active_opening_for_insert(context)
        if opening is not None:
            op = opening.hb_closet_opening
            self.qty = int(op.rollout_qty) or const.ROLLOUT_DEFAULT_QTY
            self.rollout_height = float(op.rollout_height)
            for i, row in enumerate(
                    _read_rollout_trays(opening, self.qty), 1):
                equal, height, placed, z = row
                setattr(self, 'tray_%d_equal' % i, equal)
                setattr(self, 'tray_%d_height' % i, height)
                setattr(self, 'tray_%d_placed' % i, placed)
                setattr(self, 'tray_%d_z' % i, z)
        return context.window_manager.invoke_props_dialog(self, width=330)

    def _rows(self):
        """The stack as the dialog has it, bottom tray first."""
        return [(bool(getattr(self, 'tray_%d_equal' % i)),
                 float(getattr(self, 'tray_%d_height' % i)),
                 bool(getattr(self, 'tray_%d_placed' % i)),
                 float(getattr(self, 'tray_%d_z' % i)))
                for i in range(1, self.qty + 1)]

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Rollout Trays", icon='SNAP_VOLUME')
        col = box.column(align=True)
        col.prop(self, 'qty')
        col.prop(self, 'rollout_height')
        if self.qty <= 0:
            return
        # A row per tray, bottom tray first, the order the stack is
        # built in. A tray sharing the stack reads back the height it
        # is getting; one holding a height shows that instead.
        box = layout.box()
        box.label(text="Tray Heights and Locations", icon='MESH_GRID')
        col = box.column(align=True)
        for i in range(1, self.qty + 1):
            row = col.row(align=True)
            row.label(text="Tray %d" % i)
            row.prop(self, 'tray_%d_equal' % i, text="")
            if getattr(self, 'tray_%d_equal' % i):
                row.label(text=units.unit_to_string(
                    context.scene.unit_settings, self.rollout_height))
            else:
                row.prop(self, 'tray_%d_height' % i, text="")
            row.prop(self, 'tray_%d_placed' % i, text="", icon='PINNED')
            if getattr(self, 'tray_%d_placed' % i):
                row.prop(self, 'tray_%d_z' % i, text="")

    def execute(self, context):
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        opening.hb_closet_opening.rollout_qty = self.qty
        opening.hb_closet_opening.rollout_height = self.rollout_height
        types_closets.clear_other_interiors(opening, self.interior_kind)
        root = types_closets.find_starter_root(opening)
        # The trays have to be standing there before they can be told
        # what to hold, and the quantity just set is what decides how
        # many of them there are. Build the stack, then size it.
        types_closets.recalculate_closet_starter(root)
        _pin_rollout_trays(opening, self._rows())
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_add_slanted_shelves(_ClosetInsertDialog,
                                        bpy.types.Operator):
    """Set the slanted shoe shelves for the active opening: a stack of
    tilted shelves, each with a metal shoe fence across the front (0
    quantity removes them)."""
    bl_idname = "hb_closets.add_slanted_shelves"
    bl_label = "Slanted Shoe Shelves"
    bl_options = {'UNDO'}
    interior_kind = 'SLANTED_SHELVES'

    qty: bpy.props.IntProperty(name="Shelf Quantity", default=4,
                               min=0, max=10)  # type: ignore
    spacing: bpy.props.FloatProperty(
        name="Distance Between Shelves", default=0.2032,  # 8"
        unit='LENGTH', precision=4)  # type: ignore
    angle: bpy.props.FloatProperty(
        name="Shelf Angle", default=math.radians(17.25),
        subtype='ANGLE', unit='ROTATION')  # type: ignore
    color: bpy.props.EnumProperty(
        name="Fence Color",
        items=types_closets.SHOE_FENCE_COLOR_ITEMS,
        default=types_closets.SHOE_FENCE_COLORS[0])  # type: ignore
    location_z: bpy.props.FloatProperty(
        name="Vertical Location",
        description="Height of the bottom shoe shelf off the floor of "
                    "the opening",
        default=0.0, min=0.0, unit='LENGTH', precision=4)  # type: ignore

    def invoke(self, context, event):
        opening = _active_opening_for_insert(context)
        if opening is not None:
            op = opening.hb_closet_opening
            self.qty = (int(op.slant_qty)
                        or types_closets.default_slant_qty(opening))
            self.spacing = float(op.slant_spacing)
            self.angle = float(op.slant_angle)
            self.color = types_closets.shoe_fence_color(op.slant_color)
            self.location_z = float(op.slant_z)
        return context.window_manager.invoke_props_dialog(self, width=280)

    def execute(self, context):
        return self._commit(context, {
            'slant_qty': self.qty,
            'slant_spacing': self.spacing,
            'slant_angle': self.angle,
            'slant_color': self.color,
            'slant_z': self.location_z,
            # This dialog sets the library's own fence, so it clears any
            # other line an opening was carrying.
            'slant_fence_line': '',
        })


class hb_closets_OT_change_bay(bpy.types.Operator):
    """Rebuild every selected bay as a standard configuration (clears
    the bays' current contents first). Shift-select several bays to
    change them all at once; anything selected under a bay counts."""
    bl_idname = "hb_closets.change_bay"
    bl_label = "Bay Configuration"
    bl_options = {'UNDO'}

    config: bpy.props.EnumProperty(
        name="Configuration",
        items=[(cid, label, "") for cid, label in types_closets.BAY_CONFIGS],
        default='ADJ_SHELVES')  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.find_bay_cage(context.active_object) is not None

    def execute(self, context):
        bays = _selected_bays(context)
        if not bays:
            return {'CANCELLED'}
        applied = 0
        roots = []
        for bay in bays:
            try:
                if not types_closets.apply_bay_config(bay, self.config):
                    continue
            except ReferenceError:
                # An earlier apply rebuilt this cage out from under us.
                continue
            applied += 1
            root = types_closets.find_starter_root(bay)
            if root is not None and root not in roots:
                roots.append(root)
        if not applied:
            return {'CANCELLED'}
        for root in roots:
            _apply_finish(root)
            _apply_selection_shading(context, root)
        from .. import bay_card
        for bay in bays:
            try:
                bay_card.remember_config(bay, self.config)
            except ReferenceError:
                pass
        _reselect_cages(context, bays)
        if applied > 1:
            self.report({'INFO'}, f"Changed {applied} bays")
        return {'FINISHED'}


# Clipboards for copy/paste of bay & opening contents (survive object
# deletion; a copy persists until overwritten so it can paste to many).
_bay_clipboard = None
_opening_clipboard = None


class hb_closets_OT_copy_bay(bpy.types.Operator):
    """Copy all contents of the active bay to the clipboard, to paste
    onto other bays."""
    bl_idname = "hb_closets.copy_bay"
    bl_label = "Copy Bay"

    @classmethod
    def poll(cls, context):
        return types_closets.find_bay_cage(context.active_object) is not None

    def execute(self, context):
        global _bay_clipboard
        bay = types_closets.find_bay_cage(context.active_object)
        if bay is None:
            return {'CANCELLED'}
        _bay_clipboard = types_closets.serialize_bay(bay)
        self.report({'INFO'}, "Bay contents copied")
        return {'FINISHED'}


class hb_closets_OT_paste_bay(bpy.types.Operator):
    """Replace the active bay's contents with the copied bay."""
    bl_idname = "hb_closets.paste_bay"
    bl_label = "Paste Bay"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return (_bay_clipboard is not None
                and types_closets.find_bay_cage(context.active_object)
                is not None)

    def execute(self, context):
        bay = types_closets.find_bay_cage(context.active_object)
        root = types_closets.find_starter_root(bay)
        if bay is None or not types_closets.apply_bay_data(
                bay, _bay_clipboard):
            return {'CANCELLED'}
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_copy_opening(bpy.types.Operator):
    """Copy the active opening's contents to the clipboard."""
    bl_idname = "hb_closets.copy_opening"
    bl_label = "Copy Opening"

    @classmethod
    def poll(cls, context):
        return (types_closets.find_opening_cage(context.active_object)
                is not None)

    def execute(self, context):
        global _opening_clipboard
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        _opening_clipboard = types_closets.serialize_opening(opening)
        self.report({'INFO'}, "Opening contents copied")
        return {'FINISHED'}


class hb_closets_OT_paste_opening(bpy.types.Operator):
    """Replace the contents of every selected opening with the copied
    opening. Shift-select several openings to paste into them all at
    once, as Change Opening does."""
    bl_idname = "hb_closets.paste_opening"
    bl_label = "Paste Opening"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return (_opening_clipboard is not None
                and types_closets.find_opening_cage(context.active_object)
                is not None)

    def execute(self, context):
        openings = _selected_openings(context)
        if not openings:
            opening = _active_opening_for_insert(context)
            openings = [opening] if opening is not None else []
        if not openings:
            return {'CANCELLED'}
        applied = 0
        roots = []
        for opening in openings:
            try:
                types_closets.apply_opening_data(opening,
                                                 _opening_clipboard)
            except ReferenceError:
                # An earlier paste re-segmented this cage away.
                continue
            applied += 1
            root = types_closets.find_starter_root(opening)
            if root is not None and root not in roots:
                roots.append(root)
        if not applied:
            return {'CANCELLED'}
        for root in roots:
            _apply_finish(root)
            _apply_selection_shading(context, root)
        _reselect_cages(context, openings)
        if applied > 1:
            self.report({'INFO'}, f"Pasted into {applied} openings")
        return {'FINISHED'}


class hb_closets_OT_change_opening(bpy.types.Operator):
    """Swap every selected opening to a standard configuration (clears
    their current contents first). Shift-select several openings to
    change them all at once."""
    bl_idname = "hb_closets.change_opening"
    bl_label = "Change Opening"
    bl_options = {'UNDO'}

    config: bpy.props.EnumProperty(
        name="Configuration",
        items=[(cid, label, "")
               for cid, label in types_closets.OPENING_CONFIGS],
        default='ADJ_SHELVES')  # type: ignore

    @classmethod
    def poll(cls, context):
        return (types_closets.find_opening_cage(context.active_object)
                is not None)

    def execute(self, context):
        openings = _selected_openings(context)
        if not openings:
            return {'CANCELLED'}
        applied = 0
        roots = []
        for opening in openings:
            try:
                if not types_closets.apply_opening_config(
                        opening, self.config):
                    continue
            except ReferenceError:
                # An earlier apply re-segmented this cage away.
                continue
            applied += 1
            root = types_closets.find_starter_root(opening)
            if root is not None and root not in roots:
                roots.append(root)
        if not applied:
            return {'CANCELLED'}
        for root in roots:
            _apply_finish(root)
            _apply_selection_shading(context, root)
        _reselect_cages(context, openings)
        if applied > 1:
            self.report({'INFO'}, f"Changed {applied} openings")
        return {'FINISHED'}


class hb_closets_OT_clear_opening(bpy.types.Operator):
    """Remove all contents of the active opening (shelves stay - they
    are bay structure; use Clear Bay to remove those too)."""
    bl_idname = "hb_closets.clear_opening"
    bl_label = "Clear Opening"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return types_closets.find_opening_cage(context.active_object) is not None

    def execute(self, context):
        opening = _active_opening_for_insert(context)
        if opening is None:
            return {'CANCELLED'}
        root = types_closets.find_starter_root(opening)
        types_closets.clear_opening_contents(opening)
        types_closets.recalculate_closet_starter(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_clear_bay(bpy.types.Operator):
    """Remove all contents of the active bay, including its splitting
    fixed shelves - the bay merges back to one open section."""
    bl_idname = "hb_closets.clear_bay"
    bl_label = "Clear Bay"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return types_closets.find_bay_cage(context.active_object) is not None

    def execute(self, context):
        bay = types_closets.find_bay_cage(context.active_object)
        if bay is None:
            return {'CANCELLED'}
        root = types_closets.find_starter_root(bay)
        types_closets.clear_bay_contents(bay)
        types_closets.recalculate_closet_starter(root)
        _apply_selection_shading(context, root)
        from .. import bay_card
        bay_card.forget_config(bay)
        return {'FINISHED'}


class hb_closets_OT_adj_shelf_step(bpy.types.Operator):
    """Add or remove one adjustable shelf from the opening of the active
    adjustable shelf (right-click on a shelf). Re-spaces the rest."""
    bl_idname = "hb_closets.adj_shelf_step"
    bl_label = "Adjustable Shelf"
    bl_options = {'UNDO'}

    delta: bpy.props.IntProperty(default=1)  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.get('hb_part_role')
                == types_closets.PART_ROLE_ADJ_SHELF
                and not obj.get(types_closets.PROP_SHELF_HELD))

    def execute(self, context):
        obj = context.active_object
        opening = types_closets.find_opening_cage(obj)
        root = types_closets.find_starter_root(obj)
        if opening is None or root is None:
            return {'CANCELLED'}
        qty = int(opening.hb_closet_opening.adj_shelf_qty)
        # Twelve is the most an opening is given (the reference's shelf slots);
        # adding past it does nothing rather than clamping a count an
        # older job saved higher.
        if self.delta > 0 and qty + self.delta > const.ADJ_SHELF_QTY_MAX:
            self.report({'WARNING'}, "An opening holds at most %d "
                        "adjustable shelves" % const.ADJ_SHELF_QTY_MAX)
            return {'CANCELLED'}
        types_closets.set_adj_shelf_qty(opening.hb_closet_opening,
                                        qty + self.delta)
        # Stepping the count by hand takes it over: the height rule
        # would deal the step right back out on the next solve.
        opening.hb_closet_opening.unlock_adj_qty = True
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_place_misc_part(bpy.types.Operator,
                                    hb_placement.PlacementMixin):
    """Place a loose part.

    Over an opening the part takes that opening rather than the size it
    was cut at, the way the prior library's did: a back fills the
    opening, a cleat spans it at the height it is dropped - taking the
    floor when it is dropped low and the top when it is dropped high -
    and a shelf lands on the nearest system hole. Put in that way it
    goes on taking the opening's size as the opening is resized.

    Away from an opening it follows the cursor and takes the wall it is
    over as its parent, otherwise it stands free on the floor grid. A
    misc part is never fitted to anything: drop it, then size it with
    Part Properties on its own right-click menu.

    A back, cleat or shelf goes on placing until Right-click or Esc,
    the same as Add Part; a misc part is placed once, to be sized.

    Click places, Right-click or Esc finishes."""
    bl_idname = "hb_closets.place_misc_part"
    bl_label = "Place Misc Part"
    bl_options = {'UNDO'}

    kind: bpy.props.EnumProperty(
        name="Part",
        items=[(k, v[0], v[0])
               for k, v in types_closets.LOOSE_PARTS.items()],
        default='MISC',
        description="Which loose part to place")  # type: ignore

    # The part carried on the cursor, for as long as the cursor is off
    # any opening.
    _part_obj = None
    # What is standing in the opening under the cursor instead, and
    # which opening that is. A back has no preview object of its own -
    # it is a setting on the opening, and _back_was remembers what that
    # setting said so moving off again puts it back.
    _preview = None
    _opening = None
    _back_was = None
    # The height the preview was last solved at, so the run is not
    # solved again for a cursor that has not moved the part.
    _fitted_at = None
    # Whether anything has been put down, so finishing a repeating
    # placement still records an undo step for what was placed.
    _placed_any = False
    # A cleat dropped low in a hanging bay supports the bay from below
    # instead, the prior library's bottom support: (root, bay) while
    # the cursor is there, and the highlight showing where it goes.
    _support = None
    _stack_quad_world = None
    _stack_handle = None

    def _new_part(self, location):
        obj = types_closets.add_misc_part(kind=self.kind)
        try:
            materials_closets.apply_to_part(obj)
        except Exception:
            pass
        obj.location = location
        return obj

    def invoke(self, context, event):
        cursor = context.scene.cursor.location
        self._part_obj = self._new_part((cursor.x, cursor.y, 0.0))
        self._placed_any = False
        self.init_placement(context)
        if self.region is None:
            self._delete_part()
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        self.register_placement_object(self._part_obj)
        if self._fits_openings:
            self.add_placement_dim_handler(context)
        self._support = None
        self._stack_quad_world = None
        self._stack_handle = None
        if self.kind == 'CLEAT':
            self._stack_handle = bpy.types.SpaceView3D.draw_handler_add(
                _draw_stack_highlight, (self,), 'WINDOW', 'POST_VIEW')
        label = types_closets.LOOSE_PARTS[self.kind][0].lower()
        hb_placement.draw_header_text(
            context,
            ("Place %s: move to position, click to place, "
             "Right-click/Esc to cancel" % label)
            if not self._fits_openings else
            ("Place %s: move over an opening to fit it to that "
             "opening, %sclick to place (keeps placing), "
             "Right-click/Esc to finish"
             % (label, "low in a hanging bay to support it from "
                       "below, " if self.kind == 'CLEAT' else "")))
        context.window.cursor_set('CROSSHAIR')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    @property
    def _fits_openings(self):
        """Whether this kind of part has anywhere to belong."""
        return self.kind in types_closets.FITTED_LOOSE_PARTS

    def _delete_part(self):
        if self._part_obj is not None:
            try:
                types_closets._remove_part_tree(self._part_obj)
            except ReferenceError:
                pass
        self._part_obj = None

    # -- Fitting an opening -------------------------------------------
    def _make_preview(self, opening):
        """What this kind of part looks like standing in an opening.
        A back has none: it is a setting the opening carries, so the
        setting is turned on and the opening builds it."""
        if self.kind == 'SHELF':
            # On clips at its own height, not a fixed shelf: a shelf
            # from the parts list should not divide the opening it
            # lands in. Add Fixed Shelf is where a splitter comes from.
            obj = types_closets.add_opening_shelf(opening, 0.0)
        elif self.kind == 'CLEAT':
            obj = types_closets.add_opening_cleat(opening, 0.0)
        else:
            return None
        # Invisible to the split reconciler until it is committed, the
        # same as the Add Part preview: a shelf only divides its
        # opening once it has actually been put down.
        obj['hb_preview'] = 1
        try:
            materials_closets.apply_to_part(obj)
        except Exception:
            pass
        return obj

    def _enter_opening(self, context, opening):
        """Hand the part over to an opening, taking it back off
        whichever opening had it before."""
        if opening is self._opening:
            return
        self._leave_opening(context)
        self._opening = opening
        self._fitted_at = None
        if self._part_obj is not None:
            self._part_obj.hide_set(True)
        if self.kind == 'BACK':
            op = opening.hb_closet_opening
            self._back_was = bool(op.add_back)
            op.add_back = True
            # A back is the whole of the opening, so there is nothing
            # left for the cursor height to say: it is solved here and
            # then left alone until the cursor moves off again.
            root = types_closets.find_starter_root(opening)
            if root is not None:
                types_closets.recalculate_closet_starter(root)
        else:
            self._preview = self._make_preview(opening)

    def _leave_opening(self, context):
        """Put the opening back the way it was found and give the part
        back to the cursor."""
        opening = self._opening
        self._opening = None
        self._fitted_at = None
        self._placement_dim_specs = []
        root = None
        if opening is not None:
            try:
                root = types_closets.find_starter_root(opening)
                if self.kind == 'BACK' and self._back_was is not None:
                    opening.hb_closet_opening.add_back = self._back_was
            except ReferenceError:
                root = None
        self._back_was = None
        if self._preview is not None:
            try:
                types_closets._remove_part_tree(self._preview)
            except ReferenceError:
                pass
            self._preview = None
        if root is not None:
            types_closets.recalculate_closet_starter(root)
        if self._part_obj is not None:
            self._part_obj.hide_set(False)

    def _height_for(self, local_z, interior_h):
        """Where this kind of part lands for a cursor at that height,
        as (height above the opening bottom, hung from the top). A back
        answers None: it is the whole opening and has no height of its
        own."""
        if self._preview is None:
            return None, False
        if self.kind == 'SHELF':
            # As the reference dropped one ('Part: Adj Shelf'):
            # the cursor rounded DOWN to a 32mm step, then up half a
            # thickness - the shelf rests on pins in the bore, its
            # underside on the bore line. The steps are the bay's
            # drilled holes (const.snap_system_hole's lattice, from the
            # bay interior bottom), so the segment offset goes on
            # before the snap and comes off after.
            seg_bottom = self._opening.get('hb_seg_bottom', 0.0)
            st = types_closets.run_sizes(self._opening).shelf_thickness
            pitch = const.SYSTEM_PITCH
            n = math.floor((seg_bottom + local_z - const.SYSTEM_HOLE_BASE)
                           / pitch + 1e-9)
            z = (const.SYSTEM_HOLE_BASE + max(0, n) * pitch
                 - seg_bottom + st / 2.0)
            return max(0.0, min(z, interior_h - st)), False
        # A cleat dropped near the floor takes the floor, and one
        # dropped near the top takes the top and hangs from it. Between
        # the two it stays where it is put. Both are read off where the
        # cursor actually is, and the top wins in an opening short
        # enough for the two bands to overlap.
        z = max(0.0, min(local_z, interior_h))
        top = z > interior_h - units.inch(5.0)
        if top or z < units.inch(10.0):
            z = 0.0
        else:
            # Between the two bands it stays at the cursor's height, as
            # the reference dropped it - read to the nearest 1/16" so the run is
            # not solved again for every pixel the mouse moves when the
            # part has not visibly moved.
            step = units.inch(0.0625)
            z = max(0.0, min(round(z / step) * step, interior_h))
        return z, top

    def _part_band(self, context, z, top, interior_h):
        """The band of the opening the part is standing in."""
        if self.kind == 'CLEAT':
            thick = const.CLEAT_WIDTH
        else:
            thick = context.scene.hb_closets.shelf_thickness
        if top:
            return max(0.0, interior_h - thick), interior_h
        return z, min(z + thick, interior_h)

    def _show_dims(self, context, opening, z, top, interior_h):
        """The figures the prior library drew while a part was being
        put in: how wide it is being cut, and how much of the opening
        is left below it and above it. Drawn in front of the opening
        so nothing standing in there hides them."""
        try:
            cage = hb_types.GeoNodeCage(opening)
            width = cage.get_input('Dim X')
            depth = cage.get_input('Dim Y')
        except Exception:
            return
        wm = opening.matrix_world
        y = -depth - units.inch(1.0)
        x = units.inch(2.0)
        unit_settings = context.scene.unit_settings

        def dim(a, b, value):
            return hb_placement.PlacementDimSpec(
                wm @ Vector(a), wm @ Vector(b),
                units.unit_to_string(unit_settings, value), None)

        specs = []
        if z is None:
            # A back is the whole of the opening, so the panel it is
            # being cut to is the whole of what there is to say.
            specs.append(dim((0.0, y, 0.0), (width, y, 0.0), width))
            specs.append(dim((x, y, 0.0), (x, y, interior_h), interior_h))
        else:
            low, high = self._part_band(context, z, top, interior_h)
            specs.append(dim((0.0, y, low), (width, y, low), width))
            if low > units.inch(0.5):
                specs.append(dim((x, y, 0.0), (x, y, low), low))
            if interior_h - high > units.inch(0.5):
                specs.append(dim((x, y, high), (x, y, interior_h),
                                 interior_h - high))
        self._placement_dim_specs = specs
        if context.area is not None:
            context.area.tag_redraw()

    def _fit_opening(self, context, opening, local_z, interior_h):
        """Put the part at the height the cursor is at, the way the
        prior library put this kind of part, and say what it has
        landed at. A run is only solved again when that height has
        actually moved - the cursor reports far more often than the
        part changes - but the figures are drawn either way."""
        z, top = self._height_for(local_z, interior_h)
        if z is not None and self._fitted_at != (z, top):
            self._fitted_at = (z, top)
            self._preview['hb_z_offset'] = float(z)
            self._preview['hb_anchor_top'] = 1 if top else 0
            root = types_closets.find_starter_root(opening)
            if root is not None:
                types_closets.recalculate_closet_starter(root)
        self._show_dims(context, opening, z, top, interior_h)

    def _place_in_opening(self, context):
        """Commit: the opening keeps what it has been shown, and the
        part that was on the cursor is let go of."""
        opening = self._opening
        placed = self._preview
        root = types_closets.find_starter_root(opening)
        if placed is not None and 'hb_preview' in placed:
            del placed['hb_preview']
        self._opening = None
        self._preview = None
        self._back_was = None
        cursor_part = self._part_obj
        self._part_obj = None
        if root is not None:
            _apply_finish(root)
            types_closets.recalculate_closet_starter(root)
        if placed is None:
            placed = next(
                (c for c in opening.children
                 if c.get('hb_part_role')
                 == types_closets.PART_ROLE_CAPTURED_BACK), None)
        # Shading first: it deselects everything, so the part is picked
        # out afterwards rather than before.
        _apply_selection_shading(context, root, keep_active=False)
        for other in context.selected_objects:
            other.select_set(False)
        if placed is not None:
            placed.select_set(True)
            context.view_layer.objects.active = placed
        self.report({'INFO'}, "Placed %s in the opening"
                    % types_closets.LOOSE_PARTS[self.kind][0].lower())
        return self._carry_on(context, cursor_part)

    # -- Support cleat under hanging bays ------------------------------
    SUPPORT_BAND = units.inch(5.0)

    def _support_target(self, opening, local_z):
        """(root, bay, span) when a cleat at this cursor height in this
        opening supports its bay from below: the cursor is within 5"
        of the bottom of the lowest opening of any bay, floor or
        hanging (reference apply_cleat_as_bottom_support), and that bay can
        take a support cleat."""
        if self.kind != 'CLEAT' or local_z > self.SUPPORT_BAND:
            return None
        if opening.get('hb_seg_bottom', 0.0) > 1e-4:
            return None
        bay = types_closets.find_bay_cage(opening)
        root = types_closets.find_starter_root(opening)
        found = types_closets.bay_cleat_target(root, bay)
        if found is None:
            return None
        first, last, layout = found
        span = types_closets.bottom_cleat_span(
            layout, first, last,
            types_closets.run_sizes(root).panel_thickness)
        return root, bay, span

    def _set_support(self, context, target):
        """Show (or stop showing) the support cleat the cursor would
        put in: the cleat's face washed in the snap colour, its length
        dimensioned, and the opening's own cleat preview hidden."""
        self._support = target[:2] if target is not None else None
        if self._preview is not None:
            try:
                self._preview.hide_set(target is not None)
            except ReferenceError:
                pass
        if target is None:
            self._stack_quad_world = None
            return
        root, _bay, (x0, length, z0) = target
        mw = root.matrix_world
        y = -context.scene.hb_closets.shelf_thickness
        z1 = z0 - const.CLEAT_WIDTH
        self._stack_quad_world = [
            mw @ Vector(c) for c in ((x0, y, z0), (x0 + length, y, z0),
                                     (x0 + length, y, z1), (x0, y, z1))]
        self._placement_dim_specs = [hb_placement.PlacementDimSpec(
            mw @ Vector((x0, y, z1)), mw @ Vector((x0 + length, y, z1)),
            "Support cleat " + units.unit_to_string(
                context.scene.unit_settings, length), STACK_COLOR)]
        if context.area is not None:
            context.area.tag_redraw()

    def _place_support(self, context):
        """Commit a support cleat: the opening's cleat preview goes, and
        the run takes a support cleat under the bays."""
        root, bay = self._support
        self._set_support(context, None)
        self._leave_opening(context)
        entry = types_closets.add_bay_cleat(root, bay)
        if entry is None:
            return {'RUNNING_MODAL'}
        _apply_finish(root)
        _apply_selection_shading(context, root, keep_active=False)
        for other in context.selected_objects:
            other.select_set(False)
        for c in root.children:
            if c.get(types_closets.PROP_BAY_CLEAT) == entry.uid:
                c.select_set(True)
                context.view_layer.objects.active = c
        self.report({'INFO'}, "Placed a support cleat under the bays")
        cursor_part = self._part_obj
        self._part_obj = None
        return self._carry_on(context, cursor_part)

    def _carry_on(self, context, cursor_part):
        """After a drop, a fitted part goes on placing with a fresh
        part on the cursor; a misc part ends here. The part the cursor
        was carrying is reused when it was not the one put down."""
        self._placed_any = True
        if not self._fits_openings:
            if cursor_part is not None:
                self._part_obj = cursor_part
                self._delete_part()
            self._end(context)
            return {'FINISHED'}
        if cursor_part is not None:
            self._part_obj = cursor_part
        else:
            cursor = context.scene.cursor.location
            self._part_obj = self._new_part((cursor.x, cursor.y, 0.0))
        # The next mouse move finds the opening again and stands a
        # fresh preview in it (or shows the part on the cursor).
        self._part_obj.hide_set(True)
        return {'RUNNING_MODAL'}

    def _position_from_hit(self, context):
        """A wall under the cursor takes the part as a child, squared
        up to that wall; off a wall the part stands free on the grid."""
        obj = self._part_obj
        if self.hit_location is None:
            return
        wall = _detect_wall(self, context)
        if wall is not None:
            if obj.parent is not wall:
                obj.parent = wall
                obj.matrix_parent_inverse.identity()
            # Square up to the wall, keeping the stance the part was
            # cut with (an upright back or cleat stays stood up).
            obj.rotation_euler = (obj.rotation_euler.x, 0.0, 0.0)
            obj.location = (wall.matrix_world.inverted()
                            @ Vector(self.hit_location))
            return
        if obj.parent is not None:
            obj.parent = None
            obj.matrix_parent_inverse.identity()
        obj.rotation_euler = (obj.rotation_euler.x, 0.0, 0.0)
        obj.location = hb_snap.snap_vector_to_grid(
            Vector(self.hit_location))

    def _end(self, context):
        self.remove_placement_dim_handler()
        handle = self._stack_handle
        if handle is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
            except Exception:
                pass
        self._stack_handle = None
        self._stack_quad_world = None
        self._support = None
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')

    def cancel(self, context):
        # The window manager can end a modal without an event (file
        # load, window closed); clean up the same as Esc.
        self._leave_opening(context)
        self._delete_part()
        self._end(context)

    def modal(self, context, event):
        if self._part_obj is None:
            return {'CANCELLED'}
        if context.area is not None:
            context.area.tag_redraw()

        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        if event.type == 'MOUSEMOVE':
            # An opening is found by intersecting the mouse ray with
            # the opening planes rather than by raycast - a closet
            # interior is open-backed, so a ray sails through it - so
            # the mouse position is all that is needed to ask.
            self.mouse_pos = Vector((event.mouse_region_x,
                                     event.mouse_region_y))
            resolved = (_opening_under_cursor(context, self.region,
                                              self.mouse_pos)
                        if self._fits_openings else None)
            if resolved is not None:
                self._enter_opening(context, resolved[0])
                support = self._support_target(resolved[0], resolved[1])
                if support is None:
                    self._fit_opening(context, resolved[0], resolved[1],
                                      resolved[2])
                self._set_support(context, support)
                return {'RUNNING_MODAL'}
            self._set_support(context, None)
            self._leave_opening(context)
            obj = self._part_obj
            obj.hide_set(True)
            try:
                self.update_snap(context, event)
            finally:
                obj.hide_set(False)
            self._position_from_hit(context)
            return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._leave_opening(context)
            self._delete_part()
            self._end(context)
            return {'FINISHED'} if self._placed_any else {'CANCELLED'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if self._support is not None:
                return self._place_support(context)
            if self._opening is not None:
                return self._place_in_opening(context)
            obj = self._part_obj
            self._part_obj = None
            for other in context.selected_objects:
                other.select_set(False)
            obj.select_set(True)
            context.view_layer.objects.active = obj
            self.report({'INFO'}, "Placed %s"
                        % types_closets.LOOSE_PARTS[self.kind][0].lower())
            # A misc part ends with the one, unless Shift is held to
            # drop another (the reference's drop_part re-ran itself on Shift).
            if not self._fits_openings and not event.shift:
                self._end(context)
                return {'FINISHED'}
            self._placed_any = True
            self._part_obj = self._new_part(obj.location.copy())
            self._part_obj.parent = obj.parent
            self._part_obj.matrix_parent_inverse =                 obj.matrix_parent_inverse.copy()
            self._part_obj.rotation_euler = obj.rotation_euler.copy()
            return {'RUNNING_MODAL'}

        return {'RUNNING_MODAL'}


class hb_closets_OT_rod_prompts(bpy.types.Operator):
    """Move the active closet rod: its height is its own, how far it
    stands off the back is the opening's (every rod in that opening
    moves with it)."""
    bl_idname = "hb_closets.rod_prompts"
    bl_label = "Rod Properties"
    bl_options = {'UNDO'}

    from_top: bpy.props.FloatProperty(
        name="Distance From Top",
        description="How far down from the shelf or top above the rod's "
                    "centerline sits (the opening's Rod Top Offset "
                    "allows 0 too, as the reference version did)",
        min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    set_from_front: bpy.props.BoolProperty(
        name="Set Distance From Front",
        description="Measure the rod front to back from the front edge of "
                    "the opening instead of from the back")  # type: ignore
    from_front: bpy.props.FloatProperty(
        name="Dim From Front", min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    from_rear: bpy.props.FloatProperty(
        name="Dim From Rear", min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    # The opening's own Remove Hangers (Opening Properties > Interior),
    # offered here too as the reference's rod dialog did.
    remove_hangers: bpy.props.BoolProperty(
        name="Remove Hangers",
        description="Leave the display hangers off the rods in this "
                    "opening")  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None
                and obj.get('hb_part_role') == types_closets.PART_ROLE_ROD
                and not obj.get(types_closets.PROP_WALL_ROD)
                # A corner unit's rods are set from its Corner Opening
                # Properties (hb_closets.corner_opening_prompts).
                and obj.get('hb_l_index') is None
                and obj.parent is not None
                and hasattr(obj.parent, 'hb_closet_opening'))

    def invoke(self, context, event):
        obj = context.active_object
        op = obj.parent.hb_closet_opening
        self.from_top = float(obj.get('hb_z_offset', 0.0))
        if not obj.get('hb_anchor_top'):
            # A rod held off the bottom reads as a drop from the top.
            try:
                interior_h = hb_types.GeoNodeCage(obj.parent).get_input(
                    'Dim Z')
            except Exception:
                interior_h = 0.0
            self.from_top = max(0.0, interior_h - self.from_top)
        self.set_from_front = bool(op.rod_set_from_front)
        self.from_front = float(op.rod_from_front)
        self.from_rear = float(op.rod_from_rear)
        self.remove_hangers = bool(op.remove_hangers)
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Height", icon='SORT_DESC')
        box.prop(self, 'from_top')
        box = layout.box()
        box.label(text="Front to Back (whole opening)",
                  icon='ORIENTATION_LOCAL')
        col = box.column(align=True)
        col.prop(self, 'set_from_front')
        if self.set_from_front:
            col.prop(self, 'from_front')
        else:
            col.prop(self, 'from_rear')
        box = layout.box()
        box.prop(self, 'remove_hangers')

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.parent is None:
            return {'CANCELLED'}
        obj['hb_z_offset'] = float(self.from_top)
        obj['hb_anchor_top'] = 1
        op = obj.parent.hb_closet_opening
        op.rod_set_from_front = self.set_from_front
        op.rod_from_front = self.from_front
        op.rod_from_rear = self.from_rear
        op.remove_hangers = self.remove_hangers
        root = types_closets.find_starter_root(obj)
        if root is not None:
            types_closets.recalculate_closet_starter(root)
        return {'FINISHED'}


class hb_closets_OT_wall_rod_prompts(bpy.types.Operator):
    """Size and place a rod dropped on a bare wall (reference Closet_Rod_Part
    out of an opening: Width, Vertical Location, Set Distance From
    Front / Dim From Rear, Remove Hangers)"""
    bl_idname = "hb_closets.wall_rod_prompts"
    bl_label = "Rod Properties"
    bl_options = {'UNDO'}

    width: bpy.props.FloatProperty(
        name="Width", min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    height: bpy.props.FloatProperty(
        name="Vertical Location",
        description="How far off the floor the rod hangs",
        unit='LENGTH', precision=4)  # type: ignore
    set_from_front: bpy.props.BoolProperty(
        name="Set Distance From Front")  # type: ignore
    from_front: bpy.props.FloatProperty(
        name="Dim From Front", min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    from_rear: bpy.props.FloatProperty(
        name="Dim From Rear", min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    remove_hangers: bpy.props.BoolProperty(
        name="Remove Hangers",
        description="Leave the display hangers off this rod")  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None
                and obj.get('hb_part_role') == types_closets.PART_ROLE_ROD
                and bool(obj.get(types_closets.PROP_WALL_ROD)))

    def invoke(self, context, event):
        obj = context.active_object
        try:
            self.width = float(
                hb_types.GeoNodeObject(obj).get_input('Dim X') or 0.0)
        except Exception:
            self.width = float(types_closets.WALL_ROD_LENGTH)
        self.height = float(obj.location.z)
        self.set_from_front = bool(
            obj.get(types_closets.PROP_WALL_ROD_SET_FROM_FRONT))
        # A rod saved before it carried its own figures reads its
        # distance off the wall from where it stands.
        off_wall = max(0.0, -float(obj.location.y))
        self.from_rear = float(obj.get(
            types_closets.PROP_WALL_ROD_FROM_REAR, off_wall))
        self.from_front = float(obj.get(
            types_closets.PROP_WALL_ROD_FROM_FRONT, off_wall))
        self.remove_hangers = bool(
            obj.get(types_closets.PROP_WALL_ROD_REMOVE_HANGERS))
        return context.window_manager.invoke_props_dialog(self, width=250)

    def draw(self, context):
        box = self.layout.box()
        col = box.column(align=True)
        col.prop(self, 'width')
        col.prop(self, 'height')
        col = box.column(align=True)
        col.prop(self, 'set_from_front')
        if self.set_from_front:
            col.prop(self, 'from_front')
        else:
            col.prop(self, 'from_rear')
        box = self.layout.box()
        box.prop(self, 'remove_hangers')

    def execute(self, context):
        obj = context.active_object
        if obj is None or not obj.get(types_closets.PROP_WALL_ROD):
            return {'CANCELLED'}
        hb_types.GeoNodeObject(obj).set_input(
            'Dim X', max(float(self.width), units.inch(1.0)))
        obj.location.z = float(self.height)
        obj[types_closets.PROP_WALL_ROD_SET_FROM_FRONT] = (
            1 if self.set_from_front else 0)
        obj[types_closets.PROP_WALL_ROD_FROM_FRONT] = float(self.from_front)
        obj[types_closets.PROP_WALL_ROD_FROM_REAR] = float(self.from_rear)
        obj[types_closets.PROP_WALL_ROD_REMOVE_HANGERS] = (
            1 if self.remove_hangers else 0)
        types_closets.layout_wall_rod(obj)
        return {'FINISHED'}


MISC_BAND_EDGES = materials_closets.MISC_BAND_EDGES


class hb_closets_OT_misc_part_prompts(bpy.types.Operator):
    """Size and place the active misc part. Nothing about a misc part
    is worked out for the person: the numbers here are the part."""
    bl_idname = "hb_closets.misc_part_prompts"
    bl_label = "Misc Part Properties"
    bl_options = {'UNDO'}

    part_name: bpy.props.StringProperty(
        name="Part Name",
        description="What this part is called")  # type: ignore
    length: bpy.props.FloatProperty(
        name="Part Length", min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    width: bpy.props.FloatProperty(
        name="Part Width", min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    thickness: bpy.props.FloatProperty(
        name="Part Thickness", min=0.0,
        unit='LENGTH', precision=4,
        options={'SKIP_SAVE'})  # type: ignore
    l_left_depth: bpy.props.FloatProperty(
        name="Side Wall Wing Depth",
        description="How deep the wing along the side wall is",
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    l_right_depth: bpy.props.FloatProperty(
        name="Back Wall Wing Depth",
        description="How deep the wing along the back wall is",
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    l_use_radius: bpy.props.BoolProperty(
        name="Radius Front Corner",
        description="Round the inside front corner instead of cutting "
                    "it square")  # type: ignore
    l_corner_radius: bpy.props.FloatProperty(
        name="Corner Radius",
        description="Radius of the rounded inside front corner",
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    band_w1: bpy.props.BoolProperty(
        name="W1", description="Edgeband the first width edge")  # type: ignore
    band_w2: bpy.props.BoolProperty(
        name="W2", description="Edgeband the second width edge")  # type: ignore
    band_l1: bpy.props.BoolProperty(
        name="L1", description="Edgeband the first length edge")  # type: ignore
    band_l2: bpy.props.BoolProperty(
        name="L2", description="Edgeband the second length edge")  # type: ignore
    loc_x: bpy.props.FloatProperty(
        name="Horizontal",
        description="How far along the wall the part stands, or east "
                    "of the origin when it stands off a wall",
        unit='LENGTH', precision=4)  # type: ignore
    loc_y: bpy.props.FloatProperty(
        name="Off Wall",
        description="How far out from the wall the part stands",
        unit='LENGTH', precision=4)  # type: ignore
    loc_z: bpy.props.FloatProperty(
        name="Vertical",
        description="How far off the floor the part stands",
        unit='LENGTH', precision=4)  # type: ignore
    rot_x: bpy.props.FloatProperty(
        name="X", unit='ROTATION', precision=4)  # type: ignore
    rot_y: bpy.props.FloatProperty(
        name="Y", unit='ROTATION', precision=4)  # type: ignore
    rot_z: bpy.props.FloatProperty(
        name="Z", unit='ROTATION', precision=4)  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.get('hb_part_role')
                == types_closets.PART_ROLE_MISC)

    def invoke(self, context, event):
        obj = context.active_object
        self.part_name = obj.name
        try:
            part = hb_types.GeoNodeCutpart(obj)
            self.length = float(part.get_input('Length'))
            self.width = float(part.get_input('Width'))
            self.thickness = float(part.get_input('Thickness'))
        except Exception:
            self.length = 0.0
            self.width = 0.0
            self.thickness = 0.0
        self.loc_x = float(obj.location.x)
        self.loc_y = float(obj.location.y)
        self.loc_z = float(obj.location.z)
        self.rot_x = float(obj.rotation_euler.x)
        self.rot_y = float(obj.rotation_euler.y)
        self.rot_z = float(obj.rotation_euler.z)
        if types_closets.is_loose_l_shelf(obj):
            self.l_left_depth = float(
                obj.get(types_closets.PROP_LOOSE_L_LEFT, 0.0))
            self.l_right_depth = float(
                obj.get(types_closets.PROP_LOOSE_L_RIGHT, 0.0))
            self.l_use_radius = bool(
                obj.get(types_closets.PROP_LOOSE_L_ROUND, True))
            self.l_corner_radius = float(
                obj.get(types_closets.PROP_LOOSE_L_RADIUS, 0.0))
        # Banded edges are the part's own choice, unbanded until told.
        for key in MISC_BAND_EDGES:
            setattr(self, 'band_' + key.lower(), bool(obj.get('hb_band_' + key)))
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=300)

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Part", icon='MESH_PLANE')
        col = box.column(align=True)
        col.prop(self, 'part_name')
        col.prop(self, 'length')
        col.prop(self, 'width')
        # Thickness comes from the board the part is cut from.
        row = col.row()
        row.enabled = False
        row.prop(self, 'thickness')
        if types_closets.is_loose_l_shelf(context.active_object):
            box = layout.box()
            box.label(text="Corner", icon='MOD_BEVEL')
            col = box.column(align=True)
            col.prop(self, 'l_left_depth')
            col.prop(self, 'l_right_depth')
            col = box.column(align=True)
            col.prop(self, 'l_use_radius')
            sub = col.column(align=True)
            sub.enabled = self.l_use_radius
            sub.prop(self, 'l_corner_radius')
        from ...common import misc_part
        misc_part.draw_place(layout, self)
        # Only a true misc part picks its banding; a loose back, cleat
        # or shelf bands the way that part always does.
        obj = context.active_object
        if obj is not None and materials_closets.is_bandable_misc_part(obj):
            misc_part.draw_banding(layout, self)

    def execute(self, context):
        obj = context.active_object
        if obj is None:
            return {'CANCELLED'}
        if self.part_name:
            obj.name = self.part_name
        try:
            part = hb_types.GeoNodeCutpart(obj)
            part.set_input('Length', float(self.length))
            part.set_input('Width', float(self.width))
        except Exception:
            pass
        if types_closets.is_loose_l_shelf(obj):
            obj[types_closets.PROP_LOOSE_L_LEFT] = float(self.l_left_depth)
            obj[types_closets.PROP_LOOSE_L_RIGHT] = float(self.l_right_depth)
            obj[types_closets.PROP_LOOSE_L_ROUND] = bool(self.l_use_radius)
            obj[types_closets.PROP_LOOSE_L_RADIUS] = float(
                self.l_corner_radius)
            types_closets.layout_loose_l_shelf(obj)
        if materials_closets.is_bandable_misc_part(obj):
            for key in MISC_BAND_EDGES:
                obj['hb_band_' + key] = bool(
                    getattr(self, 'band_' + key.lower()))
            # Show the banded edges in the band, the rest as bare core.
            materials_closets.apply_to_part(obj)
        obj.location = (float(self.loc_x), float(self.loc_y),
                        float(self.loc_z))
        obj.rotation_euler = (float(self.rot_x), float(self.rot_y),
                              float(self.rot_z))
        return {'FINISHED'}


def _panel_end_side(obj):
    """Which end of its unit a partition stands at: 'LEFT', 'RIGHT', or
    None for one standing between openings. A corner unit's wing panels
    are its ends - the wing along the side wall is the left one - and
    its back partition is interior, the way a double partition is."""
    if obj.get('hb_double_partition') or obj.get('hb_l_partition'):
        return None
    root = types_closets.find_starter_root(obj)
    if root is None:
        return None
    cls_name = str(root.get('CLASS_NAME', ''))
    cls = types_closets.WRAP_CLASS_REGISTRY.get(
        cls_name, types_closets.ClosetStarter)
    if getattr(cls, 'is_corner', False) or 'LShelf' in cls_name:
        return {0: 'RIGHT', 1: 'LEFT'}.get(obj.get('hb_panel_index'))
    panels = sorted(
        [c for c in root.children
         if c.get('hb_part_role') == types_closets.PART_ROLE_PANEL
         and not c.get('hb_double_partition')],
        key=lambda o: o.get('hb_panel_index', 0))
    if not panels:
        return None
    if obj == panels[0]:
        return 'LEFT'
    if obj == panels[-1]:
        return 'RIGHT'
    return None


def _panel_junction_bay(obj):
    """The bay whose Double Panel flag owns the junction an interior
    partition stands at, or None. Partition i is the left panel of bay
    i, so it stands at the junction bay i-1 doubles; a double partition
    carries its junction index outright."""
    if obj.get('hb_l_partition'):
        return None
    root = types_closets.find_starter_root(obj)
    if root is None:
        return None
    # Junction i is the junction to the LEFT of bay i - the one
    # partition i stands at - and the solver flags it from bay i-1's
    # double_panel_right. A double carries the junction index outright.
    if obj.get('hb_double_partition'):
        j = int(obj.get('hb_double_index', 0)) - 1
    else:
        j = int(obj.get('hb_panel_index', 0)) - 1
    bays = _starter_bays(root)
    if 0 <= j < len(bays) - 1:
        return bays[j]
    return None


class hb_closets_OT_panel_prompts(bpy.types.Operator):
    """Options for the active partition. An end panel reads and writes
    the run's end options - the same ones the starter's Panels section
    offers - so the two surfaces never disagree. A partition standing
    between bays offers its junction's Double Panel flag instead: what
    a middle panel can be is doubled, not finished."""
    bl_idname = "hb_closets.panel_prompts"
    bl_label = "Partition Properties"
    bl_options = {'UNDO'}

    finished_end: bpy.props.BoolProperty(
        name="Finished End",
        description="This partition is exposed, so it gets an edge "
                    "treatment and a blind hang-rail notch instead of "
                    "one routed through")  # type: ignore
    drill_through: bpy.props.BoolProperty(
        name="Drill Through",
        description="Carry the system holes all the way through this "
                    "end partition instead of stopping partway")  # type: ignore
    double_panel: bpy.props.BoolProperty(
        name="Double Partition",
        description="Stand two partitions back to back at this "
                    "junction, one serving each bay")  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.get('hb_part_role')
                == types_closets.PART_ROLE_PANEL)

    def invoke(self, context, event):
        obj = context.active_object
        self._side = _panel_end_side(obj)
        self._junction_bay = None
        root = types_closets.find_starter_root(obj)
        sp = root.hb_closet_starter if root is not None else None
        if self._side == 'LEFT' and sp is not None:
            self.finished_end = sp.left_finished_end
            self.drill_through = sp.drill_through_left
        elif self._side == 'RIGHT' and sp is not None:
            self.finished_end = sp.right_finished_end
            self.drill_through = sp.drill_through_right
        else:
            bay = _panel_junction_bay(obj)
            if bay is not None:
                # Held by name: a recalc can rebuild parts mid-dialog,
                # but the bay cages survive it.
                self._junction_bay = bay.name
                self.double_panel = bay.hb_closet_bay.double_panel_right
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        obj = context.active_object
        layout = self.layout
        side = getattr(self, '_side', None)
        box = layout.box()
        box.label(text=obj.name if obj is not None else "Partition",
                  icon='MOD_SOLIDIFY')
        # Say which panel this is before offering what it can be: an
        # end panel offers the run's end options, a middle one its
        # junction's doubling.
        if side == 'LEFT':
            box.label(text="Left end of the unit")
        elif side == 'RIGHT':
            box.label(text="Right end of the unit")
        else:
            box.label(text="Stands between bays")
        col = box.column(align=True)
        if side is not None:
            col.prop(self, 'finished_end')
            col.prop(self, 'drill_through')
            box.label(text="Also in the starter's Partitions section",
                      icon='INFO')
        elif getattr(self, '_junction_bay', None):
            col.prop(self, 'double_panel')
            box.label(text="Also in the starter's Per Bay section",
                      icon='INFO')
        else:
            # The corner's back partition: construction, with nothing
            # to choose about it here.
            box.label(text="No options for this partition", icon='INFO')

    def execute(self, context):
        obj = context.active_object
        if obj is None:
            return {'CANCELLED'}
        root = types_closets.find_starter_root(obj)
        side = getattr(self, '_side', None)
        if side in ('LEFT', 'RIGHT') and root is not None:
            sp = root.hb_closet_starter
            fin = ('left_finished_end' if side == 'LEFT'
                   else 'right_finished_end')
            drill = ('drill_through_left' if side == 'LEFT'
                     else 'drill_through_right')
            # Each starter write solves the run through its update
            # callback; batch the two so it solves once.
            with types_closets.suspend_recalc():
                if getattr(sp, fin) != self.finished_end:
                    setattr(sp, fin, self.finished_end)
                if getattr(sp, drill) != self.drill_through:
                    setattr(sp, drill, self.drill_through)
        elif getattr(self, '_junction_bay', None):
            bay = bpy.data.objects.get(self._junction_bay)
            if bay is not None and (bay.hb_closet_bay.double_panel_right
                                    != self.double_panel):
                # The bay prop's update solves the run; unchecking on a
                # double partition removes the very panel that was
                # clicked, which is the point.
                bay.hb_closet_bay.double_panel_right = self.double_panel
        return {'FINISHED'}


# Blender keeps pointers to the strings a dynamic enum hands back
# but does not take ownership of them, so something on this side has
# to hold them. A callback that builds its list fresh and returns it
# leaves Blender pointing at freed memory - the dropdown fills with
# rubbish, or Blender goes down. Everything below answers through here.
_enum_hold = {}


def _held(key, items):
    """Hand back enum items, keeping a reference to them alive."""
    _enum_hold[key] = items
    return items


def _accessory_of(obj):
    """The catalog line for whatever accessory an object is part of,
    or None. Reads from the model or the block as readily as from the
    cage, because those are what get clicked on."""
    from .. import accessories_closets as acc
    cage = types_closets.find_accessory_cage(obj)
    if cage is None:
        return None
    return acc.get(cage.get(types_closets.PROP_ACCESSORY_KEY, ''))


# The catalog's tilt-out hamper is a front, not something that hangs
# in the opening: picked from the accessory list it builds the same
# bottom-hinged hamper front the Add Doors menu does, so there is one
# hamper however it was asked for.
TILT_OUT_HAMPER_KEY = 'TILT_OUT_HAMPER'


def _hamper_front_into(op, context, opening):
    """Make an opening's front a tilt-out hamper and say so when the
    opening is too narrow for one."""
    root = types_closets.find_starter_root(opening)
    if root is None:
        return {'CANCELLED'}
    opening.hb_closet_opening.door_swing = 'TILT_OUT'
    types_closets.recalculate_closet_starter(root)
    _apply_finish(root)
    for other in context.selected_objects:
        other.select_set(False)
    opening.select_set(True)
    context.view_layer.objects.active = opening
    _apply_selection_shading(context, root)
    width = types_closets._cage_dim_x(opening)
    if width < const.HAMPER_MIN_WIDTH - 0.0005:
        op.report({'WARNING'},
                  "Tilt Out Hamper needs an opening at least 18 Inches "
                  "wide; this one is %s" % types_closets._in_str(width))
    return {'FINISHED'}


def _accessory_target_opening(obj):
    """The opening an accessory added from obj goes into: its own
    opening, or a corner unit's opening (which takes panel accessories
    only)."""
    opening = types_closets.find_opening_cage(obj)
    if opening is not None:
        return opening
    root = types_closets.find_starter_root(obj)
    if root is None:
        return None
    current = obj
    while current is not None and current is not root:
        if current.get(types_closets.TAG_CORNER_OPENING_CAGE):
            return current
        current = current.parent
    return next(iter(types_closets.corner_openings(root)), None)


class hb_closets_OT_add_accessory(bpy.types.Operator):
    """Hang an accessory in the active opening.

    The library places what it can and holds the space either way: the
    3D models, the finishes and the part numbers come from a companion
    add-on, so an accessory dropped without that add-on installed
    still takes up its room, still carries its prompts and still
    measures - it just does not draw."""
    bl_idname = "hb_closets.add_accessory"
    bl_label = "Add Accessory"
    bl_options = {'UNDO'}

    def _items(self, context):
        from ..accessories_closets import enum_items
        return _held('add', enum_items() or [('NONE', "None", "")])

    def _width_items(self, context):
        from .. import accessories_closets as acc
        acc_def = acc.get(self.accessory)
        items = acc_def.band_items() if acc_def is not None else []
        return _held('add_width',
                     items or [('NONE', "As It Comes", "")])

    def _panel_items(self, context):
        from .. import accessories_closets as acc
        return _held('add_panel', list(acc.PANEL_LOCATIONS))

    accessory: bpy.props.EnumProperty(
        name="Accessory", items=_items,
        description="What to hang in this opening")  # type: ignore
    model: bpy.props.EnumProperty(
        name="Width", items=_width_items,
        description="Which one to buy. These are not cut to fit, so "
                    "one bigger than the opening is a warning")
    panel_location: bpy.props.EnumProperty(
        name="Mounts On", items=_panel_items,
        description="Which partition face it screws to")
    location: bpy.props.FloatProperty(
        name="Height Off Opening Floor", min=0.0,
        description="How far up the opening the accessory sits. Zero "
                    "stands it on the floor of the opening",
        unit='LENGTH', precision=4)  # type: ignore

    @classmethod
    def poll(cls, context):
        from .. import accessories_closets as acc
        if _accessory_target_opening(context.active_object) is None:
            cls.poll_message_set("Select an opening first")
            return False
        if not acc.catalog():
            # Nothing is offering accessories, so there is nothing to
            # offer the person. Saying so on the greyed-out entry beats
            # a dialog with an empty list in it.
            cls.poll_message_set(
                "No accessories are available. They are installed "
                "with the product catalog.")
            return False
        return True

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self,
                                                          width=320)

    def draw(self, context):
        from .. import accessories_closets as acc
        layout = self.layout
        acc_def = acc.get(self.accessory)
        col = layout.column(align=True)
        col.prop(self, 'accessory')
        if acc_def is not None and acc_def.bands:
            col.prop(self, 'model')
        if acc_def is not None and acc_def.family == acc.FAMILY_PANEL:
            col.prop(self, 'panel_location')
        if acc_def is None or acc_def.family != acc.FAMILY_INSERT:
            col.prop(self, 'location')
        if acc_def is not None and acc_def.description:
            box = layout.box()
            box.label(text=acc_def.description, icon='INFO')
        if acc_def is not None and not acc.model_is_installed(
                acc.accessory_model_path(
                    self.model if self.model != 'NONE'
                    else acc_def.model)):
            box = layout.box()
            box.label(text="This one has no model installed.",
                      icon='ERROR')
            box.label(text="It will hold its space and measure, "
                           "and draw as a red block.")

    def execute(self, context):
        from .. import accessories_closets as acc
        opening = _accessory_target_opening(context.active_object)
        if opening is None:
            return {'CANCELLED'}
        acc_def = acc.get(self.accessory)
        if self.accessory == 'NONE' or acc_def is None:
            self.report({'WARNING'},
                        "That accessory is no longer offered")
            return {'CANCELLED'}
        if (opening.get(types_closets.TAG_CORNER_OPENING_CAGE)
                and acc_def.family != acc.FAMILY_PANEL):
            self.report({'WARNING'},
                        "A corner takes partition accessories only")
            return {'CANCELLED'}
        if self.accessory == TILT_OUT_HAMPER_KEY:
            return _hamper_front_into(self, context, opening)
        root = types_closets.find_starter_root(opening)
        with types_closets.suspend_recalc():
            cage = types_closets.add_accessory(opening, self.accessory)
            if cage is None:
                return {'CANCELLED'}
            # Put where asked if it will go there, and clear of what
            # is already in the opening if it will not. Being moved
            # when a height has not really been chosen yet is helpful;
            # being moved after typing one is not, so a height edited
            # later is warned about instead of shifted.
            wanted = (0.0 if acc_def.family == acc.FAMILY_INSERT
                      else float(self.location))
            clear = types_closets.clear_height_for(
                opening, acc_def, wanted, skip=cage)
            cage[types_closets.PROP_ACCESSORY_Z] = clear
            if abs(clear - wanted) > 1e-6:
                self.report(
                    {'INFO'},
                    "Moved up to %s to keep it clear"
                    % types_closets._in_str(clear))
            if self.model != 'NONE':
                cage[types_closets.PROP_ACCESSORY_MODEL] = self.model
                # The model chosen can be sold in less than the line.
                types_closets.seat_default_finish(cage, acc_def)
            if acc_def is not None and acc_def.family == acc.FAMILY_PANEL:
                cage[types_closets.PROP_ACCESSORY_PANEL_LOC] = (
                    self.panel_location)
        if root is not None:
            types_closets.recalculate_closet_starter(root)
        if acc_def.family == acc.FAMILY_INSERT:
            # After the batch rather than inside it: the shelf this
            # puts in divides the opening, and the segment above it
            # only exists once the run has been solved.
            types_closets.seat_insert_on_shelf(cage, clear)
            _settle_new_opening(context, root)
        _report_finish_fallback(self, acc_def, cage)
        return {'FINISHED'}


def _report_finish_fallback(op, acc_def, cage=None):
    """Say so when an accessory just placed is not made in the room's
    default finish or fabric and was made in black instead. Given the
    accessory, it is judged by what its model or size is sold in."""
    from .. import accessories_closets as acc
    if acc_def is None:
        return
    model, size, label = '', None, acc_def.label
    if cage is not None:
        try:
            model, size, label = acc.finish_variant(cage, acc_def)
        except Exception:
            model, size, label = '', None, acc_def.label
    color, fabric, missing = acc.default_finish(acc_def, None, model,
                                                size)
    if not missing:
        return
    used = tuple(v for v in (color, fabric)
                 if v and v not in acc._room_defaults())
    op.report({'WARNING'},
              acc.notice_lines([(label, missing, used)])[0])


def _corner_wing_hit(obj, o_l, d_l, x_margin):
    """Where a mouse ray (in a corner opening's frame) meets the front
    of one of the corner's two wings, as (t, z, local_x, in_rect), or
    None. A corner takes panel accessories only, and each wing ends at
    the one panel they hang on - so the hit is handed back in the
    terms the face picker reads: a back wall wing hit as the right
    half of an opening (its end panel's faces), a side wall wing hit
    as the left half, and one just past either end as that panel's
    outside face."""
    root = types_closets.find_starter_root(obj)
    if root is None:
        return None
    try:
        cage = hb_types.GeoNodeCage(obj)
        o_w = float(cage.get_input('Dim X'))
        o_d = float(cage.get_input('Dim Y'))
        o_h = float(cage.get_input('Dim Z'))
    except Exception:
        return None
    sp = root.hb_closet_starter
    ld = min(float(sp.l_left_depth), o_w)
    rd = min(float(sp.l_right_depth), o_d)
    best = None
    # Back wall wing: its front is the plane y = -rd, from the side
    # wall wing's front (x = ld) out to the end of the unit.
    if abs(d_l.y) > 1e-8:
        t = (-rd - o_l.y) / d_l.y
        p = o_l + d_l * t
        if t > 0.0 and -0.001 <= p.z <= o_h + 0.001:
            if ld - 0.001 <= p.x <= o_w + 0.001:
                best = (t, p.z, o_w, True)
            elif o_w < p.x <= o_w + x_margin + 0.001:
                best = (t, p.z, o_w + 1.0, False)
    # Side wall wing: its front is the plane x = ld, from the back
    # wall wing's front (y = -rd) out to the end of the unit.
    if abs(d_l.x) > 1e-8:
        t = (ld - o_l.x) / d_l.x
        p = o_l + d_l * t
        if t > 0.0 and -0.001 <= p.z <= o_h + 0.001:
            hit = None
            if -o_d - 0.001 <= p.y <= -rd + 0.001:
                hit = (t, p.z, 0.0, True)
            elif -o_d - x_margin - 0.001 <= p.y < -o_d:
                hit = (t, p.z, -1.0, False)
            if hit is not None and (
                    best is None or (not hit[3], hit[0])
                    < (not best[3], best[0])):
                best = hit
    return best


def _opening_under_cursor(context, region, mouse_pos, x_margin=0.0,
                          corners=False):
    """(opening, local_z, interior_h, local_x, open_w, in_rect) for
    the opening under the mouse. With corners, a corner unit's opening
    is offered too, read wing by wing (_corner_wing_hit).

    Closet interiors are open-backed, so a scene raycast usually
    sails THROUGH an opening and hits the wall/floor behind it (and
    in Starters mode the highlighted root cage eats the hit) - so
    don't depend on geometry at all: intersect the mouse ray with
    every opening cage's user-facing plane (front face; y=0 face for
    a double island's BACK openings) and take the nearest hit that
    lands inside the opening rectangle.

    x_margin widens the catch past each side, so a panel accessory
    can be offered the OUTSIDE face of an end panel by pointing just
    past the run. A hit inside a rectangle always beats a margin
    hit - in the middle of a run the strip past one opening's edge
    is the inside of the next one, and the next one owns it."""
    from bpy_extras import view3d_utils
    from ...face_frame import split_preview
    rv3d = region.data if region is not None else None
    if rv3d is None or mouse_pos is None:
        return None
    origin = view3d_utils.region_2d_to_origin_3d(
        region, rv3d, mouse_pos)
    direction = view3d_utils.region_2d_to_vector_3d(
        region, rv3d, mouse_pos)
    from .. import gpu_overlay_closets as overlay
    space = getattr(context, 'space_data', None)
    shown = {}
    best = None
    for obj in context.scene.objects:
        is_corner = bool(
            corners and obj.get(types_closets.TAG_CORNER_OPENING_CAGE))
        if not obj.get(types_closets.TAG_OPENING_CAGE) and not is_corner:
            continue
        # A closet that cannot be seen - its wall hidden or isolated
        # away, the closet hidden, local view - is not a place to put
        # anything. The opening cages are hidden and shown with the
        # selection mode, so they cannot answer this; the closet is
        # asked, the same way its labels and grab handles ask it.
        root = types_closets.find_starter_root(obj)
        if root is not None:
            if root not in shown:
                shown[root] = overlay._starter_shown(root, space)
            if not shown[root]:
                continue
        try:
            cage = hb_types.GeoNodeCage(obj)
            o_w = cage.get_input('Dim X')
            o_d = cage.get_input('Dim Y')
            o_h = cage.get_input('Dim Z')
        except Exception:
            continue
        if o_w <= 0.0 or o_h <= 0.0:
            continue
        inv = split_preview._world_matrix(obj).inverted()
        o_l = inv @ origin
        d_l = inv.to_3x3() @ direction
        if is_corner:
            hit = _corner_wing_hit(obj, o_l, d_l, x_margin)
            if hit is not None:
                t, z, l_x, in_rect = hit
                key = (0 if in_rect else 1, t)
                if best is None or key < best[0]:
                    best = (key, obj, z, o_h, l_x, o_w, in_rect)
            continue
        if abs(d_l.y) < 1e-8:
            continue
        side = obj.get(types_closets.PROP_OPENING_SIDE, 'FRONT')
        plane_y = 0.0 if side == 'BACK' else -o_d
        t = (plane_y - o_l.y) / d_l.y
        if t <= 0.0:
            continue
        p = o_l + d_l * t
        if not (-0.001 <= p.z <= o_h + 0.001):
            continue
        in_rect = -0.001 <= p.x <= o_w + 0.001
        if not in_rect and not (
                -x_margin - 0.001 <= p.x <= o_w + x_margin + 0.001):
            continue
        key = (0 if in_rect else 1, t)
        if best is None or key < best[0]:
            best = (key, obj, p.z, o_h, p.x, o_w, in_rect)
    if best is None:
        return None
    return best[1], best[2], best[3], best[4], best[5], best[6]


class hb_closets_OT_place_accessory(bpy.types.Operator,
                                    hb_placement.PlacementMixin):
    """Put an accessory in an opening with the mouse.

    Move over an opening and the accessory follows the cursor up and
    down it, landing where it would actually go rather than where the
    cursor is: on a one inch grid, on the floor when it is let go low,
    held back from the top so the room it needs above it still fits,
    and clear of whatever else is already in there. The header says
    where it has landed and why, and says so when the opening is the
    wrong size for it - F gives the opening the size it asks for
    before it is put down. Click places it, Shift-click places it and
    starts another, Left/Right arrow turns a panel accessory to
    another face, Right-click or Esc cancels."""
    bl_idname = "hb_closets.place_accessory"
    bl_label = "Place Accessory"
    bl_options = {'UNDO'}

    def _place_items(self, context):
        from ..accessories_closets import enum_items
        return _held('place', enum_items() or [('NONE', "None", "")])

    def _place_width_items(self, context):
        from .. import accessories_closets as acc
        acc_def = acc.get(self.accessory)
        items = acc_def.band_items() if acc_def is not None else []
        return _held('place_width',
                     items or [('NONE', "As It Comes", "")])

    accessory: bpy.props.EnumProperty(
        name="Accessory", items=_place_items,
        description="What to hang in the opening")
    model: bpy.props.EnumProperty(
        name="Width", items=_place_width_items,
        description="Which one to buy")

    _cage = None
    _opening = None
    _root = None
    _face = 0
    # Whether the face still follows the cursor. Arrowing to a face
    # is a choice, and a choice is kept; until then pointing at a
    # half of the opening - or past its end - says which face is
    # meant, the way the prior library read the cursor's side.
    _face_auto = True
    _on_wall = False
    _note = ""

    @classmethod
    def poll(cls, context):
        from .. import accessories_closets as acc
        if not acc.catalog():
            cls.poll_message_set(
                "No accessories are available. They are installed "
                "with the product catalog.")
            return False
        return True

    def invoke(self, context, event):
        from .. import accessories_closets as acc
        if self.accessory == 'NONE' or acc.get(self.accessory) is None:
            self.report({'WARNING'}, "Pick an accessory first")
            return {'CANCELLED'}
        self.init_placement(context)
        if self.region is None:
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        self._face = 1
        self._face_auto = True
        self._on_wall = False
        hb_placement.draw_header_text(
            context, "Move over an opening to place the accessory")
        context.window.cursor_set('CROSSHAIR')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    # ----- the accessory being carried -----

    def _drop(self):
        """Take the carried accessory away again."""
        if self._cage is not None:
            try:
                types_closets._remove_part_tree(self._cage)
            except ReferenceError:
                pass
        self._cage = None
        self._opening = None
        self._on_wall = False

    def _carry_into(self, opening):
        """Move what is being carried into a different opening."""
        from .. import accessories_closets as acc
        if self._opening is opening and self._cage is not None:
            return True
        self._drop()
        cage = types_closets.add_accessory(opening, self.accessory)
        if cage is None:
            return False
        # Only a width somebody actually chose overrides the band
        # add_accessory picked to fit the opening - the enum's resting
        # value is just the first band in the list.
        if (self.properties.is_property_set('model')
                and self.model != 'NONE'):
            cage[types_closets.PROP_ACCESSORY_MODEL] = self.model
        acc_def = acc.get(self.accessory)
        if acc_def is not None:
            # Made in what the model it now carries is sold in.
            types_closets.seat_default_finish(cage, acc_def)
        if acc_def is not None and acc_def.family == acc.FAMILY_PANEL:
            cage[types_closets.PROP_ACCESSORY_PANEL_LOC] = (
                acc.PANEL_LOCATION_KEYS[self._face])
        self._cage = cage
        self._opening = opening
        self._root = types_closets.find_starter_root(opening)
        return True

    def _carry_onto_wall(self, wall):
        """Move what is being carried onto a wall - the cleat path."""
        if (self._on_wall and self._cage is not None
                and self._cage.parent is wall):
            return True
        self._drop()
        cage = types_closets.add_wall_accessory(wall, self.accessory)
        if cage is None:
            return False
        if (self.properties.is_property_set('model')
                and self.model != 'NONE'):
            cage[types_closets.PROP_ACCESSORY_MODEL] = self.model
            from .. import accessories_closets as acc
            acc_def = acc.get(self.accessory)
            if acc_def is not None:
                types_closets.seat_default_finish(cage, acc_def)
            types_closets.layout_wall_accessory(cage)
        self._cage = cage
        self._opening = None
        self._root = None
        self._on_wall = True
        return True

    def _wall_under_cursor(self, context, event):
        """The wall the cursor is over, by raycast - with the carried
        accessory hidden first, so it does not catch its own ray."""
        hidden = []
        if self._cage is not None:
            try:
                for o in ([self._cage]
                          + list(self._cage.children_recursive)):
                    if not o.hide_get():
                        o.hide_set(True)
                        hidden.append(o)
            except ReferenceError:
                pass
        try:
            self.update_snap(context, event)
        finally:
            for o in hidden:
                try:
                    o.hide_set(False)
                except ReferenceError:
                    pass
        if self.hit_location is None:
            return None
        return _detect_wall(self, context)

    def _follow_wall(self, context, wall):
        """Carry the cleat along a wall: gridded, held to the wall's
        height, snapped to the floor when it is let go low."""
        if not self._carry_onto_wall(wall):
            return False
        cage = self._cage
        local = wall.matrix_world.inverted() @ Vector(self.hit_location)
        length = types_closets.wall_accessory_length(cage)
        height = types_closets.cleat_hook_height(cage)
        grid = const.ACCESSORY_DROP_GRID
        # Carried by its middle, the way it reads under a cursor.
        x = local.x - length / 2.0
        x = round(x / grid) * grid if grid > 0.0 else x
        z = round(local.z / grid) * grid if grid > 0.0 else local.z
        if local.z < const.CLEAT_HOOK_FLOOR_REACH:
            z = 0.0
        wall_len = wall_h = 0.0
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_len = float(wall_geo.get_input('Length') or 0.0)
            wall_h = float(wall_geo.get_input('Height') or 0.0)
        except Exception:
            pass
        if wall_len > 0.0:
            x = max(0.0, min(x, max(wall_len - length, 0.0)))
        if wall_h > 0.0:
            z = max(0.0, min(z, max(wall_h - height, 0.0)))
        cage.location = (x, 0.0, z)
        cage.rotation_euler = (0.0, 0.0, 0.0)
        cage[types_closets.PROP_ACCESSORY_Z] = z
        drop_dims_closets.hide()
        where = types_closets._in_str(z)
        why = " (on the floor)" if z <= 1e-6 else ""
        from .. import accessories_closets as acc
        acc_def = acc.get(self.accessory)
        self._note = "%s on the wall at %s off the floor%s" % (
            acc_def.label, where, why)
        return True

    def _cursor_face(self, in_rect, local_x, open_w):
        """Which panel face the cursor is pointing at: an outside
        face past the run's end, otherwise the near inside face."""
        from .. import accessories_closets as acc
        if not in_rect:
            key = (acc.PANEL_OUTSIDE_LEFT if local_x < 0.0
                   else acc.PANEL_OUTSIDE_RIGHT)
        else:
            key = (acc.PANEL_INSIDE_LEFT if local_x < open_w / 2.0
                   else acc.PANEL_INSIDE_RIGHT)
        return acc.PANEL_LOCATION_KEYS.index(key)

    def _follow(self, context, event=None):
        """Put the carried accessory where the cursor says, by the
        rules that decide where one actually lands."""
        from .. import accessories_closets as acc
        acc_def = acc.get(self.accessory)
        is_panel = (acc_def is not None
                    and acc_def.family == acc.FAMILY_PANEL)
        is_cleat = (acc_def is not None
                    and acc_def.family == acc.FAMILY_CLEAT)
        # A panel accessory is caught a little past each end of the
        # run too, so the outside of an end panel can be pointed at.
        margin = 0.30 if is_panel else 0.0
        # A corner unit takes panel accessories only, on its wing
        # panels; anything else is not offered one.
        resolved = _opening_under_cursor(context, self.region,
                                         self.mouse_pos,
                                         x_margin=margin,
                                         corners=is_panel)
        if resolved is None:
            # A cleat with no opening under it takes a wall instead -
            # the prior library dropped its hook cleats anywhere a
            # part could land.
            if is_cleat and event is not None:
                wall = self._wall_under_cursor(context, event)
                if wall is not None and self._follow_wall(context,
                                                          wall):
                    return
            self._drop()
            drop_dims_closets.hide()
            self._note = ("Move over an opening or a wall to place "
                          "the accessory" if is_cleat else
                          "Move over an opening to place the "
                          "accessory")
            return
        opening, raw, _interior, local_x, open_w, in_rect = resolved
        if self._on_wall:
            self._drop()
        if not self._carry_into(opening):
            return
        if is_panel and self._face_auto:
            self._face = self._cursor_face(in_rect, local_x, open_w)
        outside = is_panel and acc.PANEL_LOCATION_KEYS[
            self._face] in (acc.PANEL_OUTSIDE_LEFT,
                            acc.PANEL_OUTSIDE_RIGHT)
        # Over an accessory already in the opening it stacks flush on
        # top of it (cursor in its upper half) or under it (lower
        # half), as the reference dropped one onto another.
        stacked = types_closets.stack_on_accessory(
            opening, acc_def, raw, skip=self._cage)
        if stacked is not None:
            z = stacked[0]
        else:
            # On an outside face the opening's contents are on the
            # other side of the panel; nothing in there is in its way.
            z = types_closets.accessory_drop_height(
                opening, acc_def, raw, skip=self._cage,
                dodge=not outside)
        self._cage[types_closets.PROP_ACCESSORY_Z] = z
        if acc_def.family == acc.FAMILY_PANEL:
            self._cage[types_closets.PROP_ACCESSORY_PANEL_LOC] = (
                acc.PANEL_LOCATION_KEYS[self._face])
        if self._root is not None:
            types_closets.recalculate_closet_starter(self._root)
        self._show_dims(opening, acc_def, z)
        where = types_closets._in_str(z)
        why = ""
        if stacked is not None:
            why = (" (on top of %s)" if z >= types_closets.accessory_span(
                stacked[1], acc.get(stacked[1].get(
                    types_closets.PROP_ACCESSORY_KEY, '')))[1] - 1e-6
                else " (under %s)") % stacked[1].name
        elif z <= 1e-6:
            why = " (on the floor)"
        elif abs(z - raw) > const.ACCESSORY_DROP_GRID:
            why = " (moved to keep it clear)"
        face = ""
        if acc_def.family == acc.FAMILY_INSERT and z > \
                const.ACCESSORY_BOTTOM_SNAP_TOL:
            why += " - a shelf goes in under it"
        if acc_def.family == acc.FAMILY_PANEL:
            face = "  -  %s  [Left/Right arrow]" % (
                acc.PANEL_LOCATIONS[self._face][1])
        self._note = "%s at %s off the opening floor%s%s" % (
            acc_def.label, where, why, face)
        # The opening being the wrong size for it is the thing worth
        # reading first, and it is fixable without putting it down.
        if self.accessory == TILT_OUT_HAMPER_KEY:
            # Becomes the opening's front on the click; where it is
            # carried up and down the opening does not matter.
            self._note = "Tilt Out Hamper front on this opening"
            if open_w < const.HAMPER_MIN_WIDTH - 0.0005:
                self._note += ("  -  needs an opening at least 18 Inches "
                               "wide; this one is %s"
                               % types_closets._in_str(open_w))
            return
        warning = self._cage.get(
            types_closets.PROP_ACCESSORY_WARNING, '')
        if warning:
            self._note = "%s  [F fits the opening]  -  %s" % (
                warning, self._note)

    def _resettle(self, context):
        """Work out again where the carried accessory lands, in the
        opening it is already in - for after the opening itself has
        changed size underneath it."""
        from .. import accessories_closets as acc
        cage = self._cage
        opening = cage.parent if cage is not None else None
        if opening is None:
            return
        acc_def = acc.get(self.accessory)
        z = types_closets.accessory_drop_height(
            opening, acc_def,
            float(cage.get(types_closets.PROP_ACCESSORY_Z, 0.0)),
            skip=cage)
        cage[types_closets.PROP_ACCESSORY_Z] = z
        if self._root is not None:
            types_closets.recalculate_closet_starter(self._root)
        self._show_dims(opening, acc_def, z)
        warning = cage.get(types_closets.PROP_ACCESSORY_WARNING, '')
        self._note = warning or (
            "%s: the opening now fits it" % acc_def.label)

    def _show_dims(self, opening, acc_def, z):
        """What the prior library drew while a thing was being
        dropped: how high off the floor it has landed, how much room
        is left above it, and how wide it is. Green where it has come
        up against something instead of landing where it was asked."""
        cage = self._cage
        if cage is None:
            return
        base = opening.matrix_world.translation
        interior_h = types_closets._cage_dim_z(opening)
        width = hb_types.GeoNodeCage(cage).get_input('Dim X') or 0.0
        top = z + types_closets.accessory_stack_height(cage, acc_def)
        # Stood a little in front of the opening so the lines are not
        # buried in the parts.
        y = base.y - types_closets._cage_dim_y(opening) - units.inch(2)
        x = base.x
        entries = [
            (Vector((x, y, 0.0)), Vector((x, y, base.z + z)),
             drop_dims_closets.label_for(base.z + z),
             z <= 1e-6),
            (Vector((x, y, base.z + top)),
             Vector((x, y, base.z + interior_h)),
             drop_dims_closets.label_for(max(interior_h - top, 0.0)),
             abs(interior_h - top) < 1e-6),
        ]
        if width > 0.0:
            entries.append(
                (Vector((x, y, base.z + z)),
                 Vector((x + width, y, base.z + z)),
                 drop_dims_closets.label_for(width), False))
        drop_dims_closets.show(entries)

    def _end(self, context):
        drop_dims_closets.hide()
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')

    def cancel(self, context):
        # The window manager can end a modal without an event (file
        # load, window closed); clean up the same as Esc.
        root = self._root
        self._drop()
        if root is not None:
            types_closets.recalculate_closet_starter(root)
        self._end(context)

    def modal(self, context, event):
        from .. import accessories_closets as acc
        if context.area is not None:
            context.area.tag_redraw()

        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE',
                          'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        if event.type == 'F' and event.value == 'PRESS':
            # Move the closet to the accessory rather than the other
            # way round, without having to put it down first.
            cage = self._cage
            if cage is None or self._on_wall:
                return {'RUNNING_MODAL'}
            if not cage.get(types_closets.PROP_ACCESSORY_WARNING, ''):
                self._note = "The opening already fits it"
            else:
                types_closets.fit_opening_to_accessory(cage)
                self._resettle(context)
                _settle_new_opening(context, self._root,
                                    keep_active=False)
            hb_placement.draw_header_text(context, self._note)
            return {'RUNNING_MODAL'}

        if event.type in {'LEFT_ARROW', 'RIGHT_ARROW'} \
                and event.value == 'PRESS':
            step = -1 if event.type == 'LEFT_ARROW' else 1
            self._face = (self._face + step) % len(
                acc.PANEL_LOCATION_KEYS)
            # An arrowed face is a choice, and a choice is kept; the
            # cursor stops picking it.
            self._face_auto = False
            self._follow(context)
            hb_placement.draw_header_text(context, self._note)
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            # Plane-based resolution only needs the mouse position;
            # the event rides along for the one case that raycasts -
            # a cleat looking for a wall.
            self.mouse_pos = Vector((event.mouse_region_x,
                                     event.mouse_region_y))
            self._follow(context, event)
            hb_placement.draw_header_text(context, self._note)
            return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            root = self._root
            self._drop()
            if root is not None:
                types_closets.recalculate_closet_starter(root)
            self._end(context)
            return {'CANCELLED'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if self._cage is None:
                self.report({'WARNING'},
                            "Move over an opening to place it")
                return {'RUNNING_MODAL'}
            if (self.accessory == TILT_OUT_HAMPER_KEY
                    and not self._on_wall):
                opening = self._opening
                self._drop()
                self._end(context)
                result = _hamper_front_into(self, context, opening)
                if event.shift and result == {'FINISHED'}:
                    bpy.ops.hb_closets.place_accessory(
                        'INVOKE_DEFAULT', accessory=self.accessory,
                        model=self.model)
                return result
            cage = self._cage
            self._cage = None
            acc_def = acc.get(self.accessory)
            if acc_def is not None and (
                    acc_def.family == acc.FAMILY_INSERT):
                # It stands on a plate, so it wants a shelf under it.
                # Done on the click rather than while it is being
                # carried: putting a shelf in divides the opening, and
                # doing that on every mouse move would be unusable.
                z = float(cage.get(types_closets.PROP_ACCESSORY_Z, 0.0))
                types_closets.seat_insert_on_shelf(cage, z)
                # The accessory is selected below, so the shading pass
                # is told not to put the selection back itself.
                _settle_new_opening(context, self._root,
                                    keep_active=False)
            for other in context.selected_objects:
                other.select_set(False)
            cage.select_set(True)
            context.view_layer.objects.active = cage
            self._end(context)
            self.report({'INFO'}, self._note)
            _report_finish_fallback(self, acc_def, cage)
            if event.shift:
                bpy.ops.hb_closets.place_accessory(
                    'INVOKE_DEFAULT', accessory=self.accessory,
                    model=self.model)
            return {'FINISHED'}

        return {'RUNNING_MODAL'}


def _size_items(sizes):
    """A dropdown of the sizes something is made in."""
    return [(str(i), types_closets._in_str(size), "")
            for i, size in enumerate(sizes)] or [
                ('0', "As It Comes", "")]


def _size_index(sizes, value):
    """Which of the sizes a stored figure is, by measure."""
    for i, size in enumerate(sizes):
        if abs(size - value) < 1e-6:
            return str(i)
    return '0'


def _acc_variant(op, acc_def):
    """(model, size, key) the accessory dialog has chosen, as far as
    they narrow what it is sold in (accessories_closets.sold_finishes):
    the band for a line sold per model, the (w, h, d) for a wire basket
    sold per size. `key` names the pair so a change can be seen."""
    model = ''
    size = None
    if acc_def.model_finishes and op.model not in ('', 'NONE'):
        model = op.model
    if acc_def.size_colors and acc_def.is_sized:
        try:
            size = (acc_def.widths[int(op.basket_width)],
                    acc_def.heights[int(op.basket_height)],
                    acc_def.depths[int(op.basket_depth)])
        except (IndexError, ValueError, TypeError):
            size = None
    key = model + '|' + ('%d,%d,%d' % tuple(
        int(round(v / 0.0254)) for v in size) if size else '')
    return model, size, key


def _acc_offered_colors(op, acc_def):
    """The finishes the chosen model / size is sold in. The one the
    accessory held when the dialog opened stays on the list while that
    model / size does, so one saved in a finish no longer sold still
    reads back (its warning says so)."""
    from .. import accessories_closets as acc
    model, size, key = _acc_variant(op, acc_def)
    sold = acc.sold_finishes(acc_def, model, size)
    names = list(sold[0]) if sold and sold[0] else list(acc_def.colors)
    extra = ''
    if (op.held_color and op.held_color not in names
            and op.held_variant == key):
        extra = op.held_color
        names.append(extra)
    return names, extra


def _acc_offered_fabrics(op, acc_def, color):
    """The fabrics sold with `color` on the chosen model, the held one
    kept as the finishes are."""
    from .. import accessories_closets as acc
    model, size, key = _acc_variant(op, acc_def)
    sold = acc.sold_finishes(acc_def, model, size)
    names = list(acc_def.fabrics)
    if sold and sold[1]:
        names = [f for f in names if (color, f) in sold[1]] or names
    extra = ''
    if (op.held_fabric and op.held_fabric not in names
            and op.held_variant == key and color == op.held_color):
        extra = op.held_fabric
        names.append(extra)
    return names, extra


def _accessory_can_fit(obj, acc_def):
    """Whether there is anything for a fit to do here.

    An accessory bought at a set width can have its opening snapped to
    it whenever, warning or no - that is what the prior library
    offered, and it is how a run gets laid out around one. Everything
    else is only worth offering when the opening is actually wrong for
    it, which is exactly what the warning says. Otherwise a hook, which
    needs an inch and three quarters of depth and will never not have
    it, would carry the button around for no reason."""
    if acc_def is None:
        return False
    band = types_closets.accessory_band(obj, acc_def)
    if acc_def.band_width(band) > 0.0:
        return True
    return bool(obj.get(types_closets.PROP_ACCESSORY_WARNING, ''))


def _fit_report(got):
    """What the fit did, in a line - or '' when it did nothing."""
    parts = [(name, size) for name, size in
             (('wide', got.get('width', 0.0)),
              ('deep', got.get('depth', 0.0)),
              ('high', got.get('height', 0.0))) if size > 0.0]
    if not parts:
        return ""
    return "Opening set to " + ", ".join(
        "%s %s" % (types_closets._in_str(size), name)
        for name, size in parts)


class hb_closets_OT_fit_opening_to_accessory(bpy.types.Operator):
    """Make the opening the size this accessory needs.

    An accessory is bought at a set size rather than cut to fit, so
    one that does not match its opening is a warning. This moves the
    closet to the accessory instead of the other way round: the width
    it is bought at, the depth it needs to sit in, and the height it
    needs once its clearances are counted. Depth and height are only
    ever grown - they are shared with everything else in the run."""
    bl_idname = "hb_closets.fit_opening_to_accessory"
    bl_label = "Fit Opening To Accessory"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = types_closets.find_accessory_cage(context.active_object)
        if obj is None:
            cls.poll_message_set("Select an accessory first")
            return False
        acc_def = _accessory_of(obj)
        if acc_def is None:
            cls.poll_message_set("That accessory is no longer offered")
            return False
        if not _accessory_can_fit(obj, acc_def):
            cls.poll_message_set(
                "Nothing to fit: it takes the opening it is given")
            return False
        return True

    def execute(self, context):
        obj = types_closets.find_accessory_cage(context.active_object)
        if obj is None:
            return {'CANCELLED'}
        root = types_closets.find_starter_root(obj)
        got = types_closets.fit_opening_to_accessory(obj)
        line = _fit_report(got)
        if not line:
            self.report({'INFO'}, "It already fits")
            return {'CANCELLED'}
        # Growing the run can split nothing, but it does move parts and
        # it can bring a new shelf position into play, so the finish
        # and shading passes run the same as after any other change.
        _settle_new_opening(context, root)
        self.report({'INFO'}, line)
        return {'FINISHED'}


def _accessory_front(cage):
    """The drop-down front an insert accessory (the ironing drawer)
    hangs off its cage, or None."""
    return next((c for c in cage.children
                 if c.get('hb_part_role')
                 == types_closets.PART_ROLE_DRAWER_FRONT), None)


class hb_closets_OT_accessory_prompts(bpy.types.Operator):
    """Finish, fabric and height for the active accessory. What is
    offered depends on the accessory: one sold in a single finish has
    no finish to choose."""
    bl_idname = "hb_closets.accessory_prompts"
    bl_label = "Accessory Properties"
    bl_options = {'UNDO'}

    def _color_items(self, context):
        acc_def = _accessory_of(context.active_object)
        names, extra = ((_acc_offered_colors(self, acc_def))
                        if acc_def is not None and acc_def.colors
                        else ((), ''))
        return _held('prompt_colour',
                     [(n, n + " (not sold)" if n == extra else n, "")
                      for n in names]
                     or [('NONE', "As It Comes", "")])

    def _width_items(self, context):
        acc_def = _accessory_of(context.active_object)
        items = acc_def.band_items() if acc_def is not None else []
        return _held('prompt_width',
                     items or [('NONE', "As It Comes", "")])

    def _panel_items(self, context):
        from .. import accessories_closets as acc
        return _held('prompt_panel', list(acc.PANEL_LOCATIONS))

    def _fabric_items(self, context):
        acc_def = _accessory_of(context.active_object)
        names, extra = ((_acc_offered_fabrics(self, acc_def, self.color))
                        if acc_def is not None and acc_def.fabrics
                        else ((), ''))
        return _held('prompt_fabric',
                     [(n, n + " (not sold)" if n == extra else n, "")
                      for n in names]
                     or [('NONE', "As It Comes", "")])

    model: bpy.props.EnumProperty(
        name="Width", items=_width_items)  # type: ignore
    panel_location: bpy.props.EnumProperty(
        name="Mounts On", items=_panel_items)  # type: ignore
    color: bpy.props.EnumProperty(
        name="Finish", items=_color_items)  # type: ignore
    fabric: bpy.props.EnumProperty(
        name="Fabric", items=_fabric_items)  # type: ignore
    # What the finish lists are kept against (_keep_sold): the finish
    # and fabric the accessory held when the dialog opened and the
    # model / size it held them at, so one saved in something no longer
    # sold reads back; and the last model / size and finish seen, so a
    # change to either re-picks from what is sold.
    held_color: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    held_fabric: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    held_variant: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    last_variant: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    cur_color: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    cur_fabric: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    location: bpy.props.FloatProperty(
        name="Height Off Opening Floor",
        description="How far up the opening the accessory sits. Below "
                    "zero hangs it down past the bottom of the partition",
        unit='LENGTH', precision=4)  # type: ignore
    auto_center: bpy.props.BoolProperty(
        name="Auto Center",
        description="Keep it centred front to back on the partition, moving "
                    "with the depth of the opening",
        default=False)  # type: ignore
    setback: bpy.props.FloatProperty(
        name="Back From The Front", min=0.0, unit='LENGTH',
        precision=4,
        description="How far back from the front of the opening it "
                    "is mounted, measured to its own front edge. "
                    "Zero puts it flush with the front")  # type: ignore
    cleat_length: bpy.props.FloatProperty(
        name="Cleat Length", min=0.0, unit='LENGTH', precision=4,
        description="How long the board is cut. Left at the width of "
                    "the opening it follows the opening and re-cuts "
                    "when that changes")  # type: ignore
    cleat_x: bpy.props.FloatProperty(
        name="From The Left", min=0.0, unit='LENGTH', precision=4,
        description="How far in from the left of the opening a board "
                    "shorter than the opening sits")  # type: ignore
    cleat_height: bpy.props.FloatProperty(
        name="Cleat Height", min=0.0, unit='LENGTH', precision=4,
        description="How tall the board is")  # type: ignore
    hook_qty: bpy.props.IntProperty(
        name="Hooks", min=0, soft_max=24,
        description="How many hooks along the board")  # type: ignore
    basket_width: bpy.props.EnumProperty(
        name="Width", items=lambda s, c: _held(
            'basket_w', _size_items(
                (_accessory_of(c.active_object).widths
                 if _accessory_of(c.active_object) else ()))),
        description="Which width it is bought at")  # type: ignore
    basket_height: bpy.props.EnumProperty(
        name="Height", items=lambda s, c: _held(
            'basket_h', _size_items(
                (_accessory_of(c.active_object).heights
                 if _accessory_of(c.active_object) else ()))),
        description="Which height it is bought at")  # type: ignore
    basket_depth: bpy.props.EnumProperty(
        name="Depth", items=lambda s, c: _held(
            'basket_d', _size_items(
                (_accessory_of(c.active_object).depths
                 if _accessory_of(c.active_object) else ()))),
        description="Which depth it is bought at")  # type: ignore
    hook_inset: bpy.props.FloatProperty(
        name="In From Each End", min=0.0, unit='LENGTH', precision=4,
        description="How far in from each end the first and last "
                    "hook sit. The rest are spread evenly "
                    "between")  # type: ignore
    remove_front: bpy.props.BoolProperty(
        name="Remove Drawer Front",
        description="Leave the drop-down front off and show the "
                    "compartment open - the prior library's "
                    "option")  # type: ignore
    # How far the drop-down front is drawn standing open (reference Open
    # Drawer on the ironing drawer, offered while it has a front). The
    # front carries its own figure, as it hangs off the accessory rather
    # than an opening.
    open_drawer: bpy.props.FloatProperty(
        name="Open Drawer",
        description="How far the drawer front is drawn standing open. "
                    "For the drawing only",
        default=0.0, min=0.0, max=100.0,
        subtype='PERCENTAGE', precision=0)  # type: ignore
    opening_height: bpy.props.FloatProperty(
        name="Drawer Opening Height", min=0.0, unit='LENGTH',
        precision=4,
        description="How tall the compartment under the cap shelf "
                    "is. Zero uses the standard height")  # type: ignore
    custom_name: bpy.props.StringProperty(
        name="Name",
        description="What it is - written on it in the drawings")  # type: ignore
    custom_height: bpy.props.FloatProperty(
        name="Height", min=0.0, unit='LENGTH', precision=4,
        description="How tall it stands in the opening")  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.find_accessory_cage(
            context.active_object) is not None

    def invoke(self, context, event):
        obj = types_closets.find_accessory_cage(context.active_object)
        if obj is None:
            return {'CANCELLED'}
        stored = obj.get(types_closets.PROP_ACCESSORY_MODEL, '')
        if stored:
            try:
                self.model = stored
            except TypeError:
                pass
        stored = obj.get(types_closets.PROP_ACCESSORY_PANEL_LOC, '')
        if stored:
            try:
                self.panel_location = stored
            except TypeError:
                pass
        # The finishes offered hang on the model and size, so those are
        # read first, and what it holds is kept on the lists for as
        # long as they stay as they are.
        _def = _accessory_of(obj)
        if _def is not None and _def.is_sized:
            try:
                _w = (types_closets.wall_accessory_length(obj)
                      if obj.get(types_closets.PROP_ACCESSORY_ON_WALL)
                      else types_closets._cage_dim_x(obj.parent))
                b_w, b_h, b_d = types_closets.basket_values(
                    obj, _def, _w)
                self.basket_width = _size_index(_def.widths, b_w)
                self.basket_height = _size_index(_def.heights, b_h)
                self.basket_depth = _size_index(_def.depths, b_d)
            except Exception:
                pass
        self.held_color = str(
            obj.get(types_closets.PROP_ACCESSORY_COLOR, '') or '')
        self.held_fabric = str(
            obj.get(types_closets.PROP_ACCESSORY_FABRIC, '') or '')
        if _def is not None:
            self.held_variant = _acc_variant(self, _def)[2]
            self.last_variant = self.held_variant
        stored = obj.get(types_closets.PROP_ACCESSORY_COLOR, '')
        if stored:
            try:
                self.color = stored
            except TypeError:
                pass
        stored = obj.get(types_closets.PROP_ACCESSORY_FABRIC, '')
        if stored:
            try:
                self.fabric = stored
            except TypeError:
                pass
        self.cur_color = self.color if _def is not None and _def.colors \
            else ''
        self.cur_fabric = self.fabric if _def is not None and \
            _def.fabrics else ''
        self.location = float(
            obj.get(types_closets.PROP_ACCESSORY_Z, 0.0))
        # A cleat is shown the length it actually is rather than the
        # zero that means "follow the opening", so there is a real
        # figure to shorten. Typed back to the opening's width it goes
        # back to following, the way a bay size does. One on a wall
        # has no opening to follow - its own length is the reference.
        if obj.get(types_closets.PROP_ACCESSORY_ON_WALL):
            width = types_closets.wall_accessory_length(obj)
        else:
            width = types_closets._cage_dim_x(obj.parent)
        c_len, c_x, c_h, qty, inset = types_closets.cleat_hook_values(
            obj, width)
        acc_def = _accessory_of(obj)
        if acc_def is not None:
            # Opened on where it actually is, not on the catalog
            # figure - a hook that has centred itself has to show the
            # figure it centred at, or typing in this box would move it.
            self.setback = float(
                types_closets.accessory_setback(obj, acc_def))
            self.auto_center = types_closets.auto_center(obj, acc_def)
        if acc_def is not None and acc_def.is_sized:
            b_w, b_h, b_d = types_closets.basket_values(
                obj, acc_def, width)
            self.basket_width = _size_index(acc_def.widths, b_w)
            self.basket_height = _size_index(acc_def.heights, b_h)
            self.basket_depth = _size_index(acc_def.depths, b_d)
        self.cleat_length = c_len
        self.cleat_x = c_x
        self.cleat_height = c_h
        self.hook_qty = qty
        self.hook_inset = inset
        self.remove_front = bool(
            obj.get(types_closets.PROP_ACCESSORY_NO_FRONT))
        front = _accessory_front(obj)
        self.open_drawer = (float(front.get('hb_drawer_open', 0.0)) * 100.0
                            if front is not None else 0.0)
        self.opening_height = float(
            obj.get(types_closets.PROP_ACCESSORY_OPEN_H, 0.0) or 0.0)
        self.custom_name = str(
            obj.get(types_closets.PROP_CUSTOM_NAME, '') or '')
        self.custom_height = types_closets.custom_accessory_height(obj)
        return context.window_manager.invoke_props_dialog(self,
                                                          width=320)

    def draw(self, context):
        from .. import accessories_closets as acc
        obj = types_closets.find_accessory_cage(context.active_object)
        layout = self.layout
        acc_def = _accessory_of(obj)
        if obj is None or acc_def is None:
            box = layout.box()
            box.label(text="This accessory is no longer offered.",
                      icon='ERROR')
            box.label(text="It keeps the space it was given until it "
                           "is deleted.")
            return
        if not acc_def.custom and acc_def.label:
            # Which accessory this is: the fields alone do not say.
            layout.label(text=acc_def.label)
        col = layout.column(align=True)
        if acc_def.custom:
            col.prop(self, 'custom_name')
            col.prop(self, 'custom_height')
        if acc_def.bands:
            col.prop(self, 'model')
        if acc_def.family == acc.FAMILY_PANEL:
            col.prop(self, 'panel_location')
        if acc_def.colors:
            col.prop(self, 'color')
        if acc_def.fabrics:
            col.prop(self, 'fabric')
        if acc_def.family == acc.FAMILY_PANEL:
            # Where it sits front to back. It screws to a panel face,
            # so how far in from the front is a choice - unlike a
            # pull-out, which lands on its runners at the front.
            col.prop(self, 'auto_center')
            sub = col.column()
            sub.enabled = not self.auto_center
            sub.prop(self, 'setback')
        if acc_def.is_sized:
            # Three sizes rather than one, because it is made to any
            # of them: how wide, how tall and how deep.
            box = layout.box()
            row = box.row(align=True)
            row.prop(self, 'basket_width')
            row.prop(self, 'basket_height')
            row.prop(self, 'basket_depth')
        if acc_def.family == acc.FAMILY_CLEAT:
            box = layout.box()
            col = box.column(align=True)
            col.prop(self, 'cleat_length')
            # On a wall there is no opening to sit inside: where it
            # is along the wall was said by placing it, and can be
            # said again by grabbing it.
            if not obj.get(types_closets.PROP_ACCESSORY_ON_WALL):
                width = types_closets._cage_dim_x(obj.parent)
                if self.cleat_length < width - 1e-6:
                    col.prop(self, 'cleat_x')
            col.prop(self, 'cleat_height')
            col = box.column(align=True)
            col.prop(self, 'hook_qty')
            if self.hook_qty > 1:
                col.prop(self, 'hook_inset')
        if acc_def.family == acc.FAMILY_INSERT:
            box = layout.box()
            col = box.column(align=True)
            col.prop(self, 'opening_height')
            col.prop(self, 'remove_front')
            if not self.remove_front and _accessory_front(obj) is not None:
                col.prop(self, 'open_drawer')
            # It stands on a shelf. Letting a height be typed here
            # would lift it off that shelf and leave it on nothing, so
            # where it sits is settled when it is placed and not
            # after - which is how the prior library had it too.
            box.label(text="Height is set by placing it.",
                      icon='INFO')
        elif types_closets.fixed_accessory_z(
                obj.parent, acc_def, obj) is not None:
            # Held where the reference version held it: an ironing board
            # at its own height. (A storage box is only put on the
            # floor when dropped; its height can be typed here.)
            col.label(text="Height is set by the accessory.", icon='INFO')
        else:
            col.prop(self, 'location')
        warning = obj.get(types_closets.PROP_ACCESSORY_WARNING, '')
        if warning:
            box = layout.box()
            box.label(text=warning, icon='ERROR')
        if (_accessory_can_fit(obj, acc_def)
                and not obj.get(types_closets.PROP_ACCESSORY_ON_WALL)):
            row = layout.row()
            row.scale_y = 1.3
            row.operator("hb_closets.fit_opening_to_accessory",
                         text="Fit Opening To Accessory",
                         icon='ARROW_LEFTRIGHT')

    def check(self, context):
        """Blender calls this the moment a field in the dialog changes.

        Doing the work here rather than only on OK is what lets the
        accessory move while a figure is being dragged, instead of
        sitting still and jumping once the dialog is closed. Backing
        out of the dialog leaves what was tried applied - the same as
        dragging the thing by hand and thinking better of it."""
        self._keep_sold(context)
        self._apply(context)
        return True

    def _keep_sold(self, context):
        """Keep the finish and fabric to what the chosen model / size
        is sold in. A model or size change re-reads both lists: the
        finish held so far stays if that model / size is sold in it,
        and otherwise the room's default (black where that is not sold
        either) is picked. A finish change does the same for the
        fabric, which on a hamper depends on the finish."""
        from .. import accessories_closets as acc
        acc_def = _accessory_of(context.active_object)
        if acc_def is None:
            return
        model, size, key = _acc_variant(self, acc_def)
        changed = key != self.last_variant
        room_c, room_f = acc._room_defaults(context.scene)
        prev_color = self.cur_color
        if acc_def.colors:
            colors = _acc_offered_colors(self, acc_def)[0]
            if changed and colors:
                want = prev_color
                if want not in colors:
                    want = acc._pick(tuple(colors), room_c,
                                     acc.FALLBACK_COLOR)[0]
                self.color = want
            self.cur_color = self.color
        if acc_def.fabrics:
            fabrics = _acc_offered_fabrics(self, acc_def, self.color)[0]
            if (changed or self.color != prev_color) and fabrics:
                want = self.cur_fabric
                if want not in fabrics:
                    want = acc._pick(tuple(fabrics), room_f,
                                     acc.FALLBACK_FABRIC)[0]
                self.fabric = want
            self.cur_fabric = self.fabric
        self.last_variant = key

    def execute(self, context):
        self._keep_sold(context)
        return ({'FINISHED'} if self._apply(context) else {'CANCELLED'})

    def _apply(self, context):
        from .. import accessories_closets as acc
        obj = types_closets.find_accessory_cage(context.active_object)
        if obj is None:
            return False
        acc_def = acc.get(obj.get(types_closets.PROP_ACCESSORY_KEY, ''))
        root = types_closets.find_starter_root(obj)
        with types_closets.suspend_recalc():
            if self.model != 'NONE':
                obj[types_closets.PROP_ACCESSORY_MODEL] = self.model
            if acc_def is not None and acc_def.family == acc.FAMILY_PANEL:
                obj[types_closets.PROP_ACCESSORY_PANEL_LOC] = (
                    self.panel_location)
            if self.color not in ('NONE', ''):
                obj[types_closets.PROP_ACCESSORY_COLOR] = self.color
            if self.fabric not in ('NONE', ''):
                obj[types_closets.PROP_ACCESSORY_FABRIC] = self.fabric
            if acc_def is not None and acc_def.custom:
                obj[types_closets.PROP_CUSTOM_NAME] = self.custom_name
                obj[types_closets.PROP_CUSTOM_HEIGHT] = float(
                    self.custom_height)
            if acc_def is None or acc_def.family != acc.FAMILY_INSERT:
                # Below zero hangs it past the bottom of the partition.
                # A wall has no partition to hang below - the floor is
                # under it.
                z = float(self.location)
                if obj.get(types_closets.PROP_ACCESSORY_ON_WALL):
                    z = max(z, 0.0)
                obj[types_closets.PROP_ACCESSORY_Z] = z
            if acc_def is not None and acc_def.family == acc.FAMILY_INSERT:
                obj[types_closets.PROP_ACCESSORY_NO_FRONT] = (
                    1 if self.remove_front else 0)
                front = _accessory_front(obj)
                if front is not None and not self.remove_front:
                    front['hb_drawer_open'] = float(self.open_drawer) / 100.0
                obj[types_closets.PROP_ACCESSORY_OPEN_H] = float(
                    self.opening_height)
            if acc_def is not None and acc_def.family == acc.FAMILY_PANEL:
                obj[types_closets.PROP_ACCESSORY_AUTO_CENTER] = (
                    1 if self.auto_center else 0)
                if not self.auto_center:
                    obj[types_closets.PROP_ACCESSORY_SETBACK] = float(
                        self.setback)
            if acc_def is not None and acc_def.is_sized:
                for prop, sizes, chosen in (
                        (types_closets.PROP_BASKET_W, acc_def.widths,
                         self.basket_width),
                        (types_closets.PROP_BASKET_H, acc_def.heights,
                         self.basket_height),
                        (types_closets.PROP_BASKET_D, acc_def.depths,
                         self.basket_depth)):
                    i = int(chosen)
                    if 0 <= i < len(sizes):
                        obj[prop] = float(sizes[i])
            if acc_def is not None and acc_def.family == acc.FAMILY_CLEAT:
                if obj.get(types_closets.PROP_ACCESSORY_ON_WALL):
                    # A wall cleat has no opening to follow: its
                    # length is always its own.
                    obj[types_closets.PROP_CLEAT_LENGTH] = float(
                        self.cleat_length)
                else:
                    width = types_closets._cage_dim_x(obj.parent)
                    # Given the opening's own width, it goes back to
                    # following the opening rather than being pinned
                    # to the figure it happens to be at today.
                    follows = self.cleat_length >= width - 1e-6
                    obj[types_closets.PROP_CLEAT_LENGTH] = (
                        0.0 if follows else float(self.cleat_length))
                    obj[types_closets.PROP_CLEAT_X] = (
                        -1.0 if follows else float(self.cleat_x))
                obj[types_closets.PROP_CLEAT_HEIGHT] = float(
                    self.cleat_height)
                obj[types_closets.PROP_HOOK_QTY] = int(self.hook_qty)
                obj[types_closets.PROP_HOOK_INSET] = float(
                    self.hook_inset)
        if root is not None:
            types_closets.recalculate_closet_starter(root)
        elif obj.get(types_closets.PROP_ACCESSORY_ON_WALL):
            # Out on a wall no reconciler comes past; the layout is
            # run here, and the height typed in is applied here too.
            obj.location.z = float(
                obj.get(types_closets.PROP_ACCESSORY_Z, 0.0))
            types_closets.layout_wall_accessory(obj)
        return True


def _bay_under_hit(root, hit_object, hit_location):
    """The bay of `root` the cursor is over: the bay holding what was
    hit, else (a partition, the run's own top) whichever bay spans the
    hit across the run."""
    bay = types_closets.find_bay_cage(hit_object)
    if bay is not None and types_closets.find_starter_root(bay) is root:
        return bay
    if hit_location is None:
        return None
    x = (root.matrix_world.inverted() @ Vector(hit_location)).x
    best = None
    for b in root.children:
        if not b.get(types_closets.TAG_BAY_CAGE):
            continue
        x0 = b.location.x
        x1 = x0 + hb_types.GeoNodeCage(b).get_input('Dim X')
        if x0 - 0.05 <= x <= x1 + 0.05:
            d = 0.0 if x0 <= x <= x1 else min(abs(x - x0), abs(x - x1))
            if best is None or d < best[0]:
                best = (d, b)
    return best[1] if best else None


class hb_closets_OT_place_bay_countertop(bpy.types.Operator,
                                        hb_placement.PlacementMixin):
    """Place a countertop over some of a run's bays. Hover a bay that
    stands lower than the run: the top covers it and its neighbours
    of the same height, stopping against taller partitions. Click
    places, Shift-click places and keeps going, Right-click or Esc
    cancels."""
    bl_idname = "hb_closets.place_bay_countertop"
    bl_label = "Place Countertop"
    bl_options = {'UNDO'}

    def invoke(self, context, event):
        self.init_placement(context)
        if self.region is None:
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        self._target = None
        self._stack_quad_world = None
        self._stack_handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_stack_highlight, (self,), 'WINDOW', 'POST_VIEW')
        self._header(context)
        context.window.cursor_set('CROSSHAIR')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _header(self, context):
        if self._target is None:
            text = ("Countertop: hover a bay lower than its run   "
                    "Esc: cancel")
        else:
            root, first, last = self._target[:3]
            n = last - first + 1
            text = (f"Countertop over {n} bay{'s' if n != 1 else ''} of "
                    f"{root.name}   Click: place   Shift-click: place "
                    "another   Esc: cancel")
        hb_placement.draw_header_text(context, text)

    def _update_target(self, context):
        target = None
        root = (types_closets.find_starter_root(self.hit_object)
                if self.hit_object is not None else None)
        cls = (types_closets.WRAP_CLASS_REGISTRY.get(
            root.get('CLASS_NAME', '')) if root is not None else None)
        if cls is not None and not getattr(cls, 'is_corner', False):
            bay = _bay_under_hit(root, self.hit_object, self.hit_location)
            found = types_closets.bay_countertop_target(root, bay)
            if found is not None:
                first, last, layout = found
                target = (root, first, last, bay, layout)
        self._target = target
        if target is None:
            self._stack_quad_world = None
        else:
            root, first, last, _bay, layout = target
            span = types_closets.bay_countertop_span(
                layout, first, last,
                types_closets.run_sizes(root).panel_thickness)
            mw = root.matrix_world
            z = span['z']
            d = span['depth'] + const.COUNTERTOP_OVERHANG_FRONT
            self._stack_quad_world = [
                mw @ Vector(c) for c in (
                    (span['x0'], 0.0, z), (span['x1'], 0.0, z),
                    (span['x1'], -d, z), (span['x0'], -d, z))]
        self._header(context)

    def _end(self, context):
        handle = getattr(self, '_stack_handle', None)
        if handle is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
            except Exception:
                pass
        self._stack_handle = None
        self._stack_quad_world = None
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')
        if context.area is not None:
            context.area.tag_redraw()

    def cancel(self, context):
        self._end(context)

    def modal(self, context, event):
        if context.area is not None:
            context.area.tag_redraw()
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        if event.type == 'MOUSEMOVE':
            self.update_snap(context, event)
            self._update_target(context)
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._end(context)
            return {'CANCELLED'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if self._target is None:
                return {'RUNNING_MODAL'}
            root, _first, _last, bay = self._target[:4]
            entry = types_closets.add_bay_countertop(root, bay)
            if entry is None:
                return {'RUNNING_MODAL'}
            _apply_finish(root)
            self.report({'INFO'}, "Placed countertop")
            if event.shift:
                self._target = None
                self._stack_quad_world = None
                self._header(context)
                return {'RUNNING_MODAL'}
            self._end(context)
            for o in context.selected_objects:
                o.select_set(False)
            for c in root.children:
                if (c.get(types_closets.PROP_BAY_CTOP) == entry.uid
                        and c.get(types_closets.PROP_BAY_CTOP_SLOT)
                        == 'TOP'):
                    c.select_set(True)
                    context.view_layer.objects.active = c
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


def _slab_of(obj):
    """The slab countertop a part belongs to - itself or the one its
    splash stands on - or None."""
    if types_closets.is_slab_countertop(obj):
        return obj
    if obj is not None and types_closets.is_slab_countertop(obj.parent):
        return obj.parent
    return None


class hb_closets_OT_place_slab_countertop(bpy.types.Operator,
                                         WallObjectPlacementMixin):
    """Place a 1 1/4" slab countertop.

    Hover a run of cabinets or a closet and the top sits on it, as wide
    and deep as what it covers plus its overhangs. With snap_to_wall, a
    bare wall takes it at base cabinet height, filling the space under
    the cursor until a width or an offset is typed; anywhere else it is
    put down at its own size where the cursor is. Click places it,
    Right-click or Esc cancels."""
    bl_idname = "hb_closets.place_slab_countertop"
    bl_label = "Place Slab Countertop"
    bl_options = {'UNDO'}

    snap_to_wall: bpy.props.BoolProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    _slab = None
    _note = ""
    place_on_front = True
    # Typed while on a wall; the offsets are from the ends of the space
    # the top is in. None: it fills that space.
    _width = None
    _left = None
    _right = None
    _gap = (0.0, 0.0)
    _cursor_x = 0.0

    def invoke(self, context, event):
        self.init_placement(context)
        if self.region is None:
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        obj = types_closets.add_slab_countertop()
        obj['hb_preview'] = 1
        self._slab = obj
        self._note = "Move over cabinets or a closet to place the top"
        hb_placement.draw_header_text(context, self._note)
        context.window.cursor_set('CROSSHAIR')
        self.add_placement_dim_handler(context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    # ---- On a bare wall ----------------------------------------------------

    def blocks_placement(self, obj):
        # Other tops are met by _wall_gap: they have no height or width
        # of the kind the gap search reads.
        return (not types_closets.is_slab_countertop(obj)
                and super().blocks_placement(obj))

    def get_placed_object(self):
        return self._slab

    def get_placed_object_width(self):
        return self._slab.hb_closet_slab.width

    def _wall_side_cabinet(self, wall_obj, x, thickness):
        """The base cabinet standing under x on this side of the wall, or
        None: the wall over a run means that run."""
        level, _depth = types_closets.slab_wall_level()
        for child in wall_obj.children:
            if (not child.get('IS_FRAMELESS_CABINET_CAGE')
                    or child.get('IS_CORNER_CABINET')
                    or (child.location.y < thickness / 2.0)
                    != self.place_on_front):
                continue
            dims = types_closets._cage_dims(child)
            if (dims is None or child.location.z > units.inch(6.0)
                    or abs(child.location.z + dims[2] - level)
                    > units.inch(6.0)):
                continue
            x0 = child.location.x - (0.0 if self.place_on_front
                                     else dims[0])
            if x0 <= x <= x0 + dims[0]:
                return child
        return None

    def _wall_gap(self, wall_obj, x, thickness, z0, z1, tops=True):
        """(start, end) of the space along the wall around x, clear of
        what stands between these heights and of other tops."""
        _level, depth = types_closets.slab_wall_level()
        lo, hi, _snap = self.find_placement_gap_by_side(
            wall_obj, x, 0.0, self.place_on_front, thickness,
            object_z_start=z0, object_height=z1 - z0, object_depth=depth)
        if lo is None:
            return None
        for child in wall_obj.children if tops else ():
            if (not types_closets.is_slab_countertop(child)
                    or (child.location.y < thickness / 2.0)
                    != self.place_on_front):
                continue
            long = hb_types.GeoNodeCutpart(child).get_input('Length')
            c0 = child.location.x - (0.0 if self.place_on_front else long)
            if c0 + long / 2.0 <= x:
                lo = max(lo, c0 + long)
            else:
                hi = min(hi, c0)
        return lo, hi

    def _find_wall(self):
        """The bare wall under the cursor, its side and where along it.
        True when the top goes on it."""
        wall_obj = self.hit_object
        if (not self.snap_to_wall or wall_obj is None
                or not wall_obj.get('IS_WALL_BP')
                or self.hit_location is None):
            return False
        wall = hb_types.GeoNodeWall(wall_obj)
        if not wall.has_modifier():
            return False
        thickness = wall.get_input('Thickness')
        local = (wall_obj.matrix_world.inverted()
                 @ Vector(self.hit_location))
        front = local.y < thickness / 2.0
        if wall_obj != self.selected_wall or front != self.place_on_front:
            self._width = self._left = self._right = None
        self.selected_wall = wall_obj
        self.place_on_front = front
        self.wall_length = wall.get_input('Length')
        self._cursor_x = min(max(local.x, 0.0), self.wall_length)
        return True

    def _pose_on_wall(self, context):
        """Size and stand the top on the wall it is over, from the space
        there and what has been typed."""
        wall_obj = self.selected_wall
        wall = hb_types.GeoNodeWall(wall_obj)
        thickness = wall.get_input('Thickness')
        level, _depth = types_closets.slab_wall_level()
        # Anything from the floor up to the top is in its way.
        high = level + units.inch(1.0)
        gap = self._wall_gap(wall_obj, self._cursor_x, thickness, 0.0, high)
        # A corner taken up by the next wall's cabinets: the space beside
        # it, when there is one close by.
        for step in (8.0, -8.0, 16.0, -16.0, 24.0, -24.0):
            if gap is None or gap[1] - gap[0] >= units.inch(1.0):
                break
            x = self._cursor_x + units.inch(step)
            if (0.0 < x < self.wall_length and self._wall_side_cabinet(
                    wall_obj, x, thickness) is None):
                gap = self._wall_gap(wall_obj, x, thickness, 0.0, high)
        if gap is None or gap[1] - gap[0] < units.inch(1.0):
            return False
        lo, hi = gap
        self._gap = gap
        start = lo + (self._left or 0.0)
        end = hi - (self._right or 0.0)
        width = self._width if self._width else end - start
        width = max(width, units.inch(1.0))
        if self._left is not None or not self._width:
            x = start
        elif self._right is not None:
            x = end - width
        else:
            x = self._cursor_x - width / 2.0
            if abs(x + width / 2.0 - (lo + hi) / 2.0) < units.inch(4.0):
                x = (lo + hi - width) / 2.0
            elif x - lo < units.inch(4.0):
                x = lo
            elif hi - (x + width) < units.inch(4.0):
                x = hi - width
            else:
                x = hb_snap.snap_value_to_grid(x)
        self.placement_x = x
        # An end meets something only if that rises past the top: a wall
        # or a tall cabinet, not a base cabinet or a range beside it.
        over = self._wall_gap(wall_obj, x + width / 2.0, thickness,
                              high + units.inch(2.0), high + units.inch(3.0),
                              tops=False)
        tol = units.inch(1.0 / 16.0)
        opens = []
        for pos, stop, at_end, side in (
                (x, over[0], x < tol, 'left'),
                (x + width, over[1], x + width > self.wall_length - tol,
                 'right')):
            met = abs(pos - stop) < tol
            if met and at_end:
                met = self._wall_end_is_inside_corner(
                    wall, side, self.place_on_front)
            opens.append(not met)
        if not self.place_on_front:
            opens.reverse()
        types_closets.set_slab_on_wall(self._slab, wall_obj, x, width,
                                       thickness, self.place_on_front,
                                       *opens)
        self._wall_dims(context, thickness)
        self._note = "Countertop on the wall  -  Width: %s  -  %s" % (
            types_closets._in_str(width),
            "type a width, or an arrow key for a left / right offset")
        if self.placement_state == hb_placement.PlacementState.TYPING:
            left, right = (hb_placement.TypingTarget.OFFSET_X,
                           hb_placement.TypingTarget.OFFSET_RIGHT)
            if not self.place_on_front:
                left, right = right, left
            self._note = "%s: %s" % (
                {left: "Left offset", right: "Right offset"}.get(
                    self.typing_target, "Width"), self.typed_value)
        return True

    def _wall_dims(self, context, thickness):
        """The width and the offsets to either side, over the top."""
        wm = self.selected_wall.matrix_world
        level, _depth = types_closets.slab_wall_level()
        y = (-units.inch(2.0) if self.place_on_front
             else thickness + units.inch(2.0))
        x0 = self.placement_x
        x1 = x0 + self._slab.hb_closet_slab.width
        specs = []
        for a, b, up in ((x0, x1, 8.0), (self._gap[0], x0, 12.0),
                         (x1, self._gap[1], 12.0)):
            if b - a < units.inch(0.5):
                continue
            z = level + units.inch(up)
            specs.append(hb_placement.PlacementDimSpec(
                wm @ Vector((a, y, z)), wm @ Vector((b, y, z)),
                units.unit_to_string(context.scene.unit_settings, b - a)))
        self._placement_dim_specs = specs

    def _take_typed(self):
        value = self.parse_typed_distance()
        if value is None or value < 0.0:
            return
        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            self._left = value
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            self._right = value
        elif value > 0.0:
            self._width = value

    def on_typed_value_changed(self):
        self._take_typed()
        self._pose_on_wall(bpy.context)

    def apply_typed_value(self):
        self._take_typed()
        self.stop_typing()
        self._pose_on_wall(bpy.context)

    def _parts(self):
        obj = self._slab
        return [obj] + list(obj.children) if obj is not None else []

    def _snap(self, context, event):
        """Raycast with the carried top hidden, so it never hits
        itself."""
        hidden = []
        for o in self._parts():
            if not o.hide_get():
                o.hide_set(True)
                hidden.append(o)
        try:
            self.update_snap(context, event)
        finally:
            for o in hidden:
                o.hide_set(False)

    def _follow(self, context, event):
        self._snap(context, event)
        obj = self._slab
        on_wall = self._find_wall()
        if on_wall:
            thickness = hb_types.GeoNodeWall(
                self.selected_wall).get_input('Thickness')
            over = self._wall_side_cabinet(self.selected_wall,
                                           self._cursor_x, thickness)
            if over is not None:
                self.hit_object = over
            elif self._pose_on_wall(context):
                return
        self.selected_wall = None
        self._placement_dim_specs = []
        target = types_closets.slab_target(self.hit_object)
        if target is not None:
            target = types_closets.seed_slab_from_options(
                obj, self.hit_object, target)
            types_closets.set_slab_on(obj, target)
            sp = obj.hb_closet_slab
            self._note = "Slab Countertop on %s  -  %s x %s" % (
                target[3],
                types_closets._in_str(sp.width + sp.overhang_left
                                      + sp.overhang_right),
                types_closets._in_str(sp.depth + sp.overhang_front))
        elif self.hit_location is not None:
            ends = [key for prop in (types_closets.PROP_SLAB_WALL_END,
                                     types_closets.PROP_SLAB_RUN_END)
                    for key in (prop + 'left', prop + 'right') if key in obj]
            if ends:
                types_closets.release_slab_wall_ends(obj)
                types_closets.release_slab_run_ends(obj)
                types_closets.layout_slab_countertop(obj)
            obj.matrix_world = Matrix.Translation(self.hit_location)
            obj[types_closets.PROP_SLAB_LEFT_SHIFT] = 0.0
            self._note = ("Slab Countertop on its own  -  move over "
                          "cabinets or a closet to set it on them")
        else:
            self._note = "Move over cabinets or a closet to place the top"

    def _end(self, context):
        self.remove_placement_dim_handler()
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')

    def _drop(self):
        if self._slab is not None:
            try:
                types_closets._remove_part_tree(self._slab)
            except ReferenceError:
                pass
        self._slab = None

    def cancel(self, context):
        self._drop()
        self._end(context)

    def modal(self, context, event):
        if context.area is not None:
            context.area.tag_redraw()
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE',
                          'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        typing = (self.placement_state
                  == hb_placement.PlacementState.TYPING)
        if event.type == 'MOUSEMOVE':
            # Held still while a size is typed.
            if not typing:
                self._follow(context, event)
                hb_placement.draw_header_text(context, self._note)
            return {'RUNNING_MODAL'}
        if (self.selected_wall is not None and event.type != 'H'
                and self.handle_typing_event(event)):
            self._pose_on_wall(context)
            hb_placement.draw_header_text(context, self._note)
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._drop()
            self._end(context)
            return {'CANCELLED'}
        enter = (event.type in {'RET', 'NUMPAD_ENTER'}
                 and self.selected_wall is not None)
        if ((event.type == 'LEFTMOUSE' or enter)
                and event.value == 'PRESS'):
            if typing:
                self.apply_typed_value()
            elif not enter:
                self._follow(context, event)
            if self.hit_location is None:
                self.report({'WARNING'}, "Move over the room to place it")
                return {'RUNNING_MODAL'}
            obj = self._slab
            self._slab = None
            if 'hb_preview' in obj:
                del obj['hb_preview']
            wall = types_closets.slab_wall(self.hit_object)
            if wall is not None:
                world = obj.matrix_world.copy()
                obj.parent = wall
                obj.matrix_world = world
                # Against a wall its back edge is not banded.
                materials_closets.apply_to_part(obj)
            # Down now: open it over the sinks and cooktops it covers.
            types_closets.layout_slab_countertop(obj)
            slab_joints.sync(context.scene)
            types_closets.joint_long_slab(obj, context.scene)
            for other in context.selected_objects:
                other.select_set(False)
            obj.select_set(True)
            context.view_layer.objects.active = obj
            self._end(context)
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


class hb_closets_OT_slab_countertop_prompts(bpy.types.Operator):
    """Size, overhangs, finished ends and backsplash of a slab
    countertop. Changes show as they are made"""
    bl_idname = "hb_closets.slab_countertop_prompts"
    bl_label = "Countertop Properties"
    bl_options = {'UNDO'}

    target_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return _slab_of(context.active_object) is not None

    def invoke(self, context, event):
        self.target_name = _slab_of(context.active_object).name
        return context.window_manager.invoke_props_dialog(
            self, width=340, confirm_text="Done")

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        obj = bpy.data.objects.get(self.target_name)
        layout = self.layout
        if obj is None:
            layout.label(text="This countertop is gone")
            return
        sp = obj.hb_closet_slab
        unit_settings = context.scene.unit_settings
        box = layout.box()
        if obj.get(types_closets.PROP_SLAB_SEEDED):
            box.prop(sp, 'construction')
            if sp.construction == 'BUILT_UP':
                box.prop(sp, 'laminate_edge')
                col = box.column(align=True)
                for attr, label in types_closets.SLAB_BUILDUP_FIELDS:
                    col.prop(sp, attr, text=label)
            box.prop(sp, 'thickness')
            if slab_corners.can_round(obj):
                box.prop(sp, 'corner_radius')
        row = box.row(align=True)
        row.prop(sp, 'width')
        row.prop(sp, 'depth')
        cut = hb_types.GeoNodeCutpart(obj)
        row = box.row()
        row.label(text="Length: " + units.unit_to_string(
            unit_settings, cut.get_input('Length')))
        row.label(text="Depth: " + units.unit_to_string(
            unit_settings, cut.get_input('Width')))
        if not obj.get(types_closets.PROP_SLAB_SEEDED):
            row.label(text="Thickness: " + units.unit_to_string(
                unit_settings, cut.get_input('Thickness')))
        box.label(text="Overhang:")
        row = box.row(align=True)
        row.prop(sp, 'overhang_left', text="Left")
        row.prop(sp, 'overhang_right', text="Right")
        row.prop(sp, 'overhang_front', text="Front")
        row = box.row(align=True)
        row.label(text="Finished End:")
        row.prop(sp, 'left_finished_end', text="Left")
        row.prop(sp, 'right_finished_end', text="Right")
        if obj.get(types_closets.PROP_SLAB_SEEDED):
            box.prop(sp, 'draw_bolts')
        box = layout.box()
        box.prop(sp, 'include_backsplash', text="Backsplash")
        row = box.row()
        row.enabled = sp.include_backsplash
        row.prop(sp, 'backsplash_height', text="Height")
        box = layout.box()
        box.label(text="Edge Banding:")
        col = box.column(align=True)
        for attr, label in (('edge_front', "Front"), ('edge_back', "Back"),
                            ('edge_left', "Left"), ('edge_right', "Right")):
            col.prop(sp, attr, text=label)
        if sp.include_backsplash:
            col = box.column(align=True)
            for attr, label in (('edge_splash_top', "Backsplash Top"),
                                ('edge_splash_bottom', "Backsplash Bottom"),
                                ('edge_splash_left', "Backsplash Left"),
                                ('edge_splash_right', "Backsplash Right")):
                col.prop(sp, attr, text=label)
            if not (sp.left_finished_end and sp.right_finished_end):
                col = box.column(align=True)
                col.prop(sp, 'edge_side_splash_top', text="Side Splash Top")
                col.prop(sp, 'edge_side_splash_front',
                         text="Side Splash Front")
        props = context.scene.hb_closets
        layout.label(
            text="Material: %s (room Countertops option)" % (
                "closet material"
                if props.use_closet_material_for_countertops
                else props.closet_countertop_material), icon='MATERIAL')


class hb_closets_OT_slab_field_joint(bpy.types.Operator):
    """Cut this countertop in two with a field joint, drawn up with draw
    bolts. Each piece is then a countertop of its own"""
    bl_idname = "hb_closets.slab_field_joint"
    bl_label = "Add Field Joint"
    bl_options = {'REGISTER', 'UNDO'}

    position: bpy.props.FloatProperty(
        name="From Left",
        description="Distance from the countertop's left end to the joint",
        min=0.0, unit='LENGTH', precision=4)  # type: ignore

    @classmethod
    def poll(cls, context):
        slab = _slab_of(context.active_object)
        return (slab is not None
                and bool(slab.get(types_closets.PROP_SLAB_SEEDED)))

    def invoke(self, context, event):
        slab = _slab_of(context.active_object)
        low, high = slab_joints.joint_range(slab)
        if high <= low:
            self.report({'WARNING'},
                        "This countertop is too short for a field joint")
            return {'CANCELLED'}
        length = hb_types.GeoNodeCutpart(slab).get_input('Length')
        self.position = min(max(length / 2.0, low), high)
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        slab = _slab_of(context.active_object)
        layout = self.layout
        if slab is None:
            return
        unit_settings = context.scene.unit_settings
        length = hb_types.GeoNodeCutpart(slab).get_input('Length')
        layout.label(text="Top length: " + units.unit_to_string(
            unit_settings, length))
        layout.prop(self, 'position')
        layout.label(text="Pieces: %s and %s" % (
            units.unit_to_string(unit_settings, self.position),
            units.unit_to_string(unit_settings,
                                 max(length - self.position, 0.0))))
        blocked = slab_joints.blocked_at(slab, self.position, context.scene)
        if blocked:
            layout.label(text=blocked, icon='ERROR')

    def execute(self, context):
        slab = _slab_of(context.active_object)
        blocked = slab_joints.blocked_at(slab, self.position, context.scene)
        if blocked:
            self.report({'WARNING'}, blocked)
            return {'CANCELLED'}
        if slab_joints.split(slab, self.position, context.scene) is None:
            self.report({'WARNING'},
                        "The joint has to fall within the countertop")
            return {'CANCELLED'}
        return {'FINISHED'}


class hb_closets_OT_delete_slab_countertop(bpy.types.Operator):
    """Delete this countertop and its splashes"""
    bl_idname = "hb_closets.delete_slab_countertop"
    bl_label = "Delete Product"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return _slab_of(context.active_object) is not None

    def execute(self, context):
        types_closets._remove_part_tree(_slab_of(context.active_object))
        # A countertop it was joined to gets its end back.
        slab_joints.sync(context.scene)
        return {'FINISHED'}


class hb_closets_OT_bay_countertop_prompts(bpy.types.Operator):
    """Overhangs, finished ends and backsplash of a countertop placed
    over some of a run's bays. Changes show as they are made"""
    bl_idname = "hb_closets.bay_countertop_prompts"
    bl_label = "Countertop Properties"
    bl_options = {'UNDO'}

    target_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.bay_countertop_entry(
            context.active_object)[1] is not None

    def _entry(self):
        obj = bpy.data.objects.get(self.target_name)
        return types_closets.bay_countertop_entry(obj)

    def invoke(self, context, event):
        self.target_name = context.active_object.name
        return context.window_manager.invoke_props_dialog(
            self, width=340, confirm_text="Done")

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        root, entry = self._entry()
        layout = self.layout
        if entry is None:
            layout.label(text="This countertop is gone")
            return
        unit_settings = context.scene.unit_settings
        top = None
        for c in root.children:
            if (c.get(types_closets.PROP_BAY_CTOP) == entry.uid
                    and c.get(types_closets.PROP_BAY_CTOP_SLOT) == 'TOP'):
                top = c
        box = layout.box()
        if top is not None:
            cut = hb_types.GeoNodeCutpart(top)
            row = box.row()
            row.label(text="Length: " + units.unit_to_string(
                unit_settings, cut.get_input('Length')))
            row.label(text="Depth: " + units.unit_to_string(
                unit_settings, cut.get_input('Width')))
        box.label(text="Overhang:")
        row = box.row(align=True)
        row.prop(entry, 'overhang_left', text="Left")
        row.prop(entry, 'overhang_right', text="Right")
        row.prop(entry, 'overhang_front', text="Front")
        row = box.row(align=True)
        row.label(text="Finished End:")
        row.prop(entry, 'left_finished_end', text="Left")
        row.prop(entry, 'right_finished_end', text="Right")
        box = layout.box()
        box.prop(entry, 'include_backsplash', text="Backsplash")
        row = box.row()
        row.enabled = entry.include_backsplash
        row.prop(entry, 'backsplash_height', text="Splash Height")
        layout.label(text="Thickness follows the run's countertop",
                     icon='INFO')


class hb_closets_OT_delete_bay_countertop(bpy.types.Operator):
    """Take this countertop (and its backsplashes) off the bays"""
    bl_idname = "hb_closets.delete_bay_countertop"
    bl_label = "Delete Countertop"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return types_closets.bay_countertop_entry(
            context.active_object)[1] is not None

    def execute(self, context):
        root, entry = types_closets.bay_countertop_entry(
            context.active_object)
        if entry is None:
            return {'CANCELLED'}
        types_closets.remove_bay_countertop(root, entry.uid)
        return {'FINISHED'}


class hb_closets_OT_delete_bay_cleat(bpy.types.Operator):
    """Take this support cleat out from under its bays"""
    bl_idname = "hb_closets.delete_bay_cleat"
    bl_label = "Delete Support Cleat"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.parent is not None
                and obj.get(types_closets.PROP_BAY_CLEAT) is not None)

    def execute(self, context):
        obj = context.active_object
        types_closets.remove_bay_cleat(
            obj.parent, obj.get(types_closets.PROP_BAY_CLEAT))
        return {'FINISHED'}


def _bay_cleat_entry(obj):
    """(root, entry) for a support cleat dropped under some bays, else
    (None, None)."""
    uid = obj.get(types_closets.PROP_BAY_CLEAT) if obj is not None \
        else None
    root = obj.parent if uid is not None else None
    if root is None or not hasattr(root, 'hb_closet_starter'):
        return None, None
    for entry in root.hb_closet_starter.bay_cleats:
        if entry.uid == uid:
            return root, entry
    return None, None


def _bay_cleat_full_length(root, entry):
    """The span a support cleat entry is laid out over, end partition
    to end partition, or 0.0 when its bays cannot be found."""
    bays = _starter_bays(root)
    index = {b.name: i for i, b in enumerate(bays)}
    i, j = index.get(entry.first_bay), index.get(entry.last_bay)
    if i is None or j is None:
        return 0.0
    layout = types_closets.solve_starter_layout(root)
    pt = types_closets.run_sizes(root).panel_thickness
    return float(types_closets.bottom_cleat_span(
        layout, min(i, j), max(i, j), pt)[1])


class hb_closets_OT_bay_cleat_prompts(bpy.types.Operator):
    """Size and place a support cleat dropped under hanging bays: how
    long and wide it is cut, and where it stands (as in the reference version)"""
    bl_idname = "hb_closets.bay_cleat_prompts"
    bl_label = "Cleat Properties"
    bl_options = {'UNDO'}

    full_length: bpy.props.BoolProperty(
        name="Full Length",
        description="Run it end partition to end partition under its "
                    "bays, following them when they change",
        default=True)  # type: ignore
    length: bpy.props.FloatProperty(
        name="Length", min=0.0, unit='LENGTH', precision=4)  # type: ignore
    width: bpy.props.FloatProperty(
        name="Width", min=0.0, unit='LENGTH', precision=4)  # type: ignore
    z_offset: bpy.props.FloatProperty(
        name="Vertical Location",
        description="How far the cleat is raised (negative: dropped) "
                    "from the underside of the bottom shelf",
        unit='LENGTH', precision=4)  # type: ignore
    x_offset: bpy.props.FloatProperty(
        name="Horizontal Location", min=0.0, unit='LENGTH', precision=4,
        description="How far in from the left end of its span it "
                    "starts")  # type: ignore

    @classmethod
    def poll(cls, context):
        return _bay_cleat_entry(context.active_object)[1] is not None

    def invoke(self, context, event):
        root, entry = _bay_cleat_entry(context.active_object)
        full = _bay_cleat_full_length(root, entry)
        self.full_length = float(entry.length) <= 0.0
        self.x_offset = float(entry.x_offset)
        self.length = (float(entry.length) if entry.length > 0.0
                       else max(full - self.x_offset, 0.0))
        self.width = (float(entry.width) if entry.width > 0.0
                      else const.CLEAT_WIDTH)
        self.z_offset = float(entry.z_offset)
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        col = self.layout.column(align=True)
        col.prop(self, 'full_length')
        sub = col.column(align=True)
        sub.enabled = not self.full_length
        sub.prop(self, 'length')
        sub.prop(self, 'x_offset')
        col = self.layout.column(align=True)
        col.prop(self, 'width')
        col.prop(self, 'z_offset')

    def execute(self, context):
        root, entry = _bay_cleat_entry(context.active_object)
        if entry is None:
            return {'CANCELLED'}
        full = _bay_cleat_full_length(root, entry)
        if self.full_length or (full > 0.0
                                and self.x_offset <= 1e-6
                                and self.length >= full - 1e-5):
            entry.length = 0.0
            entry.x_offset = 0.0
        else:
            entry.length = float(self.length)
            entry.x_offset = float(self.x_offset)
        entry.width = (0.0 if abs(self.width - const.CLEAT_WIDTH) < 1e-6
                       else float(self.width))
        entry.z_offset = float(self.z_offset)
        types_closets.recalculate_closet_starter(root)
        return {'FINISHED'}


class hb_closets_OT_continuous_top_prompts(bpy.types.Operator):
    """Set how deep the active continuous top is and how far it runs
    past each end of what it caps. The length is what those come to,
    so it is shown rather than typed."""
    bl_idname = "hb_closets.continuous_top_prompts"
    bl_label = "Continuous Top Properties"
    bl_options = {'UNDO'}

    top_depth: bpy.props.FloatProperty(
        name="Depth",
        description="How far the top reaches out from the wall",
        unit='LENGTH', precision=4)  # type: ignore
    left_offset: bpy.props.FloatProperty(
        name="Left Offset",
        description="How far the top runs past the left end of what "
                    "it caps",
        unit='LENGTH', precision=4)  # type: ignore
    right_offset: bpy.props.FloatProperty(
        name="Right Offset",
        description="How far the top runs past the right end of what "
                    "it caps",
        unit='LENGTH', precision=4)  # type: ignore
    # Where the top started, so dragging an offset back and forth
    # measures from the same place each time instead of piling up.
    base_length: bpy.props.FloatProperty(
        options={'HIDDEN'}, unit='LENGTH')  # type: ignore
    base_x: bpy.props.FloatProperty(
        options={'HIDDEN'}, unit='LENGTH')  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.get('hb_part_role')
                == types_closets.PART_ROLE_CONTINUOUS_TOP)

    def _apply(self, obj):
        part = hb_types.GeoNodeCutpart(obj)
        base = float(self.base_length)
        if base <= 0.0:
            base = float(part.get_input('Length'))
            self.base_length = base
            self.base_x = float(obj.location.x)
        part.set_input('Length', base + float(self.left_offset)
                       + float(self.right_offset))
        depth = float(self.top_depth)
        if depth > 0.0:
            part.set_input('Width', depth)
        obj.location.x = float(self.base_x) - float(self.left_offset)

    def invoke(self, context, event):
        obj = context.active_object
        part = hb_types.GeoNodeCutpart(obj)
        self.base_length = float(part.get_input('Length'))
        self.base_x = float(obj.location.x)
        self.top_depth = float(part.get_input('Width'))
        self.left_offset = 0.0
        self.right_offset = 0.0
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=300)

    def check(self, context):
        obj = context.active_object
        if obj is not None:
            self._apply(obj)
        return True

    def execute(self, context):
        obj = context.active_object
        if obj is None:
            return {'CANCELLED'}
        self._apply(obj)
        return {'FINISHED'}

    def draw(self, context):
        obj = context.active_object
        layout = self.layout
        unit_settings = context.scene.unit_settings
        length = 0.0
        if obj is not None:
            try:
                length = hb_types.GeoNodeCutpart(obj).get_input('Length')
            except Exception:
                length = 0.0
        box = layout.box()
        box.label(text="Continuous Top", icon='MESH_PLANE')
        # The length is what the offsets come to, so it reads back
        # rather than being typed.
        row = box.row(align=True)
        row.label(text="Length:")
        row.label(text=units.unit_to_string(unit_settings, length))
        col = box.column(align=True)
        col.prop(self, 'top_depth', text="Depth")
        col.prop(self, 'left_offset', text="Left Offset")
        col.prop(self, 'right_offset', text="Right Offset")


class hb_closets_OT_front_pull(bpy.types.Operator):
    """Give the selected fronts a pull of their own, or hand them back
    to the room. The room sets one pull for doors and one for drawers;
    this is for the fronts that differ - a longer pull on the wide
    drawers, say."""
    bl_idname = "hb_closets.front_pull"
    bl_label = "Pull for Selected Fronts"
    bl_options = {'UNDO'}

    def _items(self, context):
        from .. import pulls_closets
        return pulls_closets.front_pull_enum_items(self, context)

    pull: bpy.props.EnumProperty(
        name="Pull", items=_items)  # type: ignore

    FRONT_ROLES = frozenset((types_closets.PART_ROLE_DOOR,
                             types_closets.PART_ROLE_DRAWER_FRONT))

    @classmethod
    def _fronts(cls, context):
        """Selected fronts; a selected pull stands for its front."""
        objs = list(context.selected_objects)
        if context.active_object is not None:
            objs.append(context.active_object)
        fronts = []
        for obj in objs:
            if obj.get('IS_CABINET_PULL') and obj.parent is not None:
                obj = obj.parent
            if (obj.get('hb_part_role') in cls.FRONT_ROLES
                    and obj not in fronts):
                fronts.append(obj)
        return fronts

    @classmethod
    def poll(cls, context):
        if not cls._fronts(context):
            cls.poll_message_set("Select doors or drawer fronts")
            return False
        return True

    def invoke(self, context, event):
        stored = (context.active_object.get(types_closets.PROP_FRONT_PULL)
                  if context.active_object is not None else None)
        try:
            self.pull = stored or 'FOLLOW'
        except TypeError:
            self.pull = 'FOLLOW'
        return context.window_manager.invoke_props_dialog(self,
                                                          width=300)

    def draw(self, context):
        n = len(self._fronts(context))
        self.layout.label(text="%d front%s selected"
                          % (n, "" if n == 1 else "s"))
        self.layout.prop(self, 'pull')

    def execute(self, context):
        roots = []
        for front in self._fronts(context):
            if self.pull == 'FOLLOW':
                if types_closets.PROP_FRONT_PULL in front:
                    del front[types_closets.PROP_FRONT_PULL]
            else:
                front[types_closets.PROP_FRONT_PULL] = self.pull
            root = types_closets.find_starter_root(front)
            if root is not None and root not in roots:
                roots.append(root)
        for root in roots:
            types_closets.recalculate_closet_starter(root)
            _apply_finish(root)
        _redraw_viewports(context)
        return {'FINISHED'}


class hb_closets_OT_set_pull_location(bpy.types.Operator):
    """Say where the pulls sit on the selected doors: left to the door's
    place in the run, or held to the top, middle or bottom of the door.
    It is the opening's setting (the bay's, for doors across a whole
    bay), so a pair of doors moves together; the figures themselves are
    in Opening Properties"""
    bl_idname = "hb_closets.set_pull_location"
    bl_label = "Pull Location"
    bl_options = {'UNDO'}

    location: bpy.props.EnumProperty(
        name="Location", items=const.DOOR_PULL_LOCATION_ITEMS,
        default='AUTO')  # type: ignore

    @classmethod
    def _doors(cls, context):
        return [f for f in hb_closets_OT_front_pull._fronts(context)
                if f.get('hb_part_role') == types_closets.PART_ROLE_DOOR]

    @classmethod
    def poll(cls, context):
        if not cls._doors(context):
            cls.poll_message_set("Select doors")
            return False
        return True

    def execute(self, context):
        roots = []
        openings = []
        skipped = 0
        for door in self._doors(context):
            opening = types_closets._own_opening(door)
            if opening is not None:
                holder, props = opening, opening.hb_closet_opening
            elif (door.get('hb_bay_door') and door.parent is not None
                    and door.parent.get(types_closets.TAG_BAY_CAGE)):
                # A door across the whole bay is the bay's.
                holder, props = door.parent, door.parent.hb_closet_bay
            else:
                skipped += 1
                continue
            if holder not in openings:
                openings.append(holder)
                if props.door_pull_location != self.location:
                    props.door_pull_location = self.location
            root = types_closets.find_starter_root(door)
            if root is not None and root not in roots:
                roots.append(root)
        if not openings:
            self.report({'WARNING'}, "No door here takes a pull location")
            return {'CANCELLED'}
        for root in roots:
            types_closets.recalculate_closet_starter(root)
            _apply_finish(root)
        _redraw_viewports(context)
        label = next(l for i, l, _d in const.DOOR_PULL_LOCATION_ITEMS
                     if i == self.location)
        msg = "%d opening(s): pulls at %s" % (len(openings), label.lower())
        if skipped:
            msg += "; %d door(s) skipped" % skipped
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class hb_closets_OT_front_style(bpy.types.Operator):
    """Give the selected fronts a style of their own, or hand them back
    to the room.

    Nearly every job is one style throughout, which is why the style
    is a room setting. This is for the job that is not: a run of
    slab drawers under shaker doors, say. A front handed back follows
    the room again, so changing the room still changes it."""
    bl_idname = "hb_closets.front_style"
    bl_label = "Front Style"
    bl_options = {'UNDO'}

    def _items(self, context):
        from .. import fronts_closets
        items = [('FOLLOW', "Follow The Room",
                  "Take whatever style the room is set to")]
        items += [(k, label, desc or label)
                  for k, label, desc in fronts_closets.FRONT_STYLES]
        return _held('front_style', items)

    style: bpy.props.EnumProperty(
        name="Style", items=_items)  # type: ignore

    def _panel_items(self, context):
        from .. import materials_closets
        items = [('FOLLOW', "Follow The Room",
                  "Take whatever panel the room is set to")]
        items += [(k, label, desc or label)
                  for k, label, desc in materials_closets.PANEL_TYPES]
        return _held('front_panel', items)

    panel: bpy.props.EnumProperty(
        name="Panel", items=_panel_items)  # type: ignore

    FRONT_ROLES = frozenset((types_closets.PART_ROLE_DOOR,
                             types_closets.PART_ROLE_DRAWER_FRONT))

    @classmethod
    def _fronts(cls, context):
        """Selected doors / drawer fronts, active first; a selected pull
        stands for its front."""
        objs = []
        if context.active_object is not None:
            objs.append(context.active_object)
        objs += list(context.selected_objects)
        fronts = []
        for obj in objs:
            if obj.get('IS_CABINET_PULL') and obj.parent is not None:
                obj = obj.parent
            if (obj.get('hb_part_role') in cls.FRONT_ROLES
                    and obj not in fronts):
                fronts.append(obj)
        return fronts

    @classmethod
    def poll(cls, context):
        if not cls._fronts(context):
            cls.poll_message_set("Select doors or drawer fronts")
            return False
        return True

    def invoke(self, context, event):
        obj = self._fronts(context)[0]
        stored = obj.get(types_closets.PROP_FRONT_STYLE) or 'FOLLOW'
        try:
            self.style = stored
        except TypeError:
            self.style = 'FOLLOW'
        stored = obj.get(types_closets.PROP_FRONT_PANEL) or 'FOLLOW'
        try:
            self.panel = stored
        except TypeError:
            self.panel = 'FOLLOW'
        return context.window_manager.invoke_props_dialog(self,
                                                          width=260)

    def _has_door(self, context):
        return any(f.get('hb_part_role') == types_closets.PART_ROLE_DOOR
                   for f in self._fronts(context))

    def draw(self, context):
        n = len(self._fronts(context))
        if n > 1:
            self.layout.label(text="%d fronts selected" % n)
        self.layout.prop(self, 'style')
        # Drawer fronts always keep a wood panel; only doors choose.
        if self._has_door(context):
            row = self.layout.row()
            row.enabled = self.style != 'SLAB'
            row.prop(self, 'panel')

    def execute(self, context):
        roots = []
        for obj in self._fronts(context):
            # Set here, the style is the person's own, not one a room
            # change held the front at.
            from .. import fronts_closets
            if fronts_closets.PROP_STYLE_HELD_BY_ROOM in obj:
                del obj[fronts_closets.PROP_STYLE_HELD_BY_ROOM]
            if self.style == 'FOLLOW':
                if types_closets.PROP_FRONT_STYLE in obj:
                    del obj[types_closets.PROP_FRONT_STYLE]
            else:
                obj[types_closets.PROP_FRONT_STYLE] = self.style
            if obj.get('hb_part_role') == types_closets.PART_ROLE_DOOR:
                if self.panel == 'FOLLOW':
                    if types_closets.PROP_FRONT_PANEL in obj:
                        del obj[types_closets.PROP_FRONT_PANEL]
                else:
                    obj[types_closets.PROP_FRONT_PANEL] = self.panel
            root = types_closets.find_starter_root(obj)
            if root is not None and root not in roots:
                roots.append(root)
        for root in roots:
            types_closets.recalculate_closet_starter(root)
            _apply_finish(root)
        _redraw_viewports(context)
        return {'FINISHED'}


class hb_closets_OT_lock_l_shelf(bpy.types.Operator):
    """Hold a corner shelf in place, or let it move again.

    A locked shelf and an adjustable one are the same board cut the
    same way - what differs is how it is held: pins in routed notches,
    or cams into the wings. So this is a flag rather than a different
    part, which is how the prior library had it."""
    bl_idname = "hb_closets.lock_l_shelf"
    bl_label = "Fix Corner Shelf"
    bl_options = {'UNDO'}

    lock: bpy.props.BoolProperty(name="Lock", default=True)  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None or obj.get('hb_l_index') is None:
            return False
        if obj.get('hb_l_carcass'):
            cls.poll_message_set(
                "The top and bottom hold the unit together")
            return False
        return obj.get('hb_part_role') in (
            types_closets.PART_ROLE_FIXED_SHELF,
            types_closets.PART_ROLE_ADJ_SHELF)

    def execute(self, context):
        obj = context.active_object
        root = types_closets.find_starter_root(obj)
        if root is None:
            return {'CANCELLED'}
        seg = int(obj.get(types_closets.PROP_L_SEG, 0))
        cages = types_closets.corner_openings(root)
        cfg = types_closets.corner_opening_cfg(
            root, cages[seg] if seg < len(cages) else None)
        if cfg.l_interior not in ('ADJ',):
            self.report({'INFO'},
                        "These shelves are all locked already")
            return {'CANCELLED'}
        obj[types_closets.PROP_L_LOCKED] = bool(self.lock)
        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _redraw_viewports(context)
        self.report({'INFO'}, "Shelf fixed" if self.lock
                    else "Shelf made adjustable")
        return {'FINISHED'}


def _opening_at_height(bay, side, z):
    """The opening cage whose segment covers bay-interior height z on
    one side of a bay, leftmost column first. None where nothing does -
    a height above the bay, say."""
    best = None
    for c in bay.children:
        if not c.get(types_closets.TAG_OPENING_CAGE):
            continue
        if c.get(types_closets.PROP_OPENING_SIDE, 'FRONT') != side:
            continue
        bottom = float(c.get('hb_seg_bottom', 0.0))
        try:
            height = float(hb_types.GeoNodeCage(c).get_input('Dim Z'))
        except Exception:
            height = 0.0
        if bottom - 1e-6 <= z <= bottom + height + 1e-6:
            left = float(c.get('hb_seg_left', 0.0))
            if best is None or left < best[0]:
                best = (left, c)
    return best[1] if best is not None else None


class hb_closets_OT_lock_shelf(bpy.types.Operator):
    """Fix an adjustable shelf where it stands, or put a fixed shelf
    back on clips - the prior library's Lock Shelf / Unlock Shelf.

    Locking replaces the clip shelf with a fixed shelf at the same
    height, which splits the opening there the way a fixed shelf
    always does; unlocking removes the fixed shelf - the openings it
    stood between merge, keeping their contents - and stands a clip
    shelf at the same height in the merged opening."""
    bl_idname = "hb_closets.lock_shelf"
    bl_label = "Fix Shelf"
    bl_options = {'UNDO'}

    lock: bpy.props.BoolProperty(
        name="Lock", default=True,
        options={'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        role = obj.get('hb_part_role')
        if role == types_closets.PART_ROLE_ADJ_SHELF:
            # Corner shelves have a lock of their own (a flag, not a
            # different part) - leave them to it.
            return obj.get('hb_l_index') is None
        if role == types_closets.PART_ROLE_FIXED_SHELF:
            if obj.get(types_closets.PROP_DRAWER_CAP):
                cls.poll_message_set(
                    "The cap shelf belongs to its drawer bank")
                return False
            if not types_closets.is_unlockable_shelf(obj):
                cls.poll_message_set(
                    "This shelf belongs to the bay's configuration")
                return False
            return True
        return False

    def execute(self, context):
        obj = context.active_object
        role = obj.get('hb_part_role')
        root = types_closets.find_starter_root(obj)
        if root is None:
            return {'CANCELLED'}

        if role == types_closets.PART_ROLE_ADJ_SHELF and self.lock:
            opening = types_closets.find_opening_cage(obj)
            if opening is None:
                return {'CANCELLED'}
            # The layout stands every clip shelf at its opening-local
            # height, dealt or held, so the location is the height.
            z = float(obj.location.z)
            # Take the clip shelf out the way Delete Part does: a dealt
            # shelf comes off the count, a held one goes on its own. The
            # count is held, so the shelves left keep the spacing they
            # had rather than being re-dealt by the smaller opening; the
            # split hands the ones above the lock to the new opening.
            if not obj.get(types_closets.PROP_SHELF_HELD):
                op = opening.hb_closet_opening
                with types_closets.suspend_recalc():
                    types_closets.set_adj_shelf_qty(
                        op, int(op.adj_shelf_qty) - 1)
                    if op.adj_shelf_qty:
                        op.unlock_adj_qty = True
            types_closets._remove_part_tree(obj)
            locked = types_closets.add_fixed_shelf(opening, z)
            locked[types_closets.PROP_SHELF_LOCKED] = 1
            _apply_finish(root)
            types_closets.recalculate_closet_starter(root)
            _apply_selection_shading(context, root, keep_active=False)
            self.report({'INFO'}, "Shelf fixed")
            return {'FINISHED'}

        if role == types_closets.PART_ROLE_FIXED_SHELF and not self.lock:
            bay = types_closets.find_bay_cage(obj)
            if bay is None:
                return {'CANCELLED'}
            side = obj.get(types_closets.PROP_OPENING_SIDE, 'FRONT')
            # Bay-interior height. A shelf committed this instant is
            # still opening-local; convert the way the adoption does.
            z = float(obj.get('hb_z_offset', 0.0))
            parent = obj.parent
            if (parent is not None
                    and parent.get(types_closets.TAG_OPENING_CAGE)):
                if obj.get('hb_anchor_top'):
                    try:
                        seg_h = float(hb_types.GeoNodeCage(
                            parent).get_input('Dim Z'))
                    except Exception:
                        seg_h = 0.0
                    z = max(0.0, seg_h - z)
                z += float(parent.get('hb_seg_bottom', 0.0))
            st = types_closets.run_sizes(root).shelf_thickness
            # The openings either side of the shelf each deal their own
            # clip shelves, and the merge keeps only one opening's
            # count, so both are read before the shelf comes out.
            below = _opening_at_height(bay, side, z - 1e-4)
            above = _opening_at_height(bay, side, z + st + 1e-4)
            n_below = (int(below.hb_closet_opening.adj_shelf_qty)
                       if below is not None else 0)
            n_above = (int(above.hb_closet_opening.adj_shelf_qty)
                       if above is not None and above is not below else 0)
            types_closets._remove_part_tree(obj)
            # First solve merges the openings the shelf stood between;
            # then the merged opening covering that height takes the
            # clip shelf, and the second solve stands it up.
            types_closets.recalculate_closet_starter(root)
            opening = _opening_at_height(bay, side, z)
            if opening is not None:
                op = opening.hb_closet_opening
                local_z = z - float(opening.get('hb_seg_bottom', 0.0))
                total = n_below + n_above
                # A shelf that stands where an even deal of one more
                # shelf would put it rejoins the count, so unlocking a
                # shelf that was locked hands back the run it came
                # from. Anywhere else it stays at its own height.
                rejoin = False
                if total:
                    try:
                        seg_h = float(hb_types.GeoNodeCage(
                            opening).get_input('Dim Z'))
                    except Exception:
                        seg_h = 0.0
                    n = total + 1
                    gap = (seg_h - st * n) / (n + 1)
                    # Where the solve deals shelf n_below + 1 (reference:
                    # n spacings plus n thicknesses up).
                    dealt_z = (gap + st) * (n_below + 1)
                    # Only while the count it rejoins stays inside the
                    # twelve an opening is dealt; past that it stays a
                    # shelf at its own height rather than vanishing
                    # into a clamped count.
                    rejoin = (abs(dealt_z - local_z) <= units.inch(1 / 16)
                              and total + 1 <= const.ADJ_SHELF_QTY_MAX)
                with types_closets.suspend_recalc():
                    if total:
                        types_closets.set_adj_shelf_qty(
                            op, total + (1 if rejoin else 0))
                        op.unlock_adj_qty = True
                if not rejoin:
                    types_closets.add_opening_shelf(opening, local_z)
                types_closets.recalculate_closet_starter(root)
            _apply_selection_shading(context, root, keep_active=False)
            self.report({'INFO'}, "Shelf made adjustable")
            return {'FINISHED'}

        return {'CANCELLED'}


class hb_closets_OT_adj_shelf_prompts(bpy.types.Operator):
    """Set the height of the active adjustable shelf (reference Adj_Shelf
    Vertical Location). A shelf the opening deals out comes off the
    count and stands at the height given on its own clips; the shelves
    left keep their spacing"""
    bl_idname = "hb_closets.adj_shelf_prompts"
    bl_label = "Adjustable Shelf Properties"
    bl_options = {'UNDO'}

    vertical_location: bpy.props.FloatProperty(
        name="Vertical Location",
        description="Underside of the shelf above the bottom of its "
                    "opening",
        min=0.0, unit='LENGTH', precision=4)  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None
                and obj.get('hb_part_role')
                == types_closets.PART_ROLE_ADJ_SHELF
                and obj.get('hb_l_index') is None
                and types_closets.find_opening_cage(obj) is not None)

    def invoke(self, context, event):
        # The layout stands every clip shelf at its opening-local
        # height, dealt or held, so the location is the height.
        self.vertical_location = max(
            0.0, float(context.active_object.location.z))
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        self.layout.prop(self, 'vertical_location')

    def execute(self, context):
        obj = context.active_object
        opening = types_closets.find_opening_cage(obj)
        root = types_closets.find_starter_root(obj)
        if opening is None or root is None:
            return {'CANCELLED'}
        z = float(self.vertical_location)
        if obj.get(types_closets.PROP_SHELF_HELD):
            obj['hb_z_offset'] = z
            obj['hb_anchor_top'] = 0
        else:
            # Out of the count the way Lock Shelf takes one, with the
            # count held so the rest keep their spacing; back in at its
            # own height.
            op = opening.hb_closet_opening
            with types_closets.suspend_recalc():
                types_closets.set_adj_shelf_qty(
                    op, int(op.adj_shelf_qty) - 1)
                if op.adj_shelf_qty:
                    op.unlock_adj_qty = True
            types_closets._remove_part_tree(obj)
            obj = types_closets.add_opening_shelf(opening, z)
        _apply_finish(root)
        types_closets.recalculate_closet_starter(root)
        _apply_selection_shading(context, root, keep_active=False)
        return {'FINISHED'}


# Per-part comments (as the reference's Part Info comment_1..3).
# Comment 1 is stamped automatically on export by downstream manufacturing
# (closet_numbers: P# on a panel, W#B# elsewhere, as 'hb_comment_1') and
# is rewritten every time, so a comment typed here never goes into that
# key: it is kept as an override beside it, which closet_numbers.comment
# reads first. Comments 2 and 3 are the user's alone. The reference wrote those
# two only into its own room XML, which has no counterpart here, so they
# stay on the part as notes and no export claims to carry them.
PROP_USER_COMMENT_1 = 'hb_user_comment_1'
PROP_COMMENT_2 = 'hb_comment_2'
PROP_COMMENT_3 = 'hb_comment_3'


class hb_closets_OT_part_comments(bpy.types.Operator):
    """The active part's comments, as the reference version's Part Info panel had them:
    comment 1 is the part's stamped number unless overridden here (and
    goes to the shop output either way); comments 2 and 3 are notes
    kept on the part"""
    bl_idname = "hb_closets.part_comments"
    bl_label = "Part Comments"
    bl_options = {'UNDO'}

    comment_1: bpy.props.StringProperty(
        name="Comment 1",
        description="Replaces the stamped number (P# / W#B#) in the shop "
                    "output. Leave empty to keep the stamp")  # type: ignore
    comment_2: bpy.props.StringProperty(
        name="Comment 2",
        description="A note kept on the part (not exported)")  # type: ignore
    comment_3: bpy.props.StringProperty(
        name="Comment 3",
        description="A note kept on the part (not exported)")  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and bool(obj.get('hb_part_role'))
                and types_closets.find_starter_root(obj) is not None)

    def invoke(self, context, event):
        obj = context.active_object
        self.comment_1 = str(obj.get(PROP_USER_COMMENT_1, '') or '')
        self.comment_2 = str(obj.get(PROP_COMMENT_2, '') or '')
        self.comment_3 = str(obj.get(PROP_COMMENT_3, '') or '')
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        obj = context.active_object
        layout = self.layout
        stamp = str(obj.get('hb_comment_1', '') or '')
        row = layout.row()
        row.enabled = False
        row.label(text="Stamped: " + (stamp or "(set on export)"))
        col = layout.column(align=True)
        col.prop(self, 'comment_1', text="Comment 1")
        col.prop(self, 'comment_2', text="Comment 2")
        col.prop(self, 'comment_3', text="Comment 3")

    def execute(self, context):
        obj = context.active_object
        for key, value in ((PROP_USER_COMMENT_1, self.comment_1),
                           (PROP_COMMENT_2, self.comment_2),
                           (PROP_COMMENT_3, self.comment_3)):
            value = value.strip()
            if value:
                obj[key] = value
            elif key in obj:
                del obj[key]
        return {'FINISHED'}


def _scene_starters(context):
    return [o for o in context.scene.objects
            if o.get(types_closets.TAG_STARTER_CAGE)
            and not o.get('hb_preview')]


class hb_closets_OT_update_toe_kicks(bpy.types.Operator):
    """Give every closet already in the room the room's toe kick height
    and setback. Units with no kick keep none (the reference's Update Toe Kick
    Prompts)."""
    bl_idname = "hb_closets.update_toe_kicks"
    bl_label = "Update Toe Kicks"
    bl_options = {'UNDO'}

    def execute(self, context):
        room = context.scene.hb_closets
        n = 0
        for root in _scene_starters(context):
            sp = root.hb_closet_starter
            with types_closets.suspend_recalc():
                if sp.toe_kick_height > 0.0:
                    sp.toe_kick_height = room.toe_kick_height
                    _sync_kick_dropdown(sp)
                sp.toe_kick_setback = room.toe_kick_setback
            types_closets.recalculate_closet_starter(root)
            n += 1
        self.report({'INFO'}, "Toe kicks updated on %d closets" % n)
        return {'FINISHED'}


class hb_closets_OT_update_hanging_heights(bpy.types.Operator):
    """Stand every Hanging closet already in the room to the room's
    Hanging Top Height (as the reference's Update Closet Sizes)."""
    bl_idname = "hb_closets.update_hanging_heights"
    bl_label = "Update Hanging Heights"
    bl_options = {'UNDO'}

    def execute(self, context):
        from .. import props_closets
        room = context.scene.hb_closets
        # The Hanging Top Height is the hang line - floor to the top of
        # the run - not the run height. A Hanging run keeps its top fixed
        # when its height changes, so writing the height would only grow
        # it downward and leave the line where it was.
        want = const.snap_system_height_down(room.hanging_top_height)
        n = 0
        for root in _scene_starters(context):
            if root.get('CLASS_NAME') != 'HangingClosetStarter':
                continue
            sp = root.hb_closet_starter
            delta = want - props_closets.hang_line(sp)
            if abs(delta) <= 1e-5:
                continue
            bays = types_closets._run_bays(root)
            if bays and any(b.hb_closet_bay.floor_mounted for b in bays):
                # A floor bay stays standing: the Hanging Height path
                # moves the line and only the line.
                key = const.nearest_hang_line_key(want)
                if not key:
                    continue
                sp.hanging_height_preset = key
            else:
                # Every bay hangs: the run moves as a whole, its height
                # (and hb_last_height with it) untouched, so the recalc
                # does not shift it again.
                root.location.z += delta
                root['hb_last_height'] = float(sp.height)
            n += 1
        self.report({'INFO'}, "%d hanging closets updated" % n)
        return {'FINISHED'}


class hb_closets_OT_cleat_prompts(bpy.types.Operator):
    """Size and place a cleat dropped into an opening: how long and
    wide it is cut, how high it stands and how far along the opening
    it starts (as in the reference version)."""
    bl_idname = "hb_closets.cleat_prompts"
    bl_label = "Cleat Properties"
    bl_options = {'UNDO'}

    full_width: bpy.props.BoolProperty(
        name="Full Opening Width",
        description="Cut it to the opening's width and follow the "
                    "opening when that changes",
        default=True)  # type: ignore
    length: bpy.props.FloatProperty(
        name="Length", min=0.0, unit='LENGTH', precision=4)  # type: ignore
    width: bpy.props.FloatProperty(
        name="Width", min=0.0, unit='LENGTH', precision=4)  # type: ignore
    anchor_top: bpy.props.BoolProperty(
        name="Hang From Top",
        description="Measure its height down from the top of the "
                    "opening instead of up from the bottom",
        default=False)  # type: ignore
    location: bpy.props.FloatProperty(
        name="Vertical Location", min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    x_location: bpy.props.FloatProperty(
        name="Horizontal Location", min=0.0, unit='LENGTH',
        precision=4,
        description="How far in from the left of the opening it "
                    "starts")  # type: ignore

    @staticmethod
    def _cleat(context):
        obj = context.active_object
        if (obj is None
                or obj.get('hb_part_role') != types_closets.PART_ROLE_CLEAT
                or obj.parent is None
                or not obj.parent.get(types_closets.TAG_OPENING_CAGE)):
            return None
        return obj

    @classmethod
    def poll(cls, context):
        return cls._cleat(context) is not None

    def invoke(self, context, event):
        obj = self._cleat(context)
        width = types_closets._cage_dim_x(obj.parent)
        c_len, c_w, c_x = types_closets.opening_cleat_values(obj, width)
        self.full_width = float(
            obj.get(types_closets.PROP_CLEAT_LENGTH, 0.0) or 0.0) <= 0.0
        self.length = c_len
        self.width = c_w
        self.x_location = c_x
        self.anchor_top = bool(obj.get('hb_anchor_top'))
        self.location = float(obj.get('hb_z_offset', 0.0))
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        col = self.layout.column(align=True)
        col.prop(self, 'full_width')
        sub = col.column(align=True)
        sub.enabled = not self.full_width
        sub.prop(self, 'length')
        sub.prop(self, 'x_location')
        col = self.layout.column(align=True)
        col.prop(self, 'width')
        col.prop(self, 'anchor_top')
        col.prop(self, 'location',
                 text="From Top" if self.anchor_top else "From Bottom")

    def execute(self, context):
        obj = self._cleat(context)
        if obj is None:
            return {'CANCELLED'}
        width = types_closets._cage_dim_x(obj.parent)
        if self.full_width or self.length >= width - 1e-5:
            obj[types_closets.PROP_CLEAT_LENGTH] = 0.0
            obj[types_closets.PROP_CLEAT_X] = 0.0
        else:
            obj[types_closets.PROP_CLEAT_LENGTH] = float(self.length)
            obj[types_closets.PROP_CLEAT_X] = float(self.x_location)
        obj[types_closets.PROP_CLEAT_WIDTH] = (
            0.0 if abs(self.width - const.CLEAT_WIDTH) < 1e-6
            else float(self.width))
        obj['hb_anchor_top'] = 1 if self.anchor_top else 0
        obj['hb_z_offset'] = float(self.location)
        types_closets.recalculate_closet_starter(obj)
        return {'FINISHED'}


class hb_closets_OT_restore_removed_parts(bpy.types.Operator):
    """Bring back every part deleted from this closet"""
    bl_idname = "hb_closets.restore_removed_parts"
    bl_label = "Restore Removed Parts"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        root = types_closets.find_starter_root(context.active_object)
        return root is not None and any(
            c.get(types_closets.PROP_PART_REMOVED)
            for c in root.children_recursive)

    def execute(self, context):
        root = types_closets.find_starter_root(context.active_object)
        n = 0
        for c in root.children_recursive:
            if c.get(types_closets.PROP_PART_REMOVED):
                del c[types_closets.PROP_PART_REMOVED]
                c.hide_viewport = False
                c.hide_render = False
                n += 1
        types_closets.recalculate_closet_starter(root)
        self.report({'INFO'}, "%d part%s restored"
                    % (n, "" if n == 1 else "s"))
        return {'FINISHED'}


class hb_closets_OT_delete_part(bpy.types.Operator):
    """Delete the active interior part. Config-driven parts (adjustable
    shelves, drawers, doors, cubby parts) decrement their opening's
    config instead of fighting the regenerator."""
    bl_idname = "hb_closets.delete_part"
    bl_label = "Delete Closet Part"
    bl_options = {'UNDO'}

    # A part of an opening's insert (a drawer front, an adjustable
    # shelf, a cubby divider or shelf, a door) takes the whole insert
    # out of its opening, as the reference's Delete Insert did. Remove One sets
    # this to take that one piece off the insert's count instead.
    one: bpy.props.BoolProperty(
        name="Remove One",
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    # The insert each part belongs to (types_closets.INTERIOR_FIELDS).
    INSERT_OF_ROLE = {
        types_closets.PART_ROLE_ADJ_SHELF: 'ADJ_SHELVES',
        types_closets.PART_ROLE_DRAWER_FRONT: 'DRAWERS',
        types_closets.PART_ROLE_CUBBY_DIVISION: 'CUBBIES',
        types_closets.PART_ROLE_CUBBY_SHELF: 'CUBBIES',
    }

    PART_ROLES = {types_closets.PART_ROLE_FIXED_SHELF,
                  types_closets.PART_ROLE_ADJ_SHELF,
                  types_closets.PART_ROLE_ROD,
                  types_closets.PART_ROLE_MISC,
                  types_closets.PART_ROLE_CONTINUOUS_TOP,
                  types_closets.PART_ROLE_DOOR,
                  types_closets.PART_ROLE_DRAWER_FRONT,
                  types_closets.PART_ROLE_CUBBY_DIVISION,
                  types_closets.PART_ROLE_CUBBY_SHELF,
                  types_closets.PART_ROLE_DIVISION,
                  types_closets.PART_ROLE_CAPTURED_BACK,
                  types_closets.PART_ROLE_ACCESSORY}

    # Parts the solve builds from the closet's settings. The reference deleted any
    # part outright; here one is marked removed and kept out of the
    # build (types_closets.hide_removed_parts).
    CARCASS_ROLES = {types_closets.PART_ROLE_PANEL,
                     types_closets.PART_ROLE_TOE_KICK,
                     types_closets.PART_ROLE_TOP_SHELF,
                     types_closets.PART_ROLE_BOTTOM_SHELF,
                     types_closets.PART_ROLE_CLEAT,
                     types_closets.PART_ROLE_HANG_RAIL,
                     types_closets.PART_ROLE_HANG_RAIL_COVER,
                     types_closets.PART_ROLE_FILLER,
                     types_closets.PART_ROLE_ACCENT_SHELF,
                     types_closets.PART_ROLE_BATTEN,
                     types_closets.PART_ROLE_COUNTERTOP,
                     types_closets.PART_ROLE_BACKSPLASH,
                     types_closets.PART_ROLE_APPLIED_BACK,
                     types_closets.PART_ROLE_DRAWER_STRETCHER,
                     # Each of these is a lasting object the build keeps
                     # (a bridge shelf per corner side and slot, a
                     # fence per slanted shelf, a box per drawer), so a
                     # mark on it holds through the next solve the way
                     # it does on a panel.
                     types_closets.PART_ROLE_BRIDGE_SHELF,
                     types_closets.PART_ROLE_SHOE_FENCE,
                     types_closets.PART_ROLE_DRAWER_BOX}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        if types_closets.find_accessory_cage(obj) is not None:
            return True
        if obj.get(types_closets.PROP_L_DIVIDER):
            return False    # Remove Fixed L Shelf merges its openings
        role = obj.get('hb_part_role')
        if (role == types_closets.PART_ROLE_DRAWER_BOX
                and obj.get('hb_rollout')):
            return True
        # A slanted shelf comes off its opening's count; a bay's center
        # back is the bay's Remove Center Back.
        if role == types_closets.PART_ROLE_SLANTED_SHELF:
            return types_closets.find_opening_cage(obj) is not None
        if role == types_closets.PART_ROLE_CENTER_BACK:
            return types_closets.find_bay_cage(obj) is not None
        if role in cls.CARCASS_ROLES and not (
                role == types_closets.PART_ROLE_CLEAT and obj.parent
                and obj.parent.get(types_closets.TAG_OPENING_CAGE)):
            return types_closets.find_starter_root(obj) is not None
        if obj.get(types_closets.PROP_ISLAND_INSET_BACK):
            return False    # an island's inset back is its structure
        if role == types_closets.PART_ROLE_CLEAT:
            # A cleat dropped into an opening is the person's, and
            # theirs to take out again. The one a bay carries across
            # its back and the one that stiffens a shelf are the
            # library's, and go when their host does.
            parent = obj.parent
            return (parent is not None
                    and bool(parent.get(types_closets.TAG_OPENING_CAGE)))
        return role in cls.PART_ROLES

    def execute(self, context):
        # A click lands on the model or the red block rather than on
        # the accessory itself, and deleting one of those alone would
        # only have the next pass build it again. The accessory goes
        # as a whole or not at all.
        obj = (types_closets.find_accessory_cage(context.active_object)
               or context.active_object)
        role = obj.get('hb_part_role')
        root = types_closets.find_starter_root(obj)
        if (role == types_closets.PART_ROLE_DRAWER_BOX
                and obj.get('hb_rollout')):
            # A rollout tray comes off the opening's count.
            opening = types_closets.find_opening_cage(obj)
            if opening is not None:
                op = opening.hb_closet_opening
                op.rollout_qty = max(0, int(op.rollout_qty) - 1)
                types_closets.recalculate_closet_starter(opening)
            return {'FINISHED'}
        if role == types_closets.PART_ROLE_CENTER_BACK:
            bay = types_closets.find_bay_cage(obj)
            if bay is not None:
                bay.hb_closet_bay.remove_center_back = True
                if root is not None:
                    types_closets.recalculate_closet_starter(root)
            return {'FINISHED'}
        if role in self.CARCASS_ROLES and not (
                role == types_closets.PART_ROLE_CLEAT and obj.parent
                and obj.parent.get(types_closets.TAG_OPENING_CAGE)):
            obj[types_closets.PROP_PART_REMOVED] = 1
            if root is not None:
                types_closets.recalculate_closet_starter(root)
            self.report({'INFO'}, "%s removed - Restore Removed Parts on "
                        "the closet brings it back" % obj.name)
            return {'FINISHED'}
        # A bay-wide door lives on the bay cage; clearing its config
        # removes it (the reconciler drops the part on recalc).
        if role == types_closets.PART_ROLE_DOOR and obj.get('hb_bay_door'):
            bay = types_closets.find_bay_cage(obj)
            with types_closets.suspend_recalc():
                if bay is not None:
                    if obj.get(types_closets.PROP_BAY_DOOR_SIDE) == 'BACK':
                        bay.hb_closet_bay.back_door_swing = ''
                    else:
                        bay.hb_closet_bay.door_swing = ''
                if root is not None:
                    types_closets.recalculate_closet_starter(root)
            return {'FINISHED'}
        # One over several openings is the setting of the one it is on.
        if role == types_closets.PART_ROLE_DOOR:
            owner = types_closets.span_door_opening(obj)
            if owner is not None:
                owner.hb_closet_opening.door_swing = ''
                if root is not None:
                    types_closets.recalculate_closet_starter(root)
                return {'FINISHED'}
        if (role == types_closets.PART_ROLE_ROD and root is not None
                and obj.get('hb_l_index') is not None
                and not obj.get(types_closets.PROP_WALL_ROD)):
            # A corner unit's rods are what its opening is set to hold,
            # so the setting is what takes one out; removing the object
            # by hand would only have the next pass hang it again. One
            # rod off a double hang leaves a single hang.
            cfg = types_closets.corner_rod_cfg(root, obj)
            if cfg is not None:
                was_double = cfg.l_interior == 'DOUBLE'
                with types_closets.suspend_recalc():
                    cfg.l_interior = 'ROD' if was_double else 'NONE'
                types_closets.recalculate_closet_starter(root)
                self.report({'INFO'}, "Corner set to a single hanging rod"
                            if was_double else "Corner rod removed")
                return {'FINISHED'}
        opening = types_closets.find_opening_cage(obj)
        remove_obj = True

        insert = self.INSERT_OF_ROLE.get(role)
        if opening is not None and insert and not self.one:
            # Delete Insert (as in the reference): the whole drawer stack (its cap
            # shelf goes with the count), every adjustable shelf -
            # dealt or put at a height of its own - or the cubby grid.
            op = opening.hb_closet_opening
            with types_closets.suspend_recalc():
                for name, empty in types_closets.INTERIOR_FIELDS[
                        insert].items():
                    setattr(op, name, empty)
                if insert == 'ADJ_SHELVES':
                    op.unlock_adj_qty = False
                    for c in list(opening.children):
                        if (c.get('hb_part_role')
                                == types_closets.PART_ROLE_ADJ_SHELF):
                            types_closets._remove_part_tree(c)
            if root is not None:
                types_closets.recalculate_closet_starter(root)
            return {'FINISHED'}

        if opening is not None:
            tcm = types_closets
            if role == tcm.PART_ROLE_ADJ_SHELF:
                # A shelf put in at a height of its own is not one the
                # count deals, so it goes on its own rather than by
                # taking one off the count.
                if not obj.get(tcm.PROP_SHELF_HELD):
                    qty = int(opening.hb_closet_opening.adj_shelf_qty)
                    tcm.set_adj_shelf_qty(opening.hb_closet_opening,
                                          qty - 1)
            elif role == tcm.PART_ROLE_DRAWER_FRONT:
                # The regenerator removes the highest-index front AND its
                # box; let it own the removal.
                qty = int(opening.hb_closet_opening.drawer_qty)
                opening.hb_closet_opening.drawer_qty = max(0, qty - 1)
                remove_obj = False
            elif role == tcm.PART_ROLE_DOOR:
                opening.hb_closet_opening.door_swing = ''
                remove_obj = False
            elif role == tcm.PART_ROLE_CUBBY_DIVISION:
                cols = int(opening.hb_closet_opening.cubby_cols)
                opening.hb_closet_opening.cubby_cols = max(1, cols - 1)
                remove_obj = False
            elif role == tcm.PART_ROLE_CUBBY_SHELF:
                rows = int(opening.hb_closet_opening.cubby_rows)
                opening.hb_closet_opening.cubby_rows = max(1, rows - 1)
                remove_obj = False
            elif role == tcm.PART_ROLE_SLANTED_SHELF:
                # The regenerator takes the top shelf and its fence off
                # the count; let it own the removal.
                qty = int(opening.hb_closet_opening.slant_qty)
                opening.hb_closet_opening.slant_qty = max(0, qty - 1)
                remove_obj = False
            elif role == tcm.PART_ROLE_CAPTURED_BACK:
                # The back is a setting on the opening rather than a
                # part standing on its own, so turning the setting off
                # is what takes it out; removing the object by hand
                # would only have the next pass build it again.
                opening.hb_closet_opening.add_back = False
                remove_obj = False

        if remove_obj:
            # Tree remove: rods carry hanger children (a bare remove
            # would strand them at the world origin).
            types_closets._remove_part_tree(obj)
        if root is not None:
            types_closets.recalculate_closet_starter(root)
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Delete starter + properties popups
# ---------------------------------------------------------------------------
class hb_closets_OT_delete_starter(bpy.types.Operator):
    """Delete every closet starter currently selected."""
    bl_idname = "hb_closets.delete_starter"
    bl_label = "Delete Closet Starter"
    bl_options = {'UNDO'}

    # Set from a menu on one unit (a corner unit's Bays-mode menu, a
    # corner filler's part menu): delete that unit only, not every run
    # something is selected in.
    only_active: bpy.props.BoolProperty(
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.find_starter_root(context.active_object) is not None

    def execute(self, context):
        roots = set()
        if not self.only_active:
            for obj in context.selected_objects:
                root = types_closets.find_starter_root(obj)
                if root is not None:
                    roots.add(root)
        # Right-clicked from a selection-mode cage (a corner unit's
        # Bays-mode menu) the active object may not be selected.
        active = types_closets.find_starter_root(context.active_object)
        if active is not None:
            roots.add(active)
        for root in roots:
            types_closets.delete_starter(root)
        return {'FINISHED'}


def _set_enum_silent(pgroup, prop_name, identifier):
    """Set an enum on a PropertyGroup without firing its update
    callback (writes the underlying value directly). Used to make a
    dropdown reflect a distance that was set some other way."""
    items = pgroup.bl_rna.properties[prop_name].enum_items
    item = items.get(identifier)
    if item is not None:
        pgroup[prop_name] = item.value


def _sync_height_dropdown(pgroup):
    """Point a height dropdown at the standard height matching the
    current distance, or the legacy Custom value when it sits off the
    standard steps. Written as the stored number: the dropdown's items
    are dynamic, so they cannot be looked up by name here."""
    pgroup['height_preset'] = const.panel_height_preset_index(
        const.nearest_panel_height_key(pgroup.height))


def _sync_kick_dropdown(sp):
    """Point a starter's toe-kick dropdown at the standard kick matching
    its distance, or Custom when the distance sits off the 32mm steps.
    The distance is the figure the build reads and is also set from the
    room (placement, Update Toe Kicks), so the dropdown is brought back
    into line with it whenever a dialog opens rather than left on
    whatever it was last picked as."""
    _set_enum_silent(sp, 'toe_kick_height_preset',
                     const.kick_height_key(sp.toe_kick_height) or 'CUSTOM')


# The standard opening heights with a typed height for one off the
# ladder: the splitter (fixed shelf) and corner double hang dialogs.
_SPLITTER_HEIGHT_ITEMS = const.OPENING_HEIGHT_ITEMS + [
    ('CUSTOM', "Custom", "Type a height of your own")]


def _starter_bays(root):
    return sorted([c for c in root.children
                   if c.get(types_closets.TAG_BAY_CAGE)],
                  key=lambda o: o.get('hb_bay_index', 0))


def _last_sharing_bay(bay):
    """True for the one bay of its run still sharing the run width. The reference
    hid the Equal toggle on the last equal opening so one opening always
    takes up the slack; this bay's padlock is held shut the same way."""
    if bay.hb_closet_bay.unlock_width:
        return False
    root = types_closets.find_starter_root(bay)
    if root is None:
        return True
    return sum(1 for b in _starter_bays(root)
               if not b.hb_closet_bay.unlock_width) <= 1


def _width_field(parent, bay, text=""):
    """A bay's width and its padlock - the padlock left out on the last
    bay sharing the run width, whose width is whatever is left over."""
    bp = bay.hb_closet_bay
    if not _last_sharing_bay(bay):
        return _locked_field(parent, bp, 'width', 'unlock_width', text=text)
    cell = parent.row(align=True)
    field = cell.row(align=True)
    field.enabled = False
    field.prop(bp, 'width', text=text)
    cell.label(text="", icon='BLANK1')
    return cell


def _has_hang_line(sp, is_corner=False, is_filler=False):
    """A run its bays can hang from - a Tall or Hanging run, the ones
    the reference gave a Hanging Height and an Overall Height padlock (a base run
    or an island has one Height)."""
    return (not is_corner and not is_filler
            and sp.closet_type in ('TALL', 'HANGING'))


# How much of a per-bay row the option name takes, leaving the rest for
# the checkboxes.
_BAY_GRID_LABEL = 0.35


def _bay_grid(box, bays, rows):
    """The per-bay options as one grid: bay numbers across the top once,
    then a single row per option with its checkboxes lining up under the
    numbers.

    Each entry in `rows` is (prop_name, label, first_bay, last_bay).
    Bays outside first_bay..last_bay get a blank instead of a checkbox,
    which is how an option that belongs to a junction rather than to a
    bay is shown: a four bay run has three junctions, so it offers three
    checkboxes under the bays that own them.

    Every row is an even-column grid one column per bay, and each cell
    centers what it holds, so a checkbox lands under the middle of its
    bay number. Both halves matter: a plain row hands each cell only as
    much width as its contents need, so a row that blanks a cell - the
    junction options do - would space its checkboxes differently from
    the row above it."""
    col = box.column(align=True)

    def _cells(parent):
        return parent.grid_flow(row_major=True, columns=len(bays),
                                even_columns=True, align=True)

    header = col.split(factor=_BAY_GRID_LABEL)
    header.label(text="")
    numbers = _cells(header)
    for bay in bays:
        cell = numbers.row()
        cell.alignment = 'CENTER'
        cell.label(text=str(bay.hb_closet_bay.bay_index + 1))
    for prop_name, label, first_bay, last_bay in rows:
        split = col.split(factor=_BAY_GRID_LABEL)
        split.label(text=label)
        cells = _cells(split)
        for bay in bays:
            bp = bay.hb_closet_bay
            cell = cells.row()
            cell.alignment = 'CENTER'
            if (bp.bay_index < first_bay
                    or (last_bay is not None and bp.bay_index > last_bay)):
                cell.label(text="")
            else:
                cell.prop(bp, prop_name, text="")


def _locked_field(parent, bp, attr, unlock_attr, text="", locked_src=None):
    """One field and its padlock, drawn the way the face frame library
    draws them: the field is quiet while something wider owns the value
    and the padlock reads closed; clicking it hands the value over, and
    the field opens for typing. Every locked row in the closet dialogs
    goes through here, so they all read the same.

    text=None keeps the property's own label. locked_src draws its copy
    of attr while the row is locked - the Thicknesses rows read the
    room's figure back that way, so there is something to measure
    against before taking it over. Returns the row so a caller can keep
    filling it."""
    unlocked = getattr(bp, unlock_attr)
    cell = parent.row(align=True)
    field = cell.row(align=True)
    field.enabled = unlocked
    src = bp if (unlocked or locked_src is None) else locked_src
    if text is None:
        field.prop(src, attr)
    else:
        field.prop(src, attr, text=text)
    cell.prop(bp, unlock_attr, text="",
              icon='UNLOCKED' if unlocked else 'LOCKED')
    return cell


def _takeover_row(parent, owner, flag, attr, locked_text, label=None,
                  enabled=True):
    """A figure an opening can take over from the run or the room: the
    tick is the label, and until it is ticked the box beside it reads
    back what the wider setting is doing, so there is something to
    measure against. Every such row in the dialogs goes through here,
    so they all read the same."""
    row = parent.row(align=True)
    row.enabled = enabled
    if label is None:
        row.prop(owner, flag)
    else:
        row.prop(owner, flag, text=label)
    sub = row.row(align=True)
    if getattr(owner, flag):
        sub.prop(owner, attr, text="")
    else:
        sub.label(text=locked_text)


def _section(layout, sp, toggle, label):
    """A collapsible Construction section, folding the same way the face
    frame library folds its option groups: click the header to open or
    close it. Returns the box to fill, or None when it is closed."""
    box = layout.box()
    box.prop(sp, toggle, text=label,
             icon='TRIA_DOWN' if getattr(sp, toggle) else 'TRIA_RIGHT',
             emboss=False)
    return box if getattr(sp, toggle) else None


def _corner_root(context):
    """The corner (L-shelf) unit the active object belongs to, or None."""
    root = types_closets.find_starter_root(context.active_object)
    if root is None:
        return None
    cls = types_closets.WRAP_CLASS_REGISTRY.get(root.get('CLASS_NAME', ''))
    if cls is None or not getattr(cls, 'is_corner', False) \
            or getattr(cls, 'is_filler', False):
        return None
    return root


def _corner_is_floor(root):
    """Whether an inside corner (or corner filler) stands on the floor.
    Its closet type says so, as it does for the toe kick."""
    return root.hb_closet_starter.closet_type != 'HANGING'


def _corner_hang_top(root):
    """Floor to the top of a corner unit or filler - its Hanging Height
    when it is hung (the reference read a hung corner's height this way)."""
    return float(root.location.z) + float(root.hb_closet_starter.height)


def _set_corner_mounting(root, floor, hang_top=None):
    """Stand a corner unit or corner filler on the floor, or hang it
    with its top at hang_top (reference Is Floor Mounted / Is Hanging with
    Hanging Height). A hung unit is lifted off the floor and loses its
    toe kick; one set back down drops to the floor and is the kind of
    unit it was before it was lifted. Hanging with no height given
    hangs it at the room's Hanging Top Height, the way a hanging run is
    placed. Returns True when anything changed."""
    sp = root.hb_closet_starter
    changed = False
    with types_closets.suspend_recalc():
        if floor != _corner_is_floor(root):
            changed = True
            if floor:
                sp.closet_type = root.get('hb_floor_closet_type', 'TALL')
                cls = types_closets.WRAP_CLASS_REGISTRY.get(
                    root.get('CLASS_NAME', ''))
                if (getattr(cls, 'has_toe_kick', False)
                        and sp.toe_kick_height <= 0.0):
                    sp.toe_kick_height = (
                        bpy.context.scene.hb_closets.toe_kick_height)
            else:
                root['hb_floor_closet_type'] = sp.closet_type
                sp.closet_type = 'HANGING'
                if hang_top is None:
                    hang_top = float(
                        bpy.context.scene.hb_closets.hanging_top_height)
        if floor:
            z = 0.0
        else:
            if hang_top is None:
                hang_top = _corner_hang_top(root)
            z = max(0.0, float(hang_top) - float(sp.height))
        if abs(root.location.z - z) > 1e-6:
            root.location.z = z
            changed = True
    if changed:
        types_closets.recalculate_closet_starter(root)
    return changed


# The Floor Mounted / Hanging Height pair the corner dialogs share.
def _corner_floor_prop():
    return bpy.props.BoolProperty(
        name="Is Floor Mounted",
        description="Stand this corner on the floor. Off hangs it on "
                    "the wall with its top at the Hanging Height",
        default=True, options={'SKIP_SAVE'})


def _corner_hang_prop():
    return bpy.props.FloatProperty(
        name="Hanging Height",
        description="Floor to the top of this corner while it hangs",
        default=const.HANGING_TOP_HEIGHT, min=0.0, unit='LENGTH',
        precision=4, options={'SKIP_SAVE'})


# The reference picked a corner's Hanging Height off the 32mm panel heights
# (PANEL_HEIGHTS, no Custom). A corner already hanging somewhere off
# that list shows the nearest height on it and keeps its own until
# another is picked.
_CORNER_HANG_ITEMS = const.HANG_LINE_PRESET_ITEMS


def _nearest_panel_height_key(value):
    """The HANG_LINE_ITEMS key nearest a distance, however far off
    the 32mm steps it sits."""
    return const.nearest_hang_line_key(float(value), snap=True)


def _update_corner_hang_preset(self, context):
    self.hanging_height = const.millimeter(
        int(self.hanging_height_preset))


def _corner_hang_preset_prop():
    return bpy.props.EnumProperty(
        name="Hanging Height",
        description="Floor to the top of this corner while it hangs, on "
                    "the 32mm system",
        items=_CORNER_HANG_ITEMS,
        default='2131',
        options={'SKIP_SAVE'},
        update=_update_corner_hang_preset)


def _corner_mount_load(op, root):
    op.is_floor_mounted = _corner_is_floor(root)
    top = (_corner_hang_top(root) if not op.is_floor_mounted
           else bpy.context.scene.hb_closets.hanging_top_height)
    # The dropdown first (it writes its own height), then the unit's
    # own height over it, so an off-list one is kept until changed.
    op.hanging_height_preset = _nearest_panel_height_key(top)
    op.hanging_height = top


def _corner_mount_check(op, root):
    """Apply the dialog's mounting fields when they differ from the
    unit. Returns True when the unit changed."""
    if root is None:
        return False
    floor = bool(op.is_floor_mounted)
    if floor == _corner_is_floor(root) and (
            floor or abs(_corner_hang_top(root) - op.hanging_height) < 1e-6):
        return False
    return _set_corner_mounting(root, floor,
                                None if floor else op.hanging_height)


def _corner_mount_draw(layout, op, hanging_box=False):
    """Is Floor Mounted (or, for the filler, the reference's Is Hanging - the same
    switch read the other way) and the height it hangs at."""
    col = layout.column(align=True)
    if hanging_box:
        col.prop(op, 'is_floor_mounted', text="Is Hanging",
                 invert_checkbox=True)
    else:
        col.prop(op, 'is_floor_mounted')
    if not op.is_floor_mounted:
        col.prop(op, 'hanging_height_preset')


class hb_closets_OT_corner_bay_prompts(bpy.types.Operator):
    """Size and build of a corner unit: how far it reaches along each
    wall, how deep each wing is, how tall it stands, and the partition
    and corner its shelves turn around. Changes show as they are made"""
    bl_idname = "hb_closets.corner_bay_prompts"
    bl_label = "Corner Properties"
    bl_options = {'UNDO'}

    target_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    is_floor_mounted: _corner_floor_prop()  # type: ignore
    hanging_height: _corner_hang_prop()  # type: ignore
    hanging_height_preset: _corner_hang_preset_prop()  # type: ignore

    @classmethod
    def poll(cls, context):
        return _corner_root(context) is not None

    def invoke(self, context, event):
        root = _corner_root(context)
        self.target_name = root.name
        _corner_mount_load(self, root)
        _sync_kick_dropdown(root.hb_closet_starter)
        root['hb_rail_typed'] = False
        return context.window_manager.invoke_props_dialog(
            self, width=360, confirm_text="Done")

    def check(self, context):
        root = bpy.data.objects.get(self.target_name)
        _corner_mount_check(self, root)
        return True

    def execute(self, context):
        _corner_mount_check(self, bpy.data.objects.get(self.target_name))
        return {'FINISHED'}

    def draw(self, context):
        root = bpy.data.objects.get(self.target_name)
        layout = self.layout
        if root is None:
            layout.label(text="This corner is gone")
            return
        sp = root.hb_closet_starter
        box = layout.box()
        box.label(text="Size", icon='MOD_BEVEL')
        col = box.column(align=True)
        col.prop(sp, 'width', text="Along Back Wall")
        col.prop(sp, 'depth', text="Along Side Wall")
        col.prop(sp, 'height')
        col = box.column(align=True)
        col.prop(sp, 'l_left_depth', text="Side Wall Wing Depth")
        col.prop(sp, 'l_right_depth', text="Back Wall Wing Depth")
        box = layout.box()
        box.label(text="Mounting", icon='SNAP_VERTEX')
        _corner_mount_draw(box, self)
        if self.is_floor_mounted:
            # Only a corner standing on the floor carries a kick.
            col = box.column(align=True)
            col.prop(sp, 'toe_kick_height_preset')
            if sp.toe_kick_height_preset == 'CUSTOM':
                col.prop(sp, 'toe_kick_height')
            col.prop(sp, 'toe_kick_setback')
        box = layout.box()
        box.label(text="Construction", icon='MOD_BUILD')
        col = box.column(align=True)
        col.prop(sp, 'l_back_width')
        col.prop(sp, 'l_flip_partition')
        col = box.column(align=True)
        col.prop(sp, 'l_use_radius')
        sub = col.column(align=True)
        sub.enabled = sp.l_use_radius
        sub.prop(sp, 'l_corner_radius')
        row = sub.row(align=True)
        row.prop(sp, 'l_radius_top', text="Top")
        row.prop(sp, 'l_radius_shelves', text="Shelves")
        row.prop(sp, 'l_radius_bottom', text="Bottom")


class hb_closets_OT_corner_opening_prompts(bpy.types.Operator):
    """What stands in a corner unit: shelves (adjustable or locked) or
    a rod along one wing, single or double hang. Changes show as they
    are made"""
    bl_idname = "hb_closets.corner_opening_prompts"
    bl_label = "Corner Opening Properties"
    bl_options = {'UNDO'}

    target_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    # Which opening of a corner the fixed L shelves divide.
    opening_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    # A double hang's Top Opening Height, picked from the standard
    # opening heights as the reference's corner rod prompts did, with a typed
    # height for one off the ladder.
    top_opening_preset: bpy.props.EnumProperty(
        name="Top Opening Height", items=_SPLITTER_HEIGHT_ITEMS,
        default=const.TOP_OPENING_HEIGHT_KEY,
        options={'SKIP_SAVE'})  # type: ignore
    top_opening_height: bpy.props.FloatProperty(
        name="Custom Height", default=const.L_DOUBLE_TOP_OPENING,
        min=0.0, unit='LENGTH', precision=4,
        options={'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return _corner_root(context) is not None

    def invoke(self, context, event):
        root = _corner_root(context)
        self.target_name = root.name
        opening = _corner_opening_of(context)
        self.opening_name = opening.name if opening is not None else ""
        h = float(self._cfg(root).l_top_opening_height)
        self.top_opening_height = h
        self.top_opening_preset = (
            const.nearest_opening_height_key(h) or 'CUSTOM')
        return context.window_manager.invoke_props_dialog(
            self, width=340, confirm_text="Done")

    def _cfg(self, root):
        return types_closets.corner_opening_cfg(
            root, bpy.data.objects.get(self.opening_name))

    def _apply(self):
        root = bpy.data.objects.get(self.target_name)
        if root is None:
            return
        cfg = self._cfg(root)
        if cfg.l_interior != 'DOUBLE':
            return
        target = (self.top_opening_height
                  if self.top_opening_preset == 'CUSTOM'
                  else const.opening_height(self.top_opening_preset))
        if abs(cfg.l_top_opening_height - target) > 1e-6:
            cfg.l_top_opening_height = target

    def check(self, context):
        self._apply()
        return True

    def execute(self, context):
        self._apply()
        return {'FINISHED'}

    def _bottom_opening_height(self, root):
        """The double hang's lower opening, read-only: the top of the
        shelf under it up to the underside of the shelf between the
        rods."""
        opening = bpy.data.objects.get(self.opening_name)
        seg = int(opening.get(types_closets.PROP_L_SEG, 0)) if opening else 0
        middle = [c for c in root.children
                  if c.get('hb_l_index') is not None
                  and not c.get('hb_l_carcass')
                  and int(c.get(types_closets.PROP_L_SEG, 0)) == seg
                  and c.get('hb_part_role') in (
                      types_closets.PART_ROLE_FIXED_SHELF,
                      types_closets.PART_ROLE_ADJ_SHELF)]
        if opening is None or not middle:
            return None
        return max(0.0, float(middle[0].location.z)
                   - float(opening.location.z))

    def draw(self, context):
        root = bpy.data.objects.get(self.target_name)
        layout = self.layout
        if root is None:
            layout.label(text="This corner is gone")
            return
        sp = root.hb_closet_starter
        cfg = self._cfg(root)
        col = layout.column(align=True)
        col.prop(cfg, 'l_interior')
        if cfg.l_interior in ('ADJ', 'LOCK'):
            col.prop(cfg, 'l_shelf_qty')
        elif cfg.l_interior in ('ROD', 'DOUBLE'):
            # A rod runs along one wing rather than turning the corner,
            # so which wing is the question.
            col.prop(sp, 'l_rod_on_left')
            if cfg.l_interior == 'DOUBLE':
                box = layout.box()
                row = box.row()
                row.label(text="Top Opening Height")
                row.prop(self, 'top_opening_preset', text="")
                if self.top_opening_preset == 'CUSTOM':
                    box.prop(self, 'top_opening_height')
                bottom = self._bottom_opening_height(root)
                if bottom is not None:
                    row = box.row()
                    row.enabled = False
                    row.label(text="Bottom Opening Height")
                    row.label(text=units.unit_to_string(
                        context.scene.unit_settings, bottom))
            # Where the rod stands across its wing, and its hangers
            # (reference Closet_Rod_Corner_Insert prompts).
            box = layout.box()
            col = box.column(align=True)
            col.prop(sp, 'l_rod_set_from_front')
            if sp.l_rod_set_from_front:
                col.prop(sp, 'l_rod_from_front')
            else:
                col.prop(sp, 'l_rod_from_rear')
            box.prop(sp, 'l_remove_hangers')
        warning = root.get(types_closets.PROP_ACCESSORY_WARNING, '')
        if warning:
            layout.box().label(text=warning, icon='ERROR')
        layout.label(text="A corner holds shelves, rods and partition "
                          "accessories", icon='INFO')


class hb_closets_OT_corner_opening_config(bpy.types.Operator):
    """Set what stands in a corner unit"""
    bl_idname = "hb_closets.corner_opening_config"
    bl_label = "Corner Opening"
    bl_options = {'UNDO'}

    interior: bpy.props.EnumProperty(
        name="Holds",
        items=[('NONE', "Empty", ""),
               ('ADJ', "Adjustable Shelves", ""),
               ('LOCK', "Fixed Shelves", ""),
               ('ROD', "Hanging Rod", ""),
               ('DOUBLE', "Double Hang", "")])  # type: ignore
    # One more adjustable shelf: the first into an opening that holds
    # anything else, rather than the one a foot the opening is dealt.
    add_shelf: bpy.props.BoolProperty(
        name="Add One Shelf", default=False,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return _corner_root(context) is not None

    def execute(self, context):
        root = _corner_root(context)
        cfg = types_closets.corner_opening_cfg(
            root, _corner_opening_of(context))
        if self.add_shelf:
            qty = (int(cfg.l_shelf_qty) + 1 if cfg.l_interior == 'ADJ'
                   else 1)
            # Written under the update first, so taking shelves does
            # not deal the opening its count by height.
            cfg['l_shelf_qty'] = max(1, min(12, qty))
            cfg.l_interior = 'ADJ'
            _apply_finish(root)
            _redraw_viewports(context)
            return {'FINISHED'}
        cfg.l_interior = self.interior
        _apply_finish(root)
        _redraw_viewports(context)
        return {'FINISHED'}


def _corner_opening_of(context):
    """The corner opening cage right-clicked (or the one an object in it
    hangs from), else the corner's lowest."""
    obj = context.active_object
    while obj is not None:
        if obj.get(types_closets.TAG_CORNER_OPENING_CAGE):
            return obj
        obj = obj.parent
    root = _corner_root(context)
    cages = types_closets.corner_openings(root) if root else []
    return cages[0] if cages else None


def _l_divider_world_offset(root, st):
    """What turns a fixed L shelf's stored height (its underside above
    the unit's bottom) into the height of its top off the floor - the
    figure the elevations print for a fixed shelf."""
    return float(root.matrix_world.translation.z) + st


class hb_closets_OT_l_divider_prompts(bpy.types.Operator):
    """Where a fixed L shelf stands in its corner"""
    bl_idname = "hb_closets.l_divider_prompts"
    bl_label = "Fixed L Shelf Properties"
    bl_options = {'UNDO'}

    target_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    height: bpy.props.FloatProperty(
        name="Height",
        description="Height of the top of the shelf off the floor",
        default=0.0, min=0.0, unit='LENGTH', precision=4,
        options={'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and bool(obj.get(types_closets.PROP_L_DIVIDER))

    def invoke(self, context, event):
        shelf = context.active_object
        root = types_closets.find_starter_root(shelf)
        if root is None:
            return {'CANCELLED'}
        self.target_name = shelf.name
        st = types_closets.run_sizes(root).shelf_thickness
        self.height = (float(shelf.get(types_closets.PROP_L_DIVIDER_Z, 0.0))
                       + _l_divider_world_offset(root, st))
        return context.window_manager.invoke_props_dialog(
            self, width=300, confirm_text="Done")

    def _apply(self):
        shelf = bpy.data.objects.get(self.target_name)
        root = types_closets.find_starter_root(shelf) if shelf else None
        if root is None:
            return
        st = types_closets.run_sizes(root).shelf_thickness
        z = self.height - _l_divider_world_offset(root, st)
        lo, hi = types_closets.l_divider_bounds(shelf)
        z = types_closets.snap_l_divider_z(root, max(lo, min(z, hi)), lo, hi)
        if abs(float(shelf.get(types_closets.PROP_L_DIVIDER_Z, 0.0)) - z) > 1e-6:
            types_closets.set_l_divider_z(shelf, z, snap=True)
        # The field shows the hole the shelf went to.
        self.height = z + _l_divider_world_offset(root, st)

    def check(self, context):
        self._apply()
        return True

    def draw(self, context):
        self.layout.prop(self, 'height')

    def execute(self, context):
        self._apply()
        shelf = bpy.data.objects.get(self.target_name)
        root = types_closets.find_starter_root(shelf) if shelf else None
        if root is not None:
            _apply_finish(root)
        _redraw_viewports(context)
        return {'FINISHED'}


class hb_closets_OT_remove_l_divider(bpy.types.Operator):
    """Take this fixed L shelf out. The openings above and below it
    become one, keeping what the lower one held"""
    bl_idname = "hb_closets.remove_l_divider"
    bl_label = "Remove Fixed L Shelf"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and bool(obj.get(types_closets.PROP_L_DIVIDER))

    def execute(self, context):
        shelf = context.active_object
        root = types_closets.find_starter_root(shelf)
        types_closets.remove_l_divider(shelf)
        if root is not None:
            _apply_finish(root)
        _redraw_viewports(context)
        return {'FINISHED'}


class _IslandDialogDims:
    """Temporary dimensions shown while an island's Starter Properties
    dialog is open (the reference drew wall-to-island and width/depth dims for
    the life of its island prompts): the clearance from each face out
    to the nearest wall or closet, measured the way placement measures
    it (_island_clearances), and the island's width and depth. Nothing
    is added to the scene - they are drawn by the placement dimension
    drawer from a handler that lives only as long as the dialog."""

    _active = None

    def __init__(self, root):
        # Held by session uid rather than name: the dialog can rename
        # the island while it is open.
        self.root_uid = root.session_uid
        self._root = root
        self._placement_dim_specs = []
        self._sig = None
        self._handle = None

    def _find_root(self):
        try:
            if self._root is not None \
                    and self._root.session_uid == self.root_uid:
                return self._root
        except ReferenceError:
            pass
        self._root = next((o for o in bpy.data.objects
                           if o.session_uid == self.root_uid), None)
        return self._root

    @classmethod
    def start(cls, root):
        cls.stop()
        dims = cls(root)
        dims._handle = bpy.types.SpaceView3D.draw_handler_add(
            cls._draw, (), 'WINDOW', 'POST_PIXEL')
        cls._active = dims
        _redraw_viewports(bpy.context)

    @classmethod
    def stop(cls):
        dims = cls._active
        cls._active = None
        if dims is not None and dims._handle is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(
                    dims._handle, 'WINDOW')
            except Exception:
                pass
            _redraw_viewports(bpy.context)

    @classmethod
    def _draw(cls):
        dims = cls._active
        if dims is None:
            return
        try:
            dims._refresh(bpy.context)
            hb_placement.draw_placement_dimensions(dims, bpy.context)
        except Exception:
            pass

    def _refresh(self, context):
        root = self._find_root()
        if root is None:
            self._placement_dim_specs = []
            return
        sp = root.hb_closet_starter
        mw = root.matrix_world
        sig = (tuple(round(v, 5) for row in mw for v in row),
               round(sp.width, 5), round(sp.depth, 5),
               round(sp.height, 5))
        if sig == self._sig:
            return
        self._sig = sig
        w, d, h = float(sp.width), float(sp.depth), float(sp.height)
        z0 = float(mw.translation.z)
        us = context.scene.unit_settings
        specs = []
        x_axis = (mw.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
        y_axis = (mw.to_3x3() @ Vector((0.0, 1.0, 0.0))).normalized()
        centers = {'FRONT': (Vector((w / 2.0, -d, 0.0)), -y_axis),
                   'BACK': (Vector((w / 2.0, 0.0, 0.0)), y_axis),
                   'LEFT': (Vector((0.0, -d / 2.0, 0.0)), -x_axis),
                   'RIGHT': (Vector((w, -d / 2.0, 0.0)), x_axis)}
        clearances = _island_clearances(root, w, d, z0, h, context.scene)
        z_dim = z0 + units.inch(1.0)
        for side, (local, normal) in centers.items():
            entry = clearances.get(side)
            if entry is None:
                continue
            dist = entry[0]
            s = mw @ local
            e = s + normal * dist
            s.z = e.z = z_dim
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(us, dist), None))
        z_top = z0 + h + units.inch(4.0)
        for a, b, value in (((0.0, 0.0), (w, 0.0), w),
                            ((w, 0.0), (w, -d), d)):
            s = mw @ Vector((a[0], a[1], 0.0))
            e = mw @ Vector((b[0], b[1], 0.0))
            s.z = e.z = z_top
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(us, value), None))
        self._placement_dim_specs = specs


def _is_island_root(root):
    cls = types_closets.WRAP_CLASS_REGISTRY.get(root.get('CLASS_NAME', ''))
    return cls is not None and issubclass(
        cls, types_closets.IslandClosetStarter)


class hb_closets_OT_starter_prompts(bpy.types.Operator):
    """Edit the active starter's sizes and options."""
    bl_idname = "hb_closets.starter_prompts"
    bl_label = "Closet Starter Properties"
    bl_options = {'UNDO'}

    # A corner unit or corner filler has no bays to carry its mounting,
    # so the dialog carries it (reference Is Floor Mounted / Is Hanging).
    is_floor_mounted: _corner_floor_prop()  # type: ignore
    hanging_height: _corner_hang_prop()  # type: ignore
    hanging_height_preset: _corner_hang_preset_prop()  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.find_starter_root(context.active_object) is not None

    @staticmethod
    def _corner_unit(context):
        root = types_closets.find_starter_root(context.active_object)
        if root is None:
            return None
        cls = types_closets.WRAP_CLASS_REGISTRY.get(
            root.get('CLASS_NAME', ''))
        return root if getattr(cls, 'is_corner', False) else None

    def invoke(self, context, event):
        root = types_closets.find_starter_root(context.active_object)
        if root is not None:
            sp = root.hb_closet_starter
            _sync_height_dropdown(sp)
            _sync_kick_dropdown(sp)
            # The reference's Overall Height padlock opens closed each session, on
            # the run height (written as storage, so nothing is applied).
            sp['set_all_heights'] = False
            key = const.nearest_panel_height_key(sp.height)
            if key:
                _set_enum_silent(sp, 'overall_height_preset', key)
            # A new dialog session: a rail height typed in an earlier
            # one gives way when a height changes in this one.
            root['hb_rail_typed'] = False
            for bay in _starter_bays(root):
                _sync_height_dropdown(bay.hb_closet_bay)
            # An island shows its clearances to the walls and its
            # width and depth while the dialog is open (as in the reference).
            if _is_island_root(root):
                _IslandDialogDims.start(root)
            else:
                _IslandDialogDims.stop()
        corner = self._corner_unit(context)
        if corner is not None:
            _corner_mount_load(self, corner)
        return context.window_manager.invoke_props_dialog(self, width=560)

    def cancel(self, context):
        _IslandDialogDims.stop()

    def check(self, context):
        corner = self._corner_unit(context)
        if corner is None:
            return False
        _corner_mount_check(self, corner)
        return True

    def _draw_location(self, col, root, sp):
        """Where the unit sits, beside its dimensions on every tab, the
        way the prior library laid the dialog out. On a wall X reads from
        the left end of the side of the wall it is on (so a unit on the
        back of a wall still counts from its own left); a free-standing
        unit gets its turn as well."""
        from .. import props_closets
        on_wall = props_closets.starter_wall(root) is not None
        col.label(text="Location:")
        if on_wall:
            col.prop(sp, 'wall_offset', text="X")
        else:
            col.prop(root, 'location', index=0, text="X")
        col.prop(root, 'location', index=1, text="Y")
        col.prop(root, 'location', index=2, text="Z")
        if not on_wall:
            col.prop(root, 'rotation_euler', index=2, text="Z Rotation")

    # -- tab bodies ---------------------------------------------------
    def _draw_sizes(self, layout, root, sp, bays, is_corner, is_filler):
        if is_filler:
            # A filler has two boards and a top and nothing else, so
            # what it is cut to is the whole of its sizes page.
            box = layout.box()
            box.label(text="Filler", icon='MESH_PLANE')
            col = box.column(align=True)
            col.prop(sp, 'filler_left_width')
            col.prop(sp, 'filler_right_width')
            _corner_mount_draw(box, self, hanging_box=True)
            return
        if is_corner:
            box = layout.box()
            box.label(text="Corner", icon='MOD_BEVEL')
            _corner_mount_draw(box, self)
            col = box.column(align=True)
            col.prop(sp, 'l_left_depth')
            col.prop(sp, 'l_right_depth')
            col = box.column(align=True)
            col.prop(sp, 'l_interior')
            if sp.l_interior in ('ADJ', 'LOCK'):
                col.prop(sp, 'l_shelf_qty')
            elif sp.l_interior in ('ROD', 'DOUBLE'):
                # A rod runs along one wing rather than turning the
                # corner, so which wing is the question.
                col.prop(sp, 'l_rod_on_left')
                if sp.l_interior == 'DOUBLE':
                    col.prop(sp, 'l_top_opening_height')
            warning = root.get(types_closets.PROP_ACCESSORY_WARNING, '')
            if warning:
                sub = box.box()
                sub.label(text=warning, icon='ERROR')
            col = box.column(align=True)
            col.prop(sp, 'l_back_width')
            col.prop(sp, 'l_flip_partition')
            col = box.column(align=True)
            col.prop(sp, 'l_use_radius')
            sub = col.column(align=True)
            sub.enabled = sp.l_use_radius
            sub.prop(sp, 'l_corner_radius')
            row = sub.row(align=True)
            row.prop(sp, 'l_radius_top', text="Top")
            row.prop(sp, 'l_radius_shelves', text="Shelves")
            row.prop(sp, 'l_radius_bottom', text="Bottom")
        if not bays:
            return
        box = layout.box()
        box.label(text="Bays", icon='MOD_ARRAY')
        row = box.row(align=True)
        row.label(text="Bay")
        row.label(text="Width")
        row.label(text="Height")
        row.label(text="Depth")
        row.label(text="Mounting")
        set_all = (_has_hang_line(sp, is_corner, is_filler)
                   and sp.set_all_heights)
        for bay in bays:
            bp = bay.hb_closet_bay
            row = box.row(align=True)
            row.label(text=str(bp.bay_index + 1))
            # All three sizes read the same way: the field is quiet
            # while the run owns the value, and the padlock hands it to
            # this bay. A bay holding its own width keeps it while the
            # rest of the run is redistributed to fill the run width; a
            # bay holding its own height or depth keeps that while the
            # run size changes.
            _width_field(row, bay)
            if set_all:
                # Overall Height owns every bay's height while its
                # padlock is open, so each reads it back (as in the reference).
                sub = row.row(align=True)
                sub.enabled = False
                sub.prop(bp, 'height', text="")
                sub.label(text="", icon='BLANK1')
            elif bp.unlock_height:
                # A bay's own height is picked off the 32mm list, as
                # the bay dialog offers it.
                _locked_field(row, bp, 'height_preset', 'unlock_height')
            else:
                _locked_field(row, bp, 'height', 'unlock_height')
            _locked_field(row, bp, 'depth', 'unlock_depth')
            row.prop(bp, 'floor_mounted', toggle=True,
                     text="Floor" if bp.floor_mounted else "Hanging",
                     icon=('TRIA_DOWN_BAR' if bp.floor_mounted
                           else 'TRIA_UP_BAR'))

    def _draw_construction(self, context, layout, root, sp, bays, cls,
                           is_corner):
        # The sections read down the closet the way the closet stands:
        # what happens at the top first - the accent shelf, then the
        # hang rail it mounts by - the panels and what hangs on them in
        # the middle, and the floor - insets, then the toe kick - last.
        # Per Bay stands between the middle and the floor. A corner
        # unit builds its own L-shaped accent shelf, so it gets the
        # section too; a corner filler has no accent shelf to build.
        box = None
        if not getattr(cls, 'is_filler', False):
            box = _section(layout, sp, 'show_top', "Top")
        if box is not None:
            col = box.column(align=True)
            col.prop(sp, 'add_top_accent_shelf')
            sub = col.column(align=True)
            sub.enabled = sp.add_top_accent_shelf
            sub.prop(sp, 'top_accent_overhang')
            sub.prop(sp, 'top_accent_set_sides')
            row = sub.row(align=True)
            row.enabled = sp.top_accent_set_sides
            row.prop(sp, 'top_accent_overhang_left')
            row.prop(sp, 'top_accent_overhang_right')

        if getattr(cls, 'has_hang_rail', False):
            box = _section(layout, sp, 'show_hang_rail', "Hang Rail")
            if box is not None:
                col = box.column(align=True)
                col.prop(sp, 'remove_hang_rail')
                sub = col.column(align=True)
                sub.enabled = not sp.remove_hang_rail
                row = sub.row(align=True)
                row.prop(sp, 'extend_hang_rail_left', text="Extend Left")
                row.prop(sp, 'extend_hang_rail_right',
                         text="Extend Right")
                sub.prop(sp, 'use_one_hang_rail_height')
                row = sub.row(align=True)
                row.enabled = sp.use_one_hang_rail_height
                row.prop(sp, 'hang_rail_height_location')

        # Everything that acts on a panel, in one place: what each end
        # panel is - finished, turned off, drilled through, dressed
        # with a filler or a batten, bridged to a neighbour - and then
        # what reaches every panel in the run. A corner has an end
        # panel on each wing too, so the three flags that act on an
        # end panel reach it. Which wing is Left and which is Right
        # follows the walls - the left wing is the one along the side
        # wall - and is the same pairing the hang rail covers already
        # read. What a corner has no use for is the wall filler, the
        # batten and the bridge: all three want a neighbouring run to
        # sit against.
        box = _section(layout, sp, 'show_panels', "Partitions")
        if box is not None:
            row = box.row()
            for side, cap in (('left', "Left"), ('right', "Right")):
                col = row.column(align=True)
                col.label(text=cap)
                if not is_corner:
                    col.prop(sp, f'{side}_side_wall_filler',
                             text="Wall Filler")
                    col.prop(sp, f'include_batten_{side}',
                             text="Batten")
                    col.separator()
                col.prop(sp, f'turn_off_{side}_panel',
                         text="Turn Off Partition")
                col.prop(sp, f'{side}_finished_end',
                         text="Finished End")
                col.prop(sp, f'drill_through_{side}',
                         text="Drill Through")
                if not is_corner:
                    col.separator()
                    col.prop(sp, f'bridge_{side}', text="Bridge")
                    sub = col.column(align=True)
                    sub.enabled = getattr(sp, f'bridge_{side}')
                    sub.prop(sp, f'bridge_{side}_width',
                             text="Shelf Width")
                    sub.prop(sp, f'include_bottom_bridge_{side}',
                             text="Bottom Bridge")
            # The extension drops hanging panels past the bottom of
            # their section so they finish alongside whatever sits
            # below - every panel, not just the ends. It only reaches
            # hanging panels, which is why it lives here rather than
            # with the countertop.
            box.separator()
            sub = box.column(align=True)
            sub.prop(sp, 'extend_panels_to_countertop')
            row = sub.row(align=True)
            row.enabled = sp.extend_panels_to_countertop
            row.prop(sp, 'extend_panel_amount')

        if getattr(cls, 'has_applied_back', False):
            box = _section(layout, sp, 'show_applied_back', "Applied Back")
            if box is not None:
                col = box.column(align=True)
                col.prop(sp, 'back_to_floor')
                col.prop(sp, 'applied_back_overlay')

        if is_corner:
            box = _section(layout, sp, 'show_corner', "Corner")
            if box is not None:
                col = box.column(align=True)
                col.prop(sp, 'l_add_cleat')

        # Thicknesses and front hanging figures are deliberately not
        # here: they are the room's, set in the library's Options
        # (thicknesses under Sizes, front gaps and overlays under
        # Doors & Drawer Fronts). This dialog is one run's build.
        if bays:
            box = _section(layout, sp, 'show_per_bay', "Per Bay")
            if box is not None:
                rows = [('remove_bottom', "Remove Bottom", 0, None),
                        ('remove_cleat', "Remove Cleat", 0, None)]
                # A double panel stands at a junction between two bays,
                # so the last bay has none to offer.
                if len(bays) > 1:
                    rows.append(('double_panel_right', "Double Partition",
                                 0, len(bays) - 2))
                _bay_grid(box, bays, rows)

        # Both insets act on parts a floor bay has and a hanging bay does
        # not, so say so rather than letting them read as run-wide.
        box = _section(layout, sp, 'show_insets', "Insets")
        if box is not None:
            col = box.column(align=True)
            col.prop(sp, 'inset_bottom')
            col.prop(sp, 'inset_cleat')
            box.label(text="Floor bays only", icon='INFO')
            # The other side of the same question: a hanging bay has no
            # floor under it, so its load can be carried on a cleat.
            if any(not b.hb_closet_bay.floor_mounted for b in bays):
                box.prop(sp, 'bottom_cleat')

        box = _section(layout, sp, 'show_toe_kick', "Toe Kick")
        if box is not None:
            col = box.column(align=True)
            col.prop(sp, 'toe_kick_height_preset')
            if sp.toe_kick_height_preset == 'CUSTOM':
                col.prop(sp, 'toe_kick_height')
            col.prop(sp, 'toe_kick_setback')

    def _draw_countertop(self, layout, root, sp):
        layout.prop(sp, 'include_countertop')
        col = layout.column()
        col.enabled = sp.include_countertop

        box = col.box()
        box.label(text="Countertop", icon='MESH_PLANE')
        sub = box.column(align=True)
        # Fixed by what the top is made of (Countertops in the room
        # options), so it is said rather than offered.
        sub.label(text="Thickness: %s" % types_closets._in_str(
            sp.countertop_thickness))
        sub = box.column(align=True)
        sub.label(text="Overhang")
        row = sub.row(align=True)
        row.prop(sp, 'countertop_overhang_front')
        row.prop(sp, 'countertop_overhang_rear')
        row = sub.row(align=True)
        row.prop(sp, 'countertop_overhang_left')
        row.prop(sp, 'countertop_overhang_right')
        sub = box.column(align=True)
        row = sub.row(align=True)
        row.prop(sp, 'countertop_left_finished_end', text="Left Finished End")
        row.prop(sp, 'countertop_right_finished_end',
                 text="Right Finished End")
        # Only an exposed end has corners to round, so the option sits
        # under the two ends rather than on its own.
        row = sub.row(align=True)
        row.enabled = (sp.countertop_left_finished_end
                       or sp.countertop_right_finished_end)
        row.prop(sp, 'countertop_radius_finished_ends', text="Radius")

        box = col.box()
        box.label(text="Backsplash", icon='MESH_PLANE')
        sub = box.column(align=True)
        sub.prop(sp, 'include_backsplash')
        row = sub.row(align=True)
        row.enabled = sp.include_backsplash
        row.prop(sp, 'backsplash_height')

    def draw(self, context):
        layout = self.layout
        root = types_closets.find_starter_root(context.active_object)
        if root is None:
            layout.label(text="No closet starter selected", icon='INFO')
            return
        sp = root.hb_closet_starter
        cls = types_closets.WRAP_CLASS_REGISTRY.get(
            root.get('CLASS_NAME', ''), types_closets.ClosetStarter)
        is_corner = getattr(cls, 'is_corner', False)
        is_filler = bool(getattr(cls, 'is_filler', False))
        bays = _starter_bays(root)

        # Overall size stays visible on every tab - it is what people
        # come here to change most often. The name is a field rather
        # than a caption, the way the face frame dialog heads itself,
        # so a run can be named where it is edited.
        box = layout.box()
        # The starter's hide toggle beside its name, as the reference's starter
        # prompts had it.
        row = box.row(align=True)
        row.prop(root, 'name', text="", icon='OUTLINER_OB_LATTICE')
        row.prop(root, 'hide_viewport', text="")
        split = box.split(factor=0.55)
        col = split.column(align=True)
        col.label(text="Dimensions:")
        col.prop(sp, 'width')
        # The run height and depth carry to every bay that has not been
        # handed one of its own. The Bays table is where a bay takes a
        # size over, and where it gives it back.
        if _has_hang_line(sp, is_corner, is_filler):
            # The reference's pair on a run that hangs: Overall Height behind its
            # padlock writes one height to every bay, and the Hanging
            # Height below moves the hang line alone.
            row = col.row(align=True)
            row.prop(sp, 'set_all_heights', text="",
                     icon=('UNLOCKED' if sp.set_all_heights
                           else 'LOCKED'))
            if sp.set_all_heights:
                row.prop(sp, 'overall_height_preset', text="")
            else:
                row.label(text="Set Height Below")
        else:
            col.prop(sp, 'height_preset', text="Height")
            if sp.height_preset == 'CUSTOM':
                col.prop(sp, 'height', text="Custom Height")
        col.prop(sp, 'depth')
        self._draw_location(split.column(align=True), root, sp)
        if _has_hang_line(sp, is_corner, is_filler):
            row = box.row()
            row.label(text="Hanging Height:")
            row.prop(sp, 'hanging_height_preset', text="")
            if sp.hanging_height_preset == 'CUSTOM':
                # Off the 32mm steps: said rather than typed, as the
                # run height is not the hang line on a Hanging run.
                from .. import props_closets
                row.label(text=types_closets._in_str(
                    props_closets.hang_line(sp)))

        # A countertop belongs to a unit that has a top to sit on - a
        # base run or an island. A tall or hanging unit finishes at its
        # own top shelf, and a corner unit has no run to cap, so neither
        # is offered the tab at all.
        has_countertop = getattr(cls, 'has_countertop', False)
        row = layout.row(align=True)
        row.prop_enum(sp, 'prompt_tab', 'SIZES')
        row.prop_enum(sp, 'prompt_tab', 'CONSTRUCTION')
        if has_countertop:
            row.prop_enum(sp, 'prompt_tab', 'COUNTERTOP')

        tab = sp.prompt_tab
        if tab == 'COUNTERTOP' and not has_countertop:
            tab = 'SIZES'
        if tab == 'CONSTRUCTION':
            self._draw_construction(context, layout, root, sp, bays, cls,
                                    is_corner)
        elif tab == 'COUNTERTOP':
            self._draw_countertop(layout, root, sp)
        else:
            self._draw_sizes(layout, root, sp, bays, is_corner, is_filler)

    def execute(self, context):
        _IslandDialogDims.stop()
        return {'FINISHED'}


def _bay_split_shelves(bay, side='FRONT'):
    """A bay's committed splitting shelves on one side, lowest first.
    These are the shelves that divide the bay into openings; a shelf
    still being previewed is not one of them yet."""
    shelves = [c for c in bay.children
               if c.get('hb_part_role') == types_closets.PART_ROLE_FIXED_SHELF
               and c.get(types_closets.PROP_OPENING_SIDE, 'FRONT') == side
               and not c.get('hb_preview')]
    shelves.sort(key=lambda o: float(o.get('hb_z_offset', 0.0)))
    return shelves


def _bay_top_opening(bay, side='FRONT'):
    """The opening standing above every splitting shelf in a bay."""
    openings = sorted(
        [c for c in bay.children
         if c.get(types_closets.TAG_OPENING_CAGE)
         and c.get(types_closets.PROP_OPENING_SIDE, 'FRONT') == side],
        key=lambda o: o.get('hb_opening_index', 0))
    return openings[-1] if openings else None


def _double_hang_lower_rod(bay, side='FRONT'):
    """The lower of the two rods of a double hang that has no shelf
    between them, or None where the bay is not one.

    A bay with a shelf splitting it is measured by that shelf instead,
    so this only answers for the one that has none."""
    if _bay_split_shelves(bay, side):
        return None
    openings = [c for c in bay.children
                if c.get(types_closets.TAG_OPENING_CAGE)
                and c.get(types_closets.PROP_OPENING_SIDE, 'FRONT') == side]
    if len(openings) != 1:
        return None
    rods = [c for c in openings[0].children
            if c.get('hb_part_role') == types_closets.PART_ROLE_ROD]
    if len(rods) < 2:
        return None
    rods.sort(key=lambda o: o.location.z)
    return rods[0]


def _top_opening_height(bay, side='FRONT'):
    """How tall the top opening of a bay currently measures.

    Where a shelf splits the bay that is the opening standing above
    every one of them. A double hang has no shelf to measure from, so
    what is measured there is the room the upper hang takes: the top of
    the opening down to the rod hanging under it. None where the bay is
    neither."""
    if not _bay_split_shelves(bay, side):
        rod = _double_hang_lower_rod(bay, side)
        if rod is None or rod.parent is None:
            return None
        try:
            interior_h = float(
                hb_types.GeoNodeCage(rod.parent).get_input('Dim Z'))
        except Exception:
            return None
        return max(0.0, interior_h - float(rod.location.z)
                   - const.ROD_TOP_OFFSET)
    opening = _bay_top_opening(bay, side)
    if opening is None:
        return None
    try:
        return abs(float(hb_types.GeoNodeCage(opening).get_input('Dim Z')))
    except Exception:
        return None


def _bottom_opening_height(bay, side='FRONT'):
    """How tall the bottom opening of a bay measures - the one under
    every splitting shelf, or in a double hang the room the lower hang
    takes up to the line the upper one finishes at. None wherever
    _top_opening_height has nothing to read either. Shown read-only
    beside the top opening height, as the reference did."""
    if not _bay_split_shelves(bay, side):
        rod = _double_hang_lower_rod(bay, side)
        if rod is None:
            return None
        return max(0.0, float(rod.location.z) + const.ROD_TOP_OFFSET)
    openings = sorted(
        [c for c in bay.children
         if c.get(types_closets.TAG_OPENING_CAGE)
         and c.get(types_closets.PROP_OPENING_SIDE, 'FRONT') == side],
        key=lambda o: o.get('hb_opening_index', 0))
    if not openings:
        return None
    try:
        return abs(float(
            hb_types.GeoNodeCage(openings[0]).get_input('Dim Z')))
    except Exception:
        return None


# Live dialogs. The opening and bay dialogs apply each change as it is
# made so the closet updates while the dialog is open, and however the
# dialog is closed - Done, Cancel, Esc or a click away - what is on
# screen is kept: Blender reports all of those but Done the same way,
# so they cannot be told apart. Putting things back is the dialog's own
# Revert Changes button. What was there when the dialog opened is kept
# on the operator (as JSON in a hidden property - a Python attribute
# does not survive between the dialog's calls) for that button.
_LIVE_PROP_TYPES = {'BOOLEAN', 'INT', 'FLOAT', 'STRING', 'ENUM'}
_LIVE_SKIP_PROPS = {'rna_type', 'name', 'tab', 'live', 'orig_state',
                    'applied_sig', 'target_name', 'revert_changes'}


def _live_revert_prop():
    return bpy.props.BoolProperty(
        name="Revert Changes",
        description="Put everything in this dialog back the way it was "
                    "when the dialog was opened",
        default=False, options={'SKIP_SAVE'})


def _draw_revert(layout, op):
    row = layout.row()
    row.prop(op, 'revert_changes', toggle=True, icon='LOOP_BACK')


def _keep_live_changes(op, label):
    """The dialog closed without Done: what was applied stays, so it
    gets its own undo step like any other edit."""
    if not op.live:
        return
    op.live = False
    try:
        bpy.ops.ed.undo_push(message=label)
    except Exception:
        pass


def _pg_snapshot(pg):
    """{name: [value, is_set]} for a PropertyGroup's plain properties."""
    out = {}
    for prop in pg.bl_rna.properties:
        name = prop.identifier
        if name in _LIVE_SKIP_PROPS or prop.type not in _LIVE_PROP_TYPES:
            continue
        if prop.is_readonly:
            continue
        if prop.type == 'ENUM' and prop.is_enum_flag:
            value = sorted(getattr(pg, name))
        elif getattr(prop, 'is_array', False):
            value = list(getattr(pg, name))
        else:
            value = getattr(pg, name)
        out[name] = [value, bool(pg.is_property_set(name))]
    return out


def _pg_restore(pg, snap):
    """Write a _pg_snapshot back. Callers hold the run's recalc."""
    for name, (value, was_set) in snap.items():
        try:
            if not was_set:
                pg.property_unset(name)
                continue
            prop = pg.bl_rna.properties[name]
            if prop.type == 'ENUM' and prop.is_enum_flag:
                value = set(value)
            current = getattr(pg, name)
            if isinstance(value, list):
                current = list(current)
            if current != value:
                setattr(pg, name, value)
        except Exception:
            pass


def _operator_signature(op):
    """The dialog's values as a string, to tell a real change from a
    redraw (a tab switch also calls check)."""
    vals = {}
    for name in getattr(type(op), '__annotations__', {}):
        if name in _LIVE_SKIP_PROPS:
            continue
        value = getattr(op, name, None)
        if value is not None and not isinstance(
                value, (str, int, float, bool)):
            value = list(value) if not isinstance(value, set) \
                else sorted(value)
        vals[name] = value
    return json.dumps(vals, sort_keys=True)


class hb_closets_OT_bay_prompts(bpy.types.Operator):
    """Edit the active bay's overrides (width/height/depth/mounting)."""
    bl_idname = "hb_closets.bay_prompts"
    bl_label = "Closet Bay Properties"
    bl_options = {'UNDO'}

    # How tall the bay's top opening reads. Where a shelf splits the
    # bay, typing a height here moves that shelf; everything below it
    # stays where the user put it and the openings under it keep their
    # contents. In a double hang there is no shelf, so it moves the rod
    # the upper hang finishes at instead.
    # The standard opening heights, with a typed height for an opening
    # that is not on the ladder - a shelf or a rod dragged by hand can
    # leave one anywhere, and the dialog has to show what is there.
    top_opening_preset: bpy.props.EnumProperty(
        name="Top Opening Height",
        description="Height of this bay's top opening. Changing it "
                    "moves the shelf under that opening, or in a "
                    "double hang the rod the upper hang finishes at",
        items=const.OPENING_HEIGHT_ITEMS + [
            ('CUSTOM', "Custom", "Type a height of your own")],
        default=const.TOP_OPENING_HEIGHT_KEY)  # type: ignore
    top_opening_height: bpy.props.FloatProperty(
        name="Custom Height",
        description="Height of the top opening when it is not one of "
                    "the standard heights",
        default=const.TOP_SHELF_OPENING_HEIGHT,
        min=units.inch(1.0), unit='LENGTH', precision=4)  # type: ignore

    # Live editing state. The bay's own fields are drawn straight off
    # the bay and apply as they change; the top opening height is the
    # dialog's, so check() applies it, and backing out puts the shelf
    # (or rod) it moved back where it was.
    live: bpy.props.BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    orig_state: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    target_name: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    revert_changes: _live_revert_prop()  # type: ignore

    def _target(self, context):
        obj = (bpy.data.objects.get(self.target_name)
               if self.target_name else None)
        if obj is not None:
            return obj
        return types_closets.find_bay_cage(context.active_object)

    def _load_fields(self, bay):
        """Read the dialog's own fields off the bay."""
        _sync_height_dropdown(bay.hb_closet_bay)
        height = _top_opening_height(bay)
        if height is not None:
            self.top_opening_height = height
            self.top_opening_preset = (
                const.nearest_opening_height_key(height) or 'CUSTOM')

    @classmethod
    def poll(cls, context):
        return types_closets.find_bay_cage(context.active_object) is not None

    def invoke(self, context, event):
        bay = types_closets.find_bay_cage(context.active_object)
        self.target_name = bay.name if bay is not None else ""
        if bay is not None:
            self._load_fields(bay)
            # A new dialog session: a bay height changed here moves a
            # one-height hang rail again (types_closets
            # _one_hang_rail_height).
            root = types_closets.find_starter_root(bay)
            if root is not None:
                root['hb_rail_typed'] = False
            parts = list(_bay_split_shelves(bay))
            rod = _double_hang_lower_rod(bay)
            if rod is not None:
                parts.append(rod)
            self.orig_state = json.dumps({
                'bay': _pg_snapshot(bay.hb_closet_bay),
                'parts': [[o.name, float(o.get('hb_z_offset', 0.0)),
                           int(o.get('hb_anchor_top', 0))] for o in parts],
            })
            self.live = True
        return context.window_manager.invoke_props_dialog(
            self, width=380, confirm_text="Done")

    def check(self, context):
        """Apply the top opening height as it changes, or put the bay
        back when Revert Changes is pressed."""
        if not self.live:
            return False
        if self.revert_changes:
            self.revert_changes = False
            self._revert(context)
            bay = self._target(context)
            if bay is not None:
                self._load_fields(bay)
            return True
        self._apply(context)
        return True

    def cancel(self, context):
        _keep_live_changes(self, "Closet Bay Properties")

    def _revert(self, context):
        """Put the bay and the shelf or rod the top opening height moved
        back the way the dialog found them."""
        if not self.orig_state:
            return
        bay = self._target(context)
        if bay is None:
            return
        state = json.loads(self.orig_state)
        with types_closets.suspend_recalc():
            _pg_restore(bay.hb_closet_bay, state['bay'])
            for name, z, anchor in state['parts']:
                obj = bpy.data.objects.get(name)
                if obj is not None:
                    obj['hb_z_offset'] = float(z)
                    obj['hb_anchor_top'] = int(anchor)
        root = types_closets.find_starter_root(bay)
        if root is not None:
            types_closets.recalculate_closet_starter(root)

    def draw(self, context):
        layout = self.layout
        bay = self._target(context)
        if bay is None:
            return
        bp = bay.hb_closet_bay
        root = types_closets.find_starter_root(bay)
        sp = root.hb_closet_starter if root is not None else None
        bay_count = len(_starter_bays(root)) if root is not None else 1

        box = layout.box()
        box.label(text="Bay %d" % (bp.bay_index + 1), icon='MOD_ARRAY')
        col = box.column(align=True)
        _width_field(col, bay, text="Width")
        # Height and depth follow the run until the padlock hands one of
        # them to this bay, so both stay quiet until it does. The custom
        # height only has somewhere to go once the bay owns its height.
        _locked_field(col, bp, 'height_preset', 'unlock_height', text=None)
        if bp.unlock_height and bp.height_preset == 'CUSTOM':
            col.prop(bp, 'height', text="Custom Height")
        _locked_field(col, bp, 'depth', 'unlock_depth', text="Depth")

        box = layout.box()
        box.label(text="Construction", icon='SNAP_VERTEX')
        col = box.column(align=True)
        col.prop(bp, 'floor_mounted',
                 text="Floor Mounted" if bp.floor_mounted else "Hanging",
                 icon=('TRIA_DOWN_BAR' if bp.floor_mounted
                       else 'TRIA_UP_BAR'))
        col.prop(bp, 'remove_bottom')
        col.prop(bp, 'remove_cleat')
        # Only the mid-shelf configuration stands a cleat behind a
        # shelf, so the toggle only shows where there is one to remove.
        if any(c.get('hb_shelf_cleat') for c in bay.children):
            col.prop(bp, 'remove_shelf_cleat')
        # A double panel splits the junction this bay shares with the bay
        # on its right, so the last bay has nothing to double up on.
        if bp.bay_index < bay_count - 1:
            col.prop(bp, 'double_panel_right')
        col.separator()
        # Stacks on top of the starter's run-wide Inset Bottom, and like
        # it only means anything where there is a bottom shelf to set in.
        sub = col.column(align=True)
        sub.enabled = bp.floor_mounted and not bp.remove_bottom
        sub.prop(bp, 'bottom_shelf_inset')

        # Only a bay with a shelf across it has an opening above that
        # shelf to size. Which shelf that is depends on what the bay was
        # built as, so the field reads whichever one is highest rather
        # than belonging to any one configuration.
        if _top_opening_height(bay) is not None:
            box = layout.box()
            box.label(text="Openings", icon='MESH_GRID')
            row = box.row()
            row.label(text="Top Opening Height")
            row.prop(self, 'top_opening_preset', text="")
            if self.top_opening_preset == 'CUSTOM':
                box.prop(self, 'top_opening_height')
            # What is left under it, read-only: it follows the top
            # opening and the bay height rather than being set itself.
            bottom = _bottom_opening_height(bay)
            if bottom is not None:
                row = box.row()
                row.enabled = False
                row.label(text="Bottom Opening Height")
                row.label(text=units.unit_to_string(
                    context.scene.unit_settings, bottom))

        # A front across a whole bay has no opening dialog of its own,
        # so how far it is drawn standing open belongs here.
        if bp.door_swing:
            box = layout.box()
            box.label(text="Front", icon='MOD_SOLIDIFY')
            box.prop(bp, 'open_door')

        # The center back divides a double-sided island's two faces, so
        # it is only meaningful there.
        cls = types_closets.WRAP_CLASS_REGISTRY.get(
            root.get('CLASS_NAME', '') if root is not None else '',
            types_closets.ClosetStarter)
        if getattr(cls, 'is_double', False):
            box = layout.box()
            box.label(text="Center Back", icon='MESH_PLANE')
            col = box.column(align=True)
            col.prop(bp, 'include_center_back')
            sub = col.column(align=True)
            sub.enabled = not bp.include_center_back
            sub.prop(bp, 'center_back_location')
            # Only an older file can have the divider out; offered so it
            # can be put back, never to take one out.
            if bp.remove_center_back:
                col.prop(bp, 'remove_center_back')

        _draw_revert(layout, self)

    def _top_opening_target(self):
        """The height the dialog is asking the top opening to be."""
        if self.top_opening_preset == 'CUSTOM':
            return self.top_opening_height
        return const.opening_height(self.top_opening_preset)

    def execute(self, context):
        self.live = False
        return self._apply(context)

    def _apply(self, context):
        bay = self._target(context)
        if bay is None:
            return {'FINISHED'}
        # The top opening is as tall as the gap between the top shelf and
        # the top of the bay, so asking for a different height is asking
        # for that shelf to move by the difference. Working from the
        # difference rather than from the bay's interior height keeps
        # this honest whatever the run has done to the bay since.
        current = _top_opening_height(bay)
        target = self._top_opening_target()
        if current is not None and abs(current - target) > 1e-6:
            shelves = _bay_split_shelves(bay)
            if shelves:
                shelf = shelves[-1]
                below = (float(shelves[-2].get('hb_z_offset', 0.0))
                         if len(shelves) > 1 else 0.0)
                st = types_closets.run_sizes(bay).shelf_thickness
                floor = (below + (st if len(shelves) > 1 else 0.0)
                         + units.inch(1.0))
                z = float(shelf.get('hb_z_offset', 0.0)) + (current - target)
                shelf['hb_z_offset'] = float(max(floor, z))
            else:
                # A double hang finishes its upper hang at a rod rather
                # than a shelf, so the rod is what moves. It hangs from
                # the top of the opening the way the one above it does,
                # its own drop below the line asked for.
                rod = _double_hang_lower_rod(bay)
                if rod is not None:
                    rod['hb_z_offset'] = float(target + const.ROD_TOP_OFFSET)
                    rod['hb_anchor_top'] = 1
            root = types_closets.find_starter_root(bay)
            if root is not None:
                types_closets.recalculate_closet_starter(root)
        return {'FINISHED'}


def _opening_top(opening):
    """Bay-interior height of the top of an opening segment."""
    try:
        h = abs(float(hb_types.GeoNodeCage(opening).get_input('Dim Z')))
    except Exception:
        h = 0.0
    return float(opening.get('hb_seg_bottom', 0.0)) + h


def _fixed_shelf_openings(shelf):
    """(bay, opening below, opening above) for a committed fixed shelf
    standing in a bay, either opening None where there is none."""
    bay = types_closets.find_bay_cage(shelf)
    if bay is None:
        return None, None, None
    side = shelf.get(types_closets.PROP_OPENING_SIDE, 'FRONT')
    z = float(shelf.get('hb_z_offset', 0.0))
    st = types_closets.run_sizes(bay).shelf_thickness
    below = _opening_at_height(bay, side, z - 1e-4)
    above = _opening_at_height(bay, side, z + st + 1e-4)
    return bay, below, above


def _opening_seg_height(opening):
    if opening is None:
        return None
    try:
        return abs(float(hb_types.GeoNodeCage(opening).get_input('Dim Z')))
    except Exception:
        return None


class hb_closets_OT_fixed_shelf_prompts(bpy.types.Operator):
    """Size the openings either side of a fixed shelf: pick the height
    of the one above or of the one below from the standard opening
    heights and the shelf moves to suit, the other following (as the reference's
    Splitter Vertical Prompts)"""
    bl_idname = "hb_closets.fixed_shelf_prompts"
    bl_label = "Fixed Shelf Properties"
    bl_options = {'UNDO'}

    set_height_location: bpy.props.EnumProperty(
        name="Set Height Location",
        items=[('TOP', "Top", "Set the height of the opening above"),
               ('BOTTOM', "Bottom", "Set the height of the opening "
                                    "below")],
        default='TOP')  # type: ignore
    top_opening_preset: bpy.props.EnumProperty(
        name="Top Opening Height", items=_SPLITTER_HEIGHT_ITEMS,
        default=const.TOP_OPENING_HEIGHT_KEY)  # type: ignore
    top_opening_height: bpy.props.FloatProperty(
        name="Custom Height", default=const.TOP_SHELF_OPENING_HEIGHT,
        min=units.inch(1.0), unit='LENGTH', precision=4)  # type: ignore
    bottom_opening_preset: bpy.props.EnumProperty(
        name="Bottom Opening Height", items=_SPLITTER_HEIGHT_ITEMS,
        default=const.TOP_OPENING_HEIGHT_KEY)  # type: ignore
    bottom_opening_height: bpy.props.FloatProperty(
        name="Custom Height", default=const.TOP_SHELF_OPENING_HEIGHT,
        min=units.inch(1.0), unit='LENGTH', precision=4)  # type: ignore

    live: bpy.props.BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    orig_state: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    target_name: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    # The last request applied (_request), so only a new pick moves
    # the shelf.
    applied_req: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    revert_changes: _live_revert_prop()  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if (obj is None or obj.get('hb_part_role')
                != types_closets.PART_ROLE_FIXED_SHELF):
            return False
        if (obj.get('hb_l_index') is not None
                or obj.get(types_closets.PROP_DRAWER_CAP)
                or obj.get('hb_preview')):
            return False
        # Only a shelf the bay has adopted measures from the bay.
        return (obj.parent is not None
                and bool(obj.parent.get(types_closets.TAG_BAY_CAGE)))

    def _shelf(self):
        return bpy.data.objects.get(self.target_name)

    def _load_fields(self, shelf):
        _bay, below, above = _fixed_shelf_openings(shelf)
        for which, opening in (('top', above), ('bottom', below)):
            h = _opening_seg_height(opening)
            if h is None:
                continue
            setattr(self, which + '_opening_height', max(h, units.inch(1.0)))
            setattr(self, which + '_opening_preset',
                    const.nearest_opening_height_key(h) or 'CUSTOM')

    def invoke(self, context, event):
        shelf = context.active_object
        self.target_name = shelf.name
        self._load_fields(shelf)
        self.applied_req = self._request()
        self.orig_state = json.dumps(
            {'z': float(shelf.get('hb_z_offset', 0.0))})
        self.live = True
        return context.window_manager.invoke_props_dialog(
            self, width=320, confirm_text="Done")

    def _target(self, which):
        if getattr(self, which + '_opening_preset') == 'CUSTOM':
            return getattr(self, which + '_opening_height')
        return const.opening_height(getattr(self, which + '_opening_preset'))

    def _request(self):
        """What the dialog is asking for on the side it is set to: a
        mode switch, or a field already showing what is built, asks for
        nothing new."""
        which = 'top' if self.set_height_location == 'TOP' else 'bottom'
        return "%s|%s|%.6f" % (
            self.set_height_location,
            getattr(self, which + '_opening_preset'),
            getattr(self, which + '_opening_height'))

    def _apply(self, context):
        shelf = self._shelf()
        if shelf is None:
            return
        # Only a height the person picked moves the shelf. Loading the
        # fields or switching Top/Bottom re-reads what is built, and
        # snapping that to a preset would nudge the shelf for nothing.
        request = self._request()
        if request == self.applied_req:
            return
        if not self.applied_req.startswith(self.set_height_location + "|"):
            self.applied_req = request
            return
        self.applied_req = request
        bay, below, above = _fixed_shelf_openings(shelf)
        if bay is None:
            return
        st = types_closets.run_sizes(bay).shelf_thickness
        z = float(shelf.get('hb_z_offset', 0.0))
        if self.set_height_location == 'TOP':
            current = _opening_seg_height(above)
            if current is None:
                return
            new_z = z + (current - self._target('top'))
        else:
            current = _opening_seg_height(below)
            if current is None:
                return
            new_z = z + (self._target('bottom') - current)
        # Never through the shelf or bay floor below, nor the shelf or
        # bay top above: each opening keeps at least an inch.
        lo = (float(below.get('hb_seg_bottom', 0.0)) if below is not None
              else 0.0) + units.inch(1.0)
        # With no opening read above, nothing caps the move upward.
        hi = (_opening_top(above) - st - units.inch(1.0)
              if above is not None else float('inf'))
        new_z = min(max(new_z, lo), max(hi, lo))
        if abs(new_z - z) <= 1e-6:
            return
        shelf['hb_z_offset'] = float(new_z)
        root = types_closets.find_starter_root(bay)
        if root is not None:
            types_closets.recalculate_closet_starter(root)

    def check(self, context):
        if not self.live:
            return False
        shelf = self._shelf()
        if self.revert_changes:
            self.revert_changes = False
            if shelf is not None and self.orig_state:
                shelf['hb_z_offset'] = float(
                    json.loads(self.orig_state)['z'])
                root = types_closets.find_starter_root(shelf)
                if root is not None:
                    types_closets.recalculate_closet_starter(root)
                self._load_fields(shelf)
                self.applied_req = self._request()
            return True
        self._apply(context)
        # The opening not being set follows the shelf.
        if shelf is not None:
            other = ('bottom' if self.set_height_location == 'TOP'
                     else 'top')
            _bay, below, above = _fixed_shelf_openings(shelf)
            h = _opening_seg_height(below if other == 'bottom' else above)
            if h is not None:
                setattr(self, other + '_opening_height',
                        max(h, units.inch(1.0)))
                setattr(self, other + '_opening_preset',
                        const.nearest_opening_height_key(h) or 'CUSTOM')
        return True

    def cancel(self, context):
        _keep_live_changes(self, "Fixed Shelf Properties")

    def execute(self, context):
        self.live = False
        self._apply(context)
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        shelf = self._shelf()
        if shelf is None:
            layout.label(text="This shelf is gone")
            return
        _bay, below, above = _fixed_shelf_openings(shelf)
        us = context.scene.unit_settings
        box = layout.box()
        box.row().prop(self, 'set_height_location', expand=True)
        for which, label, opening in (('top', "Top", above),
                                      ('bottom', "Bottom", below)):
            row = box.row()
            row.label(text=label + " Opening Height:")
            mode = 'TOP' if which == 'top' else 'BOTTOM'
            if self.set_height_location == mode:
                row.prop(self, which + '_opening_preset', text="")
                if getattr(self, which + '_opening_preset') == 'CUSTOM':
                    box.prop(self, which + '_opening_height')
            else:
                h = _opening_seg_height(opening)
                sub = row.row()
                sub.enabled = False
                sub.label(text=units.unit_to_string(us, h)
                          if h is not None else "-")
        _draw_revert(layout, self)


# ---------------------------------------------------------------------------
# Opening properties
# ---------------------------------------------------------------------------
# What an opening can be filled with. One choice at a time - picking a
# different one replaces what is there, the same way Change Opening does.
_OPENING_FILL_ITEMS = [
    ('NONE', "Empty", "Nothing in this opening"),
    ('ADJ_SHELVES', "Adjustable Shelves", "Evenly spaced adjustable shelves"),
    ('DRAWERS', "Drawers", "A stack of drawer fronts and boxes"),
    ('CUBBIES', "Cubbies", "A grid of divided cubby holes"),
    ('ROLLOUTS', "Rollout Trays", "Pull-out trays on slides"),
    ('SLANTED_SHELVES', "Slanted Shoe Shelves",
     "Tilted shelves with a shoe fence across the front"),
]


def _opening_rods(opening):
    """The hang rods hanging straight off an opening, lowest first."""
    return sorted(
        [c for c in opening.children
         if c.get('hb_part_role') == types_closets.PART_ROLE_ROD],
        key=lambda o: float(o.get('hb_z_offset', 0.0)))


def _single_top_rod(opening):
    """The one rod hanging from an opening's top, when that is all there
    is. A pair of rods comes from the bay's configuration and no single
    distance from the top describes both, so the dialog leaves that
    field off rather than writing one of them over the other."""
    rods = _opening_rods(opening)
    if len(rods) == 1 and rods[0].get('hb_anchor_top'):
        return rods[0]
    return None


def _opening_fill(opening):
    """Which of the standard fills currently occupies an opening."""
    if int(opening.hb_closet_opening.drawer_qty):
        return 'DRAWERS'
    if int(opening.hb_closet_opening.rollout_qty):
        return 'ROLLOUTS'
    if int(opening.hb_closet_opening.slant_qty):
        return 'SLANTED_SHELVES'
    if (int(opening.hb_closet_opening.cubby_cols) > 1
            or int(opening.hb_closet_opening.cubby_rows) > 1):
        return 'CUBBIES'
    if int(opening.hb_closet_opening.adj_shelf_qty):
        return 'ADJ_SHELVES'
    return 'NONE'


def _opening_dims(opening):
    """(width, depth, height) of an opening cage, zeros when the cage
    has no geometry node inputs yet."""
    try:
        cage = types_closets.GeoNodeCage(opening)
        return (cage.get_input('Dim X'), cage.get_input('Dim Y'),
                cage.get_input('Dim Z'))
    except Exception:
        return (0.0, 0.0, 0.0)


def _side_overlay_options(opening, side):
    """(half, full, run) overlay figures for one side of an opening's
    front: a half overlay sharing the panel or shelf with the next
    front, a full overlay held back only by the side's reveal (reference
    Half Overlay Top/Bottom/Left/Right off), and what the run gives
    the side when the opening does not take it over."""
    run = types_closets.find_starter_root(opening)
    if run is None:
        return None
    sizes = types_closets.run_sizes(run)
    if side in ('left', 'right'):
        t, gap = sizes.panel_thickness, sizes.horizontal_gap
    else:
        t, gap = sizes.shelf_thickness, sizes.vertical_gap
    reveal = getattr(sizes, '%s_reveal' % side)
    resolved = dict(zip(('left', 'right', 'top', 'bottom'),
                        types_closets.front_overlays(sizes)))
    return (t - gap) / 2.0, t - reveal, resolved[side]


# Set while the Opening dialog reads its checkboxes back, so reading
# one does not write its side's overlay.
_LOADING_OVERLAYS = set()


def _read_half_overlays(op_dialog, opening):
    """Tick each Half Overlay checkbox whose side currently works out
    to a half overlay."""
    _LOADING_OVERLAYS.add(id(op_dialog))
    try:
        for side in ('left', 'right', 'top', 'bottom'):
            figures = _side_overlay_options(opening, side)
            if figures is None:
                continue
            half, _full, run_value = figures
            value = (getattr(op_dialog, '%s_overlay' % side)
                     if getattr(op_dialog, 'unlock_%s_overlay' % side)
                     else run_value)
            setattr(op_dialog, 'half_overlay_%s' % side,
                    abs(value - half) <= 1e-5)
    finally:
        _LOADING_OVERLAYS.clear()


def _half_overlay_update(side):
    """A Half Overlay checkbox in the Opening dialog: write the side's
    overlay as a half or a full overlay (the reference's checkboxes), taking the
    side over from the run only where the figure differs from the
    run's."""
    def _update(self, context):
        if _LOADING_OVERLAYS:
            return
        opening = self._target(context)
        if opening is None:
            return
        figures = _side_overlay_options(opening, side)
        if figures is None:
            return
        half, full, run_value = figures
        value = half if getattr(self, 'half_overlay_%s' % side) else full
        if abs(value - run_value) <= 1e-6:
            setattr(self, 'unlock_%s_overlay' % side, False)
        else:
            setattr(self, 'unlock_%s_overlay' % side, True)
        setattr(self, '%s_overlay' % side, value)
    return _update


class hb_closets_OT_opening_prompts(bpy.types.Operator):
    """Edit what fills the active opening: its size readout, the interior
    (shelves / drawers / cubbies / trays / shoe shelves) with that
    interior's own settings, and the front on it."""
    bl_idname = "hb_closets.opening_prompts"
    bl_label = "Closet Opening Properties"
    bl_options = {'UNDO'}

    # The dialog is broken into tabs so each part of the opening is
    # read on its own. The opening's size stays above the tabs.
    tab: bpy.props.EnumProperty(
        name="Tab",
        items=[('INTERIOR', "Interior",
                "What fills the opening, and the rod"),
               ('FRONT', "Front", "Door and overlays"),
               ('PULLS', "Pulls", "How the fronts are pulled"),
               ('BACK', "Back", "A back closing the opening")],
        default='INTERIOR')  # type: ignore

    # Live editing state (see _pg_snapshot).
    live: bpy.props.BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    orig_state: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    applied_sig: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    # The opening the dialog was opened on. A live apply re-selects the
    # starter, so the active object stops pointing at it.
    target_name: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    revert_changes: _live_revert_prop()  # type: ignore

    def _target(self, context):
        obj = (bpy.data.objects.get(self.target_name)
               if self.target_name else None)
        if obj is not None:
            return obj
        return _active_opening_for_insert(context)

    fill: bpy.props.EnumProperty(
        name="Interior", items=_OPENING_FILL_ITEMS,
        default='ADJ_SHELVES')  # type: ignore

    shelf_qty: bpy.props.IntProperty(
        name="Shelf Quantity",
        description="How many adjustable shelves to space through the "
                    "opening",
        default=3, min=0, max=12)  # type: ignore
    # The shelf count the opening had when the dialog opened (see
    # _held_adj_count).
    held_shelf_qty: bpy.props.IntProperty(
        default=0, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    # How the shelves here are cut. Both are the room's until this
    # opening takes one over.
    unlock_clip_gap: bpy.props.BoolProperty(
        name="Clip Gap",
        description="Set this opening's shelf clip gap here instead "
                    "of following the room",
        default=False)  # type: ignore
    clip_gap: bpy.props.FloatProperty(
        name="Clip Gap",
        description="How much narrower than the opening each shelf is "
                    "cut, per side, so it drops onto its clips",
        default=const.SHELF_CLIP_GAP, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    unlock_setback: bpy.props.BoolProperty(
        name="Setback",
        description="Set this opening's shelf setback here instead of "
                    "following the room",
        default=False)  # type: ignore
    setback: bpy.props.FloatProperty(
        name="Setback",
        description="How far back from the front edge of the opening "
                    "each shelf stops",
        default=const.SHELF_SETBACK, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore

    drawer_grain: bpy.props.EnumProperty(
        name="Grain",
        description="Which way the grain runs on this opening's "
                    "drawer fronts, instead of following the room",
        items=materials_closets.GRAIN_OVERRIDE_ITEMS,
        default='DEFAULT')  # type: ignore
    drawer_qty: bpy.props.IntProperty(
        name="Drawer Quantity",
        description="How many drawers to stack in the opening",
        default=3, min=1, max=8)  # type: ignore
    # The count the opening had on opening the dialog; a bank saved
    # with more than the field allows keeps it until the field changes.
    held_drawer_qty: bpy.props.IntProperty(
        default=0, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    drawer_front_height: bpy.props.FloatProperty(
        name="Front Height",
        description="Height of each drawer front. The top drawer takes up "
                    "whatever height is left over",
        default=const.DRAWER_FRONT_HEIGHT,
        unit='LENGTH', precision=4)  # type: ignore
    drawer_box: bpy.props.EnumProperty(
        name="Drawer Box",
        description="Which drawer box to build instead of the one the "
                    "opening size would pick on its own",
        items=_DRAWER_BOX_OVERRIDE_ITEMS,
        default='DEFAULT')  # type: ignore
    drawer_stretcher_width: bpy.props.FloatProperty(
        name="Drawer Stretcher Width",
        description="How far back from the front the stretcher "
                    "between one drawer and the next runs",
        default=const.DRAWER_STRETCHER_WIDTH, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore

    cubby_cols: bpy.props.IntProperty(
        name="Columns", description="How many cubbies across the opening",
        default=3, min=1, max=12)  # type: ignore
    cubby_rows: bpy.props.IntProperty(
        name="Rows", description="How many cubbies up the opening",
        default=3, min=1, max=12)  # type: ignore
    cubby_setback: bpy.props.FloatProperty(
        name="Setback",
        description="How far the cubby divisions and shelves sit back "
                    "from the front edge of the opening",
        default=0.00635,  # 1/4"
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    # Where the grid stands and how tall its band is (the reference's Cubbies kept
    # both editable). Moving the band splits or merges openings, which
    # Revert Changes cannot put back, so these apply on Done.
    cubby_placement: bpy.props.EnumProperty(
        name="Placement",
        description="Whether the grid takes a band of the opening or "
                    "the whole of it. Applied on Done",
        items=const.CUBBY_PLACEMENT_ITEMS, default='FILL')  # type: ignore
    cubby_height: bpy.props.FloatProperty(
        name="Cubby Height",
        description="How tall the band of cubbies stands. Applied on "
                    "Done",
        default=const.CUBBY_HEIGHT, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore

    rollout_qty: bpy.props.IntProperty(
        name="Quantity",
        description="How many pull-out trays to space through the opening",
        default=const.ROLLOUT_DEFAULT_QTY, min=1, max=12)  # type: ignore
    rollout_height: bpy.props.FloatProperty(
        name="Rollout Height", description="Height of each tray",
        default=0.1016,  # 4"
        unit='LENGTH', precision=4)  # type: ignore

    slant_qty: bpy.props.IntProperty(
        name="Shelf Quantity",
        description="How many slanted shoe shelves to stack from the "
                    "bottom of the opening up",
        default=4, min=1, max=10)  # type: ignore
    slant_spacing: bpy.props.FloatProperty(
        name="Distance Between Shelves",
        description="Vertical spacing from one shoe shelf to the next",
        default=0.2032,  # 8"
        unit='LENGTH', precision=4)  # type: ignore
    slant_angle: bpy.props.FloatProperty(
        name="Shelf Angle",
        description="How far the shoe shelves tilt up toward the front",
        default=math.radians(17.25),
        subtype='ANGLE', unit='ROTATION')  # type: ignore
    slant_color: bpy.props.EnumProperty(
        name="Fence Color",
        description="Finish of the metal shoe fence across the front of "
                    "each shelf",
        items=types_closets.SHOE_FENCE_COLOR_ITEMS,
        default=types_closets.SHOE_FENCE_COLORS[0])  # type: ignore
    slant_fence_inset: bpy.props.FloatProperty(
        name="Metal Lip Width Inset",
        description="How far in from each end of the shelf the metal "
                    "fence starts. The fence is cut to suit",
        default=const.SHOE_FENCE_INSET, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    slant_back_inset: bpy.props.FloatProperty(
        name="Back Inset",
        description="How far back from the front edge of the shelf the "
                    "metal fence stands",
        default=const.SHOE_FENCE_BACK_INSET, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    slant_z: bpy.props.FloatProperty(
        name="Vertical Location",
        description="Height of the bottom shoe shelf off the floor of "
                    "the opening",
        default=0.0, min=0.0, unit='LENGTH', precision=4)  # type: ignore

    door_swing: bpy.props.EnumProperty(
        name="Door",
        items=[('NONE', "None", "No front on this opening"),
               ('LEFT', DL.LEFT_SWING, "Single door hinged left"),
               ('RIGHT', DL.RIGHT_SWING, "Single door hinged right"),
               ('DOUBLE', DL.DOUBLE, "Pair of doors"),
               ('LIFT_UP', DL.LIFT_UP, "Single top-hinged lift-up door"),
               ('TILT_OUT', "Tilt Out Hamper",
                "Single bottom-hinged front that tilts out, with a wire "
                "basket behind it")],
        default='NONE')  # type: ignore
    door_cover_above: bpy.props.IntProperty(
        name="Openings Above",
        description="How many of the openings above this one its door "
                    "covers too",
        default=0, min=0, max=20)  # type: ignore
    door_cover_below: bpy.props.IntProperty(
        name="Openings Below",
        description="How many of the openings below this one its door "
                    "covers too",
        default=0, min=0, max=20)  # type: ignore
    open_door: bpy.props.FloatProperty(
        name="Open Door",
        description="How far the doors on this opening are drawn standing "
                    "open. For the drawing only - it moves the doors and "
                    "nothing else",
        default=0.0, min=0.0, max=100.0,
        subtype='PERCENTAGE', precision=0)  # type: ignore
    open_drawer: bpy.props.FloatProperty(
        name="Open Drawer",
        description="How far the drawers in this opening are drawn "
                    "standing open. For the drawing only - it moves the "
                    "drawers and nothing else",
        default=0.0, min=0.0, max=100.0,
        subtype='PERCENTAGE', precision=0)  # type: ignore

    rod_top_offset: bpy.props.FloatProperty(
        name="Rod Distance From Top",
        description="How far below the top of the opening the rod's "
                    "centerline hangs",
        default=0.0544830,  # 2.145"
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    rod_set_from_front: bpy.props.BoolProperty(
        name="Set Distance From Front",
        description="Measure the rod front to back from the front edge of "
                    "the opening instead of from the back",
        default=False)  # type: ignore
    rod_from_front: bpy.props.FloatProperty(
        name="Dim From Front",
        description="How far back from the front edge of the opening the "
                    "rod's centerline sits",
        default=0.0508,  # 2"
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    rod_from_rear: bpy.props.FloatProperty(
        name="Dim From Rear",
        description="How far out from the back of the opening the rod's "
                    "centerline sits",
        default=0.3048,  # 12"
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    rod_width_deduction: bpy.props.FloatProperty(
        name="Width Deduction",
        description="How much shorter than the opening the rod is cut, so "
                    "it drops into the cups at each end",
        default=0.00635,  # 1/4"
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    remove_hangers: bpy.props.BoolProperty(
        name="Remove Hangers",
        description="Leave the display hangers off the rods in this "
                    "opening",
        default=False)  # type: ignore

    add_back: bpy.props.BoolProperty(
        name="Add Back",
        description="Close this opening with a back held between the "
                    "partitions and shelves around it",
        default=False)  # type: ignore
    back_inset: bpy.props.FloatProperty(
        name="Inset",
        description="How far forward of the back of the opening the "
                    "back sits",
        default=0.0, min=0.0, unit='LENGTH', precision=4)  # type: ignore
    back_notch_left: bpy.props.BoolProperty(
        name="Left",
        description="Relieve the top left corner of the back",
        default=False)  # type: ignore
    back_notch_right: bpy.props.BoolProperty(
        name="Right",
        description="Relieve the top right corner of the back",
        default=False)  # type: ignore
    back_notch_width: bpy.props.FloatProperty(
        name="Notch Width",
        description="How far in from the side each corner relief cuts",
        default=const.CAPTURED_BACK_NOTCH_WIDTH, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore
    back_notch_height: bpy.props.FloatProperty(
        name="Notch Height",
        description="How far down from the top each corner relief cuts",
        default=const.CAPTURED_BACK_NOTCH_HEIGHT, min=0.0,
        unit='LENGTH', precision=4)  # type: ignore

    # Per-side overrides of what the run works out. Unlocking a side
    # lets this opening's front reach further over, or hold further back
    # from, whatever it meets there - the opening against a finished
    # end, say, where the run's half overlay would carry the front off
    # the edge. A side left locked follows the run.
    unlock_top_overlay: bpy.props.BoolProperty(
        name="Top",
        description="Set this opening's top overlay here instead of "
                    "following the run",
        default=False)  # type: ignore
    top_overlay: bpy.props.FloatProperty(
        name="Top Overlay",
        description="How far this opening's front reaches over what is "
                    "above it",
        default=const.DEFAULT_OVERLAY, unit='LENGTH',
        precision=4)  # type: ignore
    unlock_bottom_overlay: bpy.props.BoolProperty(
        name="Bottom",
        description="Set this opening's bottom overlay here instead of "
                    "following the run",
        default=False)  # type: ignore
    bottom_overlay: bpy.props.FloatProperty(
        name="Bottom Overlay",
        description="How far this opening's front reaches over what is "
                    "below it",
        default=const.DEFAULT_OVERLAY, unit='LENGTH',
        precision=4)  # type: ignore
    unlock_left_overlay: bpy.props.BoolProperty(
        name="Left",
        description="Set this opening's left overlay here instead of "
                    "following the run",
        default=False)  # type: ignore
    left_overlay: bpy.props.FloatProperty(
        name="Left Overlay",
        description="How far this opening's front reaches over what is "
                    "to its left",
        default=const.DEFAULT_OVERLAY, unit='LENGTH',
        precision=4)  # type: ignore
    unlock_right_overlay: bpy.props.BoolProperty(
        name="Right",
        description="Set this opening's right overlay here instead of "
                    "following the run",
        default=False)  # type: ignore
    right_overlay: bpy.props.FloatProperty(
        name="Right Overlay",
        description="How far this opening's front reaches over what is "
                    "to its right",
        default=const.DEFAULT_OVERLAY, unit='LENGTH',
        precision=4)  # type: ignore

    # The reference's Half Overlay checkboxes on a door, lift up or hamper: each
    # sets its side to a half overlay or a full one (held back only by
    # the reveal), through the overlays above.
    half_overlay_left: bpy.props.BoolProperty(
        name="Left", description="Half overlay on the left (off: full "
                                 "overlay)",
        default=True, update=_half_overlay_update('left'))  # type: ignore
    half_overlay_right: bpy.props.BoolProperty(
        name="Right", description="Half overlay on the right (off: full "
                                  "overlay)",
        default=True, update=_half_overlay_update('right'))  # type: ignore
    half_overlay_top: bpy.props.BoolProperty(
        name="Top", description="Half overlay at the top (off: full "
                                "overlay)",
        default=True, update=_half_overlay_update('top'))  # type: ignore
    half_overlay_bottom: bpy.props.BoolProperty(
        name="Bottom", description="Half overlay at the bottom (off: "
                                   "full overlay)",
        default=True, update=_half_overlay_update('bottom'))  # type: ignore

    # How this opening's fronts are pulled. Anything left locked follows
    # the room's Options tab; a pair of pulls and their spacing are this
    # opening's own either way.
    no_pulls: bpy.props.BoolProperty(
        name="No Pulls",
        description="Draw this opening's fronts without pulls",
        default=False)  # type: ignore
    unlock_center_pull: bpy.props.BoolProperty(
        name="Centered",
        description="Say here whether this opening's drawer pulls are "
                    "centered, instead of following the room",
        default=False)  # type: ignore
    center_pull_on_front: bpy.props.BoolProperty(
        name="Center Pull On Front",
        description="Center the pull on the height of the drawer front",
        default=True)  # type: ignore
    unlock_pull_location: bpy.props.BoolProperty(
        name="From Top",
        description="Set how far down this opening's drawer pulls sit, "
                    "instead of following the room",
        default=False)  # type: ignore
    drawer_pull_vertical_location: bpy.props.FloatProperty(
        name="Drawer Pull Vertical Location",
        description="Top of the drawer front to the middle of the pull",
        default=const.DRAWER_PULL_VERTICAL_LOCATION,
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    door_pull_location: bpy.props.EnumProperty(
        name="Door Pull Location",
        description="Which convention holds the pulls on this opening's "
                    "doors. Auto reads it off where the door sits",
        items=const.DOOR_PULL_LOCATION_ITEMS,
        default='AUTO')  # type: ignore
    unlock_door_pull_vertical: bpy.props.BoolProperty(
        name="From Top/Bottom",
        description="Set how high this opening's door pulls sit, instead "
                    "of following the room. Read the way the convention "
                    "above reads it: Base down from the door top, Upper "
                    "up from the door bottom, Tall up from the door "
                    "bottom",
        default=False)  # type: ignore
    door_pull_vertical_location: bpy.props.FloatProperty(
        name="Door Pull Vertical Location",
        description="To the near end of the pull",
        default=const.DOOR_PULL_VERTICAL_LOCATION,
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    unlock_door_pull_edge: bpy.props.BoolProperty(
        name="From Edge",
        description="Set how far in from the latch edge this opening's "
                    "door pulls sit, instead of following the room",
        default=False)  # type: ignore
    door_pull_horizontal_offset: bpy.props.FloatProperty(
        name="Door Pull From Edge",
        description="Latch edge of the door to the pull center",
        default=const.DOOR_PULL_FROM_EDGE,
        min=0.0, unit='LENGTH', precision=4)  # type: ignore
    double_pull_on_front: bpy.props.BoolProperty(
        name="Double Pull On Front",
        description="Put two pulls on each of this opening's drawer "
                    "fronts instead of one",
        default=False)  # type: ignore
    distance_between_pulls: bpy.props.FloatProperty(
        name="Distance Between Pulls",
        description="Middle to middle of the two pulls on a front",
        default=const.DISTANCE_BETWEEN_PULLS,
        min=0.0, unit='LENGTH', precision=4)  # type: ignore

    @classmethod
    def poll(cls, context):
        return types_closets.find_opening_cage(
            context.active_object) is not None

    def invoke(self, context, event):
        opening = self._target(context)
        if opening is None:
            return {'CANCELLED'}
        self._load_fields(context, opening)
        self.target_name = opening.name
        rod = _single_top_rod(opening)
        self.orig_state = json.dumps({
            'pg': _pg_snapshot(opening.hb_closet_opening),
            'rod': (rod.name, float(rod.get('hb_z_offset', 0.0)))
            if rod is not None else None,
        })
        self.applied_sig = _operator_signature(self)
        self.live = True
        return context.window_manager.invoke_props_dialog(
            self, width=380, confirm_text="Done")

    def _load_fields(self, context, opening):
        """Read the dialog's fields off the opening."""
        # A pull figure typed the old way is read over before it is
        # shown, so the box and what it then writes back mean the same.
        if types_closets.pull_v_needs_reading(opening):
            types_closets.recalculate_closet_starter(opening)
        # An empty opening reads back as zero of everything. The dialog
        # opens on the quantity a user would want if they picked that
        # interior, so a zero falls back to the standard starting count;
        # nothing is written until they accept.
        op = opening.hb_closet_opening
        self.fill = _opening_fill(opening)
        self.held_shelf_qty = (int(op.adj_shelf_qty)
                               or types_closets.default_adj_shelf_qty(
                                   opening))
        self.shelf_qty = min(self.held_shelf_qty, const.ADJ_SHELF_QTY_MAX)
        _room = context.scene.hb_closets
        self.unlock_clip_gap = bool(op.unlock_shelf_clip_gap)
        self.clip_gap = float(
            op.shelf_clip_gap if op.unlock_shelf_clip_gap
            else _room.shelf_clip_gap)
        self.unlock_setback = bool(op.unlock_shelf_setback)
        self.setback = float(
            op.shelf_setback if op.unlock_shelf_setback
            else _room.shelf_setback)
        self.held_drawer_qty = (int(op.drawer_qty)
                                or types_closets.default_drawer_qty(opening))
        self.drawer_qty = min(self.held_drawer_qty, _DRAWER_QTY_MAX)
        self.drawer_grain = op.drawer_grain or 'DEFAULT'
        self.drawer_front_height = float(op.drawer_front_height)
        self.drawer_box = op.drawer_box_override or 'DEFAULT'
        self.drawer_stretcher_width = float(op.drawer_stretcher_width)
        if op.cubby_cols > 1 or op.cubby_rows > 1:
            self.cubby_cols = int(op.cubby_cols)
            self.cubby_rows = int(op.cubby_rows)
        else:
            self.cubby_cols = 3
            self.cubby_rows = 3
        self.cubby_setback = float(op.cubby_setback)
        if types_closets.cubby_band_cap(opening) is not None:
            self.cubby_placement = op.cubby_placement
            self.cubby_height = float(op.cubby_height)
        elif op.cubby_cols > 1 or op.cubby_rows > 1:
            # A grid already filling the opening reads back as one.
            self.cubby_placement = 'FILL'
            self.cubby_height = const.CUBBY_HEIGHT
        else:
            # Cubbies picked here for the first time go in as the reference's
            # did and as Add Cubbies puts them: a band at the bottom.
            self.cubby_placement = 'BOTTOM'
            self.cubby_height = const.CUBBY_HEIGHT
        self.rollout_qty = int(op.rollout_qty) or const.ROLLOUT_DEFAULT_QTY
        self.rollout_height = float(op.rollout_height)
        self.slant_qty = (int(op.slant_qty)
                          or types_closets.default_slant_qty(opening))
        self.slant_spacing = float(op.slant_spacing)
        self.slant_angle = float(op.slant_angle)
        self.slant_color = types_closets.shoe_fence_color(
            op.slant_color)
        self.slant_fence_inset = float(op.slant_fence_inset)
        self.slant_back_inset = float(op.slant_back_inset)
        self.slant_z = float(op.slant_z)
        self.door_swing = op.door_swing or 'NONE'
        self.door_cover_above = int(op.door_cover_above)
        self.door_cover_below = int(op.door_cover_below)
        self.open_door = float(op.open_door)
        self.open_drawer = float(op.open_drawer)
        self.rod_set_from_front = bool(op.rod_set_from_front)
        self.rod_from_front = float(op.rod_from_front)
        self.rod_from_rear = float(op.rod_from_rear)
        self.rod_width_deduction = float(op.rod_width_deduction)
        self.remove_hangers = bool(op.remove_hangers)
        self.add_back = bool(op.add_back)
        self.back_inset = float(op.back_inset)
        self.back_notch_left = bool(op.back_notch_left)
        self.back_notch_right = bool(op.back_notch_right)
        self.back_notch_width = float(op.back_notch_width)
        self.back_notch_height = float(op.back_notch_height)
        rod = _single_top_rod(opening)
        self.rod_top_offset = float(
            rod.get('hb_z_offset', const.ROD_TOP_OFFSET)
            if rod is not None else const.ROD_TOP_OFFSET)
        for side in ('top', 'bottom', 'left', 'right'):
            setattr(self, 'unlock_%s_overlay' % side,
                    bool(getattr(op, 'unlock_%s_overlay' % side)))
            setattr(self, '%s_overlay' % side,
                    float(getattr(op, '%s_overlay' % side)))
        _read_half_overlays(self, opening)
        for name in ('no_pulls', 'unlock_center_pull',
                     'center_pull_on_front', 'unlock_pull_location',
                     'double_pull_on_front', 'unlock_door_pull_vertical',
                     'unlock_door_pull_edge'):
            setattr(self, name, bool(getattr(op, name)))
        self.drawer_pull_vertical_location = float(
            op.drawer_pull_vertical_location)
        self.distance_between_pulls = float(op.distance_between_pulls)
        self.door_pull_location = op.door_pull_location
        self.door_pull_vertical_location = float(
            op.door_pull_vertical_location)
        self.door_pull_horizontal_offset = float(
            op.door_pull_horizontal_offset)

    def _draw_interior(self, box, context):
        """What is standing in the opening and the settings that
        come with it, drawn into the Interior box."""
        box.prop(self, 'fill', text="")
        col = box.column(align=True)
        if self.fill == 'ADJ_SHELVES':
            col.prop(self, 'shelf_qty')
            # Warned as Add Shelves warns (the reference alerted at any count
            # over 11).
            if self.shelf_qty > const.ADJ_SHELF_QTY_WARN:
                row = col.row()
                row.alert = True
                row.label(text="Must be less than %d"
                          % (const.ADJ_SHELF_QTY_WARN + 1), icon='ERROR')
            held = _held_adj_count(self.shelf_qty, self.held_shelf_qty)
            if held > self.shelf_qty:
                col.label(text="This opening has %d shelves; leave the "
                               "count at %d to keep them"
                               % (held, self.shelf_qty), icon='INFO')
            _locked_field(col, self, 'clip_gap', 'unlock_clip_gap',
                          text="Clip Gap")
            _locked_field(col, self, 'setback', 'unlock_setback',
                          text="Setback")
        elif self.fill == 'DRAWERS':
            # The drawers fill the opening, so there is no front height
            # to ask for here: a single drawer is sized on its own label
            # or in the Drawers dialog, and the rest share what is left.
            col.prop(self, 'drawer_qty')
            held = _held_drawer_count(self.drawer_qty, self.held_drawer_qty)
            if held > self.drawer_qty:
                col.label(text="This bank has %d drawers; leave the count "
                               "at %d to keep them"
                               % (held, self.drawer_qty), icon='INFO')
            col.prop(self, 'drawer_box')
            col.prop(self, 'drawer_stretcher_width')
            col.prop(self, 'open_drawer')
            _draw_drawer_stack_height(col, context, self._target(context))
            # Which way the grain runs on every drawer front in
            # here. Left on Use Default they follow the room, with
            # its setting read back so there is something to compare
            # against; a single drawer can still be turned the other
            # way in its own Drawer Options.
            row = col.row(align=True)
            row.label(text="Grain:")
            row.prop(self, 'drawer_grain', text="")
            if self.drawer_grain == 'DEFAULT':
                row = col.row()
                row.label(text="")
                row.label(text="Room: %s" % (
                    "Vertical"
                    if context.scene.hb_closets.closet_drawer_vertical_grain
                    else "Horizontal"))
        elif self.fill == 'CUBBIES':
            col.prop(self, 'cubby_cols')
            col.prop(self, 'cubby_rows')
            col.prop(self, 'cubby_setback')
            col = box.column(align=True)
            col.prop(self, 'cubby_placement')
            if self.cubby_placement != 'FILL':
                col.prop(self, 'cubby_height')
            opening = self._target(context)
            if opening is not None and self._band_changed(opening):
                col.label(text="Placement and height apply on Done",
                          icon='INFO')
        elif self.fill == 'ROLLOUTS':
            col.prop(self, 'rollout_qty')
            col.prop(self, 'rollout_height')
        elif self.fill == 'SLANTED_SHELVES':
            col.prop(self, 'slant_qty')
            col.prop(self, 'slant_spacing')
            col.prop(self, 'slant_angle')
            col.prop(self, 'slant_color')
            col.prop(self, 'slant_fence_inset')
            col.prop(self, 'slant_back_inset')
            col.prop(self, 'slant_z')
            # These sit on clips as well, so the gap reaches them.
            # Their setback is the fence's, so it is not offered.
            _locked_field(col, self, 'clip_gap', 'unlock_clip_gap',
                          text="Clip Gap")

    def draw(self, context):
        layout = self.layout
        opening = self._target(context)
        if opening is None:
            return
        width, depth, height = _opening_dims(opening)

        # Size readout. An opening is the space between fixed shelves, so
        # its size is a result of the bay - move a shelf to change it.
        box = layout.box()
        box.label(text="Opening %d"
                       % (int(opening.get('hb_opening_index', 0)) + 1),
                  icon='MESH_PLANE')
        row = box.row(align=True)
        for label, value in (("Width", width), ("Height", height),
                             ("Depth", depth)):
            col = row.column(align=True)
            col.label(text=label)
            col.label(text=units.unit_to_string(
                context.scene.unit_settings, value))
        box.label(text="Type a new height on its dimension in "
                       "Openings mode", icon='INFO')

        row = layout.row(align=True)
        row.prop(self, 'tab', expand=True)
        if self.tab == 'INTERIOR':
            self._draw_interior_tab(layout, context, opening)
        elif self.tab == 'FRONT':
            self._draw_front_tab(layout, context, opening)
        elif self.tab == 'PULLS':
            self._draw_pulls_tab(layout, context)
        else:
            self._draw_back_tab(layout)
        _draw_revert(layout, self)

    def _draw_interior_tab(self, layout, context, opening):
        box = layout.box()
        box.label(text="Interior", icon='SNAP_VOLUME')
        # A tilt-out hamper is its own interior - the basket stands
        # in the whole opening - so the section says so rather than
        # offering a fill that accepting would only clear.
        if self.door_swing == 'TILT_OUT':
            box.label(text="Hamper basket fills the opening",
                      icon='INFO')
        else:
            self._draw_interior(box, context)

        # Only worth showing once something is hanging in here. The rod
        # itself is added from the opening's menu or by the bay's
        # configuration; this is where it is dimensioned afterwards.
        if _opening_rods(opening):
            box = layout.box()
            box.label(text="Rod", icon='MESH_CYLINDER')
            col = box.column(align=True)
            if _single_top_rod(opening) is not None:
                col.prop(self, 'rod_top_offset')
            col.prop(self, 'rod_set_from_front')
            if self.rod_set_from_front:
                col.prop(self, 'rod_from_front')
            else:
                col.prop(self, 'rod_from_rear')
            col.prop(self, 'rod_width_deduction')
            col.prop(self, 'remove_hangers')

    def _draw_front_tab(self, layout, context, opening):
        # Drawers are their own front, so an opening filled with them
        # has no door to set and the section is left out rather than
        # offered greyed out.
        if self.fill == 'DRAWERS':
            layout.label(text="The drawers are this opening's front",
                         icon='INFO')
        elif opening.get(types_closets.PROP_DOOR_SPAN) == 'COVERED':
            layout.label(text="Covered by the next opening's door",
                         icon='INFO')
        else:
            box = layout.box()
            box.label(text="Front", icon='MOD_SOLIDIFY')
            box.prop(self, 'door_swing', text="")
            above, below = types_closets.door_cover_room(opening)
            if ((above or below)
                    and self.door_swing not in ('NONE', 'TILT_OUT')):
                row = box.column(align=True)
                row.label(text="Door Also Covers")
                if above:
                    row.prop(self, 'door_cover_above')
                if below:
                    row.prop(self, 'door_cover_below')
            sub = box.column(align=True)
            sub.enabled = self.door_swing != 'NONE'
            sub.prop(self, 'open_door')
            # The reference's Half Overlays row on a door, lift up or hamper.
            if self.door_swing != 'NONE':
                sub.label(text="Half Overlays")
                row = sub.row(align=True)
                for side in ('left', 'right', 'top', 'bottom'):
                    row.prop(self, 'half_overlay_%s' % side, toggle=True)
        # What the room works out for a front, and any side this opening
        # has taken over. A locked side reads back the room's figure, so
        # there is something to measure against before unlocking it.
        run = types_closets.find_starter_root(opening)
        if run is not None:
            resolved = types_closets.front_overlays(
                types_closets.run_sizes(run))
            box = layout.box()
            box.label(text="Overlays", icon='MOD_EDGESPLIT')
            col = box.column(align=True)
            for side, value in zip(('left', 'right', 'top', 'bottom'),
                                   resolved):
                _takeover_row(col, self, 'unlock_%s_overlay' % side,
                              '%s_overlay' % side,
                              units.unit_to_string(
                                  context.scene.unit_settings, value))
            box.label(text="Unlocked sides are this opening's own",
                      icon='INFO')

    def _draw_pulls_tab(self, layout, context):
        # What the room does with a pull on this opening's fronts, and
        # anything the opening has taken over for itself. A locked
        # setting reads back the room's figure, so there is something to
        # measure against before unlocking it.
        cp = context.scene.hb_closets
        box = layout.box()
        box.label(text="Pulls", icon='MOD_SCREW')
        box.prop(self, 'no_pulls')
        body = box.column()
        body.enabled = not self.no_pulls

        def as_length(value):
            return units.unit_to_string(context.scene.unit_settings, value)

        # Doors and drawer fronts are hung differently and have nothing
        # to say about each other, so they are kept apart - one stack of
        # near-identical rows reads as one setting with six boxes.
        dbox = body.box()
        dbox.label(text="Doors")
        col = dbox.column(align=True)
        col.prop(self, 'door_pull_location', text="Location")
        rule = self.door_pull_location
        if rule == 'BASE':
            v_label = "From Top"
            v_locked = as_length(cp.pull_vertical_location_base)
        elif rule == 'TALL':
            v_label = "From Bottom"
            v_locked = as_length(cp.pull_vertical_location_tall)
        elif rule == 'UPPER':
            v_label = "From Bottom"
            v_locked = as_length(cp.pull_vertical_location_upper)
        else:
            # On Auto the convention is not settled until the door is
            # stood up, so the figure is read from whichever edge the
            # door turns out to work from - the same one number, read
            # the way that convention reads it.
            v_label, v_locked = "From Top/Bottom", "Follows the door"
        if rule == 'MIDDLE':
            col.label(text="Centered on the door height")
        else:
            _takeover_row(col, self, 'unlock_door_pull_vertical',
                          'door_pull_vertical_location', v_locked,
                          label=v_label)
        _takeover_row(col, self, 'unlock_door_pull_edge',
                      'door_pull_horizontal_offset',
                      as_length(cp.pull_horizontal_offset),
                      label="From Edge")

        wbox = body.box()
        wbox.label(text="Drawer Fronts")
        col = wbox.column(align=True)
        row = col.row(align=True)
        row.prop(self, 'unlock_center_pull', text="Centered")
        sub = row.row(align=True)
        if self.unlock_center_pull:
            sub.prop(self, 'center_pull_on_front', text="On Front")
        else:
            sub.label(text="Centered" if cp.center_pulls_on_drawer_front
                      else "Measured")
        centered = (self.center_pull_on_front if self.unlock_center_pull
                    else cp.center_pulls_on_drawer_front)
        # A tilt-out hamper's pull is always measured from the top, even
        # where drawer pulls are centered, so it keeps the figure live.
        hamper = self.door_swing == 'TILT_OUT'
        _takeover_row(col, self, 'unlock_pull_location',
                      'drawer_pull_vertical_location',
                      as_length(cp.pull_vertical_location_drawers),
                      label="From Top", enabled=hamper or not centered)
        row = col.row(align=True)
        row.prop(self, 'double_pull_on_front', text="Two Per Front")
        sub = row.row(align=True)
        sub.enabled = self.double_pull_on_front
        sub.prop(self, 'distance_between_pulls', text="")

    def _draw_back_tab(self, layout):
        # A back closes the opening whatever is standing in front of
        # it, so it gets its own section rather than being one of the
        # interiors to choose between.
        box = layout.box()
        box.label(text="Back", icon='MESH_PLANE')
        col = box.column(align=True)
        col.prop(self, 'add_back')
        sub = col.column(align=True)
        sub.enabled = self.add_back
        sub.prop(self, 'back_inset')
        row = sub.row(align=True)
        row.label(text="Notch")
        row.prop(self, 'back_notch_left', toggle=True)
        row.prop(self, 'back_notch_right', toggle=True)
        sizes = sub.column(align=True)
        sizes.enabled = self.back_notch_left or self.back_notch_right
        sizes.prop(self, 'back_notch_width')
        sizes.prop(self, 'back_notch_height')

    def check(self, context):
        """Apply each change as it is made, so the opening updates
        while the dialog is open, or put the opening back when Revert
        Changes is pressed."""
        if not self.live:
            return False
        if self.revert_changes:
            self.revert_changes = False
            self._revert(context)
            opening = self._target(context)
            if opening is not None:
                self._load_fields(context, opening)
            self.applied_sig = _operator_signature(self)
            return True
        sig = _operator_signature(self)
        if sig != self.applied_sig:
            self._apply(context)
            # A typed overlay may have made a side half or full.
            opening = self._target(context)
            if opening is not None:
                _read_half_overlays(self, opening)
            self.applied_sig = _operator_signature(self)
        return True

    def cancel(self, context):
        _keep_live_changes(self, "Closet Opening Properties")

    def _revert(self, context):
        """Put the opening back the way the dialog found it."""
        if not self.orig_state:
            return
        opening = self._target(context)
        if opening is None:
            return
        root = types_closets.find_starter_root(opening)
        state = json.loads(self.orig_state)
        with types_closets.suspend_recalc():
            _pg_restore(opening.hb_closet_opening, state['pg'])
            if state.get('rod'):
                rod = bpy.data.objects.get(state['rod'][0])
                if rod is not None:
                    rod['hb_z_offset'] = float(state['rod'][1])
        if root is not None:
            types_closets.recalculate_closet_starter(root)
            _apply_finish(root)
            _apply_selection_shading(context, root)

    def _band_changed(self, opening):
        """Whether the cubby placement or band height asked for differs
        from what the opening is built as."""
        if self.fill != 'CUBBIES' or self.door_swing == 'TILT_OUT':
            return False
        op = opening.hb_closet_opening
        banded = types_closets.cubby_band_cap(opening) is not None
        built = op.cubby_placement if banded else 'FILL'
        if self.cubby_placement != built:
            return True
        return (built != 'FILL'
                and abs(self.cubby_height - op.cubby_height) > 1e-6)

    def execute(self, context):
        self.live = False
        result = self._apply(context)
        opening = self._target(context)
        if result == {'FINISHED'} and opening is not None \
                and self._band_changed(opening):
            target = types_closets.edit_cubbies(
                opening, self.cubby_cols, self.cubby_rows,
                self.cubby_setback, self.cubby_placement,
                self.cubby_height)
            root = types_closets.find_starter_root(
                target if target is not None else opening)
            if root is not None:
                _apply_finish(root)
                _apply_selection_shading(context, root)
        return result

    def _apply(self, context):
        opening = self._target(context)
        if opening is None:
            return {'CANCELLED'}
        root = types_closets.find_starter_root(opening)
        if root is None:
            return {'CANCELLED'}

        # Drawers are their own front, so picking them clears any door
        # that had been set here rather than leaving one built over
        # them from a previous choice. A tilt-out hamper reads the
        # other way round: its basket stands in the whole opening, so
        # picking one clears the interior rather than leaving shelves
        # behind a front they do not fit behind.
        swing = ('' if self.door_swing == 'NONE' or self.fill == 'DRAWERS'
                 else self.door_swing)
        fill = 'NONE' if swing == 'TILT_OUT' else self.fill

        # A shelf count typed over what the opening holds closes its
        # padlock, as the Adjustable Shelves dialog does - otherwise
        # the opening re-deals its count by height and the typed
        # figure snaps back.
        _shelves = _held_adj_count(self.shelf_qty, self.held_shelf_qty)
        if fill == 'ADJ_SHELVES':
            _held = (int(opening.hb_closet_opening.adj_shelf_qty)
                     or types_closets.default_adj_shelf_qty(opening))
            if int(_shelves) != _held:
                opening.hb_closet_opening.unlock_adj_qty = True

        # One interior at a time: zero out the fills that were not
        # picked, then write the picked one's settings. A saved count
        # over the field's twelve is left as it stands (the property
        # would clamp it).
        if not (fill == 'ADJ_SHELVES'
                and _shelves > const.ADJ_SHELF_QTY_MAX):
            opening.hb_closet_opening.adj_shelf_qty = (
                self.shelf_qty if fill == 'ADJ_SHELVES' else 0)
        opening.hb_closet_opening.drawer_qty = (
            _held_drawer_count(self.drawer_qty, self.held_drawer_qty)
            if fill == 'DRAWERS' else 0)
        opening.hb_closet_opening.rollout_qty = (
            self.rollout_qty if fill == 'ROLLOUTS' else 0)
        opening.hb_closet_opening.slant_qty = (
            self.slant_qty if fill == 'SLANTED_SHELVES' else 0)
        opening.hb_closet_opening.cubby_cols = (
            self.cubby_cols if fill == 'CUBBIES' else 1)
        opening.hb_closet_opening.cubby_rows = (
            self.cubby_rows if fill == 'CUBBIES' else 1)

        # How a shelf is cut says nothing about what is in the
        # opening, so it is written whichever interior was picked.
        opening.hb_closet_opening.unlock_shelf_clip_gap = \
            self.unlock_clip_gap
        opening.hb_closet_opening.shelf_clip_gap = self.clip_gap
        opening.hb_closet_opening.unlock_shelf_setback = \
            self.unlock_setback
        opening.hb_closet_opening.shelf_setback = self.setback

        if fill == 'CUBBIES':
            opening.hb_closet_opening.cubby_setback = self.cubby_setback
        elif fill == 'DRAWERS':
            opening.hb_closet_opening.drawer_front_height = \
                self.drawer_front_height
            if self.drawer_box and self.drawer_box != 'DEFAULT':
                opening.hb_closet_opening.drawer_box_override = \
                    self.drawer_box
            else:
                opening.hb_closet_opening.property_unset(
                    'drawer_box_override')
            opening.hb_closet_opening.drawer_stretcher_width = \
                self.drawer_stretcher_width
            opening.hb_closet_opening.drawer_grain = self.drawer_grain
        elif fill == 'ROLLOUTS':
            opening.hb_closet_opening.rollout_height = self.rollout_height
        elif fill == 'SLANTED_SHELVES':
            opening.hb_closet_opening.slant_spacing = self.slant_spacing
            opening.hb_closet_opening.slant_angle = self.slant_angle
            opening.hb_closet_opening.slant_color = self.slant_color
            opening.hb_closet_opening.slant_fence_inset = \
                self.slant_fence_inset
            opening.hb_closet_opening.slant_back_inset = \
                self.slant_back_inset
            opening.hb_closet_opening.slant_z = self.slant_z

        opening.hb_closet_opening.door_swing = swing
        opening.hb_closet_opening.door_cover_above = self.door_cover_above
        opening.hb_closet_opening.door_cover_below = self.door_cover_below

        for side in ('top', 'bottom', 'left', 'right'):
            setattr(opening.hb_closet_opening, '%s_overlay' % side,
                    getattr(self, '%s_overlay' % side))
            setattr(opening.hb_closet_opening, 'unlock_%s_overlay' % side,
                    getattr(self, 'unlock_%s_overlay' % side))

        _op = opening.hb_closet_opening
        _op.no_pulls = self.no_pulls
        _op.unlock_center_pull = self.unlock_center_pull
        _op.center_pull_on_front = self.center_pull_on_front
        _op.unlock_pull_location = self.unlock_pull_location
        _op.drawer_pull_vertical_location = \
            self.drawer_pull_vertical_location
        _op.double_pull_on_front = self.double_pull_on_front
        _op.distance_between_pulls = self.distance_between_pulls
        _op.door_pull_location = self.door_pull_location
        _op.unlock_door_pull_vertical = self.unlock_door_pull_vertical
        _op.door_pull_vertical_location = self.door_pull_vertical_location
        opening[types_closets.PROP_PULL_V_FROM_BOTTOM] = 1
        _op.unlock_door_pull_edge = self.unlock_door_pull_edge
        _op.door_pull_horizontal_offset = self.door_pull_horizontal_offset
        _op.add_back = self.add_back
        _op.back_inset = self.back_inset
        _op.back_notch_left = self.back_notch_left
        _op.back_notch_right = self.back_notch_right
        _op.back_notch_width = self.back_notch_width
        _op.back_notch_height = self.back_notch_height
        # The percentages speak for the whole opening, so a front
        # someone had clicked open only goes back to following them once
        # the number here has actually been changed.
        if abs(self.open_door - _op.open_door) > 1e-4:
            _clear_front_open_state(opening, types_closets.PART_ROLE_DOOR)
        if abs(self.open_drawer - _op.open_drawer) > 1e-4:
            _clear_front_open_state(
                opening, types_closets.PART_ROLE_DRAWER_FRONT)
        _op.open_door = self.open_door
        _op.open_drawer = self.open_drawer

        if _opening_rods(opening):
            op = opening.hb_closet_opening
            op.rod_set_from_front = self.rod_set_from_front
            op.rod_from_front = self.rod_from_front
            op.rod_from_rear = self.rod_from_rear
            op.rod_width_deduction = self.rod_width_deduction
            op.remove_hangers = self.remove_hangers
            rod = _single_top_rod(opening)
            if rod is not None:
                rod['hb_z_offset'] = self.rod_top_offset

        types_closets.recalculate_closet_starter(root)
        _apply_finish(root)
        _apply_selection_shading(context, root)
        return {'FINISHED'}


class hb_closets_OT_set_corner_clearance(bpy.types.Operator):
    """Pull a closet back from wall corners occupied by perpendicular
    neighbors, leaving an access clearance, with optional bridge shelves
    spanning the gap (mirrors face_frame's blind-corner dialog flow).
    Handles one or both ends in a single dialog: a closet filling a
    wall between two occupied corners gets a section per side.

    Invoked two ways: from the placement modal with the identity props
    filled in (they're SKIP_SAVE so stale names never leak into a later
    invocation), or bare from the starter right-click menu, in which
    case invoke() re-detects corner neighbors for the active starter.
    """
    bl_idname = "hb_closets.set_corner_clearance"
    bl_label = "Corner Clearance"
    bl_options = {'UNDO'}

    closet_name: bpy.props.StringProperty(
        name="Closet Name", default="",
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    has_left: bpy.props.BoolProperty(
        name="Has Left", default=False,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    has_right: bpy.props.BoolProperty(
        name="Has Right", default=False,
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    neighbor_left: bpy.props.StringProperty(
        name="Left Neighbor", default="",
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    neighbor_right: bpy.props.StringProperty(
        name="Right Neighbor", default="",
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    gap_left: bpy.props.FloatProperty(
        name="Left Gap", default=0.0, subtype='DISTANCE', unit='LENGTH',
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    gap_right: bpy.props.FloatProperty(
        name="Right Gap", default=0.0, subtype='DISTANCE', unit='LENGTH',
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    clearance_left: bpy.props.FloatProperty(
        name="Clearance", subtype='DISTANCE', unit='LENGTH',
        default=units.inch(12.0), min=0.0,
        description=(
            "Gap between this closet's left end partition and the adjacent "
            "closet's body"))  # type: ignore
    top_left: bpy.props.BoolProperty(
        name="Include Top Bridge Shelf", default=True,
        description=(
            "Span the clearance gap with a shelf at the corner bay's "
            "top shelf height"))  # type: ignore
    bottom_left: bpy.props.BoolProperty(
        name="Include Bottom Bridge", default=False,
        description=(
            "Also bridge the gap at the bottom shelf height (adds a "
            "kick strip on floor-mounted bays)"))  # type: ignore
    clearance_right: bpy.props.FloatProperty(
        name="Clearance", subtype='DISTANCE', unit='LENGTH',
        default=units.inch(12.0), min=0.0,
        description=(
            "Gap between this closet's right end partition and the adjacent "
            "closet's body"))  # type: ignore
    top_right: bpy.props.BoolProperty(
        name="Include Top Bridge Shelf", default=True,
        description=(
            "Span the clearance gap with a shelf at the corner bay's "
            "top shelf height"))  # type: ignore
    bottom_right: bpy.props.BoolProperty(
        name="Include Bottom Bridge", default=False,
        description=(
            "Also bridge the gap at the bottom shelf height (adds a "
            "kick strip on floor-mounted bays)"))  # type: ignore

    def _sides(self):
        return [s for s, has in (('left', self.has_left),
                                 ('right', self.has_right)) if has]

    def _fill_from_matches(self, matches):
        for neighbor, placed_end, gap in matches:
            if placed_end == 'LEFT':
                self.has_left = True
                self.neighbor_left = neighbor.name
                self.gap_left = gap
            else:
                self.has_right = True
                self.neighbor_right = neighbor.name
                self.gap_right = gap

    def invoke(self, context, event):
        if not self.closet_name:
            root = types_closets.find_starter_root(context.active_object)
            if root is None:
                self.report({'INFO'}, "No closet starter selected")
                return {'CANCELLED'}
            matches = _detect_corner_closet_neighbor(root)
            if not matches:
                self.report({'INFO'},
                            "No adjacent closet at a wall corner")
                return {'CANCELLED'}
            self.closet_name = root.name
            self._fill_from_matches(matches)
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        layout = self.layout
        for side in self._sides():
            box = layout.box()
            box.label(
                text=f"{getattr(self, 'neighbor_' + side)} occupies "
                     f"the corner on the {side}.")
            box.prop(self, f'clearance_{side}')
            box.prop(self, f'top_{side}')
            if getattr(self, f'top_{side}'):
                box.prop(self, f'bottom_{side}')

    def execute(self, context):
        root = bpy.data.objects.get(self.closet_name)
        if root is None:
            self.report({'WARNING'}, "Closet missing; aborting")
            return {'CANCELLED'}
        sides = self._sides()
        if not sides:
            return {'CANCELLED'}
        sp = root.hb_closet_starter

        # Shrink from each occupied corner end; the body between keeps
        # its placement (a LEFT reduction shifts the origin right, a
        # RIGHT reduction only trims width). Clamp the TOTAL so the
        # starter can't collapse, splitting any clamped shortfall
        # proportionally; each side's actual (possibly clamped)
        # reduction feeds that side's bridge span so the shelves always
        # exactly fill the real gaps.
        red = {s: getattr(self, f'clearance_{s}') - getattr(self, f'gap_{s}')
               for s in sides}
        total_red = sum(red.values())
        new_width = max(sp.width - total_red, units.inch(6.0))
        total_actual = sp.width - new_width
        factor = (total_actual / total_red
                  if total_red > 1e-9 and total_actual < total_red - 1e-9
                  else 1.0)

        # Every prompt written here would relay the starter out on
        # its own; holding them means the whole dialog costs one solve.
        with types_closets.suspend_recalc():
            for side in sides:
                actual = red[side] * factor
                span = getattr(self, f'gap_{side}') + actual
                top_on = getattr(self, f'top_{side}') and span > 1e-4
                # Straight onto the starter's bridge prompts, so what
                # the dialog set is what the prompts show afterwards.
                setattr(sp, f'bridge_{side}', top_on)
                setattr(sp, f'bridge_{side}_width', float(max(span, 0.0)))
                setattr(sp, f'include_bottom_bridge_{side}',
                        bool(top_on and getattr(self, f'bottom_{side}')))
                if side == 'left':
                    root.location.x += actual

            sp.width = new_width
            types_closets.recalculate_closet_starter(root)
        return {'FINISHED'}


class hb_closets_OT_rod_bracket_machining(bpy.types.Operator):
    """Bore the panels at each end of the selected rods for their
    brackets (as the reference's Add Closet Rod Machining): two holes 32mm apart,
    centred on the rod, drilled at Prepare. Run again to take it off"""
    bl_idname = "hb_closets.rod_bracket_machining"
    bl_label = "Rod Bracket Holes"
    bl_options = {'UNDO'}

    drill: bpy.props.BoolProperty(default=True)  # type: ignore

    @staticmethod
    def _rods(context):
        objs = list(context.selected_objects or ())
        if context.active_object is not None:
            objs.append(context.active_object)
        return {o for o in objs
                if o.get('hb_part_role') == types_closets.PART_ROLE_ROD}

    @classmethod
    def poll(cls, context):
        return bool(cls._rods(context))

    def execute(self, context):
        rods = self._rods(context)
        for rod in rods:
            if self.drill:
                rod[types_closets.PROP_ROD_MACHINING] = 1
            elif types_closets.PROP_ROD_MACHINING in rod:
                del rod[types_closets.PROP_ROD_MACHINING]
        self.report({'INFO'}, "%d rod%s %s" % (
            len(rods), "" if len(rods) == 1 else "s",
            "drilled for brackets" if self.drill
            else "no longer drilled"))
        return {'FINISHED'}


class hb_closets_OT_change_hanger(bpy.types.Operator):
    """Pick the model for the selected hanger (Room Default follows the
    sidebar Hangers option). The dropdown previews live in the dialog."""
    bl_idname = "hb_closets.change_hanger"
    bl_label = "Change Hanger"
    bl_options = {'UNDO'}

    def _items(self, context):
        from .. import pulls_closets
        return pulls_closets.hanger_override_enum_items(self, context)

    hanger_model: bpy.props.EnumProperty(
        name="Hanger", items=_items)  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.get('IS_CLOSET_HANGER')

    def _apply(self, context):
        from .. import pulls_closets
        obj = context.active_object
        if obj is None or not obj.get('IS_CLOSET_HANGER'):
            return
        if self.hanger_model == 'SCENE':
            if 'hb_hanger_model' in obj:
                del obj['hb_hanger_model']
            selection = getattr(context.scene.hb_closets,
                                'closet_hanger_model',
                                pulls_closets.DEFAULT_HANGER)
        else:
            obj['hb_hanger_model'] = self.hanger_model
            selection = self.hanger_model
        model = pulls_closets.resolve_hanger_object(selection)
        if model is not None and obj.data is not model.data:
            obj.data = model.data

    def check(self, context):
        # Live preview while the dialog is open, as in the prior
        # library.
        self._apply(context)
        return True

    def invoke(self, context, event):
        obj = context.active_object
        current = obj.get('hb_hanger_model', '') if obj else ''
        self.hanger_model = current if current else 'SCENE'
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        self.layout.prop(self, 'hanger_model')

    def execute(self, context):
        self._apply(context)
        return {'FINISHED'}


class hb_closets_OT_randomize_hangers(bpy.types.Operator):
    """Randomly assign a hanger model to every hanger in the room
    (stored as per-hanger overrides - right-click a hanger and pick
    Room Default to reset one)"""
    bl_idname = "hb_closets.randomize_hangers"
    bl_label = "Randomize Hangers"
    bl_options = {'UNDO'}

    def execute(self, context):
        import random
        from .. import pulls_closets
        files = pulls_closets.get_hanger_files()
        if len(files) < 2:
            self.report({'INFO'},
                        "Install the model pack to get more hangers")
            return {'CANCELLED'}
        count = 0
        for obj in context.scene.objects:
            if not obj.get(pulls_closets.TAG_HANGER):
                continue
            rod = obj.parent
            if rod is None or rod.get('hb_preview'):
                continue
            # Only garments that FIT this rod's section: the rod's
            # opening-local height is its clearance to the section
            # bottom, so double-hang rods draw shirts while long-hang
            # sections can pull dresses and coats.
            candidates = pulls_closets.hangers_that_fit(rod.location.z)
            if not candidates:
                continue
            choice = random.choice(candidates)
            obj['hb_hanger_model'] = choice
            model = pulls_closets.resolve_hanger_object(choice)
            if model is not None and obj.data is not model.data:
                obj.data = model.data
            count += 1
        if not count:
            self.report({'INFO'}, "No hangers in the room")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Randomized {count} hangers")
        return {'FINISHED'}


# How far Open Doors / Open Drawers stands every front open, as the reference's
# closet.open_doors did.
ROOM_OPEN_PERCENT = 70.0


def set_room_fronts_open(scene, percent, doors=True, drawers=True):
    """Stand every closet door and/or drawer in the scene open by a
    percentage (0 closes them). Writes the Open Door / Open Drawer
    figures on each opening and bay, hands back any one front's own
    clicked state so it follows them again, and moves the fronts there
    and then - only the drawing changes, so nothing is rebuilt.
    Returns how many fronts it moved."""
    pct = float(percent)
    count = 0
    is_door = types_closets.PART_ROLE_DOOR
    is_drawer = types_closets.PART_ROLE_DRAWER_FRONT
    # Each front is moved by what it is: a drawer front, or a tilt-out
    # hamper (a front that pulls out like one), answers Open Drawers;
    # every other door answers Open Doors. The figure written is the
    # one that front reads (current_open_frac): an opening's Open Door
    # or Open Drawer by its role, or for a front across a whole bay the
    # bay's Open Door, whichever kind it is.
    fronts = []
    for obj in scene.objects:
        role = obj.get('hb_part_role')
        if role not in (is_door, is_drawer):
            continue
        drawer_like = role == is_drawer or bool(obj.get('hb_is_hamper'))
        if not (drawers if drawer_like else doors):
            continue
        fronts.append(obj)
    with types_closets.suspend_recalc():
        for obj in fronts:
            parent = obj.parent
            if parent is None:
                continue
            if parent.get(types_closets.TAG_OPENING_CAGE):
                op = parent.hb_closet_opening
                name = ('open_door' if obj.get('hb_part_role') == is_door
                        else 'open_drawer')
                if abs(getattr(op, name) - pct) > 1e-6:
                    setattr(op, name, pct)
            elif parent.get(types_closets.TAG_BAY_CAGE):
                bp = parent.hb_closet_bay
                if abs(bp.open_door - pct) > 1e-6:
                    # Written past its update, which would re-solve the
                    # run: the fronts are moved below, nothing else
                    # changes.
                    bp['open_door'] = pct
        for obj in fronts:
            if obj.get('hb_part_role') == is_door:
                if 'hb_door_open' in obj:
                    del obj['hb_door_open']
                types_closets.apply_door_open(
                    obj, types_closets.current_open_frac(obj))
            else:
                if 'hb_drawer_open' in obj:
                    del obj['hb_drawer_open']
                types_closets.apply_drawer_open(
                    obj, types_closets.current_open_frac(obj))
            count += 1
    return count


class hb_closets_OT_open_room_fronts(bpy.types.Operator):
    """Stand every closet door and drawer front in the room open, or
    close them all. For the drawing only"""
    bl_idname = "hb_closets.open_room_fronts"
    bl_label = "Open Doors & Drawers"
    bl_options = {'UNDO'}

    open: bpy.props.BoolProperty(
        name="Open", default=True,
        description="Open the fronts (70%) rather than close them")  # type: ignore
    fronts: bpy.props.EnumProperty(
        name="Fronts",
        items=[('ALL', "All", "Doors and drawer fronts"),
               ('DOORS', "Doors", "Doors only"),
               ('DRAWERS', "Drawers", "Drawer fronts only")],
        default='ALL')  # type: ignore

    def execute(self, context):
        count = set_room_fronts_open(
            context.scene, ROOM_OPEN_PERCENT if self.open else 0.0,
            doors=self.fronts in ('ALL', 'DOORS'),
            drawers=self.fronts in ('ALL', 'DRAWERS'))
        if not count:
            self.report({'INFO'}, "No closet fronts in the room")
        return {'FINISHED'}


class hb_closets_OT_install_model_pack(bpy.types.Operator):
    """Install a downloaded model pack (.zip of hanger .blend files)
    into the user data folder - packed models never live in the
    library itself"""
    bl_idname = "hb_closets.install_model_pack"
    bl_label = "Install Model Pack"

    filepath: bpy.props.StringProperty(
        subtype='FILE_PATH', options={'SKIP_SAVE'})  # type: ignore
    filter_glob: bpy.props.StringProperty(
        default="*.zip", options={'HIDDEN'})  # type: ignore

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        import zipfile
        from .. import pulls_closets
        if not self.filepath or not os.path.isfile(self.filepath):
            self.report({'WARNING'}, "Select a model pack .zip")
            return {'CANCELLED'}
        dest = pulls_closets.user_hangers_dir(create=True)
        installed = 0
        try:
            with zipfile.ZipFile(self.filepath) as zf:
                for member in zf.namelist():
                    # Flatten to basenames: only .blend payloads land in
                    # the user folder (also defuses zip path traversal).
                    name = os.path.basename(member)
                    if not name.lower().endswith('.blend'):
                        continue
                    with zf.open(member) as src, \
                            open(os.path.join(dest, name), 'wb') as out:
                        out.write(src.read())
                    installed += 1
        except zipfile.BadZipFile:
            self.report({'ERROR'}, "Not a valid .zip file")
            return {'CANCELLED'}
        if not installed:
            self.report({'WARNING'}, "No models found in the pack")
            return {'CANCELLED'}
        pulls_closets.refresh()
        self.report({'INFO'}, f"Installed {installed} models")
        return {'FINISHED'}


class hb_closets_OT_get_more_hanger_models(bpy.types.Operator):
    """Open the dialog a host add-on offers for downloading more hanger
    models"""
    bl_idname = "hb_closets.get_more_hanger_models"
    bl_label = "Get More Hanger Models"

    @classmethod
    def poll(cls, context):
        from .. import pulls_closets
        return bool(pulls_closets.more_models_operator())

    def invoke(self, context, event):
        return self.execute(context)

    def execute(self, context):
        from .. import pulls_closets
        idname = pulls_closets.more_models_operator()
        if not idname or '.' not in idname:
            self.report({'WARNING'}, "No more hanger models are on offer")
            return {'CANCELLED'}
        mod, name = idname.split('.', 1)
        try:
            getattr(getattr(bpy.ops, mod), name)('INVOKE_DEFAULT')
        except Exception as exc:
            self.report({'ERROR'}, f"Could not open the download: {exc}")
            return {'CANCELLED'}
        return {'FINISHED'}


class hb_closets_OT_add_molding(bpy.types.Operator):
    """Add molding along every closet in the room using the selected
    profile (re-run after layout changes; clears each starter's previous
    run of the same kind first)."""
    bl_idname = "hb_closets.add_molding"
    bl_label = "Add Molding"
    bl_options = {'UNDO'}

    molding_kind: bpy.props.StringProperty(
        name="Kind", default='CROWN')  # type: ignore

    @classmethod
    def description(cls, context, properties):
        if properties.molding_kind == 'BASE':
            return ("Add base molding along the floor of every closet in "
                    "the room using the selected profile (hanging bays "
                    "are skipped)")
        return ("Add crown molding along the top of every closet in the "
                "room using the selected profile (bays under 60\" are "
                "skipped)")

    def execute(self, context):
        from .. import molding_closets
        kind = (self.molding_kind
                if self.molding_kind in molding_closets.KINDS else 'CROWN')
        base = kind == 'BASE'
        prop_name = ('closet_base_profile' if base
                     else 'closet_crown_profile')
        # A dynamic enum reads back empty until something sets it, so an
        # untouched dropdown falls through to the kind's standard profile
        # rather than quietly adding nothing.
        profile_name = (getattr(context.scene.hb_closets, prop_name, '')
                        or molding_closets.KINDS[kind][1])
        swapped = False
        if not base:
            resolved = molding_closets.resolve_crown_profile(profile_name,
                                                             context.scene)
            swapped = resolved != profile_name
            profile_name = resolved
        profile = molding_closets.load_profile(profile_name, kind)
        label = "Base" if base else "Crown"
        if profile is None:
            self.report({'WARNING'}, f"{label} profile not found")
            return {'CANCELLED'}
        add = (molding_closets.add_base_to_starter if base
               else molding_closets.add_crown_to_starter)
        made = 0
        for obj in context.scene.objects:
            # A corner unit takes crown round its L front (as the prior
            # library ran it); it has no base of its own.
            if (obj.get(types_closets.TAG_STARTER_CAGE)
                    and not (base and str(obj.get('CLASS_NAME', '')
                                          ).startswith('LShelf'))):
                made += add(obj, profile)
        if made == 0:
            skipped = ("hanging bays are skipped" if base
                       else "bays under 60\" are skipped")
            self.report({'INFO'}, f"No qualifying runs ({skipped})")
            return {'CANCELLED'}
        if swapped:
            self.report({'WARNING'},
                        f"Added L crown to {made} runs - light shield is "
                        "not available for this material")
        else:
            self.report({'INFO'}, f"Added {label.lower()} to {made} runs")
        return {'FINISHED'}


class hb_closets_OT_delete_molding(bpy.types.Operator):
    """Remove closet molding from the room"""
    bl_idname = "hb_closets.delete_molding"
    bl_label = "Clear Closet Molding"
    bl_options = {'UNDO'}

    # Empty clears both runs; a kind clears just that one.
    molding_kind: bpy.props.StringProperty(name="Kind", default="")  # type: ignore

    @classmethod
    def description(cls, context, properties):
        if properties.molding_kind == 'BASE':
            return "Remove all closet base molding from the room"
        if properties.molding_kind == 'CROWN':
            return "Remove all closet crown molding from the room"
        return "Remove all closet molding from the room"

    def execute(self, context):
        from .. import molding_closets
        kind = self.molding_kind or None
        removed = 0
        for obj in list(context.scene.objects):
            if not obj.get(molding_closets.TAG_MOLDING):
                continue
            if kind is not None and obj.get(
                    molding_closets.PROP_MOLDING_KIND, 'CROWN') != kind:
                continue
            bpy.data.objects.remove(obj, do_unlink=True)
            removed += 1
        self.report({'INFO'}, f"Removed {removed} molding runs")
        return {'FINISHED'}


classes = (
    hb_closets_OT_toggle_mode,
    hb_closets_OT_place_starter,
    hb_closets_OT_insert_bay,
    hb_closets_OT_change_number_of_openings,
    hb_closets_OT_delete_bay,
    hb_closets_OT_add_part,
    hb_closets_OT_place_misc_part,
    hb_closets_OT_continuous_top_prompts,
    hb_closets_OT_place_bay_countertop,
    hb_closets_OT_place_slab_countertop,
    hb_closets_OT_corner_bay_prompts,
    hb_closets_OT_corner_opening_prompts,
    hb_closets_OT_corner_opening_config,
    hb_closets_OT_l_divider_prompts,
    hb_closets_OT_remove_l_divider,
    hb_closets_OT_slab_countertop_prompts,
    hb_closets_OT_slab_field_joint,
    hb_closets_OT_delete_slab_countertop,
    hb_closets_OT_bay_countertop_prompts,
    hb_closets_OT_delete_bay_countertop,
    hb_closets_OT_delete_bay_cleat,
    hb_closets_OT_bay_cleat_prompts,
    hb_closets_OT_rod_prompts,
    hb_closets_OT_wall_rod_prompts,
    hb_closets_OT_misc_part_prompts,
    hb_closets_OT_panel_prompts,
    hb_closets_OT_add_adj_shelves,
    hb_closets_OT_add_drawers,
    hb_closets_OT_drawer_accessory,
    hb_closets_OT_resize_drawer_for_tray,
    hb_closets_OT_add_doors,
    hb_closets_OT_add_cubbies,
    hb_closets_OT_divide_opening,
    hb_closets_OT_split_opening,
    hb_closets_OT_add_rollouts,
    hb_closets_OT_add_slanted_shelves,
    hb_closets_OT_add_accessory,
    hb_closets_OT_place_accessory,
    hb_closets_OT_accessory_prompts,
    hb_closets_OT_fit_opening_to_accessory,
    hb_closets_OT_change_bay,
    hb_closets_OT_change_opening,
    hb_closets_OT_copy_bay,
    hb_closets_OT_paste_bay,
    hb_closets_OT_copy_opening,
    hb_closets_OT_paste_opening,
    hb_closets_OT_clear_opening,
    hb_closets_OT_clear_bay,
    hb_closets_OT_adj_shelf_step,
    hb_closets_OT_front_style,
    hb_closets_OT_front_pull,
    hb_closets_OT_set_pull_location,
    hb_closets_OT_lock_l_shelf,
    hb_closets_OT_lock_shelf,
    hb_closets_OT_adj_shelf_prompts,
    hb_closets_OT_part_comments,
    hb_closets_OT_update_toe_kicks,
    hb_closets_OT_rod_bracket_machining,
    hb_closets_OT_update_hanging_heights,
    hb_closets_OT_cleat_prompts,
    hb_closets_OT_restore_removed_parts,
    hb_closets_OT_delete_part,
    hb_closets_OT_delete_starter,
    hb_closets_OT_starter_prompts,
    hb_closets_OT_bay_prompts,
    hb_closets_OT_fixed_shelf_prompts,
    hb_closets_OT_opening_prompts,
    hb_closets_OT_set_corner_clearance,
    hb_closets_OT_add_molding,
    hb_closets_OT_delete_molding,
    hb_closets_OT_change_hanger,
    hb_closets_OT_install_model_pack,
    hb_closets_OT_get_more_hanger_models,
    hb_closets_OT_randomize_hangers,
    hb_closets_OT_open_room_fronts,
)

_register_classes, _unregister_classes = \
    bpy.utils.register_classes_factory(classes)


@bpy.app.handlers.persistent
def _stop_island_dims_on_load(*_args):
    """A file opening while an island dialog is up closes the dialog
    without telling it; its temporary dims go with the old file."""
    _IslandDialogDims.stop()


def register():
    _register_classes()
    if _stop_island_dims_on_load not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_stop_island_dims_on_load)


def unregister():
    # An island dialog's temporary dims must not outlive the add-on.
    _IslandDialogDims.stop()
    if _stop_island_dims_on_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_stop_island_dims_on_load)
    _unregister_classes()
