"""
Vent cutouts: a pattern of openings cut through a door or drawer front.

One cutout (a slot, rectangle, diamond, oval or teardrop of a given width
and height) is repeated in a stack, a row or a cross. The pattern is
centred left to right on the front's panel field and sits at its centre,
or a set distance down from the top or up from the bottom of the front.
PRESETS are ready-made patterns; every setting can be changed after.

The cutout can also be a pattern the user drew: closed outlines on a
drawing (new_drawing lays the front's outline down to draw over), kept by
name on the main scene and copied into the settings of each front cut
with it, so a front keeps its pattern in another file. An image or a PDF
page can be laid under the drawing to trace.

The cut is a geometry node modifier ('Vent Cutouts', node group
CPM_VENTCUTOUT) at the end of the front's stack. Its cutter is a mesh
object in no scene, named for the pattern's settings, so fronts with the
same pattern share one and the drawing copies of a front show the
openings too.

Settings are kept per leaf on the front's durable store, as the diamond
vent's are (door_vents), and sync() re-applies them to a rebuilt front.

A cutout never crosses the joint between a 5-piece front's frame and its
panel: it stays PANEL_MARGIN inside the panel it is in, and SLAB_MARGIN
in from the edge of a slab. A pattern set past that is moved in; one with
no room is not cut. limit_note() says which. Settings from before the
limits (no 'limits' in them) are still cut as they were, and noted.

Front-local frame (the cutpart convention): X runs up the front, Y across
it, Z through its thickness.
"""

import hashlib
import json
import math

import bpy
from mathutils import Vector
from mathutils.geometry import interpolate_bezier

from ... import hb_project
from ... import hb_utils
from ...units import inch
from . import door_vents

NODE_GROUP_NAME = 'CPM_VENTCUTOUT'
VERSION = 1
VERSION_KEY = 'HB_VENT_CUTOUT_VERSION'
MODIFIER_NAME = 'Vent Cutouts'
STORE_KEY = 'HB_VENT_CUTOUT'
CUTTER_TAG = 'IS_VENT_CUTTER'
PATTERNS_KEY = 'HB_VENT_PATTERNS'
# On a drawing scene: what it was started from. On its objects: outlines
# that are there to draw over and are not part of the pattern.
DRAWING_KEY = 'HB_VENT_DRAWING'
GUIDE_TAG = 'IS_VENT_GUIDE'
# On an image laid under a drawing to trace.
TRACE_TAG = 'IS_VENT_TRACE'
# Called with (scene, room, front) after a drawing scene is made.
DRAWING_HOOKS = []

FRONT_ROLES = ('DOOR', 'DRAWER_FRONT', 'PULLOUT_FRONT', 'FALSE_FRONT',
               'TILT_OUT')

MIN_SIZE = inch(0.125)
MAX_COUNT = 30
PANEL_MARGIN = inch(1.5)
SLAB_MARGIN = inch(0.5)

SHAPES = (('SLOT', "Slot (round ends)"), ('RECT', "Rectangle"),
          ('DIAMOND', "Diamond"), ('OVAL', "Oval / Round"),
          ('TEARDROP', "Teardrop"), ('DRAWN', "Drawn Pattern"))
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
    'across': 0.0,          # right of the centre, seen from the front
    'drawn': '',            # shape DRAWN: the pattern's name, and its
    'outlines': (),         # outlines in a one by one box about 0, 0
    'limits': False,        # kept inside the panel (see limit_note)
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


def _cutout_outlines(s, w, h):
    if s['shape'] == 'DRAWN' and s['outlines']:
        return [[(x * w, y * h) for x, y in o] for o in s['outlines']]
    return [_shape_outline(s['shape'], w, h)]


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
        arm = [[(x, y + mid) for x, y in o]
               for o in _cutout_outlines(s, w, h)]
        for turn in range(4):
            out += arm
            arm = [[(-y, x) for x, y in o] for o in arm]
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
            out += [[(x + dx, y + dy) for x, y in o]
                    for o in _cutout_outlines(s, cw, h)]
    xs = [p[0] for o in out for p in o]
    ys = [p[1] for o in out for p in o]
    return out, max(xs) - min(xs), max(ys) - min(ys)


def _cutter(outlines):
    """The cutter for a pattern: each outline a prism one unit deep,
    shared by every front cut the same."""
    digest = hashlib.md5(repr(
        [VERSION] + [[(round(x, 6), round(y, 6)) for x, y in o]
         for o in outlines]).encode()).hexdigest()[:12]
    name = 'Vent Cutter %s' % digest
    obj = bpy.data.objects.get(name)
    if obj is not None and obj.get(CUTTER_TAG):
        return obj
    verts, faces = [], []
    for outline in outlines:
        n, base = len(outline), len(verts)
        # (across, up) to the front's own axes: its face is +Z with X up,
        # so right is -Y.
        pts = [(y, -x) for x, y in outline]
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


# ---- Drawn patterns ------------------------------------------------------

JOIN = inch(0.01)           # ends this close are the same point
MIN_AREA = inch(0.125) ** 2


def patterns():
    """The file's drawn patterns: {name: {width, height, outlines}}."""
    scene = hb_project.get_main_scene()
    try:
        return json.loads(scene.get(PATTERNS_KEY) or '{}')
    except (AttributeError, TypeError, ValueError):
        return {}


def _keep_pattern(name, entry):
    scene = hb_project.get_main_scene()
    if scene is not None:
        scene[PATTERNS_KEY] = json.dumps(dict(patterns(), **{name: entry}))


def drawn_settings(name):
    """Settings for one cutout of a drawn pattern at the size it was
    drawn, or None when there is no such pattern."""
    entry = patterns().get(name)
    if entry is None:
        return None
    return dict(DEFAULTS, shape='DRAWN', drawn=name, count=1, spacing=0.0,
                **entry)


def restore_pattern(s):
    """List a front's drawn pattern again in a file that lost it (the
    front was pasted from another project)."""
    if s and s['shape'] == 'DRAWN' and s['outlines'] \
            and s['drawn'] not in patterns():
        _keep_pattern(s['drawn'], {k: s[k] for k in
                                   ('width', 'height', 'outlines')})


def save_pattern(name, loops):
    """Keep drawn outlines as a pattern, and recut the fronts already
    using one of that name. Returns its (across, up) centre."""
    xs = [p[0] for o in loops for p in o]
    ys = [p[1] for o in loops for p in o]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    cx, cy = (max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0
    old = patterns().get(name)
    entry = {'width': w, 'height': h, 'outlines': [
        [(round((x - cx) / w, 6), round((y - cy) / h, 6)) for x, y in o]
        for o in loops]}
    _keep_pattern(name, entry)
    for obj in bpy.data.objects if old else ():
        if not is_front(obj):
            continue
        s = settings(obj)
        if s is None or s['shape'] != 'DRAWN' or s['drawn'] != name:
            continue
        # One resized by hand keeps its size.
        s['outlines'] = entry['outlines']
        for key in ('width', 'height'):
            if abs(s[key] - old[key]) < 1e-5:
                s[key] = entry[key]
        set_settings(obj, s, limit=s['limits'])
    return cx, cy


def _spline_points(spline):
    if spline.type != 'BEZIER':
        return [p.co.to_3d() for p in spline.points]
    pts = list(spline.bezier_points)
    if spline.use_cyclic_u and pts:
        pts.append(pts[0])
    out = [pts[0].co.copy()] if pts else []
    for a, b in zip(pts, pts[1:]):
        out += interpolate_bezier(a.co, a.handle_right, b.handle_left,
                                  b.co, 13)[1:]
    return out


def _area(loop):
    return sum(a[0] * b[1] - b[0] * a[1]
               for a, b in zip(loop, loop[1:] + loop[:1])) / 2.0


def _inside(p, loop):
    hit = False
    for a, b in zip(loop, loop[1:] + loop[:1]):
        if (a[1] > p[1]) != (b[1] > p[1]) and \
                p[0] < a[0] + (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]):
            hit = not hit
    return hit


def loops_from_curves(objs):
    """(loops, left open, dropped) from flat drawn curves: the closed
    outlines they make, as counterclockwise (across, up) points; how many
    runs of lines don't close; and how many outlines sit inside another,
    which would leave a loose piece."""
    closed, runs = [], []
    for obj in objs:
        for spline in obj.data.splines:
            pts = [(obj.matrix_world @ Vector(p)).to_2d()
                   for p in _spline_points(spline)]
            if len(pts) < 2:
                continue
            if spline.use_cyclic_u or (
                    len(pts) > 2 and (pts[0] - pts[-1]).length < JOIN):
                closed.append(pts)
            else:
                runs.append(pts)
    # Lines and arcs drawn end to end.
    left_open = 0
    while runs:
        run = runs.pop()
        while (run[0] - run[-1]).length >= JOIN or len(run) < 3:
            for i, other in enumerate(runs):
                if (other[0] - run[-1]).length < JOIN:
                    break
                if (other[-1] - run[-1]).length < JOIN:
                    other.reverse()
                    break
                if (other[-1] - run[0]).length < JOIN:
                    run.reverse()
                    other.reverse()
                    break
                if (other[0] - run[0]).length < JOIN:
                    run.reverse()
                    break
            else:
                break
            run += runs.pop(i)[1:]
        if len(run) > 2 and (run[0] - run[-1]).length < JOIN:
            closed.append(run)
        else:
            left_open += 1
    loops = []
    for pts in closed:
        loop = []
        for p in pts:
            if not loop or (p - loop[-1]).length > 1e-5:
                loop.append(p)
        while len(loop) > 1 and (loop[0] - loop[-1]).length < JOIN / 2.0:
            loop.pop()
        loop = [(p.x, p.y) for p in loop]
        area = _area(loop)
        if abs(area) >= MIN_AREA:
            loops.append(loop if area > 0.0 else loop[::-1])
    loops.sort(key=_area, reverse=True)
    keep = []
    for loop in loops:
        if not any(_inside(loop[0], o) for o in keep):
            keep.append(loop)
    return keep, left_open, len(loops) - len(keep)


def drawing_curves(scene):
    """The curves drawn on a scene, without its guides."""
    return [o for o in scene.objects
            if o.type == 'CURVE' and not o.get(GUIDE_TAG)]


def _guide(scene, x0, x1, y0, y1):
    curve = bpy.data.curves.new('Vent Guide', 'CURVE')
    curve.dimensions = '3D'
    spline = curve.splines.new('POLY')
    spline.points.add(3)
    for p, co in zip(spline.points,
                     ((x0, y0), (x1, y0), (x1, y1), (x0, y1))):
        p.co = (co[0], co[1], 0.0, 1.0)
    spline.use_cyclic_u = True
    curve.bevel_depth = inch(0.02)
    obj = bpy.data.objects.new('Vent Guide', curve)
    obj[GUIDE_TAG] = True
    obj['IS_2D_ANNOTATION'] = True
    obj.color = (0.5, 0.5, 0.5, 1.0)
    obj.hide_select = True
    scene.collection.objects.link(obj)
    return obj


def new_drawing(front_obj, room):
    """Make and open a drawing with this front's outline (and its panel's)
    full size about the origin, seen from the front."""
    from ... import hb_details
    box = front_obj.bound_box
    high = max(c[0] for c in box) - min(c[0] for c in box)
    wide = max(c[1] for c in box) - min(c[1] for c in box)
    field = _field_box(front_obj)
    store, key = _store_and_key(front_obj)
    scene = hb_details.DetailView().create("Vent Pattern")
    scene[DRAWING_KEY] = json.dumps(
        {'store': store.name, 'key': key, 'room': room.name})
    _guide(scene, -wide / 2.0, wide / 2.0, -high / 2.0, high / 2.0)
    if field is not None:
        up0, up1, y0, y1 = field
        _guide(scene, -y1, -y0, up0, up1)
    for hook in list(DRAWING_HOOKS):
        try:
            hook(scene, room, front_obj)
        except Exception as ex:
            print('Home Builder: vent drawing hook failed: %s' % ex)
    return scene


def trace_images(scene):
    """The images laid under a drawing to trace, newest first."""
    return sorted((o for o in scene.objects if o.get(TRACE_TAG)),
                  key=lambda o: o.get(TRACE_TAG), reverse=True)


def add_trace_image(scene, image):
    """Lay an image behind a drawing, centred on the front's outline and
    fitted inside it until it is scaled."""
    wide = high = 0.0
    for guide in scene.objects:
        if guide.name.startswith('Vent Guide') and guide.get(GUIDE_TAG):
            for p in guide.data.splines[0].points:
                wide = max(wide, abs(p.co.x) * 2.0)
                high = max(high, abs(p.co.y) * 2.0)
    wide, high = wide or inch(24.0), high or inch(24.0)
    px, py = (max(v, 1) for v in image.size)
    obj = bpy.data.objects.new(image.name, None)
    obj.empty_display_type = 'IMAGE'
    obj.data = image
    # The longer side's length
    obj.empty_display_size = max(px, py) * min(wide / px, high / py)
    obj.empty_image_offset = (-0.5, -0.5)
    obj.empty_image_depth = 'BACK'
    obj.empty_image_side = 'DOUBLE_SIDED'
    obj.use_empty_image_alpha = True
    obj.color = (1.0, 1.0, 1.0, 0.6)
    obj.hide_render = True
    last = trace_images(scene)
    obj[TRACE_TAG] = int(last[0][TRACE_TAG]) + 1 if last else 1
    scene.collection.objects.link(obj)
    return obj


def drawing_front(scene):
    """(front, room) a drawing was started from, as they are now; None
    for what is gone."""
    try:
        info = json.loads(scene.get(DRAWING_KEY) or '{}')
    except (TypeError, ValueError):
        info = {}
    room = bpy.data.scenes.get(info.get('room') or '')
    store = bpy.data.objects.get(info.get('store') or '')
    front = None
    if store is not None:
        for obj in [store] + list(store.children_recursive):
            if is_front(obj) and _store_and_key(obj) == (store, info['key']):
                front = obj
                break
    return front, room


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


def set_settings(front_obj, values, limit=True):
    """Keep these settings on the front (None takes the cutouts off) and
    cut it now. ``limit`` False puts back settings from before the limits
    as they were."""
    store, key = _store_and_key(front_obj)
    if values is None:
        if key in store:
            del store[key]
    else:
        values = dict(DEFAULTS, **values)
        values['limits'] = bool(limit or values['limits'])
        if values['shape'] == 'DRAWN':
            _fill_drawn(values, settings(front_obj))
        store[key] = json.dumps(values)
    sync(front_obj)


def _fill_drawn(values, before):
    """Give settings asking for a drawn pattern its outlines: those they
    carry, the named pattern's, or the file's first pattern. With none to
    use, the shape stays as it was."""
    if values['outlines']:
        return
    if before and before['outlines'] and before['drawn'] == values['drawn']:
        values['outlines'] = before['outlines']
        return
    kept = patterns()
    if values['drawn'] in kept:
        values['outlines'] = kept[values['drawn']]['outlines']
    elif kept:
        name = next(iter(kept))
        values.update(kept[name], drawn=name, count=1, alt_width=0.0)
    else:
        was = before['shape'] if before else 'SLOT'
        values['shape'] = 'SLOT' if was == 'DRAWN' else was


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


def _field_box(front_obj):
    """(bottom, top, y0, y1) of the front's panel field about the middle
    of the front, or None on a slab."""
    if 'HB_DOOR_FRAME' not in front_obj or 'HB_STATIC_SLAB' in front_obj:
        return None
    me = front_obj.data
    field = [me.vertices[i].co for poly in me.polygons
             if poly.material_index in door_vents._PANEL_SLOTS
             for i in poly.vertices]
    if not field:
        return None
    mid = [(min(v.co[a] for v in me.vertices)
            + max(v.co[a] for v in me.vertices)) / 2.0 for a in (0, 1)]
    return (min(c.x for c in field) - mid[0],
            max(c.x for c in field) - mid[0],
            min(c.y for c in field) - mid[1],
            max(c.y for c in field) - mid[1])


def drawn_position(front_obj, cx, cy):
    """Position settings putting a pattern's centre at (across, up) from
    the middle of the front."""
    off_x, off_y = door_vents._panel_offset(front_obj)
    return {'position': 'CENTER', 'distance': cy - off_x,
            'across': cx + off_y}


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


# ---- Limits --------------------------------------------------------------

def _front_size(front_obj):
    """(height, width) of the front."""
    me = front_obj.data
    if me.vertices:
        return tuple(max(v.co[a] for v in me.vertices)
                     - min(v.co[a] for v in me.vertices) for a in (0, 1))
    try:
        from ...hb_types import GeoNodeCutpart
        part = GeoNodeCutpart(front_obj)
        return abs(part.get_input('Length')), abs(part.get_input('Width'))
    except Exception:
        box = front_obj.bound_box
        return tuple(max(c[a] for c in box) - min(c[a] for c in box)
                     for a in (0, 1))


def _panel_faces(front_obj):
    """The front's panels, each the faces seen from the front as lists of
    (up, y) points about the middle of the front."""
    me = front_obj.data
    mid = [(min(v.co[a] for v in me.vertices)
            + max(v.co[a] for v in me.vertices)) / 2.0 for a in (0, 1)]
    polys = [p for p in me.polygons
             if p.material_index in door_vents._PANEL_SLOTS]
    # Faces that share a corner are one panel.
    group = {}

    def root(i):
        while group[i] != i:
            i = group[i]
        return i

    for poly in polys:
        for i in poly.vertices:
            group.setdefault(i, i)
            group[root(i)] = root(poly.vertices[0])
    panels = {}
    for poly in polys:
        pts = [(me.vertices[i].co.x - mid[0], me.vertices[i].co.y - mid[1])
               for i in poly.vertices]
        if poly.normal.z > 0.05:
            panels.setdefault(root(poly.vertices[0]), []).append(pts)
    return list(panels.values())


def _box(points):
    us, ys = [p[0] for p in points], [p[1] for p in points]
    return min(us), max(us), min(ys), max(ys)


def _room(front_obj):
    """Where cutouts can go: [(box, faces, margin)], one per panel (one
    for a whole slab). The box is (bottom, top, y0, y1) about the middle of
    the front, the margin already off it. Faces are given for a panel that
    isn't square, with the margin to keep inside them."""
    high, wide = _front_size(front_obj)
    if 'HB_DOOR_FRAME' not in front_obj or 'HB_STATIC_SLAB' in front_obj:
        m = SLAB_MARGIN
        return [((m - high / 2.0, high / 2.0 - m,
                  m - wide / 2.0, wide / 2.0 - m), None, m)]
    frame = front_obj['HB_DOOR_FRAME']
    sides = [float(frame.get(k, 0.0)) for k in
             ('bottom_rail', 'top_rail', 'right_stile', 'left_stile')]
    panels = _panel_faces(front_obj)
    if not panels:
        m = PANEL_MARGIN
        return [((sides[0] + m - high / 2.0, high / 2.0 - sides[1] - m,
                  sides[2] + m - wide / 2.0, wide / 2.0 - sides[3] - m),
                 None, m)]
    boxes = [_box([p for face in faces for p in face]) for faces in panels]
    # The panel runs into the frame's groove; measure from where it shows.
    tuck = max(0.0, min(sides[2], sides[3])
               - min(b[2] for b in boxes) - wide / 2.0)
    m = PANEL_MARGIN + tuck
    out = []
    for faces, b in zip(panels, boxes):
        area = sum(abs(_area(face)) for face in faces)
        square = area > 0.999 * (b[1] - b[0]) * (b[3] - b[2])
        out.append(((b[0] + m, b[1] - m, b[2] + m, b[3] - m),
                    None if square else faces, m))
    return out


_AROUND = [(math.cos(math.radians(a)), math.sin(math.radians(a)))
           for a in range(0, 360, 45)]


def _fits(points, room):
    """Whether a cutout's (up, y) points are inside this room."""
    (u0, u1, y0, y1), faces, margin = room
    b, eps = _box(points), 1e-5
    if (b[0] < u0 - eps or b[1] > u1 + eps
            or b[2] < y0 - eps or b[3] > y1 + eps):
        return False
    if faces is None:
        return True
    reach = margin - 1e-4
    return all(any(_inside((u + reach * du, y + reach * dy), face)
                   for face in faces)
               for u, y in points[::max(1, len(points) // 16)]
               for du, dy in _AROUND)


def _place(front_obj, s):
    """(outlines, anchor, offset up, offset y, state) of the pattern on
    this front. State is 'OK', 'MOVED' when it had to come in to keep the
    limits, 'PAST' when it is cut past them (settings from before there
    were any) and 'BIG' when there is no room for it."""
    outlines, _w, tall = pattern(s, _field_height(front_obj))
    off_x, off_y = door_vents._panel_offset(front_obj)
    anchor = {'TOP': 1.0, 'BOTTOM': -1.0}.get(s['position'], 0.0)
    if anchor:
        off_x = -anchor * (s['distance'] + tall / 2.0)
    else:
        off_x += s['distance']
    off_y -= s['across']
    up = anchor * _front_size(front_obj)[0] / 2.0 + off_x
    cuts = [[(up + y, off_y - x) for x, y in o] for o in outlines]
    du, dy, state = settle(front_obj, cuts, s['limits'])
    return outlines, anchor, off_x + du, off_y + dy, state


def settle(front_obj, cuts, limits):
    """(move up, move y, state) that keeps these cutouts, each a list of
    (up, y) points about the middle of the front, inside its room. See
    _place for the states. Shared with door_vents."""
    rooms = _room(front_obj)
    move = (0.0, 0.0)

    def fits(du=0.0, dy=0.0, where=rooms):
        return all(any(_fits([(u + du, y + dy) for u, y in cut], room)
                       for room in where) for cut in cuts)

    state = 'OK'
    if not fits():
        state = 'BIG'
        b = _box([p for cut in cuts for p in cut])
        best = None
        for room in rooms:
            r = room[0]
            if (b[1] - b[0] > r[1] - r[0] + 1e-5
                    or b[3] - b[2] > r[3] - r[2] + 1e-5):
                continue
            du = max(r[0] - b[0], min(r[1] - b[1], 0.0))
            dy = max(r[2] - b[2], min(r[3] - b[3], 0.0))
            if room[1] is not None:
                # Under an arch: away from the curve until it clears.
                way = (r[0] + r[1]) / 2.0 - (b[0] + b[1]) / 2.0 - du
                step = math.copysign(inch(0.0625), way)
                for _i in range(int(abs(way / step))):
                    if fits(du, dy, (room,)):
                        break
                    du += step
            if fits(du, dy, (room,)) and (
                    best is None or math.hypot(du, dy) < math.hypot(*best)):
                best = (du, dy)
        if not limits:
            state = 'PAST'
        elif best is not None:
            state = 'MOVED'
            move = best
    return move + (state,)


_notes = {}             # what limit_note worked out, by what it looked at


def limit_note(front_obj):
    """What the limits did to this front's cutouts, in a sentence, or ''
    when they are where they were put."""
    s = settings(front_obj)
    if s is None:
        return ''
    return kept_note(front_obj, s, lambda: _limit_note(front_obj, s))


def kept_note(front_obj, s, work_out):
    """The note work_out() gives for settings s, kept until the front or
    the settings change."""
    key = (front_obj.name_full, front_obj.data.name_full,
           len(front_obj.data.vertices), _front_size(front_obj), repr(s))
    if key not in _notes:
        if len(_notes) > 500:
            _notes.clear()
        _notes[key] = work_out()
    return _notes[key]


def _limit_note(front_obj, s):
    state = _place(front_obj, s)[-1]
    _outlines, wide, tall = pattern(s, _field_height(front_obj))
    return state_note(front_obj, state, "Vent cutouts", wide, tall)


def state_note(front_obj, state, name, wide, tall):
    """The sentence for a pattern of this size in this state (_place)."""
    if state == 'OK':
        return ''
    slab = 'HB_DOOR_FRAME' not in front_obj or 'HB_STATIC_SLAB' in front_obj
    limit = ("1/2\" in from the edge of the front" if slab
             else "1 1/2\" inside the panel")
    if state == 'MOVED':
        return "%s moved to stay %s" % (name, limit)
    if state == 'PAST':
        return "%s run past the limit: they have to stay %s" % (name, limit)
    note = "%s not cut: %s wide x %s high doesn't fit %s" % (
        name, _size(wide, True), _size(tall, True), limit)
    rooms = _room(front_obj)
    if any(room[1] is not None for room in rooms):
        return note
    u0, u1, y0, y1 = max((r[0] for r in rooms), key=lambda b: (
        max(b[1] - b[0], 0.0) * max(b[3] - b[2], 0.0)))
    return note + " (room for %s x %s)" % (_size(y1 - y0), _size(u1 - u0))


def room_size(front_obj):
    """(width, height) of the largest room on this front."""
    return max(((max(b[3] - b[2], 0.0), max(b[1] - b[0], 0.0))
                for b, _faces, _m in _room(front_obj)),
               key=lambda r: r[0] * r[1])


def _size(value, up=False):
    """A length to the 1/16", rounded down (or ``up``)."""
    n = max(value, 0.0) / inch(0.0625)
    n = math.ceil(n - 1e-3) if up else math.floor(n + 1e-3)
    whole, part = divmod(n, 16)
    if not part:
        return '%d"' % whole
    div = math.gcd(part, 16)
    return '%s%d/%d"' % ('%d ' % whole if whole else '',
                         part // div, 16 // div)


def fitted(front_obj, values):
    """Ready-made settings with slots and rectangles too wide for this
    front narrowed to the room there is."""
    values = dict(DEFAULTS, **values)
    if values['layout'] != 'STACK' or values['shape'] not in ('SLOT', 'RECT'):
        return values
    room = max(r[0][3] - r[0][2] for r in _room(front_obj))
    wide = max(values['width'], values['alt_width'])
    if room < inch(1.0) or wide <= room:
        return values
    step = inch(0.125)
    for key in ('width', 'alt_width'):
        values[key] = math.floor(values[key] * room / wide / step
                                 + 1e-6) * step
    return values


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
    if s is not None:
        outlines, anchor, off_x, off_y, state = _place(front_obj, s)
        if state == 'BIG':
            s = None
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
                    o, (settings(o) or fitted(o, DEFAULTS)) if v else None),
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
            'across': _field('across', **size),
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
        ('distance', 'across', "Move Right", when()),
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
