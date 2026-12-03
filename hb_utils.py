import functools
import math
from contextlib import contextmanager

import bpy
from mathutils import Quaternion, Euler

# =============================================================================
# GEOMETRY NODE MODIFIER INPUT ACCESS (Blender 5.1 / 5.2 compatibility)
# =============================================================================
# Blender 5.2 moved geometry-node modifier inputs from ID properties
# (mod["Socket_2"]) to RNA (mod.properties.inputs.Socket_2.value). These
# helpers are the only place that knows both layouts, so call sites stay
# version-agnostic. A missing input raises KeyError on 5.1 and
# AttributeError on 5.2 - catch (KeyError, AttributeError) where needed,
# or use try_get_gn_input for a default instead.
GN_INPUTS_AS_RNA = bpy.app.version >= (5, 2, 0)


def get_gn_input(mod, identifier):
    """Read a geometry node modifier input value by socket identifier."""
    if GN_INPUTS_AS_RNA:
        return getattr(mod.properties.inputs, identifier).value
    return mod[identifier]


def set_gn_input(mod, identifier, value):
    """Write a geometry node modifier input value by socket identifier."""
    if GN_INPUTS_AS_RNA:
        getattr(mod.properties.inputs, identifier).value = value
    else:
        mod[identifier] = value


def try_get_gn_input(mod, identifier, default=None):
    """get_gn_input, returning default when the input is missing (or the
    identifier is empty / the socket has no value, e.g. Geometry)."""
    if not identifier:
        return default
    if GN_INPUTS_AS_RNA:
        item = getattr(mod.properties.inputs, identifier, None)
        return getattr(item, 'value', default) if item is not None else default
    return mod.get(identifier, default)


def gn_input_ui_ref(mod, identifier):
    """(owner, prop_name) pair for layout.prop() on a modifier input,
    or None when the input isn't drawable (missing / no value socket)."""
    if GN_INPUTS_AS_RNA:
        item = getattr(mod.properties.inputs, identifier, None)
        if item is None or not hasattr(item, 'value'):
            return None
        return item, 'value'
    if identifier not in mod.keys():
        return None
    return mod, '["%s"]' % identifier


def gn_input_data_path(mod, identifier):
    """Animatable data path (driver_add / path_resolve) for a geometry
    node modifier input value."""
    if GN_INPUTS_AS_RNA:
        return 'modifiers["%s"].properties.inputs.%s.value' % (mod.name, identifier)
    return 'modifiers["%s"]["%s"]' % (mod.name, identifier)


# =============================================================================
# BASE POINT HELPER FUNCTIONS
# =============================================================================

def get_cabinet_bp(obj):
    """Walk up the parent hierarchy to find the cabinet or part base point object.
    
    Finds objects with IS_FRAMELESS_CABINET_CAGE or IS_FRAMELESS_PRODUCT_CAGE markers.
    """
    if obj is None:
        return None
    if 'IS_FRAMELESS_CABINET_CAGE' in obj or 'IS_FRAMELESS_PRODUCT_CAGE' in obj:
        return obj
    if obj.parent:
        return get_cabinet_bp(obj.parent)
    return None


# A placed product sits ON a wall -- it is parented to one -- but it is
# not part of the wall. Anything walking a wall's children has to know
# where the wall stops and the things standing against it begin, or a
# cabinet gets treated as wall geometry. Two callers ask this now: the
# room dimension overlay (so selecting a cabinet does not label its wall)
# and the room collection sorter (so hiding a linked room's walls does
# not take its cabinets with them).
PRODUCT_ROOT_TAGS = (
    'IS_FACE_FRAME_CABINET_CAGE',
    'IS_FRAMELESS_CABINET_CAGE',
    'IS_CLOSET_STARTER_CAGE',
    'IS_APPLIANCE',
)


def is_product_root(obj, extra_tags=()):
    """True where ``obj`` is the root of a placed product."""
    if obj is None:
        return False
    return any(obj.get(tag) for tag in PRODUCT_ROOT_TAGS) or \
        any(obj.get(tag) for tag in extra_tags)


def get_product_bp(obj):
    """Walk up the parent hierarchy to find the part base point object.
    
    Only finds objects with IS_FRAMELESS_PRODUCT_CAGE marker (not cabinets).
    """
    if obj is None:
        return None
    if 'IS_FRAMELESS_PRODUCT_CAGE' in obj:
        return obj
    if obj.parent:
        return get_product_bp(obj.parent)
    return None


def get_bay_bp(obj):
    """Walk up the parent hierarchy to find the bay base point object."""
    if obj is None:
        return None
    if 'IS_FRAMELESS_BAY_CAGE' in obj:
        return obj
    if obj.parent:
        return get_bay_bp(obj.parent)
    return None


def get_opening_bp(obj):
    """Walk up the parent hierarchy to find the opening base point object."""
    if obj is None:
        return None
    if 'IS_FRAMELESS_OPENING_CAGE' in obj:
        return obj
    if obj.parent:
        return get_opening_bp(obj.parent)
    return None


def get_interior_bp(obj):
    """Walk up the parent hierarchy to find the interior base point object."""
    if obj is None:
        return None
    if 'IS_FRAMELESS_INTERIOR_CAGE' in obj:
        return obj
    if obj.parent:
        return get_interior_bp(obj.parent)
    return None


def is_hidden_interior_part(obj):
    """Whether a drawing shows this part as hidden lines: a cabinet's
    interior part, or a closet part standing behind a door."""
    if obj is None:
        return False
    if (obj.get('IS_FRAMELESS_INTERIOR_PART')
            or obj.get('IS_FACE_FRAME_INTERIOR_PART')):
        return True
    if not str(obj.get('hb_part_role') or '').startswith('CLOSET_'):
        return False
    try:
        from .product_libraries.closets import types_closets
        return types_closets.behind_door(obj)
    except Exception:
        return False


def interior_part_behind_front(obj):
    """Whether an interior part is hidden behind a real front. A face
    frame opening with no front (open shelving) leaves its shelves and
    nosing in view, so drawings must show them as visible lines. Walks
    up to the opening cage; defaults to True when none is found
    (frameless, closets), which keeps their behavior unchanged."""
    p = obj.parent if obj is not None else None
    while p is not None:
        if p.get('IS_FACE_FRAME_OPENING_CAGE'):
            ffo = getattr(p, 'face_frame_opening', None)
            ft = getattr(ffo, 'front_type', 'NONE') if ffo else 'NONE'
            return ft != 'NONE'
        p = p.parent
    return True


def get_interior_part_bp(obj):
    """Check if object is an interior part."""
    if obj is None:
        return None
    if 'IS_FRAMELESS_INTERIOR_PART' in obj:
        return obj
    return None


def get_interior_section_bp(obj):
    """Walk up the parent hierarchy to find the interior section base point object."""
    if obj is None:
        return None
    if 'IS_FRAMELESS_INTERIOR_SECTION' in obj:
        return obj
    if obj.parent:
        return get_interior_section_bp(obj.parent)
    return None

def get_appliance_bp(obj):
    """Walk up the parent hierarchy to find the appliance base point object."""
    if obj is None:
        return None
    if 'IS_APPLIANCE' in obj:
        return obj
    if obj.parent:
        return get_appliance_bp(obj.parent)
    return None


def get_wall_bp(obj):
    """Walk up the parent hierarchy to find the wall base point object."""
    if obj is None:
        return None
    if 'IS_WALL_BP' in obj:
        return obj
    if obj.parent:
        return get_wall_bp(obj.parent)
    return None


def _is_cage(obj):
    return any(k.startswith('IS_') and k.endswith('_CAGE') for k in obj.keys())


def ray_cast_past_cages(context, origin, direction, limit=32):
    """scene.ray_cast that looks through cages: the boxes the Cabinets,
    Bays and Openings selection modes show stand in front of the parts,
    and a click meant for a door would land on them. Returns the first
    part hit, or None."""
    depsgraph = context.evaluated_depsgraph_get()
    direction = direction.normalized()
    for _ in range(limit):
        hit, loc, _norm, _idx, obj, _mat = context.scene.ray_cast(
            depsgraph, origin, direction)
        if not hit or obj is None:
            return None
        if not _is_cage(obj):
            return obj
        origin = loc + direction * 0.0001
    return None


def delete_obj_and_children(obj):
    """Delete an object and all of its children recursively."""

    if obj is None:
        return
    
    # Collect all objects to delete (children first)
    objects_to_delete = []
    
    def collect_children(o):
        for child in o.children:
            collect_children(child)
        objects_to_delete.append(o)
    
    collect_children(obj)
    
    # Delete all collected objects
    for o in objects_to_delete:
        bpy.data.objects.remove(o, do_unlink=True)


# =============================================================================
# CHILDREN INDEX
# =============================================================================
# Object.children and Object.children_recursive are Python properties that
# scan every object in the file on each call (see Blender's _bpy_types.py),
# so a product rebuild that walks its part tree pays that scan thousands
# of times, and the price grows with every product in the file. Inside a
# children_index() scope both properties answer from one parent ->
# children map instead; outside a scope Blender's own properties are back.
#
# Keeping the map honest while the tree is being edited:
#   - objects created through new_object() (and the GeoNodeObject
#     creators, which use it) are noted and slotted under their parent on
#     the next lookup, in the same name order Blender keeps;
#   - a removed object stays in the map as a dead wrapper and is dropped
#     the next time its parent's list is read;
#   - an object moved from one parent to another is the one change the
#     map cannot see, so code that re-parents an existing object calls
#     note_parent_change() and the map is rebuilt on the next lookup;
#   - the object count is checked every so often: more new objects than
#     were noted means something created objects behind the map's back,
#     and it is rebuilt from scratch. (len(bpy.data.objects) walks the
#     whole list, so it is not asked on every lookup.)

class _ChildrenIndex:

    _COUNT_EVERY = 64           # lookups between object-count checks

    def __init__(self):
        self._kids = None       # parent -> [children], Blender's name order
        self._count = 0         # len(bpy.data.objects) at the last sync
        self._noted = []        # created since the last sync
        self._fresh = []        # noted objects still waiting for a parent
        self._lookups = 0       # since the last object-count check

    def invalidate(self):
        self._kids = None

    def note_new(self, obj):
        self._noted.append(obj)

    def _rebuild(self):
        kids = {}
        for obj in bpy.data.objects:
            parent = obj.parent
            if parent is not None:
                kids.setdefault(parent, []).append(obj)
        self._kids = kids
        self._count = len(bpy.data.objects)
        self._noted = []
        self._fresh = []
        self._lookups = 0

    def _insert(self, obj, parent):
        # bpy.data.objects is kept sorted case-insensitively by name, and
        # Object.children follows that order.
        siblings = self._kids.setdefault(parent, [])
        key = obj.name.lower()
        for i, sib in enumerate(siblings):
            try:
                if sib.name.lower() > key:
                    siblings.insert(i, obj)
                    return
            except ReferenceError:
                continue
        siblings.append(obj)

    def _place(self, objs):
        waiting = []
        for obj in objs:
            try:
                parent = obj.parent
            except ReferenceError:
                continue
            if parent is None:
                waiting.append(obj)
            else:
                self._insert(obj, parent)
        return waiting

    def _sync(self):
        if self._kids is None:
            self._rebuild()
            return
        self._lookups += 1
        if self._lookups >= self._COUNT_EVERY:
            self._lookups = 0
            count = len(bpy.data.objects)
            if count - self._count > len(self._noted):
                self._rebuild()
                return
            self._count = count
        if self._noted:
            noted, self._noted = self._noted, []
            self._fresh.extend(self._place(noted))
        if self._fresh:
            self._fresh = self._place(self._fresh)

    def _live_children(self, obj):
        siblings = self._kids.get(obj)
        if not siblings:
            return []
        live = []
        stale = False
        for child in siblings:
            try:
                parent = child.parent
            except ReferenceError:
                stale = True
                continue
            if parent == obj:
                live.append(child)
            else:
                stale = True
        if stale:
            if live:
                self._kids[obj] = live
            else:
                del self._kids[obj]
        return live

    def children(self, obj):
        self._sync()
        return tuple(self._live_children(obj))

    def children_recursive(self, obj):
        self._sync()
        out = []

        def walk(parent):
            for child in self._live_children(parent):
                out.append(child)
                walk(child)

        walk(obj)
        return out


_children_index = None
_children_index_depth = 0
_blender_children = None
_blender_children_recursive = None


def _indexed_children(self):
    return _children_index.children(self)


def _indexed_children_recursive(self):
    return _children_index.children_recursive(self)


@contextmanager
def children_index():
    """Answer Object.children / children_recursive from one parent map for
    the duration of the block. Nests; the outermost block owns the map."""
    global _children_index, _children_index_depth
    global _blender_children, _blender_children_recursive
    if _children_index_depth == 0:
        _children_index = _ChildrenIndex()
        _blender_children = bpy.types.Object.children
        _blender_children_recursive = bpy.types.Object.children_recursive
        bpy.types.Object.children = property(
            _indexed_children, doc=_blender_children.__doc__)
        bpy.types.Object.children_recursive = property(
            _indexed_children_recursive,
            doc=_blender_children_recursive.__doc__)
    _children_index_depth += 1
    try:
        yield
    finally:
        _children_index_depth -= 1
        if _children_index_depth == 0:
            bpy.types.Object.children = _blender_children
            bpy.types.Object.children_recursive = _blender_children_recursive
            _children_index = None


def with_children_index(fn):
    """Decorator form of children_index() for the rebuild entry points."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with children_index():
            return fn(*args, **kwargs)
    return wrapper


def new_object(name, data):
    """bpy.data.objects.new that the children index hears about."""
    obj = bpy.data.objects.new(name, data)
    if _children_index is not None:
        _children_index.note_new(obj)
    return obj


def note_new_object(obj):
    """Tell the children index about an object created some other way."""
    if _children_index is not None:
        _children_index.note_new(obj)


def note_parent_change():
    """Call after re-parenting an object that already existed."""
    if _children_index is not None:
        _children_index.invalidate()


def world_matrix(obj):
    """obj.matrix_world without waiting for the depsgraph.

    matrix_world only refreshes when the scene is evaluated, so reading
    it for an object placed or moved a moment ago returns where the
    object used to be - and forcing an evaluation just for that rebuilds
    the whole scene's relations, which grows with every object in the
    file. Composing the transform channels up the parent chain gives the
    same matrix for plain parenting. Objects with constraints (walls
    chained with Copy Location) keep their evaluated matrix: nothing
    places or moves those mid-operation.
    """
    if obj.constraints:
        return obj.matrix_world.copy()
    parent = obj.parent
    if parent is None:
        return obj.matrix_basis.copy()
    return world_matrix(parent) @ obj.matrix_parent_inverse @ obj.matrix_basis


def run_calc_fix(context, obj=None, passes=2):
    """
    Bring an object hierarchy up to date after a prompt or size edit.

    Cabinets and products solve their parts in Python, so the hierarchy is
    solved first. Anything still bound to a driver under it (parts from
    other product lines, or from an older file) is then settled the old
    way: Blender bug #133392 leaves grandchild drivers stale, so driven
    properties are touched and the frame is stepped to force a full
    re-evaluation.

    Args:
        context: Blender context
        obj: Optional object to update (updates all descendants)
             If None, updates all objects in the scene
        passes: Number of driver settle passes (default 2 for reliability)
    """
    if obj:
        objects_to_update = [obj] + list(obj.children_recursive)
    else:
        objects_to_update = list(context.scene.objects)

    try:
        from .product_libraries.frameless import solver_frameless
        solver_frameless.solve_roots(objects_to_update)
    except Exception:
        import traceback
        traceback.print_exc()

    # The solve can rebuild parts (interior items are wiped and remade),
    # so collect the hierarchy again rather than touch removed objects.
    try:
        if obj:
            objects_to_update = [obj] + list(obj.children_recursive)
        else:
            objects_to_update = list(context.scene.objects)
    except ReferenceError:
        # obj itself was one of the rebuilt parts.
        context.view_layer.update()
        return

    home_builder_calculators = []
    driven = False

    # Collect all calculators
    for o in objects_to_update:
        for calculator in o.home_builder.calculators:
            home_builder_calculators.append(calculator)
        if o.animation_data is not None and len(o.animation_data.drivers):
            driven = True

    if not driven:
        # Nothing left to settle: the solved values are already in place.
        context.view_layer.update()
        return

    # Run multiple passes to ensure all dependencies resolve
    for _ in range(passes):
        # Touch all objects and their modifiers
        for o in objects_to_update:
            # Touch location to mark transform dirty
            o.location = o.location
            # Touch geometry node modifiers to force recalc
            for mod in o.modifiers:
                if mod.type == 'NODES':
                    mod.show_viewport = mod.show_viewport

        # Calculate all calculators
        for calculator in home_builder_calculators:
            calculator.calculate()

        # Frame change forces complete driver reevaluation
        scene = context.scene
        current_frame = scene.frame_current
        scene.frame_set(current_frame + 1)
        scene.frame_set(current_frame)

        # Update depsgraph
        context.view_layer.update()

    # Force evaluated mesh read to ensure geometry nodes have processed
    depsgraph = context.evaluated_depsgraph_get()
    for o in objects_to_update:
        if o.type == 'MESH':
            try:
                o.evaluated_get(depsgraph)
            except:
                pass


def run_calc_fix_until_stable(context, obj=None, max_passes=5, tolerance=0.0001):
    """
    Run calc fix until dimensions stabilize or max passes reached.
    
    Args:
        context: Blender context
        obj: Optional object to update
        max_passes: Maximum number of passes before giving up
        tolerance: Tolerance for dimension comparison (in meters)
    
    Returns:
        Number of passes needed, or -1 if didn't stabilize
    """
    if obj:
        objects_to_update = [obj] + list(obj.children_recursive)
    else:
        objects_to_update = list(context.scene.objects)
    
    def get_dimensions_hash():
        """Get a hash of all object dimensions for comparison."""
        dims = []
        for o in objects_to_update:
            if o.type == 'MESH':
                dims.append((o.name, tuple(o.dimensions)))
        return dims
    
    previous_dims = None
    
    for pass_num in range(max_passes):
        run_calc_fix(context, obj, passes=1)
        current_dims = get_dimensions_hash()
        
        if previous_dims is not None:
            # Check if dimensions have stabilized
            stable = True
            for (name1, d1), (name2, d2) in zip(previous_dims, current_dims):
                for v1, v2 in zip(d1, d2):
                    if abs(v1 - v2) > tolerance:
                        stable = False
                        break
                if not stable:
                    break
            
            if stable:
                return pass_num + 1
        
        previous_dims = current_dims
    
    return -1  # Didn't stabilize

def add_driver_variables(driver,variables):
    for var in variables:
        new_var = driver.driver.variables.new()
        new_var.type = 'SINGLE_PROP'
        new_var.name = var.name
        new_var.targets[0].data_path = var.data_path
        new_var.targets[0].id = var.obj

# =============================================================================
# VIEW MANAGEMENT FUNCTIONS
# =============================================================================

def _mark_axis_view(r3d):
    """Tag an axis-aligned orthographic view as a real side view.

    Assigning view_rotation directly never sets this flag, so a scripted
    plan view used to stay locked in orthographic when orbited. With the
    flag set, leaving the view behaves like leaving a numpad view: the
    Auto Perspective preference (on by default) swaps to perspective.
    """
    try:
        r3d.is_orthographic_side_view = True
    except Exception:
        pass


# The six principal axis views, for recognizing a restored view that
# should behave like one (quaternion and its negation are the same
# rotation, so matches compare by |dot|).
_AXIS_VIEW_QUATS = tuple(
    Euler(angles).to_quaternion()
    for angles in ((0.0, 0.0, 0.0),
                   (math.pi, 0.0, 0.0),
                   (math.pi / 2, 0.0, 0.0),
                   (math.pi / 2, 0.0, math.pi),
                   (math.pi / 2, 0.0, math.pi / 2),
                   (math.pi / 2, 0.0, -math.pi / 2)))


def _is_axis_aligned(quat):
    return any(abs(quat.dot(ref)) > 0.99995 for ref in _AXIS_VIEW_QUATS)


def save_view_state(scene):
    """Save the current 3D view state to a scene's custom properties."""
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    r3d = space.region_3d
                    
                    # Store view location
                    scene['VIEW_LOCATION_X'] = r3d.view_location.x
                    scene['VIEW_LOCATION_Y'] = r3d.view_location.y
                    scene['VIEW_LOCATION_Z'] = r3d.view_location.z
                    
                    # Store view rotation (as quaternion)
                    scene['VIEW_ROTATION_W'] = r3d.view_rotation.w
                    scene['VIEW_ROTATION_X'] = r3d.view_rotation.x
                    scene['VIEW_ROTATION_Y'] = r3d.view_rotation.y
                    scene['VIEW_ROTATION_Z'] = r3d.view_rotation.z
                    
                    # Store view distance
                    scene['VIEW_DISTANCE'] = r3d.view_distance
                    
                    # Store view perspective mode
                    scene['VIEW_PERSPECTIVE'] = r3d.view_perspective

                    # Store viewport shading so layout views can switch to
                    # solid without losing the room scene's shading
                    scene['VIEW_SHADING_TYPE'] = space.shading.type
                    scene['VIEW_SHADING_COLOR_TYPE'] = space.shading.color_type
                    scene['VIEW_SHADING_XRAY'] = space.shading.show_xray

                    return True
    return False


def restore_view_state(scene):
    """Restore a saved view state from a scene's custom properties."""
    # Check if view state was saved
    if 'VIEW_LOCATION_X' not in scene:
        return False
    
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    r3d = space.region_3d
                    
                    # Restore view location
                    r3d.view_location.x = scene.get('VIEW_LOCATION_X', 0)
                    r3d.view_location.y = scene.get('VIEW_LOCATION_Y', 0)
                    r3d.view_location.z = scene.get('VIEW_LOCATION_Z', 0)
                    
                    # Restore view rotation
                    
                    r3d.view_rotation = Quaternion((
                        scene.get('VIEW_ROTATION_W', 1),
                        scene.get('VIEW_ROTATION_X', 0),
                        scene.get('VIEW_ROTATION_Y', 0),
                        scene.get('VIEW_ROTATION_Z', 0)
                    ))
                    
                    # Restore view distance
                    r3d.view_distance = scene.get('VIEW_DISTANCE', 10)
                    
                    # Restore view perspective
                    r3d.view_perspective = scene.get('VIEW_PERSPECTIVE', 'PERSP')

                    # A room coming back in an axis-aligned ortho view
                    # (its untouched plan view, typically) keeps acting
                    # like a real top view -- orbiting swaps to
                    # perspective. 2D layout and detail pages are left
                    # alone; they are meant to stay orthographic.
                    if (is_room_scene(scene)
                            and r3d.view_perspective == 'ORTHO'
                            and _is_axis_aligned(r3d.view_rotation)):
                        _mark_axis_view(r3d)

                    # Restore viewport shading if it was saved
                    if 'VIEW_SHADING_TYPE' in scene:
                        space.shading.type = scene['VIEW_SHADING_TYPE']
                        space.shading.color_type = scene.get('VIEW_SHADING_COLOR_TYPE', space.shading.color_type)
                        space.shading.show_xray = scene.get('VIEW_SHADING_XRAY', False)

                    return True
    return False


def set_camera_view():
    """Set the 3D viewport to camera view."""
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.region_3d.view_perspective = 'CAMERA'
                    return True
    return False


def frame_camera_view(area=None, scene=None):
    """Fit the camera frame to the 3D viewport (what Home does in camera
    view). The camera view's zoom and pan belong to the viewport, not the
    scene, so without this a page opens at whatever framing the last one
    was left at - off screen or tiny.

    The HUD panel pinned down the left side covers part of the viewport,
    so the frame is then shrunk and slid to sit centred in the part that
    is left (see _clear_camera_of_hud). ``area``: the 3D view to frame
    (default: the screen's first); ``scene``: whose render aspect the
    camera frame has (default: the active scene)."""
    if area is None:
        area = next((a for a in bpy.context.screen.areas
                     if a.type == 'VIEW_3D'), None)
    if area is None:
        return False
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    if region is None:
        return False
    with bpy.context.temp_override(area=area, region=region):
        bpy.ops.view3d.view_center_camera()
    try:
        _clear_camera_of_hud(area, region, scene or bpy.context.scene)
    except Exception as ex:
        print("Home Builder: camera fit ignored the HUD: %s" % ex)
    return True


def _cam_zoom_to_fac(zoom):
    # Blender's BKE_screen_view3d_zoom_to_fac.
    return ((math.sqrt(2.0) + zoom / 50.0) ** 2) / 4.0


def _cam_fac_to_zoom(fac):
    # Blender's BKE_screen_view3d_zoom_from_fac.
    return (math.sqrt(4.0 * fac) - math.sqrt(2.0)) * 50.0


def _clear_camera_of_hud(area, region, scene):
    """After view_center_camera: shrink the camera frame and slide it so it
    sits centred between the HUD's left inset and the right edge.

    view_center_camera fits the frame to the whole region (4px margin on
    the binding side) with the pan zeroed, so the frame's pixel size
    follows from the render aspect. Zoom scales it about the region
    centre; a pan of camdx moves the content 2 * winx * zoomfac * camdx
    px to the LEFT (Blender's camera-view pan).
    """
    from .operators import viewport_hud
    inset = viewport_hud.left_inset(bpy.context, area)
    if inset <= 0.0:
        return
    space = area.spaces.active
    r3d = space.region_3d
    render = scene.render
    aspect = ((render.resolution_x * render.pixel_aspect_x)
              / max(render.resolution_y * render.pixel_aspect_y, 1e-6))
    w, h = float(region.width), float(region.height)
    if w <= 0 or h <= 0:
        return
    if w / h > aspect:
        frame_h = h - 4.0
        frame_w = frame_h * aspect
    else:
        frame_w = w - 4.0
        frame_h = frame_w / aspect
    pad = 12.0 * bpy.context.preferences.view.ui_scale
    left = inset + pad
    avail_w = w - left - pad
    avail_h = h - 2.0 * pad
    if avail_w < 0.25 * w or frame_w <= 0 or frame_h <= 0:
        return
    k = min(1.0, avail_w / frame_w, avail_h / frame_h)
    fac = _cam_zoom_to_fac(r3d.view_camera_zoom) * k
    r3d.view_camera_zoom = max(-30.0, min(600.0, _cam_fac_to_zoom(fac)))
    fac = _cam_zoom_to_fac(r3d.view_camera_zoom)
    shift = (left + avail_w / 2.0) - w / 2.0
    r3d.view_camera_offset = (-shift / (2.0 * w * fac), 0.0)


def set_top_down_view():
    """Set the 3D viewport to top-down orthographic view."""
    
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.region_3d.view_perspective = 'ORTHO'
                    space.region_3d.view_rotation = Euler((0, 0, 0)).to_quaternion()
                    return True
    return False


def set_plan_view(distance=8.0):
    """Set the 3D viewport to a plan view centered on the origin.

    Unlike set_top_down_view this also resets the pan and zoom, for
    scenes that start out empty and so have nothing to frame, and drops
    back to solid shading to draw against. The solid color type is left
    alone - it is a scene setup preference.
    """
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.shading.type = 'SOLID'
                    r3d = space.region_3d
                    r3d.view_perspective = 'ORTHO'
                    r3d.view_rotation = Euler((0, 0, 0)).to_quaternion()
                    r3d.view_location = (0.0, 0.0, 0.0)
                    r3d.view_distance = distance
                    # A plan is a real top view: orbiting out of it swaps
                    # to perspective (per Auto Perspective) instead of
                    # leaving the room stuck in orthographic.
                    _mark_axis_view(r3d)
                    return True
    return False


def set_layout_shading():
    """Set the 3D viewport to solid shading for 2D layout and detail scenes."""
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.shading.type = 'SOLID'
                    space.shading.color_type = 'OBJECT'
                    space.shading.show_xray = False
                    # Keep viewport navigation from moving the page camera
                    space.lock_camera = False
                    return True
    return False


def frame_all_objects():
    """Frame all objects in the current scene in the 3D viewport."""
    # Select all objects temporarily
    original_selection = [obj for obj in bpy.context.selected_objects]
    original_active = bpy.context.view_layer.objects.active
    
    bpy.ops.object.select_all(action='DESELECT')
    
    has_objects = False
    for obj in bpy.context.scene.objects:
        if obj.type in ('MESH', 'CURVE', 'FONT', 'EMPTY'):
            obj.select_set(True)
            has_objects = True
    
    if has_objects:
        # Frame selected - need proper context with area AND region
        for area in bpy.context.screen.areas:
            if area.type == 'VIEW_3D':
                for region in area.regions:
                    if region.type == 'WINDOW':
                        with bpy.context.temp_override(area=area, region=region):
                            bpy.ops.view3d.view_selected()
                        break
                break
    
    # Restore selection
    bpy.ops.object.select_all(action='DESELECT')
    for obj in original_selection:
        if obj.name in bpy.context.scene.objects:
            obj.select_set(True)
    if original_active and original_active.name in bpy.context.scene.objects:
        bpy.context.view_layer.objects.active = original_active


def is_room_scene(scene):
    """Check if a scene is a room scene (not layout or detail)."""
    if scene.get('IS_LAYOUT_VIEW'):
        return False
    if scene.get('IS_DETAIL_VIEW'):
        return False
    if scene.get('IS_CROWN_DETAIL'):
        return False
    return True
