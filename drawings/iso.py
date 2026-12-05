"""ISO and ROOM_ISO views: the products seen from above and to one side.

ISO shows one wall and what stands on it, as the Elevation View's own
iso does; ROOM_ISO shows the whole room from the corner that sees the
most of it. The walls are ghosted -- a light outline, never a face -- so
nothing is hidden behind one, and the products are white faces with
their edges inked, each hiding what stands behind it.

With a GPU the view is drawn with a depth buffer and set as a picture;
without one (background mode) it is line work painted far to near.
"""

import math

import bpy
from mathutils import Matrix, Vector

from ..operators import elevation_mode as em
from . import draft, scope, views
from .drawing import Drawing

PITCH = em.ISO_PITCH
YAW = em.ISO_YAW
MARGIN = 0.05               # m kept round what is shown
GHOST = (0.62, 0.62, 0.62)
GHOST_WIDTH = 0.35
EDGE_WIDTH = em.PRINT_EDGE_WIDTH
DETAIL_WIDTH = em.PRINT_DETAIL_WIDTH
RASTER_DPI = 300
RASTER_MAX = 8192


def _camera(F, box, yaw):
    """(camera matrix, (l, r, b, t)) looking at `box` (x0, x1, y0, y1,
    z0, z1 in the frame F) from `yaw` round its front, tipped down."""
    x0, x1, y0, y1, z0, z1 = box[:6]
    centre = Vector(((x0 + x1) / 2.0, (y0 + y1) / 2.0, (z0 + z1) / 2.0))
    R = (Matrix.Rotation(yaw, 4, 'Z')
         @ Matrix.Rotation(math.pi / 2.0 - PITCH, 4, 'X'))
    C = (F @ Matrix.Translation(centre) @ R
         @ Matrix.Translation((0.0, 0.0, em.SIDE_DIST)))
    Ci = C.inverted_safe()
    xs, ys = [], []
    for x in (x0, x1):
        for y in (y0, y1):
            for z in (z0, z1):
                q = Ci @ (F @ Vector((x, y, z)))
                xs.append(q.x)
                ys.append(q.y)
    return C, (min(xs) - MARGIN, max(xs) + MARGIN,
               min(ys) - MARGIN, max(ys) + MARGIN)


class _View:
    def __init__(self, k, ox, oy):
        self.k, self.ox, self.oy = k, ox, oy


def _faces(context, owners, Fi, view, deep):
    if not owners:
        return []
    return em._print_faces(context, [], Fi, view, only=owners, deep=deep,
                           molding=True)


def draw_view(context, C, span, names, width=0.0, height=0.0, ghosts=(),
              k=None, picture=True, near=None):
    """The Drawing of the objects called `names` seen square on by an
    orthographic camera C (a world matrix: it looks down its -Z, +Y up)
    over `span` (l, r, b, t: metres across its view), hidden faces
    hidden, edges inked. `ghosts` (names) are drawn as light outlines
    behind. Fitted to width x height points, or drawn at `k` points to
    the metre when given. With a GPU it is a picture, unless `picture`
    is False; in background mode, or then, line work painted far to
    near. `near` (metres from the camera) cuts the view as a section
    does: whatever is nearer than it is cut away."""
    return _draw(context, C, span, names, ghosts, width, height, k,
                 picture, near)


def _draw(context, C, span, products, walls, width, height, k=None,
          picture=True, near=None):
    """The Drawing of `products` (object names) and the ghosts of
    `walls` seen by camera C, fitted to width x height points."""
    l, r, b, t = span
    if k is None:
        k = min(width / (r - l), height / (t - b))
    w, h = (r - l) * k, (t - b) * k
    view = _View(k, -l * k, -b * k)
    Fi = em._CAMERA_TO_PRINT @ C.inverted_safe()
    out = Drawing(w, h)
    raster = picture and not bpy.app.background
    deep = raster or near is not None      # each corner's depth kept
    front = _faces(context, products, Fi, view, deep)
    back = _faces(context, walls, Fi, view, deep)
    if near is not None:
        front, back = _cut(front, near), _cut(back, near)
    picture = _raster(front, back, w, h) if raster else None
    if picture is not None:
        rgb, pw, ph = picture
        out.image(rgb, pw, ph, 0.0, 0.0, w, h)
    else:
        if deep:        # drawn for the depth buffer: flatten
            front = [(f[0], [q[:2] for q in f[1]], _flat_edges(f[2]))
                     + tuple(f[3:]) for f in front]
            back = [(f[0], [q[:2] for q in f[1]], _flat_edges(f[2]))
                    for f in back]
        out.stroke_color(GHOST)
        out.line_width(GHOST_WIDTH)
        for face in back:
            if face[2]:
                out.lines(list(face[2]))
        out.stroke_color(em.PRINT_EDGE)
        front.sort(key=lambda f: -f[0])            # far first
        em._fill_faces(out, front, em.PAPER, by_part=False)
    out.info = {'k': None, 'scale': None}
    return out


def _clip_poly(poly, near):
    """The part of a polygon (x, y, depth corners) at or beyond near."""
    out = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        if a[2] >= near:
            out.append(a)
        if (a[2] >= near) != (b[2] >= near):
            t = (near - a[2]) / (b[2] - a[2])
            out.append((a[0] + (b[0] - a[0]) * t,
                        a[1] + (b[1] - a[1]) * t, near))
    return out


def _clip_segment(a, b, near):
    if a[2] >= near and b[2] >= near:
        return a, b
    if a[2] < near and b[2] < near:
        return None
    t = (near - a[2]) / (b[2] - a[2])
    c = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, near)
    return (c, b) if a[2] < near else (a, c)


def _cut(faces, near):
    """Faces with what lies nearer than `near` cut away."""
    out = []
    for face in faces:
        poly = face[1]
        if all(q[2] >= near for q in poly):
            out.append(face)
            continue
        kept = _clip_poly(poly, near)
        if len(kept) < 3:
            continue
        edges = face[2]
        n = getattr(edges, 'heavy', len(edges))
        heavy = [s for s in (_clip_segment(a, b, near)
                             for a, b in edges[:n]) if s]
        light = [s for s in (_clip_segment(a, b, near)
                             for a, b in edges[n:]) if s]
        cut = em._Edges(heavy)
        cut.heavy = len(heavy)
        cut += light
        out.append((face[0], kept, cut) + tuple(face[3:]))
    return out


def _flat_edges(edges):
    flat = em._Edges((a[:2], b[:2]) for a, b in edges)
    flat.heavy = getattr(edges, 'heavy', len(edges))
    return flat


def _raster(front, back, w, h):
    """(rgb bytes top row first, px wide, px high) of the products'
    faces drawn with a depth buffer, edges inked, and the walls' edges
    in grey where nothing stands in front of them. None without a GPU."""
    if bpy.app.background or not (front or back) or w < 1 or h < 1:
        return None
    import gpu
    import numpy as np
    from gpu_extras.batch import batch_for_shader
    ss = 2                              # drawn double size, then averaged
    scale = min(RASTER_DPI / 72.0, RASTER_MAX / (ss * max(w, h)))
    tw = max(1, int(math.ceil(w * scale))) * ss
    th = max(1, int(math.ceil(h * scale))) * ss
    depths = [q[2] for face in front + back for q in face[1]]
    d0, d1 = min(depths), max(depths)

    def z(d, lift=0.0):
        return -(d - d0 + 1.0 - lift)

    tris = {}
    heavy, light, ghost = [], [], []
    for face in front:
        poly, edges = face[1], face[2]
        pts = [(q[0], q[1], z(q[2])) for q in poly]
        group = tris.setdefault(em.face_color(face, em.PAPER), [])
        for i in range(1, len(pts) - 1):
            group += [pts[0], pts[i], pts[i + 1]]
        n = getattr(edges, 'heavy', len(edges))
        for i, (a, c) in enumerate(edges):
            seg = [(a[0], a[1], z(a[2], em.PRINT_RASTER_LIFT)),
                   (c[0], c[1], z(c[2], em.PRINT_RASTER_LIFT))]
            (heavy if i < n else light).extend(seg)
    for face in back:
        for a, c in face[2]:
            ghost += [(a[0], a[1], z(a[2], em.PRINT_RASTER_LIFT)),
                      (c[0], c[1], z(c[2], em.PRINT_RASTER_LIFT))]
    off = gpu.types.GPUOffScreen(tw, th)
    try:
        with off.bind():
            fb = gpu.state.active_framebuffer_get()
            fb.clear(color=(1.0, 1.0, 1.0, 1.0), depth=1.0)
            gpu.state.blend_set('NONE')
            gpu.state.depth_mask_set(True)
            gpu.state.depth_test_set('LESS_EQUAL')
            try:
                with gpu.matrix.push_pop(), \
                        gpu.matrix.push_pop_projection():
                    gpu.matrix.load_identity()
                    gpu.matrix.load_projection_matrix(
                        em._ortho(0.0, w, 0.0, h, 0.5, (d1 - d0) + 2.0))
                    flat = gpu.shader.from_builtin('UNIFORM_COLOR')
                    flat.bind()
                    for colour, group in tris.items():
                        flat.uniform_float("color", (*colour, 1.0))
                        batch_for_shader(flat, 'TRIS',
                                         {"pos": group}).draw(flat)
                    line = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
                    for pts, width, colour in (
                            (ghost, GHOST_WIDTH, GHOST),
                            (light, DETAIL_WIDTH, (0.0, 0.0, 0.0)),
                            (heavy, EDGE_WIDTH, (0.0, 0.0, 0.0))):
                        if not pts:
                            continue
                        line.bind()
                        line.uniform_float("viewportSize", (tw, th))
                        line.uniform_float(
                            "lineWidth", max(1.5, width * scale * ss))
                        line.uniform_float("color", (*colour, 1.0))
                        batch_for_shader(line, 'LINES',
                                         {"pos": pts}).draw(line)
            finally:
                gpu.state.depth_test_set('NONE')
                gpu.state.depth_mask_set(False)
            buf = fb.read_color(0, 0, tw, th, 4, 0, 'UBYTE')
    finally:
        off.free()
    buf.dimensions = tw * th * 4
    arr = np.array(buf, dtype=np.uint8)
    arr = arr.reshape(th, tw, 4)[::-1, :, :3].astype(np.float32)
    arr = arr.reshape(th // ss, ss, tw // ss, ss, 3).mean(axis=(1, 3))
    return arr.astype(np.uint8).tobytes(), tw // ss, th // ss


# ---- One wall ------------------------------------------------------------------

def resolve(context, view, width, height):
    wall = views.wall_of(view)
    if wall is None:
        return None
    scene = context.scene
    items = [it for it in views.wall_items(scene, wall, whole=True)
             if it.kind != 'OPENING']
    if not items:
        return None
    F = em._frame(wall)[0]
    box = em._side_box(wall, items)
    yaw = -YAW if box[6] else YAW
    C, span = _camera(F, box, yaw)
    products = em._print_owners(items, scene, molding=True)
    walls = {wall.name} | _neighbours(scene, wall)
    return _draw(context, C, span, products, walls, width, height)


def _neighbours(scene, wall):
    """The walls that meet `wall` at its ends: ghosted round it."""
    F, _Fi, length, _h = em._frame(wall)
    ends = [F @ Vector((0.0, 0.0, 0.0)), F @ Vector((length, 0.0, 0.0))]
    out = set()
    for other in scope.room_walls(scene):
        if other == wall:
            continue
        Fo, _Fio, lo, _ho = em._frame(other)
        for p in (Fo @ Vector((0.0, 0.0, 0.0)),
                  Fo @ Vector((lo, 0.0, 0.0))):
            if any((p - e).length < 0.5 for e in ends):
                out.add(other.name)
    return out


# ---- The whole room ----------------------------------------------------------------

def _room_products(scene):
    names, objs = set(), []
    for wall in scope.room_walls(scene):
        items = [it for it in views.wall_items(scene, wall)
                 if it.kind != 'OPENING']
        names |= em._print_owners(items, scene, molding=True)
        objs += [it.obj for it in items]
    on_walls = {o.name for o in objs}
    for obj in scope.objects(scene):
        if (em._is_product(obj) and obj.name not in on_walls
                and em._wall_of(obj) is None and not obj.hide_render
                and obj.parent is None):
            objs.append(obj)
            names |= {obj.name} | {c.name for c in obj.children_recursive}
    from . import island            # island groups hold their products
    for group in island.islands(scene):
        for obj in island._products(group):
            if obj.name not in names:
                objs.append(obj)
                names |= {obj.name} | {c.name for c in obj.children_recursive}
    return names, objs


def _room_sides(scene, walls, centre):
    """{wall name: (unit vector to its room side, length)}. A run of
    wall is drawn one way round, so the room side is settled once per
    run, by the walls that face the room's centre: a return in a jog
    faces past the centre and would be turned the wrong way alone."""
    chains, placed = [], set()
    try:
        from ..operators import walls as wall_ops
        for chain in wall_ops.find_wall_chains(scene):
            chain = [w for w in chain if w in walls and w.name not in placed]
            placed |= {w.name for w in chain}
            if chain:
                chains.append(chain)
    except Exception:
        chains, placed = [], set()
    chains += [[w] for w in walls if w.name not in placed]
    sides = {}
    for chain in chains:
        vote, frames = 0.0, []
        for wall in chain:
            Fw, _Fi, length, _h = em._frame(wall)
            inward = -Fw.col[1].xyz.normalized()
            mid = Fw @ Vector((length / 2.0, 0.0, 0.0))
            vote += inward.dot((centre - mid.to_3d()).normalized()) * length
            frames.append((wall, inward, length))
        sign = -1.0 if vote < 0.0 else 1.0      # run drawn the other way
        for wall, inward, length in frames:
            sides[wall.name] = (inward * sign, length)
    return sides


def resolve_room(context, view, width, height):
    scene = context.scene
    names, objs = _room_products(scene)
    if not objs:
        return None
    walls = scope.room_walls(scene)
    pts = []
    for obj in objs + walls:
        pts += [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    box = (min(p.x for p in pts), max(p.x for p in pts),
           min(p.y for p in pts), max(p.y for p in pts),
           min(p.z for p in pts), max(p.z for p in pts))
    F = Matrix.Identity(4)
    centre = Vector(((box[0] + box[1]) / 2.0, (box[2] + box[3]) / 2.0,
                     0.0))

    sides = _room_sides(scene, walls, centre)

    def seen(wall, C):
        """How much of the wall's room side faces the camera."""
        inward, length = sides[wall.name]
        return inward.dot(C.col[2].xyz.normalized()), length

    best = None
    for yaw in (YAW, -YAW, math.pi - YAW, math.pi + YAW):
        if view.get('yaw') is not None and abs(yaw - view['yaw']) > 1e-3:
            continue
        C, span = _camera(F, box, yaw)
        score = 0.0
        for wall in walls:
            facing, length = seen(wall, C)
            if facing > 0.0 and any(
                    it.kind != 'OPENING'
                    for it in views.wall_items(scene, wall)):
                score += facing * length
        if best is None or score > best[0] + 1e-6:
            best = (score, yaw, C, span)
    _score, yaw, C, span = best
    back = {w.name for w in walls if seen(w, C)[0] > 0.0}
    drawing = _draw(context, C, span, names, back, width, height)
    drawing.info['yaw'] = yaw
    return drawing


def register():
    views.register_view_kind('ISO', resolve)
    views.register_view_kind('ROOM_ISO', resolve_room)
