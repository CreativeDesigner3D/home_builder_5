"""The parts of a misc part's page every library shares: where it
stands, how it is turned and which edges are banded. A library adds its
own size fields above them; the dialog and the inspector page both
build from here, so the two libraries offer the same options."""

BAND_EDGES = ('W1', 'W2', 'L1', 'L2')

AXES = ('x', 'y', 'z')


def draw_place(layout, op, vertical='loc_z'):
    """The Location and Rotation boxes of a misc part dialog. `vertical`
    names the operator's height property."""
    box = layout.box()
    box.label(text="Location", icon='ORIENTATION_LOCAL')
    col = box.column(align=True)
    col.prop(op, 'loc_x')
    col.prop(op, vertical, text="Vertical")
    col.prop(op, 'loc_y')
    box = layout.box()
    box.label(text="Rotation", icon='ORIENTATION_GIMBAL')
    col = box.column(align=True)
    for axis in AXES:
        col.prop(op, 'rot_' + axis)


def draw_banding(layout, op):
    """The Edgebanding box of a misc part dialog."""
    box = layout.box()
    box.label(text="Edgebanding", icon='MOD_EDGESPLIT')
    row = box.row()
    for edge in BAND_EDGES:
        row.prop(op, 'band_' + edge.lower())


def place_props():
    """Inspector properties for the part's own location and rotation."""
    from ...operators import prop_proxy as P

    def axis(attr, index, unit):
        def get(obj):
            return float(getattr(obj, attr)[index])

        def set(obj, value):
            getattr(obj, attr)[index] = float(value)
        return P.computed(get, set, unit=unit, precision=4)

    out = {}
    for i, name in enumerate(AXES):
        out['loc_' + name] = axis('location', i, 'LENGTH')
        out['rot_' + name] = axis('rotation_euler', i, 'ROTATION')
    return out


def place_fields(prefix, summary, vertical='loc_z'):
    """The inspector's Location and Rotation groups."""
    return (
        ('group', prefix + '_location', "Location",
         {'summary': summary, 'fields': (
             ('distance', 'loc_x', "Horizontal"),
             ('distance', vertical, "Vertical"),
             ('distance', 'loc_y', "Off Wall"),
         )}),
        ('group', prefix + '_rotation', "Rotation", {'fields': (
            ('number', 'rot_x', "X"),
            ('number', 'rot_y', "Y"),
            ('number', 'rot_z', "Z"),
        )}),
    )
