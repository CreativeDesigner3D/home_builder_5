"""Concealed hinges on hinged doors.

Each hinge is two objects sharing two meshes with every other hinge in
the file: a cup that rides the door, and an arm and mounting plate that
stay with the cabinet when the door swings. They are models to look at
and draw from -- they carry no size, price or machining of their own.

Off until the project's Show Hinges is turned on, so a file that never
asks for them never carries them.
"""
import math

import bmesh
import bpy
from mathutils import Matrix, Vector

from ... import hb_utils
from ...units import inch

SHOW_KEY = 'hb_show_hinges'
TAG = 'IS_CABINET_HINGE'
ROLE = 'HINGE'

CUP_MESH = 'Concealed Hinge Cup'
ARM_MESH = 'Concealed Hinge Arm'
FRAME_ARM_MESH = 'Concealed Hinge Frame Arm'
MATERIAL = 'Hinge Nickel'

# Hinge centers from the top and bottom of a door, and how many it
# takes by its height.
END_MARGIN = inch(3.0)
COUNT_STEPS = ((inch(96.17), 7), (inch(81.17), 6), (inch(66.17), 5),
               (inch(51.17), 4), (inch(36.17), 3))
# Center of the 35mm cup from the hinge edge; a door lapping further
# over what it hangs on has it bored past that, so the cup clears it.
CUP_FROM_EDGE = 0.0223
CUP_PAST_SIDE = 0.005
CUP_RADIUS = 0.0175


# ---- Switch ----------------------------------------------------------------

def _main_scene():
    from ... import hb_project
    return hb_project.get_main_scene() or bpy.context.scene


def shown():
    """One switch for the project, kept on its main scene."""
    scene = _main_scene()
    return bool(scene is not None and scene.get(SHOW_KEY, False))


def _get_shown(_self):
    return shown()


def _set_shown(_self, value):
    value = bool(value)
    if value == shown():
        return
    _main_scene()[SHOW_KEY] = value
    if value:
        rebuild_all()
    else:
        for obj in [o for o in bpy.data.objects if o.get(TAG)]:
            bpy.data.objects.remove(obj, do_unlink=True)


def switch_property():
    return bpy.props.BoolProperty(
        name="Show Hinges",
        description="Show the concealed hinges on every hinged door in the "
                    "project. Doors whose style is set to another kind of "
                    "hinge show none",
        get=_get_shown, set=_set_shown)


def rebuild_all():
    from ..face_frame import types_face_frame
    from ..frameless import solver_frameless
    face_frame, frameless = [], []
    for obj in list(bpy.data.objects):
        if not obj.users_scene:
            continue
        if obj.get(types_face_frame.TAG_CABINET_CAGE):
            face_frame.append(obj)
        elif obj.get('IS_FRAMELESS_CABINET_CAGE'):
            frameless.append(obj)
    with types_face_frame.suspend_recalc():
        for obj in face_frame:
            types_face_frame.recalculate_face_frame_cabinet(obj)
    if frameless:
        solver_frameless.solve_roots(frameless)


# ---- Models ----------------------------------------------------------------
# Every mesh is built X along the hinge edge, Y into the door from it,
# Z out of the cabinet.

def _box(bm, x0, x1, y0, y1, z0, z1):
    bmesh.ops.create_cube(bm, size=1.0, matrix=(
        Matrix.Translation(((x0 + x1) / 2.0, (y0 + y1) / 2.0,
                            (z0 + z1) / 2.0))
        @ Matrix.Diagonal((x1 - x0, y1 - y0, z1 - z0, 1.0))))


def _cylinder(bm, radius, x, y, z0, z1, segments):
    bmesh.ops.create_cone(
        bm, cap_ends=True, segments=segments, radius1=radius, radius2=radius,
        depth=z1 - z0, matrix=Matrix.Translation((x, y, (z0 + z1) / 2.0)))


def _build_cup(bm):
    """Origin at the cup's center on the back of the door."""
    _cylinder(bm, CUP_RADIUS, 0.0, 0.0, 0.0, 0.0115, 32)
    _box(bm, -0.026, 0.026, 0.002, 0.016, -0.0015, 0.0)
    for x in (-0.0225, 0.0225):
        _cylinder(bm, 0.0038, x, 0.0095, -0.0025, -0.0015, 12)
    # The knuckle the arm is pinned to.
    _box(bm, -0.009, 0.009, -0.012, 0.004, -0.006, 0.0)


def _build_arm(bm, reach):
    """Origin on the side the door hangs on, level with the back of the
    door, with the arm running back `reach` into the cabinet."""
    _box(bm, -0.007, 0.007, 0.0015, 0.011, -reach, -0.003)
    wing = -min(0.037, reach * 0.7)
    _box(bm, -0.024, 0.024, 0.0, 0.0015, wing - 0.008, wing + 0.008)
    _box(bm, -0.009, 0.009, 0.0, 0.0015, -reach, -0.010)
    for x in (-0.016, 0.016):
        # Screw heads stand off the plate, so they turn on Y.
        bmesh.ops.create_cone(
            bm, cap_ends=True, segments=12, radius1=0.0038, radius2=0.0038,
            depth=0.0015, matrix=(Matrix.Translation((x, 0.0022, wing))
                                  @ Matrix.Rotation(math.pi / 2.0, 4, 'X')))


_BUILDERS = {
    CUP_MESH: _build_cup,
    ARM_MESH: lambda bm: _build_arm(bm, 0.062),
    FRAME_ARM_MESH: lambda bm: _build_arm(bm, 0.036),
}


def _material():
    mat = bpy.data.materials.get(MATERIAL)
    if mat is None:
        mat = bpy.data.materials.new(MATERIAL)
        mat.use_nodes = True
        bsdf = next((n for n in mat.node_tree.nodes
                     if n.type == 'BSDF_PRINCIPLED'), None)
        if bsdf is not None:
            bsdf.inputs['Base Color'].default_value = (0.6, 0.6, 0.58, 1.0)
            bsdf.inputs['Metallic'].default_value = 1.0
            bsdf.inputs['Roughness'].default_value = 0.35
        mat.diffuse_color = (0.6, 0.6, 0.58, 1.0)
    return mat


def _mesh(name):
    mesh = bpy.data.meshes.get(name)
    if mesh is None or mesh.library is not None:
        mesh = bpy.data.meshes.new(name)
        bm = bmesh.new()
        _BUILDERS[name](bm)
        bm.to_mesh(mesh)
        bm.free()
        mesh.materials.append(_material())
    return mesh


# ---- Placement -------------------------------------------------------------

def count_for(height):
    for limit, count in COUNT_STEPS:
        if height > limit:
            return count
    return 2


def is_concealed(hinge_name):
    """Whether a hinge, by its catalog name, is a concealed one. No name
    reads as concealed; barrel, knife and demountable hinges are not."""
    name = (hinge_name or '').lower()
    return not name or 'blumotion' in name or 'concealed' in name


def positions(height):
    """Hinge centers along the hinge edge."""
    count = count_for(height)
    margin = min(END_MARGIN, height / 4.0)
    step = (height - margin * 2.0) / (count - 1)
    return [margin + step * i for i in range(count)]


def _tagged(parent):
    return [c for c in parent.children if c.get(TAG)]


def clear(parent):
    for obj in _tagged(parent):
        bpy.data.objects.remove(obj, do_unlink=True)


def _place(parent, mesh_name, matrices, collections):
    """`parent` carries exactly these hinge parts. Parts already there
    are moved rather than remade."""
    have = _tagged(parent)
    for obj in have[len(matrices):]:
        bpy.data.objects.remove(obj, do_unlink=True)
    have = have[:len(matrices)]
    for i, matrix in enumerate(matrices):
        if i < len(have):
            obj = have[i]
            if obj.data.name != mesh_name:
                obj.data = _mesh(mesh_name)
        else:
            obj = hb_utils.new_object("Hinge", _mesh(mesh_name))
            for coll in collections:
                coll.objects.link(obj)
            obj.parent = parent
            obj[TAG] = True
            obj['hb_part_role'] = ROLE
            # Looked at, not picked: a click goes to the door.
            obj.hide_select = True
        obj.matrix_basis = matrix


def _edge_frames(hinge, mirrored, length, width, from_edge):
    """Door-local frames along the hinge edge, `from_edge` in from it.
    A door's X runs up its height and Z out of the cabinet; its width
    runs along -Y, or +Y when not `mirrored`. `hinge` is the edge by the
    door's own origin ('ORIGIN'), the one across from it ('FAR'), or
    'TOP' / 'BOTTOM'."""
    out = Vector((0.0, 0.0, 1.0))
    w = -1.0 if mirrored else 1.0
    if hinge in ('TOP', 'BOTTOM'):
        into = Vector((-1.0 if hinge == 'TOP' else 1.0, 0.0, 0.0))
        x = length - from_edge if hinge == 'TOP' else from_edge
        points = [Vector((x, w * p, 0.0)) for p in positions(width)]
    else:
        into = Vector((0.0, w if hinge == 'ORIGIN' else -w, 0.0))
        y = w * (from_edge if hinge == 'ORIGIN' else width - from_edge)
        points = [Vector((p, y, 0.0)) for p in positions(length)]
    along = into.cross(out)
    rot = Matrix((along, into, out)).transposed().to_4x4()
    return [Matrix.Translation(p) @ rot for p in points]


def fit(door, hinge, mirrored, length, width, overlay, closed=None):
    """Hinges for one door: cups on `door`, and, given where the door
    stands `closed` in what it hangs on, the arms there. `overlay` is how far the
    hinge edge laps the side (negative when the door is inset). Returns
    the arm matrices for the caller to place, since one host holds
    the arms of every door hung in it."""
    collections = list(door.users_collection) or [
        bpy.context.scene.collection]
    cup = max(CUP_FROM_EDGE, overlay + CUP_PAST_SIDE)
    _place(door, CUP_MESH,
           _edge_frames(hinge, mirrored, length, width, cup), collections)
    if closed is None:
        return []
    return [closed @ m for m in _edge_frames(hinge, mirrored, length, width,
                                             overlay)]


def place_arms(host, matrices, door, arm=ARM_MESH):
    collections = list(door.users_collection) if door is not None else []
    _place(host, arm, matrices,
           collections or [bpy.context.scene.collection])
