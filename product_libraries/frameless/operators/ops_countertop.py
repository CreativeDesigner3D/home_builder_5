import bpy
import bmesh
import math
from mathutils import Vector
from .... import hb_types, hb_project, units
from ...common import countertop_common


def get_cabinet_depth(cab_obj):
    """Get the effective depth of a cabinet for countertop purposes."""
    cage = hb_types.GeoNodeCage(cab_obj)
    if cab_obj.get('IS_CORNER_CABINET'):
        left_d = cab_obj.get('Left Depth', 0)
        right_d = cab_obj.get('Right Depth', 0)
        return max(left_d, right_d) if (left_d or right_d) else cage.get_input('Dim Y')
    return cage.get_input('Dim Y')


# Laminate constructions are sized off the door faces and scribed into
# walls; a run end this close to the end of its wall is against the wall.
WALL_END_TOL = units.inch(1.0)
MAX_FRONT_PROUD = units.inch(2.0)


def uses_laminate_rules(props):
    return getattr(props, 'countertop_construction', 'STANDARD') != 'STANDARD'


def front_proud(cabinets):
    """How far the doors and drawer fronts stand in front of the cabinet
    boxes - the most across ``cabinets`` (pulls are not fronts)."""
    proud = 0.0
    for cab in cabinets:
        try:
            dim_y = hb_types.GeoNodeCage(cab).get_input('Dim Y')
        except Exception:
            continue
        to_cab = cab.matrix_world.inverted()
        for part in cab.children_recursive:
            if part.type != 'MESH' or not part.get('IS_CABINET_FRONT'):
                continue
            # A leaf the opening does not use (the blind half of a corner
            # cabinet) is kept hidden, at a size and place that mean nothing.
            if part.hide_viewport:
                continue
            for corner in part.bound_box:
                y = (to_cab @ (part.matrix_world @ Vector(corner))).y
                proud = max(proud, -y - dim_y)
    return min(proud, MAX_FRONT_PROUD)


def front_overhang(props, cabinets):
    """The front overhang measured from the cabinet box: for the laminate
    constructions the set overhang is off the door faces."""
    overhang = props.countertop_overhang_front
    if uses_laminate_rules(props):
        overhang += front_proud(cabinets)
    return overhang


def get_cabinet_x_range(cab_obj):
    """Get the (x_start, x_end) range for a cabinet, handling back-side rotation."""
    cage = hb_types.GeoNodeCage(cab_obj)
    dim_x = cage.get_input('Dim X')
    is_back = (abs(cab_obj.rotation_euler.z - math.pi) < 0.1 or 
               abs(cab_obj.rotation_euler.z + math.pi) < 0.1)
    if is_back:
        return (cab_obj.location.x - dim_x, cab_obj.location.x)
    elif _is_turned_corner(cab_obj):
        return (cab_obj.location.x - cage.get_input('Dim Y'), cab_obj.location.x)
    else:
        return (cab_obj.location.x, cab_obj.location.x + dim_x)


def _is_turned_corner(cab_obj):
    """A corner cabinet placed at the right end of its wall, which turns
    it -90 degrees: its depth runs along the wall and its width out."""
    return bool(cab_obj.get('IS_CORNER_CABINET')
                and abs(cab_obj.rotation_euler.z + math.pi / 2.0) < 0.1)


def _wing_lengths(corner):
    """(along, out, along_depth, out_depth) of a corner cabinet on its
    wall: how far it runs along the wall and out from it (down the wall
    round the corner), and the depth of each of those wings."""
    cage = hb_types.GeoNodeCage(corner)
    dim_x, dim_y = cage.get_input('Dim X'), cage.get_input('Dim Y')
    left = float(corner.get('Left Depth', dim_y))
    right = float(corner.get('Right Depth', dim_y))
    if _is_turned_corner(corner):
        return dim_y, dim_x, left, right
    return dim_x, dim_y, right, left


def _diagonal_front(corner, overhang):
    """A diagonal corner's top edge as (slope, intercept) measured from
    the corner: how far out the edge is for a distance along the wall is
    ``slope * along + intercept``. None for any other corner."""
    if corner.get('CORNER_TYPE') != 'DIAGONAL':
        return None
    along, out, along_depth, out_depth = _wing_lengths(corner)
    run, drop = along - out_depth, out - along_depth
    if run < 1e-4 or drop < 1e-4:
        return None
    slope = -drop / run
    return slope, (out - slope * out_depth
                   + overhang * math.hypot(run, drop) / run)


def _corner_join(corner, overhang):
    """How far down the wall round the corner a corner cabinet's top runs
    to meet the top on that wall: the length of the cabinet's wing, plus
    on a diagonal the bit more it takes for the angled edge to come out
    on the other top's front edge."""
    _along, out, _along_depth, out_depth = _wing_lengths(corner)
    edge = _diagonal_front(corner, overhang)
    if edge is None:
        return out
    return max(out, edge[0] * (out_depth + overhang) + edge[1])


def _corner_round(wall, side):
    """The base corner cabinet on the wall connected at ``side`` that
    stands in the corner shared with ``wall``."""
    other = wall.get_connected_wall(side)
    if other is None:
        return None
    tol = units.inch(1.0)
    for child in other.obj.children:
        if not (child.get('IS_FRAMELESS_CABINET_CAGE')
                and child.get('CABINET_TYPE') == 'BASE'
                and child.get('IS_CORNER_CABINET')):
            continue
        if side == 'right':
            if not _is_turned_corner(child) and child.location.x < tol:
                return child
        elif (_is_turned_corner(child)
                and child.location.x > other.get_input('Length') - tol):
            return child
    return None


def _base_cabinets_on(wall_obj):
    return [c for c in wall_obj.children
            if c.get('IS_FRAMELESS_CABINET_CAGE')
            and c.get('CABINET_TYPE') == 'BASE']


def _meets_neighbor(wall, side, corner):
    """Does a base cabinet on the wall connected at ``side`` start where
    ``corner``'s wing down that wall ends?"""
    other = wall.get_connected_wall(side)
    if other is None:
        return False
    out = _wing_lengths(corner)[1]
    length = other.get_input('Length')
    for child in _base_cabinets_on(other.obj):
        if child.get('IS_CORNER_CABINET'):
            continue
        x0, x1 = get_cabinet_x_range(child)
        gap = length - x1 if side == 'left' else x0
        if gap <= out + 0.01:
            return True
    return False


# How far a run may stop short of a corner unit and still meet it.
CORNER_MEET_TOL = units.inch(0.5)
# How far the run in front of a blind cabinet may stand off its front.
BLIND_FILLER_ROOM = units.inch(6.0)


def _blind_unit(wall_obj, side):
    """(cabinet, along, depth) for the blind base cabinet whose blind end
    is toward the inside corner at ``side`` of this wall: how far it
    reaches from the corner, the void it stands off it included."""
    length = hb_types.GeoNodeWall(wall_obj).get_input('Length')
    for child in _base_cabinets_on(wall_obj):
        if (not child.get('IS_BLIND_CORNER')
                or str(child.get('Blind Side', '')).lower() != side
                or abs(child.rotation_euler.z) > 0.1):
            continue
        x0, x1 = get_cabinet_x_range(child)
        off, along = (x0, x1) if side == 'left' else (length - x1, length - x0)
        if abs(off - float(child.get('Blind Void', 0.0))) <= CORNER_MEET_TOL:
            return child, along, get_cabinet_depth(child)
    return None


def _corner_unit(wall_obj, side):
    """(unit, along, out, depth) for the pie-cut base cabinet or voided
    base corner standing in the inside corner at ``side`` of this wall:
    how far it runs along this wall and down the one round the corner,
    and its depth on this wall. None when there is neither."""
    length = hb_types.GeoNodeWall(wall_obj).get_input('Length')
    for child in wall_obj.children:
        if child.get('CABINET_TYPE') != 'BASE':
            continue
        if not (child.get('IS_VOIDED_CORNER')
                or (child.get('IS_CORNER_CABINET')
                    and child.get('CORNER_TYPE') == 'PIECUT')):
            continue
        turned = abs(child.rotation_euler.z + math.pi / 2.0) < 0.1
        if not turned and abs(child.rotation_euler.z) > 0.1:
            continue
        if turned != (side == 'right'):
            continue
        off = length - child.location.x if turned else child.location.x
        if abs(off) > CORNER_MEET_TOL:
            continue
        cage = hb_types.GeoNodeCage(child)
        dim_x, dim_y = cage.get_input('Dim X'), cage.get_input('Dim Y')
        if turned:
            return child, dim_y, dim_x, float(child.get('Left Depth', dim_y))
        return child, dim_x, dim_y, float(child.get('Right Depth', dim_y))
    return None


def _corner_gap(wall_obj, cabinets, side):
    """How far the run of these cabinets, with the fillers and panels
    closing it, stops from the ``side`` end of its wall."""
    plain = [c for c in cabinets if not c.get('IS_CORNER_CABINET')]
    if not plain:
        return None
    ranges = [get_cabinet_x_range(c) for c in plain]
    height = hb_types.GeoNodeCage(plain[0]).get_input('Dim Z')
    x0, x1, tall_left, tall_right = extend_run_ends(
        wall_obj, plain, min(r[0] for r in ranges), max(r[1] for r in ranges),
        height)
    if side == 'left':
        return None if tall_left else x0
    if tall_right:
        return None
    return hb_types.GeoNodeWall(wall_obj).get_input('Length') - x1


def _blind_through(wall_obj, cabinets, side, next_wall, next_cabinets):
    """Whether the top over a blind cabinet at the ``side`` end of these
    cabinets runs on into the corner: it does when the next run comes up
    in front of the blind end. None when there is no blind cabinet."""
    blind = _blind_unit(wall_obj, side)
    if blind is None or blind[0] not in cabinets:
        return None
    gap = _corner_gap(next_wall, next_cabinets,
                      'left' if side == 'right' else 'right')
    # The run may stop short of the blind cabinet's front by the space
    # its filler would take.
    return gap is not None and gap <= blind[2] + BLIND_FILLER_ROOM


def blind_run_through(wall_obj, cabinets, side, next_wall, next_cabinets):
    """corner_run_through for the standard tops, which turn every other
    corner in one piece: only a blind cabinet in a square corner."""
    turn = (_angled_corner_turn(wall_obj, next_wall) if side == 'right'
            else _angled_corner_turn(next_wall, wall_obj))
    if abs(turn - math.pi / 2.0) > math.radians(5.0):
        return False
    if (hb_types.is_curved_wall(wall_obj)
            or hb_types.is_curved_wall(next_wall)):
        return False
    return bool(_blind_through(wall_obj, cabinets, side, next_wall,
                               next_cabinets))


def corner_run_through(wall_obj, cabinets, side, next_wall, next_cabinets):
    """Whether a laminate top runs on into the inside corner at ``side``
    of its wall, for the top on the next wall to butt its front edge. So
    it does over a pie-cut or voided corner standing in that corner when
    both runs come up to it: one top turning the corner would have an
    inside corner in its front edge, which can't go through the
    edgebander. A blind cabinet's top runs in the same way, over the void
    between the cabinet and the corner, when the next run comes up in
    front of its blind end."""
    through = _blind_through(wall_obj, cabinets, side, next_wall,
                             next_cabinets)
    if through is not None:
        return through
    unit = _corner_unit(wall_obj, side)
    if unit is None:
        return False
    other = 'left' if side == 'right' else 'right'
    child, along, out, _depth = unit
    gap = _corner_gap(next_wall, next_cabinets, other)
    if gap is None or abs(gap - out) > CORNER_MEET_TOL:
        return False
    if child in cabinets:
        return True
    gap = _corner_gap(wall_obj, cabinets, side)
    return gap is not None and abs(gap - along) <= CORNER_MEET_TOL


def piecut_one_sided(wall_obj, cabinets, side, props):
    """The pie-cut base cabinet among these cabinets standing in the
    square inside corner at ``side`` of their wall when nothing stands
    along its wing on the wall round the corner. Its laminate top is then
    built as two straight tops: one through to the corner on this wall
    and a short one over the wing butting its front edge. None
    otherwise."""
    unit = _corner_unit(wall_obj, side)
    if unit is None:
        return None
    child, _along, out, _depth = unit
    if (child not in cabinets or not child.get('IS_CORNER_CABINET')
            or child.get('CORNER_TYPE') != 'PIECUT'):
        return None
    other = hb_types.GeoNodeWall(wall_obj).get_connected_wall(side)
    if other is None:
        return None
    if hb_types.is_curved_wall(wall_obj) or hb_types.is_curved_wall(other.obj):
        return None
    turn = (_angled_corner_turn(wall_obj, other.obj) if side == 'right'
            else _angled_corner_turn(other.obj, wall_obj))
    if abs(turn - math.pi / 2.0) > math.radians(5.0):
        return None
    reach = out + props.countertop_overhang_sides + CORNER_MEET_TOL
    length = other.get_input('Length')
    for c in other.obj.children:
        if (not c.get('IS_FRAMELESS_CABINET_CAGE')
                or c.get('CABINET_TYPE') not in ('BASE', 'TALL')):
            continue
        x0, x1 = get_cabinet_x_range(c)
        gap = length - x1 if side == 'left' else x0
        if gap < reach:
            return None
    return child


def create_wing_top(context, wall_obj, through_top, side, corner, props):
    """The short laminate top over a one-sided pie-cut corner's wing (see
    piecut_one_sided), on the wall round the corner: it runs from its
    finished end, the wing plus the side overhang, to the front edge of
    ``through_top``, which runs into the corner, and butts it there."""
    other = hb_types.GeoNodeWall(wall_obj).get_connected_wall(side)
    _along, out, _along_depth, out_depth = _wing_lengths(corner)
    length = other.get_input('Length')
    overhang = props.countertop_overhang_sides
    if side == 'left':
        sx, ex = length - out - overhang, length
    else:
        sx, ex = 0.0, out + overhang
    # The same overhang as the top it butts (the doors on the wing face
    # along the wall, so they can't be measured from the corner alone).
    front_y = -(out_depth + front_overhang(props, _base_cabinets_on(wall_obj)))
    back_y = props.countertop_overhang_back
    z_bot = hb_types.GeoNodeCage(corner).get_input('Dim Z')
    z_top = z_bot + props.countertop_thickness
    outline = [(sx, back_y), (sx, front_y), (ex, front_y), (ex, back_y)]
    verts = ([(x, y, z_bot) for x, y in outline]
             + [(x, y, z_top) for x, y in outline])
    faces = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (2, 6, 7, 3),
             (1, 5, 6, 2), (0, 3, 7, 4)]
    mesh = bpy.data.meshes.new('Countertop')
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new('Countertop', mesh)
    obj.parent = other.obj
    obj['IS_COUNTERTOP'] = True
    context.scene.collection.objects.link(obj)
    countertop_common.finish(obj, 'FRAMELESS')
    butt = 1 if side == 'left' else 0
    ends = [('FINISHED', 0.0), ('FINISHED', 0.0)]
    ends[butt] = ('BUTT', 0.0)
    apply_laminate_build(obj, props, ends)
    _butt_into(props, obj, butt, _front_in(obj, through_top, side != 'left'),
               through_top)
    _into_corner(props, through_top, 0 if side == 'left' else 1)
    return obj


def _corner_front(wall, corner, side, connected, end, far, front_y, overhang):
    """The front edge of a top at the end its corner cabinet stands at,
    from the wall end inward. ``end`` is that end of the top, ``far`` the
    other, ``front_y`` the run's front edge."""
    sign = 1.0 if side == 'left' else -1.0
    _along, out, _along_depth, out_depth = _wing_lengths(corner)
    if connected and _meets_neighbor(wall, side, corner):
        # Square up to the top on the other wall.
        deep = _corner_join(corner, front_overhang(
            hb_project.get_main_scene().hb_frameless,
            _base_cabinets_on(wall.obj)))
    else:
        deep = out + overhang
    step = out_depth + overhang
    front = -front_y
    # (distance from the wall end, distance out)
    edge = _diagonal_front(corner, overhang)
    if edge is None:
        pts = [(0.0, deep), (step, deep), (step, front)]
    else:
        slope, start = edge
        reach = abs(far - end)
        pts = [(0.0, deep)]
        out_at_step = slope * step + start
        if out_at_step < deep - 1e-5:
            pts += [(step, deep), (step, out_at_step)]
        else:
            pts.append(((deep - start) / slope, deep))
        at_front = (front - start) / slope
        if at_front < reach - 1e-5:
            pts.append((at_front, front))
        else:
            pts.append((reach, slope * reach + start))
    # The end itself may stand off the corner (side overhang).
    x_at = corner.location.x if _is_turned_corner(corner) else (
        get_cabinet_x_range(corner)[0 if side == 'left' else 1])
    out_pts = [(x_at + sign * d, -o) for d, o in pts]
    out_pts[0] = (end, out_pts[0][1])
    return out_pts


def split_cabinets_at_ranges(wall_obj, cabinets):
    """Split a wall's cabinet list into sub-groups separated by ranges.
    Returns a list of cabinet sub-groups that should each get their own countertop."""
    if not cabinets:
        return []

    # Find ranges on this wall
    ranges = []
    for obj in wall_obj.children:
        if obj.get('IS_APPLIANCE') and obj.get('APPLIANCE_TYPE') == 'RANGE':
            cage = hb_types.GeoNodeCage(obj)
            r_start = obj.location.x
            r_end = r_start + cage.get_input('Dim X')
            ranges.append((r_start, r_end))

    if not ranges:
        return [cabinets]

    ranges.sort(key=lambda r: r[0])
    cabinets_sorted = sorted(cabinets, key=lambda c: get_cabinet_x_range(c)[0])

    groups = []
    current_group = []

    for cab in cabinets_sorted:
        cab_start, cab_end = get_cabinet_x_range(cab)
        cab_mid = (cab_start + cab_end) / 2

        # Check if this cabinet overlaps with any range
        overlaps_range = False
        for r_start, r_end in ranges:
            if cab_mid >= r_start and cab_mid <= r_end:
                overlaps_range = True
                break

        if not overlaps_range:
            # Check if a range sits between this cabinet and the previous one
            if current_group:
                prev_start, prev_end = get_cabinet_x_range(current_group[-1])
                for r_start, r_end in ranges:
                    if r_start >= prev_end - 0.01 and r_end <= cab_start + 0.01:
                        # Range is between previous and current cabinet - split here
                        groups.append(current_group)
                        current_group = []
                        break

            current_group.append(cab)

    if current_group:
        groups.append(current_group)

    return groups


def gather_base_cabinets(context, selected_only=False):
    """Collect base cabinets grouped by wall, cage groups, and lone islands.
    If selected_only is True, only include cabinets that are currently selected."""
    wall_cabinets = {}
    cage_groups = []
    island_cabinets = []

    # Build set of selected cabinet cages for filtering
    selected_cabs = set()
    if selected_only:
        for obj in context.selected_objects:
            if obj.get('IS_FRAMELESS_CABINET_CAGE') and obj.get('CABINET_TYPE') == 'BASE':
                selected_cabs.add(obj)
            # Also check if a child cage is selected (user might select a part)
            if obj.parent and obj.parent.get('IS_FRAMELESS_CABINET_CAGE') and obj.parent.get('CABINET_TYPE') == 'BASE':
                selected_cabs.add(obj.parent)
            # Walk up to find cabinet cage ancestor
            parent = obj.parent
            while parent:
                if parent.get('IS_FRAMELESS_CABINET_CAGE') and parent.get('CABINET_TYPE') == 'BASE':
                    selected_cabs.add(parent)
                    break
                parent = parent.parent

    # Track cabinets that belong to cage groups so we don't double-count
    grouped_cabs = set()

    # Find cage groups first
    for obj in context.scene.objects:
        if obj.get('IS_CAGE_GROUP'):
            countertop_children = [c for c in obj.children 
                                   if (c.get('IS_FRAMELESS_CABINET_CAGE') and c.get('CABINET_TYPE') == 'BASE')
                                   or (c.get('IS_FRAMELESS_PRODUCT_CAGE') and c.get('PART_TYPE') == 'SUPPORT_FRAME')]
            if selected_only:
                countertop_children = [c for c in countertop_children if c in selected_cabs]
            if countertop_children:
                cage_groups.append((obj, countertop_children))
                for c in countertop_children:
                    grouped_cabs.add(c)

    # Now find wall and lone island cabinets
    for obj in context.scene.objects:
        if not obj.get('IS_FRAMELESS_CABINET_CAGE'):
            continue
        if obj.get('CABINET_TYPE') != 'BASE':
            continue
        if obj in grouped_cabs:
            continue
        if selected_only and obj not in selected_cabs:
            continue

        if obj.parent and obj.parent.get('IS_WALL_BP'):
            wall = obj.parent
            # Separate front-side and back-side cabinets on the same wall
            is_back = (abs(obj.rotation_euler.z - math.pi) < 0.1 or 
                       abs(obj.rotation_euler.z + math.pi) < 0.1)
            wall_key = (wall, is_back)
            if wall_key not in wall_cabinets:
                wall_cabinets[wall_key] = []
            wall_cabinets[wall_key].append(obj)
        else:
            island_cabinets.append(obj)

    return wall_cabinets, cage_groups, island_cabinets


def build_wall_runs(wall_cabinets):
    """Group connected walls into runs. Returns list of runs,
    where each run is a list of (wall_obj, cabinets) tuples.
    wall_cabinets is keyed by (wall_obj, is_back) tuples to keep
    front-side and back-side cabinets separate."""
    if not wall_cabinets:
        return []

    used = set()
    runs = []

    for wall_key in wall_cabinets:
        if wall_key in used:
            continue

        wall_obj, is_back = wall_key

        # Trace left to find the start of this run (only following same side)
        run_start = wall_obj
        wall = hb_types.GeoNodeWall(run_start)
        while True:
            left = wall.get_connected_wall('left')
            if left and (left.obj, is_back) in wall_cabinets and (left.obj, is_back) not in used:
                run_start = left.obj
                wall = left
            else:
                break

        # Build the run going right (only following same side)
        run = []
        current = run_start
        while current and (current, is_back) in wall_cabinets and (current, is_back) not in used:
            used.add((current, is_back))
            run.append((current, wall_cabinets[(current, is_back)]))
            wall = hb_types.GeoNodeWall(current)
            right = wall.get_connected_wall('right')
            if right and (right.obj, is_back) in wall_cabinets:
                current = right.obj
            else:
                break

        if run:
            runs.append(run)

    return runs


def find_adjacent_tall_cabinets(wall_obj, cabinets):
    """Check if the first/last base cabinet in a run is adjacent to a tall cabinet.

    Returns:
        (tall_at_left, tall_at_right) - booleans
    """
    if not cabinets:
        return False, False

    cabinets_sorted = sorted(cabinets, key=lambda c: c.location.x)
    first_cab = cabinets_sorted[0]
    last_cab = cabinets_sorted[-1]
    last_cage = hb_types.GeoNodeCage(last_cab)
    run_left = first_cab.location.x
    run_right = last_cab.location.x + last_cage.get_input('Dim X')

    tall_at_left = False
    tall_at_right = False
    tolerance = 0.005  # 5mm

    for child in wall_obj.children:
        if not child.get('IS_FRAMELESS_CABINET_CAGE'):
            continue
        if child.get('CABINET_TYPE') != 'TALL':
            continue

        cage = hb_types.GeoNodeCage(child)
        tall_left = child.location.x
        tall_right = child.location.x + cage.get_input('Dim X')

        # Tall right edge touches run left edge
        if abs(tall_right - run_left) < tolerance:
            tall_at_left = True
        # Tall left edge touches run right edge
        if abs(tall_left - run_right) < tolerance:
            tall_at_right = True

    return tall_at_left, tall_at_right


def _x_range_on_wall(wall_obj, obj):
    """The (min, max) x an object's bounds cover in the wall's space."""
    to_wall = wall_obj.matrix_world.inverted() @ obj.matrix_world
    xs = [(to_wall @ Vector(c)).x for c in obj.bound_box]
    return min(xs), max(xs)


def extend_run_ends(wall_obj, cabinets, start_x, end_x, cab_height,
                    extend_left=True, extend_right=True):
    """Widen a front-side run over what finishes its ends: applied end
    panels on the end cabinets, and fillers or end panels standing in
    the run at base height. A taller panel at an end stops the top the
    way a tall cabinet does.

    Returns (start_x, end_x, tall_at_left, tall_at_right)."""
    tol = 0.005
    tall_left = tall_right = False

    for cab in cabinets:
        for child in cab.children:
            if extend_left and child.get('IS_APPLIED_END_LEFT'):
                start_x = min(start_x, _x_range_on_wall(wall_obj, child)[0])
            elif extend_right and child.get('IS_APPLIED_END_RIGHT'):
                end_x = max(end_x, _x_range_on_wall(wall_obj, child)[1])

    pieces = []
    for child in wall_obj.children:
        if not child.get('IS_FRAMELESS_PRODUCT_CAGE'):
            continue
        if child.get('PART_TYPE') not in ('PANEL', 'CORNER_FILLER'):
            continue
        if abs(child.rotation_euler.z) > 0.1:
            continue
        cage = hb_types.GeoNodeCage(child)
        x0 = child.location.x
        x1 = x0 + cage.get_input('Dim X')
        top = child.location.z + cage.get_input('Dim Z')
        if child.location.z > tol:
            continue
        pieces.append((x0, x1, top > cab_height + tol))

    # Follow touching pieces outward, so a filler beside an end panel
    # is covered too.
    changed = True
    while changed:
        changed = False
        for x0, x1, is_tall in pieces:
            if extend_left and not tall_left and abs(x1 - start_x) < tol:
                if is_tall:
                    tall_left = True
                else:
                    start_x = x0
                    changed = True
            if extend_right and not tall_right and abs(x0 - end_x) < tol:
                if is_tall:
                    tall_right = True
                else:
                    end_x = x1
                    changed = True

    return start_x, end_x, tall_left, tall_right


FRIDGE_TOL = units.inch(1.0)


def refrigerator_beside(wall_obj, start_x, end_x):
    """(left, right): is a refrigerator standing against the run's left
    or right end on this wall."""
    left = right = False
    for child in wall_obj.children:
        if (not child.get('IS_APPLIANCE')
                or child.get('APPLIANCE_TYPE') != 'REFRIGERATOR'
                or abs(child.rotation_euler.z) > 0.1):
            continue
        try:
            width = hb_types.GeoNodeCage(child).get_input('Dim X')
        except Exception:
            continue
        x0 = child.location.x
        if abs(x0 + width - start_x) < FRIDGE_TOL:
            left = True
        if abs(x0 - end_x) < FRIDGE_TOL:
            right = True
    return left, right


# How near a range has to stand to the end of a run to be beside it.
RANGE_TOL = units.inch(1.0)


def range_beside(wall_obj, start_x, end_x):
    """(left, right): is a freestanding range standing against the run's
    left or right end on this wall."""
    left = right = False
    for child in wall_obj.children:
        if (not child.get('IS_APPLIANCE')
                or child.get('APPLIANCE_TYPE') != 'RANGE'
                or abs(child.rotation_euler.z) > 0.1):
            continue
        try:
            width = hb_types.GeoNodeCage(child).get_input('Dim X')
        except Exception:
            continue
        x0 = child.location.x
        if abs(x0 + width - start_x) < RANGE_TOL:
            left = True
        if abs(x0 - end_x) < RANGE_TOL:
            right = True
    return left, right


def create_wall_countertop(context, wall_obj, cabinets, has_left_conn, has_right_conn,
                           through_left=False, through_right=False):
    """Create a countertop for cabinets on a single wall.

    Handles:
    - Connected ends (wall-to-wall): no side overhang
    - Adjacent tall cabinets: no side overhang on that end
    - Corner cabinets: L-shaped countertop with deeper section at corner
    - through_left / through_right: a straight top carried on into the
      corner at that end (see corner_run_through)
    - Front-side and back-side cabinet placement
    """
    main_scene = hb_project.get_main_scene()
    props = main_scene.hb_frameless

    overhang_front = front_overhang(props, cabinets)
    overhang_sides = props.countertop_overhang_sides
    overhang_back = props.countertop_overhang_back
    thickness = props.countertop_thickness

    if hb_types.is_curved_wall(wall_obj):
        return countertop_common.create_curved_countertop(
            context, wall_obj, cabinets, overhang_front, overhang_sides,
            overhang_back, thickness, has_left_conn, has_right_conn, 'FRAMELESS')

    # Detect if cabinets are on the back side of the wall
    first_cab_raw = cabinets[0]
    is_back_side = (abs(first_cab_raw.rotation_euler.z - math.pi) < 0.1 or
                    abs(first_cab_raw.rotation_euler.z + math.pi) < 0.1)

    if is_back_side:
        x_ranges = []
        for cab in cabinets:
            cage = hb_types.GeoNodeCage(cab)
            dim_x = cage.get_input('Dim X')
            x_start = cab.location.x - dim_x
            x_end = cab.location.x
            x_ranges.append((x_start, x_end))
        x_ranges.sort(key=lambda r: r[0])
        start_x = x_ranges[0][0]
        end_x = x_ranges[-1][1]
    else:
        cabinets.sort(key=lambda c: c.location.x)
        start_x = get_cabinet_x_range(cabinets[0])[0]
        end_x = get_cabinet_x_range(cabinets[-1])[1]

    # Standard (non-corner) cabinet depths
    std_depths = [get_cabinet_depth(c) for c in cabinets if not c.get('IS_CORNER_CABINET')]
    if not std_depths:
        std_depths = [get_cabinet_depth(c) for c in cabinets]
    std_depth = max(std_depths) if std_depths else 0.6

    first_cage = hb_types.GeoNodeCage(cabinets[0])
    cab_height = first_cage.get_input('Dim Z')

    z_bot = cab_height
    z_top = cab_height + thickness

    # --- Detect adjacent tall cabinets ---
    tall_at_left, tall_at_right = find_adjacent_tall_cabinets(wall_obj, cabinets)

    # Suppress side overhang when connected to another wall OR adjacent to a tall
    suppress_left = has_left_conn or tall_at_left
    suppress_right = has_right_conn or tall_at_right

    # --- Detect corner cabinets at ends ---
    cabinets_sorted = sorted(cabinets, key=lambda c: c.location.x)
    left_corner = cabinets_sorted[0] if cabinets_sorted[0].get('IS_CORNER_CABINET') else None
    right_corner = cabinets_sorted[-1] if cabinets_sorted[-1].get('IS_CORNER_CABINET') else None

    # A top running on into a corner is straight over the corner unit, as
    # deep as the deeper of it and the run (just the unit's own depth on
    # this wall when it stands alone).
    if not is_back_side:
        plain = any(not c.get('IS_CORNER_CABINET') for c in cabinets)
        for side, through in (('left', through_left), ('right', through_right)):
            if through:
                unit = (_corner_unit(wall_obj, side)
                        or _blind_unit(wall_obj, side))
                std_depth = (max(std_depth, unit[-1]) if plain
                             else unit[-1])
        # The corner unit is that end only; alone in its run, its other
        # end is a plain end.
        if through_left and left_corner is not None:
            if right_corner is left_corner:
                right_corner = None
            left_corner = None
        if through_right and right_corner is not None:
            if left_corner is right_corner:
                left_corner = None
            right_corner = None

    # Fillers, end panels and applied ends at the run's ends are under
    # the top too; corner ends keep the corner cabinet's own L.
    if not is_back_side:
        start_x, end_x, panel_tall_left, panel_tall_right = extend_run_ends(
            wall_obj, cabinets, start_x, end_x, cab_height,
            extend_left=left_corner is None,
            extend_right=right_corner is None)
        suppress_left = suppress_left or panel_tall_left
        suppress_right = suppress_right or panel_tall_right
        if through_left:
            start_x = 0.0
        if through_right:
            end_x = hb_types.GeoNodeWall(wall_obj).get_input('Length')

    # --- Build the countertop mesh ---
    if is_back_side:
        wall_node = hb_types.GeoNodeWall(wall_obj)
        wall_thickness = wall_node.get_input('Thickness')
        std_back_y = wall_thickness - overhang_back
        std_front_y = wall_thickness + std_depth + overhang_front
    else:
        std_front_y = -(std_depth + overhang_front)
        std_back_y = overhang_back

    # Apply side overhang. A laminate top's finished end standing in a
    # refrigerator opening takes the smaller refrigerator overhang.
    side_left = side_right = overhang_sides
    fridge_left = fridge_right = False
    if uses_laminate_rules(props) and not is_back_side:
        fridge_left, fridge_right = refrigerator_beside(wall_obj, start_x, end_x)
        if fridge_left:
            side_left = props.countertop_fridge_overhang
        if fridge_right:
            side_right = props.countertop_fridge_overhang
        # A finished end beside a range is flush: there is no room to
        # overhang it.
        range_left, range_right = range_beside(wall_obj, start_x, end_x)
        if range_left:
            side_left = 0.0
        if range_right:
            side_right = 0.0
    sx = start_x - (side_left if not suppress_left else 0)
    ex = end_x + (side_right if not suppress_right else 0)

    # Laminate tops: an end that runs into a wall goes to the wall plus
    # the trim scribe, never an overhang into it. Corners and talls keep
    # their butt joints.
    wall_left = wall_right = False
    if uses_laminate_rules(props) and not is_back_side:
        scribe = props.countertop_trim_scribe
        wall_node = hb_types.GeoNodeWall(wall_obj)
        wall_length = wall_node.get_input('Length')
        if (not suppress_left and left_corner is None
                and start_x <= WALL_END_TOL
                and wall_node.get_connected_wall('left')):
            sx = -scribe
            wall_left = True
        if (not suppress_right and right_corner is None
                and end_x >= wall_length - WALL_END_TOL
                and wall_node.get_connected_wall('right')):
            ex = wall_length + scribe
            wall_right = True

    # An end meeting a diagonal corner's top round the corner stops where
    # that one does.
    if not is_back_side:
        wall_node = hb_types.GeoNodeWall(wall_obj)
        if has_left_conn and left_corner is None:
            corner = _corner_round(wall_node, 'left')
            if corner is not None and sx <= _wing_lengths(corner)[1] + 0.01:
                sx = max(sx, _corner_join(corner, front_overhang(
                    props, _base_cabinets_on(corner.parent))))
        if has_right_conn and right_corner is None:
            corner = _corner_round(wall_node, 'right')
            wall_length = wall_node.get_input('Length')
            if (corner is not None
                    and ex >= wall_length - _wing_lengths(corner)[1] - 0.01):
                ex = min(ex, wall_length - _corner_join(corner, front_overhang(
                    props, _base_cabinets_on(corner.parent))))

    # Check if we need an L-shape for corner cabinets
    has_l_shape = False
    if (left_corner or right_corner) and not is_back_side:
        has_l_shape = True

    if not has_l_shape:
        # Simple rectangular countertop
        verts = [
            (sx, std_back_y,  z_bot),
            (sx, std_front_y, z_bot),
            (ex, std_front_y, z_bot),
            (ex, std_back_y,  z_bot),
            (sx, std_back_y,  z_top),
            (sx, std_front_y, z_top),
            (ex, std_front_y, z_top),
            (ex, std_back_y,  z_top),
        ]
        faces = [
            (0, 1, 2, 3),
            (4, 7, 6, 5),
            (0, 4, 5, 1),
            (2, 6, 7, 3),
            (1, 5, 6, 2),
            (0, 3, 7, 4),
        ]
    else:
        # A corner cabinet's end comes out along its wing, square to the
        # run or, on a diagonal, along its angled front. A cabinet alone
        # in its run is one end only.
        if left_corner is not None and left_corner is right_corner:
            if _is_turned_corner(left_corner):
                left_corner = None
            else:
                right_corner = None
        wall_node = hb_types.GeoNodeWall(wall_obj)
        left_pts = [(sx, std_front_y)]
        right_pts = [(ex, std_front_y)]
        if left_corner:
            left_pts = _corner_front(wall_node, left_corner, 'left',
                                     has_left_conn, sx, ex, std_front_y,
                                     overhang_front)
        if right_corner:
            right_pts = _corner_front(wall_node, right_corner, 'right',
                                      has_right_conn, ex, sx, std_front_y,
                                      overhang_front)
        # An angled edge that runs out at the far end is that end's front.
        if left_corner and not right_corner and left_pts[-1][0] > ex - 1e-5:
            right_pts = []
        elif right_corner and not left_corner and right_pts[-1][0] < sx + 1e-5:
            left_pts = []
        outline = ([(sx, std_back_y)] + left_pts + right_pts[::-1]
                   + [(ex, std_back_y)])
        n = len(outline)
        verts = ([(x, y, z_bot) for x, y in outline]
                 + [(x, y, z_top) for x, y in outline])
        faces = [tuple(range(n)), tuple([n] + list(range(2 * n - 1, n, -1)))]
        faces += [(k, n + k, n + (k + 1) % n, (k + 1) % n) for k in range(n)]

    mesh = bpy.data.meshes.new('Countertop')
    mesh.from_pydata(verts, [], faces)
    mesh.update()

    obj = bpy.data.objects.new('Countertop', mesh)
    obj.parent = wall_obj
    obj['IS_COUNTERTOP'] = True
    context.scene.collection.objects.link(obj)
    countertop_common.finish(obj, 'FRAMELESS')
    if uses_laminate_rules(props) and not is_back_side and not has_l_shape:
        ends = []
        for at_wall, butted, fridge in ((wall_left, suppress_left, fridge_left),
                                        (wall_right, suppress_right, fridge_right)):
            if at_wall:
                ends.append(('WALL', props.countertop_trim_scribe))
            elif butted:
                ends.append(('BUTT', 0.0))
            else:
                ends.append(('FRIDGE' if fridge else 'FINISHED', 0.0))
        apply_laminate_build(obj, props, ends)

    return obj


# Built-up strips and the splash, local sizes (meters).
BUILDUP_DECK = units.inch(0.75)
BUILDUP_STRIP = {'front': units.inch(4.0), 'middle': units.inch(3.0),
                 'back': units.inch(3.0), 'end': units.inch(4.0)}
LAMINATE_SPLASH_THICKNESS = units.inch(0.75)


# The smallest radius a finished outside corner takes, by edge: banding
# needs a gentler curve than a laminate self edge.
MIN_CORNER_RADIUS = {'PVC_3MM': units.inch(3.0), 'SELF': units.inch(2.0)}
# A top butting the front edge of another can't be slid to fit, so its
# wall end gets this much scribe instead of the trim scribe.
BUTTED_WALL_SCRIBE = units.inch(1.0)
# Length a top butting a 3mm banded front edge is cut over, to reach
# under the banding.
BANDED_BUTT_EXTRA = units.inch(0.125)
# Field joints stay this far clear of a sink or cooktop cutout.
JOINT_CUTOUT_CLEAR = units.inch(3.0)


def laminate_edge(props):
    """'SELF' (laminate self edge) or 'PVC_3MM' (3mm banding). A slab
    comes laminated, so it is always banded."""
    if props.countertop_construction == 'SLAB':
        return 'PVC_3MM'
    return props.countertop_laminate_edge


def corner_radius(props):
    """The radius a laminate top's finished front corners take: 0 (square)
    unless the Options' Corners are set to Radius. A scene saved before
    the Corners choice existed keeps any radius it had typed in."""
    style = props.countertop_corner_style
    if (not props.is_property_set('countertop_corner_style')
            and props.countertop_corner_radius > 0.0):
        style = 'RADIUS'
    return props.countertop_corner_radius if style == 'RADIUS' else 0.0


def laminate_ends(obj):
    """The (kind, scribe) of a laminate top's left and right ends."""
    lam = countertop_common._dict(obj.get(countertop_common.LAMINATE_KEY))
    return [(lam.get('left', 'FINISHED'), float(lam.get('scribe_left', 0.0))),
            (lam.get('right', 'FINISHED'), float(lam.get('scribe_right', 0.0)))]


def laminate_back(obj):
    """'WALL' when a laminate top's back is against a wall, 'FINISHED'
    when it is a finished edge (a peninsula or island)."""
    lam = countertop_common._dict(obj.get(countertop_common.LAMINATE_KEY))
    return lam.get('back', 'WALL')


def apply_laminate_build(obj, props, ends, extra=(0.0, 0.0), back=None):
    """Give a laminate wall top its build: the deck and strips of a
    built-up top, the splash and the corner radius. ``ends`` is (kind,
    scribe) for the left and right ends:

    - 'WALL' runs into a wall; the scribe is how far past its face;
    - 'CORNER' runs into the corner wall with another top along it;
    - 'JOIN' butts the front edge of another top;
    - 'BUTT' meets a tall cabinet or panel;
    - 'FINISHED' is open, and 'FRIDGE' is open beside a refrigerator,
      which takes no corner radius.

    Strips stop the build-up clearance short of a wall or a butted end,
    run to a joined one and on under a finished one, where the front
    corner takes the room's corner radius. ``extra`` is length the
    left / right ends are cut over the model, for the parts list.
    ``back`` is 'WALL' or 'FINISHED' (see laminate_back); None keeps the
    top's own. A finished back is edged like the front: no back splash,
    the back strip flush under it, and its corners at finished ends take
    the corner radius too."""
    if back is None:
        back = laminate_back(obj)
    back_was_finished = laminate_back(obj) == 'FINISHED'
    finished_back = back == 'FINISHED'
    gap = 0.0 if finished_back else props.countertop_buildup_back_gap
    edge = laminate_edge(props)
    # Square unless Corners is set to Radius; the radius is seeded with
    # the edge's standard and a value typed in after that holds.
    radius = corner_radius(props)
    inset, walls, radii = [], [], []
    for kind, scribe in ends:
        inset.append({'WALL': scribe + gap, 'CORNER': gap, 'BUTT': gap,
                      'JOIN': 0.0}.get(kind, -1.0))
        walls.append({'WALL': scribe, 'CORNER': 0.0}.get(kind, -1.0))
        radii.append(radius if kind == 'FINISHED' else 0.0)
    old = countertop_common._dict(obj.get(countertop_common.LAMINATE_KEY))
    obj[countertop_common.LAMINATE_KEY] = {
        'construction': props.countertop_construction, 'edge': edge,
        'left': ends[0][0], 'right': ends[1][0],
        'scribe_left': ends[0][1], 'scribe_right': ends[1][1],
        'extra_left': extra[0], 'extra_right': extra[1], 'back': back,
        # A top keeps its own switch; a new one takes the room's.
        'draw_bolts': bool(old.get('draw_bolts', props.countertop_draw_bolts))}
    if props.countertop_construction == 'BUILT_UP':
        spec = dict(BUILDUP_STRIP, deck=BUILDUP_DECK, back_gap=gap,
                    left=inset[0], right=inset[1],
                    radius_left=radii[0], radius_right=radii[1],
                    back_finished=finished_back)
        spec['front'] = props.countertop_buildup_front
        spec['middle'] = props.countertop_buildup_middle
        spec['back'] = props.countertop_buildup_back
        obj[countertop_common.BUILDUP_KEY] = spec
    elif countertop_common.BUILDUP_KEY in obj:
        del obj[countertop_common.BUILDUP_KEY]
    # A finished back has no back splash; it keeps an end splash only
    # where an end runs into a wall.
    if props.countertop_splash == 'STANDARD' and not (
            finished_back and walls[0] < 0.0 and walls[1] < 0.0):
        obj[countertop_common.SPLASH_KEY] = {
            'height': props.countertop_splash_height,
            'thickness': LAMINATE_SPLASH_THICKNESS,
            'left': walls[0], 'right': walls[1], 'overlap': True,
            'back': not finished_back}
    elif countertop_common.SPLASH_KEY in obj:
        del obj[countertop_common.SPLASH_KEY]
    countertop_common.ensure_outline(obj)
    points = countertop_common.outline_of(obj)
    rect = countertop_common.design_rect(obj)
    if rect:
        corners = countertop_common.corners_of(obj)
        for i, (x, y) in enumerate(points):
            at_back = abs(y - rect[3]) < 1e-6
            if abs(y - rect[2]) > 1e-6 and not at_back:
                continue
            # Back corners are only set while the back is (or was)
            # finished, so a wall top's back corners stay as drawn.
            if at_back and not (finished_back or back_was_finished):
                continue
            r = radii[0] if abs(x - rect[0]) < 1e-6 else radii[1]
            if at_back and not finished_back:
                r = 0.0
            extras = tuple(corners[i][3:])
            corners[i] = ((countertop_common.CORNER_RADIUS, r, r) if r > 0.0
                          else countertop_common.SHARP) + extras
        countertop_common.set_outline(obj, points, corners)
    countertop_common.rebuild(obj)


def _move_end(obj, side, x):
    """Move a rectangular top's left (0) or right (1) end to local x."""
    rect = countertop_common.design_rect(obj)
    old = rect[side]
    points = [(x if abs(px - old) < 1e-6 else px, py)
              for px, py in countertop_common.outline_of(obj)]
    countertop_common.set_outline(obj, points,
                                  countertop_common.corners_of(obj))


def _front_in(obj, other, use_max):
    """Where ``other``'s footprint reaches along ``obj``'s x: the far
    side of it when use_max, else the near side."""
    to_obj = (countertop_common.world_matrix(obj).inverted()
              @ countertop_common.world_matrix(other))
    xs = [(to_obj @ Vector((x, y, 0.0))).x
          for x, y in countertop_common.outline_of(other)]
    return max(xs) if use_max else min(xs)


def _butt_into(props, obj, side, x, partner):
    """``obj``'s ``side`` end butts the front edge of ``partner`` at x."""
    _move_end(obj, side, x)
    ends = laminate_ends(obj)
    ends[side] = ('JOIN', 0.0)
    other = 1 - side
    kind, scribe = ends[other]
    if kind == 'WALL':
        target = max(BUTTED_WALL_SCRIBE, scribe)
        rect = countertop_common.design_rect(obj)
        step = target - scribe
        _move_end(obj, other, rect[other] + (step if other else -step))
        ends[other] = ('WALL', target)
    lam = countertop_common._dict(partner.get(countertop_common.LAMINATE_KEY))
    extra = [0.0, 0.0]
    if lam.get('edge') == 'PVC_3MM':
        extra[side] = BANDED_BUTT_EXTRA
    apply_laminate_build(obj, props, ends, tuple(extra))


def _into_corner(props, obj, side):
    ends = laminate_ends(obj)
    ends[side] = ('CORNER', 0.0)
    lam = countertop_common._dict(obj.get(countertop_common.LAMINATE_KEY))
    apply_laminate_build(obj, props, ends,
                         (lam.get('extra_left', 0.0), lam.get('extra_right', 0.0)))


def join_corner_tops(props, run):
    """Lay out the laminate tops meeting at each inside corner of a run.

    ``run`` is [(wall, [tops left to right])]. Where one top runs into
    the corner, the top on the other wall butts its front edge: it is
    cut to meet that edge (over by the banding when the edge is banded)
    and its wall end, if any, gets the butted wall scribe. The top
    running in takes no scribe at the corner."""
    tol = units.inch(0.5)
    for (wall_a, tops_a), (_wall_b, tops_b) in zip(run, run[1:]):
        if not tops_a or not tops_b:
            continue
        a, b = tops_a[-1], tops_b[0]
        if not (a.get(countertop_common.LAMINATE_KEY)
                and b.get(countertop_common.LAMINATE_KEY)):
            continue
        rect_a = countertop_common.design_rect(a)
        rect_b = countertop_common.design_rect(b)
        if not rect_a or not rect_b:
            continue
        length_a = hb_types.GeoNodeWall(wall_a).get_input('Length')
        a_in = rect_a[1] >= length_a - tol
        b_in = rect_b[0] <= tol
        if a_in:
            _butt_into(props, b, 0, _front_in(b, a, True), a)
            _into_corner(props, a, 1)
        elif b_in:
            _butt_into(props, a, 1, _front_in(a, b, False), b)
            _into_corner(props, b, 0)


def _end_verts(obj, side):
    """The mesh corners at a plain top's left (0) or right (1) end."""
    verts = obj.data.vertices
    xs = [v.co.x for v in verts]
    end = max(xs) if side else min(xs)
    return [v for v in verts if abs(v.co.x - end) < 1e-5]


def butt_blind_corners(run, into_corner):
    """Standard tops at a blind corner: the top on the next wall stops at
    the front edge of the one running into the corner.

    ``run`` is [(wall, [tops left to right])]; ``into_corner`` holds
    (wall index, side) for every top that runs in."""
    for i in range(len(run) - 1):
        tops_a, tops_b = run[i][1], run[i + 1][1]
        if not tops_a or not tops_b:
            continue
        if (i, 'right') in into_corner:
            top, side, other, end = tops_a[-1], 1, tops_b[0], 0
        elif (i + 1, 'left') in into_corner:
            top, side, other, end = tops_b[0], 0, tops_a[-1], 1
        else:
            continue
        front = min(_end_verts(top, side), key=lambda v: v.co.y).co
        x = (countertop_common.world_matrix(other).inverted()
             @ countertop_common.world_matrix(top) @ front).x
        for v in _end_verts(other, end):
            v.co.x = x
        other.data.update()
        countertop_common.apply_world_uvs(other)


def cutout_ranges(obj):
    """(x0, x1) in the top's own space of every sink or cooktop cutout
    under it."""
    from ...common import appliance_geo
    to_local = countertop_common.world_matrix(obj).inverted()
    rect = countertop_common.design_rect(obj)
    out = []
    for sink in bpy.context.scene.objects:
        if (not sink.get('IS_APPLIANCE')
                or appliance_geo.appliance_type(sink) not in ('SINK', 'COOKTOP')):
            continue
        for x0, x1, y0, y1, z0, z1 in appliance_geo.sink_cutout_boxes(sink):
            pts = [to_local @ (sink.matrix_world @ Vector((x, y, z0)))
                   for x in (x0, x1) for y in (y0, y1)]
            ys = [p.y for p in pts]
            if rect and (max(ys) <= rect[2] or min(ys) >= rect[3]):
                continue
            out.append((min(p.x for p in pts), max(p.x for p in pts)))
    return out


def cabinet_seams(wall_obj):
    """The x of every base cabinet edge along the front of a wall."""
    seams = set()
    for child in wall_obj.children:
        if (not child.get('IS_FRAMELESS_CABINET_CAGE')
                or abs(child.rotation_euler.z) > 0.1):
            continue
        width = hb_types.GeoNodeCage(child).get_input('Dim X')
        seams.add(round(child.location.x, 6))
        seams.add(round(child.location.x + width, 6))
    return sorted(seams)


def place_field_joints(obj, props):
    """Joint a laminate top wherever it runs past the max length: on
    cabinet seams near an even split, clear of sink cutouts."""
    points = countertop_common.outline_of(obj)
    if len(points) < 3:
        return
    xs = [x for x, _y in points]
    seams = cabinet_seams(obj.parent) if obj.parent else []
    joints = countertop_common.auto_joints(
        min(xs), max(xs), props.countertop_max_length, seams,
        cutout_ranges(obj), JOINT_CUTOUT_CLEAR)
    countertop_common.set_joints(obj, joints)
    countertop_common.rebuild(obj)


def create_group_countertop(context, group_obj, cabinets):
    """Create a single countertop spanning all base cabinets in a cage group."""
    main_scene = hb_project.get_main_scene()
    props = main_scene.hb_frameless

    overhang_front = front_overhang(props, cabinets)
    overhang_sides = props.countertop_overhang_sides
    overhang_back = props.countertop_overhang_back
    thickness = props.countertop_thickness

    # Compute bounding box across all base cabinets in group-local space
    min_x = float('inf')
    max_x = float('-inf')
    min_y = float('inf')
    max_y = float('-inf')
    cab_height = 0

    for cab in cabinets:
        cage = hb_types.GeoNodeCage(cab)
        dx = cage.get_input('Dim X')
        dy = cage.get_input('Dim Y')
        dz = cage.get_input('Dim Z')
        cab_height = max(cab_height, dz)

        cx = cab.location.x
        cy = cab.location.y

        min_x = min(min_x, cx)
        max_x = max(max_x, cx + dx)
        # Dim Y goes in -Y direction (Mirror Y)
        min_y = min(min_y, cy - dy)
        max_y = max(max_y, cy)

    # Countertop bounds with overhang on all sides
    start_x = min_x - overhang_sides
    end_x = max_x + overhang_sides
    front_y = min_y - overhang_front
    back_y = max_y + overhang_back
    z_bot = cab_height
    z_top = cab_height + thickness

    verts = [
        (start_x, back_y,  z_bot),
        (start_x, front_y, z_bot),
        (end_x,   front_y, z_bot),
        (end_x,   back_y,  z_bot),
        (start_x, back_y,  z_top),
        (start_x, front_y, z_top),
        (end_x,   front_y, z_top),
        (end_x,   back_y,  z_top),
    ]

    faces = [
        (0, 1, 2, 3),
        (4, 7, 6, 5),
        (0, 4, 5, 1),
        (2, 6, 7, 3),
        (1, 5, 6, 2),
        (0, 3, 7, 4),
    ]

    mesh = bpy.data.meshes.new('Countertop')
    mesh.from_pydata(verts, [], faces)
    mesh.update()

    obj = bpy.data.objects.new('Countertop', mesh)
    obj.parent = group_obj
    obj['IS_COUNTERTOP'] = True
    context.scene.collection.objects.link(obj)
    countertop_common.finish(obj, 'FRAMELESS')

    return obj


def gather_island_appliances(context, cabinets):
    """Under-counter appliances standing in an island.

    A dishwasher between two base cabinets is part of the island and has
    to be covered; without this the top stops at each cabinet and the
    dishwasher is left bare.
    """
    if not cabinets:
        return []
    cabinet_top = max(
        cab.matrix_world.translation.z
        + hb_types.GeoNodeCage(cab).get_input('Dim Z')
        for cab in cabinets)
    out = []
    for obj in context.scene.objects:
        if obj.parent is not None and obj.parent.get('IS_WALL_BP'):
            continue
        if countertop_common.is_under_counter(obj, cabinet_top):
            out.append(obj)
    return out


def create_island_countertops(context, cabinets, appliances):
    """One countertop per island, over all of its cabinets and the
    appliances standing between them."""
    props = hb_project.get_main_scene().hb_frameless
    picked = set(cabinets)
    made = []
    for group in countertop_common.group_members(
            list(cabinets) + list(appliances)):
        group_cabs = [m for m in group if m in picked]
        if not group_cabs:
            continue        # an appliance on its own is not an island
        ct = countertop_common.create_group_countertop(
            context, group,
            front_overhang(props, group_cabs),
            props.countertop_overhang_sides,
            island_back_overhang(props),
            props.countertop_thickness,
            'FRAMELESS',
            cabinets=group_cabs)
        if ct:
            laminate_island_top(ct, props)
            made.append(ct)
    return made


def island_back_overhang(props):
    """An island's back overhang. A laminate island's back is a finished
    edge, which overhangs at least as far as a finished end."""
    if uses_laminate_rules(props):
        return max(props.countertop_overhang_back,
                   props.countertop_overhang_sides)
    return props.countertop_overhang_back


def laminate_island_top(ct, props):
    """With the laminate types, an island or peninsula top is built like
    a wall top with every edge finished: both ends and the back (no
    trim scribe anywhere; a wall end can be set by reshaping the top)."""
    if not uses_laminate_rules(props):
        return
    countertop_common.ensure_outline(ct)
    if countertop_common.design_rect(ct) is None:
        return
    apply_laminate_build(ct, props, [('FINISHED', 0.0), ('FINISHED', 0.0)],
                         back='FINISHED')
    place_field_joints(ct, props)


def create_island_countertop(context, cab_obj):
    """Create a countertop for a lone island cabinet (not in a group)."""
    main_scene = hb_project.get_main_scene()
    props = main_scene.hb_frameless

    overhang_front = front_overhang(props, [cab_obj])
    overhang_sides = props.countertop_overhang_sides
    overhang_back = props.countertop_overhang_back
    thickness = props.countertop_thickness

    cage = hb_types.GeoNodeCage(cab_obj)
    dim_x = cage.get_input('Dim X')
    dim_y = cage.get_input('Dim Y')
    dim_z = cage.get_input('Dim Z')

    start_x = -overhang_sides
    end_x = dim_x + overhang_sides
    front_y = -(dim_y + overhang_front)
    back_y = island_back_overhang(props)
    z_bot = dim_z
    z_top = dim_z + thickness

    verts = [
        (start_x, back_y,  z_bot),
        (start_x, front_y, z_bot),
        (end_x,   front_y, z_bot),
        (end_x,   back_y,  z_bot),
        (start_x, back_y,  z_top),
        (start_x, front_y, z_top),
        (end_x,   front_y, z_top),
        (end_x,   back_y,  z_top),
    ]

    faces = [
        (0, 1, 2, 3),
        (4, 7, 6, 5),
        (0, 4, 5, 1),
        (2, 6, 7, 3),
        (1, 5, 6, 2),
        (0, 3, 7, 4),
    ]

    mesh = bpy.data.meshes.new('Countertop')
    mesh.from_pydata(verts, [], faces)
    mesh.update()

    obj = bpy.data.objects.new('Countertop', mesh)
    obj.parent = cab_obj
    obj['IS_COUNTERTOP'] = True
    context.scene.collection.objects.link(obj)
    countertop_common.finish(obj, 'FRAMELESS')
    laminate_island_top(obj, props)

    return obj



def _line_cross(p0, d0, p1, d1):
    """Where two plan lines (point, direction) cross, or None."""
    den = d0[0] * d1[1] - d0[1] * d1[0]
    if abs(den) < 1e-9:
        return None
    t = ((p1[0] - p0[0]) * d1[1] - (p1[1] - p0[1]) * d1[0]) / den
    return (p0[0] + d0[0] * t, p0[1] + d0[1] * t)


def _angled_corner_turn(wall_a, wall_b):
    ua = wall_a.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
    ub = wall_b.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
    return math.atan2(-(ua.x * ub.y - ua.y * ub.x), ua.x * ub.x + ua.y * ub.y)


def _has_angled_filler(wall_obj):
    return any(c.get('IS_ANGLED_CORNER_FILLER') and c.get('CABINET_TYPE') == 'BASE'
               for c in wall_obj.children)


def _end_points(obj, right):
    """(front, back) indices of the two outline corners at a top's right
    (or left) end, or None when the end is not a straight square end."""
    points = countertop_common.outline_of(obj)
    if len(points) < 4:
        return None
    order = sorted(range(len(points)), key=lambda i: points[i][0],
                   reverse=right)
    i, j = order[0], order[1]
    if abs(points[i][0] - points[j][0]) > 1e-6:
        return None
    return (i, j) if points[i][1] < points[j][1] else (j, i)


def _replace_end(obj, ends, front, back):
    points = list(countertop_common.outline_of(obj))
    points[ends[0]] = front
    points[ends[1]] = back
    countertop_common.set_outline(obj, points, countertop_common.corners_of(obj))
    countertop_common.rebuild(obj)


def miter_angled_corners(run):
    """Where a run turns an angled wall corner closed with an angled
    corner filler, the two tops meeting there are cut on one line, from
    where their front edges cross to where their back edges cross.

    ``run`` is [(wall, [tops left to right])]."""
    for (wall_a, tops_a), (wall_b, tops_b) in zip(run, run[1:]):
        if not tops_a or not tops_b:
            continue
        turn = _angled_corner_turn(wall_a, wall_b)
        if not math.radians(5.0) < turn < math.radians(85.0):
            continue
        if not _has_angled_filler(wall_a):
            continue
        a, b = tops_a[-1], tops_b[0]
        if not (countertop_common.ensure_outline(a)
                and countertop_common.ensure_outline(b)):
            continue
        ends_a, ends_b = _end_points(a, True), _end_points(b, False)
        if ends_a is None or ends_b is None:
            continue
        pa, pb = countertop_common.outline_of(a), countertop_common.outline_of(b)
        ma = countertop_common.world_matrix(a)
        mb = countertop_common.world_matrix(b)
        b_in_a = ma.inverted() @ mb
        a_in_b = b_in_a.inverted()
        dir_b = (b_in_a.to_3x3() @ Vector((1.0, 0.0, 0.0)))
        dir_b = (dir_b.x, dir_b.y)

        def b_line(y):
            p = b_in_a @ Vector((0.0, y, 0.0))
            return (p.x, p.y)
        front = _line_cross((0.0, pa[ends_a[0]][1]), (1.0, 0.0),
                            b_line(pb[ends_b[0]][1]), dir_b)
        back = _line_cross((0.0, pa[ends_a[1]][1]), (1.0, 0.0),
                           b_line(pb[ends_b[1]][1]), dir_b)
        if front is None or back is None:
            continue
        _replace_end(a, ends_a, front, back)
        fb = a_in_b @ Vector((front[0], front[1], 0.0))
        bb = a_in_b @ Vector((back[0], back[1], 0.0))
        _replace_end(b, ends_b, (fb.x, fb.y), (bb.x, bb.y))
        for top in (a, b):
            countertop_common.apply_world_uvs(top)


class hb_frameless_OT_add_countertops(bpy.types.Operator):
    bl_idname = "hb_frameless.add_countertops"
    bl_label = "Add Countertops"
    bl_description = "Add countertops to all base cabinets"
    bl_options = {'REGISTER', 'UNDO'}

    selected_only: bpy.props.BoolProperty(
        name="Selected Only",
        description="Only add countertops to selected cabinets",
        default=False
    )  # type: ignore

    def execute(self, context):
        wall_cabinets, cage_groups, island_cabinets = gather_base_cabinets(context, self.selected_only)

        if not wall_cabinets and not cage_groups and not island_cabinets:
            if self.selected_only:
                self.report({'WARNING'}, "No base cabinets selected")
            else:
                self.report({'WARNING'}, "No base cabinets found")
            return {'CANCELLED'}

        # With a counter height in use, the cabinets come to it first so
        # the tops built below land on it.
        from .. import props_hb_frameless
        under = [c for cabs in wall_cabinets.values() for c in cabs]
        for _group, cabs in cage_groups:
            under.extend(cabs)
        under.extend(island_cabinets)
        props_hb_frameless.apply_counter_height(
            context.scene, under, force=self.selected_only)

        if not self.selected_only:
            # Remove existing countertops only when adding to all
            existing = [o for o in context.scene.objects if o.get('IS_COUNTERTOP')]
            for obj in existing:
                bpy.data.objects.remove(obj, do_unlink=True)
            from .. import countertop_products
            countertop_products.remove_converted(context.scene)

        before = set(countertop_common.laminate_tops(context.scene))
        runs = build_wall_runs(wall_cabinets)
        ct_count = 0

        props = hb_project.get_main_scene().hb_frameless
        for run in runs:
            run_tops = []
            wing_jobs = []
            into_corner = set()
            first = run[0][1][0]
            run_is_back = abs(abs(first.rotation_euler.z) - math.pi) < 0.1
            for i, (wall_obj, cabinets) in enumerate(run):
                has_left = i > 0
                has_right = i < len(run) - 1
                # Split cabinets at ranges so countertops don't span over them
                sub_groups = split_cabinets_at_ranges(wall_obj, cabinets)
                wall_tops = []
                for gi, group in enumerate(sub_groups):
                    # Suppress overhang on sides adjacent to a range
                    left_conn = has_left if gi == 0 else True
                    right_conn = has_right if gi == len(sub_groups) - 1 else True
                    through = [False, False]
                    runs_in = (corner_run_through if uses_laminate_rules(props)
                               else blind_run_through)
                    if not run_is_back:
                        if gi == 0 and has_left:
                            prev_wall, prev_cabs = run[i - 1]
                            near = split_cabinets_at_ranges(prev_wall, prev_cabs)
                            through[0] = bool(near) and runs_in(
                                wall_obj, group, 'left', prev_wall, near[-1])
                        if gi == len(sub_groups) - 1 and has_right:
                            next_wall, next_cabs = run[i + 1]
                            near = split_cabinets_at_ranges(next_wall, next_cabs)
                            through[1] = bool(near) and runs_in(
                                wall_obj, group, 'right', next_wall, near[0])
                    # A pie-cut corner with nothing along its wing: a top
                    # through to the corner and a short one over the wing.
                    wings = [None, None]
                    if uses_laminate_rules(props) and not run_is_back:
                        for k, side in enumerate(('left', 'right')):
                            at_end = gi == (0 if k == 0 else len(sub_groups) - 1)
                            if at_end and not through[k]:
                                wings[k] = piecut_one_sided(
                                    wall_obj, group, side, props)
                                through[k] = wings[k] is not None
                    ct = create_wall_countertop(context, wall_obj, group,
                                                left_conn or wings[0] is not None,
                                                right_conn or wings[1] is not None,
                                                *through)
                    if ct:
                        ct_count += 1
                        wall_tops.append(ct)
                        for k, side in enumerate(('left', 'right')):
                            if wings[k] is not None:
                                wing_jobs.append((wall_obj, ct, side, wings[k]))
                        if through[0]:
                            into_corner.add((i, 'left'))
                        if through[1]:
                            into_corner.add((i, 'right'))
                run_tops.append((wall_obj, wall_tops))
            miter_angled_corners(run_tops)
            if uses_laminate_rules(props):
                join_corner_tops(props, run_tops)
                wing_tops = []
                for wall_obj, ct, side, corner in wing_jobs:
                    wing_tops.append(create_wing_top(
                        context, wall_obj, ct, side, corner, props))
                    ct_count += 1
                for ct in wing_tops + [t for _w, tops in run_tops for t in tops]:
                    if ct.get(countertop_common.LAMINATE_KEY):
                        place_field_joints(ct, props)
            else:
                butt_blind_corners(run_tops, into_corner)

        # Cage group countertops
        for group_obj, cabinets in cage_groups:
            ct = create_group_countertop(context, group_obj, cabinets)
            if ct:
                ct_count += 1

        # Island countertops -- one slab per island, not per cabinet
        if island_cabinets:
            appliances = gather_island_appliances(context, island_cabinets)
            ct_count += len(create_island_countertops(
                context, island_cabinets, appliances))

        # The room's countertop laminate, when one is chosen; new tops
        # are the only ones without it.
        props_hb_frameless.apply_countertop_material(
            [o for o in context.scene.objects if o.get('IS_COUNTERTOP')
             and o.get('HB_COUNTERTOP_LIB') == 'FRAMELESS'])

        kept = 0
        if uses_laminate_rules(props):
            from .. import countertop_products
            context.view_layer.update()
            kept = countertop_products.drop_covered(
                context.scene, [o for o in countertop_common.laminate_tops(
                    context.scene) if o not in before])
            ct_count -= kept
        already = f", {kept} already there from the library" if kept else ""
        if uses_laminate_rules(props) and props.countertop_as_products:
            made, drawn = countertop_products.convert(
                context, [o for o in countertop_common.laminate_tops(
                    context.scene) if o not in before])
            if made:
                note = f"Created {len(made)} countertop product(s)" + already
                if drawn:
                    reasons = sorted({why for _name, why in drawn})
                    note += (f", {len(drawn)} left as drawn "
                             f"({', '.join(reasons)})")
                self.report({'INFO'}, note)
                return {'FINISHED'}

        self.report({'INFO'}, f"Created {ct_count} countertop(s)" + already)
        return {'FINISHED'}


class hb_frameless_OT_remove_countertops(bpy.types.Operator):
    bl_idname = "hb_frameless.remove_countertops"
    bl_label = "Remove Countertops"
    bl_description = "Remove all countertops from the scene"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        removed = 0
        for obj in list(context.scene.objects):
            if obj.get('IS_COUNTERTOP'):
                bpy.data.objects.remove(obj, do_unlink=True)
                removed += 1
        from .. import countertop_products
        removed += countertop_products.remove_converted(context.scene)

        self.report({'INFO'}, f"Removed {removed} countertop(s)")
        return {'FINISHED'}


class hb_frameless_OT_countertop_boolean_cut(bpy.types.Operator):
    bl_idname = "hb_frameless.countertop_boolean_cut"
    bl_label = "Cut Countertop"
    bl_description = "Add a boolean cut to the countertop using the selected cutting object (sink, cooktop, etc.)"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return len(context.selected_objects) == 2

    def execute(self, context):
        selected = context.selected_objects
        active = context.active_object

        # Determine which is the countertop and which is the cutter
        countertop = None
        cutter = None

        for obj in selected:
            if obj.get('IS_COUNTERTOP'):
                countertop = obj
            else:
                cutter = obj

        if not countertop:
            self.report({'WARNING'}, "No countertop found in selection")
            return {'CANCELLED'}

        if not cutter:
            self.report({'WARNING'}, "No cutting object found in selection")
            return {'CANCELLED'}

        # Add boolean modifier
        mod = countertop.modifiers.new(name=f"Cut - {cutter.name}", type='BOOLEAN')
        mod.operation = 'DIFFERENCE'
        mod.object = cutter
        mod.solver = 'EXACT'

        # Hide the cutter in viewport
        cutter.display_type = 'WIRE'
        cutter.hide_render = True
        cutter['IS_CUTTING_OBJ'] = True

        self.report({'INFO'}, f"Added boolean cut using {cutter.name}")
        return {'FINISHED'}


MAX_JOINTS = 8


def _laminate_top(context):
    obj = context.active_object
    if obj and obj.get('IS_COUNTERTOP') and obj.get(countertop_common.LAMINATE_KEY):
        return obj
    return None


def _top_span(obj):
    xs = [x for x, _y in countertop_common.outline_of(obj)]
    return min(xs), max(xs)


def _spread_joints(self, context):
    """New joint rows start evenly spaced; rows already set are kept."""
    count = self.count
    pos = list(self.positions)
    good = all(0.0 < pos[i] < self.length and (i == 0 or pos[i] > pos[i - 1])
               for i in range(count))
    if not good:
        for i in range(count):
            pos[i] = self.length * (i + 1) / (count + 1)
        self.positions = pos


class hb_frameless_OT_countertop_joints(bpy.types.Operator):
    bl_idname = "hb_frameless.countertop_joints"
    bl_label = "Field Joints"
    bl_description = ("Move, add or remove the field joints across this "
                      "laminate countertop")
    bl_options = {'REGISTER', 'UNDO'}

    count: bpy.props.IntProperty(name="Joints", min=0, max=MAX_JOINTS,
                                 update=_spread_joints)  # type: ignore
    positions: bpy.props.FloatVectorProperty(
        name="From Left", size=MAX_JOINTS, unit='LENGTH',
        precision=4)  # type: ignore
    length: bpy.props.FloatProperty(options={'HIDDEN'})  # type: ignore
    auto: bpy.props.BoolProperty(
        name="Place Automatically",
        description="Put the joints back where Add Countertops places them: "
                    "on cabinet seams, clear of sinks, no piece over the "
                    "max length")  # type: ignore

    @classmethod
    def poll(cls, context):
        return _laminate_top(context) is not None

    def invoke(self, context, event):
        obj = _laminate_top(context)
        x0, x1 = _top_span(obj)
        self.length = x1 - x0
        joints = [j - x0 for j in countertop_common.joints_of(obj)][:MAX_JOINTS]
        pos = [0.0] * MAX_JOINTS
        pos[:len(joints)] = joints
        self.positions = pos
        self.count = len(joints)
        self.auto = False
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        props = hb_project.get_main_scene().hb_frameless
        layout = self.layout
        layout.label(text="Top length: " + units.unit_to_string(
            context.scene.unit_settings, self.length))
        layout.prop(self, 'auto')
        col = layout.column(align=True)
        col.enabled = not self.auto
        col.prop(self, 'count')
        for i in range(self.count):
            col.prop(self, 'positions', index=i, text=f"Joint {i + 1} from Left")
        edges = [0.0] + sorted(self.positions[:self.count]) + [self.length]
        longest = max(b - a for a, b in zip(edges, edges[1:]))
        if not self.auto and longest > props.countertop_max_length + 1e-6:
            layout.label(text="A piece is longer than the max length ("
                         + units.unit_to_string(context.scene.unit_settings,
                                                props.countertop_max_length)
                         + ")", icon='ERROR')

    def execute(self, context):
        obj = _laminate_top(context)
        props = hb_project.get_main_scene().hb_frameless
        if self.auto:
            place_field_joints(obj, props)
            return {'FINISHED'}
        x0, _x1 = _top_span(obj)
        joints = [x0 + p for p in self.positions[:self.count]
                  if 0.0 < p < self.length]
        countertop_common.set_joints(obj, joints)
        countertop_common.rebuild(obj)
        return {'FINISHED'}


class hb_frameless_OT_countertop_finished_back(bpy.types.Operator):
    bl_idname = "hb_frameless.countertop_finished_back"
    bl_label = "Finished Back"
    bl_description = ("Finish this laminate countertop's back edge, as on a "
                      "peninsula or island: edged like the front, no back "
                      "splash, the build-up flush under it. Click again to "
                      "put the back against the wall")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = _laminate_top(context)
        return obj is not None and countertop_common.design_rect(obj) is not None

    def execute(self, context):
        obj = _laminate_top(context)
        props = hb_project.get_main_scene().hb_frameless
        lam = countertop_common._dict(obj.get(countertop_common.LAMINATE_KEY))
        back = 'WALL' if laminate_back(obj) == 'FINISHED' else 'FINISHED'
        apply_laminate_build(obj, props, laminate_ends(obj),
                             (lam.get('extra_left', 0.0),
                              lam.get('extra_right', 0.0)), back=back)
        self.report({'INFO'}, "Back edge finished" if back == 'FINISHED'
                    else "Back against the wall")
        return {'FINISHED'}


class hb_frameless_OT_countertop_draw_bolts(bpy.types.Operator):
    bl_idname = "hb_frameless.countertop_draw_bolts"
    bl_label = "Draw Bolts"
    bl_description = ("Draw this laminate countertop's joints up with draw "
                      "bolts: across its field joints and where it meets "
                      "another countertop, with the pockets in the underside "
                      "of both. Click again to leave them out")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _laminate_top(context) is not None

    def execute(self, context):
        obj = _laminate_top(context)
        lam = countertop_common._dict(obj.get(countertop_common.LAMINATE_KEY))
        lam['draw_bolts'] = not countertop_common.bolts_on(obj)
        obj[countertop_common.LAMINATE_KEY] = lam
        countertop_common.ensure_outline(obj)
        countertop_common.rebuild(obj)
        self.report({'INFO'}, "Draw bolts on" if lam['draw_bolts']
                    else "Draw bolts off")
        return {'FINISHED'}


class hb_frameless_OT_countertop_parts(bpy.types.Operator):
    bl_idname = "hb_frameless.countertop_parts"
    bl_label = "Countertop Parts"
    bl_description = ("List the parts this laminate countertop is made "
                      "from, with the laminate pieces cut over for trimming")
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return _laminate_top(context) is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=760)

    def draw(self, context):
        from .. import countertop_parts
        obj = _laminate_top(context)
        layout = self.layout
        rows = countertop_parts.laminate_parts(obj)
        grid = layout.grid_flow(row_major=True, columns=6, even_columns=False,
                                align=True)
        for text in ("Qty", "Part", "Length", "Width", "Thick", "Material / Edges"):
            grid.label(text=text)
        for part in rows:
            grid.label(text=str(part['qty']))
            grid.label(text=part['name'])
            grid.label(text=countertop_parts.inches(part['length']))
            grid.label(text=countertop_parts.inches(part['width']))
            grid.label(text=countertop_parts.inches(part['thickness'])
                       if part['thickness'] else "-")
            grid.label(text=part['material'] + (" | " + part['edges']
                                                if part['edges'] else ""))
        for line in countertop_parts.notes(obj):
            layout.label(text=line, icon='INFO')

    def execute(self, context):
        return {'FINISHED'}


class hb_frameless_OT_countertop_to_product(bpy.types.Operator):
    bl_idname = "hb_frameless.countertop_to_product"
    bl_label = "Convert to Countertop Product"
    bl_description = ("Make this laminate countertop, and the ones joined to "
                      "it, the library's countertop product: parts with "
                      "their own cut sizes, with the same size, splash, "
                      "joints and draw bolts. Adding countertops again "
                      "replaces them")
    bl_options = {'REGISTER', 'UNDO'}

    whole_room: bpy.props.BoolProperty(
        name="Whole Room",
        description="Convert every laminate countertop in the room",
        default=False, options={'SKIP_SAVE'})  # type: ignore

    @classmethod
    def poll(cls, context):
        return (_laminate_top(context) is not None
                or bool(countertop_common.laminate_tops(context.scene)))

    def execute(self, context):
        from .. import countertop_products
        picked = _laminate_top(context)
        tops = (countertop_common.laminate_tops(context.scene)
                if self.whole_room or picked is None else [picked])
        made, skipped = countertop_products.convert(context, tops)
        if made:
            for obj in context.selected_objects:
                obj.select_set(False)
            made[0].select_set(True)
            context.view_layer.objects.active = made[0]
        note = ""
        if skipped:
            reasons = sorted({why for _name, why in skipped})
            note = f"{len(skipped)} left as drawn ({', '.join(reasons)})"
        if not made:
            self.report({'WARNING'}, "Nothing converted: " + note)
            return {'CANCELLED'}
        self.report({'WARNING'} if skipped else {'INFO'},
                    f"{len(made)} countertop product(s) made"
                    + (", " + note if note else ""))
        return {'FINISHED'}


classes = (
    hb_frameless_OT_add_countertops,
    hb_frameless_OT_remove_countertops,
    hb_frameless_OT_countertop_boolean_cut,
    hb_frameless_OT_countertop_joints,
    hb_frameless_OT_countertop_finished_back,
    hb_frameless_OT_countertop_draw_bolts,
    hb_frameless_OT_countertop_parts,
    hb_frameless_OT_countertop_to_product,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
