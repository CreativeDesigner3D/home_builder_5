"""Which cabinet shares a square blind corner with each end of a cabinet.

A cabinet between two walls can stand in two blind corners, so every end
keeps its own partner's name (``HB_BLIND_PAIR_LEFT`` / ``_RIGHT``). The
older ``HB_BLIND_PAIR`` has room for one, the corner set up last: it is
still written, and it is what a file from before the per-end stamps has.
"""
import bpy
from mathutils import Vector

from ... import hb_utils

KEY = 'HB_BLIND_PAIR'
SIDES = ('LEFT', 'RIGHT')


def opposite(side):
    return 'RIGHT' if side == 'LEFT' else 'LEFT'


def _cabinet(name, root):
    obj = bpy.data.objects.get(name or '')
    if (obj is None or obj is root
            or not obj.get('IS_FACE_FRAME_CABINET_CAGE')):
        return None
    return obj


def _shared_end(root, other):
    """The end of root that is in a blind corner with other: both stiles
    there are Blind and one of the two leaves its void. Where that fits
    both ends, it is the end standing nearer to other."""
    def blind(obj, side):
        return getattr(obj.face_frame_cabinet,
                       f'{side.lower()}_stile_type') == 'BLIND'
    fits = [side for side in SIDES
            if blind(root, side) and blind(other, opposite(side))
            and (f'HB_BLIND_VOID_{side}' in root
                 or f'HB_BLIND_VOID_{opposite(side)}' in other)]
    if len(fits) == 1:
        return fits[0]

    def ends(obj):
        matrix = hb_utils.world_matrix(obj)
        return [(matrix @ Vector((x, 0.0, 0.0))).xy
                for x in (0.0, obj.face_frame_cabinet.width)]
    theirs = ends(other)
    left, right = (min((end - o).length for o in theirs)
                   for end in ends(root))
    return 'LEFT' if left <= right else 'RIGHT'


def partner(root, side, search=False):
    """The cabinet in the corner at root's ``side`` end, or None.

    ``search``: when the only stamp is the older one and it names the
    cabinet at the other end, look for the cabinet that names root as its
    own partner in this corner, then in the corner itself.
    """
    own = f'{KEY}_{side}'
    if own in root:
        return _cabinet(root[own], root)
    last = _cabinet(root.get(KEY), root)
    if last is None:
        return None
    if _shared_end(root, last) == side:
        return last
    if not search:
        return None
    for obj in bpy.data.objects:
        if (obj is not root and obj is not last and KEY in obj
                and obj.get('IS_FACE_FRAME_CABINET_CAGE')
                and partner(obj, opposite(side)) is root
                and _shared_end(root, obj) == side):
            return obj
    if f'HB_BLIND_VOID_{side}' in root:
        from .operators import ops_placement
        return ops_placement._find_placed_for_blind(root, side)
    return None


def settle(root):
    """Give each end its own stamp while the older one still says who was
    there, before another corner of the cabinet is set up."""
    if KEY not in root:
        return
    for side in SIDES:
        if f'{KEY}_{side}' in root:
            continue
        other = partner(root, side, search=True)
        if other is not None:
            root[f'{KEY}_{side}'] = other.name


def stamp(blind_obj, blind_side, placed_obj):
    """Pair the two cabinets of a corner; their other ends keep theirs."""
    for obj, side, other in (
            (blind_obj, blind_side, placed_obj),
            (placed_obj, opposite(blind_side), blind_obj)):
        settle(obj)
        obj[f'{KEY}_{side}'] = other.name
        obj[KEY] = other.name


def clear(root, side):
    """Take the partner off one end."""
    settle(root)
    root.pop(f'{KEY}_{side}', None)
    left = root.get(f'{KEY}_{opposite(side)}')
    if left:
        root[KEY] = left
    else:
        root.pop(KEY, None)
