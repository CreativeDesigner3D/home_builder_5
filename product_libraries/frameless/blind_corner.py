"""Where two frameless runs meet in an inside corner.

The run placed first stands in the corner; the second one butts its
doors. One of two things is wanted there: the first run's corner cabinet
becomes a blind corner, held a little off the wall, or the corner is
left empty (a void) with a filler on each run. Either way both runs show
the same reveal, measured from the front of the other run's boxes, and
the cabinets that were equal in width before are equal again after.

Widths along a run are read and written in the wall's own frame, so runs
on the back of a wall (turned 180) work the same.
"""
import math

import bpy
from mathutils import Vector

from ... import hb_project, hb_types, hb_utils, units
from . import solver_frameless, types_frameless, types_products

inch = units.inch

# A corner only counts as square within this.
ANGLE_TOL = math.radians(5.0)
# How close a placed cabinet's end is to the other run's fronts to be
# standing against it.
MEET_TOL = inch(1.0)
TOUCH_TOL = inch(0.1)
# The narrowest a cabinet may come out when a run is evened up.
MIN_CABINET_WIDTH = inch(6.0)


def _settings():
    return bpy.context.scene.hb_frameless


def default_void():
    return float(getattr(_settings(), 'blind_corner_void', inch(1.0)))


def default_reveal():
    return float(getattr(_settings(), 'blind_corner_reveal', inch(3.0)))


def _depth(cab):
    return abs(hb_types.GeoNodeCage(cab).get_input('Dim Y'))


def _width(cab):
    return hb_types.GeoNodeCage(cab).get_input('Dim X')


def _reversed(cab):
    """Whether the cabinet stands on the back of its wall."""
    return math.cos(cab.rotation_euler.z) < 0.0


def wall_span(cab):
    """(low, high) of a cabinet along its wall."""
    x, w = cab.location.x, _width(cab)
    return (x - w, x) if _reversed(cab) else (x, x + w)


def set_wall_span(cab, low, high):
    hb_types.GeoNodeCage(cab).set_input('Dim X', high - low)
    cab.location.x = high if _reversed(cab) else low


def _wall_length(wall):
    return hb_types.GeoNodeWall(wall).get_input('Length')


def _z_range(cab):
    z = cab.location.z
    return z, z + hb_types.GeoNodeCage(cab).get_input('Dim Z')


def _levels_meet(a, b):
    a0, a1 = _z_range(a)
    b0, b1 = _z_range(b)
    return a0 < b1 - TOUCH_TOL and b0 < a1 - TOUCH_TOL


def is_run_cabinet(obj):
    """A plain straight frameless cabinet standing along its wall."""
    if not obj.get('IS_FRAMELESS_CABINET_CAGE'):
        return False
    if obj.parent is None or 'IS_WALL_BP' not in obj.parent:
        return False
    if abs(math.sin(obj.rotation_euler.z)) > 0.02:
        return False
    try:
        return (solver_frameless.carcass_kind(obj)
                in solver_frameless.STRAIGHT_KINDS)
    except Exception:
        return False


def even_run(cab, corner_low):
    """The cabinets that go on from `cab` away from the corner at the
    same width it has: the ones laid out as one even run with it. The
    corner cabinet first. `corner_low` says the corner is at the low end."""
    run = [cab]
    # A blind corner cabinet is even with the others by its doors.
    width = _width(cab)
    if cab.get('IS_BLIND_CORNER'):
        width -= float(cab.get('Blind Width', 0.0))
    back = _reversed(cab)
    others = [o for o in cab.parent.children
              if o is not cab and is_run_cabinet(o)
              and _reversed(o) == back and _levels_meet(o, cab)
              and not o.get('IS_BLIND_CORNER')
              and abs(_width(o) - width) <= inch(0.0625)]
    while True:
        low, high = wall_span(run[-1])
        edge = high if corner_low else low
        found = None
        for o in others:
            o_low, o_high = wall_span(o)
            if (o not in run
                    and abs((o_low if corner_low else o_high) - edge) <= TOUCH_TOL):
                found = o
                break
        if found is None:
            return run
        run.append(found)


def _square(wall_a, wall_b):
    ax = (wall_a.matrix_world.to_3x3() @ Vector((1, 0, 0))).normalized()
    bx = (wall_b.matrix_world.to_3x3() @ Vector((1, 0, 0))).normalized()
    return abs(math.acos(max(-1.0, min(1.0, ax.dot(bx))))
               - math.pi / 2.0) <= ANGLE_TOL


def find_corner(placed):
    """The corner a run of just-placed cabinets makes with the run on a
    connected wall, as a dict, or None: ``neighbor`` (that run's corner
    cabinet), ``placed`` (this run's), ``placed_low`` / ``neighbor_low``
    (whether each has the corner at the low end of its wall)."""
    placed = [c for c in placed if is_run_cabinet(c)
              and not c.get('IS_BLIND_CORNER')]
    if not placed:
        return None
    wall = placed[0].parent
    length = _wall_length(wall)
    wall_geo = hb_types.GeoNodeWall(wall)
    to_wall = wall.matrix_world.inverted()
    for direction in ('left', 'right'):
        try:
            adj = wall_geo.get_connected_wall(direction=direction,
                                              include_loop_seam=True)
        except Exception:
            adj = None
        if not adj or not _square(wall, adj.obj):
            continue
        low = direction == 'left'
        cab = (min if low else max)(placed, key=lambda c: wall_span(c)[0])
        span = wall_span(cab)
        edge = span[0] if low else length - span[1]
        corner = wall.matrix_world @ Vector((0.0 if low else length, 0, 0))
        cab_y = (cab.matrix_local @ Vector((0.0, -_depth(cab) / 2.0, 0.0))).y
        best = None
        for other in adj.obj.children:
            if not is_run_cabinet(other) or not _levels_meet(other, cab):
                continue
            w, d = _width(other), _depth(other)
            pts = [to_wall @ (other.matrix_world @ Vector(p))
                   for p in ((0, 0, 0), (w, 0, 0), (0, -d, 0), (w, -d, 0))]
            # On the side of this wall the cabinet stands on.
            if (sum(p.y for p in pts) < 0.0) != (cab_y < 0.0):
                continue
            reach = max((p.x if low else length - p.x) for p in pts)
            if abs(edge - reach) > MEET_TOL:
                continue
            near = min(abs(p.y) for p in pts)
            if best is None or near < best[0]:
                best = (near, other)
        # It has to stand in the corner, not further along its wall.
        if best is None or best[0] > _depth(cab):
            continue
        neighbor = best[1]
        if neighbor.get('IS_BLIND_CORNER'):
            continue
        ends = [(adj.obj.matrix_world @ Vector((x, 0, 0)) - corner).length
                for x in (0.0, _wall_length(adj.obj))]
        return {'neighbor': neighbor, 'placed': cab, 'placed_low': low,
                'neighbor_low': ends[0] <= ends[1]}
    return None


def _start(cab, corner_low):
    """How far off the corner a run cabinet stands."""
    low, high = wall_span(cab)
    return low if corner_low else _wall_length(cab.parent) - high


def _filler_beside(cab, corner_low):
    """The filler standing against the cabinet's corner end, or None."""
    edge = wall_span(cab)[0 if corner_low else 1]
    for obj in cab.parent.children:
        if not obj.get('IS_CORNER_FILLER') or not _levels_meet(obj, cab):
            continue
        if _reversed(obj) != _reversed(cab):
            continue
        if abs(wall_span(obj)[1 if corner_low else 0] - edge) <= TOUCH_TOL:
            return obj
    return None


def _corner_neighbor(cab, low):
    """(cabinet, whether its corner end is its wall's low end) for the
    nearest run cabinet on the wall this end of the cabinet's wall
    meets, (None, None) when there is none."""
    wall = cab.parent
    try:
        adj = hb_types.GeoNodeWall(wall).get_connected_wall(
            direction='left' if low else 'right', include_loop_seam=True)
    except Exception:
        adj = None
    if not adj or not _square(wall, adj.obj):
        return None, None
    corner = wall.matrix_world @ Vector((_corner_x(cab, low), 0, 0))
    ends = [(adj.obj.matrix_world @ Vector((x, 0, 0)) - corner).length
            for x in (0.0, _wall_length(adj.obj))]
    adj_low = ends[0] <= ends[1]
    to_wall = wall.matrix_world.inverted()
    cab_y = (cab.matrix_local @ Vector((0.0, -_depth(cab) / 2.0, 0.0))).y
    best = None
    for other in adj.obj.children:
        if not is_run_cabinet(other) or not _levels_meet(other, cab):
            continue
        middle = to_wall @ (other.matrix_world @ Vector(
            (_width(other) / 2.0, -_depth(other) / 2.0, 0.0)))
        if (middle.y < 0.0) != (cab_y < 0.0):
            continue
        start = _start(other, adj_low)
        if best is None or start < best[0]:
            best = (start, other)
    return (best[1], adj_low) if best is not None else (None, None)


def _blind_low(cab):
    """Whether a blind corner cabinet's corner is at its wall's low end."""
    return (cab.get('Blind Side') != 'Right') != _reversed(cab)


def placed_corner(cab):
    """The corner a run cabinet already stands in, built as a blind or a
    void, or None. The same dict as find_corner, with how it is built:
    ``mode``, ``void`` and ``reveal``. ``placed`` is None for a blind
    cabinet with nothing standing against it yet."""
    if cab is None or not is_run_cabinet(cab):
        return None
    blind = bool(cab.get('IS_BLIND_CORNER'))
    for low in (True, False):
        if blind and low != _blind_low(cab):
            continue
        other, other_low = _corner_neighbor(cab, low)
        if blind:
            nb, nb_low, run, run_low = cab, low, other, other_low
        elif other is None:
            continue
        elif other.get('IS_BLIND_CORNER'):
            if _blind_low(other) != other_low:
                continue
            nb, nb_low, run, run_low = other, other_low, cab, low
        else:
            reveal = _start(other, other_low) - _depth(cab)
            if (reveal > TOUCH_TOL
                    and abs(_start(cab, low) - _depth(other) - reveal)
                    <= TOUCH_TOL
                    and _filler_beside(cab, low) is not None
                    and _filler_beside(other, other_low) is not None):
                return {'neighbor': cab, 'neighbor_low': low,
                        'placed': other, 'placed_low': other_low,
                        'mode': 'VOID', 'void': default_void(),
                        'reveal': reveal}
            continue
        reveal = float(nb.get(solver_frameless.BLIND_REVEAL_KEY,
                              default_reveal()))
        void = max(_start(nb, nb_low), 0.0)
        if (run is not None and (run.get('IS_BLIND_CORNER')
                or abs(_start(run, run_low) - _depth(nb) - reveal) > MEET_TOL)):
            run = None
        if run is None and not blind:
            continue
        # With nothing against it, only one near the corner is at it.
        if run is None and void > default_reveal():
            continue
        return {'neighbor': nb, 'neighbor_low': nb_low,
                'placed': run, 'placed_low': run_low, 'mode': 'BLIND',
                'void': void, 'reveal': reveal,
                # How deep a run the blind was sized for.
                'depth': float(nb.get('Blind Width', 0.0)) + void - reveal}
    return None


# ---- Building ------------------------------------------------------------

def make_blind(cab, corner_low, width):
    """Turn a run cabinet into a blind corner cabinet, its blind `width`
    wide at the corner end. What it holds moves into the door opening."""
    cab['IS_BLIND_CORNER'] = True
    cab['Blind Side'] = 'Left' if corner_low != _reversed(cab) else 'Right'
    if 'BLIND_PANEL' not in solver_frameless.carcass_parts(cab):
        part = types_frameless.CabinetPart()
        part.create('Blind Panel')
        part.obj.parent = cab
        part.obj[solver_frameless.PART_ROLE_KEY] = 'BLIND_PANEL'
        part.obj.rotation_euler = (math.radians(90), math.radians(-90), 0)
        part.set_input('Mirror Y', True)
    if 'Blind Width' in cab:
        cab['Blind Width'] = width
    else:
        cab.home_builder.add_property('Blind Width', 'DISTANCE', width)


def unmake_blind(cab):
    """Turn a blind corner cabinet back into a plain one."""
    parts = solver_frameless.carcass_parts(cab)
    for role in ('BLIND_PANEL', 'BLIND_FILLER'):
        part = parts.get(role)
        if part is not None:
            bpy.data.objects.remove(part, do_unlink=True)
    for key in ('IS_BLIND_CORNER', 'Blind Side', 'Blind Width',
                types_frameless.BLIND_VOID_KEY,
                solver_frameless.BLIND_REVEAL_KEY,
                solver_frameless.BLIND_FRONT_KEY):
        if key in cab:
            del cab[key]
    for child in cab.children:
        for key in (solver_frameless.BLIND_SPAN_KEY,
                    solver_frameless.BLIND_PANEL_THICKNESS_KEY):
            if child.get('IS_FRAMELESS_BAY_CAGE') and key in child:
                del child[key]


def _single_door(cab, opening, blind_side=None):
    """Under 24" a pair becomes one door; on a blind corner it is hinged
    away from the corner, so it swings clear of the opening."""
    if opening >= types_frameless.SINGLE_DOOR_MAX_WIDTH - 1e-6:
        return
    for obj in cab.children_recursive:
        if 'Door Swing' in obj and int(obj['Door Swing']) == 2:
            obj['Door Swing'] = 1 if blind_side == 'Left' else 0


def _corner_x(cab, low):
    return 0.0 if low else _wall_length(cab.parent)


def _lay_out(run, corner_low, start, widths):
    """Stand the run's cabinets one after another from `start` off the
    corner, at these widths."""
    corner = _corner_x(run[0], corner_low)
    at = start
    for cab, width in zip(run, widths):
        if corner_low:
            set_wall_span(cab, corner + at, corner + at + width)
        else:
            set_wall_span(cab, corner - at - width, corner - at)
        at += width


def _reach(run, corner_low):
    """How far from the corner the run's outer end is."""
    low, high = wall_span(run[-1])
    return high if corner_low else _wall_length(run[0].parent) - low


def _remove_fillers(cab, corner_low, upto):
    """Take out the wall scribe fillers between the corner and `upto`."""
    corner = _corner_x(cab, corner_low)
    for obj in list(cab.parent.children):
        if not obj.get('IS_CORNER_FILLER') or not _levels_meet(obj, cab):
            continue
        if _reversed(obj) != _reversed(cab):
            continue
        if abs(sum(wall_span(obj)) / 2.0 - corner) < upto:
            for child in reversed(list(obj.children_recursive)):
                bpy.data.objects.remove(child, do_unlink=True)
            bpy.data.objects.remove(obj, do_unlink=True)


def _add_filler(cab, corner_low, start, width):
    """A filler beside the run's corner cabinet, `start` off the corner."""
    from .operators.ops_placement import wall_filler_name
    filler = types_products.CornerFiller()
    filler.width = width
    filler.height = hb_types.GeoNodeCage(cab).get_input('Dim Z')
    filler.depth = _depth(cab) + types_products.FRONT_THICKNESS
    has_kick = cab.get('CABINET_TYPE') in ('BASE', 'TALL')
    filler.toe_kick_height = (
        float(cab.get('Toe Kick Height', 0.0)) if has_kick else 0.0)
    filler.toe_kick_setback = (
        float(cab.get('Toe Kick Setback', 0.0)) if has_kick else 0.0)
    filler.kick_piece = (types_products.scribe_filler_toe_kick_piece()
                         and _settings().default_toe_kick_type != 'Ladder Style')
    filler.cabinet_on_right = corner_low != _reversed(cab)
    filler.create(wall_filler_name(cab.get('CABINET_TYPE')))
    obj = filler.obj
    # It stands against the other run, not a wall: nothing to trim.
    obj[types_products.TRIM_SCRIBE_KEY] = 0.0
    obj.parent = cab.parent
    obj.location = (0.0, cab.location.y, cab.location.z)
    obj.rotation_euler = cab.rotation_euler
    _lay_out([obj], corner_low, start, [width])
    types_products.recalculate_product(obj)
    bpy.ops.hb_frameless.assign_cabinet_style(cabinet_name=obj.name)
    hb_utils.run_calc_fix(bpy.context, obj)
    bpy.ops.hb_frameless.toggle_mode(search_obj_name=obj.name)
    return obj


def _fit_filler(cab, corner_low, filler, start, width):
    """The filler beside the run's corner cabinet, resized where there
    is one already so it keeps its own options and style."""
    if filler is None:
        filler = _add_filler(cab, corner_low, start, width)
        styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
        index = int(cab.get('CABINET_STYLE_INDEX', 0))
        if 0 <= index < len(styles):
            filler['CABINET_STYLE_INDEX'] = index
            filler['CABINET_STYLE_NAME'] = styles[index].name
            styles[index].assign_style_to_cabinet(filler)
        return
    _lay_out([filler], corner_low, start, [width])
    types_products.recalculate_product(filler)
    hb_utils.run_calc_fix(bpy.context, filler)


def edit_corner(corner, mode, void, reveal, equalize=True):
    """Rebuild a placed_corner another way. Returns an error message, or
    None when built."""
    if mode == 'VOID' and corner['placed'] is None:
        return "There is no run on the other wall to leave the corner to"
    plan = plan_corner(corner, mode, void, reveal, equalize)
    if plan['error']:
        return plan['error']
    nb, cab = corner['neighbor'], corner['placed']
    nb_low, cab_low = corner['neighbor_low'], corner['placed_low']
    view_layer = bpy.context.view_layer
    picked = [o for o in bpy.context.selected_objects]
    active = view_layer.objects.active
    nb_filler = _filler_beside(nb, nb_low)
    cab_filler = _filler_beside(cab, cab_low) if cab is not None else None
    _lay_out(plan['nb_run'], nb_low, plan['nb_start'], plan['nb_widths'])
    if cab is not None:
        _lay_out(plan['cab_run'], cab_low, plan['cab_start'],
                 plan['cab_widths'])
    if mode == 'BLIND':
        make_blind(nb, nb_low, plan['blind'])
        nb[types_frameless.BLIND_VOID_KEY] = void
        nb[solver_frameless.BLIND_REVEAL_KEY] = reveal
        _single_door(nb, plan['nb_widths'][0] - plan['blind'],
                     nb['Blind Side'])
    elif nb.get('IS_BLIND_CORNER'):
        unmake_blind(nb)
    for obj in plan['nb_run'] + plan['cab_run']:
        if not obj.get('IS_BLIND_CORNER'):
            _single_door(obj, _width(obj))
        hb_utils.run_calc_fix(bpy.context, obj)
        hb_utils.run_calc_fix(bpy.context, obj)
    if mode == 'BLIND' and corner['mode'] != 'BLIND':
        # The new panel, in the cabinet's own style.
        styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
        index = int(nb.get('CABINET_STYLE_INDEX', 0))
        if 0 <= index < len(styles):
            styles[index].apply_materials_to_cabinet(nb)
    if cab is not None:
        _fit_filler(cab, cab_low, cab_filler, _depth(nb), reveal)
    if mode == 'VOID':
        _fit_filler(nb, nb_low, nb_filler, _depth(cab), reveal)
    elif nb_filler is not None:
        for child in reversed(list(nb_filler.children_recursive)):
            bpy.data.objects.remove(child, do_unlink=True)
        bpy.data.objects.remove(nb_filler, do_unlink=True)
    view_layer.update()
    # Adding a filler lets go of what was picked.
    for obj in picked:
        try:
            obj.select_set(True)
        except (ReferenceError, RuntimeError):
            pass
    try:
        view_layer.objects.active = active
    except ReferenceError:
        pass
    return None


def plan_corner(corner, mode, void, reveal, equalize):
    """The sizes this corner would come out at, as a dict with ``error``
    set when it cannot be done."""
    nb, cab = corner['neighbor'], corner['placed']
    nb_low, cab_low = corner['neighbor_low'], corner['placed_low']
    nb_run = even_run(nb, nb_low) if equalize else [nb]
    if cab is None:
        cab_run, depth = [], corner['depth']
    else:
        cab_run = even_run(cab, cab_low) if equalize else [cab]
        depth = _depth(cab)
    nb_end = _reach(nb_run, nb_low)
    cab_end = _reach(cab_run, cab_low) if cab_run else 0.0
    error = None
    if mode == 'BLIND':
        # The doors start a reveal past the other run's boxes.
        blind = depth + reveal - void
        nb_start = void
        least = solver_frameless.BLIND_MIN_DOOR_OPENING + inch(1.5)
        problem = "Not enough room in the other run for a blind corner"
    else:
        blind = 0.0
        nb_start = depth + reveal
        least = MIN_CABINET_WIDTH
        problem = "Not enough room to leave the corner empty"
    nb_each = (nb_end - nb_start - blind) / len(nb_run)
    cab_start = _depth(nb) + reveal
    cab_each = ((cab_end - cab_start) / len(cab_run) if cab_run
                else MIN_CABINET_WIDTH)
    if blind < 0.0 or nb_each < least:
        error = problem
    elif cab_each < MIN_CABINET_WIDTH:
        error = "Not enough room for the filler beside the corner"
    return {'error': error, 'blind': blind,
            'nb_run': nb_run, 'nb_start': nb_start,
            'nb_widths': [blind + nb_each] + [nb_each] * (len(nb_run) - 1),
            'cab_run': cab_run, 'cab_start': cab_start,
            'cab_widths': [cab_each] * len(cab_run)}


def apply_corner(corner, mode, void, reveal, equalize=True):
    """Build the corner. Returns an error message, or None when built."""
    plan = plan_corner(corner, mode, void, reveal, equalize)
    if plan['error']:
        return plan['error']
    nb, cab = corner['neighbor'], corner['placed']
    nb_low, cab_low = corner['neighbor_low'], corner['placed_low']
    low, high = wall_span(nb)
    was = low if nb_low else _wall_length(nb.parent) - high
    _remove_fillers(nb, nb_low, was + TOUCH_TOL)
    _lay_out(plan['nb_run'], nb_low, plan['nb_start'], plan['nb_widths'])
    _lay_out(plan['cab_run'], cab_low, plan['cab_start'], plan['cab_widths'])
    if mode == 'BLIND':
        make_blind(nb, nb_low, plan['blind'])
        nb[types_frameless.BLIND_VOID_KEY] = void
        nb[solver_frameless.BLIND_REVEAL_KEY] = reveal
        _single_door(nb, plan['nb_widths'][0] - plan['blind'],
                     nb['Blind Side'])
    run = plan['nb_run'] + plan['cab_run']
    for obj in run:
        if not obj.get('IS_BLIND_CORNER'):
            _single_door(obj, _width(obj))
        # Twice: the fronts settle on what the first pass gave them.
        hb_utils.run_calc_fix(bpy.context, obj)
        hb_utils.run_calc_fix(bpy.context, obj)
    if mode == 'BLIND':
        # The new panel, in the cabinet's own style.
        styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
        index = int(nb.get('CABINET_STYLE_INDEX', 0))
        if 0 <= index < len(styles):
            styles[index].apply_materials_to_cabinet(nb)
    _add_filler(cab, cab_low, _depth(nb), reveal)
    if mode == 'VOID':
        _add_filler(nb, nb_low, _depth(cab), reveal)
    return None
