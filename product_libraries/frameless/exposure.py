"""Which ends of a frameless cabinet show, and the finish they get.

Each end of a cabinet is one of three things: open to the room
(EXPOSED), partly covered (PARTIAL: a shallower or shorter neighbour
leaves some of it showing) or covered (UNEXPOSED: a wall, an appliance
or other cabinets hide all of it). An open or partly covered end takes
the room's default finished end, a covered one goes back to unfinished.

Everything is measured in world space, as boxes: an end is covered by
whatever box has a face lying on it, over the part of the end that face
overlaps. That reads the same for a neighbour on the same wall, a run
turning the corner on the next wall, an island and a peninsula.

The back is read the same way, across the cabinet's width: one a wall
or other cabinets stand behind stays unfinished, one that shows (an
island, a peninsula) takes the room's default finished back. A room
with no walls drawn says nothing about what is behind a cabinet, so
backs are left alone there.

The top of a wall or tall cabinet goes by how high it is: one at or
below TOP_SEEN_HEIGHT can be looked down on and is finished, a higher
one is out of sight and stays unfinished. A base cabinet's top is under
the countertop and stays unfinished, and so does its bottom: the toe kick
hides the underside, and an unfinished interior is the inside face. The
bottom of a tall cabinet goes the same way while a door or drawer front
closes the opening on it; one standing open shows its bottom and is
finished.

A corner cabinet's ends are the far ends of its two wings, as deep as
each wing. Its two backs are read one at a time, like the back of a
straight cabinet, and its top and bottom go by the straight cabinet of
the same height: base, tall or wall.

A cabinet lined with a prefinished plywood has its box made of that
board right through, so an end or back of it that shows takes an applied
panel where the room would have finished the side itself.

An end set by hand is left alone until it is handed back to automatic.
"""
import bpy
import traceback
from bpy.app.handlers import persistent
from mathutils import Vector

from ... import hb_types, hb_utils, units
from . import solver_frameless

# Faces closer than this lie on each other.
TOUCH = units.inch(1.0 / 16.0)
# A wall this close to an end covers it: the gap is a scribe or a filler.
WALL_GAP = units.inch(3.0)
# A neighbour this much shorter or shallower still covers the whole end.
SLACK = units.inch(0.25)
# Walls meeting at an angle the box test can't read: how close the next
# wall has to start to the end of this one to close it.
WALL_JOIN = units.inch(6.0)
# A range or dishwasher slides into an opening between cabinets: the
# side facing it is hidden even with the opening's clearance beside it,
# a little overlap, or the unit standing a bit short of the counter.
SLIDE_IN_TYPES = ('RANGE', 'DISHWASHER')
SLIDE_IN_GAP = units.inch(0.5)
SLIDE_IN_SHORT = units.inch(1.0)

# The top of a wall or tall cabinet shows when it is no higher than this.
TOP_SEEN_HEIGHT = units.inch(72.0)

SIDES = ('LEFT', 'RIGHT')
# A corner cabinet has a back along each of its two walls.
CORNER_BACKS = ('LEFT_BACK', 'RIGHT_BACK')
BACKS = ('BACK',) + CORNER_BACKS
# Every face this module settles: the ends, the backs, the top of a
# base, wall or tall cabinet, then the bottom of a base or tall.
AUTO_SIDES = SIDES + BACKS + ('TOP', 'BOTTOM')
# Faces only ever set by hand through the menus, which mark them: one
# never settled here is taken as it was built, whatever that is.
_MENU_ONLY_SIDES = ('TOP', 'BOTTOM') + CORNER_BACKS
# What a face is in before it is first settled here: every carcass part
# is built finished on its outside face.
BUILT_AS = {'LEFT': 'FINISHED', 'RIGHT': 'FINISHED', 'BACK': 'FINISHED',
            'LEFT_BACK': 'FINISHED', 'RIGHT_BACK': 'FINISHED',
            'TOP': 'FINISHED', 'BOTTOM': 'FINISHED'}
AUTO_KEY = 'hb_end_auto_'      # + side.lower(): the condition set here last
MANUAL_KEY = 'hb_end_manual_'  # + side.lower(): set by hand, leave alone

COVER_TAGS = ('IS_FRAMELESS_CABINET_CAGE', 'IS_FRAMELESS_PRODUCT_CAGE',
              'IS_FACE_FRAME_CABINET_CAGE', 'IS_APPLIANCE')
WATCH_TAGS = COVER_TAGS + ('IS_WALL_BP',)


# ---------------------------------------------------------------------------
# Boxes
# ---------------------------------------------------------------------------

def _cage_box(obj):
    """((x0, x1), (y0, y1), (z0, z1)) of a cage in its own space."""
    cage = hb_types.GeoNodeObject(obj)
    spans = []
    for axis in 'XYZ':
        size = cage.get_input('Dim ' + axis)
        try:
            mirrored = bool(cage.get_input('Mirror ' + axis))
        except Exception:
            mirrored = False
        spans.append((-size, 0.0) if mirrored else (0.0, size))
    return tuple(spans)


def _wall_box(obj):
    wall = hb_types.GeoNodeWall(obj)
    return ((0.0, wall.get_input('Length')),
            (0.0, wall.get_input('Thickness')),
            (0.0, wall.get_input('Height')))


def _is_cover(obj):
    if not any(obj.get(tag) for tag in COVER_TAGS):
        return False
    if (obj.get('IS_BASE_ASSEMBLY') or obj.get('IS_L_CROWN')
            or obj.get('IS_CAGE_GROUP')):
        return False
    # A hood's cage runs to the ceiling; the hood itself hides nothing.
    if obj.get('IS_APPLIANCE') and obj.get('APPLIANCE_TYPE') == 'HOOD':
        return False
    return True


def is_corner(obj):
    return (bool(obj.get('IS_FRAMELESS_CABINET_CAGE'))
            and solver_frameless.carcass_kind(obj) in solver_frameless.CORNER_KINDS)


def cabinet_kind(obj):
    """'BASE', 'TALL' or 'UPPER' for a straight or corner cabinet: a
    corner is finished by the rules of the straight cabinet it matches."""
    if is_corner(obj):
        if solver_frameless.carcass_kind(obj) == 'CORNER_UPPER':
            return 'UPPER'
        return 'TALL' if obj.get('CABINET_TYPE') == 'TALL' else 'BASE'
    return solver_frameless.carcass_kind(obj)


def is_auto_cabinet(obj):
    """A straight or corner frameless cabinet: the ends this module
    settles."""
    return (bool(obj.get('IS_FRAMELESS_CABINET_CAGE'))
            and not obj.get('IS_CAGE_GROUP')
            and (solver_frameless.carcass_kind(obj) in solver_frameless.STRAIGHT_KINDS
                 or is_corner(obj)))


def _wing_depths(obj, box):
    """(left, right) depths of a corner cabinet's two wings."""
    depth = box[1][1] - box[1][0]
    return (float(solver_frameless.prompt(obj, 'Left Depth', depth)),
            float(solver_frameless.prompt(obj, 'Right Depth', depth)))


def _cover_boxes(obj, box):
    """What ``obj`` hides its neighbours with: its box, or a corner
    cabinet's two wings, which leave the room in front of them open."""
    if not is_corner(obj):
        return (box,)
    (x0, x1), (y0, y1), zs = box
    left, right = _wing_depths(obj, box)
    return (((x0, min(x0 + left, x1)), (y0, y1), zs),
            ((x0, x1), (max(y1 - right, y0), y1), zs))


class Scan:
    """The boxes of one scene, read once."""

    def __init__(self, scene):
        self.covers = []   # (obj, world matrix, box)
        self.walls = []
        self.cabinets = []
        for obj in scene.objects:
            try:
                if 'IS_WALL_BP' in obj:
                    self.walls.append((obj, obj.matrix_world.copy(), _wall_box(obj)))
                elif _is_cover(obj):
                    entry = (obj, hb_utils.world_matrix(obj), _cage_box(obj))
                    self.covers.extend(
                        (entry[0], entry[1], part)
                        for part in _cover_boxes(obj, entry[2]))
                    if is_auto_cabinet(obj):
                        self.cabinets.append(entry)
            except Exception:
                continue

    def signature(self):
        """Changes whenever anything that decides an end moves or resizes."""
        rows = []
        for obj, mw, box in self.covers + self.walls:
            rows.append((obj.name,
                         tuple(round(v, 5) for row in mw for v in row),
                         tuple(round(v, 5) for span in box for v in span)))
        # A tall cabinet's bottom goes by the fronts on it.
        for obj, _mw, _box in self.cabinets:
            if cabinet_kind(obj) == 'TALL':
                rows.append((obj.name, ('closed',),
                             (bottom_opening_closed(obj),)))
        for obj, _mw, _box in self.cabinets:
            if lined_with_ply(obj):
                rows.append((obj.name, ('ply lined',), ()))
        rows.sort(key=repr)
        return tuple(rows)


def _box_in(frame_inv, mw, box):
    """The box seen from another object's space, as spans, when it stands
    square to that object. None when it is turned at an angle."""
    m = frame_inv @ mw
    rot = m.to_3x3()
    for col in range(3):
        axis = rot.col[col]
        if axis.length < 1e-6:
            return None
        axis = axis / axis.length
        if max(abs(axis.x), abs(axis.y), abs(axis.z)) < 0.9995:
            return None
    xs, ys, zs = [], [], []
    for x in box[0]:
        for y in box[1]:
            for z in box[2]:
                p = m @ Vector((x, y, z))
                xs.append(p.x)
                ys.append(p.y)
                zs.append(p.z)
    return ((min(xs), max(xs)), (min(ys), max(ys)), (min(zs), max(zs)))


def _union_area(rects):
    """Area covered by axis-aligned (a0, a1, b0, b1) rectangles."""
    if not rects:
        return 0.0
    cuts_a = sorted({v for r in rects for v in r[:2]})
    cuts_b = sorted({v for r in rects for v in r[2:]})
    area = 0.0
    for i in range(len(cuts_a) - 1):
        a = (cuts_a[i] + cuts_a[i + 1]) / 2.0
        for j in range(len(cuts_b) - 1):
            b = (cuts_b[j] + cuts_b[j + 1]) / 2.0
            if any(r[0] <= a <= r[1] and r[2] <= b <= r[3] for r in rects):
                area += (cuts_a[i + 1] - cuts_a[i]) * (cuts_b[j + 1] - cuts_b[j])
    return area


def _wall_end_closed(cab_obj, side, box, scan):
    """A cabinet at the end of its own wall, where the next wall starts
    at an angle: the corner closes the end. A corner cabinet's left end
    runs along the wall only when it is turned to stand at the wall's
    right end, where the next wall is behind it, not at that end."""
    if is_corner(cab_obj) and (side == 'LEFT'
                               or abs(cab_obj.rotation_euler.z) > 0.01):
        return False
    parent = cab_obj.parent
    if parent is None or 'IS_WALL_BP' not in parent:
        return False
    try:
        length = hb_types.GeoNodeWall(parent).get_input('Length')
    except Exception:
        return False
    x0 = cab_obj.location.x + box[0][0]
    x1 = cab_obj.location.x + box[0][1]
    if side == 'LEFT' and x0 <= WALL_GAP:
        end = parent.matrix_world @ Vector((0.0, 0.0, 0.0))
    elif side == 'RIGHT' and x1 >= length - WALL_GAP:
        end = parent.matrix_world @ Vector((length, 0.0, 0.0))
    else:
        return False
    for wall_obj, mw, wbox in scan.walls:
        if wall_obj is parent:
            continue
        for x in wbox[0]:
            p = mw @ Vector((x, 0.0, 0.0))
            if (Vector((p.x, p.y)) - Vector((end.x, end.y))).length <= WALL_JOIN:
                return True
    return False


def side_exposure(cab_obj, side, scan):
    """'EXPOSED', 'PARTIAL' or 'UNEXPOSED' for one end of a cabinet, or
    for one of its backs."""
    entry = next((e for e in scan.cabinets if e[0] is cab_obj), None)
    if entry is None:
        entry = (cab_obj, hb_utils.world_matrix(cab_obj), _cage_box(cab_obj))
    _obj, mw, box = entry
    inv = mw.inverted_safe()
    (x0, x1), (y0, y1), (z0, z1) = box
    if side == 'LEFT_BACK':
        # The left wing's back, seen across the corner's depth.
        axis, across = 0, 1
        plane, out = x0, -1.0
        a_lo, a_hi = y0, y1
    elif side in ('BACK', 'RIGHT_BACK'):
        # The back face, seen across the width.
        axis, across = 1, 0
        plane, out = y1, 1.0
        a_lo, a_hi = x0, x1
    elif is_corner(cab_obj):
        left, right = _wing_depths(cab_obj, box)
        if side == 'LEFT':
            # The far end of the left wing, seen across its depth.
            axis, across = 1, 0
            plane, out = y0, -1.0
            a_lo, a_hi = x0, min(x0 + left, x1)
        else:
            axis, across = 0, 1
            plane, out = x1, 1.0
            a_lo, a_hi = max(y1 - right, y0), y1
    else:
        axis, across = 0, 1
        plane = x0 if side == 'LEFT' else x1
        out = -1.0 if side == 'LEFT' else 1.0
        a_lo, a_hi = y0, y1
    full = (a_hi - a_lo) * (z1 - z0)
    if full <= 0.0:
        return 'EXPOSED'

    rects = []

    def cover(spans, gap, overlap=TOUCH, short=SLACK):
        near = spans[axis][1] if out < 0.0 else spans[axis][0]
        far = spans[axis][0] if out < 0.0 else spans[axis][1]
        # The face toward this end lies on it (or within the gap, for a
        # wall), and the box stands outside the cabinet.
        dist = (near - plane) * out
        if dist < -overlap or dist > gap:
            return
        if (far - plane) * out <= max(dist, 0.0):
            return
        a0 = max(spans[across][0] - SLACK, a_lo)
        a1 = min(spans[across][1] + SLACK, a_hi)
        b0, b1 = max(spans[2][0] - SLACK, z0), min(spans[2][1] + short, z1)
        if a1 - a0 > SLACK * 2 and b1 - b0 > SLACK * 2:
            rects.append((a0, a1, b0, b1))

    for obj, omw, obox in scan.covers:
        if obj is cab_obj:
            continue
        spans = _box_in(inv, omw, obox)
        if spans is None:
            continue
        if (side not in BACKS and obj.get('IS_APPLIANCE')
                and obj.get('APPLIANCE_TYPE') in SLIDE_IN_TYPES):
            cover(spans, SLIDE_IN_GAP, SLIDE_IN_GAP, SLIDE_IN_SHORT)
        else:
            cover(spans, TOUCH)
    for obj, omw, obox in scan.walls:
        spans = _box_in(inv, omw, obox)
        if spans is not None:
            cover(spans, WALL_GAP)

    covered = _union_area(rects)
    if covered >= full - 1e-7:
        return 'UNEXPOSED'
    if side not in BACKS and _wall_end_closed(cab_obj, side, box, scan):
        return 'UNEXPOSED'
    if covered > 1e-7:
        return 'PARTIAL'
    return 'EXPOSED'


# Cabinets whose top is settled here: a base is always unfinished, the
# others go by height.
AUTO_TOP_KINDS = ('BASE', 'UPPER', 'TALL')


def takes_auto_top(cab_obj):
    """A cabinet whose top is settled here."""
    return cabinet_kind(cab_obj) in AUTO_TOP_KINDS


# Cabinets whose bottom is settled here: a base is always unfinished, a
# tall goes by whether a front closes its lowest opening.
AUTO_BOTTOM_KINDS = ('BASE', 'TALL')


def takes_auto_bottom(cab_obj):
    """A cabinet whose bottom is settled here."""
    return cabinet_kind(cab_obj) in AUTO_BOTTOM_KINDS


def bottom_opening_closed(cab_obj):
    """True when a front closes the opening standing on the bottom. Where
    several stand on it side by side, every one has to be closed. A
    cabinet with no openings has nothing closing it."""
    lowest, closed = None, False
    inv = hb_utils.world_matrix(cab_obj).inverted()
    queue = list(cab_obj.children)
    while queue:
        obj = queue.pop()
        if not obj.get('IS_GEONODE_CAGE') or obj.get('IS_FRAMELESS_LADDER_CAGE'):
            continue
        shut = any(c.get('IS_CABINET_FRONT') for c in obj.children)
        inner = [c for c in obj.children if c.get('IS_GEONODE_CAGE')
                 and not c.get('IS_FRAMELESS_INTERIOR_CAGE')]
        if not shut and (inner or not obj.get('IS_FRAMELESS_OPENING_CAGE')):
            queue.extend(inner)
            continue
        z = (inv @ hb_utils.world_matrix(obj)).translation.z
        if lowest is None or z < lowest - TOUCH:
            lowest, closed = z, shut
        elif z <= lowest + TOUCH:
            closed = closed and shut
    return closed


def bottom_condition(cab_obj):
    """'UNFINISHED' for a bottom out of sight, else 'FINISHED'."""
    if cabinet_kind(cab_obj) == 'TALL' and not bottom_opening_closed(cab_obj):
        return 'FINISHED'
    return 'UNFINISHED'


def top_condition(mw, box, kind='UPPER'):
    """'FINISHED' for a top low enough to be seen, else 'UNFINISHED'."""
    if kind == 'BASE':
        return 'UNFINISHED'
    top = max((mw @ Vector((x, y, z))).z
              for x in box[0] for y in box[1] for z in box[2])
    return 'FINISHED' if top <= TOP_SEEN_HEIGHT + TOUCH else 'UNFINISHED'


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------

def _settings(scene):
    props = scene.hb_frameless
    end = getattr(props, 'default_finished_end', 'FINISHED')
    back = getattr(props, 'default_finished_back', 'FINISHED')
    # Applied panels are not built on a corner's backs: one that shows is
    # finished itself.
    corner_back = 'UNFINISHED' if back == 'UNFINISHED' else 'FINISHED'
    return (bool(getattr(props, 'auto_finished_ends', True)),
            {'LEFT': end, 'RIGHT': end, 'BACK': back,
             'LEFT_BACK': corner_back, 'RIGHT_BACK': corner_back})


def target_condition(state, default):
    if state == 'UNEXPOSED' or default == 'UNFINISHED':
        return 'UNFINISHED'
    # A partly covered end takes the default too: an applied panel is
    # built inside the cabinet's width, so it stays clear of the
    # neighbour that covers part of the end.
    return default


def lined_with_ply(cab_obj):
    """True when the box is a prefinished plywood right through: it can't
    be finished outside and lined inside. A Finished Interior cabinet is
    the exterior material throughout, so it is not."""
    from .operators import ops_finished_ends
    if cab_obj.get('Finished Interior', False):
        return False
    style = ops_finished_ends._cabinet_style(cab_obj)
    return style is not None and style.interior_is_prefinished_ply()


def built_condition(cab_obj, side, target):
    """``target`` as this cabinet can be built: a finished end or back on
    a plywood lined box is a panel applied over it."""
    if (target == 'FINISHED' and side in SIDES + ('BACK',)
            and lined_with_ply(cab_obj)):
        return 'SLAB'
    return target


def is_manual(cab_obj, side):
    return bool(cab_obj.get(MANUAL_KEY + side.lower(), False))


def set_manual(cab_obj, side, manual=True):
    key = MANUAL_KEY + side.lower()
    if manual:
        cab_obj[key] = True
    elif key in cab_obj:
        del cab_obj[key]


def _built_as(cab_obj, side):
    """The condition a face is in before it is first settled here."""
    if side in ('TOP', 'BOTTOM'):
        from .operators import ops_finished_ends
        style = ops_finished_ends._cabinet_style(cab_obj)
        if style is not None and style.exterior_two_sided():
            # A board made the same both faces: a top or bottom is the interior
            # material until it is marked.
            return 'UNFINISHED'
    return BUILT_AS[side]


def _apply(context, cab_obj, side, target):
    """Put the end in ``target``. Returns True when it changed."""
    from .operators import ops_finished_ends
    current = ops_finished_ends.finish_condition(cab_obj, side)
    if current is None:
        return False
    key = AUTO_KEY + side.lower()
    # An end that is not the way this left it was set by hand, here or
    # before ends looked after themselves: it stays as it is.
    first = key not in cab_obj
    last = cab_obj.get(key, _built_as(cab_obj, side))
    if current not in ('SLAB', '5PIECE'):
        part = solver_frameless.carcass_parts(cab_obj).get(
            ops_finished_ends.FINISH_SIDE_ROLES[side])
        if part is not None and 'Finish Bottom' not in part:
            # Never marked either way: how it reads goes by the boards the
            # style is cut from, so a new material is no hand edit.
            last = current
    if current != last and not (side in _MENU_ONLY_SIDES and first):
        set_manual(cab_obj, side)
        return False
    if cab_obj.get(key) != target:
        cab_obj[key] = target
    if current == target:
        # A top or bottom settled for the first time: the ends of the
        # sides are banded to go with it, so the cabinet is painted again.
        return first and side in _MENU_ONLY_SIDES
    panels = ('SLAB', '5PIECE')
    if current in panels or target in panels:
        ops_finished_ends.set_finish_condition(context, cab_obj, side, target)
        if solver_frameless.EXTERIOR_THICKNESS_KEY in cab_obj:
            # The panel was built before the side under it went over to
            # the interior board, which can be another thickness.
            solver_frameless.recalculate_cabinet(cab_obj)
    else:
        part = solver_frameless.carcass_parts(cab_obj).get(
            ops_finished_ends.FINISH_SIDE_ROLES[side])
        if part is None:
            return False
        part['Finish Top'] = False
        part['Finish Bottom'] = target == 'FINISHED'
    return True


def _clear_guessed_top(cab_obj):
    """Hand back a wall cabinet top that was marked as set by hand only
    because it did not look the way it was expected to be built: it was
    never settled here, so the menus did not set it."""
    if (solver_frameless.carcass_kind(cab_obj) == 'UPPER'
            and is_manual(cab_obj, 'TOP')
            and AUTO_KEY + 'top' not in cab_obj):
        set_manual(cab_obj, 'TOP', False)


def recalc_scene(scene=None, context=None):
    """Settle every automatic end in the scene. Returns the cabinets
    that changed."""
    global _running
    context = context or bpy.context
    scene = scene or context.scene
    auto, defaults = _settings(scene)
    if not auto:
        return []
    from .operators import ops_finished_ends
    scan = Scan(scene)
    wanted = []
    for cab_obj, mw, box in scan.cabinets:
        for side in SIDES + (CORNER_BACKS if is_corner(cab_obj)
                             else ('BACK',)):
            if is_manual(cab_obj, side):
                continue
            state = side_exposure(cab_obj, side, scan)
            # With no walls drawn an open back may still face one that
            # was never drawn; only a back another cabinet stands
            # against (an island's back row) is settled.
            if side in BACKS and not scan.walls and state == 'EXPOSED':
                continue
            wanted.append((cab_obj, side, built_condition(
                cab_obj, side, target_condition(state, defaults[side]))))
        if takes_auto_top(cab_obj):
            _clear_guessed_top(cab_obj)
            if not is_manual(cab_obj, 'TOP'):
                wanted.append((cab_obj, 'TOP', top_condition(
                    mw, box, cabinet_kind(cab_obj))))
        if takes_auto_bottom(cab_obj) and not is_manual(cab_obj, 'BOTTOM'):
            wanted.append((cab_obj, 'BOTTOM', bottom_condition(cab_obj)))
    changed = []
    was_running = _running
    _running = True
    try:
        for cab_obj, side, target in wanted:
            try:
                if _apply(context, cab_obj, side, target) and cab_obj not in changed:
                    changed.append(cab_obj)
            except Exception:
                traceback.print_exc()
        for cab_obj in changed:
            try:
                ops_finished_ends._paint(cab_obj)
                # A finished side runs down past the box to capture a
                # light valance, so the cabinet is built again.
                if solver_frameless.light_valance_thickness(cab_obj) > 0.0:
                    hb_utils.run_calc_fix(context, cab_obj)
            except Exception:
                traceback.print_exc()
        if changed:
            # A filler's returns and banding go by the top and bottom of
            # the cabinet beside it, which may only now have settled.
            from . import scribe_fit
            scribe_fit.sync_returns(scene)
    finally:
        _running = was_running
    _signatures[scene.name] = (Scan(scene).signature() if changed
                               else scan.signature(), auto,
                               tuple(sorted(defaults.items())))
    return changed


def hand_back(cab_obj, side):
    """Make a hand-set end automatic again."""
    from .operators import ops_finished_ends
    set_manual(cab_obj, side, False)
    current = ops_finished_ends.finish_condition(cab_obj, side)
    if current is not None:
        cab_obj[AUTO_KEY + side.lower()] = current


# ---------------------------------------------------------------------------
# Keeping up with edits
# ---------------------------------------------------------------------------

RETRY_INTERVAL = 0.5
SETTLE_INTERVAL = 0.3

_pending = set()      # scene names
_signatures = {}      # scene name -> (signature, auto, default) last settled
_timer_armed = False
_running = False

PLACING = ('HB_FRAMELESS_OT_place', 'HB_FRAMELESS_OT_duplicate',
           'HB_FRAMELESS_OT_draw', 'TRANSFORM_OT_')


def _busy():
    """True while something is being dragged or placed."""
    wm = getattr(bpy.context, 'window_manager', None)
    for window in getattr(wm, 'windows', ()):
        for op in getattr(window, 'modal_operators', ()):
            idname = op.bl_idname
            if idname.startswith(PLACING):
                return True
            if (idname == 'HB_FRAMELESS_OT_grab'
                    and getattr(op, '_drag', None) is not None):
                return True
    return False


def request(scene=None):
    """Ask for the scene's ends to be settled once things are still."""
    global _timer_armed
    scene = scene or bpy.context.scene
    if scene is None:
        return
    _pending.add(scene.name)
    if not _timer_armed and not bpy.app.background:
        _timer_armed = True
        bpy.app.timers.register(_timer, first_interval=SETTLE_INTERVAL)


def flush_pending():
    """Settle every scene that asked. Returns the cabinets changed."""
    names = list(_pending)
    _pending.clear()
    changed = []
    for name in names:
        scene = bpy.data.scenes.get(name)
        if scene is None:
            continue
        try:
            # Fillers first, so the ends are read against where they
            # finish up.
            from . import scribe_fit
            scribe_fit.refit_scene(scene)
        except Exception:
            traceback.print_exc()
        try:
            auto, defaults = _settings(scene)
            if not auto:
                continue
            last = _signatures.get(name)
            if last is not None and last == (Scan(scene).signature(), auto,
                                             tuple(sorted(defaults.items()))):
                continue
            changed.extend(recalc_scene(scene))
        except Exception:
            traceback.print_exc()
    return changed


def _timer():
    global _timer_armed
    if _pending and _busy():
        return RETRY_INTERVAL
    _timer_armed = False
    flush_pending()
    return None


@persistent
def _on_depsgraph_update(scene, depsgraph):
    if _running:
        return
    for update in depsgraph.updates:
        if not (update.is_updated_transform or update.is_updated_geometry):
            continue
        obj = update.id
        if not isinstance(obj, bpy.types.Object):
            continue
        obj = obj.original
        if any(tag in obj for tag in WATCH_TAGS):
            request(scene)
            return


@persistent
def _on_load_pre(*_args):
    global _timer_armed
    _pending.clear()
    _signatures.clear()
    if _timer_armed and bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    _timer_armed = False


def register():
    if _on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    global _timer_armed
    if _on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph_update)
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    _timer_armed = False
