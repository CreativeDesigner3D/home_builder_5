"""Shipped molding package presets and profile resolution.

A package is a named STACK of moldings: each entry is
(profile_ref, fallback_key, forward_offset, vertical_offset). Stacks
let one package build layered setups - a spacer with a crown on top,
or a furniture cap - without any per-cabinet configuration.

Profile GEOMETRY does not ship with this addon. Separately installed
molding asset packs call register_profile_path() with a folder of
category subfolders holding profile .blends (each containing a curve
object named like the file stem); profile_ref is the
"Category/Profile Name" path into whichever pack provides it. When no
installed pack provides a profile, a code-generated placeholder
cross-section (fallback_key) keeps the package functional.
"""

import os

import bpy
from bpy.app.handlers import persistent

from .. import hb_utils
from .. import units


def _in(v):
    return units.inch(v)


# ---------------------------------------------------------------------------
# Profile providers (installed separately)
# ---------------------------------------------------------------------------

_PROFILE_PATHS = []


def register_profile_path(path):
    """Register a molding asset pack's root folder. Called by the
    pack's own register(); safe to call repeatedly."""
    if path and os.path.isdir(path) and path not in _PROFILE_PATHS:
        _PROFILE_PATHS.append(path)
        _category_enum_cache.clear()
        _profile_height_cache.clear()


# Profiles an asset pack has taken out of its library. The pack keeps
# the file on disk -- a dynamic enum stores a pick by its place in the
# list, so deleting a file would shift every later profile -- but it
# drops out of the pickers and a saved reference loads the replacement.
# {(category, name): replacement name in the same category}
_RETIRED_PROFILES = {}


def retire_profile(category, name, replacement):
    """Take `category/name` out of the pickers; refs to it load
    `category/replacement`. Called by the asset pack that owns it."""
    _RETIRED_PROFILES[(category, name)] = replacement
    _category_enum_cache.clear()
    _profile_height_cache.clear()


# Profiles a pack still loads but no longer offers: they drop out of the
# pickers, except where one is already picked. {(category, name)}
_UNLISTED_PROFILES = set()


def unlist_profile(category, name):
    """Stop offering `category/name` in the pickers. A room that already
    uses it keeps it. Called by the asset pack that owns it."""
    _UNLISTED_PROFILES.add((category, name))
    _category_enum_cache.clear()


# Asset pack's wording for a profile file name: fn(name) -> label, or
# None to list profiles by their file names.
_profile_label = None


def set_profile_label(fn):
    """List profiles under fn(file name) in the pickers. The stored pick
    stays the file name. Called by the asset pack that owns them."""
    global _profile_label
    _profile_label = fn
    _category_enum_cache.clear()


def _label_of(name):
    if _profile_label is None:
        return name
    try:
        return _profile_label(name) or name
    except Exception:
        return name


def is_retired(category, name):
    return (category, name) in _RETIRED_PROFILES


def _unretired(parts):
    """Ref parts with a retired profile swapped for its replacement."""
    if len(parts) >= 2:
        rep = _RETIRED_PROFILES.get((parts[-2], parts[-1]))
        if rep:
            return parts[:-1] + [rep]
    return parts


# Room profile-override props and the pack category each lists.
_ROOM_PROFILE_PROPS = (
    ('molding_crown_profile', 'Crown Molding'),
    ('molding_spacer_profile', 'Spacer'),
    ('molding_cap_profile', 'Furniture Caps'),
    ('molding_base_profile', 'Base Molding'),
    ('molding_light_rail_profile', 'Light Rail'),
)
_show_retired = False


@persistent
def remap_retired_picks(*_args):
    """On file load, move each room override that picked a retired
    profile onto its replacement. The retired item is listed again just
    long enough to read the old pick (a pick with no item reads empty)."""
    global _show_retired
    if not _RETIRED_PROFILES:
        return
    _show_retired = True
    _category_enum_cache.clear()
    found = []
    try:
        for scene in bpy.data.scenes:
            hb = getattr(scene, 'home_builder', None)
            if hb is None:
                continue
            for prop, category in _ROOM_PROFILE_PROPS:
                rep = _RETIRED_PROFILES.get((category, getattr(hb, prop, '')))
                if rep:
                    found.append((hb, prop, rep))
    finally:
        _show_retired = False
        _category_enum_cache.clear()
    for hb, prop, rep in found:
        try:
            setattr(hb, prop, rep)
        except Exception:
            pass


def unregister_profile_path(path):
    if path in _PROFILE_PATHS:
        _PROFILE_PATHS.remove(path)
        _category_enum_cache.clear()
        _profile_height_cache.clear()


def profile_paths():
    return tuple(_PROFILE_PATHS)


# Cached per category: Blender keeps only weak references to dynamic
# enum strings, so the item lists must outlive the property callbacks.
_category_enum_cache = {}


def held_number(owner, prop):
    """The number a profile dropdown holds on file, 0 when never set. An
    items callback can't read its own property, so it reads this."""
    try:
        store = owner.bl_system_properties_get()
        value = store.get(prop) if store is not None else None
    except Exception:
        value = None
    return value if isinstance(value, int) else 0


def profile_enum_items(category, held=0):
    """Enum items for a pack category: DEFAULT (the package preset's
    profile) plus every profile .blend found across the registered
    packs. Used by the room's profile-override dropdowns. An unlisted
    profile is only there when it is the one `held` (its number)."""
    cached = _category_enum_cache.get((category, held))
    if cached is not None:
        return cached
    names = []
    seen = set()
    for base in _PROFILE_PATHS:
        folder = os.path.join(base, category)
        if not os.path.isdir(folder):
            continue
        for f in sorted(os.listdir(folder)):
            if f.lower().endswith('.blend'):
                stem = f[:-6]
                if stem not in seen:
                    seen.add(stem)
                    names.append(stem)
    # Numbered by place in the full list, so a retired profile leaves
    # its gap and every other pick keeps the number a file saved.
    items = tuple(
        [('DEFAULT', "Default", "Use the package's standard profile", 'NONE', 0)]
        + [(n, _label_of(n), "", 'NONE', i) for i, n in enumerate(names, 1)
           if (_show_retired or (category, n) not in _RETIRED_PROFILES)
           and (i == held or (category, n) not in _UNLISTED_PROFILES)])
    if held and not any((category, n) in _UNLISTED_PROFILES
                        for n in names[held - 1:held]):
        # Nothing extra to show: one list serves every such pick.
        items = profile_enum_items(category)
    _category_enum_cache[(category, held)] = items
    return items


# (identifier, label, description, stack)
CROWN_PACKAGES = [
    ('SIMPLE', "Single Crown",
     "One crown profile along the cabinet tops",
     [('Crown Molding/51 Crown', 'crown_simple', 0.0, 0.0)]),
    ('STACKED', "Stacked w/ Spacer",
     "Flat-stock spacer with a crown profile on top",
     [('Spacer/Square Edge Spacer', 'flat_stock', 0.0, 0.0),
      # The crown mounts ON the spacer: STACK_FRONT pushes its path
      # forward by the spacer's measured thickness, and STACK_OFFSET
      # resolves to the room's spacer height so the crown rides on top.
      ('Crown Molding/51 Crown', 'crown_simple', 'STACK_FRONT',
       'STACK_OFFSET')]),
    ('SPACER', "Spacer Only",
     "Flat-stock spacer at the reveal line with no crown profile",
     [('Spacer/Square Edge Spacer', 'flat_stock', 0.0, 0.0)]),
]

# The furniture cap is an independent room TOGGLE, not a crown package:
# it caps the cabinet TOP line and composes with whichever crown
# package (or none) sits at the reveal below it.
FURNITURE_CAP_STACK = [
    ('Furniture Caps/Furniture 3 Inch', 'furniture_cap', 0.0, 0.0),
]

BASE_PACKAGES = [
    ('SIMPLE', "Single Base",
     "One base profile along the toe kicks",
     [('Base Molding/Standard Base', 'base_simple', 0.0, 0.0)]),
]

# Optional base shoe, toggled per room and applied against the FRONT
# of the base molding (its sweep path shifts forward by the shoe's own
# measured depth so its back face lands on the base molding's face).
BASE_SHOE_REF = 'Base Molding/Base Shoe'
BASE_SHOE_FALLBACK = 'base_shoe'

LIGHT_RAIL_PACKAGES = [
    ('SIMPLE', "Single Light Rail",
     "One light-rail profile under the upper cabinet fronts",
     [('Light Rail/Cove Cut LR', 'light_rail_simple', 0.0, 0.0)]),
]

PACKAGES = {
    'CROWN': CROWN_PACKAGES,
    'BASE': BASE_PACKAGES,
    'LIGHT_RAIL': LIGHT_RAIL_PACKAGES,
}


def package_stack(molding_type, identifier):
    for ident, _label, _desc, stack in PACKAGES[molding_type]:
        if ident == identifier:
            return stack
    return None


def stack_uses_category(molding_type, identifier, category):
    """True when the package's stack has an entry whose profile lives
    in `category` - used to enable that category's profile-override
    dropdown in the UI."""
    stack = package_stack(molding_type, identifier)
    return bool(stack) and any(
        ref.replace("\\", "/").split("/")[0] == category
        for ref, _f, _dx, _dy in stack)


# Enum item lists are cached at module level: Blender keeps only weak
# references to dynamic enum strings, so the lists handed to the
# property callbacks must stay alive.
_ENUM_CACHE = {}
for _mtype, _pkgs in PACKAGES.items():
    _ENUM_CACHE[_mtype] = tuple(
        [('NONE', "None", "No molding")]
        + [(ident, label, desc) for ident, label, desc, _stack in _pkgs])


def enum_items(molding_type):
    return _ENUM_CACHE[molding_type]


# ---------------------------------------------------------------------------
# Built-in placeholder profiles
# ---------------------------------------------------------------------------
# Closed 2D outlines in profile-local coordinates, matching the molding
# asset-pack authoring convention: +Y is up along the cabinet face and
# +X projects FORWARD of the swept path line (the path lies on the
# cabinet face; material sits in front of it). Swap for curated profile
# assets without touching the sweep code.

_PROFILE_OUTLINES = {
    # Sprung crown look-alike: springs forward as it rises above the
    # mount line, like the pack's 51 Crown.
    'crown_simple': [
        (0.0, 0.0), (_in(0.25), 0.0), (_in(1.625), _in(2.375)),
        (_in(1.75), _in(2.5)), (_in(1.75), _in(3.0)),
        (_in(1.375), _in(3.0)), (0.0, _in(0.75)),
    ],
    # 1x4 flat stock spacer.
    'flat_stock': [
        (0.0, 0.0), (_in(0.75), 0.0),
        (_in(0.75), _in(3.5)), (0.0, _in(3.5)),
    ],
    # Flat cap slab with a nose overhanging the face.
    'furniture_cap': [
        (_in(0.375), 0.0), (_in(0.375), _in(1.0)),
        (-_in(0.75), _in(1.0)), (-_in(0.75), 0.0),
    ],
    # Base profile: flat stock with an eased top edge.
    'base_simple': [
        (0.0, 0.0), (_in(0.625), 0.0), (_in(0.625), _in(2.5)),
        (_in(0.375), _in(3.0)), (0.0, _in(3.0)),
    ],
    # Base shoe: small quarter-round-ish trim at the floor line.
    'base_shoe': [
        (0.0, 0.0), (_in(0.4375), 0.0), (_in(0.4375), _in(0.375)),
        (_in(0.25), _in(0.75)), (0.0, _in(0.75)),
    ],
    # Light rail hanging below the upper's bottom line.
    'light_rail_simple': [
        (0.0, 0.0), (0.0, -_in(1.5)), (_in(0.5), -_in(1.5)),
        (_in(0.75), -_in(1.25)), (_in(0.75), 0.0),
    ],
}


def _finish_profile(obj, collection):
    collection.objects.link(obj)
    if obj.type == 'CURVE':
        # Order matters: fill_mode='NONE' is rejected on 3D curves.
        obj.data.dimensions = '2D'
        obj.data.bevel_depth = 0.0
        obj.data.fill_mode = 'NONE'
    obj.scale = (1.0, 1.0, 1.0)
    obj.hide_viewport = True
    obj.hide_render = True
    obj['IS_HB_MOLDING_PROFILE'] = True
    return obj


# Legacy profile names that were renamed in the asset packs: refs saved
# in older files resolve to the current name when the old file is gone.
_PROFILE_NAME_ALIASES = {
    'Misson Crown': 'Mission Crown',
}


def _load_library_profile(profile_ref, collection):
    """Append `Category/Profile Name` from the first registered asset
    pack that provides it. The .blend contains an object named like the
    file stem (the molding-library convention)."""
    parts = _unretired(profile_ref.replace("\\", "/").split("/"))
    alias = _PROFILE_NAME_ALIASES.get(parts[-1])
    tries = [parts] if alias is None else [parts, parts[:-1] + [alias]]
    for parts in tries:
        stem = parts[-1]
        for base in _PROFILE_PATHS:
            path = os.path.join(base, *parts) + ".blend"
            if not os.path.isfile(path):
                continue
            try:
                with bpy.data.libraries.load(path) as (data_from, data_to):
                    data_to.objects = ([stem] if stem in data_from.objects
                                       else [])
            except Exception:
                continue
            if not data_to.objects or data_to.objects[0] is None:
                continue
            return _finish_profile(data_to.objects[0], collection)
    return None


# Profile cross-section metrics, cached per ref: measuring a library
# profile means loading its .blend once. Each entry is (top, depth) -
# how far the outline rises above its mount line and how far it
# projects back from its face line.
_profile_height_cache = {}


def _curve_metrics(obj):
    xs = []
    ys = []
    for spline in obj.data.splines:
        points = (spline.bezier_points if spline.type == 'BEZIER'
                  else spline.points)
        for p in points:
            xs.append(p.co.x)
            ys.append(p.co.y)
    if not ys:
        return (0.0, 0.0)
    # Thickness is the full X extent of the outline - sign-agnostic,
    # since packs may author the section on either side of the origin.
    return (max(ys), max(xs) - min(xs))


def _profile_metrics(profile_ref, fallback_key):
    if profile_ref in _profile_height_cache:
        return _profile_height_cache[profile_ref]
    metrics = None
    parts = _unretired(profile_ref.replace("\\", "/").split("/"))
    alias = _PROFILE_NAME_ALIASES.get(parts[-1])
    if alias is not None and not any(
            os.path.isfile(os.path.join(base, *parts) + ".blend")
            for base in _PROFILE_PATHS):
        parts = parts[:-1] + [alias]
    stem = parts[-1]
    for base in _PROFILE_PATHS:
        path = os.path.join(base, *parts) + ".blend"
        if not os.path.isfile(path):
            continue
        try:
            with bpy.data.libraries.load(path) as (data_from, data_to):
                data_to.objects = ([stem] if stem in data_from.objects
                                   else [])
        except Exception:
            continue
        if not data_to.objects or data_to.objects[0] is None:
            continue
        obj = data_to.objects[0]
        if obj.type == 'CURVE':
            metrics = _curve_metrics(obj)
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None and data.users == 0:
            bpy.data.curves.remove(data)
        if metrics is not None:
            break
    if metrics is None:
        outline = _PROFILE_OUTLINES.get(fallback_key) or []
        xs = [x for x, _y in outline]
        metrics = (max((y for _x, y in outline), default=0.0),
                   (max(xs) - min(xs)) if xs else 0.0)
    _profile_height_cache[profile_ref] = metrics
    return metrics


def profile_top_height(profile_ref, fallback_key):
    """How far the profile rises above the sweep path (max Y). Used to
    sit the furniture cap on top of the tallest crown-stack element."""
    return _profile_metrics(profile_ref, fallback_key)[0]


def profile_front_depth(profile_ref, fallback_key):
    """The profile's thickness off the sweep path (max X extent on the
    mounted side). Used to push the base shoe's path forward by the
    base MOLDING's thickness so the shoe applies to its front."""
    return _profile_metrics(profile_ref, fallback_key)[1]


def _scale_profile_height(obj, height):
    """Scale a profile curve in Y so its overall height (max Y) equals
    `height` - used for the room-adjustable spacer."""
    top = 0.0
    for spline in obj.data.splines:
        points = (spline.bezier_points if spline.type == 'BEZIER'
                  else spline.points)
        for p in points:
            top = max(top, p.co.y)
    if top <= 1e-9 or abs(top - height) < 1e-9:
        return
    factor = height / top
    for spline in obj.data.splines:
        if spline.type == 'BEZIER':
            for p in spline.bezier_points:
                p.co.y *= factor
                p.handle_left.y *= factor
                p.handle_right.y *= factor
        else:
            for p in spline.points:
                p.co.y *= factor


_RESIZE_TOL = 1e-5


def _profile_point_records(obj):
    """[(point, is_bezier)] for every point on the profile curve."""
    out = []
    for spline in obj.data.splines:
        if spline.type == 'BEZIER':
            out.extend((p, True) for p in spline.bezier_points)
        else:
            out.extend((p, False) for p in spline.points)
    return out


def _resize_profile(obj, thickness, height):
    """Resize a profile curve to `thickness` (X extent) and `height`
    (Y extent) with an anchored stretch: the edge on the sweep path and
    the bottom stay pinned, and every point past a split line in the
    flat faces moves by the size delta, so a routed or eased edge keeps
    its true shape while the flat stock lengthens. Either size may be
    None to leave that axis alone. Sections whose splits would cut
    through the shaped edge fall back to a plain axis scale."""
    records = _profile_point_records(obj)
    if not records:
        return
    xs = [p.co.x for p, _b in records]
    ys = [p.co.y for p, _b in records]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    # Packs may author the section on either side of the path line:
    # work in a mirrored frame where material projects toward +X.
    sign = 1.0 if abs(minx) <= abs(maxx) else -1.0

    def fx(x):
        return x * sign

    lo, hi = sorted((fx(minx), fx(maxx)))
    nat_w, nat_h = hi - lo, maxy - miny
    dw = 0.0 if thickness is None else thickness - nat_w
    dh = 0.0 if height is None else height - nat_h
    if abs(dw) < 1e-9 and abs(dh) < 1e-9:
        return

    x_split = lo + _RESIZE_TOL
    front_y = [p.co.y for p, _b in records
               if abs(fx(p.co.x) - hi) < _RESIZE_TOL]
    y_split = min(front_y) if front_y else miny

    valid = True
    for spline in obj.data.splines:
        pts = (spline.bezier_points if spline.type == 'BEZIER'
               else spline.points)
        n = len(pts)
        for i in range(n):
            a, b = pts[i].co, pts[(i + 1) % n].co
            if ((fx(a.x) > x_split) != (fx(b.x) > x_split)
                    and abs(a.y - b.y) > _RESIZE_TOL):
                valid = False
            if ((a.y > y_split) != (b.y > y_split)
                    and abs(a.x - b.x) > _RESIZE_TOL):
                valid = False

    if not valid:
        sx = (thickness / nat_w) if thickness and nat_w > 1e-9 else 1.0
        sy = (height / maxy) if height and maxy > 1e-9 else 1.0
        for p, is_bez in records:
            p.co.x *= sx
            p.co.y *= sy
            if is_bez:
                p.handle_left.x *= sx
                p.handle_left.y *= sy
                p.handle_right.x *= sx
                p.handle_right.y *= sy
        return

    # Clamp shrinks so the flat band past each split can't invert.
    mov_x = [fx(p.co.x) for p, _b in records if fx(p.co.x) > x_split]
    mov_y = [p.co.y for p, _b in records if p.co.y > y_split]
    if mov_x:
        dw = max(dw, -(min(mov_x) - x_split))
    if mov_y:
        dh = max(dh, -(min(mov_y) - y_split))

    for p, is_bez in records:
        ddx = dw * sign if fx(p.co.x) > x_split else 0.0
        ddy = dh if p.co.y > y_split else 0.0
        p.co.x += ddx
        p.co.y += ddy
        if is_bez:
            p.handle_left.x += ddx
            p.handle_left.y += ddy
            p.handle_right.x += ddx
            p.handle_right.y += ddy


def make_profile_object(profile_ref, fallback_key, name, collection,
                        height=None, size=None):
    """Profile curve for a sweep's bevel_object: the library profile
    from an installed asset pack when available, else the built-in
    placeholder outline for `fallback_key`. When `height` is given the
    outline is scaled in Y to that overall height (adjustable spacer).
    `size` is a (thickness, height) pair - either may be None - that
    resizes the section with an anchored stretch (see _resize_profile).
    Returns None when neither profile resolves."""
    obj = _load_library_profile(profile_ref, collection)
    if obj is None:
        outline = _PROFILE_OUTLINES.get(fallback_key)
        if outline is None:
            return None
        curve = bpy.data.curves.new(name, type='CURVE')
        curve.dimensions = '2D'
        curve.fill_mode = 'NONE'
        spline = curve.splines.new('POLY')
        spline.points.add(len(outline) - 1)
        for pt, (x, y) in zip(spline.points, outline):
            pt.co = (x, y, 0.0, 1.0)
        spline.use_cyclic_u = True
        obj = hb_utils.new_object(name, curve)
        _finish_profile(obj, collection)
    if height is not None and height > 1e-5:
        _scale_profile_height(obj, height)
    if size is not None:
        _resize_profile(obj, size[0], size[1])
    return obj
