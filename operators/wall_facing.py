"""Which face of a run of walls the room is on.

A wall's front face is on the right of the way it was drawn, so a room
drawn clockwise has its walls facing in and one drawn the other way has
them facing out, with cabinets standing on their back faces. When a run
drawn with Draw Walls ends, face_room turns it round if the room is on the
other side: the same line, drawn the other way, so the lengths that were
typed stay the lengths inside the room.

Which side the room is on:
 - a run drawn off the free end of a wall faces the way that wall does;
 - a closed run has the room inside it;
 - an open run that turns has the room on the side it turns toward;
 - a straight run, one that meets other walls part way along them, and
   one drawn inside a room (a chase, a partition) stay as drawn.

A run with a room already built round it is turned by reverse_in_place
instead: the walls, and everything on them, stay exactly where they are and
only the face that is the front changes.
"""

import math

import bpy
from mathutils import Matrix, Vector

from .. import hb_house, hb_types, hb_wall_graph, units

# A run that turns less than this has no inside
MIN_TURN = math.radians(45.0)
# Ends this close are at the same point
SAME_POINT = 0.005
# A run this close to a wall, past its thickness, meets it
TOUCH = units.inch(1.0)


def _ends(obj):
    from .walls import get_wall_endpoints
    a, b = get_wall_endpoints(obj)
    return a.to_2d(), b.to_2d()


def _angle(v):
    return math.atan2(v.y, v.x)


def _turn(a, b):
    return math.remainder(b - a, 2.0 * math.pi)


def _other_walls(scene, run):
    return [o for o in scene.objects
            if o.get('IS_WALL_BP') and o not in run
            and o.get('WALL_TYPE') not in hb_wall_graph.MODULE_WALL_TYPES
            and hb_house.same_level(o, run[0])]


def _distance(p, a, b):
    d = b - a
    t = max(0.0, min(1.0, (p - a).dot(d) / max(d.length_squared, 1e-12)))
    return (a + d * t - p).length


def _crosses(p, way, a, b):
    """Whether the ray from p along `way` meets the segment a-b."""
    d = b - a
    den = way.x * d.y - way.y * d.x
    if abs(den) < 1e-9:
        return False
    w = a - p
    along = (w.x * d.y - w.y * d.x) / den
    at = (w.x * way.y - w.y * way.x) / den
    return along > 0.0 and -1e-6 <= at <= 1.0 + 1e-6


def _inside_room(points, others):
    """Whether other walls stand all the way round these points."""
    ends = [_ends(o) for o in others]
    mid = sum(points, Vector((0.0, 0.0))) / len(points)
    ways = [Vector((math.cos(a), math.sin(a))) for a in
            (math.radians(7.0 + 45.0 * i) for i in range(8))]
    return all(any(_crosses(mid, way, a, b) for a, b in ends)
               for way in ways)


def _met_end(point, others):
    """(wall, 'start' or 'end') of the one free wall end at this point,
    False when the point is against a wall some other way, None when
    nothing is there."""
    here = []
    against = False
    for obj in others:
        a, b = _ends(obj)
        if (a - point).length < SAME_POINT:
            here.append((obj, 'start'))
        elif (b - point).length < SAME_POINT:
            here.append((obj, 'end'))
        else:
            thick = hb_types.GeoNodeWall(obj).get_input('Thickness') or 0.0
            if _distance(point, a, b) < thick + TOUCH:
                against = True
    if len(here) == 1:
        return here[0]
    return False if here or against else None


def wrong_way(scene, run):
    """Whether this run of wall objects, in the order drawn, has the room
    on its walls' back faces."""
    if not run:
        return False
    points = [_ends(o)[0] for o in run] + [_ends(run[-1])[1]]
    others = _other_walls(scene, run)
    closed = len(run) > 2 and (points[0] - points[-1]).length < SAME_POINT
    if not closed:
        first, last = _met_end(points[0], others), _met_end(points[-1], others)
        if first is False or last is False:
            return False
        votes = []
        if first is not None:
            votes.append(first[1] == 'start')
        if last is not None:
            votes.append(last[1] == 'end')
        if votes:
            return all(votes)
    elif any(_met_end(p, others) is not None for p in points):
        return False
    if len(run) < 2 and not hb_types.wall_arc_angle(run[0]):
        return False
    if others and _inside_room(points, others):
        return False
    if closed:
        pairs = zip(points, points[1:])
        return sum(a.x * b.y - b.x * a.y for a, b in pairs) > 0.0
    angles = [_angle(b - a) for a, b in zip(points, points[1:])]
    turn = sum(_turn(a, b) for a, b in zip(angles, angles[1:]))
    turn += (hb_types.wall_arc_angle(run[0])
             + hb_types.wall_arc_angle(run[-1])) / 2.0
    return turn > MIN_TURN


def turn_round(scene, run):
    """Draw a run the other way along the same line. The walls keep their
    order and their joins; each takes the place, size and type of the one
    at the other end of the run."""
    from . import walls as W
    others = _other_walls(scene, run)
    wraps = [hb_types.GeoNodeWall(o) for o in run]
    points = [_ends(o)[0] for o in run] + [_ends(run[-1])[1]]
    closed = len(run) > 2 and (points[0] - points[-1]).length < SAME_POINT
    was = [(o.get('WALL_TYPE', 'Exterior'), w.get_input('Height'),
            w.get_input('Thickness'), hb_types.wall_arc_angle(o))
           for o, w in zip(run, wraps)][::-1]
    points.reverse()
    z = run[0].location.z
    for i, (obj, wall) in enumerate(zip(run, wraps)):
        a, b = points[i], points[i + 1]
        kind, height, thickness, arc = was[i]
        W.apply_wall_type(wall, kind, height, thickness)
        obj.location = (a.x, a.y, z)
        obj.rotation_euler.z = _angle(b - a)
        wall.set_input('Length', (b - a).length)
        if arc or hb_types.wall_arc_angle(obj):
            hb_types.ensure_wall_arc(
                obj.modifiers[obj.home_builder.mod_name].node_group)
            wall.set_input(hb_types.WALL_ARC_INPUT, -arc)
        obj.update_tag()
    if not closed:
        _join_neighbours(wraps, points, others)
    W._update_scene(scene)
    W.refresh_wall_junctions(scene, hb_house.level_of(run[0]))


def _join_neighbours(wraps, points, others):
    """Join the turned run to the walls it was drawn off, the way Draw
    Walls joins one wall to the next. A run between two ends of the same
    walls is held at one of them only, so the chain has a start."""
    first, last = _met_end(points[0], others), _met_end(points[-1], others)
    if first and first[1] == 'end':
        wraps[0].connect_to_wall(hb_types.GeoNodeWall(first[0]))
    if last and last[1] == 'start':
        if first or any(c.type == 'COPY_LOCATION'
                        for c in last[0].constraints):
            wraps[-1].obj_x.home_builder.connected_object = last[0]
        else:
            hb_types.GeoNodeWall(last[0]).connect_to_wall(wraps[-1])


def join_neighbours(scene, run):
    """Join a run of walls to the free wall ends it starts or ends at, for
    a run built from points rather than drawn off those walls. One that is
    already joined is left as it is."""
    from . import walls as W
    run = [o for o in run if o is not None]
    if not run or any(c.type == 'COPY_LOCATION' for c in run[0].constraints):
        return
    points = [_ends(o)[0] for o in run] + [_ends(run[-1])[1]]
    if len(run) > 2 and (points[0] - points[-1]).length < SAME_POINT:
        return
    _join_neighbours([hb_types.GeoNodeWall(o) for o in run], points,
                     _other_walls(scene, run))
    W._update_scene(scene)
    W.refresh_wall_junctions(scene, hb_house.level_of(run[0]))


def face_room(scene, run):
    """Turn a run just drawn to face the room it is round. Returns True
    when it was turned. A house's walls are left alone: they have rooms on
    both sides."""
    run = [o for o in run if o is not None]
    if (not run or not scene.home_builder.face_walls_to_room
            or hb_house.active_level_of_scene(scene) is not None
            or any(hb_house.level_of(o) for o in run)
            or any(c.type == 'COPY_LOCATION' for c in run[0].constraints)):
        return False
    if any(o.get('WALL_TYPE') == 'Railing'
           or o.get('WALL_TYPE') in hb_wall_graph.ROOM_ONLY_WALLS
           for o in run):
        return False
    from . import walls as W
    W._update_scene(scene)
    if not wrong_way(scene, run):
        return False
    turn_round(scene, run)
    return True


# ---- Turning walls with a room on them -------------------------------------

# Turned an odd number of times (1) or not: what reads a wall's faces by
# name, such as a drawing made of one of them, can tell they have swapped.
TURNED_KEY = 'HB_WALL_TURNED'
# Two walls turning less than this are in line
IN_LINE = math.radians(1.0)
MIN_LENGTH = units.inch(0.5)


def run_of(scene, wall_obj):
    """The connected run a wall is in, first to last."""
    from . import walls as W
    for chain in W.find_wall_chains(scene):
        if wall_obj in chain:
            return chain
    return [wall_obj]


def _cross(p, d, q, e):
    """Where the line through p along d meets the one through q along e."""
    den = d.x * e.y - d.y * e.x
    return p + d * (((q.x - p.x) * e.y - (q.y - p.y) * e.x) / den)


def _back_line(run):
    """The corners of a run along its walls' back faces, one more than it
    has walls, or why they can't be worked out."""
    spans = [_ends(o) for o in run]
    thick = [hb_types.GeoNodeWall(o).get_input('Thickness') or 0.0
             for o in run]
    ways = [(b - a).normalized() for a, b in spans]
    starts = [a + Vector((-d.y, d.x)) * t
              for (a, _b), d, t in zip(spans, ways, thick)]
    count = len(run)
    closed = count > 2 and (spans[0][0] - spans[-1][1]).length < SAME_POINT

    def corner(i, j):
        if abs(_turn(_angle(ways[i]), _angle(ways[j]))) > IN_LINE:
            return _cross(starts[i], ways[i], starts[j], ways[j])
        return starts[j] if abs(thick[i] - thick[j]) < 1e-4 else None

    points = [corner(count - 1, 0) if closed else starts[0]]
    points += [corner(i, i + 1) for i in range(count - 1)]
    points.append(points[0] if closed else
                  spans[-1][1] + Vector((-ways[-1].y, ways[-1].x)) * thick[-1])
    if any(p is None for p in points):
        return None, "Two walls of different thickness meet in a straight line"
    if any((b - a).dot(d) < MIN_LENGTH
           for a, b, d in zip(points, points[1:], ways)):
        return None, "A wall is too short to have its faces swapped"
    return points, None


def why_not(scene, run):
    """Why a run can't be turned in place, or None."""
    if hb_house.active_level_of_scene(scene) is not None or any(
            hb_house.level_of(o) for o in run):
        return "Walls of a house have rooms on both sides"
    if any(hb_types.wall_arc_angle(o) for o in run):
        return "The walls include a curved wall"
    if any(c.get('IS_SOFFIT_BP') for o in run for c in o.children):
        return ("A wall has a soffit on it. Delete the soffit, reverse the "
                "walls, then add it again")
    if any(c.get(flag) for o in run for c in o.children
           for flag in ('IS_FIREPLACE_BP', 'IS_BAY_BP')):
        return "A wall has a fireplace or a bay window in it"
    others = _other_walls(scene, run)
    for obj in run:
        for point in _ends(obj):
            if any((point - end).length < SAME_POINT
                   for other in others for end in _ends(other)):
                return ("Another wall, drawn the other way, meets a corner "
                        "of these walls")
    return _back_line(run)[1]


def _square_to_wall(obj):
    return (obj.parent_type == 'OBJECT'
            and all(abs(a) < 1e-4 for a in obj.rotation_euler)
            and (obj.matrix_parent_inverse
                 - Matrix.Identity(4)).to_translation().length < 1e-6)


def _swap(opts, pairs):
    for a, b in pairs:
        if a in opts and b in opts:
            opts[a], opts[b] = opts[b], opts[a]


def _turn_opening(obj, span, thickness):
    """Stand a door, window or opening on the wall's new front the way
    one is placed, the same hole in the same place: a door keeps the side
    it is hinged on and the side it swings to in the room."""
    from ..product_libraries.common import door_window_geo as geo
    cage = hb_types.GeoNodeCage(obj)
    obj.location.x = span - obj.location.x - cage.get_input('Dim X')
    obj.location.y = thickness - obj.location.y - cage.get_input('Dim Y')
    child = geo._swing_child(obj)
    if child is not None:
        swing = hb_types.GeoNodeObject(child)
        for name in ('Is Left', 'Swing Inside'):
            swing.set_input(name, not swing.get_input(name))
    opts = geo.merged_opts(obj)
    if opts is not None:
        stored = geo.stored_opts(obj)
        pairs = [('sidelite_left', 'sidelite_right'),
                 ('include_interior_casing', 'include_exterior_casing')]
        pairs += [(k, k.replace('_ext_', '_int_')) for k in opts
                  if k.startswith('reveal_ext_')]
        _swap(opts, pairs)
        stored.update(opts)
        geo.set_opts(obj, stored)
    geo.build_geometry(obj)


def _turn_child(obj, span, thickness):
    """Keep what stands on a wall where it is in the room."""
    if obj.get('IS_GEONODE_CAGE') and _square_to_wall(obj) and (
            obj.get('IS_ENTRY_DOOR_BP') or obj.get('IS_WINDOW_BP')
            or any(m.type == 'BOOLEAN' and m.object is obj
                   for m in obj.parent.modifiers)):
        _turn_opening(obj, span, thickness)
        return
    flip = (Matrix.Translation((span, thickness, 0.0))
            @ Matrix.Rotation(math.pi, 4, 'Z'))
    inverse = obj.matrix_parent_inverse
    if (all(abs(inverse[r][c] - (r == c)) < 1e-9
            for r in range(4) for c in range(4))
            and obj.rotation_mode in ('XYZ', 'YXZ')):
        # Written as numbers, so a half turn is exactly one.
        x, y, z = obj.location
        obj.location = (span - x, thickness - y, z)
        obj.rotation_euler.z = math.remainder(
            obj.rotation_euler.z + math.pi, 2.0 * math.pi)
        if abs(obj.rotation_euler.z) < 1e-6:
            obj.rotation_euler.z = 0.0
    else:
        obj.matrix_basis = inverse.inverted() @ flip @ inverse @ obj.matrix_basis
    if obj.get('IS_BACKSPLASH') and obj.get('bs_side'):
        obj['bs_side'] = 'FRONT' if obj['bs_side'] == 'BACK' else 'BACK'


def _turn_notes(wall_obj, span):
    from . import elevation_mode
    notes = elevation_mode._user_notes(wall_obj)
    for note in notes:
        note['x'] = span - note['x']
        if note['tip']:
            note['tip'][0] = span - note['tip'][0]
    if notes:
        elevation_mode._set_user_notes(wall_obj, notes)


def _let_go(run):
    """Take the joins off a run and off whatever hangs on its ends, all
    left standing where they are: the drawings' copies of its walls too,
    which are held to the same ends."""
    ends = {hb_types.GeoNodeWall(o).obj_x for o in run}
    held = [(obj, con, con.target.matrix_world.translation.copy())
            for obj in bpy.data.objects
            for con in obj.constraints
            if con.type == 'COPY_LOCATION' and con.target is not None
            and (con.target in ends or obj in run)]
    for obj, con, at in held:
        obj.constraints.remove(con)
        if obj.parent is None:
            obj.location = at
    for obj in bpy.data.objects:
        if obj.get('obj_x') and (
                obj in ends or obj.home_builder.connected_object in run):
            obj.home_builder.connected_object = None


def reverse_in_place(scene, run):
    """Swap the front and back faces of a run of walls without moving the
    walls or anything on them. Each wall is drawn the other way along what
    was its back face, the corners worked out there, and the joins run the
    other way. Check why_not first."""
    from . import wall_baseboard, walls as W
    W._update_scene(scene)
    points, _problem = _back_line(run)
    closed = len(run) > 2 and (points[0] - points[-1]).length < SAME_POINT
    starts = [_ends(o) for o in run]
    _let_go(run)
    for i, obj in enumerate(run):
        wall = hb_types.GeoNodeWall(obj)
        a, b = starts[i]
        way = (b - a).normalized()
        thickness = wall.get_input('Thickness') or 0.0
        # How far the new start is along the wall as it was drawn.
        span = (points[i + 1] - a).dot(way)
        obj.location = (points[i + 1].x, points[i + 1].y, obj.location.z)
        obj.rotation_euler.z = _angle(points[i] - points[i + 1])
        wall.set_input('Length', (points[i + 1] - points[i]).length)
        for child in list(obj.children):
            if child is wall.obj_x or child.get(wall_baseboard.TAG):
                continue
            _turn_child(child, span, thickness)
        _turn_notes(obj, span)
        obj[TURNED_KEY] = 0 if obj.get(TURNED_KEY) else 1
        obj.update_tag()
    W._update_scene(scene)
    wraps = [hb_types.GeoNodeWall(o) for o in reversed(run)]
    for before, after in zip(wraps, wraps[1:]):
        after.connect_to_wall(before)
    if closed:
        wraps[-1].obj_x.home_builder.connected_object = wraps[0].obj
    W._update_scene(scene)
    W.refresh_wall_junctions(scene, hb_house.level_of(run[0]))
    wall_baseboard.refresh(scene)
    W._update_scene(scene)
