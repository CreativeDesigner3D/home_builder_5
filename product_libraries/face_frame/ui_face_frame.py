"""Face frame sidebar UI + shared draw helpers + selection awareness.

The sidebar is a parent panel with collapsible sub-panels:
    - Dimensions                (open by default)
    - Construction              (collapsed by default)
    - Face Frame Defaults       (collapsed by default)
    - Selection                 (dynamic - shows the active bay / stile / rail)
    - All Bays                  (collapsed by default)

Three popup operators provide focused editors that share these helpers:
    - hb_face_frame.cabinet_prompts    -> cabinet-wide only
    - hb_face_frame.bay_prompts        -> single bay
    - hb_face_frame.mid_stile_prompts  -> single mid stile

Adding a property to a section adds it everywhere because both the
sidebar sub-panels and the popups call the same draw_* helper.
"""
import textwrap

import bpy

from . import types_face_frame
from . import end_shelf_ends
from . import shelf_nosing
from . import bar_storage
from . import overall_depth
from . import panel_beside_base
from ... import units
from ..common import bun_foot


# ---------------------------------------------------------------------------
# Selection helper
# ---------------------------------------------------------------------------
def find_active_selection(context):
    """Identify what the user is editing based on the active object.

    Returns a tuple keyed by kind:
        ('none',)
        ('cabinet',   root)
        ('bay',       bay_obj, root)
        ('opening',   opening_obj, bay_obj, root)
        ('interior_region', leaf_obj, opening_obj, root)
        ('mid_stile', stile_obj, msi, root)
        ('end_stile', stile_obj, role, root)
        ('rail',      rail_obj, role, root)
        ('other',     obj, root)
    """
    obj = context.active_object
    if obj is None:
        return ('none',)
    root = types_face_frame.find_cabinet_root(obj)
    if root is None:
        return ('none',)
    if obj == root:
        return ('cabinet', root)
    if obj.get(types_face_frame.TAG_BAY_CAGE):
        return ('bay', obj, root)
    if obj.get(types_face_frame.TAG_OPENING_CAGE):
        bay_obj = obj.parent
        return ('opening', obj, bay_obj, root)
    if obj.get(types_face_frame.TAG_INTERIOR_REGION):
        # Walk up through (zero or more) split nodes to find the
        # owning opening so panels that need it (e.g. for context
        # labels) can resolve it without re-walking.
        opening_obj = obj.parent
        while opening_obj is not None and not opening_obj.get(
                types_face_frame.TAG_OPENING_CAGE):
            opening_obj = opening_obj.parent
        return ('interior_region', obj, opening_obj, root)
    role = obj.get('hb_part_role')
    if role == types_face_frame.PART_ROLE_MID_STILE:
        msi = obj.get('hb_mid_stile_index', 0)
        return ('mid_stile', obj, msi, root)
    if role in (types_face_frame.PART_ROLE_TOP_RAIL,
                types_face_frame.PART_ROLE_BOTTOM_RAIL):
        return ('rail', obj, role, root)
    if role in (types_face_frame.PART_ROLE_LEFT_STILE,
                types_face_frame.PART_ROLE_RIGHT_STILE):
        return ('end_stile', obj, role, root)
    return ('other', obj, root)


# ---------------------------------------------------------------------------
# Focused draw helpers - reused by sidebar sub-panels AND popup operators
# ---------------------------------------------------------------------------
def draw_identity(layout, root):
    """Editable cabinet name + read-only type. Compact."""
    cab_props = root.face_frame_cabinet
    row = layout.row()
    row.prop(root, 'name', text='', icon='MESH_CUBE')
    row.label(text=cab_props.cabinet_type)
    layout.prop(cab_props, 'existing_cabinet')
    if cab_props.existing_cabinet:
        layout.label(text="Already on site: shown gray, not built or priced",
                     icon='INFO')


def draw_dimensions(layout, root):
    cab_props = root.face_frame_cabinet
    bay_count = sum(
        1 for c in root.children if c.get(types_face_frame.TAG_BAY_CAGE)
    )
    col = layout.column(align=True)
    col.prop(cab_props, 'width', text="Width")
    # Resize anchor: which edge holds still when the width changes.
    # Not meaningful on corner cabinets (their footprint is wall-tied).
    if cab_props.corner_type == 'NONE':
        anchor_row = col.row(align=True)
        anchor_row.label(text="Anchor")
        anchor_row.prop(cab_props, 'anchor_side', expand=True)
    col.prop(cab_props, 'overall_depth', text="Depth")
    col.prop(cab_props, 'height', text="Height")
    # Height above floor: local Z (walls and cabinet groups sit at the
    # floor, so local Z reads as distance off the floor). Uppers always
    # show it - setting one down on a counter top was a transform-only
    # move before. Other types surface it only once they're lifted, so
    # a floor cabinet doesn't invite an accidental float.
    if root.get('CABINET_TYPE') == 'UPPER' or abs(root.location.z) > 0.001:
        col.prop(root, 'location', index=2, text="Height Above Floor")
    # Corner cabinets: stub-side lengths perpendicular to each wall.
    # Drive the L-shape of the carcass and the inset of each face frame
    # from the wall corner. width / depth here is the full bounding
    # square; left_depth / right_depth carve the L back out of it.
    if cab_props.corner_type != 'NONE':
        col.separator()
        col.prop(cab_props, 'left_depth', text="Left Depth")
        col.prop(cab_props, 'right_depth', text="Right Depth")
        _draw_clip_back(col, root, cab_props)
        col.separator()
        if cab_props.corner_type == 'PIE_CUT':
            col.label(text="Pie Cut Options")
            col.prop(cab_props, 'exterior_option',  text="Door Swing")
            if cab_props.exterior_option == 'REVOLVING_DOORS':
                row = col.row(align=True)
                row.label(text="Handle Side")
                row.prop(cab_props, 'revolving_pull_side', expand=True)
            is_upper = root.get('CABINET_TYPE') == 'UPPER'
            col.prop(cab_props, 'exterior_config', text="Config")
            col.prop(cab_props, 'interior_option',  text="Interior")
            if not is_upper:
                _draw_corner_adjustable_shelves(col, cab_props)
            col.prop(cab_props, 'corner_finish_interior', text="Finish Interior")
            col.prop(cab_props, 'corner_remove_bottom', text="Remove Bottom")
            col.prop(cab_props, 'tray_compartment', text="Tray Compartment")
            if cab_props.tray_compartment != 'NONE':
                col.prop(cab_props, 'tray_compartment_width', text="Tray Comp. Width")
                col.prop(cab_props, 'tray_compartment_qty', text="Divider Qty")
                col.prop(cab_props, 'tray_compartment_divider_thickness', text="Divider Thickness")
                col.prop(cab_props, 'tray_compartment_setback', text="Divider Setback")
            draw_corner_sections(layout, cab_props)
        elif cab_props.corner_type == 'DIAGONAL':
            col.label(text="Exterior Configuration")
            col.prop(cab_props, 'exterior_config', text="Config")
            if cab_props.exterior_config == 'SINK_DOORS':
                col.prop(cab_props, 'corner_apron_height',
                         text="Apron Height")
            col.prop(cab_props, 'diag_door_swing', text="Door Swing")
            col.prop(cab_props, 'interior_option', text="Interior")
            if root.get('CABINET_TYPE') != 'UPPER':
                _draw_corner_adjustable_shelves(col, cab_props)
            col.prop(cab_props, 'corner_finish_interior', text="Finish Interior")
            col.prop(cab_props, 'corner_remove_bottom', text="Remove Bottom")
            draw_corner_sections(layout, cab_props)
        elif cab_props.corner_type == 'PIE_CUT_DRAWER':
            col.label(text="Pie Cut Drawer Options")
            col.prop(cab_props, 'pie_drawer_qty', text="Drawer Qty")
            # Per-section opening heights (top to bottom). Section rows label
            # by content ("Doors") until a dedicated drawer-front content type
            # lands; the height + lock controls are what matter here.
            draw_corner_sections(layout, cab_props)
    # Angled standard cabinet: per-side depth unlocks. Single-bay: the
    # face frame becomes the hypotenuse spanning the two front edges;
    # the back stays at cab_props.depth between the sides. Multi-bay:
    # only the FIRST bay angles for the left depth and only the LAST
    # for the right; middle bays stay square, with the bend points at
    # the mid stiles.
    else:
        col.separator()
        left_row = col.row(align=True)
        field = left_row.row(align=True)
        field.enabled = cab_props.unlock_left_depth
        field.prop(cab_props, 'left_depth', text="Left Depth")
        lock_icon = 'UNLOCKED' if cab_props.unlock_left_depth else 'LOCKED'
        left_row.prop(cab_props, 'unlock_left_depth', text="", icon=lock_icon)

        right_row = col.row(align=True)
        field = right_row.row(align=True)
        field.enabled = cab_props.unlock_right_depth
        field.prop(cab_props, 'right_depth', text="Right Depth")
        lock_icon = 'UNLOCKED' if cab_props.unlock_right_depth else 'LOCKED'
        right_row.prop(cab_props, 'unlock_right_depth', text="", icon=lock_icon)


def _draw_clip_back(col, root, cab_props):
    """Back clip row. A base corner calculates its clip: the row shows
    the calculated leg with a lock, and unlocking it gives the typed
    field. Other corners only have the typed field."""
    from . import corner_accessory_models as cam
    cabinet_type = root.get('CABINET_TYPE') or cab_props.cabinet_type
    corner_type = cab_props.corner_type
    if corner_type == 'PIE_CUT_DRAWER':
        return
    if cabinet_type != 'BASE' or corner_type not in ('PIE_CUT', 'DIAGONAL'):
        col.prop(cab_props, 'clip_back_amount', text="Clip Back")
        return
    auto = cam.clip_back_is_auto(cab_props, corner_type, cabinet_type)
    row = col.row(align=True)
    if auto:
        leg = cam.clip_back_leg(cab_props, corner_type, cabinet_type)
        value = units.unit_to_string(
            bpy.context.scene.unit_settings, leg) if leg > 0.0 else "None"
        split = row.split(factor=0.5, align=True)
        split.label(text="Clip Back")
        right = split.row(align=True)
        right.alignment = 'RIGHT'
        right.label(text=value)
    else:
        row.prop(cab_props, 'clip_back_amount', text="Clip Back")
    row.prop(cab_props, 'clip_back_auto', text="",
             icon='LOCKED' if auto else 'UNLOCKED')


def _draw_corner_adjustable_shelves(col, cab_props):
    """Base / tall corner opt-in for shelves behind the doors. Greyed
    while a susan interior option fills the cavity (the recalc ignores
    the toggle then)."""
    row = col.row()
    row.enabled = cab_props.interior_option == 'NONE'
    row.prop(cab_props, 'corner_adjustable_shelves',
             text="Adjustable Shelves")


def _corner_door_shelves_on(cab_props):
    """True when corner DOORS sections build adjustable shelves: always
    on uppers, opt-in on base / tall corners with no susan."""
    return (cab_props.cabinet_type == 'UPPER'
            or (cab_props.corner_adjustable_shelves
                and cab_props.interior_option == 'NONE'))


_CORNER_SECTION_LABELS = {
    'DOORS':       "Doors",
    'FALSE_FRONT': "False Front",
    'OPEN':        "Open",
}


def draw_corner_sections(layout, cab_props):
    """Per-section height controls for a diagonal corner cabinet.

    One row per section, top to bottom. Each row shows the section's
    content kind and an editable height with a lock toggle: locked
    sections hold their height, unlocked sections share the leftover
    space equally (see _solve_section_heights). Open sections also get
    a shelf-count field.
    """
    sections = cab_props.corner_sections
    # A lone OPEN section still shows for its shelf count, a lone UPPER
    # doors section (e.g. the bi-fold upper) for its shelf-qty override,
    # and any DOORS / FALSE_FRONT section for its per-section overlay
    # overrides (corners have no opening cages, so the standard
    # per-opening overlay unlocks live here instead).
    has_open = any(s.content == 'OPEN' for s in sections)
    has_upper_doors = (_corner_door_shelves_on(cab_props)
                       and any(s.content == 'DOORS' for s in sections))
    has_fronts = any(s.content in ('DOORS', 'FALSE_FRONT')
                     for s in sections)
    if (len(sections) < 2 and not has_open and not has_upper_doors
            and not has_fronts):
        return
    box = layout.box()
    box.label(text="Sections (top to bottom)")
    for idx, section in enumerate(sections):
        kind = _CORNER_SECTION_LABELS.get(section.content, section.content)
        col = box.column(align=True)
        col.label(text="%d. %s" % (idx + 1, kind))
        row = col.row(align=True)
        field = row.row(align=True)
        # A single unlocked section has no leftover to share, so its
        # height is always the full span - lock toggle would be a no-op.
        field.enabled = section.unlock_height
        field.prop(section, 'height', text="Height")
        lock_icon = 'UNLOCKED' if section.unlock_height else 'LOCKED'
        row.prop(section, 'unlock_height', text="", icon=lock_icon)
        if section.content == 'GARAGE':
            col.prop(section, 'garage_door_type', text="Garage Door")
            col.prop(section, 'garage_side_doors',
                     text="Hinged Doors on Sides")
        if section.content == 'OPEN':
            col.prop(section, 'shelf_qty', text="Shelves")
        elif (section.content == 'DOORS'
              and _corner_door_shelves_on(cab_props)):
            # Door sections with shelves auto-count them by height; the
            # lock mirrors the standard interior-item qty pattern
            # (locked = auto, unlocked = manual override).
            qty_row = col.row(align=True)
            field = qty_row.row(align=True)
            field.enabled = section.unlock_shelf_qty
            field.prop(section, 'shelf_qty', text="Shelves")
            lock_icon = ('UNLOCKED' if section.unlock_shelf_qty
                         else 'LOCKED')
            qty_row.prop(section, 'unlock_shelf_qty', text="",
                         icon=lock_icon)
        if section.content in ('DOORS', 'FALSE_FRONT', 'GARAGE'):
            # Per-section overlay overrides (locked = cabinet default,
            # unlocked = this section's own value) -- e.g. extra bottom
            # overlay so an upper corner door covers a light rail.
            overlays = [
                ('top_overlay', 'unlock_top_overlay', "Top Overlay"),
                ('bottom_overlay', 'unlock_bottom_overlay',
                 "Bottom Overlay")]
            # Revolving pie cut doors sit inset, so the sides have no
            # overlay to set.
            if not (cab_props.corner_type == 'PIE_CUT'
                    and cab_props.exterior_option == 'REVOLVING_DOORS'):
                overlays += [
                    ('left_overlay', 'unlock_left_overlay', "Left Overlay"),
                    ('right_overlay', 'unlock_right_overlay',
                     "Right Overlay")]
            for ov_prop, unlock_prop, label in overlays:
                ov_row = col.row(align=True)
                field = ov_row.row(align=True)
                field.enabled = getattr(section, unlock_prop)
                field.prop(section, ov_prop, text=label)
                lock_icon = ('UNLOCKED' if getattr(section, unlock_prop)
                             else 'LOCKED')
                ov_row.prop(section, unlock_prop, text="", icon=lock_icon)


def _all_bays_flush_kick(root):
    """True when every bay of the cabinet was set to a flush toe kick
    from the bay menu (kick height locked at 0). That override builds
    the cabinet flush whatever the cabinet's own toe kick type says. A
    cabinet whose own kick height is 0 leaves its bays unlocked, so it
    doesn't count."""
    bays = [c for c in getattr(root, 'children', ())
            if c.get(types_face_frame.TAG_BAY_CAGE)]
    return bool(bays) and all(
        b.face_frame_bay.unlock_kick_height
        and b.face_frame_bay.kick_height <= 1e-6 for b in bays)


def draw_construction(layout, cab_props):
    """Toe kick (if applicable). Panel roots have no carcass - the
    section collapses to just the finished-ends block (which itself
    is irrelevant for panels but harmless to leave visible)."""
    if cab_props.cabinet_type == 'PANEL':
        layout.label(text="No carcass - face frame only", icon='INFO')
        return

    if cab_props.cabinet_type in ('BASE', 'TALL', 'LAP_DRAWER'):
        box = layout.box()
        box.prop(cab_props, 'show_toe_kick', text="Toe Kick",
                 icon='TRIA_DOWN' if cab_props.show_toe_kick else 'TRIA_RIGHT',
                 emboss=False)
        caster_ok = (cab_props.cabinet_type == 'BASE'
                     and cab_props.corner_type == 'NONE')
        casters = caster_ok and cab_props.caster_type != 'NONE'
        if cab_props.show_toe_kick and caster_ok:
            col = box.column(align=True)
            col.prop(cab_props, 'caster_type', text="Casters")
            if casters:
                if bun_foot.caster_adjusts(cab_props.caster_type):
                    col.prop(cab_props, 'caster_rail_height')
                    col.prop(cab_props, 'toe_kick_height',
                             text="Reveal to Floor")
                else:
                    col.prop(cab_props, 'toe_kick_height',
                             text="Caster Height")
                from . import caster_blocking
                root = cab_props.id_data
                col.label(text="Blocking: " + caster_blocking.text(root))
                for label, idname, options in caster_blocking.reveal_choices(root):
                    op = col.operator(idname, text=label)
                    for key, value in options.items():
                        setattr(op, key, value)
                sub = col.column(align=True)
                sub.label(text="Caster Insets")
                sub.prop(cab_props, 'bun_foot_offset_front', text="Front")
                sub.prop(cab_props, 'bun_foot_offset_back', text="Back")
                sub.prop(cab_props, 'bun_foot_offset_left', text="Left")
                sub.prop(cab_props, 'bun_foot_offset_right', text="Right")
        if cab_props.show_toe_kick and not casters:
            col = box.column(align=True)
            col.prop(cab_props, 'toe_kick_type', text="Type")
            if (cab_props.toe_kick_type != 'FLUSH'
                    and _all_bays_flush_kick(cab_props.id_data)):
                col.label(text="Flush (set on bays)", icon='INFO')
            if cab_props.toe_kick_type == 'BUN_FEET':
                col.prop(cab_props, 'bun_foot_style', text="Foot")
                if cab_props.corner_type == 'NONE':
                    col.prop(cab_props, 'bun_feet_open')
                    col.prop(cab_props, 'bun_foot_corner_mode', text="")
                    if cab_props.bun_foot_corner_mode == 'CUSTOM':
                        grid = col.grid_flow(row_major=True, columns=2, align=True)
                        grid.prop(cab_props, 'bun_foot_back_left',
                                  toggle=True)
                        grid.prop(cab_props, 'bun_foot_back_right',
                                  toggle=True)
                        grid.prop(cab_props, 'bun_foot_front_left',
                                  toggle=True)
                        grid.prop(cab_props, 'bun_foot_front_right',
                                  toggle=True)
                    sub = col.column(align=True)
                    sub.label(text="Foot Offsets")
                    sub.prop(cab_props, 'bun_foot_offset_front', text="Front")
                    sub.prop(cab_props, 'bun_foot_offset_back', text="Back")
                    sub.prop(cab_props, 'bun_foot_offset_left', text="Left")
                    sub.prop(cab_props, 'bun_foot_offset_right', text="Right")
            col.prop(cab_props, 'toe_kick_height', text="Height")
            # Floating vanity construction: only a floating kick can
            # carry it, and the height above is then the gap it floats.
            if cab_props.toe_kick_type == 'FLOATING':
                col.prop(cab_props, 'floating_vanity',
                         text="Floating Vanity Construction")
            # Open underneath has no kick behind the feet, so nothing
            # to set back, inset or finish.
            open_feet = (cab_props.toe_kick_type == 'BUN_FEET'
                         and cab_props.corner_type == 'NONE'
                         and cab_props.bun_feet_open)
            if not open_feet:
                col.prop(cab_props, 'toe_kick_setback', text="Setback")
                col.prop(cab_props, 'inset_toe_kick_left', text="Left Inset")
                col.prop(cab_props, 'inset_toe_kick_right', text="Right Inset")
            if (not open_feet and cab_props.corner_type == 'NONE'
                    and cab_props.toe_kick_type in ('NOTCH', 'LOOSE',
                                                    'LOOSE_FLUSH',
                                                    'BUN_FEET')):
                col.prop(cab_props, 'inset_toe_kick_rear', text="Rear Inset")
            # Back insets pull each arm's rear (wall-side) rail off its wall;
            # corner cabinets only (no wall-side rail on a straight run).
            if cab_props.corner_type != 'NONE':
                col.prop(cab_props, 'inset_toe_kick_back_left', text="Back Left Inset")
                col.prop(cab_props, 'inset_toe_kick_back_right', text="Back Right Inset")
            if not open_feet:
                row = col.row(align=True)
                row.prop(cab_props, 'include_finish_toe_kick', text="Finish Toe Kick")
                sub = row.row(align=True)
                sub.enabled = cab_props.include_finish_toe_kick
                sub.prop(cab_props, 'finish_toe_kick_type', text="")
            if cab_props.corner_type == 'NONE':
                col.prop(cab_props, 'base_moulding_stops_at_face_frame',
                         text="Base Moulding Stops at Face Frame")

    box = layout.box()
    box.prop(cab_props, 'show_finished_ends', text="Finished Ends and Backs",
             icon='TRIA_DOWN' if cab_props.show_finished_ends else 'TRIA_RIGHT',
             emboss=False)
    if cab_props.show_finished_ends:
        draw_finished_ends(box, cab_props)

    abx = layout.box()
    abx.prop(cab_props, 'show_angled_back_extension',
             text="Angled Back Extension",
             icon='TRIA_DOWN' if cab_props.show_angled_back_extension
             else 'TRIA_RIGHT', emboss=False)
    if cab_props.show_angled_back_extension:
        col = abx.column(align=True)
        col.prop(cab_props, 'extend_back_left', text="Extend Back Left X")
        # Convert this end's extension into an attached wing instead of
        # splaying the carcass: the carcass stays square and a flat panel
        # is added along the same angled line. Only meaningful when the
        # extend above is non-zero.
        row = col.row()
        row.enabled = cab_props.extend_back_left != 0.0
        row.prop(cab_props, 'wing_attached_left', text="Attach as Wing")
        row = col.row()
        row.enabled = (cab_props.extend_back_left > 0.0
                       and not cab_props.wing_attached_left)
        row.prop(cab_props, 'open_left_end', text="Open into Corner")
        if cab_props.wing_attached_left and cab_props.extend_back_left != 0.0:
            # Manual run for the wing panel (0 = automatic, the full
            # extension line). Front edge stays anchored on the cabinet.
            col.prop(cab_props, 'wing_width_left', text="Wing Width")
        col.separator()
        col.prop(cab_props, 'extend_back_right', text="Extend Back Right X")
        row = col.row()
        row.enabled = cab_props.extend_back_right != 0.0
        row.prop(cab_props, 'wing_attached_right', text="Attach as Wing")
        row = col.row()
        row.enabled = (cab_props.extend_back_right > 0.0
                       and not cab_props.wing_attached_right)
        row.prop(cab_props, 'open_right_end', text="Open into Corner")
        if cab_props.wing_attached_right and cab_props.extend_back_right != 0.0:
            col.prop(cab_props, 'wing_width_right', text="Wing Width")

    # Uppers only: hutch / over-stool / corner-cover extensions, grouped
    # under one collapsible category (rarely used).
    if cab_props.cabinet_type == 'UPPER':
        uex = layout.box()
        uex.prop(cab_props, 'show_upper_extensions', text="Upper Extensions",
                 icon='TRIA_DOWN' if cab_props.show_upper_extensions
                 else 'TRIA_RIGHT', emboss=False)
        if cab_props.show_upper_extensions:
            # Drop the left / right sides + end stiles below the box
            # (hutch look). Left and right are independent.
            box = uex.box()
            box.label(text="Extend Ends Down")
            col = box.column(align=True)
            col.prop(cab_props, 'extend_left_end_down', text="Left")
            if cab_props.extend_left_end_down:
                col.prop(cab_props, 'extend_left_end_down_amount', text="Left Drop")
                _draw_shaped_leg(col, cab_props, 'left', "Left Shaped Leg")
            col.prop(cab_props, 'extend_right_end_down', text="Right")
            if cab_props.extend_right_end_down:
                col.prop(cab_props, 'extend_right_end_down_amount', text="Right Drop")
                _draw_shaped_leg(col, cab_props, 'right', "Right Shaped Leg")
            # Finished back closes the recess once a side is dropped.
            if cab_props.extend_left_end_down or cab_props.extend_right_end_down:
                box.prop(cab_props, 'hutch_finished_back',
                         text="Finished Back in Recess")

            # Drop BOTH sides below the box as furniture legs (over-stool
            # look) - decorative front profile + a shelf / towel bar.
            box = uex.box()
            box.label(text="Extend Sides Down")
            col = box.column(align=True)
            col.prop(cab_props, 'extend_sides_down', text="Extend Sides Down")
            if cab_props.extend_sides_down:
                col.prop(cab_props, 'extend_sides_down_amount', text="Sides Drop")
                col.prop(cab_props, 'overall_height', text="Overall Height")
                col.prop(cab_props, 'side_front_profile', text="Front Profile")
                col.prop(cab_props, 'overstool_accessory', text="Accessory")
                if cab_props.overstool_accessory != 'TOWEL_BAR':
                    col.prop(cab_props, 'overstool_shelf_edge', text="Shelf Edge")
                    if cab_props.overstool_shelf_edge == 'BULLNOSE':
                        col.prop(cab_props, 'overstool_shelf_edge_radius',
                                 text="Edge Radius")

            # Bottom panel overhangs a side to cover the void where two
            # uppers meet in a corner (bottom only - faces stay square).
            box = uex.box()
            box.label(text="Extend Bottom", icon='MOD_BEVEL')
            col = box.column(align=True)
            col.prop(cab_props, 'extend_bottom_left', text="Extend Bottom Left X")
            col.prop(cab_props, 'extend_bottom_right', text="Extend Bottom Right X")

            # Same for the top panel (void above the corner meeting).
            box = uex.box()
            box.label(text="Extend Top", icon='MOD_BEVEL')
            col = box.column(align=True)
            col.prop(cab_props, 'extend_top_left', text="Extend Top Left X")
            col.prop(cab_props, 'extend_top_right', text="Extend Top Right X")

    # Decorative corners: a milled post let into a vertical corner.
    # Picking a style alone does nothing - the corners it goes on are
    # chosen per corner below, so one cabinet can carry a post on just
    # the exposed end of a run or on all four corners of an island.
    dcbox = layout.box()
    dcbox.prop(cab_props, 'show_decorative_corners', text="Decorative Corners",
               icon='TRIA_DOWN' if cab_props.show_decorative_corners
               else 'TRIA_RIGHT', emboss=False)
    if cab_props.show_decorative_corners:
        dcbox.prop(cab_props, 'decorative_corner_style', text="Style")
        if cab_props.decorative_corner_style != 'NONE':
            col = dcbox.column(align=True)
            col.label(text="Corners")
            row = col.row(align=True)
            row.prop(cab_props, 'decorative_corner_front_left', toggle=True)
            row.prop(cab_props, 'decorative_corner_front_right', toggle=True)
            row = col.row(align=True)
            row.prop(cab_props, 'decorative_corner_back_left', toggle=True)
            row.prop(cab_props, 'decorative_corner_back_right', toggle=True)
            # Turned posts are 2" x 2" only, so they get no size field:
            # the bottom detail's square base and the crown block run
            # are the two lengths a job actually varies. Clipped
            # corners come in any size and have no details.
            style = cab_props.decorative_corner_style
            clipped = style in ('CLIPPED', 'GOTHIC')
            col = dcbox.column(align=True)
            if clipped:
                col.prop(cab_props, 'decorative_corner_size',
                         text="Clip Size")
            if style == 'GOTHIC':
                col.prop(cab_props, 'decorative_corner_ball_cuts',
                         text="Ball Cuts")
                col.prop(cab_props, 'decorative_corner_route_stop',
                         text="Route Stop")
                col.prop(cab_props, 'decorative_corner_center_cut_top',
                         text="Center Cut From Top")
            col.prop(cab_props, 'decorative_corner_bottom', text="Bottom")
            if not clipped:
                col.prop(cab_props, 'decorative_corner_top_detail',
                         text="Top Transition Detail")
                col.prop(cab_props, 'decorative_corner_detail_height',
                         text="Transition Detail Height")
                col.prop(cab_props, 'decorative_corner_block_run',
                         text="Square Block Run")
        # Gothic stiles: ball cuts down a widened end stile (the flat
        # face frame counterpart of the Gothic clipped corner).
        col = dcbox.column(align=True)
        col.label(text="Gothic Stiles")
        row = col.row(align=True)
        row.prop(cab_props, 'gothic_stile_left', text="Left", toggle=True)
        row.prop(cab_props, 'gothic_stile_right', text="Right", toggle=True)
        if cab_props.gothic_stile_left or cab_props.gothic_stile_right:
            col.prop(cab_props, 'gothic_stile_type', text="Type")
            col.prop(cab_props, 'gothic_ball_cuts', text="Ball Cuts")
            col.prop(cab_props, 'gothic_route_stop', text="Route Stop")
            col.prop(cab_props, 'gothic_center_cut_top', text="Center Cut From Top")

    # Furniture wood top sits at the bottom - a finishing option layered
    # on after the carcass, ends, and any extensions are set.
    box = layout.box()
    box.prop(cab_props, 'show_wood_top', text="Furniture Wood Top",
             icon='TRIA_DOWN' if cab_props.show_wood_top else 'TRIA_RIGHT',
             emboss=False)
    if cab_props.show_wood_top:
        box.prop(cab_props, 'furniture_top', text="Enable")
        if cab_props.furniture_top:
            col = box.column(align=True)
            col.prop(cab_props, 'furniture_top_thickness', text="Thickness")
            col.label(text="Overhang")
            col.prop(cab_props, 'furniture_top_overhang_front', text="Front")
            col.prop(cab_props, 'furniture_top_overhang_back', text="Back")
            col.prop(cab_props, 'furniture_top_overhang_left', text="Left")
            col.prop(cab_props, 'furniture_top_overhang_right', text="Right")
            # Plan shape + its per-shape inputs (bow altitude / corner
            # radii). Waterfall has no extra inputs - the drop panels
            # follow the top's ends, thickness, and plan depth.
            col = box.column(align=True)
            col.prop(cab_props, 'furniture_top_shape', text="Shape")
            if cab_props.furniture_top_shape == 'BOW_BACK':
                col.prop(cab_props, 'furniture_top_bow_altitude',
                         text="Bow Altitude")
            elif cab_props.furniture_top_shape == 'RADIUS':
                col.label(text="Corner Radius")
                col.prop(cab_props, 'furniture_top_radius_front_left',
                         text="Front Left")
                col.prop(cab_props, 'furniture_top_radius_front_right',
                         text="Front Right")
                col.prop(cab_props, 'furniture_top_radius_back_left',
                         text="Back Left")
                col.prop(cab_props, 'furniture_top_radius_back_right',
                         text="Back Right")

    # Decorative bottom-rail profile (valance) - base / tall / upper. The
    # chosen '* Cutter' curve is cut into the bottom rail with fixed end
    # details and a stretched middle (see
    # types_face_frame._apply_bottom_rail_profile).
    if cab_props.cabinet_type in ('BASE', 'TALL', 'UPPER'):
        rpbox = layout.box()
        rpbox.prop(cab_props, 'show_bottom_rail_profile',
                   text="Bottom Rail Profile",
                   icon='TRIA_DOWN' if cab_props.show_bottom_rail_profile
                   else 'TRIA_RIGHT', emboss=False)
        if cab_props.show_bottom_rail_profile:
            rpbox.prop(cab_props, 'bottom_rail_profile', text="Profile")
            if cab_props.cabinet_type in ('BASE', 'TALL'):
                col = rpbox.column(align=True)
                col.prop(cab_props, 'toe_kick_valance')
                sub = col.column(align=True)
                sub.active = cab_props.toe_kick_valance
                sub.prop(cab_props, 'toe_kick_valance_profile',
                         text="Profile")
                sub.prop(cab_props, 'toe_kick_valance_loose')


def draw_ada_sink_options(layout, root):
    """The raked underside of an accessible sink, and what it works out
    to. Accessible sink products only."""
    from . import types_face_frame
    if not root.get(types_face_frame.ADA_SINK_TAG):
        return
    cab = root.face_frame_cabinet

    box = layout.box()
    box.label(text="Knee Clearance", icon='MOD_BEVEL')
    col = box.column(align=True)
    col.prop(cab, 'ada_side_shape', text="Raked Sides")
    sub = col.column(align=True)
    sub.enabled = cab.ada_side_shape
    sub.prop(cab, 'ada_side_wall_run', text="Full Height At Wall")
    sub.prop(cab, 'ada_side_front_run', text="Band At Front")
    sub.prop(cab, 'ada_side_front_height', text="Band Height")

    # Sink bays: one per sink, a partition between each pair.
    bays = [c for c in root.children
            if c.get(types_face_frame.TAG_BAY_CAGE)]
    row = box.row(align=True)
    row.label(text="Sink Bays: %d" % len(bays))
    sub = row.row(align=True)
    # Deleting the only bay deletes the cabinet.
    sub.enabled = len(bays) > 1
    op = sub.operator('hb_face_frame.delete_bay', text="", icon='REMOVE')
    op.bay_index = max(len(bays) - 1, 0)
    op = row.operator('hb_face_frame.insert_bay', text="", icon='ADD')
    op.bay_index = max(len(bays) - 1, 0)
    op.direction = 'AFTER'
    if len(bays) > 1:
        # Each bay's front in the band: false front or working drawer.
        col = box.column(align=True)
        for bay in sorted(bays, key=lambda b: b.get('hb_bay_index', 0)):
            col.prop(bay.face_frame_bay, 'ada_front_kind',
                     text="Bay %d Top" % (bay.get('hb_bay_index', 0) + 1))

    col = box.column(align=True)
    col.prop(cab, 'ada_front_construction', text="Front")
    sub = col.row(align=True)
    sub.enabled = cab.ada_side_shape
    sub.prop(cab, 'ada_angled_front_construction', text="Angled Front")

    rake = root.get('ADA_RAKE_LENGTH')
    if rake:
        info = box.column(align=True)
        info.label(text='Rake %s" over %s" of depth, dropping %s"' % (
            rake, root.get('ADA_RAKE_RUN'), root.get('ADA_RISE')))
        info.label(text='Floats %.3g" off the floor (toe kick height)'
                        % (cab.toe_kick_height / 0.0254))


def draw_galley_options(layout, root):
    """Galley workstation cabinets: size and the front apron setback."""
    if not str(root.get('CLASS_NAME', '')).startswith('Galley'):
        return
    cab = root.face_frame_cabinet
    box = layout.box()
    box.label(text="Galley Workstation", icon='MOD_BUILD')
    box.prop(cab, 'galley_size', text="Size")
    box.prop(cab, 'galley_front_apron_setback', text="Front Apron Setback")
    box.prop(cab, 'galley_drain_bay', text="Drain Bay")


def draw_refrigerator_options(layout, root):
    """Refrigerator opening height + per-side raise. Refrigerator cabinets only.

    Opening Height drives the bottom appliance opening node and keeps the
    carcass back in sync. Raise Left / Right lift that side's carcass side
    panel AND end stile to the top of the opening, so the side spans only the
    door zone above the fridge (handy for sliding a wider unit past one end)."""
    if root.get('CLASS_NAME') not in ('RefrigeratorCabinet',
                                      'LaundryCabinet'):
        return
    cab = root.face_frame_cabinet
    box = layout.box()
    box.label(text=("Laundry" if root.get('CLASS_NAME') == 'LaundryCabinet'
                    else "Refrigerator"), icon='MOD_BUILD')
    box.prop(cab, 'refrigerator_opening_height', text="Opening Height")
    row = box.row(align=True)
    row.label(text="Raise Side Up:")
    row.prop(cab, 'raise_left_to_refrigerator_height', text="Left", toggle=True)
    row.prop(cab, 'raise_right_to_refrigerator_height', text="Right", toggle=True)
    row = box.row(align=True)
    row.label(text="Stile In Lieu Of Leg:")
    row.prop(cab, 'refrigerator_stile_left', text="Left", toggle=True)
    row.prop(cab, 'refrigerator_stile_right', text="Right", toggle=True)


def draw_wedge(layout, root):
    """Tip-up wedge calculator + live inputs. Refrigerator cabinets only.

    When enabled the three calc inputs are shown as live props (their
    update callback re-runs recalc, so the chamfer tracks edits); the
    calculator dialog is still available for the guided preview."""
    if root.get('CLASS_NAME') not in ('RefrigeratorCabinet',
                                      'LaundryCabinet'):
        return
    cab = root.face_frame_cabinet
    box = layout.box()
    box.label(text="Tip-Up Wedge", icon='MOD_BEVEL')
    if cab.wedge_enabled:
        col = box.column(align=True)
        col.prop(cab, 'wedge_ceiling_height', text="Ceiling")
        col.prop(cab, 'wedge_fudge', text="Fudge")
        col.prop(cab, 'wedge_max_height', text="Max Height")
        row = box.row(align=True)
        row.operator("hb_face_frame.add_refrigerator_wedge",
                     text="Calculator", icon='MOD_BEVEL')
        row.operator("hb_face_frame.remove_refrigerator_wedge",
                     text="Remove", icon='X')
    else:
        box.operator("hb_face_frame.add_refrigerator_wedge", icon='MOD_BEVEL')


def draw_sloped_top(layout, root):
    """Sloped top toggle + back height. Cabinets with a solid top panel
    (uppers and talls) only."""
    if not any(c.get('hb_part_role') == types_face_frame.PART_ROLE_TOP
               for c in root.children):
        return
    cab = root.face_frame_cabinet
    box = layout.box()
    box.prop(cab, 'sloped_top', icon='IPO_LINEAR')
    if cab.sloped_top:
        box.prop(cab, 'sloped_top_back_height', text="Height at Back")
        # The recalc publishes the angle only when it could slope the top.
        if 'SLOPED_TOP_ANGLE' not in root:
            box.label(text="Back height must be below the cabinet height",
                      icon='ERROR')
        else:
            box.label(text=f"Slope {root['SLOPED_TOP_ANGLE']:g}°")


def _is_floating_shelf(obj):
    """True when obj (or its cabinet root) is a floating shelf."""
    root = types_face_frame.find_cabinet_root(obj)
    return root is not None and bool(root.get('IS_FLOATING_SHELF'))


def floating_shelf_height_label(root):
    """What the shelf's Z reads as, given what it hangs off.

    A shelf dropped on a wall parents to the wall, whose origin sits on
    the floor. A shelf dropped into a cabinet opening parents to that
    opening's cage, whose origin sits on the inside bottom of the
    opening -- the same datum the host's re-fit clamps the shelf
    against, so 0 is the shelf resting on that bottom.
    """
    parent = root.parent
    if (parent is not None
            and types_face_frame.find_cabinet_root(parent) is not None):
        return "Height From Cabinet Bottom"
    return "Height Off Floor"


def draw_floating_shelf(layout, root):
    """Floating shelf prompts: type, dimensions, mounting height,
    finished ends, and the Heavy-Duty light groove. Shown in the sidebar
    (HB_FACE_FRAME_PT_floating_shelf) and the right-click popup. Height
    (Dim Z) is the shelf's overall thickness."""
    cab = root.face_frame_cabinet
    shelf = root.floating_shelf

    # Linked group: every edit below carries to the other shelves.
    others = types_face_frame.floating_shelf_group_members(root)
    if others:
        row = layout.row(align=True)
        row.label(text=f"Linked with {len(others)} other shelf"
                       f"{'' if len(others) == 1 else 'ves'}",
                  icon='LINKED')
        row.operator("hb_face_frame.unlink_floating_shelf",
                     text="Unlink", icon='UNLINKED')

    layout.prop(shelf, 'shelf_type', text="Type")

    col = layout.column(align=True)
    col.prop(cab, 'width', text="Width")
    col.prop(cab, 'depth', text="Depth")
    col.prop(cab, 'height', text="Thickness")

    # Where the shelf sits. The root's Z IS the shelf bottom in its
    # parent's frame, so this is the placement height straight off the
    # object -- editing it live is the point, and it is the only way to
    # change the height once the shelf is down.
    layout.prop(root, 'location', index=2,
                text=floating_shelf_height_label(root))

    box = layout.box()
    box.label(text="Finished Ends")
    row = box.row(align=True)
    row.prop(shelf, 'finish_left', text="Left", toggle=True)
    row.prop(shelf, 'finish_right', text="Right", toggle=True)
    # A corner end miters into the shelf on the other wall instead of
    # taking an end panel.
    box.prop(shelf, 'corner_left', text="Left Corner")
    box.prop(shelf, 'corner_right', text="Right Corner")

    # Front edges, plus the finished ends' edges.
    layout.prop(shelf, 'edge_profile', text="Edge")
    layout.prop(shelf, 'material_thickness', text="Top & Bottom Thickness")

    layout.separator()
    layout.operator("hb_face_frame.duplicate_floating_shelf",
                    text="Set Quantity & Spacing...", icon='LINENUMBERS_ON')

    # Light groove - Medium / Heavy Duty shelves only.
    if shelf.shelf_type in ('MEDIUM_DUTY', 'HEAVY_DUTY'):
        gbox = layout.box()
        gbox.label(text="Light Groove")
        grow = gbox.row(align=True)
        grow.prop(shelf, 'include_groove_top', text="Top", toggle=True)
        grow.prop(shelf, 'include_groove_bottom', text="Bottom", toggle=True)
        gsub = gbox.column(align=True)
        gsub.enabled = shelf.include_groove_top or shelf.include_groove_bottom
        top_label = ("Top Distance From Front" if shelf.groove_top_from_front
                     else "Top Distance From Rear")
        gsub.prop(shelf, 'groove_distance_from_rear', text=top_label)
        gsub.prop(shelf, 'groove_top_from_front', text="Measure From Front")
        # The bottom groove follows the top unless it is unlocked; the
        # shop's standard detail runs it in from the front instead.
        gsub.separator()
        gsub.prop(shelf, 'groove_bottom_separate',
                  text="Bottom Groove Separate")
        bsub = gsub.column(align=True)
        bsub.enabled = shelf.groove_bottom_separate
        bot_label = ("Bottom Distance From Front"
                     if shelf.groove_bottom_from_front
                     else "Bottom Distance From Rear")
        bsub.prop(shelf, 'groove_bottom_distance', text=bot_label)
        bsub.prop(shelf, 'groove_bottom_from_front', text="Measure From Front")
        gsub.separator()
        gsub.prop(shelf, 'groove_width', text="Width")
        gsub.prop(shelf, 'groove_depth', text="Depth")
        # The bottom groove cuts at the same size unless given its own.
        gsub.separator()
        gsub.prop(shelf, 'groove_bottom_own_size',
                  text="Bottom Groove Own Size")
        ssub = gsub.column(align=True)
        ssub.enabled = shelf.groove_bottom_own_size
        ssub.prop(shelf, 'groove_bottom_width', text="Bottom Width")
        ssub.prop(shelf, 'groove_bottom_depth', text="Bottom Depth")


def draw_panel_layout(layout, root):
    """Layout controls for an applied / standalone panel: the openings
    automation toggle, the column + row overrides with auto-calculated
    sizes (checkbox unlocks a typed override), the mid rail / mid stile
    widths and the X-frame switch. Shared by the cabinet prompts dialog
    (panel roots) and the Panel Layout popup reached from a panel
    part's right-click menu."""
    cab_props = root.face_frame_cabinet

    # What the panel looks like now, so the counts below read as the
    # openings on this end rather than as abstract numbers.
    across, _high = _draw_panel_openings_preview(layout, root)

    layout.prop(cab_props, 'panel_split_auto',
                text="Lay Out by Columns & Rows")
    col = layout.column()
    col.enabled = cab_props.panel_split_auto
    col.prop(cab_props, 'panel_vertical_bays',
             text="Openings Across (0 = Auto)")
    asked = cab_props.panel_vertical_bays
    if cab_props.panel_split_auto and across and asked > across:
        # Stacked rows split each row's opening in place, which takes
        # one centered stile - so at most 2 across.
        col.label(text="Only %d across fit when the panel has rows"
                  % across, icon='ERROR')
    if not panel_beside_base.sets_rows(cab_props):
        col.prop(cab_props, 'panel_horizontal_rows',
                 text="Openings High (0 = Match Cabinet)")

    rows = cab_props.panel_horizontal_rows
    if rows > 1:
        col.prop(cab_props, 'panel_row_rail_width',
                 text="Default Mid Rail Width")
    srow = col.row(align=True)
    srow.prop(cab_props, 'panel_mid_stile_override', text="")
    sub = srow.row(align=True)
    sub.enabled = cab_props.panel_mid_stile_override
    sub.prop(cab_props, 'panel_mid_stile_width', text="Mid Stile Width")

    def _override_row(box, entry, flag_prop, value_prop, label):
        row = box.row(align=True)
        row.prop(entry, flag_prop, text="")
        sub = row.row(align=True)
        sub.enabled = getattr(entry, flag_prop)
        sub.prop(entry, value_prop, text=label)

    # Rows read TOP DOWN like the drawings, with each mid rail listed
    # between the two rows it separates (storage is bottom-up; entry
    # i's rail sits above row i, so display row k's following rail is
    # storage entry j-1's).
    entries = cab_props.panel_row_heights
    n = len(entries)
    if rows > 1 and n:
        box = col.box()
        box.label(text="Rows (top down, check to set)")
        for k in range(n):
            j = n - 1 - k     # storage index (0 = bottom row)
            _override_row(box, entries[j], 'override', 'height',
                          "Row %d Height" % (k + 1))
            if j >= 1:
                _override_row(box, entries[j - 1], 'rail_override',
                              'rail_width', "Mid Rail %d" % (k + 1))
    if len(cab_props.panel_col_widths) > 1:
        box = col.box()
        box.label(text="Column Widths (left to right, check to set)")
        for i, entry in enumerate(cab_props.panel_col_widths):
            _override_row(box, entry, 'override', 'width',
                          "Column %d" % (i + 1))

    if not cab_props.panel_split_auto:
        info = layout.column(align=True)
        info.label(text="Openings are pinned to your manual edits.",
                   icon='INFO')
        info.label(text="Check Lay Out by Columns & Rows to set them here.",
                   icon='BLANK1')
    layout.prop(cab_props, 'panel_x_frame')
    if panel_beside_base.shown(cab_props):
        layout.prop(cab_props, 'panel_beside_base')
    if panel_beside_base.rail_shown(cab_props):
        layout.prop(cab_props, 'panel_beside_base_rail',
                    text="Rail at Base (0 = Auto)")


def _panel_opening_grid(root):
    """(across, high) of the openings the panel has now, read off the
    built opening cages in the panel's own space; (0, 0) when none."""
    tag = types_face_frame.TAG_OPENING_CAGE
    inv = root.matrix_world.inverted()
    xs, zs = set(), set()
    for child in root.children_recursive:
        if not child.get(tag):
            continue
        # A split opening holds its pieces; only the pieces show.
        if any(c.get(tag) for c in child.children_recursive):
            continue
        p = inv @ child.matrix_world.translation
        xs.add(round(p.x, 3))
        zs.add(round(p.z, 3))
    return len(xs), len(zs)


def _draw_panel_openings_preview(layout, root):
    """A small grid of the panel's openings as they are built now: one
    square per opening, laid out across and up the panel face. Returns
    the (across, high) it showed."""
    across, high = _panel_opening_grid(root)
    box = layout.box()
    if not across or not high:
        box.label(text="No openings on this panel yet", icon='INFO')
        return across, high
    total = across * high
    box.label(text="Openings on this panel: %d (%d across x %d high)"
              % (total, across, high))
    grid = box.column(align=True)
    for _r in range(min(high, 8)):
        row = grid.row(align=True)
        row.alignment = 'CENTER'
        for _c in range(min(across, 8)):
            row.label(text="", icon='MESH_PLANE')
    return across, high


def _is_end_shelves(obj):
    """True when obj (or its cabinet root) is an end shelves product."""
    root = types_face_frame.find_cabinet_root(obj)
    return root is not None and bool(root.get('IS_END_SHELVES'))


def draw_end_shelves_condition(layout, unit):
    """The settings of end shelves chosen as a cabinet's finished end.
    Their height, depth and open side follow the cabinet."""
    es = unit.end_shelves
    col = layout.column(align=True)
    col.prop(es, 'shelf_width')
    if end_shelf_ends.too_wide(unit):
        note = col.column(align=True)
        note.alert = True
        for i, line in enumerate(
                textwrap.wrap(end_shelf_ends.WIDTH_NOTE, 44)):
            note.label(text=line, icon='ERROR' if i == 0 else 'BLANK1')
    other = end_shelf_ends.runs_into(unit)
    if other is not None:
        col.label(text=f"The shelves run into {other.name}", icon='ERROR')
    col.prop(es, 'shelf_quantity')
    col.prop(es, 'corner_radius')
    col.prop(es, 'edge_profile')
    col = layout.column(align=True)
    if es.kind in ('WALL', 'TALL'):
        col.prop(es, 'shelf_setback')
        col.prop(es, 'include_top_rail')
        row = col.row()
        row.enabled = es.include_top_rail
        row.prop(es, 'top_rail_height')
    col.prop(es, 'include_back')
    if es.kind in ('BASE', 'TALL'):
        row = col.row()
        row.enabled = es.corner_radius > 0.0
        row.prop(es, 'square_kick')


def draw_end_shelves(layout, root):
    """End shelves prompts: size, which side opens and rounds, the
    corner radius, shelf count, and the back / peninsula options."""
    cab = root.face_frame_cabinet
    es = root.end_shelves
    col = layout.column(align=True)
    col.prop(cab, 'width')
    col.prop(cab, 'depth')
    col.prop(cab, 'height')
    if es.kind in ('BASE', 'TALL'):
        col.prop(cab, 'toe_kick_height')
        col.prop(cab, 'toe_kick_setback')
    col = layout.column(align=True)
    col.prop(es, 'rounded_side')
    col.prop(es, 'corner_radius')
    col.prop(es, 'edge_profile')
    col.prop(es, 'shelf_quantity')
    col = layout.column(align=True)
    if es.kind == 'BASE':
        col.prop(es, 'peninsula')
    row = col.row()
    row.enabled = not (es.kind == 'BASE' and es.peninsula)
    row.prop(es, 'include_back')
    if es.kind in ('WALL', 'TALL'):
        col.prop(es, 'shelf_setback')
        col.prop(es, 'include_top_rail')
        row = col.row()
        row.enabled = es.include_top_rail
        row.prop(es, 'top_rail_height')
    if es.kind in ('BASE', 'TALL'):
        # With no radius the kick is square either way.
        row = col.row()
        row.enabled = es.corner_radius > 0.0
        row.prop(es, 'square_kick')


def _is_mantle(obj):
    """True when obj (or its cabinet root) is a mantle product."""
    root = types_face_frame.find_cabinet_root(obj)
    return root is not None and bool(root.get('IS_MANTLE_PRODUCT'))


def draw_mantle_product(layout, root):
    """Mantle prompts: style, dimensions, and finished ends. Shown in the
    sidebar (HB_FACE_FRAME_PT_mantle) and the right-click popup. Height
    (Dim Z) is the overall assembly height including the under-crown;
    picking a style re-seeds it to that style's standard build."""
    cab = root.face_frame_cabinet
    mantle = root.mantle_product

    layout.prop(mantle, 'mantle_style', text="Style")
    if mantle.mantle_style != 'CONTEMPORARY':
        layout.prop(mantle, 'crown_profile', text="Crown")

    col = layout.column(align=True)
    col.prop(cab, 'width', text="Width")
    col.prop(cab, 'depth', text="Depth")
    col.prop(cab, 'height', text="Height")

    box = layout.box()
    box.label(text="Finished Ends")
    row = box.row(align=True)
    row.prop(mantle, 'finish_left', text="Left", toggle=True)
    row.prop(mantle, 'finish_right', text="Right", toggle=True)

    box = layout.box()
    box.prop(mantle, 'include_surround', text="Legs & Header")
    if mantle.include_surround:
        box.prop(mantle, 'surround_build', text="Build")
        col = box.column(align=True)
        col.prop(mantle, 'leg_width', text="Leg Width")
        col.prop(mantle, 'leg_depth', text="Leg Depth")
        col.prop(mantle, 'header_height', text="Header Height")
        col.prop(mantle, 'header_depth', text="Header Depth")
        box.prop(mantle, 'include_base_moulding', text="Base Moulding")
        if mantle.include_base_moulding:
            box.prop(mantle, 'base_profile', text="")

    if mantle.mantle_style != 'CONTEMPORARY':
        layout.prop(mantle, 'top_overhang', text="Top Overhang")
    layout.prop(mantle, 'material_thickness', text="Material Thickness")


def draw_column_beam_product(layout, root):
    """Column / beam prompts: the run and section, which sides are
    built, framed sides, the false ceiling, and the order options that
    do not change the geometry."""
    from . import types_column_beam

    cab = root.face_frame_cabinet
    cb = root.column_beam_product
    column = cb.orientation == 'COLUMN'

    layout.prop(cb, 'orientation', expand=True)

    col = layout.column(align=True)
    if column:
        col.prop(cab, 'height', text="Length")
        col.prop(cab, 'width', text="Width")
        col.prop(cab, 'depth', text="Depth")
    else:
        col.prop(cab, 'width', text="Length")
        col.prop(cab, 'depth', text="Depth")
        col.prop(cab, 'height', text="Height")
    col.prop(cb, 'material_thickness', text="Material Thickness")

    faces = types_column_beam.faces_for(cb.orientation)

    box = layout.box()
    built = sum(1 for side, _framed, _label in faces if getattr(cb, side))
    box.label(text="Sides Built: %d" % built)
    row = box.row(align=True)
    for side, _framed, label in faces:
        row.prop(cb, side, text=label, toggle=True)

    fbox = layout.box()
    fbox.label(text="Framed Sides")
    frow = fbox.row(align=True)
    for side, framed, label in faces:
        sub = frow.row(align=True)
        sub.enabled = getattr(cb, side)
        sub.prop(cb, framed, text=label, toggle=True)
    any_framed = any(getattr(cb, framed) and getattr(cb, side)
                     for side, framed, _label in faces)
    fsub = fbox.column(align=True)
    fsub.enabled = any_framed
    fsub.prop(cb, 'panel_count', text="Panels")
    fsub.prop(cb, 'frame_stile_width', text="Stile Width")
    fsub.prop(cb, 'frame_rail_width', text="Rail Width")
    fsub.prop(cb, 'frame_member_thickness', text="Frame Thickness")

    if not column:
        cbox = layout.box()
        cbox.prop(cb, 'include_false_ceiling', text="False Ceiling")
        csub = cbox.column(align=True)
        csub.enabled = cb.include_false_ceiling
        csub.prop(cb, 'false_ceiling_recess', text="Recess Depth")
        csub.prop(cb, 'false_ceiling_thickness', text="Thickness")

    obox = layout.box()
    obox.label(text="Options (noted on the order, not drawn)")
    ocol = obox.column(align=True)
    ocol.prop(cb, 'butt_seam_sides', text="Butt Seam Sides")
    ocol.prop(cb, 'random_staggered_sides', text="Staggered Seam Sides")
    orow = obox.row(align=True)
    orow.prop(cb, 'angled_end_start', text="Angled Start", toggle=True)
    orow.prop(cb, 'angled_end_end', text="Angled End", toggle=True)


def draw_valance_product(layout, root):
    """Valance prompts: dimensions, finished ends, and the cover board.
    Shown in the right-click popup. Height (Dim Z) is the valance
    board's vertical drop."""
    cab = root.face_frame_cabinet
    val = root.valance_product

    col = layout.column(align=True)
    col.prop(cab, 'width', text="Width")
    col.prop(cab, 'depth', text="Depth")
    col.prop(cab, 'height', text="Height")
    col.prop(val, 'height_off_floor', text="Height Off Floor")

    box = layout.box()
    box.label(text="Finished Ends")
    row = box.row(align=True)
    row.prop(val, 'finish_left', text="Left", toggle=True)
    row.prop(val, 'finish_right', text="Right", toggle=True)

    layout.prop(val, 'frame_thickness', text="Frame Thickness")

    cbox = layout.box()
    cbox.prop(val, 'include_cover', text="Include Cover")
    csub = cbox.column(align=True)
    csub.enabled = val.include_cover
    csub.prop(val, 'cover_thickness', text="Cover Thickness")
    csub.prop(val, 'flush_bottom', text="Flush Bottom")
    srow = csub.row()
    srow.enabled = not val.flush_bottom
    srow.prop(val, 'top_scribe', text="Top Scribe")


def draw_loose_back(layout, root):
    """Loose back prompts: its size and where it stands behind the
    cabinets. Shown in the right-click "Loose Back Properties..." popup."""
    from . import loose_back
    cab = root.face_frame_cabinet
    col = layout.column(align=True)
    col.prop(cab, 'width', text="Width")
    col.prop(cab, 'height', text="Height")
    if loose_back.is_built_up(root):
        # The boards and the backer add up to it.
        row = col.row(align=True)
        row.enabled = False
        row.prop(cab, 'depth', text="Thickness")
    else:
        col.prop(cab, 'depth', text="Thickness")
    if loose_back.behind(root) is not None:
        layout.prop(root.loose_back, 'distance_behind',
                    text="Behind Cabinets")
    cond = loose_back.condition(root)
    layout.prop(root.loose_back, 'condition', text="Condition")
    if cond == 'BEADBOARD':
        layout.prop(cab, 'beadboard_pattern', text="Beadboard Pattern")
        layout.prop(cab, 'beadboard_material', text="Beadboard Material")
    elif cond == 'SHIPLAP':
        layout.prop(cab, 'shiplap_board_width', text="Shiplap Width")
        layout.prop(cab, 'shiplap_direction', text="Shiplap Direction")
    elif cond == 'V_GROOVE':
        layout.prop(cab, 'v_groove_spacing', text="V-Groove Spacing")
    if loose_back.is_built_up(root):
        layout.prop(root.loose_back, 'backer_thickness',
                    text="Backer Thickness")


def _is_leg_product(obj):
    """True when obj (or its cabinet root) is a leg product."""
    root = types_face_frame.find_cabinet_root(obj)
    return root is not None and bool(root.get('IS_LEG_PRODUCT'))


def draw_leg_product(layout, root):
    """Leg product prompts: dimensions + the leg_product options.

    Shown in the sidebar (HB_FACE_FRAME_PT_leg_product) and the
    right-click "Leg Properties..." popup. finish_type covers the old
    loose-stile / end-leg / intermediate-leg variants; only_stile drops
    everything but the stile; column removes the toe kick.
    """
    cab = root.face_frame_cabinet
    leg = root.leg_product

    col = layout.column(align=True)
    from . import support_leg
    kind = support_leg.kind(root)
    if kind == support_leg.CURVED:
        # One panel on its foot moulding, made in two thicknesses: none
        # of the post's options apply.
        layout.row().prop(leg, 'support_thickness', expand=True)
        col.prop(cab, 'height', text="Overall Height")
        col.prop(cab, 'depth', text="Top Depth")
        col.prop(leg, 'support_foot_depth', text="Foot Depth")
        layout.prop(leg, 'sent_loose')
        if not leg.sent_loose:
            # Joined to a support frame: its height is the leg's top edge.
            layout.prop(leg, 'support_frame_height')
        return
    if kind:
        col.prop(cab, 'width', text="Thickness")
        col.prop(cab, 'height', text="Height")
        col.prop(cab, 'depth', text="Depth")
        layout.prop(leg, 'sent_loose')
        return
    col.prop(cab, 'width', text="Width")
    col.prop(cab, 'height', text="Height")
    col.prop(cab, 'depth', text="Depth")

    box = layout.box()
    box.label(text="Leg Options")
    box.prop(leg, 'finish_type', text="Finish")
    row = box.row(align=True)
    row.prop(leg, 'only_stile', text="Only Stile", toggle=True)
    row.prop(leg, 'is_column', text="Stile to Floor", toggle=True)
    # is_appliance_leg / is_island_leg are not drawn: nothing reads
    # them, so the buttons promised a distinction the leg never made.
    # The properties stay for files that already carry them.

    # The older curve switch, only where it is already on. Width is the
    # panel thickness, so the standard-part options above are inert.
    if leg.curved:
        cbox = box.box()
        cbox.prop(leg, 'curved', text="Curved Support Leg", toggle=True)
        ccol = cbox.column(align=True)
        ccol.prop(leg, 'curved_foot_depth', text="Foot Depth")
        ccol.prop(leg, 'curved_top_band_height', text="Top Band Height")
        ccol.prop(leg, 'curved_sweep_height', text="Curve Height")
        cbox.label(text="Width = panel thickness (3/4\" or 1-1/2\")",
                   icon='INFO')
        cbox.operator('hb_face_frame.convert_curved_leg')

    gbox = box.box()
    gbox.prop(cab, 'gothic_stile_left', text="Gothic Stile", toggle=True)
    if cab.gothic_stile_left:
        gcol = gbox.column(align=True)
        gcol.prop(cab, 'gothic_stile_type', text="Type")
        gcol.prop(cab, 'gothic_ball_cuts', text="Ball Cuts")
        gcol.prop(cab, 'gothic_route_stop', text="Route Stop")
        gcol.prop(cab, 'gothic_center_cut_top', text="Center Cut From Top")

    # Material Thickness / Face Frame Thickness are intentionally not
    # exposed here - users never change them (recalc still reads the
    # propgroup defaults).
    col = layout.column(align=True)
    sub = col.column(align=True)
    sub.enabled = not leg.is_column
    sub.prop(leg, 'toe_kick_height', text="Toe Kick Height")
    sub.prop(leg, 'toe_kick_setback', text="Toe Kick Setback")

    # Rarely-touched sections collapse (closed by default) to keep the
    # dialog short. Toggle state lives on the leg_product propgroup.
    dbox = layout.box()
    dbox.prop(leg, 'show_panel_depth',
              icon='TRIA_DOWN' if leg.show_panel_depth else 'TRIA_RIGHT',
              emboss=False, text="Panel Depth Overrides")
    if leg.show_panel_depth:
        dcol = dbox.column(align=True)
        dcol.prop(leg, 'override_left_panel_depth', text="Left (0 = auto)")
        dcol.prop(leg, 'override_right_panel_depth', text="Right (0 = auto)")

    nbox = layout.box()
    nbox.prop(leg, 'show_back_nailers',
              icon='TRIA_DOWN' if leg.show_back_nailers else 'TRIA_RIGHT',
              emboss=False, text="Back & Nailers")
    if leg.show_back_nailers:
        nrow = nbox.row(align=True)
        nrow.prop(leg, 'include_back_left_nailer', text="Left Nailer", toggle=True)
        nrow.prop(leg, 'include_back_right_nailer', text="Right Nailer", toggle=True)
        nsub = nbox.column(align=True)
        nsub.enabled = leg.include_back_left_nailer or leg.include_back_right_nailer
        nsub.prop(leg, 'back_width', text="Back Width")
        nsub.prop(leg, 'back_thickness', text="Back Thickness")
        nsub.prop(leg, 'nailer_width', text="Nailer Height")
        nsub.prop(leg, 'nailer_thickness', text="Nailer Thickness")

    fbox = layout.box()
    fbox.prop(leg, 'show_finish_x',
              icon='TRIA_DOWN' if leg.show_finish_x else 'TRIA_RIGHT',
              emboss=False, text="Finish-X Bands")
    if leg.show_finish_x:
        # One band each side, each with its own depth. A band is only
        # built where that side's finished end IS the flush band (the
        # Finished Ends box below).
        fcol = fbox.column(align=True)
        fcol.prop(leg, 'flush_x_panel_width', text="Left Band Width")
        fcol.prop(leg, 'flush_x_panel_width_right', text="Right Band Width")

    # Applied finished-end panels on the leg's Left / Right sides.
    # Mirrors the cabinet Finished Ends control: choosing Paneled /
    # False FF / Working FF spawns an applied panel on that side, built
    # in LegProductFaceFrameCabinet.recalculate via
    # _reconcile_applied_panels.
    ebox = layout.box()
    ebox.label(text="Finished Ends")
    ecol = ebox.column(align=True)
    for side, slabel in (('left', 'Left'), ('right', 'Right')):
        erow = ecol.row(align=True)
        erow.label(text=slabel)
        erow.prop(cab, f'{side}_finished_end_condition', text="")
        if getattr(cab, f'{side}_finished_end_condition') not in (
                'UNFINISHED', 'FLUSH_X'):
            erow.prop(cab, f'{side}_side_finished_extend_back',
                      text="Extend Back")
        # An extended Finished / Paneled side can return, as on a
        # cabinet end: a return panel set in by the width, capped at the
        # rear by a stile that wide.
        if (getattr(cab, f'{side}_finished_end_condition')
                in types_face_frame.RETURN_SIDE_CONDITIONS
                and getattr(cab, f'{side}_side_finished_extend_back') > 0.0):
            rrow = ecol.row(align=True)
            rrow.label(text="")
            rrow.prop(cab, f'{side}_side_return_width', text="Return Width")
            if getattr(cab, f'{side}_side_return_width') > 0.0:
                trow = ecol.row(align=True)
                trow.label(text="")
                trow.prop(cab, f'{side}_side_return_panel_type', text="")
                trow.prop(cab, f'{side}_side_return_stile_type', text="")


def draw_face_frame_defaults(layout, cab_props):
    """Face frame stile / rail / mid-stile widths, scribe, stile-to-floor,
    and end stile types. Per-opening overlay overrides live on the opening
    and are edited there, so they are no longer shown here."""
    # Face Frame Sizes: top rail, the two end stiles on one row, bottom
    # rail, then every mid stile width on a single row.
    fbox = layout.box()
    fbox.label(text="Face Frame Sizes")
    fcol = fbox.column(align=False)
    _draw_locked_rail_row(fcol, cab_props, 'top_rail_width',
                          'unlock_top_rail', "Top Rail")
    fcol.prop(cab_props, 'paneled_top_rail')
    srow = fcol.row(align=True)
    _locked_field(srow, cab_props, 'left_stile_width',
                  'unlock_left_stile', "Left Stile")
    _locked_field(srow, cab_props, 'right_stile_width',
                  'unlock_right_stile', "Right Stile")
    _draw_locked_rail_row(fcol, cab_props, 'bottom_rail_width',
                          'unlock_bottom_rail', "Bottom Rail")
    if cab_props.cabinet_type == 'UPPER':
        fcol.prop(cab_props, 'exclude_light_rail')
        fcol.prop(cab_props, 'light_rail_note')
        fcol.prop(cab_props, 'include_internal_nailer')
        fcol.prop(cab_props, 'include_external_nailer')
    # Mid stiles -- the dividers between bays. One width field per mid
    # stile on one row; index i is the stile between bay i and bay i + 1.
    if len(cab_props.mid_stile_widths) > 0:
        mrow = fcol.row(align=True)
        for i, ms in enumerate(cab_props.mid_stile_widths):
            _locked_field(mrow, ms, 'width', 'unlock', "Mid %d" % (i + 1))

    # Scribe Options - not offered on products that are not scribed
    # (see types_face_frame.shows_scribe_options).
    if types_face_frame.shows_scribe_options(cab_props.id_data):
        scbox = layout.box()
        scbox.label(text="Scribe Options")
        sccol = scbox.column(align=True)
        sccol.prop(cab_props, 'left_scribe', text="Left Scribe")
        sccol.prop(cab_props, 'right_scribe', text="Right Scribe")
        sccol.prop(cab_props, 'top_scribe', text="Top Scribe")

    # Stile to Floor (base / tall / lap only) -- both toggles on one row.
    if cab_props.cabinet_type in ('BASE', 'TALL', 'LAP_DRAWER'):
        stfbox = layout.box()
        stfbox.label(text="Stile to Floor")
        stfrow = stfbox.row(align=True)
        stfrow.prop(cab_props, 'extend_left_stile_to_floor', text="Left")
        stfrow.prop(cab_props, 'extend_right_stile_to_floor', text="Right")

    # Stile Types (end stiles)
    ebox = layout.box()
    ebox.label(text="Stile Types")
    draw_blind_corners(ebox, cab_props)


def _locked_field(parent, bp, attr, unlock_attr, text):
    """A single width field + lock toggle drawn into ``parent`` (a row or
    column). Shared building block: _draw_locked_rail_row uses it for a
    full-width row, and the Face Frame Sizes grid uses it to pack two
    locked fields (Left / Right stile, or several mid stiles) onto one
    row. Locked = field disabled, value follows its computed default;
    unlocked = editable override that persists across style propagation."""
    unlocked = getattr(bp, unlock_attr)
    cell = parent.row(align=True)
    field = cell.row(align=True)
    field.enabled = unlocked
    field.prop(bp, attr, text=text)
    cell.prop(bp, unlock_attr, text="",
              icon='UNLOCKED' if unlocked else 'LOCKED')


def _draw_locked_rail_row(layout, bp, attr, unlock_attr, text):
    """Full-width width field + lock toggle on its own row. Generic over
    any object carrying ``attr`` + ``unlock_attr`` (bay or cabinet props).
    See _locked_field for the shared building block."""
    _locked_field(layout, bp, attr, unlock_attr, text)


def _draw_interior_texture_settings(col, part_obj, texture):
    """Shiplap width / direction, v-groove spacing or beadboard material
    for a textured finished interior. They are the cabinet's own
    settings, shared with any matching finished end on it."""
    if texture not in ('SHIPLAP', 'V_GROOVE', 'BEADBOARD'):
        return
    root = types_face_frame.find_cabinet_root(part_obj)
    if root is None:
        return
    cab = root.face_frame_cabinet
    if texture == 'BEADBOARD':
        col.prop(cab, 'beadboard_material', text="Beadboard Material (Cabinet)")
        return
    if texture == 'V_GROOVE':
        col.prop(cab, 'v_groove_spacing', text="V-Groove Spacing (Cabinet)")
        return
    col.prop(cab, 'shiplap_board_width', text="Shiplap Width (Cabinet)")
    col.prop(cab, 'shiplap_direction', text="Shiplap Direction (Cabinet)")


def draw_bay_finish_options(layout, bay_obj):
    """The finish controls for one bay: whether the exterior finish reads
    inside it, in which material, and whether it lines the cavity or sits
    as a flush band around the FF opening.

    Shared by the two bay property draws and the right-click Finish Bay
    dialog, so all three offer the same list.
    """
    bp = bay_obj.face_frame_bay
    col = layout.column(align=True)
    col.prop(bp, 'finish_bay', text="Finish")
    if bp.finish_bay:
        col.prop(bp, 'finish_bay_material', text="Finish Color")
        col.prop(bp, 'finish_bay_texture', text="Texture")
        if bp.finish_bay_texture not in ('NONE', ''):
            col.prop(bp, 'finish_bay_texture_scope', text="Texture On")
        if bp.finish_bay_texture == 'BEADBOARD':
            col.prop(bp, 'finish_bay_beadboard_pattern', text="Beadboard")
        _draw_interior_texture_settings(col, bay_obj, bp.finish_bay_texture)
        col.prop(bp, 'finish_bay_flush', text="Finish Flush")
        if bp.finish_bay_flush:
            col.prop(bp, 'finish_bay_flush_depth', text="Flush Depth")
            col.prop(bp, 'finish_bay_flush_top', text="Flush Top")


def _has_neighbor_bay(bay_obj):
    root = types_face_frame.find_cabinet_root(bay_obj)
    return root is not None and sum(
        1 for c in root.children
        if c.get(types_face_frame.TAG_BAY_CAGE)) > 1


def draw_bay_properties(layout, bay_obj):
    """All editable properties of a single bay. Used by both the
    sidebar Selection sub-panel and the bay_prompts popup. Includes a
    structural-edits row up top (insert before / after, delete)."""
    bp = bay_obj.face_frame_bay
    layout.label(text=f"Bay {bp.bay_index + 1}", icon='MESH_CUBE')

    # Structural edit strip: insert next to / delete this bay. Operators
    # take the bay index explicitly so they don't depend on selection.
    edits = layout.row(align=True)
    op = edits.operator(
        'hb_face_frame.insert_bay', text="Insert Before", icon='TRIA_LEFT',
    )
    op.bay_index = bp.bay_index
    op.direction = 'BEFORE'
    op = edits.operator(
        'hb_face_frame.insert_bay', text="Insert After", icon='TRIA_RIGHT',
    )
    op.bay_index = bp.bay_index
    op.direction = 'AFTER'
    op = edits.operator(
        'hb_face_frame.delete_bay', text="Delete", icon='X',
    )
    op.bay_index = bp.bay_index
    layout.separator()

    col = layout.column(align=True)

    # Width with unlock toggle - field disabled when auto, unlocked when manual
    width_row = col.row(align=True)
    field = width_row.row(align=True)
    several = _has_neighbor_bay(bay_obj)
    field.enabled = (bp.unlock_width
                     or (several and bp.width_anchor != 'NONE'))
    field.prop(bp, 'width', text="Width")
    lock_icon = 'UNLOCKED' if bp.unlock_width else 'LOCKED'
    width_row.prop(bp, 'unlock_width', text="", icon=lock_icon)
    if several:
        anchor_row = col.row(align=True)
        anchor_row.label(text="Anchor")
        anchor_row.prop(bp, 'width_anchor', expand=True)

    # Height with unlock toggle - same pattern as width. Greyed out on
    # auto since the recalc owns the value (= cabinet height - toe kick).
    height_row = col.row(align=True)
    field = height_row.row(align=True)
    field.enabled = bp.unlock_height
    field.prop(bp, 'height', text="Height")
    lock_icon = 'UNLOCKED' if bp.unlock_height else 'LOCKED'
    height_row.prop(bp, 'unlock_height', text="", icon=lock_icon)

    depth_row = col.row(align=True)
    field = depth_row.row(align=True)
    field.enabled = bp.unlock_depth
    field.prop(bp, 'depth', text="Depth")
    lock_icon = 'UNLOCKED' if bp.unlock_depth else 'LOCKED'
    depth_row.prop(bp, 'unlock_depth', text="", icon=lock_icon)

    # Back type for this bay. Cabinet Default follows the cabinet's own
    # back; anything else is built on THIS bay's back plane, which is
    # what makes a run of bays at different depths read right from
    # behind. A working face frame also opens the bay from behind.
    col.prop(bp, 'back_condition', text="Back Type")
    col.separator()
    cab_type = bay_obj.parent.face_frame_cabinet.cabinet_type if bay_obj.parent else ''
    if cab_type in ('BASE', 'TALL', 'LAP_DRAWER'):
        kick_row = col.row(align=True)
        field = kick_row.row(align=True)
        field.enabled = bp.unlock_kick_height
        field.prop(bp, 'kick_height', text="Kick Height")
        lock_icon = 'UNLOCKED' if bp.unlock_kick_height else 'LOCKED'
        kick_row.prop(bp, 'unlock_kick_height', text="", icon=lock_icon)
    if cab_type == 'UPPER':
        col.prop(bp, 'top_offset', text="Top Offset")
        # Per-bay appliance garage: this bay drops to the countertop
        # with a garage opening; the rest of the cabinet stays put.
        col.prop(bp, 'appliance_garage', text="Appliance Garage")
        if bp.appliance_garage:
            _draw_bay_garage_options(col, bay_obj)
    if cab_type in ('BASE', 'LAP_DRAWER'):
        col.prop(bp, 'front_drop', text="Front Drop")
        if bp.front_drop > 0.0:
            col.prop(bp, 'front_drop_include_fillers', text="Drop Fillers")
            if bp.front_drop_include_fillers:
                col.prop(bp, 'front_drop_set_appliance_width',
                         text="Set Appliance Width")
                if bp.front_drop_set_appliance_width:
                    col.prop(bp, 'front_drop_appliance_width',
                             text="Appliance Width")
                else:
                    col.prop(bp, 'front_drop_left_filler', text="Left Filler")
                    col.prop(bp, 'front_drop_right_filler', text="Right Filler")
    col.separator()
    _draw_locked_rail_row(col, bp, 'top_rail_width',
                          'unlock_top_rail', "Top Rail Width")
    _draw_locked_rail_row(col, bp, 'bottom_rail_width',
                          'unlock_bottom_rail', "Bottom Rail Width")
    col.separator()
    col.prop(bp, 'remove_bottom', text="Remove Bottom")
    col.prop(bp, 'remove_carcass', text="Remove Carcass")
    _draw_removable_floor_row(col, bay_obj, cab_type)
    if cab_type in ('BASE', 'TALL', 'LAP_DRAWER'):
        col.prop(bp, 'toe_kick_type', text="Toe Kick")
    if cab_type == 'BASE':
        col.prop(bp, 'bread_board', text="Bread Board")
    draw_bay_finish_options(col, bay_obj)
    if cab_type in ('BASE', 'UPPER'):
        col.prop(bp, 'bottom_rail_profile', text="Bottom Rail Profile")


def _draw_removable_floor_row(col, bay_obj, cab_type):
    """Removable Floor toggle, on a base bay that holds a sink."""
    if cab_type != 'BASE' or bay_obj.get('APPLIANCE_BAY') != 'SINK':
        return
    bp = bay_obj.face_frame_bay
    row = col.row()
    row.enabled = not (bp.remove_bottom or bp.remove_carcass)
    row.prop(bp, 'sink_removable_floor', text="Removable Floor")


def _root_opening_size(opening_obj):
    """FF opening height for a bay's ROOT opening (a full-height opening
    that fills its bay), or None if it can't be resolved or the opening
    is a split child.

    A root opening's `size` prop is ignored by the redistributor (it
    fills the bay), so the stored value is meaningless. This returns the
    real opening height the solver builds - cage height minus the top /
    bottom reveals - so the UI can show the correct size read-only."""
    bay = opening_obj.parent
    if bay is None or not bay.get(types_face_frame.TAG_BAY_CAGE):
        return None  # split child (or detached) - its own size is real
    root = types_face_frame.find_cabinet_root(opening_obj)
    bi = bay.get('hb_bay_index')
    if root is None or bi is None:
        return None
    from . import solver_face_frame
    layout = solver_face_frame.FaceFrameLayout(root)
    for lf in solver_face_frame.bay_openings(layout, bi).get('leaves', []):
        if lf['obj_name'] == opening_obj.name:
            return lf['cage_dim_z'] - lf['reveal_top'] - lf['reveal_bottom']
    return None


def draw_opening_finish_options(layout, opening_obj):
    """The finish controls for one opening: whether the exterior finish
    reads inside it, in which material, and whether it lines the cavity
    or sits as a flush band around the FF opening.

    Shared by the sidebar's Finish Options box and the right-click
    Finish Opening dialog, so the two always offer the same list.
    """
    op = opening_obj.face_frame_opening
    col = layout.column(align=True)
    col.prop(op, 'finish_opening', text="Finish Opening")
    if op.finish_opening:
        col.prop(op, 'finish_opening_material', text="Finish Color")
        col.prop(op, 'finish_opening_texture', text="Texture")
        if op.finish_opening_texture not in ('NONE', ''):
            col.prop(op, 'finish_opening_texture_scope', text="Texture On")
        if op.finish_opening_texture == 'BEADBOARD':
            col.prop(op, 'finish_opening_beadboard_pattern', text="Beadboard")
        _draw_interior_texture_settings(col, opening_obj,
                                        op.finish_opening_texture)
        col.prop(op, 'finish_opening_flush', text="Finish Flush")
        if op.finish_opening_flush:
            col.prop(op, 'finish_opening_flush_depth', text="Flush Depth")
            col.prop(op, 'finish_opening_flush_top', text="Flush Top")


def _draw_fit_result(col, opening_obj, axis):
    """One line under a Fit Opening size saying what it does: cuts the
    stiles / rails, adds fillers, or nothing (already that size). Reads
    the frame opening size the last recalc stored on the cage."""
    frame = opening_obj.get('HB_FRAME_OPENING')
    if not frame or len(frame) != 2:
        return
    op = opening_obj.face_frame_opening
    if axis == 'WIDTH':
        diff = op.fit_width - frame[0]
        more = "Cuts the stiles"
    else:
        diff = op.fit_height - frame[1]
        more = "Cuts the rails"
    if abs(diff) < 1e-4:
        text = "Matches the frame opening"
    else:
        amt = units.unit_to_string(bpy.context.scene.unit_settings, abs(diff))
        text = (more if diff > 0 else "Adds fillers") + " (" + amt + ")"
    col.label(text=text, icon='INFO')


def draw_opening_properties(layout, opening_obj):
    """All editable properties of a single opening: front type, hinge
    side, and the four per-side overlays. Each overlay row has an
    unlock toggle (off = use cabinet default, on = use this opening's
    own value) and an overlay field that's only enabled when unlocked.
    """
    op = opening_obj.face_frame_opening
    layout.label(text=f"Opening {op.opening_index + 1}", icon='MESH_PLANE')

    # Size + unlock - meaningful only when the opening is a child of a
    # split node (the redistributor uses it). A bay's ROOT opening fills
    # the bay, so its size is bay-driven and not adjustable here; show the
    # real opening height read-only instead of the stale, ignored prop.
    root_size = _root_opening_size(opening_obj)
    if root_size is not None:
        size_row = layout.row(align=True)
        size_row.enabled = False
        size_row.label(
            text="Size:  " + units.unit_to_string(
                bpy.context.scene.unit_settings, root_size))
    else:
        size_row = layout.row(align=True)
        field = size_row.row(align=True)
        field.enabled = op.unlock_size
        field.prop(op, 'size', text="Size")
        lock_icon = 'UNLOCKED' if op.unlock_size else 'LOCKED'
        size_row.prop(op, 'unlock_size', text="", icon=lock_icon)

    # Front: collapsible -- front type plus its conditional extras.
    fbox = layout.box()
    fbox.prop(op, 'show_front', text="Front Type",
              icon='TRIA_DOWN' if op.show_front else 'TRIA_RIGHT', emboss=False)
    if op.show_front:
        fcol = fbox.column(align=True)
        fcol.prop(op, 'front_type', text="Front Type")
        if op.front_type in ('DOOR', 'PULLOUT'):
            fcol.prop(op, 'hinge_side', text="Hinge Side")
        # Door mechanism (doors only): standard swing vs the retracting
        # options. Retracting stamps cost interior clearance (solver)
        # and print labels on 2D output.
        if op.front_type == 'DOOR':
            fcol.prop(op, 'door_mechanism', text="Mechanism")
            if op.door_mechanism in ('LIFT_UP_DELUXE', 'LIFT_UP_BIFOLD'):
                fcol.prop(op, 'lift_up_servo', text="Servo Drive")
            if op.door_mechanism == 'RETRACTING_BIFOLD':
                fcol.prop(op, 'bifold_fold_side', text="Folds To")
            if op.door_mechanism in ('RETRACTING_BIFOLD', 'BIFOLD_LEFT',
                                     'BIFOLD_RIGHT'):
                fcol.prop(op, 'bifold_pull', text="Pull")
            if op.door_mechanism in ('RETRACTING', 'RETRACTING_BIFOLD'):
                fcol.prop(op, 'retracting_interior', text="Interior")
                if op.retracting_interior == 'PARTITIONS':
                    fcol.prop(op, 'retracting_partitions', text="Partitions")
                else:
                    fcol.prop(op, 'retracting_box_setback', text="Setback")
                if op.retracting_interior == 'COMPONENT_SHELF':
                    fcol.prop(op, 'component_shelf_clearance',
                              text="Clearance Above")

        from .selected_card import _custom_hinges, _hinges_placed
        if _hinges_placed(op):
            fcol.prop(op, 'hinge_layout', text="Hinge Positions")
        if _custom_hinges(op):
            fcol.prop(op, 'hinge_count')
            fcol.prop(op, 'hinge_from_top')
            fcol.prop(op, 'hinge_from_bottom')
            for i in range(1, op.hinge_count - 1):
                fcol.prop(op, 'hinge_middle_%d' % i,
                          text="Middle %d (from Bottom)" % i)

        # Chase fit (drawer / pullout only): how this opening's drawer
        # box responds to the cabinet's pipe chase. Hidden unless the
        # cabinet actually carries a chase.
        if op.front_type in ('DRAWER_FRONT', 'PULLOUT'):
            chase_root = types_face_frame.find_cabinet_root(opening_obj)
            if (chase_root is not None and getattr(
                    chase_root.face_frame_cabinet, 'chase_enabled', False)):
                fcol.prop(op, 'chase_fit', text="Chase Fit")

        # Sink apron (door openings only): a fixed face-frame panel across
        # the top of the opening for an apron / farmhouse sink. Doors stay
        # full height; the apron sits behind them.
        if op.front_type == 'DOOR':
            fcol.prop(op, 'add_apron', text="Add Apron")
            if op.add_apron:
                fcol.prop(op, 'apron_height', text="Apron Height")

        # A drawer holding a unit that is reached through its face.
        from . import misc_accessory_models
        if misc_accessory_models.slot_face_item(op) is not None:
            fcol.prop(op, 'drawer_slot_face', text="Drawer Face")

        # Drawer-look (single-leaf swing doors and drawer fronts): render
        # the front as a stack of applied drawer fronts that still opens
        # as one door / one drawer.
        single_door = (op.front_type == 'DOOR'
                       and op.hinge_side in ('LEFT', 'RIGHT'))
        if single_door or op.front_type == 'DRAWER_FRONT':
            fcol.prop(op, 'drawer_look_divisions', text="Drawer-Look")
            if single_door and op.drawer_look_divisions == 'NONE':
                fcol.prop(op, 'door_look_divisions', text="Door-Look")
        # A pair can only stack (each door built from doors battened
        # together top to bottom).
        if (op.front_type == 'DOOR' and op.hinge_side == 'DOUBLE'):
            fcol.prop(op, 'door_look_divisions', text="Door-Look")
        if (op.front_type == 'DOOR'
                and op.hinge_side in ('LEFT', 'RIGHT', 'DOUBLE')
                and op.door_look_divisions != 'NONE'
                and op.drawer_look_divisions == 'NONE'):
            if op.hinge_side != 'DOUBLE':
                fcol.prop(op, 'door_look_direction', text="Layout")
            if (op.hinge_side == 'DOUBLE'
                    or op.door_look_direction == 'STACKED'):
                fcol.prop(op, 'door_look_top_height', text="Top Door Height")
        # Row heights for a drawer-look stack (door or drawer front).
        if op.drawer_look_divisions != 'NONE':
            heights_box = fcol.box()
            heights_box.label(text="Drawer Opening Heights (top to bottom)")
            for idx in range(len(op.drawer_look_openings) - 1, -1, -1):
                item = op.drawer_look_openings[idx]
                hrow = heights_box.row(align=True)
                field = hrow.row(align=True)
                field.enabled = item.unlock_size
                field.prop(item, 'size', text="Opening " + str(idx + 1))
                hrow.prop(item, 'unlock_size', text="",
                          icon='UNLOCKED' if item.unlock_size else 'LOCKED')
                if idx > 0:
                    # The faux rail between this front and the next
                    # one down.
                    below = op.drawer_look_openings[idx - 1]
                    heights_box.prop(below, 'no_rail_above',
                                     text="Remove Rail")

        # Side-by-side drawer look: one drawer front built from several
        # faces with integral stiles between them.
        if (op.front_type == 'DRAWER_FRONT'
                and op.drawer_look_divisions == 'NONE'
                and types_face_frame.drawer_split_look_allowed(opening_obj)):
            fcol.prop(op, 'drawer_split_look', text="Side-by-Side Look")
            if op.drawer_split_look != 'NONE':
                faces_box = fcol.box()
                faces_box.label(text="Drawer Face Widths (left to right)")
                for idx, item in enumerate(op.drawer_split_faces):
                    frow = faces_box.row(align=True)
                    field = frow.row(align=True)
                    field.enabled = item.unlock_size
                    field.prop(item, 'size', text="Face " + str(idx + 1))
                    frow.prop(item, 'unlock_size', text="",
                              icon='UNLOCKED' if item.unlock_size else 'LOCKED')
                faces_box.prop(op, 'drawer_split_stile_width',
                               text="Integral Stile")
                faces_box.prop(op, 'drawer_split_groove_width',
                               text="Groove Width")
                faces_box.prop(op, 'drawer_split_groove_depth',
                               text="Groove Depth")
                faces_box.prop(op, 'drawer_split_pulls', text="Pulls")

        # Tilt-out flag (false fronts only): label-only -- the 2D elevation
        # prints TILT-OUT instead of FALSE. No geometry change.
        # Pull: a false front is bare by default; turn it on where the
        # dead front sits in a bank of drawers and has to match them.
        if op.front_type == 'FALSE_FRONT':
            fcol.prop(op, 'is_tilt_out', text="Tilt-Out")
            fcol.prop(op, 'false_front_pull', text="Add Pull")

        if op.front_type == 'TAMBOUR':
            for prop in ('slat_width', 'slat_thickness', 'rail_height',
                         'rail_thickness', 'track_setback', 'track_width',
                         'track_depth'):
                fcol.prop(op, 'tambour_' + prop)

        # Inset panel texture (plain / beadboard / shiplap).
        if op.front_type == 'INSET_PANEL':
            fcol.prop(op, 'inset_panel_type', text="Panel Type")
            if op.inset_panel_type == 'PANEL':
                fcol.prop(op, 'inset_panel_style', text="Panel Style")
            root = types_face_frame.find_cabinet_root(opening_obj)
            if op.inset_panel_type == 'BEADBOARD' and root is not None:
                cab = root.face_frame_cabinet
                fcol.prop(cab, 'beadboard_pattern', text="Pattern (Cabinet)")
                fcol.prop(cab, 'beadboard_material', text="Material (Cabinet)")

        # Appliance: filler stiles fitting an appliance. Two input modes
        # toggled by Set Appliance Width (see Face_Frame_Opening_Props).
        if op.front_type == 'APPLIANCE':
            fcol.prop(op, 'appliance_kind', text="Appliance")
            fcol.prop(op, 'appliance_fit', text="Fit With")
            if op.appliance_fit == 'NOTCH':
                # Same two input modes as the fillers; the left / right
                # amounts are the notch depths here.
                fcol.prop(op, 'set_appliance_width', text="Set Appliance Width")
                if op.set_appliance_width:
                    fcol.prop(op, 'appliance_width', text="Appliance Width")
                else:
                    frow = fcol.row(align=True)
                    frow.prop(op, 'left_filler_amount', text="Left Notch")
                    frow.prop(op, 'right_filler_amount', text="Right Notch")
            else:
                fcol.prop(op, 'include_fillers', text="Include Fillers")
            if op.appliance_fit != 'NOTCH' and op.include_fillers:
                fcol.prop(op, 'set_appliance_width', text="Set Appliance Width")
                if op.set_appliance_width:
                    fcol.prop(op, 'appliance_width', text="Appliance Width")
                else:
                    frow = fcol.row(align=True)
                    frow.prop(op, 'left_filler_amount', text="Left Filler")
                    frow.prop(op, 'right_filler_amount', text="Right Filler")
            # Cleats behind the face frame around the opening.
            fcol.prop(op, 'add_cleats', text="Add Cleats")
            if op.add_cleats:
                for side, label in (('left', "Left"), ('right', "Right"),
                                    ('top', "Top"), ('bottom', "Bottom")):
                    crow = fcol.row(align=True)
                    crow.prop(op, 'cleat_' + side, text=label + " Cleat")
                    sub = crow.row(align=True)
                    sub.active = getattr(op, 'cleat_' + side)
                    sub.prop(op, 'cleat_' + side + '_thickness',
                             text="Thickness")
                fcol.prop(op, 'cleat_setback', text="Cleat Setback")
                fcol.prop(op, 'cleat_depth', text="Cleat Depth")
        else:
            # Fit Opening: size the clear opening to a finished width --
            # stile cuts when wider, filler stiles when narrower (an
            # appliance opening has its own fillers / Notch Stiles).
            fcol.prop(op, 'fit_opening_width', text="Fit Opening Width")
            if op.fit_opening_width:
                fcol.prop(op, 'fit_width', text="Finished Width")
                fcol.prop(op, 'fit_width_from', text="Adjust From")
                _draw_fit_result(fcol, opening_obj, 'WIDTH')
        # Fit Opening, height: any opening, appliances included.
        fcol.prop(op, 'fit_opening_height', text="Fit Opening Height")
        if op.fit_opening_height:
            fcol.prop(op, 'fit_height', text="Finished Height")
            fcol.prop(op, 'fit_height_from', text="Adjust From")
            _draw_fit_result(fcol, opening_obj, 'HEIGHT')

    # Open: swing / motion amount, kept separate from the front-type
    # controls. INSET_PANEL has no motion; NONE has no front to animate.
    if op.front_type not in ('NONE', 'INSET_PANEL', 'APPLIANCE'):
        opbox = layout.box()
        opbox.prop(op, 'swing_percent', text="Open", slider=True)

    # Finish: collapsible.
    nbox = layout.box()
    nbox.prop(op, 'show_finish', text="Finish Options",
              icon='TRIA_DOWN' if op.show_finish else 'TRIA_RIGHT', emboss=False)
    if op.show_finish:
        draw_opening_finish_options(nbox, opening_obj)

    # Overlays: collapsible.
    obox = layout.box()
    obox.prop(op, 'show_overlays', text="Overlays",
              icon='TRIA_DOWN' if op.show_overlays else 'TRIA_RIGHT', emboss=False)
    if op.show_overlays:
        ocol = obox.column(align=True)
        from . import solver_face_frame
        ov_root = types_face_frame.find_cabinet_root(opening_obj)
        ov_cab = ov_root.face_frame_cabinet if ov_root is not None else None
        for side in ('top', 'bottom', 'left', 'right'):
            unlocked = getattr(op, f'unlock_{side}_overlay')
            row = ocol.row(align=True)
            field = row.row(align=True)
            field.enabled = unlocked
            if unlocked or ov_cab is None:
                field.prop(op, f'{side}_overlay', text=side.capitalize())
            else:
                # Locked: the solver uses the cabinet default, so show that
                # resolved value read-only instead of this opening's own
                # (ignored) stored overlay -- which would otherwise misread
                # as the 0.5" property default.
                eff = solver_face_frame.resolved_overlay(ov_cab, op, side)
                # Exact: inset reveals run in 1/32" (0.09375").
                field.label(text=side.capitalize() + ":  " + units.unit_to_string(
                    bpy.context.scene.unit_settings, eff, exact=True, places=5))
            lock_icon = 'UNLOCKED' if unlocked else 'LOCKED'
            row.prop(op, f'unlock_{side}_overlay', text="", icon=lock_icon)

    # Interior items have a dialog of their own now, so this one only
    # points at it - the two together were long enough that the
    # shelves scrolled off the bottom. Hidden for panel roots, which
    # have no carcass to hold anything; walk up to the root to read
    # the cabinet_type (opening -> bay -> root).
    root = types_face_frame.find_cabinet_root(opening_obj)
    if root is not None and root.face_frame_cabinet.cabinet_type == 'PANEL':
        return
    layout.separator()
    layout.operator("hb_face_frame.interior_options",
                    text="Interior Options...", icon='MESH_GRID')


def draw_opening_interior_options(layout, opening_obj):
    """Everything that lives inside one opening: its shelves, roll-outs,
    dividers and accessories.

    Split out of the properties dialog so the interior is edited on its
    own. Panel roots never reach here (no carcass to hold anything) -
    the caller and draw_opening_properties both gate on cabinet_type.
    """
    op = opening_obj.face_frame_opening
    layout.label(text=f"Opening {op.opening_index + 1}", icon='MESH_PLANE')

    # A drawer's inside has a richer editor of its own - box
    # construction, slides, and where each insert sits in the box - so
    # point at it instead of laying the same ground out twice.
    if op.front_type == 'DRAWER_FRONT':
        layout.operator("hb_face_frame.drawer_interior",
                        text="Drawer Interior...", icon='MESH_GRID')
        layout.separator()

    # When the opening has no tree the user can subdivide it directly,
    # add items to the flat collection, or both. Once a tree exists,
    # items live on leaves so the flat add buttons are suppressed; the
    # tree itself is rendered inline below so the modal popup remains
    # self-sufficient (no need to leave the popup to edit a region).
    has_tree = any(
        c.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE)
        or c.get(types_face_frame.TAG_INTERIOR_REGION)
        for c in opening_obj.children
    )
    if not has_tree:
        # Pass the opening's name as target_name so the Add / Remove
        # operators in the buttons below survive an active-object
        # change mid-popup (e.g., the shelf the user right-clicked
        # gets wiped on a kind-change recalc).
        _draw_interior_items_section(layout, op, target_name=opening_obj.name)
    else:
        _draw_interior_tree_inline(layout, opening_obj)


def draw_drawer_insert_settings(layout, item, show_hint=True):
    """Per-item settings for a drawer accessory that renders geometry.

    Shared by the Drawer Interior dialog and the interior item rows so
    an insert is edited the same way wherever it is reached. Accessories
    without a render hint draw nothing but a note (when asked for one) -
    they are quoted and scheduled, just not modeled.
    """
    kind = types_face_frame.render_hint_kind(item.accessory_render)
    if not kind:
        from . import accessory_models
        if accessory_models.has_rack_side(item.accessory_code):
            layout.prop(item, 'accessory_rack_side')
        if (show_hint
                and accessory_models.model_for(item.accessory_code) is None):
            layout.label(text="This accessory is listed, not modeled",
                         icon='INFO')
        return
    if kind == 'DIVIDER':
        layout.prop(item, 'divider_lengthwise')
        # One row per space between the dividers, sized like openings:
        # unlock a space to type its size, the locked ones share what
        # is left.
        n_spaces = min(item.accessory_qty + 1,
                       len(item.divider_space_unlock))
        side = "Left" if item.divider_lengthwise else "Front"
        col = layout.column(align=True)
        for i in range(n_spaces):
            label = f"Space {i + 1}"
            if i == 0:
                label += f" ({side})"
            unlocked = item.divider_space_unlock[i]
            size_row = col.row(align=True)
            field = size_row.row(align=True)
            field.enabled = unlocked
            field.prop(item, 'divider_space_sizes', index=i, text=label)
            size_row.prop(item, 'divider_space_unlock', index=i, text="",
                          icon='UNLOCKED' if unlocked else 'LOCKED')
        # Stop at the dividers running the other way, crossing only
        # some of their spaces (0 = run to the drawer side).
        row = layout.row(align=True)
        row.prop(item, 'divider_span_from', text="Cross From Space")
        row.prop(item, 'divider_span_to', text="to")
        return
    if kind in ('CUTLERY', 'TRAY', 'KNIFE_BLOCK'):
        layout.prop(item, 'insert_slots', text="Compartments (0 = Auto)")
    layout.prop(item, 'insert_half')
    col = layout.column(align=True)
    col.prop(item, 'insert_offset', text="From Left (0 = Auto)")
    col.prop(item, 'insert_from_front', text="From Front")
    col = layout.column(align=True)
    col.prop(item, 'insert_width', text="Width (0 = Auto)")
    col.prop(item, 'insert_depth', text="Depth (0 = Auto)")
    col.prop(item, 'insert_height', text="Height (0 = Auto)")


def _draw_interior_items_section(layout, target_props, target_name=""):
    """Add buttons + per-item rows for any object whose props expose an
    `interior_items` collection. Used by the opening panel (flat path),
    the leaf region panel, and the inline tree view in the opening
    popup. When `target_name` is non-empty it is stamped on every
    add/remove button so the operators address that object regardless
    of context.active_object - required when the panel renders inside
    a modal popup that locks the active object to the opening cage.
    """
    # Single Add button pops a menu of every option (subdivisions
    # and item kinds) so the panel stays compact regardless of how
    # many leaves are visible at once.
    add_op = layout.operator(
        "hb_face_frame.show_interior_add_menu",
        text="Add...", icon='ADD',
    )
    add_op.target_name = target_name

    if not target_props.interior_items:
        layout.label(text="(none)")
        return

    # One inline block per item. Each row carries its own remove
    # button keyed by index so the operator doesn't have to consult
    # interior_items_index.
    box = layout.box()
    for i, item in enumerate(target_props.interior_items):
        sub = box.column(align=True)
        # Rollouts above a drawer belong to the cabinet; its sizes come
        # from the Rollout Above Drawer dialog and would be rewritten
        # here on the next recalc.
        if item.get(types_face_frame.FaceFrameCabinet.ROLLOUT_ABOVE_MARK):
            sub.label(text="Rollouts Above Drawer", icon='TRIA_UP_BAR')
            sub.label(text="Right-click the drawer box or a rollout "
                           "to edit")
            continue
        header = sub.row(align=True)
        header.prop(item, 'kind', text="")
        rm = header.operator(
            "hb_face_frame.remove_interior_item",
            text="", icon='X',
        )
        rm.index = i
        rm.target_name = target_name

        if item.kind in {'ADJUSTABLE_SHELF', 'GLASS_SHELF',
                         'HALF_DEPTH_SHELF', 'QUARTER_DEPTH_SHELF'}:
            qty_row = sub.row(align=True)
            field = qty_row.row(align=True)
            # Greyed out when on auto - the recalc owns the value.
            field.enabled = item.unlock_shelf_qty
            field.prop(item, 'shelf_qty', text="Qty")
            lock_icon = 'UNLOCKED' if item.unlock_shelf_qty else 'LOCKED'
            qty_row.prop(item, 'unlock_shelf_qty', text="", icon=lock_icon)
            if item.kind not in {'HALF_DEPTH_SHELF',
                                 'QUARTER_DEPTH_SHELF'}:
                # Partial-depth shelves compute their own setback
                # from the cavity depth, so the field only shows
                # where it acts.
                sub.prop(item, 'shelf_setback', text="Setback")
            if item.kind == 'GLASS_SHELF':
                sub.prop(item, 'glass_thickness', text="Thickness")
            sub.prop(item, 'bottom_offset', text="From Bottom")
            sub.prop(item, 'shelf_support', text="Support")
            if item.kind in {'ADJUSTABLE_SHELF', 'HALF_DEPTH_SHELF',
                             'QUARTER_DEPTH_SHELF'}:
                sub.prop(item, 'shelf_nosing_style', text="Nosing")
                if item.shelf_nosing_style in shelf_nosing.EXTRA_HEIGHT_STYLES:
                    sub.prop(item, 'shelf_nosing_height', text="Nosing Height")
                if item.shelf_nosing_style in shelf_nosing.WIDTH_STYLES:
                    sub.prop(item, 'shelf_nosing_width', text="Nosing Width")
                # Jobs usually run one nosing throughout, so offer a
                # one-click push onto every shelf in the room.
                apply_nose = sub.operator(
                    "hb_face_frame.apply_shelf_nosing_to_room",
                    text="Apply to Room", icon='DUPLICATE',
                )
                apply_nose.index = i
                apply_nose.target_name = target_name
        elif item.kind == 'PULLOUT_SHELF':
            qty_row = sub.row(align=True)
            field = qty_row.row(align=True)
            field.enabled = item.unlock_qty
            field.prop(item, 'qty', text="Qty")
            lock_icon = 'UNLOCKED' if item.unlock_qty else 'LOCKED'
            qty_row.prop(item, 'unlock_qty', text="", icon=lock_icon)
            sub.prop(item, 'pullout_thickness', text="Thickness")
            sub.prop(item, 'distance_between', text="Gap Between")
            sub.prop(item, 'bottom_gap', text="Bottom Gap")
            sub.prop(item, 'item_setback', text="Front Setback")
            # Spacer width is fixed (ASSEMBLY_SPACER_WIDTH in the
            # solver), so no spacer_height row -- same as rollouts.
            sub.prop(item, 'hide_rollout_spacers',
                     text="Hide Spacer Ladders")
            lh = sub.row()
            lh.enabled = not item.hide_rollout_spacers
            lh.prop(item, 'rollout_spacer_height',
                    text="Ladder Height (0 = Full)")
        elif item.kind == 'ROLLOUT':
            # One row per box: each box picks its own standard height (or
            # Custom to type one). The box count is the number of rows.
            for j, rollout_box in enumerate(item.rollout_boxes):
                brow = sub.row(align=True)
                brow.label(text=f"Box {j + 1}")
                brow.prop(rollout_box, 'height_preset', text="")
                if rollout_box.height_preset == 'CUSTOM':
                    brow.prop(rollout_box, 'height', text="")
                rm_box = brow.operator(
                    "hb_face_frame.remove_rollout_box", text="", icon='X',
                )
                rm_box.item_index = i
                rm_box.box_index = j
                rm_box.target_name = target_name
            add_box = sub.operator(
                "hb_face_frame.add_rollout_box", text="Add Box", icon='ADD',
            )
            add_box.item_index = i
            add_box.target_name = target_name
            sub.prop(item, 'distance_between', text="Gap Between")
            sub.prop(item, 'bottom_gap', text="Bottom Gap")
            sub.prop(item, 'item_setback', text="Front Setback")
            # 0 = fit the cavity; a typed depth shortens the boxes at
            # the back (pipe / vent run behind the rollouts).
            sub.prop(item, 'rollout_depth', text="Depth (0 = Auto)")
            sub.prop(item, 'hide_rollout_spacers',
                     text="Hide Spacer Ladders")
            # The bottom box on floor-mounted slides, the rest on the
            # ladders (moot when the ladders are hidden altogether).
            fx = sub.row()
            fx.enabled = not item.hide_rollout_spacers
            fx.prop(item, 'rollout_bottom_fixed',
                    text="Bottom Box Fixed at Floor")
            lh = sub.row()
            lh.enabled = not item.hide_rollout_spacers
            lh.prop(item, 'rollout_spacer_height',
                    text="Ladder Height (0 = Full)")
            # On by default: the scoop is standard construction, so this
            # is here to turn it OFF for a square-front box.
            sub.prop(item, 'finger_scoop', text="Finger Scoop")
            # Spacer width is fixed (ASSEMBLY_SPACER_WIDTH in the
            # solver), so no spacer_height row -- same as pullouts.
        elif item.kind == 'TRAY_DIVIDERS':
            sub.prop(item, 'tray_qty', text="Qty")
            from . import interior_page
            sub.prop(item, 'tray_remove_shelf',
                     text="Remove " + interior_page.tray_shelf_label(item))
            shelf_row = sub.row()
            shelf_row.enabled = not item.tray_remove_shelf
            shelf_row.prop(item, 'tray_opening_height',
                           text="Tray Divider Height")
            sub.prop(item, 'tray_divider_thickness', text="Divider Thickness")
            sub.prop(item, 'tray_setback', text="Setback")
            sub.prop(item, 'bottom_offset', text="From Bottom")
        elif item.kind == 'VANITY_SHELVES':
            sub.prop(item, 'vanity_z', text="Shelf Z")
            sub.prop(item, 'vanity_length', text="Shelf Length")
        elif item.kind == 'ACCESSORY':
            sub.prop(item, 'accessory_label', text="Label")
            sub.prop(item, 'accessory_qty', text="Qty")
            # Show the not-modeled note here: this list is where someone
            # goes looking after adding an accessory and seeing nothing
            # appear inside the cabinet, so it is the one place the
            # answer has to be.
            draw_drawer_insert_settings(sub, item)
        elif item.kind == 'CLOSET_ROD':
            sub.prop(item, 'rod_distance_from_top', text="Distance From Top")
        elif item.kind in bar_storage.KINDS:
            # Bar storage inserts are fully auto-fit from the opening
            # per the catalog charts - no per-item knobs in v1.
            sub.label(text="Auto-sized to the opening", icon='INFO')

        if i < len(target_props.interior_items) - 1:
            box.separator()


def _walk_tree_leaves(opening_obj):
    """DFS yielder for leaf cages of the opening's interior tree.
    Yields (leaf_obj, parent_split, child_index, depth). Skips when
    no tree exists.

    DISPLAY order only (generation indexes are untouched): children of
    a horizontal split list TOP region first, matching how the user
    reads the cabinet in the viewport and on drawings - the build
    order (bottom = child 0) had users adding items to the wrong
    region. Vertical splits keep left before right.
    """
    def _recurse(node, depth):
        if node.get(types_face_frame.TAG_INTERIOR_REGION):
            parent = node.parent
            if parent is not None and parent.get(
                    types_face_frame.TAG_INTERIOR_SPLIT_NODE):
                yield (node, parent,
                       node.get('hb_interior_child_index', 0), depth)
            return
        if not node.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE):
            return
        top_first = node.face_frame_interior_split.axis == 'H'
        children = sorted(
            [c for c in node.children
             if c.get(types_face_frame.TAG_INTERIOR_REGION)
             or c.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE)],
            key=lambda c: c.get('hb_interior_child_index', 0),
            reverse=top_first,
        )
        for c in children:
            yield from _recurse(c, depth + 1)

    for c in opening_obj.children:
        if (c.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE)
                or c.get(types_face_frame.TAG_INTERIOR_REGION)):
            yield from _recurse(c, 0)


def _draw_split_face_frame_props(layout, sp):
    """Optional inline face frame member for an interior split. The
    width field is enabled only while the toggle is on; the width
    seeds itself from the cabinet mid rail / mid stile width the first
    time the toggle is enabled.
    """
    part_label = "Build Fixed Shelf" if sp.axis == 'H' else "Build Division"
    layout.prop(sp, 'include_part', text=part_label)
    thick_row = layout.row(align=True)
    thick_row.enabled = sp.include_part
    thick_row.prop(sp, 'divider_thickness', text="Divider Thickness")
    # A face frame rail at a fixed shelf replaces the nosing and the
    # setback (the board runs to the rail), so hide both while it's on.
    if sp.axis == 'H' and not sp.add_face_frame:
        shelf_col = layout.column(align=True)
        shelf_col.enabled = sp.include_part
        shelf_col.prop(sp, 'shelf_setback', text="Setback")
        shelf_col.prop(sp, 'shelf_nosing_style', text="Nosing")
        if sp.shelf_nosing_style in shelf_nosing.EXTRA_HEIGHT_STYLES:
            shelf_col.prop(sp, 'shelf_nosing_height', text="Nosing Height")
        if sp.shelf_nosing_style in shelf_nosing.WIDTH_STYLES:
            shelf_col.prop(sp, 'shelf_nosing_width', text="Nosing Width")
    layout.prop(sp, 'add_face_frame')
    width_row = layout.row(align=True)
    width_row.enabled = sp.add_face_frame
    width_row.prop(sp, 'face_frame_width', text="Face Frame Width")


def _draw_interior_tree_inline(layout, opening_obj):
    """Render every leaf of the opening's interior tree as an inline
    sub-section. Used by the opening's modal popup so the user can
    edit any region's divider position, items, and further splits
    without leaving the popup. Buttons stamp `target_name` on the
    operators so they address the right leaf despite active_object
    being the opening cage.

    Per-leaf section layout:
      - Header: leaf name + side label (Left/Right/Bottom/Top)
      - Divider Thickness (parent split)
      - Region Size + lock (child 0 only - walker reads child 0's size
        and computes child 1 as the remainder; child 1 shows a hint)
      - Add Division / Add Fixed Shelf (subdivide further)
      - Items section
    """
    leaves = list(_walk_tree_leaves(opening_obj))
    if not leaves:
        layout.label(text="(no regions)", icon='INFO')
        return
    for leaf, sp_obj, child_index, depth in leaves:
        rp = leaf.face_frame_interior_region
        sp = sp_obj.face_frame_interior_split

        if sp.axis == 'H':
            side = "Bottom" if child_index == 0 else "Top"
        else:
            side = "Left" if child_index == 0 else "Right"

        box = layout.box()
        header = box.row(align=True)
        # Triangle toggle drives the per-region `expanded` prop.
        # Collapsed by default keeps the popup short; user expands
        # only the regions they want to edit.
        tri_icon = 'TRIA_DOWN' if rp.expanded else 'TRIA_RIGHT'
        header.prop(rp, 'expanded', text="", icon=tri_icon, emboss=False)
        # Depth indent so nested regions read as visually nested
        # even though all leaves are flat-listed.
        if depth > 0:
            header.label(text="  " * depth + "")
        header.label(
            text=f"{leaf.name}  -  {side}",
            icon='MESH_PLANE',
        )

        if not rp.expanded:
            continue

        col = box.column(align=True)
        _draw_split_face_frame_props(col, sp)

        # Both children carry an editable size now that sibling
        # redistribution honors locks. Editing either side moves the
        # divider; the unlocked sibling absorbs the remainder.
        size_row = col.row(align=True)
        field = size_row.row(align=True)
        field.enabled = rp.unlock_size
        field.prop(rp, 'size', text="Region Size")
        lock_icon = 'UNLOCKED' if rp.unlock_size else 'LOCKED'
        size_row.prop(rp, 'unlock_size', text="", icon=lock_icon)

        # Remove the parent split. Label tracks the split's axis so
        # it reads naturally for the user (either child of the same
        # split removes the same divider, so the wording matches the
        # divider type rather than the side).
        remove_label = ("Remove Fixed Shelf" if sp.axis == 'H'
                        else "Remove Division")
        remove_op = col.operator(
            "hb_face_frame.remove_interior_split",
            text=remove_label, icon='X',
        )
        remove_op.target_name = leaf.name

        # Items list + Add menu (the menu covers both subdivisions
        # and item kinds, so no separate subdivide row needed).
        box.separator()
        _draw_interior_items_section(box, rp, target_name=leaf.name)


def draw_interior_region_properties(layout, leaf_obj, opening_obj):
    """N-panel content when an interior region (leaf cage) is active.
    Shows the parent split's axis + divider thickness, this leaf's
    size (the divider position handle), Add Division / Add Fixed Shelf
    for further subdivision, and the leaf's interior_items list.
    """
    rp = leaf_obj.face_frame_interior_region
    parent = leaf_obj.parent
    if parent is None or not parent.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE):
        layout.label(text="Region with no parent split", icon='ERROR')
        return
    sp = parent.face_frame_interior_split
    child_index = leaf_obj.get('hb_interior_child_index', 0)

    # Header: which side of the split this leaf is on
    if sp.axis == 'H':
        side = "Bottom" if child_index == 0 else "Top"
    else:
        side = "Left" if child_index == 0 else "Right"
    header = "Interior Region"
    if opening_obj is not None:
        header += f" ({side} of {opening_obj.name})"
    layout.label(text=header, icon='MESH_PLANE')

    # Divider geometry: parent split's axis label + thickness, and
    # this leaf's own size (editing it moves the divider when this
    # leaf is the lower/left child; for the upper/right leaf the size
    # is currently advisory until sibling redistribution is wired).
    col = layout.column(align=True)
    axis_label = "Fixed Shelf" if sp.axis == 'H' else "Division"
    col.label(text=f"Parent Split: {axis_label}")
    _draw_split_face_frame_props(col, sp)

    size_row = col.row(align=True)
    field = size_row.row(align=True)
    field.enabled = rp.unlock_size
    field.prop(rp, 'size', text="Region Size")
    lock_icon = 'UNLOCKED' if rp.unlock_size else 'LOCKED'
    size_row.prop(rp, 'unlock_size', text="", icon=lock_icon)

    remove_label = ("Remove Fixed Shelf" if sp.axis == 'H'
                    else "Remove Division")
    remove_op = col.operator(
        "hb_face_frame.remove_interior_split",
        text=remove_label, icon='X',
    )
    # target_name keeps the operator pointed at this region even if
    # the active object goes stale (e.g., an interior part wipe).
    remove_op.target_name = leaf_obj.name

    layout.separator()
    layout.label(text="Interior Items")
    # target_name is the leaf region's name; lets buttons resolve back
    # to this region's propgroup even if active_object goes stale.
    _draw_interior_items_section(layout, rp, target_name=leaf_obj.name)


def draw_mid_stile_properties(layout, root, msi):
    """All editable properties of a single mid stile."""
    cab_props = root.face_frame_cabinet
    if msi >= len(cab_props.mid_stile_widths):
        layout.label(text="Mid stile not found", icon='ERROR')
        return
    ms = cab_props.mid_stile_widths[msi]
    layout.label(text=f"Mid Stile {msi + 1}", icon='SNAP_EDGE')
    col = layout.column(align=True)
    col.prop(ms, 'width', text="Width")
    col.prop(ms, 'extend_up_amount', text="Extend Up")
    col.prop(ms, 'extend_down_amount', text="Extend Down")
    col.separator()
    col.prop(ms, 'division_location', text="Division")
    if ms.division_location == 'OFFSET':
        col.prop(ms, 'division_offset', text="Offset")
    from . import edge_treatment
    if edge_treatment.mid_stile_exposed(root, msi):
        ebox = layout.box()
        ebox.label(text="Edge Treatment Start / Stop")
        ebox.prop(ms, 'ct_custom', text="Custom")
        if ms.ct_custom:
            for end, label in (('start', "Start"), ('stop', "Stop")):
                sub = ebox.row(align=True)
                sub.prop(ms, f'ct_{end}', text=label)
                sub.prop(ms, f'ct_{end}_from', text="")


def draw_end_stile_properties(layout, root, role):
    cab_props = root.face_frame_cabinet
    is_left = role == types_face_frame.PART_ROLE_LEFT_STILE
    side = "Left" if is_left else "Right"
    attr = 'left_stile_width' if is_left else 'right_stile_width'
    layout.label(text=f"{side} End Stile", icon='SNAP_EDGE')
    layout.prop(cab_props, attr, text="Width")


def draw_rail_properties(layout, root, rail_obj, role):
    """Rails are segment-keyed; the editable property is the bay's rail
    width override at the segment's start bay."""
    cab_props = root.face_frame_cabinet
    seg_start = rail_obj.get('hb_segment_start_bay', 0)
    bays = sorted(
        [c for c in root.children if c.get(types_face_frame.TAG_BAY_CAGE)],
        key=lambda c: c.get('hb_bay_index', 0),
    )
    if seg_start >= len(bays):
        layout.label(text="Rail's bay not found", icon='ERROR')
        return
    bp = bays[seg_start].face_frame_bay
    is_top = role == types_face_frame.PART_ROLE_TOP_RAIL
    label = "Top Rail" if is_top else "Bottom Rail"
    attr = 'top_rail_width' if is_top else 'bottom_rail_width'
    layout.label(text=f"{label} (Bay {seg_start + 1})", icon='SNAP_EDGE')
    unlock_attr = 'unlock_top_rail' if is_top else 'unlock_bottom_rail'
    _draw_locked_rail_row(layout, bp, attr, unlock_attr, "Width")
    # Bottom rail can be removed outright (drops Remove Bottom across the
    # rail's bay span). Restore via Remove Bottom in the bay properties.
    if not is_top:
        layout.separator()
        layout.operator("hb_face_frame.remove_bottom_rail",
                        text="Remove Bottom Rail", icon='X')


def _draw_bay_garage_options(layout, bay_obj):
    """Garage options drawn right under the bay's Appliance Garage
    toggle: the blind-section treatment (when the cabinet carries a
    blind side, so the user picks how the uncovered garage-level
    section is closed) and the garage opening's interior items. Shared
    by draw_bay_properties and draw_bay_in_prompts so the N-panel and
    the popup stay identical.
    """
    root = bay_obj.parent
    if root is None:
        return
    cab_props = root.face_frame_cabinet
    box = layout.box()
    box.label(text="Appliance Garage", icon='SNAP_EDGE')
    if root.get('hb_garage_extension', 0.0):
        has_blind = (
            (cab_props.left_stile_type == 'BLIND' and cab_props.blind_left)
            or (cab_props.right_stile_type == 'BLIND'
                and cab_props.blind_right))
        if has_blind:
            # 4-opening: separate blind section beside the garage
            # front, treatment picked per section. 3-opening: one
            # front spans the entire bottom, dead zone included.
            box.prop(cab_props, 'garage_bottom_full',
                     text="Full-Width Bottom")
            if cab_props.garage_bottom_full:
                box.prop(cab_props, 'garage_bottom_front',
                         text="Bottom Front")
            else:
                box.prop(cab_props, 'garage_blind_section',
                         text="Blind Section")
    garage_op = None
    for child in bay_obj.children_recursive:
        if (child.get(types_face_frame.TAG_OPENING_CAGE)
                and child.get('SIZE_ROLE') == 'GARAGE_BOTTOM'):
            garage_op = child
            break
    if garage_op is None:
        return
    ibox = box.box()
    ibox.label(text="Garage Interior")
    has_tree = any(
        c.get(types_face_frame.TAG_INTERIOR_SPLIT_NODE)
        or c.get(types_face_frame.TAG_INTERIOR_REGION)
        for c in garage_op.children
    )
    if not has_tree:
        # target_name keeps the add/remove buttons addressing the
        # garage opening regardless of the active object - same
        # indirection the opening popup relies on.
        _draw_interior_items_section(ibox, garage_op.face_frame_opening,
                                     target_name=garage_op.name)
    else:
        _draw_interior_tree_inline(ibox, garage_op)


def _draw_shaped_leg(col, cab_props, side, text):
    """The Shaped Hutch Leg switch of a dropped end, where it can take one."""
    from . import part_pages, shaped_hutch_leg
    if part_pages._takes_shaped_leg(side)(cab_props):
        col.prop(cab_props, f'{side}_shaped_hutch_leg', text=text)
        if shaped_hutch_leg.blocked(cab_props, side) == 'ENDS':
            col.label(text="A shaped hutch leg needs a finished end",
                      icon='INFO')


def draw_blind_corners(layout, cab_props):
    """Per-side stile type plus blind flag and depth.

    Stile type is the structural choice (Standard / Wall / Blind) that
    drives the end stile's width. The blind flag and amount are only
    relevant - and only revealed - when the type is BLIND. The flag
    indicates an adjacent perpendicular cabinet is butted against this
    end (widens the stile by 0.75" and shows the blind panel); the
    amount controls how far the blind panel extends forward from the
    back to close off the dead corner.
    """
    col = layout.column(align=True)
    blind_active = False
    for side, label in (('left', 'Left'), ('right', 'Right')):
        row = col.row(align=True)
        row.label(text=label)
        row.prop(cab_props, f'{side}_stile_type', text="")
        if getattr(cab_props, f'{side}_stile_type') == 'BLIND':
            row.prop(cab_props, f'blind_{side}', text="")
            if getattr(cab_props, f'blind_{side}'):
                row.prop(cab_props, f'blind_amount_{side}', text="")
                blind_active = True
    # Garage-level blind section treatment: only meaningful while a
    # bay's appliance garage has extended this cabinet. Cabinet-wide,
    # so drawn once below the per-side rows. Same props the bay
    # panel's garage box exposes.
    if blind_active and cab_props.id_data.get('hb_garage_extension', 0.0):
        col.prop(cab_props, 'garage_bottom_full', text="Full-Width Bottom")
        if cab_props.garage_bottom_full:
            col.prop(cab_props, 'garage_bottom_front', text="Bottom Front")
        else:
            col.prop(cab_props, 'garage_blind_section', text="Blind Section")


def _side_shows_inside(cab_props, side):
    """True when a side's inside face is in view below the box (the end
    or both sides extend down), or it is already set to finish."""
    return bool(getattr(cab_props, f'{side}_side_finish_inside', False)
                or getattr(cab_props, f'extend_{side}_end_down', False)
                or getattr(cab_props, 'extend_sides_down', False))


def draw_finished_ends(layout, cab_props):
    """Per-cabinet finished ends.

    One row per side (Left / Right / Back): label + finish-type dropdown.
    Left / Right also show that side's Extend Back inline on the same row
    when finished; their scribe (UNFINISHED) or flush-X amount (FLUSH_X)
    drops to its own labeled row. The Back's two extends (L / R) sit on a
    dedicated row below its dropdown.
    """
    # Ends combined with the run behind are driven by the arrangement,
    # not by these fields: the carrier's extend is measured from the
    # other run and the covered end is held at Unfinished. Say so
    # rather than letting an edit here quietly revert.
    from . import island_pair
    root = cab_props.id_data
    carried = {s.lower() for s in island_pair.carried_sides(root)}
    covered = {s.lower() for s in island_pair.covered_sides(root)}

    col = layout.column(align=True)
    for side, label, has_flush_x in (
        ('left', 'Left', True),
        ('right', 'Right', True),
        ('back', 'Back', False),
    ):
        fin_type = getattr(cab_props, f'{side}_finished_end_condition')
        if side in covered:
            row = col.row(align=True)
            row.label(text=label)
            row.label(text="Combined into the run behind", icon='AUTOMERGE_ON')
            continue
        # Left / Right: label + dropdown, with that side's Extend Back
        # inline on the same row when it carries a finished part. The Back
        # keeps its two extends (L / R) on a dedicated row below.
        row = col.row(align=True)
        row.label(text=label)
        row.prop(cab_props, end_shelf_ends.condition_prop(root, side),
                 text="")
        if (side in ('left', 'right')
                and fin_type not in ('UNFINISHED', 'FLUSH_X')):
            # A combined end owns its own extend - it is measured from
            # the run behind on every rebuild - so it reads here rather
            # than inviting an edit that would not hold.
            sub = row.row(align=True)
            sub.enabled = side not in carried
            sub.prop(cab_props, f'{side}_side_finished_extend_back',
                     text="Extend Back")
        if has_flush_x and fin_type == 'FLUSH_X':
            col.prop(cab_props, f'{side}_flush_x_amount', text="Flush-X Amount")
            col.prop(cab_props, f'{side}_flush_x_thickness',
                     text="Flush-X Thickness")
        elif fin_type == 'UNFINISHED' and side != 'back':
            col.prop(cab_props, f'{side}_scribe', text="Scribe")
        unit = (end_shelf_ends.unit_on(root, side)
                if side in ('left', 'right') else None)
        if unit is not None:
            draw_end_shelves_condition(col.box(), unit)
        if side in ('left', 'right') and _side_shows_inside(cab_props, side):
            col.prop(cab_props, f'{side}_side_finish_inside',
                     text="Finish Inside Face")

        # Return closeout: only meaningful when a side with a finished
        # surface (RETURN_SIDE_CONDITIONS) is extended back past a back
        # with one too (RETURN_BACK_CONDITIONS). Nonzero return width
        # caps the exposed corner with a return panel + a rear stile.
        if (side in ('left', 'right')
                and fin_type in types_face_frame.RETURN_SIDE_CONDITIONS
                and getattr(cab_props, f'{side}_side_finished_extend_back') != 0.0
                and (getattr(cab_props, 'back_finished_end_condition')
                     in types_face_frame.RETURN_BACK_CONDITIONS
                     or not types_face_frame.returns_need_back(
                         cab_props.id_data))):
            col.prop(cab_props, f'{side}_side_return_width', text="Return Width")
            # Per-member Finished / Paneled construction, once a return exists.
            if getattr(cab_props, f'{side}_side_return_width') != 0.0:
                col.prop(cab_props, f'{side}_side_return_panel_type',
                         text="Side Return")
                col.prop(cab_props, f'{side}_side_return_stile_type',
                         text="Return Stile")
                col.prop(cab_props, 'return_back_void', text="Back Void")

        # Back: extend past the L / R cabinet ends, on its own row.
        if side == 'back' and fin_type != 'UNFINISHED':
            ext = col.row(align=True)
            ext.prop(cab_props, 'back_finished_extend_left', text="Extend L")
            ext.prop(cab_props, 'back_finished_extend_right', text="Extend R")
        if side == 'back' and overall_depth.offered(cab_props):
            col.prop(cab_props, 'depth_includes_back',
                     text="Depth Includes Back")
        if side == 'back' and fin_type == 'FINISHED':
            col.prop(cab_props, 'back_finished_rise', text="Arch Rise")
        # Applied finished / textured back stock: 3/4 finished, 1/4
        # textured while locked; unlock to build another thickness.
        if side == 'back' and fin_type in (
                'FINISHED', 'BEADBOARD', 'SHIPLAP', 'V_GROOVE'):
            unlocked = cab_props.unlock_finished_back_thickness
            trow = col.row(align=True)
            field = trow.row(align=True)
            field.enabled = unlocked
            if unlocked:
                field.prop(cab_props, 'finished_back_thickness',
                           text="Finished Back Thickness")
            else:
                # Locked, the stored value is ignored: show the stock
                # actually built for this back type.
                from . import solver_face_frame
                field.label(text="Finished Back Thickness:  "
                            + units.unit_to_string(
                                bpy.context.scene.unit_settings,
                                solver_face_frame
                                .standard_finished_back_thickness(cab_props,
                                                                  fin_type)))
            trow.prop(cab_props, 'unlock_finished_back_thickness', text="",
                      icon='UNLOCKED' if unlocked else 'LOCKED')

    # Carcass back (the unfinished liner behind the interior). Locked it
    # is the standard back for the construction; unlock to set another.
    optional = overall_depth.own_back_optional(cab_props)
    if optional:
        col.prop(cab_props, 'remove_carcass_back', text="Remove Carcass Back")
    if (cab_props.back_finished_end_condition not in ('WORKING_FF',
                                                      'NO_BACK')
            and not (optional and cab_props.remove_carcass_back)):
        unlocked = cab_props.unlock_back_thickness
        brow = col.row(align=True)
        field = brow.row(align=True)
        field.enabled = unlocked
        field.prop(cab_props, 'back_thickness', text="Carcass Back Thickness")
        brow.prop(cab_props, 'unlock_back_thickness', text="",
                  icon='UNLOCKED' if unlocked else 'LOCKED')

    # Shiplap course width and direction: one setting each, shared by
    # every shiplap side.
    if 'SHIPLAP' in (cab_props.left_finished_end_condition,
                     cab_props.right_finished_end_condition,
                     cab_props.back_finished_end_condition):
        col.prop(cab_props, 'shiplap_board_width', text="Shiplap Width")
        col.prop(cab_props, 'shiplap_direction', text="Shiplap Direction")

    # Beadboard pattern and stock, cabinet-wide like the shiplap settings.
    if 'BEADBOARD' in (cab_props.left_finished_end_condition,
                       cab_props.right_finished_end_condition,
                       cab_props.back_finished_end_condition):
        col.prop(cab_props, 'beadboard_pattern', text="Beadboard Pattern")
        col.prop(cab_props, 'beadboard_material', text="Beadboard Material")

    # The backer behind either one's boards.
    from . import applied_boards
    if not cab_props.id_data.get('IS_LEG_PRODUCT') and any(
            applied_boards.on_cabinet(cab_props, cond) for cond in (
                cab_props.left_finished_end_condition,
                cab_props.right_finished_end_condition,
                cab_props.back_finished_end_condition)):
        col.prop(cab_props, 'applied_backer_thickness',
                 text="Backer Thickness (0 = Standard)")

    # V-groove spacing, for a shop cutting them at something other than
    # the standard sheet layout. Cabinet-wide like the shiplap settings.
    if 'V_GROOVE' in (cab_props.left_finished_end_condition,
                      cab_props.right_finished_end_condition,
                      cab_props.back_finished_end_condition):
        col.prop(cab_props, 'v_groove_spacing', text="V-Groove Spacing")

    # Edge treatment start / stop on each end stile: automatic unless an
    # end is set by hand.
    ebox = layout.box()
    ebox.label(text="Edge Treatment Start / Stop")
    for key, label in (('left', "Left"), ('right', "Right")):
        row = ebox.row(align=True)
        row.prop(cab_props, f'ct_{key}_custom', text=f"{label}: Custom")
        if getattr(cab_props, f'ct_{key}_custom'):
            sub = ebox.row(align=True)
            sub.prop(cab_props, f'ct_{key}_start', text="Start")
            sub.prop(cab_props, f'ct_{key}_start_from', text="")
            sub = ebox.row(align=True)
            sub.prop(cab_props, f'ct_{key}_stop', text="Stop")
            sub.prop(cab_props, f'ct_{key}_stop_from', text="")


def draw_all_bays_summary(layout, root):
    """Compact list of all bays with index and dims."""
    bays = sorted(
        [c for c in root.children if c.get(types_face_frame.TAG_BAY_CAGE)],
        key=lambda c: c.get('hb_bay_index', 0),
    )
    if not bays:
        layout.label(text="No bays", icon='INFO')
        return
    M_TO_IN = 39.3700787
    col = layout.column(align=True)
    for bay_obj in bays:
        bp = bay_obj.face_frame_bay
        row = col.row()
        w = bp.width * M_TO_IN
        h = bp.height * M_TO_IN
        d = bp.depth * M_TO_IN
        row.label(text=f"Bay {bp.bay_index + 1}")
        row.label(text=f"{w:.0f} x {h:.0f} x {d:.0f} in")


def _bay_size_summary(bp):
    """Compact 'W x H x D in' string for read-only bay display. Uses
    inches with one-decimal precision to match the All Bays summary
    style."""
    M_TO_IN = 39.3700787
    w = bp.width * M_TO_IN
    h = bp.height * M_TO_IN
    d = bp.depth * M_TO_IN
    return f"{w:.1f} x {h:.1f} x {d:.1f} in"


def draw_bay_in_prompts(layout, bay_obj):
    """Compact bay block for the cabinet_prompts popup. Collapsed
    state: a single header row 'Bay N   W x H x D in' plus an expand
    arrow. Expanded state: editable W / H / D with locks, then the
    secondary properties (kick, top offset, rails, flags). Single-bay
    cabinets bypass this and use a fully read-only summary.
    """
    bp = bay_obj.face_frame_bay

    # Header row: expand arrow + label + size summary + delete X.
    expand_icon = 'TRIA_DOWN' if bp.prompts_expanded else 'TRIA_RIGHT'
    header = layout.row(align=True)
    header.prop(
        bp, 'prompts_expanded',
        text="", icon=expand_icon, emboss=False,
    )
    header.label(text=f"Bay {bp.bay_index + 1}", icon='MESH_PLANE')
    header.label(text=_bay_size_summary(bp))
    rm = header.operator(
        'hb_face_frame.delete_bay', text="", icon='X', emboss=False,
    )
    rm.bay_index = bp.bay_index

    if not bp.prompts_expanded:
        return

    col = layout.column(align=True)
    # Width / Height / Depth - same lock-and-field pattern as the full
    # draw_bay_properties helper.
    for attr in ('width', 'height', 'depth'):
        unlocked = getattr(bp, f'unlock_{attr}')
        row = col.row(align=True)
        field = row.row(align=True)
        anchors = attr == 'width' and _has_neighbor_bay(bay_obj)
        field.enabled = unlocked or (anchors and bp.width_anchor != 'NONE')
        field.prop(bp, attr, text=attr.capitalize())
        lock_icon = 'UNLOCKED' if unlocked else 'LOCKED'
        row.prop(bp, f'unlock_{attr}', text="", icon=lock_icon)
        if anchors:
            anchor_row = col.row(align=True)
            anchor_row.label(text="Anchor")
            anchor_row.prop(bp, 'width_anchor', expand=True)
    col.separator()
    cab_type = bay_obj.parent.face_frame_cabinet.cabinet_type if bay_obj.parent else ''
    if cab_type in ('BASE', 'TALL', 'LAP_DRAWER'):
        kick_row = col.row(align=True)
        field = kick_row.row(align=True)
        field.enabled = bp.unlock_kick_height
        field.prop(bp, 'kick_height', text="Kick Height")
        lock_icon = 'UNLOCKED' if bp.unlock_kick_height else 'LOCKED'
        kick_row.prop(bp, 'unlock_kick_height', text="", icon=lock_icon)
    if cab_type == 'UPPER':
        col.prop(bp, 'top_offset', text="Top Offset")
        # Per-bay appliance garage: this bay drops to the countertop
        # with a garage opening; the rest of the cabinet stays put.
        col.prop(bp, 'appliance_garage', text="Appliance Garage")
        if bp.appliance_garage:
            _draw_bay_garage_options(col, bay_obj)
    if cab_type in ('BASE', 'LAP_DRAWER'):
        col.prop(bp, 'front_drop', text="Front Drop")
        if bp.front_drop > 0.0:
            col.prop(bp, 'front_drop_include_fillers', text="Drop Fillers")
            if bp.front_drop_include_fillers:
                col.prop(bp, 'front_drop_set_appliance_width',
                         text="Set Appliance Width")
                if bp.front_drop_set_appliance_width:
                    col.prop(bp, 'front_drop_appliance_width',
                             text="Appliance Width")
                else:
                    col.prop(bp, 'front_drop_left_filler', text="Left Filler")
                    col.prop(bp, 'front_drop_right_filler', text="Right Filler")
    col.separator()
    _draw_locked_rail_row(col, bp, 'top_rail_width',
                          'unlock_top_rail', "Top Rail Width")
    _draw_locked_rail_row(col, bp, 'bottom_rail_width',
                          'unlock_bottom_rail', "Bottom Rail Width")
    col.separator()
    col.prop(bp, 'remove_bottom', text="Remove Bottom")
    col.prop(bp, 'remove_carcass', text="Remove Carcass")
    _draw_removable_floor_row(col, bay_obj, cab_type)
    if cab_type in ('BASE', 'TALL', 'LAP_DRAWER'):
        col.prop(bp, 'toe_kick_type', text="Toe Kick")
    if cab_type == 'BASE':
        col.prop(bp, 'bread_board', text="Bread Board")
    draw_bay_finish_options(col, bay_obj)
    if cab_type in ('BASE', 'UPPER'):
        col.prop(bp, 'bottom_rail_profile', text="Bottom Rail Profile")


def draw_bays_in_prompts(layout, root):
    """Bays section for the cabinet_prompts popup. Single-bay cabinets
    get a read-only size summary - the cabinet's Dimensions section above
    IS the editor for that bay. Multi-bay cabinets get one compact box
    per bay with editable size + an expand toggle for secondary props.
    """
    bays = sorted(
        [c for c in root.children if c.get(types_face_frame.TAG_BAY_CAGE)],
        key=lambda c: c.get('hb_bay_index', 0),
    )
    if not bays:
        return
    box = layout.box()
    box.label(text="Bays", icon='MESH_GRID')
    if len(bays) == 1:
        bp = bays[0].face_frame_bay
        row = box.row()
        row.label(text=f"Bay {bp.bay_index + 1}")
        row.label(text=_bay_size_summary(bp))
    else:
        for bay_obj in bays:
            bay_box = box.box()
            draw_bay_in_prompts(bay_box, bay_obj)
    # Footer: add a new bay at the end of the run.
    last_index = bays[-1].face_frame_bay.bay_index
    add = box.operator(
        'hb_face_frame.insert_bay', text="Add Bay", icon='ADD',
    )
    add.bay_index = last_index
    add.direction = 'AFTER'


# ---------------------------------------------------------------------------
# Cabinet-wide content (used by both sidebar parent and cabinet_prompts popup)
# ---------------------------------------------------------------------------
def draw_cabinet_wide(layout, root):
    """Cabinet-level content only - identity, dimensions, construction,
    face frame defaults, and a Bays section. Used by the cabinet_prompts
    popup. The sidebar splits these across sub-panels for collapsible
    browsing.
    """
    cab_props = root.face_frame_cabinet
    draw_identity(layout, root)
    layout.separator()
    box = layout.box()
    box.label(text="Dimensions", icon='ARROW_LEFTRIGHT')
    draw_dimensions(box, root)
    box = layout.box()
    box.label(text="Construction", icon='MODIFIER')
    draw_construction(box, cab_props)
    draw_refrigerator_options(layout, root)
    draw_galley_options(layout, root)
    draw_sloped_top(layout, root)
    box = layout.box()
    box.label(text="Face Frame Defaults", icon='MESH_GRID')
    draw_face_frame_defaults(box, cab_props)
    draw_bays_in_prompts(layout, root)


# ---------------------------------------------------------------------------
# Parent panel - identity + recalc
# ---------------------------------------------------------------------------
class HB_FACE_FRAME_PT_active_cabinet(bpy.types.Panel):
    """Top-level face frame cabinet panel. Sub-panels register as children."""
    bl_label = "Face Frame Cabinet"
    bl_idname = "HB_FACE_FRAME_PT_active_cabinet"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_order = 11

    @classmethod
    def poll(cls, context):
        return types_face_frame.find_cabinet_root(context.active_object) is not None

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        layout = self.layout
        draw_identity(layout, root)


# ---------------------------------------------------------------------------
# Sub-panels
# ---------------------------------------------------------------------------
class HB_FACE_FRAME_PT_dimensions(bpy.types.Panel):
    bl_label = "Dimensions"
    bl_idname = "HB_FACE_FRAME_PT_dimensions"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"

    @classmethod
    def poll(cls, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        return (root is not None and not root.get('IS_LEG_PRODUCT')
                and not root.get('IS_FLOATING_SHELF')
                and not root.get('IS_END_SHELVES')
                and not root.get('IS_LOOSE_BACK'))

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_dimensions(self.layout, root)


class HB_FACE_FRAME_PT_construction(bpy.types.Panel):
    bl_label = "Construction"
    bl_idname = "HB_FACE_FRAME_PT_construction"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        return (root is not None and not root.get('IS_LEG_PRODUCT')
                and not root.get('IS_FLOATING_SHELF')
                and not root.get('IS_END_SHELVES')
                and not root.get('IS_LOOSE_BACK'))

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_construction(self.layout, root.face_frame_cabinet)
        draw_refrigerator_options(self.layout, root)
        draw_galley_options(self.layout, root)
        draw_wedge(self.layout, root)
        draw_sloped_top(self.layout, root)


class HB_FACE_FRAME_PT_face_frame_defaults(bpy.types.Panel):
    bl_label = "Face Frame Defaults"
    bl_idname = "HB_FACE_FRAME_PT_face_frame_defaults"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        return (root is not None and not root.get('IS_LEG_PRODUCT')
                and not root.get('IS_FLOATING_SHELF')
                and not root.get('IS_END_SHELVES')
                and not root.get('IS_LOOSE_BACK'))

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_face_frame_defaults(self.layout, root.face_frame_cabinet)


class HB_FACE_FRAME_PT_selection(bpy.types.Panel):
    """Dynamic content based on active object - shown only when something
    specific is selected (a bay, mid stile, end stile, or rail)."""
    bl_label = "Selection"
    bl_idname = "HB_FACE_FRAME_PT_selection"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"

    @classmethod
    def poll(cls, context):
        kind = find_active_selection(context)[0]
        return kind in ('bay', 'opening', 'interior_region',
                        'mid_stile', 'end_stile', 'rail')

    def draw(self, context):
        sel = find_active_selection(context)
        kind = sel[0]
        if kind == 'bay':
            draw_bay_properties(self.layout, sel[1])
        elif kind == 'opening':
            draw_opening_properties(self.layout, sel[1])
        elif kind == 'interior_region':
            draw_interior_region_properties(self.layout, sel[1], sel[2])
        elif kind == 'mid_stile':
            draw_mid_stile_properties(self.layout, sel[3], sel[2])
        elif kind == 'end_stile':
            draw_end_stile_properties(self.layout, sel[3], sel[2])
        elif kind == 'rail':
            draw_rail_properties(self.layout, sel[3], sel[1], sel[2])


class HB_FACE_FRAME_PT_all_bays(bpy.types.Panel):
    bl_label = "All Bays"
    bl_idname = "HB_FACE_FRAME_PT_all_bays"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        return (root is not None and not root.get('IS_LEG_PRODUCT')
                and not root.get('IS_FLOATING_SHELF')
                and not root.get('IS_END_SHELVES')
                and not root.get('IS_LOOSE_BACK'))

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_all_bays_summary(self.layout, root)


class HB_FACE_FRAME_PT_floating_shelf(bpy.types.Panel):
    """Floating shelf options. Shown only when the active object is a
    floating shelf; the bay/construction sub-panels are hidden for it."""
    bl_label = "Floating Shelf"
    bl_idname = "HB_FACE_FRAME_PT_floating_shelf"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"

    @classmethod
    def poll(cls, context):
        return _is_floating_shelf(context.active_object)

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_floating_shelf(self.layout, root)


class HB_FACE_FRAME_PT_end_shelves(bpy.types.Panel):
    """End shelves options. Shown only when the active object is an end
    shelves product; the bay/construction sub-panels are hidden for it."""
    bl_label = "End Shelves"
    bl_idname = "HB_FACE_FRAME_PT_end_shelves"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"

    @classmethod
    def poll(cls, context):
        return _is_end_shelves(context.active_object)

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_end_shelves(self.layout, root)


class HB_FACE_FRAME_PT_mantle(bpy.types.Panel):
    """Mantle options. Shown only when the active object is a mantle;
    the bay/construction sub-panels are hidden for it."""
    bl_label = "Mantle"
    bl_idname = "HB_FACE_FRAME_PT_mantle"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"

    @classmethod
    def poll(cls, context):
        return _is_mantle(context.active_object)

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_mantle_product(self.layout, root)


class HB_FACE_FRAME_PT_leg_product(bpy.types.Panel):
    """Leg product options. Shown only when the active object is a leg;
    the bay/construction sub-panels are hidden for legs (they have no
    bays). Mirrors the right-click "Leg Properties..." popup."""
    bl_label = "Leg Product"
    bl_idname = "HB_FACE_FRAME_PT_leg_product"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Home Builder"
    bl_parent_id = "HB_FACE_FRAME_PT_active_cabinet"

    @classmethod
    def poll(cls, context):
        return _is_leg_product(context.active_object)

    def draw(self, context):
        root = types_face_frame.find_cabinet_root(context.active_object)
        if root is None:
            return
        draw_leg_product(self.layout, root)


classes = (
    HB_FACE_FRAME_PT_active_cabinet,
    HB_FACE_FRAME_PT_leg_product,
    HB_FACE_FRAME_PT_floating_shelf,
    HB_FACE_FRAME_PT_end_shelves,
    HB_FACE_FRAME_PT_mantle,
    HB_FACE_FRAME_PT_dimensions,
    HB_FACE_FRAME_PT_construction,
    HB_FACE_FRAME_PT_face_frame_defaults,
    HB_FACE_FRAME_PT_selection,
    HB_FACE_FRAME_PT_all_bays,
)


register, unregister = bpy.utils.register_classes_factory(classes)
