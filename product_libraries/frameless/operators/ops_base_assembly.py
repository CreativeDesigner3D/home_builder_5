"""Base assemblies: the ladder bases that carry runs of cabinets.

A base and tall cabinet set to the Ladder Style toe kick stands on plain
sides with the toe kick space left open under it. What fills that space
belongs to the run rather than to the cabinet: one base carries every
cabinet of a straight stretch. So the bases are built from the room the
way countertops are -- Add Base Assemblies reads the cabinets, works out
the stretches and stands a types_products.BaseAssembly under each.

A stretch is cabinets that share a parent (a wall, a cabinet group, or
the floor) and a facing, touch end to end, and agree on their back line,
depth, floor height and toe kick. Anything else between two cabinets --
a range, a dishwasher, a change of depth -- ends one stretch and starts
the next. A stretch longer than MAX_LENGTH gets several bases butted
end to end: the joints fall where the stock runs out, not at the
cabinet joints.
An end that nothing stands against is an exposed end: the base is held
in from it by END_INSET, or by the cabinet's own Hold In From Ends when
that is set. That is less than the step back from the front: the end
only has to clear the finished side standing over it. The same goes for
the end of a deeper run standing beside a shallower one: its side shows
past the shallower cabinet, so its base is held in there and the
shallower run's base carries on under it to meet it.
Where two runs meet at an inside corner one base runs on through the
corner to the wall and the other stops against its front: see
``corner_joins``. Their loose skins meet at the front and overlap.
"""
import bpy
import math
from bpy_extras import view3d_utils
from mathutils import Matrix, Vector
from mathutils.geometry import intersect_line_plane

from .. import types_products
from ...common import countertop_common
from .... import hb_types, hb_utils, units

LADDER_STYLE = 1                    # index in the Toe Kick Type prompt
MAX_LENGTH = units.inch(95.0)       # longest single base
MIN_PIECE = units.inch(12.0)        # shortest piece a long run is cut into
JOIN_GAP = units.inch(0.25)         # cabinets this close are end to end
ALIGN_TOL = units.inch(0.0625)      # same back line / depth / floor
WALL_END_REACH = units.inch(2.0)    # a corner filler's worth of wall end
END_INSET = units.inch(1.0)         # the base held in from an end that shows
END_INSET_KEY = 'Toe Kick End Inset'

MEMBERS_KEY = 'BASE_ASSEMBLY_MEMBERS'
# Set once a base has been placed or resized by hand: Add Base
# Assemblies then leaves it, and the cabinets standing on it, as they are.
EDITED_KEY = 'BASE_ASSEMBLY_EDITED'

# What can stand against the end of a run and close it.
NEIGHBOR_MARKERS = ('IS_FRAMELESS_CABINET_CAGE', 'IS_FRAMELESS_PRODUCT_CAGE',
                    'IS_FACE_FRAME_CABINET_CAGE', 'IS_APPLIANCE')


# ---------------------------------------------------------------------------
# Reading the room
# ---------------------------------------------------------------------------

def wants_base_assembly(obj):
    """A straight base or tall cabinet on the Ladder Style toe kick.
    Corner cabinets keep their own base: theirs is not a straight one."""
    return (bool(obj.get('IS_FRAMELESS_CABINET_CAGE'))
            and obj.get('CABINET_TYPE') in ('BASE', 'TALL')
            and 'CORNER_TYPE' not in obj
            and int(obj.get('Toe Kick Type', -1)) == LADDER_STYLE)


def _cabinet_root(obj):
    while obj is not None:
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            return obj
        obj = obj.parent
    return None


def gather_cabinets(context, selected_only=False):
    if not selected_only:
        return [o for o in context.scene.objects if wants_base_assembly(o)]
    picked = []
    for obj in context.selected_objects:
        root = _cabinet_root(obj)
        if root is not None and wants_base_assembly(root) and root not in picked:
            picked.append(root)
    return picked


def _facing(obj):
    """World heading in whole degrees, so cabinets that face the same
    way share a key whatever order they were placed in."""
    return round(math.degrees(obj.matrix_world.to_euler().z)) % 360


def _frame(obj):
    """The cabinet's world frame without its scale."""
    loc, rot, _scale = obj.matrix_world.decompose()
    return Matrix.Translation(loc) @ rot.to_matrix().to_4x4()


class _Member:
    """One cabinet measured in its stretch's frame: X along the run, the
    back of the cabinet at ``y``, the body running towards -Y."""

    def __init__(self, obj, to_frame):
        cage = hb_types.GeoNodeCage(obj)
        origin = to_frame @ obj.matrix_world.translation
        self.obj = obj
        self.x0 = origin.x
        self.x1 = origin.x + cage.get_input('Dim X')
        self.y = origin.y
        self.z = origin.z
        self.depth = cage.get_input('Dim Y')
        self.kick_height = float(obj.get('Toe Kick Height', 0.0))
        # Negative for a flush toe kick: the base comes forward under
        # the fronts.
        from .. import solver_frameless
        self.kick_setback = solver_frameless.kick_front_setback(obj)

    def continues(self, other):
        """True when ``other`` carries straight on from this cabinet."""
        return (abs(other.x0 - self.x1) <= JOIN_GAP
                and abs(other.y - self.y) <= ALIGN_TOL
                and abs(other.z - self.z) <= ALIGN_TOL
                and abs(other.depth - self.depth) <= ALIGN_TOL
                and abs(other.kick_height - self.kick_height) <= ALIGN_TOL
                and abs(other.kick_setback - self.kick_setback) <= ALIGN_TOL)


def max_length(scene=None):
    """The longest single base: the room's Base Assembly Max Length
    (Options), else MAX_LENGTH."""
    scene = scene or bpy.context.scene
    props = getattr(scene, 'hb_frameless', None)
    value = float(getattr(props, 'base_assembly_max_length', 0.0) or 0.0)
    return value if value >= MIN_PIECE else MAX_LENGTH


def piece_spans(x0, x1, longest=None, short_at='end'):
    """[(start, end)]: a run cut into bases no longer than ``longest``
    (MAX_LENGTH when not given). Full lengths first and what is left
    last; a last piece too short to be worth building takes the
    difference off the one before it.

    ``short_at`` says where the short piece goes: 'end' (last), 'start'
    (first, the full lengths after it), or 'middle' (between two full
    lengths, so neither end gets it: both ends are corners)."""
    longest = MAX_LENGTH if longest is None else longest
    if x1 - x0 <= longest + ALIGN_TOL:
        return [(x0, x1)]
    if short_at == 'start':
        flipped = piece_spans(-x1, -x0, longest)
        return [(-end, -start) for start, end in reversed(flipped)]
    spans = []
    start = x0
    while x1 - start > longest + ALIGN_TOL:
        spans.append((start, start + longest))
        start += longest
    if x1 - start < MIN_PIECE:
        start = x1 - MIN_PIECE
        spans[-1] = (spans[-1][0], start)
    spans.append((start, x1))
    if short_at == 'middle' and len(spans) > 2:
        # Move the short piece in from the end: the last full length
        # goes after it.
        short = spans[-1][1] - spans[-1][0]
        full = spans[-2][1] - spans[-2][0]
        a = spans[-2][0]
        spans[-2:] = [(a, a + short), (a + short, a + short + full)]
    elif short_at == 'middle' and len(spans) == 2:
        # Two pieces with a corner at each end: halves, so neither
        # corner gets a short one.
        half = (x0 + x1) / 2.0
        spans = [(x0, half), (half, x1)]
    return spans


def build_stretches(cabinets):
    """[(frame, [members])]: the cabinets sorted into the stretches that
    each get one base. ``frame`` is the world matrix the members were
    measured in."""
    keyed = {}
    for cab in cabinets:
        keyed.setdefault((cab.parent, _facing(cab)), []).append(cab)

    stretches = []
    for group in keyed.values():
        frame = _frame(group[0])
        to_frame = frame.inverted()
        members = sorted((_Member(c, to_frame) for c in group),
                         key=lambda m: m.x0)
        current = []
        for member in members:
            if current and not current[-1].continues(member):
                stretches.append((frame, current))
                current = []
            current.append(member)
        if current:
            stretches.append((frame, current))
    return stretches


# ---------------------------------------------------------------------------
# Exposed ends
# ---------------------------------------------------------------------------

def _wall_closes(parent, frame, x, kick_height):
    """True when the stretch end at frame-x ``x`` runs into the end of
    its wall where another wall carries on: an inside or outside corner
    either way, there is no open end to step back from."""
    if parent is None or not parent.get('IS_WALL_BP'):
        return False
    wall = hb_types.GeoNodeWall(parent)
    wall_x = (parent.matrix_world.inverted()
              @ (frame @ Vector((x, 0.0, kick_height)))).x
    if wall_x <= WALL_END_REACH:
        return bool(wall.get_connected_wall(direction='left',
                                            include_loop_seam=True))
    if wall_x >= wall.get_input('Length') - WALL_END_REACH:
        return bool(wall.get_connected_wall(direction='right',
                                            include_loop_seam=True))
    return False


def inside_corners(frame, members):
    """(left, right): whether each end of the stretch runs into an
    inside corner -- the end of its wall, where the next wall turns
    out in front of the cabinets."""
    first, last = members[0], members[-1]
    parent = first.obj.parent
    if parent is None or not parent.get('IS_WALL_BP'):
        return False, False
    wall = hb_types.GeoNodeWall(parent)
    to_wall = parent.matrix_world.inverted().to_3x3()
    length = wall.get_input('Length')
    found = []
    for x, side in ((first.x0, 'left'), (last.x1, 'right')):
        wall_x = (parent.matrix_world.inverted()
                  @ (frame @ Vector((x, 0.0, first.kick_height)))).x
        at_end = (wall_x <= WALL_END_REACH if side == 'left'
                  else wall_x >= length - WALL_END_REACH)
        other = (wall.get_connected_wall(direction=side,
                                         include_loop_seam=True)
                 if at_end else None)
        if other is None:
            found.append(False)
            continue
        # The other wall's run, in this wall's frame (cabinets face -Y):
        # the next wall heads out to the front, the previous one comes
        # in from it.
        way = (to_wall @ other.obj.matrix_world.to_3x3().col[0]).normalized()
        found.append(way.y < -0.5 if side == 'right' else way.y > 0.5)
    return tuple(found)


def _neighbor_boxes(context, frame, members):
    """Frame-space (x0, x1, y0, y1) of everything that could stand
    against this stretch: cabinets, products and appliances on the
    floor, other than the stretch's own cabinets."""
    own = {m.obj for m in members}
    to_frame = frame.inverted()
    floor = members[0].z
    top = floor + members[0].kick_height
    boxes = []
    for obj in context.scene.objects:
        if obj in own or obj.get('IS_BASE_ASSEMBLY'):
            continue
        if not any(obj.get(marker) for marker in NEIGHBOR_MARKERS):
            continue
        if obj.get('IS_CABINET_APPLIANCE'):
            continue            # a sink or oven inside a cabinet
        try:
            points = [to_frame @ p for p in countertop_common.footprint(obj)]
        except Exception:
            continue
        if not (points[0].z < top + ALIGN_TOL and points[0].z > floor - units.inch(1.0)):
            continue            # an upper, or something on another floor
        xs = [p.x for p in points]
        ys = [p.y for p in points]
        boxes.append((min(xs), max(xs), min(ys), max(ys)))
    return boxes


def exposed_ends(context, frame, members):
    """(left, right): whether each end of the stretch stands open."""
    first, last = members[0], members[-1]
    y_back, y_front = first.y, first.y - first.depth
    boxes = _neighbor_boxes(context, frame, members)

    def closed(x, side):
        if _wall_closes(first.obj.parent, frame, x, first.kick_height):
            return True
        for bx0, bx1, by0, by1 in boxes:
            if by1 <= y_front + ALIGN_TOL or by0 >= y_back - ALIGN_TOL:
                continue        # beside the run, not in line with it
            edge = bx1 if side == 'left' else bx0
            if abs(edge - x) <= JOIN_GAP:
                return True
            if bx0 < x - JOIN_GAP and bx1 > x + JOIN_GAP:
                return True     # a corner cabinet lying across the end
        return False

    return not closed(first.x0, 'left'), not closed(last.x1, 'right')


def depth_steps(context, frame, members):
    """(left, right): how the run standing against each end of the
    stretch compares. 1 when a deeper Ladder Style run stands there, -1
    for a shallower one, 0 for anything else. Only a step of END_INSET
    or more counts: less than that leaves no side showing."""
    first, last = members[0], members[-1]
    own = {m.obj for m in members}
    to_frame = frame.inverted()
    y_back, y_front = first.y, first.y - first.depth
    steps = [0, 0]
    for obj in context.scene.objects:
        if obj in own or not wants_base_assembly(obj):
            continue
        try:
            points = [to_frame @ p for p in countertop_common.footprint(obj)]
        except Exception:
            continue
        if abs(points[0].z - first.z) > ALIGN_TOL:
            continue
        xs = [p.x for p in points]
        ys = [p.y for p in points]
        if max(ys) <= y_front + ALIGN_TOL or min(ys) >= y_back - ALIGN_TOL:
            continue
        if abs(max(xs) - first.x0) <= JOIN_GAP:
            index = 0
        elif abs(min(xs) - last.x1) <= JOIN_GAP:
            index = 1
        else:
            continue
        step = y_front - min(ys)
        if step >= END_INSET - ALIGN_TOL:
            steps[index] = 1
        elif step <= -(END_INSET - ALIGN_TOL):
            steps[index] = -1
    return tuple(steps)


def end_fillers(context, frame, members):
    """(left, right): the wall scribe filler standing against each end
    of the stretch, on the same floor and in line with it, or None."""
    first, last = members[0], members[-1]
    y_back, y_front = first.y, first.y - first.depth
    to_frame = frame.inverted()
    left = right = None
    for obj in context.scene.objects:
        if obj.get('PART_TYPE') != 'CORNER_FILLER':
            continue
        try:
            points = [to_frame @ p for p in countertop_common.footprint(obj)]
        except Exception:
            continue
        if abs(points[0].z - first.z) > units.inch(1.0):
            continue
        xs = [p.x for p in points]
        ys = [p.y for p in points]
        if max(ys) <= y_front + ALIGN_TOL or min(ys) >= y_back - ALIGN_TOL:
            continue
        if abs(max(xs) - first.x0) <= JOIN_GAP:
            left = obj
        elif abs(min(xs) - last.x1) <= JOIN_GAP:
            right = obj
    return left, right


# ---------------------------------------------------------------------------
# Inside corners
# ---------------------------------------------------------------------------

# The widest filler standing between a run and the corner, or between a
# run and the doors of the other one.
CORNER_REACH = units.inch(6.0)


class CornerJoin:
    """What one end of a stretch does at an inside corner. ``x`` is where
    its base ends, in the stretch's frame; ``through`` when it runs on to
    the wall, otherwise it stops against the other run's base.
    ``fillers`` stand over the bases there and need no kicks of their own.
    ``stop`` is how far in from a through base's end the front of the
    other one comes, ``other`` the other base's join, and ``base`` the
    base built to this one."""

    def __init__(self, x, through, fillers, side, stop=0.0):
        self.x = x
        self.through = through
        self.fillers = fillers
        self.side = side
        self.stop = stop
        self.other = None
        self.base = None


class _CornerRun:
    """The stretch nearest one end of a wall, measured from that end."""

    def __init__(self, frame, members, side):
        self.frame = frame
        self.members = members
        self.side = side
        self.first = members[0]
        wall = self.first.obj.parent
        to_wall = wall.matrix_world.inverted() @ frame
        start = (to_wall @ Vector((self.first.x0, self.first.y, 0.0)))
        end = (to_wall @ Vector((members[-1].x1, self.first.y, 0.0)))
        self.gap = (start.x if side == 'left' else
                    hb_types.GeoNodeWall(wall).get_input('Length') - end.x)
        self.length = members[-1].x1 - self.first.x0
        # Out from the wall: the cabinets' backs, their fronts, and the
        # front of the base under them.
        self.back = -start.y
        self.front = self.back + self.first.depth
        self.base_front = self.front - self.first.kick_setback

    def x_at(self, distance):
        """Frame X of the point ``distance`` out of the corner."""
        if self.side == 'left':
            return self.first.x0 - self.gap + distance
        return self.members[-1].x1 + self.gap - distance


def _corner_run(stretches, wall, side):
    """The run nearest the ``side`` end of ``wall``, on the wall's front."""
    best = None
    for frame, members in stretches:
        if members[0].obj.parent is not wall:
            continue
        facing = (_facing(members[0].obj) - _facing(wall)) % 360
        if facing not in (0, 1, 359):
            continue
        run = _CornerRun(frame, members, side)
        if best is None or run.gap < best.gap:
            best = run
    return best


def _corner_contents(context, through, butting):
    """(blocked, fillers): whether something other than the two runs and
    their fillers stands in the corner, and the fillers that do."""
    own = {m.obj for m in through.members} | {m.obj for m in butting.members}
    to_frame = through.frame.inverted()
    xs = sorted((through.x_at(0.0),
                 through.x_at(max(through.gap, butting.front))))
    y_back = through.first.y + through.back
    y_front = y_back - max(butting.gap, through.front)
    floor = through.first.z
    blocked, fillers = False, []
    for obj in context.scene.objects:
        if (obj in own or obj.get('IS_BASE_ASSEMBLY')
                or obj.get('IS_CABINET_APPLIANCE')
                or not any(obj.get(marker) for marker in NEIGHBOR_MARKERS)):
            continue
        try:
            points = [to_frame @ p for p in countertop_common.footprint(obj)]
        except Exception:
            continue
        if not (floor - units.inch(1.0) < points[0].z
                < floor + through.first.kick_height + ALIGN_TOL):
            continue
        px = [p.x for p in points]
        py = [p.y for p in points]
        if (min(px) >= xs[1] - JOIN_GAP or max(px) <= xs[0] + JOIN_GAP
                or min(py) >= y_back - JOIN_GAP
                or max(py) <= y_front + JOIN_GAP):
            continue
        if (obj.get('PART_TYPE') == 'CORNER_FILLER'
                or obj.get('IS_VOIDED_CORNER')):
            fillers.append(obj)
        else:
            blocked = True
    return blocked, fillers


def corner_joins(context):
    """{(first cabinet, side): CornerJoin} for every square inside corner
    where two runs on Ladder Style toe kicks meet.

    A run whose cabinet stands in the corner (a blind corner) keeps it:
    its base runs on to the wall. With the corner left empty the shorter
    run's base goes through, so the longer one is the one cut short. The
    other run's base reaches to the front of that one and butts it."""
    stretches = [s for s in build_stretches(gather_cabinets(context))
                 if s[1][0].obj.parent is not None
                 and s[1][0].obj.parent.get('IS_WALL_BP')]
    joins = {}
    for wall in {s[1][0].obj.parent for s in stretches}:
        adj = hb_types.GeoNodeWall(wall).get_connected_wall(
            direction='right', include_loop_seam=True)
        if not adj:
            continue
        # The next wall comes out to the front of this one, square to it.
        way = (wall.matrix_world.inverted().to_3x3()
               @ adj.obj.matrix_world.to_3x3().col[0]).normalized()
        if way.y > -0.999:
            continue
        a = _corner_run(stretches, wall, 'right')
        b = _corner_run(stretches, adj.obj, 'left')
        if (a is None or b is None
                or abs(a.first.z - b.first.z) > ALIGN_TOL
                or a.first.kick_height <= 0.0 or b.first.kick_height <= 0.0):
            continue

        def beside(run, other):
            """Standing at the other run's fronts, or a filler off them."""
            reach = other.front + types_products.FRONT_THICKNESS + CORNER_REACH
            return other.front - JOIN_GAP <= run.gap <= reach + ALIGN_TOL

        a_in = -JOIN_GAP <= a.gap <= CORNER_REACH + ALIGN_TOL
        b_in = -JOIN_GAP <= b.gap <= CORNER_REACH + ALIGN_TOL
        if a_in and beside(b, a):
            through, butting = a, b
        elif b_in and beside(a, b):
            through, butting = b, a
        elif beside(a, b) and beside(b, a):
            through, butting = ((a, b) if a.length <= b.length + ALIGN_TOL
                                else (b, a))
        else:
            continue
        blocked, fillers = _corner_contents(context, through, butting)
        if blocked:
            continue
        on = CornerJoin(through.x_at(0.0), True, fillers, through.side,
                        stop=butting.base_front)
        off = CornerJoin(butting.x_at(through.base_front), False, fillers,
                         butting.side)
        on.other, off.other = off, on
        joins[(through.first.obj, through.side)] = on
        joins[(butting.first.obj, butting.side)] = off
    return joins


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------

def create_base_assemblies(context, frame, members, joins=None):
    """The bases under one stretch, left to right: one, or several butted
    end to end when the stretch is longer than MAX_LENGTH. ``joins`` is
    the room's corner_joins, read before any base is built."""
    first, last = members[0], members[-1]
    open_left, open_right = exposed_ends(context, frame, members)
    step_left, step_right = depth_steps(context, frame, members)
    joins = corner_joins(context) if joins is None else joins
    join_left = joins.get((first.obj, 'left'))
    join_right = joins.get((first.obj, 'right'))
    if join_left is not None:
        open_left, step_left = False, 0
    if join_right is not None:
        open_right, step_right = False, 0
    setback = first.kick_setback

    def end_inset(member):
        # A flush kick runs out to an exposed end rather than stepping back.
        if setback <= 0.0:
            return 0.0
        own = float(member.obj.get(END_INSET_KEY, 0.0) or 0.0)
        return own if own > 0.0 else END_INSET

    def end_shift(member, is_open, step):
        """How far the base stops short of the end (negative: runs past)."""
        if is_open or step < 0:
            return end_inset(member)
        if step > 0 and setback > 0.0:
            return -END_INSET
        return 0.0
    x0 = first.x0 + end_shift(first, open_left, step_left)
    x1 = last.x1 - end_shift(last, open_right, step_right)
    if join_left is not None:
        x0 = join_left.x
    if join_right is not None:
        x1 = join_right.x
    if x1 - x0 <= 0.0 or first.kick_height <= 0.0:
        return []

    # Under a wall scribe filler the kick face runs on to the wall by the
    # filler's width, and the filler leaves out its own kick piece. That
    # length comes out of the same stock, so it counts towards the cut.
    # At an inside corner the base itself is carried on instead.
    fillers = end_fillers(context, frame, members)
    fillers = (fillers[0] if join_left is None else None,
               fillers[1] if join_right is None else None)
    # Carried on into an inside corner with no filler, the end is a
    # wall end too: the kick face runs to the wall and the end sleeper
    # stands off it by the base's corner gap.
    corners = inside_corners(frame, members)
    wall_end = [fillers[0] is not None or (corners[0] and not open_left),
                fillers[1] is not None or (corners[1] and not open_right)]
    for index, join in enumerate((join_left, join_right)):
        if join is not None:
            wall_end[index] = join.through
    reach = [hb_types.GeoNodeCage(f).get_input('Dim X') if f is not None
             else 0.0 for f in fillers]
    # A short piece is kept out of an inside corner: the long base goes
    # in first and the short one is added on at the other end.
    if join_right is not None and join_left is None:
        short_at = 'start'
    elif join_right is not None and join_left is not None:
        short_at = 'middle'
    else:
        short_at = 'end'
    spans = piece_spans(x0 - reach[0], x1 + reach[1],
                        max_length(context.scene), short_at)
    spans[0] = (x0, spans[0][1])
    spans[-1] = (spans[-1][0], x1)

    # On a wall or in a cabinet group the base belongs to that; a lone
    # island's base goes with its first cabinet.
    parent = first.obj.parent or first.obj
    from .. import solver_frameless
    created = []
    for index, (start, end) in enumerate(spans):
        base = types_products.BaseAssembly()
        base.width = end - start
        base.depth = first.depth - setback
        base.height = first.kick_height
        base.create('Base Assembly')
        obj = base.obj
        over = [m for m in members
                if m.x1 > start + ALIGN_TOL and m.x0 < end - ALIGN_TOL]
        obj[MEMBERS_KEY] = [m.obj.name for m in (over or members)]

        world = frame @ Matrix.Translation(Vector((start, first.y, first.z)))
        local = parent.matrix_world.inverted() @ world
        obj.parent = parent
        obj.matrix_parent_inverse.identity()
        obj.location = local.to_translation()
        obj.rotation_euler = local.to_euler()

        # What the finish options size the frame from: the ends that
        # show, and the front's setback for a rear finished the same way.
        obj[types_products.REAR_SETBACK_KEY] = max(setback, 0.0)
        obj[types_products.LEFT_END_EXPOSED_KEY] = bool(
            index == 0 and (open_left or step_left < 0))
        obj[types_products.RIGHT_END_EXPOSED_KEY] = bool(
            index == len(spans) - 1 and (open_right or step_right < 0))

        first_piece, last_piece = index == 0, index == len(spans) - 1
        types_products.add_end_conditions(
            obj,
            types_products.END_WALL if first_piece and wall_end[0]
            else types_products.END_FINISHED
            if obj[types_products.LEFT_END_EXPOSED_KEY]
            else types_products.END_FLUSH,
            types_products.END_WALL if last_piece and wall_end[1]
            else types_products.END_FINISHED
            if obj[types_products.RIGHT_END_EXPOSED_KEY]
            else types_products.END_FLUSH)

        for filler, key, at_end in (
                (fillers[0], 'Left Front Extension', index == 0),
                (fillers[1], 'Right Front Extension',
                 index == len(spans) - 1)):
            if filler is None or not at_end:
                continue
            obj[key] = hb_types.GeoNodeCage(filler).get_input('Dim X')
            filler['Toe Kick Piece'] = False
            types_products.recalculate_product(filler)
        for join, at_end in ((join_left, first_piece),
                             (join_right, last_piece)):
            if join is None or not at_end:
                continue
            join.base = obj
            types_products.set_corner_end(
                obj, join.side.title(),
                types_products.CORNER_THROUGH if join.through
                else types_products.CORNER_BUTT, join.stop)
            if join.other.base is not None:
                types_products.link_corner_bases(
                    obj, join.side.title(),
                    join.other.base, join.other.side.title())
        # Solved again for its end conditions and any run-on face.
        types_products.recalculate_product(obj)
        created.append(obj)

    for join in (join_left, join_right):
        for filler in (join.fillers if join is not None else ()):
            if filler.get('Toe Kick Piece', True):
                filler['Toe Kick Piece'] = False
                types_products.recalculate_product(filler)

    # The cabinets' cages clear the base so it can be clicked.
    for m in members:
        solver_frameless.sync_cage_kick_clear(m.obj, on_base=True)
    return created


def stands_on(cabinet, base):
    """True when the middle of the cabinet's footprint is over the base.
    Read from where things are rather than from the base's member list:
    a base placed by hand has none, and cabinets get renamed."""
    cage = hb_types.GeoNodeCage(cabinet)
    middle = cabinet.matrix_world @ Vector((cage.get_input('Dim X') / 2.0,
                                            -cage.get_input('Dim Y') / 2.0, 0.0))
    local = base.matrix_world.inverted() @ middle
    dim_x, dim_y, dim_z = _dims_of(base)
    return (0.0 <= local.x <= dim_x and -dim_y <= local.y <= 0.0
            and abs(local.z) <= dim_z + ALIGN_TOL)


def clear_cages_over(context, base):
    """Lift the cages of the cabinets standing on a base placed by hand
    clear of it, as Add Base Assemblies does for its own."""
    from .. import solver_frameless
    context.view_layer.update()
    for cab in context.scene.objects:
        if wants_base_assembly(cab) and stands_on(cab, base):
            solver_frameless.sync_cage_kick_clear(cab, on_base=True)


def sync_cages_over_bases(scene):
    """Set every Ladder Style cabinet's cage by whether a base assembly
    stands under it now. Read from where things are, so it also covers
    bases kept through a rebuild and files saved before cages were
    lifted clear of their bases."""
    from .. import solver_frameless
    bases = _all_base_assemblies(scene)
    for cab in scene.objects:
        if not wants_base_assembly(cab):
            continue
        try:
            on_base = any(stands_on(cab, base) for base in bases)
            solver_frameless.sync_cage_kick_clear(cab, on_base=on_base)
        except Exception:
            pass


def upgrade_cages(scene=None):
    """Run on load: see ``sync_cages_over_bases``."""
    for scn in ([scene] if scene is not None else list(bpy.data.scenes)):
        if any(o.get('IS_BASE_ASSEMBLY') for o in scn.objects):
            sync_cages_over_bases(scn)


def remove_base_assemblies(objs):
    from .. import solver_frameless
    removed = 0
    trimmed = [o for o in bpy.data.objects
               if solver_frameless.KICK_CLEAR_MOD in o.modifiers]
    for obj in objs:
        # The cabinets that stood on it get their full cage back.
        names = set(obj.get(MEMBERS_KEY, []) or [])
        for cab in trimmed:
            try:
                if cab.name in names or stands_on(cab, obj):
                    solver_frameless.sync_cage_kick_clear(cab, on_base=False)
            except Exception:
                pass
        for child in list(obj.children_recursive):
            bpy.data.objects.remove(child, do_unlink=True)
        bpy.data.objects.remove(obj, do_unlink=True)
        removed += 1
    return removed


def _all_base_assemblies(scene):
    return [o for o in scene.objects if o.get('IS_BASE_ASSEMBLY')]


def remember_finish_options(bases):
    """[(member names, {option: value})] for bases about to be rebuilt,
    so the finish options chosen on them outlive the rebuild."""
    remembered = []
    for obj in bases:
        options = {key: obj[key]
                   for key in types_products.BASE_ASSEMBLY_OPTION_KEYS
                   if key in obj}
        if (obj.get(types_products.LOOSE_SKIN_KEY)
                and types_products.LINEAR_SKIN_KEY not in obj):
            # Skins made before the choice existed are cut to size.
            options[types_products.LINEAR_SKIN_KEY] = False
        names = set(obj.get(MEMBERS_KEY) or ())
        if options and names:
            remembered.append((names, options))
    return remembered


def restore_finish_options(bases, remembered):
    """Give each new base the options of the old base that carried the
    most of its cabinets. Returns how many came out different from a
    new base's own."""
    restored = 0
    for obj in bases:
        names = set(obj.get(MEMBERS_KEY) or ())
        best, shared = None, 0
        for old_names, options in remembered:
            count = len(names & old_names)
            if count > shared:
                best, shared = options, count
        if best is None:
            continue
        changed = False
        for key, value in best.items():
            if key not in obj:
                continue
            if isinstance(value, bool) or isinstance(obj[key], bool):
                value = bool(value)
                differs = bool(obj[key]) != value
            else:
                value = float(value)
                differs = abs(float(obj[key]) - value) > 1e-9
            if differs:
                obj[key] = value
                changed = True
        if changed:
            types_products.recalculate_product(obj)
            restored += 1
    return restored


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

class hb_frameless_OT_add_base_assemblies(bpy.types.Operator):
    bl_idname = "hb_frameless.add_base_assemblies"
    bl_label = "Add Base Assemblies"
    bl_description = ("Stand a base assembly under each run of base and tall "
                      "cabinets set to the Ladder Style toe kick")
    bl_options = {'REGISTER', 'UNDO'}

    selected_only: bpy.props.BoolProperty(
        name="Selected Only",
        description="Only build bases under the selected cabinets",
        default=False
    )  # type: ignore

    def execute(self, context):
        cabinets = gather_cabinets(context, self.selected_only)
        if not cabinets:
            self.report({'WARNING'},
                        "No Ladder Style base or tall cabinets "
                        + ("selected" if self.selected_only else "found"))
            return {'CANCELLED'}

        # Rebuilding replaces the bases these cabinets already stand on.
        # Over the whole room a base resized by hand is kept, with its
        # cabinets; picking its cabinets out asks for it to be refitted.
        names = {c.name for c in cabinets}
        existing = _all_base_assemblies(context.scene)
        if self.selected_only:
            kept = []
            stale = [o for o in existing
                     if names.intersection(o.get(MEMBERS_KEY) or ())]
        else:
            kept = [o for o in existing if o.get(EDITED_KEY)]
            stale = [o for o in existing if not o.get(EDITED_KEY)]
        cabinets = [c for c in cabinets
                    if not any(stands_on(c, base) for base in kept)]
        # The finish options set on a base go to the one that replaces it.
        remembered = remember_finish_options(stale)
        remove_base_assemblies(stale)

        created = []
        joins = corner_joins(context)
        for frame, members in build_stretches(cabinets):
            created.extend(create_base_assemblies(context, frame, members,
                                                  joins))
        restore_finish_options(created, remembered)

        for obj in created:
            bpy.ops.hb_frameless.assign_cabinet_style(cabinet_name=obj.name)
            hb_utils.run_calc_fix(context, obj)
            bpy.ops.hb_frameless.toggle_mode(search_obj_name=obj.name)

        # Cabinets on a base that was kept are cleared of it as well.
        context.view_layer.update()
        sync_cages_over_bases(context.scene)

        message = f"Created {len(created)} base assembly(s)"
        if kept:
            message += f", kept {len(kept)} edited"
        self.report({'INFO'}, message)
        return {'FINISHED'}


class hb_frameless_OT_remove_base_assemblies(bpy.types.Operator):
    bl_idname = "hb_frameless.remove_base_assemblies"
    bl_label = "Remove Base Assemblies"
    bl_description = "Remove every base assembly from the room"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        removed = remove_base_assemblies(_all_base_assemblies(context.scene))
        self.report({'INFO'}, f"Removed {removed} base assembly(s)")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Editing in the viewport
# ---------------------------------------------------------------------------
#
# A base stands inside its cabinets' cages, so it cannot be clicked in
# any selection mode. The edit tool does not need it to be: it outlines
# every base in the room and takes the mouse itself, the way the
# backsplash and countertop editors do. Hover an edge to light it up;
# drag it, or click it and type the size it should come to.

MIN_BASE_SPAN = units.inch(2.0)
FINE_SNAP = units.inch(1.0 / 16.0)
COARSE_SNAP = units.inch(1.0)
CLICK_PX = 4.0

_TYPED_CHARS = set("0123456789.-/ '\"")
_NAV_EVENTS = {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
               'TRACKPADPAN', 'TRACKPADZOOM', 'MOUSEROTATE', 'NDOF_MOTION'}


def _world_of(obj):
    """The base's world matrix from its own location and rotation, not
    matrix_world: that lags a drag until the next depsgraph update."""
    local = Matrix.LocRotScale(obj.location, obj.rotation_euler, None)
    if obj.parent is None:
        return local
    return obj.parent.matrix_world @ obj.matrix_parent_inverse @ local


def _dims_of(obj):
    cage = hb_types.GeoNodeCage(obj)
    return (cage.get_input('Dim X'), cage.get_input('Dim Y'),
            cage.get_input('Dim Z'))


class hb_frameless_OT_edit_base_assemblies(bpy.types.Operator):
    bl_idname = "hb_frameless.edit_base_assemblies"
    bl_label = "Edit Base Assemblies"
    bl_description = ("Drag the edges of the base assemblies in the viewport, "
                      "or click an edge and type its size")
    bl_options = {'REGISTER', 'UNDO'}

    _draw_handle = None

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    # -- state ---------------------------------------------------------
    def _rebuild_handles(self):
        """One handle per edge of every base, drawn on the top of the
        base so the four edges read as its plan."""
        self.handles = []
        for obj in self.bases:
            dim_x, dim_y, dim_z = _dims_of(obj)
            world = _world_of(obj)
            corners = [world @ Vector((x, y, dim_z)) for x, y in
                       ((0.0, 0.0), (dim_x, 0.0), (dim_x, -dim_y), (0.0, -dim_y))]
            for kind, i, j in (('BACK', 0, 1), ('RIGHT', 1, 2),
                               ('FRONT', 2, 3), ('LEFT', 3, 0)):
                self.handles.append({
                    'kind': kind, 'obj': obj,
                    'a': corners[i], 'b': corners[j],
                    'world': (corners[i] + corners[j]) / 2.0})

    def _mouse(self, event):
        """The mouse in the 3D view's own region, wherever the command
        was started from."""
        return (event.mouse_x - self.region.x, event.mouse_y - self.region.y)

    @staticmethod
    def _distance_to_edge(p, a, b):
        ab = b - a
        length_sq = ab.length_squared
        if length_sq < 1e-9:
            return (p - a).length
        t = max(0.0, min(1.0, (p - a).dot(ab) / length_sq))
        return (p - (a + ab * t)).length

    def _pick(self, event):
        mouse = Vector(self._mouse(event))
        best, best_d = None, self.ui.PICK_PX
        for i, handle in enumerate(self.handles):
            a = view3d_utils.location_3d_to_region_2d(
                self.region, self.rv3d, handle['a'])
            b = view3d_utils.location_3d_to_region_2d(
                self.region, self.rv3d, handle['b'])
            if a is None or b is None:
                continue
            d = self._distance_to_edge(mouse, a, b)
            if d < best_d:
                best, best_d = i, d
        return best

    def _measure(self, index):
        """The size the edge at ``index`` sets: the length for an end,
        the depth for the front or back."""
        handle = self.handles[index]
        dim_x, dim_y, _dim_z = _dims_of(handle['obj'])
        return dim_x if handle['kind'] in ('LEFT', 'RIGHT') else dim_y

    def _readout_for(self, context, index):
        if index is None or not (0 <= index < len(self.handles)):
            return ""
        if self.drag is not None and self.typed:
            return self.typed
        return units.unit_to_string(context.scene.unit_settings,
                                    self._measure(index))

    def _set_cursor(self, context):
        kind = None
        if self.hover is not None and 0 <= self.hover < len(self.handles):
            kind = self.handles[self.hover]['kind']
        context.window.cursor_modal_set(
            'SCROLL_XY' if kind is not None else 'DEFAULT')

    # -- dragging ------------------------------------------------------
    def _begin_drag(self, event, index):
        obj = self.handles[index]['obj']
        self.drag = index
        self.hover = index
        self.typed = ""
        self.moved = False
        self.grab = False
        self.press_mouse = self._mouse(event)
        # Everything is measured from where the drag started, so moving
        # the base's own origin (its left or back edge) cannot feed back.
        self.start = {'world': _world_of(obj), 'dims': _dims_of(obj),
                      'location': obj.location.copy()}

    def _start_point(self, event):
        """The mouse on the plane of the base's top, in the frame the
        base had when the drag began."""
        co = self._mouse(event)
        origin = view3d_utils.region_2d_to_origin_3d(self.region, self.rv3d, co)
        direction = view3d_utils.region_2d_to_vector_3d(self.region, self.rv3d, co)
        world = self.start['world']
        dim_z = self.start['dims'][2]
        point = world @ Vector((0.0, 0.0, dim_z))
        normal = (world.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
        hit = intersect_line_plane(origin, origin + direction * 1000.0,
                                   point, normal)
        if hit is None:
            hit = view3d_utils.region_2d_to_location_3d(
                self.region, self.rv3d, co, self.handles[self.drag]['world'])
        return world.inverted() @ hit

    def _apply_drag(self, context, event, typed_value=None):
        handle = self.handles[self.drag]
        obj, kind = handle['obj'], handle['kind']
        dim_x, dim_y, _dim_z = self.start['dims']
        step = COARSE_SNAP if event.ctrl else FINE_SNAP

        def snapped(value):
            return round(value / step) * step

        # The new size along the edge's axis; the opposite edge holds.
        if typed_value is not None:
            size = typed_value
        else:
            local = self._start_point(event)
            size = {'RIGHT': local.x, 'LEFT': dim_x - local.x,
                    'FRONT': -local.y, 'BACK': dim_y + local.y}[kind]
            size = snapped(size)
        size = max(size, MIN_BASE_SPAN)

        shift = Vector((0.0, 0.0, 0.0))
        cage = hb_types.GeoNodeCage(obj)
        if kind in ('LEFT', 'RIGHT'):
            cage.set_input('Dim X', size)
            if kind == 'LEFT':
                shift.x = dim_x - size
        else:
            cage.set_input('Dim Y', size)
            if kind == 'BACK':
                shift.y = -(dim_y - size)
        obj.location = (self.start['location']
                        + obj.rotation_euler.to_matrix() @ shift)
        obj[EDITED_KEY] = True
        types_products.recalculate_product(obj)
        self._rebuild_handles()
        self.readout = self._readout_for(context, self.drag)

    def _end_drag(self, context, revert=False):
        if revert:
            self._restore(self.handles[self.drag]['obj'], {
                'location': self.start['location'],
                'dims': self.start['dims'],
                'edited': self.undo[self.handles[self.drag]['obj'].name]['edited']})
            self._rebuild_handles()
        self.drag = None
        self.grab = False
        self.typed = ""
        self.readout = ""
        self.area.tag_redraw()

    @staticmethod
    def _restore(obj, state):
        cage = hb_types.GeoNodeCage(obj)
        cage.set_input('Dim X', state['dims'][0])
        cage.set_input('Dim Y', state['dims'][1])
        obj.location = state['location']
        if state['edited']:
            obj[EDITED_KEY] = True
        elif EDITED_KEY in obj:
            del obj[EDITED_KEY]
        types_products.recalculate_product(obj)

    # -- modal ---------------------------------------------------------
    def invoke(self, context, event):
        from ....operators import ops_surfaces
        self.ui = ops_surfaces
        self.bases = _all_base_assemblies(context.scene)
        if not self.bases:
            self.report({'WARNING'}, "No base assemblies to edit -- add them first")
            return {'CANCELLED'}

        # The command can be started from the sidebar or the OPTIONS
        # page; the edges are drawn and picked in the view itself.
        self.area = context.area
        self.region = next(r for r in context.area.regions if r.type == 'WINDOW')
        self.rv3d = context.area.spaces.active.region_3d
        self.hover = None
        self.drag = None
        self.grab = False
        self.moved = False
        self.typed = ""
        self.readout = ""
        self.outline_world = []
        self.undo = {o.name: {'location': o.location.copy(), 'dims': _dims_of(o),
                              'edited': bool(o.get(EDITED_KEY))}
                     for o in self.bases}
        self._rebuild_handles()

        self._draw_handle = bpy.types.SpaceView3D.draw_handler_add(
            ops_surfaces._draw_edit, (self,), 'WINDOW', 'POST_PIXEL')
        context.workspace.status_text_set(
            "Drag an edge, or click it and type a size   |   "
            "Ctrl: snap to the inch   |   Enter: done   |   Esc: cancel")
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type in _NAV_EVENTS and self.drag is None:
            self._rebuild_handles()
            return {'PASS_THROUGH'}

        if self.drag is not None:
            return self._modal_drag(context, event)

        if event.type == 'MOUSEMOVE':
            self.hover = self._pick(event)
            self.readout = self._readout_for(context, self.hover)
            self._set_cursor(context)
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            picked = self._pick(event)
            if picked is None:
                return self._finish(context)
            self._begin_drag(event, picked)
            self.readout = self._readout_for(context, picked)
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            return self._finish(context)

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            for obj in self.bases:
                self._restore(obj, self.undo[obj.name])
            return self._finish(context, cancelled=True)

        return {'RUNNING_MODAL'}

    def _modal_drag(self, context, event):
        """An edge is held (mouse down) or picked up (clicked, following
        the mouse until the next click). Either way a typed size wins
        over the mouse and Enter commits it."""
        typed_value = (self.ui._parse_length(context, self.typed)
                       if self.typed else None)

        if event.type == 'MOUSEMOVE':
            if not self.moved:
                mx, my = self._mouse(event)
                if math.hypot(mx - self.press_mouse[0],
                              my - self.press_mouse[1]) < CLICK_PX:
                    return {'RUNNING_MODAL'}
                self.moved = True
            self._apply_drag(context, event, typed_value)
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE':
            if event.value == 'RELEASE' and not self.grab:
                if self.moved:
                    self._end_drag(context)
                else:
                    self.grab = True    # a click: carry it to a second click
            elif event.value == 'PRESS' and self.grab:
                self._end_drag(context)
            return {'RUNNING_MODAL'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._end_drag(context, revert=True)
            return {'RUNNING_MODAL'}

        if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            if typed_value is not None:
                self._apply_drag(context, event, typed_value)
            self._end_drag(context)
            return {'RUNNING_MODAL'}

        if event.value == 'PRESS' and (event.type == 'BACK_SPACE' or (
                event.unicode and event.unicode in _TYPED_CHARS)):
            if event.type == 'BACK_SPACE':
                self.typed = self.typed[:-1]
            else:
                self.typed += event.unicode
            self.moved = True
            value = self.ui._parse_length(context, self.typed) if self.typed else None
            if value is not None:
                self._apply_drag(context, event, value)
            self.readout = self._readout_for(context, self.drag)
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}

        return {'RUNNING_MODAL'}

    def _finish(self, context, cancelled=False):
        if self._draw_handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None
        context.workspace.status_text_set(None)
        context.window.cursor_modal_restore()
        self.area.tag_redraw()
        return {'CANCELLED'} if cancelled else {'FINISHED'}


classes = (
    hb_frameless_OT_add_base_assemblies,
    hb_frameless_OT_remove_base_assemblies,
    hb_frameless_OT_edit_base_assemblies,
)

register, unregister = bpy.utils.register_classes_factory(classes)
