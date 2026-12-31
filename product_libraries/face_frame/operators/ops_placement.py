"""Modal placement operator for face frame cabinets.

Drags a wireframe preview cage around the scene during placement; the
real cabinet is built only on commit, so cancel cleanly removes the
preview without leaving construction debris.

Behaviors:
  * Cursor follows mouse; wall is detected by raycast, with a fallback
    to nearest-wall-by-floor-projection so a missed raycast at a
    grazing angle doesn't unstick from the wall (prevents flicker).
  * Front/back side decision uses hysteresis - a 1" tolerance band
    around the wall centerline before flipping sides. Without this,
    sub-pixel cursor wobble at the wall surface flickers between front
    and back placement.
  * On a wall: cabinet width = available gap (between neighbors and
    wall ends), parented to wall, slid along its X axis. Bay quantity
    auto-fits the gap unless the user has overridden it via arrow keys.
  * Off a wall: cabinet width = scene's default_cabinet_width, bay
    quantity stays at the user's last value.
  * Up/down arrows: manually adjust bay quantity (1-10).
  * Click commits, Esc/right-click cancels.

The cage uses Mirror Y on its GeoNodeCage input. Default cage extends
+Y from origin, but face-frame cabinets extend -Y from origin (origin
at the back face). Mirror Y flips the cage to extend -Y too, so cage
position == cabinet position with no offset gymnastics.

The cage is flagged HB_CURRENT_DRAW_OBJ so hb_snap raycasts skip it
(prevents self-snap).
"""

import bpy
from .... import units
from .... import hb_utils
import math
from mathutils import Vector, Matrix
from mathutils.geometry import intersect_line_plane, intersect_point_line
from bpy_extras import view3d_utils

from .. import types_face_frame
from .. import types_face_frame_corner
from .. import bay_presets
from .. import props_hb_face_frame
from .. import exposure
from .. import blind_pairs
from .. import end_shelf_ends
from .. import upper_over_refrigerator
from .. import upper_bay_layout
from ...common import appliance_geo
from ...common import corbels
from . import ops_cabinet
from .... import hb_placement, hb_types, units


_MAX_BAY_WIDTH = units.inch(36.0)
_BAY_QTY_MIN = 1
_BAY_QTY_MAX = 10

# Hysteresis band for front/back side detection. Cursor must cross the
# wall centerline by this distance before the side flips. Without it,
# a cursor pressed against the wall surface flickers between sides
# every frame (each tiny mouse jitter changes which side of the wall
# centerline the cursor is on).
_FRONT_BACK_HYSTERESIS = units.inch(1.0)

# Plan-view detection threshold. abs(view_z) > 0.7 means the camera is
# looking mostly down, so we should project the cursor onto the floor
# plane to decide front/back side rather than using raycast hit Y
# directly. (In plan view, the raycast usually hits the wall's top
# face, not its front/back faces.)
_PLAN_VIEW_THRESHOLD = 0.7

# Wall snap distance for the floor-projection fallback. If the cursor
# (projected onto the floor plane) is within this distance of any
# wall's centerline, that wall is selected even if the raycast missed.
_WALL_SNAP_DISTANCE = units.inch(6.0)

# Tolerance for deciding a corner-arm continuation lands against a wall.
# The new cabinet's back-face midpoint must be within this of a wall face
# line (and parallel to it) for the run to fill on that wall instead of
# going peninsula.
_CORNER_WALL_BEHIND_TOL = units.inch(2.0)


def _find_wall_root(obj):
    """Walk obj's parent chain to the nearest object tagged IS_WALL_BP.

    Raycasts often land on a child mesh of the wall (cage geometry,
    decoration parts) rather than the wall root itself, so we walk up.
    """
    current = obj
    while current is not None:
        if 'IS_WALL_BP' in current:
            return current
        current = current.parent
    return None


def _upper_mount_z(cabinet_class, scene_props):
    """Floor->bottom Z for an upper at placement. Defaults to the scene
    wall-cabinet location; a class may override via `default_z_location`."""
    z = getattr(cabinet_class, 'default_z_location', None)
    return z if z is not None else scene_props.default_wall_cabinet_location


def _mounts_as_upper(cabinet_class):
    """True if a class should be PLACED at the upper mount height even when
    its cabinet_type isn't UPPER. The Mirror Frame is a PANEL (flat, no
    carcass) but hangs on the wall like an upper, so it sets
    `mounts_as_upper = True`. Used alongside the cabinet_type == 'UPPER'
    checks at every placement Z gate."""
    return cabinet_class is not None and (
        getattr(cabinet_class, 'default_cabinet_type', None) == 'UPPER'
        or getattr(cabinet_class, 'mounts_as_upper', False))


def _cabinet_type_for_name(cabinet_name):
    """Map a library cabinet name to its cabinet_type code.

    Read from the actual dispatched class's default_cabinet_type so
    explicitly-dispatched products whose NAME lacks an 'Upper'/'Tall'
    keyword (e.g. the recessed medicine cabinet -> an upper) still
    resolve correctly; the name heuristics are only a fallback.
    """
    cls = types_face_frame.get_cabinet_class(cabinet_name)
    if cls is not None:
        return getattr(cls, 'default_cabinet_type', 'BASE')
    if cabinet_name == 'Panel':
        return 'PANEL'
    if 'Upper' in cabinet_name:
        return 'UPPER'
    if 'Tall' in cabinet_name or 'Refrigerator Cabinet' in cabinet_name:
        return 'TALL'
    return 'BASE'


def _cage_dimensions(scene_props, cabinet_type):
    """Return (depth, height) per the relevant scene defaults. Panel
    uses fixed defaults rather than scene props - it's a fixed library
    size, not a configurable cabinet class.
    """
    if cabinet_type == 'PANEL':
        return (units.inch(0.75), units.inch(30.0))
    if cabinet_type == 'UPPER':
        return (scene_props.upper_cabinet_depth,
                scene_props.upper_cabinet_height)
    if cabinet_type == 'TALL':
        return (scene_props.tall_cabinet_depth,
                scene_props.tall_cabinet_height)
    return (scene_props.base_cabinet_depth,
            scene_props.base_cabinet_height)


# Catalog names that place a range hood: the plain (metal) hood and the
# same hood with its wood hood built on placement.
RANGE_HOOD_NAMES = ("Range Hood", "Wood Hood")

# A face frame dishwasher opening runs the full base height (34-1/2"
# box), so the unit fills it and the top gap is the only gap above.
FF_DISHWASHER_HEIGHT = units.inch(34.5)


def _appliance_dimensions(scene_props, appliance_name):
    """Return (width, height, depth) for an appliance preview cage and
    final placement. Falls back to the appliance class's class-level
    defaults when no scene-prop override exists for that field.

    Range Hood is the special case: its height fills from its mount Z
    up to the scene ceiling so the hood reads as a duct enclosure. If
    the ceiling sits at or below the mount Z (mis-configured scene),
    the class default keeps it visible at a sane size.
    """
    cls = types_face_frame.APPLIANCE_NAME_DISPATCH.get(appliance_name)
    if cls is None:
        return (units.inch(24), units.inch(34), units.inch(24))
    if appliance_name == "Corbel":
        return cls.size_for(corbel_style_key())
    if appliance_name == "Dishwasher":
        return (scene_props.dishwasher_width, FF_DISHWASHER_HEIGHT, cls.depth)
    if appliance_name == "Range":
        return (scene_props.range_width, cls.height, cls.depth)
    if appliance_name == "Standalone Refrigerator":
        # A standalone unit starts at the appliance's own standard width,
        # not the (wider) refrigerator cabinet width; type W to change it.
        return (cls.width, scene_props.refrigerator_height, cls.depth)
    if appliance_name in RANGE_HOOD_NAMES:
        ceiling = bpy.context.scene.home_builder.ceiling_height
        mount_z = _appliance_z_location(scene_props, appliance_name)
        height = max(ceiling - mount_z, cls.height)
        # Width follows range_width so the hood opens sized to the range
        # below it; the user can type a width override during placement.
        return (scene_props.range_width, height, cls.depth)
    return (cls.width, cls.height, cls.depth)


def _build_placed_wood_hood(hood_obj):
    """Build the wood hood on a freshly placed range hood, with the
    options the hood dialog starts a new one from (its taper seeded
    from the hood's width, as the dialog does)."""
    from ...common import wood_hoods
    opts = dict(wood_hoods._CUSTOM_DEFAULTS)
    width = wood_hoods._HoodWrap(hood_obj).get_input('Dim X')
    opts['top_width'] = width / 2.0
    hood_obj[wood_hoods.HOOD_CUSTOM_PROP] = opts
    wood_hoods.build_wood_hood(hood_obj, 'CUSTOM')


def _appliance_z_location(scene_props, appliance_name):
    """Return the cage Z origin for an appliance.

    Range Hood mounts at the upper-cabinet base height (same Z as wall
    cabinets) so it reads as the bay above the range. Everything else
    sits on the floor (Z=0); the operator's invoke uses cursor Z for
    the floor case so the user can rough in shelf/island placements.
    """
    if appliance_name in RANGE_HOOD_NAMES:
        return scene_props.default_wall_cabinet_location
    if appliance_name == "Corbel":
        # Top of the corbel under the countertop overhang: its top at
        # the base cabinet height.
        _w, h, _d = corbels.Corbel.size_for(corbel_style_key())
        return max(scene_props.base_cabinet_height - h, 0.0)
    return None  # caller falls back to cursor / hit Z


# The corbel style the next placement uses: picked from the library's
# style list right before placing, remembered for the next one.
CORBEL_STYLE_SCENE_KEY = 'hb_corbel_style'


def corbel_style_key(context=None):
    scene = (context or bpy.context).scene
    return scene.get(CORBEL_STYLE_SCENE_KEY)


# What a corbel can mount on: cabinets of either library, and hoods.
_CORBEL_PRODUCT_TAGS = ('IS_FACE_FRAME_CABINET_CAGE',
                        'IS_FRAMELESS_CABINET_CAGE')


def _corbel_mount_product(hit_object, preview_obj):
    """The cabinet or hood root under the cursor, or None. Another
    corbel is never a mount."""
    cur = hit_object
    while cur is not None:
        if cur is preview_obj or cur.get(corbels.CORBEL_TAG):
            return None
        if any(cur.get(t) for t in _CORBEL_PRODUCT_TAGS):
            return cur
        if cur.get('IS_APPLIANCE') and cur.get('APPLIANCE_TYPE') == 'HOOD':
            return cur
        cur = cur.parent
    return None


def _find_center_snap(hit_object, wall, kinds, cab_z_range):
    """Walk up from hit_object looking for a center-snap target.

    Used by placement to anchor a cabinet/appliance horizontally on
    a window (base cabinet under window) or on an existing product
    (range hood above a cabinet bay or cabinet body).

    kinds is a set; any of:
      'WINDOW'   - IS_WINDOW_BP wrapper; finds its child geo cage,
                   honors a height-collision check so an upper cabinet
                   doesn't try to center on a window it would hit.
      'BAY'      - IS_FACE_FRAME_BAY_CAGE; matches when the hit is on
                   a door / drawer front whose parent chain runs through
                   the bay. More-specific match than CABINET, so checked
                   first within the same parent-walk iteration.
      'PRODUCT'  - IS_FACE_FRAME_CABINET_CAGE / IS_FRAMELESS_CABINET_CAGE
                   / IS_APPLIANCE. Matches when no bay is in the chain
                   (cursor on a stile / carcass / appliance shell).

    cab_z_range is the (z_start, z_end) wall-local bounds of the
    object being placed. Used only for the WINDOW height-collision
    check; other kinds skip it (the hood mounts above floor products
    by construction).

    Returns (center_x, kind, width) in wall-local coordinates, or
    (None, None, None) when no qualifying target is found.
    """
    if hit_object is None or wall is None:
        return None, None, None

    cab_z_start, cab_z_end = cab_z_range
    target_obj = None
    target_kind = None

    current = hit_object
    while current is not None and current is not wall:
        # Bay cage is checked before product so a hit on a door
        # front (whose chain runs door -> pivot -> opening -> bay
        # -> cabinet root) returns the bay rather than the whole
        # cabinet.
        if 'BAY' in kinds and current.get('IS_FACE_FRAME_BAY_CAGE'):
            target_obj = current
            target_kind = 'BAY'
            break
        if 'PRODUCT' in kinds:
            if (current.get('IS_FACE_FRAME_CABINET_CAGE')
                    or current.get('IS_FRAMELESS_CABINET_CAGE')
                    or current.get('IS_APPLIANCE')):
                target_obj = current
                target_kind = 'PRODUCT'
                break
        if 'WINDOW' in kinds and current.get('IS_WINDOW_BP'):
            # Window may be a single object marked both IS_WINDOW_BP
            # and IS_GEONODE_CAGE (current convention) or a wrapper
            # whose IS_GEONODE_CAGE child carries the dimensions
            # (older window builds). Probe self first, then children.
            if current.get('IS_GEONODE_CAGE'):
                target_obj = current
                target_kind = 'WINDOW'
                break
            for child in current.children:
                if child.get('IS_GEONODE_CAGE'):
                    target_obj = child
                    target_kind = 'WINDOW'
                    break
            if target_obj is not None:
                break
        current = current.parent

    if target_obj is None:
        return None, None, None

    # Compute the target's width using whichever accessor fits its kind.
    try:
        if target_kind == 'PRODUCT' and target_obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            tgt_width = target_obj.face_frame_cabinet.width
        elif target_kind == 'PRODUCT' and target_obj.get('IS_FRAMELESS_CABINET_CAGE'):
            # Frameless cabinets are GeoNodeCage with an array modifier;
            # total width = cell width * count.
            cage = hb_types.GeoNodeObject(target_obj)
            cell_w = cage.get_input('Dim X')
            count = 1
            for mod in target_obj.modifiers:
                if mod.type == 'ARRAY':
                    count = mod.count
                    break
            tgt_width = cell_w * count
        else:
            cage = hb_types.GeoNodeObject(target_obj)
            tgt_width = cage.get_input('Dim X')
    except Exception:
        return None, None, None

    if tgt_width is None or tgt_width <= 0.0:
        return None, None, None

    # Wall-local X bounds via matrix_world. Two corners of the cage
    # at local (0,0,0) and (width,0,0) map to wall-local (x0,_,_)
    # and (x1,_,_); back-side rotation flips x0 > x1, hence min/max.
    wall_inv = wall.matrix_world.inverted()
    p0 = wall_inv @ (target_obj.matrix_world @ Vector((0.0, 0.0, 0.0)))
    p1 = wall_inv @ (target_obj.matrix_world @ Vector((tgt_width, 0.0, 0.0)))
    tgt_x_min = min(p0.x, p1.x)
    tgt_x_max = max(p0.x, p1.x)

    if target_kind == 'WINDOW':
        try:
            tgt_height = hb_types.GeoNodeObject(target_obj).get_input('Dim Z')
        except Exception:
            return None, None, None
        # Window cages are wall-parented, so location.z is wall-local
        # and matches the cabinet's wall-local Z directly.
        # Tolerance is needed because Blender stores location in float32:
        # a window resting at 36" reports 0.9143999814987183m while a
        # 36"-tall cabinet's computed top is 0.9144m exactly. Touching
        # ranges shouldn't count as colliding.
        eps = units.inch(0.0625)
        tgt_z_start = target_obj.location.z
        tgt_z_end = tgt_z_start + tgt_height
        if cab_z_start + eps < tgt_z_end and tgt_z_start + eps < cab_z_end:
            return None, None, None

    center_x = (tgt_x_min + tgt_x_max) / 2.0
    return center_x, target_kind, (tgt_x_max - tgt_x_min)


def _auto_bay_qty(cabinet_width):
    """Fewest bays that keep every bay at or under _MAX_BAY_WIDTH.

    A max-width rule, not an average-width target: a cabinet only
    gains a bay when it would otherwise exceed the cap, so widths
    stay as large (and bay counts as low) as the cap allows.
    """
    # Epsilon against float32 width storage so a cabinet sitting
    # exactly on the cap - or a hair over from rounding - stays at
    # the lower bay count instead of tipping into an extra bay.
    eps = units.inch(0.0625)
    qty = math.ceil((cabinet_width - eps) / _MAX_BAY_WIDTH)
    return max(_BAY_QTY_MIN, min(qty, _BAY_QTY_MAX))


def _range_under_cursor(hit_object):
    """Walk up from a raycast hit; return the Range appliance the
    cursor is over, or None. Used to trigger the sink-facing-range
    island placement layout.
    """
    current = hit_object
    while current is not None:
        if (current.get('IS_APPLIANCE')
                and current.get('APPLIANCE_TYPE') == 'RANGE'):
            return current
        current = current.parent
    return None


def _cabinet_under_cursor(hit_object):
    """Walk up from a raycast hit; return the face frame cabinet root
    the cursor is over, or None. A plain parent-walk, so it resolves
    wall-mounted cabinets too (snap helpers stop the chain at walls).
    """
    current = hit_object
    while current is not None:
        if current.get(types_face_frame.TAG_CABINET_CAGE):
            return current
        current = current.parent
    return None


def _bay_under_cursor(hit_object):
    """Walk up from a raycast hit; return the face frame bay cage the
    cursor is over, or None when the hit isn't on a bay (e.g. an end
    stile or another cabinet-level part).
    """
    current = hit_object
    while current is not None:
        if current.get(types_face_frame.TAG_BAY_CAGE):
            return current
        current = current.parent
    return None


def _cage_world_matrix(cage):
    """Trustworthy world matrix for a (possibly hidden) opening cage.

    A HIDDEN cage with no visible children is never evaluated by the
    depsgraph, so its matrix_world can be stale -- exactly the state of
    an EMPTY opening's cage in every selection mode but Openings (which
    is why the snap used to work only after visiting that mode once).
    Composing pure basis data all the way up is no good either: chained
    walls position themselves with CONSTRAINTS (an L room's second wall
    is a COPY_LOCATION off the first), which basis data can't see.

    So: anchor at the cabinet ROOT's evaluated matrix_world -- fresh,
    because its visible parts keep it in the depsgraph, and inclusive
    of any wall constraints -- and compose only the root-to-cage chain
    from basis data (those are plain parented cages with no
    constraints of their own).
    """
    root = types_face_frame.find_cabinet_root(cage)
    chain = []
    node = cage
    while node is not None and node is not root:
        chain.append(node)
        node = node.parent
    if root is None or node is not root:
        return cage.matrix_world.copy()
    m = root.matrix_world.copy()
    for n in reversed(chain):
        m = m @ (n.matrix_parent_inverse @ n.matrix_basis)
    return m


def _opening_under_cursor(context, view_point, hit_location):
    """The face-frame opening cage the VIEW RAY passes through, or None.

    Surface hits are useless here: through an OPEN bay the ray sails
    past the hidden wireframe cages and lands on whatever is behind --
    the carcass back at best, the WALL behind the cabinet when the bay
    has no back at all. So instead of classifying the hit surface, the
    ray from the viewer through the cursor is intersected with every
    opening cage's FRONT PLANE and checked against the opening rect
    (padded a little so the frame area still resolves to the nearer
    opening). Only intersections at or in front of the actual hit
    count (slack covers proud fronts), which keeps cabinets behind an
    aimed-at wall from grabbing the shelf. Nearest plane wins.
    """
    if view_point is None or hit_location is None:
        return None
    direction = hit_location - view_point
    ray_len = direction.length
    if ray_len <= 0.0:
        return None
    direction = direction / ray_len
    pad = units.inch(0.75)
    slack = units.inch(4.0)   # doors / drawer fronts sit proud of the box
    from .. import dim_edit_overlay
    space = context.space_data
    shown = {}
    best = None
    best_t = None
    for cage in context.scene.objects:
        if not cage.get(types_face_frame.TAG_OPENING_CAGE):
            continue
        root = types_face_frame.find_cabinet_root(cage)
        if root is None or root.get(types_face_frame.FLOATING_SHELF_TAG):
            continue
        # An opening in a cabinet that cannot be seen - its wall hidden,
        # the cabinet hidden, local view - takes nothing. The cages are
        # hidden by design, so the cabinet is asked instead.
        if root not in shown:
            shown[root] = dim_edit_overlay._cabinet_shown(root, space)
        if not shown[root]:
            continue
        try:
            gn = hb_types.GeoNodeCage(cage)
            dx = gn.get_input('Dim X')
            dy = gn.get_input('Dim Y')
            dz = gn.get_input('Dim Z')
        except Exception:
            continue
        if not dx or not dz:
            continue
        if not dy:
            dy = root.face_frame_cabinet.depth
        inv = _cage_world_matrix(cage).inverted()
        o = inv @ view_point
        d = inv.to_3x3() @ direction
        # Slab-method ray/box in cage space: origin at the opening's
        # front-bottom-left, +Y toward the back, padded a little in X/Z
        # so the frame area still resolves to the nearer opening.
        lo = (-pad, -units.inch(1.0), -pad)
        hi = (dx + pad, dy, dz + pad)
        t_near, t_far = 0.0, ray_len + slack
        ok = True
        for axis in range(3):
            da = d[axis]
            oa = o[axis]
            if abs(da) < 1e-9:
                if oa < lo[axis] or oa > hi[axis]:
                    ok = False
                    break
                continue
            t0 = (lo[axis] - oa) / da
            t1 = (hi[axis] - oa) / da
            if t0 > t1:
                t0, t1 = t1, t0
            t_near = max(t_near, t0)
            t_far = min(t_far, t1)
            if t_near > t_far:
                ok = False
                break
        if not ok:
            continue
        if best_t is None or t_near < best_t:
            best, best_t = cage, t_near
    return best


def _corner_snap_target_under_cursor(hit_object, hit_location):
    """Resolve a CORNER cabinet under the cursor as a snap target, even
    when it is parented to a wall.

    The generic detect_cabinet_snap_target -> find_cabinet_bp stops the
    parent walk at IS_WALL_BP, so a wall-mounted corner cabinet is never
    returned. For a peninsula we DO want to continue a run off such a
    corner's projecting return, so this resolves the cabinet cage WITHOUT
    the wall cutoff (via _cabinet_under_cursor) and accepts only corner
    cabinets - ordinary wall cabinets remain non-targets off-wall.

    Side is decided exactly like detect_cabinet_snap_target (hit X vs the
    cabinet's local mid-width). Returns (corner_obj, 'LEFT'|'RIGHT') or
    (None, None).
    """
    if hit_location is None:
        return (None, None)
    cab = _cabinet_under_cursor(hit_object)
    if cab is None or not _is_corner_cabinet(cab):
        return (None, None)
    try:
        width = hb_types.GeoNodeObject(cab).get_input('Dim X')
    except Exception:
        return (None, None)
    if width is None:
        return (None, None)
    local = cab.matrix_world.inverted() @ hit_location
    side = 'LEFT' if local.x < width / 2 else 'RIGHT'
    return (cab, side)


def _facing_axes(obj):
    """World front (-Y) and width (+X) axes of a Mirror-Y cage,
    flattened to the floor plane and normalized.
    """
    m3 = obj.matrix_world.to_3x3()
    front_dir = m3 @ Vector((0.0, -1.0, 0.0))
    front_dir.z = 0.0
    front_dir.normalize()
    width_dir = m3 @ Vector((1.0, 0.0, 0.0))
    width_dir.z = 0.0
    width_dir.normalize()
    return front_dir, width_dir


def _quarter_turn_rotation(angle_z):
    """True when the R-key rotation is a quarter turn (90 / 270 deg) -
    the intent signal that wall placement should go peninsula (side
    against the wall) instead of the default back-against-wall fill.
    0 / 180 stay on the normal wall path, where the wall owns facing.
    """
    return abs((angle_z % math.pi) - math.pi / 2.0) < 0.01


def _detect_wall(op, context):
    """Find a wall via raycast or floor-projection fallback.

    Returns the wall object or None. May update op.hit_location to a
    projected floor point if the fallback path is used.

    The fallback exists so cursor flicker on wall surfaces (which
    causes raycasts to occasionally miss the wall) doesn't kick the
    cabinet off the wall mid-placement.

    A curved wall is only found for an operator that places onto arcs
    (PLACES_ON_CURVED_WALLS); for the rest it is floor.
    """
    curved = getattr(op, 'curved_wall_hit', None)
    if curved is not None and getattr(op, 'PLACES_ON_CURVED_WALLS', False):
        return curved
    if op.hit_object is not None:
        wall = _find_wall_root(op.hit_object)
        if wall is not None:
            return wall
    return _find_nearest_wall_from_cursor(op, context)


def _find_nearest_wall_from_cursor(op, context):
    """Project cursor onto floor plane and find nearest wall within snap.

    Side effect: updates op.hit_location to the projected floor point
    on the wall so downstream positioning math still has a valid
    world-space point even though the raycast missed.
    """
    region = op.region
    if region is None:
        return None
    rv3d = region.data
    if rv3d is None:
        return None

    view_origin = view3d_utils.region_2d_to_origin_3d(
        region, rv3d, op.mouse_pos)
    view_dir = view3d_utils.region_2d_to_vector_3d(
        region, rv3d, op.mouse_pos)
    floor_point = intersect_line_plane(
        view_origin,
        view_origin + view_dir * 10000,
        Vector((0, 0, 0)),
        Vector((0, 0, 1)),
    )
    if not floor_point:
        return None

    cursor_2d = Vector((floor_point.x, floor_point.y))
    nearest_wall = None
    nearest_distance = _WALL_SNAP_DISTANCE
    on_arcs = getattr(op, 'PLACES_ON_CURVED_WALLS', False)

    for obj in context.scene.objects:
        if 'IS_WALL_BP' not in obj:
            continue
        # A hidden wall is not somewhere to put anything.
        if not hb_placement.object_shown(obj, context.space_data):
            continue
        try:
            wall = hb_types.GeoNodeWall(obj)
            if not wall.has_modifier():
                continue
            wall_length = wall.get_input('Length')
            wall_thickness = wall.get_input('Thickness')
        except Exception:
            continue

        if hb_types.is_curved_wall(obj):
            # Measured to the arc, not its chord
            if not on_arcs:
                continue
            from ....operators import walls as hb_walls
            station, off = hb_walls.curved_wall_station(obj, floor_point)
            distance = abs(off - wall_thickness / 2)
            if 0.0 < station < wall_length and distance < nearest_distance:
                nearest_distance = distance
                nearest_wall = obj
                op.hit_location = Vector((floor_point.x, floor_point.y, 0))
            continue

        wall_matrix = obj.matrix_world
        local_start = Vector((0, wall_thickness / 2, 0))
        local_end = Vector((wall_length, wall_thickness / 2, 0))
        world_start = wall_matrix @ local_start
        world_end = wall_matrix @ local_end
        start_2d = Vector((world_start.x, world_start.y))
        end_2d = Vector((world_end.x, world_end.y))

        closest, percent = intersect_point_line(
            cursor_2d, start_2d, end_2d)
        closest_2d = Vector(closest[:2])
        if percent < 0:
            closest_2d = start_2d
        elif percent > 1:
            closest_2d = end_2d

        distance = (cursor_2d - closest_2d).length
        if distance < nearest_distance and 0 <= percent <= 1:
            nearest_distance = distance
            nearest_wall = obj
            # Update hit_location so downstream code has a valid
            # world-space point on/near the wall to work with.
            op.hit_location = Vector(
                (floor_point.x, floor_point.y, 0))

    return nearest_wall


def _is_corner_cabinet(obj):
    """Return True if `obj` is a face frame corner cabinet root.

    Detected by the face_frame_cabinet PropertyGroup's corner_type
    being anything other than 'NONE' (e.g., 'PIE_CUT', 'DIAGONAL',
    'INSIDE_CORNER'). Returns False for regular cabinets, frameless
    cabinets, and any object without the PropertyGroup.
    """
    ff = getattr(obj, 'face_frame_cabinet', None)
    if ff is None:
        return False
    return getattr(ff, 'corner_type', 'NONE') != 'NONE'


def _compute_corner_left_snap_transform(snap_obj, new_object_width):
    """LEFT-snap transform for a face frame corner cabinet.

    A corner cabinet is L-shaped: its "left arm" runs the full
    depth of the cabinet (Dim Y) along the perpendicular wall (the
    one the corner cabinet's parent wall meets at the room corner).
    The face_frame_cabinet.left_depth value is the *thickness* of
    the left arm (perpendicular to its length axis), not its length;
    the length is the cabinet's overall depth.

    Continuing a cabinet run "to the left" of a corner cabinet means
    continuing along the perpendicular wall - which requires the new
    cabinet to be rotated 90 CCW relative to the corner cabinet so
    its back faces the perpendicular wall, and offset so its right
    edge lands at the end of the left arm.

    Math in the corner cabinet's local frame:
      - Origin at (0, -(corner_depth + new_object_width), 0).
        After +90 CCW rotation, the new cabinet's local +X axis
        maps to corner-local +Y direction, so its right edge
        (local x = new_object_width) lands at corner-local
        y = -corner_depth - the end of the left arm.
      - Rotation: corner's Z rotation + pi/2

    Uses matrix_world (not local loc/rot) so it is correct whether the
    corner cabinet is free-standing OR parented to a wall - the latter
    lets a peninsula run snap off a wall-mounted corner's left return.

    Returns (Vector, Euler) world-space, or None if corner depth
    isn't readable.
    """
    ff = getattr(snap_obj, 'face_frame_cabinet', None)
    if ff is None:
        return None
    try:
        corner_depth = ff.depth
    except AttributeError:
        return None

    mw = snap_obj.matrix_world
    base_rot = mw.to_euler()
    rot_z = base_rot.z
    local_offset = Vector((0, -(corner_depth + new_object_width), 0))
    world_offset = Matrix.Rotation(rot_z, 4, 'Z') @ local_offset
    new_loc = mw.translation + world_offset

    base_rot.z = rot_z + math.pi / 2
    return (new_loc, base_rot)


def _compute_corner_right_snap_transform(snap_obj, new_object_width):
    """RIGHT-return snap transform for a face frame corner cabinet -
    the mirror of _compute_corner_left_snap_transform.

    The corner cabinet's right arm runs along its local +X by the Dim X
    footprint width; the arm's outer end is the bounding-box right face
    at x = Dim X. Continuing a run "to the right" keeps the corner's
    orientation and butts the new cabinet's left edge (local x = 0) to
    that end - so the offset is just (Dim X, 0, 0) and the rotation is
    unchanged.

    World-space (matrix_world), so it works for a free-standing OR a
    wall-mounted corner cabinet. For a free-standing corner this matches
    the old generic box-snap result exactly (offset == Dim X, same rot).

    Returns (Vector, Euler) world-space, or None if Dim X is unreadable.
    """
    try:
        width = hb_types.GeoNodeObject(snap_obj).get_input('Dim X')
    except Exception:
        return None
    if width is None:
        return None

    mw = snap_obj.matrix_world
    base_rot = mw.to_euler()
    rot_z = base_rot.z
    local_offset = Vector((width, 0.0, 0.0))
    world_offset = Matrix.Rotation(rot_z, 4, 'Z') @ local_offset
    new_loc = mw.translation + world_offset
    return (new_loc, base_rot)


def _wall_behind_corner_snap(op, context, corner_obj, side, new_width):
    """Return the wall the new cabinet's back would sit against if the run
    continued off ``corner_obj``'s ``side`` arm, or None if that
    continuation projects into open space (peninsula).

    Distinguishes an inside corner / along-wall run (a wall sits behind the
    new cabinet -> fill on it) from a corner return projecting into the room
    (no wall behind -> peninsula). Computes the same corner-snap transform
    ``_position_free`` would use, takes the new cabinet's back-face midpoint
    on the floor, and looks for a wall face line coincident (within
    ``_CORNER_WALL_BEHIND_TOL``) and parallel to the cabinet's width axis.
    """
    if side == 'LEFT':
        snap = _compute_corner_left_snap_transform(corner_obj, new_width)
    else:
        snap = _compute_corner_right_snap_transform(corner_obj, new_width)
    if snap is None:
        return None
    new_loc, new_rot = snap

    rot_m = Matrix.Rotation(new_rot.z, 4, 'Z')
    # Cage origin is back-left-floor (+X width, back face at local y=0).
    back_mid = new_loc + rot_m @ Vector((new_width / 2.0, 0.0, 0.0))
    back_mid_2d = Vector((back_mid.x, back_mid.y))
    x_axis = rot_m @ Vector((1.0, 0.0, 0.0))
    x_axis_2d = Vector((x_axis.x, x_axis.y))
    if x_axis_2d.length == 0.0:
        return None
    x_axis_2d.normalize()

    best_wall = None
    best_dist = _CORNER_WALL_BEHIND_TOL
    for obj in context.scene.objects:
        if 'IS_WALL_BP' not in obj:
            continue
        # A hidden wall is not one to run the cabinet along.
        if not hb_placement.object_shown(obj, context.space_data):
            continue
        try:
            wall = hb_types.GeoNodeWall(obj)
            if not wall.has_modifier():
                continue
            wall_length = wall.get_input('Length')
            wall_thickness = wall.get_input('Thickness')
        except Exception:
            continue
        wm = obj.matrix_world
        wdir = wm.to_3x3() @ Vector((1.0, 0.0, 0.0))
        wdir_2d = Vector((wdir.x, wdir.y))
        if wdir_2d.length == 0.0:
            continue
        wdir_2d.normalize()
        # The cabinet runs along the wall, so its width axis must be
        # parallel to the wall (|dot| ~ 1). Skip perpendicular walls the
        # cabinet's side merely passes near.
        if abs(wdir_2d.dot(x_axis_2d)) < 0.9:
            continue
        # Check both wall faces (front y=0, back y=thickness); the cabinet
        # back sits against whichever is coincident.
        for face_y in (0.0, wall_thickness or 0.0):
            a = wm @ Vector((0.0, face_y, 0.0))
            b = wm @ Vector((wall_length, face_y, 0.0))
            closest, percent = intersect_point_line(
                back_mid_2d, Vector((a.x, a.y)), Vector((b.x, b.y)))
            if percent < -0.05 or percent > 1.05:
                continue
            dist = (back_mid_2d - Vector(closest[:2])).length
            if dist < best_dist:
                best_dist = dist
                best_wall = obj
    return best_wall


def _hit_face_of_cabinet(cab_obj, hit_location):
    """Which face of cab_obj was hit. Returns 'BACK', 'FRONT', 'LEFT',
    'RIGHT', 'TOP', 'BOTTOM', or None if the hit point can't be
    resolved against the cabinet's six bounding planes.

    Cabinet local frame convention: origin at back-left-floor, +X is
    right, -Y is forward (depth extrudes in -Y), +Z is up. So local
    face planes are y=0 (back), y=-depth (front), x=0 (left),
    x=width (right), z=0 (bottom), z=height (top).
    """
    if cab_obj is None or hit_location is None:
        return None
    try:
        geo = hb_types.GeoNodeObject(cab_obj)
        w = geo.get_input('Dim X')
        d = geo.get_input('Dim Y')
        h = geo.get_input('Dim Z')
    except Exception:
        return None
    local = cab_obj.matrix_world.inverted() @ hit_location
    # Distance to each face plane in local coords.
    candidates = [
        ('BACK',   abs(local.y)),
        ('FRONT',  abs(local.y - (-d))),
        ('LEFT',   abs(local.x)),
        ('RIGHT',  abs(local.x - w)),
        ('BOTTOM', abs(local.z)),
        ('TOP',    abs(local.z - h)),
    ]
    candidates.sort(key=lambda t: t[1])
    return candidates[0][0]


def _is_free_group(obj):
    """True for a top-level cabinet group cage (an island / peninsula
    run wrapped by the Group command or by automatic grouping)."""
    return (obj is not None and bool(obj.get('IS_CAGE_GROUP'))
            and obj.parent is None)


def _stands_free(obj):
    """True when obj is off every wall: unparented, or a direct member
    of a top-level cabinet group. Grouping a run only wraps it in a
    cage - it still stands free."""
    return obj.parent is None or _is_free_group(obj.parent)


def _free_standing_cabinet_root(cab_obj):
    """Outermost cabinet root above cab_obj, or None.

    Applied panels are cabinet roots in their own right, parented to
    the cabinet they dress, so a cursor over a paneled back resolves to
    the panel rather than the cabinet behind it. Climb host by host and
    return the root that stands free (unparented or a cabinet group
    member); None when the chain ends on something that isn't a cabinet
    (a wall-parented cabinet included).
    """
    node = cab_obj
    while node is not None and not _stands_free(node):
        node = types_face_frame.find_cabinet_root(node.parent)
    return node


def _group_member_at(hit_obj, hit_location):
    """Cabinet member of the free cabinet group hit_obj belongs to that
    sits nearest hit_location, or None.

    A collapsed group shows its own cage over the members, so the ray
    lands on the group cage and never reaches a cabinet. Pick the member
    whose box is closest to the hit point instead.
    """
    group = hit_obj
    while group is not None and not _is_free_group(group):
        group = group.parent
    if group is None or hit_location is None:
        return None
    best = None
    best_dist = None
    for obj in group.children:
        if not obj.get(types_face_frame.TAG_CABINET_CAGE):
            continue
        props = obj.face_frame_cabinet
        local = hb_utils.world_matrix(obj).inverted() @ hit_location
        # Distance from the box [0, w] x [-d, 0] x [0, h] (cabinet
        # local frame: origin back-left-bottom, body extruding -Y).
        dx = max(0.0, -local.x, local.x - props.width)
        dy = max(0.0, local.y, -props.depth - local.y)
        dz = max(0.0, -local.z, local.z - props.height)
        dist = dx * dx + dy * dy + dz * dz
        if best_dist is None or dist < best_dist:
            best, best_dist = obj, dist
    return best


def _join_island_group(group_obj, root):
    """Parent root into an existing cabinet group and refit the group
    cage to cover every member, keeping all world transforms.

    A cabinet dropped on the back of a grouped run belongs to that run;
    left loose it would be grouped on its own later and split the run.
    """
    if group_obj is None or root is None or root.parent is not None:
        return
    try:
        group_obj.name
    except ReferenceError:
        return
    children = list(group_obj.children)
    worlds = {c: hb_utils.world_matrix(c) for c in children}
    worlds[root] = hb_utils.world_matrix(root)
    members = [c for c in children
               if ops_cabinet._find_group_member_root(c) is c]
    peers = [m for m in members
             if m.get(types_face_frame.TAG_CABINET_CAGE)]
    members.append(root)

    loc, rot, w, d, h = (ops_cabinet.hb_face_frame_OT_create_cabinet_group
                         ._calculate_group_bounds(None, members))
    group = hb_types.GeoNodeCage(group_obj)
    group_obj.location = loc
    group_obj.rotation_euler = rot
    group.set_input('Dim X', w)
    group.set_input('Dim Y', d)
    group.set_input('Dim Z', h)

    root.parent = group_obj
    hb_utils.note_parent_change()
    root.matrix_parent_inverse = Matrix.Identity(4)
    # Group cages are unparented, so their basis is their world matrix;
    # compose it here rather than wait on the depsgraph.
    group_world = group_obj.matrix_basis.copy()
    for child, world in worlds.items():
        child.matrix_basis = ((group_world @ child.matrix_parent_inverse)
                              .inverted_safe() @ world)
    # Match the other members: the group cage stands in for their cages.
    if peers and root.get(types_face_frame.TAG_CABINET_CAGE):
        root.hide_viewport = peers[0].hide_viewport


def _hit_through_top(hit_obj):
    """True when the raycast hit lands on a top over a run, or on a
    part of one, anywhere up the parent chain."""
    node = hit_obj
    while node is not None:
        if (node.get('IS_COUNTERTOP')
                or node.get(types_face_frame.WOOD_TOP_TAG)):
            return True
        node = node.parent
    return False


def _is_island_back_hit(cab_obj, hit_obj, hit_location):
    """True when the cursor sits on the exposed back side of cab_obj.

    A hit on the cabinet's BACK face is the plain case. A hit that
    arrives through the top covering the run counts too, as long as it
    lands behind the cabinet's back plane: a seating overhang reaches
    out over the whole back of the run, so the ray never reaches the box
    below and the hit reads as the cabinet's TOP.
    """
    face = _hit_face_of_cabinet(cab_obj, hit_location)
    if face == 'BACK':
        return True
    if face != 'TOP' or not _hit_through_top(hit_obj):
        return False
    # Cabinet bodies extrude -Y from the back plane at y=0, so +Y is
    # clear of the box - the overhang band behind the run.
    local = cab_obj.matrix_world.inverted() @ hit_location
    return local.y > 0.0


def _resolve_island_run(seed_obj, exclude_obj=None):
    """Free-standing run containing seed_obj. Returns objects sorted
    left-to-right along the run axis.

    A "run" is the set of free-standing face-frame cabinets and
    appliances that share Z rotation (within 0.5 deg), share world Z
    (within eps), and sit on the same perpendicular line (within 1").
    Tall and base/upper can co-exist since dishwashers and ranges
    typically sit alongside base cabinets.

    exclude_obj (object or iterable) never joins the run - the object
    being placed can't be one of its own neighbors.

    Empty list (or list containing only the seed) is returned when the
    seed isn't free-standing or when its run can't be resolved.
    """
    excluded = hb_placement.exclusion_set(exclude_obj)
    if seed_obj is None or not _stands_free(seed_obj):
        return [seed_obj] if seed_obj is not None else []
    seed_axis = seed_obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
    seed_axis.z = 0.0
    if seed_axis.length < 1e-8:
        return [seed_obj]
    seed_axis.normalize()
    seed_origin = seed_obj.matrix_world.translation
    seed_z = seed_origin.z
    cos_tol = math.cos(math.radians(0.5))
    perp_tol = units.inch(1.0)

    found = []
    for obj in bpy.context.scene.objects:
        if not _stands_free(obj):
            continue
        if obj in excluded:
            continue
        if not (obj.get(types_face_frame.TAG_CABINET_CAGE)
                or obj.get('IS_APPLIANCE')):
            continue
        if abs(obj.matrix_world.translation.z - seed_z) > 1e-4:
            continue
        obj_axis = obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
        obj_axis.z = 0.0
        if obj_axis.length < 1e-8:
            continue
        obj_axis.normalize()
        if seed_axis.dot(obj_axis) < cos_tol:
            continue
        disp = obj.matrix_world.translation - seed_origin
        signed = disp.x * seed_axis.x + disp.y * seed_axis.y
        perp_x = disp.x - signed * seed_axis.x
        perp_y = disp.y - signed * seed_axis.y
        perp = math.sqrt(perp_x * perp_x + perp_y * perp_y)
        if perp > perp_tol:
            continue
        # Object width along run axis. For cabinets read the face-
        # frame width prop; for appliances read Dim X via GeoNodeObject.
        try:
            if obj.get(types_face_frame.TAG_CABINET_CAGE):
                obj_w = obj.face_frame_cabinet.width
            else:
                obj_w = hb_types.GeoNodeObject(obj).get_input('Dim X')
        except Exception:
            continue
        found.append((signed, obj, obj_w))
    found.sort(key=lambda t: t[0])

    # Walk outward from the seed, accepting only objects that abut the
    # chain (gap to the previous member < 1"). Two separate islands at
    # the same Z and rotation sit far apart and must not collapse into
    # one run; the contiguity walk enforces that.
    seed_idx = next((i for i, t in enumerate(found) if t[1] is seed_obj), -1)
    if seed_idx < 0:
        return [seed_obj]
    abut_tol = units.inch(1.0)
    run_indexes = [seed_idx]
    # Walk left
    i = seed_idx
    while i > 0:
        prev_signed, _, prev_w = found[i - 1]
        cur_signed, _, _ = found[i]
        gap = cur_signed - (prev_signed + prev_w)
        if gap > abut_tol:
            break
        run_indexes.insert(0, i - 1)
        i -= 1
    # Walk right
    i = seed_idx
    while i < len(found) - 1:
        cur_signed, _, cur_w = found[i]
        next_signed, _, _ = found[i + 1]
        gap = next_signed - (cur_signed + cur_w)
        if gap > abut_tol:
            break
        run_indexes.append(i + 1)
        i += 1
    return [found[i][1] for i in run_indexes]


def _compute_run_back_geometry(run_objs):
    """Geometry of the back-snap line for a run.

    Returns (origin_world, axis_world, length, world_z):
      * origin_world: leftmost object's back-left corner in world space
        (also its matrix_world.translation, since cabinet origin sits
        at back-left-floor by convention).
      * axis_world: run direction as a unit vector in world XY (the
        leftmost object's local +X). All run members share this
        orientation within the 0.5 deg tolerance enforced by
        _resolve_island_run.
      * length: signed offset of the rightmost object's right edge
        from origin. Includes any gaps between run members; the snap
        line is continuous across them.
      * world_z: leftmost object's world Z. All members share this
        within eps.

    Returns None on degenerate input.
    """
    if not run_objs:
        return None
    leftmost = run_objs[0]
    rightmost = run_objs[-1]
    axis = leftmost.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
    axis.z = 0.0
    if axis.length < 1e-8:
        return None
    axis.normalize()
    origin = leftmost.matrix_world.translation.copy()
    try:
        right_w = hb_types.GeoNodeObject(rightmost).get_input('Dim X')
    except Exception:
        return None
    disp = rightmost.matrix_world.translation - origin
    rightmost_signed = disp.x * axis.x + disp.y * axis.y
    length = rightmost_signed + right_w
    return (origin, axis, length, origin.z)


def _find_back_row_gap(run_origin, run_axis, run_length, world_z,
                       perp_target, signed_cursor, object_width,
                       exclude_obj):
    """Find the available gap for a back-row placement at signed_cursor.

    Back-row cabinets are free-standing face-frame cabinets whose Z
    rotation is the run's rotation + pi (so their local +X points
    opposite the run axis). Each occupies the span [signed_origin -
    width, signed_origin] in run-signed-offset coordinates, where
    signed_origin is the projection of the cabinet's world translation
    onto the run axis.

    Returns (gap_start, gap_end, snap_signed) in run-signed-offset
    space. Snap value centers the new object on signed_cursor, clamped
    so the object fits inside the gap.

    perp_target: perpendicular signed offset of the back-snap line
    (object's world translation must sit within 1" of this line in
    the perp direction to count as part of the back row).

    exclude_obj takes a single object or an iterable of them.
    """
    excluded = hb_placement.exclusion_set(exclude_obj)
    perp_tol = units.inch(1.0)
    cos_tol = math.cos(math.radians(0.5))
    back_axis = -run_axis  # back-row cabinets point this way (run + pi)

    occupied = []
    for obj in bpy.context.scene.objects:
        if obj in excluded:
            continue
        if not _stands_free(obj):
            continue
        if not obj.get(types_face_frame.TAG_CABINET_CAGE):
            continue
        if abs(obj.matrix_world.translation.z - world_z) > 1e-4:
            continue
        obj_axis = obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
        obj_axis.z = 0.0
        if obj_axis.length < 1e-8:
            continue
        obj_axis.normalize()
        # Must point opposite the run axis (i.e. share the back-row
        # orientation). Same 0.5 deg tolerance.
        if back_axis.dot(obj_axis) < cos_tol:
            continue
        disp = obj.matrix_world.translation - run_origin
        signed = disp.x * run_axis.x + disp.y * run_axis.y
        # Perpendicular component along run_axis's normal
        perp_signed = disp.x * (-run_axis.y) + disp.y * run_axis.x
        if abs(perp_signed - perp_target) > perp_tol:
            continue
        try:
            obj_w = obj.face_frame_cabinet.width
        except AttributeError:
            continue
        # Back-row span in signed-offset space: [signed - obj_w, signed]
        occupied.append((signed - obj_w, signed))

    # Gap edges from occupied spans plus the run endpoints.
    occupied.sort()
    gap_start = 0.0
    gap_end = run_length
    for left, right in occupied:
        if right <= signed_cursor:
            if left < gap_end and right > gap_start:
                gap_start = max(gap_start, right)
        elif left >= signed_cursor:
            if right > gap_start and left < gap_end:
                gap_end = min(gap_end, left)
            break
        else:
            # Cursor sits inside an existing back-row cabinet - no
            # placeable gap at this cursor position.
            return (signed_cursor, signed_cursor, signed_cursor)

    if gap_end < gap_start:
        gap_end = gap_start
    # Center the new object on the cursor inside the gap, clamped.
    half = object_width / 2.0
    snap = max(gap_start + half, min(signed_cursor, gap_end - half))
    if gap_end - gap_start < object_width:
        snap = (gap_start + gap_end) / 2.0
    return (gap_start, gap_end, snap)


def _try_auto_merge_with_neighbor(context, cab_obj):
    """If a compatible face-frame cabinet sits abutting cab_obj along
    its run direction, merge cab_obj into it and return the surviving
    anchor. Returns None when no merge happens.

    Works for both wall-parented runs (siblings under a wall) and
    free-standing island runs (unparented cabinets sharing orientation
    in world space). The candidate scope is "cabinets that share
    cab_obj's parent" - which collapses to parent.children when on a
    wall, or to every unparented cabinet root in the scene off-wall.

    "Compatible" is everything merge_cabinets pre-flights: same height
    / depth / world Z, matching orientation, abutting within tolerance,
    no corner type. Prefers the left neighbor when both sides match.

    The scene's Auto Join toggle turns the whole thing off, for runs
    where abutting cabinets are meant to stay separate units. Joining
    two cabinets by hand from the right-click menu still works.
    """
    if not context.scene.hb_face_frame.auto_join_cabinets:
        return None

    # Tall and refrigerator cabinets (both cabinet_type='TALL') don't
    # auto-merge - heights are visually distinct so adjacent placement
    # is usually intentional, not a join. Manual join via the
    # right-click menu still works.
    if cab_obj.face_frame_cabinet.cabinet_type == 'TALL':
        return None

    # Leg products are fillers / posts, never part of a cabinet run -
    # they abut cabinets but must stay independent objects (no merge).
    if cab_obj.get('IS_LEG_PRODUCT'):
        return None

    # Floating shelves are standalone wall-mounted slabs - never merge.
    if cab_obj.get('IS_FLOATING_SHELF'):
        return None

    # Valances span between cabinets but stay independent - never merge.
    if cab_obj.get('IS_VALANCE_PRODUCT'):
        return None

    # End shelves have no bays to hand over - joined, they would turn
    # into plain cabinet width.
    if cab_obj.get('IS_END_SHELVES'):
        return None

    # cab_obj was parented and positioned by _finalize a moment ago, so
    # its matrix_world is stale until the next depsgraph pass; every
    # world-space read here and in merge_cabinets goes through
    # hb_utils.world_matrix instead of forcing one.

    parent = cab_obj.parent
    if parent is not None:
        candidates = list(parent.children)
    else:
        # Off-wall: every scene-root face-frame cabinet is a potential
        # neighbor. Filtered further below.
        candidates = [
            o for o in context.scene.objects
            if o.parent is None and o.get(types_face_frame.TAG_CABINET_CAGE)
        ]

    # Run axis = cab_obj's local +X projected into world XY. Matches
    # the convention used inside merge_cabinets so the bucketing and
    # the merge primitive's abutment check see the same geometry.
    cab_run = hb_utils.world_matrix(cab_obj).to_3x3() @ Vector((1.0, 0.0, 0.0))
    cab_run.z = 0.0
    if cab_run.length < 1e-8:
        return None
    cab_run.normalize()
    cab_origin = hb_utils.world_matrix(cab_obj).translation
    cab_w = cab_obj.face_frame_cabinet.width
    eps = 1e-4
    cos_tol = math.cos(math.radians(0.5))

    left_neighbor = None
    left_best_signed = None  # largest signed (closest to cab's left edge)
    right_neighbor = None
    right_best_signed = None  # smallest signed (closest to cab's right edge)

    for sib in candidates:
        if sib is cab_obj:
            continue
        if not sib.get(types_face_frame.TAG_CABINET_CAGE):
            continue
        if sib.face_frame_cabinet.cabinet_type == 'TALL':
            continue
        # A leg product is a filler / post, never a merge target - a
        # cabinet placed against a leg stays independent.
        if sib.get('IS_LEG_PRODUCT'):
            continue
        if sib.get('IS_FLOATING_SHELF'):
            continue
        if sib.get('IS_VALANCE_PRODUCT'):
            continue
        if sib.get('IS_END_SHELVES'):
            continue
        sib_run = hb_utils.world_matrix(sib).to_3x3() @ Vector((1.0, 0.0, 0.0))
        sib_run.z = 0.0
        if sib_run.length < 1e-8:
            continue
        sib_run.normalize()
        # Must point the same direction; merge_cabinets enforces this
        # too but filtering here avoids spinning through obvious misses.
        if cab_run.dot(sib_run) < cos_tol:
            continue
        disp = hb_utils.world_matrix(sib).translation - cab_origin
        signed = disp.x * cab_run.x + disp.y * cab_run.y
        sib_w = sib.face_frame_cabinet.width
        # Bucket by sib's position along cab's run. The merge primitive
        # itself enforces the strict abutment tolerance; here we just
        # split into "to the left" vs "to the right" candidates.
        if signed + sib_w <= eps:
            if left_best_signed is None or signed > left_best_signed:
                left_neighbor = sib
                left_best_signed = signed
        elif signed >= cab_w - eps:
            if right_best_signed is None or signed < right_best_signed:
                right_neighbor = sib
                right_best_signed = signed

    if left_neighbor is not None:
        if types_face_frame.merge_cabinets(left_neighbor, cab_obj, 'RIGHT'):
            return left_neighbor
    if right_neighbor is not None:
        if types_face_frame.merge_cabinets(right_neighbor, cab_obj, 'LEFT'):
            return right_neighbor
    return None




def _wall_corner_angle_deg(wall_a_obj, wall_b_obj):
    """Unsigned angle (degrees) between two walls' length axes (their
    local +X axes in world space). Returns 0 for parallel walls and 90
    for perpendicular ones - used to confirm a corner is square enough
    for blind setup.
    """
    a_axis = wall_a_obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
    b_axis = wall_b_obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
    a_axis.z = 0.0
    b_axis.z = 0.0
    if a_axis.length < 1e-8 or b_axis.length < 1e-8:
        return 0.0
    a_axis.normalize()
    b_axis.normalize()
    cos = max(-1.0, min(1.0, a_axis.dot(b_axis)))
    return math.degrees(math.acos(cos))


def _parent_wall_length(wall_obj):
    """Length (m) of a cabinet's parent wall via its GeoNodeWall input,
    or None if the parent isn't a wall / has no modifier. Used to anchor
    a cabinet's corner-side edge to the wall's corner end by location.x.
    """
    if wall_obj is None or 'IS_WALL_BP' not in wall_obj:
        return None
    try:
        return hb_types.GeoNodeWall(wall_obj).get_input('Length')
    except Exception:
        return None


def _cabinet_world_z_range(obj):
    """World-Z span (bottom, top) of a cabinet cage from its origin Z +
    Dim Z. Returns None if Dim Z can't be read.

    Used to gate blind-corner detection on a real height overlap: a base
    and an upper that meet at a plan corner do NOT create a blind face
    because they sit in different height bands. Without this check the
    placement code flags (or misses) blinds purely on plan intrusion.
    """
    try:
        dim_z = hb_types.GeoNodeObject(obj).get_input('Dim Z')
    except Exception:
        return None
    z0 = hb_utils.world_matrix(obj).translation.z
    return (z0, z0 + dim_z)


def _z_ranges_overlap(range_a, range_b, tol):
    """True if two (bottom, top) world-Z spans overlap by more than tol.
    Either range None -> treated as overlapping (fail open, so a missing
    Dim Z never suppresses an otherwise-valid blind corner).
    """
    if range_a is None or range_b is None:
        return True
    return (range_a[0] < range_b[1] - tol) and (range_b[0] < range_a[1] - tol)


def _max_intrusion_neighbor(adj_wall_obj, our_wall_obj, side, height_ref_range=None):
    """Find the cabinet child on adj_wall_obj whose footprint reaches
    farthest into our_wall_obj's bounds at the requested end ('left'
    or 'right'). Returns (cabinet_obj, intrusion_distance) or None.
    """
    our_wall = hb_types.GeoNodeWall(our_wall_obj)
    our_length = our_wall.get_input('Length')
    our_inv = our_wall_obj.matrix_world.inverted()

    best_obj = None
    best_intrusion = 0.0

    # Corner point in OUR wall-local frame: the wall end that meets the
    # adjacent wall ('right' -> x=our_length, 'left' -> x=0; y=0 on the
    # wall-face line). A genuine blind-corner neighbor sits AT this
    # corner, so one of its footprint corners touches it. Intrusion
    # alone cannot tell the corner cabinet from a far cabinet on the
    # SAME adjacent wall - both project to the same length-axis
    # intrusion (= their depth), because the projection collapses
    # position ALONG the adjacent wall. The proximity gate below is
    # what disambiguates them.
    corner_local = Vector((our_length if side == 'right' else 0.0, 0.0))
    # 8" sits above a typical wall thickness/reveal offset of the flush
    # corner cabinet, yet below the smallest standard cabinet width, so
    # we accept the real corner cabinet but never reach the next cabinet
    # down the adjacent wall.
    corner_near_tol = units.inch(8.0)

    for child in adj_wall_obj.children:
        if child.get('obj_x') or child.get('IS_2D_ANNOTATION'):
            continue
        if not any(m in child for m in hb_placement.CABINET_MARKERS):
            continue
        try:
            geo = hb_types.GeoNodeObject(child)
            child_w = geo.get_input('Dim X')
            child_d = geo.get_input('Dim Y')
        except Exception:
            continue
        # Require a vertical (height) overlap with the reference
        # cabinet when one is given. A base on this wall and an upper on
        # the adjacent wall share a plan corner but no height band, so
        # they must not register as a blind condition.
        if height_ref_range is not None:
            try:
                child_h = geo.get_input('Dim Z')
            except Exception:
                child_h = None
            if child_h is not None:
                child_z0 = child.matrix_world.translation.z
                if not _z_ranges_overlap(
                        height_ref_range,
                        (child_z0, child_z0 + child_h),
                        units.inch(0.25)):
                    continue
        local_corners = [
            Vector((0.0, 0.0, 0.0)),
            Vector((child_w, 0.0, 0.0)),
            Vector((0.0, -child_d, 0.0)),
            Vector((child_w, -child_d, 0.0)),
        ]
        corners_our = [our_inv @ (child.matrix_world @ c) for c in local_corners]
        # Gate on corner proximity: skip cabinets that intrude into our
        # wall's bounds but are not actually AT the corner (e.g. a
        # cabinet farther down the adjacent wall - see corner_local).
        if min((c.xy - corner_local).length for c in corners_our) > corner_near_tol:
            continue
        if side == 'left':
            intrusion = max((c.x for c in corners_our if c.x > 0), default=0.0)
        else:
            intrusion = max(
                (our_length - c.x for c in corners_our if c.x < our_length),
                default=0.0,
            )
        if intrusion > best_intrusion:
            best_intrusion = intrusion
            best_obj = child
    if best_obj is None:
        return None
    return (best_obj, best_intrusion)


def _neighbor_blind_side(neighbor_obj, corner_world_pos):
    """Which end of neighbor_obj sits closer to the corner world point.
    Returns 'LEFT' (neighbor's local x=0 end is at corner) or 'RIGHT'
    (neighbor's local x=width end is at corner). Used to decide which
    side of the neighbor becomes the blind end.
    """
    try:
        width = neighbor_obj.face_frame_cabinet.width
    except AttributeError:
        # Fallback for non-face-frame cabinets (shouldn't reach here, but
        # don't blow up if it does).
        try:
            width = hb_types.GeoNodeObject(neighbor_obj).get_input('Dim X')
        except Exception:
            return 'LEFT'
    left_world = neighbor_obj.matrix_world.translation
    right_world = neighbor_obj.matrix_world @ Vector((width, 0.0, 0.0))
    d_left = (left_world.xy - corner_world_pos.xy).length
    d_right = (right_world.xy - corner_world_pos.xy).length
    return 'LEFT' if d_left <= d_right else 'RIGHT'


def _blind_side_already_configured(neighbor_obj, side):
    """True when the neighbor's meeting side already carries a blind
    configuration from an earlier placement dialog. Guards the dialog
    against re-popping when a later placement auto-merges into the run
    that created the corner - the merged survivor's end still sits at
    the corner, so detection alone would fire again and the width
    reduction would double-apply. A canceled dialog leaves no config,
    so the user still gets asked again in that case. A side made blind on
    its own has no cabinet in its corner yet, so one landing there asks.
    """
    if neighbor_obj.get(f'HB_BLIND_SOLO_{side}'):
        return False
    props = neighbor_obj.face_frame_cabinet
    if side == 'LEFT':
        return (props.left_stile_type == 'BLIND'
                or 'HB_BLIND_VOID_LEFT' in neighbor_obj)
    return (props.right_stile_type == 'BLIND'
            or 'HB_BLIND_VOID_RIGHT' in neighbor_obj)


def _detect_peninsula_blind_neighbor(cab_obj, wall, allow_configured=False):
    """Peninsula variant of the blind-corner match: a free-standing run
    anchored to THIS wall, perpendicular to it, whose FRONT faces the
    placed cabinet - the placed cabinet's end dies into the peninsula's
    front, covering it near the wall, exactly like a blind corner at a
    wall junction. The peninsula plays the blind-cabinet role. Butting
    the peninsula's solid BACK creates no blind face and returns None.

    ``allow_configured`` skips the already-configured guard -- used by
    the blind-corner EDIT flow, which wants to find the existing pair
    rather than avoid re-popping the placement dialog.

    Only the placed-on-front, unrotated case is handled (rotation 0 -
    the standard wall fill); back-side placement mirrors the placed
    cabinet's local ends and is skipped rather than mis-configured.

    Returns the same tuple as _detect_blind_corner_neighbor, or None.
    """
    EDGE_TOL = units.inch(1.0)

    if abs(cab_obj.rotation_euler.z) > 0.1:
        return None

    cab_props = cab_obj.face_frame_cabinet
    cab_left = cab_obj.location.x
    cab_right = cab_left + cab_props.width
    cab_range = _cabinet_world_z_range(cab_obj)
    # Wall-local Y band the placed cabinet occupies (front side).
    band_y0, band_y1 = -cab_props.depth, 0.0

    wall_inv = wall.matrix_world.inverted()
    for obj in bpy.context.scene.objects:
        if obj.parent is not None or obj is cab_obj:
            continue
        if not obj.get(types_face_frame.TAG_CABINET_CAGE):
            continue
        props = obj.face_frame_cabinet
        if props.cabinet_type == 'PANEL' or _is_corner_cabinet(obj):
            continue
        if not _z_ranges_overlap(cab_range, _cabinet_world_z_range(obj),
                                 units.inch(1.0)):
            continue

        m = wall_inv @ obj.matrix_world
        front = m.to_3x3() @ Vector((0.0, -1.0, 0.0))
        # A peninsula's front runs ALONG the wall axis; anything else
        # (parallel island, angled run) isn't this corner condition.
        if abs(front.x) < 0.9:
            continue

        corners = [
            m @ Vector((0.0, 0.0, 0.0)),
            m @ Vector((props.width, 0.0, 0.0)),
            m @ Vector((0.0, -props.depth, 0.0)),
            m @ Vector((props.width, -props.depth, 0.0)),
        ]
        ys = [c.y for c in corners]
        # Must reach into the placed cabinet's side band - a run on the
        # far side of the wall or an island off the wall doesn't meet.
        if min(ys) >= band_y1 - 1e-5 or max(ys) <= band_y0 + 1e-5:
            continue

        xs = [c.x for c in corners]
        if front.x > 0.0:
            # Front faces +X: our LEFT end must die into it.
            front_x = max(xs)
            if abs(cab_left - front_x) > EDGE_TOL:
                continue
            placed_corner_end = 'LEFT'
        else:
            front_x = min(xs)
            if abs(cab_right - front_x) > EDGE_TOL:
                continue
            placed_corner_end = 'RIGHT'

        # The blind end is the peninsula's wall-anchored end - the end
        # nearest the meeting point on the wall face.
        corner_world = wall.matrix_world @ Vector((front_x, 0.0, 0.0))
        blind_side = _neighbor_blind_side(obj, corner_world)
        if (not allow_configured
                and _blind_side_already_configured(obj, blind_side)):
            continue
        return (obj, blind_side, 'BLIND', 90.0, placed_corner_end)
    return None


def _detect_blind_corner_neighbor(cab_obj, allow_configured=False,
                                  ends=('LEFT', 'RIGHT')):
    """If cab_obj sits at a wall corner with a face-frame cabinet on the
    adjacent wall, return how they meet:
    ``(neighbor, blind_side, corner_kind, interior_deg,
    placed_corner_end)`` where ``placed_corner_end`` is which end of the
    PLACED cabinet faces the corner ('LEFT' = its low-x end, 'RIGHT' =
    its high-x end), and
    ``corner_kind`` is 'BLIND' (~90 deg square corner -> blind path) or
    'ANGLED' (any other non-straight inside corner -> void dialog), and
    ``interior_deg`` is the interior corner angle in degrees. Returns
    None when no qualifying neighbor.

    ``blind_side`` is which side of the NEIGHBOR meets the corner
    ('LEFT' / 'RIGHT'); it doubles as the meeting side for the angled
    path.

    ``ends``: the wall corners to look in, by the end of cab_obj that is
    in them.

    Two qualifying geometric cases per connected-wall direction:
      (a) Our cabinet's near-end edge sits at the wall corner end
          (within 1"). This is the cabinet whose body extends across
          the corner.
      (b) Our cabinet's far-end edge meets the neighbor's intrusion
          boundary on this wall (within 1"). This is the cabinet
          placed against the corner cabinet's body.
    """
    wall = cab_obj.parent
    if wall is None or 'IS_WALL_BP' not in wall:
        return None
    if hb_types.is_curved_wall(wall):
        return None             # an arc has no square corners on it
    try:
        wall_geo = hb_types.GeoNodeWall(wall)
        wall_length = wall_geo.get_input('Length')
    except Exception:
        return None

    cab_props = cab_obj.face_frame_cabinet
    cab_left = cab_obj.location.x
    cab_right = cab_left + cab_props.width
    cab_range = _cabinet_world_z_range(cab_obj)

    EDGE_TOL = units.inch(1.0)
    ANGLE_TOL_DEG = 5.0

    for direction in ('left', 'right'):
        if direction.upper() not in ends:
            continue
        adj_node = wall_geo.get_connected_wall(direction=direction,
                                               include_loop_seam=True)
        if adj_node is None:
            continue
        result = _max_intrusion_neighbor(
            adj_node.obj, wall, direction, height_ref_range=cab_range)
        if result is None:
            continue
        neighbor, intrusion = result
        if 'IS_FACE_FRAME_CABINET_CAGE' not in neighbor:
            continue
        # Two floating shelves meet at a corner with a miter of their
        # own (types_face_frame.detect_floating_shelf_corners), not a
        # blind void. A shelf meeting a cabinet still asks.
        if (neighbor.get('IS_FLOATING_SHELF')
                and cab_obj.get('IS_FLOATING_SHELF')):
            continue
        # A true L-shaped corner cabinet (corner_type != 'NONE') already
        # resolves the corner geometrically - a cabinet placed next to it
        # just butts its arm and needs no blind-void configuration, so
        # don't treat it as a blind neighbor (would falsely pop the dialog).
        if _is_corner_cabinet(neighbor):
            continue

        # Axis angle between the two walls. Interior corner angle is its
        # supplement (90 deg axis angle -> 90 deg square corner; 45 deg
        # axis angle -> 135 deg interior corner). ~0 / ~180 axis angle is
        # a straight run, not a corner.
        axis_deg = _wall_corner_angle_deg(wall, adj_node.obj)
        interior_deg = 180.0 - axis_deg
        if axis_deg <= ANGLE_TOL_DEG or axis_deg >= 180.0 - ANGLE_TOL_DEG:
            continue
        corner_kind = ('BLIND' if abs(axis_deg - 90.0) <= ANGLE_TOL_DEG
                       else 'ANGLED')

        # Case (a): our edge at the wall corner end.
        # Case (b): our far edge at the intrusion boundary.
        if direction == 'left':
            qualifies = (cab_left <= EDGE_TOL
                         or abs(cab_left - intrusion) <= EDGE_TOL)
        else:
            qualifies = (cab_right >= wall_length - EDGE_TOL
                         or abs(cab_right - (wall_length - intrusion)) <= EDGE_TOL)
        if not qualifies:
            continue

        # Corner world position: meeting point of our wall and adj wall.
        if direction == 'left':
            corner_world = wall.matrix_world.translation
        else:
            corner_world = wall.matrix_world @ Vector((wall_length, 0.0, 0.0))

        blind_side = _neighbor_blind_side(neighbor, corner_world)
        # An already-configured blind side means a merge extended the
        # run that created this corner - don't re-pop the dialog. Only
        # the BLIND kind is guarded; the angled dialog tracks its own
        # state differently. The edit flow passes allow_configured to
        # find the existing pair instead.
        if (corner_kind == 'BLIND' and not allow_configured
                and _blind_side_already_configured(neighbor, blind_side)):
            continue
        placed_corner_end = 'LEFT' if direction == 'left' else 'RIGHT'
        return (neighbor, blind_side, corner_kind, interior_deg,
                placed_corner_end)

    # A wall ending on another wall's face (a T) makes an inside corner
    # on each side of it, the same as a wall corner.
    tee = _detect_tee_blind_corner_neighbor(cab_obj, wall, allow_configured)
    if tee is not None:
        return tee

    # No wall-corner match: a free-standing peninsula run anchored to
    # this wall can create the same blind condition mid-wall.
    return _detect_peninsula_blind_neighbor(cab_obj, wall, allow_configured)


def _tee_corner_frame(wall, corner):
    """For a T inside corner on the cabinet's wall: (along, out) world
    unit vectors at the corner - ``along`` runs along this wall's face
    from the corner into the run that meets it, ``out`` points off this
    wall's face into the room on the corner's side - or None."""
    rot = wall.matrix_world.to_3x3()
    along = rot @ Vector((float(corner.run), 0.0, 0.0))
    out = rot @ Vector((0.0, -1.0 if corner.front else 1.0, 0.0))
    along.z = out.z = 0.0
    if along.length < 1e-8 or out.length < 1e-8:
        return None
    return along.normalized(), out.normalized()


def _detect_tee_blind_corner_neighbor(cab_obj, wall, allow_configured=False):
    """The blind-corner match at a T junction: one wall ending on the
    face of another makes an inside corner on each side of the ending
    wall. The placed cabinet stands on either wall with its end at that
    corner (or at the corner neighbour's body, as at a wall corner), and
    the neighbour is a cabinet on the other wall in the same corner.

    Everything is measured from the corner point along the two walls'
    faces, so it works for a cabinet on the wall that ends there and on
    the wall it ends on, on either face. Square corners only; an angled
    T is left alone. Returns the same tuple as
    _detect_blind_corner_neighbor, or None."""
    EDGE_TOL = units.inch(1.0)
    ANGLE_TOL_DEG = 5.0
    # As at a wall corner: holds the corner cabinet, never the next one
    # down the other wall.
    CORNER_NEAR_TOL = units.inch(8.0)

    try:
        corners = hb_placement.wall_tee_corners(wall)
    except Exception:
        return None
    if not corners:
        return None

    cab_props = cab_obj.face_frame_cabinet
    cab_range = _cabinet_world_z_range(cab_obj)
    cab_ends = {
        'LEFT': cab_obj.matrix_world @ Vector((0.0, 0.0, 0.0)),
        'RIGHT': cab_obj.matrix_world @ Vector((cab_props.width, 0.0, 0.0)),
    }

    for corner in corners:
        frame = _tee_corner_frame(wall, corner)
        if frame is None:
            continue
        along, out = frame
        axis_deg = _wall_corner_angle_deg(wall, corner.other)
        if abs(axis_deg - 90.0) > ANGLE_TOL_DEG:
            continue
        p = corner.point

        def coords(pt):
            d = pt - p
            d.z = 0.0
            return d.dot(along), d.dot(out)

        # The placed cabinet's end at the corner: its back on this wall's
        # face through the corner, its body running away from it.
        end_name = min(cab_ends, key=lambda k: (cab_ends[k].xy - p.xy).length)
        far_name = 'RIGHT' if end_name == 'LEFT' else 'LEFT'
        s, off = coords(cab_ends[end_name])
        s_far, _off_far = coords(cab_ends[far_name])
        if abs(off) > EDGE_TOL or s_far <= s:
            continue

        # The neighbour: a cabinet on the other wall standing in this
        # corner, reaching along this wall's face into the run.
        best, best_intrusion = None, 0.0
        for child in corner.other.children:
            if child is cab_obj or 'IS_FACE_FRAME_CABINET_CAGE' not in child:
                continue
            if _is_corner_cabinet(child):
                continue
            if child.get('IS_FLOATING_SHELF') and cab_obj.get('IS_FLOATING_SHELF'):
                continue
            if not _z_ranges_overlap(cab_range, _cabinet_world_z_range(child),
                                     units.inch(0.25)):
                continue
            props = child.face_frame_cabinet
            pts = [coords(child.matrix_world @ Vector(v)) for v in (
                (0.0, 0.0, 0.0), (props.width, 0.0, 0.0),
                (0.0, -props.depth, 0.0), (props.width, -props.depth, 0.0))]
            if min(math.hypot(a, b) for a, b in pts) > CORNER_NEAR_TOL:
                continue
            # On the corner's side of the ending wall, not across it
            if max(b for _a, b in pts) <= 1e-4:
                continue
            intrusion = max((a for a, _b in pts if a > 0.0), default=0.0)
            if intrusion > best_intrusion:
                best, best_intrusion = child, intrusion
        if best is None:
            continue

        # (a) the cabinet's end at the corner, or (b) at the neighbour's
        # body, the same two cases as a wall corner.
        if abs(s) > EDGE_TOL and abs(s - best_intrusion) > EDGE_TOL:
            continue

        blind_side = _neighbor_blind_side(best, p)
        if (not allow_configured
                and _blind_side_already_configured(best, blind_side)):
            continue
        return (best, blind_side, 'BLIND', 180.0 - axis_deg, end_name)
    return None


def _align_base_tall_toe_kick(cab_obj):
    """Align toe-kick face position between abutting BASE and TALL
    neighbors on the same parent wall.

    Tall cabinets are deeper than bases (default 25.5" vs 24"). With a
    common toe_kick_setback the tall's recessed kick face sits 1.5"
    further back than the base's, breaking the visual line of the toe
    kick run when they're placed side by side. Increasing the deeper
    cabinet's setback by the depth difference brings its kick face
    forward to the same world-Y as the shallower neighbor's.

    Only fires when both cabinets use NOTCH toe kicks. FLUSH has no
    setback and FLOATING uses a separate base assembly whose alignment
    is handled differently. Adjustment is one-shot at placement; later
    independent edits to either cabinet are not tracked.
    """
    parent = cab_obj.parent
    if parent is None:
        return

    cab_props = cab_obj.face_frame_cabinet
    if cab_props.toe_kick_type != 'NOTCH':
        return
    cab_type = cab_props.cabinet_type
    if cab_type not in ('BASE', 'TALL'):
        return
    # Floating shelves report cabinet_type BASE + a NOTCH toe kick but
    # are wall-mounted slabs with no real toe-kick run, so they must
    # neither drive nor receive base/tall setback matching.
    if cab_obj.get('IS_FLOATING_SHELF'):
        return
    if cab_obj.get('IS_VALANCE_PRODUCT'):
        return
    # A zero-height kick means no kick recess at all (the refrigerator
    # cabinet keeps toe_kick_type NOTCH but runs open to the floor), so
    # there is no kick face to bring into line.
    if cab_props.toe_kick_height <= 1e-4:
        return

    cab_x = cab_obj.location.x
    cab_w = cab_props.width
    cab_d = cab_props.depth
    eps = 1e-4

    # Collect immediate left/right abutting siblings of the opposite
    # type with NOTCH toe kicks.
    other_type = 'TALL' if cab_type == 'BASE' else 'BASE'
    neighbors = []
    for sib in parent.children:
        if sib is cab_obj:
            continue
        if not sib.get(types_face_frame.TAG_CABINET_CAGE):
            continue
        if sib.get('IS_FLOATING_SHELF'):
            continue
        if sib.get('IS_VALANCE_PRODUCT'):
            continue
        sib_props = sib.face_frame_cabinet
        if sib_props.cabinet_type != other_type:
            continue
        if sib_props.toe_kick_type != 'NOTCH':
            continue
        if sib_props.toe_kick_height <= eps:
            continue
        sib_x = sib.location.x
        sib_w = sib_props.width
        if abs(sib_x + sib_w - cab_x) < eps or \
           abs(sib_x - (cab_x + cab_w)) < eps:
            neighbors.append(sib)

    if not neighbors:
        return

    # When cab_obj is the deeper one (TALL), accumulate the max required
    # setback across abutting shallower neighbors and apply once. When
    # cab_obj is the shallower one (BASE), each abutting deeper neighbor
    # gets its own setback adjusted to match cab_obj.
    cab_target_setback = None
    for nb in neighbors:
        nb_props = nb.face_frame_cabinet
        nb_d = nb_props.depth
        if abs(nb_d - cab_d) < eps:
            continue
        if cab_d > nb_d:
            target = nb_props.toe_kick_setback + (cab_d - nb_d)
            if cab_target_setback is None or target > cab_target_setback:
                cab_target_setback = target
        else:
            target = cab_props.toe_kick_setback + (nb_d - cab_d)
            if abs(nb_props.toe_kick_setback - target) > eps:
                nb_props.toe_kick_setback = target

    if cab_target_setback is not None and \
       abs(cab_props.toe_kick_setback - cab_target_setback) > eps:
        cab_props.toe_kick_setback = cab_target_setback


# A pie-cut arm joint is coplanar with its neighbor, so both meeting
# stiles are plain BUTT joints (the spec's butt width is the COMBINED
# pair). INSIDE_90 is reserved for blind-stile conditions where two runs
# meet at an open 90-degree inside corner.
_CORNER_TYPE_TO_STILE = {
    'PIE_CUT': 'BUTT',
    'PIE_CUT_DRAWER': 'BUTT',
    'DIAGONAL': 'ANGLE',
}


def _abutting_corner_stile(cab_obj, side, wall):
    """Stile type implied by a corner cabinet on the SAME wall meeting
    cab_obj's `side` end (its arm-end at the placed cabinet's edge, in the
    same height band): BUTT for a pie cut, ANGLE for a diagonal, else
    None. The corner's right arm runs along the wall by its Dim X, so the
    abutment edge is location.x (its left) or location.x + Dim X (its
    right). Returns (stile_type, corner_obj, corner_side) so the caller can
    mirror the joint onto the corner's meeting stile, or None."""
    props = cab_obj.face_frame_cabinet
    # Positions on the face the cabinet stands on, so a run on a wall's
    # back face reads its ends the same way round as one on the front.
    x = exposure._face_xy(cab_obj)[0]
    edge = x if side == 'LEFT' else x + props.width
    my_range = _cabinet_world_z_range(cab_obj)
    tol = units.inch(1.0)
    for sib in exposure._run_siblings(cab_obj):
        if not _is_corner_cabinet(sib):
            continue
        try:
            sib_dimx = hb_types.GeoNodeObject(sib).get_input('Dim X') or 0.0
        except Exception:
            continue
        if not _z_ranges_overlap(my_range, _cabinet_world_z_range(sib), tol):
            continue
        sib_x = exposure._face_xy(sib)[0]
        meet = (sib_x + sib_dimx) if side == 'LEFT' else sib_x
        if abs(edge - meet) <= tol:
            stile_type = _CORNER_TYPE_TO_STILE.get(
                sib.face_frame_cabinet.corner_type)
            if stile_type is None:
                return None
            # Our LEFT end meets the corner's right arm-end (its RIGHT
            # stile); our RIGHT end meets the corner's LEFT stile.
            corner_side = 'RIGHT' if side == 'LEFT' else 'LEFT'
            return (stile_type, sib, corner_side)
    return None


def _cross_wall_corner_stile(cab_obj, side):
    """Corner cabinet on ANOTHER wall whose perpendicular arm-end meets
    cab_obj's ``side`` end. A pie cut is parented to one wall while its
    other arm runs along the perpendicular wall, so the same-wall scan
    can't see it from a cabinet placed on that second wall. World-space
    test: our end's back corner against both of the corner cabinet's
    arm-end meeting points (RIGHT arm end at local (Dim X, 0), LEFT arm
    end at local (0, -Dim Y) - both on their wall lines). Returns
    (stile_type, corner_obj, corner_side) or None."""
    props = cab_obj.face_frame_cabinet
    edge_local = 0.0 if side == 'LEFT' else props.width
    edge = cab_obj.matrix_world @ Vector((edge_local, 0.0, 0.0))
    my_range = _cabinet_world_z_range(cab_obj)
    tol = units.inch(1.0)
    wall = cab_obj.parent
    scenes = cab_obj.users_scene
    scene_objects = (scenes[0].objects if scenes
                     else bpy.context.scene.objects)
    for sib in scene_objects:
        if sib is cab_obj or not _is_corner_cabinet(sib):
            continue
        if wall is not None and sib.parent is wall:
            continue  # same-wall corners are _abutting_corner_stile's job
        stile_type = _CORNER_TYPE_TO_STILE.get(
            sib.face_frame_cabinet.corner_type)
        if stile_type is None:
            continue
        if not _z_ranges_overlap(my_range, _cabinet_world_z_range(sib), tol):
            continue
        try:
            gn = hb_types.GeoNodeObject(sib)
            dim_x = gn.get_input('Dim X') or sib.face_frame_cabinet.width
            dim_y = gn.get_input('Dim Y') or sib.face_frame_cabinet.depth
        except Exception:
            dim_x = sib.face_frame_cabinet.width
            dim_y = sib.face_frame_cabinet.depth
        mw = sib.matrix_world
        for corner_side, pt in (('RIGHT', Vector((dim_x, 0.0, 0.0))),
                                ('LEFT', Vector((0.0, -dim_y, 0.0)))):
            meet = mw @ pt
            if (meet.xy - edge.xy).length <= tol:
                return (stile_type, sib, corner_side)
    return None


def _abutting_butt_joint(cab_obj, side):
    """The straight cabinet whose end meets cab_obj's ``side`` end with a
    BUTT stile (the other half of a broken cabinet, or a cabinet put in
    its place), or None."""
    span = exposure._neighbor_xspan(cab_obj)
    if span is None:
        return None
    edge = span[0] if side == 'LEFT' else span[1]
    my_range = _cabinet_world_z_range(cab_obj)
    facing = 'right' if side == 'LEFT' else 'left'
    for sib in exposure._run_siblings(cab_obj):
        if (not exposure._is_face_frame_carcass(sib)
                or _is_corner_cabinet(sib)):
            continue
        sib_span = exposure._neighbor_xspan(sib)
        if sib_span is None:
            continue
        meet = sib_span[1] if side == 'LEFT' else sib_span[0]
        if abs(edge - meet) > units.inch(0.125):
            continue
        if not _z_ranges_overlap(my_range, _cabinet_world_z_range(sib),
                                 units.inch(1.0)):
            continue
        if getattr(sib.face_frame_cabinet, f'{facing}_stile_type') == 'BUTT':
            return sib
    return None


def _match_butt_joint(cab_obj, side, neighbor):
    """Give cab_obj's ``side`` stile the width the joint with
    ``neighbor`` was broken with, when widths were typed for it. A stile
    already held at its own width is left alone."""
    facing = 'RIGHT' if side == 'LEFT' else 'LEFT'
    width = neighbor.get(types_face_frame.joint_stile_key(facing))
    props = cab_obj.face_frame_cabinet
    key = side.lower()
    if not width or getattr(props, f'unlock_{key}_stile'):
        return
    setattr(props, f'unlock_{key}_stile', True)
    setattr(props, f'{key}_stile_width', width)
    cab_obj[types_face_frame.joint_stile_key(side)] = getattr(
        neighbor.face_frame_cabinet, f'{facing.lower()}_stile_width')


def wanted_stile_types(cab_obj):
    """({'LEFT': type, 'RIGHT': type}, corner_joins) the placement
    context asks for, or (None, []) when cab_obj isn't a straight cabinet
    on a wall. See _auto_detect_stile_types."""
    if _is_corner_cabinet(cab_obj):
        return None, []
    wall = cab_obj.parent
    if wall is None or 'IS_WALL_BP' not in wall:
        return None, []
    tol = units.inch(1.0)
    want = {}
    corner_joins = []  # (corner_obj, corner_side, stile_type) to mirror the joint
    for side in ('LEFT', 'RIGHT'):
        hit = _abutting_corner_stile(cab_obj, side, wall)
        if hit is None:
            hit = _cross_wall_corner_stile(cab_obj, side)
        if hit:
            stile_type, corner_obj, corner_side = hit
            want[side] = stile_type
            corner_joins.append((corner_obj, corner_side, stile_type))
        elif exposure.end_meets_wall(cab_obj, side, tol):
            want[side] = 'WALL'
        else:
            want[side] = 'STANDARD'
    return want, corner_joins


def refresh_wall_stile_types(cab_obj):
    """Put WALL end stiles back where the placement rule wants them on
    an existing cabinet: an end that is WALL or STANDARD today becomes
    whichever of the two its position asks for. Any other stile type
    (blind, corner joints, a pick made on purpose) is left alone.
    Returns True when something changed."""
    want, _joins = wanted_stile_types(cab_obj)
    if want is None:
        return False
    props = cab_obj.face_frame_cabinet
    changed = False
    for side in ('LEFT', 'RIGHT'):
        attr = side.lower() + '_stile_type'
        have = getattr(props, attr)
        if (have in ('WALL', 'STANDARD') and want[side] in ('WALL', 'STANDARD')
                and have != want[side]):
            setattr(props, attr, want[side])
            changed = True
    return changed


def _auto_detect_stile_types(cab_obj):
    """Set end stile types from placement context, per end with precedence:
    a corner cabinet abutting that end (pie cut -> BUTT, diagonal ->
    ANGLE) wins - same-wall first, then a corner reaching over from the
    perpendicular wall; else WALL when the end reaches the end of its
    wall run; else BUTT when it meets a cabinet whose own end there is a
    butt stile, so both sides of a joint agree; else STANDARD. Corner cabinets manage their own ends and
    are skipped. Setting a type re-derives its width + recalcs via the
    prop callback, coalesced under one suspend."""
    want, corner_joins = wanted_stile_types(cab_obj)
    if want is None:
        return
    props = cab_obj.face_frame_cabinet
    joints = {}
    for side in ('LEFT', 'RIGHT'):
        if want[side] == 'STANDARD':
            neighbor = _abutting_butt_joint(cab_obj, side)
            if neighbor is not None:
                want[side] = 'BUTT'
                joints[side] = neighbor
    with types_face_frame.suspend_recalc():
        if props.left_stile_type != want['LEFT']:
            props.left_stile_type = want['LEFT']
        if props.right_stile_type != want['RIGHT']:
            props.right_stile_type = want['RIGHT']
        for side, neighbor in joints.items():
            _match_butt_joint(cab_obj, side, neighbor)
    # Mirror the joint onto the abutting corner cabinet so both meeting
    # stiles take the joint's stile width (pie cut -> BUTT, diagonal
    # -> ANGLE). Setting the corner's meeting-side stile type fires its
    # own width derivation + recalc; done outside the suspend so that
    # recalc runs.
    for corner_obj, corner_side, stile_type in corner_joins:
        cprops = corner_obj.face_frame_cabinet
        attr = corner_side.lower() + '_stile_type'
        if getattr(cprops, attr) != stile_type:
            setattr(cprops, attr, stile_type)


def _reverse_collection(col):
    """Reverse a CollectionProperty in place via move()."""
    n = len(col)
    for i in range(n):
        col.move(n - 1, i)


def _flipped_lr_value(value):
    """LEFT<->RIGHT token flip inside an enum identifier, or None when
    the value carries no handed token."""
    if not isinstance(value, str):
        return None
    if 'LEFT' not in value and 'RIGHT' not in value:
        return None
    flipped = (value.replace('LEFT', '\x00')
                    .replace('RIGHT', 'LEFT')
                    .replace('\x00', 'RIGHT'))
    return flipped if flipped != value else None


def _swap_lr_props(pg):
    """Mirror one PropertyGroup: swap every left/right-paired value
    (pairs matched by identifier - left_stile_width/right_stile_width,
    blind_left/blind_right, ...), then flip handed ENUM values (e.g.
    hinge_side LEFT<->RIGHT, BIFOLD_LEFT_SWING<->BIFOLD_RIGHT_SWING).

    Update callbacks fire normally, so run inside suspend_recalc().
    RNA definition order works in our favor for the finished-end
    props: the *_finished_end_condition swap fires the user-set
    callbacks (which force auto=False) BEFORE the *_finish_end_auto
    pair swap restores the mirrored auto flags.
    """
    rna = pg.bl_rna.properties
    handled = set()
    for ident in list(rna.keys()):
        if ident in handled or 'left' not in ident:
            continue
        if ident == 'left_finished_end_choice':
            continue        # reads the condition; would build end shelves
        prop = rna[ident]
        if prop.is_readonly:
            continue
        partner = ident.replace('left', 'right')
        if partner == ident or partner not in rna or rna[partner].is_readonly:
            continue
        a = getattr(pg, ident)
        b = getattr(pg, partner)
        if a != b:
            setattr(pg, ident, b)
            setattr(pg, partner, a)
        handled.add(ident)
        handled.add(partner)
    for ident in list(rna.keys()):
        prop = rna[ident]
        if prop.is_readonly or prop.type != 'ENUM':
            continue
        try:
            cur = getattr(pg, ident)
        except Exception:
            continue
        flipped = _flipped_lr_value(cur)
        if flipped is None:
            continue
        # Static item lists only (dynamic-callback enums report no
        # items here); never write a value the enum doesn't declare.
        if any(it.identifier == flipped for it in prop.enum_items):
            setattr(pg, ident, flipped)


def _mirror_interior_node(obj):
    """Mirror an opening's interior tree: reverse the child order of
    V-axis (side-by-side) interior splits; H-axis stacks keep their
    top-to-bottom order. Region/split sizes travel with their nodes."""
    if obj.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE):
        _swap_lr_props(obj.face_frame_interior_split)
        kids = sorted(
            [c for c in obj.children
             if c.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE)
             or c.get(types_face_frame.TAG_INTERIOR_REGION)],
            key=lambda c: c.get('hb_interior_child_index', 0))
        if obj.face_frame_interior_split.axis == 'V':
            m = len(kids)
            for i, k in enumerate(kids):
                k['hb_interior_child_index'] = m - 1 - i
        for k in kids:
            _mirror_interior_node(k)
    elif obj.get(types_face_frame.TAG_INTERIOR_REGION):
        _swap_lr_props(obj.face_frame_interior_region)


def _mirror_face_node(obj):
    """Mirror a bay's face tree: reverse the child order (and the
    between-children splitter widths) of V-axis splits, flip handed
    opening props (hinge side, overlays, appliance fillers), and
    recurse into interiors. H-axis stacks keep their order."""
    if obj.get(types_face_frame.TAG_SPLIT_NODE):
        _swap_lr_props(obj.face_frame_split)
        kids = sorted(
            [c for c in obj.children
             if c.get(types_face_frame.TAG_OPENING_CAGE)
             or c.get(types_face_frame.TAG_SPLIT_NODE)],
            key=lambda c: c.get('hb_split_child_index', 0))
        if obj.face_frame_split.axis == 'V':
            m = len(kids)
            for i, k in enumerate(kids):
                k['hb_split_child_index'] = m - 1 - i
            _reverse_collection(obj.face_frame_split.splitter_widths)
        for k in kids:
            _mirror_face_node(k)
    elif obj.get(types_face_frame.TAG_OPENING_CAGE):
        _swap_lr_props(obj.face_frame_opening)
        for c in obj.children:
            _mirror_interior_node(c)


def _mirror_cabinet_config(root):
    """Flip a duplicated cabinet's whole configuration left<->right:
    cabinet-level paired props (finished ends, scribes, exposures,
    stiles, blind side, returns, extends), the mid-stile width order,
    the bay order (bay widths and configs travel with their bays),
    every bay's face tree, and every opening's handed state. One
    recalc at the end rebuilds parts, fronts, and pulls."""
    props = root.face_frame_cabinet
    with types_face_frame.suspend_recalc():
        _swap_lr_props(props)
        _reverse_collection(props.mid_stile_widths)
        if root.get('IS_END_SHELVES'):
            es = root.end_shelves
            es.rounded_side = 'LEFT' if es.rounded_side == 'RIGHT' else 'RIGHT'
        bays = sorted(
            [c for c in root.children
             if c.get(types_face_frame.TAG_BAY_CAGE)],
            key=lambda c: c.get('hb_bay_index', 0))
        n = len(bays)
        for i, bay in enumerate(bays):
            bay['hb_bay_index'] = n - 1 - i
            bay.face_frame_bay.bay_index = n - 1 - i
            _swap_lr_props(bay.face_frame_bay)
            for child in bay.children:
                _mirror_face_node(child)
    types_face_frame.recalculate_face_frame_cabinet(root)


def _fill_with_end_shelves(cab_obj, width):
    """Size a cabinet to the gap it was dropped into. End shelves
    finishing its ends stand in that gap too, so the box gives up their
    width - unless that leaves next to nothing of it."""
    left, right = end_shelf_ends.width_beside(cab_obj)
    box = width - left - right
    if (left or right) and box >= units.inch(6.0):
        at = cab_obj.location + (cab_obj.rotation_euler.to_matrix()
                                 @ Vector((left, 0.0, 0.0)))
        cab_obj.face_frame_cabinet.width = box
        # Placed outright: a width change moves a right-anchored cabinet.
        cab_obj.location = at
        end_shelf_ends.sync(cab_obj)
        return
    cab_obj.face_frame_cabinet.width = width


def _dispatch_name_for_source(src):
    """Library dispatch name whose class matches the source root's
    CLASS_NAME, so duplicate-mode class lookups resolve to the same
    cabinet class. Falls back on the stored CABINET_TYPE."""
    cls_name = src.get('CLASS_NAME', '')
    for name, cls in types_face_frame.CABINET_NAME_DISPATCH.items():
        if cls.__name__ == cls_name:
            return name
    return {'UPPER': 'Upper', 'TALL': 'Tall'}.get(
        src.get('CABINET_TYPE', 'BASE'), 'Base Door')


class hb_face_frame_OT_place_cabinet(bpy.types.Operator,
                                     hb_placement.PlacementMixin):
    """Modal: cursor drags a face-frame preview cage, click to commit."""
    bl_idname = "hb_face_frame.place_cabinet"
    bl_label = "Place Face Frame Cabinet"
    PLACES_ON_CURVED_WALLS = True
    bl_description = (
        "Place a face frame cabinet on a wall or on the floor. "
        "Up/Down arrows adjust bay quantity, Left/Right arrows set "
        "gap offset, W or numbers type width, R rotates 90 on the "
        "floor, Esc cancels."
    )
    bl_options = {'REGISTER', 'UNDO'}

    cabinet_name: bpy.props.StringProperty(
        name="Cabinet Name",
        description="Face frame cabinet type to place",
        default="",
    )  # type: ignore

    bay_qty: bpy.props.IntProperty(
        name="Bay Quantity",
        description="Number of bays (1-10)",
        default=1, min=_BAY_QTY_MIN, max=_BAY_QTY_MAX,
    )  # type: ignore

    source_cabinet_name: bpy.props.StringProperty(
        name="Source Cabinet Name",
        description="When set, duplicate this existing cabinet root "
                    "instead of building a new cabinet from defaults",
        default="",
        options={'SKIP_SAVE'},
    )  # type: ignore

    mirror: bpy.props.BoolProperty(
        name="Mirror",
        description="Duplicate mode only: flip the copy left-to-right "
                    "(bay order, door swings, finished ends, stiles)",
        default=False,
        options={'SKIP_SAVE'},
    )  # type: ignore

    move_source: bpy.props.BoolProperty(
        name="Move Source",
        description="With a source cabinet: place THAT cabinet again "
                    "rather than a copy of it - the placement tools "
                    "(wall snap, gap fill, typed width) applied to a "
                    "cabinet that already exists",
        default=False,
        options={'SKIP_SAVE'},
    )  # type: ignore

    # Live state during modal session. Reset on FINISHED/CANCELLED.
    _preview_cage = None
    _array_modifier = None
    _source_obj = None              # duplicate mode: cabinet root being copied
    _hidden_source = None           # move mode: [(obj, was_hidden), ...]
    _cabinet_width: float = 0.0     # total cabinet width (m)
    _auto_bay_qty: bool = True      # True until user presses arrow keys
    _place_on_front: bool = True    # which side of the wall
    _fill_mode: bool = True         # False after the user types a width
    _single_placement: bool = False # True for cabinets that don't fill or tile (e.g., Sink)
    _fill_no_bays: bool = False     # fill the wall gap but stay one piece (no bay array)
    _fill_manual_bays: bool = False  # fill the gap, start at 1 bay, arrows adjust
    _recess_into_wall: bool = False # sink into the wall, face frame flush (recessed med cab)
    _follow_cursor_z: bool = False  # Z tracks the cursor's wall height (floating shelf)
    _floor_z: float = 0.0           # floor height for free placement (seeded from 3D cursor)
    _gap_snap = None                # None | 'LEFT' | 'CENTER' | 'RIGHT' gap-position snap
    _center_snap_state = None       # None | 'WINDOW' - cursor-over-target snap
    _fill_mode_before_center_snap: bool = False   # tracks transient fill->non-fill flip
    _cabinet_snap_side = None       # None | 'LEFT' | 'RIGHT' off-wall cabinet-to-cabinet snap

    # Free-placement rotation (radians, Z). R rotates the cage in 90 deg
    # steps while placing on the floor. Stored as state (not mutated
    # directly on the cage) because _position_free rewrites the cage's
    # rotation every mousemove - a direct += would be clobbered on the
    # next frame. On-wall / cabinet-snap orientation ignores this; the
    # wall/snap dictates facing there.
    _free_rotation_z: float = 0.0

    # Gap-relative offset state. None means "not set"; the cabinet
    # follows the cursor and auto-snaps to gap edges/center as before.
    # Once typed, the cabinet locks to that offset relative to the
    # wall gap detected at the moment of commit.
    _left_offset: float = None
    _right_offset: float = None
    _gap_left_boundary: float = 0.0
    _gap_right_boundary: float = 0.0
    _gap_wall = None                # wall the gap was measured against
    _position_locked: bool = False  # True while an offset is in effect

    # ---------------- invoke / modal ----------------

    def invoke(self, context, event):
        # Duplicate mode: resolve the source root and derive a dispatch
        # name from its stored class so every class lookup downstream
        # (type, flags, corner math) matches the source cabinet.
        self._source_obj = None
        self._hidden_source = None
        if self.source_cabinet_name:
            src = bpy.data.objects.get(self.source_cabinet_name)
            if src is None or not src.get(types_face_frame.TAG_CABINET_CAGE):
                self.report({'WARNING'},
                            f"Source cabinet not found: "
                            f"{self.source_cabinet_name}")
                return {'CANCELLED'}
            self._source_obj = src
            self.cabinet_name = _dispatch_name_for_source(src)
            if self.move_source:
                # The cabinet is being picked up, so it stops drawing
                # where it stood - otherwise the preview cage and the
                # cabinet it represents are on screen at once. Cancel
                # puts it back exactly as it was.
                self._hide_source()
        if not self.cabinet_name:
            self.report({'WARNING'}, "No cabinet name supplied")
            return {'CANCELLED'}
        if types_face_frame.get_cabinet_class(self.cabinet_name) is None:
            self.report({'WARNING'},
                        f"Unknown cabinet name: {self.cabinet_name}")
            return {'CANCELLED'}

        scene_props = context.scene.hb_face_frame
        self._place_on_front = True
        cls = types_face_frame.get_cabinet_class(self.cabinet_name)
        # cls() does no Blender-side work - it just runs the Python
        # __init__ to capture default_width from scene props for
        # subclasses like SinkFaceFrameCabinet.
        cls_inst = cls()
        self._single_placement = bool(getattr(cls_inst, 'single_placement', False))
        self._fill_no_bays = bool(getattr(cls_inst, 'fill_no_bays', False))
        self._fill_manual_bays = bool(getattr(cls_inst, 'fill_manual_bays', False))
        self._follow_cursor_z = bool(getattr(cls_inst, 'follow_cursor_z', False))
        self._snap_cab_top = bool(getattr(cls_inst, 'snap_cabinet_top', False))
        # Set while the cursor previews inside a cabinet opening
        # (floating shelf only): (opening_cage, width, depth, local_loc).
        self._opening_target = None
        # Set while the cursor previews a wood top seated on a cabinet:
        # (cabinet_root, width, depth, local_loc).
        self._top_target = None
        self._recess_into_wall = bool(getattr(cls_inst, 'recess_into_wall', False))
        # Cage depth/height come straight from the cabinet class so the
        # preview matches subclasses with non-standard dims (e.g. the
        # 12"-deep Bookcase) instead of a cabinet_type approximation.
        self._cabinet_depth = cls_inst.default_depth
        self._cabinet_height = cls_inst.default_height
        if self._source_obj is not None:
            # Seed the preview from the source's real dimensions and
            # bay count. Fill starts OFF (the copy keeps its size); F
            # in the modal toggles fill-the-gap. Bay count is pinned
            # so a gap-fill stretches the copied bays instead of
            # re-deriving a new bay quantity.
            src_props = self._source_obj.face_frame_cabinet
            self._cabinet_width = src_props.width
            self._cabinet_depth = src_props.depth
            self._cabinet_height = src_props.height
            self._auto_bay_qty = False
            self._fill_mode = False
            self.bay_qty = max(1, min(_BAY_QTY_MAX, sum(
                1 for c in self._source_obj.children
                if c.get(types_face_frame.TAG_BAY_CAGE))))
        elif self._single_placement:
            self._cabinet_width = cls_inst.default_width
            self._auto_bay_qty = False
            self._fill_mode = False
            self.bay_qty = 1
        elif self._fill_no_bays:
            # Fill the gap like a normal cabinet, but always a single
            # piece - pin bay_qty=1 and never auto-array (floating shelf).
            self._cabinet_width = scene_props.default_cabinet_width
            self._auto_bay_qty = False
            self._fill_mode = True
            self.bay_qty = 1
        elif self._fill_manual_bays:
            # Fill the gap like a normal cabinet, START at one bay, and
            # never derive the count from the width - but the Up / Down
            # arrows still adjust it manually (FF & Doors).
            self._cabinet_width = scene_props.default_cabinet_width
            self._auto_bay_qty = False
            self._fill_mode = True
            self.bay_qty = 1
        else:
            self._cabinet_width = scene_props.default_cabinet_width
            self._auto_bay_qty = True
            self._fill_mode = True

        try:
            self._create_preview_cage(context)
        except Exception as e:
            self.report({'ERROR'}, f"Preview creation failed: {e}")
            return {'CANCELLED'}

        # Initial position: 3D cursor (XY); Z follows cabinet_type
        cage_obj = self._preview_cage.obj
        cursor_loc = context.scene.cursor.location
        cage_obj.location.x = cursor_loc.x
        cage_obj.location.y = cursor_loc.y
        cabinet_type = _cabinet_type_for_name(self.cabinet_name)
        _cls = types_face_frame.get_cabinet_class(self.cabinet_name)
        if self._source_obj is not None:
            # Keep the source's mounting height (custom upper heights,
            # floating bases) instead of the scene default.
            cage_obj.location.z =                 self._source_obj.matrix_world.translation.z
        elif cabinet_type == 'UPPER' or _mounts_as_upper(_cls):
            cage_obj.location.z = _upper_mount_z(_cls, scene_props)
        else:
            cage_obj.location.z = 0.0
        # A fresh upper may go over a standalone refrigerator, raising a
        # bay onto it (see upper_over_refrigerator).
        self._over_fridge = (self._source_obj is None
                             and cabinet_type == 'UPPER')
        # Over a range or cooktop the same fresh upper centers a bay on
        # it (upper_over_range); M hangs a microwave under that bay.
        self._range_microwave = False
        self._over_range_now = False
        # Floor reference for free placement. Floor cabinets always seed at
        # Z=0 (the floor) regardless of the 3D cursor height. Free placement
        # uses this instead of the raycast hit Z, which in a non-plan view
        # (e.g. a front elevation) is the cursor's on-screen height rather
        # than the floor - that floated floor cabinets up off the ground.
        self._floor_z = 0.0

        # Fresh free-placement rotation each session.
        self._free_rotation_z = 0.0

        # Corner-sink snap state (Sink product near a wall end).
        self._corner_sink_snap = None
        self._fill_mode_before_corner_sink = False

        # True while the cage is in peninsula position (side flush
        # against a wall, run projecting into the room). Recomputed by
        # every _position_from_hit pass; read by the header.
        self._peninsula = False

        # Facing arrow: world-space GPU segments pointing out the cage's
        # front, drawn by the shared placement-dim handler and refreshed
        # after every positioning pass.
        self._facing_arrow_segments = None

        self.init_placement(context)
        if self.region is None:
            self._delete_preview()
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        self.register_placement_object(cage_obj)

        # Screen-space dimension feedback during the modal. Specs are
        # rebuilt by _position_on_wall / _position_free; the draw
        # handler reads self._placement_dim_specs each frame.
        self.add_placement_dim_handler(context)

        context.window_manager.modal_handler_add(self)
        self._update_header(context)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if self._preview_cage is None:
            return self._cancel(context)

        # Pass through viewport navigation. Numpad digit keys are
        # intentionally NOT in this list - they're needed for typed
        # input (the mixin's NUMBER_KEYS dict maps NUMPAD_0..9 to
        # digits). Sacrificing the numpad-view shortcuts during
        # placement is acceptable; orbit/pan/zoom still work via
        # middle mouse + wheel.
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        # While typing, route input through the mixin's typing handler
        # FIRST. It owns ESC (cancel typing) and ENTER (commit width)
        # in this state - we mustn't let our own ESC handler eat the
        # event and cancel the whole modal.
        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        # 'W' key starts typing width explicitly. Matches the frameless
        # convention. Number keys also start typing (via mixin auto-
        # start) but default to WIDTH because get_default_typing_target
        # returns WIDTH below.
        if (event.type == 'W' and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            self.start_typing(hb_placement.TypingTarget.WIDTH)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # 'R' rotates the cage 90 deg about Z. Free (floor) placement
        # applies the angle directly; over a wall a quarter turn flips
        # placement to peninsula (side against the wall) while 0 / 180
        # keep the normal fill, where the wall owns facing. We bump the
        # stored angle and re-run positioning from the last hit so the
        # preview updates immediately. Re-positioning rather than
        # mutating the cage directly keeps the angle from being clobbered
        # on the next mousemove.
        if (event.type == 'R' and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            self._free_rotation_z = (
                self._free_rotation_z + math.radians(90)) % math.radians(360)
            self._position_from_hit(context)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # 'F' (duplicate mode only) toggles fill-the-gap. The copy
        # starts at the source's width; F stretches it to the wall
        # gap (bay count stays pinned - the copied bays widen), F
        # again restores the source width.
        if (event.type == 'F' and event.value == 'PRESS'
                and self._source_obj is not None
                and not self._single_placement
                and self.placement_state == hb_placement.PlacementState.PLACING):
            if self._fill_mode:
                self._apply_width(
                    self._source_obj.face_frame_cabinet.width,
                    fill_mode=False)
            else:
                self._fill_mode = True
                if self.hit_location is not None:
                    self._position_from_hit(context)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # 'M' over a range or cooktop: an over-the-range microwave under
        # the bay centered on it, or not.
        if (event.type == 'M' and event.value == 'PRESS'
                and getattr(self, '_over_fridge', False)
                and self.placement_state == hb_placement.PlacementState.PLACING):
            self._range_microwave = not self._range_microwave
            if self.hit_location is not None:
                self._position_from_hit(context)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # Mixin handles number keys (auto-starts typing).
        if (event.type in hb_placement.NUMBER_KEYS
                and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._cancel(context)

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            return self._finalize(context)

        if event.type == 'UP_ARROW' and event.value == 'PRESS':
            if self._single_placement or self._fill_no_bays:
                return {'RUNNING_MODAL'}
            new_qty = min(self.bay_qty + 1, _BAY_QTY_MAX)
            if new_qty != self.bay_qty:
                self.bay_qty = new_qty
                self._auto_bay_qty = False
                self._update_cage()
                self._update_header(context)
            return {'RUNNING_MODAL'}

        if event.type == 'DOWN_ARROW' and event.value == 'PRESS':
            if self._single_placement or self._fill_no_bays:
                return {'RUNNING_MODAL'}
            new_qty = max(self.bay_qty - 1, _BAY_QTY_MIN)
            if new_qty != self.bay_qty:
                self.bay_qty = new_qty
                self._auto_bay_qty = False
                self._update_cage()
                self._update_header(context)
            return {'RUNNING_MODAL'}

        # Left/right arrows: type a gap-edge offset. Only meaningful
        # when a wall (and therefore a gap) is in play - off-wall the
        # arrows do nothing.
        if event.type == 'LEFT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='LEFT')
            return {'RUNNING_MODAL'}

        if event.type == 'RIGHT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='RIGHT')
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            # While typing an offset, freeze positioning entirely -
            # the live preview drives the cage from on_typed_value_changed
            # and a re-snap here would clobber it.
            if (self.placement_state == hb_placement.PlacementState.TYPING
                    and self.typing_target in (
                        hb_placement.TypingTarget.OFFSET_X,
                        hb_placement.TypingTarget.OFFSET_RIGHT)):
                return {'RUNNING_MODAL'}

            # Hide the cage during the raycast so the ray passes through
            # to the wall/floor behind it. HB_CURRENT_DRAW_OBJ filters
            # the cage out of the snap result, but it doesn't stop the
            # ray from hitting the cage's mesh - which forces the
            # radial fallback search to return wall hits at random
            # offset angles, flickering the position. Hiding the cage
            # avoids that entirely. (Frameless uses the same pattern.)
            cage_obj = self._preview_cage.obj
            cage_obj.hide_set(True)
            try:
                self.update_snap(context, event)
            finally:
                cage_obj.hide_set(False)
            self._position_from_hit(context)

        return {'RUNNING_MODAL'}

    # ---------------- preview cage ----------------

    def _create_preview_cage(self, context):
        """Build the wireframe cage matching face-frame cabinet conventions.

        Mirror Y = True flips the cage to extend in -Y direction from
        origin, matching how face-frame cabinets are built (origin at
        the back face, geometry extending into the room).

        HB_CURRENT_DRAW_OBJ excludes the cage from hb_snap raycasts so
        the cursor can't catch on the cage and trigger self-snap.
        """
        # Use self._cabinet_width (the single source of truth set in
        # invoke) so the initial preview matches single-placement
        # products' default_width (e.g. the 2" leg) instead of the
        # generic scene default. Fill cabinets set _cabinet_width to
        # default_cabinet_width in invoke, so they're unchanged.
        cage = hb_types.GeoNodeCage()
        cage.create('FaceFramePlacementPreview')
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

    # ---------------- typed input ----------------
    #
    # The PlacementMixin owns the typing state machine (typed_value
    # buffer, ENTER/ESC/BACKSPACE, NUMBER_KEYS auto-start). We just
    # provide the three integration points it expects subclasses to
    # override:
    #
    #   get_default_typing_target  - which TypingTarget number keys
    #                                 should default to (WIDTH for us)
    #   on_typed_value_changed     - live preview as user types
    #   apply_typed_value          - commit on ENTER

    def get_default_typing_target(self):
        return hb_placement.TypingTarget.WIDTH

    def on_typed_value_changed(self):
        """Live preview: parse typed_value and update cage every keystroke.

        Width: resize cage in place. Offsets: temporarily apply the
        offset, reposition, then restore the stored value - the offset
        is only committed on Enter (apply_typed_value).

        Errors are silent (incomplete typing like "5'" briefly fails to
        parse, which is fine - we just skip live preview until the
        value parses).
        """
        if not self.typed_value:
            return
        parsed = self.parse_typed_distance()
        if parsed is None:
            return

        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed > 0:
                self._apply_width(parsed, fill_mode=False)
                # User committed to a width - don't auto-restore fill
                # mode if they later leave a center snap.
                self._fill_mode_before_center_snap = False
            return

        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            if parsed < 0 or self._gap_wall is None:
                return
            old_val = self._left_offset
            self._left_offset = parsed
            self._reposition_with_offsets(bpy.context)
            self._left_offset = old_val
            return

        if self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            if parsed < 0 or self._gap_wall is None:
                return
            old_val = self._right_offset
            self._right_offset = parsed
            self._reposition_with_offsets(bpy.context)
            self._right_offset = old_val
            return

    def apply_typed_value(self):
        """Commit the typed value on ENTER.

        WIDTH disables fill mode and resizes the cage. OFFSET_X /
        OFFSET_RIGHT lock the cabinet to that offset from the gap edge
        and clear any active edge/center snap (the explicit offset
        wins over snap heuristics).
        """
        parsed = self.parse_typed_distance()

        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed is not None and parsed > 0:
                self._apply_width(parsed, fill_mode=False)
                self._fill_mode_before_center_snap = False

        elif self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            if parsed is not None and parsed >= 0 and self._gap_wall is not None:
                self._left_offset = parsed
                self._gap_snap = None
                self._position_locked = True
                self._reposition_with_offsets(bpy.context)

        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            if parsed is not None and parsed >= 0 and self._gap_wall is not None:
                self._right_offset = parsed
                self._gap_snap = None
                self._position_locked = True
                self._reposition_with_offsets(bpy.context)

        self.stop_typing()

    def _apply_width(self, width, fill_mode):
        """Set cabinet width and refresh derived state.

        fill_mode=False is the typed-width path: width comes from the
        user, not from a wall gap, so we shouldn't let the next
        wall-hover overwrite it.

        fill_mode=True is the auto-fill path: width comes from the
        wall gap and changes naturally as the cursor moves.
        """
        if self._single_placement:
            fill_mode = False
        if abs(width - self._cabinet_width) < 1e-5 and fill_mode == self._fill_mode:
            return
        self._cabinet_width = width
        self._fill_mode = fill_mode
        if self._auto_bay_qty:
            new_qty = _auto_bay_qty(self._cabinet_width)
            if new_qty != self.bay_qty:
                self.bay_qty = new_qty
        self._update_cage()

        # Typed-width path: position and dim overlay haven't run since
        # the last MOUSEMOVE, so the cage just resized in place. Re-
        # run positioning against the cached hit so the preview
        # reflects the new width immediately. Fill mode is invoked
        # from inside _position_on_wall - skipping the re-run there
        # avoids redundant work (the caller is about to set position
        # itself).
        if not fill_mode and self.hit_location is not None:
            self._position_from_hit(bpy.context)

    def _update_header(self, context):
        if self._source_obj is None:
            title = self.cabinet_name
        elif self.move_source:
            title = "Place " + self._source_obj.name
        else:
            title = (("Duplicate Mirror " if self.mirror else "Duplicate ")
                     + self._source_obj.name)
        bay_label = f"{self.bay_qty} bay" + ("" if self.bay_qty == 1 else "s")
        mode = "auto" if self._auto_bay_qty else "manual"
        side = ("peninsula" if self._peninsula
                else "front" if self._place_on_front else "back")
        width_in = self._cabinet_width * 39.37008

        # When the user is typing, show the live buffer prominently so
        # they can see what they've entered. Label which value is
        # being typed so left/right offsets aren't ambiguous.
        if self.placement_state == hb_placement.PlacementState.TYPING:
            typed = self.get_typed_display_string()
            label = {
                hb_placement.TypingTarget.WIDTH: "Width",
                hb_placement.TypingTarget.OFFSET_X: "Offset (←)",
                hb_placement.TypingTarget.OFFSET_RIGHT: "Offset (→)",
            }.get(self.typing_target, "Value")
            hb_placement.draw_header_text(
                context,
                f"{title}  -  {label}: {typed}  -  "
                "Enter: apply   ←/→: switch offset   "
                "Esc: cancel typing   Backspace: delete"
            )
        else:
            offset_hint = ""
            if self._left_offset is not None:
                offset_hint += (
                    f"  L:{units.unit_to_string(context.scene.unit_settings, self._left_offset)}"
                )
            if self._right_offset is not None:
                offset_hint += (
                    f"  R:{units.unit_to_string(context.scene.unit_settings, self._right_offset)}"
                )
            hb_placement.draw_header_text(
                context,
                f"{title}  -  {bay_label} ({mode})  -  "
                f"width: {width_in:.1f}\"  -  side: {side}{offset_hint}  -  "
                + ("F: fill gap   " if self._source_obj is not None else "")
                + (("M: microwave %s   "
                    % ("on" if self._range_microwave else "off"))
                   if getattr(self, '_over_range_now', False) else "")
                + "W/numbers: width   Up/Down: bays   "
                "←/→: gap offset   R: rotate 90   "
                "Click: place   Esc: cancel"
            )

    # ---------------- wall detection ----------------

    def _update_place_on_front(self, context, wall, local_hit_y, wall_thickness):
        """Decide which side of the wall the cursor is on, with hysteresis.

        Plan view: project cursor onto floor and use floor_point.y in
        wall-local space (raycasts in plan view often hit the wall's
        top face, where Y has no front/back signal).

        3D view: use the raycast hit's wall-local Y directly.

        Hysteresis prevents flicker: cursor must cross the wall
        centerline by _FRONT_BACK_HYSTERESIS before the side flips.
        """
        wall_center_y = wall_thickness / 2.0

        region = self.region
        rv3d = region.data if region is not None else None
        if rv3d is None:
            return

        view_matrix = rv3d.view_matrix
        view_z = view_matrix[2][2]
        is_plan_view = abs(view_z) > _PLAN_VIEW_THRESHOLD

        if is_plan_view:
            view_origin = view3d_utils.region_2d_to_origin_3d(
                region, rv3d, self.mouse_pos)
            view_dir = view3d_utils.region_2d_to_vector_3d(
                region, rv3d, self.mouse_pos)
            floor_point = intersect_line_plane(
                view_origin,
                view_origin + view_dir * 10000,
                Vector((0, 0, 0)),
                Vector((0, 0, 1)),
            )
            if floor_point is None:
                cursor_y = local_hit_y
            else:
                local_cursor = wall.matrix_world.inverted() @ floor_point
                cursor_y = local_cursor.y
        else:
            cursor_y = local_hit_y

        if cursor_y < wall_center_y - _FRONT_BACK_HYSTERESIS:
            self._place_on_front = True
        elif cursor_y > wall_center_y + _FRONT_BACK_HYSTERESIS:
            self._place_on_front = False
        # else: cursor is inside the hysteresis band - keep current side

    # ---------------- positioning ----------------

    def _position_from_hit(self, context):
        """Route the last hit to a positioning strategy, then refresh
        the facing arrow to match wherever the cage landed."""
        # Only _position_on_island_back sets this; any other landing
        # commits outside a cabinet group.
        self._island_back_group = None
        self._fridge_preview_hit = False
        self._route_position_from_hit(context)
        if not self._fridge_preview_hit:
            self._end_fridge_preview()
        self._facing_arrow_segments = self._build_facing_arrow()

    # ---------------- upper over a refrigerator ----------------

    def _fridge_preview_specs(self, context, wall, wall_thickness,
                              placement_x, cabinet_width):
        """While a fresh upper sits over refrigerators, ranges or
        cooktops, show the bays as they will be laid out
        (upper_bay_layout): one box instead of the even preview cells,
        each raised bay's new bottom on its fridge top with a dim for
        how far it goes up, each centered bay marked -- with the
        microwave under it when M has asked for one. Returns the extra
        dim specs; turns the preview off otherwise."""
        cage_obj = self._preview_cage.obj
        layout = None
        height = None
        if getattr(self, '_over_fridge', False):
            try:
                height = self._preview_cage.get_input('Dim Z')
            except Exception:
                height = None
            if height:
                # The cage stands on its back corner when placed on the
                # far face; the run's left edge is placement_x either way.
                layout = upper_bay_layout.pick(
                    wall, placement_x, cabinet_width, cage_obj.location.y,
                    cage_obj.location.z + height)
        if layout is None:
            self._end_fridge_preview()
            return []
        self._set_over_range(context, layout.has_range)
        self._fridge_preview_hit = True
        if not getattr(self, '_fridge_preview_on', False):
            self._fridge_preview_on = True
            if self._array_modifier is not None:
                self._array_modifier.count = 1
        if abs(self._preview_cage.get_input('Dim X') - cabinet_width) > 1e-6:
            self._preview_cage.set_input('Dim X', cabinet_width)

        z0 = cage_obj.location.z
        z1 = z0 + height
        depth = self._cabinet_depth
        y = -depth if self._place_on_front else wall_thickness + depth
        wm = wall.matrix_world
        units_set = context.scene.unit_settings
        green = (0.30, 0.95, 0.40, 1.0)
        segments = []
        specs = []
        bays = layout.preview_bays()
        for bx0, _bx1, _f in bays[1:]:
            segments.append((wm @ Vector((bx0, y, z0)),
                             wm @ Vector((bx0, y, z1))))
        for bx0, bx1, f in bays:
            if f is None:
                continue
            if f.raised:
                segments.append((wm @ Vector((bx0, y, f.top)),
                                 wm @ Vector((bx1, y, f.top))))
                mid = (bx0 + bx1) / 2.0
                specs.append(hb_placement.PlacementDimSpec(
                    wm @ Vector((mid, y, z0)), wm @ Vector((mid, y, f.top)),
                    "Raise " + units.unit_to_string(units_set, f.top - z0),
                    green))
                continue
            label = "Centered"
            if self._range_microwave:
                # The microwave hanging under the centered bay.
                mz = z0 + units.inch(16.0)
                x0, x1 = f.x0, f.x1
                for p0, p1 in (((x0, z0), (x1, z0)), ((x1, z0), (x1, mz)),
                               ((x1, mz), (x0, mz)), ((x0, mz), (x0, z0))):
                    segments.append((wm @ Vector((p0[0], y, p0[1])),
                                     wm @ Vector((p1[0], y, p1[1]))))
                label = "Microwave"
            specs.append(hb_placement.PlacementDimSpec(
                wm @ Vector((f.x0, y, z0)), wm @ Vector((f.x1, y, z0)),
                "%s %s" % (label, units.unit_to_string(units_set,
                                                       f.x1 - f.x0)),
                green))
        self._preview_outline_segments = segments
        return specs

    def _set_over_range(self, context, on):
        """The header offers M only while over a range or cooktop."""
        if getattr(self, '_over_range_now', False) != on:
            self._over_range_now = on
            self._update_header(context)

    def _end_fridge_preview(self):
        self._preview_outline_segments = None
        self._over_range_now = False
        if getattr(self, '_fridge_preview_on', False):
            self._fridge_preview_on = False
            self._update_cage()

    def _route_position_from_hit(self, context):
        if self.hit_location is None:
            # No raycast hit and no fallback could even start - keep
            # cage where it is (don't jump to a stale or zero location).
            return

        # Every positioning pass recomputes peninsula state; only
        # _position_on_wall_side turns it back on.
        self._peninsula = False

        # Floating shelf over a cabinet opening -> snap INSIDE that
        # opening (finished-opening shelving): the shelf auto-fits the
        # opening span like an adjustable shelf and the cursor drives
        # its vertical location. Cleared here so leaving the opening
        # falls back to the normal wall flow.
        if getattr(self, '_follow_cursor_z', False):
            opening = _opening_under_cursor(
                context, getattr(self, 'view_point', None),
                self.hit_location)
            if opening is not None:
                self._position_in_opening(context, opening)
                return
            if getattr(self, '_opening_target', None) is not None:
                # Left the opening: restore the product's own depth
                # (the in-opening fit narrowed the preview cage).
                self._opening_target = None
                self._preview_cage.set_input('Dim Y', self._cabinet_depth)

        # Wood top over a cabinet -> preview seated on that cabinet's
        # top, sized to it plus the default overhangs; off-cabinet
        # falls through to free placement.
        if getattr(self, '_snap_cab_top', False):
            cab = types_face_frame.find_cabinet_root(self.hit_object)
            if (cab is not None
                    and (cab.get(types_face_frame.FLOATING_SHELF_TAG)
                         or cab.get(types_face_frame.WOOD_TOP_TAG))):
                cab = (types_face_frame.find_cabinet_root(cab.parent)
                       if cab.parent is not None else None)
            if cab is not None:
                self._position_on_cabinet_top(context, cab)
                return
            if getattr(self, '_top_target', None) is not None:
                self._top_target = None
                self._preview_cage.set_input('Dim Y', self._cabinet_depth)

        # Sink + cursor on a Range -> island layout (sink facing the
        # range across the island aisle). Checked before wall detection: a
        # direct raycast hit on the range is a stronger signal than the
        # nearest-wall floor-projection fallback, which would otherwise
        # grab the wall the range sits against.
        if self.cabinet_name == 'Sink':
            range_obj = _range_under_cursor(self.hit_object)
            if range_obj is not None:
                self._position_facing_range(context, range_obj)
                return
            # Cursor on the FRONT face of a face frame cabinet -> center
            # the sink on the bay under the cursor, facing it across the
            # aisle. LEFT / RIGHT / BACK faces fall through to the
            # existing wall, side-snap, and island-back behaviors.
            hit_cab = _cabinet_under_cursor(self.hit_object)
            if (hit_cab is not None
                    and _hit_face_of_cabinet(
                        hit_cab, self.hit_location) == 'FRONT'):
                self._position_facing_bay(
                    context, hit_cab, _bay_under_cursor(self.hit_object))
                return

        # Standard-cabinet facing-bay (island-style). Once the user has
        # rotated the cage with R (_free_rotation_z != 0), a hit on the
        # FRONT face of an existing face-frame cabinet places this cabinet
        # across the island aisle facing that bay - the same snap the Sink gets
        # for free, now opt-in for any cabinet. Gated on rotation so it
        # never changes default placement; checked BEFORE wall detection
        # for the same reason as the Sink block (a front-face hit would
        # otherwise grab the wall behind the run). _position_facing_bay
        # sets the facing orientation itself, so it overrides the raw R
        # angle - R is only the intent signal here.
        if (self.cabinet_name != 'Sink'
                and self._free_rotation_z != 0.0):
            # Over a Range (or other facing appliance) -> face it across
            # the aisle, same as the Sink's automatic range snap.
            range_obj = _range_under_cursor(self.hit_object)
            if range_obj is not None:
                self._position_facing_range(context, range_obj)
                return
            hit_cab = _cabinet_under_cursor(self.hit_object)
            if (hit_cab is not None
                    and _hit_face_of_cabinet(
                        hit_cab, self.hit_location) == 'FRONT'):
                self._position_facing_bay(
                    context, hit_cab, _bay_under_cursor(self.hit_object))
                return

        # Corner-cabinet run continuation. If the cursor is over a corner
        # cabinet - free-standing OR wall-mounted - decide between filling
        # on a wall and going peninsula by where the new cabinet would land
        # off the hovered arm: peninsula ONLY when no wall sits behind that
        # spot (a return projecting into the room). An inside corner, or a
        # run continuing along a wall, fills on the wall behind the arm.
        corner_obj, corner_side = _corner_snap_target_under_cursor(
            self.hit_object, self.hit_location)
        if (corner_obj is not None
                and corner_obj is not self._preview_cage.obj):
            arm_wall = _wall_behind_corner_snap(
                self, context, corner_obj, corner_side, self._cabinet_width)
            if arm_wall is not None and not hb_types.is_curved_wall(arm_wall):
                self._position_on_wall(context, arm_wall)
            else:
                self._position_free(context)
            return

        wall = _detect_wall(self, context)
        if wall is not None and hb_types.is_curved_wall(wall):
            self._position_on_curved_wall(context, wall)
            return
        if wall is not None:
            # Quarter-turn R rotation + wall -> peninsula: the cabinet's
            # side goes against the wall and the run projects into the
            # room. 0 / 180 keep the default back-against-wall fill.
            if _quarter_turn_rotation(self._free_rotation_z):
                self._position_on_wall_side(context, wall)
            else:
                self._position_on_wall(context, wall)
            return

        # Back-of-island snap: if the cursor is over the back of a
        # free-standing face-frame cabinet, treat that cabinet's run as
        # a snap surface. A hit on an applied panel resolves to the
        # cabinet wearing it, so a finished back still snaps, and a hit
        # on the top behind the box counts as a back hit so a seating
        # overhang doesn't mask the run. A grouped island counts as
        # free-standing, and a hit on a collapsed group's own cage
        # resolves to the member under it. Falls through to free
        # placement otherwise, or when the cabinet is wall-parented.
        hit_cab = _free_standing_cabinet_root(self.find_cabinet_bp(
            self.hit_object,
            marker_set=frozenset({types_face_frame.TAG_CABINET_CAGE}),
        ))
        if hit_cab is None:
            hit_cab = _group_member_at(self.hit_object, self.hit_location)
        if (hit_cab is not None
                and _is_island_back_hit(
                    hit_cab, self.hit_object, self.hit_location)):
            self._position_on_island_back(context, hit_cab)
            return

        self._position_free(context)

    def _position_in_opening(self, context, opening):
        """Preview the floating shelf INSIDE a cabinet opening.

        Fit mirrors an adjustable shelf: width = opening span minus the
        shelf side clearances, depth = opening depth minus the back
        setback, front at the opening front plane. The cursor's height
        (snapped to whole inches) sets the shelf's vertical location,
        clamped inside the opening. The target is stashed on
        _opening_target for _finalize to commit.
        """
        from .. import solver_face_frame as solver
        cage_obj = self._preview_cage.obj
        try:
            gn = hb_types.GeoNodeCage(opening)
            dx = gn.get_input('Dim X')
            dy = gn.get_input('Dim Y')
            dz = gn.get_input('Dim Z')
        except Exception:
            self._opening_target = None
            self._position_free(context)
            return
        if not dy:
            # Opening cages that don't carry a depth fall back to the
            # host cabinet's depth.
            host = types_face_frame.find_cabinet_root(opening)
            dy = host.face_frame_cabinet.depth if host is not None else 0.0
        width = max(units.inch(1.0), dx - 2.0 * solver.SHELF_X_CLEARANCE)
        depth = max(units.inch(1.0), dy - solver.SHELF_BACK_SETBACK)
        thickness = self._preview_cage.get_input('Dim Z')

        # Basis-composed matrix: a hidden empty opening cage's
        # matrix_world can be depsgraph-stale (see _cage_world_matrix).
        opening_world = _cage_world_matrix(opening)
        local = opening_world.inverted() @ self.hit_location
        z = units.inch(round(units.meter_to_inch(local.z)))
        z = min(max(z, 0.0), max(0.0, dz - thickness))

        # Cage origin at the shelf's BACK face (the product extends -Y
        # via Mirror Y, like a cabinet), so it sits at the fitted depth
        # from the opening's front plane.
        loc = Vector((solver.SHELF_X_CLEARANCE, depth, z))
        self._cabinet_width = width
        self._update_cage()
        self._preview_cage.set_input('Dim Y', depth)
        cage_obj.matrix_world = (
            opening_world @ Matrix.Translation(loc))
        self._gap_wall = None
        self._left_offset = None
        self._right_offset = None
        self._opening_target = (opening, width, depth, loc.copy())
        self._placement_dim_specs = self._build_dim_specs_in_opening(
            context, opening, width, loc, thickness)

    def _build_dim_specs_in_opening(self, context, opening, width, loc,
                                    thickness):
        """Placement dims while previewing inside an opening: the
        fitted width above the shelf, the shelf-bottom height off the
        FLOOR down the left side, and the clear gap from the opening
        bottom (green, since it's the in-opening measure the user is
        actually driving with the cursor)."""
        unit_settings = context.scene.unit_settings
        wm = _cage_world_matrix(opening)
        z = loc.z
        specs = []

        # Width, drawn just above the shelf top.
        z_dim = z + thickness + units.inch(2.0)
        s = wm @ Vector((loc.x, 0.0, z_dim))
        e = wm @ Vector((loc.x + width, 0.0, z_dim))
        specs.append(hb_placement.PlacementDimSpec(
            s, e, units.unit_to_string(unit_settings, width), None))

        # Height off the floor to the shelf's bottom face: world
        # vertical from the room floor (z=0) below the shelf's front
        # left corner.
        base = wm @ Vector((loc.x - units.inch(2.0), 0.0, z))
        floor = Vector((base.x, base.y, 0.0))
        if base.z > units.inch(0.5):
            specs.append(hb_placement.PlacementDimSpec(
                floor, base,
                units.unit_to_string(unit_settings, base.z), None))

        # Clear gap from the opening bottom, drawn on the right; green
        # to match the snap-adjacency convention.
        if z > units.inch(0.5):
            gs = wm @ Vector((loc.x + width + units.inch(2.0), 0.0, 0.0))
            ge = wm @ Vector((loc.x + width + units.inch(2.0), 0.0, z))
            specs.append(hb_placement.PlacementDimSpec(
                gs, ge, units.unit_to_string(unit_settings, z),
                (0.30, 0.95, 0.40, 1.0)))
        return specs

    def _position_on_cabinet_top(self, context, cab):
        """Preview the wood top seated on `cab`'s top surface.

        Sized to the cabinet plus the default overhangs (the propgroup
        defaults; per-top edits come later via the right-click Wood Top
        Options). Back edge tracks the cabinet back, slab thickness is
        the product height. The target is stashed on _top_target for
        _finalize to commit.
        """
        from .. import props_hb_face_frame as pm
        cage_obj = self._preview_cage.obj
        p = cab.face_frame_cabinet
        wt_def = pm.Face_Frame_Wood_Top_Props.bl_rna.properties
        ov_f = wt_def['overhang_front'].default
        ov_b = wt_def['overhang_back'].default
        ov_l = wt_def['overhang_left'].default
        ov_r = wt_def['overhang_right'].default
        width = p.width + ov_l + ov_r
        depth = p.depth + ov_f + ov_b
        loc = Vector((-ov_l, ov_b, p.height))
        self._cabinet_width = width
        self._update_cage()
        self._preview_cage.set_input('Dim Y', depth)
        cage_obj.matrix_world = cab.matrix_world @ Matrix.Translation(loc)
        self._gap_wall = None
        self._left_offset = None
        self._right_offset = None
        self._top_target = (cab, width, depth, loc.copy())
        self._placement_dim_specs = self._build_dim_specs_free(context)

    def _position_on_curved_wall(self, context, wall):
        """Stand the cage square to a curved wall where the cursor is,
        parented to it, butted up to what already stands on the arc and
        to the wall's ends. The cabinet keeps its width: there is no gap
        to fill along an arc, and offsets and peninsulas are straight-
        wall ideas."""
        from ....operators import walls as hb_walls
        cage_obj = self._preview_cage.obj
        if getattr(self, '_corner_sink_snap', None) is not None:
            self._corner_sink_snap = None
        if self._gap_wall is not None or self._position_locked:
            self._gap_wall = None
            self._left_offset = None
            self._right_offset = None
            self._position_locked = False
        self._center_snap_state = None
        self._cabinet_snap_side = None
        self._place_on_front = True
        if self._fill_mode:
            scene_props = context.scene.hb_face_frame
            default_w = (self._source_obj.face_frame_cabinet.width
                         if self._source_obj is not None
                         else scene_props.default_cabinet_width)
            self._apply_width(default_w, fill_mode=True)
            self._update_header(context)

        if cage_obj.parent is not wall:
            cage_obj.parent = wall
            cage_obj.matrix_parent_inverse.identity()

        width = self._cabinet_width
        depth = abs(self._preview_cage.get_input('Dim Y'))
        height = self._preview_cage.get_input('Dim Z')
        z = cage_obj.location.z
        half = hb_walls.curved_wall_half_span(wall, width, depth)
        station, _off = hb_walls.curved_wall_station(wall, self.hit_location)
        station = hb_walls.curved_wall_fit_station(
            wall, station, half, z, height,
            self._placement_exclusions(cage_obj))
        loc, rot = hb_walls.curved_wall_pose(wall, station, width)
        cage_obj.location = (loc.x, loc.y, z)
        cage_obj.rotation_euler = (0.0, 0.0, rot)
        self._placement_dim_specs = []
        if context.area is not None:
            context.area.tag_redraw()

    def _position_on_wall(self, context, wall):
        """Parent the cage to the wall and fill the available gap.

        Width auto-grows to fill the gap between the cabinet's neighbors
        on this wall. Bay quantity auto-fits the new width unless the
        user has manually locked it via arrow keys.

        Side handling:
          * Front: cage local y=0, no rotation.
          * Back: cage local y=wall_thickness, rotation=pi around Z,
            x offset by total cabinet width (because the rotation
            around the cabinet origin shifts the geometry).
        """
        cage_obj = self._preview_cage.obj

        # Fetch wall geometry
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_thickness = wall_geo.get_input('Thickness')
        except Exception:
            wall_thickness = 0.0

        if cage_obj.parent is not wall:
            cage_obj.parent = wall
            cage_obj.matrix_parent_inverse.identity()

        # Cursor in wall-local coordinates
        local_hit = wall.matrix_world.inverted() @ self.hit_location
        cursor_x = local_hit.x

        # Follow-cursor-Z products (floating shelf) mount at the cursor's
        # wall-local height rather than the seeded floor / upper Z. Set
        # before the gap lookup so vertical-overlap is judged at that Z.
        if self._follow_cursor_z:
            # Snap the shelf's mounting height to the nearest whole inch
            # and keep it on or above the floor.
            z_in = round(units.meter_to_inch(local_hit.z))
            cage_obj.location.z = max(0.0, units.inch(z_in))

        # Decide which side (with hysteresis)
        self._update_place_on_front(context, wall, local_hit.y, wall_thickness)

        # Find the gap at this cursor X using the side-aware lookup:
        # only same-side cabinets count, vertical overlap is required
        # (so a base cabinet doesn't block placement of an upper above
        # it), doors and windows count for both sides. snap_x snaps to
        # the nearest gap edge when the cursor is close, otherwise
        # centers the cabinet on the cursor.
        cabinet_height = self._preview_cage.get_input('Dim Z')
        cabinet_depth = self._preview_cage.get_input('Dim Y')
        try:
            result = self.find_placement_gap_by_side(
                wall, cursor_x, self._cabinet_width,
                self._place_on_front, wall_thickness,
                object_z_start=cage_obj.location.z,
                object_height=cabinet_height,
                object_depth=cabinet_depth,
                exclude_obj=self._placement_exclusions(cage_obj),
            )
        except Exception:
            result = (None, None, None)
        gap_start, gap_end, snap_x = result
        # Non-parametric (applied) wall returns None tuple - fall back
        # to treating the wall as one open span.
        if gap_start is None:
            gap_start = 0.0
            gap_end = wall_geo.get_input('Length')
            snap_x = max(gap_start, cursor_x - self._cabinet_width / 2)

        # Per-side placement hold-off: hold cabinets back from doors /
        # windows, open wall ends, and outside corners by the scene
        # default (inside corners run flush). The TRUE gap is snapshotted
        # for the offset path so an arrow-key offset reads from the real
        # edge (overriding the hold-off on that side); the live snap / fill
        # below operates on the held-off span.
        holdoff_amt = context.scene.hb_face_frame.cabinet_placement_holdoff
        self._left_holdoff, self._right_holdoff = self.compute_gap_holdoffs(
            wall, gap_start, gap_end, holdoff_amt,
            place_on_front=self._place_on_front,
            wall_thickness=wall_thickness,
            object_z_start=cage_obj.location.z,
            object_height=cabinet_height,
        )

        # Snapshot the TRUE gap so offset typing can re-derive placement
        # without re-detecting the gap. Tracked on self so a subsequent
        # MOUSEMOVE-driven call refreshes the boundaries naturally
        # while the cabinet is still cursor-following (no lock yet).
        self._gap_left_boundary = gap_start
        self._gap_right_boundary = gap_end
        self._gap_wall = wall

        # If the user has typed an offset, hand off to the offset path.
        # That path measures from the true boundaries and re-applies the
        # hold-off only on the side the user did NOT type.
        if self._left_offset is not None or self._right_offset is not None:
            self._gap_snap = None
            self._reposition_with_offsets(context)
            return

        # Corner-sink snap: placing the standard Sink with the cursor
        # near a wall END (and the gap actually reaching that end) snaps
        # the preview to a 45-degree voided corner sink across the
        # corner. Same engage/release hysteresis idea as the other
        # snaps; while snapped the width is fixed (fill restored on
        # release, mirroring the center-on-window snap).
        if self.cabinet_name == 'Sink' and self._place_on_front:
            try:
                wall_len = wall_geo.get_input('Length')
            except Exception:
                wall_len = None
            if wall_len is not None:
                engage = units.inch(6.0)
                release = engage + units.inch(2.0)
                near_l = (cursor_x - gap_start) < (
                    release if self._corner_sink_snap == 'LEFT' else engage)
                near_r = (gap_end - cursor_x) < (
                    release if self._corner_sink_snap == 'RIGHT' else engage)
                cs_end = None
                if near_l and gap_start <= 1e-6:
                    cs_end = 'LEFT'
                elif near_r and gap_end >= wall_len - 1e-6:
                    cs_end = 'RIGHT'
                if cs_end is not None:
                    scene_props = context.scene.hb_face_frame
                    if self._fill_mode:
                        self._fill_mode_before_corner_sink = True
                        self._apply_width(scene_props.default_cabinet_width,
                                          fill_mode=False)
                    self._corner_sink_snap = cs_end
                    cs_depth = self._preview_cage.get_input('Dim Y')
                    (csx, csy), cs_rot, _ra, _rb = _corner_sink_layout(
                        wall_len, self._cabinet_width, cs_depth,
                        _corner_sink_pull_out(scene_props, cs_depth),
                        cs_end)
                    cage_obj.location.x = csx
                    cage_obj.location.y = csy
                    cage_obj.rotation_euler = (0.0, 0.0, cs_rot)
                    self._placement_dim_specs = None
                    if context.area is not None:
                        context.area.tag_redraw()
                    return
                if self._corner_sink_snap is not None:
                    self._corner_sink_snap = None
                    cage_obj.rotation_euler = (0.0, 0.0, 0.0)
                    if self._fill_mode_before_corner_sink:
                        self._fill_mode_before_corner_sink = False
                        self._apply_width(
                            max(gap_end - gap_start, units.inch(1.0)),
                            fill_mode=True)

        # Apply the hold-off to the live (cursor-following) span.
        gap_start += self._left_holdoff
        gap_end -= self._right_holdoff
        gap_width = max(gap_end - gap_start, units.inch(1.0))

        # Snap to gap edges or center with a fixed-floor tolerance
        # (so narrow cabinets still get a usable zone) and a small
        # hysteresis band that widens the release threshold once
        # snapped, so movement at the boundary doesn't pop in and
        # out. Disabled in fill mode - that mode pins the cabinet
        # to gap_start by definition. Corner snap takes priority
        # over center when their zones overlap (rare, only in narrow
        # gaps).
        engage_corner = max(self._cabinet_width / 2, units.inch(6.0))
        release_corner = engage_corner + units.inch(1.0)
        engage_center = units.inch(4.0)
        release_center = engage_center + units.inch(1.0)

        left_thresh = release_corner if self._gap_snap == 'LEFT' else engage_corner
        right_thresh = release_corner if self._gap_snap == 'RIGHT' else engage_corner
        center_thresh = release_center if self._gap_snap == 'CENTER' else engage_center

        near_left = (cursor_x - gap_start) < left_thresh
        near_right = (gap_end - cursor_x) < right_thresh
        gap_center = (gap_start + gap_end) / 2
        # Center snap only meaningful when cabinet actually fits with
        # room to spare; otherwise centered placement equals left
        # placement and the snap state would be misleading.
        near_center = (
            abs(cursor_x - gap_center) < center_thresh
            and self._cabinet_width < gap_width
        )

        if self._fill_mode:
            self._gap_snap = None
        elif near_left and near_right:
            # Cursor near both ends in a narrow gap - pick the closer.
            self._gap_snap = (
                'LEFT' if (cursor_x - gap_start) < (gap_end - cursor_x)
                else 'RIGHT'
            )
        elif near_left:
            self._gap_snap = 'LEFT'
        elif near_right:
            self._gap_snap = 'RIGHT'
        elif near_center:
            self._gap_snap = 'CENTER'
        else:
            self._gap_snap = None

        # Center-on-window snap. In fill mode, engaging the snap
        # transitions the cabinet to non-fill at the scene's default
        # width so the centering has a useful effect (a gap-wide
        # cabinet "centered on a window" would still span the gap).
        # Releasing the snap restores fill mode automatically via the
        # _fill_mode_before_center_snap tracker.
        cab_z_start = cage_obj.location.z
        cab_z_end = cab_z_start + cabinet_height
        cs_x, cs_kind, _cs_w = _find_center_snap(
            self.hit_object, wall, {'WINDOW'},
            (cab_z_start, cab_z_end),
        )
        center_snap_x = None
        if cs_kind is not None:
            if self._fill_mode:
                # Transition: remember we were filling, switch to a
                # typed-width-equivalent state at the scene default.
                self._fill_mode_before_center_snap = True
                scene_props = context.scene.hb_face_frame
                _w = (self._source_obj.face_frame_cabinet.width
                      if self._source_obj is not None
                      else scene_props.default_cabinet_width)
                self._apply_width(_w, fill_mode=False)
                # _apply_width updated cabinet_width in place. Refresh
                # our local copy so positioning math sees the new value.
                cabinet_width = self._cabinet_width
                gap_width = max(gap_end - gap_start, units.inch(1.0))
            self._center_snap_state = cs_kind
            center_snap_x = cs_x
            self._gap_snap = None
        else:
            # Snap released. If we entered the snap from fill mode,
            # restore fill mode so the cabinet resumes filling the gap.
            if self._fill_mode_before_center_snap:
                self._fill_mode_before_center_snap = False
                self._apply_width(gap_width, fill_mode=True)
                cabinet_width = self._cabinet_width
            self._center_snap_state = None

        # In fill mode, cabinet width follows the gap. With typed width
        # (fill_mode=False), the user controls the width; gap snap
        # forces the cabinet flush to the chosen end or centered in
        # the gap, otherwise we clamp the cursor-centered position
        # into the gap. Center snap (cursor over a window) takes
        # precedence over both the gap snap and the cursor position.
        if self._fill_mode:
            self._apply_width(gap_width, fill_mode=True)
            placement_x = gap_start
            cabinet_width = gap_width
        else:
            cabinet_width = min(self._cabinet_width, gap_width)
            if center_snap_x is not None:
                # Center cabinet on the snap target, clamped into gap.
                ideal_x = center_snap_x - cabinet_width / 2
                placement_x = max(gap_start, min(ideal_x, gap_end - cabinet_width))
            elif self._gap_snap == 'LEFT':
                placement_x = gap_start
            elif self._gap_snap == 'RIGHT':
                placement_x = gap_end - cabinet_width
            elif self._gap_snap == 'CENTER':
                placement_x = gap_start + (gap_width - cabinet_width) / 2
            else:
                placement_x = max(gap_start, min(snap_x, gap_end - cabinet_width))

        # Position based on which side. The Mirror Y cage extends in -Y
        # from origin (front-side convention). For back-side placement,
        # rotate 180 around Z (cage now extends +Y from origin) and
        # offset Y by wall_thickness. The X offset accounts for the
        # rotation around origin shifting the geometry by total width.
        #
        # Recessed products (recessed medicine cabinet) sink into the wall:
        # the carcass buries into the wall body while the face frame is left
        # PROUD of the wall by its own thickness - the frame's BACK sits flush
        # with the wall face and the frame overlays the wall surface (like a
        # real recessed-med-cab trim). Shift the origin into the wall by the
        # CARCASS depth (box depth minus the face frame). The cage extends -Y
        # from the origin, so +Y on the front side (and wall_thickness - that
        # from the back-face origin) pulls the box in. Clamp to wall thickness
        # so a thin wall can't push the carcass out the far side.
        recess = 0.0
        if self._recess_into_wall:
            fft = getattr(context.scene.hb_face_frame,
                          'ff_face_frame_thickness', units.inch(0.75))
            carcass_depth = max(cabinet_depth - fft, 0.0)
            recess = (min(carcass_depth, wall_thickness)
                      if wall_thickness > 0.0 else carcass_depth)
        if self._place_on_front:
            cage_obj.location.x = placement_x
            cage_obj.location.y = recess
            cage_obj.rotation_euler = (0, 0, 0)
        else:
            cage_obj.location.x = placement_x + cabinet_width
            cage_obj.location.y = wall_thickness - recess
            cage_obj.rotation_euler = (0, 0, math.pi)

        # Refresh the GPU dimension overlay
        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_thickness,
            gap_start, gap_end, placement_x, cabinet_width,
        )
        if context.area is not None:
            context.area.tag_redraw()

    def _position_on_wall_side(self, context, wall):
        """Peninsula placement: the cabinet's end sits flush against the
        wall and the run projects perpendicular into the room.

        Reached from _position_from_hit when the cage carries a
        quarter-turn R rotation and the cursor is on (or near) a wall.
        The cage stays UNPARENTED: wall children are assumed to run
        along the wall everywhere downstream (gap fill, exposure,
        elevations, auto-merge), so a peninsula is modeled like an
        island run that happens to touch the wall.

        Of the two perpendicular orientations, the one closest to the
        R-key angle wins - the facing the user dialed in survives the
        snap. The cabinet's along-wall footprint (its depth) follows
        the cursor and snaps flush to the ends of existing runs on the
        wall via the same side-aware gap lookup ordinary placement
        uses.
        """
        cage_obj = self._preview_cage.obj

        # A peninsula has no wall gap to offset against - release any
        # gap / offset state exactly like going off-wall does.
        if self._gap_wall is not None or self._position_locked:
            self._gap_wall = None
            self._left_offset = None
            self._right_offset = None
            self._position_locked = False
        self._center_snap_state = None
        self._cabinet_snap_side = None
        self._peninsula = True

        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_thickness = wall_geo.get_input('Thickness')
            wall_length = wall_geo.get_input('Length')
        except Exception:
            wall_thickness = 0.0
            wall_length = None

        local_hit = wall.matrix_world.inverted() @ self.hit_location
        cursor_x = local_hit.x
        self._update_place_on_front(context, wall, local_hit.y, wall_thickness)
        # Wall-local Y direction pointing into the room, and the wall
        # face the cabinet end sits flush against.
        room_dir = -1.0 if self._place_on_front else 1.0
        flush_y = 0.0 if self._place_on_front else wall_thickness

        # No gap to fill perpendicular to the wall - fill mode returns
        # to the default width, matching free placement.
        if self._fill_mode:
            scene_props = context.scene.hb_face_frame
            default_w = (self._source_obj.face_frame_cabinet.width
                         if self._source_obj is not None
                         else scene_props.default_cabinet_width)
            self._apply_width(default_w, fill_mode=True)
            self._update_header(context)

        cabinet_width = self._cabinet_width
        cabinet_depth = self._preview_cage.get_input('Dim Y')
        cabinet_height = self._preview_cage.get_input('Dim Z')

        # Pick the perpendicular orientation closest to the R-key angle.
        # theta is the cage rotation relative to the wall; its sign also
        # decides which cabinet end meets the wall below.
        wall_rot_z = wall.matrix_world.to_euler().z
        half_pi = math.pi / 2.0

        def _ang_dist(a, b):
            d = (a - b) % (2.0 * math.pi)
            return min(d, 2.0 * math.pi - d)

        if (_ang_dist(wall_rot_z + half_pi, self._free_rotation_z)
                <= _ang_dist(wall_rot_z - half_pi, self._free_rotation_z)):
            theta = half_pi
        else:
            theta = -half_pi
        # Wall-local Y component of the cabinet's width axis.
        width_dir = 1.0 if theta > 0 else -1.0

        # Mounting height, mirroring free placement (plus the floating-
        # shelf cursor-Z behavior the on-wall path has).
        cabinet_class = types_face_frame.get_cabinet_class(self.cabinet_name)
        cabinet_type = _cabinet_type_for_name(self.cabinet_name)
        if cabinet_type == 'UPPER' or _mounts_as_upper(cabinet_class):
            scene_props = context.scene.hb_face_frame
            cage_z = _upper_mount_z(cabinet_class, scene_props)
        elif self._follow_cursor_z:
            z_in = round(units.meter_to_inch(local_hit.z))
            cage_z = max(0.0, units.inch(z_in))
        else:
            cage_z = self._floor_z

        # Along-wall footprint = the cabinet's DEPTH. The side-aware gap
        # lookup gives run-end snapping and door/window avoidance for
        # free; object_depth is how far we project into the room.
        try:
            result = self.find_placement_gap_by_side(
                wall, cursor_x, cabinet_depth,
                self._place_on_front, wall_thickness,
                object_z_start=cage_z,
                object_height=cabinet_height,
                object_depth=cabinet_width,
                exclude_obj=self._placement_exclusions(cage_obj),
            )
        except Exception:
            result = (None, None, None)
        gap_start, gap_end, span_start = result
        if gap_start is None:
            gap_start = 0.0
            gap_end = (wall_length if wall_length is not None
                       else cursor_x + cabinet_depth)
            span_start = cursor_x - cabinet_depth / 2.0
        max_start = gap_end - cabinet_depth
        if max_start < gap_start:
            # Gap narrower than the footprint - pin to its left edge.
            span_start = gap_start
        else:
            span_start = min(max(span_start, gap_start), max_start)
        span_end = span_start + cabinet_depth

        # Cabinet origin (back-left corner) from the footprint span and
        # orientation. Width runs along wall-local Y: when it points
        # into the room the origin end is the wall end; otherwise the
        # far (room) end holds the origin and x=width meets the wall.
        origin_x = span_start if theta > 0 else span_end
        if width_dir == room_dir:
            origin_y = flush_y
        else:
            origin_y = flush_y + room_dir * cabinet_width

        # The peninsula finalizes unparented (island-like).
        if cage_obj.parent is not None:
            cage_obj.parent = None

        world_origin = wall.matrix_world @ Vector((origin_x, origin_y, 0.0))
        cage_obj.location = (world_origin.x, world_origin.y, cage_z)
        cage_obj.rotation_euler = (0.0, 0.0, wall_rot_z + theta)

        self._placement_dim_specs = self._build_dim_specs_peninsula(
            context, wall, span_start, span_end, gap_start, gap_end,
            flush_y, room_dir, cabinet_height, cage_z)
        if context.area is not None:
            context.area.tag_redraw()

    def _build_dim_specs_peninsula(self, context, wall, span_start,
                                   span_end, gap_start, gap_end,
                                   flush_y, room_dir, cabinet_height,
                                   cage_z):
        """Placement dims for the peninsula case: run width along the
        cabinet (the free-placement dim) plus the along-wall distances
        from the footprint to each end of the wall gap, so the anchor
        point can be judged against the rest of the wall.
        """
        specs = self._build_dim_specs_free(context)
        wm = wall.matrix_world
        unit_settings = context.scene.unit_settings
        # Inset toward the room so the dim clears the wall surface.
        y_dim = flush_y + room_dir * units.inch(2.0)
        z_offset = cage_z + cabinet_height + units.inch(8.0)

        left_offset = span_start - gap_start
        if left_offset > units.inch(0.5):
            s = wm @ Vector((gap_start, y_dim, z_offset))
            e = wm @ Vector((span_start, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, left_offset),
                None,
            ))

        right_offset = gap_end - span_end
        if right_offset > units.inch(0.5):
            s = wm @ Vector((span_end, y_dim, z_offset))
            e = wm @ Vector((gap_end, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, right_offset),
                None,
            ))

        return specs

    def _position_on_island_back(self, context, hit_cab):
        """Place on the back side of a free-standing island run.

        hit_cab is the front-row cabinet whose back face was hit. The
        run is resolved laterally from it (cabinets + appliances that
        share rotation/Z/depth), and the back face of the whole run is
        treated as a single snap surface - the cursor slides along it
        and the cabinet width auto-fills the available gap between
        existing back-row cabinets, bounded by the run's lateral span.

        The placed cabinet is unparented, oriented at the run's
        rotation plus pi around Z, with its back face on the run's
        back-face line. Auto-merge picks up back-row neighbors once
        finalize runs, so multiple back-row cabinets chain into a
        merged back-row run.
        """
        cage_obj = self._preview_cage.obj

        # Going onto a run releases wall-gap state - no longer relevant.
        if self._gap_wall is not None or self._position_locked:
            self._gap_wall = None
            self._left_offset = None
            self._right_offset = None
            self._position_locked = False
        self._center_snap_state = None
        self._cabinet_snap_side = None

        run = _resolve_island_run(
            hit_cab, exclude_obj=self._placement_exclusions(cage_obj))
        run_geo = _compute_run_back_geometry(run)
        if run_geo is None:
            self._position_free(context)
            return
        run_origin, run_axis, run_length, world_z = run_geo
        # A grouped run keeps its back row in the group on commit.
        self._island_back_group = next(
            (o.parent for o in run if _is_free_group(o.parent)), None)

        # Detach cage from any previous parent and put it in world coords.
        if cage_obj.parent is not None:
            world = cage_obj.matrix_world.copy()
            cage_obj.parent = None
            cage_obj.matrix_world = world

        # Cursor in run-signed-offset coordinates. Perp_target stays at
        # zero because the run's back face line passes through run_origin.
        disp = self.hit_location - run_origin
        signed_cursor = disp.x * run_axis.x + disp.y * run_axis.y

        # In fill mode, start from scene default; gap-fit will grow it.
        # With a typed width, the user's value sticks.
        if self._fill_mode:
            scene_props = context.scene.hb_face_frame
            default_w = scene_props.default_cabinet_width
            self._apply_width(default_w, fill_mode=True)

        cabinet_width = self._cabinet_width
        gap_start, gap_end, snap_signed = _find_back_row_gap(
            run_origin, run_axis, run_length, world_z,
            perp_target=0.0,
            signed_cursor=signed_cursor,
            object_width=cabinet_width,
            exclude_obj=self._placement_exclusions(cage_obj),
        )

        # Width auto-fits to fill the gap (matches wall-snap behavior).
        gap_width = max(gap_end - gap_start, units.inch(1.0))
        if self._fill_mode:
            self._apply_width(gap_width, fill_mode=True)
            cabinet_width = self._cabinet_width
            snap_signed = gap_start  # flush to gap's left edge
            self._update_header(context)

        # Rotation: run direction reversed (pi around Z relative to the
        # run's own rotation). atan2 gives the run's world Z angle.
        run_rot_z = math.atan2(run_axis.y, run_axis.x)
        cage_rot_z = run_rot_z + math.pi

        # Origin position: back-left corner in cabinet local frame, which
        # for a pi-rotated cage sits at signed offset (snap + width) along
        # the run axis from run_origin, on the back-face line (perp = 0).
        cage_origin_signed = snap_signed + cabinet_width
        cage_world = (
            run_origin
            + cage_origin_signed * run_axis
        )

        cage_obj.location = cage_world
        cage_obj.rotation_euler = (0.0, 0.0, cage_rot_z)

        # Track that we're in back-of-run mode so finalize stays
        # unparented and any subsequent off-back move resets state.
        self._gap_wall = None  # not a wall
        self._placement_dim_specs = []  # dim overlay TBD

        if context.area is not None:
            context.area.tag_redraw()

    def _apply_facing_placement(self, context, front_center,
                                front_dir, width_dir, floor_z):
        """Place the sink cage facing a surface: laterally centered on
        front_center, rotated so its front points at -front_dir, and set
        back so 48" of clear floor separates the two front faces. Shared
        by the range-facing and bay-facing snaps.

        front_dir / width_dir are the faced object's world -Y (front)
        and +X (width) axes; front_center is the point on the faced
        front face at the chosen lateral center, at floor level.
        """
        cage_obj = self._preview_cage.obj

        # Off-wall placement: drop any wall-gap / offset / snap state.
        if self._gap_wall is not None or self._position_locked:
            self._gap_wall = None
            self._left_offset = None
            self._right_offset = None
            self._position_locked = False
        self._center_snap_state = None
        self._cabinet_snap_side = None

        # Detach the cage from any previous parent into world coords.
        if cage_obj.parent is not None:
            world = cage_obj.matrix_world.copy()
            cage_obj.parent = None
            cage_obj.matrix_world = world

        gap = context.scene.hb_face_frame.island_aisle_width
        sink_w = self._cabinet_width
        sink_d = self._cabinet_depth

        # Sink origin = back-left-floor corner. front_dir * (gap +
        # sink_d) sets the sink's own front face one aisle width off the
        # faced front face; width_dir * sink_w/2 re-centers the sink's
        # mid-width onto front_center (the sink's local +X runs opposite
        # width_dir once rotated, so the two cancel exactly).
        sink_loc = (
            front_center
            + front_dir * (gap + sink_d)
            + width_dir * (sink_w / 2.0)
        )
        sink_loc.z = floor_z

        # Face the surface: the cage's -Y must point at -front_dir.
        cage_rot_z = math.atan2(-front_dir.x, front_dir.y)

        cage_obj.location = sink_loc
        cage_obj.rotation_euler = (0.0, 0.0, cage_rot_z)

        self._gap_wall = None  # not a wall
        self._placement_dim_specs = []  # dim overlay TBD

        if context.area is not None:
            context.area.tag_redraw()

    def _position_facing_range(self, context, range_obj):
        """Place the sink facing a Range across the island aisle, centered on
        the range's width. range_obj is the Range appliance under the
        cursor.
        """
        range_geo = hb_types.GeoNodeObject(range_obj)
        range_w = range_geo.get_input('Dim X') or 0.0
        range_d = range_geo.get_input('Dim Y') or 0.0
        front_dir, width_dir = _facing_axes(range_obj)
        # Center of the range's front face, at floor level.
        front_center = range_obj.matrix_world @ Vector(
            (range_w / 2.0, -range_d, 0.0))
        self._apply_facing_placement(
            context, front_center, front_dir, width_dir,
            range_obj.matrix_world.translation.z)

    def _position_facing_bay(self, context, cab_obj, bay_obj):
        """Place the cage facing a face frame cabinet across the island
        aisle, centered on bay_obj. bay_obj is the bay cage under the
        cursor, or None to center on the cabinet as a whole. Used by the
        Sink (automatic) and by any cabinet once rotated with R (opt-in,
        island-style).

        The aisle is measured to the cabinet's front face; only the
        lateral center comes from the bay.
        """
        cab_geo = hb_types.GeoNodeObject(cab_obj)
        cab_d = cab_geo.get_input('Dim Y') or 0.0
        front_dir, width_dir = _facing_axes(cab_obj)

        # Lateral center: the bay's mid-width in cabinet-local X, or the
        # cabinet's own mid-width when the cursor isn't over a bay.
        if bay_obj is not None:
            bay_w = hb_types.GeoNodeObject(bay_obj).get_input('Dim X') or 0.0
            bay_center_world = bay_obj.matrix_world @ Vector(
                (bay_w / 2.0, 0.0, 0.0))
            center_x = (cab_obj.matrix_world.inverted()
                        @ bay_center_world).x
        else:
            cab_w = cab_geo.get_input('Dim X') or 0.0
            center_x = cab_w / 2.0

        front_center = cab_obj.matrix_world @ Vector(
            (center_x, -cab_d, 0.0))
        self._apply_facing_placement(
            context, front_center, front_dir, width_dir,
            cab_obj.matrix_world.translation.z)

    def _position_free(self, context):
        """Drop the cage at the world hit point, snapping flush to an
        existing off-wall cabinet's edge if the cursor is over one.
        """
        # Off-wall also releases the corner-sink snap.
        if getattr(self, '_corner_sink_snap', None) is not None:
            self._corner_sink_snap = None
            self._preview_cage.obj.rotation_euler = (0.0, 0.0, 0.0)
        # Going off-wall releases any offset lock - the gap reference
        # is gone, so the cabinet returns to cursor-following.
        if self._gap_wall is not None or self._position_locked:
            self._gap_wall = None
            self._left_offset = None
            self._right_offset = None
            self._position_locked = False
        # Center snap is wall-bound; clear it whenever we go off-wall.
        self._center_snap_state = None

        cage_obj = self._preview_cage.obj

        # Cabinet-to-cabinet snap detection. detect_cabinet_snap_target
        # walks via find_cabinet_bp, which terminates the parent chain
        # at IS_WALL_BP - so wall-parented cabinets aren't returned as
        # snap targets when the hit is on a deep child part.
        snap_target, snap_side = self.detect_cabinet_snap_target(
            self.hit_object, self.hit_location)
        # Wall-mounted corner cabinets are excluded by find_cabinet_bp
        # (it stops at IS_WALL_BP). Resolve one here so a peninsula run
        # can snap off its projecting return; ordinary wall cabinets are
        # still skipped (the helper accepts only corner cabinets).
        if snap_target is None:
            snap_target, snap_side = _corner_snap_target_under_cursor(
                self.hit_object, self.hit_location)
        if snap_target is cage_obj:
            snap_target = None
            snap_side = None
        self._cabinet_snap_side = snap_side

        # Detach from any wall parent before repositioning
        if cage_obj.parent is not None:
            world = cage_obj.matrix_world.copy()
            cage_obj.parent = None
            cage_obj.matrix_world = world

        # In fill mode, off-wall placement returns the cage to the
        # scene default width. With a typed width, the user's value
        # sticks and we don't touch _cabinet_width.
        if self._fill_mode:
            scene_props = context.scene.hb_face_frame
            default_w = (self._source_obj.face_frame_cabinet.width
                         if self._source_obj is not None
                         else scene_props.default_cabinet_width)
            self._apply_width(default_w, fill_mode=True)
            self._update_header(context)

        cabinet_type = _cabinet_type_for_name(self.cabinet_name)

        snap_result = None
        if snap_target is not None and snap_side is not None:
            if _is_corner_cabinet(snap_target):
                # Corner cabinets continue a run off a return (arm), not
                # off a bounding-box face. LEFT pivots 90 CCW down the
                # -Y arm; RIGHT keeps orientation and butts to the +X
                # arm end. Both are world-space, so this works for a
                # free-standing OR wall-mounted corner (peninsula).
                if snap_side == 'LEFT':
                    snap_result = _compute_corner_left_snap_transform(
                        snap_target, self._cabinet_width)
                else:
                    snap_result = _compute_corner_right_snap_transform(
                        snap_target, self._cabinet_width)
            else:
                snap_result = self.compute_cabinet_snap_transform(
                    snap_target, snap_side, self._cabinet_width)

        if snap_result is not None:
            new_loc, new_rot = snap_result
            cage_obj.location = new_loc
            cage_obj.rotation_euler = new_rot
            # Z override: uppers go to scene default; others inherit
            # the snap target's Z so a row stays at one height.
            _cls = types_face_frame.get_cabinet_class(self.cabinet_name)
            if cabinet_type == 'UPPER' or _mounts_as_upper(_cls):
                scene_props = context.scene.hb_face_frame
                cage_obj.location.z = _upper_mount_z(_cls, scene_props)
            else:
                # World Z, not local: a wall-mounted corner cabinet's
                # location.z is wall-local, so a row off it would inherit
                # the wrong height. matrix_world folds in the parent.
                cage_obj.location.z = snap_target.matrix_world.translation.z
        else:
            self._cabinet_snap_side = None
            cage_obj.location.x = self.hit_location.x
            cage_obj.location.y = self.hit_location.y
            if cabinet_type != 'UPPER' and not _mounts_as_upper(
                    types_face_frame.get_cabinet_class(self.cabinet_name)):
                # Floor cabinets sit on the floor. Use the floor reference,
                # not the raycast hit Z: in a non-plan view the hit is on a
                # vertical surface at the cursor's screen height, which would
                # float the cabinet up off the floor.
                cage_obj.location.z = self._floor_z
            # Free placement honors the R-key rotation (90 deg steps).
            cage_obj.rotation_euler = (0, 0, self._free_rotation_z)

        self._placement_dim_specs = self._build_dim_specs_free(context)
        if context.area is not None:
            context.area.tag_redraw()

    # ---------------- offset-driven positioning ----------------

    def _handle_offset_arrow(self, context, side):
        """Start (or switch) typing a gap-edge offset.

        Front-side: LEFT arrow types the left offset, RIGHT the right.
        Back-side: meanings flip because the wall is rotated 180 from
        the user's point of view - the leftmost cabinet edge is on the
        viewer's right.

        Switching sides mid-typing commits the in-flight value before
        flipping the target so partial input isn't lost.
        """
        if (side == 'LEFT') == self._place_on_front:
            target = hb_placement.TypingTarget.OFFSET_X
        else:
            target = hb_placement.TypingTarget.OFFSET_RIGHT

        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.typed_value:
                # Commit the current side's value, then keep typing on
                # the new side (apply_typed_value calls stop_typing,
                # which on_typed_value_changed expects we re-enter).
                self.apply_typed_value()
            self.placement_state = hb_placement.PlacementState.TYPING
            self.typed_value = ""
            self.typing_target = target
        else:
            self.start_typing(target)

        self._update_header(context)

    def _reposition_with_offsets(self, context):
        """Place the cage using the stored gap and the active offsets.

        Each offset pins the corresponding cabinet edge: left_offset
        anchors the cabinet's left edge to gap_left + offset; right_offset
        anchors the cabinet's right edge to gap_right - offset. With both
        set, both edges are pinned and the cabinet width is derived.

        In fill mode without both offsets, the cabinet fills whatever the
        offset leaves of the gap (one edge pinned, the other at the gap
        boundary). With a typed width, the cabinet keeps its width and
        slides so the pinned edge is at the offset position - this is
        what avoids the "jump to gap_left when right-typing" behavior of
        a naive shrink-from-left implementation.
        """
        wall = self._gap_wall
        if wall is None or self._preview_cage is None:
            return

        cage_obj = self._preview_cage.obj
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_thickness = wall_geo.get_input('Thickness')
        except Exception:
            wall_thickness = 0.0

        has_left = self._left_offset is not None
        has_right = self._right_offset is not None
        # _gap_*_boundary are the TRUE wall / opening edges. A side the
        # user typed is measured from the true edge (its placement
        # hold-off is overridden by the explicit offset); a side the
        # user did NOT type keeps its default hold-off, so the cabinet
        # still stands off a door / window / open end / outside corner.
        left_holdoff = getattr(self, '_left_holdoff', 0.0)
        right_holdoff = getattr(self, '_right_holdoff', 0.0)
        full_left = self._gap_left_boundary + (0.0 if has_left else left_holdoff)
        full_right = self._gap_right_boundary - (0.0 if has_right else right_holdoff)
        min_w = units.inch(1.0)

        if has_left and has_right:
            cab_left = full_left + self._left_offset
            cab_right = full_right - self._right_offset
            cabinet_width = max(cab_right - cab_left, min_w)
            placement_x = cab_left
        elif has_left:
            placement_x = full_left + self._left_offset
            available = max(full_right - placement_x, min_w)
            if self._fill_mode:
                cabinet_width = available
            else:
                # Typed width is honored EXACTLY: pin the left edge at the
                # offset and keep the user's width even when the gap is too
                # narrow. They asked for that width, so don't silently
                # shrink it to fit (was min(width, available)).
                cabinet_width = max(self._cabinet_width, min_w)
        else:  # has_right
            cab_right = full_right - self._right_offset
            available = max(cab_right - full_left, min_w)
            if self._fill_mode:
                cabinet_width = available
                placement_x = full_left
            else:
                # Pin the right edge at the offset, keep the typed width
                # (extends left past the gap if too narrow) - see above.
                cabinet_width = max(self._cabinet_width, min_w)
                placement_x = cab_right - cabinet_width

        # Resize the cage. _apply_width is the right hook in fill mode
        # (it preserves _fill_mode=True). In non-fill mode we update
        # cage geometry inline so we don't trip _apply_width's typed-
        # width re-position path - we're already positioning here.
        if self._fill_mode:
            self._apply_width(cabinet_width, fill_mode=True)
        elif abs(cabinet_width - self._cabinet_width) > 1e-5:
            self._cabinet_width = cabinet_width
            if self._auto_bay_qty:
                new_qty = _auto_bay_qty(cabinet_width)
                if new_qty != self.bay_qty:
                    self.bay_qty = new_qty
            self._update_cage()

        if self._place_on_front:
            cage_obj.location.x = placement_x
            cage_obj.location.y = 0
            cage_obj.rotation_euler = (0, 0, 0)
        else:
            cage_obj.location.x = placement_x + cabinet_width
            cage_obj.location.y = wall_thickness
            cage_obj.rotation_euler = (0, 0, math.pi)

        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_thickness,
            self._gap_left_boundary, self._gap_right_boundary,
            placement_x, cabinet_width,
        )
        # Offset typing repositions without passing through
        # _position_from_hit, so the arrow refreshes here too.
        self._facing_arrow_segments = self._build_facing_arrow()
        if context.area is not None:
            context.area.tag_redraw()

    # ---------------- facing arrow ----------------

    def _build_facing_arrow(self):
        """World-space line segments for the GPU arrow that points out
        the cage's front (local -Y) during placement, so the facing is
        readable in every positioning state - most usefully rotated free
        placement, peninsula, island-back and facing-bay, where the
        front isn't implied by a wall. Drawn by the shared placement-dim
        handler; same shaft + head construction as the corner operator's
        arrow.

        Composed from matrix_basis rather than matrix_world: we're
        called right after positioning set location / rotation, and
        matrix_world is depsgraph-stale within the same call (the
        corner operator hit this as an arrow lagging one mousemove).

        Returns [(start, end), ...] Vectors, or None to draw nothing.
        """
        if self._preview_cage is None:
            return None
        cage_obj = self._preview_cage.obj
        w = self._cabinet_width
        try:
            d = self._preview_cage.get_input('Dim Y')
            h = self._preview_cage.get_input('Dim Z')
        except Exception:
            return None
        if w <= 0 or d <= 0:
            return None

        local_base = Vector((w / 2.0, -d / 2.0, h / 2.0))
        m = hb_placement.pending_world_matrix(cage_obj)
        base = m @ local_base
        dir_w = m.to_3x3() @ Vector((0.0, -1.0, 0.0))
        dir_w.z = 0.0
        if dir_w.length < 1e-6:
            return None
        dir_w.normalize()

        # Depth-driven, not width-driven: from the plan centre the tip
        # then always lands just past the front face, and a gap-filling
        # cabinet (10' wide) doesn't grow a room-sized arrow. Clamped so
        # shallow uppers stay readable.
        length = min(max(d * 0.75, units.inch(6.0)), units.inch(18.0))
        tip = base + dir_w * length
        perp = Vector((-dir_w.y, dir_w.x, 0.0))
        back = tip - dir_w * (length * 0.28)
        head_w = length * 0.16
        return [
            (base, tip),
            (tip, back + perp * head_w),
            (tip, back - perp * head_w),
        ]

    # ---------------- placement dimensions ----------------

    def _build_dim_specs_on_wall(self, context, wall, wall_thickness,
                                 gap_start, gap_end,
                                 placement_x, cabinet_width):
        """Build placement-dim specs for the wall case.

        Coordinates are wall-local (cage is wall-parented); the wall
        matrix maps each endpoint into world space for the drawer.
        Total-width dim sits 4" above the cabinet top; left/right
        offset dims sit 8" above to keep them clear of the total.
        """
        cage_obj = self._preview_cage.obj
        cabinet_height = self._preview_cage.get_input('Dim Z')
        z_top = cage_obj.location.z + cabinet_height
        z_total = z_top + units.inch(4.0)
        z_offset = z_top + units.inch(8.0)

        # Inset toward the room so the dim line is visible from a
        # typical 3D camera angle (otherwise it sits flush with the
        # wall surface and z-fights).
        if self._place_on_front:
            y_dim = -units.inch(2.0)
        else:
            y_dim = wall_thickness + units.inch(2.0)

        wm = wall.matrix_world
        unit_settings = context.scene.unit_settings
        specs = []

        # Total width - tinted green whenever a snap is active so the
        # user has a clear "this is locked" signal. Either gap snap
        # or center snap (over a window) qualifies. Offset dims go
        # green only for CENTER gap-snap (where their equality IS
        # the snap) and for window snap (the L/R distances are the
        # geometric balance the snap is producing).
        snap_green = (0.30, 0.95, 0.40, 1.0)
        any_snap = self._gap_snap or self._center_snap_state
        total_color = snap_green if any_snap else None
        balanced = (self._gap_snap == 'CENTER') or bool(self._center_snap_state)
        offset_color = snap_green if balanced else None
        s = wm @ Vector((placement_x, y_dim, z_total))
        e = wm @ Vector((placement_x + cabinet_width, y_dim, z_total))
        specs.append(hb_placement.PlacementDimSpec(
            s, e,
            units.unit_to_string(unit_settings, cabinet_width),
            total_color,
        ))

        # Left offset (only if there's room worth annotating)
        left_offset = placement_x - gap_start
        if left_offset > units.inch(0.5):
            s = wm @ Vector((gap_start, y_dim, z_offset))
            e = wm @ Vector((placement_x, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, left_offset),
                offset_color,
            ))

        # Right offset
        right_offset = gap_end - (placement_x + cabinet_width)
        if right_offset > units.inch(0.5):
            s = wm @ Vector((placement_x + cabinet_width, y_dim, z_offset))
            e = wm @ Vector((gap_end, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, right_offset),
                offset_color,
            ))

        # Floating shelf: floor-to-shelf-bottom height plus the clear gap
        # to the nearest shelf above and below (when one overlaps this X
        # span on the same wall side).
        if getattr(self, '_follow_cursor_z', False):
            shelf_z = cage_obj.location.z
            shelf_top = shelf_z + cabinet_height
            if shelf_z > units.inch(0.5):
                x_floor = placement_x - units.inch(2.0)
                fs = wm @ Vector((x_floor, y_dim, 0.0))
                fe = wm @ Vector((x_floor, y_dim, shelf_z))
                specs.append(hb_placement.PlacementDimSpec(
                    fs, fe, units.unit_to_string(unit_settings, shelf_z), None,
                ))

            # Vertical neighbours: nearest floating shelf above and below
            # whose X span overlaps, drawn to the RIGHT so they clear the
            # floor dim. Green to flag the adjacency.
            p_center = placement_x + cabinet_width / 2.0
            x_gap = placement_x + cabinet_width + units.inch(2.0)
            snap_green = (0.30, 0.95, 0.40, 1.0)
            best_below = None  # (gap, top_of_lower, this_bottom)
            best_above = None  # (gap, this_top, bottom_of_upper)
            for sib in wall.children:
                if sib is cage_obj or not sib.get('IS_FLOATING_SHELF'):
                    continue
                sib_back = abs((sib.rotation_euler.z % (2.0 * math.pi)) - math.pi) < 0.1
                if sib_back == self._place_on_front:
                    continue
                sib_w = sib.face_frame_cabinet.width
                sib_center = ((sib.location.x - sib_w / 2.0) if sib_back
                              else (sib.location.x + sib_w / 2.0))
                if abs(sib_center - p_center) >= (sib_w + cabinet_width) / 2.0:
                    continue
                nz0 = sib.location.z
                nz1 = nz0 + sib.face_frame_cabinet.height
                if nz1 <= shelf_z + 1e-6:
                    gap = shelf_z - nz1
                    if best_below is None or gap < best_below[0]:
                        best_below = (gap, nz1, shelf_z)
                elif nz0 >= shelf_top - 1e-6:
                    gap = nz0 - shelf_top
                    if best_above is None or gap < best_above[0]:
                        best_above = (gap, shelf_top, nz0)
            for entry in (best_below, best_above):
                if entry is None:
                    continue
                gap, z_lo, z_hi = entry
                gs = wm @ Vector((x_gap, y_dim, z_lo))
                ge = wm @ Vector((x_gap, y_dim, z_hi))
                specs.append(hb_placement.PlacementDimSpec(
                    gs, ge, units.unit_to_string(unit_settings, gap), snap_green,
                ))

        specs.extend(self._fridge_preview_specs(
            context, wall, wall_thickness, placement_x, cabinet_width))
        return specs

    def _build_dim_specs_free(self, context):
        """Build placement-dim specs for off-wall placement.

        Off-wall there's no gap to annotate - just the total width
        above the cabinet. Tinted green when cabinet-to-cabinet snap
        is active, matching the wall corner / center-snap convention.
        """
        cage_obj = self._preview_cage.obj
        cabinet_height = self._preview_cage.get_input('Dim Z')
        cabinet_width = self._cabinet_width
        z = cabinet_height + units.inch(4.0)

        # Fresh matrix, not matrix_world: a typed width re-snaps the
        # cage right before this runs, and the depsgraph-stale
        # matrix_world would draw the dim over where the cage was.
        m = hb_placement.pending_world_matrix(cage_obj)
        s = m @ Vector((0, 0, z))
        e = m @ Vector((cabinet_width, 0, z))
        snap_color = (
            (0.30, 0.95, 0.40, 1.0) if self._cabinet_snap_side else None
        )
        return [hb_placement.PlacementDimSpec(
            s, e,
            units.unit_to_string(context.scene.unit_settings, cabinet_width),
            snap_color,
        )]

    # ---------------- finalize / cancel ----------------

    def _finalize(self, context):
        """Commit: capture cage transform, delete cage, build real cabinet."""
        self.remove_placement_dim_handler()
        cage_obj = self._preview_cage.obj
        captured_parent = cage_obj.parent
        captured_world = cage_obj.matrix_world.copy()
        captured_local_loc = cage_obj.location.copy()
        captured_local_rot = cage_obj.rotation_euler.copy()
        captured_width = self._cabinet_width
        captured_bay_qty = self.bay_qty

        # An upper dropped across refrigerators, ranges or cooktops:
        # plan the bays around all of them (upper_bay_layout) -- the bay
        # count now, the widths, raises and microwave once the cabinet
        # exists and its style has set the stiles.
        bay_layout = None
        if (getattr(self, '_over_fridge', False)
                and captured_parent is not None
                and captured_parent.get('IS_WALL_BP')):
            try:
                captured_height = hb_types.GeoNodeCage(
                    cage_obj).get_input('Dim Z')
            except Exception:
                captured_height = None
            if captured_height:
                bay_layout = upper_bay_layout.pick(
                    captured_parent, captured_local_loc.x, captured_width,
                    captured_local_loc.y,
                    captured_local_loc.z + captured_height)
                if bay_layout is not None:
                    captured_bay_qty = bay_layout.bay_count

        self._delete_preview()

        if self._source_obj is not None:
            if self.move_source:
                return self._finalize_move(
                    context, captured_parent, captured_world,
                    captured_local_loc, captured_local_rot, captured_width)
            return self._finalize_duplicate(
                context, captured_parent, captured_world,
                captured_local_loc, captured_local_rot, captured_width)

        cls = types_face_frame.get_cabinet_class(self.cabinet_name)
        try:
            cabinet = cls()
            cabinet.create(self.cabinet_name, bay_qty=captured_bay_qty)
        except Exception as e:
            self.report({'ERROR'}, f"Cabinet creation failed: {e}")
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}

        cab_obj = cabinet.obj

        # Floating shelf committed INSIDE a cabinet opening: parent it
        # to the opening cage so it rides the cabinet, size it to the
        # fit the preview showed, and let the host recalc take over the
        # authoritative fit (its interior pass re-fits opening shelves
        # on every cabinet resize). Ends butt the opening sides, so no
        # end panels.
        opening_target = getattr(self, '_opening_target', None)
        if (getattr(self, '_follow_cursor_z', False)
                and opening_target is not None
                and cab_obj.get(types_face_frame.FLOATING_SHELF_TAG)):
            opening, fit_w, fit_d, loc = opening_target
            try:
                opening.name  # raises if the cage was deleted mid-modal
            except ReferenceError:
                opening = None
            if opening is not None:
                cab_obj.parent = opening
                hb_utils.note_parent_change()
                cab_obj.matrix_parent_inverse.identity()
                cab_obj.location = loc
                cab_obj.rotation_euler = (0.0, 0.0, 0.0)
                cab_props = cab_obj.face_frame_cabinet
                cab_props.depth = fit_d
                cab_props.width = fit_w
                sp = cab_obj.floating_shelf
                sp.finish_left = False
                sp.finish_right = False
                host = types_face_frame.find_cabinet_root(opening)
                if host is not None:
                    types_face_frame.recalculate_face_frame_cabinet(host)
                for o in context.selected_objects:
                    o.select_set(False)
                cab_obj.select_set(True)
                context.view_layer.objects.active = cab_obj
                hb_placement.clear_header_text(context)
                self.report(
                    {'INFO'},
                    f"Placed {self.cabinet_name} in {opening.name} "
                    f"({fit_w * 39.37008:.1f}\" wide)")
                return {'FINISHED'}

        # Wood top committed ON a cabinet: parent to that cabinet so it
        # rides along, sized to the cabinet plus the overhangs. The
        # anchor parenting is what the right-click overhang options
        # refit against.
        top_target = getattr(self, '_top_target', None)
        if (getattr(self, '_snap_cab_top', False)
                and top_target is not None
                and cab_obj.get(types_face_frame.WOOD_TOP_TAG)):
            anchor, fit_w, fit_d, loc = top_target
            try:
                anchor.name
            except ReferenceError:
                anchor = None
            if anchor is not None:
                cab_obj.parent = anchor
                hb_utils.note_parent_change()
                cab_obj.matrix_parent_inverse.identity()
                cab_obj.location = loc
                cab_obj.rotation_euler = (0.0, 0.0, 0.0)
                # Once parented, rebuild() sizes from the anchor plus
                # the propgroup overhangs (the same numbers the preview
                # showed) and keeps tracking overhang edits.
                cabinet.rebuild()
                for o in context.selected_objects:
                    o.select_set(False)
                cab_obj.select_set(True)
                context.view_layer.objects.active = cab_obj
                hb_placement.clear_header_text(context)
                self.report(
                    {'INFO'},
                    f"Placed {self.cabinet_name} on {anchor.name} "
                    f"({fit_w * 39.37008:.1f}\" wide)")
                return {'FINISHED'}

        if captured_parent is not None:
            cab_obj.parent = captured_parent
            hb_utils.note_parent_change()
            cab_obj.matrix_parent_inverse.identity()
            cab_obj.location = captured_local_loc
            cab_obj.rotation_euler = captured_local_rot
        else:
            cab_obj.matrix_world = captured_world
            _join_island_group(
                getattr(self, '_island_back_group', None), cab_obj)

        # Bare parts (Misc Part, etc.) are a lone GeoNodeCutpart with no
        # cabinet cage. None of the carcass / bay / style / merge / corner
        # machinery below applies - and most of it reads
        # cab_obj.face_frame_cabinet, which a bare part doesn't have. Size
        # it via its own GeoNode 'Length' input, select it, and finish here.
        if not cab_obj.get(types_face_frame.TAG_CABINET_CAGE):
            # Width: each bare part maps the cage width to its own GeoNode
            # input ('Length' for the flat Misc Part, 'Width' for the
            # upright Door Part, whose 'Length' is its height).
            if hasattr(cabinet, 'apply_placement_width'):
                cabinet.apply_placement_width(captured_width)
            else:
                cabinet.set_input('Length', captured_width)
            # Orientation: parts that declare a stand rotation (Door)
            # get it composed onto the placement transform so they sit
            # upright wherever they land. The position block above set
            # matrix_basis to the placement; right-multiplying applies
            # the reorient in the part's local space.
            stand = getattr(cabinet, 'placement_stand_rotation', None)
            if stand is not None:
                cab_obj.matrix_basis = cab_obj.matrix_basis @ stand
            for o in context.selected_objects:
                o.select_set(False)
            cab_obj.select_set(True)
            context.view_layer.objects.active = cab_obj
            # Product cages (Support Frame, Half Wall) are the selection
            # target in Cabinets mode, but this branch returns before the
            # cabinet path's mode refresh below - so a fresh drop stayed in
            # its default state, unreachable, until the user left the mode
            # and came back. Direct call rather than the toggle_mode
            # operator: that one deselects everything, and the selection
            # just made is what the properties panel reads.
            ops_cabinet.apply_face_frame_selection_mode(context, cab_obj)
            hb_placement.clear_header_text(context)
            self.report({'INFO'},
                        f"Placed {self.cabinet_name} "
                        f"({captured_width * 39.37008:.1f}\" wide)")
            return {'FINISHED'}

        # Resize to match cage width via the property update callback
        cab_props = cab_obj.face_frame_cabinet
        cab_props.width = captured_width


        # Auto-apply a sensible default bay configuration so cabinets
        # come in populated instead of empty. All bays in a multi-bay
        # cabinet receive the same config; the user changes any of
        # them via the right-click 'Change Bay' menu after.
        bays = sorted(
            [c for c in cab_obj.children if c.get(types_face_frame.TAG_BAY_CAGE)],
            key=lambda c: c.get('hb_bay_index', 0),
        )
        if bays:
            sample_width = bays[0].face_frame_bay.width
            default_config = bay_presets.default_bay_config(
                self.cabinet_name, sample_width
            )
            if default_config is not None:
                # Each apply_bay_preset already suspends internally; nesting
                # the whole loop folds all 8 bays' recalcs (including the
                # per-bay explicit recalc inside apply_bay_preset) into a
                # single recalc at the outer resume.
                with types_face_frame.suspend_recalc():
                    for bay_obj in bays:
                        ops_cabinet.apply_bay_preset(bay_obj, default_config)

        # Auto-merge with an abutting compatible neighbor on the wall.
        # When a merge happens, cab_obj is absorbed and deleted; the
        # neighbor is the survivor that selection should target.
        # A corner-sink commit never merges - the 45-degree cabinet is
        # not collinear with its neighbors; it stamps markers and builds
        # the recess returns instead.
        if (getattr(self, '_corner_sink_snap', None) is not None
                and captured_parent is not None
                and 'IS_WALL_BP' in captured_parent):
            merged_into = None
            _commit_corner_sink(context, cab_obj, captured_parent,
                                self._corner_sink_snap)
        else:
            merged_into = _try_auto_merge_with_neighbor(context, cab_obj)
        selection_target = merged_into if merged_into is not None else cab_obj

        # Refresh side-exposure on the survivor and its immediate L/R
        # neighbors before style application. Sides that just flipped
        # from EXPOSED to UNEXPOSED / PARTIAL need their auto-picked
        # finish type updated; doing it here means the placed cabinet
        # is already in its final visual state by the time the user
        # sees it.
        exposure.mark_leg_floor_auto(selection_target)
        exposure.recalc_with_neighbors(selection_target)

        # Auto-pick a leg product's finish from its placed position:
        # open sides get finished, sides covered by an abutting cabinet
        # / wall don't. The abutment scans read world space through
        # hb_utils.world_matrix, so the just-set parent + location count
        # without a depsgraph pass.
        if selection_target.get('IS_LEG_PRODUCT'):
            selection_target.leg_product.finish_type = \
                exposure.auto_leg_finish_type(selection_target)

        # End shelves open away from the cabinet they were set against,
        # and carry its top rail across.
        if selection_target.get('IS_END_SHELVES'):
            side = exposure.auto_end_shelves_side(selection_target)
            if side is not None:
                selection_target.end_shelves.rounded_side = side
            rail = exposure.auto_end_shelves_rail(selection_target)
            if rail is not None:
                selection_target.end_shelves.top_rail_height = rail

        # Auto-set a floating shelf's finished ends: an end gets a panel
        # when it's exposed, none when a cabinet / wall abuts it.
        if selection_target.get('IS_FLOATING_SHELF'):
            fl, fr = exposure.auto_floating_shelf_finish(selection_target)
            sp = selection_target.floating_shelf
            sp.finish_left = fl
            sp.finish_right = fr
            # Placed into a corner against a shelf on the other wall:
            # the pair miters into one L.
            types_face_frame.detect_floating_shelf_corners(selection_target)

        # Auto-set a mantle's finished ends the same way: box end panel
        # + crown return when the end is exposed.
        if selection_target.get('IS_MANTLE_PRODUCT'):
            fl, fr = exposure.auto_floating_shelf_finish(selection_target)
            mp = selection_target.mantle_product
            mp.finish_left = fl
            mp.finish_right = fr

        # Auto-set a valance's finished ends the same way: a return
        # panel when the end is exposed, none when a cabinet abuts it.
        if selection_target.get('IS_VALANCE_PRODUCT'):
            fl, fr = exposure.auto_floating_shelf_finish(selection_target)
            vp = selection_target.valance_product
            vp.finish_left = fl
            vp.finish_right = fr

        # Apply the active cabinet style to this fresh placement. Skip
        # when a merge absorbed cab_obj into a neighbor - the survivor
        # keeps its existing style assignment. ensure_default_styles
        # seeds a Default / Slab pair if either collection was empty,
        # so this branch always has something to apply.
        if merged_into is None:
            props_hb_face_frame.ensure_default_styles(context)
            scene_props = props_hb_face_frame.get_style_props(context)
            idx = scene_props.active_cabinet_style_index
            if 0 <= idx < len(scene_props.cabinet_styles):
                active = scene_props.cabinet_styles[idx]
                active.assign_style_to_cabinet(cab_obj)

        # The bay layout over a refrigerator or range is worked out
        # here, AFTER the style has set the real stile widths -- planned
        # against the default stiles, every held bay came out short by
        # the stile difference and the bays no longer added up.
        if merged_into is None and bay_layout is not None:
            bay_plan = bay_layout.plan(cab_props, captured_local_loc.z)
            if bay_plan is None or not bay_layout.apply(
                    cab_obj, bay_plan, microwave=self._range_microwave):
                self.report({'WARNING'},
                            "Couldn't lay the bays out over %s" % ", ".join(
                                f.obj.name for f in bay_layout.features))

        # Align toe-kick setback when this cabinet abuts a BASE/TALL of
        # the opposite type - the deeper one's kick face is brought
        # forward by the depth difference so the run reads as continuous.
        _align_base_tall_toe_kick(selection_target)

        # Active selection (on the survivor)
        for o in context.selected_objects:
            o.select_set(False)
        selection_target.select_set(True)
        context.view_layer.objects.active = selection_target

        try:
            bpy.ops.hb_face_frame.toggle_mode(search_obj_name=selection_target.name)
            selection_target.select_set(True)
            context.view_layer.objects.active = selection_target
        except RuntimeError:
            pass

        # Detect an adjacent perpendicular neighbor at this wall corner.
        # When found, pop the void-amount dialog so the user can configure
        # how the cabinets meet (depth-match vs. fixed void, stile widths).
        # Skipped silently when nothing qualifies - placement just finishes.
        corner_match = _detect_blind_corner_neighbor(selection_target)
        if corner_match is not None:
            (neighbor, blind_side, corner_kind, interior_deg,
             placed_corner_end) = corner_match
            try:
                if corner_kind == 'ANGLED':
                    # Non-square inside corner: let the user choose how the
                    # two cabinets meet (notch both back to the bisector or
                    # leave as-is).
                    bpy.ops.hb_face_frame.set_angled_corner_void_amount(
                        'INVOKE_DEFAULT',
                        angled_cabinet_name=neighbor.name,
                        current_cabinet_name=selection_target.name,
                        meeting_side=blind_side,
                        placed_corner_end=placed_corner_end,
                        corner_angle_deg=interior_deg,
                    )
                else:
                    bpy.ops.hb_face_frame.set_blind_corner_void_amount(
                        'INVOKE_DEFAULT',
                        blind_cabinet_name=neighbor.name,
                        current_cabinet_name=selection_target.name,
                        blind_side=blind_side,
                    )
            except RuntimeError:
                pass

        _auto_detect_stile_types(selection_target)

        hb_placement.clear_header_text(context)
        bay_label = f"{captured_bay_qty} bay" + ("" if captured_bay_qty == 1 else "s")
        self.report({'INFO'},
                    f"Placed {self.cabinet_name} ({bay_label}, "
                    f"{captured_width * 39.37008:.1f}\" wide)")
        return {'FINISHED'}

    def _finalize_move(self, context, captured_parent, captured_world,
                       captured_local_loc, captured_local_rot,
                       captured_width):
        """Commit for move mode: put the SOURCE cabinet where the cage
        landed. Same commit as a duplicate minus the copy - the cabinet
        keeps its identity, so its bays, fronts, style, accessories and
        anything referring to it by name all come along untouched.

        The cabinets it stood between are recalculated too: their facing
        sides were covered a moment ago and are now open.
        """
        src = self._source_obj
        if src is None or src.name not in bpy.data.objects:
            self.report({'ERROR'}, "Cabinet no longer exists")
            self._restore_source()
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}

        # Who it is leaving. Read before the move, recalculated after,
        # or the sides it used to cover stay reading as covered.
        old_left, old_right = exposure._find_immediate_face_frame_neighbors(src)

        self._restore_source()

        if captured_parent is not None:
            src.parent = captured_parent
            hb_utils.note_parent_change()
            src.matrix_parent_inverse.identity()
            src.location = captured_local_loc
            src.rotation_euler = captured_local_rot
        else:
            src.parent = None
            hb_utils.note_parent_change()
            src.matrix_world = captured_world
            _join_island_group(
                getattr(self, '_island_back_group', None), src)

        # Fill-the-gap commit: the same width push a duplicate gets, so
        # dropping it into a gap stretches the bays to suit.
        if abs(captured_width - src.face_frame_cabinet.width) > 1e-5:
            _fill_with_end_shelves(src, captured_width)
        end_shelf_ends.sync(src)

        exposure.recalc_with_neighbors(src)
        for old in (old_left, old_right):
            if old is not None and old is not src and old.name in bpy.data.objects:
                exposure.recalc_cabinet_exposure(old)
        _align_base_tall_toe_kick(src)

        for o in context.selected_objects:
            o.select_set(False)
        src.select_set(True)
        context.view_layer.objects.active = src

        # Corner handling is driven by where it landed, exactly as it is
        # for a fresh placement or a duplicate.
        corner_match = _detect_blind_corner_neighbor(src)
        if corner_match is not None:
            (neighbor, blind_side, corner_kind, interior_deg,
             placed_corner_end) = corner_match
            try:
                if corner_kind == 'ANGLED':
                    bpy.ops.hb_face_frame.set_angled_corner_void_amount(
                        'INVOKE_DEFAULT',
                        angled_cabinet_name=neighbor.name,
                        current_cabinet_name=src.name,
                        meeting_side=blind_side,
                        placed_corner_end=placed_corner_end,
                        corner_angle_deg=interior_deg,
                    )
                else:
                    bpy.ops.hb_face_frame.set_blind_corner_void_amount(
                        'INVOKE_DEFAULT',
                        blind_cabinet_name=neighbor.name,
                        current_cabinet_name=src.name,
                        blind_side=blind_side,
                    )
            except RuntimeError:
                pass

        _auto_detect_stile_types(src)

        hb_placement.clear_header_text(context)
        self.report({'INFO'}, f"Placed {src.name}")
        return {'FINISHED'}

    def _finalize_duplicate(self, context, captured_parent, captured_world,
                            captured_local_loc, captured_local_rot,
                            captured_width):
        """Commit for duplicate mode: deep-copy the source hierarchy at
        the cage transform. The copy keeps every bay config, front, and
        its style, so the fresh-build pipeline (default bay presets,
        active style, auto-merge) is intentionally skipped - only the
        position-driven passes (exposure, toe kick, corner dialog,
        stile detection) run."""
        src = self._source_obj
        if src is None or src.name not in bpy.data.objects:
            self.report({'ERROR'}, "Source cabinet no longer exists")
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}

        try:
            cab_obj = hb_placement.duplicate_object_hierarchy(context, src)
        except Exception:
            cab_obj = None
        if cab_obj is None:
            self.report({'ERROR'}, "Duplicate failed")
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}

        if captured_parent is not None:
            cab_obj.parent = captured_parent
            hb_utils.note_parent_change()
            cab_obj.matrix_parent_inverse.identity()
            cab_obj.location = captured_local_loc
            cab_obj.rotation_euler = captured_local_rot
        else:
            cab_obj.parent = None
            hb_utils.note_parent_change()
            cab_obj.matrix_world = captured_world
            _join_island_group(
                getattr(self, '_island_back_group', None), cab_obj)

        # Mirror before the width push so the fill recalc lays out the
        # already-flipped bay order.
        if self.mirror:
            _mirror_cabinet_config(cab_obj)

        # Fill-the-gap commit: push the gap width through the prop
        # update path so the copied bays stretch proportionally.
        end_shelf_ends.copy_units(src, cab_obj, mirrored=self.mirror)
        if abs(captured_width - cab_obj.face_frame_cabinet.width) > 1e-5:
            _fill_with_end_shelves(cab_obj, captured_width)

        exposure.recalc_with_neighbors(cab_obj)
        _align_base_tall_toe_kick(cab_obj)

        # A copied leg lands somewhere else, so its finished sides follow
        # its new neighbours the way a freshly placed leg's do.
        if cab_obj.get('IS_LEG_PRODUCT'):
            cab_obj.leg_product.finish_type =                 exposure.auto_leg_finish_type(cab_obj)
        # Copied end shelves open away from the cabinet they land against.
        if cab_obj.get('IS_END_SHELVES'):
            side = exposure.auto_end_shelves_side(cab_obj)
            if side is not None:
                cab_obj.end_shelves.rounded_side = side

        for o in context.selected_objects:
            o.select_set(False)
        cab_obj.select_set(True)
        context.view_layer.objects.active = cab_obj

        try:
            bpy.ops.hb_face_frame.toggle_mode(search_obj_name=cab_obj.name)
            cab_obj.select_set(True)
            context.view_layer.objects.active = cab_obj
        except RuntimeError:
            pass

        # Same corner handling as a fresh placement - it's driven by
        # the drop position, not by how the cabinet was built.
        corner_match = _detect_blind_corner_neighbor(cab_obj)
        if corner_match is not None:
            (neighbor, blind_side, corner_kind, interior_deg,
             placed_corner_end) = corner_match
            try:
                if corner_kind == 'ANGLED':
                    bpy.ops.hb_face_frame.set_angled_corner_void_amount(
                        'INVOKE_DEFAULT',
                        angled_cabinet_name=neighbor.name,
                        current_cabinet_name=cab_obj.name,
                        meeting_side=blind_side,
                        placed_corner_end=placed_corner_end,
                        corner_angle_deg=interior_deg,
                    )
                else:
                    bpy.ops.hb_face_frame.set_blind_corner_void_amount(
                        'INVOKE_DEFAULT',
                        blind_cabinet_name=neighbor.name,
                        current_cabinet_name=cab_obj.name,
                        blind_side=blind_side,
                    )
            except RuntimeError:
                pass

        _auto_detect_stile_types(cab_obj)

        hb_placement.clear_header_text(context)
        self.report({'INFO'},
                    ("Duplicated (mirrored) " if self.mirror
                     else "Duplicated ") + src.name)
        return {'FINISHED'}

    def _cancel(self, context):
        self.remove_placement_dim_handler()
        self._delete_preview()
        self._restore_source()
        hb_placement.clear_header_text(context)
        return {'CANCELLED'}

    def _placement_exclusions(self, cage_obj):
        """Objects the gap / collision scans must ignore this frame.

        Always the preview cage. In move mode it also covers the cabinet
        the cage stands in for: that cabinet is still parented to its
        wall while the drag runs, so without this it blocks the very
        span it is being lifted out of - the cabinet reads as its own
        neighbor and the gap it came from measures as full.
        """
        if self.move_source and self._source_obj is not None:
            return (cage_obj, self._source_obj) + tuple(
                u for _side, u in end_shelf_ends.units(self._source_obj))
        wall = cage_obj.parent
        hit = getattr(self, 'hit_location', None)
        if (getattr(self, '_over_fridge', False) and hit is not None
                and wall is not None and wall.get('IS_WALL_BP')):
            # A fresh upper held over a refrigerator short enough to take
            # a raised bay goes over it: that fridge stops blocking, and
            # _finalize lays the bays out on it. Only while the cursor
            # is over the fridge -- beside it, the fridge is a neighbor
            # to butt against as always.
            try:
                top = (cage_obj.location.z
                       + hb_types.GeoNodeCage(cage_obj).get_input('Dim Z'))
            except Exception:
                return (cage_obj,)
            cursor_x = (wall.matrix_world.inverted() @ hit).x
            fridges = [f for f in upper_over_refrigerator.fridges_under(
                           wall, None, None, None, top)
                       if f[1] <= cursor_x <= f[2]]
            return (cage_obj,) + tuple(f[0] for f in fridges)
        return (cage_obj,)

    def _hide_source(self):
        """Take the cabinet being re-placed off screen for the drag,
        remembering what was already hidden so the restore doesn't show
        something the user had hidden themselves."""
        src = self._source_obj
        if src is None:
            return
        self._hidden_source = []
        for obj in [src] + list(src.children_recursive):
            try:
                self._hidden_source.append((obj, obj.hide_get()))
                obj.hide_set(True)
            except RuntimeError:
                pass        # not in this view layer - nothing to hide

    def _restore_source(self):
        for obj, was_hidden in (self._hidden_source or ()):
            try:
                obj.hide_set(was_hidden)
            except (RuntimeError, ReferenceError):
                pass
        self._hidden_source = None

    def _delete_preview(self):
        if self._preview_cage is None:
            return
        try:
            self._delete_object_and_children(self._preview_cage.obj)
        except Exception:
            try:
                bpy.data.objects.remove(self._preview_cage.obj, do_unlink=True)
            except Exception:
                pass
        self._preview_cage = None
        self._array_modifier = None


# ---------------------------------------------------------------------------
# Appliance placement
# ---------------------------------------------------------------------------
# Mirrors the cabinet placement modal but with a fixed-width single
# cage. No bay quantity arrows, no fill mode, no typed width entry.
# Wall snap, gap-edge snap, and cabinet-to-cabinet snap behave the
# same as the cabinet flow.
class hb_face_frame_OT_place_appliance(bpy.types.Operator,
                                       hb_placement.PlacementMixin):
    """Modal: cursor drags an appliance preview cage, click to commit."""
    bl_idname = "hb_face_frame.place_appliance"
    bl_label = "Place Appliance"
    bl_description = (
        "Place an appliance on a wall or on the floor. "
        "Left/Right arrows set gap offset, Esc cancels."
    )
    bl_options = {'REGISTER', 'UNDO'}

    appliance_name: bpy.props.StringProperty(
        name="Appliance Name",
        description="Catalog name of the appliance to place",
        default="",
    )  # type: ignore

    source_name: bpy.props.StringProperty(
        name="Source",
        description="Place a copy of this placed item (a corbel) rather "
                    "than a new one: its size, height and settings",
        default="",
        options={'HIDDEN', 'SKIP_SAVE'},
    )  # type: ignore

    _preview_cage = None
    _source_obj = None              # duplicate mode: item being copied
    _appliance_width: float = 0.0
    _appliance_height: float = 0.0
    _appliance_depth: float = 0.0
    _variable_width: bool = False   # True enables a typed width override
    _place_on_front: bool = True
    _gap_snap = None
    _center_snap_state = None       # None | 'WINDOW' | 'BAY' | 'PRODUCT'
    _cabinet_snap_side = None

    # Gap-relative offset state - same model as the cabinet operator.
    _left_offset: float = None
    _right_offset: float = None
    _gap_left_boundary: float = 0.0
    _gap_right_boundary: float = 0.0
    _gap_wall = None
    _position_locked: bool = False

    # ---------------- invoke / modal ----------------

    def invoke(self, context, event):
        if not self.appliance_name:
            self.report({'WARNING'}, "No appliance name supplied")
            return {'CANCELLED'}
        if self.appliance_name not in types_face_frame.APPLIANCE_NAME_DISPATCH:
            self.report({'WARNING'},
                        f"Unknown appliance: {self.appliance_name}")
            return {'CANCELLED'}

        scene_props = context.scene.hb_face_frame
        self._source_obj = (bpy.data.objects.get(self.source_name)
                            if self.source_name else None)
        if self._source_obj is not None:
            src_cage = hb_types.GeoNodeCage(self._source_obj)
            w, h, d = (src_cage.get_input('Dim X'),
                       src_cage.get_input('Dim Z'),
                       src_cage.get_input('Dim Y'))
        else:
            w, h, d = _appliance_dimensions(scene_props, self.appliance_name)
        self._appliance_width = w
        self._appliance_height = h
        self._appliance_depth = d
        cls = types_face_frame.APPLIANCE_NAME_DISPATCH.get(self.appliance_name)
        self._variable_width = bool(getattr(cls, 'variable_width', False))
        self._place_on_front = True
        self._gap_snap = None
        self._center_snap_state = None
        self._cabinet_snap_side = None

        try:
            self._create_preview_cage(context)
        except Exception as e:
            self.report({'ERROR'}, f"Preview creation failed: {e}")
            return {'CANCELLED'}

        cage_obj = self._preview_cage.obj
        cage_obj.location = context.scene.cursor.location.copy()
        # Override Z for appliances that mount at a fixed height
        # (range hood at the upper-cabinet base). Other appliances
        # follow the cursor Z so the user can rough in shelves /
        # islands at any height.
        z_override = self._z_override(context)
        if z_override is not None:
            cage_obj.location.z = z_override
        # Floor reference for free placement (see place_cabinet): floor
        # appliances always land at Z=0, not the raycast hit Z, which in a
        # non-plan view (front elevation) is the cursor's on-screen height.
        self._floor_z = 0.0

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

    def modal(self, context, event):
        if self._preview_cage is None:
            return self._cancel(context)

        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        # Route typing events through the mixin first so it can own
        # ESC (cancel typing) and ENTER (commit) - otherwise our own
        # ESC would eat the event and cancel the whole modal.
        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        # 'W' starts a typed width override for variable-width
        # appliances (the range hood). Fixed-size appliances ignore it.
        if (event.type == 'W' and event.value == 'PRESS'
                and self._variable_width
                and self.placement_state == hb_placement.PlacementState.PLACING):
            self.start_typing(hb_placement.TypingTarget.WIDTH)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # Bare number keys auto-start typing too; for variable-width
        # appliances get_default_typing_target makes that a width, so
        # the user can drop a range and type its width without W.
        if (event.type in hb_placement.NUMBER_KEYS
                and event.value == 'PRESS'
                and self._variable_width
                and self.placement_state == hb_placement.PlacementState.PLACING):
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._cancel(context)

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            return self._finalize(context)

        # Left/right arrows: type a gap-edge offset. Inert off-wall.
        if event.type == 'LEFT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='LEFT')
            return {'RUNNING_MODAL'}

        if event.type == 'RIGHT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='RIGHT')
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            # Freeze positioning while typing an offset - the live
            # preview from on_typed_value_changed drives the cage and
            # a re-snap here would overwrite it.
            if (self.placement_state == hb_placement.PlacementState.TYPING
                    and self.typing_target in (
                        hb_placement.TypingTarget.OFFSET_X,
                        hb_placement.TypingTarget.OFFSET_RIGHT)):
                return {'RUNNING_MODAL'}

            cage_obj = self._preview_cage.obj
            cage_obj.hide_set(True)
            try:
                self.update_snap(context, event)
            finally:
                cage_obj.hide_set(False)
            self._position_from_hit(context)

        return {'RUNNING_MODAL'}

    def _z_override(self, context):
        """The mounting Z: a copy keeps its source's height above the
        floor; otherwise the appliance's own fixed height, or None."""
        if self._source_obj is not None:
            return self._source_obj.matrix_world.translation.z
        return _appliance_z_location(context.scene.hb_face_frame,
                                     self.appliance_name)

    # ---------------- preview cage ----------------

    def _create_preview_cage(self, context):
        cage = hb_types.GeoNodeCage()
        cage.create('AppliancePlacementPreview')
        cage.set_input('Dim X', self._appliance_width)
        cage.set_input('Dim Y', self._appliance_depth)
        cage.set_input('Dim Z', self._appliance_height)
        cage.set_input('Mirror Y', True)
        cage.obj.display_type = 'WIRE'
        cage.obj.show_in_front = True
        cage.obj['HB_CURRENT_DRAW_OBJ'] = True
        self._preview_cage = cage

    def _update_header(self, context):
        side = "front" if self._place_on_front else "back"
        width_in = self._appliance_width * 39.37008

        if self.placement_state == hb_placement.PlacementState.TYPING:
            typed = self.get_typed_display_string()
            label = {
                hb_placement.TypingTarget.WIDTH: "Width",
                hb_placement.TypingTarget.OFFSET_X: "Offset (←)",
                hb_placement.TypingTarget.OFFSET_RIGHT: "Offset (→)",
            }.get(self.typing_target, "Value")
            hb_placement.draw_header_text(
                context,
                f"{self.appliance_name}  -  {label}: {typed}  -  "
                "Enter: apply   ←/→: switch offset   "
                "Esc: cancel typing   Backspace: delete"
            )
            return

        offset_hint = ""
        if self._left_offset is not None:
            offset_hint += (
                f"  L:{units.unit_to_string(context.scene.unit_settings, self._left_offset)}"
            )
        if self._right_offset is not None:
            offset_hint += (
                f"  R:{units.unit_to_string(context.scene.unit_settings, self._right_offset)}"
            )
        width_key = "   W: width" if self._variable_width else ""
        mount = getattr(self, '_corbel_mount', None)
        if mount is not None:
            snap = getattr(self, '_corbel_snap', None)
            snap_text = {'START': "  (flush with end)",
                         'END': "  (flush with end)",
                         'CENTER': "  (centered)"}.get(snap, "")
            hb_placement.draw_header_text(
                context,
                f"Corbel  -  {corbels.MOUNT_LABELS[mount]}{snap_text}  -  "
                "move over an upper, hood or base back / end   "
                "Click: place   Esc: cancel")
            return
        hb_placement.draw_header_text(
            context,
            f"{self.appliance_name}  -  width: {width_in:.1f}\""
            f"  -  side: {side}{offset_hint}  -  "
            f"←/→: gap offset{width_key}   Click: place   Esc: cancel"
        )

    # ---------------- typed-input handlers ----------------

    def get_default_typing_target(self):
        # Variable-width appliances (the range, the hood) default to
        # WIDTH so a bare number types a width - matching cabinet
        # placement. Fixed-size appliances only type gap offsets,
        # entered explicitly via the arrow keys.
        if self._variable_width:
            return hb_placement.TypingTarget.WIDTH
        return hb_placement.TypingTarget.OFFSET_X

    def on_typed_value_changed(self):
        """Live preview typing - WIDTH resizes the cage; OFFSET_X /
        OFFSET_RIGHT preview a gap-edge offset (apply, render, restore).
        """
        if not self.typed_value:
            return
        parsed = self.parse_typed_distance()
        if parsed is None:
            return
        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed > 0:
                self._apply_appliance_width(parsed)
            return
        if parsed < 0:
            return
        if self._gap_wall is None:
            return
        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            old_val = self._left_offset
            self._left_offset = parsed
            self._reposition_with_offsets(bpy.context)
            self._left_offset = old_val
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            old_val = self._right_offset
            self._right_offset = parsed
            self._reposition_with_offsets(bpy.context)
            self._right_offset = old_val

    def apply_typed_value(self):
        """Commit the typed value on Enter. WIDTH resizes the appliance;
        OFFSET_X / OFFSET_RIGHT lock it to a gap-edge offset.
        """
        parsed = self.parse_typed_distance()
        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed is not None and parsed > 0:
                self._apply_appliance_width(parsed)
            self.stop_typing()
            return
        if (parsed is not None and parsed >= 0
                and self._gap_wall is not None):
            if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
                self._left_offset = parsed
                self._gap_snap = None
                self._position_locked = True
                self._reposition_with_offsets(bpy.context)
            elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
                self._right_offset = parsed
                self._gap_snap = None
                self._position_locked = True
                self._reposition_with_offsets(bpy.context)
        self.stop_typing()

    def _apply_appliance_width(self, width):
        """Resize the preview cage to a typed width and reposition.
        Reached only for variable-width appliances (the range hood);
        _finalize reads _appliance_width so the placed appliance keeps
        the typed value.
        """
        self._appliance_width = width
        if self._preview_cage is not None:
            self._preview_cage.set_input('Dim X', width)
        self._position_from_hit(bpy.context)

    # ---------------- offset-driven positioning ----------------

    def _handle_offset_arrow(self, context, side):
        """Start (or switch) typing a gap-edge offset.

        Front-side: LEFT arrow types the left offset; back-side flips
        the meaning since the wall is rotated 180 from the user's view.
        """
        if (side == 'LEFT') == self._place_on_front:
            target = hb_placement.TypingTarget.OFFSET_X
        else:
            target = hb_placement.TypingTarget.OFFSET_RIGHT

        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.typed_value:
                self.apply_typed_value()
            self.placement_state = hb_placement.PlacementState.TYPING
            self.typed_value = ""
            self.typing_target = target
        else:
            self.start_typing(target)

        self._update_header(context)

    def _reposition_with_offsets(self, context):
        """Place the cage using stored gap + active offsets.

        Same edge-anchoring semantics as the cabinet operator: each
        offset pins the corresponding edge. Appliances have a fixed
        width, so the cabinet slides rather than shrinks unless the
        offset-adjusted gap is too narrow to fit it.
        """
        wall = self._gap_wall
        if wall is None or self._preview_cage is None:
            return

        cage_obj = self._preview_cage.obj
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_thickness = wall_geo.get_input('Thickness')
        except Exception:
            wall_thickness = 0.0

        full_left = self._gap_left_boundary
        full_right = self._gap_right_boundary
        has_left = self._left_offset is not None
        has_right = self._right_offset is not None
        min_w = units.inch(1.0)

        if has_left and has_right:
            cab_left = full_left + self._left_offset
            cab_right = full_right - self._right_offset
            cabinet_width = max(cab_right - cab_left, min_w)
            placement_x = cab_left
        elif has_left:
            placement_x = full_left + self._left_offset
            # Keep the appliance's full width pinned at the left offset;
            # never shrink it to fit a too-narrow gap (slides, not shrinks).
            cabinet_width = max(self._appliance_width, min_w)
        else:  # has_right
            cab_right = full_right - self._right_offset
            cabinet_width = max(self._appliance_width, min_w)
            placement_x = cab_right - cabinet_width

        if self._place_on_front:
            cage_obj.location.x = placement_x
            cage_obj.location.y = 0
            cage_obj.rotation_euler = (0, 0, 0)
        else:
            cage_obj.location.x = placement_x + cabinet_width
            cage_obj.location.y = wall_thickness
            cage_obj.rotation_euler = (0, 0, math.pi)

        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_thickness,
            self._gap_left_boundary, self._gap_right_boundary,
            placement_x, cabinet_width,
        )
        if context.area is not None:
            context.area.tag_redraw()

    # ---------------- positioning ----------------

    def _update_place_on_front(self, context, wall, local_hit_y, wall_thickness):
        """Front/back side decision with hysteresis. Mirrors the cabinet
        operator's logic - a 1" band keeps the side stable while the
        cursor sits near the wall surface.
        """
        wall_center_y = wall_thickness / 2.0
        region = self.region
        rv3d = region.data if region is not None else None
        if rv3d is None:
            return

        view_z = rv3d.view_matrix[2][2]
        is_plan_view = abs(view_z) > _PLAN_VIEW_THRESHOLD
        if is_plan_view:
            view_origin = view3d_utils.region_2d_to_origin_3d(
                region, rv3d, self.mouse_pos)
            view_dir = view3d_utils.region_2d_to_vector_3d(
                region, rv3d, self.mouse_pos)
            floor_point = intersect_line_plane(
                view_origin,
                view_origin + view_dir * 10000,
                Vector((0, 0, 0)),
                Vector((0, 0, 1)),
            )
            cursor_y = (local_hit_y if floor_point is None
                        else (wall.matrix_world.inverted() @ floor_point).y)
        else:
            cursor_y = local_hit_y

        if cursor_y < wall_center_y - _FRONT_BACK_HYSTERESIS:
            self._place_on_front = True
        elif cursor_y > wall_center_y + _FRONT_BACK_HYSTERESIS:
            self._place_on_front = False

    def _position_from_hit(self, context):
        if self.hit_location is None:
            return
        if (self.appliance_name == "Corbel"
                and self._position_on_product(context)):
            return
        self._corbel_mount = None
        wall = _detect_wall(self, context)
        if wall is not None:
            self._position_on_wall(context, wall)
        else:
            self._position_free(context)

    def _position_on_product(self, context):
        """Corbel over a cabinet or hood: mount it on that product (under
        an upper / hood, or as a countertop support on a base's back or
        end -- see corbels.pick_mount). False when the cursor is not
        over one, so wall / free placement takes over."""
        product = _corbel_mount_product(self.hit_object,
                                        self._preview_cage.obj)
        if product is None:
            return False
        try:
            cage = hb_types.GeoNodeCage(product)
            size = (cage.get_input('Dim X'), cage.get_input('Dim Y'),
                    cage.get_input('Dim Z'))
        except Exception:
            return False
        local_hit = product.matrix_world.inverted() @ self.hit_location
        mount = corbels.pick_mount(
            size, product.matrix_world.translation.z, local_hit)
        if mount is None:
            return False
        matrix, snap = corbels.mount_matrix(
            mount, size,
            (self._appliance_width, self._appliance_depth,
             self._appliance_height),
            local_hit)
        if matrix is None:
            return False

        cage_obj = self._preview_cage.obj
        # On the product's wall when it has one, so the corbel reads as
        # wall-mounted like the product does; never under the product
        # itself (a cabinet's recalc owns its children).
        parent = product.parent
        if parent is not None and not parent.get('IS_WALL_BP'):
            parent = None
        if cage_obj.parent is not parent:
            cage_obj.parent = parent
            cage_obj.matrix_parent_inverse.identity()
        cage_obj.matrix_world = product.matrix_world @ matrix

        self._gap_wall = None
        self._left_offset = None
        self._right_offset = None
        self._gap_snap = None
        self._center_snap_state = None
        if (mount, snap) != (getattr(self, '_corbel_mount', None),
                             getattr(self, '_corbel_snap', None)):
            self._corbel_mount = mount
            self._corbel_snap = snap
            self._update_header(context)
        return True

    def _position_on_wall(self, context, wall):
        cage_obj = self._preview_cage.obj
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_thickness = wall_geo.get_input('Thickness')
        except Exception:
            wall_thickness = 0.0

        if cage_obj.parent is not wall:
            cage_obj.parent = wall
            cage_obj.matrix_parent_inverse.identity()
        # Back on the wall: a mount on a product may have turned it.
        cage_obj.rotation_euler = (0.0, 0.0, 0.0)

        # Re-assert the mounting Z on every wall reposition: floor
        # appliances at wall-local 0, fixed-height ones (range hood) at
        # their configured Z. Without this, a Z picked up during free
        # placement (the cursor's screen height in a front elevation)
        # stuck to the cage when it came back onto the wall. Set before
        # gap detection so collision checks run at the mounted height.
        z_override = self._z_override(context)
        cage_obj.location.z = 0.0 if z_override is None else z_override

        local_hit = wall.matrix_world.inverted() @ self.hit_location
        cursor_x = local_hit.x

        self._update_place_on_front(context, wall, local_hit.y, wall_thickness)

        try:
            result = self.find_placement_gap_by_side(
                wall, cursor_x, self._appliance_width,
                self._place_on_front, wall_thickness,
                object_z_start=cage_obj.location.z,
                object_height=self._appliance_height,
                object_depth=self._appliance_depth,
                exclude_obj=cage_obj,
            )
        except Exception:
            result = (None, None, None)
        gap_start, gap_end, snap_x = result
        if gap_start is None:
            gap_start = 0.0
            gap_end = wall_geo.get_input('Length')
            snap_x = max(gap_start, cursor_x - self._appliance_width / 2)

        gap_width = max(gap_end - gap_start, units.inch(1.0))
        cabinet_width = min(self._appliance_width, gap_width)

        # Snapshot the gap so offset typing can re-derive placement
        # without re-detecting the gap.
        self._gap_left_boundary = gap_start
        self._gap_right_boundary = gap_end
        self._gap_wall = wall

        # Offset override: typed offsets bypass cursor-based snap.
        if self._left_offset is not None or self._right_offset is not None:
            self._gap_snap = None
            self._reposition_with_offsets(context)
            return

        # Same gap-edge / center snap thresholds as cabinet placement.
        engage_corner = max(cabinet_width / 2, units.inch(6.0))
        release_corner = engage_corner + units.inch(1.0)
        engage_center = units.inch(4.0)
        release_center = engage_center + units.inch(1.0)
        left_thresh = release_corner if self._gap_snap == 'LEFT' else engage_corner
        right_thresh = release_corner if self._gap_snap == 'RIGHT' else engage_corner
        center_thresh = release_center if self._gap_snap == 'CENTER' else engage_center

        near_left = (cursor_x - gap_start) < left_thresh
        near_right = (gap_end - cursor_x) < right_thresh
        gap_center = (gap_start + gap_end) / 2
        near_center = (
            abs(cursor_x - gap_center) < center_thresh
            and cabinet_width < gap_width
        )

        if near_left and near_right:
            self._gap_snap = ('LEFT' if (cursor_x - gap_start) <
                              (gap_end - cursor_x) else 'RIGHT')
        elif near_left:
            self._gap_snap = 'LEFT'
        elif near_right:
            self._gap_snap = 'RIGHT'
        elif near_center:
            self._gap_snap = 'CENTER'
        else:
            self._gap_snap = None

        # Center snap. Range Hood mounts above an existing product so
        # it looks for a bay (most-specific) or any cabinet/appliance
        # (PRODUCT). Other appliances center on a window when the
        # cursor is over one.
        if self.appliance_name in RANGE_HOOD_NAMES:
            kinds = {'BAY', 'PRODUCT'}
        else:
            kinds = {'WINDOW'}

        cab_z_start = cage_obj.location.z
        cab_z_end = cab_z_start + self._appliance_height
        cs_x, cs_kind, _cs_w = _find_center_snap(
            self.hit_object, wall, kinds,
            (cab_z_start, cab_z_end),
        )

        if cs_kind is not None:
            self._center_snap_state = cs_kind
            self._gap_snap = None
            ideal_x = cs_x - cabinet_width / 2
            placement_x = max(gap_start,
                              min(ideal_x, gap_end - cabinet_width))
        else:
            self._center_snap_state = None
            if self._gap_snap == 'LEFT':
                placement_x = gap_start
            elif self._gap_snap == 'RIGHT':
                placement_x = gap_end - cabinet_width
            elif self._gap_snap == 'CENTER':
                placement_x = gap_start + (gap_width - cabinet_width) / 2
            else:
                placement_x = max(gap_start,
                                  min(snap_x, gap_end - cabinet_width))

        if self._place_on_front:
            cage_obj.location.x = placement_x
            cage_obj.location.y = 0
            cage_obj.rotation_euler = (0, 0, 0)
        else:
            cage_obj.location.x = placement_x + cabinet_width
            cage_obj.location.y = wall_thickness
            cage_obj.rotation_euler = (0, 0, math.pi)

        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_thickness,
            gap_start, gap_end, placement_x, cabinet_width,
        )
        if context.area is not None:
            context.area.tag_redraw()

    def _position_free(self, context):
        # Going off-wall releases any offset lock (gap reference is gone).
        if self._gap_wall is not None or self._position_locked:
            self._gap_wall = None
            self._left_offset = None
            self._right_offset = None
            self._position_locked = False
        # Center snap is wall-bound; clear it whenever we go off-wall.
        self._center_snap_state = None

        cage_obj = self._preview_cage.obj
        snap_target, snap_side = self.detect_cabinet_snap_target(
            self.hit_object, self.hit_location)
        if snap_target is cage_obj:
            snap_target = None
            snap_side = None
        self._cabinet_snap_side = snap_side

        if cage_obj.parent is not None:
            world = cage_obj.matrix_world.copy()
            cage_obj.parent = None
            cage_obj.matrix_world = world

        snap_result = None
        if snap_target is not None and snap_side is not None:
            if _is_corner_cabinet(snap_target) and snap_side == 'LEFT':
                snap_result = _compute_corner_left_snap_transform(
                    snap_target, self._appliance_width)
            else:
                snap_result = self.compute_cabinet_snap_transform(
                    snap_target, snap_side, self._appliance_width)

        # Appliances that mount at a fixed height (range hood) keep
        # their configured Z when off-wall instead of dropping to the
        # cursor / snap-target Z; that anchor is what makes the hood
        # read as the bay above the range.
        z_override = self._z_override(context)

        if snap_result is not None:
            new_loc, new_rot = snap_result
            cage_obj.location = new_loc
            cage_obj.rotation_euler = new_rot
            if z_override is not None:
                cage_obj.location.z = z_override
            else:
                cage_obj.location.z = snap_target.location.z
        else:
            self._cabinet_snap_side = None
            cage_obj.location = self.hit_location.copy()
            if z_override is not None:
                cage_obj.location.z = z_override
            else:
                # Floor appliances sit on the floor. Use the floor
                # reference, not the raycast hit Z: in a non-plan view the
                # hit is at the cursor's screen height, which floated the
                # appliance up off the floor (see place_cabinet).
                cage_obj.location.z = getattr(self, '_floor_z', 0.0)
            cage_obj.rotation_euler = (0, 0, 0)

        self._placement_dim_specs = self._build_dim_specs_free(context)
        if context.area is not None:
            context.area.tag_redraw()

    def _build_dim_specs_on_wall(self, context, wall, wall_thickness,
                                 gap_start, gap_end,
                                 placement_x, cabinet_width):
        cage_obj = self._preview_cage.obj
        z_top = cage_obj.location.z + self._appliance_height
        z_total = z_top + units.inch(4.0)
        z_offset = z_top + units.inch(8.0)
        if self._place_on_front:
            y_dim = -units.inch(2.0)
        else:
            y_dim = wall_thickness + units.inch(2.0)

        wm = wall.matrix_world
        unit_settings = context.scene.unit_settings
        specs = []
        snap_green = (0.30, 0.95, 0.40, 1.0)
        # Either gap snap or center snap (window / bay / product)
        # tints the total dim. Offset dims tint when the snap is the
        # one that balances them - center-of-gap or any center snap.
        any_snap = self._gap_snap or self._center_snap_state
        balanced = (self._gap_snap == 'CENTER') or bool(self._center_snap_state)
        total_color = snap_green if any_snap else None
        offset_color = snap_green if balanced else None

        s = wm @ Vector((placement_x, y_dim, z_total))
        e = wm @ Vector((placement_x + cabinet_width, y_dim, z_total))
        specs.append(hb_placement.PlacementDimSpec(
            s, e, units.unit_to_string(unit_settings, cabinet_width),
            total_color,
        ))

        left_offset = placement_x - gap_start
        if left_offset > units.inch(0.5):
            s = wm @ Vector((gap_start, y_dim, z_offset))
            e = wm @ Vector((placement_x, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, left_offset),
                offset_color,
            ))

        right_offset = gap_end - (placement_x + cabinet_width)
        if right_offset > units.inch(0.5):
            s = wm @ Vector((placement_x + cabinet_width, y_dim, z_offset))
            e = wm @ Vector((gap_end, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, right_offset),
                offset_color,
            ))
        return specs

    def _build_dim_specs_free(self, context):
        cage_obj = self._preview_cage.obj
        z = self._appliance_height + units.inch(4.0)
        m = hb_placement.pending_world_matrix(cage_obj)
        s = m @ Vector((0, 0, z))
        e = m @ Vector((self._appliance_width, 0, z))
        snap_color = (
            (0.30, 0.95, 0.40, 1.0) if self._cabinet_snap_side else None
        )
        return [hb_placement.PlacementDimSpec(
            s, e,
            units.unit_to_string(context.scene.unit_settings,
                                 self._appliance_width),
            snap_color,
        )]

    # ---------------- finalize / cancel ----------------

    def _finalize(self, context):
        self.remove_placement_dim_handler()
        cage_obj = self._preview_cage.obj
        captured_parent = cage_obj.parent
        captured_world = cage_obj.matrix_world.copy()
        captured_local_loc = cage_obj.location.copy()
        captured_local_rot = cage_obj.rotation_euler.copy()

        self._delete_preview()

        if self._source_obj is not None:
            app_obj = hb_placement.duplicate_object_hierarchy(
                context, self._source_obj)
            if app_obj is None:
                self.report({'ERROR'}, "Duplicate failed")
                hb_placement.clear_header_text(context)
                return {'CANCELLED'}
            return self._finish_placed(
                context, app_obj, captured_parent, captured_world,
                captured_local_loc, captured_local_rot)

        cls = types_face_frame.APPLIANCE_NAME_DISPATCH.get(self.appliance_name)
        if cls is None:
            self.report({'ERROR'}, f"Unknown appliance: {self.appliance_name}")
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}
        appliance = cls()
        if self.appliance_name == "Corbel":
            appliance.style_key = corbel_style_key(context)
        # Apply preview-resolved dims so the final appliance matches
        # the cage the user just placed.
        appliance.width = self._appliance_width
        appliance.height = self._appliance_height
        appliance.depth = self._appliance_depth
        try:
            appliance.create(self.appliance_name)
        except Exception as e:
            self.report({'ERROR'}, f"Appliance creation failed: {e}")
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}
        if self.appliance_name == "Wood Hood":
            _build_placed_wood_hood(appliance.obj)

        return self._finish_placed(
            context, appliance.obj, captured_parent, captured_world,
            captured_local_loc, captured_local_rot)

    def _finish_placed(self, context, app_obj, captured_parent,
                       captured_world, captured_local_loc,
                       captured_local_rot):
        """Drop the new (or copied) item where the preview cage was."""
        if captured_parent is not None:
            app_obj.parent = captured_parent
            hb_utils.note_parent_change()
            app_obj.matrix_parent_inverse.identity()
            app_obj.location = captured_local_loc
            app_obj.rotation_euler = captured_local_rot
        else:
            app_obj.matrix_world = captured_world

        if app_obj.get(corbels.CORBEL_TAG):
            # A corbel is applied to a finished surface, not set beside
            # it, so it leaves neighbouring ends alone. A new one takes
            # the project's finish; a copy keeps its source's.
            if self._source_obj is None:
                types_face_frame.apply_corbel_finish(app_obj)
        else:
            # Refresh exposure on any face-frame cabinet that now abuts
            # the placed appliance. Dishwasher placement is the headline
            # case - adjacent cabinet sides auto-flip to FLUSH_X.
            exposure.recalc_after_appliance_placement(app_obj)
            appliance_geo.seed_on_place(app_obj)

        for o in context.selected_objects:
            o.select_set(False)
        app_obj.select_set(True)
        context.view_layer.objects.active = app_obj

        try:
            bpy.ops.hb_face_frame.toggle_mode(search_obj_name=app_obj.name)
            app_obj.select_set(True)
            context.view_layer.objects.active = app_obj
        except RuntimeError:
            pass

        hb_placement.clear_header_text(context)
        self.report({'INFO'}, f"Placed {self.appliance_name}")
        return {'FINISHED'}

    def _cancel(self, context):
        self.remove_placement_dim_handler()
        self._delete_preview()
        hb_placement.clear_header_text(context)
        return {'CANCELLED'}

    def _delete_preview(self):
        if self._preview_cage is None:
            return
        try:
            self._delete_object_and_children(self._preview_cage.obj)
        except Exception:
            try:
                bpy.data.objects.remove(self._preview_cage.obj, do_unlink=True)
            except Exception:
                pass
        self._preview_cage = None


class hb_face_frame_OT_place_corner_cabinet(bpy.types.Operator,
                                            hb_placement.PlacementMixin):
    """Modal: cursor drags a corner-cabinet preview cage, click to commit.

    Snaps the cabinet to whichever wall corner is closer to the cursor.
    Off-wall, drops at the cursor position with no rotation. Corner
    cabinets take a typed uniform SIZE (width == depth, square plan) but
    no bay count - the dimensions seed from scene corner-size props, and
    the build is always one cabinet at one corner.
    """
    bl_idname = "hb_face_frame.place_corner_cabinet"
    bl_label = "Place Face Frame Corner Cabinet"
    bl_description = (
        "Place a face frame corner cabinet. Snaps to whichever wall "
        "corner is closer to the cursor. Left/Right arrows set gap "
        "offset (disables corner snap). LMB commits, Esc cancels."
    )
    bl_options = {'REGISTER', 'UNDO'}

    cabinet_name: bpy.props.StringProperty(
        name="Cabinet Name",
        description="Corner cabinet type to place",
        default="",
    )  # type: ignore

    # Live state during modal session
    _preview_cage = None
    _cabinet_class = None
    _cabinet_width: float = 0.0
    _cabinet_depth: float = 0.0
    _cabinet_height: float = 0.0
    _corner_side = None  # None | 'LEFT' | 'RIGHT'
    _selected_wall = None

    # Free (peninsula) placement: R cycles the cage through the 4
    # orientations so the open/diagonal face can point any direction.
    # Stored as state because _position_free rewrites the cage rotation
    # every mousemove (a direct mutate would be clobbered next frame).
    # Ignored on-wall, where the wall corner dictates facing.
    _free_rotation_z: float = 0.0
    # World-space line segments [(start, end), ...] for the GPU facing
    # arrow drawn out the open face during free placement; None / empty
    # when on a wall. Read by draw_placement_dimensions.
    _facing_arrow_segments = None
    # On a wall the cabinet follows the cursor and R toggles its rotation
    # in place between the two valid front orientations: 0 deg (False) and
    # -90 deg (True). (Off-wall placement uses the free 4-way
    # _free_rotation_z instead.)
    _wall_flip: bool = False

    # Gap-relative offset state. When an offset is active, corner snap
    # is disabled and the cabinet sits in the free (un-rotated) state
    # at gap_left_boundary + left_offset (or right equivalent).
    _left_offset: float = None
    _right_offset: float = None
    _gap_left_boundary: float = 0.0
    _gap_right_boundary: float = 0.0
    _gap_wall = None
    _position_locked: bool = False

    # ---------------- invoke / modal ----------------

    def invoke(self, context, event):
        if not self.cabinet_name:
            self.report({'WARNING'}, "No cabinet name supplied")
            return {'CANCELLED'}
        cls = types_face_frame.get_cabinet_class(self.cabinet_name)
        if cls is None or not issubclass(
                cls, types_face_frame_corner.CornerFaceFrameCabinet):
            self.report({'WARNING'},
                        f"Not a corner cabinet: {self.cabinet_name}")
            return {'CANCELLED'}
        self._cabinet_class = cls

        scene_props = context.scene.hb_face_frame
        if cls.default_cabinet_type == 'UPPER':
            size = scene_props.upper_inside_corner_size
            height = scene_props.upper_cabinet_height
        elif cls.default_cabinet_type == 'TALL':
            size = scene_props.tall_inside_corner_size
            height = scene_props.tall_cabinet_height
        else:
            size = scene_props.base_inside_corner_size
            height = scene_props.base_cabinet_height
        size = self._stock_size(size)
        self._cabinet_width = size
        self._cabinet_depth = size
        self._cabinet_height = height

        try:
            self._create_preview_cage(context)
        except Exception as e:
            self.report({'ERROR'}, f"Preview creation failed: {e}")
            return {'CANCELLED'}

        cage_obj = self._preview_cage.obj
        cursor_loc = context.scene.cursor.location
        cage_obj.location.x = cursor_loc.x
        cage_obj.location.y = cursor_loc.y
        if _mounts_as_upper(cls):
            cage_obj.location.z = _upper_mount_z(cls, scene_props)
        else:
            cage_obj.location.z = 0.0
        # Floor reference for free placement (see place_cabinet): floor
        # cabinets always seed at Z=0 (the floor), not the raycast hit Z,
        # so they don't float up in a non-plan view (front elevation).
        self._floor_z = 0.0

        self.init_placement(context)
        if self.region is None:
            self._delete_preview()
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        self.register_placement_object(cage_obj)
        self.add_placement_dim_handler(context)

        # Fresh free-placement rotation each session.
        self._free_rotation_z = 0.0
        self._facing_arrow_segments = None
        self._wall_flip = False

        context.window_manager.modal_handler_add(self)
        self._update_header(context)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if self._preview_cage is None:
            return self._cancel(context)

        # Pass through viewport navigation
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        # Route typing events through the mixin first so it owns ESC
        # (cancel typing) and ENTER (commit) without our own ESC
        # handler eating the event.
        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        # A bare number key starts typing the uniform SIZE (the mixin
        # auto-starts toward get_default_typing_target -> WIDTH). This must
        # be routed while in PLACING state; the TYPING block above only
        # fires once typing has already begun, so without this a digit
        # press would never start size typing (offset arrows still work
        # because they call start_typing directly).
        if (event.type in hb_placement.NUMBER_KEYS
                and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            if self.handle_typing_event(event):
                self._update_header(context)
                return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self._cancel(context)

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            return self._finalize(context)

        # 'R' rotates the cabinet's facing. Off-wall (peninsula) it
        # cycles all four 90 deg orientations; on a wall only 0 deg
        # (LEFT corner) and -90 deg (RIGHT corner) are valid on the front,
        # so it toggles between the two ends instead. Re-runs positioning
        # from the last hit so the preview + facing arrow update at once.
        if (event.type == 'R' and event.value == 'PRESS'
                and self.placement_state == hb_placement.PlacementState.PLACING):
            if self._selected_wall is not None:
                # On a wall: flip the rotation in place (0 <-> -90). The
                # cabinet keeps following the cursor; only its facing
                # changes.
                self._wall_flip = not self._wall_flip
            else:
                self._free_rotation_z = (
                    self._free_rotation_z + math.radians(90)) % math.radians(360)
            self._position_from_hit(context)
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # Left/right arrows: type a gap-edge offset. Inert off-wall.
        if event.type == 'LEFT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='LEFT')
            return {'RUNNING_MODAL'}

        if event.type == 'RIGHT_ARROW' and event.value == 'PRESS':
            if self._gap_wall is not None:
                self._handle_offset_arrow(context, side='RIGHT')
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            # Freeze positioning while typing an offset; live preview
            # comes from on_typed_value_changed.
            if (self.placement_state == hb_placement.PlacementState.TYPING
                    and self.typing_target in (
                        hb_placement.TypingTarget.OFFSET_X,
                        hb_placement.TypingTarget.OFFSET_RIGHT)):
                return {'RUNNING_MODAL'}

            cage_obj = self._preview_cage.obj
            cage_obj.hide_set(True)
            try:
                self.update_snap(context, event)
            finally:
                cage_obj.hide_set(False)
            self._position_from_hit(context)

        return {'RUNNING_MODAL'}

    # ---------------- preview / positioning ----------------

    def _create_preview_cage(self, context):
        """Wireframe square cage matching the corner cabinet's outer
        bounding square. Mirror Y so the cage extends -Y from origin
        (matches the cabinet's back-at-origin convention).

        HB_CURRENT_DRAW_OBJ excludes the cage from hb_snap raycasts.
        """
        cage = hb_types.GeoNodeCage()
        cage.create('FaceFrameCornerPlacementPreview')
        cage.set_input('Dim X', self._cabinet_width)
        cage.set_input('Dim Y', self._cabinet_depth)
        cage.set_input('Dim Z', self._cabinet_height)
        cage.set_input('Mirror Y', True)
        cage.obj.display_type = 'WIRE'
        cage.obj.show_in_front = True
        cage.obj['HB_CURRENT_DRAW_OBJ'] = True
        self._preview_cage = cage

    def _position_from_hit(self, context):
        if self.hit_location is None:
            return
        wall = _detect_wall(self, context)
        if wall is not None:
            self._position_on_wall(context, wall)
        else:
            self._position_free(context)

    def _position_on_wall(self, context, wall):
        """Cursor-follow placement along the wall, snap to corners.

        Uses find_placement_gap_by_side for collision detection so
        existing cabinets (and adjacent-wall intrusions) carve the
        gap we work in. Corner snap engages only when the cursor is
        within engage_tol of a wall end AND that end is part of the
        gap (no other cabinet blocking it). Hysteresis on release.

        Corner snap states:
          LEFT  - location.x=0,           rotation_euler.z=0
          RIGHT - location.x=wall_length, rotation_euler.z=-pi/2
          None  - free along wall, no rotation, clamped to gap
        """
        cage_obj = self._preview_cage.obj
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_length = wall_geo.get_input('Length')
            wall_thickness = wall_geo.get_input('Thickness')
        except Exception:
            return

        if cage_obj.parent is not wall:
            cage_obj.parent = wall
            cage_obj.matrix_parent_inverse.identity()

        local_hit = wall.matrix_world.inverted() @ self.hit_location
        cursor_x = local_hit.x

        # Collision-aware gap. Corners are always front-side.
        try:
            result = self.find_placement_gap_by_side(
                wall, cursor_x, self._cabinet_width,
                place_on_front=True,
                wall_thickness=wall_thickness,
                object_z_start=cage_obj.location.z,
                object_height=self._cabinet_height,
                object_depth=self._cabinet_depth,
                exclude_obj=cage_obj,
            )
        except Exception:
            result = (None, None, None)
        gap_start, gap_end, snap_x = result
        if gap_start is None:
            gap_start = 0.0
            gap_end = wall_length
            snap_x = max(gap_start, cursor_x - self._cabinet_width / 2)

        # Snapshot the gap so offset typing can re-derive placement
        # without re-detecting the gap.
        self._gap_left_boundary = gap_start
        self._gap_right_boundary = gap_end
        self._gap_wall = wall

        # Offset override: typed offsets bypass corner snap entirely
        # and place the cabinet in the free (un-rotated) state at
        # gap_start + left_offset.
        if self._left_offset is not None or self._right_offset is not None:
            self._corner_side = None
            self._reposition_with_offsets(context)
            return

        # The corner cabinet FOLLOWS THE CURSOR along the wall; R toggles
        # its rotation in place between the two valid front orientations
        # (0 deg / -90 deg). When the cursor nears a wall end it SNAPS the
        # footprint flush to that corner (like a standard cabinet) - that
        # snap is positional only; the rotation stays whatever R has set.
        #
        # On the front of a wall only 0 and -90 are valid (the perpendicular
        # arm must run along the wall). Corner cabinets are square
        # (Dim X == Dim Y), so the along-wall footprint is identical for
        # both; only the cage origin offset differs:
        #   0 deg : origin is the cabinet's left edge  -> x = placement_x
        #   -90 deg: the body extends LEFT of the origin (right arm swings
        #            into the room, left arm runs back along the wall), so
        #            the origin is the right edge      -> x = placement_x + extent
        gap_width = max(gap_end - gap_start, units.inch(1.0))
        cabinet_extent = min(self._cabinet_width, gap_width)
        placement_x = max(gap_start, min(snap_x, gap_end - cabinet_extent))

        # Corner snap (positional). Engages only when the gap actually
        # reaches that wall end. Hysteresis: a wider release band once
        # snapped so it doesn't chatter at the threshold. _corner_side is
        # the snap indicator (drives the green snap dim); it no longer
        # drives rotation.
        engage_tol = max(self._cabinet_width / 2, units.inch(6.0))
        release_tol = engage_tol + units.inch(2.0)
        left_thresh = release_tol if self._corner_side == 'LEFT' else engage_tol
        right_thresh = release_tol if self._corner_side == 'RIGHT' else engage_tol
        eps = units.inch(0.1)
        near_left = (cursor_x < left_thresh) and (gap_start <= eps)
        near_right = ((cursor_x > wall_length - right_thresh)
                      and (gap_end >= wall_length - eps))
        if near_left and near_right:
            near_left = cursor_x < wall_length / 2
            near_right = not near_left
        if near_left:
            self._corner_side = 'LEFT'
            placement_x = gap_start
        elif near_right:
            self._corner_side = 'RIGHT'
            placement_x = gap_end - cabinet_extent
        else:
            self._corner_side = None

        cage_obj.location.y = 0.0
        if self._wall_flip:
            cage_obj.rotation_euler = (0, 0, math.radians(-90))
            cage_obj.location.x = placement_x + cabinet_extent
        else:
            cage_obj.rotation_euler = (0, 0, 0)
            cage_obj.location.x = placement_x

        if _mounts_as_upper(self._cabinet_class):
            scene_props = context.scene.hb_face_frame
            cage_obj.location.z = _upper_mount_z(self._cabinet_class, scene_props)
        else:
            cage_obj.location.z = 0.0

        self._selected_wall = wall
        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_length,
            gap_start, gap_end, placement_x, cabinet_extent,
        )
        # Show the facing arrow on-wall too, for the snapped corner.
        self._facing_arrow_segments = self._build_facing_arrow(cage_obj)
        if context.area is not None:
            context.area.tag_redraw()

    def _position_free(self, context):
        """Drop the cage at the cursor's hit location (no wall snap)."""
        # Going off-wall releases any offset lock (gap reference is gone).
        if self._gap_wall is not None or self._position_locked:
            self._gap_wall = None
            self._left_offset = None
            self._right_offset = None
            self._position_locked = False

        cage_obj = self._preview_cage.obj
        if cage_obj.parent is not None:
            world = cage_obj.matrix_world.copy()
            cage_obj.parent = None
            cage_obj.matrix_world = world
        self._corner_side = None
        self._selected_wall = None
        self._wall_flip = False

        cage_obj.location.x = self.hit_location.x
        cage_obj.location.y = self.hit_location.y
        if self._cabinet_class.default_cabinet_type != 'UPPER':
            # Floor, not the raycast hit Z (front-elevation views put the
            # hit at the cursor's screen height - see place_cabinet).
            cage_obj.location.z = getattr(self, '_floor_z', 0.0)
        # Honor the R-key facing rotation (90 deg steps).
        cage_obj.rotation_euler = (0, 0, self._free_rotation_z)

        self._placement_dim_specs = self._build_dim_specs_free(context)
        # Facing arrow points out the open/diagonal face; follows the
        # cage rotation we just set.
        self._facing_arrow_segments = self._build_facing_arrow(cage_obj)
        if context.area is not None:
            context.area.tag_redraw()

    def _build_facing_arrow(self, cage_obj):
        """World-space line segments for the GPU arrow that points out the
        cage's open / diagonal face during free placement.

        The corner cabinet's local frame puts the wall corner at the
        origin and the room (open-face) corner at (width, -depth); the
        open face therefore looks out along the (+X, -Y) bisector. We
        anchor the arrow at the plan centre, at mid cabinet height, and
        point it that way - so it rotates with the R-key facing.

        Returns [(start, end), ...] Vectors (shaft + two head segments),
        or None if the direction degenerates.
        """
        w = self._cabinet_width
        d = self._cabinet_depth
        h = self._cabinet_height
        local_base = Vector((w / 2.0, -d / 2.0, h / 2.0))
        local_dir = Vector((w, -d, 0.0))
        if local_dir.length < 1e-6:
            local_dir = Vector((1.0, -1.0, 0.0))

        # Fresh matrix rather than matrix_world: we get here right after
        # setting rotation_euler / location (the R-key bug - the arrow
        # lagged a frame until a mousemove).
        m = hb_placement.pending_world_matrix(cage_obj)
        base = m @ local_base
        dir_w = m.to_3x3() @ local_dir
        dir_w.z = 0.0
        if dir_w.length < 1e-6:
            return None
        dir_w.normalize()

        length = max(w, d) * 0.6
        tip = base + dir_w * length
        # Arrowhead: two short segments swept back from the tip.
        perp = Vector((-dir_w.y, dir_w.x, 0.0))
        back = tip - dir_w * (length * 0.28)
        head_w = length * 0.16
        return [
            (base, tip),
            (tip, back + perp * head_w),
            (tip, back - perp * head_w),
        ]

    # ---------------- placement dimensions ----------------

    def _build_dim_specs_on_wall(self, context, wall, wall_length,
                                 gap_start, gap_end,
                                 placement_x, cabinet_extent):
        """Build dim specs for wall placement.

        Corner-snapped: just the total-width spec, green.
        Free along wall: total + L/R offsets from the gap edges
        (offsets shown only when > 0.5"). Mirrors the regular
        cabinet operator's offset-dim convention so the placement
        story is consistent.
        """
        cage_obj = self._preview_cage.obj
        wm = wall.matrix_world
        unit_settings = context.scene.unit_settings

        z_top = cage_obj.location.z + self._cabinet_height
        z_total = z_top + units.inch(4.0)
        z_offset = z_top + units.inch(8.0)
        y_dim = -units.inch(2.0)

        snapped = self._corner_side is not None
        snap_color = (0.30, 0.95, 0.40, 1.0)
        total_color = snap_color if snapped else None
        specs = []

        # Total width
        s = wm @ Vector((placement_x, y_dim, z_total))
        e = wm @ Vector((placement_x + cabinet_extent, y_dim, z_total))
        specs.append(hb_placement.PlacementDimSpec(
            s, e,
            units.unit_to_string(unit_settings, cabinet_extent),
            total_color,
        ))

        if snapped:
            return specs

        # Free placement: show L/R offsets to gap edges
        left_offset = placement_x - gap_start
        if left_offset > units.inch(0.5):
            s = wm @ Vector((gap_start, y_dim, z_offset))
            e = wm @ Vector((placement_x, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, left_offset),
            ))
        right_offset = gap_end - (placement_x + cabinet_extent)
        if right_offset > units.inch(0.5):
            s = wm @ Vector((placement_x + cabinet_extent, y_dim, z_offset))
            e = wm @ Vector((gap_end, y_dim, z_offset))
            specs.append(hb_placement.PlacementDimSpec(
                s, e, units.unit_to_string(unit_settings, right_offset),
            ))
        return specs

    def _build_dim_specs_free(self, context):
        """Off-wall: a single neutral-color width dim above the cage."""
        cage_obj = self._preview_cage.obj
        z = self._cabinet_height + units.inch(4.0)
        m = hb_placement.pending_world_matrix(cage_obj)
        s = m @ Vector((0, 0, z))
        e = m @ Vector((self._cabinet_width, 0, z))
        return [hb_placement.PlacementDimSpec(
            s, e,
            units.unit_to_string(
                context.scene.unit_settings, self._cabinet_width),
        )]

    def _update_header(self, context):
        if self.placement_state == hb_placement.PlacementState.TYPING:
            typed = self.get_typed_display_string()
            label = {
                hb_placement.TypingTarget.WIDTH: "Size",
                hb_placement.TypingTarget.OFFSET_X: "Offset (←)",
                hb_placement.TypingTarget.OFFSET_RIGHT: "Offset (→)",
            }.get(self.typing_target, "Value")
            hb_placement.draw_header_text(
                context,
                f"{self.cabinet_name}  -  {label}: {typed}  -  "
                "Enter: apply   ←/→: switch offset   "
                "Esc: cancel typing   Backspace: delete"
            )
            return

        offset_hint = ""
        if self._left_offset is not None:
            offset_hint += (
                f"  L:{units.unit_to_string(context.scene.unit_settings, self._left_offset)}"
            )
        if self._right_offset is not None:
            offset_hint += (
                f"  R:{units.unit_to_string(context.scene.unit_settings, self._right_offset)}"
            )
        msg = (f"Place {self.cabinet_name} - move cursor near a wall corner."
               f"{offset_hint}  -  type a size   ←/→: gap offset   "
               f"R: rotate facing   LMB commits, Esc cancels.")
        hb_placement.draw_header_text(context, msg)

    # ---------------- typed-input handlers ----------------

    def get_default_typing_target(self):
        # A bare number types the cabinet's uniform SIZE. Arrows switch
        # the target to a gap-edge offset explicitly (see
        # _handle_offset_arrow), so offset typing still works.
        return hb_placement.TypingTarget.WIDTH

    def _stock_size(self, size):
        """The size this corner cabinet can be placed at: a corner drawer
        cabinet only comes in stock sizes when a library lists them."""
        from .. import corner_drawer_sizes
        if corner_drawer_sizes.applies(self._cabinet_class.default_corner_type):
            return corner_drawer_sizes.nearest(size)
        return size

    def _apply_size(self, size):
        """Set the corner cabinet's uniform footprint on the preview cage.

        Corner cabinets are square in plan, so a typed size drives Dim X
        and Dim Y together (width == depth). The per-arm stub depths
        (left_depth / right_depth) are unaffected. Re-runs positioning so
        the resized cage stays corner-snapped to the cursor's wall corner.
        """
        if size <= 0:
            return
        size = self._stock_size(size)
        self._cabinet_width = size
        self._cabinet_depth = size
        if self._preview_cage is not None:
            self._preview_cage.set_input('Dim X', size)
            self._preview_cage.set_input('Dim Y', size)
        self._position_from_hit(bpy.context)

    def on_typed_value_changed(self):
        """Live preview while typing. WIDTH (the default target) resizes
        the cage to a uniform footprint; OFFSET_X / OFFSET_RIGHT preview a
        gap-edge offset (apply, render, restore - committed only on Enter).
        """
        if not self.typed_value:
            return
        parsed = self.parse_typed_distance()
        if parsed is None or parsed < 0:
            return
        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed > 0:
                self._apply_size(parsed)
            return
        if self._gap_wall is None:
            return
        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            old_val = self._left_offset
            self._left_offset = parsed
            self._reposition_with_offsets(bpy.context)
            self._left_offset = old_val
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            old_val = self._right_offset
            self._right_offset = parsed
            self._reposition_with_offsets(bpy.context)
            self._right_offset = old_val

    def apply_typed_value(self):
        """Commit on Enter. WIDTH sets the uniform footprint size;
        OFFSET_X / OFFSET_RIGHT lock the cabinet at that gap-edge offset.
        """
        parsed = self.parse_typed_distance()
        if self.typing_target == hb_placement.TypingTarget.WIDTH:
            if parsed is not None and parsed > 0:
                self._apply_size(parsed)
        elif (parsed is not None and parsed >= 0
                and self._gap_wall is not None):
            if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
                self._left_offset = parsed
                self._corner_side = None
                self._position_locked = True
                self._reposition_with_offsets(bpy.context)
            elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
                self._right_offset = parsed
                self._corner_side = None
                self._position_locked = True
                self._reposition_with_offsets(bpy.context)
        self.stop_typing()

    # ---------------- offset-driven positioning ----------------

    def _handle_offset_arrow(self, context, side):
        """Start (or switch) typing a gap-edge offset.

        Corner cabinets are always front-side, so no back-side flip
        is needed - LEFT arrow always means left offset.
        """
        if side == 'LEFT':
            target = hb_placement.TypingTarget.OFFSET_X
        else:
            target = hb_placement.TypingTarget.OFFSET_RIGHT

        if self.placement_state == hb_placement.PlacementState.TYPING:
            if self.typed_value:
                self.apply_typed_value()
            self.placement_state = hb_placement.PlacementState.TYPING
            self.typed_value = ""
            self.typing_target = target
        else:
            self.start_typing(target)

        self._update_header(context)

    def _reposition_with_offsets(self, context):
        """Place the cage in free (un-rotated) state at the offset.

        Corner snap is intentionally bypassed - typing an offset is an
        explicit "I want it here" override. Edge-anchoring matches the
        cabinet/appliance operators: left_offset pins the cabinet's
        left edge, right_offset pins the right edge, both pin both.
        Corner cabinets have a fixed extent so they slide rather than
        shrink unless the offset-adjusted gap is narrower.
        """
        wall = self._gap_wall
        if wall is None or self._preview_cage is None:
            return

        cage_obj = self._preview_cage.obj
        try:
            wall_geo = hb_types.GeoNodeWall(wall)
            wall_length = wall_geo.get_input('Length')
        except Exception:
            wall_length = 0.0

        if cage_obj.parent is not wall:
            cage_obj.parent = wall
            cage_obj.matrix_parent_inverse.identity()

        full_left = self._gap_left_boundary
        full_right = self._gap_right_boundary
        has_left = self._left_offset is not None
        has_right = self._right_offset is not None
        min_w = units.inch(1.0)

        if has_left and has_right:
            cab_left = full_left + self._left_offset
            cab_right = full_right - self._right_offset
            cabinet_extent = max(cab_right - cab_left, min_w)
            placement_x = cab_left
        elif has_left:
            placement_x = full_left + self._left_offset
            # Keep the corner cabinet's full extent pinned at the left
            # offset; never shrink it to fit a too-narrow gap.
            cabinet_extent = max(self._cabinet_width, min_w)
        else:  # has_right
            cab_right = full_right - self._right_offset
            cabinet_extent = max(self._cabinet_width, min_w)
            placement_x = cab_right - cabinet_extent

        # Honor the R rotation flip (0 / -90) here too; origin is the left
        # edge at 0 deg, the right edge at -90 deg (the body extends left).
        cage_obj.location.y = 0.0
        if self._wall_flip:
            cage_obj.rotation_euler = (0, 0, math.radians(-90))
            cage_obj.location.x = placement_x + cabinet_extent
        else:
            cage_obj.rotation_euler = (0, 0, 0)
            cage_obj.location.x = placement_x

        if _mounts_as_upper(self._cabinet_class):
            scene_props = context.scene.hb_face_frame
            cage_obj.location.z = _upper_mount_z(self._cabinet_class, scene_props)
        else:
            cage_obj.location.z = 0.0

        self._selected_wall = wall
        self._placement_dim_specs = self._build_dim_specs_on_wall(
            context, wall, wall_length,
            self._gap_left_boundary, self._gap_right_boundary,
            placement_x, cabinet_extent,
        )
        if context.area is not None:
            context.area.tag_redraw()

    # ---------------- finalize / cancel ----------------

    def _finalize(self, context):
        """Commit: capture cage transform, delete cage, build real cabinet."""
        self.remove_placement_dim_handler()
        cage_obj = self._preview_cage.obj
        captured_parent = cage_obj.parent
        captured_world = cage_obj.matrix_world.copy()
        captured_local_loc = cage_obj.location.copy()
        captured_local_rot = cage_obj.rotation_euler.copy()

        self._delete_preview()

        cls = self._cabinet_class
        try:
            cabinet = cls()
            cabinet.create(self.cabinet_name)
        except Exception as e:
            self.report({'ERROR'}, f"Cabinet creation failed: {e}")
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}

        cab_obj = cabinet.obj
        if captured_parent is not None:
            cab_obj.parent = captured_parent
            hb_utils.note_parent_change()
            cab_obj.matrix_parent_inverse.identity()
            cab_obj.location = captured_local_loc
            cab_obj.rotation_euler = captured_local_rot
        else:
            cab_obj.matrix_world = captured_world

        # Push the placement size (uniform width == depth) onto the real
        # cabinet. cabinet.create() sized it from the scene corner-size
        # prop; a typed size lives only on the operator, so apply it here.
        # Fold the two dim writes into a single recalc.
        cab_props = cab_obj.face_frame_cabinet
        with types_face_frame.suspend_recalc():
            cab_props.width = self._cabinet_width
            cab_props.depth = self._cabinet_depth

        # Apply the active cabinet style to this fresh placement -
        # door overlay type, face frame sizes, and (once wired)
        # materials - matching standard cabinet placement.
        # ensure_default_styles seeds a Default style when the
        # collection is empty so there is always one to apply.
        props_hb_face_frame.ensure_default_styles(context)
        scene_props = props_hb_face_frame.get_style_props(context)
        idx = scene_props.active_cabinet_style_index
        if 0 <= idx < len(scene_props.cabinet_styles):
            scene_props.cabinet_styles[idx].assign_style_to_cabinet(cab_obj)

        # Resolve the arm ends the same way a straight placement does:
        # an end nothing meets is open to the room and gets the default
        # finished end, an end a run closes goes back to unfinished -
        # on this cabinet and on the runs it just met.
        exposure.recalc_with_neighbors(cab_obj)

        for o in context.selected_objects:
            o.select_set(False)
        cab_obj.select_set(True)
        context.view_layer.objects.active = cab_obj
        try:
            bpy.ops.hb_face_frame.toggle_mode(search_obj_name=cab_obj.name)
            cab_obj.select_set(True)
            context.view_layer.objects.active = cab_obj
        except RuntimeError:
            pass

        hb_placement.clear_header_text(context)
        side = self._corner_side or 'free'
        self.report({'INFO'}, f"Placed {self.cabinet_name} ({side})")
        return {'FINISHED'}

    def _cancel(self, context):
        self.remove_placement_dim_handler()
        self._delete_preview()
        hb_placement.clear_header_text(context)
        return {'CANCELLED'}

    def _delete_preview(self):
        if self._preview_cage is None:
            return
        try:
            self._delete_object_and_children(self._preview_cage.obj)
        except Exception:
            try:
                bpy.data.objects.remove(self._preview_cage.obj, do_unlink=True)
            except Exception:
                pass
        self._preview_cage = None


def _apply_blind_corner_state(blind_obj, placed_obj, blind_side, *,
                              match_depth, void_amount,
                              blind_stile_width, placed_stile_width,
                              cover_floor=None, cover_ceiling=None):
    """Configure (or RE-configure) a square blind corner pair.

    Width handling is DELTA-based against the HB_BLIND_VOID_* marker on
    the blind cabinet, which records the total reduction this corner has
    already taken out of it: the first application reduces from the
    as-placed width (marker absent = 0) and a later edit moves the blind
    end by the difference only, so the dialog can be re-opened and
    adjusted indefinitely.

    Width reduction and blind state by mode:
      match-depth: shrink so the blind cabinet's exposed end lines up
        flush with the back of the placed cabinet's face frame. No blind
        area remains inside the blind cabinet, so the blind flag goes
        off and no blind panel is rendered.
      void mode: shrink by the user-typed void only. The blind area
        inside the blind cabinet covers the placed cabinet's remaining
        depth minus the face frame thickness.
    """
    blind_props = blind_obj.face_frame_cabinet
    placed_props = placed_obj.face_frame_cabinet
    ff_thickness = placed_props.face_frame_thickness
    depth = placed_props.depth

    if match_depth:
        target_reduction = max(depth - ff_thickness, 0.0)
        new_blind_flag = False
        new_blind_amount = 0.0
    else:
        target_reduction = void_amount
        new_blind_flag = True
        new_blind_amount = max(depth - void_amount - ff_thickness, 0.0)

    marker = ('HB_BLIND_VOID_LEFT' if blind_side == 'LEFT'
              else 'HB_BLIND_VOID_RIGHT')
    prior_reduction = float(blind_obj.get(marker, 0.0))
    delta = target_reduction - prior_reduction

    # Cap the reduction at the current width so the cabinet doesn't
    # collapse below 1" (a sentinel; the user can recover by widening).
    new_blind_width = max(blind_props.width - delta, units.inch(1.0))
    actual_delta = blind_props.width - new_blind_width

    # Stile width: the user enters the EXPOSED amount. The blind end
    # stile tucks its first 0.75" behind the placed cabinet's face
    # frame in BOTH modes -- a void blind and a match-depth corner
    # alike (match-depth parks the blind end exactly at the back of
    # the placed face frame, so the placed corner stile's 0.75" of
    # depth covers the start of the blind stile) -- so the actual
    # width always carries the 0.75" add to keep the exposed amount
    # consistent.
    final_stile_w = blind_stile_width + units.inch(0.75)

    with types_face_frame.suspend_recalc():
        if blind_side == 'LEFT':
            # Shift the origin along the cabinet's own width axis so
            # the right edge stays anchored while the left edge moves
            # away from the corner. For a wall-parented neighbor
            # (rotation 0) this is the plain wall-local X bump; a
            # free-standing peninsula is rotated, so the shift must
            # follow its local +X.
            blind_obj.location += (
                blind_obj.matrix_basis.to_3x3()
                @ Vector((actual_delta, 0.0, 0.0)))
            blind_props.width = new_blind_width
            blind_props.left_stile_type = 'BLIND'
            blind_props.blind_left = new_blind_flag
            blind_props.blind_amount_left = new_blind_amount
            blind_props.left_stile_width = final_stile_w
            # Durable marker: THIS cabinet's LEFT end owns the corner
            # void, and its value is the total reduction taken so far
            # (the delta base for the next edit). Needed because the
            # placed cabinet's corner stile is also typed BLIND below,
            # so stile type alone cannot identify which side of the
            # corner the void sits on.
            blind_obj[marker] = prior_reduction + actual_delta
            placed_props.right_stile_type = 'BLIND'
            # The placed cabinet's corner stile is sized independently
            # from the exposed blind stile (each side of the corner is
            # editable). The default seeds to the same value, so the
            # corner stays symmetric unless the user overrides it.
            placed_props.right_stile_width = placed_stile_width
            # The placed cabinet's RIGHT (corner) side is concealed by
            # the perpendicular blind cabinet's body. Exposure detection
            # only inspects same-wall siblings, so it can't see the
            # perpendicular cover and would leave the side FINISHED -
            # pin it UNFINISHED. Setting the enum also flips
            # right_finish_end_auto off (its update callback), so a
            # later exposure recalc won't re-finish it.
            placed_props.right_finished_end_condition = 'UNFINISHED'
            # Unfinished-against-a-neighbor side takes the 0.25" scribe
            # (the solver reads the typed scribe for UNFINISHED sides).
            placed_props.right_scribe = units.inch(0.25)
        else:  # 'RIGHT'
            # Shrinking from the right edge requires no location
            # shift since the origin sits at the left edge.
            blind_props.width = new_blind_width
            blind_props.right_stile_type = 'BLIND'
            blind_props.blind_right = new_blind_flag
            blind_props.blind_amount_right = new_blind_amount
            blind_props.right_stile_width = final_stile_w
            # See the LEFT-branch note: marks the void owner side.
            blind_obj[marker] = prior_reduction + actual_delta
            placed_props.left_stile_type = 'BLIND'
            # See the LEFT-branch note: the placed corner stile is sized
            # independently from the exposed blind stile width.
            placed_props.left_stile_width = placed_stile_width
            # See the LEFT-branch note: the placed cabinet's LEFT (corner)
            # side is concealed by the blind body; pin it UNFINISHED
            # (also turns left_finish_end_auto off via the callback).
            placed_props.left_finished_end_condition = 'UNFINISHED'
            # See the LEFT-branch note: 0.25" neighbor scribe.
            placed_props.left_scribe = units.inch(0.25)

        # Pair reference so the corner can be re-opened from either
        # cabinet's right-click menu (Blind/Corner Properties...).
        blind_pairs.stamp(blind_obj, blind_side, placed_obj)
        blind_obj.pop(f'HB_BLIND_SOLO_{blind_side}', None)
        _clear_solo_blind(placed_obj,
                          'RIGHT' if blind_side == 'LEFT' else 'LEFT')

        _set_void_cover(blind_obj, blind_side, cover_floor, cover_ceiling)


# Blind-cabinet flags: its bottom / top runs across the corner void (the
# Extend Bottom / Top on the blind side follows the void amount).
_VOID_COVER_TAGS = (('HB_BLIND_COVER_FLOOR', 'extend_bottom_{}'),
                    ('HB_BLIND_COVER_CEILING', 'extend_top_{}'))


def _clear_solo_blind(obj, side):
    """Take off a blind end the cabinet was given on its own: the other
    cabinet of the corner is the blind one now."""
    if not obj.get(f'HB_BLIND_SOLO_{side}'):
        return
    props = obj.face_frame_cabinet
    _set_void_cover(obj, side, False, False)
    setattr(props, f'blind_{side.lower()}', False)
    setattr(props, f'blind_amount_{side.lower()}', 0.0)
    del obj[f'HB_BLIND_SOLO_{side}']
    obj.pop(f'HB_BLIND_VOID_{side}', None)


def _covers_void(obj, side, tag, attr):
    """Whether the cabinet's bottom / top runs across the void at its
    ``side`` end. The tag is the cabinet's, so with a void at both ends
    the end's own Extend says which one it is about."""
    if not obj.get(tag, False):
        return False
    other = blind_pairs.opposite(side)
    if f'HB_BLIND_VOID_{other}' not in obj:
        return True
    return getattr(obj.face_frame_cabinet, attr.format(side.lower())) > 1e-5


def _set_void_cover(blind_obj, blind_side, cover_floor, cover_ceiling):
    """Run the blind cabinet's bottom / top across the corner void on its
    blind side (Extend Bottom / Top = the void taken so far), or take it
    back to square when turned off. None keeps the current choice, so a
    re-applied corner keeps its cover in step with a new void."""
    props = blind_obj.face_frame_cabinet
    key = blind_side.lower()
    marker = f'HB_BLIND_VOID_{blind_side}'
    void = float(blind_obj.get(marker, 0.0))
    for (tag, attr), want in zip(_VOID_COVER_TAGS,
                                 (cover_floor, cover_ceiling)):
        if want is None:
            want = _covers_void(blind_obj, blind_side, tag, attr)
        if want:
            setattr(props, attr.format(key), void)
            blind_obj[tag] = True
        elif tag in blind_obj:
            other = blind_pairs.opposite(blind_side)
            stays = (f'HB_BLIND_VOID_{other}' in blind_obj
                     and _covers_void(blind_obj, other, tag, attr))
            setattr(props, attr.format(key), 0.0)
            if not stays:
                del blind_obj[tag]


def _find_placed_for_blind(blind_obj, blind_side):
    """Legacy pair recovery: find the cabinet whose placement-time
    detection names ``blind_obj``'s ``blind_side`` as the blind end.
    Used for corners configured before HB_BLIND_PAIR was stamped."""
    for obj in bpy.data.objects:
        if obj is blind_obj or not obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            continue
        for end in blind_pairs.SIDES:
            try:
                match = _detect_blind_corner_neighbor(
                    obj, allow_configured=True, ends=(end,))
            except Exception:
                continue
            if (match is not None and match[0] is blind_obj
                    and match[1] == blind_side and match[2] == 'BLIND'):
                return obj
    return None


def _corner_at_end(root, end):
    """``(blind_obj, placed_obj, blind_side)`` of the configured square
    blind corner at root's ``end``, whichever of the two root is in it, or
    None."""
    if f'HB_BLIND_VOID_{end}' in root:
        if root.get(f'HB_BLIND_SOLO_{end}'):
            return None         # made blind on its own, not paired
        placed = (blind_pairs.partner(root, end, search=True)
                  or _find_placed_for_blind(root, end))
        return None if placed is None else (root, placed, end)
    side = blind_pairs.opposite(end)
    marker = f'HB_BLIND_VOID_{side}'

    def owns(obj):
        return (obj is not None and marker in obj
                and not obj.get(f'HB_BLIND_SOLO_{side}'))
    blind = blind_pairs.partner(root, end, search=True)
    if owns(blind):
        return (blind, root, side)
    # Corners configured before the cabinets were stamped at all.
    try:
        match = _detect_blind_corner_neighbor(root, allow_configured=True,
                                              ends=(end,))
    except Exception:
        match = None
    if match is not None:
        neighbor, blind_side, corner_kind, _deg, placed_end = match
        if (corner_kind == 'BLIND' and placed_end == end
                and _blind_side_already_configured(neighbor, blind_side)):
            return (neighbor, root, blind_side)
    return None


def _blind_corners_of(root):
    """{end of root: (blind_obj, placed_obj, blind_side)} for the one or
    two configured square blind corners root stands in."""
    if root is None:
        return {}
    found = {end: _corner_at_end(root, end) for end in blind_pairs.SIDES}
    return {end: pair for end, pair in found.items() if pair is not None}


def _blind_corner_pair_for(root, end=None):
    """Resolve ``(blind_obj, placed_obj, blind_side)`` for the configured
    square blind corner that ``root`` participates in, or None. In two of
    them: the one at ``end``, else the first root is the blind cabinet
    of."""
    corners = _blind_corners_of(root)
    if end is not None:
        return corners.get(end)
    return next((c for c in corners.values() if c[0] is root),
                next(iter(corners.values()), None))


_END_STATE = ('{}_exposure', '{}_finished_end_condition', '{}_scribe',
              '{}_finish_end_auto')


def _void_end_states(cabinets):
    """How the blind ends on these cabinets' walls are finished now.
    Exposure only looks along its own wall, so refreshing a cabinet there
    would finish an end the next wall's cabinet covers."""
    states = {}
    for cab in cabinets:
        for obj in (cab.parent.children if cab.parent else (cab,)):
            if not obj.get('IS_FACE_FRAME_CABINET_CAGE'):
                continue
            for side in blind_pairs.SIDES:
                if f'HB_BLIND_VOID_{side}' in obj:
                    props = obj.face_frame_cabinet
                    states[obj, side] = [
                        getattr(props, name.format(side.lower()))
                        for name in _END_STATE]
    return states


def _restore_void_ends(states):
    with types_face_frame.suspend_recalc():
        for (obj, side), values in states.items():
            if f'HB_BLIND_VOID_{side}' not in obj:
                continue        # no longer the blind end
            props = obj.face_frame_cabinet
            names = [name.format(side.lower()) for name in _END_STATE]
            if [getattr(props, name) for name in names] == values:
                continue
            # Auto last: writing the others turns it off.
            for name, value in zip(names, values):
                setattr(props, name, value)


def _swap_blind_corner_roles(blind_obj, placed_obj, blind_side, *,
                             match_depth, void_amount,
                             blind_stile_width, placed_stile_width,
                             cover_floor=None, cover_ceiling=None):
    """Reverse which cabinet of a configured square blind corner is the
    blind one: the placed cabinet becomes the blind cabinet (its corner
    end grows to the wall corner and takes the void), and the blind
    cabinet becomes the placed one (its corner end pulls back to butt
    the other's front). Three moves, all delta-based on the current
    state so no as-placed widths need to be remembered:

      1. undo the current corner: restore the blind cabinet's width by
         the HB_BLIND_VOID_* reduction, clear its blind flags/marker,
         and re-arm the placed cabinet's pinned corner finish;
      2. move the corner ends: the placed cabinet grows by its measured
         gap to the corner, the blind cabinet shrinks by the placed
         cabinet's depth (the same "butt the neighbor's front" rule
         placement uses);
      3. _apply_blind_corner_state with the roles reversed and the
         corner's current mode / void / stile settings.

    Location shifts follow each cabinet's own local X (matrix_basis) so a
    rotated peninsula pair swaps the same way a wall pair does.
    """
    n_props = blind_obj.face_frame_cabinet
    p_props = placed_obj.face_frame_cabinet
    marker = ('HB_BLIND_VOID_LEFT' if blind_side == 'LEFT'
              else 'HB_BLIND_VOID_RIGHT')
    reduction = float(blind_obj.get(marker, 0.0))
    # The placed cabinet's corner end is the side opposite its BLIND
    # corner stile (see _apply_blind_corner_state).
    p_side = 'RIGHT' if blind_side == 'LEFT' else 'LEFT'

    # Corner point: the blind cabinet's as-placed end reached the wall
    # corner, and the marker says how far its end has since retreated.
    if blind_side == 'LEFT':
        corner = blind_obj.matrix_world @ Vector((-reduction, 0.0, 0.0))
    else:
        corner = blind_obj.matrix_world @ Vector(
            (n_props.width + reduction, 0.0, 0.0))

    # Gap between the placed cabinet's corner end and the wall corner,
    # measured along its own width axis toward the corner.
    p_axis = (placed_obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0)))
    p_axis.z = 0.0
    if p_axis.length > 1e-9:
        p_axis.normalize()
    if p_side == 'LEFT':
        p_end = placed_obj.matrix_world.translation.copy()
        toward = -p_axis
    else:
        p_end = placed_obj.matrix_world @ Vector((p_props.width, 0.0, 0.0))
        toward = p_axis
    gap = (corner - p_end)
    gap.z = 0.0
    p_gap = max(gap.dot(toward), 0.0)

    n_basis = blind_obj.matrix_basis.to_3x3()
    p_basis = placed_obj.matrix_basis.to_3x3()
    n_pull = p_props.depth   # new placed cabinet butts the new blind's front

    # The cover choice moves with the blind role.
    if cover_floor is None:
        cover_floor = _covers_void(blind_obj, blind_side,
                                   *_VOID_COVER_TAGS[0])
    if cover_ceiling is None:
        cover_ceiling = _covers_void(blind_obj, blind_side,
                                     *_VOID_COVER_TAGS[1])

    # Either cabinet can be the blind one of another corner too.
    for obj in (blind_obj, placed_obj):
        blind_pairs.settle(obj)
    other_ends = _void_end_states((blind_obj, placed_obj))

    with types_face_frame.suspend_recalc():
        # 1. Undo the current corner.
        _set_void_cover(blind_obj, blind_side, False, False)
        if blind_side == 'LEFT':
            blind_obj.location += n_basis @ Vector((-reduction, 0.0, 0.0))
            n_props.width += reduction
            n_props.blind_left = False
            n_props.blind_amount_left = 0.0
        else:
            n_props.width += reduction
            n_props.blind_right = False
            n_props.blind_amount_right = 0.0
        if marker in blind_obj:
            del blind_obj[marker]
        # The placed cabinet's corner side was pinned UNFINISHED + 0.25"
        # scribe; it becomes the blind end now, so clear the neighbor
        # scribe and hand the side back to auto exposure. Auto is
        # re-armed LAST -- the scribe update callback flips it off.
        setattr(p_props, f'{p_side.lower()}_scribe', 0.0)
        setattr(p_props, f'{p_side.lower()}_finish_end_auto', True)
        blind_pairs.clear(blind_obj, blind_side)
        blind_pairs.clear(placed_obj, p_side)

        # 2. Move the corner ends: placed grows to the corner, blind
        #    pulls back to the placed cabinet's front.
        if p_side == 'LEFT':
            placed_obj.location += p_basis @ Vector((-p_gap, 0.0, 0.0))
        p_props.width += p_gap
        new_n_width = max(n_props.width - n_pull, units.inch(1.0))
        n_shrink = n_props.width - new_n_width
        if blind_side == 'LEFT':
            blind_obj.location += n_basis @ Vector((n_shrink, 0.0, 0.0))
        n_props.width = new_n_width

        # 3. Re-apply with the roles reversed.
        _apply_blind_corner_state(
            placed_obj, blind_obj, p_side,
            match_depth=match_depth,
            void_amount=void_amount,
            blind_stile_width=blind_stile_width,
            placed_stile_width=placed_stile_width,
            cover_floor=cover_floor,
            cover_ceiling=cover_ceiling,
        )

    for obj in (blind_obj, placed_obj):
        try:
            exposure.recalc_with_neighbors(obj)
        except Exception:
            pass
    _restore_void_ends(other_ends)

    # The new blind end is concealed by the perpendicular cabinet, which
    # same-wall exposure detection can't see (it just re-finished it
    # above). A fresh placement leaves that end as it was computed at
    # the wall edge before the blind shrink -- unexposed, unfinished,
    # wall scribe, auto still armed -- so reproduce exactly that state.
    # Auto is re-armed last: the enum / scribe callbacks flip it off.
    side = p_side.lower()
    with types_face_frame.suspend_recalc():
        setattr(p_props, f'{side}_exposure', 'UNEXPOSED')
        setattr(p_props, f'{side}_finished_end_condition', 'UNFINISHED')
        setattr(p_props, f'{side}_scribe',
                getattr(exposure, '_WALL_SCRIBE', units.inch(0.5)))
        setattr(p_props, f'{side}_finish_end_auto', True)


class _BlindCornerDialogMixin:
    """Shared props + dialog body + apply for the placement-time blind
    dialog and the post-placement editor. A PLAIN mixin on purpose:
    Blender cannot register an Operator whose parent is an already-
    registered Operator, so the two concrete operators each inherit
    (this, bpy.types.Operator) instead of one another."""

    blind_cabinet_name: bpy.props.StringProperty(
        name="Blind Cabinet Name", default="",
    )  # type: ignore
    current_cabinet_name: bpy.props.StringProperty(
        name="Placed Cabinet Name", default="",
    )  # type: ignore
    # 'LEFT' = neighbor's left side becomes blind (placed cabinet near
    # the right end of its wall); 'RIGHT' = neighbor's right side blind
    # (placed cabinet near the left end).
    blind_side: bpy.props.EnumProperty(
        name="Blind Side",
        items=[('LEFT', "Left", ""), ('RIGHT', "Right", "")],
        default='LEFT',
    )  # type: ignore

    match_cabinet_depth: bpy.props.BoolProperty(
        name="Void Corner",
        description=(
            "Auto-set the void so the blind cabinet's exposed end "
            "lines up with the back of the placed cabinet's face frame"
        ),
        default=False,
    )  # type: ignore
    void_amount: bpy.props.FloatProperty(
        name="Void Amount", default=units.inch(1.0),
        min=0.0, unit='LENGTH', precision=4,
    )  # type: ignore
    blind_stile_width: bpy.props.FloatProperty(
        name="Exposed Blind Stile Width",
        description=(
            "Visible portion of the blind end stile; the 0.75 inch "
            "accept-adjacent add is applied internally so the actual "
            "stile width is this value plus 0.75 inch"
        ),
        default=units.inch(3.0),
        min=0.0, unit='LENGTH', precision=4,
    )  # type: ignore
    placed_stile_width: bpy.props.FloatProperty(
        name="Placed Cabinet Stile Width",
        description=(
            "Width of the placed cabinet's corner stile that meets the "
            "blind end. Independent of the exposed blind stile width so "
            "each side of the corner can be sized separately"
        ),
        default=units.inch(3.0),
        min=0.0, unit='LENGTH', precision=4,
    )  # type: ignore
    cover_floor: bpy.props.BoolProperty(
        name="Floor to Cover Void",
        description=(
            "Run the blind cabinet's floor across the corner void on its "
            "blind side (follows the void amount)"
        ),
        default=False,
        options={'SKIP_SAVE'},
    )  # type: ignore
    cover_ceiling: bpy.props.BoolProperty(
        name="Ceiling to Cover Void",
        description=(
            "Run the blind cabinet's ceiling (top) across the corner void "
            "on its blind side (follows the void amount)"
        ),
        default=False,
        options={'SKIP_SAVE'},
    )  # type: ignore
    swap_roles: bpy.props.BoolProperty(
        name="Swap Blind Cabinet",
        description=(
            "Make the other cabinet the blind one: the placed cabinet "
            "runs into the corner and takes the void, and the current "
            "blind cabinet pulls back to butt its front"
        ),
        default=False,
    )  # type: ignore

    def draw(self, context):
        layout = self.layout
        placed = bpy.data.objects.get(self.current_cabinet_name)
        blind = bpy.data.objects.get(self.blind_cabinet_name)
        if placed is None or blind is None:
            layout.label(text="Cabinet reference lost", icon='ERROR')
            return

        if self.swap_roles:
            side_label = "right" if self.blind_side == 'LEFT' else "left"
            layout.label(
                text=f"{placed.name}'s {side_label} end will become blind",
                icon='INFO',
            )
        else:
            side_label = "left" if self.blind_side == 'LEFT' else "right"
            layout.label(
                text=f"{blind.name}'s {side_label} end will become blind",
                icon='INFO',
            )

        row = layout.row(align=True)
        row.label(text="Swap Blind Cabinet:")
        row.prop(self, 'swap_roles', text="")

        row = layout.row(align=True)
        row.label(text="Void Corner:")
        row.prop(self, 'match_cabinet_depth', text="")

        if self.match_cabinet_depth:
            depth_in = placed.face_frame_cabinet.depth * 39.37008
            layout.label(
                text=f"Void will match the placed cabinet's depth ({depth_in:.2f} in)"
            )
        else:
            row = layout.row(align=True)
            row.label(text="Void Amount:")
            row.prop(self, 'void_amount', text="")

        row = layout.row(align=True)
        row.label(text="Exposed Blind Stile Width:")
        row.prop(self, 'blind_stile_width', text="")

        row = layout.row(align=True)
        row.label(text="Placed Cabinet Stile Width:")
        row.prop(self, 'placed_stile_width', text="")

        row = layout.row(align=True)
        row.label(text="Floor to Cover Void:")
        row.prop(self, 'cover_floor', text="")

        row = layout.row(align=True)
        row.label(text="Ceiling to Cover Void:")
        row.prop(self, 'cover_ceiling', text="")

    def execute(self, context):
        blind_obj = bpy.data.objects.get(self.blind_cabinet_name)
        placed_obj = bpy.data.objects.get(self.current_cabinet_name)
        if blind_obj is None or placed_obj is None:
            self.report({'WARNING'}, "Cabinet missing; aborting blind setup")
            return {'CANCELLED'}
        _take_live_void(blind_obj, self.blind_side)
        settings = dict(
            match_depth=self.match_cabinet_depth,
            void_amount=self.void_amount,
            blind_stile_width=self.blind_stile_width,
            placed_stile_width=self.placed_stile_width,
            cover_floor=self.cover_floor,
            cover_ceiling=self.cover_ceiling,
        )
        _apply_blind_corner_state(blind_obj, placed_obj, self.blind_side,
                                  **settings)
        if self.swap_roles:
            # Swap needs a configured pair to undo, so it runs on top of
            # the just-applied state (placement dialog) or the existing
            # one (editor) -- either way the corner ends up mirrored.
            _swap_blind_corner_roles(blind_obj, placed_obj, self.blind_side,
                                     **settings)
        return {'FINISHED'}


def _corner_station(obj, side):
    """Wall-local X of the inside corner that obj's 'LEFT' / 'RIGHT' end
    meets: that end of its wall, or a T corner partway along the wall
    (another wall ending on this wall's front face) when one lies nearer
    that end of the cabinet. None if the wall length can't be read."""
    wall = obj.parent
    wall_len = _parent_wall_length(wall)
    if wall_len is None:
        return None
    x_end = obj.location.x
    if side == 'RIGHT':
        x_end += obj.face_frame_cabinet.width
    station = 0.0 if side == 'LEFT' else wall_len
    # The run meeting a LEFT-end corner lies at larger X than it
    want_run = 1 if side == 'LEFT' else -1
    try:
        corners = hb_placement.wall_tee_corners(wall)
    except Exception:
        corners = []
    for c in corners:
        if c.role != 'HOST' or not c.front or c.run != want_run:
            continue
        if abs(c.x - x_end) < abs(station - x_end):
            station = c.x
    return station


def _corner_end_toward(obj, point):
    """'LEFT' / 'RIGHT': the end of obj whose back corner is nearer the
    world point (the wall corner the two cabinets share)."""
    width = obj.face_frame_cabinet.width
    left = obj.matrix_world @ Vector((0.0, 0.0, 0.0))
    right = obj.matrix_world @ Vector((width, 0.0, 0.0))
    return ('LEFT' if (left.xy - point.xy).length
            <= (right.xy - point.xy).length else 'RIGHT')


def _apply_access_into_corner(neighbor, placed, neighbor_side):
    """Set two cabinets meeting at a square wall corner up as an access
    into corner: each cabinet's front stops at the other's front plane,
    its back runs on into the wall corner (Extend Back by the other
    cabinet's depth), so the two meet on the corner's diagonal, and the
    angled side between them is left out (Open into Corner). The kicks
    and face frames mitre on that diagonal in the cabinets' own recalc.
    Returns False when a wall length can't be read."""
    nb = neighbor.face_frame_cabinet
    pl = placed.face_frame_cabinet
    n_w = nb.width
    corner = neighbor.matrix_world @ Vector(
        (0.0 if neighbor_side == 'LEFT' else n_w, 0.0, 0.0))
    placed_side = _corner_end_toward(placed, corner)
    MIN_W = units.inch(1.0)

    def to_corner(obj, props, side, void):
        # Corner-side edge to (corner - void) along its wall; the far
        # edge stays where it is.
        station = _corner_station(obj, side)
        if station is None:
            return False
        x = obj.location.x
        w = props.width
        if side == 'RIGHT':
            props.width = max((station - void) - x, MIN_W)
        else:
            far_right = x + w
            props.width = max(far_right - (station + void), MIN_W)
            obj.location.x = far_right - props.width
        return True

    with types_face_frame.suspend_recalc():
        ok = (to_corner(placed, pl, placed_side, nb.depth)
              and to_corner(neighbor, nb, neighbor_side, pl.depth))
        if not ok:
            return False
        for props, side, ext in ((pl, placed_side, nb.depth),
                                 (nb, neighbor_side, pl.depth)):
            key = side.lower()
            setattr(props, f'extend_back_{key}', ext)
            setattr(props, f'wing_attached_{key}', False)
            setattr(props, f'open_{key}_end', True)
            setattr(props, f'{key}_finished_end_condition', 'UNFINISHED')
            # No scribe: the carcass runs right into the corner.
            setattr(props, f'{key}_scribe', 0.0)
    types_face_frame.recalculate_face_frame_cabinet(placed)
    types_face_frame.recalculate_face_frame_cabinet(neighbor)
    return True


def _blind_corner_current_settings(blind_obj, placed_obj, side):
    """Read a configured corner's mode / void / exposed stile widths
    back out of the pair, in the dialog's terms (exposed stile amounts,
    void = total reduction so far)."""
    bp = blind_obj.face_frame_cabinet
    pp = placed_obj.face_frame_cabinet
    is_blind = bp.blind_left if side == 'LEFT' else bp.blind_right
    marker = ('HB_BLIND_VOID_LEFT' if side == 'LEFT'
              else 'HB_BLIND_VOID_RIGHT')
    # Blind flag off on a configured corner = it was set up in
    # match-depth mode (no blind area remains). The void is the current
    # total reduction either way, so unchecking match-depth starts from
    # the corner's real gap. Stored stile widths carry the 0.75"
    # tucked-behind add; the dialog fields are the EXPOSED amounts.
    stile_w = bp.left_stile_width if side == 'LEFT' else bp.right_stile_width
    return dict(
        match_depth=not is_blind,
        void_amount=float(blind_obj.get(marker, 0.0)),
        blind_stile_width=max(stile_w - units.inch(0.75), 0.0),
        placed_stile_width=(pp.right_stile_width if side == 'LEFT'
                            else pp.left_stile_width),
        cover_floor=_covers_void(blind_obj, side, *_VOID_COVER_TAGS[0]),
        cover_ceiling=_covers_void(blind_obj, side, *_VOID_COVER_TAGS[1]),
    )


class hb_face_frame_OT_set_blind_corner_void_amount(_BlindCornerDialogMixin,
                                                    bpy.types.Operator):
    """Modal popup invoked after a placement that lands at a 90-degree
    wall corner with a perpendicular cabinet neighbor. Lets the user
    pick how the two cabinets meet (depth-match vs. fixed void) and
    what stile widths apply, then applies the blind state to the
    neighbor and the matching adjacent-side state to the placed
    cabinet.
    """
    bl_idname = "hb_face_frame.set_blind_corner_void_amount"
    bl_label = "Set Blind Corner Void Amount"
    bl_description = (
        "Configure how the placed cabinet meets a perpendicular "
        "cabinet at this wall corner"
    )
    bl_options = {'UNDO'}

    corner_mode: bpy.props.EnumProperty(
        name="Corner",
        items=[
            ('BLIND', "Blind / Void Corner",
             "One cabinet runs into the corner blind; the other butts its "
             "front"),
            ('ACCESS', "Access into Corner",
             "Both cabinets run into the corner and mitre on the diagonal, "
             "open to each other, with the shelves running on into it"),
        ],
        default='BLIND',
    )  # type: ignore

    def draw(self, context):
        row = self.layout.row(align=True)
        row.label(text="Corner:")
        row.prop(self, 'corner_mode', text="")
        if self.corner_mode == 'ACCESS':
            col = self.layout.box().column(align=True)
            col.label(text="Each cabinet's back runs into the corner and")
            col.label(text="the two mitre on the diagonal, open to each")
            col.label(text="other. Shelves run on into the corner.")
            return
        super().draw(context)

    def execute(self, context):
        if self.corner_mode != 'ACCESS':
            return super().execute(context)
        neighbor = bpy.data.objects.get(self.blind_cabinet_name)
        placed = bpy.data.objects.get(self.current_cabinet_name)
        if neighbor is None or placed is None:
            self.report({'WARNING'}, "Cabinet missing; aborting corner setup")
            return {'CANCELLED'}
        if not _apply_access_into_corner(neighbor, placed, self.blind_side):
            self.report({'WARNING'}, "Could not set up access into corner")
            return {'CANCELLED'}
        return {'FINISHED'}

    def invoke(self, context, event):
        scene = context.scene
        ff_scene = getattr(scene, 'hb_face_frame', None)
        if ff_scene is not None:
            # Seed each stile from its own cabinet's style row for the
            # BLIND type and that cabinet's column (per the catalog,
            # upper inside corners take a narrower stile -- 2" -- than
            # base / tall at 3"). The scene-level single value remains
            # the fallback for an unstyled cabinet.
            def _blind_seed(obj_name):
                obj = bpy.data.objects.get(obj_name)
                if obj is not None:
                    w = props_hb_face_frame._style_stile_width_for(
                        obj.face_frame_cabinet, 'BLIND')
                    if w is not None:
                        return w
                return ff_scene.ff_blind_stile_width
            self.blind_stile_width = _blind_seed(self.blind_cabinet_name)
            self.placed_stile_width = _blind_seed(self.current_cabinet_name)
        blind = bpy.data.objects.get(self.blind_cabinet_name)
        if blind is not None and blind.get(
                f'HB_BLIND_SOLO_{self.blind_side}'):
            # Already blind on its own: start from how it stands.
            now = _blind_corner_current_settings(
                blind, blind, self.blind_side)
            self.match_cabinet_depth = False
            self.void_amount = now['void_amount']
            self.blind_stile_width = now['blind_stile_width']
            self.cover_floor = now['cover_floor']
            self.cover_ceiling = now['cover_ceiling']
        return context.window_manager.invoke_props_dialog(self, width=420)


# ---- A blind corner on one cabinet ------------------------------------------
# The corner may hold something that isn't a cabinet here (an appliance,
# existing cabinetry, cabinets by others), or a cabinet that stops short.

# Farther than this from the wall corner, the space beside the cabinet is
# open wall rather than a corner void.
SOLO_BLIND_MAX_VOID = units.inch(36.0)
# Void a cabinet starts with when it is run into the corner to pair.
PAIR_BLIND_VOID = units.inch(1.0)


def _can_blind_alone(root):
    """A face frame cabinet with square ends that can be made blind."""
    return (root is not None
            and bool(root.get('IS_FACE_FRAME_CABINET_CAGE'))
            and not root.get('IS_END_SHELVES')
            and not root.get('IS_LEG_PRODUCT')
            and root.face_frame_cabinet.cabinet_type in (
                'BASE', 'TALL', 'UPPER')
            and root.face_frame_cabinet.corner_type == 'NONE')


def _gap_to_corner(root, side):
    """Distance from the cabinet's ``side`` end to the inside corner on
    that side of its wall, or None when it isn't standing near one."""
    if root.parent is None or abs(root.rotation_euler.z) > 0.01:
        return None
    station = _corner_station(root, side)
    if station is None:
        return None
    if side == 'LEFT':
        gap = root.location.x - station
    else:
        gap = station - (root.location.x + root.face_frame_cabinet.width)
    if gap < -units.inch(0.0625) or gap > SOLO_BLIND_MAX_VOID:
        return None
    if gap > units.inch(0.0625) and _stands_between(root, side, gap):
        return None
    return max(gap, 0.0)


def _live_void(blind_obj, side):
    """The void left beside a blind end that has since been widened or
    moved into it, or None while the recorded void still holds."""
    marker = f'HB_BLIND_VOID_{side}'
    if (marker not in blind_obj or blind_obj.parent is None
            or abs(blind_obj.rotation_euler.z) > 0.01):
        return None
    station = _corner_station(blind_obj, side)
    if station is None:
        return None
    x = blind_obj.location.x
    gap = (x - station if side == 'LEFT' else
           station - x - blind_obj.face_frame_cabinet.width)
    if (gap > float(blind_obj[marker]) - units.inch(0.0625)
            or gap < -units.inch(12.0)):
        return None
    return max(gap, 0.0) if gap > -units.inch(0.0625) else gap


def _take_live_void(blind_obj, side):
    """Measure the next change to the void from where the end stands."""
    live = _live_void(blind_obj, side)
    if live is not None:
        blind_obj[f'HB_BLIND_VOID_{side}'] = live


def _stands_between(root, side, gap):
    """Whether another cabinet or an appliance on the same wall fills some
    of the ``gap`` beside the cabinet, at its height."""
    x0 = root.location.x
    lo, hi = ((x0 - gap, x0) if side == 'LEFT' else
              (x0 + root.face_frame_cabinet.width,
               x0 + root.face_frame_cabinet.width + gap))
    heights = _cabinet_world_z_range(root)
    slack = units.inch(0.125)
    for obj in root.parent.children:
        if obj is root or not (obj.get('IS_FACE_FRAME_CABINET_CAGE')
                               or obj.get('IS_APPLIANCE')):
            continue
        try:
            width = hb_types.GeoNodeCage(obj).get_input('Dim X')
        except Exception:
            continue
        if (obj.location.x < hi - slack and obj.location.x + width > lo + slack
                and _z_ranges_overlap(heights, _cabinet_world_z_range(obj),
                                      slack)):
            return True
    return False


def _solo_blind_void(root, side):
    """The space beside the cabinet's ``side`` end now: the gap to the wall
    corner, else what an earlier blind setup took off its width."""
    gap = _gap_to_corner(root, side)
    if gap is not None:
        return gap
    return float(root.get(f'HB_BLIND_VOID_{side}', 0.0))


def _solo_blind_side(root):
    """The end to offer: one already typed Blind, else the end nearer a
    wall corner."""
    props = root.face_frame_cabinet
    for side in ('LEFT', 'RIGHT'):
        if getattr(props, f'{side.lower()}_stile_type') == 'BLIND':
            return side
    gaps = [(gap, side) for side in ('LEFT', 'RIGHT')
            for gap in (_gap_to_corner(root, side),) if gap is not None]
    return min(gaps)[1] if gaps else 'LEFT'


def _styled_blind_stile(props, fallback):
    """The cabinet style's BLIND stile width, else the room's."""
    styled = props_hb_face_frame._style_stile_width_for(props, 'BLIND')
    ff_scene = getattr(bpy.context.scene, 'hb_face_frame', None)
    if styled is None and ff_scene is not None:
        styled = ff_scene.ff_blind_stile_width
    return fallback if styled is None else styled


def _solo_blind_amount(root, void):
    """Blind amount for a neighbour as deep as this cabinet, the way a
    pair of cabinets works it out."""
    props = root.face_frame_cabinet
    return max(props.depth - void - props.face_frame_thickness, 0.0)


def _apply_solo_blind(root, side, *, void_amount, blind_amount,
                      blind_stile_width, cover_floor=None,
                      cover_ceiling=None):
    """Make ``side`` of one cabinet a blind corner. The far end stays
    where it is; the blind end moves only by a change to the void."""
    props = root.face_frame_cabinet
    key = side.lower()
    delta = void_amount - _solo_blind_void(root, side)
    new_width = max(props.width - delta, units.inch(1.0))
    moved = props.width - new_width
    with types_face_frame.suspend_recalc():
        if abs(moved) > 1e-6:
            if side == 'LEFT':
                root.location += (root.matrix_basis.to_3x3()
                                  @ Vector((moved, 0.0, 0.0)))
            props.width = new_width
        # The void owner's mark, as on a pair: it is what the floor and
        # ceiling run across, and what a later edit starts from.
        root[f'HB_BLIND_VOID_{side}'] = void_amount - (delta - moved)
        root[f'HB_BLIND_SOLO_{side}'] = True
        setattr(props, f'{key}_stile_type', 'BLIND')
        setattr(props, f'blind_{key}', True)
        setattr(props, f'blind_amount_{key}', min(
            blind_amount, max(new_width - units.inch(1.0), 0.0)))
        setattr(props, f'{key}_stile_width',
                blind_stile_width + units.inch(0.75))
        _set_void_cover(root, side, cover_floor, cover_ceiling)


def _corner_partner(root, side):
    """(cabinet, gap) of the cabinet on the wall round the corner from
    root's ``side`` end that could share its blind corner, even one that
    stops short of it; ``gap`` is its distance to the corner. None when
    there is none within reach, or something stands between."""
    if _gap_to_corner(root, side) is None:
        return None
    wall = root.parent
    length = _parent_wall_length(wall)
    station = _corner_station(root, side)
    if abs(station - (0.0 if side == 'LEFT' else length)) > 1e-4:
        return None             # a wall ending on this one, not its end
    try:
        node = hb_types.GeoNodeWall(wall).get_connected_wall(
            direction=side.lower(), include_loop_seam=True)
    except Exception:
        node = None
    if node is None or hb_types.is_curved_wall(node.obj):
        return None
    other = node.obj
    if abs(_wall_corner_angle_deg(wall, other) - 90.0) > 5.0:
        return None
    # An inside corner: each wall runs on in front of the other.
    other_len = _parent_wall_length(other) or 0.0
    mid = other.matrix_world @ Vector((other_len / 2.0, 0.0, 0.0))
    if (wall.matrix_world.inverted() @ mid).y >= 0.0:
        return None
    # Going round the room, the other wall meets the corner with its
    # opposite end.
    other_side = 'RIGHT' if side == 'LEFT' else 'LEFT'
    heights = _cabinet_world_z_range(root)
    best = None
    for obj in other.children:
        if not _can_blind_alone(obj) or abs(obj.rotation_euler.z) > 0.01:
            continue
        if not _z_ranges_overlap(heights, _cabinet_world_z_range(obj),
                                 units.inch(0.25)):
            continue
        gap = (obj.location.x if other_side == 'LEFT' else
               other_len - obj.location.x - obj.face_frame_cabinet.width)
        if (gap < -units.inch(0.0625) or gap > SOLO_BLIND_MAX_VOID
                or (best is not None and gap >= best[1])):
            continue
        best = (obj, max(gap, 0.0))
    if best is None:
        return None
    obj, gap = best
    if (_blind_side_already_configured(obj, other_side)
            or (gap > units.inch(0.0625)
                and _stands_between(obj, other_side, gap))):
        return None
    return best


# How far off the two cabinets may stand and still read as one running into
# the corner and the other stopping at its front.
_BUTTED_TOL = units.inch(1.5)


def _butted_corner(root, side):
    """(blind, placed, blind side) when root and the cabinet round the
    corner from its ``side`` end already stand as a blind corner, one run
    into it and the other stopping at its front; else None."""
    found = _corner_partner(root, side)
    if found is None:
        return None
    partner, partner_gap = found
    gap = _gap_to_corner(root, side)
    other_side = 'RIGHT' if side == 'LEFT' else 'LEFT'

    def butts(near_gap, near, far_gap):
        return (near_gap <= _BUTTED_TOL
                and abs(far_gap - near.face_frame_cabinet.depth)
                <= _BUTTED_TOL)
    if butts(gap, root, partner_gap):
        return root, partner, side
    if butts(partner_gap, partner, gap):
        return partner, root, other_side
    return None


def _pair_blind_corner(root, partner, side, *, void_amount,
                       blind_stile_width, placed_stile_width,
                       match_depth=False,
                       cover_floor=None, cover_ceiling=None):
    """Run root's ``side`` end into the corner, less the void, and bring
    the partner's near end to its front. Both far ends stay where they
    are; from there on it is an ordinary blind corner pair."""
    found = _corner_partner(root, side)
    if found is None or found[0] is not partner:
        return False
    gap = found[1]
    # The gap now is the pair's starting void, so the width follows the
    # change to it.
    root[f'HB_BLIND_VOID_{side}'] = _solo_blind_void(root, side)
    with types_face_frame.suspend_recalc():
        _apply_blind_corner_state(
            root, partner, side, match_depth=match_depth,
            void_amount=void_amount, blind_stile_width=blind_stile_width,
            placed_stile_width=placed_stile_width,
            cover_floor=cover_floor, cover_ceiling=cover_ceiling)
        props = partner.face_frame_cabinet
        far = props.width + gap
        width = max(far - root.face_frame_cabinet.depth, units.inch(1.0))
        if abs(width - props.width) > 1e-6:
            if side == 'RIGHT':
                # The partner's left end is the one in the corner.
                partner.location.x += props.width - width
            props.width = width
    return True


class hb_face_frame_OT_make_blind_corner(bpy.types.Operator):
    """Make one end of a cabinet a blind corner, with or without another
    cabinet in the corner."""
    bl_idname = "hb_face_frame.make_blind_corner"
    bl_label = "Make Blind Corner"
    bl_description = ("Make one end of this cabinet a blind corner. No "
                      "second cabinet is needed")
    bl_options = {'UNDO'}

    cabinet_name: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    blind_side: bpy.props.EnumProperty(
        name="Blind Side",
        items=[('LEFT', "Left", "The left end runs into the corner"),
               ('RIGHT', "Right", "The right end runs into the corner")],
        default='LEFT',
    )  # type: ignore
    pair: bpy.props.BoolProperty(
        name="Pair with Other Cabinet",
        description=("Run this cabinet into the corner and bring the "
                     "cabinet on the other wall up to its front, as one "
                     "blind corner. The far ends stay where they are"),
        default=False, options={'SKIP_SAVE'},
    )  # type: ignore
    match_cabinet_depth: bpy.props.BoolProperty(
        name="Void Corner",
        description=("Leave the whole corner empty: this cabinet ends at the "
                     "back of the other cabinet's face frame. Pairs the two"),
        default=False, options={'SKIP_SAVE'},
    )  # type: ignore
    placed_stile_width: bpy.props.FloatProperty(
        name="Other Cabinet Stile Width",
        description="Width of the other cabinet's stile in the corner",
        default=units.inch(3.0), min=0.0, unit='LENGTH', precision=4,
    )  # type: ignore
    void_amount: bpy.props.FloatProperty(
        name="Void Amount",
        description=("Space left between this cabinet and the corner. "
                     "Changing it moves the blind end; the other end "
                     "stays where it is"),
        default=0.0, min=0.0, unit='LENGTH', precision=4,
    )  # type: ignore
    blind_amount: bpy.props.FloatProperty(
        name="Blind Amount",
        description=("How much of this cabinet is covered by what stands "
                     "in the corner. The blind panel closes it"),
        default=0.0, min=0.0, unit='LENGTH', precision=4,
    )  # type: ignore
    blind_stile_width: bpy.props.FloatProperty(
        name="Exposed Blind Stile Width",
        description=("Visible portion of the blind end stile; 0.75 inch is "
                     "added behind the adjacent face"),
        default=units.inch(3.0), min=0.0, unit='LENGTH', precision=4,
    )  # type: ignore
    cover_floor: bpy.props.BoolProperty(
        name="Floor to Cover Void",
        description="Run the cabinet's floor across the corner void",
        default=False, options={'SKIP_SAVE'},
    )  # type: ignore
    cover_ceiling: bpy.props.BoolProperty(
        name="Ceiling to Cover Void",
        description="Run the cabinet's ceiling (top) across the corner void",
        default=False, options={'SKIP_SAVE'},
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        return _can_blind_alone(
            types_face_frame.find_cabinet_root(context.active_object))

    def _root(self, context):
        root = bpy.data.objects.get(self.cabinet_name)
        if root is None:
            root = types_face_frame.find_cabinet_root(context.active_object)
        return root if _can_blind_alone(root) else None

    def _seed(self, root):
        """Fill the fields for the chosen side from the cabinet as it
        stands, so OK on an untouched dialog moves nothing."""
        props = root.face_frame_cabinet
        side, key = self.blind_side, self.blind_side.lower()
        live = (getattr(props, f'{key}_stile_type') == 'BLIND'
                and getattr(props, f'blind_{key}'))
        self.void_amount = _solo_blind_void(root, side)
        auto = _solo_blind_amount(root, self.void_amount)
        self.blind_amount = (getattr(props, f'blind_amount_{key}') if live
                             else auto)
        width = getattr(props, f'{key}_stile_width')
        if live:
            self.blind_stile_width = max(width - units.inch(0.75), 0.0)
        else:
            self.blind_stile_width = _styled_blind_stile(props, width)
        self.pair = False
        self.match_cabinet_depth = False
        partner = _corner_partner(root, side)
        if partner is not None:
            other = partner[0].face_frame_cabinet
            self.placed_stile_width = _styled_blind_stile(
                other, units.inch(3.0))
        owner = f'HB_BLIND_VOID_{side}' in root
        self.cover_floor = owner and bool(root.get('HB_BLIND_COVER_FLOOR'))
        self.cover_ceiling = (owner
                              and bool(root.get('HB_BLIND_COVER_CEILING')))
        self._remember()

    def _remember(self):
        self._was = (self.blind_side, self.void_amount, self.pair)
        self._was_void_corner = self.match_cabinet_depth

    def check(self, context):
        root = self._root(context)
        if root is None:
            return False
        side, void, paired = getattr(
            self, '_was', (self.blind_side, self.void_amount, self.pair))
        if side != self.blind_side:
            self._seed(root)
            return True
        # A void corner is one between two cabinets.
        if self.match_cabinet_depth and not self.pair:
            if getattr(self, '_was_void_corner', False):
                self.match_cabinet_depth = False    # unpaired
            else:
                self.pair = True
        self._was_void_corner = self.match_cabinet_depth
        if paired != self.pair:
            # Into the corner, or back to where it stands.
            self.void_amount = (min(PAIR_BLIND_VOID,
                                    _solo_blind_void(root, side))
                                if self.pair
                                else _solo_blind_void(root, side))
            self.blind_amount = _solo_blind_amount(root, self.void_amount)
            self._remember()
            return True
        if abs(void - self.void_amount) > 1e-6:
            # The blind amount follows the void until one is typed.
            if abs(self.blind_amount
                   - _solo_blind_amount(root, void)) < 1e-5:
                self.blind_amount = _solo_blind_amount(
                    root, self.void_amount)
            self._remember()
        return True

    def invoke(self, context, event):
        root = self._root(context)
        if root is None:
            return {'CANCELLED'}
        self.cabinet_name = root.name
        self.blind_side = _solo_blind_side(root)
        stands = _butted_corner(root, self.blind_side)
        if stands is not None:
            # Two cabinets already in the corner: the settings a corner
            # gets when its second cabinet is placed.
            blind, placed, side = stands
            return bpy.ops.hb_face_frame.set_blind_corner_void_amount(
                'INVOKE_DEFAULT', blind_cabinet_name=blind.name,
                current_cabinet_name=placed.name, blind_side=side)
        self._seed(root)
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        col = self.layout.column()
        root = self._root(context)
        partner = root and _corner_partner(root, self.blind_side)
        for label, name in (("Blind Side:", 'blind_side'),
                            (partner and f"Pair with {partner[0].name}:",
                             'pair'),
                            (partner and "Void Corner:",
                             'match_cabinet_depth'),
                            (not (partner and self.match_cabinet_depth)
                             and "Void Amount:", 'void_amount'),
                            ("Blind Amount:", 'blind_amount'),
                            ("Exposed Blind Stile Width:",
                             'blind_stile_width'),
                            (partner and self.pair
                             and f"{partner[0].name} Stile Width:",
                             'placed_stile_width'),
                            ("Floor to Cover Void:", 'cover_floor'),
                            ("Ceiling to Cover Void:", 'cover_ceiling')):
            if not label or (name == 'blind_amount' and partner
                             and self.pair):
                # Paired, the blind amount comes from the other cabinet.
                continue
            row = col.row(align=True)
            row.label(text=label)
            if name == 'blind_side':
                row.prop(self, name, expand=True)
            else:
                row.prop(self, name, text="")

    def execute(self, context):
        root = self._root(context)
        if root is None:
            self.report({'WARNING'}, "Select a cabinet with square ends")
            return {'CANCELLED'}
        partner = (_corner_partner(root, self.blind_side)
                   if self.pair else None)
        if partner is not None and _pair_blind_corner(
                root, partner[0], self.blind_side,
                void_amount=self.void_amount,
                blind_stile_width=self.blind_stile_width,
                placed_stile_width=self.placed_stile_width,
                match_depth=self.match_cabinet_depth,
                cover_floor=self.cover_floor,
                cover_ceiling=self.cover_ceiling):
            return {'FINISHED'}
        _apply_solo_blind(
            root, self.blind_side,
            void_amount=self.void_amount,
            blind_amount=self.blind_amount,
            blind_stile_width=self.blind_stile_width,
            cover_floor=self.cover_floor,
            cover_ceiling=self.cover_ceiling)
        return {'FINISHED'}


class hb_face_frame_OT_edit_blind_corner(_BlindCornerDialogMixin,
                                         bpy.types.Operator):
    """Re-open the blind corner settings for an already-configured
    corner from either cabinet's right-click menu. Shares the props,
    dialog draw, and (delta-based) execute with the placement dialog
    via _BlindCornerDialogMixin; only the entry differs: the pair is
    resolved from the clicked cabinet and the fields are seeded from
    the corner's CURRENT state, so OK applies just the difference."""
    bl_idname = "hb_face_frame.edit_blind_corner"
    bl_label = "Blind/Corner Properties"
    bl_description = ("Adjust the void amount and stile widths of the "
                      "blind corner this cabinet is part of")
    bl_options = {'UNDO'}

    corner_end: bpy.props.EnumProperty(
        name="Corner",
        description=("This cabinet has a blind corner at both ends: the one "
                     "these settings are for"),
        items=[('LEFT', "Left End", "The corner at this cabinet's left end"),
               ('RIGHT', "Right End",
                "The corner at this cabinet's right end")],
        default='LEFT', options={'SKIP_SAVE'},
    )  # type: ignore
    cabinet_name: bpy.props.StringProperty(
        default="", options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    start_swapped: bpy.props.BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return False
        props = root.face_frame_cabinet
        return ('HB_BLIND_VOID_LEFT' in root
                or 'HB_BLIND_VOID_RIGHT' in root
                or 'HB_BLIND_PAIR' in root
                or props.left_stile_type == 'BLIND'
                or props.right_stile_type == 'BLIND')

    def invoke(self, context, event):
        root = types_face_frame.find_cabinet_root(context.active_object)
        corners = _blind_corners_of(root)
        if not corners:
            # No second cabinet in the corner: the same settings for this
            # one alone.
            if _can_blind_alone(root):
                return bpy.ops.hb_face_frame.make_blind_corner(
                    'INVOKE_DEFAULT', cabinet_name=root.name)
            self.report({'WARNING'},
                        "No configured blind corner found for this cabinet")
            return {'CANCELLED'}
        self.cabinet_name = root.name
        self._both_ends = len(corners) > 1
        first = _blind_corner_pair_for(root)
        self.corner_end = next(e for e, c in corners.items() if c == first)
        self._seed(first)
        return context.window_manager.invoke_props_dialog(self, width=420)

    def _seed(self, corner):
        """Fill the fields from the corner as it stands."""
        blind_obj, placed_obj, side = corner
        self.blind_cabinet_name = blind_obj.name
        self.current_cabinet_name = placed_obj.name
        self.blind_side = side
        self.swap_roles = self.start_swapped

        cur = _blind_corner_current_settings(blind_obj, placed_obj, side)
        self.match_cabinet_depth = cur['match_depth']
        live = _live_void(blind_obj, side)
        self.void_amount = cur['void_amount'] if live is None else live
        self.blind_stile_width = cur['blind_stile_width']
        self.placed_stile_width = cur['placed_stile_width']
        self.cover_floor = cur['cover_floor']
        self.cover_ceiling = cur['cover_ceiling']
        self._seeded = self.corner_end

    def check(self, context):
        if self.corner_end != getattr(self, '_seeded', self.corner_end):
            corner = _blind_corner_pair_for(
                bpy.data.objects.get(self.cabinet_name), self.corner_end)
            if corner is not None:
                self._seed(corner)
        return True

    def draw(self, context):
        if getattr(self, '_both_ends', False):
            row = self.layout.row(align=True)
            row.label(text="Corner:")
            row.prop(self, 'corner_end', expand=True)
        super().draw(context)


class hb_face_frame_OT_swap_blind_corner(bpy.types.Operator):
    """One-click role swap for a configured square blind corner from
    either cabinet's right-click menu: the placed cabinet becomes the
    blind cabinet and vice versa, keeping the corner's current mode,
    void and stile settings. The same swap is available as a checkbox
    in Blind/Corner Properties when the settings need changing too."""
    bl_idname = "hb_face_frame.swap_blind_corner"
    bl_label = "Swap Blind Cabinet"
    bl_description = ("Make the other cabinet of this blind corner the "
                      "blind one; the corner's void and stile settings "
                      "are kept")
    bl_options = {'UNDO'}

    corner_end: bpy.props.EnumProperty(
        name="Corner",
        description="Which end of the active cabinet the corner is at",
        items=[('AUTO', "Only Corner",
                "The corner it has; with one at both ends, the first it is "
                "the blind cabinet of"),
               ('LEFT', "Left End", "The corner at its left end"),
               ('RIGHT', "Right End", "The corner at its right end")],
        default='AUTO', options={'SKIP_SAVE'},
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        return hb_face_frame_OT_edit_blind_corner.poll(context)

    def invoke(self, context, event):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if self.corner_end == 'AUTO' and len(_blind_corners_of(root)) > 1:
            # Two corners: ask which, in the corner's own dialog.
            return bpy.ops.hb_face_frame.edit_blind_corner(
                'INVOKE_DEFAULT', start_swapped=True)
        return self.execute(context)

    def execute(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        resolved = _blind_corner_pair_for(
            root, None if self.corner_end == 'AUTO' else self.corner_end)
        if resolved is None:
            self.report({'WARNING'},
                        "There is no second cabinet in this corner to swap "
                        "with")
            return {'CANCELLED'}
        blind_obj, placed_obj, side = resolved
        _swap_blind_corner_roles(
            blind_obj, placed_obj, side,
            **_blind_corner_current_settings(blind_obj, placed_obj, side))
        return {'FINISHED'}


def _resize_to_corner(obj, props, corner_end, void):
    """Move obj's corner_end edge to (wall end - void) along its wall,
    keeping the far edge where it is; a negative void runs the edge past
    the wall end. False when nothing was changed (no void, or the wall
    length can't be read)."""
    if abs(void) < 1e-6:
        return False
    wall_len = _parent_wall_length(obj.parent)
    if wall_len is None:
        return False
    min_w = units.inch(1.0)
    x = obj.location.x
    if corner_end == 'RIGHT':
        props.width = max((wall_len - void) - x, min_w)
    else:  # 'LEFT'
        far_right = x + props.width
        props.width = max(far_right - void, min_w)
        obj.location.x = far_right - props.width
    return True


class hb_face_frame_OT_set_angled_corner_void_amount(bpy.types.Operator):
    """Configure how two cabinets meet at an angled (non-square) inside
    wall corner. The placed cabinet and its neighbor on the adjacent
    wall can be notched back symmetrically so their fronts meet along
    the corner's angle bisector, or left as placed.

    Ported from the reference implementation's angled-corner void
    dialog, adapted to the face-frame width/location model: each
    cabinet's origin sits at its left edge, so trimming the LEFT end
    requires both a width reduction and a matching +X location shift,
    while trimming the RIGHT end only reduces width.
    """
    bl_idname = "hb_face_frame.set_angled_corner_void_amount"
    bl_label = "Set Angled Corner Void Amount"
    bl_description = "Configure how cabinets meet at an angled wall corner"
    bl_options = {'UNDO'}

    angled_cabinet_name: bpy.props.StringProperty(
        name="Angled Cabinet Name", default="",
    )  # type: ignore
    current_cabinet_name: bpy.props.StringProperty(
        name="Placed Cabinet Name", default="",
    )  # type: ignore
    # Which side of the NEIGHBOR meets the corner. 'LEFT' = the placed
    # cabinet sits near the right end of its wall and the neighbor's left
    # end is at the corner; 'RIGHT' = mirror. The placed cabinet trims
    # its opposite end (the one facing the corner).
    meeting_side: bpy.props.EnumProperty(
        name="Meeting Side",
        items=[('LEFT', "Left", ""), ('RIGHT', "Right", "")],
        default='LEFT',
    )  # type: ignore
    # Which end of the PLACED cabinet faces the corner: 'LEFT' = its
    # low-x (origin) end, 'RIGHT' = its high-x end. Drives which edge is
    # anchored to the corner vertex.
    placed_corner_end: bpy.props.EnumProperty(
        name="Placed Corner End",
        items=[('LEFT', "Left", ""), ('RIGHT', "Right", "")],
        default='RIGHT',
    )  # type: ignore
    corner_angle_deg: bpy.props.FloatProperty(
        name="Corner Angle (degrees)", default=135.0,
    )  # type: ignore
    action: bpy.props.EnumProperty(
        name="Action",
        items=[
            ('VOID', "Create Void",
             "Notch both cabinets back so their fronts meet at the corner"),
            ('FILL', "Angle Back Into Corner",
             "Angle each cabinet's back into the corner for access, "
             "instead of leaving a void"),
            ('NONE', "Do Nothing", "Leave the cabinets as placed"),
        ],
        default='VOID',
    )  # type: ignore

    def _depths(self):
        placed = bpy.data.objects.get(self.current_cabinet_name)
        angled = bpy.data.objects.get(self.angled_cabinet_name)
        d_current = placed.face_frame_cabinet.depth if placed else 0.0
        d_angled = angled.face_frame_cabinet.depth if angled else 0.0
        return d_current, d_angled

    def _compute_voids(self, clamp=True):
        """Symmetric V-notch voids (in meters) so both fronts meet along
        the corner bisector. Derived from the two cabinet depths and the
        interior corner angle theta:
            void_current = (d_current * cos(theta) + d_angled) / sin(theta)
            void_angled  = (d_current + d_angled * cos(theta)) / sin(theta)
        Negative results (acute angles where the fronts don't actually
        cross) clamp to 0.
        """
        d_current, d_angled = self._depths()
        theta = math.radians(self.corner_angle_deg)
        sin_t = math.sin(theta)
        cos_t = math.cos(theta)
        if abs(sin_t) < 1e-4:
            return 0.0, 0.0
        void_current = (d_current * cos_t + d_angled) / sin_t
        void_angled = (d_current + d_angled * cos_t) / sin_t
        if not clamp:
            return void_current, void_angled
        return max(void_current, 0.0), max(void_angled, 0.0)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        layout = self.layout
        placed = bpy.data.objects.get(self.current_cabinet_name)
        angled = bpy.data.objects.get(self.angled_cabinet_name)
        if placed is None or angled is None:
            layout.label(text="Cabinet reference lost", icon='ERROR')
            return

        layout.label(text=f"Corner Angle: {self.corner_angle_deg:.1f}°",
                     icon='DRIVER_ROTATIONAL_DIFFERENCE')
        row = layout.row(align=True)
        row.label(text="Action:")
        row.prop(self, 'action', text="")

        if self.action == 'VOID':
            vc, va = self._compute_voids()
            box = layout.box()
            col = box.column(align=True)
            col.label(text="The cabinets will be notched back from the corner:")
            col.label(text=f"  {placed.name}: {vc * 39.37008:.4f} in")
            col.label(text=f"  {angled.name}: {va * 39.37008:.4f} in")
            col.label(text="Their fronts will meet at the angle bisector.")
        elif self.action == 'FILL':
            vc, va = self._compute_voids(clamp=False)
            box = layout.box()
            col = box.column(align=True)
            col.label(text="Fronts meet at the corner; each back runs on")
            col.label(text="into the wall corner, open to the other cabinet:")
            col.label(text=f"  {placed.name}: {vc * 39.37008:.4f} in")
            col.label(text=f"  {angled.name}: {va * 39.37008:.4f} in")
        else:
            layout.label(text="No changes will be made to the cabinets.")

    def execute(self, context):
        if self.action == 'NONE':
            return {'FINISHED'}

        placed = bpy.data.objects.get(self.current_cabinet_name)
        angled = bpy.data.objects.get(self.angled_cabinet_name)
        if placed is None or angled is None:
            self.report({'WARNING'}, "Cabinet missing; aborting angled setup")
            return {'CANCELLED'}

        placed_props = placed.face_frame_cabinet
        angled_props = angled.face_frame_cabinet

        if self.action == 'FILL':
            # Unclamped: with very different depths one front meets the
            # other past its wall end, so that cabinet grows and its back
            # angles in (negative Extend Back).
            void_current, void_angled = self._compute_voids(clamp=False)
            # Access into an angled corner: the same trim as Create Void
            # brings the fronts together, then each trimmed end's back
            # runs on by that amount so it reaches the wall corner. The
            # two angled sides then lie on one line from the front meet
            # to the wall corner, and (as for a square access corner)
            # the corner ends are left open and unfinished.
            with types_face_frame.suspend_recalc():
                for obj, props, end, void in (
                        (placed, placed_props, self.placed_corner_end,
                         void_current),
                        (angled, angled_props, self.meeting_side,
                         void_angled)):
                    if not _resize_to_corner(obj, props, end, void):
                        continue
                    key = end.lower()
                    setattr(props, f'extend_back_{key}', void)
                    setattr(props, f'wing_attached_{key}', False)
                    setattr(props, f'open_{key}_end', True)
                    setattr(props, f'{key}_finished_end_condition',
                            'UNFINISHED')
                    setattr(props, f'{key}_scribe', 0.0)
            types_face_frame.recalculate_face_frame_cabinet(placed)
            types_face_frame.recalculate_face_frame_cabinet(angled)
            return {'FINISHED'}

        void_current, void_angled = self._compute_voids()
        if void_current <= 0.0 and void_angled <= 0.0:
            return {'FINISHED'}

        # Anchor-then-size, position-independent: move the corner-side
        # edge to (corner_vertex - void) measured along the wall, and
        # keep the FAR edge where it currently sits (anchored against the
        # rest of the run / the opposite wall end). Width becomes the new
        # span between them. Needs no assumption about where the cabinet
        # was dropped, which is why this fixes both failures we hit:
        #   - plain in-place width shrink left them NOT MEETING (the
        #     corner edge was never moved in to corner - void);
        #   - move-corner-edge while preserving width made them meet but
        #     left the far edge OVERHANGING (width never adjusted).
        #
        # Let L = wall length, w = width, x = location.x (left edge).
        #   corner at HIGH-x (right) end: far edge = left, fixed at x.
        #     New right edge -> L - void  =>  new_w = (L - void) - x;
        #     location.x unchanged.
        #   corner at LOW-x (left) end: far edge = right, fixed at x + w.
        #     New left edge -> void  =>  new_w = (x + w) - void;
        #     location.x = (x + w) - new_w.
        # The neighbor's corner end is meeting_side; the placed cabinet's
        # is placed_corner_end (from the detector's wall-connection
        # direction).
        with types_face_frame.suspend_recalc():
            _resize_to_corner(
                placed, placed_props, self.placed_corner_end, void_current)
            _resize_to_corner(
                angled, angled_props, self.meeting_side, void_angled)

        # Single recalc each, after the batched prop writes.
        types_face_frame.recalculate_face_frame_cabinet(placed)
        types_face_frame.recalculate_face_frame_cabinet(angled)
        return {'FINISHED'}



# ---------------------------------------------------------------------------
# Operator: voided recessed corner sink base. A STANDARD sink base set at
# 45 degrees across a wall corner (per the product spec: "standard 24 inch
# sink base positioned at a 45 degree angle"), with vertical return panels
# closing the recess from each front corner back to its wall. The voids
# behind the angled back are left open - that is the product.
# ---------------------------------------------------------------------------
def _corner_sink_pull_out(scene_props, depth):
    """Pull-out along the corner bisector that lands each front corner
    of the 45-degree sink exactly base_cabinet_depth off its wall, so
    a standard-depth neighbor's face frame meets the angled front at
    the corner. Clamped at 0 for cabinets deep enough to reach that
    plane from the walls on their own.
    """
    return max(0.0,
               math.sqrt(2.0) * scene_props.base_cabinet_depth - depth)


def _corner_sink_layout(wall_len, width, depth, pull_out, wall_end):
    """Pure layout math for the 45-degree corner sink placement, in
    wall-local XY (wall runs +X, interior at -Y, corner at x=0 for
    LEFT / x=wall_len for RIGHT).

    Returns (origin, rot_z, ret_a, ret_b) where origin is the cabinet
    back-origin location, rot_z its rotation, and each ret is
    ((x, y), phi, run) for a return panel: location, Z rotation (the
    part's local -Y axis runs from the wall toward the cabinet's front
    corner), and run length. With pull_out 0 the cabinet's back corners
    touch both walls; pulling out slides it along the corner bisector
    and the returns grow to match.
    """
    r2 = math.sqrt(2.0)
    w2 = width / r2
    d2 = depth / r2
    p2 = pull_out / r2
    if wall_end == 'RIGHT':
        ox = wall_len - w2 - p2
        oy = -p2
        rot = -math.pi / 4.0
        flx, fly = ox - d2, oy - d2               # front-left corner
        frx, fry = flx + w2, fly - w2             # front-right corner
        ret_a = ((flx, 0.0), 0.0, -fly)           # to wall A (y = 0)
        ret_b = ((wall_len, fry), -math.pi / 2.0,
                 wall_len - frx)                  # to wall B (x = L)
    else:
        ox = p2
        oy = -w2 - p2
        rot = math.pi / 4.0
        flx, fly = ox + d2, oy - d2               # front-left corner
        frx, fry = flx + w2, fly + w2             # front-right corner
        ret_a = ((0.0, fly), math.pi / 2.0, flx)  # to wall B (x = 0)
        ret_b = ((frx, 0.0), 0.0, -fry)           # to wall A (y = 0)
    return (ox, oy), rot, ret_a, ret_b


def _commit_corner_sink(context, cab_obj, wall, wall_end):
    """Stamp a committed 45-degree corner-sink placement. Runs after the
    normal Sink finalize - the cabinet is a standard sink base; only the
    transform and markers are corner-specific. (Return panels were tried
    and removed: adjacent cabinets now butt straight up to the angled
    cabinet's corners, so the recess closes itself; revisit if a job
    needs the catalog's attached returns modeled.)"""
    try:
        wall_len = hb_types.GeoNodeWall(wall).get_input('Length')
    except Exception:
        return
    cab_props = cab_obj.face_frame_cabinet
    pull_out = _corner_sink_pull_out(context.scene.hb_face_frame,
                                     cab_props.depth)
    (ox, oy), rot, _ret_a, _ret_b = _corner_sink_layout(
        wall_len, cab_props.width, cab_props.depth, pull_out, wall_end)
    cab_obj.location = (ox, oy, 0.0)
    cab_obj.rotation_euler = (0.0, 0.0, rot)
    cab_obj['HB_CORNER_SINK_45'] = True
    cab_obj['HB_CS_PULL_OUT'] = pull_out
    cab_obj['HB_CS_WALL_END'] = wall_end


classes = (
    hb_face_frame_OT_place_cabinet,
    hb_face_frame_OT_place_appliance,
    hb_face_frame_OT_place_corner_cabinet,
    hb_face_frame_OT_set_blind_corner_void_amount,
    hb_face_frame_OT_make_blind_corner,
    hb_face_frame_OT_edit_blind_corner,
    hb_face_frame_OT_swap_blind_corner,
    hb_face_frame_OT_set_angled_corner_void_amount,
)


register, unregister = bpy.utils.register_classes_factory(classes)
