"""What one part of the drawing set is drawn from: a source.

In a rooms project every room is a scene of its own, and a room's
sheets are drawn from everything in it. A house keeps every level in
one scene, so its rooms are sources within that scene: a room on a
level is drawn from the walls that look into it and the things standing
in it, and nothing on the levels above or below.

    for source in scope.sources():
        with scope.active(source):
            walls = scope.room_walls(source.scene)

While a source is active, objects() and room_walls() see only its part
of its scene. With none active they see the whole scene, as before.

Another add-on may add sources of its own (a sheet for each level, a
cover sheet for the whole house) with register_source_provider; see
Source for what one carries.
"""

import contextlib

from .. import hb_house
from ..operators import elevation_mode as em


class Source:
    """One part of the drawing set.

    scene   -- the scene it is read from
    key     -- unique in the project; what its sheets are known by
    title   -- what the page list calls it ("Kitchen", "Level 1")
    level   -- a house level's uid: only what is on that level is seen
    room    -- a house room's uid on that level: only what is in it
    make_set -- fn(scene, data) filling data['sheets'] in place of the
                rooms' own rule (sheets.default_set); None for that rule
    order   -- where it goes in the set: rooms are 0, lower comes first
    """

    def __init__(self, scene, key, title, level='', room='', make_set=None,
                 order=0):
        self.scene = scene
        self.key = key
        self.title = title
        self.level = level
        self.room = room
        self.make_set = make_set
        self.order = order
        self._kept = None

    def __repr__(self):
        return f"<Source {self.key!r}>"


_active = None
_providers = []


def register_source_provider(fn):
    """fn(context) -> [Source]: added to the project's sources."""
    if fn not in _providers:
        _providers.append(fn)


def unregister_source_provider(fn):
    if fn in _providers:
        _providers.remove(fn)


@contextlib.contextmanager
def active(source):
    """Read `source` alone until the block ends."""
    global _active
    before = _active
    _active = source
    if source is not None:
        source._kept = None
    try:
        yield source
    finally:
        _active = before


def current():
    return _active


def key():
    """The active source's key, '' with none (for caches)."""
    return _active.key if _active is not None else ''


def _limited(scene):
    s = _active
    return s is not None and s.scene == scene and (s.level or s.room)


def objects(scene):
    """The scene's objects the active source sees."""
    if not _limited(scene):
        return list(scene.objects)
    kept = _kept_roots(_active)
    return [o for o in scene.objects if _root(o).name in kept]


def room_walls(scene):
    """The room's straight walls (elevation_mode.room_walls) the active
    source sees, in the same order."""
    walls = em.room_walls(scene)
    if not _limited(scene):
        return walls
    kept = _kept_roots(_active)
    return [w for w in walls if w.name in kept]


def wall_numbers(scene):
    """{wall name: n} for the room's walls, numbered along the connected
    runs of wall (find_wall_chains: closed loops first, then open runs)
    as the room's wall labels count them. A part of a house keeps to
    its own walls, in their order."""
    walls = room_walls(scene)
    if _limited(scene):
        return {w.name: i for i, w in enumerate(walls, 1)}
    numbers = {}
    try:
        from ..operators import walls as wall_ops
        for chain in wall_ops.find_wall_chains(scene):
            for wall in chain:
                numbers.setdefault(wall.name, len(numbers) + 1)
    except Exception:
        numbers = {}
    for wall in walls:
        numbers.setdefault(wall.name, len(numbers) + 1)
    return numbers


def _root(obj):
    while obj.parent is not None:
        obj = obj.parent
    return obj


def _on_level(obj, level):
    if hb_house.level_of(obj) == level.uid:
        return True
    col = level.collection
    return col is not None and col.all_objects.get(obj.name) is not None


def _kept_roots(source):
    """Names of the top-level objects a source sees, worked out once
    each time it is made active."""
    if source._kept is not None:
        return source._kept
    from .. import hb_rooms
    scene = source.scene
    level = hb_house.get_level(source.level) if source.level else None
    room = poly = None
    walls_in = None
    if level is not None and source.room:
        room = next((r for r in getattr(level, 'rooms', ())
                     if r.uid == source.room), None)
        if room is not None:
            poly = hb_rooms.room_polygon(scene, level, room)
            # The walls whose face the products hang on looks into it.
            walls_in = {w.name for w, side, _t0, _t1
                        in hb_rooms.room_faces(scene, level, room)
                        if side == 'REF'}
    kept = set()
    for obj in scene.objects:
        if obj.parent is not None:
            continue
        if level is not None and not _on_level(obj, level):
            continue
        if source.room:
            if poly is None:
                continue
            if obj.get('IS_WALL_BP'):
                if obj.name not in walls_in:
                    continue
            elif not hb_rooms._keeps(obj, room, poly):
                continue
        kept.add(obj.name)
    source._kept = kept
    return kept


# ---- The project's sources -------------------------------------------------------

def _has_products(source):
    """Does a house room have anything for its sheets to show?"""
    with active(source):
        scene = source.scene
        for wall in room_walls(scene):
            if any(em._is_product(c) for c in wall.children):
                return True
        return any(em._is_product(o) or o.get('IS_CAGE_GROUP')
                   for o in objects(scene) if o.parent is None
                   and not o.get('IS_WALL_BP'))


def house_sources(scene):
    """A house's rooms with products, level by level from the ground up."""
    house = scene.hb_house
    out = []
    levels = sorted(house.levels, key=lambda l: l.elevation)
    for level in levels:
        rooms = list(getattr(level, 'rooms', ()))
        for room in rooms:
            title = (f"{level.name} - {room.name}" if len(levels) > 1
                     else room.name)
            source = Source(scene, f"{scene.name}:{level.uid}:{room.uid}",
                            title, level=level.uid, room=room.uid)
            if _has_products(source):
                out.append(source)
    return out


def room_sources():
    """The rooms the project's sheets are drawn for: each room scene of
    a rooms project, each house room with products in a house."""
    out = []
    for scene in em._room_scenes():
        if hb_house.is_room_view(scene):
            continue                # its walls are the house's
        if scene.get(hb_house.HOUSE_SCENE_KEY):
            out += house_sources(scene)
        else:
            out.append(Source(scene, scene.name, scene.name))
    return out


def sources(context=None):
    """Every source of the project's set, in the order it is printed."""
    import bpy
    context = context or bpy.context
    out = room_sources()
    for provider in list(_providers):
        try:
            out += list(provider(context) or ())
        except Exception as exc:
            print(f"Drawings: source provider: {exc}")
    # Stable: the rooms keep their order among themselves.
    return sorted(out, key=lambda s: s.order)
