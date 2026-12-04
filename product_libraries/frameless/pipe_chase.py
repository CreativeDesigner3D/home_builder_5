"""Pipe chase for frameless cabinets.

A notch at a back corner (or the back middle) for plumbing / vent runs,
closed from the inside with 1/2" cover panels. The spec lives on the
cabinet root as one dict; every solve rebuilds the cutter box, the
boolean on each part it passes through and the cover panels from it, so
the chase follows the cabinet through resizes. Part orientations follow
the carcass's own: covers parallel to the back are stood like the back,
returns like a side, caps like the bottom.
"""
import math

import bmesh
import bpy

from ...hb_types import GeoNodeCage, GeoNodeCutpart
from ...units import inch

SPEC_KEY = 'hb_pipe_chase'
CUTTER_ROLE = 'PIPE_CHASE_CUTTER'
PANEL_ROLE = 'PIPE_CHASE_PANEL'
SLOT_KEY = 'hb_chase_slot'
CUT_MOD_NAME = 'Pipe Chase'
PANEL_THICKNESS = inch(0.5)
ROLE_KEY = 'hb_part_role'

LOCATIONS = [
    ('LEFT_BACK', "Left Back Corner", "Notch the back-left corner of the cabinet"),
    ('BACK_MIDDLE', "Back Middle", "Notch the middle of the cabinet back"),
    ('RIGHT_BACK', "Right Back Corner", "Notch the back-right corner of the cabinet"),
]

DEFAULTS = {
    'location': 'LEFT_BACK',
    'width': inch(6.0),
    'depth': inch(4.0),
    'offset': 0.0,
    'offset_from': 'LEFT',
    'height': 0.0,
    'z_offset': 0.0,
    'notch_side': False,
}

# Parts the notch never cuts: the fronts and what hangs off them, the
# front rails, and the sides unless the side notch is asked for.
_SKIP_ROLES = frozenset({
    'FRONT', 'LEFT_DOOR', 'RIGHT_DOOR', 'DIAGONAL_DOOR', 'PULL',
    'DRAWER_BOX', 'FRONT_STRETCHER', 'SINK_APRON', 'ANGLED_CUTTER',
    'ANGLED_BACK_CUTTER', CUTTER_ROLE, PANEL_ROLE,
})


def spec(root):
    """The chase dict stored on ``root`` (defaults filled), or None."""
    raw = root.get(SPEC_KEY) if root is not None else None
    if raw is None:
        return None
    out = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in raw:
            out[key] = raw[key]
    return out


def set_spec(root, values):
    data = dict(DEFAULTS)
    data.update({k: v for k, v in values.items() if k in DEFAULTS})
    if data['location'] != 'BACK_MIDDLE':
        data['offset'] = 0.0
    else:
        data['notch_side'] = False
    root[SPEC_KEY] = data


def clear_spec(root):
    if SPEC_KEY in root:
        del root[SPEC_KEY]


def _extents(s, width):
    w = min(float(s['width']), width)
    if w <= 0.0 or float(s['depth']) <= 0.0:
        return None
    if s['location'] == 'LEFT_BACK':
        return 0.0, w
    if s['location'] == 'RIGHT_BACK':
        return width - w, width
    off = max(0.0, min(float(s['offset']), width - w))
    if s['offset_from'] == 'RIGHT':
        return width - w - off, width - off
    return off, off + w


def _z_span(s, height):
    h = float(s['height'])
    if h <= 0.0:
        return 0.0, height
    z_lo = max(0.0, min(float(s['z_offset']), height))
    z_hi = min(z_lo + h, height)
    if z_hi <= z_lo:
        return 0.0, height
    return z_lo, z_hi


def _is_front(obj):
    node = obj
    while node is not None:
        if node.get('IS_CABINET_FRONT'):
            return True
        node = node.parent
    return False


def _has_cutpart(obj):
    return obj.type == 'MESH' and any(
        m.type == 'NODES' and m.node_group
        and m.node_group.name == 'GeoNodeCutpart' for m in obj.modifiers)


def _side_roles(s):
    if not s['notch_side']:
        return ()
    if s['location'] == 'LEFT_BACK':
        return ('LEFT_SIDE',)
    if s['location'] == 'RIGHT_BACK':
        return ('RIGHT_SIDE',)
    return ()


def _targets(root, s):
    sides = _side_roles(s)
    for obj in root.children_recursive:
        role = obj.get(ROLE_KEY)
        if role in sides:
            yield obj
            continue
        if role in _SKIP_ROLES or (role or '').endswith('SIDE'):
            continue
        if not _has_cutpart(obj) or _is_front(obj):
            continue
        yield obj


def _remove(obj):
    data = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if isinstance(data, bpy.types.Mesh) and data.users == 0:
        bpy.data.meshes.remove(data)


def cleanup(root):
    for obj in [root] + list(root.children_recursive):
        mod = obj.modifiers.get(CUT_MOD_NAME) if hasattr(obj, 'modifiers') else None
        if mod is not None:
            obj.modifiers.remove(mod)
    for child in list(root.children):
        if child.get(ROLE_KEY) in (CUTTER_ROLE, PANEL_ROLE):
            _remove(child)
    for key in ('PIPE_CHASE_LOCATION', 'PIPE_CHASE_WIDTH',
                'PIPE_CHASE_DEPTH', 'PIPE_CHASE_HEIGHT', 'PIPE_CHASE_Z'):
        if key in root:
            del root[key]


def _cutter(root):
    for child in root.children:
        if child.get(ROLE_KEY) == CUTTER_ROLE:
            return child
    mesh = bpy.data.meshes.new('Pipe Chase Cutter')
    cutter = bpy.data.objects.new('Pipe Chase Cutter', mesh)
    cutter[ROLE_KEY] = CUTTER_ROLE
    for coll in root.users_collection:
        coll.objects.link(cutter)
        break
    cutter.parent = root
    cutter.display_type = 'WIRE'
    cutter.hide_render = True
    cutter.hide_viewport = True
    return cutter


def _shape_cutter(cutter, s, x_lo, x_hi, depth, z_lo, z_hi, height):
    """Box over the chase footprint (back plane y = 0), pushed past the
    back, floor and top - and past the cabinet's end on a corner chase,
    so a notched side opens through its outside face."""
    margin = inch(0.5)
    x0, x1 = x_lo, x_hi
    if s['location'] == 'LEFT_BACK':
        x0 -= margin
    elif s['location'] == 'RIGHT_BACK':
        x1 += margin
    y0, y1 = -depth, margin
    z0 = z_lo - margin if z_lo <= 1e-6 else z_lo
    z1 = z_hi + margin if z_hi >= height - 1e-6 else z_hi
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co.x = x0 if v.co.x < 0.0 else x1
        v.co.y = y0 if v.co.y < 0.0 else y1
        v.co.z = z0 if v.co.z < 0.0 else z1
    bm.to_mesh(cutter.data)
    bm.free()
    cutter.location = (0.0, 0.0, 0.0)
    cutter.rotation_euler = (0.0, 0.0, 0.0)


def _apply_cuts(root, cutter, s):
    targets = set()
    for part in _targets(root, s):
        targets.add(part)
        mod = part.modifiers.get(CUT_MOD_NAME)
        if mod is None:
            mod = part.modifiers.new(name=CUT_MOD_NAME, type='BOOLEAN')
            mod.operation = 'DIFFERENCE'
            mod.solver = 'EXACT'
        if mod.object is not cutter:
            mod.object = cutter
    for obj in root.children_recursive:
        if obj not in targets and hasattr(obj, 'modifiers'):
            mod = obj.modifiers.get(CUT_MOD_NAME)
            if mod is not None:
                obj.modifiers.remove(mod)


def _panel(root, slot, name):
    for child in root.children:
        if child.get(ROLE_KEY) == PANEL_ROLE and child.get(SLOT_KEY) == slot:
            return child
    from .types_frameless import CabinetPart
    part = CabinetPart()
    part.create(name)
    obj = part.obj
    obj.parent = root
    obj[ROLE_KEY] = PANEL_ROLE
    obj[SLOT_KEY] = slot
    obj['MENU_ID'] = 'HOME_BUILDER_MT_part_commands'
    return obj


def _side_thickness(root, role):
    for child in root.children:
        if child.get(ROLE_KEY) == role:
            try:
                return GeoNodeCutpart(child).get_input('Thickness')
            except Exception:
                break
    return inch(0.75)


def _build_panels(root, s, x_lo, x_hi, depth, z_lo, z_hi, height):
    t = PANEL_THICKNESS
    loc = s['location']
    face_lo, face_hi = x_lo, x_hi
    if loc == 'LEFT_BACK' and not s['notch_side']:
        face_lo = min(x_hi, x_lo + _side_thickness(root, 'LEFT_SIDE'))
    elif loc == 'RIGHT_BACK' and not s['notch_side']:
        face_hi = max(x_lo, x_hi - _side_thickness(root, 'RIGHT_SIDE'))

    wanted = {}
    if face_hi - face_lo > 0.0:
        wanted['FACE'] = ("Chase Face", (face_lo, -depth + t, z_lo),
                          face_hi - face_lo)
    if depth - t > 0.0:
        if loc in ('RIGHT_BACK', 'BACK_MIDDLE'):
            wanted['RETURN_L'] = ("Chase Return", (x_lo, 0.0, z_lo), depth - t)
        if loc in ('LEFT_BACK', 'BACK_MIDDLE'):
            wanted['RETURN_R'] = ("Chase Return", (x_hi - t, 0.0, z_lo), depth - t)
    cap_lo = face_lo + (t if 'RETURN_L' in wanted else 0.0)
    cap_hi = face_hi - (t if 'RETURN_R' in wanted else 0.0)
    if cap_hi - cap_lo > 0.0 and depth - t > 0.0:
        if z_hi < height - 1e-6:
            wanted['TOP'] = ("Chase Top", (cap_lo, 0.0, z_hi - t), cap_hi - cap_lo)
        if z_lo > 1e-6:
            wanted['BOTTOM'] = ("Chase Bottom", (cap_lo, 0.0, z_lo), cap_hi - cap_lo)

    for child in list(root.children):
        if child.get(ROLE_KEY) == PANEL_ROLE and child.get(SLOT_KEY) not in wanted:
            _remove(child)

    for slot, (name, position, width) in wanted.items():
        obj = _panel(root, slot, name)
        part = GeoNodeCutpart(obj)
        if slot == 'FACE':
            # Stood like the back: Length up, Width along +X,
            # Thickness toward the front.
            obj.rotation_euler = (math.radians(90), math.radians(-90), 0.0)
            part.set_input('Mirror Y', True)
            part.set_input('Mirror Z', False)
            length = z_hi - z_lo
        elif slot in ('TOP', 'BOTTOM'):
            # Laid like the bottom: Length along +X, Width toward the front.
            obj.rotation_euler = (0.0, 0.0, 0.0)
            part.set_input('Mirror Y', True)
            part.set_input('Mirror Z', False)
            length, width = width, depth - t
        else:
            # Stood like a side: Length up, Width toward the front,
            # Thickness along +X.
            obj.rotation_euler = (0.0, math.radians(-90), 0.0)
            part.set_input('Mirror Y', True)
            part.set_input('Mirror Z', True)
            length = z_hi - z_lo
        obj.location = position
        part.set_input('Length', length)
        part.set_input('Width', width)
        part.set_input('Thickness', t)


def apply(root):
    """Build, update or remove the chase on a solved cabinet root."""
    s = spec(root)
    if s is None:
        if any(c.get(ROLE_KEY) == CUTTER_ROLE for c in root.children):
            cleanup(root)
        return
    cage = GeoNodeCage(root)
    width, depth_max, height = (cage.get_input('Dim X'), cage.get_input('Dim Y'),
                                cage.get_input('Dim Z'))
    span = _extents(s, width)
    if span is None:
        cleanup(root)
        return
    x_lo, x_hi = span
    depth = min(float(s['depth']), depth_max)
    z_lo, z_hi = _z_span(s, height)
    cutter = _cutter(root)
    _shape_cutter(cutter, s, x_lo, x_hi, depth, z_lo, z_hi, height)
    _apply_cuts(root, cutter, s)
    _build_panels(root, s, x_lo, x_hi, depth, z_lo, z_hi, height)
    # The applied spec in meters, for drawings and reports.
    root['PIPE_CHASE_LOCATION'] = s['location']
    root['PIPE_CHASE_WIDTH'] = x_hi - x_lo
    root['PIPE_CHASE_DEPTH'] = depth
    root['PIPE_CHASE_HEIGHT'] = z_hi - z_lo
    root['PIPE_CHASE_Z'] = z_lo
