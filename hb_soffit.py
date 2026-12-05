"""Soffit geometry: a box hung from the top of a wall, built from its
settings.

A soffit is parented to its wall. Wall-local space: X runs along the
wall from its start (the left end, seen from the room), the room is on
the -Y side of the wall face (Y = 0), and Z = 0 at the soffit's origin,
which a driver pins to the wall's top. The settings live on the object:

  soffit_height      drop below the ceiling
  soffit_depth       out from the wall face
  soffit_start       distance from the wall's start to the left end
  soffit_length      0 = run to the wall's end (follows the wall length)
  soffit_left_end    SQUARE | MITER | ANGLED
  soffit_right_end   SQUARE | MITER | ANGLED
  soffit_left_corner / soffit_right_corner
                     ANGLED only: how far along the wall the angled
                     front starts, measured from the corner

An end meeting the soffit on the next wall of a square inside corner:
SQUARE runs the full depth to the end (the two soffits overlap in the
corner), MITER cuts the end at 45 degrees so the two meet on the
diagonal, ANGLED gives the corner a 45 degree front, as over a diagonal
corner cabinet: the front leaves the wall's front line at the corner
size and runs at 45 degrees to the other wall's soffit.

When the soffit runs to the wall's end, a shape key moves the right
end's vertices and a driver keeps it on the wall's length, so the end
cut keeps its shape when the wall is resized.
"""
import bmesh
import bpy

from . import hb_types, hb_utils, units

END_TYPES = (('SQUARE', "Square"), ('MITER', "Mitered"), ('ANGLED', "Angled"))
END_IDS = tuple(i for i, _n in END_TYPES)

DEFAULTS = {
    'soffit_height': units.inch(12),
    'soffit_depth': units.inch(13),
    'soffit_start': 0.0,
    'soffit_length': 0.0,
    'soffit_left_end': 'SQUARE',
    'soffit_right_end': 'SQUARE',
    'soffit_left_corner': units.inch(24),
    'soffit_right_corner': units.inch(24),
}

MIN_SIZE = units.inch(1)
_KEY_NAME = "Wall Length"
_KEY_RANGE = 10.0          # shape key slider limit (Blender caps it at 10)
_KEY_STEP = 10.0           # metres the right end moves at value 1.0


def is_soffit(obj):
    return bool(obj is not None and obj.get('IS_SOFFIT_BP'))


def wall_of(obj):
    wall = obj.parent
    return wall if wall is not None and wall.get('IS_WALL_BP') else None


def wall_length(wall_obj):
    try:
        return float(hb_types.GeoNodeWall(wall_obj).get_input('Length'))
    except Exception:
        return 0.0


def _ensure_settings(obj):
    """Fill missing settings. A soffit made before these settings kept
    its height and depth in the object scale."""
    if 'soffit_depth' not in obj:
        obj['soffit_depth'] = max(float(obj.scale.y), MIN_SIZE)
        obj['soffit_height'] = max(float(obj.scale.z), MIN_SIZE)
    for key, value in DEFAULTS.items():
        if key not in obj:
            obj[key] = value


def get(obj, key):
    _ensure_settings(obj)
    value = obj[key]
    return str(value) if key.endswith('_end') else float(value)


def set_value(obj, key, value):
    _ensure_settings(obj)
    if key.endswith('_end'):
        obj[key] = value if value in END_IDS else 'SQUARE'
    elif key in ('soffit_start', 'soffit_length'):
        obj[key] = max(float(value), 0.0)
    else:
        obj[key] = max(float(value), MIN_SIZE)
    rebuild(obj)


def span(obj):
    """(start, length) of the soffit along the wall right now."""
    start = get(obj, 'soffit_start')
    length = get(obj, 'soffit_length')
    if length <= 0.0:
        wall = wall_of(obj)
        length = (wall_length(wall) if wall is not None else 1.0) - start
    return start, max(length, MIN_SIZE)


def _end_points(kind, corner, depth, length):
    """Front outline of one end, from the wall face outward, for the
    end at x = 0 (the left end). Each point is (x, y)."""
    if kind == 'MITER':
        return [(depth, -depth)]
    if kind == 'ANGLED':
        w = min(max(corner, depth), length)
        m = (w + depth) / 2.0
        return [(m, -m), (w, -depth)]
    return [(0.0, -depth)]


def outline(obj, length):
    """Plan outline, counter-clockwise seen from above, and the indices
    of the points that belong to the right end."""
    depth = get(obj, 'soffit_depth')
    half = length / 2.0
    left = [(min(x, half), y) for x, y in _end_points(
        get(obj, 'soffit_left_end'), get(obj, 'soffit_left_corner'), depth, length)]
    right = [(length - min(x, half), y) for x, y in _end_points(
        get(obj, 'soffit_right_end'), get(obj, 'soffit_right_corner'), depth, length)]
    # Wall face left -> right, then the right end out to the front, the
    # front back to the left end, and the left end in to the wall.
    pts = [(0.0, 0.0), (length, 0.0)] + right + list(reversed(left))
    right_ids = {1} | {2 + i for i in range(len(right))}
    clean, ids = [], []
    for i, p in enumerate(pts):
        if clean and abs(clean[-1][0] - p[0]) < 1e-6 and abs(clean[-1][1] - p[1]) < 1e-6:
            if i in right_ids:
                ids[-1] = True
            continue
        clean.append(p)
        ids.append(i in right_ids)
    if (abs(clean[0][0] - clean[-1][0]) < 1e-6
            and abs(clean[0][1] - clean[-1][1]) < 1e-6):
        clean.pop()
        ids.pop()
    return clean, [i for i, r in enumerate(ids) if r]


def _build_mesh(mesh, pts, height):
    bm = bmesh.new()
    top = [bm.verts.new((x, y, 0.0)) for x, y in pts]
    bot = [bm.verts.new((x, y, -height)) for x, y in pts]
    n = len(pts)
    # Outline runs clockwise seen from above in a right-handed frame
    # where the room is -Y; faces are wound so normals point outward.
    bm.faces.new(top)
    bm.faces.new(list(reversed(bot)))
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((top[j], top[i], bot[i], bot[j]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def _clear_drivers(obj):
    if obj.animation_data:
        for fc in list(obj.animation_data.drivers):
            if fc.data_path in ('scale', 'location') and fc.array_index in (0,):
                obj.animation_data.drivers.remove(fc)


def rebuild(obj):
    """Rebuild the soffit's mesh, placement and drivers from its settings."""
    _ensure_settings(obj)
    wall = wall_of(obj)
    start, length = span(obj)
    pts, right_ids = outline(obj, length)
    height = get(obj, 'soffit_height')

    mesh = obj.data
    if mesh.shape_keys is not None:
        obj.shape_key_clear()
    _build_mesh(mesh, pts, height)

    # Settings are absolute; only the old soffit drove scale X off the
    # wall length.
    _clear_drivers(obj)
    obj.scale = (1.0, 1.0, 1.0)
    obj.location.x = start
    obj.location.y = 0.0

    if wall is None:
        return obj
    gn = hb_types.GeoNodeWall(wall)
    if get(obj, 'soffit_length') <= 0.0:
        obj.shape_key_add(name="Basis", from_mix=False)
        key = obj.shape_key_add(name=_KEY_NAME, from_mix=False)
        key.slider_min = -_KEY_RANGE
        key.slider_max = _KEY_RANGE
        n = len(pts)
        for i in right_ids:
            for vi in (i, i + n):
                key.data[vi].co.x += _KEY_STEP
        key.value = 0.0
        fc = key.driver_add('value')
        hb_utils.add_driver_variables(fc, [gn.var_input('Length', 'length')])
        fc.driver.expression = f"(length - {start + length!r}) / {_KEY_STEP!r}"

    has_z = (obj.animation_data is not None
             and any(fc.data_path == 'location' and fc.array_index == 2
                     for fc in obj.animation_data.drivers))
    if not has_z:
        fc = obj.driver_add('location', 2)
        hb_utils.add_driver_variables(fc, [gn.var_input('Height', 'height')])
        fc.driver.expression = 'height'
    return obj


def create(context, wall_obj, settings):
    """A new soffit on ``wall_obj``; ``settings`` overrides DEFAULTS."""
    mesh = bpy.data.meshes.new("Soffit")
    obj = bpy.data.objects.new("Soffit", mesh)
    obj['IS_SOFFIT_BP'] = True
    obj['MENU_ID'] = 'HOME_BUILDER_MT_soffit_commands'
    for key, value in DEFAULTS.items():
        obj[key] = settings.get(key, value)
    obj.parent = wall_obj
    obj.color = wall_obj.color
    context.scene.collection.objects.link(obj)
    rebuild(obj)
    return obj
