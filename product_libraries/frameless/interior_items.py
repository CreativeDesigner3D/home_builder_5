"""Interior items on frameless cabinets.

An items interior is an interior cage that carries a list of interior
items -- roll-outs, roll-out shelves, tray dividers, adjustable shelves --
instead of the single arrayed shelf of a shelves interior. The list uses
the face frame library's interior item property group (registered on
every object as ``face_frame_opening``) and its geometry rules, so an
item builds the same parts in either library. Only the parts are made
here: frameless tags, frameless materials, and the frameless cage frame
(origin at the front-left-bottom of the interior, +Y running back).

The solver calls ``solve`` for every items interior it sizes. Parts are
wiped and rebuilt only when what they would build has changed, since the
frameless solver runs often (every drag step of a resize).
"""

import bpy
import math
from ...hb_types import GeoNodeDrawerBox
from ...units import inch
from . import solver_frameless

ITEMS_TAG = 'IS_FRAMELESS_ITEMS_INTERIOR'
PART_TAG = 'IS_FRAMELESS_ITEM_PART'
SIGNATURE_KEY = 'hb_items_signature'
PART_COUNT_KEY = 'hb_items_part_count'
PART_MENU_ID = 'HOME_BUILDER_MT_interior_part_commands'

# Wine and bar storage inserts, in menu order. Each is one mesh sized to
# the opening by the face frame library's bar storage builders.
BAR_STORAGE_KINDS = ('WINE_CUBBY', 'WINE_CELLAR', 'WINE_LATTICE', 'WINE_X',
                     'WINE_DIAGONAL', 'WINE_HALF_CIRCLE', 'STEMWARE_RACK',
                     'PLATE_RACK')

# Item kinds a frameless items interior offers, in menu order.
SUPPORTED_KINDS = ('ROLLOUT', 'PULLOUT_SHELF', 'TRAY_DIVIDERS',
                   'ADJUSTABLE_SHELF', 'HALF_DEPTH_SHELF',
                   'QUARTER_DEPTH_SHELF', 'GLASS_SHELF',
                   'CLOSET_ROD') + BAR_STORAGE_KINDS

# Interior types that build an items interior, and the item each starts
# with. Shared by Change Interior and the interior division sections.
INTERIOR_TYPE_KINDS = {
    'ROLLOUTS': 'ROLLOUT',
    'PULLOUT_SHELVES': 'PULLOUT_SHELF',
    'TRAY_DIVIDERS': 'TRAY_DIVIDERS',
    'HALF_DEPTH_SHELVES': 'HALF_DEPTH_SHELF',
    'QUARTER_DEPTH_SHELVES': 'QUARTER_DEPTH_SHELF',
    'GLASS_SHELVES': 'GLASS_SHELF',
    'CLOSET_ROD': 'CLOSET_ROD',
}
INTERIOR_TYPE_KINDS.update({kind: kind for kind in BAR_STORAGE_KINDS})

# Shelf kinds whose count follows the opening height until unlocked.
AUTO_COUNT_SHELF_KINDS = ('ADJUSTABLE_SHELF', 'HALF_DEPTH_SHELF',
                          'QUARTER_DEPTH_SHELF', 'GLASS_SHELF')

# Part kinds built from those items. Anything else an item might emit
# (a nosing, a workstation top) is left out until the library supports it.
_BUILT_KINDS = frozenset({
    'ROLLOUT_BOX', 'ROLLOUT_FRONT', 'ROLLOUT_SPACER',
    'PULLOUT_SHELF', 'PULLOUT_SPACER',
    'TRAY_DIVIDER', 'TRAY_LOCKED_SHELF',
    'ADJUSTABLE_SHELF', 'GLASS_SHELF', 'CLOSET_ROD',
}) | frozenset(BAR_STORAGE_KINDS)

# Shelves span the whole interior, including the reach behind a blind
# panel. Slide-mounted items and tray dividers stay on the door side.
_FULL_WIDTH_KINDS = frozenset({'ADJUSTABLE_SHELF', 'GLASS_SHELF'})

# Extra room on each hinged side of a door opening so a slide-mounted
# item pulls out past the hinge arms.
HINGE_CLEARANCE = inch(0.5)

_SWING_LEFT, _SWING_RIGHT, _SWING_DOUBLE = 0, 1, 2

# Interiors being solved right now. Item writes made during a solve
# (auto shelf counts, seeded roll-out boxes) fire the item update
# callback, which must not start a second solve of the same interior.
_SOLVING = set()


def is_items_interior(obj):
    return obj is not None and bool(obj.get(ITEMS_TAG))


def item_props(interior_obj):
    """The interior item list holder on an items interior."""
    return interior_obj.face_frame_opening


def _face_frame():
    from ..face_frame import solver_face_frame, types_face_frame
    return solver_face_frame, types_face_frame


# ---------------------------------------------------------------------------
# Item seeding
# ---------------------------------------------------------------------------

SEED_PENDING_KEY = 'hb_rollout_seed_pending'


def _seed_rollouts(interior_obj, item, dim_z):
    """As many standard boxes as fit the opening."""
    _solver_ff, types_ff = _face_frame()
    types_ff.seed_rollout_boxes(item, dim_z)
    _sync_rollout_heights(interior_obj, item)
    # A bought box can be taller than the standard one counted.
    system = rollout_system(interior_obj)
    while (len(item.rollout_boxes) > 1
           and types_ff.rollout_stack_height(
               item, [b.height for b in item.rollout_boxes])
           + _front_rise(system, item.rollout_boxes[0].height) > dim_z):
        item.rollout_boxes.remove(len(item.rollout_boxes) - 1)


def add_item(interior_obj, kind):
    """Append an item of ``kind`` with the same starting values the face
    frame library gives a new item. Returns the item."""
    props = item_props(interior_obj)
    _SOLVING.add(interior_obj.name)
    try:
        item = props.interior_items.add()
        item.kind = kind
        if kind == 'ROLLOUT':
            interior_obj[ROLLOUT_ROOM_KEY] = True
            _x, _y, dim_z = solver_frameless.cage_dims(interior_obj)
            _seed_rollouts(interior_obj, item, dim_z)
            if interior_obj.parent is None:
                # Not in its opening yet: counted again once it is sized.
                interior_obj[SEED_PENDING_KEY] = True
        props.interior_items_index = len(props.interior_items) - 1
    finally:
        _SOLVING.discard(interior_obj.name)
    return item


def _sync_items(interior_obj, dim_y, dim_z):
    """Auto shelf counts, and a box list for any roll-out without one."""
    solver_ff, _types_ff = _face_frame()
    if (interior_obj.get(ROLLOUT_SYSTEM_KEY)
            and not getattr(item_props(interior_obj),
                            'drawer_box_construction', '')):
        # Its own pick was just set back to the project default.
        interior_obj[ROLLOUT_ROOM_KEY] = True
    if interior_obj.parent is not None and SEED_PENDING_KEY in interior_obj:
        del interior_obj[SEED_PENDING_KEY]
        for item in item_props(interior_obj).interior_items:
            if item.kind == 'ROLLOUT':
                _seed_rollouts(interior_obj, item, dim_z)
    for item in item_props(interior_obj).interior_items:
        if (item.kind in AUTO_COUNT_SHELF_KINDS
                and not item.unlock_shelf_qty):
            height = max(0.0, dim_z - getattr(item, 'bottom_offset', 0.0))
            qty = solver_ff.auto_shelf_qty(height, dim_y)
            if item.shelf_qty != qty:
                item.shelf_qty = qty
        elif (item.kind == 'ROLLOUT' and len(item.rollout_boxes) == 0
              and item.qty > 0):
            for _ in range(item.qty):
                item.rollout_boxes.add()
        if item.kind == 'ROLLOUT':
            _types_ff.migrate_rollout_order(item)
            _sync_rollout_heights(interior_obj, item)


# ---------------------------------------------------------------------------
# Roll-outs built to a bought drawer system
# ---------------------------------------------------------------------------
#
# A box construction the host offers can name the drawer system it is
# (``box_system``, one of drawer_boxes_closets.BOX_TYPES). Roll-outs in an
# interior with that pick are built as that system's boxes: its standard
# heights and runner lengths, its side gap, boards and finish.

ROLLOUT_SYSTEM_KEY = 'hb_rollout_box_type'
ROLLOUT_SIZE_KEY = 'hb_rollout_box_size'
# On an interior whose roll-outs are built in the room's Drawer Box system
# while they have no pick of their own. Set on new roll-outs, and on every
# interior in the room when the Drawer Box setting is picked. Roll-outs
# placed before the choice existed keep the box they were drawn with.
ROLLOUT_ROOM_KEY = 'hb_rollout_room_box'


def follow_room_box(interior_obj):
    """Build this interior's roll-outs in the room's Drawer Box system."""
    if any(i.kind == 'ROLLOUT'
           for i in item_props(interior_obj).interior_items):
        interior_obj[ROLLOUT_ROOM_KEY] = True


def rollout_system(interior_obj):
    """The bought system this interior's roll-outs are built to, or ''."""
    from ... import accessory_registry
    from ..closets import drawer_boxes_closets as boxes
    code = getattr(item_props(interior_obj), 'drawer_box_construction', '')
    if code:
        entry = accessory_registry.lookup(
            'drawer_box_construction', code) or {}
        system = entry.get('box_system') or ''
    elif interior_obj.get(ROLLOUT_ROOM_KEY):
        system = solver_frameless._drawer_box_system()
        if system == solver_frameless.DRAWER_BOX_PARAMETRIC:
            return ''
    else:
        return ''
    if system == 'WOOD' or not boxes.standard_sizes(system)[0]:
        return ''
    return system


def rollout_heights(system):
    """[(label, height)] a system's roll-out boxes come in, shortest
    first."""
    from ..closets import drawer_boxes_closets as boxes
    return [(boxes.size_label(system, v, True), v)
            for v in sorted(boxes.standard_sizes(system)[0])]


def _sync_rollout_heights(interior_obj, item):
    """Hold each box of a roll-out stack to a height its system is made
    in. Once the system is cleared the boxes go back to the standard
    height they came from."""
    from ..face_frame import props_hb_face_frame as ff_props
    near = inch(0.01)
    system = rollout_system(interior_obj)
    if system:
        sizes = [v for _label, v in rollout_heights(system)]
        for box in item.rollout_boxes:
            height = min(sizes, key=lambda v: abs(v - box.height))
            if box.height_preset != 'CUSTOM':
                box.height_preset = 'CUSTOM'
            if abs(box.height - height) > 1e-5:
                box.height = height
        return
    last = interior_obj.get(ROLLOUT_SYSTEM_KEY, '')
    if not last:
        return
    sizes = [v for _label, v in rollout_heights(last)]
    presets = [(p[0], inch(ff_props.rollout_height_inches(p[0])))
               for p in ff_props.ROLLOUT_HEIGHT_PRESET_ITEMS
               if p[0] != 'CUSTOM']
    for box in item.rollout_boxes:
        if not any(abs(v - box.height) < near for v in sizes):
            continue
        # The tallest standard box that leaves room for a runner.
        under = [p for p in presets if p[1] <= box.height - inch(0.125)]
        if under:
            box.height_preset, box.height = max(under, key=lambda p: p[1])


# A bought box has no front of its own: these systems take a drawer front
# style panel across it, cut from Charcoal whatever the cabinet is, and
# banded all round. The panel is as wide as the room the box and its slides
# stand in. Its bottom edge drops the same 1/8" below the slide on every
# size and it rises past the top of the box by what is left.
# system -> (board finish, band finish)
_FRONT_LOOK = {
    'AVANTECH': ('Charcoal', 'Black'),
    'AVANTECH_ILL': ('Charcoal', 'Black'),
}
FRONT_THICKNESS = inch(0.625)
_FRONT_DROP = inch(0.125)
_FRONT_OVERHANG = inch(0.375)
# The illuminated side stands taller than the plain one on the same size.
_FRONT_EXTRA = {'AVANTECH_ILL': inch(0.25)}
_FRONT_STEP = inch(0.25)


def rollout_front_height(system, box_height):
    """How tall the front on a roll-out box is: the box (slide bottom to
    side top) plus 3/8" of overhang, to the nearest 1/4", plus what the
    system's own side adds. 0 when the system takes none."""
    if system not in _FRONT_LOOK:
        return 0.0
    steps = (box_height + _FRONT_OVERHANG) / _FRONT_STEP
    return (max(math.floor(steps + 0.5), 1) * _FRONT_STEP
            + _FRONT_EXTRA.get(system, 0.0))


def _front_rise(system, box_height):
    """How far a roll-out's front stands over the top of its box."""
    height = rollout_front_height(system, box_height)
    if height <= 0.0:
        return 0.0
    return max(height - _FRONT_DROP - box_height, 0.0)


def _rollout_front(desc, system):
    """The descriptor of the front on a sized system roll-out, or None."""
    from ..closets import drawer_boxes_closets as boxes
    height = rollout_front_height(system, desc['dims'][2])
    if height <= 0.0:
        return None
    x, y, z = desc['position']
    gap = boxes.side_gap(system)
    return {
        'kind': 'ROLLOUT_FRONT',
        'role': 'ROLLOUT_FRONT',
        'name': desc['name'].replace('Box', 'Front'),
        'orientation': 'FRONT',
        # Never below the floor of the opening.
        'position': (x - gap, y, max(z - _FRONT_DROP, min(z, 0.0))),
        'dims': (desc['dims'][0] + gap * 2.0, height, FRONT_THICKNESS),
        'item_index': desc.get('item_index', -1),
        'box_index': desc.get('box_index', -1),
        'system': system,
    }


def _system_rollout(desc, system, cavity_dy):
    """A roll-out box descriptor sized as the system's box: the longest
    runner the depth takes, and the system's gap at each side. A box that
    takes a front starts far enough back for it to stay in the cabinet."""
    from ..closets import drawer_boxes_closets as boxes
    solver_ff, _types_ff = _face_frame()
    x, y, z = desc['position']
    dx, dy, dz = desc['dims']
    if system in _FRONT_LOOK and y < FRONT_THICKNESS:
        y = FRONT_THICKNESS
        dy = max(min(dy, cavity_dy - y), 0.0)
    _h, length, _tag = boxes.size_box(system, dz, dy, dz, dy)
    inset = boxes.side_gap(system) - solver_ff.ASSEMBLY_SLIDE_GAP
    desc['position'] = (x + inset, y, z)
    desc['dims'] = (max(dx - inset * 2.0, 0.0), length, dz)
    desc['system'] = system
    desc['size'] = '%s %s' % (boxes.size_label(system, dz, True),
                              boxes.size_label(system, length, False))
    # Room above the box is the stack's to check, not the box's.
    desc['warning'] = boxes.box_warning(system, dz + inch(1.0), dy, dy)


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

def _hinge_sides(insert_obj):
    """(left, right) clearance for the hinged sides of the door insert
    that holds the interior; none for other inserts."""
    if insert_obj is None or 'Door Swing' not in insert_obj:
        return 0.0, 0.0
    swing = int(solver_frameless.prompt(insert_obj, 'Door Swing',
                                        _SWING_DOUBLE))
    left = HINGE_CLEARANCE if swing in (_SWING_LEFT, _SWING_DOUBLE) else 0.0
    right = HINGE_CLEARANCE if swing in (_SWING_RIGHT, _SWING_DOUBLE) else 0.0
    return left, right


def _owning_insert(interior_obj):
    """(insert, x of the interior's left edge inside it). An interior in
    a division section sits some way in from the insert's sides."""
    x = 0.0
    obj = interior_obj
    while obj is not None and not (obj.get('IS_FRAMELESS_OPENING_CAGE')
                                   or obj.get('IS_FRAMELESS_BAY_CAGE')):
        x += obj.location.x
        obj = obj.parent
    return obj, x


def _rects(interior_obj):
    """(full rect, door-side rect, door-side x offset) in the interior's
    own frame. The face frame item rules read the opening size and the
    per-side reveals; a hinged side gets its clearance as a reveal, but
    only where the interior reaches that side of the door opening."""
    dim_x, dim_y, dim_z = solver_frameless.cage_dims(interior_obj)
    full = {'cage_dim_x': dim_x, 'cage_dim_y': dim_y, 'cage_dim_z': dim_z,
            'reveal_left': 0.0, 'reveal_right': 0.0}
    insert_obj, x_in = _owning_insert(interior_obj)
    left, right = _hinge_sides(insert_obj)
    pocket_l, pocket_r = solver_frameless.pocket_sides(insert_obj)
    # Retracting doors: slide-mounted items fit between the pocket
    # panels and mount to them, so a pocketed side needs no hinge room.
    pocket_l = solver_frameless.POCKET_WIDTH if pocket_l else 0.0
    pocket_r = solver_frameless.POCKET_WIDTH if pocket_r else 0.0
    if pocket_l:
        left = 0.0
    if pocket_r:
        right = 0.0
    if insert_obj is not None and interior_obj.parent is not insert_obj:
        tol = inch(0.01)
        insert_dx = solver_frameless.cage_dims(insert_obj)[0]
        if x_in > tol:
            left = 0.0
        if x_in + dim_x < insert_dx - tol:
            right = 0.0
    x_offset = 0.0
    door_dx = dim_x
    blind = (solver_frameless.blind_reach(insert_obj)
             if insert_obj is not None and interior_obj.parent is insert_obj
             else None)
    if blind is not None:
        span, on_left, _panel_t = blind
        door_dx = max(0.0, dim_x - span)
        if on_left:
            x_offset = span
    x_offset += pocket_l
    door_dx = max(door_dx - pocket_l - pocket_r, 0.0)
    door = dict(full, cage_dim_x=door_dx, reveal_left=left,
                reveal_right=right)
    return full, door, x_offset


def descriptors(interior_obj):
    """Part descriptors for every supported item, in interior-local
    coordinates."""
    solver_ff, _types_ff = _face_frame()
    props = item_props(interior_obj)
    full, door, x_offset = _rects(interior_obj)
    # Shelf stacks behind retracting doors take the face frame library's
    # pocket clearances, which it reads off the door mechanism.
    insert_obj, _x = _owning_insert(interior_obj)
    pocket_l, pocket_r = solver_frameless.pocket_sides(insert_obj)
    opening_ff = None
    if pocket_l or pocket_r:
        from types import SimpleNamespace
        opening_ff = SimpleNamespace(
            door_mechanism='RETRACTING',
            hinge_side=('DOUBLE' if pocket_l and pocket_r
                        else 'LEFT' if pocket_l else 'RIGHT'))
    system = rollout_system(interior_obj)
    out = []
    for desc in solver_ff.interior_item_descriptors(None, full, None, props,
                                                    opening_ff):
        if desc['kind'] in _FULL_WIDTH_KINDS:
            out.append(desc)
    for desc in solver_ff.interior_item_descriptors(None, door, None, props):
        kind = desc['kind']
        if kind not in _BUILT_KINDS or kind in _FULL_WIDTH_KINDS:
            continue
        if x_offset:
            x, y, z = desc['position']
            desc['position'] = (x + x_offset, y, z)
        if system and kind == 'ROLLOUT_BOX':
            _system_rollout(desc, system, door['cage_dim_y'])
            front = _rollout_front(desc, system)
            if front is not None:
                out.append(front)
        out.append(desc)
    return out


def _signature(interior_obj, descs):
    root = solver_frameless.cabinet_root(interior_obj)
    props = item_props(interior_obj)
    system = rollout_system(interior_obj)
    parts = []
    for d in descs:
        parts.append((
            d['role'], d['name'], d.get('orientation', 'HORIZONTAL'),
            tuple(round(v, 5) for v in d['position']),
            tuple(round(v, 5) for v in d['dims']),
            d.get('item_index', -1), d.get('box_index', -1),
            d.get('warning', ''),
        ))
    scoops = tuple(bool(getattr(i, 'finger_scoop', True))
                   for i in props.interior_items)
    notches = tuple(
        tuple((bool(b.sink_duo), round(b.sink_duo_notch_width, 5),
               round(b.sink_duo_notch_depth, 5), b.galley_top)
              for b in i.rollout_boxes)
        for i in props.interior_items)
    extras = (
        scoops,
        notches,
        getattr(props, 'drawer_box_construction', ''),
        # With what its fronts are cut from, so a change of that rebuilds
        # the ones already drawn.
        (system, _FRONT_LOOK[system]) if system in _FRONT_LOOK else system,
        getattr(props, 'drawer_slides', ''),
        bool(root.get('Finished Interior', False)) if root else False,
        int(root.get('CABINET_STYLE_INDEX', 0)) if root else 0,
    )
    return repr((parts, extras))


def _item_parts(interior_obj):
    return [c for c in interior_obj.children if c.get(PART_TAG)]


def _remove_part(obj):
    for child in list(obj.children):
        _remove_part(child)
    data = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if isinstance(data, bpy.types.Mesh) and data.users == 0:
        bpy.data.meshes.remove(data)


def _tag(obj, interior_obj, desc):
    obj.parent = interior_obj
    obj[solver_frameless.PART_ROLE_KEY] = desc['role']
    obj[PART_TAG] = True
    obj['IS_FRAMELESS_INTERIOR_PART'] = True
    obj['MENU_ID'] = PART_MENU_ID
    obj.location = desc['position']


def _create_mesh_part(interior_obj, desc):
    """A cutpart laid out like the face frame interior parts: HORIZONTAL
    has length +X, width +Y, thickness +Z from the front-left-bottom;
    VERTICAL stands on its back-bottom corner, length up, width forward."""
    from .types_frameless import CabinetPart
    part = CabinetPart()
    part.create(desc['name'])
    _tag(part.obj, interior_obj, desc)
    part.obj['Finish Top'] = False
    part.obj['Finish Bottom'] = False
    if desc.get('orientation') == 'VERTICAL':
        part.obj.rotation_euler.y = math.radians(-90)
        part.set_input('Mirror Y', True)
        part.set_input('Mirror Z', True)
    elif desc.get('orientation') == 'FRONT':
        # Stands on its bottom edge with its back at the position given.
        part.obj.rotation_euler.x = math.radians(90)
    length, width, thickness = desc['dims']
    part.set_input('Length', max(length, 0.0))
    part.set_input('Width', max(width, 0.0))
    part.set_input('Thickness', max(thickness, 0.0))
    return part.obj


# Boards the finish library has no material for, and the one each looks
# like: it is copied under the board's own name, so the part reads as the
# board it is cut from.
_BOARD_LOOKS_LIKE = {'Charcoal': 'Storm Silver Gray'}


def _front_board_material(name):
    """The material of the board a roll-out front is cut from."""
    from ..closets import pulls_closets
    mat = pulls_closets.load_finish_material(name)
    if mat is None and name in _BOARD_LOOKS_LIKE:
        look = pulls_closets.load_finish_material(_BOARD_LOOKS_LIKE[name])
        if look is not None:
            mat = look.copy()
            mat.name = name
    return mat


def _create_rollout_front(interior_obj, desc):
    """The panel across a bought roll-out box, in its system's own board
    and banding rather than the cabinet's."""
    from ..closets import pulls_closets
    from ...hb_types import GeoNodeObject
    _solver_ff, types_ff = _face_frame()
    obj = _create_mesh_part(interior_obj, desc)
    obj[types_ff.TAG_ROLLOUT_ITEM_INDEX] = desc['item_index']
    obj[types_ff.TAG_ROLLOUT_BOX_INDEX] = desc['box_index']
    obj[solver_frameless.OWN_BOARD_KEY] = True
    part = GeoNodeObject(obj)
    board, band = _FRONT_LOOK[desc['system']]
    for mat, names in (
            (_front_board_material(board),
             ('Top Surface', 'Bottom Surface')),
            (pulls_closets.load_finish_material(band),
             ('Edge W1', 'Edge W2', 'Edge L1', 'Edge L2'))):
        if mat is None:
            continue
        for name in names:
            try:
                part.set_input(name, mat)
            except Exception:
                pass
    return obj


def _create_glass_shelf(interior_obj, desc):
    """A glass shelf: laid out like any shelf, but glass rather than
    sheet stock, so it is not a cabinet part and the style pass leaves
    its material alone."""
    from .props_hb_frameless import get_or_create_glass_material
    obj = _create_mesh_part(interior_obj, desc)
    del obj['CABINET_PART']
    glass = get_or_create_glass_material()
    from ...hb_types import GeoNodeObject
    part = GeoNodeObject(obj)
    for name in ('Top Surface', 'Bottom Surface', 'Edge W1', 'Edge W2',
                 'Edge L1', 'Edge L2'):
        try:
            part.set_input(name, glass)
        except Exception:
            pass
    return obj


def _create_closet_rod(interior_obj, desc):
    """A hang rod across the opening, built from the closet library's
    rod with the room's rod profile and finish. Hardware, not a cabinet
    part."""
    from ...hb_types import GeoNodeObject
    from ..closets import const_closets as closet_const
    rod = GeoNodeObject()
    rod.create('GeoNodeClosetRod', desc['name'])
    _tag(rod.obj, interior_obj, desc)
    rod.set_input('Dim X', desc['dims'][0])
    rod.set_input('Radius', closet_const.ROD_RADIUS)
    rod.set_input('Cup Depth', closet_const.ROD_CUP_DEPTH)
    rod.set_input('Cup Depth 2', closet_const.ROD_CUP_DEPTH_2)
    props = getattr(bpy.context.scene, 'hb_closets', None)
    rod.set_input('Is Oval',
                  getattr(props, 'closet_rod_type', 'OVAL') == 'OVAL')
    try:
        from ..closets import pulls_closets
        mat = pulls_closets.load_finish_material(
            getattr(props, 'closet_rod_finish', 'Polished Chrome'))
        if mat is not None:
            rod.set_input('Material', mat)
    except Exception:
        pass
    return rod.obj


def _create_rollout_box(interior_obj, desc):
    _solver_ff, types_ff = _face_frame()
    box = GeoNodeDrawerBox()
    box.create(desc['name'])
    _tag(box.obj, interior_obj, desc)
    props = item_props(interior_obj)
    types_ff.FaceFrameCabinet._stamp_drawer_box_construction(box.obj, props)
    dx, dy, dz = desc['dims']
    box.set_input('Dim X', max(dx, 0.0))
    box.set_input('Dim Y', max(dy, 0.0))
    box.set_input('Dim Z', max(dz, 0.0))
    item_index = desc.get('item_index', -1)
    box.obj[types_ff.TAG_ROLLOUT_ITEM_INDEX] = item_index
    box.obj[types_ff.TAG_ROLLOUT_BOX_INDEX] = desc.get('box_index', -1)
    box_props = types_ff.rollout_box_props(interior_obj, item_index,
                                           desc.get('box_index', -1))
    if box_props is not None and getattr(box_props, 'sink_duo', False):
        types_ff.FaceFrameCabinet._apply_sink_duo_notch(
            box.obj, dx, dy, dz, box_props)
    system = desc.get('system')
    if system:
        from ..closets import drawer_boxes_closets as boxes
        boxes.style_box(box, system)
        if system in _FRONT_LOOK:
            box.set_input('Remove Subfront', True)
        box.obj[ROLLOUT_SYSTEM_KEY] = system
        box.obj[ROLLOUT_SIZE_KEY] = desc['size']
        if desc['warning']:
            box.obj['hb_box_warning'] = desc['warning']
        return box.obj
    item = types_ff.rollout_item_props(interior_obj, item_index)
    if item is None or getattr(item, 'finger_scoop', True):
        types_ff.FaceFrameCabinet._apply_finger_scoop(
            box.obj, dx, dz, box.get_input('Material Thickness'))
    return box.obj


def _solve_rollout_slides(parts):
    """Slides on the rollouts of an interior, while the project shows
    them. A rollout is drawn closed, so both halves go on its box."""
    from ..common import drawer_slides
    shown = drawer_slides.shown()
    solver_ff, _types_ff = _face_frame()
    for obj in parts:
        if not obj.get('IS_DRAWER_BOX'):
            continue
        if not shown:
            drawer_slides.clear(obj)
            continue
        box = GeoNodeDrawerBox(obj)
        dims = tuple(box.get_input(k) for k in ('Dim X', 'Dim Y', 'Dim Z'))
        system = obj.get(ROLLOUT_SYSTEM_KEY)
        gap = solver_ff.ASSEMBLY_SLIDE_GAP
        if system:
            from ..closets import drawer_boxes_closets as boxes
            gap = boxes.side_gap(system)
        riding, fixed = drawer_slides.parts(
            dims, gap, obj.location.z,
            obj.get('DRAWER_SLIDES_NAME') or '',
            box.get_input('Material Thickness'),
            # A bought box is as deep as the slide it comes with.
            dims[1] if system else None)
        drawer_slides.place(obj, riding + fixed, obj)


def _create_bar_storage(interior_obj, desc):
    """A wine or bar storage insert: one mesh built to the opening. Not a
    cutpart -- it is a bought unit, so cut lists leave it out."""
    from ..face_frame import bar_storage
    width, depth, height = desc['dims']
    obj = bar_storage.build_bar_storage_object(desc['kind'], desc['name'],
                                               width, height, depth)
    if obj is None:
        return None
    for coll in interior_obj.users_collection:
        coll.objects.link(obj)
        break
    else:
        bpy.context.scene.collection.objects.link(obj)
    _tag(obj, interior_obj, desc)
    return obj


def _paint_finish(root, objs):
    """Bar storage is finished to match the exterior."""
    if root is None or not objs:
        return
    try:
        style = _cabinet_style(root)
        mat = style.get_finish_material()[0] if style else None
    except Exception:
        mat = None
    if mat is None:
        return
    for obj in objs:
        mesh = obj.data
        if mesh is None:
            continue
        if mesh.materials:
            mesh.materials[0] = mat
        else:
            mesh.materials.append(mat)


def _cabinet_style(root):
    from ... import hb_project
    scene = hb_project.get_main_scene()
    styles = getattr(getattr(scene, 'hb_frameless', None),
                     'cabinet_styles', None)
    if not styles:
        return None
    index = int(root.get('CABINET_STYLE_INDEX', 0))
    return styles[index] if index < len(styles) else styles[0]


def _paint(root, parts):
    """Rebuilt cutparts miss the style pass that painted the rest of the
    cabinet, so they take the interior faces and cabinet banding here."""
    if root is None or not parts:
        return
    try:
        style = _cabinet_style(root)
        if style is None:
            return
        if root.get('Finished Interior', False):
            face, _ = style.get_finish_material()
        else:
            face, _ = style.get_interior_material()
        edge, _front_edge = style.get_edge_materials()
        shelf_edge = style.get_shelf_edge_material(
            bool(root.get('Finished Interior', False)))
    except Exception:
        return
    from ...hb_types import GeoNodeObject
    from . import edgebanding_frameless
    carcass_edge = edge
    for obj in parts:
        part = GeoNodeObject(obj)
        edge = (shelf_edge if edgebanding_frameless.is_loose_shelf(obj)
                else carcass_edge)
        for name, mat in (('Top Surface', face), ('Bottom Surface', face),
                          ('Edge W1', edge), ('Edge W2', edge),
                          ('Edge L1', edge), ('Edge L2', edge)):
            try:
                part.set_input(name, mat)
            except Exception:
                pass


def _keep_with(objs, like):
    """Keep built parts (and anything hung on them, such as cutters) in
    the collections of the cage they belong to. Parts are created in the
    active scene, which is not the cabinet's room when a rebuild runs
    while another room is open."""
    wanted = list(like.users_collection)
    if not wanted:
        return
    wanted_set = set(wanted)
    for obj in objs:
        if obj is None:
            continue
        for each in (obj, *obj.children_recursive):
            if set(each.users_collection) == wanted_set:
                continue
            for coll in list(each.users_collection):
                coll.objects.unlink(each)
            for coll in wanted:
                coll.objects.link(each)


def solve(interior_obj, force=False):
    """Build the parts of one items interior."""
    if interior_obj.name in _SOLVING:
        return
    _SOLVING.add(interior_obj.name)
    try:
        _dim_x, dim_y, dim_z = solver_frameless.cage_dims(interior_obj)
        _sync_items(interior_obj, dim_y, dim_z)
        descs = descriptors(interior_obj)
        signature = _signature(interior_obj, descs)
        existing = _item_parts(interior_obj)
        if (not force and interior_obj.get(SIGNATURE_KEY) == signature
                and interior_obj.get(PART_COUNT_KEY) == len(existing)):
            # Parts an older rebuild left in another room come home.
            _solve_rollout_slides(existing)
            _keep_with(existing, interior_obj)
            return
        for obj in existing:
            _remove_part(obj)
        built = []
        painted = []
        finished = []
        for desc in descs:
            if desc['kind'] == 'ROLLOUT_BOX':
                built.append(_create_rollout_box(interior_obj, desc))
            elif desc['kind'] == 'ROLLOUT_FRONT':
                built.append(_create_rollout_front(interior_obj, desc))
            elif desc['kind'] == 'GLASS_SHELF':
                built.append(_create_glass_shelf(interior_obj, desc))
            elif desc['kind'] == 'CLOSET_ROD':
                built.append(_create_closet_rod(interior_obj, desc))
            elif desc['kind'] in BAR_STORAGE_KINDS:
                obj = _create_bar_storage(interior_obj, desc)
                if obj is not None:
                    built.append(obj)
                    finished.append(obj)
            else:
                obj = _create_mesh_part(interior_obj, desc)
                built.append(obj)
                painted.append(obj)
        _solve_rollout_slides(built)
        _keep_with(built, interior_obj)
        root = solver_frameless.cabinet_root(interior_obj)
        _paint(root, painted)
        _paint_finish(root, finished)
        interior_obj[SIGNATURE_KEY] = signature
        interior_obj[PART_COUNT_KEY] = len(built)
        # Remembered so clearing the pick can put the heights back.
        system = rollout_system(interior_obj)
        if system:
            interior_obj[ROLLOUT_SYSTEM_KEY] = system
        elif ROLLOUT_SYSTEM_KEY in interior_obj:
            del interior_obj[ROLLOUT_SYSTEM_KEY]
    finally:
        _SOLVING.discard(interior_obj.name)


def on_props_changed(obj):
    """Item property callback for an items interior or a drawer opening:
    re-solve its cabinet."""
    if obj is None or obj.name in _SOLVING:
        return
    if solver_frameless.cabinet_root(obj) is None:
        return
    _solver_ff, types_ff = _face_frame()
    if types_ff._RECALC_SUSPEND_DEPTH > 0:
        # A preset writing its height; the outer callback solves once.
        return
    solver_frameless.recalculate_cabinet(obj)


# ---------------------------------------------------------------------------
# Drawers: box construction and the inserts inside the box
# ---------------------------------------------------------------------------
#
# A drawer or pullout opening keeps its box construction pick and its
# accessories on the opening cage, in the same property group the face
# frame library uses. Accessories that carry a render hint build real
# inserts inside the drawer box with the face frame insert builders.

DRAWER_INSERT_TAG = 'IS_FRAMELESS_DRAWER_INSERT'
INSERT_SIGNATURE_KEY = 'hb_insert_signature'
_STAMP_KEYS = ('DRAWER_BOX_CONSTRUCTION', 'DRAWER_BOX_CONSTRUCTION_NAME',
               'DRAWER_SLIDES', 'DRAWER_SLIDES_NAME')

_insert_builder_cls = None


def _insert_builder():
    """The face frame insert builders, bound to an object that tags what
    they make as frameless parts. The builders read only the box and the
    item list, never a face frame cabinet."""
    global _insert_builder_cls
    if _insert_builder_cls is None:
        _solver_ff, types_ff = _face_frame()

        class FramelessDrawerInserts(types_ff.FaceFrameCabinet):
            def __init__(self):
                pass

            def _emit_drawer_insert(self, box_obj, name, mb, role=None):
                obj = super()._emit_drawer_insert(box_obj, name, mb, role)
                if obj is not None:
                    obj[DRAWER_INSERT_TAG] = True
                    obj['IS_FRAMELESS_INTERIOR_PART'] = True
                    obj['MENU_ID'] = PART_MENU_ID
                return obj

        _insert_builder_cls = FramelessDrawerInserts
    return _insert_builder_cls()


def drawer_opening_for(obj):
    """The drawer or pullout opening at or above ``obj`` (the opening, its
    front, the box or an insert), or None."""
    while obj is not None:
        if obj.get('IS_FRAMELESS_OPENING_CAGE'):
            break
        obj = obj.parent
    if obj is None:
        return None
    for child in obj.children:
        if child.get('IS_DRAWER_FRONT') or child.get('IS_PULLOUT_FRONT'):
            return obj
    return None


def drawer_accessories(opening_obj):
    return [it for it in item_props(opening_obj).interior_items
            if it.kind == 'ACCESSORY']


def _item_signature(item):
    values = []
    for prop in item.bl_rna.properties:
        if prop.identifier == 'rna_type' or prop.type in ('COLLECTION',
                                                          'POINTER'):
            continue
        value = getattr(item, prop.identifier)
        if isinstance(value, float):
            value = round(value, 5)
        elif not isinstance(value, (int, str, bool)):
            try:
                value = tuple(round(v, 5) for v in value)
            except TypeError:
                value = str(value)
        values.append(value)
    return tuple(values)


def _stamp_box(box_obj, props):
    """Tag the box with the opening's construction and slides picks; a
    cleared pick takes its tag off again."""
    _solver_ff, types_ff = _face_frame()
    for key in _STAMP_KEYS:
        if key in box_obj:
            del box_obj[key]
    types_ff.FaceFrameCabinet._stamp_drawer_box_construction(box_obj, props)


def _paint_inserts(root, inserts):
    if root is None or not inserts:
        return
    try:
        style = _cabinet_style(root)
        mat = style.get_interior_material()[0] if style else None
    except Exception:
        mat = None
    if mat is None:
        return
    for obj in inserts:
        mesh = obj.data
        if mesh is not None and not mesh.materials:
            mesh.materials.append(mat)


NOTCH_SIGNATURE_KEY = 'hb_notch_signature'
_NOTCH_MOD = 'Sink Duo Notch'


def _solve_drawer_notch(box_obj, props, dims):
    """U-shaped (sink duo) drawer box: the face frame notch, kept in step
    with the opening's pick on a box that is not rebuilt each solve."""
    on = bool(getattr(props, 'sink_duo', False))
    signature = repr((on, round(props.sink_duo_notch_width, 5),
                      round(props.sink_duo_notch_depth, 5))
                     + ((tuple(round(v, 5) for v in dims),) if on else ()))
    if box_obj.get(NOTCH_SIGNATURE_KEY, repr((False, 0.0, 0.0))) == signature:
        return
    mod = box_obj.modifiers.get(_NOTCH_MOD)
    if mod is not None:
        box_obj.modifiers.remove(mod)
    for child in list(box_obj.children):
        if child.name.split('.')[0] == 'Sink Duo Cutter':
            _remove_part(child)
    for key in ('SINK_DUO', 'SINK_DUO_NOTCH_WIDTH', 'SINK_DUO_NOTCH_DEPTH'):
        if key in box_obj:
            del box_obj[key]
    if on:
        _solver_ff, types_ff = _face_frame()
        types_ff.FaceFrameCabinet._apply_sink_duo_notch(box_obj, *dims, props)
    box_obj[NOTCH_SIGNATURE_KEY] = signature


def solve_drawer_inserts(opening_obj, box_obj, dims, hidden):
    """Stamp the box, cut its U-notch and rebuild its inserts when
    anything that shapes them has changed."""
    props = item_props(opening_obj)
    _stamp_box(box_obj, props)
    _solve_drawer_notch(box_obj, props, dims)
    # A hamper or trash pullout shows its model in place of the box.
    from . import pullout_models
    pullout_models.solve(opening_obj, box_obj, dims, hidden)
    items = [it for it in drawer_accessories(opening_obj)
             if getattr(it, 'accessory_render', '')]
    existing = [c for c in box_obj.children if c.get(DRAWER_INSERT_TAG)]
    if not items and not existing:
        if INSERT_SIGNATURE_KEY in box_obj:
            del box_obj[INSERT_SIGNATURE_KEY]
        return
    builder = _insert_builder()
    dx, dy, dz = dims
    signature = repr((
        tuple(round(v, 5) for v in dims),
        tuple(round(v, 5) for v in builder._drawer_box_interior(box_obj)),
        tuple(_item_signature(it) for it in items),
        bool(hidden),
        int(solver_frameless.cabinet_root(opening_obj).get(
            'CABINET_STYLE_INDEX', 0)),
    ))
    if (box_obj.get(INSERT_SIGNATURE_KEY) == signature
            and box_obj.get(PART_COUNT_KEY) == len(existing)):
        _keep_with(existing, box_obj)
        return
    for obj in existing:
        _remove_part(obj)
    if items:
        builder._spawn_drawer_inserts(box_obj, dx, dy, dz, props)
    built = [c for c in box_obj.children if c.get(DRAWER_INSERT_TAG)]
    _keep_with(built, box_obj)
    for obj in built:
        obj.hide_viewport = hidden
        obj.hide_render = hidden
    _paint_inserts(solver_frameless.cabinet_root(opening_obj), built)
    box_obj[INSERT_SIGNATURE_KEY] = signature
    box_obj[PART_COUNT_KEY] = len(built)


def add_drawer_accessory(opening_obj, code):
    """Append the accessory ``code`` from the host's list to a drawer.
    Returns the item, or None when the code is unknown."""
    from ... import accessory_registry
    entry = accessory_registry.find(code)
    if not entry:
        return None
    props = item_props(opening_obj)
    _SOLVING.add(opening_obj.name)
    try:
        item = props.interior_items.add()
        item.kind = 'ACCESSORY'
        item.accessory_label = entry.get('name', code)
        item.accessory_code = code
        item.accessory_render = (entry.get('render') or '').upper()
        props.interior_items_index = len(props.interior_items) - 1
    finally:
        _SOLVING.discard(opening_obj.name)
    return item


# ---------------------------------------------------------------------------
# Catalog accessories in a door or open opening
# ---------------------------------------------------------------------------
#
# Accessories picked from the host's catalog for a door or open opening
# (pantry hardware, door-mounted racks, blind corner hardware and so on)
# are kept on the opening itself, or on the division section they were
# added to, as ACCESSORY items in the same property group the face frame
# library uses. They live on the opening rather than its interior so that
# changing or splitting the interior keeps them. They drive reports and
# drawings, and opening_accessories builds their units in 3D.

# Host keys a door or open opening offers, as in the face frame library.
# Pull-out units (trash roll-outs, can storage, hampers...) stand in the
# opening behind its door; a pull-out front names its own unit instead
# (pullout_accessory_code, hb_frameless.pullout_model).
PULLOUT_ACCESSORY_HOST = 'opening_interior_pullout'
OPENING_ACCESSORY_HOSTS = frozenset({
    PULLOUT_ACCESSORY_HOST,
    'opening_interior_accessory', 'tall_pantry', 'behind_door_rollout',
    'pullout_board', 'tilt_out', 'closet_rod',
})
DOOR_ACCESSORY_HOST = 'door_mounted'
BLIND_ACCESSORY_HOST = 'blind_corner_hardware'


def accessory_host(obj):
    """The door or open opening (or division section) at or above
    ``obj`` that keeps catalog accessories, or None. Drawers and
    pullouts keep theirs on the drawer (``drawer_accessories``), and an
    opening split into smaller openings has none of its own."""
    cur = obj
    while cur is not None:
        if (cur.get('IS_FRAMELESS_INTERIOR_SECTION')
                or cur.get('IS_FRAMELESS_OPENING_CAGE')
                or cur.get('IS_FRAMELESS_BAY_CAGE')):
            break
        cur = cur.parent
    if cur is None:
        return None
    if cur.get('IS_FRAMELESS_INTERIOR_SECTION'):
        return cur
    if drawer_opening_for(cur) is not None:
        return None
    for child in cur.children:
        if child.get('IS_FRAMELESS_INTERIOR_CAGE'):
            continue
        if (solver_frameless.is_cage_link(child)
                or child.get('IS_DRAWER_FRONT')
                or child.get('IS_PULLOUT_FRONT')):
            return None
    return cur


def accessory_hosts_for(host_obj):
    """Catalog host keys whose accessories go in ``host_obj``: blind
    corner hardware in a blind corner's opening, otherwise the opening
    accessories, plus door-mounted ones behind a door."""
    if host_obj is None:
        return set()
    insert_obj, _x = _owning_insert(host_obj)
    if insert_obj is None:
        insert_obj = host_obj
    if solver_frameless.blind_reach(insert_obj) is not None:
        return {BLIND_ACCESSORY_HOST}
    hosts = set(OPENING_ACCESSORY_HOSTS)
    if 'Door Swing' in insert_obj:
        hosts.add(DOOR_ACCESSORY_HOST)
    return hosts


def catalog_for(host_obj):
    """Catalog entries (with their ``host``) that go in ``host_obj``."""
    from ... import accessory_registry
    hosts = accessory_hosts_for(host_obj)
    return [it for it in accessory_registry.all_items()
            if it.get('host') in hosts and it.get('code')]


def opening_accessories(host_obj):
    """(index, item) for each ACCESSORY item kept on ``host_obj``."""
    if host_obj is None:
        return []
    return [(i, it) for i, it in enumerate(item_props(host_obj).interior_items)
            if it.kind == 'ACCESSORY']


def add_opening_accessory(host_obj, code):
    """Append the catalog accessory ``code`` to a door or open opening.
    Returns the item, or None when the code isn't one the opening takes."""
    entry = next((it for it in catalog_for(host_obj)
                  if it.get('code') == code), None)
    if entry is None:
        return None
    props = item_props(host_obj)
    item = props.interior_items.add()
    item.kind = 'ACCESSORY'
    item.accessory_label = entry.get('name', code)
    item.accessory_code = code
    item.accessory_render = (entry.get('render') or '').upper()
    props.interior_items_index = len(props.interior_items) - 1
    return item
