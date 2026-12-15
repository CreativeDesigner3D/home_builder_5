"""PLAN view: the strip of floor in front of one wall, drawn from the
products' own boxes rather than projected from their meshes.

Origin = the wall's start at its face; x runs along the wall, the room
is below (negative y). Drawn at the view's 'k' (points to the metre),
so it can stand over an elevation of the same wall and line up with it.

First cut: walls, product outlines, numbers, the wall's length and the
depths. Door swings, countertops and whole-room plans come later.
"""

import math
import re

import bpy
from mathutils import Matrix, Vector

from .. import hb_pdf, hb_types

from ..operators import elevation_mode as em
from ..product_libraries.common import countertop_common as cc
from . import draft
from .drawing import Drawing
from . import scope, views

DEFAULT_DEPTH = 44.0 * draft.INCH       # how far into the room the strip shows


def _number(obj):
    return views.unit_number(obj)


LABEL_SIZE, LABEL_MIN_SIZE = 5.0, 3.5


def _fitted_label(page, cx, cy, text, room):
    """An appliance's name centred in its box: set smaller when the box
    is narrow, on two lines when that is still too wide."""
    size = LABEL_SIZE
    while size > LABEL_MIN_SIZE and hb_pdf.text_width(text, size) > room:
        size -= 0.25
    if hb_pdf.text_width(text, size) <= room or ' ' not in text:
        draft.text_centered(page, cx, cy, text, size)
        return
    words = text.split()
    cut = max(range(1, len(words)), key=lambda i: -abs(
        len(' '.join(words[:i])) - len(' '.join(words[i:]))))
    draft.text_centered(page, cx, cy + size * 0.6, ' '.join(words[:cut]),
                        size)
    draft.text_centered(page, cx, cy - size * 0.6, ' '.join(words[cut:]),
                        size)


def _fill(out, obj, skip, poly):
    """A cabinet standing on the floor, filled in its style's colour."""
    colour = None if skip else em.part_fill(obj)
    if colour is not None:
        out.fill_color(colour)
        out.polygon(poly, fill=True, stroke=False)


def resolve(context, view, _width, _height):
    wall = views.wall_of(view)
    if wall is None:
        return None
    scene = context.scene
    k = view.get('k') or views.HALF_INCH_SCALE
    depth = view.get('depth') or DEFAULT_DEPTH
    F, Fi, length, _Hw = em._frame(wall)
    thickness = em._wall_dims(wall)[2]
    deps = context.evaluated_depsgraph_get()
    floor = -depth
    out = Drawing()

    def P(x, y):
        return (x * k, y * k)

    def box(obj):
        ev = obj.evaluated_get(deps)
        return [Fi @ (ev.matrix_world @ Vector(c)) for c in ev.bound_box]

    # The run seen from above, every part's edges, under the walls;
    # boxes for the cabinets only if that finds nothing.
    items = [it for it in views.wall_items(scene, wall)
             if it.kind != 'OPENING']
    above = None
    if view.get('top_view', True) and items:
        ax0 = min([0.0] + [it.x0 for it in items]) - 0.05
        ax1 = max([length] + [it.x1 for it in items]) + 0.05
        above = _top_view(context, scene, F,
                          [it.obj for it in items],
                          em._print_owners(items, scene, molding=True),
                          k, (ax0, ax1, floor, 0.0))
        if above:
            above.place(out, ax0 * k, floor * k)

    # This wall, and whatever of the others shows in the strip: hatched,
    # or filled grey ('walls': 'FILL') with the wall's name in it.
    fill = view.get('walls') == 'FILL'
    for other in scope.room_walls(scene):
        poly = draft.clip_below(
            draft.hull([(p.x, p.y) for p in box(other)]), floor)
        if len(poly) < 3:
            continue
        if fill:
            out.fill_color(WALL_FILL)
            out.stroke_color(draft.INK)
            out.line_width(0.5)
            out.polygon([P(*p) for p in poly], fill=True, stroke=True)
        else:
            draft.hatch(out, [P(*p) for p in poly])
    number = scope.wall_numbers(scene).get(wall.name)
    if fill and number:
        size = min(WALL_NAME_SIZE, thickness * k * 0.55)
        if size >= WALL_NAME_MIN:
            cx, cy = P(length / 2.0, thickness / 2.0)
            out.fill_color(draft.INK)
            draft.text_centered(out, cx, cy - size * 0.35, f"Wall {number}",
                                size,
                                halo=False)
    boxes = []
    for it in views.wall_items(scene, wall):
        if it.kind == 'OPENING':
            continue
        y0 = min(p.y for p in box(it.obj))
        boxes.append((it, it.x0, it.x1, max(y0, floor)))
    # What hangs is drawn first, dashed, under what stands on the floor.
    for it, x0, x1, y0 in sorted(boxes, key=lambda b: b[0].kind != 'UPPER'):
        a, b = P(x0, y0), P(x1, 0.0)
        appliance = bool(it.obj.get('IS_APPLIANCE'))
        if not above:
            _fill(out, it.obj, it.kind == 'UPPER' or appliance,
                  [a, (b[0], a[1]), b, (a[0], b[1])])
            out.stroke_color(draft.INK)
            if it.kind == 'UPPER':
                out.line_width(0.45)
                out.dash(5.0, 3.0)
            elif appliance:
                out.line_width(0.45)
                out.dash(8.0, 2.0)
            else:
                out.line_width(0.8)
                out.dash()
            out.lines([((a[0], a[1]), (b[0], a[1])),
                       ((b[0], a[1]), (b[0], b[1])),
                       ((a[0], a[1]), (a[0], b[1]))])
            out.dash()
        cx = (a[0] + b[0]) / 2.0
        cy = a[1] + (b[1] - a[1]) * (0.5 if it.kind == 'UPPER' else 0.28)
        number = _number(it.obj)
        if number and (b[0] - a[0]) > 16.0:
            views.number_tag(out, cx, cy, number, (b[0] - a[0]) - 3.0)
        elif appliance:
            _fitted_label(out, cx, cy, it.name.upper(), (b[0] - a[0]) - 4.0)
    # The wall's length over the top, one depth each down the left.
    top = thickness * k
    draft.dim_h(out, 0.0, length * k, top + 22.0,
                em.format_length(scene, length), ext_to=top)
    depths = []
    for it, _x0, _x1, y0 in boxes:
        d = round(-y0 / draft.INCH * 16) / 16.0
        if (d > 1.0 and not it.obj.get('IS_APPLIANCE')
                and all(abs(d - e) > 0.2 for e in depths)):
            depths.append(d)
    x = -thickness * k - 14.0
    for d in sorted(depths, reverse=True):
        draft.dim_v(out, -d * draft.INCH * k, 0.0, x,
                    em.format_length(scene, d * draft.INCH), ext_to=0.0)
        x -= 34.0
    out.anchors['wall_start'] = (0.0, 0.0)
    out.anchors['marker'] = (length * k / 2.0, floor * k - 2.0)
    out.info = {'k': k, 'top': top + 34.0}
    return out


# ---- The whole room ------------------------------------------------------------

WALL_FILL = (0.8, 0.8, 0.8)            # a wall cut through, on the room plan
WALL_NAME_SIZE, WALL_NAME_MIN = 6.5, 4.0    # points, lettered in the wall
ROOM_SCALES = ((24, '1/2"'), (32, '3/8"'), (48, '1/4"'), (64, '3/16"'),
               (96, '1/8"'), (128, '3/32"'))
DOOR_OPEN = math.radians(30.0)
DOOR_ROLES = {'LEFT_DOOR': -1, 'RIGHT_DOOR': 1}     # the side it is hinged


def _label(name):
    """An object's name as a label: upper case, without the '.001' Blender
    adds to a copy."""
    return re.sub(r'\.\d{3,}$', '', name).upper()


# What a product's ends say on the plan (FINISH, 4" FLUSH FIN, PANELED):
# fn(obj) -> [('LEFT' | 'RIGHT' | 'BACK', text)], registered by the
# add-on that knows its products' finished ends.
_end_label_sources = []


def register_end_labels(fn):
    if fn not in _end_label_sources:
        _end_label_sources.append(fn)


def unregister_end_labels(fn):
    if fn in _end_label_sources:
        _end_label_sources.remove(fn)


def _end_labels(obj):
    for fn in list(_end_label_sources):
        try:
            got = fn(obj)
        except Exception as exc:
            print(f"Plan end labels: {exc}")
            continue
        if got:
            return list(got)
    return []


def _end_notes(obj, deps):
    """[(edge point, outward unit, text)] in metres for each labelled
    end of a product: the middle of the end, the way out from it."""
    labels = _end_labels(obj)
    if not labels:
        return []
    ev = obj.evaluated_get(deps)
    bb = [Vector(c) for c in ev.bound_box]
    lx0, lx1 = min(c.x for c in bb), max(c.x for c in bb)
    ly0, ly1 = min(c.y for c in bb), max(c.y for c in bb)
    if lx1 - lx0 < 1e-4:
        return []
    m = ev.matrix_world
    out = []
    for side, text in labels:
        local, way = {'LEFT': ((lx0, (ly0 + ly1) / 2.0), (-1.0, 0.0)),
                      'RIGHT': ((lx1, (ly0 + ly1) / 2.0), (1.0, 0.0)),
                      'BACK': (((lx0 + lx1) / 2.0, ly1), (0.0, 1.0))
                      }.get(side, (None, None))
        if local is None:
            continue
        p = m @ Vector((local[0], local[1], 0.0))
        d = m.to_3x3() @ Vector((way[0], way[1], 0.0))
        n = math.hypot(d.x, d.y) or 1.0
        out.append(((p.x, p.y), (d.x / n, d.y / n), str(text)))
    return out


def _text_along(page, cx, cy, text, size, angle, halo=True):
    """Text centred on (cx, cy), running at `angle`, never upside down;
    with a white halo under it, so it reads over line work."""
    if angle > math.pi / 2.0 + 1e-6 or angle < -math.pi / 2.0 - 1e-6:
        angle += math.pi
    if angle > math.pi:
        angle -= 2.0 * math.pi
    w = hb_pdf.text_width(text, size)
    ca, sa = math.cos(angle), math.sin(angle)
    page.fill_color(draft.INK)
    page.text(cx - ca * w / 2.0 + sa * size * 0.35,
              cy - sa * w / 2.0 - ca * size * 0.35, text, size, angle=angle,
              halo=(draft.WHITE, 2.5) if halo else None)


def _meet(p, d, q, e):
    """Where the line through p along d meets the line through q along
    e, or None when they run (nearly) parallel."""
    den = d[0] * e[1] - d[1] * e[0]
    if abs(den) < 1e-6 * math.hypot(*d) * math.hypot(*e):
        return None
    t = ((q[0] - p[0]) * e[1] - (q[1] - p[1]) * e[0]) / den
    return (p[0] + d[0] * t, p[1] + d[1] * t)


def _convex(poly):
    """True when a quad turns the same way at every corner (no twist)."""
    signs = set()
    for i in range(len(poly)):
        a, b, c = poly[i - 2], poly[i - 1], poly[i]
        z = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(z) > 1e-12:
            signs.add(z > 0)
    return len(signs) == 1


def _mitred_walls(walls):
    """Each wall's outline from above, its ends cut where it meets the
    next wall: the faces of both run on to where they cross, so a corner
    is one clean joint, not two boxes overlapping or a notch between
    them. `walls` is [(W, length, thickness)] with W(x, y) the wall's
    own frame (y 0 its room face, y thickness its back)."""
    shapes = []
    for W, length, t in walls:
        shapes.append({'W': W, 't': t, 'faces': {
            c: (W(0.0, c), (W(1.0, c)[0] - W(0.0, c)[0],
                            W(1.0, c)[1] - W(0.0, c)[1])) for c in (0.0, t)},
            'ends': {0: [W(0.0, 0.0), W(0.0, t)],
                     1: [W(length, 0.0), W(length, t)]},
            'mid': {0: W(0.0, t / 2.0), 1: W(length, t / 2.0)},
            'room': (W(0.0, -1.0)[0] - W(0.0, 0.0)[0],
                     W(0.0, -1.0)[1] - W(0.0, 0.0)[1])})
    joints = []
    for a in shapes:
        for end in (0, 1):
            ax, ay = a['mid'][end]
            best = None
            for b in shapes:
                if b is a:
                    continue
                for other in (0, 1):
                    bx, by = b['mid'][other]
                    gap = math.hypot(bx - ax, by - ay)
                    reach = 1.5 * max(a['t'], b['t'])
                    if gap <= reach and (best is None or gap < best[0]):
                        best = (gap, b, other)
            if best is None:
                continue
            b, other = best[1], best[2]
            # Room face to room face, back to back; the other way round
            # when the walls were drawn facing opposite ways.
            for pair in (((0.0, 0.0), (a['t'], b['t'])),
                         ((0.0, b['t']), (a['t'], 0.0))):
                cut = []
                for ca, cb in pair:
                    pa, da = a['faces'][ca]
                    pb, db = b['faces'][cb]
                    cut.append(_meet(pa, da, pb, db))
                if None in cut or any(
                        math.hypot(c[0] - ax, c[1] - ay)
                        > 3.0 * max(a['t'], b['t']) for c in cut):
                    continue
                ends = dict(a['ends'])
                ends[end] = cut
                quad = [ends[0][0], ends[1][0], ends[1][1], ends[0][1]]
                if _convex(quad):
                    a['ends'][end] = cut
                    joints.append((shapes.index(a), end, shapes.index(b),
                                   other, cut))
                    break
    return [[s['ends'][0][0], s['ends'][1][0], s['ends'][1][1],
             s['ends'][0][1]] for s in shapes], joints, shapes


def _cage_front(obj, Fi):
    """The front of `obj` in the wall frame `Fi` from its own depth (a
    door or a top past the box is not the cabinet's depth); None for
    what has no cage size."""
    try:
        cage = hb_types.GeoNodeCage(obj)
        dx, dy = cage.get_input('Dim X'), cage.get_input('Dim Y')
        mirror = cage.has_input('Mirror Y') and cage.get_input('Mirror Y')
    except Exception:
        return None
    if not dx or not dy:
        return None
    mw = obj.matrix_world
    return min((Fi @ (mw @ Vector((x, y, 0.0)))).y
               for x in (0.0, dx) for y in ((-dy, 0.0) if mirror
                                            else (0.0, dy)))


def _corner_angles(shapes, joints):
    """[(corner, unit away from it, text)] for each corner where two
    walls meet at other than a right angle: the angle between them (the
    one under 180), set on its own side, at the room face or the back
    as that side is."""
    out, seen = [], set()
    for i, end, j, other, cut in joints:
        if (j, other, i, end) in seen:
            continue
        seen.add((i, end, j, other))
        a, b = shapes[i], shapes[j]
        da, db = a['faces'][0.0][1], b['faces'][0.0][1]
        u = (-da[0], -da[1]) if end == 1 else da
        v = (db[0], db[1]) if other == 0 else (-db[0], -db[1])
        nu, nv = math.hypot(*u) or 1.0, math.hypot(*v) or 1.0
        u, v = (u[0] / nu, u[1] / nu), (v[0] / nv, v[1] / nv)
        cos = max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))
        angle = math.degrees(math.acos(cos))
        bis = (u[0] + v[0], u[1] + v[1])
        nb = math.hypot(*bis)
        if nb < 1e-6:
            continue
        bis = (bis[0] / nb, bis[1] / nb)
        if min(abs(angle - r) for r in (90.0, 180.0)) < 1.0:
            continue
        into_room = bis[0] * a['room'][0] + bis[1] * a['room'][1] > 0.0
        corner = cut[0] if into_room else cut[1]
        out.append((corner, bis, f"{angle:.0f}\u00b0"))
    return out


def _housed(obj):
    """The name of the appliance a cabinet houses, or None."""
    for child in obj.children_recursive:
        if child.get('IS_APPLIANCE'):
            return _label(child.name)[:14]
    return None


def _ancestors(obj):
    obj = obj.parent
    while obj is not None:
        yield obj
        obj = obj.parent


def _free_product(obj, on_walls):
    """Whether obj is a product standing on its own (an island's
    cabinet), not on a wall nor inside another product."""
    return (em._is_product(obj) and obj.name not in on_walls
            and not obj.get('IS_CAGE_GROUP')
            and em._wall_of(obj) is None
            and (obj.get('IS_GEONODE_CAGE') or not obj.hide_render)
            and not any(em._is_product(p) and not p.get('IS_CAGE_GROUP')
                        for p in _ancestors(obj)))


LEG_ROLES = ('FRONT_LEFT_LEG', 'FRONT_RIGHT_LEG', 'BACK_LEFT_LEG',
             'BACK_RIGHT_LEG', 'LEG')


RAIL_ROLES = ('BACK_RAIL', 'FRONT_RAIL')


def _frame_reveals(group, G):
    """[(x0, x1, y, reveal, y0, y1)] for each support frame in the
    island whose longest rail stops short of the frame's ends by under
    an inch: the rail's run along the island's length at the middle of
    the frame's depth, the reveal at its ends, the frame's depth."""
    from . import island
    Gi = G.inverted_safe()
    out = []
    for product in island._products(group):
        if not em._is_support_frame(product):
            continue
        pts = [Gi @ (product.matrix_world @ Vector(c))
               for c in island._corners(product)]
        fx0, fx1 = min(p.x for p in pts), max(p.x for p in pts)
        fy0, fy1 = min(p.y for p in pts), max(p.y for p in pts)
        rails = []
        for part in product.children_recursive:
            if (part.type == 'MESH' and not part.hide_render
                    and part.get('hb_part_role') in RAIL_ROLES):
                q = [Gi @ (part.matrix_world @ Vector(c))
                     for c in part.bound_box]
                rails.append((min(p.x for p in q), max(p.x for p in q)))
        if not rails:
            continue
        ra, rb = max(rails, key=lambda r: r[1] - r[0])
        reveal = min(ra - fx0, fx1 - rb)
        if draft.INCH / 32 < reveal < draft.INCH:
            out.append((ra, rb, (fy0 + fy1) / 2.0, reveal, fy0, fy1))
    return out


def _island_breaks(group, G, box, deps):
    """(xs, ys): where the island's pieces start and end along its
    length and across its depth, in its frame G, ends included: each
    cabinet (with the back it carries), each support frame and its legs.
    Breaks closer than an inch to one already kept are dropped."""
    from . import island
    x0, x1, y0, y1 = box
    Gi = G.inverted_safe()
    xs, ys = [x0, x1], [y0, y1]

    def extent(obj, corners):
        pts = [Gi @ (obj.matrix_world @ Vector(c)) for c in corners]
        return (min(p.x for p in pts), max(p.x for p in pts),
                min(p.y for p in pts), max(p.y for p in pts))

    for product in island._products(group):
        a, b, c, d = extent(product, island._corners(product))
        legs = []
        for part in product.children_recursive:
            if part.type != 'MESH' or part.hide_render:
                continue
            pa, pb, pc, pd = extent(part, part.bound_box)
            if part.get('hb_part_role') in LEG_ROLES:
                legs.append((pa, pb, pc, pd))
            elif pd > d and pd - d < draft.INCH:
                d = pd              # a finished back on the cabinet
        xs += [a, b]
        ys += [c, d]
        for la, lb, lc, ld in legs:
            xs += [la, lb]
            ys += [lc, ld]

    def kept(values, lo, hi):
        out = []
        for v in sorted(min(max(v, lo), hi) for v in values):
            if not out or v - out[-1] >= draft.INCH:
                out.append(v)
        if hi - out[-1] < draft.INCH:
            out[-1] = hi
        return out
    return kept(xs, x0, x1), kept(ys, y0, y1)


def _room_parts(context):
    """The room from above, in metres: walls, product footprints, door
    swings, countertops, and where each wall's elevation looks from."""
    scene = context.scene
    deps = context.evaluated_depsgraph_get()
    out = {'walls': [], 'boxes': [], 'swings': [], 'tops': [], 'dims': [],
           'markers': {}, 'openings': [], 'names': [], 'islands': [],
           'depths': [], 'angles': [], 'aisles': [], 'notes': [],
           'spans': []}
    info = []

    def world_hull(obj):
        ev = obj.evaluated_get(deps)
        pts = [ev.matrix_world @ Vector(c) for c in ev.bound_box]
        return draft.hull([(p.x, p.y) for p in pts])

    on_walls = set()
    outlines = []
    numbers = scope.wall_numbers(scene)
    for index, wall in enumerate(scope.room_walls(scene)):
        number = numbers.get(wall.name, index + 1)
        F, Fi, length, _Hw = em._frame(wall)
        thickness = em._wall_dims(wall)[2]

        def W(x, y, F=F):
            p = F @ Vector((x, y, 0.0))
            return (p.x, p.y)

        outlines.append((W, length, thickness))
        angle = math.atan2(W(1.0, 0.0)[1] - W(0.0, 0.0)[1],
                           W(1.0, 0.0)[0] - W(0.0, 0.0)[0])
        deepest = 0.0
        found = views.wall_items(scene, wall)
        for it in found:
            if it.kind == 'OPENING':
                out['openings'].append(_opening(it, W, thickness, deps))
        items = [it for it in found if it.kind != 'OPENING']
        for it in items:
            on_walls.add(it.obj.name)
            y0 = _cage_front(it.obj, Fi)
            if y0 is None:
                ev = it.obj.evaluated_get(deps)
                y0 = min((Fi @ (ev.matrix_world @ Vector(c))).y
                         for c in ev.bound_box)
            deepest = min(deepest, y0)
            appliance = bool(it.obj.get('IS_APPLIANCE'))
            out['boxes'].append({
                'poly': [W(it.x0, y0), W(it.x1, y0), W(it.x1, 0.0),
                         W(it.x0, 0.0)],
                'kind': 'APPLIANCE' if appliance else it.kind,
                'fill': em.part_fill(it.obj),
                'label': (_label(it.name)[:12] if appliance
                          else _number(it.obj)),
                'text': None if appliance or _number(it.obj)
                else _housed(it.obj),
                'at': W((it.x0 + it.x1) / 2.0,
                        y0 * (0.5 if it.kind == 'UPPER' else 0.72)),
                'angle': angle, 'y0': y0})
            # An upper's ends are only noted where nothing stands below.
            if it.kind != 'UPPER' or not any(
                    o.kind != 'UPPER' and o.x0 < (it.x0 + it.x1) / 2.0 < o.x1
                    for o in items):
                out['notes'] += _end_notes(it.obj, deps)
            for part in it.obj.children_recursive:
                side = DOOR_ROLES.get(part.get('hb_part_role'))
                if side is None or part.type != 'MESH' or part.hide_render:
                    continue
                pe = part.evaluated_get(deps)
                pts = [Fi @ (pe.matrix_world @ Vector(c))
                       for c in pe.bound_box]
                px0, px1 = min(p.x for p in pts), max(p.x for p in pts)
                front = min(p.y for p in pts)
                width = px1 - px0
                if width < 0.05:
                    continue
                hinge = px0 if side < 0 else px1
                arc = []
                for i in range(7):
                    a = DOOR_OPEN * i / 6.0
                    arc.append(W(hinge - side * width * math.cos(a),
                                 front - width * math.sin(a)))
                out['swings'].append((W(hinge, front), arc))
        out['names'].append((W(length / 2.0, thickness / 2.0),
                             W(length / 2.0 + 1.0, thickness / 2.0),
                             f"Wall {number}", thickness,
                             W(length / 2.0, thickness)))
        if items:
            # Outside the wall, one row each from the wall out: the sink
            # and range centerlines, the run's overall (where it is not
            # the wall's length), the wall's length.
            row = 0
            try:
                lines = em._centerlines(scene, wall, length, items)
            except Exception as exc:
                print(f"Plan centerlines: {exc}")
                lines = []
            for cl in lines:
                x, x_end = cl['x'], cl['from_x']
                if abs(x - x_end) > draft.INCH / 16:
                    out['dims'].append((W(x_end, thickness), W(x, thickness),
                                        W(x_end, thickness + 1.0),
                                        abs(x - x_end), row, "CL"))
            if lines:
                row += 1
            run = [it for it in items if it.kind != 'UPPER'] or items
            r0 = max(0.0, min(it.x0 for it in run))
            r1 = min(length, max(it.x1 for it in run))
            if r1 - r0 > 0.01 and abs((r1 - r0) - length) > draft.INCH / 16:
                out['dims'].append((W(r0, thickness), W(r1, thickness),
                                    W(r0, thickness + 1.0), r1 - r0, row,
                                    "OA"))
                row += 1
            out['dims'].append((W(0.0, thickness), W(length, thickness),
                                W(0.0, thickness + 1.0), length, row, None))
            lowers = [it for it in items if it.kind != 'UPPER']
            uppers = [it for it in items if it.kind == 'UPPER']
            info.append({
                'index': index, 'W': W, 'Fi': Fi, 'r0': r0, 'r1': r1,
                'x0': min(it.x0 for it in items),
                'x1': max(it.x1 for it in items),
                'front': min([b['y0'] for b in out['boxes'][-len(items):]
                              if b['kind'] != 'UPPER'] or [0.0])
                if lowers else None,
                'lowers': [(it.x0, it.x1, b['y0'], b['kind'] == 'APPLIANCE')
                           for it, b in zip(items, out['boxes'][-len(items):])
                           if it.kind != 'UPPER'],
                'upper': (-min(b['y0'] for b in out['boxes'][-len(items):]
                               if b['kind'] == 'UPPER') if uppers else None)})
            # Its elevation looks at it from out in the room.
            stand = W(length / 2.0, deepest - 0.25)
            toward = W(length / 2.0, deepest)
            out['markers'][wall.name] = (
                stand, (toward[0] - stand[0], toward[1] - stand[1]))
    out['walls'], joints, shapes = _mitred_walls(outlines)
    out['angles'] = _corner_angles(shapes, joints)
    joined = {(i, e) for i, e, _j, _o, _cut in joints}
    # The cabinets' depths, at the run's open end (the end not in a
    # corner): the upper's nearer the cabinets, the base's past it.
    for w in info:
        end = next((e for e in (1, 0) if (w['index'], e) not in joined),
                   None)
        if end is None:
            continue
        W = w['W']
        x = w['x1'] if end == 1 else w['x0']
        way = 1.0 if end == 1 else -1.0
        row = 0
        # The base at that end, not the deepest along the run (a tall
        # oven cabinet or a range standing proud).
        base = sorted(w['lowers'], key=lambda s: s[1] if end == 1
                      else -s[0])
        front = base[-1][2] if base else None
        for depth in (w['upper'], -front if front else None):
            if depth and depth > 0.01:
                out['depths'].append((W(x, 0.0), W(x, -depth),
                                      W(x + way, 0.0), depth, row))
                row += 1
    for obj in scope.objects(scene):
        if cc.is_countertop(obj):
            out['tops'].append(world_hull(obj))
        elif _free_product(obj, on_walls):
            poly = world_hull(obj)
            if len(poly) >= 3:
                cx = sum(p[0] for p in poly) / len(poly)
                cy = sum(p[1] for p in poly) / len(poly)
                appliance = bool(obj.get('IS_APPLIANCE'))
                out['notes'] += _end_notes(obj, deps)
                ax = obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
                out['boxes'].append({
                    'poly': poly,
                    'kind': 'APPLIANCE' if appliance else 'LOWER',
                    'fill': em.part_fill(obj),
                    'label': (_label(obj.name)[:12] if appliance
                              else _number(obj)),
                    'text': None if appliance or _number(obj)
                    else _housed(obj),
                    'at': (cx, cy), 'angle': math.atan2(ax.y, ax.x)})
    # Each island's overall size, its length along the back and its
    # depth down one end, each with the pieces that make it up (the
    # cabinets, a support frame's legs and the open bay between) where
    # there is more than one.
    from . import island
    for group in island.islands(scene):
        found = island._box(group)
        if found is None:
            continue
        G, x0, x1, y0, y1, _z1 = found

        def I(x, y, G=G):
            p = G @ Vector((x, y, 0.0))
            return (p.x, p.y)
        xs, ys = _island_breaks(group, G, (x0, x1, y0, y1), deps)
        # A support frame's rails held in from its ends: the rail's own
        # length across the open bay, and the reveal noted at the end.
        for ra, rb, ry, reveal, fy0, fy1 in _frame_reveals(group, G):
            out['spans'].append((I(ra, ry), I(rb, ry), rb - ra))
            out['notes'].append((I(x1, (fy0 + fy1) / 2.0),
                                 (G.col[0][0], G.col[0][1]),
                                 em.format_length(scene, reveal)
                                 + " REVEAL TYP."))
        row = 0
        if len(xs) > 2:
            for a, b in zip(xs, xs[1:]):
                out['islands'].append((I(a, y1), I(b, y1), I(a, y1 + 1.0),
                                       b - a, row))
            row += 1
        out['islands'].append((I(x0, y1), I(x1, y1), I(x0, y1 + 1.0),
                               x1 - x0, row))
        row = 0
        if len(ys) > 2:
            for a, b in zip(ys, ys[1:]):
                out['islands'].append((I(x0, a), I(x0, b), I(x0 - 1.0, a),
                                       b - a, row))
            row += 1
        out['islands'].append((I(x0, y0), I(x0, y1), I(x0 - 1.0, y0),
                               y1 - y0, row))
        # How far the island stands from each run of base cabinets it
        # faces: the aisle, from the cabinets' fronts.
        corners = [I(x0, y0), I(x1, y0), I(x1, y1), I(x0, y1)]
        for w in info:
            if w['front'] is None:
                continue
            local = [w['Fi'] @ Vector((p[0], p[1], 0.0)) for p in corners]
            lo = max(min(p.x for p in local), w['r0'])
            hi = min(max(p.x for p in local), w['r1'])
            near = max(p.y for p in local)
            # A quarter along the overlap, clear of the island's own
            # dimension at its middle, from the nearest cabinet there (a
            # range stands proud of the run the aisle is planned from).
            xm = lo + (hi - lo) * 0.25
            bases = [s for s in w['lowers'] if not s[3]
                     and s[0] < hi and s[1] > lo] or w['lowers']
            front = min(bases, key=lambda s: 0.0 if s[0] <= xm <= s[1]
                        else min(abs(xm - s[0]), abs(xm - s[1])))[2]                 if bases else w['front']
            gap = front - near
            if hi - lo > 0.05 and 0.05 < gap < 3.0:
                out['aisles'].append((w['W'](xm, front),
                                      w['W'](xm, near), gap))
    return out


def _opening(it, W, thickness, deps):
    """A door or window in a wall, from above: the gap it leaves in the
    wall, and the swing its model draws on the floor."""
    gap = [W(it.x0, -0.002), W(it.x1, -0.002), W(it.x1, thickness + 0.002),
           W(it.x0, thickness + 0.002)]
    faces = []
    for child in it.obj.children_recursive:
        if child.type != 'MESH' or not child.get('IS_2D_ANNOTATION'):
            continue
        ev = child.evaluated_get(deps)
        try:
            mesh = ev.to_mesh()
        except RuntimeError:
            continue
        if mesh is None:
            continue
        try:
            m = ev.matrix_world
            pts = [m @ v.co for v in mesh.vertices]
            if pts and max(abs(p.z) for p in pts) < 0.05:     # on the floor
                for poly in mesh.polygons:
                    faces.append([(pts[i].x, pts[i].y)
                                  for i in poly.vertices])
        finally:
            ev.to_mesh_clear()
    return {'gap': gap, 'faces': faces,
            'jambs': [(W(it.x0, 0.0), W(it.x0, thickness)),
                      (W(it.x1, 0.0), W(it.x1, thickness))]}


def _from_above(context, scene, k, box):
    """The room's products seen straight down at k points to the metre
    over box (x0, x1, y0, y1, world metres), countertops, mouldings and
    model text left off; None
    when there is nothing to see."""
    names, objs = set(), []
    for wall in scope.room_walls(scene):
        items = [it for it in views.wall_items(scene, wall)
                 if it.kind != 'OPENING']
        names |= em._print_owners(items, scene, molding=True)
        objs += [it.obj for it in items]
    on_walls = {o.name for o in objs}
    for obj in scope.objects(scene):
        if _free_product(obj, on_walls):
            objs.append(obj)
            names |= {obj.name} | {c.name for c in obj.children_recursive}
    return _top_view(context, scene, Matrix.Identity(4), objs, names, k,
                     box)


def _top_view(context, scene, F, objs, names, k, box):
    """`objs` (and the parts called `names`) seen straight down at k
    points to the metre over box (x0, x1, y0, y1, metres in frame F, a
    wall's or the world's), countertops, mouldings and model text left
    off; None when there is nothing to see."""
    from . import iso
    tops = {o.name for o in scope.objects(scene)
            if o.get('IS_COUNTERTOP') or cc.is_slab_product(o)
            or o.get('IS_2D_ANNOTATION')}
    names = {n for n in names if n in bpy.data.objects and n not in tops
             and not any(a.name in tops
                         for a in _ancestors(bpy.data.objects[n]))}
    names -= em._molding_names(scene)   # crown, base, light rail: not plan
    if not names or not objs:
        return None
    x0, x1, y0, y1 = box
    Fi = F.inverted_safe()
    z = max((Fi @ (o.matrix_world @ Vector(c))).z for o in objs
            for c in o.bound_box) + 1.0
    C = F @ Matrix.Translation((x0, y0, z))     # looks down -Z, +Y up
    # Line work, never a picture: the preview paints pictures over the
    # line work, and the walls and dimensions go over this.
    drawing = iso.draw_view(context, C, (0.0, x1 - x0, 0.0, y1 - y0),
                            names, k=k, picture=False)
    return drawing if drawing.calls else None


def resolve_room(context, view, width, height):
    """ROOM_PLAN view: the whole room from above, at the largest
    drafting scale that goes in the room the sheet gives it."""
    scene = context.scene
    parts = _room_parts(context)
    pts = [p for poly in parts['walls'] for p in poly]
    pts += [p for b in parts['boxes'] for p in b['poly']]
    if not pts:
        return None
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    pad = 60.0              # points round the room for its dimensions
    k, label = None, None
    chosen = view.get('scale')
    for n, text in ROOM_SCALES:
        if chosen and n != chosen and chosen in dict(ROOM_SCALES):
            continue
        k = 72.0 / 0.0254 / n
        label = text + " = 1'-0\""
        if chosen == n or ((x1 - x0) * k + 2 * pad <= width
                           and (y1 - y0) * k + 2 * pad <= height):
            break
    else:
        k = min((width - 2 * pad) / max(x1 - x0, 1e-6),
                (height - 2 * pad) / max(y1 - y0, 1e-6))
        label = None
    out = Drawing(width, height)
    ox = (width - (x1 - x0) * k) / 2.0
    oy = (height - (y1 - y0) * k) / 2.0

    def P(p):
        return (ox + (p[0] - x0) * k, oy + (p[1] - y0) * k)

    def outline(poly):
        pp = [P(p) for p in poly]
        out.lines([(pp[i], pp[(i + 1) % len(pp)]) for i in range(len(pp))])

    # The cabinets as they are from above, every part's edges, with the
    # tops left off so what is inside them shows; set first, under the
    # walls and dimensions. Boxes only if that finds nothing.
    above = view.get('top_view', True) and _from_above(
        context, scene, k, (x0, x1, y0, y1))
    if above:
        above.place(out, ox, oy)
    for poly in parts['walls']:
        if len(poly) < 3:
            continue
        if above:
            out.fill_color(WALL_FILL)
            out.polygon([P(p) for p in poly], fill=True, stroke=False)
            out.stroke_color(draft.INK)
            out.line_width(0.8)
            outline(poly)
        else:
            draft.hatch(out, [P(p) for p in poly])
    # Doors and windows: a gap in the wall, its jambs, its swing.
    for opening in parts['openings']:
        out.fill_color(draft.WHITE)
        out.polygon([P(p) for p in opening['gap']], fill=True, stroke=False)
        out.stroke_color(draft.INK)
        out.line_width(0.6)
        out.lines([(P(a), P(b)) for a, b in opening['jambs']])
        out.fill_color(draft.INK)
        for face in opening['faces']:
            if len(face) >= 3:
                out.polygon([P(p) for p in face], fill=True, stroke=False)
    for at, toward, name, thickness, back in parts['names']:
        (cx, cy), (tx, ty) = P(at), P(toward)
        angle = math.atan2(ty - cy, tx - cx)
        if above:
            # Lettered in the wall itself, as a drafter does, small
            # enough to sit inside it; past its back where it is too thin.
            band = thickness * k
            size = min(WALL_NAME_SIZE, band * 0.55)
            if size < WALL_NAME_MIN:
                bx, by = P(back)
                n = math.hypot(bx - cx, by - cy) or 1.0
                size = WALL_NAME_SIZE
                cx += (bx - cx) / n * (band / 2.0 + size * 0.5 + 3.0)
                cy += (by - cy) / n * (band / 2.0 + size * 0.5 + 3.0)
            _text_along(out, cx, cy, name, size, angle, halo=False)
            continue
        if angle > math.pi / 2.0 + 1e-6 or angle < -math.pi / 2.0 - 1e-6:
            angle += math.pi            # never upside down
        w = hb_pdf.text_width(name, 6.0)
        ca, sa = math.cos(angle), math.sin(angle)
        hw, hh = w / 2.0 + 3.0, 4.5
        out.fill_color(draft.WHITE)
        out.polygon([(cx + ca * x - sa * y, cy + sa * x + ca * y)
                     for x, y in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))],
                    fill=True, stroke=False)
        out.fill_color(draft.INK)
        out.text(cx - ca * w / 2.0 + sa * 2.1, cy - sa * w / 2.0 - ca * 2.1,
                 name, 6.0, angle=angle)
    out.stroke_color(draft.GREY)
    out.line_width(0.35)
    for poly in ([] if above else parts['tops']):
        if len(poly) >= 3:
            outline(poly)
    order = {'UPPER': 0, 'APPLIANCE': 1, 'LOWER': 2}
    for box in sorted([] if above else parts['boxes'],
                      key=lambda b: order.get(b['kind'], 2)):
        if box['kind'] == 'LOWER' and box.get('fill') and len(box['poly']) >= 3:
            out.fill_color(box['fill'])
            out.polygon([P(p) for p in box['poly']], fill=True, stroke=False)
        out.stroke_color(draft.INK)
        if box['kind'] == 'UPPER':
            out.line_width(0.45)
            out.dash(5.0, 3.0)
        elif box['kind'] == 'APPLIANCE':
            out.line_width(0.45)
            out.dash(8.0, 2.0)
        else:
            out.line_width(0.8)
            out.dash()
        outline(box['poly'])
        out.dash()
    out.stroke_color(draft.GREY)
    out.line_width(0.3)
    for hinge, arc in ([] if above else parts['swings']):
        aa = [P(p) for p in arc]
        out.lines([(P(hinge), aa[-1])]
                  + [(aa[i], aa[i + 1]) for i in range(len(aa) - 1)])
    for box in parts['boxes']:
        if box.get('text'):
            cx, cy = P(box['at'])
            draft.text_centered(out, cx, cy - 2.0, box['text'], 5.0)
        if not box['label']:
            continue
        cx, cy = P(box['at'])
        if box['kind'] == 'APPLIANCE':
            # Along the wall it stands at, the way the run reads.
            _text_along(out, cx, cy, box['label'], 5.0,
                        box.get('angle', 0.0))
            continue
        views.number_tag(out, cx, cy, box['label'])
    def dim(a, b, outward, length, gap):
        pa, pb, po = P(a), P(b), P(outward)
        n = math.hypot(po[0] - pa[0], po[1] - pa[1]) or 1.0
        off = ((po[0] - pa[0]) / n * gap, (po[1] - pa[1]) / n * gap)
        draft.dim_aligned(out, pa, pb, off, em.format_length(scene, length))

    for a, b, outward, length, row, tag in parts['dims']:
        pa, pb, po = P(a), P(b), P(outward)
        n = math.hypot(po[0] - pa[0], po[1] - pa[1]) or 1.0
        gap = 14.0 + 16.0 * row
        off = ((po[0] - pa[0]) / n * gap, (po[1] - pa[1]) / n * gap)
        draft.dim_aligned(out, pa, pb, off, em.format_length(scene, length),
                          tag=tag)
    for a, b, outward, length, row in parts['depths']:
        dim(a, b, outward, length, 12.0 + 16.0 * row)
    for a, b, outward, length, row in parts['islands']:
        dim(a, b, outward, length, 14.0 + 16.0 * row)
    # The aisles: drawn where they are measured, between the faces.
    for a, b, length in parts['aisles'] + parts['spans']:
        draft.dim_aligned(out, P(a), P(b), (0.0, 0.0),
                          em.format_length(scene, length))
    for corner, into, text in parts['angles']:
        cx, cy = P(corner)
        draft.text_centered(out, cx + into[0] * 16.0,
                            cy + into[1] * 16.0 - 2.5, text, 6.0)
    # Finished ends: the word outside the end, running along it.
    for edge, way, text in parts['notes']:
        ex, ey = P(edge)
        size = 5.0
        cx, cy = ex + way[0] * (size + 2.0), ey + way[1] * (size + 2.0)
        _text_along(out, cx, cy, text, size,
                    math.atan2(way[0], -way[1]))
    out.anchors['origin'] = P((0.0, 0.0))       # the room's own zero
    for name, (stand, toward) in parts['markers'].items():
        sx, sy = P(stand)
        out.anchors['marker:' + name] = (sx, sy, toward[0], toward[1])
    out.info = {'k': k, 'scale': label}
    return out


# ---- An island ---------------------------------------------------------------------

def _island_steps(products, Fi, length, deepest):
    """(xs, ys): where an island's pieces break along its length and
    down its depth, in the plan's frame, ends included. A support
    frame's edges and legs come first; a cabinet's edges only where
    they are an inch or more from those, so the sliver of air between
    a cabinet and the frame it stands off reads with the cabinet."""
    def extent(obj, corners):
        pts = [Fi @ (obj.matrix_world @ Vector(c)) for c in corners]
        return (min(p.x for p in pts), max(p.x for p in pts),
                min(p.y for p in pts), max(p.y for p in pts))

    first, then = ([0.0, length], [deepest, 0.0]), ([], [])
    for obj in products:
        frame = em._is_support_frame(obj)
        xs, ys = first if frame else then
        a, b, c, d = extent(obj, obj.bound_box)
        xs += [a, b]
        ys += [c, d]
        for leg in em._support_legs(obj) if frame else ():
            a, b, c, d = extent(leg, leg.bound_box)
            first[0].extend((a, b))
            first[1].extend((c, d))

    def steps(lead, rest, lo, hi):
        out = []
        for v in [v for v in lead] + [v for v in rest]:
            v = min(max(v, lo), hi)
            if all(abs(v - u) >= draft.INCH for u in out):
                out.append(v)
        return sorted(out)
    return (steps(first[0], then[0], 0.0, length),
            steps(first[1], then[1], deepest, 0.0))


def resolve_island(context, view, _width, _height):
    """ISLAND_PLAN view: an island from above, square to its front side
    (the view's 'wall') and at the view's 'k', so it stands under that
    side's elevation and lines up with it. Origin = the front side's
    start at the island's far face; the front is at the bottom."""
    side = views.wall_of(view)
    if side is None or not getattr(side, 'is_stand_in', False):
        return None
    scene = context.scene
    k = view.get('k') or views.HALF_INCH_SCALE
    F, Fi, length, _Hw = em._frame(side)
    deps = context.evaluated_depsgraph_get()
    out = Drawing()

    def P(p):
        return (p[0] * k, p[1] * k)

    def hull_of(obj):
        ev = obj.evaluated_get(deps)
        pts = [Fi @ (ev.matrix_world @ Vector(c)) for c in ev.bound_box]
        return draft.hull([(p.x, p.y) for p in pts])

    def outline(poly):
        pp = [P(p) for p in poly]
        out.lines([(pp[i], pp[(i + 1) % len(pp)]) for i in range(len(pp))])

    tops = [o for root in side.children
            for o in [root] + list(root.children_recursive)
            if cc.is_countertop(o)]
    out.stroke_color(draft.GREY)
    out.line_width(0.35)
    for top in tops:
        poly = hull_of(top)
        if len(poly) >= 3:
            outline(poly)
    def footprint(obj):
        """Its own size, not its bounds: a cabinet's bounds can take in
        what hangs off it (the cabinet behind, at an island's back)."""
        try:
            cage = hb_types.GeoNodeCage(obj)
            dx, dy = cage.get_input('Dim X'), cage.get_input('Dim Y')
            mirror = cage.has_input('Mirror Y') and cage.get_input('Mirror Y')
        except Exception:
            return hull_of(obj)
        if not dx or not dy:
            return hull_of(obj)
        y0, y1 = (-dy, 0.0) if mirror else (0.0, dy)
        mw = obj.matrix_world
        pts = [Fi @ (mw @ Vector((x, y, 0.0)))
               for x, y in ((0.0, y0), (dx, y0), (dx, y1), (0.0, y1))]
        return [(p.x, p.y) for p in pts]

    products = [c for c in side.group.children if em._is_product(c)]
    # The island seen from above, every part's edges; footprints for the
    # cabinets only if that finds nothing.
    above = None
    shapes = [footprint(obj) for obj in products]
    pts = [p for poly in shapes for p in poly]
    if view.get('top_view', True) and pts:
        bx0 = min(p[0] for p in pts) - 0.05
        bx1 = max(p[0] for p in pts) + 0.05
        by0 = min(p[1] for p in pts) - 0.05
        by1 = max(p[1] for p in pts) + 0.05
        names = {n for obj in products
                 for n in [obj.name] + [c.name
                                        for c in obj.children_recursive]}
        above = _top_view(context, scene, F, products, names, k,
                          (bx0, bx1, by0, by1))
        if above:
            above.place(out, bx0 * k, by0 * k)
    deepest = 0.0
    for obj in products:
        poly = footprint(obj)
        if len(poly) < 3:
            continue
        deepest = min(deepest, min(p[1] for p in poly))
        appliance = bool(obj.get('IS_APPLIANCE'))
        if not above:
            _fill(out, obj, appliance, [P(p) for p in poly])
            out.stroke_color(draft.INK)
            if appliance:
                out.line_width(0.45)
                out.dash(8.0, 2.0)
            else:
                out.line_width(0.8)
                out.dash()
            outline(poly)
            out.dash()
        xs = [P(p)[0] for p in poly]
        cx = sum(xs) / len(xs)
        cy = sum(P(p)[1] for p in poly) / len(poly)
        number = _number(obj)
        if number and max(xs) - min(xs) > 16.0:
            views.number_tag(out, cx, cy, number, max(xs) - min(xs) - 3.0)
        elif appliance:
            _fitted_label(out, cx, cy, obj.name.upper(),
                          max(xs) - min(xs) - 4.0)
        if above:
            continue
        # Its doors' swings, worked in the product's own frame (its
        # front is its -y) and turned into the island's.
        M = Fi @ obj.matrix_world
        Mi = obj.matrix_world.inverted_safe()
        out.stroke_color(draft.GREY)
        out.line_width(0.3)
        for part in obj.children_recursive:
            hand = DOOR_ROLES.get(part.get('hb_part_role'))
            if hand is None or part.type != 'MESH' or part.hide_render:
                continue
            pe = part.evaluated_get(deps)
            pts = [Mi @ (pe.matrix_world @ Vector(c)) for c in pe.bound_box]
            px0, px1 = min(p.x for p in pts), max(p.x for p in pts)
            front = min(p.y for p in pts)
            width = px1 - px0
            if width < 0.05:
                continue
            hinge = px0 if hand < 0 else px1
            arc = []
            for i in range(7):
                a = DOOR_OPEN * i / 6.0
                q = M @ Vector((hinge - hand * width * math.cos(a),
                                front - width * math.sin(a), 0.0))
                arc.append(P((q.x, q.y)))
            h = M @ Vector((hinge, front, 0.0))
            out.lines([(P((h.x, h.y)), arc[-1])]
                      + [(arc[i], arc[i + 1]) for i in range(len(arc) - 1)])
    # Over the top its length, broken at a support frame's legs (the
    # length again under the front then); down the right its depth,
    # broken where each piece starts (leg, frame, cabinet); down the
    # left its whole depth.
    xs, ys = _island_steps(products, Fi, length, deepest)
    for a, b in zip(xs, xs[1:]):
        draft.dim_h(out, a * k, b * k, 22.0, em.format_length(scene, b - a),
                    ext_to=0.0)
    if len(xs) > 2:
        low = deepest * k
        draft.dim_h(out, 0.0, length * k, low - 30.0,
                    em.format_length(scene, length), ext_to=low)
    if deepest < -0.01:
        if len(ys) > 2:
            for a, b in zip(ys, ys[1:]):
                draft.dim_v(out, a * k, b * k, length * k + 22.0,
                            em.format_length(scene, b - a),
                            ext_to=length * k, side=1)
        draft.dim_v(out, deepest * k, 0.0, -22.0,
                    em.format_length(scene, -deepest), ext_to=0.0)
    out.anchors['wall_start'] = (0.0, 0.0)
    out.info = {'k': k, 'scale': None}
    return out
