"""The closet part dialogs whose options the inspector shows.

A front's style and pull, a drawer's box and tray, a division's columns,
a cleat, a corner's interior: each kept by a right-click dialog, shown
on the part's page (operators.dialog_fields runs the dialog's own code).
A fixed shelf and a continuous top are read another way -- one dialog
keeps which side it is set from, the other measures from where the top
stood when it opened -- so they have fields of their own.
"""

from ... import hb_types, units
from ...operators import dialog_fields, prop_proxy
from ..common import part_edges
from . import const_closets as const
from . import materials_closets
from . import types_closets as tc

SHELF_SCHEMA = 'CL_FIXED_SHELF'
TOP_SCHEMA = 'CL_CONTINUOUS_TOP'
EDGES_SCHEMA = 'CL_PART_EDGES'
EDGES_GROUP = 'cl_part_edges'

ROD = 'cl_rod'
CORNER = 'cl_corner_opening'

# Shown open, as the part's first fields; the rest fold.
_INLINE = ('cl_adj_shelf', 'cl_cleat', 'cl_bay_cleat', 'cl_l_divider', ROD)
_FOLDS = ('cl_front_style', 'cl_front_pull', 'cl_drawer_options',
          'cl_division', CORNER, 'cl_part_comments')

# The dialogs a part's page holds: left out of its quick actions.
ON_PAGE = ('hb_closets.adj_shelf_prompts', 'hb_closets.fixed_shelf_prompts',
           'hb_closets.cleat_prompts', 'hb_closets.bay_cleat_prompts',
           'hb_closets.l_divider_prompts', 'hb_closets.rod_prompts',
           'hb_closets.front_style', 'hb_closets.front_pull',
           'hb_closets.drawer_accessory', 'hb_closets.divide_opening',
           'hb_closets.corner_opening_prompts',
           'hb_closets.continuous_top_prompts', 'hb_closets.part_comments',
           'home_builder.part_edgebanding')


def _ops():
    from .operators import ops_closet
    return ops_closet


def _role(*roles):
    return lambda obj: obj.get('hb_part_role') in roles


_is_front = _role(tc.PART_ROLE_DOOR, tc.PART_ROLE_DRAWER_FRONT)


def _in_corner(obj):
    """A corner's opening, or a rod hung in one."""
    return bool(obj.get(tc.TAG_CORNER_OPENING_CAGE)
                or (obj.get('hb_part_role') == tc.PART_ROLE_ROD
                    and obj.get('hb_l_index') is not None))


def _register():
    reg = dialog_fields.register
    reg('cl_adj_shelf', 'hb_closets.adj_shelf_prompts', "Shelf")
    reg('cl_cleat', 'hb_closets.cleat_prompts', "Cleat",
        keeps=('full_width',))
    reg('cl_bay_cleat', 'hb_closets.bay_cleat_prompts', "Cleat",
        keeps=('full_length',))
    reg('cl_l_divider', 'hb_closets.l_divider_prompts', "Fixed L Shelf")
    # The rest of a rod's settings are its opening's, on the page already.
    reg(ROD, 'hb_closets.rod_prompts', "Rod", only=('from_top',),
        labels={'from_top': "From Top"})
    reg('cl_front_style', 'hb_closets.front_style', "Front Style",
        when=_is_front)
    reg('cl_front_pull', 'hb_closets.front_pull', "Front Pull", when=_is_front)
    reg('cl_drawer_options', 'hb_closets.drawer_accessory', "Drawer Options",
        # Resizing the drawer to its tray is a command, in the menu.
        skip=('resize_to_fit',),
        labels={'override_depth': "Override Depth",
                'override_height': "Override Height"})
    reg('cl_division', 'hb_closets.divide_opening', "Division Columns",
        kwargs={'edit': True}, when=_role(tc.PART_ROLE_DIVISION),
        labels={'share': lambda i: "Column %d Equal" % (i + 1),
                'widths': lambda i: "Column %d Width" % (i + 1)})
    reg(CORNER, 'hb_closets.corner_opening_prompts', "Corner Opening",
        when=_in_corner)
    reg('cl_part_comments', 'hb_closets.part_comments', "Comments")


_register()


# ---- Fixed shelf ---------------------------------------------------------------
# The height of the opening above or below the shelf; setting one moves
# the shelf and the other follows.

def _shelf_dialog(shelf):
    """The shelf's own dialog, opened on it."""
    return dialog_fields._open(
        dialog_fields.Spec('hb_closets.fixed_shelf_prompts', "Fixed Shelf"),
        shelf)


def _move_shelf(shelf, which, preset, height=None):
    opened = _shelf_dialog(shelf)
    if opened is None:
        return
    dialog, context = opened
    dialog.set_height_location = which.upper()
    setattr(dialog, which + '_opening_preset', preset)
    if height is not None:
        setattr(dialog, which + '_opening_height',
                max(float(height), units.inch(1.0)))
    # A preset that is already the nearest still moves the shelf onto it.
    dialog.applied_req = which.upper() + "|"
    dialog._apply(context)


def _side_opening(shelf, which):
    _bay, below, above = _ops()._fixed_shelf_openings(shelf)
    return above if which == 'top' else below


def _shelf_props(which):
    def get(shelf):
        return float(_ops()._opening_seg_height(
            _side_opening(shelf, which)) or 0.0)

    def set(shelf, value):
        _move_shelf(shelf, which, 'CUSTOM', value)

    def get_standard(shelf):
        height = _ops()._opening_seg_height(_side_opening(shelf, which))
        if height is None:
            return 'CUSTOM'
        return const.nearest_opening_height_key(height) or 'CUSTOM'

    def set_standard(shelf, value):
        if value != 'CUSTOM':
            _move_shelf(shelf, which, value)
    items = [i[:2] for i in _ops()._SPLITTER_HEIGHT_ITEMS]
    return {
        which: prop_proxy.computed(get, set, unit='LENGTH', precision=4,
                                   hard_min=0.0),
        which + '_standard': prop_proxy.computed(
            get_standard, set_standard, type='ENUM', items=items),
    }


def _shelf_blocks(context, shelf):
    from ...operators import options_panel
    cls = dialog_fields._op_class('hb_closets.fixed_shelf_prompts')
    if cls is None or not cls.poll(dialog_fields._Context(shelf)):
        return []
    if SHELF_SCHEMA not in prop_proxy._schemas:
        prop_proxy.register(SHELF_SCHEMA, {**_shelf_props('top'),
                                           **_shelf_props('bottom')})
    fields = []
    for which, word in (('top', "Above"), ('bottom', "Below")):
        if _side_opening(shelf, which) is not None:
            fields += [('enum', which + '_standard', "Opening " + word),
                       ('distance', which, "Height " + word)]
    return options_panel.field_blocks(
        context, tuple(fields), prop_proxy.owner(shelf, SHELF_SCHEMA))


# ---- Continuous top ----------------------------------------------------------------
# How far it runs past each end of what it caps, remembered on the top so
# a figure can be read back and changed.

def _offset(side):
    key = 'hb_top_%s_offset' % side

    def get(obj):
        return float(obj.get(key, 0.0) or 0.0)

    def set(obj, value):
        part = hb_types.GeoNodeCutpart(obj)
        delta = float(value) - get(obj)
        length = float(part.get_input('Length')) + delta
        if length <= 0.0:
            return
        part.set_input('Length', length)
        if side == 'left':
            obj.location.x -= delta
        obj[key] = float(value)
    return prop_proxy.computed(get, set, unit='LENGTH', precision=4)


def _top_blocks(context, obj):
    from ...operators import options_panel
    if TOP_SCHEMA not in prop_proxy._schemas:
        prop_proxy.register(TOP_SCHEMA, {
            'depth': prop_proxy.node_input('Width'),
            'left': _offset('left'), 'right': _offset('right')})
    return options_panel.field_blocks(context, (
        ('distance', 'depth', "Depth"),
        ('distance', 'left', "Left Offset"),
        ('distance', 'right', "Right Offset"),
    ), prop_proxy.owner(obj, TOP_SCHEMA))


# ---- Edgebanding --------------------------------------------------------------

def edge_blocks(context, obj):
    """The Edgebanding group of a closet board."""
    if EDGES_SCHEMA not in prop_proxy._schemas:
        part_edges.register_schema(EDGES_SCHEMA, materials_closets)
    return part_edges.blocks(context, obj, materials_closets, EDGES_SCHEMA,
                             EDGES_GROUP)


# ---- On the page ---------------------------------------------------------------

def blocks(context, obj):
    """Every option of the dialogs `obj`'s right-click menu opens."""
    out = []
    role = obj.get('hb_part_role')
    if role == tc.PART_ROLE_FIXED_SHELF:
        out.extend(_shelf_blocks(context, obj))
    elif role == tc.PART_ROLE_CONTINUOUS_TOP:
        out.extend(_top_blocks(context, obj))
    for key in _INLINE:
        out.extend(dialog_fields.field_blocks(context, key, obj))
    out.extend(edge_blocks(context, obj))
    for key in _FOLDS:
        out.extend(dialog_fields.blocks(context, key, obj))
    return out
