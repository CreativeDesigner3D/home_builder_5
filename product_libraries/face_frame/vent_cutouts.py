"""
Vent cutouts: a pattern of openings cut through a door or drawer front.

One cutout (a slot, rectangle, diamond, oval or teardrop of a given width
and height) is repeated in a stack, a row or a cross. The pattern is
centred left to right on the front's panel field and sits at its centre,
or a set distance down from the top or up from the bottom of the front.
PRESETS are ready-made patterns; every setting can be changed after.

The cut is a geometry node modifier ('Vent Cutouts', node group
CPM_VENTCUTOUT) at the end of the front's stack. Its cutter is a mesh
object in no scene, named for the pattern's settings, so fronts with the
same pattern share one and the drawing copies of a front show the
openings too.

Settings are kept per leaf on the front's durable store, as the diamond
vent's are (door_vents), and sync() re-applies them to a rebuilt front.

Front-local frame (the cutpart convention): X runs up the front, Y across
it, Z through its thickness.
"""

import hashlib
import json
import math

import bpy

from ... import hb_utils
from ...units import inch
from . import door_vents

NODE_GROUP_NAME = 'CPM_VENTCUTOUT'
VERSION = 1
VERSION_KEY = 'HB_VENT_CUTOUT_VERSION'
MODIFIER_NAME = 'Vent Cutouts'
STORE_KEY = 'HB_VENT_CUTOUT'
CUTTER_TAG = 'IS_VENT_CUTTER'

FRONT_ROLES = ('DOOR', 'DRAWER_FRONT', 'PULLOUT_FRONT', 'FALSE_FRONT',
               'TILT_OUT')

MIN_SIZE = inch(0.125)
MAX_COUNT = 30

SHAPES = (('SLOT', "Slot (round ends)"), ('RECT', "Rectangle"),
          ('DIAMOND', "Diamond"), ('OVAL', "Oval / Round"),
          ('TEARDROP', "Teardrop"))
LAYOUTS = (('STACK', "Stacked"), ('ROW', "Side by Side"),
           ('CROSS', "Cross of Four"))
POSITIONS = (('CENTER', "Centered"), ('TOP', "From Top"),
             ('BOTTOM', "From Bottom"))

DEFAULTS = {
    'shape': 'SLOT', 'layout': 'STACK', 'count': 3,
    'width': inch(12.0), 'height': inch(0.5), 'spacing': inch(1.5),
    'alt_width': 0.0,       # every other cutout's width, 0 = the same
    'even': False,          # stack: share the panel's height out evenly
    'position': 'CENTER',
    'distance': 0.0,        # from the top / bottom, or up from the centre
}

PRESETS = (
    ('STAGGERED', "Staggered Slots", {
        'alt_width': inch(9.0), 'position': 'BOTTOM',
        'distance': inch(5.0)}),
    ('EVEN', "Even Slots", {
        'shape': 'RECT', 'width': inch(27.5), 'even': True}),
    ('DIAMOND', "Single Diamond", {
        'shape': 'DIAMOND', 'count': 1, 'width': inch(2.0),
        'height': inch(3.0), 'position': 'TOP', 'distance': inch(6.0)}),
    ('TEARDROPS', "Teardrop Cross", {
        'shape': 'TEARDROP', 'layout': 'CROSS', 'count': 4,
        'width': inch(0.75), 'height': inch(2.0)}),
)


def preset_settings(ident):
    for key, _label, values in PRESETS:
        if key == ident:
            return dict(DEFAULTS, **values)
    return dict(DEFAULTS)


# ---- Pattern ------------------------------------------------------------

def _arc(cx, cy, rx, ry, a0, a1, n):
    return [(cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
             cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / n)))
            for i in range(n + 1)]


def _shape_outline(shape, w, h):
    """Outline of one cutout about its centre, as (across, up) points,
    counterclockwise. A teardrop's point is at its bottom."""
    if shape == 'SLOT' and abs(w - h) > 1e-6:
        r = min(w, h) / 2.0
        if w > h:
            return (_arc(w / 2.0 - r, 0.0, r, r, -90.0, 90.0, 12)
                    + _arc(r - w / 2.0, 0.0, r, r, 90.0, 270.0, 12))
        return (_arc(0.0, h / 2.0 - r, r, r, 0.0, 180.0, 12)
                + _arc(0.0, r - h / 2.0, r, r, 180.0, 360.0, 12))
    if shape in ('SLOT', 'OVAL'):
        return _arc(0.0, 0.0, w / 2.0, h / 2.0, 0.0, 360.0, 32)[:-1]
    if shape == 'DIAMOND':
        return [(w / 2.0, 0.0), (0.0, h / 2.0), (-w / 2.0, 0.0),
                (0.0, -h / 2.0)]
    if shape == 'TEARDROP' and h > w + 1e-6:
        r = w / 2.0
        a = math.degrees(math.asin(r / (h - r)))
        return ([(0.0, -h / 2.0)]
                + _arc(0.0, h / 2.0 - r, r, r, -a, 180.0 + a, 20))
    if shape == 'TEARDROP':
        return _arc(0.0, 0.0, w / 2.0, h / 2.0, 0.0, 360.0, 32)[:-1]
    return [(w / 2.0, -h / 2.0), (w / 2.0, h / 2.0), (-w / 2.0, h / 2.0),
            (-w / 2.0, -h / 2.0)]


def pattern(settings, field_height=0.0):
    """(outlines, overall width, overall height) of the pattern about its
    centre, each outline (across, up) points. ``field_height`` is what an
    evenly spaced stack is shared out over."""
    s = dict(DEFAULTS, **settings)
    w, h = max(s['width'], MIN_SIZE), max(s['height'], MIN_SIZE)
    gap = max(s['spacing'], 0.0)
    count = min(max(int(s['count']), 1), MAX_COUNT)
    out = []
    if s['layout'] == 'CROSS':
        # Up from the centre, then turned a quarter at a time.
        mid = (gap + h) / 2.0
        arm = [(x, y + mid) for x, y in _shape_outline(s['shape'], w, h)]
        for turn in range(4):
            out.append(arm)
            arm = [(-y, x) for x, y in arm]
    else:
        stack = s['layout'] == 'STACK'
        widths = [max(s['alt_width'], MIN_SIZE)
                  if i % 2 and s['alt_width'] > 1e-6 else w
                  for i in range(count)]
        sizes = [h] * count if stack else widths
        if stack and s['even'] and field_height > h * count:
            gap = (field_height - h * count) / (count + 1)
        total = sum(sizes) + gap * (count - 1)
        at = -total / 2.0
        for size, cw in zip(sizes, widths):
            c = at + size / 2.0
            at += size + gap
            dx, dy = (0.0, c) if stack else (c, 0.0)
            out.append([(x + dx, y + dy)
                        for x, y in _shape_outline(s['shape'], cw, h)])
    xs = [p[0] for o in out for p in o]
    ys = [p[1] for o in out for p in o]
    return out, max(xs) - min(xs), max(ys) - min(ys)


def _cutter(outlines):
    """The cutter for a pattern: each outline a prism one unit deep,
    shared by every front cut the same."""
    digest = hashlib.md5(repr(
        [[(round(x, 6), round(y, 6)) for x, y in o]
         for o in outlines]).encode()).hexdigest()[:12]
    name = 'Vent Cutter %s' % digest
    obj = bpy.data.objects.get(name)
    if obj is not None and obj.get(CUTTER_TAG):
        return obj
    verts, faces = [], []
    for outline in outlines:
        n, base = len(outline), len(verts)
        # (across, up) to the front's own axes: X up, Y across. That
        # swap turns the outline clockwise seen from +Z.
        pts = [(y, x) for x, y in reversed(outline)]
        verts += [(x, y, -0.5) for x, y in pts]
        verts += [(x, y, 0.5) for x, y in pts]
        faces.append([base + i for i in reversed(range(n))])
        faces.append([base + n + i for i in range(n)])
        for i in range(n):
            j = (i + 1) % n
            faces.append([base + i, base + j, base + n + j, base + n + i])
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    obj = bpy.data.objects.new(name, me)
    obj[CUTTER_TAG] = True
    return obj


def _drop_unused(cutter):
    """Remove a cutter no front uses any more."""
    try:
        if (cutter is not None and cutter.get(CUTTER_TAG)
                and cutter.users == 0):
            me = cutter.data
            bpy.data.objects.remove(cutter)
            if me is not None and me.users == 0:
                bpy.data.meshes.remove(me)
    except ReferenceError:
        pass


# ---- Node group ---------------------------------------------------------

_SOCKETS = (
    ('Geometry', 'OUTPUT', 'NodeSocketGeometry'),
    ('Geometry', 'INPUT', 'NodeSocketGeometry'),
    ('Cutter', 'INPUT', 'NodeSocketObject'),
    # -1 the bottom edge, 0 the centre, 1 the top edge
    ('Anchor', 'INPUT', 'NodeSocketFloat'),
    ('Offset X', 'INPUT', 'NodeSocketFloat'),
    ('Offset Y', 'INPUT', 'NodeSocketFloat'),
)


def ensure_node_group():
    ng = bpy.data.node_groups.get(NODE_GROUP_NAME)
    if ng is not None and ng.get(VERSION_KEY) == VERSION:
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(NODE_GROUP_NAME, 'GeometryNodeTree')
    have = {(i.name, i.in_out) for i in ng.interface.items_tree
            if i.item_type == 'SOCKET'}
    for name, in_out, socket_type in _SOCKETS:
        if (name, in_out) not in have:
            ng.interface.new_socket(name, in_out=in_out,
                                    socket_type=socket_type)
    ng.nodes.clear()
    _build(ng)
    ng[VERSION_KEY] = VERSION
    return ng


def _build(ng):
    nodes, links = ng.nodes, ng.links
    gi = nodes.new('NodeGroupInput')
    go = nodes.new('NodeGroupOutput')

    def math_node(op, a, b):
        n = nodes.new('ShaderNodeMath')
        n.operation = op
        for sock, v in ((n.inputs[0], a), (n.inputs[1], b)):
            if isinstance(v, float):
                sock.default_value = v
            else:
                links.new(v, sock)
        return n.outputs[0]

    def vmath(op, a, b):
        n = nodes.new('ShaderNodeVectorMath')
        n.operation = op
        for sock, v in ((n.inputs[0], a), (n.inputs[1], b)):
            if isinstance(v, tuple):
                sock.default_value = v
            else:
                links.new(v, sock)
        return n.outputs[0]

    bbox = nodes.new('GeometryNodeBoundBox')
    links.new(gi.outputs['Geometry'], bbox.inputs['Geometry'])
    mid = vmath('MULTIPLY', vmath('ADD', bbox.outputs['Min'],
                                  bbox.outputs['Max']), (0.5, 0.5, 0.5))
    size = nodes.new('ShaderNodeSeparateXYZ')
    links.new(vmath('SUBTRACT', bbox.outputs['Max'], bbox.outputs['Min']),
              size.inputs[0])
    edge = math_node('MULTIPLY', gi.outputs['Anchor'],
                     math_node('MULTIPLY', size.outputs[0], 0.5))
    offset = nodes.new('ShaderNodeCombineXYZ')
    links.new(math_node('ADD', edge, gi.outputs['Offset X']),
              offset.inputs[0])
    links.new(gi.outputs['Offset Y'], offset.inputs[1])

    info = nodes.new('GeometryNodeObjectInfo')
    info.transform_space = 'ORIGINAL'
    links.new(gi.outputs['Cutter'], info.inputs['Object'])
    scale = nodes.new('ShaderNodeCombineXYZ')
    scale.inputs[0].default_value = 1.0
    scale.inputs[1].default_value = 1.0
    links.new(math_node('ADD', size.outputs[2],
                        2.0 * door_vents.OVERSHOOT), scale.inputs[2])
    xf = nodes.new('GeometryNodeTransform')
    links.new(info.outputs['Geometry'], xf.inputs['Geometry'])
    links.new(vmath('ADD', mid, offset.outputs[0]),
              xf.inputs['Translation'])
    links.new(scale.outputs[0], xf.inputs['Scale'])
    door_vents.add_cut(ng, gi, go, xf.outputs['Geometry'])


# ---- Per-front choice ---------------------------------------------------

def _store_and_key(front_obj):
    from . import props_hb_face_frame as props
    store = props._front_frame_store(front_obj)
    return store, '%s_%d' % (STORE_KEY,
                             props.front_leaf_index(front_obj, store))


def is_front(obj):
    return (obj is not None and obj.type == 'MESH'
            and obj.get('hb_part_role') in FRONT_ROLES)


def settings(front_obj):
    """This front's cutout settings, or None when it has none."""
    store, key = _store_and_key(front_obj)
    raw = store.get(key)
    if not raw:
        return None
    try:
        return dict(DEFAULTS, **json.loads(raw))
    except (TypeError, ValueError):
        return None


def set_settings(front_obj, values):
    """Keep these settings on the front (None takes the cutouts off) and
    cut it now."""
    store, key = _store_and_key(front_obj)
    if values is None:
        if key in store:
            del store[key]
    else:
        store[key] = json.dumps(dict(DEFAULTS, **values))
    sync(front_obj)


def change(front_obj, **values):
    """Change some settings of a front that has cutouts."""
    now = settings(front_obj)
    if now is not None:
        now.update(values)
        set_settings(front_obj, now)


def _modifier(front_obj):
    for mod in front_obj.modifiers:
        if (mod.type == 'NODES' and mod.node_group
                and mod.node_group.name == NODE_GROUP_NAME):
            return mod
    return None


def _field_height(front_obj):
    """Height of the front's panel field (the whole front on a slab)."""
    me = front_obj.data
    if 'HB_DOOR_FRAME' in front_obj and 'HB_STATIC_SLAB' not in front_obj:
        xs = [me.vertices[i].co.x for poly in me.polygons
              if poly.material_index in door_vents._PANEL_SLOTS
              for i in poly.vertices]
        if xs:
            return max(xs) - min(xs)
    from . import props_hb_face_frame as props
    mod = props._front_cutpart_mod(front_obj)
    if mod is not None:
        try:
            from ...hb_types import GeoNodeCutpart
            return abs(GeoNodeCutpart(front_obj).get_input('Length'))
        except Exception:
            pass
    xs = [v.co.x for v in me.vertices]
    return max(xs) - min(xs) if xs else 0.0


def _socket(mod, name):
    for item in mod.node_group.interface.items_tree:
        if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                and item.name == name):
            return item.identifier
    return None


def sync(front_obj):
    """Bring the front's cutouts in line with its settings."""
    if not is_front(front_obj):
        return
    mod = _modifier(front_obj)
    s = settings(front_obj)
    if s is None and mod is None:
        return
    old = (hb_utils.try_get_gn_input(mod, _socket(mod, 'Cutter'), None)
           if mod is not None else None)
    if s is None:
        front_obj.modifiers.remove(mod)
        _drop_unused(old)
        return
    if mod is None:
        mod = front_obj.modifiers.new(MODIFIER_NAME, 'NODES')
    mod.node_group = ensure_node_group()
    last = len(front_obj.modifiers) - 1
    at = front_obj.modifiers.find(mod.name)
    if at != last:
        front_obj.modifiers.move(at, last)
    outlines, _w, high = pattern(s, _field_height(front_obj))
    off_x, off_y = door_vents._panel_offset(front_obj)
    anchor = {'TOP': 1.0, 'BOTTOM': -1.0}.get(s['position'], 0.0)
    if anchor:
        off_x = -anchor * (s['distance'] + high / 2.0)
    else:
        off_x += s['distance']
    cutter = _cutter(outlines)
    for name, value in (('Cutter', cutter), ('Anchor', anchor),
                        ('Offset X', off_x), ('Offset Y', off_y)):
        hb_utils.set_gn_input(mod, _socket(mod, name), value)
    if old is not None and old != cutter:
        _drop_unused(old)
    front_obj.update_tag()


# ---- On the front's page ------------------------------------------------

SCHEMA = 'FF_VENT_CUTOUTS'


def _field(name, **kw):
    from ...operators import prop_proxy as P
    return P.computed(
        lambda o: (settings(o) or DEFAULTS)[name],
        lambda o, v: change(o, **{name: v}), **kw)


def owner(front_obj):
    """The front's cutout settings as an owner the field engine reads."""
    from ...operators import prop_proxy as P
    if SCHEMA not in P._schemas:
        size = dict(unit='LENGTH', precision=4)
        P.register(SCHEMA, {
            'on': P.computed(
                lambda o: settings(o) is not None,
                lambda o, v: set_settings(
                    o, (settings(o) or DEFAULTS) if v else None),
                type='BOOLEAN'),
            'shape': _field('shape', type='ENUM', items=SHAPES),
            'layout': _field('layout', type='ENUM', items=LAYOUTS),
            'count': _field('count', type='INT', hard_min=1,
                            hard_max=MAX_COUNT),
            'width': _field('width', hard_min=MIN_SIZE, **size),
            'height': _field('height', hard_min=MIN_SIZE, **size),
            'spacing': _field('spacing', hard_min=0.0, **size),
            'alt_width': _field('alt_width', hard_min=0.0, **size),
            'even': _field('even', type='BOOLEAN'),
            'position': _field('position', type='ENUM', items=POSITIONS),
            'distance': _field('distance', **size),
        })
    return P.owner(front_obj, SCHEMA)


def fields():
    def when(test=None):
        return {'when': lambda o: bool(o.on) and (test is None or test(o))}
    return (
        ('bool', 'on', "Vent Cutouts"),
        ('enum', 'shape', "Shape", when()),
        ('enum', 'layout', "Layout", when()),
        ('number', 'count', "Cutouts", when(lambda o: o.layout != 'CROSS')),
        ('distance', 'width', "Cutout Width", when()),
        ('distance', 'height', "Cutout Height", when()),
        ('distance', 'alt_width', "Every Other Width (0 = Same)",
         when(lambda o: o.layout != 'CROSS' and o.count > 1)),
        ('bool', 'even', "Space Evenly", when(lambda o: o.layout == 'STACK')),
        ('distance', 'spacing', "Space Between",
         when(lambda o: not (o.layout == 'STACK' and o.even))),
        ('enum', 'position', "Position", when()),
        ('distance', 'distance', "Move Up",
         when(lambda o: o.position == 'CENTER')),
        ('distance', 'distance', "Distance from Edge",
         when(lambda o: o.position != 'CENTER')),
    )


def _on_recalc(root):
    for obj in root.children_recursive:
        if obj.get('hb_part_role') in FRONT_ROLES:
            sync(obj)


def register():
    from . import types_face_frame
    if _on_recalc not in types_face_frame.POST_RECALC_HOOKS:
        types_face_frame.POST_RECALC_HOOKS.append(_on_recalc)


def unregister():
    from . import types_face_frame
    if _on_recalc in types_face_frame.POST_RECALC_HOOKS:
        types_face_frame.POST_RECALC_HOOKS.remove(_on_recalc)
