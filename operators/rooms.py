import bpy
from .. import hb_utils
from .. import hb_project
from ..units import copy_unit_settings

# =============================================================================
# ROOM MANAGEMENT OPERATORS
# =============================================================================

# Called with each room Create Room makes, once it is set up and still
# empty, so an add-on built on this one can finish it.
ROOM_CREATED_HOOKS = []


class home_builder_OT_create_room(bpy.types.Operator):
    bl_idname = "home_builder.create_room"
    bl_label = "Create Room"
    bl_description = "Create a new room scene"
    bl_options = {'UNDO'}
    
    room_name: bpy.props.StringProperty(
        name="Room Name",
        description="Name for the new room",
        default="Room"
    )  # type: ignore
    
    def invoke(self, context, event):
        # Generate default name based on existing rooms
        existing_rooms = [s for s in bpy.data.scenes if s.get('IS_ROOM_SCENE')]
        self.room_name = f"Room {len(existing_rooms) + 1}"
        return context.window_manager.invoke_props_dialog(self)
    
    def draw(self, context):
        layout = self.layout
        layout.prop(self, "room_name")
    
    def execute(self, context):
        # Store original scene settings
        original_scene = context.scene
        
        # Store unit settings
        unit_system = original_scene.unit_settings.system
        unit_scale = original_scene.unit_settings.scale_length
        unit_length = original_scene.unit_settings.length_unit
        
        # Store tool settings (snapping)
        tool_settings = context.tool_settings
        snap_elements = set(tool_settings.snap_elements)
        use_snap = tool_settings.use_snap
        snap_target = tool_settings.snap_target
        use_snap_grid_absolute = tool_settings.use_snap_grid_absolute
        use_snap_align_rotation = tool_settings.use_snap_align_rotation
        use_snap_backface_culling = tool_settings.use_snap_backface_culling
        
        # Store the active product library so the new room keeps it
        product_tab = original_scene.home_builder.product_tab

        # Create new scene
        new_scene = bpy.data.scenes.new(self.room_name)
        new_scene['IS_ROOM_SCENE'] = True
        new_scene.home_builder.product_tab = product_tab

        # Carry the project-wide drawer standard into the new room: the
        # face-frame Top Drawer Opening Height is kept uniform across
        # rooms (its update callback syncs edits between existing
        # scenes), so a room created AFTER the dealer changed it must
        # seed from the live value rather than the property default.
        try:
            new_scene.hb_face_frame.top_drawer_opening_height = (
                original_scene.hb_face_frame.top_drawer_opening_height)
        except Exception:
            pass

        # A new room shows appliance models the way the drawing does.
        if not original_scene.home_builder.show_appliance_models:
            new_scene.home_builder['show_appliance_models'] = False

        # Save view state of original scene if it's a room
        if hb_utils.is_room_scene(original_scene):
            hb_utils.save_view_state(original_scene)
        
        # Switch to new scene
        context.window.scene = new_scene
        
        # Copy unit settings
        new_scene.unit_settings.system = unit_system
        new_scene.unit_settings.scale_length = unit_scale
        new_scene.unit_settings.length_unit = unit_length
        
        # Copy snap settings
        new_tool_settings = context.tool_settings
        new_tool_settings.snap_elements = snap_elements
        new_tool_settings.use_snap = use_snap
        new_tool_settings.snap_target = snap_target
        new_tool_settings.use_snap_grid_absolute = use_snap_grid_absolute
        new_tool_settings.use_snap_align_rotation = use_snap_align_rotation
        new_tool_settings.use_snap_backface_culling = use_snap_backface_culling
        
        # A new room opens looking straight down. The plan is the first
        # thing drawn in it and the empty scene has nothing to frame, so
        # carrying over the previous room's angle and zoom is never
        # useful. Save it as the room's view state so leaving and coming
        # back lands on the plan again.
        hb_utils.set_plan_view()
        hb_utils.save_view_state(new_scene)

        # Mark original scene as room if not already marked and not a layout
        if not original_scene.get('IS_LAYOUT_VIEW') and not original_scene.get('IS_ROOM_SCENE'):
            original_scene['IS_ROOM_SCENE'] = True
        # Created from a 2D page, the first room is not the scene that
        # was open, but it still has to be marked or anything that walks
        # the marked rooms leaves it out. The first room is the main
        # scene.
        for scene in bpy.data.scenes:
            if (scene.get('IS_MAIN_SCENE') and scene is not new_scene
                    and not scene.get('IS_ROOM_SCENE')
                    and hb_utils.is_room_scene(scene)):
                scene['IS_ROOM_SCENE'] = True
        
        for hook in list(ROOM_CREATED_HOOKS):
            try:
                hook(new_scene)
            except Exception as exc:
                print(f"Home Builder: room hook failed: {exc}")

        self.report({'INFO'}, f"Created room: {self.room_name}")
        return {'FINISHED'}


class home_builder_OT_switch_room(bpy.types.Operator):
    bl_idname = "home_builder.switch_room"
    bl_label = "Switch Room"
    bl_description = "Switch to a different room scene"
    bl_options = {'UNDO'}
    
    scene_name: bpy.props.StringProperty(name="Scene Name")  # type: ignore
    
    def execute(self, context):
        if self.scene_name in bpy.data.scenes:
            # Save current view state if in a room scene
            current_scene = context.scene
            if hb_utils.is_room_scene(current_scene):
                hb_utils.save_view_state(current_scene)
            
            # Switch to target scene
            target_scene = bpy.data.scenes[self.scene_name]
            context.window.scene = target_scene
            
            # Restore view state for the target room
            if hb_utils.is_room_scene(target_scene):
                hb_utils.restore_view_state(target_scene)
            
            self.report({'INFO'}, f"Switched to: {self.scene_name}")
        else:
            self.report({'WARNING'}, f"Scene not found: {self.scene_name}")
        return {'FINISHED'}


class home_builder_OT_delete_room(bpy.types.Operator):
    bl_idname = "home_builder.delete_room"
    bl_label = "Delete Room"
    bl_description = "Delete a room scene"
    bl_options = {'UNDO'}
    
    scene_name: bpy.props.StringProperty(name="Scene Name")  # type: ignore
    
    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)
    
    def execute(self, context):
        if self.scene_name not in bpy.data.scenes:
            self.report({'WARNING'}, f"Scene not found: {self.scene_name}")
            return {'CANCELLED'}
        
        scene_to_delete = bpy.data.scenes[self.scene_name]
        
        # Don't allow deleting the last room
        room_scenes = [s for s in bpy.data.scenes if s.get('IS_ROOM_SCENE') or (not s.get('IS_LAYOUT_VIEW'))]
        if len(room_scenes) <= 1:
            self.report({'WARNING'}, "Cannot delete the last room")
            return {'CANCELLED'}
        
        # If deleting current scene, switch to another first
        if context.scene == scene_to_delete:
            for scene in bpy.data.scenes:
                if scene != scene_to_delete and not scene.get('IS_LAYOUT_VIEW'):
                    context.window.scene = scene
                    break
        
        was_main = scene_to_delete.get('IS_MAIN_SCENE', False)
        scene_name = scene_to_delete.name

        # Project-level data lives on the main scene. Hand it off to the
        # scene taking over as main BEFORE deleting, or it is lost with
        # the scene.
        if was_main:
            candidates = [s for s in hb_project.get_room_scenes()
                          if s != scene_to_delete]
            if not candidates:
                candidates = [s for s in bpy.data.scenes if s != scene_to_delete]
            if candidates:
                hb_project.migrate_project_data(scene_to_delete, candidates[0])
                hb_project.set_main_scene(candidates[0])

        bpy.data.scenes.remove(scene_to_delete)

        # Re-tag a main scene if we just deleted it
        if was_main:
            hb_project.ensure_main_scene(context)
        
        self.report({'INFO'}, f"Deleted room: {scene_name}")
        return {'FINISHED'}


# Called as fn(context, room_scene, old_name) after a room is renamed, for
# add-ons that keep things under the room's name.
ROOM_RENAMED_HOOKS = []


class home_builder_OT_rename_room(bpy.types.Operator):
    bl_idname = "home_builder.rename_room"
    bl_label = "Rename Room"
    bl_description = "Rename a room"
    bl_options = {'UNDO'}

    scene_name: bpy.props.StringProperty(
        name="Scene Name",
        description="Room scene to rename; empty means the current scene",
        default=""
    )  # type: ignore

    new_name: bpy.props.StringProperty(
        name="New Name",
        description="New name for the room"
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        return not context.scene.get('IS_LAYOUT_VIEW')

    def _target(self, context):
        return bpy.data.scenes.get(self.scene_name) or context.scene

    def invoke(self, context, event):
        self.new_name = self._target(context).name
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "new_name")

    def execute(self, context):
        target = self._target(context)
        if target is None:
            self.report({'WARNING'}, "Room scene not found")
            return {'CANCELLED'}
        if target.get('IS_LAYOUT_VIEW') or target.get('IS_DETAIL_VIEW'):
            self.report({'WARNING'}, "Cannot rename a layout or detail view")
            return {'CANCELLED'}
        old_name = target.name
        new_name = self.new_name.strip()
        if not new_name or new_name == old_name:
            return {'CANCELLED'}
        target.name = new_name
        hb = getattr(target, 'home_builder', None)
        if hb is not None and getattr(hb, 'room_name', '') == old_name:
            hb.room_name = target.name
        for hook in list(ROOM_RENAMED_HOOKS):
            try:
                hook(context, target, old_name)
            except Exception:
                import traceback
                traceback.print_exc()
        self.report({'INFO'}, f"Renamed '{old_name}' to '{target.name}'")
        return {'FINISHED'}


class home_builder_OT_duplicate_room(bpy.types.Operator):
    bl_idname = "home_builder.duplicate_room"
    bl_label = "Duplicate Room"
    bl_description = "Duplicate the current room scene"
    bl_options = {'UNDO'}
    
    new_name: bpy.props.StringProperty(
        name="New Name",
        description="Name for the duplicated room"
    )  # type: ignore
    
    @classmethod
    def poll(cls, context):
        # A house scene or a room view shares its objects with the house;
        # a full copy would duplicate the house's walls and cabinets
        if context.scene.get('IS_HOUSE_SCENE') or context.scene.get('IS_ROOM_VIEW'):
            return False
        return not context.scene.get('IS_LAYOUT_VIEW')

    def invoke(self, context, event):
        self.new_name = context.scene.name + " Copy"
        return context.window_manager.invoke_props_dialog(self)
    
    def draw(self, context):
        layout = self.layout
        layout.prop(self, "new_name")
    
    def execute(self, context):
        original_scene = context.scene
        
        # FULL_COPY makes a deep, single-user copy of every object and its
        # data. A plain Scene.copy() only *links* the objects, so edits in the
        # duplicate would silently mutate the source room.
        if hb_utils.is_room_scene(original_scene):
            hb_utils.save_view_state(original_scene)

        before = set(bpy.data.scenes)
        bpy.ops.scene.new(type='FULL_COPY')
        new_scene = context.window.scene
        if new_scene in before:
            created = [s for s in bpy.data.scenes if s not in before]
            if created:
                new_scene = created[0]
                context.window.scene = new_scene

        new_scene.name = self.new_name

        # Force the copy to be a plain room; never inherit source scene roles.
        new_scene['IS_ROOM_SCENE'] = True
        for flag in ('IS_MAIN_SCENE', 'IS_LAYOUT_VIEW',
                     'IS_DETAIL_VIEW', 'IS_CROWN_DETAIL'):
            if new_scene.get(flag) is not None:
                del new_scene[flag]

        # Fall back to the new scene name downstream instead of showing the
        # source room's label.
        new_scene.home_builder.room_name = ""

        # Drop the duplicate at the end of the room list.
        other_rooms = [s for s in bpy.data.scenes
                       if s is not new_scene
                       and not s.get('IS_LAYOUT_VIEW')
                       and not s.get('IS_DETAIL_VIEW')]
        orders = [s.home_builder.sort_order for s in other_rooms]
        new_scene.home_builder.sort_order = (max(orders) + 1) if orders else 0

        self.report({'INFO'}, f"Duplicated room as: {new_scene.name}")
        return {'FINISHED'}


class home_builder_OT_move_room_scene(bpy.types.Operator):
    """Move room scene up or down in the list"""
    bl_idname = "home_builder.move_room_scene"
    bl_label = "Move Room Scene"
    bl_description = "Move room scene up or down in the list"
    bl_options = {'UNDO'}
    
    move_up: bpy.props.BoolProperty(name="Move Up") # type: ignore

    def ensure_sort_orders_initialized(self, room_scenes):
        """Make sure all scenes have unique sort_order values."""
        orders = [s.home_builder.sort_order for s in room_scenes]
        if len(set(orders)) != len(orders):
            # Any duplicate makes a neighbor swap invisible (two equal
            # values swap to the same list). Re-sequence in the currently
            # displayed order (sort_order, then name -- matching the UI's
            # stable sort) so normalizing never reshuffles the list.
            displayed = sorted(room_scenes,
                               key=lambda s: (s.home_builder.sort_order, s.name))
            for i, scene in enumerate(displayed):
                scene.home_builder.sort_order = i

    def execute(self, context):
        # Get room scenes (not layout or detail views)
        room_scenes = [s for s in bpy.data.scenes 
                      if not s.get('IS_LAYOUT_VIEW') and not s.get('IS_DETAIL_VIEW')]
        
        if len(room_scenes) < 2:
            return {'CANCELLED'}
        
        # Ensure sort orders are initialized
        self.ensure_sort_orders_initialized(room_scenes)
        
        # Sort by sort_order
        room_scenes = sorted(room_scenes, key=lambda s: s.home_builder.sort_order)
        
        scene = context.scene
        
        # Check if current scene is a room scene
        if scene not in room_scenes:
            return {'CANCELLED'}
        
        idx = room_scenes.index(scene)
        
        # Check boundaries
        if idx == 0 and self.move_up:
            return {'CANCELLED'}
        if idx == len(room_scenes) - 1 and not self.move_up:
            return {'CANCELLED'}
        
        # Get neighbor scene
        if self.move_up:
            neighbor = room_scenes[idx - 1]
        else:
            neighbor = room_scenes[idx + 1]
        
        # Swap sort_order values
        scene.home_builder.sort_order, neighbor.home_builder.sort_order = \
            neighbor.home_builder.sort_order, scene.home_builder.sort_order
        
        return {'FINISHED'}




# =============================================================================
# ROOM LINKING
# =============================================================================

# Beyond the shared product roots, these also stand in a room in their
# own right rather than as part of a wall or a cabinet.
_EXTRA_PRODUCT_TAGS = (
    'IS_FRAMELESS_PRODUCT_CAGE',
    'IS_FACE_FRAME_PRODUCT_CAGE',
    'IS_OBSTACLE',
)


def is_2d_annotation(obj):
    """True for 2D drawing furniture -- dimensions, labels, elevation
    fills.

    These are created in the room scene and parented to the wall or the
    cabinet they annotate, so they ride along with any walk of a room's
    geometry. They belong to the drawings, not to the room, and a room
    borrowing this one must never receive them: the borrower would draw
    the source room's dimension lines and labels floating in 3D.
    """
    return bool(obj.get('IS_2D_ANNOTATION'))


def _under_2d_annotation(obj):
    """True for an annotation or anything hanging off one.

    The walk that sorts a room skips an annotation's whole subtree, so
    this is the matching test for objects already sorted into a
    collection -- a leader line under a dimension carries no tag of its
    own, and evicting the dimension while leaving its parts behind would
    keep half the annotation in the room.
    """
    while obj is not None:
        if is_2d_annotation(obj):
            return True
        obj = obj.parent
    return False


def organize_room_collections(scene):
    """
    Organize a room scene's objects into sub-collections by type.
    Creates: '{SceneName} - Walls', '{SceneName} - Lights', '{SceneName} - Products'
    Returns dict with keys 'walls', 'lights', 'products' mapping to collections.
    """
    name = scene.name
    
    # Collection names
    col_names = {
        'walls': f"{name} - Walls",
        'lights': f"{name} - Lights",
        'products': f"{name} - Products",
    }
    
    # Create or get sub-collections
    collections = {}
    for key, col_name in col_names.items():
        if col_name in bpy.data.collections:
            collections[key] = bpy.data.collections[col_name]
        else:
            col = bpy.data.collections.new(col_name)
            scene.collection.children.link(col)
            collections[key] = col
    
    # Gather top-level objects by category
    # We identify "root" objects and move them + all children
    
    wall_roots = set()
    light_objects = set()
    product_roots = set()
    floor_objects = set()
    
    for obj in scene.objects:
        if is_2d_annotation(obj):
            continue
        if obj.get('IS_WALL_BP'):
            wall_roots.add(obj)
        elif obj.get('IS_ROOM_LIGHT'):
            light_objects.add(obj)
        elif hb_utils.is_product_root(obj, _EXTRA_PRODUCT_TAGS):
            product_roots.add(obj)
        elif obj.get('IS_FLOOR_BP'):
            floor_objects.add(obj)
        elif obj.get('IS_ENTRY_DOOR_BP') or obj.get('IS_WINDOW_BP'):
            # Doors/windows on walls - treat as wall category
            wall_roots.add(obj)
    
    def get_all_children(obj, stop_at_products=False):
        """Recursively get all children of an object.

        ``stop_at_products`` cuts the walk where a placed product begins.
        A cabinet is PARENTED to the wall it stands against, so a plain
        walk of a wall's children swallows every cabinet on it -- which
        is why switching a linked room's walls off used to take its
        cabinets with them."""
        children = set()
        for child in obj.children:
            if stop_at_products and hb_utils.is_product_root(
                    child, _EXTRA_PRODUCT_TAGS):
                continue
            # A dimension hangs off the cabinet it measures, so the walk
            # reaches it the same way it reaches a door. Skip the whole
            # subtree: anything under an annotation is its own scaffolding
            # (leader lines, elevation fills), not room geometry.
            if is_2d_annotation(child):
                continue
            children.add(child)
            children.update(get_all_children(child, stop_at_products))
        return children
    
    def move_to_collection(objects, target_col):
        """Move objects to target collection, removing from the others.

        An object left linked in a category it no longer belongs to keeps
        showing when that category is switched off; unlinking here also
        repairs rooms organised before products were sorted correctly."""
        managed = [c for c in collections.values() if c is not target_col]
        for obj in objects:
            for col in managed:
                if obj.name in col.objects:
                    col.objects.unlink(obj)
            # Skip if already in target
            if obj.name in target_col.objects:
                continue
            # Link to target
            target_col.objects.link(obj)
            # Unlink from scene collection (but not from other sub-collections)
            if obj.name in scene.collection.objects:
                scene.collection.objects.unlink(obj)
    
    # Move walls + their children (exclude GeoNodeCage objects)
    # The walk stops at any product standing on the wall; those are
    # gathered below into their own category.
    wall_objects = set()
    for root in wall_roots:
        wall_objects.add(root)
        wall_objects.update(get_all_children(root, stop_at_products=True))
    wall_objects = {obj for obj in wall_objects if not obj.get('IS_GEONODE_CAGE')}
    move_to_collection(wall_objects, collections['walls'])
    
    # Move lights
    move_to_collection(light_objects, collections['lights'])
    # Migrate lights from old-style "Room Lights" collection if it exists
    for old_col_name in ["Room Lights", f"{name} - Lights"]:
        if old_col_name in bpy.data.collections and old_col_name != col_names['lights']:
            old_light_col = bpy.data.collections[old_col_name]
            for obj in list(old_light_col.objects):
                if obj not in light_objects:
                    light_objects.add(obj)
                    if obj.name not in collections['lights'].objects:
                        collections['lights'].objects.link(obj)
                if obj.name in old_light_col.objects:
                    old_light_col.objects.unlink(obj)
            # Remove old collection if empty
            if len(old_light_col.objects) == 0:
                if old_light_col.name in scene.collection.children:
                    scene.collection.children.unlink(old_light_col)
                bpy.data.collections.remove(old_light_col)
    
    # Move products + their children (cabinets, obstacles, floors)
    # Exclude GeoNodeCage objects (invisible parametric control objects)
    product_objects = set()
    for root in product_roots:
        product_objects.add(root)
        product_objects.update(get_all_children(root))
    for obj in floor_objects:
        product_objects.add(obj)
        product_objects.update(get_all_children(obj))
    product_objects = {obj for obj in product_objects if not obj.get('IS_GEONODE_CAGE')}
    move_to_collection(product_objects, collections['products'])

    # Evict annotations sorted in by earlier versions. move_to_collection
    # only unlinks what it is moving, so a room organised before the walk
    # skipped them keeps its dimensions inside Products -- and a room
    # borrowing that category still gets them. Relink to the scene BEFORE
    # unlinking: a category collection is often an object's only link,
    # and unlinking it first would drop the object out of the file.
    for col in collections.values():
        for obj in list(col.objects):
            if not _under_2d_annotation(obj):
                continue
            if obj.name not in scene.collection.objects:
                scene.collection.objects.link(obj)
            col.objects.unlink(obj)

    return collections


LINKED_CATEGORY_MAP = {
    'walls': ('LINKED_INCLUDE_WALLS', "Walls"),
    'lights': ('LINKED_INCLUDE_LIGHTS', "Lights"),
    'products': ('LINKED_INCLUDE_PRODUCTS', "Products"),
}


def _hide_link_collection(source_scene, link_col):
    """A link collection is scaffolding for the rooms borrowing this one;
    it should not draw a second copy of the room in the room itself."""
    for view_layer in source_scene.view_layers:
        for layer_col in view_layer.layer_collection.children:
            if layer_col.name == link_col.name:
                layer_col.exclude = True


def refresh_linked_room(linked_obj):
    """Re-sort the source room and bring the instance back in step.

    Every object a product builds is linked to the scene's own root
    collection (see hb_types), so a cabinet rebuilt after the room was
    linked drops its new parts outside '<Room> - Products' -- the
    borrowing room then shows the cabinet with pieces missing. Sorting
    the room again picks up those parts, along with any product placed
    since, and re-linking each category the instance is set to include
    covers a sub-collection that went missing in between.

    Returns (True, message) or (False, message).
    """
    room_name = linked_obj.get('LINKED_ROOM_SOURCE', '')
    source_scene = bpy.data.scenes.get(room_name)
    if source_scene is None:
        return False, f"Source room '{room_name}' no longer exists"

    sub_collections = organize_room_collections(source_scene)

    from .. import hb_cutaway
    hb_cutaway.show_source(linked_obj)
    link_col = linked_obj.instance_collection
    if link_col is None:
        link_col_name = f"{room_name} - Link"
        link_col = bpy.data.collections.get(link_col_name)
        if link_col is None:
            link_col = bpy.data.collections.new(link_col_name)
        linked_obj.instance_collection = link_col

    if link_col.name not in source_scene.collection.children:
        source_scene.collection.children.link(link_col)
    _hide_link_collection(source_scene, link_col)

    for cat_key, (prop_key, _label) in LINKED_CATEGORY_MAP.items():
        sub_col = sub_collections[cat_key]
        included = linked_obj.get(prop_key, True)
        if included and sub_col.name not in link_col.children:
            link_col.children.link(sub_col)
        elif not included and sub_col.name in link_col.children:
            link_col.children.unlink(sub_col)

    return True, f"Refreshed '{room_name}'"


class home_builder_OT_refresh_linked_rooms(bpy.types.Operator):
    bl_idname = "home_builder.refresh_linked_rooms"
    bl_label = "Refresh Linked Rooms"
    bl_description = ("Bring the linked rooms up to date with any cabinets "
                      "added or changed since they were linked")
    bl_options = {'UNDO'}

    object_name: bpy.props.StringProperty(
        name="Object Name",
        description="Linked room to refresh; empty refreshes every linked "
                    "room in this scene",
        default=""
    )  # type: ignore

    def execute(self, context):
        if self.object_name:
            obj = context.scene.objects.get(self.object_name)
            targets = [obj] if obj and obj.get('IS_LINKED_ROOM') else []
        else:
            targets = [obj for obj in context.scene.objects
                       if obj.get('IS_LINKED_ROOM')]

        if not targets:
            self.report({'WARNING'}, "No linked rooms in this room")
            return {'CANCELLED'}

        refreshed = 0
        problems = []
        for obj in targets:
            ok, message = refresh_linked_room(obj)
            if ok:
                refreshed += 1
            else:
                problems.append(message)

        context.view_layer.update()

        for message in problems:
            self.report({'WARNING'}, message)
        if refreshed:
            self.report({'INFO'}, f"Refreshed {refreshed} linked room(s)")
        elif not problems:
            self.report({'INFO'}, "Nothing to refresh")
        return {'FINISHED'}


class home_builder_OT_toggle_link_room(bpy.types.Operator):
    bl_idname = "home_builder.toggle_link_room"
    bl_label = "Toggle Link Room"
    bl_description = "Link or unlink a room in the current scene"
    bl_options = {'UNDO'}
    
    scene_name: bpy.props.StringProperty(name="Scene Name")  # type: ignore
    
    def execute(self, context):
        source_scene = bpy.data.scenes.get(self.scene_name)
        if not source_scene:
            self.report({'WARNING'}, f"Scene '{self.scene_name}' not found")
            return {'CANCELLED'}
        
        target_scene = context.scene
        room_name = source_scene.name
        
        # Check if already linked — if so, unlink
        for obj in target_scene.objects:
            if obj.get('IS_LINKED_ROOM') and obj.get('LINKED_ROOM_SOURCE') == room_name:
                bpy.ops.home_builder.unlink_room(object_name=obj.name)
                return {'FINISHED'}
        
        # Not linked yet — link it
        # Step 1: Organize source scene into sub-collections
        sub_collections = organize_room_collections(source_scene)
        
        # Step 2: Create a link collection with all categories
        link_col_name = f"{room_name} - Link"
        
        # Remove old link collection if it exists
        if link_col_name in bpy.data.collections:
            old_col = bpy.data.collections[link_col_name]
            for child in list(old_col.children):
                old_col.children.unlink(child)
            bpy.data.collections.remove(old_col)
        
        link_col = bpy.data.collections.new(link_col_name)
        
        # Link all sub-collections by default
        link_col.children.link(sub_collections['walls'])
        link_col.children.link(sub_collections['lights'])
        link_col.children.link(sub_collections['products'])
        
        # Link the link collection into the source scene
        if link_col.name not in source_scene.collection.children:
            source_scene.collection.children.link(link_col)
        
        # Hide the link collection in the source scene viewport
        for layer_col in source_scene.view_layers[0].layer_collection.children:
            if layer_col.name == link_col_name:
                layer_col.exclude = True
                break
        
        # Step 3: Create collection instance empty in the target scene
        empty = bpy.data.objects.new(f"Linked: {room_name}", None)
        empty.instance_type = 'COLLECTION'
        empty.instance_collection = link_col
        empty.empty_display_size = 0.5
        empty.empty_display_type = 'PLAIN_AXES'
        
        # Mark with custom properties
        empty['IS_LINKED_ROOM'] = True
        empty['LINKED_ROOM_SOURCE'] = room_name
        empty['LINKED_INCLUDE_WALLS'] = True
        empty['LINKED_INCLUDE_LIGHTS'] = True
        empty['LINKED_INCLUDE_PRODUCTS'] = True
        
        # Default display color (light gray with transparency)
        empty.color = (0.5, 0.5, 0.5, 0.6)
        
        target_scene.collection.objects.link(empty)
        
        self.report({'INFO'}, f"Linked '{room_name}' into '{target_scene.name}'")
        return {'FINISHED'}


class home_builder_OT_toggle_linked_room_category(bpy.types.Operator):
    bl_idname = "home_builder.toggle_linked_room_category"
    bl_label = "Toggle Linked Category"
    bl_description = "Toggle whether a category is included in the linked room"
    bl_options = {'UNDO'}
    
    object_name: bpy.props.StringProperty(name="Object Name")  # type: ignore
    category: bpy.props.StringProperty(name="Category")  # type: ignore
    
    def execute(self, context):
        obj = context.scene.objects.get(self.object_name)
        if not obj or not obj.get('IS_LINKED_ROOM'):
            self.report({'WARNING'}, "Linked room not found")
            return {'CANCELLED'}
        
        room_name = obj.get('LINKED_ROOM_SOURCE')
        from .. import hb_cutaway
        hb_cutaway.show_source(obj)
        link_col = obj.instance_collection
        if not link_col:
            self.report({'WARNING'}, "Link collection not found")
            return {'CANCELLED'}
        
        if self.category not in LINKED_CATEGORY_MAP:
            return {'CANCELLED'}

        prop_key, label = LINKED_CATEGORY_MAP[self.category]
        col_name = f"{room_name} - {label}"
        sub_col = bpy.data.collections.get(col_name)
        if not sub_col:
            self.report({'WARNING'}, f"Collection '{col_name}' not found")
            return {'CANCELLED'}
        
        # Toggle
        currently_included = obj.get(prop_key, True)
        
        if currently_included:
            # Remove from link collection
            if sub_col.name in link_col.children:
                link_col.children.unlink(sub_col)
            obj[prop_key] = False
        else:
            # Add to link collection
            if sub_col.name not in link_col.children:
                link_col.children.link(sub_col)
            obj[prop_key] = True
        
        # Force viewport update
        context.view_layer.update()
        
        return {'FINISHED'}


class home_builder_OT_unlink_room(bpy.types.Operator):
    bl_idname = "home_builder.unlink_room"
    bl_label = "Unlink Room"
    bl_description = "Remove a linked room from the current scene"
    bl_options = {'UNDO'}
    
    object_name: bpy.props.StringProperty(name="Object Name")  # type: ignore
    
    def execute(self, context):
        obj = context.scene.objects.get(self.object_name)
        if not obj or not obj.get('IS_LINKED_ROOM'):
            self.report({'WARNING'}, "Linked room not found")
            return {'CANCELLED'}
        
        room_name = obj.get('LINKED_ROOM_SOURCE', 'Unknown')
        
        # Clean up the link collection
        from .. import hb_cutaway
        hb_cutaway.show_source(obj)
        link_col = obj.instance_collection
        if link_col:
            # Unlink children (don't delete the sub-collections)
            for child in list(link_col.children):
                link_col.children.unlink(child)
            
            # Remove from source scene if linked there
            source_scene = bpy.data.scenes.get(room_name)
            if source_scene and link_col.name in source_scene.collection.children:
                source_scene.collection.children.unlink(link_col)
            
            bpy.data.collections.remove(link_col)
        
        # Remove the empty
        bpy.data.objects.remove(obj, do_unlink=True)
        
        self.report({'INFO'}, f"Unlinked '{room_name}'")
        return {'FINISHED'}



# =============================================================================
# SPLIT OFF TO NEW ROOM
# =============================================================================

def _scene_collection_tree(scene):
    """The scene's root collection and every collection under it."""
    found = []
    stack = [scene.collection]
    while stack:
        col = stack.pop()
        if col in found:
            continue
        found.append(col)
        stack.extend(col.children)
    return found


def _is_room_product(obj):
    return (hb_utils.is_product_root(obj, _EXTRA_PRODUCT_TAGS)
            or bool(obj.get('IS_CAGE_GROUP')))


def _wall_of(obj):
    """The wall an object stands on, or None."""
    cur = obj.parent
    while cur is not None:
        if cur.get('IS_WALL_BP'):
            return cur
        cur = cur.parent
    return None


def _product_unit(obj):
    """The topmost product an object belongs to, below any wall: a
    cabinet, or the cabinet group holding it. None for walls and for
    anything that is not part of a product."""
    unit = None
    cur = obj
    while cur is not None and not cur.get('IS_WALL_BP'):
        if _is_room_product(cur):
            unit = cur
        cur = cur.parent
    return unit


def _wall_products(wall):
    """Products standing on a wall (its direct product children)."""
    return [c for c in wall.children if _is_room_product(c)]


def _descendants(obj):
    out = []
    stack = list(obj.children)
    while stack:
        child = stack.pop()
        out.append(child)
        stack.extend(child.children)
    return out


def _wall_own_objects(wall):
    """A wall plus what belongs to the wall itself (its end point,
    openings, windows), without the products standing on it or the
    drawing annotations hanging off it."""
    out = [wall]
    stack = list(wall.children)
    while stack:
        child = stack.pop()
        if _is_room_product(child) or is_2d_annotation(child):
            continue
        out.append(child)
        stack.extend(child.children)
    return out


def _wall_neighbors(wall):
    from ..hb_types import GeoNodeWall
    gw = GeoNodeWall(wall)
    found = []
    for side in ('left', 'right'):
        try:
            nb = gw.get_connected_wall(side, include_loop_seam=True)
        except Exception:
            nb = None
        if nb is not None and nb.obj is not None and nb.obj is not wall:
            found.append(nb.obj)
    return found


def plan_room_split(scene, picked):
    """Work out what moves into a new room for the picked objects.

    Returns (move, share, units, walls_moved, walls_shared):
      move  - objects that leave ``scene`` for the new room
      share - objects shown in both rooms (walls still carrying
              products that stay, and return walls the rest of the
              room still joins)

    Products move, never copy, so nothing is counted twice. A picked
    wall brings every product on it. A wall the picked products stand
    on moves when nothing else stands on it, otherwise it is shared.
    The walls joined to those walls come along as returns, so the
    ends still draw with their thickness: a bare return whose other
    neighbors all move goes too, any other return is shared.
    """
    in_scene = set(scene.objects)
    units = set()
    host_walls = set()
    for obj in picked:
        if obj not in in_scene or _under_2d_annotation(obj):
            continue
        if obj.get('IS_WALL_BP'):
            host_walls.add(obj)
            units.update(p for p in _wall_products(obj) if p in in_scene)
            continue
        unit = _product_unit(obj)
        if unit is None:
            continue
        units.add(unit)
        wall = _wall_of(unit)
        if wall is not None and wall in in_scene:
            host_walls.add(wall)

    walls_moved = set()
    walls_shared = set()
    for wall in host_walls:
        if all(p in units for p in _wall_products(wall)):
            walls_moved.add(wall)
        else:
            walls_shared.add(wall)

    returns = set()
    for wall in host_walls:
        for nb in _wall_neighbors(wall):
            if nb in in_scene and nb not in host_walls:
                returns.add(nb)
    for wall in returns:
        bare = not _wall_products(wall)
        if bare and all(nb in walls_moved for nb in _wall_neighbors(wall)):
            walls_moved.add(wall)
        else:
            walls_shared.add(wall)

    move = set()
    for unit in units:
        move.add(unit)
        move.update(_descendants(unit))
    for wall in walls_moved:
        move.add(wall)
        move.update(_descendants(wall))
    share = set()
    for wall in walls_shared:
        share.update(_wall_own_objects(wall))
        # Drawing annotations a moved product left on a shared wall
        # (they are named after the product) go with it.
        prefixes = tuple(u.name + "_" for u in units if _wall_of(u) is wall)
        if prefixes:
            for child in wall.children:
                if is_2d_annotation(child) and child.name.startswith(prefixes):
                    move.add(child)
                    move.update(_descendants(child))
    share -= move

    # Profiles a moved moulding sweeps (a curve's bevel / taper object
    # sits at the top level, not under the cabinet): move them when only
    # moving curves use them, share them otherwise.
    users = {}
    for obj in in_scene:
        data = obj.data if obj.type == 'CURVE' else None
        if data is None:
            continue
        for ref in (data.bevel_object, data.taper_object):
            if ref is not None and ref in in_scene:
                users.setdefault(ref, set()).add(obj)
    for ref, curve_users in users.items():
        if ref in move or not (curve_users & move):
            continue
        if curve_users <= move:
            move.add(ref)
        else:
            share.add(ref)

    move &= in_scene
    share &= in_scene
    return move, share, units, walls_moved, walls_shared


def _copy_room_settings(source, target):
    """Seed a new room with the room-level settings of the room it came
    from (ceiling height and the sizes derived from it, units, snapping).
    Project-wide data stays on the main scene."""
    hb_src, hb_dst = source.home_builder, target.home_builder
    for prop in hb_src.bl_rna.properties:
        ident = prop.identifier
        if ident in ('rna_type', 'name', 'room_name', 'sort_order'):
            continue
        if prop.is_readonly or prop.type in ('POINTER', 'COLLECTION'):
            continue
        try:
            setattr(hb_dst, ident, getattr(hb_src, ident))
        except Exception:
            pass
    try:
        target.hb_face_frame.top_drawer_opening_height = (
            source.hb_face_frame.top_drawer_opening_height)
    except Exception:
        pass
    # Its frameless cabinets came from these sizes; more go in beside them.
    for ident in ('base_cabinet_depth', 'tall_cabinet_depth',
                  'upper_cabinet_depth'):
        try:
            if source.hb_frameless.is_property_set(ident):
                setattr(target.hb_frameless, ident,
                        getattr(source.hb_frameless, ident))
        except Exception:
            pass
    copy_unit_settings(source, target)
    ts_src, ts_dst = source.tool_settings, target.tool_settings
    for ident in ('snap_elements', 'use_snap', 'snap_target',
                  'use_snap_grid_absolute', 'use_snap_align_rotation',
                  'use_snap_backface_culling'):
        try:
            setattr(ts_dst, ident, getattr(ts_src, ident))
        except Exception:
            pass


def split_off_room(context, source, picked, name):
    """Move the picked products (with their walls and returns) out of
    ``source`` into a new room scene. Returns (new_scene, plan)."""
    plan = plan_room_split(source, picked)
    move, share, units = plan[0], plan[1], plan[2]
    if not units and not plan[3]:
        return None, plan

    new_scene = bpy.data.scenes.new(name)
    new_scene['IS_ROOM_SCENE'] = True
    _copy_room_settings(source, new_scene)
    if not source.get('IS_LAYOUT_VIEW') and not source.get('IS_ROOM_SCENE'):
        source['IS_ROOM_SCENE'] = True

    rooms = [s for s in hb_project.get_room_scenes() if s is not new_scene]
    orders = [s.home_builder.sort_order for s in rooms]
    new_scene.home_builder.sort_order = (max(orders) + 1) if orders else 0

    own = _scene_collection_tree(source)
    dest = new_scene.collection
    for obj in move | share:
        if obj.name not in dest.objects:
            dest.objects.link(obj)
    # Link first, unlink after: a source collection is often an object's
    # only link, and dropping it first would remove the object.
    for obj in move:
        for col in list(obj.users_collection):
            if col in own:
                col.objects.unlink(obj)
    return new_scene, plan


class home_builder_OT_split_off_room(bpy.types.Operator):
    bl_idname = "home_builder.split_off_room"
    bl_label = "Split Off to New Room"
    bl_description = ("Move the selected cabinets into a new room, with the "
                      "walls they stand on and the return walls joined to "
                      "those walls, so a section can be drawn on its own")
    bl_options = {'UNDO'}

    room_name: bpy.props.StringProperty(
        name="Room Name",
        description="Name for the new room",
        default="Room"
    )  # type: ignore

    @classmethod
    def poll(cls, context):
        scene = context.scene
        if scene is None or not hb_project.is_room_scene(scene):
            return False
        if scene.get('IS_HOUSE_SCENE') or scene.get('IS_ROOM_VIEW'):
            cls.poll_message_set("Not available in a house project yet")
            return False
        return bool(context.selected_objects)

    def invoke(self, context, event):
        existing = [s for s in bpy.data.scenes if s.get('IS_ROOM_SCENE')]
        self.room_name = f"Room {len(existing) + 1}"
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        self.layout.prop(self, "room_name")

    def execute(self, context):
        source = context.scene
        if hb_utils.is_room_scene(source) and context.window is not None:
            try:
                hb_utils.save_view_state(source)
            except Exception:
                pass
        new_scene, plan = split_off_room(
            context, source, list(context.selected_objects),
            self.room_name or "Room")
        if new_scene is None:
            self.report({'WARNING'}, "Select the cabinets or walls to split off")
            return {'CANCELLED'}
        units, moved_walls, shared_walls = plan[2], plan[3], plan[4]

        if context.window is not None:
            context.window.scene = new_scene
            try:
                hb_utils.set_plan_view()
                hb_utils.save_view_state(new_scene)
            except Exception:
                pass

        self.report({'INFO'},
                    f"Split off {len(units)} product(s) into {new_scene.name}: "
                    f"{len(moved_walls)} wall(s) moved, "
                    f"{len(shared_walls)} shared with {source.name}")
        return {'FINISHED'}


# =============================================================================
# REGISTRATION
# =============================================================================

classes = (
    home_builder_OT_create_room,
    home_builder_OT_switch_room,
    home_builder_OT_delete_room,
    home_builder_OT_rename_room,
    home_builder_OT_duplicate_room,
    home_builder_OT_split_off_room,
    home_builder_OT_move_room_scene,
    home_builder_OT_toggle_link_room,
    home_builder_OT_toggle_linked_room_category,
    home_builder_OT_refresh_linked_rooms,
    home_builder_OT_unlink_room,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)

def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
