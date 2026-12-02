"""Closet pull (handle) selection.

Handles live as .blend files under assets/handles/ with matching .png
thumbnails; one scene-level selection covers every closet front (doors,
drawers, hampers), with a finish dropdown that swaps the material on
the shared pull mesh. Pull instances link the SAME mesh data, so both a
pull swap and a finish change propagate to every closet in the room
through one recalculate pass (update_room).

Same mechanism family as materials_closets: folder scan -> cached enum
items (with thumbnail icons) -> append-on-first-use. The finish
materials come from assets/materials/accessory_finishes.blend.
"""
import os
import bpy

# Shared asset convention (origin at mounting-face center, bar along X);
# the length helper is library-agnostic, so reuse it.
from ..face_frame.pulls import pull_length  # noqa: F401  (re-exported)
from ...units import inch


HANDLES_DIR = os.path.join(os.path.dirname(__file__), 'assets', 'handles')
FINISHES_BLEND = os.path.join(os.path.dirname(__file__), 'assets',
                              'materials', 'accessory_finishes.blend')

PULL_FINISHES = [
    ('Black', "Black", ""),
    ('Matte Aluminum', "Matte Aluminum", ""),
    ('Matte Gold', "Matte Gold", ""),
    ('Matte Nickel', "Matte Nickel", ""),
    ('Polished Chrome', "Polished Chrome", ""),
    ('Slate', "Slate", ""),
]

ROD_FINISHES = [
    ('Black', "Black", ""),
    ('Matte Aluminum', "Matte Aluminum", ""),
    ('Matte Gold', "Matte Gold", ""),
    ('Matte Nickel', "Matte Nickel", ""),
    ('Polished Chrome', "Polished Chrome", ""),
    ('Slate Graphite', "Slate Graphite", ""),
]

ROD_TYPES = [
    ('OVAL', "Signature", "Oval profile"),
    ('ROUND', "Round", "Round profile"),
]

# ---------------------------------------------------------------------------
# Display hangers: three per rod (ends + center), instancing a model
# from assets/hangers/. Instances share the model's mesh data, so a
# model swap updates every rod in the room in one write.
# ---------------------------------------------------------------------------
HANGERS_DIR = os.path.join(os.path.dirname(__file__), 'assets', 'hangers')
DEFAULT_HANGER = 'Hanger Model.blend'
TAG_HANGER = 'IS_CLOSET_HANGER'
_HANGER_END_OFFSET = inch(6.0)
# Shortest rod that still carries hangers. A rod in a narrow section
# draws its end hangers closer in rather than going bare.
_HANGER_MIN_ROD = inch(4.0)


def user_hangers_dir(create=False):
    """User-installed hanger models. Only the bare hanger ships with
    the library; the clothes models install as a downloadable pack
    (Install Model Pack button) into the extension's user data folder,
    so they never live in the repo."""
    root = bpy.utils.extension_path_user(
        '.'.join(__package__.split('.')[:3]), path='user_data',
        create=create)
    d = os.path.join(root, 'hangers')
    if create:
        os.makedirs(d, exist_ok=True)
    return d


# The models a companion add-on offers. Hangers are product assets
# like the accessory models are, so they are asked for through the
# same door rather than carried here: the host registers where its
# models are and this library reads them without knowing what the host
# is or whether it is there at all.
HANGER_HOST = 'closet_hanger'


def _host_hanger_dirs():
    """Folders a host add-on is offering hanger models from."""
    try:
        from ... import accessory_registry
    except Exception:
        return ()
    out = []
    for item in accessory_registry.get_items(HANGER_HOST):
        folder = (item or {}).get('folder')
        if folder and os.path.isdir(folder):
            out.append(folder)
    return tuple(out)


def more_models_operator():
    """The operator a host add-on offers for getting more hanger models
    (its own download dialog, say), or None."""
    try:
        from ... import accessory_registry
    except Exception:
        return None
    for item in accessory_registry.get_items(HANGER_HOST):
        idname = (item or {}).get('more_models_operator')
        if idname:
            return idname
    return None


def hanger_dirs():
    """Everywhere a hanger model can come from, in the order a name
    clash is settled: what ships with the library, then what a host
    add-on offers, then what the person installed themselves."""
    return (HANGERS_DIR,) + _host_hanger_dirs() + (user_hangers_dir(),)


def _hanger_path(filename):
    """Resolve a hanger blend across everywhere they come from (the
    first folder wins on a name clash)."""
    for folder in hanger_dirs():
        p = os.path.join(folder, filename)
        if os.path.exists(p):
            return p
    return None

_hanger_enum_cache = None
_hanger_override_enum_cache = None


def clear_hanger_cache():
    """Forget what models are about. Asked for when a host add-on
    registers after this library has already looked - otherwise the
    dropdown would keep showing the one hanger that ships here."""
    global _hanger_enum_cache, _hanger_override_enum_cache
    _hanger_enum_cache = None
    _hanger_override_enum_cache = None
    _hanger_models.clear()
    _hanger_drops.clear()
# One loaded source object per model file (several can be live at once
# when hangers carry per-object overrides).
_hanger_models = {}
# Garment drop length per model file (measured from the mesh, cached).
_hanger_drops = {}


def get_hanger_files():
    """Sorted hanger model blends from everywhere they come from, the
    bare hanger hoisted first (= dynamic-enum default)."""
    names = set()
    for folder in hanger_dirs():
        if os.path.isdir(folder):
            names.update(f for f in os.listdir(folder)
                         if f.lower().endswith('.blend'))
    files = sorted(names)
    if DEFAULT_HANGER in files:
        files.remove(DEFAULT_HANGER)
        files.insert(0, DEFAULT_HANGER)
    return files


def hanger_enum_items(self, context):
    """Numbered by name (materials_closets.stable_numbers) so a hanger
    model installed later does not move what a file saved."""
    global _hanger_enum_cache
    if _hanger_enum_cache is None:
        from .materials_closets import stable_numbers
        files = get_hanger_files()
        nums = stable_numbers(files + ['NONE'], DEFAULT_HANGER)
        items = [(f, os.path.splitext(f)[0], "", 'NONE', n)
                 for f, n in zip(files, nums)]
        items.append(('NONE', "None", "No hangers", 'NONE', nums[-1]))
        _hanger_enum_cache = items
    return _hanger_enum_cache


def hanger_override_enum_items(self, context):
    """Items for the per-hanger right-click override: Room Default
    first (follow the scene Hangers option), then the models."""
    global _hanger_override_enum_cache
    if _hanger_override_enum_cache is None:
        from .materials_closets import stable_numbers
        files = get_hanger_files()
        items = [('SCENE', "Room Default",
                  "Follow the Hangers option in the sidebar", 'NONE', 0)]
        items += [(f, os.path.splitext(f)[0], "", 'NONE', n)
                  for f, n in zip(files, stable_numbers(files))]
        _hanger_override_enum_cache = items
    return _hanger_override_enum_cache


def resolve_hanger_object(selection):
    """Loaded source object for a hanger model (one cache slot per
    model - overrides can keep several live at once). None for NONE /
    missing assets."""
    if not selection or selection == 'NONE':
        return None
    cached = _hanger_models.get(selection)
    if cached is not None:
        try:
            cached.name
            return cached
        except ReferenceError:
            pass
    path = _hanger_path(selection)
    if path is None:
        return None
    try:
        with bpy.data.libraries.load(path) as (src, dst):
            dst.objects = list(src.objects)
    except Exception:
        return None
    obj = next((o for o in dst.objects if o is not None), None)
    if obj is None:
        return None
    _hanger_models[selection] = obj
    return obj


def hanger_drop_length(selection):
    """How far a model's garment hangs below the rod, measured from the
    mesh (origin sits at the rod hook; the drop is the extent below
    it). Cached per model file."""
    drop = _hanger_drops.get(selection)
    if drop is not None:
        return drop
    obj = resolve_hanger_object(selection)
    if obj is None or obj.data is None or not len(obj.data.vertices):
        drop = 0.0
    else:
        drop = max(0.0, -min(v.co.z for v in obj.data.vertices))
    _hanger_drops[selection] = drop
    return drop


def hangers_that_fit(clearance):
    """Model files whose garment clears the space below a rod (with a
    little air). Long dresses/coats only qualify in long-hang sections;
    everything falls back to the shortest model so a very low rod still
    gets SOMETHING on it."""
    files = get_hanger_files()
    limit = clearance - inch(0.5)
    fits = [f for f in files if hanger_drop_length(f) <= limit]
    if fits:
        return fits
    shortest = min(files, key=hanger_drop_length, default=None)
    return [shortest] if shortest else []


def reconcile_rod_hangers(rod_obj, rod_length, allow=True):
    """Create/remove/refresh the three display hangers on one rod
    (called from the rod layout every recalc). Hangers parent to the
    rod at 6" in from each end plus the center, hanging in the rod's
    local frame the way the models were authored. On a rod too short
    for the 6" offsets the end hangers come in to a quarter of its
    length; only a stub rod and the None selection carry none.

    An opening set to leave its hangers off passes allow=False, which
    also takes off any that are already hanging there.

    A hanger can carry a per-object model override (hb_hanger_model,
    set from its right-click menu); overridden hangers keep their model
    when the room selection changes."""
    existing = [c for c in rod_obj.children if c.get(TAG_HANGER)]
    # Placement previews carry no hangers - the preview rod is deleted
    # on every commit/cancel and its hangers would be left behind.
    if rod_obj.get('hb_preview'):
        for c in existing:
            bpy.data.objects.remove(c, do_unlink=True)
        return
    selection = getattr(bpy.context.scene.hb_closets,
                        'closet_hanger_model', DEFAULT_HANGER)
    show = (allow and selection and selection != 'NONE'
            and rod_length > _HANGER_MIN_ROD)
    model = resolve_hanger_object(selection) if show else None
    if model is None:
        for c in existing:
            bpy.data.objects.remove(c, do_unlink=True)
        return
    while len(existing) > 3:
        bpy.data.objects.remove(existing.pop(), do_unlink=True)
    while len(existing) < 3:
        o = bpy.data.objects.new('Hanger', model.data)
        try:
            bpy.context.scene.collection.objects.link(o)
        except RuntimeError:
            pass
        o.parent = rod_obj
        o[TAG_HANGER] = True
        o['MENU_ID'] = 'HOME_BUILDER_MT_closet_hanger_commands'
        existing.append(o)
    end = (_HANGER_END_OFFSET
           if rod_length > 2.0 * _HANGER_END_OFFSET + inch(2.0)
           else rod_length / 4.0)
    xs = (end, rod_length / 2.0, rod_length - end)
    for o, x in zip(existing, xs):
        override = o.get('hb_hanger_model', '')
        m = resolve_hanger_object(override) if override else None
        if m is None:
            m = model
        if o.data is not m.data:
            o.data = m.data
        if not o.get('MENU_ID'):
            o['MENU_ID'] = 'HOME_BUILDER_MT_closet_hanger_commands'
        o.location = (x, 0.0, 0.0)
        o.rotation_euler = (0.0, 0.0, 0.0)

_enum_cache = None
# One loaded source object per selection; instances share its mesh data.
# Keyed by selection: doors, drawers and single fronts can each use a
# different pull, so a single slot would reload the file on every swap.
_pull_cache = {}
_drawer_enum_cache = None
_front_enum_cache = None

# Drawer pull / per-front pull choices that defer to something else.
SAME_AS_DOORS = 'SAME'
FOLLOW_ROOM = 'FOLLOW'


DEFAULT_PULL = 'CLASSIC 96.blend'
CUSTOM_PULL = 'CUSTOM'


def get_pull_files():
    """Sorted .blend filenames in the handles folder, with the standard
    handle hoisted to the front - a dynamic enum defaults to its first
    item, so this doubles as the dropdown default."""
    if not os.path.isdir(HANDLES_DIR):
        return []
    files = sorted(f for f in os.listdir(HANDLES_DIR)
                   if f.lower().endswith('.blend'))
    if DEFAULT_PULL in files:
        files.remove(DEFAULT_PULL)
        files.insert(0, DEFAULT_PULL)
    return files


def _thumb_icon(stem):
    """Icon id for a handle thumbnail, cached in the shared closets
    preview collection (props_closets owns its lifetime)."""
    from . import props_closets
    pcoll = props_closets.get_starter_previews()
    key = f'pull_{stem}'
    if key in pcoll:
        return pcoll[key].icon_id
    path = os.path.join(HANDLES_DIR, stem + '.png')
    if os.path.exists(path):
        return pcoll.load(key, path, 'IMAGE').icon_id
    return 0


def pull_enum_items(self, context):
    """Dropdown items: every handle (thumbnail icon inline), None last
    so pulls are on by default (mirrors the cabinet pulls convention).
    Cached module-level - dynamic-enum string-lifetime gotcha."""
    global _enum_cache
    if _enum_cache is None:
        _enum_cache = _handle_items(None)
    return _enum_cache


def _handle_items(lead):
    """Every handle, then None and Custom, numbered by name rather than
    place (materials_closets.stable_numbers): a file stores this enum by
    number, so adding a handle file must not move what it saved. `lead`
    is the item a per-front or drawer list starts with, at 0; without
    one the standard handle has 0, the dropdown's default."""
    from .materials_closets import stable_numbers
    files = get_pull_files()
    nums = stable_numbers(files + ['NONE'],
                          None if lead else DEFAULT_PULL)
    items = [lead] if lead else []
    for fname, num in zip(files, nums):
        stem = os.path.splitext(fname)[0]
        items.append((fname, stem, "", _thumb_icon(stem), num))
    items.append(('NONE', "None", "No pulls", 'X', nums[-1]))
    # Numbered clear of the handle files and their stable numbers, as it
    # always was.
    items.append((CUSTOM_PULL, "Custom",
                  "A plain bar pull at the size typed below",
                  'MODIFIER', 1000))
    return items


def drawer_pull_enum_items(self, context):
    """Drawer pull dropdown: Same as Doors first (number 0, so files
    saved before this setting existed read as Same), then every
    handle."""
    global _drawer_enum_cache
    if _drawer_enum_cache is None:
        _drawer_enum_cache = _handle_items(
            (SAME_AS_DOORS, "Same as Doors",
             "Drawer fronts use the door pull", 'LINKED', 0))
    return _drawer_enum_cache


def front_pull_enum_items(self, context):
    """Per-front pull dropdown: Follow The Room, then every handle."""
    global _front_enum_cache
    if _front_enum_cache is None:
        _front_enum_cache = _handle_items(
            (FOLLOW_ROOM, "Follow The Room",
             "Use the room's door or drawer pull", 'LINKED', 0))
    return _front_enum_cache


# A machining add-on that owns the pull drilling choice registers a
# function here, scene -> True when the room is set to go out with no
# pulls at all (set_pulls_off_provider). With none registered, pulls are
# on.
_pulls_off_provider = None


def set_pulls_off_provider(fn):
    """Register (or clear, with None) the function that says whether a
    scene's pulls are switched off by its pull drilling choice."""
    global _pulls_off_provider
    _pulls_off_provider = fn


def pulls_off_for_room(scene=None):
    """True when the room's pull drilling is No Pull No Drill: the job
    goes out with no pulls at all, so none are drawn (or costed, which
    counts the pull objects) - the reference version's 'Turn Off Pulls' on
    every front. The choice lives with whatever machining add-on
    registered itself (set_pulls_off_provider); without one pulls are
    on."""
    if _pulls_off_provider is None:
        return False
    scene = scene or bpy.context.scene
    try:
        return bool(_pulls_off_provider(scene))
    except Exception:
        return False


def selection_for(kind, front=None):
    """Pull selection for a front: its own pull when one was set on
    it, else the room's drawer pull for drawer fronts (unless that is
    Same as Doors), else the room's door pull."""
    from . import types_closets
    if front is not None:
        own = front.get(types_closets.PROP_FRONT_PULL)
        if own:
            return own
    cp = bpy.context.scene.hb_closets
    if kind == 'drawer':
        drawer = getattr(cp, 'closet_drawer_pull', SAME_AS_DOORS)
        if drawer and drawer != SAME_AS_DOORS:
            return drawer
    return getattr(cp, 'closet_pull', DEFAULT_PULL)


def refresh():
    global _enum_cache, _hanger_enum_cache, _hanger_override_enum_cache
    global _drawer_enum_cache, _front_enum_cache
    _enum_cache = None
    _drawer_enum_cache = None
    _front_enum_cache = None
    _pull_cache.clear()
    _hanger_enum_cache = None
    _hanger_override_enum_cache = None
    _hanger_models.clear()
    _hanger_drops.clear()


def load_finish_material(name):
    """Existing-or-appended finish material by name; None if missing."""
    if not name:
        return None
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    try:
        with bpy.data.libraries.load(FINISHES_BLEND) as (src, dst):
            if name in src.materials:
                dst.materials = [name]
    except Exception:
        return None
    return bpy.data.materials.get(name)


def _apply_finish_to_pull(pull_obj, finish=None):
    """Swap the shared pull mesh's material to the selected finish.
    Instances link this mesh data, so the whole room follows."""
    if finish is None:
        finish = getattr(bpy.context.scene.hb_closets,
                         'closet_pull_finish', 'Polished Chrome')
    mat = load_finish_material(finish)
    if mat is None or pull_obj.data is None:
        return
    mats = pull_obj.data.materials
    if len(mats) == 1 and mats[0] is mat:
        return
    mats.clear()
    mats.append(mat)


def is_edge_pull(stem):
    """An ELITE pull is an edge pull: it rides the top edge of a drawer
    front rather than its face (the reference put an ELITE pick's drawer pulls on
    the top edge - Drawer Vertical 0, not centered)."""
    return str(stem or '').upper().startswith('ELITE')


def current_pull_stem(selection=None):
    """Display name of a pull selection (file stem); the room's door
    pull when none is given."""
    if selection is None:
        selection = getattr(bpy.context.scene.hb_closets,
                            'closet_pull', DEFAULT_PULL)
    if not selection or selection == 'NONE':
        return ''
    if selection == CUSTOM_PULL:
        return "CUSTOM %g" % round(_custom_pull_size() * 1000.0, 1)
    return os.path.splitext(selection)[0]


def _custom_pull_size():
    """Typed center to center of the custom pull, in meters."""
    return max(float(getattr(bpy.context.scene.hb_closets,
                             'closet_custom_pull_size', 0.096)), 0.01)


def _build_custom_pull(mesh, center_to_center):
    """A plain bar pull in the handle assets' space: centered on the
    origin, bar along X, standing off the front along -Y. Two square
    posts at the hole centers carry a bar that runs a little past
    them."""
    import bmesh
    post = 0.01
    stand_off = 0.028
    overhang = 0.011
    half = center_to_center / 2.0
    boxes = (
        # (x0, x1, y0, y1)
        (-half - post / 2.0, -half + post / 2.0, -stand_off + post, 0.0),
        (half - post / 2.0, half + post / 2.0, -stand_off + post, 0.0),
        (-half - overhang, half + overhang, -stand_off, -stand_off + post),
    )
    bm = bmesh.new()
    for x0, x1, y0, y1 in boxes:
        geom = bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.scale(bm, vec=(x1 - x0, y1 - y0, post),
                        verts=geom['verts'])
        bmesh.ops.translate(bm, vec=((x0 + x1) / 2.0, (y0 + y1) / 2.0,
                                     0.0),
                            verts=geom['verts'])
    bm.to_mesh(mesh)
    bm.free()


def _resolve_custom_pull(finish=None):
    size = _custom_pull_size()
    key = "%s:%.6f" % (CUSTOM_PULL, size)
    cached = _pull_cache.get(key)
    if cached is not None:
        try:
            cached.name
            _apply_finish_to_pull(cached, finish)
            return cached
        except ReferenceError:
            pass
    pull_obj = bpy.data.objects.get('Closet Custom Pull')
    if pull_obj is None or pull_obj.type != 'MESH':
        mesh = bpy.data.meshes.new('Closet Custom Pull')
        pull_obj = bpy.data.objects.new('Closet Custom Pull', mesh)
    # Rebuilt in place: placed pulls share this mesh, so they resize too.
    _build_custom_pull(pull_obj.data, size)
    _pull_cache[key] = pull_obj
    _apply_finish_to_pull(pull_obj, finish)
    return pull_obj


def resolve_pull_object(selection=None, finish=None):
    """The loaded source object for the pull selection (scene prop when
    not overridden; cached, reloaded when the selection changes), with
    the finish applied. Returns None for NONE / missing assets -
    callers drop the pull."""
    if selection is None:
        # Fallback = the standard handle when the scene prop is not
        # registered.
        selection = getattr(bpy.context.scene.hb_closets,
                            'closet_pull', DEFAULT_PULL)
    if not selection or selection == 'NONE':
        return None
    if selection == CUSTOM_PULL:
        return _resolve_custom_pull(finish)

    cached = _pull_cache.get(selection)
    if cached is not None:
        try:
            cached.name  # dead reference check (file reload / purge)
            _apply_finish_to_pull(cached, finish)
            return cached
        except ReferenceError:
            pass

    path = os.path.join(HANDLES_DIR, selection)
    if not os.path.exists(path):
        return None
    try:
        with bpy.data.libraries.load(path) as (src, dst):
            dst.objects = list(src.objects)
    except Exception:
        return None
    pull_obj = next((o for o in dst.objects if o is not None), None)
    if pull_obj is None:
        return None
    _pull_cache[selection] = pull_obj
    _apply_finish_to_pull(pull_obj, finish)
    return pull_obj


def update_room(self=None, context=None):
    """Dropdown update callback: recalculate every starter - the recalc
    repositions each front's pull and swaps instance data to the new
    selection (see types_closets._position_front_pull)."""
    scene = getattr(context, 'scene', None) or bpy.context.scene
    from . import types_closets
    for obj in scene.objects:
        if obj.get(types_closets.TAG_STARTER_CAGE):
            types_closets.recalculate_closet_starter(obj)
