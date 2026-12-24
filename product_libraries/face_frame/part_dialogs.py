"""The face frame part dialogs whose options the inspector shows.

A door's frame, hardware, glass and shape, a stile's column, a cabinet's
pipe chase and which bottoms are finished: each kept by a right-click
dialog, shown here as a fold on the part's page (operators.dialog_fields
runs the dialog's own code). The settings a dialog cannot be read for --
a shelf's finished underside, a drawer box's size -- have fields of
their own.
"""
import bpy

from ...operators import dialog_fields, prop_proxy
from . import types_face_frame

PULL = 'ff_front_pull'
HARDWARE_TYPE = 'ff_front_hardware_type'
FRAME = 'ff_door_frame'
HARDWARE = 'ff_door_hardware'
GLASS = 'ff_door_glass'
SHAPE = 'ff_door_shape'
COLUMN = 'ff_cabinet_column'
CHASE = 'ff_pipe_chase'
BOTTOM = 'ff_finished_bottom'
BOTTOM_BAYS = 'ff_finished_bottom_bays'

SHELF_SCHEMA = 'FF_SHELF_FINISHED_BOTTOM'
BOX_SCHEMA = 'FF_DRAWER_BOX_SIZE'


def _parts():
    from .operators import ops_part_commands
    return ops_part_commands


def _has_opening(obj):
    from .operators import ops_cabinet
    return ops_cabinet._find_owning_opening(obj) is not None


def _takes_pull(obj):
    """An opening's front, or a corner cabinet's (kept on its section)."""
    return (_has_opening(obj)
            or _parts()._find_owning_corner_section(obj) is not None)


def _is_glass(obj):
    from . import props_hb_face_frame
    return bool(props_hb_face_frame.front_glass_door(obj))


def _has_column(obj):
    cls = _parts().hb_face_frame_OT_set_cabinet_column
    root = types_face_frame.find_cabinet_root(obj)
    key = cls._stile_key(obj)
    return root is not None and any(
        e.stile_key == key for e in root.face_frame_cabinet.cabinet_columns)


def _has_chase(obj):
    root = types_face_frame.find_cabinet_root(obj)
    return root is not None and root.face_frame_cabinet.chase_enabled


def _not_shelf(obj):
    # Opening the dialog on a shelf switches that shelf on, so a shelf
    # has fields of its own.
    return _parts()._fb_shelf_from_part(obj) is None


def _some_bottoms(obj):
    if not _not_shelf(obj):
        return False
    root = types_face_frame.find_cabinet_root(obj)
    return (root is not None
            and root.face_frame_cabinet.finished_bottom_type != 'NONE')


def _pull_of_category(dialog, prop):
    """A category picked starts on its first pull: a category alone is
    not a pull to set."""
    if prop != 'category' or dialog.category in ('DEFAULT', 'NO_PULL'):
        return
    pulls = [i[0] for i in _parts()._set_pull_items(dialog, bpy.context)]
    if dialog.pull not in pulls:
        dialog.pull = pulls[0]


def _custom_glass(dialog, prop):
    """Custom glass needs a description; it starts with one to change."""
    if dialog.glass_type == 'CUSTOM' and not dialog.custom.strip():
        dialog.custom = "Custom Glass"


def _register():
    reg = dialog_fields.register
    reg(PULL, 'hb_face_frame.set_front_pull', "Pull",
        # Every front in the room at once stays a command.
        skip=('scope',), when=_takes_pull, before=_pull_of_category)
    reg(HARDWARE_TYPE, 'hb_face_frame.set_front_hardware_type',
        "Hardware Type", when=_has_opening)
    reg(FRAME, 'hb_face_frame.set_door_frame', "Door Frame",
        labels={'mid_rails': "Grid Rails", 'mid_stiles': "Grid Stiles",
                'mid_stile_width': "Grid Stile Width",
                'mullion_lites_wide': "Lites Wide",
                'mullion_lites_high': "Lites High",
                'glass_top': "Top Panel Glass",
                'glass_bottom': "Bottom Panel Glass",
                'kerf_width': "Kerf Width", 'kerf_depth': "Kerf Depth",
                'kerf_rails': "Kerf Rails"})
    reg(HARDWARE, 'hb_face_frame.set_door_hardware', "Door Hardware")
    reg(GLASS, 'hb_face_frame.make_glass_door', "Glass",
        when=_is_glass, before=_custom_glass, ways=('both',))
    reg(SHAPE, 'hb_face_frame.set_door_shape', "Door Shape")
    reg(COLUMN, 'hb_face_frame.set_cabinet_column', "Cabinet Column",
        skip=('remove',), when=_has_column,
        labels={'top_block_height': "Top Block Height",
                'bottom_block_height': "Bottom Block Height",
                'floor_block_height': "Floor Block Height"})
    reg(CHASE, 'hb_face_frame.add_pipe_chase', "Pipe Chase", when=_has_chase)
    reg(BOTTOM, 'hb_face_frame.set_finished_bottom', "Finished Bottom",
        when=_not_shelf)
    reg(BOTTOM_BAYS, 'hb_face_frame.set_finished_bottom', "Finished Bottoms",
        only=('bay_flags',), when=_some_bottoms)


_register()


def blocks(context, obj, *keys):
    out = []
    for key in keys:
        out.extend(dialog_fields.blocks(context, key, obj))
    return out


def glass_interior_blocks(context, obj):
    """The interior color behind a glass door, which its cabinet style
    keeps for all of them."""
    from ...operators import options_panel
    from .library_catalog import INTERIOR_BEHIND_GLASS_FIELDS
    if not _is_glass(obj):
        return []
    style = _parts().glass_interior_style(obj)
    if style is None:
        return []
    return options_panel.field_blocks(
        context, INTERIOR_BEHIND_GLASS_FIELDS, style) + [
        ('hint', "For every glass door in %s" % style.name)]


# ---- A shelf's finished underside ----------------------------------------------

def _shelf_get(obj):
    shelf = _parts()._fb_shelf_from_part(obj)
    if shelf is None:
        return False
    coll = shelf[0].face_frame_split.splitter_widths
    return bool(shelf[1] < len(coll) and coll[shelf[1]].finished_bottom)


def _shelf_set(obj, value):
    shelf = _parts()._fb_shelf_from_part(obj)
    root = types_face_frame.find_cabinet_root(obj)
    if shelf is None or root is None:
        return
    cab = root.face_frame_cabinet
    with types_face_frame.suspend_recalc():
        if value and cab.finished_bottom_type == 'NONE':
            # The condition is the cabinet's: picking one later for this
            # shelf must not finish the cabinet's own bottoms as well.
            cab.finished_bottom_bays = types_face_frame.FINISHED_BOTTOM_BAYS_NONE
        _parts()._fb_splitter_entry(*shelf).finished_bottom = bool(value)


def shelf_blocks(context, obj):
    """Finish the underside of a shelf behind a mid rail."""
    from ...operators import options_panel
    if _parts()._fb_shelf_from_part(obj) is None:
        return []
    root = types_face_frame.find_cabinet_root(obj)
    if root is None or root.face_frame_cabinet.corner_type != 'NONE':
        return []
    if SHELF_SCHEMA not in prop_proxy._schemas:
        prop_proxy.register(SHELF_SCHEMA, {
            'finish': prop_proxy.computed(_shelf_get, _shelf_set,
                                          type='BOOLEAN')})
    out = options_panel.field_blocks(context, (
        ('bool', 'finish', "Finish This Shelf"),
    ), prop_proxy.owner(obj, SHELF_SCHEMA))
    if not _shelf_get(obj):
        return out

    def on(cab):
        return cab.finished_bottom_type != 'NONE'

    def routed(cab):
        return on(cab) and cab.finished_bottom_led_route
    out.extend(options_panel.field_blocks(context, (
        ('enum', 'finished_bottom_type', "Condition"),
        ('bool', 'finished_bottom_led_route', "LED Route", {'when': on}),
        ('distance', 'finished_bottom_route_width', "Route Width",
         {'when': routed}),
        ('distance', 'finished_bottom_route_depth', "Route Depth",
         {'when': routed}),
        ('distance', 'finished_bottom_route_inset', "Route Inset",
         {'when': routed}),
        ('bool', 'finished_bottom_light', "LED Light (Render)",
         {'when': routed}),
    ), root.face_frame_cabinet))
    return out


# ---- A drawer box's size ---------------------------------------------------------
# Kept on the opening: a size per axis, used while that axis is set by
# hand. One that is not shows the size the box was built to, and starts
# from it when it is unlocked. Goes to every drawer picked.

_AXES = {'width': 'Dim X', 'height': 'Dim Z', 'depth': 'Dim Y'}
_box_openings = []      # names of the openings the page is for


def _box_dim(opening, axis):
    from ... import hb_types
    box = next((c for c in opening.children_recursive
                if c.get('IS_DRAWER_BOX')), None)
    try:
        return float(hb_types.GeoNodeObject(box).get_input(_AXES[axis]))
    except Exception:
        return float(getattr(opening.face_frame_opening,
                             'drawer_box_' + axis))


def _box_targets(opening):
    names = list(_box_openings) if opening.name in _box_openings else []
    out = [opening] + [bpy.data.objects.get(n) for n in names
                       if n != opening.name]
    return [o for o in out if o is not None]


def _box_props(axis):
    stored, override = 'drawer_box_' + axis, 'drawer_box_override_' + axis

    def get(opening):
        op = opening.face_frame_opening
        return (float(getattr(op, stored)) if getattr(op, override)
                else _box_dim(opening, axis))

    def set(opening, value):
        with types_face_frame.suspend_recalc():
            for target in _box_targets(opening):
                op = target.face_frame_opening
                setattr(op, override, True)
                setattr(op, stored, float(value))

    def get_lock(opening):
        return bool(getattr(opening.face_frame_opening, override))

    def set_lock(opening, value):
        dims = [(t, _box_dim(t, axis)) for t in _box_targets(opening)]
        with types_face_frame.suspend_recalc():
            for target, dim in dims:
                op = target.face_frame_opening
                if value and not getattr(op, override):
                    setattr(op, stored, dim)
                setattr(op, override, bool(value))
    return {
        axis: prop_proxy.computed(get, set, unit='LENGTH', precision=4,
                                  hard_min=0.0),
        'own_' + axis: prop_proxy.computed(get_lock, set_lock,
                                           type='BOOLEAN'),
    }


def drawer_box_blocks(context, openings):
    from ...operators import options_panel
    from .operators import ops_cabinet
    openings = [o for o in openings if ops_cabinet._has_drawer_box(o)]
    if not openings:
        return []
    _box_openings[:] = [o.name for o in openings]
    if BOX_SCHEMA not in prop_proxy._schemas:
        props = {}
        for axis in _AXES:
            props.update(_box_props(axis))
        prop_proxy.register(BOX_SCHEMA, props)
    return options_panel.field_blocks(context, tuple(
        ('locked', axis, "Box " + axis.title(), {'unlock': 'own_' + axis})
        for axis in _AXES), prop_proxy.owner(openings[0], BOX_SCHEMA))
