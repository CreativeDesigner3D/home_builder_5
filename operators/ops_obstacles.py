import bpy
import math
import bmesh
from mathutils import Vector, Matrix
from bpy_extras import view3d_utils
from .. import hb_utils, hb_snap, hb_placement, hb_types, units, hb_house
from . import tool_session


# =============================================================================
# OBSTACLE CREATION UTILITIES
# =============================================================================

# Set on an obstacle that products placed along its wall must not cover
# (read by hb_placement's gap search). Off by default: most obstacles --
# outlets, switches, vents -- are worked around by hand.
OBSTACLE_BLOCKS_TAG = 'OBSTACLE_BLOCKS_PLACEMENT'


def obstacle_z_size(height, depth, obstacle_type, surface):
    """How tall the obstacle's mesh stands. Floor and ceiling items lie
    flat - width by height across the floor, depth their thickness -
    while wall items and vertical pipes / columns stand up."""
    if obstacle_type == 'PIPE_VERTICAL' or 'COLUMN' in obstacle_type:
        return height
    if surface in ('FLOOR', 'CEILING'):
        return depth
    if any(x in obstacle_type for x in ['CIRCLE', 'RECESSED', 'SPRINKLER',
                                        'DETECTOR', 'FAN', 'DRAIN']):
        return depth
    return height


def build_obstacle_mesh(mesh, width, height, depth, obstacle_type,
                        surface='WALL'):
    """Fill mesh with the obstacle's model, centered on the origin."""
    from .. import hb_obstacle_models
    hb_obstacle_models.build(mesh, width, height, depth, obstacle_type, surface)


def _plain_obstacle_mesh(mesh, width, height, depth, obstacle_type,
                         surface='WALL'):
    """The plain shapes obstacles were before they had models."""
    bm = bmesh.new()

    # Circular obstacles
    if any(x in obstacle_type for x in ['CIRCLE', 'RECESSED', 'SPRINKLER', 'DETECTOR', 'FAN', 'DRAIN']):
        bmesh.ops.create_cone(
            bm, segments=16,
            radius1=width / 2, radius2=width / 2,
            depth=depth, cap_ends=True
        )
    # Horizontal pipe: a cylinder along the wall
    elif obstacle_type == 'PIPE_HORIZONTAL':
        geom = bmesh.ops.create_cone(
            bm, segments=12,
            radius1=height / 2, radius2=height / 2,
            depth=width, cap_ends=True
        )
        bmesh.ops.rotate(bm, verts=geom['verts'], cent=(0, 0, 0),
                         matrix=Matrix.Rotation(math.pi / 2, 3, 'Y'))
    # Pipes/columns (vertical cylinder)
    elif 'PIPE' in obstacle_type or 'COLUMN' in obstacle_type:
        bmesh.ops.create_cone(
            bm, segments=12,
            radius1=width / 2, radius2=width / 2,
            depth=height, cap_ends=True
        )
    # Default box
    else:
        flat = surface in ('FLOOR', 'CEILING')
        bmesh.ops.create_cube(bm, size=1.0)
        for v in bm.verts:
            v.co.x *= width
            v.co.y *= height if flat else depth
            v.co.z *= depth if flat else height

    bm.to_mesh(mesh)
    bm.free()


def create_obstacle_mesh(name, width, height, depth, obstacle_type,
                         surface='WALL'):
    """Create the obstacle object with its mesh."""
    mesh = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, mesh)
    build_obstacle_mesh(mesh, width, height, depth, obstacle_type, surface)
    return obj


def get_obstacle_color(obstacle_type):
    """Get display color based on obstacle type."""
    if 'OUTLET' in obstacle_type or 'SWITCH' in obstacle_type:
        return (0.9, 0.9, 0.7, 1.0)  # Light yellow - electrical
    elif 'VENT' in obstacle_type:
        return (0.6, 0.8, 0.9, 1.0)  # Light blue - HVAC
    elif 'LIGHT' in obstacle_type or 'FAN' in obstacle_type:
        return (1.0, 0.95, 0.8, 1.0)  # Warm white - lighting
    elif 'FIRE' in obstacle_type or 'SMOKE' in obstacle_type or 'SPRINKLER' in obstacle_type:
        return (1.0, 0.4, 0.4, 1.0)  # Red - fire safety
    elif 'ACCESS' in obstacle_type:
        return (0.7, 0.7, 0.7, 1.0)  # Gray - access panels
    elif 'PIPE' in obstacle_type or 'COLUMN' in obstacle_type or 'BEAM' in obstacle_type:
        return (0.6, 0.5, 0.4, 1.0)  # Brown - structural
    elif 'DRAIN' in obstacle_type:
        return (0.5, 0.5, 0.6, 1.0)  # Blue-gray - plumbing
    else:
        return (0.8, 0.6, 0.4, 1.0)  # Orange - misc


# =============================================================================
# PLACEMENT OPERATOR
# =============================================================================

class home_builder_obstacles_OT_place_obstacle(bpy.types.Operator, hb_placement.PlacementMixin):
    bl_idname = "home_builder_obstacles.place_obstacle"
    bl_label = "Place Obstacle"
    bl_description = "Place an obstacle on a wall, floor, or ceiling"
    bl_options = {'UNDO'}

    # In a house the tool starts again after each one (tool_session)
    RELAUNCH = True

    # The obstacle this one repeats (Duplicate Obstacle): its name and
    # Block Placement come along with the size the settings already hold.
    copy_from: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore

    # Obstacle object being placed
    obstacle_obj = None
    
    # Target wall (if placing on wall)
    target_wall = None
    target_type: str = 'FLOOR'  # 'WALL', 'FLOOR', 'CEILING'
    
    # Wall placement state
    wall_length: float = 0
    wall_position_x: float = 0  # Position along wall
    height_from_floor: float = 0
    wall_face: str = 'front'  # 'front' or 'back' - which side of wall to place on
    
    # Obstacle dimensions (from scene props)
    obs_width: float = 0
    obs_height: float = 0
    obs_depth: float = 0
    obs_surface_type: str = 'ANY'
    
    # Anchor corner the cursor and typed values locate (LEFT / RIGHT,
    # BOTTOM / TOP); height_from_floor is that anchor edge's height.
    anchor_x: str = 'LEFT'
    anchor_z: str = 'BOTTOM'
    obs_z_extent: float = 0

    def get_default_typing_target(self):
        """Type the offset from the wall end on the anchor's side."""
        if self.anchor_x == 'RIGHT':
            return hb_placement.TypingTarget.OFFSET_RIGHT
        return hb_placement.TypingTarget.OFFSET_X

    def anchor_to_center_x(self, x):
        """Cursor position along the wall (the anchor side) -> center."""
        half = self.obs_width / 2
        return x - half if self.anchor_x == 'RIGHT' else x + half

    def center_z(self):
        """Height of the obstacle's center from the anchor edge height."""
        half = self.obs_z_extent / 2
        if self.anchor_z == 'TOP':
            return self.height_from_floor - half
        return self.height_from_floor + half
    
    def get_next_typing_target(self):
        """Cycle between offset and height."""
        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            return hb_placement.TypingTarget.HEIGHT
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            return hb_placement.TypingTarget.HEIGHT
        elif self.typing_target == hb_placement.TypingTarget.HEIGHT:
            return hb_placement.TypingTarget.OFFSET_X
        return hb_placement.TypingTarget.NONE
    
    def on_typed_value_changed(self):
        """Update position when typed value changes."""
        parsed = self.parse_typed_distance()
        if parsed is None:
            return
        
        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            self.wall_position_x = parsed + self.obs_width / 2
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            self.wall_position_x = self.wall_length - parsed - self.obs_width / 2
        elif self.typing_target == hb_placement.TypingTarget.HEIGHT:
            self.height_from_floor = parsed
    
    def apply_typed_value(self):
        """Apply typed value and exit typing mode."""
        self.on_typed_value_changed()
        self.stop_typing()
    
    # -------------------------------------------------------------------------
    # Wall utilities
    # -------------------------------------------------------------------------
    
    def get_walls_in_scene(self, context):
        """Get all wall objects in the current scene."""
        # Only the walls on screen: an obstacle is not put on a wall that
        # Hide Wall or Isolate Selected Walls has put away.
        return [obj for obj in context.scene.objects
                if obj.get('IS_WALL_BP')
                and hb_placement.object_shown(obj, context.space_data)]
    
    def get_wall_length(self, wall):
        """Get wall length from obj_x child or geometry node input."""
        for child in wall.children:
            if child.get('obj_x'):
                return child.location.x
        
        for mod in wall.modifiers:
            if mod.type == 'NODES' and mod.node_group:
                length = hb_utils.try_get_gn_input(mod, 'Input_2')
                if length is not None:
                    return length
        return 3.0
    
    def get_wall_thickness(self, wall):
        """Get wall thickness from geometry node input."""
        for mod in wall.modifiers:
            if mod.type == 'NODES' and mod.node_group:
                thickness = hb_utils.try_get_gn_input(mod, 'Input_3')
                if thickness is not None:
                    return thickness
        return units.inch(4.5)
    
    def find_nearest_wall(self, context, location):
        """
        Find the nearest wall to a 3D location.
        Returns (wall, position_along_wall, distance_to_wall).
        """
        if location is None:
            return None, 0, float('inf')
        
        walls = self.get_walls_in_scene(context)
        if not walls:
            return None, 0, float('inf')
        
        loc_2d = Vector((location.x, location.y))
        
        best_wall = None
        best_position = 0
        best_distance = float('inf')
        
        for wall in walls:
            # Get wall world position and rotation
            wall_start = wall.matrix_world.translation.copy()
            wall_start_2d = Vector((wall_start.x, wall_start.y))
            
            wall_length = self.get_wall_length(wall)
            wall_rot = wall.matrix_world.to_euler()
            wall_angle = wall_rot.z
            
            # Calculate wall direction and end point
            wall_dir = Vector((math.cos(wall_angle), math.sin(wall_angle)))
            wall_end_2d = wall_start_2d + wall_dir * wall_length
            
            # Project point onto wall line
            wall_vec = wall_end_2d - wall_start_2d
            to_point = loc_2d - wall_start_2d
            
            wall_len_sq = wall_vec.length_squared
            if wall_len_sq > 0.0001:
                t = to_point.dot(wall_vec) / wall_len_sq
                t = max(0, min(1, t))
            else:
                t = 0
            
            # Closest point on wall
            closest = wall_start_2d + wall_vec * t
            dist = (loc_2d - closest).length
            
            if dist < best_distance:
                best_distance = dist
                best_wall = wall
                best_position = t * wall_length
        
        return best_wall, best_position, best_distance
    
    def get_wall_face(self, wall, location):
        """
        Determine which face of the wall the location is on.
        Returns 'front' or 'back'.
        
        Wall origin is at back face (Y=0), front face is at Y=thickness.
        """
        if location is None or wall is None:
            return 'front'
        
        # Transform location to wall's local space
        world_matrix = wall.matrix_world
        local_matrix = world_matrix.inverted()
        local_pos = local_matrix @ Vector((location.x, location.y, location.z))
        
        wall_thickness = self.get_wall_thickness(wall)
        
        # Wall origin is at back (Y=0), front is at Y=thickness
        # If local Y > thickness/2, we're closer to front
        if local_pos.y > wall_thickness / 2:
            return 'front'
        else:
            return 'back'
    
    # -------------------------------------------------------------------------
    # Obstacle creation
    # -------------------------------------------------------------------------
    
    def create_obstacle(self, context):
        """Create the obstacle mesh object."""
        hb_obs = context.scene.hb_obstacles
        obs_data = hb_obs.get_obstacle_data()
        
        if not obs_data:
            return None
        
        # Store dimensions
        self.obs_width = hb_obs.obstacle_width
        self.obs_height = hb_obs.obstacle_height
        self.obs_depth = hb_obs.obstacle_depth
        self.height_from_floor = hb_obs.obstacle_height_from_floor
        self.obs_surface_type = obs_data[8]
        self.anchor_x = hb_obs.obstacle_anchor_x
        self.anchor_z = hb_obs.obstacle_anchor_z
        self.obs_z_extent = obstacle_z_size(
            self.obs_height, self.obs_depth, hb_obs.obstacle_type, 'WALL')
        
        # Create mesh
        self.obstacle_obj = create_obstacle_mesh(
            obs_data[1],
            self.obs_width,
            self.obs_height,
            self.obs_depth,
            hb_obs.obstacle_type,
            self.obs_surface_type
        )

        # Set properties
        self.obstacle_obj['IS_OBSTACLE'] = True
        self.obstacle_obj['OBSTACLE_TYPE'] = hb_obs.obstacle_type
        self.obstacle_obj['OBSTACLE_SURFACE'] = self.obs_surface_type
        self.obstacle_obj['OBSTACLE_WIDTH'] = self.obs_width
        self.obstacle_obj['OBSTACLE_HEIGHT'] = self.obs_height
        self.obstacle_obj['OBSTACLE_DEPTH'] = self.obs_depth
        self.obstacle_obj['OBSTACLE_ANCHOR_X'] = self.anchor_x
        self.obstacle_obj['OBSTACLE_ANCHOR_Z'] = self.anchor_z
        self.obstacle_obj['MENU_ID'] = 'HOME_BUILDER_MT_obstacle_commands'
        
        source = bpy.data.objects.get(self.copy_from) if self.copy_from else None
        if source is not None and source.get('IS_OBSTACLE'):
            copy_obstacle_details(source, self.obstacle_obj)

        # Set color
        color = get_obstacle_color(hb_obs.obstacle_type)
        self.obstacle_obj.color = color
        

        # Link to scene
        context.scene.collection.objects.link(self.obstacle_obj)
        # Drawn the way the room's obstacles are (Obstacles as Wireframe).
        if getattr(hb_obs, 'obstacles_as_wire', False):
            self.obstacle_obj.display_type = 'WIRE'
        self.register_placement_object(self.obstacle_obj)
        
        return self.obstacle_obj
    
    def plane_point(self, z):
        """The point under the cursor on the level plane at height z, or
        None when the view runs along that plane (an elevation). A floor
        or ceiling obstacle follows this, not whatever the cursor is
        over: a wall under the cursor would pull it onto the wall."""
        region = getattr(self, 'region', None)
        rv3d = getattr(region, 'data', None)
        if rv3d is None or self.mouse_pos is None:
            return None
        origin = view3d_utils.region_2d_to_origin_3d(
            region, rv3d, self.mouse_pos)
        direction = view3d_utils.region_2d_to_vector_3d(
            region, rv3d, self.mouse_pos)
        if abs(direction.z) < 0.05:
            return None
        t = (z - origin.z) / direction.z
        if rv3d.is_perspective and t <= 0.0:
            return None
        return origin + direction * t

    def update_obstacle_position(self, context):
        """Update obstacle position based on current target."""
        if not self.obstacle_obj:
            return
        
        if self.target_type == 'WALL' and self.target_wall:
            # Get wall transform
            wall_start = self.target_wall.matrix_world.translation.copy()
            wall_rot = self.target_wall.matrix_world.to_euler()
            wall_angle = wall_rot.z
            wall_thickness = self.get_wall_thickness(self.target_wall)
            
            # Direction vectors
            wall_dir = Vector((math.cos(wall_angle), math.sin(wall_angle), 0))
            perp_dir = Vector((-math.sin(wall_angle), math.cos(wall_angle), 0))
            
            # Clamp position to wall bounds
            half_width = self.obs_width / 2
            pos_x = max(half_width, min(self.wall_length - half_width, self.wall_position_x))
            
            # Calculate position on wall surface
            # Wall origin is at back face (Y=0), front face is at Y=thickness
            pos = wall_start.copy()
            pos += wall_dir * pos_x
            
            if self.wall_face == 'front':
                # Place on front face (Y=thickness side)
                pos += perp_dir * (wall_thickness + self.obs_depth / 2)
                self.obstacle_obj.rotation_euler.z = wall_angle
            else:
                # Place on back face (Y=0 side)
                pos += perp_dir * (-self.obs_depth / 2)
                self.obstacle_obj.rotation_euler.z = wall_angle + math.pi  # Face outward
            
            pos.z = wall_start.z + self.center_z()     # from the wall's floor
            self.obstacle_obj.location = pos
            
        elif self.target_type == 'CEILING':
            if self.hit_location:
                level = hb_house.active_level(context)
                if level is not None:
                    from .. import hb_rooms
                    ceiling_height = hb_rooms.ceiling_z_at(
                        level, self.hit_location.x, self.hit_location.y)
                else:
                    ceiling_height = context.scene.home_builder.ceiling_height
                at = self.plane_point(ceiling_height) or self.hit_location
                self.obstacle_obj.location = Vector((
                    at.x,
                    at.y,
                    ceiling_height - self.obs_depth / 2
                ))
            self.obstacle_obj.rotation_euler.z = 0
            
        else:  # FLOOR
            if self.hit_location:
                z_size = obstacle_z_size(
                    self.obs_height, self.obs_depth,
                    self.obstacle_obj.get('OBSTACLE_TYPE', ''),
                    self.obs_surface_type)
                level = hb_house.active_level(context)
                floor = level.elevation if level is not None else 0.0
                at = self.plane_point(floor) or self.hit_location
                self.obstacle_obj.location = Vector((
                    at.x,
                    at.y,
                    floor + z_size / 2
                ))
            self.obstacle_obj.rotation_euler.z = 0
    
    def update_header(self, context):
        """Update header text display."""
        hb_obs = context.scene.hb_obstacles
        obs_data = hb_obs.get_obstacle_data()
        obs_name = obs_data[1] if obs_data else "Obstacle"
        
        if self.placement_state == hb_placement.PlacementState.TYPING:
            display = self.get_typed_display_string()
            text = f"{display}_ | Enter to confirm | Esc to cancel"
        elif self.target_type == 'WALL' and self.target_wall:
            half = self.obs_width / 2
            anchor_pos = (self.wall_position_x + half if self.anchor_x == 'RIGHT'
                          else self.wall_position_x - half)
            pos_str = units.unit_to_string(context.scene.unit_settings, anchor_pos)
            len_str = units.unit_to_string(context.scene.unit_settings, self.wall_length)
            height_str = units.unit_to_string(context.scene.unit_settings, self.height_from_floor)
            face_str = self.wall_face.capitalize()
            edge = 'Top' if self.anchor_z == 'TOP' else 'Bottom'
            text = f"{obs_name} | {self.target_wall.name} ({face_str}) | Pos: {pos_str}/{len_str} | {edge}: {height_str} | ← → H Tab | Click to place"
        else:
            text = f"{obs_name} ({self.target_type}) | Click to place | Esc to cancel"
        
        hb_placement.draw_header_text(context, text)
    
    # -------------------------------------------------------------------------
    # Operator methods
    # -------------------------------------------------------------------------
    
    def invoke(self, context, event):
        # With no obstacle picked yet (the list opens on a heading), ask
        # which one first; the picker starts the placement once it has.
        # Where the TOOL page shows, it is the library: start with the
        # first one and pick from the page instead of a dialog.
        if context.scene.hb_obstacles.obstacle_type.startswith('HEADER_'):
            if tool_session.joins(context.scene, type(self).bl_idname):
                from .. import hb_props_obstacles
                context.scene.hb_obstacles.obstacle_type = hb_props_obstacles.first_obstacle_type()
            else:
                bpy.ops.home_builder_obstacles.pick_obstacle('INVOKE_DEFAULT')
                return {'CANCELLED'}
        return self.execute(context)

    def execute(self, context):
        hb_obs = context.scene.hb_obstacles
        
        if hb_obs.obstacle_type.startswith('HEADER_'):
            self.report({'WARNING'}, "Please select an obstacle type first")
            return {'CANCELLED'}
        
        # Initialize placement mixin
        self.init_placement(context)
        
        # Reset state
        self.obstacle_obj = None
        self.target_wall = None
        self.target_type = 'FLOOR'
        self.wall_length = 0
        self.wall_position_x = 0
        
        # Create obstacle
        if not self.create_obstacle(context):
            self.report({'ERROR'}, "Failed to create obstacle")
            return {'CANCELLED'}
        
        tool_session.begin(self, context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def stop_tool(self, context):
        """Asked to stop (another tool picked, Done, another tab): what
        Esc does."""
        self.cancel_placement(context)
        hb_placement.clear_header_text(context)
        return {'CANCELLED'}

    @tool_session.session_modal
    def modal(self, context, event):
        context.area.tag_redraw()
        
        # Ignore intermediate mouse moves
        if event.type == 'INBETWEEN_MOUSEMOVE':
            return {'RUNNING_MODAL'}
        
        # Handle arrow keys for typing targets
        if event.value == 'PRESS':
            if event.type == 'LEFT_ARROW':
                if self.placement_state == hb_placement.PlacementState.TYPING:
                    self.apply_typed_value()
                self.start_typing(hb_placement.TypingTarget.OFFSET_X)
                self.update_header(context)
                return {'RUNNING_MODAL'}
            
            if event.type == 'RIGHT_ARROW':
                if self.placement_state == hb_placement.PlacementState.TYPING:
                    self.apply_typed_value()
                self.start_typing(hb_placement.TypingTarget.OFFSET_RIGHT)
                self.update_header(context)
                return {'RUNNING_MODAL'}
            
            if event.type == 'H':
                if self.placement_state == hb_placement.PlacementState.TYPING:
                    self.apply_typed_value()
                self.start_typing(hb_placement.TypingTarget.HEIGHT)
                self.update_header(context)
                return {'RUNNING_MODAL'}
        
        # Handle typing events (numbers, backspace, enter)
        if self.handle_typing_event(event):
            self.update_obstacle_position(context)
            self.update_header(context)
            return {'RUNNING_MODAL'}
        
        # Update snap - hide obstacle during raycast
        if self.obstacle_obj:
            self.obstacle_obj.hide_set(True)
        self.update_snap(context, event)
        if self.obstacle_obj:
            self.obstacle_obj.hide_set(False)
        
        # Determine target based on surface type and hit location
        if self.placement_state != hb_placement.PlacementState.TYPING:
            if self.hit_location:
                wall, wall_pos, wall_dist = self.find_nearest_wall(context, self.hit_location)
                
                # Wall snap threshold (1 meter)
                snap_threshold = 1.0
                
                if self.obs_surface_type == 'WALL':
                    # WALL-only: always snap to nearest wall
                    if wall:
                        self.target_wall = wall
                        self.target_type = 'WALL'
                        self.wall_length = self.get_wall_length(wall)
                        self.wall_position_x = self.anchor_to_center_x(wall_pos)
                        self.wall_face = self.get_wall_face(wall, self.hit_location)
                elif self.obs_surface_type == 'CEILING':
                    self.target_wall = None
                    self.target_type = 'CEILING'
                elif self.obs_surface_type == 'FLOOR':
                    self.target_wall = None
                    self.target_type = 'FLOOR'
                else:  # ANY
                    if wall and wall_dist < snap_threshold:
                        self.target_wall = wall
                        self.target_type = 'WALL'
                        self.wall_length = self.get_wall_length(wall)
                        self.wall_position_x = self.anchor_to_center_x(wall_pos)
                        self.wall_face = self.get_wall_face(wall, self.hit_location)
                    else:
                        self.target_wall = None
                        self.target_type = 'FLOOR'
        
        # Update obstacle position
        self.update_obstacle_position(context)
        self.update_header(context)
        
        # Left click - place
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if self.obstacle_obj:
                # Parent to wall if on wall
                if self.target_wall:
                    self.obstacle_obj.parent = self.target_wall
                    self.obstacle_obj.matrix_parent_inverse = self.target_wall.matrix_world.inverted()
                
                # Keep the obstacle (remove from cleanup list)
                if self.obstacle_obj in self.placement_objects:
                    self.placement_objects.remove(self.obstacle_obj)
                
                # Select
                bpy.ops.object.select_all(action='DESELECT')
                self.obstacle_obj.select_set(True)
                context.view_layer.objects.active = self.obstacle_obj
                
                hb_placement.clear_header_text(context)
                self.report({'INFO'}, f"Placed {self.obstacle_obj.name}")
                tool_session.placed(self.obstacle_obj)
                return {'FINISHED'}
        
        # Cancel
        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            if self.placement_state == hb_placement.PlacementState.TYPING:
                self.stop_typing()
                self.update_header(context)
                return {'RUNNING_MODAL'}
            
            self.cancel_placement(context)
            hb_placement.clear_header_text(context)
            return {'CANCELLED'}
        
        # Pass through navigation
        if hb_snap.event_is_pass_through(event):
            return {'PASS_THROUGH'}
        
        return {'RUNNING_MODAL'}


# =============================================================================
# DELETE OBSTACLE
# =============================================================================

class home_builder_obstacles_OT_delete_obstacle(bpy.types.Operator):
    bl_idname = "home_builder_obstacles.delete_obstacle"
    bl_label = "Delete Obstacle"
    bl_description = "Delete the selected obstacle"
    bl_options = {'UNDO'}
    
    object_name: bpy.props.StringProperty(name="Object Name", default="")  # type: ignore
    
    def execute(self, context):
        if self.object_name and self.object_name in bpy.data.objects:
            obj = bpy.data.objects[self.object_name]
        elif context.active_object and context.active_object.get('IS_OBSTACLE'):
            obj = context.active_object
        else:
            self.report({'WARNING'}, "No obstacle selected")
            return {'CANCELLED'}
        
        if not obj.get('IS_OBSTACLE'):
            self.report({'WARNING'}, "Selected object is not an obstacle")
            return {'CANCELLED'}
        
        name = obj.name
        bpy.data.objects.remove(obj, do_unlink=True)
        self.report({'INFO'}, f"Deleted: {name}")
        return {'FINISHED'}


# =============================================================================
# DUPLICATE OBSTACLE
# =============================================================================

def copy_obstacle_details(source, obj):
    """Give obj the source's name, extra name lines and Block Placement.
    Blender numbers the second object of a name; drawings leave the
    number off."""
    if source.get(OBSTACLE_NAME_BLANK):
        obj[OBSTACLE_NAME_BLANK] = True
    else:
        obj.name = source.name
    for key in OBSTACLE_NAME_LINES + (OBSTACLE_BLOCKS_TAG,):
        if source.get(key):
            obj[key] = source[key]


def load_obstacle_settings(hb_obs, source):
    """Set the Place Obstacle settings to an obstacle as it stands: type,
    size, anchor and height. Its type first, which resets the others."""
    state = obstacle_state(source)
    if hb_obs.obstacle_type != state.obstacle_type:
        hb_obs.obstacle_type = state.obstacle_type
    hb_obs.obstacle_width = state.width
    hb_obs.obstacle_height = state.height
    hb_obs.obstacle_depth = state.depth
    hb_obs.obstacle_anchor_x = state.anchor_x
    hb_obs.obstacle_anchor_z = state.anchor_z
    if _obstacle_wall(source) is not None:
        hb_obs.obstacle_height_from_floor = state.from_floor


class home_builder_obstacles_OT_duplicate_obstacle(bpy.types.Operator):
    bl_idname = "home_builder_obstacles.duplicate_obstacle"
    bl_label = "Duplicate Obstacle"
    bl_description = ("Place another obstacle with the same name, size and "
                      "height as the selected one")
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return context.active_object and context.active_object.get('IS_OBSTACLE')

    def invoke(self, context, event):
        return self.execute(context)

    def execute(self, context):
        source = context.active_object
        load_obstacle_settings(context.scene.hb_obstacles, source)
        bpy.ops.home_builder_obstacles.place_obstacle(
            'INVOKE_DEFAULT', copy_from=source.name)
        return {'FINISHED'}


# =============================================================================
# SELECT ALL OBSTACLES
# =============================================================================

class home_builder_obstacles_OT_select_obstacles(bpy.types.Operator):
    bl_idname = "home_builder_obstacles.select_all"
    bl_label = "Select All Obstacles"
    bl_description = "Select all obstacles in the scene"
    bl_options = {'UNDO'}
    
    def execute(self, context):
        bpy.ops.object.select_all(action='DESELECT')
        count = 0
        for obj in context.scene.objects:
            if obj.get('IS_OBSTACLE'):
                obj.select_set(True)
                count += 1
        
        self.report({'INFO'}, f"Selected {count} obstacles" if count else "No obstacles in scene")
        return {'FINISHED'}


# =============================================================================
# SELECT SINGLE OBSTACLE
# =============================================================================

class home_builder_obstacles_OT_select_obstacle(bpy.types.Operator):
    bl_idname = "home_builder_obstacles.select_obstacle"
    bl_label = "Select Obstacle"
    bl_description = "Select or deselect this obstacle"
    bl_options = {'UNDO'}
    
    object_name: bpy.props.StringProperty(name="Object Name", default="")  # type: ignore
    
    def execute(self, context):
        if not self.object_name or self.object_name not in bpy.data.objects:
            self.report({'WARNING'}, "Object not found")
            return {'CANCELLED'}
        
        obj = bpy.data.objects[self.object_name]
        
        if obj.select_get():
            obj.select_set(False)
        else:
            obj.select_set(True)
            context.view_layer.objects.active = obj
        
        return {'FINISHED'}


# =============================================================================
# EDIT OBSTACLE
# =============================================================================

def _obstacle_wall(obj):
    wall = obj.parent
    if wall is not None and wall.get('IS_WALL_BP'):
        return wall
    return None


def _obstacle_size(obj):
    """(width, height, depth) as placed. Older obstacles carry no size
    props, so read their mesh: width along X, and height / depth from
    whichever axes this surface stands them on."""
    if 'OBSTACLE_WIDTH' in obj:
        return (float(obj['OBSTACLE_WIDTH']), float(obj['OBSTACLE_HEIGHT']),
                float(obj['OBSTACLE_DEPTH']))
    verts = [v.co for v in obj.data.vertices] if obj.type == 'MESH' else []
    if not verts:
        return 0.0, 0.0, 0.0
    size = [max(v[i] for v in verts) - min(v[i] for v in verts)
            for i in range(3)]
    return size[0], size[2], size[1]


def _wall_length(wall):
    for child in wall.children:
        if child.get('obj_x'):
            return child.location.x
    for mod in wall.modifiers:
        if mod.type == 'NODES' and mod.node_group:
            length = hb_utils.try_get_gn_input(mod, 'Input_2')
            if length is not None:
                return length
    return 0.0


def _edit_z_extent(op):
    return obstacle_z_size(op.height, op.depth, op.obstacle_type, 'WALL')


# ---- Floor and ceiling obstacles: located off the nearest wall ----------
# One that is not on a wall has no frame of its own to be measured in,
# so it borrows the wall it lies nearest to: a distance along that wall
# from one of its ends, and a distance off its face.

def _wall_thickness(wall):
    try:
        return float(hb_types.GeoNodeWall(wall).get_input('Thickness'))
    except Exception:
        return 0.0


def reference_wall(obj, name=''):
    """The wall a floor or ceiling obstacle is measured from: the one
    named, else the nearest wall in its scene - one it lies in front of
    before one it lies past the end of. None for an obstacle on a wall,
    one parented to something else, or a scene with no walls."""
    if obj.parent is not None:
        return None
    if name:
        wall = bpy.data.objects.get(name)
        if wall is not None and wall.get('IS_WALL_BP'):
            return wall
    scenes = obj.users_scene
    pool = scenes[0].objects if scenes else bpy.data.objects
    best = None
    for wall in pool:
        if not wall.get('IS_WALL_BP') or wall.hide_viewport:
            continue
        length = _wall_length(wall)
        if length <= 0.0:
            continue
        p = wall.matrix_world.inverted() @ obj.location
        dx = max(-p.x, 0.0, p.x - length)
        dy = max(-p.y, 0.0, p.y - _wall_thickness(wall))
        key = (dx > 0.0, math.hypot(dx, dy))
        if best is None or key < best[0]:
            best = (key, wall)
    return best[1] if best else None


def _footprint_on_wall(obj, wall):
    """(along, across): how much of the wall's length and how much room
    off its face the obstacle's plan outline takes, turned as it lies."""
    verts = [v.co for v in obj.data.vertices] if obj.type == 'MESH' else []
    if not verts:
        return 0.0, 0.0
    fx = max(v.x for v in verts) - min(v.x for v in verts)
    fy = max(v.y for v in verts) - min(v.y for v in verts)
    a = obj.rotation_euler.z - wall.matrix_world.to_euler().z
    c, n = abs(math.cos(a)), abs(math.sin(a))
    return fx * c + fy * n, fx * n + fy * c


def _floor_location(obj, wall, anchor_x):
    """(from_side, from_wall) of a floor or ceiling obstacle off wall."""
    along, across = _footprint_on_wall(obj, wall)
    p = wall.matrix_world.inverted() @ obj.location
    left = p.x - along / 2
    length = _wall_length(wall)
    from_side = length - left - along if anchor_x == 'RIGHT' else left
    thickness = _wall_thickness(wall)
    if p.y > thickness / 2:
        from_wall = p.y - thickness - across / 2
    else:
        from_wall = -p.y - across / 2
    return from_side, from_wall


def _place_off_wall(obj, wall, anchor_x, from_side, from_wall):
    """Move a floor or ceiling obstacle to those distances off wall,
    on the side of the wall it is already on. Its height stays."""
    along, across = _footprint_on_wall(obj, wall)
    p = wall.matrix_world.inverted() @ obj.location
    length = _wall_length(wall)
    left = length - from_side - along if anchor_x == 'RIGHT' else from_side
    thickness = _wall_thickness(wall)
    p.x = left + along / 2
    if p.y > thickness / 2:
        p.y = thickness + from_wall + across / 2
    else:
        p.y = -(from_wall + across / 2)
    world = wall.matrix_world @ p
    obj.location.x = world.x
    obj.location.y = world.y


def _update_edit_anchor_x(self, context):
    # Keep the obstacle where it is: re-express the side distance from
    # the newly picked side.
    if self.anchor_x == self.prev_anchor_x:
        return
    self.prev_anchor_x = self.anchor_x
    span = self.width
    if getattr(self, 'ref_wall_name', ''):
        # Off a wall the obstacle may lie turned to it.
        obj = bpy.data.objects.get(self.target_name)
        wall = bpy.data.objects.get(self.ref_wall_name)
        if obj is not None and wall is not None:
            span = _footprint_on_wall(obj, wall)[0]
    self.from_side = max(self.wall_length - self.from_side - span, 0.0)


def _update_edit_anchor_z(self, context):
    if self.anchor_z == self.prev_anchor_z:
        return
    self.prev_anchor_z = self.anchor_z
    ext = _edit_z_extent(self)
    if self.anchor_z == 'TOP':
        self.from_floor = self.from_floor + ext
    else:
        self.from_floor = max(self.from_floor - ext, 0.0)


def obstacle_state(obj):
    """An obstacle's size and, on a wall, where it is - as the edit dialog
    and the SELECTED tab show them, and apply_obstacle takes them."""
    from types import SimpleNamespace
    w, h, d = _obstacle_size(obj)
    st = SimpleNamespace(
        width=w, height=h, depth=d,
        obstacle_type=obj.get('OBSTACLE_TYPE', 'CUSTOM_RECT'),
        blocks_placement=bool(obj.get(OBSTACLE_BLOCKS_TAG)),
        anchor_x=obj.get('OBSTACLE_ANCHOR_X', 'LEFT'),
        anchor_z=obj.get('OBSTACLE_ANCHOR_Z', 'BOTTOM'),
        wall_length=0.0, from_side=0.0, from_floor=0.0,
        ref_wall_name='', from_wall=0.0)
    wall = _obstacle_wall(obj)
    if wall is not None:
        # From the parent chain, not matrix_world: that lags a change just
        # made until the depsgraph runs
        local = (obj.matrix_parent_inverse @ obj.matrix_basis).translation
        st.wall_length = _wall_length(wall)
        left = local.x - w / 2
        st.from_side = st.wall_length - left - w if st.anchor_x == 'RIGHT' else left
        ext = obstacle_z_size(h, d, st.obstacle_type, 'WALL')
        bottom = local.z - ext / 2
        st.from_floor = bottom + ext if st.anchor_z == 'TOP' else bottom
    else:
        ref = reference_wall(obj)
        if ref is not None:
            st.ref_wall_name = ref.name
            st.wall_length = _wall_length(ref)
            st.from_side, st.from_wall = _floor_location(
                obj, ref, st.anchor_x)
    return st


def apply_obstacle(obj, s):
    """Build the obstacle at s's size and, on a wall, place it where s
    says (see obstacle_state)."""
    obs_type = obj.get('OBSTACLE_TYPE', 'CUSTOM_RECT')
    surface = obj.get('OBSTACLE_SURFACE', 'WALL')
    wall = _obstacle_wall(obj)
    on_wall = wall is not None
    # Older floor obstacles were built standing up like wall plates
    # and carry no size props; they keep that shape so an edit does
    # not swap their height and depth around.
    build_surface = ('WALL' if on_wall
                     or 'OBSTACLE_WIDTH' not in obj else surface)
    old_w, old_h, old_d = _obstacle_size(obj)
    old_z = obstacle_z_size(old_h, old_d, obs_type, build_surface)
    mesh = obj.data
    if mesh.users > 1:
        mesh = mesh.copy()
        obj.data = mesh
    build_obstacle_mesh(mesh, s.width, s.height, s.depth,
                        obs_type, build_surface)
    obj['OBSTACLE_WIDTH'] = s.width
    obj['OBSTACLE_HEIGHT'] = s.height
    obj['OBSTACLE_DEPTH'] = s.depth
    obj['MENU_ID'] = 'HOME_BUILDER_MT_obstacle_commands'
    if s.blocks_placement:
        obj[OBSTACLE_BLOCKS_TAG] = True
    else:
        obj.pop(OBSTACLE_BLOCKS_TAG, None)

    if on_wall:
        local = (obj.matrix_parent_inverse @ obj.matrix_basis).translation
        try:
            thickness = hb_types.GeoNodeWall(wall).get_input('Thickness')
        except Exception:
            thickness = 0.0
        if local.y > thickness / 2:
            local.y = thickness + s.depth / 2
        else:
            local.y = -s.depth / 2
        if s.anchor_x == 'RIGHT':
            left = s.wall_length - s.from_side - s.width
        else:
            left = s.from_side
        local.x = left + s.width / 2
        ext = obstacle_z_size(s.height, s.depth, obs_type, 'WALL')
        bottom = (s.from_floor - ext if s.anchor_z == 'TOP'
                  else s.from_floor)
        local.z = bottom + ext / 2
        obj['OBSTACLE_ANCHOR_X'] = s.anchor_x
        obj['OBSTACLE_ANCHOR_Z'] = s.anchor_z
        # In the wall's frame through the parent inverse (matrix_world
        # lags a change just made)
        obj.location = obj.matrix_parent_inverse.inverted() @ local
    elif surface != 'CEILING':
        # Keep a floor obstacle sitting on the floor as it grows.
        new_z = obstacle_z_size(s.height, s.depth, obs_type,
                                build_surface)
        obj.location.z += (new_z - old_z) / 2
    if not on_wall:
        ref = (reference_wall(obj, s.ref_wall_name)
               if getattr(s, 'ref_wall_name', '') else None)
        if ref is not None:
            _place_off_wall(obj, ref, s.anchor_x, s.from_side, s.from_wall)
            obj['OBSTACLE_ANCHOR_X'] = s.anchor_x


# Lines 2 and 3 of an obstacle's name on drawings; the object's own name
# is line 1.
OBSTACLE_NAME_LINES = ('OBSTACLE_NAME_LINE_2', 'OBSTACLE_NAME_LINE_3')
# Set on an obstacle whose Name was cleared: the object itself always has
# a name, so the empty field is kept here and drawings leave it unnamed.
OBSTACLE_NAME_BLANK = 'OBSTACLE_NAME_BLANK'


def drawing_name(obj):
    """The obstacle's name as its Name field shows it."""
    return "" if obj.get(OBSTACLE_NAME_BLANK) else obj.name


def set_drawing_name(obj, text):
    """Name the obstacle; an empty name leaves it unnamed on drawings."""
    text = text.strip()
    if not text:
        if not obj.get(OBSTACLE_NAME_BLANK):
            obj[OBSTACLE_NAME_BLANK] = True
        return
    if OBSTACLE_NAME_BLANK in obj:
        del obj[OBSTACLE_NAME_BLANK]
    if text != obj.name:
        obj.name = text


def set_name_line(obj, index, text):
    """Store one of an obstacle's extra name lines; empty removes it."""
    key = OBSTACLE_NAME_LINES[index]
    text = text.strip()
    if text:
        if obj.get(key) != text:
            obj[key] = text
    elif key in obj:
        del obj[key]


class home_builder_obstacles_OT_edit_obstacle(bpy.types.Operator):
    bl_idname = "home_builder_obstacles.edit_obstacle"
    bl_label = "Obstacle Properties"
    bl_description = "Name, size and position of the selected obstacle"
    bl_options = {'REGISTER', 'UNDO'}

    obstacle_name: bpy.props.StringProperty(
        name="Name",
        description="What the obstacle is. Drawings label it with this "
                    "name. Leave empty for no name on drawings")  # type: ignore
    name_line_2: bpy.props.StringProperty(
        name="Line 2",
        description="Second line of the name on drawings. Leave empty for "
                    "a one-line name")  # type: ignore
    name_line_3: bpy.props.StringProperty(
        name="Line 3",
        description="Third line of the name on drawings")  # type: ignore
    width: bpy.props.FloatProperty(name="Width", default=0.07, min=0.001, unit='LENGTH')  # type: ignore
    height: bpy.props.FloatProperty(name="Height", default=0.1143, min=0.001, unit='LENGTH')  # type: ignore
    depth: bpy.props.FloatProperty(name="Depth", default=0.05, min=0.001, unit='LENGTH')  # type: ignore
    blocks_placement: bpy.props.BoolProperty(
        name="Block Placement",
        description="Products placed along the wall stop at this obstacle "
                    "instead of being placed over it")  # type: ignore
    # Edits apply live once the dialog is open; the obstacle as it was
    # is kept so Cancel can restore it.
    live: bpy.props.BoolProperty(
        default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    orig_size: bpy.props.FloatVectorProperty(
        size=3, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    orig_location: bpy.props.FloatVectorProperty(
        size=3, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    orig_anchor: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    target_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    anchor_x: bpy.props.EnumProperty(
        name="Anchor Side",
        items=[('LEFT', "Left", "Locate the obstacle by its left edge, "
                                "measured from the wall's left end"),
               ('RIGHT', "Right", "Locate the obstacle by its right edge, "
                                  "measured from the wall's right end")],
        default='LEFT', update=_update_edit_anchor_x)  # type: ignore
    anchor_z: bpy.props.EnumProperty(
        name="Anchor Height",
        items=[('BOTTOM', "Bottom", "Locate the obstacle by its bottom "
                                    "edge off the floor"),
               ('TOP', "Top", "Locate the obstacle by its top edge off "
                              "the floor")],
        default='BOTTOM', update=_update_edit_anchor_z)  # type: ignore
    prev_anchor_x: bpy.props.StringProperty(
        default='LEFT', options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    prev_anchor_z: bpy.props.StringProperty(
        default='BOTTOM', options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    obstacle_type: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    wall_length: bpy.props.FloatProperty(
        options={'HIDDEN', 'SKIP_SAVE'}, unit='LENGTH')  # type: ignore
    from_side: bpy.props.FloatProperty(
        name="From Side",
        description="Distance from the wall end on the anchor side to "
                    "the obstacle's edge on that side",
        unit='LENGTH')  # type: ignore
    from_floor: bpy.props.FloatProperty(
        name="From Floor",
        description="Height of the obstacle's anchor edge (bottom or "
                    "top) off the floor",
        unit='LENGTH')  # type: ignore
    # A floor or ceiling obstacle is measured off the wall nearest it.
    ref_wall_name: bpy.props.StringProperty(
        options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    from_wall: bpy.props.FloatProperty(
        name="Off Wall",
        description="Distance from the face of the nearest wall to the "
                    "obstacle's edge on that side",
        unit='LENGTH')  # type: ignore

    @classmethod
    def poll(cls, context):
        return context.active_object and context.active_object.get('IS_OBSTACLE')

    def invoke(self, context, event):
        obj = context.active_object
        self.live = False
        self.target_name = obj.name
        self.obstacle_name = drawing_name(obj)
        self.name_line_2 = obj.get(OBSTACLE_NAME_LINES[0], "")
        self.name_line_3 = obj.get(OBSTACLE_NAME_LINES[1], "")
        self.width, self.height, self.depth = _obstacle_size(obj)
        self.obstacle_type = obj.get('OBSTACLE_TYPE', 'CUSTOM_RECT')
        self.blocks_placement = bool(obj.get(OBSTACLE_BLOCKS_TAG))
        ax = obj.get('OBSTACLE_ANCHOR_X', 'LEFT')
        az = obj.get('OBSTACLE_ANCHOR_Z', 'BOTTOM')
        # Set the previous anchors first so the update callbacks see no
        # change and leave the distances alone.
        self.prev_anchor_x = ax
        self.prev_anchor_z = az
        self.anchor_x = ax
        self.anchor_z = az
        wall = _obstacle_wall(obj)
        if wall is not None:
            local = wall.matrix_world.inverted() @ obj.matrix_world.translation
            self.wall_length = _wall_length(wall)
            left = local.x - self.width / 2
            if ax == 'RIGHT':
                self.from_side = self.wall_length - left - self.width
            else:
                self.from_side = left
            ext = _edit_z_extent(self)
            bottom = local.z - ext / 2
            self.from_floor = bottom + ext if az == 'TOP' else bottom
        else:
            ref = reference_wall(obj)
            self.ref_wall_name = ref.name if ref is not None else ''
            if ref is not None:
                self.wall_length = _wall_length(ref)
                self.from_side, self.from_wall = _floor_location(
                    obj, ref, ax)
        self.orig_size = (self.width, self.height, self.depth)
        self.orig_location = obj.location
        self.orig_anchor = ax + '|' + az
        self.live = True
        return context.window_manager.invoke_props_dialog(self, width=360)

    def _target(self, context):
        """The obstacle the dialog opened on (a popup's context may not
        carry the active object)."""
        obj = bpy.data.objects.get(self.target_name) if self.target_name             else None
        return obj if obj is not None else context.active_object

    def check(self, context):
        """Called by the dialog after every edit: show it on the
        obstacle straight away (Cancel puts it back)."""
        if self.live:
            self.apply(context)
        return True

    def cancel(self, context):
        """Dismissed without OK: put the obstacle back as it was."""
        if not self.live:
            return
        self.live = False
        obj = self._target(context)
        if obj is None or not obj.get('IS_OBSTACLE'):
            return
        ax, _sep, az = self.orig_anchor.partition('|')
        self.width, self.height, self.depth = self.orig_size
        self.anchor_x = self.prev_anchor_x = ax or 'LEFT'
        self.anchor_z = self.prev_anchor_z = az or 'BOTTOM'
        self.apply(context)
        obj.location = self.orig_location

    def execute(self, context):
        obj = self._target(context)
        if obj is None or not obj.get('IS_OBSTACLE'):
            return {'CANCELLED'}
        set_name_line(obj, 0, self.name_line_2)
        set_name_line(obj, 1, self.name_line_3)
        self.apply(context)
        # Last: the rest finds the obstacle by the name it opened with.
        set_drawing_name(obj, self.obstacle_name)
        return {'FINISHED'}

    def apply(self, context):
        """Build the obstacle at the dialog's size and place it."""
        obj = self._target(context)
        if obj is None or not obj.get('IS_OBSTACLE'):
            return
        apply_obstacle(obj, self)

    def draw(self, context):
        layout = self.layout
        obj = context.active_object
        col = layout.column(align=True)
        col.prop(self, "obstacle_name")
        col.prop(self, "name_line_2")
        col.prop(self, "name_line_3")
        col = layout.column(align=True)
        col.prop(self, "width")
        col.prop(self, "height")
        col.prop(self, "depth")
        if obj is not None and _obstacle_wall(obj) is not None:
            layout.prop(self, "blocks_placement")
            from .. import hb_props_obstacles
            row = layout.row()
            hb_props_obstacles.draw_anchor_point(row, self, 'anchor_x',
                                                 'anchor_z')
            col = row.column(align=True)
            col.label(text="Location")
            col.prop(self, "from_side", text=self.anchor_x.title())
            col.prop(self, "from_floor", text=self.anchor_z.title())
        elif self.ref_wall_name:
            col = layout.column(align=True)
            col.label(text="Location, from %s" % self.ref_wall_name)
            row = col.row(align=True)
            row.prop(self, "anchor_x", expand=True)
            col.prop(self, "from_side",
                     text="From %s End" % self.anchor_x.title())
            col.prop(self, "from_wall")


class home_builder_obstacles_OT_pick_obstacle(bpy.types.Operator):
    """Choose which obstacle to place, then place it"""
    bl_idname = "home_builder_obstacles.pick_obstacle"
    bl_label = "Place Obstacle"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        from .. import hb_props_obstacles
        hb_obs = context.scene.hb_obstacles
        if hb_obs.obstacle_type.startswith('HEADER_'):
            first = hb_props_obstacles.first_obstacle_type()
            if first:
                hb_obs.obstacle_type = first
        return context.window_manager.invoke_props_dialog(
            self, width=300, confirm_text="Place")

    def draw(self, context):
        hb_obs = context.scene.hb_obstacles
        layout = self.layout
        layout.prop(hb_obs, "obstacle_type", text="")
        col = layout.column(align=True)
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(hb_obs, "obstacle_width", text="Width")
        col.prop(hb_obs, "obstacle_height", text="Height")
        col.prop(hb_obs, "obstacle_depth", text="Depth")
        col.prop(hb_obs, "obstacle_height_from_floor", text="From Floor")
        data = hb_obs.get_obstacle_data()
        if data and data[8] == 'WALL':
            from .. import hb_props_obstacles
            hb_props_obstacles.draw_anchor_point(
                layout, hb_obs, 'obstacle_anchor_x', 'obstacle_anchor_z')

    def execute(self, context):
        if context.scene.hb_obstacles.obstacle_type.startswith('HEADER_'):
            self.report({'WARNING'}, "Pick an obstacle, not a heading")
            return {'CANCELLED'}
        bpy.ops.home_builder_obstacles.place_obstacle('INVOKE_DEFAULT')
        return {'FINISHED'}


# =============================================================================
# REGISTRATION
# =============================================================================

classes = (
    home_builder_obstacles_OT_place_obstacle,
    home_builder_obstacles_OT_pick_obstacle,
    home_builder_obstacles_OT_delete_obstacle,
    home_builder_obstacles_OT_duplicate_obstacle,
    home_builder_obstacles_OT_select_obstacles,
    home_builder_obstacles_OT_select_obstacle,
    home_builder_obstacles_OT_edit_obstacle,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)

def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
