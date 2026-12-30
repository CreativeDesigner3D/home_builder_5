from typing import Any
import bpy
import math
import os
from bpy.types import (
        PropertyGroup,
        UIList,
        )
from bpy.props import (
        BoolProperty,
        FloatProperty,
        IntProperty,
        PointerProperty,
        StringProperty,
        CollectionProperty,
        EnumProperty,
        )
from ... import units
from ... import hb_types
from ... import hb_utils
from ... import hb_project
from . import types_frameless
from . import wood_materials
from . import molding_frameless
from . import finish_colors
from . import edge_pulls
from . import grain_match
from ..common import door_hinges
from ..common import drawer_slides
import bpy.utils.previews


def get_bundled_pulls_path():
    """Get the path to the bundled cabinet pulls folder."""
    return os.path.join(os.path.dirname(__file__), 'frameless_assets', 'cabinet_pulls')


def get_all_pull_paths():
    """Get all cabinet pull library paths."""
    from ... import hb_assets
    return hb_assets.get_all_subfolder_paths("cabinet_pulls", get_bundled_pulls_path())


def get_pull_categories():
    """Get list of pull categories (subfolders) across all library paths.
    
    Loose .blend files in the root are grouped under 'General'.
    """
    categories_set = set()
    has_loose_files = False
    
    for pulls_path in get_all_pull_paths():
        if not os.path.exists(pulls_path):
            continue
        for item in os.listdir(pulls_path):
            item_path = os.path.join(pulls_path, item)
            if os.path.isdir(item_path):
                categories_set.add(item)
            elif item.endswith('.blend'):
                has_loose_files = True
    
    categories = [('ALL', 'All', 'Show all pulls')]
    if has_loose_files:
        categories.append(('General', 'General', 'Uncategorized pulls'))
    for c in sorted(categories_set):
        categories.append((c, c, c))
    
    return categories


def get_pull_category_enum_items(self, context):
    """Dynamic enum items for pull category selection."""
    return get_pull_categories()


def get_pulls_in_category(category):
    """Get list of pull items in a specific category across all library paths.
    
    Returns list of dicts with 'name', 'filename', 'filepath', 'thumbnail'.
    """
    items = []
    seen_names = set()
    
    for pulls_path in get_all_pull_paths():
        if not os.path.exists(pulls_path):
            continue
        
        if category == 'General':
            search_path = pulls_path
            # Only get loose files, not subfolder contents
            entries = [f for f in sorted(os.listdir(pulls_path)) 
                      if os.path.isfile(os.path.join(pulls_path, f))]
        else:
            search_path = os.path.join(pulls_path, category)
            if not os.path.exists(search_path):
                continue
            entries = sorted(os.listdir(search_path))
        
        for f in entries:
            if f.endswith('.blend'):
                name = os.path.splitext(f)[0]
                if name not in seen_names:
                    seen_names.add(name)
                    filepath = os.path.join(search_path, f)
                    thumb_path = os.path.join(search_path, name + '.png')
                    items.append({
                        'name': name,
                        'filename': f,
                        'filepath': filepath,
                        'thumbnail': thumb_path if os.path.exists(thumb_path) else None
                    })
    return items


def get_pull_enum_items(self, context):
    """Dynamic enum items for pull selection, filtered by category."""
    items = []
    
    # Get category from the property group
    category = getattr(self, 'pull_category', 'ALL')
    
    if category == 'ALL':
        # Get all pulls from all categories
        all_cats = get_pull_categories()
        seen = set()
        for cat_id, _, _ in all_cats:
            if cat_id == 'ALL':
                continue
            for pull in get_pulls_in_category(cat_id):
                if pull['filename'] not in seen:
                    seen.add(pull['filename'])
                    items.append((pull['filename'], pull['name'],
                                 f"Use {pull['name']}", 'OBJECT_DATA', len(items)))
    elif category:
        for pull in get_pulls_in_category(category):
            items.append((pull['filename'], pull['name'], 
                         f"Use {pull['name']}", 'OBJECT_DATA', len(items)))
    
    items.append(('NONE', "No Pulls", "Don't add pulls to cabinets", 'X', len(items)))
    items.append(('CUSTOM', "Custom", "Use a custom pull object from the scene", 'EYEDROPPER', len(items)))
    return items


def find_pull_file(pull_filename):
    """Find a pull file across all library paths and their category subfolders.
    
    Returns full path or None.
    """
    if not pull_filename or pull_filename == 'NONE':
        return None
    
    for pulls_path in get_all_pull_paths():
        # Check root level
        file_path = os.path.join(pulls_path, pull_filename)
        if os.path.exists(file_path):
            return file_path
        # Check category subfolders
        if os.path.exists(pulls_path):
            for item in os.listdir(pulls_path):
                sub_path = os.path.join(pulls_path, item)
                if os.path.isdir(sub_path):
                    file_path = os.path.join(sub_path, pull_filename)
                    if os.path.exists(file_path):
                        return file_path
    return None

def get_cabinet_group_category_items(self, context):
    '''Dynamic enum items for cabinet group categories.'''
    from .operators import ops_library
    return ops_library.get_cabinet_group_categories()


# ============================================
# PULL FINISH DEFINITIONS
# ============================================

PULL_FINISHES = {
    'CHROME': {
        'name': 'Chrome',
        'color': (0.8, 0.8, 0.8, 1.0),
        'metallic': 1.0,
        'roughness': 0.1,
    },
    'BRUSHED_NICKEL': {
        'name': 'Brushed Nickel',
        'color': (0.6, 0.58, 0.55, 1.0),
        'metallic': 1.0,
        'roughness': 0.35,
    },
    'MATTE_BLACK': {
        'name': 'Matte Black',
        'color': (0.02, 0.02, 0.02, 1.0),
        'metallic': 0.9,
        'roughness': 0.5,
    },
    'OIL_RUBBED_BRONZE': {
        'name': 'Oil Rubbed Bronze',
        'color': (0.15, 0.08, 0.05, 1.0),
        'metallic': 0.8,
        'roughness': 0.4,
    },
    'POLISHED_BRASS': {
        'name': 'Polished Brass',
        'color': (0.85, 0.65, 0.2, 1.0),
        'metallic': 1.0,
        'roughness': 0.15,
    },
    'SATIN_BRASS': {
        'name': 'Satin Brass',
        'color': (0.75, 0.6, 0.25, 1.0),
        'metallic': 1.0,
        'roughness': 0.35,
    },
    'ANTIQUE_BRASS': {
        'name': 'Antique Brass',
        'color': (0.5, 0.38, 0.15, 1.0),
        'metallic': 0.85,
        'roughness': 0.45,
    },
    'STAINLESS_STEEL': {
        'name': 'Stainless Steel',
        'color': (0.55, 0.55, 0.55, 1.0),
        'metallic': 1.0,
        'roughness': 0.25,
    },
    'PEWTER': {
        'name': 'Pewter',
        'color': (0.4, 0.4, 0.42, 1.0),
        'metallic': 0.9,
        'roughness': 0.4,
    },
    'COPPER': {
        'name': 'Copper',
        'color': (0.72, 0.45, 0.2, 1.0),
        'metallic': 1.0,
        'roughness': 0.2,
    },
    'MATTE_GOLD': {
        'name': 'Matte Gold',
        'color': (0.83, 0.69, 0.22, 1.0),
        'metallic': 1.0,
        'roughness': 0.4,
    },
    'POLISHED_GOLD': {
        'name': 'Polished Gold',
        'color': (1.0, 0.84, 0.0, 1.0),
        'metallic': 1.0,
        'roughness': 0.1,
    },
}


# ---- Handles, shared with the closet library ----------------------------
# The frameless pulls come from the closet library's handle folder and
# wear its finishes, so a kitchen and the closet beside it offer the
# same hardware. The loaders above (categories, sample folder, finish
# colours) stay for older files but nothing draws them now.

CUSTOM_PULL_NAME = 'Frameless Custom Pull'


def _closet_pulls():
    from ..closets import pulls_closets
    return pulls_closets


def get_closet_pull_enum_items(self, context):
    return _closet_pulls().pull_enum_items(self, context)


def get_pull_finish_enum_items(self, context):
    return _closet_pulls().PULL_FINISHES


def _custom_pull_object(size, finish):
    """The plain bar pull at the typed centre-to-centre, rebuilt in
    place when the size changes so every placed instance follows."""
    pulls = _closet_pulls()
    obj = bpy.data.objects.get(CUSTOM_PULL_NAME)
    if obj is None or obj.type != 'MESH':
        mesh = bpy.data.meshes.new(CUSTOM_PULL_NAME)
        obj = bpy.data.objects.new(CUSTOM_PULL_NAME, mesh)
    if abs(float(obj.get('hb_pull_size', -1.0)) - size) > 1e-6:
        pulls._build_custom_pull(obj.data, size)
        obj['hb_pull_size'] = size
    pulls._apply_finish_to_pull(obj, finish)
    return obj


def resolve_pull_object(pull_type='door'):
    """The source object for the door or drawer pull selection: one of
    the closet library's handles, the custom bar pull at the typed
    size, or None for no pulls. A handle is appended once per
    selection and kept in the scene's pointer, so the two slots can
    hold different handles without reloading each other; the finish is
    applied to its mesh, which every placed instance shares."""
    props = hb_project.get_main_scene().hb_frameless
    pulls = _closet_pulls()
    if pull_type == 'drawer':
        selection = props.drawer_pull_selection
        attr = 'current_drawer_front_pull_object'
    else:
        selection = props.door_pull_selection
        attr = 'current_door_pull_object'
    finish = props.pull_finish
    if not selection or selection == 'NONE':
        return None
    if selection == pulls.CUSTOM_PULL:
        return _custom_pull_object(max(float(props.custom_pull_size), 0.01),
                                   finish)
    cached = getattr(props, attr, None)
    if cached is not None:
        try:
            if cached.get('hb_pull_file') == selection:
                pulls._apply_finish_to_pull(cached, finish)
                return cached
        except ReferenceError:
            pass
    path = os.path.join(pulls.HANDLES_DIR, selection)
    if not os.path.exists(path):
        return None
    try:
        with bpy.data.libraries.load(path) as (data_from, data_to):
            data_to.objects = list(data_from.objects)
    except Exception:
        return None
    obj = next((o for o in data_to.objects if o is not None), None)
    if obj is None:
        return None
    obj['hb_pull_file'] = selection
    pulls._apply_finish_to_pull(obj, finish)
    setattr(props, attr, obj)
    return obj


# Handles loaded for single fronts' own pulls, by file.
_front_pull_objects = {}


def resolve_pull_file(selection):
    """The source object for one pull selection (a handle file, the
    custom bar pull, or None for NONE), independent of the room's door /
    drawer slots - for fronts given a pull of their own. Reuses a slot's
    object when it already holds that handle."""
    props = hb_project.get_main_scene().hb_frameless
    pulls = _closet_pulls()
    finish = props.pull_finish
    if not selection or selection == 'NONE':
        return None
    if selection == pulls.CUSTOM_PULL:
        return _custom_pull_object(max(float(props.custom_pull_size), 0.01),
                                   finish)
    for obj in (getattr(props, 'current_door_pull_object', None),
                getattr(props, 'current_drawer_front_pull_object', None),
                _front_pull_objects.get(selection)):
        if obj is None:
            continue
        try:
            if obj.get('hb_pull_file') == selection:
                pulls._apply_finish_to_pull(obj, finish)
                return obj
        except ReferenceError:
            continue
    path = os.path.join(pulls.HANDLES_DIR, selection)
    if not os.path.exists(path):
        return None
    try:
        with bpy.data.libraries.load(path) as (data_from, data_to):
            data_to.objects = list(data_from.objects)
    except Exception:
        return None
    obj = next((o for o in data_to.objects if o is not None), None)
    if obj is None:
        return None
    obj['hb_pull_file'] = selection
    pulls._apply_finish_to_pull(obj, finish)
    _front_pull_objects[selection] = obj
    return obj


def update_pull_selection(self, context):
    """A handle or size pick re-hangs every pull in the room."""
    bpy.ops.hb_frameless.update_cabinet_pulls(pull_type='ALL')


def update_pull_finish(self, context):
    bpy.ops.hb_frameless.update_pull_finish()


def update_pull_locations(self, context):
    bpy.ops.hb_frameless.update_pull_locations(update_type='ALL')


def update_handle_types(self, context):
    """A room handle default re-solves every frameless cabinet, so the
    fronts that follow it swap to the new handle."""
    from . import solver_frameless
    roots = []
    for scene in bpy.data.scenes:
        roots.extend(o for o in scene.objects
                     if o.get('IS_FRAMELESS_CABINET_CAGE'))
    solver_frameless.solve_roots(roots)


def get_or_create_pull_finish_material(finish_key):
    """Get or create a material for the specified pull finish"""
    
    if finish_key not in PULL_FINISHES:
        return None
    
    finish_data = PULL_FINISHES[finish_key]
    mat_name = f"Pull Finish - {finish_data['name']}"
    
    # Check if material already exists
    if mat_name in bpy.data.materials:
        return bpy.data.materials[mat_name]
    
    # Create new material
    mat = bpy.data.materials.new(name=mat_name)
    mat.use_nodes = True
    
    # Get the Principled BSDF node
    nodes = mat.node_tree.nodes
    principled = nodes.get('Principled BSDF')
    
    if principled:
        principled.inputs['Base Color'].default_value = finish_data['color']
        principled.inputs['Metallic'].default_value = finish_data['metallic']
        principled.inputs['Roughness'].default_value = finish_data['roughness']
    
    return mat


def get_or_create_glass_material():
    """Get or create a glass material for cabinet door panels.
    
    Creates a glass material using Glass BSDF mixed with Transparent BSDF
    for better EEVEE viewport display.
    """

    mat_name = "Cabinet_Door_Panel_Glass"
    
    # Check if material already exists and has correct setup
    if mat_name in bpy.data.materials:
        mat = bpy.data.materials[mat_name]
        # Verify it has a Glass BSDF node - if not, delete and recreate
        has_glass_node = False
        if mat.use_nodes:
            for node in mat.node_tree.nodes:
                if node.type == 'BSDF_GLASS':
                    has_glass_node = True
                    break
        if has_glass_node:
            return mat
        else:
            # Remove incorrect material
            bpy.data.materials.remove(mat)
    
    # Create new glass material
    mat = bpy.data.materials.new(name=mat_name)
    mat.use_nodes = True
    
    # Enable transparency settings for EEVEE
    mat.blend_method = 'BLEND'
    mat.use_backface_culling = False
    
    # Get the node tree
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    
    # Clear default nodes
    nodes.clear()
    
    # Create output node
    output = nodes.new('ShaderNodeOutputMaterial')
    output.location = (400, 0)
    
    # Create Mix Shader to blend Glass and Transparent
    mix_shader = nodes.new('ShaderNodeMixShader')
    mix_shader.location = (200, 0)
    mix_shader.inputs['Fac'].default_value = 0.2  # 20% transparent, 80% glass
    
    # Create Glass BSDF
    glass = nodes.new('ShaderNodeBsdfGlass')
    glass.location = (0, 100)
    glass.inputs['Color'].default_value = (0.85, 0.92, 0.95, 1.0)  # Slight blue tint
    glass.inputs['Roughness'].default_value = 0.0
    glass.inputs['IOR'].default_value = 1.45
    
    # Create Transparent BSDF
    transparent = nodes.new('ShaderNodeBsdfTransparent')
    transparent.location = (0, -100)
    transparent.inputs['Color'].default_value = (1.0, 1.0, 1.0, 1.0)
    
    # Connect nodes
    links.new(glass.outputs['BSDF'], mix_shader.inputs[1])
    links.new(transparent.outputs['BSDF'], mix_shader.inputs[2])
    links.new(mix_shader.outputs['Shader'], output.inputs['Surface'])
    
    return mat



def load_pull_object(pull_filename):
    """Load a pull object from a .blend file."""
    pull_path = find_pull_file(pull_filename)
    if not pull_path:
        return None

    with bpy.data.libraries.load(pull_path) as (data_from, data_to):
        data_to.objects = data_from.objects

    # Return the first object loaded
    for obj in data_to.objects:
        return obj
    return None

# Preview collection for library thumbnails
preview_collections = {}

def get_library_previews():
    """Get or create the library preview collection."""
    if "library_previews" not in preview_collections:
        preview_collections["library_previews"] = bpy.utils.previews.new()
    return preview_collections["library_previews"]

def get_cabinet_previews():
    """Get or create the cabinet preview collection for standard thumbnails."""
    if "cabinet_previews" not in preview_collections:
        preview_collections["cabinet_previews"] = bpy.utils.previews.new()
    return preview_collections["cabinet_previews"]

def load_library_thumbnail(filepath, name):
    """Load a thumbnail image into the preview collection."""
    pcoll = get_library_previews()
    
    # Check if already loaded
    if name in pcoll:
        return pcoll[name].icon_id
    
    # Load the thumbnail
    if os.path.exists(filepath):
        thumb = pcoll.load(name, filepath, 'IMAGE')
        return thumb.icon_id
    
    return 0  # Return 0 if no thumbnail

def get_cabinet_thumbnail_path():
    """Get the path to the standard cabinet thumbnails folder."""
    return os.path.join(os.path.dirname(__file__), "frameless_thumbnails")

def load_cabinet_thumbnail(name):
    """Load a standard cabinet thumbnail by name (without extension)."""
    pcoll = get_cabinet_previews()
    
    # Check if already loaded
    if name in pcoll:
        return pcoll[name].icon_id
    
    # Build the filepath
    thumbnails_dir = get_cabinet_thumbnail_path()
    filepath = os.path.join(thumbnails_dir, f"{name}.png")
    
    # Load the thumbnail
    if os.path.exists(filepath):
        thumb = pcoll.load(name, filepath, 'IMAGE')
        return thumb.icon_id
    
    return 0  # Return 0 if no thumbnail

def draw_library_section(layout, key, columns=4):
    """Render one catalog section's products as the sidebar's thumbnail
    grid. The products come from library_catalog so this and the
    viewport browser cannot drift -- see that module."""
    from . import library_catalog
    section = library_catalog.section_by_key(key)
    if section is None:
        return
    for row_label, items in section['rows']:
        if row_label:
            layout.label(text="%s:" % row_label)
        flow = layout.grid_flow(row_major=True, columns=columns,
                                even_columns=True, even_rows=True,
                                align=True)
        for display_name, cabinet_name, thumb_name in items:
            box = flow.box()
            box.scale_y = 0.9
            icon_id = load_cabinet_thumbnail(thumb_name)
            if icon_id:
                box.template_icon(icon_value=icon_id, scale=4.0)
            op = box.operator('hb_frameless.draw_cabinet', text=display_name)
            op.cabinet_name = cabinet_name


def clear_library_previews():
    """Clear all loaded previews."""
    if "library_previews" in preview_collections:
        pcoll = preview_collections["library_previews"]
        pcoll.clear()

_CTOP_MATERIAL_KEEP = 'KEEP'


_ctop_material_items = None


def countertop_material_items(self, context):
    """The countertop laminates the closet library uses, after a first
    entry that leaves each top the material it has. Held in a module
    list: Blender keeps pointers into what a dynamic enum returns."""
    global _ctop_material_items
    if _ctop_material_items is None:
        items = [(_CTOP_MATERIAL_KEEP, "As Picked",
                  "Leave each countertop the material given to it")]
        try:
            from ..closets import materials_closets
            items += [(n, n, "") for n in
                      materials_closets.get_countertop_material_names()]
        except Exception:
            pass
        _ctop_material_items = items
    return _ctop_material_items


def apply_countertop_material(tops=None):
    """Put the room's Countertop Material on frameless countertops - the
    ones given, or every frameless top in the scene. As Picked leaves
    them alone."""
    props = bpy.context.scene.hb_frameless
    name = props.countertop_material
    if not name or name == _CTOP_MATERIAL_KEEP:
        return
    from ..closets import materials_closets
    from ... import surface_materials
    mat = materials_closets.load_material(
        name, materials_closets.COUNTERTOPS_BLEND)
    if mat is None:
        return
    if tops is None:
        tops = [o for o in bpy.context.scene.objects
                if o.get('IS_COUNTERTOP')
                and o.get('HB_COUNTERTOP_LIB') == 'FRAMELESS']
    for obj in tops:
        surface_materials.assign(obj, mat)


def update_countertop_material(self, context):
    apply_countertop_material()
    from ..closets import materials_closets, types_closets
    for obj in bpy.context.scene.objects:
        if (types_closets.is_slab_countertop(obj)
                and obj.get(types_closets.PROP_SLAB_SEEDED)):
            materials_closets.apply_to_part(obj)


def drawer_box_system_items(self, context):
    return _drawer_box_system_items


def _build_drawer_box_system_items():
    items = [('PARAMETRIC', "Sized to the Drawer",
              "Each box follows its drawer's own clearances")]
    try:
        from ..closets import drawer_boxes_closets
        items += list(drawer_boxes_closets.BOX_TYPES)
    except Exception:
        pass
    return items


_drawer_box_system_items = _build_drawer_box_system_items()
# New rooms build Avantech boxes; Sized to the Drawer stays a pick.
_DRAWER_BOX_DEFAULT = next(
    (i for i, item in enumerate(_drawer_box_system_items)
     if item[0] == 'AVANTECH'), 0)


def update_drawer_box_system(self, context):
    """Every frameless drawer box re-sizes for the system picked, and so
    does every roll-out with no box construction of its own."""
    from . import interior_items, solver_frameless
    for obj in context.scene.objects:
        if interior_items.is_items_interior(obj):
            interior_items.follow_room_box(obj)
    for obj in context.scene.objects:
        if obj.get('IS_FRAMELESS_CABINET_CAGE') and not (
                obj.parent and obj.parent.get('IS_FRAMELESS_CABINET_CAGE')):
            solver_frameless.recalculate_cabinet(obj)


def update_top_cabinet_clearance(self, context):
    hb_props = context.scene.home_builder
    # Heights typed in by hand are the room's until the override is
    # turned off again, which hands them back to the clearances.
    if self.override_tall_upper_heights:
        return

    # Calculate heights based on clearance settings
    # Tall cabinet: goes from floor to ceiling minus clearance
    self.tall_cabinet_height = hb_props.ceiling_height - self.default_top_cabinet_clearance
    
    # Upper cabinet: fits between wall_cabinet_location and ceiling minus clearance
    self.upper_cabinet_height = hb_props.ceiling_height - self.default_top_cabinet_clearance - self.default_wall_cabinet_location


# Uppers placed by their top: the room keeps a floor-to-top figure and
# the floor-to-bottom one (what placement reads) follows it, so a change
# to the upper height moves the bottom and leaves the tops where they
# are. Only typed heights can do this; heights worked out from the
# ceiling already keep the tops at the ceiling less the clearance.
_syncing_upper_top = False


def _upper_top_drives(props):
    return (props.upper_position_by == 'TOP'
            and props.override_tall_upper_heights)


def _place_uppers_from_top(props):
    global _syncing_upper_top
    if _syncing_upper_top:
        return
    _syncing_upper_top = True
    try:
        props.default_wall_cabinet_location = max(
            0.0, props.default_upper_top_height - props.upper_cabinet_height)
    finally:
        _syncing_upper_top = False


def _take_upper_top_from_placement(props):
    global _syncing_upper_top
    if _syncing_upper_top:
        return
    _syncing_upper_top = True
    try:
        props.default_upper_top_height = (props.default_wall_cabinet_location
                                          + props.upper_cabinet_height)
    finally:
        _syncing_upper_top = False


def update_upper_position_by(self, context):
    # Start from where the tops are now, so switching moves nothing.
    _take_upper_top_from_placement(self)


def update_upper_top_height(self, context):
    if _upper_top_drives(self):
        _place_uppers_from_top(self)


def update_upper_cabinet_height(self, context):
    if _upper_top_drives(self):
        _place_uppers_from_top(self)


def update_wall_cabinet_location(self, context):
    update_top_cabinet_clearance(self, context)
    _take_upper_top_from_placement(self)


def update_override_tall_upper_heights(self, context):
    update_top_cabinet_clearance(self, context)
    _take_upper_top_from_placement(self)

# ---- Construction defaults -----------------------------------------------
# Each default also pushes itself onto the cabinets already in the room,
# so the room follows the field rather than waiting on a refresh button.

_syncing_countertop_thickness = False

_BASE_HEIGHT_TOLERANCE = 1e-4


def _counter_height_rooms(counter_height, thickness):
    """(scene, props) for every room whose base cabinets stand at the
    counter height less the countertop thickness. A room kept at another
    height (a vanity, a desk) is not driven by the counter height."""
    out = []
    for scene in bpy.data.scenes:
        props = getattr(scene, 'hb_frameless', None)
        if props is None:
            continue
        if abs(props.base_cabinet_height
               - (counter_height - thickness)) <= _BASE_HEIGHT_TOLERANCE:
            out.append((scene, props))
    return out


def _drive_base_height(rooms, base_height, old_thickness, new_thickness):
    for scene, props in rooms:
        old_height = props.base_cabinet_height
        if base_height <= 0.0 or abs(base_height - old_height) <= 1e-7:
            continue
        props.base_cabinet_height = base_height
        _follow_base_height(scene, old_height, base_height,
                            old_thickness, new_thickness)


def set_countertop_thickness(self, new_value, curr_value, is_set):
    """The countertop thickness is one value for the project. With the
    counter height in use, a room standing at it keeps it when the
    thickness changes: its base cabinet height gives up (or takes back)
    the difference. Otherwise the base cabinet height is left alone."""
    global _syncing_countertop_thickness
    if _syncing_countertop_thickness:
        return new_value
    _syncing_countertop_thickness = True
    try:
        main = hb_project.get_main_scene().hb_frameless
        rooms = []
        if main.use_counter_height and abs(curr_value - new_value) > 1e-7:
            rooms = _counter_height_rooms(main.counter_height, curr_value)
        for scene in bpy.data.scenes:
            props = getattr(scene, 'hb_frameless', None)
            if props is not None and props != self:
                props.countertop_thickness = new_value
        _drive_base_height(rooms, main.counter_height - new_value,
                           curr_value, new_value)
    finally:
        _syncing_countertop_thickness = False
    return new_value


# Countertop constructions with a fixed build: the thickness they come in.
COUNTERTOP_CONSTRUCTION_THICKNESS = {
    'SLAB': units.inch(1.25),       # laminate, 1-1/8" core, backer
    'BUILT_UP': units.inch(1.5),    # 3/4" deck on 3/4" build-up
}


def update_countertop_construction(self, context):
    """Picking a laminate construction sets the thickness it is built at;
    the thickness setter carries that to every room."""
    thickness = COUNTERTOP_CONSTRUCTION_THICKNESS.get(
        self.countertop_construction)
    if thickness is None:
        if hb_project.get_main_scene().hb_frameless == self:
            _sync_slab_corners()
        return
    main = hb_project.get_main_scene().hb_frameless
    if main != self and main.countertop_construction != self.countertop_construction:
        main.countertop_construction = self.countertop_construction
        return
    if abs(main.countertop_thickness - thickness) > 1e-7:
        main.countertop_thickness = thickness
    _set_standard_corner_radius(main)


def _set_standard_corner_radius(props):
    """Give a laminate top with radius corners the radius its edge can
    normally be made with (3" banded, 2" self edge). Only set when the
    corners, type or edge are picked, so a value typed in afterwards
    holds as an override. Square corners are left alone."""
    from .operators import ops_countertop
    if props.countertop_construction == 'STANDARD':
        return
    if props.countertop_corner_style != 'RADIUS':
        return
    edge = ops_countertop.laminate_edge(props)
    radius = ops_countertop.MIN_CORNER_RADIUS.get(edge)
    if radius is not None:
        props.countertop_corner_radius = radius


def update_countertop_corner_style(self, context):
    main = hb_project.get_main_scene().hb_frameless
    if main != self:
        if main.countertop_corner_style != self.countertop_corner_style:
            main.countertop_corner_style = self.countertop_corner_style
        return
    _set_standard_corner_radius(main)
    _sync_slab_corners()


def update_countertop_corner_radius(self, context):
    if hb_project.get_main_scene().hb_frameless == self:
        _sync_slab_corners()


def _sync_slab_corners():
    """Placed slab countertops take the Options' corners again."""
    from ..closets import slab_corners
    slab_corners.sync_all()


def corner_is_radius(props):
    """Whether the Corner Radius row shows: Corners is Radius, or an
    older scene that had a radius typed in before Corners existed."""
    from .operators import ops_countertop
    return ops_countertop.corner_radius(props) > 0.0 or         props.countertop_corner_style == 'RADIUS'


def update_countertop_laminate_edge(self, context):
    main = hb_project.get_main_scene().hb_frameless
    if main == self:
        _set_standard_corner_radius(main)


def set_counter_height(self, new_value, curr_value, is_set):
    """With the counter height in use, the rooms standing at the old one
    take the new one: base cabinets, fillers and countertops follow."""
    main = hb_project.get_main_scene().hb_frameless
    if (self == main and main.use_counter_height
            and abs(curr_value - new_value) > 1e-7):
        thickness = main.countertop_thickness
        _drive_base_height(_counter_height_rooms(curr_value, thickness),
                           new_value - thickness, thickness, thickness)
    return new_value


def apply_counter_height(scene, cabinets, force=False):
    """Stand a room's base cabinets at the counter height less the
    countertop thickness, ahead of countertops being built on them.

    Nothing happens unless the counter height is in use. The room's base
    cabinet height takes the new value, and what stands at the old one
    follows; with ``force`` the cabinets in ``cabinets`` are resized
    instead, whatever height they were at. Returns the base height, or
    None."""
    main = hb_project.get_main_scene().hb_frameless
    if not main.use_counter_height:
        return None
    thickness = main.countertop_thickness
    target = main.counter_height - thickness
    if target <= 0.0:
        return None
    if force:
        from . import solver_frameless
        changed = []
        for obj in cabinets:
            if not obj.get('IS_FRAMELESS_CABINET_CAGE'):
                continue
            try:
                cage = hb_types.GeoNodeObject(obj)
                if abs(cage.get_input('Dim Z') - target) <= 1e-7:
                    continue
                cage.set_input('Dim Z', target)
            except Exception:
                continue
            changed.append(obj)
        if changed:
            solver_frameless.solve_roots(changed)
    else:
        _drive_base_height([(scene, scene.hb_frameless)], target,
                           thickness, thickness)
    return target


def _follow_base_height(scene, old_height, new_height,
                        old_thickness, new_thickness):
    """Carry a room's new base cabinet height to what is already drawn.

    Base cabinets, and the floor-standing products beside them (fillers),
    that stand at the old height take the new one; anything sized by hand
    is left alone. A countertop resting on the old height moves with them
    and takes the new thickness, so its top stays at the counter height.
    """
    from . import solver_frameless
    tol = _BASE_HEIGHT_TOLERANCE
    changed = []
    for obj in scene.objects:
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            if obj.get('CABINET_TYPE') != 'BASE':
                continue
            if obj.parent and obj.parent.get('IS_FRAMELESS_CABINET_CAGE'):
                continue
        elif obj.get('IS_FRAMELESS_PRODUCT_CAGE'):
            if abs(obj.location.z) > tol:
                continue
        else:
            continue
        try:
            cage = hb_types.GeoNodeObject(obj)
            if abs(cage.get_input('Dim Z') - old_height) > tol:
                continue
            cage.set_input('Dim Z', new_height)
        except Exception:
            continue
        changed.append(obj)
    if changed:
        solver_frameless.solve_roots(changed)

    for obj in scene.objects:
        if (not obj.get('IS_COUNTERTOP')
                or obj.get('HB_COUNTERTOP_LIB') != 'FRAMELESS'
                or obj.type != 'MESH' or not obj.data.vertices):
            continue
        verts = obj.data.vertices
        z_bot = min(v.co.z for v in verts)
        z_top = max(v.co.z for v in verts)
        # A plain slab only: two levels, resting on the old base height.
        if (abs(z_bot - old_height) > tol
                or abs((z_top - z_bot) - old_thickness) > tol
                or any(abs(v.co.z - z_bot) > tol and abs(v.co.z - z_top) > tol
                       for v in verts)):
            continue
        for v in verts:
            if abs(v.co.z - z_bot) <= tol:
                v.co.z = new_height
            else:
                v.co.z = new_height + new_thickness
        obj.data.update()
    _slabs_follow_base_height(scene, old_height, new_height,
                              old_thickness, new_thickness)


def _slabs_follow_base_height(scene, old_height, new_height,
                              old_thickness, new_thickness):
    """Countertop products resting on the old base height move with it
    and take the new thickness, like the drawn tops."""
    from ..closets import slab_joints, types_closets
    from ..common import countertop_common
    tol = _BASE_HEIGHT_TOLERANCE
    slabs = [o for o in scene.objects if countertop_common.is_slab_product(o)
             and abs(o.location.z - old_height) <= tol
             and abs(float(o.get(types_closets.PROP_SLAB_THICKNESS, 0.0))
                     - old_thickness) <= tol]
    if not slabs:
        return
    with slab_joints.held(scene):
        for obj in slabs:
            obj.location.z = new_height
            obj[types_closets.PROP_SLAB_THICKNESS] = new_thickness
        bpy.context.view_layer.update()
        for obj in slabs:
            types_closets.layout_slab_countertop(obj)


def update_material_thickness_default(self, context):
    """The room's Material Thickness is every material's thickness: it
    goes onto every cabinet, and every style's exterior, interior and
    fronts take it. A material's own thickness is then set on a style."""
    bpy.ops.hb_frameless.update_material_thickness_prompts()
    value = self.default_carcass_part_thickness
    self.default_front_thickness = value
    try:
        styles = list(hb_project.get_main_scene().hb_frameless.cabinet_styles)
    except Exception:
        styles = []
    for style in styles:
        for slot in THICKNESS_SLOTS:
            setattr(style, slot + '_thickness_store', value)
    for style in styles:
        push_style_thickness(style)


# ---- Material thickness ------------------------------------------------
# The thickness belongs to the material, not to the kind of part: every
# carcass part cut from a style's exterior (a finished side, a part set
# to the exterior) is the exterior thickness, every other carcass part
# the interior thickness, and the doors and drawer fronts the fronts
# material's. One material has one thickness: a style whose interior or
# fronts Match the exterior has a single value for both, and every style
# using that material shares it. A style that never had a thickness set
# reads the room's Material Thickness.

THICKNESS_SLOTS = ('exterior', 'interior', 'front')
# Cabinet prompt the solver builds the exterior-material parts at; the
# interior thickness is the cabinet's Material Thickness.
EXTERIOR_THICKNESS_KEY = 'Exterior Thickness'


def _room_thickness():
    try:
        return hb_project.get_main_scene().hb_frameless.default_carcass_part_thickness
    except Exception:
        return units.inch(.75)


def thickness_material(style, slot):
    """The material a style's exterior / interior / front slot is cut
    from, by name, resolving Match to the material it follows."""
    m = _sheet_materials()
    exterior = style.sheet_material
    if exterior in ('', m.MATCH):
        exterior = m.DEFAULT_MATERIAL
    custom = style.custom_material_display_name()
    if exterior == CUSTOM_MATERIAL:
        exterior = custom
    if slot == 'exterior':
        return exterior
    if slot == 'interior':
        pick = style.interior_sheet_material
        if pick == m.MATCH:
            return exterior
        if pick in ('', INTERIOR_STANDARD):
            return INTERIOR_MATERIAL
        return custom if pick == CUSTOM_MATERIAL else pick
    pick = style.front_material
    if pick == CUSTOM_MATERIAL:
        return custom
    return exterior if pick in ('', m.MATCH) else pick


# A material's own thickness: the stock as it really comes, which the
# material library can give a material as MATERIAL_THICKNESS_KEY (scene
# length units) on the material itself. The structural plywood the toe
# kicks are cut from has a built-in one.
MATERIAL_THICKNESS_KEY = 'hb_default_thickness'
# Cabinet prompt the solver builds the structural-ply toe kick boards at;
# missing = the cabinet's Material Thickness.
KICK_BOARD_THICKNESS_KEY = 'Toe Kick Board Thickness'


# An add-on that owns the shop's material library registers a function
# here, material name -> its default thickness (scene length units) or
# None (set_material_thickness_provider). It is asked first, and by name,
# so a material not loaded into the file yet has its thickness too.
_material_thickness_provider = None


def set_material_thickness_provider(fn):
    """Register (or clear, with None) the function that gives a
    material's default thickness."""
    global _material_thickness_provider
    _material_thickness_provider = fn


def material_default_thickness(name):
    """The library thickness of the material `name`, or None when the
    library gives it none."""
    if not name:
        return None
    if _material_thickness_provider is not None:
        try:
            value = float(_material_thickness_provider(name) or 0.0)
        except Exception:
            value = 0.0
        if value > 0.0:
            return value
    mat = bpy.data.materials.get(name)
    if mat is not None:
        try:
            value = float(mat.get(MATERIAL_THICKNESS_KEY, 0.0) or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0.0:
            return value
    if name == STRUCTURAL_PLY_MATERIAL:
        return STRUCTURAL_PLY_THICKNESS
    spec = INTERIOR_SHEET_MATERIALS.get(name)
    if spec is not None:
        return spec['thickness']
    return None


# The material each slot of a style last took a library thickness from,
# so a pick only sets a slot's thickness when its material changed and a
# thickness typed for the same material is kept.
_THICKNESS_FROM_KEY = 'hb_thickness_from_'


def apply_material_default_thicknesses(style):
    """After a material pick: a slot now cut from another material takes
    that material's library thickness, when the library gives one. When it
    gives none, a slot still at the thickness its last material gave it
    goes back to the room's."""
    for slot in THICKNESS_SLOTS:
        name = thickness_material(style, slot)
        key = _THICKNESS_FROM_KEY + slot
        last = style.get(key)
        if last == name:
            continue
        style[key] = name
        value = material_default_thickness(name)
        if value is None:
            given = material_default_thickness(last)
            if (given is not None
                    and abs(style_thickness(style, slot) - given) <= 1e-6):
                value = _room_thickness()
        if value is not None and abs(style_thickness(style, slot) - value) > 1e-9:
            set_material_thickness(style, slot, value)


def style_thickness(style, slot):
    value = float(getattr(style, slot + '_thickness_store', 0.0) or 0.0)
    return value if value > 0.0 else _room_thickness()


def set_material_thickness(style, slot, value):
    """Give the material behind one slot of a style its thickness: every
    slot of every style cut from that material takes it, and the
    cabinets wearing those styles are rebuilt."""
    key = thickness_material(style, slot)
    try:
        styles = list(hb_project.get_main_scene().hb_frameless.cabinet_styles)
    except Exception:
        styles = []
    if not any(s.as_pointer() == style.as_pointer() for s in styles):
        styles.append(style)
    touched = []
    for other in styles:
        for other_slot in THICKNESS_SLOTS:
            if thickness_material(other, other_slot) != key:
                continue
            store = other_slot + '_thickness_store'
            if abs(float(getattr(other, store)) - value) > 1e-9:
                setattr(other, store, value)
                if not any(t.as_pointer() == other.as_pointer() for t in touched):
                    touched.append(other)
    for other in touched:
        push_style_thickness(other)


def link_style_thicknesses(style):
    """After a material pick: a slot now cut from the exterior material
    takes the exterior's thickness, so one material never carries two."""
    exterior = thickness_material(style, 'exterior')
    value = style_thickness(style, 'exterior')
    for slot in ('interior', 'front'):
        if (thickness_material(style, slot) == exterior
                and abs(style_thickness(style, slot) - value) > 1e-9):
            setattr(style, slot + '_thickness_store', value)


def _put(obj, key, value, create=False):
    if key not in obj and not create:
        return False
    if key in obj and abs(float(obj[key]) - value) <= 1e-7:
        return False
    obj[key] = value
    return True


def push_cabinet_thickness(style, cabinet_obj):
    """Write the style's thicknesses onto one cabinet: Material Thickness
    (the interior) on the cabinet and everything inside it, the exterior
    thickness the solver builds finished parts at, and Front Thickness on
    its doors and drawer fronts. Re-solves the cabinet when anything
    changed, and says whether it did."""
    if cabinet_obj.get('IS_FRAMELESS_MISC_PART'):
        return push_misc_part_thickness(style, cabinet_obj)
    if cabinet_obj.get('IS_FRAMELESS_PRODUCT_CAGE'):
        return push_product_thickness(style, cabinet_obj)
    if not cabinet_obj.get('IS_FRAMELESS_CABINET_CAGE'):
        return False
    interior = style_thickness(style, 'interior')
    exterior = style_thickness(style, 'exterior')
    front = style_thickness(style, 'front')
    old_mt = float(cabinet_obj.get('Material Thickness', interior))
    was = (old_mt, float(cabinet_obj.get(EXTERIOR_THICKNESS_KEY, old_mt)))
    changed = _put(cabinet_obj, 'Material Thickness', interior)
    # Older cabinets carry no exterior thickness and build every part at
    # Material Thickness; they gain one only once it differs.
    changed |= _put(cabinet_obj, EXTERIOR_THICKNESS_KEY, exterior,
                    create=abs(exterior - interior) > 1e-7)
    changed |= _put(cabinet_obj, 'Front Thickness', front)
    # The toe kick boards are cut from the structural plywood, so they
    # are its thickness whatever the cabinet's colours.
    kick = material_default_thickness(STRUCTURAL_PLY_MATERIAL) or interior
    changed |= _put(cabinet_obj, KICK_BOARD_THICKNESS_KEY, kick,
                    create=abs(kick - interior) > 1e-7)
    for child in cabinet_obj.children_recursive:
        if (child.get('IS_FRAMELESS_CABINET_CAGE')
                or child.get('IS_FRAMELESS_PRODUCT_CAGE')):
            continue
        changed |= _put(child, 'Material Thickness', interior)
        changed |= _put(child, 'Front Thickness', front)
        for key in ('Left Thickness', 'Right Thickness', 'Top Thickness',
                    'Bottom Thickness'):
            changed |= _put(child, key, interior)
    # A slab end panel is cut from the exterior, so it follows that
    # material's thickness, unless it was given one of its own (it
    # isn't at either thickness the cabinet had).
    for child in cabinet_obj.children:
        if (not any(child.get('IS_APPLIED_END_' + s)
                    for s in ('LEFT', 'RIGHT', 'BACK'))
                or child.get('IS_APPLIED_PANEL_5PIECE')):
            continue
        try:
            part = hb_types.GeoNodeCutpart(child)
            current = float(part.get_input('Thickness'))
            following = any(abs(current - t) <= 1e-6 for t in was)
            if following and abs(current - exterior) > 1e-7:
                part.set_input('Thickness', exterior)
                changed = True
        except Exception:
            pass
    if changed:
        hb_utils.run_calc_fix(bpy.context, cabinet_obj)
    return changed


# The thickness a misc part or product was last given from its material.
# While a product is still at it, it follows its material; a thickness
# typed in by hand is the product's own and is kept. A misc part is one
# board, so it is always the thickness of its material.
MISC_THICKNESS_KEY = 'hb_material_thickness'


def misc_part_thickness(style, obj):
    """The thickness of the material a loose misc part is cut from: the
    fronts' for one given the door material on its page, the exterior's
    for one with a finished face or given the finish material, else the
    interior's."""
    from . import part_material
    from . import solver_frameless
    picked = part_material.choice(obj)
    if picked == 'FRONT':
        return style_thickness(style, 'front')
    if solver_frameless.cut_from_exterior(obj, obj, style.exterior_two_sided()):
        return style_thickness(style, 'exterior')
    return style_thickness(style, 'interior')


def push_misc_part_thickness(style, obj):
    """Give a misc part the thickness of its material. Says whether it
    changed."""
    try:
        part = hb_types.GeoNodeCutpart(obj)
        current = float(part.get_input('Thickness'))
    except Exception:
        return False
    value = misc_part_thickness(style, obj)
    obj[MISC_THICKNESS_KEY] = value
    if abs(current - value) <= 1e-7:
        return False
    part.set_input('Thickness', value)
    return True


def product_thickness(style, obj):
    """The thickness of the material a product (panel, filler, valance,
    floating shelf, ...) is cut from. Its parts are built at one
    Material Thickness, so the product takes the exterior's when any of
    its parts is cut from the exterior (a finished face, or the finish /
    door material on its page), else the interior's."""
    from . import solver_frameless
    from . import types_products
    # A base assembly or ladder base is all structural plywood.
    if obj.get('IS_BASE_ASSEMBLY') or obj.get('IS_FRAMELESS_LADDER_CAGE'):
        ply = material_default_thickness(STRUCTURAL_PLY_MATERIAL)
        if ply is not None:
            return ply
    two_sided = style.exterior_two_sided()
    for part in types_products.product_parts(obj).values():
        if solver_frameless.cut_from_exterior(obj, part, two_sided):
            return style_thickness(style, 'exterior')
    return style_thickness(style, 'interior')


def push_product_thickness(style, obj):
    """Give a product the thickness of its material, unless it was given
    one of its own, and re-solve it.
    Says whether it changed."""
    if 'Material Thickness' not in obj:
        return False
    try:
        current = float(obj['Material Thickness'])
    except Exception:
        return False
    given = obj.get(MISC_THICKNESS_KEY)
    following = (abs(current - float(given)) <= 1e-6 if given is not None
                 else abs(current - _room_thickness()) <= 1e-6)
    if not following:
        return False
    value = product_thickness(style, obj)
    obj[MISC_THICKNESS_KEY] = value
    if abs(current - value) <= 1e-7:
        return False
    obj['Material Thickness'] = value
    from . import types_products
    types_products.recalculate_product(obj)
    return True


def push_style_thickness(style):
    for obj in _cabinets_wearing_style(style):
        push_cabinet_thickness(style, obj)


def _thickness_prop(slot, name, description):
    def get(self):
        return style_thickness(self, slot)

    def set(self, value):
        set_material_thickness(self, slot, value)
    return FloatProperty(name=name, description=description, min=0.0,
                         unit='LENGTH', precision=4, get=get, set=set)


def update_toe_kick_defaults(self, context):
    bpy.ops.hb_frameless.update_toe_kick_prompts()


def update_base_top_default(self, context):
    bpy.ops.hb_frameless.update_base_top_construction_prompts()


def update_back_tongue_length(self, context):
    from . import solver_frameless
    # Snapshot first: a recalc can add or remove parts, which must not
    # happen under a live scene.objects iterator.
    cabinets = [obj for obj in context.scene.objects
                if solver_frameless.is_solved_cabinet(obj)]
    for obj in cabinets:
        solver_frameless.recalculate_cabinet(obj)


def update_include_drawer_boxes(self,context):
    if self.include_drawer_boxes:
        # Find all drawer fronts in the scene
        for obj in context.scene.objects:
            if obj.get("IS_DRAWER_FRONT"):
                # Check if drawer box already exists
                found_drawer_box = any(child.get('IS_DRAWER_BOX')for child in obj.children)
                if not found_drawer_box:
                    drawer_front = types_frameless.CabinetDrawerFront(obj)
                    drawer_front.add_drawer_box()
    else:
        # Find and remove all drawer boxes
        drawer_boxes = [obj for obj in context.scene.objects if obj.get('IS_DRAWER_BOX')]
        for db in drawer_boxes:
            bpy.data.objects.remove(db, do_unlink=True)

def _get_highlight_raw_edges(self):
    from . import edgebanding_frameless
    return edgebanding_frameless.raw_edges_highlighted()


def _set_highlight_raw_edges(self, value):
    from . import edgebanding_frameless
    edgebanding_frameless.highlight_raw_edges(value)


def update_auto_finished_ends(self, context):
    from . import exposure
    exposure.recalc_scene(context.scene, context)


def _panels_to_floor(scene, sides, to_floor):
    """Applied panels on ``sides`` the room looks after follow the
    setting; one set by hand keeps its own."""
    from . import exposure, solver_frameless
    # Snapshot first: a recalc can add or remove parts.
    for obj in list(scene.objects):
        side = next((s for s in sides if obj.get('IS_APPLIED_END_' + s)), None)
        cabinet = obj.parent if side is not None else None
        if cabinet is None or exposure.is_manual(cabinet, side):
            continue
        if bool(obj.get(solver_frameless.PANEL_TO_FLOOR_KEY, True)) == to_floor:
            continue
        obj[solver_frameless.PANEL_TO_FLOOR_KEY] = to_floor
        solver_frameless.recalculate_cabinet(cabinet)


def update_applied_back_to_floor(self, context):
    _panels_to_floor(context.scene, ('BACK',), bool(self.applied_back_to_floor))


def update_applied_end_to_floor(self, context):
    _panels_to_floor(context.scene, ('LEFT', 'RIGHT'),
                     bool(self.applied_end_to_floor))


def update_show_machining(self,context):
    print('UPDATE SHOW MACHINING',self.show_machining)

def update_frameless_selection_mode(self,context):
    from . import drill_frameless
    drill_frameless.note_mode_change(self.frameless_selection_mode)
    bpy.ops.hb_frameless.toggle_mode(search_obj_name="")


# =============================================================================
# CABINET STYLE SYSTEM
# =============================================================================


def update_custom_procedural_material(self, context):
    """Live-update the procedural material when a custom parameter changes."""
    if self.wood_species != 'CUSTOM_PROCEDURAL':
        return
    if self.material and self.material_rotated:
        wood_materials.update_finish_material_custom_procedural(self)


# ============================================
# DYNAMIC ENUM CALLBACKS FOR COLORS
# ============================================

def get_stain_color_enum_items(self, context):
    """Dynamic enum items for stain color dropdown."""
    items = []
    colors = finish_colors.get_all_stain_colors()
    for i, name in enumerate(colors.keys()):
        is_custom = finish_colors.is_custom_color(name, 'stain')
        desc = f"Custom: {name}" if is_custom else name
        items.append((name, name, desc, i))
    if not items:
        items.append(('Natural', "Natural", "Natural", 0))
    return items


def get_paint_color_enum_items(self, context):
    """Dynamic enum items for paint color dropdown."""
    items = []
    colors = finish_colors.get_all_paint_colors()
    for i, name in enumerate(colors.keys()):
        is_custom = finish_colors.is_custom_color(name, 'paint')
        desc = f"Custom: {name}" if is_custom else name
        items.append((name, name, desc, i))
    if not items:
        items.append(('Arctic White', "Arctic White", "Arctic White", 0))
    return items


# ---- Sheet materials, shared with the closet library ----------------
# A frameless style names sheet goods from the closet library's
# materials blend, so a kitchen and the closet beside it pick from one
# list and read as one job. The interior is always the white melamine
# unless the cabinet is flagged Finished Interior.

INTERIOR_MATERIAL = 'White'


def _sheet_materials():
    from ..closets import materials_closets
    return materials_closets


# Toe kicks and base assemblies are built from structural 3/4" plywood
# whatever the cabinet's colours: "18mm Radiata Utility Ply VC" stock
# (48.5 x 96.5, about 0.72" actual). It is made here rather than added to
# the materials library, so it never shows in the Exterior / Interior lists.
STRUCTURAL_PLY_MATERIAL = '18mm Radiata Utility Ply VC'
STRUCTURAL_PLY_COLOR = (0.80, 0.66, 0.46, 1.0)
STRUCTURAL_PLY_THICKNESS = units.inch(0.72)
# The kick boards themselves. A Toe Kick Panel and its returns are the
# finished skin over the board, so they keep the style's finish.
STRUCTURAL_PLY_ROLES = frozenset({
    'TOE_KICK', 'LEFT_TOE_KICK', 'RIGHT_TOE_KICK', 'FILLER_KICK',
})


# A base assembly's loose toe skins are the finished faces over its
# frame, like a Toe Kick Panel, so they keep the style's finish.
FINISHED_SKIN_ROLES = frozenset({
    'LOOSE_KICK_FRONT', 'LOOSE_KICK_REAR', 'LOOSE_KICK_END_LEFT',
    'LOOSE_KICK_END_RIGHT',
})


def is_structural_ply_part(part_obj):
    """True for a part cut from the structural plywood: a toe kick board
    or any part of a base assembly / ladder base except its skins."""
    role = part_obj.get('hb_part_role')
    if role in FINISHED_SKIN_ROLES:
        return False
    if role in STRUCTURAL_PLY_ROLES:
        return True
    cur = part_obj
    while cur is not None:
        if cur.get('IS_BASE_ASSEMBLY') or cur.get('IS_FRAMELESS_LADDER_CAGE'):
            return True
        cur = cur.parent
    return False


def get_structural_ply_material():
    """The structural plywood material: the library's when it holds one
    by that name, otherwise made here."""
    m = _sheet_materials()
    mat = m.load_material(STRUCTURAL_PLY_MATERIAL)
    if mat is None:
        mat = bpy.data.materials.new(STRUCTURAL_PLY_MATERIAL)
        mat.use_nodes = True
        mat.diffuse_color = STRUCTURAL_PLY_COLOR
        bsdf = mat.node_tree.nodes.get('Principled BSDF')
        if bsdf is not None:
            bsdf.inputs['Base Color'].default_value = STRUCTURAL_PLY_COLOR
            bsdf.inputs['Roughness'].default_value = 0.8
    return mat


# Prefinished plywood interiors: sheet goods only a frameless cabinet's
# interior is offered in, so they are made here and stay out of the
# materials library both libraries list. Name -> display colour and the
# thickness the board really is.
INTERIOR_SHEET_MATERIALS = {
    'UV2S White Maple': {'color': (0.86, 0.76, 0.60, 1.0),
                         'thickness': units.inch(0.72)},
}


def load_interior_sheet_material(name):
    """An interior pick's material: the library's, or a prefinished
    plywood made here on first use. None when it is neither."""
    mat = _sheet_materials().load_material(name)
    spec = INTERIOR_SHEET_MATERIALS.get(name)
    if mat is None and spec is not None:
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        mat.diffuse_color = spec['color']
        bsdf = mat.node_tree.nodes.get('Principled BSDF')
        if bsdf is not None:
            bsdf.inputs['Base Color'].default_value = spec['color']
            bsdf.inputs['Roughness'].default_value = 0.4
    return mat


# ---- Custom material ------------------------------------------------
# A one-off sheet good the library does not hold: the style names it,
# with its SKU, sheet size and banding, and every slot set to Custom is
# cut from it. Saved as 1000, clear of the old by-place numbers and the
# stable ids (materials_closets leaves 1000 alone when it migrates).
CUSTOM_MATERIAL = 'CUSTOM'
CUSTOM_MATERIAL_NUMBER = 1000
CUSTOM_MATERIAL_TAG = 'hb_custom_material'
CUSTOM_MATERIAL_COLOR = (0.62, 0.55, 0.47, 1.0)
_CUSTOM_ITEM = (CUSTOM_MATERIAL, "Custom Material",
                "A one-off material that is not in the library: enter its "
                "name, SKU and sheet size on the style", 'NONE',
                CUSTOM_MATERIAL_NUMBER)
CUSTOM_SHEET_SLOTS = ('sheet_material', 'front_material',
                      'interior_sheet_material')
CUSTOM_BAND_SLOTS = ('edge_material', 'front_edge_material')

_sheet_enum_cache = None
_sheet_enum_base = None


def get_sheet_material_enum_items(self, context):
    """The library's sheet materials, then Custom Material. Cached on
    the library list it was built from."""
    global _sheet_enum_cache, _sheet_enum_base
    base = _sheet_materials().material_enum_items(self, context)
    if _sheet_enum_cache is None or base is not _sheet_enum_base:
        _sheet_enum_cache = list(base) + [_CUSTOM_ITEM]
        _sheet_enum_base = base
    return _sheet_enum_cache


_match_enum_cache = None
_match_enum_names = None


def get_match_material_enum_items(self, context):
    """Match Cabinet first, then the library's sheet materials. Cached
    (Blender keeps only references to a dynamic enum's strings) and
    rebuilt when the library's name list changes."""
    global _match_enum_cache, _match_enum_names
    m = _sheet_materials()
    names = tuple(m.get_material_names())
    if _match_enum_cache is None or names != _match_enum_names:
        items = [(m.MATCH, "Match Cabinet",
                  "Follow the cabinet material selection")]
        items += [(n, n, "") for n in names]
        items.append(_CUSTOM_ITEM)
        _match_enum_cache = items
        _match_enum_names = names
    return _match_enum_cache


_interior_enum_cache = None
_interior_enum_names = None
INTERIOR_STANDARD = 'STANDARD'


def get_interior_material_enum_items(self, context):
    """The standard white melamine first (what an unset pick reads as,
    so older styles keep their interior), Match Cabinet, then the
    library's sheet materials. Cached for the same reason as the match
    list above."""
    global _interior_enum_cache, _interior_enum_names
    m = _sheet_materials()
    names = tuple(m.get_material_names())
    if _interior_enum_cache is None or names != _interior_enum_names:
        items = [(INTERIOR_STANDARD, INTERIOR_MATERIAL,
                  "The standard %s melamine interior" % INTERIOR_MATERIAL),
                 (m.MATCH, "Match Cabinet",
                  "The interior in the cabinet material")]
        items += [(n, n, "") for n in names if n != INTERIOR_MATERIAL]
        # Numbered by name, so a colour added to the library never moves
        # a saved pick.
        items += [(n, n, "Prefinished plywood interior", 'NONE',
                   m.stable_id(n))
                  for n in INTERIOR_SHEET_MATERIALS if n not in names]
        items.append(_CUSTOM_ITEM)
        _interior_enum_cache = items
        _interior_enum_names = names
    return _interior_enum_cache


def _cabinets_wearing_style(style):
    """Every cabinet (and loose misc part) in the project assigned this
    style, by the index it holds in the main scene's pool."""
    main_scene = hb_project.get_main_scene()
    styles = main_scene.hb_frameless.cabinet_styles
    index = next((i for i, s in enumerate(styles)
                  if s.as_pointer() == style.as_pointer()), None)
    if index is None:
        return []
    found = []
    for scene in bpy.data.scenes:
        for obj in scene.objects:
            if not (obj.get('IS_FRAMELESS_CABINET_CAGE')
                    or obj.get('IS_FRAMELESS_PRODUCT_CAGE')
                    or obj.get('IS_FRAMELESS_MISC_PART')):
                continue
            if obj.get('CABINET_STYLE_INDEX', 0) == index:
                found.append(obj)
    return found


def _settle_ends(cabinet_obj):
    """Ask for the cabinet's finished ends to be read again: which kind
    one gets goes by the boards the style is cut from."""
    from . import exposure
    for scene in cabinet_obj.users_scene:
        exposure.request(scene)


def update_style_materials(self, context):
    """A material pick repaints every cabinet wearing this style, so
    the room follows the dropdown rather than waiting on Update
    Cabinets. Materials only -- nothing moves."""
    for obj in _cabinets_wearing_style(self):
        self.apply_materials_to_cabinet(obj)
        _settle_ends(obj)
    _repaint_appliance_panels(self)
    # A slot now cut from another material takes that material's
    # library thickness; one now cut from the exterior material takes
    # the exterior's.
    apply_material_default_thicknesses(self)
    link_style_thicknesses(self)
    push_style_thickness(self)


def _picture_grain_across(image):
    """True when the grain in a picture runs up it rather than across.
    A picture changes least along its grain; one with no clear direction
    is read as a sheet, its grain along the longer side."""
    key = 'hb_grain_across'
    if key in image:
        return bool(image[key])
    w, h = image.size
    across = h > w
    try:
        import numpy as np
        px = np.empty(w * h * image.channels, dtype=np.float32)
        image.pixels.foreach_get(px)
        gray = px.reshape(h, w, image.channels)[:, :, :3].mean(axis=2)
        step_x = float(np.abs(np.diff(gray, axis=1)).mean())
        step_y = float(np.abs(np.diff(gray, axis=0)).mean())
        if max(step_x, step_y) > 1.15 * min(step_x, step_y):
            across = step_x > step_y
    except Exception:
        pass
    image[key] = across
    return across


def _picture_tile(image, across, props):
    """(along the grain, across it) one copy of the picture covers. One
    shaped like the sheet is the whole sheet; anything else is a sample,
    repeated a meter at a time like the library materials."""
    w, h = image.size
    along_px, across_px = (h, w) if across else (w, h)
    aspect = along_px / across_px
    length = props.get('hb_sheet_length') or 0.0
    width = props.get('hb_sheet_width') or 0.0
    if length > 0.0 and width > 0.0 and abs(
            aspect * width / length - 1.0) < 0.1:
        return length, width
    return (1.0, 1.0 / aspect) if aspect >= 1.0 else (aspect, 1.0)


def _map_picture(mat, image, across, tile):
    """Run ``image`` into the material's base colour. Cut parts have no
    UV map, so it is mapped from object coordinates as the library
    materials are, with the grain along the part's length. The Mapping
    node comes first and keeps its rotation: it is what the grain-turned
    copies turn."""
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links

    def node(kind, idname):
        return (next((n for n in nodes if n.type == kind), None)
                or nodes.new(idname))

    bsdf = node('BSDF_PRINCIPLED', 'ShaderNodeBsdfPrincipled')
    tex = node('TEX_IMAGE', 'ShaderNodeTexImage')
    mapping = node('MAPPING', 'ShaderNodeMapping')
    coords = node('TEX_COORD', 'ShaderNodeTexCoord')
    turn = node('VECTOR_ROTATE', 'ShaderNodeVectorRotate')
    size = node('VECT_MATH', 'ShaderNodeVectorMath')
    tex.image = image
    turn.rotation_type = 'Z_AXIS'
    turn.inputs['Angle'].default_value = math.radians(90.0) if across else 0.0
    size.operation = 'MULTIPLY'
    along, wide = 1.0 / tile[0], 1.0 / tile[1]
    size.inputs[1].default_value = ((wide, along, 1.0) if across
                                    else (along, wide, 1.0))
    links.new(coords.outputs['Object'], mapping.inputs['Vector'])
    links.new(mapping.outputs['Vector'], turn.inputs['Vector'])
    links.new(turn.outputs['Vector'], size.inputs[0])
    links.new(size.outputs['Vector'], tex.inputs['Vector'])
    links.new(tex.outputs['Color'], bsdf.inputs['Base Color'])


def _custom_picture(image_path, current):
    """The picture at ``image_path``, kept in the project file so it still
    shows on a computer without the original. ``current`` is the one the
    material already has, which stands in for a file that is gone."""
    if not image_path:
        return None
    path = bpy.path.abspath(image_path)
    if not os.path.isfile(path):
        return current
    try:
        image = bpy.data.images.load(path, check_existing=True)
    except RuntimeError:
        return None
    if not image.size[0] or not image.size[1]:
        return None
    if image.packed_file is None:
        try:
            image.pack()
        except RuntimeError:
            pass
    return image


def _sync_custom_material(mat, name, image_path, props):
    """Name a custom material, stamp what it is, and show its picture
    (a plain colour without one)."""
    if mat.name != name:
        mat.name = name
    mat[CUSTOM_MATERIAL_TAG] = True
    for key, value in props.items():
        mat[key] = value
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    tex = next((n for n in nodes if n.type == 'TEX_IMAGE'), None)
    image = _custom_picture(image_path, tex.image if tex else None)
    if image is None:
        for n in [n for n in nodes if n.type in (
                'TEX_IMAGE', 'MAPPING', 'TEX_COORD', 'VECTOR_ROTATE',
                'VECT_MATH')]:
            nodes.remove(n)
        bsdf = (next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
                or nodes.new('ShaderNodeBsdfPrincipled'))
        bsdf.inputs['Base Color'].default_value = CUSTOM_MATERIAL_COLOR
        mat.diffuse_color = CUSTOM_MATERIAL_COLOR
        return
    across = _picture_grain_across(image)
    tile = _picture_tile(image, across, props)
    _map_picture(mat, image, across, tile)
    # The grain-turned and grain-matched copies were made from an earlier
    # picture: give them this one. A turned copy made before there was a
    # picture is dropped, to be made again from this material.
    for variant in list(bpy.data.materials):
        turned = variant.name in (name + " ROTATED", name + " GRAIN V")
        if not (turned or variant.name.startswith(name + " | Match ")):
            continue
        if variant.use_nodes and any(
                n.type == 'TEX_IMAGE' for n in variant.node_tree.nodes):
            _map_picture(variant, image, across, tile)
        elif turned:
            bpy.data.materials.remove(variant)


def update_custom_material(self, context):
    """A change to the custom material's name or picture repaints the
    cabinets using it; a style not using it has nothing to repaint."""
    if self.uses_custom_material():
        update_style_materials(self, context)


def _repaint_appliance_panels(style):
    """Panels on a standalone frameless appliance wear the style stamped
    on the appliance; ones in a cabinet were repainted with it."""
    main_scene = hb_project.get_main_scene()
    index = next((i for i, s in enumerate(main_scene.hb_frameless.cabinet_styles)
                  if s.as_pointer() == style.as_pointer()), None)
    if index is None:
        return
    from ..face_frame import appliance_panels
    for scene in bpy.data.scenes:
        for obj in scene.objects:
            if (obj.get('IS_APPLIANCE')
                    and obj.get('APPLIANCE_PANEL_STRUCTURE')
                    and obj.get('CABINET_STYLE_INDEX', 0) == index
                    and appliance_panels.panel_library(obj) == 'FRAMELESS'):
                appliance_panels.repaint_frameless(obj)


def update_style_overlay(self, context):
    """An overlay pick rebuilds every cabinet wearing this style: the
    doors and drawer fronts move, so this is the full pass Update
    Cabinets runs, done at once rather than behind a progress bar."""
    for obj in _cabinets_wearing_style(self):
        self.assign_style_to_cabinet(obj)
        hb_utils.run_calc_fix(context, obj)
        obj['CABINET_STYLE_NAME'] = self.name


def _closet_fronts():
    from ..closets import fronts_closets
    return fronts_closets


def _fronts_wearing_style(style):
    """Every door and drawer front in the project assigned this door
    style, by the index it holds in the main scene's pool."""
    main_scene = hb_project.get_main_scene()
    styles = main_scene.hb_frameless.door_styles
    index = next((i for i, s in enumerate(styles)
                  if s.as_pointer() == style.as_pointer()), None)
    if index is None:
        return []
    found = []
    for scene in bpy.data.scenes:
        for obj in scene.objects:
            if not (obj.get('IS_DOOR_FRONT') or obj.get('IS_DRAWER_FRONT')):
                continue
            if obj.get('DOOR_STYLE_INDEX', 0) == index:
                found.append(obj)
    return found


def update_door_style_fronts(self, context):
    """A pick on a door style restyles every front wearing it, so the
    room follows the dropdown rather than waiting on Update Fronts."""
    for obj in _fronts_wearing_style(self):
        self.assign_style_to_front(obj)


def front_door_style(front_obj):
    """The door style a front wears, by the index stamped on it, or
    None when the pool is empty."""
    main_scene = hb_project.get_main_scene()
    styles = main_scene.hb_frameless.door_styles
    if not len(styles):
        return None
    index = front_obj.get('DOOR_STYLE_INDEX', 0)
    return styles[index] if 0 <= index < len(styles) else styles[0]


def front_panel_material(front_obj, front_mat):
    """The centre-panel material for a front: glass when its door
    style asks for it, else the fronts material. Asked by every pass
    that paints a front, so a cabinet repaint cannot put wood back
    into a glass door."""
    style = front_door_style(front_obj)
    if style is None:
        return front_mat
    return style.resolve_panel_material(front_obj, front_mat)


def update_cabinet_style_name(self, context):
    """Update material names when cabinet style name changes."""
    new_name = self.name
    if self.material:
        self.material.name = new_name + " Finish"
    if self.material_rotated:
        self.material_rotated.name = new_name + " Finish ROTATED"
    if self.interior_material:
        self.interior_material.name = new_name + " Interior"
    if self.interior_material_rotated:
        self.interior_material_rotated.name = new_name + " Interior ROTATED"


class Frameless_Cabinet_Style(PropertyGroup):
    """Cabinet style defining wood, finish, interior, and door overlay settings."""
    
    name: StringProperty(
        name="Name",
        description="Cabinet style name",
        default="Style",
        update=update_cabinet_style_name,
    )  # type: ignore

    show_expanded: BoolProperty(
        name="Show Expanded",
        description="Show expanded style options",
        default=False
    )  # type: ignore
    
    # Wood/Material selection
    wood_species: EnumProperty(
        name="Wood Species",
        description="Wood species for cabinet exterior",
        items=[
            ('MAPLE', "Maple", "Maple wood"),
            ('OAK', "Oak", "Oak wood"),
            ('CHERRY', "Cherry", "Cherry wood"),
            ('WALNUT', "Walnut", "Walnut wood"),
            ('BIRCH', "Birch", "Birch wood"),
            ('HICKORY', "Hickory", "Hickory wood"),
            ('ALDER', "Alder", "Alder wood"),
            ('PAINT_GRADE', "Paint Grade", "Paint Grade"),
            ('CUSTOM_PROCEDURAL', "Custom Procedural", "Procedural wood material with custom parameters"),
            ('CUSTOM', "Custom Material", "Use a custom material from the file"),
        ],
        default='MAPLE'
    )  # type: ignore
    
    # Finish/Stain
    stain_color: EnumProperty(
        name="Stain Color",
        description="Stain color for cabinet finish",
        items=get_stain_color_enum_items,
    )  # type: ignore
    
    paint_color: EnumProperty(
        name="Paint Color",
        description="Paint color for cabinet finish",
        items=get_paint_color_enum_items,
    )  # type: ignore
    
    # Interior material
    interior_material_type: EnumProperty(
        name="Interior Material",
        description="Material for cabinet interior",
        items=[
            ('MAPLE_PLY', "UV Plywood", "UV plywood"),
            ('MATCHING', "Matching Exterior", "Use the same material as the exterior"),
            ('CUSTOM', "Custom Material", "Use a custom material from the file"),
        ],
        default='MAPLE_PLY'
    )  # type: ignore
    
    # Door overlay
    door_overlay_type: EnumProperty(
        name="Door Overlay",
        description="Door overlay style",
        items=[
            ('FULL', "Full Overlay", "Full overlay - doors cover frame completely"),
            ('HALF', "Half Overlay", "Half overlay - partial frame reveal"),
            ('INSET', "Inset", "Inset - doors sit inside frame"),
        ],
        default='FULL',
        update=update_style_overlay,
    )  # type: ignore

    # Sheet materials from the closet library's list. These replace the
    # wood species / stain / paint selection below, which stays declared
    # so older files still load but is no longer drawn.
    sheet_material: EnumProperty(
        name="Exterior Material",
        description="Sheet material for the cabinet exterior and, unless Fronts "
                    "says otherwise, the doors and drawer fronts",
        items=get_sheet_material_enum_items,
        update=update_style_materials,
    )  # type: ignore
    front_material: EnumProperty(
        name="Front Material",
        description="Door and drawer front material (Match Cabinet "
                    "follows the cabinet material)",
        items=get_match_material_enum_items,
        update=update_style_materials,
    )  # type: ignore
    interior_sheet_material: EnumProperty(
        name="Interior Material",
        description="Sheet material for the cabinet interior (Match "
                    "Cabinet = the cabinet material inside and out)",
        items=get_interior_material_enum_items,
        update=update_style_materials,
    )  # type: ignore
    edge_material: EnumProperty(
        name="Cabinet Edgebanding",
        description="Edgebanding on carcass parts (Match = the cabinet "
                    "material)",
        items=get_match_material_enum_items,
        update=update_style_materials,
    )  # type: ignore
    front_edge_material: EnumProperty(
        name="Front Edgebanding",
        description="Edgebanding on doors and drawer fronts (Match = "
                    "the fronts material)",
        items=get_match_material_enum_items,
        update=update_style_materials,
    )  # type: ignore

    # The one-off material a slot set to Custom Material is cut from.
    custom_material_name: StringProperty(
        name="Material Name",
        description="Name of the custom material, as it reads on the "
                    "drawings, reports and labels",
        default="",
        update=update_custom_material,
    )  # type: ignore
    custom_material_sku: StringProperty(
        name="Material SKU",
        description="SKU of the custom sheet material",
        default="",
        update=update_custom_material,
    )  # type: ignore
    custom_sheet_width: FloatProperty(
        name="Sheet Width",
        description="Width of a full sheet of the custom material",
        subtype='DISTANCE',
        default=units.inch(49.0),
        min=0.0,
        update=update_custom_material,
    )  # type: ignore
    custom_sheet_length: FloatProperty(
        name="Sheet Length",
        description="Length of a full sheet of the custom material",
        subtype='DISTANCE',
        default=units.inch(97.0),
        min=0.0,
        update=update_custom_material,
    )  # type: ignore
    custom_two_sided: BoolProperty(
        name="Same Both Faces",
        description="The custom sheet is made the same on both faces, so "
                    "a finished part is that material right through. Off: "
                    "its inside face takes the interior material",
        default=True,
        update=update_custom_material,
    )  # type: ignore
    custom_material_image: StringProperty(
        name="Material Image",
        description="A picture of the material, shown on the cabinets "
                    "that use it",
        subtype='FILE_PATH',
        default="",
        update=update_custom_material,
    )  # type: ignore
    custom_band_name: StringProperty(
        name="Edgebanding Name",
        description="Name of the custom edgebanding (blank = the "
                    "material name with Edgebanding after it)",
        default="",
        update=update_custom_material,
    )  # type: ignore
    custom_band_sku: StringProperty(
        name="Edgebanding SKU",
        description="SKU of the custom edgebanding",
        default="",
        update=update_custom_material,
    )  # type: ignore
    custom_band_unit: EnumProperty(
        name="Edgebanding Unit",
        description="How the custom edgebanding is bought",
        items=[
            ('ROLL', "Roll", "Bought by the roll"),
            ('FOOT', "Lineal Foot", "Bought by the lineal foot"),
        ],
        default='ROLL',
        update=update_custom_material,
    )  # type: ignore
    custom_band_roll_length: FloatProperty(
        name="Roll Length (ft)",
        description="Lineal feet of edgebanding on one roll",
        default=500.0,
        min=0.0,
        update=update_custom_material,
    )  # type: ignore
    custom_material: PointerProperty(
        name="Custom Material", type=bpy.types.Material)  # type: ignore
    custom_band_material: PointerProperty(
        name="Custom Edgebanding", type=bpy.types.Material)  # type: ignore

    # Thickness of the material behind each slot (0 = never set: the
    # room's Material Thickness). Edited through the properties below,
    # which keep every slot cut from one material at one thickness.
    exterior_thickness_store: FloatProperty(default=0.0, options={'HIDDEN'})# type: ignore
    interior_thickness_store: FloatProperty(default=0.0, options={'HIDDEN'})# type: ignore
    front_thickness_store: FloatProperty(default=0.0, options={'HIDDEN'})# type: ignore
    exterior_thickness: _thickness_prop(
        'exterior', "Exterior Thickness",
        "Thickness of the exterior material: finished sides and every "
        "part set to the exterior. Shared by every style using it")# type: ignore
    interior_thickness: _thickness_prop(
        'interior', "Interior Thickness",
        "Thickness of the interior material: unfinished sides, tops, "
        "bottoms, backs and shelves. Shared by every style using it")# type: ignore
    front_thickness: _thickness_prop(
        'front', "Fronts Thickness",
        "Thickness of the door and drawer front material. Shared by "
        "every style using it")# type: ignore

    # What the style is ordered with that the model does not build:
    # printed on the style section of the drawings.
    hinge_type: EnumProperty(
        name="Hinge Type",
        description="Hinge the style's doors are hung on",
        items=[
            ('SOFT_CLOSE_110', "110\u00b0 Soft Close",
             "Clip-on 110 degree hinge with integrated soft close"),
            ('STANDARD_110', "110\u00b0 Standard",
             "Clip-on 110 degree hinge, no soft close"),
            ('WIDE_170', "170\u00b0 Wide Angle",
             "Clip-on 170 degree hinge, for doors that open past a "
             "neighbour"),
            ('PUSH_OPEN', "Push to Open",
             "Hinge without a spring, opened by a push latch"),
        ],
        default='SOFT_CLOSE_110',
    )  # type: ignore
    pull_drilling: EnumProperty(
        name="Pull Drilling",
        description="Whether the shop drills the fronts for their pulls",
        items=[
            ('DRILLED', "Drilled", "Fronts are drilled for the pulls"),
            ('NOT_DRILLED', "Not Drilled",
             "Fronts ship undrilled; pulls are fitted on site"),
        ],
        default='DRILLED',
    )  # type: ignore

    # Additional style options
    edge_banding: EnumProperty(
        name="Edge Banding",
        description="Edge banding type",
        items=[
            ('MATCHING', "Matching Wood", "Matching wood edge banding"),
            ('CUSTOM', "Custom Material", "Use a custom material from the file"),
        ],
        default='MATCHING'
    )  # type: ignore

    material: bpy.props.PointerProperty(name="Material",type=bpy.types.Material)# type: ignore
    material_rotated: bpy.props.PointerProperty(name="Material Rotated",type=bpy.types.Material)# type: ignore
    interior_material: bpy.props.PointerProperty(name="Interior Material",type=bpy.types.Material)# type: ignore
    interior_material_rotated: bpy.props.PointerProperty(name="Interior Material Rotated",type=bpy.types.Material)# type: ignore

    custom_material: bpy.props.PointerProperty(name="Custom Exterior Material",type=bpy.types.Material)# type: ignore
    custom_interior_material: bpy.props.PointerProperty(name="Custom Interior Material",type=bpy.types.Material)# type: ignore
    custom_edge_material: bpy.props.PointerProperty(name="Custom Edge Material",type=bpy.types.Material)# type: ignore

    # Custom Procedural Material Properties
    custom_wood_color_1: bpy.props.FloatVectorProperty(
        name="Wood Color 1", subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(0.8, 0.65, 0.45), update=update_custom_procedural_material)# type: ignore
    custom_wood_color_2: bpy.props.FloatVectorProperty(
        name="Wood Color 2", subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(0.6, 0.45, 0.3), update=update_custom_procedural_material)# type: ignore
    custom_noise_scale_1: FloatProperty(name="Noise Scale 1", default=3.5, min=0.0, max=50.0, update=update_custom_procedural_material)# type: ignore
    custom_noise_scale_2: FloatProperty(name="Noise Scale 2", default=2.5, min=0.0, max=50.0, update=update_custom_procedural_material)# type: ignore
    custom_texture_variation_1: FloatProperty(name="Texture Variation 1", default=0.1, min=0.0, max=20.0, update=update_custom_procedural_material)# type: ignore
    custom_texture_variation_2: FloatProperty(name="Texture Variation 2", default=12.5, min=0.0, max=20.0, update=update_custom_procedural_material)# type: ignore
    custom_noise_detail: FloatProperty(name="Noise Detail", default=15.0, min=0.0, max=20.0, update=update_custom_procedural_material)# type: ignore
    custom_voronoi_detail_1: FloatProperty(name="Voronoi Detail 1", default=0.0, min=0.0, max=10.0, update=update_custom_procedural_material)# type: ignore
    custom_voronoi_detail_2: FloatProperty(name="Voronoi Detail 2", default=0.2, min=0.0, max=10.0, update=update_custom_procedural_material)# type: ignore
    custom_knots_scale: FloatProperty(name="Knots Scale", default=0.0, min=0.0, max=20.0, update=update_custom_procedural_material)# type: ignore
    custom_knots_darkness: FloatProperty(name="Knots Darkness", default=0.0, min=0.0, max=1.0, update=update_custom_procedural_material)# type: ignore
    custom_roughness: FloatProperty(name="Roughness", default=1.0, min=0.0, max=1.0, update=update_custom_procedural_material)# type: ignore
    custom_noise_bump_strength: FloatProperty(name="Noise Bump Strength", default=0.1, min=0.0, max=1.0, update=update_custom_procedural_material)# type: ignore
    custom_knots_bump_strength: FloatProperty(name="Knots Bump Strength", default=0.15, min=0.0, max=1.0, update=update_custom_procedural_material)# type: ignore
    custom_wood_bump_strength: FloatProperty(name="Wood Bump Strength", default=0.2, min=0.0, max=1.0, update=update_custom_procedural_material)# type: ignore
    show_custom_grain_options: BoolProperty(name="Show Grain Options", default=False)# type: ignore
    
    # Advanced color editing
    show_advanced_color: BoolProperty(
        name="Show Advanced Color Options",
        description="Show advanced shader parameters for color editing",
        default=False
    )  # type: ignore

    # ---- Materials --------------------------------------------------

    def _sheet(self, name, fallback=None):
        """A named sheet material from the library, or `fallback` when
        the selection says Match (or the library cannot supply it)."""
        m = _sheet_materials()
        if name in ('', m.MATCH):
            return fallback
        if name == CUSTOM_MATERIAL:
            return self.get_custom_material()
        return m.load_material(name) or fallback

    # ---- Custom material --------------------------------------------

    def uses_custom_material(self):
        return any(getattr(self, p) == CUSTOM_MATERIAL
                   for p in CUSTOM_SHEET_SLOTS + CUSTOM_BAND_SLOTS)

    def uses_custom_band(self):
        return any(getattr(self, p) == CUSTOM_MATERIAL
                   for p in CUSTOM_BAND_SLOTS)

    def custom_material_display_name(self):
        return (self.custom_material_name or "").strip() or "Custom Material"

    def custom_band_display_name(self):
        name = (self.custom_band_name or "").strip()
        return name or self.custom_material_display_name() + " Edgebanding"

    def get_custom_material(self):
        """The custom material, made on first use and kept in step with
        the style's name, SKU, sheet size and picture."""
        mat = self.custom_material
        if mat is None:
            mat = bpy.data.materials.new(self.custom_material_display_name())
            self.custom_material = mat
        _sync_custom_material(
            mat, self.custom_material_display_name(),
            self.custom_material_image,
            {'hb_material_sku': self.custom_material_sku,
             'hb_sheet_width': self.custom_sheet_width,
             'hb_sheet_length': self.custom_sheet_length})
        return mat

    def get_custom_band_material(self):
        """The custom edgebanding: the custom material's look under the
        banding's own name, SKU and unit."""
        mat = self.custom_band_material
        if mat is None:
            mat = bpy.data.materials.new(self.custom_band_display_name())
            self.custom_band_material = mat
        _sync_custom_material(
            mat, self.custom_band_display_name(),
            self.custom_material_image,
            {'hb_band_sku': self.custom_band_sku,
             'hb_band_unit': self.custom_band_unit,
             'hb_band_roll_length_ft': self.custom_band_roll_length,
             'hb_custom_band': True})
        return mat

    def get_finish_material(self):
        """(material, edge variant) for the cabinet's finished faces --
        the pair every caller that paints a finished end, a crown or a
        product front asks for."""
        m = _sheet_materials()
        mat = self._sheet(self.sheet_material) or m.load_material(
            m.DEFAULT_MATERIAL)
        return mat, m.rotated_variant(mat)

    def get_interior_material(self):
        """The style's interior pick: the standard white melamine unless
        it says otherwise. A Finished Interior cabinet runs the cabinet
        material through instead (see apply_materials_to_cabinet)."""
        m = _sheet_materials()
        pick = self.interior_sheet_material
        if pick == m.MATCH:
            mat, _ = self.get_finish_material()
        else:
            mat = None
            if pick == CUSTOM_MATERIAL:
                mat = self.get_custom_material()
            elif pick not in ('', INTERIOR_STANDARD):
                mat = load_interior_sheet_material(pick)
            mat = mat or m.load_material(INTERIOR_MATERIAL)
        return mat, m.rotated_variant(mat)

    def front_edge_color_name(self):
        """Name of the colour the fronts are banded in: the Front
        Edgebanding pick, through Match to the front material, then the
        cabinet material. None for a custom band (its sizes are unknown)."""
        m = _sheet_materials()
        for pick in (self.front_edge_material, self.front_material,
                     self.sheet_material):
            if pick == CUSTOM_MATERIAL:
                return None
            if pick not in ('', m.MATCH):
                return pick
        return m.DEFAULT_MATERIAL

    def get_front_material(self):
        finish, _ = self.get_finish_material()
        mat = self._sheet(self.front_material, finish)
        return mat, _sheet_materials().rotated_variant(mat)

    def get_edge_materials(self):
        """(cabinet edge, front edge): the banding, already turned so
        the grain runs along the edge."""
        m = _sheet_materials()
        finish, _ = self.get_finish_material()
        front, _ = self.get_front_material()

        def band(pick, fallback):
            if pick == CUSTOM_MATERIAL:
                return self.get_custom_band_material()
            return self._sheet(pick, fallback)
        return (m.rotated_variant(band(self.edge_material, finish)),
                m.rotated_variant(band(self.front_edge_material, front)))

    def interior_matches_exterior(self):
        """The interior is cut from the exterior material (one thickness)."""
        return (thickness_material(self, 'interior')
                == thickness_material(self, 'exterior'))

    def front_matches_exterior(self):
        return (thickness_material(self, 'front')
                == thickness_material(self, 'exterior'))

    def interior_is_prefinished_ply(self):
        """True when the interior is one of the prefinished plywoods."""
        return self.interior_sheet_material in INTERIOR_SHEET_MATERIALS

    def exterior_two_sided(self):
        """True when a part is the exterior or the interior material
        right through: the exterior is a board made the same both faces,
        or the interior is a prefinished plywood, which is too."""
        if self.interior_is_prefinished_ply():
            return True
        if self.sheet_material == CUSTOM_MATERIAL:
            return bool(self.custom_two_sided)
        from . import sheet_faces
        return sheet_faces.is_two_sided(self.sheet_material)

    def get_shelf_edge_material(self, finished_interior=False):
        """Banding for a loose shelf inside the box. It is read against
        the interior it sits in, so with the cabinet edge on Match it
        takes the interior material rather than the cabinet's; a picked
        cabinet edge, or a Finished Interior, bands it like the box."""
        m = _sheet_materials()
        if finished_interior or self.edge_material not in ('', m.MATCH):
            return self.get_edge_materials()[0]
        interior, _ = self.get_interior_material()
        return m.rotated_variant(interior)

    def apply_materials_to_cabinet(self, cabinet_obj):
        """Paint every cutpart under the cabinet. Carcass faces take the
        cabinet material where the part is flagged finished (Finish Top
        / Finish Bottom) and the interior material elsewhere -- or the
        cabinet material throughout on a Finished Interior cabinet. A
        cabinet material made the same both faces finishes a part right
        through or not at all (see sheet_faces).
        Fronts take the fronts material both sides. Edges take the
        matching banding. Five-piece fronts also get their stile / rail
        / panel materials, the rails turned so the grain runs across."""
        from ..common import turned_leg
        m = _sheet_materials()
        finish_mat, _ = self.get_finish_material()
        interior_mat, _ = self.get_interior_material()
        front_mat, _ = self.get_front_material()
        carcass_edge, front_edge = self.get_edge_materials()
        # The library textures read along a part's length. A door is
        # cut length-up, so the plain material is vertical grain on it
        # and the in-plane turn is what runs a rail across.
        front_across = m.vertical_variant(front_mat)
        finished_interior = cabinet_obj.get('Finished Interior', False)
        shelf_edge = self.get_shelf_edge_material(finished_interior)
        from . import edgebanding_frameless
        from . import part_material
        from . import sheet_faces
        from . import solver_frameless
        two_sided = self.exterior_two_sided()
        ply_lined = (self.interior_is_prefinished_ply()
                     and bool(cabinet_obj.get('IS_FRAMELESS_CABINET_CAGE')))

        parts = [child for child in cabinet_obj.children_recursive
                 if 'CABINET_PART' in child
                 and not child.get(solver_frameless.OWN_BOARD_KEY)]
        if (cabinet_obj.get('IS_FRAMELESS_MISC_PART')
                and 'CABINET_PART' in cabinet_obj):
            parts.append(cabinet_obj)

        ply_mat = None
        for child in parts:
            part = hb_types.GeoNodeObject(child)
            if child.get('IS_CABINET_FRONT'):
                top_mat = bottom_mat = front_mat
                edge = front_edge
            elif is_structural_ply_part(child):
                if ply_mat is None:
                    ply_mat = get_structural_ply_material()
                top_mat = bottom_mat = ply_mat
                edge = carcass_edge
            elif finished_interior:
                top_mat = bottom_mat = finish_mat
                edge = carcass_edge
            else:
                fin_top, fin_bottom = sheet_faces.finished_faces(
                    child, two_sided, ply_lined)
                top_mat = finish_mat if fin_top else interior_mat
                bottom_mat = finish_mat if fin_bottom else interior_mat
                edge = carcass_edge
            if edgebanding_frameless.is_loose_shelf(child):
                edge = shelf_edge
            # A part given its own material on its page keeps it.
            own = part_material.materials(child, self)
            if own is not None:
                top_mat, bottom_mat, edge = own

            part.set_input("Top Surface", top_mat)
            part.set_input("Bottom Surface", bottom_mat)
            # Carcass parts are banded only where an edge shows.
            edgebanding_frameless.apply_edges(child, edge)
            # A turned leg is a static mesh carrying its own material, taken
            # from Top Surface when it was turned; give it the new one.
            turned_leg.sync_static_material(child)

            # Shape modifiers (corner notches and the like) carry a
            # Material socket; five-piece fronts carry their members'.
            for mod in child.modifiers:
                if mod.type != 'NODES' or not mod.node_group:
                    continue
                tree_items = mod.node_group.interface.items_tree
                if 'Material' in tree_items:
                    hb_utils.set_gn_input(
                        mod, tree_items['Material'].identifier, top_mat)
                if 'Stile Material' in tree_items:
                    hb_utils.set_gn_input(
                        mod, tree_items['Stile Material'].identifier,
                        front_mat)
                if 'Rail Material' in tree_items:
                    hb_utils.set_gn_input(
                        mod, tree_items['Rail Material'].identifier,
                        front_across)
                if 'Panel Material' in tree_items:
                    hb_utils.set_gn_input(
                        mod, tree_items['Panel Material'].identifier,
                        front_panel_material(child, front_mat))

        # Matched fronts trade their face materials for ones mapped from
        # the run's grain reference.
        for child in parts:
            if child.get('IS_CABINET_FRONT'):
                grain_match.apply_to_front(child)

        # Finished ends show in the viewport in the marking colour.
        from . import finish_cues
        finish_cues.mark_cabinet(cabinet_obj)

    def assign_style_to_cabinet(self, cabinet_obj):
        #Assign Properties to Cabinet done in ops_hb_frameless.py

        #Update all cabinet parts with correct materials
        self.apply_materials_to_cabinet(cabinet_obj)
        push_cabinet_thickness(self, cabinet_obj)
        _settle_ends(cabinet_obj)
        from ..face_frame import props_hb_face_frame
        props_hb_face_frame.recolor_frameless(cabinet_obj)

        #Update cabinet door and drawer front overlays
        for child in cabinet_obj.children_recursive:
            if child.get('IS_FRAMELESS_OPENING_CAGE'):
                # Set Inset Front based on overlay type
                if 'Inset Front' in child:
                    child['Inset Front'] = (self.door_overlay_type == 'INSET')
                
                # Set Half Overlay properties based on overlay type
                # FULL: all half overlays False
                # HALF: all half overlays True (except where adjacent to cabinet edge)
                # INSET: half overlay doesn't matter, but set False for consistency
                is_half = (self.door_overlay_type == 'HALF')
                
                if 'Half Overlay Top' in child:
                    # Only set to half if not already overridden (e.g., stacked cabinets)
                    # Check if this is at the top of the cabinet
                    if not child.get('FORCE_HALF_OVERLAY_TOP', False):
                        child['Half Overlay Top'] = is_half
                        
                if 'Half Overlay Bottom' in child:
                    if not child.get('FORCE_HALF_OVERLAY_BOTTOM', False):
                        child['Half Overlay Bottom'] = is_half
                        
                if 'Half Overlay Left' in child:
                    if not child.get('FORCE_HALF_OVERLAY_LEFT', False):
                        child['Half Overlay Left'] = is_half
                        
                if 'Half Overlay Right' in child:
                    if not child.get('FORCE_HALF_OVERLAY_RIGHT', False):
                        child['Half Overlay Right'] = is_half

        #Update corner cabinet overlay properties (stored on cabinet root)
        is_half = (self.door_overlay_type == 'HALF')
        is_inset = (self.door_overlay_type == 'INSET')

        if 'Inset Front' in cabinet_obj:
            cabinet_obj['Inset Front'] = is_inset

        if 'Half Overlay Top' in cabinet_obj:
            cabinet_obj['Half Overlay Top'] = is_half

        if 'Half Overlay Bottom' in cabinet_obj:
            cabinet_obj['Half Overlay Bottom'] = is_half

        if 'Half Overlay Outer' in cabinet_obj:
            cabinet_obj['Half Overlay Outer'] = is_half

    def draw_cabinet_style_ui(self, layout, context):
        box = layout.box()
        box.prop(self, "name", text="Style Name")

        col = box.column(align=True)
        col.prop(self, "sheet_material", text="Exterior")
        col.prop(self, "front_material", text="Fronts")
        col.prop(self, "interior_sheet_material", text="Interior")

        col = box.column(align=True)
        col.label(text="Material Thickness:")
        col.prop(self, "exterior_thickness", text="Exterior")
        if not self.interior_matches_exterior():
            col.prop(self, "interior_thickness", text="Interior")
        if not self.front_matches_exterior():
            col.prop(self, "front_thickness", text="Fronts")

        col = box.column(align=True)
        col.label(text="Edgebanding:")
        col.prop(self, "edge_material", text="Cabinet Edge")
        col.prop(self, "front_edge_material", text="Front Edge")

        if self.uses_custom_material():
            col = box.column(align=True)
            col.label(text="Custom Material:")
            col.prop(self, "custom_material_name", text="Name")
            col.prop(self, "custom_material_sku", text="SKU")
            col.prop(self, "custom_sheet_width", text="Sheet Width")
            col.prop(self, "custom_sheet_length", text="Sheet Length")
            if self.sheet_material == CUSTOM_MATERIAL:
                col.prop(self, "custom_two_sided", text="Same Both Faces")
            col.prop(self, "custom_material_image", text="Picture")
        if self.uses_custom_band():
            col = box.column(align=True)
            col.label(text="Custom Edgebanding:")
            col.prop(self, "custom_band_name", text="Name")
            col.prop(self, "custom_band_sku", text="SKU")
            col.prop(self, "custom_band_unit", text="Unit")
            if self.custom_band_unit == 'ROLL':
                col.prop(self, "custom_band_roll_length",
                         text="Roll Length (ft)")

        box.prop(self, "door_overlay_type", text="Door Overlay")

        # Action buttons
        row = box.row()
        row.scale_y = 1.3
        row.operator("hb_frameless.assign_cabinet_style_to_selected_cabinets", text="Assign Style", icon='BRUSH_DATA')
        
        row = box.row()
        row.scale_y = 1.3
        if context.window_manager.home_builder.progress < 1.0:
            row.progress(
                text=str(int(context.window_manager.home_builder.progress * 100)) + "%",
                factor=context.window_manager.home_builder.progress
            )
        else:
            row.operator("hb_frameless.update_cabinets_from_style", text="Update Cabinets", icon='FILE_REFRESH')
            row.operator("hb_frameless.update_cabinet_materials", text="", icon='MATERIAL')


class HB_UL_cabinet_styles(UIList):
    """UIList for displaying cabinet styles."""
    
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False, icon='MATERIAL')


class HB_UL_door_styles(UIList):
    """UIList for displaying door styles."""
    
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False)
        # Show door type indicator
        if item.door_type == 'SLAB':
            row.label(text="", icon='MESH_PLANE')
        else:
            row.label(text="", icon='MOD_LATTICE')


def edge_colors_by_3mm(context):
    """(colours not made in 3mm, colours that are) over the room's
    cabinet styles' front banding, sorted. A custom band counts as made
    in 3mm (its sizes are unknown, so nothing is taken away)."""
    m = _sheet_materials()
    lacking, made = set(), set()
    try:
        styles = hb_project.get_main_scene().hb_frameless.cabinet_styles
    except Exception:
        styles = ()
    for style in styles:
        name = style.front_edge_color_name()
        if name is not None and name in m.NO_3MM_EDGE_COLORS:
            lacking.add(name)
        else:
            made.add(name or CUSTOM_MATERIAL)
    return sorted(lacking), sorted(made)


class Frameless_Door_Style(PropertyGroup):
    """Door/Drawer Front style: one of the closet library's front
    presets, its centre panel, and how its edges are banded.

    The presets (fronts_closets.FRONT_STYLES) carry the frame widths
    and the miter flag, so a kitchen and the closet beside it offer the
    same fronts. The construction props further down are the previous
    per-style dimensions; they stay declared so older files load but
    are no longer drawn or read."""

    front_style: EnumProperty(
        name="Front Style",
        description="Door and drawer front style for every front "
                    "wearing this style",
        items=lambda self, context: _closet_fronts().FRONT_STYLES,
        update=update_door_style_fronts,
    )  # type: ignore
    panel_type: EnumProperty(
        name="Door Panel",
        description="Center panel on 5-piece doors: wood or glass",
        items=lambda self, context: _sheet_materials().PANEL_TYPES,
        update=update_door_style_fronts,
    )  # type: ignore
    door_edgeband: EnumProperty(
        name="Door Edgebanding",
        description="How thick the fronts' edgebanding is bought. "
                    "Companion systems read it for what a front's "
                    "edges cost and how long they take to run",
        items=[('1MM', "1mm", "Standard 1mm edgebanding"),
               ('3MM', "3mm", "Heavy 3mm edgebanding")],
        default='1MM',
        update=update_door_style_fronts,
    )  # type: ignore
    grain_match: EnumProperty(
        name="Grain Match",
        description="Carry the grain from front to front across a run, "
                    "as if the fronts were cut from one sheet",
        items=grain_match.GRAIN_MATCH_ITEMS,
        default='NONE',
        update=update_door_style_fronts,
    )  # type: ignore
    
    show_expanded: BoolProperty(
        name="Show Expanded",
        description="Show expanded style options",
        default=False
    )  # type: ignore
    
    # Door construction type
    door_type: EnumProperty(
        name="Door Type",
        description="Door construction type",
        items=[
            ('SLAB', "Slab", "Solid slab door"),
            ('5_PIECE', "5 Piece", "5-piece frame and panel door"),
        ],
        default='SLAB'
    )  # type: ignore
    
    # Panel/Center material
    panel_material: EnumProperty(
        name="Panel Material",
        description="Material for door panel center",
        items=[
            ('MATCH_CABINET', "Match Cabinet", "Match cabinet style material"),
            ('GLASS', "Glass", "Glass panel"),
        ],
        default='MATCH_CABINET'
    )  # type: ignore
    
    # Outside profile object (for routing/edge detail)
    outside_profile: PointerProperty(
        name="Outside Profile",
        type=bpy.types.Object
    )  # type: ignore
    
    # Inside profile object (for frame inner edge)
    inside_profile: PointerProperty(
        name="Inside Profile", 
        type=bpy.types.Object
    )  # type: ignore
    
    # 5 Piece Door Dimensions
    stile_width: FloatProperty(
        name="Stile Width",
        description="Width of left and right stiles",
        default=units.inch(2.0),
        unit='LENGTH',
        precision=4
    )  # type: ignore
    
    rail_width: FloatProperty(
        name="Rail Width",
        description="Width of top and bottom rails",
        default=units.inch(2.0),
        unit='LENGTH',
        precision=4
    )  # type: ignore
    
    # Mid Rail Options
    add_mid_rail: BoolProperty(
        name="Add Mid Rail",
        description="Add a horizontal mid rail",
        default=False
    )  # type: ignore
    
    center_mid_rail: BoolProperty(
        name="Center Mid Rail",
        description="Center the mid rail vertically",
        default=True
    )  # type: ignore
    
    mid_rail_width: FloatProperty(
        name="Mid Rail Width",
        description="Width of the mid rail",
        default=units.inch(2.0),
        unit='LENGTH',
        precision=4
    )  # type: ignore
    
    mid_rail_location: FloatProperty(
        name="Mid Rail Location",
        description="Distance from bottom of door to mid rail (if not centered)",
        default=units.inch(12.0),
        unit='LENGTH',
        precision=4
    )  # type: ignore
    
    # Panel Options
    panel_thickness: FloatProperty(
        name="Panel Thickness",
        description="Thickness of the center panel",
        default=units.inch(0.5),
        unit='LENGTH',
        precision=4
    )  # type: ignore
    
    panel_inset: FloatProperty(
        name="Panel Inset",
        description="How far panel is inset from frame face",
        default=units.inch(0.25),
        unit='LENGTH',
        precision=4
    )  # type: ignore
    
    # Edge Profile
    edge_profile_type: EnumProperty(
        name="Edge Profile",
        description="Edge profile for slab doors",
        items=[
            ('SQUARE', "Square", "Square edge"),
            ('EASED', "Eased", "Slightly rounded edge"),
            ('OGEE', "Ogee", "Ogee profile"),
            ('BEVEL', "Bevel", "Beveled edge"),
            ('ROUNDOVER', "Roundover", "Rounded edge"),
        ],
        default='SQUARE'
    )  # type: ignore

    def get_parent_cabinet_style(self, front_obj):
        """Find the parent cabinet and return its cabinet style.
        
        Walks up the object hierarchy to find the cabinet cage,
        then returns the cabinet style associated with it.
        """
        from ... import hb_project
        
        # Walk up the hierarchy to find the cabinet
        current = front_obj
        cabinet_obj = None
        while current:
            if current.get('IS_FRAMELESS_CABINET_CAGE'):
                cabinet_obj = current
                break
            current = current.parent
        
        if not cabinet_obj:
            return None
        
        # Get the cabinet style index
        style_index = cabinet_obj.get('CABINET_STYLE_INDEX', 0)
        
        # Get cabinet styles from main scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless
        
        if style_index < len(props.cabinet_styles):
            return props.cabinet_styles[style_index]
        elif len(props.cabinet_styles) > 0:
            return props.cabinet_styles[0]
        
        return None

    def resolve_panel_material(self, front_obj, front_mat):
        """The centre-panel material this style gives a front. Drawer
        fronts always keep the wood panel; on doors a glass pick
        replaces it. Clear glass reuses the generated door-panel glass
        (the library's plain glass does not read as glass in render);
        mirror and frosted come from the materials library."""
        panel_type = self.panel_type or 'Vertical Grain'
        is_door = bool(front_obj.get('IS_DOOR_FRONT'))
        if not is_door or panel_type == 'Vertical Grain':
            front_obj['hb_panel_type'] = 'Vertical Grain'
            front_obj['IS_PREP_FOR_GLASS'] = False
            return front_mat
        glass = None
        if panel_type == 'Clear Glass':
            glass = get_or_create_glass_material()
        if glass is None:
            glass = _sheet_materials().load_material(panel_type)
        front_obj['hb_panel_type'] = panel_type
        front_obj['IS_PREP_FOR_GLASS'] = glass is not None
        return glass if glass is not None else front_mat

    def _strip_front(self, front_obj):
        for mod in list(front_obj.modifiers):
            if mod.type == 'NODES' and 'Door Style' in mod.name:
                front_obj.modifiers.remove(mod)

    def assign_style_to_front(self, front_obj):
        """Style the front (see _assign_style_to_front), then put its
        faces on the grain this style asks for."""
        result = self._assign_style_to_front(front_obj)
        if result is not False:
            grain_match.apply_to_front(front_obj)
        return result

    def _assign_style_to_front(self, front_obj):
        """Assign this door style to a door or drawer front object.

        Slab strips the 'Door Style' modifier; any other preset adds or
        updates the shared CPM_5PIECEDOOR modifier with the preset's
        widths and miter flag, the closet library's quarter-inch flush
        panel, and grain-correct member materials from the cabinet's
        style. Doors taller than 45.5" get a centred mid rail.

        Returns:
            True if the style was applied
            False if the object is not a front
            A message string when the front is too small for the preset
            (it is left a slab)
        """
        from . import types_frameless
        from ... import hb_types

        if 'IS_DOOR_FRONT' in front_obj:
            front = types_frameless.CabinetDoor(front_obj)
            is_drawer = False
        elif 'IS_DRAWER_FRONT' in front_obj:
            front = types_frameless.CabinetDrawerFront(front_obj)
            is_drawer = True
        else:
            return False

        fronts = _closet_fronts()
        style = self.front_style or 'SLAB'
        front_obj['DOOR_STYLE_NAME'] = self.name
        front_obj['DOOR_EDGEBAND'] = self.door_edgeband
        spec = fronts._SPECS.get(style)
        if spec is None:
            self._strip_front(front_obj)
            self.resolve_panel_material(front_obj, None)
            return True

        stile_in, rail_in, drawer_rail_in, miter = spec
        stile = units.inch(stile_in)
        rail = units.inch(drawer_rail_in if is_drawer else rail_in)

        # Frameless fronts are cut length-up: Length is the height.
        try:
            front_height = front.get_input("Length")
            front_width = front.get_input("Width")
        except Exception:
            return "Could not read front dimensions"
        min_h, min_w = fronts._MIN_SIZES.get(style, (0.0, 0.0))
        if (front_height < units.inch(min_h)
                or front_width < units.inch(min_w)
                or front_width < 2.0 * stile + units.inch(1.0)
                or front_height < 2.0 * rail + units.inch(1.0)):
            self._strip_front(front_obj)
            return "Front too small for %s" % style

        existing = None
        for mod in front_obj.modifiers:
            if mod.type == 'NODES' and 'Door Style' in mod.name:
                existing = mod
                break
        if existing is not None:
            door_style_mod = hb_types.CabinetPartModifier()
            door_style_mod.obj = front_obj
            door_style_mod.mod = existing
        else:
            door_style_mod = front.add_part_modifier('CPM_5PIECEDOOR',
                                                     'Door Style')

        door_style_mod.set_input("Left Stile Width", stile)
        door_style_mod.set_input("Right Stile Width", stile)
        door_style_mod.set_input("Top Rail Width", rail)
        door_style_mod.set_input("Bottom Rail Width", rail)
        door_style_mod.set_input("Use Miter", miter)
        door_style_mod.set_input("Panel Thickness", fronts._PANEL_THICKNESS)
        door_style_mod.set_input("Panel Inset", fronts._PANEL_INSET)

        # A tall door gets a centred mid rail, as a pantry door would.
        tall = (not is_drawer) and front_height > units.inch(45.5)
        try:
            door_style_mod.set_input("Add Mid Rail", tall)
            if tall:
                door_style_mod.set_input("Mid Rail Width", rail)
                door_style_mod.set_input("Center Mid Rail", True)
        except Exception:
            pass  # Input may not exist on all door style modifiers

        # Members take the cabinet style's fronts material; the plain
        # material reads vertical on a length-up door, so the rails get
        # the in-plane turn. The panel follows this style's pick.
        cabinet_style = self.get_parent_cabinet_style(front_obj)
        if cabinet_style:
            front_mat, _ = cabinet_style.get_front_material()
            door_style_mod.set_input("Stile Material", front_mat)
            door_style_mod.set_input(
                "Rail Material", _sheet_materials().vertical_variant(front_mat))
            door_style_mod.set_input(
                "Panel Material", self.resolve_panel_material(front_obj, front_mat))
        return True

    def _draw_edgeband(self, col, context):
        """Offer only the band thicknesses the room's front colours are
        made in. When none of them comes in 3mm, a 1mm style shows the
        size as a label; a style already set to 3mm keeps its dropdown
        with a warning, so it can be put back to 1mm."""
        lacking, made = edge_colors_by_3mm(context)
        if lacking and not made:
            if self.door_edgeband == '1MM':
                col.label(text="Edgebanding: 1mm (%s not made in 3mm)"
                          % ", ".join(lacking))
                return
            col.prop(self, "door_edgeband", text="Edgebanding")
            warn = col.box()
            warn.alert = True
            warn.label(text="%s not made in 3mm edgebanding"
                       % ", ".join(lacking), icon='ERROR')
            return
        col.prop(self, "door_edgeband", text="Edgebanding")
        if lacking and self.door_edgeband == '3MM':
            col.label(text="%s not made in 3mm" % ", ".join(lacking),
                      icon='INFO')

    def draw_door_style_ui(self, layout, context):
        """Draw the UI for this door style."""
        box = layout.box()
        box.prop(self, "name", text="Style Name")

        col = box.column(align=True)
        col.prop(self, "front_style", text="Front Style")
        col.prop(self, "panel_type", text="Door Panel")
        self._draw_edgeband(col, context)
        col.prop(self, "grain_match", text="Grain")

        # Assign button
        row = box.row()
        row.scale_y = 1.3
        row.operator("hb_frameless.assign_door_style_to_selected_fronts", text="Assign Style", icon='BRUSH_DATA')
        
        # Update fronts button
        row = box.row()
        row.scale_y = 1.3
        row.operator("hb_frameless.update_fronts_from_style", text="Update Fronts", icon='FILE_REFRESH')


class CalculatorCabinet(PropertyGroup):
    """Property group for calculator cabinet data used in Adjust Cabinet Sizes."""
    cabinet_obj: PointerProperty(name="Cabinet Object", type=bpy.types.Object) # type: ignore
    is_equal: BoolProperty(name="Equal Width", default=True) # type: ignore
    cabinet_width: FloatProperty(name="Width", subtype='DISTANCE', unit='LENGTH', precision=5) # type: ignore


class Crown_Detail(PropertyGroup):
    """Crown molding detail stored as a reference to a detail scene."""
    
    # Reference to the detail scene where the crown profile is drawn
    detail_scene_name: StringProperty(
        name="Detail Scene",
        description="Name of the detail scene containing the crown profile"
    )  # type: ignore
    
    description: StringProperty(
        name="Description", 
        description="Description of this crown molding detail",
        default=""
    )  # type: ignore
    
    def get_detail_scene(self):
        """Get the detail scene object, if it exists."""
        if self.detail_scene_name and self.detail_scene_name in bpy.data.scenes:
            return bpy.data.scenes[self.detail_scene_name]
        return None


class Toe_Kick_Detail(PropertyGroup):
    """Toe kick detail stored as a reference to a detail scene."""
    
    detail_scene_name: StringProperty(
        name="Detail Scene",
        description="Name of the detail scene containing the toe kick profile"
    )  # type: ignore
    
    description: StringProperty(
        name="Description", 
        description="Description of this toe kick detail",
        default=""
    )  # type: ignore
    
    def get_detail_scene(self):
        """Get the detail scene object, if it exists."""
        if self.detail_scene_name and self.detail_scene_name in bpy.data.scenes:
            return bpy.data.scenes[self.detail_scene_name]
        return None


class HB_UL_toe_kick_details(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        layout.prop(item, "name", text="", emboss=False, icon='MOD_LINEART')


class Upper_Bottom_Detail(PropertyGroup):
    """Upper cabinet bottom detail stored as a reference to a detail scene."""
    
    detail_scene_name: StringProperty(
        name="Detail Scene",
        description="Name of the detail scene containing the upper bottom profile"
    )  # type: ignore
    
    description: StringProperty(
        name="Description", 
        description="Description of this upper bottom detail",
        default=""
    )  # type: ignore
    
    def get_detail_scene(self):
        """Get the detail scene object, if it exists."""
        if self.detail_scene_name and self.detail_scene_name in bpy.data.scenes:
            return bpy.data.scenes[self.detail_scene_name]
        return None


class HB_UL_upper_bottom_details(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        layout.prop(item, "name", text="", emboss=False, icon='MOD_LINEART')


class HB_MT_crown_detail_library(bpy.types.Menu):
    """Menu for loading crown details from library."""
    bl_label = "Crown Detail Library"
    bl_idname = "HB_MT_crown_detail_library"
    
    def draw(self, context):
        from ... import hb_detail_library
        
        layout = self.layout
        
        # Check if we're in a crown detail view - show save option
        is_crown_detail = context.scene.get('IS_CROWN_DETAIL', False)
        if is_crown_detail:
            layout.operator("home_builder_details.save_to_library", 
                           text="Save Current Crown Detail", icon='FILE_NEW')
            layout.separator()
        
        # List saved crown details
        crown_details = hb_detail_library.get_library_details(detail_type="crown")
        
        if crown_details:
            layout.label(text="Load from Library:", icon='FILE_FOLDER')
            for detail in crown_details:
                op = layout.operator("home_builder_details.create_from_library",
                                    text=detail.get("name", "Unnamed"), 
                                    icon='IMPORT')
                op.filepath = detail.get("filepath", "")
                op.name = detail.get("name", "Crown Detail")
        else:
            layout.label(text="No saved crown details", icon='INFO')
        
        layout.separator()
        layout.operator("home_builder_details.open_library_folder",
                       text="Open Library Folder", icon='FILE_FOLDER')


class HB_UL_crown_details(UIList):
    """UIList for displaying crown details."""
    
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False, icon='MOD_SIMPLEDEFORM')
        # Show if scene exists
        if item.get_detail_scene():
            row.label(text="", icon='CHECKMARK')
        else:
            row.label(text="", icon='ERROR')


class Frameless_Scene_Props(PropertyGroup):   
    
    frameless_selection_mode: EnumProperty(name="Frameless Selection Mode",
                    items=[('Cabinets',"Cabinets","Cabinets"),
                           ('Bays',"Bays","Bays"),
                           ('Openings',"Openings","Openings"),
                           ('Interiors',"Interiors","Interiors"),
                           ('Parts',"Parts","Parts")],
                    default='Cabinets',
                    update=update_frameless_selection_mode)# type: ignore
    # Editable size labels drawn by dim_edit_overlay in Cabinets / Bays /
    # Openings modes. Per scene so a room can hide them; cycled from the
    # HUD's Sizes pill (All -> Cabinet -> Selected -> None).
    # SELECTED_CABINET keeps every label on a cabinet the selection
    # belongs to; SELECTED keeps only the labels whose cage belongs to the
    # current selection. No update callback -- the HUD's click handler
    # tags the redraw.
    selection_mode_sizes_scope: EnumProperty(
        name="Size Labels",
        items=[
            ('ALL', "All", "Show size labels on every cabinet"),
            ('SELECTED_CABINET', "Selected Cabinet",
             "Show every size label on the cabinets the selection is "
             "part of"),
            ('SELECTED', "Selected Object",
             "Show size labels only for the selected objects"),
            ('OFF', "None", "Hide size labels"),
        ],
        default='ALL',
    )  # type: ignore

    #UI OPTIONS
    frameless_tabs: EnumProperty(name="Frameless Tabs",
                       items=[('LIBRARY',"Library","Library"),
                              ('OPTIONS',"Options","Options")],
                       default='LIBRARY')# type: ignore  

    show_cabinet_sizes: BoolProperty(name="Show Cabinet Sizes",description="Show Cabinet Sizes.",default=True)# type: ignore
    show_cabinet_library: BoolProperty(name="Show Cabinet Library",description="Show Cabinet Library.",default=True)# type: ignore
    show_corner_cabinet_library: BoolProperty(name="Show Corner Cabinet Library",description="Show Corner Cabinet Library.",default=False)# type: ignore
    show_appliance_library: BoolProperty(name="Show Appliance Library",description="Show Appliance Library.",default=False)# type: ignore
    show_part_library: BoolProperty(name="Show Part Library",description="Show Part Library.",default=False)# type: ignore
    show_user_library: BoolProperty(name="Show User Library",description="Show User Library.",default=False)# type: ignore

    cabinet_group_category: EnumProperty(
        name="Group Category",
        description="Select cabinet group category",
        items=get_cabinet_group_category_items,
    )# type: ignore
    show_elevation_templates: BoolProperty(name="Show Elevation Templates",description="Show Elevation Templates.",default=False)# type: ignore
    show_general_options: BoolProperty(name="Show General Options",description="Show General Options.",default=False)# type: ignore
    show_handle_options: BoolProperty(name="Show Handle Options",description="Show Handle Options.",default=False)# type: ignore
    show_front_options: BoolProperty(name="Show Front Options",description="Show Front Options.",default=False)# type: ignore
    show_drawer_options: BoolProperty(name="Show Drawer Options",description="Show Drawer Options.",default=False)# type: ignore
    show_crown_details: BoolProperty(name="Show Crown Details",description="Show Crown Details.",default=False)# type: ignore
    show_molding: BoolProperty(name="Show Molding",description="Show Molding.",default=False)# type: ignore
    show_toe_kick_details: BoolProperty(name="Show Toe Kick Details",description="Show Toe Kick Details.",default=False)# type: ignore
    show_upper_bottom_details: BoolProperty(name="Show Upper Bottom Details",description="Show Upper Bottom Details.",default=False)# type: ignore

    # Calculator cabinets for Adjust Cabinet Sizes operator
    calculator_cabinets: CollectionProperty(name="Calculator Cabinets", type=CalculatorCabinet) # type: ignore
    show_countertop_options: BoolProperty(name="Show Countertop Options",description="Show Countertop Options.",default=False)# type: ignore
    show_cabinet_styles: BoolProperty(name="Show Cabinet Styles",description="Show Cabinet Styles.",default=False)# type: ignore

    # CABINET STYLES
    cabinet_styles: CollectionProperty(type=Frameless_Cabinet_Style, name="Cabinet Styles")# type: ignore
    active_cabinet_style_index: IntProperty(name="Active Cabinet Style Index", default=0)# type: ignore

    #CABINET OPTIONS
    fill_cabinets: bpy.props.BoolProperty(name="Fill Cabinets",default = True)# type: ignore

    # The filler placement stands in an inside corner, and the one the
    # library's Wall Scribe Filler part comes in at.
    corner_filler_width: FloatProperty(
        name="Wall Scribe Filler Width",
        description="Face width of the filler that closes an inside corner",
        default=units.inch(1.5), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    # How two runs meet in an inside corner (blind_corner).
    blind_corner_void: FloatProperty(
        name="Blind Corner Void",
        description="How far a blind corner cabinet is held off the corner",
        default=units.inch(1.0), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    blind_corner_reveal: FloatProperty(
        name="Blind Corner Reveal",
        description=("From the front of one run's boxes to the doors of the "
                     "other, on both sides of a blind corner. It is also the "
                     "width of the filler beside the blind cabinet"),
        default=units.inch(3.0), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    corner_filler_return: FloatProperty(
        name="Wall Scribe Filler Return",
        description="Depth of the return leg behind a wall scribe filler's face",
        default=units.inch(3.0), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    scribe_filler_flush_with_doors: BoolProperty(
        name="Flush With Doors",
        description=("New wall scribe fillers stand out in the plane of the "
                     "doors. Off, their face is flush with the carcass front"),
        default=False)  # type: ignore
    scribe_filler_toe_kick_piece: BoolProperty(
        name="Toe Kick Piece",
        description=("New wall scribe fillers and voided corners on a base "
                     "or tall cabinet come in with a kick piece under the "
                     "face. Off, they stop at the toe kick"),
        default=False)  # type: ignore

    base_exterior: EnumProperty(name="Base Exterior",
                               items=[('Doors',"Doors","Doors"),
                                      ('Door Drawer','Door Drawer','Door Drawer'),
                                      ('2 Drawers','2 Drawers','2 Drawers'),
                                      ('3 Drawers','3 Drawers','3 Drawers'),
                                      ('4 Drawers','4 Drawers','4 Drawers'),
                                      ('Open','Open','Open')],
                               default='Door Drawer')# type: ignore

    include_drawer_boxes: bpy.props.BoolProperty(name="Include Drawer Boxes",default = True,update=update_include_drawer_boxes)# type: ignore

    base_corner_type: EnumProperty(name="Base Corner Type",
                               items=[('Diagonal Corner','Diagonal Corner','Diagonal Corner'),
                                      ('Pie Cut Corner','Pie Cut Corner','Pie Cut Corner'),
                                      ('Pie Cut 2 Drawer Base','Pie Cut 2 Drawer Base','Pie Cut 2 Drawer Base'),
                                      ('Pie Cut 3 Drawer Base','Pie Cut 3 Drawer Base','Pie Cut 3 Drawer Base'),
                                      ('Pie Cut 4 Drawer Base','Pie Cut 4 Drawer Base','Pie Cut 4 Drawer Base')],
                               default='Pie Cut Corner')# type: ignore  

    upper_corner_type: EnumProperty(name="Upper Corner Type",
                               items=[('Diagonal Corner','Diagonal Corner','Diagonal Corner'),
                                      ('Diagonal Stacked Corner','Diagonal Stacked Corner','Diagonal Stacked Corner'),
                                      ('Pie Cut Corner','Pie Cut Corner','Pie Cut Corner'),
                                      ('Pie Cut Stacked Corner','Pie Cut Stacked Corner','Pie Cut Stacked Corner')],
                               default='Pie Cut Corner')# type: ignore  

    upper_and_tall_corner_type: EnumProperty(name="Upper Corner Type",
                               items=[('Diagonal','Diagonal','Diagonal'),
                                      ('Diagonal Stacked','Diagonal Stacked','Diagonal Stacked'),
                                      ('Pie Cut','Pie Cut','Pie Cut'),
                                      ('Pie Cut Stacked','Pie Cut Stacked','Pie Cut Stacked')],
                               default='Diagonal')# type: ignore   

    #APPLIANCE SIZES
    refrigerator_height: FloatProperty(name="Refrigerator Height",
                                         description="Default Refrigerator height",
                                         default=units.inch(62.0),
                                         unit='LENGTH',
                                         precision=4)# type: ignore   

    refrigerator_cabinet_width: FloatProperty(name="Refrigerator Cabinet Width",
                                         description="Default Refrigerator cabinet width",
                                         default=units.inch(38.0),
                                         unit='LENGTH',
                                         precision=4)# type: ignore

    range_width: FloatProperty(name="Range Width",
                               description="Default Dishwasher Width",
                               default=units.inch(36.0),
                               unit='LENGTH',
                               precision=4)# type: ignore     

    dishwasher_width: FloatProperty(name="Dishwasher Width",
                                    description="Default Dishwasher Width",
                                    default=units.inch(24.0),
                                    unit='LENGTH',
                                    precision=4)# type: ignore

    #CABINET SIZES
    default_top_cabinet_clearance: FloatProperty(name="Default Top Cabinet Clearance",
                                                 description="Clearance to Hold Top Cabinets from Ceiling",
                                                 default=units.inch(12.0),
                                                 unit='LENGTH',
                                                 precision=4,
                                                 update=update_top_cabinet_clearance)# type: ignore              

    default_wall_cabinet_location: FloatProperty(name="Default Wall Cabinet Location",
                                                 description="Distance from Floor to Bottom of Wall Cabinet",
                                                 default=units.inch(54.0),
                                                 unit='LENGTH',
                                                 precision=4,
                                                 update=update_wall_cabinet_location)# type: ignore

    upper_position_by: EnumProperty(
        name="Place Uppers By",
        description="Whether upper cabinets are placed by the height of "
                    "their bottom or of their top above the floor",
        items=[('BOTTOM', "Dim to Floor",
                "Uppers are placed by the floor to the bottom of the "
                "cabinet"),
               ('TOP', "Dim to Top",
                "Uppers are placed by the floor to the top of the "
                "cabinet; changing the upper height keeps the tops")],
        default='BOTTOM',
        update=update_upper_position_by)  # type: ignore

    default_upper_top_height: FloatProperty(
        name="Upper Cabinet Dim to Top",
        description="Distance from the floor to the top of an upper "
                    "cabinet",
        default=units.inch(84.0),
        unit='LENGTH',
        precision=4,
        update=update_upper_top_height)  # type: ignore

    upper_height_anchor: EnumProperty(
        name="Upper Height Keeps",
        description="Which edge of an upper cabinet stays where it is "
                    "when its height is changed",
        items=[('TOP', "Top", "The top stays; the cabinet grows or "
                              "shrinks along its bottom"),
               ('BOTTOM', "Bottom", "The bottom stays; the cabinet grows "
                                    "or shrinks along its top")],
        default='TOP')# type: ignore

    default_cabinet_width: FloatProperty(name="Default Cabinet Width",
                                                 description="Default width for cabinets",
                                                 default=units.inch(36.0),
                                                 unit='LENGTH',
                                                 precision=4)# type: ignore
        
    base_cabinet_depth: FloatProperty(name="Base Cabinet Depth",
                                                 description="Default depth for base cabinets",
                                                 default=units.inch(23.125),
                                                 unit='LENGTH',
                                                 precision=4)# type: ignore
    
    base_cabinet_height: FloatProperty(name="Base Cabinet Height",
                                                  description="Default height for base cabinets",
                                                  default=units.inch(34.5),
                                                  unit='LENGTH',
                                                  precision=4)# type: ignore
    
    base_inside_corner_size: FloatProperty(name="Base Inside Corner Size",
                                           description="Default width and depth for the inside base corner cabinets",
                                           default=units.inch(36.0),
                                           unit='LENGTH',
                                           precision=4)# type: ignore
    
    tall_inside_corner_size: FloatProperty(name="Tall Inside Corner Size",
                                           description="Default width and depth for the inside tall corner cabinets",
                                           default=units.inch(36.0),
                                           unit='LENGTH',
                                           precision=4)# type: ignore

    upper_inside_corner_size: FloatProperty(name="Upper Inside Corner Size",
                                           description="Default width and depth for the inside upper corner cabinets",
                                           default=units.inch(24.0),
                                           unit='LENGTH',
                                           precision=4)# type: ignore

    tall_cabinet_depth: FloatProperty(name="Tall Cabinet Depth",
                                                 description="Default depth for tall cabinets",
                                                 default=units.inch(25.5),
                                                 unit='LENGTH',
                                                 precision=4)# type: ignore
    
    tall_cabinet_height: FloatProperty(name="Tall Cabinet Height",
                                                  description="Default height for tall cabinets",
                                                  default=units.inch(84.0),
                                                  unit='LENGTH',
                                                  precision=4)# type: ignore
    
    upper_cabinet_depth: FloatProperty(name="Upper Cabinet Depth",
                                                  description="Default depth for upper cabinets",
                                                  default=units.inch(13.0),
                                                  unit='LENGTH',
                                                  precision=4)# type: ignore
    
    upper_cabinet_height: FloatProperty(name="Upper Cabinet Height",
                                                   description="Default height for upper cabinets",
                                                   default=units.inch(30),
                                                   unit='LENGTH',
                                                   precision=4,
                                                   update=update_upper_cabinet_height)# type: ignore

    override_tall_upper_heights: BoolProperty(
        name="Set Tall and Upper Heights",
        description="Type the tall and upper cabinet heights instead of "
                    "working them out from the ceiling height and the "
                    "top cabinet clearance",
        default=False,
        update=update_override_tall_upper_heights)  # type: ignore

    base_width_blind: FloatProperty(name="Base Width Blind",
                                               description="Default width for base blind corner cabinets",
                                               default=units.inch(39.0),
                                               unit='LENGTH',
                                               precision=4)# type: ignore
    
    tall_width_blind: FloatProperty(name="Tall Width Blind",
                                               description="Default width for tall blind corner cabinets",
                                               default=units.inch(39.0),
                                               unit='LENGTH',
                                               precision=4)# type: ignore

    upper_width_blind: FloatProperty(name="Upper Width Blind",
                                                description="Default width for upper blind corner cabinets",
                                                default=units.inch(27.0),
                                                unit='LENGTH',
                                                precision=4)# type: ignore
    
    tall_cabinet_split_height: FloatProperty(name="Tall Cabinet Split Height",
                                                  description="Default height for the bottom opening of the tall split cabinet",
                                                  default=units.inch(54),
                                                  unit='LENGTH',
                                                  precision=4)# type: ignore

    upper_top_stacked_cabinet_height: FloatProperty(name="Upper Cabinet Top Stacked Height",
                                    description="Default height for the top opening of the upper cabinet stacked",
                                    default=units.inch(15),
                                    unit='LENGTH',
                                    precision=4)# type: ignore
    
    #CABINET GENERAL CONSTRUCTION OPTIONS
    show_machining: bpy.props.BoolProperty(name="Show Machining",default = True,update=update_show_machining)# type: ignore

    highlight_raw_edges: BoolProperty(
        name="Highlight Raw Edges",
        description="Show the edges that get no edgebanding in a soft red "
                    "instead of the board colour, so they stand out from "
                    "the interior and exterior materials",
        get=_get_highlight_raw_edges,
        set=_set_highlight_raw_edges)# type: ignore

    auto_finished_ends: BoolProperty(
        name="Automatic Finished Ends",
        description="Finish the ends of cabinets that show, and leave the "
                    "ends a wall, an appliance or other cabinets cover "
                    "unfinished. An end set by hand stays as it was set",
        default=True,
        update=update_auto_finished_ends)# type: ignore

    default_finished_end: EnumProperty(
        name="Default Finished End",
        description="What an end that shows is given",
        items=[('FINISHED', "Finished Side", "The cabinet side itself in the finish material"),
               ('SLAB', "Applied Finished End", "A finished slab panel applied over the side"),
               ('5PIECE', "Applied 5-Piece Panel", "A five-piece panel matching the doors")],
        default='FINISHED',
        update=update_auto_finished_ends)# type: ignore

    applied_end_to_floor: BoolProperty(
        name="Applied Finished End To Floor",
        description="An applied finished end runs down to the floor and "
                    "covers the end of the toe kick. Off, it stops at the "
                    "bottom of the cabinet, leaving the toe kick open",
        default=True,
        update=update_applied_end_to_floor)# type: ignore

    default_finished_back: EnumProperty(
        name="Default Finished Back",
        description="What a back that shows is given: one no wall and no "
                    "other cabinet stands behind, as on an island",
        items=[('UNFINISHED', "Unfinished", "Backs are left unfinished"),
               ('FINISHED', "Finished Back", "The cabinet back itself in the finish material"),
               ('SLAB', "Applied Finished End", "A finished slab panel applied behind the cabinet's own back"),
               ('5PIECE', "Applied 5-Piece Panel", "A five-piece panel matching the doors")],
        default='FINISHED',
        update=update_auto_finished_ends)# type: ignore

    applied_back_to_floor: BoolProperty(
        name="Applied Back To Floor",
        description="An applied back runs down to the floor. Off, it stops "
                    "at the toe kick, leaving the toe space open behind "
                    "the cabinet",
        default=True,
        update=update_applied_back_to_floor)# type: ignore

    default_carcass_part_thickness: FloatProperty(name="Default Carcass Part Thickness",
                                                 description="Every material's thickness. Set one material's "
                                                             "own thickness on a cabinet style",
                                                 default=units.inch(.75),
                                                 unit='LENGTH',
                       update=update_material_thickness_default)# type: ignore

    default_front_thickness: FloatProperty(
        name="Front Thickness",
        description="Thickness new doors and drawer fronts start at. "
                    "A cabinet style's Fronts thickness sets its cabinets' fronts",
        default=units.inch(.75),
        min=0.0,
        unit='LENGTH')# type: ignore

    back_tongue_length: FloatProperty(name="Back Tongue Engagement",
                                      description="How far the back runs into the grooves in the sides, bottom and top. "
                                                  "0 builds the back between the sides, sitting on the bottom",
                                      default=units.inch(.25),
                                      min=0.0,
                                      unit='LENGTH',
                       update=update_back_tongue_length)# type: ignore

    back_inset: FloatProperty(name="Back Inset",
                              description="How far a captured back stands in from the back edge of the sides, "
                                          "bottom and top. The grooves move with it",
                              default=units.inch(.03125),
                              min=0.0,
                              unit='LENGTH',
                       update=update_back_tongue_length)# type: ignore

    corner_back_inset: FloatProperty(name="Corner Back Inset",
                                     description="How far the captured backs of corner cabinets (pie cut and diagonal) "
                                                 "stand in from the back of the case. Straight cabinets use Back Inset",
                                     default=units.inch(.25),
                                     min=0.0,
                                     unit='LENGTH',
                       update=update_back_tongue_length)# type: ignore

    default_toe_kick_height: FloatProperty(name="Default Toe Kick Height",
                                                 description="",
                                                 default=units.inch(4),
                                                 unit='LENGTH',
                       update=update_toe_kick_defaults)# type: ignore
    
    default_toe_kick_setback: FloatProperty(name="Default Toe Kick Setback",
                                                 description="",
                                                 default=units.inch(2.5),
                                                 unit='LENGTH',
                       update=update_toe_kick_defaults)# type: ignore
    
    default_loose_finished_skin: BoolProperty(
        name="Loose Finished Skin",
        description="New base assemblies come in with loose finished toe "
                    "skins on the faces that show. Bases already in the "
                    "room keep their own setting",
        default=False)  # type: ignore

    default_linear_toe_skins: BoolProperty(
        name="Toe Skins in Linear Lengths",
        description="Loose finished toe skins on new base assemblies are "
                    "sent as full lengths to cut on site, rather than cut "
                    "to size. Bases already in the room keep their own "
                    "setting",
        default=True)  # type: ignore

    default_toe_kick_type: EnumProperty(name="Toe Kick Type",
                       items=[('Notch Ends to Floor',"Notch Ends to Floor","Notch Ends to Floor"),
                              ('Ladder Style',"Ladder Style","Ladder Style"),
                              ('Floating',"Floating","Floating"),
                              ('Leg Levelers',"Leg Levelers","Leg Levelers")],
                       default='Ladder Style',
                       update=update_toe_kick_defaults)# type: ignore

    default_leg_leveler_inset: FloatProperty(name="Default Leg Leveler Inset",
                                                 description="Distance from edge of cabinet to leg leveler",
                                                 default=units.inch(2.0),
                                                 unit='LENGTH',
                       update=update_toe_kick_defaults)# type: ignore

    base_top_construction: EnumProperty(name="Base Top Construction",
                       items=[('Stretchers',"Stretchers","Stretchers"),
                              ('Full Top',"Full Top","Full Top")],
                       default='Full Top',
                       update=update_base_top_default)# type: ignore

    # A rectangular hole through a base cabinet's full top: a hand hold
    # for moving the cabinet and a reach-in for screwing it to the wall.
    base_top_hand_hole: BoolProperty(name="Hand Hole in Base Tops",
                       description="Cut a rectangular hand hole through the full top of base cabinets. "
                                   "Cabinets under 16in wide or deep get a 5in x 3in hole centered in the top. "
                                   "Skipped on finished interiors and cabinets over 60in tall",
                       default=True,
                       update=update_back_tongue_length)# type: ignore

    base_top_hand_hole_margin: FloatProperty(name="Hand Hole Margin",
                       description="Material left around the hand hole on every side of the top",
                       default=units.inch(5.0),
                       min=units.inch(1.0),
                       unit='LENGTH',
                       update=update_back_tongue_length)# type: ignore

    base_assembly_max_length: FloatProperty(name="Base Assembly Max Length",
                                            description="Longest single base assembly, set from the length of the kick stock sheet less its trim; a longer run is built as several bases butted end to end",
                                            default=units.inch(95.0),
                                            min=units.inch(12.0),
                                            unit='LENGTH')# type: ignore

    finished_bottom_max_length: FloatProperty(name="Applied Bottom Max Length",
                                              description="Longest panel applied under a run of upper cabinets; a longer run is cut at a cabinet joint",
                                              default=units.inch(96.0),
                                              min=units.inch(12.0),
                                              unit='LENGTH')# type: ignore

    equal_drawer_stack_heights: BoolProperty(name="Equal Drawer Stack Heights", 
                                             description="Check this make all drawer stack heights equal. Otherwise the Top Drawer Height will be set.", 
                                                        default=False)# type: ignore
    
    top_drawer_front_height: FloatProperty(name="Top Drawer Front Height",
                                           description="Height of the top drawer front on new cabinets; the opening behind it is worked out from it",
                                           default=units.inch(6.0),
                                           unit='LENGTH')# type: ignore

    # Crown molding: the closet library's profiles, run along every
    # cabinet tall enough (see molding_frameless).
    crown_profile: EnumProperty(
        name="Crown Profile",
        description="Profile used by Add Crown Molding",
        items=molding_frameless.profile_enum_items,
        update=molding_frameless.update_profile)  # type: ignore

    door_styles: CollectionProperty(type=Frameless_Door_Style, name="Door Styles")# type: ignore
    active_door_style_index: IntProperty(name="Active Door Style Index", default=0)# type: ignore
    seed_door_shelves: BoolProperty(
        name="Shelves Behind Doors",
        description="Put adjustable shelves behind the doors of a new "
                    "door opening. Turn this off to add doors and "
                    "nothing else",
        default=True)  # type: ignore

    selected_template: StringProperty(
        name="Selected Template",
        description="Currently selected elevation template",
        default=""
    )  # type: ignore

    # CROWN DETAILS
    crown_details: CollectionProperty(type=Crown_Detail, name="Crown Details")# type: ignore
    active_crown_detail_index: IntProperty(name="Active Crown Detail Index", default=0)# type: ignore

    # TOE KICK DETAILS
    toe_kick_details: CollectionProperty(type=Toe_Kick_Detail, name="Toe Kick Details")# type: ignore
    active_toe_kick_detail_index: IntProperty(name="Active Toe Kick Detail Index", default=0)# type: ignore

    # UPPER BOTTOM DETAILS
    upper_bottom_details: CollectionProperty(type=Upper_Bottom_Detail, name="Upper Bottom Details")# type: ignore
    active_upper_bottom_detail_index: IntProperty(name="Active Upper Bottom Detail Index", default=0)# type: ignore

    
    #CABINET PULL OPTIONS
    current_door_pull_object: PointerProperty(type=bpy.types.Object)# type: ignore
    current_drawer_front_pull_object: PointerProperty(type=bpy.types.Object)# type: ignore
    current_leg_leveler_object: PointerProperty(type=bpy.types.Object)# type: ignore

    pull_dim_from_edge: FloatProperty(name="Pull Distance From Edge",
                                                 description="Distance from Edge of Door to center of pull",
                                                 default=units.inch(2.0),
                                                 unit='LENGTH',
                                                 update=update_pull_locations)# type: ignore

    pull_vertical_location_base: FloatProperty(name="Pull Vertical Location Base",
                                                 description="Distance from Top of Base Door to Top of Pull",
                                                 default=units.inch(1.5),
                                                 unit='LENGTH',
                                                 update=update_pull_locations)# type: ignore

    pull_vertical_location_tall: FloatProperty(name="Pull Vertical Location Base",
                                                 description="Distance from Bottom of Tall Door to Center of Pull",
                                                 default=units.inch(45),
                                                 unit='LENGTH',
                                                 update=update_pull_locations)# type: ignore

    pull_vertical_location_upper: FloatProperty(name="Pull Vertical Location Base",
                                                 description="Distance from Bottom of Upper Door to Bottom of Pull",
                                                 default=units.inch(1.5),
                                                 unit='LENGTH',
                                                 update=update_pull_locations)# type: ignore

    pull_vertical_location_drawers: FloatProperty(name="Pull Vertical Location Drawers",
                                                 description="Distance from Top of Drawer Front to Center of Pull",
                                                 default=units.inch(1.5),
                                                 unit='LENGTH',
                                                 update=update_pull_locations)# type: ignore
    
    show_hinges: door_hinges.switch_property()# type: ignore
    show_drawer_slides: drawer_slides.switch_property()# type: ignore
    door_handle_type: EnumProperty(
        name="Door Handle",
        description="How doors are opened, unless a door has its own",
        items=edge_pulls.HANDLE_TYPES, default='PULL',
        update=update_handle_types)# type: ignore
    drawer_handle_type: EnumProperty(
        name="Drawer Handle",
        description="How drawer and pullout fronts are opened, unless a front has its own",
        items=edge_pulls.HANDLE_TYPES, default='PULL',
        update=update_handle_types)# type: ignore
    tab_pull_width: FloatProperty(name="Tab Pull Width",
                                  description="Length of a tab pull along its edge",
                                  default=units.inch(2.0), unit='LENGTH',
                                  update=update_handle_types)# type: ignore

    center_pulls_on_drawer_front: BoolProperty(name="Center Pulls on Drawer Front", 
                                                        description="Check this to center pulls on drawer fronts. Otherwise vertical location will be used.", 
                                                        default=True,
                                                        update=update_pull_locations)# type: ignore

    # Pull selection from library
    pull_category: EnumProperty(
        name="Pull Category",
        description="Select pull category",
        items=get_pull_category_enum_items,
    )# type: ignore

    door_pull_selection: EnumProperty(
        name="Door Pull",
        description="Handle on every door",
        items=get_closet_pull_enum_items,
        update=update_pull_selection,
    )# type: ignore

    drawer_pull_selection: EnumProperty(
        name="Drawer Pull",
        description="Handle on every drawer front",
        items=get_closet_pull_enum_items,
        update=update_pull_selection,
    )# type: ignore

    custom_pull_size: FloatProperty(
        name="Pull Size",
        description="Center to center of the Custom pull's mounting holes",
        default=0.096, min=0.01, unit='LENGTH', precision=4,
        update=update_pull_selection,
    )# type: ignore

    pull_finish: EnumProperty(
        name="Pull Finish",
        description="Finish on every pull",
        items=get_pull_finish_enum_items,
        update=update_pull_finish,
    )# type: ignore

    # COUNTERTOP OPTIONS
    countertop_thickness: FloatProperty(name="Countertop Thickness",
                                        description="Thickness of the countertop slab. With the counter height in use, changing it keeps the counter height and resizes the base cabinets",
                                        default=units.inch(1.5),
                                        unit='LENGTH',
                                        set_transform=set_countertop_thickness)# type: ignore

    use_counter_height: BoolProperty(name="Use Counter Height",
                                     description="Build countertops to a set counter height. Adding countertops stands the base cabinets under them at the counter height less the countertop thickness. Off, base cabinets keep the base cabinet height from the cabinet sizes",
                                     default=False)# type: ignore

    counter_height: FloatProperty(name="Counter Height",
                                  description="Floor to the top of the countertop",
                                  default=units.inch(36.0),
                                  unit='LENGTH',
                                  precision=4,
                                  set_transform=set_counter_height)# type: ignore

    countertop_overhang_front: FloatProperty(name="Countertop Front Overhang",
                                              description="Overhang past the front of cabinets",
                                              default=units.inch(1.0),
                                              unit='LENGTH')# type: ignore

    countertop_overhang_sides: FloatProperty(name="Countertop Side Overhang",
                                              description="Overhang past exposed ends of cabinets",
                                              default=units.inch(1.0),
                                              unit='LENGTH')# type: ignore

    countertop_overhang_back: FloatProperty(name="Countertop Back Overhang",
                                             description="Overhang past the back of cabinets toward wall",
                                             default=units.inch(0.0),
                                             unit='LENGTH')# type: ignore

    countertop_construction: EnumProperty(
        name="Countertop Type",
        description="How the countertops are built. The laminate types "
                    "measure the front overhang off the door faces and "
                    "run ends against a wall to the wall plus a trim "
                    "scribe instead of overhanging",
        items=[
            ('STANDARD', "Standard", "A slab at the thickness and "
             "overhangs set below"),
            ('SLAB', "Laminate Slab", "Laminate on a 1-1/8\" core with "
             "a backer, 1-1/4\" overall"),
            ('BUILT_UP', "Built-Up", "3/4\" deck on 3/4\" build-up "
             "strips, laminated after, 1-1/2\" overall"),
        ],
        default='STANDARD',
        update=update_countertop_construction)  # type: ignore

    countertop_buildup_front: FloatProperty(
        name="Front Build-Up",
        description="Width of the build-up strip under a built-up top's "
                    "front edge (and across its finished ends)",
        default=units.inch(4.0), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    countertop_buildup_middle: FloatProperty(
        name="Middle Build-Up",
        description="Width of the build-up strip centred under a built-up "
                    "top",
        default=units.inch(3.0), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    countertop_buildup_back: FloatProperty(
        name="Back Build-Up",
        description="Width of the build-up strip under a built-up top's "
                    "back edge",
        default=units.inch(3.0), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore
    countertop_buildup_back_gap: FloatProperty(
        name="Build-Up Clearance",
        description="How far the build-up stands off the wall at the back "
                    "and at an end with no finished edge",
        default=units.inch(0.25), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore

    countertop_laminate_edge: EnumProperty(
        name="Laminate Edge",
        description="How a built-up countertop's front and finished ends "
                    "are edged. A laminate slab is always banded 3mm",
        items=[
            ('SELF', "Laminate Self Edge", "Laminate over the edges, "
             "trimmed flush"),
            ('PVC_3MM', "3mm Banding", "3mm edgebanding matching the top"),
        ],
        default='SELF',
        update=update_countertop_laminate_edge)  # type: ignore
    countertop_max_length: FloatProperty(
        name="Max Length",
        description="Longest piece a laminate countertop is made in. "
                    "Longer tops are cut with field joints, placed on "
                    "cabinet seams clear of sinks and moved with Field "
                    "Joints on the countertop's right-click menu",
        default=units.inch(144.0), min=units.inch(12.0), unit='LENGTH',
        precision=4)  # type: ignore
    countertop_as_products: BoolProperty(
        name="Build as Products",
        description="Add Countertops builds laminate countertops as the "
                    "library's countertop product: parts with their own "
                    "cut sizes, one for each piece between field joints. "
                    "Off draws each top as one shape. Tops that are not "
                    "plain rectangles are drawn either way",
        default=True)  # type: ignore
    countertop_draw_bolts: BoolProperty(
        name="Draw Bolts",
        description="Draw the joints of new laminate countertops up with "
                    "draw bolts: across field joints and where one "
                    "countertop butts another, with the pockets in the "
                    "underside of both. Draw Bolts on a countertop's "
                    "right-click menu switches one already built",
        default=True)  # type: ignore
    countertop_corner_style: EnumProperty(
        name="Corners",
        description="The front corners of a laminate countertop's "
                    "finished ends",
        items=[
            ('SQUARE', "Square", "Square front corners"),
            ('RADIUS', "Radius", "Rounded front corners, at the radius "
             "below"),
        ],
        default='SQUARE',
        update=update_countertop_corner_style)  # type: ignore
    countertop_corner_radius: FloatProperty(
        name="Corner Radius",
        description="Radius on the front corners of a laminate "
                    "countertop's finished ends when Corners is Radius. "
                    "Choosing Radius, the type or the edge sets what that "
                    "edge is normally made with (3\" banded, 2\" self "
                    "edge); type another value to override it",
        default=0.0, min=0.0, unit='LENGTH', precision=4,
        update=update_countertop_corner_radius)  # type: ignore
    countertop_fridge_overhang: FloatProperty(
        name="Refrigerator Overhang",
        description="Overhang a laminate countertop's finished end takes "
                    "where it stands beside a refrigerator",
        default=units.inch(0.25), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore

    countertop_trim_scribe: FloatProperty(
        name="Trim Scribe",
        description="Extra length a laminate countertop gets at each end "
                    "that runs into a wall, for scribing to it",
        default=units.inch(0.5), min=0.0, unit='LENGTH',
        precision=4)  # type: ignore

    drawer_box_system: EnumProperty(
        name="Drawer Box",
        description="The drawer box system every frameless drawer is "
                    "built with - the closet library's systems, sized to "
                    "their standard heights and lengths, or boxes sized "
                    "to each drawer's own clearances",
        items=drawer_box_system_items,
        default=_DRAWER_BOX_DEFAULT,
        update=update_drawer_box_system)  # type: ignore

    countertop_edge: EnumProperty(
        name="Countertop Edge",
        description="Edge profile the countertops are ordered with",
        items=[
            ('SQUARE', "Square", "Square edge"),
            ('EASED', "Eased", "Square edge, arrises eased"),
            ('BEVEL', "Bevel", "Bevelled edge"),
            ('HALF_BULLNOSE', "Half Bullnose", "Top edge rounded over"),
            ('BULLNOSE', "Full Bullnose", "Both edges rounded over"),
        ],
        default='EASED',
    )  # type: ignore
    countertop_splash: EnumProperty(
        name="Countertop Splash",
        description="Backsplash the countertops are ordered with",
        items=[
            ('NONE', "None", "No backsplash"),
            ('STANDARD', "Standard", "A low splash at the wall"),
            ('FULL', "Full Height", "Splash up to the upper cabinets"),
        ],
        default='STANDARD',
    )  # type: ignore
    countertop_splash_height: FloatProperty(
        name="Splash Height", default=units.inch(4.0), min=0.0, unit='LENGTH',
        precision=4,
        description="Height of a standard backsplash",
    )  # type: ignore
    # Trim is ordered in sticks of one length; drawings count the sticks
    # each trim run needs.
    trim_stick_length: FloatProperty(
        name="Trim Stick Length", default=units.inch(96.0), min=0.0,
        unit='LENGTH', precision=4,
        description="Length trim is ordered in (0 = list total lengths "
                    "only)",
    )  # type: ignore

    countertop_material: EnumProperty(
        name="Countertop Material",
        description="The laminate the frameless countertops are surfaced "
                    "in - the closet library's countertop materials. "
                    "Changing it repaints every frameless top in the room",
        items=countertop_material_items,
        update=update_countertop_material)  # type: ignore


    def ensure_default_style(self):
        """Ensure at least one cabinet style exists."""

        # Get Cabinet Styles from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        if len(props.cabinet_styles) == 0:
            style = props.cabinet_styles.add()
            style.name = "Default Style"
    
    def get_active_style(self):
        """Get the currently active cabinet style."""

        # Get Cabinet Styles from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        if props.active_cabinet_style_index < len(props.cabinet_styles):
            return props.cabinet_styles[props.active_cabinet_style_index]
        return props.cabinet_styles[0]

    def draw_cabinet_styles_ui(self, layout, context):
        """Draw the cabinet styles UI section."""
        # Get Cabinet Styles from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        # UIList for styles
        row = layout.row()
        row.template_list(
            "HB_UL_cabinet_styles", "",
            props, "cabinet_styles",
            props, "active_cabinet_style_index",
            rows=3
        )
        
        # Add/Remove buttons
        col = row.column(align=True)
        col.operator("hb_frameless.add_cabinet_style", icon='ADD', text="")
        col.operator("hb_frameless.remove_cabinet_style", icon='REMOVE', text="")
        col.separator()
        col.operator("hb_frameless.duplicate_cabinet_style", icon='DUPLICATE', text="")
        
        # Active style properties
        if props.cabinet_styles and props.active_cabinet_style_index < len(props.cabinet_styles):
            style = props.cabinet_styles[props.active_cabinet_style_index]
            style.draw_cabinet_style_ui(layout, context)
        layout.prop(props, 'highlight_raw_edges')
        layout.prop(props, 'show_hinges', text="Show Hinges in 3D")

    def ensure_default_door_style(self):
        """Ensure at least one door style exists."""
        # Get Door Styles from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        if len(props.door_styles) == 0:
            style = props.door_styles.add()
            style.name = "Default Door Style"
    
    def get_active_door_style(self):
        """Get the currently active door style."""
        # Get Door Styles from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        if props.active_door_style_index < len(props.door_styles):
            return props.door_styles[props.active_door_style_index]
        if len(props.door_styles) > 0:
            return props.door_styles[0]
        return None

    def draw_door_styles_ui(self, layout, context):
        """Draw the door styles UI section."""
        # Get Door Styles from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless
        
        # UIList for styles
        row = layout.row()
        row.template_list(
            "HB_UL_door_styles", "",
            props, "door_styles",
            props, "active_door_style_index",
            rows=3
        )
        
        # Add/Remove buttons
        col = row.column(align=True)
        col.operator("hb_frameless.add_door_style", icon='ADD', text="")
        col.operator("hb_frameless.remove_door_style", icon='REMOVE', text="")
        col.separator()
        col.operator("hb_frameless.duplicate_door_style", icon='DUPLICATE', text="")
        
        # Active style properties
        if props.door_styles and props.active_door_style_index < len(props.door_styles):
            style = props.door_styles[props.active_door_style_index]
            style.draw_door_style_ui(layout, context)   

    def draw_cabinet_sizes_ui(self,layout,context):
        unit_settings = context.scene.unit_settings      
        row = layout.row()
        row.label(text="Top Cabinet Clearance:")
        row.prop(self,'default_top_cabinet_clearance',text="")  
        row.operator('hb_frameless.update_cabinet_sizes',text="",icon='FILE_REFRESH')     
        row = layout.row()
        row.label(text="Place Uppers By:")
        row.prop(self,'upper_position_by',expand=True)
        row.label(text="",icon='BLANK1')
        row = layout.row()
        if self.upper_position_by == 'TOP':
            row.label(text="Upper Cabinet Dim to Top:")
            if self.override_tall_upper_heights:
                row.prop(self,'default_upper_top_height',text="")
            else:
                # Worked-out heights put the tops at the ceiling less
                # the clearance; typing the heights frees the top.
                row.label(text=units.unit_to_string(
                    unit_settings,
                    self.default_wall_cabinet_location
                    + self.upper_cabinet_height))
        else:
            row.label(text="Upper Cabinet Dim to Floor:")
            row.prop(self,'default_wall_cabinet_location',text="")
        row.label(text="",icon='BLANK1')
        row = layout.row()
        row.label(text="Height Change Keeps:")
        row.prop(self,'upper_height_anchor',expand=True)
        row.label(text="",icon='BLANK1')
        row = layout.row()
        row.label(text="Sizes")
        row.label(text="Base")
        row.label(text="Tall")      
        row.label(text="Upper")
        row = layout.row()
        row.label(text="Depth:")
        row.prop(self,'base_cabinet_depth',text="")
        row.prop(self,'tall_cabinet_depth',text="")
        row.prop(self,'upper_cabinet_depth',text="")   
        row = layout.row()
        row.label(text="Height:")
        row.prop(self,'base_cabinet_height',text="")
        if self.override_tall_upper_heights:
            row.prop(self,'tall_cabinet_height',text="")
            row.prop(self,'upper_cabinet_height',text="")
        else:
            row.label(text=units.unit_to_string(unit_settings,self.tall_cabinet_height))
            row.label(text=units.unit_to_string(unit_settings,self.upper_cabinet_height))
        row = layout.row()
        row.prop(self,'override_tall_upper_heights')
        row = layout.row()
        row.label(text="Stacked Top Cabinet Height:") 
        row.prop(self,'upper_top_stacked_cabinet_height',text="")
        row = layout.row()
        row.label(text="Tall Split Height:")
        row.prop(self,'tall_cabinet_split_height',text="")
        row = layout.row()
        row.label(text="Wall Scribe Filler:")
        row.prop(self,'corner_filler_width',text="Width")
        row.prop(self,'corner_filler_return',text="Return")
        row.prop(self,'scribe_filler_flush_with_doors',text="Flush With Doors")
        row.prop(self,'scribe_filler_toe_kick_piece',text="Toe Kick Piece")
        row = layout.row()
        row.label(text="Blind Corner:")
        row.prop(self,'blind_corner_void',text="Void")
        row.prop(self,'blind_corner_reveal',text="Reveal")
        row = layout.row()
        row.label(text="Blind Cabinet Width:")
        row.prop(self,'base_width_blind',text="Base")
        row.prop(self,'tall_width_blind',text="Tall")
        row.prop(self,'upper_width_blind',text="Upper")

    def draw_user_library_ui(self,layout,context):
        from .operators import ops_library
        
        # Header row with refresh and folder buttons
        row = layout.row()
        row.label(text="User Library")
        row.operator('hb_frameless.refresh_user_library', text="", icon='FILE_REFRESH')
        row.operator('hb_frameless.open_user_library_folder', text="", icon='FILE_FOLDER')
        
        # Create/Save buttons
        col = layout.column(align=True)
        col.operator('hb_frameless.create_cabinet_group', text="Create Cabinet Group", icon='ADD')
        col.operator('hb_frameless.save_cabinet_group_to_user_library', text="Save to Library", icon='FILE_TICK')
        
        layout.separator()

        # Category dropdown
        row = layout.row(align=True)
        row.label(text="Category:")
        row.prop(self, 'cabinet_group_category', text="")

        # Get library items filtered by category
        category = self.cabinet_group_category if hasattr(self, 'cabinet_group_category') else 'ALL'
        library_items = ops_library.get_user_library_items(None if category == 'ALL' else category)
        
        if not library_items:
            box = layout.box()
            box.label(text="No saved cabinet groups", icon='INFO')
            box.label(text="Save a cabinet group to see it here")
        else:
            # Display library items
            box = layout.box()
            box.label(text=f"Saved Groups ({len(library_items)})", icon='ASSET_MANAGER')
            
            # Grid layout for items with thumbnails
            flow = box.column_flow(columns=2, align=True)
            
            for item in library_items:
                item_box = flow.box()
                
                # Item name with delete button
                row = item_box.row()
                row.label(text=item['name'])
                del_op = row.operator('hb_frameless.delete_library_item', text="", icon='X', emboss=False)
                del_op.filepath = item['filepath']
                del_op.item_name = item['name']
                
                # Show thumbnail if available
                if item['thumbnail']:
                    icon_id = load_library_thumbnail(item['thumbnail'], item['name'])
                    if icon_id:
                        item_box.template_icon(icon_value=icon_id, scale=5.0)
                
                # Load button
                op = item_box.operator('hb_frameless.load_cabinet_group_from_library', 
                                       text="Add to Scene", icon='IMPORT')
                op.filepath = item['filepath']

    def draw_cabinet_library_ui(self,layout,context):
        draw_library_section(layout, 'cabinets')

    def draw_corner_cabinet_library_ui(self,layout,context):
        row = layout.row()
        row.label(text="Corner Cabinet Sizes")
        row = layout.row()
        row.prop(self,'base_inside_corner_size',text="Base")
        row.prop(self,'tall_inside_corner_size',text="Tall")
        row.prop(self,'upper_inside_corner_size',text="Upper")
        
        # Diagonal corner cabinet definitions: (display_name, cabinet_name, thumbnail_name)
        # layout.label(text="Diagonal Corner")
        # diagonal_cabinets = [
        #     ("Base", "Diagonal Corner Base", "Frameless Base Corner"),
        #     ("Tall", "Diagonal Corner Tall", "Frameless Tall Corner"),
        #     ("Upper", "Diagonal Corner Upper", "Frameless Upper Corner"),
        # ]
        
        # flow = layout.grid_flow(row_major=True, columns=3, even_columns=True, even_rows=True, align=True)
        # for display_name, cabinet_name, thumb_name in diagonal_cabinets:
        #     cab_box = flow.box()
        #     cab_box.scale_y = 0.9
            
        #     # Show thumbnail
        #     icon_id = load_cabinet_thumbnail(thumb_name)
        #     if icon_id:
        #         cab_box.template_icon(icon_value=icon_id, scale=4.0)
            
        #     # Button
        #     op = cab_box.operator('hb_frameless.draw_cabinet', text=display_name)
        #     op.cabinet_name = cabinet_name

        draw_library_section(layout, 'corner', columns=3)
    
    def draw_appliance_library_ui(self,layout,context):
        row = layout.row()
        row.label(text="Refrigerator Height")
        row.prop(self,'refrigerator_height',text="")
        row = layout.row()
        row.label(text="Widths")
        row = layout.row()
        row.prop(self,'refrigerator_cabinet_width',text="Refrigerator")
        row = layout.row()
        row.prop(self,'dishwasher_width',text="Dishwasher")
        row.prop(self,'range_width',text="Range")       

        draw_library_section(layout, 'appliance')
    
    def draw_part_library_ui(self,layout,context):
        draw_library_section(layout, 'parts')

    def draw_cabinet_options_general(self,layout,context):
        unit_settings = context.scene.unit_settings
        size_box = layout.box()
        row = size_box.row()
        row.label(text="Carcass:")
        row.operator('hb_frameless.update_material_thickness_prompts',text="",icon='FILE_REFRESH')
        row = size_box.row()
        row.prop(self,'back_tongue_length',text="Back Tongue")
        row = size_box.row()
        row.prop(self,'back_inset',text="Back Inset")
        row = size_box.row()
        row.prop(self,'corner_back_inset',text="Corner Back Inset")
        size_box = layout.box()
        row = size_box.row()
        row.label(text="Finished Ends:")
        row = size_box.row()
        row.prop(self,'auto_finished_ends',text="Automatic on Ends That Show")
        row = size_box.row()
        row.prop(self,'default_finished_end',text="Default")
        if self.default_finished_end in ('SLAB', '5PIECE'):
            row = size_box.row()
            row.prop(self,'applied_end_to_floor',text="Applied Finished End To Floor")
        row = size_box.row()
        row.prop(self,'default_finished_back',text="Backs That Show")
        if self.default_finished_back in ('SLAB', '5PIECE'):
            row = size_box.row()
            row.prop(self,'applied_back_to_floor',text="Applied Back To Floor")
        size_box = layout.box()
        row = size_box.row()
        row.label(text="Toe Kick:")
        row.operator('hb_frameless.update_toe_kick_prompts',text="",icon='FILE_REFRESH')
        row = size_box.row()
        row.prop(self,'default_toe_kick_height',text="Height")
        row.prop(self,'default_toe_kick_setback',text="Setback")
        row = size_box.row()
        row.prop(self,'default_toe_kick_type',text="Type")
        if self.default_toe_kick_type == 'Leg Levelers':
            row = size_box.row()
            row.prop(self,'default_leg_leveler_inset',text="Leveler Inset")
        row = size_box.row()
        row.prop(self,'default_loose_finished_skin')
        if self.default_loose_finished_skin:
            row = size_box.row()
            row.prop(self,'default_linear_toe_skins')
        row = size_box.row(align=True)
        row.operator('hb_frameless.add_base_assemblies',text="Add Base Assemblies").selected_only = False
        row.operator('hb_frameless.add_base_assemblies',text="Selected").selected_only = True
        row.operator('hb_frameless.remove_base_assemblies',text="",icon='X')
        row = size_box.row()
        row.operator('hb_frameless.edit_base_assemblies',text="Edit Base Assemblies",icon='EDITMODE_HLT')
        size_box = layout.box()
        row = size_box.row()
        row.label(text="Ceiling Closure:")
        row = size_box.row(align=True)
        row.operator('hb_frameless.add_l_crowns',text="Add Ceiling Closures").selected_only = False
        row.operator('hb_frameless.add_l_crowns',text="Selected").selected_only = True
        row.operator('hb_frameless.remove_l_crowns',text="",icon='X')
        size_box = layout.box()
        row = size_box.row()
        row.label(text="Base Top Construction:")
        row.prop(self,'base_top_construction',text="")
        row.operator('hb_frameless.update_base_top_construction_prompts',text="",icon='FILE_REFRESH')
        row = size_box.row()
        row.prop(self,'base_top_hand_hole',text="Hand Hole")
        sub = row.row()
        sub.enabled = self.base_top_hand_hole
        sub.prop(self,'base_top_hand_hole_margin',text="Margin")
        size_box = layout.box()            
        row = size_box.row()
        row.label(text="Drawers:")
        row.operator('hb_frameless.update_drawer_front_height_prompts',text="",icon='FILE_REFRESH')
        row = size_box.row()
        row.prop(self,'equal_drawer_stack_heights')
        row = size_box.row()
        row.prop(self,'top_drawer_front_height',text="Top Drawer Front Height")

    def draw_cabinet_options_handles(self,layout,context):
        from ... import hb_project
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless
        pulls = _closet_pulls()

        col = layout.column(align=True)
        col.prop(props, 'door_handle_type', text="Door Handle")
        col.prop(props, 'drawer_handle_type', text="Drawer Handle")
        if 'TAB' in (props.door_handle_type, props.drawer_handle_type):
            col.prop(props, 'tab_pull_width', text="Tab Width")
            for line in edge_pulls.TAB_NOTES:
                col.label(text=line)
        col.separator()
        col.prop(props, 'door_pull_selection', text="Door Pull")
        col.prop(props, 'drawer_pull_selection', text="Drawer Pull")
        if pulls.CUSTOM_PULL in (props.door_pull_selection,
                                 props.drawer_pull_selection):
            col.prop(props, 'custom_pull_size', text="Center to Center")
        col.prop(props, 'pull_finish', text="Finish")

        col.separator()
        col.label(text="Position:")
        col.prop(props, 'pull_dim_from_edge', text="From Edge")
        col.prop(props, 'pull_vertical_location_base', text="Base Vertical")
        col.prop(props, 'pull_vertical_location_tall', text="Tall Vertical")
        col.prop(props, 'pull_vertical_location_upper', text="Upper Vertical")
        col.prop(props, 'center_pulls_on_drawer_front',
                 text="Center Drawer Pulls")
        sub = col.row()
        sub.enabled = not props.center_pulls_on_drawer_front
        sub.prop(props, 'pull_vertical_location_drawers',
                 text="Drawer Vertical")

        row = layout.row()
        row.scale_y = 1.3
        row.operator('hb_frameless.update_all_pulls', text="Update Pulls", icon='FILE_REFRESH')

    def draw_crown_details_ui(self, layout, context):
        """Draw the crown molding details UI section."""
        from ... import hb_project
        
        # Get Crown Details from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless
        
        # Create new crown detail button with library dropdown
        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator("hb_frameless.create_crown_detail", text="Create Crown Detail", icon='ADD')
        row.menu("HB_MT_crown_detail_library", text="", icon='DOWNARROW_HLT')
        
        layout.separator()
        
        # UIList for crown details
        if len(props.crown_details) > 0:
            row = layout.row()
            row.template_list(
                "HB_UL_crown_details", "",
                props, "crown_details",
                props, "active_crown_detail_index",
                rows=3
            )
            
            # Add/Remove buttons
            col = row.column(align=True)
            col.operator("hb_frameless.create_crown_detail", icon='ADD', text="")
            col.operator("hb_frameless.delete_crown_detail", icon='REMOVE', text="")
            col.separator()
            col.operator("hb_frameless.edit_crown_detail", icon='GREASEPENCIL', text="")
            
            # Active crown detail properties
            if props.crown_details and props.active_crown_detail_index < len(props.crown_details):
                crown = props.crown_details[props.active_crown_detail_index]
                
                box = layout.box()
                box.prop(crown, "name", text="Name")
                box.prop(crown, "description", text="Description")
                
                # Show detail scene status
                detail_scene = crown.get_detail_scene()
                if detail_scene:
                    row = box.row()
                    row.label(text=f"Profile Scene: {crown.detail_scene_name}", icon='CHECKMARK')
                else:
                    row = box.row()
                    row.label(text="No profile scene", icon='ERROR')
                
                # Assign to cabinets button
                row = layout.row()
                row.scale_y = 1.3
                row.operator("hb_frameless.assign_crown_to_cabinets", text="Assign to Selected Cabinets", icon='BRUSH_DATA')
                row = layout.row()
                row.scale_y = 1.3
                row.operator("hb_frameless.assign_crown_to_room", text="Assign to Room", icon='HOME')
        else:
            box = layout.box()
            box.label(text="No crown details defined", icon='INFO')
            box.label(text="Create a crown detail to define crown molding profiles")

    def draw_elevation_templates_ui(self,layout,context):
        """Draw the elevation templates UI section."""
        from .props_elevation_templates import draw_elevation_template_ui
        draw_elevation_template_ui(context, layout)

    def draw_toe_kick_details_ui(self, layout, context):
        """Draw the toe kick details UI section."""
        from ... import hb_project
        
        # Get Toe Kick Details from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless
        
        # Create new toe kick detail button
        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator("hb_frameless.create_toe_kick_detail", text="Create Toe Kick Detail", icon='ADD')
        
        layout.separator()
        
        # UIList for toe kick details
        if len(props.toe_kick_details) > 0:
            row = layout.row()
            row.template_list(
                "HB_UL_toe_kick_details", "",
                props, "toe_kick_details",
                props, "active_toe_kick_detail_index",
                rows=3
            )
            
            # Add/Remove buttons
            col = row.column(align=True)
            col.operator("hb_frameless.create_toe_kick_detail", icon='ADD', text="")
            col.operator("hb_frameless.delete_toe_kick_detail", icon='REMOVE', text="")
            col.separator()
            col.operator("hb_frameless.edit_toe_kick_detail", icon='GREASEPENCIL', text="")
            
            # Active toe kick detail properties
            if props.toe_kick_details and props.active_toe_kick_detail_index < len(props.toe_kick_details):
                toe_kick = props.toe_kick_details[props.active_toe_kick_detail_index]
                
                box = layout.box()
                box.prop(toe_kick, "name", text="Name")
                box.prop(toe_kick, "description", text="Description")
                
                # Show detail scene status
                detail_scene = toe_kick.get_detail_scene()
                if detail_scene:
                    row = box.row()
                    row.label(text=f"Profile Scene: {toe_kick.detail_scene_name}", icon='CHECKMARK')
                else:
                    row = box.row()
                    row.label(text="No profile scene", icon='ERROR')
                
                # Assign to cabinets button
                row = layout.row(align=True)
                row.scale_y = 1.3
                row.operator("hb_frameless.assign_toe_kick_to_cabinets", text="Assign to Selected Cabinets", icon='CHECKMARK')
        else:
            box = layout.box()
            box.label(text="No toe kick details defined", icon='INFO')
            box.label(text="Create a toe kick detail to define toe kick profiles")

    def draw_upper_bottom_details_ui(self, layout, context):
        """Draw the upper bottom details UI section."""
        from ... import hb_project
        
        # Get Upper Bottom Details from Main Scene
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless
        
        # Create new upper bottom detail button
        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator("hb_frameless.create_upper_bottom_detail", text="Create Upper Bottom Detail", icon='ADD')
        
        layout.separator()
        
        # UIList for upper bottom details
        if len(props.upper_bottom_details) > 0:
            row = layout.row()
            row.template_list(
                "HB_UL_upper_bottom_details", "",
                props, "upper_bottom_details",
                props, "active_upper_bottom_detail_index",
                rows=3
            )
            
            # Add/Remove buttons
            col = row.column(align=True)
            col.operator("hb_frameless.create_upper_bottom_detail", icon='ADD', text="")
            col.operator("hb_frameless.delete_upper_bottom_detail", icon='REMOVE', text="")
            col.separator()
            col.operator("hb_frameless.edit_upper_bottom_detail", icon='GREASEPENCIL', text="")
            
            # Active upper bottom detail properties
            if props.upper_bottom_details and props.active_upper_bottom_detail_index < len(props.upper_bottom_details):
                upper_bottom = props.upper_bottom_details[props.active_upper_bottom_detail_index]
                
                box = layout.box()
                box.prop(upper_bottom, "name", text="Name")
                box.prop(upper_bottom, "description", text="Description")
                
                # Show detail scene status
                detail_scene = upper_bottom.get_detail_scene()
                if detail_scene:
                    row = box.row()
                    row.label(text=f"Profile Scene: {upper_bottom.detail_scene_name}", icon='CHECKMARK')
                else:
                    row = box.row()
                    row.label(text="No profile scene", icon='ERROR')
                
                # Assign to cabinets button
                row = layout.row(align=True)
                row.scale_y = 1.3
                row.operator("hb_frameless.assign_upper_bottom_to_cabinets", text="Assign to Selected Cabinets", icon='CHECKMARK')
        else:
            box = layout.box()
            box.label(text="No upper bottom details defined", icon='INFO')
            box.label(text="Create an upper bottom detail to define profiles")

    def draw_molding_ui(self, layout, context):
        """Crown molding: a profile and the command that runs it."""
        col = layout.column(align=True)
        col.label(text="Crown:")
        col.prop(self, 'crown_profile', text="Profile")
        row = col.row(align=True)
        row.scale_y = 1.3
        row.operator('hb_frameless.add_molding', text="Add Crown Molding",
                     icon='ADD')
        row.operator('hb_frameless.delete_molding', text="", icon='X')

    def draw_light_rail_ui(self, layout, context):
        """Light rail under the uppers, from the room molding system."""
        hb_scene = context.scene.home_builder
        col = layout.column(align=True)
        col.label(text="Light Rail:")
        col.prop(hb_scene, 'molding_light_rail_package', text="Package")
        sub = col.row(align=True)
        sub.enabled = hb_scene.molding_light_rail_package != 'NONE'
        sub.prop(hb_scene, 'molding_light_rail_profile', text="Profile")
        col.prop(hb_scene, 'molding_light_rail_height', text="Rail Height")
        sub = col.row(align=True)
        sub.enabled = hb_scene.molding_light_rail_height > 0.0
        sub.prop(hb_scene, 'molding_light_rail_doors_cover')
        row = col.row(align=True)
        row.scale_y = 1.3
        row.operator('home_builder.refresh_room_molding', text="Refresh Molding",
                     icon='FILE_REFRESH')

    def draw_drawer_box_ui(self, layout, context):
        """Draw the drawer box options UI section."""
        row = layout.row()
        row.prop(self, 'include_drawer_boxes', text="Include Drawer Boxes in New Cabinets")
        row = layout.row()
        row.prop(self, 'drawer_box_system', text="Drawer Box")
        row = layout.row()
        row.prop(self, 'show_drawer_slides', text="Show Slides in 3D")

    def draw_countertop_ui(self, layout, context):
        """Draw the countertop options UI section."""
        from ... import hb_project
        main_scene = hb_project.get_main_scene()
        props = main_scene.hb_frameless

        col = layout.column(align=True)
        col.prop(props, 'countertop_construction', text="Type")
        col.prop(props, 'countertop_thickness', text="Thickness")
        row = col.row(align=True)
        row.prop(props, 'use_counter_height', text="Counter Height")
        sub = row.row(align=True)
        sub.enabled = props.use_counter_height
        sub.prop(props, 'counter_height', text="")
        col.prop(props, 'countertop_overhang_front', text="Front Overhang")
        col.prop(props, 'countertop_overhang_sides', text="Side Overhang")
        col.prop(props, 'countertop_overhang_back', text="Back Overhang")
        if props.countertop_construction != 'STANDARD':
            col.prop(props, 'countertop_trim_scribe', text="Trim Scribe")
        if props.countertop_construction == 'BUILT_UP':
            col.prop(props, 'countertop_buildup_front', text="Front Build-Up")
            col.prop(props, 'countertop_buildup_middle', text="Middle Build-Up")
            col.prop(props, 'countertop_buildup_back', text="Back Build-Up")
            col.prop(props, 'countertop_buildup_back_gap',
                     text="Build-Up Clearance")
            col.prop(props, 'countertop_laminate_edge', text="Edge")
        elif props.countertop_construction == 'SLAB':
            row = col.row(align=True)
            row.label(text="Edge")
            row.label(text="3mm Banding")
        if props.countertop_construction != 'STANDARD':
            col.prop(props, 'countertop_as_products',
                     text="Build as Products")
            col.prop(props, 'countertop_max_length', text="Max Length")
            col.prop(props, 'countertop_draw_bolts', text="Draw Bolts")
            col.prop(props, 'countertop_corner_style', text="Corners")
            if corner_is_radius(props):
                col.prop(props, 'countertop_corner_radius',
                         text="Corner Radius")
            col.prop(props, 'countertop_fridge_overhang',
                     text="Refrigerator Overhang")
        col.separator()
        col.prop(props, 'countertop_material', text="Material")
        if props.countertop_construction == 'STANDARD':
            col.prop(props, 'countertop_edge', text="Edge")
        col.prop(props, 'countertop_splash', text="Splash")
        if props.countertop_splash == 'STANDARD':
            col.prop(props, 'countertop_splash_height', text="Splash Height")

        layout.separator()

        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator('hb_frameless.add_countertops', text="Add Countertops", icon='MESH_PLANE').selected_only = False
        row.operator('hb_frameless.remove_countertops', text="", icon='X')

        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator('hb_frameless.add_countertops', text="Add to Selected", icon='RESTRICT_SELECT_OFF').selected_only = True

        layout.separator()

        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator('hb_frameless.countertop_boolean_cut', text="Cut Hole (Select 2)", icon='MOD_BOOLEAN')

        layout.separator()
        box = layout.box()
        box.label(text="Backsplash", icon='MESH_GRID')
        row = box.row(align=True)
        row.scale_y = 1.3
        row.operator('home_builder.add_backsplash', text="Add Backsplash",
                     icon='MESH_GRID')
        row.operator('home_builder.remove_backsplash', text="", icon='X')
        row = box.row(align=True)
        row.scale_y = 1.3
        row.operator('home_builder.edit_backsplash', text="Edit Edges",
                     icon='EDITMODE_HLT')
        row.operator('home_builder.surface_material', text="Material",
                     icon='MATERIAL')

    def draw_library_ui(self,layout,context):

        col = layout.column(align=True)
        row = col.row(align=True)
        row.scale_y = 1.3
        row.prop_enum(self, "frameless_tabs", 'LIBRARY', icon='ASSET_MANAGER')
        row.prop_enum(self, "frameless_tabs", 'OPTIONS', icon='PREFERENCES') 

        if self.frameless_tabs == 'LIBRARY':
            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_cabinet_sizes',text="Cabinet Sizes",icon='TRIA_DOWN' if self.show_cabinet_sizes else 'TRIA_RIGHT',emboss=False)
            if self.show_cabinet_sizes:           
                self.draw_cabinet_sizes_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_cabinet_library',text="Cabinets",icon='TRIA_DOWN' if self.show_cabinet_library else 'TRIA_RIGHT',emboss=False)
            if self.show_cabinet_library:
                self.draw_cabinet_library_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_corner_cabinet_library',text="Corner Cabinets",icon='TRIA_DOWN' if self.show_corner_cabinet_library else 'TRIA_RIGHT',emboss=False)
            if self.show_corner_cabinet_library:
                self.draw_corner_cabinet_library_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_appliance_library',text="Appliances",icon='TRIA_DOWN' if self.show_appliance_library else 'TRIA_RIGHT',emboss=False)
            if self.show_appliance_library:
                self.draw_appliance_library_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_part_library',text="Parts & Miscellaneous",icon='TRIA_DOWN' if self.show_part_library else 'TRIA_RIGHT',emboss=False)
            if self.show_part_library:
                self.draw_part_library_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_user_library',text="User",icon='TRIA_DOWN' if self.show_user_library else 'TRIA_RIGHT',emboss=False)
            if self.show_user_library:
                self.draw_user_library_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_elevation_templates',text="Elevation Templates",icon='TRIA_DOWN' if self.show_elevation_templates else 'TRIA_RIGHT',emboss=False)
            if self.show_elevation_templates:
                self.draw_elevation_templates_ui(box,context)

        if self.frameless_tabs == 'OPTIONS':
            # CABINET STYLES - Show first in OPTIONS tab
            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_cabinet_styles',text="Cabinet Styles",icon='TRIA_DOWN' if self.show_cabinet_styles else 'TRIA_RIGHT',emboss=False)
            if self.show_cabinet_styles:
                self.draw_cabinet_styles_ui(box, context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_front_options',text="Door and Drawer Front Styles",icon='TRIA_DOWN' if self.show_front_options else 'TRIA_RIGHT',emboss=False)
            if self.show_front_options:
                self.draw_door_styles_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_handle_options',text="Handles",icon='TRIA_DOWN' if self.show_handle_options else 'TRIA_RIGHT',emboss=False)
            if self.show_handle_options:
                size_box = box.box()
                self.draw_cabinet_options_handles(size_box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_general_options',text="General Construction",icon='TRIA_DOWN' if self.show_general_options else 'TRIA_RIGHT',emboss=False)
            if self.show_general_options:
                self.draw_cabinet_options_general(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'        
            row.prop(self,'show_drawer_options',text="Drawer Boxes",icon='TRIA_DOWN' if self.show_drawer_options else 'TRIA_RIGHT',emboss=False)
            if self.show_drawer_options:
                self.draw_drawer_box_ui(box, context)
                
            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'
            row.prop(self,'show_molding',text="Molding",icon='TRIA_DOWN' if self.show_molding else 'TRIA_RIGHT',emboss=False)
            if self.show_molding:
                self.draw_molding_ui(box,context)
                self.draw_light_rail_ui(box,context)

            box = col.box()
            row = box.row()
            row.alignment = 'LEFT'
            row.prop(self,'show_countertop_options',text="Countertops",icon='TRIA_DOWN' if self.show_countertop_options else 'TRIA_RIGHT',emboss=False)
            if self.show_countertop_options:
                self.draw_countertop_ui(box,context)

    @classmethod
    def register(cls):
        bpy.types.Scene.hb_frameless = PointerProperty(
            name="Frameless Props",
            description="Frameless Props",
            type=cls,
        )
        
    @classmethod
    def unregister(cls):
        if hasattr(bpy.types.Scene, 'hb_frameless'):
            del bpy.types.Scene.hb_frameless


classes = (
    Frameless_Cabinet_Style,
    HB_UL_cabinet_styles,
    Frameless_Door_Style,
    HB_UL_door_styles,
    CalculatorCabinet,
    Crown_Detail,
    HB_MT_crown_detail_library,
    HB_UL_crown_details,
    Toe_Kick_Detail,
    HB_UL_toe_kick_details,
    Upper_Bottom_Detail,
    HB_UL_upper_bottom_details,
    Frameless_Scene_Props,
)

_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)

def register():
    _register_classes()
    # Initialize preview collections
    get_library_previews()
    get_cabinet_previews()

def unregister():
    _unregister_classes()
    # Clean up preview collections
    for pcoll in preview_collections.values():
        bpy.utils.previews.remove(pcoll)
    preview_collections.clear()         
