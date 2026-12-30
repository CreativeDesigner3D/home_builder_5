"""Loose backs: a finished back placed on its own behind a row of cabinets.

The back of a cabinet always lands at the end of its sides. A loose back
stands wherever the island needs it, a void behind the cabinets or between
the legs, with its own width, height and thickness. Its face looks away from
the cabinets, as the front of any product does, and its back plane is what
the distance behind them is measured to.
"""

import math

from ... import hb_utils
from ...units import inch
from . import applied_boards

TAG = 'IS_LOOSE_BACK'
ROLE = 'LOOSE_BACK_PANEL'

MIN_THICKNESS = inch(0.25)
# Cabinets further away than this are another run, not the one it backs.
REACH = inch(72.0)
# How far the back may stand into a cabinet and still count as behind it.
INTO = inch(1.0)
# The least the two must overlap, along the run and in height.
OVERLAP = inch(1.0)
ANGLE_TOL = math.radians(1.0)

# What the face of the back is: flat, or carved like a cabinet's textured
# finished back. The texture settings (shiplap width and direction,
# beadboard pattern and stock, v-groove spacing) are the same fields a
# cabinet uses, kept on the back's own cabinet properties. Beadboard and
# shiplap are built from their boards on a backer (applied_boards.py), and
# the thickness follows from those.
CONDITION_ITEMS = [
    ('FINISHED', "Finished", "A flat finished panel"),
    ('BEADBOARD', "Beadboard", "Vertical quirk-bead grooves"),
    ('SHIPLAP', "Shiplap", "Nickel-gap plank reveals"),
    ('V_GROOVE', "V-Groove", "Vertical v-groove cuts"),
    ('PANELED', "Paneled", "Rails and stiles with inset panels"),
]
TEXTURED = ('BEADBOARD', 'SHIPLAP', 'V_GROOVE')
# A paneled back is a standalone panel (rails, stiles, inset panels) kept
# as a child of the back and sized to it; the flat panel is hidden.
PANELED_MEMBER = 'hb_loose_back_member'
# Stamped on the panel so drawings and lists can read the condition
# without the property group.
CONDITION_KEY = 'hb_loose_back_condition'


# The backer thickness set by hand; missing follows the type.
BACKER_KEY = 'hb_loose_back_backer'
# The thickness to go back to when the face stops being built from boards.
FLAT_DEPTH_KEY = 'hb_loose_back_flat_depth'
# The thickness its boards last gave it.
BUILT_DEPTH_KEY = 'hb_loose_back_built_depth'


def is_loose_back(obj):
    return obj is not None and bool(obj.get(TAG))


def slab_mesh(width, depth, height):
    """(verts, faces) of a plain slab in the cage's own space."""
    verts = [(x, y, z) for z in (0.0, height)
             for x, y in ((0.0, 0.0), (width, 0.0),
                          (width, -depth), (0.0, -depth))]
    return verts, [[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4],
                   [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


def condition(root):
    props = getattr(root, 'loose_back', None)
    return getattr(props, 'condition', 'FINISHED') if props else 'FINISHED'


def is_built_up(root):
    return applied_boards.is_built_up(condition(root))


def backer(root):
    """The backer's thickness as the back is set now."""
    return applied_boards.backer_thickness(
        condition(root), float(root.get(BACKER_KEY, 0.0)))


def set_backer(root, value):
    standard = applied_boards.standard_backer(condition(root))
    if value <= 0.0 or abs(value - standard) < 1e-5:
        if BACKER_KEY in root:
            del root[BACKER_KEY]
    else:
        root[BACKER_KEY] = applied_boards.limit_backer(condition(root), value)


def fit_thickness(root):
    """Hold a face built from boards to the thickness they add up to, and
    give the back its own thickness again when it stops being one. The
    side toward the cabinets stays where it is."""
    from . import types_face_frame as tff
    cab = root.face_frame_cabinet
    was = float(root.get(BUILT_DEPTH_KEY, cab.depth))
    rear = shows_rear(root)
    if is_built_up(root):
        depth = applied_boards.total_thickness(
            condition(root), cab.beadboard_material,
            float(root.get(BACKER_KEY, 0.0)))
        if FLAT_DEPTH_KEY not in root:
            root[FLAT_DEPTH_KEY] = cab.depth
        root[BUILT_DEPTH_KEY] = depth
    elif FLAT_DEPTH_KEY in root:
        depth = float(root[FLAT_DEPTH_KEY])
        del root[FLAT_DEPTH_KEY]
        if BUILT_DEPTH_KEY in root:
            del root[BUILT_DEPTH_KEY]
    else:
        return
    change = depth - was
    if rear and abs(change) > 1e-6:
        # Its cabinets are on the -Y side: grow the other way.
        from mathutils import Vector
        root.location += (root.matrix_basis.to_3x3()
                          @ Vector((0.0, change, 0.0)))
    if abs(cab.depth - depth) > 1e-6:
        with tff.suspend_recalc():
            cab.depth = depth


def build_boards(root, panel, width, depth, height, rear):
    """The boards of a beadboard or shiplap back. ``panel`` is already the
    backer (see backer_mesh)."""
    cab = root.face_frame_cabinet
    cond = condition(root)

    def place(x, y, z):
        return ((width - x, -y, z) if rear else (x, y - depth, z))

    applied_boards.build(
        root, True, cond, width, height, place,
        material=cab.beadboard_material,
        wide=cab.beadboard_pattern == 'WIDE',
        shiplap_width=inch(float(cab.shiplap_board_width)),
        upright=cab.shiplap_direction == 'VERTICAL',
        surface=panel.data.materials[0] if panel.data.materials else None)
    thick = backer(root)
    applied_boards.stamp(panel, applied_boards.BACKER, "Plywood",
                         width, height, thick)


def backer_mesh(root, width, depth, height, rear):
    """(verts, faces) of the backer, behind the boards."""
    thick = min(backer(root), depth)
    verts, faces = slab_mesh(width, thick, height)
    if rear:
        verts = [(x, y - (depth - thick), z) for x, y, z in verts]
    return verts, faces


def shows_rear(root):
    """True when the side at y=0 is the one that shows. A back's face is
    its front, at -depth, as on any product; one set down facing the same
    way as its cabinets has them in front of it, and shows its other
    side."""
    found = behind(root)
    return bool(found and found[1] > 0.0)


def carve(part_obj, cab, cond, width, depth, height, rear=False):
    """Write the textured face into the panel's mesh: the same carving a
    cabinet's textured back gets, turned from the carving's own axes
    (X up the panel, Y across it, the face on z=0 going +z into the
    stock) into the back's (X across, Z up, the face on y=-depth, or on
    y=0 for ``rear``)."""
    from mathutils import Matrix
    from . import types_face_frame as tff
    try:
        pitch = float(cab.shiplap_board_width) * 0.0254
    except (ValueError, TypeError, AttributeError):
        pitch = tff.TEXTURED_SHIPLAP_PITCH
    tff.FaceFrameCabinet._textured_panel_mesh(
        part_obj, height, width, depth, cond, False,
        shiplap_pitch=pitch,
        shiplap_vertical=tff._shiplap_vertical(cab),
        v_groove_spacing=tff._v_groove_spacing(cab),
        beadboard_spacing=tff._cabinet_beadboard_spacing(cab))
    turn = Matrix(((0.0, -1.0, 0.0, 0.0),
                   (0.0, 0.0, -1.0, 0.0),
                   (1.0, 0.0, 0.0, 0.0),
                   (0.0, 0.0, 0.0, 1.0)))
    if not rear:
        # Half a turn, over the same footprint.
        turn = Matrix(((-1.0, 0.0, 0.0, width),
                       (0.0, -1.0, 0.0, -depth),
                       (0.0, 0.0, 1.0, 0.0),
                       (0.0, 0.0, 0.0, 1.0))) @ turn
    part_obj.data.transform(turn)
    part_obj.data.update()


def paneled_member(root, face=True):
    """The panel standing in for ``face``: True on a loose back, which has
    one; a half wall names which of its two."""
    return next((c for c in root.children
                 if c.get(PANELED_MEMBER) == face), None)


def build_paneled(root, width, depth, height, face=True,
                  name="Loose Back Paneled", location=(0.0, 0.0, 0.0),
                  turn=0.0):
    """Make or resize a paneled member. A panel shows its frame on its
    front, at -depth, and is flush across y=0."""
    from . import types_face_frame as tff
    member = paneled_member(root, face)
    stale = member is None
    if member is None:
        panel = tff.PanelFaceFrameCabinet()
        panel.create(name, bay_qty=1)
        member = panel.obj
        member.parent = root
        member[PANELED_MEMBER] = face
    # The style's finish reaches the panel's parts when it rebuilds.
    style = root.get('STYLE_NAME')
    if style and member.get('STYLE_NAME') != style:
        member['STYLE_NAME'] = style
        stale = True
    member[CONDITION_KEY] = 'PANELED'
    member.location = location
    member.rotation_euler = (0.0, 0.0, turn)
    pp = member.face_frame_cabinet
    # One rebuild for the whole change, queued with any the writes start.
    with tff.suspend_recalc():
        for attr, value in (('width', width), ('height', height),
                            ('depth', depth)):
            if abs(getattr(pp, attr) - value) > 1e-6:
                setattr(pp, attr, value)
                stale = True
        if stale:
            tff.recalculate_face_frame_cabinet(member)
    return member


def remove_paneled(root, face=True):
    member = paneled_member(root, face)
    if member is not None:
        from . import types_face_frame as tff
        tff._remove_root_with_children(member)


def _cabinets(root):
    from . import types_face_frame
    for scene in root.users_scene:
        for obj in scene.objects:
            if (obj is not root
                    and obj.get(types_face_frame.TAG_CABINET_CAGE)
                    and not obj.get('IS_LEG_PRODUCT')
                    and obj.face_frame_cabinet.cabinet_type != 'PANEL'
                    and obj.face_frame_cabinet.corner_type == 'NONE'):
                yield obj
        break


def behind(root):
    """(gap, sign) for the nearest cabinets this back stands behind: the
    distance from their back plane, and which way along the back's own Y
    opens it up. None when it is behind none."""
    cab = root.face_frame_cabinet
    inv = hb_utils.world_matrix(root).inverted()
    best = None
    for obj in _cabinets(root):
        other = obj.face_frame_cabinet
        m = inv @ hb_utils.world_matrix(obj)
        turn = abs(math.atan2(m[1][0], m[0][0]))
        at = m.translation
        if abs(turn - math.pi) < ANGLE_TOL:
            # Back to back: the cabinet runs out past the back's own back.
            x0, x1, gap, sign = at.x - other.width, at.x, at.y, -1.0
        elif turn < ANGLE_TOL:
            # Set down facing the same way as the cabinets.
            x0, x1 = at.x, at.x + other.width
            gap, sign = -cab.depth - at.y, 1.0
        else:
            continue
        if (min(x1, cab.width) - max(x0, 0.0) < OVERLAP
                or min(at.z + other.height, cab.height) - max(at.z, 0.0)
                < OVERLAP
                or not -INTO <= gap <= REACH):
            continue
        if best is None or gap < best[0]:
            best = (gap, sign)
    return best


def distance(root):
    found = behind(root)
    return max(found[0], 0.0) if found else 0.0


def set_distance(root, value):
    """Slide the back to stand ``value`` behind the cabinets in front of it."""
    found = behind(root)
    if found is None:
        return
    gap, sign = found
    from mathutils import Vector
    root.location += (root.matrix_basis.to_3x3()
                      @ Vector((0.0, sign * (min(max(value, 0.0), REACH) - gap),
                                0.0)))
