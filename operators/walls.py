import bpy
import bmesh
import math
import os
import gpu
import blf
from mathutils import Vector
from mathutils.geometry import intersect_line_plane, tessellate_polygon
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader
from .. import hb_types, hb_snap, hb_placement, hb_utils, units
from .. import cutters
from .. import hb_house
from .. import hb_wall_graph
from .. import hb_rooms
from . import tool_session
from . import wall_facing

# Wall Junctions
# Every corner, T and multi-way junction is worked out by hb_wall_graph
# from where the walls actually are, one level at a time, and written onto
# the walls' end inputs. The functions below are the old entry points; they
# all refresh the level the given wall is on.

_END_INPUTS = {
    hb_wall_graph.START: ('Left Extension', 'Left Angle'),
    hb_wall_graph.END: ('Right Extension', 'Right Angle'),
}


def _wall_scene(wall_obj):
    scenes = wall_obj.users_scene
    if bpy.context.scene in scenes:
        return bpy.context.scene
    return scenes[0] if scenes else None


def _update_scene(scene):
    """Bring matrix_world up to date: callers set rotations, lengths and
    locations directly, and constrained walls only move on evaluation."""
    try:
        if scene == bpy.context.scene:
            bpy.context.view_layer.update()
        elif scene.view_layers:
            scene.view_layers[0].update()
    except Exception:
        pass


def wall_seg(wall_obj):
    """The junction graph's view of a wall, or None if it can't be read."""
    wall = hb_types.GeoNodeWall(wall_obj)
    if not wall.has_modifier():
        return None
    try:
        length = wall.get_input('Length')
        thickness = wall.get_input('Thickness')
    except (ValueError, KeyError, AttributeError):
        return None
    m = wall_obj.matrix_world
    start = m.translation
    rot = m.to_euler().z
    end = (start.x + math.cos(rot) * length, start.y + math.sin(rot) * length)
    return hb_wall_graph.Seg(wall_obj.name, (start.x, start.y), end, thickness,
                             hb_house.level_of(wall_obj),
                             wall_obj.get('WALL_TYPE', 'Exterior'),
                             hb_types.wall_arc_angle(wall_obj))


def level_wall_segs(scene, level=None):
    """{name: obj} and Segs for the walls in `scene`, on one level (a level
    uid, '' for untagged walls) or every level (None)."""
    objs, segs = {}, []
    for obj in scene.objects:
        if 'IS_WALL_BP' not in obj:
            continue
        if level is not None and hb_house.level_of(obj) != level:
            continue
        if obj.get('WALL_TYPE') in hb_wall_graph.MODULE_WALL_TYPES:
            continue                # a dormer front or a bay's side: placed by its module
        seg = wall_seg(obj)
        if seg is None:
            continue
        objs[obj.name] = obj
        segs.append(seg)
    return objs, segs


_rooms_held = 0     # > 0 while a drag holds room rebuilds back (see rooms_held)


class rooms_held:
    """While inside, refresh_wall_junctions leaves the rooms alone - a
    drag rebuilds them once when it ends rather than on every move."""

    def __enter__(self):
        global _rooms_held
        _rooms_held += 1

    def __exit__(self, *exc):
        global _rooms_held
        _rooms_held -= 1


def refresh_wall_junctions(scene=None, level=None):
    """Recompute every wall end on a level (or all levels) of a scene.
    Returns the names of the walls written."""
    scene = scene or bpy.context.scene
    if scene is None:
        return set()
    _update_scene(scene)
    objs, segs = level_wall_segs(scene, level)
    # Room dividers aren't built: real walls meet as if they weren't
    # there, and their own ends stay square
    graph = hb_wall_graph.build_graph(hb_wall_graph.built_walls(segs))
    cuts = hb_wall_graph.solve(graph)
    for seg in segs:
        obj = objs[seg.id]
        wall = hb_types.GeoNodeWall(obj)
        has_ext = wall.has_input('Left Extension')
        for which, (ext_name, angle_name) in _END_INPUTS.items():
            cut = cuts.get((seg.id, which), (0.0, 0.0))
            ext, angle = hb_wall_graph.to_inputs(seg, which, cut, has_ext)
            wall.set_input(angle_name, angle)
            if has_ext:
                wall.set_input(ext_name, ext)
        # Direct modifier writes need an explicit depsgraph tag to show up
        # without a view move - see update_wall_height.
        obj.update_tag()
    # In a house, the rooms these walls enclose follow them
    if _rooms_held:
        return set(objs)
    try:
        hb_rooms.rebuild_after_walls(scene, level)
    except Exception as ex:
        print('Home Builder: rebuilding rooms failed: %s' % ex)
    return set(objs)


def _constrained_start(obj):
    for con in obj.constraints:
        if con.type == 'COPY_LOCATION' and con.target is not None:
            return True
    return False


def capture_tees(scene, level=None):
    """Every wall end that lands partway along another wall (a T), as
    (wall, end, host, face), so restore_tees can put it back on that face
    after the host moves. Call before an edit."""
    _update_scene(scene)
    objs, segs = level_wall_segs(scene, level)
    graph = hb_wall_graph.build_graph(hb_wall_graph.built_walls(segs))
    records = []
    for node in graph.tees():
        seg_id, which = node.ends[0]
        records.append((objs[seg_id], which, objs[node.host.seg_id],
                        node.host.side))
    return records


# A T end closer than this to its host's face has not moved (lengths are
# stored in single precision, so a resting end is a few tenths of a micron off)
TEE_MOVED = 1e-5


def fit_openings_to_wall(wall_obj):
    """Make the doors and windows in a wall as deep as the wall. Returns how
    many changed. Call after the wall's Thickness is set."""
    from ..product_libraries.common import door_window_geo
    wall = hb_types.GeoNodeWall(wall_obj)
    if not wall.has_modifier():
        return 0
    thickness = wall.get_input('Thickness')
    count = 0
    for child in wall_obj.children:
        if not (child.get('IS_ENTRY_DOOR_BP') or child.get('IS_WINDOW_BP')):
            continue
        cage = hb_types.GeoNodeCage(child)
        if not cage.has_modifier():
            continue
        if abs(cage.get_input('Dim Y') - thickness) < 1e-6:
            continue
        cage.set_input('Dim Y', thickness)
        # The swing follows the cage by driver; a built door or window has
        # its jambs and casing made to the depth
        if door_window_geo.stored_opts(child) is not None:
            door_window_geo.build_geometry(child)
        child.update_tag()
        count += 1
    return count


def restore_tees(records, scene):
    """Slide each captured T end back onto its host's face along the
    wall's own line, keeping the wall's other end where it is. An end at
    a wall's start moves the wall's origin, and what is parented to the
    wall moves with it - the same as a chain neighbour of a dragged wall.
    The scene is brought up to date only after an end really moved: most
    T ends stay put, and each update re-evaluates every wall."""
    stale = True
    for obj, which, host_obj, side in records:
        if obj.name not in bpy.data.objects or host_obj.name not in bpy.data.objects:
            continue
        if stale:
            _update_scene(scene)
            stale = False
        seg, host = wall_seg(obj), wall_seg(host_obj)
        if seg is None or host is None:
            continue
        face = host.face_point(host.thickness if side == 'FAR' else 0.0)
        p = hb_wall_graph.intersect(seg.start, seg.dir, face, host.dir)
        if p is None:
            continue
        wall = hb_types.GeoNodeWall(obj)
        old_len = wall.get_input('Length')
        if which == hb_wall_graph.END:
            new_len = (p[0] - seg.start[0]) * seg.dir[0] + (p[1] - seg.start[1]) * seg.dir[1]
            if new_len > 0.001 and abs(new_len - old_len) > TEE_MOVED:
                wall.set_input('Length', new_len)
                stale = True
        elif not _constrained_start(obj):
            new_len = (seg.end[0] - p[0]) * seg.dir[0] + (seg.end[1] - p[1]) * seg.dir[1]
            if new_len > 0.001 and abs(new_len - old_len) > TEE_MOVED:
                obj.location.x, obj.location.y = p
                wall.set_input('Length', new_len)
                stale = True
        obj.update_tag()


def wall_type_size(props, wall_type, level=None):
    """(height, thickness) a new wall of this type is drawn at, from the
    scene's home_builder settings, and on a house's level its height."""
    if wall_type in {'Exterior', 'Interior'}:
        height = props.ceiling_height
    elif wall_type == 'Half':
        height = props.half_wall_height
    elif wall_type == 'Railing':
        height = props.railing_height
    elif wall_type in hb_wall_graph.ROOM_ONLY_WALLS:
        height = DIVIDER_HEIGHT
    else:  # Fake
        height = props.fake_wall_height
    if wall_type == 'Exterior':
        thickness = props.exterior_wall_thickness
    elif wall_type in {'Interior', 'Half'}:
        thickness = props.interior_wall_thickness
    elif wall_type == 'Railing':
        thickness = props.railing_thickness
    elif wall_type in hb_wall_graph.ROOM_ONLY_WALLS:
        thickness = DIVIDER_THICKNESS
    else:  # Fake — thin decorative panel
        thickness = units.inch(0.75)
    if level is not None:
        height = hb_house.new_wall_height(level, wall_type, props)
        # A house's assembly for the type sets new walls' thickness
        from .. import hb_assemblies
        asm = hb_assemblies.default_for(level.id_data.hb_house, wall_type)
        if asm is not None:
            thickness = hb_assemblies.total(asm)
    return height, thickness


def apply_wall_type(wall, wall_type, height, thickness):
    """Give a wall (a GeoNodeWall) a type's size and tags, clearing
    another type's."""
    wall.set_input('Thickness', thickness)
    wall.set_input('Height', height)
    obj = wall.obj
    for key in ('IS_HALF_WALL', 'IS_FAKE_WALL', 'IS_RAILING',
                'IS_ROOM_DIVIDER', 'IS_PORCH_EDGE'):
        if key in obj:
            del obj[key]
    obj.display_type = 'TEXTURED'
    obj.hide_render = False

    # Tag with wall type for identification
    obj['WALL_TYPE'] = wall_type
    # Made with the house's assembly for the type when it is that thick
    from .. import hb_assemblies
    asm = hb_assemblies.default_for(hb_assemblies.house_of(), wall_type)
    if asm is not None and abs(hb_assemblies.total(asm) - thickness) < hb_assemblies.TOLERANCE:
        obj[hb_assemblies.ASSEMBLY_KEY] = asm.uid
    elif hb_assemblies.ASSEMBLY_KEY in obj:
        del obj[hb_assemblies.ASSEMBLY_KEY]
    if wall_type == 'Half':
        obj['IS_HALF_WALL'] = True
    elif wall_type == 'Fake':
        obj['IS_FAKE_WALL'] = True
    elif wall_type == 'Railing':
        obj['IS_RAILING'] = True
    elif wall_type in hb_wall_graph.ROOM_ONLY_WALLS:
        style_room_only_wall(obj, wall_type)
    obj.update_tag()


def build_wall_run(scene, points, wall_type='Exterior', level=None,
                   thickness=None, height=None, closed=False, arcs=None):
    """Walls along a run of plan points, joined end to end as Draw Walls
    joins them - and closed back to the first point with `closed` - with
    the type's size unless a thickness or height is given. In a house, on
    `level` (the active level when None). `arcs` ({segment index: arc
    angle}, see hb_wall_graph.collapse_arcs) bends those segments' walls.
    The scene must be the context's (new objects go into it). Returns the
    wall objects.

    Wall wrappers are kept here, not collection items, so nothing is held
    across an add()."""
    from mathutils import Vector
    pts = [Vector((p[0], p[1], 0.0)) for p in points]
    if closed and len(pts) > 2 and (pts[0] - pts[-1]).length < 1e-6:
        pts.pop()
    count = len(pts) if closed else len(pts) - 1
    if count < 1:
        return []
    if level is None:
        level = hb_house.active_level_of_scene(scene)
    h, t = wall_type_size(scene.home_builder, wall_type, level)
    h = h if height is None else height
    t = t if thickness is None else thickness
    walls = []
    with rooms_held():
        for i in range(count):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            d = b - a
            if d.length < 0.01:
                continue
            wall = hb_types.GeoNodeWall()
            wall.create("Wall")
            apply_wall_type(wall, wall_type, h, t)
            wall.obj.location = a
            wall.obj.rotation_euler.z = math.atan2(d.y, d.x)
            wall.set_input('Length', d.length)
            if arcs and arcs.get(i):
                hb_types.ensure_wall_arc(wall.obj.modifiers[wall.obj.home_builder.mod_name].node_group)
                wall.set_input(hb_types.WALL_ARC_INPUT, float(arcs[i]))
            if level is not None:
                hb_house.assign_wall_to_level(wall.obj, level, scene)
            if walls:
                wall.connect_to_wall(walls[-1])
            walls.append(wall)
        if closed and len(walls) > 2:
            walls[-1].obj_x.home_builder.connected_object = walls[0].obj
    bpy.context.view_layer.update()
    if walls:
        refresh_wall_junctions(scene, level.uid if level is not None else None)
    return [w.obj for w in walls]


def calculate_wall_miter_angles(wall_obj):
    """Recompute the junctions on this wall's level (its corners, Ts and
    multi-way joins, and every other wall end there)."""
    scene = _wall_scene(wall_obj)
    if scene is not None:
        refresh_wall_junctions(scene, hb_house.level_of(wall_obj))


# Room dividers and porch edges are drawn as a thin wire strip on the
# floor - enough to see and pick in plan, never rendered
DIVIDER_HEIGHT = units.inch(0.25)

# How close the cursor must be to a wall end's outside corner to pick the
# corner instead of connecting to the end
CORNER_PICK_RADIUS = units.inch(1)
DIVIDER_THICKNESS = units.inch(0.5)


def style_room_only_wall(obj, wall_type):
    """Make a wall one that only closes rooms (a room divider or a porch
    edge): tagged, wire-drawn and not rendered."""
    obj['WALL_TYPE'] = wall_type
    obj['IS_ROOM_DIVIDER' if wall_type == 'Divider' else 'IS_PORCH_EDGE'] = True
    obj.display_type = 'WIRE'
    obj.hide_render = True


def style_divider(obj):
    style_room_only_wall(obj, 'Divider')


def update_all_wall_miters():
    """Recompute the junctions of every wall in every scene. Each room is
    its own scene, so walking only the active one would leave the others
    with corners worked out for walls that have since changed."""
    for scene in bpy.data.scenes:
        refresh_wall_junctions(scene)


def update_connected_wall_miters(wall_obj):
    """Update the junctions of a wall and everything it meets."""
    calculate_wall_miter_angles(wall_obj)


# A wall start this close to another wall's end, with nothing holding the
# two together, is a corner that has come apart rather than a gap that
# was drawn
REJOIN_TOLERANCE = units.inch(6)
# Ends closer than this already meet
_MEET_TOLERANCE = 0.005


def _wall_chain_target(obj):
    """The wall this wall's start is held on, or None."""
    for con in obj.constraints:
        target = con.target if con.type == 'COPY_LOCATION' else None
        if target is not None and target.parent is not None:
            return target.parent
    return None


def _wall_own_ends(wall):
    """((x, y) start, (x, y) end) from the wall's own transform, so a
    wall moved a moment ago reads right without a depsgraph update."""
    obj = wall.obj
    length = wall.get_input('Length') or 0.0
    rot = obj.rotation_euler.z
    x, y = obj.location.x, obj.location.y
    return (x, y), (x + math.cos(rot) * length, y + math.sin(rot) * length)


def rejoin_loose_wall_ends(scene, tolerance=REJOIN_TOLERANCE):
    """Close the corners of ``scene`` that have come a little apart.

    A wall that is not held on another wall, and starts within
    ``tolerance`` of a free wall end, is moved onto that end and held
    there like a wall drawn after it, so later resizes carry it along.
    Whatever is on a moved wall goes with it; lengths and angles are
    kept. Each run of walls is walked from its first wall, which stays
    where it is. Returns how many walls were joined.
    """
    walls = {}
    for obj in scene.objects:
        if 'IS_WALL_BP' not in obj or obj.parent is not None:
            continue
        wall = hb_types.GeoNodeWall(obj)
        if wall.obj_x is None or not wall.has_modifier():
            continue
        walls[obj.name] = wall
    if len(walls) < 2:
        return 0

    names = sorted(walls)
    ends = {name: _wall_own_ends(walls[name]) for name in names}
    held = {}
    for name in names:
        target = _wall_chain_target(walls[name].obj)
        if target is not None and target.name in walls:
            held[name] = target.name

    # Closest pairs first, one wall per end: a second wall ending on the
    # same point is a tee, which the junction solver looks after.
    pairs = []
    for name in names:
        obj = walls[name].obj
        if _wall_chain_target(obj) is not None:
            continue
        start = ends[name][0]
        for other in names:
            if other == name:
                continue
            o_wall = walls[other]
            if o_wall.obj_x.home_builder.connected_object is not None:
                continue
            if abs(o_wall.obj.location.z - obj.location.z) > _MEET_TOLERANCE:
                continue
            o_end = ends[other][1]
            gap = math.hypot(o_end[0] - start[0], o_end[1] - start[1])
            if gap < tolerance:
                pairs.append((gap, name, other))
    before = {}
    taken = set()
    for _gap, name, other in sorted(pairs):
        if name in before or other in taken:
            continue
        before[name] = other
        taken.add(other)

    # A closed room would chain all the way round onto itself: its first
    # wall stays free, and the last wall's far end is marked as meeting
    # it once the walls are in place.
    closing = {}
    for name in names:
        seen = [name]
        cur = before.get(name, held.get(name))
        while cur is not None and cur not in seen:
            seen.append(cur)
            cur = before.get(cur, held.get(cur))
        if cur is not None and cur == name:
            free = sorted(n for n in seen if n in before)
            if free:
                closing[before.pop(free[0])] = free[0]

    joined = 0
    pending = dict(before)
    with rooms_held():
        while pending:
            ready = [n for n in sorted(pending)
                     if pending[n] not in pending]
            if not ready:
                break
            for name in ready:
                prev = pending.pop(name)
                wall = walls[name]
                end = _wall_own_ends(walls[prev])[1]
                wall.obj.location.x = end[0]
                wall.obj.location.y = end[1]
                wall.connect_to_wall(walls[prev])
                joined += 1
        for last, first in closing.items():
            end = _wall_own_ends(walls[last])[1]
            start = _wall_own_ends(walls[first])[0]
            if math.hypot(end[0] - start[0],
                          end[1] - start[1]) < _MEET_TOLERANCE:
                walls[last].obj_x.home_builder.connected_object = (
                    walls[first].obj)
    return joined


# Larger gaps between a wall and the wall it is meant to meet are a room
# drawn open on purpose, not a corner to point out
OPEN_CORNER_LIMIT = units.inch(24)


def open_wall_corners(scene, limit=OPEN_CORNER_LIMIT):
    """Gaps (meters) where a wall is meant to meet the next one but its end
    is not on that wall's start. Moving walls cannot close these: the
    room's own lengths and angles do not add up, so a length has to
    change."""
    _update_scene(scene)
    gaps = []
    for obj in scene.objects:
        if 'IS_WALL_BP' not in obj or obj.parent is not None:
            continue
        wall = hb_types.GeoNodeWall(obj)
        if wall.obj_x is None:
            continue
        other = wall.obj_x.home_builder.connected_object
        if other is None or other == obj or other.name not in scene.objects:
            continue
        length = wall.get_input('Length') or 0.0
        end = obj.matrix_world @ Vector((length, 0.0, 0.0))
        start = other.matrix_world.translation
        gap = math.hypot(end.x - start.x, end.y - start.y)
        if hb_wall_graph.JOIN_TOL <= gap < limit:
            gaps.append(gap)
    return gaps


# Room Lighting Helpers
def point_in_polygon(point, polygon):
    """Ray casting algorithm to check if point is inside polygon."""
    x, y = point.x, point.y
    n = len(polygon)
    inside = False
    
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i].x, polygon[i].y
        xj, yj = polygon[j].x, polygon[j].y
        
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    
    return inside
  
def get_wall_endpoints(wall_obj):
    """Get the start and end points of a wall in world coordinates."""
    
    world_matrix = wall_obj.matrix_world
    start = world_matrix.translation.copy()
    
    rot_z = wall_obj.matrix_world.to_euler().z
    
    # Find obj_x child to get wall length
    length = 0
    for child in wall_obj.children:
        if 'obj_x' in child.name.lower():
            length = child.location.x
            break
    
    direction = Vector((math.cos(rot_z), math.sin(rot_z), 0))
    end = start + direction * length
    
    return start.to_2d(), end.to_2d()

def wall_face_extents(wall_obj):
    """Where each face of the wall actually starts and ends, as built.

    The drawn length runs between the reference endpoints, but a junction
    trims or extends each end (Extension) and shears the far face's corner
    (Angle), so the faces reach past - or stop short of - 0 and Length.
    Returns {'back': (x0, x1), 'front': (x0, x1)} along the wall in its
    own space (back is the reference face, front is offset by the
    thickness), or None if the wall can't be read."""
    wall = hb_types.GeoNodeWall(wall_obj)
    if not wall.has_modifier():
        return None
    try:
        length = wall.get_input('Length')
        t = wall.get_input('Thickness')
        left_angle = wall.get_input('Left Angle')
        right_angle = wall.get_input('Right Angle')
    except (ValueError, KeyError, AttributeError):
        return None
    left_ext = wall.get_input('Left Extension') if wall.has_input('Left Extension') else 0.0
    right_ext = wall.get_input('Right Extension') if wall.has_input('Right Extension') else 0.0
    back = (-left_ext, length + right_ext)
    front = (back[0] + math.tan(left_angle) * t, back[1] + math.tan(right_angle) * t)
    return {'back': back, 'front': front}


def wall_plan_corners(wall_obj):
    """The wall's four plan corners in world XY, as built: [(end, face,
    point)] with end 'start'/'end' and face 'back'/'front'."""
    ext = wall_face_extents(wall_obj)
    if ext is None:
        return []
    m = wall_obj.matrix_world
    wall = hb_types.GeoNodeWall(wall_obj)
    t = wall.get_input('Thickness')
    length, arc = wall.get_input('Length'), hb_types.wall_arc_angle(wall_obj)
    out = []
    for face, y in (('back', 0.0), ('front', t)):
        x0, x1 = ext[face]
        for end, x in (('start', x0), ('end', x1)):
            bx, by = hb_wall_graph.bend(x, y, length, arc)
            out.append((end, face, (m @ Vector((bx, by, 0.0))).to_2d()))
    return out


def find_wall_chains(scene=None):
    """Find connected chains of walls in a scene, returning list of ordered wall objects.
    
    Handles both open chains (interior walls) and closed loops (room perimeters).
    Supports junction points where multiple walls share the same start/end location.
    Closed loops are detected first so interior branches don't steal perimeter walls.
    Defaults to the active scene; pass `scene` to walk another room.
    """
    scene = scene or bpy.context.scene
    walls = [obj for obj in scene.objects if obj.get('IS_WALL_BP')]
    
    if not walls:
        return []
    
    wall_data = {}
    for wall in walls:
        start, end = get_wall_endpoints(wall)
        wall_data[wall.name] = {'obj': wall, 'start': start, 'end': end,
                                'level': hb_house.level_of(wall)}
    
    tolerance = 0.01
    
    # Build adjacency lists — each wall can have multiple successors
    connections = {}
    for name1, data1 in wall_data.items():
        succs = []
        for name2, data2 in wall_data.items():
            # Walls on different levels can sit exactly above each other
            if data1['level'] != data2['level']:
                continue
            if name1 != name2 and (data1['end'] - data2['start']).length < tolerance:
                succs.append(name2)
        connections[name1] = succs
    
    chains = []
    used = set()
    
    # --- First pass: find closed loops ---
    # Try each wall as a potential loop start. Interior branches won't form loops,
    # so only true perimeters (and closed interior rooms) get claimed here.
    for name in wall_data:
        if name in used:
            continue
        
        chain = []
        current = name
        trace_visited = set()
        is_loop = False
        
        while current and current not in trace_visited and current not in used:
            trace_visited.add(current)
            chain.append(current)
            all_succs = connections.get(current, [])
            
            # Check if any successor closes the loop back to the start
            if name in all_succs and len(chain) > 2:
                is_loop = True
                break
            
            # Pick an unused successor (not visited in this trace, not globally used)
            next_succs = [s for s in all_succs if s not in trace_visited and s not in used]
            current = next_succs[0] if next_succs else None
        
        if is_loop:
            used.update(chain)
            chains.append([wall_data[n]['obj'] for n in chain])
    
    # --- Second pass: trace remaining walls as open chains ---
    has_predecessor = set()
    for succs in connections.values():
        has_predecessor.update(succs)
    start_walls = [name for name in wall_data if name not in has_predecessor and name not in used]
    
    def trace_open_chain(start_name):
        chain = []
        current = start_name
        while current and current not in used:
            used.add(current)
            chain.append(wall_data[current]['obj'])
            unused_succs = [s for s in connections.get(current, []) if s not in used]
            current = unused_succs[0] if unused_succs else None
        return chain
    
    for start_name in start_walls:
        if start_name not in used:
            chain = trace_open_chain(start_name)
            if chain:
                chains.append(chain)
    
    # Third pass: pick up any remaining isolated walls
    for name in wall_data:
        if name not in used:
            chain = trace_open_chain(name)
            if chain:
                chains.append(chain)
    
    return chains

def get_room_boundary_points(wall_chain):
    """Extract boundary points from a chain of walls."""

    points = []
    
    for wall in wall_chain:
        start, end = get_wall_endpoints(wall)
        if not points or (Vector(points[-1]) - Vector((start.x, start.y, 0))).length > 0.01:
            points.append(Vector((start.x, start.y, 0)))
    
    if wall_chain:
        start, end = get_wall_endpoints(wall_chain[-1])
        points.append(Vector((end.x, end.y, 0)))
    
    return points

def is_closed_loop(points, tolerance=0.01):
    """Check if the points form a closed loop."""
    if len(points) < 3:
        return False
    return (points[0] - points[-1]).length < tolerance


# A run of walls that does not close (one wall, an L, a U) still faces a
# room. Its floor, ceiling and lights are laid over that room: in front of
# every wall at least this deep, or as deep as the run's own returns reach.
OPEN_ROOM_MIN_DEPTH = 3.6576   # 12'


def _open_chain_room_side(chain, segs):
    """+1 when the room is on the walls' right (their reference face, where
    cabinets are placed), -1 when what is hung on the walls sits on their
    left instead."""
    votes = 0.0
    for wall, (s, e) in zip(chain, segs):
        d = (e - s).normalized()
        n = Vector((d.y, -d.x))
        for child in wall.children:
            if child.name.lower().startswith('obj_'):
                continue
            for ob in [child] + list(child.children_recursive)[:40]:
                if ob.type != 'MESH':
                    continue
                c = ob.matrix_world @ (sum((Vector(v) for v in ob.bound_box),
                                           Vector()) / 8.0)
                votes += (c.to_2d() - s).dot(n)
    return -1 if votes < 0.0 else 1


def open_chain_boundary(chain):
    """open_walls_boundary for one run of walls."""
    return open_walls_boundary([chain])


def open_walls_boundary(chains):
    """Plan outline of the one room the open wall runs `chains` face, as
    a closed list of points (last repeats first). In front of each wall
    the room reaches to the nearest wall facing it (a galley's far side,
    the wall across from a U); where nothing faces it, OPEN_ROOM_MIN_DEPTH
    or as deep as the run's own returns. The boxes are hulled into one
    outline, so an L of a long wall and a short return gets a full room
    in front of the cabinets, not a strip the depth of the return. Empty
    when there are no walls with length."""
    from mathutils.geometry import convex_hull_2d
    runs = []    # [(segs, side)]
    for chain in chains:
        segs, walls = [], []
        for w in chain:
            s, e = get_wall_endpoints(w)
            if (e - s).length > 0.01:
                segs.append((s, e))
                walls.append(w)
        if segs:
            runs.append((segs, _open_chain_room_side(walls, segs)))
    if not runs:
        return []
    every = [(s, e) for segs, _side in runs for s, e in segs]
    corners = []
    for segs, side in runs:
        own = [p for seg in segs for p in seg]
        for s, e in segs:
            d = (e - s).normalized()
            n = Vector((d.y, -d.x)) * side
            length = (e - s).length
            facing = []
            for s2, e2 in every:
                d2 = (e2 - s2).normalized()
                if d.dot(d2) > -0.7:
                    continue        # not turned back toward this wall
                v = min((s2 - s).dot(n), (e2 - s).dot(n))
                if v <= 0.3:
                    continue        # beside or behind it
                u0 = min((s2 - s).dot(d), (e2 - s).dot(d))
                u1 = max((s2 - s).dot(d), (e2 - s).dot(d))
                if u1 < 0.0 or u0 > length:
                    continue        # not across from it
                facing.append(v)
            if facing:
                depth = min(facing)
            else:
                reach = max((p - s).dot(n) for p in own)
                depth = max(OPEN_ROOM_MIN_DEPTH, reach)
            corners += [s, e, e + n * depth, s + n * depth]
    hull = [corners[i] for i in convex_hull_2d(corners)]
    out = [Vector((p.x, p.y, 0.0)) for p in hull]
    out.append(out[0].copy())
    return out



def get_wall_chain_info(wall_obj):
    """
    Locate the chain containing wall_obj and, for closed loops, rotate the
    chain so chain[0] is the constraint-free anchor wall (the one with no
    COPY_LOCATION constraint targeting another wall in the chain).

    Returns (chain, idx, is_closed) or (None, -1, False) if not found.
    """
    chains = find_wall_chains()
    for chain in chains:
        if wall_obj not in chain:
            continue

        boundary_points = get_room_boundary_points(chain)
        closed = is_closed_loop(boundary_points)

        if closed:
            # Find the wall with no COPY_LOCATION constraint to another chain wall
            def has_chain_pred(obj):
                for con in obj.constraints:
                    if con.type == 'COPY_LOCATION' and con.target:
                        tp = con.target.parent
                        if tp and tp in chain and tp is not obj:
                            return True
                return False

            anchor_idx = next((i for i, o in enumerate(chain) if not has_chain_pred(o)), 0)
            # Rotate chain so anchor is at index 0
            chain = chain[anchor_idx:] + chain[:anchor_idx]

        idx = chain.index(wall_obj)
        return chain, idx, closed

    return None, -1, False


def _update_chain_miters(chain, is_closed):
    """Recompute the junctions of the level a chain is on."""
    if chain:
        calculate_wall_miter_angles(chain[0])


def _remiter_chain(chain):
    """Re-miter the level a wall chain is on. Returns the names of the
    walls it touched."""
    walls = [obj for obj in chain if hb_types.GeoNodeWall(obj).has_modifier()]
    if not walls:
        return set()
    scene = _wall_scene(walls[0])
    if scene is None:
        return set()
    return refresh_wall_junctions(scene, hb_house.level_of(walls[0]))


def offset_wall_perpendicular(wall_obj, offset, tolerance_deg=None):
    """
    Offset a wall perpendicular to its own direction by `offset` meters.
    Neighbor walls pivot and resize so their corner shared with the dragged
    wall shifts by offset * outward_normal, while their opposite corner is
    pinned (by the upstream constraint chain or by loop closure).

    This handles both perpendicular and angled neighbors. For perpendicular
    neighbors, delta is parallel to the neighbor's direction vector, so the
    rotation change is zero and only the length changes — equivalent to the
    earlier perpendicular-only behavior, with no regression.

    For closed loops: positive offset = outward (auto-detected via signed area).
    For open chains: positive offset = left of wall direction.

    The dragged wall itself never rotates and never changes length; it only
    translates (anchor / chain-head drags) or is passively repositioned by
    the constraint chain (middle drags).

    The `tolerance_deg` parameter is retained for API compatibility and
    ignored — Option A accepts any neighbor angle.

    Returns (success: bool, message: str).
    """
    import math

    chain, idx, is_closed = get_wall_chain_info(wall_obj)
    if chain is None:
        return False, "Selected wall is not part of a detected chain"

    scene = _wall_scene(wall_obj)
    tees = capture_tees(scene, hb_house.level_of(wall_obj)) if scene else []

    n = len(chain)
    this_rot = wall_obj.rotation_euler.z
    left_normal = Vector((-math.sin(this_rot), math.cos(this_rot), 0))

    # Outward direction
    if is_closed:
        pts = get_room_boundary_points(chain)
        if len(pts) >= 2 and (pts[0] - pts[-1]).length < 0.01:
            pts = pts[:-1]
        signed_area = 0.0
        m = len(pts)
        for i in range(m):
            p1 = pts[i]
            p2 = pts[(i + 1) % m]
            signed_area += p1.x * p2.y - p2.x * p1.y
        outward_sign = -1.0 if signed_area > 0 else 1.0
    else:
        outward_sign = 1.0  # + = left of direction for open chains

    outward_normal = outward_sign * left_normal
    delta = offset * outward_normal

    def _wall_vector(obj):
        r = obj.rotation_euler.z
        L = hb_types.GeoNodeWall(obj).get_input('Length')
        return Vector((math.cos(r) * L, math.sin(r) * L, 0))

    # Identify loop neighbors
    pred_obj = None
    succ_obj = None
    if is_closed:
        pred_obj = chain[(idx - 1) % n]
        succ_obj = chain[(idx + 1) % n]
    else:
        if idx > 0:
            pred_obj = chain[idx - 1]
        if idx < n - 1:
            succ_obj = chain[idx + 1]

    # Plan each neighbor's new length + rotation using the Option A formulas.
    # Predecessor's end is the shared corner (shifts by +delta); start is pinned.
    # Successor's start is the shared corner (shifts by +delta); end is pinned.
    # So pred new_vec = old + delta, succ new_vec = old - delta.
    planned = []
    for neighbor_obj, sign, label in (
        (pred_obj, +1.0, "predecessor"),
        (succ_obj, -1.0, "successor"),
    ):
        if neighbor_obj is None:
            continue
        old_vec = _wall_vector(neighbor_obj)
        new_vec = old_vec + sign * delta
        new_len = new_vec.length
        if new_len <= 0.001:
            return False, (f"Offset would collapse {label} wall "
                           f"(new length would be {new_len:.3f} m)")
        # Reject drags large enough to reverse a neighbor's direction. The
        # geometry would still be "valid" but the wall flips, which is almost
        # never what the user wants.
        if old_vec.dot(new_vec) <= 0.0:
            return False, (f"Offset would reverse {label} wall direction "
                           f"(try a smaller offset)")
        new_rot = math.atan2(new_vec.y, new_vec.x)
        planned.append((neighbor_obj, new_len, new_rot, label))

    # Apply planned length + rotation changes
    for neighbor_obj, new_len, new_rot, _ in planned:
        hb_types.GeoNodeWall(neighbor_obj).set_input('Length', new_len)
        neighbor_obj.rotation_euler.z = new_rot

    # Apply anchor / head translation
    if is_closed and (idx == 0 or idx == n - 1):
        anchor = chain[0]
        anchor.location.x += delta.x
        anchor.location.y += delta.y
    elif (not is_closed) and idx == 0:
        wall_obj.location.x += delta.x
        wall_obj.location.y += delta.y

    # Walls teeing into the moved walls follow them, then every junction
    # on the level is worked out again.
    if scene is not None:
        restore_tees(tees, scene)
    _update_chain_miters(chain, is_closed)

    return True, f"Offset wall by {offset:.3f} m"



def _draw_dim_text(x, y, text, color):
    """Draw centered text at screen position, sized to the UI scale so
    it stays readable on high-DPI displays."""
    font_id = 0
    try:
        s = bpy.context.preferences.system.ui_scale
    except AttributeError:
        s = 1.0
    blf.size(font_id, 13 * s)
    blf.color(font_id, *color)
    w, h = blf.dimensions(font_id, text)
    blf.position(font_id, x - w / 2, y - h / 2, 0)
    blf.draw(font_id, text)


def _draw_wall_length_dim(op):
    """GPU draw callback: renders the live wall length dimension while
    drawing walls. Reads state from the operator each frame.

    Replaces the legacy GeoNodeDimension scene-object approach used during
    wall draw, mirroring the door/window placement dimension pattern.
    """
    if not getattr(op, '_wall_dim_visible', False):
        return
    wall = getattr(op, 'current_wall', None)
    if wall is None:
        return
    try:
        wall_obj = wall.obj
        if wall_obj is None or wall_obj.name not in bpy.data.objects:
            return
    except (ReferenceError, AttributeError):
        return

    try:
        length = wall.get_input('Length')
        height = wall.get_input('Height')
        thickness = wall.get_input('Thickness') or 0.0
    except Exception:
        return

    if length is None or length < 0.001:
        return

    context = bpy.context
    region = context.region
    rv3d = context.region_data
    if region is None or rv3d is None:
        return

    # Wall local axes in world space (length runs along local +X)
    wm = wall_obj.matrix_world
    wall_dir = Vector((wm[0][0], wm[1][0], wm[2][0]))
    if wall_dir.length < 1e-6:
        return
    wall_dir.normalize()

    # Z position: just above the top of the wall (matches legacy 1" offset)
    base_z = wm[2][3] + (height or 0) + units.inch(1)

    origin_2d = Vector((wm[0][3], wm[1][3], base_z))
    end_2d = origin_2d + wall_dir * length

    s_start = view3d_utils.location_3d_to_region_2d(region, rv3d, origin_2d)
    s_end = view3d_utils.location_3d_to_region_2d(region, rv3d, end_2d)
    if s_start is None or s_end is None:
        return

    seg = s_end - s_start
    if seg.length < 2:
        return
    seg_dir = seg.normalized()
    # Perpendicular in screen space — push dim outward (away from wall body)
    perp = Vector((-seg_dir.y, seg_dir.x))

    # Which side of the line the wall body is on, asked of the wall
    # rather than of the screen. The body runs from the origin line (its
    # BACK face) to +thickness along local +Y — the convention
    # _draw_wall_snap_dimensions builds its faces from — so local -Y is
    # the clear side, whatever the wall is rotated to.
    #
    # It used to sample the wall's ORIGIN at half height and ask which
    # side of the dimension line that fell on. From the middle of the
    # line the origin lies back along the wall, so the number being
    # tested was the rounding left over after the along-wall part
    # cancelled: near zero, and free to change sign on any small move.
    # Walls get drawn in a top view, where the half-height drop projects
    # to nothing as well, and rotating one ran that residue back and
    # forth through zero — the dimension flipping sides as it turned.
    body_dir = Vector((wm[0][1], wm[1][1], wm[2][1]))
    if body_dir.length > 1e-6:
        body_dir.normalize()
    probe_len = max(thickness, units.inch(4))
    mid_world = origin_2d + wall_dir * (length / 2.0)
    s_mid = view3d_utils.location_3d_to_region_2d(region, rv3d, mid_world)
    s_probe = view3d_utils.location_3d_to_region_2d(
        region, rv3d, mid_world - body_dir * probe_len)

    # Keep the side we chose for this wall unless the geometry says
    # otherwise clearly. Edge-on views leave the probe with almost no
    # length on screen, and a hair either way there is exactly the
    # flicker this is here to stop.
    if getattr(op, '_wall_dim_side_for', None) != wall_obj.name:
        op._wall_dim_side_for = wall_obj.name
        op._wall_dim_side = 0
    side = getattr(op, '_wall_dim_side', 0)
    if s_mid is not None and s_probe is not None:
        away = s_probe - s_mid
        if away.length > 1e-3:
            reading = perp.dot(away.normalized())
            if abs(reading) > 0.15 or side == 0:
                side = 1 if reading >= 0 else -1
    if side == 0:
        side = 1
    op._wall_dim_side = side
    offset_dir = perp * side

    offset_px = 20
    tick_half = 5
    dim_color = (0.0, 0.85, 1.0, 0.85)
    leader_color = (0.0, 0.85, 1.0, 0.3)

    a = s_start + offset_dir * offset_px
    b = s_end + offset_dir * offset_px
    tick_dir = Vector((-offset_dir.y, offset_dir.x))

    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    shader.bind()

    # Leader lines
    gpu.state.line_width_set(1.0)
    shader.uniform_float("color", leader_color)
    for fp, dp in [(s_start, a), (s_end, b)]:
        batch = batch_for_shader(shader, 'LINES', {"pos": [(fp.x, fp.y), (dp.x, dp.y)]})
        batch.draw(shader)

    # Dim line
    gpu.state.line_width_set(1.5)
    shader.uniform_float("color", dim_color)
    batch = batch_for_shader(shader, 'LINES', {"pos": [(a.x, a.y), (b.x, b.y)]})
    batch.draw(shader)

    # Tick marks
    for p in (a, b):
        t1 = p + tick_dir * tick_half
        t2 = p - tick_dir * tick_half
        batch = batch_for_shader(shader, 'LINES', {"pos": [(t1.x, t1.y), (t2.x, t2.y)]})
        batch.draw(shader)

    # Text label
    mid = (a + b) / 2 + offset_dir * 12
    text = units.unit_to_string(context.scene.unit_settings, length)
    _draw_dim_text(mid.x, mid.y, text, dim_color)

    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


def _draw_wall_snap_dimensions(region, wall_obj, snap_point_3d, face,
                               drawing_gap=0, gap_direction=0):
    """
    Draw left/right dimension lines along the wall face from the snap point.
    Shows the distance from the snap point to each end of the wall,
    with a visible gap for the drawing wall's thickness.
    
    Args:
        drawing_gap: Width of the drawing wall projected onto the target face (meters).
        gap_direction: Signed float indicating which direction along the target face
                       the wall body extends from the snap point.
                       > 0: gap extends in target wall's +X direction from snap point
                       < 0: gap extends in target wall's -X direction from snap point
                       == 0: gap centered on snap point (fallback when direction unknown)
    """
    from bpy_extras import view3d_utils

    wall = hb_types.GeoNodeWall(wall_obj)
    wall_length = wall.get_input('Length')
    wall_thickness = wall.get_input('Thickness')

    wm = wall_obj.matrix_world
    wall_dir = Vector((wm[0][0], wm[1][0])).normalized()
    wall_perp = Vector((wm[0][1], wm[1][1])).normalized()
    wall_origin = Vector((wm[0][3], wm[1][3]))

    face_offset = 0 if face == 'back' else wall_thickness
    face_base = wall_origin + wall_perp * face_offset

    # Snap point projected onto face line
    snap_2d_pos = Vector((snap_point_3d.x, snap_point_3d.y))
    to_snap = snap_2d_pos - face_base
    local_along = max(0, min(wall_length, to_snap.dot(wall_dir)))

    # Compute gap edges based on direction
    if gap_direction > 0:
        # Wall body extends in +along direction from snap point
        gap_left = local_along
        gap_right = min(wall_length, local_along + drawing_gap)
    elif gap_direction < 0:
        # Wall body extends in -along direction from snap point
        gap_left = max(0, local_along - drawing_gap)
        gap_right = local_along
    else:
        # Unknown direction — center the gap
        half_gap = drawing_gap / 2
        gap_left = max(0, local_along - half_gap)
        gap_right = min(wall_length, local_along + half_gap)

    left_dist = gap_left
    right_dist = wall_length - gap_right

    # 3D points on the face
    face_start_3d = Vector((*face_base, 0))
    face_end_3d = Vector((*(face_base + wall_dir * wall_length), 0))
    gap_left_3d = Vector((*(face_base + wall_dir * gap_left), 0))
    gap_right_3d = Vector((*(face_base + wall_dir * gap_right), 0))

    # Project to screen
    l2d = view3d_utils.location_3d_to_region_2d(region, region.data, face_start_3d)
    r2d = view3d_utils.location_3d_to_region_2d(region, region.data, face_end_3d)
    gl2d = view3d_utils.location_3d_to_region_2d(region, region.data, gap_left_3d)
    gr2d = view3d_utils.location_3d_to_region_2d(region, region.data, gap_right_3d)

    if not l2d or not r2d or not gl2d or not gr2d:
        return

    # Face direction in screen space
    face_vec = r2d - l2d
    if face_vec.length < 2:
        return
    face_dir_n = face_vec.normalized()

    # Offset direction: perpendicular to face, pointing away from wall body
    offset_dir = Vector((-face_dir_n.y, face_dir_n.x))
    wall_mid_3d = Vector((*(wall_origin + wall_perp * (wall_thickness / 2)), 0))
    wall_mid_2d = view3d_utils.location_3d_to_region_2d(region, region.data, wall_mid_3d)
    if wall_mid_2d:
        snap_2d = (gl2d + gr2d) / 2
        if (wall_mid_2d - snap_2d).dot(offset_dir) > 0:
            offset_dir = -offset_dir

    offset_px = 20
    tick_half = 5
    dim_color = (0.0, 0.85, 1.0, 0.85)
    leader_color = (0.0, 0.85, 1.0, 0.3)
    gap_color = (1.0, 0.6, 0.0, 0.6)

    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    tick_dir = Vector((-offset_dir.y, offset_dir.x))

    unit_settings = bpy.context.scene.unit_settings

    # Draw left and right dimension segments
    for dist, p_from, p_to in [(left_dist, gl2d, l2d), (right_dist, gr2d, r2d)]:
        if dist < 0.005:
            continue

        a = p_from + offset_dir * offset_px
        b = p_to + offset_dir * offset_px

        shader.bind()

        # Leader lines
        gpu.state.line_width_set(1.0)
        shader.uniform_float("color", leader_color)
        for fp, dp in [(p_from, a), (p_to, b)]:
            batch = batch_for_shader(shader, 'LINES', {"pos": [(fp.x, fp.y), (dp.x, dp.y)]})
            batch.draw(shader)

        # Dimension line
        gpu.state.line_width_set(1.5)
        shader.uniform_float("color", dim_color)
        batch = batch_for_shader(shader, 'LINES', {"pos": [(a.x, a.y), (b.x, b.y)]})
        batch.draw(shader)

        # Tick marks
        for p in [a, b]:
            t1 = p + tick_dir * tick_half
            t2 = p - tick_dir * tick_half
            batch = batch_for_shader(shader, 'LINES', {"pos": [(t1.x, t1.y), (t2.x, t2.y)]})
            batch.draw(shader)

        # Text label
        mid = (a + b) / 2 + offset_dir * 12
        text = units.unit_to_string(unit_settings, dist)
        _draw_dim_text(mid.x, mid.y, text, dim_color)

    # Draw gap indicator (wall thickness zone)
    if drawing_gap > 0.005:
        ga = gl2d + offset_dir * offset_px
        gb = gr2d + offset_dir * offset_px

        shader.bind()

        # Gap line (thicker, orange)
        gpu.state.line_width_set(3.0)
        shader.uniform_float("color", gap_color)
        batch = batch_for_shader(shader, 'LINES', {"pos": [(ga.x, ga.y), (gb.x, gb.y)]})
        batch.draw(shader)

        # Leader lines for gap edges
        gpu.state.line_width_set(1.0)
        shader.uniform_float("color", (1.0, 0.6, 0.0, 0.3))
        for fp, dp in [(gl2d, ga), (gr2d, gb)]:
            batch = batch_for_shader(shader, 'LINES', {"pos": [(fp.x, fp.y), (dp.x, dp.y)]})
            batch.draw(shader)

        # Gap dimension text
        gap_mid = (ga + gb) / 2 + offset_dir * 12
        gap_text = units.unit_to_string(unit_settings, drawing_gap)
        _draw_dim_text(gap_mid.x, gap_mid.y, gap_text, gap_color)

    gpu.state.line_width_set(1.0)


def _draw_snap_point(x, y, color, radius, cross_size, diamond=False):
    """Draw a snap crosshair + circle at screen position (x, y)."""
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')

    # --- Outer circle ---
    gpu.state.line_width_set(2.0)
    segments = 32
    circle_verts = []
    for i in range(segments + 1):
        a = 2 * math.pi * i / segments
        circle_verts.append((x + radius * math.cos(a), y + radius * math.sin(a)))

    shader.bind()
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": circle_verts})
    batch.draw(shader)

    # --- Crosshair ---
    cross_verts = [
        (x - cross_size, y), (x + cross_size, y),
        (x, y - cross_size), (x, y + cross_size),
    ]
    batch = batch_for_shader(shader, 'LINES', {"pos": cross_verts})
    batch.draw(shader)

    # --- Diamond indicator for surface snap ---
    if diamond:
        diamond_y = y + radius + 8
        diamond_size = 4
        diamond_verts = [
            (x, diamond_y + diamond_size),
            (x + diamond_size, diamond_y),
            (x, diamond_y - diamond_size),
            (x - diamond_size, diamond_y),
            (x, diamond_y + diamond_size),
        ]
        shader.uniform_float("color", color)
        batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": diamond_verts})
        batch.draw(shader)

    gpu.state.line_width_set(1.0)


# ---- Close-room cues ------------------------------------------------------
# Three things say "this click closes the room", all drawn only once
# closing is possible (two confirmed walls and a first wall to return
# to): a ring at the first wall's start so the target is visible before
# the cursor reaches it, and -- once the close snap engages -- a fill of
# the room the click would make plus a "Close Room" chip at the cursor.
# The green diamond and the header tag were there before and stay; they
# just were not enough on their own.

CLOSE_COLOR = (0.2, 1.0, 0.2, 0.95)
CLOSE_RING_IDLE = (0.2, 1.0, 0.2, 0.45)
CLOSE_FILL = (0.2, 1.0, 0.2, 0.12)
CLOSE_OUTLINE = (0.2, 1.0, 0.2, 0.55)
CHIP_BG = (0.13, 0.13, 0.14, 0.9)
CHIP_TEXT = (0.95, 0.95, 0.95, 1.0)


def _draw_ring(x, y, radius, color, width=1.5, fill=None):
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    segments = 40
    verts = [(x + radius * math.cos(2 * math.pi * i / segments),
              y + radius * math.sin(2 * math.pi * i / segments))
             for i in range(segments + 1)]
    shader.bind()
    if fill is not None:
        shader.uniform_float("color", fill)
        batch_for_shader(shader, 'TRI_FAN',
                         {"pos": [(x, y)] + verts}).draw(shader)
    gpu.state.line_width_set(width)
    shader.uniform_float("color", color)
    batch_for_shader(shader, 'LINE_STRIP', {"pos": verts}).draw(shader)
    gpu.state.line_width_set(1.0)


def _room_loop_points(op):
    """World XY corners of the room the current wall would close: the
    start of every confirmed wall from the first one along the chain,
    then the current wall's start. None when there are not three.

    Cached on the operator per confirmed-wall count: the chain walk
    scans every object per step, which is too dear for every redraw."""
    key = (op.confirmed_wall_count,
           op.first_wall.obj.name if op.first_wall else None)
    cache = getattr(op, '_close_loop_cache', None)
    if cache is not None and cache[0] == key:
        pts = list(cache[1])
    else:
        pts = []
        visited = set()
        wall = op.first_wall
        while wall is not None and wall.obj.name not in visited:
            if op.current_wall is not None and wall.obj == op.current_wall.obj:
                break
            visited.add(wall.obj.name)
            # matrix_world, not location: every wall after the first
            # sits where its COPY_LOCATION constraint puts it.
            loc = wall.obj.matrix_world.translation
            pts.append((loc.x, loc.y))
            wall = wall.get_connected_wall('right')
        op._close_loop_cache = (key, tuple(pts))
    if op.start_point is not None:
        sp = (op.start_point.x, op.start_point.y)
        if not pts or abs(pts[-1][0] - sp[0]) > 1e-4 \
                or abs(pts[-1][1] - sp[1]) > 1e-4:
            pts.append(sp)
    return pts if len(pts) >= 3 else None


def _draw_close_target(op, region, context):
    """The ring at the first wall's start, and -- while the close snap
    is engaged -- the fill of the room about to be closed."""
    start_2d = view3d_utils.location_3d_to_region_2d(
        region, region.data, Vector(op.first_start_point))
    if start_2d is None:
        return
    if op.close_snap_active:
        pts = _room_loop_points(op)
        if pts:
            pts_2d = []
            for x, y in pts:
                p = view3d_utils.location_3d_to_region_2d(
                    region, region.data, Vector((x, y, 0.0)))
                if p is None:
                    pts_2d = None
                    break
                pts_2d.append((p.x, p.y))
            if pts_2d:
                shader = gpu.shader.from_builtin('UNIFORM_COLOR')
                shader.bind()
                tris = tessellate_polygon([pts_2d])
                if tris:
                    shader.uniform_float("color", CLOSE_FILL)
                    batch_for_shader(
                        shader, 'TRIS', {"pos": pts_2d},
                        indices=[tuple(t) for t in tris]).draw(shader)
                gpu.state.line_width_set(1.5)
                shader.uniform_float("color", CLOSE_OUTLINE)
                batch_for_shader(shader, 'LINE_LOOP',
                                 {"pos": pts_2d}).draw(shader)
                gpu.state.line_width_set(1.0)
        _draw_ring(start_2d.x, start_2d.y, 16, CLOSE_COLOR, 2.0,
                   fill=(0.2, 1.0, 0.2, 0.30))
    else:
        _draw_ring(start_2d.x, start_2d.y, 11, CLOSE_RING_IDLE, 1.5)


def _draw_close_chip(context, x, y):
    """A "Close Room" chip to the right of the snap indicator."""
    _draw_chip(context, x, y, "Close Room", CLOSE_COLOR)


# What a first click on a snapped wall will do, said beside the indicator
# so it is plain before clicking: a free end carries the run on, a corner
# (an end another wall already meets), a start or a face starts a new
# wall there.
START_CHIPS = {
    'end': "Continue Drawing",
    'corner': "Start at Corner",
    'start': "Start at Wall End",
    'surface': "Start on Wall",
}

JOIN_EPS = 0.001        # metres: ends this close are the same corner


def walls_meeting_at(wall_obj, point, ignore=()):
    """The other walls on wall_obj's level with an end at `point`."""
    out = []
    for obj in wall_obj.users_scene[0].objects if wall_obj.users_scene else ():
        if obj is wall_obj or obj in ignore or 'IS_WALL_BP' not in obj:
            continue
        if obj.get('WALL_TYPE') in hb_wall_graph.MODULE_WALL_TYPES or not hb_house.same_level(obj, wall_obj):
            continue
        try:
            a, b = get_wall_endpoints(obj)
        except Exception:
            continue
        if (a - point).length < JOIN_EPS or (b - point).length < JOIN_EPS:
            out.append(obj)
    return out


def wall_end_joined(wall_obj, which, ignore=()):
    """Whether another wall on the same level has an end at this wall's
    'start' or 'end' - a corner, not a free end. `ignore` leaves out the
    wall Draw Walls is drawing, which waits hidden at the cursor and so
    sits on whatever end the cursor is on."""
    start, end = get_wall_endpoints(wall_obj)
    point = start if which == 'start' else end
    return bool(walls_meeting_at(wall_obj, point, ignore))


def _drawn(op):
    """The wall Draw Walls is drawing, as a tuple to ignore."""
    current = getattr(op, 'current_wall', None)
    return (current.obj,) if current is not None else ()


def start_chip_text(op):
    """The chip for a first click, or None when it is not on a wall."""
    if op.has_start_point or not op.snap_wall:
        return None
    if op.snap_endpoint:
        if wall_end_joined(op.snap_wall, op.snap_endpoint, _drawn(op)):
            return START_CHIPS['corner']
        return START_CHIPS.get(op.snap_endpoint)
    if op.snap_surface:
        return START_CHIPS['surface']
    return None


def _draw_chip(context, x, y, text, edge):
    """A labelled chip to the right of the snap indicator."""
    try:
        s = context.preferences.system.ui_scale
    except AttributeError:
        s = 1.0
    blf.size(0, 12 * s)
    tw, th = blf.dimensions(0, text)
    pad_x, pad_y = 6 * s, 4 * s
    w, h = tw + 2 * pad_x, th + 2 * pad_y
    bx = x + 22 * s
    by = y - h / 2.0
    verts = ((bx, by), (bx + w, by), (bx + w, by + h), (bx, by + h))
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float("color", CHIP_BG)
    batch_for_shader(shader, 'TRI_FAN', {"pos": verts}).draw(shader)
    gpu.state.line_width_set(1.5)
    shader.uniform_float("color", edge)
    batch_for_shader(shader, 'LINE_LOOP', {"pos": verts}).draw(shader)
    gpu.state.line_width_set(1.0)
    blf.color(0, *CHIP_TEXT)
    blf.position(0, bx + pad_x, by + pad_y, 0)
    blf.draw(0, text)


def _draw_track_indicators(op, region, context):
    """Draw pinned track points and the active track lines."""
    rv3d = region.data
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')

    tp_color = (1.0, 0.55, 0.0, 0.95)        # orange for acquired track points
    tp_line_color = (1.0, 0.55, 0.0, 0.7)    # dashed tracking line
    hover_color = (1.0, 0.55, 0.0, 0.55)     # pending hover

    # Draw acquired track points as orange "+" markers
    for tp in op.track_points:
        scr = view3d_utils.location_3d_to_region_2d(region, rv3d, tp)
        if scr is None:
            continue
        size = 7
        verts = [
            (scr.x - size, scr.y), (scr.x + size, scr.y),
            (scr.x, scr.y - size), (scr.x, scr.y + size),
        ]
        gpu.state.line_width_set(2.0)
        shader.bind()
        shader.uniform_float("color", tp_color)
        batch = batch_for_shader(shader, 'LINES', {"pos": verts})
        batch.draw(shader)
        # Small square outline around the + so it reads as distinct from snap crosshairs
        s = 9
        sq = [
            (scr.x - s, scr.y - s), (scr.x + s, scr.y - s),
            (scr.x + s, scr.y + s), (scr.x - s, scr.y + s),
            (scr.x - s, scr.y - s),
        ]
        batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": sq})
        batch.draw(shader)

    # Draw dashed lines for active track axes (axis-aligned, fixed in world space)
    if op._active_track_lines:
        gpu.state.line_width_set(1.5)
        for tp, axis in op._active_track_lines:
            # A small ring on the corner the line runs from: with every
            # corner tracked, it says which one the cursor lined up with.
            scr = view3d_utils.location_3d_to_region_2d(region, rv3d, tp)
            if scr is not None:
                ring = [(scr.x + 5 * math.cos(a), scr.y + 5 * math.sin(a))
                        for a in (2 * math.pi * i / 16 for i in range(17))]
                shader.bind()
                shader.uniform_float("color", tp_color)
                batch_for_shader(shader, 'LINE_STRIP', {"pos": ring}).draw(shader)
            # Build two world points far apart along the relevant world axis
            # axis 'x' = vertical line of constant world X (varies in Y)
            # axis 'y' = horizontal line of constant world Y (varies in X)
            extent = 1000.0  # meters - far enough to cover any view
            if axis == 'x':
                wp1 = Vector((tp.x, tp.y - extent, tp.z))
                wp2 = Vector((tp.x, tp.y + extent, tp.z))
            else:
                wp1 = Vector((tp.x - extent, tp.y, tp.z))
                wp2 = Vector((tp.x + extent, tp.y, tp.z))
            sp1 = view3d_utils.location_3d_to_region_2d(region, rv3d, wp1)
            sp2 = view3d_utils.location_3d_to_region_2d(region, rv3d, wp2)
            if sp1 is None or sp2 is None:
                continue
            p1 = Vector((sp1.x, sp1.y))
            p2 = Vector((sp2.x, sp2.y))
            direction = p2 - p1
            if direction.length < 1:
                continue
            direction.normalize()
            total = (p2 - p1).length
            # Build dashed segments along the projected line
            dash = 8
            gap = 5
            step = dash + gap
            verts = []
            d = 0.0
            while d < total:
                a = p1 + direction * d
                b = p1 + direction * min(d + dash, total)
                verts.append((a.x, a.y))
                verts.append((b.x, b.y))
                d += step
            shader.bind()
            shader.uniform_float("color", tp_line_color)
            batch = batch_for_shader(shader, 'LINES', {"pos": verts})
            batch.draw(shader)

    gpu.state.line_width_set(1.0)


def draw_wall_snap_indicator(op, context):
    """GPU draw callback: renders snap indicators during wall drawing."""
    region = op.region
    if region is None:
        return

    from bpy_extras import view3d_utils

    gpu.state.blend_set('ALPHA')

    if not op.has_start_point:
        # --- Phase 1: Before first point, show indicator at cursor ---
        if op.snap_wall and (op.snap_endpoint or op.snap_surface):
            # Snap active — draw indicator at the snap location
            snap_pos = op.snap_location if op.snap_location else op.hit_location
            if snap_pos is None:
                gpu.state.blend_set('NONE')
                return
            loc_2d = view3d_utils.location_3d_to_region_2d(
                region, region.data, Vector(snap_pos))
            if loc_2d is None:
                gpu.state.blend_set('NONE')
                return
            color = (0.0, 1.0, 0.4, 0.9)
            _draw_snap_point(loc_2d.x, loc_2d.y, color, 12, 8,
                             diamond=bool(op.snap_surface))
            chip = start_chip_text(op)
            if chip:
                _draw_chip(context, loc_2d.x, loc_2d.y, chip, color)
            # Draw left/right dimensions along the target wall face
            if op.snap_surface and op.snap_location:
                # Gap = drawing wall thickness
                # Direction based on which face: back face means the
                # wall body (thickness) extends in the target wall's
                # +Y direction, which projects as +X along the face.
                # Front face is the opposite.
                draw_thickness = context.scene.home_builder.wall_thickness
                p1_gap_dir = 1.0 if op.snap_surface == 'back' else -1.0
                _draw_wall_snap_dimensions(
                    region, op.snap_wall,
                    Vector(op.snap_location), op.snap_surface,
                    drawing_gap=draw_thickness, gap_direction=p1_gap_dir)
        else:
            # No snap — draw indicator at cursor position directly.
            # Using mouse_pos avoids the XY jump that occurs when the
            # raycast alternates between hitting the wall top face and
            # the floor in a slightly tilted plan view.
            if op.mouse_pos:
                _draw_snap_point(op.mouse_pos.x, op.mouse_pos.y,
                                 (1.0, 1.0, 1.0, 0.7), 8, 6)

    else:
        # --- Phase 2: During drawing, show indicator at wall endpoint ---
        if op.current_wall is None or op.start_point is None:
            gpu.state.blend_set('NONE')
            return

        wall_length = op.current_wall.get_input('Length')
        angle = op.current_wall.obj.rotation_euler.z
        end_3d = Vector((
            op.start_point.x + math.cos(angle) * wall_length,
            op.start_point.y + math.sin(angle) * wall_length,
            0,
        ))

        end_2d = view3d_utils.location_3d_to_region_2d(
            region, region.data, end_3d)
        if end_2d is None:
            gpu.state.blend_set('NONE')
            return

        # The close-room target: a ring at the first wall's start once
        # closing is possible, the room fill once the snap engages.
        if (op.first_start_point is not None
                and op.confirmed_wall_count >= 2
                and op.first_wall is not None):
            _draw_close_target(op, region, context)

        if op.close_snap_active:
            # Closing the room - bright green diamond at the start point
            _draw_snap_point(end_2d.x, end_2d.y, CLOSE_COLOR, 14, 9,
                             diamond=True)
            _draw_close_chip(context, end_2d.x, end_2d.y)
        elif op.end_snap_wall:
            color = (0.0, 1.0, 0.4, 0.9)
            _draw_snap_point(end_2d.x, end_2d.y, color, 12, 8, diamond=True)
            # Draw left/right dimensions along the target wall face
            # Compute gap: drawing wall thickness projected onto target face
            draw_thickness = op.current_wall.get_input('Thickness')
            draw_angle = op.current_wall.obj.rotation_euler.z
            draw_perp = Vector((-math.sin(draw_angle), math.cos(draw_angle)))
            tw = op.end_snap_wall.matrix_world
            target_dir = Vector((tw[0][0], tw[1][0])).normalized()
            proj = draw_perp.dot(target_dir)
            gap = abs(proj) * draw_thickness
            gap_dir = 1.0 if proj > 0 else (-1.0 if proj < 0 else 0)
            _draw_wall_snap_dimensions(
                region, op.end_snap_wall, end_3d, op.end_snap_face,
                drawing_gap=gap, gap_direction=gap_dir)
        else:
            _draw_snap_point(end_2d.x, end_2d.y, (1.0, 1.0, 1.0, 0.7), 8, 6)

    # Track indicators (acquired points, hover candidate, active axis lines)
    _draw_track_indicators(op, region, context)

    gpu.state.blend_set('NONE')

class home_builder_walls_OT_draw_walls(bpy.types.Operator, hb_placement.PlacementMixin):
    bl_idname = "home_builder_walls.draw_walls"
    bl_label = "Draw Walls"
    bl_description = "Enter Draw Walls Mode. Click to place points, type for exact length, Escape to cancel"
    bl_options = {'UNDO'}

    # Wall-specific state
    current_wall = None
    previous_wall = None
    start_point: Vector = None
    dim = None
    
    # Track if we've placed the first point
    has_start_point: bool = False

    # Continuous drawing: right-click / Escape ends the current run of walls
    # and starts another instead of leaving the tool
    continuous: bool = False
    # Walls dropped since the tool started, across every run
    walls_committed: int = 0
    # The wall objects of the run being drawn, in order
    run_walls = ()

    # Tracking-distance typing state: set at typing-start when the cursor is
    # snapped to a single tracking axis, used to interpret the typed value as
    # a distance from that track point along that axis.
    _track_type_anchor = None       # Vector: the tracking point to measure from
    _track_type_direction = None    # Vector: unit +/-X or +/-Y
    # (anchor, direction, distance) of a first point placed by a typed
    # tracking distance, kept until that wall is confirmed: the distance
    # is to the wall's face, and which face meets the anchor is only
    # known once the wall is pointed somewhere (see _place_tracked_start).
    _track_first = None
    
    # Free rotation mode (Alt toggles, snaps to 15° increments)
    free_rotation: bool = False

    # Curved walls: A makes the next wall an arc. Its end is placed as for
    # a straight wall; then, while `bowing`, the arc follows the cursor
    # (through it) until a click drops it or a typed bow sets it.
    arc_next: bool = False
    bowing: bool = False
    _bow_sign: float = 1.0
    
    # Endpoint snapping state
    snap_wall = None  # Wall we're snapping to
    snap_endpoint = None  # 'start' or 'end'
    snap_surface = None  # 'front' or 'back' for surface snapping
    snap_location = None  # Snap location for surface snapping
    highlighted_wall = None  # Currently highlighted wall object

    def get_default_typing_target(self):
        """When user starts typing, they're entering wall length."""
        return hb_placement.TypingTarget.LENGTH

    def _compute_track_type_target(self):
        """Determine the tracking anchor + measurement direction when typing
        begins during first-point placement. Returns (anchor, direction) or None.

        Only engages when exactly one track axis is currently snapped (a single
        horizontal or vertical inference line). If two axes are snapped, the
        cursor is already pinpointed at the intersection and typed distance
        would be ambiguous.
        """
        if self.has_start_point:
            return None
        if not self.hit_location:
            return None
        # Surface-snap case: the cursor is sliding along an existing wall
        # FACE, but the axis tracking lines run through the corner on the
        # wall's ORIGIN line - parallel to the face, offset by the wall
        # thickness - so they never engage and the typed distance was
        # silently discarded. Measure along the snapped wall instead:
        # anchor = the nearest acquired track point projected onto the
        # face line, direction = the wall axis toward the cursor. Also
        # covers non-axis-aligned walls, which the X/Y line logic never
        # handled.
        if (self.snap_wall is not None and self.snap_surface
                and self.snap_location is not None):
            hit = Vector(self.hit_location)
            hit.z = 0.0
            rot_z = self.snap_wall.matrix_world.to_euler().z
            wall_dir = Vector((math.cos(rot_z), math.sin(rot_z), 0.0))
            snap_loc = Vector(self.snap_location)
            snap_loc.z = 0.0
            # A pinned point if there is one, else the snapped wall's
            # own ends: tracking is automatic, so nothing need be pinned.
            anchors = self.track_points or [
                Vector((p.x, p.y, 0.0)) for p in get_wall_endpoints(self.snap_wall)]
            tp2 = min(
                anchors,
                key=lambda t: (Vector((t.x, t.y, 0.0)) - hit).length)
            tp3 = Vector((tp2.x, tp2.y, 0.0))
            anchor = snap_loc + wall_dir * wall_dir.dot(tp3 - snap_loc)
            along = wall_dir.dot(hit - anchor)
            if abs(along) < 1e-9:
                # Cursor dead on the corner: direction is ambiguous,
                # slide along the wall first to pick a side.
                return None
            direction = wall_dir if along > 0.0 else -wall_dir
            return anchor, direction
        if not self._active_track_lines or len(self._active_track_lines) != 1:
            return None
        tp, axis = self._active_track_lines[0]
        hit = Vector(self.hit_location)
        anchor = Vector((tp.x, tp.y, 0))
        if axis == 'y':
            # Snapped to horizontal line y=tp.y; free axis is X
            sign = 1.0 if hit.x >= tp.x else -1.0
            direction = Vector((sign, 0.0, 0.0))
        else:  # axis == 'x'
            # Snapped to vertical line x=tp.x; free axis is Y
            sign = 1.0 if hit.y >= tp.y else -1.0
            direction = Vector((0.0, sign, 0.0))
        return anchor, direction

    def handle_typing_event(self, event):
        """Override: capture the tracking-distance target when typing starts
        during first-point placement, so on_typed_value_changed / apply_typed_value
        can place the first point at anchor + distance * direction.

        NOTE: PlacementMixin.handle_typing_event calls on_typed_value_changed()
        internally during the PLACING->TYPING transition, so we MUST capture
        the target BEFORE calling super() or on_typed_value_changed will see
        a stale (None) target and fall through to the length-setting branch.
        """
        will_start = (self.placement_state == hb_placement.PlacementState.PLACING
                      and event.type in hb_placement.NUMBER_KEYS
                      and event.value == 'PRESS')
        if will_start:
            target = self._compute_track_type_target()
            if target is not None:
                self._track_type_anchor, self._track_type_direction = target
            else:
                self._track_type_anchor = None
                self._track_type_direction = None
        return super().handle_typing_event(event)

    def stop_typing(self):
        """Override: also clear the tracking-distance target."""
        super().stop_typing()
        self._track_type_anchor = None
        self._track_type_direction = None

    def find_nearby_wall_endpoint(self, context, threshold=0.15):
        """
        Find if mouse is near any existing wall endpoint.
        
        Args:
            context: Blender context
            threshold: Distance threshold in meters
            
        Returns:
            Tuple of (wall_obj, endpoint_type, endpoint_location) or (None, None, None)
            endpoint_type is 'start' or 'end'
        """
        if not self.hit_location:
            return None, None, None
        
        mouse_loc = Vector((self.hit_location[0], self.hit_location[1], 0))
        
        best_wall = None
        best_endpoint = None
        best_location = None
        best_distance = threshold
        
        for obj in context.view_layer.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            # Skip the current wall being drawn
            if self.current_wall and obj == self.current_wall.obj:
                continue
            # Skip the previously drawn wall
            if self.previous_wall and obj == self.previous_wall.obj:
                continue
            
            # Get wall endpoints
            start, end = get_wall_endpoints(obj)
            start_3d = Vector((start.x, start.y, 0))
            end_3d = Vector((end.x, end.y, 0))

            # A cursor right on an end's outside corner is reaching for
            # that corner: leave the end to the face snap, which can land
            # exactly on it. Anywhere else near the end it connects, so a
            # wall started at an end stays joined to it.
            corner_d = {}
            for end_name, face, pt in wall_plan_corners(obj):
                if face == 'front':
                    d = (mouse_loc.to_2d() - pt).length
                    if d < CORNER_PICK_RADIUS:
                        corner_d[end_name] = d

            # Check start point
            dist_start = (mouse_loc - start_3d).length
            if dist_start >= corner_d.get('start', float('inf')):
                dist_start = float('inf')
            if dist_start < best_distance:
                best_distance = dist_start
                best_wall = obj
                best_endpoint = 'start'
                best_location = start_3d
            
            # Check end point
            dist_end = (mouse_loc - end_3d).length
            if dist_end >= corner_d.get('end', float('inf')):
                dist_end = float('inf')
            if dist_end < best_distance:
                best_distance = dist_end
                best_wall = obj
                best_endpoint = 'end'
                best_location = end_3d
        
        return best_wall, best_endpoint, best_location

    def highlight_wall(self, wall_obj, highlight=True):
        """Highlight or unhighlight a wall."""
        if wall_obj is None:
            return
        
        # Check if object is still valid and in the view layer
        try:
            if wall_obj.name not in bpy.context.view_layer.objects:
                return
        except ReferenceError:
            return
        
        if highlight:
            # Store original color and set highlight color
            if 'original_color' not in wall_obj:
                wall_obj['original_color'] = list(wall_obj.color)
            wall_obj.color = (0.0, 1.0, 0.5, 1.0)  # Green highlight
            wall_obj.select_set(True)
        else:
            # Restore original color
            if 'original_color' in wall_obj:
                wall_obj.color = wall_obj['original_color']
                del wall_obj['original_color']
            wall_obj.select_set(False)

    def clear_wall_highlight(self):
        """Clear any highlighted wall."""
        if self.highlighted_wall:
            try:
                # Check if object is still valid before trying to unhighlight
                if self.highlighted_wall.name in bpy.context.view_layer.objects:
                    self.highlight_wall(self.highlighted_wall, highlight=False)
            except ReferenceError:
                pass
            self.highlighted_wall = None
        self.snap_wall = None
        self.snap_endpoint = None
        self.snap_surface = None
        self.snap_location = None

    def is_top_view(self, context):
        """Check if we're looking from above (top-ish view)."""
        view_matrix = context.region_data.view_matrix
        # Get the view direction (negative Z of view matrix = looking direction)
        view_dir = Vector((view_matrix[2][0], view_matrix[2][1], view_matrix[2][2]))
        # If view direction is mostly vertical (looking down), we're in top view
        # Check if the Z component dominates
        return abs(view_dir.z) > 0.7

    def find_wall_surface_snap_2d(self, context, threshold=0.15):
        """
        2D proximity-based wall surface detection for top view.
        Uses local-space projection with hysteresis to prevent face flicker.

        Instead of relying on hit_location (which comes from a raycast and
        shifts with view tilt depending on whether it hit the wall top face
        or the floor), we project the mouse cursor directly onto z=0 using
        the view ray.  This gives a stable, consistent XY every frame.

        Wall origin is at back face (local Y=0), front face is at Y=thickness.

        Returns:
            Tuple of (wall_obj, snap_location, face) or (None, None, None)
        """
        # Project cursor onto z=0 for a stable 2D position regardless
        # of what the raycast happened to hit (wall top vs floor).
        origin = view3d_utils.region_2d_to_origin_3d(
            self.region, self.region.data, self.mouse_pos)
        direction = view3d_utils.region_2d_to_vector_3d(
            self.region, self.region.data, self.mouse_pos)
        level = hb_house.active_level(context)
        plane_z = level.elevation if level is not None else 0.0
        co = intersect_line_plane(
            origin, origin + direction, Vector((0, 0, plane_z)), Vector((0, 0, 1)))
        if co is None:
            return None, None, None

        mouse_2d = Vector((co.x, co.y))

        best_wall = None
        best_location = None
        best_face = None
        best_distance = threshold

        for obj in context.view_layer.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            if self.current_wall and obj == self.current_wall.obj:
                continue
            if self.previous_wall and obj == self.previous_wall.obj:
                continue

            wall = hb_types.GeoNodeWall(obj)
            # Skip walls whose geo node modifier has been applied/removed -
            # they are no longer parametric and cannot report Length/Thickness.
            if not wall.has_modifier():
                continue
            wall_length = wall.get_input('Length')
            wall_thickness = wall.get_input('Thickness')
            extents = wall_face_extents(obj) or {
                'back': (0.0, wall_length), 'front': (0.0, wall_length)}

            world_matrix = obj.matrix_world

            # Wall axes in world space
            wall_dir = Vector((world_matrix[0][0], world_matrix[1][0])).normalized()
            wall_perp = Vector((world_matrix[0][1], world_matrix[1][1])).normalized()
            wall_origin = Vector((world_matrix[0][3], world_matrix[1][3]))

            # Project mouse into wall's local 2D space
            to_mouse = mouse_2d - wall_origin
            local_along = to_mouse.dot(wall_dir)
            local_perp = to_mouse.dot(wall_perp)

            # Check if cursor is alongside the wall (with threshold margin)
            span_lo = min(extents['back'][0], extents['front'][0])
            span_hi = max(extents['back'][1], extents['front'][1])
            if local_along < span_lo - threshold or local_along > span_hi + threshold:
                continue

            # Determine perpendicular distance to each face
            dist_to_back = abs(local_perp)
            dist_to_front = abs(local_perp - wall_thickness)

            # Hysteresis: if we were already snapped to a face on this wall,
            # keep the current face unless cursor clearly crosses to the
            # other side.  Applied even when the cursor is just outside the
            # wall boundary so that thin-wall edge jitter doesn't reset it.
            inside_wall = 0 <= local_perp <= wall_thickness

            if (self._last_surface_wall == obj
                    and self._last_surface_face is not None):
                if local_perp < 0:
                    face = 'back'
                elif local_perp > wall_thickness:
                    face = 'front'
                elif self._last_surface_face == 'back':
                    if local_perp > wall_thickness * 0.7:
                        face = 'front'
                    else:
                        face = 'back'
                else:
                    if local_perp < wall_thickness * 0.3:
                        face = 'back'
                    else:
                        face = 'front'
            else:
                # No hysteresis — pick nearest face
                if dist_to_back <= dist_to_front:
                    face = 'back'
                else:
                    face = 'front'

            face_offset = 0 if face == 'back' else wall_thickness
            perp_dist = dist_to_back if face == 'back' else dist_to_front

            # Skip if too far from the nearest face
            if perp_dist > threshold:
                if not inside_wall:
                    continue
                # Inside the wall — perp_dist to chosen face may exceed threshold
                # but we still want to snap
                perp_dist = min(dist_to_back, dist_to_front)

            # Snap point: clamp along-position to the face as built - a
            # mitered corner's outside face runs past the drawn length, and
            # its end is the outside corner - then project onto the face
            face_lo, face_hi = extents[face]
            clamped_along = max(face_lo, min(face_hi, local_along))
            snap_world = wall_origin + wall_dir * clamped_along + wall_perp * face_offset

            if perp_dist < best_distance:
                best_distance = perp_dist
                best_wall = obj
                best_location = Vector((snap_world.x, snap_world.y, 0))
                best_face = face

        # Update hysteresis state only when a wall is found.
        # Keeping stale state on a missed frame prevents a single bad
        # raycast from resetting face memory.
        if best_wall is not None:
            self._last_surface_wall = best_wall
            self._last_surface_face = best_face

        return best_wall, best_location, best_face


    def find_wall_surface_snap(self, context):
        """
        Find if mouse is over/near a wall surface.
        Uses raycast in perspective/side views, 2D proximity in top view.
        
        Returns:
            Tuple of (wall_obj, snap_location, face) or (None, None, None)
            face is 'front' or 'back'
        """
        # In top view, use 2D proximity detection
        if self.is_top_view(context):
            return self.find_wall_surface_snap_2d(context)
        
        # Otherwise use raycast-based detection
        if not self.hit_object or not self.hit_location:
            return None, None, None
        
        # Check if we hit a wall (could be the wall itself or a child)
        wall_obj = None
        check_obj = self.hit_object
        while check_obj:
            if 'IS_WALL_BP' in check_obj:
                wall_obj = check_obj
                break
            check_obj = check_obj.parent
        
        if not wall_obj or not hb_house.on_active_level(wall_obj, context):
            return None, None, None
        
        # Skip the current wall being drawn
        if self.current_wall and wall_obj == self.current_wall.obj:
            return None, None, None
        # Skip the previously drawn wall
        if self.previous_wall and wall_obj == self.previous_wall.obj:
            return None, None, None
        
        wall = hb_types.GeoNodeWall(wall_obj)
        # The wall may have had its geo node modifier applied (baked to mesh).
        # Without the modifier we can't query Length/Thickness, so bail out
        # and let the caller treat it as a non-snap target.
        if not wall.has_modifier():
            return None, None, None
        wall_length = wall.get_input('Length')
        wall_thickness = wall.get_input('Thickness')
        
        # Transform hit position to wall's local space
        world_matrix = wall_obj.matrix_world
        local_matrix = world_matrix.inverted()
        local_hit = local_matrix @ Vector((self.hit_location[0], self.hit_location[1], self.hit_location[2]))
        
        # Determine which face based on local Y
        if local_hit.y >= 0:
            face = 'front'
        else:
            face = 'back'

        # Clamp X to that face as built (a mitered outside face runs past
        # the drawn length)
        extents = wall_face_extents(wall_obj)
        face_lo, face_hi = extents[face] if extents else (0.0, wall_length)
        snap_x = max(face_lo, min(face_hi, local_hit.x))

        # Keep the Y from the hit (it's on the surface), set Z to 0
        local_snap = Vector((snap_x, local_hit.y, 0))
        world_snap = world_matrix @ local_snap
        
        return wall_obj, Vector((world_snap.x, world_snap.y, 0)), face


    def find_end_wall_snap(self, context, threshold=0.15):
        """
        Check if the current wall's endpoint is near or would cross an existing wall face.
        Snaps the wall length so it ends cleanly at the front or back face.
        
        When the wall would pass through both faces of an existing wall,
        snaps to the FIRST face hit (smallest t) so the wall stops at the
        near side rather than punching through.

        Returns:
            (snap_length, wall_obj, face) or (None, None, None)
        """
        if not self.current_wall or not self.has_start_point:
            return None, None, None

        wall_length = self.current_wall.get_input('Length')
        if wall_length < 0.01:
            return None, None, None

        angle = self.current_wall.obj.rotation_euler.z
        wd = Vector((math.cos(angle), math.sin(angle)))
        wp = Vector((self.start_point.x, self.start_point.y))

        best_t = None
        best_wall = None
        best_face = None
        best_score = float('inf')

        for obj in context.view_layer.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            if obj == self.current_wall.obj:
                continue
            if self.previous_wall and obj == self.previous_wall.obj:
                continue
            if obj in getattr(self, '_start_walls', ()):
                continue

            ew = hb_types.GeoNodeWall(obj)
            if not ew.has_modifier():
                continue
            el = ew.get_input('Length')
            et = ew.get_input('Thickness')

            wm = obj.matrix_world
            ed = Vector((wm[0][0], wm[1][0])).normalized()
            ep = Vector((wm[0][1], wm[1][1])).normalized()
            eo = Vector((wm[0][3], wm[1][3]))

            # Collect valid face hits for this wall, then pick the best
            wall_hits = []

            for face, offset in [('back', 0), ('front', et)]:
                fs = eo + ep * offset
                fd = ed

                denom = wd.x * fd.y - wd.y * fd.x

                if abs(denom) < 1e-10:
                    # Parallel - check endpoint proximity to face line
                    end_pt = wp + wd * wall_length
                    to_end = end_pt - fs
                    s = to_end.dot(fd)
                    if 0 <= s <= el:
                        closest = fs + fd * s
                        dist = (end_pt - closest).length
                        if dist < threshold:
                            snap_t = (closest - wp).dot(wd)
                            if snap_t > 0.01:
                                wall_hits.append((snap_t, face, dist))
                    continue

                diff = fs - wp
                t = (diff.x * fd.y - diff.y * fd.x) / denom
                s = (diff.x * wd.y - diff.y * wd.x) / denom

                if t < 0.01:
                    continue
                if s < -0.01 or s > el + 0.01:
                    continue

                dist_to_end = abs(t - wall_length)

                if dist_to_end < threshold or t < wall_length:
                    wall_hits.append((t, face, dist_to_end))

            if not wall_hits:
                continue

            # Pick the first face the wall would hit (smallest t)
            wall_hits.sort(key=lambda h: h[0])
            hit_t, hit_face, hit_dist = wall_hits[0]

            # Score across all walls: prefer closest to current endpoint,
            # but strongly prefer any crossing (t < wall_length)
            if hit_t < wall_length:
                score = -1000 + hit_t  # Crossings always win, prefer earliest
            else:
                score = hit_dist

            if score < best_score:
                best_score = score
                best_t = hit_t
                best_wall = obj
                best_face = hit_face

        return best_t, best_wall, best_face

    def find_chain_start(self, wall_obj):
        """Trace back through wall chain to find the first wall and count walls.
        
        Returns:
            Tuple of (first_wall_obj, wall_count) or (None, 0)
        """
        visited = set()
        current = hb_types.GeoNodeWall(wall_obj)
        count = 1
        
        while True:
            visited.add(current.obj.name)
            left_wall = current.get_connected_wall('left')
            if left_wall and left_wall.obj.name not in visited:
                current = left_wall
                count += 1
            else:
                break
        
        return current, count

    def connect_to_existing_wall(self, wall_obj, endpoint):
        """
        Connect current wall to an existing wall's endpoint and set up for continued drawing.
        
        Args:
            wall_obj: The existing wall to connect to
            endpoint: 'start' or 'end' - which endpoint to connect to
        """
        existing_wall = hb_types.GeoNodeWall(wall_obj)
        
        # Get the endpoint location
        start, end = get_wall_endpoints(wall_obj)
        
        # An end another wall already meets is a corner: the new wall
        # starts there on its own (an interior wall off an inside corner)
        # rather than taking the corner's link to the wall round it.
        self._start_walls = ()
        if endpoint == 'end' and not wall_end_joined(wall_obj, 'end', _drawn(self)):
            # Connect to end of existing wall - our wall starts there
            connect_location = Vector((end.x, end.y, 0))
            # Set previous_wall so our wall connects properly
            self.previous_wall = existing_wall
            # Use constraint to connect
            self.current_wall.connect_to_wall(existing_wall)
            
            # Trace chain to find first wall for room closing
            first_wall_geonode, chain_count = self.find_chain_start(wall_obj)
            if chain_count >= 2:
                self.first_wall = first_wall_geonode
                self.confirmed_wall_count = chain_count
                # Seed first_start_point from the first wall's actual origin so
                # close-on-click works the same as the C key after a continue.
                fl = first_wall_geonode.obj.location
                self.first_start_point = Vector((fl.x, fl.y, 0))
        else:
            # A wall's start, or a corner: begin at that point, unjoined.
            # The walls meeting there are what it starts from, so its far
            # end does not snap back onto them (a continued wall skips the
            # wall it continues the same way).
            point = end if endpoint == 'end' else start
            connect_location = Vector((point.x, point.y, 0))
            self.current_wall.obj.location = connect_location
            self._start_walls = tuple([wall_obj] + walls_meeting_at(
                wall_obj, point, _drawn(self)))
        
        self.start_point = connect_location
        self.has_start_point = True

    def _set_bow(self, bow):
        chord = self.current_wall.get_input('Length')
        self.current_wall.set_input(hb_types.WALL_ARC_INPUT, arc_from_bow(chord, bow))
        self.current_wall.obj.update_tag()

    def _bow_from_mouse(self):
        """Bend the wall in hand so its arc runs through the cursor."""
        if not self.hit_location or self.current_wall is None:
            return
        chord = self.current_wall.get_input('Length')
        if chord < 1e-6:
            return
        local = self.current_wall.obj.matrix_world.inverted() @ Vector(self.hit_location)
        px = min(max(local.x, 0.02 * chord), 0.98 * chord)
        py = local.y
        if abs(py) < 1e-4:
            self._set_bow(0.0)
            return
        # Circle through both ends and the cursor: centre (chord/2, k)
        k = (px * px - px * chord + py * py) / (2.0 * py)
        r = math.hypot(chord / 2.0, k)
        bow = (r - k) if py < 0 else -(r + k)
        self._bow_sign = 1.0 if bow >= 0 else -1.0
        self._set_bow(bow)

    def on_typed_value_changed(self):
        """Update dimension display as user types."""
        if self.bowing:
            parsed = self.parse_typed_distance() if self.typed_value else None
            if parsed is not None:
                self._set_bow(self._bow_sign * abs(parsed))
            self.update_header(bpy.context)
            return
        # First-point placement via tracking anchor + typed distance:
        # preview the first-point location by moving the hidden wall origin.
        if (not self.has_start_point
                and self._track_type_anchor is not None
                and self._track_type_direction is not None):
            if self.typed_value:
                parsed = self.parse_typed_distance()
                if parsed is not None and self.current_wall:
                    candidate = self._track_type_anchor + self._track_type_direction * parsed
                    self.current_wall.obj.location = candidate
            self.update_header(bpy.context)
            return
        # Before first point placement without a tracking target: typing has
        # nothing meaningful to affect. Just show the buffered value in the
        # header and skip length-setting to avoid affecting the hidden wall.
        if not self.has_start_point:
            self.update_header(bpy.context)
            return
        # Existing length-typing behavior (only once a wall is being drawn)
        if self.typed_value:
            parsed = self.parse_typed_distance()
            if parsed is not None and self.current_wall:
                self.current_wall.set_input('Length', parsed)
                self.update_dimension(bpy.context)
        self.update_header(bpy.context)

    def apply_typed_value(self):
        """Apply typed length and advance to next wall."""
        if self.bowing:
            parsed = self.parse_typed_distance()
            if parsed is not None:
                self._set_bow(self._bow_sign * abs(parsed))
                self.confirm_current_wall()
            self.stop_typing()
            return
        # First-point placement via tracking anchor + typed distance:
        # place the first point and transition to wall-drawing mode.
        if (not self.has_start_point
                and self._track_type_anchor is not None
                and self._track_type_direction is not None):
            parsed = self.parse_typed_distance()
            if parsed is not None and self.current_wall:
                candidate = self._track_type_anchor + self._track_type_direction * parsed
                self.start_point = Vector((candidate.x, candidate.y, 0))
                self.current_wall.obj.location = self.start_point
                self.has_start_point = True
                self._track_first = (
                    Vector((self._track_type_anchor.x,
                            self._track_type_anchor.y, 0.0)),
                    self._track_type_direction.copy(), parsed)
                self._show_wall_objects()
                if self.highlighted_wall:
                    self.clear_wall_highlight()
            self.stop_typing()
            return
        # Before first point placement with no tracking target: typed value
        # has no valid target, so just discard it without confirming anything.
        # (confirm_current_wall() assumes start_point is set; calling it here
        # would crash on the first_start_point assignment.)
        if not self.has_start_point:
            self.stop_typing()
            return
        # Existing length-application behavior (only once a wall is being drawn)
        parsed = self.parse_typed_distance()
        if parsed is not None and self.current_wall:
            self.current_wall.set_input('Length', parsed)
            self.update_dimension(bpy.context)
            commit_error = self._wall_commit_error()
            if commit_error:
                self.report({'WARNING'}, commit_error)
            else:
                self.confirm_current_wall()
        self.stop_typing()

    def wall_type_size(self, context, wall_type):
        """(height, thickness) a new wall of this type is drawn at."""
        return wall_type_size(context.scene.home_builder, wall_type,
                              hb_house.active_level(context))

    def apply_wall_type(self, context, wall, wall_type):
        """Give a wall the type's size and tags, clearing another type's."""
        height, thickness = self.wall_type_size(context, wall_type)
        apply_wall_type(wall, wall_type, height, thickness)

    def sync_wall_type(self, context):
        """The wall in hand follows the type and thickness picked while
        the tool runs (on the TOOL page): it was made when the tool
        started, or when the last wall was placed, with what was picked
        then. True if it changed."""
        wall = self.current_wall
        if wall is None or wall.obj is None:
            return False
        wall_type = context.scene.home_builder.wall_type
        _height, thickness = self.wall_type_size(context, wall_type)
        if (wall.obj.get('WALL_TYPE') == wall_type
                and abs(wall.get_input('Thickness') - thickness) < 1e-6):
            return False
        self.apply_wall_type(context, wall, wall_type)
        return True

    def create_wall(self, context):
        """Create a new wall segment based on wall_type setting."""
        props = context.scene.home_builder
        wall_type = props.wall_type
        level = hb_house.active_level(context)

        self.current_wall = hb_types.GeoNodeWall()
        self.current_wall.create("Wall")
        self.apply_wall_type(context, self.current_wall, wall_type)

        if level is not None:
            hb_house.assign_wall_to_level(self.current_wall.obj, level, context.scene)

        # Register for cleanup on cancel
        self.register_placement_object(self.current_wall.obj)
        for child in self.current_wall.obj.children:
            self.register_placement_object(child)
        
        if self.previous_wall:
            self.current_wall.connect_to_wall(self.previous_wall)

    def create_dimension(self):
        """Register the GPU draw handler that renders the live wall length
        dimension. Replaces the legacy GeoNodeDimension scene-object approach."""
        self._wall_dim_visible = False
        if getattr(self, '_wall_dim_handle', None) is None:
            self._wall_dim_handle = bpy.types.SpaceView3D.draw_handler_add(
                _draw_wall_length_dim, (self,), 'WINDOW', 'POST_PIXEL')

    def _remove_dim_handler(self):
        """Remove the wall length dimension GPU draw handler."""
        if getattr(self, '_wall_dim_handle', None) is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(self._wall_dim_handle, 'WINDOW')
            except (ValueError, RuntimeError):
                pass
            self._wall_dim_handle = None
        self._wall_dim_visible = False

    def get_view_distance(self, context):
        """Get the current view distance for scaling UI elements."""
        try:
            for area in context.screen.areas:
                if area.type == 'VIEW_3D':
                    for space in area.spaces:
                        if space.type == 'VIEW_3D':
                            return space.region_3d.view_distance
        except:
            pass
        return 10.0  # Default fallback

    def update_dimension(self, context=None):
        """Mark the wall length dimension visible. The GPU draw handler
        reads live length/height from self.current_wall every frame, so
        there is no per-update state to push here."""
        if self.current_wall is not None:
            self._wall_dim_visible = True

    # ========== Wall Tracking ==========
    
    def find_nearby_endpoint_for_tracking(self, context, threshold=0.15):
        """Find a nearby wall endpoint for track point acquisition.
        
        Like find_nearby_wall_endpoint but only skips the current wall being
        drawn so we can track off the previously drawn wall too.
        """
        if not self.hit_location:
            return None
        mouse_loc = Vector((self.hit_location[0], self.hit_location[1], 0))
        best_loc = None
        best_dist = threshold
        for obj in context.view_layer.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            if self.current_wall and obj == self.current_wall.obj:
                continue
            start, end = get_wall_endpoints(obj)
            points = [start, end] + [pt for _e, _f, pt in wall_plan_corners(obj)]
            for pt in points:
                pt_3d = Vector((pt.x, pt.y, 0))
                d = (mouse_loc - pt_3d).length
                if d < best_dist:
                    best_dist = d
                    best_loc = pt_3d
        return best_loc
    
    def find_existing_track_point_at(self, loc, eps=0.01):
        """Return an existing track point near loc, or None."""
        if loc is None:
            return None
        for tp in self.track_points:
            if (tp - loc).length < eps:
                return tp
        return None
    
    def auto_track_points(self, context):
        """Every corner of the walls on the active level - and on the level
        below it, so an upper floor is drawn onto the outline of the one it
        stands on - as tracking points, at the active level's height: lines
        run from them as the cursor comes into line, and where two cross
        the cursor is on the corner. The wall being drawn is left out (its
        corners move with the cursor). Cached until a wall is placed or a
        new one started."""
        current = self.current_wall.obj if self.current_wall else None
        level = hb_house.active_level(context)
        below = hb_house.level_below(level.id_data.hb_house, level) if level is not None else None
        key = (self.walls_committed, self.confirmed_wall_count,
               current.name if current else None, level.uid if level else None)
        if getattr(self, '_auto_track_key', None) == key:
            return self._auto_track
        z = level.elevation if level is not None else 0.0
        seen = set()
        points = []
        for obj in context.view_layer.objects:
            if 'IS_WALL_BP' not in obj or obj is current:
                continue
            if obj.get('WALL_TYPE') in hb_wall_graph.MODULE_WALL_TYPES:
                continue
            if not (hb_house.on_active_level(obj, context)
                    or (below is not None and obj.get(hb_house.LEVEL_KEY) == below.uid)):
                continue
            try:
                start, end = get_wall_endpoints(obj)
                corners = [start, end] + [pt for _e, _f, pt in wall_plan_corners(obj)]
            except Exception:
                continue
            for pt in corners:
                k = (round(pt.x, 4), round(pt.y, 4))
                if k not in seen:
                    seen.add(k)
                    points.append(Vector((pt.x, pt.y, z)))
        self._auto_track_key = key
        self._auto_track = points
        return points

    def acquire_or_remove_track_point_at_cursor(self, context):
        """T key handler: acquire endpoint at cursor, or remove if already a track point."""
        candidate = self.find_nearby_endpoint_for_tracking(context)
        if candidate is None:
            return False
        existing = self.find_existing_track_point_at(candidate)
        if existing is not None:
            self.track_points.remove(existing)
        else:
            self.track_points.append(candidate.copy())
        return True
    
    def apply_track_snap_to_position(self, context, world_pos):
        """Apply tracking to a world position.
        
        Returns (new_pos, snapped_axes) where snapped_axes is a list of
        (track_point, 'x'|'y') tuples describing what was snapped.
        """
        if self.region is None or self.mouse_pos is None:
            return Vector(world_pos), []
        points = list(self.track_points) + self.auto_track_points(context)
        if not points:
            return Vector(world_pos), []
        region = self.region
        rv3d = region.data
        mouse2d = Vector((self.mouse_pos.x, self.mouse_pos.y))
        threshold = self._track_pixel_threshold
        
        best_x = None
        best_y = None
        here = Vector((world_pos[0], world_pos[1], 0.0))
        for tp in points:
            # Corners on one line tie on pixels; the nearest one is the
            # line's origin (it is the one marked).
            near = (Vector((tp.x, tp.y, 0.0)) - here).length
            # Vertical line through tp.x: closest point at (tp.x, world_pos.y),
            # at the point's own height (an upper level's)
            cp = Vector((tp.x, world_pos.y, tp.z))
            scr = view3d_utils.location_3d_to_region_2d(region, rv3d, cp)
            if scr is not None:
                d = (round((mouse2d - scr).length, 1), near)
                if d[0] < threshold and (best_x is None or d < best_x[0]):
                    best_x = (d, tp)
            # Horizontal line through tp.y
            cp = Vector((world_pos.x, tp.y, tp.z))
            scr = view3d_utils.location_3d_to_region_2d(region, rv3d, cp)
            if scr is not None:
                d = (round((mouse2d - scr).length, 1), near)
                if d[0] < threshold and (best_y is None or d < best_y[0]):
                    best_y = (d, tp)
        
        new_pos = Vector(world_pos)
        snapped_axes = []
        if best_x is not None:
            new_pos.x = best_x[1].x
            snapped_axes.append((best_x[1], 'x'))
        if best_y is not None:
            new_pos.y = best_y[1].y
            snapped_axes.append((best_y[1], 'y'))
        return new_pos, snapped_axes
    
    def clear_track_points(self):
        """Clear all acquired track points and hover state."""
        self.track_points = []
        self._active_track_lines = []
    
    def _remove_track_timer(self, context):
        """Remove the modal timer used for dwell detection."""
        if getattr(self, '_track_timer', None) is not None:
            try:
                context.window_manager.event_timer_remove(self._track_timer)
            except Exception:
                pass
            self._track_timer = None
    
    # ========== End Wall Tracking ==========
    
    def set_wall_position_from_mouse(self):
        """Update wall position/rotation based on mouse location."""
        higher_priority_snap = bool(self.snap_wall and (self.snap_endpoint or self.snap_surface))
        # Always compute track snap axes so typed-distance input can use them
        # even when a higher-priority snap (wall endpoint / surface) is active
        # at the cursor.
        if self.hit_location:
            track_vec, axes = self.apply_track_snap_to_position(
                bpy.context, Vector(self.hit_location))
            self._active_track_lines = axes
        else:
            track_vec = None
            self._active_track_lines = []
        # Effective cursor position: higher-priority snap wins over track snap
        if self.hit_location and higher_priority_snap:
            eff_vec = Vector(self.hit_location)
        else:
            eff_vec = track_vec
        # track_active only affects grid-snap bypass for the visual wall
        # position, so keep it false when a higher-priority snap wins.
        track_active = bool(self._active_track_lines) and not higher_priority_snap

        if not self.has_start_point:
            # First point - move wall origin
            if eff_vec is not None:
                if higher_priority_snap:
                    # Use exact snap position (no grid snap) for wall face/endpoint snaps
                    self.current_wall.obj.location = Vector(self.hit_location)
                elif track_active:
                    # Track snap - use exact tracked position, no grid snap
                    self.current_wall.obj.location = eff_vec
                else:
                    snapped_loc = hb_snap.snap_vector_to_grid(eff_vec, fine=self.fine_snap)
                    self.current_wall.obj.location = snapped_loc
        else:
            # Drawing length - calculate from start point
            if eff_vec is None:
                return

            # Close-room snap: if cursor is near the first wall's start point
            # and we have 2+ confirmed walls, snap the end of this wall to it
            # and arm close-on-click.
            self.close_snap_active = False
            if (self.first_start_point is not None
                    and self.confirmed_wall_count >= 2
                    and self.first_wall is not None):
                close_threshold = 0.15
                d = (Vector((eff_vec.x, eff_vec.y, 0))
                     - Vector((self.first_start_point.x, self.first_start_point.y, 0))).length
                if d < close_threshold:
                    cx = self.first_start_point.x - self.start_point[0]
                    cy = self.first_start_point.y - self.start_point[1]
                    close_len = math.sqrt(cx * cx + cy * cy)
                    if close_len > 0.001:
                        self.current_wall.obj.rotation_euler.z = math.atan2(cy, cx)
                        self.current_wall.set_input('Length', close_len)
                        self.close_snap_active = True
                        # Clear any face-snap state so close takes priority
                        if self.end_snap_wall:
                            self.end_snap_wall = None
                            self.end_snap_face = None
                            self.clear_wall_highlight()
                        self.update_dimension(bpy.context)
                        return

            x = eff_vec.x - self.start_point[0]
            y = eff_vec.y - self.start_point[1]
            
            if self.free_rotation:
                # Free rotation mode - snap to 15° increments
                angle = math.atan2(y, x)
                snap_angle = round(math.degrees(angle) / 15) * 15
                self.current_wall.obj.rotation_euler.z = math.radians(snap_angle)
                length = math.sqrt(x * x + y * y)
                if track_active:
                    self.current_wall.set_input('Length', length)
                else:
                    self.current_wall.set_input('Length', hb_snap.snap_value_to_grid(length, fine=self.fine_snap))
            else:
                # Default mode - snap to orthogonal (90°) directions
                if abs(x) > abs(y):
                    if x > 0:
                        self.current_wall.obj.rotation_euler.z = math.radians(0)
                    else:
                        self.current_wall.obj.rotation_euler.z = math.radians(180)
                    if track_active:
                        self.current_wall.set_input('Length', abs(x))
                    else:
                        self.current_wall.set_input('Length', hb_snap.snap_value_to_grid(abs(x), fine=self.fine_snap))
                else:
                    if y > 0:
                        self.current_wall.obj.rotation_euler.z = math.radians(90)
                    else:
                        self.current_wall.obj.rotation_euler.z = math.radians(-90)
                    if track_active:
                        self.current_wall.set_input('Length', abs(y))
                    else:
                        self.current_wall.set_input('Length', hb_snap.snap_value_to_grid(abs(y), fine=self.fine_snap))

            self._place_tracked_start()
            self._align_to_continued_wall(bpy.context)

            # Check for end snap to existing wall faces
            snap_len, snap_wall_obj, snap_face = self.find_end_wall_snap(bpy.context)
            if snap_len is not None:
                self.current_wall.set_input('Length', snap_len)
                self.end_snap_wall = snap_wall_obj
                self.end_snap_face = snap_face
                # Highlight the target wall
                if snap_wall_obj != self.highlighted_wall:
                    self.clear_wall_highlight()
                    self.highlight_wall(snap_wall_obj, highlight=True)
                    self.highlighted_wall = snap_wall_obj
            else:
                if self.end_snap_wall:
                    self.end_snap_wall = None
                    self.end_snap_face = None
                    self.clear_wall_highlight()

            self.update_dimension(bpy.context)

    def _continued_wall(self, context, start, direction):
        """The wall this one carries on from, or None.

        A wall drawn out of another wall's end - from its reference
        endpoint, an outside corner, or anywhere across its end - and in
        line with it, away from it, is continuing it. Returns (wall_obj,
        lateral) where lateral is how far `start` sits from that wall's
        reference face, across the wall."""
        best, best_key = None, None
        for obj in context.view_layer.objects:
            if 'IS_WALL_BP' not in obj or obj == self.current_wall.obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            seg = wall_seg(obj)
            if seg is None or seg.length < 1e-6:
                continue
            w_dir = Vector(seg.dir)
            w_n = Vector(seg.normal)
            if abs(w_dir.x * direction.y - w_dir.y * direction.x) > 1e-3:
                continue                    # not in line
            rel = start - Vector(seg.start)
            lateral = rel.dot(w_n)
            if not (-0.01 <= lateral <= seg.thickness + 0.01):
                continue                    # not across this wall
            along = rel.dot(w_dir)
            reach = max(seg.thickness * 3.0, 0.05)
            if w_dir.dot(direction) > 0:
                at_end = seg.length - 0.01 <= along <= seg.length + reach
            else:
                at_end = -reach <= along <= 0.01
            if not at_end:
                continue                    # not carrying on past its end
            key = abs(lateral)
            if best_key is None or key < best_key:
                best, best_key = (obj, lateral), key
        return best

    def _align_to_continued_wall(self, context):
        """Line a wall up with the wall it carries on from.

        Walls always put their thickness to the LEFT of the drawing
        direction, so a wall drawn out of a corner the opposite way to the
        wall it continues would sit on the other side of the line - a
        jog of one thickness. When the new wall is in line with a wall
        whose end it starts from, slide its reference line across so its
        faces line up with that wall's faces. A wall started on an
        endpoint is held there by a constraint, muted while it is
        slid."""
        self._aligned_start = None
        start = Vector((self.start_point[0], self.start_point[1]))
        rot = self.current_wall.obj.rotation_euler.z
        direction = Vector((math.cos(rot), math.sin(rot)))
        found = self._continued_wall(context, start, direction)
        shift = None
        if found is not None:
            wall_obj, lateral = found
            seg = wall_seg(wall_obj)
            w_n = Vector(seg.normal)
            my_n = Vector((-direction.y, direction.x))
            t = self.current_wall.get_input('Thickness')
            # Same way round: share the reference face. The other way
            # round: the reference line goes on the face one thickness
            # across, so the body folds back over the continued wall's.
            target = 0.0 if my_n.dot(w_n) > 0 else t
            if abs(target - lateral) > 1e-6:
                shift = w_n * (target - lateral)

        constraints = [c for c in self.current_wall.obj.constraints
                       if c.type == 'COPY_LOCATION']
        for con in constraints:
            con.mute = shift is not None
        if shift is not None:
            aligned = start + shift
            self._aligned_start = Vector((aligned.x, aligned.y, 0.0))
            self.current_wall.obj.location.x = aligned.x
            self.current_wall.obj.location.y = aligned.y
        elif not constraints:
            self.current_wall.obj.location.x = start.x
            self.current_wall.obj.location.y = start.y

    def _release_alignment_constraint(self):
        """A wall that was slid off the endpoint it snapped to is not
        connected there: drop the muted constraint and the back-link."""
        for con in list(self.current_wall.obj.constraints):
            if con.type == 'COPY_LOCATION' and con.mute:
                target = con.target
                if (target is not None
                        and target.home_builder.connected_object == self.current_wall.obj):
                    target.home_builder.connected_object = None
                self.current_wall.obj.constraints.remove(con)

    def _place_tracked_start(self):
        """Hold a typed tracking distance to the wall's FACE.

        The start point is the wall's origin line, its back face; the
        body runs to local +Y. Drawn away from the anchor's side that is
        the near face, but drawn the other way the body lies between the
        origin and the anchor and the gap came out one wall thickness
        short (measuring from a right-hand endpoint, drawing out into
        the room). Shift the origin by the part of the thickness that
        faces the anchor."""
        if self._track_first is None or self.current_wall is None:
            return
        anchor, direction, distance = self._track_first
        angle = self.current_wall.obj.rotation_euler.z
        body = Vector((-math.sin(angle), math.cos(angle), 0.0))
        thickness = self.current_wall.get_input('Thickness') or 0.0
        toward = max(0.0, -body.dot(direction))
        start = anchor + direction * (distance + thickness * toward)
        start.z = 0.0
        self.start_point = start
        self.current_wall.obj.location = start

    def close_room(self, context):
        """Close the room by connecting the current wall back to the first wall."""
        closing_wall = self.current_wall
        first_wall = self.first_wall
        
        # Calculate angle and distance to first wall's origin
        first_loc = first_wall.obj.location
        dx = first_loc.x - self.start_point.x
        dy = first_loc.y - self.start_point.y
        closing_length = math.sqrt(dx * dx + dy * dy)
        
        if closing_length < 0.01:
            return False
        
        closing_angle = math.atan2(dy, dx)
        closing_wall.obj.rotation_euler.z = closing_angle
        closing_wall.set_input('Length', closing_length)
        
        # Connect closing wall's end to first wall
        closing_wall.obj_x.home_builder.connected_object = first_wall.obj
        
        context.view_layer.update()
        
        # Every corner of the room, the closing seam included
        calculate_wall_miter_angles(closing_wall.obj)

        # Remove closing wall from cancel list (it's confirmed)
        if closing_wall.obj in self.placement_objects:
            self.placement_objects.remove(closing_wall.obj)
        for child in closing_wall.obj.children:
            if child in self.placement_objects:
                self.placement_objects.remove(child)
        
        # Hide the live wall length dimension — the room is closed
        self._wall_dim_visible = False
        self.walls_committed += 1
        self.run_walls.append(closing_wall.obj)
        self._face_room(context)
        return True

    def _face_room(self, context):
        """The run is done: face its walls toward the room."""
        run, self.run_walls = self.run_walls, []
        if wall_facing.face_room(context.scene, run):
            self.report({'INFO'}, "Walls turned to face the room")

    def _wall_commit_error(self):
        """Return why the current wall can't be committed, or None if it can.

        Zero-length segments and segments lying on top of an existing wall
        corrupt the endpoint-coincidence adjacency logic (get_connected_wall,
        find_wall_chains), so they are rejected before the commit."""
        tolerance = 0.01
        wall_length = self.current_wall.get_input('Length')
        if wall_length < tolerance:
            return "Wall is too short to place"

        angle = self.current_wall.obj.rotation_euler.z
        direction = Vector((math.cos(angle), math.sin(angle)))
        p1 = (getattr(self, '_aligned_start', None) or self.start_point).to_2d()
        p2 = p1 + direction * wall_length

        for obj in bpy.context.scene.objects:
            if not obj.get('IS_WALL_BP') or obj is self.current_wall.obj:
                continue
            if not hb_house.same_level(obj, self.current_wall.obj):
                continue
            start, end = get_wall_endpoints(obj)
            seg = end - start
            seg_length = seg.length
            if seg_length < tolerance:
                continue
            seg_dir = seg / seg_length
            # Only collinear segments can overlap; perpendicular contact
            # (T-junctions, walls ending against a face) stays valid
            if abs(seg_dir.x * direction.y - seg_dir.y * direction.x) > 0.01:
                continue
            offset = p1 - start
            if abs(offset.x * seg_dir.y - offset.y * seg_dir.x) > tolerance:
                continue
            # Overlap of the 1D spans along the shared axis; touching at a
            # single endpoint (straight continuation) is allowed
            t1 = offset.dot(seg_dir)
            t2 = (p2 - start).dot(seg_dir)
            overlap = min(max(t1, t2), seg_length) - max(min(t1, t2), 0.0)
            if overlap > tolerance:
                return "Wall overlaps an existing wall"
        return None

    def confirm_current_wall(self):
        """Finalize current wall and prepare for next."""
        self._track_first = None
        # A wall slid into line with the wall it continues starts where it
        # was slid to, not where it was snapped
        if getattr(self, '_aligned_start', None) is not None:
            self.start_point = self._aligned_start.copy()
            self._release_alignment_constraint()
        self._aligned_start = None

        # Capture the very first start point (before it gets updated)
        if self.first_start_point is None:
            self.first_start_point = self.start_point.copy()
        
        # Update start point to end of current wall
        wall_length = self.current_wall.get_input('Length')
        angle = self.current_wall.obj.rotation_euler.z

        self.start_point = Vector((
            self.start_point.x + math.cos(angle) * wall_length,
            self.start_point.y + math.sin(angle) * wall_length,
            0
        ))
        
        # Current wall becomes previous, remove from cancel list (it's confirmed)
        if self.current_wall.obj in self.placement_objects:
            self.placement_objects.remove(self.current_wall.obj)
        # Also remove the wall's obj_x object from cancel list
        for child in self.current_wall.obj.children:
            if 'obj_x' in child and child in self.placement_objects:
                self.placement_objects.remove(child)

        # Update miter angles for this wall and connected walls
        update_connected_wall_miters(self.current_wall.obj)

        self.confirmed_wall_count += 1
        self.walls_committed += 1
        self.run_walls.append(self.current_wall.obj)
        if self.confirmed_wall_count == 1:
            self.first_wall = self.current_wall
        self.previous_wall = self.current_wall
        self._start_walls = ()          # the next wall starts from this one

        # Auto-clear track points after each wall is confirmed
        self.clear_track_points()

        # One curved wall per A: the next is straight again
        self.arc_next = False
        self.bowing = False

        self.create_wall(bpy.context)

    def _run_in_progress(self):
        """True while a run of walls is being drawn: the first point is down,
        or at least one segment of this run has been dropped."""
        return self.has_start_point or self.confirmed_wall_count > 0

    def _discard_current_wall(self):
        """Delete the segment still following the cursor. Dropped walls come
        off placement_objects as they are confirmed, so this only ever
        removes the unfinished one."""
        if self.current_wall is None:
            return
        obj = self.current_wall.obj
        for child in list(obj.children):
            if child in self.placement_objects:
                self.placement_objects.remove(child)
        if obj in self.placement_objects:
            self.placement_objects.remove(obj)
        self._delete_object_and_children(obj)
        self.current_wall = None

    def start_new_run(self, context):
        """End the current run of walls and reset to first-point state so a
        new, disconnected run can be drawn without restarting the tool.
        Continuous drawing only."""
        self.stop_typing()
        self.clear_wall_highlight()
        self.clear_track_points()
        self._discard_current_wall()
        self._face_room(context)

        self.previous_wall = None
        self._start_walls = ()
        self.start_point = None
        self.has_start_point = False
        self._track_first = None
        self._aligned_start = None
        self.first_start_point = None
        self.first_wall = None
        self.confirmed_wall_count = 0
        self.snap_wall = None
        self.snap_endpoint = None
        self.snap_surface = None
        self.snap_location = None
        self.end_snap_wall = None
        self.end_snap_face = None
        self._last_surface_wall = None
        self._last_surface_face = None
        self.close_snap_active = False
        self.arc_next = False
        self.bowing = False

        # A fresh wall, hidden until the next first point goes down: the same
        # state execute() leaves the tool in.
        self.create_wall(context)
        self.current_wall.obj.hide_set(True)
        for child in self.current_wall.obj.children:
            child.hide_set(True)
        self._wall_dim_visible = False

    def _end_tool(self, context):
        """Tear down the draw handlers, timer and header text."""
        self.clear_wall_highlight()
        self._remove_snap_indicator()
        self._remove_dim_handler()
        self._remove_track_timer(context)
        hb_placement.clear_header_text(context)

    def _show_wall_objects(self):
        """Show the wall after first point is placed and enable the live
        length dimension."""
        self.current_wall.obj.hide_set(False)
        for child in self.current_wall.obj.children:
            child.hide_set(False)
        self._wall_dim_visible = True

    def _remove_snap_indicator(self):
        """Remove the snap indicator draw handler if still active."""
        if self._snap_draw_handle:
            bpy.types.SpaceView3D.draw_handler_remove(self._snap_draw_handle, 'WINDOW')
            self._snap_draw_handle = None

    def update_header(self, context):
        """Update header text with instructions and current value."""
        if self.placement_state == hb_placement.PlacementState.TYPING:
            if (not self.has_start_point
                    and self._track_type_anchor is not None
                    and self._track_type_direction is not None):
                d = self._track_type_direction
                if abs(d.x) > 0.5:
                    axis_label = "+X" if d.x > 0 else "-X"
                else:
                    axis_label = "+Y" if d.y > 0 else "-Y"
                text = (f"Distance from tracked point ({axis_label}): "
                        f"{self.typed_value}_ | Enter to place first point | "
                        f"Esc to cancel typing")
            else:
                text = f"Wall Length: {self.typed_value}_ | Enter to confirm | Esc to cancel typing"
        elif self.bowing:
            chord = self.current_wall.get_input('Length')
            arc = hb_types.wall_arc_angle(self.current_wall.obj)
            us = context.scene.unit_settings
            text = ("Curved wall | Bow: %s | Radius: %s | Move to bend, or type the bow | "
                    "Click to place | Esc: straight" % (
                        units.unit_to_string(us, abs(bow_from_arc(chord, arc))),
                        units.unit_to_string(us, radius_from_arc(chord, arc))))
        elif self.has_start_point:
            length = self.current_wall.get_input('Length')
            length_str = units.unit_to_string(context.scene.unit_settings, length)
            angle_deg = round(math.degrees(self.current_wall.obj.rotation_euler.z))
            rotation_mode = "Free (15°)" if self.free_rotation else "Ortho (90°)"
            close_hint = " | C: close room (or click start)" if self.confirmed_wall_count >= 2 and self.first_wall is not None else ""
            snap_hint = f" [Snap: {self.end_snap_face} face]" if self.end_snap_wall else ""
            if self.close_snap_active:
                snap_hint = " [CLOSE]"
            fine_hint = " [Fine: 1/16\"]" if self.fine_snap else ""
            tp_count = len(self.track_points)
            track_hint = f" [Track: {tp_count}]" if tp_count else ""
            if self._active_track_lines:
                track_hint += " [TRACKING]"
            arc_hint = " [ARC]" if self.arc_next else ""
            text = f"Length: {length_str} | Angle: {angle_deg}°{arc_hint}{snap_hint}{fine_hint}{track_hint} | {rotation_mode} | Shift: fine | Alt: rotation | T: track | A: curved | Click to place{close_hint}"
        else:
            tp_count = len(self.track_points)
            track_hint = f" [Track: {tp_count}]" if tp_count else ""
            if self._active_track_lines:
                track_hint += " [TRACKING]"
            if self.snap_wall and self.snap_endpoint:
                text = f"Click to connect to wall endpoint{track_hint} | T: track | Esc to cancel"
            elif self.snap_wall and self.snap_surface:
                text = f"Click to start on wall ({self.snap_surface} face){track_hint} | T: track | Esc to cancel"
            else:
                text = f"Click to place first point{track_hint} | Lines track wall corners | T: pin a point | Esc to cancel"

        if (self.continuous
                and self.placement_state != hb_placement.PlacementState.TYPING):
            if self._run_in_progress():
                text += " | Right-click: end this run"
            else:
                text += " | [Continuous] Right-click: exit"

        hb_placement.draw_header_text(context, text)

    def execute(self, context):
        # Initialize placement mixin
        self.init_placement(context)
        
        # Reset wall-specific state
        self.current_wall = None
        self.previous_wall = None
        self.start_point = None
        self.has_start_point = False
        self._track_first = None
        self._aligned_start = None
        self._wall_dim_handle = None
        self._wall_dim_visible = False
        self.free_rotation = False
        self.walls_committed = 0
        self.run_walls = []
        self.continuous = (context.scene.home_builder.continuous_wall_drawing
                           or tool_session.stays_on(context))
        self.first_start_point = None
        self.first_wall = None
        self.confirmed_wall_count = 0
        
        # Reset endpoint snapping state
        self.snap_wall = None
        self.snap_endpoint = None
        self.snap_surface = None
        self.snap_location = None
        self.highlighted_wall = None
        
        # End-of-wall snap state (during drawing)
        self.end_snap_wall = None
        self.end_snap_face = None
        
        # Surface snap hysteresis (prevents face flicker in top view)
        self._last_surface_wall = None
        self._last_surface_face = None
        
        # Fine snap mode (Shift held = 1/16" imperial, 1mm metric)
        self.fine_snap = False

        # Draw handler for snap indicator
        self._snap_draw_handle = None

        # Create initial objects
        self.create_dimension()
        self.create_wall(context)

        # Hide wall until first point is placed (dim handler is gated
        # by self._wall_dim_visible, which starts False)
        self.current_wall.obj.hide_set(True)
        for child in self.current_wall.obj.children:
            child.hide_set(True)

        # Add GPU draw handler for snap indicator
        self._snap_draw_handle = bpy.types.SpaceView3D.draw_handler_add(
            draw_wall_snap_indicator, (self, context), 'WINDOW', 'POST_PIXEL')

        # Close-room snap state (active when cursor is near first wall's start point)
        self.close_snap_active = False

        # Wall tracking state (object snap tracking)
        self.track_points = []
        self._track_pixel_threshold = 8
        self._active_track_lines = []
        self._track_timer = None        # tracking is automatic: no dwell timer
        self._auto_track_key = None
        self._auto_track = []

        tool_session.begin(self, context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def stop_tool(self, context):
        """Asked to stop (another tool picked, Done, another tab): what
        Esc does once there is no run left to end."""
        self._end_tool(context)
        self.cancel_placement(context)
        self._face_room(context)
        return {'FINISHED'} if self.walls_committed else {'CANCELLED'}

    @tool_session.session_modal
    def modal(self, context, event):
        result = self._modal(context, event)
        # Every positioning path writes a Z of its own (0, or the raycast
        # hit). On a house level the run's first wall has to sit on the
        # level's floor; the rest of the run follows it by constraint.
        if 'RUNNING_MODAL' in result and self.current_wall is not None:
            hb_house.apply_level_z(self.current_wall.obj,
                                   hb_house.active_level(context))
        return result

    def _modal(self, context, event):
        context.window.cursor_set('CROSSHAIR')

        # Skip intermediate mouse moves
        if event.type == "INBETWEEN_MOUSEMOVE":
            return {'RUNNING_MODAL'}

        # A type or thickness picked on the TOOL page applies to the wall
        # in hand, not only the next one
        if self.sync_wall_type(context) and self.has_start_point:
            self.update_dimension(context)

        # Let mixin handle typing events first
        if self.handle_typing_event(event):
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # Update snap (hide current wall during raycast so it does not
        # block hits on the geometry behind it)
        self.current_wall.obj.hide_set(True)
        for child in self.current_wall.obj.children:
            child.hide_set(True)
        self.update_snap(context, event)
        hb_house.constrain_hit_to_level(self, context)
        # Only unhide after first point is placed
        if self.has_start_point:
            self.current_wall.obj.hide_set(False)
            for child in self.current_wall.obj.children:
                child.hide_set(False)

        # Check for nearby wall endpoints or surfaces (only before first point placed)
        if not self.has_start_point:
            # First check for endpoint snap (higher priority)
            snap_wall, snap_endpoint, snap_location = self.find_nearby_wall_endpoint(context)
            
            if snap_wall:
                # Endpoint snap found
                if snap_wall != self.highlighted_wall:
                    self.clear_wall_highlight()
                    self.highlight_wall(snap_wall, highlight=True)
                    self.highlighted_wall = snap_wall
                
                self.snap_wall = snap_wall
                self.snap_endpoint = snap_endpoint
                self.snap_surface = None
                self.snap_location = snap_location
                self.hit_location = snap_location
            else:
                # No endpoint - check for wall surface snap
                surface_wall, surface_location, surface_face = self.find_wall_surface_snap(context)
                
                if surface_wall:
                    # Surface snap found
                    if surface_wall != self.highlighted_wall:
                        self.clear_wall_highlight()
                        self.highlight_wall(surface_wall, highlight=True)
                        self.highlighted_wall = surface_wall
                    
                    self.snap_wall = surface_wall
                    self.snap_endpoint = None
                    self.snap_surface = surface_face
                    self.snap_location = surface_location
                    self.hit_location = surface_location
                else:
                    # No snap - clear any highlighting and stale snap state
                    if self.highlighted_wall:
                        self.clear_wall_highlight()
                    self.snap_wall = None
                    self.snap_endpoint = None
                    self.snap_surface = None
                    self.snap_location = None

        # Track shift state for fine snap
        self.fine_snap = event.shift

        # Tracking is automatic (auto_track_points): nothing to pick up by
        # hovering, so no dwell detection here.

        # Update position if not typing
        if self.placement_state != hb_placement.PlacementState.TYPING:
            if self.bowing:
                self._bow_from_mouse()
            else:
                self.set_wall_position_from_mouse()

        self.update_header(context)

        # Left click - place point
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if not self.has_start_point:
                # Check if we're snapping to an existing wall endpoint
                if self.snap_wall and self.snap_endpoint:
                    self.connect_to_existing_wall(self.snap_wall, self.snap_endpoint)
                    self.clear_wall_highlight()
                    self._show_wall_objects()
                elif self.snap_wall and self.snap_surface:
                    # Snapping to wall surface - use exact snap location
                    snap_loc = Vector(self.snap_location)
                    self.start_point = snap_loc
                    self.current_wall.obj.location = snap_loc  # Ensure position matches
                    self.has_start_point = True
                    self.clear_wall_highlight()
                    self._show_wall_objects()
                else:
                    # Set first point normally (snapped to grid)
                    self.start_point = hb_snap.snap_vector_to_grid(Vector(self.hit_location), fine=self.fine_snap)
                    self.has_start_point = True
                    self._show_wall_objects()
            else:
                if self.bowing:
                    self.confirm_current_wall()
                    return {'RUNNING_MODAL'}
                # If close-snap is active, close the room instead of confirming
                if self.close_snap_active and self.confirmed_wall_count >= 2 and self.first_wall is not None:
                    closed = self.close_room(context)
                    if self.continuous:
                        # The closing wall is committed, so it must not be
                        # swept up as the unfinished segment.
                        if closed:
                            self.current_wall = None
                        self.start_new_run(context)
                        return {'RUNNING_MODAL'}
                    self._end_tool(context)
                    return {'FINISHED'}
                # Confirm wall and start next
                commit_error = self._wall_commit_error()
                if commit_error:
                    self.report({'WARNING'}, commit_error)
                elif self.arc_next:
                    # The end is down: now bend it
                    self.bowing = True
                    self._bow_from_mouse()
                else:
                    self.confirm_current_wall()
            return {'RUNNING_MODAL'}

        # Right click / Escape while bending: back to a straight wall
        if (self.bowing and event.type in {'RIGHTMOUSE', 'ESC'}
                and event.value == 'PRESS'):
            self.bowing = False
            self._set_bow(0.0)
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # A - the next wall is curved (press again for straight)
        if event.type == 'A' and event.value == 'PRESS' and not self.bowing:
            self.arc_next = not self.arc_next
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # Right click - end the current run, or finish drawing
        if event.type == 'RIGHTMOUSE' and event.value == 'PRESS':
            if self.continuous and self._run_in_progress():
                self.start_new_run(context)
                self.update_header(context)
                return {'RUNNING_MODAL'}
            self._end_tool(context)
            # Remove current unfinished wall
            self.cancel_placement(context)
            self._face_room(context)
            return {'FINISHED'}

        # Escape - end the current run, or cancel everything
        if event.type == 'ESC' and event.value == 'PRESS':
            if self.continuous and self._run_in_progress():
                self.start_new_run(context)
                self.update_header(context)
                return {'RUNNING_MODAL'}
            self._end_tool(context)
            self.cancel_placement(context)
            self._face_room(context)
            # Walls already dropped stay in the scene, so the run needs an
            # undo step of its own - the same one right-click pushes.
            if self.walls_committed:
                return {'FINISHED'}
            return {'CANCELLED'}

        # C key - close room (requires 2+ confirmed walls)
        if event.type == 'C' and event.value == 'PRESS' and self.has_start_point:
            if self.confirmed_wall_count >= 2 and self.first_wall is not None:
                closed = self.close_room(context)
                if self.continuous:
                    if closed:
                        self.current_wall = None
                    self.start_new_run(context)
                    return {'RUNNING_MODAL'}
                self._end_tool(context)
                return {'FINISHED'}
            return {'RUNNING_MODAL'}

        # T key - acquire/remove track point at cursor
        if event.type == 'T' and event.value == 'PRESS':
            if self.placement_state != hb_placement.PlacementState.TYPING:
                self.acquire_or_remove_track_point_at_cursor(context)
                return {'RUNNING_MODAL'}

        # Alt key toggles free rotation mode
        if event.type == 'LEFT_ALT' and event.value == 'PRESS':
            self.free_rotation = not self.free_rotation
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # Pass through navigation events
        if hb_snap.event_is_pass_through(event):
            return {'PASS_THROUGH'}

        return {'RUNNING_MODAL'}


class home_builder_walls_OT_wall_prompts(bpy.types.Operator):
    bl_idname = "home_builder_walls.wall_prompts"
    bl_label = "Wall Prompts"
    bl_description = "This shows the prompts for the selected wall"

    wall: hb_types.GeoNodeWall = None
    previous_rotation: float = 0.0

    wall_length: bpy.props.FloatProperty(name="Width",unit='LENGTH',precision=6)# type: ignore
    wall_height: bpy.props.FloatProperty(name="Height",unit='LENGTH',precision=6)# type: ignore
    wall_end_height: bpy.props.FloatProperty(name="End Height",unit='LENGTH',precision=6)# type: ignore
    wall_thickness: bpy.props.FloatProperty(name="Depth",unit='LENGTH',precision=6)# type: ignore

    @classmethod
    def poll(cls, context):
        return context.object and 'IS_WALL_BP' in context.object

    def check(self, context):
        scene = _wall_scene(self.wall.obj) or context.scene
        # This wall's own T ends are left out: the Length typed here is
        # meant to move its end off the face it tees into
        tees = [t for t in capture_tees(scene, hb_house.level_of(self.wall.obj))
                if t[0] != self.wall.obj]
        self.wall.set_input('Length', self.wall_length)
        self.wall.set_input('Height', self.wall_height)
        if self.wall.has_input('End Height'):
            self.wall.set_input('End Height', self.wall_end_height)
        resized = abs(self.wall.get_input('Thickness')
                      - self.wall_thickness) > 1e-6
        self.wall.set_input('Thickness', self.wall_thickness)
        if resized:
            fit_openings_to_wall(self.wall.obj)
        # A thicker wall moves its far face; walls teeing into it follow
        restore_tees(tees, scene)
        calculate_wall_miter_angles(self.wall.obj)
        return True

    def invoke(self, context, event):
        self.wall = hb_types.GeoNodeWall(context.object)
        self.wall_length = self.wall.get_input('Length')
        self.wall_height = self.wall.get_input('Height')
        if self.wall.has_input('End Height'):
            # 0 == flat: leaving End Height at 0 means the wall just follows
            # Height. Users set a non-zero End Height only when they want a slope.
            self.wall_end_height = self.wall.get_input('End Height')
        self.wall_thickness = self.wall.get_input('Thickness')
        self.previous_rotation = self.wall.obj.rotation_euler.z
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=400)

    def execute(self, context):
        return {'FINISHED'}

    def get_first_wall_bp(self,context,obj):
        if len(obj.constraints) > 0:
            bp = obj.constraints[0].target.parent
            return self.get_first_wall_bp(context,bp)
        else:
            return obj   

    def draw(self, context):
        layout = self.layout

        box = layout.box()
        row = box.row()
        
        col = row.column(align=True)
        row1 = col.row(align=True)
        row1.label(text='Length:')
        row1.prop(self, 'wall_length', text="")
        
        row1 = col.row(align=True)
        row1.label(text='Height:')
        row1.prop(self, 'wall_height', text="")      

        if self.wall.has_input('End Height'):
            row1 = col.row(align=True)
            row1.label(text='End Height:')
            row1.prop(self, 'wall_end_height', text="")

        row1 = col.row(align=True)
        row1.label(text='Thickness:')
        row1.prop(self, 'wall_thickness', text="") 

        if len(self.wall.obj.constraints) > 0:
            first_wall = self.get_first_wall_bp(context,self.wall.obj)
            col = row.column(align=True)
            col.label(text="Location X:")
            col.label(text="Location Y:")
            col.label(text="Location Z:")
        
            col = row.column(align=True)
            col.prop(first_wall,'location',text="")            
        else:
            col = row.column(align=True)
            col.label(text="Location X:")
            col.label(text="Location Y:")
            col.label(text="Location Z:")
        
            col = row.column(align=True)
            col.prop(self.wall.obj,'location',text="")
        
        row = box.row()
        row.label(text='Rotation Z:')
        row.prop(self.wall.obj,'rotation_euler',index=2,text="")  

# ---- Curved walls --------------------------------------------------------------
# A curved wall keeps its Length as the chord between its ends and bends
# through its Arc Angle (hb_types.ensure_wall_arc). The bow - how far the
# middle stands off the chord - and the radius are worked out from those.

def arc_from_bow(chord, bow):
    """Arc angle for a wall bowed `bow` off its chord (signed; positive
    bows away from the thickness). tan(angle / 4) = 2 bow / chord holds for
    any arc, half circles and beyond included."""
    if chord < 1e-9:
        return 0.0
    return 4.0 * math.atan(2.0 * bow / chord)


def bow_from_arc(chord, arc):
    return chord / 2.0 * math.tan(arc / 4.0)


def arc_from_radius(chord, radius, sign=1.0):
    """Arc angle for the minor arc of `radius` over the chord; 0 when the
    radius is too small to span it."""
    if radius < chord / 2.0 or radius < 1e-9:
        return 0.0
    return math.copysign(2.0 * math.asin(chord / (2.0 * radius)), sign)


def radius_from_arc(chord, arc):
    if abs(arc) < 1e-5:
        return 0.0
    return abs(chord / (2.0 * math.sin(arc / 2.0)))


def arc_length(chord, arc):
    if abs(arc) < 1e-5:
        return chord
    return radius_from_arc(chord, arc) * abs(arc)


def wall_plan_point(wall_obj, x, y=0.0):
    """World point of (x, y) in the wall's own straight frame, bent onto
    its arc when it is curved."""
    wall = hb_types.GeoNodeWall(wall_obj)
    bx, by = hb_wall_graph.bend(x, y, wall.get_input('Length'),
                                hb_types.wall_arc_angle(wall_obj))
    return wall_obj.matrix_world @ Vector((bx, by, 0.0))


def arc_midpoint(wall_obj):
    """World point at the middle of a curved wall's reference arc, or None
    for a straight wall."""
    if not hb_types.is_curved_wall(wall_obj):
        return None
    length = hb_types.GeoNodeWall(wall_obj).get_input('Length')
    return wall_plan_point(wall_obj, length / 2.0)


def curved_wall_station(wall_obj, world_point):
    """(x, y) of a world point against a curved wall: x the station along
    its chord (0..Length) of the arc point straight out from the circle's
    centre, y how far off the arc it is (+ toward the thickness)."""
    length = hb_types.GeoNodeWall(wall_obj).get_input('Length')
    arc = hb_types.wall_arc_angle(wall_obj)
    p = wall_obj.matrix_world.inverted() @ Vector(world_point)
    if abs(arc) < 1e-5 or length < 1e-9:
        return min(max(p.x, 0.0), length), p.y
    r = length / (2.0 * math.sin(arc / 2.0))
    dx, dy = p.x - length / 2.0, p.y - r * math.cos(arc / 2.0)
    rho = math.hypot(dx, dy)
    if r > 0.0:
        phi, y = math.atan2(dx, -dy), r - rho
    else:
        phi, y = math.atan2(-dx, dy), r + rho
    x = length * (phi / arc + 0.5)
    return min(max(x, 0.0), length), y


def curved_wall_pose(wall_obj, x, width, centred=False):
    """Wall-local (location, rotation z) of a box `width` wide - origin
    at its back left, depth toward -Y - standing square to a curved wall
    with its back centre at station x. Where the wall bows into the room
    its back touches the face at its middle; where it bows away, at its
    two back corners. `centred` keeps the back centre on the face either
    way (a door or window set into the wall)."""
    length = hb_types.GeoNodeWall(wall_obj).get_input('Length')
    arc = hb_types.wall_arc_angle(wall_obj)
    phi = arc * (x / length - 0.5) if length > 1e-9 else 0.0
    px, py = hb_wall_graph.bend(x, 0.0, length, arc)
    tangent = Vector((math.cos(phi), math.sin(phi), 0.0))
    normal = Vector((math.sin(phi), -math.cos(phi), 0.0))     # into the room
    half = width / 2.0
    back = 0.0
    if arc < 0.0 and not centred:
        radius = radius_from_arc(length, arc)
        back = radius - math.sqrt(max(radius * radius - half * half, 0.0))
    return Vector((px, py, 0.0)) + normal * back - tangent * half, phi


def curved_wall_half_span(wall_obj, width, depth):
    """Half the run of stations a box `width` x `depth` takes along a
    curved wall: set by its back corners where the wall bows into the
    room, by its front corners where it bows away (they close up)."""
    length = hb_types.GeoNodeWall(wall_obj).get_input('Length')
    arc = hb_types.wall_arc_angle(wall_obj)
    if abs(arc) < 1e-5:
        return width / 2.0
    radius = radius_from_arc(length, arc)
    half = width / 2.0
    if arc > 0.0:
        dphi = math.atan2(half, radius)
    else:
        inner = math.sqrt(max(radius * radius - half * half, 0.0)) - depth
        dphi = math.atan2(half, inner) if inner > 1e-6 else math.pi / 2.0
    return length * dphi / abs(arc)


ARC_SNAP_DISTANCE = units.inch(4.0)


def curved_wall_fit_station(wall, station, half, z, height, exclude):
    """Station on a curved wall for a cabinet taking `half` either side
    of it: kept on the wall, pulled to its ends when close, and butted
    up to the products already standing on the arc at its height - each
    measured the same way, so fanned neighbours meet at their back
    corners (bowed into the room) or front corners (bowed away). Where
    the cursor is over a neighbour it goes to the nearer free side."""
    length = hb_types.GeoNodeWall(wall).get_input('Length')
    lo, hi = half, length - half
    if hi <= lo:
        return length / 2.0
    spans = []
    for child in wall.children:
        if child in exclude:
            continue
        try:
            cage = hb_types.GeoNodeCage(child)
            w = cage.get_input('Dim X')
            d = abs(cage.get_input('Dim Y'))
            h = cage.get_input('Dim Z')
        except Exception:
            continue
        if child.get('IS_ENTRY_DOOR_BP') or child.get('IS_WINDOW_BP'):
            d = 0.0             # set into the wall, nothing toward the room
        if not w or child.location.z >= z + height - 1e-4                 or child.location.z + h <= z + 1e-4:
            continue
        back = (wall.matrix_world @ child.matrix_parent_inverse
                @ child.matrix_basis @ Vector((w / 2.0, 0.0, 0.0)))
        centre, _off = curved_wall_station(wall, back)
        spans.append((centre, curved_wall_half_span(wall, w, d)))
    s = min(max(station, lo), hi)
    # Stations left free between the neighbours (touching is allowed);
    # with none - the arc is full - the cabinet follows the cursor.
    free = []
    start = lo
    for a, b in sorted((c - half - o, c + half + o) for c, o in spans):
        if a > start:
            free.append((start, min(a, hi)))
        start = max(start, b)
        if start > hi:
            break
    if start <= hi:
        free.append((start, hi))
    if not free:
        return s
    a, b = min(free, key=lambda ab: abs(min(max(s, ab[0]), ab[1]) - s))
    s = min(max(s, a), b)
    if s - a < ARC_SNAP_DISTANCE:
        s = a
    elif b - s < ARC_SNAP_DISTANCE:
        s = b
    return s


def set_wall_arc(wall_obj, arc):
    """Bend a wall (0 straightens it) and re-cut the corners round it."""
    wall = hb_types.GeoNodeWall(wall_obj)
    mod = wall_obj.modifiers.get(wall_obj.home_builder.mod_name)
    if mod is not None and not wall.has_input(hb_types.WALL_ARC_INPUT):
        hb_types.ensure_wall_arc(mod.node_group)
    if not wall.has_input(hb_types.WALL_ARC_INPUT):
        return False
    wall.set_input(hb_types.WALL_ARC_INPUT, float(arc))
    wall_obj.update_tag()
    calculate_wall_miter_angles(wall_obj)
    return True


class home_builder_walls_OT_curve_wall(bpy.types.Operator):
    bl_idname = "home_builder_walls.curve_wall"
    bl_label = "Curve Wall"
    bl_description = ("Bend the wall into an arc between its ends, by how far its "
                      "middle bows out or by its radius")
    bl_options = {'UNDO'}

    curve_by: bpy.props.EnumProperty(
        name="Curve By",
        items=(('BOW', "Bow", "How far the middle of the wall stands off the "
                              "straight line between its ends"),
               ('RADIUS', "Radius", "The radius of the arc"),
               ('STRAIGHT', "Straight", "No curve")),
        default='BOW')  # type: ignore
    bow: bpy.props.FloatProperty(name="Bow", unit='LENGTH', min=0.0,
                                 precision=4)  # type: ignore
    radius: bpy.props.FloatProperty(name="Radius", unit='LENGTH', min=0.0,
                                    precision=4)  # type: ignore
    # A room's walls are drawn with their thickness on the outside, so
    # Out (towards the thickness) is a negative arc and In a positive one
    side: bpy.props.EnumProperty(
        name="Bow Side",
        items=(('OUT', "Out", "Bow out of the room, towards the wall's thickness side"),
               ('IN', "In", "Bow into the room, away from the wall's thickness side")),
        default='OUT')  # type: ignore

    @classmethod
    def poll(cls, context):
        obj = context.object
        return (obj is not None and 'IS_WALL_BP' in obj
                and obj.get('WALL_TYPE') not in hb_wall_graph.MODULE_WALL_TYPES)

    def _chord(self, context):
        return hb_types.GeoNodeWall(context.object).get_input('Length')

    def _arc(self, context):
        chord = self._chord(context)
        sign = -1.0 if self.side == 'OUT' else 1.0
        if self.curve_by == 'BOW':
            return arc_from_bow(chord, sign * self.bow)
        if self.curve_by == 'RADIUS':
            return arc_from_radius(chord, self.radius, sign)
        return 0.0

    def invoke(self, context, event):
        chord = self._chord(context)
        arc = hb_types.wall_arc_angle(context.object)
        self.side = 'IN' if arc > 0 else 'OUT'
        if abs(arc) > 1e-5:
            self.curve_by = 'BOW'
            self.bow = abs(bow_from_arc(chord, arc))
            self.radius = radius_from_arc(chord, arc)
        else:
            # A gentle starting bow so the first look shows a curve
            self.curve_by = 'BOW'
            self.bow = chord / 8.0
            self.radius = chord
        set_wall_arc(context.object, self._arc(context))
        return context.window_manager.invoke_props_dialog(self, width=320)

    def check(self, context):
        set_wall_arc(context.object, self._arc(context))
        return True

    def execute(self, context):
        set_wall_arc(context.object, self._arc(context))
        return {'FINISHED'}

    def cancel(self, context):
        # The dialog previews as it goes; Cancel leaves the preview, the
        # same as Wall Prompts. Ctrl+Z takes it back.
        pass

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'curve_by', expand=True)
        col = layout.column(align=True)
        col.use_property_split = True
        if self.curve_by == 'BOW':
            col.prop(self, 'bow')
        elif self.curve_by == 'RADIUS':
            col.prop(self, 'radius')
        if self.curve_by != 'STRAIGHT':
            row = col.row(align=True)
            row.prop(self, 'side', expand=True)
        chord = self._chord(context)
        arc = self._arc(context)
        us = context.scene.unit_settings
        box = layout.box()
        box.label(text="Ends apart: " + units.unit_to_string(us, chord))
        if abs(arc) > 1e-5:
            box.label(text="Along the arc: " + units.unit_to_string(us, arc_length(chord, arc)))
            box.label(text="Radius: " + units.unit_to_string(us, radius_from_arc(chord, arc))
                      + "   Angle: %.1f°" % math.degrees(abs(arc)))
        elif self.curve_by == 'RADIUS':
            box.label(text="The radius must be at least half the length", icon='ERROR')


# Module-level helper: re-uses HB5's typed-distance parser (scene units,
# feet/inches, fractions, explicit units, negatives). We don't want the full
# PlacementMixin state, just its parse method, so we keep a single shared
# instance and call parse_typed_distance() on it.
_crs_typed_parser = hb_placement.PlacementMixin()


def _crs_parse_distance(s):
    """Parse a typed string as a distance in meters. Returns None on failure."""
    try:
        return _crs_typed_parser.parse_typed_distance(s)
    except Exception:
        return None


# --- Endpoint-drag tuning (change_room_size free-end drags) ---
ENDPOINT_GRAB_RADIUS = 0.25   # meters: cursor-to-endpoint pick distance
ENDPOINT_SNAP_DIST = 0.15     # meters: along-axis distance at which a snap stop engages
ENDPOINT_PERP_TOL = 0.15      # meters: max off-axis distance for corner snap stops
ENDPOINT_MIN_LENGTH = 0.05    # meters: shortest length an endpoint drag may leave


def _wall_free_endpoints(wall_obj):
    """Return the subset of ('start', 'end') that are free (unshared) ends.

    Only open-chain extremities qualify: the start of the first wall and the
    end of the last wall (both, for an isolated wall). Closed loops have no
    free ends, so corner drags there stay with the perpendicular-offset model.
    """
    chain, idx, is_closed = get_wall_chain_info(wall_obj)
    if chain is None or is_closed:
        return ()
    free = []
    if idx == 0:
        free.append('start')
    if idx == len(chain) - 1:
        free.append('end')
    return tuple(free)


# Pill label style — mirrors face_frame/dim_edit_overlay.py so the wall
# pills read as the same UI language as the bay-width labels.
PILL_FONT_SIZE = 12
PILL_PAD_X = 6
PILL_PAD_Y = 4
PILL_BG = (0.13, 0.13, 0.14, 0.85)
PILL_BORDER = (1.0, 1.0, 1.0, 0.25)
PILL_EDIT_BG = (0.20, 0.43, 0.70, 0.95)   # matches HUD active blue
PILL_TEXT = (0.95, 0.95, 0.95, 1.0)


def _draw_pill_rect(shader, rect, bg):
    """Filled quad + border for one pill label."""
    x, y, w, h = rect
    verts = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
    shader.uniform_float("color", bg)
    batch_for_shader(shader, 'TRI_FAN', {"pos": verts}).draw(shader)
    shader.uniform_float("color", PILL_BORDER)
    batch_for_shader(shader, 'LINE_LOOP', {"pos": verts}).draw(shader)


def _draw_wall_length_pills(op, region, rv3d):
    """Length pill on every wall while change_room_size idles. The pill
    being edited renders as a blue input field showing the typed value and
    a text cursor (an empty buffer shows the current length, i.e. what
    Enter would keep). Hidden during drags, which paint their own dims."""
    pills = op._compute_wall_pills(bpy.context)
    if not pills:
        return
    s = 1.0
    try:
        s = bpy.context.preferences.system.ui_scale
    except AttributeError:
        pass
    font_sz = PILL_FONT_SIZE * s
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    gpu.state.blend_set('ALPHA')
    edit_wall = getattr(op, '_pill_edit_wall', None)
    edit_name = edit_wall.name if edit_wall is not None else None
    for name, rect, text in pills:
        if name == edit_name:
            typed = getattr(op, '_typed_value', '')
            shown = (typed + "|") if typed else text
            blf.size(0, font_sz)
            tw = blf.dimensions(0, shown)[0]
            w = max(rect[2], tw + 2 * PILL_PAD_X * s)
            rect = (rect[0], rect[1], w, rect[3])
            _draw_pill_rect(shader, rect, PILL_EDIT_BG)
            text = shown
        else:
            _draw_pill_rect(shader, rect, PILL_BG)
        blf.size(0, font_sz)
        blf.color(0, *PILL_TEXT)
        blf.position(0, rect[0] + PILL_PAD_X * s, rect[1] + PILL_PAD_Y * s, 0)
        blf.draw(0, text)
    gpu.state.blend_set('NONE')


def _draw_change_room_size_highlight(op):
    """GPU draw callback: highlights the wall under the cursor (idle) or the
    wall currently being dragged (drag). During drag, also renders live
    dimension text: the signed offset near the dragged wall and each affected
    neighbor's new length. Runs in POST_PIXEL space so line width and text
    size stay consistent regardless of zoom."""
    region = getattr(op, 'region', None)
    if region is None or region.data is None:
        return
    rv3d = region.data
    drag_active = getattr(op, '_drag_active', False)
    wall_obj = getattr(op, '_drag_wall', None) if drag_active else getattr(op, '_hover_wall', None)
    if wall_obj is None or wall_obj.name not in bpy.data.objects:
        if not drag_active:
            _draw_wall_length_pills(op, region, rv3d)
        return

    # Highlight color + thickness
    if drag_active:
        color = (0.30, 0.85, 0.30, 0.95)  # green
        width = 5.0
    else:
        color = (1.00, 0.65, 0.15, 0.90)  # orange
        width = 4.0

    # Project the dragged/hovered wall's centerline to screen
    start_2d, end_2d = get_wall_endpoints(wall_obj)
    p1_3d = Vector((start_2d.x, start_2d.y, 0.02))
    p2_3d = Vector((end_2d.x,   end_2d.y,   0.02))
    p1 = view3d_utils.location_3d_to_region_2d(region, rv3d, p1_3d)
    p2 = view3d_utils.location_3d_to_region_2d(region, rv3d, p2_3d)
    if p1 is None or p2 is None:
        return

    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    gpu.state.blend_set('ALPHA')

    # --- Highlight line ---
    shader.uniform_float("color", color)
    gpu.state.line_width_set(width)
    batch = batch_for_shader(shader, 'LINES', {"pos": [(p1.x, p1.y), (p2.x, p2.y)]})
    batch.draw(shader)

    # --- Live dimensions during drag ---
    if drag_active:
        dim_color = (0.0, 0.85, 1.0, 0.95)  # cyan, matches HB5 style
        unit_settings = bpy.context.scene.unit_settings

        def _format_signed(value):
            s = units.unit_to_string(unit_settings, value)
            if value > 0 and not s.startswith('+'):
                s = '+' + s
            return s

        def _screen_perp_outward(start_3d, end_3d, outward_3d):
            """Return a unit screen-space vector perpendicular to the wall,
            pointing in the outward direction. None if degenerate."""
            s = view3d_utils.location_3d_to_region_2d(region, rv3d, start_3d)
            e = view3d_utils.location_3d_to_region_2d(region, rv3d, end_3d)
            if s is None or e is None:
                return None
            seg = e - s
            if seg.length < 2:
                return None
            seg_dir = seg.normalized()
            perp = Vector((-seg_dir.y, seg_dir.x))
            mid_3d = (start_3d + end_3d) * 0.5
            out_sample_3d = mid_3d + outward_3d * 0.1
            mid_s = view3d_utils.location_3d_to_region_2d(region, rv3d, mid_3d)
            out_s = view3d_utils.location_3d_to_region_2d(region, rv3d, out_sample_3d)
            if mid_s is not None and out_s is not None:
                out_screen = out_s - mid_s
                if out_screen.length > 1e-6 and out_screen.normalized().dot(perp) < 0:
                    perp = -perp
            return perp

        # Endpoint drag: length label, dragged-end marker, snap indicator.
        # (The body-drag offset/neighbor labels below self-skip in this mode
        # because their outward normals are None.)
        if getattr(op, '_drag_mode', 'BODY') == 'ENDPOINT':
            seg = p2 - p1
            if seg.length > 2:
                seg_dir = seg.normalized()
                perp = Vector((-seg_dir.y, seg_dir.x))
                mid = (p1 + p2) * 0.5
                if getattr(op, '_typing', False):
                    label_text = f"{getattr(op, '_typed_value', '')}_"
                else:
                    label_text = units.unit_to_string(
                        unit_settings, getattr(op, '_current_offset', 0.0))
                _draw_dim_text((mid + perp * 30).x, (mid + perp * 30).y,
                               label_text, dim_color)
            ep_screen = p2 if getattr(op, '_drag_endpoint', 'end') == 'end' else p1
            snap_hit = getattr(op, '_snap_hit', None)
            if snap_hit is not None:
                # Green marker while snapped; diamond = face snap (matches
                # the draw_walls indicator language), crosshair = corner.
                _draw_snap_point(ep_screen.x, ep_screen.y,
                                 (0.2, 1.0, 0.4, 0.95), 12, 8,
                                 diamond=(snap_hit[1] == 'face'))
            else:
                _draw_snap_point(ep_screen.x, ep_screen.y, dim_color, 9, 6)

        # Offset label near the dragged wall. While typing, show the typed
        # string with a trailing "_" cursor so the user sees their input
        # verbatim. Otherwise show the parsed/measured offset in scene units.
        offset = getattr(op, '_current_offset', 0.0)
        outward = getattr(op, '_drag_outward_normal', None)
        if outward is not None:
            perp = _screen_perp_outward(p1_3d, p2_3d, outward)
            if perp is not None:
                mid = (p1 + p2) * 0.5
                if getattr(op, '_typing', False):
                    label_text = f"{getattr(op, '_typed_value', '')}_"
                else:
                    label_text = _format_signed(offset)
                _draw_dim_text((mid + perp * 30).x, (mid + perp * 30).y,
                               label_text, dim_color)

        # Neighbor length labels
        for wall_attr, outward_attr in (('_drag_pred_wall', '_drag_pred_outward'),
                                         ('_drag_succ_wall', '_drag_succ_outward')):
            n_wall = getattr(op, wall_attr, None)
            n_out = getattr(op, outward_attr, None)
            if n_wall is None or n_out is None or n_wall.name not in bpy.data.objects:
                continue
            try:
                n_length = hb_types.GeoNodeWall(n_wall).get_input('Length')
            except Exception:
                continue
            n_start_2d, n_end_2d = get_wall_endpoints(n_wall)
            n_p1_3d = Vector((n_start_2d.x, n_start_2d.y, 0.02))
            n_p2_3d = Vector((n_end_2d.x,   n_end_2d.y,   0.02))
            n_s = view3d_utils.location_3d_to_region_2d(region, rv3d, n_p1_3d)
            n_e = view3d_utils.location_3d_to_region_2d(region, rv3d, n_p2_3d)
            if n_s is None or n_e is None:
                continue
            n_perp = _screen_perp_outward(n_p1_3d, n_p2_3d, n_out)
            if n_perp is None:
                continue
            n_mid = (n_s + n_e) * 0.5
            _draw_dim_text((n_mid + n_perp * 30).x, (n_mid + n_perp * 30).y,
                           units.unit_to_string(unit_settings, n_length), dim_color)

    # Idle: pills on all walls, plus the grabbable free-end marker
    if not drag_active:
        _draw_wall_length_pills(op, region, rv3d)
        hover_ep = getattr(op, '_hover_endpoint', None)
        if hover_ep is not None and hover_ep[0].name in bpy.data.objects:
            hs, he = get_wall_endpoints(hover_ep[0])
            hp = he if hover_ep[1] == 'end' else hs
            hp_screen = view3d_utils.location_3d_to_region_2d(
                region, rv3d, Vector((hp.x, hp.y, 0.02)))
            if hp_screen is not None:
                _draw_snap_point(hp_screen.x, hp_screen.y,
                                 (1.00, 0.65, 0.15, 0.95), 10, 7)

    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


class home_builder_walls_OT_change_room_size(bpy.types.Operator):
    """Modal operator: click+drag walls to resize a room. Within one modal
    session, the user can drag multiple walls; each left-click-press on a wall
    starts a drag, and left-click-release commits that drag. Esc/right-click
    cancels either the current drag (if dragging) or the whole session
    (if idle). Enter confirms and exits.

    Two drag modes:
    - BODY: grab a wall body and drag perpendicular (the original room-resize
      behavior; neighbors pivot/resize to follow).
    - ENDPOINT: grab a free end of an open chain and slide it along the wall's
      own axis (angle locked, only Length changes). The end snaps to other
      walls' face lines and endpoint alignments, which is how an interior wall
      gets butted cleanly against an exterior wall.

    Idle state also paints a clickable length pill on every wall
    (face_frame dim_edit_overlay styling): click, type a new length
    (placement grammar), Enter commits / Esc cancels. Open chains take the
    length directly (downstream walls translate along the constraint
    chain); closed loops solve the successor wall's perpendicular offset
    so the typed wall lands on the target length — same guards and miter
    recompute as a body drag."""

    bl_idname = "home_builder_walls.change_room_size"
    bl_label = "Change Room Size"
    bl_description = (
        "Click and drag walls to resize the room. Left-click a wall, drag "
        "perpendicular, release to commit. Drag a free wall end to change "
        "its length (snaps to other walls). Enter to confirm, Esc to cancel"
    )
    bl_options = {'UNDO'}

    # Session state
    _session_snapshot = None       # dict: snapshot of all walls at invoke
    _drag_active = False
    _drag_wall = None              # bpy.types.Object of wall being dragged
    _drag_origin = None            # Vector: world-space Z=0 click location
    _drag_outward_normal = None    # Vector: perpendicular outward direction
    _drag_snapshot = None          # dict: state at start of current drag
    _current_offset = 0.0
    _last_error = None
    _hover_wall = None             # bpy.types.Object under the cursor while idle
    _draw_handle = None            # POST_PIXEL GPU draw handler
    region = None                  # bpy.types.Region captured at invoke
    _drag_pred_wall = None         # affected predecessor (loop-wise) during drag
    _drag_succ_wall = None         # affected successor (loop-wise) during drag
    _drag_pred_outward = None      # outward normal of predecessor
    _drag_succ_outward = None      # outward normal of successor
    _typing = False                # numeric-input mode is active during drag
    _typed_value = ""              # accumulated keypresses for numeric input
    _typed_exited = False          # flag: next MOUSEMOVE should re-anchor drag origin
    _drag_mode = 'BODY'            # 'BODY' = perpendicular offset, 'ENDPOINT' = free-end drag
    _drag_endpoint = None          # 'start' or 'end' — which free end is being dragged
    _drag_fixed_pt = None          # Vector2: pinned opposite endpoint (world XY)
    _drag_axis_dir = None          # Vector2: unit vector, pinned end -> dragged end
    _drag_t_grab_offset = 0.0      # along-axis grab offset so the end doesn't jump to the cursor
    _endpoint_snap_candidates = None  # [(t, kind, Vector2)] precomputed at drag start
    _snap_hit = None               # (Vector2, kind) currently-engaged snap stop, for the indicator
    _hover_endpoint = None         # (wall_obj, 'start'|'end') free end under cursor while idle
    _pill_edit_wall = None         # wall whose length pill is being typed into (no drag active)

    @classmethod
    def poll(cls, context):
        return any('IS_WALL_BP' in o for o in context.scene.objects)

    # ---------- Snapshot / restore ----------

    @staticmethod
    def _snapshot_walls():
        snap = {}
        for obj in bpy.context.scene.objects:
            if 'IS_WALL_BP' in obj:
                gw = hb_types.GeoNodeWall(obj)
                snap[obj.name] = {
                    'length': gw.get_input('Length'),
                    'left_angle': gw.get_input('Left Angle'),
                    'right_angle': gw.get_input('Right Angle'),
                    'loc': (obj.location.x, obj.location.y, obj.location.z),
                    'rot_z': obj.rotation_euler.z,
                }
        return snap

    @staticmethod
    def _restore_walls(snap):
        for name, state in snap.items():
            obj = bpy.data.objects.get(name)
            if obj is None:
                continue
            gw = hb_types.GeoNodeWall(obj)
            gw.set_input('Length', state['length'])
            gw.set_input('Left Angle', state['left_angle'])
            gw.set_input('Right Angle', state['right_angle'])
            obj.location = state['loc']
            obj.rotation_euler.z = state['rot_z']

    # ---------- Cursor projection / wall picking ----------

    @staticmethod
    def _mouse_to_world_z0(context, event):
        """Project the mouse position onto the world Z=0 plane. Returns
        Vector or None if the projection is invalid (e.g. ray parallel)."""
        region = context.region
        rv3d = context.region_data
        if region is None or rv3d is None:
            return None
        co2d = (event.mouse_region_x, event.mouse_region_y)
        origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, co2d)
        direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, co2d)
        return intersect_line_plane(
            origin, origin + direction,
            Vector((0, 0, 0)), Vector((0, 0, 1)),
        )

    @staticmethod
    def _point_to_segment_distance_2d(p, a, b):
        ab = b - a
        ap = p - a
        ab_len2 = ab.length_squared
        if ab_len2 < 1e-8:
            return (p - a).length
        t = max(0.0, min(1.0, ab.dot(ap) / ab_len2))
        proj = a + t * ab
        return (p - proj).length

    def _find_wall_under_cursor(self, context, event):
        hit = self._mouse_to_world_z0(context, event)
        if hit is None:
            return None
        p = hit.xy
        best = None
        best_dist = 0.3  # meters; generous click tolerance
        for obj in context.scene.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            start_2d, end_2d = get_wall_endpoints(obj)
            d = self._point_to_segment_distance_2d(p, start_2d, end_2d)
            if d < best_dist:
                best_dist = d
                best = obj
        return best

    @staticmethod
    def _compute_outward_normal(wall_obj):
        """Compute the outward-facing perpendicular unit vector for wall_obj.
        Returns (Vector, is_closed) or (None, False) if the chain isn't found."""
        import math
        chain, idx, is_closed = get_wall_chain_info(wall_obj)
        if chain is None:
            return None, False
        rot = wall_obj.rotation_euler.z
        left_normal = Vector((-math.sin(rot), math.cos(rot), 0))
        if is_closed:
            pts = get_room_boundary_points(chain)
            if len(pts) >= 2 and (pts[0] - pts[-1]).length < 0.01:
                pts = pts[:-1]
            signed_area = 0.0
            m = len(pts)
            for i in range(m):
                p1 = pts[i]
                p2 = pts[(i + 1) % m]
                signed_area += p1.x * p2.y - p2.x * p1.y
            outward_sign = -1.0 if signed_area > 0 else 1.0
        else:
            outward_sign = 1.0
        return outward_sign * left_normal, is_closed

    # ---------- Endpoint (free-end) drags ----------

    def _find_free_endpoint_under_cursor(self, context, event):
        """Return (wall_obj, 'start'|'end') for the nearest free open-chain
        end within grab radius of the cursor, or None. Endpoint picking runs
        before wall-body picking so free ends stay grabbable even though they
        sit on the wall segment itself."""
        hit = self._mouse_to_world_z0(context, event)
        if hit is None:
            return None
        p = hit.xy
        best = None
        best_dist = ENDPOINT_GRAB_RADIUS
        for obj in context.scene.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            start_2d, end_2d = get_wall_endpoints(obj)
            for which, pt in (('start', start_2d), ('end', end_2d)):
                d = (p - pt).length
                if d < best_dist:
                    best_dist = d
                    best = (obj, which)
        if best is None:
            return None
        # Chain detection is the expensive part, so freeness is verified only
        # for the winning candidate rather than per wall in the loop above.
        if best[1] in _wall_free_endpoints(best[0]):
            return best
        return None

    def _build_endpoint_snap_candidates(self, wall_obj):
        """Precompute snap stops along the drag axis: t values (distance from
        the pinned end) where the dragged end would land on another wall's
        face line, plus alignments with other walls' endpoints that sit near
        the axis. Only the dragged wall changes during an endpoint drag, so
        this runs once at drag start."""
        cands = []
        fixed = self._drag_fixed_pt
        axis = self._drag_axis_dir
        for obj in bpy.context.scene.objects:
            if 'IS_WALL_BP' not in obj or obj is wall_obj:
                continue
            if not hb_house.same_level(obj, wall_obj):
                continue
            gw = hb_types.GeoNodeWall(obj)
            if not gw.has_modifier():
                continue
            e_len = gw.get_input('Length')
            e_thk = gw.get_input('Thickness')
            wm = obj.matrix_world
            ed = Vector((wm[0][0], wm[1][0])).normalized()
            ep = Vector((wm[0][1], wm[1][1])).normalized()
            eo = Vector((wm[0][3], wm[1][3]))
            # Face lines: back face at local Y=0, front face at Y=thickness
            for offset in (0.0, e_thk):
                base = eo + ep * offset
                denom = axis.x * ed.y - axis.y * ed.x
                if abs(denom) < 1e-10:
                    continue  # drag axis parallel to this face
                rel = base - fixed
                t = (rel.x * ed.y - rel.y * ed.x) / denom
                u = (rel.x * axis.y - rel.y * axis.x) / denom
                if t > ENDPOINT_MIN_LENGTH and -0.001 <= u <= e_len + 0.001:
                    cands.append((t, 'face', fixed + axis * t))
            # Corner alignments: project endpoints near the axis onto it
            e_start, e_end = get_wall_endpoints(obj)
            for pt in (e_start, e_end):
                rel = pt - fixed
                t = rel.dot(axis)
                if t <= ENDPOINT_MIN_LENGTH:
                    continue
                if (rel - axis * t).length <= ENDPOINT_PERP_TOL:
                    cands.append((t, 'endpoint', fixed + axis * t))
        return cands

    def _start_endpoint_drag(self, context, event, wall_obj, which):
        """Begin an angle-locked drag of a free wall end. The opposite end is
        pinned; the dragged end slides along the wall's own axis, changing
        Length only (a 'start' drag also translates the wall origin so the
        pinned end stays put). The wall never rotates, so miters and
        constraint targets are unaffected."""
        start_2d, end_2d = get_wall_endpoints(wall_obj)
        fixed, dragged = (start_2d, end_2d) if which == 'end' else (end_2d, start_2d)
        axis = dragged - fixed
        if axis.length < 1e-6:
            return False, "Wall has zero length"
        hit = self._mouse_to_world_z0(context, event)
        if hit is None:
            return False, "Cannot project cursor onto Z=0 plane"
        cur_len = hb_types.GeoNodeWall(wall_obj).get_input('Length')
        self._drag_snapshot = self._snapshot_walls()
        self._drag_wall = wall_obj
        self._drag_mode = 'ENDPOINT'
        self._drag_endpoint = which
        self._drag_fixed_pt = fixed
        self._drag_axis_dir = axis.normalized()
        self._drag_t_grab_offset = cur_len - (hit.xy - fixed).dot(self._drag_axis_dir)
        self._endpoint_snap_candidates = self._build_endpoint_snap_candidates(wall_obj)
        self._snap_hit = None
        self._drag_active = True
        self._current_offset = cur_len
        self._last_error = None
        return True, ""

    def _apply_endpoint_length(self, new_len):
        """Set the dragged wall's Length so its dragged end lands at
        fixed + axis * new_len. 'end' drags only change Length; 'start' drags
        also move the wall origin backward along the axis so the far end
        (and any successor constrained to it) stays pinned."""
        wall_obj = self._drag_wall
        hb_types.GeoNodeWall(wall_obj).set_input('Length', new_len)
        if self._drag_endpoint == 'start':
            new_start = self._drag_fixed_pt + self._drag_axis_dir * new_len
            wall_obj.location.x = new_start.x
            wall_obj.location.y = new_start.y
        self._current_offset = new_len

    def _update_endpoint_drag(self, context, event):
        hit = self._mouse_to_world_z0(context, event)
        if hit is None:
            return
        raw_t = (hit.xy - self._drag_fixed_pt).dot(self._drag_axis_dir)
        # If typing just exited, re-anchor the grab offset so the current
        # cursor position maps to the current (typed-then-kept) length.
        if self._typed_exited:
            self._drag_t_grab_offset = self._current_offset - raw_t
            self._typed_exited = False
        proposed = raw_t + self._drag_t_grab_offset
        # Engage the nearest precomputed snap stop within range
        self._snap_hit = None
        best = None
        for t, kind, pt in self._endpoint_snap_candidates:
            d = abs(t - proposed)
            if d <= ENDPOINT_SNAP_DIST and (best is None or d < best[0]):
                best = (d, t, kind, pt)
        if best is not None:
            proposed = best[1]
            self._snap_hit = (best[3], best[2])
        new_len = max(proposed, ENDPOINT_MIN_LENGTH)
        self._restore_walls(self._drag_snapshot)
        self._apply_endpoint_length(new_len)
        self._last_error = None

    def _baseline_offset(self):
        """The value _current_offset should return to at the drag baseline:
        0 for body drags (no offset), the snapshot length for endpoint
        drags and pill edits."""
        if (self._drag_mode == 'ENDPOINT' or self._pill_edit_wall is not None) \
                and self._drag_wall is not None \
                and self._drag_snapshot is not None:
            state = self._drag_snapshot.get(self._drag_wall.name)
            if state is not None:
                return state['length']
        return 0.0

    # ---------- Length pills ----------

    def _compute_wall_pills(self, context):
        """[(wall_name, rect, text)] for every wall's length pill; rect is
        (x, y, w, h) region-local, centered on the wall midpoint.
        Recomputed for both draw and click hit-test (the face_frame
        dim_edit_overlay pattern) so pixels and hits can't drift."""
        region = self.region
        if region is None or region.data is None:
            return []
        rv3d = region.data
        unit_settings = context.scene.unit_settings
        s = 1.0
        try:
            s = context.preferences.system.ui_scale
        except AttributeError:
            pass
        blf.size(0, PILL_FONT_SIZE * s)
        pills = []
        for obj in context.scene.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue
            gw = hb_types.GeoNodeWall(obj)
            if not gw.has_modifier():
                continue
            length = gw.get_input('Length')
            start_2d, end_2d = get_wall_endpoints(obj)
            mid = (start_2d + end_2d) * 0.5
            pt = view3d_utils.location_3d_to_region_2d(
                region, rv3d, Vector((mid.x, mid.y, 0.02)))
            if pt is None:
                continue
            text = units.unit_to_string(unit_settings, length)
            tw, th = blf.dimensions(0, text)
            w = tw + 2 * PILL_PAD_X * s
            h = th + 2 * PILL_PAD_Y * s
            rect = (pt.x - w / 2.0, pt.y - h / 2.0, w, h)
            if rect[0] + w < 0 or rect[0] > region.width:
                continue
            if rect[1] + h < 0 or rect[1] > region.height:
                continue
            pills.append((obj.name, rect, text))
        return pills

    def _find_pill_under_cursor(self, context, event):
        """Wall object whose length pill is under the cursor, or None."""
        mx, my = event.mouse_region_x, event.mouse_region_y
        for name, rect, _text in self._compute_wall_pills(context):
            x, y, w, h = rect
            if x <= mx <= x + w and y <= my <= y + h:
                obj = bpy.data.objects.get(name)
                if obj is not None:
                    return obj
        return None

    def _start_pill_edit(self, context, wall_obj):
        """Begin typing a new length for the clicked pill. Reuses the drag
        typing machinery (snapshot / typed buffer / live apply) with no
        drag active; Enter or click-away commits, Esc / right-click /
        empty-backspace cancels."""
        self._drag_snapshot = self._snapshot_walls()
        self._drag_wall = wall_obj
        self._pill_edit_wall = wall_obj
        self._current_offset = hb_types.GeoNodeWall(wall_obj).get_input('Length')
        self._last_error = None
        self._typing = True
        self._typed_value = ""

    def _apply_pill_length(self, wall_obj, new_len):
        """Drive wall_obj's length to new_len.

        Open chains: write Length directly — the constraint chain
        translates everything downstream rigidly, no angles change.

        Closed loops: a wall's length there isn't free; it is set by where
        its neighbors sit. Solve for the perpendicular offset d of the
        SUCCESSOR wall that makes this wall's length land on the target
        (|v + d*n| = target; for rectilinear rooms that is exactly 'slide
        the next wall over by the difference'), then apply it through
        offset_wall_perpendicular so the collapse/reversal guards, anchor
        translation and miter recompute all match a body drag.

        Returns (ok, msg)."""
        gw = hb_types.GeoNodeWall(wall_obj)
        chain, idx, is_closed = get_wall_chain_info(wall_obj)
        if chain is None or not is_closed:
            gw.set_input('Length', new_len)
            return True, ""
        succ_obj = chain[(idx + 1) % len(chain)]
        outward, _closed = self._compute_outward_normal(succ_obj)
        if outward is None:
            return False, "Next wall is not part of a detected chain"
        rot = wall_obj.rotation_euler.z
        cur_len = gw.get_input('Length')
        v = Vector((math.cos(rot) * cur_len, math.sin(rot) * cur_len, 0))
        vn = v.dot(outward)
        disc = vn * vn - v.length_squared + new_len * new_len
        if disc < 0.0:
            return False, "Length not reachable by moving the next wall"
        root = math.sqrt(disc)
        d1 = -vn + root
        d2 = -vn - root
        # Two geometric solutions; the smaller move is always the one the
        # user means (the other reverses this wall through its start).
        d = d1 if abs(d1) <= abs(d2) else d2
        if abs(d) < 1e-9:
            return True, ""
        return offset_wall_perpendicular(succ_obj, d)

    # ---------- Drag lifecycle ----------

    def _start_drag(self, context, event, wall_obj):
        outward, _is_closed = self._compute_outward_normal(wall_obj)
        if outward is None:
            return False, "Wall is not part of a detected chain"

        # Feasibility check via a tiny offset, immediately rolled back
        snap = self._snapshot_walls()
        ok, msg = offset_wall_perpendicular(wall_obj, 0.001)
        self._restore_walls(snap)
        if not ok:
            return False, msg

        hit = self._mouse_to_world_z0(context, event)
        if hit is None:
            return False, "Cannot project cursor onto Z=0 plane"

        # Identify the loop-adjacent neighbors that will have their lengths
        # adjusted, and cache their outward normals for the dim text.
        chain, idx, is_closed = get_wall_chain_info(wall_obj)
        n_walls = len(chain) if chain else 0
        pred_wall = None
        succ_wall = None
        if chain is not None:
            if is_closed:
                pred_wall = chain[(idx - 1) % n_walls]
                succ_wall = chain[(idx + 1) % n_walls]
            else:
                if idx > 0:
                    pred_wall = chain[idx - 1]
                if idx < n_walls - 1:
                    succ_wall = chain[idx + 1]
        pred_outward = self._compute_outward_normal(pred_wall)[0] if pred_wall else None
        succ_outward = self._compute_outward_normal(succ_wall)[0] if succ_wall else None

        self._drag_snapshot = self._snapshot_walls()
        self._drag_wall = wall_obj
        self._drag_outward_normal = outward
        self._drag_origin = hit
        self._drag_pred_wall = pred_wall
        self._drag_succ_wall = succ_wall
        self._drag_pred_outward = pred_outward
        self._drag_succ_outward = succ_outward
        self._drag_mode = 'BODY'
        self._drag_active = True
        self._current_offset = 0.0
        self._last_error = None
        return True, ""

    def _update_drag(self, context, event):
        hit = self._mouse_to_world_z0(context, event)
        if hit is None:
            return
        # If typing just exited, shift the drag origin so the current cursor
        # position corresponds to the current (typed-then-kept) offset. This
        # avoids a visual jump the next time the user moves the mouse.
        if self._typed_exited:
            self._drag_origin = hit - self._drag_outward_normal * self._current_offset
            self._typed_exited = False
        offset = (hit - self._drag_origin).dot(self._drag_outward_normal)
        # Always start from the drag's baseline snapshot before applying
        self._restore_walls(self._drag_snapshot)
        self._current_offset = offset
        self._last_error = None
        if abs(offset) > 1e-6:
            ok, msg = offset_wall_perpendicular(self._drag_wall, offset)
            if not ok:
                self._restore_walls(self._drag_snapshot)
                self._last_error = msg
                # Keep the displayed offset so the user sees why it failed

    def _commit_drag(self):
        self._drag_active = False
        self._drag_wall = None
        self._drag_origin = None
        self._drag_outward_normal = None
        self._drag_snapshot = None
        self._drag_pred_wall = None
        self._drag_succ_wall = None
        self._drag_pred_outward = None
        self._drag_succ_outward = None
        self._typing = False
        self._typed_value = ""
        self._typed_exited = False
        self._drag_mode = 'BODY'
        self._drag_endpoint = None
        self._drag_fixed_pt = None
        self._drag_axis_dir = None
        self._drag_t_grab_offset = 0.0
        self._endpoint_snap_candidates = None
        self._snap_hit = None
        self._pill_edit_wall = None
        self._current_offset = 0.0
        self._last_error = None

    def _cancel_drag(self):
        if self._drag_snapshot is not None:
            self._restore_walls(self._drag_snapshot)
        self._commit_drag()

    # ---------- Typed-input helpers ----------

    def _start_typing(self, char):
        """Enter typing mode with an initial character."""
        self._typing = True
        self._typed_value = char
        self._apply_typed_value_live()

    def _stop_typing(self):
        """Exit typing mode; the next mouse move will re-anchor drag origin
        so the wall doesn't jump to a new offset."""
        self._typing = False
        self._typed_value = ""
        self._typed_exited = True

    def _append_typed(self, char):
        self._typed_value += char
        self._apply_typed_value_live()

    def _backspace_typed(self):
        if self._typed_value:
            self._typed_value = self._typed_value[:-1]
            if self._typed_value:
                self._apply_typed_value_live()
            else:
                # Empty after backspace: restore baseline, stay in typing mode
                self._restore_walls(self._drag_snapshot)
                self._current_offset = self._baseline_offset()
                self._last_error = None
        else:
            # Already empty: exit typing mode (pill edits cancel outright —
            # there is no drag to fall back into)
            if self._pill_edit_wall is not None:
                self._cancel_drag()
                return
            self._stop_typing()
            self._restore_walls(self._drag_snapshot)
            self._current_offset = self._baseline_offset()
            self._last_error = None

    def _apply_typed_value_live(self):
        """Parse the current typed_value and apply it: perpendicular offset
        in BODY mode, absolute wall Length in ENDPOINT mode."""
        val = _crs_parse_distance(self._typed_value)
        self._restore_walls(self._drag_snapshot)
        self._snap_hit = None
        if val is None:
            # Unparseable partial input (e.g. just "-" or ".") — leave at baseline
            self._current_offset = self._baseline_offset()
            self._last_error = None
            return
        if self._pill_edit_wall is not None:
            if val < ENDPOINT_MIN_LENGTH:
                self._current_offset = self._baseline_offset()
                self._last_error = "Length must be positive"
                return
            ok, msg = self._apply_pill_length(self._drag_wall, val)
            if not ok:
                self._restore_walls(self._drag_snapshot)
                self._current_offset = self._baseline_offset()
                self._last_error = msg
                return
            self._current_offset = val
            self._last_error = None
            return
        if self._drag_mode == 'ENDPOINT':
            if val < ENDPOINT_MIN_LENGTH:
                self._current_offset = self._baseline_offset()
                self._last_error = "Length must be positive"
                return
            self._apply_endpoint_length(val)
            self._last_error = None
            return
        self._current_offset = val
        if abs(val) > 1e-6:
            ok, msg = offset_wall_perpendicular(self._drag_wall, val)
            if not ok:
                self._restore_walls(self._drag_snapshot)
                self._last_error = msg
                return
        self._last_error = None

    # ---------- UI feedback ----------

    def _update_header(self, context):
        area = context.area
        if area is None:
            return
        if self._typing:
            label = ("length" if (self._drag_mode == 'ENDPOINT'
                                  or self._pill_edit_wall is not None) else "offset")
            text = (f"Change Room Size — Typing {label}: {self._typed_value}_   |   "
                    "Enter: commit   |   Backspace: erase   |   Esc: stop typing")
        elif self._drag_active and self._drag_mode == 'ENDPOINT':
            msg = f"Length: {self._current_offset:.3f} m"
            if self._last_error:
                msg += f"   [{self._last_error}]"
            text = (f"Change Room Size — {msg}   |   "
                    "Release: commit drag   |   Type digits for exact length   |   Esc: cancel drag")
        elif self._drag_active:
            msg = f"Offset: {self._current_offset:+.3f} m"
            if self._last_error:
                msg += f"   [{self._last_error}]"
            text = (f"Change Room Size — {msg}   |   "
                    "Release: commit drag   |   Type digits for exact value   |   Esc: cancel drag")
        else:
            text = ("Change Room Size — click+drag a wall body or a free wall end   |   "
                    "Click a length pill to type   |   Enter: confirm   |   Esc: cancel all")
        area.header_text_set(text)

    def _cleanup(self, context):
        if context.area is not None:
            context.area.header_text_set(None)
        if context.window is not None:
            context.window.cursor_modal_restore()
        if self._draw_handle is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            except (ValueError, RuntimeError):
                pass
            self._draw_handle = None
        self._hover_wall = None
        self._hover_endpoint = None

    # ---------- Entry / event loop ----------

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            self.report({'ERROR'}, "Must be run from a 3D Viewport")
            return {'CANCELLED'}
        # Clear selection so Blender's selection outline doesn't compete with
        # the hover highlight.
        for obj in context.scene.objects:
            if obj.select_get():
                obj.select_set(False)
        context.view_layer.objects.active = None
        self._session_snapshot = self._snapshot_walls()
        self._drag_active = False
        self._drag_mode = 'BODY'
        self._current_offset = 0.0
        self._last_error = None
        self._hover_wall = None
        self._hover_endpoint = None
        self._pill_edit_wall = None
        self.region = context.region
        context.window.cursor_modal_set('SCROLL_XY')
        self._update_header(context)
        # Register the GPU draw handler for hover/drag highlighting
        if self._draw_handle is None:
            self._draw_handle = bpy.types.SpaceView3D.draw_handler_add(
                _draw_change_room_size_highlight, (self,), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if context.area is not None:
            context.area.tag_redraw()

        # Let Blender handle viewport navigation. We intentionally do NOT
        # pass through NUMPAD digits / period / minus / slash so they stay
        # available for typed input (matches the draw_walls convention).
        if event.type in {
            'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
            'WHEELINMOUSE', 'WHEELOUTMOUSE',
            'TRACKPADPAN', 'TRACKPADZOOM',
            'NUMPAD_PLUS', 'NUMPAD_ASTERIX',
            'HOME', 'NDOF_MOTION',
        }:
            return {'PASS_THROUGH'}

        if event.type == 'INBETWEEN_MOUSEMOVE':
            return {'RUNNING_MODAL'}

        # --- Typing mode (takes priority over mouse/drag handling) ---
        if self._typing and event.value == 'PRESS':
            if event.type in hb_placement.NUMBER_KEYS:
                self._append_typed(hb_placement.NUMBER_KEYS[event.type])
                self._update_header(context)
                return {'RUNNING_MODAL'}
            if event.type == 'BACK_SPACE':
                self._backspace_typed()
                self._update_header(context)
                return {'RUNNING_MODAL'}
            if event.type in {'RET', 'NUMPAD_ENTER'}:
                # Commit the drag at the currently-applied (typed) offset
                self._commit_drag()
                self._update_header(context)
                return {'RUNNING_MODAL'}
            if event.type == 'ESC':
                if self._pill_edit_wall is not None:
                    # Pill edit: Esc cancels the whole edit
                    self._cancel_drag()
                else:
                    # Exit typing only, stay in drag
                    self._stop_typing()
                self._update_header(context)
                return {'RUNNING_MODAL'}
            # Other keys fall through so the user can still pan/zoom etc.

        # --- MOUSEMOVE ---
        if event.type == 'MOUSEMOVE':
            if self._drag_active and not self._typing:
                if self._drag_mode == 'ENDPOINT':
                    self._update_endpoint_drag(context, event)
                else:
                    self._update_drag(context, event)
                self._update_header(context)
            elif not self._drag_active:
                self._hover_endpoint = self._find_free_endpoint_under_cursor(context, event)
                new_hover = self._find_wall_under_cursor(context, event)
                if new_hover is not self._hover_wall:
                    self._hover_wall = new_hover
            return {'RUNNING_MODAL'}

        # --- Start typing: digit / . / - / / pressed during drag ---
        if (self._drag_active and not self._typing
                and event.value == 'PRESS'
                and event.type in hb_placement.NUMBER_KEYS):
            self._start_typing(hb_placement.NUMBER_KEYS[event.type])
            self._update_header(context)
            return {'RUNNING_MODAL'}

        # --- LEFTMOUSE ---
        if event.type == 'LEFTMOUSE':
            if event.value == 'PRESS' and not self._drag_active:
                if self._typing and self._pill_edit_wall is not None:
                    # Click-away commits the pill edit at its applied value
                    self._commit_drag()
                    self._update_header(context)
                    return {'RUNNING_MODAL'}
                # Screen-space pill hits win, then free wall ends, then body
                pill_wall = self._find_pill_under_cursor(context, event)
                if pill_wall is not None:
                    self._start_pill_edit(context, pill_wall)
                    self._update_header(context)
                    return {'RUNNING_MODAL'}
                endpoint = self._find_free_endpoint_under_cursor(context, event)
                if endpoint is not None:
                    ok, msg = self._start_endpoint_drag(
                        context, event, endpoint[0], endpoint[1])
                    if not ok:
                        self.report({'WARNING'}, msg)
                    self._update_header(context)
                    return {'RUNNING_MODAL'}
                wall = self._find_wall_under_cursor(context, event)
                if wall is not None:
                    ok, msg = self._start_drag(context, event, wall)
                    if not ok:
                        self.report({'WARNING'}, msg)
                    self._update_header(context)
                return {'RUNNING_MODAL'}
            if event.value == 'RELEASE' and self._drag_active:
                self._commit_drag()
                self._update_header(context)
                return {'RUNNING_MODAL'}

        # --- ESC / RIGHTMOUSE (not typing — typing ESC handled above) ---
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            if self._pill_edit_wall is not None:
                # Right-click during a pill edit cancels just that edit
                self._cancel_drag()
                self._update_header(context)
                return {'RUNNING_MODAL'}
            if self._drag_active:
                self._cancel_drag()
                self._update_header(context)
                return {'RUNNING_MODAL'}
            if self._session_snapshot is not None:
                self._restore_walls(self._session_snapshot)
            self._cleanup(context)
            return {'CANCELLED'}

        # --- Enter (not typing) ---
        if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            if self._drag_active:
                self._commit_drag()
                self._update_header(context)
                return {'RUNNING_MODAL'}
            self._cleanup(context)
            return {'FINISHED'}

        return {'RUNNING_MODAL'}


class home_builder_walls_OT_add_floor(bpy.types.Operator):
    bl_idname = "home_builder_walls.add_floor"
    bl_label = "Add Floor"
    bl_description = "This will add a floor to the room based on the wall layout"
    bl_options = {'UNDO'}

    def create_floor_mesh(self,name, points):
        """Create a floor mesh from boundary points with thickness for boolean support."""
        
        mesh = bpy.data.meshes.new(name)
        obj = bpy.data.objects.new(name, mesh)
        
        bpy.context.collection.objects.link(obj)
        
        bm = bmesh.new()
        
        # If closed loop, remove duplicate closing point
        closed = is_closed_loop(points)
        if closed:
            points = points[:-1]
        
        # Add vertices at Z=0 (top surface)
        verts = [bm.verts.new(p) for p in points]
        bm.verts.ensure_lookup_table()
        
        # Create boundary edges
        edges = []
        for i in range(len(verts)):
            next_i = (i + 1) % len(verts)
            edge = bm.edges.new((verts[i], verts[next_i]))
            edges.append(edge)
        
        # Fill to create faces (handles non-convex shapes)
        bmesh.ops.triangle_fill(bm, use_beauty=True, use_dissolve=False, edges=edges)
        
        # Ensure all normals point upward (+Z) for consistent floor orientation
        bm.normal_update()
        for face in bm.faces:
            if face.normal.z < 0:
                face.normal_flip()
        
        # Extrude downward to give the floor thickness (needed for boolean cuts)
        floor_thickness = 0.01  # 10mm / ~3/8"
        top_faces = list(bm.faces)
        extrude_result = bmesh.ops.extrude_face_region(bm, geom=top_faces)
        extruded_verts = [g for g in extrude_result['geom'] if isinstance(g, bmesh.types.BMVert)]
        bmesh.ops.translate(bm, verts=extruded_verts, vec=Vector((0, 0, -floor_thickness)))
        
        # Recalculate normals outward on the solid
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.normal_update()

        # UV unwrap - planar projection from top down (X,Y -> U,V)
        uv_layer = bm.loops.layers.uv.new("UVMap")
        for face in bm.faces:
            for loop in face.loops:
                loop[uv_layer].uv = (loop.vert.co.x, loop.vert.co.y)
        
        bm.to_mesh(mesh)
        bm.free()
        
        return obj      

    def execute(self, context):
        chains = find_wall_chains()
        
        if not chains:
            self.report({'WARNING'}, "No connected walls found")
            return {'CANCELLED'}
        
        # Separate closed loops from open chains
        closed_chains = []
        open_chains = []
        for chain in chains:
            points = get_room_boundary_points(chain)
            if len(points) >= 3 and is_closed_loop(points):
                closed_chains.append((chain, points))
            else:
                open_chains.append(chain)
        
        floors_created = 0
        
        if closed_chains:
            # Closed loops exist — use only those (open chains are interior walls)
            for chain, points in closed_chains:
                name = "Floor" if floors_created == 0 else f"Floor.{floors_created:03d}"
                floor_obj = self.create_floor_mesh(name, points)
                floor_obj['IS_FLOOR_BP'] = True
                floors_created += 1
        else:
            # No closed loops — create bounding box floors from open chains
            # The open runs face one room together.
            for chain in ([w for c in open_chains for w in c],):
                points = open_walls_boundary(open_chains)
                if len(points) < 4:
                    continue

                name = "Floor" if floors_created == 0 else f"Floor.{floors_created:03d}"
                floor_obj = self.create_floor_mesh(name, points)
                floor_obj['IS_FLOOR_BP'] = True
                floors_created += 1
        
        if floors_created > 0:
            self.report({'INFO'}, f"Created {floors_created} floor(s)")
            return {'FINISHED'}
        else:
            self.report({'WARNING'}, "Could not create floor - insufficient wall data")
            return {'CANCELLED'}



class home_builder_walls_OT_add_ceiling(bpy.types.Operator):
    bl_idname = "home_builder_walls.add_ceiling"
    bl_label = "Add Ceiling"
    bl_description = "This will add a ceiling to the room based on the wall layout"
    bl_options = {'UNDO'}

    def create_ceiling_mesh(self, name, points, height):
        """Create a ceiling mesh from boundary points at the given height."""
        mesh = bpy.data.meshes.new(name)
        obj = bpy.data.objects.new(name, mesh)

        bpy.context.collection.objects.link(obj)

        bm = bmesh.new()

        # If closed loop, remove duplicate closing point
        closed = is_closed_loop(points)
        if closed:
            points = points[:-1]

        # Add vertices at ceiling height
        verts = [bm.verts.new(Vector((p.x, p.y, height))) for p in points]
        bm.verts.ensure_lookup_table()

        # Create boundary edges
        edges = []
        for i in range(len(verts)):
            next_i = (i + 1) % len(verts)
            edge = bm.edges.new((verts[i], verts[next_i]))
            edges.append(edge)

        # Fill to create faces
        bmesh.ops.triangle_fill(bm, use_beauty=True, use_dissolve=False, edges=edges)

        # Flip normals so they face downward (into the room)
        bmesh.ops.reverse_faces(bm, faces=bm.faces[:])

        # UV unwrap - planar projection from top down (X,Y -> U,V)
        uv_layer = bm.loops.layers.uv.new("UVMap")
        for face in bm.faces:
            for loop in face.loops:
                loop[uv_layer].uv = (loop.vert.co.x, loop.vert.co.y)

        bm.to_mesh(mesh)
        bm.free()

        return obj

    def execute(self, context):
        props = context.scene.home_builder
        ceiling_height = props.ceiling_height

        chains = find_wall_chains()

        if not chains:
            self.report({'WARNING'}, "No connected walls found")
            return {'CANCELLED'}

        # Separate closed loops from open chains
        closed_chains = []
        open_chains = []
        for chain in chains:
            points = get_room_boundary_points(chain)
            if len(points) >= 3 and is_closed_loop(points):
                closed_chains.append((chain, points))
            else:
                open_chains.append(chain)
        
        ceilings_created = 0
        
        if closed_chains:
            for chain, points in closed_chains:
                wall = hb_types.GeoNodeWall(chain[0])
                chain_height = wall.get_input('Height')
                if chain_height is None or chain_height == 0:
                    chain_height = ceiling_height

                name = "Ceiling" if ceilings_created == 0 else f"Ceiling.{ceilings_created:03d}"
                ceiling_obj = self.create_ceiling_mesh(name, points, chain_height)
                ceiling_obj['IS_CEILING_BP'] = True
                ceilings_created += 1
        else:
            # The open runs face one room together.
            for chain in ([w for c in open_chains for w in c],):
                points = open_walls_boundary(open_chains)
                if len(points) < 4:
                    continue

                wall = hb_types.GeoNodeWall(chain[0])
                chain_height = wall.get_input('Height')
                if chain_height is None or chain_height == 0:
                    chain_height = ceiling_height

                name = "Ceiling" if ceilings_created == 0 else f"Ceiling.{ceilings_created:03d}"
                ceiling_obj = self.create_ceiling_mesh(name, points, chain_height)
                ceiling_obj['IS_CEILING_BP'] = True
                ceilings_created += 1

        if ceilings_created > 0:
            self.report({'INFO'}, f"Created {ceilings_created} ceiling(s)")
            return {'FINISHED'}
        else:
            self.report({'WARNING'}, "Could not create ceiling - insufficient wall data")
            return {'CANCELLED'}


# Recessed-downlight model for Add Room Lights. Lights are downward-facing
# AREA discs (a can light), not point lights: point lights an inch under
# the ceiling blow out the drywall directly above them and throw hard
# shadows, which is what made the old defaults look harsh. Power is sized
# to the room by default so a small bath and a big kitchen both come out
# at the same brightness: watts per light scale with the floor area each
# light covers and with the square of the ceiling height (inverse-square
# falloff to the floor). LIGHT_WATTS_PER_M2 was tuned by eye in EEVEE /
# AgX at 8' ceilings on a full kitchen; ceiling-height rules of thumb
# (spacing = ceiling / 2, wall offset = spacing / 2) are the
# recessed-lighting standard.
#
# Downlights alone leave any surface that faces away from every fixture
# black -- there is no bounce off a black world. Real rooms are full of
# ambient fill, so the operator also gives a plain-color world a soft
# neutral background (never touching an HDRI / sky world).
LIGHT_WATTS_PER_M2 = 12.5
LIGHT_REFERENCE_CEILING = 2.4384   # 8'
LIGHT_MIN_WATTS = 8.0
LIGHT_MAX_WATTS = 400.0
AMBIENT_FILL_COLOR = (0.5, 0.5, 0.5, 1.0)
AMBIENT_FILL_STRENGTH = 0.45


def _apply_ambient_fill(scene):
    """Soft neutral world background for bounce-less renderers. Only when
    the world is a plain color (Background node with an unlinked Color);
    HDRI / sky setups from Setup World Lighting are left alone. Returns
    True if the world was changed."""
    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("World")
        scene.world = world
    world.use_nodes = True
    nt = world.node_tree
    bg = nt.nodes.get("Background")
    if bg is None:
        bg = next((n for n in nt.nodes if n.type == 'BACKGROUND'), None)
    if bg is None:
        bg = nt.nodes.new('ShaderNodeBackground')
        out = next((n for n in nt.nodes if n.type == 'OUTPUT_WORLD'), None)
        if out is None:
            out = nt.nodes.new('ShaderNodeOutputWorld')
        nt.links.new(bg.outputs['Background'], out.inputs['Surface'])
    if bg.inputs['Color'].is_linked:
        return False   # HDRI / sky texture drives it -- keep
    bg.inputs['Color'].default_value = AMBIENT_FILL_COLOR
    bg.inputs['Strength'].default_value = AMBIENT_FILL_STRENGTH
    return True


# A can directly over a tall or upper cabinet reads as a light sitting on
# the cabinet. Cans whose spot falls on (or just beside) a cabinet that
# reaches within LIGHT_HIGH_CABINET of the ceiling slide out into the room
# to LIGHT_CABINET_CLEAR in front of its face. Base cabinets keep theirs:
# a can over the counter is where it belongs.
LIGHT_HIGH_CABINET = 0.6096    # 24" below the ceiling
LIGHT_CABINET_CLEAR = 0.2032   # 8" in front of the face
LIGHT_CABINET_SIDE = 0.0762    # 3" past either end
LIGHT_MIN_APART = 0.3048       # merge cans pushed within 12" of another


def _high_cabinet_boxes(walls, ceiling_height):
    """[(start, along, into_room, u0, u1, v1)] for every cabinet hung on
    `walls` whose top is near the ceiling: its span along the wall and how
    far it comes out, measured from its built parts."""
    dg = bpy.context.evaluated_depsgraph_get()
    out = []
    for wall in walls:
        s, e = get_wall_endpoints(wall)
        if (e - s).length < 0.01:
            continue
        d = (e - s).normalized()
        n = Vector((d.y, -d.x))
        for cab in wall.children:
            if cab.name.lower().startswith('obj_'):
                continue
            us, vs, top = [], [], None
            for ob in [cab] + list(cab.children_recursive):
                if ob.type != 'MESH' or ob.hide_viewport:
                    continue
                ev = ob.evaluated_get(dg)
                for c in ev.bound_box:
                    w = ev.matrix_world @ Vector(c)
                    q = w.to_2d() - s
                    us.append(q.dot(d))
                    vs.append(q.dot(n))
                    top = w.z if top is None else max(top, w.z)
            if not us or top is None:
                continue
            if top < ceiling_height - LIGHT_HIGH_CABINET:
                continue
            if max(vs) - min(vs) < 0.05:
                continue
            side = n if sum(vs) >= 0.0 else -n
            reach = max(vs) if sum(vs) >= 0.0 else -min(vs)
            out.append((s, d, side, min(us), max(us), reach))
    return out


def clear_lights_of_cabinets(positions, walls, ceiling_height, boundary):
    """`positions` with any can over a tall / upper cabinet moved out in
    front of it; ones that end up outside `boundary` or on top of another
    are dropped."""
    boxes = _high_cabinet_boxes(walls, ceiling_height)
    if not boxes:
        return positions
    moved = []
    for pos in positions:
        p = Vector((pos.x, pos.y))
        for _pass in range(3):
            hit = False
            for s, d, side, u0, u1, reach in boxes:
                q = p - s
                u, v = q.dot(d), q.dot(side)
                if (u0 - LIGHT_CABINET_SIDE <= u <= u1 + LIGHT_CABINET_SIDE
                        and -0.05 <= v < reach + LIGHT_CABINET_CLEAR):
                    p = p + side * (reach + LIGHT_CABINET_CLEAR - v)
                    hit = True
            if not hit:
                break
        if len(boundary) >= 3 and not point_in_polygon(p, boundary):
            continue
        if any((p - m).length < LIGHT_MIN_APART for m in moved):
            continue
        moved.append(p)
    return moved


def _light_watts_for_room(area_m2, light_count, ceiling_height):
    """Per-light watts so the room reads evenly lit regardless of size."""
    if light_count <= 0:
        return LIGHT_MIN_WATTS
    height_scale = (max(ceiling_height, 1.0) / LIGHT_REFERENCE_CEILING) ** 2
    watts = LIGHT_WATTS_PER_M2 * area_m2 * height_scale / light_count
    return max(LIGHT_MIN_WATTS, min(LIGHT_MAX_WATTS, watts))


def _polygon_area(points):
    """Shoelace area of a closed 2D boundary (last point may repeat first)."""
    n = len(points)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        p = points[i]
        q = points[(i + 1) % n]
        area += p.x * q.y - q.x * p.y
    return abs(area) * 0.5


def _apply_light_color(light_data, kelvin, fallback_rgb):
    """Blackbody color via the native light temperature when the running
    Blender has it (4.4+), else the approximated RGB."""
    if hasattr(light_data, "use_temperature"):
        light_data.use_temperature = True
        light_data.temperature = kelvin
    else:
        light_data.color = fallback_rgb


class home_builder_walls_OT_add_room_lights(bpy.types.Operator):
    bl_idname = "home_builder_walls.add_room_lights"
    bl_label = "Add Room Lights"
    bl_description = ("Add recessed ceiling lights laid out and sized to "
                      "the room. The defaults are computed from the room; "
                      "just click OK")
    bl_options = {'UNDO'}

    light_spacing: bpy.props.FloatProperty(
        name="Light Spacing",
        description="Spacing between lights (defaults to half the ceiling height)",
        default=1.2192,  # 4 feet in meters
        min=0.3,
        max=3.0,
        unit='LENGTH'
    )  # type: ignore

    edge_offset: bpy.props.FloatProperty(
        name="Edge Offset",
        description="Distance from walls to the outer lights (defaults to half the spacing)",
        default=0.6096,  # 2 feet in meters
        min=0.15,
        max=1.5,
        unit='LENGTH'
    )  # type: ignore

    auto_power: bpy.props.BoolProperty(
        name="Size Power to Room",
        description="Compute each light's power from the room's floor area, "
                    "light count, and ceiling height so the room is evenly lit",
        default=True
    )  # type: ignore

    light_power: bpy.props.FloatProperty(
        name="Light Power",
        description="Power of each light in watts (when not sized automatically)",
        default=60.0,
        min=1.0,
        max=2000.0,
        unit='POWER'
    )  # type: ignore

    light_temperature: bpy.props.FloatProperty(
        name="Color Temperature",
        description="Light color temperature in Kelvin (3000 warm, 3500 "
                    "soft white, 4000 neutral)",
        default=3500.0,
        min=2000.0,
        max=6500.0
    )  # type: ignore

    light_size: bpy.props.FloatProperty(
        name="Fixture Size",
        description="Diameter of each downlight; larger = softer shadows",
        default=0.15,  # 6" can
        min=0.02,
        max=1.0,
        unit='LENGTH'
    )  # type: ignore

    light_spread: bpy.props.FloatProperty(
        name="Beam Spread",
        description="Beam angle of each downlight; narrower makes pools of "
                    "light and wall scallops, wider is flatter",
        default=math.radians(120.0),
        min=math.radians(30.0),
        max=math.radians(180.0),
        subtype='ANGLE'
    )  # type: ignore

    ceiling_offset: bpy.props.FloatProperty(
        name="Ceiling Offset",
        description="Distance below ceiling to place lights",
        default=0.0254,  # 1 inch
        min=0.0,
        max=0.3,
        unit='LENGTH'
    )  # type: ignore

    ambient_fill: bpy.props.BoolProperty(
        name="Ambient Fill",
        description="Give a plain-color world a soft neutral background so "
                    "surfaces facing away from the lights are not black. "
                    "HDRI / sky worlds are never changed",
        default=True
    )  # type: ignore

    # Filled in by invoke so draw() can show the computed watts.
    _room_area = 0.0
    _room_lights = 0
    _room_ceiling = LIGHT_REFERENCE_CEILING

    def calculate_light_grid(self,boundary_points, min_spacing=1.2, edge_offset=0.6):
        """
        Calculate optimal light positions for a room.
        
        Args:
            boundary_points: List of 2D vectors defining room boundary
            min_spacing: Minimum spacing between lights in meters
            edge_offset: Distance from walls in meters
        
        Returns:
            List of 2D Vector positions for lights
        """

        xs = [p.x for p in boundary_points]
        ys = [p.y for p in boundary_points]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        
        width = max_x - min_x
        depth = max_y - min_y
        
        usable_width = width - (2 * edge_offset)
        usable_depth = depth - (2 * edge_offset)
        
        # Ensure at least 1 light
        num_x = max(1, int(usable_width / min_spacing) + 1)
        num_y = max(1, int(usable_depth / min_spacing) + 1)
        
        spacing_x = usable_width / max(1, num_x - 1) if num_x > 1 else 0
        spacing_y = usable_depth / max(1, num_y - 1) if num_y > 1 else 0
        
        positions = []
        start_x = min_x + edge_offset
        start_y = min_y + edge_offset
        
        for i in range(num_x):
            for j in range(num_y):
                if num_x == 1:
                    x = (min_x + max_x) / 2
                else:
                    x = start_x + i * spacing_x
                
                if num_y == 1:
                    y = (min_y + max_y) / 2
                else:
                    y = start_y + j * spacing_y
                
                pos = Vector((x, y))
                if point_in_polygon(pos, boundary_points):
                    positions.append(pos)
        
        return positions

    def kelvin_to_rgb(self,temperature):
        """Convert color temperature in Kelvin to RGB values."""
        # Attempt approximation of blackbody radiation curve
        temp = temperature / 100.0
        
        # Red
        if temp <= 66:
            red = 255
        else:
            red = temp - 60
            red = 329.698727446 * (red ** -0.1332047592)
            red = max(0, min(255, red))
        
        # Green
        if temp <= 66:
            green = temp
            green = 99.4708025861 * math.log(green) - 161.1195681661
        else:
            green = temp - 60
            green = 288.1221695283 * (green ** -0.0755148492)
        green = max(0, min(255, green))
        
        # Blue
        if temp >= 66:
            blue = 255
        elif temp <= 19:
            blue = 0
        else:
            blue = temp - 10
            blue = 138.5177312231 * math.log(blue) - 305.0447927307
            blue = max(0, min(255, blue))
        
        return (red / 255.0, green / 255.0, blue / 255.0)


    def create_room_lights(self, light_positions, height, light_power=60,
                           light_temperature=3500):
        """
        Create downward-facing area (disc) lights at the specified positions.

        Args:
            light_positions: List of 2D Vector positions
            height: Z height for lights
            light_power: Power in watts
            light_temperature: Color temperature in Kelvin

        Returns:
            List of created light objects
        """

        lights = []

        # Create or get scene-specific collection for lights
        scene = bpy.context.scene
        light_collection_name = f"{scene.name} - Lights"
        if light_collection_name not in bpy.data.collections:
            light_collection = bpy.data.collections.new(light_collection_name)
            scene.collection.children.link(light_collection)
        else:
            light_collection = bpy.data.collections[light_collection_name]
            # Ensure it's linked to the current scene
            if light_collection.name not in scene.collection.children:
                scene.collection.children.link(light_collection)

        fallback_color = self.kelvin_to_rgb(light_temperature)

        for i, pos in enumerate(light_positions):
            # A disc area light with its default orientation already
            # points straight down (-Z), like a recessed can. One-sided,
            # so the ceiling above it gets bounce only -- no hot spot.
            light_data = bpy.data.lights.new(name=f"Room_Light_{i:03d}", type='AREA')
            light_data.shape = 'DISK'
            light_data.size = self.light_size
            light_data.spread = self.light_spread
            light_data.energy = light_power
            _apply_light_color(light_data, light_temperature, fallback_color)

            # Create light object
            light_obj = bpy.data.objects.new(name=f"Room_Light_{i:03d}", object_data=light_data)
            light_obj.location = (pos.x, pos.y, height)

            # Link to collection
            light_collection.objects.link(light_obj)

            # Mark as room light
            light_obj['IS_ROOM_LIGHT'] = True

            lights.append(light_obj)

        return lights

    def _room_chains(self):
        """[(chain, boundary_points)] for every room: closed loops when
        any exist, else bounding boxes around open chains."""
        chains = find_wall_chains()
        if not chains:
            return []
        closed_chains = []
        open_chains = []
        for chain in chains:
            points = get_room_boundary_points(chain)
            if len(points) >= 3 and is_closed_loop(points):
                closed_chains.append((chain, points))
            else:
                open_chains.append(chain)
        if closed_chains:
            return closed_chains
        use_chains = []
        # The open runs face one room together.
        if not open_chains:
            return []
        for chain in ([w for c in open_chains for w in c],):
            points = open_walls_boundary(open_chains)
            if len(points) < 4:
                continue
            use_chains.append((chain, points))
        return use_chains

    def _refresh_room_stats(self):
        """Total floor area, light count at the current spacing, and the
        (first room's) ceiling height -- what auto power is sized from."""
        area = 0.0
        count = 0
        ceiling = LIGHT_REFERENCE_CEILING
        for i, (chain, points) in enumerate(self._room_chains()):
            if i == 0:
                try:
                    ceiling = hb_types.GeoNodeWall(chain[0]).get_input('Height')
                except Exception:
                    pass
            area += _polygon_area(points)
            count += len(self.calculate_light_grid(
                points, min_spacing=self.light_spacing,
                edge_offset=self.edge_offset))
        self._room_area = area
        self._room_lights = count
        self._room_ceiling = ceiling

    def _auto_watts(self):
        return _light_watts_for_room(self._room_area, self._room_lights,
                                     self._room_ceiling)

    def invoke(self, context, event):
        # Recessed-lighting rules of thumb from the ceiling height:
        # spacing = ceiling / 2, wall offset = spacing / 2. Recomputed on
        # every invoke so a room change gives fresh defaults.
        chains = self._room_chains()
        if chains:
            try:
                ceiling = hb_types.GeoNodeWall(chains[0][0][0]).get_input('Height')
            except Exception:
                ceiling = LIGHT_REFERENCE_CEILING
            self.light_spacing = max(0.6, min(1.8, ceiling / 2.0))
            self.edge_offset = max(0.15, min(1.5, self.light_spacing / 2.0))
        self._refresh_room_stats()
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=350)

    def draw(self, context):
        layout = self.layout
        # Spacing edits change the light count, which changes auto watts.
        self._refresh_room_stats()

        box = layout.box()
        box.label(text="Light Placement", icon='LIGHT')
        col = box.column(align=True)
        col.prop(self, 'light_spacing')
        col.prop(self, 'edge_offset')
        col.prop(self, 'ceiling_offset')
        col.label(text=f"{self._room_lights} light(s) over "
                       f"{self._room_area:.1f} m²")

        box = layout.box()
        box.label(text="Light Properties", icon='OUTLINER_OB_LIGHT')
        col = box.column(align=True)
        col.prop(self, 'auto_power')
        if self.auto_power:
            col.label(text=f"≈ {self._auto_watts():.0f} W per light",
                      icon='BLANK1')
        else:
            col.prop(self, 'light_power')
        col.prop(self, 'light_temperature')
        col.prop(self, 'light_size')
        col.prop(self, 'light_spread')
        col.prop(self, 'ambient_fill')

    def execute(self, context):
        use_chains = self._room_chains()
        if not use_chains:
            self.report({'WARNING'}, "No connected walls found")
            return {'CANCELLED'}

        self._refresh_room_stats()
        watts = self._auto_watts() if self.auto_power else self.light_power
        if self.ambient_fill:
            _apply_ambient_fill(context.scene)

        total_lights = 0

        for chain, points in use_chains:

            # Get ceiling height from first wall in chain
            wall = hb_types.GeoNodeWall(chain[0])
            ceiling_height = wall.get_input('Height')

            # Calculate light positions
            light_positions = self.calculate_light_grid(
                points,
                min_spacing=self.light_spacing,
                edge_offset=self.edge_offset
            )

            light_positions = clear_lights_of_cabinets(
                light_positions, chain, ceiling_height, points)

            if not light_positions:
                continue

            # Create lights
            lights = self.create_room_lights(
                light_positions,
                height=ceiling_height - self.ceiling_offset,
                light_power=watts,
                light_temperature=self.light_temperature
            )

            total_lights += len(lights)

        if total_lights > 0:
            self.report({'INFO'}, f"Created {total_lights} light(s) at {watts:.0f} W")
            return {'FINISHED'}
        else:
            self.report({'WARNING'}, "No closed wall loops found for light placement")
            return {'CANCELLED'}



class home_builder_walls_OT_delete_room_lights(bpy.types.Operator):
    bl_idname = "home_builder_walls.delete_room_lights"
    bl_label = "Delete All Room Lights"
    bl_description = "Remove all room lights from the scene"
    bl_options = {'UNDO'}

    def execute(self, context):
        light_objects = [obj for obj in context.scene.objects if obj.get('IS_ROOM_LIGHT')]

        if not light_objects:
            self.report({'WARNING'}, "No room lights found")
            return {'CANCELLED'}

        count = len(light_objects)
        for obj in light_objects:
            light_data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if light_data and light_data.users == 0:
                bpy.data.lights.remove(light_data)

        # Remove empty lights collection (check both old and new naming)
        scene = context.scene
        for col_name in [f"{scene.name} - Lights", "Room Lights"]:
            if col_name in bpy.data.collections:
                col = bpy.data.collections[col_name]
                if len(col.objects) == 0:
                    if col.name in scene.collection.children:
                        scene.collection.children.unlink(col)
                    bpy.data.collections.remove(col)

        self.report({'INFO'}, f"Deleted {count} room light(s)")
        return {'FINISHED'}


class home_builder_walls_OT_update_room_lights(bpy.types.Operator):
    bl_idname = "home_builder_walls.update_room_lights"
    bl_label = "Update Room Lights"
    bl_description = "Update properties of all room lights"
    bl_options = {'UNDO'}

    light_power: bpy.props.FloatProperty(
        name="Light Power",
        description="Power of each light in watts",
        default=200.0,
        min=10.0,
        max=2000.0,
        unit='POWER'
    )  # type: ignore

    light_temperature: bpy.props.FloatProperty(
        name="Color Temperature",
        description="Light color temperature in Kelvin",
        default=3000.0,
        min=2000.0,
        max=6500.0
    )  # type: ignore

    light_radius: bpy.props.FloatProperty(
        name="Shadow Softness",
        description="Light source radius for shadow softness",
        default=0.1,
        min=0.0,
        max=1.0,
        unit='LENGTH'
    )  # type: ignore

    def kelvin_to_rgb(self, temperature):
        temp = temperature / 100.0
        if temp <= 66:
            red = 255
        else:
            red = temp - 60
            red = 329.698727446 * (red ** -0.1332047592)
            red = max(0, min(255, red))
        if temp <= 66:
            green = temp
            green = 99.4708025861 * math.log(green) - 161.1195681661
        else:
            green = temp - 60
            green = 288.1221695283 * (green ** -0.0755148492)
        green = max(0, min(255, green))
        if temp >= 66:
            blue = 255
        elif temp <= 19:
            blue = 0
        else:
            blue = temp - 10
            blue = 138.5177312231 * math.log(blue) - 305.0447927307
            blue = max(0, min(255, blue))
        return (red / 255.0, green / 255.0, blue / 255.0)

    def invoke(self, context, event):
        # Initialize from existing lights
        light_objects = [obj for obj in context.scene.objects if obj.get('IS_ROOM_LIGHT')]
        if not light_objects:
            self.report({'WARNING'}, "No room lights found")
            return {'CANCELLED'}

        # Read current values from first light
        first_light = light_objects[0].data
        self.light_power = first_light.energy
        # Area (disc) room lights carry their softness in size; older
        # point-light rooms in shadow_soft_size.
        if first_light.type == 'AREA':
            self.light_radius = first_light.size / 2.0
        else:
            self.light_radius = first_light.shadow_soft_size
        if getattr(first_light, "use_temperature", False):
            self.light_temperature = first_light.temperature

        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=350)

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Light Properties", icon='OUTLINER_OB_LIGHT')
        col = box.column(align=True)
        col.prop(self, 'light_power')
        col.prop(self, 'light_temperature')
        col.prop(self, 'light_radius')

    def execute(self, context):
        light_objects = [obj for obj in context.scene.objects if obj.get('IS_ROOM_LIGHT')]

        if not light_objects:
            self.report({'WARNING'}, "No room lights found")
            return {'CANCELLED'}

        color = self.kelvin_to_rgb(self.light_temperature)

        for obj in light_objects:
            obj.data.energy = self.light_power
            _apply_light_color(obj.data, self.light_temperature, color)
            if obj.data.type == 'AREA':
                obj.data.size = self.light_radius * 2.0
            else:
                obj.data.shadow_soft_size = self.light_radius

        self.report({'INFO'}, f"Updated {len(light_objects)} room light(s)")
        return {'FINISHED'}


class home_builder_walls_OT_update_wall_height(bpy.types.Operator):
    bl_idname = "home_builder_walls.update_wall_height"
    bl_label = "Update Wall Height"
    bl_description = "Update wall heights for walls matching the current wall type"

    def execute(self, context):
        props = context.scene.home_builder
        wall_type = props.wall_type
        count = 0

        for obj in context.scene.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue

            # Match walls by their stored type (fall back to Exterior for untagged walls)
            obj_type = obj.get('WALL_TYPE', 'Exterior')
            if obj_type != wall_type:
                continue

            wall = hb_types.GeoNodeWall(obj)
            if not wall.has_modifier():
                continue
            if wall_type in {'Exterior', 'Interior'}:
                wall.set_input('Height', props.ceiling_height)
            elif wall_type == 'Half':
                wall.set_input('Height', props.half_wall_height)
            elif wall_type == 'Railing':
                wall.set_input('Height', props.railing_height)
            elif wall_type in hb_wall_graph.ROOM_ONLY_WALLS:
                wall.set_input('Height', DIVIDER_HEIGHT)
            elif wall_type == 'Fake':
                wall.set_input('Height', props.fake_wall_height)
            # set_input writes the modifier input value directly, which
            # doesn't notify the depsgraph -- tag the wall so the
            # viewport re-evaluates now instead of on the next view move.
            obj.update_tag()
            count += 1

        if count and context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'}, f"Updated height on {count} {wall_type} wall(s)")
        return {'FINISHED'}


class home_builder_walls_OT_update_wall_thickness(bpy.types.Operator):
    bl_idname = "home_builder_walls.update_wall_thickness"
    bl_label = "Update Wall Thickness"
    bl_description = "Update wall thickness for walls matching the current wall type"

    def execute(self, context):
        props = context.scene.home_builder
        wall_type = props.wall_type
        count = 0
        tees = capture_tees(context.scene)

        for obj in context.scene.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            if not hb_house.on_active_level(obj, context):
                continue

            obj_type = obj.get('WALL_TYPE', 'Exterior')
            if obj_type != wall_type:
                continue

            wall = hb_types.GeoNodeWall(obj)
            if not wall.has_modifier():
                continue
            if wall_type == 'Exterior':
                wall.set_input('Thickness', props.exterior_wall_thickness)
            elif wall_type in {'Interior', 'Half'}:
                wall.set_input('Thickness', props.interior_wall_thickness)
            elif wall_type == 'Railing':
                wall.set_input('Thickness', props.railing_thickness)
            elif wall_type in hb_wall_graph.ROOM_ONLY_WALLS:
                wall.set_input('Thickness', DIVIDER_THICKNESS)
            elif wall_type == 'Fake':
                wall.set_input('Thickness', units.inch(0.75))
            fit_openings_to_wall(obj)
            # See update_wall_height: direct modifier writes need an
            # explicit depsgraph tag to show up without a view move.
            obj.update_tag()
            count += 1

        if count:
            restore_tees(tees, context.scene)
            # A miter angle is worked out from BOTH walls' thickness, so
            # changing thickness on one type of wall leaves every corner
            # it makes with another type mitered for the old figure. The
            # whole scene is re-mitered rather than just the walls that
            # changed: the wall on the other side of each corner did not
            # change and still needs its own angle worked out again.
            update_all_wall_miters()
        if count and context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'}, f"Updated thickness on {count} {wall_type} wall(s)")
        return {'FINISHED'}



class home_builder_walls_OT_reverse_walls(bpy.types.Operator):
    """Swap the front and back faces of this wall and the walls joined to it"""
    bl_idname = "home_builder_walls.reverse_walls"
    bl_label = "Reverse Wall Direction"
    bl_description = ("Turn this wall and the walls joined to it so their "
                      "front faces are where their back faces were, for a "
                      "room drawn counterclockwise. The walls and everything "
                      "on them stay where they are")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj is not None and bool(obj.get('IS_WALL_BP'))

    def execute(self, context):
        run = wall_facing.run_of(context.scene, context.object)
        problem = wall_facing.why_not(context.scene, run)
        if problem:
            self.report({'WARNING'}, "Walls not reversed. " + problem)
            return {'CANCELLED'}
        wall_facing.reverse_in_place(context.scene, run)
        if context.area is not None:
            context.area.tag_redraw()
        self.report({'INFO'}, "%d wall%s reversed" % (
            len(run), "" if len(run) == 1 else "s"))
        return {'FINISHED'}


class home_builder_walls_OT_update_wall_miters(bpy.types.Operator):
    """Recalculate every wall corner from the walls that are actually there"""
    bl_idname = "home_builder_walls.update_wall_miters"
    bl_label = "Recalculate Wall Corners"
    bl_description = ("Pull together the corners of this room that have come "
                      "a little apart, then recalculate the mitered ends on "
                      "every wall. Ends that no longer meet another wall go "
                      "back to square")
    bl_options = {'UNDO'}

    def execute(self, context):
        joined = 0
        try:
            joined = rejoin_loose_wall_ends(context.scene)
        except Exception as exc:
            print(f"Home Builder: wall ends not rejoined ({exc})")
        if joined:
            context.view_layer.update()
        update_all_wall_miters()
        if context.area is not None:
            context.area.tag_redraw()
        gaps = []
        for scene in bpy.data.scenes:
            try:
                gaps.extend(open_wall_corners(scene))
            except Exception as exc:
                print(f"Home Builder: open corners not checked ({exc})")
        if gaps:
            self.report({'WARNING'},
                        "%d corner%s still apart (by %.2f in). The wall "
                        "lengths and angles don't close the room: change "
                        "a wall's length so the walls meet, then Fix "
                        "Corners again" % (
                            len(gaps), "" if len(gaps) == 1 else "s",
                            max(gaps) / units.inch(1)))
        elif joined:
            self.report({'INFO'}, "Rejoined %d wall corner%s and recalculated "
                        "wall corners" % (joined, "" if joined == 1 else "s"))
        else:
            self.report({'INFO'}, "Recalculated wall corners")
        return {'FINISHED'}




class home_builder_walls_OT_setup_world_lighting(bpy.types.Operator):
    bl_idname = "home_builder_walls.setup_world_lighting"
    bl_label = "Setup World Lighting"
    bl_description = "Setup world environment lighting using HDRI or Sky texture"
    bl_options = {'REGISTER', 'UNDO'}
    
    lighting_type: bpy.props.EnumProperty(
        name="Lighting Type",
        items=[
            ('HDRI', 'HDRI Environment', 'Use an HDRI image for environment lighting'),
            ('SKY', 'Sky Texture', 'Use a procedural sky texture'),
        ],
        default='HDRI'
    )  # type: ignore
    
    hdri_choice: bpy.props.EnumProperty(
        name="HDRI",
        items=[
            ('studio.exr', 'Studio', 'Clean studio lighting'),
            ('interior.exr', 'Interior', 'Interior room lighting'),
            ('courtyard.exr', 'Courtyard', 'Outdoor courtyard'),
            ('forest.exr', 'Forest', 'Forest environment'),
            ('city.exr', 'City', 'Urban environment'),
            ('sunrise.exr', 'Sunrise', 'Warm sunrise lighting'),
            ('sunset.exr', 'Sunset', 'Golden sunset lighting'),
            ('night.exr', 'Night', 'Night time lighting'),
        ],
        default='studio.exr'
    )  # type: ignore
    
    hdri_strength: bpy.props.FloatProperty(
        name="Strength",
        description="Brightness of the environment",
        default=1.0,
        min=0.0,
        max=10.0
    )  # type: ignore
    
    hdri_rotation: bpy.props.FloatProperty(
        name="Rotation",
        description="Rotate the environment horizontally",
        default=0.0,
        min=0.0,
        max=360.0,
        subtype='ANGLE'
    )  # type: ignore
    
    # Sky texture options
    sky_type: bpy.props.EnumProperty(
        name="Sky Type",
        items=[
            ('PREETHAM', 'Preetham', 'Simple sky model'),
            ('HOSEK_WILKIE', 'Hosek/Wilkie', 'More accurate sky model'),
            ('SINGLE_SCATTERING', 'Single Scattering', 'Realistic atmospheric scattering'),
            ('MULTIPLE_SCATTERING', 'Multiple Scattering', 'Most realistic atmospheric scattering'),
        ],
        default='MULTIPLE_SCATTERING'
    )  # type: ignore
    
    sun_elevation: bpy.props.FloatProperty(
        name="Sun Elevation",
        description="Angle of the sun above the horizon",
        default=0.7854,  # 45 degrees
        min=0.0,
        max=1.5708,  # 90 degrees
        subtype='ANGLE'
    )  # type: ignore
    
    sun_rotation: bpy.props.FloatProperty(
        name="Sun Rotation",
        description="Horizontal rotation of the sun",
        default=0.0,
        min=0.0,
        max=6.2832,  # 360 degrees
        subtype='ANGLE'
    )  # type: ignore
    
    sky_strength: bpy.props.FloatProperty(
        name="Strength",
        description="Brightness of the sky",
        default=1.0,
        min=0.0,
        max=10.0
    )  # type: ignore

    def get_hdri_path(self):
        """Get path to Blender's bundled HDRI files"""
        blender_dir = os.path.dirname(bpy.app.binary_path)
        version = f"{bpy.app.version[0]}.{bpy.app.version[1]}"
        hdri_path = os.path.join(blender_dir, version, "datafiles", "studiolights", "world")
        return hdri_path

    def setup_hdri(self, context):
        """Setup HDRI environment lighting"""
        world = context.scene.world
        if not world:
            world = bpy.data.worlds.new("World")
            context.scene.world = world
        
        world.use_nodes = True
        nodes = world.node_tree.nodes
        links = world.node_tree.links
        
        # Clear existing nodes
        nodes.clear()
        
        # Create nodes
        output = nodes.new(type='ShaderNodeOutputWorld')
        output.location = (400, 0)
        
        background = nodes.new(type='ShaderNodeBackground')
        background.location = (200, 0)
        background.inputs['Strength'].default_value = self.hdri_strength
        
        env_tex = nodes.new(type='ShaderNodeTexEnvironment')
        env_tex.location = (-200, 0)
        
        tex_coord = nodes.new(type='ShaderNodeTexCoord')
        tex_coord.location = (-600, 0)
        
        mapping = nodes.new(type='ShaderNodeMapping')
        mapping.location = (-400, 0)
        mapping.inputs['Rotation'].default_value[2] = self.hdri_rotation
        
        # Load HDRI image
        hdri_path = os.path.join(self.get_hdri_path(), self.hdri_choice)
        if os.path.exists(hdri_path):
            img = bpy.data.images.load(hdri_path, check_existing=True)
            env_tex.image = img
        else:
            self.report({'WARNING'}, f"HDRI file not found: {hdri_path}")
            return False
        
        # Connect nodes
        links.new(tex_coord.outputs['Generated'], mapping.inputs['Vector'])
        links.new(mapping.outputs['Vector'], env_tex.inputs['Vector'])
        links.new(env_tex.outputs['Color'], background.inputs['Color'])
        links.new(background.outputs['Background'], output.inputs['Surface'])
        
        return True

    def setup_sky(self, context):
        """Setup procedural sky texture"""
        world = context.scene.world
        if not world:
            world = bpy.data.worlds.new("World")
            context.scene.world = world
        
        world.use_nodes = True
        nodes = world.node_tree.nodes
        links = world.node_tree.links
        
        # Clear existing nodes
        nodes.clear()
        
        # Create nodes
        output = nodes.new(type='ShaderNodeOutputWorld')
        output.location = (400, 0)
        
        background = nodes.new(type='ShaderNodeBackground')
        background.location = (200, 0)
        background.inputs['Strength'].default_value = self.sky_strength
        
        sky_tex = nodes.new(type='ShaderNodeTexSky')
        sky_tex.location = (-100, 0)
        sky_tex.sky_type = self.sky_type
        sky_tex.sun_elevation = self.sun_elevation
        sky_tex.sun_rotation = self.sun_rotation
        
        # Connect nodes
        links.new(sky_tex.outputs['Color'], background.inputs['Color'])
        links.new(background.outputs['Background'], output.inputs['Surface'])
        
        return True

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=350)

    def draw(self, context):
        layout = self.layout
        
        layout.prop(self, "lighting_type", expand=True)
        
        layout.separator()
        
        if self.lighting_type == 'HDRI':
            box = layout.box()
            box.label(text="HDRI Settings", icon='WORLD')
            col = box.column(align=True)
            col.prop(self, "hdri_choice", text="Environment")
            col.prop(self, "hdri_strength")
            col.prop(self, "hdri_rotation")
        else:
            box = layout.box()
            box.label(text="Sky Settings", icon='LIGHT_SUN')
            col = box.column(align=True)
            col.prop(self, "sky_type")
            col.prop(self, "sun_elevation")
            col.prop(self, "sun_rotation")
            col.prop(self, "sky_strength")

    def execute(self, context):
        if self.lighting_type == 'HDRI':
            if self.setup_hdri(context):
                self.report({'INFO'}, f"Setup HDRI environment: {self.hdri_choice}")
            else:
                return {'CANCELLED'}
        else:
            if self.setup_sky(context):
                self.report({'INFO'}, f"Setup {self.sky_type} sky texture")
            else:
                return {'CANCELLED'}
        
        return {'FINISHED'}


class home_builder_walls_OT_apply_wall_material(bpy.types.Operator):
    bl_idname = "home_builder_walls.apply_wall_material"
    bl_label = "Apply Wall Material"
    bl_description = "Apply the wall material to all walls in the scene"
    bl_options = {'UNDO'}

    def execute(self, context):
        props = context.scene.home_builder
        mat = props.wall_material
        if not mat:
            self.report({'WARNING'}, "No wall material selected")
            return {'CANCELLED'}
        
        material_inputs = [
            'Top Surface', 'Bottom Surface',
            'Inside Face', 'Outside Face',
            'Left Edge', 'Right Edge',
        ]
        wall_count = 0
        for obj in context.scene.objects:
            if obj.get('IS_WALL_BP'):
                wall = hb_types.GeoNodeWall(obj)
                for input_name in material_inputs:
                    wall.set_input(input_name, mat)
                wall_count += 1
        
        self.report({'INFO'}, f"Applied material to {wall_count} wall(s)")
        return {'FINISHED'}




def _soffit_props():
    """Settings the Add Soffit and Soffit Prompts dialogs share."""
    from .. import hb_soffit
    length = dict(unit='LENGTH', precision=4)
    return {
        'height': bpy.props.FloatProperty(
            name="Height", description="Soffit height (drop below the ceiling)",
            default=units.inch(12), min=units.inch(1), max=units.inch(48), **length),
        'depth': bpy.props.FloatProperty(
            name="Depth", description="Soffit depth from the wall face",
            default=units.inch(13), min=units.inch(1), max=units.inch(60), **length),
        'start': bpy.props.FloatProperty(
            name="Start", description="Distance from the wall's start (left end) to the soffit",
            default=0.0, min=0.0, **length),
        'length': bpy.props.FloatProperty(
            name="Length", description="Soffit length. 0 runs it to the wall's end and follows the wall length",
            default=0.0, min=0.0, **length),
        'left_end': bpy.props.EnumProperty(
            name="Left End", items=[(i, n, "") for i, n in hb_soffit.END_TYPES],
            description="Left end: Square, Mitered to meet the next wall's soffit, "
                        "or Angled (45 degree corner front)"),
        'right_end': bpy.props.EnumProperty(
            name="Right End", items=[(i, n, "") for i, n in hb_soffit.END_TYPES],
            description="Right end: Square, Mitered to meet the next wall's soffit, "
                        "or Angled (45 degree corner front)"),
        'left_corner': bpy.props.FloatProperty(
            name="Left Corner Size", description="Angled end: where the angled front starts, measured from the corner",
            default=units.inch(24), min=units.inch(1), **length),
        'right_corner': bpy.props.FloatProperty(
            name="Right Corner Size", description="Angled end: where the angled front starts, measured from the corner",
            default=units.inch(24), min=units.inch(1), **length),
    }


_SOFFIT_KEYS = ('height', 'depth', 'start', 'length', 'left_end', 'right_end',
                'left_corner', 'right_corner')


def _draw_soffit_props(op, layout):
    col = layout.column(align=True)
    col.use_property_split = True
    col.use_property_decorate = False
    col.prop(op, "height")
    col.prop(op, "depth")
    col.separator()
    col.prop(op, "start")
    col.prop(op, "length", text="Length (0 = to Wall End)")
    col.separator()
    col.prop(op, "left_end")
    if op.left_end == 'ANGLED':
        col.prop(op, "left_corner")
    col.prop(op, "right_end")
    if op.right_end == 'ANGLED':
        col.prop(op, "right_corner")


def _soffit_settings(op):
    return {'soffit_' + k: getattr(op, k) for k in _SOFFIT_KEYS}


class home_builder_walls_OT_add_soffit(bpy.types.Operator):
    """Add a soffit to the selected walls"""
    bl_idname = "home_builder_walls.add_soffit"
    bl_label = "Add Soffit"
    bl_description = "Add a soffit to the selected wall(s)"
    bl_options = {'UNDO'}
    __annotations__ = _soffit_props()

    @classmethod
    def poll(cls, context):
        for obj in context.selected_objects:
            if obj.get('IS_WALL_BP'):
                return True
        obj = context.active_object
        return bool(obj and obj.get('IS_WALL_BP'))

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        _draw_soffit_props(self, self.layout)

    def collect_selected_walls(self, context):
        walls = []
        seen = set()
        sources = list(context.selected_objects)
        if context.active_object and context.active_object not in sources:
            sources.append(context.active_object)
        for obj in sources:
            if obj.get('IS_WALL_BP') and obj.name not in seen:
                seen.add(obj.name)
                walls.append(obj)
        return walls

    def create_soffit(self, context, wall_obj):
        from .. import hb_soffit
        return hb_soffit.create(context, wall_obj, _soffit_settings(self))

    def execute(self, context):
        from .. import hb_soffit
        walls = self.collect_selected_walls(context)
        if not walls:
            self.report({'WARNING'}, "No walls selected")
            return {'CANCELLED'}
        added = 0
        skipped = 0
        for wall_obj in walls:
            # A second soffit over the same stretch of wall is a double
            # click, not a design; soffits over other stretches are fine.
            same = any(hb_soffit.is_soffit(c)
                       and abs(hb_soffit.get(c, 'soffit_start') - self.start) < 1e-4
                       and abs(hb_soffit.get(c, 'soffit_length') - self.length) < 1e-4
                       for c in wall_obj.children)
            if same:
                skipped += 1
                continue
            self.create_soffit(context, wall_obj)
            added += 1
        msg = f"Added {added} soffit{'s' if added != 1 else ''}"
        if skipped:
            msg += f" ({skipped} wall{'s' if skipped != 1 else ''} already had one there)"
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class home_builder_walls_OT_soffit_prompts(bpy.types.Operator):
    """Edit the selected soffit's dimensions"""
    bl_idname = "home_builder_walls.soffit_prompts"
    bl_label = "Soffit Prompts"
    bl_description = "Edit the soffit's size, start, length and end cuts"
    bl_options = {'UNDO'}
    __annotations__ = _soffit_props()

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return bool(obj and obj.get('IS_SOFFIT_BP'))

    def invoke(self, context, event):
        from .. import hb_soffit
        obj = context.active_object
        for k in _SOFFIT_KEYS:
            setattr(self, k, hb_soffit.get(obj, 'soffit_' + k))
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        _draw_soffit_props(self, self.layout)

    def execute(self, context):
        from .. import hb_soffit
        obj = context.active_object
        for key, value in _soffit_settings(self).items():
            obj[key] = value
        hb_soffit.rebuild(obj)
        return {'FINISHED'}


class home_builder_walls_OT_delete_soffit(bpy.types.Operator):
    """Delete the selected soffit"""
    bl_idname = "home_builder_walls.delete_soffit"
    bl_label = "Delete Soffit"
    bl_description = "Delete the selected soffit"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return bool(obj and obj.get('IS_SOFFIT_BP'))

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh is not None and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
        return {'FINISHED'}


def _settle_all_depsgraphs():
    """Re-evaluate every scene's view layers after objects are removed.

    Other scenes (sheets, views) can instance the removed objects through
    their collections. The viewport's batch cache walks those scenes'
    dependency graphs on the next redraw, and one still pointing at a
    freed object crashes there, so each graph is rebuilt right away.
    """
    for scene in bpy.data.scenes:
        for view_layer in scene.view_layers:
            try:
                view_layer.update()
            except Exception as exc:
                print(f"[walls] depsgraph settle skipped "
                      f"{scene.name}/{view_layer.name}: {exc}")


class home_builder_walls_OT_delete_wall(bpy.types.Operator):
    """Delete selected walls and properly disconnect from adjacent walls"""
    bl_idname = "home_builder_walls.delete_wall"
    bl_label = "Delete Wall"
    bl_description = "Delete the selected wall(s), removing all children and disconnecting from adjacent walls"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        for obj in context.selected_objects:
            if obj.get('IS_WALL_BP'):
                return True
            if obj.parent and obj.parent.get('IS_WALL_BP'):
                return True
        obj = context.active_object
        if obj and obj.get('IS_WALL_BP'):
            return True
        if obj and obj.parent and obj.parent.get('IS_WALL_BP'):
            return True
        return False

    def get_wall_bp(self, obj):
        """Get the wall base point object."""
        if obj.get('IS_WALL_BP'):
            return obj
        if obj.parent and obj.parent.get('IS_WALL_BP'):
            return obj.parent
        return None

    def collect_selected_wall_bps(self, context):
        """Return a list of unique wall BP objects from the current selection."""
        wall_bps = []
        seen = set()
        sources = list(context.selected_objects)
        if context.active_object and context.active_object not in sources:
            sources.append(context.active_object)
        for obj in sources:
            wall_bp = self.get_wall_bp(obj)
            if wall_bp is not None and wall_bp.name not in seen:
                seen.add(wall_bp.name)
                wall_bps.append(wall_bp)
        return wall_bps

    def _delete_single_wall(self, wall_bp):
        """Delete one wall, disconnect neighbors, and return (left, right)
        adjacent walls (which may have been deleted earlier in the batch)."""
        wall = hb_types.GeoNodeWall(wall_bp)

        # Find connected walls before we start deleting
        left_wall = wall.get_connected_wall('left')
        right_wall = wall.get_connected_wall('right')

        # Handle right wall (next wall constrained to our obj_x)
        if right_wall:
            # Store world location before removing constraint
            right_world_loc = right_wall.obj.matrix_world.translation.copy()

            # Remove the COPY_LOCATION constraint from right wall
            for con in right_wall.obj.constraints:
                if con.type == 'COPY_LOCATION' and con.target == wall.obj_x:
                    right_wall.obj.constraints.remove(con)
                    break

            # Set location to stored world location
            right_wall.obj.location = right_world_loc

        # Handle left wall (our wall is constrained to left wall's obj_x)
        if left_wall:
            # Clear the connected_object reference on the left wall's obj_x
            if left_wall.obj_x:
                left_wall.obj_x.home_builder.connected_object = None

        # Collect all objects to delete (wall bp + all children recursively)
        objects_to_delete = set()
        objects_to_delete.add(wall_bp)
        for child in wall_bp.children_recursive:
            objects_to_delete.add(child)

        # One batch removal instead of an object-by-object loop, so the
        # dependency graphs are rebuilt once for the whole set.
        bpy.data.batch_remove(list(objects_to_delete))

        return left_wall, right_wall

    def execute(self, context):
        wall_bps = self.collect_selected_wall_bps(context)
        if not wall_bps:
            self.report({'WARNING'}, "No wall selected")
            return {'CANCELLED'}

        # Deselect all once before deleting so per-wall ops do not fight selection
        bpy.ops.object.select_all(action='DESELECT')

        deleted_count = 0
        for wall_bp in wall_bps:
            # Wall may have been removed indirectly (shouldn't happen for top-level
            # wall BPs, but be defensive).
            if wall_bp.name not in bpy.data.objects:
                continue
            self._delete_single_wall(wall_bp)
            deleted_count += 1

        # Re-work the junctions of every surviving wall: taking a wall out
        # opens its neighbours' corners, the far side of a closed room's
        # seam, and any T that landed on it.
        if deleted_count:
            refresh_wall_junctions(context.scene)
            _settle_all_depsgraphs()

        if deleted_count == 1:
            self.report({'INFO'}, "Wall deleted")
        else:
            self.report({'INFO'}, f"{deleted_count} walls deleted")
        return {'FINISHED'}



# ---------------------------------------------------------------------
# Split Wall
# ---------------------------------------------------------------------

# Wall inputs the split leaves to the new wall's own length and to the
# junction pass; every other input (height, thickness, end height,
# surfaces...) is copied.
_SPLIT_SKIP_INPUTS = {'Length', 'Left Angle', 'Right Angle',
                      'Left Extension', 'Right Extension'}
# Wall tags that say what kind of wall it is (copied to the new piece).
_SPLIT_COPY_KEYS = ('WALL_TYPE', 'IS_HALF_WALL', 'IS_FAKE_WALL', 'IS_RAILING',
                    'IS_ROOM_DIVIDER', 'IS_PORCH_EDGE', hb_house.LEVEL_KEY)
_SPLIT_MIN = 0.0254   # neither piece may be shorter than this


def _wall_mod(obj):
    mod = obj.modifiers.get(obj.home_builder.mod_name)
    if mod is None:
        for m in obj.modifiers:
            if m.type == 'NODES' and m.node_group is not None:
                return m
    return mod


def _child_x_range(wall_obj, child):
    """Wall-local X span of a wall child (its evaluated cage, or its
    meshes), or None."""
    inv = wall_obj.matrix_world.inverted()
    dg = bpy.context.evaluated_depsgraph_get()
    xs = []
    for ob in [child] + list(child.children_recursive):
        if ob.type not in {'MESH', 'CURVE'}:
            continue
        try:
            ev = ob.evaluated_get(dg)
            m = ob.matrix_world
            xs.extend((inv @ (m @ Vector(c))).x for c in ev.bound_box)
        except Exception:
            continue
        if ob is child and xs:
            break
    if not xs:
        x = (inv @ child.matrix_world.translation).x
        return (x, x)
    return (min(xs), max(xs))


def wall_openings(wall_obj):
    """(child, x0, x1) for the doors, windows and openings on a wall,
    left to right."""
    out = []
    for ch in wall_obj.children:
        if ch.get('IS_ENTRY_DOOR_BP') or ch.get('IS_WINDOW_BP'):
            x0, x1 = _child_x_range(wall_obj, ch)
            out.append((ch, x0, x1))
    out.sort(key=lambda t: t[1])
    return out


def _new_wall_like(wall):
    """A new GeoNodeWall with ``wall``'s inputs, tags and collections."""
    src = wall.obj
    new = hb_types.GeoNodeWall()
    new.create(src.name.split('.')[0] or "Wall")
    smod, nmod = _wall_mod(src), _wall_mod(new.obj)
    if smod is not None and nmod is not None:
        if smod.node_group is not None and nmod.node_group is not smod.node_group:
            # Same node group (an arc / extension upgrade lives on it).
            nmod.node_group = smod.node_group
        # Names first: setting an input can rebuild the interface, which
        # frees the items a live iterator is walking.
        names = [item.name for item in smod.node_group.interface.items_tree
                 if getattr(item, 'in_out', '') == 'INPUT'
                 and item.name not in _SPLIT_SKIP_INPUTS
                 and item.bl_socket_idname != 'NodeSocketGeometry']
        for name in names:
            try:
                new.set_input(name, wall.get_input(name))
            except Exception:  # noqa: BLE001 -- an input it can't carry
                pass
    for key in _SPLIT_COPY_KEYS:
        if key in src:
            new.obj[key] = src[key]
    from .. import hb_assemblies
    if hb_assemblies.ASSEMBLY_KEY in src:
        new.obj[hb_assemblies.ASSEMBLY_KEY] = src[hb_assemblies.ASSEMBLY_KEY]
    new.obj.display_type = src.display_type
    new.obj.hide_render = src.hide_render
    new.obj.color = src.color
    for slot_src, slot in zip(src.material_slots, new.obj.material_slots):
        slot.material = slot_src.material
    # Into the original's collections in this scene (its room / level),
    # out of the scene root the create linked it to. Collections other
    # scenes draw the wall through are theirs to update.
    scene = bpy.context.scene
    mine = {scene.collection, *scene.collection.children_recursive}
    homes = [c for c in src.users_collection if c in mine]
    for ob in (new.obj, new.obj_x):
        for c in homes:
            if ob.name not in c.objects:
                c.objects.link(ob)
        for c in list(ob.users_collection):
            if c not in homes:
                c.objects.unlink(ob)
    return new


def split_wall(wall_obj, at):
    """Split a straight wall ``at`` metres from its start into two walls
    joined end to start, the way drawn walls join. The original keeps the
    first part (and its name); the new wall takes the rest, along with
    the products, openings and cutters standing on it and the wall that
    followed. Returns the new wall object."""
    wall = hb_types.GeoNodeWall(wall_obj)
    if abs(hb_types.wall_arc_angle(wall_obj)) > 1e-5:
        raise ValueError("A curved wall can't be split")
    length = float(wall.get_input('Length'))
    if not (_SPLIT_MIN <= at <= length - _SPLIT_MIN):
        raise ValueError("The split must leave at least an inch of wall "
                         "on each side")
    bpy.context.view_layer.update()
    # What moves: wall children past the split by their middle, except
    # the length helper and drawing annotations (pages redraw those).
    movers = []
    for ch in wall_obj.children:
        if ch is wall.obj_x or ch.get('obj_x') or ch.get('IS_2D_ANNOTATION'):
            continue
        x0, x1 = _child_x_range(wall_obj, ch)
        if (x0 + x1) / 2.0 > at:
            movers.append(ch)
    worlds = {ch.name: ch.matrix_world.copy() for ch in movers}
    # Each hole goes to the piece(s) its cutter overlaps: an opening the
    # split runs through is cut in both.
    eps = 1e-4
    holes = []
    for mod in wall_obj.modifiers:
        if mod.type != 'BOOLEAN' or mod.object is None:
            continue
        x0, x1 = _child_x_range(wall_obj, mod.object)
        holes.append((mod.name, x0 < at - eps, x1 > at + eps))

    new = _new_wall_like(wall)
    new.set_input('Length', length - at)
    new.obj.rotation_euler = wall_obj.rotation_euler.copy()
    new.obj.location = wall_obj.matrix_world @ Vector((at, 0.0, 0.0))

    # Re-chain: whatever followed the wall now follows the new piece.
    old_x = wall.obj_x
    after = old_x.home_builder.connected_object
    for ob in bpy.data.objects:
        if ob.get('IS_WALL_BP') and ob is not new.obj:
            for con in ob.constraints:
                if con.type == 'COPY_LOCATION' and con.target == old_x:
                    con.target = new.obj_x
    new.obj_x.home_builder.connected_object = after
    old_x.home_builder.connected_object = None
    wall.set_input('Length', at)
    new.connect_to_wall(wall)
    bpy.context.view_layer.update()

    for ch in movers:
        ch.parent = new.obj
        ch.matrix_parent_inverse.identity()
        ch.matrix_world = worlds[ch.name]
    for name, on_first, on_second in holes:
        mod = wall_obj.modifiers.get(name)
        if mod is None:
            continue
        if on_second:
            nm = new.obj.modifiers.new(name=mod.name, type='BOOLEAN')
            nm.operation = mod.operation
            nm.object = mod.object
            nm.solver = mod.solver
        if not on_first:
            wall_obj.modifiers.remove(mod)
    bpy.context.view_layer.update()
    refresh_wall_junctions(bpy.context.scene, hb_house.level_of(wall_obj))
    return new.obj


class home_builder_walls_OT_split_wall(bpy.types.Operator):
    """Split the wall into two walls joined end to start: at a distance
    from its start, or on each side of a door, window or opening"""
    bl_idname = "home_builder_walls.split_wall"
    bl_label = "Split Wall"
    bl_description = ("Split this wall into separate walls that stay joined: "
                      "at a distance from its start, or on each side of an "
                      "opening. Cabinets and openings go with the piece they "
                      "stand on")
    bl_options = {'REGISTER', 'UNDO'}

    def _opening_items(self, context):
        items = [('NONE', "None", "")]
        wall = _split_target(context)
        if wall is not None:
            for ch, _x0, _x1 in wall_openings(wall):
                items.append((ch.name, ch.name, ""))
        return items

    mode: bpy.props.EnumProperty(
        name="Split",
        items=[('DISTANCE', "At a Distance",
                "Split once, this far from the wall's start"),
               ('OPENING', "Around an Opening",
                "Split on each side of a door, window or opening")],
        default='DISTANCE')
    distance: bpy.props.FloatProperty(
        name="Distance", subtype='DISTANCE', min=0.0,
        description="Where to split, measured from the wall's start")
    opening: bpy.props.EnumProperty(name="Opening", items=_opening_items)

    @classmethod
    def poll(cls, context):
        wall = _split_target(context)
        return (wall is not None
                and abs(hb_types.wall_arc_angle(wall)) < 1e-5)

    def invoke(self, context, event):
        wall = _split_target(context)
        length = float(hb_types.GeoNodeWall(wall).get_input('Length'))
        self.distance = length / 2.0
        ops = wall_openings(wall)
        self.mode = 'DISTANCE'
        if ops:
            self.opening = ops[0][0].name
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        layout = self.layout
        wall = _split_target(context)
        layout.prop(self, "mode", expand=True)
        if self.mode == 'DISTANCE':
            layout.prop(self, "distance")
        else:
            layout.prop(self, "opening")
        if wall is not None:
            length = float(hb_types.GeoNodeWall(wall).get_input('Length'))
            units_s = context.scene.unit_settings
            layout.label(text="Wall is " + bpy.utils.units.to_string(
                units_s.system, 'LENGTH', length, precision=2) + " long")

    def execute(self, context):
        wall = _split_target(context)
        if wall is None:
            self.report({'WARNING'}, "Select a wall")
            return {'CANCELLED'}
        try:
            if self.mode == 'DISTANCE':
                split_wall(wall, self.distance)
                self.report({'INFO'}, "Wall split in two")
            else:
                hit = [t for t in wall_openings(wall)
                       if t[0].name == self.opening]
                if not hit:
                    self.report({'WARNING'}, "This wall has no such opening")
                    return {'CANCELLED'}
                _ch, x0, x1 = hit[0]
                length = float(hb_types.GeoNodeWall(wall).get_input('Length'))
                pieces = 1
                # Right side first: the original keeps everything left of
                # it, so the left split's distance still holds.
                if x1 < length - _SPLIT_MIN:
                    split_wall(wall, x1)
                    pieces += 1
                if x0 > _SPLIT_MIN:
                    split_wall(wall, x0)
                    pieces += 1
                if pieces == 1:
                    self.report({'INFO'}, "The opening spans the whole wall")
                    return {'CANCELLED'}
                self.report({'INFO'}, f"Wall split into {pieces} walls")
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        _settle_all_depsgraphs()
        return {'FINISHED'}


def _split_target(context):
    obj = context.object
    while obj is not None and not obj.get('IS_WALL_BP'):
        obj = obj.parent
    if obj is None or _wall_mod(obj) is None:
        return None
    return obj


# Custom-prop marker stamped on every object that "Hide Wall" or
# "Isolate Selected Walls" hides, so "Show All Walls" can restore
# EXACTLY those objects without disturbing anything the user hid
# manually -- or, critically, anything the product logic keeps hidden
# (cutters, disabled partitions, construction helpers under a cabinet).
ISOLATE_HIDDEN_TAG = 'HB_ISOLATED_HIDDEN'


def _in_view_layer(context, obj):
    """hide_set / hide_get only work on objects in the active view layer.
    Wall children can live in excluded collections or other scenes'
    collections (drawing annotations parented to the wall), and
    hide_set raises on those."""
    return context.view_layer.objects.get(obj.name) is obj


class home_builder_walls_OT_hide_wall(bpy.types.Operator):
    """Hide the selected wall and all its children"""
    bl_idname = "home_builder_walls.hide_wall"
    bl_label = "Hide Wall"
    bl_description = "Hide the selected wall and all of its children"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj and obj.get('IS_WALL_BP'):
            return True
        if obj and obj.parent and obj.parent.get('IS_WALL_BP'):
            return True
        return False

    def execute(self, context):
        wall_bps = set()
        for obj in context.selected_objects:
            if obj.get('IS_WALL_BP'):
                wall_bps.add(obj)
            elif obj.parent and obj.parent.get('IS_WALL_BP'):
                wall_bps.add(obj.parent)

        for wall_bp in wall_bps:
            for obj in [wall_bp] + list(wall_bp.children_recursive):
                if not _in_view_layer(context, obj):
                    continue
                # Skip anything already hidden: internal parts the product
                # logic keeps hidden, or objects the user hid manually.
                # Only marker-stamped objects get revealed by Show All
                # Walls, so those stay hidden afterwards.
                if obj.hide_get() or obj.hide_viewport:
                    continue
                obj.hide_set(True)
                obj.hide_viewport = True
                obj[ISOLATE_HIDDEN_TAG] = True

        self.report({'INFO'}, f"{len(wall_bps)} wall(s) hidden")
        return {'FINISHED'}


class home_builder_walls_OT_show_all_walls(bpy.types.Operator):
    """Show all objects hidden by Hide Wall / Isolate Selected Walls"""
    bl_idname = "home_builder_walls.show_all_walls"
    bl_label = "Show All Walls"
    bl_description = "Unhide everything hidden by Hide Wall or Isolate Selected Walls"
    bl_options = {'UNDO'}

    def execute(self, context):
        count = 0
        # Restore everything Hide Wall / Isolate hid (marker-stamped),
        # clearing the marker as we go. Internal product parts were never
        # stamped (they were already hidden), so they stay hidden.
        for obj in context.scene.objects:
            if obj.get(ISOLATE_HIDDEN_TAG) and _in_view_layer(context, obj):
                obj.hide_set(False)
                obj.hide_viewport = False
                del obj[ISOLATE_HIDDEN_TAG]
                count += 1

        # Backward-compat: blends hidden/isolated before the marker existed
        # have hidden walls + children with no marker. Unhide those too --
        # this CAN reveal internal parts on such old files (a prompt edit
        # re-hides them); marker-stamped hides never take this path.
        # A wall Cutaway is hiding is not one of those: the view owns it
        # and shows it again by itself. And a part hidden from renders
        # too was switched off by its product (a removed bottom, an
        # unused kick), never by Hide Wall, so it stays off.
        from .. import hb_cutaway
        for obj in context.scene.objects:
            if not _in_view_layer(context, obj):
                continue
            if hb_cutaway.hid(obj, context.scene, context.view_layer):
                continue
            if obj.get('IS_WALL_BP') and (obj.hide_get() or obj.hide_viewport):
                obj.hide_set(False)
                obj.hide_viewport = False
                for child in obj.children_recursive:
                    if not _in_view_layer(context, child):
                        continue
                    if child.hide_viewport and child.hide_render:
                        continue
                    child.hide_set(False)
                    child.hide_viewport = False
                count += 1

        if count > 0:
            self.report({'INFO'}, f"Restored {count} hidden object(s)")
        else:
            self.report({'INFO'}, "No hidden objects found")
        return {'FINISHED'}



class home_builder_walls_OT_isolate_selected_walls(bpy.types.Operator):
    """Isolate selected walls by hiding all other walls"""
    bl_idname = "home_builder_walls.isolate_selected_walls"
    bl_label = "Isolate Selected Walls"
    bl_description = "Hide all walls except the selected ones"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj and obj.get('IS_WALL_BP'):
            return True
        if obj and obj.parent and obj.parent.get('IS_WALL_BP'):
            return True
        return False

    def execute(self, context):
        selected_wall_bps = set()
        for obj in context.selected_objects:
            if obj.get('IS_WALL_BP'):
                selected_wall_bps.add(obj)
            elif obj.parent and obj.parent.get('IS_WALL_BP'):
                selected_wall_bps.add(obj.parent)

        if not selected_wall_bps:
            self.report({'WARNING'}, "No wall selected")
            return {'CANCELLED'}

        # Keep visible: the selected wall(s) plus every descendant
        # (cabinets / parts / dims parented under them). Everything else
        # in the scene gets hidden - other walls AND their content, but
        # also free-standing content like islands / peninsulas
        # (IS_CAGE_GROUP or parentless cabinet cages), appliances, and
        # obstacles, none of which parent to a wall. "Isolate" should
        # leave only the chosen wall's run on screen.
        keep = set(selected_wall_bps)
        for wall in selected_wall_bps:
            keep.update(wall.children_recursive)

        hidden_count = 0
        for obj in context.scene.objects:
            if obj in keep:
                continue
            # Never hide cameras / lights - hiding them would blank the
            # viewport, and they aren't room content.
            if obj.type in {'CAMERA', 'LIGHT'}:
                continue
            if not _in_view_layer(context, obj):
                continue
            # Skip anything already hidden so we don't claim (and later
            # reveal via Show All Walls) objects the user hid themselves.
            if obj.hide_get() or obj.hide_viewport:
                continue
            obj.hide_set(True)
            obj.hide_viewport = True
            obj[ISOLATE_HIDDEN_TAG] = True
            hidden_count += 1

        self.report({'INFO'}, f"Isolated {len(selected_wall_bps)} wall(s), hid {hidden_count} object(s)")
        return {'FINISHED'}



# =============================================================================
# FLOOR CUTTER
# =============================================================================

def draw_floor_cutter_preview(op, context):
    """GPU draw callback: renders the polygon preview during floor cutter drawing."""
    region = op.region
    if region is None:
        return

    from bpy_extras import view3d_utils

    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()

    confirmed = op.confirmed_points
    cursor_3d = op.cursor_point

    # A rectangle in progress is drawn as its closed outline, with no
    # rubber-band lines to the cursor.
    rect = op.rect_points()
    if rect:
        confirmed = rect + [rect[0]]
        cursor_3d = None

    if not confirmed and cursor_3d is None:
        gpu.state.blend_set('NONE')
        return

    # Convert 3D points to 2D screen coords
    pts_2d = []
    for p in confirmed:
        s = view3d_utils.location_3d_to_region_2d(region, region.data, p)
        if s:
            pts_2d.append(s)
        else:
            pts_2d.append(Vector((0, 0)))

    cursor_2d = None
    if cursor_3d is not None:
        cursor_2d = view3d_utils.location_3d_to_region_2d(region, region.data, cursor_3d)

    # --- Draw filled polygon preview (translucent) ---
    if len(pts_2d) >= 3:
        # Simple triangle fan from first vertex
        tri_verts = []
        for i in range(1, len(pts_2d) - 1):
            tri_verts.extend([(pts_2d[0].x, pts_2d[0].y),
                              (pts_2d[i].x, pts_2d[i].y),
                              (pts_2d[i+1].x, pts_2d[i+1].y)])
        if tri_verts:
            shader.uniform_float("color", (1.0, 0.2, 0.2, 0.15))
            batch = batch_for_shader(shader, 'TRIS', {"pos": tri_verts})
            batch.draw(shader)

    # --- Draw confirmed edges (solid red) ---
    gpu.state.line_width_set(2.0)
    if len(pts_2d) >= 2:
        edge_verts = []
        for i in range(len(pts_2d) - 1):
            edge_verts.append((pts_2d[i].x, pts_2d[i].y))
            edge_verts.append((pts_2d[i+1].x, pts_2d[i+1].y))
        shader.uniform_float("color", (1.0, 0.3, 0.3, 0.9))
        batch = batch_for_shader(shader, 'LINES', {"pos": edge_verts})
        batch.draw(shader)

    # --- Draw line from last confirmed point to cursor (dashed feel via color) ---
    if pts_2d and cursor_2d:
        last = pts_2d[-1]
        shader.uniform_float("color", (1.0, 0.5, 0.5, 0.7))
        batch = batch_for_shader(shader, 'LINES', {
            "pos": [(last.x, last.y), (cursor_2d.x, cursor_2d.y)]
        })
        batch.draw(shader)

    # --- Draw closing line from cursor back to first point (if 3+ points) ---
    if len(pts_2d) >= 2 and cursor_2d:
        first = pts_2d[0]
        shader.uniform_float("color", (1.0, 0.5, 0.5, 0.4))
        batch = batch_for_shader(shader, 'LINES', {
            "pos": [(cursor_2d.x, cursor_2d.y), (first.x, first.y)]
        })
        batch.draw(shader)

    # --- Draw vertex dots ---
    gpu.state.point_size_set(8.0)
    if pts_2d:
        dot_verts = [(p.x, p.y) for p in pts_2d]
        shader.uniform_float("color", (1.0, 1.0, 1.0, 1.0))
        batch = batch_for_shader(shader, 'POINTS', {"pos": dot_verts})
        batch.draw(shader)

    # --- First point highlight (green) for close-loop snapping ---
    if len(pts_2d) >= 3 and cursor_2d and op.close_snap:
        first = pts_2d[0]
        _draw_snap_point(first.x, first.y, (0.0, 1.0, 0.4, 0.9), 14, 10)

    # --- Cursor dot ---
    if cursor_2d:
        shader.bind()
        gpu.state.point_size_set(6.0)
        shader.uniform_float("color", (1.0, 1.0, 0.0, 0.9))
        batch = batch_for_shader(shader, 'POINTS', {"pos": [(cursor_2d.x, cursor_2d.y)]})
        batch.draw(shader)

    gpu.state.point_size_set(1.0)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


class home_builder_walls_OT_draw_floor_cutter(bpy.types.Operator, hb_placement.PlacementMixin):
    bl_idname = "home_builder_walls.draw_floor_cutter"
    bl_label = "Draw Floor Cutter"
    bl_description = "Draw a rectangle or polygon to cut a hole in the floor (stairwells, pass-throughs, etc.)"
    bl_options = {'UNDO'}

    surface: bpy.props.EnumProperty(
        name="Surface", default='FLOOR',
        items=[('FLOOR', "Floor", "Cut the floor"),
               ('CEILING', "Ceiling", "Cut the ceiling")])  # type: ignore

    # The floor or ceiling to cut, by name: a house room's right-click menu
    # says which, since clicking a room leaves its floor unselected.
    target: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    # State
    confirmed_points: list = None   # 3D points already clicked
    cursor_point: Vector = None     # Live 3D cursor position
    floor_obj: bpy.types.Object = None
    close_snap: bool = False        # True when cursor is near first point
    rectangle: bool = True          # Two corners make a rectangle; R toggles polygon
    square: bool = False            # Shift held: the rectangle is square
    _draw_handle = None

    CLOSE_THRESHOLD = 0.15  # Meters — snap-to-close distance

    @classmethod
    def description(cls, context, properties):
        if properties.surface == 'CEILING':
            return ("Draw a rectangle or polygon to cut a hole in the "
                    "ceiling (skylights, chases, etc.)")
        return cls.bl_description

    @classmethod
    def poll(cls, context):
        # Need at least one floor or ceiling in scene
        for obj in context.scene.objects:
            if obj.get('IS_FLOOR_BP') or obj.get('IS_CEILING_BP'):
                return True
        return False

    def find_target_floor(self, context):
        """Find the floor (or ceiling) to cut. Prefer selected, else first found."""
        tag = 'IS_CEILING_BP' if self.surface == 'CEILING' else 'IS_FLOOR_BP'
        named = context.scene.objects.get(self.target) if self.target else None
        if named is not None and named.get(tag):
            return named
        # Check active/selected first
        if context.object and context.object.get(tag):
            return context.object
        for obj in context.selected_objects:
            if obj.get(tag):
                return obj
        # Fallback: first one in scene
        for obj in context.scene.objects:
            if obj.get(tag):
                return obj
        return None

    def get_floor_plane_point(self, context):
        """Project the current mouse position onto the surface being cut."""
        if self.region is None:
            return None
        coord = (self.mouse_pos.x, self.mouse_pos.y)
        rv3d = self.region.data
        origin = view3d_utils.region_2d_to_origin_3d(self.region, rv3d, coord)
        direction = view3d_utils.region_2d_to_vector_3d(self.region, rv3d, coord)
        point = intersect_line_plane(origin, origin + direction,
                                     self.plane_point, self.plane_normal)
        return point

    def rect_points(self):
        """The four world corners of the rectangle being drawn, square to
        the host, or [] when not drawing one."""
        if not (self.rectangle and len(self.confirmed_points) == 1
                and self.cursor_point is not None):
            return []
        mw = self.floor_obj.matrix_world
        to_local = mw.inverted()
        a = to_local @ self.confirmed_points[0]
        b = to_local @ self.cursor_point
        dx, dy = b.x - a.x, b.y - a.y
        if self.square:
            side = max(abs(dx), abs(dy))
            dx = math.copysign(side, dx)
            dy = math.copysign(side, dy)
        z = a.z
        return [mw @ Vector(c) for c in ((a.x, a.y, z), (a.x + dx, a.y, z),
                                         (a.x + dx, a.y + dy, z), (a.x, a.y + dy, z))]

    def check_close_snap(self):
        """Check if cursor is close enough to first point to close the polygon."""
        if len(self.confirmed_points) < 3 or self.cursor_point is None:
            self.close_snap = False
            return
        first = self.confirmed_points[0]
        dist = (Vector((self.cursor_point.x, self.cursor_point.y, 0))
                - Vector((first.x, first.y, 0))).length
        self.close_snap = dist < self.CLOSE_THRESHOLD

    def finish(self, context):
        """Close polygon, create cutter, apply boolean, clean up."""
        # Remove draw handler
        if self._draw_handle:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None

        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')

        rect = self.rect_points()
        if rect:
            self.confirmed_points = rect
        if len(self.confirmed_points) < 3:
            self.report({'WARNING'}, "Need at least 3 points to create a cutter")
            return {'CANCELLED'}

        # The outline is kept in the host's own space, parented to it, so
        # Edit Shape can reshape the opening later.
        to_local = self.floor_obj.matrix_world.inverted()
        points = [(to_local @ p).to_2d() for p in self.confirmed_points]
        kind = cutters.CEILING if self.surface == 'CEILING' else cutters.FLOOR
        if cutters.create_slab_cutter(context, self.floor_obj, kind, points) is None:
            self.report({'WARNING'}, "The cutter has no size")
            return {'CANCELLED'}

        self.report({'INFO'}, f"Created {self.surface.lower()} cutter with {len(self.confirmed_points)} points")
        return {'FINISHED'}

    def cancel(self, context):
        """Clean up on cancel."""
        if self._draw_handle:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')

    def update_header(self, context):
        n = len(self.confirmed_points)
        parts = []
        if self.rectangle:
            if n == 0:
                parts.append("Rectangle: click the first corner")
            else:
                parts.append("Click the opposite corner")
            parts.append("Shift: square | R: polygon | Esc: cancel")
            hb_placement.draw_header_text(context, " | ".join(parts))
            return
        if n == 0:
            parts.append("Click to place first point")
        elif n < 3:
            parts.append(f"{n} point(s) — click to add more (need {3 - n} more minimum)")
        else:
            close_text = " [CLOSE SNAP]" if self.close_snap else ""
            parts.append(f"{n} points — click to add, Enter to finish{close_text}")
        parts.append("R: rectangle | Backspace: undo point | Esc: cancel")
        hb_placement.draw_header_text(context, " | ".join(parts))

    def execute(self, context):
        self.init_placement(context)

        self.confirmed_points = []
        self.cursor_point = None
        self.close_snap = False
        self.rectangle = True
        self.square = False

        self.floor_obj = self.find_target_floor(context)
        if not self.floor_obj:
            self.report({'WARNING'}, f"No {self.surface.lower()} found in scene")
            return {'CANCELLED'}

        kind = cutters.CEILING if self.surface == 'CEILING' else cutters.FLOOR
        mw = self.floor_obj.matrix_world
        self.plane_point = mw @ Vector((0, 0, cutters.host_face_z(self.floor_obj, kind)))
        self.plane_normal = (mw.to_3x3() @ Vector((0, 0, 1))).normalized()

        # Add GPU draw handler
        self._draw_handle = bpy.types.SpaceView3D.draw_handler_add(
            draw_floor_cutter_preview, (self, context), 'WINDOW', 'POST_PIXEL')

        context.window_manager.modal_handler_add(self)
        self.update_header(context)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        context.window.cursor_set('CROSSHAIR')

        if event.type == "INBETWEEN_MOUSEMOVE":
            return {'RUNNING_MODAL'}

        # Navigation pass-through
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        # Update snap / cursor position
        self.update_snap(context, event)
        self.cursor_point = self.get_floor_plane_point(context)
        self.square = event.shift
        if not self.rectangle:
            self.check_close_snap()

        # Redraw viewport for GPU overlay
        if context.area:
            context.area.tag_redraw()

        # --- Left click: place a point ---
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if self.cursor_point is None:
                return {'RUNNING_MODAL'}

            # Second corner of a rectangle finishes it
            if self.rectangle and self.confirmed_points:
                return self.finish(context)

            # If snapping to close and we have 3+ points, finish
            if self.close_snap and len(self.confirmed_points) >= 3:
                return self.finish(context)

            self.confirmed_points.append(self.cursor_point.copy())
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # --- R: switch between rectangle and polygon ---
        if event.type == 'R' and event.value == 'PRESS':
            self.rectangle = not self.rectangle
            self.close_snap = False
            # A polygon started with more than one point cannot become a
            # rectangle; keep only its first point as the first corner.
            if self.rectangle:
                del self.confirmed_points[1:]
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # --- Enter: finish (if enough points) ---
        if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            if len(self.confirmed_points) >= 3:
                return self.finish(context)
            else:
                self.report({'WARNING'}, f"Need at least 3 points (have {len(self.confirmed_points)})")
                return {'RUNNING_MODAL'}

        # --- Backspace: remove last point ---
        if event.type == 'BACK_SPACE' and event.value == 'PRESS':
            if self.confirmed_points:
                self.confirmed_points.pop()
                self.update_header(context)
            return {'RUNNING_MODAL'}

        # --- Escape / Right-click: cancel ---
        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            self.cancel(context)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}




# =============================================================================
# WALL CUTTER
# =============================================================================

def draw_wall_cutter_preview(op, context):
    """GPU draw callback: renders the rectangle preview during wall cutter drawing."""
    region = op.region
    if region is None:
        return

    from bpy_extras import view3d_utils

    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()

    first_3d = op.first_point
    cursor_3d = op.cursor_point

    if first_3d is None:
        # Just draw the cursor dot if we have one
        if cursor_3d is not None:
            cursor_2d = view3d_utils.location_3d_to_region_2d(region, region.data, cursor_3d)
            if cursor_2d:
                gpu.state.point_size_set(8.0)
                shader.uniform_float("color", (1.0, 1.0, 0.0, 0.9))
                batch = batch_for_shader(shader, 'POINTS', {"pos": [(cursor_2d.x, cursor_2d.y)]})
                batch.draw(shader)
                gpu.state.point_size_set(1.0)
        gpu.state.blend_set('NONE')
        return

    if cursor_3d is None:
        gpu.state.blend_set('NONE')
        return

    # We have first_point and cursor — compute the 4 corners of the rectangle
    # in world space on the wall plane
    wall_obj = op.target_wall
    if wall_obj is None:
        gpu.state.blend_set('NONE')
        return

    wall_matrix = wall_obj.matrix_world
    wall_matrix_inv = wall_matrix.inverted()

    # Convert to wall-local space
    local_first = wall_matrix_inv @ first_3d
    local_cursor = wall_matrix_inv @ cursor_3d

    # Rectangle corners in wall-local space (X = along wall, Z = height)
    min_x = min(local_first.x, local_cursor.x)
    max_x = max(local_first.x, local_cursor.x)
    min_z = min(local_first.z, local_cursor.z)
    max_z = max(local_first.z, local_cursor.z)

    # 4 corners on the wall face (Y=0)
    corners_local = [
        Vector((min_x, 0, min_z)),
        Vector((max_x, 0, min_z)),
        Vector((max_x, 0, max_z)),
        Vector((min_x, 0, max_z)),
    ]

    corners_world = [wall_matrix @ c for c in corners_local]
    corners_2d = []
    for c in corners_world:
        s = view3d_utils.location_3d_to_region_2d(region, region.data, c)
        if s:
            corners_2d.append(s)
        else:
            corners_2d.append(Vector((0, 0)))

    if len(corners_2d) < 4:
        gpu.state.blend_set('NONE')
        return

    # Draw filled rectangle (two triangles)
    tri_verts = [
        (corners_2d[0].x, corners_2d[0].y),
        (corners_2d[1].x, corners_2d[1].y),
        (corners_2d[2].x, corners_2d[2].y),
        (corners_2d[0].x, corners_2d[0].y),
        (corners_2d[2].x, corners_2d[2].y),
        (corners_2d[3].x, corners_2d[3].y),
    ]
    shader.uniform_float("color", (1.0, 0.2, 0.2, 0.2))
    batch = batch_for_shader(shader, 'TRIS', {"pos": tri_verts})
    batch.draw(shader)

    # Draw rectangle outline
    gpu.state.line_width_set(2.0)
    edge_verts = []
    for i in range(4):
        ni = (i + 1) % 4
        edge_verts.append((corners_2d[i].x, corners_2d[i].y))
        edge_verts.append((corners_2d[ni].x, corners_2d[ni].y))
    shader.uniform_float("color", (1.0, 0.3, 0.3, 0.9))
    batch = batch_for_shader(shader, 'LINES', {"pos": edge_verts})
    batch.draw(shader)

    # Draw corner dots
    gpu.state.point_size_set(8.0)
    dot_verts = [(c.x, c.y) for c in corners_2d]
    shader.uniform_float("color", (1.0, 1.0, 1.0, 1.0))
    batch = batch_for_shader(shader, 'POINTS', {"pos": dot_verts})
    batch.draw(shader)

    # Draw first point highlight (green)
    first_2d = view3d_utils.location_3d_to_region_2d(region, region.data, first_3d)
    if first_2d:
        gpu.state.point_size_set(10.0)
        shader.uniform_float("color", (0.0, 1.0, 0.4, 0.9))
        batch = batch_for_shader(shader, 'POINTS', {"pos": [(first_2d.x, first_2d.y)]})
        batch.draw(shader)

    gpu.state.point_size_set(1.0)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


class home_builder_walls_OT_draw_wall_cutter(bpy.types.Operator, hb_placement.PlacementMixin):
    bl_idname = "home_builder_walls.draw_wall_cutter"
    bl_label = "Draw Wall Cutter"
    bl_description = "Click two points on a wall to cut a rectangular hole through it"
    bl_options = {'UNDO'}

    # State
    first_point: Vector = None      # First 3D corner (world space)
    cursor_point: Vector = None     # Live 3D cursor position (world space)
    target_wall: bpy.types.Object = None
    _draw_handle = None

    @classmethod
    def poll(cls, context):
        for obj in context.scene.objects:
            if obj.get('IS_WALL_BP'):
                return True
        return False

    def get_wall_hit(self, context):
        """Raycast from mouse to find a wall and the hit point."""
        if self.region is None:
            return None, None
        coord = (self.mouse_pos.x, self.mouse_pos.y)
        rv3d = self.region.data
        origin = view3d_utils.region_2d_to_origin_3d(self.region, rv3d, coord)
        direction = view3d_utils.region_2d_to_vector_3d(self.region, rv3d, coord)

        # Use scene raycast
        depsgraph = context.evaluated_depsgraph_get()
        result, location, normal, index, obj, matrix = context.scene.ray_cast(
            depsgraph, origin, direction)

        if result and obj:
            # Walk up parent chain to find wall base point
            check_obj = obj
            while check_obj:
                if check_obj.get('IS_WALL_BP'):
                    return check_obj, location
                check_obj = check_obj.parent

        return None, None

    def get_wall_plane_point(self, context, wall_obj):
        """Project mouse onto the wall's front face plane (local Y=0)."""
        if self.region is None:
            return None
        coord = (self.mouse_pos.x, self.mouse_pos.y)
        rv3d = self.region.data
        origin = view3d_utils.region_2d_to_origin_3d(self.region, rv3d, coord)
        direction = view3d_utils.region_2d_to_vector_3d(self.region, rv3d, coord)

        # Wall plane: passes through wall origin, normal is wall's local +Y in world space
        wall_matrix = wall_obj.matrix_world
        plane_point = wall_matrix @ Vector((0, 0, 0))
        plane_normal = (wall_matrix @ Vector((0, 1, 0)) - plane_point).normalized()

        point = intersect_line_plane(origin, origin + direction, plane_point, plane_normal)
        return point

    def create_wall_cutter(self, context, wall_obj, p1, p2):
        """Create a rectangular cutter from two corner points, extending
        through the wall. Kept as an outline so Edit Shape can reshape it."""
        wall = hb_types.GeoNodeWall(wall_obj)
        wall_thickness = wall.get_input('Thickness')
        wall_matrix_inv = wall_obj.matrix_world.inverted()

        # Convert to wall-local coordinates
        local_p1 = wall_matrix_inv @ p1
        local_p2 = wall_matrix_inv @ p2

        return cutters.create_wall_cutter(
            context, wall_obj, wall_thickness,
            min(local_p1.x, local_p2.x), min(local_p1.z, local_p2.z),
            max(local_p1.x, local_p2.x), max(local_p1.z, local_p2.z))

    def finish(self, context):
        """Create cutter cube, apply boolean, clean up."""
        if self._draw_handle:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None

        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')

        if self.first_point is None or self.cursor_point is None:
            self.report({'WARNING'}, "Need two points to create a wall cutter")
            return {'CANCELLED'}

        if self.create_wall_cutter(context, self.target_wall, self.first_point, self.cursor_point) is None:
            self.report({'WARNING'}, "The cutter has no size")
            return {'CANCELLED'}

        self.report({'INFO'}, f"Created wall cutter on {self.target_wall.name}")
        return {'FINISHED'}

    def cancel_op(self, context):
        """Clean up on cancel."""
        if self._draw_handle:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None
        hb_placement.clear_header_text(context)
        context.window.cursor_set('DEFAULT')

    def update_header(self, context):
        parts = []
        if self.first_point is None:
            parts.append("Click on a wall to place first corner")
        else:
            parts.append(f"Click to place second corner on {self.target_wall.name}")
        parts.append("Esc: cancel")
        hb_placement.draw_header_text(context, " | ".join(parts))

    def execute(self, context):
        self.init_placement(context)

        self.first_point = None
        self.cursor_point = None
        self.target_wall = None

        # Add GPU draw handler
        self._draw_handle = bpy.types.SpaceView3D.draw_handler_add(
            draw_wall_cutter_preview, (self, context), 'WINDOW', 'POST_PIXEL')

        context.window_manager.modal_handler_add(self)
        self.update_header(context)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        context.window.cursor_set('CROSSHAIR')

        if event.type == "INBETWEEN_MOUSEMOVE":
            return {'RUNNING_MODAL'}

        # Navigation pass-through
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}

        # Update snap / cursor position
        self.update_snap(context, event)

        # Update cursor position based on state
        if self.first_point is None:
            # Before first click — raycast to walls
            wall_obj, hit_point = self.get_wall_hit(context)
            if wall_obj and hit_point:
                self.cursor_point = hit_point
                self.target_wall = wall_obj
            else:
                self.cursor_point = None
        else:
            # After first click — project onto the same wall's plane
            point = self.get_wall_plane_point(context, self.target_wall)
            if point:
                self.cursor_point = point

        # Redraw viewport
        if context.area:
            context.area.tag_redraw()

        # --- Left click ---
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if self.first_point is None:
                # First click: need a wall hit
                if self.cursor_point is None or self.target_wall is None:
                    return {'RUNNING_MODAL'}
                self.first_point = self.cursor_point.copy()
                self.update_header(context)
                return {'RUNNING_MODAL'}
            else:
                # Second click: finish
                if self.cursor_point is None:
                    return {'RUNNING_MODAL'}
                return self.finish(context)

        # --- Escape / Right-click: cancel ---
        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            self.cancel_op(context)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}


class home_builder_walls_OT_delete_cutter(bpy.types.Operator):
    bl_idname = "home_builder_walls.delete_cutter"
    bl_label = "Delete Cutter"
    bl_description = "Delete the selected cutters and fill their openings back in"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(cutters.is_cutter(o) for o in context.selected_objects)

    def execute(self, context):
        targets = [o for o in context.selected_objects if cutters.is_cutter(o)]
        for obj in targets:
            cutters.remove(obj)
        self.report({'INFO'}, f"Deleted {len(targets)} cutter(s)")
        return {'FINISHED'}


classes = (
    home_builder_walls_OT_hide_wall,
    home_builder_walls_OT_show_all_walls,
    home_builder_walls_OT_isolate_selected_walls,
    home_builder_walls_OT_delete_wall,
    home_builder_walls_OT_split_wall,
    home_builder_walls_OT_draw_walls,
    home_builder_walls_OT_wall_prompts,
    home_builder_walls_OT_curve_wall,
    home_builder_walls_OT_change_room_size,
    home_builder_walls_OT_add_floor,
    home_builder_walls_OT_draw_floor_cutter,
    home_builder_walls_OT_draw_wall_cutter,
    home_builder_walls_OT_delete_cutter,
    home_builder_walls_OT_add_ceiling,
    home_builder_walls_OT_add_room_lights,
    home_builder_walls_OT_setup_world_lighting,
    home_builder_walls_OT_delete_room_lights,
    home_builder_walls_OT_update_room_lights,
    home_builder_walls_OT_update_wall_height,
    home_builder_walls_OT_update_wall_thickness,
    home_builder_walls_OT_reverse_walls,
    home_builder_walls_OT_update_wall_miters,
    home_builder_walls_OT_apply_wall_material,
    home_builder_walls_OT_add_soffit,
    home_builder_walls_OT_soffit_prompts,
    home_builder_walls_OT_delete_soffit,
)

register, unregister = bpy.utils.register_classes_factory(classes)