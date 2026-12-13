"""Drawer slides under, or beside, drawer boxes and rollouts.

Every slide is a member that rides the box and one that stays with the
cabinet when the drawer opens. Slides of one kind and length share their
meshes with every other like them in the file. They are models to look at
and draw from -- they carry no size, price or machining of their own.

Off until the project's Show Drawer Slides is turned on, so a file that
never asks for them never carries them.
"""
import bmesh
import bpy
from mathutils import Matrix

from . import door_hinges
from ... import accessory_registry, hb_utils
from ...units import inch

SHOW_KEY = 'hb_show_drawer_slides'
TAG = 'IS_CABINET_DRAWER_SLIDE'
ROLE = 'DRAWER_SLIDE'
HOST = 'drawer_slides'

UNDERMOUNT, SIDE_MOUNT, EDGE_MOUNT = 'Undermount', 'Side Mount', 'Edge Mount'
# Lengths (inches) of a slide whose product entry lists none.
RUNNER_LENGTHS_IN = {
    UNDERMOUNT: (21.0, 18.0, 15.0, 12.0, 9.0),
    EDGE_MOUNT: tuple(range(12, 29, 2)),
    SIDE_MOUNT: tuple(range(12, 29, 2)),
}
SIDE_THICKNESS = inch(0.625)


# ---- Switch ----------------------------------------------------------------

def shown():
    """One switch for the project, kept on its main scene."""
    scene = door_hinges._main_scene()
    return bool(scene is not None and scene.get(SHOW_KEY, False))


def _get_shown(_self):
    return shown()


def _set_shown(_self, value):
    value = bool(value)
    if value == shown():
        return
    door_hinges._main_scene()[SHOW_KEY] = value
    if value:
        door_hinges.rebuild_all()
    else:
        for obj in [o for o in bpy.data.objects if o.get(TAG)]:
            bpy.data.objects.remove(obj, do_unlink=True)


def switch_property():
    return bpy.props.BoolProperty(
        name="Show Drawer Slides",
        description="Show the slides on every drawer box and rollout in the "
                    "project, in the kind picked for the drawer or its style",
        get=_get_shown, set=_set_shown)


# ---- Which slide -----------------------------------------------------------

def kind_of(name):
    """How a slide, by its catalog name, mounts. One with no name, or a
    name that does not say, reads as an undermount."""
    name = (name or '').lower()
    if 'undermount' in name:
        return UNDERMOUNT
    if 'edge' in name:
        return EDGE_MOUNT
    if name.startswith('kv') or 'side mount' in name:
        return SIDE_MOUNT
    return UNDERMOUNT


def _entry(name):
    # Styles and products space the same slide's name differently.
    plain = (name or '').replace(' ', '').lower()
    if not plain:
        return {}
    return next((it for it in accessory_registry.get_items(HOST)
                 if (it.get('name') or '').replace(' ', '').lower() == plain),
                {})


def length_for(name, depth):
    """The longest slide that fits a box `depth` deep, or None."""
    lengths = (_entry(name).get('runner_lengths_in')
               or RUNNER_LENGTHS_IN[kind_of(name)])
    return max((inch(float(n)) for n in lengths
                if inch(float(n)) <= depth + inch(0.01)), default=None)


# ---- Models ----------------------------------------------------------------
# Built for the left side of a box: X into the box from the outside of its
# side, Y back from its front, Z up from its bottom edge. The right side
# is the same mesh mirrored.

def _build(bm, kind, rides, length, gap, drop, side, height):
    def box(x0, x1, y0, y1, z0, z1):
        door_hinges._box(bm, x0, x1, y0, y1, z0, z1)

    if kind == UNDERMOUNT:
        # In the recess under the drawer bottom, inside the box's side.
        if rides:
            box(side + 0.001, side + 0.030, side, length, 0.004, 0.011)
            box(side + 0.004, side + 0.026, side, side + 0.045, -0.001, 0.004)
        else:
            box(-gap, -gap + 0.0015, 0.0, length, -drop, 0.028)
            box(-gap, side + 0.028, 0.0, length, -drop, -drop + 0.002)
            box(side + 0.005, side + 0.025, 0.0, length, -drop + 0.002, 0.003)
    elif kind == SIDE_MOUNT:
        half = height / 2.0
        if rides:
            box(-gap * 0.3, 0.0, 0.0, length, -half * 0.55, half * 0.55)
            box(-gap * 0.5, -gap * 0.3, 0.0, length, -half * 0.3, half * 0.3)
        else:
            box(-gap, -gap * 0.8, 0.0, length, -half, half)
            for z0, z1 in ((-half, -half * 0.75), (half * 0.75, half)):
                box(-gap * 0.8, -gap * 0.3, 0.0, length, z0, z1)
    elif rides:
        # Wraps the bottom edge of the box's side.
        box(-gap * 0.2, 0.0, 0.0, length, -0.0015, 0.018)
        box(-gap * 0.2, 0.012, 0.0, length, -0.003, -0.0015)
        box(-gap * 0.7, -gap * 0.2, 0.0, length, 0.014, 0.018)
    else:
        box(-gap, -gap * 0.85, 0.0, length, -min(drop, 0.006), 0.034)
        box(-gap * 0.85, -gap * 0.3, 0.0, length, 0.006, 0.009)


def _mesh(*spec):
    kind, rides, length, gap, drop, side, height = spec
    # Everything that shapes the mesh is in its name, to the tenth of a mm.
    name = "Drawer Slide %s %s %s" % (
        kind, 'Box' if rides else 'Cabinet',
        ' '.join('%.1f' % (v * 1000.0)
                 for v in (length, gap, drop, side, height)))
    mesh = bpy.data.meshes.get(name)
    if mesh is None or mesh.library is not None:
        mesh = bpy.data.meshes.new(name)
        bm = bmesh.new()
        _build(bm, *spec)
        bm.to_mesh(mesh)
        bm.free()
        mesh.materials.append(door_hinges._material())
    return mesh


# ---- Placement -------------------------------------------------------------

def clear(parent):
    for obj in [c for c in parent.children if c.get(TAG)]:
        bpy.data.objects.remove(obj, do_unlink=True)


def parts(dims, gap, drop, name='', side=SIDE_THICKNESS, length=None):
    """(riding, fixed) parts of the two slides of a box, as (mesh, matrix)
    in the box's own space (origin at its front bottom left corner).
    `gap` is the room beside the box for a slide, `drop` the room under
    it. The slide is the longest that fits, or `length` for a box that
    comes with its own. Nothing for a box too short for any slide."""
    width, depth, height = dims
    if length is None:
        length = length_for(name, depth)
    if length is None or length <= side or width <= side * 4.0:
        return [], []
    kind = kind_of(name)
    gap = max(gap, 0.001)
    drop = min(max(drop * 0.9, 0.003), 0.011)
    tall = min(0.0457, height * 0.8)
    up = (Matrix.Translation((0.0, 0.0, height / 2.0))
          if kind == SIDE_MOUNT else Matrix())
    ends = (up, Matrix.Translation((width, 0.0, 0.0))
            @ Matrix.Diagonal((-1.0, 1.0, 1.0, 1.0)) @ up)
    return tuple(
        [(_mesh(kind, rides, length, gap, drop, side, tall), m)
         for m in ends]
        for rides in (True, False))


def place(parent, wanted, like):
    """`parent` carries exactly the `wanted` (mesh, matrix) parts, in the
    collections `like` is in. Parts already there are moved rather than
    remade."""
    have = [c for c in parent.children if c.get(TAG)]
    for obj in have[len(wanted):]:
        bpy.data.objects.remove(obj, do_unlink=True)
    for i, (mesh, matrix) in enumerate(wanted):
        if i < len(have):
            obj = have[i]
            obj.data = mesh
        else:
            obj = hb_utils.new_object("Drawer Slide", mesh)
            for coll in (list(like.users_collection)
                         or [bpy.context.scene.collection]):
                coll.objects.link(obj)
            obj.parent = parent
            obj[TAG] = True
            obj['hb_part_role'] = ROLE
            # Looked at, not picked: a click goes to the drawer.
            obj.hide_select = True
        obj[door_hinges.NOT_DRAWN] = True
        obj.matrix_basis = matrix


def moved(wanted, matrix):
    return [(mesh, matrix @ m) for mesh, m in wanted]
