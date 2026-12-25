"""End shelves as a finished end of a cabinet.

A cabinet can finish its left or right end with a set of end shelves. The
shelves are an End Shelves product of their own standing against that end,
so they are built, counted and cut exactly as a placed one; what makes them
an end condition is the link between the two. The cabinet leads: the shelves
take its height, depth, toe kick and style, and stay against its end however
it is moved or resized. The cabinet's own width stays the width of its box.

The link is a pair of object pointers, one each way, and counts only while
both hold and both objects are in the model: a copy of either one alone
points at the original, which does not point back, and so is not linked.
"""

import traceback

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector

from ... import hb_utils
from ...units import inch

UNIT_TAG = 'IS_END_SHELVES'
HOST_KEY = 'hb_end_shelves_host'
SIDE_KEY = 'hb_end_shelves_side'

# The choice the finished end pickers add to a side's conditions.
CHOICE = 'END_SHELVES'
CHOICE_ITEM = (CHOICE, "End Shelves",
               "Open end shelves on this end, built with the cabinet. The "
               "cabinet's side next to them is finished")

# The widest standard end shelves; the pickers say so past it.
MAX_WIDTH = inch(12.0)
WIDTH_NOTE = "End shelves over 12\" wide may need approval first."

DEFAULT_EDGE = 'COVE_1_4'
EDGE_ITEMS = [
    ('NONE', "Square", "Square shelf edges"),
    ('COVE_1_4', "1/4\" Cove", "A 1/4\" cove along the shelf edges"),
    ('RADIUS_1_8', "1/8\" Radius", "A 1/8\" radius on the shelf edges"),
    ('RADIUS_1_4', "1/4\" Radius", "A 1/4\" radius on the shelf edges"),
    ('RADIUS_3_8', "3/8\" Radius", "A 3/8\" radius on the shelf edges"),
    ('CHAMFER', "Chamfer", "Chamfered shelf edges"),
    ('OGEE', "Ogee", "An ogee along the shelf edges"),
    ('BULLNOSE', "Bullnose", "Shelf edges fully rounded over"),
]

_KIND_OF_TYPE = {'BASE': 'BASE', 'LAP_DRAWER': 'BASE', 'UPPER': 'WALL',
                 'TALL': 'TALL'}
# Cabinet cages that are products without a carcass end to finish.
_NOT_CABINETS = (UNIT_TAG, 'IS_LEG_PRODUCT', 'IS_FLOATING_SHELF',
                 'IS_MANTLE_PRODUCT', 'IS_VALANCE_PRODUCT', 'IS_LOOSE_BACK',
                 'IS_WOOD_TOP', 'hb_applied_to_cabinet_side',
                 'HB_CORNER_SINK_45')
# What copies from one set of end shelves to another.
_SETTINGS = ('corner_radius', 'shelf_quantity', 'include_back', 'square_kick',
             'include_top_rail', 'top_rail_height', 'shelf_setback',
             'edge_profile')
EPS = 1e-6


def _tff():
    from . import types_face_frame
    return types_face_frame


def _unit_key(side):
    return f'hb_end_shelves_{side.lower()}'


def _in_model(obj):
    return bool(obj.users_collection)


# ---------------------------------------------------------------------------
# The link
# ---------------------------------------------------------------------------
def unit_on(host, side):
    """The end shelves finishing host's `side` ('left' / 'right', any
    case), or None."""
    if host is None:
        return None
    unit = host.get(_unit_key(side))
    if not isinstance(unit, bpy.types.Object) or not unit.get(UNIT_TAG):
        return None
    if (unit.get(HOST_KEY) != host
            or unit.get(SIDE_KEY) != side.upper()
            or not _in_model(unit)):
        return None
    return unit


def host_of(unit):
    """The cabinet a set of end shelves finishes the end of, or None for
    end shelves standing on their own."""
    if unit is None or not unit.get(UNIT_TAG):
        return None
    host = unit.get(HOST_KEY)
    side = unit.get(SIDE_KEY)
    if not isinstance(host, bpy.types.Object) or side not in ('LEFT', 'RIGHT'):
        return None
    if host.get(_unit_key(side)) != unit or not _in_model(host):
        return None
    return host


def units(host):
    """[(side, end shelves)] finishing host's ends."""
    out = []
    for side in ('LEFT', 'RIGHT'):
        unit = unit_on(host, side)
        if unit is not None:
            out.append((side, unit))
    return out


def _link(host, side, unit):
    unit[HOST_KEY] = host
    unit[SIDE_KEY] = side.upper()
    host[_unit_key(side)] = unit


def _unlink(host, side):
    unit = unit_on(host, side)
    key = _unit_key(side)
    if key in host:
        del host[key]
    if unit is not None:
        for k in (HOST_KEY, SIDE_KEY):
            if k in unit:
                del unit[k]
    return unit


def offered(host):
    """Whether host is a cabinet whose ends can take end shelves: a
    straight base, wall or tall cabinet."""
    if host is None or not host.get(_tff().TAG_CABINET_CAGE):
        return False
    if any(host.get(tag) for tag in _NOT_CABINETS):
        return False
    cab = host.face_frame_cabinet
    if cab.corner_type != 'NONE' or cab.cabinet_type not in _KIND_OF_TYPE:
        return False
    from . import exposure
    return not exposure._on_curved_wall(host)


def condition_prop(host, side):
    """The property a finished end picker shows for one side: the one with
    End Shelves among its choices where the cabinet can take them."""
    if side in ('left', 'right') and offered(host):
        return f'{side}_finished_end_choice'
    return f'{side}_finished_end_condition'


# ---------------------------------------------------------------------------
# Following the cabinet
# ---------------------------------------------------------------------------
def _wanted_matrix(host, side, unit):
    """Where the shelves stand, in host's parent space."""
    x = (host.face_frame_cabinet.width if side == 'RIGHT'
         else -unit.face_frame_cabinet.width)
    return host.matrix_basis @ Matrix.Translation(Vector((x, 0.0, 0.0)))


def _side_depth(cab, side):
    side = side.lower()
    if getattr(cab, f'unlock_{side}_depth', False):
        return getattr(cab, f'{side}_depth', cab.depth) or cab.depth
    return cab.depth


def sync(host):
    """Bring host's end shelves in line with it. Writes only what differs;
    returns True when anything did."""
    changed = False
    cab = host.face_frame_cabinet
    for side, unit in units(host):
        uc = unit.face_frame_cabinet
        es = unit.end_shelves
        wanted = [(uc, 'height', cab.height),
                  (uc, 'depth', _side_depth(cab, side))]
        if es.kind in ('BASE', 'TALL'):
            wanted += [(uc, 'toe_kick_height', cab.toe_kick_height),
                       (uc, 'toe_kick_setback', cab.toe_kick_setback)]
        restyle = (host.get('STYLE_NAME') or '') != (unit.get('STYLE_NAME') or '')
        with _tff().suspend_recalc():
            for owner, name, value in wanted:
                if abs(getattr(owner, name) - value) > EPS:
                    setattr(owner, name, value)
                    changed = True
            if es.rounded_side != side:
                es.rounded_side = side
                changed = True
            if es.peninsula:
                es.peninsula = False
                changed = True
            if restyle and host.get('STYLE_NAME'):
                unit['STYLE_NAME'] = host['STYLE_NAME']
                _tff().recalculate_face_frame_cabinet(unit)
                changed = True
        changed = _seat(host, side, unit) or changed
    return changed


def _seat(host, side, unit):
    moved = False
    if unit.parent is not host.parent:
        unit.parent = host.parent
        hb_utils.note_parent_change()
        moved = True
    if unit.matrix_parent_inverse != host.matrix_parent_inverse:
        unit.matrix_parent_inverse = host.matrix_parent_inverse.copy()
        moved = True
    want = _wanted_matrix(host, side, unit)
    loc = want.to_translation()
    if (unit.location - loc).length > EPS:
        unit.location = loc
        moved = True
    if unit.rotation_mode != host.rotation_mode:
        unit.rotation_mode = host.rotation_mode
    if any(abs(a - b) > EPS for a, b in zip(unit.rotation_euler,
                                            host.rotation_euler)):
        unit.rotation_euler = host.rotation_euler.copy()
        moved = True
    return moved


def after_recalc(root):
    """A cabinet or a set of end shelves has just been rebuilt."""
    host = host_of(root) if root.get(UNIT_TAG) else root
    if host is not None:
        sync(host)


# ---------------------------------------------------------------------------
# Adding and taking off
# ---------------------------------------------------------------------------
def _match_collections(host, unit):
    colls = list(host.users_collection)
    for obj in [unit] + list(unit.children_recursive):
        have = list(obj.users_collection)
        for coll in colls:
            if coll not in have:
                coll.objects.link(obj)
        for coll in have:
            if coll not in colls:
                coll.objects.unlink(obj)


def _build(host, side, source=None):
    """New end shelves on host's side; the settings and width of `source`
    when given, else the product's own with the cabinet's top rail."""
    tff = _tff()
    kind = _KIND_OF_TYPE[host.face_frame_cabinet.cabinet_type]
    cls = {'BASE': tff.BaseEndShelvesFaceFrameCabinet,
           'WALL': tff.WallEndShelvesFaceFrameCabinet,
           'TALL': tff.TallEndShelvesFaceFrameCabinet}[kind]
    product = cls()
    product.create({'BASE': "Base", 'WALL': "Wall", 'TALL': "Tall"}[kind]
                   + " End Shelves")
    unit = product.obj
    es = unit.end_shelves
    with tff.suspend_recalc():
        if source is not None:
            copy_settings(source, unit)
        else:
            es.edge_profile = DEFAULT_EDGE
        _link(host, side, unit)
        sync(host)
    _match_collections(host, unit)
    if source is None and kind in ('WALL', 'TALL'):
        from . import exposure
        rail = exposure.auto_end_shelves_rail(unit)
        if rail is not None:
            es.top_rail_height = rail
    return unit


def copy_settings(source, unit):
    a, b = source.end_shelves, unit.end_shelves
    for name in _SETTINGS:
        if getattr(a, name) != getattr(b, name):
            setattr(b, name, getattr(a, name))
    width = source.face_frame_cabinet.width
    if abs(unit.face_frame_cabinet.width - width) > EPS:
        unit.face_frame_cabinet.width = width


def _standing_against(host, side):
    """End shelves already placed against host's end and matching it, not
    yet anyone's finished end."""
    from . import exposure
    left, right = exposure._find_immediate_face_frame_neighbors(host)
    unit = left if side.upper() == 'LEFT' else right
    if unit is None or not unit.get(UNIT_TAG) or host_of(unit) is not None:
        return None
    es, cab = unit.end_shelves, host.face_frame_cabinet
    if es.kind != _KIND_OF_TYPE[cab.cabinet_type] or es.peninsula:
        return None
    if abs(unit.location.z - host.location.z) > inch(0.0625):
        return None
    return unit


def attach(host, side, source=None):
    """Finish host's side with end shelves. End shelves already standing
    against that end are taken over as they are; otherwise new ones are
    built there. Returns them, or None where they are not offered."""
    if not offered(host):
        return None
    from . import exposure
    unit = unit_on(host, side)
    if unit is not None:
        if source is not None:
            copy_settings(source, unit)
        return unit
    unit = _standing_against(host, side)
    built = unit is None
    if built:
        unit = _build(host, side, source)
    else:
        _link(host, side, unit)
        sync(host)
    cab = host.face_frame_cabinet
    if getattr(cab, f'{side.lower()}_finished_end_condition') != 'FINISHED':
        setattr(cab, f'{side.lower()}_finished_end_condition', 'FINISHED')
    _refresh_exposure(host, side)
    if built:
        exposure.recalc_cabinet_exposure(unit)
    _tff().recalculate_face_frame_cabinet(host)
    return unit


def _refresh_exposure(host, side):
    """Re-read whether host's one end is covered. The other end and the
    back are not touched: nothing beside them changed."""
    from . import exposure
    side = side.lower()
    state, dishwasher, _wall = exposure._side_exposure(host, side)
    cab = host.face_frame_cabinet
    setattr(cab, f'{side}_exposure', state)
    setattr(cab, f'{side}_dishwasher_adjacent', dishwasher)


def _keep_mouldings(unit, host):
    """Anything run along the shelves that is not one of their parts (a
    crown carried past them belongs to the whole run) moves to host."""
    for child in list(unit.children):
        if child.get('hb_part_role') or child.get('CABINET_PART'):
            continue
        if child.type != 'CURVE' or child.data.bevel_object is None:
            continue
        child.location = (hb_utils.world_matrix(host).inverted_safe()
                          @ hb_utils.world_matrix(child)).to_translation()
        child.parent = host
        child.matrix_parent_inverse.identity()
    hb_utils.note_parent_change()


def detach(host, side):
    """Take the end shelves off host's side."""
    unit = _unlink(host, side)
    if unit is None:
        return False
    _keep_mouldings(unit, host)
    hb_utils.delete_obj_and_children(unit)
    _refresh_exposure(host, side)
    _tff().recalculate_face_frame_cabinet(host)
    return True


def with_units(roots):
    """`roots` and the end shelves finishing any of them, each once:
    what goes when the cabinets are deleted."""
    out = list(roots)
    for root in roots:
        for _side, unit in units(root):
            if unit not in out:
                out.append(unit)
    return out


def hand_over(old, side, new):
    """The end of `old` on `side` now belongs to `new` (a break or a
    merge): its end shelves go with it."""
    unit = _unlink(old, side)
    if unit is not None:
        _link(new, side, unit)


def copy_units(source, host, mirrored=False):
    """Give a copied cabinet end shelves of its own like the source's."""
    for side, unit in units(source):
        if mirrored:
            side = 'LEFT' if side == 'RIGHT' else 'RIGHT'
        attach(host, side, source=unit)


def width_beside(host):
    """How much the end shelves add to host's width, as (left, right)."""
    found = {side: unit.face_frame_cabinet.width
             for side, unit in units(host)}
    return found.get('LEFT', 0.0), found.get('RIGHT', 0.0)


# ---------------------------------------------------------------------------
# What to say about them
# ---------------------------------------------------------------------------
def too_wide(unit):
    return unit.face_frame_cabinet.width > MAX_WIDTH + inch(0.001)


def runs_into(unit):
    """The cabinet or appliance a set of end shelves overlaps, or None."""
    from . import exposure
    host = host_of(unit)
    if unit.parent is None or exposure._on_curved_wall(unit):
        return None
    span = exposure._neighbor_xspan(unit)
    zspan = exposure._neighbor_zspan(unit)
    tol = inch(0.0625)
    for sib in exposure._run_siblings(unit):
        if sib == host:
            continue
        x, z = exposure._neighbor_xspan(sib), exposure._neighbor_zspan(sib)
        if x is None or z is None:
            continue
        if (min(span[1], x[1]) - max(span[0], x[0]) > tol
                and min(zspan[1], z[1]) - max(zspan[0], z[0]) > tol):
            return sib
    return None


# ---------------------------------------------------------------------------
# The finished end choice, read from and written to the cabinet
# ---------------------------------------------------------------------------
def choice_get(side):
    def get(cab):
        items = _condition_items()
        if unit_on(cab.id_data, side) is not None:
            return len(items)
        cond = getattr(cab, f'{side}_finished_end_condition')
        return next((i for i, it in enumerate(items) if it[0] == cond), 0)
    return get


def choice_set(side):
    def put(cab, value):
        items = _condition_items()
        host = cab.id_data
        if value >= len(items):
            attach(host, side)
            return
        detach(host, side)
        setattr(cab, f'{side}_finished_end_condition', items[value][0])
    return put


def _condition_items():
    from .props_hb_face_frame import FIN_END_ITEMS
    return FIN_END_ITEMS


# ---------------------------------------------------------------------------
# Following moves made straight on the object (a drag, G, a typed location)
# ---------------------------------------------------------------------------
_pending = set()
_timer_armed = False
_running = False
RETRY_INTERVAL = 0.2


def flush_pending():
    """Seat the end shelves of every cabinet that moved. Returns how many
    cabinets had shelves to move."""
    global _running
    names = list(_pending)
    _pending.clear()
    moved = 0
    _running = True
    try:
        for name in names:
            host = bpy.data.objects.get(name)
            if host is None:
                continue
            try:
                moved += bool(sync(host))
            except Exception:
                traceback.print_exc()
    finally:
        _running = False
    return moved


def _timer():
    global _timer_armed
    from ..common import cabinet_groups
    if _pending and cabinet_groups._transform_in_progress():
        return RETRY_INTERVAL
    _timer_armed = False
    flush_pending()
    return None


@persistent
def _on_depsgraph_update(scene, depsgraph):
    global _timer_armed
    if _running:
        return
    for update in depsgraph.updates:
        if not update.is_updated_transform:
            continue
        obj = update.id
        if not isinstance(obj, bpy.types.Object):
            continue
        obj = obj.original
        if obj.get(HOST_KEY) is not None:
            host = host_of(obj)
            if host is not None:
                _pending.add(host.name)
        elif (obj.get('hb_end_shelves_left') is not None
                or obj.get('hb_end_shelves_right') is not None):
            _pending.add(obj.name)
    if _pending and not _timer_armed:
        _timer_armed = True
        bpy.app.timers.register(_timer, first_interval=0.0)


@persistent
def _on_load_pre(*_args):
    global _timer_armed
    _pending.clear()
    if _timer_armed and bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    _timer_armed = False


def register():
    if _on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    if _on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph_update)
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
