"""Joints between slab countertops set over base cabinets.

Where one slab's end runs into the front edge of another, or two meet
end to end, the two are one counter: the end is cut to the joint, its
side splash and banding go, and drawbolt pockets are let into the
underside of both. All of it is worked out from where the slabs stand
and kept apart from their own sizes, so a slab moved off its neighbor
gets its end back.

Slabs over a closet are left alone; only ones placed with the countertop
Options (PROP_SLAB_SEEDED) join.
"""
import contextlib
import math

import bmesh
import bpy
from mathutils import Matrix, Vector

from ...units import inch

# Per end, '_left' / '_right': how much of the end the joint cuts off
# (a little less than nothing where it reaches under a banded edge), and
# whether the end is in a joint at all.
PROP_TRIM = 'hb_slab_trim_'
PROP_JOINED = 'hb_slab_joined_'
# How much of the end reaches under the banding of the edge it butts: the
# top's only, its backsplash stops at the edge.
PROP_REACH = 'hb_slab_reach_'
# At an inside corner the end splash of the top running into it and the
# backsplash of the one butting its front are made as one: how far the
# butting top's backsplash runs on past that end, and on the other top that
# its end splash is part of that piece.
PROP_SPLASH_RUN = 'hb_slab_splash_run_'
PROP_SPLASH_GIVEN = 'hb_slab_splash_given_'
# What the pockets were last cut with, flat (x, y, angle).
PROP_POCKETS = 'hb_slab_pockets'
POCKET_FLAG = 'IS_SLAB_BOLT_CUTTER'
_POCKET_MOD = 'Drawbolt Pockets'

_TOUCH = inch(0.125)
# How far a butting end may stick out past the end of the front edge it
# meets and still land on it.
_LAND = inch(1.0)
_MIN_LEFT = inch(1.0)
_SIDES = ('left', 'right')

_held = 0


def _types():
    from . import types_closets
    return types_closets


def _common():
    from ..common import countertop_common
    return countertop_common


def trims(obj):
    """(left, right) a slab's ends are cut by the joints they are in."""
    return tuple(float(obj.get(PROP_TRIM + s, 0.0)) for s in _SIDES)


def reaches(obj):
    return tuple(float(obj.get(PROP_REACH + s, 0.0)) for s in _SIDES)


def splash_runs(obj):
    """(left, right) how far a slab's backsplash runs on past its ends,
    over the top round the corner."""
    return tuple(float(obj.get(PROP_SPLASH_RUN + s, 0.0)) for s in _SIDES)


def splashes_given(obj):
    """(left, right) whether a slab's end splash is part of the next
    top's backsplash."""
    return tuple(bool(obj.get(PROP_SPLASH_GIVEN + s)) for s in _SIDES)


def is_joined(obj, side):
    return bool(obj.get(PROP_JOINED + side))


def _set_end(obj, side, joint):
    if joint is None:
        for key in (PROP_TRIM + side, PROP_JOINED + side, PROP_REACH + side):
            if key in obj:
                del obj[key]
    else:
        obj[PROP_TRIM + side], obj[PROP_REACH + side] = joint
        obj[PROP_JOINED + side] = 1


@contextlib.contextmanager
def held(scene=None):
    """Leave the joints as they are while slabs are dragged about, and
    work them out once at the end."""
    hold()
    try:
        yield
    finally:
        release(scene)


def hold():
    global _held
    _held += 1


def release(scene=None, resync=True):
    global _held
    _held = max(0, _held - 1)
    if not _held and resync:
        sync(scene)


def settle(obj):
    """Make a slab's own size what its joints cut it to, so an edit
    measured off the part as it stands starts from there."""
    types = _types()
    if not types.is_slab_countertop(obj) or not any(trims(obj)):
        return
    sp = obj.hb_closet_slab
    for side, trim in zip(_SIDES, trims(obj)):
        overhang = getattr(sp, 'overhang_' + side)
        keep = max(overhang - trim, 0.0)
        sp['overhang_' + side] = keep
        sp['width'] = sp.width - (trim - (overhang - keep))
        if side == 'left':
            obj[types.PROP_SLAB_LEFT_SHIFT] = keep
        if PROP_TRIM + side in obj:
            obj[PROP_TRIM + side] = 0.0


class _Top:
    """A slab as it would stand with no joints: its frame (back left
    corner of the underside), and its length, depth and thickness."""

    def __init__(self, obj):
        from ... import hb_types
        sp = obj.hb_closet_slab
        part = hb_types.GeoNodeCutpart(obj)
        self.obj = obj
        left, _right = trims(obj)
        # Finished ends overlapping each other only lose overhang.
        self.overhang = {'left': sp.overhang_left, 'right': sp.overhang_right}
        self.length = sp.width + sp.overhang_left + sp.overhang_right
        self.depth = part.get_input('Width')
        self.thickness = part.get_input('Thickness')
        self.frame = (_common().world_matrix(obj).normalized()
                      @ Matrix.Translation((-left, 0.0, 0.0)))
        self.inverse = self.frame.inverted()

    def end_x(self, side):
        return 0.0 if side == 'left' else self.length


def _tops(scene):
    types = _types()
    return [_Top(o) for o in sorted(scene.objects, key=lambda o: o.name)
            if types.is_slab_countertop(o) and o.get(types.PROP_SLAB_SEEDED)
            and not o.get('hb_preview')]


def _level(a, b, to_b):
    """Whether two tops lie flush, top and bottom."""
    z = to_b.translation.z
    return (to_b.col[2].z > 0.999 and abs(z) <= _TOUCH
            and abs(z + a.thickness - b.thickness) <= _TOUCH)


def _butt(a, side, b, to_b):
    """How much of a's end runs past b's front edge, or None when that
    end doesn't land on it."""
    way = to_b.to_3x3() @ Vector((-1.0 if side == 'left' else 1.0, 0.0, 0.0))
    if way.y < 0.9999:
        return None
    back = to_b @ Vector((a.end_x(side), 0.0, 0.0))
    front = to_b @ Vector((a.end_x(side), -a.depth, 0.0))
    if (min(back.x, front.x) < -_LAND
            or max(back.x, front.x) > b.length + _LAND):
        return None
    over = back.y + b.depth
    if not -_TOUCH <= over <= b.depth + _TOUCH:
        return None
    return over if a.length - over >= _MIN_LEFT else None


def _in_line(a, b, to_b):
    """How far a's right end runs past b's left end, or None when they
    don't meet. Only what they overhang may overlap."""
    if to_b.col[0].x < 0.9999 or abs(to_b.translation.y) > _TOUCH:
        return None
    over = (to_b @ Vector((a.length, 0.0, 0.0))).x
    most = a.overhang['right'] + b.overhang['left']
    return over if -_TOUCH <= over <= most + _TOUCH else None


def _find(tops):
    """(ends, joints): {(name, side): trim} for every end in a joint, and
    the joints as (kind, a, side, b)."""
    ends, joints, butts = {}, [], []
    for a in tops:
        for b in tops:
            if a is b:
                continue
            to_b = b.inverse @ a.frame
            if not _level(a, b, to_b):
                continue
            over = _in_line(a, b, to_b)
            if over is not None:
                from_a = min(max(over, 0.0), a.overhang['right'])
                ends.setdefault((a.obj.name, 'right'), from_a)
                # A hair's gap is closed, a hair's overlap cut.
                ends.setdefault((b.obj.name, 'left'), over - from_a)
                joints.append(('LINE', a, 'right', b))
                continue
            for side in _SIDES:
                over = _butt(a, side, b, to_b)
                if over is not None:
                    butts.append((a, side, b, over))
    # Where each could butt the other, the longer one runs through.
    through = set()
    for a, side, b, over in sorted(
            butts, key=lambda t: (-t[2].length, t[2].obj.name)):
        key = (a.obj.name, side)
        if key in ends or (b.obj.name, a.obj.name) in through:
            continue
        through.add((a.obj.name, b.obj.name))
        # The end is cut over to reach under the other's banding.
        ends[key] = over - _reach(b)
        joints.append(('BUTT', a, side, b))
    return ends, joints


def _reach(top):
    """How far a butting end is cut over to reach under the banding of
    this top's front edge; nothing under one left raw or self edged."""
    from ..frameless.operators.ops_countertop import BANDED_BUTT_EXTRA
    from . import slab_buildup
    raw = (top.obj.hb_closet_slab.edge_front == 'OFF'
           or slab_buildup.is_self_edge(top.obj))
    return 0.0 if raw else BANDED_BUTT_EXTRA


def _wears(obj):
    from ... import hb_types
    try:
        return hb_types.GeoNodeCutpart(obj).get_input('Top Surface')
    except Exception:
        return None


def _merged_splashes(ends, joints):
    """({(name, side): run}, {(name, side)}): each backsplash that takes
    in the end splash of the top its slab butts, and those end splashes.
    Only where both stand on the same wall at one height in one laminate,
    and come out no longer than the countertop Options' Max Length."""
    from ... import hb_project
    types = _types()
    most = float(hb_project.get_main_scene().hb_frameless
                 .countertop_max_length)
    runs, given = {}, set()
    for kind, a, side, b in joints:
        if kind != 'BUTT':
            continue
        sa, sb = a.obj.hb_closet_slab, b.obj.hb_closet_slab
        if (not sa.include_backsplash or not sb.include_backsplash
                or abs(sa.backsplash_height - sb.backsplash_height) > 1e-5
                or sa.backsplash_height <= 0.0
                or _wears(a.obj) != _wears(b.obj)):
            continue
        # The end of b that a's back comes to, and its splash's wall face.
        to_b = b.inverse @ a.frame
        x = (to_b @ Vector((a.end_x(side), 0.0, 0.0))).x
        end = 'left' if x < b.length / 2.0 else 'right'
        if ((b.obj.name, end) in ends
                or getattr(sb, end + '_finished_end')):
            continue
        scribe = float(b.obj.get(types.PROP_SLAB_SCRIBE + end, 0.0))
        face = scribe if end == 'left' else b.length - scribe
        if abs(x - face) > inch(1.0 / 16.0):
            continue
        long = a.length
        for s in _SIDES:
            key = (a.obj.name, s)
            if key in ends:
                # Cut to the joint, less what reaches under a banding.
                long -= ends[key] + (_reach(b) if s == side else next(
                    (_reach(t) for k, o, os, t in joints if k == 'BUTT'
                     and o is a and os == s), 0.0))
            elif not getattr(sa, s + '_finished_end'):
                long -= float(a.obj.get(types.PROP_SLAB_SCRIBE + s, 0.0))
            long += runs.get(key, 0.0)
        if most > 0.0 and long + b.depth > most + 1e-6:
            continue
        runs[(a.obj.name, side)] = b.depth
        given.add((b.obj.name, end))
    return runs, given


def _set_splash(obj, side, run, given):
    """Note how a slab's splashes are made up at one end. True when that
    changed."""
    was = float(obj.get(PROP_SPLASH_RUN + side, 0.0))
    had = bool(obj.get(PROP_SPLASH_GIVEN + side))
    if abs(was - run) <= 1e-6 and had == given:
        return False
    for key, value in ((PROP_SPLASH_RUN + side, run),
                       (PROP_SPLASH_GIVEN + side, int(given))):
        if value:
            obj[key] = value
        elif key in obj:
            del obj[key]
    return True


def _pockets(tops, ends, joints):
    """{name: [(x, y, angle)]} of the drawbolt pockets in each slab's
    underside, in its own space as it stands cut."""
    offsets = _common().drawbolt_offsets
    out = {t.obj.name: [] for t in tops}

    def add(top, x, y, angle):
        left = ends.get((top.obj.name, 'left'), 0.0)
        out[top.obj.name].append((x - left, y, angle))

    for kind, a, side, b in joints:
        if not (a.obj.hb_closet_slab.draw_bolts
                and b.obj.hb_closet_slab.draw_bolts):
            continue
        if kind == 'LINE':
            depth = min(a.depth, b.depth)
            xa = a.length - ends[(a.obj.name, 'right')]
            xb = ends[(b.obj.name, 'left')]
            # Both backs are in line, so the shallower one sets the row.
            for off in offsets(depth):
                add(a, xa, off - depth, 0.0)
                add(b, xb, off - depth, 0.0)
            continue
        cut = ends[(a.obj.name, side)] + _reach(b)
        x = cut if side == 'left' else a.length - cut
        to_b = b.inverse @ a.frame
        for off in offsets(a.depth):
            y = off - a.depth
            add(a, x, y, 0.0)
            add(b, (to_b @ Vector((x, y, 0.0))).x, -b.depth, math.pi / 2.0)
    return out


def set_cutter(obj, flag, mod_name, key_prop, key, build):
    """Cut into a slab with a live boolean, so its size and cut list stay
    the whole board's. ``key`` is the numbers the cut is made from, so an
    unchanged one is left alone, and None takes the cut off; ``build``
    fills a bmesh with the body to take out."""
    cutter = next((c for c in obj.children if c.get(flag)), None)
    mod = obj.modifiers.get(mod_name)
    if not key:
        if mod is not None:
            obj.modifiers.remove(mod)
        if cutter is not None:
            mesh = cutter.data
            bpy.data.objects.remove(cutter, do_unlink=True)
            if not mesh.users:
                bpy.data.meshes.remove(mesh)
        if key_prop in obj:
            del obj[key_prop]
        return
    flat = [round(float(v), 5) for v in key]
    have = list(obj.get(key_prop) or [])
    if (cutter is not None and mod is not None and mod.object is cutter
            and len(have) == len(flat)
            and all(abs(p - q) < 1e-5 for p, q in zip(have, flat))):
        return
    if cutter is None:
        from ... import hb_utils
        from ..common import appliance_geo
        cutter = hb_utils.new_object(mod_name, bpy.data.meshes.new(mod_name))
        cutter.parent = obj
        cutter[flag] = True
        cutter.display_type = 'WIRE'
        cutter.hide_viewport = True
        cutter.hide_render = True
        appliance_geo._link_like_cage(cutter, obj)
    elif cutter.data.users > 1:
        # A duplicated slab shares its cutter's mesh with the original.
        cutter.data = cutter.data.copy()
    bm = bmesh.new()
    build(bm)
    bm.to_mesh(cutter.data)
    bm.free()
    cutter.data.update()
    if mod is None:
        mod = obj.modifiers.new(mod_name, 'BOOLEAN')
        mod.operation = 'DIFFERENCE'
        mod.solver = 'EXACT'
    mod.object = cutter
    obj[key_prop] = flat


def _cut(top, pockets):
    """Let the drawbolt pockets into a slab."""
    common = _common()
    depth = min(common.BOLT_DEPTH, top.thickness * 0.75)

    def build(bm):
        for pocket in pockets:
            common._add_slab(bm, common._pocket_outline(*pocket),
                             -inch(0.25), depth)

    key = ([v for p in pockets for v in p] + [top.thickness]
           if pockets else None)
    cutter = next((c for c in top.obj.children if c.get(POCKET_FLAG)), None)
    if (cutter is not None and PROP_POCKETS in top.obj
            and len(cutter.data.vertices)
            != 4 * len(common.BOLT_POCKET_HALF) * len(pockets)):
        # Cut to another pocket shape by an earlier version: cut it again.
        del top.obj[PROP_POCKETS]
    set_cutter(top.obj, POCKET_FLAG, _POCKET_MOD, PROP_POCKETS, key, build)


def joined_to(obj, scene=None):
    """A slab and every other one its joints tie it to."""
    found, todo = [obj], [obj.name]
    scene = scene or bpy.context.scene
    _ends, joints = _find(_tops(scene))
    while todo:
        name = todo.pop()
        for _kind, a, _side, b in joints:
            pair = (a.obj, b.obj)
            if name in (pair[0].name, pair[1].name):
                for other in pair:
                    if other not in found:
                        found.append(other)
                        todo.append(other.name)
    return found


def opening_spans(obj, scene=None):
    """The (x0, x1) reach of each sink and cooktop opening along a slab,
    measured from its left end as it stands."""
    from ... import hb_types
    from ..common import appliance_geo
    scene = scene or bpy.context.scene
    part = hb_types.GeoNodeCutpart(obj)
    run, deep, thk = (part.get_input(n)
                      for n in ('Length', 'Width', 'Thickness'))
    world = _common().world_matrix
    to_slab = world(obj).inverted()
    out = []
    for sink in appliance_geo._counter_appliances(scene):
        to_top = to_slab @ world(sink)
        for x0, x1, y0, y1, z0, z1 in appliance_geo.sink_cutout_boxes(sink):
            pts = [to_top @ Vector((x, y, z))
                   for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
            lo = [min(p[i] for p in pts) for i in range(3)]
            hi = [max(p[i] for p in pts) for i in range(3)]
            if (lo[0] < run and hi[0] > 0.0 and lo[1] < 0.0 and hi[1] > -deep
                    and lo[2] < thk and hi[2] > 0.0):
                out.append((lo[0], hi[0]))
    return out


def butt_spans(obj, scene=None):
    """The (x0, x1) reach along a slab of each other one butting its
    front edge, measured from its left end as it stands."""
    tops = _tops(scene or bpy.context.scene)
    _ends, joints = _find(tops)
    left = trims(obj)[0]
    out = []
    for kind, a, side, b in joints:
        if kind != 'BUTT' or b.obj != obj:
            continue
        to_b = b.inverse @ a.frame
        xs = [(to_b @ Vector((a.end_x(side), y, 0.0))).x - left
              for y in (0.0, -a.depth)]
        out.append((min(xs), max(xs)))
    return out


def blocked_at(obj, x, scene=None):
    """Why a field joint can't stand ``x`` from a slab's left end, or ''."""
    if any(x0 < x < x1 for x0, x1 in opening_spans(obj, scene)):
        return "The joint would run through a sink or cooktop opening"
    if any(x0 - _TOUCH < x < x1 + _TOUCH
           for x0, x1 in butt_spans(obj, scene)):
        return "Another countertop joins the front edge there"
    return ""


def joint_range(obj):
    """The least and most a field joint can stand from the left end of a
    slab as it stands: over what it covers, not in an overhang."""
    sp = obj.hb_closet_slab
    start = sp.overhang_left - trims(obj)[0]
    return start + _MIN_LEFT, start + sp.width - _MIN_LEFT


# Settings that belong to one end of a slab.
_END_SETTINGS = ('overhang_{0}', '{0}_finished_end', 'edge_{0}',
                 'edge_splash_{0}')


def split(obj, x, scene=None):
    """Cut a slab in two at a field joint ``x`` from its left end as it
    stands. Each piece is a countertop of its own, joined end to end like
    any other two; the slab keeps the left one. Returns the right one, or
    None when there is no room for a joint there."""
    from . import slab_buildup, slab_corners
    from ..frameless.countertop_products import PROP_FROM_DRAWN
    types = _types()
    low, high = joint_range(obj)
    if not low - 1e-6 <= x <= high + 1e-6:
        return None
    sp = obj.hb_closet_slab
    covered = x - (sp.overhang_left - trims(obj)[0])
    frame = (_common().world_matrix(obj).normalized()
             @ Matrix.Translation((x, 0.0, 0.0)))
    other = types.add_slab_countertop(obj.name.split('.')[0])
    osp = other.hb_closet_slab
    # Written past the update callbacks; both are laid out below.
    for prop in sp.bl_rna.properties:
        key = prop.identifier
        if key not in ('rna_type', 'name') and key in sp:
            osp[key] = sp[key]
    osp['width'] = sp.width - covered
    sp['width'] = covered
    for piece, side in ((osp, 'left'), (sp, 'right')):
        for setting in _END_SETTINGS:
            key = setting.format(side)
            if key in piece:
                del piece[key]
    for key in (types.PROP_SLAB_THICKNESS, types.PROP_SLAB_SIDE_OVERHANG,
                types.PROP_SLAB_SEEDED, types.PROP_SLAB_MATERIAL,
                slab_buildup.PROP_BUILDUP, slab_corners.PROP_RADIUS,
                PROP_FROM_DRAWN):
        if key in obj:
            other[key] = obj[key]
    # What was worked out or noted for the right end goes with it.
    for prefix in (PROP_TRIM, PROP_JOINED, PROP_REACH,
                   PROP_SPLASH_RUN, PROP_SPLASH_GIVEN,
                   types.PROP_SLAB_RANGE_END, types.PROP_SLAB_WALL_END,
                   types.PROP_SLAB_SCRIBE, slab_corners.PROP_SQUARE):
        key = prefix + 'right'
        if key in obj:
            other[key] = obj[key]
            del obj[key]

    if obj.parent is not None:
        other.parent = obj.parent
        other.matrix_parent_inverse = obj.matrix_parent_inverse.copy()
    other.matrix_world = frame
    other[types.PROP_SLAB_LEFT_SHIFT] = 0.0
    bpy.context.view_layer.update()
    types.layout_slab_countertop(obj)
    types.layout_slab_countertop(other)
    bpy.context.view_layer.update()
    sync(scene)
    return other


def sync(scene=None):
    """Work out the joints of a room's slabs and lay out again each one
    whose ends they change."""
    if _held:
        return
    scene = scene or bpy.context.scene
    tops = _tops(scene)
    if not tops:
        return
    ends, joints = _find(tops)
    pockets = _pockets(tops, ends, joints)
    reach_of = {(a.obj.name, side): _reach(b)
                for kind, a, side, b in joints if kind == 'BUTT'}
    splash_run, splash_given = _merged_splashes(ends, joints)
    types = _types()
    for top in tops:
        obj = top.obj
        changed = False
        for side, was in zip(_SIDES, trims(obj)):
            trim = ends.get((obj.name, side))
            reach = reach_of.get((obj.name, side), 0.0)
            if (is_joined(obj, side) != (trim is not None)
                    or abs((trim or 0.0) - was) > 1e-6
                    or abs(reach - obj.get(PROP_REACH + side, 0.0)) > 1e-6):
                _set_end(obj, side, None if trim is None else (trim, reach))
                changed = True
            key = (obj.name, side)
            if _set_splash(obj, side, splash_run.get(key, 0.0),
                           key in splash_given):
                changed = True
        if changed:
            types.layout_slab_countertop(obj)
    for top in tops:
        _cut(top, pockets[top.obj.name])
