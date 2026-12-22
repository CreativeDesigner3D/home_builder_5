"""Built-up construction for slab countertops set over base cabinets.

A built-up top is a 3/4" deck on strips under its front, middle, back and
finished ends, laminated after. The part stays one board at the overall
thickness, so its size, joints and cut list read as they always have; the
underside is opened up between the strips, and what it is built from is
kept on it (PROP_BUILDUP). Strip sizes are the countertop Options', taken
when the top becomes built-up.
"""
import bpy

from ...units import inch

PROP_BUILDUP = 'hb_slab_buildup'
PROP_CUT = 'hb_slab_buildup_cut'
RECESS_FLAG = 'IS_SLAB_BUILDUP_CUTTER'
_RECESS_MOD = 'Build-Up'
_SIZES = ('front', 'middle', 'back', 'clearance')
# The recess runs out past an edge it is open to, and below the top.
_OUT = inch(0.25)
# Strips that meet are modelled a hair apart; that isn't an opening.
_HAIR = 2e-4


def _types():
    from . import types_closets
    return types_closets


def _options():
    from ... import hb_project
    return hb_project.get_main_scene().hb_frameless


def _take_sizes(obj):
    props = _options()
    obj[PROP_BUILDUP] = {
        'front': props.countertop_buildup_front,
        'middle': props.countertop_buildup_middle,
        'back': props.countertop_buildup_back,
        'clearance': props.countertop_buildup_back_gap}


def seed(obj):
    """Build a slab the way the countertop Options build theirs. A
    Standard room's slab is a plain board."""
    props = _options()
    sp = obj.hb_closet_slab
    built = props.countertop_construction == 'BUILT_UP'
    sp['construction'] = int(built)
    sp['laminate_edge'] = int(
        not built or props.countertop_laminate_edge != 'SELF')
    release(obj)
    if built:
        _take_sizes(obj)


def release(obj):
    """Forget the strip sizes, so the next build-up takes the Options'."""
    if PROP_BUILDUP in obj:
        del obj[PROP_BUILDUP]


def change(obj):
    """A slab's construction or edge was picked: it takes the thickness
    that construction comes in, and so does every slab joined to it, so
    one counter stays one build."""
    from . import slab_joints
    from ..frameless import props_hb_frameless
    types = _types()
    if not obj.get(types.PROP_SLAB_SEEDED):
        return
    sp = obj.hb_closet_slab
    props = _options()
    thickness = (props.countertop_thickness
                 if props.countertop_construction == sp.construction
                 else props_hb_frameless.COUNTERTOP_CONSTRUCTION_THICKNESS[
                     sp.construction])
    built = sp.construction == 'BUILT_UP'
    # Found before any of them changes thickness and stops lining up.
    for top in slab_joints.joined_to(obj):
        tsp = top.hb_closet_slab
        switched = top is obj or tsp.construction != sp.construction
        tsp['construction'] = int(built)
        tsp['laminate_edge'] = int(sp.laminate_edge != 'SELF')
        if switched and built != (PROP_BUILDUP in top):
            top[types.PROP_SLAB_THICKNESS] = thickness
            if built:
                _take_sizes(top)
            else:
                release(top)
        types.layout_slab_countertop(top)


def size_of(obj, name):
    """One of a slab's own build-up sizes (_SIZES); a slab that isn't
    built up reads the Options' it would take."""
    sizes = obj.get(PROP_BUILDUP)
    if sizes is not None and name in sizes:
        return float(sizes[name])
    props = _options()
    return float(getattr(props, 'countertop_buildup_' + (
        'back_gap' if name == 'clearance' else name)))


def set_size(obj, name, value):
    """Give a built-up slab a strip size of its own, and every slab
    joined to it, so the strips run on through the joints."""
    from . import slab_joints
    if PROP_BUILDUP not in obj or abs(size_of(obj, name) - value) < 1e-7:
        return
    for top in slab_joints.joined_to(obj):
        if PROP_BUILDUP in top:
            top[PROP_BUILDUP][name] = float(value)
            sync(top)


def set_thickness(obj, value):
    """Give a slab a thickness of its own, and every slab joined to
    it."""
    from . import slab_joints
    types = _types()
    if abs(float(obj.get(types.PROP_SLAB_THICKNESS, 0.0)) - value) < 1e-7:
        return
    # Found before any of them changes and stops lining up.
    for top in slab_joints.joined_to(obj):
        top[types.PROP_SLAB_THICKNESS] = float(value)
        types.layout_slab_countertop(top)


def is_self_edge(obj):
    sp = obj.hb_closet_slab
    return sp.construction == 'BUILT_UP' and sp.laminate_edge == 'SELF'


def _strips(obj, run, deep):
    """(x0, x1, y0, y1) of each strip, in the slab's own space."""
    from . import slab_joints
    from ..common import countertop_common
    sizes = obj[PROP_BUILDUP]
    clear = float(sizes['clearance'])
    on_wall = obj.parent is not None and obj.parent.get('IS_WALL_BP')

    def end(side):
        # A joint takes a strip across under it like a finished end, for
        # the draw bolts to land in.
        if (slab_joints.is_joined(obj, side)
                or obj.get('hb_ctop_%s_finished' % side)):
            return -1.0
        return clear + float(obj.get(_types().PROP_SLAB_SCRIBE + side, 0.0))

    spec = {'front': sizes['front'], 'middle': sizes['middle'],
            'back': sizes['back'], 'back_gap': clear if on_wall else 0.0,
            'back_finished': not on_wall,
            'left': end('left'), 'right': end('right')}
    return [box[1:] for box in countertop_common.buildup_boxes(
        (0.0, run, -deep, 0.0), spec)]


def _recess(strips, run, deep):
    """Corner lists of the grid cells the strips leave open, as
    (xs, ys, open cells)."""
    xs = sorted({0.0, run} | {min(max(v, 0.0), run)
                              for s in strips for v in s[:2]})
    ys = sorted({-deep, 0.0} | {min(max(v, -deep), 0.0)
                                for s in strips for v in s[2:]})
    nx, ny = len(xs) - 1, len(ys) - 1

    def is_open(i, j):
        # Past an edge, as open as the cell inside it.
        i, j = min(max(i, 0), nx - 1), min(max(j, 0), ny - 1)
        if xs[i + 1] - xs[i] < _HAIR or ys[j + 1] - ys[j] < _HAIR:
            return False
        x, y = (xs[i] + xs[i + 1]) / 2.0, (ys[j] + ys[j + 1]) / 2.0
        return not any(x0 < x < x1 and y0 < y < y1
                       for x0, x1, y0, y1 in strips)

    cells = {(i + 1, j + 1) for i in range(-1, nx + 1)
             for j in range(-1, ny + 1) if is_open(i, j)}
    return ([xs[0] - _OUT] + xs + [xs[-1] + _OUT],
            [ys[0] - _OUT] + ys + [ys[-1] + _OUT], cells)


def _add_recess(bm, xs, ys, cells, z0, z1):
    """One closed body over the open cells: no faces between two."""
    verts = {}

    def vert(i, j, top):
        key = (i, j, top)
        if key not in verts:
            verts[key] = bm.verts.new((xs[i], ys[j], z1 if top else z0))
        return verts[key]

    for i, j in cells:
        ring = ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1))
        bm.faces.new([vert(*p, False) for p in reversed(ring)])
        bm.faces.new([vert(*p, True) for p in ring])
        beside = ((i, j - 1), (i + 1, j), (i, j + 1), (i - 1, j))
        for k, other in enumerate(beside):
            if other not in cells:
                p, q = ring[k], ring[(k + 1) % 4]
                bm.faces.new((vert(*p, False), vert(*q, False),
                              vert(*q, True), vert(*p, True)))


def sync(obj):
    """Open the underside of a built-up slab between its strips, or close
    it again on any other."""
    from . import slab_joints
    from ... import hb_types
    from ..frameless.operators.ops_countertop import BUILDUP_DECK
    built = (obj.get(_types().PROP_SLAB_SEEDED) and PROP_BUILDUP in obj
             and obj.hb_closet_slab.construction == 'BUILT_UP')
    key, build = None, None
    if built:
        part = hb_types.GeoNodeCutpart(obj)
        run, deep, thick = (part.get_input(n)
                            for n in ('Length', 'Width', 'Thickness'))
        height = thick - BUILDUP_DECK
        if height > _HAIR:
            strips = _strips(obj, run, deep)
            xs, ys, cells = _recess(strips, run, deep)
            if cells:
                key = [run, deep, height] + [v for s in strips for v in s]

                def build(bm):
                    _add_recess(bm, xs, ys, cells, -_OUT, height)
    slab_joints.set_cutter(obj, RECESS_FLAG, _RECESS_MOD, PROP_CUT, key,
                           build)
