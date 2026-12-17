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


def is_loose_back(obj):
    return obj is not None and bool(obj.get(TAG))


def slab_mesh(width, depth, height):
    """(verts, faces) of a plain slab in the cage's own space."""
    verts = [(x, y, z) for z in (0.0, height)
             for x, y in ((0.0, 0.0), (width, 0.0),
                          (width, -depth), (0.0, -depth))]
    return verts, [[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4],
                   [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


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
