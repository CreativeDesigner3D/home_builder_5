"""A floating shelf that turns a corner.

One shelf, one product: Turn Corner carries it round its left or right
end onto the next wall as a second leg, the return. An inside corner is
where two walls meet in front of the shelf, an outside corner where the
shelf wraps the end of its wall. Every length is an overall one: the
shelf's Width and its Return Length both run to the corner itself (on an
outside corner, to the shelf's own outer corner), so they overlap in the
corner square.

Two constructions. A one-piece L has a single top and bottom board cut
to the L, its grain running along the main leg, for a box that is
laminated after it is built. A mitered shelf is two boxes, every board
cut on the 45 through the corner and the grain running with each leg.

The geometry is worked out for a right turn and mirrored for a left one.
A leg's own space is that of a straight shelf: x along it, y from its
front (-depth) to the wall (0).
"""

import math

import bpy
from mathutils import Euler, Matrix, Vector

from ...hb_types import GeoNodeCage, GeoNodeCutpart, GeoNodeWall
from ...units import inch
from .solver_frameless import (_solve_angled_cut,
                               prompt as _prompt, set_modifier, set_part)

TURN_KEY = 'Turn Corner'
KIND_KEY = 'Corner Type'
RETURN_KEY = 'Return Length'
BUILD_KEY = 'Corner Construction'
KEYS = (TURN_KEY, KIND_KEY, RETURN_KEY, BUILD_KEY)

TURNS = ("None", "Left", "Right")
KINDS = ("Inside", "Outside")
BUILDS = ("One-Piece L", "Mitered")
NONE, LEFT, RIGHT = range(3)
INSIDE, OUTSIDE = range(2)
ONE_PIECE, MITERED = range(2)

# The turn the shelf was last fitted to its walls for: picking a turn
# anywhere (the menu, the dialog, the inspector) runs it to the corner.
FITTED_KEY = 'hb_shelf_turn_fitted'
# (x, width) before and after that, so an untouched shelf made straight
# again goes back to where it was.
BEFORE_KEY = 'hb_shelf_before_turn'
# The depth an outside corner was last fitted for.
DEPTH_KEY = 'hb_shelf_turn_depth'
RETURN_DEFAULT = inch(36.0)

RETURN_ROLES = ('SHELF_RETURN_FRONT', 'SHELF_RETURN_TOP',
                'SHELF_RETURN_BOTTOM', 'SHELF_RETURN_END')
_CUTTERS = ('SHELF_MITER_MAIN', 'SHELF_MITER_RETURN')
_MITER_MOD = 'Corner Miter'
_NOTCH_MOD = 'Corner Notch'
_ROUTE_MOD = 'LED Route'
_ROUTE_RETURN_MOD = 'LED Route Return'
_SURFACES = ('Top Surface', 'Bottom Surface', 'Edge W1', 'Edge W2',
             'Edge L1', 'Edge L2')


def add_prompts(root):
    """Shelves built before the option get it on their next solve."""
    if KEYS[-1] in root:
        return
    add = root.home_builder.add_property
    add(TURN_KEY, 'COMBOBOX', NONE, combobox_items=list(TURNS))
    add(KIND_KEY, 'COMBOBOX', INSIDE, combobox_items=list(KINDS))
    add(RETURN_KEY, 'DISTANCE', 0.0)
    add(BUILD_KEY, 'COMBOBOX', ONE_PIECE, combobox_items=list(BUILDS))


def turn(root):
    return int(root.get(TURN_KEY, NONE) or NONE)


def is_shelf(root):
    return root is not None and root.get('PART_TYPE') == 'FLOATING_SHELF'


# ---- Fitting to the walls ------------------------------------------------------

def _heading(wall_obj):
    return wall_obj.matrix_world.to_euler().z


def next_wall(root, side):
    """``(wall object, INSIDE / OUTSIDE)`` of the wall the shelf turns
    onto at its ``side``; ``(None, None)`` when nothing meets its wall
    there, ``(wall, None)`` when the walls are not square."""
    wall = root.parent
    if (wall is None or not wall.get('IS_WALL_BP')
            or abs(math.sin(root.rotation_euler.z)) > 1e-3
            or math.cos(root.rotation_euler.z) < 0.0):
        return None, None
    other = GeoNodeWall(wall).get_connected_wall(
        'right' if side == RIGHT else 'left', include_loop_seam=True)
    if other is None:
        return None, None
    a, b = _heading(wall), _heading(other.obj)
    bend = math.sin(b - a if side == RIGHT else a - b)
    if abs(abs(bend) - 1.0) > 0.002:
        return other.obj, None
    # Products stand on a wall's -Y side, so the room is inside a wall
    # chain that turns clockwise.
    return other.obj, INSIDE if bend < 0.0 else OUTSIDE


def _clear_run(root, wall, side, z0, z1):
    """How far along ``wall`` from the corner nothing hangs at the
    shelf's height."""
    length = float(GeoNodeWall(wall).get_input('Length') or 0.0)
    free = length
    for obj in wall.children:
        if obj is root or not (obj.get('IS_FRAMELESS_CABINET_CAGE')
                               or obj.get('IS_FRAMELESS_PRODUCT_CAGE')
                               or obj.get('IS_FACE_FRAME_CABINET_CAGE')
                               or obj.get('IS_APPLIANCE')):
            continue
        try:
            cage = GeoNodeCage(obj)
            dx, dz = cage.get_input('Dim X'), cage.get_input('Dim Z')
        except Exception:
            continue
        if (abs(math.sin(obj.rotation_euler.z)) > 1e-3
                or obj.location.z >= z1 or obj.location.z + dz <= z0):
            continue
        x0, x1 = obj.location.x, obj.location.x + dx
        free = min(free, max(x0 if side == RIGHT else length - x1, 0.0))
    return free


def fit(root):
    """Run a shelf that was just given a turn to the corner on that side,
    its other end staying put, and give the return a length."""
    side = turn(root)
    if root.get(FITTED_KEY, NONE) == side:
        _follow_depth(root, side)
        return
    root[FITTED_KEY] = side
    cage = GeoNodeCage(root)
    before = root.pop(BEFORE_KEY, None)
    if before is not None:
        x, w, x_fit, w_fit = before
        if (abs(root.location.x - x_fit) < 1e-5
                and abs(cage.get_input('Dim X') - w_fit) < 1e-5):
            root.location.x = x
            cage.set_input('Dim X', w)
    if side == NONE:
        return
    width, depth, thick = (cage.get_input(n)
                           for n in ('Dim X', 'Dim Y', 'Dim Z'))
    wall, kind = next_wall(root, side)
    if wall is not None and kind is None:
        # The walls do not meet square: nothing to turn.
        root[TURN_KEY] = root[FITTED_KEY] = NONE
        return
    room = RETURN_DEFAULT
    if wall is not None:
        root[KIND_KEY] = kind
        past = depth if kind == OUTSIDE else 0.0
        x0, x1 = root.location.x, root.location.x + width
        if side == RIGHT:
            x1 = float(GeoNodeWall(root.parent).get_input('Length')) + past
        else:
            x0 = -past
        if x1 - x0 > depth:
            before = (root.location.x, width)
            root.location.x = x0
            cage.set_input('Dim X', x1 - x0)
            root[BEFORE_KEY] = before + (root.location.x,
                                         cage.get_input('Dim X'))
        z = root.location.z
        free = _clear_run(root, wall, side, z, z + thick) + past
        if free > depth + inch(3.0):
            room = min(room, free)
    if float(root.get(RETURN_KEY, 0.0) or 0.0) <= 0.0:
        root[RETURN_KEY] = room
    root[DEPTH_KEY] = depth


def _follow_depth(root, side):
    """A shelf wrapping an outside corner reaches past it by its depth:
    a new depth moves its outer corner, the backs staying on the walls."""
    if side == NONE:
        return
    cage = GeoNodeCage(root)
    depth = cage.get_input('Dim Y')
    more = depth - float(root.get(DEPTH_KEY, depth))
    root[DEPTH_KEY] = depth
    if abs(more) < 1e-6 or int(root.get(KIND_KEY, INSIDE)) != OUTSIDE:
        return
    if side == LEFT:
        root.location.x -= more
    cage.set_input('Dim X', cage.get_input('Dim X') + more)
    root[RETURN_KEY] = float(root.get(RETURN_KEY, 0.0)) + more


# ---- Building ------------------------------------------------------------------

def _leg_frame(side, kind, width, depth, length):
    """The return leg's own space in the shelf's."""
    if side == RIGHT:
        return (Matrix.Translation((width, 0.0, 0.0))
                @ Matrix.Rotation(math.radians(-90.0), 4, 'Z')
                if kind == INSIDE else
                Matrix.Translation((width - depth, -depth, 0.0))
                @ Matrix.Rotation(math.radians(90.0), 4, 'Z'))
    return (Matrix.Translation((0.0, -length, 0.0))
            @ Matrix.Rotation(math.radians(90.0), 4, 'Z')
            if kind == INSIDE else
            Matrix.Translation((depth, length - depth, 0.0))
            @ Matrix.Rotation(math.radians(-90.0), 4, 'Z'))


def _copy_finish(src, dst):
    """A return part wears what its counterpart on the main leg does."""
    if src is None:
        return
    a, b = GeoNodeCutpart(src), GeoNodeCutpart(dst)
    for name in _SURFACES:
        try:
            b.set_input(name, a.get_input(name))
        except Exception:
            pass
    dst.color = src.color
    for key in ('Finish Top', 'Finish Bottom'):
        if key in src:
            dst[key] = src[key]


def _return_part(root, parts, role, source):
    part = parts.get(role)
    if part is None:
        from .types_products import _add_part
        name = {'SHELF_RETURN_FRONT': 'Return Front',
                'SHELF_RETURN_TOP': 'Return Top',
                'SHELF_RETURN_BOTTOM': 'Return Bottom',
                'SHELF_RETURN_END': 'Return End'}[role]
        part = _add_part(root, name, role).obj
        parts[role] = part
        _copy_finish(source, part)
    return part


def _mirrors(part, axes):
    cut = GeoNodeCutpart(part)
    for axis in 'XYZ':
        cut.set_input('Mirror ' + axis, axis in axes)


def _drop(parts, role):
    part = parts.pop(role, None)
    if part is not None:
        bpy.data.objects.remove(part, do_unlink=True)


def _drop_miter(root, parts):
    for part in parts.values():
        mod = part.modifiers.get(_MITER_MOD)
        if mod is not None:
            part.modifiers.remove(mod)
    for role in _CUTTERS:
        _drop(parts, role)


def _ensure(part, node, name, **inputs):
    """A part modifier, made the first time it is wanted."""
    if part.modifiers.get(name) is None:
        mod = GeoNodeCutpart(part).add_part_modifier(node, name)
        for key, value in inputs.items():
            mod.set_input(key.replace('_', ' '), value)


def clear(root, parts):
    """Back to a straight shelf."""
    _drop_miter(root, parts)
    for role in RETURN_ROLES:
        _drop(parts, role)
    for role in ('SHELF_TOP', 'SHELF_BOTTOM'):
        part = parts.get(role)
        if part is not None:
            set_modifier(part, _NOTCH_MOD, visible=False)
            set_modifier(part, _ROUTE_RETURN_MOD, visible=False)


def solve(root, parts, dim_x, dim_y, dim_z):
    """Turn a shelf already solved as a straight one. Its front, top and
    bottom are recut for the corner and the return is built."""
    side = turn(root)
    if side == NONE:
        if any(role in parts for role in RETURN_ROLES):
            clear(root, parts)
        return
    w, d, h = dim_x, dim_y, dim_z
    mt = float(_prompt(root, 'Material Thickness', inch(0.75)))
    kind = int(root.get(KIND_KEY, INSIDE) or 0)
    miter = int(root.get(BUILD_KEY, ONE_PIECE) or 0) == MITERED
    inside = kind == INSIDE
    length = max(float(root.get(RETURN_KEY, 0.0) or 0.0), d + mt)
    right = side == RIGHT
    far_flag, near_flag = (('Finish Right', 'Finish Left') if right
                           else ('Finish Left', 'Finish Right'))
    end_in = mt if bool(root.get(far_flag, True)) else 0.0
    near_in = mt if bool(root.get(near_flag, True)) else 0.0

    def across(x0, x1):
        """A span along the main leg, mirrored for a left turn."""
        return (x0, x1) if right else (w - x1, w - x0)

    def along(t0, t1):
        """A span along the return, measured from the corner."""
        return (t0, t1) if right else (length - t1, length - t0)

    # The end panel at the corner gives way to the return.
    corner_panel = parts.get('SHELF_RIGHT_PANEL' if right
                             else 'SHELF_LEFT_PANEL')
    if corner_panel is not None:
        corner_panel.hide_viewport = corner_panel.hide_render = True

    front = parts.get('SHELF_FRONT')
    x0, x1 = across(0.0, w - d + mt if inside else w)
    if front is not None:
        set_part(front, (x0, -d, 0.0), length=x1 - x0, width=h, thickness=mt)

    frame = _leg_frame(side, kind, w, d, length)

    def put(part, loc, rot, **sizes):
        """Place a part by where it would go on a straight shelf."""
        m = frame @ Matrix.Translation(loc) @ Euler(
            tuple(math.radians(a) for a in rot)).to_matrix().to_4x4()
        part.rotation_euler = m.to_euler()
        set_part(part, m.translation, thickness=mt, visible=True, **sizes)

    part = _return_part(root, parts, 'SHELF_RETURN_FRONT', front)
    _mirrors(part, 'Y')
    # A mitered front reaches the 45; a butted one stops at the other's
    # face, the main front running past on an outside corner.
    start = (d - mt if inside else 0.0) if miter else (d if inside else mt)
    t0, t1 = along(start, length)
    put(part, (t0, -d, 0.0), (-90, 0, 0), length=t1 - t0, width=h)

    end_source = parts.get('SHELF_LEFT_PANEL' if right else 'SHELF_RIGHT_PANEL')
    if end_in > 0.0:
        part = _return_part(root, parts, 'SHELF_RETURN_END', end_source)
        _mirrors(part, 'XY' if right else 'XYZ')
        part['Finish Top'], part['Finish Bottom'] = (
            (False, True) if right else (True, False))
        put(part, (length if right else 0.0, 0.0, 0.0), (-90, 0, 90),
            length=d - mt, width=h)
    else:
        _drop(parts, 'SHELF_RETURN_END')

    depth = float(_prompt(root, 'LED Route Depth', inch(0.25)))
    for name, z, mirror in (('Top', h, 'Z'), ('Bottom', 0.0, '')):
        board = parts.get('SHELF_' + name.upper())
        if board is None:
            continue
        inset = float(_prompt(root, 'LED Inset ' + name, inch(2)))
        groove = float(_prompt(root, 'LED Width ' + name, inch(0.5)))
        lit = bool(root.get('Include LED Route ' + name, False))
        role = 'SHELF_RETURN_' + name.upper()
        if miter:
            stop = 0.0 if inside else mt
            x0, x1 = across(near_in, w - stop)
            set_part(board, (x0, -d + mt, z), length=x1 - x0, width=d - mt,
                     thickness=mt)
            set_modifier(board, _NOTCH_MOD, visible=False)
            set_modifier(board, _ROUTE_RETURN_MOD, visible=False)
            set_modifier(board, _ROUTE_MOD, (('End X', x1 - x0 + 0.01),))
            other = _return_part(root, parts, role, board)
            _mirrors(other, mirror)
            t0, t1 = along(stop, length - end_in)
            put(other, (t0, -d + mt, z), (0, 0, 0),
                length=t1 - t0, width=d - mt)
            _ensure(other, 'CPM_CUTOUT', _ROUTE_MOD, Flip_Z=name == 'Top')
            set_modifier(other, _ROUTE_MOD,
                         (('X', -0.01), ('Y', inset), ('End X', t1 - t0 + 0.01),
                          ('End Y', inset + groove), ('Route Depth', depth)),
                         visible=lit)
            continue
        _drop(parts, role)
        # One board the shape of the L, a notch out of the rectangle
        # round it.
        if inside:
            bx, by = across(near_in, w), (-length + end_in, 0.0)
            notch = (w - d + mt - near_in, length - end_in - d + mt)
        else:
            bx, by = (across(near_in, w - mt),
                      (-d + mt, length - d - end_in))
            notch = (w - d - near_in, length - d - end_in)
        set_part(board, (bx[0], by[0], z), length=bx[1] - bx[0],
                 width=by[1] - by[0], thickness=mt)
        _ensure(board, 'CPM_CORNERNOTCH', _NOTCH_MOD)
        set_modifier(board, _NOTCH_MOD,
                     (('X', max(notch[0], 0.0)), ('Y', max(notch[1], 0.0)),
                      ('Route Depth', mt + 0.01), ('Flip X', not right),
                      ('Flip Y', not inside)), visible=True)
        # The groove turns the corner with the shelf, its two runs
        # meeting in the corner square.
        gy = (-d + mt + inset, -d + mt + inset + groove)
        if inside:
            near = w - d + mt + inset
            run = across(-0.01, near + groove)
            rx, ry = across(near, near + groove), (-length - 0.01, gy[1])
        else:
            near = w - mt - inset - groove
            run = across(-0.01, near + groove)
            rx, ry = across(near, near + groove), (gy[0], length - d + 0.01)
        _ensure(board, 'CPM_CUTOUT', _ROUTE_RETURN_MOD, Flip_Z=name == 'Top')
        for mod, xs, ys in ((_ROUTE_MOD, run, gy),
                            (_ROUTE_RETURN_MOD, rx, ry)):
            set_modifier(board, mod,
                         (('X', xs[0] - bx[0]), ('Y', ys[0] - by[0]),
                          ('End X', xs[1] - bx[0]), ('End Y', ys[1] - by[0]),
                          ('Route Depth', depth)), visible=lit)

    if not miter:
        _drop_miter(root, parts)
        return
    # The 45, from the shelf's front corner to the corner at the walls,
    # taken so that what it cuts away lies to the right of it.
    a, b = (((w - d, -d), (w, 0.0)) if inside else ((w, -d), (w - d, 0.0)))
    if not right:
        a, b = (w - b[0], b[1]), (w - a[0], a[1])
    main = [parts[r] for r in ('SHELF_FRONT', 'SHELF_TOP', 'SHELF_BOTTOM')
            if r in parts]
    back = [parts[r] for r in RETURN_ROLES[:3] if r in parts]
    for targets, (p, q), role in ((main, (a, b), _CUTTERS[0]),
                                  (back, (b, a), _CUTTERS[1])):
        span = math.hypot(q[0] - p[0], q[1] - p[1])
        u = ((q[0] - p[0]) / span, (q[1] - p[1]) / span)
        _solve_angled_cut(root, targets, (p, u, (u[1], -u[0]), span),
                          d * 2.0, h, role=role, mod_name=_MITER_MOD)


def return_span(root):
    """``(corner, far end)`` of the return's back line in the shelf's own
    space, or None for a straight shelf."""
    side = turn(root)
    if side == NONE:
        return None
    cage = GeoNodeCage(root)
    w, d = cage.get_input('Dim X'), cage.get_input('Dim Y')
    length = float(root.get(RETURN_KEY, 0.0) or 0.0)
    frame = _leg_frame(side, int(root.get(KIND_KEY, 0) or 0), w, d, length)
    ends = [frame @ Vector((x, 0.0, 0.0)) for x in (0.0, length)]
    return tuple(ends if side == RIGHT else reversed(ends))
