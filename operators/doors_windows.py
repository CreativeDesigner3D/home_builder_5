import bpy
import gpu
import blf
from gpu_extras.batch import batch_for_shader
from bpy_extras import view3d_utils
from .. import hb_house, hb_types, hb_snap, hb_placement, units
import math
from mathutils import Vector
from ..hb_details import GeoNodeText
from ..product_libraries.common import door_window_geo
from . import tool_session


def _resolve_door_window_bp(obj, flag=None):
    """The door/window cage for ``obj``: the object itself or its
    nearest ancestor carrying a door/window BP flag. Generated 3D
    geometry children route selection and menu commands back to their
    cage through this. ``flag`` narrows the match to one kind."""
    while obj is not None:
        if obj.get('IS_ENTRY_DOOR_BP') or obj.get('IS_WINDOW_BP'):
            if flag is None or obj.get(flag):
                return obj
            return None
        obj = obj.parent
    return None


# Single door swing options: (label, {geo node inputs})
SINGLE_DOOR_SWINGS = [
    ('Inside Left',   {'Swing Inside': True,  'Is Left': True,  'Is Double': False}),
    ('Inside Right',  {'Swing Inside': True,  'Is Left': False, 'Is Double': False}),
    ('Outside Left',  {'Swing Inside': False, 'Is Left': True,  'Is Double': False}),
    ('Outside Right', {'Swing Inside': False, 'Is Left': False, 'Is Double': False}),
]

# Double door swing options: (label, {geo node inputs})
DOUBLE_DOOR_SWINGS = [
    ('Inside',  {'Swing Inside': True,  'Is Double': True}),
    ('Outside', {'Swing Inside': False, 'Is Double': True}),
]


def _draw_placement_dim_text(x, y, text, color):
    """Draw centered text at screen position for placement dimensions."""
    font_id = 0
    blf.size(font_id, 13)
    blf.color(font_id, *color)
    w, h = blf.dimensions(font_id, text)
    blf.position(font_id, x - w / 2, y - h / 2, 0)
    blf.draw(font_id, text)


def _draw_placement_dimensions(op):
    """GPU draw callback: renders placement preview dimensions for door/window placement.
    Reads live state from the operator every frame."""
    if not getattr(op, '_dims_visible', False):
        return
    wall_obj = getattr(op, 'selected_wall', None)
    if wall_obj is None:
        return
    try:
        if wall_obj.name not in bpy.data.objects:
            return
    except (ReferenceError, AttributeError):
        return

    region = getattr(op, 'region', None)
    if region is None:
        return
    rv3d = region.data
    if rv3d is None:
        return

    placed = op.get_placed_object()
    if placed is None:
        return

    obj_height = op.get_placed_object_height()
    placement_x = op.placement_x
    gap_left = op.gap_left_boundary
    gap_right = op.gap_right_boundary
    z_offset = op.get_two_point_z_offset(bpy.context)
    hide_total = bool(getattr(op, '_hide_total_width_dim', False))
    # In phase 1 of two-point mode the cursor is a single point, not yet
    # a region — treat width as 0 so left/right offsets measure from cursor.
    obj_width = 0.0 if hide_total else op.get_placed_object_width()

    wall = hb_types.GeoNodeWall(wall_obj)
    # Applied walls are no longer parametric - skip dimension drawing.
    if not wall.has_modifier():
        return
    wall_thickness = wall.get_input('Thickness')

    # Wall coordinate system in world space (XY plane)
    wm = wall_obj.matrix_world
    wall_dir = Vector((wm[0][0], wm[1][0])).normalized()
    wall_perp = Vector((wm[0][1], wm[1][1])).normalized()
    wall_origin_2d = Vector((wm[0][3], wm[1][3]))

    # Z position for dim drawing: centered on the placed object
    dim_z_world = wm[2][3] + z_offset + obj_height / 2

    # The face of the wall the dims sit just outside of: the thickness
    # face, or for a tool that stands things against either face (Furnish)
    # the one the object is on
    on_far_face = bool(getattr(op, '_far_side', True))
    front_offset = wall_thickness if on_far_face else 0.0
    # Measured to the object's centerline, not its two ends (a toilet, a sink)
    to_centre = bool(getattr(op, '_dims_to_centre', False)) and not hide_total and obj_width > 0

    def world_pt(local_x):
        base_2d = wall_origin_2d + wall_dir * local_x + wall_perp * front_offset
        return Vector((base_2d.x, base_2d.y, dim_z_world))

    placed_left_x = placement_x
    placed_right_x = placement_x + obj_width

    pt_gap_left = world_pt(gap_left)
    pt_placed_left = world_pt(placed_left_x)
    pt_placed_right = world_pt(placed_right_x)
    pt_gap_right = world_pt(gap_right)

    def proj(p):
        return view3d_utils.location_3d_to_region_2d(region, rv3d, p)

    s_gap_left = proj(pt_gap_left)
    s_placed_left = proj(pt_placed_left)
    s_placed_right = proj(pt_placed_right)
    s_gap_right = proj(pt_gap_right)

    if any(s is None for s in (s_gap_left, s_placed_left, s_placed_right, s_gap_right)):
        return

    # Perpendicular offset direction in screen space, away from the wall body
    face_vec = s_gap_right - s_gap_left
    if face_vec.length < 2:
        return
    face_dir_n = face_vec.normalized()
    offset_dir = Vector((-face_dir_n.y, face_dir_n.x))

    # Flip offset_dir if needed so it points away from wall mid-line
    wall_mid_world = Vector((
        wall_origin_2d.x + wall_perp.x * (wall_thickness / 2),
        wall_origin_2d.y + wall_perp.y * (wall_thickness / 2),
        dim_z_world,
    ))
    wall_mid_screen = proj(wall_mid_world)
    if wall_mid_screen is not None:
        face_mid_screen = (s_gap_left + s_gap_right) / 2
        if (wall_mid_screen - face_mid_screen).dot(offset_dir) > 0:
            offset_dir = -offset_dir

    offset_px = 20
    tick_half = 5
    dim_color = (0.0, 0.85, 1.0, 0.85)
    leader_color = (0.0, 0.85, 1.0, 0.3)
    if getattr(op, '_gap_snap', None) == 'CENTER':
        # Snapped to the middle of the space: green, as the cabinets' dims go
        dim_color = (0.30, 0.95, 0.40, 1.0)
        leader_color = (0.30, 0.95, 0.40, 0.4)

    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    tick_dir = Vector((-offset_dir.y, offset_dir.x))
    unit_settings = bpy.context.scene.unit_settings

    # Build dim segment list: (distance_meters, screen_from, screen_to)
    segments = []
    left_dist = placed_left_x - gap_left
    right_dist = gap_right - placed_right_x
    width_dist = obj_width

    s_centre = None
    if to_centre:
        centre_x = placement_x + obj_width / 2.0
        s_centre = proj(world_pt(centre_x))
    if s_centre is not None:
        if centre_x - gap_left > units.inch(0.5):
            segments.append((centre_x - gap_left, s_gap_left, s_centre))
        if gap_right - centre_x > units.inch(0.5):
            segments.append((gap_right - centre_x, s_centre, s_gap_right))
    else:
        if left_dist > units.inch(0.5):
            segments.append((left_dist, s_gap_left, s_placed_left))
        if not hide_total and width_dist > units.inch(0.5):
            segments.append((width_dist, s_placed_left, s_placed_right))
        if right_dist > units.inch(0.5):
            segments.append((right_dist, s_placed_right, s_gap_right))

    gpu.state.blend_set('ALPHA')

    for dist, p_from, p_to in segments:
        a = p_from + offset_dir * offset_px
        b = p_to + offset_dir * offset_px

        shader.bind()

        # Leader lines (faint)
        gpu.state.line_width_set(1.0)
        shader.uniform_float("color", leader_color)
        for fp, dp in [(p_from, a), (p_to, b)]:
            batch = batch_for_shader(shader, 'LINES', {"pos": [(fp.x, fp.y), (dp.x, dp.y)]})
            batch.draw(shader)

        # Dim line
        gpu.state.line_width_set(1.5)
        shader.uniform_float("color", dim_color)
        batch = batch_for_shader(shader, 'LINES', {"pos": [(a.x, a.y), (b.x, b.y)]})
        batch.draw(shader)

        # Tick marks
        for p in [a, b]:
            t1 = p + tick_dir * tick_half
            t2 = p - tick_dir * tick_half
            batch = batch_for_shader(shader, 'LINES', {"pos": [(t1.x, t1.y), (t2.x, t2.y)]})
            batch.draw(shader)

        # Text label
        mid = (a + b) / 2 + offset_dir * 12
        text = units.unit_to_string(unit_settings, dist)
        _draw_placement_dim_text(mid.x, mid.y, text, dim_color)

    if s_centre is not None:
        # The centerline itself: on the floor, from the wall's face out
        # past the front of the object
        try:
            depth = hb_types.GeoNodeCage(placed).get_input('Dim Y')
        except Exception:
            depth = 0.0
        out = wall_perp if on_far_face else -wall_perp
        base = wall_origin_2d + wall_dir * centre_x + wall_perp * front_offset
        tip = base + out * (depth + units.inch(8))
        floor_z = wm[2][3] + z_offset
        s_a = proj(Vector((base.x, base.y, floor_z)))
        s_b = proj(Vector((tip.x, tip.y, floor_z)))
        run = (s_b - s_a) if (s_a is not None and s_b is not None) else None
        if run is not None and run.length > 1.0:
            centre_color = (1.0, 0.62, 0.1, 0.95)
            length = run.length
            along = run / length
            # Long dash, short dash
            pts, pos, n = [], 0.0, 0
            while pos < length:
                end = min(pos + (14.0 if n % 2 == 0 else 4.0), length)
                pts += [tuple(s_a + along * pos), tuple(s_a + along * end)]
                pos, n = end + 4.0, n + 1
            shader.bind()
            gpu.state.line_width_set(1.5)
            shader.uniform_float("color", centre_color)
            batch_for_shader(shader, 'LINES', {"pos": pts}).draw(shader)
            label = s_b + along * 12
            _draw_placement_dim_text(label.x, label.y, "CL", centre_color)

    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


class WallObjectPlacementMixin(hb_placement.PlacementMixin):
    """
    Extended placement mixin for objects placed on walls (doors, windows, cabinets).
    Adds support for left/right offset and width input.
    """
    
    # Track which direction offset is measured from
    offset_from_right: bool = False
    
    # Track if user has explicitly set position (don't follow mouse)
    position_locked: bool = False
    
    # Wall context
    selected_wall = None
    wall_length: float = 0
    placement_x: float = 0
    PLACES_ON_CURVED_WALLS = False  # see set_position_on_curved_wall
    
    # Gap boundaries for offset calculations
    gap_left_boundary: float = 0
    gap_right_boundary: float = 0
    
    # Placement dimensions GPU draw state
    _dim_draw_handle = None
    _dims_visible = False
    _hide_total_width_dim = False

    # None | 'CENTER': the object is held on the middle of its gap
    _gap_snap = None
    CENTER_SNAP_ENGAGE = units.inch(4.0)
    CENTER_SNAP_RELEASE = units.inch(5.0)

    def snap_to_gap_center(self, cursor_x, gap_start, gap_end, obj_width, snap_x):
        """Hold the object on the middle of the free stretch of wall it
        is over - between the wall's ends, the walls meeting it and what
        is already on it - while the cursor is near that middle, as
        cabinets are. A little further is needed to let go than to catch,
        so it does not flicker at the edge. Returns the left end to use."""
        center = (gap_start + gap_end) / 2.0
        reach = self.CENTER_SNAP_RELEASE if self._gap_snap == 'CENTER' else self.CENTER_SNAP_ENGAGE
        if obj_width < (gap_end - gap_start) and abs(cursor_x - center) < reach:
            self._gap_snap = 'CENTER'
            return center - obj_width / 2.0
        self._gap_snap = None
        return snap_x

    
    def get_view_distance(self, context):
        """Get the current view distance for scaling UI elements."""
        try:
            for area in context.screen.areas:
                if area.type == 'VIEW_3D':
                    for space in area.spaces:
                        if space.type == 'VIEW_3D':
                            return space.region_3d.view_distance
        except:
            pass
        return 10.0
    
    def create_placement_dimensions(self):
        """Register a GPU draw handler for placement preview dimensions.
        Replaces the legacy GeoNodeDimension scene-object approach."""
        self._dim_draw_handle = None
        self._dims_visible = False
        self._hide_total_width_dim = False
        self._dim_draw_handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_placement_dimensions, (self,), 'WINDOW', 'POST_PIXEL')

    def update_placement_dimensions(self, context, obj_width, obj_height, wall_thickness, z_offset=0):
        """Mark dimensions as visible. The GPU draw handler reads live state
        from the operator every frame, so the obj_width / obj_height /
        wall_thickness / z_offset arguments are unused — preserved for
        API compatibility with the legacy implementation and with callers."""
        self._dims_visible = True
        self._hide_total_width_dim = False

    def hide_placement_dimensions(self):
        """Hide all placement dimensions."""
        self._dims_visible = False

    def delete_placement_dimensions(self):
        """Remove the GPU draw handler."""
        if getattr(self, '_dim_draw_handle', None) is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(self._dim_draw_handle, 'WINDOW')
            except (ValueError, RuntimeError):
                pass
            self._dim_draw_handle = None
        self._dims_visible = False

    
    def get_placed_object(self):
        """Override this to return the object being placed."""
        raise NotImplementedError
    
    def get_placed_object_width(self) -> float:
        """Override this to return the width of the object being placed."""
        raise NotImplementedError
    
    def set_placed_object_width(self, width: float):
        """Override this to set the width of the object being placed."""
        raise NotImplementedError
    
    def get_default_typing_target(self):
        """Default to width when user starts typing numbers."""
        return hb_placement.TypingTarget.WIDTH
    
    def handle_typing_event(self, event) -> bool:
        """Extended to handle arrow keys and W for switching input mode.
        
        Workflow: type 30 → left arrow → type 5 → Enter
        = set width to 30", then place 5" from left edge.
        
        Switching modes (arrow keys, W, H) applies the current value
        first, then clears and starts the new input mode.
        """
        
        if event.value == 'PRESS':
            # Left arrow - apply current value, switch to offset from left
            if event.type == 'LEFT_ARROW':
                self.offset_from_right = False
                if self.placement_state == hb_placement.PlacementState.TYPING and self.typed_value:
                    self.apply_typed_value()
                self.start_typing(hb_placement.TypingTarget.OFFSET_X)
                return True
            
            # Right arrow - apply current value, switch to offset from right
            if event.type == 'RIGHT_ARROW':
                self.offset_from_right = True
                if self.placement_state == hb_placement.PlacementState.TYPING and self.typed_value:
                    self.apply_typed_value()
                self.start_typing(hb_placement.TypingTarget.OFFSET_RIGHT)
                return True
            
            # W - apply current value, switch to width
            if event.type == 'W':
                if self.placement_state == hb_placement.PlacementState.TYPING and self.typed_value:
                    self.apply_typed_value()
                self.start_typing(hb_placement.TypingTarget.WIDTH)
                return True
            
            # H - apply current value, switch to height
            if event.type == 'H':
                if self.placement_state == hb_placement.PlacementState.TYPING and self.typed_value:
                    self.apply_typed_value()
                self.start_typing(hb_placement.TypingTarget.HEIGHT)
                return True
        
        # Fall back to base typing handler
        return super().handle_typing_event(event)
    
    def apply_typed_value(self):
        """Apply typed value based on current target."""
        parsed = self.parse_typed_distance()
        if parsed is None:
            self.stop_typing()
            return
        
        obj = self.get_placed_object()
        if not obj:
            self.stop_typing()
            return

        # A typed value puts it where it was typed, not on the middle
        self._gap_snap = None

        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            # Offset from left
            self.placement_x = parsed
            obj.location.x = parsed
            self.offset_from_right = False
            self.position_locked = True  # Lock position after explicit input
            
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            # Offset from right - calculate X from right edge
            if self.selected_wall:
                obj_width = self.get_placed_object_width()
                self.placement_x = self.wall_length - parsed - obj_width
                obj.location.x = self.placement_x
            self.offset_from_right = True
            self.position_locked = True  # Lock position after explicit input
            
        elif self.typing_target == hb_placement.TypingTarget.WIDTH:
            self.set_placed_object_width(parsed)
            # Recalculate position if offset from right
            if self.offset_from_right and self.selected_wall:
                # Keep right edge in same place
                self.update_position_for_width_change()
                
        elif self.typing_target == hb_placement.TypingTarget.HEIGHT:
            self.set_placed_object_height(parsed)
        
        self.stop_typing()
    
    def set_placed_object_height(self, height: float):
        """Override this to set height. Default does nothing."""
        pass

    def get_placed_object_height(self) -> float:
        """Override to return the placed object's height (Z dim)."""
        return 0.0

    def set_placed_object_depth(self, depth: float):
        """Override to set the placed object's depth (Y dim, matched to wall thickness)."""
        pass

    def get_two_point_z_offset(self, context) -> float:
        """Override to return the placement Z offset.
        Default 0 (doors). Windows override to props.window_height_from_floor."""
        return 0.0

    def update_position_for_width_change(self):
        """Recalculate X position after width change when offset from right."""
        pass
    
    def on_typed_value_changed(self):
        """Update preview as user types."""
        if not self.typed_value:
            return
            
        parsed = self.parse_typed_distance()
        if parsed is None:
            return
            
        obj = self.get_placed_object()
        if not obj:
            return

        self._gap_snap = None

        if self.typing_target == hb_placement.TypingTarget.OFFSET_X:
            self.placement_x = parsed
            obj.location.x = parsed
            
        elif self.typing_target == hb_placement.TypingTarget.OFFSET_RIGHT:
            if self.selected_wall:
                obj_width = self.get_placed_object_width()
                self.placement_x = self.wall_length - parsed - obj_width
                obj.location.x = self.placement_x
                
        elif self.typing_target == hb_placement.TypingTarget.WIDTH:
            self.set_placed_object_width(parsed)
            
        elif self.typing_target == hb_placement.TypingTarget.HEIGHT:
            self.set_placed_object_height(parsed)
        
        # Refresh dimensions after value change
        self.refresh_placement_dimensions()
    
    def refresh_placement_dimensions(self):
        """Override in subclass to refresh dimensions after typing changes."""
        pass
    
    def get_offset_display(self, context) -> str:
        """Get formatted offset string showing distance from appropriate edge."""
        unit_settings = context.scene.unit_settings
        obj_width = self.get_placed_object_width()
        
        if self.offset_from_right:
            offset_from_right = self.wall_length - self.placement_x - obj_width
            return f"Offset (→): {units.unit_to_string(unit_settings, offset_from_right)}"
        else:
            return f"Offset (←): {units.unit_to_string(unit_settings, self.placement_x)}"
    
    def cut_wall(self, wall_obj, cutting_obj):
        """Add a boolean modifier to the wall to cut a hole for the door/window."""
        return cut_wall(wall_obj, cutting_obj)

    def find_nearest_wall_to_cursor(self, threshold=0.3):
        """Find the closest wall to the current hit location in 2D plan-view
        distance. Used as a fallback when the raycast misses a wall directly,
        which gives placement a softer "snap zone" around each wall and
        eliminates jitter at the wall's edge.

        Returns the wall BP object or None.
        """
        if not self.hit_location:
            return None
        cursor_xy = Vector((self.hit_location[0], self.hit_location[1]))
        best_wall = None
        best_dist = threshold
        placed = self.get_placed_object()
        space = getattr(bpy.context, 'space_data', None)
        for obj in bpy.context.view_layer.objects:
            if 'IS_WALL_BP' not in obj:
                continue
            curved = hb_types.is_curved_wall(obj)
            if curved and not self.PLACES_ON_CURVED_WALLS:
                continue
            # A door or window is not cut into a wall nobody can see.
            if not hb_placement.object_shown(obj, space):
                continue
            wall = hb_types.GeoNodeWall(obj)
            if not wall.has_modifier():
                continue
            wall_length = wall.get_input('Length')
            if curved:
                # Measured to the arc, not its chord
                from . import walls as hb_walls
                station, off = hb_walls.curved_wall_station(
                    obj, Vector((cursor_xy.x, cursor_xy.y, 0.0)))
                dist = abs(off)
                if 0.0 < station < wall_length and dist < best_dist:
                    best_dist = dist
                    best_wall = obj
                continue
            wm = obj.matrix_world
            wall_origin = Vector((wm[0][3], wm[1][3]))
            wall_dir_2d = Vector((wm[0][0], wm[1][0]))
            if wall_dir_2d.length < 0.0001:
                continue
            wall_dir_2d.normalize()
            # Project cursor onto wall's local X axis, clamped to wall length
            to_cursor = cursor_xy - wall_origin
            along = to_cursor.dot(wall_dir_2d)
            along_clamped = max(0.0, min(wall_length, along))
            closest = wall_origin + wall_dir_2d * along_clamped
            dist = (cursor_xy - closest).length
            if dist < best_dist:
                best_dist = dist
                best_wall = obj
        return best_wall

    # ========== Two-Point Width Mode (D key) ==========

    def init_two_point_state(self):
        """Initialize two-point width mode state. Call from execute()."""
        self.define_width_mode = False
        self.width_start_set = False
        self.width_start_x = 0.0
        self.width_start_wall = None
        self.width_start_gap = (0.0, 0.0)
        self.last_width_direction = 1
        self.width_locked_in_phase2 = False

    def two_point_in_phase1(self) -> bool:
        return self.define_width_mode and not self.width_start_set

    def two_point_in_phase2(self) -> bool:
        return self.define_width_mode and self.width_start_set

    def update_two_point_phase2_position(self, context):
        """Position the placed object using a captured start point + cursor/typed end."""
        if not self.selected_wall:
            return
        placed = self.get_placed_object()
        if placed is None:
            return

        wall = hb_types.GeoNodeWall(self.selected_wall)
        self.wall_length = wall.get_input('Length')
        wall_thickness = wall.get_input('Thickness')
        obj_height = self.get_placed_object_height()
        z_offset = self.get_two_point_z_offset(context)

        # Cursor in wall-local X
        world_loc = Vector(self.hit_location)
        local_loc = self.selected_wall.matrix_world.inverted() @ world_loc
        cursor_x = local_loc.x

        # Direction follows cursor relative to start
        delta = cursor_x - self.width_start_x
        if abs(delta) > 0.001:
            self.last_width_direction = 1 if delta > 0 else -1

        # Width: cursor-driven unless typed value locked it
        if self.width_locked_in_phase2:
            width = self.get_placed_object_width()
        else:
            width = abs(delta)
            width = hb_snap.snap_value_to_grid(width)
            if width < 0.001:
                width = 0.001
            self.set_placed_object_width(width)

        gap_start, gap_end = self.width_start_gap
        max_width = max(0.0, gap_end - gap_start)
        if width > max_width:
            width = max_width
            self.set_placed_object_width(width)

        if self.last_width_direction > 0:
            snap_x = self.width_start_x
        else:
            snap_x = self.width_start_x - width
        snap_x = max(gap_start, min(snap_x, gap_end - width))

        self.placement_x = snap_x
        self.gap_left_boundary = gap_start
        self.gap_right_boundary = gap_end

        placed.parent = self.selected_wall
        placed.location.x = snap_x
        placed.location.y = 0
        placed.location.z = z_offset
        placed.rotation_euler = (0, 0, 0)
        self.set_placed_object_depth(wall_thickness)

        self.update_placement_dimensions(
            context, width, obj_height, wall_thickness, z_offset)

    def update_two_point_phase1_dimensions(self, context):
        """Show gap-relative offset dims at the cursor while picking the start point.
        The placed object itself stays hidden — caller is responsible for that."""
        placed = self.get_placed_object()
        if not self.selected_wall or placed is None:
            self.hide_placement_dimensions()
            return

        wall = hb_types.GeoNodeWall(self.selected_wall)
        self.wall_length = wall.get_input('Length')
        wall_thickness = wall.get_input('Thickness')
        obj_height = self.get_placed_object_height()
        z_offset = self.get_two_point_z_offset(context)

        world_loc = Vector(self.hit_location)
        local_loc = self.selected_wall.matrix_world.inverted() @ world_loc
        cursor_x = hb_snap.snap_value_to_grid(local_loc.x)

        gap_start, gap_end, _ = self.find_placement_gap(
            self.selected_wall, cursor_x, 0.0, exclude_obj=placed,
            object_z_start=z_offset, object_height=obj_height)
        cursor_x = max(gap_start, min(cursor_x, gap_end))

        self.placement_x = cursor_x
        self.gap_left_boundary = gap_start
        self.gap_right_boundary = gap_end

        # Reuse update_placement_dimensions to mark dims visible, then set
        # the hide-total-width flag so the GPU draw handler skips the total
        # width segment (we only want left/right offsets in phase 1).
        self.update_placement_dimensions(
            context, 0.0, obj_height, wall_thickness, z_offset)
        self._hide_total_width_dim = True

    def handle_two_point_phase1_click(self) -> bool:
        """Capture the start point on a left click in phase 1.
        Returns True if the click was consumed (caller should not place)."""
        if not self.two_point_in_phase1():
            return False
        if not self.selected_wall:
            return False
        placed = self.get_placed_object()
        if placed is None:
            return False
        world_loc = Vector(self.hit_location)
        local_loc = self.selected_wall.matrix_world.inverted() @ world_loc
        start_x = hb_snap.snap_value_to_grid(local_loc.x)
        obj_height = self.get_placed_object_height()
        z_offset = self.get_two_point_z_offset(bpy.context)
        gap_start, gap_end, _ = self.find_placement_gap(
            self.selected_wall, start_x, 0.0, exclude_obj=placed,
            object_z_start=z_offset, object_height=obj_height)
        start_x = max(gap_start, min(start_x, gap_end))
        self.width_start_x = start_x
        self.width_start_wall = self.selected_wall
        self.width_start_gap = (gap_start, gap_end)
        self.width_start_set = True
        self.width_locked_in_phase2 = False
        self.last_width_direction = 1
        return True

    def handle_two_point_rmb_undo(self, event) -> bool:
        """Right-click in phase 2 = soft undo (re-pick start). Returns True if handled."""
        if (event.type == 'RIGHTMOUSE' and event.value == 'PRESS'
                and self.two_point_in_phase2()):
            self.width_start_set = False
            self.width_start_wall = None
            self.width_locked_in_phase2 = False
            return True
        return False

    def _hide_annotations(self, hide):
        """Hide what hangs off the placed object (its swing, its label,
        its type's symbol), or show again what was hidden."""
        hidden = getattr(self, '_hidden_annotations', None)
        if hidden is None:
            hidden = self._hidden_annotations = []
        placed = self.get_placed_object()
        if hide and placed is not None:
            for child in placed.children_recursive:
                if child.visible_get():
                    child.hide_set(True)
                    hidden.append(child.name)
        elif not hide and hidden:
            for name in hidden:
                obj = bpy.data.objects.get(name)
                if obj is not None:
                    obj.hide_set(False)
            hidden.clear()

    def handle_two_point_d_key(self, event) -> bool:
        """D key toggles two-point width mode. Returns True if handled."""
        if (event.type == 'D' and event.value == 'PRESS'
                and self.selected_wall is not None
                and hb_types.is_curved_wall(self.selected_wall)):
            return True         # a width picked along an arc: not yet
        if event.type == 'D' and event.value == 'PRESS':
            if self.placement_state != hb_placement.PlacementState.TYPING:
                self.define_width_mode = not self.define_width_mode
                if not self.define_width_mode:
                    self.width_start_set = False
                    self.width_start_wall = None
                    self.width_locked_in_phase2 = False
                return True
        return False

    def maybe_lock_typed_width(self, was_typing_width: bool):
        """Call after handle_typing_event consumed an event. If the user just
        finished typing a WIDTH value while in phase 2, lock the width so the
        cursor only controls direction, not magnitude."""
        if (was_typing_width
                and self.placement_state != hb_placement.PlacementState.TYPING
                and self.two_point_in_phase2()):
            self.width_locked_in_phase2 = True

    # ========== End Two-Point Width Mode ==========


def cut_wall(wall_obj, cutting_obj):
    """Add a boolean modifier to the wall to cut a hole for the door/window."""
    # Create a unique modifier name based on the cutting object
    mod_name = f"Boolean_{cutting_obj.name}"

    # Check if modifier already exists
    if mod_name in wall_obj.modifiers:
        return wall_obj.modifiers[mod_name]

    # Add boolean modifier
    mod = wall_obj.modifiers.new(name=mod_name, type='BOOLEAN')
    mod.operation = 'DIFFERENCE'
    mod.object = cutting_obj
    mod.solver = 'EXACT'

    # Hide the cutting object from render
    cutting_obj.hide_render = True

    return mod


def _add_swing_annotation(cage_obj, context, inputs=None):
    """A swing annotation under a door cage, driven by the cage's size
    and following the room's Show Door Swings setting."""
    placed = hb_types.GeoNodeCage(cage_obj)
    dim_x = placed.var_input('Dim X', 'dim_x')
    dim_y = placed.var_input('Dim Y', 'dim_y')
    swing = hb_types.GeoNodeDoorSwing()
    swing.create('Door Swing Annotation')
    swing.obj.parent = cage_obj
    swing.driver_input("Dim X", 'dim_x', [dim_x])
    swing.driver_input("Dim Y", 'dim_y', [dim_y])
    for k, v in (inputs or {}).items():
        swing.set_input(k, v)
    if not getattr(context.scene.home_builder, 'show_door_swings', True):
        try:
            swing.obj.hide_set(True)
        except RuntimeError:
            pass  # not yet in the view layer
    return swing


def set_open_doorway(cage_obj, context, is_open):
    """Turn an open doorway into a door (a swing annotation the flips
    act on, no longer flagged as an opening) or a door that came from
    one back into the opening. A door placed as a door is left alone
    when it goes back to no preset."""
    if is_open:
        if not cage_obj.get('HB_FROM_OPEN_DOORWAY'):
            return
        child = door_window_geo._swing_child(cage_obj)
        if child is not None:
            bpy.data.objects.remove(child, do_unlink=True)
        cage_obj['IS_OPEN_DOORWAY'] = True
        del cage_obj['HB_FROM_OPEN_DOORWAY']
        return
    if not cage_obj.get('IS_OPEN_DOORWAY'):
        return
    if door_window_geo._swing_child(cage_obj) is None:
        _add_swing_annotation(cage_obj, context,
                              SINGLE_DOOR_SWINGS[0][1])
    del cage_obj['IS_OPEN_DOORWAY']
    cage_obj['HB_FROM_OPEN_DOORWAY'] = True


def create_wall_object_cage(spec, context):
    """A new door, window or opening cage, sized from the scene's
    defaults, with its label and (doors) swing annotation: (cage, swing
    or None). `spec` is a placement tool class, whose attributes say
    which kind of thing it is."""
    props = context.scene.home_builder
    hb_wm = bpy.context.window_manager.home_builder
    add_on_prefs = hb_wm.get_user_preferences(bpy.context)

    placed = hb_types.GeoNodeCage()
    placed.create(spec.OBJECT_NAME)
    if spec.BP_FLAG:
        placed.obj[spec.BP_FLAG] = True
    if spec.MENU_ID:
        placed.obj['MENU_ID'] = spec.MENU_ID
    placed.set_input('Dim X', getattr(props, spec.WIDTH_PROP_NAME))
    placed.set_input('Dim Y', props.wall_thickness)
    placed.set_input('Dim Z', getattr(props, spec.HEIGHT_PROP_NAME))
    placed.obj.color = add_on_prefs.door_window_color
    if props.show_entry_door_and_window_cages:
        placed.obj.display_type = 'TEXTURED'
    else:
        placed.obj.display_type = 'WIRE'

    dim_x = placed.var_input('Dim X', 'dim_x')
    dim_y = placed.var_input('Dim Y', 'dim_y')
    dim_z = placed.var_input('Dim Z', 'dim_z')

    # Optional swing annotation (door subclasses only)
    swing = None
    if spec.HAS_SWING:
        swing = _add_swing_annotation(placed.obj, context,
                                      spec.INITIAL_SWING_INPUTS)

    if spec.IS_OPEN_DOORWAY:
        placed.obj['IS_OPEN_DOORWAY'] = True

    # Text annotation (open doorways carry no label -- they are
    # just an opening, not a door)
    if spec.TEXT_KIND:
        text = GeoNodeText()
        text.create(spec.TEXT_NAME, spec.TEXT_KIND,
                    props.annotation_text_size)
        text.obj.parent = placed.obj
        text.obj.rotation_euler.x = math.radians(90)
        text.driver_location("x", 'dim_x/2', [dim_x])
        text.driver_location("y", 'dim_y/2', [dim_y])
        text.driver_location("z", 'dim_z/2', [dim_z])
        text.set_alignment('CENTER', 'CENTER')
    return placed, swing


def place_wall_object(context, wall_obj, kind, x, width=None, height=None, z=None):
    """Put a door, window or opening in a wall without the placement
    tool, as a click of it would: `kind` 'DOOR', 'DOUBLE_DOOR', 'OPENING'
    or 'WINDOW'; `x` its left end along the wall; width, height and the
    height off the floor `z` default as the tool's do. The opening is cut
    and its model built in the scene's style. Returns the cage object."""
    spec = PLACE_KINDS[kind]
    placed, _swing = create_wall_object_cage(spec, context)
    if width is not None:
        placed.set_input('Dim X', width)
    if height is not None:
        placed.set_input('Dim Z', height)
    if z is None:
        z = (getattr(context.scene.home_builder, spec.Z_OFFSET_PROP_NAME)
             if spec.Z_OFFSET_PROP_NAME else 0.0)
    wall = hb_types.GeoNodeWall(wall_obj)
    placed.obj.parent = wall_obj
    placed.obj.location = (x, 0.0, z)
    placed.obj.rotation_euler = (0.0, 0.0, 0.0)
    curved = (hb_types.is_curved_wall(wall_obj)
              and spec.BP_FLAG not in ('IS_FIREPLACE_BP', 'IS_BAY_BP'))
    if curved:
        # x is the left end's station along the chord; the opening
        # stands square to the arc at its middle
        from . import walls as hb_walls
        loc, rot = hb_walls.curved_wall_pose(
            wall_obj, x + placed.get_input('Dim X') / 2.0,
            placed.get_input('Dim X'), centred=True)
        placed.obj.location = (loc.x, loc.y, z)
        placed.obj.rotation_euler = (0.0, 0.0, rot)
    placed.set_input('Dim Y', wall.get_input('Thickness'))
    if spec.BP_FLAG == 'IS_FIREPLACE_BP':
        from .. import hb_fireplaces
        if width is None:
            placed.set_input('Dim X', context.scene.hb_house.fireplace_width)
        if height is None:
            placed.set_input('Dim Z', context.scene.hb_house.fireplace_height)
        hb_fireplaces.place(context, placed.obj)
        return placed.obj
    if spec.BP_FLAG == 'IS_BAY_BP':
        from .. import hb_bays
        if width is None:
            placed.set_input('Dim X', context.scene.hb_house.bay_width)
        hb_bays.place(context, placed.obj)
        return placed.obj
    cutting_obj = placed.obj
    if spec.BUILD_GEO or curved:
        cutting_obj = door_window_geo.update_reveal_cutter(placed.obj)
    cut_wall(wall_obj, cutting_obj)
    if spec.BUILD_GEO:
        door_window_geo.apply_scene_style_and_build(placed.obj, context)
    from .. import hb_trim
    hb_trim.refresh_for_wall(wall_obj)
    return placed.obj


class _PlaceWallObjectBase(bpy.types.Operator, WallObjectPlacementMixin):
    """Base class for door/window placement operators.

    Not registered. Subclasses configure per-type behavior via class
    attributes; the base class implements the entire modal flow.
    """
    bl_options = {'UNDO'}

    # ===== Per-type configuration (override in subclasses) =====
    OBJECT_NAME = "Object"           # passed to GeoNodeCage.create()
    OBJECT_LABEL = "object"          # human label for headers/messages
    BP_FLAG = ""                     # 'IS_ENTRY_DOOR_BP' / 'IS_WINDOW_BP'
    MENU_ID = ""                     # menu shown when clicking the placed object
    WIDTH_PROP_NAME = ""             # 'door_single_width' / 'window_width' / etc.
    HEIGHT_PROP_NAME = ""            # 'door_height' / 'window_height'
    Z_OFFSET_PROP_NAME = None        # None = floor-anchored, else home_builder prop name
    TEXT_KIND = "DOOR"               # GeoNodeText label: 'DOOR' / 'WINDOW' / None = no label
    TEXT_NAME = "Object Text"        # GeoNodeText object name
    IS_OPEN_DOORWAY = False          # True = plain opening (never labeled)
    HAS_SWING = False                # True for single/double door
    SWING_LIST = None                # SINGLE_DOOR_SWINGS / DOUBLE_DOOR_SWINGS / None
    INITIAL_SWING_INPUTS = None      # dict of initial inputs to set on the swing object
    RESET_Z_WHEN_FREE = True         # set z=0 when off-wall (False for window)
    BUILD_GEO = True                 # build 3D geometry on drop (False = cage only)
    PLACES_ON_CURVED_WALLS = True    # fireplaces and bays stay on straight walls

    # ===== Continuous placement state =====
    continuous: bool = False   # keep placing until right-click / Escape
    placed_count: int = 0      # objects dropped since the tool started

    # ===== Abstract method implementations (mixin protocol) =====

    def get_placed_object(self):
        return self.placed_obj.obj if self.placed_obj else None

    def get_placed_object_width(self) -> float:
        if self.placed_obj:
            return self.placed_obj.get_input('Dim X')
        return 0.0

    def set_placed_object_width(self, width: float):
        if self.placed_obj:
            self.placed_obj.set_input('Dim X', width)

    def get_placed_object_height(self) -> float:
        if self.placed_obj:
            return self.placed_obj.get_input('Dim Z')
        return 0.0

    def set_placed_object_height(self, height: float):
        if self.placed_obj:
            self.placed_obj.set_input('Dim Z', height)

    def set_placed_object_depth(self, depth: float):
        if self.placed_obj:
            self.placed_obj.set_input('Dim Y', depth)

    def get_two_point_z_offset(self, context) -> float:
        if self.Z_OFFSET_PROP_NAME:
            return getattr(context.scene.home_builder, self.Z_OFFSET_PROP_NAME)
        return 0.0

    # ===== Door swing (no-ops if HAS_SWING is False) =====

    def apply_door_swing_type(self):
        if not self.HAS_SWING or not self.swing_obj:
            return
        swing_label, inputs = self.SWING_LIST[self.door_swing_index]
        for input_name, value in inputs.items():
            self.swing_obj.set_input(input_name, value)

    def door_type(self, context):
        """How the door being placed opens (the entry door type set for new
        doors); only swing doors have a swing to pick."""
        if not self.HAS_SWING:
            return None
        return getattr(context.scene.home_builder, 'entry_door_type', 'SWING')

    def update_type_symbol(self, context):
        """Show the plan symbol of the door type being placed (an overhead
        door's dashed outline overhead, say) in place of the swing arc,
        redrawn when the door's size changes."""
        kind = self.door_type(context)
        if kind is None or kind == 'SWING' or not self.placed_obj:
            return
        key = (kind, round(self.get_placed_object_width(), 4),
               round(self.get_placed_object_height(), 4),
               round(self.placed_obj.get_input('Dim Y'), 4))
        if key == getattr(self, '_symbol_key', None):
            return
        self._symbol_key = key
        door_window_geo.placement_symbol(
            self.placed_obj.obj, kind, key[1], key[2], key[3],
            is_double=self.SWING_LIST is DOUBLE_DOOR_SWINGS)

    def cycle_door_swing(self, direction: int):
        if not self.HAS_SWING:
            return
        self.door_swing_index = (self.door_swing_index + direction) % len(self.SWING_LIST)
        self.apply_door_swing_type()

    # ===== Object creation =====

    def create_placed_object(self, context):
        """Create the placed object: cage + text + optional swing annotation."""
        self.placed_obj, self.swing_obj = create_wall_object_cage(type(self), context)
        # Until it is dropped the wall is uncut and the cage's faces lie
        # in the wall's own: drawn in front, the two don't flicker.
        self.placed_obj.obj.show_in_front = (
            self.placed_obj.obj.display_type == 'TEXTURED')
        self.register_placement_object(self.placed_obj.obj)
        self.create_placement_dimensions()
        self._symbol_key = None
        self.update_type_symbol(context)

    def start_next_object(self, context):
        """Continuous placement: build the next object so the run can carry
        on without restarting the tool. The size just placed carries over, so
        a typed width applies to the whole run rather than reverting to the
        default on the next drop."""
        width = self.get_placed_object_width()
        height = self.get_placed_object_height()

        self.placed_obj = None
        self.swing_obj = None
        self.selected_wall = None
        self.wall_length = 0
        self.placement_x = 0
        self.offset_from_right = False
        self.position_locked = False
        # Two-point width mode itself stays on - only the captured start
        # point resets, so the next object is picked the same way.
        self.width_start_set = False
        self.width_start_wall = None
        self.width_start_gap = (0.0, 0.0)
        self.width_locked_in_phase2 = False

        self.create_placed_object(context)
        self.set_placed_object_width(width)
        self.set_placed_object_height(height)
        self.apply_door_swing_type()

    # ===== Position helpers =====

    def set_position_on_curved_wall(self):
        """Stand the opening in a curved wall where the cursor is, square
        to the arc at its middle and set into it (its middle on the
        wall's face), kept clear of what is already on the arc at its
        height. Offsets and two-point widths are straight-wall ideas."""
        from . import walls as hb_walls
        wall_obj = self.selected_wall
        obj = self.placed_obj.obj
        wall = hb_types.GeoNodeWall(wall_obj)
        self.wall_length = wall.get_input('Length')
        width = self.get_placed_object_width()
        height = self.get_placed_object_height()
        z = self.get_two_point_z_offset(bpy.context)
        half = hb_walls.curved_wall_half_span(wall_obj, width, 0.0)
        station, _off = hb_walls.curved_wall_station(wall_obj, self.hit_location)
        station = hb_walls.curved_wall_fit_station(
            wall_obj, station, half, z, height, (obj,))
        self.placement_x = station - width / 2.0
        loc, rot = hb_walls.curved_wall_pose(wall_obj, station, width, centred=True)
        obj.parent = wall_obj
        obj.location = (loc.x, loc.y, z)
        obj.rotation_euler = (0.0, 0.0, rot)
        self.placed_obj.set_input("Dim Y", wall.get_input('Thickness'))
        self.hide_placement_dimensions()

    def set_position_on_wall(self):
        if not self.selected_wall or not self.placed_obj:
            return
        if hb_types.is_curved_wall(self.selected_wall):
            self.set_position_on_curved_wall()
            return

        # Two-point width mode, phase 2: anchored to a captured start point
        if self.two_point_in_phase2() and self.width_start_wall is not None:
            if self.width_start_wall.name in bpy.data.objects:
                self.selected_wall = self.width_start_wall
                self.update_two_point_phase2_position(bpy.context)
                return
            self.width_start_set = False
            self.width_start_wall = None
            self.width_locked_in_phase2 = False

        wall = hb_types.GeoNodeWall(self.selected_wall)
        self.wall_length = wall.get_input('Length')
        wall_thickness = wall.get_input('Thickness')
        obj_width = self.get_placed_object_width()
        obj_height = self.get_placed_object_height()
        z_offset = self.get_two_point_z_offset(bpy.context)

        world_loc = Vector(self.hit_location)
        local_loc = self.selected_wall.matrix_world.inverted() @ world_loc
        cursor_x = local_loc.x

        gap_start, gap_end, snap_x = self.find_placement_gap(
            self.selected_wall, cursor_x, obj_width,
            exclude_obj=self.placed_obj.obj,
            object_z_start=z_offset, object_height=obj_height
        )
        self.gap_left_boundary = gap_start
        self.gap_right_boundary = gap_end

        snap_x = self.snap_to_gap_center(cursor_x, gap_start, gap_end, obj_width, snap_x)
        if self._gap_snap is None:
            # The middle is kept exact; anywhere else goes to the grid
            snap_x = hb_snap.snap_value_to_grid(snap_x)
        snap_x = max(0, min(snap_x, self.wall_length - obj_width))
        self.placement_x = snap_x

        self.placed_obj.obj.parent = self.selected_wall
        self.placed_obj.obj.location.x = snap_x
        self.placed_obj.obj.location.y = 0
        self.placed_obj.obj.location.z = z_offset
        self.placed_obj.obj.rotation_euler = (0, 0, 0)
        self.placed_obj.set_input("Dim Y", wall_thickness)

        self.update_placement_dimensions(
            bpy.context, obj_width, obj_height, wall_thickness, z_offset)

    def set_position_free(self):
        if self.placed_obj and self.hit_location:
            self.placed_obj.obj.parent = None
            self.placed_obj.obj.location = hb_snap.snap_vector_to_grid(Vector(self.hit_location))
            if self.RESET_Z_WHEN_FREE:
                self.placed_obj.obj.location.z = 0
        self._gap_snap = None
        self.hide_placement_dimensions()

    def refresh_placement_dimensions(self):
        if self.selected_wall and self.placed_obj:
            wall = hb_types.GeoNodeWall(self.selected_wall)
            wall_thickness = wall.get_input('Thickness')
            obj_width = self.get_placed_object_width()
            obj_height = self.get_placed_object_height()
            z_offset = self.get_two_point_z_offset(bpy.context)
            self.update_placement_dimensions(
                bpy.context, obj_width, obj_height, wall_thickness, z_offset)

    # ===== Header text =====

    def update_header(self, context):
        mode_tag = " [2-Point]" if self.define_width_mode else ""
        swing_label = ""
        swings = self.door_type(context) == 'SWING'
        if swings and self.SWING_LIST:
            swing_label = self.SWING_LIST[self.door_swing_index][0]
        swing_text = f" | Swing: {swing_label}" if swing_label else ""
        swing_keys = " | \u2191/\u2193 swing" if swings else ""
        label = self.OBJECT_LABEL

        if self.placement_state == hb_placement.PlacementState.TYPING:
            target_name = {
                hb_placement.TypingTarget.OFFSET_X: "Offset (\u2190)",
                hb_placement.TypingTarget.OFFSET_RIGHT: "Offset (\u2192)",
                hb_placement.TypingTarget.WIDTH: "Width",
                hb_placement.TypingTarget.HEIGHT: "Height",
            }.get(self.typing_target, "Value")
            text = f"{target_name}: {self.typed_value}_{swing_text} | Enter to confirm | W width | H height | Esc cancel{mode_tag}"
        elif self.two_point_in_phase2():
            width_str = units.unit_to_string(context.scene.unit_settings, self.get_placed_object_width())
            lock_hint = " [W locked]" if self.width_locked_in_phase2 else ""
            text = f"{mode_tag} Click end point | Width: {width_str}{lock_hint}{swing_text} | W: type width | Right-click: re-pick start | D: exit 2-point | Esc cancel"
        elif self.two_point_in_phase1():
            text = f"{mode_tag} Click start point on wall{swing_text} | W: type width | D: exit 2-point | Esc cancel"
        elif self.selected_wall:
            offset_str = self.get_offset_display(context)
            width_str = units.unit_to_string(context.scene.unit_settings, self.get_placed_object_width())
            text = f"{offset_str} | Width: {width_str}{swing_text}{swing_keys} | \u2190/\u2192 offset | W width | D: 2-point width | Click to place | Esc cancel"
        else:
            text = f"Move over a wall to place {label}{swing_keys} | D: 2-point width | Esc to cancel"

        if (self.continuous
                and self.placement_state != hb_placement.PlacementState.TYPING
                and not self.two_point_in_phase2()):
            text += " | [Continuous] Right-click: exit"

        hb_placement.draw_header_text(context, text)

    # ===== Operator lifecycle =====

    def execute(self, context):
        self.init_placement(context)

        self.placed_obj = None
        self.swing_obj = None
        self.door_swing_index = 0
        self.selected_wall = None
        self.wall_length = 0
        self.placement_x = 0
        self.offset_from_right = False
        self.position_locked = False
        self.placed_count = 0
        self.continuous = (context.scene.home_builder.continuous_door_window_drawing
                           or tool_session.stays_on(context))

        self.init_two_point_state()

        self.create_placed_object(context)

        tool_session.begin(self, context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def stop_tool(self, context):
        """Asked to stop (another tool picked, Done, another tab): what
        Esc does."""
        self.delete_placement_dimensions()
        self.cancel_placement(context)
        hb_placement.clear_header_text(context)
        return {'FINISHED'} if self.placed_count else {'CANCELLED'}

    @tool_session.session_modal
    def modal(self, context, event):
        context.window.cursor_set('CROSSHAIR')

        if event.type == "INBETWEEN_MOUSEMOVE":
            return {'RUNNING_MODAL'}

        # Up/Down arrow - cycle door swing type (only if HAS_SWING)
        if self.HAS_SWING and event.type in {'UP_ARROW', 'DOWN_ARROW'} and event.value == 'PRESS':
            direction = 1 if event.type == 'UP_ARROW' else -1
            self.cycle_door_swing(direction)
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # Let mixin handle typing events first; detect finish-of-WIDTH-typing
        # to lock the typed width during two-point phase 2.
        was_typing_width = (
            self.placement_state == hb_placement.PlacementState.TYPING
            and self.typing_target == hb_placement.TypingTarget.WIDTH
        )
        if self.handle_typing_event(event):
            self.maybe_lock_typed_width(was_typing_width)
            self.update_header(context)
            return {'RUNNING_MODAL'}

        # Update snap (hide placed object during raycast)
        self.placed_obj.obj.hide_set(True)
        self.update_snap(context, event)
        self.placed_obj.obj.hide_set(False)

        # Check if we're over a wall
        self.selected_wall = None
        curved = getattr(self, 'curved_wall_hit', None)
        if curved is not None and self.PLACES_ON_CURVED_WALLS:
            candidate = hb_types.GeoNodeWall(curved)
            if candidate.has_modifier():
                self.selected_wall = curved
                self.wall_length = candidate.get_input('Length')
        elif self.hit_object and 'IS_WALL_BP' in self.hit_object:
            # Only accept the wall if its geo node modifier still exists.
            # Applied walls are static meshes and cannot host doors/windows
            # parametrically.
            candidate = hb_types.GeoNodeWall(self.hit_object)
            if candidate.has_modifier():
                self.selected_wall = self.hit_object
                self.wall_length = candidate.get_input('Length')
        else:
            # 2D proximity fallback: if the raycast missed a wall, snap to the
            # nearest wall in plan-view distance. Eliminates jitter at the
            # wall's edge where the raycast may flicker between wall/floor.
            nearby_wall = self.find_nearest_wall_to_cursor()
            if nearby_wall is not None:
                candidate = hb_types.GeoNodeWall(nearby_wall)
                if candidate.has_modifier():
                    self.selected_wall = nearby_wall
                    self.wall_length = candidate.get_input('Length')

        # Two-point phase 2: pin the wall to the captured start wall so the
        # placed object stays anchored even if the cursor wanders off the wall.
        if self.two_point_in_phase2() and self.width_start_wall is not None:
            if self.width_start_wall.name in bpy.data.objects:
                candidate = hb_types.GeoNodeWall(self.width_start_wall)
                if candidate.has_modifier():
                    self.selected_wall = self.width_start_wall
                    self.wall_length = candidate.get_input('Length')

        # Two-point phase 1: hide the object so the user picks a clean start,
        # but still show the gap-relative offset dimensions.
        in_phase1 = self.two_point_in_phase1()
        # Picking the first point: the door's swing and symbol go with it,
        # or they would stand where it was last drawn
        self._hide_annotations(in_phase1)
        if in_phase1:
            self.placed_obj.obj.hide_set(True)
            self.update_two_point_phase1_dimensions(context)

        typing_offset = (self.placement_state == hb_placement.PlacementState.TYPING
                         and self.typing_target in (hb_placement.TypingTarget.OFFSET_X,
                                                    hb_placement.TypingTarget.OFFSET_RIGHT))
        if not typing_offset and not self.position_locked and not in_phase1:
            if self.selected_wall:
                self.set_position_on_wall()
            else:
                self.set_position_free()
                self.position_locked = False

        self.update_type_symbol(context)
        self.update_header(context)

        # Left click - place (or capture start point in two-point phase 1)
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if self.selected_wall:
                if self.handle_two_point_phase1_click():
                    return {'RUNNING_MODAL'}
                if self.placed_obj.obj in self.placement_objects:
                    self.placement_objects.remove(self.placed_obj.obj)
                self.delete_placement_dimensions()
                # In front it would win every click (see create_placed_object)
                self.placed_obj.obj.show_in_front = False
                cutting_obj = self.placed_obj.obj
                if self.BUILD_GEO or hb_types.is_curved_wall(self.selected_wall):
                    # Shaped separately from the cage so the reveal can be
                    # splayed without baking that into the cage's own
                    # GeoNodes asset - see door_window_geo.update_reveal_cutter.
                    cutting_obj = door_window_geo.update_reveal_cutter(self.placed_obj.obj)
                self.cut_wall(self.selected_wall, cutting_obj)
                if self.BUILD_GEO:
                    door_window_geo.apply_scene_style_and_build(
                        self.placed_obj.obj, context)
                # The rooms' trim breaks round it
                from .. import hb_trim
                hb_trim.refresh_for_wall(self.selected_wall)
                self.placed_count += 1
                tool_session.placed(self.placed_obj.obj)
                if self.continuous:
                    self.start_next_object(context)
                    self.update_header(context)
                    return {'RUNNING_MODAL'}
                hb_placement.clear_header_text(context)
                context.window.cursor_set('DEFAULT')
                return {'FINISHED'}
            else:
                self.report({'WARNING'}, f"{self.OBJECT_LABEL.capitalize()} must be placed on a wall")
                return {'RUNNING_MODAL'}

        # Right click in two-point phase 2 = soft undo
        if self.handle_two_point_rmb_undo(event):
            self.update_header(context)
            return {'RUNNING_MODAL'}

        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            self.delete_placement_dimensions()
            self.cancel_placement(context)
            hb_placement.clear_header_text(context)
            # Anything already dropped stays in the scene, so the run needs
            # an undo step of its own.
            if self.placed_count:
                return {'FINISHED'}
            return {'CANCELLED'}

        # D key toggles two-point width mode
        if self.handle_two_point_d_key(event):
            self.update_header(context)
            return {'RUNNING_MODAL'}

        if hb_snap.event_is_pass_through(event):
            return {'PASS_THROUGH'}

        return {'RUNNING_MODAL'}


class home_builder_doors_windows_OT_place_door(_PlaceWallObjectBase):
    bl_idname = "home_builder_doors_windows.place_door"
    bl_label = "Place Door"
    bl_description = "Place a door on a wall. Arrow keys for offset direction, W for width, Up/Down for swing type, Escape to cancel"

    OBJECT_NAME = "Door"
    OBJECT_LABEL = "door"
    BP_FLAG = "IS_ENTRY_DOOR_BP"
    MENU_ID = "HOME_BUILDER_MT_door_commands"
    WIDTH_PROP_NAME = "door_single_width"
    HEIGHT_PROP_NAME = "door_height"
    TEXT_KIND = "DOOR"
    TEXT_NAME = "Door Text"
    HAS_SWING = True
    SWING_LIST = SINGLE_DOOR_SWINGS


class home_builder_doors_windows_OT_place_double_door(_PlaceWallObjectBase):
    bl_idname = "home_builder_doors_windows.place_double_door"
    bl_label = "Place Double Door"
    bl_description = "Place a double door on a wall. Arrow keys for offset direction, W for width, Up/Down for swing type, Escape to cancel"

    OBJECT_NAME = "Double Door"
    OBJECT_LABEL = "double door"
    BP_FLAG = "IS_ENTRY_DOOR_BP"
    MENU_ID = "HOME_BUILDER_MT_door_commands"
    WIDTH_PROP_NAME = "door_double_width"
    HEIGHT_PROP_NAME = "door_height"
    TEXT_KIND = "DOOR"
    TEXT_NAME = "Door Text"
    HAS_SWING = True
    SWING_LIST = DOUBLE_DOOR_SWINGS
    INITIAL_SWING_INPUTS = {'Is Double': True, 'Swing Inside': True}


class home_builder_doors_windows_OT_place_open_door(_PlaceWallObjectBase):
    bl_idname = "home_builder_doors_windows.place_open_door"
    bl_label = "Place Open Door"
    bl_description = "Place an open doorway on a wall. Arrow keys for offset direction, W for width, Escape to cancel"

    OBJECT_NAME = "Open Door"
    OBJECT_LABEL = "open door"
    BP_FLAG = "IS_ENTRY_DOOR_BP"
    MENU_ID = "HOME_BUILDER_MT_door_commands"
    WIDTH_PROP_NAME = "door_single_width"
    HEIGHT_PROP_NAME = "door_height"
    TEXT_KIND = None
    TEXT_NAME = "Door Text"
    BUILD_GEO = False
    IS_OPEN_DOORWAY = True


class home_builder_doors_windows_OT_place_window(_PlaceWallObjectBase):
    bl_idname = "home_builder_doors_windows.place_window"
    bl_label = "Place Window"
    bl_description = "Place a window on a wall. Arrow keys for offset direction, W for width, Escape to cancel"

    OBJECT_NAME = "Window"
    OBJECT_LABEL = "window"
    BP_FLAG = "IS_WINDOW_BP"
    MENU_ID = "HOME_BUILDER_MT_window_commands"
    WIDTH_PROP_NAME = "window_width"
    HEIGHT_PROP_NAME = "window_height"
    Z_OFFSET_PROP_NAME = "window_height_from_floor"
    TEXT_KIND = "WINDOW"
    TEXT_NAME = "Window Text"
    RESET_Z_WHEN_FREE = False


class home_builder_doors_windows_OT_place_fireplace(_PlaceWallObjectBase):
    bl_idname = "home_builder_doors_windows.place_fireplace"
    bl_label = "Place Fireplace"
    bl_description = ("Place a fireplace on a wall: its chimney stands outside, or rises "
                      "through the floors above. Arrow keys for offset, W for width")

    OBJECT_NAME = "Fireplace"
    OBJECT_LABEL = "fireplace"
    BP_FLAG = "IS_FIREPLACE_BP"
    MENU_ID = "HOME_BUILDER_MT_fireplace_commands"
    # The cage is made at a window's size, then set to the tool's
    WIDTH_PROP_NAME = "window_width"
    HEIGHT_PROP_NAME = "window_height"
    TEXT_KIND = None
    BUILD_GEO = False
    PLACES_ON_CURVED_WALLS = False

    def create_placed_object(self, context):
        super().create_placed_object(context)
        house = context.scene.hb_house
        self.placed_obj.set_input('Dim X', house.fireplace_width)
        self.placed_obj.set_input('Dim Z', house.fireplace_height)

    def cut_wall(self, wall_obj, cutting_obj):
        # The fireplace decides: an Outside chimney's mouth goes through
        # the wall, an Inside one stands in front of it
        from .. import hb_fireplaces
        hb_fireplaces.place(bpy.context, cutting_obj)
        return None


class home_builder_doors_windows_OT_place_bay(_PlaceWallObjectBase):
    bl_idname = "home_builder_doors_windows.place_bay"
    bl_label = "Place Bay Window"
    bl_description = ("Place a bay, bow or box window on an outside wall. Arrow keys "
                      "for offset, W for width")

    OBJECT_NAME = "Bay Window"
    OBJECT_LABEL = "bay window"
    BP_FLAG = "IS_BAY_BP"
    MENU_ID = "HOME_BUILDER_MT_bay_window_commands"
    # The cage is made at a window's size, then set to the tool's
    WIDTH_PROP_NAME = "window_width"
    HEIGHT_PROP_NAME = "window_height"
    TEXT_KIND = None
    BUILD_GEO = False
    PLACES_ON_CURVED_WALLS = False

    def create_placed_object(self, context):
        super().create_placed_object(context)
        house = context.scene.hb_house
        self.placed_obj.set_input('Dim X', house.bay_width)
        self.placed_obj.set_input('Dim Z', house.bay_head_height)

    def cut_wall(self, wall_obj, cutting_obj):
        from .. import hb_bays
        hb_bays.place(bpy.context, cutting_obj)
        return None


# What place_wall_object can place, by the placement tool for each
PLACE_KINDS = {
    'DOOR': home_builder_doors_windows_OT_place_door,
    'DOUBLE_DOOR': home_builder_doors_windows_OT_place_double_door,
    'OPENING': home_builder_doors_windows_OT_place_open_door,
    'WINDOW': home_builder_doors_windows_OT_place_window,
    'FIREPLACE': home_builder_doors_windows_OT_place_fireplace,
    'BAY': home_builder_doors_windows_OT_place_bay,
}


def _door_style_preset_items(self, context):
    return door_window_geo.style_enum_items(
        door_window_geo.DOOR_CATEGORY, include_custom=True,
        include_none=True)


def _window_style_preset_items(self, context):
    return door_window_geo.style_enum_items(
        door_window_geo.WINDOW_CATEGORY, include_custom=True,
        include_none=True)


def _door_handle_items(self, context):
    return door_window_geo.handle_enum_items()


def _apply_preset_if_changed(op, category):
    """Apply the selected style preset's values onto the dialog's
    matching properties when the selection changed since the last
    apply. Called from check() rather than an enum update callback --
    the dialog runs check() against the property values as they were
    BEFORE an update callback's writes, which left the preset one
    click behind the rebuild."""
    if op.style in ('CUSTOM', 'NONE'):
        return
    if op.style == getattr(op, '_applied_style', None):
        return None
    op._applied_style = op.style
    opts = door_window_geo.load_style(category, op.style)
    if not opts:
        return None
    for key, val in opts.items():
        if hasattr(op, key):
            try:
                setattr(op, key, val)
            except (TypeError, ValueError):
                pass
    return opts


def _collect_operator_opts(op, defaults):
    """The dialog's option values as a plain dict, keyed like the
    defaults table (properties the dialog doesn't expose fall back to
    the defaults on merge)."""
    opts = {}
    for key in defaults:
        if key == 'style':
            continue
        if hasattr(op, key):
            opts[key] = getattr(op, key)
    opts['style'] = op.style
    return opts


def _seed_operator_from_opts(op, cage_obj, defaults, items_fn, context):
    """Set the dialog's properties from the cage's stored options (or
    the defaults when none are stored). Returns the stored style id the
    dialog should display."""
    opts = door_window_geo.merged_opts(cage_obj)
    if opts is None:
        style = 'NONE'
        opts = dict(defaults)
    else:
        style = opts.get('style', 'CUSTOM')
        valid = {item[0] for item in items_fn(op, context)}
        if style not in valid:
            style = 'CUSTOM'
    for key, val in opts.items():
        if key != 'style' and hasattr(op, key):
            try:
                setattr(op, key, val)
            except (TypeError, ValueError):
                # A stored enum id that no longer resolves (e.g. an
                # uninstalled handle asset) keeps the property default.
                pass
    return style


def _draw_reveal_side(layout, op, side, label):
    """One reveal's fields, folded away behind its own switch.

    The two sides carry the same four figures and read the same way, so
    doors and windows both draw them from here rather than each keeping
    its own copy of the block."""
    box = layout.box()
    box.prop(op, 'reveal_%s_on' % side, text=label)
    if not getattr(op, 'reveal_%s_on' % side):
        return
    col = box.column(align=True)
    for prop, text in (('clearance_amount', "Clearance Amount:"),
                       ('clearance_depth', "Clearance Depth:"),
                       ('splay_amount', "Splay Amount:"),
                       ('splay_depth', "Splay Depth:")):
        row = col.row()
        row.label(text=text)
        row.prop(op, 'reveal_%s_%s' % (side, prop), text="")


def _draw_reveals_tab(layout, op):
    """Both reveals, exterior face first - the order they are met going
    through the wall."""
    layout.label(text="Carved in from each wall face", icon='INFO')
    _draw_reveal_side(layout, op, 'ext', "Exterior Reveal")
    _draw_reveal_side(layout, op, 'int', "Interior Reveal")


def _labelled_row(layout, op, prop, text):
    """The label-left / field-right row these dialogs are built from."""
    row = layout.row()
    row.label(text=text)
    row.prop(op, prop, text="")
    return row


class home_builder_doors_windows_OT_door_prompts(bpy.types.Operator):
    bl_idname = "home_builder_doors_windows.door_prompts"
    bl_label = "Door Prompts"
    bl_description = "Edit door properties"
    bl_options = {'UNDO'}

    # Which page of the dialog is showing. It lives on the operator so
    # it survives the redraw every edit triggers, and - like any
    # operator property - is remembered for the next door opened, which
    # is what you want when the same setting is being changed down a
    # row of them.
    ui_tab: bpy.props.EnumProperty(
        name="Tab",
        items=[
            ('DOOR', "Door", "Panel layout, stiles and rails, swing"),
            ('UNIT', "Unit", "Sidelites and transom"),
            ('TRIM', "Trim", "Casing, threshold, handle"),
            ('REVEALS', "Reveals", "Splayed reveals through the wall"),
        ],
        default='DOOR')  # type: ignore

    door_width: bpy.props.FloatProperty(name="Width", unit='LENGTH', precision=5)  # type: ignore
    door_height: bpy.props.FloatProperty(name="Height", unit='LENGTH', precision=5)  # type: ignore

    style: bpy.props.EnumProperty(
        name="Preset", items=_door_style_preset_items,
        description="Starting point that fills in the fields below; "
                    "edit any field afterwards without losing your "
                    "changes")  # type: ignore
    door_type: bpy.props.EnumProperty(
        name="Door Type", items=door_window_geo.DOOR_TYPE_ITEMS,
        description="How the door opens. Flip Hand picks the side it "
                    "folds, slides or pockets to, Flip Swing the room "
                    "side, and Toggle Double makes it a pair")  # type: ignore
    door_style: bpy.props.EnumProperty(
        name="Panel Layout", items=door_window_geo.DOOR_STYLE_ITEMS)  # type: ignore
    panel_raise: bpy.props.BoolProperty(name="Raised Panels")  # type: ignore
    stile_width: bpy.props.FloatProperty(name="Stile Width", unit='LENGTH', precision=5)  # type: ignore
    top_rail_width: bpy.props.FloatProperty(name="Top Rail", unit='LENGTH', precision=5)  # type: ignore
    bottom_rail_width: bpy.props.FloatProperty(name="Bottom Rail", unit='LENGTH', precision=5)  # type: ignore
    lock_rail_width: bpy.props.FloatProperty(name="Lock Rail", unit='LENGTH', precision=5)  # type: ignore
    glass_grid_cols: bpy.props.IntProperty(name="Lite Columns", min=1, max=6)  # type: ignore
    glass_grid_rows: bpy.props.IntProperty(name="Lite Rows", min=1, max=8)  # type: ignore
    grille_bar_width: bpy.props.FloatProperty(name="Grille Bar", unit='LENGTH', precision=5)  # type: ignore
    include_interior_casing: bpy.props.BoolProperty(name="Interior Casing")  # type: ignore
    include_exterior_casing: bpy.props.BoolProperty(name="Exterior Casing")  # type: ignore
    casing_width: bpy.props.FloatProperty(name="Casing Width", unit='LENGTH', precision=5)  # type: ignore
    threshold_height: bpy.props.FloatProperty(name="Threshold Height", unit='LENGTH', precision=5)  # type: ignore
    include_knob: bpy.props.BoolProperty(name="Handle")  # type: ignore
    handle: bpy.props.EnumProperty(
        name="Handle Model", items=_door_handle_items,
        description="Built-in knob or an installed handle asset")  # type: ignore
    handle_rot_front: bpy.props.FloatVectorProperty(
        name="Front Rotation", size=3, default=(0.0, 180.0, 0.0),
        description="Handle asset rotation on the front face "
                    "(XYZ degrees)")  # type: ignore
    handle_rot_back: bpy.props.FloatVectorProperty(
        name="Back Rotation", size=3, default=(180.0, 180.0, 0.0),
        description="Handle asset rotation on the back face "
                    "(XYZ degrees)")  # type: ignore
    open_angle: bpy.props.FloatProperty(
        name="Open Angle", min=0.0, max=135.0, subtype='FACTOR',
        description="Swing the door leaf open by this many degrees "
                    "(0 = closed); direction follows the swing and "
                    "hand")  # type: ignore
    sidelite_left: bpy.props.FloatProperty(name="Left Sidelite", unit='LENGTH', precision=5, min=0)  # type: ignore
    sidelite_right: bpy.props.FloatProperty(name="Right Sidelite", unit='LENGTH', precision=5, min=0)  # type: ignore
    transom_height: bpy.props.FloatProperty(name="Transom Height", unit='LENGTH', precision=5, min=0)  # type: ignore
    reveal_ext_on: bpy.props.BoolProperty(
        name="Exterior Reveal",
        description="Carve a reveal in from this wall's y=0 face "
                    "(independent of the interior reveal below); off "
                    "means the frame/casing simply reaches this face")  # type: ignore
    reveal_ext_clearance_amount: bpy.props.FloatProperty(
        name="Clearance Amount", unit='LENGTH', precision=5, min=0,
        description="An instant 90-degree step outward (not a taper) "
                    "right at this face, before the clearance run "
                    "begins")  # type: ignore
    reveal_ext_clearance_depth: bpy.props.FloatProperty(
        name="Clearance Depth", unit='LENGTH', precision=5, min=0,
        description="A bare straight run (at the stepped-out width) "
                    "from this face, before the splay begins - no frame "
                    "material here")  # type: ignore
    reveal_ext_splay_amount: bpy.props.FloatProperty(
        name="Splay Amount", unit='LENGTH', precision=5, min=0,
        description="How far the opening widens outward beyond the "
                    "clearance run (e.g. 0.10 for 10cm)")  # type: ignore
    reveal_ext_splay_depth: bpy.props.FloatProperty(
        name="Splay Depth", unit='LENGTH', precision=5, min=0,
        description="How much wall depth the splay taper covers; any "
                    "leftover depth before reaching the middle/other "
                    "reveal stays straight at the splayed-out size")  # type: ignore
    reveal_int_on: bpy.props.BoolProperty(
        name="Interior Reveal",
        description="Carve a reveal in from this wall's y=thickness "
                    "face (independent of the exterior reveal above); "
                    "off means the frame/casing simply reaches this "
                    "face")  # type: ignore
    reveal_int_clearance_amount: bpy.props.FloatProperty(
        name="Clearance Amount", unit='LENGTH', precision=5, min=0,
        description="An instant 90-degree step outward (not a taper) "
                    "right at this face, before the clearance run "
                    "begins")  # type: ignore
    reveal_int_clearance_depth: bpy.props.FloatProperty(
        name="Clearance Depth", unit='LENGTH', precision=5, min=0,
        description="A bare straight run (at the stepped-out width) "
                    "from this face, before the splay begins - no frame "
                    "material here")  # type: ignore
    reveal_int_splay_amount: bpy.props.FloatProperty(
        name="Splay Amount", unit='LENGTH', precision=5, min=0,
        description="How far the opening widens outward beyond the "
                    "clearance run (e.g. 0.10 for 10cm)")  # type: ignore
    reveal_int_splay_depth: bpy.props.FloatProperty(
        name="Splay Depth", unit='LENGTH', precision=5, min=0,
        description="How much wall depth the splay taper covers; any "
                    "leftover depth before reaching the middle/other "
                    "reveal stays straight at the splayed-out size")  # type: ignore

    door = None

    @classmethod
    def poll(cls, context):
        return _resolve_door_window_bp(context.object,
                                       'IS_ENTRY_DOOR_BP') is not None

    def _unit_extras(self):
        return door_window_geo.door_unit_extras({
            'sidelite_left': self.sidelite_left,
            'sidelite_right': self.sidelite_right,
            'transom_height': self.transom_height,
        })

    def check(self, context):
        if self.style == 'NONE':
            self.door.set_input('Dim X', self.door_width)
            self.door.set_input('Dim Z', self.door_height)
            set_open_doorway(self.door.obj, context, True)
            door_window_geo.remove_geometry(self.door.obj,
                                            restore_annotations=True)
            door_window_geo.clear_opts(self.door.obj)
            # Back to cage-only: the cage cuts the wall again, so the
            # hole follows the width and height being typed here
            # instead of staying at whatever the cutter was last built
            # to.
            door_window_geo.remove_reveal_cutter(self.door.obj)
        else:
            # An open doorway given a preset becomes a door: it gets a
            # swing to flip and its handle.
            if self.door.obj.get('IS_OPEN_DOORWAY'):
                set_open_doorway(self.door.obj, context, False)
                self.include_knob = True
            # A preset that adds or removes sidelites / a transom
            # resizes the OPENING by the difference, so the door slab
            # keeps its size instead of shrinking to make room.
            old_w, old_h = self._unit_extras()
            applied = _apply_preset_if_changed(
                self, door_window_geo.DOOR_CATEGORY)
            if applied is not None:
                new_w, new_h = self._unit_extras()
                if abs(new_w - old_w) > 1e-9:
                    self.door_width = max(
                        self.door_width + new_w - old_w, units.inch(20))
                if abs(new_h - old_h) > 1e-9:
                    self.door_height = max(
                        self.door_height + new_h - old_h, units.inch(30))
            self.door.set_input('Dim X', self.door_width)
            self.door.set_input('Dim Z', self.door_height)
            opts = _collect_operator_opts(
                self, door_window_geo.DOOR_DEFAULTS)
            # The two rotation vectors fan out to the six stored keys.
            for prefix, vec in (('front', self.handle_rot_front),
                                ('back', self.handle_rot_back)):
                for axis, val in zip('xyz', vec):
                    opts['handle_rot_%s_%s' % (prefix, axis)] = val
            door_window_geo.set_opts(self.door.obj, opts)
            door_window_geo.build_geometry(self.door.obj)
        return True

    def invoke(self, context, event):
        bp = _resolve_door_window_bp(context.object, 'IS_ENTRY_DOOR_BP')
        self.door = hb_types.GeoNodeCage(bp)
        self.door_width = self.door.get_input('Dim X')
        self.door_height = self.door.get_input('Dim Z')
        self.style = _seed_operator_from_opts(
            self, bp, door_window_geo.DOOR_DEFAULTS,
            _door_style_preset_items, context)
        # The stored style is already reflected in the seeded fields --
        # only a NEW dropdown pick should re-apply preset values.
        self._applied_style = self.style
        opts = (door_window_geo.merged_opts(bp)
                or dict(door_window_geo.DOOR_DEFAULTS))
        self.handle_rot_front = tuple(
            opts['handle_rot_front_%s' % axis] for axis in 'xyz')
        self.handle_rot_back = tuple(
            opts['handle_rot_back_%s' % axis] for axis in 'xyz')
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=380)

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        """Size and preset stay in view; everything else is behind a
        tab. The two at the top are what every door needs and what the
        rest is read against, so they are not worth hiding - and with
        no preset there is nothing else to show anyway."""
        layout = self.layout
        box = layout.box()
        _labelled_row(box, self, 'door_width', "Width:")
        _labelled_row(box, self, 'door_height', "Height:")
        row = box.row()
        row.label(text="Location X:")
        row.prop(self.door.obj, 'location', index=0, text="")
        _labelled_row(box, self, 'style', "Preset:")

        if self.style == 'NONE':
            return

        layout.separator()
        # expand=True renders the enum as a row of toggle buttons
        # rather than a dropdown.
        row = layout.row(align=True)
        row.prop(self, 'ui_tab', expand=True)
        getattr(self, '_draw_' + self.ui_tab.lower())(layout.box())

    def _draw_door(self, box):
        _labelled_row(box, self, 'door_type', "Door Type:")
        _labelled_row(box, self, 'door_style', "Panel Layout:")
        if self.door_style == 'LITE_FULL':
            row = box.row(align=True)
            row.prop(self, 'glass_grid_cols')
            row.prop(self, 'glass_grid_rows')
            _labelled_row(box, self, 'grille_bar_width', "Grille Bar:")
        elif self.door_style.startswith('LITE_'):
            _labelled_row(box, self, 'lock_rail_width', "Lock Rail:")
        if not self.door_style.startswith('LITE_') \
                and self.door_style not in ('FLUSH', 'LOUVER'):
            box.prop(self, 'panel_raise')
        # A swing door opens by degrees; the others by how far they
        # have folded, slid or pocketed (0-100).
        _labelled_row(box, self, 'open_angle',
                      "Open Angle:" if self.door_type == 'SWING'
                      else "Open %:")
        if self.door_type == 'POCKET':
            warning = door_window_geo.pocket_warning(self.door.obj)
            if warning:
                box.label(text=warning, icon='ERROR')

        box.separator()
        box.label(text="Construction")
        col = box.column(align=True)
        _labelled_row(col, self, 'stile_width', "Stile Width:")
        _labelled_row(col, self, 'top_rail_width', "Top Rail:")
        _labelled_row(col, self, 'bottom_rail_width', "Bottom Rail:")

    def _draw_unit(self, box):
        box.label(text="Sidelites and a transom widen and heighten the "
                       "opening", icon='INFO')
        col = box.column(align=True)
        _labelled_row(col, self, 'sidelite_left', "Left Sidelite:")
        _labelled_row(col, self, 'sidelite_right', "Right Sidelite:")
        _labelled_row(col, self, 'transom_height', "Transom Height:")

    def _draw_trim(self, box):
        row = box.row(align=True)
        row.prop(self, 'include_interior_casing')
        row.prop(self, 'include_exterior_casing')
        _labelled_row(box, self, 'casing_width', "Casing Width:")
        _labelled_row(box, self, 'threshold_height', "Threshold Height:")

        box.separator()
        row = box.row()
        row.prop(self, 'include_knob')
        if self.include_knob:
            row.prop(self, 'handle', text="")
        if self.include_knob and self.handle != 'DEFAULT':
            col = box.column(align=True)
            _labelled_row(col, self, 'handle_rot_front', "Front Rotation:")
            _labelled_row(col, self, 'handle_rot_back', "Back Rotation:")

    def _draw_reveals(self, box):
        _draw_reveals_tab(box, self)


class home_builder_doors_windows_OT_window_prompts(bpy.types.Operator):
    bl_idname = "home_builder_doors_windows.window_prompts"
    bl_label = "Window Prompts"
    bl_description = "Edit window properties"
    bl_options = {'UNDO'}

    # See the door prompts: the showing page lives on the operator, so
    # it survives a redraw and is remembered for the next window.
    ui_tab: bpy.props.EnumProperty(
        name="Tab",
        items=[
            ('WINDOW', "Window", "Window type, sashes, frame"),
            ('GRILLE', "Grille", "Grille pattern and bars"),
            ('TRIM', "Trim", "Casing, sill, stool"),
            ('REVEALS', "Reveals", "Splayed reveals through the wall"),
        ],
        default='WINDOW')  # type: ignore

    window_width: bpy.props.FloatProperty(name="Width", unit='LENGTH', precision=5)  # type: ignore
    window_height: bpy.props.FloatProperty(name="Height", unit='LENGTH', precision=5)  # type: ignore
    height_from_floor: bpy.props.FloatProperty(name="Height From Floor", unit='LENGTH', precision=5)  # type: ignore

    style: bpy.props.EnumProperty(
        name="Preset", items=_window_style_preset_items,
        description="Starting point that fills in the fields below; "
                    "edit any field afterwards without losing your "
                    "changes")  # type: ignore
    window_type: bpy.props.EnumProperty(
        name="Window Type", items=door_window_geo.WINDOW_TYPE_ITEMS)  # type: ignore
    panes: bpy.props.IntProperty(name="Panes", min=1, max=3)  # type: ignore
    sash_split: bpy.props.FloatProperty(
        name="Sash Split", min=0.25, max=0.75, default=0.5,
        description="Bottom sash share of the opening height "
                    "(0.5 = even, 0.6 = cottage)")  # type: ignore
    frame_width: bpy.props.FloatProperty(name="Frame Width", unit='LENGTH', precision=5)  # type: ignore
    sash_face_width: bpy.props.FloatProperty(name="Sash Width", unit='LENGTH', precision=5)  # type: ignore
    check_rail_width: bpy.props.FloatProperty(name="Check Rail", unit='LENGTH', precision=5)  # type: ignore
    grille_pattern: bpy.props.EnumProperty(
        name="Grille", items=door_window_geo.GRILLE_PATTERN_ITEMS)  # type: ignore
    grille_cols: bpy.props.IntProperty(name="Grille Columns", min=1, max=8)  # type: ignore
    grille_rows: bpy.props.IntProperty(name="Grille Rows", min=1, max=8)  # type: ignore
    grille_bar_width: bpy.props.FloatProperty(name="Grille Bar", unit='LENGTH', precision=5)  # type: ignore
    include_interior_casing: bpy.props.BoolProperty(name="Interior Casing")  # type: ignore
    include_exterior_casing: bpy.props.BoolProperty(name="Exterior Casing")  # type: ignore
    casing_width: bpy.props.FloatProperty(name="Casing Width", unit='LENGTH', precision=5)  # type: ignore
    include_sill: bpy.props.BoolProperty(name="Exterior Sill")  # type: ignore
    include_stool: bpy.props.BoolProperty(name="Interior Stool")  # type: ignore
    shutter_style: bpy.props.EnumProperty(
        name="Shutters", items=hb_house.SHUTTER_STYLE_ITEMS)  # type: ignore
    shutter_width: bpy.props.FloatProperty(
        name="Shutter Width", unit='LENGTH', precision=5, min=0,
        description="Each shutter's width; 0 is half the window's opening")  # type: ignore
    shutter_color: bpy.props.FloatVectorProperty(
        name="Shutter Color", subtype='COLOR', size=3, min=0.0, max=1.0)  # type: ignore
    ext_trim_style: bpy.props.EnumProperty(
        name="Exterior Trim", items=hb_house.EXT_TRIM_ITEMS)  # type: ignore
    ext_casing_width: bpy.props.FloatProperty(
        name="Exterior Casing Width", unit='LENGTH', precision=5, min=0,
        description="The exterior casing's width; 0 is the casing width")  # type: ignore
    reveal_ext_on: bpy.props.BoolProperty(
        name="Exterior Reveal",
        description="Carve a reveal in from this wall's y=0 face "
                    "(independent of the interior reveal below); off "
                    "means the frame/casing simply reaches this face")  # type: ignore
    reveal_ext_clearance_amount: bpy.props.FloatProperty(
        name="Clearance Amount", unit='LENGTH', precision=5, min=0,
        description="An instant 90-degree step outward (not a taper) "
                    "right at this face, before the clearance run "
                    "begins")  # type: ignore
    reveal_ext_clearance_depth: bpy.props.FloatProperty(
        name="Clearance Depth", unit='LENGTH', precision=5, min=0,
        description="A bare straight run (at the stepped-out width) "
                    "from this face, before the splay begins - no frame "
                    "material here")  # type: ignore
    reveal_ext_splay_amount: bpy.props.FloatProperty(
        name="Splay Amount", unit='LENGTH', precision=5, min=0,
        description="How far the opening widens outward beyond the "
                    "clearance run (e.g. 0.10 for 10cm)")  # type: ignore
    reveal_ext_splay_depth: bpy.props.FloatProperty(
        name="Splay Depth", unit='LENGTH', precision=5, min=0,
        description="How much wall depth the splay taper covers; any "
                    "leftover depth before reaching the middle/other "
                    "reveal stays straight at the splayed-out size")  # type: ignore
    reveal_int_on: bpy.props.BoolProperty(
        name="Interior Reveal",
        description="Carve a reveal in from this wall's y=thickness "
                    "face (independent of the exterior reveal above); "
                    "off means the frame/casing simply reaches this "
                    "face")  # type: ignore
    reveal_int_clearance_amount: bpy.props.FloatProperty(
        name="Clearance Amount", unit='LENGTH', precision=5, min=0,
        description="An instant 90-degree step outward (not a taper) "
                    "right at this face, before the clearance run "
                    "begins")  # type: ignore
    reveal_int_clearance_depth: bpy.props.FloatProperty(
        name="Clearance Depth", unit='LENGTH', precision=5, min=0,
        description="A bare straight run (at the stepped-out width) "
                    "from this face, before the splay begins - no frame "
                    "material here")  # type: ignore
    reveal_int_splay_amount: bpy.props.FloatProperty(
        name="Splay Amount", unit='LENGTH', precision=5, min=0,
        description="How far the opening widens outward beyond the "
                    "clearance run (e.g. 0.10 for 10cm)")  # type: ignore
    reveal_int_splay_depth: bpy.props.FloatProperty(
        name="Splay Depth", unit='LENGTH', precision=5, min=0,
        description="How much wall depth the splay taper covers; any "
                    "leftover depth before reaching the middle/other "
                    "reveal stays straight at the splayed-out size")  # type: ignore

    window = None

    @classmethod
    def poll(cls, context):
        return _resolve_door_window_bp(context.object,
                                       'IS_WINDOW_BP') is not None

    def check(self, context):
        self.window.set_input('Dim X', self.window_width)
        self.window.set_input('Dim Z', self.window_height)
        self.window.obj.location.z = self.height_from_floor
        if self.style == 'NONE':
            door_window_geo.remove_geometry(self.window.obj,
                                            restore_annotations=True)
            door_window_geo.clear_opts(self.window.obj)
            # See the door prompts: cage-only cuts with the cage, so the
            # hole follows the size being typed here.
            door_window_geo.remove_reveal_cutter(self.window.obj)
        else:
            _apply_preset_if_changed(self, door_window_geo.WINDOW_CATEGORY)
            opts = _collect_operator_opts(self, door_window_geo.WINDOW_DEFAULTS)
            opts['shutter_color'] = door_window_geo.color_hex(tuple(self.shutter_color))
            door_window_geo.set_opts(self.window.obj, opts)
            door_window_geo.build_geometry(self.window.obj)
        return True

    def invoke(self, context, event):
        bp = _resolve_door_window_bp(context.object, 'IS_WINDOW_BP')
        self.window = hb_types.GeoNodeCage(bp)
        self.window_width = self.window.get_input('Dim X')
        self.window_height = self.window.get_input('Dim Z')
        self.height_from_floor = self.window.obj.location.z
        self.style = _seed_operator_from_opts(
            self, bp, door_window_geo.WINDOW_DEFAULTS,
            _window_style_preset_items, context)
        opts = door_window_geo.merged_opts(bp) or door_window_geo.WINDOW_DEFAULTS
        self.shutter_color = door_window_geo._hex_color(opts['shutter_color'])
        self._applied_style = self.style
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=380)

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        """See the door prompts: size and preset stay in view, the rest
        goes behind a tab."""
        layout = self.layout
        box = layout.box()
        _labelled_row(box, self, 'window_width', "Width:")
        _labelled_row(box, self, 'window_height', "Height:")
        _labelled_row(box, self, 'height_from_floor', "Height From Floor:")
        row = box.row()
        row.label(text="Location X:")
        row.prop(self.window.obj, 'location', index=0, text="")
        _labelled_row(box, self, 'style', "Preset:")

        if self.style == 'NONE':
            return

        layout.separator()
        row = layout.row(align=True)
        row.prop(self, 'ui_tab', expand=True)
        getattr(self, '_draw_' + self.ui_tab.lower())(layout.box())

    def _draw_window(self, box):
        _labelled_row(box, self, 'window_type', "Window Type:")
        if self.window_type == 'HUNG':
            box.prop(self, 'sash_split')
            # The rail the two sashes meet on. It has always been built
            # to; it just had nowhere to be set from.
            _labelled_row(box, self, 'check_rail_width', "Check Rail:")
        elif self.window_type in ('CASEMENT', 'SLIDER'):
            box.prop(self, 'panes')

        box.separator()
        box.label(text="Frame")
        col = box.column(align=True)
        _labelled_row(col, self, 'frame_width', "Frame Width:")
        _labelled_row(col, self, 'sash_face_width', "Sash Width:")

    def _draw_grille(self, box):
        row = box.row()
        row.prop(self, 'grille_pattern', expand=True)
        if self.grille_pattern == 'NONE':
            return
        if self.grille_pattern == 'COLONIAL':
            row = box.row(align=True)
            row.prop(self, 'grille_cols')
            row.prop(self, 'grille_rows')
        _labelled_row(box, self, 'grille_bar_width', "Grille Bar:")

    def _draw_trim(self, box):
        row = box.row(align=True)
        row.prop(self, 'include_interior_casing')
        row.prop(self, 'include_exterior_casing')
        _labelled_row(box, self, 'casing_width', "Casing Width:")
        box.separator()
        row = box.row(align=True)
        row.prop(self, 'include_sill')
        row.prop(self, 'include_stool')

        box.separator()
        box.label(text="Outdoors")
        _labelled_row(box, self, 'ext_trim_style', "Exterior Trim:")
        _labelled_row(box, self, 'ext_casing_width', "Exterior Casing:")
        _labelled_row(box, self, 'shutter_style', "Shutters:")
        if self.shutter_style != 'NONE':
            _labelled_row(box, self, 'shutter_width', "Shutter Width:")
            _labelled_row(box, self, 'shutter_color', "Shutter Color:")

    def _draw_reveals(self, box):
        _draw_reveals_tab(box, self)


class home_builder_doors_windows_OT_flip_door_swing(bpy.types.Operator):
    bl_idname = "home_builder_doors_windows.flip_door_swing"
    bl_label = "Flip Door Swing"
    bl_description = "Flip the door swing direction (swings inside/outside)"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return _resolve_door_window_bp(context.object,
                                       'IS_ENTRY_DOOR_BP') is not None

    def execute(self, context):
        door_obj = _resolve_door_window_bp(context.object,
                                           'IS_ENTRY_DOOR_BP')
        # The swing annotation (not the plan swing symbol, whose name
        # also starts "Door Swing").
        child = door_window_geo._swing_child(door_obj)
        if child is not None:
            door_swing = hb_types.GeoNodeObject(child)
            try:
                current = door_swing.get_input('Swing Inside')
                door_swing.set_input('Swing Inside', not current)
                self.report({'INFO'}, "Door swing flipped")
            except:
                self.report({'WARNING'}, "Could not find Swing Inside input")
        door_window_geo.build_geometry(door_obj)
        return {'FINISHED'}


class home_builder_doors_windows_OT_flip_door_hand(bpy.types.Operator):
    bl_idname = "home_builder_doors_windows.flip_door_hand"
    bl_label = "Flip Door Hand"
    bl_description = "Flip the door hand (left/right hinge)"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return _resolve_door_window_bp(context.object,
                                       'IS_ENTRY_DOOR_BP') is not None

    def execute(self, context):
        door_obj = _resolve_door_window_bp(context.object,
                                           'IS_ENTRY_DOOR_BP')
        # The swing annotation (not the plan swing symbol, whose name
        # also starts "Door Swing").
        child = door_window_geo._swing_child(door_obj)
        if child is not None:
            door_swing = hb_types.GeoNodeObject(child)
            try:
                current = door_swing.get_input('Is Left')
                door_swing.set_input('Is Left', not current)
                self.report({'INFO'}, "Door hand flipped")
            except:
                self.report({'WARNING'}, "Could not find Is Left input")
        door_window_geo.build_geometry(door_obj)
        return {'FINISHED'}


class home_builder_doors_windows_OT_toggle_double_door(bpy.types.Operator):
    bl_idname = "home_builder_doors_windows.toggle_double_door"
    bl_label = "Toggle Double Door"
    bl_description = "Toggle between single and double door"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return _resolve_door_window_bp(context.object,
                                       'IS_ENTRY_DOOR_BP') is not None

    def execute(self, context):
        door_obj = _resolve_door_window_bp(context.object,
                                           'IS_ENTRY_DOOR_BP')
        # The swing annotation (not the plan swing symbol, whose name
        # also starts "Door Swing").
        child = door_window_geo._swing_child(door_obj)
        if child is not None:
            door_swing = hb_types.GeoNodeObject(child)
            try:
                current = door_swing.get_input('Is Double')
                door_swing.set_input('Is Double', not current)
                status = "double" if not current else "single"
                self.report({'INFO'}, f"Door set to {status}")
            except:
                self.report({'WARNING'}, "Could not find Is Double input")
        door_window_geo.build_geometry(door_obj)
        return {'FINISHED'}


class home_builder_doors_windows_OT_delete_door_window(bpy.types.Operator):
    bl_idname = "home_builder_doors_windows.delete_door_window"
    bl_label = "Delete Door/Window"
    bl_description = "Delete the selected door or window"
    bl_options = {'UNDO'}

    object_type: bpy.props.StringProperty(name="Object Type", default='DOOR')  # type: ignore

    @classmethod
    def poll(cls, context):
        return _resolve_door_window_bp(context.object) is not None

    def execute(self, context):
        obj = _resolve_door_window_bp(context.object)
        wall = obj.parent
        
        # Remove the boolean modifier from the wall if present
        if wall and 'IS_WALL_BP' in wall:
            # Find and remove the boolean modifier for this door/window.
            # What cuts the wall is the cage itself on a plain opening,
            # but the reveal cutter hanging under it once the opening
            # has geometry (see door_window_geo.update_reveal_cutter),
            # so a modifier pointed at either one belongs to this
            # door/window. Matching only the cage left the modifier
            # behind on the wall, holding a reference to nothing once
            # the children below were removed.
            cutters = {obj}
            cutters.update(c for c in obj.children
                           if c.get(door_window_geo.REVEAL_CUTTER_FLAG))
            for mod in wall.modifiers:
                if mod.type == 'BOOLEAN' and mod.object in cutters:
                    wall.modifiers.remove(mod)
                    break
        
        # Delete all children first
        children_to_delete = list(obj.children)
        for child in children_to_delete:
            bpy.data.objects.remove(child, do_unlink=True)
        
        # Delete the door/window object
        bpy.data.objects.remove(obj, do_unlink=True)
        
        self.report({'INFO'}, f"{self.object_type.title()} deleted")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Duplicate (copy-and-place) for placed doors / windows
# ---------------------------------------------------------------------------
# Native Shift-D copies a placed door/window object but never runs cut_wall, so
# the wall is never cut for the copy and it doesn't read as an opening. These
# operators instead clone the SELECTED object's edited state (size, mount
# height, and for doors the swing) onto a fresh object and run the normal
# placement modal -- the user drags the copy into position and the left-click
# drop cuts the wall through the same path as a first-time place.

def _copy_geo_value_inputs(src_geo, dst_geo):
    """Copy every parametric (non-geometry) input from one GeoNode object onto
    another, matched by socket name. Geometry sockets and sockets missing on
    either node group are skipped. Clones a placed door/window's edited state
    onto its duplicate.

    The item list is materialized: set_input's interface_update rebuilds it.
    """
    try:
        src_mod = src_geo.obj.modifiers[src_geo.obj.home_builder.mod_name]
        dst_mod = dst_geo.obj.modifiers[dst_geo.obj.home_builder.mod_name]
    except (KeyError, AttributeError, TypeError):
        return
    if not src_mod.node_group or not dst_mod.node_group:
        return
    src_tree = src_mod.node_group.interface.items_tree
    for item in list(dst_mod.node_group.interface.items_tree):
        if getattr(item, 'item_type', '') != 'SOCKET':
            continue
        if getattr(item, 'in_out', '') != 'INPUT':
            continue
        if getattr(item, 'socket_type', '') == 'NodeSocketGeometry':
            continue
        if item.name not in src_tree:
            continue
        try:
            dst_geo.set_input(item.name, src_geo.get_input(item.name))
        except Exception:
            pass


def _find_door_swing_child(obj):
    """Return the GeoNodeDoorSwing child of a placed door, or None (open doors
    and windows have none)."""
    for child in obj.children:
        hb = getattr(child, 'home_builder', None)
        if hb and (hb.mod_name or '').startswith('GeoNodeDoorSwing'):
            return child
    return None


class _DuplicateWallObjectBase(_PlaceWallObjectBase):
    """Copy-and-place: seed the placement modal from the SELECTED door/window
    instead of scene defaults, preserving its edited size / swing / mount
    height. Drag, height-aware snapping and cut_wall-on-drop are all inherited
    from the place operator. Not registered; concrete subclasses set
    SOURCE_FLAG and inherit a place operator for the per-type config."""
    SOURCE_FLAG = ""   # BP flag the selected source object must carry

    @classmethod
    def poll(cls, context):
        return _resolve_door_window_bp(context.object,
                                       cls.SOURCE_FLAG) is not None

    def execute(self, context):
        source = _resolve_door_window_bp(context.object, self.SOURCE_FLAG)
        self._source = hb_types.GeoNodeCage(source)
        self._source_z = source.location.z
        self._source_has_swing = _find_door_swing_child(source) is not None
        self._source_has_text = any(c.type == 'FONT'
                                    for c in source.children)
        # The copy mirrors the source: a cage-only source stays cage
        # only rather than picking up the scene's default style.
        self.BUILD_GEO = door_window_geo.stored_opts(source) is not None
        return super().execute(context)

    def create_placed_object(self, context):
        # Match the source's swing and label presence (an open-door or
        # geometry-carrying copy gets no text) before the fresh object
        # is built, then clone the source's parametric state.
        self.HAS_SWING = self._source_has_swing
        if not self._source_has_text:
            self.TEXT_KIND = None
        self.IS_OPEN_DOORWAY = bool(self._source.obj.get('IS_OPEN_DOORWAY'))
        super().create_placed_object(context)
        _copy_geo_value_inputs(self._source, self.placed_obj)
        if self.HAS_SWING and self.swing_obj is not None:
            src_swing = _find_door_swing_child(self._source.obj)
            if src_swing is not None:
                _copy_geo_value_inputs(
                    hb_types.GeoNodeObject(src_swing), self.swing_obj)
        # Clone the 3D geometry options so the copy rebuilds the same
        # style on drop (geometry itself builds through the normal
        # cut-on-drop path).
        src_opts = door_window_geo.stored_opts(self._source.obj)
        if src_opts is not None:
            door_window_geo.set_opts(self.placed_obj.obj, src_opts)

    def get_two_point_z_offset(self, context):
        # Mount the copy at the source's height, not the scene default.
        return getattr(self, '_source_z', 0.0)


# IMPORTANT: these inherit only the NON-registered _DuplicateWallObjectBase and
# repeat the per-type config, rather than subclassing the registered place
# operators. Registering an operator that subclasses an already-registered
# operator breaks the PARENT's execute() RNA binding (it makes place_window /
# place_door silently stop working). Keep the config in sync with the matching
# place operator above.
class home_builder_doors_windows_OT_duplicate_window(_DuplicateWallObjectBase):
    bl_idname = "home_builder_doors_windows.duplicate_window"
    bl_label = "Duplicate Window"
    bl_description = "Duplicate the selected window and place the copy on a wall"

    OBJECT_NAME = "Window"
    OBJECT_LABEL = "window"
    BP_FLAG = "IS_WINDOW_BP"
    MENU_ID = "HOME_BUILDER_MT_window_commands"
    WIDTH_PROP_NAME = "window_width"
    HEIGHT_PROP_NAME = "window_height"
    Z_OFFSET_PROP_NAME = "window_height_from_floor"
    TEXT_KIND = "WINDOW"
    TEXT_NAME = "Window Text"
    RESET_Z_WHEN_FREE = False
    SOURCE_FLAG = "IS_WINDOW_BP"


class home_builder_doors_windows_OT_duplicate_door(_DuplicateWallObjectBase):
    bl_idname = "home_builder_doors_windows.duplicate_door"
    bl_label = "Duplicate Door"
    bl_description = "Duplicate the selected door and place the copy on a wall"

    OBJECT_NAME = "Door"
    OBJECT_LABEL = "door"
    BP_FLAG = "IS_ENTRY_DOOR_BP"
    MENU_ID = "HOME_BUILDER_MT_door_commands"
    WIDTH_PROP_NAME = "door_single_width"
    HEIGHT_PROP_NAME = "door_height"
    TEXT_KIND = "DOOR"
    TEXT_NAME = "Door Text"
    HAS_SWING = True
    SWING_LIST = SINGLE_DOOR_SWINGS
    SOURCE_FLAG = "IS_ENTRY_DOOR_BP"



classes = (
    home_builder_doors_windows_OT_place_door,
    home_builder_doors_windows_OT_place_double_door,
    home_builder_doors_windows_OT_place_open_door,
    home_builder_doors_windows_OT_place_window,
    home_builder_doors_windows_OT_place_fireplace,
    home_builder_doors_windows_OT_place_bay,
    home_builder_doors_windows_OT_duplicate_window,
    home_builder_doors_windows_OT_duplicate_door,
    home_builder_doors_windows_OT_door_prompts,
    home_builder_doors_windows_OT_window_prompts,
    home_builder_doors_windows_OT_flip_door_swing,
    home_builder_doors_windows_OT_flip_door_hand,
    home_builder_doors_windows_OT_toggle_double_door,
    home_builder_doors_windows_OT_delete_door_window,
)

register, unregister = bpy.utils.register_classes_factory(classes)
