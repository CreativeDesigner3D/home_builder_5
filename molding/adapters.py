"""Per-library fact providers for the molding engine.

The engine works on world geometry plus a FACTS dict; these adapters
read each library's property groups / tags and produce those facts, so
the engine itself stays library-agnostic. Both HB5 libraries are
covered: face frame and frameless.
"""

import bpy
import mathutils

from . import engine
from .. import hb_types, units


# Roots eligible per molding type, per library.
_CROWN_TYPES = ('UPPER', 'TALL')
_BASE_TYPES = ('BASE', 'TALL', 'LAP_DRAWER')
_RAIL_TYPES = ('UPPER',)


def _face_frame_roots(scene, types):
    out = []
    for obj in scene.objects:
        if not obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            continue
        ffc = getattr(obj, 'face_frame_cabinet', None)
        if ffc is None or ffc.cabinet_type not in types:
            continue
        out.append(obj)
    return out


def _frameless_roots(scene, types):
    out = []
    for obj in scene.objects:
        if not (obj.get('IS_FRAMELESS_CABINET_CAGE')
                or obj.get('IS_FRAMELESS_PRODUCT_CAGE')):
            continue
        if obj.get('CABINET_TYPE', '') not in types:
            continue
        out.append(obj)
    return out


def _valance_roots(scene, crown_roots):
    """Valances that carry the crown across the gap they span: those
    whose top meets a crown cabinet's top. A valance hung flush with
    the bottom of the uppers takes no crown. Valances are typed BASE
    (their cabinet_type only seeds defaults), so the type filter alone
    drops them."""
    return [obj for obj in scene.objects
            if obj.get('IS_FACE_FRAME_CABINET_CAGE')
            and obj.get('IS_VALANCE_PRODUCT')
            and any(engine.members_touch(obj, root, align='top')
                    for root in crown_roots)]


def collect_targets(scene, molding_type):
    """Eligible molding-carrying roots in the room, across both
    libraries. molding_type in {'CROWN', 'BASE', 'LIGHT_RAIL'}."""
    types = {'CROWN': _CROWN_TYPES,
             'CAP': _CROWN_TYPES,
             'BASE': _BASE_TYPES,
             'LIGHT_RAIL': _RAIL_TYPES}[molding_type]
    out = _face_frame_roots(scene, types) + _frameless_roots(scene, types)
    if molding_type in ('CROWN', 'CAP'):
        out += [v for v in _valance_roots(scene, out) if v not in out]
    return out


def _housed_in_cabinet(obj):
    """True for an appliance a cabinet carries as part of itself: the
    refrigerator model a refrigerator cabinet builds inside its opening
    (tagged IS_CABINET_APPLIANCE), or any appliance cage parented
    somewhere under a cabinet cage."""
    if obj.get('IS_CABINET_APPLIANCE'):
        return True
    node = obj.parent
    while node is not None:
        if any(node.get(key) for key in _NESTED_CAGE_KEYS):
            return True
        node = node.parent
    return False


def collect_bridges(scene):
    """Floor-standing appliances that sit inside runs (dishwashers,
    ranges, freestanding refrigerators): they keep a run in one piece
    and contribute skip spans.

    Appliances housed BY a cabinet are not bridges: the cabinet is the
    run member and already spans that footprint. A refrigerator
    cabinet's own refrigerator model stands on the floor inside the
    cabinet; as a bridge it joined the chain on top of its cabinet and
    flipped the run."""
    out = []
    for obj in scene.objects:
        if not obj.get('IS_APPLIANCE'):
            continue
        if obj.matrix_world.translation.z > 0.02:
            continue  # mounted at height (wall ovens, OTR microwaves)
        if _housed_in_cabinet(obj):
            continue  # a cabinet's own appliance model
        out.append(obj)
    return out


# ---------------------------------------------------------------------------
# Support frame legs
# ---------------------------------------------------------------------------

# A leg face with less than this much room in front of it has no space
# for molding (a cabinet, appliance or wall stands against it).
_LEG_PROBE = units.inch(2.0)


def _leg_side_blocked(point, frame, blockers, walls):
    """True when a leg face has a cabinet, appliance or wall against it
    (``point`` is a world position just outside the face)."""
    for obj in blockers:
        if obj is frame:
            continue
        w, d, _h = engine.cage_dims(obj)
        local = obj.matrix_world.inverted() @ point
        if 0.0 <= local.x <= w and -d <= local.y <= 0.0:
            return True
    for wall in walls:
        local = wall.matrix_world.inverted() @ point
        xs = [c[0] for c in wall.bound_box]
        ys = [c[1] for c in wall.bound_box]
        if (min(xs) <= local.x <= max(xs)
                and min(ys) <= local.y <= max(ys)):
            return True
    return False


def leg_material(frame):
    """The finish a support frame's base molding takes: the frame's own
    style."""
    if frame.get('IS_FACE_FRAME_PRODUCT_CAGE') and frame.get('STYLE_NAME'):
        try:
            from ..product_libraries.face_frame import props_hb_face_frame
            ff = props_hb_face_frame.get_style_props()
            style = next((cs for cs in ff.cabinet_styles
                          if cs.name == frame.get('STYLE_NAME')), None)
            if style is not None:
                material, _rotated = style.get_finish_material()
                return material
        except Exception:
            return None
    return finish_material(frame)


def collect_leg_runs(scene, blockers):
    """Base molding paths around the legs of every support frame that
    asks for it.

    Returns ``[(frame, floor_z, [(points, closed), ...])]`` in world
    space: one path per leg, wound so the outside of the leg is to the
    RIGHT of travel. A leg standing free gets a closed loop; a face
    with a cabinet, appliance or wall against it is left bare and the
    path stops square at it.
    """
    from ..product_libraries.frameless import types_products as tp
    walls = [o for o in scene.objects if o.get('IS_WALL_BP')]
    out = []
    for frame in scene.objects:
        if not tp.is_support_frame(frame):
            continue
        if not frame.get(tp.LEG_BASE_MOLDING_KEY, False):
            continue
        floor_local, rects = tp.support_frame_leg_footprints(frame)
        if not rects:
            continue
        mw = frame.matrix_world
        flip = mw.to_3x3().determinant() < 0.0
        floor_z = (mw @ mathutils.Vector((0.0, 0.0, floor_local))).z
        paths = []
        for x0, x1, y0, y1 in rects:
            # Counter-clockwise from above: outside is right of travel.
            ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            if flip:
                ring.reverse()
            pts = [mw @ mathutils.Vector((x, y, floor_local))
                   for x, y in ring]
            pts = [mathutils.Vector((p.x, p.y)) for p in pts]
            kept = []
            for i in range(4):
                a, b = pts[i], pts[(i + 1) % 4]
                d = (b - a).normalized()
                mid = (a + b) * 0.5 + mathutils.Vector((d.y, -d.x)) * _LEG_PROBE
                kept.append(not _leg_side_blocked(
                    mathutils.Vector((mid.x, mid.y, floor_z + 0.005)),
                    frame, blockers, walls))
            if all(kept):
                paths.append((pts, True))
                continue
            if not any(kept):
                continue
            start = next(i for i in range(4) if not kept[i])
            run = None
            for k in range(1, 5):
                i = (start + k) % 4
                if kept[i]:
                    if run is None:
                        run = [pts[i]]
                    run.append(pts[(i + 1) % 4])
                elif run is not None:
                    paths.append((run, False))
                    run = None
            if run is not None:
                paths.append((run, False))
        if paths:
            out.append((frame, floor_z, paths))
    return out


# ---------------------------------------------------------------------------
# Facts
# ---------------------------------------------------------------------------

_RECESSED_FF_KICKS = {'NOTCH', 'LOOSE', 'FLOATING', 'BUN_FEET'}

# A toe kick this short is no kick: the bottom rail runs to the floor.
_KICKLESS_EPS = 0.0008


def _kickless_front(cage, ffc):
    """True when a recessed-kick cabinet is built with its toe kick
    height zeroed (a wide bottom rail standing on the floor) and no bay
    keeps a kick of its own: the front is flush to the floor, so the
    base molding mounts on it exactly as on a FLUSH kick."""
    if ffc.toe_kick_height > _KICKLESS_EPS:
        return False
    for child in _own_parts(cage):
        if not child.get('IS_FACE_FRAME_BAY_CAGE'):
            continue
        bp = getattr(child, 'face_frame_bay', None)
        if (bp is not None and bp.unlock_kick_height
                and bp.kick_height > _KICKLESS_EPS):
            return False
    return True

# Cages that are a cabinet in their own right rather than a part of the
# one above them.
_NESTED_CAGE_KEYS = ('IS_FACE_FRAME_CABINET_CAGE',
                     'IS_FRAMELESS_CABINET_CAGE',
                     'IS_FRAMELESS_PRODUCT_CAGE')


def _own_parts(cage):
    """Descendants that belong to CAGE's OWN face frame.

    An applied end panel is a face frame cabinet in its own right,
    parented to the cabinet it covers, and it carries its own rails,
    stiles and panels. children_recursive walks straight into one - and
    the panel's parts come out FIRST - so a plain recursive search
    reads the END's frame everywhere it means to read the FRONT's: the
    crown mounts off the panel's top rail instead of the rail the doors
    sit under, and the floor scan sees the panel's bottom rail (which
    runs to the floor by design) as a flush front.

    Stop at anything that is its own cabinet.
    """
    stack = list(cage.children)
    while stack:
        child = stack.pop()
        if any(child.get(key) for key in _NESTED_CAGE_KEYS):
            continue
        stack.extend(child.children)
        yield child


def _floor_flush_spans(cage):
    """LOCAL width spans (x0, x1) where a recessed-kick cabinet's
    front runs to the floor: a bay with its kick height zeroed builds
    its bottom rail down to the floor, and the mid stiles flanking it
    run to the floor with it - together they are the flush section the
    base molding wraps out of the recess. Read from the built geometry
    (it's exactly what's drawn); touching spans merge, so rail plus
    flanking stiles become one wrap. End stiles are handled by the
    stile facts instead."""
    found = []
    inv = cage.matrix_world.inverted()
    for child in _own_parts(cage):
        if child.get('hb_part_role') not in ('BOTTOM_RAIL', 'MID_STILE'):
            continue
        corners = [inv @ (child.matrix_world @ mathutils.Vector(c))
                   for c in child.bound_box]
        if min(c.z for c in corners) > 0.005:
            continue  # rail stops above the kick - bay is recessed
        xs = [c.x for c in corners]
        if max(xs) - min(xs) < 1e-4:
            continue
        found.append((min(xs), max(xs)))
    found.sort()
    merged = []
    for x0, x1 in found:
        if merged and x0 - merged[-1][1] < 1e-4:
            merged[-1] = (merged[-1][0], max(merged[-1][1], x1))
        else:
            merged.append((x0, x1))
    return merged


_FLOOR_STILE_ROLES = ('LEFT_STILE', 'MID_STILE', 'RIGHT_STILE')


def _refrigerator_skip_spans(cage):
    """LOCAL width spans (x0, x1) of the bays holding a refrigerator
    opening along their bottom: the refrigerator stands there on the
    floor, so the base molding covers the stiles either side and stops
    square at the opening. The span is the gap between the bay's two
    stiles, read from the built stiles (bays + 1 of them, left to
    right)."""
    from ..product_libraries.face_frame import solver_face_frame as sff
    bays = sorted((c for c in cage.children
                   if c.get('IS_FACE_FRAME_BAY_CAGE')),
                  key=lambda c: c.get('hb_bay_index', 0))
    fridge = [i for i, bay in enumerate(bays)
              if sff._refrigerator_back_top(bay) > 0.0]
    if not fridge:
        return []
    inv = cage.matrix_world.inverted()
    stiles = []
    for child in _own_parts(cage):
        if child.get('hb_part_role') not in _FLOOR_STILE_ROLES:
            continue
        corners = [inv @ (child.matrix_world @ mathutils.Vector(c))
                   for c in child.bound_box]
        xs = [c.x for c in corners]
        if max(xs) - min(xs) < 1e-4:
            continue
        stiles.append((min(xs), max(xs)))
    stiles.sort()
    if len(stiles) != len(bays) + 1:
        return []
    return [(stiles[i][1], stiles[i + 1][0]) for i in fridge
            if stiles[i + 1][0] - stiles[i][1] > 1e-4]


# Kick-face parts the base molding mounts against, front-most wins:
# the finish kick skin sits on the subfront, a loose kick carries its
# own front.
_KICK_FACE_ROLES = ('FINISH_TOE_KICK', 'LOOSE_KICK_FRONT',
                    'TOE_KICK_SUBFRONT')


def _measured_kick_setback(cage, ffc):
    """Setback from the CAGE front to the face the base molding mounts
    on, read from the front-most built kick-face part. The
    toe_kick_setback prop measures to the subfront from the cage
    front too, but a finish skin over the subfront moves the mounting
    face forward, so the built part is the one to read.
    Falls back to the prop when no kick-face part is built."""
    inv = cage.matrix_world.inverted()
    best = None
    for child in _own_parts(cage):
        if child.get('hb_part_role') not in _KICK_FACE_ROLES:
            continue
        corners = [inv @ (child.matrix_world @ mathutils.Vector(c))
                   for c in child.bound_box]
        if (max(c.z for c in corners) - min(c.z for c in corners) < 0.01
                or max(c.x for c in corners) - min(c.x for c in corners)
                < 0.01):
            continue  # dormant zero-size part
        y = min(c.y for c in corners)
        if best is None or y < best:
            best = y
    if best is None:
        return ffc.toe_kick_setback
    _width, depth, _height = engine.cage_dims(cage)
    return max(depth + best, 0.0)


# Tags hb5 stamps on the panels that cover a cabinet's back: the
# applied face-frame panel (PANELED / FALSE_FF / WORKING_FF), which is
# a nested cabinet, and the textured skin (BEADBOARD / SHIPLAP /
# V_GROOVE).
_APPLIED_PANEL_SIDE = 'hb_applied_to_cabinet_side'
_TEXTURED_PANEL_SIDE = 'hb_textured_panel_side'
# The boards standing on a textured back's backer.
_BOARD_FACE = 'hb_applied_board_face'


def _back_cover_boxes(obj):
    """Cage-local corner lists of every built panel covering OBJ's back:
    the plain FINISHED back, a textured back, or an applied (paneled /
    false / working face frame) back. Dormant zero-size parts are
    skipped."""
    inv = obj.matrix_world.inverted()
    V = mathutils.Vector
    for child in obj.children:
        if child.get(_APPLIED_PANEL_SIDE) == 'BACK':
            w, d, h = engine.cage_dims(child)
            local = [V((x, y, z)) for x in (0.0, w) for y in (-d, 0.0)
                     for z in (0.0, h)]
        elif (child.get('hb_part_role') == 'FINISHED_BACK'
              or child.get(_TEXTURED_PANEL_SIDE) == 'BACK'
              or child.get(_BOARD_FACE) == 'BACK'):
            local = [V(c) for c in child.bound_box]
        else:
            continue
        corners = [inv @ (child.matrix_world @ c) for c in local]
        if (max(c.z for c in corners) - min(c.z for c in corners) < 0.01
                or max(c.x for c in corners) - min(c.x for c in corners)
                < 0.01):
            continue  # dormant zero-size part
        yield corners


def _finished_back_offset(obj):
    """How far a finished back stands proud of the cage's back plane.

    A finished back is built as a SEPARATE panel layered behind the
    carcass (the carcass back keeps its own thickness), so an island's
    base molding has to wrap the panel's face - on the cage plane it
    ends up buried inside it. Paneled and textured backs stand out the
    same way. Measured off the built parts; 0 when there isn't one.
    """
    best = 0.0
    for corners in _back_cover_boxes(obj):
        best = max(best, max(c.y for c in corners))
    return best


def _finished_back_span(obj):
    """(x0, x1) in the cage's local X that its finished back covers,
    or None. The panel can run past the cage's own width - stretched
    across a dishwasher or leg standing beside it - and the island
    molding follows it there too."""
    span = None
    for corners in _back_cover_boxes(obj):
        x0 = min(c.x for c in corners)
        x1 = max(c.x for c in corners)
        span = (x0, x1) if span is None else (min(span[0], x0),
                                              max(span[1], x1))
    return span


def _rail_bays(cage):
    """Per-zone light-rail data for an upper: sorted (x0, x1, dz)
    zones partitioning the cabinet width. dz is the zone's bottom line
    relative to the CABINET's bottom line - bay offsets are measured
    from the bay level nearest the root line, so raised bays go
    positive and dropped bays negative. The stile gap between two bays
    goes to the LOWER zone (its stile runs down with it); end stiles
    go to their end bay's zone."""
    bays = []
    for child in cage.children:
        if not child.get('IS_FACE_FRAME_BAY_CAGE'):
            continue
        bp = getattr(child, 'face_frame_bay', None)
        if bp is None or bp.width <= 1e-4:
            continue
        x = child.matrix_local.translation.x
        bays.append([x, x + bp.width, child.matrix_local.translation.z])
    if not bays:
        return []
    bays.sort()
    ref = min((z for _x0, _x1, z in bays), key=abs)
    width, _depth, _height = engine.cage_dims(cage)
    zones = [[x0, x1, z - ref] for x0, x1, z in bays]
    zones[0][0] = 0.0
    zones[-1][1] = width
    for a, b in zip(zones, zones[1:]):
        if a[2] <= b[2]:
            a[1] = b[0]
        else:
            b[0] = a[1]
    return [tuple(z) for z in zones]


def _rail_skip_spans(cage):
    """Zones of an upper the BOTTOM-LINE light rail skips: bays whose
    bottom line sits off the cabinet's bottom line, as
    [(x0, x1, kind)]. kind says how the run line meets the zone:
    'OPEN' (raised bay - nothing at the run line, the rail returns to
    the wall at the zone edges) or 'BOX' (dropped bay - its box stands
    across the run line, the rail dies flush into it). Either way the
    zone carries its own rail at its own line - see
    engine.raised_rail_runs."""
    bays = _rail_bays(cage)
    if len(bays) < 2:
        return []
    out = []
    for x0, x1, dz in bays:
        if abs(dz) <= 0.02:
            continue
        kind = 'OPEN' if dz > 0.0 else 'BOX'
        if out and out[-1][2] == kind and x0 - out[-1][1] < 1e-4:
            out[-1] = (out[-1][0], x1, kind)
        else:
            out.append((x0, x1, kind))
    return out


def _top_rail_width(cage):
    """Width of the built TOP_RAIL face-frame part, read from the
    geometry rather than the style props - it's exactly what's drawn."""
    for child in _own_parts(cage):
        if child.get('hb_part_role') != 'TOP_RAIL':
            continue
        try:
            width = hb_types.GeoNodeObject(child).get_input('Width')
        except Exception:
            width = None
        if width:
            return width
    return None


def _wall_bounds(scene):
    bounds = []
    for wall in scene.objects:
        if not wall.get('IS_WALL_BP'):
            continue
        corners = [wall.matrix_world @ mathutils.Vector(c)
                   for c in wall.bound_box]
        xs = [c.x for c in corners]
        ys = [c.y for c in corners]
        bounds.append((min(xs), max(xs), min(ys), max(ys)))
    return bounds


def _near_wall(point_xy, wall_bounds, tolerance=0.05):
    for x0, x1, y0, y1 in wall_bounds:
        if (x0 - tolerance <= point_xy.x <= x1 + tolerance
                and y0 - tolerance <= point_xy.y <= y1 + tolerance):
            return True
    return False


def _frameless_end_finished(obj, side, wall_bounds):
    """Frameless has no per-end exposure props: an end reads finished
    (molding wraps it) when it is NOT against a wall."""
    width, depth, _ = engine.cage_dims(obj)
    mw = obj.matrix_world
    x = 0.0 if side == 'left' else width
    mid = mw @ mathutils.Vector((x, -depth / 2.0, 0.0))
    outward3 = mw.to_3x3() @ mathutils.Vector(
        (-1.0 if side == 'left' else 1.0, 0.0, 0.0))
    outward = mathutils.Vector((outward3.x, outward3.y))
    if outward.length > 1e-6:
        outward.normalize()
    probe = mathutils.Vector((mid.x, mid.y)) + outward * 0.03
    return not _near_wall(probe, wall_bounds)


def finish_material(obj):
    """The exterior finish material of the cabinet's assigned style,
    resolved through its library's style system. None for appliances
    or when no style / material resolves."""
    try:
        if obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            style_name = obj.get('STYLE_NAME')
            if not style_name:
                return None
            from ..product_libraries.face_frame import props_hb_face_frame
            ff = props_hb_face_frame.get_style_props()
            style = next((cs for cs in ff.cabinet_styles
                          if cs.name == style_name), None)
            if style is None:
                return None
            material, _rotated = style.get_finish_material()
            return material
        if (obj.get('IS_FRAMELESS_CABINET_CAGE')
                or obj.get('IS_FRAMELESS_PRODUCT_CAGE')):
            from .. import hb_project
            main = hb_project.get_main_scene()
            props = getattr(main, 'hb_frameless', None)
            if props is None or not props.cabinet_styles:
                return None
            index = obj.get('CABINET_STYLE_INDEX', 0)
            if not 0 <= index < len(props.cabinet_styles):
                return None
            material, _rotated = \
                props.cabinet_styles[index].get_finish_material()
            return material
    except Exception:
        return None
    return None


def _front_clips(obj):
    """{'left': size, 'right': size} for the front corners a cabinet
    has clipped off at 45 degrees (decorative corner styles that clip
    rather than turn a post), read from what the cabinet built, or None.
    Crown and light rail follow the clip round the corner."""
    if obj.get('DECORATIVE_CORNER_STYLE') not in ('CLIPPED', 'GOTHIC'):
        return None
    size = float(obj.get('DECORATIVE_CORNER_SIZE') or 0.0)
    if size <= 0.0:
        return None
    corners = str(obj.get('DECORATIVE_CORNERS') or '').split(',')
    clips = {'left': size if 'FRONT_LEFT' in corners else 0.0,
             'right': size if 'FRONT_RIGHT' in corners else 0.0}
    return clips if (clips['left'] or clips['right']) else None


def build_facts(scene, members):
    """FACTS dict (keyed by id(obj)) for the engine, covering every
    member: role, corner data, kick config, finished ends."""
    wall_bounds = _wall_bounds(scene)
    facts = {}
    for obj in members:
        if obj.get('IS_APPLIANCE'):
            facts[id(obj)] = {'role': 'APPLIANCE', 'corner': None,
                              'kick': {'skip': True, 'setback': 0.0},
                              'finished_left': False,
                              'finished_right': False}
            continue

        if obj.get('IS_FACE_FRAME_CABINET_CAGE'):
            ffc = obj.face_frame_cabinet
            corner = None
            if getattr(ffc, 'corner_type', 'NONE') != 'NONE':
                corner = {'ld': ffc.left_depth, 'rd': ffc.right_depth,
                          'diagonal': ffc.corner_type == 'DIAGONAL'}
            if obj.get('CLASS_NAME') in ('RefrigeratorCabinet',
                                         'LaundryCabinet'):
                # The end stiles run to the floor and carry molding
                # like legs; the opening between them (where the
                # refrigerator sits) has no kick face behind it, so it
                # is skipped outright - never a RECESS to opt into.
                # The molding ends square at the opening edges with no
                # return onto the stiles' inner faces.
                kick = {
                    'skip': False,
                    'setback': getattr(ffc, 'face_frame_thickness',
                                       0.0) or units.inch(0.75),
                    'middle_skip': True,
                    'stile_left': True,
                    'stile_right': True,
                    'stile_left_w': ffc.left_stile_width,
                    'stile_right_w': ffc.right_stile_width,
                }
            elif obj.get('IS_LEG_PRODUCT'):
                # Leg products: the leg's foot stays bare - base
                # molding runs INSIDE the toe kick, across the leg at
                # the setback line (at the front for columns /
                # stile-only legs, which have no kick). Finished sides
                # wrap from the setback line to the rear via the
                # finished-end treatment.
                leg = getattr(obj, 'leg_product', None)
                has_kick = (leg is not None and not leg.is_column
                            and not leg.only_stile
                            and leg.toe_kick_height > 0.0)
                # A desk support leg has no kick: nothing runs past it.
                from ..product_libraries.face_frame import support_leg
                kick = {
                    'skip': bool(support_leg.kind(obj)),
                    'leg': True,
                    'setback': leg.toe_kick_setback if has_kick else 0.0,
                }
            elif (ffc.toe_kick_type not in _RECESSED_FF_KICKS
                  or _kickless_front(obj, ffc)):
                kick = {'skip': False, 'setback': 0.0}
            else:
                kick = {
                    'skip': False,
                    'setback': _measured_kick_setback(obj, ffc),
                    'stile_left': ffc.extend_left_stile_to_floor,
                    'stile_right': ffc.extend_right_stile_to_floor,
                    'stile_left_w': ffc.left_stile_width,
                    'stile_right_w': ffc.right_stile_width,
                }
                flush = _floor_flush_spans(obj)
                if flush:
                    kick['flush_spans'] = flush
            if not kick.get('middle_skip') and not obj.get('IS_LEG_PRODUCT'):
                skips = _refrigerator_skip_spans(obj)
                if skips:
                    kick['skip_spans'] = skips
            fin_l = getattr(ffc, 'left_finished_end_condition',
                            'UNFINISHED') not in ('UNFINISHED', '', None)
            fin_r = getattr(ffc, 'right_finished_end_condition',
                            'UNFINISHED') not in ('UNFINISHED', '', None)
            if obj.get('IS_LEG_PRODUCT'):
                # Legs carry their exposure on leg_product.finish_type,
                # not the generic finished-end conditions: a finished
                # side gets the molding wrapped around it to the rear
                # (INTERMEDIATE legs sit between cabinets - no wrap).
                ft = getattr(getattr(obj, 'leg_product', None),
                             'finish_type', '')
                fin_l = fin_l or ft in ('FINISH_LEFT', 'FINISH_BOTH')
                fin_r = fin_r or ft in ('FINISH_RIGHT', 'FINISH_BOTH')
            if obj.get('IS_VALANCE_PRODUCT'):
                # A valance's ends are its return panels.
                vp = getattr(obj, 'valance_product', None)
                fin_l = fin_l or bool(getattr(vp, 'finish_left', False))
                fin_r = fin_r or bool(getattr(vp, 'finish_right', False))
            # Crown mounting datum: the DOOR TOP (face-frame opening top
            # plus the door's top overlay). The room's crown reveal is
            # measured up from here, matching the crown detail drawing.
            crown_mount = None
            rail = _top_rail_width(obj)
            if rail:
                overlay = max(
                    getattr(ffc, 'default_top_overlay', 0.0) or 0.0, 0.0)
                crown_mount = {'rail_width': rail, 'door_overlay': overlay}
            facts[id(obj)] = {'role': 'CABINET', 'corner': corner,
                              'kick': kick,
                              'clips': _front_clips(obj),
                              'crown_mount': crown_mount,
                              'back_off': _finished_back_offset(obj),
                              'back_span': _finished_back_span(obj),
                              'finished_left': fin_l,
                              'finished_right': fin_r}
            if ffc.cabinet_type == 'UPPER':
                skips = _rail_skip_spans(obj)
                if skips:
                    facts[id(obj)]['rail_skips'] = skips
                    facts[id(obj)]['rail_bays'] = _rail_bays(obj)
            continue

        # Frameless (cabinet or product cage).
        corner = None
        if obj.get('IS_CORNER_CABINET'):
            corner = {'ld': obj.get('Left Depth'),
                      'rd': obj.get('Right Depth'),
                      'diagonal': obj.get('CORNER_TYPE') == 'DIAGONAL'}
        setback = obj.get('Toe Kick Setback', 0.0) or 0.0
        kick = {'skip': False, 'setback': setback}
        facts[id(obj)] = {
            'role': 'CABINET', 'corner': corner, 'kick': kick,
            'back_off': _finished_back_offset(obj),
            'back_span': _finished_back_span(obj),
            'finished_left': _frameless_end_finished(obj, 'left',
                                                     wall_bounds),
            'finished_right': _frameless_end_finished(obj, 'right',
                                                      wall_bounds),
        }
    return facts
