"""Cutaway: the walls between the view and the room hide by themselves.

Switched on (the Cutaway button on the tool strip), each wall whose
outside faces the view is hidden with what hangs on it, the way Hide
Wall hides it, and comes back when the view swings round. So is a wall
standing between the view and a good part of a room's floor - the
inside corner of an L, seen from its inside. So is a wall joined at
both ends to walls that are cut, unless it is seen nearly face on (the
far wall of a room whose side walls are cut stays). A ceiling
seen from above hides too, and in a house a level's siding goes while
any of its walls is cut. Only what this hid is ever shown again:
anything already hidden stays as it was.

A timer watches the largest 3D view of each window whose scene has it
on. The walls' outsides are worked out again only when something in
the scene moves or changes; turning the view only compares them with
where it looks from.

Hiding in the view does not hide from a render, so a render hides what
its camera cuts for as long as it runs (render_hidden). It is never left
hidden from renders: drawing pages show the same walls.

A room shown through a collection instance (a linked room, a reference
of the next room) cannot have its walls hidden one by one: hiding them
would hide them everywhere. While some of its walls are cut, the
instance shows a collection of what is left of it instead, and goes
back to its own when nothing is (see _cut_instances).
"""

import contextlib
import zlib

import bpy
from bpy.app.handlers import persistent
from mathutils import Vector

from . import hb_house

CUT_KEY = 'HB_CUTAWAY_HIDDEN'                 # files from before marks were per view layer
RENDER_KEY = 'HB_CUTAWAY_RENDER_HIDDEN'    # hidden from the render under way
SOURCE_KEY = 'HB_CUTAWAY_SOURCE'           # on an instance: the collection it shows uncut
PART_KEY = 'HB_CUTAWAY_PART'               # on the collection it shows while cut
FACING = 0.15           # how square a wall must face the view to hide
INTERVAL = 0.1

_gen = 0                # bumped when the scene's objects move or change
_walls = {}             # scene name -> (gen, the walls: see _wall_info)
_bridges = {}           # scene name -> (gen, the walls: see _bridge_info)
_last = {}              # scene name -> the view and gen last applied
_rendering = False      # a render has its own cut: the view's waits

# Set by an add-on built on this one, for parts that run along several
# walls as one object (a crown round a corner): something with
#   cut(scene, view_layer, walls, render) - show those parts without their
#       stretches along the cut walls; returns the objects it replaced,
#       to be hidden, and False when it wants to be asked again shortly
#   whole(scene, render) - put away whatever it showed in their place
runs = None


def is_on(scene):
    return scene is not None and bool(getattr(scene, 'hb_cutaway', False))


# ---- The walls ---------------------------------------------------------------------

def _wall_frame(obj):
    """A wall's middle, its local +Y (its thickness side), its two ends
    in plan, its top and its foot, in the world."""
    from . import hb_types
    w = hb_types.GeoNodeWall(obj)
    try:
        length = w.get_input('Length')
        t = w.get_input('Thickness')
        h = w.get_input('Height')
    except Exception:
        return None
    m = obj.matrix_world
    # The middle of a curved wall is on its arc, facing square to it there
    mid = hb_types.wall_point(obj, length / 2.0, t / 2.0, h / 2.0)
    y = (hb_types.wall_point(obj, length / 2.0, t) - hb_types.wall_point(obj, length / 2.0, 0.0)).normalized()
    a = m @ Vector((0.0, t / 2.0, 0.0))
    b = m @ Vector((length, t / 2.0, 0.0))
    return mid, y, (a.x, a.y), (b.x, b.y), (m @ Vector((0.0, 0.0, h))).z, a.z


# Where a room is looked at: this high over its floor
EYE_LINE = 1.0
GRID = 7                # points across a room's floor each way
BLOCKING = 0.1          # the share of them a wall must hide to go


def _floor_points(poly, z):
    """Points spread over a room's floor, EYE_LINE over it."""
    from . import hb_wall_graph
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    out = []
    for i in range(GRID):
        for j in range(GRID):
            x = min(xs) + (max(xs) - min(xs)) * (i + 0.5) / GRID
            y = min(ys) + (max(ys) - min(ys)) * (j + 0.5) / GRID
            if hb_wall_graph.point_in_polygon((x, y), poly):
                out.append(Vector((x, y, z)))
    if not out:
        p = hb_wall_graph.interior_point(poly)
        if p is not None:
            out.append(Vector((p[0], p[1], z)))
    return out


SIDE_REACH = 0.3        # how far off a wall's middle its two sides are tried
JOINED = 0.35           # walls whose ends come this near belong together


def _near(p, a, b):
    """How far plan point p is from segment a-b."""
    ax, ay = b[0] - a[0], b[1] - a[1]
    d = ax * ax + ay * ay
    t = 0.0 if d < 1e-12 else max(0.0, min(1.0, (
        (p[0] - a[0]) * ax + (p[1] - a[1]) * ay) / d))
    return ((p[0] - a[0] - ax * t) ** 2 + (p[1] - a[1] - ay * t) ** 2) ** 0.5


def _groups(frames):
    """The walls that touch, end to end or end to side, as lists: each
    is one room's walls where the walls do not close a room."""
    objs = list(frames)
    group = list(range(len(objs)))

    def find(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    for i, oi in enumerate(objs):
        ai, bi = frames[oi][2], frames[oi][3]
        for j in range(i + 1, len(objs)):
            aj, bj = frames[objs[j]][2], frames[objs[j]][3]
            if (min(_near(ai, aj, bj), _near(bi, aj, bj),
                    _near(aj, ai, bi), _near(bj, ai, bi)) < JOINED):
                group[find(i)] = find(j)
    # A room's walls stop at its doorways, so runs that do not touch can
    # still be one room: runs whose plan extents overlap are taken
    # together. Rooms standing clear of each other stay apart.
    def extent(members):
        pts = [p for i in members for p in (frames[objs[i]][2], frames[objs[i]][3])]
        return (min(p[0] for p in pts), min(p[1] for p in pts),
                max(p[0] for p in pts), max(p[1] for p in pts))

    merged = True
    while merged:
        merged = False
        runs = {}
        for i in range(len(objs)):
            runs.setdefault(find(i), []).append(i)
        boxes = [(root, extent(members)) for root, members in runs.items()]
        for n, (ra, ea) in enumerate(boxes):
            for rb, eb in boxes[n + 1:]:
                if (ea[0] < eb[2] and eb[0] < ea[2]
                        and ea[1] < eb[3] and eb[1] < ea[3]):
                    group[find(ra)] = find(rb)
                    merged = True
            if merged:
                break
    out = {}
    for i, obj in enumerate(objs):
        out.setdefault(find(i), []).append(obj)
    return list(out.values())


def _room_polygons(scene):
    """The outlines of the rooms the scene's walls close."""
    try:
        from . import hb_wall_graph
        from .operators import walls
        _objs, segs = walls.level_wall_segs(scene, None)
        return [a.polygon for a in hb_wall_graph.find_rooms(segs)]
    except Exception:
        return []


def _room_walls(scene, frames, floors):
    """The walls of a scene that is not a house, each with its outside
    and the floor it is looked across to. A wall with a room on one side
    faces out the other; a wall between two rooms stays. Walls that do
    not close a room (an L, a galley, one run) take the side away from
    the middle of the walls they touch -- not of every wall in the
    scene, which sits between two rooms and turned their near walls
    inside out."""
    from . import hb_wall_graph
    polys = _room_polygons(scene)
    floor_points = {}

    def inside(point):
        return [i for i, poly in enumerate(polys)
                if hb_wall_graph.point_in_polygon((point.x, point.y), poly)]

    out, loose = [], []
    for obj, (mid, y, a, b, top, _foot) in frames.items():
        uid = obj.get(hb_house.LEVEL_KEY, '')
        flat = Vector((y.x, y.y, 0.0))
        if flat.length < 1e-6:
            continue
        flat.normalize()
        plus = inside(mid + flat * SIDE_REACH)
        minus = inside(mid - flat * SIDE_REACH)
        if plus and minus:
            continue            # between two rooms: an inside wall
        if not plus and not minus:
            loose.append(obj)
            continue
        points = []
        for i in plus or minus:
            if i not in floor_points:
                floor_points[i] = _floor_points(polys[i], floors[uid] + EYE_LINE)
            points.extend(floor_points[i])
        out.append((obj, mid, -y if plus else y, uid, a, b, top, points))
    for members in _groups({obj: frames[obj] for obj in loose}):
        centre = sum((frames[o][0] for o in members), Vector()) / len(members)
        for obj in members:
            mid, y, a, b, top, _foot = frames[obj]
            uid = obj.get(hb_house.LEVEL_KEY, '')
            away = Vector((mid.x - centre.x, mid.y - centre.y, 0.0))
            s = away.dot(y)
            if abs(s) < 1e-4:
                continue        # a lone wall: no inside to look into
            points = [Vector((centre.x, centre.y, floors[uid] + EYE_LINE))]
            out.append((obj, mid, y if s > 0 else -y, uid, a, b, top, points))
    return out


def _wall_info(scene):
    """[(wall, middle, outward normal, level uid, plan end, plan end,
    top, [points on the floor it is looked across to])] for the walls
    that can be cut. In a house, its outside walls (inside walls stay)
    and points over each of the level's rooms; elsewhere see
    _room_walls."""
    walls = [o for o in scene.objects if o.get('IS_WALL_BP') and o.type in ('MESH', 'EMPTY')]
    frames = {}
    for obj in walls:
        f = _wall_frame(obj)
        if f is not None:
            frames[obj] = f
    out, middles = [], {}
    if not frames:
        return out
    floors = {}
    for obj, f in frames.items():
        uid = obj.get(hb_house.LEVEL_KEY, '')
        floors[uid] = min(floors.get(uid, f[5]), f[5])
    if scene.get(hb_house.HOUSE_SCENE_KEY):
        from . import hb_exterior, hb_types, hb_wall_graph
        rooms = hb_exterior._indoor_polygons(scene)
        kinds = ('Exterior',) + hb_wall_graph.MODULE_WALL_TYPES
        for obj, (mid, y, a, b, top, _foot) in frames.items():
            if obj.get('WALL_TYPE', 'Exterior') not in kinds:
                continue
            uid = obj.get(hb_house.LEVEL_KEY, '')
            side = hb_exterior._outside_input(obj, hb_types.GeoNodeWall(obj), rooms.get(uid, []))
            out.append((obj, mid, -y if side == hb_exterior.REF_SIDE else y, uid, a, b, top))
        for uid, polys in rooms.items():
            if uid in floors:
                z = floors[uid] + EYE_LINE
                for poly in polys:
                    middles.setdefault(uid, []).extend(_floor_points(poly, z))
        return [w + (middles.get(w[3], ()),) for w in out]
    return _room_walls(scene, frames, floors)


def _walls_of(scene):
    cached = _walls.get(scene.name)
    if cached is None or cached[0] != _gen:
        cached = (_gen, _wall_info(scene))
        _walls[scene.name] = cached
    return cached[1]


def _bridge_info(scene):
    """[(wall, middle, its +Y, left wall, right wall)] for each wall
    joined to another wall at both ends."""
    from . import hb_types
    out = []
    for obj in scene.objects:
        if not obj.get('IS_WALL_BP') or obj.type not in ('MESH', 'EMPTY'):
            continue
        try:
            w = hb_types.GeoNodeWall(obj)
            left = w.get_connected_wall(direction='left', include_loop_seam=True)
            right = w.get_connected_wall(direction='right', include_loop_seam=True)
        except Exception:
            continue
        if not left or not right or left.obj is right.obj:
            continue
        f = _wall_frame(obj)
        if f is None:
            continue
        out.append((obj, f[0], f[1], left.obj, right.obj))
    return out


def _bridges_of(scene):
    cached = _bridges.get(scene.name)
    if cached is None or cached[0] != _gen:
        cached = (_gen, _bridge_info(scene))
        _bridges[scene.name] = cached
    return cached[1]


# A wall whose two neighbours are both cut goes with them, unless the
# view looks this squarely at one of its faces: the far wall of a room
# whose side walls are cut is the wall being worked on.
BRIDGE_FACING = 0.5


# ---- What the view hides -----------------------------------------------------------

def _facing(view, point, normal):
    """How square a face at `point` facing `normal` is to the view: over
    zero, its front is seen."""
    eye, toward = view
    d = (eye - point) if eye is not None else toward
    if d.length < 1e-6:
        return 0.0
    return normal.dot(d.normalized())


def _cross(p, q, a, b):
    """Where plan segment p-q crosses a-b, as a fraction along p-q, or
    None."""
    rx, ry = q[0] - p[0], q[1] - p[1]
    sx, sy = b[0] - a[0], b[1] - a[1]
    den = rx * sy - ry * sx
    if abs(den) < 1e-9:
        return None
    ax, ay = a[0] - p[0], a[1] - p[1]
    t = (ax * sy - ay * sx) / den
    u = (ax * ry - ay * rx) / den
    if 0.0 < t < 1.0 and 0.0 <= u <= 1.0:
        return t
    return None


def _blocks(view, points, a, b, top):
    """Whether a wall stands between the view and a good part of a
    room's floor, tall enough to hide it."""
    if not points:
        return False
    eye, toward = view
    hidden = 0
    for m in points:
        e = eye if eye is not None else m + toward * 1000.0
        t = _cross(e, m, a, b)
        if t is not None and e.z + (m.z - e.z) * t < top:
            hidden += 1
    return hidden >= max(1, BLOCKING * len(points))


def _from_above(view, z):
    eye, toward = view
    if eye is not None:
        return eye.z > z + 0.01
    return toward.z > 0.2


def _bridged(scene, view, cut):
    """The walls not cut themselves but joined at both ends to walls that
    are (see BRIDGE_FACING)."""
    out = set()
    for obj, mid, y, left, right in _bridges_of(scene):
        try:
            if obj in cut or obj.name not in scene.objects:
                continue
        except ReferenceError:
            continue
        if ((left in cut or left in out) and (right in cut or right in out)
                and abs(_facing(view, mid, y)) < BRIDGE_FACING):
            out.add(obj)
    return out


def wanted(scene, view):
    """The objects the view hides: the cut walls (facing the view, or
    standing between it and a good part of a room) and what hangs on them,
    a wall joined at both ends to cut walls (seen more edge-on than
    BRIDGE_FACING), ceilings seen from above, and a house level's siding
    while any of its walls is cut."""
    hide = set()
    cut_levels = set()
    cut = set()
    for obj, mid, outward, uid, a, b, top, points in _walls_of(scene):
        try:
            if obj.name not in scene.objects:
                continue
        except ReferenceError:
            continue
        if _facing(view, mid, outward) > FACING or _blocks(view, points, a, b, top):
            cut.add(obj)
            cut_levels.add(obj.get(hb_house.LEVEL_KEY, uid))
    for obj in _bridged(scene, view, cut):
        cut.add(obj)
        cut_levels.add(obj.get(hb_house.LEVEL_KEY, ''))
    for obj in cut:
        hide.add(obj)
        hide.update(obj.children_recursive)
    for obj in scene.objects:
        if obj.get('IS_CEILING_BP'):
            top = max((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
            if _from_above(view, top):
                hide.add(obj)
                hide.update(obj.children_recursive)
    if cut_levels and scene.get(hb_house.HOUSE_SCENE_KEY):
        from . import hb_exterior
        for obj in scene.objects:
            if obj.get(hb_exterior.GEO_KEY) and obj.get(hb_house.LEVEL_KEY, '') in cut_levels:
                hide.add(obj)
    return hide


def _cut_runs(scene, view_layer, want, render=False):
    """Add to want the parts that `runs` shows in pieces. False when it
    is to be asked again."""
    if runs is None:
        return True
    try:
        replaced, settled = runs.cut(
            scene, view_layer, {o for o in want if o.get('IS_WALL_BP')}, render)
    except Exception:
        import traceback
        traceback.print_exc()
        return True
    want |= replaced
    return settled


def _whole_runs(scene, render=False):
    if runs is None:
        return
    try:
        runs.whole(scene, render)
    except Exception:
        import traceback
        traceback.print_exc()


def cut_key(scene, view_layer):
    """The mark Cutaway leaves on what it hid in one scene's view layer.
    Room scenes show the same wall objects as the house scene, each in
    its own view layer, so each keeps its own mark: one scene turning
    Cutaway off must not forget what another still has hidden."""
    tag = zlib.crc32(f"{scene.name}\x00{view_layer.name}".encode()) & 0xffffffff
    return f"{CUT_KEY}_{tag:08x}"


def hid(obj, scene, view_layer):
    """Whether Cutaway hid obj in this scene's view layer."""
    return bool(obj.get(cut_key(scene, view_layer)) or obj.get(CUT_KEY))


def apply(scene, view_layer, view):
    """Hide what the view hides, and show again what it no longer does
    (only what this hid). False when it is to be applied again shortly."""
    want = wanted(scene, view) if view is not None else set()
    settled = _cut_runs(scene, view_layer, want)
    objects = view_layer.objects
    key = cut_key(scene, view_layer)
    for obj in scene.objects:
        if objects.get(obj.name) is not obj:
            continue
        mine = bool(obj.get(key) or obj.get(CUT_KEY))
        if obj in want:
            if not mine and not obj.hide_get(view_layer=view_layer):
                obj.hide_set(True, view_layer=view_layer)
                obj[key] = True
        elif mine:
            obj.hide_set(False, view_layer=view_layer)
            obj.pop(key, None)
            obj.pop(CUT_KEY, None)
    _cut_instances(scene, view_layer, view, want)
    return settled


def restore(scene, view_layer=None):
    """Show everything Cutaway hid in the scene (or one of its view
    layers). Marks other scenes left are theirs and stay."""
    view_layers = [view_layer] if view_layer is not None else list(scene.view_layers)
    keys = [(vl, cut_key(scene, vl)) for vl in view_layers]
    for obj in scene.objects:
        old = bool(obj.get(CUT_KEY))
        for vl, key in keys:
            if obj.get(key) or old:
                if vl.objects.get(obj.name) is obj:
                    obj.hide_set(False, view_layer=vl)
                obj.pop(key, None)
        if old:
            del obj[CUT_KEY]
    for obj in list(scene.objects):
        show_source(obj)
    _whole_runs(scene)
    _last.pop(scene.name, None)


# ---- Rooms shown through instances -------------------------------------------------

class _Held:
    """The objects an instance shows, in the place of a scene."""

    def __init__(self, name, objects):
        self.name = name
        self._by_name = {o.name: o for o in objects}

    @property
    def objects(self):
        return self

    def __iter__(self):
        return iter(list(self._by_name.values()))

    def __contains__(self, name):
        return name in self._by_name

    def get(self, key, default=None):
        return default          # none of the scene's own marks


def source_of(obj):
    """The collection an instance shows when nothing of it is cut."""
    return obj.get(SOURCE_KEY) or obj.instance_collection


def show_source(obj):
    """Put an instance back on its own collection, if Cutaway has it on
    part of it."""
    if SOURCE_KEY not in obj:
        return
    src = obj.get(SOURCE_KEY)
    part = obj.instance_collection
    del obj[SOURCE_KEY]
    if part is not None and part.get(PART_KEY):
        obj.instance_collection = src       # None when it has been deleted
        if part.users == 0:
            bpy.data.collections.remove(part)


def _shown_in(collection):
    """The objects an instance of collection shows."""
    out, seen, stack = {}, set(), [collection]
    while stack:
        col = stack.pop()
        if col in seen or col.hide_viewport:
            continue
        seen.add(col)
        for obj in col.objects:
            out[obj.name] = obj
        stack.extend(col.children)
    return list(out.values())


def _instances(scene):
    """The scene's instances that show walls: [(instance, its objects)]."""
    if scene.get('IS_LAYOUT_VIEW') or scene.get('IS_DETAIL_VIEW'):
        return []               # a drawing page shows its room this way
    out = []
    for obj in scene.objects:
        if obj.type != 'EMPTY' or obj.instance_type != 'COLLECTION':
            continue
        src = source_of(obj)
        if src is None:
            continue
        shown = _shown_in(src)
        if any(o.get('IS_WALL_BP') for o in shown):
            out.append((obj, shown))
    return out


def _own_points(scene, view_layer):
    """The points on the floor the scene's own walls are cut for: not
    those of walls it has in it but keeps hidden, as a room of a house
    has every other room's."""
    out = {}
    for obj, _mid, _outward, _uid, _a, _b, _top, points in _walls_of(scene):
        try:
            if view_layer.objects.get(obj.name) is not obj:
                continue
            if obj.hide_get(view_layer=view_layer) and not hid(obj, scene, view_layer):
                continue
        except ReferenceError:
            continue
        for p in points:
            out[tuple(p)] = p
    return list(out.values())


def _own_cut(scene, view_layer, want):
    """The scene's own walls among what the view hides: not those it
    keeps hidden anyway (see _own_points)."""
    out = set()
    for obj in want:
        if not obj.get('IS_WALL_BP') or view_layer.objects.get(obj.name) is not obj:
            continue
        if obj.hide_get(view_layer=view_layer) and not hid(obj, scene, view_layer):
            continue
        out.add(obj)
    return out


def _placed(inst):
    """Where an instance puts what it shows."""
    from mathutils import Matrix
    return inst.matrix_world @ Matrix.Translation(-source_of(inst).instance_offset)


def _in_place(placed):
    """Whether an instance shows its walls where they stand, so they meet
    the scene's own walls and those of other instances in place."""
    return all(abs(v - (1.0 if i == j else 0.0)) < 1e-4
               for i, row in enumerate(placed) for j, v in enumerate(row))


def _local_view(placed, view):
    """The view as seen from inside an instance, or None."""
    try:
        back = placed.inverted()
    except ValueError:
        return None
    eye, toward = view
    return (back @ eye if eye is not None else None,
            (back.to_3x3() @ toward).normalized())


def _instance_cut(placed, held, view, points):
    """What the view hides of an instance: what it would hide were the
    instance's room the scene, and the walls standing between the view
    and the floor the scene itself is looked at across."""
    local = _local_view(placed, view)
    if local is None:
        return set()
    back = placed.inverted()
    hide = wanted(held, local)
    here = [back @ p for p in points]
    for obj in held:
        if not obj.get('IS_WALL_BP') or obj in hide:
            continue
        f = _wall_frame(obj)
        if f is not None and _blocks(local, here, f[2], f[3], f[4]):
            hide.add(obj)
            hide.update(obj.children_recursive)
    return hide


def _join_cuts(rooms, view, own):
    """Cut the instances' walls joined at both ends to cut walls, when a
    neighbour is in another room: one of the scene's own cut walls, or a
    wall cut in another instance. rooms is [(placed, held, hide)]; what
    hides is added to each."""
    changed = True
    while changed:
        changed = False
        # A wall cut where it stands is cut for every room it meets
        shared = set(own)
        for placed, _held, hide in rooms:
            if _in_place(placed):
                shared.update(o for o in hide if o.get('IS_WALL_BP'))
        for placed, held, hide in rooms:
            local = _local_view(placed, view)
            if local is None:
                continue
            cut = {o for o in hide if o.get('IS_WALL_BP')}
            if _in_place(placed):
                cut |= shared - set(held)
            for obj in _bridged(held, local, cut):
                if obj not in hide:
                    hide.add(obj)
                    hide.update(obj.children_recursive)
                    changed = True


def _cut_instances(scene, view_layer, view, want=()):
    """Cut the rooms the scene shows through instances; with no view,
    show them whole. want is what the view hides of the scene itself."""
    found = _instances(scene)
    if not found:
        return
    points = _own_points(scene, view_layer) if view is not None else []
    hides, rooms = {}, []
    for inst, shown in found:
        if view is not None and not inst.hide_get(view_layer=view_layer):
            held = _Held('instance ' + inst.name, shown)
            placed = _placed(inst)
            hide = _instance_cut(placed, held, view, points)
            hides[inst.name] = hide
            rooms.append((placed, held, hide))
    if rooms:
        _join_cuts(rooms, view, _own_cut(scene, view_layer, want))
    for inst, shown in found:
        hide = hides.get(inst.name, ())
        left = [o for o in shown if o not in hide]
        if len(left) == len(shown):
            show_source(inst)
            continue
        src = source_of(inst)
        part = inst.instance_collection
        if part is None or not part.get(PART_KEY):
            part = bpy.data.collections.new(src.name + ' Cutaway')
            part[PART_KEY] = True
            inst[SOURCE_KEY] = src
        if part.instance_offset != src.instance_offset:
            part.instance_offset = src.instance_offset
        # Only what differs is touched: a change here is seen as the
        # scene changing, and the view is worked out again
        have = {o.name for o in part.objects}
        keep = {o.name for o in left}
        for name in have - keep:
            part.objects.unlink(part.objects[name])
        for obj in left:
            if obj.name not in have:
                part.objects.link(obj)
        if inst.instance_collection != part:
            inst.instance_collection = part


# ---- Rendering ---------------------------------------------------------------------

def _camera_view(camera):
    """(eye, toward) of a camera, as _view_of gives for a 3D view."""
    m = camera.matrix_world
    toward = (m.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    if camera.data.type == 'ORTHO':
        return None, toward
    return m.translation.copy(), toward


def hide_for_render(scene, camera=None):
    """With Cutaway on, hide from renders what the camera cuts."""
    global _rendering
    camera = camera or scene.camera
    if not is_on(scene) or camera is None or camera.type != 'CAMERA':
        return
    _rendering = True
    view = _camera_view(camera)
    want = wanted(scene, view)
    _cut_runs(scene, scene.view_layers[0], want, render=True)
    _cut_instances(scene, scene.view_layers[0], view, want)
    for obj in want:
        if not obj.hide_render and scene.objects.get(obj.name) is obj:
            obj.hide_render = True
            obj[RENDER_KEY] = True


def show_after_render(scene):
    """Undo hide_for_render."""
    global _rendering
    if _rendering:
        _rendering = False
        _last.clear()           # the instances go back to the view's cut
    for obj in scene.objects:
        if obj.get(RENDER_KEY):
            obj.hide_render = False
            del obj[RENDER_KEY]
    _whole_runs(scene, render=True)


@contextlib.contextmanager
def render_hidden(scene, camera=None):
    """Around a blocking render."""
    try:
        hide_for_render(scene, camera)
        yield
    finally:
        show_after_render(scene)


def _render_watch():
    """Show the walls again once the render window's job is done."""
    if bpy.app.is_job_running('RENDER'):
        return 0.25
    for scene in bpy.data.scenes:
        show_after_render(scene)
    return None


class HOME_BUILDER_OT_render_cutaway(bpy.types.Operator):
    bl_idname = "home_builder.render_cutaway"
    bl_label = "Render Cutaway"
    bl_description = "Render the image without the walls Cutaway hides"

    @classmethod
    def poll(cls, context):
        # Off, the key falls through to the usual render
        scene = context.scene
        return (is_on(scene) and scene.camera is not None
                and not bpy.app.is_job_running('RENDER'))

    def execute(self, context):
        # Hidden here rather than in a render handler: those run off the
        # main thread, where changing what is hidden is not safe
        hide_for_render(context.scene)
        try:
            bpy.ops.render.render('INVOKE_DEFAULT', use_viewport=True)
        except RuntimeError as exc:
            show_after_render(context.scene)
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if not bpy.app.timers.is_registered(_render_watch):
            bpy.app.timers.register(_render_watch, first_interval=0.5, persistent=True)
        return {'FINISHED'}


# ---- Watching the view -------------------------------------------------------------

def _view_of(window):
    """(eye, toward) of the window's largest 3D view: the eye's place in
    perspective, else None and the direction back toward the viewer."""
    best = None
    for area in window.screen.areas:
        if area.type != 'VIEW_3D':
            continue
        if best is None or area.width * area.height > best.width * best.height:
            best = area
    if best is None:
        return None
    r3d = best.spaces.active.region_3d
    if r3d is None:
        return None
    inv = r3d.view_matrix.inverted()
    toward = (inv.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    if r3d.is_perspective:
        return inv.translation.copy(), toward
    return None, toward


def _key(view):
    eye, toward = view
    return (tuple(round(v, 3) for v in eye) if eye is not None else None,
            tuple(round(v, 3) for v in toward), _gen)


def _tick():
    if not any(is_on(s) for s in bpy.data.scenes):
        return None
    if _rendering:
        return INTERVAL
    try:
        wm = bpy.context.window_manager
        for window in wm.windows:
            scene = window.scene
            if not is_on(scene):
                continue
            view = _view_of(window)
            if view is None:
                continue
            key = _key(view)
            if _last.get(scene.name) == key:
                continue
            _last[scene.name] = key
            if not apply(scene, window.view_layer, view):
                _last.pop(scene.name, None)
    except Exception:
        import traceback
        traceback.print_exc()
    return INTERVAL


def _start():
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=INTERVAL, persistent=True)


def _changed(self, context):
    if self.hb_cutaway:
        _last.pop(self.name, None)
        _start()
    else:
        restore(self)


@persistent
def _depsgraph_post(_scene, depsgraph):
    global _gen
    for u in depsgraph.updates:
        if isinstance(u.id, bpy.types.Object) and (u.is_updated_transform or u.is_updated_geometry):
            _gen += 1
            return


@persistent
def _load_post(_dummy):
    _walls.clear()
    _bridges.clear()
    _last.clear()
    # A file saved while it rendered
    for scene in bpy.data.scenes:
        show_after_render(scene)
    if any(is_on(s) for s in bpy.data.scenes):
        _start()


class HOME_BUILDER_OT_toggle_cutaway(bpy.types.Operator):
    bl_idname = "home_builder.toggle_cutaway"
    bl_label = "Cutaway"
    bl_description = ("Hide the walls between the view and the room as you look around, "
                      "and the ceilings you look down on")

    def execute(self, context):
        context.scene.hb_cutaway = not context.scene.hb_cutaway
        for area in context.screen.areas if context.screen else ():
            area.tag_redraw()
        return {'FINISHED'}


_keymaps = []


def register():
    bpy.utils.register_class(HOME_BUILDER_OT_toggle_cutaway)
    bpy.utils.register_class(HOME_BUILDER_OT_render_cutaway)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc is not None:
        km = kc.keymaps.new(name='Screen', space_type='EMPTY')
        _keymaps.append((km, km.keymap_items.new(
            HOME_BUILDER_OT_render_cutaway.bl_idname, 'F12', 'PRESS')))
    bpy.types.Scene.hb_cutaway = bpy.props.BoolProperty(
        name="Cutaway", default=False, update=_changed,
        description="Hide the walls between the view and the room as you look around")
    for handlers, fn in ((bpy.app.handlers.depsgraph_update_post, _depsgraph_post),
                         (bpy.app.handlers.load_post, _load_post)):
        if fn not in handlers:
            handlers.append(fn)
    try:
        if any(is_on(s) for s in bpy.data.scenes):
            _start()
    except Exception:
        pass                # bpy.data is closed while the add-on starts: load_post starts it


def unregister():
    for km, kmi in _keymaps:
        km.keymap_items.remove(kmi)
    _keymaps.clear()
    if bpy.app.timers.is_registered(_render_watch):
        bpy.app.timers.unregister(_render_watch)
    for handlers, fn in ((bpy.app.handlers.depsgraph_update_post, _depsgraph_post),
                         (bpy.app.handlers.load_post, _load_post)):
        if fn in handlers:
            handlers.remove(fn)
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    if hasattr(bpy.types.Scene, 'hb_cutaway'):
        del bpy.types.Scene.hb_cutaway
    bpy.utils.unregister_class(HOME_BUILDER_OT_render_cutaway)
    bpy.utils.unregister_class(HOME_BUILDER_OT_toggle_cutaway)
