"""
Recessed cabinets: a cabinet set back into the wall it hangs on, with
the wall opening cut for it automatically.

A recessed cabinet keeps RECESSED_KEY on its root and a pointer to its
own wall cutter under CUTTER_KEY; the cutter points back under
OWNER_KEY. The recess depth is simply how far the cabinet's back sits
behind the wall's room face, so moving the cabinet is what changes it.

The cutter is sized from the cabinet itself, never typed in: its width
is the cabinet's, its height covers every carcass part that reaches
behind the room face (a top that sits on the box included, so a stack
of recessed cabinets leaves no strip of wall between them), and it cuts
back as far as the deepest of those parts, or right through when the
cabinet is deeper than the wall. ``sync`` rebuilds it from that, and a
depsgraph handler queues a sync whenever a recessed cabinet, or any
part under it, moves or changes shape -- resizing, moving along the
wall, moving to another wall all keep the opening matched. A cutter
whose cabinet is gone is removed with its boolean.

Face frame and frameless cabinets both work: everything here reads
plain object transforms and bounds.
"""

import traceback
from types import SimpleNamespace

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector

from ... import cutters, hb_types

RECESSED_KEY = 'hb_recessed'
CUTTER_KEY = 'hb_recess_cutter'
OWNER_KEY = 'hb_recess_owner'

CABINET_TAGS = ('IS_FACE_FRAME_CABINET_CAGE', 'IS_FRAMELESS_CABINET_CAGE')
SIDE_ROLES = ('LEFT_SIDE', 'RIGHT_SIDE')
# Parts that never shape the opening: other cutters, hardware, fronts.
SKIP_ROLE_WORDS = ('CUTTER', 'PULL', 'DOOR', 'DRAWER_FRONT', 'FALSE_FRONT')

# A part counts as recessed once it reaches this far behind the room face.
BEHIND = 0.0005
# Cut right through when the cabinet comes within this of the back face.
THROUGH_SLACK = 0.003


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------
def cabinet_root(obj):
    while obj is not None:
        if any(obj.get(tag) for tag in CABINET_TAGS):
            return obj
        obj = obj.parent
    return None


def wall_of(obj):
    obj = obj.parent if obj is not None else None
    while obj is not None:
        if obj.get('IS_WALL_BP'):
            return obj
        obj = obj.parent
    return None


def is_recessed(root):
    return bool(root is not None and root.get(RECESSED_KEY))


def cutter_of(root):
    cutter = root.get(CUTTER_KEY) if root is not None else None
    if isinstance(cutter, bpy.types.Object) and cutter.users:
        return cutter
    return None


def _owner(cutter):
    owner = cutter.get(OWNER_KEY)
    if isinstance(owner, bpy.types.Object) and owner.users and owner.users_scene:
        return owner
    return None


def wall_thickness(wall):
    try:
        return float(hb_types.GeoNodeWall(wall).get_input('Thickness'))
    except Exception:
        ys = [v[1] for v in wall.bound_box]
        return max(ys) - min(ys)


def _to_wall(wall, obj):
    return wall.matrix_world.inverted_safe() @ obj.matrix_world


def recess_depth(root):
    """How far the cabinet's back sits behind the wall's room face."""
    wall = wall_of(root)
    if wall is None:
        return 0.0
    return _to_wall(wall, root).translation.y


def _role(obj):
    return str(obj.get('hb_part_role') or '')


def _parts(root):
    """Visible solid parts of the cabinet, fronts and helpers left out."""
    out = []
    stack = list(root.children)
    while stack:
        obj = stack.pop()
        stack.extend(obj.children)
        if obj.type != 'MESH' or obj.hide_viewport or obj.hide_get():
            continue
        if obj.get('IS_GEONODE_CAGE') or obj.get('IS_CUTTING_OBJ'):
            continue
        if not obj.get('CABINET_PART'):
            continue
        role = _role(obj)
        if any(word in role for word in SKIP_ROLE_WORDS):
            continue
        out.append(obj)
    return out


def _bounds(matrix, obj):
    pts = [matrix @ Vector(corner) for corner in obj.bound_box]
    return ([p.x for p in pts], [p.y for p in pts], [p.z for p in pts])


def box_depth(root):
    """The recess that puts the fronts (or the face frame) at the wall's
    face: the depth of the box behind them."""
    to_root = root.matrix_world.inverted_safe()
    depth = 0.0
    for part in _parts(root):
        if _role(part) in SIDE_ROLES:
            _xs, ys, _zs = _bounds(to_root @ part.matrix_world, part)
            depth = max(depth, -min(ys))
    if depth <= 0.0:
        depth = abs(root.dimensions.y)
    return depth


def opening(root, wall):
    """(x0, z0, x1, z1, reach) in wall space for the cabinet's opening,
    or None when nothing of it is behind the room face.

    Width comes from the box parts (a top that overhangs the box adds
    height but not width); height and reach from every part behind the
    face."""
    to_wall = wall.matrix_world.inverted_safe()
    x0 = x1 = z0 = z1 = None
    reach = 0.0
    for part in _parts(root):
        pxs, pys, pzs = _bounds(to_wall @ part.matrix_world, part)
        if max(pys) <= BEHIND:
            continue
        reach = max(reach, max(pys))
        z0 = min(pzs) if z0 is None else min(z0, min(pzs))
        z1 = max(pzs) if z1 is None else max(z1, max(pzs))
        if _role(part).endswith('TOP'):
            continue
        x0 = min(pxs) if x0 is None else min(x0, min(pxs))
        x1 = max(pxs) if x1 is None else max(x1, max(pxs))
    if x0 is None or x1 - x0 <= 0.0 or z1 - z0 <= 0.0:
        return None
    return x0, z0, x1, z1, reach


# ---------------------------------------------------------------------------
# The cutter
# ---------------------------------------------------------------------------
def _cut_range(reach, thickness):
    """(bottom, depth) of a wall cutter reaching ``reach`` into the wall."""
    margin = cutters.WALL_MARGIN
    if reach >= thickness - THROUGH_SLACK:
        reach = thickness + margin
    return -reach, reach + margin


def _set_cut_enabled(cutter, enabled):
    for _host, mod in cutters.hosts_of(cutter):
        if mod.show_viewport != enabled:
            mod.show_viewport = enabled
        if mod.show_render != enabled:
            mod.show_render = enabled


def sync(root, context=None):
    """Make the cabinet's wall opening match it. True if anything changed."""
    from . import countertop_common as ct
    cutter = cutter_of(root)
    wall = wall_of(root)
    if not is_recessed(root) or wall is None:
        if cutter is not None:
            cutters.remove(cutter)
            if CUTTER_KEY in root:
                del root[CUTTER_KEY]
            return True
        return False

    if cutter is not None and cutter.parent is not wall:
        cutters.remove(cutter)
        cutter = None

    shape = opening(root, wall)
    if shape is None:
        if cutter is not None:
            _set_cut_enabled(cutter, False)
        return False
    x0, z0, x1, z1, reach = shape
    bottom, depth = _cut_range(reach, wall_thickness(wall))
    points = [(x0, z0), (x1, z0), (x1, z1), (x0, z1)]

    if cutter is None:
        # Made in its wall's collection, wherever the context points.
        home = SimpleNamespace(collection=(wall.users_collection or
                                           [bpy.context.scene.collection])[0])
        cutter = cutters.create(home, wall, cutters.WALL, points,
                                bottom, depth, 0.0)
        if cutter is None:
            return False
        cutter.name = f"Recess - {root.name}"
        for _host, mod in cutters.hosts_of(cutter):
            mod.name = f"Cut - {cutter.name}"
        cutter[OWNER_KEY] = root
        root[CUTTER_KEY] = cutter
        return True

    old = [tuple(p) for p in ct.outline_of(cutter)]
    same = (len(old) == 4
            and all(abs(a - b) < 1e-6 for p, q in zip(old, points) for a, b in zip(p, q))
            and abs(float(cutter.get(ct.TOP_KEY, 0.0)) - bottom) < 1e-6
            and abs(float(cutter.get(ct.THICKNESS_KEY, 0.0)) - depth) < 1e-6)
    _set_cut_enabled(cutter, True)
    if same:
        return False
    cutter.matrix_parent_inverse.identity()
    cutter.matrix_basis = cutters.WALL_BASIS
    cutter[ct.TOP_KEY] = float(bottom)
    cutter[ct.THICKNESS_KEY] = float(depth)
    ct.set_outline(cutter, points)
    cutters.rebuild(cutter)
    return True


def set_recessed(root, depth, context=None):
    """Recess the cabinet ``depth`` behind its wall's room face and cut
    the wall for it. False when it is not on a wall."""
    wall = wall_of(root)
    if wall is None:
        return False
    _move_to_depth(root, wall, depth)
    root[RECESSED_KEY] = True
    bpy.context.view_layer.update()
    sync(root, context)
    return True


def clear_recessed(root, context=None):
    """Bring the cabinet back to the wall face and close the opening."""
    cutter = cutter_of(root)
    if cutter is not None:
        cutters.remove(cutter)
    for key in (RECESSED_KEY, CUTTER_KEY):
        if key in root:
            del root[key]
    wall = wall_of(root)
    if wall is not None:
        _move_to_depth(root, wall, 0.0)
    return True


def _move_to_depth(root, wall, depth):
    in_wall = _to_wall(wall, root)
    shift = depth - in_wall.translation.y
    if abs(shift) < 1e-7:
        return
    world_shift = wall.matrix_world.to_3x3() @ Vector((0.0, shift, 0.0))
    root.matrix_world = Matrix.Translation(world_shift) @ root.matrix_world


def remove_orphans():
    count = 0
    for obj in list(bpy.data.objects):
        if OWNER_KEY not in obj:
            continue
        owner = _owner(obj)
        if owner is None or not is_recessed(owner) or cutter_of(owner) is not obj:
            cutters.remove(obj)
            count += 1
    return count


def plan_notches(wall, thickness):
    """[(x0, x1, reach)] along ``wall``: where recessed cabinets go into
    it, how far back from the room face, for drawing the wall in plan.
    Overlapping openings (a stacked base and upper) merge, keeping the
    deeper reach."""
    from . import countertop_common as ct
    spans = []
    for child in wall.children:
        if OWNER_KEY not in child or not cutters.is_cutter(child):
            continue
        if not any(m.show_viewport for _h, m in cutters.hosts_of(child)):
            continue
        xs = [p[0] for p in ct.outline_of(child)]
        if not xs:
            continue
        reach = min(-float(child.get(ct.TOP_KEY, 0.0)), thickness)
        if reach > 0.0:
            spans.append([min(xs), max(xs), reach])
    spans.sort()
    merged = []
    for span in spans:
        if merged and span[0] <= merged[-1][1] + 1e-6:
            last = merged[-1]
            last[1] = max(last[1], span[1])
            last[2] = max(last[2], span[2])
        else:
            merged.append(span)
    return [tuple(m) for m in merged]


# ---------------------------------------------------------------------------
# Keeping openings matched
# ---------------------------------------------------------------------------
_pending = set()
_check_orphans = False
_timer_armed = False
_running = False


def flush_pending():
    global _running, _check_orphans
    names = list(_pending)
    _pending.clear()
    orphans = _check_orphans
    _check_orphans = False
    _running = True
    try:
        for name in names:
            root = bpy.data.objects.get(name)
            if root is None:
                orphans = True
                continue
            try:
                sync(root)
            except Exception:
                traceback.print_exc()
        if orphans:
            try:
                remove_orphans()
            except Exception:
                traceback.print_exc()
    finally:
        _running = False


def _transform_in_progress():
    wm = getattr(bpy.context, 'window_manager', None)
    for window in getattr(wm, 'windows', ()):
        for op in getattr(window, 'modal_operators', ()):
            if op.bl_idname.startswith('TRANSFORM_OT_'):
                return True
    return False


def _timer():
    global _timer_armed
    if _pending and _transform_in_progress():
        return 0.2
    _timer_armed = False
    flush_pending()
    return None


def _recessed_root_above(obj):
    depth = 0
    while obj is not None and depth < 12:
        if obj.get(RECESSED_KEY):
            return obj
        obj = obj.parent
        depth += 1
    return None


@persistent
def _on_depsgraph_update(scene, depsgraph):
    global _timer_armed, _check_orphans
    if _running:
        return
    for update in depsgraph.updates:
        data = update.id
        if isinstance(data, bpy.types.Collection):
            _check_orphans = True
            continue
        if not isinstance(data, bpy.types.Object):
            continue
        if not (update.is_updated_transform or update.is_updated_geometry):
            continue
        root = _recessed_root_above(data.original)
        if root is not None:
            _pending.add(root.name)
    if _check_orphans and not _any_recess_cutters():
        _check_orphans = False
    if (_pending or _check_orphans) and not _timer_armed:
        _timer_armed = True
        bpy.app.timers.register(_timer, first_interval=0.0)


def _any_recess_cutters():
    for obj in bpy.data.objects:
        if OWNER_KEY in obj:
            return True
    return False


@persistent
def _on_load_pre(*_args):
    global _timer_armed, _check_orphans
    _pending.clear()
    _check_orphans = False
    if _timer_armed and bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    _timer_armed = False


# ---------------------------------------------------------------------------
# Operator and menu
# ---------------------------------------------------------------------------
def _target_roots(context):
    roots = []
    for obj in [context.active_object] + list(context.selected_objects or ()):
        root = cabinet_root(obj)
        if root is not None and root not in roots:
            roots.append(root)
    return roots


class HOME_BUILDER_OT_recessed_cabinet(bpy.types.Operator):
    """Set the cabinet back into its wall and cut the wall opening for it"""
    bl_idname = "home_builder.recessed_cabinet"
    bl_label = "Recessed Cabinet"
    bl_options = {'REGISTER', 'UNDO'}

    recessed: bpy.props.BoolProperty(
        name="Recessed", default=True,
        description="Set the cabinet into the wall and cut the opening for it")
    recess_depth: bpy.props.FloatProperty(
        name="Recess Depth", subtype='DISTANCE', unit='LENGTH',
        min=0.0, soft_max=1.0, default=0.0,
        description="How far the back of the cabinet sits behind the face of the wall")

    @classmethod
    def poll(cls, context):
        roots = _target_roots(context)
        return any(wall_of(root) is not None for root in roots)

    def invoke(self, context, event):
        root = cabinet_root(context.active_object) or _target_roots(context)[0]
        if is_recessed(root):
            self.recessed = True
            self.recess_depth = max(0.0, recess_depth(root))
        else:
            self.recessed = True
            self.recess_depth = box_depth(root)
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'recessed')
        row = layout.row()
        row.enabled = self.recessed
        row.prop(self, 'recess_depth')

    def execute(self, context):
        done = 0
        for root in _target_roots(context):
            if wall_of(root) is None:
                continue
            if self.recessed:
                done += bool(set_recessed(root, self.recess_depth, context))
            else:
                done += bool(clear_recessed(root, context))
        if not done:
            self.report({'WARNING'}, "Place the cabinet on a wall first")
            return {'CANCELLED'}
        return {'FINISHED'}


def draw_menu_item(layout, context):
    roots = _target_roots(context)
    if not roots or wall_of(roots[0]) is None:
        return
    text = "Recessed..." if is_recessed(roots[0]) else "Recess Into Wall..."
    layout.operator(HOME_BUILDER_OT_recessed_cabinet.bl_idname, text=text)


def register():
    bpy.utils.register_class(HOME_BUILDER_OT_recessed_cabinet)
    if _on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    global _timer_armed
    if _on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph_update)
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    _timer_armed = False
    bpy.utils.unregister_class(HOME_BUILDER_OT_recessed_cabinet)
