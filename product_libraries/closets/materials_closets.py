"""Closet material selection.

A bundled .blend of asset materials (assets/materials/library.blend)
feeds the scene-level material dropdowns in the closets sidebar: one
selection for the carcass (panels, shelves, kicks, bridge shelves) and
one for door/drawer fronts. Changing a dropdown re-applies to every
closet in the room; new placements pick the selection up through
ops_closet._apply_finish.

Countertops are surfaced in a different material entirely, so they read
from their own blend (assets/materials/countertops.blend) and their own
dropdown. Keeping them apart is what stops the eight laminates showing
up as panel choices - both dropdowns above read the library blend with
assets_only, so anything asset-marked in there is offered as a carcass
material. A toggle puts the closet material on the tops instead, for a
run that is meant to read as one piece.

Materials are appended on first use and reused by name afterwards, so
switching back and forth never duplicates datablocks. Enum item tuples
are cached at module level - Blender's dynamic-enum callbacks require
the returned strings to stay referenced (the classic enum-items
lifetime gotcha).
"""
import math
import os
import zlib
import bpy

from ... import hb_utils
from ..common import part_edges


MATERIALS_BLEND = os.path.join(os.path.dirname(__file__), 'assets',
                               'materials', 'library.blend')
COUNTERTOPS_BLEND = os.path.join(os.path.dirname(__file__), 'assets',
                                 'materials', 'countertops.blend')
# Hoisted to the front of the name list, so the dynamic enums (which
# default to their first item) default to it.
DEFAULT_MATERIAL = 'White'
DEFAULT_COUNTERTOP_MATERIAL = 'Gray Mesh'
# The order the countertop laminates have always been listed in. The
# names still come out of the blend, so a material added there shows up
# without a code change - it just lands after the known ones.
COUNTERTOP_ORDER = (
    'Gray Mesh', 'Pewter Mesh', 'Organic Cotton', 'Raw Cotton',
    'Earth', 'Flax Gauze', 'White Shalestone', 'Black Shalestone',
)

# Sentinel for the fronts / edgebanding dropdowns: follow the base
# material selection instead of picking an explicit one.
MATCH = 'MATCH'

# Bought parts - the hang rails and their covers - wear this instead of
# the run's finish. It is a negative material: it says the part never
# comes off a sheet, so nothing that paints the closet touches it and
# whatever processes hardware downstream counts it there instead. Kept in the
# file under a known name and marked with an idprop as well, so a
# rename does not lose track of it.
NEGATIVE_MATERIAL = 'Negative'
NEGATIVE_MATERIAL_KEY = 'hb_negative_material'
NEGATIVE_MATERIAL_COLOR = (0.05, 0.05, 0.06, 1.0)

# Sentinel for an opening's own colour: follow the room.
ROOM_COLOR = 'ROOM'

# Door panel types: Vertical Grain = the front material (doors always
# run vertical grain); the rest are glass materials that live in
# the library blend (not asset-marked - they only make sense as door
# panels, never as a carcass pick).
PANEL_TYPES = [
    ('Vertical Grain', "Vertical Grain", "Wood panel"),
    ('Clear Glass', "Clear Glass", ""),
    ('Mirror Glass', "Mirror Glass", ""),
    ('Frosted Matte Glass', "Frosted Matte Glass", ""),
]

_names_cache = None
_enum_cache = None
_match_enum_cache = None
_ctop_names_cache = None
_ctop_enum_cache = None


def get_material_names():
    """Material names available in the bundled library blend (cached).
    Empty list when the blend is missing/unreadable - the dropdown then
    shows a single None entry and application no-ops."""
    global _names_cache
    if _names_cache is None:
        names = []
        try:
            # assets_only: the library carries helper datablocks (2D
            # display variants, glass for front panel types) that are
            # not user-facing choices - only asset-marked materials are.
            with bpy.data.libraries.load(
                    MATERIALS_BLEND, assets_only=True) as (src, _dst):
                names = sorted(src.materials)
        except Exception:
            names = []
        if DEFAULT_MATERIAL in names:
            names.remove(DEFAULT_MATERIAL)
            names.insert(0, DEFAULT_MATERIAL)
        _names_cache = names
    return _names_cache


def get_countertop_material_names():
    """Countertop material names from the countertops blend, in the
    listed order with anything unlisted after it (cached). Empty list
    when the blend is missing - the dropdown then shows a single None
    entry and application falls back to the closet material."""
    global _ctop_names_cache
    if _ctop_names_cache is None:
        found = []
        try:
            with bpy.data.libraries.load(
                    COUNTERTOPS_BLEND, assets_only=True) as (src, _dst):
                found = sorted(src.materials)
        except Exception:
            found = []
        known = [n for n in COUNTERTOP_ORDER if n in found]
        rest = [n for n in found if n not in COUNTERTOP_ORDER]
        _ctop_names_cache = known + rest
    return _ctop_names_cache


# A .blend stores an enum by its NUMBER, and a plain 3-tuple item is
# numbered by its place in the list - so a swatch added to the library
# (Dalia, between Cosmos and Finesse) moved every colour after it and an
# old file opened on the wrong one. Each colour is numbered from its
# name instead, clear of the small numbers the old places were saved as
# (so a file saved before this is told apart and migrated on load,
# migrate_saved_materials). A list's default keeps 0 - White, the first
# countertop laminate, Match Closet - which is both what an untouched
# dropdown reads as and what it was saved as before.
_STABLE_ID_BASE = 100000


def stable_id(name):
    """The number a colour is saved as - the same for that name in every
    library, whatever else is added."""
    return _STABLE_ID_BASE + zlib.crc32(name.encode('utf-8')) % 2000000000


def stable_numbers(names, default=None):
    """The saved number for each name in a dropdown list: its stable id,
    0 for the list's default."""
    nums = []
    used = set()
    for n in names:
        num = 0 if n == default else stable_id(n)
        while num in used:      # a crc clash in the one list
            num += 1
        used.add(num)
        nums.append(num)
    return nums


def _stable_items(names, default=None):
    return [(n, n, "", 'NONE', num)
            for n, num in zip(names, stable_numbers(names, default))]


def countertop_material_enum_items(self, context):
    global _ctop_enum_cache
    if _ctop_enum_cache is None:
        items = _stable_items(get_countertop_material_names(),
                              default=DEFAULT_COUNTERTOP_MATERIAL)
        _ctop_enum_cache = items or [('NONE', "None",
                                      "No countertop materials library",
                                      'NONE', 0)]
    return _ctop_enum_cache


def material_enum_items(self, context):
    global _enum_cache
    if _enum_cache is None:
        items = _stable_items(get_material_names(),
                              default=DEFAULT_MATERIAL)
        _enum_cache = items or [('NONE', "None", "No materials library",
                                 'NONE', 0)]
    return _enum_cache


def match_enum_items(self, context):
    """Items for the fronts / edgebanding dropdowns: Match Closet first
    (= the dynamic-enum default), then the explicit materials."""
    global _match_enum_cache
    if _match_enum_cache is None:
        items = [(MATCH, "Match Closet",
                  "Follow the closet material selection", 'NONE', 0)]
        items += _stable_items(get_material_names())
        _match_enum_cache = items
    return _match_enum_cache


# The room's colour dropdowns and how each was numbered before:
# 'plain' = place in the material list, 'match' = Match Closet at 0 then
# the material list, 'countertop' = place in the countertop list.
_SAVED_MATERIAL_PROPS = (
    ('closet_material', 'plain'),
    ('closet_front_material', 'match'),
    ('closet_edge_material', 'match'),
    ('closet_front_edge_material', 'match'),
    ('closet_countertop_material', 'countertop'),
)


def migrate_saved_materials(scene):
    """Turn colours a file saved by their old place in the list into the
    stable numbers, reading each place against the list as it stood (the
    library's own order, which only changes when a swatch is added).
    Already-stable values, Match Closet and settings never touched are
    left alone; nothing is repainted. Returns how many were changed."""
    props = getattr(scene, 'hb_closets', None)
    if props is None:
        return 0
    changed = 0
    for prop, kind in _SAVED_MATERIAL_PROPS:
        raw = props.get(prop)
        if not isinstance(raw, int) or raw >= _STABLE_ID_BASE or raw == 0:
            continue            # stable already, or the default (0 then
                                # and now)
        if kind == 'match':
            names, idx = get_material_names(), raw - 1
        elif kind == 'countertop':
            names, idx = get_countertop_material_names(), raw
        else:
            names, idx = get_material_names(), raw
        if not 0 <= idx < len(names):
            continue
        props[prop] = stable_id(names[idx])
        changed += 1
    return changed


# The pull, hanger and molding dropdowns were numbered by place too, and
# moved the same way when a handle, hanger or profile file was added.
# Each is listed with the order it was numbered in before (its default
# first then and now, so 0 needs no migrating); Custom's 1000 was always
# its own.
def _saved_selection_lists():
    from . import pulls_closets as pc, molding_closets as mc
    pulls = pc.get_pull_files()
    hangers = pc.get_hanger_files()
    return (
        ('closet_pull', pulls + ['NONE'], pc.pull_enum_items),
        ('closet_drawer_pull', [pc.SAME_AS_DOORS] + pulls + ['NONE'],
         pc.drawer_pull_enum_items),
        ('closet_hanger_model', hangers + ['NONE'], pc.hanger_enum_items),
        ('closet_crown_profile', mc.get_profile_files('CROWN'),
         mc.profile_enum_items),
        ('closet_base_profile', mc.get_profile_files('BASE'),
         mc.base_profile_enum_items),
    )


def _migrate_by_place(owner, prop, old_order, items_fn):
    """Rewrite one dropdown saved by its place in `old_order` as the
    number its item has now. Values that are already stable, the default
    (0, then and now) and Custom's 1000 are left alone, so running it
    again changes nothing. Returns 1 when it changed the value."""
    raw = owner.get(prop)
    if (not isinstance(raw, int) or raw >= _STABLE_ID_BASE
            or raw in (0, 1000)):
        return 0
    if not 0 <= raw < len(old_order):
        return 0
    name = old_order[raw]
    num = next((item[4] for item in items_fn(owner, bpy.context)
                if item[0] == name and len(item) > 4), None)
    if num is None:
        return 0
    owner[prop] = num
    return 1


def migrate_saved_selections(scene):
    """migrate_saved_materials for the pull, hanger and molding
    dropdowns. Returns how many were changed."""
    props = getattr(scene, 'hb_closets', None)
    if props is None:
        return 0
    changed = 0
    for prop, old_order, items_fn in _saved_selection_lists():
        changed += _migrate_by_place(props, prop, old_order, items_fn)
    return changed


def migrate_frameless_selections(scene):
    """The frameless library picks its sheet material, door and drawer
    pulls and crown profile from these same lists, so a frameless job
    saved them by place too: every cabinet style's material, and the
    room's pulls and crown profile, are read over the same way. Returns
    how many were changed."""
    props = getattr(scene, 'hb_frameless', None)
    if props is None:
        return 0
    from . import pulls_closets as pc, molding_closets as mc
    changed = 0
    names = get_material_names()
    for style in getattr(props, 'cabinet_styles', ()):
        changed += _migrate_by_place(style, 'sheet_material', names,
                                     material_enum_items)
    pulls = pc.get_pull_files() + ['NONE']
    for prop in ('door_pull_selection', 'drawer_pull_selection'):
        changed += _migrate_by_place(props, prop, pulls,
                                     pc.pull_enum_items)
    changed += _migrate_by_place(props, 'crown_profile',
                                 mc.get_profile_files('CROWN'),
                                 mc.profile_enum_items)
    return changed


# Every scene in a file saved by this version carries it (stamped on
# save); a scene without it was saved before, and is read over once on
# load by the steps below, then stamped so it is never read again. Bump
# the version, and gate a new step on it, when a saved setting changes
# meaning again.
DATA_VERSION_KEY = 'hb_closets_data_version'
DATA_VERSION = 2


def _data_version(scene):
    try:
        return int(scene.get(DATA_VERSION_KEY, 0) or 0)
    except (TypeError, ValueError):
        return 0


def keep_countertop_thickness(scene):
    """The Countertop Thickness default went from 1 1/8" to 1 1/4", and a
    default is not saved: a room that never had one typed was drawn at
    1 1/8", so it is given that, and its tops stay where they are.
    Returns how many settings were filled in."""
    from . import const_closets as const, types_closets
    props = getattr(scene, 'hb_closets', None)
    if props is None:
        return 0
    owners = [props] + [o.hb_closet_starter for o in scene.objects
                        if o.get(types_closets.TAG_STARTER_CAGE)]
    changed = 0
    for owner in owners:
        if not owner.is_property_set('countertop_thickness'):
            # Past the update callback: nothing is redrawn.
            owner['countertop_thickness'] = const.COUNTERTOP_THICKNESS_LEGACY
            changed += 1
    return changed


def _saved_file_steps(version):
    """The steps a scene saved at `version` still needs."""
    from . import types_closets
    steps = ()
    if version < 1:
        steps += (migrate_saved_materials, migrate_saved_selections,
                  migrate_frameless_selections,
                  types_closets.migrate_saved_layout)
    if version < 2:
        steps += (keep_countertop_thickness,)
    return steps


@bpy.app.handlers.persistent
def _migrate_materials_load_post(_dummy):
    # A new file (no path - the startup file) has nothing saved to read
    # over: it is only stamped, so its rooms keep the new defaults.
    saved = bool(bpy.data.filepath)
    # Whether the file already uses the new meanings has to be read
    # before the colour step rewrites list places into stable ids.
    from . import types_closets
    types_closets._LOAD_FILE_NEW_FORMAT = (
        types_closets._file_in_new_format() if saved else None)
    try:
        _run_saved_file_steps(saved)
    finally:
        types_closets._LOAD_FILE_NEW_FORMAT = None


def _run_saved_file_steps(saved):
    for scene in bpy.data.scenes:
        if _data_version(scene) >= DATA_VERSION:
            continue
        if saved:
            for migrate in _saved_file_steps(_data_version(scene)):
                try:
                    migrate(scene)
                except Exception:
                    pass
        scene[DATA_VERSION_KEY] = DATA_VERSION


@bpy.app.handlers.persistent
def _stamp_data_version_save_pre(_dummy):
    """Whatever is saved now is saved in the current meaning."""
    for scene in bpy.data.scenes:
        if _data_version(scene) < DATA_VERSION:
            scene[DATA_VERSION_KEY] = DATA_VERSION


def register_handlers():
    if _migrate_materials_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_migrate_materials_load_post)
    if _stamp_data_version_save_pre not in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.append(_stamp_data_version_save_pre)


def unregister_handlers():
    if _migrate_materials_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_migrate_materials_load_post)
    if _stamp_data_version_save_pre in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(_stamp_data_version_save_pre)


def refresh():
    """Drop the caches so a changed library blend re-scans."""
    global _names_cache, _enum_cache, _match_enum_cache
    global _ctop_names_cache, _ctop_enum_cache
    _names_cache = None
    _enum_cache = None
    _match_enum_cache = None
    _ctop_names_cache = None
    _ctop_enum_cache = None


def load_material(name, blend=None):
    """Existing-or-appended material by name; None when unavailable.
    Looks in the materials library unless another blend is named."""
    if not name or name == 'NONE':
        return None
    mat = bpy.data.materials.get(name)
    if mat is None:
        try:
            with bpy.data.libraries.load(blend or MATERIALS_BLEND) as (src,
                                                                       dst):
                if name in src.materials:
                    dst.materials = [name]
        except Exception:
            return None
        mat = bpy.data.materials.get(name)
    if mat is not None and blend == COUNTERTOPS_BLEND:
        box_project_images(mat)
    return mat


# Blend width where box projection meets at a top's edges: enough to hide
# the seam on the 1-1/4" front edge without smearing the top face.
BOX_PROJECTION_BLEND = 0.2


def box_project_images(mat):
    """Countertop materials map their image from object coordinates with
    a flat (top-down) projection, which suits the top face but smears one
    row of pixels up every vertical face - the splash, the front edge and
    the ends show stripes. Box projection reads each face from its own
    side; the top face samples exactly as before. Image nodes fed by a UV
    map are left alone. Safe to call again."""
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    for node in mat.node_tree.nodes:
        if node.type != 'TEX_IMAGE' or node.projection != 'FLAT':
            continue
        if _fed_by_uv(node):
            continue
        node.projection = 'BOX'
        node.projection_blend = BOX_PROJECTION_BLEND


def _fed_by_uv(node, depth=0):
    """True when the node's vector traces back to a UV map (or to the
    texture coordinate node's UV output)."""
    sock = node.inputs.get('Vector')
    if sock is None or not sock.links or depth > 4:
        return False
    link = sock.links[0]
    src = link.from_node
    if src.type == 'UVMAP':
        return True
    if src.type == 'TEX_COORD':
        return link.from_socket.name == 'UV'
    return _fed_by_uv(src, depth + 1)


def load_negative_material():
    """The material a bought part wears. Taken from the bundled blend
    when it holds one by that name, and made here when it does not, so
    a run always has one to hand its covers."""
    mat = load_material(NEGATIVE_MATERIAL)
    if mat is None:
        mat = bpy.data.materials.new(NEGATIVE_MATERIAL)
        mat.use_nodes = True
        mat.diffuse_color = NEGATIVE_MATERIAL_COLOR
        bsdf = mat.node_tree.nodes.get('Principled BSDF')
        if bsdf is not None:
            bsdf.inputs['Base Color'].default_value = (
                NEGATIVE_MATERIAL_COLOR)
    mat[NEGATIVE_MATERIAL_KEY] = True
    return mat


# A misc part's unbanded edges show the bare board core, so what is
# drawn matches what is banded.
CORE_MATERIAL = 'Board Core'
CORE_MATERIAL_COLOR = (0.62, 0.50, 0.34, 1.0)
# Edges a misc part can be banded on, ticked on the part as
# hb_band_<edge> flags (unbanded until chosen).
MISC_BAND_EDGES = ('W1', 'W2', 'L1', 'L2')


def load_core_material():
    """The bare-board material for unbanded edges: the bundled blend's
    when it holds one by that name, otherwise made here."""
    mat = load_material(CORE_MATERIAL)
    if mat is None:
        mat = bpy.data.materials.new(CORE_MATERIAL)
        mat.use_nodes = True
        mat.diffuse_color = CORE_MATERIAL_COLOR
        bsdf = mat.node_tree.nodes.get('Principled BSDF')
        if bsdf is not None:
            bsdf.inputs['Base Color'].default_value = CORE_MATERIAL_COLOR
            bsdf.inputs['Roughness'].default_value = 0.9
    return mat


# Which edges each kind of part is banded on - the same table downstream
# costing charges banding by (and the reference version's
# per-class ebl1/ebl2/ebw1/ebw2), so the model shows
# the banding the shop puts on and the cut list, labels and export
# (which read the edge slots) say the same. L2 is the front edge. A part
# not listed - fronts, tops, purchased rails - is banded all round.
BAND_EDGES = {
    'CLOSET_PANEL': ('L2', 'W1', 'W2'),
    'CLOSET_BOTTOM_SHELF': ('L2',),
    'CLOSET_TOP_SHELF': ('L2',),
    'CLOSET_FIXED_SHELF': ('L2',),
    'CLOSET_ADJ_SHELF': ('L2',),
    # Both long edges: the top shows above the bay's bottom, the bottom
    # wherever the cleat stands clear of what is under it.
    'CLOSET_CLEAT': ('L1', 'L2'),
    'CLOSET_CUBBY_DIVISION': ('L2',),
    'CLOSET_CUBBY_SHELF': ('L2',),
    'CLOSET_BRIDGE_SHELF': ('L2',),
    'CLOSET_COUNTERTOP': ('L1', 'L2', 'W1', 'W2'),
    'CLOSET_BACKSPLASH': ('L1', 'L2', 'W1', 'W2'),
    'CLOSET_APPLIED_BACK': ('L1', 'L2', 'W1', 'W2'),
    'CLOSET_TOE_KICK': (),
    'CLOSET_CENTER_BACK': (),
    'CLOSET_HOOK_CLEAT': ('L1', 'L2', 'W1', 'W2'),
    'CLOSET_FILLER': ('L1', 'W1', 'W2'),
    'CLOSET_DRAWER_STRETCHER': ('L2',),
    'CLOSET_CAPTURED_BACK': (),
    'CLOSET_DIVISION': ('L2',),
    'CLOSET_SLANTED_SHELF': ('L2',),
    'CLOSET_TOP_ACCENT_SHELF': ('L1', 'L2'),
    # The reference banded a continuous top on its front and both ends (Top_Accent_Shelf
    # ebl2, plus ebw1 / ebw2 set by the drop).
    'CLOSET_CONTINUOUS_TOP': ('L2', 'W1', 'W2'),
    'CLOSET_IRONING_BOARD_MOUNT': ('L1', 'L2', 'W1', 'W2'),
    'CLOSET_L_LOCK_SHELF': ('L2',),
    'CLOSET_L_ADJ_SHELF': ('L2',),
}
# Parts with a generic role band as the part they are (downstream
# _ACCESSORY_PART_ROLES / _LOOSE_PART_ROLES).
_ACCESSORY_BAND_ROLES = {
    'Hook Cleat': 'CLOSET_HOOK_CLEAT',
    'Ironing Board Mount': 'CLOSET_IRONING_BOARD_MOUNT',
    'Accessory Shelf': 'CLOSET_FIXED_SHELF',
}
_LOOSE_BAND_ROLES = {
    'BACK': 'CLOSET_CAPTURED_BACK',
    'CLEAT': 'CLOSET_CLEAT',
    'SHELF': 'CLOSET_ADJ_SHELF',
    'L_SHELF': 'CLOSET_L_ADJ_SHELF',
    'COUNTERTOP': 'CLOSET_COUNTERTOP',
}


def _band_role(obj):
    """The kind of part `obj` is banded as."""
    role = obj.get('hb_part_role')
    if obj.get('hb_l_index') is not None:
        if role == 'CLOSET_ADJ_SHELF':
            return 'CLOSET_L_ADJ_SHELF'
        if role in ('CLOSET_FIXED_SHELF', 'CLOSET_TOP_SHELF',
                    'CLOSET_BOTTOM_SHELF'):
            return 'CLOSET_L_LOCK_SHELF'
    elif role == 'CLOSET_ACCESSORY_PART':
        return _ACCESSORY_BAND_ROLES.get(obj.get('hb_acc_part'), role)
    elif role == 'CLOSET_MISC_PART':
        return _LOOSE_BAND_ROLES.get(obj.get('hb_loose_kind'), role)
    return role


def banded_edges(obj):
    """The edges (of W1 W2 L1 L2) a part is banded on, or None for all
    four. A misc part bands the edges ticked on it; any other part what
    its kind always does (BAND_EDGES), but for an edge set by hand."""
    if is_bandable_misc_part(obj):
        return tuple(e for e in MISC_BAND_EDGES if obj.get('hb_band_' + e))
    slab_edges = _slab_band_edges(obj)
    if slab_edges is not None:
        return slab_edges
    edges = _rule_banded_edges(obj)
    if not part_edges.is_changed(obj) or not takes_edge_override(obj):
        return edges
    return tuple(e for e in MISC_BAND_EDGES
                 if (obj.get(part_edges.OVERRIDE_KEY + e)
                     or ('CABINET' if e in edges else 'NONE')) != 'NONE')


def _rule_banded_edges(obj):
    role = _band_role(obj)
    edges = BAND_EDGES.get(role)
    if edges is None:
        return None
    extra = _context_band_edges(obj, role)
    return edges + tuple(e for e in extra if e not in edges)


# ---- Edges set by hand (common.part_edges) ----

EDGE_STATES = (
    ('CABINET', "Banded"),
    ('NONE', "Not Banded"),
)

# Banded by settings of their own, or cut to a shape the four edges
# don't describe.
_NO_EDGE_OVERRIDE = ('CLOSET_COUNTERTOP', 'CLOSET_BACKSPLASH',
                     'CLOSET_L_LOCK_SHELF', 'CLOSET_L_ADJ_SHELF')


def takes_edge_override(obj):
    """A closet board whose edges can be set one by one: not a misc part
    (it has its own ticks), a front, a top or an L shelf."""
    if obj is None or obj.type != 'MESH' or is_bandable_misc_part(obj):
        return False
    role = _band_role(obj)
    return role in BAND_EDGES and role not in _NO_EDGE_OVERRIDE


def edge_state(obj, socket):
    """How one edge is banded, as EDGE_STATES names it."""
    edges = banded_edges(obj)
    return 'CABINET' if edges is None or socket in edges else 'NONE'


def set_edge_state(obj, socket, state):
    """Set one edge by hand and re-band the part. Setting it to what
    its rule gives hands it back to the rule."""
    if (state not in ('CABINET', 'NONE') or socket not in MISC_BAND_EDGES
            or not takes_edge_override(obj)):
        return
    key = part_edges.OVERRIDE_KEY + socket
    usual = 'CABINET' if socket in _rule_banded_edges(obj) else 'NONE'
    if state != usual:
        obj[key] = state
    elif key in obj:
        del obj[key]
    part_edges.stamp_changed(obj)
    # Painted afresh rather than from the band it wears: a part with no
    # edge banded until now wears none.
    from . import types_closets
    if types_closets.find_starter_root(obj) is not None:
        finish_parts([obj])
    else:
        apply_to_part(obj)


def edge_labels(obj):
    """{socket: where it lies in the closet}. A loose part is read by
    what it stands on, its wall."""
    from . import types_closets
    root = types_closets.find_starter_root(obj) or obj.parent
    if root is None:
        return {e: e for e in MISC_BAND_EDGES}
    return part_edges.facing_labels(obj, root)


def _slab_band_edges(obj):
    """The edges that show on a slab countertop set over base cabinets,
    or on one of its splashes: not where a piece meets a wall, another
    top or the top it stands on. L2 is a top's front and a splash's top
    edge, W1 a piece's left end (a side splash's back end). None for any
    other part, a slab over a closet included: it bands as it always
    did."""
    from . import types_closets
    slab = obj
    slot = obj.get(types_closets.PROP_SLAB_SLOT)
    if slot:
        slab = obj.parent
    if not types_closets.is_slab_countertop(slab):
        return None
    over = _slab_edge_overrides(slab, slot)
    if not slab.get(types_closets.PROP_SLAB_SEEDED):
        if not over:
            return None
        edges = MISC_BAND_EDGES
    elif slot in ('LEFT', 'RIGHT'):
        edges = ('L2', 'W2')
    else:
        edges = ('L2',)
        if not slot and not (slab.parent is not None
                             and slab.parent.get('IS_WALL_BP')):
            edges += ('L1',)
        if slab.get('hb_ctop_left_finished'):
            edges += ('W1',)
        if slab.get('hb_ctop_right_finished'):
            edges += ('W2',)
    return tuple(e for e in MISC_BAND_EDGES
                 if (over[e] == 'ON' if e in over else e in edges))


# A slab's edges set by hand, on its settings: (piece, edge) -> the
# setting. The top's L2 is its front, a splash's its top edge; W1 is a
# piece's left end, a side splash's back end.
SLAB_EDGE_SETTINGS = {
    (None, 'L2'): 'edge_front', (None, 'L1'): 'edge_back',
    (None, 'W1'): 'edge_left', (None, 'W2'): 'edge_right',
    ('REAR', 'L2'): 'edge_splash_top', ('REAR', 'L1'): 'edge_splash_bottom',
    ('REAR', 'W1'): 'edge_splash_left', ('REAR', 'W2'): 'edge_splash_right',
    ('LEFT', 'L2'): 'edge_side_splash_top',
    ('RIGHT', 'L2'): 'edge_side_splash_top',
    ('LEFT', 'W2'): 'edge_side_splash_front',
    ('RIGHT', 'W2'): 'edge_side_splash_front',
}


def _slab_edge_overrides(slab, slot):
    """{edge: 'ON' / 'OFF'} for the edges of one piece of a slab set by
    hand; the rest follow where the piece stands."""
    sp = getattr(slab, 'hb_closet_slab', None)
    if sp is None:
        return {}
    out = {}
    for (piece, e), attr in SLAB_EDGE_SETTINGS.items():
        if piece == (slot or None):
            value = getattr(sp, attr, 'AUTO')
            if value in ('ON', 'OFF'):
                out[e] = value
    return out


def _context_band_edges(obj, role):
    """Edges the reference version banded beyond a part's usual ones because
    of where it stands, mapped to HB5's frame - checked
    live on both 2026-10-06 (reference: shelf / panel L1 = back, cleat L1 =
    top; HB5: L1 = back, cleat L2 = top):

    - an island's partitions and its top and bottom shelves show their
      back as well as their front: + the back edge (L1);
    - a cleat in a bay with its bottom removed has nothing under it, so
      its bottom edge shows too: + L1 (reference 'ebl2 = remove_bottom');
    - a cleat under the bays (the run-wide bottom cleat or a support
      cleat) is seen all round: + W1 / W2, both ends."""
    if role in ('CLOSET_PANEL', 'CLOSET_TOP_SHELF', 'CLOSET_BOTTOM_SHELF'):
        cur = obj.parent
        while cur is not None:
            if cur.get('IS_CLOSET_STARTER_CAGE'):
                if 'Island' in str(cur.get('CLASS_NAME', '')):
                    return ('L1',)
                break
            cur = cur.parent
        return ()
    if role == 'CLOSET_CLEAT' and obj.get('hb_part_role') == 'CLOSET_CLEAT':
        bay = obj.parent
        bp = getattr(bay, 'hb_closet_bay', None) if bay is not None else None
        if obj.get('hb_bottom_cleat') or obj.get('hb_bay_cleat'):
            return ('W1', 'W2')
        if bp is not None and bool(getattr(bp, 'remove_bottom', False)):
            return ('L1',)
    return ()


def refresh_banding(obj):
    """Re-band a part in the banding it already wears, for when which
    edges it bands on changes with the layout (a cleat whose bay loses
    its bottom) rather than with a finish. No-op on an unfinished part."""
    from ... import hb_types
    try:
        part = hb_types.GeoNodeCutpart(obj)
        core = bpy.data.materials.get(CORE_MATERIAL)
        edge = None
        for e in MISC_BAND_EDGES:
            mat = part.get_input('Edge ' + e)
            if mat is not None and mat is not core:
                edge = mat
                break
        if edge is not None:
            _set_edges(part, obj, edge)
    except Exception:
        pass


def _set_edges(part, obj, edge):
    """Band the edges `obj` is banded on in `edge`; the rest show the
    bare board core."""
    banded = banded_edges(obj)
    core = load_core_material() if banded is not None \
        and len(banded) < len(MISC_BAND_EDGES) else None
    for e in MISC_BAND_EDGES:
        part.set_input('Edge ' + e,
                       edge if (banded is None or e in banded) else core)


def is_bandable_misc_part(obj):
    """A true misc part - not the loose back / cleat / shelf, which band
    the way the part they stand in for always does."""
    from . import types_closets
    return (obj.get('hb_part_role') == types_closets.PART_ROLE_MISC
            and obj.get('hb_loose_kind', 'MISC') == 'MISC')


def _mapping_variant(mat, suffix, rot_x=0.0, rot_z=0.0):
    """Find-or-create a copy of mat with its texture mapping rotated.
    Materials without a Mapping node (solid colors) have no direction
    and are returned unchanged. The rotation is (re)written on every
    call so stale variants self-repair."""
    if mat is None or not mat.use_nodes:
        return mat
    if not any(n.type == 'MAPPING' for n in mat.node_tree.nodes):
        return mat
    name = mat.name + suffix
    variant = bpy.data.materials.get(name)
    if variant is None:
        variant = mat.copy()
        variant.name = name
    # The colour the variant is cut from: a turned texture is a drawing
    # concern, so cut lists, nests and costing read the sheet by this
    # rather than by the variant's own name ('Dalia GRAIN V').
    variant['hb_base_material'] = mat.get('hb_base_material', mat.name)
    mapping = next((n for n in variant.node_tree.nodes
                    if n.type == 'MAPPING'), None)
    if mapping is not None:
        rotation = mapping.inputs['Rotation'].default_value
        rotation[0] = rot_x
        rotation[2] = rot_z
    return variant


def rotated_variant(mat):
    """Edge variant: grain turned 90 degrees about X so it reads along
    the banding on a cutpart's edge faces."""
    return _mapping_variant(mat, " ROTATED", rot_x=math.radians(90.0))


def vertical_variant(mat):
    """Vertical-grain face variant: the library textures read
    HORIZONTAL as authored, so vertical grain is the 90-degree in-plane
    (about Z) rotation."""
    return _mapping_variant(mat, " GRAIN V", rot_z=math.radians(90.0))


# Which way the grain runs on a drawer front. Doors always run
# vertical, so the only choice to make is the drawer fronts', and a
# single drawer can be turned the other way on its own.
GRAIN_OVERRIDE_ITEMS = [
    ('DEFAULT', "Use Default", "Follow the room's Vertical Grain setting"),
    ('VERTICAL', "Vertical", "Grain runs up the front"),
    ('HORIZONTAL', "Horizontal", "Grain runs across the front"),
]


def front_grain(front_obj, is_drawer):
    """Grain direction for one front.

    Doors always run vertical - the way a tall front is built - so
    there is nothing to look up for them. A drawer front reads the
    nearest thing that has an opinion: its own setting from Drawer
    Options first, then its opening's, then the room's Vertical Grain
    setting. Plain lookup on the way to picking a material, so a
    whole run re-grains in one pass with nothing driven."""
    if not is_drawer:
        return 'VERTICAL'
    try:
        from . import types_closets
    except Exception:
        types_closets = None
    if types_closets is not None:
        own = front_obj.get(types_closets.PROP_FRONT_GRAIN, '')
        if own in ('VERTICAL', 'HORIZONTAL'):
            return own
        try:
            opening = types_closets.find_opening_cage(front_obj)
        except Exception:
            opening = None
        if opening is not None:
            shared = opening.hb_closet_opening.drawer_grain
            if shared in ('VERTICAL', 'HORIZONTAL'):
                return shared
    props = bpy.context.scene.hb_closets
    return ('VERTICAL'
            if getattr(props, 'closet_drawer_vertical_grain', False)
            else 'HORIZONTAL')


def _set_modifier_material(mod, socket_name, mat):
    ng = mod.node_group
    for item in ng.interface.items_tree:
        if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                and item.name == socket_name):
            hb_utils.set_gn_input(mod, item.identifier, mat)
            return


def resolve_front_material(carcass=None):
    """The fronts material: an explicit selection, or the closet
    material when set to Match Closet."""
    props = bpy.context.scene.hb_closets
    if carcass is None:
        carcass = load_material(
            getattr(props, 'closet_material', DEFAULT_MATERIAL))
    selection = getattr(props, 'closet_front_material', MATCH)
    if selection in ('', MATCH):
        return carcass
    return load_material(selection) or carcass


def resolve_countertop_material(carcass=None):
    """The material for tops and their upstands: the countertop
    selection, or the closet material when the run is meant to read as
    one piece. Falls back to the closet material if the selection
    cannot be resolved, so a missing blend leaves a painted top rather
    than a grey one."""
    props = bpy.context.scene.hb_closets
    if carcass is None:
        carcass = load_material(
            getattr(props, 'closet_material', DEFAULT_MATERIAL))
    if getattr(props, 'use_closet_material_for_countertops', False):
        return carcass
    name = getattr(props, 'closet_countertop_material',
                   DEFAULT_COUNTERTOP_MATERIAL)
    return load_material(name, COUNTERTOPS_BLEND) or carcass


def slab_countertop_material(slab, carcass=None):
    """The laminate a slab countertop is cut from. One set over base
    cabinets takes the countertop Options' Material; with that As Picked
    it keeps the one it was given, if any. Any other slab follows the
    closets' countertop material."""
    from . import types_closets
    if slab.get(types_closets.PROP_SLAB_SEEDED):
        name = getattr(bpy.context.scene.hb_frameless,
                       'countertop_material', '')
        if not name or name == 'KEEP':
            name = slab.get(types_closets.PROP_SLAB_MATERIAL, '')
        if name in get_countertop_material_names():
            mat = load_material(name, COUNTERTOPS_BLEND)
            if mat is not None:
                return mat
    return resolve_countertop_material(carcass)


def door_panel_type(front_obj):
    """The panel a door shows: its own panel when one was set on it,
    else the room's panel type."""
    from . import types_closets
    own = front_obj.get(types_closets.PROP_FRONT_PANEL, '')
    if own in {key for key, _label, _desc in PANEL_TYPES}:
        return own
    return getattr(bpy.context.scene.hb_closets, 'closet_panel_type',
                   'Vertical Grain')


def apply_front_member_materials(front_obj, is_drawer, front_mat=None,
                                 carcass_mat=None):
    """Grain-correct materials on a styled front's Door Style modifier:
    stiles (vertical members) carry vertical grain, rails horizontal,
    and the panel follows the front's grain setting. The textures read
    along the part's length, so which material reads vertical depends
    on the way the front is cut: a length-up front (see fronts_closets)
    reads the plain material up itself and the rotated variant across,
    a length-across front the reverse. No-op for slab fronts (no
    modifier).

    The wood panel is cut in the closet colour, not the front colour -
    the reference's door and drawer front panel material was the closet surface
    material whatever the fronts were in."""
    mod = next((m for m in front_obj.modifiers
                if m.type == 'NODES' and 'Door Style' in m.name), None)
    if mod is None or mod.node_group is None:
        return
    props = bpy.context.scene.hb_closets
    if front_mat is None:
        front_mat = resolve_front_material()
    if front_mat is None:
        return
    rotated = vertical_variant(front_mat)
    if front_obj.get('hb_front_length_up'):
        vert_mat, horiz_mat = front_mat, rotated
    else:
        vert_mat, horiz_mat = rotated, front_mat
    if carcass_mat is None:
        carcass_mat = load_material(
            getattr(props, 'closet_material', DEFAULT_MATERIAL))
    if carcass_mat is None:
        carcass_mat = front_mat
    if carcass_mat is front_mat:
        p_vert, p_horiz = vert_mat, horiz_mat
    elif front_obj.get('hb_front_length_up'):
        p_vert, p_horiz = carcass_mat, vertical_variant(carcass_mat)
    else:
        p_vert, p_horiz = vertical_variant(carcass_mat), carcass_mat
    grain = front_grain(front_obj, is_drawer)
    panel = p_horiz if grain == 'HORIZONTAL' else p_vert
    # Panel type: glass selections replace the wood panel, on drawer
    # and hamper fronts as on doors (reference assign_door_style gave every
    # styled front the room's panel type). Clear Glass reuses the shared
    # generated door-panel glass (Glass BSDF + Transparent mix - the
    # library's plain glass material doesn't read as glass in render);
    # Mirror / Frosted come from the materials library. The tag lets
    # the 2D layer hatch glass panels later.
    is_glass = False
    panel_type = door_panel_type(front_obj)
    if panel_type != 'Vertical Grain':
        glass = None
        if panel_type == 'Clear Glass':
            try:
                from ..face_frame.props_hb_face_frame import (
                    Face_Frame_Cabinet_Style)
                glass = (Face_Frame_Cabinet_Style
                         ._get_glass_panel_material())
            except Exception:
                glass = None
        if glass is None:
            glass = load_material(panel_type)
        if glass is not None:
            panel = glass
            is_glass = True
    front_obj['hb_panel_type'] = panel_type
    front_obj['IS_PREP_FOR_GLASS'] = is_glass
    _set_modifier_material(mod, 'Stile Material', vert_mat)
    _set_modifier_material(mod, 'Rail Material', horiz_mat)
    _set_modifier_material(mod, 'Panel Material', panel)
    front_obj.update_tag()


# Colours whose edgebanding is not made in 3mm (the reference's
# "Edgebanding Color not available in 3mm" warning on Door Edgebanding).
NO_3MM_EDGE_COLORS = ('Cannes', 'Cosmos', 'Finesse', 'Novablack', 'Pietra',
                      'Samadhi', 'Canvas', 'Sheer Linen', 'Dalia')


# Colours not made as five-piece doors (the reference's "Material Color
# not available for 5 Piece Doors").
NO_5PIECE_COLORS = ('Cannes', 'Cosmos', 'Finesse', 'Novablack', 'Pietra',
                    'Samadhi')


def front_color_name(props):
    """Name of the colour the fronts are made in (the Front Material
    selection, through Match to the closet colour)."""
    closet = getattr(props, 'closet_material', '') or DEFAULT_MATERIAL
    front = getattr(props, 'closet_front_material', MATCH)
    return closet if front in ('', MATCH) else front


def front_edge_color_name(props):
    """Name of the colour the fronts are banded in (the Front Edgebanding
    selection, through Match to the fronts and then the closet colour),
    read from the selections alone - safe to call while drawing."""
    closet = getattr(props, 'closet_material', '') or DEFAULT_MATERIAL
    front = getattr(props, 'closet_front_material', MATCH)
    if front in ('', MATCH):
        front = closet
    edge = getattr(props, 'closet_front_edge_material', MATCH)
    return front if edge in ('', MATCH) else edge


def front_edge_lacks_3mm(props):
    """True when the fronts are set to 3mm banding in a colour that has
    none."""
    return (getattr(props, 'closet_door_edgeband', '1MM') == '3MM'
            and front_edge_color_name(props) in NO_3MM_EDGE_COLORS)


def _resolve_edge_base(prop_name, fallback):
    """Edgebanding base material for one of the edge dropdowns: an
    explicit selection, or `fallback` (the matching surface material)
    when set to Match."""
    selection = getattr(bpy.context.scene.hb_closets, prop_name, MATCH)
    if selection in ('', MATCH):
        return fallback
    return load_material(selection) or fallback


def opening_color(saved):
    """A saved opening colour resolved to a current choice: a material
    in the library, or ROOM_COLOR for blank or anything no longer
    offered."""
    return saved if saved and saved in get_material_names() else ROOM_COLOR


def opening_color_items():
    """Choices for an opening's own colour: the room's first, then the
    library materials."""
    return ([(ROOM_COLOR, "Room Color")]
            + [(name, name) for name in get_material_names()])


def _opening_accent(obj, is_front, cache):
    """The material an opening of its own colour gives one of its
    parts, or None when the part follows the room. A shelf or divider
    counts only when it stands inside the opening; a front belongs to
    the opening it closes wherever it hangs."""
    from . import types_closets
    opening = None
    if is_front:
        try:
            opening = types_closets.find_opening_cage(obj)
        except Exception:
            opening = None
    else:
        current = obj.parent
        while current is not None:
            if current.get(types_closets.TAG_OPENING_CAGE):
                opening = current
                break
            current = current.parent
    if opening is None:
        return None
    key = opening.name
    if key not in cache:
        name = opening_color(getattr(
            getattr(opening, 'hb_closet_opening', None),
            'accent_material', ''))
        cache[key] = (None if name == ROOM_COLOR else load_material(name))
    return cache[key]


def _fence_finish(fence_obj, cache):
    """Metal finish for one shoe fence, looked up through the opening
    that owns its shelf stack and cached per opening."""
    from . import types_closets
    opening = types_closets.find_opening_cage(fence_obj)
    if opening is None:
        return None
    key = opening.name
    if key not in cache:
        cache[key] = types_closets.shoe_fence_material(
            opening.hb_closet_opening.slant_color)
    return cache[key]


def apply_to_starter(root, carcass_name=None, front_name=None):
    """Assign the selected materials to every cutpart under a starter:
    fronts (door/drawer/hamper) get the fronts material (Match Closet
    follows the closet material) oriented by the grain the front
    resolves to - vertical on doors, and on drawer fronts whatever the
    room's Vertical Grain setting says unless that drawer carries a
    direction of its own. The library textures read horizontal as
    authored, so VERTICAL is the rotated in-plane variant.
    Tops and their upstands
    get the countertop selection. Everything else gets the closet
    material. Edge slots take the edgebanding selections (Match
    = the surface material) as their X-rotated variant so grain reads
    along the banding; styled fronts additionally get per-member
    modifier materials. Non-cutpart meshes (cages, rods, pulls, drawer
    boxes without slots) are skipped by the per-part exception guard.
    Returns True when anything could be applied - callers fall back to
    the cabinet-style finish on False.
    """
    return _finish(root.children_recursive, carcass_name, front_name)


def finish_parts(objs):
    """Give parts just built the room's finish, each the way
    apply_to_starter finishes its role - so a part has its material
    from the moment it is added, whatever added it."""
    return _finish(objs)


def _finish(objs, carcass_name=None, front_name=None):
    from ... import hb_types
    from . import types_closets
    props = bpy.context.scene.hb_closets
    if carcass_name is None:
        carcass_name = getattr(props, 'closet_material',
                               DEFAULT_MATERIAL)
    carcass = load_material(carcass_name)
    if front_name is None:
        front = resolve_front_material(carcass)
    else:
        front = (carcass if front_name in ('', MATCH)
                 else load_material(front_name) or carcass)
    if carcass is None and front is None:
        return False
    carcass_edge = rotated_variant(
        _resolve_edge_base('closet_edge_material', carcass))
    front_edge = rotated_variant(
        _resolve_edge_base('closet_front_edge_material', front))
    front_v = vertical_variant(front)
    role_door = types_closets.PART_ROLE_DOOR
    role_drawer = types_closets.PART_ROLE_DRAWER_FRONT
    role_fence = types_closets.PART_ROLE_SHOE_FENCE
    role_cover = types_closets.PART_ROLE_HANG_RAIL_COVER
    # A top and its upstands are one surface, banded all the way round
    # in the same material.
    ctop_roles = (types_closets.PART_ROLE_COUNTERTOP,
                  types_closets.PART_ROLE_BACKSPLASH)
    ctop = resolve_countertop_material(carcass)
    ctop_edge = rotated_variant(ctop)
    fence_cache = {}
    accent_cache = {}
    for child in objs:
        if child.get('IS_CLOSET_MOLDING') and child.type == 'CURVE':
            # Molding is cut in the closet colour and follows it when the
            # colour changes (reference update_closet_material_in_room).
            if carcass is not None:
                mats = child.data.materials
                if not mats:
                    mats.append(carcass)
                elif mats[0] is not carcass:
                    mats[0] = carcass
            continue
        if child.type != 'MESH':
            continue
        role = child.get('hb_part_role')
        part_front = front
        if child.get('hb_drawer_box_type'):
            # A box's finish is its system's, whatever the room's
            # colour (a Metabox's bottom and back are White board).
            from . import drawer_boxes_closets
            drawer_boxes_closets.style_box(
                hb_types.GeoNodeObject(child), child['hb_drawer_box_type'])
            continue
        if role == types_closets.PART_ROLE_ACCESSORY_BLOCK:
            # A stand-in for something missing. It is meant to look
            # nothing like the room, so it keeps its red.
            continue
        if role == types_closets.PART_ROLE_ACCESSORY_MODEL:
            # A bought accessory arrives already finished, in whatever
            # it was ordered in. Painting it the closet material would
            # be wrong twice over - it is not a sheet good, and its
            # finish is a line on the order.
            continue
        if role == role_drawer and child.get('hb_accessory_front'):
            # An ironing board front is a closet part, not one of the
            # fronts: the reference painted it in the closet colour and band.
            mat, edge = carcass, carcass_edge
            accent = _opening_accent(child, True, accent_cache)
            if accent is not None:
                mat, edge = accent, rotated_variant(accent)
        elif role in (role_door, role_drawer):
            # Grain is worked out per front rather than once for the
            # run, so a drawer turned the other way gets the rotated
            # material while its neighbours do not.
            #
            # The library textures read along the part's length. A
            # front cut length-up already has its length running up
            # it, so vertical grain is the plain material there and
            # the rotated one is what turns it sideways.
            want = front_grain(child, role == role_drawer)
            # An opening of its own colour takes its fronts with it,
            # banded in the same.
            accent = _opening_accent(child, True, accent_cache)
            if accent is not None:
                part_front = accent
                plain, turned = accent, vertical_variant(accent)
                edge = rotated_variant(accent)
            else:
                plain, turned = front, front_v
                edge = front_edge
            if child.get('hb_front_length_up'):
                mat = plain if want == 'VERTICAL' else turned
            else:
                mat = turned if want == 'VERTICAL' else plain
        elif (role in ctop_roles
              or types_closets.is_slab_countertop(child)):
            # A slab top carries a loose part's role.
            mat, edge = ctop, ctop_edge
        elif role == role_fence:
            # A purchased metal rail. It takes the finish chosen for its
            # shelf stack rather than the closet material, and it is one
            # material all the way round, so the edge slots match the
            # surfaces. An unresolvable finish leaves the part alone
            # instead of painting it like a panel.
            mat = _fence_finish(child, fence_cache)
            if mat is None:
                continue
            edge = mat
        elif role in (role_cover, types_closets.PART_ROLE_HANG_RAIL):
            # A bought rail or the clip cover over its end - hardware,
            # not a sheet part. Its material is what says so, and it is
            # the same all the way round - there is no banding on a part
            # that never sees a sheet.
            mat = load_negative_material()
            edge = mat
        elif role == types_closets.PART_ROLE_BATTEN:
            # Stock bought in the closet colour, the same all round
            # rather than banded (reference Batten: the surface material
            # on all four edges).
            mat, edge = carcass, rotated_variant(carcass)
        else:
            mat, edge = carcass, carcass_edge
            # The shelves and dividers standing in an opening of its
            # own colour are cut and banded in it.
            accent = _opening_accent(child, False, accent_cache)
            if accent is not None:
                mat, edge = accent, rotated_variant(accent)
        if mat is None:
            continue
        part = hb_types.GeoNodeCutpart(child)
        try:
            part.set_input('Top Surface', mat)
            part.set_input('Bottom Surface', mat)
            # Unbanded edges show the bare board core.
            _set_edges(part, child, edge)
        except Exception:
            continue
        if role in (role_door, role_drawer):
            apply_front_member_materials(child, role == role_drawer,
                                         front_mat=part_front,
                                         carcass_mat=carcass)
    return True


def apply_to_part(obj, carcass_name=None):
    """Assign the closet material and its edgebanding to one loose part
    standing outside a starter, so a part dropped on its own reads the
    same as the run beside it. Returns True when it took.
    """
    from ... import hb_types
    from . import types_closets
    props = bpy.context.scene.hb_closets
    if carcass_name is None:
        carcass_name = getattr(props, 'closet_material', DEFAULT_MATERIAL)
    carcass = load_material(carcass_name)
    if carcass is None:
        return False
    if types_closets.is_slab_countertop(obj):
        # A slab is the countertop laminate all the way round, and so
        # are its splashes - one board, banded in itself.
        ctop = slab_countertop_material(obj, carcass)
        edge = rotated_variant(ctop)
        for part_obj in [obj] + [c for c in obj.children
                                 if c.get('hb_part_role')
                                 == types_closets.PART_ROLE_BACKSPLASH]:
            try:
                part = hb_types.GeoNodeCutpart(part_obj)
                part.set_input('Top Surface', ctop)
                part.set_input('Bottom Surface', ctop)
                # Unbanded edges show the bare board core.
                _set_edges(part, part_obj, edge)
            except Exception:
                continue
        return True
    edge = rotated_variant(
        _resolve_edge_base('closet_edge_material', carcass))
    try:
        part = hb_types.GeoNodeCutpart(obj)
        part.set_input('Top Surface', carcass)
        part.set_input('Bottom Surface', carcass)
        # Unbanded edges show the bare board core.
        _set_edges(part, obj, edge)
    except Exception:
        return False
    return True


def update_drawer_grain(self=None, context=None):
    """Room Vertical Grain update: a drawer front's grain decides which
    way it is CUT (length up for vertical), not only how it is painted,
    so every starter is laid out again before it is re-finished."""
    scene = getattr(context, 'scene', None) or bpy.context.scene
    from . import types_closets
    for obj in list(scene.objects):
        if obj.get(types_closets.TAG_STARTER_CAGE):
            types_closets.recalculate_closet_starter(obj)
    update_room(self, context)


def update_room(self=None, context=None):
    """Dropdown update callback: re-apply to every starter in the
    scene, and to any loose part standing on its own outside one."""
    scene = getattr(context, 'scene', None) or bpy.context.scene
    from . import types_closets
    for obj in scene.objects:
        if obj.get(types_closets.TAG_STARTER_CAGE):
            apply_to_starter(obj)
        elif obj.get('hb_part_role') in (
                types_closets.PART_ROLE_MISC,
                types_closets.PART_ROLE_CONTINUOUS_TOP):
            apply_to_part(obj)
    try:
        from . import fronts_closets
        fronts_closets.refresh_color_warnings(scene)
    except Exception:
        pass
