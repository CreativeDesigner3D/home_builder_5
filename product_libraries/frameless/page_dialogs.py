"""The frameless dialogs whose options the inspector shows.

An end panel's sizes, an angled front or back, a pipe chase and a
front's own pull: each kept by a right-click dialog, shown as a fold on
the page (operators.dialog_fields runs the dialog's own code). Several
floating shelves picked together also get their spacing here.
"""

import bpy

from ... import hb_types
from ...operators import dialog_fields, prop_proxy

PULL = 'fl_front_own_pull'
HARDWARE_TYPE = 'fl_front_hardware_type'
CHASE = 'fl_pipe_chase'
ANGLED = 'fl_angled'
END = 'fl_end_panel'

SPACING_SCHEMA = 'FL_SHELF_SPACING'
PANEL_SCHEMA = 'FL_APPLIED_PANEL'

# Dialogs a page holds: left out of its quick actions.
ON_PAGE = ('hb_frameless.set_front_pull',
           'hb_frameless.set_front_hardware_type',
           'hb_frameless.applied_panel_prompts',
           'hb_frameless.applied_end_prompts',
           'hb_frameless.adjust_floating_shelves')


def _has_end(side):
    def test(obj):
        from .operators import ops_cabinet
        return ops_cabinet._applied_end(obj, side) is not None
    return test


def _has_chase(obj):
    from . import pipe_chase
    from .operators import ops_cabinet
    root = ops_cabinet._chase_root(dialog_fields._Context(obj))
    return root is not None and pipe_chase.spec(root) is not None


def _is_front(obj):
    return bool(obj.get('IS_CABINET_FRONT'))


def _register():
    from ..common import front_hardware
    reg = dialog_fields.register
    reg(PULL, 'hb_frameless.set_front_pull', "Pull Style", when=_is_front)
    reg(HARDWARE_TYPE, 'hb_frameless.set_front_hardware_type',
        "Hardware Type", when=front_hardware.takes_hardware)
    reg(CHASE, 'hb_frameless.add_pipe_chase', "Pipe Chase", when=_has_chase)
    reg(ANGLED, 'hb_frameless.cabinet_prompts', "Angled Front & Back",
        apply='check',
        only=('angled_front', 'front_left_depth', 'front_right_depth',
              'angled_back', 'angled_back_width', 'angled_back_depth'))
    for side, label in (('LEFT', "Left Applied Fin. End"),
                        ('RIGHT', "Right Applied Fin. End"),
                        ('BACK', "Back Applied Fin. End")):
        reg(END + '_' + side, 'hb_frameless.applied_end_prompts', label,
            kwargs={'side': side}, when=_has_end(side))
    reg(END, 'hb_frameless.applied_end_prompts', "Applied Fin. End",
        when=_has_end(''))


_register()


def cabinet_blocks(context, root):
    out = []
    for key in (ANGLED, END + '_LEFT', END + '_RIGHT', END + '_BACK', CHASE):
        out.extend(dialog_fields.blocks(context, key, root))
    return out


def side_blocks(context, part_obj, side):
    """The applied panel on the face of the cabinet a carcass part is."""
    if side not in ('LEFT', 'RIGHT', 'BACK'):
        return []
    return dialog_fields.blocks(context, END + '_' + side, part_obj)


def front_blocks(context, front):
    return (dialog_fields.blocks(context, PULL, front)
            + dialog_fields.blocks(context, HARDWARE_TYPE, front))


# ---- An applied panel picked on its own ------------------------------------------

def panel_blocks(context, part_obj):
    """An end panel's own sizes: a slab's run past the cabinet, or a five
    piece panel's frame and whether it runs to the floor."""
    from ...operators import options_panel
    from . import selected_card, solver_frameless
    if not part_obj.get('IS_APPLIED_PANEL_5PIECE'):
        return dialog_fields.blocks(context, END, part_obj)
    if PANEL_SCHEMA not in prop_proxy._schemas:
        prop_proxy.register(PANEL_SCHEMA, {
            'to_floor': prop_proxy.flag(solver_frameless.PANEL_TO_FLOOR_KEY,
                                        True)},
            after=selected_card._solve_front)
    out = options_panel.field_blocks(context, (
        ('bool', 'to_floor', "Panel to Floor"),
    ), prop_proxy.owner(part_obj, PANEL_SCHEMA))
    out.extend(options_panel.field_blocks(
        context, selected_card.FRONT_FRAME_FIELDS[:1],
        prop_proxy.owner(part_obj, selected_card.FRONT_SCHEMA)))
    return out


# ---- Floating shelves ----------------------------------------------------------------
# With several picked: the height of the lowest, and one clear gap
# between each shelf and the next, as the dialog spaced them.

def _picked_shelves(_obj):
    from .operators import ops_products
    shelves = ops_products.get_selected_floating_shelves(bpy.context)
    return sorted(shelves, key=lambda o: o.matrix_world.translation.z)


def _thickness(obj):
    return float(hb_types.GeoNodeCage(obj).get_input('Dim Z'))


def _get_bottom(obj):
    shelves = _picked_shelves(obj)
    return float(shelves[0].matrix_world.translation.z) if shelves else 0.0


def _get_gap(obj):
    shelves = _picked_shelves(obj)
    if len(shelves) < 2:
        return 0.0
    return float(shelves[1].matrix_world.translation.z
                 - shelves[0].matrix_world.translation.z
                 - _thickness(shelves[0]))


def _space(obj, bottom, gap):
    from . import types_products
    shelves = _picked_shelves(obj)
    z = bottom
    for shelf in shelves:
        base = (shelf.parent.matrix_world.translation.z
                if shelf.parent else 0.0)
        shelf.location.z = z - base
        z += _thickness(shelf) + gap
    for shelf in shelves:
        types_products.recalculate_product(shelf)
    bpy.context.view_layer.update()


CORNER_SCHEMA = 'FL_SHELF_CORNER'


def _corner_blocks(context, root):
    """Turning the shelf round a corner onto the next wall."""
    from ...operators import options_panel
    from . import corner_shelf as cs, selected_card
    if CORNER_SCHEMA not in prop_proxy._schemas:
        prop_proxy.register(CORNER_SCHEMA, {
            'turn': prop_proxy.index_enum(cs.TURN_KEY, cs.TURNS),
            'kind': prop_proxy.index_enum(cs.KIND_KEY, cs.KINDS),
            'length': prop_proxy.length(cs.RETURN_KEY),
            'build': prop_proxy.index_enum(cs.BUILD_KEY, cs.BUILDS),
        }, after=selected_card._solve_product)

    def turned(owner):
        return cs.turn(owner.id_data) != cs.NONE
    return options_panel.field_blocks(context, (
        ('enum', 'turn', "Turn Corner"),
        ('distance', 'length', "Return Length", {'when': turned}),
        ('enum', 'build', "Construction", {'when': turned}),
        ('enum', 'kind', "Corner Type", {'when': turned}),
    ), prop_proxy.owner(root, CORNER_SCHEMA))


def shelf_blocks(context, root):
    if root.get('PART_TYPE') != 'FLOATING_SHELF':
        return []
    return _corner_blocks(context, root) + _spacing_blocks(context, root)


def _spacing_blocks(context, root):
    from ...operators import options_panel
    if len(_picked_shelves(root)) < 2:
        return []
    if SPACING_SCHEMA not in prop_proxy._schemas:
        prop_proxy.register(SPACING_SCHEMA, {
            'bottom': prop_proxy.computed(
                _get_bottom, lambda o, v: _space(o, float(v), _get_gap(o)),
                unit='LENGTH', precision=4),
            'gap': prop_proxy.computed(
                _get_gap, lambda o, v: _space(o, _get_bottom(o), float(v)),
                unit='LENGTH', precision=4, hard_min=0.0),
        })
    return options_panel.field_blocks(context, (
        ('label', None, "Spacing"),
        ('distance', 'bottom', "Lowest Shelf Height"),
        ('distance', 'gap', "Clear Between Shelves"),
    ), prop_proxy.owner(root, SPACING_SCHEMA))
