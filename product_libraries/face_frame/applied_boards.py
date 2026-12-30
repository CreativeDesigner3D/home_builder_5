"""Beadboard and shiplap faces built from their real pieces.

Solid beadboard is tongue and groove boards on a backer, shiplap is
rabbeted boards with a strip behind each gap on a backer, and MDF
beadboard is one grooved sheet on a backer. Used by the faces that stand
on their own, a loose back and the finished faces of a half wall, and by the
finished ends and back of a cabinet.

A face is worked out in its own space: x across it (left to right as it is
looked at), z up, and y into the stock from the face. The caller's
``place`` turns such a point into the product's space. The backer is the
product's own panel, so it keeps its role and identity; every other piece
is a mesh child of the product, reshaped in place on each rebuild.
"""

import bpy

from ... import hb_utils
from ...units import inch

ROLE = 'APPLIED_BOARD'
# Which face of the product a piece belongs to, and its place in it.
FACE_KEY = 'hb_applied_board_face'
INDEX_KEY = 'hb_applied_board_index'
# What a piece is, its stock and its size (length along the boards).
KIND_KEY = 'hb_board_kind'
STOCK_KEY = 'hb_board_stock'
SIZE_KEYS = ('hb_board_length', 'hb_board_width', 'hb_board_thickness')
BOARD, SHEET, STRIP, BACKER = 'BOARD', 'SHEET', 'STRIP', 'BACKER'

BUILT_UP = ('BEADBOARD', 'SHIPLAP')

BEAD_BOARD_WIDTH = inch(3.25)
BEAD_BOARD_THICKNESS = inch(0.375)
TONGUE = inch(0.1875)
TONGUE_THICKNESS = inch(0.125)
GROOVE_CLEARANCE = inch(0.03125)
MDF_THICKNESS = inch(0.25)

SHIPLAP_THICKNESS = inch(0.5)
SHIPLAP_GAP = inch(0.125)
RABBET_WIDTH = inch(0.625)
RABBET_DEPTH = inch(0.25)
STRIP_WIDTH = inch(1.0)

# Shiplap courses longer than a sheet are pieced, with the seams scattered.
MAX_COURSE = inch(96.0)
MIN_COURSE_PIECE = inch(16.0)
SEAM_STAGGER = inch(6.0)

# A board narrower than this at an edge is left on the one beside it.
MIN_BOARD = inch(0.5)
MIN_BACKER = inch(0.125)
# Shiplap goes on nothing thinner than 1/2" and nothing over 3/4".
SHIPLAP_BACKER = (inch(0.5), inch(0.75))
_EPS = 1e-6


def is_built_up(cond):
    return cond in BUILT_UP


def face_thickness(cond, material='SOLID'):
    """The thickness of the pieces in front of the backer."""
    if cond == 'SHIPLAP':
        return SHIPLAP_THICKNESS
    return MDF_THICKNESS if material == 'MDF' else BEAD_BOARD_THICKNESS


def standard_backer(cond):
    return inch(0.75) if cond == 'SHIPLAP' else inch(0.5)


def backer_limits(cond):
    """(thinnest, thickest) backer a type can be built on; None for no
    upper limit."""
    return SHIPLAP_BACKER if cond == 'SHIPLAP' else (MIN_BACKER, None)


def limit_backer(cond, value):
    low, high = backer_limits(cond)
    value = max(value, low)
    return value if high is None else min(value, high)


def fit_typed(typed, conds):
    """A backer thickness as it should be stored for faces of these types:
    brought within the limits when every one of them is shiplap, as typed
    when beadboard shares it. 0 stays the standard."""
    if typed > _EPS and conds and all(c == 'SHIPLAP' for c in conds):
        return limit_backer('SHIPLAP', typed)
    return typed


def backer_thickness(cond, typed=0.0):
    """The backer: the thickness set on the product, 0 for the standard."""
    return limit_backer(cond, typed) if typed > _EPS else standard_backer(cond)


def total_thickness(cond, material='SOLID', typed_backer=0.0):
    return face_thickness(cond, material) + backer_thickness(cond, typed_backer)


# ---- On a cabinet -----------------------------------------------------------
# A grooved skin straight on the cabinet: v-groove, and MDF beadboard, which
# is not made up as a full back or end.
SKIN_THICKNESS = inch(0.25)


def on_cabinet(cab, cond):
    """True when a cabinet's end or back of this type is built from boards
    on a backer."""
    return is_built_up(cond) and not (
        cond == 'BEADBOARD'
        and getattr(cab, 'beadboard_material', 'SOLID') == 'MDF')


def cabinet_thickness(cab, cond):
    """What a textured end or back adds outside the cabinet."""
    if not on_cabinet(cab, cond):
        return SKIN_THICKNESS
    return total_thickness(
        cond, typed_backer=getattr(cab, 'applied_backer_thickness', 0.0))


# ---- Sections ---------------------------------------------------------------
# Each piece is a closed outline of (u, y) points run along its length: u
# across the boards, y into the stock. Each builder also returns where its
# beads or gaps are.

def _bead_boards(span, wide):
    from ..common import door_builder
    from .types_face_frame import FaceFrameCabinet
    section = door_builder._groove_section('BEAD')
    half = max(du for du, _dv in section)
    deep = max(dv for _du, dv in section)
    # The joint is hidden at the bottom of the bead's right quirk.
    joint_at = half - inch(0.03125)
    joints = FaceFrameCabinet._balanced_courses(span, BEAD_BOARD_WIDTH)
    edges = [0.0] + joints + [span]
    first = joints[0] if joints else (span + BEAD_BOARD_WIDTH) / 2.0
    pitch = BEAD_BOARD_WIDTH if wide else BEAD_BOARD_WIDTH / 2.0
    count = int(span / pitch) + 2
    margin = max(2.0 * half, 0.004)
    beads = []
    for i in range(-count, count + 1):
        c = first - joint_at + i * pitch
        at_joint = any(abs(c + joint_at - j) < _EPS for j in joints)
        if at_joint or (c - half >= margin and c + half <= span - margin):
            beads.append(c)

    th = BEAD_BOARD_THICKNESS
    mid = (deep + th) / 2.0
    t0, t1 = mid - TONGUE_THICKNESS / 2.0, mid + TONGUE_THICKNESS / 2.0
    pieces = []
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        left, right = i > 0, i < len(edges) - 2
        loop = [(a, deep if left else 0.0)]
        for c in beads:
            loop += [(c + du, dv) for du, dv in section
                     if a + _EPS < c + du < b - _EPS]
        loop.append((b, deep if right else 0.0))
        if right:
            loop += [(b, t0), (b + TONGUE, t0), (b + TONGUE, t1), (b, t1)]
        loop += [(b, th), (a, th)]
        if left:
            g = a + TONGUE + GROOVE_CLEARANCE
            loop += [(a, t1), (g, t1), (g, t0), (a, t0)]
        pieces.append((BOARD, loop, b - a, th, '3/8" Solid Wood'))
    return pieces, beads


def _mdf_sheet(span, wide):
    from ..common import door_builder
    from .types_face_frame import beadboard_spacing
    section = door_builder._groove_section('BEAD')
    half = max(du for du, _dv in section)
    pitch = beadboard_spacing('MDF', 'WIDE' if wide else 'STANDARD')
    margin = max(2.0 * half, 0.004)
    count = int(span / pitch) + 1
    loop, beads = [(0.0, 0.0)], []
    for i in range(-count, count + 1):
        c = span / 2.0 + (i + 0.5) * pitch
        if c - half >= margin and c + half <= span - margin:
            loop += [(c + du, dv) for du, dv in section]
            beads.append(c)
    loop += [(span, 0.0), (span, MDF_THICKNESS), (0.0, MDF_THICKNESS)]
    return [(SHEET, loop, span, MDF_THICKNESS, '1/4" MDF')], beads


def _shiplap_edges(span, width, upright):
    """[(low edge, high edge, low edge is ripped, high edge is ripped)].
    Courses start with a whole board at the top, so the ripped one is at
    the floor; upright boards are balanced across the face."""
    pitch = width + SHIPLAP_GAP
    half = SHIPLAP_GAP / 2.0
    if upright:
        from .types_face_frame import FaceFrameCabinet
        gaps = [c - half for c in
                FaceFrameCabinet._balanced_courses(span + SHIPLAP_GAP, pitch)]
    else:
        gaps = []
        c = span - width - half
        while c > 0.0:
            gaps.append(c)
            c -= pitch
        gaps.reverse()
    gaps = [c for c in gaps
            if c - half >= MIN_BOARD and c + half <= span - MIN_BOARD]
    lows = [0.0] + [c + half for c in gaps]
    highs = [c - half for c in gaps] + [span]
    out = []
    for i, (a, b) in enumerate(zip(lows, highs)):
        whole = abs((b - a) - width) < _EPS
        out.append((a, b, i == 0 and not whole,
                    i == len(lows) - 1 and not whole))
    return out


def _shiplap_boards(span, width, upright):
    th = SHIPLAP_THICKNESS
    front = th - RABBET_DEPTH
    edges = _shiplap_edges(span, width, upright)
    pieces, gaps = [], []
    for a, b, ripped_low, ripped_high in edges:
        low = 0.0 if ripped_low else RABBET_WIDTH
        high = 0.0 if ripped_high else RABBET_WIDTH
        if b - a <= low + high + _EPS:
            # Too narrow for anything to be left behind its rabbets.
            loop = [(a, 0.0), (b, 0.0), (b, front), (a, front)]
        else:
            loop = [(a, 0.0), (b, 0.0)]
            loop += ([(b, front), (b - high, front), (b - high, th)]
                     if high else [(b, th)])
            loop += ([(a + low, th), (a + low, front), (a, front)]
                     if low else [(a, th)])
        pieces.append((BOARD, loop, b - a, th, '1/2" Plywood'))
    for (_a, b, *_r), (a, *_r2) in zip(edges, edges[1:]):
        c = (a + b) / 2.0
        gaps.append(c)
        u0 = max(c - STRIP_WIDTH / 2.0, 0.0)
        u1 = min(c + STRIP_WIDTH / 2.0, span)
        pieces.append((STRIP, [(u0, front), (u1, front), (u1, th), (u0, th)],
                       u1 - u0, RABBET_DEPTH, '1/4" Plywood'))
    return pieces, gaps


def section(cond, span, material='SOLID', wide=False,
            shiplap_width=inch(6.0), upright=False):
    """(pieces, marks) of ``span`` across the boards. A piece is (kind,
    outline, width across, thickness, stock); a mark is the middle of a
    bead, or of a shiplap gap."""
    if cond == 'SHIPLAP':
        return _shiplap_boards(span, shiplap_width, upright)
    return (_mdf_sheet if material == 'MDF' else _bead_boards)(span, wide)


# ---- What a product's faces are made of -------------------------------------

def _face(face, cond, material, wide, shiplap_width, upright, backer):
    return {'face': face, 'cond': cond, 'material': material, 'wide': wide,
            'shiplap_width': shiplap_width, 'upright': upright,
            'backer': backer}


def faces_of(root):
    """The beadboard and shiplap faces of ``root``: a cabinet's ends and
    back, a half wall's front and back, a loose back's one ('BACK'). Each
    is what ``section`` takes, with the backer's thickness (0 for a skin
    straight on the cabinet)."""
    from . import half_wall_faces, loose_back
    if half_wall_faces.has_conditions(root):
        return [_face(face, *half_wall_faces.boards_of(root, face))
                for face in half_wall_faces.FACES
                if is_built_up(half_wall_faces.condition(root, face))]
    cab = getattr(root, 'face_frame_cabinet', None)
    if cab is None or root.get('IS_LEG_PRODUCT'):
        return []

    def made(face, cond, backer):
        return _face(face, cond, cab.beadboard_material,
                     cab.beadboard_pattern == 'WIDE',
                     inch(float(cab.shiplap_board_width)),
                     cab.shiplap_direction == 'VERTICAL', backer)

    if loose_back.is_loose_back(root):
        cond = loose_back.condition(root)
        return ([made('BACK', cond, loose_back.backer(root))]
                if is_built_up(cond) else [])
    if not root.get('IS_FACE_FRAME_CABINET_CAGE'):
        return []
    out = []
    for face in ('LEFT', 'RIGHT', 'BACK'):
        cond = getattr(cab, face.lower() + '_finished_end_condition', '')
        if is_built_up(cond):
            out.append(made(face, cond, backer_thickness(
                cond, cab.applied_backer_thickness)
                if on_cabinet(cab, cond) else 0.0))
    return out


def _course_seams(run, courses):
    """[seam positions along the run] for each course: none when a course
    is one board, else scattered, no two in neighboring courses lining up.
    The same size of face always gets the same seams."""
    import math
    import random
    if run <= MAX_COURSE + _EPS:
        return [[] for _ in range(courses)]
    count = max(math.ceil(run / MAX_COURSE - _EPS), 2)
    if count * MAX_COURSE - run < 2.0 * SEAM_STAGGER:
        # Nearly full sheets leave the seams nowhere to go.
        count += 1
    rng = random.Random(round(run / inch(0.0625)))

    def cuts():
        out, at = [], 0.0
        for left in range(count - 1, 0, -1):
            low = max(at + MIN_COURSE_PIECE, run - left * MAX_COURSE)
            high = min(at + MAX_COURSE, run - left * MIN_COURSE_PIECE)
            at = low + (high - low) * rng.random()
            out.append(at)
        return out

    def clear(seams, others):
        return min((abs(a - b) for a in seams for b in others),
                   default=run)

    out = []
    for _i in range(courses):
        near = [s for seams in out[-2:] for s in seams]
        best = None
        for _try in range(40):
            seams = cuts()
            gap = clear(seams, near)
            if best is None or gap > best[0]:
                best = (gap, seams)
            if gap >= SEAM_STAGGER:
                break
        out.append(best[1])
    return out


# ---- Building ---------------------------------------------------------------

def _pieces_of(root, face):
    return {c[INDEX_KEY]: c for c in root.children
            if c.get('hb_part_role') == ROLE and c.get(FACE_KEY) == face}


def _delete(obj):
    mesh = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if mesh is not None and mesh.users == 0:
        bpy.data.meshes.remove(mesh)


def remove(root, face):
    for obj in _pieces_of(root, face).values():
        _delete(obj)


def _cut_corner(bm, inner, outer, top, upright):
    """Take the corner below ``top`` and from ``outer`` in to ``inner`` out
    of one piece, still in its (u, y, along) space."""
    import bmesh
    from mathutils import Vector
    # The axes across the face and up it.
    ax, az = (0, 2) if upright else (2, 0)
    for axis, at in ((ax, inner), (az, top)):
        co, no = Vector((0.0, 0.0, 0.0)), Vector((0.0, 0.0, 0.0))
        co[axis], no[axis] = at, 1.0
        bmesh.ops.bisect_plane(
            bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
            dist=1e-7, plane_co=co, plane_no=no)
    # Open past the outer edge, so the end of the piece goes too.
    lo, hi = (inner, inner + 1e3) if outer > inner else (inner - 1e3, inner)
    gone = []
    for face in bm.faces:
        c = face.calc_center_median()
        if lo < c[ax] < hi and c[az] < top:
            gone.append(face)
    if not gone:
        return
    bmesh.ops.delete(bm, geom=gone, context='FACES')
    # The two cut faces meet in a line that nothing draws yet.
    corner = sorted((v for v in bm.verts
                     if abs(v.co[ax] - inner) < 1e-6
                     and abs(v.co[az] - top) < 1e-6),
                    key=lambda v: v.co.y)
    for a, b in zip(corner[::2], corner[1::2]):
        if bm.edges.get((a, b)) is None:
            bm.edges.new((a, b))
    for axis, at in ((ax, inner), (az, top)):
        edges = [e for e in bm.edges if len(e.link_faces) < 2
                 and all(abs(v.co[axis] - at) < 1e-6 for v in e.verts)]
        if edges:
            bmesh.ops.edgeloop_fill(bm, edges=edges)


def _notched(loop, start, end, upright, notches):
    """(start, end, corner cuts) of a piece on a face with corners cut out
    of its bottom, or None when nothing of it is left. A notch is (inner x,
    outer x, top)."""
    low, high = min(p[0] for p in loop), max(p[0] for p in loop)
    cuts = []
    for inner, outer, top in notches:
        x0, x1 = min(inner, outer), max(inner, outer)
        if upright:
            if start >= top - _EPS or high <= x0 + _EPS or low >= x1 - _EPS:
                continue
            if low >= x0 - _EPS and high <= x1 + _EPS:
                start = top
            else:
                cuts.append((inner, outer, top))
        else:
            if low >= top - _EPS or end <= x0 + _EPS or start >= x1 - _EPS:
                continue
            if high <= top + _EPS:
                if inner > outer:
                    start = max(start, inner)
                else:
                    end = min(end, inner)
            elif start >= x0 - _EPS and end <= x1 + _EPS:
                # All of this length is over the notch: rip it to height.
                cuts.append((end + 1.0 if inner > outer else start - 1.0,
                             outer, top))
            else:
                cuts.append((inner, outer, top))
    if end - start <= _EPS:
        return None
    return start, end, cuts


def _write_mesh(obj, loop, start, end, upright, place, cuts=()):
    import bmesh
    bm = bmesh.new()
    rings = []
    for along in (start, end):
        rings.append([bm.verts.new((u, y, along)) for u, y in loop])
    bm.faces.new(rings[0])
    bm.faces.new(list(reversed(rings[1])))
    n = len(loop)
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((rings[0][i], rings[0][j], rings[1][j], rings[1][i]))
    if cuts:
        # The ends are grooved outlines, which only split cleanly in
        # triangles.
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
    for inner, outer, top in cuts:
        # A cut right on a step of the profile has no face to end in: move
        # it a hair off.
        while any(abs(u - (inner if upright else top)) < 1e-5
                  for u, _y in loop):
            if upright:
                inner += 2e-5
            else:
                top += 2e-5
        _cut_corner(bm, inner, outer, top, upright)
    if cuts:
        bmesh.ops.dissolve_limit(bm, angle_limit=1e-3, verts=bm.verts[:],
                                 edges=bm.edges[:])
    for vert in bm.verts:
        u, y, along = vert.co
        vert.co = place(u, y, along) if upright else place(along, y, u)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    obj.data.clear_geometry()
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def stamp(obj, kind, stock, length, width, thickness):
    """Record what a piece is and its size, for part lists."""
    obj[KIND_KEY] = kind
    obj[STOCK_KEY] = stock
    for key, value in zip(SIZE_KEYS, (length, width, thickness)):
        obj[key] = value


def clear_stamp(obj):
    for key in (KIND_KEY, STOCK_KEY) + SIZE_KEYS:
        if key in obj:
            del obj[key]


def build(root, face, cond, width, height, place, material='SOLID',
          wide=False, shiplap_width=inch(6.0), upright=False, surface=None,
          notches=(), like=None):
    """Make or reshape the pieces in front of the backer. ``place`` maps
    (x, y, z) on the face to the product's space; ``surface`` is the
    material the pieces show, None to leave theirs alone. ``notches`` are
    corners cut out of the bottom of the face, each (inner x, outer x, top).
    ``like`` is a (location, rotation) the pieces are set down at, with
    ``place`` mapping into that space instead of the product's."""
    if width <= _EPS or height <= _EPS:
        remove(root, face)
        return
    if cond != 'SHIPLAP':
        upright = True
    pieces, _marks = section(cond, width if upright else height, material,
                             wide, shiplap_width, upright)
    run = height if upright else width
    names = {BOARD: ("Shiplap Board" if cond == 'SHIPLAP'
                     else "Beadboard Board"),
             SHEET: "MDF Beadboard", STRIP: "Shiplap Strip"}
    seams = [[] for _ in pieces]
    if cond == 'SHIPLAP' and not upright:
        courses = sum(1 for p in pieces if p[0] == BOARD)
        seams[:courses] = _course_seams(run, courses)
    pieces = [piece + span for piece, cuts in zip(pieces, seams)
              for span in zip([0.0] + cuts, cuts + [run])]
    if notches:
        kept = []
        for piece in pieces:
            left = _notched(piece[1], piece[5], piece[6], upright, notches)
            if left is not None:
                kept.append(piece[:5] + left)
        pieces = kept
    else:
        pieces = [piece + ((),) for piece in pieces]
    location, rotation = like or ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    have = _pieces_of(root, face)
    for i, (kind, loop, across, thickness, stock,
            start, end, cuts) in enumerate(pieces):
        obj = have.pop(i, None)
        if obj is None:
            obj = hb_utils.new_object(names[kind],
                                      bpy.data.meshes.new(names[kind]))
            homes = root.users_collection
            (homes[0] if homes else
             bpy.context.scene.collection).objects.link(obj)
            obj.parent = root
            obj['hb_part_role'] = ROLE
            obj[FACE_KEY] = face
            obj[INDEX_KEY] = i
        elif not obj.name.startswith(names[kind]):
            obj.name = names[kind]
        obj['IS_FINISHED'] = kind != STRIP
        obj['MENU_ID'] = root.get('MENU_ID', '')
        stamp(obj, kind, stock, end - start, across, thickness)
        obj.location = location
        obj.rotation_euler = rotation
        _write_mesh(obj, loop, start, end, upright, place, cuts)
        if surface is not None and not obj.get('hb_paint_material'):
            if not obj.data.materials:
                obj.data.materials.append(surface)
            else:
                obj.data.materials[0] = surface
    for obj in have.values():
        _delete(obj)
