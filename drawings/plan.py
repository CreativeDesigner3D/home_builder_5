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

from mathutils import Vector

from .. import hb_pdf, hb_types

from ..operators import elevation_mode as em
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
    _F, Fi, length, _Hw = em._frame(wall)
    thickness = em._wall_dims(wall)[2]
    deps = context.evaluated_depsgraph_get()
    floor = -depth
    out = Drawing()

    def P(x, y):
        return (x * k, y * k)

    def box(obj):
        ev = obj.evaluated_get(deps)
        return [Fi @ (ev.matrix_world @ Vector(c)) for c in ev.bound_box]

    # This wall, and whatever of the others shows in the strip.
    for other in scope.room_walls(scene):
        poly = draft.clip_below(
            draft.hull([(p.x, p.y) for p in box(other)]), floor)
        if len(poly) >= 3:
            draft.hatch(out, [P(*p) for p in poly])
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
        out.lines([((a[0], a[1]), (b[0], a[1])), ((b[0], a[1]), (b[0], b[1])),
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

ROOM_SCALES = ((24, '1/2"'), (32, '3/8"'), (48, '1/4"'), (64, '3/16"'),
               (96, '1/8"'), (128, '3/32"'))
DOOR_OPEN = math.radians(30.0)
DOOR_ROLES = {'LEFT_DOOR': -1, 'RIGHT_DOOR': 1}     # the side it is hinged


def _label(name):
    """An object's name as a label: upper case, without the '.001' Blender
    adds to a copy."""
    return re.sub(r'\.\d{3,}$', '', name).upper()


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
            'mid': {0: W(0.0, t / 2.0), 1: W(length, t / 2.0)}})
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
                        best = (gap, b)
            if best is None:
                continue
            b = best[1]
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
                    break
    return [[s['ends'][0][0], s['ends'][1][0], s['ends'][1][1],
             s['ends'][0][1]] for s in shapes]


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


def _room_parts(context):
    """The room from above, in metres: walls, product footprints, door
    swings, countertops, and where each wall's elevation looks from."""
    scene = context.scene
    deps = context.evaluated_depsgraph_get()
    out = {'walls': [], 'boxes': [], 'swings': [], 'tops': [], 'dims': [],
           'markers': {}, 'openings': [], 'runs': [], 'names': [],
           'islands': []}

    def world_hull(obj):
        ev = obj.evaluated_get(deps)
        pts = [ev.matrix_world @ Vector(c) for c in ev.bound_box]
        return draft.hull([(p.x, p.y) for p in pts])

    on_walls = set()
    outlines = []
    for number, wall in enumerate(scope.room_walls(scene), 1):
        F, Fi, length, _Hw = em._frame(wall)
        thickness = em._wall_dims(wall)[2]

        def W(x, y, F=F):
            p = F @ Vector((x, y, 0.0))
            return (p.x, p.y)

        outlines.append((W, length, thickness))
        deepest = 0.0
        found = views.wall_items(scene, wall)
        for it in found:
            if it.kind == 'OPENING':
                out['openings'].append(_opening(it, W, thickness, deps))
        items = [it for it in found if it.kind != 'OPENING']
        for it in items:
            on_walls.add(it.obj.name)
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
                        y0 * (0.5 if it.kind == 'UPPER' else 0.72))})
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
                             f"Wall {number}"))
        if items:
            out['dims'].append((W(0.0, thickness), W(length, thickness),
                                W(0.0, thickness + 1.0), length))
            # The run's overall, where it is not the wall's length.
            run = [it for it in items if it.kind != 'UPPER'] or items
            r0 = max(0.0, min(it.x0 for it in run))
            r1 = min(length, max(it.x1 for it in run))
            if r1 - r0 > 0.01 and abs((r1 - r0) - length) > draft.INCH / 16:
                out['runs'].append((W(r0, thickness), W(r1, thickness),
                                    W(r0, thickness + 1.0), r1 - r0))
            # Its elevation looks at it from out in the room.
            stand = W(length / 2.0, deepest - 0.25)
            toward = W(length / 2.0, deepest)
            out['markers'][wall.name] = (
                stand, (toward[0] - stand[0], toward[1] - stand[1]))
    out['walls'] = _mitred_walls(outlines)
    for obj in scope.objects(scene):
        if obj.get('IS_COUNTERTOP') and obj.type == 'MESH':
            out['tops'].append(world_hull(obj))
        elif (em._is_product(obj) and obj.name not in on_walls
                and not obj.get('IS_CAGE_GROUP')
                and em._wall_of(obj) is None
                and (obj.get('IS_GEONODE_CAGE') or not obj.hide_render)
                and not any(em._is_product(p) and not p.get('IS_CAGE_GROUP')
                            for p in _ancestors(obj))):
            poly = world_hull(obj)
            if len(poly) >= 3:
                cx = sum(p[0] for p in poly) / len(poly)
                cy = sum(p[1] for p in poly) / len(poly)
                appliance = bool(obj.get('IS_APPLIANCE'))
                out['boxes'].append({
                    'poly': poly,
                    'kind': 'APPLIANCE' if appliance else 'LOWER',
                    'fill': em.part_fill(obj),
                    'label': (_label(obj.name)[:12] if appliance
                              else _number(obj)),
                    'text': None if appliance or _number(obj)
                    else _housed(obj),
                    'at': (cx, cy)})
    # Each island's overall size, along its front and down its end.
    from . import island
    for group in island.islands(scene):
        found = island._box(group)
        if found is None:
            continue
        G, x0, x1, y0, y1, _z1 = found

        def I(x, y, G=G):
            p = G @ Vector((x, y, 0.0))
            return (p.x, p.y)
        out['islands'].append(((I(x0, y0), I(x1, y0), I(x0, y0 - 1.0),
                                x1 - x0),
                               (I(x0, y0), I(x0, y1), I(x0 - 1.0, y0),
                                y1 - y0)))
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

    for poly in parts['walls']:
        if len(poly) >= 3:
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
    for at, toward, name in parts['names']:
        (cx, cy), (tx, ty) = P(at), P(toward)
        angle = math.atan2(ty - cy, tx - cx)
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
    for poly in parts['tops']:
        if len(poly) >= 3:
            outline(poly)
    order = {'UPPER': 0, 'APPLIANCE': 1, 'LOWER': 2}
    for box in sorted(parts['boxes'], key=lambda b: order.get(b['kind'], 2)):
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
    for hinge, arc in parts['swings']:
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
            draft.text_centered(out, cx, cy - 2.0, box['label'], 5.0)
            continue
        views.number_tag(out, cx, cy, box['label'])
    def dim(a, b, outward, length, gap):
        pa, pb, po = P(a), P(b), P(outward)
        n = math.hypot(po[0] - pa[0], po[1] - pa[1]) or 1.0
        off = ((po[0] - pa[0]) / n * gap, (po[1] - pa[1]) / n * gap)
        draft.dim_aligned(out, pa, pb, off, em.format_length(scene, length))

    for a, b, outward, length in parts['runs']:
        dim(a, b, outward, length, 14.0)
    for a, b, outward, length in parts['dims']:
        dim(a, b, outward, length, 32.0 if parts['runs'] else 24.0)
    for along, down in parts['islands']:
        dim(*along, 18.0)
        dim(*down, 18.0)
    out.anchors['origin'] = P((0.0, 0.0))       # the room's own zero
    for name, (stand, toward) in parts['markers'].items():
        sx, sy = P(stand)
        out.anchors['marker:' + name] = (sx, sy, toward[0], toward[1])
    out.info = {'k': k, 'scale': label}
    return out


# ---- An island ---------------------------------------------------------------------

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
    _F, Fi, length, _Hw = em._frame(side)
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
            if o.get('IS_COUNTERTOP') and o.type == 'MESH']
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
    deepest = 0.0
    bands = []                  # each cabinet's depth, front to back
    for obj in products:
        poly = footprint(obj)
        if len(poly) < 3:
            continue
        deepest = min(deepest, min(p[1] for p in poly))
        band = (min(p[1] for p in poly), max(p[1] for p in poly))
        if all(abs(band[0] - b[0]) > 0.003 or abs(band[1] - b[1]) > 0.003
               for b in bands):
            bands.append(band)
        appliance = bool(obj.get('IS_APPLIANCE'))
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
    # Its length over the top, its depth down the left.
    draft.dim_h(out, 0.0, length * k, 22.0, em.format_length(scene, length),
                ext_to=0.0)
    if deepest < -0.01:
        # Back to back: each cabinet's depth down the left, the whole
        # depth down the right. One depth: down the left.
        x_all = -22.0
        if len(bands) > 1:
            x_all = length * k + 22.0
            for y0, y1 in bands:
                draft.dim_v(out, y0 * k, y1 * k, -22.0,
                            em.format_length(scene, y1 - y0), ext_to=0.0)
        draft.dim_v(out, deepest * k, 0.0, x_all,
                    em.format_length(scene, -deepest),
                    ext_to=length * k if x_all > 0 else 0.0,
                    side=1 if x_all > 0 else -1)
    out.anchors['wall_start'] = (0.0, 0.0)
    out.info = {'k': k, 'scale': None}
    return out
