import bpy
from .. import hb_project
from .. import hb_layouts
from .. import hb_details
from . import menus

CATEGORY_NAME = "Home Builder"

def _hide_2d_drawing_panels(context):
    """True when the user has opted to hide HB5's 2D drawing panels.
    """
    try:
        prefs = context.preferences.addons[__package__.rsplit('.', 1)[0]].preferences
    except (KeyError, AttributeError):
        return False
    return bool(getattr(prefs, "hide_2d_drawing_panels", False))

# =============================================================================
# SIDEBAR TAB PIN
# Blender lists sidebar tabs in panel registration order, except that a
# category owning a header-less panel (HIDE_HEADER, poll True) is moved to
# the front. This empty panel exists only to give the tab that pin; it is
# registered on demand from the "Keep Sidebar Tab First" preference rather
# than with the regular panel classes.
# =============================================================================
class HOME_BUILDER_PT_tab_pin(bpy.types.Panel):
    bl_label = "Home Builder Tab"
    bl_idname = "HOME_BUILDER_PT_tab_pin"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 0
    bl_options = {'HIDE_HEADER'}

    def draw(self, context):
        pass


def apply_tab_pin(enabled):
    """Register / unregister the tab-pin panel. Idempotent. Must not be
    called from inside a property update callback or a draw -- defer onto
    bpy.app.timers from there."""
    registered = hasattr(bpy.types, HOME_BUILDER_PT_tab_pin.bl_idname)
    if enabled and not registered:
        bpy.utils.register_class(HOME_BUILDER_PT_tab_pin)
    elif not enabled and registered:
        bpy.utils.unregister_class(
            getattr(bpy.types, HOME_BUILDER_PT_tab_pin.bl_idname))


# =============================================================================
# HOME BUILDER UI PANELS
# All panels in the "Home Builder" category tab
# =============================================================================

# -----------------------------------------------------------------------------
# PANEL 0: INTERFACE
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_interface(bpy.types.Panel):
    """The switches for the viewport controls and the room tool palette,
    and the one-click recommended setup. First in the stack: the
    viewport surfaces replace most of what is below, so the choice of
    whether to use them comes before everything else -- and with them
    on, this panel is the way back."""
    bl_label = "Interface"
    bl_idname = "HOME_BUILDER_PT_interface"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        prefs = context.preferences.addons[__package__.rsplit('.', 1)[0]].preferences
        # One click for the whole setup: viewport settings, maximized
        # view, panels away, the controls below turned on. First, since
        # it is the answer to the warning under it.
        row = layout.row()
        row.scale_y = 1.2
        row.operator("home_builder.set_recommended_settings",
                     text="Recommended Settings", icon='PREFERENCES')

        # Object color type is what the cabinet colors ride on; without
        # it the model reads wrong. The button above sets it.
        if context.space_data.shading.color_type != 'OBJECT':
            box = layout.box()
            row = box.row()
            row.alert = True
            row.label(text="Object Color Type is not enabled!", icon='ERROR')
            box.label(text="Colors will not display correctly.", icon='BLANK1')

        # Two rows, not one: side by side the first label truncates at
        # the sidebar's default width.
        col = layout.column(align=True)
        col.scale_y = 1.2
        col.prop(prefs, "use_viewport_hud", text="Viewport Controls",
                 icon='WINDOW', toggle=True)
        col.prop(prefs, "use_room_palette", text="Room Tool Palette",
                 icon='TOOL_SETTINGS', toggle=True)


# -----------------------------------------------------------------------------
# PANEL 0: SELECTION MODE
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_selection_mode(bpy.types.Panel):
    bl_label = "Selection Mode"
    bl_idname = "HOME_BUILDER_PT_selection_mode"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 0

    @classmethod
    def poll(cls, context):
        # With the viewport HUD on, room navigation and selection mode
        # are drawn in the 3D view, so this panel has nothing to show.
        try:
            prefs = context.preferences.addons[__package__.rsplit('.', 1)[0]].preferences
        except (KeyError, AttributeError):
            return True
        return not getattr(prefs, 'use_viewport_hud', False)

    def draw(self, context):
        layout = self.layout
        prefs = context.preferences.addons[__package__.rsplit('.', 1)[0]].preferences
        use_hud = getattr(prefs, 'use_viewport_hud', False)

        in_layout_view = context.scene.get('IS_LAYOUT_VIEW')
        in_detail_view = context.scene.get('IS_DETAIL_VIEW')

        # When the HUD is on, its nav button replaces both the room-list
        # dropdown and the scene navigator trigger, and the layout/detail
        # view info boxes (which point users to "select a room below") are
        # redundant since the HUD nav button is the room picker.
        if not use_hud:
            if in_layout_view:
                box = layout.box()
                box.label(text="Current Layout View: " + context.scene.name, icon='INFO')
                box.label(text="You are in a layout view. Select a room below.", icon='BLANK1')
            if in_detail_view:
                box = layout.box()
                box.label(text="Current Detail View: " + context.scene.name, icon='INFO')
                box.label(text="You are in a detail view. Select a room below.", icon='BLANK1')

            if not in_layout_view and not in_detail_view:
                text = context.scene.name
            else:
                text = "Select a Room"

            row = layout.row(align=True)
            row.scale_y = 1.5
            row.menu("HOME_BUILDER_MT_room_list", text=text, icon='LOOP_BACK')
            row.operator("home_builder.scene_navigator", text="", icon='MENU_PANEL')

        if use_hud:
            # Scene navigator and selection mode are drawn in the 3D viewport.
            return

        hb_scene = context.scene.home_builder
        product_tab = getattr(hb_scene, 'product_tab', 'FRAMELESS')

        selection_mod_box = layout.box()

        if product_tab == 'FACE FRAME':
            hb_face_frame = context.scene.hb_face_frame
            # Header: label on the left, master enable checkbox on the right
            header = selection_mod_box.row(align=True)
            header.label(text="Face Frame Selection Mode")
            header.prop(hb_face_frame, "face_frame_selection_mode_enabled",
                        text="")
            # Mode buttons - two aligned rows of three. Disabled (greyed)
            # when the master toggle is off so it's clear the picks
            # aren't doing anything.
            modes_col = selection_mod_box.column(align=True)
            modes_col.enabled = hb_face_frame.face_frame_selection_mode_enabled
            row1 = modes_col.row(align=True)
            row1.scale_y = 1.5
            row1.prop_enum(hb_face_frame, "face_frame_selection_mode",
                           'Cabinets', icon='MESH_CUBE')
            row1.prop_enum(hb_face_frame, "face_frame_selection_mode",
                           'Bays', icon='MESH_CUBE')
            row1.prop_enum(hb_face_frame, "face_frame_selection_mode",
                           'Openings', icon='OBJECT_DATAMODE')
            row2 = modes_col.row(align=True)
            row2.scale_y = 1.5
            row2.prop_enum(hb_face_frame, "face_frame_selection_mode",
                           'Face Frame', icon='MESH_GRID')
            row2.prop_enum(hb_face_frame, "face_frame_selection_mode",
                           'Interiors', icon='OBJECT_HIDDEN')
            row2.prop_enum(hb_face_frame, "face_frame_selection_mode",
                           'Parts', icon='EDITMODE_HLT')
        elif product_tab == 'CLOSET':
            hb_closets = context.scene.hb_closets
            header = selection_mod_box.row(align=True)
            header.label(text="Closet Selection Mode")
            header.prop(hb_closets, "closet_selection_mode_enabled", text="")
            modes_col = selection_mod_box.column(align=True)
            modes_col.enabled = hb_closets.closet_selection_mode_enabled
            row1 = modes_col.row(align=True)
            row1.scale_y = 1.5
            row1.prop_enum(hb_closets, "closet_selection_mode",
                           'Starters', icon='MESH_CUBE')
            row1.prop_enum(hb_closets, "closet_selection_mode",
                           'Bays', icon='MESH_CUBE')
            row2 = modes_col.row(align=True)
            row2.scale_y = 1.5
            row2.prop_enum(hb_closets, "closet_selection_mode",
                           'Openings', icon='OBJECT_DATAMODE')
            row2.prop_enum(hb_closets, "closet_selection_mode",
                           'Parts', icon='EDITMODE_HLT')
        else:
            hb_frameless = context.scene.hb_frameless
            selection_mod_box.label(text="Frameless Selection Mode")
            row = selection_mod_box.row(align=True)
            row.scale_y = 1.5
            row.prop_enum(hb_frameless, "frameless_selection_mode", 'Cabinets', icon='MESH_CUBE')
            row.prop_enum(hb_frameless, "frameless_selection_mode", 'Bays', icon='MESH_CUBE')
            row.prop_enum(hb_frameless, "frameless_selection_mode", 'Openings', icon='OBJECT_DATAMODE')
            row.prop_enum(hb_frameless, "frameless_selection_mode", 'Interiors', icon='OBJECT_HIDDEN')
            row.prop_enum(hb_frameless, "frameless_selection_mode", 'Parts', icon='EDITMODE_HLT')


def draw_linked_rooms(layout, context):
    """Which other rooms can be shown inside this one, and for each one
    that is, what of it comes across.

    Draws no header of its own -- the caller says where it sits. The
    sidebar puts it in a titled box; the viewport opens it as a dialog
    that carries its own title (home_builder.tool_options resolves this
    by name), and a second heading inside would just repeat it.
    """
    # source room name -> the empty instancing it
    linked_map = {}
    for obj in context.scene.objects:
        if obj.get('IS_LINKED_ROOM'):
            linked_map[obj.get('LINKED_ROOM_SOURCE', '')] = obj

    # Get all other room scenes
    other_rooms = [s for s in bpy.data.scenes
                   if s != context.scene 
                   and not s.get('IS_LAYOUT_VIEW') 
                   and not s.get('IS_DETAIL_VIEW')]
    other_rooms.sort(key=lambda s: s.home_builder.sort_order if hasattr(s, 'home_builder') else 0)

    box = layout
    if not other_rooms:
        box.label(text="No other rooms in project", icon='INFO')
    else:
        for room_scene in other_rooms:
            is_linked = room_scene.name in linked_map
            linked_obj = linked_map.get(room_scene.name)

            # Room header row: checkbox + name + hide/unlink
            row = box.row(align=True)
            
            # Link/unlink toggle checkbox
            icon = 'CHECKBOX_HLT' if is_linked else 'CHECKBOX_DEHLT'
            op = row.operator('home_builder.toggle_link_room', text='', icon=icon, depress=is_linked)
            op.scene_name = room_scene.name

            if is_linked and linked_obj:
                # Room name
                row.label(text=room_scene.name)

                # Hide/show toggle
                hide_icon = 'HIDE_ON' if linked_obj.hide_viewport else 'HIDE_OFF'
                row.prop(linked_obj, 'hide_viewport', text='', icon=hide_icon, emboss=False)

                # Expanded section for linked room
                inner_box = box.box()

                # Category toggles
                cat_row = inner_box.row(align=True)
                for cat_key, cat_label in [('walls', 'Walls'), ('lights', 'Lights'), ('products', 'Products')]:
                    prop_key = f'LINKED_INCLUDE_{cat_key.upper()}'
                    cat_icon = 'CHECKBOX_HLT' if linked_obj.get(prop_key) else 'CHECKBOX_DEHLT'
                    op = cat_row.operator('home_builder.toggle_linked_room_category', text=cat_label, icon=cat_icon)
                    op.object_name = linked_obj.name
                    op.category = cat_key

                # Color picker
                color_row = inner_box.row()
                color_row.prop(linked_obj, 'color', text='Color')
            else:
                row.label(text=room_scene.name)

    # Cabinets rebuild themselves into their own room's collection, so a
    # room linked before its cabinets were edited shows them with parts
    # missing until it is sorted again. One button for every room linked
    # here rather than a mark on each row.
    if linked_map:
        box.separator()
        box.operator('home_builder.refresh_linked_rooms',
                     text="Refresh Linked Rooms", icon='FILE_REFRESH')


# -----------------------------------------------------------------------------
# PANEL 1: ROOMS
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_project(bpy.types.Panel):
    bl_label = "Project"
    bl_idname = "HOME_BUILDER_PT_project"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 0
    bl_options = {'DEFAULT_CLOSED'}
    
    @classmethod
    def poll(cls, context):
        # Only show when not in a layout view or detail view
        if context.scene.get('IS_DETAIL_VIEW'):
            return False
        return not context.scene.get('IS_LAYOUT_VIEW')

    def draw(self, context):
        layout = self.layout
        project = hb_project.get_project_props(context)
        
        # Project name prominently displayed
        row = layout.row()
        row.scale_y = 1.2
        row.prop(project, "project_name", text="")


class HOME_BUILDER_PT_project_info(bpy.types.Panel):
    bl_label = "Project Info"
    bl_idname = "HOME_BUILDER_PT_project_info"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_project"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        project = hb_project.get_project_props(context)
        
        col = layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        
        # Project info
        col.prop(project, "project_number")
        col.prop(project, "project_date")
        
        col.separator()
        
        # Designer
        box = layout.box()
        box.label(text="Designer", icon='USER')
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(project, "designer_name", text="Name")
        col.prop(project, "designer_phone", text="Phone")
        col.prop(project, "designer_email", text="Email")
        
        # Client info
        box = layout.box()
        box.label(text="Client", icon='COMMUNITY')
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(project, "client_name", text="Name")
        col.prop(project, "client_address")
        col.prop(project, "client_city")
        
        row = col.row(align=True)
        row.prop(project, "client_state", text="State")
        row.prop(project, "client_zip", text="Zip")
        
        col.prop(project, "client_phone", text="Phone")
        col.prop(project, "client_email", text="Email")
        
        # Notes
        box = layout.box()
        box.label(text="Notes", icon='TEXT')
        box.prop(project, "project_notes", text="")


class HOME_BUILDER_PT_project_rooms(bpy.types.Panel):
    bl_label = "Rooms"
    bl_idname = "HOME_BUILDER_PT_project_rooms"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_project"
    
    def draw(self, context):
        layout = self.layout
        
        # Get all room scenes using hb_project helper
        room_scenes = hb_project.get_room_scenes()
        
        # Sort by sort_order
        room_scenes.sort(key=lambda s: s.home_builder.sort_order)
        
        # Main row with list and buttons
        main_row = layout.row(align=False)
        list_col = main_row.column(align=True)
        
        # Up/Down buttons column (only show if more than one room)
        if len(room_scenes) > 1:
            button_col = main_row.column(align=True)
            button_col.operator("home_builder.move_room_scene", text="", icon='TRIA_UP').move_up = True
            button_col.operator("home_builder.move_room_scene", text="", icon='TRIA_DOWN').move_up = False
        
        for scene in room_scenes:
            row = list_col.row(align=True)
            
            # Use checkbox icon for selection state
            is_selected = scene == context.scene
            icon = 'CHECKBOX_HLT' if is_selected else 'CHECKBOX_DEHLT'
            
            # Switch button
            op = row.operator("home_builder.switch_room", text=scene.name, icon=icon)
            op.scene_name = scene.name
            
            # Delete button (only if more than one room)
            if len(room_scenes) > 1:
                op = row.operator("home_builder.delete_room", text="", icon='X')
                op.scene_name = scene.name
        
        # Room management buttons
        list_col.separator()
        row = list_col.row(align=True)
        row.operator("home_builder.create_room", text="Add", icon='ADD')
        
        # Only show these if not in a layout view
        if not context.scene.get('IS_LAYOUT_VIEW'):
            row.operator("home_builder.rename_room", text="Rename", icon='GREASEPENCIL')
            row.operator("home_builder.duplicate_room", text="Duplicate", icon='DUPLICATE')

        # A free function so the viewport can open the same form in a
        # dialog; the header is the caller's -- see draw_linked_rooms.
        layout.separator()
        box = layout.box()
        box.label(text='Linked Rooms', icon='LINKED')
        draw_linked_rooms(box, context)


# -----------------------------------------------------------------------------
# PANEL 2: ROOM LAYOUT
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_room_layout(bpy.types.Panel):
    bl_label = "Room Layout"
    bl_idname = "HOME_BUILDER_PT_room_layout"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 1
    
    @classmethod
    def poll(cls, context):
        # Only show when not in a layout view or detail view
        if context.scene.get('IS_DETAIL_VIEW'):
            return False        
        return not context.scene.get('IS_LAYOUT_VIEW')
    
    def draw(self, context):
        layout = self.layout
        hb_scene = context.scene.home_builder


def draw_wall_settings(layout, context, include_type=True):
    """Wall defaults -- the type being drawn, then the height, thickness
    and material for it -- plus the buttons that push each onto walls
    already in the scene.

    Module-level so the viewport tool palette can open the identical
    form off the Draw Walls button. These are that tool's settings, and
    they are wanted at the moment of drawing rather than several
    sidebar panels away.

    `include_type` is off for the sidebar, which draws the type inline
    beside its Draw Walls button so the two sit on one row. Everywhere
    else the type belongs IN the settings: it is the first thing you
    decide, and every other field below it means something different
    depending on the answer.
    """
    hb_scene = context.scene.home_builder
    col = layout.column()
    col.use_property_split = True
    col.use_property_decorate = False
    if include_type:
        col.prop(hb_scene, 'wall_type', text="Wall Type")
        col.separator()

    # A tool setting rather than a wall property, but this is the form the
    # Draw Walls button opens, which is where it is wanted.
    col.prop(hb_scene, 'continuous_wall_drawing', text="Continuous Drawing")
    col.prop(hb_scene, 'face_walls_to_room')
    col.separator()
    
    if hb_scene.wall_type == 'Exterior':
        row = col.row()
        row.prop(hb_scene, 'ceiling_height', text="Ceiling Height")
        row.operator('home_builder_walls.update_wall_height', text="", icon='FILE_REFRESH', emboss=False)
        row = col.row()
        row.prop(hb_scene, 'exterior_wall_thickness', text="Wall Thickness")
        row.operator('home_builder_walls.update_wall_thickness', text="", icon='FILE_REFRESH', emboss=False)
    elif hb_scene.wall_type == 'Interior':
        row = col.row()
        row.prop(hb_scene, 'ceiling_height', text="Ceiling Height")
        row.operator('home_builder_walls.update_wall_height', text="", icon='FILE_REFRESH', emboss=False)
        row = col.row()
        row.prop(hb_scene, 'interior_wall_thickness', text="Wall Thickness")
        row.operator('home_builder_walls.update_wall_thickness', text="", icon='FILE_REFRESH', emboss=False)
    elif hb_scene.wall_type == 'Half':
        row = col.row()
        row.prop(hb_scene, 'half_wall_height', text="Half Wall Height")
        row.operator('home_builder_walls.update_wall_height', text="", icon='FILE_REFRESH', emboss=False)
        row = col.row()
        row.prop(hb_scene, 'interior_wall_thickness', text="Wall Thickness")
        row.operator('home_builder_walls.update_wall_thickness', text="", icon='FILE_REFRESH', emboss=False)
    elif hb_scene.wall_type == 'Fake':
        row = col.row()
        row.prop(hb_scene, 'fake_wall_height', text="Wall Height")
        row.operator('home_builder_walls.update_wall_height', text="", icon='FILE_REFRESH', emboss=False)
    elif hb_scene.wall_type == 'Porch':
        col.label(text="The open side of a porch.")
        col.label(text="Draw from the house round its outer edge.")
        col.label(text="Posts, floor and ceiling are set per porch")
        col.label(text="in the HOUSE tab.")
    elif hb_scene.wall_type == 'Divider':
        col.label(text="Splits an open space into rooms.")
        col.label(text="Draw it across the opening, wall to wall.")
        col.label(text="Nothing is built or rendered.")
    elif hb_scene.wall_type == 'Railing':
        row = col.row()
        row.prop(hb_scene, 'railing_height', text="Railing Height")
        row.operator('home_builder_walls.update_wall_height', text="", icon='FILE_REFRESH', emboss=False)
        row = col.row()
        row.prop(hb_scene, 'railing_thickness', text="Railing Thickness")
        row.operator('home_builder_walls.update_wall_thickness', text="", icon='FILE_REFRESH', emboss=False)
    
    row = col.row()
    row.prop(hb_scene, 'wall_material', text="Wall Material")
    row.operator('home_builder_walls.apply_wall_material', text="", icon='FILE_REFRESH', emboss=False)


# SUBPANEL: Walls
class HOME_BUILDER_PT_room_layout_walls(bpy.types.Panel):
    bl_label = "Walls"
    bl_idname = "HOME_BUILDER_PT_room_layout_walls"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_room_layout"
    
    def draw(self, context):
        layout = self.layout
        hb_scene = context.scene.home_builder
        
        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator('home_builder_walls.draw_walls', text="Draw Walls", icon='GREASEPENCIL')
        row.prop(hb_scene, 'wall_type', text="")
        
        # The type is already on the row above, so the form leaves it out
        # here rather than showing the same dropdown twice.
        draw_wall_settings(layout, context, include_type=False)


def draw_door_window_defaults(layout, context, include_cages=True):
    """Sizes and presets used for the next door or window placed.

    Module-level for the same reason as draw_wall_settings: the viewport
    palette opens this form off the door and window buttons, where the
    numbers are actually wanted.

    `include_cages` is off for the sidebar, which draws that toggle in a
    box of its own above the placement buttons.
    """
    hb_scene = context.scene.home_builder
    if include_cages:
        box = layout.box()
        box.prop(hb_scene, 'show_entry_door_and_window_cages',
                 text="Show Entry Door and Window Cages")
        box.prop(hb_scene, 'show_door_swings', text="Show Door Swings")
    layout.prop(hb_scene, 'continuous_door_window_drawing',
                text="Continuous Drawing")
    col = layout.column(align=True)
    
    box = col.box()
    box.label(text="Door Defaults", icon='MESH_CUBE')
    row = box.row(align=True)
    row.label(text="Single Width:")
    row.prop(hb_scene, 'door_single_width', text="")
    row = box.row(align=True)
    row.label(text="Double Width:")
    row.prop(hb_scene, 'door_double_width', text="")
    row = box.row(align=True)
    row.label(text="Height:")
    row.prop(hb_scene, 'door_height', text="")
    row = box.row(align=True)
    row.label(text="Preset:")
    row.prop(hb_scene, 'entry_door_style', text="")
    row = box.row(align=True)
    row.label(text="Door Type:")
    row.prop(hb_scene, 'entry_door_type', text="")

    box = col.box()
    box.label(text="Window Defaults", icon='MESH_PLANE')
    row = box.row(align=True)
    row.label(text="Width:")
    row.prop(hb_scene, 'window_width', text="")
    row = box.row(align=True)
    row.label(text="Height:")
    row.prop(hb_scene, 'window_height', text="")
    row = box.row(align=True)
    row.label(text="Height From Floor:")
    row.prop(hb_scene, 'window_height_from_floor', text="")
    row = box.row(align=True)
    row.label(text="Preset:")
    row.prop(hb_scene, 'window_style', text="")

    row = col.row(align=True)
    row.operator('home_builder_doors_windows.install_handle_pack',
                 text="Install Handle Pack", icon='IMPORT')
    row.operator('home_builder_doors_windows.open_handle_folder',
                 text="", icon='FILE_FOLDER')



# SUBPANEL: Doors & Windows
class HOME_BUILDER_PT_room_layout_doors_windows(bpy.types.Panel):
    bl_label = "Doors & Windows"
    bl_idname = "HOME_BUILDER_PT_room_layout_doors_windows"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_room_layout"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        hb_scene = context.scene.home_builder
        
        box = layout.box()
        box.prop(hb_scene, 'show_entry_door_and_window_cages', text="Show Entry Door and Window Cages")
        box.prop(hb_scene, 'show_door_swings', text="Show Door Swings")

        row = layout.row(align=True)
        row.scale_y = 1.2
        row.operator('home_builder_doors_windows.place_door', text="Single Door", icon='MESH_CUBE')
        row.operator('home_builder_doors_windows.place_double_door', text="Double Door", icon='MESH_CUBE')
        row.operator('home_builder_doors_windows.place_open_door', text="Open", icon='MESH_CUBE')
        row = layout.row(align=True)
        row.scale_y = 1.2
        row.operator('home_builder_doors_windows.place_window', text="Window", icon='MESH_PLANE')
        
        # The cage toggle is in the box above, so the form leaves it out.
        draw_door_window_defaults(layout, context, include_cages=False)

# SUBPANEL: Floor & Ceiling
class HOME_BUILDER_PT_room_layout_floor(bpy.types.Panel):
    bl_label = "Floor & Ceiling"
    bl_idname = "HOME_BUILDER_PT_room_layout_floor"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_room_layout"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        row = layout.row()
        row.operator("home_builder.floor", text="Add Floor")
        row.operator("home_builder_walls.draw_floor_cutter", icon="MOD_BOOLEAN")
        row = layout.row()
        row.operator("home_builder_walls.add_ceiling")
        row.operator("home_builder_walls.draw_floor_cutter", text="Draw Ceiling Cutter",
                     icon="MOD_BOOLEAN").surface = 'CEILING'


# SUBPANEL: Lighting
class HOME_BUILDER_PT_room_layout_lighting(bpy.types.Panel):
    bl_label = "Lighting"
    bl_idname = "HOME_BUILDER_PT_room_layout_lighting"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_room_layout"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        
        col = layout.column(align=True)
        col.scale_y = 1.2
        col.operator("home_builder_walls.add_room_lights", text="Add Room Lights", icon='LIGHT')
        col.operator("home_builder_walls.setup_world_lighting", text="Setup World Lighting", icon='WORLD')

        # Show management options if room lights exist
        room_lights = [obj for obj in context.scene.objects if obj.get('IS_ROOM_LIGHT')]
        if room_lights:
            box = layout.box()
            row = box.row()
            row.label(text=f"Room Lights: {len(room_lights)}", icon='OUTLINER_OB_LIGHT')
            col = box.column(align=True)
            col.scale_y = 1.2
            col.operator("home_builder_walls.update_room_lights", text="Update Room Lights", icon='PREFERENCES')
            col.operator("home_builder_walls.delete_room_lights", text="Delete Room Lights", icon='TRASH')


# SUBPANEL: Obstacles
class HOME_BUILDER_PT_room_layout_obstacles(bpy.types.Panel):
    bl_label = "Obstacles"
    bl_idname = "HOME_BUILDER_PT_room_layout_obstacles"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_room_layout"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        
        # Check if hb_obstacles property exists
        if not hasattr(context.scene, 'hb_obstacles'):
            layout.label(text="Obstacles module not loaded", icon='ERROR')
            return
        
        hb_obs = context.scene.hb_obstacles
        
        # Obstacle type selection
        col = layout.column(align=True)
        col.label(text="Obstacle Type:", icon='OBJECT_DATA')
        col.prop(hb_obs, "obstacle_type", text="")
        col.prop(hb_obs, "obstacles_as_wire")
        
        # Don't show controls for header items
        if hb_obs.obstacle_type.startswith('HEADER_'):
            col.label(text="Select an obstacle type above", icon='INFO')
            return
        
        col.separator()
        
        # Place button
        row = col.row(align=True)
        row.scale_y = 1.5
        row.operator("home_builder_obstacles.place_obstacle", 
                    text="Place Obstacle", icon='ADD')
        
        # Dimensions section
        box = layout.box()
        row = box.row()
        row.label(text="Dimensions", icon='ARROW_LEFTRIGHT')
        
        col = box.column(align=True)
        col.use_property_split = True
        col.use_property_decorate = False
        
        col.prop(hb_obs, "obstacle_width", text="Width")
        col.prop(hb_obs, "obstacle_height", text="Height")
        col.prop(hb_obs, "obstacle_depth", text="Depth")
        col.prop(hb_obs, "obstacle_height_from_floor", text="From Floor")
        
        # Scene obstacles section
        obstacles_in_scene = [obj for obj in context.scene.objects if obj.get('IS_OBSTACLE')]
        
        if obstacles_in_scene:
            box = layout.box()
            row = box.row()
            row.label(text=f"Obstacles in Scene ({len(obstacles_in_scene)})", icon='OUTLINER_OB_MESH')
            row.operator("home_builder_obstacles.select_all", text="", icon='RESTRICT_SELECT_OFF')
            
            col = box.column(align=True)
            for obj in obstacles_in_scene[:10]:  # Show first 10
                row = col.row(align=True)
                
                # Select button
                is_selected = obj.select_get()
                icon = 'CHECKBOX_HLT' if is_selected else 'CHECKBOX_DEHLT'
                op = row.operator("home_builder_obstacles.select_obstacle", text="", icon=icon)
                op.object_name = obj.name
                
                # Obstacle name with type icon
                obs_type = obj.get('OBSTACLE_TYPE', 'CUSTOM_RECT')
                if 'OUTLET' in obs_type or 'SWITCH' in obs_type:
                    type_icon = 'PLUGIN'
                elif 'VENT' in obs_type:
                    type_icon = 'MESH_GRID'
                elif 'LIGHT' in obs_type or 'FAN' in obs_type:
                    type_icon = 'LIGHT'
                elif 'FIRE' in obs_type or 'SMOKE' in obs_type or 'SPRINKLER' in obs_type:
                    type_icon = 'ERROR'
                else:
                    type_icon = 'OBJECT_DATA'
                row.label(text=obj.name, icon=type_icon)
                
                # Delete button
                op = row.operator("home_builder_obstacles.delete_obstacle", text="", icon='X')
                op.object_name = obj.name
            
            if len(obstacles_in_scene) > 10:
                col.label(text=f"... and {len(obstacles_in_scene) - 10} more")


# -----------------------------------------------------------------------------
# PANEL 3: PRODUCT LIBRARY
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_product_library(bpy.types.Panel):
    bl_label = "Product Library"
    bl_idname = "HOME_BUILDER_PT_product_library"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 2
    bl_options = {'DEFAULT_CLOSED'}
    
    @classmethod
    def poll(cls, context):
        # Only show when not in a layout view or detail view
        if context.scene.get('IS_DETAIL_VIEW'):
            return False
        return not context.scene.get('IS_LAYOUT_VIEW')
    
    def draw(self, context):
        layout = self.layout
        scene = context.scene
        hb_scene = scene.home_builder
        
        # Product type selector
        row = layout.row(align=True)
        row.scale_y = 1.5
        row.prop(hb_scene, "product_tab",text="")

        if hb_scene.product_tab == 'FRAMELESS':
            scene.hb_frameless.draw_library_ui(layout, context)
        elif hb_scene.product_tab == 'FACE FRAME':
            scene.hb_face_frame.draw_library_ui(layout, context)
        else:
            scene.hb_closets.draw_library_ui(layout, context)

# -----------------------------------------------------------------------------
# PANEL 4: LAYOUT VIEWS
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_layout_views(bpy.types.Panel):
    bl_label = "Layout Views"
    bl_idname = "HOME_BUILDER_PT_layout_views"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 3
    bl_options = {'DEFAULT_CLOSED'}
    
    @classmethod
    def poll(cls, context):
        # Only show when not in a detail view
        if context.scene.get('IS_DETAIL_VIEW'):
            return False
        if _hide_2d_drawing_panels(context):
            return False
        return True

    def draw(self, context):
        layout = self.layout

        row = layout.row(align=True)
        row.scale_y = 1.5
        row.menu("HOME_BUILDER_MT_layout_views_create")

        is_layout_view = context.scene.get('IS_LAYOUT_VIEW', False)

        # Layout Views List
        layout_views = hb_layouts.LayoutView.get_all_layout_views()
        
        # Sort by sort_order
        layout_views.sort(key=lambda s: s.home_builder.sort_order)
        
        if layout_views:
            box = layout.box()
            header_row = box.row()
            header_row.label(text="Available Layout Views", icon='VIEW_ORTHO')
            
            # Up/Down buttons (only show if more than one view and in layout view)
            if len(layout_views) > 1 and is_layout_view:
                header_row.operator("home_builder_layouts.move_layout_view", text="", icon='TRIA_UP').move_up = True
                header_row.operator("home_builder_layouts.move_layout_view", text="", icon='TRIA_DOWN').move_up = False
            
            col = box.column(align=True)
            for scene in layout_views:
                row = col.row(align=True)
                
                # Use checkbox icon for selection state
                is_selected = scene == context.scene
                icon = 'CHECKBOX_HLT' if is_selected else 'CHECKBOX_DEHLT'
                
                op = row.operator("home_builder_layouts.go_to_layout_view",
                                 text=scene.name, icon=icon)
                op.scene_name = scene.name
                
                if scene.get('IS_ELEVATION_VIEW'):
                    op = row.operator("home_builder_layouts.update_elevation_view",
                                     text="", icon='FILE_REFRESH')
                
                op = row.operator("home_builder_layouts.delete_layout_view",
                                 text="", icon='X')
                op.scene_name = scene.name
            if is_layout_view:
                box.prop(context.scene,'name',text="View Name")            
        else:
            layout.label(text="No layout views yet", icon='INFO')

        # Link selected objects to a layout view (only in room scenes)
        if not is_layout_view and context.selected_objects and layout_views:
            layout.separator()
            layout.operator("home_builder_layouts.link_objects_to_layout",
                           text="Link Selected to Layout", icon='LINKED')


class HOME_BUILDER_MT_layout_views_create(bpy.types.Menu):
    bl_label = "Create Layout Views"

    def draw(self, context):
        layout = self.layout
        layout.operator("home_builder_layouts.create_all_elevations", 
                    text="All Wall Elevations", icon='DOCUMENTS')
        layout.operator("home_builder_layouts.create_elevation_view", 
                        text="Elevation (Selected Wall)", icon='VIEW_ORTHO')
        layout.separator()
        layout.operator("home_builder_layouts.create_plan_view", 
                    text="Floor Plan", icon='MESH_GRID')
        layout.separator()
        op = layout.operator("home_builder_layouts.create_3d_view", 
                         text="3D Perspective", icon='VIEW_PERSPECTIVE')
        op.perspective = True
        
        op = layout.operator("home_builder_layouts.create_3d_view", 
                         text="Isometric", icon='VIEW_ORTHO')
        op.perspective = False
        layout.separator()
        layout.operator("home_builder_layouts.create_multi_view", 
                    text="Multi-View Layout", icon='OUTLINER_OB_GROUP_INSTANCE')


class HOME_BUILDER_MT_room_list(bpy.types.Menu):
    """Menu to select which room to return to"""
    bl_label = "Select Room"

    def draw(self, context):
        layout = self.layout
        room_scenes = [s for s in bpy.data.scenes 
                      if not s.get('IS_LAYOUT_VIEW') and not s.get('IS_DETAIL_VIEW')]
        
        room_scenes.sort(key=lambda s: s.home_builder.sort_order)
        for scene in room_scenes:
            op = layout.operator("home_builder_layouts.go_to_layout_view",
                               text=scene.name, icon='HOME')
            op.scene_name = scene.name

        layout.separator()
        layout.operator("home_builder.create_room", text="Create Room", icon='ADD')
        layout.operator("home_builder.rename_room", text="Rename Room", icon='GREASEPENCIL')
        op = layout.operator("home_builder.delete_room", text="Delete Room", icon='X')
        op.scene_name = context.scene.name


class HOME_BUILDER_MT_detail_library(bpy.types.Menu):
    bl_label = "Detail Library"
    bl_idname = "HOME_BUILDER_MT_detail_library"
    
    def draw(self, context):
        from .. import hb_detail_library
        
        layout = self.layout
        is_detail_view = context.scene.get('IS_DETAIL_VIEW', False)
        is_crown_detail = context.scene.get('IS_CROWN_DETAIL', False)
        
        # Save current detail option (in detail or crown detail view)
        if is_detail_view or is_crown_detail:
            layout.operator("home_builder_details.save_to_library", 
                           text="Save Current Detail", icon='FILE_NEW')
            layout.separator()
        
        # List saved details
        details = hb_detail_library.get_library_details()
        
        if details:
            layout.label(text="Create from Library:", icon='FILE_FOLDER')
            for detail in details:
                row = layout.row()
                op = row.operator("home_builder_details.create_from_library",
                                 text=detail.get("name", "Unnamed"), 
                                 icon='IMPORT')
                op.filepath = detail.get("filepath", "")
                op.name = detail.get("name", "Detail")
        else:
            layout.label(text="No saved details", icon='INFO')
        
        layout.separator()
        
        # Open folder
        layout.operator("home_builder_details.open_library_folder",
                       text="Open Library Folder", icon='FILE_FOLDER')



# SUBPANEL: Create Layout Views
class HOME_BUILDER_PT_layout_views_create(bpy.types.Panel):
    bl_label = "Create Views"
    bl_idname = "HOME_BUILDER_PT_layout_views_create"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_layout_views"
    bl_options = {'DEFAULT_CLOSED'}
    
    @classmethod
    def poll(cls, context):
        # Only show when not in a layout view
        return not context.scene.get('IS_LAYOUT_VIEW')
    
    def draw(self, context):
        layout = self.layout
        
        col = layout.column(align=True)
        
        # Elevation views
        if context.object and 'IS_WALL_BP' in context.object:
            col.operator("home_builder_layouts.create_elevation_view", 
                        text="Elevation (Selected Wall)", icon='VIEW_ORTHO')
        else:
            col.label(text="Select wall for elevation", icon='INFO')
        
        col.operator("home_builder_layouts.create_all_elevations", 
                    text="All Wall Elevations", icon='DOCUMENTS')
        
        col.separator()
        
        # Plan view
        col.operator("home_builder_layouts.create_plan_view", 
                    text="Floor Plan", icon='MESH_GRID')
        
        col.separator()
        
        # 3D views
        row = col.row(align=True)
        op = row.operator("home_builder_layouts.create_3d_view", 
                         text="3D Perspective", icon='VIEW_PERSPECTIVE')
        op.perspective = True
        
        op = row.operator("home_builder_layouts.create_3d_view", 
                         text="Isometric", icon='VIEW_ORTHO')
        op.perspective = False
        
        col.separator()
        
        # Multi-view for cabinet groups
        col.operator("home_builder_layouts.create_multi_view", 
                    text="Cabinet Group Layout", icon='OUTLINER_OB_GROUP_INSTANCE')


# SUBPANEL: Page Settings (only in layout view)
class HOME_BUILDER_PT_layout_views_settings(bpy.types.Panel):
    bl_label = "Page Settings"
    bl_idname = "HOME_BUILDER_PT_layout_views_settings"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_layout_views"
    
    @classmethod
    def poll(cls, context):
        return context.scene.get('IS_LAYOUT_VIEW')
    
    def draw(self, context):
        layout = self.layout
        
        col = layout.column(align=True)
        col.use_property_split = True
        col.use_property_decorate = False
        
        col.prop(context.scene, "name", text="Name")
        
        # View type info
        # if context.scene.get('IS_ELEVATION_VIEW'):
        #     source_wall = context.scene.get('SOURCE_WALL', 'Unknown')
        #     col.label(text=f"Type: Elevation ({source_wall})")
        # elif context.scene.get('IS_PLAN_VIEW'):
        #     col.label(text="Type: Floor Plan")
        # elif context.scene.get('IS_3D_VIEW'):
        #     col.label(text="Type: 3D View")
        # elif context.scene.get('IS_MULTI_VIEW'):
        #     col.label(text="Type: Multi-View")
        
        col.separator()
        
        # Paper settings
        col.prop(context.scene, "hb_paper_size", text="Paper")
        # col.prop(context.scene, "hb_paper_landscape", text="Landscape")
        col.prop(context.scene, "hb_layout_scale", text="Scale")
        
        col.separator()
        
        row = col.row(align=True)
        row.scale_y = 1.5
        # row.operator("home_builder_layouts.fit_view_to_content", 
        #             text="Fit to Content", icon='FULLSCREEN_ENTER')
        row.operator("home_builder_layouts.render_layout", 
                    text="Render", icon='RENDER_STILL')
        row.operator("home_builder_layouts.export_all_to_pdf", 
                    text="Export PDF", icon='FILE')





# SUBPANEL: Add Details to Layout (only in layout view)
class HOME_BUILDER_PT_layout_views_details(bpy.types.Panel):
    bl_label = "Insert 2D Details"
    bl_idname = "HOME_BUILDER_PT_layout_views_details"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_layout_views"
    bl_options = {'DEFAULT_CLOSED'}
    
    @classmethod
    def poll(cls, context):
        # Only show when in a layout view
        return context.scene.get('IS_LAYOUT_VIEW')
    
    def draw(self, context):
        layout = self.layout
        
        # Get all detail views
        detail_views = hb_details.DetailView.get_all_detail_views()
        
        if detail_views:
            col = layout.column(align=True)
            for scene in detail_views:
                op = col.operator("home_builder_layouts.add_detail_to_layout",
                                 text=scene.name, icon='IMPORT')
                op.detail_scene_name = scene.name
        else:
            layout.label(text="No 2D details available", icon='INFO')
            layout.label(text="Create details in the 2D Details panel")


# -----------------------------------------------------------------------------
# PANEL: 2D DETAILS
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_2d_details(bpy.types.Panel):
    bl_label = "2D Details"
    bl_idname = "HOME_BUILDER_PT_2d_details"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 4
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return not _hide_2d_drawing_panels(context)

    def draw(self, context):
        layout = self.layout
        is_detail_view = context.scene.get('IS_DETAIL_VIEW', False)
        
        # Create new detail button with library menu
        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator("home_builder_details.create_detail", 
                    text="New Detail", icon='ADD')
        row.menu("HOME_BUILDER_MT_detail_library", text="", icon='DOWNARROW_HLT')
        
        # List existing details
        detail_views = hb_details.DetailView.get_all_detail_views()
        
        # Sort by sort_order
        detail_views.sort(key=lambda s: s.home_builder.sort_order)
        
        if detail_views:
            box = layout.box()
            header_row = box.row()
            header_row.label(text="Available 2D Details", icon='VIEW_ORTHO')
            
            # Up/Down buttons (only show if more than one detail and in detail view)
            if len(detail_views) > 1 and is_detail_view:
                header_row.operator("home_builder_details.move_detail_view", text="", icon='TRIA_UP').move_up = True
                header_row.operator("home_builder_details.move_detail_view", text="", icon='TRIA_DOWN').move_up = False
            
            col = box.column(align=True)

            for scene in detail_views:
                row = col.row(align=True)
                
                # Use checkbox icon for selection state
                is_selected = scene == context.scene
                icon = 'CHECKBOX_HLT' if is_selected else 'CHECKBOX_DEHLT'
                
                op = row.operator("home_builder_layouts.go_to_layout_view",
                                 text=scene.name, icon=icon)
                op.scene_name = scene.name
                
                op = row.operator("home_builder_details.delete_detail",
                                 text="", icon='X')
                op.scene_name = scene.name
            if is_detail_view:
                box.prop(context.scene,'name',text="Detail Name")


# -----------------------------------------------------------------------------
# PANEL 5: ANNOTATIONS
# -----------------------------------------------------------------------------
class HOME_BUILDER_PT_annotations(bpy.types.Panel):
    bl_label = "Annotations"
    bl_idname = "HOME_BUILDER_PT_annotations"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_order = 5
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return not _hide_2d_drawing_panels(context)

    def draw(self, context):
        layout = self.layout


# SUBPANEL: Drawing Tools
class HOME_BUILDER_PT_annotations_drawing(bpy.types.Panel):
    bl_label = "Drawing Tools"
    bl_idname = "HOME_BUILDER_PT_annotations_drawing"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_annotations"
    
    def draw(self, context):
        layout = self.layout
        is_layout_view = context.scene.get('IS_LAYOUT_VIEW', False)
        is_detail_view = context.scene.get('IS_DETAIL_VIEW', False)
        
        col = layout.column(align=True)
        col.scale_y = 1.2
        
        # Line drawing
        if is_detail_view:
            col.operator("home_builder_details.draw_line", 
                        text="Draw Line", icon='IPO_LINEAR')
        else:
            col.operator("home_builder_layouts.draw_line", 
                        text="Draw Line", icon='IPO_LINEAR')

        
        # Rectangle drawing
        if is_detail_view:
            col.operator("home_builder_details.draw_rectangle", 
                        text="Draw Rectangle", icon='MESH_PLANE')
        else:
            col.operator("home_builder_layouts.draw_rectangle", 
                        text="Draw Rectangle", icon='MESH_PLANE')
        
        # Circle drawing
        if is_detail_view:
            col.operator("home_builder_details.draw_circle", 
                        text="Draw Circle", icon='MESH_CIRCLE')
        else:
            col.operator("home_builder_layouts.draw_circle", 
                        text="Draw Circle", icon='MESH_CIRCLE')
        
        col.separator()
        
        # Text annotation
        if is_detail_view:
            col.operator("home_builder_details.add_text", 
                        text="Add Text", icon='FONT_DATA')
        else:
            col.operator("home_builder_layouts.add_text", 
                    text="Add Text", icon='FONT_DATA')
        
        # Dimension - use appropriate operator based on view type
        if is_detail_view:
            col.operator("home_builder_details.add_dimension", 
                        text="Add Dimension", icon='DRIVER_DISTANCE')
        elif is_layout_view:
            col.operator("home_builder_layouts.add_dimension", 
                        text="Add Dimension", icon='DRIVER_DISTANCE')
        else:
            col.operator("home_builder_layouts.add_dimension_3d", 
                        text="Add Dimension", icon='DRIVER_DISTANCE')

# SUBPANEL: Molding Library
class HOME_BUILDER_PT_molding_library(bpy.types.Panel):
    bl_label = "Molding Library"
    bl_idname = "HOME_BUILDER_PT_molding_library"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_annotations"
    bl_options = {'DEFAULT_CLOSED'}
    
    @classmethod
    def poll(cls, context):
        # Show in crown detail scenes or regular detail views
        return context.scene.get('IS_CROWN_DETAIL', False) or context.scene.get('IS_DETAIL_VIEW', False)
    
    def draw(self, context):
        layout = self.layout
        hb_scene = context.scene.home_builder
        
        # Import the molding functions
        from ..product_libraries.frameless.operators import ops_crown
        
        # Category dropdown
        row = layout.row(align=True)
        row.label(text="Category:")
        row.prop(hb_scene, "molding_category", text="")
        
        # Molding dropdown
        row = layout.row(align=True)
        row.label(text="Molding:")
        row.prop(hb_scene, "molding_selection", text="")
        
        # Get the selected molding info for thumbnail and filepath
        category = hb_scene.molding_category
        selection = hb_scene.molding_selection
        
        if category and category != 'NONE' and selection and selection != 'NONE':
            # Get molding info
            items = ops_crown.get_molding_items(category)
            selected_item = None
            for item in items:
                if item['name'] == selection:
                    selected_item = item
                    break
            
            if selected_item:
                # Show thumbnail
                if selected_item.get('thumbnail'):
                    from ..product_libraries.frameless import props_hb_frameless
                    icon_id = props_hb_frameless.load_library_thumbnail(
                        selected_item['thumbnail'], 
                        f"molding_{selected_item['name']}"
                    )
                    if icon_id:
                        row = layout.row()
                        row.template_icon(icon_value=icon_id, scale=5.0)
                
                # Add button
                row = layout.row()
                row.scale_y = 1.3
                op = row.operator(
                    "hb_frameless.add_molding_profile", 
                    text="Add Molding Profile",
                    icon='ADD'
                )
                op.filepath = selected_item['filepath']
                op.molding_name = selected_item['name']
        
        row = layout.row()
        row.scale_y = 1.3
        row.operator("hb_frameless.add_solid_lumber", text="Add Solid Lumber", icon='MESH_PLANE')

# SUBPANEL: Edit Tools (for curves)
class HOME_BUILDER_PT_annotations_edit(bpy.types.Panel):
    bl_label = "Edit Tools"
    bl_idname = "HOME_BUILDER_PT_annotations_edit"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_annotations"
    bl_options = {'DEFAULT_CLOSED'}
    
    @classmethod
    def poll(cls, context):
        # Show when a curve is selected or in edit mode on a curve
        if context.mode == 'EDIT_CURVE':
            return True
        if context.active_object and context.active_object.type == 'CURVE':
            return True
        return False
    
    def draw(self, context):
        layout = self.layout
        
        col = layout.column(align=True)
        col.scale_y = 1.2
        
        # Edit mode tools
        if context.mode == 'EDIT_CURVE':
            col.operator("home_builder_details.add_fillet", 
                        text="Add Fillet/Radius", icon='SPHERECURVE')
        
        # Object mode curve tools
        col.operator("home_builder_details.offset_curve", 
                    text="Offset Curve", icon='MOD_OFFSET')




# SUBPANEL: Plan View Tools
class HOME_BUILDER_PT_annotations_plan_view_tools(bpy.types.Panel):
    bl_label = "Plan View Tools"
    bl_idname = "HOME_BUILDER_PT_annotations_plan_view_tools"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_annotations"
    
    @classmethod
    def poll(cls, context):
        return context.scene.get('IS_PLAN_VIEW')
    
    def draw(self, context):
        layout = self.layout
        
        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 1.3
        row.operator("home_builder_layouts.generate_2d_plan",
                    text="Fill Plan Walls", icon='MESH_GRID')
        row = col.row(align=True)
        row.scale_y = 1.3
        row.operator("home_builder_layouts.place_room_label",
                    text="Place Room Label", icon='FONT_DATA')


# SUBPANEL: Annotation Settings
class HOME_BUILDER_PT_annotations_settings(bpy.types.Panel):
    bl_label = "Annotation Settings"
    bl_idname = "HOME_BUILDER_PT_annotations_settings"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_annotations"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        hb_scene = context.scene.home_builder
        is_layout = context.scene.get('IS_LAYOUT_VIEW', False)
        auto_scale = hb_scene.annotation_auto_scale and is_layout
        
        # Auto Scale toggle (only shown in layout views)
        if is_layout:
            row = layout.row()
            row.prop(hb_scene, "annotation_auto_scale", text="Auto Scale with Drawing Scale")
            layout.separator()
        
        # --- Paper-Space Settings (shown when auto-scale is on) ---
        if auto_scale:
            box = layout.box()
            box.label(text="Paper-Space Sizes (inches on paper)", icon='DRIVER_DISTANCE')
            col = box.column()
            col.use_property_split = True
            col.use_property_decorate = False
            col.prop(hb_scene, "annotation_text_paper_height", text="Text Height")
            col.prop(hb_scene, "annotation_line_paper_thickness", text="Line Thickness")
            
            col.separator()
            col.prop(hb_scene, "annotation_dim_text_paper_height", text="Dim Text Height")
            col.prop(hb_scene, "annotation_dim_tick_paper_length", text="Dim Tick Length")
            col.prop(hb_scene, "annotation_dim_line_paper_thickness", text="Dim Line Thickness")
            col.prop(hb_scene, "annotation_dim_tick_paper_thickness", text="Dim Tick Thickness")
        
        # --- World-Space Overrides (always available) ---
        header_text = "World-Space Overrides" if auto_scale else "Lines"
        
        # Line Settings
        box = layout.box()
        box.label(text="Lines" if not auto_scale else "Lines (Computed)" , icon='IPO_LINEAR')
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.enabled = not auto_scale
        col.prop(hb_scene, "annotation_line_thickness", text="Thickness")
        col.enabled = True
        col.prop(hb_scene, "annotation_line_color", text="Color")
        
        # Text Settings
        box = layout.box()
        box.label(text="Text" if not auto_scale else "Text (Computed)", icon='FONT_DATA')
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(hb_scene, "annotation_font", text="Font")
        col.enabled = not auto_scale
        col.prop(hb_scene, "annotation_text_size", text="Size")
        col.enabled = True
        col.prop(hb_scene, "annotation_text_color", text="Color")
        
        # Dimension Settings
        box = layout.box()
        box.label(text="Dimensions" if not auto_scale else "Dimensions (Computed)", icon='DRIVER_DISTANCE')
        col = box.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.enabled = not auto_scale
        col.prop(hb_scene, "annotation_dimension_text_size", text="Text Size")
        col.prop(hb_scene, "annotation_dimension_tick_length", text="Tick Length")
        col.prop(hb_scene, "annotation_dimension_line_thickness", text="Line Thickness")
        col.enabled = True
        
        # Apply to All button
        layout.separator()
        layout.operator("home_builder_annotations.apply_settings_to_all", 
                       text="Apply to All Annotations", icon='FILE_REFRESH')


# =============================================================================
# REGISTRATION
# =============================================================================








# SUBPANEL: Reference Image
class HOME_BUILDER_PT_room_layout_reference_image(bpy.types.Panel):
    bl_label = "Reference Image"
    bl_idname = "HOME_BUILDER_PT_room_layout_reference_image"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_room_layout"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        
        obj = context.active_object
        has_image = (obj and obj.type == 'EMPTY' and obj.empty_display_type == 'IMAGE')
        
        if has_image:
            col = layout.column(align=True)
            col.scale_y = 1.3
            col.operator("home_builder.set_scale_with_two_points", 
                        text="Set Image Scale", icon='FIXED_SIZE')
            
            # Same block the right-click dialog draws, so the two
            # cannot drift apart.
            menus.draw_reference_image_settings(layout, obj)
        else:
            layout.label(text="To add a reference image.",icon='INFO')
            layout.label(text="Drag an image into the 3D viewport.", icon='BLANK1')
            layout.label(text="This can be used to trace floor plans.", icon='BLANK1')
            


class HOME_BUILDER_PT_room_layout_stairs(bpy.types.Panel):
    bl_label = "Stairs"
    bl_idname = "HOME_BUILDER_PT_room_layout_stairs"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = CATEGORY_NAME
    bl_parent_id = "HOME_BUILDER_PT_room_layout"
    bl_options = {'DEFAULT_CLOSED'}
    
    def draw(self, context):
        layout = self.layout
        
        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 1.3
        row.operator('home_builder_stairs.place_stairs', text="Place Stairs", icon='MOD_ARRAY')


classes = (
    HOME_BUILDER_PT_interface,
    HOME_BUILDER_PT_selection_mode,
    HOME_BUILDER_PT_project,
    HOME_BUILDER_PT_project_info,
    HOME_BUILDER_PT_project_rooms,
    HOME_BUILDER_PT_room_layout,
    HOME_BUILDER_PT_room_layout_walls,
    HOME_BUILDER_PT_room_layout_doors_windows,
    HOME_BUILDER_PT_room_layout_floor,
    HOME_BUILDER_PT_room_layout_lighting,
    HOME_BUILDER_PT_room_layout_obstacles,
    HOME_BUILDER_PT_room_layout_reference_image,
    HOME_BUILDER_PT_room_layout_stairs,
    HOME_BUILDER_PT_product_library,
    HOME_BUILDER_PT_layout_views,
    HOME_BUILDER_MT_layout_views_create,
    HOME_BUILDER_MT_room_list,
    HOME_BUILDER_MT_detail_library,
    HOME_BUILDER_PT_layout_views_settings,
    HOME_BUILDER_PT_layout_views_details,
    HOME_BUILDER_PT_2d_details,
    HOME_BUILDER_PT_annotations,
    HOME_BUILDER_PT_annotations_drawing,
    HOME_BUILDER_PT_molding_library,
    HOME_BUILDER_PT_annotations_edit,
    HOME_BUILDER_PT_annotations_plan_view_tools,
    HOME_BUILDER_PT_annotations_settings,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)

def unregister():
    apply_tab_pin(False)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
