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
"""

import math

from mathutils import Vector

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
