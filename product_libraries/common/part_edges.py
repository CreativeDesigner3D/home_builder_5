"""One part's edgebanding, set edge by edge: shared by the closet and
frameless libraries.

Each library keeps its own rules for which edges a part is banded on
(closets.materials_closets, frameless.edgebanding_frameless) and reads
the edges set by hand over them. Here is what the two share: the key an
edge set by hand is kept under, the flag that says a part's banding is
not its usual one, the Edgebanding group on the inspector, and the
right-click dialog, which can set every selected part at once.

A library's rules offer: takes_edge_override(obj), edge_state(obj,
socket), set_edge_state(obj, socket, state), edge_labels(obj) and
EDGE_STATES.
"""

import bpy

EDGE_SOCKETS = ('W1', 'W2', 'L1', 'L2')

# One edge set by hand, kept on the part as OVERRIDE_KEY + socket.
OVERRIDE_KEY = 'hb_edge_'

# True on a part with any edge set by hand to something its rule does
# not give, and absent on every other part, for whatever reports on the
# part to read.
CHANGED_KEY = 'hb_edgebanding_changed'

LABEL_ORDER = ("Front", "Back", "Top", "Bottom", "Left", "Right")

# Which way an edge faces in its cabinet, front being -Y.
_FACINGS = (("Right", "Left"), ("Back", "Front"), ("Top", "Bottom"))


def stamp_changed(obj):
    """Bring the changed flag in line with the edges set by hand."""
    if any(obj.get(OVERRIDE_KEY + e) for e in EDGE_SOCKETS):
        obj[CHANGED_KEY] = True
    elif CHANGED_KEY in obj:
        del obj[CHANGED_KEY]


def is_changed(obj):
    return any(obj.get(OVERRIDE_KEY + e) for e in EDGE_SOCKETS)


def facing_labels(obj, root):
    """{socket: "Front" / "Back" / "Left" / "Right" / "Top" / "Bottom"}:
    where each edge of a part lies in `root`. W1 and L1 are the edges at
    the part's origin, W2 and L2 the far ones along its length and
    width, turned round by its mirrors."""
    from mathutils import Vector
    from ...hb_types import GeoNodeObject
    part = GeoNodeObject(obj)

    def mirrored(axis):
        try:
            return bool(part.get_input('Mirror ' + axis))
        except Exception:
            return False

    basis = (root.matrix_world.inverted() @ obj.matrix_world).to_3x3()
    labels = {}
    for far, near, local, axis in (('W2', 'W1', (1.0, 0.0, 0.0), 'X'),
                                   ('L2', 'L1', (0.0, 1.0, 0.0), 'Y')):
        way = basis @ Vector(local)
        if mirrored(axis):
            way = -way
        i = max(range(3), key=lambda n: abs(way[n]))
        plus, minus = _FACINGS[i]
        labels[far], labels[near] = ((plus, minus) if way[i] > 0.0
                                     else (minus, plus))
    return labels


def rules_for(obj):
    """The library whose rules band `obj`, or None when its edges can't
    be set by hand."""
    if obj is None:
        return None
    from ..closets import materials_closets
    if materials_closets.takes_edge_override(obj):
        return materials_closets
    from ..frameless import edgebanding_frameless
    if edgebanding_frameless.takes_edge_override(obj):
        return edgebanding_frameless
    return None


def sorted_sockets(labels):
    return sorted(EDGE_SOCKETS, key=lambda e: (
        LABEL_ORDER.index(labels[e]) if labels[e] in LABEL_ORDER
        else len(LABEL_ORDER)))


# ---- On the inspector ---------------------------------------------------------

def _edge_prop(rules, socket):
    from ...operators import prop_proxy
    return prop_proxy.computed(
        lambda obj: rules.edge_state(obj, socket),
        lambda obj, value: rules.set_edge_state(obj, socket, value),
        type='ENUM', items=list(rules.EDGE_STATES))


def register_schema(schema, rules):
    from ...operators import prop_proxy
    prop_proxy.register(schema, {
        'edge_' + e.lower(): _edge_prop(rules, e) for e in EDGE_SOCKETS})


def blocks(context, obj, rules, schema, group):
    """The Edgebanding group of a part's page: each edge by where it
    lies, banded or not. A star says it is not the part's usual."""
    from ...operators import options_panel, prop_proxy
    if not rules.takes_edge_override(obj):
        return []

    def summary(owner):
        part = owner.id_data
        count = sum(1 for e in EDGE_SOCKETS
                    if rules.edge_state(part, e) != 'NONE')
        return "%d of %d%s" % (count, len(EDGE_SOCKETS),
                               " *" if is_changed(part) else "")

    labels = rules.edge_labels(obj)
    fields = tuple(('enum', 'edge_' + e.lower(), labels[e] + " Edge")
                   for e in sorted_sockets(labels))
    return options_panel.field_blocks(context, (
        ('group', group, "Edgebanding",
         {'summary': summary, 'fields': fields}),
    ), prop_proxy.owner(obj, schema))


# ---- The dialog ------------------------------------------------------------------

_items_cache = {}


def _state_items(_self, context):
    rules = rules_for(context.active_object if context else None)
    states = rules.EDGE_STATES if rules is not None else (
        ('CABINET', "Banded"), ('NONE', "Not Banded"))
    # Kept, because Blender holds no reference of its own to the strings.
    return _items_cache.setdefault(
        tuple(states), [(key, label, "") for key, label in states])


class home_builder_OT_part_edgebanding(bpy.types.Operator):
    """Choose which edges of the selected parts are banded"""
    bl_idname = "home_builder.part_edgebanding"
    bl_label = "Edgebanding"
    bl_options = {'UNDO'}

    edge_w1: bpy.props.EnumProperty(name="W1", items=_state_items)  # type: ignore
    edge_w2: bpy.props.EnumProperty(name="W2", items=_state_items)  # type: ignore
    edge_l1: bpy.props.EnumProperty(name="L1", items=_state_items)  # type: ignore
    edge_l2: bpy.props.EnumProperty(name="L2", items=_state_items)  # type: ignore

    @classmethod
    def poll(cls, context):
        return rules_for(context.active_object) is not None

    def invoke(self, context, event):
        obj = context.active_object
        rules = rules_for(obj)
        for e in EDGE_SOCKETS:
            setattr(self, 'edge_' + e.lower(), rules.edge_state(obj, e))
        return context.window_manager.invoke_props_dialog(self, width=300)

    @staticmethod
    def _others(context, obj, rules):
        return [o for o in context.selected_objects
                if o is not obj and rules.takes_edge_override(o)]

    def draw(self, context):
        obj = context.active_object
        rules = rules_for(obj)
        if rules is None:
            return
        layout = self.layout
        labels = rules.edge_labels(obj)
        col = layout.column(align=True)
        for e in sorted_sockets(labels):
            col.prop(self, 'edge_' + e.lower(), text=labels[e] + " Edge")
        count = len(self._others(context, obj, rules))
        if count:
            layout.label(text="An edge changed here changes on %d other "
                              "selected part%s too"
                              % (count, "" if count == 1 else "s"))

    def execute(self, context):
        obj = context.active_object
        rules = rules_for(obj)
        if rules is None:
            return {'CANCELLED'}
        labels = rules.edge_labels(obj)
        changed = {}
        for e in EDGE_SOCKETS:
            state = getattr(self, 'edge_' + e.lower())
            if state != rules.edge_state(obj, e):
                rules.set_edge_state(obj, e, state)
                changed[labels[e]] = state
        if changed:
            # Matched by where an edge lies: the back of a shelf and the
            # back of a partition need not be the same socket.
            for other in self._others(context, obj, rules):
                for e, name in rules.edge_labels(other).items():
                    if name in changed:
                        rules.set_edge_state(other, e, changed[name])
        return {'FINISHED'}


def draw_menu(layout, obj):
    """The dialog's row on a part's right-click menu."""
    if rules_for(obj) is not None:
        layout.operator("home_builder.part_edgebanding",
                        text="Edgebanding...")


def register():
    bpy.utils.register_class(home_builder_OT_part_edgebanding)


def unregister():
    bpy.utils.unregister_class(home_builder_OT_part_edgebanding)
