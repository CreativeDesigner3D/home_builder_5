"""Turning drawn laminate countertops into countertop products.

Add Countertops draws each laminate top as one mesh. The library's slab
countertop is a part: it has a cut size, splashes that are parts of their
own, and everything that reads parts sees it. ``convert`` replaces drawn
tops with that product, piece for piece: the same footprint, thickness,
splashes, scribes, edge, build-up, field joints and draw bolts.

Only a plain rectangular top has a product to become. One that is another
shape, has corners other than the countertop Options' or a hole cut by
hand stays drawn, and so does
every top joined to it, so a joint never has a drawn half and a part half.
"""
import bpy
from mathutils import Matrix, Vector

from ... import hb_types, units
from ..common import countertop_common as cc

# On a product made from a drawn top, so adding the room's countertops
# again replaces it like the drawn one it came from.
PROP_FROM_DRAWN = 'hb_slab_from_drawn'
_TOL = units.inch(0.01)
_LEVEL = units.inch(0.25)


def _standard_corners(obj, rect):
    """Whether a top's corners are the ones the countertop Options give
    it, which is what the product's will be: the Options' radius at each
    finished end, front and open back, and square anywhere else."""
    from .operators import ops_countertop
    from ... import hb_project
    lam = cc._dict(obj.get(cc.LAMINATE_KEY))
    radius = ops_countertop.corner_radius(
        hb_project.get_main_scene().hb_frameless)
    for (x, y), corner in zip(cc.outline_of(obj), cc.corners_of(obj)):
        side = 'left' if abs(x - rect[0]) < 1e-6 else 'right'
        rounds = (radius > 0.0 and lam.get(side) == 'FINISHED'
                  and (abs(y - rect[2]) < 1e-6
                       or lam.get('back') == 'FINISHED'))
        if not rounds:
            if corner[0] != cc.CORNER_SHARP:
                return False
        elif (corner[0] != cc.CORNER_RADIUS
                or any(abs(v - radius) > _TOL for v in corner[1:3])):
            return False
    return True


def _blocked(obj):
    """Why a drawn top can't become a product, or None when it can."""
    if not obj.get(cc.LAMINATE_KEY):
        return "not a laminate countertop"
    cc.ensure_outline(obj)
    rect = cc.design_rect(obj)
    if rect is None:
        return "not a plain rectangle"
    if not _standard_corners(obj, rect):
        return "shaped corners"
    if any(m.type == 'BOOLEAN' for m in obj.modifiers):
        return "a hole cut by hand"
    splash = cc._dict(obj.get(cc.SPLASH_KEY))
    if splash and not splash.get('back', True):
        return "an end splash with no back splash"
    return None


def _footprint(obj):
    """(points, underside z) of a top in the world."""
    world = cc.world_matrix(obj)
    z = float(obj.get(cc.TOP_KEY, 0.0))
    points = [world @ Vector((x, y, z)) for x, y in cc.outline_of(obj)]
    return points, points[0].z if points else 0.0


def _touch(a, b):
    """Whether two tops lie level and edge to edge."""
    pa, za = _footprint(a)
    pb, zb = _footprint(b)
    if not pa or not pb or abs(za - zb) > _LEVEL:
        return False
    return cc._touching(pa, pb, _LEVEL)


def joined_to(tops, pool):
    """``tops`` and every top of ``pool`` met by going from one to the
    next across the joints between them."""
    found, todo = list(tops), list(tops)
    while todo:
        top = todo.pop()
        for other in pool:
            if other not in found and _touch(top, other):
                found.append(other)
                todo.append(other)
    return found


def _covers(obj, rect, under, scene):
    """(x0, x1, front y) of the base cabinets under a top, in its own
    space, or None when nothing stands under it."""
    to_top = cc.world_matrix(obj).inverted()
    xs, fronts = [], []
    for cab in scene.objects:
        if not cab.get('IS_FRAMELESS_CABINET_CAGE'):
            continue
        cage = hb_types.GeoNodeCage(cab)
        w, d, h = (cage.get_input(n) for n in ('Dim X', 'Dim Y', 'Dim Z'))
        local = to_top @ cc.world_matrix(cab)
        pts = [local @ Vector((x, y, h)) for x in (0.0, w) for y in (0.0, -d)]
        if abs(pts[0].z - under) > _LEVEL:
            continue
        x0, x1 = min(p.x for p in pts), max(p.x for p in pts)
        y0, y1 = min(p.y for p in pts), max(p.y for p in pts)
        if (min(x1, rect[1]) - max(x0, rect[0]) <= _TOL
                or min(y1, rect[3]) - max(y0, rect[2]) <= _TOL):
            continue
        xs += [x0, x1]
        # A corner unit's wing runs out past the front of its run.
        if not cab.get('IS_CORNER_CABINET'):
            fronts.append(y0)
    if not xs:
        return None
    return min(xs), max(xs), min(fronts) if fronts else rect[2]


def _make(obj, scene):
    """The product standing where a drawn top stands, not joined to its
    neighbours yet. Returns its pieces, left to right."""
    from ..closets import (slab_buildup, slab_corners, slab_joints,
                           types_closets)
    lam = cc._dict(obj.get(cc.LAMINATE_KEY))
    splash = cc._dict(obj.get(cc.SPLASH_KEY))
    build = cc._dict(obj.get(cc.BUILDUP_KEY))
    x0, x1, y0, y1 = rect = cc.design_rect(obj)
    under = float(obj.get(cc.TOP_KEY, 0.0))
    covers = _covers(obj, rect, under, scene)

    slab = types_closets.add_slab_countertop()
    sp = slab.hb_closet_slab
    # Written past the update callbacks; set_slab_on lays it out.
    covered = {'left': x0, 'right': x1}
    for side, edge, sign in (('left', x0, 1.0), ('right', x1, -1.0)):
        kind = lam.get(side, 'FINISHED')
        finished = kind in ('FINISHED', 'FRIDGE')
        sp[side + '_finished_end'] = finished or kind == 'BUTT'
        # Open beside a refrigerator: no radius on its corners.
        if kind == 'FRIDGE':
            slab[slab_corners.PROP_SQUARE + side] = 1
        overhang = 0.0
        if finished and covers:
            overhang = max((covers[0 if side == 'left' else 1] - edge) * sign,
                           0.0)
        sp['overhang_' + side] = overhang
        covered[side] = edge + sign * overhang
        # An end against a tall cabinet or panel has no splash and is
        # left raw.
        if kind == 'BUTT':
            for edge_set in ('edge_' + side, 'edge_splash_' + side):
                sp[edge_set] = _enum(sp, edge_set, 'OFF')
        scribe = float(lam.get('scribe_' + side, 0.0))
        if kind == 'WALL' and scribe > 0.0:
            slab[types_closets.PROP_SLAB_SCRIBE + side] = scribe
    front = min(max((covers[2] if covers else y0) - y0, 0.0), (y1 - y0) / 2.0)
    sp['overhang_front'] = front
    sp['include_backsplash'] = bool(splash)
    if splash:
        sp['backsplash_height'] = float(splash.get('height', 0.0))
    sp['draw_bolts'] = bool(lam.get('draw_bolts', True))
    built = lam.get('construction') == 'BUILT_UP'
    sp['construction'] = int(built)
    sp['laminate_edge'] = int(not built or lam.get('edge') != 'SELF')
    if built:
        slab[slab_buildup.PROP_BUILDUP] = {
            'front': float(build.get('front', 0.0)),
            'middle': float(build.get('middle', 0.0)),
            'back': float(build.get('back', 0.0)),
            'clearance': float(build.get('back_gap', 0.0))}
    wall = (obj.parent if obj.parent is not None
            and obj.parent.get('IS_WALL_BP') else None)
    if wall is not None and lam.get('back') == 'FINISHED':
        sp['edge_back'] = _enum(sp, 'edge_back', 'ON')
    props = scene.hb_frameless
    slab[types_closets.PROP_SLAB_THICKNESS] = float(
        obj.get(cc.THICKNESS_KEY, 0.0))
    slab[types_closets.PROP_SLAB_SIDE_OVERHANG] = (
        props.countertop_overhang_sides)
    slab[types_closets.PROP_SLAB_SEEDED] = 1
    slab[PROP_FROM_DRAWN] = 1
    mats = [m for m in obj.data.materials if m is not None]
    if mats:
        slab[types_closets.PROP_SLAB_MATERIAL] = mats[0].name

    # On its wall, or on the island's cabinet or group so it moves with it.
    if obj.parent is not None:
        slab.parent = obj.parent
    frame = cc.world_matrix(obj) @ Matrix.Translation(
        (covered['left'], y1, under))
    types_closets.set_slab_on(slab, (
        frame, covered['right'] - covered['left'], (y1 - y0) - front, ""))
    bpy.context.view_layer.update()

    pieces, start = [slab], x0
    for x in cc.joints_of(obj):
        right = slab_joints.split(pieces[-1], x - start, scene)
        if right is not None:
            pieces.append(right)
            start = x
    return pieces


def _enum(sp, key, value):
    """The stored number of an enum setting, for writing it raw."""
    return sp.bl_rna.properties[key].enum_items[value].value


def convert(context, tops):
    """Make products of these drawn tops and every top joined to them.
    Returns (products, [(top name, why it stays drawn)])."""
    from ..closets import slab_joints
    scene = context.scene
    pool = cc.laminate_tops(scene)
    tops = joined_to([t for t in tops if t in pool], pool)
    why = {t.name: _blocked(t) for t in tops}
    held = joined_to([t for t in tops if why[t.name]], pool)
    skipped = [(t.name, why[t.name] or "joined to one that stays drawn")
               for t in tops if t in held]
    made = []
    with slab_joints.held(scene):
        for top in [t for t in tops if t not in held]:
            made += _make(top, scene)
            bpy.data.objects.remove(top, do_unlink=True)
        context.view_layer.update()
    cc.sync_bolts(scene)
    return made, skipped


def _bounds(points):
    xs, ys = [p.x for p in points], [p.y for p in points]
    return min(xs), max(xs), min(ys), max(ys)


def drop_covered(scene, tops):
    """Take back the new drawn tops that stand where countertop products
    already do (most of their length is covered), so a counter placed from
    the library does not get a second one on it. Returns how many went."""
    from ..closets import types_closets
    slabs = [o for o in scene.objects if types_closets.is_slab_countertop(o)
             and not o.get('hb_preview')]
    if not slabs:
        return 0
    gone = 0
    for top in tops:
        cc.ensure_outline(top)
        inv = cc.world_matrix(top).inverted()
        under = float(top.get(cc.TOP_KEY, 0.0))
        outline = cc.outline_of(top)
        x0, x1 = min(p[0] for p in outline), max(p[0] for p in outline)
        y0, y1 = min(p[1] for p in outline), max(p[1] for p in outline)
        area = 0.0
        for slab in slabs:
            part = hb_types.GeoNodeObject(slab)
            length, width = (part.get_input('Length'),
                             part.get_input('Width'))
            local = inv @ cc.world_matrix(slab)
            pts = [local @ Vector((x, y, 0.0))
                   for x in (0.0, length) for y in (0.0, -width)]
            if abs(pts[0].z - under) > _LEVEL:
                continue
            a0, a1, b0, b1 = _bounds(pts)
            area += (max(min(a1, x1) - max(a0, x0), 0.0)
                     * max(min(b1, y1) - max(b0, y0), 0.0))
        if area > 0.5 * (x1 - x0) * (y1 - y0):
            bpy.data.objects.remove(top, do_unlink=True)
            gone += 1
    return gone


def remove_converted(scene):
    """Take out the products made from drawn tops, with their splashes."""
    from ..closets import slab_joints, types_closets
    gone = [o for o in scene.objects if o.get(PROP_FROM_DRAWN)]
    for obj in gone:
        types_closets._remove_part_tree(obj)
    if gone:
        slab_joints.sync(scene)
    return len(gone)
