import bpy
import traceback
from . import hb_props
from . import hb_project
from . import hb_house
from . import hb_rooms
from . import hb_roofs
from . import hb_walk
from . import hb_roof_edit
from . import hb_stair_edit
from . import hb_room_pick
from . import hb_framing
from . import hb_backdrop
from . import hb_foundation
from . import hb_assemblies
from . import hb_skylights
from . import hb_fireplaces
from . import hb_bays
from . import hb_lighting
from . import hb_furnishings
from . import hb_stairs
from . import hb_cutaway
from . import hb_props_obstacles
from . import ops
from .ui import view3d_sidebar
from .ui import menu_apend
from .ui import menus
from .operators import walls
from .operators import wall_handles
from .operators import tool_session
from .operators import selected_tab
from .operators import selected_pages
from .operators import all_actions
from .operators import doors_windows
from .operators import layouts
from .operators import rooms
from .operators import details
from .operators import ops_obstacles
from .operators import export
from .operators import ops_stairs
from .operators import ops_members
from .operators import ops_furnish
from .operators import scene_navigator
from .operators import room_palette
from .operators import measure_tool
from .operators import library_panel
from .operators import options_panel
from .operators import thumb_picker
from .operators import style_editor
from .operators import layout_lock
from .operators import viewport_hud
from .operators import room_dim_overlay
from .operators import elevation_mode
from . import drawings
from .operators import wall_baseboard
from .operators import ops_general
from .operators import cabinet_clipboard
from .operators import ops_surfaces
from .operators import ops_room_dressing
from .product_libraries import closets
from .product_libraries import face_frame
from .product_libraries import frameless
from .product_libraries.common import wood_hoods
from .product_libraries.common import door_window_geo
from .product_libraries.common import appliance_geo
from .product_libraries.common import cabinet_groups
from .product_libraries.common import part_edges
from .product_libraries.common import recessed
# Must stay below the product libraries: this tab imports the face frame
# library, and pulling that in earlier starts it mid-way through its own
# import graph, which breaks the cabinet types.
from .operators import appliance_panel_tab
from .operators import house_panel_tab
from . import molding
# Catalog browser - intentionally disabled. The package lives at
# home_builder_5/catalog/ for future revisit. Re-enable by uncommenting
# the import here plus the register()/unregister() calls below.
# from . import catalog
from . import hb_layouts
from . import hb_assets
from . import hb_snap_engine

from bpy.app.handlers import persistent

bl_info = {
    "name": "Home Builder 5",
    "author": "Andrew Peel",
    "version": (5, 2, 114),
    "blender": (5, 1, 0),
    "location": "3D Viewport Sidebar",
    "description": "Library for Designing Interior Spaces",
    "warning": "",
    "wiki_url": "",
    "category": "Asset Library",
}

@persistent
def load_file_post(scene):
    """ Load Default Drivers and ensure project data exists
    """
    import inspect
    from . import hb_driver_functions
    from . import hb_project
    
    # Load driver functions
    for name, obj in inspect.getmembers(hb_driver_functions):
        if name not in bpy.app.driver_namespace:
            bpy.app.driver_namespace[name] = obj
    
    # Ensure a main scene is tagged for project data
    main_scene = hb_project.ensure_main_scene()

    # Wall node groups saved before the end extensions existed get them now,
    # and house ceilings follow the Show Ceilings switch (off unless set).
    # Neither may stop the rest of the load below.
    try:
        from . import hb_types
        hb_types.ensure_all_wall_extensions()
    except Exception:
        traceback.print_exc()
    try:
        from . import hb_types
        hb_types.remove_all_dimension_text_gaps()
        hb_types.ensure_all_dimension_upright_gaps()
    except Exception:
        traceback.print_exc()
    # Raised panels in doors saved before their edges were marked.
    try:
        from .product_libraries.common import door_builder
        door_builder.mark_saved_doors(bpy.data.objects)
    except Exception:
        traceback.print_exc()
    try:
        from . import hb_rooms
        for scene in bpy.data.scenes:
            if scene.get('IS_HOUSE_SCENE'):
                hb_rooms.apply_ceiling_visibility(scene)
                hb_rooms.refresh_labels(scene)
    except Exception:
        traceback.print_exc()

    # Ensure a default frameless style is created
    main_scene.hb_frameless.ensure_default_style()

    # Modal operators do not survive a .blend load -- re-arm the HUD listener.
    from .operators import viewport_hud
    viewport_hud.ensure_listener()

    # msgbus subscriptions do not survive a .blend load either.
    from .product_libraries.face_frame import quiet_cages
    quiet_cages.ensure_subscriptions()
    from .product_libraries.frameless import quiet_cages as frameless_quiet_cages
    frameless_quiet_cages.ensure_subscriptions()
    hb_room_pick.ensure_subscriptions()

    # Door/window boolean cutters saved while still visible in the
    # viewport would cover their own opening in rendered shading.
    from .product_libraries.common import door_window_geo
    door_window_geo.hide_reveal_cutters()
    door_window_geo.cages_behind()
    door_window_geo.set_frames_off_cages()

    # Products are solved in Python. Products from an older build were
    # built from drivers instead, which is what let a saved product reopen
    # collapsed or missing -- re-solve them so they come back as saved.
    from .product_libraries.frameless import types_products, solver_frameless
    types_products.upgrade_products()
    solver_frameless.upgrade_cabinets()

    # Cabinet cages stand clear of the base assemblies under them.
    try:
        from .product_libraries.frameless.operators import ops_base_assembly
        ops_base_assembly.upgrade_cages()
    except Exception:
        traceback.print_exc()

    # Style colours are a view mode, held per file and on by default, so
    # the scene has to be painted for it on load rather than only when
    # the option is switched.
    from .product_libraries.face_frame import props_hb_face_frame
    try:
        # Frameless finished ends are marked first, so a file saved
        # before the marking existed shows it as soon as it opens.
        from .product_libraries.frameless import finish_cues
        finish_cues.mark_scene()
    except Exception:
        traceback.print_exc()
    try:
        props_hb_face_frame.apply_style_colors(bpy.context)
    except Exception:
        pass

    # A new, never-saved file starts with the Show Model switch the user
    # last chose; a saved file keeps the switch it was saved with.
    if not bpy.data.filepath:
        _apply_new_file_appliance_models()


def _apply_new_file_appliance_models():
    try:
        prefs = bpy.context.preferences.addons[__package__].preferences
    except (KeyError, AttributeError):
        return
    show = bool(prefs.show_appliance_models)
    for scene in bpy.data.scenes:
        hb = getattr(scene, 'home_builder', None)
        if hb is not None and hb.show_appliance_models != show:
            # Stored directly: the update would re-save the preference.
            hb['show_appliance_models'] = show


def _update_use_viewport_hud(self, context):
    """Flipping the HUD preference: redraw every 3D viewport so the change
    shows immediately in both the viewport and the sidebar."""
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _apply_sidebar_tab_first():
    """Sync the tab-pin panel with the preference. Safe to call from
    register(); from a property update it must be deferred (see below)."""
    try:
        prefs = bpy.context.preferences.addons[__package__].preferences
        enabled = bool(prefs.sidebar_tab_first)
    except (KeyError, AttributeError):
        enabled = False
    view3d_sidebar.apply_tab_pin(enabled)


def _update_sidebar_tab_first(self, context):
    """Panel (un)registration can't happen inside a property update, so
    defer it onto a one-shot timer, then redraw the 3D viewports."""
    def _apply():
        try:
            _apply_sidebar_tab_first()
        except Exception as e:
            print(f"Home Builder: sidebar tab pin toggle skipped: {e}")
        _update_use_viewport_hud(None, None)
        return None
    bpy.app.timers.register(_apply, first_interval=0.0)


class Home_Builder_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    sidebar_tab_first: bpy.props.BoolProperty(
        name="Keep Sidebar Tab First",
        description="Always list the Home Builder tab first in the 3D "
                    "viewport sidebar. When off, Blender orders it with "
                    "the other add-on tabs",
        default=False,
        update=_update_sidebar_tab_first,
    ) # type: ignore

    use_viewport_hud: bpy.props.BoolProperty(
        name="Viewport Controls",
        description="Draw the scene navigator and selection mode controls "
                    "in the 3D viewport instead of the sidebar",
        default=False,
        update=_update_use_viewport_hud,
    ) # type: ignore

    use_room_palette: bpy.props.BoolProperty(
        name="Room Tool Palette",
        description="Show the room tools - draw walls, hang doors and "
                    "windows, add a floor or ceiling - as a glyph strip "
                    "in the 3D viewport. The sidebar buttons keep working "
                    "either way",
        default=True,
        update=_update_use_viewport_hud,
    ) # type: ignore

    show_mode_names: bpy.props.BoolProperty(
        name="Selection Mode Names",
        description="Name every selection mode beside its icon. Off, the "
                    "modes are icons, named on hover, and only the mode in "
                    "use says its name",
        default=True,
        update=_update_use_viewport_hud,
    ) # type: ignore

    mode_bar_position: bpy.props.EnumProperty(
        name="Selection Modes",
        description="Where the row of selection modes (Cabinets, Bays, "
                    "Openings...) sits in the viewport. At the bottom it "
                    "keeps clear of the top row on a narrow window; hidden "
                    "leaves the view clear for a presentation",
        items=[('TOP', "Top", "Along the top of the viewport"),
               ('BOTTOM', "Bottom", "Along the bottom of the viewport"),
               ('HIDDEN', "Hidden", "Not shown; double-clicking a "
                                    "cabinet still steps through the modes")],
        default='TOP',
        update=_update_use_viewport_hud,
    ) # type: ignore

    viewport_controls_size: bpy.props.FloatProperty(
        name="Controls Size",
        description="Size of the controls drawn in the 3D viewport (panel "
                    "tabs, panels, selection modes, tool palette), on top "
                    "of Blender's Resolution Scale. Raise it when they read "
                    "small on a high resolution screen; Blender's own "
                    "menus are left as they are",
        default=1.0, min=0.5, max=3.0, soft_min=0.75, soft_max=2.0,
        step=10, precision=2, subtype='FACTOR',
        update=_update_use_viewport_hud,
    ) # type: ignore

    palette_expanded: bpy.props.BoolProperty(
        name="Expanded Tool Bar",
        description="Name every tool, head each group with a caption, and "
                    "give a tool's settings a row of their own instead of "
                    "a small corner. Costs viewport width, and is worth it "
                    "while the marks are still unfamiliar",
        default=False,
        update=_update_use_viewport_hud,
    ) # type: ignore


    # Not drawn: remembers the library panel's Show Model switch, which
    # sets it, so a new drawing starts the way the user last left it.
    show_appliance_models: bpy.props.BoolProperty(
        name="Show Appliance Models",
        description="Whether new drawings start with the 3D models on "
                    "their appliances showing",
        default=True,
    ) # type: ignore

    hide_2d_drawing_panels: bpy.props.BoolProperty(
        name="Hide 2D Drawing Panels",
        description="Hide the Layout Views, 2D Details, and Annotations ",
        default=False,
    ) # type: ignore

    wall_color: bpy.props.FloatVectorProperty(name="Wall Color",
                                   description="The color of walls",
                                   size=4,
                                   min=0,
                                   max=1,
                                   default=(0.252832,0.500434,0.735662,1.000000),
                                   subtype="COLOR") # type: ignore

    cabinet_color: bpy.props.FloatVectorProperty(name="Cabinet Color",
                                   description="The color of cabinets",
                                   size=4,
                                   min=0,
                                   max=1,
                                   default=(0.000000,0.500000,0.700000,0.300000),
                                   subtype="COLOR") # type: ignore    
    
    door_window_color: bpy.props.FloatVectorProperty(name="Door Window Color",
                                   description="The color of doors and windows",
                                   size=4,
                                   min=0,
                                   max=1,
                                   default=(0.000000,0.500000,0.700000,0.100000),
                                   subtype="COLOR") # type: ignore  
                                   
    annotation_color: bpy.props.FloatVectorProperty(name="Text Color",
                                description="The color of text",
                                size=4,
                                min=0,
                                max=1,
                                default=(0.000000, 0.000000, 0.000000, 1.000000),
                                subtype="COLOR") # type: ignore    
    
    annotation_highlight_color: bpy.props.FloatVectorProperty(name="Text Highlight Color",
                            description="The color of text when highlighted",
                            size=4,
                            min=0,
                            max=1,
                            default=(1.000000, 1.000000, 0.000000, 1.000000),
                            subtype="COLOR") # type: ignore  
    
    obstacle_color: bpy.props.FloatVectorProperty(name="Obstacle Color",
                            description="The default color of obstacles",
                            size=4,
                            min=0,
                            max=1,
                            default=(0.900000, 0.700000, 0.400000, 0.800000),
                            subtype="COLOR") # type: ignore  
    
    designer_name: bpy.props.StringProperty(
		name="Designer name",
        description="Enter the designer name you want to have appear on reports"
	)# type: ignore

    # Layout view defaults
    line_engine: bpy.props.EnumProperty(
        name="2D Line Engine",
        description="How newly generated 2D layout views draw their line work",
        items=[
            ('FREESTYLE', 'Freestyle',
             'Classic Freestyle lines. Only visible in the final render'),
            ('LINEART', 'Grease Pencil Line Art',
             'Grease Pencil Line Art strokes. Visible live in the viewport '
             'and much faster to render'),
            ('SEMANTIC', 'Vector Edges (Experimental)',
             'Export-time vector line generation from the model\'s own edges. '
             'Views render with Freestyle until an exporter consumes the '
             'vector line data'),
        ],
        default='FREESTYLE'
    )# type: ignore

    default_paper_size: bpy.props.EnumProperty(
        name="Default Paper Size",
        description="Default paper size for new layout views",
        items=[
            ('LETTER', 'Letter (8.5" x 11")', ''),
            ('LEGAL', 'Legal (8.5" x 14")', ''),
            ('TABLOID', 'Tabloid (11" x 17")', ''),
            ('A4', 'A4 (210 x 297mm)', ''),
            ('A3', 'A3 (297 x 420mm)', ''),
        ],
        default='LEGAL'
    )# type: ignore

    default_layout_scale: bpy.props.EnumProperty(
        name="Default Scale",
        description="Default drawing scale for new layout views",
        items=[
            ('3"=1\'', '3" = 1\'', 'Very detailed - 1:4'),
            ('1-1/2"=1\'', '1-1/2" = 1\'', '1:8'),
            ('1"=1\'', '1" = 1\'', '1:12'),
            ('3/4"=1\'', '3/4" = 1\'', '1:16'),
            ('1/2"=1\'', '1/2" = 1\'', '1:24'),
            ('3/8"=1\'', '3/8" = 1\'', '1:32'),
            ('1/4"=1\'', '1/4" = 1\'', '1:48 - Common for elevations'),
            ('3/16"=1\'', '3/16" = 1\'', '1:64'),
            ('1/8"=1\'', '1/8" = 1\'', '1:96 - Common for floor plans'),
            ('1/16"=1\'', '1/16" = 1\'', '1:192'),
            ('1:1', '1:1', 'Full size'),
            ('1:5', '1:5', 'Detail drawings'),
            ('1:10', '1:10', 'Detail drawings'),
            ('1:20', '1:20', 'Sections and elevations'),
            ('1:25', '1:25', 'Sections and elevations'),
            ('1:50', '1:50', 'Common for floor plans'),
            ('1:100', '1:100', 'Floor plans and site plans'),
            ('1:200', '1:200', 'Site plans'),
        ],
        default='1/4"=1\''
    )# type: ignore

    default_paper_landscape: bpy.props.BoolProperty(
        name="Default Landscape",
        description="Default orientation for new layout views",
        default=True
    )# type: ignore

    asset_libraries: bpy.props.CollectionProperty(
		type=hb_assets.HB_AssetLibraryEntry,
	)# type: ignore

    asset_libraries_index: bpy.props.IntProperty(
		name="Active Library Index",
		default=0,
	)# type: ignore

    def draw(self, context):
        layout = self.layout

        layout.prop(self, "sidebar_tab_first")
        layout.prop(self, "hide_2d_drawing_panels")

        # Viewport interface. Every one of these is off by default:
        # they add controls painted into the 3D viewport, and the
        # sidebar keeps working exactly the same either way.
        box = layout.box()
        box.label(text="Viewport Interface", icon='WINDOW')
        col = box.column(align=True)
        col.prop(self, "use_viewport_hud")
        sub = col.column(align=True)
        sub.enabled = self.use_viewport_hud
        sub.prop(self, "show_mode_names")
        sub.prop(self, "mode_bar_position")
        col.prop(self, "viewport_controls_size")
        col.prop(self, "use_room_palette")
        sub = col.column(align=True)
        sub.enabled = self.use_room_palette
        sub.prop(self, "palette_expanded")

        # Layout view defaults
        box = layout.box()
        box.label(text="Layout View Defaults", icon='RENDERLAYERS')
        col = box.column(align=True)
        col.prop(self, "line_engine")
        col.prop(self, "default_paper_size")
        col.prop(self, "default_layout_scale")
        col.prop(self, "default_paper_landscape")
        
        layout.separator()
        
        box = layout.box()
        box.label(text="Asset Libraries", icon='ASSET_MANAGER')
        row = box.row()
        row.template_list("HB_UL_asset_libraries", "", self, "asset_libraries", self, "asset_libraries_index", rows=3)
        col = row.column(align=True)
        col.operator("home_builder.add_asset_library", text="", icon='ADD')
        col.operator("home_builder.remove_asset_library", text="", icon='REMOVE')
        col.separator()
        col.operator("home_builder.refresh_asset_libraries", text="", icon='FILE_REFRESH')

        box = layout.box()
        box.label(text="Cabinet Pull Libraries", icon='TOOL_SETTINGS')
        row = box.row(align=True)
        row.operator("hb_face_frame.install_pull_library",
                     text="Install Pull Library...", icon='IMPORT')
        row.operator("hb_face_frame.open_pull_library_folder",
                     text="", icon='FILE_FOLDER')
        layout.prop(self, "wall_color")
        layout.prop(self, "cabinet_color")
        layout.prop(self, "door_window_color")
        layout.prop(self, "annotation_color")
        layout.prop(self, "annotation_highlight_color")
        layout.prop(self, "obstacle_color")              

def register():
    hb_assets.register()
    bpy.utils.register_class(Home_Builder_AddonPreferences)

    hb_props.register()
    hb_project.register()
    hb_house.register()
    hb_rooms.register()
    hb_roofs.register()
    hb_walk.register()
    hb_roof_edit.register()
    hb_stair_edit.register()
    hb_room_pick.register()
    hb_framing.register()
    hb_backdrop.register()
    hb_foundation.register()
    hb_assemblies.register()
    hb_skylights.register()
    hb_fireplaces.register()
    hb_bays.register()
    hb_lighting.register()
    hb_furnishings.register()
    hb_stairs.register()
    hb_cutaway.register()
    hb_snap_engine.register()
    hb_props_obstacles.register()
    ops_obstacles.register()
    walls.register()
    wall_handles.register()
    layouts.register()
    rooms.register()
    details.register()
    doors_windows.register()
    export.register()
    ops_stairs.register()
    ops_members.register()
    ops_furnish.register()
    layout_lock.register()
    scene_navigator.register()
    viewport_hud.register()
    room_palette.register()
    measure_tool.register()      # after the palette: it fills its registries
    ops_room_dressing.register()  # same: registers the lights option form
    library_panel.register()
    options_panel.register()
    appliance_panel_tab.register()   # adds the inspector's appliance page
    house_panel_tab.register()       # after the navigator: it adds a tab
    tool_session.register()          # same
    selected_tab.register()          # same
    selected_pages.register()
    all_actions.register()
    thumb_picker.register()
    style_editor.register()
    room_dim_overlay.register()
    elevation_mode.register()       # after the HUD: it adds a View toggle
    drawings.register()             # after the elevation: it draws with it
    wall_baseboard.register()
    ops_general.register()
    cabinet_clipboard.register()
    ops_surfaces.register()
    ops.register()
    view3d_sidebar.register()
    try:
        _apply_sidebar_tab_first()
    except Exception as e:
        print(f"Home Builder: sidebar tab pin init skipped: {e}")
    menu_apend.register()
    menus.register()
    closets.register()
    face_frame.register()
    frameless.register()
    wood_hoods.register()
    door_window_geo.register()
    appliance_geo.register()
    cabinet_groups.register()
    part_edges.register()
    recessed.register()
    molding.register()
    # catalog.register()
    # Last of the viewport drawing: the panels go over the on-model
    # annotations registered above, and the HUD's hover chip over the
    # tool strip and panels drawn after the HUD itself.
    viewport_hud.raise_panels()

    hb_assets.ensure_asset_libraries()

    bpy.app.handlers.load_post.append(load_file_post)

    # Load driver functions on first enable
    import inspect
    from . import hb_driver_functions
    for name, obj in inspect.getmembers(hb_driver_functions):
        if name not in bpy.app.driver_namespace:
            bpy.app.driver_namespace[name] = obj

def unregister():
    bpy.utils.unregister_class(Home_Builder_AddonPreferences)

    hb_props.unregister()
    hb_walk.unregister()
    hb_stair_edit.unregister()
    hb_roof_edit.unregister()
    hb_cutaway.unregister()
    hb_stairs.unregister()
    hb_furnishings.unregister()
    hb_lighting.unregister()
    hb_bays.unregister()
    hb_fireplaces.unregister()
    hb_skylights.unregister()
    hb_assemblies.unregister()
    hb_foundation.unregister()
    hb_backdrop.unregister()
    hb_framing.unregister()
    hb_room_pick.unregister()
    hb_roofs.unregister()
    hb_rooms.unregister()
    hb_house.unregister()
    hb_project.unregister()
    hb_snap_engine.unregister()
    hb_props_obstacles.unregister()
    ops_obstacles.unregister()
    all_actions.unregister()
    selected_pages.unregister()
    selected_tab.unregister()
    tool_session.unregister()
    wall_handles.unregister()
    walls.unregister()
    layouts.unregister()
    rooms.unregister()
    details.unregister()
    doors_windows.unregister()
    export.unregister()
    style_editor.unregister()
    thumb_picker.unregister()
    house_panel_tab.unregister()       # before the navigator: empties its tab
    appliance_panel_tab.unregister()   # removes the inspector's appliance page
    options_panel.unregister()
    library_panel.unregister()
    ops_room_dressing.unregister()
    measure_tool.unregister()    # before the palette, to empty its registries
    room_palette.unregister()
    scene_navigator.unregister()
    viewport_hud.unregister()
    layout_lock.unregister()
    drawings.unregister()
    elevation_mode.unregister()
    room_dim_overlay.unregister()
    wall_baseboard.unregister()
    ops_furnish.unregister()
    ops_members.unregister()
    ops_stairs.unregister()
    ops_surfaces.unregister()
    cabinet_clipboard.unregister()
    ops_general.unregister()
    ops.unregister()
    view3d_sidebar.unregister()
    menu_apend.unregister()
    menus.unregister()
    # catalog.unregister()
    closets.unregister()
    molding.unregister()
    recessed.unregister()
    part_edges.unregister()
    cabinet_groups.unregister()
    appliance_geo.unregister()
    door_window_geo.unregister()
    wood_hoods.unregister()
    face_frame.unregister()
    frameless.unregister()
    hb_assets.unregister()

    bpy.app.handlers.load_post.remove(load_file_post)

if __name__ == '__main__':
    register()    