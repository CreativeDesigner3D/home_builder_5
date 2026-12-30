import bpy
from mathutils import Vector

from .. import hb_annotation_defaults
from .. import hb_details
from .. import hb_types
from .. import units


class HOME_BUILDER_OT_change_units(bpy.types.Operator):
    bl_idname = "home_builder.change_units"
    bl_label = "Change Units"
    bl_description = "Change the scene unit system"

    unit_system: bpy.props.StringProperty(name="Unit System")
    length_unit: bpy.props.StringProperty(name="Length Unit")

    def execute(self, context):
        context.scene.unit_settings.system = self.unit_system
        context.scene.unit_settings.length_unit = self.length_unit
        return {'FINISHED'}


class HOME_BUILDER_MT_main_menu(bpy.types.Menu):
    bl_label = "Home Builder"
    bl_idname = "HOME_BUILDER_MT_main_menu"

    def draw(self, context):
        layout = self.layout
        
        # Room operations
        layout.operator("home_builder.create_room", text="New Room", icon='ADD')
        layout.menu("HOME_BUILDER_MT_room_list", text="Switch Room", icon='LOOP_BACK')
        
        layout.separator()
        
        # Layout views submenu
        layout.menu("HOME_BUILDER_MT_layout_views_create", text="Create View", icon='VIEW_ORTHO')
        
        layout.separator()
        
        # Camera
        layout.operator("home_builder.create_camera", text="Create Camera", icon='CAMERA_DATA')
        
        layout.separator()
        
        # Units
        layout.menu("HOME_BUILDER_MT_change_units", text="Change Units", icon='DRIVER_DISTANCE')
        
        layout.separator()
        
        # Settings
        prefs = context.preferences.addons[__package__.rsplit('.', 1)[0]].preferences
        layout.prop(prefs, "use_viewport_hud")
        layout.prop(prefs, "show_mode_names")
        layout.prop_menu_enum(prefs, "mode_bar_position")
        layout.prop(prefs, "viewport_controls_size")
        layout.prop(prefs, "use_room_palette")
        layout.prop(prefs, "palette_expanded")
        layout.operator("home_builder.set_recommended_settings",
                       text="Recommended Settings", icon='PREFERENCES')
        layout.operator("home_builder.rendering_settings",
                       text="Rendering Settings", icon='RENDER_STILL')
        
        layout.separator()
        
        # Export
        layout.operator("home_builder.prepare_for_export", icon='EXPORT')


class HOME_BUILDER_MT_wall_commands(bpy.types.Menu):
    bl_label = "Wall Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("home_builder_walls.wall_prompts", text="Wall Prompts")
        op = layout.operator("home_builder.show_elevation", text="Show Elevation", icon='VIEW_ORTHO')
        if context.object is not None:
            op.wall_name = context.object.name
        layout.operator("home_builder_walls.change_room_size", text="Change Room Size", icon='ARROW_LEFTRIGHT')
        layout.operator("home_builder_walls.curve_wall", text="Curve Wall", icon='SPHERECURVE')
        layout.operator("home_builder_walls.split_wall", text="Split Wall", icon='MOD_EDGESPLIT')
        layout.separator()
        layout.operator("home_builder_walls.update_wall_miters", text="Recalculate Wall Corners", icon='FILE_REFRESH')
        layout.operator("home_builder_walls.reverse_walls", text="Reverse Wall Direction", icon='UV_SYNC_SELECT')
        layout.separator()
        layout.operator("home_builder_walls.hide_wall", text="Hide Wall", icon='HIDE_ON')
        layout.operator("home_builder_walls.isolate_selected_walls", text="Isolate Selected Walls", icon='ZOOM_SELECTED')
        layout.operator("home_builder_walls.show_all_walls", text="Show All Walls", icon='HIDE_OFF')
        layout.separator()
        layout.operator("home_builder_walls.draw_wall_cutter", text="Draw Wall Cutter", icon='MOD_BOOLEAN')
        layout.operator("home_builder_walls.add_soffit", text="Add Soffit", icon='MESH_CUBE')
        layout.separator()
        layout.operator("hb_frameless.place_snap_line", text="Place Snap Line", icon='SNAP_MIDPOINT')
        layout.operator("hb_frameless.delete_all_snap_lines", text="Delete All Snap Lines", icon='TRASH')
        layout.separator()
        layout.operator("home_builder_walls.delete_wall", text="Delete Wall", icon='X')


class HOME_BUILDER_MT_soffit_commands(bpy.types.Menu):
    bl_label = "Soffit Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("home_builder_walls.soffit_prompts", text="Soffit Prompts")
        layout.separator()
        layout.operator("home_builder_walls.delete_soffit", text="Delete Soffit", icon='X')


class HOME_BUILDER_MT_cutter_commands(bpy.types.Menu):
    bl_label = "Cutter Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("home_builder.edit_countertop", text="Edit Shape", icon='MOD_MESHDEFORM')
        layout.separator()
        layout.operator("home_builder_walls.delete_cutter", text="Delete Cutter", icon='X')


class HOME_BUILDER_MT_floor_ceiling_commands(bpy.types.Menu):
    bl_label = "Floor & Ceiling Commands"

    def draw(self, context):
        layout = self.layout
        obj = context.object
        if obj and obj.get('IS_CEILING_BP'):
            layout.operator("home_builder_walls.draw_floor_cutter", text="Draw Ceiling Cutter",
                            icon='MOD_BOOLEAN').surface = 'CEILING'
        else:
            layout.operator("home_builder_walls.draw_floor_cutter", text="Draw Floor Cutter",
                            icon='MOD_BOOLEAN').surface = 'FLOOR'


class HOME_BUILDER_MT_door_commands(bpy.types.Menu):
    bl_label = "Door Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("home_builder_doors_windows.door_prompts", text="Door Prompts")
        layout.separator()
        layout.operator("home_builder_doors_windows.flip_door_swing", text="Flip Door Swing")
        layout.operator("home_builder_doors_windows.flip_door_hand", text="Flip Door Hand")
        layout.operator("home_builder_doors_windows.toggle_double_door", text="Toggle Double Door")
        layout.separator()
        layout.operator("home_builder_doors_windows.duplicate_door", text="Duplicate Door")
        layout.separator()
        layout.operator("home_builder_doors_windows.delete_door_window", text="Delete Door").object_type = 'DOOR'


class HOME_BUILDER_MT_obstacle_commands(bpy.types.Menu):
    bl_label = "Obstacle Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("home_builder_obstacles.edit_obstacle",
                        text="Obstacle Properties", icon='WINDOW')
        layout.operator("home_builder_obstacles.duplicate_obstacle",
                        text="Duplicate Obstacle", icon='DUPLICATE')
        layout.separator()
        layout.operator("home_builder_obstacles.delete_obstacle",
                        text="Delete Obstacle", icon='X')


class HOME_BUILDER_MT_window_commands(bpy.types.Menu):
    bl_label = "Window Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator("home_builder_doors_windows.window_prompts", text="Window Prompts")
        layout.separator()
        layout.operator("home_builder_doors_windows.duplicate_window", text="Duplicate Window")
        layout.separator()
        layout.operator("home_builder_doors_windows.delete_door_window", text="Delete Window").object_type = 'WINDOW'


class HOME_BUILDER_MT_change_units(bpy.types.Menu):
    bl_label = "Change Units"
    bl_idname = "HOME_BUILDER_MT_change_units"

    def draw(self, context):
        layout = self.layout
        unit_settings = context.scene.unit_settings

        units = [
            ("METRIC", "METERS", "Meters"),
            ("METRIC", "CENTIMETERS", "Centimeters"),
            ("METRIC", "MILLIMETERS", "Millimeters"),
            ("IMPERIAL", "FEET", "Feet"),
            ("IMPERIAL", "INCHES", "Inches"),
        ]

        for system, length, label in units:
            is_active = (unit_settings.system == system and unit_settings.length_unit == length)
            icon = 'CHECKMARK' if is_active else 'NONE'
            op = layout.operator("home_builder.change_units", text=label, icon=icon)
            op.unit_system = system
            op.length_unit = length



class HOME_BUILDER_OT_flip_dimensions(bpy.types.Operator):
    bl_idname = "home_builder.flip_dimensions"
    bl_label = "Flip Dimensions"
    bl_description = "Flip the leader side of all selected dimensions"
    bl_options = {'UNDO'}

    def execute(self, context):
        for obj in context.selected_objects:
            # Dimensions carry IS_DIMENSION (set in GeoNodeDimension.create);
            # the leader sits on whichever side Leader Length points, so
            # negating it (and the matching small-dim text offset) mirrors
            # the whole dimension to the opposite side of the line.
            if not obj.get('IS_DIMENSION'):
                continue
            dim = hb_types.GeoNodeDimension(obj)
            # Arm extras keep pointing toward / away from the object.
            hb_types.set_leader_length_keep_extras(
                dim, dim.get_input("Leader Length") * -1)
            dim.set_input("Offset Text Amount", dim.get_input("Offset Text Amount") * -1)
        if context.area:
            context.area.tag_redraw()
        return {'FINISHED'}


class HOME_BUILDER_OT_flip_dimension_text(bpy.types.Operator):
    bl_idname = "home_builder.flip_dimension_text"
    bl_label = "Flip Text"
    bl_description = "Toggle the Flip Text input on all selected dimensions"
    bl_options = {'UNDO'}

    def execute(self, context):
        for obj in context.selected_objects:
            if not obj.get('IS_DIMENSION'):
                continue
            dim = hb_types.GeoNodeDimension(obj)
            dim.set_input("Flip Text", not dim.get_input("Flip Text"))
        if context.area:
            context.area.tag_redraw()
        return {'FINISHED'}


class HOME_BUILDER_OT_update_dimensions(bpy.types.Operator):
    bl_idname = "home_builder.update_dimensions"
    bl_label = "Update Dimensions"
    bl_description = "Recompute text placement and decimal precision for all selected dimensions"
    bl_options = {'UNDO'}

    def execute(self, context):
        # HB5's GeoNodeDimension has no update() method (unlike pyclone), so
        # the per-dimension refresh logic is folded in here: hide zero-length
        # dims, push the text off short dims so it doesn't collide with the
        # ticks, re-snap the decimal precision, and clear any stray manual X
        # text offset.
        small = units.inch(7)
        for obj in context.selected_objects:
            if not obj.get('IS_DIMENSION'):
                continue
            dim = hb_types.GeoNodeDimension(obj)
            pts = obj.data.splines[0].points
            p1 = Vector(pts[0].co[:3])
            p2 = Vector(pts[1].co[:3])
            dist = (p2 - p1).length
            if dist == 0:
                obj.hide_viewport = True
                continue
            obj.hide_viewport = False
            if dist <= small:
                offset = units.inch(3)
                if dim.get_input("Leader Length") < 0:
                    offset = -offset
                dim.set_input("Offset Text Amount", offset)
                dim.set_input("Offset Text From Line", True)
            else:
                dim.set_input("Offset Text From Line", False)
            dim.set_decimal(fine=True)
            dim.set_input("Offset Text X Amount", 0)
        if context.area:
            context.area.tag_redraw()
        return {'FINISHED'}


class HOME_BUILDER_OT_adjust_dimension_leader_length(bpy.types.Operator):
    bl_idname = "home_builder.adjust_dimension_leader_length"
    bl_label = "Adjust Leader Length"
    bl_description = "Interactively adjust the leader length of all selected dimensions based on mouse position"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(obj.get('IS_DIMENSION') for obj in context.selected_objects)

    def get_mouse_distance_from_line(self, context, event, dim):
        """Signed perpendicular world distance from the mouse to the
        dimension line, used as the live leader length. Works in screen
        space then converts back to world using a 100px probe at the line
        midpoint so it stays correct at any zoom / ortho scale."""
        from bpy_extras.view3d_utils import (region_2d_to_location_3d,
                                             location_3d_to_region_2d)
        region = context.region
        rv3d = context.region_data
        mouse_2d = Vector((event.mouse_region_x, event.mouse_region_y))

        obj = dim.obj
        # HB5 dimension splines are POLY (4-component points), not bezier.
        pts = obj.data.splines[0].points
        p1_world = obj.matrix_world @ Vector(pts[0].co[:3])
        p2_world = obj.matrix_world @ Vector(pts[1].co[:3])

        p1_2d = location_3d_to_region_2d(region, rv3d, p1_world)
        p2_2d = location_3d_to_region_2d(region, rv3d, p2_world)
        if p1_2d is None or p2_2d is None:
            return 0

        line_vec = p2_2d - p1_2d
        line_len = line_vec.length
        if line_len == 0:
            return 0
        line_unitvec = line_vec / line_len
        point_vec = mouse_2d - p1_2d
        # 2D cross product -> signed perpendicular distance in pixels.
        cross = line_unitvec.x * point_vec.y - line_unitvec.y * point_vec.x

        mid_world = (p1_world + p2_world) / 2
        ref_2d = (p1_2d + p2_2d) / 2
        ref_world = region_2d_to_location_3d(region, rv3d, ref_2d, mid_world)
        ref_world_offset = region_2d_to_location_3d(
            region, rv3d, ref_2d + Vector((0, 100)), mid_world)
        if ref_world is None or ref_world_offset is None:
            return cross * 0.001  # fallback scale
        world_per_pixel = (ref_world_offset - ref_world).length / 100
        return cross * world_per_pixel

    def modal(self, context, event):
        if context.area:
            context.area.tag_redraw()

        if event.type == 'MOUSEMOVE':
            current = self.get_mouse_distance_from_line(
                context, event, self.reference_dim)
            delta = current - self.reference_initial_length
            for dim, initial_length in self.dimensions:
                hb_types.set_leader_length_keep_extras(
                    dim, initial_length + delta)
            if context.area:
                context.area.header_text_set(
                    "Delta: %s | %d dimension(s) | LMB: Confirm | RMB/ESC: Cancel"
                    % (units.unit_to_string(
                        context.scene.unit_settings, abs(delta)),
                       len(self.dimensions)))

        elif event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if context.area:
                context.area.header_text_set(None)
            return {'FINISHED'}

        elif event.type in {'RIGHTMOUSE', 'ESC'}:
            for dim, initial_length in self.dimensions:
                hb_types.set_leader_length_keep_extras(dim, initial_length)
            if context.area:
                context.area.header_text_set(None)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}

    def invoke(self, context, event):
        self.dimensions = []
        self.reference_dim = None
        self.reference_initial_length = 0
        for obj in context.selected_objects:
            if not obj.get('IS_DIMENSION'):
                continue
            dim = hb_types.GeoNodeDimension(obj)
            initial_length = dim.get_input("Leader Length")
            self.dimensions.append((dim, initial_length))
            # Active object is the reference; first found otherwise.
            if obj == context.active_object or self.reference_dim is None:
                self.reference_dim = dim
                self.reference_initial_length = initial_length

        if not self.dimensions:
            self.report({'WARNING'}, "No dimensions selected")
            return {'CANCELLED'}
        context.window_manager.modal_handler_add(self)
        if context.area:
            context.area.header_text_set(
                "Move mouse to adjust leader length | %d dimension(s) | "
                "LMB: Confirm | RMB/ESC: Cancel" % len(self.dimensions))
        return {'RUNNING_MODAL'}


class HOME_BUILDER_OT_move_dimension_text(bpy.types.Operator):
    """Freely place a dimension's text with the mouse. Drives the
    'Offset Text X Amount' (along the line) and 'Offset Text Amount'
    (perpendicular) GeoNode inputs together, so the text follows the
    cursor instead of the user hand-tuning two offset fields. Applies
    the same delta to every selected dimension (active is the
    reference), mirroring Adjust Leader Length."""
    bl_idname = "home_builder.move_dimension_text"
    bl_label = "Move Text"
    bl_description = "Interactively move the dimension text of all selected dimensions with the mouse"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(obj.get('IS_DIMENSION') for obj in context.selected_objects)

    def get_mouse_offset_components(self, context, event):
        """(along, perp) world offsets of the mouse from its invoke
        position, decomposed against the reference dimension's line
        direction. Screen-space math with a 100px world probe at the
        line midpoint (same approach as Adjust Leader Length) so it
        stays correct at any zoom / ortho scale and any dim rotation."""
        from bpy_extras.view3d_utils import (region_2d_to_location_3d,
                                             location_3d_to_region_2d)
        region = context.region
        rv3d = context.region_data
        mouse_2d = Vector((event.mouse_region_x, event.mouse_region_y))

        obj = self.reference_dim.obj
        pts = obj.data.splines[0].points
        p1_world = obj.matrix_world @ Vector(pts[0].co[:3])
        p2_world = obj.matrix_world @ Vector(pts[1].co[:3])
        p1_2d = location_3d_to_region_2d(region, rv3d, p1_world)
        p2_2d = location_3d_to_region_2d(region, rv3d, p2_world)
        if p1_2d is None or p2_2d is None:
            return 0.0, 0.0
        line_vec = p2_2d - p1_2d
        if line_vec.length == 0:
            return 0.0, 0.0
        line_unit = line_vec / line_vec.length

        d = mouse_2d - self.initial_mouse_2d
        along_px = d.dot(line_unit)
        # 2D cross -> signed perpendicular, same sign convention as the
        # leader modal (positive = leader side of the line).
        perp_px = line_unit.x * d.y - line_unit.y * d.x

        mid_world = (p1_world + p2_world) / 2
        ref_2d = (p1_2d + p2_2d) / 2
        ref_world = region_2d_to_location_3d(region, rv3d, ref_2d, mid_world)
        ref_world_offset = region_2d_to_location_3d(
            region, rv3d, ref_2d + Vector((0, 100)), mid_world)
        if ref_world is None or ref_world_offset is None:
            wpp = 0.001  # fallback scale
        else:
            wpp = (ref_world_offset - ref_world).length / 100
        return along_px * wpp, perp_px * wpp

    def modal(self, context, event):
        if context.area:
            context.area.tag_redraw()

        if event.type == 'MOUSEMOVE':
            along, perp = self.get_mouse_offset_components(context, event)
            for dim, init_x, init_y, _init_flag in self.dimensions:
                dim.set_input("Offset Text X Amount", init_x + along)
                dim.set_input("Offset Text Amount", init_y + perp)
            if context.area:
                context.area.header_text_set(
                    "Move text | %d dimension(s) | "
                    "LMB: Confirm | RMB/ESC: Cancel"
                    % len(self.dimensions))

        elif event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if context.area:
                context.area.header_text_set(None)
            return {'FINISHED'}

        elif event.type in {'RIGHTMOUSE', 'ESC'}:
            for dim, init_x, init_y, init_flag in self.dimensions:
                dim.set_input("Offset Text X Amount", init_x)
                dim.set_input("Offset Text Amount", init_y)
                dim.set_input("Offset Text From Line", init_flag)
            if context.area:
                context.area.header_text_set(None)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}

    def invoke(self, context, event):
        # Files saved before the text-offset fix carry the old node
        # group where vertical dims could only move horizontally --
        # heal it before driving the offsets (no-op when current).
        hb_types.ensure_dimension_text_offset_basis(
            bpy.data.node_groups.get('GeoNodeDimension'))
        self.dimensions = []
        self.reference_dim = None
        self.initial_mouse_2d = Vector((event.mouse_region_x,
                                        event.mouse_region_y))
        for obj in context.selected_objects:
            if not obj.get('IS_DIMENSION'):
                continue
            dim = hb_types.GeoNodeDimension(obj)
            init_x = dim.get_input("Offset Text X Amount") or 0.0
            init_y = dim.get_input("Offset Text Amount") or 0.0
            init_flag = bool(dim.get_input("Offset Text From Line"))
            # The perpendicular amount only applies while 'Offset Text
            # From Line' is on -- enable it for the session so the text
            # tracks the cursor in Y; cancel restores the stored flag.
            dim.set_input("Offset Text From Line", True)
            self.dimensions.append((dim, init_x, init_y, init_flag))
            if obj == context.active_object or self.reference_dim is None:
                self.reference_dim = dim

        if not self.dimensions:
            self.report({'WARNING'}, "No dimensions selected")
            return {'CANCELLED'}
        context.window_manager.modal_handler_add(self)
        if context.area:
            context.area.header_text_set(
                "Move mouse to place text | %d dimension(s) | "
                "LMB: Confirm | RMB/ESC: Cancel" % len(self.dimensions))
        return {'RUNNING_MODAL'}


class HOME_BUILDER_OT_show_dimension_properties(bpy.types.Operator):
    bl_idname = "home_builder.dimension_options"
    bl_label = "Dimension Options"
    bl_description = "Edit the options for the active dimension and optionally push sizes to all dimensions / defaults"
    bl_options = {'UNDO'}

    # Batch actions (run in execute, after the live-preview check() edits).
    update_all_dimensions: bpy.props.BoolProperty(
        name="Update All Dimensions",
        description="Apply Text Size, Tick Length, Tick Thickness, Line Thickness and Extend Line to every dimension in this scene")  # type: ignore
    update_selected_dimensions: bpy.props.BoolProperty(
        name="Apply Length Changes to Selected Dimensions",
        description="Apply the Leader Length and Extra Length values changed here to every selected dimension. Values left alone are not copied")  # type: ignore
    set_defaults: bpy.props.BoolProperty(
        name="Set As Default",
        description="Save Text Size, Tick Length, Tick Thickness, Line Thickness, Extend Line and the Additional Text offset and size as this scene's defaults, and the Extra Length Start and End as the default for every dimension")  # type: ignore

    # Opened for its text (a double-click): only the text settings, with a
    # switch to bring up the rest in the same window.
    text_only: bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore
    show_all: bpy.props.BoolProperty(
        name="All Dimension Options",
        description="Show the sizes, lengths and other options too",
        options={'SKIP_SAVE'})  # type: ignore

    # Per-dimension inputs. HB5 dimensions are TICK-based (no arrow inputs)
    # and have no Replace Text input - both dropped vs the pyclone original.
    text_size: bpy.props.FloatProperty(name="Text Size", default=units.inch(2), subtype='DISTANCE')  # type: ignore
    tick_length: bpy.props.FloatProperty(name="Tick Length", default=units.inch(1), subtype='DISTANCE')  # type: ignore
    tick_thickness: bpy.props.FloatProperty(name="Tick Thickness", default=units.inch(0.05), subtype='DISTANCE')  # type: ignore
    leader_length: bpy.props.FloatProperty(name="Leader Length", default=units.inch(5), subtype='DISTANCE')  # type: ignore
    # Extra length on one arm only, so it can reach further than the
    # other (e.g. to meet the next dimension's leader). Shown with one
    # meaning on every dimension: + toward the measured object, - away
    # (hb_types.leader_extra_sign converts to the stored inputs).
    leader_extra_start: bpy.props.FloatProperty(
        name="Start Leader Extra", default=0.0, subtype='DISTANCE',
        description="Lengthen (+) the start extension line toward what it measures, or pull it back (-) away from it")  # type: ignore
    leader_extra_end: bpy.props.FloatProperty(
        name="End Leader Extra", default=0.0, subtype='DISTANCE',
        description="Lengthen (+) the end extension line toward what it measures, or pull it back (-) away from it")  # type: ignore
    line_thickness: bpy.props.FloatProperty(name="Line Thickness", default=units.inch(0.05), subtype='DISTANCE')  # type: ignore
    extend_line_amount: bpy.props.FloatProperty(name="Extend Line Amount", default=units.inch(1), subtype='DISTANCE')  # type: ignore
    offset_text: bpy.props.BoolProperty(name="Offset Text from Line")  # type: ignore
    offset_text_amount: bpy.props.FloatProperty(name="Offset Text Amount", default=units.inch(1), subtype='DISTANCE')  # type: ignore
    align_text_to_curve: bpy.props.BoolProperty(name="Align Text to Curve")  # type: ignore
    decimals: bpy.props.IntProperty(name="Decimals")  # type: ignore
    flip_arrows: bpy.props.BoolProperty(name="Flip Arrows")  # type: ignore
    flip_text: bpy.props.BoolProperty(name="Flip Text")  # type: ignore
    text_x_offset_amount: bpy.props.FloatProperty(name="Text X Offset Amount", default=0, subtype='DISTANCE')  # type: ignore
    additional_text: bpy.props.StringProperty(name="Additional Text")  # type: ignore
    # Extra lines under the additional text (joined with newlines into the
    # dimension's single Additional Text input) and the spacing between them.
    additional_text_line_2: bpy.props.StringProperty(name="Additional Text Line 2")  # type: ignore
    additional_text_line_3: bpy.props.StringProperty(name="Additional Text Line 3")  # type: ignore
    additional_text_line_spacing: bpy.props.FloatProperty(
        name="Line Spacing", default=1.0, min=0.1, soft_max=3.0,
        description="Space between the lines of additional text (1.0 is normal)")  # type: ignore
    additional_text_offset_y_amount: bpy.props.FloatProperty(name="Additional Text Offset Y Amount", default=0, subtype='DISTANCE')  # type: ignore
    additional_text_offset_x_amount: bpy.props.FloatProperty(name="Additional Text Offset X Amount", default=0, subtype='DISTANCE')  # type: ignore
    additional_text_size: bpy.props.FloatProperty(name="Additional Text Size", default=units.inch(2), subtype='DISTANCE')  # type: ignore
    replace_text: bpy.props.StringProperty(name="Replace Text")  # type: ignore
    text_bold: bpy.props.BoolProperty(
        name="Bold", description="Draw this dimension's text bold")  # type: ignore
    text_italic: bpy.props.BoolProperty(
        name="Italic", description="Draw this dimension's text italic")  # type: ignore

    # The active dimension being live-previewed; set in invoke().
    dimension = None
    # (leader length, start extra, end extra) the dialog opened with.
    opened_lengths = (0.0, 0.0, 0.0)
    # Set As Default came up ticked because everything matched the default.
    opened_as_default = False
    # Every input check() writes, as the dialog found it; Cancel and Esc
    # put these back.
    LIVE_INPUTS = (
        'Tick Length', 'Tick Thickness', 'Line Thickness', 'Text Size',
        'Leader Length', 'Leader Extra Start', 'Leader Extra End',
        'Extend Line', 'Align Text To Curve', 'Offset Text From Line',
        'Offset Text Amount', 'Flip Arrows', 'Flip Text', 'Decimals',
        'Additional Text', 'Additional Text Line Spacing',
        'Additional Text Y Offset', 'Additional Text X Offset',
        'Additional Text Size', 'Replace Text', 'Offset Text X Amount',
        'Bold Text', 'Italic Text')
    opened_inputs = None

    @classmethod
    def poll(cls, context):
        obj = context.object
        return bool(obj and obj.get('IS_DIMENSION'))

    def _brief(self):
        return self.text_only and not self.show_all

    def execute(self, context):
        hb_props = context.scene.home_builder

        if self._brief():
            # check() has written the text; the batch actions weren't shown.
            if context.area:
                context.area.tag_redraw()
            return {'FINISHED'}

        if self.update_all_dimensions:
            for obj in context.scene.objects:
                if not obj.get('IS_DIMENSION'):
                    continue
                dim = hb_types.GeoNodeDimension(obj)
                dim.set_input('Tick Length', self.tick_length)
                dim.set_input('Tick Thickness', self.tick_thickness)
                dim.set_input('Line Thickness', self.line_thickness)
                dim.set_input('Text Size', self.text_size)
                dim.set_input('Extend Line', self.extend_line_amount)

        if self.update_selected_dimensions:
            for obj in context.selected_objects:
                if not obj.get('IS_DIMENSION'):
                    continue
                self._apply_length_changes(hb_types.GeoNodeDimension(obj))

        if self.set_defaults:
            hb_props.annotation_dimension_tick_length = self.tick_length
            hb_props.annotation_dimension_tick_thickness = self.tick_thickness
            hb_props.annotation_dimension_line_thickness = self.line_thickness
            hb_props.annotation_dimension_text_size = self.text_size
            hb_props.annotation_dimension_extend_line = self.extend_line_amount
            hb_props.annotation_dimension_additional_text_x = self.additional_text_offset_x_amount
            hb_props.annotation_dimension_additional_text_y = self.additional_text_offset_y_amount
            hb_props.annotation_dimension_additional_text_size = self.additional_text_size
            hb_props.annotation_dimension_additional_text_saved = True
            # ...and for every other project that hasn't set its own.
            hb_annotation_defaults.save(
                additional_text_x=self.additional_text_offset_x_amount,
                additional_text_y=self.additional_text_offset_y_amount,
                additional_text_size=self.additional_text_size,
                additional_text_from=hb_annotation_defaults.project_label())
            # No extra length is not a default of its own unless it takes
            # back one saved earlier.
            if (self.leader_extra_start or self.leader_extra_end
                    or hb_annotation_defaults.leader_extras() is not None):
                hb_annotation_defaults.save(
                    leader_extra_start=self.leader_extra_start,
                    leader_extra_end=self.leader_extra_end)
            # This one follows the default from here on.
            if self.dimension is not None:
                self.dimension.obj[hb_types.DIM_DEFAULT_EXTRAS_PROP] = (
                    self.leader_extra_start, self.leader_extra_end)

        if context.area:
            context.area.tag_redraw()
        return {'FINISHED'}

    def cancel(self, context):
        """Cancel / Esc: undo what check() previewed on the dimension."""
        if self.dimension is None or not self.opened_inputs:
            return
        for name, value in self.opened_inputs.items():
            self.dimension.set_input(name, value)
        if context.area:
            context.area.tag_redraw()

    def check(self, context):
        """Live-apply the dialog values to the active dimension so edits
        preview in the viewport while the dialog is open."""
        d = self.dimension
        if d is None:
            return True
        if self.opened_as_default and any(
                abs(a - b) > 1e-6 for a, b in zip(
                    (self.leader_extra_start, self.leader_extra_end),
                    self.opened_lengths[1:])):
            # Adjusting this one dimension's arms is not a new default for
            # every dimension; ticking the box again makes it one.
            self.opened_as_default = False
            self.set_defaults = False
        d.set_input('Tick Length', self.tick_length)
        d.set_input('Tick Thickness', self.tick_thickness)
        d.set_input('Line Thickness', self.line_thickness)
        d.set_input('Text Size', self.text_size)
        d.set_input('Leader Length', self.leader_length)
        hb_types.set_leader_extras_toward(
            d, self.leader_extra_start, self.leader_extra_end,
            self.leader_length)
        d.set_input('Extend Line', self.extend_line_amount)
        d.set_input('Align Text To Curve', self.align_text_to_curve)
        d.set_input('Offset Text From Line', self.offset_text)
        d.set_input('Offset Text Amount', self.offset_text_amount)
        d.set_input('Flip Arrows', self.flip_arrows)
        d.set_input('Flip Text', self.flip_text)
        d.set_input('Decimals', self.decimals)
        hb_types.set_dimension_additional_lines(
            d, self._joined_additional_text(),
            self.additional_text_line_spacing)
        d.set_input('Additional Text Y Offset', self.additional_text_offset_y_amount)
        d.set_input('Additional Text X Offset', self.additional_text_offset_x_amount)
        d.set_input('Additional Text Size', self.additional_text_size)
        d.set_input('Replace Text', self.replace_text)
        d.set_input('Offset Text X Amount', self.text_x_offset_amount)
        if d.has_input('Bold Text'):
            d.set_input('Bold Text', self.text_bold)
            d.set_input('Italic Text', self.text_italic)
        if context.area:
            context.area.tag_redraw()
        return True

    def _apply_length_changes(self, dim):
        """Copy the length fields changed in this dialog onto dim, each
        extra keeping its meaning (+ closer, - away) on dim's own side."""
        leader, start, end = self.opened_lengths
        leader_changed = abs(self.leader_length - leader) > 1e-6
        start_changed = abs(self.leader_extra_start - start) > 1e-6
        end_changed = abs(self.leader_extra_end - end) > 1e-6
        if not (start_changed or end_changed):
            # Only the leader changed, or nothing: match the leaders.
            hb_types.set_leader_length_keep_extras(dim, self.leader_length)
            return
        if leader_changed:
            hb_types.set_leader_length_keep_extras(dim, self.leader_length)
        hb_types.ensure_dimension_leader_extras(
            hb_types.dimension_node_group(dim.obj))
        cur_start, cur_end = hb_types.get_leader_extras_toward(dim)
        hb_types.set_leader_extras_toward(
            dim,
            self.leader_extra_start if start_changed else cur_start,
            self.leader_extra_end if end_changed else cur_end)

    def _joined_additional_text(self):
        """The additional text lines joined with newlines, dropping empty
        trailing lines (an empty middle line is kept as a blank line)."""
        lines = [self.additional_text, self.additional_text_line_2,
                 self.additional_text_line_3]
        while len(lines) > 1 and not lines[-1]:
            lines.pop()
        return "\n".join(lines)

    def invoke(self, context, event):
        # Files from before the per-arm leader extras / multi-line
        # additional text get them here, the one place they are set
        # (no-op once present).
        ng = bpy.data.node_groups.get('GeoNodeDimension')
        hb_types.ensure_dimension_leader_extras(ng)
        hb_types.ensure_dimension_additional_lines(ng)
        hb_types.ensure_dimension_text_styles(
            hb_types.dimension_node_group(context.object), context.scene)
        hb_types.remove_dimension_text_gap(ng)
        hb_types.remove_dimension_text_gap(
            hb_types.dimension_node_group(context.object))
        hb_types.ensure_dimension_text_gap(ng)
        hb_types.ensure_dimension_text_gap(
            hb_types.dimension_node_group(context.object))
        hb_types.ensure_dimension_upright_gap(ng)
        hb_types.ensure_dimension_upright_gap(
            hb_types.dimension_node_group(context.object))
        self.dimension = hb_types.GeoNodeDimension(context.object)
        d = self.dimension
        self.opened_inputs = {name: d.get_input(name)
                              for name in self.LIVE_INPUTS
                              if d.has_input(name)}
        if d.has_input('Bold Text'):
            self.text_bold = bool(d.get_input('Bold Text'))
            self.text_italic = bool(d.get_input('Italic Text'))
        if d.has_input("Leader Extra Start"):
            (self.leader_extra_start,
             self.leader_extra_end) = hb_types.get_leader_extras_toward(d)
        self.tick_length = d.get_input("Tick Length")
        self.tick_thickness = d.get_input("Tick Thickness")
        self.line_thickness = d.get_input("Line Thickness")
        self.text_size = d.get_input("Text Size")
        self.leader_length = d.get_input("Leader Length")
        self.opened_lengths = (self.leader_length, self.leader_extra_start,
                               self.leader_extra_end)
        self.extend_line_amount = d.get_input("Extend Line")
        self.align_text_to_curve = d.get_input("Align Text To Curve")
        self.offset_text = d.get_input("Offset Text From Line")
        self.offset_text_amount = d.get_input("Offset Text Amount")
        self.flip_arrows = d.get_input("Flip Arrows")
        self.flip_text = d.get_input("Flip Text")
        self.decimals = d.get_input("Decimals")
        text_lines = (d.get_input("Additional Text") or "").split("\n")
        self.additional_text = text_lines[0]
        self.additional_text_line_2 = text_lines[1] if len(text_lines) > 1 else ""
        # Anything past the third line folds into the third.
        self.additional_text_line_3 = " ".join(text_lines[2:])
        if d.has_input("Additional Text Line Spacing"):
            self.additional_text_line_spacing = (
                d.get_input("Additional Text Line Spacing") or 1.0)
        self.additional_text_offset_y_amount = d.get_input("Additional Text Y Offset")
        self.additional_text_offset_x_amount = d.get_input("Additional Text X Offset")
        self.additional_text_size = d.get_input("Additional Text Size")
        self.replace_text = d.get_input("Replace Text") or ""
        self.text_x_offset_amount = d.get_input("Offset Text X Amount")
        # No additional text yet: start from the saved placement so a
        # suffix typed here matches the ones already on the drawings.
        # This project's saved placement wins; a project that never set
        # one takes the default saved from any project.
        hb_props = context.scene.home_builder
        if not self.additional_text:
            if hb_props.annotation_dimension_additional_text_saved:
                self.additional_text_offset_x_amount = hb_props.annotation_dimension_additional_text_x
                self.additional_text_offset_y_amount = hb_props.annotation_dimension_additional_text_y
                self.additional_text_size = hb_props.annotation_dimension_additional_text_size
            else:
                saved = hb_annotation_defaults.additional_text_placement()
                if saved is not None:
                    (self.additional_text_offset_x_amount,
                     self.additional_text_offset_y_amount,
                     self.additional_text_size) = saved
        # Ticked when this dimension already matches the saved defaults,
        # so the dialog shows that the defaults are in use.
        self.set_defaults = (
            hb_props.annotation_dimension_additional_text_saved
            and all(abs(a - b) < 1e-5 for a, b in (
                (self.text_size, hb_props.annotation_dimension_text_size),
                (self.tick_length, hb_props.annotation_dimension_tick_length),
                (self.tick_thickness, hb_props.annotation_dimension_tick_thickness),
                (self.line_thickness, hb_props.annotation_dimension_line_thickness),
                (self.extend_line_amount, hb_props.annotation_dimension_extend_line)))
            and hb_annotation_defaults.is_additional_text_placement(
                self.additional_text_offset_x_amount,
                self.additional_text_offset_y_amount,
                self.additional_text_size)
            and hb_annotation_defaults.is_leader_extras(
                self.leader_extra_start, self.leader_extra_end))
        self.opened_as_default = self.set_defaults
        return context.window_manager.invoke_props_dialog(self, width=400)

    def _draw_additional_text(self, layout):
        box = layout.box()
        row = box.row()
        row.label(text="Additional Text")
        row.prop(self, 'additional_text', text="")
        if self.additional_text != "":
            row = box.row()
            row.label(text="Offset")
            row.prop(self, 'additional_text_offset_x_amount', text="X")
            row.prop(self, 'additional_text_offset_y_amount', text="Y")
            row = box.row()
            row.label(text="Size")
            row.prop(self, 'additional_text_size', text="")
            row = box.row()
            row.label(text="Line 2")
            row.prop(self, 'additional_text_line_2', text="")
            if self.additional_text_line_2 or self.additional_text_line_3:
                row = box.row()
                row.label(text="Line 3")
                row.prop(self, 'additional_text_line_3', text="")
                row = box.row()
                row.label(text="Line Spacing")
                row.prop(self, 'additional_text_line_spacing', text="")

    def draw(self, context):
        layout = self.layout

        if self._brief():
            box = layout.box()
            row = box.row()
            row.label(text="Replace Text")
            row.prop(self, 'replace_text', text="")
            self._draw_additional_text(layout)
            layout.prop(self, 'show_all', toggle=True, icon='WINDOW')
            return

        box = layout.box()
        row = box.row()
        row.label(text="Leader Length")
        row.prop(self, 'leader_length', text="")
        row = box.row(align=True)
        row.label(text="Extra Length (+ closer, - away)")
        row.prop(self, 'leader_extra_start', text="Start")
        row.prop(self, 'leader_extra_end', text="End")
        box.prop(self, 'update_selected_dimensions')
        row = box.row()
        row.label(text="Decimals")
        row.prop(self, 'decimals', text="")
        row = box.row()
        row.label(text="Replace Text")
        row.prop(self, 'replace_text', text="")
        row = box.row()
        row.prop(self, 'flip_arrows', text="Flip Arrows")
        row.prop(self, 'flip_text', text="Flip Text")
        row = box.row()
        row.prop(self, 'offset_text')
        if self.offset_text:
            row.prop(self, 'offset_text_amount', text="")

        box = layout.box()
        row = box.row()
        row.label(text="Text Size")
        row.prop(self, 'text_size', text="")
        if self.dimension is not None and self.dimension.has_input('Bold Text'):
            row = box.row(align=True)
            row.label(text="Text Style")
            row.prop(self, 'text_bold', toggle=True, icon='BOLD')
            row.prop(self, 'text_italic', toggle=True, icon='ITALIC')
        row = box.row()
        row.label(text="Tick Length")
        row.prop(self, 'tick_length', text="")
        row = box.row()
        row.label(text="Tick Thickness")
        row.prop(self, 'tick_thickness', text="")
        row = box.row()
        row.label(text="Line Thickness")
        row.prop(self, 'line_thickness', text="")
        row = box.row()
        row.label(text="Extend Line Amount")
        row.prop(self, 'extend_line_amount', text="")
        box.prop(self, 'align_text_to_curve')
        row = box.row()
        row.label(text="Text X Offset Amount")
        row.prop(self, 'text_x_offset_amount', text="")

        self._draw_additional_text(layout)

        box = layout.box()
        row = box.row()
        row.prop(self, 'update_all_dimensions', text="Apply Sizes to All")
        row.prop(self, 'set_defaults', text="Set As Default")
        if self.set_defaults:
            _draw_default_note(layout, 'additional_text', (
                "OK with this checked makes these sizes this project's default,",
                "and the Extra Length and text offset the default in all projects.",
                "Dimensions whose Extra Length was set by hand keep it."))


class HOME_BUILDER_MT_dimension_commands(bpy.types.Menu):
    bl_label = "Dimension Commands"

    def draw(self, context):
        layout = self.layout
        obj = context.object
        # Honor a per-object prompt operator if one was tagged on the dim.
        if obj and obj.get("PROMPT_ID"):
            layout.operator_context = 'INVOKE_DEFAULT'
            layout.operator(obj["PROMPT_ID"], icon='WINDOW')
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator("home_builder.dimension_options", text="Dimension Options", icon='WINDOW')
        layout.separator()
        layout.operator("home_builder.flip_dimensions", text="Flip Dimensions", icon='ARROW_LEFTRIGHT')
        layout.operator("home_builder.flip_dimension_text", text="Flip Text", icon='FILE_FONT')
        layout.operator("home_builder.adjust_dimension_leader_length", text="Adjust Leader Length", icon='DRIVER_DISTANCE')
        layout.operator("home_builder.move_dimension_text", text="Move Text", icon='FONT_DATA')
        layout.operator("home_builder.update_dimensions", text="Update Dimensions", icon='FILE_REFRESH')
        layout.operator_menu_enum("home_builder.set_text_background", "mode",
                                  text="White Background", icon='IMAGE_BACKGROUND')
        layout.operator_menu_enum("home_builder.set_text_background_size", "size",
                                  text="White Background Size", icon='FULLSCREEN_ENTER')
        layout.operator("home_builder.toggle_text_background_preview",
                        text="Show All White Backgrounds", icon='OVERLAY',
                        depress=show_all_text_backgrounds(context))
        layout.separator()
        # hb_general.delete, not object.delete: the stock operator only
        # unlinks from the active scene and leaves the datablock alive
        # wherever a layout view still references it, so a "deleted"
        # dimension keeps printing.
        layout.operator("hb_general.delete", text="Delete Dimension", icon='X')


def is_reference_image(obj):
    """True for a reference image dropped into the viewport to trace."""
    return bool(obj and obj.type == 'EMPTY'
                and obj.empty_display_type == 'IMAGE')


def draw_reference_image_settings(layout, obj):
    """The reference image's own settings.

    Shared by the sidebar panel and the right-click dialog so the two
    cannot drift: a reference image is adjusted from wherever you happen
    to be looking at it, and both places have to offer the same handful
    of controls.
    """
    col = layout.column(align=True)
    col.use_property_split = True
    col.use_property_decorate = False
    col.prop(obj, "empty_display_size", text="Display Size")
    col.prop(obj, "empty_image_offset", text="Offset")
    col.separator()
    col.prop(obj, "show_empty_image_orthographic", text="Show in Ortho")
    col.prop(obj, "show_empty_image_perspective", text="Show in Perspective")
    col.prop(obj, "use_empty_image_alpha", text="Use Alpha")
    if obj.use_empty_image_alpha:
        col.prop(obj, "color", index=3, text="Opacity", slider=True)


def is_annotation_text(obj):
    """True for a 2D annotation text object the drafter placed."""
    return bool(obj and obj.type == 'FONT'
                and (obj.get('IS_DETAIL_TEXT')
                     or obj.get('IS_2D_ANNOTATION')))


def get_annotation_text_objects(context):
    """Annotation text the text commands act on.

    Every selected annotation text, so a block of notes can be set in
    one go. Falls back to the active object when the selection holds
    no text -- right-clicking an object makes it active without
    necessarily selecting it.
    """
    objs = [o for o in context.selected_objects if is_annotation_text(o)]
    if not objs and is_annotation_text(context.object):
        objs = [context.object]
    return objs


class HOME_BUILDER_OT_set_text_alignment(bpy.types.Operator):
    bl_idname = "home_builder.set_text_alignment"
    bl_label = "Set Text Alignment"
    bl_description = "Align the selected annotation text"
    bl_options = {'UNDO'}

    alignment: bpy.props.EnumProperty(
        name="Alignment",
        items=[('LEFT', "Left", "Align the text left"),
               ('CENTER', "Center", "Center the text"),
               ('RIGHT', "Right", "Align the text right")],
        default='LEFT')

    @classmethod
    def poll(cls, context):
        return len(get_annotation_text_objects(context)) > 0

    def execute(self, context):
        objs = get_annotation_text_objects(context)
        for obj in objs:
            obj.data.align_x = self.alignment
        return {'FINISHED'}


def is_text_bold(obj):
    """True when every character of an annotation text is set bold."""
    if not is_annotation_text(obj):
        return False
    body_format = obj.data.body_format
    return len(body_format) > 0 and all(c.use_bold for c in body_format)


def is_text_italic(obj):
    """True when every character of an annotation text is set italic."""
    if not is_annotation_text(obj):
        return False
    body_format = obj.data.body_format
    return len(body_format) > 0 and all(c.use_italic for c in body_format)


def is_text_underlined(obj):
    """True when every character of an annotation text is underlined."""
    if not is_annotation_text(obj):
        return False
    body_format = obj.data.body_format
    return len(body_format) > 0 and all(c.use_underline for c in body_format)


# Underline weight and drop as a fraction of the text size: a line about
# as heavy as the letter strokes, just clear of the descenders' baseline.
UNDERLINE_HEIGHT = 0.06
UNDERLINE_POSITION = -0.12


def set_underline_style(text_data):
    """Give ``text_data`` the drawing underline weight and position."""
    text_data.underline_height = UNDERLINE_HEIGHT
    text_data.underline_position = UNDERLINE_POSITION


_STYLE_MISSING_MESSAGE = {
    'BOLD': "No bold version of the annotation font is installed on "
            "this machine",
    'ITALIC': "No italic version of the annotation font is installed on "
              "this machine",
}


def _style_fonts_ready(op, context, text_data, want_bold, want_italic):
    """Load the annotation font's styled cuts into the text's slots.

    Blender takes the glyphs for a bold or italic character from
    font_bold / font_italic / font_bold_italic; leaving a slot on the
    built-in font would draw those characters in a different typeface
    instead of styling them. Reports and returns False when a cut the
    change needs is not installed."""
    missing = hb_details.load_text_style_fonts(text_data, context.scene)
    for style, wanted in (('BOLD', want_bold), ('ITALIC', want_italic)):
        if wanted and style in missing:
            op.report({'WARNING'}, _STYLE_MISSING_MESSAGE[style])
            return False
    return True


def _toggle_text_style(op, context, attr, is_set):
    objs = get_annotation_text_objects(context)
    # One state for the whole selection - on unless every text already
    # has it - so the menu entry reads as a single toggle no matter how
    # mixed the selection is.
    turn_on = not all(is_set(obj) for obj in objs)
    for obj in objs:
        text_data = obj.data
        if turn_on and not _style_fonts_ready(
                op, context, text_data, attr == 'use_bold',
                attr == 'use_italic'):
            return {'CANCELLED'}
        if turn_on and attr == 'use_underline':
            set_underline_style(text_data)
        for char in text_data.body_format:
            setattr(char, attr, turn_on)
        text_data.update_tag()
    return {'FINISHED'}


# White background behind a printed text or dimension figure: AUTO lets
# the drawing decide, ON / OFF override it for that one object, OUTLINE
# prints white round the letters instead of a box. Read by
# whatever builds the print-time text masks.
TEXT_BACKGROUND_KEY = "TEXT_BACKGROUND"
# How far that white background reaches past the letters: TIGHT, WIDE,
# or absent for the normal margin.
TEXT_BACKGROUND_SIZE_KEY = "TEXT_BACKGROUND_SIZE"


def is_annotation_dimension(obj):
    """True for a placed 2D dimension."""
    return bool(obj and obj.type == 'CURVE' and obj.get('IS_DIMENSION')
                and obj.get('IS_2D_ANNOTATION'))


def get_text_background_objects(context):
    """Selected annotation text and dimensions (else the active one)."""
    def ok(o):
        return is_annotation_text(o) or is_annotation_dimension(o)
    objs = [o for o in context.selected_objects if ok(o)]
    if not objs and ok(context.object):
        objs = [context.object]
    return objs


def text_background(obj):
    """'AUTO', 'ON', 'OUTLINE' or 'OFF' for one text or dimension."""
    value = str(obj.get(TEXT_BACKGROUND_KEY, 'AUTO')) if obj else 'AUTO'
    return value if value in ('ON', 'OFF', 'OUTLINE') else 'AUTO'


# fn(scenes) called after White Background changes, so whatever builds
# the text masks can rebuild them on those scenes straight away.
_text_background_handlers = []


def register_text_background_handler(fn):
    if fn not in _text_background_handlers:
        _text_background_handlers.append(fn)


def unregister_text_background_handler(fn):
    if fn in _text_background_handlers:
        _text_background_handlers.remove(fn)


class HOME_BUILDER_OT_set_text_background(bpy.types.Operator):
    bl_idname = "home_builder.set_text_background"
    bl_label = "White Background"
    bl_description = ("Choose whether the selected text or dimension prints "
                      "with a white background that masks the lines behind it")
    bl_options = {'UNDO'}

    mode: bpy.props.EnumProperty(
        name="White Background",
        items=[('AUTO', "Automatic",
                "Let the drawing decide, as it does for new text"),
               ('ON', "On", "Always print a white background behind it"),
               ('OUTLINE', "Outline",
                "Print a white outline round each letter instead of a box"),
               ('OFF', "Off", "Never print a white background behind it")],
        default='AUTO')

    @classmethod
    def poll(cls, context):
        return len(get_text_background_objects(context)) > 0

    def execute(self, context):
        scenes = []
        for obj in get_text_background_objects(context):
            if self.mode == 'AUTO':
                if TEXT_BACKGROUND_KEY in obj:
                    del obj[TEXT_BACKGROUND_KEY]
            else:
                obj[TEXT_BACKGROUND_KEY] = self.mode
            for scene in obj.users_scene:
                if scene not in scenes:
                    scenes.append(scene)
        for fn in list(_text_background_handlers):
            try:
                fn(scenes)
            except Exception as exc:
                print(f"White Background refresh failed: {exc}")
        return {'FINISHED'}


def _refresh_text_backgrounds(objs):
    scenes = []
    for obj in objs:
        for scene in obj.users_scene:
            if scene not in scenes:
                scenes.append(scene)
    for fn in list(_text_background_handlers):
        try:
            fn(scenes)
        except Exception as exc:
            print(f"White Background refresh failed: {exc}")


class HOME_BUILDER_OT_set_text_background_size(bpy.types.Operator):
    bl_idname = "home_builder.set_text_background_size"
    bl_label = "White Background Size"
    bl_description = ("Choose how far the white background reaches past the "
                      "letters of the selected text or dimension")
    bl_options = {'UNDO'}

    size: bpy.props.EnumProperty(
        name="White Background Size",
        items=[('TIGHT', "Tight", "Keep the white background close to the letters"),
               ('NORMAL', "Normal", "The usual margin round the letters"),
               ('WIDE', "Wide", "A wider margin round the letters")],
        default='NORMAL')

    @classmethod
    def poll(cls, context):
        return len(get_text_background_objects(context)) > 0

    def execute(self, context):
        objs = get_text_background_objects(context)
        for obj in objs:
            if self.size == 'NORMAL':
                if TEXT_BACKGROUND_SIZE_KEY in obj:
                    del obj[TEXT_BACKGROUND_SIZE_KEY]
            else:
                obj[TEXT_BACKGROUND_SIZE_KEY] = self.size
        _refresh_text_backgrounds(objs)
        return {'FINISHED'}


def show_all_text_backgrounds(context):
    wm = context.window_manager
    return bool(getattr(wm, 'hb_show_text_backgrounds', False))


class HOME_BUILDER_OT_toggle_text_background_preview(bpy.types.Operator):
    bl_idname = "home_builder.toggle_text_background_preview"
    bl_label = "Show All White Backgrounds"
    bl_description = ("Outline in the viewport every white background this "
                      "page will print behind its text and dimensions")

    def execute(self, context):
        wm = context.window_manager
        wm.hb_show_text_backgrounds = not wm.hb_show_text_backgrounds
        for area in context.screen.areas if context.screen else ():
            if area.type == 'VIEW_3D':
                area.tag_redraw()
        return {'FINISHED'}


class HOME_BUILDER_OT_toggle_text_bold(bpy.types.Operator):
    bl_idname = "home_builder.toggle_text_bold"
    bl_label = "Bold Text"
    bl_description = "Toggle bold on the selected annotation text"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return len(get_annotation_text_objects(context)) > 0

    def execute(self, context):
        return _toggle_text_style(self, context, 'use_bold', is_text_bold)


class HOME_BUILDER_OT_toggle_text_italic(bpy.types.Operator):
    bl_idname = "home_builder.toggle_text_italic"
    bl_label = "Italic Text"
    bl_description = "Toggle italic on the selected annotation text"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return len(get_annotation_text_objects(context)) > 0

    def execute(self, context):
        return _toggle_text_style(self, context, 'use_italic',
                                  is_text_italic)


class HOME_BUILDER_OT_toggle_text_underline(bpy.types.Operator):
    bl_idname = "home_builder.toggle_text_underline"
    bl_label = "Underline Text"
    bl_description = "Toggle underline on the selected annotation text"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return len(get_annotation_text_objects(context)) > 0

    def execute(self, context):
        return _toggle_text_style(self, context, 'use_underline',
                                  is_text_underlined)


def style_text_part(text_data, part, bold, italic, every=True,
                    match_case=True, underline=None):
    """Set bold / italic (and underline, unless ``underline`` is None) on
    the characters of ``text_data`` that spell ``part`` (every
    occurrence, or only the first). The rest of the text keeps its own
    style. Returns how many occurrences were styled."""
    body = text_data.body
    if not part:
        return 0
    hay = body if match_case else body.lower()
    needle = part if match_case else part.lower()
    count = 0
    start = 0
    body_format = text_data.body_format
    if underline:
        set_underline_style(text_data)
    while True:
        at = hay.find(needle, start)
        if at < 0:
            break
        for i in range(at, min(at + len(needle), len(body_format))):
            body_format[i].use_bold = bold
            body_format[i].use_italic = italic
            if underline is not None:
                body_format[i].use_underline = underline
        count += 1
        if not every:
            break
        start = at + len(needle)
    if count:
        text_data.update_tag()
    return count


class HOME_BUILDER_OT_style_text_part(bpy.types.Operator):
    """Make part of an annotation text bold, italic and/or underlined"""
    bl_idname = "home_builder.style_text_part"
    bl_label = "Bold / Italic / Underline Part of Text"
    bl_description = ("Make a word or phrase in the selected annotation "
                      "text bold, italic and/or underlined, leaving the "
                      "rest as it is")
    bl_options = {'UNDO'}

    part: bpy.props.StringProperty(
        name="Text",
        description="The word or phrase to style, typed as it appears in "
                    "the text (e.g. DETAIL:)")
    bold: bpy.props.BoolProperty(name="Bold", default=True)
    italic: bpy.props.BoolProperty(name="Italic", default=False)
    underline: bpy.props.BoolProperty(name="Underline", default=False)
    every: bpy.props.BoolProperty(
        name="Every Occurrence",
        description="Style every place the phrase appears, not just the "
                    "first",
        default=True)
    match_case: bpy.props.BoolProperty(name="Match Case", default=True)

    @classmethod
    def poll(cls, context):
        return len(get_annotation_text_objects(context)) > 0

    def invoke(self, context, event):
        if not self.part:
            # Offer the first line up to and including its first colon
            # (a title like "DETAIL: ..."), else the first word.
            obj = get_annotation_text_objects(context)[0]
            first = obj.data.body.split("\n", 1)[0]
            if ":" in first:
                self.part = first[:first.index(":") + 1]
            else:
                self.part = first.split(" ", 1)[0]
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'part')
        row = layout.row(align=True)
        row.prop(self, 'bold', toggle=True, icon='BOLD')
        row.prop(self, 'italic', toggle=True, icon='ITALIC')
        row.prop(self, 'underline', toggle=True, icon='UNDERLINE')
        layout.prop(self, 'every')
        layout.prop(self, 'match_case')
        col = layout.column(align=True)
        col.label(text="Turn all off to make the phrase plain again.",
                  icon='INFO')
        col.label(text="Retyping the text clears part styling.",
                  icon='BLANK1')

    def execute(self, context):
        if not self.part:
            self.report({'WARNING'}, "Type the word or phrase to style")
            return {'CANCELLED'}
        styled = 0
        for obj in get_annotation_text_objects(context):
            if (self.bold or self.italic) and not _style_fonts_ready(
                    self, context, obj.data, self.bold, self.italic):
                return {'CANCELLED'}
            styled += style_text_part(obj.data, self.part, self.bold,
                                      self.italic, self.every,
                                      self.match_case, self.underline)
        if not styled:
            self.report({'WARNING'},
                        f'"{self.part}" is not in the selected text')
            return {'CANCELLED'}
        return {'FINISHED'}


def _draw_default_note(layout, key, lines):
    """Note under a 'save as default' box: where the default was set and
    that OK with the box ticked makes these values the new default."""
    col = layout.box().column(align=True)
    src = hb_annotation_defaults.saved_from(key)
    if src:
        col.label(text=f"Default set in {src}", icon='INFO')
    for i, line in enumerate(lines):
        col.label(text=line, icon='INFO' if i == 0 and not src else 'BLANK1')


# Line spacing each text had when the dialog opened, by object name, so
# Cancel can put back what the live preview changed.
_line_spacing_before = {}


def _preview_line_spacing(self, context):
    for obj in get_annotation_text_objects(context):
        obj.data.space_line = self.spacing


class HOME_BUILDER_OT_set_text_line_spacing(bpy.types.Operator):
    bl_idname = "home_builder.set_text_line_spacing"
    bl_label = "Line Spacing"
    bl_description = ("Set the space between lines of the selected annotation "
                      "text (1.0 is normal)")
    bl_options = {'UNDO'}

    spacing: bpy.props.FloatProperty(
        name="Line Spacing", min=0.1, max=5.0, default=1.0, step=5,
        description="Distance between lines, as a multiple of the "
                    "normal spacing",
        update=_preview_line_spacing)
    set_default: bpy.props.BoolProperty(
        name="Use for New Text",
        description="New text in every project starts with this line "
                    "spacing")  # type: ignore

    @classmethod
    def poll(cls, context):
        return len(get_annotation_text_objects(context)) > 0

    def invoke(self, context, event):
        objs = get_annotation_text_objects(context)
        _line_spacing_before.clear()
        _line_spacing_before.update(
            {o.name: o.data.space_line for o in objs})
        active = context.object if context.object in objs else objs[0]
        self.spacing = active.data.space_line
        # Ticked when the text already has the saved default, so the
        # dialog shows that the default is in use.
        self.set_default = hb_annotation_defaults.is_text_line_spacing(
            self.spacing)
        return context.window_manager.invoke_props_dialog(self, width=360)

    def execute(self, context):
        # The same Line Spacing as Blender's Paragraph panel, so the two
        # never disagree.
        _line_spacing_before.clear()
        for obj in get_annotation_text_objects(context):
            obj.data.space_line = self.spacing
        if self.set_default:
            hb_annotation_defaults.save(
                text_line_spacing=self.spacing,
                text_line_spacing_from=hb_annotation_defaults.project_label())
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'spacing')
        layout.prop(self, 'set_default')
        if self.set_default:
            _draw_default_note(layout, 'text_line_spacing', (
                "OK with this checked makes this spacing the",
                "default for new text in all projects"))

    def cancel(self, context):
        # The text already shows the previewed spacing; undo that.
        for name, value in _line_spacing_before.items():
            obj = bpy.data.objects.get(name)
            if obj is not None and obj.type == 'FONT':
                obj.data.space_line = value
        _line_spacing_before.clear()


class HOME_BUILDER_MT_text_commands(bpy.types.Menu):
    """Right-click commands for a placed annotation text.

    Annotation text carries no MENU_ID of its own, so ui/menu_apend
    falls back to this menu for any 2D annotation text. That way notes
    already placed in a saved project get the commands too."""

    bl_label = "Text Commands"

    def draw(self, context):
        layout = self.layout
        obj = context.object
        current = obj.data.align_x if is_annotation_text(obj) else None
        layout.operator_context = 'INVOKE_DEFAULT'
        alignments = (
            ('LEFT', "Align Left", 'ALIGN_LEFT'),
            ('CENTER', "Align Center", 'ALIGN_CENTER'),
            ('RIGHT', "Align Right", 'ALIGN_RIGHT'),
        )
        for value, label, icon in alignments:
            props = layout.operator("home_builder.set_text_alignment",
                                    text=label, icon=icon,
                                    depress=(current == value))
            props.alignment = value
        layout.operator("home_builder.toggle_text_bold", text="Bold",
                        icon='BOLD', depress=is_text_bold(obj))
        layout.operator("home_builder.toggle_text_italic", text="Italic",
                        icon='ITALIC', depress=is_text_italic(obj))
        layout.operator("home_builder.toggle_text_underline",
                        text="Underline", icon='UNDERLINE',
                        depress=is_text_underlined(obj))
        layout.operator("home_builder.style_text_part",
                        text="Bold / Italic / Underline Part of Text...",
                        icon='SMALL_CAPS')
        layout.operator("home_builder.set_text_line_spacing",
                        text="Line Spacing...", icon='LINENUMBERS_ON')
        layout.operator_menu_enum("home_builder.set_text_background", "mode",
                                  text="White Background", icon='IMAGE_BACKGROUND')
        layout.operator_menu_enum("home_builder.set_text_background_size", "size",
                                  text="White Background Size", icon='FULLSCREEN_ENTER')
        layout.operator("home_builder.toggle_text_background_preview",
                        text="Show All White Backgrounds", icon='OVERLAY',
                        depress=show_all_text_backgrounds(context))
        layout.separator()
        # See Delete Dimension above: the stock delete can leave the
        # note alive in a layout view's content collection.
        layout.operator("hb_general.delete", text="Delete Text", icon='X')


class HOME_BUILDER_OT_show_reference_image_properties(bpy.types.Operator):
    """Show the reference image's display settings"""
    bl_idname = "home_builder.reference_image_options"
    bl_label = "Image Properties"
    bl_description = "Display size, offset and visibility for this reference image"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return is_reference_image(context.object)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        # Straight onto the object: these are Blender's own empty-image
        # properties, so there is nothing to copy in and write back --
        # and editing them live is what makes the dialog worth opening,
        # because you watch the image move while you drag.
        obj = context.object
        if is_reference_image(obj):
            draw_reference_image_settings(self.layout, obj)
        else:
            self.layout.label(text="No reference image selected", icon='INFO')

    def execute(self, context):
        return {'FINISHED'}


class HOME_BUILDER_MT_reference_image_commands(bpy.types.Menu):
    """Right-click commands for a reference image.

    A dropped image carries no MENU_ID -- Blender makes the object, not
    us -- so ui/menu_apend falls back to this menu for any image empty.
    An image already traced against in a saved project gets the commands
    the same way."""

    bl_label = "Reference Image Commands"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator("home_builder.set_scale_with_two_points",
                        text="Set Image Scale", icon='FIXED_SIZE')
        layout.operator("home_builder.reference_image_options",
                        text="Show Image Properties", icon='IMAGE_DATA')


def draw_home_builder_menu(self, context):
    self.layout.menu("HOME_BUILDER_MT_main_menu")


classes = (
    HOME_BUILDER_OT_change_units,
    HOME_BUILDER_MT_change_units,
    HOME_BUILDER_MT_main_menu,
    HOME_BUILDER_MT_wall_commands,
    HOME_BUILDER_MT_soffit_commands,
    HOME_BUILDER_MT_cutter_commands,
    HOME_BUILDER_MT_floor_ceiling_commands,
    HOME_BUILDER_MT_door_commands,
    HOME_BUILDER_MT_obstacle_commands,
    HOME_BUILDER_MT_window_commands,
    HOME_BUILDER_OT_flip_dimensions,
    HOME_BUILDER_OT_flip_dimension_text,
    HOME_BUILDER_OT_update_dimensions,
    HOME_BUILDER_OT_adjust_dimension_leader_length,
    HOME_BUILDER_OT_move_dimension_text,
    HOME_BUILDER_OT_show_dimension_properties,
    HOME_BUILDER_MT_dimension_commands,
    HOME_BUILDER_OT_set_text_alignment,
    HOME_BUILDER_OT_toggle_text_bold,
    HOME_BUILDER_OT_toggle_text_italic,
    HOME_BUILDER_OT_toggle_text_underline,
    HOME_BUILDER_OT_style_text_part,
    HOME_BUILDER_OT_set_text_line_spacing,
    HOME_BUILDER_OT_set_text_background,
    HOME_BUILDER_OT_set_text_background_size,
    HOME_BUILDER_OT_toggle_text_background_preview,
    HOME_BUILDER_MT_text_commands,
    HOME_BUILDER_OT_show_reference_image_properties,
    HOME_BUILDER_MT_reference_image_commands,
)


@bpy.app.handlers.persistent
def _fill_text_style_slots(_dummy):
    try:
        hb_details.fill_annotation_style_slots()
    except Exception:
        pass


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_editor_menus.append(draw_home_builder_menu)
    bpy.types.WindowManager.hb_show_text_backgrounds = bpy.props.BoolProperty(
        name="Show All White Backgrounds", default=False)
    if _fill_text_style_slots not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_fill_text_style_slots)


def unregister():
    if _fill_text_style_slots in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_fill_text_style_slots)
    if hasattr(bpy.types.WindowManager, 'hb_show_text_backgrounds'):
        del bpy.types.WindowManager.hb_show_text_backgrounds
    bpy.types.TOPBAR_MT_editor_menus.remove(draw_home_builder_menu)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
