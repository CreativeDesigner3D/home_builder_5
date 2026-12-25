"""Add Refrigerator: turn the lowest opening of a built cabinet into a
refrigerator opening, in one step.

A refrigerator stands on the floor, so its bay has no toe kick, bottom
rail or bottom, the opening is held at the refrigerator's height and the
opening above takes what is left. Those fields sit on the bay and the
opening and lean on each other: picking the bay's Flush toe kick widens
its bottom rail to cover the kick, and with the bottom removed that width
moves up to the rail over the refrigerator. Here the kick height and the
rail are written together, which the bay reads as Flush by itself. The
kick is left unlocked so nothing recalculates it. The rail stays locked:
it is the bottom rail of the box above, so it follows the cabinet style's
bottom rail for uppers until a width is typed for it.

Only the bay and the opening are written. The cabinet's refrigerator
stiles, raised ends and stiles to floor stay as they are. What was there
before is kept on the opening, and Remove Refrigerator puts it back.
Refrigerator Changes lists it against what is there now.
"""
import json

import bpy
from bpy.props import (BoolProperty, CollectionProperty, FloatProperty,
                       IntProperty, StringProperty)

from .. import solver_face_frame, types_face_frame
from ....units import inch, meter_to_inch


STASH = 'hb_before_refrigerator'
LABEL = "REFRIGERATOR"

# The least that can be left for the openings above.
MIN_ABOVE = inch(3.0)
# A refrigerator this much narrower than the opening gets fillers.
FILLER_MIN = inch(1.0 / 16.0)

_BAY_FIELDS = ('kick_height', 'unlock_kick_height',
               'bottom_rail_width', 'unlock_bottom_rail')
# Goes back before the bay's other fields: it moves the rail width and
# the opening's bottom overlay itself.
_REMOVE_BOTTOM = 'remove_bottom'
# front_type first: writing it can seed a shelf, which the saved
# interior then replaces.
_OPENING_FIELDS = ('front_type', 'hinge_side', 'is_tilt_out',
                   'door_mechanism', 'drawer_look_divisions',
                   'door_look_divisions', 'door_look_direction',
                   'appliance_kind', 'appliance_fit', 'set_appliance_width',
                   'appliance_width', 'include_fillers', 'add_cleats',
                   'bottom_overlay', 'unlock_bottom_overlay')
_SIZE_FIELDS = ('size', 'unlock_size')


# ---- The opening ------------------------------------------------------------

def _node_props(node):
    """The props holding a bay tree node's size, opening or split."""
    if node.get(types_face_frame.TAG_OPENING_CAGE):
        return node.face_frame_opening
    return node.face_frame_split


def _tree_children(node):
    return sorted(
        (c for c in node.children
         if c.get(types_face_frame.TAG_OPENING_CAGE)
         or c.get(types_face_frame.TAG_SPLIT_NODE)),
        key=lambda c: c.get('hb_split_child_index', 0))


def lowest_opening(bay):
    """The one opening along the bottom of a bay, or None when the bottom
    is split side by side or stacked more than one level deep."""
    top = _tree_children(bay)
    if len(top) != 1:
        return None
    node = top[0]
    if node.get(types_face_frame.TAG_OPENING_CAGE):
        return node
    if node.face_frame_split.axis != 'H':
        return None
    rows = _tree_children(node)
    if rows and rows[-1].get(types_face_frame.TAG_OPENING_CAGE):
        return rows[-1]
    return None


def _bay_of(opening):
    node = opening.parent
    while node is not None and not node.get(types_face_frame.TAG_BAY_CAGE):
        node = node.parent
    return node


def is_refrigerator(opening):
    """True when Add Refrigerator set this opening and it still is one."""
    op = opening.face_frame_opening
    return (STASH in opening and op.front_type == 'APPLIANCE'
            and op.appliance_kind == 'REFRIGERATOR')


def target(obj):
    """(root, bay, opening) when ``obj`` is an opening a refrigerator can
    go in: the lowest one of a base or tall cabinet's bay. Else None.
    A refrigerator cabinet already has its own."""
    if obj is None or not obj.get(types_face_frame.TAG_OPENING_CAGE):
        return None
    root = types_face_frame.find_cabinet_root(obj)
    bay = _bay_of(obj)
    if root is None or bay is None:
        return None
    cab = root.face_frame_cabinet
    if (cab.cabinet_type not in ('BASE', 'TALL')
            or cab.corner_type != 'NONE'
            or obj.get('SIZE_ROLE') == 'REFRIGERATOR'
            or bay.face_frame_bay.floating_bay
            or lowest_opening(bay) != obj):
        return None
    return root, bay, obj


def removable(obj):
    return (obj is not None
            and bool(obj.get(types_face_frame.TAG_OPENING_CAGE))
            and is_refrigerator(obj))


def _bays(root):
    return sorted((c for c in root.children
                   if c.get(types_face_frame.TAG_BAY_CAGE)),
                  key=lambda c: c.get('hb_bay_index', 0))


def default_height(root):
    """The cabinet's own refrigerator opening height when it has one, else
    the room's Refrigerator Height."""
    cab = root.face_frame_cabinet
    if cab.is_property_set('refrigerator_opening_height'):
        return cab.refrigerator_opening_height
    return bpy.context.scene.hb_face_frame.refrigerator_height


def _rows(opening):
    """The stacked rows the opening is one of; empty for a bay that is one
    opening, whose height is the bay's."""
    parent = opening.parent
    if not parent.get(types_face_frame.TAG_SPLIT_NODE):
        return []
    return _tree_children(parent)


def tallest(bay, opening):
    """The tallest the opening can be held at once the kick and bottom
    rail are gone, or None when its height isn't its own to set."""
    rows = _rows(opening)
    if not rows:
        return None
    bp = bay.face_frame_bay
    sp = opening.parent.face_frame_split
    # The rail over the refrigerator, which the last one becomes.
    root = types_face_frame.find_cabinet_root(opening)
    over = solver_face_frame.refrigerator_rail_width(root) or 0.0
    rails = over
    for i in range(len(rows) - (2 if over else 1)):
        own = sp.splitter_widths[i] if i < len(sp.splitter_widths) else None
        rails += (own.width if own is not None and own.active
                  else sp.splitter_width)
    held = [r for r in rows[:-1] if _node_props(r).unlock_size]
    free = len(rows) - 1 - len(held)
    if not free:
        # The row above is let go to take up the difference.
        held, free = held[:-1], 1
    return (bp.height - bp.top_rail_width - rails
            - sum(_node_props(r).size for r in held)
            - free * MIN_ABOVE)


# ---- Before and after -------------------------------------------------------

def _read(props, fields):
    return {f: getattr(props, f) for f in fields}


def _write(props, values, fields):
    for f in fields:
        if f in values:
            setattr(props, f, values[f])


def _item_values(item):
    """An interior item's own settings, the ones it was given."""
    out = {}
    for p in item.bl_rna.properties:
        if (p.identifier in ('rna_type', 'name') or p.is_readonly
                or p.type not in ('BOOLEAN', 'INT', 'FLOAT', 'STRING',
                                  'ENUM')
                or getattr(p, 'is_array', False)
                or not item.is_property_set(p.identifier)):
            continue
        out[p.identifier] = getattr(item, p.identifier)
    return out


def _label(props, field, value=None):
    """The wording of an enum setting's value, its current one unless
    given."""
    value = getattr(props, field) if value is None else value
    for item in props.bl_rna.properties[field].enum_items:
        if item.identifier == value:
            return item.name
    return str(value)


def _snapshot(bay, opening):
    op = opening.face_frame_opening
    rows = _rows(opening)
    above = None
    if rows and all(_node_props(r).unlock_size for r in rows[:-1]):
        above = _node_props(rows[-2]).size if len(rows) > 1 else None
    return {
        'bay': _read(bay.face_frame_bay, _BAY_FIELDS + (_REMOVE_BOTTOM,)),
        'opening': _read(op, _OPENING_FIELDS + _SIZE_FIELDS),
        # The shelves cleared from the opening, and where they were.
        'shelves': [[i, _item_values(it)]
                    for i, it in enumerate(op.interior_items)
                    if it.kind in _SHELVES],
        'had_label': any(it.kind == 'ACCESSORY'
                         for it in op.interior_items),
        'labels': [it.accessory_label for it in op.interior_items
                   if it.kind == 'ACCESSORY'],
        # Held height of the row above, when it had to be let go.
        'above': above,
        # Only to be listed: what nothing is put back from.
        'shown': {
            'toe_kick': _label(bay.face_frame_bay, 'toe_kick_type'),
            'above': _node_props(rows[-2]).size if len(rows) > 1 else None,
        },
    }


_SHELVES = ('ADJUSTABLE_SHELF', 'HALF_DEPTH_SHELF', 'QUARTER_DEPTH_SHELF')


def add(root, bay, opening, height, width=0.0, cleats=False, fillers=None):
    """Make ``opening`` a refrigerator opening. ``width`` 0 fills the
    opening. ``fillers`` None adds them when the refrigerator is narrower
    than the opening; False fills the opening whatever the width. The
    caller suspends the recalc."""
    from . import ops_cabinet
    if not is_refrigerator(opening):
        opening[STASH] = json.dumps(_snapshot(bay, opening))
    bp = bay.face_frame_bay
    op = opening.face_frame_opening
    clear = bp.width
    # Frontless before the bottom goes, so the rail over the refrigerator
    # keeps its own width (props._update_remove_bottom).
    ops_cabinet.apply_opening_preset(opening, 'APPLIANCE',
                                     accessory_label=LABEL)
    if not bp.remove_bottom:
        bp.remove_bottom = True
    # The kick and the rail together: the bay then reads Flush without
    # its toe kick type being picked, which would widen the rail.
    bp.kick_height = 0.0
    bp.unlock_kick_height = True
    rows = _rows(opening)
    # Without a style to take the rail from, the mid rail's width stands.
    # A bay that is all refrigerator has no rail over it.
    rail = (solver_face_frame.refrigerator_rail_width(root) or 0.0
            if rows else 0.0)
    bp.unlock_bottom_rail = not rail
    bp.bottom_rail_width = rail
    if rows:
        above = [_node_props(r) for r in rows[:-1]]
        if above and all(p.unlock_size for p in above):
            above[-1].unlock_size = False
        op.unlock_size = True
        op.size = height
    op.appliance_kind = 'REFRIGERATOR'
    op.appliance_fit = 'FILLERS'
    op.set_appliance_width = True
    if fillers is False or width <= 0.0:
        width = clear
    op.appliance_width = width
    op.include_fillers = clear - width > FILLER_MIN
    op.add_cleats = cleats
    types_face_frame.recalculate_face_frame_cabinet(root)


def remove(opening):
    """Put back what Add Refrigerator changed on the opening and its bay.
    The caller suspends the recalc."""
    root = types_face_frame.find_cabinet_root(opening)
    bay = _bay_of(opening)
    was = json.loads(opening[STASH])
    bp = bay.face_frame_bay
    op = opening.face_frame_opening
    if bp.remove_bottom != was['bay'][_REMOVE_BOTTOM]:
        bp.remove_bottom = was['bay'][_REMOVE_BOTTOM]
    _write(op, was['opening'], _OPENING_FIELDS)
    # The shelves come back where they were, and the label goes or reads
    # what it did.
    items = op.interior_items
    for i in range(len(items) - 1, -1, -1):
        if items[i].kind in _SHELVES or (items[i].kind == 'ACCESSORY'
                                         and not was['had_label']):
            items.remove(i)
    labels = iter(was['labels'])
    for it in items:
        if it.kind == 'ACCESSORY':
            it.accessory_label = next(labels, it.accessory_label)
    for at, values in was['shelves']:
        item = items.add()
        for key, value in values.items():
            setattr(item, key, value)
        items.move(len(items) - 1, min(at, len(items) - 1))
    _write(op, was['opening'], _SIZE_FIELDS)
    op.unlock_size = was['opening']['unlock_size']
    rows = _rows(opening)
    if was['above'] is not None and len(rows) > 1:
        above = _node_props(rows[-2])
        above.unlock_size = True
        above.size = was['above']
    _write(bp, was['bay'], _BAY_FIELDS)
    # Typing a kick height holds it, so its lock goes back last.
    bp.unlock_kick_height = was['bay']['unlock_kick_height']
    del opening[STASH]
    types_face_frame.recalculate_face_frame_cabinet(root)


# ---- What changed -----------------------------------------------------------

def _fmt(meters):
    return '{:g}"'.format(round(meter_to_inch(meters), 4))


def _size(value, held):
    return _fmt(value) + (" (held)" if held else "")


def _yes(value):
    return "On" if value else "Off"


# The opening's settings that say nothing until its front is an
# appliance, as the opening's page has them.
_APPLIANCE_ROWS = (
    ('appliance_kind', "Appliance", None),
    ('appliance_fit', "Fit With", None),
    ('set_appliance_width', "Set Appliance Width", _yes),
    ('appliance_width', "Appliance Width", _fmt),
    ('include_fillers', "Include Fillers", _yes),
    ('add_cleats', "Add Cleats", _yes),
)
# Listed for every bay, changed or not: bays can hold different ones.
_ALWAYS_LISTED = ('appliance_width', 'include_fillers')
_FRONT_ROWS = (
    ('hinge_side', "Hinge Side", None),
    ('is_tilt_out', "Tilt-Out", _yes),
    ('door_mechanism', "Mechanism", None),
    ('drawer_look_divisions', "Drawer-Look", None),
    ('door_look_divisions', "Door-Look", None),
    ('door_look_direction', "Door-Look Layout", None),
)


def changes(opening):
    """[(tab, setting, before, now)] for what Add Refrigerator changed on
    an opening and its bay, with the values as they stand now."""
    bay = _bay_of(opening)
    was = json.loads(opening[STASH])
    old_bay, old_op = was['bay'], was['opening']
    shown = was.get('shown', {})
    bp = bay.face_frame_bay
    op = opening.face_frame_opening
    out = []

    def row(tab, label, before, now, always=False):
        if always or before != now:
            out.append((tab, label, before, now))

    row("Bay", "Kick Height",
        _size(old_bay['kick_height'], old_bay['unlock_kick_height']),
        _size(bp.kick_height, bp.unlock_kick_height))
    row("Bay", "Bottom Rail",
        _size(old_bay['bottom_rail_width'], old_bay['unlock_bottom_rail']),
        _size(bp.bottom_rail_width, bp.unlock_bottom_rail))
    if 'toe_kick' in shown:
        row("Bay", "Toe Kick", shown['toe_kick'],
            _label(bp, 'toe_kick_type'))
    row("Bay", "Remove Bottom", _yes(old_bay[_REMOVE_BOTTOM]),
        _yes(bp.remove_bottom))

    rows = _rows(opening)
    if rows:
        row("Opening", "Size", _size(old_op['size'], old_op['unlock_size']),
            _size(op.size, op.unlock_size))
    row("Opening", "Front", _label(op, 'front_type', old_op['front_type']),
        _label(op, 'front_type'))
    was_appliance = old_op['front_type'] == 'APPLIANCE'
    for fields, applied in ((_APPLIANCE_ROWS, was_appliance),
                            (_FRONT_ROWS, True)):
        for field, label, text in fields:
            def value(v, text=text, field=field):
                return text(v) if text else _label(op, field, v)
            row("Opening", label,
                value(old_op[field]) if applied else "Not set",
                value(getattr(op, field)), always=field in _ALWAYS_LISTED)
    if was['shelves']:
        left = sum(it.kind in _SHELVES for it in op.interior_items)
        row("Opening", "Interior Shelves", str(len(was['shelves'])),
            str(left) if left else "None")
    if len(rows) > 1:
        above = _node_props(rows[-2])
        if shown.get('above') is not None:
            row("Opening above", "Size",
                _size(shown['above'], was['above'] is not None),
                _size(above.size, above.unlock_size))
    return out


# The cabinet's own refrigerator and floor settings, which Add
# Refrigerator reads at most, worded as on the cabinet's page.
_KEPT = (
    ('toe_kick_type', "Toe Kick"),
    ('extend_left_stile_to_floor', "Left Stile to Floor"),
    ('extend_right_stile_to_floor', "Right Stile to Floor"),
)
_KEPT_REFRIGERATOR = (
    ('refrigerator_opening_height', "Opening Height"),
    ('raise_left_to_refrigerator_height', "Raise Left Side"),
    ('raise_right_to_refrigerator_height', "Raise Right Side"),
    ('refrigerator_stile_left', "Left Stile In Lieu Of Leg"),
    ('refrigerator_stile_right', "Right Stile In Lieu Of Leg"),
)


def left_alone(root):
    """[(setting, value)] on the cabinet that stays as it was. The
    refrigerator group is only on a refrigerator cabinet's page."""
    from .. import cabinet_options
    cab = root.face_frame_cabinet
    out = []
    for field, label in _KEPT + _KEPT_REFRIGERATOR:
        kind = cab.bl_rna.properties[field].type
        value = getattr(cab, field)
        text = (_label(cab, field) if kind == 'ENUM'
                else _yes(value) if kind == 'BOOLEAN' else _fmt(value))
        if ((field, label) in _KEPT_REFRIGERATOR
                and not cabinet_options._refrigerator(cab)):
            text += " (Refrigerator cabinets)"
        out.append((label, text))
    out.append(("Finished ends and stile edges", "As they were"))
    return out


# The order the change groups are listed in, as the tabs they are on.
_TAB_ORDER = ("Bay", "Opening", "Opening above")


def grouped(rows):
    """[(tab, rows)] for one bay's changes, a group per tab in tab order,
    each keeping the order its rows were listed in."""
    by_tab = {}
    for entry in rows:
        by_tab.setdefault(entry[0], []).append(entry)
    order = list(_TAB_ORDER) + [t for t in by_tab if t not in _TAB_ORDER]
    return [(tab, by_tab[tab]) for tab in order if tab in by_tab]


def summary(root):
    """[(heading, changes)] for every refrigerator bay of the cabinet;
    bays changed the same way share one entry."""
    groups = []
    for number, bay in enumerate(_bays(root), 1):
        opening = lowest_opening(bay)
        if opening is None or not is_refrigerator(opening):
            continue
        rows = changes(opening)
        for numbers, other in groups:
            if other == rows:
                numbers.append(number)
                break
        else:
            groups.append(([number], rows))
    return [("Bay %d" % n[0] if len(n) == 1
             else "Bays " + ", ".join(str(i) for i in n), rows)
            for n, rows in groups]


# ---- Operators --------------------------------------------------------------

def _row_width_changed(self, context):
    self.fillers = self.clear - self.width > FILLER_MIN


class HB_PG_refrigerator_bay(bpy.types.PropertyGroup):
    """One bay's refrigerator in the Add Refrigerator window."""
    number: IntProperty()  # type: ignore
    opening_name: StringProperty()  # type: ignore
    clear: FloatProperty(unit='LENGTH')  # type: ignore
    width: FloatProperty(
        name="Appliance Width",
        description="Width of this bay's refrigerator. Typing one narrower "
                    "than the opening turns its fillers on",
        min=inch(6.0), unit='LENGTH', precision=4,
        update=_row_width_changed,
    )  # type: ignore
    fillers: BoolProperty(
        name="Fillers",
        description="Add a filler on each side for the difference between "
                    "the refrigerator and this opening. Off, the "
                    "refrigerator fills the opening",
        default=False,
    )  # type: ignore


def _every_bay_changed(self, context):
    """The width typed for the picked bay goes along to its row, and
    back."""
    for row in self.bays:
        if row.opening_name == self.opening_name:
            if self.all_bays:
                row.width = self.width
            else:
                self.width = row.width if row.fillers else row.clear


class hb_face_frame_OT_add_refrigerator(bpy.types.Operator):
    bl_idname = "hb_face_frame.add_refrigerator"
    bl_label = "Add Refrigerator"
    bl_description = (
        "Make the lowest opening a refrigerator opening: no toe kick, "
        "bottom rail or bottom in its bay, held at the refrigerator's height, with "
        "the opening above taking up the difference")
    bl_options = {'UNDO'}

    opening_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    height: FloatProperty(
        name="Opening Height",
        description="Height of the refrigerator opening, from the floor",
        default=inch(69.0), min=inch(12.0), unit='LENGTH', precision=4,
    )  # type: ignore
    width: FloatProperty(
        name="Appliance Width",
        description="Width of the refrigerator. Narrower than the opening "
                    "adds fillers on both sides",
        default=inch(36.0), min=inch(6.0), unit='LENGTH', precision=4,
    )  # type: ignore
    cleats: BoolProperty(
        name="Add Cleats",
        description="Add cleats behind the face frame around the opening",
        default=False,
    )  # type: ignore
    show_changes: BoolProperty(
        name="Show What Changed",
        description="List every setting this changes, before and now, when "
                    "it is done",
        default=True,
    )  # type: ignore
    all_bays: BoolProperty(
        name="Every Bay",
        description="Do the lowest opening of every bay in the cabinet, "
                    "each with its own refrigerator width and fillers",
        default=False, options={'SKIP_SAVE'}, update=_every_bay_changed,
    )  # type: ignore
    # Filled in by invoke. Without rows the other bays' refrigerators
    # fill their openings.
    bays: CollectionProperty(type=HB_PG_refrigerator_bay,
                             options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return target(context.active_object) is not None

    def fill_bays(self, root):
        """A row for every bay that can take a refrigerator, starting at
        its opening's width with no fillers, or as it is when the bay
        already has one."""
        self.bays.clear()
        for number, bay in enumerate(_bays(root), 1):
            low = lowest_opening(bay)
            if target(low) is None:
                continue
            row = self.bays.add()
            row.number = number
            row.opening_name = low.name
            row.clear = bay.face_frame_bay.width
            op = low.face_frame_opening
            row.width = (op.appliance_width
                         if is_refrigerator(low) and op.include_fillers
                         else row.clear)

    def _target(self, context):
        return target(bpy.data.objects.get(self.opening_name)
                      or context.active_object)

    def invoke(self, context, event):
        found = self._target(context)
        if found is None:
            return {'CANCELLED'}
        root, bay, opening = found
        self.opening_name = opening.name
        self.width = bay.face_frame_bay.width
        self.height = default_height(root)
        most = tallest(bay, opening)
        if most is not None:
            self.height = min(self.height, most)
        self.fill_bays(root)
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        found = self._target(context)
        if found is None:
            return
        root, bay, opening = found
        col = self.layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        if _rows(opening):
            col.prop(self, 'height')
        if not self.all_bays:
            col.prop(self, 'width')
        col.prop(self, 'cleats')
        if len(_bays(root)) > 1:
            col.prop(self, 'all_bays')
            if self.all_bays:
                self._draw_bays(col, len(_bays(root)))
        col.prop(self, 'show_changes')

    def _draw_bays(self, col, count):
        box = col.box().column(align=True)
        box.use_property_split = False
        for row in self.bays:
            line = box.split(factor=0.2)
            line.label(text="Bay %d" % row.number)
            line = line.split(factor=0.6)
            line.prop(row, 'width', text="")
            line.prop(row, 'fillers')
        if any(not row.fillers and abs(row.clear - row.width) > FILLER_MIN
               for row in self.bays):
            box.label(text="With fillers off it fills the opening",
                      icon='INFO')
        if len(self.bays) < count:
            box.label(text="A bay with no single opening at the bottom "
                           "is left alone", icon='INFO')

    def execute(self, context):
        found = self._target(context)
        if found is None:
            self.report({'WARNING'}, "Select the lowest opening of a bay")
            return {'CANCELLED'}
        root, bay, opening = found
        rows = ({row.opening_name: row for row in self.bays}
                if self.all_bays else {})

        def job(bay, opening, width):
            row = rows.get(opening.name)
            return (bay, opening, width if row is None else row.width,
                    None if row is None else row.fillers)

        jobs = [job(bay, opening, self.width)]
        skipped = 0
        if self.all_bays:
            for other in _bays(root):
                if other == bay:
                    continue
                low = lowest_opening(other)
                if target(low) is None:
                    skipped += 1
                    continue
                jobs.append(job(other, low, 0.0))
        # Nothing is written until every bay is known to take it.
        for b, o, _w, _f in jobs:
            most = tallest(b, o)
            if most is not None and self.height > most + 1e-5:
                self.report({'ERROR'},
                            "%s leaves no room above. The tallest this "
                            "opening can be is %s"
                            % (_fmt(self.height), _fmt(max(most, 0.0))))
                return {'CANCELLED'}
        with types_face_frame.suspend_recalc():
            for b, o, w, f in jobs:
                add(root, b, o, self.height, w, self.cleats, f)
        note = ("; %d bay(s) left alone, with no single opening at the "
                "bottom" % skipped if skipped else "")
        self.report({'INFO'}, "Refrigerator added to %d opening(s)%s"
                    % (len(jobs), note))
        if self.show_changes and not bpy.app.background:
            bpy.ops.hb_face_frame.refrigerator_changes(
                'INVOKE_DEFAULT', opening_name=opening.name)
        return {'FINISHED'}


class hb_face_frame_OT_refrigerator_changes(bpy.types.Operator):
    bl_idname = "hb_face_frame.refrigerator_changes"
    bl_label = "Refrigerator Changes"
    bl_description = ("List the settings Add Refrigerator changed on this "
                      "cabinet, before and now, with the tab each one is "
                      "on, and the settings it left alone")
    bl_options = {'INTERNAL'}

    opening_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return removable(context.active_object)

    def _root(self, context):
        opening = (bpy.data.objects.get(self.opening_name)
                   or context.active_object)
        return (types_face_frame.find_cabinet_root(opening)
                if removable(opening) else None)

    def invoke(self, context, event):
        if self._root(context) is None:
            return {'CANCELLED'}
        return context.window_manager.invoke_props_dialog(
            self, width=480, confirm_text="Done")

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        root = self._root(context)
        if root is None:
            return
        layout = self.layout

        def line(col, setting, before, now):
            row = col.split(factor=0.4)
            row.label(text=setting)
            row = row.split(factor=0.5)
            row.label(text=before)
            row.label(text=now)

        for heading, rows in summary(root):
            box = layout.box()
            box.label(text=heading + " changed")
            for tab, entries in grouped(rows):
                sub = box.box()
                sub.label(text=tab, icon='DISCLOSURE_TRI_DOWN')
                col = sub.column(align=True)
                line(col, "Setting", "Before", "Now")
                for _tab, setting, before, now in entries:
                    line(col, setting, before, now)
        box = layout.box()
        box.label(text="Left alone, on the Cabinet tab")
        col = box.column(align=True)
        for label, value in left_alone(root):
            row = col.split(factor=0.5)
            row.label(text=label)
            row.label(text=value)
        layout.label(text="Remove Refrigerator puts the Before values back")


class hb_face_frame_OT_remove_refrigerator(bpy.types.Operator):
    bl_idname = "hb_face_frame.remove_refrigerator"
    bl_label = "Remove Refrigerator"
    bl_description = ("Put back the toe kick, bottom rail, opening size and "
                      "front this bay had before Add Refrigerator")
    bl_options = {'UNDO'}

    opening_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return removable(context.active_object)

    def execute(self, context):
        active = (bpy.data.objects.get(self.opening_name)
                  or context.active_object)
        openings = [o for o in context.selected_objects if removable(o)]
        if removable(active) and active not in openings:
            openings.append(active)
        if not openings:
            return {'CANCELLED'}
        with types_face_frame.suspend_recalc():
            for opening in openings:
                remove(opening)
        self.report({'INFO'}, "Removed %d refrigerator(s)" % len(openings))
        return {'FINISHED'}


# ---- Panels on the refrigerator ----------------------------------------------
#
# A panel-ready refrigerator in an opening wears door-style panels laid
# over the door the opening would take (the cabinet stamps that door on
# the opening; appliance_panels lays the run over it). The panels are
# the refrigerator's own, so the panel editor, the detail card and
# Remove all work on them as on any panelled appliance.

def panel_model(obj):
    """The refrigerator housed in ``obj`` when it is a refrigerator
    opening of a face frame cabinet, else None."""
    from ...common import appliance_geo
    if obj is None or not obj.get(types_face_frame.TAG_OPENING_CAGE):
        return None
    op = obj.face_frame_opening
    if op.front_type != 'APPLIANCE' or op.appliance_kind != 'REFRIGERATOR':
        return None
    model = appliance_geo.opening_appliance(obj)
    if model is None or model.get('APPLIANCE_TYPE') != 'REFRIGERATOR':
        return None
    return model


def has_panels(obj):
    model = panel_model(obj)
    return bool(model is not None and model.get('Panel Ready'))


def _panel_openings(opening, all_bays):
    """``opening`` first, then with ``all_bays`` every other bay's
    refrigerator opening in the cabinet."""
    out = [opening]
    if all_bays:
        root = types_face_frame.find_cabinet_root(opening)
        for bay in _bays(root) if root is not None else ():
            for node in bay.children_recursive:
                if node is not opening and panel_model(node) is not None:
                    out.append(node)
    return out


def _copy_group(src, dst):
    """Copy a property group field by field, collections item by item."""
    for prop in src.bl_rna.properties:
        key = prop.identifier
        if key == 'rna_type' or prop.is_readonly and prop.type != 'COLLECTION':
            continue
        if prop.type == 'COLLECTION':
            items = getattr(dst, key)
            items.clear()
            for item in getattr(src, key):
                _copy_group(item, items.add())
        elif prop.type == 'POINTER':
            continue
        else:
            try:
                setattr(dst, key, getattr(src, key))
            except (AttributeError, TypeError):
                pass


def add_panels(opening, like=None):
    """Panel the refrigerator in ``opening``; ``like`` is another panelled
    refrigerator whose layout it copies. Returns the model or None."""
    from ...common import appliance_geo
    from .. import appliance_panels
    model = panel_model(opening)
    if model is None:
        return None
    props = model.appliance_panels
    if like is not None and like is not model and like.appliance_panels.sections:
        with appliance_panels.suspended():
            _copy_group(like.appliance_panels, props)
    else:
        # Seeded the way the refrigerator's own Appliance Panels does,
        # so the panels come out the same from either.
        appliance_panels.seed_from_legacy(model)
        if not props.sections:
            appliance_panels.seed_preset(
                model, appliance_geo._panel_config_for(model, appliance_panels),
                keep_options=False)
    appliance_geo.set_front_style(model, 'CABINET')
    return model


def _model_opening(model):
    """The refrigerator opening ``model`` stands in, or None."""
    node = model.parent if model is not None else None
    while node is not None:
        if panel_model(node) is not None:
            return node
        node = node.parent
    return None


def other_refrigerators(model):
    """The other refrigerators in the openings of the cabinet ``model``
    stands in; empty for a freestanding one."""
    opening = _model_opening(model)
    if opening is None:
        return []
    found = (panel_model(o) for o in _panel_openings(opening, True)[1:])
    return [m for m in found if m is not None and m is not model]


def _release_widths(props):
    """Let the widths held for one refrigerator share out again on a
    refrigerator of another width."""
    from .. import appliance_panels
    with appliance_panels.suspended():
        props.width_mode = 'GAPS'
        for column in props.columns:
            column.width_hold = False
        for section in props.sections:
            section.backer_width_hold = False


def copy_panels_to_all(model):
    """Put ``model``'s panel layout on every other refrigerator in its
    cabinet. Returns how many took it."""
    from .. import appliance_panels
    width = appliance_panels.run_size(model)[0]
    done = 0
    for other in other_refrigerators(model):
        opening = _model_opening(other)
        if add_panels(opening, like=model) is None:
            continue
        if abs(appliance_panels.run_size(other)[0] - width) > 0.0004:
            _release_widths(other.appliance_panels)
            appliance_panels.rebuild(other)
        done += 1
    return done


class hb_face_frame_OT_copy_refrigerator_panels(bpy.types.Operator):
    bl_idname = "hb_face_frame.copy_refrigerator_panels"
    bl_label = "Apply to Every Bay"
    bl_description = (
        "Put this panel layout on the refrigerator in every other bay of "
        "the cabinet. Widths typed here are only kept on a refrigerator "
        "of the same width")
    bl_options = {'UNDO', 'INTERNAL'}

    model_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    def execute(self, context):
        model = bpy.data.objects.get(self.model_name)
        if model is None:
            return {'CANCELLED'}
        done = copy_panels_to_all(model)
        self.report({'INFO'}, "Panel layout put on %d other "
                    "refrigerator(s)" % done)
        return {'FINISHED'} if done else {'CANCELLED'}


def remove_panels(opening):
    """Take the panels off the refrigerator in ``opening``; it wears its
    own front again. Its panel layout is kept for next time."""
    from ...common import appliance_geo
    model = panel_model(opening)
    if model is None or not model.get('Panel Ready'):
        return False
    appliance_geo.set_front_style(model, 'APPLIANCE')
    return True


class hb_face_frame_OT_refrigerator_panels(bpy.types.Operator):
    bl_idname = "hb_face_frame.refrigerator_panels"
    bl_label = "Appliance Panels"
    bl_description = (
        "Put door-style panels on the panel-ready refrigerator in this "
        "opening (or every bay's) and open its Appliance Panels. They "
        "line up with the doors above unless sized from the appliance")
    bl_options = {'UNDO'}

    opening_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    all_bays: BoolProperty(
        name="Every Bay",
        description="Panel the refrigerator in every bay of the cabinet "
                    "with the same layout",
        default=False, options={'SKIP_SAVE'},
    )  # type: ignore
    edit: BoolProperty(
        name="Edit Panels",
        description="Open the panel layout once the panels are on",
        default=True, options={'SKIP_SAVE'},
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        return panel_model(context.active_object) is not None

    def _opening(self, context):
        obj = bpy.data.objects.get(self.opening_name) or context.active_object
        return obj if panel_model(obj) is not None else None

    def invoke(self, context, event):
        opening = self._opening(context)
        if opening is None:
            return {'CANCELLED'}
        self.opening_name = opening.name
        if len(_panel_openings(opening, True)) > 1:
            return context.window_manager.invoke_props_dialog(self, width=300)
        return self.execute(context)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, 'all_bays')
        col.prop(self, 'edit')

    def execute(self, context):
        opening = self._opening(context)
        if opening is None:
            self.report({'WARNING'}, "Select a refrigerator opening")
            return {'CANCELLED'}
        openings = _panel_openings(opening, self.all_bays)
        first = add_panels(opening)
        done = 1 if first is not None else 0
        for other in openings[1:]:
            if add_panels(other, like=first) is not None:
                done += 1
        self.report({'INFO'}, "Appliance panels on %d refrigerator(s)" % done)
        if self.edit and first is not None and not bpy.app.background:
            with context.temp_override(object=first, active_object=first):
                bpy.ops.hb_face_frame.add_appliance_panels('INVOKE_DEFAULT')
        return {'FINISHED'}


class hb_face_frame_OT_remove_refrigerator_panels(bpy.types.Operator):
    bl_idname = "hb_face_frame.remove_refrigerator_panels"
    bl_label = "Remove Appliance Panels"
    bl_description = (
        "Take the panels off the refrigerator in this opening (or every "
        "bay's); it shows its own front again. Nothing else changes")
    bl_options = {'UNDO'}

    opening_name: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    all_bays: BoolProperty(
        name="Every Bay",
        description="Take the panels off every bay's refrigerator",
        default=False, options={'SKIP_SAVE'},
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        return has_panels(context.active_object)

    def execute(self, context):
        opening = (bpy.data.objects.get(self.opening_name)
                   or context.active_object)
        if panel_model(opening) is None:
            return {'CANCELLED'}
        done = sum(1 for o in _panel_openings(opening, self.all_bays)
                   if remove_panels(o))
        self.report({'INFO'}, "Removed panels from %d refrigerator(s)" % done)
        return {'FINISHED'}


def draw_menu_items(layout, context):
    """The opening menu's refrigerator entry, whichever applies."""
    obj = context.active_object
    if removable(obj):
        layout.operator("hb_face_frame.refrigerator_changes",
                        text="Refrigerator Changes...", icon='INFO')
        layout.operator("hb_face_frame.remove_refrigerator",
                        text="Remove Refrigerator", icon='X')
    elif target(obj) is not None:
        layout.operator("hb_face_frame.add_refrigerator",
                        text="Add Refrigerator...", icon='ADD')
    if panel_model(obj) is not None:
        layout.operator("hb_face_frame.refrigerator_panels",
                        text=("Edit Appliance Panels..." if has_panels(obj)
                              else "Appliance Panels..."),
                        icon='MOD_SOLIDIFY')
        if has_panels(obj):
            layout.operator("hb_face_frame.remove_refrigerator_panels",
                            text="Remove Appliance Panels", icon='X')


classes = (
    HB_PG_refrigerator_bay,
    hb_face_frame_OT_add_refrigerator,
    hb_face_frame_OT_refrigerator_changes,
    hb_face_frame_OT_remove_refrigerator,
    hb_face_frame_OT_refrigerator_panels,
    hb_face_frame_OT_remove_refrigerator_panels,
    hb_face_frame_OT_copy_refrigerator_panels,
)

register, unregister = bpy.utils.register_classes_factory(classes)
