import bpy
import os
import math
from typing import Optional, Any
from . import units
from . import hb_utils
from . import hb_house

geometry_nodes_path = os.path.join(os.path.dirname(__file__),'geometry_nodes')
cabinet_part_modifiers_path = os.path.join(geometry_nodes_path,'CabinetPartModifiers')


# Cache of resolved input identifiers per geometry node group.
# Layout: { id(node_group): { input_name: identifier } }
#
# interface_update() syncs the modifier's input slots with the node group's
# interface and is what turns property writes into actual evaluation.
# Once we've called it for a given node group, the identifier for each
# input is stable for the group's lifetime, so subsequent writes can skip
# the call. interface_update is the dominant cost in set_input
# (~0.45ms/call); pure value writes are ~2000x faster.
_INPUT_IDENT_CACHE = {}


def _get_input_identifier(node_group, input_name):
    """Return the modifier-side identifier for input_name, caching across calls.

    On cache miss, runs interface_update so the modifier picks up the input
    and a stable identifier can be captured. Subsequent hits skip the call.
    """
    group_cache = _INPUT_IDENT_CACHE.get(id(node_group))
    if group_cache is not None:
        ident = group_cache.get(input_name)
        if ident is not None:
            return ident
    else:
        group_cache = {}
        _INPUT_IDENT_CACHE[id(node_group)] = group_cache

    if input_name not in node_group.interface.items_tree:
        raise ValueError(f"Input '{input_name}' not found in geometry node")

    node_group.interface_update(bpy.context)
    ident = node_group.interface.items_tree[input_name].identifier
    group_cache[input_name] = ident
    return ident


def _invalidate_input_cache(node_group):
    """Drop cached identifiers for a node group (used on schema mismatch)."""
    _INPUT_IDENT_CACHE.pop(id(node_group), None)


def _gn_input_data_path(mod, identifier):
    """Animatable data path for a geometry node modifier input value
    (version-dependent - see hb_utils.gn_input_data_path)."""
    return hb_utils.gn_input_data_path(mod, identifier)


class Variable():

    obj = None
    data_path = ""
    name = ""

    def __init__(self,obj,data_path,name):
        self.obj = obj
        self.data_path = data_path
        self.name = name


class GeoNodeObject:

    obj = None

    def __init__(self,obj: Optional[bpy.types.Object] = None):
        if obj:
            self.obj = obj

    def create(self,geo_node_name, name):
        """Load a geometry node group and create an object with it"""
        if geo_node_name not in bpy.data.node_groups:
            file_path = os.path.join(geometry_nodes_path, geo_node_name + '.blend')
            with bpy.data.libraries.load(file_path) as (data_from, data_to):
                data_to.node_groups = [geo_node_name]
        
        geo_node_group = bpy.data.node_groups[geo_node_name]
        mesh = bpy.data.meshes.new(name)
        self.obj = hb_utils.new_object(name, mesh)
        
        # Add geometry nodes modifier
        mod = self.obj.modifiers.new(name=geo_node_name, type='NODES')
        mod.node_group = geo_node_group
        
        # Add custom properties to the object
        self.obj.home_builder.mod_name = mod.name
        # Link object to scene collection
        bpy.context.scene.collection.objects.link(self.obj)

    def create_curve(self,geo_node_name, name):
        hb_props = bpy.context.window_manager.home_builder
        add_on_prefs = hb_props.get_user_preferences(bpy.context)           
        """Load a geometry node group and create an object with it"""
        if geo_node_name not in bpy.data.node_groups:
            file_path = os.path.join(geometry_nodes_path, geo_node_name + '.blend')
            with bpy.data.libraries.load(file_path) as (data_from, data_to):
                data_to.node_groups = [geo_node_name]
        
        geo_node_group = bpy.data.node_groups[geo_node_name]
        curve = bpy.data.curves.new('Dimension','CURVE')
        spline = curve.splines.new('POLY')
        spline.points.add(1)
        self.obj = hb_utils.new_object('Dimension',curve)
        
        # Add geometry nodes modifier
        mod = self.obj.modifiers.new(name=geo_node_name, type='NODES')
        mod.node_group = geo_node_group
        
        # Add custom properties to the object
        self.obj.home_builder.mod_name = mod.name
        self.obj.color = add_on_prefs.annotation_color
        # Link object to scene collection
        bpy.context.scene.collection.objects.link(self.obj)

    def add_empty(self,obj_name):
        obj = hb_utils.new_object(obj_name,None)
        obj.empty_display_size = 0
        obj.parent = self.obj
        bpy.context.scene.collection.objects.link(obj)
        return obj

    def add_property(self,name,type,value,combobox_items=[]):
        self.obj.home_builder.add_property(name,type,value,combobox_items)

    def draw_prop(self, layout, prop_name, text=None):
        """Draw a custom property in the UI if it exists on the object.
        
        Args:
            layout: The Blender UI layout to draw into
            prop_name: Name of the custom property
            text: Display label. None uses prop_name, "" hides label.
        """
        if prop_name in self.obj:
            display_text = prop_name if text is None else text
            layout.prop(self.obj, '["' + prop_name + '"]', text=display_text)

    def set_property(self, prop_name, value):
        """Set a property value.
        
        Args:
            prop_name: Name of the property
            value: Value to set
        """
        self.obj[prop_name] = value

    def get_property(self, prop_name, default=None):
        """Get a property value.
        
        Args:
            prop_name: Name of the property
            default: Default value if property doesn't exist
            
        Returns:
            The property value or default
        """
        return self.obj.get(prop_name, default)

    def var_prop(self, prop_name, name):
        """Get a variable from a property"""
        return Variable(self.obj,'["' + prop_name + '"]',name)

    def var_input(self, input_name, name):
        """Safely set geometry node input value
        
        Args:
            input_name: Name of the input parameter
            Name: Name of the variable
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not hasattr(self.obj, 'home_builder') or not self.obj.home_builder.mod_name:
            raise ValueError("Object does not have geometry node modifier")
        
        try:
            mod = self.obj.modifiers[self.obj.home_builder.mod_name]
        except KeyError:
            raise ValueError(f"Modifier '{self.obj.home_builder.mod_name}' not found on object")
        
        if not mod.node_group:
            raise ValueError("Geometry node modifier has no node group")
        
        if input_name not in mod.node_group.interface.items_tree:
            raise ValueError(f"Input '{input_name}' not found in geometry node")
        
        node_input = mod.node_group.interface.items_tree[input_name]
        data_path = _gn_input_data_path(mod, node_input.identifier)
        return Variable(self.obj.id_data,data_path,name)

    def var_location(self,name,axis):
        data_path = 'location.' + axis
        return Variable(self.obj.id_data,data_path,name)

    def var_rotation(self,name,axis):
        data_path = 'rotation_euler.' + axis
        return Variable(self.obj.id_data,data_path,name)

    def var_hide(self,name):
        data_path = 'hide_viewport'
        return Variable(self.obj.id_data,data_path,name)

    def driver_location(self,axis,expression,variables=[]):
        if axis == 'x':
            index = 0
        elif axis == 'y':
            index = 1
        elif axis == 'z':
            index = 2

        driver = self.obj.driver_add('location',index)
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def driver_rotation(self,axis,expression,variables=[]):
        if axis == 'x':
            index = 0
        elif axis == 'y':
            index = 1
        elif axis == 'z':
            index = 2

        driver = self.obj.driver_add('rotation_euler',index)
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def driver_hide(self,expression,variables=[]):
        driver = self.obj.driver_add('hide_viewport')
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression
        driver = self.obj.driver_add('hide_render')
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def driver_input(self, input_name, expression, variables=[]):
        """Safely add driver to input
        
        Args:
            obj: Blender object with geometry node modifier
            input_name: Name of the input parameter
            value: Value to set
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not hasattr(self.obj, 'home_builder') or not self.obj.home_builder.mod_name:
            raise ValueError("Object does not have geometry node modifier")
        
        try:
            mod = self.obj.modifiers[self.obj.home_builder.mod_name]
        except KeyError:
            raise ValueError(f"Modifier '{self.obj.home_builder.mod_name}' not found on object")
        
        if not mod.node_group:
            raise ValueError("Geometry node modifier has no node group")
        
        if input_name not in mod.node_group.interface.items_tree:
            print("MOD",mod)
            raise ValueError(f"Input '{input_name}' not found in geometry node")
        
        node_input = mod.node_group.interface.items_tree[input_name]
        driver = self.obj.driver_add(_gn_input_data_path(mod, node_input.identifier))
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def driver_prop(self, prop_name, expression, variables=[]):
        """Add driver to Blender Property
        
        Args:
            prop_name: Name of the property
            expression: Expression to set
            variables: Variables to use in the expression
            
        """

        driver = self.obj.driver_add(f'["{prop_name}"]')
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def draw_input(self, layout, input_name, text, icon=''):
        """Safely draw a geometry node input value
        
        Args:
            layout: Layout to draw the input value
            name: Name of the input parameter
            text: Text to display
            icon: Icon to display
            input_name: Name of the input parameter
            value: Value to set
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not hasattr(self.obj, 'home_builder') or not self.obj.home_builder.mod_name:
            raise ValueError("Object does not have geometry node modifier")
        
        try:
            mod = self.obj.modifiers[self.obj.home_builder.mod_name]
        except KeyError:
            raise ValueError(f"Modifier '{self.obj.home_builder.mod_name}' not found on object")
        
        if not mod.node_group:
            raise ValueError("Geometry node modifier has no node group")
        
        if input_name not in mod.node_group.interface.items_tree:
            raise ValueError(f"Input '{input_name}' not found in geometry node")
        
        node_input = mod.node_group.interface.items_tree[input_name]
        ui_ref = hb_utils.gn_input_ui_ref(mod, node_input.identifier)
        if ui_ref is None:
            return
        if icon == '':
            layout.prop(ui_ref[0],ui_ref[1],text=text)
        else:
            layout.prop(ui_ref[0],ui_ref[1],text=text,icon=icon)

    def set_input(self, input_name, value):
        """Safely set geometry node input value
        
        Args:
            obj: Blender object with geometry node modifier
            input_name: Name of the input parameter
            value: Value to set
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not hasattr(self.obj, 'home_builder') or not self.obj.home_builder.mod_name:
            raise ValueError("Object does not have geometry node modifier")
        
        try:
            mod = self.obj.modifiers[self.obj.home_builder.mod_name]
        except KeyError:
            raise ValueError(f"Modifier '{self.obj.home_builder.mod_name}' not found on object")
        
        if not mod.node_group:
            raise ValueError("Geometry node modifier has no node group")

        ident = _get_input_identifier(mod.node_group, input_name)
        try:
            hb_utils.set_gn_input(mod, ident, value)
        except (KeyError, AttributeError):
            # Cached identifier no longer present on the modifier - schema
            # changed since we cached. Force a fresh interface_update and retry.
            _invalidate_input_cache(mod.node_group)
            ident = _get_input_identifier(mod.node_group, input_name)
            hb_utils.set_gn_input(mod, ident, value)
        # Writing a modifier input via Python doesn't reliably tag the owning
        # object for depsgraph re-evaluation - interface_update used to do that
        # as a side effect. update_tag() is ~40x cheaper and restores live
        # geometry updates after a value change.
        self.obj.update_tag()

    def get_input(self,input_name):
        """Safely get geometry node input value
        
        Args:
            obj: Blender object with geometry node modifier
            input_name: Name of the input parameter
            value: Value to set
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not hasattr(self.obj, 'home_builder') or not self.obj.home_builder.mod_name:
            raise ValueError("Object does not have geometry node modifier")
        
        try:
            mod = self.obj.modifiers[self.obj.home_builder.mod_name]
        except KeyError:
            raise ValueError(f"Modifier '{self.obj.home_builder.mod_name}' not found on object")
        
        if not mod.node_group:
            raise ValueError("Geometry node modifier has no node group")

        ident = _get_input_identifier(mod.node_group, input_name)
        try:
            return hb_utils.get_gn_input(mod, ident)
        except (KeyError, AttributeError):
            _invalidate_input_cache(mod.node_group)
            ident = _get_input_identifier(mod.node_group, input_name)
            return hb_utils.get_gn_input(mod, ident)

    def has_input(self, input_name):
        """Check if a geometry node input exists.
        
        Args:
            input_name: Name of the input parameter to check
            
        Returns:
            True if the input exists, False otherwise
        """
        if not hasattr(self.obj, 'home_builder') or not self.obj.home_builder.mod_name:
            return False
        
        mod = self.obj.modifiers.get(self.obj.home_builder.mod_name)
        if not mod or not mod.node_group:
            return False
        
        return input_name in mod.node_group.interface.items_tree

    def has_modifier(self):
        """Check if this object still has its geometry node modifier.

        Returns False if the modifier has been applied (baked to mesh) or is
        otherwise missing. Callers that want to set_input/get_input on a wall
        or cabinet should guard with this so applied/static objects are
        skipped cleanly instead of raising.

        Returns:
            True if the tracked geometry node modifier exists, False otherwise.
        """
        if self.obj is None:
            return False
        if not hasattr(self.obj, 'home_builder') or not self.obj.home_builder.mod_name:
            return False
        mod = self.obj.modifiers.get(self.obj.home_builder.mod_name)
        if not mod or not mod.node_group:
            return False
        return True


WALL_EXTENSION_INPUTS = ('Left Extension', 'Right Extension')


def ensure_wall_extensions(node_group):
    """Give a GeoNodeWall node group its Left/Right Extension inputs.

    An extension moves a wall end's vertices along the wall (the start
    backwards, the end forwards) before the end angle shears the far
    corner, so a junction can trim or extend a wall without moving its
    origin - which would drag every door and cabinet parented to it.

    Patched in at runtime rather than saved into GeoNodeWall.blend, so a
    file made before the inputs existed gets them on load too. Returns
    True when the group was changed."""
    if node_group is None or node_group.library is not None:
        return False
    nodes, links = node_group.nodes, node_group.links
    iface = node_group.interface
    if 'Left Extension' in iface.items_tree:
        if 'Left Extension' in nodes and 'Right Extension' in nodes:
            return False
        # Sockets without their nodes: an earlier patch stopped part way.
        # Take the sockets off and patch again.
        for name in WALL_EXTENSION_INPUTS:
            item = iface.items_tree.get(name)
            if item is not None:
                iface.remove(item)
    if 'Length' not in iface.items_tree:
        return False
    target = nodes.get('Set Position.001')
    if target is None:
        return False
    feed = next((l for l in links
                 if l.to_node == target and l.to_socket.name == 'Geometry'), None)
    if feed is None:
        return False

    after = iface.items_tree.get('Right Angle')
    for name in WALL_EXTENSION_INPUTS:
        item = iface.new_socket(name=name, in_out='INPUT',
                                socket_type='NodeSocketFloat')
        if after is not None:
            iface.move(item, after.position + 1)
            after = item

    x0 = target.location.x - 600
    y0 = target.location.y - 400
    gi = nodes.new('NodeGroupInput')
    gi.location = (x0, y0)
    pos = nodes.new('GeometryNodeInputPosition')
    pos.location = (x0, y0 - 180)
    sep = nodes.new('ShaderNodeSeparateXYZ')
    sep.location = (x0 + 180, y0 - 180)
    half = nodes.new('ShaderNodeMath')
    half.operation = 'MULTIPLY'
    half.inputs[1].default_value = 0.5
    half.location = (x0 + 180, y0)
    is_start = nodes.new('FunctionNodeCompare')
    is_start.data_type = 'FLOAT'
    is_start.operation = 'LESS_THAN'
    is_start.location = (x0 + 360, y0)
    back = nodes.new('ShaderNodeMath')
    back.operation = 'MULTIPLY'
    back.inputs[1].default_value = -1.0
    back.location = (x0 + 180, y0 + 180)
    left_vec = nodes.new('ShaderNodeCombineXYZ')
    left_vec.location = (x0 + 360, y0 + 180)
    right_vec = nodes.new('ShaderNodeCombineXYZ')
    right_vec.location = (x0 + 360, y0 + 340)
    not_start = nodes.new('FunctionNodeBooleanMath')
    not_start.operation = 'NOT'
    not_start.location = (x0 + 540, y0)
    move_left = nodes.new('GeometryNodeSetPosition')
    move_left.name = move_left.label = 'Left Extension'
    move_left.location = (x0 + 540, y0 + 260)
    move_right = nodes.new('GeometryNodeSetPosition')
    move_right.name = move_right.label = 'Right Extension'
    move_right.location = (x0 + 720, y0 + 260)

    links.new(gi.outputs['Length'], half.inputs[0])
    links.new(pos.outputs['Position'], sep.inputs[0])
    links.new(sep.outputs['X'], is_start.inputs[0])
    links.new(half.outputs[0], is_start.inputs[1])
    links.new(gi.outputs['Left Extension'], back.inputs[0])
    links.new(back.outputs[0], left_vec.inputs['X'])
    links.new(gi.outputs['Right Extension'], right_vec.inputs['X'])
    links.new(is_start.outputs['Result'], not_start.inputs[0])

    # The extensions go in before the angle shears, while every vertex
    # still sits exactly at x = 0 or x = Length.
    src = feed.from_socket
    links.remove(feed)
    links.new(src, move_left.inputs['Geometry'])
    links.new(is_start.outputs['Result'], move_left.inputs['Selection'])
    links.new(left_vec.outputs[0], move_left.inputs['Offset'])
    links.new(move_left.outputs['Geometry'], move_right.inputs['Geometry'])
    links.new(not_start.outputs[0], move_right.inputs['Selection'])
    links.new(right_vec.outputs[0], move_right.inputs['Offset'])
    links.new(move_right.outputs['Geometry'], target.inputs['Geometry'])
    return True


WALL_ARC_INPUT = 'Arc Angle'
WALL_ARC_STEP = math.radians(6.0)      # about one facet per 6 degrees of arc


def ensure_wall_arc(node_group):
    """Give a GeoNodeWall node group its Arc Angle input.

    The wall is built straight as ever - extensions, end angles, slope,
    UVs - and then, only when the angle isn't zero, subdivided and bent
    so its reference line runs on a circular arc through (0, 0) and
    (Length, 0). Length stays the CHORD: the wall's end, its obj_x and
    everything chained to it don't move. Positive angles bow the wall
    away from its body (to -Y: into the room, as rooms are drawn with the
    thickness outside), negative towards it. The body keeps its
    thickness radially, and x is spread evenly along the arc, so the end
    tangents turn -angle/2 at the start and +angle/2 at the end.

    Patched in at runtime like the extensions. Returns True when the
    group was changed."""
    if node_group is None or node_group.library is not None:
        return False
    nodes, links = node_group.nodes, node_group.links
    iface = node_group.interface
    if WALL_ARC_INPUT in iface.items_tree:
        if 'Arc Bend' in nodes:
            return False
        iface.remove(iface.items_tree[WALL_ARC_INPUT])
    if 'Length' not in iface.items_tree:
        return False
    out = next((n for n in nodes if n.bl_idname == 'NodeGroupOutput'), None)
    feed = next((l for l in links if out is not None and l.to_node == out
                 and l.to_socket.name == 'Geometry'), None)
    if feed is None:
        return False

    item = iface.new_socket(name=WALL_ARC_INPUT, in_out='INPUT',
                            socket_type='NodeSocketFloat')
    item.subtype = 'ANGLE'
    after = iface.items_tree.get('Right Extension') or iface.items_tree.get('Right Angle')
    if after is not None:
        iface.move(item, after.position + 1)

    x0, y0 = out.location.x - 1400, out.location.y - 500
    col = [0]

    def node(kind, **props):
        n = nodes.new(kind)
        for k, v in props.items():
            setattr(n, k, v)
        n.location = (x0 + 160 * (col[0] // 4), y0 - 160 * (col[0] % 4))
        col[0] += 1
        return n

    def math_node(op, a, b=None):
        n = node('ShaderNodeMath', operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = float(v)
            else:
                links.new(v, n.inputs[i])
        return n.outputs[0]

    gi = node('NodeGroupInput')
    length, theta = gi.outputs['Length'], gi.outputs[WALL_ARC_INPUT]
    pos = node('GeometryNodeInputPosition')
    sep = node('ShaderNodeSeparateXYZ')
    links.new(pos.outputs[0], sep.inputs[0])

    half = math_node('MULTIPLY', theta, 0.5)
    sin_h = math_node('SINE', half)
    cos_h = math_node('COSINE', half)
    radius = math_node('DIVIDE', length, math_node('MULTIPLY', sin_h, 2.0))
    cy = math_node('MULTIPLY', radius, cos_h)
    frac = math_node('SUBTRACT', math_node('DIVIDE', sep.outputs['X'], length), 0.5)
    phi = math_node('MULTIPLY', theta, frac)
    r = math_node('SUBTRACT', radius, sep.outputs['Y'])
    bx = math_node('ADD', math_node('MULTIPLY', length, 0.5),
                   math_node('MULTIPLY', r, math_node('SINE', phi)))
    by = math_node('SUBTRACT', cy, math_node('MULTIPLY', r, math_node('COSINE', phi)))
    comb = node('ShaderNodeCombineXYZ')
    links.new(bx, comb.inputs['X'])
    links.new(by, comb.inputs['Y'])
    links.new(sep.outputs['Z'], comb.inputs['Z'])

    # Facets: 2^level along the arc, about one per WALL_ARC_STEP. Subdivide
    # splits every face, so the level stays low (5 = 6144 faces at most).
    abs_t = math_node('ABSOLUTE', theta)
    level = math_node('ROUND', math_node('LOGARITHM',
                                        math_node('DIVIDE', abs_t, WALL_ARC_STEP), 2.0))
    level = math_node('MINIMUM', math_node('MAXIMUM', level, 1.0), 5.0)
    curved = node('FunctionNodeCompare', data_type='FLOAT', operation='GREATER_THAN')
    links.new(abs_t, curved.inputs[0])
    curved.inputs[1].default_value = 1e-5

    sub = node('GeometryNodeSubdivideMesh')
    links.new(level, sub.inputs['Level'])
    bend = node('GeometryNodeSetPosition')
    bend.name = bend.label = 'Arc Bend'
    links.new(comb.outputs[0], bend.inputs['Position'])
    switch = node('GeometryNodeSwitch', input_type='GEOMETRY')
    switch.name = switch.label = 'Arc Switch'

    src = feed.from_socket
    links.remove(feed)
    links.new(src, sub.inputs['Mesh'])
    links.new(sub.outputs['Mesh'], bend.inputs['Geometry'])
    links.new(src, switch.inputs['False'])
    links.new(bend.outputs['Geometry'], switch.inputs['True'])
    links.new(curved.outputs['Result'], switch.inputs['Switch'])
    links.new(switch.outputs[0], out.inputs['Geometry'])
    return True


def wall_arc_angle(obj):
    """A wall object's arc angle (radians), 0.0 for a straight wall or
    one whose node predates the input."""
    if obj is None or not obj.get('IS_WALL_BP'):
        return 0.0
    try:
        node = GeoNodeObject(obj)
        if not node.has_input(WALL_ARC_INPUT):
            return 0.0
        return float(node.get_input(WALL_ARC_INPUT))
    except Exception:
        return 0.0


def is_curved_wall(obj):
    return abs(wall_arc_angle(obj)) > 1e-5


def wall_point(obj, x, y=0.0, z=0.0):
    """World point of (x, y, z) in a wall's own straight frame - x along
    it, y into its thickness - bent onto its arc when it is curved. The
    same as matrix_world @ (x, y, z) for a straight wall."""
    from mathutils import Vector
    arc = wall_arc_angle(obj)
    if abs(arc) > 1e-5:
        from . import hb_wall_graph
        length = GeoNodeObject(obj).get_input('Length')
        x, y = hb_wall_graph.bend(x, y, length, arc)
    return obj.matrix_world @ Vector((x, y, z))


def wall_face_points(obj, y=0.0, z=0.0):
    """World points along a wall's face at depth y, end to end: its two
    ends for a straight wall, one per arc piece (hb_wall_graph.ARC_PIECE)
    along a curved one."""
    from . import hb_wall_graph
    length = GeoNodeObject(obj).get_input('Length')
    arc = wall_arc_angle(obj)
    n = max(1, math.ceil(abs(arc) / hb_wall_graph.ARC_PIECE)) if abs(arc) > 1e-5 else 1
    return [wall_point(obj, length * k / n, y, z) for k in range(n + 1)]


def ensure_all_wall_extensions():
    """Patch every wall node group in the file (called on load)."""
    changed = False
    for ng in bpy.data.node_groups:
        if ng.name.startswith('GeoNodeWall') and ng.bl_idname == 'GeometryNodeTree':
            try:
                changed |= ensure_wall_extensions(ng)
                changed |= ensure_wall_arc(ng)
            except Exception:
                # One odd group must not stop the file loading
                import traceback
                traceback.print_exc()
    return changed


class GeoNodeWall(GeoNodeObject):

    obj_x = None

    def __init__(self,obj=None):
        super().__init__(obj)
        if obj:
            self.obj = obj
            for child in obj.children:
                if child.get('obj_x'):
                    self.obj_x = child
                    break

    def create(self,name):
        super().create('GeoNodeWall',name)
        mod = self.obj.modifiers.get(self.obj.home_builder.mod_name)
        if mod is not None:
            ensure_wall_extensions(mod.node_group)
            ensure_wall_arc(mod.node_group)
        hb_props = bpy.context.window_manager.home_builder
        add_on_prefs = hb_props.get_user_preferences(bpy.context)        
        self.obj['IS_WALL_BP'] = True
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_wall_commands'
        self.obj.color = add_on_prefs.wall_color

        length = self.var_input('Length', 'length')

        #Create a object to store the wall length used for constraints
        self.obj_x = hb_utils.new_object("obj_x",None)
        self.obj_x.empty_display_size = 0.0      # a helper: drawn as nothing
        self.obj_x.location = (0,0,0)
        self.obj_x.parent = self.obj
        self.obj_x["obj_x"] = True        
        self.obj_x.lock_location = (False,True,True)       
        self.obj_x.lock_rotation = (True,True,True) 
        bpy.context.scene.collection.objects.link(self.obj_x)

        driver = self.obj_x.driver_add('location',0)
        hb_utils.add_driver_variables(driver,[length])
        driver.driver.expression = 'length'

    def assign_materials(self,context):
        if not context.scene.home_builder.wall_material:
            #TODO: GET MATERIAL
            pass
        mat = context.scene.home_builder.wall_material
        self.set_input("Top Surface",mat)
        self.set_input("Bottom Surface",mat)
        self.set_input("Left Surface",mat)
        self.set_input("Right Surface",mat)
        self.set_input("Front Surface",mat)
        self.set_input("Back Surface",mat)

    def connect_to_wall(self,wall):
        constraint = self.obj.constraints.new('COPY_LOCATION')
        constraint.target = wall.obj_x

        wall.obj_x.home_builder.connected_object = self.obj

    def arc_angle(self):
        """The wall's arc (radians, 0 = straight); see ensure_wall_arc."""
        return wall_arc_angle(self.obj)

    def get_connected_wall(self, direction='left', include_loop_seam=False):
        """
        Get the wall connected to this wall on the left or right side.
        
        Args:
            direction: 'left' for wall at start point, 'right' for wall at end point
            include_loop_seam: also find the neighbor across a closed
                room's closure seam. The COPY_LOCATION constraint chain is
                directional and never crosses the seam (the first-drawn
                anchor wall carries no constraint to the last-drawn wall),
                so the constraint walk reports None there even though the
                walls genuinely meet. Corner-aware placement wants the true
                geometric neighbor; chain WALKERS should leave this off or
                a closed loop never terminates.
            
        Returns:
            GeoNodeWall or None
        """
        if direction == 'left':
            # Left connection: this wall has a COPY_LOCATION constraint
            # targeting the obj_x of the previous wall
            for con in self.obj.constraints:
                if con.type == 'COPY_LOCATION':
                    target = con.target
                    if target and target.parent and 'IS_WALL_BP' in target.parent:
                        return GeoNodeWall(target.parent)
        elif direction == 'right':
            # Right connection: find any wall that has a COPY_LOCATION constraint
            # targeting our obj_x
            for obj in bpy.data.objects:
                if 'IS_WALL_BP' in obj and obj != self.obj:
                    for con in obj.constraints:
                        if con.type == 'COPY_LOCATION' and con.target == self.obj_x:
                            return GeoNodeWall(obj)
        if include_loop_seam:
            return self._geometric_neighbor(direction)
        return None

    def _geometric_neighbor(self, direction='left'):
        """Neighboring wall by endpoint coincidence - the same
        end-to-start rule wall-chain detection uses (0.01 m tolerance,
        world XY). Closes the constraint chain's closure-seam blind spot;
        also bridges rooms that merely share a corner point, which is the
        right answer for corner-aware placement."""
        tol = 0.01

        def endpoints(obj, length):
            t = obj.matrix_world.translation
            rot = obj.matrix_world.to_euler().z
            return (t.x, t.y,
                    t.x + math.cos(rot) * length,
                    t.y + math.sin(rot) * length)

        try:
            sx, sy, ex, ey = endpoints(self.obj, self.get_input('Length'))
        except Exception:
            return None
        for obj in bpy.data.objects:
            if 'IS_WALL_BP' not in obj or obj == self.obj:
                continue
            if not hb_house.same_level(obj, self.obj):
                continue
            other = GeoNodeWall(obj)
            if not other.has_modifier():
                continue
            try:
                osx, osy, oex, oey = endpoints(obj, other.get_input('Length'))
            except Exception:
                continue
            if direction == 'left':
                # Their end at our start
                if math.hypot(oex - sx, oey - sy) < tol:
                    return other
            else:
                # Their start at our end
                if math.hypot(osx - ex, osy - ey) < tol:
                    return other
        return None

class GeoNodeCage(GeoNodeObject):

    def create(self,name):
        super().create('GeoNodeCage',name) 
        self.obj['IS_GEONODE_CAGE'] = True
        self.obj.display.show_shadows = False
        self.obj.display_type = 'WIRE'
        self.obj.color = (0,0,0,1)
        self.obj.visible_camera = False
        self.obj.visible_shadow = False
        self.obj.hide_render = True
        self.obj.hide_probe_volume = False
        self.obj.hide_probe_sphere = False
        self.obj.hide_probe_plane = False


class GeoNodeRectangle(GeoNodeObject):

    def create(self,name):
        super().create('GeoNodeRectangle',name)
        self.obj.color = (0,0,0,1)
        self.set_input("Dim X", 1)
        self.set_input("Dim Y", 1)
        self.set_input("Line Thickness", .001)


class GeoNodeCutpart(GeoNodeObject):

    def create(self,name):
        super().create('GeoNodeCutpart',name)  

    def add_part_modifier(self,token_type,token_name):
        cpm = CabinetPartModifier(self.obj)
        cpm.add_node(token_type,token_name)
        cpm.mod.show_viewport = True
        return cpm


class GeoNode5PieceDoor(GeoNodeObject):  

    def create(self,name):
        super().create('GeoNode5PieceDoor',name)       


class GeoNodeHardware(GeoNodeObject):  

    def create(self,name):
        super().create('GeoNodeHardware',name)  


class GeoNodeDrawerBox(GeoNodeObject):  

    def create(self,name):
        super().create('GeoNodeDrawerBox',name)  
        ensure_drawer_box_side_inputs(
            bpy.data.node_groups.get('GeoNodeDrawerBox'))
        self.obj['IS_DRAWER_BOX'] = True
        self.set_input("Material Thickness",units.inch(0.625))
        self.set_input("Bottom Thickness",units.inch(0.25))
        self.set_input("Drawer Bottom Z Location",units.inch(0.5))


class GeoNodeDoorSwing(GeoNodeObject):  

    def create(self,name):
        super().create('GeoNodeDoorSwing',name)  
        self.obj['IS_2D_ANNOTATION'] = True
        self.obj.color = (0,0,0,1)
        self.set_input("Door Thickness",units.inch(1.5))


def ensure_drawer_box_side_inputs(ng):
    """Give GeoNodeDrawerBox its sides' own finish and position.
    Idempotent versioning fixup for the node group shipped in
    GeoNodeDrawerBox.blend (and embedded in existing files).

    As authored the five boards are joined and take one Material, with
    the sides inside the box's width. A metal box is two-tone and its
    sides stand outside the bottom and back it carries (Avantech: graphite
    sides 1/4" in from the opening over a silver bottom/back cut 12mm in
    each side). Adds:
      'Use Side Material' (default off) / 'Side Material' - the sides'
        finish; off, they keep the box Material;
      'Side Outset' (default 0) - how far each side stands out past the
        box's width.
    The sides are pulled off the join, moved out by the outset and given
    their own Set Material, then joined back after the box's. With the
    defaults the output is exactly what it was, so every library that
    builds a drawer box is unchanged until it asks for this.

    The back, sub-front and bottom are cut to fit between the sides, so
    they widen by the outset each side too and still meet the sides'
    inner faces (the reference version's sides lap the edges of the bottom and back).

    Called at drawer-box creation and when a closet styles its boxes, so
    files saved before the fix heal on first use. Silently leaves
    unexpected topologies alone.
    """
    if ng is None:
        return
    if not ng.nodes.get('Side Set Material'):
        _split_drawer_box_sides(ng)
    _widen_drawer_box_boards(ng)
    _drawer_box_side_thickness(ng)
    _drawer_box_side_height(ng)


def _drawer_box_side_height(ng):
    """'Side Height Reduce' (default 0): how much lower the sides stand
    than the box, their bottoms where they were - an Avantech
    Illumination box's sides are 6.35mm short of it in the reference version. A Z scale
    about the box bottom on the two side moves."""
    if ng.nodes.get('Side Height Scale') or not ng.nodes.get(
            'Side Group Input'):
        return
    names = {it.name for it in ng.interface.items_tree
             if getattr(it, 'in_out', None) == 'INPUT'}
    if 'Side Height Reduce' not in names:
        sock = ng.interface.new_socket('Side Height Reduce', in_out='INPUT',
                                       socket_type='NodeSocketFloat')
        sock.default_value = 0.0
    gi = ng.nodes['Side Group Input']
    x0, y0 = gi.location.x, gi.location.y - 800
    left = ng.nodes.get('Side Move Left')
    right = ng.nodes.get('Side Move Right')
    if left is None or right is None:
        return
    short = ng.nodes.new('ShaderNodeMath')
    short.name = 'Side Height Short'
    short.operation = 'SUBTRACT'
    short.location = (x0 + 200, y0)
    ng.links.new(gi.outputs['Dim Z'], short.inputs[0])
    ng.links.new(gi.outputs['Side Height Reduce'], short.inputs[1])
    floor = ng.nodes.new('ShaderNodeMath')
    floor.name = 'Side Height Floor'
    floor.operation = 'MAXIMUM'
    floor.inputs[1].default_value = 1.0e-6
    floor.location = (x0 + 200, y0 - 160)
    ng.links.new(gi.outputs['Dim Z'], floor.inputs[0])
    ratio = ng.nodes.new('ShaderNodeMath')
    ratio.name = 'Side Height Ratio'
    ratio.operation = 'DIVIDE'
    ratio.location = (x0 + 400, y0)
    ng.links.new(short.outputs[0], ratio.inputs[0])
    ng.links.new(floor.outputs[0], ratio.inputs[1])
    scale = ng.nodes.new('ShaderNodeCombineXYZ')
    scale.name = 'Side Height Scale'
    scale.inputs['X'].default_value = 1.0
    scale.inputs['Y'].default_value = 1.0
    scale.location = (x0 + 600, y0)
    ng.links.new(ratio.outputs[0], scale.inputs['Z'])
    for move in (left, right):
        ng.links.new(scale.outputs['Vector'], move.inputs['Scale'])


# Nodes of GeoNodeDrawerBox that read Material Thickness for the sides:
# the two side sizes and offsets, and the 2T taken off the back and
# sub-front widths so they meet the sides' inner faces.
_DRAWER_BOX_SIDE_T_NODES = ('Size', 'Math', 'Combine XYZ.002', 'Math.003',
                            'Math.007', 'Math.012')


def _drawer_box_side_thickness(ng):
    """'Side Thickness' (default 0 = Material Thickness) for the sides
    alone. A metal box's sides are thinner steel than the board its
    back and sub-front are drawn in (reference: Avantech 13mm, Metabox 1/8");
    Material Thickness still sets the back, sub-front and bottom depth."""
    if ng.nodes.get('Side Thickness Switch') or not ng.nodes.get(
            'Side Group Input'):
        return
    names = {it.name for it in ng.interface.items_tree
             if getattr(it, 'in_out', None) == 'INPUT'}
    if 'Side Thickness' not in names:
        sock = ng.interface.new_socket('Side Thickness', in_out='INPUT',
                                       socket_type='NodeSocketFloat')
        sock.default_value = 0.0
    gi = ng.nodes['Side Group Input']
    x0, y0 = gi.location.x, gi.location.y - 500
    given = ng.nodes.new('FunctionNodeCompare')
    given.name = 'Side Thickness Given'
    given.data_type = 'FLOAT'
    given.operation = 'GREATER_THAN'
    given.location = (x0 + 200, y0)
    ng.links.new(gi.outputs['Side Thickness'], given.inputs[0])
    given.inputs[1].default_value = 0.0
    pick = ng.nodes.new('GeometryNodeSwitch')
    pick.name = 'Side Thickness Switch'
    pick.input_type = 'FLOAT'
    pick.location = (x0 + 400, y0)
    ng.links.new(given.outputs[0], pick.inputs['Switch'])
    ng.links.new(gi.outputs['Material Thickness'], pick.inputs['False'])
    ng.links.new(gi.outputs['Side Thickness'], pick.inputs['True'])
    side_t = pick.outputs['Output']
    for link in list(ng.links):
        if (link.from_node.type == 'GROUP_INPUT'
                and link.from_node != gi
                and link.from_socket.name == 'Material Thickness'
                and link.to_node.name in _DRAWER_BOX_SIDE_T_NODES):
            to_socket = link.to_socket
            ng.links.remove(link)
            ng.links.new(side_t, to_socket)
    # The bottom's width shares its 2T with its depth: give the width
    # its own twice-the-side.
    width = ng.nodes.get('T*2.002')
    if width is not None:
        twice = ng.nodes.new('ShaderNodeMath')
        twice.name = 'Side T*2'
        twice.operation = 'MULTIPLY'
        twice.inputs[1].default_value = 2.0
        twice.location = (x0 + 600, y0)
        ng.links.new(side_t, twice.inputs[0])
        for link in list(ng.links):
            if link.to_node == width and link.from_node.name == 'T*2':
                to_socket = link.to_socket
                ng.links.remove(link)
                ng.links.new(twice.outputs[0], to_socket)


def _widen_drawer_box_boards(ng):
    """Back, sub-front and bottom widths (Dim X - 2T) + 2 x Side Outset."""
    if ng.nodes.get('Side Outset Widen') or not ng.nodes.get(
            'Side Group Input'):
        return
    gi = ng.nodes['Side Group Input']
    twice = ng.nodes.new('ShaderNodeMath')
    twice.name = 'Side Outset Widen'
    twice.operation = 'MULTIPLY'
    twice.inputs[1].default_value = 2.0
    twice.location = (gi.location.x, gi.location.y - 300)
    ng.links.new(gi.outputs['Side Outset'], twice.inputs[0])
    for name in ('Math.008', 'Math.013', 'T*2.002'):
        width = ng.nodes.get(name)
        if width is None or width.operation != 'SUBTRACT':
            continue
        add = ng.nodes.new('ShaderNodeMath')
        add.name = name + ' Widen'
        add.operation = 'ADD'
        add.location = (width.location.x + 120, width.location.y - 60)
        targets = [(l.to_node, l.to_socket) for l in width.outputs[0].links]
        for link in list(width.outputs[0].links):
            ng.links.remove(link)
        ng.links.new(width.outputs[0], add.inputs[0])
        ng.links.new(twice.outputs[0], add.inputs[1])
        for node, sock in targets:
            ng.links.new(add.outputs[0], sock)


def _split_drawer_box_sides(ng):
    """Sides off the main join, moved out and finished on their own."""
    left = ng.nodes.get('Transform Geometry')
    right = ng.nodes.get('Transform Geometry.001')
    join = ng.nodes.get('Join Geometry')
    set_mat = ng.nodes.get('Set Material')
    out = ng.nodes.get('Group Output')
    if not all((left, right, join, set_mat, out)):
        return
    iface = ng.interface
    names = {it.name for it in iface.items_tree
             if getattr(it, 'in_out', None) == 'INPUT'}
    if 'Use Side Material' not in names:
        iface.new_socket('Use Side Material', in_out='INPUT',
                         socket_type='NodeSocketBool')
    if 'Side Material' not in names:
        iface.new_socket('Side Material', in_out='INPUT',
                         socket_type='NodeSocketMaterial')
    if 'Side Outset' not in names:
        sock = iface.new_socket('Side Outset', in_out='INPUT',
                                socket_type='NodeSocketFloat')
        sock.default_value = 0.0
    x0, y0 = set_mat.location.x, set_mat.location.y - 360
    gi = ng.nodes.new('NodeGroupInput')
    gi.name = 'Side Group Input'
    gi.location = (x0 - 900, y0)
    # Pull both sides off the main join.
    for xf in (left, right):
        for link in list(xf.outputs['Geometry'].links):
            if link.to_node == join:
                ng.links.remove(link)
    neg = ng.nodes.new('ShaderNodeMath')
    neg.name = 'Side Outset Neg'
    neg.operation = 'MULTIPLY'
    neg.inputs[1].default_value = -1.0
    neg.location = (x0 - 700, y0 - 120)
    ng.links.new(gi.outputs['Side Outset'], neg.inputs[0])
    side_join = ng.nodes.new('GeometryNodeJoinGeometry')
    side_join.name = 'Side Join'
    side_join.location = (x0 - 200, y0)
    for xf, src, label in ((left, neg.outputs[0], 'Left'),
                           (right, gi.outputs['Side Outset'], 'Right')):
        vec = ng.nodes.new('ShaderNodeCombineXYZ')
        vec.name = 'Side Outset %s' % label
        vec.location = (x0 - 550, y0 - (0 if label == 'Left' else 200))
        ng.links.new(src, vec.inputs['X'])
        move = ng.nodes.new('GeometryNodeTransform')
        move.name = 'Side Move %s' % label
        move.location = (x0 - 380, y0 - (0 if label == 'Left' else 200))
        ng.links.new(xf.outputs['Geometry'], move.inputs['Geometry'])
        ng.links.new(vec.outputs['Vector'], move.inputs['Translation'])
        ng.links.new(move.outputs['Geometry'], side_join.inputs['Geometry'])
    pick = ng.nodes.new('GeometryNodeSwitch')
    pick.name = 'Side Material Switch'
    pick.input_type = 'MATERIAL'
    pick.location = (x0 - 200, y0 - 220)
    ng.links.new(gi.outputs['Use Side Material'], pick.inputs['Switch'])
    ng.links.new(gi.outputs['Material'], pick.inputs['False'])
    ng.links.new(gi.outputs['Side Material'], pick.inputs['True'])
    side_mat = ng.nodes.new('GeometryNodeSetMaterial')
    side_mat.name = 'Side Set Material'
    side_mat.location = (x0, y0)
    ng.links.new(side_join.outputs['Geometry'], side_mat.inputs['Geometry'])
    ng.links.new(pick.outputs['Output'], side_mat.inputs['Material'])
    final = ng.nodes.new('GeometryNodeJoinGeometry')
    final.name = 'Box Join'
    final.location = (set_mat.location.x + 200, set_mat.location.y)
    for link in list(set_mat.outputs['Geometry'].links):
        if link.to_node == out:
            ng.links.remove(link)
    ng.links.new(set_mat.outputs['Geometry'], final.inputs['Geometry'])
    ng.links.new(side_mat.outputs['Geometry'], final.inputs['Geometry'])
    ng.links.new(final.outputs['Geometry'], out.inputs['Geometry'])
    out.location = (final.location.x + 200, out.location.y)


def ensure_dimension_text_offset_basis(ng):
    """Rewire GeoNodeDimension's text offsets to span the page plane for
    ANY dim orientation. Idempotent versioning fixup for the node group
    shipped in GeoNodeDimension.blend (and embedded in existing files).

    As authored, 'Offset Text X Amount' translated the text in its
    READING frame (Combine XYZ.013 -> Transform) -- which stays screen-
    horizontal -- and 'Offset Text Amount' offsets along the curve
    NORMAL. On a vertical dimension both act horizontally (the normal of
    a vertical line is horizontal), so no input combination could move
    the text up/down. Fix: apply the X amount along the curve TANGENT at
    the text anchor instead (rotate (x,0,0) by the existing tangent
    alignment and add it to the anchor offset after Switch.002).
    Horizontal dims are unchanged (tangent == old reading direction);
    vertical dims gain X = along the line, Y = off the line.

    Called at dimension creation and from the Move Text modal so files
    saved before the fix heal on first use. Silently leaves unexpected
    topologies alone.
    """
    if ng is None or ng.nodes.get('Text X Tangent Rotate'):
        return
    cx = ng.nodes.get('Combine XYZ.013')
    xform = ng.nodes.get('Transform')
    align_t = ng.nodes.get('Align Rotation to Vector.003')
    sw2 = ng.nodes.get('Switch.002')
    sp4 = ng.nodes.get('Set Position.004')
    template = ng.nodes.get('Vector Rotate.001')
    if not all((cx, xform, align_t, sw2, sp4, template)):
        return
    # 1) Disconnect the reading-frame translate; zero the stale value.
    for link in list(cx.outputs[0].links):
        if link.to_node == xform:
            ng.links.remove(link)
    xform.inputs['Translation'].default_value = (0.0, 0.0, 0.0)
    # 2) Rotate (x, 0, 0) into the curve-tangent frame (same rotation
    #    source the perpendicular path aligns against).
    rot = ng.nodes.new(template.bl_idname)
    rot.name = 'Text X Tangent Rotate'
    rot.label = 'Text X Tangent Rotate'
    rot.rotation_type = template.rotation_type
    rot.location = (sw2.location.x, sw2.location.y - 220)
    ng.links.new(cx.outputs['Vector'], rot.inputs['Vector'])
    ng.links.new(align_t.outputs['Rotation'], rot.inputs['Rotation'])
    # 3) Sum with the switched perpendicular offset -> text anchor.
    add = ng.nodes.new('ShaderNodeVectorMath')
    add.name = 'Text Offset Add'
    add.label = 'Text Offset Add'
    add.operation = 'ADD'
    add.location = (sw2.location.x + 180, sw2.location.y - 110)
    for link in list(sw2.outputs['Output'].links):
        if link.to_node == sp4:
            ng.links.remove(link)
    ng.links.new(sw2.outputs['Output'], add.inputs[0])
    ng.links.new(rot.outputs['Vector'], add.inputs[1])
    ng.links.new(add.outputs['Vector'], sp4.inputs['Offset'])


ADDITIONAL_TEXT_S2C = 'String to Curves.001'
ADDITIONAL_TEXT_SHIFT_NODE = 'Additional Text Line Shift'


def ensure_dimension_additional_lines(ng):
    """Let a dimension's additional text run to several lines.

    String to Curves already breaks the text at newline characters, but
    its Line Spacing was fixed and a multi-line block is centred on the
    anchor, so extra lines pushed the first one up. Adds the input
    'Additional Text Line Spacing' (wired to the node's Line Spacing)
    and, right after the node, a reading-frame Y translate of
    -(lines - 1) / 2 * size * spacing, counted from the text itself, so
    the first line stays where a single line sits and the rest stack
    below it. Idempotent versioning fixup; leaves an unexpected topology
    alone.
    """
    if ng is None or ng.nodes.get(ADDITIONAL_TEXT_SHIFT_NODE):
        return
    s2c = ng.nodes.get(ADDITIONAL_TEXT_S2C)
    if s2c is None or s2c.bl_idname != 'GeometryNodeStringToCurves':
        return
    src = s2c.inputs['String'].links
    size_src = s2c.inputs['Size'].links
    if (not src or not size_src
            or getattr(src[0].from_socket, 'name', '') != 'Additional Text'):
        return
    text_out = src[0].from_socket
    size_out = size_src[0].from_socket
    gi = next((n for n in ng.nodes if n.type == 'GROUP_INPUT'), None)
    if gi is None:
        return
    names = {it.name for it in ng.interface.items_tree
             if getattr(it, 'in_out', '') == 'INPUT'}
    if 'Additional Text Line Spacing' not in names:
        sock = ng.interface.new_socket('Additional Text Line Spacing',
                                       in_out='INPUT',
                                       socket_type='NodeSocketFloat')
        sock.default_value = 1.0
        sock.min_value = 0.1
    spacing_out = gi.outputs['Additional Text Line Spacing']
    ng.links.new(spacing_out, s2c.inputs['Line Spacing'])
    x0, y0 = s2c.location.x, s2c.location.y - 400

    def node(kind, dx, dy, **attrs):
        n = ng.nodes.new(kind)
        n.location = (x0 + dx, y0 + dy)
        for k, v in attrs.items():
            setattr(n, k, v)
        return n

    # Line breaks = length of the text minus its length without them.
    strip = node('FunctionNodeReplaceString', -600, 0)
    ng.links.new(text_out, strip.inputs['String'])
    strip.inputs['Find'].default_value = "\n"
    strip.inputs['Replace'].default_value = ""
    full_len = node('FunctionNodeStringLength', -400, 80)
    ng.links.new(text_out, full_len.inputs['String'])
    bare_len = node('FunctionNodeStringLength', -400, -80)
    ng.links.new(strip.outputs['String'], bare_len.inputs['String'])
    breaks = node('ShaderNodeMath', -200, 0, operation='SUBTRACT')
    ng.links.new(full_len.outputs['Length'], breaks.inputs[0])
    ng.links.new(bare_len.outputs['Length'], breaks.inputs[1])
    per_line = node('ShaderNodeMath', -200, -200, operation='MULTIPLY')
    ng.links.new(size_out, per_line.inputs[0])
    ng.links.new(spacing_out, per_line.inputs[1])
    shift = node('ShaderNodeMath', 0, 0, operation='MULTIPLY')
    ng.links.new(breaks.outputs[0], shift.inputs[0])
    ng.links.new(per_line.outputs[0], shift.inputs[1])
    half = node('ShaderNodeMath', 200, 0, operation='MULTIPLY')
    ng.links.new(shift.outputs[0], half.inputs[0])
    half.inputs[1].default_value = -0.5 * _S2C_LINE_HEIGHT
    comb = node('ShaderNodeCombineXYZ', 400, 0)
    ng.links.new(half.outputs[0], comb.inputs['Y'])
    out = s2c.outputs[0]
    consumers = [link.to_socket for link in out.links]
    xform = node('GeometryNodeTransform', 600, 200)
    xform.name = xform.label = ADDITIONAL_TEXT_SHIFT_NODE
    ng.links.new(comb.outputs['Vector'], xform.inputs['Translation'])
    for link in list(out.links):
        ng.links.remove(link)
    ng.links.new(out, xform.inputs['Geometry'])
    for sock in consumers:
        ng.links.new(xform.outputs['Geometry'], sock)
    _invalidate_input_cache(ng)


# Distance between baselines of String to Curves text, per unit of Size
# at Line Spacing 1.0 (measured on the dimension font).
_S2C_LINE_HEIGHT = 1.0


DIMENSION_TEXT_FONT_SWITCH = 'Text Style Font'
DIMENSION_TEXT_STYLE_INPUTS = ('Bold Text', 'Italic Text')


def dimension_node_group(obj):
    """The geometry node group a dimension object draws with, or None."""
    if obj is None:
        return None
    mod_name = getattr(getattr(obj, 'home_builder', None), 'mod_name', '')
    mod = obj.modifiers.get(mod_name) if mod_name else None
    if mod is None:
        mod = next((m for m in obj.modifiers if m.type == 'NODES'), None)
    return mod.node_group if mod is not None else None


def ensure_dimension_text_styles(ng, scene=None):
    """Let a dimension's text be set bold and/or italic.

    Adds the inputs 'Bold Text' and 'Italic Text' and one Index Switch
    of fonts (regular, bold, italic, bold italic) feeding every String
    to Curves in the group, so the measured value and the additional
    text both follow the two toggles. The regular slot keeps the font
    the group already draws with; the styled slots take the annotation
    font's own cuts (Calibri's as the fallback) and stay on the regular
    font when a cut is not installed. Idempotent versioning fixup: run
    again it only refreshes the styled fonts. Returns True when the
    group has the inputs afterwards.
    """
    if ng is None:
        return False
    s2cs = [n for n in ng.nodes if n.bl_idname == 'GeometryNodeStringToCurves']
    if not s2cs or any(n.inputs['Font'].links
                       and n.inputs['Font'].links[0].from_node.name
                       != DIMENSION_TEXT_FONT_SWITCH for n in s2cs):
        return False
    gi = next((n for n in ng.nodes if n.type == 'GROUP_INPUT'), None)
    if gi is None:
        return False
    names = {it.name for it in ng.interface.items_tree
             if getattr(it, 'in_out', '') == 'INPUT'}
    for name in DIMENSION_TEXT_STYLE_INPUTS:
        if name not in names:
            sock = ng.interface.new_socket(name, in_out='INPUT',
                                           socket_type='NodeSocketBool')
            sock.default_value = False

    switch = ng.nodes.get(DIMENSION_TEXT_FONT_SWITCH)
    if switch is None:
        regular = s2cs[0].inputs['Font'].default_value
        x0 = min(n.location.x for n in s2cs) - 500
        y0 = max(n.location.y for n in s2cs) + 400
        switch = ng.nodes.new('GeometryNodeIndexSwitch')
        switch.name = switch.label = DIMENSION_TEXT_FONT_SWITCH
        switch.data_type = 'FONT'
        while len(switch.index_switch_items) < 4:
            switch.index_switch_items.new()
        switch.location = (x0, y0)
        # Index = bold + 2 * italic.
        twice = ng.nodes.new('ShaderNodeMath')
        twice.operation = 'MULTIPLY'
        twice.location = (x0 - 400, y0 - 120)
        twice.inputs[1].default_value = 2.0
        ng.links.new(gi.outputs['Italic Text'], twice.inputs[0])
        index = ng.nodes.new('ShaderNodeMath')
        index.operation = 'ADD'
        index.location = (x0 - 200, y0)
        ng.links.new(gi.outputs['Bold Text'], index.inputs[0])
        ng.links.new(twice.outputs[0], index.inputs[1])
        ng.links.new(index.outputs[0], switch.inputs['Index'])
        for item in range(4):
            switch.inputs[item + 1].default_value = regular
        for n in s2cs:
            ng.links.new(switch.outputs[0], n.inputs['Font'])

    regular = switch.inputs[1].default_value
    from . import hb_details
    if scene is None:
        scene = bpy.context.scene
    for item, style in ((2, 'BOLD'), (3, 'ITALIC'), (4, 'BOLD_ITALIC')):
        font = None
        try:
            font = hb_details.get_label_style_font(scene, style)
        except Exception:
            font = None
        switch.inputs[item].default_value = font or regular
    return True


def set_dimension_additional_lines(dim, text, spacing):
    """Write multi-line additional text (lines joined by newlines) and
    its line spacing to a GeoNodeDimension."""
    dim.set_input('Additional Text', text)
    if dim.has_input('Additional Text Line Spacing'):
        dim.set_input('Additional Text Line Spacing', spacing)


def ensure_dimension_leader_extras(ng):
    """Give GeoNodeDimension a separate extra length for each leader arm.

    Both arms are one quad ('Reroute.004') instanced on the start and the
    end point, so 'Leader Length' could only set them together. Adds the
    inputs 'Leader Extra Start' / 'Leader Extra End' (0 = unchanged) and,
    per arm, a Set Position pushing the quad's two far-end corners
    (indices 1 and 3) out by that extra along the arm, scaled by the same
    factor 'Leader Length' goes through ('Math'), so the short extension
    past the dimension line is untouched. Idempotent versioning fixup,
    like ensure_dimension_text_offset_basis; leaves an unexpected
    topology alone.
    """
    if ng is None or ng.nodes.get('Leader Extra Start Offset'):
        return
    quad = ng.nodes.get('Reroute.004')
    factor = ng.nodes.get('Math')
    far_a = ng.nodes.get('Math.015')
    far_b = ng.nodes.get('Math.017')
    arms = (('Instance on Points.004', 'Leader Extra Start'),
            ('Instance on Points.005', 'Leader Extra End'))
    if not all((quad, factor, far_a, far_b)) or not all(
            ng.nodes.get(n) for n, _s in arms):
        return
    gi = next((n for n in ng.nodes if n.type == 'GROUP_INPUT'), None)
    if gi is None:
        return
    names = {it.name for it in ng.interface.items_tree
             if getattr(it, 'in_out', '') == 'INPUT'}
    for _n, sock in arms:
        if sock not in names:
            s = ng.interface.new_socket(sock, in_out='INPUT',
                                        socket_type='NodeSocketFloat')
            s.default_value = 0.0
            try:
                s.subtype = 'DISTANCE'
            except (AttributeError, TypeError):
                pass
    far = ng.nodes.new('ShaderNodeMath')
    far.operation = 'ADD'
    far.name = far.label = 'Leader Far Corners'
    far.location = (quad.location.x, quad.location.y - 300)
    ng.links.new(far_a.outputs[0], far.inputs[0])
    ng.links.new(far_b.outputs[0], far.inputs[1])
    for i, (inst_name, sock) in enumerate(arms):
        inst = ng.nodes[inst_name]
        x = quad.location.x + 200
        y = quad.location.y - 400 - 220 * i
        mul = ng.nodes.new('ShaderNodeMath')
        mul.operation = 'MULTIPLY'
        mul.location = (x - 200, y)
        ng.links.new(gi.outputs[sock], mul.inputs[0])
        ng.links.new(factor.outputs[0], mul.inputs[1])
        comb = ng.nodes.new('ShaderNodeCombineXYZ')
        comb.location = (x, y)
        ng.links.new(mul.outputs[0], comb.inputs['Y'])
        sp = ng.nodes.new('GeometryNodeSetPosition')
        sp.name = sp.label = f"{sock} Offset"
        sp.location = (x + 200, y)
        ng.links.new(quad.outputs[0], sp.inputs['Geometry'])
        ng.links.new(far.outputs[0], sp.inputs['Selection'])
        ng.links.new(comb.outputs['Vector'], sp.inputs['Offset'])
        for link in list(inst.inputs['Instance'].links):
            ng.links.remove(link)
        ng.links.new(sp.outputs['Geometry'], inst.inputs['Instance'])
    # New inputs: drop the cached socket identifiers for this group.
    _invalidate_input_cache(ng)


def leader_extra_sign(leader_length):
    """Factor between the stored 'Leader Extra Start/End' inputs and the
    value users see, where + always lengthens the arm toward the measured
    object and - pulls it away from it.

    The stored extra pushes the arm's far end along the leader, and the
    leader points to whichever side Leader Length is on, so a positive
    stored extra reaches toward the object for a positive Leader Length
    and away from it for a negative one. user = stored * sign and
    stored = user * sign (the sign is its own inverse).
    """
    return -1.0 if (leader_length or 0.0) < 0 else 1.0


def get_leader_extras_toward(dim):
    """(start, end) arm extras of a GeoNodeDimension, + toward the
    measured object. (0, 0) when the dimension has no per-arm extras."""
    if not dim.has_input('Leader Extra Start'):
        return 0.0, 0.0
    sign = leader_extra_sign(dim.get_input('Leader Length'))
    return ((dim.get_input('Leader Extra Start') or 0.0) * sign,
            (dim.get_input('Leader Extra End') or 0.0) * sign)


def set_leader_extras_toward(dim, start, end, leader_length=None):
    """Set the arm extras from values where + is toward the measured
    object, for the dimension's Leader Length (or leader_length, when the
    caller is about to set a new one)."""
    if not dim.has_input('Leader Extra Start'):
        return
    if leader_length is None:
        leader_length = dim.get_input('Leader Length')
    sign = leader_extra_sign(leader_length)
    dim.set_input('Leader Extra Start', start * sign)
    dim.set_input('Leader Extra End', end * sign)


def set_leader_length_keep_extras(dim, leader_length):
    """Set Leader Length, keeping each arm extra's meaning (toward / away
    from the measured object) when the leader moves to the other side."""
    toward = get_leader_extras_toward(dim)
    dim.set_input('Leader Length', leader_length)
    set_leader_extras_toward(dim, toward[0], toward[1], leader_length)


# The (start, end) arm extras a default gave a dimension, + toward the
# measured object. An arm that reads differently was set by hand.
DIM_DEFAULT_EXTRAS_PROP = 'hb_default_leader_extras'


def leader_extras_set_by_hand(dim):
    """True when the arm extras are the user's own, not a default's."""
    given = dim.obj.get(DIM_DEFAULT_EXTRAS_PROP)
    given = tuple(given) if given is not None else (0.0, 0.0)
    return any(abs(a - b) > 1e-5
               for a, b in zip(get_leader_extras_toward(dim), given))


def apply_default_leader_extras(dim, start, end):
    """Give a dimension the default arm extras (+ toward the measured
    object, in scene units), unless its arms were set by hand. A pull-back
    never takes more than half the arm, so a dimension close to what it
    measures keeps its extension lines. Returns True when applied."""
    if leader_extras_set_by_hand(dim):
        return False
    obj = dim.obj
    if not (start or end) and obj.get(DIM_DEFAULT_EXTRAS_PROP) is None:
        return False
    ensure_dimension_leader_extras(dimension_node_group(obj))
    if not dim.has_input('Leader Extra Start'):
        return False
    scale = abs(obj.matrix_basis.to_scale()[0]) or 1.0
    half = abs(dim.get_input('Leader Length') or 0.0) / 2.0
    start, end = (max(v / scale, -half) for v in (start, end))
    set_leader_extras_toward(dim, start, end)
    obj[DIM_DEFAULT_EXTRAS_PROP] = (start, end)
    return True


DIMENSION_TEXT_GAP_NODE = 'Additional Text Gap'
# The first version of the gap realized the arms into mesh, which page
# text placement then measured as text. The current one keeps the arms
# as instances and shortens them through their Scale input.
DIMENSION_TEXT_GAP_SCALE_NODE = 'Additional Text Gap Scale'
# Clearance between the additional text and the dimension line, per
# unit of Text Size.
DIMENSION_TEXT_GAP_PAD = 0.15


def ensure_dimension_text_gap(ng):
    """Open the dimension line around the additional text too.

    The gap in the line is sized from the measured value only, so
    additional text that sits on the line (moved along it with its
    offsets, or several lines of it) had the line drawn through it.
    Scales each arm instance along the line so it stops clear of every
    additional-text glyph the line passes through, plus a clearance of
    DIMENSION_TEXT_GAP_PAD x Text Size: the start arm ends before the
    nearest such glyph, the end arm starts after the farthest. The arms
    stay instances of the same quad (nothing is realized), arms only
    ever get shorter, and text set fully off the line (or no additional
    text) leaves the line exactly as before. Idempotent versioning
    fixup; leaves an unexpected topology (or the old realized version,
    see remove_dimension_text_gap) alone.
    """
    if ng is None or ng.nodes.get(DIMENSION_TEXT_GAP_SCALE_NODE)             or ng.nodes.get(DIMENSION_TEXT_GAP_NODE):
        return
    arm_a = ng.nodes.get('Instance on Points.002')
    arm_b = ng.nodes.get('Instance on Points.003')
    pts = ng.nodes.get('Reroute.012')
    place = ng.nodes.get('Instance on Points.006')
    extra = ng.nodes.get('Transform.001')
    fill = ng.nodes.get('Fill Curve')
    arm_len = ng.nodes.get('Math.024')
    if not all((arm_a, arm_b, pts, place, extra, fill, arm_len)):
        return
    if arm_a.inputs['Scale'].links or arm_b.inputs['Scale'].links:
        return
    if not (place.inputs['Points'].links and place.inputs['Rotation'].links
            and place.inputs['Selection'].links):
        return
    gi = next((n for n in ng.nodes if n.type == 'GROUP_INPUT'), None)
    if gi is None or 'Text Size' not in gi.outputs \
            or 'Line Thickness' not in gi.outputs:
        return
    x0 = place.location.x
    y0 = place.location.y - 900
    L = ng.links.new

    def node(kind, dx, dy, **attrs):
        n = ng.nodes.new(kind)
        n.location = (x0 + dx, y0 + dy)
        for k, v in attrs.items():
            setattr(n, k, v)
        return n

    def vmath(op, dx, dy, a=None, b=None):
        n = node('ShaderNodeVectorMath', dx, dy, operation=op)
        if a is not None:
            L(a, n.inputs[0])
        if b is not None:
            L(b, n.inputs[1])
        return n

    def math(op, dx, dy, a=None, b=None):
        n = node('ShaderNodeMath', dx, dy, operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                L(v, n.inputs[i])
        return n

    # The dimension line: its start point, direction and in-plane normal.
    p0 = node('GeometryNodeSampleIndex', 0, 0, data_type='FLOAT_VECTOR',
              domain='POINT')
    L(pts.outputs[0], p0.inputs['Geometry'])
    pos = node('GeometryNodeInputPosition', -200, -100)
    L(pos.outputs[0], p0.inputs['Value'])
    p0.inputs['Index'].default_value = 0
    p2 = node('GeometryNodeSampleIndex', 0, -200, data_type='FLOAT_VECTOR',
              domain='POINT')
    L(pts.outputs[0], p2.inputs['Geometry'])
    L(pos.outputs[0], p2.inputs['Value'])
    p2.inputs['Index'].default_value = 2
    span = vmath('SUBTRACT', 200, -100, p2.outputs[0], p0.outputs[0])
    length = vmath('LENGTH', 400, -250, span.outputs[0])
    direction = vmath('NORMALIZE', 400, -100, span.outputs[0])
    normal = vmath('CROSS_PRODUCT', 600, -100)
    normal.inputs[0].default_value = (0.0, 0.0, 1.0)
    L(direction.outputs[0], normal.inputs[1])
    rel = vmath('SUBTRACT', 400, 100, pos.outputs[0], p0.outputs[0])
    along = vmath('DOT_PRODUCT', 800, 100, rel.outputs[0],
                  direction.outputs[0])
    across = vmath('DOT_PRODUCT', 800, -50, rel.outputs[0],
                   normal.outputs[0])

    # The additional text alone, filled and placed like the value.
    fill2 = node('GeometryNodeFillCurve', 0, 400)
    for sock in fill.inputs:
        if sock.links or not hasattr(sock, 'default_value'):
            continue
        try:
            fill2.inputs[sock.identifier].default_value = sock.default_value
        except (KeyError, AttributeError, TypeError):
            pass
    if hasattr(fill, 'mode'):
        fill2.mode = fill.mode
    L(extra.outputs['Geometry'], fill2.inputs['Curve'])
    inst = node('GeometryNodeInstanceOnPoints', 200, 400)
    L(place.inputs['Points'].links[0].from_socket, inst.inputs['Points'])
    L(place.inputs['Selection'].links[0].from_socket,
      inst.inputs['Selection'])
    L(place.inputs['Rotation'].links[0].from_socket,
      inst.inputs['Rotation'])
    L(fill2.outputs['Mesh'], inst.inputs['Instance'])
    text = node('GeometryNodeRealizeInstances', 400, 400)
    L(inst.outputs['Instances'], text.inputs['Geometry'])

    # Glyphs the line runs through: each island's span across the line
    # straddles it (within one line thickness).
    island = node('GeometryNodeInputMeshIsland', 600, 300)
    span_across = node('GeometryNodeFieldMinAndMax', 1000, 300)
    span_across.data_type = 'FLOAT'
    span_across.domain = 'POINT'
    L(across.outputs['Value'], span_across.inputs['Value'])
    L(island.outputs['Island Index'], span_across.inputs['Group Index'])
    neg = math('MULTIPLY', 1000, 100, gi.outputs['Line Thickness'], -1.0)
    below = math('LESS_THAN', 1200, 350, span_across.outputs['Min'],
                 gi.outputs['Line Thickness'])
    above = math('GREATER_THAN', 1200, 200, span_across.outputs['Max'],
                 neg.outputs[0])
    hit = math('MULTIPLY', 1400, 300, below.outputs[0], above.outputs[0])
    hit_bool = node('FunctionNodeCompare', 1600, 300, data_type='FLOAT',
                    operation='GREATER_THAN')
    L(hit.outputs[0], hit_bool.inputs['A'])
    hit_bool.inputs['B'].default_value = 0.5
    stat_t = node('GeometryNodeAttributeStatistic', 1800, 400,
                  data_type='FLOAT', domain='POINT')
    L(text.outputs['Geometry'], stat_t.inputs['Geometry'])
    L(hit_bool.outputs['Result'], stat_t.inputs['Selection'])
    L(along.outputs['Value'], stat_t.inputs['Attribute'])
    stat_any = node('GeometryNodeAttributeStatistic', 1800, 150,
                    data_type='FLOAT', domain='POINT')
    L(text.outputs['Geometry'], stat_any.inputs['Geometry'])
    L(hit.outputs[0], stat_any.inputs['Attribute'])

    pad = math('MULTIPLY', 1800, -100, gi.outputs['Text Size'],
               DIMENSION_TEXT_GAP_PAD)
    # Start arm ends at max(first glyph - pad, 0); end arm starts at
    # min(last glyph + pad, line length).
    stop = math('SUBTRACT', 2000, 400, stat_t.outputs['Min'], pad.outputs[0])
    stop = math('MAXIMUM', 2200, 400, stop.outputs[0], 0.0)
    start = math('ADD', 2000, 200, stat_t.outputs['Max'], pad.outputs[0])
    start = math('MINIMUM', 2200, 200, start.outputs[0],
                 length.outputs['Value'])

    # Each arm is a quad instanced at its end of the line, pointing in,
    # and Math.024 is its length. Scale it along its own X to the length
    # that clears the text: arm_len - max(0, overlap) when text straddles
    # the line, 1.0 otherwise.
    ell = arm_len.outputs[0]
    # Distance from the end arm's point (the line end) back to `start`.
    from_end = math('SUBTRACT', 2000, 0, length.outputs['Value'],
                    start.outputs[0])
    for i, (arm, reach) in enumerate(((arm_a, stop.outputs[0]),
                                      (arm_b, from_end.outputs[0]))):
        y = -400 - 300 * i
        over = math('SUBTRACT', 2200, y, ell, reach)
        over = math('MAXIMUM', 2400, y, over.outputs[0], 0.0)
        gate = math('MULTIPLY', 2600, y, over.outputs[0],
                    stat_any.outputs['Max'])
        keep = math('SUBTRACT', 2800, y, ell, gate.outputs[0])
        keep = math('MAXIMUM', 3000, y, keep.outputs[0], 0.0)
        factor = math('DIVIDE', 3200, y, keep.outputs[0], ell)
        # A zero-length arm stays as it was (factor 1).
        degenerate = math('LESS_THAN', 3200, y - 150, ell, 1e-7)
        factor = math('MAXIMUM', 3400, y, factor.outputs[0],
                      degenerate.outputs[0])
        scale = node('ShaderNodeCombineXYZ', 3600, y)
        L(factor.outputs[0], scale.inputs['X'])
        scale.inputs['Y'].default_value = 1.0
        scale.inputs['Z'].default_value = 1.0
        scale.name = scale.label = (DIMENSION_TEXT_GAP_SCALE_NODE if i == 0
                                    else DIMENSION_TEXT_GAP_SCALE_NODE + ' End')
        L(scale.outputs[0], arm.inputs['Scale'])
    _invalidate_input_cache(ng)


DIMENSION_UPRIGHT_GAP_NODE = 'Upright Text Gap'


def ensure_dimension_upright_gap(ng):
    """Size the gap in a vertical dimension's line from its text height.

    The line opens by the measured value's width. That is right when the
    text reads along the line, but on a vertical dimension whose text
    reads across it the gap came out as tall as the text is wide, and a
    short dimension lost its line. There the gap is twice the text's
    height, centred on the text wherever it has been slid along the line.
    Horizontal and slanted dimensions, text aligned to the line and text
    set beside it are untouched, and the gap round additional text
    (ensure_dimension_text_gap, added here first when missing) still
    applies. Idempotent; leaves an unexpected topology alone.
    """
    if ng is None or ng.nodes.get(DIMENSION_UPRIGHT_GAP_NODE):
        return
    ensure_dimension_text_gap(ng)
    scales = [ng.nodes.get(DIMENSION_TEXT_GAP_SCALE_NODE),
              ng.nodes.get(DIMENSION_TEXT_GAP_SCALE_NODE + ' End')]
    pts = ng.nodes.get('Reroute.012')
    value = ng.nodes.get('Transform')
    arm_len = ng.nodes.get('Math.024')
    gi = next((n for n in ng.nodes if n.type == 'GROUP_INPUT'), None)
    if not all((*scales, pts, value, arm_len, gi)):
        return
    if not all(s.inputs['X'].links for s in scales):
        return
    reach_in = next((s for s in arm_len.inputs if s.links), None)
    names = ('Align Text To Curve', 'Offset Text From Line',
             'Offset Text X Amount')
    if reach_in is None or any(n not in gi.outputs for n in names):
        return
    aligned, beside, slid = (gi.outputs[n] for n in names)
    x0 = scales[0].location.x
    y0 = scales[0].location.y - 1200
    L = ng.links.new

    def node(kind, dx, dy, **attrs):
        n = ng.nodes.new(kind)
        n.location = (x0 + dx, y0 + dy)
        for k, v in attrs.items():
            setattr(n, k, v)
        return n

    def math(op, dx, dy, a, b=None):
        n = node('ShaderNodeMath', dx, dy, operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                L(v, n.inputs[i])
        return n.outputs[0]

    def switch(kind, dx, dy, test, off, on):
        n = node('GeometryNodeSwitch', dx, dy, input_type=kind)
        L(test, n.inputs['Switch'])
        L(off, n.inputs['False'])
        L(on, n.inputs['True'])
        return n

    # The dimension line: length and direction.
    pos = node('GeometryNodeInputPosition', -2400, -100)
    ends = []
    for i, index in enumerate((0, 2)):
        n = node('GeometryNodeSampleIndex', -2200, -200 * i,
                 data_type='FLOAT_VECTOR', domain='POINT')
        L(pts.outputs[0], n.inputs['Geometry'])
        L(pos.outputs[0], n.inputs['Value'])
        n.inputs['Index'].default_value = index
        ends.append(n.outputs[0])
    span = node('ShaderNodeVectorMath', -2000, -100, operation='SUBTRACT')
    L(ends[1], span.inputs[0])
    L(ends[0], span.inputs[1])
    size = node('ShaderNodeVectorMath', -1800, -250, operation='LENGTH')
    L(span.outputs[0], size.inputs[0])
    length = size.outputs['Value']
    unit = node('ShaderNodeVectorMath', -1800, -100, operation='NORMALIZE')
    L(span.outputs[0], unit.inputs[0])
    way = node('ShaderNodeSeparateXYZ', -1600, -100)
    L(unit.outputs[0], way.inputs[0])

    # Upright text on a vertical line: 1, else 0.
    upright = math('LESS_THAN', -1400, 0,
                   math('ABSOLUTE', -1500, 0, way.outputs['X']), 0.02)
    upright = math('MULTIPLY', -1200, 0, upright,
                   math('SUBTRACT', -1400, -150, 1.0, aligned))
    upright = math('MULTIPLY', -1000, 0, upright,
                   math('SUBTRACT', -1200, -150, 1.0, beside))
    upright = math('MULTIPLY', -800, 0, upright,
                   math('GREATER_THAN', -1000, -150, length, 1e-6))
    test = node('FunctionNodeCompare', -600, 0, data_type='FLOAT',
                operation='GREATER_THAN')
    L(upright, test.inputs['A'])
    test.inputs['B'].default_value = 0.5
    test.name = test.label = DIMENSION_UPRIGHT_GAP_NODE
    test = test.outputs['Result']

    # The value as it prints, about its anchor on the line.
    real = node('GeometryNodeRealizeInstances', -2200, -500)
    L(value.outputs['Geometry'], real.inputs['Geometry'])
    box = node('GeometryNodeBoundBox', -2000, -500)
    if 'Use Radius' in box.inputs:
        box.inputs['Use Radius'].default_value = False
    L(real.outputs['Geometry'], box.inputs['Geometry'])
    low = node('ShaderNodeSeparateXYZ', -1800, -450)
    L(box.outputs['Min'], low.inputs[0])
    high = node('ShaderNodeSeparateXYZ', -1800, -600)
    L(box.outputs['Max'], high.inputs[0])
    # Half of a gap twice the text's height.
    half = math('SUBTRACT', -1600, -500, high.outputs['Y'], low.outputs['Y'])
    middle = math('MULTIPLY', -1400, -650,
                  math('ADD', -1600, -650, high.outputs['Y'],
                       low.outputs['Y']), 0.5)
    middle = math('ADD', -1000, -500,
                  math('MULTIPLY', -1200, -650, middle, way.outputs['Y']),
                  math('ADD', -1200, -500, slid,
                       math('MULTIPLY', -1400, -500, length, 0.5)))
    reach = (math('SUBTRACT', -800, -400, middle, half),
             math('SUBTRACT', -600, -550, length,
                  math('ADD', -800, -550, middle, half)))

    # Both arms are the same quad; on an upright dimension it runs the
    # whole line and each arm is scaled back to its side of the gap.
    whole = switch('FLOAT', -400, 150, test,
                   reach_in.links[0].from_socket, length)
    L(whole.outputs[0], reach_in)
    for i, (scale, far) in enumerate(zip(scales, reach)):
        y = -300 - 250 * i
        kept = math('DIVIDE', -200, y,
                    math('MAXIMUM', -400, y, far, 0.0), length)
        now = scale.inputs['X'].links[0].from_socket
        pick = switch('FLOAT', 200, y, test, now,
                      math('MINIMUM', 0, y, now, kept))
        L(pick.outputs[0], scale.inputs['X'])
    _invalidate_input_cache(ng)


def ensure_all_dimension_upright_gaps():
    """ensure_dimension_upright_gap on every dimension node group."""
    for ng in bpy.data.node_groups:
        if ng.name.startswith('GeoNodeDimension'):
            ensure_dimension_upright_gap(ng)


def remove_dimension_text_gap(ng):
    """Undo ensure_dimension_text_gap on a node group: each arm feeds
    its consumers directly again and the added nodes are deleted. The
    gap step moved dimension text far off its line when drawing pages
    were updated, so it is not applied any more and files that picked
    it up are restored. No-op on a group without it."""
    if ng is None:
        return False
    sps = [ng.nodes.get(DIMENSION_TEXT_GAP_NODE),
           ng.nodes.get(DIMENSION_TEXT_GAP_NODE + ' End')]
    sps = [sp for sp in sps if sp is not None]
    if not sps:
        return False
    # Nodes the gap step linked from but did not create.
    keep = set()
    for name in ('Reroute.012', 'Instance on Points.006', 'Transform.001',
                 'Instance on Points.002', 'Instance on Points.003'):
        n = ng.nodes.get(name)
        if n is not None:
            keep.add(n)
    place = ng.nodes.get('Instance on Points.006')
    if place is not None:
        for sock in place.inputs:
            for lk in sock.links:
                keep.add(lk.from_node)
    keep.update(n for n in ng.nodes if n.type == 'GROUP_INPUT')
    added = set()
    for sp in sps:
        real = (sp.inputs['Geometry'].links[0].from_node
                if sp.inputs['Geometry'].links else None)
        arm = (real.inputs['Geometry'].links[0].from_node
               if real is not None and real.inputs['Geometry'].links
               else None)
        consumers = [lk.to_socket for lk in sp.outputs['Geometry'].links]
        for lk in list(sp.outputs['Geometry'].links):
            ng.links.remove(lk)
        if arm is not None and 'Instances' in arm.outputs:
            for sock in consumers:
                ng.links.new(arm.outputs['Instances'], sock)
        keep.discard(sp)
        if arm is not None:
            keep.add(arm)
        stack = [sp]
        while stack:
            n = stack.pop()
            if n in added or n in keep:
                continue
            added.add(n)
            for sock in n.inputs:
                for lk in sock.links:
                    stack.append(lk.from_node)
    for n in added:
        ng.nodes.remove(n)
    _invalidate_input_cache(ng)
    return True


def remove_all_dimension_text_gaps():
    """remove_dimension_text_gap on every dimension node group."""
    count = 0
    for ng in bpy.data.node_groups:
        if ng.name.startswith('GeoNodeDimension') and                 remove_dimension_text_gap(ng):
            count += 1
    return count


class GeoNodeDimension(GeoNodeObject):

    @staticmethod
    def get_unit_type():
        """Get the Unit Type value based on Blender's unit settings.
        
        Returns:
            int: 0=inches, 1=feet, 2=millimeters, 3=centimeters, 4=meters
        """
        unit_settings = bpy.context.scene.unit_settings
        if unit_settings.system == 'METRIC':
            length_unit = unit_settings.length_unit
            if length_unit == 'MILLIMETERS':
                return 2
            elif length_unit == 'CENTIMETERS':
                return 3
            elif length_unit == 'METERS':
                return 4
            else:
                return 3  # Default metric to centimeters
        else:
            # IMPERIAL or NONE
            return 0  # Default to inches

    def create(self,name):
        props = bpy.context.scene.home_builder

        super().create_curve('GeoNodeDimension',name)
        # Versioning fixup: text offsets must span the page plane for
        # vertical dims too (no-op once patched; see the function docs).
        ensure_dimension_text_offset_basis(
            bpy.data.node_groups.get('GeoNodeDimension'))
        remove_dimension_text_gap(dimension_node_group(self.obj))
        ensure_dimension_text_gap(dimension_node_group(self.obj))
        ensure_dimension_upright_gap(dimension_node_group(self.obj))
        self.obj['IS_2D_ANNOTATION'] = True
        self.obj['IS_DIMENSION'] = True  
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_dimension_commands'  # right-click commands (ui/menus.py)
        self.set_input("Tick Length",props.annotation_dimension_tick_length)
        self.set_input("Tick Thickness",props.annotation_dimension_tick_thickness)
        self.set_input("Line Thickness",props.annotation_dimension_line_thickness)
        self.set_input("Extend Line",props.annotation_dimension_extend_line)
        self.set_input("Text Size",props.annotation_dimension_text_size)
        self.set_input("Unit Type", self.get_unit_type())

    def set_decimal(self, fine=False):
        """Calculate and set appropriate decimal precision for the dimension.
        
        Handles floating point precision issues by:
        1. Converting to display units based on unit type
        2. Snapping to the actual grid increment to clean floating point noise
        3. Stripping trailing zeros to show only meaningful decimals
        
        Args:
            fine: If True, use higher precision for fine snap increments
                  (e.g. 1/16" = 4 decimal places for inches)
        """
        p1 = self.obj.data.splines[0].points[0].co
        p2 = self.obj.data.splines[0].points[1].co 

        dist = math.sqrt((p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2 + (p1[2] - p2[2]) ** 2)   
        dist = math.fabs(dist)
        
        unit_type = self.get_unit_type()
        
        if unit_type == 0:  # inches
            display_value = units.meter_to_inch(dist)
            # Snap to actual increment to remove floating point noise
            snap_inc = 1/16 if fine else 1.0
            display_value = round(display_value / snap_inc) * snap_inc
            precision = 4 if fine else 2
        elif unit_type == 1:  # feet
            display_value = units.meter_to_inch(dist) / 12
            snap_inc = (1/16) / 12 if fine else 1/12
            display_value = round(display_value / snap_inc) * snap_inc
            precision = 4 if fine else 2
        elif unit_type == 2:  # millimeters
            display_value = dist * 1000
            snap_inc = 1.0 if fine else 10.0
            display_value = round(display_value / snap_inc) * snap_inc
            precision = 2 if fine else 1
        elif unit_type == 3:  # centimeters
            display_value = dist * 100
            snap_inc = 0.1 if fine else 1.0
            display_value = round(display_value / snap_inc) * snap_inc
            precision = 3 if fine else 2
        elif unit_type == 4:  # meters
            display_value = dist
            snap_inc = 0.001 if fine else 0.01
            display_value = round(display_value / snap_inc) * snap_inc
            precision = 4 if fine else 3
        else:
            display_value = units.meter_to_inch(dist)
            snap_inc = 1/16 if fine else 1.0
            display_value = round(display_value / snap_inc) * snap_inc
            precision = 4 if fine else 2
        
        rounded = round(display_value, precision)
        
        # Check if it's effectively a whole number
        if abs(rounded - round(rounded)) < 0.001:
            self.set_input("Decimals", 0)
            return
        
        # Convert to string and strip trailing zeros
        text = f"{rounded:.{precision}f}".rstrip('0').rstrip('.')
        
        if '.' not in text:
            self.set_input("Decimals", 0)
        else:
            decimal_part = text.split('.')[1]
            self.set_input("Decimals", len(decimal_part))


class GeoNodeArrow(GeoNodeObject):
    """A 2D leader/pointer arrow annotation.

    Wraps the GeoNodeArrow geometry-node group (geometry_nodes/
    GeoNodeArrow.blend): a straight line with an optional arrowhead at
    the tip, used to point at a feature on a 2D drawing (e.g. a reveal
    or overlay callout on a shop detail). Unlike GeoNodeDimension this
    carries no measured text -- it's purely a pointer.

    The underlying curve is a 2-point POLY spline. The arrowhead is
    instanced on the FIRST control point (the node group selects
    spline index 0), so point[0] is the arrowHEAD/tip and point[1] is
    the plain tail. Set the spline points to aim the arrow:

        arrow = GeoNodeArrow()
        arrow.create("Reveal Arrow")
        arrow.obj.data.splines[0].points[0].co = (0, 0, 0, 0)      # tip (head)
        arrow.obj.data.splines[0].points[1].co = (0.05, 0, 0, 0)   # tail

    Node group inputs: Arrow Height, Arrow Length, Line Thickness,
    Material, Show Arrow. (No text/unit inputs -- see GeoNodeDimension
    for measured annotations.)
    """

    def create(self, name):
        props = bpy.context.scene.home_builder

        super().create_curve('GeoNodeArrow', name)
        self.obj['IS_2D_ANNOTATION'] = True

        # Line thickness shares the dimension-line setting so arrows and
        # dims read as the same annotation weight.
        self.set_input("Line Thickness", props.annotation_dimension_line_thickness)
        # The node group ships zero-size arrowheads; seed sensible
        # defaults (matches the residential 2d-detail arrow style).
        # There's no scene prop for arrowhead size, so use fixed
        # inch-based values the caller can override per-use.
        self.set_input("Arrow Height", units.inch(0.25))
        self.set_input("Arrow Length", units.inch(0.5))
        self.set_input("Show Arrow", True)


class CabinetPartModifier(GeoNodeObject):

    mod = None
    # node_group = None

    def get_node(self,token_type):
        token_path = os.path.join(cabinet_part_modifiers_path,token_type + ".blend")

        if token_type in bpy.data.node_groups:
            return bpy.data.node_groups[token_type]

        if os.path.exists(token_path):

            with bpy.data.libraries.load(token_path) as (data_from, data_to):
                for ng in data_from.node_groups:
                    if ng == token_type:
                        data_to.node_groups = [ng]
                        break    
            
            for ng in data_to.node_groups:
                return ng    

    def add_node(self,token_type,token_name):
        node_group = self.get_node(token_type)
        self.mod = self.obj.modifiers.new(name=token_name,type='NODES')
        self.mod.node_group = node_group
        # self.node_group = node_group
        self.mod.show_expanded = False   

    def driver_input(self, input_name, expression, variables=[]):
        """Safely add driver to input
        
        Args:
            input_name: Name of the input parameter
            expression: Expression to set
            variables: Variables to use in the expression
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not self.mod:
            raise ValueError("Cabinet Part Modifier not found")

        if not self.mod.node_group:
            raise ValueError("Geometry node modifier has no node group")
        
        if input_name not in self.mod.node_group.interface.items_tree:
            raise ValueError(f"Input '{input_name}' not found in geometry node")
        
        node_input = self.mod.node_group.interface.items_tree[input_name]
        driver = self.obj.driver_add(_gn_input_data_path(self.mod, node_input.identifier))
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def driver_hide(self, expression, variables=[]):
        """Drive modifier visibility (show_viewport/show_render).
        
        Note: show_viewport=True means visible, so the expression should be
        inverted compared to object hide. Use show_viewport = NOT(hide_expression).
        """
        if not self.mod:
            raise ValueError("Cabinet Part Modifier not found")
        mod_path = 'modifiers["' + self.mod.name + '"].show_viewport'
        driver = self.obj.driver_add(mod_path)
        hb_utils.add_driver_variables(driver, variables)
        driver.driver.expression = expression
        mod_path_render = 'modifiers["' + self.mod.name + '"].show_render'
        driver = self.obj.driver_add(mod_path_render)
        hb_utils.add_driver_variables(driver, variables)
        driver.driver.expression = expression

    def set_input(self, input_name, value):
        """Safely set geometry node input value
        
        Args:
            input_name: Name of the input parameter
            value: Value to set
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not self.mod:
            raise ValueError("Cabinet Part Modifier not found")
        
        if not self.mod.node_group:
            raise ValueError("Geometry node modifier has no node group")

        ident = _get_input_identifier(self.mod.node_group, input_name)
        try:
            hb_utils.set_gn_input(self.mod, ident, value)
        except (KeyError, AttributeError):
            _invalidate_input_cache(self.mod.node_group)
            ident = _get_input_identifier(self.mod.node_group, input_name)
            hb_utils.set_gn_input(self.mod, ident, value)
        # See note in GeoNodeObject.set_input - the explicit tag replaces the
        # implicit dirty-flag that interface_update used to provide.
        self.obj.update_tag()

    def get_input(self,input_name):
        """Safely get geometry node input value
        
        Args:
            input_name: Name of the input parameter
            
        Raises:
            ValueError: If object doesn't have geometry node modifier or input not found
        """
        if not self.mod:
            raise ValueError("Cabinet Part Modifier not found")
        
        if not self.mod.node_group:
            raise ValueError("Geometry node modifier has no node group")

        ident = _get_input_identifier(self.mod.node_group, input_name)
        try:
            return hb_utils.get_gn_input(self.mod, ident)
        except (KeyError, AttributeError):
            _invalidate_input_cache(self.mod.node_group)
            ident = _get_input_identifier(self.mod.node_group, input_name)
            return hb_utils.get_gn_input(self.mod, ident)