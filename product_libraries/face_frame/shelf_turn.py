"""Turning a floating shelf round a corner in one step.

Two shelves that meet at a corner already build as one L (the corner
joins in types_face_frame). This makes the second one: the shelf runs to
the corner, and a return of the same size and finish goes up on the next
wall, joined to it. The return belongs to the shelf it was made for, and
goes when that shelf is deleted or made straight again. Each leg's width
is its full wall dimension, so a leg is sized, drawn and counted the way
one placed by hand is.

Shelves linked in a stack turn together, their returns a stack of their
own.
"""

import uuid

import bpy

from ... import hb_utils
from ...hb_types import GeoNodeWall
from ...units import inch
from ..frameless import corner_shelf
from . import types_face_frame as tff

SIDES = ('LEFT', 'RIGHT')
_NUMBER = {'LEFT': corner_shelf.LEFT, 'RIGHT': corner_shelf.RIGHT}
_OTHER = {'LEFT': 'RIGHT', 'RIGHT': 'LEFT'}
# On a shelf, per side: the return was made by turning it, and where that
# end stood before, whether it was finished, and where turning put it.
MADE_KEY = {'LEFT': 'hb_shelf_turned_left', 'RIGHT': 'hb_shelf_turned_right'}


def is_shelf(root):
    return root is not None and bool(root.get(tff.FLOATING_SHELF_TAG))


def partner(root, side):
    """The shelf ``root`` is joined to at its ``side``, or None."""
    return next((p for s, p, _ps in tff.floating_shelf_corner_partners(root)
                 if s == side), None)


def returns(root):
    """``{side: return}`` for the returns made by turning ``root``."""
    out = {}
    for side in SIDES:
        other = partner(root, side) if MADE_KEY[side] in root else None
        if other is not None:
            out[side] = other
    return out


def made_for(root):
    """``(shelf, side)`` that ``root`` was made as the return of."""
    for _side, other, side in tff.floating_shelf_corner_partners(root):
        if MADE_KEY[side] in other:
            return other, side
    return None, None


def _stack(root):
    return [root] + tff.floating_shelf_group_members(root)


def _resize(root, x, width):
    root.location.x = x
    root.face_frame_cabinet.width = width


def _edge(root, side):
    """Where the shelf's end on ``side`` stands along its wall."""
    x = root.location.x
    return x if side == 'LEFT' else x + root.face_frame_cabinet.width


def _corner_finish(root, side):
    """The end at the corner reads its finish as a placed shelf's does."""
    from . import exposure
    ends = exposure.auto_floating_shelf_finish(root)
    prop = 'finish_' + side.lower()
    setattr(root.floating_shelf, prop, ends[SIDES.index(side)])


def _make_return(root, side, wall, kind, length):
    """A shelf like ``root`` on ``wall``, its near end at the corner."""
    from .props_hb_face_frame import get_style_props
    cab, shelf = root.face_frame_cabinet, root.floating_shelf
    unit = tff.FloatingShelfFaceFrameCabinet()
    unit.create("Floating Shelf")
    new = unit.obj
    with tff.suspend_recalc():
        new.face_frame_cabinet.width = length
        new.face_frame_cabinet.depth = cab.depth
        new.face_frame_cabinet.height = cab.height
        for prop in tff.FLOATING_SHELF_CORNER_SYNC_PROPS:
            setattr(new.floating_shelf, prop, getattr(shelf, prop))
    unit.recalculate()
    past = cab.depth if kind == corner_shelf.OUTSIDE else 0.0
    if side == 'RIGHT':
        x = -past
    else:
        x = float(GeoNodeWall(wall).get_input('Length')) + past - length
    new.parent = wall
    z = hb_utils.world_matrix(root).translation.z
    new.location = (x, 0.0, z - hb_utils.world_matrix(wall).translation.z)
    style = next((s for s in get_style_props().cabinet_styles
                  if s.name == root.get('STYLE_NAME')), None)
    if style is not None:
        style.assign_style_to_cabinet(new)
    return new


def turn(root, side):
    """Carry ``root``, and the shelves stacked with it, round the corner
    at its ``side``. Returns why not, or None when it is done."""
    if partner(root, side) is not None:
        return None
    number = _NUMBER[side]
    wall, kind = corner_shelf.next_wall(root, number)
    if wall is None:
        return "No wall meets this one at that end"
    if kind is None:
        return "The walls do not meet at a square corner there"
    if tff.detect_floating_shelf_corners(root) and partner(root, side):
        return None                     # a shelf was already there
    shelves = [s for s in _stack(root)
               if s.parent is root.parent and partner(s, side) is None]
    depth = root.face_frame_cabinet.depth
    past = depth if kind == corner_shelf.OUTSIDE else 0.0
    end = float(GeoNodeWall(root.parent).get_input('Length')) + past
    prop = 'finish_' + side.lower()
    before = {s: (s.location.x, s.face_frame_cabinet.width,
                  bool(getattr(s.floating_shelf, prop))) for s in shelves}
    spans = {}
    for s, (x, w, _f) in before.items():
        x0, x1 = (x, end) if side == 'RIGHT' else (-past, x + w)
        if x1 - x0 <= depth:
            return "The shelf is too far past that corner"
        spans[s] = (x0, x1 - x0)
    # One length for the stack: what the tightest of them has clear.
    length = corner_shelf.RETURN_DEFAULT
    for s in shelves:
        z = s.location.z
        free = past + corner_shelf._clear_run(
            root, wall, number, z, z + s.face_frame_cabinet.height)
        if free > depth + inch(3.0):
            length = min(length, free)
    made = []
    with tff.suspend_recalc():
        for s, (x, w) in spans.items():
            _resize(s, x, w)
    for s in shelves:
        new = _make_return(s, side, wall, kind, length)
        if kind == corner_shelf.INSIDE:
            _corner_finish(s, side)     # it runs into the wall there now
        from . import exposure
        ends = exposure.auto_floating_shelf_finish(new)
        new.floating_shelf.finish_left, new.floating_shelf.finish_right = ends
        tff.detect_floating_shelf_corners(s)
        if partner(s, side) is not new:
            hb_utils.delete_obj_and_children(new)
            continue
        x, w, finish = before[s]
        s[MADE_KEY[side]] = (x if side == 'LEFT' else x + w,
                             float(finish), _edge(s, side))
        made.append(new)
    if len(made) > 1:
        gid = uuid.uuid4().hex[:12]
        for new in made:
            new[tff.SHELF_GROUP_TAG] = gid
    return None if made else "The shelf could not be joined at that corner"


def straighten(root, side):
    """Take the return at ``side`` off a shelf that was turned there, and
    off the shelves stacked with it."""
    stack = _stack(root)
    sizes = {}
    for s in stack:
        other = returns(s).get(side)
        if other is None:
            s.pop(MADE_KEY[side], None)
            continue
        was, finish, fitted = s.pop(MADE_KEY[side])
        hb_utils.delete_obj_and_children(other)
        tff._clear_shelf_corner(s, side)
        setattr(s.floating_shelf, 'finish_' + side.lower(), bool(finish))
        # An end moved since it was turned stays where it was put.
        if abs(_edge(s, side) - fitted) < 1e-5:
            x0, x1 = _edge(s, 'LEFT'), _edge(s, 'RIGHT')
            x0, x1 = (was, x1) if side == 'LEFT' else (x0, was)
            if x1 - x0 > 0.0:
                sizes[s] = (x0, x1 - x0)
    # Sizes last: a linked shelf's width carries to the rest of its stack.
    with tff.suspend_recalc():
        for s, (x, width) in sizes.items():
            _resize(s, x, width)


def turned(root):
    """'NONE', 'LEFT', 'RIGHT' or 'BOTH': where ``root`` turns."""
    sides = list(returns(root))
    return 'BOTH' if len(sides) == 2 else sides[0] if sides else 'NONE'


def set_turned(root, value):
    """Turn or straighten ``root`` to match ``value``; the first reason
    a side could not be turned, or None."""
    want = SIDES if value == 'BOTH' else (value,)
    why = None
    for side in SIDES:
        have = side in returns(root)
        if have and side not in want:
            straighten(root, side)
        elif not have and side in want:
            why = turn(root, side) or why
    return why


def return_length(root, side):
    other = partner(root, side)
    return other.face_frame_cabinet.width if other is not None else 0.0


def set_return_length(root, side, value):
    """Size the leg past the corner at ``side``, its corner end staying
    in the corner."""
    link = next(((p, ps) for s, p, ps
                 in tff.floating_shelf_corner_partners(root) if s == side), None)
    if link is None:
        return
    other, near = link
    value = max(float(value), root.face_frame_cabinet.depth + inch(0.75))
    more = value - other.face_frame_cabinet.width
    with tff.suspend_recalc():
        for s in _stack(other):
            if near == 'RIGHT':
                s.location.x -= more
        other.face_frame_cabinet.width = value


def with_returns(roots):
    """What goes when ``roots`` are deleted: the returns made for them
    too. A return deleted by itself leaves its shelf straight."""
    out = list(roots)
    for root in roots:
        for other in returns(root).values():
            if other not in out:
                out.append(other)
    for root in list(out):
        shelf, side = made_for(root)
        if shelf is None or shelf in out:
            continue
        shelf.pop(MADE_KEY[side], None)
        tff._clear_shelf_corner(shelf, side)
        _corner_finish(shelf, side)
    return out
