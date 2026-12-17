"""The frameless product library, as data.

Every product used to live inline in the sidebar's ``draw_*_library_ui``
methods, so the list existed only as a side effect of drawing it and
nothing else could ask what the library contains. The viewport browser
needs to ask -- to search it, to filter it, to lay it out as a grid --
so the products live here and the sidebar renders FROM this.

Shape
-----
``SECTIONS`` is the display order: each section has a ``key``, a
``label``, the sidebar's fold-open property, and ``rows`` of
``(row_label, ((display, cabinet_name, thumbnail), ...))``.

A row label captions a group inside a section ("Base Cabinets" against
"Upper & Tall Cabinets"); an empty one means the products just follow
the section heading.

Unlike the face frame library, a product's THUMBNAIL name is not always
its cabinet name -- "Base Drawer" is drawn from Base Drw.png, and the
three legs share one picture -- so the two are carried separately and
``thumbnail_path`` resolves one from the other.

This module fulfils the contract in
``operators/library_panel.register_catalog``: SECTIONS, section_by_key,
category_items, search_products, thumbnail_path, place(), the
optional SIZES_FORM / AUTO_JOIN header controls, and USER_GROUPS /
user_groups() for the saved cabinet groups.
"""

import os

import bpy

SECTIONS = (
    {
        'key': 'cabinets',
        'label': "Cabinets",
        'prop': 'show_cabinet_library',
        'rows': (
            ("Base", (("Door", "Base Door", "Base Door"),
                      ("Door Drw", "Base Door Drw", "Base Door Drw"),
                      ("Drawer", "Base Drawer", "Base Drw"),
                      ("Lap Drawer", "Lap Drawer", "Lap Drw"),
                      ("Sink", "Sink Base", "Sink Cabinet"),
                      ("Open", "Base Open", "Base Open"))),
            ("Upper & Tall", (("Upper", "Upper", "Upper"),
                              ("Upper Stacked", "Upper Stacked",
                               "Upper Stacked"),
                              ("Upper Open", "Upper Open", "Upper Open"),
                              ("Tall", "Tall", "Tall"),
                              ("Tall Stacked", "Tall Stacked",
                               "Tall Stacked"),
                              ("Tall Open", "Tall Open", "Tall Open"))),
            ("Closet & Mudroom", (("Locker", "Tall Locker", "Tall Locker"),
                                  ("Bench", "Base Bench", "Base Bench"))),
        ),
    },
    {
        'key': 'corner',
        'label': "Corner Cabinets",
        'prop': 'show_corner_cabinet_library',
        'rows': (
            ("Pie Cut", (("Base", "Pie Cut Corner Base",
                          "Frameless Base Corner"),
                         ("Tall", "Pie Cut Corner Tall",
                          "Frameless Tall Corner"),
                         ("Upper", "Pie Cut Corner Upper",
                          "Frameless Upper Corner"))),
            ("Diagonal", (("Base", "Diagonal Corner Base", "Diagonal Corner Base"),
                          ("Tall", "Diagonal Corner Tall", "Diagonal Corner Tall"),
                          ("Upper", "Diagonal Corner Upper", "Diagonal Corner Upper"))),
            # Placed like a plain cabinet (their key carries no 'Corner',
            # which is what the placement tool snaps corner products on).
            ("Voided", (("Base", "Voided Corner Base",
                         "Voided Corner Base"),
                        ("Tall", "Voided Corner Tall", "Voided Corner Tall"),
                        ("Upper", "Voided Corner Upper",
                         "Voided Corner Upper"))),
            ("Blind", (("Base", "Blind Base", "Blind Base"),
                       ("Tall", "Blind Tall", "Blind Tall"),
                       ("Upper", "Blind Upper", "Blind Upper"))),
        ),
    },
    {
        'key': 'appliance',
        'label': "Appliances",
        'prop': 'show_appliance_library',
        'toggle': ("Show Model", 'home_builder', 'show_appliance_models'),
        'rows': (
            ("", (("Fridge Cabinet", "Refrigerator Cabinet",
                   "Refrigerator Frameless Cabinet"),
                  ("Oven Tower", "Tall Oven", "Tall Oven"),
                  ("Double Oven", "Tall Double Oven", "Tall Double Oven"),
                  ("Oven Micro", "Tall Oven Microwave", "Tall Oven Microwave"),
                  ("Column Fridge", "Tall Column Refrigerator",
                   "Tall Column Refrigerator"),
                  ("Column Freezer", "Tall Column Freezer",
                   "Tall Column Freezer"),
                  ("Appl. Garage", "Upper Appliance Garage",
                   "Upper Appliance Garage"),
                  ("Dishwasher", "Dishwasher", "Dishwasher"),
                  ("Under Counter", "Under Counter Appliance",
                   "Under Counter Appliance"),
                  ("Refrigerator", "Refrigerator", "Refrigerator"),
                  ("Range", "Range", "Range"),
                  ("Range Hood", "Range Hood", "Range Hood"))),
            ("Laundry", (("Washer", "Washer", "Washer"),
                         ("Dryer", "Dryer", "Dryer"),
                         ("Stacked", "Stacked Washer Dryer",
                          "Stacked Washer Dryer"),
                         ("Laundry Tall", "Tall Laundry", "Tall Laundry"))),
            ("Bath", (("Toilet", "Toilet", "Toilet"),
                      ("Pedestal Sink", "Pedestal Sink", "Pedestal Sink"),
                      ("Alcove Tub", "Alcove Tub", "Alcove Tub"),
                      ("Freestanding Tub", "Freestanding Tub", "Freestanding Tub"),
                      ("Shower", "Shower", "Shower"),
                      ("Tub Shower", "Tub Shower", "Tub Shower"))),
        ),
    },
    {
        'key': 'parts',
        'label': "Parts & Miscellaneous",
        'prop': 'show_part_library',
        'rows': (
            # The three legs differ in what they are placed against, not
            # in what they look like, so one picture serves all three.
            ("", (("Floating Shelves", "Floating Shelves",
                   "Floating Shelves"),
                  ("Valance", "Valance", "Valance"),
                  ("Support Frame", "Support Frame", "Support Frame"),
                  ("Base Assembly", "Base Assembly", "Base Assembly"),
                  ("Half Wall", "Half Wall", "Half Wall"),
                  ("Misc Part", "Misc Part", "Misc Part"),
                  ("Slab Top", "Slab Countertop", "Slab Countertop"),
                  ("Wall Scribe Filler", "Wall Scribe Filler", "Corner Filler"),
                  ("Leg", "Leg", "Leg"),
                  ("Tall Leg", "Tall Leg", "Leg"),
                  ("Upper Leg", "Upper Leg", "Leg"),
                  ("Panel", "Panel", "Panel"))),
        ),
    },
)


def section_by_key(key):
    for section in SECTIONS:
        if section['key'] == key:
            return section
    return None


def products(section_key=None):
    """Flat list of every product, or just one section's.

    Each is a dict of ``{'key', 'label', 'thumbnail', 'section',
    'section_label', 'row_label', 'search'}``. ``key`` is the name the
    place operator takes; ``search`` is the pre-lowered haystack a
    search box matches against.
    """
    out = []
    for section in SECTIONS:
        if section_key and section['key'] != section_key:
            continue
        for row_label, items in section['rows']:
            for display, cabinet_name, thumbnail in items:
                out.append({
                    'key': cabinet_name,
                    'label': display,
                    'thumbnail': thumbnail,
                    'section': section['key'],
                    'section_label': section['label'],
                    'row_label': row_label,
                    'search': ' '.join((display, cabinet_name,
                                        section['label'],
                                        row_label)).lower(),
                })
    return out


def category_items():
    """EnumProperty items for a category filter: All, then each section."""
    items = [('ALL', "All Categories", "Every product in the library")]
    for section in SECTIONS:
        items.append((section['key'].upper(), section['label'],
                      "Only %s" % section['label']))
    return items


def search_products(query='', section_key='ALL'):
    """Products matching a category and a free-text query.

    Every whitespace-separated term must appear somewhere in the
    product's search text, so "pie upper" finds the Pie Cut Corner
    Upper without the exact name.
    """
    key = None if not section_key or section_key == 'ALL' else section_key.lower()
    terms = (query or '').lower().split()
    out = []
    for product in products(key):
        if all(term in product['search'] for term in terms):
            out.append(product)
    return out


def thumbnail_dir():
    return os.path.join(os.path.dirname(__file__), 'frameless_thumbnails')


_BY_KEY = None


def thumbnail_path(cabinet_name):
    """Resolve a product to a thumbnail file on disk, or None.

    Takes the product's key rather than its picture's name, because that
    is what a browser holds -- the mapping between the two is this
    library's business and lives here.
    """
    global _BY_KEY
    if _BY_KEY is None:
        _BY_KEY = {p['key']: p['thumbnail'] for p in products()}
    name = _BY_KEY.get(cabinet_name, cabinet_name)
    path = os.path.join(thumbnail_dir(), '%s.png' % name)
    return path if os.path.isfile(path) else None


# ---- Viewport browser contract ---------------------------------------------

# The scene property group this library keeps its settings on.
PROPS_GROUP = 'hb_frameless'

# No auto-join mode here; the browser simply shows no button.
AUTO_JOIN = None

# The form behind the browser's sizes button.
SIZES_FORM = 'draw_cabinet_sizes_ui'

# The library's settings, as the OPTIONS tab lists them. Cabinet Styles
# is a named pool like the face frame library's, but it opens as a
# dialog here rather than being drawn as a list -- the same UI the
# sidebar shows, which is enough until it is reached for as often.
OPTION_FORMS = (
    ("Cabinet Styles", 'draw_cabinet_styles_ui'),
    ("Door and Drawer Front Styles", 'draw_door_styles_ui'),
    ("Handles", 'draw_cabinet_options_handles'),
    ("General Construction", 'draw_cabinet_options_general'),
    ("Drawer Boxes", 'draw_drawer_box_ui'),
    ("Accessories", 'draw_accessories_ui'),
    ("Molding", 'draw_molding_ui'),
    ("Light Rail", 'draw_light_rail_ui'),
    ("Countertops & Backsplash", 'draw_countertop_ui'),
)


def _accessory_blocks(context):
    # The catalog browser is shared with the face frame library; it
    # knows frameless drawers and door / open openings as targets.
    from ..face_frame import accessory_place
    return accessory_place.browse_blocks(context, 'options')

# Sections drawn INSIDE the viewport panel rather than opened as a
# dialog, keyed by the same draw-method name as OPTION_FORMS: a row
# named here folds open in place like a library category, and any
# other row still opens its form. A 'pool' page is a named list you
# pick from, add to and assign, with the active item's fields and
# commands below it. Fields are (kind, property, label); actions are
# rows of (label, operator).
OPTION_PAGES = {
    # The catalog's accessories, browsed in the panel: a click adds one
    # to the selected openings and drawers, or starts placing it.
    'draw_accessories_ui': {
        'kind': 'blocks',
        'blocks': _accessory_blocks,
    },
    'draw_cabinet_styles_ui': {
        'kind': 'pool',
        'title': "Cabinet Styles",
        'props': 'hb_frameless',
        'collection': 'cabinet_styles',
        'index': 'active_cabinet_style_index',
        'add_op': 'hb_frameless.add_cabinet_style',
        'remove_op': 'hb_frameless.remove_cabinet_style',
        'duplicate_op': 'hb_frameless.duplicate_cabinet_style',
        'fields': (
            ('enum', 'sheet_material', "Exterior"),
            ('enum', 'front_material', "Fronts"),
            ('enum', 'interior_sheet_material', "Interior"),
            # Each material's thickness; a slot cut from the exterior
            # material shares its thickness, so only the exterior shows.
            ('distance', 'exterior_thickness', "Exterior Thickness"),
            ('distance', 'interior_thickness', "Interior Thickness",
             {'when': lambda s: not s.interior_matches_exterior()}),
            ('distance', 'front_thickness', "Fronts Thickness",
             {'when': lambda s: not s.front_matches_exterior()}),
            ('enum', 'edge_material', "Cabinet Edge"),
            ('enum', 'front_edge_material', "Front Edge"),
            # A slot set to Custom Material is cut from the material
            # named here; its banding shows when an edge is Custom.
            ('label', None, "Custom Material",
             {'when': lambda s: s.uses_custom_material()}),
            ('text', 'custom_material_name', "Name",
             {'when': lambda s: s.uses_custom_material()}),
            ('text', 'custom_material_sku', "SKU",
             {'when': lambda s: s.uses_custom_material()}),
            ('distance', 'custom_sheet_width', "Sheet Width",
             {'when': lambda s: s.uses_custom_material()}),
            ('distance', 'custom_sheet_length', "Sheet Length",
             {'when': lambda s: s.uses_custom_material()}),
            ('bool', 'custom_two_sided', "Same Both Faces",
             {'when': lambda s: s.sheet_material == 'CUSTOM'}),
            ('file', 'custom_material_image', "Picture",
             {'when': lambda s: s.uses_custom_material()}),
            ('label', None, "Custom Edgebanding",
             {'when': lambda s: s.uses_custom_band()}),
            ('text', 'custom_band_name', "Name",
             {'when': lambda s: s.uses_custom_band()}),
            ('text', 'custom_band_sku', "SKU",
             {'when': lambda s: s.uses_custom_band()}),
            ('enum', 'custom_band_unit', "Unit",
             {'when': lambda s: s.uses_custom_band()}),
            ('number', 'custom_band_roll_length', "Roll Length (ft)",
             {'when': lambda s: s.uses_custom_band()
              and s.custom_band_unit == 'ROLL'}),
            ('enum', 'door_overlay_type', "Door Overlay"),
            ('enum', 'hinge_type', "Hinge"),
            ('enum', 'pull_drilling', "Pull Drilling"),
        ),
        'actions': (
            (("Assign Style",
              'hb_frameless.assign_cabinet_style_to_selected_cabinets'),
             ("Update Cabinets", 'hb_frameless.update_cabinets_from_style')),
        ),
        # One setting for the whole file, not per style: unbanded edges
        # in a soft red. Drawn under the style's commands.
        'scene_fields': (
            ('bool', 'highlight_raw_edges', "Highlight Raw Edges"),
            ('bool', 'show_hinges', "Show Hinges in 3D"),
        ),
    },
    'draw_door_styles_ui': {
        'kind': 'pool',
        'title': "Door and Drawer Front Styles",
        'props': 'hb_frameless',
        'collection': 'door_styles',
        'index': 'active_door_style_index',
        'add_op': 'hb_frameless.add_door_style',
        'remove_op': 'hb_frameless.remove_door_style',
        'duplicate_op': 'hb_frameless.duplicate_door_style',
        'fields': (
            ('enum', 'front_style', "Front Style"),
            ('enum', 'panel_type', "Door Panel"),
            ('enum', 'door_edgeband', "Edgebanding"),
            ('enum', 'grain_match', "Grain Match"),
        ),
        'actions': (
            (("Assign Style",
              'hb_frameless.assign_door_style_to_selected_fronts'),
             ("Update Fronts", 'hb_frameless.update_fronts_from_style')),
        ),
        # Room-level, not per style: what a NEW door opening is seeded
        # with. Drawn under the style's commands.
        'scene_fields': (
            ('bool', 'seed_door_shelves', "Shelves Behind Doors"),
        ),
    },
    # A 'form' page is fields on the library's property group itself
    # (scope 'main' = the project-wide copy on the main scene). A field
    # may carry a dict: 'when' hides it unless the callable says so,
    # 'thumb' gives a 'thumb' field the picture for each choice.
    'draw_cabinet_options_handles': {
        'kind': 'form',
        'title': "Handles",
        'props': 'hb_frameless',
        'scope': 'main',
        'fields': (
            # How fronts open, room-wide; a front can still take its own
            # from its right-click Handle menu.
            ('enum', 'door_handle_type', "Door Handle"),
            ('enum', 'drawer_handle_type', "Drawer Handle"),
            ('distance', 'tab_pull_width', "Tab Width",
             {'when': lambda p: 'TAB' in (p.door_handle_type,
                                          p.drawer_handle_type)}),
            ('notes', lambda context: _tab_notes(), None,
             {'when': lambda p: 'TAB' in (p.door_handle_type,
                                          p.drawer_handle_type)}),
            ('gap', None, None),
            ('thumb', 'door_pull_selection', "Door Pull",
             {'thumb': lambda ident: _pull_thumbnail(ident)}),
            ('thumb', 'drawer_pull_selection', "Drawer Pull",
             {'thumb': lambda ident: _pull_thumbnail(ident)}),
            ('distance', 'custom_pull_size', "Center to Center",
             {'when': lambda p: 'CUSTOM' in (p.door_pull_selection,
                                             p.drawer_pull_selection)}),
            ('enum', 'pull_finish', "Finish"),
            ('gap', None, None),
            ('distance', 'pull_dim_from_edge', "From Edge"),
            ('distance', 'pull_vertical_location_base', "Base Vertical"),
            ('distance', 'pull_vertical_location_tall', "Tall Vertical"),
            ('distance', 'pull_vertical_location_upper', "Upper Vertical"),
            ('bool', 'center_pulls_on_drawer_front', "Center Drawer Pulls"),
            ('distance', 'pull_vertical_location_drawers', "Drawer Vertical",
             {'when': lambda p: not p.center_pulls_on_drawer_front}),
        ),
        'actions': (
            (("Update Pulls", 'hb_frameless.update_all_pulls'),),
        ),
    },
    # Room-level construction defaults. Every field pushes itself onto
    # the cabinets already in the room, so there are no refresh buttons.
    # The drawer stack fields shape NEW drawer stacks only.
    'draw_cabinet_options_general': {
        'kind': 'form',
        'title': "General Construction",
        'props': 'hb_frameless',
        'scope': 'scene',
        'fields': (
            # Ends and backs that show finish themselves.
            ('bool', 'auto_finished_ends', "Automatic Finished Ends"),
            ('enum', 'default_finished_end', "Finished End",
             {'when': lambda p: p.auto_finished_ends}),
            ('bool', 'applied_end_to_floor', "Applied Finished End To Floor",
             {'when': lambda p: (p.auto_finished_ends
                                 and p.default_finished_end
                                 in ('SLAB', '5PIECE'))}),
            ('enum', 'default_finished_back', "Finished Back",
             {'when': lambda p: p.auto_finished_ends}),
            ('bool', 'applied_back_to_floor', "Applied Back To Floor",
             {'when': lambda p: (p.auto_finished_ends
                                 and p.default_finished_back
                                 in ('SLAB', '5PIECE'))}),
            ('gap', None, None),
            ('distance', 'default_toe_kick_height', "Toe Kick Height"),
            ('distance', 'default_toe_kick_setback', "Toe Kick Setback"),
            ('enum', 'default_toe_kick_type', "Toe Kick Type"),
            ('distance', 'default_leg_leveler_inset', "Leveler Inset",
             {'when': lambda p: p.default_toe_kick_type == 'Leg Levelers'}),
            ('bool', 'default_loose_finished_skin', "Loose Finished Skin"),
            ('bool', 'default_linear_toe_skins', "Toe Skins in Linear Lengths",
             {'when': lambda p: p.default_loose_finished_skin}),
            # One base under each run of Ladder Style cabinets.
            ('actions', (("Add Base Assemblies",
                          'hb_frameless.add_base_assemblies',
                          'selected_only', False),
                         ("Add to Selected",
                          'hb_frameless.add_base_assemblies',
                          'selected_only', True)), None),
            ('distance', 'base_assembly_max_length', "Base Assembly Max Length"),
            ('actions', (("Edit Base Assemblies",
                          'hb_frameless.edit_base_assemblies'),
                         ("Remove",
                          'hb_frameless.remove_base_assemblies')), None),
            ('gap', None, None),
            # One closure over each run of upper and tall cabinets.
            ('actions', (("Add Ceiling Closures",
                          'hb_frameless.add_l_crowns',
                          'selected_only', False),
                         ("Add to Selected",
                          'hb_frameless.add_l_crowns',
                          'selected_only', True)), None),
            ('actions', (("Remove Ceiling Closures",
                          'hb_frameless.remove_l_crowns'),), None),
            ('gap', None, None),
            ('enum', 'base_top_construction', "Base Top"),
            ('bool', 'base_top_hand_hole', "Hand Hole in Base Tops"),
            ('distance', 'base_top_hand_hole_margin', "Hand Hole Margin",
             {'when': lambda p: p.base_top_hand_hole}),
            ('gap', None, None),
            ('distance', 'finished_bottom_max_length', "Applied Bottom Max Length"),
            ('gap', None, None),
            ('bool', 'equal_drawer_stack_heights', "Equal Drawer Stack Heights"),
            ('distance', 'top_drawer_front_height', "Top Drawer Front Height"),
            ('actions', (("Apply to Existing Cabinets",
                          'hb_frameless.update_drawer_front_height_prompts'),), None),
        ),
    },
    # Drawer boxes: whether new cabinets get them, and which box system
    # sizes them (the closet library's systems, or sized to the drawer).
    'draw_drawer_box_ui': {
        'kind': 'form',
        'title': "Drawer Boxes",
        'props': 'hb_frameless',
        'scope': 'scene',
        'fields': (
            ('bool', 'include_drawer_boxes', "Include Drawer Boxes"),
            ('bool', 'show_drawer_slides', "Show Slides in 3D"),
            ('enum', 'drawer_box_system', "Drawer Box"),
        ),
    },
    # Crown molding, the closet library's way: one profile for the room
    # and a command that runs it along every cabinet tall enough.
    'draw_molding_ui': {
        'kind': 'form',
        'title': "Molding",
        'props': 'hb_frameless',
        'scope': 'scene',
        'fields': (
            ('thumb', 'crown_profile', "Crown Profile",
             {'thumb': lambda ident: _crown_thumbnail(ident)}),
            ('distance', 'trim_stick_length', "Trim Stick Length"),
        ),
        'actions': (
            (("Add Crown Molding", 'hb_frameless.add_molding'),
             ("Remove", 'hb_frameless.delete_molding')),
        ),
    },
    # Light rail under the uppers: the room molding system's package,
    # shared with the face frame library, swept by its Refresh.
    'draw_light_rail_ui': {
        'kind': 'form',
        'title': "Light Rail",
        'props': 'home_builder',
        'scope': 'scene',
        'fields': (
            ('enum', 'molding_light_rail_package', "Package"),
            ('enum', 'molding_light_rail_profile', "Profile",
             {'when': lambda p: (_has_molding_pack()
                                 and p.molding_light_rail_package != 'NONE')}),
            # The hung uppers' bottom doors reach this far below the
            # cabinet when they are set to cover the rail.
            ('distance', 'molding_light_rail_height', "Rail Height"),
            ('bool', 'molding_light_rail_doors_cover', "Doors to Cover",
             {'when': lambda p: p.molding_light_rail_height > 0.0}),
        ),
        'actions': (
            (("Refresh Molding", 'home_builder.refresh_room_molding'),),
        ),
    },
    # Countertops and backsplash. The sizes shape the NEXT Add
    # Countertops (rebuilding on every keystroke would throw away sink
    # cut-outs), so the commands sit right under them.
    'draw_countertop_ui': {
        'kind': 'form',
        'title': "Countertops & Backsplash",
        'props': 'hb_frameless',
        'scope': 'main',
        'fields': (
            ('label', None, "Countertops"),
            # Laminate types set the thickness and take the front
            # overhang off the doors and a trim scribe at wall ends.
            ('enum', 'countertop_construction', "Type"),
            ('distance', 'countertop_thickness', "Thickness"),
            # Off: base cabinets keep the height from the cabinet sizes.
            # On: Add Countertops stands them at this height less the
            # thickness, and they follow either value afterwards.
            ('bool', 'use_counter_height', "Set Counter Height"),
            ('distance', 'counter_height', "Counter Height",
             {'when': lambda p: p.use_counter_height}),
            ('distance', 'countertop_overhang_front', "Front Overhang"),
            ('distance', 'countertop_overhang_sides', "Side Overhang"),
            ('distance', 'countertop_overhang_back', "Back Overhang"),
            ('distance', 'countertop_trim_scribe', "Trim Scribe",
             {'when': lambda p: p.countertop_construction != 'STANDARD'}),
            ('distance', 'countertop_buildup_front', "Front Build-Up",
             {'when': lambda p: p.countertop_construction == 'BUILT_UP'}),
            ('distance', 'countertop_buildup_middle', "Middle Build-Up",
             {'when': lambda p: p.countertop_construction == 'BUILT_UP'}),
            ('distance', 'countertop_buildup_back', "Back Build-Up",
             {'when': lambda p: p.countertop_construction == 'BUILT_UP'}),
            ('distance', 'countertop_buildup_back_gap', "Build-Up Clearance",
             {'when': lambda p: p.countertop_construction == 'BUILT_UP'}),
            ('enum', 'countertop_laminate_edge', "Edge",
             {'when': lambda p: p.countertop_construction == 'BUILT_UP'}),
            # A slab comes laminated: banded 3mm, nothing to pick.
            ('value', lambda p: ("3mm Banding"
                                 if p.countertop_construction == 'SLAB'
                                 else None), "Edge"),
            ('bool', 'countertop_as_products', "Build as Products",
             {'when': lambda p: p.countertop_construction != 'STANDARD'}),
            ('distance', 'countertop_max_length', "Max Length",
             {'when': lambda p: p.countertop_construction != 'STANDARD'}),
            ('bool', 'countertop_draw_bolts', "Draw Bolts",
             {'when': lambda p: p.countertop_construction != 'STANDARD'}),
            ('enum', 'countertop_corner_style', "Corners",
             {'when': lambda p: p.countertop_construction != 'STANDARD'}),
            ('distance', 'countertop_corner_radius', "Corner Radius",
             {'when': lambda p: (p.countertop_construction != 'STANDARD'
                                 and _corner_is_radius(p))}),
            ('distance', 'countertop_fridge_overhang', "Refrigerator Overhang",
             {'when': lambda p: p.countertop_construction != 'STANDARD'}),
            ('enum', 'countertop_material', "Material"),
            # The edge profile is a stone order option; laminate tops
            # take theirs from the edge above.
            ('enum', 'countertop_edge', "Edge",
             {'when': lambda p: p.countertop_construction == 'STANDARD'}),
            ('enum', 'countertop_splash', "Splash"),
            ('distance', 'countertop_splash_height', "Splash Height",
             {'when': lambda p: p.countertop_splash == 'STANDARD'}),
            ('actions', (("Add Countertops", 'hb_frameless.add_countertops',
                          'selected_only', False),
                         ("Add to Selected", 'hb_frameless.add_countertops',
                          'selected_only', True)), None),
            ('actions', (("Cut Hole (Select 2)",
                          'hb_frameless.countertop_boolean_cut'),
                         ("Remove", 'hb_frameless.remove_countertops')), None),
            ('actions', (("Convert to Products",
                          'hb_frameless.countertop_to_product',
                          'whole_room', True),), None,
             {'when': lambda p: p.countertop_construction != 'STANDARD'}),
            ('gap', None, None),
            ('label', None, "Backsplash"),
            ('actions', (("Add Backsplash", 'home_builder.add_backsplash'),
                         ("Edit Edges", 'home_builder.edit_backsplash')), None),
            ('actions', (("Material", 'home_builder.surface_material'),
                         ("Remove", 'home_builder.remove_backsplash')), None),
        ),
    },
}


def _corner_is_radius(props):
    from .props_hb_frameless import corner_is_radius
    return corner_is_radius(props)


def _tab_notes():
    from . import edge_pulls
    return edge_pulls.TAB_NOTES


def _has_molding_pack():
    from ...molding import packages as molding_packages
    return bool(molding_packages.profile_paths())


def _crown_thumbnail(ident):
    from . import molding_frameless
    return molding_frameless.profile_thumbnail(ident)


def _pull_thumbnail(ident):
    """The closet library's picture for a handle file, or None for the
    choices that have none (None, Custom)."""
    from ..closets import pulls_closets
    stem, ext = os.path.splitext(ident or '')
    if ext.lower() != '.blend':
        return None
    path = os.path.join(pulls_closets.HANDLES_DIR, stem + '.png')
    return path if os.path.exists(path) else None


# Saved cabinet groups, for the browser's User section: this namespace's
# create / save / load operators, as the sidebar's User box fires them.
USER_GROUPS = 'hb_frameless'


def user_groups():
    """Every saved cabinet group: [{name, filepath, thumbnail}]."""
    from .operators import ops_library
    return ops_library.get_user_library_items()


def place(context, product):
    """Put one product in the scene -- the same operator the sidebar's
    library buttons fire, so there is no second placement path."""
    bpy.ops.hb_frameless.draw_cabinet('INVOKE_DEFAULT',
                                      cabinet_name=product['key'])
