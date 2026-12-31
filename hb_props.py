import bpy
import os
from bpy.types import (
        Operator,
        Panel,
        PropertyGroup,
        UIList,
        AddonPreferences,
        )
from bpy.props import (
        BoolProperty,
        FloatProperty,
        FloatVectorProperty,
        IntProperty,
        PointerProperty,
        StringProperty,
        CollectionProperty,
        EnumProperty,
        )
from . import hb_utils, hb_types
from .units import inch
from .hb_types import Variable
from . import hb_project

def update_main_tab(self,context):
    # TODO: Load the correct library based on the main_tab
    print("update_main_tab")


def update_product_tab(self,context):
    """Switching library changes what the whole viewport offers -- the
    selection-mode row, the library browser -- so every 3D view is asked
    to redraw rather than waiting for the next mouse move."""
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def update_show_appliance_models(self, context):
    """Show or hide the 3D model on every appliance in the scene. The
    cages stay either way; this is a way of looking at the room."""
    from .product_libraries.common import appliance_geo
    appliance_geo.apply_visibility(context.scene)
    update_product_tab(self, context)
    _remember_show_appliance_models(self.show_appliance_models)


def _remember_show_appliance_models(show):
    """The switch is also the user's standing choice: new drawings start
    with it as last set. Saved on a timer -- saving preferences from
    inside a property update is not allowed."""
    try:
        prefs = bpy.context.preferences.addons[__package__].preferences
    except (KeyError, AttributeError):
        return
    if prefs.show_appliance_models == show:
        return
    prefs.show_appliance_models = show

    def _save():
        try:
            bpy.ops.wm.save_userpref()
        except Exception as e:
            print(f"Home Builder: could not save preferences: {e}")
        return None
    bpy.app.timers.register(_save, first_interval=0.0)


def update_line_thickness(self, context):
    """Update all curve line thicknesses in the scene."""
    for obj in context.scene.objects:
        if obj.type == 'CURVE':
            # Skip dimensions (they have their own thickness via geometry nodes)
            if obj.get('IS_2D_ANNOTATION'):
                continue
            # Update detail lines, polylines, circles, rectangles
            if obj.get('IS_DETAIL_LINE') or obj.get('IS_DETAIL_POLYLINE') or obj.get('IS_DETAIL_CIRCLE'):
                obj.data.bevel_depth = self.annotation_line_thickness


def update_line_color(self, context):
    """Update all annotation line colors in the scene."""
    color = tuple(self.annotation_line_color) + (1.0,)  # Add alpha
    for obj in context.scene.objects:
        if obj.type == 'CURVE':
            if obj.get('IS_DETAIL_LINE') or obj.get('IS_DETAIL_POLYLINE') or obj.get('IS_DETAIL_CIRCLE'):
                obj.color = color
                # Update material if exists
                if obj.data.materials:
                    mat = obj.data.materials[0]
                    if mat and mat.use_nodes:
                        bsdf = mat.node_tree.nodes.get("Principled BSDF")
                        if bsdf:
                            bsdf.inputs["Base Color"].default_value = color


def update_text_size(self, context):
    """Update all text annotation sizes in the scene."""
    for obj in context.scene.objects:
        if obj.type == 'FONT' and obj.get('IS_DETAIL_TEXT'):
            obj.data.size = self.annotation_text_size


def update_text_color(self, context):
    """Update all text annotation colors in the scene."""
    color = tuple(self.annotation_text_color) + (1.0,)  # Add alpha
    for obj in context.scene.objects:
        if obj.type == 'FONT' and obj.get('IS_DETAIL_TEXT'):
            obj.color = color
            if obj.data.materials:
                mat = obj.data.materials[0]
                if mat and mat.use_nodes:
                    bsdf = mat.node_tree.nodes.get("Principled BSDF")
                    if bsdf:
                        bsdf.inputs["Base Color"].default_value = color


def update_ceiling_height(self, context):
    """Update cabinet heights when ceiling height changes."""

    # Check if frameless props exist on the current scene
    if not hasattr(context.scene, 'hb_frameless'):
        return
    
    frameless_props = context.scene.hb_frameless
    
    # Recalculate tall and upper cabinet heights based on new ceiling height
    # Heights typed in by hand stay put when the ceiling moves.
    if not getattr(frameless_props, 'override_tall_upper_heights', False):
        frameless_props.tall_cabinet_height = self.ceiling_height - frameless_props.default_top_cabinet_clearance
        frameless_props.upper_cabinet_height = self.ceiling_height - frameless_props.default_top_cabinet_clearance - frameless_props.default_wall_cabinet_location

    # Mirror for face_frame's parallel scene props. Each library owns
    # its own clearance + wall_location, so the formulas are applied
    # against face_frame's values, not frameless's.
    if hasattr(context.scene, 'hb_face_frame'):
        ff_props = context.scene.hb_face_frame
        ff_props.tall_cabinet_height = (self.ceiling_height
                                        - ff_props.default_top_cabinet_clearance)
        ff_props.upper_cabinet_height = (self.ceiling_height
                                         - ff_props.default_top_cabinet_clearance
                                         - ff_props.default_wall_cabinet_location)


def update_dimension_text_size(self, context):
    """Update all dimension text sizes in the scene."""
    for obj in context.scene.objects:
        if obj.get('IS_DIMENSION'):
            dim = hb_types.GeoNodeDimension(obj)
            dim.set_input("Text Size", self.annotation_dimension_text_size)


def update_dimension_tick_length(self, context):
    """Update all dimension arrow sizes in the scene."""
    for obj in context.scene.objects:
        if obj.get('IS_DIMENSION'):
            dim = hb_types.GeoNodeDimension(obj)
            dim.set_input("Tick Length", self.annotation_dimension_tick_length)


def update_dimension_line_thickness(self, context):
    """Update all dimension line and tick thicknesses in the scene."""
    for obj in context.scene.objects:
        if obj.get('IS_DIMENSION'):
            dim = hb_types.GeoNodeDimension(obj)
            dim.set_input("Line Thickness", self.annotation_dimension_line_thickness)
            dim.set_input("Tick Thickness", self.annotation_dimension_tick_thickness)


def update_font(self, context):
    """Update all text annotations to use the selected font."""
    if not self.annotation_font:
        return
    for obj in context.scene.objects:
        if obj.type == 'FONT' and obj.get('IS_DETAIL_TEXT'):
            obj.data.font = self.annotation_font

def update_annotation_paper_size(self, context):
    """Recalculate world annotation sizes when paper-space sizes change."""
    scene = context.scene
    if not scene.get('IS_LAYOUT_VIEW'):
        return
    if not self.annotation_auto_scale:
        return
    from .operators.layouts import recalculate_annotation_sizes_for_scene
    recalculate_annotation_sizes_for_scene(scene)


def update_auto_scale(self, context):
    """When auto-scale is toggled on, recalculate all annotation sizes."""
    if self.annotation_auto_scale:
        from .operators.layouts import recalculate_annotation_sizes_for_scene
        recalculate_annotation_sizes_for_scene(context.scene)


def update_show_entry_door_and_window_cages(self, context):
    # Cages are never drawn in front: an in-front object wins every
    # viewport click, so a shelf or cabinet in front of a window could
    # not be picked. The translucent cage still shows in its opening.
    for obj in context.scene.objects:
        if obj.get('IS_ENTRY_DOOR_BP') or obj.get('IS_WINDOW_BP'):
            obj.display_type = 'TEXTURED' if self.show_entry_door_and_window_cages else 'WIRE'
            obj.show_in_front = False


def update_show_door_swings(self, context):
    """Hide or show every door swing annotation in the room. Per view
    layer (hide_set), not hide_viewport, so a plan drawing built from
    this room keeps its swings."""
    hide = not self.show_door_swings
    for obj in context.scene.objects:
        hb = getattr(obj, 'home_builder', None)
        # The plan symbol a bi-fold / sliding / pocket / barn door is
        # drawn with in place of the arc goes with the swings.
        if not obj.get('IS_DOOR_TYPE_SYMBOL') and (
                hb is None
                or not (hb.mod_name or '').startswith('GeoNodeDoorSwing')):
            continue
        try:
            obj.hide_set(hide)
        except RuntimeError:
            pass  # not in the active view layer


def _entry_door_style_items(self, context):
    from .product_libraries.common import door_window_geo
    return door_window_geo.style_enum_items(
        door_window_geo.DOOR_CATEGORY, include_none=True)


def _window_style_items(self, context):
    from .product_libraries.common import door_window_geo
    return door_window_geo.style_enum_items(
        door_window_geo.WINDOW_CATEGORY, include_none=True)


def update_molding_package(self, context):
    """Re-apply the room's molding packages whenever a package dropdown
    (or the recessed-kick toggle) changes - the dropdown IS the UI."""
    from .molding import ops as molding_ops
    molding_ops.on_package_changed(self, context)


def update_molding_base_size_override(self, context):
    """The first time Override Size goes on, seed Height / Thickness
    from the current base profile so the fields open at its real size."""
    if (self.molding_base_size_override
            and self.get('molding_base_height') is None
            and self.get('molding_base_thickness') is None):
        from .molding import ops as molding_ops
        size = molding_ops.base_profile_size(self)
        if size is not None:
            # ID-property writes skip the update callbacks, so the
            # room rebuilds once below instead of once per field.
            self['molding_base_thickness'] = size[0]
            self['molding_base_height'] = size[1]
    update_molding_package(self, context)


def _molding_crown_items(self, context):
    from .molding import packages
    return packages.enum_items('CROWN')


def _molding_base_items(self, context):
    from .molding import packages
    return packages.enum_items('BASE')


def _molding_light_rail_items(self, context):
    from .molding import packages
    return packages.enum_items('LIGHT_RAIL')


def _molding_crown_profile_items(self, context):
    from .molding import packages
    return packages.profile_enum_items('Crown Molding')


def _molding_spacer_profile_items(self, context):
    from .molding import packages
    return packages.profile_enum_items(
        'Spacer', packages.held_number(self, 'molding_spacer_profile'))


def _molding_cap_profile_items(self, context):
    from .molding import packages
    return packages.profile_enum_items('Furniture Caps')


def _molding_base_profile_items(self, context):
    from .molding import packages
    return packages.profile_enum_items(
        'Base Molding', packages.held_number(self, 'molding_base_profile'))


def _molding_light_rail_profile_items(self, context):
    from .molding import packages
    return packages.profile_enum_items('Light Rail')


def update_base_board(self, context):
    """The room's baseboard changed: redraw it on the walls where it is
    drawn, and re-solve what stands against it (closets notch their
    partitions and hold their bottom shelf off it)."""
    scene = self.id_data
    try:
        from .operators import wall_baseboard
        wall_baseboard.refresh(scene)
    except Exception:
        pass
    try:
        from .product_libraries.closets import types_closets
    except Exception:
        return
    for obj in list(scene.objects):
        if obj.get(types_closets.TAG_STARTER_CAGE):
            types_closets.recalculate_closet_starter(obj)


# The door and window tools read their size, type and style when they
# start: changed on the TOOL page while one is placing, it starts again
# with them
_PLACING_TOOLS = ("home_builder_doors_windows.place_door",
                  "home_builder_doors_windows.place_double_door",
                  "home_builder_doors_windows.place_open_door",
                  "home_builder_doors_windows.place_window")


def _placing_changed(context):
    from .operators import tool_session
    if tool_session.active_tool() in _PLACING_TOOLS:
        tool_session.restart(context)


def update_wall_material(self, context):
    """Update all wall material inputs when wall material changes."""
    mat = self.wall_material
    if not mat:
        return
    material_inputs = [
        'Top Surface', 'Bottom Surface',
        'Inside Face', 'Outside Face',
        'Left Edge', 'Right Edge',
    ]
    for obj in context.scene.objects:
        if obj.get('IS_WALL_BP'):
            wall = hb_types.GeoNodeWall(obj)
            for input_name in material_inputs:
                wall.set_input(input_name, mat)

class Calculator_Prompt(PropertyGroup):
    distance_value: FloatProperty(name="Distance Value",subtype='DISTANCE',precision=5)# type: ignore
    equal: BoolProperty(name="Equal",default=True)# type: ignore
    include: BoolProperty(name="Include In Calculation",default=True)# type: ignore

    def draw(self,layout):
        row = layout.row()
        row.active = False if self.equal else True
        row.prop(self,'distance_value',text=self.name)
        row.prop(self,'equal',text="")

    def get_var(self,calculator_name,name):
        prompt_path = 'home_builder.calculators["' + calculator_name + '"].prompts["' + self.name + '"]'
        return Variable(self.id_data, prompt_path + '.distance_value',name)    

    def get_value(self):
        return self.distance_value

    def set_value(self,value):
        self.distance_value = value


class Calculator(PropertyGroup):
    prompts: CollectionProperty(name="Prompts",type=Calculator_Prompt)# type: ignore
    distance_obj: PointerProperty(name="Distance Obj",type=bpy.types.Object)# type: ignore

    def set_total_distance(self,expression="",variables=[],value=0):
        data_path = 'home_builder.calculator_distance'
        driver = self.distance_obj.driver_add(data_path)
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def draw(self,layout):
        col = layout.column(align=True)
        box = col.box()
        row = box.row()
        row.label(text=self.name)
        props = row.operator('pc_prompts.add_calculator_prompt',text="",icon='ADD')
        props.calculator_name = self.name
        props.obj_name = self.id_data.name
        props = row.operator('pc_prompts.edit_calculator',text="",icon='OUTLINER_DATA_GP_LAYER')
        props.calculator_name = self.name
        props.obj_name = self.id_data.name
        
        box.prop(self.distance_obj.home_builder,'calculator_distance')
        box = col.box()
        for prompt in self.prompts:
            prompt.draw(box)
        box = col.box()
        row = box.row()
        row.scale_y = 1.3
        props = row.operator('pc_prompts.run_calculator')
        props.calculator_name = self.name
        props.obj_name = self.id_data.name        

    def add_calculator_prompt(self,name):
        prompt = self.prompts.add()
        prompt.name = name
        return prompt

    def get_calculator_prompt(self,name):
        if name in self.prompts:
            return self.prompts[name]

    def remove_calculator_prompt(self,name):
        pass

    def calculate(self):
        if not self.distance_obj:
            return
        self.distance_obj.hide_viewport = False
        bpy.context.view_layer.update()
        non_equal_prompts_total_value = 0
        equal_prompt_qty = 0
        calc_prompts = []
        for prompt in self.prompts:
            if prompt.equal:
                if prompt.include:
                    equal_prompt_qty += 1
                calc_prompts.append(prompt)
            else:
                if prompt.include:
                    non_equal_prompts_total_value += prompt.distance_value

        if equal_prompt_qty > 0:
            prompt_value = (self.distance_obj.home_builder.calculator_distance - non_equal_prompts_total_value) / equal_prompt_qty

            for prompt in calc_prompts:
                if prompt.include:
                    prompt.distance_value = prompt_value
                else:
                    prompt.distance_value = 0

            self.id_data.location = self.id_data.location 


class Home_Builder_Object_Props(PropertyGroup):
   
    mod_name: StringProperty(name="Mod Name", default="")

    connected_object: PointerProperty(name="Connected Object",
                                      type=bpy.types.Object,
                                      description="This is the used to store objects that are connected together.")# type: ignore  

    calculators: CollectionProperty(type=Calculator, name="Calculators")# type: ignore
    calculator_distance: FloatProperty(name="Calculator Distance",subtype='DISTANCE')# type: ignore
    calculator_index: IntProperty(name="Calculator Index")# type: ignore

    def add_property(self,name,type,value,combobox_items=[]):
        obj = self.id_data
        if type == 'CHECKBOX':
            obj[name] = value
            obj.id_properties_ensure()
            pm = obj.id_properties_ui(name)
            pm.update(description='HOME_BUILDER_PROP')

        if type == 'DISTANCE':
            obj[name] = value
            obj.id_properties_ensure()
            pm = obj.id_properties_ui(name)
            pm.update(subtype='DISTANCE',description='HOME_BUILDER_PROP')

        if type == 'ANGLE':
            obj[name] = value
            obj.id_properties_ensure()
            pm = obj.id_properties_ui(name)
            pm.update(subtype='ANGLE',description='HOME_BUILDER_PROP')

        if type == 'PERCENTAGE':
            obj[name] = value
            obj.id_properties_ensure()
            pm = obj.id_properties_ui(name)
            pm.update(subtype='PERCENTAGE',min=0,max=100,description='HOME_BUILDER_PROP')

        if type == 'QUANTITY':
            obj[name] = value
            obj.id_properties_ensure()
            pm = obj.id_properties_ui(name)
            pm.update(min=0,description='HOME_BUILDER_PROP')

        if type == 'COMBOBOX':
            obj[name] = value
            cb_list = []
            for item in combobox_items:
                tup_item = (item,item,item)
                cb_list.append(tup_item)
            pm = obj.id_properties_ui(name)
            pm.update(description='HOME_BUILDER_PROP',items=cb_list)    

    def add_calculator(self,calculator_name,calculator_object):
        calculator = self.calculators.add()
        calculator.distance_obj = calculator_object
        calculator.name = calculator_name
        return calculator

    def driver_prop(self, prop_name, expression, variables=[]):
        """Add driver to Blender Property
        
        Args:
            prop_name: Name of the property
            expression: Expression to set
            variables: Variables to use in the expression
            
        """

        driver = self.id_data.driver_add(f'["{prop_name}"]')
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def add_driver(self,property_name,index,expression,variables):
        if index == -1:
            driver = self.id_data.driver_add(property_name)
        else:
            driver = self.id_data.driver_add(property_name,index)
        hb_utils.add_driver_variables(driver,variables)
        driver.driver.expression = expression

    def var_prop(self, prop_name, name):
        """Get a variable from a property"""
        return Variable(self.id_data,'["' + prop_name + '"]',name)

    @classmethod
    def register(cls):
        bpy.types.Object.home_builder = PointerProperty(
            name="PyCab Props",
            description="PyCab Props",
            type=cls,
        )
        
    @classmethod
    def unregister(cls):
        if hasattr(bpy.types.Object, 'home_builder'):
            del bpy.types.Object.home_builder



def get_molding_categories(self, context):
    """Get molding categories for enum dropdown across all library paths."""
    from .product_libraries.frameless.operators import ops_crown
    return ops_crown.get_molding_categories()


def get_molding_items(self, context):
    """Get molding items in the selected category for enum dropdown."""
    category = self.molding_category if hasattr(self, 'molding_category') else ''
    if not category or category == 'NONE':
        return [('NONE', "Select Category First", "")]

    from .product_libraries.frameless.operators import ops_crown
    items_data = ops_crown.get_molding_items(category)
    items = [(item['name'], item['name'], item['name']) for item in items_data]

    return items if items else [('NONE', "No Moldings", "")]



class Home_Builder_Scene_Props(PropertyGroup):
    main_tab: EnumProperty(name="Library Tabs",
                          items=[('ROOM',"Room","Show the Room Library"),
                                 ('PRODUCTS',"Product","Show the Products Library")],
                          default='ROOM',
                          update=update_main_tab)# type: ignore 

    product_tab: EnumProperty(name="Product Tab",
                          items=[('FRAMELESS',"Frameless","Show the Frameless Library"),
                                 ('FACE FRAME',"Custom Wood Products - Face Frame","Show the Custom Wood Products - Face Frame Library"),
                                 ('CLOSET',"Pulito - Closet","Show the Pulito - Closet Library")],
                          default='FRAMELESS',
                          update=update_product_tab)# type: ignore

    show_appliance_models: BoolProperty(
        name="Show Model",
        description=("Show the 3D model on the appliances that have one, "
                     "or only their cages"),
        default=True,
        update=update_show_appliance_models)  # type: ignore

    room_name: StringProperty(name="Room Name", default="")
    room_type: StringProperty(name="Room Type", default="")
    sort_order: IntProperty(name="Sort Order", default=0, description="Order for sorting scenes") # type: ignore

    wall_type: EnumProperty(name="Wall Type",
                          items=[('Exterior',"Exterior","Exterior Wall"),
                                 ('Interior',"Interior","Interior Wall"),
                                 ('Half',"Half","Half Wall"),
                                 ('Fake',"Fake","Fake Wall"),
                                 ('Railing',"Railing","Balcony or landing railing. Unlike a half wall it closes a room, so a deck becomes a room"),
                                 ('Divider',"Room Divider","An invisible line that splits an open space into rooms, such as a kitchen open to a living room. Nothing is built; it only closes rooms"),
                                 ('Porch',"Porch Edge","The open side of a porch. Draw it from the house round the porch's outer edge: it closes the porch into a room with a floor a step down, a ceiling, and posts and a beam along the edge")],
                          default='Exterior')# type: ignore  

    ceiling_height: FloatProperty(name="Ceiling Height", default=inch(96),subtype='DISTANCE',precision=5,update=update_ceiling_height)
    half_wall_height: FloatProperty(name="Half Wall Height", default=inch(42),subtype='DISTANCE',precision=5)
    fake_wall_height: FloatProperty(name="Fake Wall Height", default=inch(34),subtype='DISTANCE',precision=5)
    railing_height: FloatProperty(name="Railing Height", default=inch(42),subtype='DISTANCE',precision=5)# type: ignore
    railing_thickness: FloatProperty(name="Railing Thickness", default=inch(2),subtype='DISTANCE',precision=5)# type: ignore
    wall_thickness: FloatProperty(name="Wall Thickness", default=inch(4.5),subtype='DISTANCE',precision=5)
    exterior_wall_thickness: FloatProperty(name="Exterior Wall Thickness", default=inch(6),subtype='DISTANCE',precision=5)# type: ignore
    interior_wall_thickness: FloatProperty(name="Interior Wall Thickness", default=inch(4.5),subtype='DISTANCE',precision=5)# type: ignore

    continuous_wall_drawing: BoolProperty(
        name="Continuous Drawing",
        description="Keep the Draw Walls tool running after a run of walls "
                    "ends. Right-click or Escape once finishes the run and "
                    "starts a new one somewhere else, twice leaves the tool",
        default=False)  # type: ignore

    face_walls_to_room: BoolProperty(
        name="Face Walls to Room",
        description="When a run of walls is finished, turn it to face the "
                    "room it goes round, whichever way it was drawn. Turn "
                    "off to draw walls that face out, such as a chase "
                    "with cabinets round it",
        default=True)  # type: ignore

    door_single_width: FloatProperty(name="Door Single Width", default=inch(36),subtype='DISTANCE',precision=5,
                                     update=lambda self, context: _placing_changed(context))  # type: ignore
    door_double_width: FloatProperty(name="Door Double Width", default=inch(72),subtype='DISTANCE',precision=5,
                                     update=lambda self, context: _placing_changed(context))  # type: ignore
    door_height: FloatProperty(name="Door Height", default=inch(84),subtype='DISTANCE',precision=5,
                               update=lambda self, context: _placing_changed(context))  # type: ignore
    window_width: FloatProperty(name="Window Width", default=inch(34),subtype='DISTANCE',precision=5,
                                update=lambda self, context: _placing_changed(context))  # type: ignore
    window_height: FloatProperty(name="Window Height", default=inch(34),subtype='DISTANCE',precision=5,
                                 update=lambda self, context: _placing_changed(context))  # type: ignore
    window_height_from_floor: FloatProperty(name="Window Height From Floor", default=inch(36),subtype='DISTANCE',precision=5,
                                            update=lambda self, context: _placing_changed(context))  # type: ignore

    continuous_door_window_drawing: BoolProperty(
        name="Continuous Drawing",
        description="Keep placing doors and windows after each one is "
                    "dropped, until you right-click or press Escape",
        default=False)  # type: ignore

    entry_door_style: EnumProperty(
        name="Entry Door Style",
        description="3D style applied to newly placed entry doors",
        items=_entry_door_style_items,
        update=lambda self, context: _placing_changed(context))  # type: ignore
    entry_door_type: EnumProperty(
        name="Entry Door Type",
        description="How newly placed entry doors open (with a preset "
                    "set above)",
        items=[('SWING', "Swing", ""), ('BIFOLD', "Bi-Fold", ""),
               ('SLIDING', "Sliding", ""), ('POCKET', "Pocket", ""),
               ('BARN', "Barn", ""), ('OVERHEAD', "Overhead", "")],
        default='SWING', update=lambda self, context: _placing_changed(context))  # type: ignore
    window_style: EnumProperty(
        name="Window Style",
        description="3D style applied to newly placed windows",
        items=_window_style_items,
        update=lambda self, context: _placing_changed(context))  # type: ignore

    wall_material: PointerProperty(name="Wall Material", type=bpy.types.Material, update=update_wall_material)# type: ignore

    # The room's existing baseboard. Products standing against a wall
    # clear it (see operators/wall_baseboard.py).
    base_board: EnumProperty(
        name="Base Board",
        description="The room's existing baseboard and what happens to "
                    "it at install",
        items=[('NONE', "None", "No baseboard"),
               ('REMOVED_BY_OTHER', "Removed by Other",
                "Someone else takes the baseboard off before install"),
               ('REMOVE_AT_INSTALL', "Remove at Install",
                "The installers take the baseboard off"),
               ('SINGLE_NOTCH', "Single Notch",
                "Built around a single baseboard"),
               ('DOUBLE_NOTCH', "Double Notch",
                "Built around a baseboard and a quarter round in "
                "front of it")],
        default='NONE', update=update_base_board)  # type: ignore
    base_board_height_1: FloatProperty(
        name="Base Height", description="Height of the baseboard",
        min=0.0, unit='LENGTH', precision=4,
        update=update_base_board)  # type: ignore
    base_board_width_1: FloatProperty(
        name="Base Width",
        description="How far the baseboard stands off the wall",
        min=0.0, unit='LENGTH', precision=4,
        update=update_base_board)  # type: ignore
    base_board_height_2: FloatProperty(
        name="Quarter Round Height",
        description="Height of the quarter round in front of the "
                    "baseboard",
        min=0.0, unit='LENGTH', precision=4,
        update=update_base_board)  # type: ignore
    base_board_width_2: FloatProperty(
        name="Quarter Round Width",
        description="How far the quarter round stands off the baseboard",
        min=0.0, unit='LENGTH', precision=4,
        update=update_base_board)  # type: ignore
    base_board_route_clearance: FloatProperty(
        name="Baseboard Clearance",
        description="Room left around the baseboard by the notches and "
                    "the bottom shelf held off it",
        default=0.003175, min=0.0, unit='LENGTH', precision=4,
        update=update_base_board)  # type: ignore

    show_entry_doors_and_windows: BoolProperty(name="Show Entry Doors and Windows", default=False)
    show_obstacles: BoolProperty(name="Show Obstacles", default=False)
    show_decorations: BoolProperty(name="Show Decorations", default=False)
    show_materials: BoolProperty(name="Show Materials", default=False)
    show_room_settings: BoolProperty(name="Show Room Settings", default=False)
    show_link_objects_from_rooms: BoolProperty(name="Show Link Objects From Rooms", default=False)

    show_entry_door_and_window_cages: BoolProperty(name="Show Entry Door and Window Cages", default=True,update=update_show_entry_door_and_window_cages)
    show_door_swings: BoolProperty(
        name="Show Door Swings",
        description="Show the swing arc annotation on entry doors in this "
                    "room. Off hides them in the viewport only; plan "
                    "drawings keep them",
        default=True,
        update=update_show_door_swings)  # type: ignore

    # ---- Room molding packages ----
    # Per-room dropdowns; picking one applies the package to the whole
    # room immediately (see molding/ops.apply_scene_packages).
    molding_crown_package: EnumProperty(
        name="Crown Molding",
        description="Crown molding package applied across this room's upper and tall cabinets",
        items=_molding_crown_items,
        update=update_molding_package,
    )  # type: ignore
    molding_base_package: EnumProperty(
        name="Base Molding",
        description="Base molding package applied across this room's base and tall cabinets",
        items=_molding_base_items,
        update=update_molding_package,
    )  # type: ignore
    molding_light_rail_package: EnumProperty(
        name="Light Rail",
        description="Light-rail package applied under this room's upper cabinets",
        items=_molding_light_rail_items,
        update=update_molding_package,
    )  # type: ignore
    molding_base_include_recessed: BoolProperty(
        name="Include Recessed Toe Kicks",
        description="Run base molding across recessed (notched) toe kicks at each cabinet's setback face; otherwise the molding returns into the finished kick",
        default=False,
        update=update_molding_package,
    )  # type: ignore
    molding_crown_reveal: FloatProperty(
        name="Crown Reveal",
        description="Exposed face-frame band between the top of the doors and the crown molding - the crown mounts this distance above the door top",
        default=inch(0.625), min=0.0,
        unit='LENGTH', precision=4,
        update=update_molding_package,
    )  # type: ignore
    molding_spacer_height: FloatProperty(
        name="Spacer Height",
        description="Height of the flat-stock spacer in crown packages that use one - the profile is sized to this and the crown rides on top (ignored when Molding to Ceiling is on)",
        default=inch(3.5), min=inch(0.25),
        unit='LENGTH', precision=4,
        update=update_molding_package,
    )  # type: ignore
    molding_crown_to_ceiling: BoolProperty(
        name="Molding to Ceiling",
        description="Run the crown stack to the ceiling: the crown molding tops out at the ceiling line and the spacer stretches to fill down to the reveal",
        default=False,
        update=update_molding_package,
    )  # type: ignore
    molding_crown_furniture_cap: BoolProperty(
        name="Furniture Cap",
        description="Cap the cabinet tops with a furniture cap - independent of the crown package below it",
        default=False,
        update=update_molding_package,
    )  # type: ignore
    molding_cap_offset: FloatProperty(
        name="Cap Height Offset",
        description="Adjust the furniture cap from its default position sitting on top of the tallest molding (negative lowers it)",
        default=0.0,
        soft_min=-inch(6.0), soft_max=inch(6.0),
        unit='LENGTH', precision=4,
        update=update_molding_package,
    )  # type: ignore
    molding_cap_overhang: FloatProperty(
        name="Cap Overhang",
        description="Push the furniture cap forward to increase how far it overhangs the cabinet face (negative pulls it back)",
        default=0.0,
        soft_min=-inch(2.0), soft_max=inch(6.0),
        unit='LENGTH', precision=4,
        update=update_molding_package,
    )  # type: ignore
    molding_crown_profile: EnumProperty(
        name="Crown Profile",
        description="Crown profile from the installed molding pack (Default uses the package's standard profile)",
        items=_molding_crown_profile_items,
        update=update_molding_package,
    )  # type: ignore
    molding_spacer_profile: EnumProperty(
        name="Spacer Profile",
        description="Spacer profile from the installed molding pack (Default uses the package's standard profile)",
        items=_molding_spacer_profile_items,
        update=update_molding_package,
    )  # type: ignore
    molding_cap_profile: EnumProperty(
        name="Furniture Cap Profile",
        description="Furniture cap profile from the installed molding pack (Default uses the package's standard profile)",
        items=_molding_cap_profile_items,
        update=update_molding_package,
    )  # type: ignore
    molding_base_profile: EnumProperty(
        name="Base Molding Profile",
        description="Base molding profile from the installed molding pack (Default uses the package's standard profile)",
        items=_molding_base_profile_items,
        update=update_molding_package,
    )  # type: ignore
    molding_base_size_override: BoolProperty(
        name="Override Size",
        description="Set the base molding's height and thickness instead of using the profile's own size. The flat faces stretch while the shaped edge keeps its size",
        default=False,
        update=update_molding_base_size_override,
    )  # type: ignore
    molding_base_height: FloatProperty(
        name="Base Molding Height",
        description="Overall height of the base molding when Override Size is on",
        default=inch(3.0), min=inch(0.5),
        unit='LENGTH', precision=4,
        update=update_molding_package,
    )  # type: ignore
    molding_base_thickness: FloatProperty(
        name="Base Molding Thickness",
        description="Thickness of the base molding off the toe kick face when Override Size is on",
        default=inch(0.625), min=inch(0.125),
        unit='LENGTH', precision=4,
        update=update_molding_package,
    )  # type: ignore
    molding_base_shoe: BoolProperty(
        name="Base Shoe",
        description="Apply a base shoe along the toe kicks - against the front of the base molding when one is selected, directly at the kick face otherwise",
        default=False,
        update=update_molding_package,
    )  # type: ignore
    molding_light_rail_profile: EnumProperty(
        name="Light Rail Profile",
        description="Light-rail profile from the installed molding pack (Default uses the package's standard profile)",
        items=_molding_light_rail_profile_items,
        update=update_molding_package,
    )  # type: ignore
    molding_light_rail_height: FloatProperty(
        name="Light Rail Height",
        description="Bottom rail height for this room's hanging upper cabinets, making the bottom rail a light rail. Zero leaves each cabinet's own bottom rail",
        default=0.0, min=0.0,
        unit='LENGTH', precision=4,
        update=update_molding_package,
    )  # type: ignore
    molding_light_rail_doors_cover: BoolProperty(
        name="Doors to Cover",
        description="Drop the bottom doors of those uppers to cover the light rail, keeping the same bottom reveal as an upper without one",
        default=False,
        update=update_molding_package,
    )  # type: ignore

    # Molding library selection
    molding_category: EnumProperty(
        name="Molding Category",
        description="Select molding category",
        items=get_molding_categories
    )# type: ignore
    
    molding_selection: EnumProperty(
        name="Molding",
        description="Select molding profile",
        items=get_molding_items
    )# type: ignore


    # ==========================================================================
    # ANNOTATION PROPERTIES
    # ==========================================================================
    
    # Line properties
    annotation_line_thickness: FloatProperty(
        name="Line Thickness",
        description="Thickness of annotation lines",
        default=inch(.05),
        min=0.0005,
        max=0.1,
        precision=4,
        unit='LENGTH',
        update=update_line_thickness
    )# type: ignore
    
    annotation_line_color: FloatVectorProperty(
        name="Line Color",
        description="Color for annotation lines",
        subtype='COLOR',
        default=(0.0, 0.0, 0.0),
        min=0.0,
        max=1.0,
        update=update_line_color
    )# type: ignore
    
    # Text properties
    annotation_font: PointerProperty(
        name="Font",
        description="Font for text annotations",
        type=bpy.types.VectorFont,
        update=update_font
    )# type: ignore
    
    annotation_text_size: FloatProperty(
        name="Text Size",
        description="Size of text annotations",
        default=0.05,
        min=0.001,
        max=2.0,
        precision=4,
        unit='LENGTH',
        update=update_text_size
    )# type: ignore
    
    annotation_text_color: FloatVectorProperty(
        name="Text Color",
        description="Color for text annotations",
        subtype='COLOR',
        default=(0.0, 0.0, 0.0),
        min=0.0,
        max=1.0,
        update=update_text_color
    )# type: ignore
    
    # Dimension properties
    annotation_dimension_text_size: FloatProperty(
        name="Dimension Text Size",
        description="Size of dimension text",
        default=inch(2),
        min=0.001,
        max=2.0,
        precision=4,
        unit='LENGTH',
        update=update_dimension_text_size
    )# type: ignore
    
    annotation_dimension_tick_length: FloatProperty(
        name="Tick Length",
        description="Size of dimension ticks",
        default=inch(1),
        min=0.001,
        max=1.0,
        precision=4,
        unit='LENGTH',
        update=update_dimension_tick_length
    )# type: ignore
    
    annotation_dimension_line_thickness: FloatProperty(
        name="Dimension Line Thickness",
        description="Thickness of dimension lines",
        default=inch(.05),
        min=0.0001,
        max=0.1,
        precision=4,
        unit='LENGTH',
        update=update_dimension_line_thickness
    )# type: ignore

    annotation_dimension_tick_thickness: FloatProperty(
        name="Dimension Tick Thickness",
        description="Thickness of dimension ticks",
        default=inch(.05),
        min=0.0001,
        max=0.1,
        precision=4,
        unit='LENGTH',
        update=update_dimension_line_thickness
    )# type: ignore

    annotation_dimension_extend_line: FloatProperty(
        name="Extend Line",
        description="Size of dimension extend line",
        default=inch(1),
        min=0.001,
        max=1.0,
        precision=4,
        unit='LENGTH',
        update=update_dimension_tick_length
    )# type: ignore

    # Additional text placement saved by Dimension Options > Set As
    # Default. Applied when the dialog opens on a dimension that has no
    # additional text yet, so a suffix typed there lands where the last
    # saved one did.
    annotation_dimension_additional_text_saved: BoolProperty(
        name="Additional Text Defaults Saved",
        default=False,
    )# type: ignore

    annotation_dimension_additional_text_x: FloatProperty(
        name="Additional Text X Offset",
        default=0.0,
        precision=4,
        unit='LENGTH',
    )# type: ignore

    annotation_dimension_additional_text_y: FloatProperty(
        name="Additional Text Y Offset",
        default=0.0,
        precision=4,
        unit='LENGTH',
    )# type: ignore

    annotation_dimension_additional_text_size: FloatProperty(
        name="Additional Text Size",
        default=inch(2),
        min=0.0,
        precision=4,
        unit='LENGTH',
    )# type: ignore

    # ==========================================================================
    # AUTO-SCALE ANNOTATION PROPERTIES (Paper Space)
    # ==========================================================================

    annotation_auto_scale: BoolProperty(
        name="Auto Scale",
        description="Automatically scale annotation sizes to maintain consistent "
                    "paper appearance when drawing scale changes",
        default=True,
        update=update_auto_scale
    )# type: ignore

    # Paper-space sizes (in inches on paper)
    annotation_text_paper_height: FloatProperty(
        name="Text Height (Paper)",
        description="Text height on paper in inches",
        default=0.15,
        min=0.01,
        max=1.0,
        precision=4,
        step=1,
        update=update_annotation_paper_size
    )# type: ignore

    annotation_line_paper_thickness: FloatProperty(
        name="Line Thickness (Paper)",
        description="Annotation line thickness on paper in inches",
        default=0.004,
        min=0.001,
        max=0.1,
        precision=4,
        step=1,
        update=update_annotation_paper_size
    )# type: ignore

    annotation_dim_text_paper_height: FloatProperty(
        name="Dim Text Height (Paper)",
        description="Dimension text height on paper in inches",
        default=0.15,  # matched to annotation_text_paper_height
        min=0.01,
        max=1.0,
        precision=4,
        step=1,
        update=update_annotation_paper_size
    )# type: ignore

    annotation_dim_tick_paper_length: FloatProperty(
        name="Dim Tick Length (Paper)",
        description="Dimension tick mark length on paper in inches",
        default=0.04,
        min=0.01,
        max=0.5,
        precision=4,
        step=1,
        update=update_annotation_paper_size
    )# type: ignore

    annotation_dim_line_paper_thickness: FloatProperty(
        name="Dim Line Thickness (Paper)",
        description="Dimension line thickness on paper in inches",
        default=0.004,
        min=0.001,
        max=0.1,
        precision=4,
        step=1,
        update=update_annotation_paper_size
    )# type: ignore

    annotation_dim_tick_paper_thickness: FloatProperty(
        name="Dim Tick Thickness (Paper)",
        description="Dimension tick thickness on paper in inches",
        default=0.002,
        min=0.001,
        max=0.1,
        precision=4,
        step=1,
        update=update_annotation_paper_size
    )# type: ignore

    @classmethod
    def register(cls):
        bpy.types.Scene.home_builder = PointerProperty(
            name="Home Builder Props",
            description="Home Builder Props",
            type=cls,
        )
        
    @classmethod
    def unregister(cls):
        if hasattr(bpy.types.Scene, 'home_builder'):
            del bpy.types.Scene.home_builder

class Home_Builder_Window_Manager_Props(PropertyGroup):

    progress: FloatProperty(name="Progress",default=1.0)# type: ignore  

    def get_user_preferences(self,context):
        preferences = context.preferences
        add_on_prefs = preferences.addons[__package__].preferences
        return add_on_prefs

    @classmethod
    def register(cls):
        bpy.types.WindowManager.home_builder = PointerProperty(
            name="Home Builder Props",
            description="Home Builder Props",
            type=cls,
        )
        
    @classmethod
    def unregister(cls):
        if hasattr(bpy.types.WindowManager, 'home_builder'):
            del bpy.types.WindowManager.home_builder

classes = (
    Calculator_Prompt,
    Calculator,
    Home_Builder_Object_Props,
    Home_Builder_Scene_Props,
    Home_Builder_Window_Manager_Props,
)

_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


# Root tag of each library's products, by the product_tab that browses it.
_LIBRARY_ROOT_TAGS = (('FRAMELESS', 'IS_FRAMELESS_CABINET_CAGE'),
                      ('FACE FRAME', 'IS_FACE_FRAME_CABINET_CAGE'),
                      ('CLOSET', 'IS_CLOSET_STARTER_CAGE'))


def _dominant_library(scene):
    """The product_tab whose products the scene holds most of, or None
    when it holds none."""
    counts = dict.fromkeys((tab for tab, _tag in _LIBRARY_ROOT_TAGS), 0)
    for obj in scene.objects:
        for tab, tag in _LIBRARY_ROOT_TAGS:
            if obj.get(tag):
                counts[tab] += 1
                break
    best = max(counts, key=counts.get)
    return best if counts[best] else None


@bpy.app.handlers.persistent
def _match_library_to_contents(*_args):
    """Open each room on the library it was drawn with.

    A room still on the default library (Frameless) that holds mostly
    another library's products is switched to that library, so the
    browser, selection modes and panels match what is in the room. A
    room set to any other library is the user's choice and is left
    alone."""
    for scene in bpy.data.scenes:
        hb = getattr(scene, 'home_builder', None)
        if hb is None or hb.product_tab != 'FRAMELESS':
            continue
        try:
            want = _dominant_library(scene)
        except Exception:
            continue
        if want and want != hb.product_tab:
            hb.product_tab = want


@bpy.app.handlers.persistent
def _darken_door_type_symbols(*_args):
    """Door type symbols (bi-fold, sliding, pocket, barn) saved before
    they carried a color draw white in plan; give them the swing arc's
    black."""
    for obj in bpy.data.objects:
        if obj.get('IS_DOOR_TYPE_SYMBOL') and tuple(obj.color)[:3] != (0, 0, 0):
            obj.color = (0.0, 0.0, 0.0, 1.0)


@bpy.app.handlers.persistent
def _quiet_cutters(_dummy=None):
    """Wall, floor and ceiling cutters stay out of the rendered viewport
    in projects saved before they did."""
    try:
        from . import cutters
        cutters.keep_all_out_of_renders()
    except Exception:
        pass


_LOAD_HANDLERS = (_match_library_to_contents, _darken_door_type_symbols,
                  _quiet_cutters)


def register():
    _register_classes()
    for handler in _LOAD_HANDLERS:
        if handler not in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.append(handler)


def unregister():
    for handler in _LOAD_HANDLERS:
        if handler in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.remove(handler)
    _unregister_classes()                     