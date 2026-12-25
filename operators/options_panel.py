"""OPTIONS tab for the viewport panel -- the active library's settings.

Every product library keeps its settings as ``draw_*_ui(layout,
context)`` methods on its own scene property group, and each names the
ones worth reaching for as ``OPTION_FORMS`` on its catalog. This tab
lists whichever library the scene is set to, so switching library
switches what the tab offers -- the same way the browser beside it
switches what it places.

A section is reached one of two ways:

* **Pages** -- a catalog can name a section in ``OPTION_PAGES``, and
  then its row is a header that folds open in place, the way the
  library's category headers do: the section's list, fields and
  commands unfold beneath it as GPU widgets, and a second click folds
  them away. Nothing replaces the tab, so nothing has to be backed out
  of. A dropdown is a value button that pops a native menu at the
  cursor; a checkbox is a row that flips a bool. Nothing opens a
  dialog.
* **Forms** -- a section without a page is a row opening a native popup
  that calls the library's own draw method: the sidebar's UI, verbatim.
  This is the fallback while the pages are built out section by
  section.

A ``pool`` page is a named list you pick from, add to and assign (the
cabinet styles), with the active item's fields and commands below it.
A ``form`` page is fields on the library's own property group (the
handles).

Another tab can draw its own page with these widgets: ``build_page``
takes a blocks function and that tab's ScrollList, and
``field_blocks`` / ``pool_blocks`` / ``form_blocks`` build the blocks.
A ``section`` block it builds may carry a fourth item, a callable that
folds it, so the page keeps its own fold state.

Another add-on can add rows to a library's form page without the
catalog knowing it: ``register_page_extension(method, blocks_fn)``
appends whatever ``blocks_fn(context)`` returns (built with
``field_blocks``) under that page's fields, above its commands.

Field kinds: ``enum`` (a dropdown), ``bool`` (a checkbox), ``distance``
(a value you click into and type, in the placement typing grammar),
``number`` (a plain number typed the same way -- a scale, a count, an
angle in degrees), ``choices`` (an enum shown as a grid of buttons, one
per choice, the current one lit: a click picks it -- for a short list
picked often, like a wall's type; items whose identifier starts
``HEADER_`` caption the buttons after them), ``value`` (a labelled value to read, from a callable
given the owner), ``thumb`` (an enum picked from a grid of pictures -- see thumb_picker),
``text`` (a string you click into and type), ``choice`` (a dropdown
with a chip that turns it into typed text, for a value outside the
list), ``locked`` (a distance that follows its source until its padlock
chip is opened; with ``list`` set, a dropdown held shut the same way,
``chip`` False on the rows sharing another row's padlock), ``native`` (a colour or datablock, edited through Blender's
own field in a popover), ``file`` (a path, chosen in Blender's file
browser and cleared by the chip on its row), ``items`` (a row per item of a
collection, each with a remove chip), ``pick`` (a button opening a menu
of commands worked out as it opens), ``canvas`` (a picture the page draws
itself and takes clicks on: a dict of ``height`` (unscaled px),
``paint(shader, font_id, rect, mx, my, s)`` and ``hit(context, rect,
mx, my)``), ``icons`` (a row of square command
buttons, each an icon that names itself on hover: ``(icon, label,
operator[, kwargs[, when]])``, ``when`` taking the owner), ``notes`` (lines of text a callable
works out from the context) and ``gap`` (space). A field may carry a dict after its label: ``when``
hides it unless the callable, given the owner, says so; ``thumb`` maps
a choice to its picture; ``eye`` names a bool shown as an eye chip at the
row's end, for a value that can be left off what is printed.
"""

import bpy

from .. import units
from .. import hb_placement
from . import field_suggest
from ..hb_icons import draw_icon, has_icon
from ..hb_gpu_draw import (
    draw_rect,
    draw_rect_outline,
    draw_rects,
    draw_text,
    point_in_rect,
)
from ..hb_gpu_ui import (
    semibold_font,
    Theme,
    begin_clip,
    end_clip,
    ScrollList,
    scale,
    text_width,
    fit_text,
    draw_centered_text,
    draw_polyline,
    arc_points,
    paint_button,
    glyph_rename,
    glyph_delete,
    glyph_plus,
    glyph_pencil,
    glyph_brush,
    glyph_duplicate,
    glyph_check,
    note_tip,
    glyph_chevron,
    glyph_caret,
    paint_field,
    paint_check,
    enum_items,
    enum_label,
    InlineEdit,
    paint_inline_edit,
    clear_tip,
    note_tip_if_cut,
    paint_tip,
)

PREFERRED_WIDTH = 300       # unscaled
# An 'actions' row reads a fifth item on each button as its width weight.
# Hosted pages check for this before passing one.
ACTION_WEIGHTS = True

# ---- Layout (unscaled px) --------------------------------------------------
ROW_H = 22
ROW_GAP = 2
SECTION_H = 20          # tall enough to carry a button on the right
NEW_BTN_H = 16          # the + NEW chip inside a section header
NEW_BTN_PAD = 6         # its gap from the header text and the edge
GROUP_GAP = 8
BTN = 18
PAD = 4
FONT = 10
ACCENT_W = 3
GEAR = 18           # the delete chip on the active style's row
CONFIRM_TEXT = "Delete?"    # what that chip says once clicked
ARROW = 14          # a move up / move down chip on the active row
ARROW_GAP = 2       # between the two chips and the settings button
PLUS_SPAN = 8       # full width of the plus mark, not half
PLUS_GAP = 4        # plus mark to the word NEW
INDENT = 8          # an unfolded section's content, in from its header
CHIP = 18            # a toggle or remove chip at the end of a field row
TILE_H = 86          # one picture tile on a sub-page's tile grid
TILE_COLS = 3
TILE_NAME_H = 14     # the name under a tile's picture
TILE_BAR_H = 20      # a style tile's strip of checkbox and icons
TILE_ICON = 18       # one icon button on that strip
CARD_H = 50          # the summary card over a pool's selected item
TITLE_H = 28         # a page's title row
HINT_H = 18          # a line of help: shorter than a row, and dim

# Commands that undo or remove: drawn as text until hovered, so they sit
# back from the ones that make things
QUIET_OPS = set()
DOT = 8              # a list row's colour dot


def form_sections(context):
    """((label, draw method name), ...) for the library the scene is set
    to -- the catalog's OPTION_FORMS, empty for a library that names
    none."""
    from . import library_panel
    cat = library_panel.active_catalog(context)
    return tuple(getattr(cat, 'OPTION_FORMS', ()) or ()) if cat else ()


def subpage_specs(context):
    """{key: sub-page spec} for the active library -- the catalog's
    OPTION_SUBPAGES. A sub-page takes the tab over, with a way back."""
    from . import library_panel
    cat = library_panel.active_catalog(context)
    return dict(getattr(cat, 'OPTION_SUBPAGES', None) or {}) if cat else {}


# The sub-page on screen in place of the tab's sections, by key, or None.
_subpage = None


def open_subpage(key):
    global _subpage
    _subpage = key
    _list.offset = 0.0
    _tag()


def close_subpage():
    global _subpage
    _subpage = None
    _editing.clear()
    _list.offset = 0.0
    _tag()


# Pools of a tiles-only sub-page showing the pick's settings instead of
# the tiles, by collection name.
_editing = set()


def pool_editing(spec):
    """True while a tiles-only page shows its pick's settings."""
    return (bool(spec.get('tiles_only'))
            and spec.get('collection') in _editing)


def edit_pool_item(collection, edit=True):
    if edit:
        _editing.add(collection)
    else:
        _editing.discard(collection)
    _list.offset = 0.0
    _tag()


def page_specs(context):
    """{draw method name: page spec} for the active library -- the
    catalog's OPTION_PAGES, empty for a library that names none."""
    from . import library_panel
    cat = library_panel.active_catalog(context)
    return dict(getattr(cat, 'OPTION_PAGES', None) or {}) if cat else {}


_list = ScrollList(bar_width=4, bar_pad=4, min_rows=3)
# Inline rename, keyed by style index -- the same field the scene
# navigator renames rooms with, so the two lists behave alike. The pool
# being renamed is remembered beside it, since the key alone does not
# say which list the index counts.
_edit = InlineEdit()
_edit_pool = None
# The style whose delete chip has been clicked once, as (pool key,
# index). The chip then reads "Delete?" and the next click on it is the
# one that removes; a click anywhere else in the tab stands it down.
_armed_delete = None
# The last press on a 'list_row', as (row key, time): a second press on
# the same row soon after is a double click, which renames it.
_last_list_click = None
# Inline value typing for a distance field, keyed by (ID, path, prop).
_value_edit = InlineEdit()
_edit_kind = None       # the field kind being typed into
_edit_options = {}      # that field's own dict (see field_suggest)


# ---- Typed-distance parsing (borrowed from PlacementMixin) --------------
# The same grammar the placement tools and the size labels accept:
# inches, fractions, feet'inches". Lent to a holder class so the parser
# comes without the placement state machine.

class _DistanceParser:
    parse_typed_distance = hb_placement.PlacementMixin.parse_typed_distance
    _parse_feet_inches = hb_placement.PlacementMixin._parse_feet_inches
    _extract_number = hb_placement.PlacementMixin._extract_number
    _number_to_scene_units = hb_placement.PlacementMixin._number_to_scene_units
    typed_value = ""


_parser = _DistanceParser()


def field_distance_text(unit_settings, value):
    """A distance field's value as it reads. Inches normally show to the
    nearest 1/16", but a value typed off that grid (0.76") shows to the
    thousandth, so the field doesn't look like it threw the entry away.
    A whole 1/32" shows in full (0.09375")."""
    if (unit_settings.system == 'IMPERIAL'
            and unit_settings.length_unit not in ('FEET', 'MILES')):
        inches = units.meter_to_inch(value)
        if abs(inches * 16 - round(inches * 16)) > 0.008:
            if abs(inches * 32 - round(inches * 32)) < 0.008:
                inches = round(inches * 32) / 32
                return units.format_number(inches) + '"'
            return units.format_number(round(inches, 3)) + '"'
    return units.unit_to_string(unit_settings, value)


def parse_distance(text):
    """Typed string -> metres, or None."""
    try:
        return _parser.parse_typed_distance(text)
    except Exception:
        return None


# Field kinds a click types into; Tab walks from one to the next.
TYPED_KINDS = ('distance', 'text', 'number')
# Of those, the ones a press-and-drag adjusts, like Blender's own fields
DRAG_KINDS = ('distance', 'number')
DRAG_THRESHOLD = 4          # px of travel before a press becomes a drag
DRAG_PIXELS_PER_STEP = 8    # px of drag per step, times the UI scale


def _is_angle(owner, prop):
    try:
        p = owner.bl_rna.properties[prop]
        return p.type == 'FLOAT' and p.unit == 'ROTATION'
    except Exception:
        return False


def number_text(owner, prop):
    """A 'number' field's value as it reads: an int as is, an angle in
    degrees, any other float to the property's own precision."""
    import math
    value = getattr(owner, prop, 0) or 0
    if isinstance(value, int):
        return str(value)
    if _is_angle(owner, prop):
        return "%g°" % round(math.degrees(value), 2)
    try:
        digits = max(int(owner.bl_rna.properties[prop].precision), 2)
    except Exception:
        digits = 3
    return "%g" % round(float(value), digits)


def parse_number(text):
    """Typed string -> float, or None. Takes a fraction ("3/8") or a
    whole and a fraction ("2 1/2", "2-1/2"), and ignores a trailing
    degree or inch mark."""
    from fractions import Fraction
    text = text.strip().rstrip('°"').strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    # Arithmetic ("90/4", "3*1.5", "(7-1)/2"), fractions included.
    value = hb_placement.evaluate_typed_expression(text)
    if value is not None:
        return value
    sign = -1.0 if text.startswith('-') else 1.0
    parts = text.lstrip('-').replace('-', ' ').split()
    try:
        return sign * float(sum(Fraction(p) for p in parts))
    except (ValueError, ZeroDivisionError):
        return None


def _paint_button_label(shader, font_id, s, rect, label, icon, color):
    """A button's label, centred, led by its icon when it has one that
    is baked. Returns the text shown (cut short to fit)."""
    if not icon or not has_icon(icon):
        shown = fit_text(font_id, FONT * s, label, rect[2] - 12 * s)
        draw_centered_text(font_id, rect, FONT * s, color, shown)
        return shown
    isz = 16 * s
    pad = 5 * s
    shown = fit_text(font_id, FONT * s, label, rect[2] - 12 * s - isz - pad)
    tw = text_width(font_id, FONT * s, shown)
    rx, ry, rw, rh = rect
    left = rx + max((rw - isz - pad - tw) / 2.0, 6 * s)
    draw_icon(icon, (left, ry, isz, rh), color, size=16)
    shader.bind()
    draw_centered_text(font_id, (left + isz + pad, ry, tw, rh),
                       FONT * s, color, shown)
    return shown


def _field_parts(field):
    """(kind, prop, label, options) from a field tuple, options being the
    optional trailing dict."""
    kind, prop, label = field[0], field[1], field[2]
    options = field[3] if len(field) > 3 and isinstance(field[3], dict) else {}
    return kind, prop, label, options


def _field_shown(field, owner):
    when = _field_parts(field)[3].get('when')
    if when is None:
        return True
    try:
        return bool(when(owner))
    except Exception:
        return True


# ---- Several at once ---------------------------------------------------------
# A page shows one owner, but the selection may hold more of the same
# kind: five cabinets picked to set one depth. A peers function names
# them -- fn(owner) -> the other owners an edit to `owner` also goes to --
# and the fields then read "Mixed" where they differ and write to all.

_peer_fns = []


def register_peers(fn):
    if fn not in _peer_fns:
        _peer_fns.append(fn)


def unregister_peers(fn):
    if fn in _peer_fns:
        _peer_fns.remove(fn)


def peers(owner):
    """The other owners an edit to `owner` also goes to."""
    out = []
    for fn in _peer_fns:
        try:
            out.extend(fn(owner) or ())
        except Exception:
            pass
    return out


# Dropdown entries that can't be picked with the owner's other settings.
# fn(owner, prop, identifiers) -> {identifier: reason}; the menu grays
# those and says why. The entry in use is never grayed.

_unavailable_fns = []


def register_unavailable(fn):
    if fn not in _unavailable_fns:
        _unavailable_fns.append(fn)


def unregister_unavailable(fn):
    if fn in _unavailable_fns:
        _unavailable_fns.remove(fn)


def unavailable(owner, prop, identifiers):
    """{identifier: reason} from everything registered."""
    out = {}
    for fn in _unavailable_fns:
        try:
            out.update(fn(owner, prop, identifiers) or {})
        except Exception as ex:
            print('Home Builder: %s availability failed: %s' % (prop, ex))
    return out


def _same(a, b):
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return False
    return a == b


def is_mixed(owner, prop):
    """True when the owner's peers do not all share its value."""
    others = peers(owner)
    if not others:
        return False
    try:
        value = getattr(owner, prop)
        return any(not _same(getattr(p, prop), value) for p in others)
    except Exception:
        return False


def write(owner, prop, value):
    """Set `prop` on the owner and on each of its peers."""
    setattr(owner, prop, value)
    for peer in peers(owner):
        try:
            if getattr(peer, prop) != value:
                setattr(peer, prop, value)
        except Exception as ex:
            print('Home Builder: %s failed on %s: %s'
                  % (prop, getattr(peer.id_data, 'name', '?'), ex))


def _resolve(id_data, path):
    """The owner an (ID, path) key names. A prop on the ID itself has
    an empty path, which path_resolve does not take; one seen through
    a schema (prop_proxy) is built again from its key."""
    if path.startswith('#proxy:'):
        from . import prop_proxy
        return prop_proxy.resolve(id_data, path)
    return id_data.path_resolve(path) if path else id_data


def _owner_key(owner, prop):
    try:
        if owner.id_data == owner:
            return (owner, "", prop)        # a prop on the ID itself
        return (owner.id_data, owner.path_from_id(), prop)
    except Exception:
        return None


# ---- Pools -------------------------------------------------------------------

def _main_group(name, context):
    """A property group on the MAIN scene. Style pools are project-
    global -- every room sees the same set -- so they live there rather
    than on whichever room is open."""
    from .. import hb_project
    try:
        main = hb_project.get_main_scene(context)
    except TypeError:
        main = hb_project.get_main_scene()
    if main is None:
        main = context.scene
    return getattr(main, name, None)


def _norm_action(action):
    """(label, operator, prop, value) from a catalog's (label, operator)
    pair or its four-tuple naming one operator property and its value.
    A dict in the prop slot is the operator's keyword arguments whole,
    a fifth item, when given, weights the button's width in its row, and
    a sixth names an icon drawn before the label."""
    if len(action) >= 4:
        return tuple(action[:6])
    label, op = action[0], action[1]
    return (label, op, None, None)


class PoolSpec:
    """A named pool: what it is called, where it lives, what acts on it.

    `props` is the name of the scene property group holding the
    collection; `fields` are (kind, property, label) drawn for the
    active item; `actions` are rows of commands; `scene_fields` are
    fields of the same shape on the ROOM's copy of the group -- a
    setting that belongs to the section but not to any one item.
    `actions_first` puts the commands straight under the list, for a
    pool whose item has more fields than fit on screen.
    `scope` 'scene' reads the group off the open scene instead of the
    main one; `props` may instead be a callable(context) returning the
    owner itself, for a collection that isn't on a scene property group
    (the active level's rooms); `list_label` heads the list; `row_text` says what a row
    shows (the item's name by default); `rename_prop` is what a second
    click on the active row types into, None for no rename; and
    `allow_empty` lets the last item be removed, and `can_remove(item)`
    says which items may be removed at all (every one by default).
    `head_action` is (icon, operator, tip): a small icon button at the
    right of the list's header, for a command on the whole list.
    `on_select(context, item)` is called when a row is clicked.
    `move_every_row` puts the move arrows on every row rather than the
    active one alone, for a list whose order is what it means (a press
    on one moves that row).
    `reorder_op` lets a row be pressed and dragged to a new place in the
    list: the operator is run with `from_index` and `to_index` once the
    row is dropped, the row being dragged made the active one first.
    `row_dot(context, item)` gives a row a colour dot (an (r, g, b) or
    None), `row_count(context, item)` a number at its end, and
    `summary(context, item)` a card over the selected item's fields --
    {'title', 'lines', 'swatch'}.
    Any operator left None simply leaves that control out.
    """

    def __init__(self, title, props, collection, index, add_op=None,
                 remove_op=None, duplicate_op=None, move_op=None,
                 fields=(), actions=(), scene_fields=(),
                 actions_first=False, scope='main', list_label="Styles",
                 row_text=None, rename_prop='name', allow_empty=False,
                 row_dot=None, row_count=None, summary=None,
                 move_every_row=False, reorder_op=None, can_remove=None,
                 head_action=None, on_select=None):
        self.title = title
        self.props = props
        self.collection = collection
        self.index = index
        self.add_op = add_op
        self.remove_op = remove_op
        self.duplicate_op = duplicate_op
        self.move_op = move_op
        self.fields = tuple(fields)
        self.actions = tuple(tuple(_norm_action(a) for a in row)
                             for row in actions)
        self.scene_fields = tuple(scene_fields)
        self.actions_first = actions_first
        self.scope = scope
        self.list_label = list_label
        self.row_text = row_text
        self.rename_prop = rename_prop
        self.allow_empty = allow_empty
        self.row_dot = row_dot
        self.row_count = row_count
        self.summary = summary
        self.move_every_row = move_every_row
        self.reorder_op = reorder_op
        self.can_remove = can_remove
        self.head_action = head_action
        self.on_select = on_select

    @property
    def key(self):
        """What this pool is, for telling two specs of it alike: a
        page's spec is built afresh on every draw."""
        return (self.props, self.collection)

    def owner(self, context):
        if callable(self.props):
            return self.props(context)
        if self.scope == 'scene':
            return getattr(context.scene, self.props, None)
        return _main_group(self.props, context)

    def removable(self, context, i):
        """Whether the item at i may be removed."""
        if not self.remove_op:
            return False
        items = self.items(context)
        if not 0 <= i < len(items) or len(items) <= (0 if self.allow_empty else 1):
            return False
        if self.can_remove is None:
            return True
        try:
            return bool(self.can_remove(items[i]))
        except Exception:
            return False

    def text(self, item):
        """What the item's row says."""
        if self.row_text is not None:
            try:
                return str(self.row_text(item) or "")
            except Exception:
                pass
        return str(getattr(item, 'name', "") or "")

    def scene_owner(self, context):
        """The room's own copy of the group, for scene_fields."""
        if callable(self.props):
            return None
        return getattr(context.scene, self.props, None)

    def items(self, context):
        owner = self.owner(context)
        return list(getattr(owner, self.collection, ()) or ()) if owner else []

    def active_index(self, context):
        owner = self.owner(context)
        return int(getattr(owner, self.index, -1) or 0) if owner else -1

    def set_active(self, context, i):
        owner = self.owner(context)
        if owner is not None and getattr(owner, self.index, None) != i:
            setattr(owner, self.index, i)
            self.selected(context)

    def selected(self, context):
        """A row was clicked: tell the page, if it asked to know."""
        if self.on_select is None:
            return
        try:
            item = self.active(context)
            if item is not None:
                self.on_select(context, item)
        except Exception as ex:
            print('Home Builder: on_select failed: %s' % ex)

    def active(self, context):
        items = self.items(context)
        i = self.active_index(context)
        return items[i] if 0 <= i < len(items) else None


def _pool_from_spec(spec):
    return PoolSpec(
        title=spec.get('title', "Styles"),
        props=spec['props'],
        collection=spec['collection'],
        index=spec['index'],
        add_op=spec.get('add_op'),
        remove_op=spec.get('remove_op'),
        duplicate_op=spec.get('duplicate_op'),
        move_op=spec.get('move_op'),
        fields=spec.get('fields', ()),
        actions=spec.get('actions', ()),
        scene_fields=spec.get('scene_fields', ()),
        actions_first=spec.get('actions_first', False),
        scope=spec.get('scope', 'main'),
        list_label=spec.get('list_label', "Styles"),
        row_text=spec.get('row_text'),
        rename_prop=spec.get('rename_prop', 'name'),
        allow_empty=spec.get('allow_empty', False),
        row_dot=spec.get('row_dot'),
        row_count=spec.get('row_count'),
        summary=spec.get('summary'),
        move_every_row=spec.get('move_every_row', False),
        reorder_op=spec.get('reorder_op'),
        can_remove=spec.get('can_remove'),
        head_action=spec.get('head_action'),
        on_select=spec.get('on_select'),
    )


# ---- Sections ----------------------------------------------------------------
# Which sections are unfolded, keyed by (product tab, draw method) so a
# section left open on one library does not open a same-named one on
# another. Kept in the user's folder for this extension, so the tab
# comes back the way it was left rather than folded shut every session.
# Until something has been saved, the face frame cabinet styles start
# open: that pool is reached for mid-design, so its list should be there
# when the tab is.

_DEFAULT_EXPANDED = (('FACE FRAME', 'draw_cabinet_styles_ui'),)
_STATE_FILE = 'options_panel.json'
_expanded = None        # loaded the first time it is asked for


def _state_path(create=False):
    import os
    addon_pkg = __package__.rsplit('.operators', 1)[0]
    try:
        folder = bpy.utils.extension_path_user(addon_pkg, create=create)
    except Exception:
        folder = bpy.utils.user_resource('CONFIG', path='home_builder_5',
                                         create=create)
    return os.path.join(folder, _STATE_FILE) if folder else None


def _expanded_sections():
    global _expanded
    if _expanded is None:
        import json
        _expanded = set(_DEFAULT_EXPANDED)
        try:
            with open(_state_path(), encoding='utf-8') as fh:
                saved = json.load(fh).get('expanded')
            # A field group ('group:...') starts folded in every
            # session: only the library's sections are remembered.
            _expanded = {(str(tab), str(method)) for tab, method in saved
                         if not str(method).startswith('group:')}
        except Exception:
            pass        # no file yet, or one that cannot be read
    return _expanded


def _save_expanded():
    import json
    try:
        with open(_state_path(create=True), 'w', encoding='utf-8') as fh:
            json.dump({'expanded': sorted(
                key for key in _expanded_sections()
                if not key[1].startswith('group:'))}, fh, indent=1)
    except Exception as ex:
        print('Home Builder: could not save the options layout: %s' % ex)


def _section_key(context, method):
    from . import library_panel
    return (library_panel.active_tab(context), method)


def toggle_section(context, method):
    key = _section_key(context, method)
    expanded = _expanded_sections()
    if key in expanded:
        expanded.discard(key)
    else:
        expanded.add(key)
    _save_expanded()
    _tag()


def section_expanded(context, method):
    return _section_key(context, method) in _expanded_sections()


def _pool_blocks(context, pool):
    """The blocks of one pool: its list, the active item's fields, and
    the commands that act on it."""
    blocks = [('head', (pool.list_label, pool.add_op is not None, pool))]
    active = pool.active_index(context)
    for i, item in enumerate(pool.items(context)):
        blocks.append(('style', (i, pool.text(item), i == active, pool)))
    commands = []
    if pool.actions:
        commands.append(('gap', None))
        for row in pool.actions:
            commands.append(('actions', row))
    if pool.duplicate_op:
        commands.append(('actions',
                         (("Duplicate", pool.duplicate_op, None, None),)))
    if pool.actions_first:
        blocks.extend(commands)
    item = pool.active(context)
    if item is not None and pool.summary is not None:
        blocks.append(('gap', None))
        blocks.append(('card', pool))
    if item is not None and pool.fields:
        blocks.append(('gap', None))
        blocks.extend(_field_blocks(context, pool.fields, item))
    if not pool.actions_first:
        blocks.extend(commands)
    scene_owner = pool.scene_owner(context) if pool.scene_fields else None
    if scene_owner is not None:
        blocks.append(('gap', None))
        blocks.extend(_field_blocks(context, pool.scene_fields, scene_owner))
    return blocks


def _field_blocks(context, fields, owner):
    """Blocks for a run of fields on one owner -- a form's group or a
    pool's active item. ``when`` applies to every kind, so a caption or
    a row of commands can come and go with the values around it. ``on``
    turns the owner into the one a field is really on (settings kept on
    something attached to it); the field is left out when that is None."""
    blocks = []
    page_owner = owner
    for field in fields:
        owner = page_owner
        on = (field[3].get('on') if len(field) > 3
              and isinstance(field[3], dict) else None)
        if on is not None:
            owner = on(page_owner)
            if owner is None:
                continue
        if not _field_shown(field, owner):
            continue
        if field[0] == 'gap':
            blocks.append(('gap', None))
        elif field[0] == 'label':
            blocks.append(('label', field[2]))
        elif field[0] == 'notes':
            # Lines worked out as the section is drawn: the callable is
            # given the context (and the owner, where it asks for it)
            # and returns the text, or nothing.
            try:
                if _field_parts(field)[3].get('owner'):
                    lines = field[1](context, owner) or ()
                else:
                    lines = field[1](context) or ()
            except Exception:
                lines = ()
            blocks.extend(('note', line) for line in lines)
        elif field[0] == 'hints':
            # Help, not settings: the same as notes, drawn small and dim.
            try:
                if _field_parts(field)[3].get('owner'):
                    lines = field[1](context, owner) or ()
                else:
                    lines = field[1](context) or ()
            except Exception:
                lines = ()
            blocks.extend(('hint', line) for line in lines)
        elif field[0] == 'value':
            # A labelled value to read, worked out by a callable given
            # the owner -- a count, a source, what the thing is.
            try:
                text = field[1](owner)
            except Exception:
                text = None
            if text is not None and text != "":
                blocks.append(('value', (field[2], str(text))))
        elif field[0] == 'actions':
            # A row of commands placed among the fields, so a section
            # can group its commands under the label they belong to.
            blocks.append(('actions', tuple(_norm_action(a) for a in field[1])))
        elif field[0] == 'icons':
            # A row of icon buttons: a section's commands in one line.
            row = tuple(
                (a[1], a[2], a[3] if len(a) > 3 else None, a[0])
                for a in field[1]
                if len(a) < 5 or a[4] is None or a[4](owner))
            if row:
                blocks.append(('icon_actions', row))
        elif field[0] == 'pick':
            blocks.append(('pick', (field[2], field[1])))
        elif field[0] == 'items':
            blocks.extend(_item_blocks(context, field, owner))
        elif field[0] == 'group':
            blocks.extend(_group_blocks(context, field, owner))
        elif field[0] == 'choices':
            blocks.append(('choices', (field, owner)))
        elif field[0] == 'tiles':
            blocks.append(('picture_tiles',
                           (_field_parts(field)[3].get('cells'), owner)))
        else:
            blocks.append(('field', (field, owner)))
    return blocks


def _choice_rows(field, owner):
    """A 'choices' field laid out as rows: ('caption', text) for its label
    and for each HEADER_ item, ('buttons', [(identifier, label)], cols)
    for the buttons, `cols` to a row (2 unless the field says)."""
    _kind, prop, label, options = _field_parts(field)
    cols = max(1, int(options.get('cols', 2)))
    rows = [('caption', label)] if label else []
    run = []

    def flush():
        for i in range(0, len(run), cols):
            rows.append(('buttons', run[i:i + cols], cols))
        run.clear()

    for ident, item_label in enum_items(owner, prop):
        if ident.startswith('HEADER_'):
            flush()
            rows.append(('caption', item_label.strip('─ ').strip()))
        else:
            run.append((ident, item_label))
    flush()
    return rows


def _group_blocks(context, field, owner):
    """A group of fields that folds under a header saying what is set
    in it, so a long form reads at a glance and opens where it is
    needed. Folded until opened; remembered like the sections are."""
    _kind, key, label, options = _field_parts(field)
    method = 'group:' + key
    expanded = section_expanded(context, method)
    summary = ""
    fn = options.get('summary')
    if fn is not None:
        try:
            summary = fn(owner) or ""
        except Exception:
            summary = ""

    def toggle(m=method):
        toggle_section(bpy.context, m)

    blocks = [('section', (label, method, expanded, toggle, summary,
                           options.get('icon')))]
    if expanded:
        inner = _field_blocks(context, options.get('fields', ()), owner)
        blocks.extend(('indent', b) for b in inner)
        blocks.append(('gap', None))
    return blocks


def _item_blocks(context, field, owner):
    """One row per item of a collection on `owner`: the item's value
    across the row with a remove chip at its end, then whatever fields
    the list says each item carries beneath it."""
    _kind, collection, _label, options = _field_parts(field)
    blocks = []
    remove = options.get('remove')
    extra = options.get('fields')
    for i, item in enumerate(getattr(owner, collection, ()) or ()):
        row = dict(options.get('row') or {})
        row['full'] = True
        if remove is not None:
            op_id, kwargs_fn = remove
            row['remove'] = (op_id, dict(kwargs_fn(i, item)))
        blocks.append(('field', ((options.get('kind', 'text'),
                                  options.get('prop', 'name'), "", row),
                                 item)))
        if extra is not None:
            try:
                more = extra(owner, item) or ()
            except Exception:
                more = ()
            blocks.extend(_field_blocks(context, more, item))
    return blocks


# Rows other add-ons put on a form page: {draw method name: [blocks_fn]}.
_page_extensions = {}


def register_page_extension(method, blocks_fn):
    """Add `blocks_fn(context)` -> blocks under the fields of the form
    page drawn for `method`, on any library that has that page."""
    fns = _page_extensions.setdefault(method, [])
    if blocks_fn not in fns:
        fns.append(blocks_fn)


def unregister_page_extension(method, blocks_fn):
    fns = _page_extensions.get(method, [])
    if blocks_fn in fns:
        fns.remove(blocks_fn)


def _extension_blocks(context, method):
    blocks = []
    for fn in _page_extensions.get(method, ()):
        try:
            blocks.extend(fn(context) or ())
        except Exception as ex:
            print('Home Builder: page extension for %s failed: %s'
                  % (method, ex))
    return blocks


def _form_blocks(context, spec, method=None):
    """The blocks of one form: its fields on the library's group, any
    rows other add-ons have added to it, and the commands under them."""
    group = spec.get('props')
    if spec.get('scope', 'main') == 'scene':
        owner = getattr(context.scene, group, None)
    else:
        owner = _main_group(group, context)
    if owner is None:
        return []
    blocks = _field_blocks(context, spec.get('fields', ()), owner)
    if method is not None:
        blocks.extend(_extension_blocks(context, method))
    actions = spec.get('actions', ())
    if actions:
        blocks.append(('gap', None))
        for row in actions:
            blocks.append(('actions', tuple(_norm_action(a) for a in row)))
    return blocks


# ---- Provider interface ----------------------------------------------------

def _subpage_blocks(context, spec, with_back=True):
    """A sub-page: the way back, then a picture of every item in the
    pool as a grid of tiles, the commands that act on the pick, and the
    pool itself -- its list, the pick's fields and its commands.

    A 'tiles_only' page has no list: the tiles are the list, and Edit
    swaps them for the pick's settings until its Back row is clicked."""
    pool = _pool_from_spec(spec)
    blocks = [('back', spec.get('title', "Back"))] if with_back else []
    if spec.get('tiles_only') and pool.collection in _editing:
        return blocks + _tile_edit_blocks(context, spec, pool)
    notes = spec.get('notes')
    if notes is not None:
        try:
            lines = notes(context) or ()
        except Exception:
            lines = ()
        blocks.extend(('note', line) for line in lines)
    # 'tile_groups' splits the pool across grids, each showing the
    # items its 'filter' passes under its own 'heading'; a plain
    # 'tiles' is one grid of everything.
    groups = spec.get('tile_groups')
    if groups is None:
        groups = [spec['tiles']] if spec.get('tiles') is not None else []
    items = pool.items(context)
    for tiles in groups:
        count = len(_tile_indices(context, tiles, items))
        heading = tiles.get('heading')
        if heading:
            if count == 0 and tiles.get('hide_empty'):
                continue
            blocks.append(('note', heading))
        if tiles.get('new') is not None:
            count += 1
        for row in range((count + TILE_COLS - 1) // TILE_COLS):
            blocks.append(('tiles', (pool, tiles, row)))
    for row in spec.get('top_actions', ()):
        blocks.append(('actions', tuple(_norm_action(a) for a in row)))
    if spec.get('tiles_only'):
        return blocks
    blocks.append(('gap', None))
    blocks.extend(_pool_blocks(context, pool))
    return blocks


def _pick_checks(context, spec, pool):
    """A tiles-only page's checkboxes about its pick: 'pick_checks' is
    a list of fn(context, item) -> (label, checked(context), operator,
    kwargs) or None; ticking runs the operator."""
    item = pool.active(context)
    if item is None:
        return []
    blocks = []
    for fn in spec.get('pick_checks', ()):
        try:
            check = fn(context, item)
        except Exception:
            check = None
        if check is not None:
            blocks.append(('check', tuple(check)))
    return blocks


def _tile_edit_blocks(context, spec, pool):
    """The pick of a tiles-only page: a way back to the tiles, its
    name, its fields and its commands."""
    item = pool.active(context)
    if item is None:
        _editing.discard(pool.collection)
        return []

    def back(c=pool.collection):
        edit_pool_item(c, False)

    blocks = [('back', ("%s  |  %s" % (spec.get('title', "Styles"),
                                       pool.text(item)), back))]
    if pool.summary is not None:
        blocks.append(('card', pool))
    # A page can lock the name (it then only reads) and say where the
    # text that prints is set instead.
    locked = spec.get('name_locked')
    note = locked(context) if locked else None
    if note:
        blocks.append(('field', (('text', pool.rename_prop, "Name",
                                  {'readonly': True, 'plain': True}),
                                 item)))
        blocks.append(('label', note))
    else:
        blocks.append(('field', (('text', pool.rename_prop, "Name"), item)))
    blocks.extend(_pick_checks(context, spec, pool))
    blocks.extend(_field_blocks(context, pool.fields, item))
    blocks.append(('gap', None))
    for row in pool.actions:
        blocks.append(('actions', tuple(_norm_action(a) for a in row)))
    # A front style's add copies the pick, so it is the duplicate here.
    row = []
    dup = pool.duplicate_op or pool.add_op
    if dup:
        row.append(("Duplicate", dup, None, None))
    if pool.removable(context, pool.active_index(context)):
        row.append(("Delete", pool.remove_op, None, None))
    if row:
        blocks.append(('actions', tuple(row)))
    return blocks


def _blocks(context):
    """The tab's content as (kind, payload) blocks, top to bottom."""
    global _subpage
    if _subpage is not None:
        spec = subpage_specs(context).get(_subpage)
        if spec is not None:
            return _subpage_blocks(context, spec)
        _subpage = None         # another library: its pages are gone
    blocks = []
    blocks.append(('head', ("Options", False, None)))
    pages = page_specs(context)
    for label, method in form_sections(context):
        spec = pages.get(method)
        kind = spec.get('kind') if spec else None
        if kind not in ('pool', 'form', 'blocks'):
            blocks.append(('form', (label, method)))
            continue
        expanded = section_expanded(context, method)
        blocks.append(('section', (label, method, expanded)))
        if expanded:
            if kind == 'pool':
                inner = _pool_blocks(context, _pool_from_spec(spec))
            elif kind == 'blocks':
                # A section that lays itself out: spec['blocks'](context).
                try:
                    inner = list(spec['blocks'](context) or ())
                except Exception as ex:
                    print('Home Builder: %s failed: %s' % (label, ex))
                    inner = []
            else:
                inner = _form_blocks(context, spec, method)
            blocks.extend(('indent', b) for b in inner)
            blocks.append(('gap', None))
    return blocks


def _block_h(block, s):
    kind = block[0]
    if kind == 'indent':
        return _block_h(block[1], s)
    if kind in ('head', 'section'):
        return SECTION_H * s
    if kind == 'title':
        return (TITLE_H + ROW_GAP) * s
    if kind == 'hint':
        return (HINT_H + ROW_GAP) * s
    if kind == 'tiles':
        return (block[1][1].get('height', TILE_H) + ROW_GAP) * s
    if kind == 'picture_tiles':
        return (TILE_H + ROW_GAP) * s
    if kind == 'card':
        return (CARD_H + ROW_GAP) * s
    if kind == 'canvas':
        return (block[1].get('height', TILE_H) + ROW_GAP) * s
    if kind == 'choices':
        return len(_choice_rows(*block[1])) * (ROW_H + ROW_GAP) * s
    if kind == 'gap':
        return GROUP_GAP * s
    if kind == 'list_row' and block[1].get('height'):
        return (block[1]['height'] + ROW_GAP) * s
    return (ROW_H + ROW_GAP) * s


_last_list_h = 0.0      # the list's height at the last build, for Tab


_page = None            # (blocks function, ScrollList) last built
# The page typing started on, and its list height: with two pages on
# screen at once (the panel and the selection inspector) the last one
# drawn is not necessarily the one being typed into.
_typing_page = None     # ((blocks function, ScrollList), list height)


def _current_page():
    """The page on screen: this tab's own, or one another tab hosts
    through build_page. Tab walks its fields."""
    return _page or (_blocks, _list)


def _typed_page():
    return _typing_page[0] if _typing_page else _current_page()


def _typed_fields(context):
    """Every field that is typed into, top to bottom, on screen or
    not: (key, kind, owner, prop, offset from the top, height)."""
    s = scale()
    out, y = [], 0.0
    for block in _typed_page()[0](context):
        h = _block_h(block, s)
        inner = block
        while inner[0] == 'indent':
            inner = inner[1]
        if inner[0] == 'field':
            row = _field_entries(context, inner[1][0], inner[1][1],
                                 0.0, 0.0, 100.0, ROW_H * s, s)[0]
            if (row[1] in TYPED_KINDS
                    and not row[8].get('readonly')):
                out.append((_owner_key(row[4], row[2]), row[1], row[4],
                            row[2], y, h, row[8]))
        y += h
    return out


def _begin_typing(kind, owner, prop, page=None, options=None):
    """A distance is typed fresh; text is edited from what is there,
    all of it selected so that typing replaces it. `page` is the page
    being typed on, when it is not the one built last."""
    global _edit_kind, _edit_options, _typing_page
    key = _owner_key(owner, prop)
    if key is None:
        return False
    _edit_kind = kind
    _edit_options = options or {}
    _typing_page = page or (_current_page(), _last_list_h)
    if kind == 'text':
        _value_edit.begin(key, str(getattr(owner, prop, "") or ""),
                          select=True)
    else:
        _value_edit.begin(key, '')
    return True


def _begin_neighbour(context, key, step):
    """Move typing to the field after (or before) `key`, scrolling it
    into view. False at either end of the tab."""
    fields = _typed_fields(context)
    keys = [f[0] for f in fields]
    if key not in keys:
        return False
    i = keys.index(key) + step
    if not 0 <= i < len(fields):
        return False
    _key, kind, owner, prop, offset, height, options = fields[i]
    page = _typing_page or (_current_page(), _last_list_h)
    if not _begin_typing(kind, owner, prop, page, options):
        return False
    list_h = page[1]
    if list_h > 0:
        page[0][1].scroll_into_view(offset, height, list_h)
    return True


def build(rect, context):
    return build_page(rect, context, _blocks, _list)


def build_page(rect, context, blocks_fn, lst):
    """Lay out another tab's page with this tab's widgets.

    `blocks_fn(context)` returns the page as blocks -- field_blocks,
    pool_blocks and form_blocks build them -- and `lst` is that tab's
    own ScrollList, so each page keeps its scroll. paint and hit take
    the entries as they are; scroll_page scrolls them.

    Rows inside `rect`. Entries:

        ('section_row', label, method_name, rect, expanded, toggle,
                      summary, icon)   icon None on most
                      toggle None for a library section, else a callable
        ('value_row', label, text, rect)
        ('styles_head', label, rect, add_rect, pool)   add_rect None on most
        ('style_row', index, name, rect, is_active, gear_rect,
                      up_rect, down_rect, pool)
        ('field_row', kind, prop, label, owner, value, rect, value_rect)
        ('action_btn', label, op_id, prop, value, rect, enabled, icon)
                      icon None, or an icon drawn before the label
        ('icon_btn', label, op_id, kwargs, rect, enabled, icon)
        ('form_row', label, method_name, rect)
        ('styles_clip', clip_rect, track, thumb)
    """
    s = scale()
    x0, bottom, w, h = rect
    row_h = ROW_H * s
    sect_h = SECTION_H * s
    gap = ROW_GAP * s

    global _last_list_h, _page
    _page = (blocks_fn, lst)
    blocks = blocks_fn(context)
    polled = {}

    def _h(block):
        return _block_h(block, s)

    content_h = sum(_h(b) for b in blocks)
    list_h, _scrollable, reserve = lst.measure(content_h, h, row_h)
    _last_list_h = list_h
    lst.clamp(content_h, list_h)
    top = bottom + h
    track, thumb = lst.bar_rects(x0, w, top, list_h, content_h, row_h)
    full_w = w - reserve

    entries = [('styles_clip', (x0, top - list_h, w, list_h), track, thumb)]
    for block, block_top, _bb in lst.visible(blocks, top, top - list_h, _h):
        kind, payload = block
        # Content under an unfolded section steps in from its header,
        # so the eye can tell what belongs to it.
        x, row_w = x0, full_w
        while kind == 'indent':
            kind, payload = payload
            x, row_w = x + INDENT * s, row_w - INDENT * s
        if kind == 'gap':
            continue
        if kind == 'section':
            label, method, expanded = payload[:3]
            toggle = payload[3] if len(payload) > 3 else None
            summary = payload[4] if len(payload) > 4 else ""
            icon = payload[5] if len(payload) > 5 else None
            entries.append(('section_row', label, method,
                            (x, block_top - sect_h, row_w, sect_h), expanded,
                            toggle, summary, icon))
        elif kind == 'value':
            label, text = payload
            entries.append(('value_row', label, text,
                            (x, block_top - row_h, row_w, row_h)))
        elif kind == 'label':
            entries.append(('label_row', payload,
                            (x, block_top - row_h, row_w, row_h)))
        elif kind == 'note':
            entries.append(('note_row', payload,
                            (x, block_top - row_h, row_w, row_h)))
        elif kind == 'hint':
            hh = HINT_H * s
            entries.append(('hint_row', payload, (x, block_top - hh, row_w, hh)))
        elif kind == 'title':
            th = TITLE_H * s
            entries.append(('title_row', payload, (x, block_top - th, row_w, th)))
        elif kind == 'head':
            label, with_add, pool = payload
            head_rect = (x, block_top - sect_h, row_w, sect_h)
            add_rect = None
            if with_add:
                bw = (NEW_BTN_PAD * s + PLUS_SPAN * s + PLUS_GAP * s
                      + text_width(0, FONT * s, "NEW") + NEW_BTN_PAD * s)
                bh = NEW_BTN_H * s
                add_rect = (x + row_w - bw, block_top - sect_h + (sect_h - bh) / 2.0,
                            bw, bh)
            # The list's own command, an icon at the right (left of NEW)
            icon_rect = None
            if pool is not None and pool.head_action:
                bh = NEW_BTN_H * s
                right = add_rect[0] - 4 * s if add_rect else x + row_w
                icon_rect = (right - bh, block_top - sect_h + (sect_h - bh) / 2.0,
                             bh, bh)
            entries.append(('styles_head', label, head_rect, add_rect, pool,
                            icon_rect))
        elif kind == 'style':
            i, name, is_active, pool = payload
            rect = (x, block_top - row_h, row_w, row_h)
            # Delete, on the ACTIVE row only and never for the last
            # style: it removes the style you are on, beside its name,
            # and a pool is not allowed to run empty.
            count = len(pool.items(context))
            gear_rect = None
            right = x + row_w - 2 * s
            if is_active and pool.removable(context, i):
                gear = GEAR * s
                gear_w = gear
                if _armed_delete == (pool.key, i):
                    gear_w = text_width(0, FONT * s, CONFIRM_TEXT) + 12 * s
                gear_rect = (right - gear_w,
                             block_top - row_h + (row_h - gear) / 2.0,
                             gear_w, gear)
                right = gear_rect[0]
            # Move up / move down, on the ACTIVE row only. Order is what
            # the list means -- the first style is the one drawings leave
            # white -- so the control belongs on the row, but two more
            # glyphs on every row would crowd a list that is mostly read.
            # Both slots stay reserved at the ends of the list so the
            # remaining chip does not slide sideways.
            up_rect = down_rect = None
            if (pool.move_op and (is_active or pool.move_every_row)
                    and count > 1):
                aw = ARROW * s
                ay = block_top - row_h + (row_h - aw) / 2.0
                dx = right - ARROW_GAP * s - aw
                if i > 0:
                    up_rect = (dx - aw, ay, aw, aw)
                if i < count - 1:
                    down_rect = (dx, ay, aw, aw)
            entries.append(('style_row', i, name, rect, is_active,
                            gear_rect, up_rect, down_rect, pool))
        elif kind == 'actions':
            # An optional fifth item weights a button's share of the row
            # (default 1), so a long label can take room from a short one.
            n = len(payload)
            weights = [max(float(a[4]), 0.1) if len(a) > 4 else 1.0
                       for a in payload]
            unit = (row_w - gap * (n - 1)) / sum(weights)
            bx = x
            for j, action in enumerate(payload):
                label, op_id, prop, value = action[:4]
                # A sixth item names an icon to lead the label.
                icon = action[5] if len(action) > 5 else None
                bw = unit * weights[j]
                rect = (bx, block_top - row_h, bw, row_h)
                bx += bw + gap
                if callable(op_id):
                    # A menu of commands in the row: the ones used less.
                    entries.append(('pick_btn', label, op_id, rect, icon))
                    continue
                entries.append(('action_btn', label, op_id, prop, value,
                                rect, _can_run(op_id, polled), icon))
        elif kind == 'icon_actions':
            # Square buttons from the left, a row's height each.
            step = row_h + gap
            for j, (label, op_id, kwargs, icon) in enumerate(payload):
                rect = (x + j * step, block_top - row_h, row_h, row_h)
                if rect[0] + row_h > x + row_w + 0.5:
                    break           # more than a row holds: the caller's to split
                entries.append(('icon_btn', label, op_id, kwargs, rect,
                                _can_run(op_id, polled), icon))
        elif kind == 'list_row':
            # One line of a list a hosted page keeps itself, as a dict:
            # 'key' (unique on the page), 'text', 'summary' (dim, at the
            # end), 'active', 'click' (a callable or (op, kwargs)),
            # 'rename' (callable(new name), on a double click, from
            # 'name' or the text), 'icons' ((tip, op, kwargs, icon), ...;
            # an icon is a name or (name, folder)), 'remove' ((op,
            # kwargs): the small X; 'confirm' False removes on one click),
            # 'height' (unscaled px, taller than a row) and 'thumb' (a
            # PNG path drawn square at the left, already decoded through
            # thumb_picker.texture in the build step).
            spec = payload
            lr_h = spec.get('height', ROW_H) * s
            rect = (x, block_top - lr_h, row_w, lr_h)
            right = x + row_w - 2 * s
            remove_rect = None
            if spec.get('remove'):
                chip = GEAR * s
                chip_w = chip
                if _armed_delete == ('list', spec.get('key')):
                    chip_w = text_width(0, FONT * s, CONFIRM_TEXT) + 12 * s
                remove_rect = (right - chip_w,
                               block_top - lr_h + (lr_h - chip) / 2.0,
                               chip_w, chip)
                right = remove_rect[0] - ARROW_GAP * s
            icons = []
            ib = row_h - 2 * s
            for tip, op_id, kwargs, icon in reversed(
                    tuple(spec.get('icons') or ())):
                irect = (right - ib, block_top - lr_h + (lr_h - ib) / 2.0,
                         ib, ib)
                right = irect[0] - ARROW_GAP * s
                icons.append((irect, tip, op_id, dict(kwargs or {}), icon,
                              _can_run(op_id, polled)))
            icons.reverse()
            entries.append(('list_row', spec, rect, icons, remove_rect,
                            right))
        elif kind == 'field':
            field, owner = payload
            entries.extend(_field_entries(context, field, owner, x,
                                          block_top, row_w, row_h, s))
        elif kind == 'choices':
            field, owner = payload
            prop = _field_parts(field)[1]
            current = getattr(owner, prop, None)
            if is_mixed(owner, prop):
                current = set() if isinstance(current, set) else None
            y = block_top
            for row in _choice_rows(field, owner):
                if row[0] == 'caption':
                    entries.append(('choice_caption', row[1], (x, y - row_h, row_w, row_h)))
                else:
                    cols = row[2]
                    cw = (row_w - gap * (cols - 1)) / cols
                    for j, (ident, label) in enumerate(row[1]):
                        entries.append(('choice_btn', owner, prop, ident, label,
                                        (x + j * (cw + gap), y - row_h, cw, row_h),
                                        ident in current if isinstance(current, set) else ident == current))
                y -= (ROW_H + ROW_GAP) * s
        elif kind == 'pick':
            label, fn = payload
            entries.append(('pick_btn', label, fn,
                            (x, block_top - row_h, row_w, row_h)))
        elif kind == 'form':
            label, method = payload
            entries.append(('form_row', label, method,
                            (x, block_top - row_h, row_w, row_h)))
        elif kind == 'check':
            entries.append(('check_row', payload,
                            (x, block_top - row_h, row_w, row_h)))
        elif kind == 'back':
            entries.append(('back_row', payload,
                            (x, block_top - row_h, row_w, row_h)))
        elif kind == 'card':
            entries.append(('card', payload,
                            (x, block_top - CARD_H * s, row_w, CARD_H * s)))
        elif kind == 'canvas':
            ch = payload.get('height', TILE_H) * s
            entries.append(('canvas', payload,
                            (x, block_top - ch, row_w, ch)))
        elif kind == 'picture_tiles':
            cells_fn, owner = payload
            try:
                cells = list(cells_fn(context, owner) or ())
            except Exception:
                cells = []
            if cells:
                tile_h = TILE_H * s
                cw = (row_w - gap * (len(cells) - 1)) / len(cells)
                for j, cell in enumerate(cells):
                    entries.append(('picture_tile', cell,
                                    (x + j * (cw + gap), block_top - tile_h,
                                     cw, tile_h)))
        elif kind == 'tiles':
            pool, tiles, row = payload
            items = pool.items(context)
            shown = _tile_indices(context, tiles, items)
            active = pool.active_index(context)
            tile_h = tiles.get('height', TILE_H) * s
            cw = (row_w - gap * (TILE_COLS - 1)) / TILE_COLS
            for col in range(TILE_COLS):
                n = row * TILE_COLS + col
                cell = (x + col * (cw + gap), block_top - tile_h, cw, tile_h)
                if n == len(shown) and tiles.get('new') is not None:
                    entries.append(('tile_new', tiles['new'], cell))
                if n >= len(shown):
                    break
                # The pool index, not the place in the grid: a pick and
                # the icons act on the item itself.
                i = shown[n]
                entries.append(('tile_cell', i, pool.text(items[i]), cell,
                                i == active, pool, tiles, items[i]))
    return entries


def _tile_indices(context, tiles, items):
    """Pool indices of the items a tile grid shows: those its 'filter'
    passes, or all of them, ordered by its 'sort' key(context, item)
    when it has one."""
    filt = tiles.get('filter')
    out = []
    for i, item in enumerate(items):
        try:
            if filt is None or filt(context, item):
                out.append(i)
        except Exception:
            pass
    sort = tiles.get('sort')
    if sort is not None:
        try:
            out.sort(key=lambda i: sort(context, items[i]))
        except Exception:
            pass
    return out


def _native_value(owner, prop):
    """What a 'native' field's button says: a datablock's name, a file's
    name, or nothing for a colour (which is painted instead)."""
    value = getattr(owner, prop, None)
    if value is None or value == "":
        return "None"
    if isinstance(value, str):
        import os
        return os.path.basename(value.rstrip('/\\')) or value
    name = getattr(value, 'name', None)
    return name if isinstance(name, str) else ""


def _field_entries(context, field, owner, x, top, row_w, row_h, s):
    """The entries of one field row: the field, and the chip at its end
    where it has one. 'choice' and 'locked' resolve here to the kind the
    row is being right now -- a dropdown or typed text, a value that can
    be typed into or only read."""
    fkind, prop, label, options = _field_parts(field)
    options = dict(options)
    chip_prop = glyph = None
    if fkind == 'choice':
        # Typing a value outside the list is the last item of the
        # dropdown; the chip back to the list shows only while typed.
        base = options.get('custom') or prop
        custom = base + '_is_custom'
        if getattr(owner, custom, False):
            fkind, prop = 'text', base + '_custom'
            chip_prop, glyph = custom, 'text'
        else:
            fkind = 'enum'
            options['custom_toggle'] = custom
    elif fkind == 'locked':
        chip_prop, glyph = options.get('unlock'), 'lock'
        pick = options.get('pick')
        if options.get('list'):
            # A dropdown that only opens once the padlock does. Rows that
            # share one padlock name it and leave its chip to the first.
            fkind = 'enum'
            options['readonly'] = not getattr(owner, chip_prop, False)
        elif pick:
            # The value as a pick off a list: choosing one takes the
            # value over, so the list is open behind a closed padlock.
            fkind, prop = 'enum', pick
        else:
            fkind = 'distance'
            options['readonly'] = not getattr(owner, chip_prop, False)
            # A row can be open to typing behind a closed padlock.
            is_open = options.get('open')
            if options['readonly'] and is_open is not None:
                options['readonly'] = not is_open(owner)
    remove = options.get('remove')
    # A command about the value, at the row's end: fn(owner) ->
    # (operator, kwargs, icon, tip), or None while it has none.
    action = options.get('action')
    if action is not None:
        try:
            action = action(owner)
        except Exception:
            action = None
    # A file that has been set can be cleared again from its row.
    clear = fkind == 'file' and bool(getattr(owner, prop, ""))
    chip_room = ((CHIP + ARROW_GAP) * s
                 if (chip_prop or remove or clear or action) else 0.0)
    eye = options.get('eye')
    eye_room = (CHIP + ARROW_GAP) * s if eye else 0.0
    chip_room += eye_room
    rect = (x, top - row_h, row_w - chip_room, row_h)
    # The label column is measured on the full row, so a row that gives
    # up room to a chip still lines its value up with its neighbours.
    lw = 0.0 if options.get('full') else row_w * 0.42
    options['frac'] = lw / rect[2] if rect[2] > 0 else 0.0
    value_rect = (x + lw, rect[1] + 2 * s, rect[2] - lw, row_h - 4 * s)
    if fkind == 'bool':
        value = bool(getattr(owner, prop, False))
        value_rect = rect
    elif fkind == 'distance':
        if _value_edit.editing(_owner_key(owner, prop)):
            value = ""      # the edit paints itself over the field
        else:
            value = field_distance_text(
                context.scene.unit_settings,
                float(getattr(owner, prop, 0.0) or 0.0))
    elif fkind == 'text':
        if _value_edit.editing(_owner_key(owner, prop)):
            value = ""
        else:
            value = str(getattr(owner, prop, "") or "")
    elif fkind == 'number':
        if _value_edit.editing(_owner_key(owner, prop)):
            value = ""
        else:
            value = number_text(owner, prop)
    elif fkind in ('native', 'file'):
        value = _native_value(owner, prop)
    else:
        value = enum_label(owner, prop)
    if fkind != 'native' and is_mixed(owner, prop):
        options['mixed'] = True
        if fkind == 'bool':
            value = False
        elif not _value_edit.editing(_owner_key(owner, prop)):
            value = "Mixed"
    out = [('field_row', fkind, prop, label, owner, value, rect, value_rect,
            options)]
    chip = CHIP * s
    chip_rect = (x + row_w - chip, top - row_h + (row_h - chip) / 2.0,
                 chip, chip)
    if eye:
        # Outermost, so it stays put as the other chip comes and goes.
        out.append(('toggle_chip', owner, eye, chip_rect,
                    bool(getattr(owner, eye, True)), 'eye'))
        chip_rect = (chip_rect[0] - eye_room,) + chip_rect[1:]
    if chip_prop and options.get('chip', True):
        out.append(('toggle_chip', owner, chip_prop, chip_rect,
                    bool(getattr(owner, chip_prop, False)), glyph))
    elif remove:
        out.append(('op_chip', remove[0], remove[1], chip_rect, None, None))
    elif action:
        op_id, kwargs, icon, tip = action
        out.append(('op_chip', op_id, kwargs, chip_rect, icon, tip))
    elif clear:
        out.append(('clear_chip', owner, prop, chip_rect))
    return out


def _glyph_lock(shader, rect, locked, color):
    """A padlock: closed when the value follows its source, its shackle
    swung open when it has been taken over by hand."""
    import math
    x, y, w, h = rect
    bw, bh = w * 0.44, h * 0.30
    bx, by = x + (w - bw) / 2.0, y + h * 0.24
    draw_rect(shader, bx, by, bw, bh, color)
    r = bw * 0.34
    cx = bx + bw / 2.0 + (0.0 if locked else r * 1.1)
    cy = by + bh + h * 0.06
    pts = [(cx - r, by + bh)] + arc_points(cx, cy, r, math.pi, 0.0, 8)
    if locked:
        pts.append((cx + r, by + bh))
    draw_polyline(shader, pts, color)


def _can_run(op_id, cache):
    """Whether the operator's poll passes here and now. Asked once per
    operator per build; an operator that cannot be asked counts as
    runnable, so a mistake here never locks a command away."""
    if op_id not in cache:
        try:
            mod, name = op_id.split('.', 1)
            cache[op_id] = bool(getattr(getattr(bpy.ops, mod), name).poll())
        except Exception:
            cache[op_id] = True
    return cache[op_id]


def _clip(entries):
    for entry in entries or ():
        if entry[0] == 'styles_clip':
            return entry
    return None


def _paint_head(shader, font_id, s, mx, my, label, rect, add_rect,
                icon_rect=None, head_action=None):
    rx, ry, rw, rh = rect
    draw_text(semibold_font(), rx, ry + rh * 0.32, FONT * s,
              Theme.TEXT_HEADER, label.upper())
    # The rule stops short of the button rather than running under
    # it -- a line crossing a control reads as a mistake.
    left = min(r[0] for r in (add_rect, icon_rect) if r is not None) \
        if (add_rect or icon_rect) else None
    rule_w = rw if left is None else left - rx - PAD * s
    if icon_rect is not None and head_action:
        hot = point_in_rect(mx, my, icon_rect)
        paint_button(shader, icon_rect, hovered=hot)
        draw_icon(head_action[0], icon_rect,
                  Theme.GLYPH_HOVER if hot else Theme.GLYPH)
        shader.bind()
        if hot and len(head_action) > 2 and head_action[2]:
            note_tip(icon_rect, head_action[2])
    draw_rects(shader, [(rx, ry, max(rule_w, 0.0), 1 * s)],
               Theme.SEPARATOR)
    if add_rect is not None:
        hot = point_in_rect(mx, my, add_rect)
        paint_button(shader, add_rect, hovered=hot)
        ax, ay, aw, ah = add_rect
        # glyph_plus takes the FULL span, not a half -- half of it
        # renders as a blob rather than a plus.
        glyph_plus(shader,
                   ax + (NEW_BTN_PAD + PLUS_SPAN / 2.0) * s,
                   ay + ah / 2.0, PLUS_SPAN * s,
                   Theme.GLYPH_HOVER if hot else Theme.GLYPH)
        draw_text(font_id,
                  ax + (NEW_BTN_PAD + PLUS_SPAN + PLUS_GAP) * s,
                  ay + ah * 0.26, FONT * s,
                  Theme.TEXT_PRIMARY if hot else Theme.TEXT_NORMAL,
                  "NEW")


def paint(entries, mx, my):
    import gpu
    _note_rows(entries)
    s = scale()
    font_id = 0
    gpu.state.blend_set('ALPHA')
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    clear_tip()

    clip = _clip(entries)
    if clip is not None and clip[2] is not None:
        draw_rect(shader, *clip[2], Theme.SCROLLBAR_TRACK)
        draw_rect(shader, *clip[3], Theme.SCROLLBAR_THUMB)

    clipped = clip is not None
    prev = begin_clip(clip[1]) if clipped else None
    try:
        for entry in entries:
            kind = entry[0]
            if kind == 'section_row':
                # A header that folds: the library's category headers,
                # so the two panels fold the same way. Chevron on the
                # left pointing right when folded, down when open.
                label, rect, expanded = entry[1], entry[3], entry[4]
                rx, ry, rw, rh = rect
                hot = point_in_rect(mx, my, rect)
                if hot:
                    draw_rects(shader, [rect], Theme.ROW_HOVER_BG)
                glyph_chevron(shader, rx + 6 * s, ry + rh / 2.0, 7 * s,
                              not expanded,
                              Theme.GLYPH_HOVER if hot else Theme.GLYPH)
                summary = entry[6] if len(entry) > 6 else ""
                icon = entry[7] if len(entry) > 7 else None
                lx = rx + 16 * s
                # An icon is a name, or (name, folder) for one baked
                # outside this add-on.
                icon_name, icon_dir = (icon if isinstance(icon, tuple)
                                       else (icon, None))
                if icon_name and has_icon(icon_name, icon_dir):
                    # The group's own icon between chevron and name.
                    draw_icon(icon_name, (lx - 2 * s, ry, rh, rh),
                              Theme.GLYPH_HOVER if (expanded or hot)
                              else Theme.GLYPH, size=14, icon_dir=icon_dir)
                    shader.bind()
                    lx += rh
                label_w = rx + rw - 4 * s - lx
                bold = semibold_font()
                if summary:
                    label_w = min(text_width(bold, FONT * s, label),
                                  (rw - 20 * s) * 0.45)
                shown = fit_text(bold, FONT * s, label, label_w)
                draw_text(bold, lx, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_PRIMARY if (expanded or hot)
                          else Theme.TEXT_NORMAL, shown)
                if summary:
                    # What is set in the group, read without opening it.
                    sx = lx + label_w + 10 * s
                    shown_sum = fit_text(font_id, FONT * s, summary,
                                         rx + rw - 6 * s - sx)
                    draw_text(font_id, sx, ry + rh * 0.28, FONT * s,
                              Theme.TEXT_HEADER, shown_sum)
                    if hot:
                        note_tip_if_cut(rect, shown_sum, summary)
                elif hot:
                    note_tip_if_cut(rect, shown, label)
                draw_rects(shader, [(rx, ry, rw, 1 * s)], Theme.SEPARATOR)
            elif kind == 'label_row':
                # A caption inside a form: the small header style, so it
                # reads as a group name and not as a value.
                _, label, rect = entry
                rx, ry, rw, rh = rect
                draw_text(semibold_font(), rx + 8 * s, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_HEADER, label.upper())
            elif kind == 'value_row':
                # Read, not edited: the label where a field's is, the
                # value where a field's would be, with no well round it.
                _, label, text, rect = entry
                rx, ry, rw, rh = rect
                lw = rw * 0.42
                shown_label = fit_text(font_id, FONT * s, label, lw - 6 * s)
                shown = fit_text(font_id, FONT * s, text, rw - lw - 12 * s)
                if point_in_rect(mx, my, rect):
                    if shown != text:
                        note_tip_if_cut(rect, shown, text)
                    else:
                        note_tip_if_cut(rect, shown_label, label)
                draw_text(font_id, rx + 6 * s, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_NORMAL, shown_label)
                draw_text(font_id, rx + lw + 6 * s, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_PRIMARY, shown)
            elif kind == 'title_row':
                # The page's name, and what it is about (the level) dim
                # on the right, over a rule.
                _, (text, aside), rect = entry
                rx, ry, rw, rh = rect
                big = (FONT + 3) * s
                bold = semibold_font()
                aside_w = text_width(font_id, FONT * s, aside) if aside else 0.0
                shown = fit_text(bold, big, text, rw - aside_w - 16 * s)
                draw_text(bold, rx + 2 * s, ry + rh * 0.36, big,
                          Theme.TEXT_PRIMARY, shown)
                if aside:
                    shown_aside = fit_text(font_id, FONT * s, aside, rw * 0.5)
                    draw_text(font_id, rx + rw - text_width(font_id, FONT * s, shown_aside) - 2 * s,
                              ry + rh * 0.38, FONT * s, Theme.TEXT_HEADER, shown_aside)
                draw_rects(shader, [(rx, ry + 3 * s, rw, 1 * s)], Theme.SEPARATOR)
            elif kind == 'hint_row':
                _, text, rect = entry
                rx, ry, rw, rh = rect
                small = FONT * s
                shown = fit_text(font_id, small, text, rw - 12 * s)
                if point_in_rect(mx, my, rect):
                    note_tip_if_cut(rect, shown, text)
                draw_text(font_id, rx + 8 * s, ry + rh * 0.3, small,
                          Theme.TEXT_HEADER, shown)
            elif kind == 'note_row':
                _, text, rect = entry
                rx, ry, rw, rh = rect
                shown = fit_text(font_id, FONT * s, text, rw - 12 * s)
                if point_in_rect(mx, my, rect):
                    note_tip_if_cut(rect, shown, text)
                draw_text(font_id, rx + 8 * s, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_NORMAL, shown)
            elif kind == 'styles_head':
                _, label, rect, add_rect, h_pool, icon_rect = entry
                _paint_head(shader, font_id, s, mx, my, label, rect, add_rect,
                            icon_rect, h_pool.head_action if h_pool else None)
            elif kind == 'style_row':
                (_, _i, name, rect, is_active, gear_rect,
                 up_rect, down_rect, pool) = entry
                arrows = is_active and (up_rect is not None
                                        or down_rect is not None)
                arrow_room = (2 * ARROW + ARROW_GAP) * s if arrows else 0.0
                gear_room = gear_rect[2] if gear_rect is not None else 0.0
                hovered = point_in_rect(mx, my, rect)
                rx, ry, rw, rh = rect
                renaming = (_edit.editing(_i) and _edit_pool is not None
                            and _edit_pool.key == pool.key)
                if hovered and not renaming:
                    draw_rects(shader, [rect], Theme.ROW_HOVER_BG)
                if is_active:
                    draw_rects(shader, [(rx, ry + 2 * s, ACCENT_W * s,
                                         rh - 4 * s)], Theme.ACCENT_BG)
                text_x = rx + (ACCENT_W + 8) * s
                item = None
                if pool.row_dot is not None or pool.row_count is not None:
                    items = pool.items(bpy.context)
                    item = items[_i] if 0 <= _i < len(items) else None
                dot = None
                if item is not None and pool.row_dot is not None:
                    try:
                        dot = pool.row_dot(bpy.context, item)
                    except Exception:
                        dot = None
                if dot is not None:
                    d = DOT * s
                    draw_rect(shader, text_x, ry + (rh - d) / 2.0, d, d,
                              (dot[0], dot[1], dot[2], 1.0))
                    draw_rect_outline(shader, text_x, ry + (rh - d) / 2.0,
                                      d, d, Theme.BTN_BORDER)
                    text_x += d + 6 * s
                count_room = 0.0
                if (item is not None and pool.row_count is not None
                        and not renaming):
                    try:
                        count = pool.row_count(bpy.context, item)
                    except Exception:
                        count = None
                    if count is not None:
                        ctext = str(count)
                        cw = text_width(font_id, FONT * s, ctext)
                        count_room = cw + 8 * s
                        draw_text(font_id,
                                  rx + rw - gear_room - arrow_room - 6 * s - cw,
                                  ry + rh * 0.28, FONT * s,
                                  Theme.TEXT_PRIMARY if is_active
                                  else Theme.TEXT_HEADER, ctext)
                if renaming:
                    # The row becomes the field. A caret marks the end of
                    # the text so it reads as editable rather than
                    # selected -- the navigator's rename looks the same.
                    field_w = (rw - gear_room - arrow_room - 12 * s
                               - (text_x - rx))
                    box = (text_x - 3 * s, ry + 3 * s,
                           field_w + 6 * s, rh - 6 * s)
                    draw_rects(shader, [box], (0.0, 0.0, 0.0, 0.55))
                    paint_inline_edit(shader, font_id, box, FONT * s,
                                      _edit, pad=3 * s)
                    if field_suggest.active():
                        field_suggest.note_anchor(
                            rect, clip[1] if clipped else None)
                    shown = ""
                else:
                    shown = fit_text(font_id, FONT * s, name,
                                     rx + rw - gear_room - arrow_room
                                     - count_room - 8 * s - text_x)
                    if hovered:
                        note_tip_if_cut(rect, shown, name)
                draw_text(font_id, text_x, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_PRIMARY if (is_active or renaming)
                          else Theme.TEXT_NORMAL, shown)
                if gear_rect is not None and not renaming:
                    g_hot = point_in_rect(mx, my, gear_rect)
                    if _armed_delete == (pool.key, _i):
                        danger = Theme.ACTION_DANGER_BG
                        paint_button(shader, gear_rect, hovered=g_hot,
                                     bg=danger,
                                     hover_bg=danger[:3] + (0.95,))
                        draw_centered_text(font_id, gear_rect, FONT * s,
                                           Theme.TEXT_PRIMARY, CONFIRM_TEXT)
                    else:
                        if g_hot:
                            paint_button(shader, gear_rect, hovered=True)
                        glyph_delete(shader, gear_rect,
                                     Theme.GLYPH_HOVER if g_hot
                                     else Theme.GLYPH)
                for a_rect, up in ((up_rect, True), (down_rect, False)):
                    if a_rect is None:
                        continue
                    a_hot = point_in_rect(mx, my, a_rect)
                    if a_hot:
                        paint_button(shader, a_rect, hovered=True)
                    ax, ay, aw, ah = a_rect
                    glyph_caret(shader, ax + aw / 2.0, ay + ah / 2.0,
                                7 * s, up,
                                Theme.GLYPH_HOVER if a_hot else Theme.GLYPH)
            elif kind == 'field_row':
                (_, fkind, prop, label, owner, value, rect, value_rect,
                 options) = entry
                readonly = options.get('readonly', False)
                hot = point_in_rect(mx, my, value_rect) and not readonly
                frac = options.get('frac', 0.42)
                if fkind == 'bool':
                    paint_check(shader, font_id, rect, FONT * s,
                                label + ("  (Mixed)" if options.get('mixed')
                                         else ""),
                                bool(value), point_in_rect(mx, my, rect))
                elif fkind in TYPED_KINDS:
                    editing = _value_edit.editing(_owner_key(owner, prop))
                    paint_field(shader, font_id, rect, FONT * s, label,
                                str(value), hot, label_frac=frac,
                                caret=False,
                                enabled=(not readonly
                                         or options.get('plain', False)))
                    if editing:
                        # A dark well with the accent round it, so the
                        # accent is free to mean "selected" inside it.
                        draw_rect(shader, *value_rect, (0.0, 0.0, 0.0, 0.55))
                        draw_rect_outline(shader, *value_rect,
                                          Theme.ACCENT_BG)
                        paint_inline_edit(shader, font_id, value_rect,
                                          FONT * s, _value_edit, pad=6 * s)
                        if field_suggest.active():
                            field_suggest.note_anchor(
                                rect, clip[1] if clipped else None)
                elif fkind == 'enum' and options.get('swatch'):
                    # The pick's picture in the button, before its name.
                    try:
                        tex = options['swatch'](owner)
                    except Exception:
                        tex = None
                    vx, vy, vw, vh = value_rect
                    inset = (vh + 2 * s) if tex is not None else 0.0
                    paint_field(shader, font_id, rect, FONT * s, label,
                                str(value), hot, label_frac=frac,
                                text_inset=inset)
                    if tex is not None:
                        from . import thumb_picker
                        side = vh - 8 * s
                        thumb_picker.draw_texture(
                            tex, (vx + 5 * s, vy + 4 * s, side, side))
                        shader.bind()
                elif fkind == 'enum' and options.get('color'):
                    # A flat colour chip before the pick's name -- what
                    # it is drawn in (a cabinet style's colour).
                    try:
                        rgb = options['color'](owner)
                    except Exception:
                        rgb = None
                    vx, vy, vw, vh = value_rect
                    side = vh - 8 * s
                    inset = (side + 6 * s) if rgb is not None else 0.0
                    paint_field(shader, font_id, rect, FONT * s, label,
                                str(value), hot, label_frac=frac,
                                text_inset=inset)
                    if rgb is not None:
                        draw_rect(shader, vx + 5 * s, vy + 4 * s, side, side,
                                  (rgb[0], rgb[1], rgb[2], 1.0))
                        draw_rect_outline(shader, vx + 5 * s, vy + 4 * s,
                                          side, side, Theme.BTN_BORDER)
                elif fkind == 'file':
                    paint_field(shader, font_id, rect, FONT * s, label,
                                str(value), hot, label_frac=frac,
                                caret=False)
                elif fkind == 'native':
                    paint_field(shader, font_id, rect, FONT * s, label,
                                str(value), hot, label_frac=frac,
                                caret=False)
                    color = getattr(owner, prop, None)
                    if (not isinstance(color, str) and color is not None
                            and hasattr(color, '__len__')
                            and len(color) >= 3):
                        vx, vy, vw, vh = value_rect
                        draw_rect(shader, vx + 3 * s, vy + 3 * s,
                                  vw - 6 * s, vh - 6 * s,
                                  (color[0], color[1], color[2], 1.0))
                elif fkind == 'thumb':
                    # The current pick's picture rides in the button,
                    # in front of its name.
                    from . import thumb_picker
                    thumb_fn = options.get('thumb')
                    png = None
                    if thumb_fn is not None:
                        try:
                            png = thumb_fn(getattr(owner, prop, ''))
                        except Exception:
                            png = None
                    tex = thumb_picker.texture(png) if png else None
                    vx, vy, vw, vh = value_rect
                    inset = (vh + 4 * s) if tex is not None else 0.0
                    paint_field(shader, font_id, rect, FONT * s, label,
                                str(value), hot, label_frac=frac,
                                text_inset=inset)
                    if tex is not None:
                        gpu.state.blend_set('ALPHA')
                        thumb_picker.draw_texture(
                            tex, (vx + 2 * s, vy + 1 * s, vh - 2 * s, vh - 2 * s))
                        shader.bind()
                else:
                    paint_field(shader, font_id, rect, FONT * s, label,
                                str(value), hot, label_frac=frac,
                                caret=not readonly, enabled=not readonly)
                # More about the value than its name fits, on hover.
                if options.get('tip') and point_in_rect(mx, my, rect):
                    try:
                        tip = options['tip'](owner)
                    except Exception:
                        tip = None
                    if tip:
                        note_tip(rect, tip)
            elif kind == 'toggle_chip':
                _, _owner, _prop, rect, on, glyph = entry
                c_hot = point_in_rect(mx, my, rect)
                paint_button(shader, rect, hovered=c_hot,
                             active=on and glyph == 'text')
                color = Theme.GLYPH_HOVER if (c_hot or on) else Theme.GLYPH
                if glyph == 'lock':
                    if not draw_icon('unlock' if on else 'lock', rect,
                                     color):
                        _glyph_lock(shader, rect, not on, color)
                elif glyph == 'eye':
                    draw_icon('eye' if on else 'eye_off', rect, color)
                    shader.bind()
                    if c_hot:
                        note_tip(rect, "On the Style Section page"
                                 if on else
                                 "Hidden from the Style Section page")
                else:
                    glyph_rename(shader, rect, color)
            elif kind == 'clear_chip':
                rect = entry[3]
                c_hot = point_in_rect(mx, my, rect)
                if c_hot:
                    paint_button(shader, rect, hovered=True)
                glyph_delete(shader, rect,
                             Theme.GLYPH_HOVER if c_hot else Theme.GLYPH)
            elif kind == 'op_chip':
                _, _op, _kwargs, rect, icon, tip = entry
                c_hot = point_in_rect(mx, my, rect)
                color = Theme.GLYPH_HOVER if c_hot else Theme.GLYPH
                if icon:
                    paint_button(shader, rect, hovered=c_hot)
                    draw_icon(icon, rect, color)
                    shader.bind()
                    if c_hot and tip:
                        note_tip(rect, tip)
                else:
                    if c_hot:
                        paint_button(shader, rect, hovered=True)
                    glyph_delete(shader, rect, color)
            elif kind == 'pick_btn':
                _, label, _fn, rect = entry[:4]
                icon = entry[4] if len(entry) > 4 else None
                hovered = point_in_rect(mx, my, rect)
                paint_button(shader, rect, hovered=hovered)
                _paint_button_label(shader, font_id, s, rect, label, icon,
                                    Theme.TEXT_PRIMARY if hovered
                                    else Theme.TEXT_NORMAL)
            elif kind == 'icon_btn':
                _, label, _op, _kw, rect, enabled, icon = entry
                hovered = point_in_rect(mx, my, rect)
                paint_button(shader, rect, hovered=enabled and hovered)
                color = (Theme.TEXT_DIM if not enabled
                         else Theme.GLYPH_HOVER if hovered else Theme.GLYPH)
                if has_icon(icon):
                    draw_icon(icon, rect, color)
                    shader.bind()
                else:
                    # Not baked yet: the start of its name, so the
                    # button still says what it is.
                    draw_centered_text(font_id, rect, FONT * s * 0.85, color,
                                       label[:2])
                if hovered:
                    note_tip(rect, label)
            elif kind == 'list_row':
                _paint_list_row(shader, font_id, s, mx, my, entry)
            elif kind == 'action_btn':
                _, label, _op, _prop, _val, rect, enabled = entry[:7]
                icon = entry[7] if len(entry) > 7 else None
                hovered = enabled and point_in_rect(mx, my, rect)
                if _op in QUIET_OPS and not hovered:
                    draw_centered_text(font_id, rect, FONT * s,
                                       Theme.TEXT_DIM if not enabled else Theme.TEXT_HEADER, label)
                    continue
                paint_button(shader, rect, hovered=hovered)
                # A label longer than its button is cut short; the tip
                # shows it whole.
                shown = _paint_button_label(
                    shader, font_id, s, rect, label, icon,
                    Theme.TEXT_DIM if not enabled
                    else Theme.TEXT_PRIMARY if hovered
                    else Theme.TEXT_NORMAL)
                if hovered:
                    note_tip_if_cut(rect, shown, label)
            elif kind == 'form_row':
                _, label, _method, rect = entry
                hovered = point_in_rect(mx, my, rect)
                if hovered:
                    draw_rects(shader, [rect], Theme.ROW_HOVER_BG)
                rx, ry, rw, rh = rect
                shown = fit_text(font_id, FONT * s, label, rw - 30 * s)
                if hovered:
                    note_tip_if_cut(rect, shown, label)
                draw_text(font_id, rx + 8 * s, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_NORMAL, shown)
                # Chevron pointing right: this opens something.
                glyph_chevron(shader, rx + rw - 12 * s, ry + rh / 2.0,
                              7 * s, True, Theme.GLYPH)
            elif kind == 'check_row':
                (label, checked, _op, _kwargs), rect = entry[1], entry[2]
                try:
                    on = bool(checked(bpy.context))
                except Exception:
                    on = False
                paint_check(shader, font_id, rect, FONT * s, label, on,
                            point_in_rect(mx, my, rect))
            elif kind == 'back_row':
                _, title, rect = entry
                if isinstance(title, tuple):
                    title = title[0]
                hovered = point_in_rect(mx, my, rect)
                paint_button(shader, rect, hovered=hovered)
                rx, ry, rw, rh = rect
                glyph_chevron(shader, rx + 10 * s, ry + rh / 2.0, 7 * s,
                              True, Theme.GLYPH_HOVER if hovered
                              else Theme.GLYPH, left=True)
                draw_text(font_id, rx + 20 * s, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_PRIMARY,
                          fit_text(font_id, FONT * s, "Back  |  " + title,
                                   rw - 26 * s))
            elif kind == 'tile_cell':
                _paint_tile(shader, font_id, s, mx, my, entry)
            elif kind == 'tile_new':
                _paint_new_tile(shader, font_id, s, mx, my, entry)
            elif kind == 'picture_tile':
                cell, rect = entry[1], entry[2]
                try:
                    parts, w, h = cell['picture'](bpy.context)
                except Exception:
                    parts, w, h = [], 0.0, 0.0
                _paint_picture(shader, font_id, s, mx, my, rect, parts, w, h,
                               cell.get('name', ""),
                               caption=cell.get('label'))
            elif kind == 'card':
                _paint_card(shader, font_id, s, entry)
            elif kind == 'canvas':
                try:
                    entry[1]['paint'](shader, font_id, entry[2], mx, my, s)
                except Exception as ex:
                    print('Home Builder: picture failed: %s' % ex)
                # The picture may have drawn with shaders of its own.
                gpu.state.blend_set('ALPHA')
                shader.bind()
            elif kind == 'choice_caption':
                rx, ry, rw, rh = entry[2]
                draw_text(font_id, rx + 2 * s, ry + rh * 0.28, FONT * s,
                          Theme.TEXT_HEADER, fit_text(font_id, FONT * s, entry[1], rw))
            elif kind == 'choice_btn':
                rect, active = entry[5], entry[6]
                hovered = point_in_rect(mx, my, rect)
                paint_button(shader, rect, hovered=hovered, active=active)
                draw_centered_text(font_id, rect, FONT * s,
                                   Theme.TEXT_PRIMARY if (active or hovered) else Theme.TEXT_NORMAL,
                                   fit_text(font_id, FONT * s, entry[4], rect[2] - 6 * s))
        _paint_row_drag(shader, s, entries)
    finally:
        if clipped:
            end_clip(prev)
    # On top of every row and outside the clip, so a tip on the panel's
    # edge row is not cut off with it.
    paint_tip(shader, font_id, FONT * s)
    gpu.state.blend_set('NONE')


class _ListRename:
    """A 'list_row' being renamed: its key, and what takes the name."""

    def __init__(self, key, apply):
        self.key = key
        self.apply = apply


def _paint_list_row(shader, font_id, s, mx, my, entry):
    _, spec, rect, icons, remove_rect, right = entry
    key = ('list', spec.get('key'))
    rx, ry, rw, rh = rect
    hovered = point_in_rect(mx, my, rect)
    renaming = (isinstance(_edit_pool, _ListRename) and _edit.editing(key))
    active = spec.get('active', False)
    if hovered and not renaming and spec.get('click') is not None:
        draw_rects(shader, [rect], Theme.ROW_HOVER_BG)
    if active:
        draw_rects(shader, [(rx, ry + 2 * s, ACCENT_W * s, rh - 4 * s)],
                   Theme.ACCENT_BG)
    text_x = rx + (ACCENT_W + 8) * s
    if spec.get('height'):
        # A picture square takes the left of the row, the text after it;
        # the row is reserved for it whether or not it has arrived yet.
        side = rh - 4 * s
        if spec.get('thumb'):
            import gpu
            from . import thumb_picker
            tex = thumb_picker.texture(spec['thumb'])
            if tex is not None:
                gpu.state.blend_set('ALPHA')
                thumb_picker.draw_texture(
                    tex, (text_x - 4 * s, ry + 2 * s, side, side))
                shader.bind()
        text_x += side + 4 * s
    limit = right - 6 * s
    if renaming:
        box = (text_x - 3 * s, ry + 3 * s,
               max(limit - text_x, 20 * s) + 6 * s, rh - 6 * s)
        draw_rects(shader, [box], (0.0, 0.0, 0.0, 0.55))
        paint_inline_edit(shader, font_id, box, FONT * s, _edit, pad=3 * s)
        return
    summary = spec.get('summary') or ""
    if summary:
        sw = text_width(font_id, FONT * s, summary)
        if limit - sw - text_x > 40 * s:
            draw_text(font_id, limit - sw, ry + rh * 0.28, FONT * s,
                      Theme.TEXT_DIM, summary)
            limit -= sw + 8 * s
    text = spec.get('text', "")
    shown = fit_text(font_id, FONT * s, text, limit - text_x)
    if hovered:
        note_tip_if_cut(rect, shown, text)
    draw_text(font_id, text_x, ry + rh * 0.28, FONT * s,
              Theme.TEXT_PRIMARY if active
              else Theme.TEXT_DIM if spec.get('dim') else Theme.TEXT_NORMAL,
              shown)
    for irect, tip, _op, _kw, icon, enabled in icons:
        hot = enabled and point_in_rect(mx, my, irect)
        if hot:
            paint_button(shader, irect, hovered=True)
        color = (Theme.TEXT_DIM if not enabled
                 else Theme.GLYPH_HOVER if hot else Theme.GLYPH)
        name, folder = icon if isinstance(icon, tuple) else (icon, None)
        drawn = False
        if name and has_icon(name, folder):
            drawn = draw_icon(name, irect, color, icon_dir=folder)
            shader.bind()
        if not drawn:
            draw_centered_text(font_id, irect, FONT * s * 0.85, color,
                               tip[:2])
        if point_in_rect(mx, my, irect):
            note_tip(irect, tip)
    if remove_rect is not None:
        hot = point_in_rect(mx, my, remove_rect)
        if _armed_delete == key:
            danger = Theme.ACTION_DANGER_BG
            paint_button(shader, remove_rect, hovered=hot, bg=danger,
                         hover_bg=danger[:3] + (0.95,))
            draw_centered_text(font_id, remove_rect, FONT * s,
                               Theme.TEXT_PRIMARY, CONFIRM_TEXT)
        else:
            if hot:
                paint_button(shader, remove_rect, hovered=True)
                note_tip(remove_rect, spec.get('remove_tip', "Remove"))
            glyph_delete(shader, remove_rect,
                         Theme.GLYPH_HOVER if hot else Theme.GLYPH)


def _list_row_hit(context, mx, my, entry, armed):
    """A press on a 'list_row'. True = consumed."""
    global _edit_pool, _armed_delete, _last_list_click
    _, spec, rect, icons, remove_rect, _right = entry
    key = ('list', spec.get('key'))
    if remove_rect is not None and point_in_rect(mx, my, remove_rect):
        op_id, kwargs = spec['remove']
        if armed == key or not spec.get('confirm', True):
            _run_on_release(op_id, kwargs or {})
        else:
            _armed_delete = key
        _tag()
        return True
    for irect, _tip, op_id, kwargs, _icon, enabled in icons:
        if point_in_rect(mx, my, irect):
            if enabled:
                _run_on_release(op_id, kwargs)
            _tag()
            return True
    if not point_in_rect(mx, my, rect):
        return False
    import time
    now = time.monotonic()
    last, _last_list_click = _last_list_click, (key, now)
    try:
        window = context.preferences.inputs.mouse_double_click_time / 1000.0
    except AttributeError:
        window = 0.35
    rename = spec.get('rename')
    if (rename is not None and last is not None and last[0] == key
            and now - last[1] <= window):
        _last_list_click = None
        _edit_pool = _ListRename(key, rename)
        _edit.begin(key, str(spec.get('name', spec.get('text', "")) or ""))
        bpy.ops.home_builder.style_rename('INVOKE_DEFAULT')
    else:
        click = spec.get('click')
        try:
            if callable(click):
                click()
            elif click:
                _run(click[0], **dict(click[1] or {}))
        except Exception as ex:
            print('Home Builder: list row %s failed: %s'
                  % (spec.get('key'), ex))
    _tag()
    return True


def _tile_buttons(context, entry, s):
    """The clickable parts of a style tile's top strip, as (key, tip,
    operator, kwargs, rect): the spec's checkbox at the left, its icons
    at the right. Icons show on the pick and under the pointer; the
    painter and the hit test both read this, so they cannot drift."""
    _, _i, _name, rect, _is_active, pool, tiles, item = entry
    rx, ry, rw, rh = rect
    bar_y = ry + rh - TILE_BAR_H * s
    out = []
    check = tiles.get('check')
    if check is not None:
        box = 14 * s
        # check = (operator, kwargs, checked(context, item),
        #          tip(context, item))
        out.append(('check', check[3](context, item), check[0], check[1],
                    (rx + 4 * s, bar_y + (TILE_BAR_H * s - box) / 2.0,
                     box, box)))
    icons = [ic for ic in tiles.get('icons', ())
             if len(ic) < 5 or ic[4](context, item)]
    size = TILE_ICON * s
    x = rx + rw - 3 * s - size
    for key, tip, op, kwargs, *_when in reversed(icons):
        out.append((key, tip, op, kwargs,
                    (x, bar_y + (TILE_BAR_H * s - size) / 2.0, size, size)))
        x -= size + 1 * s
    return out


def _glyph_add(shader, rect, color):
    x, y, w, h = rect
    glyph_plus(shader, x + w / 2.0, y + h / 2.0, min(w, h) * 0.55, color)


def _glyph_remove(shader, rect, color):
    x, y, w, h = rect
    size = min(w, h) * 0.55
    t = max(1.0, size * 0.14)
    draw_rect(shader, x + (w - size) / 2.0, y + (h - t) / 2.0, size, t,
              color)


_TILE_GLYPHS = {'edit': glyph_pencil, 'paint': glyph_brush,
                'duplicate': glyph_duplicate, 'delete': glyph_delete,
                'add': _glyph_add, 'remove': _glyph_remove}


def _paint_new_tile(shader, font_id, s, mx, my, entry):
    """The tile after the last style: a plus, and what it makes."""
    _, (label, _op, _kwargs), rect = entry
    hovered = point_in_rect(mx, my, rect)
    rx, ry, rw, rh = rect
    if hovered:
        paint_button(shader, rect, hovered=True)
    else:
        draw_rect_outline(shader, rx, ry, rw, rh, Theme.PANEL_BORDER)
    color = Theme.GLYPH_HOVER if hovered else Theme.GLYPH
    glyph_plus(shader, rx + rw / 2.0, ry + rh / 2.0 + 6 * s, 16 * s, color)
    tw = text_width(font_id, FONT * s, label)
    draw_text(font_id, rx + (rw - tw) / 2.0, ry + rh / 2.0 - 18 * s,
              FONT * s, Theme.TEXT_PRIMARY if hovered else Theme.TEXT_NORMAL,
              label)


def _paint_tile(shader, font_id, s, mx, my, entry):
    """One tile of a sub-page's grid: the item drawn by the spec's
    picture callable, the pick outlined, and a bar across the top where
    the spec says it is in use. A spec with a checkbox or icons puts
    them on a strip across the tile's top instead."""
    _, _i, name, rect, is_active, _pool, tiles, item = entry
    if tiles.get('check') is not None or tiles.get('icons'):
        _paint_style_tile(shader, font_id, s, mx, my, entry)
        return
    in_use = tiles.get('in_use')
    try:
        used = bool(in_use(bpy.context, item)) if in_use else False
    except Exception:
        used = False
    try:
        parts, w, h = tiles['picture'](bpy.context, item)
    except Exception:
        parts, w, h = [], 0.0, 0.0
    count = None
    if tiles.get('count') is not None:
        try:
            count = tiles['count'](bpy.context, item)
        except Exception:
            count = None
    _paint_picture(shader, font_id, s, mx, my, rect, parts, w, h, name,
                   active=is_active, used=used, count=count)


def _paint_style_tile(shader, font_id, s, mx, my, entry):
    """A style tile: its picture and name, and across the top the
    checkbox (with the use count beside it) and the icons."""
    _, _i, name, rect, is_active, _pool, tiles, item = entry
    context = bpy.context
    try:
        parts, w, h = tiles['picture'](context, item)
    except Exception:
        parts, w, h = [], 0.0, 0.0
    _paint_picture(shader, font_id, s, mx, my, rect, parts, w, h, name,
                   active=is_active, top=TILE_BAR_H * s)
    hovered = point_in_rect(mx, my, rect)
    count_x = rect[0] + 5 * s
    for key, tip, _op, _kwargs, brect in _tile_buttons(context, entry, s):
        hot = point_in_rect(mx, my, brect)
        if key == 'check':
            try:
                on = bool(tiles['check'][2](context, item))
            except Exception:
                on = False
            paint_button(shader, brect, hovered=hot, active=on,
                         border=Theme.BTN_BORDER)
            if on:
                glyph_check(shader, brect, Theme.GLYPH_HOVER)
            if hot and tip:
                note_tip(brect, tip)
            count_x = brect[0] + brect[2] + 5 * s
            continue
        if not (hovered or is_active):
            continue
        if hot:
            paint_button(shader, brect, hovered=True)
            note_tip(brect, tip)
        _TILE_GLYPHS[key](shader, brect,
                          Theme.GLYPH_HOVER if hot else Theme.GLYPH)
    if tiles.get('count') is not None:
        try:
            count = tiles['count'](context, item)
        except Exception:
            count = None
        if count:
            draw_text(font_id, count_x, rect[1] + rect[3] - 14 * s,
                      FONT * s, Theme.TEXT_HEADER, str(count))


def _paint_card(shader, font_id, s, entry):
    """The selected item summed up: a swatch, its name, and a line or
    two of what it is -- the answer to "what is this" before any field
    is read."""
    _, pool, rect = entry
    item = pool.active(bpy.context)
    if item is None:
        return
    try:
        info = pool.summary(bpy.context, item) or {}
    except Exception:
        info = {}
    rx, ry, rw, rh = rect
    draw_rect(shader, rx, ry, rw, rh, Theme.BTN_BG)
    draw_rect_outline(shader, rx, ry, rw, rh, Theme.PANEL_BORDER)
    pad = 8 * s
    sw = rh - 2 * pad
    swatch = info.get('swatch')
    text_x = rx + pad
    if swatch is not None:
        draw_rect(shader, rx + pad, ry + pad, sw, sw,
                  (swatch[0], swatch[1], swatch[2], 1.0))
        draw_rect_outline(shader, rx + pad, ry + pad, sw, sw,
                          Theme.BTN_BORDER)
        text_x += sw + pad
    avail = rx + rw - pad - text_x
    lines = [str(line) for line in (info.get('lines') or ()) if line]
    line_h = (rh - 2 * pad) / 3.0
    y = ry + rh - pad - line_h * 0.8
    title = str(info.get('title') or pool.text(item))
    draw_text(font_id, text_x, y, (FONT + 1) * s, Theme.TEXT_PRIMARY,
              fit_text(font_id, (FONT + 1) * s, title, avail))
    for k, line in enumerate(lines[:2]):
        y -= line_h
        shown = fit_text(font_id, FONT * s, line, avail)
        draw_text(font_id, text_x, y, FONT * s,
                  Theme.TEXT_NORMAL if k == 0 else Theme.TEXT_HEADER, shown)


def _door_picture_batches(shader, pic):
    """GPU batches for a door_builder.door_picture, made once and kept
    on the picture: shaded faces (glass tinted) and the edges."""
    batches = pic.get('_gpu')
    if batches is None:
        import gpu
        from gpu_extras.batch import batch_for_shader
        tri_shader = gpu.shader.from_builtin('SMOOTH_COLOR')
        cols = []
        for shade, slot in zip(pic['shade'], pic['slot']):
            if slot == 3 or (slot == 2 and pic.get('glass')):
                c = (0.30 + 0.20 * shade, 0.45 + 0.22 * shade,
                     0.62 + 0.25 * shade, 0.9)
            else:
                v = 0.30 + 0.50 * shade
                c = (v, v, v, 1.0)
            cols.extend((c, c, c))
        tris = batch_for_shader(tri_shader, 'TRIS',
                                {'pos': pic['tris'], 'color': cols})
        pts = [p for e in pic['edges'] for p in e]
        lines = (batch_for_shader(shader, 'LINES', {'pos': pts})
                 if pts else None)
        batches = pic['_gpu'] = (tri_shader, tris, lines)
    return batches


def _paint_door_picture(shader, pic, ox, oz, k):
    """A door picture at (ox, oz), k pixels to the metre."""
    import gpu
    if not pic.get('tris'):
        return
    tri_shader, tris, lines = _door_picture_batches(shader, pic)
    with gpu.matrix.push_pop():
        gpu.matrix.translate((ox, oz))
        gpu.matrix.scale((k, k))
        tris.draw(tri_shader)
        shader.bind()
        if lines is not None:
            shader.uniform_float("color", (0.0, 0.0, 0.0, 0.55))
            lines.draw(shader)


def _paint_picture(shader, font_id, s, mx, my, rect, parts, w, h, name,
                   caption=None, active=False, used=False, count=None,
                   top=0.0):
    """A picture tile: part rects (the item's own units, x across and z
    up) -- or a door_builder.door_picture dict -- fitted into the tile,
    the name under them, an optional caption over them, the pick
    outlined and a bar across the top when in use."""
    rx, ry, rw, rh = rect
    hovered = point_in_rect(mx, my, rect)
    paint_button(shader, rect, hovered=hovered)
    if active:
        draw_rect_outline(shader, rx, ry, rw, rh, Theme.ACCENT_BG)
        draw_rect_outline(shader, rx + 1 * s, ry + 1 * s, rw - 2 * s,
                          rh - 2 * s, Theme.ACCENT_BG)
    if used:
        draw_rect(shader, rx + 3 * s, ry + rh - 4 * s, rw - 6 * s, 2 * s,
                  Theme.ACCENT_BG)
    name_h = TILE_NAME_H * s
    cap_h = TILE_NAME_H * s if caption else 0.0
    pad = 6 * s
    box = (rx + pad, ry + name_h + 2 * s, rw - 2 * pad,
           rh - name_h - cap_h - pad - 4 * s - top)
    if caption:
        draw_text(font_id, rx + pad, ry + rh - cap_h - 1 * s, FONT * s,
                  Theme.TEXT_HEADER,
                  fit_text(font_id, FONT * s, caption, rw - 2 * pad))
    if count:
        # How many use it, in the corner, where it does not cover the
        # picture.
        draw_text(font_id, rx + 5 * s, ry + rh - 14 * s, FONT * s,
                  Theme.TEXT_PRIMARY if active else Theme.TEXT_HEADER,
                  str(count))
    if parts and w > 0 and h > 0:
        k = min(box[2] / w, box[3] / h)
        ox = box[0] + (box[2] - w * k) / 2.0
        oz = box[1] + (box[3] - h * k) / 2.0
        line = Theme.GLYPH_HOVER if (hovered or active) else Theme.GLYPH
        if isinstance(parts, dict):
            _paint_door_picture(shader, parts, ox, oz, k)
            parts = ()
        for x0, x1, z0, z1, key in parts:
            px, py = ox + x0 * k, oz + z0 * k
            pw, ph = (x1 - x0) * k, (z1 - z0) * k
            if key == 'glass':
                draw_rect(shader, px, py, pw, ph, (0.55, 0.75, 0.95, 0.35))
            elif key == 'panel':
                draw_rect(shader, px, py, pw, ph, (1.0, 1.0, 1.0, 0.06))
            draw_rect_outline(shader, px, py, pw, ph, line)
    shown = fit_text(font_id, FONT * s, name, rw - 8 * s)
    if hovered:
        note_tip_if_cut(rect, shown, name)
    tw = text_width(font_id, FONT * s, shown)
    draw_text(font_id, rx + (rw - tw) / 2.0, ry + 4 * s, FONT * s,
              Theme.TEXT_PRIMARY if active else Theme.TEXT_NORMAL, shown)


def _run(op_id, **kwargs):
    # A button always opens its command's dialog; only a pick list's
    # entries need to ask for it.
    kwargs.pop('INVOKE', None)
    mod, name = op_id.split('.', 1)
    try:
        getattr(getattr(bpy.ops, mod), name)('INVOKE_DEFAULT', **kwargs)
    except Exception as ex:
        print('Home Builder: %s failed: %s' % (op_id, ex))


# ---- Row drag-reorder -------------------------------------------------------
# A pool with a reorder_op lets its rows be picked up: a press on a row
# holds it, moving past a few pixels turns the press into a drag, and the
# release drops the row where the line shows -- rows only move within
# their own list. A release where it was pressed is the ordinary click.
# The rows' places are read off what was painted last, so the line keeps
# up with the page as it redraws -- per list, as the inspector and the
# other pages paint through here too.

ROW_DRAG_THRESHOLD = 5      # unscaled px of travel before a press drags
ROW_REORDER = True          # for hosted pages: this panel drags rows

_painted_rows = {}          # pool key -> [(index, rect)] as last painted
_row_drag = None            # the row held: see _start_row_drag


def _start_row_drag(pool, index, my, rename):
    global _row_drag
    _row_drag = {'pool': pool, 'index': index, 'press_y': my,
                 'rename': rename, 'active': False,
                 'to': index, 'line': None}
    try:
        bpy.ops.home_builder.options_row_drag('INVOKE_DEFAULT')
    except Exception as ex:
        _row_drag = None
        print('Home Builder: could not start a row drag: %s' % ex)
        return False
    return True


def _note_rows(entries):
    """Remember where each list's rows were painted."""
    rows = {}
    for e in entries:
        if e[0] == 'style_row':
            rows.setdefault(e[8].key, []).append((e[1], e[3]))
    _painted_rows.update(rows)


def _pool_rows(key):
    """(index, rect) of every painted row of the pool ``key``, top down."""
    return _painted_rows.get(key, [])


def row_drop(rows, src, my):
    """Where a row ``src`` held at height ``my`` lands among ``rows``
    ((index, rect), top down): (its new index, the line's y), or
    (src, None) with nowhere else to go. The drop goes above the first
    other row whose middle is below the cursor, else below the last."""
    others = [(i, r) for i, r in rows if i != src]
    if not others:
        return src, None
    for i, r in others:
        if my > r[1] + r[3] / 2.0:
            return (i if i < src else i - 1), r[1] + r[3]
    i, r = others[-1]
    return (i + 1 if i < src else i), r[1]


def _paint_row_drag(shader, s, entries):
    d = _row_drag
    if d is None or not d['active']:
        return
    key = d['pool'].key
    for e in entries:
        if e[0] == 'style_row' and e[8].key == key and e[1] == d['index']:
            draw_rects(shader, [e[3]], (0.0, 0.0, 0.0, 0.35))
            if d['line'] is not None:
                rx, _ry, rw, _rh = e[3]
                draw_rects(shader, [(rx, d['line'] - 1 * s, rw, 2 * s)],
                           Theme.ACCENT_BG)
            break


class home_builder_OT_options_row_drag(bpy.types.Operator):
    """Drag a row to change its place in the list. A modal only from the
    press to the release"""
    bl_idname = "home_builder.options_row_drag"
    bl_label = "Move Row"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        if _row_drag is None:
            return {'CANCELLED'}
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _end(self):
        global _row_drag
        _row_drag = None
        _tag()

    def modal(self, context, event):
        global _edit_pool
        d = _row_drag
        if d is None:
            return {'CANCELLED'}
        my = event.mouse_region_y
        if event.type == 'MOUSEMOVE':
            if not d['active'] and abs(my - d['press_y']) \
                    >= ROW_DRAG_THRESHOLD * scale():
                d['active'] = True
                if d['rename']:
                    # Picked up, not renamed: it is the row being moved.
                    d['pool'].set_active(context, d['index'])
            if d['active']:
                d['to'], d['line'] = row_drop(
                    _pool_rows(d['pool'].key), d['index'], my)
            _tag()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            pool, index = d['pool'], d['index']
            if d['active']:
                if d['to'] != index:
                    _run(pool.reorder_op, from_index=index,
                         to_index=d['to'])
            elif d['rename']:
                item = pool.active(context)
                if item is not None:
                    _edit_pool = pool
                    _edit.begin(index, str(getattr(item, pool.rename_prop,
                                                   "") or ""))
                    self._end()
                    bpy.ops.home_builder.style_rename('INVOKE_DEFAULT')
                    return {'FINISHED'}
            self._end()
            return {'FINISHED'}
        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            self._end()
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}


_pending_action = None  # (operator, kwargs) waiting for the release


def _run_on_release(op_id, kwargs):
    """Run a command button's operator once the click is released. A
    press runs the hit, and an operator that asks first (a confirm, a
    dialog) would otherwise open under a button still held down -- the
    release then lands on it and answers for the user."""
    global _pending_action
    _pending_action = (op_id, dict(kwargs))
    try:
        bpy.ops.home_builder.options_run_action('INVOKE_DEFAULT')
    except Exception as ex:
        _pending_action = None
        print('Home Builder: %s failed: %s' % (op_id, ex))


class home_builder_OT_options_run_action(bpy.types.Operator):
    """Run the command button under the cursor"""
    bl_idname = "home_builder.options_run_action"
    bl_label = "Run Option Command"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            return self._go()
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            return self._go()
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            global _pending_action
            _pending_action = None
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def _go(self):
        global _pending_action
        action, _pending_action = _pending_action, None
        if action is None:
            return {'CANCELLED'}
        _run(action[0], **action[1])
        _tag()
        return {'FINISHED'}


def hit(context, mx, my, entries):
    global _edit_pool, _armed_delete
    # Any click stands a pending delete down; only a second click on the
    # same chip, below, goes through with it.
    armed, _armed_delete = _armed_delete, None
    clip = _clip(entries)
    if clip is not None and not point_in_rect(mx, my, clip[1]):
        return False
    for entry in entries:
        kind = entry[0]
        if kind == 'section_row' and point_in_rect(mx, my, entry[3]):
            if entry[5] is not None:
                # A hosted page folds its own sections.
                try:
                    entry[5]()
                except Exception as ex:
                    print('Home Builder: %s failed: %s' % (entry[1], ex))
                _tag()
            else:
                toggle_section(context, entry[2])
            return True
        if kind == 'style_row':
            pool = entry[8]
            # The chips inside the row come first: a hit on one must not
            # also re-activate (or rename) the style underneath it. The
            # move operator acts on the active style, which is the only
            # row that carries the chips.
            for a_rect, direction in ((entry[6], 'UP'), (entry[7], 'DOWN')):
                if a_rect is not None and point_in_rect(mx, my, a_rect):
                    if pool.move_op:
                        # Arrows on every row move the row they are on
                        if pool.active_index(context) != entry[1]:
                            pool.set_active(context, entry[1])
                        _run(pool.move_op, direction=direction)
                    _tag()
                    return True
            # Delete next: it sits inside the row, so a hit there must
            # not also rename the style underneath it.
            if entry[5] is not None and point_in_rect(mx, my, entry[5]):
                if armed == (pool.key, entry[1]):
                    if pool.remove_op:
                        _run(pool.remove_op)
                else:
                    _armed_delete = (pool.key, entry[1])
                _tag()
                return True
            if point_in_rect(mx, my, entry[3]):
                index = entry[1]
                if pool.reorder_op and len(pool.items(context)) > 1:
                    # Held and dragged, the row moves; let go in place,
                    # it is the click below, renaming on the release.
                    rename = (pool.active_index(context) == index
                              and bool(pool.rename_prop))
                    if not rename:
                        pool.set_active(context, index)
                    if _start_row_drag(pool, index, my, rename):
                        _tag()
                        return True
                if pool.active_index(context) != index:
                    pool.set_active(context, index)
                elif pool.rename_prop:
                    pool.selected(context)
                    # Clicking the style you are already on renames it,
                    # the same second click that renames a room.
                    item = pool.active(context)
                    _edit_pool = pool
                    _edit.begin(index, str(getattr(item, pool.rename_prop,
                                                   "") or ""))
                    bpy.ops.home_builder.style_rename('INVOKE_DEFAULT')
                _tag()
                return True
        if kind == 'list_row':
            if _list_row_hit(context, mx, my, entry, armed):
                return True
            continue
        if kind == 'styles_head' and entry[5] is not None:
            if point_in_rect(mx, my, entry[5]):
                _run_on_release(entry[4].head_action[1], {})
                _tag()
                return True
        if kind == 'styles_head' and entry[3] is not None:
            if point_in_rect(mx, my, entry[3]):
                pool = entry[4]
                if pool is not None and pool.add_op:
                    # On the release: an add that asks first (a menu)
                    # stays open instead of closing as the click lets go
                    _run_on_release(pool.add_op, {})
                _tag()
                return True
        if kind == 'field_row':
            (_, fkind, prop, label, owner, _value, rect, value_rect,
             options) = entry
            if options.get('readonly'):
                continue
            if fkind == 'bool' and point_in_rect(mx, my, rect):
                try:
                    # Mixed reads as off, so the click turns them all on.
                    write(owner, prop, True if options.get('mixed')
                          else not getattr(owner, prop))
                except Exception as ex:
                    print('Home Builder: %s failed: %s' % (prop, ex))
                _tag()
                return True
            if fkind == 'enum' and point_in_rect(mx, my, value_rect):
                open_enum_menu(context, owner, prop, label,
                               custom=options.get('custom_toggle'),
                               icon=options.get('swatch_icon'),
                               extra=options.get('menu_actions'))
                return True
            if fkind == 'thumb' and point_in_rect(mx, my, value_rect):
                from . import thumb_picker
                thumb_fn = options.get('thumb')
                items = []
                for ident, item_label in enum_items(owner, prop):
                    png = None
                    if thumb_fn is not None:
                        try:
                            png = thumb_fn(ident)
                        except Exception:
                            png = None
                    items.append((ident, item_label, png))
                thumb_picker.open_picker(context, owner, prop, items, label)
                return True
            if fkind == 'file' and point_in_rect(mx, my, value_rect):
                open_file_browser(context, owner, prop)
                return True
            if fkind == 'native' and point_in_rect(mx, my, value_rect):
                open_native(context, owner, prop, label, options.get('draw'))
                return True
            if (fkind in DRAG_KINDS
                    and point_in_rect(mx, my, value_rect)):
                # Drag to adjust, or let go without moving to type
                global _pending_drag
                _pending_drag = (fkind, owner, prop)
                bpy.ops.home_builder.options_drag_value('INVOKE_DEFAULT')
                _tag()
                return True
            if (fkind in TYPED_KINDS
                    and point_in_rect(mx, my, value_rect)):
                if not _begin_typing(fkind, owner, prop, options=options):
                    return True
                bpy.ops.home_builder.options_edit_value('INVOKE_DEFAULT')
                _tag()
                return True
        if kind == 'toggle_chip' and point_in_rect(mx, my, entry[3]):
            try:
                write(entry[1], entry[2], not getattr(entry[1], entry[2]))
            except Exception as ex:
                print('Home Builder: %s failed: %s' % (entry[2], ex))
            _tag()
            return True
        if kind == 'clear_chip' and point_in_rect(mx, my, entry[3]):
            try:
                setattr(entry[1], entry[2], "")
            except Exception as ex:
                print('Home Builder: %s failed: %s' % (entry[2], ex))
            _tag()
            return True
        if kind == 'op_chip' and point_in_rect(mx, my, entry[3]):
            if entry[4]:
                # A command chip may open a popup: on the release, so the
                # click letting go does not close it again.
                _run_on_release(entry[1], dict(entry[2] or {}))
            else:
                _run(entry[1], **entry[2])
            _tag()
            return True
        if kind == 'pick_btn' and point_in_rect(mx, my, entry[3]):
            open_pick_menu(context, entry[2], entry[1])
            return True
        if kind == 'icon_btn' and point_in_rect(mx, my, entry[4]):
            if entry[5]:
                _run_on_release(entry[2], dict(entry[3] or {}))
            _tag()
            return True
        if kind == 'action_btn' and point_in_rect(mx, my, entry[5]):
            if not entry[6]:
                return True
            if isinstance(entry[3], dict):
                kwargs = dict(entry[3])
            else:
                kwargs = {entry[3]: entry[4]} if entry[3] else {}
            _run_on_release(entry[2], kwargs)
            _tag()
            return True
        if kind == 'form_row' and point_in_rect(mx, my, entry[3]):
            bpy.ops.home_builder.style_options_popup(
                'INVOKE_DEFAULT', section=entry[2], title=entry[1])
            return True
        if kind == 'check_row' and point_in_rect(mx, my, entry[2]):
            _label, _checked, op, kwargs = entry[1]
            _run_on_release(op, dict(kwargs or {}))
            _tag()
            return True
        if kind == 'choice_btn' and point_in_rect(mx, my, entry[5]):
            owner, prop, ident = entry[1], entry[2], entry[3]
            current = getattr(owner, prop, None)
            if isinstance(current, set):
                write(owner, prop, current ^ {ident})      # a set: one on or off
            elif current != ident or is_mixed(owner, prop):
                write(owner, prop, ident)
            _tag()
            return True
        if kind == 'back_row' and point_in_rect(mx, my, entry[2]):
            if isinstance(entry[1], tuple):
                entry[1][1]()
            else:
                close_subpage()
            return True
        if kind == 'canvas' and point_in_rect(mx, my, entry[2]):
            try:
                entry[1]['hit'](context, entry[2], mx, my)
            except Exception as ex:
                print('Home Builder: picture click failed: %s' % ex)
            _tag()
            return True
        if kind == 'picture_tile' and point_in_rect(mx, my, entry[2]):
            cell = entry[1]
            if cell.get('op'):
                _run(cell['op'], **dict(cell.get('kwargs') or {}))
            _tag()
            return True
        if kind == 'tile_new' and point_in_rect(mx, my, entry[2]):
            label, op, kwargs = entry[1]
            _run_on_release(op, dict(kwargs or {}))
            _tag()
            return True
        if kind == 'tile_cell' and point_in_rect(mx, my, entry[3]):
            pool = entry[5]
            target = None
            for _key, _tip_text, op, kwargs, rect in _tile_buttons(
                    context, entry, scale()):
                if point_in_rect(mx, my, rect):
                    target = (op, kwargs)
                    break
            if pool.active_index(context) != entry[1]:
                pool.set_active(context, entry[1])
            if target is not None:
                _run_on_release(target[0], dict(target[1] or {}))
            _tag()
            return True
    return False


def scroll(mx, my, entries, rows):
    return scroll_page(mx, my, entries, rows, _list)


def scroll_page(mx, my, entries, rows, lst):
    clip = _clip(entries)
    if clip is None or not point_in_rect(mx, my, clip[1]):
        return False
    lst.scroll_by(rows, ROW_H * scale())
    _tag()
    return True


# ---- Hosting another tab's page ---------------------------------------------
# What a tab passes build_page: the same blocks this tab is made of.

def field_blocks(context, fields, owner):
    """Blocks for a run of fields on `owner`, in the OPTION_PAGES field
    vocabulary, plus ('value', text_fn, label) for a value to read."""
    return _field_blocks(context, fields, owner)


def pool_blocks(context, spec):
    """Blocks for a 'pool' spec dict, as OPTION_PAGES writes one."""
    return _pool_blocks(context, _pool_from_spec(spec))


def form_blocks(context, spec):
    """Blocks for a 'form' spec dict, as OPTION_PAGES writes one."""
    return _form_blocks(context, spec)


def manager_blocks(context, spec):
    """A sub-page's content without its way back, for a host that has
    its own navigation -- the style editor's tabs."""
    return _subpage_blocks(context, spec, with_back=False)


def new_scroll_list():
    """A ScrollList set up the way this tab's own is."""
    return ScrollList(bar_width=4, bar_pad=4, min_rows=3)


def begin_typing(owner, prop, kind='text'):
    """Start typing into a hosted page's field, as a click on it does --
    for a command that has just made the thing the field describes (a
    new item whose name is wanted next). The field shows the caret once
    its page draws it. Returns False when typing could not start."""
    if kind not in TYPED_KINDS or not _begin_typing(kind, owner, prop):
        return False
    try:
        bpy.ops.home_builder.options_edit_value('INVOKE_DEFAULT')
    except Exception as ex:
        _value_edit.cancel()
        print('Home Builder: could not start typing: %s' % ex)
        return False
    _tag()
    return True


def _tag():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


# ---- Dropdowns ----------------------------------------------------------------
# A field's value button pops a native menu at the cursor listing the
# enum's items. Native rather than GPU-drawn on purpose: it dismisses,
# scrolls and takes the keyboard exactly as every other Blender menu
# does, and the panel has nothing to reimplement. The target is kept as
# (ID, path) rather than the property group itself, which is a
# temporary wrapper that must not be held across the menu's lifetime.

_menu_target = None     # (id_data, path_from_id, prop)
# What the release opens: the draw function, and whether it goes in a
# menu or a popover. A popover is for the few values no GPU widget here
# can edit -- a colour, a datablock -- drawn as Blender's own
# field so its own picker opens from it.
_popup_draw = None
_popup_kind = 'MENU'
_native_draw = None     # a 'native' field's own draw(layout, owner)
_pick_entries = ()      # [(label, operator, kwargs)] for a pick menu


def _open_popup(title, draw, kind='MENU'):
    global _popup_draw, _popup_kind
    _popup_draw, _popup_kind = draw, kind
    bpy.ops.home_builder.options_open_enum('INVOKE_DEFAULT', title=title)


def _set_target(owner, prop):
    global _menu_target
    _menu_target = _owner_key(owner, prop)
    if _menu_target is None:
        print('Home Builder: cannot open %s' % prop)
        return False
    return True


# The dropdown's "type a custom value" switch: the owner's bool that
# turns the field into typed text, or None for a plain list.
_menu_custom = None
_menu_icon = None
# Commands listed under the values: fn(owner) -> [(label, operator,
# kwargs, icon)], read as the menu opens (an enum field's 'menu_actions').
_menu_extra = ()


def open_enum_menu(context, owner, prop, title="", custom=None, icon=None,
                   extra=None):
    """``icon`` is fn(owner, identifier) -> icon_id, for a menu whose
    items have pictures (finish colours); the pick is shown pressed.
    ``extra`` is fn(owner) -> [(label, operator, kwargs, icon)]: commands
    listed under the values, such as adding a new one."""
    global _menu_custom, _menu_icon, _menu_extra
    if _set_target(owner, prop):
        _menu_custom = custom
        _menu_icon = icon
        _menu_extra = ()
        if extra is not None:
            try:
                _menu_extra = tuple(extra(owner) or ())
            except Exception as ex:
                print('Home Builder: %s menu commands failed: %s' % (prop, ex))
        _open_popup(title, _draw_enum_menu)


def open_native(context, owner, prop, title="", draw=None):
    global _native_draw
    if _set_target(owner, prop):
        _native_draw = draw
        _open_popup(title, _draw_native, 'POPOVER')


def open_file_browser(context, owner, prop):
    """A path is the one value that does open a Blender window: there
    is no picking a file without a file browser."""
    if _set_target(owner, prop):
        current = getattr(owner, prop, "") or ""
        bpy.ops.home_builder.options_pick_file('INVOKE_DEFAULT',
                                               filepath=current)


def open_pick_menu(context, entries_fn, title=""):
    """A menu of commands worked out as it opens -- what can be added
    to a list depends on what is already in it."""
    global _pick_entries
    try:
        _pick_entries = tuple(entries_fn(context) or ())
    except Exception as ex:
        print('Home Builder: %s failed: %s' % (title, ex))
        _pick_entries = ()
    _open_popup(title, _draw_pick_menu)


class home_builder_OT_options_open_enum(bpy.types.Operator):
    """Open the picker for the value button under the cursor"""
    bl_idname = "home_builder.options_open_enum"
    bl_label = "Open Option"
    bl_options = {'INTERNAL'}

    title: bpy.props.StringProperty()  # type: ignore

    def invoke(self, context, event):
        # The press that hit the button is still down. A menu opened
        # now would receive that same click's release and close on it,
        # so the user had to hold the button to keep the menu up. Wait
        # for the release, then open -- a click, not a hold.
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            return self._open(context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            return self._open(context)
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def _open(self, context):
        wm = context.window_manager
        if _popup_draw is None:
            return {'CANCELLED'}
        if _popup_kind == 'POPOVER':
            wm.popover(_popup_draw, ui_units_x=14)
        else:
            wm.popup_menu(_popup_draw, title=self.title)
        return {'FINISHED'}


def _menu_owner():
    if _menu_target is None:
        return None, None
    id_data, path, prop = _menu_target
    try:
        return _resolve(id_data, path), prop
    except Exception:
        return None, None


MENU_ROWS = 18          # a menu longer than this breaks into columns
MENU_MAX_COLS = 6


def _menu_columns(layout, count):
    """(columns, rows per column) for a menu of `count` entries. A long
    list runs across in columns, read down each one, so the whole of it
    is on screen at once instead of behind a scroll arrow."""
    if count <= MENU_ROWS:
        return [layout.column()], max(count, 1)
    cols = min(-(-count // MENU_ROWS), MENU_MAX_COLS)
    per_col = -(-count // cols)
    row = layout.row()
    return [row.column() for _ in range(cols)], per_col


def _draw_enum_menu(menu, context):
    layout = menu.layout
    owner, prop = _menu_owner()
    if owner is None:
        layout.label(text="Unavailable", icon='ERROR')
        return
    current = getattr(owner, prop, None)
    items = enum_items(owner, prop)
    columns, per_col = _menu_columns(layout, len(items))
    blocked = unavailable(owner, prop, [ident for ident, _l in items])
    for i, (ident, label) in enumerate(items):
        column = columns[i // per_col]
        if ident in blocked and ident != current:
            column = column.row()
            column.enabled = False
            label = "%s (%s)" % (label, blocked[ident])
        icon_value = 0
        if _menu_icon is not None:
            try:
                icon_value = _menu_icon(owner, ident) or 0
            except Exception:
                icon_value = 0
        if icon_value:
            op = column.operator(
                'home_builder.options_set_enum', text=label,
                icon_value=icon_value, depress=ident == current)
        else:
            op = column.operator(
                'home_builder.options_set_enum', text=label,
                icon='CHECKMARK' if ident == current else 'BLANK1')
        op.value = ident
    if _menu_custom and hasattr(owner, _menu_custom):
        layout.separator()
        layout.operator('home_builder.options_set_custom',
                        text="Type a Custom Value", icon='GREASEPENCIL')
    if _menu_extra:
        layout.separator()
        layout.operator_context = 'INVOKE_DEFAULT'
        for label, op_id, kwargs, icon in _menu_extra:
            op = layout.operator(op_id, text=label, icon=icon or 'NONE')
            for key, value in (kwargs or {}).items():
                setattr(op, key, value)


def _draw_native(popover, context):
    layout = popover.layout
    owner, prop = _menu_owner()
    if owner is None:
        layout.label(text="Unavailable", icon='ERROR')
        return
    if _native_draw is not None:
        _native_draw(layout, owner)
    else:
        layout.prop(owner, prop, text="")


def _draw_pick_menu(menu, context):
    layout = menu.layout
    if not _pick_entries:
        layout.label(text="Nothing more to add")
        return
    columns, per_col = _menu_columns(layout, len(_pick_entries))
    for i, (label, op_id, kwargs) in enumerate(_pick_entries):
        col = columns[i // per_col]
        # No command: a separator, or a heading when it has a label.
        if op_id is None:
            if label:
                col.label(text=label)
            else:
                col.separator()
            continue
        kwargs = dict(kwargs)
        # A popup menu runs its commands without invoke; an entry whose
        # command opens a dialog (asks for a name, confirms) says so.
        if kwargs.pop('INVOKE', False):
            col = col.row()
            col.operator_context = 'INVOKE_DEFAULT'
        op = col.operator(op_id, text=label)
        for key, value in kwargs.items():
            setattr(op, key, value)


class home_builder_OT_options_set_enum(bpy.types.Operator):
    """Pick this value"""
    bl_idname = "home_builder.options_set_enum"
    bl_label = "Set Option"
    bl_options = {'INTERNAL', 'UNDO'}

    value: bpy.props.StringProperty()  # type: ignore

    def execute(self, context):
        owner, prop = _menu_owner()
        if owner is None:
            return {'CANCELLED'}
        try:
            write(owner, prop, self.value)
        except Exception as ex:
            self.report({'WARNING'}, str(ex))
            return {'CANCELLED'}
        _tag()
        return {'FINISHED'}


class home_builder_OT_options_pick_file(bpy.types.Operator):
    """Choose the image file for this field"""
    bl_idname = "home_builder.options_pick_file"
    bl_label = "Choose Image"
    bl_options = {'INTERNAL', 'UNDO'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH')  # type: ignore
    filter_image: bpy.props.BoolProperty(
        default=True, options={'HIDDEN'})  # type: ignore
    filter_folder: bpy.props.BoolProperty(
        default=True, options={'HIDDEN'})  # type: ignore

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        owner, prop = _menu_owner()
        if owner is None:
            return {'CANCELLED'}
        try:
            setattr(owner, prop, self.filepath)
        except Exception as ex:
            self.report({'WARNING'}, str(ex))
            return {'CANCELLED'}
        _tag()
        return {'FINISHED'}


# ---- Typed values -------------------------------------------------------------

# A distance or number typed starting with one of these works from the
# value already in the field: "+5" adds five, "*2" doubles it.
RELATIVE_OPS = '+-*/'


def _relative_entry(owner, prop, text):
    """True when `text` is an operation on the field's current value.
    A leading '-' is that only while the value is above zero; on a field
    at zero or below it is a negative number."""
    text = text.strip()
    if len(text) < 2 or text[0] not in RELATIVE_OPS:
        return False
    if text[0] == '-':
        try:
            return float(getattr(owner, prop)) > 0
        except Exception:
            return False
    return True


def _relative_value(owner, prop, text):
    """The field's current value with the typed operation applied, in the
    property's own units, or None when the operand can't be read."""
    import math
    text = text.strip()
    op, rest = text[0], text[1:].strip()
    try:
        current = float(getattr(owner, prop))
    except Exception:
        return None
    if op in '*/':
        factor = parse_number(rest)
        if factor is None or (op == '/' and factor == 0):
            return None
        return current * factor if op == '*' else current / factor
    # The sign stays with what was typed, so "-5+1" takes off four.
    if _edit_kind == 'number':
        amount = parse_number(text)
        if amount is not None and _is_angle(owner, prop):
            amount = math.radians(amount)
    else:
        amount = parse_distance(text)
    if amount is None:
        return None
    return current + amount


def commit_value(context):
    """Write what was typed into the field. A distance is parsed, and an
    empty or unreadable entry leaves it alone; text is taken as typed,
    and may be emptied."""
    key, text = _value_edit.take()
    if key is None:
        return False
    id_data, path, prop = key
    try:
        owner = _resolve(id_data, path)
        is_text = owner.bl_rna.properties[prop].type == 'STRING'
    except Exception:
        return False
    if is_text:
        value = text
    elif _relative_entry(owner, prop, text):
        value = _relative_value(owner, prop, text)
        if value is None:
            return False
        if owner.bl_rna.properties[prop].type == 'INT':
            value = int(round(value))
    elif _edit_kind == 'number':
        # A 'number' field: a count, a scale, an angle typed in degrees.
        import math
        value = parse_number(text) if text else None
        if value is None:
            return False
        if owner.bl_rna.properties[prop].type == 'INT':
            value = int(round(value))
        elif _is_angle(owner, prop):
            value = math.radians(value)
    else:
        value = parse_distance(text) if text else None
        if value is None:
            return False
    try:
        write(owner, prop, value)
    except Exception as ex:
        print('Home Builder: %s failed: %s' % (prop, ex))
        return False
    return True


# ---- Dragging a value --------------------------------------------------------

_pending_drag = None        # (kind, owner, prop) for options_drag_value


def drag_steps(kind, owner, prop, imperial):
    """(step, fine step, snap) for dragging a field: a step per few pixels
    of drag, the fine step with Shift, and what Ctrl rounds to.

    Distances: 1" (10 mm), 1/16" (1 mm) with Shift, whole inches (10 mm)
    with Ctrl. Angles: 1 degree, 0.1 with Shift, whole degrees with Ctrl.
    Other numbers: 1 a step - or a hundredth of a small fixed range, such
    as 0 to 1 - and a tenth of that with Shift; Ctrl rounds to the step."""
    import math
    if kind == 'distance':
        if imperial:
            return 0.0254, 0.0254 / 16.0, 0.0254
        return 0.01, 0.001, 0.01
    if _is_angle(owner, prop):
        one = math.radians(1.0)
        return one, one / 10.0, one
    try:
        rna = owner.bl_rna.properties[prop]
        span = rna.hard_max - rna.hard_min
        is_int = rna.type == 'INT'
    except Exception:
        span, is_int = float('inf'), False
    if is_int:
        return 1, 1, 1
    step = span / 100.0 if span <= 2.0 else 1.0
    return step, step / 10.0, step


def drag_value(start, pixels, steps, fine, snap, pixels_per_step):
    """The value `pixels` of drag from `start`."""
    step, fine_step, snap_step = steps
    value = start + (pixels / pixels_per_step) * (fine_step if fine else step)
    if snap:
        value = round(value / snap_step) * snap_step
    return value


def _clamp(owner, prop, value):
    try:
        rna = owner.bl_rna.properties[prop]
        value = max(rna.hard_min, min(rna.hard_max, value))
        if rna.type == 'INT':
            value = int(round(value))
    except Exception:
        pass
    return value


class home_builder_OT_options_drag_value(bpy.types.Operator):
    """Press on a value and drag left or right to change it, as in
    Blender's own fields: Shift for fine steps, Ctrl to snap, Esc or
    right-click to put it back. Let go without moving to type instead.

    The cursor is hidden while dragging and held in the viewport, so a
    drag can run as far as it needs to. A modal only for the length of
    the press - Blender skips autosave while a modal is live."""
    bl_idname = "home_builder.options_drag_value"
    bl_label = "Adjust Value"
    bl_options = {'INTERNAL', 'UNDO'}

    def invoke(self, context, event):
        global _pending_drag
        pending, _pending_drag = _pending_drag, None
        if pending is None:
            return {'CANCELLED'}
        self.kind, owner, self.prop = pending
        self.key = _owner_key(owner, self.prop)
        if self.key is None:
            return {'CANCELLED'}
        self.start = getattr(owner, self.prop)
        # What each peer held, so a cancelled drag puts each one back.
        self.peer_start = [(p, getattr(p, self.prop)) for p in peers(owner)]
        self.imperial = context.scene.unit_settings.system == 'IMPERIAL'
        self.steps = drag_steps(self.kind, owner, self.prop, self.imperial)
        self.press_x = event.mouse_x
        self.last_x = event.mouse_x
        self.travel = 0.0
        self.dragging = False
        self.window = context.window
        region = context.region
        self.bounds = ((region.x, region.x + region.width) if region is not None
                       else (0, context.window.width))
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _owner(self):
        return _resolve(self.key[0], self.key[1])

    def _set(self, value):
        owner = self._owner()
        value = _clamp(owner, self.prop, value)
        if getattr(owner, self.prop) != value:
            write(owner, self.prop, value)
        _tag()

    def _restore(self):
        owner = self._owner()
        setattr(owner, self.prop, self.start)
        for peer, value in self.peer_start:
            try:
                setattr(peer, self.prop, value)
            except Exception:
                pass
        _tag()

    def _end_drag(self):
        if self.dragging:
            self.window.cursor_modal_restore()

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            if not self.dragging:
                if abs(event.mouse_x - self.press_x) < DRAG_THRESHOLD * scale():
                    return {'RUNNING_MODAL'}
                self.dragging = True
                self.window.cursor_modal_set('NONE')
            self.travel += event.mouse_x - self.last_x
            self.last_x = event.mouse_x
            # Hold the hidden cursor in the viewport so the drag never
            # runs out of room
            lo, hi = self.bounds
            if event.mouse_x < lo + 40 or event.mouse_x > hi - 40:
                self.window.cursor_warp(self.press_x, event.mouse_y)
                self.last_x = self.press_x
            self._set(drag_value(self.start, self.travel, self.steps,
                                 event.shift, event.ctrl,
                                 DRAG_PIXELS_PER_STEP * scale()))
            return {'RUNNING_MODAL'}

        if event.type in {'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_CTRL', 'RIGHT_CTRL'}:
            if self.dragging:
                self._set(drag_value(self.start, self.travel, self.steps,
                                     event.shift, event.ctrl,
                                     DRAG_PIXELS_PER_STEP * scale()))
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self.dragging:
                self._end_drag()
                return {'FINISHED'}         # one undo step for the drag
            # A click: type into the field instead
            owner = self._owner()
            if _begin_typing(self.kind, owner, self.prop):
                bpy.ops.home_builder.options_edit_value('INVOKE_DEFAULT')
            _tag()
            return {'CANCELLED'}

        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            if self.dragging:
                self._restore()
            self._end_drag()
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}


def _start_suggesting(context):
    """The suggestion list for the field now being typed into, when it
    has one."""
    field_suggest.stop()
    suggest = _edit_options.get('suggest')
    pick = _edit_options.get('suggest_pick')
    if _value_edit.key is None or suggest is None or pick is None:
        return
    id_data, path, _prop = _value_edit.key
    field_suggest.start(context.region, lambda: _resolve(id_data, path),
                        suggest, pick)


def _take_suggestion(row):
    """Put a picked suggestion in the field, and end the typing."""
    (id_data, path, _prop), _text = _value_edit.take()
    try:
        field_suggest.take(_resolve(id_data, path), row)
    except Exception as ex:
        print('Home Builder: suggestion failed: %s' % ex)


class home_builder_OT_options_edit_value(bpy.types.Operator):
    """Type a new value into the field.

    A modal only while the user is typing: Enter commits, Esc cancels,
    Tab commits and moves to the next typed field (Shift+Tab the one
    before), a click anywhere commits what was typed and ends it. It must never
    outlive the interaction, because Blender skips autosave while a
    modal is live. A field with suggestions lists them as it is typed
    into (see field_suggest).
    """
    bl_idname = "home_builder.options_edit_value"
    bl_label = "Edit Value"
    bl_options = {'INTERNAL', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _value_edit.active

    def invoke(self, context, event):
        _start_suggesting(context)
        context.window_manager.modal_handler_add(self)
        _tag()
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        field_suggest.stop()
        _value_edit.cancel()

    def modal(self, context, event):
        result = self._type(context, event)
        if not result & {'RUNNING_MODAL', 'PASS_THROUGH'}:
            field_suggest.stop()
        return result

    def _type(self, context, event):
        # Inside the field the mouse edits: a press places the cursor,
        # a drag selects, a double click takes the word.
        if _value_edit.mouse(event, event.mouse_region_x,
                             event.mouse_region_y):
            _tag()
            return {'RUNNING_MODAL'}
        # Over the suggestions it is theirs.
        used = field_suggest.mouse(event)
        if used is not None:
            if used != 'USED':
                _take_suggestion(used)
            _tag()
            return {'RUNNING_MODAL'} if used == 'USED' else {'FINISHED'}
        if field_suggest.key(event):
            _tag()
            return {'RUNNING_MODAL'}
        # Navigation stays live so the user can look while typing.
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
                          'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'TIMER'}:
            return {'PASS_THROUGH'}
        before = _value_edit.text
        result = _value_edit.feed(event)
        if _value_edit.text != before:
            field_suggest.search(_value_edit.text.strip())
        if result in ('NEXT', 'PREV'):
            # Tab commits and carries on in the next typed field, so a
            # run of sizes is filled without reaching for the mouse.
            key = _value_edit.key
            row = field_suggest.picked_row()
            if row is not None:
                _take_suggestion(row)
            else:
                commit_value(context)
            moved = _begin_neighbour(context, key,
                                     1 if result == 'NEXT' else -1)
            if moved:
                _start_suggesting(context)
            _tag()
            return {'RUNNING_MODAL'} if moved else {'FINISHED'}
        if result == 'COMMIT':
            row = field_suggest.picked_row()
            if row is not None:
                _take_suggestion(row)
            else:
                commit_value(context)
            _tag()
            return {'FINISHED'}
        if result == 'CANCEL':
            _value_edit.cancel()
            _tag()
            return {'CANCELLED'}
        if event.type in {'LEFTMOUSE', 'RIGHTMOUSE'} and event.value == 'PRESS':
            commit_value(context)
            _tag()
            return {'FINISHED'}
        _tag()
        return {'RUNNING_MODAL'}


# ---- The popup that reuses the sidebar's own UI ----------------------------

class home_builder_OT_style_options_popup(bpy.types.Operator):
    """Open one of the active library's Options sections"""
    bl_idname = "home_builder.style_options_popup"
    bl_label = "Options"

    section: bpy.props.StringProperty()  # type: ignore
    title: bpy.props.StringProperty()  # type: ignore

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        layout = self.layout
        layout.label(text=self.title)
        from . import library_panel
        method = library_panel.library_form(self.section, context)
        if method is None:
            layout.label(text="This section is unavailable.", icon='ERROR')
            return
        # The sidebar's own draw method, called verbatim. Every property
        # behaves exactly as it does there, because it IS there.
        method(layout, context)

    def execute(self, context):
        return {'FINISHED'}


def commit_rename(context):
    """Apply the typed name to the style being edited.

    Assignment is the whole commit: the name property's update callback
    de-duplicates against the other styles AND re-tags every cabinet
    carrying the old STYLE_NAME, so an assigned cabinet keeps resolving
    after a rename.
    """
    global _edit_pool
    index, name = _edit.take()
    pool, _edit_pool = _edit_pool, None
    if isinstance(pool, _ListRename):
        if index is not None and name:
            try:
                pool.apply(name)
            except Exception as ex:
                print('Home Builder: rename failed: %s' % ex)
        return None
    if index is None or not name or pool is None:
        return None
    styles = pool.items(context)
    if not 0 <= index < len(styles):
        return None
    style = styles[index]
    prop = pool.rename_prop or 'name'
    if name != getattr(style, prop, None):
        setattr(style, prop, name)
    return style


def _rename_item(context):
    """The list item being renamed in place, or None."""
    pool = _edit_pool
    if pool is None or isinstance(pool, _ListRename) or not _edit.active:
        return None
    items = pool.items(context)
    index = _edit.key
    return items[index] if 0 <= index < len(items) else None


def _start_rename_suggesting(context):
    """The name typed in the list gets the suggestions its own field
    has."""
    field_suggest.stop()
    item, pool = _rename_item(context), _edit_pool
    if item is None or not pool.rename_prop:
        return
    for field in pool.fields:
        if field[0] != 'text' or field[1] != pool.rename_prop:
            continue
        options = _field_parts(field)[3]
        if options.get('suggest') and options.get('suggest_pick'):
            field_suggest.start(context.region,
                                lambda: _rename_item(bpy.context),
                                options['suggest'], options['suggest_pick'])
        return


class home_builder_OT_style_rename(bpy.types.Operator):
    """Rename the item in place in the list.

    A modal only for as long as the user is typing -- it ends on Enter,
    Esc, or a click anywhere. What must never happen is a modal that
    outlives the interaction, because Blender skips autosave while one
    is live. Any list's rows rename through it, so the label names none.
    """
    bl_idname = "home_builder.style_rename"
    bl_label = "Rename List Item"
    bl_options = {'INTERNAL', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _edit.active

    def invoke(self, context, event):
        _start_rename_suggesting(context)
        context.window_manager.modal_handler_add(self)
        _tag()
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        global _edit_pool
        field_suggest.stop()
        _edit.cancel()
        _edit_pool = None

    def modal(self, context, event):
        result = self._type(context, event)
        if 'RUNNING_MODAL' not in result:
            field_suggest.stop()
        return result

    def _take_row(self, context, row):
        global _edit_pool
        item = _rename_item(context)
        _edit.cancel()
        _edit_pool = None
        try:
            if item is not None:
                field_suggest.take(item, row)
        except Exception as ex:
            print('Home Builder: suggestion failed: %s' % ex)
        _tag()
        return {'FINISHED'}

    def _type(self, context, event):
        global _edit_pool
        if _edit.mouse(event, event.mouse_region_x, event.mouse_region_y):
            _tag()
            return {'RUNNING_MODAL'}
        used = field_suggest.mouse(event)
        if used is not None:
            if used != 'USED':
                return self._take_row(context, used)
            _tag()
            return {'RUNNING_MODAL'}
        if field_suggest.key(event):
            _tag()
            return {'RUNNING_MODAL'}
        before = _edit.text
        result = _edit.feed(event)
        if _edit.text != before:
            field_suggest.search(_edit.text.strip())
        if result == 'COMMIT':
            row = field_suggest.picked_row()
            if row is not None:
                return self._take_row(context, row)
            commit_rename(context)
            _tag()
            return {'FINISHED'}
        if result == 'CANCEL':
            _edit.cancel()
            _edit_pool = None
            _tag()
            return {'CANCELLED'}
        # A click anywhere ends the edit, committing what was typed --
        # what a field in a form does when it loses focus.
        if event.type in {'LEFTMOUSE', 'RIGHTMOUSE'} and event.value == 'PRESS':
            commit_rename(context)
            _tag()
            return {'FINISHED'}
        _tag()
        return {'RUNNING_MODAL'}


class home_builder_OT_options_set_custom(bpy.types.Operator):
    """Type a value that is not in the list. It prints on the drawings;
    the list's value still drives the model"""
    bl_idname = "home_builder.options_set_custom"
    bl_label = "Type a Custom Value"
    bl_options = {'INTERNAL', 'UNDO'}

    def execute(self, context):
        owner, _prop = _menu_owner()
        if owner is None or not _menu_custom:
            return {'CANCELLED'}
        try:
            setattr(owner, _menu_custom, True)
        except Exception:
            return {'CANCELLED'}
        _tag()
        return {'FINISHED'}


class home_builder_OT_options_open_page(bpy.types.Operator):
    """Open one of the active library's Options pages in the tab"""
    bl_idname = "home_builder.options_open_page"
    bl_label = "Open Options Page"
    bl_options = {'INTERNAL'}

    key: bpy.props.StringProperty()  # type: ignore

    def execute(self, context):
        if self.key not in subpage_specs(context):
            return {'CANCELLED'}
        open_subpage(self.key)
        return {'FINISHED'}


class home_builder_OT_options_edit_item(bpy.types.Operator):
    """Show the settings of the picked style in place of the pictures"""
    bl_idname = "home_builder.options_edit_item"
    bl_label = "Edit"
    bl_options = {'INTERNAL'}

    collection: bpy.props.StringProperty()  # type: ignore
    edit: bpy.props.BoolProperty(default=True)  # type: ignore

    def execute(self, context):
        edit_pool_item(self.collection, self.edit)
        return {'FINISHED'}


classes = (home_builder_OT_style_options_popup,
           home_builder_OT_options_open_page,
           home_builder_OT_options_edit_item,
           home_builder_OT_options_set_custom,
           home_builder_OT_style_rename,
           home_builder_OT_options_open_enum,
           home_builder_OT_options_set_enum,
           home_builder_OT_options_pick_file,
           home_builder_OT_options_edit_value,
           home_builder_OT_options_drag_value,
           home_builder_OT_options_row_drag,
           home_builder_OT_options_run_action,)


def register():
    import sys
    for cls in classes:
        bpy.utils.register_class(cls)
    from . import scene_navigator
    scene_navigator.register_provider(scene_navigator.TAB_OPTIONS,
                                      sys.modules[__name__])


def unregister():
    field_suggest.stop()
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
