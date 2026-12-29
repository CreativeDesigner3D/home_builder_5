import bpy
import math
import os
from .. import types_frameless
from .. import solver_frameless
from .. import sheet_faces
from .... import hb_utils, hb_types, hb_project, units
from ....units import inch


def get_door_from_cabinet(cabinet_obj):
    """Find a door front in the cabinet to match dimensions from."""
    for child in cabinet_obj.children_recursive:
        if child.get('IS_DOOR_FRONT') or child.get('IS_DRAWER_FRONT'):
            # Check if it has door style applied
            for mod in child.modifiers:
                if mod.type == 'NODES' and mod.node_group:
                    if 'Top Rail Width' in mod.node_group.interface.items_tree:
                        return child
    return None


def get_door_style_from_front(front_obj):
    """Get door style dimensions from a front object."""
    if not front_obj:
        return None
    
    for mod in front_obj.modifiers:
        if mod.type == 'NODES' and mod.node_group:
            ng = mod.node_group
            if 'Top Rail Width' in ng.interface.items_tree:
                def get_input(name):
                    if name in ng.interface.items_tree:
                        node_input = ng.interface.items_tree[name]
                        return hb_utils.try_get_gn_input(mod, node_input.identifier)
                    return None
                
                return {
                    'top_rail_width': get_input('Top Rail Width'),
                    'bottom_rail_width': get_input('Bottom Rail Width'),
                    'left_stile_width': get_input('Left Stile Width'),
                    'right_stile_width': get_input('Right Stile Width'),
                    'panel_thickness': get_input('Panel Thickness'),
                    'panel_inset': get_input('Panel Inset'),
                }
    return None


def get_cabinet_style_materials(cabinet_obj):
    """Get the finish material from cabinet style."""
    style_index = cabinet_obj.get('CABINET_STYLE_INDEX', 0)
    main_scene = hb_project.get_main_scene()
    main_props = main_scene.hb_frameless
    
    if main_props.cabinet_styles and style_index < len(main_props.cabinet_styles):
        style = main_props.cabinet_styles[style_index]
        return style.get_finish_material()
    return None, None


class hb_frameless_OT_update_finished_end(bpy.types.Operator):
    bl_idname = "hb_frameless.update_finished_end"
    bl_label = "Update Finished End"
    bl_description = "Update the finished end condition for the selected cabinet"
    bl_options = {'UNDO'}

    side: bpy.props.EnumProperty(
        name="Side",
        items=[
            ('LEFT', "Left", "Left side"),
            ('RIGHT', "Right", "Right side"),
            ('BACK', "Back", "Back panel"),
        ],
        default='LEFT'
    )  # type: ignore

    finished_end_type: bpy.props.EnumProperty(
        name="Finished End Type",
        items=[
            ('NONE', "None (Remove)", "Remove finished end"),
            ('SLAB', "Applied Finished End", "A finished slab panel applied over the side"),
            ('5PIECE', "5-Piece Panel", "5-piece panel matching door style"),
        ],
        default='5PIECE'
    )  # type: ignore

    panel_to_floor: bpy.props.BoolProperty(
        name="Panel to Floor",
        description="Extend panel to floor (below toe kick)",
        default=True
    )  # type: ignore

    match_door_style: bpy.props.BoolProperty(
        name="Match Door Style",
        description="Match rail/stile dimensions from cabinet door",
        default=True
    )  # type: ignore

    top_rail_width: bpy.props.FloatProperty(
        name="Top Rail Width",
        default=inch(2.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore

    bottom_rail_width: bpy.props.FloatProperty(
        name="Bottom Rail Width",
        default=inch(2.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore

    stile_width: bpy.props.FloatProperty(
        name="Stile Width",
        default=inch(2.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore

    cabinet_obj = None
    door_obj = None
    door_style = None

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj:
            cabinet_bp = hb_utils.get_cabinet_bp(obj)
            return cabinet_bp is not None
        return False

    def has_applied_end(self, cabinet_obj, side):
        """Check if cabinet already has an applied end on the specified side."""
        for child in cabinet_obj.children:
            if child.get('IS_APPLIED_END_' + side):
                return True
        return False

    def remove_applied_end(self, cabinet_obj, side):
        """Remove existing applied end from specified side."""
        for child in list(cabinet_obj.children):
            if child.get('IS_APPLIED_END_' + side):
                hb_utils.delete_obj_and_children(child)

    def create_slab_panel(self, context, cabinet_obj, side):
        """Create a simple slab applied end panel."""
        props = bpy.context.scene.hb_frameless
        cabinet = hb_types.GeoNodeCage(cabinet_obj)
        
        
        # Extension to be flush with door front
        front_extension = inch(0.875)  # gap + thickness
        
        panel = types_frameless.CabinetPart()
        panel.create(f'Applied Finished End {side.title()}')
        panel.obj['IS_APPLIED_END_' + side] = True
        panel.obj['IS_SLAB_PANEL'] = True
        panel.obj[solver_frameless.PART_ROLE_KEY] = 'APPLIED_END_' + side
        panel.obj[solver_frameless.PANEL_TO_FLOOR_KEY] = bool(self.panel_to_floor)
        panel.obj['MENU_ID'] = 'HOME_BUILDER_MT_applied_end_commands'
        panel.obj.parent = cabinet_obj
        panel.obj.location.z = 0
        
        if side == 'LEFT':
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.obj.location.x = 0
            panel.set_input("Mirror Y", True)
            panel.set_input("Mirror Z", False)
            
        elif side == 'RIGHT':
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.set_input("Mirror Y", True)
            panel.set_input("Mirror Z", True)
            
        elif side == 'BACK':
            panel.obj.rotation_euler.x = math.radians(90)
            panel.obj.location.y = 0
            panel.set_input("Mirror Y", False)
            panel.set_input("Mirror Z", True)
        
        panel.set_input("Thickness", props.default_carcass_part_thickness)
        
        # Assign materials
        material, material_rotated = get_cabinet_style_materials(cabinet_obj)
        if material:
            panel.set_input("Top Surface", material)
            panel.set_input("Bottom Surface", material)
            panel.set_input("Edge W1", material_rotated)
            panel.set_input("Edge W2", material_rotated)
            panel.set_input("Edge L1", material_rotated)
            panel.set_input("Edge L2", material_rotated)
        
        # The panel is sized and placed by the solver.
        solver_frameless.recalculate_cabinet(cabinet_obj)
        return panel.obj

    def create_5piece_panel(self, context, cabinet_obj, side):
        """Create a 5-piece applied end panel matching door style."""
        props = bpy.context.scene.hb_frameless
        cabinet = hb_types.GeoNodeCage(cabinet_obj)
        
        
        
        # Create the base panel
        panel = types_frameless.CabinetPart()
        panel.create(f'Applied Panel 5Piece {side.title()}')
        panel.obj['IS_APPLIED_END_' + side] = True
        panel.obj['IS_APPLIED_PANEL_5PIECE'] = True
        panel.obj[solver_frameless.PART_ROLE_KEY] = 'APPLIED_END_' + side
        panel.obj[solver_frameless.PANEL_TO_FLOOR_KEY] = bool(self.panel_to_floor)
        panel.obj['MENU_ID'] = 'HOME_BUILDER_MT_applied_end_commands'
        panel.obj.parent = cabinet_obj
        
        # Finish both sides of panel
        panel.obj['Finish Top'] = True
        panel.obj['Finish Bottom'] = True
        
        if side == 'LEFT':
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.obj.location.x = 0
            panel.set_input("Mirror Y", True)
            panel.set_input("Mirror Z", False)
            
            
            
        elif side == 'RIGHT':
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.set_input("Mirror Y", True)
            panel.set_input("Mirror Z", True)
            
            
            
        elif side == 'BACK':
            panel.obj.rotation_euler.x = math.radians(90)
            panel.obj.location.y = 0
            panel.set_input("Mirror Y", False)
            panel.set_input("Mirror Z", True)
        
        panel.set_input("Thickness", inch(0.75))
        
        # Add 5-piece door modifier
        door_style_mod = panel.add_part_modifier('CPM_5PIECEDOOR', 'Door Style')
        
        # Set dimensions
        if self.match_door_style and self.door_style:
            door_style_mod.set_input("Left Stile Width", self.door_style.get('left_stile_width', self.stile_width))
            door_style_mod.set_input("Right Stile Width", self.door_style.get('right_stile_width', self.stile_width))
            door_style_mod.set_input("Top Rail Width", self.door_style.get('top_rail_width', self.top_rail_width))
            door_style_mod.set_input("Bottom Rail Width", self.door_style.get('bottom_rail_width', self.bottom_rail_width))
            door_style_mod.set_input("Panel Thickness", self.door_style.get('panel_thickness', inch(0.75)))
            door_style_mod.set_input("Panel Inset", self.door_style.get('panel_inset', inch(0.25)))
        else:
            door_style_mod.set_input("Left Stile Width", self.stile_width)
            door_style_mod.set_input("Right Stile Width", self.stile_width)
            door_style_mod.set_input("Top Rail Width", self.top_rail_width)
            door_style_mod.set_input("Bottom Rail Width", self.bottom_rail_width)
            door_style_mod.set_input("Panel Thickness", inch(0.75))
            door_style_mod.set_input("Panel Inset", inch(0.25))
        
        # Assign materials
        material, material_rotated = get_cabinet_style_materials(cabinet_obj)
        if material:
            # Assign to base cutpart
            panel.set_input("Top Surface", material)
            panel.set_input("Bottom Surface", material)
            panel.set_input("Edge W1", material_rotated)
            panel.set_input("Edge W2", material_rotated)
            panel.set_input("Edge L1", material_rotated)
            panel.set_input("Edge L2", material_rotated)
            
            # Assign to 5-piece door modifier
            try:
                door_style_mod.set_input("Stile Material", material)
                door_style_mod.set_input("Rail Material", material)
                door_style_mod.set_input("Panel Material", material)
            except:
                pass  # Some inputs may not exist
        
        door_style_mod.mod.show_viewport = True
        
        # The panel is sized and placed by the solver.
        solver_frameless.recalculate_cabinet(cabinet_obj)
        return panel.obj

    def invoke(self, context, event):
        self.cabinet_obj = hb_utils.get_cabinet_bp(context.object)
        if not self.cabinet_obj:
            return {'CANCELLED'}
        
        # With no side asked for, take it from the object's name.
        obj_name = ('' if self.properties.is_property_set('side')
                    else context.object.name.upper())
        if 'LEFT' in obj_name:
            self.side = 'LEFT'
        elif 'RIGHT' in obj_name:
            self.side = 'RIGHT'
        elif 'BACK' in obj_name:
            self.side = 'BACK'
        
        # Try to get door dimensions
        self.door_obj = get_door_from_cabinet(self.cabinet_obj)
        self.door_style = get_door_style_from_front(self.door_obj)
        
        # Pre-fill values from door style if available
        if self.door_style:
            if self.door_style.get('top_rail_width'):
                self.top_rail_width = self.door_style['top_rail_width']
            if self.door_style.get('bottom_rail_width'):
                self.bottom_rail_width = self.door_style['bottom_rail_width']
            if self.door_style.get('left_stile_width'):
                self.stile_width = self.door_style['left_stile_width']
        
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=300)

    def execute(self, context):
        cabinet_bp = hb_utils.get_cabinet_bp(context.object)
        if not cabinet_bp:
            self.report({'ERROR'}, "Could not find cabinet")
            return {'CANCELLED'}
        
        # Remove existing applied end
        self.remove_applied_end(cabinet_bp, self.side)
        from .. import exposure
        if not exposure._running and self.side in exposure.AUTO_SIDES:
            # Chosen by hand: it stays until handed back to automatic.
            exposure.set_manual(cabinet_bp, self.side)
        
        # Create new panel based on type
        if self.finished_end_type == 'NONE':
            pass  # Just removed, nothing to add
        elif self.finished_end_type == 'SLAB':
            self.create_slab_panel(context, cabinet_bp, self.side)
        elif self.finished_end_type == '5PIECE':
            self.create_5piece_panel(context, cabinet_bp, self.side)
        
        hb_utils.run_calc_fix(context, cabinet_bp)
        
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        
        box = layout.box()
        box.label(text=f"Update {self.side.title()} Finished End", icon='MOD_SOLIDIFY')
        
        col = box.column(align=True)
        col.prop(self, "finished_end_type", text="Type")
        
        if self.finished_end_type == 'SLAB':
            col.separator()
            col.prop(self, "panel_to_floor")

        if self.finished_end_type == '5PIECE':
            col.separator()
            col.prop(self, "panel_to_floor")
            col.separator()
            col.prop(self, "match_door_style")
            
            if not self.match_door_style:
                box2 = layout.box()
                box2.label(text="Custom Dimensions", icon='SETTINGS')
                col2 = box2.column(align=True)
                col2.prop(self, "top_rail_width")
                col2.prop(self, "bottom_rail_width")
                col2.prop(self, "stile_width")
            elif self.door_style:
                box2 = layout.box()
                box2.label(text="Door Style Dimensions (Read Only):", icon='INFO')
                col2 = box2.column(align=True)
                col2.enabled = False
                col2.prop(self, "top_rail_width", text="Top Rail")
                col2.prop(self, "bottom_rail_width", text="Bottom Rail")
                col2.prop(self, "stile_width", text="Stile Width")
            else:
                box2 = layout.box()
                box2.label(text="No door found - using defaults", icon='ERROR')


class hb_frameless_OT_applied_panel_prompts(bpy.types.Operator):
    bl_idname = "hb_frameless.applied_panel_prompts"
    bl_label = "Applied Panel Prompts"
    bl_description = "Edit applied panel properties"
    bl_options = {'UNDO'}

    top_rail_width: bpy.props.FloatProperty(
        name="Top Rail Width",
        default=inch(2.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore

    bottom_rail_width: bpy.props.FloatProperty(
        name="Bottom Rail Width",
        default=inch(2.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore

    left_stile_width: bpy.props.FloatProperty(
        name="Left Stile Width",
        default=inch(2.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore

    right_stile_width: bpy.props.FloatProperty(
        name="Right Stile Width",
        default=inch(2.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore

    panel_obj = None
    door_style_mod = None

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj and obj.get('IS_APPLIED_PANEL_5PIECE')

    def get_door_style_mod(self, obj):
        """Get the door style modifier from the object."""
        for mod in obj.modifiers:
            if mod.type == 'NODES' and 'Door Style' in mod.name:
                return mod
        return None

    def invoke(self, context, event):
        self.panel_obj = context.object
        self.door_style_mod = self.get_door_style_mod(self.panel_obj)
        
        if self.door_style_mod and self.door_style_mod.node_group:
            ng = self.door_style_mod.node_group
            
            def get_input(name):
                if name in ng.interface.items_tree:
                    node_input = ng.interface.items_tree[name]
                    return hb_utils.try_get_gn_input(self.door_style_mod, node_input.identifier)
                return None
            
            trw = get_input('Top Rail Width')
            brw = get_input('Bottom Rail Width')
            lsw = get_input('Left Stile Width')
            rsw = get_input('Right Stile Width')
            
            if trw is not None:
                self.top_rail_width = trw
            if brw is not None:
                self.bottom_rail_width = brw
            if lsw is not None:
                self.left_stile_width = lsw
            if rsw is not None:
                self.right_stile_width = rsw
        
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=300)

    def execute(self, context):
        if not self.panel_obj or not self.door_style_mod:
            return {'CANCELLED'}
        
        ng = self.door_style_mod.node_group
        
        def set_input(name, value):
            if name in ng.interface.items_tree:
                node_input = ng.interface.items_tree[name]
                ng.interface_update(context)
                hb_utils.set_gn_input(self.door_style_mod, node_input.identifier, value)
        
        set_input('Top Rail Width', self.top_rail_width)
        set_input('Bottom Rail Width', self.bottom_rail_width)
        set_input('Left Stile Width', self.left_stile_width)
        set_input('Right Stile Width', self.right_stile_width)
        
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        
        box = layout.box()
        box.label(text="5-Piece Panel Dimensions", icon='MOD_SOLIDIFY')
        
        col = box.column(align=True)
        col.prop(self, "top_rail_width")
        col.prop(self, "bottom_rail_width")
        col.separator()
        col.prop(self, "left_stile_width")
        col.prop(self, "right_stile_width")


# The carcass part behind each side a finish condition is set on.
FINISH_SIDE_ROLES = {
    'LEFT': 'LEFT_SIDE',
    'RIGHT': 'RIGHT_SIDE',
    'BACK': 'BACK',
    # A corner cabinet has a back along each wall.
    'LEFT_BACK': 'LEFT_BACK',
    'RIGHT_BACK': 'RIGHT_BACK',
    'TOP': 'TOP',
    'BOTTOM': 'BOTTOM',
}
FINISH_ROLE_SIDES = {role: side for side, role in FINISH_SIDE_ROLES.items()}
# Sides an applied panel can go on.
PANEL_SIDES = ('LEFT', 'RIGHT', 'BACK')
FINISH_CONDITIONS = [
    ('UNFINISHED', "Unfinished", "The outside face in the interior material"),
    ('FINISHED', "Finished", "The outside face in the finish material"),
    ('SLAB', "Applied Finished End", "A finished slab panel applied over the side"),
    ('5PIECE', "Applied 5-Piece Panel", "A five-piece panel matching the doors"),
]


def finish_condition(cabinet_obj, side):
    """The side's condition as FINISH_CONDITIONS names it."""
    for child in cabinet_obj.children:
        if side in PANEL_SIDES and child.get('IS_APPLIED_END_' + side):
            return '5PIECE' if child.get('IS_APPLIED_PANEL_5PIECE') else 'SLAB'
    part = solver_frameless.carcass_parts(cabinet_obj).get(FINISH_SIDE_ROLES[side])
    if part is None:
        return None
    # Every carcass part faces out on its Bottom Surface.
    style = _cabinet_style(cabinet_obj)
    two_sided = style is not None and style.exterior_two_sided()
    finished = sheet_faces.finished_faces(part, two_sided)[1]
    return 'FINISHED' if finished else 'UNFINISHED'


def room_panel_to_floor(scene, side):
    """Whether the room runs an applied panel on ``side`` to the floor:
    backs and ends each have their own setting."""
    prop = 'applied_back_to_floor' if side == 'BACK' else 'applied_end_to_floor'
    return bool(getattr(scene.hb_frameless, prop, True))


def set_finish_condition(context, cabinet_obj, side, condition):
    """Put one side of one cabinet in ``condition``. The panels come
    from Update Finished End, sized to the cabinet's doors; a covered
    side goes unfinished under its panel."""
    if condition in ('SLAB', '5PIECE') and side not in PANEL_SIDES:
        return False
    part = solver_frameless.carcass_parts(cabinet_obj).get(FINISH_SIDE_ROLES[side])
    if side in PANEL_SIDES:
        kind = condition if condition in ('SLAB', '5PIECE') else 'NONE'
        kwargs = {'side': side, 'finished_end_type': kind}
        kwargs['panel_to_floor'] = room_panel_to_floor(context.scene, side)
        door_style = get_door_style_from_front(get_door_from_cabinet(cabinet_obj))
        if kind == '5PIECE' and door_style:
            for key, arg in (('top_rail_width', 'top_rail_width'),
                             ('bottom_rail_width', 'bottom_rail_width'),
                             ('left_stile_width', 'stile_width')):
                if door_style.get(key):
                    kwargs[arg] = door_style[key]
        with context.temp_override(object=cabinet_obj, active_object=cabinet_obj,
                                   selected_objects=[cabinet_obj]):
            bpy.ops.hb_frameless.update_finished_end('EXEC_DEFAULT', **kwargs)
    if side == 'BOTTOM' and solver_frameless.FINISHED_BOTTOM_KEY in cabinet_obj:
        # The bottom itself is being set: an applied panel under it goes.
        cabinet_obj[solver_frameless.FINISHED_BOTTOM_KEY] = 0
    if part is not None:
        part['Finish Top'] = False
        part['Finish Bottom'] = condition == 'FINISHED'
    return True


# The panels of finished stock that can be applied under an upper, as
# the cabinet's Finished Bottom prompt numbers them.
FINISHED_BOTTOM_PANELS = [
    ('1', "Applied 1/4\" Panel", "A 1/4 in panel of finished stock under the cabinet"),
    ('2', "Applied 3/4\" Panel", "A 3/4 in panel of finished stock under the cabinet"),
]


def cover_bottom(cabinet_obj):
    """A panel of finished stock went on under ``cabinet_obj``: the
    bottom it covers goes unfinished, as a side does under an applied
    end panel."""
    part = solver_frameless.carcass_parts(cabinet_obj).get('BOTTOM')
    if part is None:
        return
    part['Finish Top'] = False
    part['Finish Bottom'] = False
    _paint(cabinet_obj)


def takes_finished_bottom(cabinet_obj):
    """A straight upper: the cabinet whose underside is seen."""
    return (cabinet_obj is not None
            and bool(cabinet_obj.get('IS_FRAMELESS_CABINET_CAGE'))
            and not cabinet_obj.get('IS_CORNER_CABINET')
            and solver_frameless.carcass_kind(cabinet_obj) == 'UPPER')


def finished_bottom_cabinets(context):
    """The selected cabinets a bottom finish applies to."""
    objs = list(context.selected_objects)
    if context.object is not None and context.object not in objs:
        objs.append(context.object)
    cabinets = []
    for obj in objs:
        cabinet = hb_utils.get_cabinet_bp(obj)
        if takes_finished_bottom(cabinet) and cabinet not in cabinets:
            cabinets.append(cabinet)
    return cabinets


def takes_light_valance(cabinet_obj):
    """An upper cabinet, straight or corner."""
    return (cabinet_obj is not None
            and bool(cabinet_obj.get('IS_FRAMELESS_CABINET_CAGE'))
            and solver_frameless.carcass_kind(cabinet_obj)
            in ('UPPER', 'CORNER_UPPER'))


def light_valance_cabinets(context):
    """The selected cabinets a light valance goes under."""
    objs = list(context.selected_objects)
    if context.object is not None and context.object not in objs:
        objs.append(context.object)
    cabinets = []
    for obj in objs:
        cabinet = hb_utils.get_cabinet_bp(obj)
        if takes_light_valance(cabinet) and cabinet not in cabinets:
            cabinets.append(cabinet)
    return cabinets


def _cabinet_style(cabinet_obj):
    styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
    if not len(styles):
        return None
    index = cabinet_obj.get('CABINET_STYLE_INDEX', 0)
    return styles[index] if 0 <= index < len(styles) else styles[0]


def _paint(cabinet_obj):
    style = _cabinet_style(cabinet_obj)
    if style is not None:
        style.apply_materials_to_cabinet(cabinet_obj)


class hb_frameless_OT_set_finish_condition(bpy.types.Operator):
    """Set the finish condition of a side of the selected cabinets, or of
    the selected carcass parts"""
    bl_idname = "hb_frameless.set_finish_condition"
    bl_label = "Finish Condition"
    bl_description = "Set how this side is finished"
    bl_options = {'UNDO'}

    side: bpy.props.EnumProperty(
        name="Side",
        items=[('PART', "Selected Parts", "The carcass parts selected"),
               ('LEFT', "Left", ""), ('RIGHT', "Right", ""), ('BACK', "Back", ""),
               ('LEFT_BACK', "Left Back", ""), ('RIGHT_BACK', "Right Back", ""),
               ('TOP', "Top", ""), ('BOTTOM', "Bottom", "")],
        default='PART') # type: ignore
    condition: bpy.props.EnumProperty(
        name="Condition", items=FINISH_CONDITIONS, default='FINISHED') # type: ignore

    @classmethod
    def poll(cls, context):
        return context.object is not None and hb_utils.get_cabinet_bp(context.object) is not None

    def targets(self, context):
        """(cabinet, side) pairs: the selected carcass parts, or the named
        side of every selected cabinet."""
        objs = list(context.selected_objects)
        if context.object is not None and context.object not in objs:
            objs.append(context.object)
        pairs = []
        for obj in objs:
            if self.side == 'PART':
                side = FINISH_ROLE_SIDES.get(obj.get(solver_frameless.PART_ROLE_KEY))
                cabinet = obj.parent
                if side is None or cabinet is None or not cabinet.get('IS_FRAMELESS_CABINET_CAGE'):
                    continue
            else:
                side = self.side
                cabinet = hb_utils.get_cabinet_bp(obj)
                if cabinet is None or not cabinet.get('IS_FRAMELESS_CABINET_CAGE'):
                    continue
            if (cabinet, side) not in pairs:
                pairs.append((cabinet, side))
        return pairs

    def execute(self, context):
        pairs = self.targets(context)
        done = set()
        from .. import exposure
        for cabinet, side in pairs:
            if set_finish_condition(context, cabinet, side, self.condition):
                done.add(cabinet)
                if side in exposure.AUTO_SIDES:
                    exposure.set_manual(cabinet, side)
        for cabinet in done:
            _paint(cabinet)
            hb_utils.run_calc_fix(context, cabinet)
        if not done:
            self.report({'WARNING'}, "Nothing to set here")
            return {'CANCELLED'}
        return {'FINISHED'}


class hb_frameless_OT_auto_finish_condition(bpy.types.Operator):
    """Hand an end set by hand back to automatic: finished while it
    shows, unfinished once it is covered"""
    bl_idname = "hb_frameless.auto_finish_condition"
    bl_label = "Automatic Finished End"
    bl_description = ("Let this end follow what is beside it: finished "
                      "while it shows, unfinished once it is covered")
    bl_options = {'UNDO'}

    side: bpy.props.EnumProperty(
        name="Side",
        items=[('PART', "Selected Parts", "The cabinet sides selected"),
               ('LEFT', "Left", ""), ('RIGHT', "Right", ""),
               ('BACK', "Back", ""), ('LEFT_BACK', "Left Back", ""),
               ('RIGHT_BACK', "Right Back", ""), ('TOP', "Top", ""),
               ('BOTTOM', "Bottom", "")],
        default='PART') # type: ignore

    @classmethod
    def poll(cls, context):
        return context.object is not None and hb_utils.get_cabinet_bp(context.object) is not None

    def execute(self, context):
        from .. import exposure
        objs = list(context.selected_objects)
        if context.object is not None and context.object not in objs:
            objs.append(context.object)
        done = False
        for obj in objs:
            if self.side == 'PART':
                side = FINISH_ROLE_SIDES.get(obj.get(solver_frameless.PART_ROLE_KEY))
                cabinet = obj.parent
            else:
                side = self.side
                cabinet = hb_utils.get_cabinet_bp(obj)
            if (side not in exposure.AUTO_SIDES or cabinet is None
                    or not cabinet.get('IS_FRAMELESS_CABINET_CAGE')):
                continue
            exposure.hand_back(cabinet, side)
            done = True
        if not done:
            self.report({'WARNING'}, "Nothing to set here")
            return {'CANCELLED'}
        for cabinet in exposure.recalc_scene(context.scene, context):
            hb_utils.run_calc_fix(context, cabinet)
        return {'FINISHED'}


class hb_frameless_OT_set_finished_bottom_panel(bpy.types.Operator):
    """Apply a panel of finished stock under the selected upper cabinets"""
    bl_idname = "hb_frameless.set_finished_bottom_panel"
    bl_label = "Finished Bottom Panel"
    bl_description = "Apply a panel of finished stock under the cabinet"
    bl_options = {'UNDO'}

    panel: bpy.props.EnumProperty(
        name="Panel", items=FINISHED_BOTTOM_PANELS, default='1') # type: ignore

    @classmethod
    def poll(cls, context):
        return context.object is not None and hb_utils.get_cabinet_bp(context.object) is not None

    def execute(self, context):
        cabinets = finished_bottom_cabinets(context)
        if not cabinets:
            self.report({'WARNING'}, "Select an upper cabinet")
            return {'CANCELLED'}
        for cabinet in cabinets:
            cabinet[solver_frameless.FINISHED_BOTTOM_KEY] = int(self.panel)
            hb_utils.run_calc_fix(context, cabinet)
            # Covered by the panel, the bottom itself goes unfinished.
            cover_bottom(cabinet)
        return {'FINISHED'}


def light_valance_on(context):
    """Every selected upper has a light valance."""
    cabinets = light_valance_cabinets(context)
    return bool(cabinets) and all(
        bool(c.get(solver_frameless.LV_KEY, False)) for c in cabinets)


class hb_frameless_OT_toggle_light_valance(bpy.types.Operator):
    """Add or remove a 3/4 in light valance under the front of the
    selected upper cabinets"""
    bl_idname = "hb_frameless.toggle_light_valance"
    bl_label = "Light Valance"
    bl_description = ("Add or remove a 3/4 in light valance under the front "
                      "of the cabinet. The box gets 3/4 in shorter and the "
                      "doors come down over it")
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.object is not None and hb_utils.get_cabinet_bp(context.object) is not None

    def execute(self, context):
        cabinets = light_valance_cabinets(context)
        if not cabinets:
            self.report({'WARNING'}, "Select an upper cabinet")
            return {'CANCELLED'}
        on = not light_valance_on(context)
        for cabinet in cabinets:
            cabinet[solver_frameless.LV_KEY] = on
            hb_utils.run_calc_fix(context, cabinet)
            _paint(cabinet)
        return {'FINISHED'}


classes = (
    hb_frameless_OT_toggle_light_valance,
    hb_frameless_OT_update_finished_end,
    hb_frameless_OT_applied_panel_prompts,
    hb_frameless_OT_set_finish_condition,
    hb_frameless_OT_set_finished_bottom_panel,
    hb_frameless_OT_auto_finish_condition,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
