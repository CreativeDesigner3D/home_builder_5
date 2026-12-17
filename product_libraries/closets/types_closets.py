"""Closet starter construction classes.

Base / Tall / Hanging / Island starters that build panels, top and
bottom fixed shelves, cleats, toe kicks, openings, and (Base/Island)
countertops. No drivers - all dimension propagation runs
through recalculate(), which reads the hb_closet_starter / hb_closet_bay
PropertyGroups, asks solver_closets for the layout, and writes positions
and GeoNode inputs to every part.

Structure:
    starter root cage (TAG_STARTER_CAGE)
    +-- panel parts 0..N          (shared verticals; panel i left of bay i)
    +-- countertop / applied-back parts (starter-level, per class flags)
    +-- bay cages (TAG_BAY_CAGE, hb_bay_index)
        +-- bottom shelf, top shelf, toe kick, cleat  (bay-local coords)
        +-- opening cage (TAG_OPENING_CAGE)           (interior volume)

Conventions match face_frame: origin back-left at floor, +X right,
-Y forward, +Z up. Vertical panels rotate y=-90 so Length runs up +Z,
Width runs -Y (Mirror Y), Thickness extrudes +X (Mirror Z).
"""
import bpy
import math
from contextlib import contextmanager

from ...hb_types import (GeoNodeCage, GeoNodeCutpart, GeoNodeObject,
                         GeoNodeDrawerBox, CabinetPartModifier)
from mathutils import Matrix, Vector

from ...units import inch, millimeter
from ..common import door_labels as DL
from ..frameless.types_frameless import CabinetPart as _FramelessPart
from . import solver_closets as solver
from . import const_closets as const

from types import SimpleNamespace


# Parts built since the last recalc finished. A part's role - and so
# its finish (closet, front, countertop, bought hardware) - is set just
# after it is created, so each one gets its material as the recalc that
# built it finishes (finish_new_parts), not left for a later repaint.
_NEW_PARTS = []


class CabinetPart(_FramelessPart):
    """A closet cut part: the frameless part, remembered when built so it
    takes the room's finish as soon as it is in place."""

    def create(self, name):
        super().create(name)
        _NEW_PARTS.append(self.obj)


def finish_new_parts():
    """Give every part built since the last call the room's finish."""
    objs = []
    while _NEW_PARTS:
        obj = _NEW_PARTS.pop()
        try:
            if obj.name in bpy.data.objects:
                objs.append(obj)
        except ReferenceError:
            continue        # removed again before it was finished
    if not objs:
        return
    try:
        from . import materials_closets
        materials_closets.finish_parts(objs)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Identity tags / part roles
# ---------------------------------------------------------------------------
TAG_STARTER_CAGE = 'IS_CLOSET_STARTER_CAGE'
TAG_BAY_CAGE = 'IS_CLOSET_BAY_CAGE'

# Name of the tall starter a hanging starter was stacked on.
STACKED_ON_KEY = 'hb_stacked_on'


def stands_on_starter(obj):
    """True when a hanging starter still stands on the tall starter it
    was stacked on: that starter exists and this one's bottom is at its
    top (an accent shelf's worth of slack allowed). A stacked unit grows
    up from the tall on a height change instead of hanging down into
    it. Moved off the tall, it hangs from its top again."""
    base = bpy.data.objects.get(obj.get(STACKED_ON_KEY, '') or '')
    if base is None or base is obj or not base.get(TAG_STARTER_CAGE):
        return False
    try:
        base_top = (base.matrix_world
                    @ Vector((0.0, 0.0, base.hb_closet_starter.height))).z
    except Exception:
        return False
    bottom = obj.matrix_world.translation.z
    return -inch(0.05) <= bottom - base_top <= inch(1.5)
TAG_OPENING_CAGE = 'IS_CLOSET_OPENING_CAGE'
# A corner (L-shelf) unit has no bays or openings - it lays itself out
# whole - but the Bays and Openings selection modes still show it: one
# cage over the unit, one over the space its shelves and rods stand in,
# each with the commands that belong at that level. Tagged apart from
# the run's own cages so nothing that walks a run's bays meets them.
TAG_CORNER_BAY_CAGE = 'IS_CLOSET_CORNER_BAY_CAGE'
TAG_CORNER_OPENING_CAGE = 'IS_CLOSET_CORNER_OPENING_CAGE'

PART_ROLE_PANEL = 'CLOSET_PANEL'
PART_ROLE_BOTTOM_SHELF = 'CLOSET_BOTTOM_SHELF'
PART_ROLE_TOP_SHELF = 'CLOSET_TOP_SHELF'
PART_ROLE_TOE_KICK = 'CLOSET_TOE_KICK'
PART_ROLE_CLEAT = 'CLOSET_CLEAT'
PART_ROLE_HANG_RAIL = 'CLOSET_HANG_RAIL'
# The cover clipped over a rail end. A bought part, not a cut one: it
# wears the negative material (see materials_closets) so nothing about
# the run's finish paints it, and whatever processes hardware
# downstream counts it there. Each one carries 'hb_clip_on_left', the
# hand of the claw it covers.
PART_ROLE_HANG_RAIL_COVER = 'CLOSET_HANG_RAIL_COVER'
PART_ROLE_BATTEN = 'CLOSET_BATTEN'
PART_ROLE_COUNTERTOP = 'CLOSET_COUNTERTOP'
PART_ROLE_BACKSPLASH = 'CLOSET_BACKSPLASH'
PART_ROLE_ACCENT_SHELF = 'CLOSET_TOP_ACCENT_SHELF'
PART_ROLE_FILLER = 'CLOSET_FILLER'
PART_ROLE_APPLIED_BACK = 'CLOSET_APPLIED_BACK'

# Interior parts added by the user. These live under an opening
# cage and carry idprops instead of a PropertyGroup so the whole layer
# stays hot-reloadable:
#   'hb_z_offset'   distance (m) from the opening bottom (or top when
#                   'hb_anchor_top') to the part's underside / rod center
#   'hb_anchor_top' 1 = z_offset measures down from the opening top, so
#                   the part rides the top when the bay height changes
#                   (rods hang; shelves usually anchor to the bottom)
PART_ROLE_FIXED_SHELF = 'CLOSET_FIXED_SHELF'
PART_ROLE_ADJ_SHELF = 'CLOSET_ADJ_SHELF'
PART_ROLE_ROD = 'CLOSET_ROD'
# The part the library does not name: a nailer, a valance, a strip of
# filler. It is dropped on its own rather than built into a run, so
# nothing sizes it and nothing moves it. Its size sits on its own
# geometry inputs and its place sits on its own transform, and it
# keeps both until the person changes them.
PART_ROLE_MISC = 'CLOSET_MISC_PART'
# The top laid across a whole run at once, rather than the piece
# per bay a run works out for itself. It is dropped rather than
# prompted, so it is sized and placed once, at the drop, and left
# alone after: a run resized later keeps the top it was given.
PART_ROLE_CONTINUOUS_TOP = 'CLOSET_CONTINUOUS_TOP'
# A countertop over some of a run's bays (props_closets
# Closet_Bay_Countertop_Props) carries the countertop / backsplash roles
# like the run's own top, plus this: the uid of the entry it belongs to.
# The run's own top and splashes are the ones without it.
PROP_BAY_CTOP = 'hb_bay_ctop'
PROP_BAY_CTOP_SLOT = 'hb_bay_ctop_slot'
# A support cleat under some of a run's hanging bays (props_closets
# Closet_Bay_Cleat_Props): a cleat part on the run, carrying the uid of
# the entry it belongs to.
PROP_BAY_CLEAT = 'hb_bay_cleat'
# A bought item that hangs in the closet: a valet rod, a wire basket,
# an ironing board. The cage carries the choice; what hangs under it
# depends on the accessory. Three children are possible:
#   ..._ACCESSORY_MODEL  the bought model itself, instanced from the
#                        companion add-on. Absent when that add-on is
#                        not installed - the accessory still holds its
#                        space and still reports its size.
#   ..._ACCESSORY_PART   melamine the library cuts for it (the ironing
#                        board drawer's mount plate and cap shelf).
#   a front              for the insert family, built by the normal
#                        front path so it opens and takes a pull.
# Which accessory this is sits in PROP_ACCESSORY_KEY, matched against
# accessories_closets.CATALOG.
PART_ROLE_ACCESSORY = 'CLOSET_ACCESSORY'
PART_ROLE_ACCESSORY_PART = 'CLOSET_ACCESSORY_PART'
PART_ROLE_ACCESSORY_MODEL = 'CLOSET_ACCESSORY_MODEL'
# The bag set drawn behind a tilt-out hamper front. A picture only:
# the front prices and lists what it carries.
PART_ROLE_HAMPER_MODEL = 'CLOSET_HAMPER_MODEL'
# Accessory idprops, on the accessory cage:
#   key      catalog key (see accessories_closets.CATALOG)
#   color    finish name, '' = as it comes
#   fabric   fabric name, '' = none offered
#   z        distance (m) from the opening bottom to the accessory
#   warning  why this accessory does not fit where it was put; empty
#            or absent means there is nothing to say
PROP_ACCESSORY_KEY = 'hb_accessory_key'
PROP_ACCESSORY_COLOR = 'hb_accessory_color'
PROP_ACCESSORY_FABRIC = 'hb_accessory_fabric'
PROP_ACCESSORY_Z = 'hb_accessory_z'
PROP_ACCESSORY_WARNING = 'hb_accessory_warning'
PROP_ACCESSORY_MODEL = 'hb_accessory_model'
PROP_ACCESSORY_PANEL_LOC = 'hb_accessory_panel_loc'
PART_ROLE_ACCESSORY_RIG = 'CLOSET_ACCESSORY_RIG'
PROP_ACCESSORY_SETBACK = 'hb_accessory_setback'
# A carcass part deleted by hand (the reference's Delete Part took any part out).
# The solve still builds it, so it is kept hidden - not drawn, priced,
# cut or drilled - and Restore Removed Parts brings it back.
PROP_PART_REMOVED = 'hb_part_removed'
# On a rod: bore the panels at its ends for its brackets at Prepare
# (read by downstream manufacturing).
PROP_ROD_MACHINING = 'hb_rod_machining'
# On an opening: its typed door pull height is read the current way
# (Tall up from the door bottom). Absent, a Tall figure typed before
# that change is a height off the floor and is read over once.
PROP_PULL_V_FROM_BOTTOM = 'hb_pull_v_from_bottom'
# Whether a panel accessory keeps itself centred front to back (the reference's
# Auto Center prompt). Unset, a hook and its like centre until a
# figure is typed.
PROP_ACCESSORY_AUTO_CENTER = 'hb_accessory_auto_center'
# A cleat accessory hung on a wall rather than in an opening. It has
# no opening to follow, so its figures are all its own.
PROP_ACCESSORY_ON_WALL = 'hb_accessory_on_wall'
# The ironing board drawer's own choices, the prior library's: the
# drop-down front can be left off, and the compartment height set.
PROP_ACCESSORY_NO_FRONT = 'hb_accessory_no_front'
PROP_ACCESSORY_OPEN_H = 'hb_accessory_open_h'
# A custom accessory (one the catalog marks custom): what the person
# calls it, and how tall it stands in the opening.
PROP_CUSTOM_NAME = 'hb_custom_name'
PROP_CUSTOM_HEIGHT = 'hb_custom_height'
CUSTOM_ACCESSORY_HEIGHT = inch(14.0)
# A corner shelf that has been locked. Lock and adjustable are the
# same board cut the same way - what differs is how it is held: pins
# in routed notches, or cams into the wings. So it is a flag on the
# shelf rather than a part of its own, which is how the prior library
# had it too.
PROP_L_LOCKED = 'hb_l_locked'
# A fixed L shelf set at a height of its own in a corner unit. It is
# built like the top and bottom and divides the corner into openings,
# the way a fixed shelf divides a run's opening. Its height is the
# underside of the shelf above the unit's bottom.
PROP_L_DIVIDER = 'hb_l_divider'
PROP_L_DIVIDER_Z = 'hb_l_divider_z'
# Which opening of a divided corner a shelf, rod or opening cage
# belongs to, counted from the bottom.
PROP_L_SEG = 'hb_l_seg'
# The fixed L shelf following the cursor while one is being placed: laid
# out at its height like a divider, but dividing nothing until it is
# put down.
PROP_L_DIVIDER_PREVIEW = 'hb_l_divider_preview'
# A front told to be a style of its own rather than the room's. Unset
# is the ordinary case: the front follows whatever the room is set to,
# so changing the room still changes every front that has not been
# spoken for.
PROP_FRONT_STYLE = 'hb_front_style'
# Same idea for a door's panel (wood or one of the glass types). Unset
# follows the room's panel type.
PROP_FRONT_PANEL = 'hb_front_panel'
# A front's own pull (a handle file, NONE or CUSTOM). Unset follows the
# room's door pull, or its drawer pull on drawer fronts.
PROP_FRONT_PULL = 'hb_front_pull'
PROP_BASKET_W = 'hb_basket_width'
PROP_BASKET_H = 'hb_basket_height'
PROP_BASKET_D = 'hb_basket_depth'
PROP_CLEAT_LENGTH = 'hb_cleat_length'
PROP_CLEAT_X = 'hb_cleat_x'
PROP_CLEAT_HEIGHT = 'hb_cleat_height'
PROP_HOOK_QTY = 'hb_hook_qty'
PROP_HOOK_INSET = 'hb_hook_inset'
PROP_HOOK_INDEX = 'hb_hook_index'
PART_ROLE_ACCESSORY_BLOCK = 'CLOSET_ACCESSORY_BLOCK'
# The box a custom accessory is drawn as, and the name written on it.
PART_ROLE_CUSTOM_BOX = 'CLOSET_CUSTOM_ACCESSORY_BOX'
PART_ROLE_CUSTOM_LABEL = 'CLOSET_CUSTOM_ACCESSORY_LABEL'
CUSTOM_BOX_COLOR = (0.85, 0.85, 0.85, 1.0)
# A fixed shelf splits a bay top and bottom; a division splits one of
# those segments left and right. Both are bay structure rather than
# contents, so both live on the bay cage. A division carries the bottom
# of the segment it stands in ('hb_seg_bottom') and how far across the
# bay it stands ('hb_x_offset'), which is what lets a shelf put in or
# taken out underneath carry the divisions above it along with it.
PART_ROLE_DIVISION = 'CLOSET_DIVISION'
# Inserts. Fronts follow the prior library's half-overlay convention.
PART_ROLE_DOOR = 'CLOSET_DOOR_FRONT'
PART_ROLE_DRAWER_FRONT = 'CLOSET_DRAWER_FRONT'
PART_ROLE_DRAWER_BOX = 'CLOSET_DRAWER_BOX'
PART_ROLE_DRAWER_STRETCHER = 'CLOSET_DRAWER_STRETCHER'
PART_ROLE_CUBBY_DIVISION = 'CLOSET_CUBBY_DIVISION'
PART_ROLE_CUBBY_SHELF = 'CLOSET_CUBBY_SHELF'
# Slanted shoe shelves: a tilted shelf plus a purchased metal shoe fence.
PART_ROLE_SLANTED_SHELF = 'CLOSET_SLANTED_SHELF'
PART_ROLE_SHOE_FENCE = 'CLOSET_SHOE_FENCE'
# Double-sided island structure.
PART_ROLE_CENTER_BACK = 'CLOSET_CENTER_BACK'
# A back held in one opening, captured between the panels and shelves
# around it, rather than applied across the outside of the bay.
PART_ROLE_CAPTURED_BACK = 'CLOSET_CAPTURED_BACK'
# An opening's captured back cut Length-up (vertical grain); costing
# reads its height off Length when this is set.
PROP_BACK_LENGTH_UP = 'hb_back_length_up'
# Corner-clearance bridge parts (starter-root children, lazily created
# by _layout_bridge_parts). Driven by starter-root idprops so the types
# module stays hot-reloadable:
#   hb_bridge_left / hb_bridge_right       1 = top bridge shelf on that end
#   hb_bridge_w_left / hb_bridge_w_right   span (m) past the end panel
#   hb_bridge_bot_left / hb_bridge_bot_right  1 = bottom shelf (+ kick)
PART_ROLE_BRIDGE_SHELF = 'CLOSET_BRIDGE_SHELF'
# Opening insert configuration - what fills one opening. These live on
# the opening's typed settings group now (hb_closet_opening); the keys
# below are the storage the group replaced, kept so a file saved before
# the change can be carried over on open. See
# carry_over_opening_settings(). Nothing else should read or write them.
PROP_ADJ_SHELF_QTY = 'hb_adj_shelf_qty'
# A shelf someone put at a height of their own rather than one the
# opening dealt out. It is cut like any other shelf on clips and it
# machines like one, but the count does not own it: it is not dealt,
# not re-spaced, and not taken away when the count comes down.
PROP_SHELF_HELD = 'hb_shelf_held'
# A fixed shelf someone locked or dropped in (the reference's Lock Shelf part).
# Informational only: what Unlock Shelf goes by is the mark below.
PROP_SHELF_LOCKED = 'hb_shelf_locked'
# A fixed shelf the library builds as structure - a bay configuration's
# splits, a double hang's mid shelf, a cubby band's cap, the shelf over
# an insert accessory. The reference offered no Unlock on those. Any other fixed
# shelf (locked or dropped in, including ones in jobs saved before the
# mark existed) can be unlocked (is_unlockable_shelf).
PROP_CFG_SHELF = 'hb_cfg_shelf'


def is_unlockable_shelf(obj):
    """Whether Unlock Shelf may put this fixed shelf back on clips."""
    return (obj is not None
            and obj.get('hb_part_role') == PART_ROLE_FIXED_SHELF
            and obj.get('hb_l_index') is None
            and not obj.get('hb_preview')
            and not obj.get(PROP_DRAWER_CAP)
            and not obj.get(PROP_CFG_SHELF)
            and not obj.get(PROP_COLUMN_SHELF))
PROP_DRAWER_QTY = 'hb_drawer_qty'
PROP_ROLLOUT_QTY = 'hb_rollout_qty'
PROP_ROLLOUT_HEIGHT = 'hb_rollout_height'
# Written on a tray rather than on the opening: a tray can hold a
# height and a vertical location of its own while the rest of the stack
# keeps the height the opening sets and the spacing the stack works
# out. The resolved figures are written back on every recalculation, so
# a dialog opens on what is on screen rather than on a default.
PROP_TRAY_HEIGHT = 'hb_tray_height'
PROP_UNLOCK_TRAY_HEIGHT = 'hb_unlock_tray_height'
PROP_TRAY_Z = 'hb_tray_z'
PROP_UNLOCK_TRAY_Z = 'hb_unlock_tray_z'
# Slanted shoe shelves: quantity, vertical spacing, tilt angle (radians),
# and the metal fence color.
PROP_SLANT_QTY = 'hb_slant_qty'
PROP_SLANT_SPACING = 'hb_slant_spacing'
PROP_SLANT_ANGLE = 'hb_slant_angle'
PROP_SLANT_COLOR = 'hb_slant_color'
PROP_DRAWER_FRONT_HEIGHT = 'hb_drawer_front_height'
# Per-opening box-system override. Empty / 'DEFAULT' falls back to the
# scene-wide box selection; any other value forces this opening's boxes
# to that system (or turns them off with 'NONE').
PROP_DRAWER_BOX_OVERRIDE = 'hb_drawer_box_override'
# Per-drawer accessory: a fitted drawer jewelry tray, chosen by color.
# Stored on the drawer FRONT ('' = none). The tray size (and name) is
# derived from the drawer's inside width and depth; the resolved name is
# stamped back on the front as hb_jewelry_tray_name for reporting.
PROP_JEWELRY_TRAY = 'hb_jewelry_tray'
PROP_JEWELRY_TRAY_NAME = 'hb_jewelry_tray_name'
# What the layout last sized the drawer to, for picking a tray kit in
# the dialog: the bay's clear width and the drawer box length (meters,
# 0 = no box).
PROP_TRAY_BAY_W = 'hb_tray_bay_w'
PROP_TRAY_BOX_D = 'hb_tray_box_d'
# Per-front drawer-box overrides (on each drawer FRONT), matching the
# prior Drawer Options: a box-system override ('' / 'DEFAULT' defers to
# the opening/scene setting) and explicit box depth/height overrides
# (0 = use the system-calculated size). The layout also stamps the
# resolved box type, size tag, and opening height back on the front so
# the dialog can report the current drawer.
# Which way the grain runs on this one drawer front, set in Drawer
# Options. '' / 'DEFAULT' follows the room's Vertical Grain setting.
PROP_FRONT_GRAIN = 'hb_front_grain'
PROP_FRONT_BOX_OVERRIDE = 'hb_front_box_override'
PROP_BOX_DEPTH_OVERRIDE = 'hb_box_depth_override'
PROP_BOX_HEIGHT_OVERRIDE = 'hb_box_height_override'
PROP_BOX_TYPE_RESOLVED = 'hb_box_type'
PROP_BOX_SIZE_TAG = 'hb_box_size_tag'
# Why this drawer box is not a size that can be bought, carried on the
# box and on its front so the panels can read it without working it
# out again. Empty/absent means there is nothing to say.
PROP_BOX_WARNING = 'hb_box_warning'
# Why a front is not the style it was given, or cannot be ordered in it
# (fronts_closets.apply_style_to_front).
PROP_STYLE_WARNING = 'hb_style_warning'
PROP_OPEN_HEIGHT = 'hb_open_height'
# Marks the shelf a drawer bank carries on top of itself. It is a fixed
# shelf like any other, but it is placed by the bank rather than by
# what it was given, because only the bank knows where it stops.
PROP_DRAWER_CAP = 'hb_drawer_cap'
# Marks the fixed shelf a drawer bank not filling its opening put over
# itself to divide the opening, so the space above is an opening of its
# own. Once it stands, the bank fills the opening under it and its cap
# steps aside; resizing the bank moves this shelf with it.
PROP_DRAWER_SPLIT = 'hb_drawer_split'
# Marks a lock shelf that stands inside one opening rather than
# splitting the bay: the shelf a cubby band or a mid-shelf double hang
# puts in a column of a divided segment, cut to the column the way
# the reference's insert cut its shelf to the opening it was dropped in. It is
# not adopted as a splitter. PROP_CUBBY_BAND on it ('BOTTOM' / 'TOP')
# says the opening's cubby grid stands in the band it caps.
PROP_COLUMN_SHELF = 'hb_column_shelf'
PROP_CUBBY_BAND = 'hb_cubby_band'
# Marks a front that is cut with its length running UP it rather than
# across. Length is the grain axis - every nester places a grained part
# unrotated, so a part cut across its length reads its grain sideways -
# and a door's grain runs down the door. Standing the part up in its
# own frame leaves the door exactly where it was: only which side is
# called the length changes. Every door carries this (apply_door_open
# pivots lift-ups and tilt-outs from this frame), and so does a drawer
# front whose grain runs vertical. Its origin is then the TOP edge -
# read a front's bottom through front_bottom_z.
PROP_FRONT_LENGTH_UP = 'hb_front_length_up'
# Marks a single island's inset back (a bay-level captured back, built
# and laid out with the bay rather than switched on an opening).
PROP_ISLAND_INSET_BACK = 'hb_island_inset_back'
# On a bay-wide door (no opening cage of its own): the clear width it
# covers and the bay-local z of that clear space's floor.
PROP_COVER_WIDTH = 'hb_cover_w'
PROP_COVER_BOTTOM_Z = 'hb_cover_z'
# On an opening, set by every solve: 'OWN' when its door runs on over the
# openings above or below it, 'COVERED' when a neighbour's door covers it.
PROP_DOOR_SPAN = 'hb_door_span'
# On such a door, which hangs on the bay like a bay-wide one: 1, and the
# row of the opening it belongs to (its face is PROP_BAY_DOOR_SIDE).
PROP_SPAN_DOOR = 'hb_span_door'
PROP_SPAN_ROW = 'hb_span_row'


def _convert_legacy_pull_v(opening, op, door_v, rule, bottom_w,
                           height, half, v_tall, v_base):
    """Read a door pull figure typed before Tall was measured from the
    door bottom over to the same place on the door, once.

    The figure meant what the rule of the day made of it: on Tall a
    height off the floor, on Base down from the door top, on Upper up
    from its bottom - and Auto then chose by the old test (Upper once
    the door bottom reached the tall height, Tall while the tall height
    fit under a Base pull, else Base). The pull is held where that put
    it and the figure rewritten for the rule the door is on now."""
    old = str(op.door_pull_location or 'AUTO')
    if old == 'AUTO':
        if bottom_w >= v_tall:
            old = 'UPPER'
        elif (v_tall - bottom_w) + half <= height - v_base - half:
            old = 'TALL'
        else:
            old = 'BASE'
    if old == 'TALL':
        center = door_v - bottom_w + half
    elif old == 'BASE':
        center = height - door_v - half
    else:
        center = door_v + half
    new_v = (height - center - half) if rule == 'BASE' else (center - half)
    new_v = max(new_v, 0.0)
    if abs(new_v - door_v) > 1e-6:
        op.door_pull_vertical_location = new_v
    opening[PROP_PULL_V_FROM_BOTTOM] = 1
    return new_v


def door_pull_choice(front, op):
    """The pull location picked for a door: its opening's, or for a door
    across a whole bay the bay's. 'AUTO' when nothing holds one."""
    if op is not None:
        return str(op.door_pull_location or 'AUTO')
    bay = front.parent
    if (front.get('hb_bay_door') and bay is not None
            and bay.get(TAG_BAY_CAGE)):
        return str(bay.hb_closet_bay.door_pull_location or 'AUTO')
    return 'AUTO'


def door_pull_rule(front, opening, op, height):
    """(rule, bottom_w) for a door's pull: which of Base / Tall / Upper
    it is placed by, and the world height of the door's bottom edge.
    `height` is the door's height up its face (front_size)."""
    from ..face_frame import split_preview
    bottom_w = split_preview._world_matrix(front).translation.z
    if front.get(PROP_FRONT_LENGTH_UP):
        # A length-up front carries its origin at the top edge, so the
        # bottom is a door height below it.
        bottom_w -= height
    rule = door_pull_choice(front, op)
    if rule == 'AUTO':
        # Tested on the opening the door covers (its height off the
        # floor and its own height), as the reference version did, not
        # on the door with its overlays; a bay-wide door has no opening
        # and is read off itself.
        at_z, tall_h = bottom_w, height
        if opening is not None:
            try:
                at_z = split_preview._world_matrix(opening).translation.z
                tall_h = float(GeoNodeCage(opening).get_input('Dim Z')
                               or height)
            except Exception:
                at_z, tall_h = bottom_w, height
        if at_z > const.DOOR_PULL_UPPER_ABOVE:
            rule = 'UPPER'
        elif tall_h > const.DOOR_PULL_TALL_OVER:
            rule = 'TALL'
        else:
            rule = 'BASE'
    return rule, bottom_w


def pull_v_needs_reading(opening):
    """Whether an opening still holds a door pull figure typed the old
    way (read over on its next recalculation)."""
    op = getattr(opening, 'hb_closet_opening', None)
    return (op is not None and bool(op.unlock_door_pull_vertical)
            and not opening.get(PROP_PULL_V_FROM_BOTTOM))


def front_size(front):
    """(width across, height up) of a front, whichever way it is cut."""
    part = GeoNodeCutpart(front)
    length = part.get_input('Length')
    width = part.get_input('Width')
    if front.get(PROP_FRONT_LENGTH_UP):
        return width, length
    return length, width


def front_bottom_z(front):
    """Parent-frame z of a front's bottom edge. A front cut length-up
    has its origin at its TOP edge, so its height comes off it."""
    if front.get(PROP_FRONT_LENGTH_UP):
        return front.location.z - front_size(front)[1]
    return front.location.z
# Per-front idprops (on each drawer FRONT object). A drawer stack fills
# its opening: the fronts the stack owns share the remaining span
# equally. Typing a front's height hands that front its own
# (hb_unlock_front_height=1) so it holds while the others absorb the
# difference - the same padlock reading the bays use, where the flag
# that is set is the one the user pinned. hb_front_height is rewritten
# every recalc with the resolved height, so overlay labels always read
# the true value.
#
# These stay on the part as idprops rather than moving to a settings
# group: a group belongs to a cage - the run, a bay, an opening - and
# the parts under one are laid out by the solve, so the whole part layer
# stays hot-reloadable.
PROP_FRONT_HEIGHT = 'hb_front_height'
PROP_UNLOCK_FRONT_HEIGHT = 'hb_unlock_front_height'
# What the front actually stands at after the stack has shared the
# opening out - the labels and the clearance math read this one. It is
# kept apart from PROP_FRONT_HEIGHT so a pinned height rides out a
# squeeze: the solve narrows the front on screen but the height the
# user asked for stays put, and the bank comes back to it when the
# room comes back.
PROP_FRONT_HEIGHT_SOLVED = 'hb_front_height_solved'
# Heights a pasted drawer bank is owed, left on the opening until the
# fronts it describes have been built and can be handed them.
PROP_PASTED_FRONT_PINS = 'hb_pasted_front_pins'
# The jewelry trays a pasted drawer bank is owed, bottom drawer first,
# joined by '|' ('' for a drawer without one). Handed over and torn up
# the same way as the pins.
PROP_PASTED_FRONT_TRAYS = 'hb_pasted_front_trays'
# The name the flag was saved under before the padlocks were made to
# read one way across the library. Same meaning, so it carries straight
# across. See carry_over_front_locks().
OLD_PROP_FRONT_LOCKED = 'hb_front_locked'
# ''|'LEFT'|'RIGHT'|'DOUBLE'|'LIFT_UP'|'TILT_OUT'
PROP_DOOR_SWING = 'hb_door_swing'
# The flag a tilt-out hamper was held under before it became one of the
# fronts a swing can name. Kept so a file saved before the change can be
# carried over on open. See carry_over_hampers().
PROP_IS_HAMPER = 'hb_is_hamper'
# The catalog entry a hamper front draws its bags from, and how far
# under the top of the front the bag set's top (the model's origin)
# hangs (reference Hamper insert: door_height - 4").
HAMPER_ACCESSORY_KEY = 'TILT_OUT_HAMPER'
HAMPER_BAG_BELOW_TOP = inch(4.0)
# How many fronts each swing hangs. A tilt-out hamper is a single
# bottom-hinged front, so it counts the same as any other single.
FRONT_QTY_BY_SWING = {'LEFT': 1, 'RIGHT': 1, 'DOUBLE': 2,
                      'LIFT_UP': 1, 'TILT_OUT': 1}
# Bay-level doors span the WHOLE bay (all segments), parented to the bay
# cage; set from the bay menu. Mutually exclusive with opening doors on
# the same side (setting one clears the other). These live on the bay's
# typed settings group now (hb_closet_bay); the keys below are the
# storage the group replaced, kept so a file saved before the change can
# be carried over on open. See carry_over_bay_fronts().
PROP_BAY_DOOR_SWING = 'hb_bay_door_swing'
# Which face of the bay a bay-wide door hangs on; FRONT when unset.
PROP_BAY_DOOR_SIDE = 'hb_bay_door_side'


def bay_door_swing(bay_obj, side='FRONT'):
    """The bay-wide front's swing on one face of the bay ('' for none)."""
    bp = bay_obj.hb_closet_bay
    return bp.back_door_swing if side == 'BACK' else bp.door_swing


def _opening_rows(bay_obj, side):
    """{row: opening} for the rows of a bay a door can run across: the
    ones no division splits."""
    rows = {}
    for c in bay_obj.children:
        if (c.get(TAG_OPENING_CAGE)
                and c.get(PROP_OPENING_SIDE, 'FRONT') == side):
            rows.setdefault(int(c.get('hb_opening_index', 0)), []).append(c)
    return {k: v[0] for k, v in rows.items() if len(v) == 1}


def _door_reach(rows, row, step, count, taken=()):
    """The rows next to ``row`` a door there can run on over, going up
    (``step`` 1) or down (-1), ``count`` at most. Drawers are their own
    front, so it stops at them."""
    out = []
    while len(out) < count:
        row += step
        opening = rows.get(row)
        if (opening is None or row in taken
                or int(opening.hb_closet_opening.drawer_qty) > 0):
            break
        out.append(row)
    return out


def door_cover_room(opening):
    """(above, below): how many openings a door on this one could also
    cover each way."""
    bay = find_bay_cage(opening)
    if bay is None:
        return 0, 0
    rows = _opening_rows(bay, opening.get(PROP_OPENING_SIDE, 'FRONT'))
    row = int(opening.get('hb_opening_index', 0))
    if rows.get(row) is not opening:
        return 0, 0
    return (len(_door_reach(rows, row, 1, len(rows))),
            len(_door_reach(rows, row, -1, len(rows))))


def door_spans(bay_obj, side):
    """{row: [rows its door covers, bottom up]} for the openings on one
    face of a bay whose door runs on over their neighbours. The lower
    opening's door wins where two would cover the same one."""
    if bay_door_swing(bay_obj, side):
        return {}
    rows = _opening_rows(bay_obj, side)
    spans, taken = {}, set()
    for row in sorted(rows):
        op = rows[row].hb_closet_opening
        if (row in taken or op.door_swing in ('', 'TILT_OUT')
                or int(op.drawer_qty) > 0):
            continue
        cover = (_door_reach(rows, row, -1, op.door_cover_below, taken)[::-1]
                 + [row]
                 + _door_reach(rows, row, 1, op.door_cover_above, taken))
        if len(cover) > 1:
            spans[row] = cover
            taken.update(cover)
    return spans


def span_door_opening(door):
    """The opening a door over several openings belongs to, or None."""
    if not door.get(PROP_SPAN_DOOR) or door.parent is None:
        return None
    return _opening_rows(door.parent, door.get(
        PROP_BAY_DOOR_SIDE, 'FRONT')).get(int(door.get(PROP_SPAN_ROW, -1)))


PROP_BAY_IS_HAMPER = 'hb_bay_is_hamper'
PROP_CUBBY_COLS = 'hb_cubby_cols'
PROP_CUBBY_ROWS = 'hb_cubby_rows'
PROP_CUBBY_SETBACK = 'hb_cubby_setback'
# Opening idprop on double islands: which face the opening serves.
PROP_OPENING_SIDE = 'hb_opening_side'    # 'FRONT' (default) | 'BACK'

# Reentrance guards, same pattern as face_frame. Prop writes inside
# recalculate() (bay width redistribution) fire update callbacks that
# would otherwise recurse; the callbacks consult these sets and bail.
_RECALCULATING = set()
_DISTRIBUTING_WIDTHS = set()

# A batch that touches a run many times over - a preset that rewrites a
# dozen props, a paste that refills every opening, a room-wide sweep -
# would otherwise solve the run once per write. suspend_recalc() holds
# those requests, keeps one per run, and solves each of them once on the
# way out of the outermost block.
_RECALC_SUSPEND_DEPTH = 0
_PENDING_RECALC_NAMES = set()


@contextmanager
def suspend_recalc():
    """Hold every recalc asked for inside the block and run them once at
    the end, one per run. Nests: only leaving the outermost block solves
    anything. Runs are remembered by name rather than by object so a
    rebuild inside the block can't leave a stale pointer behind, and a
    run that has since been deleted is simply skipped."""
    global _RECALC_SUSPEND_DEPTH
    _RECALC_SUSPEND_DEPTH += 1
    try:
        yield
    finally:
        _RECALC_SUSPEND_DEPTH -= 1
        if _RECALC_SUSPEND_DEPTH == 0:
            pending = list(_PENDING_RECALC_NAMES)
            _PENDING_RECALC_NAMES.clear()
            for root_name in pending:
                root = bpy.data.objects.get(root_name)
                if root is None:
                    continue
                try:
                    recalculate_closet_starter(root)
                except Exception:
                    # One run failing to solve shouldn't strand the rest
                    # of the batch.
                    pass


def _apply_front_style(front_obj, is_drawer):
    """Apply a front's style: its own if it has been given one, and
    the room's if it has not.

    Best-effort - a missing module or selection leaves the front a
    slab rather than failing the recalc."""
    try:
        from . import fronts_closets
        own = front_obj.get(PROP_FRONT_STYLE) or None
        fronts_closets.apply_style_to_front(front_obj, is_drawer,
                                            style=own)
    except Exception:
        pass


def _remove_part_tree(obj):
    """Remove a part AND its descendants. bpy.data.objects.remove()
    re-homes a removed object's children to the world keeping their
    LOCAL transform, so deleting a front alone strands its pull near
    the scene origin. Any part that can carry children (fronts with
    pulls) must be removed through this."""
    for child in list(obj.children):
        _remove_part_tree(child)
    bpy.data.objects.remove(obj, do_unlink=True)


_BAY_CTOP_TOL = 1e-4


def bay_countertop_span(layout, first, last, pt):
    """Where a countertop over bays `first`..`last` of a solved layout
    goes, in run space: x0/x1 its ends, z the bays' top, depth the
    deepest of them, and per end whether a partition rises above it
    there (`left_wall` / `right_wall`) or it is the end of the run.

    At each end the top runs over the partition when that partition
    finishes at the bays' top - beside a lower bay or at the end of
    the run - and stops against it when it rises above, beside a
    taller bay. A turned-off end panel is not there to run over."""
    bays = layout['bays']
    panels = layout['panels']
    doubles = {d['junction']: d for d in layout.get('doubles', ())}
    top = bays[first]['z0'] + bays[first]['height']

    def rises(panel):
        return panel['z'] + panel['length'] > top + _BAY_CTOP_TOL

    # The partition on the left of the first bay is panels[first]
    # (a doubled junction's primary panel serves the right bay).
    lp = panels[first]
    left_wall = (not lp.get('hidden')) and rises(lp)
    x0 = bays[first]['x']
    if not lp.get('hidden') and not left_wall:
        x0 = lp['x']
    # On the right of the last bay: a doubled junction's second panel
    # serves it, otherwise the junction's own panel.
    junction = last + 1
    rp = doubles.get(junction) or panels[junction]
    right_hidden = bool(panels[junction].get('hidden'))
    right_wall = (not right_hidden) and rises(rp)
    x1 = bays[last]['x'] + bays[last]['width']
    if not right_hidden and not right_wall:
        x1 += pt
    return {
        'x0': x0, 'x1': x1, 'z': top,
        'depth': max(b['depth'] for b in bays[first:last + 1]),
        'left_wall': left_wall, 'right_wall': right_wall,
        'left_end': first == 0, 'right_end': last == len(bays) - 1,
    }


def bay_countertop_bays(layout, bay_i):
    """The bays a countertop dropped on bay `bay_i` covers: it and its
    neighbours either side standing on the floor at the same height,
    as (first, last). None when the bay hangs - a top belongs on bays
    that stand on the floor."""
    bays = layout['bays']
    b = bays[bay_i]
    top = b['z0'] + b['height']
    if not b['floor']:
        return None

    def same(k):
        o = bays[k]
        return o['floor'] and abs(o['z0'] + o['height'] - top) < 1e-3

    first = last = bay_i
    while first > 0 and same(first - 1):
        first -= 1
    while last < len(bays) - 1 and same(last + 1):
        last += 1
    return first, last


def bay_countertop_target(root, bay_obj):
    """(first, last, layout) for a countertop dropped on `bay_obj`, or
    None when it can't take one: a hanging bay, a bay already under a
    countertop of its own, or a bay up at the top of a run that has a
    countertop of its own - that one is the top to use there."""
    if root is None or bay_obj is None:
        return None
    bays = ClosetStarter(root)._sorted_bays()
    if bay_obj not in bays:
        return None
    layout = solve_starter_layout(root)
    rng = bay_countertop_bays(layout, bays.index(bay_obj))
    if rng is None:
        return None
    cls = WRAP_CLASS_REGISTRY.get(root.get('CLASS_NAME', ''))
    b = layout['bays'][rng[0]]
    if (cls is not None and cls.has_countertop
            and b['z0'] + b['height']
            > root.hb_closet_starter.height - 1e-3):
        return None
    first, last = rng
    names = {b.name for b in bays[first:last + 1]}
    index = {b.name: i for i, b in enumerate(bays)}
    for entry in root.hb_closet_starter.bay_countertops:
        i, j = index.get(entry.first_bay), index.get(entry.last_bay)
        if i is None or j is None:
            continue
        if names & {b.name for b in bays[min(i, j):max(i, j) + 1]}:
            return None
    return first, last, layout


def add_bay_countertop(root, bay_obj):
    """Put a countertop over the bay `bay_obj` and its same-height
    neighbours. An end against a taller partition is a wall end (a
    side splash, no overhang); an end at the run takes the run's
    finished end; an end beside a lower bay is exposed. Hands back the
    new entry, or None when the bay can't take a top."""
    import uuid
    target = bay_countertop_target(root, bay_obj)
    if target is None:
        return None
    first, last, layout = target
    sp = root.hb_closet_starter
    bays = ClosetStarter(root)._sorted_bays()
    span = bay_countertop_span(layout, first, last,
                               run_sizes(root).panel_thickness)
    with suspend_recalc():
        entry = sp.bay_countertops.add()
        entry.uid = uuid.uuid4().hex
        entry.first_bay = bays[first].name
        entry.last_bay = bays[last].name
        for side in ('left', 'right'):
            if span[side + '_wall']:
                finished = False
            elif span[side + '_end']:
                finished = (bool(getattr(sp, side + '_finished_end'))
                            and getattr(sp, side + '_side_wall_filler')
                            <= 0.0)
            else:
                finished = True
            setattr(entry, side + '_finished_end', finished)
    recalculate_closet_starter(root)
    return entry


def remove_bay_countertop(root, uid):
    """Take a countertop over some bays out, parts and all."""
    sp = root.hb_closet_starter
    for k, entry in enumerate(sp.bay_countertops):
        if entry.uid == uid:
            sp.bay_countertops.remove(k)
            break
    recalculate_closet_starter(root)


def bay_countertop_entry(obj):
    """(root, entry) for one of a countertop-over-bays' parts, else
    (None, None)."""
    uid = obj.get(PROP_BAY_CTOP) if obj is not None else None
    root = obj.parent if uid is not None else None
    if root is None:
        return None, None
    for entry in root.hb_closet_starter.bay_countertops:
        if entry.uid == uid:
            return root, entry
    return None, None


def bottom_cleat_span(layout, first, last, pt):
    """(x0, length, z0) of a support cleat under hanging bays
    `first`..`last`: under the bottom shelf, against the wall, and out
    to the outside of each end partition - except where that partition
    is shared with a bay reaching lower (a floor bay, or one hung
    lower), which runs on down past the cleat, so it stops at its
    face."""
    bays = layout['bays']
    panels = layout['panels']
    a, b = bays[first], bays[last]
    left_out, right_out = bottom_cleat_ends(layout, first, last)
    left = panels[first]
    right = panels[last + 1] if last + 1 < len(panels) else None
    x0 = min(left['x'], a['x']) if left_out else a['x']
    x1 = b['x'] + b['width']
    if right_out:
        x1 = max(x1, right['x'] + pt)
    # Under the bottom shelf: the bay's foot for a hanging bay, up on
    # the toe kick for a floor one.
    return x0, x1 - x0, a['z0'] + a.get('bottom_z', 0.0)


def bottom_cleat_ends(layout, first, last):
    """(left, right): whether a support cleat under bays
    `first`..`last` runs out under each end partition to its outside
    face. Such an end stands past the panel above it with nothing
    beside it, so it shows; an end stopped at a partition that runs on
    down past the cleat butts into it."""
    bays = layout['bays']
    panels = layout['panels']
    a = bays[first]

    def under_panel(panel, neighbor):
        if panel is None or panel.get('hidden'):
            return False
        return (neighbor is None or (not neighbor['floor']
                and neighbor['z0'] >= a['z0'] - 1e-4))

    left = panels[first]
    right = panels[last + 1] if last + 1 < len(panels) else None
    before = bays[first - 1] if first > 0 else None
    after = bays[last + 1] if last + 1 < len(bays) else None
    return under_panel(left, before), under_panel(right, after)


def bay_cleat_span(entry, layout, first, last, pt):
    """(x0, length, z0) of a support cleat entry: its bays' span
    (bottom_cleat_span) moved and cut by the entry's own Horizontal
    Location, Length and Vertical Location (reference Cleat prompts). The
    cleat stays inside the span it was laid out over."""
    x0, full, z0 = bottom_cleat_span(layout, first, last, pt)
    x = min(max(float(getattr(entry, 'x_offset', 0.0)), 0.0),
            max(full - inch(1.0), 0.0))
    length = float(getattr(entry, 'length', 0.0))
    room = full - x
    if length <= 0.0 or length > room:
        length = room
    return (x0 + x, max(length, inch(1.0)),
            z0 + float(getattr(entry, 'z_offset', 0.0)))


def bay_cleat_ends(entry, layout, first, last, pt):
    """bottom_cleat_ends for a support cleat entry: an end the entry's
    Horizontal Location or Length pulls in from its partition no
    longer runs out under it."""
    left, right = bottom_cleat_ends(layout, first, last)
    _x0, full, _z0 = bottom_cleat_span(layout, first, last, pt)
    x, length, _z = bay_cleat_span(entry, layout, first, last, pt)
    tol = inch(0.01)
    return (left and x - _x0 < tol,
            right and (x - _x0) + length > full - tol)


def _place_bottom_cleat(cleat, span, scene_props, ends=(False, False)):
    x0, length, z0 = span
    # Mirror Y hangs it down from the underside of the bottom shelf
    # rather than standing it up into the bay.
    cleat.location = (x0, 0.0, z0)
    part = GeoNodeCutpart(cleat)
    part.set_input('Mirror Y', True)
    part.set_input('Length', length)
    part.set_input('Width', const.CLEAT_WIDTH)
    part.set_input('Thickness', scene_props.shelf_thickness)
    # An end out past its end partition shows, so it is banded too;
    # W1 is the end at the cleat's origin (the left), W2 the far one.
    was = (cleat.get('hb_cleat_exposed_W1', 0),
           cleat.get('hb_cleat_exposed_W2', 0))
    cleat['hb_cleat_exposed_W1'] = 1 if ends[0] else 0
    cleat['hb_cleat_exposed_W2'] = 1 if ends[1] else 0
    if was != (cleat['hb_cleat_exposed_W1'], cleat['hb_cleat_exposed_W2']):
        from . import materials_closets
        materials_closets.refresh_banding(cleat)


def bay_cleat_bays(layout, bay_i):
    """(first, last) for a support cleat under bay `bay_i`, floor or
    hanging: it and its neighbours either side whose openings stand at
    the same height and are as tall (reference apply_cleat_as_bottom_support:
    neighbouring main openings within 0.1" in Dim Z and location)."""
    bays = layout['bays']
    b = bays[bay_i]
    tol = inch(0.1)

    def same(k):
        o = bays[k]
        return (bool(o['floor']) == bool(b['floor'])
                and abs((o['z0'] + o['interior_z'])
                        - (b['z0'] + b['interior_z'])) < tol
                and abs(o['interior_h'] - b['interior_h']) < tol)

    first = last = bay_i
    while first > 0 and same(first - 1):
        first -= 1
    while last < len(bays) - 1 and same(last + 1):
        last += 1
    return first, last


def bay_cleat_target(root, bay_obj):
    """(first, last, layout) for a support cleat dropped under
    `bay_obj`, or None when it can't take one: the run's Bottom Cleat
    already runs under it, or another support cleat already covers one
    of the bays."""
    if root is None or bay_obj is None:
        return None
    sp = root.hb_closet_starter
    bays = ClosetStarter(root)._sorted_bays()
    if bay_obj not in bays:
        return None
    layout = solve_starter_layout(root)
    # The run's Bottom Cleat runs under its hanging bays only.
    if (getattr(sp, 'bottom_cleat', False)
            and not layout['bays'][bays.index(bay_obj)]['floor']):
        return None
    rng = bay_cleat_bays(layout, bays.index(bay_obj))
    if rng is None:
        return None
    first, last = rng
    names = {b.name for b in bays[first:last + 1]}
    index = {b.name: i for i, b in enumerate(bays)}
    for entry in sp.bay_cleats:
        i, j = index.get(entry.first_bay), index.get(entry.last_bay)
        if i is None or j is None:
            continue
        if names & {b.name for b in bays[min(i, j):max(i, j) + 1]}:
            return None
    return first, last, layout


def add_bay_cleat(root, bay_obj):
    """Put a support cleat under the hanging bay `bay_obj` and its
    neighbours hung at the same height. Hands back the new entry, or
    None when the bay can't take one."""
    import uuid
    target = bay_cleat_target(root, bay_obj)
    if target is None:
        return None
    first, last, _layout = target
    bays = ClosetStarter(root)._sorted_bays()
    with suspend_recalc():
        entry = root.hb_closet_starter.bay_cleats.add()
        entry.uid = uuid.uuid4().hex
        entry.first_bay = bays[first].name
        entry.last_bay = bays[last].name
    recalculate_closet_starter(root)
    return entry


def remove_bay_cleat(root, uid):
    """Take a support cleat out from under its bays."""
    sp = root.hb_closet_starter
    for k, entry in enumerate(sp.bay_cleats):
        if entry.uid == uid:
            sp.bay_cleats.remove(k)
            break
    recalculate_closet_starter(root)


def solve_starter_layout(root):
    """The solved layout of a run as it stands, without writing it."""
    starter = _wrap_starter(root)
    if not isinstance(starter, ClosetStarter):
        starter = ClosetStarter(root)
    return solver.compute_layout(
        starter._spec_from_props(run_sizes(root)))


# ---------------------------------------------------------------------------
# The room's baseboard (scene.home_builder.base_board and its sizes). A
# notched baseboard stays on the wall, so the closet is built around it:
# partitions standing on the floor are notched at the bottom rear. A
# bottom shelf or cleat low enough to meet any baseboard is held clear
# of it, notched or not, as the reference version held it.
# ---------------------------------------------------------------------------

# A toe kick preset steps on 32mm and can read a hair over the inch size
# of a baseboard it is meant to match; treat that as matching.
BASEBOARD_HEIGHT_TOL = inch(0.125)


def room_baseboard():
    """(strips, clearance): the baseboard's strips back to front as
    (height, depth measured from the wall), and the room left around
    them. No strips when the room's baseboard is not notched around."""
    hb = getattr(bpy.context.scene, 'home_builder', None)
    if hb is None or getattr(hb, 'base_board', 'NONE') not in (
            'SINGLE_NOTCH', 'DOUBLE_NOTCH'):
        return [], 0.0
    strips = []
    h1, w1 = hb.base_board_height_1, hb.base_board_width_1
    if h1 > 0.0 and w1 > 0.0:
        strips.append((h1, w1))
        h2, w2 = hb.base_board_height_2, hb.base_board_width_2
        if hb.base_board == 'DOUBLE_NOTCH' and h2 > 0.0 and w2 > 0.0:
            strips.append((h2, w1 + w2))
    return strips, float(hb.base_board_route_clearance)


def _baseboard_to_clear(z):
    """(height, depth, clearance) of the baseboard a bottom shelf or
    cleat whose underside is at ``z`` is held clear of, or None when
    none of it reaches that high. Unlike the notches, this goes by the
    baseboard alone - whatever is to happen to it, notched round or
    taken off at install. The first strip is the board itself; on a
    double notch the quarter round in front of it is a second strip,
    reaching out to w1 + w2. Of the strips standing as high as ``z``
    the tallest and the deepest are cleared, so a shelf low enough to
    meet the quarter round is held off past it, not just past the
    board behind it. Single-strip baseboards clear their one strip as
    before."""
    hb = getattr(bpy.context.scene, 'home_builder', None)
    if hb is None or getattr(hb, 'base_board', 'NONE') == 'NONE':
        return None
    h1, w1 = hb.base_board_height_1, hb.base_board_width_1
    if h1 <= 0.0 or w1 <= 0.0:
        return None
    strips = [(h1, w1)]
    if hb.base_board == 'DOUBLE_NOTCH':
        h2, w2 = hb.base_board_height_2, hb.base_board_width_2
        if h2 > 0.0 and w2 > 0.0:
            strips.append((h2, w1 + w2))
    reach = [(h, d) for h, d in strips if h + BASEBOARD_HEIGHT_TOL >= z]
    if not reach:
        return None
    return (max(h for h, _d in reach), max(d for _h, d in reach),
            float(hb.base_board_route_clearance))


def baseboard_shelf_inset(z):
    """How far a shelf whose underside is at ``z`` has to stand off the
    wall to clear the baseboard, or 0."""
    board = _baseboard_to_clear(z)
    if board is None:
        return 0.0
    return board[1] + board[2]


def baseboard_cleat_raise(z):
    """How far a cleat whose underside is at ``z`` has to rise to clear
    the baseboard behind it, or 0."""
    board = _baseboard_to_clear(z)
    if board is None:
        return 0.0
    return max(board[0] - z + board[2], 0.0)


def _stamp_warning(obj, message):
    """Carry a design warning on the part it belongs to, and take it
    off again the moment the part fits, so what the panels find is
    only ever what is wrong now."""
    if message:
        obj[PROP_BOX_WARNING] = message
    elif PROP_BOX_WARNING in obj:
        del obj[PROP_BOX_WARNING]


def split_warnings(text):
    """The separate warnings in a stamp. Several verdicts on one part
    are joined with "; ", but a single verdict can carry "; " itself
    ("... needs 39" of height; this opening is 38.3""), so only a "; "
    that starts a new sentence (a capital or a digit) separates two."""
    import re
    return [t for t in re.split(r'; (?=[A-Z0-9])', str(text or '')) if t]


def _door_size_warning(width, height, hinge, opening_w=0.0):
    """Why this door is past the size limits, or '' when it is
    not. A swing door runs up to 24 5/8" wide by 84" tall; a lift-up
    lies on its side and takes the same limits the other way around,
    and its hardware will not work a door shorter than 11 1/4". A
    tilt-out hamper is checked against the opening it fills rather
    than its front: the frame and bags behind it come no narrower than
    18". More than one limit can be broken at once; every
    broken one is said. The warning rides the door itself, so it names
    the dimension plainly rather than in the prior library's list-speak
    ("Room has door width that...")."""
    msgs = []
    if hinge == 'BOTTOM':
        if 0.0 < opening_w < const.HAMPER_MIN_WIDTH - 0.0005:
            msgs.append("Tilt Out Hamper needs an opening at least 18 "
                        "Inches wide; this one is %s" % _in_str(opening_w))
    elif hinge == 'TOP':
        if height < const.LIFT_UP_MIN_HEIGHT:
            msgs.append(DL.LIFT_UP + " Height must be at least "
                        "11 1/4 Inches")
        if width > const.DOOR_MAX_LONG:
            msgs.append("Door Width exceeds 84 Inches")
        if height > const.DOOR_MAX_NARROW:
            msgs.append("Door Height exceeds 24 5/8 Inches")
    elif hinge in ('LEFT', 'RIGHT'):
        if width > const.DOOR_MAX_NARROW:
            msgs.append("Door Width exceeds 24 5/8 Inches")
        if height > const.DOOR_MAX_LONG:
            msgs.append("Door Height exceeds 84 Inches")
    return "; ".join(msgs)


def _set_part_hidden(obj, hidden):
    obj.hide_viewport = hidden
    obj.hide_render = hidden


def _hang_rail_cover_z(rail_z, shelf_thickness):
    """Bottom of a rail cover, given the bottom of the rail it covers.
    The cover's top sits an inch below the underside of the shelf the
    rail drops from, which leaves it standing a little proud of the
    rail at both ends - it wraps the claw rather than sitting beside
    it."""
    return (rail_z + const.HANG_RAIL_DROP - shelf_thickness
            - const.HANG_RAIL_COVER_TOP_OFFSET
            - const.HANG_RAIL_COVER_WIDTH)


def _one_hang_rail_height(obj, sp, low_top):
    """The run's one rail height when Use One Hang Rail Height is on.

    The reference (update_one_hang_rail_height) put the rail at the lowest opening
    top less the rail drop every time its dialog changed. Here that
    figure is taken whenever the lowest top moves (a bay or run height
    changed) or no height is set yet. A height typed into the dialog
    holds for that dialog session ('hb_rail_typed', cleared when the
    run's dialogs open), and a typed height also holds while no height
    changes - so a rail set by hand is not thrown away by an unrelated
    edit. The figure is written to storage directly so it is not taken
    for a typed one."""
    auto = low_top - const.HANG_RAIL_DROP
    prev = obj.get('hb_rail_low_top')
    moved = prev is not None and abs(float(prev) - low_top) > 1e-6
    if (sp.hang_rail_height_location <= 0.0
            or (moved and not obj.get('hb_rail_typed'))):
        sp['hang_rail_height_location'] = auto
    obj['hb_rail_low_top'] = low_top
    return sp.hang_rail_height_location


# Every surface and edge slot on a cutpart. A purchased metal rail is one
# material all the way round, so it fills all six rather than taking a
# separate banding.
_CUTPART_MATERIAL_SOCKETS = ('Top Surface', 'Bottom Surface',
                             'Edge W1', 'Edge W2', 'Edge L1', 'Edge L2')


def _set_fence_finish(fpart, mat):
    """Put one metal finish on every slot of a shoe fence."""
    for socket in _CUTPART_MATERIAL_SOCKETS:
        try:
            fpart.set_input(socket, mat)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Drawer jewelry trays (a fitted, purchased drawer accessory). Two
# families: fabric-lined trays in seven colors sized S/M/L/XL by the
# drawer's inside width, and contour trays in three colors sized by
# inside width and depth. The tray is bought as-is - the library records
# the color and derives the size/name; downstream reads the name.
# ---------------------------------------------------------------------------
JEWELRY_TRAY_FABRIC = ('Brown', 'Black', 'Navy Blue', 'Pearl', 'Silver',
                       'Burgundy', 'Green')
JEWELRY_TRAY_CONTOUR = ('Oyster', 'Pewter', 'Winter')
# Enum rows for the accessory dialog: 'None' plus every color.
JEWELRY_TRAY_COLOR_ITEMS = (
    [('NONE', "None", "No jewelry tray")]
    + [(c, c, c) for c in (JEWELRY_TRAY_FABRIC + JEWELRY_TRAY_CONTOUR)])

# Metal shoe-fence finishes (enum rows for the slanted-shelf dialog).
# These are material names, matched exactly on append, so each one has to
# read the way it is spelled in the accessory finishes blend - the
# polished finish is the same 'Polished Chrome' the pulls and the hang
# rods already use.
SHOE_FENCE_COLORS = ('Black', 'Polished Chrome', 'Slate Graphite',
                     'Matte Nickel', 'Matte Aluminum', 'Matte Gold')
SHOE_FENCE_COLOR_ITEMS = [(c, c, c) for c in SHOE_FENCE_COLORS]
# Colors saved under an earlier spelling, mapped onto the material that
# carries that finish now, so a shelf stack built before the rename keeps
# the finish it was given.
SHOE_FENCE_COLOR_ALIASES = {'Chrome': 'Polished Chrome',
                            # A host fence line sold in "Slate" draws in
                            # the slate the finishes blend carries.
                            'Slate': 'Slate Graphite'}


def shoe_fence_color(saved):
    """A saved fence color resolved to a current enum row. Anything
    unrecognized falls back to the first row rather than failing an enum
    assignment."""
    if not saved:
        return SHOE_FENCE_COLORS[0]
    saved = SHOE_FENCE_COLOR_ALIASES.get(saved, saved)
    return saved if saved in SHOE_FENCE_COLORS else SHOE_FENCE_COLORS[0]


def shoe_fence_material(saved):
    """Metal finish material for a shoe fence. None when the finishes
    blend has no such material - the fence then keeps the closet look
    rather than losing its surfaces."""
    from . import pulls_closets
    return pulls_closets.load_finish_material(shoe_fence_color(saved))


def drawer_inside_width(front_width, box_type):
    """Inside (usable) width of a drawer given its front width and the
    resolved box system, matching the prior library's tray-fit math:
    a 5/16" overlay each side plus a box-system side allowance."""
    overlay = inch(0.3125) * 2
    if box_type in ('AVANTECH', 'AVANTECH_ILL'):
        return front_width - overlay - inch(1.0) * 2
    if box_type == 'METABOX':
        return front_width - overlay - millimeter(31)
    if box_type == 'WOOD':
        return front_width - overlay - inch(0.327) * 2
    return 0.0


def contour_tray_size(bay_width, box_depth):
    """('24 x 16' style size, '') for a contour tray kit, or ('', why)
    when no kit fits. The kit width follows the bay: 24" kits for bays
    24" wide or narrower, 36" kits for wider bays. The kit depth
    follows the drawer box length: 16" kits for 270mm and 350mm boxes,
    20" kits for 400mm, 450mm and 500mm boxes, and nothing for a
    shorter or longer box (or no box at all)."""
    depth_mm = round(box_depth / millimeter(1)) if box_depth > 0.0 else 0
    if depth_mm <= 0:
        return '', "Contour jewelry tray needs a drawer box"
    if depth_mm < 270:
        return '', ("No contour jewelry tray fits a %dmm drawer box"
                    % depth_mm)
    if depth_mm <= 350:
        kit_d = '16'
    elif depth_mm <= 500:
        kit_d = '20'
    else:
        return '', ("No contour jewelry tray fits a %dmm drawer box "
                    "(500mm deepest)" % depth_mm)
    kit_w = '24' if bay_width <= inch(24.0) + inch(0.001) else '36'
    return "%s x %s" % (kit_w, kit_d), ''


def jewelry_tray_name(color, inside_width, depth, bay_width=0.0,
                      box_depth=0.0):
    """Resolved tray name for a color and drawer size (meters), or ''
    when the drawer is out of range for that tray. Fabric trays are
    banded by the drawer's inside width; contour tray kits by the bay
    width and the drawer box length (contour_tray_size)."""
    if not color or color == 'NONE':
        return ''
    if color in JEWELRY_TRAY_CONTOUR:
        size, _why = contour_tray_size(bay_width, box_depth)
        return "%s Contour Jewelry Tray %s" % (size, color) if size else ''
    if color in JEWELRY_TRAY_FABRIC:
        size = ''
        if inch(12.0) <= inside_width < inch(16.0):
            size = 'S'
        elif inch(16.0) <= inside_width < inch(24.0):
            size = 'M'
        elif inch(24.0) <= inside_width < inch(30.0):
            size = 'L'
        elif inch(30.0) <= inside_width <= inch(36.875):
            size = 'XL'
        return "%s Drawer Jewelry Tray %s" % (size, color) if size else ''
    return ''


def target_inside_width_for_tray(color, inside_width, depth):
    """The inside width (meters) the drawer should have so the chosen
    tray fits, or the current width when it already fits. Fabric trays
    need 12"-36.875". A contour kit fits any bay width (its depth is
    what can rule it out), so a width change never helps one."""
    if color in JEWELRY_TRAY_FABRIC:
        if inside_width < inch(12.0):
            return inch(14.0)
        if inside_width > inch(36.875):
            return inch(33.0)
    return inside_width


def resize_for_jewelry_tray(front):
    """Grow or shrink the drawer's bay so the assigned jewelry tray fits,
    mirroring the prior library's fit-the-opening behavior: a single-bay
    closet grows overall, a multi-bay closet resizes just this bay (the
    others redistribute). Returns True when a resize was applied."""
    color = front.get(PROP_JEWELRY_TRAY, '')
    if not color or color == 'NONE':
        return False
    inside_w = float(front.get('hb_inside_w', 0.0))
    depth = float(front.get('hb_open_depth', 0.0))
    if inside_w <= 0.0:
        return False
    target = target_inside_width_for_tray(color, inside_w, depth)
    if abs(target - inside_w) < inch(0.05):
        return False
    bay = find_bay_cage(front)
    root = find_starter_root(front)
    if bay is None or root is None:
        return False
    # inside width and bay width differ by a constant (panels + overlays
    # + box side), so the bay width that yields the target inside width is
    # a simple shift.
    actual_bay_w = GeoNodeCage(bay).get_input('Dim X')
    target_bay_w = target + (actual_bay_w - inside_w)
    bays = [c for c in root.children if c.get(TAG_BAY_CAGE)]
    if len(bays) <= 1:
        sp = root.hb_closet_starter
        sp.width = sp.width + (target_bay_w - actual_bay_w)
    else:
        bay.hb_closet_bay.width = target_bay_w  # setter locks + relays out
    return True


# ---------------------------------------------------------------------------
# Cage classes
# ---------------------------------------------------------------------------
class ClosetBay(GeoNodeCage):
    """Bay cage: one section between two vertical panels. Carries the
    per-bay overrides (width/height/depth/floor_mounted) on
    obj.hb_closet_bay; its parts live in bay-local coordinates."""

    def create(self, name="Bay"):
        super().create(name)
        self.obj[TAG_BAY_CAGE] = True
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_bay_commands'
        self.set_input('Mirror Y', True)


class ClosetOpening(GeoNodeCage):
    """Opening cage: the interior volume of a bay between the fixed top
    and bottom shelves. User-added interior parts (shelves, rods) parent
    here and are laid out in opening-local coordinates."""

    def create(self, name="Opening"):
        super().create(name)
        self.obj[TAG_OPENING_CAGE] = True
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_opening_commands'
        self.set_input('Mirror Y', True)


class ClosetRod(GeoNodeObject):
    """Hang rod. Uses the rod node group carried over from the prior
    library (round/oval profile with end cups); Dim X is the rod
    length along local +X."""

    def create(self, name="Closet Rod"):
        super().create('GeoNodeClosetRod', name)
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        self.set_input('Radius', const.ROD_RADIUS)
        self.set_input('Cup Depth', const.ROD_CUP_DEPTH)
        self.set_input('Cup Depth 2', const.ROD_CUP_DEPTH_2)
        # Profile/finish are (re)written from the scene rod options on
        # every recalc - this is just the creation default.
        self.set_input('Is Oval', True)


# ---------------------------------------------------------------------------
# Interior part builders (module-level: operators call these directly)
# ---------------------------------------------------------------------------
def add_fixed_shelf(opening_obj, z_offset, anchor_top=False,
                    role=PART_ROLE_FIXED_SHELF, cleat=False):
    """Create a shelf part under an opening. Position/size are written by
    the next recalculate(); only static orientation is set here."""
    shelf = CabinetPart()
    shelf.create('Fixed Shelf' if role == PART_ROLE_FIXED_SHELF
                 else 'Adjustable Shelf')
    shelf.obj.parent = opening_obj
    shelf.obj['hb_part_role'] = role
    shelf.obj['hb_z_offset'] = float(z_offset)
    shelf.obj['hb_anchor_top'] = 1 if anchor_top else 0
    shelf.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
    shelf.set_input('Mirror Y', True)
    if cleat:
        add_shelf_cleat(shelf.obj)
    return shelf.obj


def add_shelf_cleat(shelf_obj):
    """Create the cleat that stiffens the wall behind a shelf. It rides
    under the shelf as a child, so it keeps its place when the shelf
    moves and it goes when the shelf goes."""
    cleat = CabinetPart()
    cleat.create('Cleat')
    cleat.obj.parent = shelf_obj
    cleat.obj['hb_part_role'] = PART_ROLE_CLEAT
    cleat.obj.rotation_euler.x = math.radians(90)
    shelf_obj['hb_shelf_cleat'] = 1
    return cleat.obj


def add_opening_shelf(opening_obj, z_offset):
    """Create a shelf on clips at a height of its own.

    It is cut and drilled like the shelves an opening deals out, but it
    stands where it was put instead of being re-spaced with them, and
    it does not divide the opening the way a fixed shelf does - which
    is how the prior library's dropped shelf behaved."""
    shelf = add_fixed_shelf(opening_obj, z_offset,
                            role=PART_ROLE_ADJ_SHELF)
    shelf[PROP_SHELF_HELD] = 1
    return shelf


# A cleat dropped into an opening can be cut short, made wider and set
# along the opening, as the reference's Cleat prompts allowed (Length, Width,
# Horizontal Location). Unset, it spans the opening at the standard
# width.
PROP_CLEAT_LENGTH = 'hb_cleat_length'
PROP_CLEAT_WIDTH = 'hb_cleat_width'
PROP_CLEAT_X = 'hb_cleat_x'


def opening_cleat_values(cleat, width):
    """(length, width, x) a cleat dropped into an opening is cut and set
    at in an opening `width` wide."""
    c_len = float(cleat.get(PROP_CLEAT_LENGTH, 0.0) or 0.0)
    length = width if c_len <= 0.0 else min(c_len, width)
    c_w = float(cleat.get(PROP_CLEAT_WIDTH, 0.0) or 0.0)
    if c_w <= 0.0:
        c_w = const.CLEAT_WIDTH
    x = max(0.0, min(float(cleat.get(PROP_CLEAT_X, 0.0) or 0.0),
                     width - length))
    return length, c_w, x


def add_opening_cleat(opening_obj, z_offset, anchor_top=False):
    """Create a cleat that spans an opening at a height.

    It is the same part a bay carries across its back, put in one
    opening instead: the next recalculate() gives it the opening's
    width and stands it against the rear, so it keeps spanning as the
    opening is resized. Anchored to the top it hangs down from there
    rather than standing up from the height it was given."""
    cleat = CabinetPart()
    cleat.create('Cleat')
    cleat.obj.parent = opening_obj
    cleat.obj['hb_part_role'] = PART_ROLE_CLEAT
    cleat.obj['hb_z_offset'] = float(z_offset)
    cleat.obj['hb_anchor_top'] = 1 if anchor_top else 0
    cleat.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
    cleat.obj.rotation_euler.x = math.radians(90)
    return cleat.obj


def add_rod(opening_obj, z_offset):
    """Create a hang rod under an opening, anchored to the opening top so
    it keeps its hang height when the bay grows."""
    rod = ClosetRod()
    rod.create()
    rod.obj.parent = opening_obj
    rod.obj['hb_part_role'] = PART_ROLE_ROD
    rod.obj['hb_z_offset'] = float(z_offset)
    rod.obj['hb_anchor_top'] = 1
    return rod.obj


# A rod dropped on a bare wall rather than into an opening: a free rod
# at the length the reference version gave one (drop_closet_rod: 25" on the
# wall, Dim Y 0 and its From Rear / From Front set to 0, so it lands on
# the wall face). No opening works it out, so it keeps the length and
# the place it was given; its own dialog (hb_closets.wall_rod_prompts)
# sets its distance off the wall and its hangers, kept on the rod.
PROP_WALL_ROD = 'hb_wall_rod'
WALL_ROD_LENGTH = inch(25.0)
PROP_WALL_ROD_SET_FROM_FRONT = 'hb_rod_set_from_front'
PROP_WALL_ROD_FROM_FRONT = 'hb_rod_from_front'
PROP_WALL_ROD_FROM_REAR = 'hb_rod_from_rear'
PROP_WALL_ROD_REMOVE_HANGERS = 'hb_remove_hangers'


def add_wall_rod(wall_obj, preview=False):
    """Create a loose rod on a wall. Placed by the caller in the wall's
    local frame; layout_wall_rod dresses it. A placement preview is
    flagged before it is dressed, so it never grows hangers."""
    rod = ClosetRod()
    rod.create()
    rod.obj.parent = wall_obj
    rod.obj['hb_part_role'] = PART_ROLE_ROD
    rod.obj[PROP_WALL_ROD] = 1
    rod.obj[PROP_WALL_ROD_SET_FROM_FRONT] = 0
    rod.obj[PROP_WALL_ROD_FROM_FRONT] = 0.0
    rod.obj[PROP_WALL_ROD_FROM_REAR] = 0.0
    rod.obj[PROP_WALL_ROD_REMOVE_HANGERS] = 0
    if preview:
        rod.obj['hb_preview'] = 1
    GeoNodeObject(rod.obj).set_input('Dim X', WALL_ROD_LENGTH)
    layout_wall_rod(rod.obj)
    return rod.obj


def layout_wall_rod(rod_obj, allow_hangers=True):
    """Profile, finish and hangers for a loose wall rod, from the room's
    rod options the way an opening's rod takes them. A corner unit's
    rods take theirs the same way, leaving the hangers off when the
    unit is set to Remove Hangers (allow_hangers False).

    A loose wall rod also stands off the wall by its own From Rear (or
    From Front - a wall rod has no depth, so both measure off the wall
    face, reference Closet_Rod_Part with Dim Y 0) and takes its own Remove
    Hangers. A rod saved before it carried those figures keeps the
    place it stands at."""
    rod_geo = GeoNodeObject(rod_obj)
    if rod_obj.get(PROP_WALL_ROD):
        if PROP_WALL_ROD_FROM_REAR in rod_obj:
            key = (PROP_WALL_ROD_FROM_FRONT
                   if rod_obj.get(PROP_WALL_ROD_SET_FROM_FRONT)
                   else PROP_WALL_ROD_FROM_REAR)
            # The rod's origin is its centreline, so - as an opening's
            # rod is held off its back - it is kept at least a radius
            # off the wall: at 0 it stands against the wall face rather
            # than half inside it.
            rod_obj.location.y = -max(
                float(rod_obj.get(key, 0.0) or 0.0), const.ROD_RADIUS)
        if rod_obj.get(PROP_WALL_ROD_REMOVE_HANGERS):
            allow_hangers = False
    props = bpy.context.scene.hb_closets
    rod_geo.set_input(
        'Is Oval', getattr(props, 'closet_rod_type', 'OVAL') == 'OVAL')
    try:
        from . import pulls_closets
        rod_mat = pulls_closets.load_finish_material(
            getattr(props, 'closet_rod_finish', 'Polished Chrome'))
        if rod_mat is not None:
            rod_geo.set_input('Material', rod_mat)
        pulls_closets.reconcile_rod_hangers(
            rod_obj, float(rod_geo.get_input('Dim X') or 0.0),
            allow=allow_hangers)
    except Exception:
        pass


# The loose parts, and the size and stance each one starts at away
# from an opening. Dropped on its own a part is not worked out by
# anything afterwards, so what it arrives as is all the help there is -
# a cleat should arrive lying like a cleat and a back standing like a
# back, rather than every one of them arriving as the same flat
# rectangle to be turned by hand. The figures are the ones the prior
# library cut these at.
#   (label, length, width, thickness, upright)
LOOSE_PARTS = {
    'MISC': ("Misc Part", inch(30), inch(18), inch(0.75), False),
    'BACK': ("Back", inch(30), inch(18), const.APPLIED_BACK_THICKNESS,
             True),
    'CLEAT': ("Cleat", inch(30), const.CLEAT_WIDTH,
              const.SHELF_THICKNESS, True),
    'SHELF': ("Shelf", inch(30), inch(14), const.SHELF_THICKNESS,
              False),
    'L_SHELF': ("L Shelf", const.L_SHELF_SIZE, const.L_SHELF_SIZE,
                const.SHELF_THICKNESS, False),
}

# The loose parts that have somewhere to belong. Dropped into an
# opening each of these takes that opening's size rather than the size
# it was cut at, and goes on taking it as the opening is resized. A
# misc part is not among them on purpose: it is the one part nothing
# works out for the person, and the prior library left it alone in an
# opening too.
FITTED_LOOSE_PARTS = ('BACK', 'CLEAT', 'SHELF')


def add_misc_part(name='Misc Part', kind='MISC'):
    """Create a part the library does not size and does not place.

    It stands on its own rather than inside an opening, so no recalc
    ever reaches it: it is the size it was cut and it stays where it
    was put until the person moves it. Starts at the size and the
    stance most of that kind want, which the person then changes.
    """
    label, length, width, thickness, upright = LOOSE_PARTS.get(
        kind, LOOSE_PARTS['MISC'])
    part = CabinetPart()
    part.create(name if name != 'Misc Part' else label)
    part.obj['hb_part_role'] = PART_ROLE_MISC
    part.obj['hb_loose_kind'] = kind
    part.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
    part.set_input('Length', length)
    part.set_input('Width', width)
    part.set_input('Thickness', thickness)
    part.set_input('Mirror Y', True)
    if upright:
        # Stood on its long edge, the way it is fixed - a back against
        # the wall, a cleat along it.
        part.obj.rotation_euler.x = math.radians(90)
    if kind == L_SHELF_KIND:
        part.add_part_modifier('CPM_CORNERNOTCH', 'L Notch')
        part.add_part_modifier('CPM_RADIUSNOTCH', 'L Radius')
        part.obj[PROP_LOOSE_L_LEFT] = const.DEFAULT_DEPTH
        part.obj[PROP_LOOSE_L_RIGHT] = const.DEFAULT_DEPTH
        part.obj[PROP_LOOSE_L_ROUND] = True
        part.obj[PROP_LOOSE_L_RADIUS] = const.L_CORNER_RADIUS
        layout_loose_l_shelf(part.obj)
    return part.obj


# A loose L shelf: the corner shelf of an L unit as a part of its own,
# for a corner that has no unit under it. Its back corner is the
# part's origin and its two wings run out along the walls from there;
# each wing's depth, and whether the inside front corner is cut square
# or rounded, are the part's own settings.
L_SHELF_KIND = 'L_SHELF'
PROP_LOOSE_L_LEFT = 'hb_loose_l_left_depth'
PROP_LOOSE_L_RIGHT = 'hb_loose_l_right_depth'
PROP_LOOSE_L_ROUND = 'hb_loose_l_round'
PROP_LOOSE_L_RADIUS = 'hb_loose_l_radius'


def is_loose_l_shelf(obj):
    return (obj is not None
            and obj.get('hb_part_role') == PART_ROLE_MISC
            and obj.get('hb_loose_kind') == L_SHELF_KIND)


def layout_loose_l_shelf(obj):
    """Cut a loose L shelf's inside front corner from its settings.

    The part's Length runs along the back wall and its Width along the
    side wall. The side wall wing is the left depth wide and the back
    wall wing the right depth deep, so the cut takes what is left of
    each. A wing as deep as the part leaves nothing to cut, and the
    shelf is then the plain rectangle. The corner is rounded when asked
    for and when the radius fits with a flat left on each wing's front
    edge; otherwise it is cut square."""
    part = GeoNodeCutpart(obj)
    length = float(part.get_input('Length'))
    width = float(part.get_input('Width'))
    thickness = float(part.get_input('Thickness'))
    left = float(obj.get(PROP_LOOSE_L_LEFT, const.DEFAULT_DEPTH))
    right = float(obj.get(PROP_LOOSE_L_RIGHT, const.DEFAULT_DEPTH))
    cut_x = length - left
    cut_y = width - right
    has_cut = cut_x > 0.001 and cut_y > 0.001
    rad = min(float(obj.get(PROP_LOOSE_L_RADIUS, const.L_CORNER_RADIUS)),
              cut_x - const.L_CORNER_MIN_FLAT,
              cut_y - const.L_CORNER_MIN_FLAT)
    round_it = (has_cut and bool(obj.get(PROP_LOOSE_L_ROUND, True))
                and rad >= const.L_CORNER_RADIUS_MIN)
    notch = obj.modifiers.get('L Notch')
    if notch is not None:
        cpm = CabinetPartModifier(obj)
        cpm.mod = notch
        cpm.set_input('X', max(cut_x, 0.001))
        cpm.set_input('Y', max(cut_y, 0.001))
        cpm.set_input('Route Depth', thickness + 0.001)
        cpm.set_input('Flip X', True)
        cpm.set_input('Flip Y', True)
        notch.show_viewport = has_cut and not round_it
        notch.show_render = has_cut and not round_it
    lrad = obj.modifiers.get('L Radius')
    if lrad is not None:
        cpm = CabinetPartModifier(obj)
        cpm.mod = lrad
        cpm.set_input('X', max(cut_x, 0.001))
        cpm.set_input('Y', max(cut_y, 0.001))
        cpm.set_input('Route Depth', thickness + 0.001)
        cpm.set_input('Radius', max(rad, 0.0))
        cpm.set_input('Resolution', const.L_CORNER_RADIUS_SEGMENTS)
        cpm.set_input('Turn On', True)
        cpm.set_input('Flip X', True)
        cpm.set_input('Flip Y', False)
        lrad.show_viewport = round_it
        lrad.show_render = round_it


# A slab countertop: the 1 1/8" laminate top as a part of its own,
# set on a closet or a run of cabinets, or put down anywhere. It is a
# loose part to everything that prices and lists parts (its own kind),
# carries its settings on the object, and lays its splashes out
# whenever they change - nothing else ever re-runs it.
SLAB_KIND = 'COUNTERTOP'
# How far the slab has been moved left to make room for its left
# overhang, so a changed overhang moves it by the difference only.
PROP_SLAB_LEFT_SHIFT = 'hb_slab_left_shift'
PROP_SLAB_SLOT = 'hb_slab_slot'
# A slab set on base cabinets takes the countertop Options' thickness
# when placed; one with none follows the room's countertop thickness.
PROP_SLAB_THICKNESS = 'hb_slab_thickness'
SLAB_SPLASH_THICKNESS = inch(0.75)
# How far an end that meets a wall runs on past its face, to be scribed
# to it (+ "left" / "right"). The splashes stop at the wall's face.
PROP_SLAB_SCRIBE = 'hb_slab_scribe_'
# The laminate a slab was given of its own, worn while the countertop
# Options leave each top the material picked for it.
PROP_SLAB_MATERIAL = 'hb_slab_material'
# A built-up slab's own strip sizes, as its dialog and card list them.
SLAB_BUILDUP_FIELDS = (
    ('buildup_front', "Front Build-Up"),
    ('buildup_middle', "Middle Build-Up"),
    ('buildup_back', "Back Build-Up"),
    ('buildup_clearance', "Build-Up Clearance"),
)


def is_slab_countertop(obj):
    return (obj is not None
            and obj.get('hb_part_role') == PART_ROLE_MISC
            and obj.get('hb_loose_kind') == SLAB_KIND)


def add_slab_countertop(name="Slab Countertop"):
    """Create a slab countertop standing on its own, at its starting
    size. The caller places it; layout_slab_countertop draws it."""
    part = CabinetPart()
    part.create(name)
    obj = part.obj
    obj['hb_part_role'] = PART_ROLE_MISC
    obj['hb_loose_kind'] = SLAB_KIND
    obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
    obj[PROP_SLAB_LEFT_SHIFT] = 0.0
    part.set_input('Mirror Y', True)
    layout_slab_countertop(obj)
    return obj


def layout_slab_countertop(obj):
    """Size a slab countertop and its splashes from its settings.

    The top's origin is the back left corner of its underside, the way
    a run's own top is drawn, and it reaches forward from there: the
    covered width plus the end overhangs across, the covered depth plus
    the front overhang forward. The left overhang is room taken to the
    left of what it covers, so the part moves left by it and back when
    it shrinks. Splashes stand on the top at the back, and at each end
    that is not finished - built like the run's own. Over base cabinets
    the two run past each other into a corner, so either can be the one
    that goes through, and one splash can carry on over the next top
    round the corner (slab_joints.splash_runs)."""
    if not is_slab_countertop(obj):
        return
    sp = obj.hb_closet_slab
    # Laminate comes 1 1/8"; a top cut from the closet material is a
    # shelf, as thick as one - the run's own tops' rule (the reference sized its
    # Countertop insert so too).
    scene_props = bpy.context.scene.hb_closets
    thk = float(obj.get(PROP_SLAB_THICKNESS, 0.0) or 0.0)
    if thk <= 0.0:
        thk = room_countertop_thickness(scene_props)
    # A laminate splash is a 3/4" upstand whatever the top's thickness;
    # one cut from the closet material is a shelf, like the top.
    s_thk = (thk if scene_props.use_closet_material_for_countertops
             else SLAB_SPLASH_THICKNESS)
    # An end in a joint with another slab is cut to it, with no side
    # splash and no finished edge.
    from . import slab_joints
    cut_l, cut_r = slab_joints.trims(obj)
    in_l, in_r = slab_joints.reaches(obj)
    left_done = sp.left_finished_end or slab_joints.is_joined(obj, 'left')
    right_done = sp.right_finished_end or slab_joints.is_joined(obj, 'right')
    if not left_done:
        in_l += float(obj.get(PROP_SLAB_SCRIBE + 'left', 0.0))
    if not right_done:
        in_r += float(obj.get(PROP_SLAB_SCRIBE + 'right', 0.0))
    oh_l, oh_r = sp.overhang_left - cut_l, sp.overhang_right - cut_r
    oh_f = sp.overhang_front
    shift = float(obj.get(PROP_SLAB_LEFT_SHIFT, 0.0))
    if abs(shift - oh_l) > 1e-9:
        x_axis = obj.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))
        if x_axis.length > 0.0:
            x_axis.normalize()
        delta = x_axis * (oh_l - shift)
        if obj.parent is not None:
            delta = obj.parent.matrix_world.inverted().to_3x3() @ delta
        obj.location -= delta
        obj[PROP_SLAB_LEFT_SHIFT] = oh_l
    run = sp.width + oh_l + oh_r
    deep = sp.depth + oh_f
    top = GeoNodeCutpart(obj)
    top.set_input('Mirror Y', True)
    top.set_input('Length', run)
    top.set_input('Width', deep)
    top.set_input('Thickness', thk)
    obj['hb_ctop_left_finished'] = int(
        left_done and not slab_joints.is_joined(obj, 'left'))
    obj['hb_ctop_right_finished'] = int(
        right_done and not slab_joints.is_joined(obj, 'right'))
    obj['hb_ctop_corner_radius'] = 0.0
    splash = sp.include_backsplash
    back = 0.0 if obj.get(PROP_SLAB_SEEDED) else s_thk
    reach = max(deep - back, 0.001)
    on_l, on_r = slab_joints.splash_runs(obj)
    given_l, given_r = slab_joints.splashes_given(obj)
    specs = (
        # slot, show, label, location, rotation, length, width, mirror z
        ('REAR', splash, "Backsplash", (in_l - on_l, 0.0, thk),
         (math.radians(-90), 0.0, 0.0), run - in_l - in_r + on_l + on_r,
         sp.backsplash_height, True),
        ('LEFT', splash and not left_done and not given_l,
         "Left Backsplash",
         (in_l, -back, thk), (math.radians(-90), 0.0, math.radians(-90)),
         reach, sp.backsplash_height, False),
        ('RIGHT', splash and not right_done and not given_r,
         "Right Backsplash",
         (run - in_r, -back, thk),
         (math.radians(-90), 0.0, math.radians(-90)),
         reach, sp.backsplash_height, True),
    )
    have = {c.get(PROP_SLAB_SLOT): c for c in obj.children
            if c.get(PROP_SLAB_SLOT)}
    for slot, show, label, loc, rot, length, width, mirror_z in specs:
        child = have.get(slot)
        if child is None:
            if not show:
                continue
            part = CabinetPart()
            part.create(label)
            child = part.obj
            child.parent = obj
            child['hb_part_role'] = PART_ROLE_BACKSPLASH
            child['hb_splash_slot'] = slot
            child[PROP_SLAB_SLOT] = slot
            child['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        child.location = loc
        child.rotation_euler = rot
        cut = GeoNodeCutpart(child)
        cut.set_input('Mirror Y', True)
        cut.set_input('Mirror Z', mirror_z)
        cut.set_input('Length', length)
        cut.set_input('Width', max(width, 0.001))
        cut.set_input('Thickness', s_thk)
        _set_part_hidden(child, not show or width <= 0.0)
    from . import materials_closets
    materials_closets.apply_to_part(obj)
    # Built up, and opened for the sinks under it, once it is down, not
    # while carried.
    if not obj.get('hb_preview'):
        from . import slab_buildup, slab_corners
        from ..common import appliance_geo
        slab_buildup.sync(obj)
        appliance_geo.sync_slab_openings(obj)
        slab_corners.sync(obj)


# How closely two cabinets have to line up to be one run under a slab.
_SLAB_RUN_TOL = inch(1.0 / 16.0)


def _cage_dims(obj):
    try:
        cage = GeoNodeCage(obj)
        return (float(cage.get_input('Dim X')),
                float(cage.get_input('Dim Y')),
                float(cage.get_input('Dim Z')))
    except Exception:
        return None


def _frameless_cabinet(obj):
    while obj is not None:
        if obj.get('IS_FRAMELESS_CABINET_CAGE'):
            return obj
        obj = obj.parent
    return None


# What a run of base cabinets carries its top over besides cabinets: a
# wall scribe filler or a panel at base height closes it, and an
# appliance that slides in under the counter stands in a gap in it.
_SLAB_RUN_FILLERS = ('PANEL', 'CORNER_FILLER')
_SLAB_RUN_APPLIANCES = ('DISHWASHER', 'UNDER_COUNTER')


def _slab_run_piece(other, dims, top, floor):
    """(is_cabinet, dims) when other belongs in a run under a slab with
    a cabinet of these dims, top and floor height (world z), or None.
    A cabinet has the same depth and top; a filler, panel or
    under-counter appliance stands on the same floor and no higher."""
    if other.get('IS_FRAMELESS_CABINET_CAGE'):
        od = _cage_dims(other)
        if od is None or abs(od[1] - dims[1]) > _SLAB_RUN_TOL:
            return None
        o_top = (other.matrix_world @ Vector((0.0, 0.0, od[2]))).z
        if abs(o_top - top) > _SLAB_RUN_TOL:
            return None
        return True, od
    if other.get('IS_FRAMELESS_PRODUCT_CAGE'):
        if other.get('PART_TYPE') not in _SLAB_RUN_FILLERS:
            return None
    elif other.get('IS_APPLIANCE'):
        if other.get('APPLIANCE_TYPE') not in _SLAB_RUN_APPLIANCES:
            return None
    else:
        return None
    od = _cage_dims(other)
    if od is None:
        return None
    o_floor = other.matrix_world.translation.z
    o_top = (other.matrix_world @ Vector((0.0, 0.0, od[2]))).z
    if abs(o_floor - floor) > _SLAB_RUN_TOL or o_top > top + _SLAB_RUN_TOL:
        return None
    return False, od


def _cabinet_spans(cab):
    """The cabinets standing in a line with this one under a slab - same
    wall, same facing, same depth and the same top, each butted to the
    next - with the wall scribe fillers, base-height panels and
    under-counter appliances between and beside them. Returned left to
    right as (x0, x1, obj) in cab's space, trimmed to end on cabinets
    or fillers rather than an appliance at the end."""
    dims = _cage_dims(cab)
    if dims is None:
        return [(0.0, 0.0, cab)]
    rot = cab.matrix_world.to_3x3().normalized()
    inv = cab.matrix_world.inverted()
    top = (cab.matrix_world @ Vector((0.0, 0.0, dims[2]))).z
    floor = cab.matrix_world.translation.z
    spans = []
    pool = (cab.parent.children if cab.parent is not None
            else [o for o in bpy.context.scene.objects if o.parent is None])
    for other in pool:
        piece = _slab_run_piece(other, dims, top, floor)
        if piece is None:
            continue
        is_cab, od = piece
        o_rot = other.matrix_world.to_3x3().normalized()
        if any(abs(a - b) > 1e-3 for ra, rb in zip(rot, o_rot)
               for a, b in zip(ra, rb)):
            continue
        local = inv @ other.matrix_world.translation
        # A cabinet lines up at the back; a filler or appliance only
        # has to stand within the cabinets' depth.
        if is_cab and abs(local.y) > _SLAB_RUN_TOL:
            continue
        if not is_cab and abs(local.y) > dims[1] + _SLAB_RUN_TOL:
            continue
        spans.append((local.x, local.x + od[0], other))
    spans.sort(key=lambda t: t[0])
    # Grow out from the one under the cursor while the next one butts.
    i = next(k for k, t in enumerate(spans) if t[2] is cab)
    lo = hi = i
    while lo > 0 and abs(spans[lo - 1][1] - spans[lo][0]) <= _SLAB_RUN_TOL:
        lo -= 1
    while (hi < len(spans) - 1
           and abs(spans[hi + 1][0] - spans[hi][1]) <= _SLAB_RUN_TOL):
        hi += 1
    run = spans[lo:hi + 1]
    # An appliance at an end of the run is beside it, not under it.
    while run and run[0][2].get('IS_APPLIANCE'):
        run.pop(0)
    while run and run[-1][2].get('IS_APPLIANCE'):
        run.pop()
    return run


def _cabinet_run(cab):
    """The cabinets (and fillers and under-counter appliances) a slab
    dropped on this one covers, left to right."""
    return [t[2] for t in _cabinet_spans(cab)]


def _over_corner_voids(cab, x0, x1, dims):
    """(x0, x1, depth) of the run ending at x0 and x1 in cab's space,
    carried over the dead space of an inside corner at either end: the
    void a blind cabinet stands off the corner, or a voided corner. The
    top on the wall the blind cabinet or voided corner is on runs into
    the corner, and the one round the corner comes up to it, as Add
    Countertops builds them."""
    from ..frameless.operators import ops_countertop as ff_ct
    from ...hb_types import GeoNodeWall, is_curved_wall
    depth = dims[1]
    wall_obj = cab.parent
    if (wall_obj is None or not wall_obj.get('IS_WALL_BP')
            or abs(cab.rotation_euler.z) > 0.1 or is_curved_wall(wall_obj)):
        return x0, x1, depth
    wall = GeoNodeWall(wall_obj)
    length = wall.get_input('Length')
    at = cab.location.x

    def unit_at(obj, side):
        """(object, along, out, depth, blind) of what leaves the corner
        at this end of a wall empty, if it is as high as the run."""
        found = ff_ct._blind_unit(obj, side)
        if found is not None:
            unit = (found[0], found[1], None, found[2], True)
        else:
            found = ff_ct._corner_unit(obj, side)
            if found is None or not found[0].get('IS_VOIDED_CORNER'):
                return None
            unit = tuple(found) + (False,)
        size = _cage_dims(unit[0])
        if size is None or abs(size[2] - dims[2]) > _SLAB_RUN_TOL:
            return None
        return unit

    for side in ('left', 'right'):
        gap = at + x0 if side == 'left' else length - at - x1
        if gap <= _SLAB_RUN_TOL:
            continue
        other = wall.get_connected_wall(side, include_loop_seam=True)
        if other is None or is_curved_wall(other.obj):
            continue
        turn = (ff_ct._angled_corner_turn(other.obj, wall_obj)
                if side == 'left'
                else ff_ct._angled_corner_turn(wall_obj, other.obj))
        if abs(turn - math.pi / 2.0) > math.radians(5.0):
            continue
        grow = 0.0
        unit = unit_at(wall_obj, side)
        if unit is not None:
            # The void itself, or the voided corner the run butts.
            reach = (float(unit[0].get('Blind Void', 0.0)) if unit[4]
                     else unit[1])
            if abs(gap - reach) <= ff_ct.CORNER_MEET_TOL:
                grow = gap
                depth = max(depth, unit[3])
        else:
            unit = unit_at(other.obj, 'right' if side == 'left' else 'left')
            if unit is not None:
                meets = (gap <= unit[3] + ff_ct.BLIND_FILLER_ROOM if unit[4]
                         else abs(gap - unit[2]) <= ff_ct.CORNER_MEET_TOL)
                if meets:
                    grow = max(gap - unit[3], 0.0)
        if side == 'left':
            x0 -= grow
        else:
            x1 += grow
    return x0, x1, depth


def slab_target(hit_obj):
    """What a slab countertop dropped on hit_obj covers, as
    (frame, width, depth, label): frame is the world matrix of the back
    left corner of the top it sits on. A frameless cabinet brings the
    run of cabinets it stands in with, and the dead space of an inside
    corner beside them; a closet the whole starter, on
    its own top if it has one. None when the hit is neither."""
    cab = _frameless_cabinet(hit_obj)
    if cab is not None:
        spans = _cabinet_spans(cab)
        dims = _cage_dims(cab)
        if not spans or dims is None:
            return None
        x0, x1, depth = _over_corner_voids(cab, spans[0][0], spans[-1][1],
                                           dims)
        frame = cab.matrix_world @ Matrix.Translation((x0, 0.0, dims[2]))
        cabs = sum(1 for t in spans if t[2].get('IS_FRAMELESS_CABINET_CAGE'))
        label = ("%d cabinets" % cabs) if len(spans) > 1 else cab.name
        return frame, x1 - x0, depth, label
    root = find_starter_root(hit_obj) if hit_obj is not None else None
    if root is not None:
        dims = _cage_dims(root)
        if dims is None:
            return None
        low = (_slab_on_drawers(root, hit_obj)
               or _slab_low_bays(root, hit_obj, dims[2]))
        if low is not None:
            return low
        sp = root.hb_closet_starter
        top = dims[2]
        if getattr(sp, 'include_countertop', False):
            top += sp.countertop_thickness
        frame = root.matrix_world @ Matrix.Translation((0.0, 0.0, top))
        return frame, dims[0], dims[1], root.name
    return None


def _in_root(obj, root):
    """obj's matrix in root's space, from the local transforms, so it
    holds while the depsgraph has not caught up with a recalc."""
    m = Matrix.Identity(4)
    node = obj
    while node is not None and node != root:
        m = node.matrix_parent_inverse @ node.matrix_basis @ m
        node = node.parent
    return m if node == root else None


def _slab_on_drawers(root, hit_obj):
    """slab_target for a slab dropped on a floor bay with a drawer
    stack below an opening: it sits on the shelf over the drawers,
    across the bay between its partitions. None otherwise."""
    bay_obj = find_bay_cage(hit_obj)
    if bay_obj is None:
        return None
    openings = []
    for child in bay_obj.children:
        if child.get(TAG_OPENING_CAGE):
            m = _in_root(child, root)
            if m is not None:
                openings.append((m.translation.z, child, m))
    openings.sort(key=lambda t: t[0])
    above = None
    for k, (_z, opening, _m) in enumerate(openings[:-1]):
        if any(c.get('hb_part_role') == PART_ROLE_DRAWER_FRONT
               for c in opening.children):
            above = openings[k + 1]
    if above is None:
        return None
    bay_m = _in_root(bay_obj, root)
    dims = _cage_dims(bay_obj)
    if bay_m is None or dims is None:
        return None
    frame = root.matrix_world @ Matrix.Translation(
        (bay_m.translation.x, bay_m.translation.y, above[0]))
    return frame, dims[0], dims[1], root.name + " (on drawers)"


def _slab_low_bays(root, hit_obj, run_top):
    """slab_target for a slab dropped on a floor bay standing lower
    than the run: it covers that bay and its same-height neighbours
    on their own top, as a countertop over bays would. None when the
    bay is as tall as the run, hangs, or was not hit."""
    bay_obj = find_bay_cage(hit_obj)
    if bay_obj is None:
        return None
    try:
        bays = ClosetStarter(root)._sorted_bays()
        if bay_obj not in bays:
            return None
        layout = solve_starter_layout(root)
        rng = bay_countertop_bays(layout, bays.index(bay_obj))
        if rng is None:
            return None
        span = bay_countertop_span(layout, rng[0], rng[1],
                                   run_sizes(root).panel_thickness)
    except Exception:
        return None
    if span['z'] > run_top - 1e-3:
        return None
    frame = root.matrix_world @ Matrix.Translation(
        (span['x0'], 0.0, span['z']))
    count = rng[1] - rng[0] + 1
    label = root.name + (" (%d bays)" % count if count > 1 else " (bay)")
    return frame, span['x1'] - span['x0'], span['depth'], label


def slab_wall(hit_obj):
    """The wall under what a slab is dropped on, or None. The slab
    hangs on it like the cabinets it covers, so it comes along into
    that wall's elevation and moves with the wall."""
    node = hit_obj
    while node is not None:
        if node.get('IS_WALL_BP'):
            return node
        node = node.parent
    return None


# A finished end set flush because a range stands there ("LEFT" /
# "RIGHT" flags), so a slab carried on to other cabinets gives it up.
PROP_SLAB_RANGE_END = 'hb_slab_range_'
# How near a range has to stand to the end of a run to be beside it.
_SLAB_RANGE_GAP = inch(1.0)
PROP_SLAB_SEEDED = 'hb_slab_from_options'
PROP_SLAB_SIDE_OVERHANG = 'hb_slab_side_overhang'


# An end a slab snapped to a bare wall was given finished because it
# stands free, so one carried on elsewhere gives it up.
PROP_SLAB_WALL_END = 'hb_slab_wall_end_'
# How far doors stand in front of a base cabinet, for a top with no
# cabinet under it to measure.
_SLAB_FRONT_PROUD = inch(0.875)


def slab_wall_level():
    """(underside height, depth) of a slab on a bare wall: the room's base
    cabinet height, or the counter height less the top when that is in
    use, and the base cabinet depth."""
    from ... import hb_project
    props = bpy.context.scene.hb_frameless
    main = hb_project.get_main_scene().hb_frameless
    level = props.base_cabinet_height
    if main.use_counter_height:
        under = main.counter_height - main.countertop_thickness
        if under > 0.0:
            level = under
    return level, props.base_cabinet_depth


def _seed_slab_options(obj, cabinets):
    """Give a slab the countertop Options, its front overhang measured
    over these cabinets (none on a bare wall)."""
    from ... import hb_project
    from ..frameless.operators import ops_countertop as ff_ct
    props = hb_project.get_main_scene().hb_frameless
    front = ff_ct.front_overhang(props, cabinets)
    if not cabinets and ff_ct.uses_laminate_rules(props):
        front += _SLAB_FRONT_PROUD
    sp = obj.hb_closet_slab
    sp['overhang_front'] = front
    sp['include_backsplash'] = props.countertop_splash != 'NONE'
    sp['backsplash_height'] = props.countertop_splash_height
    sp['draw_bolts'] = props.countertop_draw_bolts
    obj[PROP_SLAB_THICKNESS] = props.countertop_thickness
    obj[PROP_SLAB_SIDE_OVERHANG] = props.countertop_overhang_sides
    obj[PROP_SLAB_SEEDED] = 1
    from . import slab_buildup
    slab_buildup.seed(obj)


def set_slab_on_wall(obj, wall_obj, x, width, thickness, on_front,
                     left_open, right_open):
    """Stand a slab on a bare wall, ``width`` along it from ``x``, at the
    base cabinet height and with the countertop Options. An open end (left
    and right as seen facing the top) has nothing standing against it: it
    is finished, flush at the width given."""
    release_slab_run_ends(obj)
    _seed_slab_range_ends(obj, None)
    _seed_slab_options(obj, [])
    sp = obj.hb_closet_slab
    for key, is_open in (('left', left_open), ('right', right_open)):
        sp[key + '_finished_end'] = is_open
        sp['overhang_' + key] = 0.0
        obj[PROP_SLAB_WALL_END + key] = 1
    level, depth = slab_wall_level()
    if on_front:
        local = Matrix.Translation((x, 0.0, level))
    else:
        local = (Matrix.Translation((x + width, thickness, level))
                 @ Matrix.Rotation(math.pi, 4, 'Z'))
    set_slab_on(obj, (wall_obj.matrix_world @ local, width, depth,
                      wall_obj.name))


def release_slab_wall_ends(obj):
    """Put back the ends set_slab_on_wall finished, for a slab carried
    off the wall again."""
    sp = obj.hb_closet_slab
    for key in ('left', 'right'):
        flag = PROP_SLAB_WALL_END + key
        if flag in obj:
            sp[key + '_finished_end'] = False
            sp['overhang_' + key] = 0.0
            del obj[flag]


# What a carried slab's end was set up for by the run it is over ("WALL",
# "BUTT", "FRIDGE", "RANGE" or "FINISHED"), so one carried on elsewhere
# gives it up.
PROP_SLAB_RUN_END = 'hb_slab_run_end_'


def release_slab_run_ends(obj):
    """Put back the ends _seat_slab_on_run set up."""
    from . import slab_corners
    sp = obj.hb_closet_slab
    for key in ('left', 'right'):
        if PROP_SLAB_RUN_END + key not in obj:
            continue
        del obj[PROP_SLAB_RUN_END + key]
        sp[key + '_finished_end'] = False
        sp['overhang_' + key] = 0.0
        for setting in ('edge_' + key, 'edge_splash_' + key):
            if setting in sp:
                del sp[setting]
        for prop in (PROP_SLAB_SCRIBE, slab_corners.PROP_SQUARE):
            if prop + key in obj:
                del obj[prop + key]


def _met_at_corner(wall_obj, side, x, depth, run):
    """What a run's end at x on a wall comes up to around a corner there,
    or in it: 'BASE' for base cabinets its top meets, 'TALL' for a tall
    cabinet, None when the end stands clear."""
    from ...hb_types import GeoNodeWall
    from ..frameless.operators import ops_countertop as ff_ct
    other = GeoNodeWall(wall_obj).get_connected_wall(
        side, include_loop_seam=True)
    inv = wall_obj.matrix_world.inverted()
    met = None
    for on, room in ((wall_obj, _SLAB_RUN_TOL * 8.0),
                     (other.obj if other is not None else None,
                      ff_ct.BLIND_FILLER_ROOM)):
        for cab in on.children if on is not None else ():
            kind = cab.get('CABINET_TYPE')
            if kind not in ('BASE', 'TALL') or cab in run:
                continue
            dims = _cage_dims(cab)
            if dims is None:
                continue
            to_wall = inv @ cab.matrix_world
            pts = [to_wall @ Vector((px, py, 0.0))
                   for px in (0.0, dims[0]) for py in (0.0, -dims[1])]
            x0, x1 = min(p.x for p in pts), max(p.x for p in pts)
            y0, y1 = min(p.y for p in pts), max(p.y for p in pts)
            # Standing past this end, or round the corner in front of it.
            past = (x0 - x if side == 'right' else x - x1)
            reach = (x1 - x if side == 'right' else x - x0)
            if on is wall_obj:
                near = abs(past) <= room and y1 > -depth
            else:
                near = (past <= room and reach > -depth
                        and y1 > -(depth + room) and y0 < 0.0)
            if near:
                if kind == 'TALL':
                    return 'TALL'
                met = 'BASE'
    return met


def _seat_slab_on_run(obj, cab, run, target):
    """Finish a laminate slab's ends over a run of cabinets on a wall as
    Add Countertops would, and return what it covers with them. An end
    running into a wall goes to it with the trim scribe, one against a
    tall cabinet stays raw, and one with nothing beside it is finished
    with the side overhang, less beside a refrigerator and none beside a
    range. An end coming to other cabinets at a corner is left for the
    joint there."""
    from ... import hb_project
    from ...hb_types import GeoNodeWall, is_curved_wall
    from ..frameless.countertop_products import _enum
    from ..frameless.operators import ops_countertop as ff_ct
    from . import slab_corners
    props = hb_project.get_main_scene().hb_frameless
    wall_obj = cab.parent
    if (target is None or not ff_ct.uses_laminate_rules(props)
            or wall_obj is None or not wall_obj.get('IS_WALL_BP')
            or abs(cab.rotation_euler.z) > 0.1 or is_curved_wall(wall_obj)):
        return target
    frame, width, depth, label = target
    wall = GeoNodeWall(wall_obj)
    length = wall.get_input('Length')
    was = (wall_obj.matrix_world.inverted() @ frame).translation.x
    x0, x1, panel_l, panel_r = ff_ct.extend_run_ends(
        wall_obj, run, was, was + width, _cage_dims(cab)[2])
    tall = ff_ct.find_adjacent_tall_cabinets(wall_obj, run)
    at_range = ff_ct.range_beside(wall_obj, x0, x1)
    at_fridge = ff_ct.refrigerator_beside(wall_obj, x0, x1)
    ends, kinds = [x0, x1], [None, None]
    for i, side in enumerate(('left', 'right')):
        gap = x0 if side == 'left' else length - x1
        other = wall.get_connected_wall(side, include_loop_seam=True)
        inside = False
        if other is not None and not is_curved_wall(other.obj):
            turn = (ff_ct._angled_corner_turn(other.obj, wall_obj)
                    if side == 'left'
                    else ff_ct._angled_corner_turn(wall_obj, other.obj))
            inside = turn > math.radians(5.0)
        met = _met_at_corner(wall_obj, side, ends[i], depth, run)
        if at_range[i]:
            kinds[i] = 'RANGE'
        elif tall[i] or (panel_l, panel_r)[i]:
            kinds[i] = 'BUTT'
        elif inside and gap <= ff_ct.WALL_END_TOL:
            kinds[i] = None if met == 'BASE' else 'WALL'
        elif met is not None:
            kinds[i] = 'BUTT' if met == 'TALL' else None
        else:
            kinds[i] = 'FRIDGE' if at_fridge[i] else 'FINISHED'
    sp = obj.hb_closet_slab
    for i, side in enumerate(('left', 'right')):
        kind = kinds[i]
        if kind is None:
            continue
        obj[PROP_SLAB_RUN_END + side] = kind
        sp[side + '_finished_end'] = kind != 'WALL'
        sp['overhang_' + side] = {
            'FINISHED': props.countertop_overhang_sides,
            'FRIDGE': props.countertop_fridge_overhang}.get(kind, 0.0)
        if kind == 'FRIDGE':
            obj[slab_corners.PROP_SQUARE + side] = 1
        elif kind == 'BUTT':
            for setting in ('edge_' + side, 'edge_splash_' + side):
                sp[setting] = _enum(sp, setting, 'OFF')
        elif kind == 'WALL':
            scribe = props.countertop_trim_scribe
            # Its other end butts a top round a corner, so it can't slide.
            far = ends[1 - i] if i else length - ends[1]
            if kinds[1 - i] is None and far > ff_ct.WALL_END_TOL:
                scribe = max(scribe, ff_ct.BUTTED_WALL_SCRIBE)
            obj[PROP_SLAB_SCRIBE + side] = scribe
            ends[i] = -scribe if side == 'left' else length + scribe
    return (frame @ Matrix.Translation((ends[0] - was, 0.0, 0.0)),
            ends[1] - ends[0], depth, label)


def joint_long_slab(obj, scene=None):
    """Cut a slab set down from the countertop Options with field joints
    where it is longer than their Max Length, on cabinet seams where it
    can be, as Add Countertops does. Returns its pieces, left to right."""
    from ... import hb_project
    from ..common import countertop_common
    from ..frameless.operators import ops_countertop as ff_ct
    from . import slab_joints
    props = hb_project.get_main_scene().hb_frameless
    if not obj.get(PROP_SLAB_SEEDED) or not ff_ct.uses_laminate_rules(props):
        return [obj]
    seams = []
    wall_obj = slab_wall(obj.parent)
    if wall_obj is not None:
        to_slab = obj.matrix_world.inverted() @ wall_obj.matrix_world
        if to_slab.col[0].x > 0.999:
            seams = [(to_slab @ Vector((x, 0.0, 0.0))).x
                     for x in ff_ct.cabinet_seams(wall_obj)]
    joints = countertop_common.auto_joints(
        0.0, GeoNodeCutpart(obj).get_input('Length'),
        props.countertop_max_length, seams,
        slab_joints.opening_spans(obj, scene), ff_ct.JOINT_CUTOUT_CLEAR)
    pieces, start = [obj], 0.0
    for x in joints:
        right = slab_joints.split(pieces[-1], x - start, scene)
        if right is not None:
            pieces.append(right)
            start = x
    return pieces


def seed_slab_from_options(obj, hit_obj, target=None):
    """While a slab is carried over base cabinets it takes the countertop
    Options - thickness, front and side overhangs (a laminate top's
    front off the door faces, as Add Countertops measures it) and the
    splash - so it comes out as Add Countertops would build it. Over a
    closet it goes back to the closet's own defaults. Written past the
    update callbacks: set_slab_on lays it out next. Returns ``target``
    (slab_target's) with the ends it was given."""
    sp = obj.hb_closet_slab
    cab = _frameless_cabinet(hit_obj)
    release_slab_wall_ends(obj)
    release_slab_run_ends(obj)
    _seed_slab_range_ends(obj, cab)
    if cab is None:
        if obj.get(PROP_SLAB_SEEDED):
            sp['overhang_front'] = const.COUNTERTOP_OVERHANG_FRONT
            sp['include_backsplash'] = True
            sp['backsplash_height'] = const.BACKSPLASH_HEIGHT
            for key in (PROP_SLAB_THICKNESS, PROP_SLAB_SIDE_OVERHANG,
                        PROP_SLAB_SEEDED):
                if key in obj:
                    del obj[key]
            from . import slab_buildup, slab_corners
            if slab_corners.PROP_RADIUS in obj:
                del obj[slab_corners.PROP_RADIUS]
            sp['construction'] = 0
            sp['laminate_edge'] = 1
            slab_buildup.release(obj)
        return target
    try:
        run = [o for o in _cabinet_run(cab)
               if o.get('IS_FRAMELESS_CABINET_CAGE')]
        _seed_slab_options(obj, run or [cab])
    except Exception:
        return target
    return _seat_slab_on_run(obj, cab, run or [cab], target)


def _range_beside_run(cab):
    """(left, right): does a freestanding range stand against that end
    of the run a slab dropped on this cabinet covers."""
    spans = _cabinet_spans(cab)
    dims = _cage_dims(cab)
    if not spans or dims is None:
        return False, False
    rot = cab.matrix_world.to_3x3().normalized()
    inv = cab.matrix_world.inverted()
    pool = (cab.parent.children if cab.parent is not None
            else [o for o in bpy.context.scene.objects if o.parent is None])
    left = right = False
    for other in pool:
        if (not other.get('IS_APPLIANCE')
                or other.get('APPLIANCE_TYPE') != 'RANGE'):
            continue
        od = _cage_dims(other)
        o_rot = other.matrix_world.to_3x3().normalized()
        if od is None or any(abs(a - b) > 1e-3 for ra, rb in zip(rot, o_rot)
                             for a, b in zip(ra, rb)):
            continue
        local = inv @ other.matrix_world.translation
        if abs(local.y) > dims[1]:
            continue
        left = left or abs(local.x + od[0] - spans[0][0]) <= _SLAB_RANGE_GAP
        right = right or abs(local.x - spans[-1][1]) <= _SLAB_RANGE_GAP
    return left, right


def _seed_slab_range_ends(obj, cab):
    """While a slab is carried, an end that comes up to a freestanding
    range is finished and flush: there is no room to overhang it."""
    sp = obj.hb_closet_slab
    beside = _range_beside_run(cab) if cab is not None else (False, False)
    for key, at_range in zip(('left', 'right'), beside):
        flag = PROP_SLAB_RANGE_END + key
        if at_range:
            sp[key + '_finished_end'] = True
            sp['overhang_' + key] = 0.0
            obj[flag] = 1
        elif flag in obj:
            sp[key + '_finished_end'] = False
            sp['overhang_' + key] = 0.0
            del obj[flag]


def slab_side_overhang(obj):
    """How far a slab's finished end overhangs: the Options' side
    overhang it was placed with, or the closet standard."""
    return float(obj.get(PROP_SLAB_SIDE_OVERHANG,
                         const.COUNTERTOP_OVERHANG_END))


def set_slab_on(obj, target):
    """Size a slab to what it covers and stand it there, its left
    overhang reaching past the left end."""
    frame, width, depth, _label = target
    sp = obj.hb_closet_slab
    sp['width'] = width
    sp['depth'] = depth
    obj.matrix_world = frame @ Matrix.Translation(
        (-sp.overhang_left, 0.0, 0.0))
    obj[PROP_SLAB_LEFT_SHIFT] = sp.overhang_left
    layout_slab_countertop(obj)


def add_division(opening_obj, x_offset):
    """Create a vertical division splitting one opening left and right.

    Takes how far across the bay the division stands, measured to its
    left face in bay-interior X - the same datum an opening's own
    'hb_seg_left' is in, so a division put inside an opening that is
    already a column reads the same as one in a whole segment. It
    parents to the bay rather than to the opening, because what it
    divides stops existing the moment it is there. Position and size
    are written by the next recalculate().
    """
    bay_obj = find_bay_cage(opening_obj)
    if bay_obj is None:
        return None
    div = CabinetPart()
    div.create('Division')
    div.obj.parent = bay_obj
    div.obj['hb_part_role'] = PART_ROLE_DIVISION
    div.obj['hb_x_offset'] = float(x_offset)
    div.obj['hb_seg_bottom'] = float(opening_obj.get('hb_seg_bottom', 0.0))
    div.obj[PROP_OPENING_SIDE] = opening_obj.get(PROP_OPENING_SIDE, 'FRONT')
    div.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
    div.obj.rotation_euler.y = math.radians(-90)
    div.set_input('Mirror Y', True)
    div.set_input('Mirror Z', True)
    return div.obj


# The divisions one Divide Opening put in are a group, as the reference's
# splitter was one insert: each carries the group's number and the
# group's columns - which of them share an equal cut of the span and
# the width each one that does not is holding. The span is what lies
# between the divisions of earlier groups either side (or the bay's
# sides), so a group stays put inside the column it divided. Every
# solve lays the group out again from that, so equal columns stay
# equal and held ones keep their width as the bay is resized; the
# sharing columns take up the difference. A division with no group
# (from an older file, or a group someone took a division out of)
# stands where it was put, as before.
PROP_DIV_GROUP = 'hb_div_group'
PROP_DIV_SHARE = 'hb_div_share'
PROP_DIV_WIDTHS = 'hb_div_widths'
# Where the last solve stood a grouped division, so one dragged by hand
# since can be told apart and the group can take the drag on board.
PROP_DIV_SOLVED_X = 'hb_div_solved_x'
# The divisions either side the group's span runs between, by part id
# (part_uid; '' for the bay's side), written down on its first solve.
# Not by name: a rename, or a duplicate's .001, would lose them. The
# span is
# read from these rather than worked out again, so a shelf taken out
# that merges two rows cannot hand the group someone else's division
# for an edge; a group whose edges are gone or no longer stand in its
# row is let go (its divisions stay where they are).
PROP_DIV_LO = 'hb_div_lo'
PROP_DIV_HI = 'hb_div_hi'
# The row the group stood in when its edges were written: the part ids
# of the splitting shelves under and over it ('|'-joined, '' for the
# bay's bottom or top).
PROP_DIV_ROW = 'hb_div_row'
# A part's id inside its bay, written the first time it is asked for.
# A duplicated run or bay carries its parts' ids with it, which is what
# keeps a copied group pointing at its own copied edges - every lookup
# is made among one bay's parts. A part duplicated inside the same bay
# is told apart and given a fresh id (_parts_by_uid).
PROP_PART_UID = 'hb_part_uid'


def part_uid(obj):
    """The id a part is known by inside its bay (PROP_PART_UID)."""
    uid = obj.get(PROP_PART_UID)
    if not uid:
        import uuid
        uid = uuid.uuid4().hex
        obj[PROP_PART_UID] = uid
    return str(uid)


def _parts_by_uid(parts):
    """{id: part} for parts of one bay. Where a part was duplicated in
    the same bay two carry one id: the original (the shorter, earlier
    name - the copy is the .001) keeps it and the copy gets a new one,
    so an id names one part."""
    out = {}
    for p in sorted(parts, key=lambda o: (len(o.name), o.name)):
        uid = part_uid(p)
        if uid in out:
            import uuid
            uid = uuid.uuid4().hex
            p[PROP_PART_UID] = uid
        out[uid] = p
    return out


def _div_group(div):
    g = div.get(PROP_DIV_GROUP)
    return -1 if g is None else int(g)


def forget_division_group(div):
    for key in (PROP_DIV_GROUP, PROP_DIV_SHARE, PROP_DIV_WIDTHS,
                PROP_DIV_SOLVED_X, PROP_DIV_LO, PROP_DIV_HI,
                PROP_DIV_ROW):
        if key in div:
            del div[key]


def set_division_group(divs, group, share, widths):
    """Make divs (left to right) one group with these columns. Its
    edges are worked out afresh on the next solve."""
    for div in divs:
        div[PROP_DIV_GROUP] = int(group)
        div[PROP_DIV_SHARE] = [1 if s else 0 for s in share]
        div[PROP_DIV_WIDTHS] = [float(w) for w in widths]
        for key in (PROP_DIV_SOLVED_X, PROP_DIV_LO, PROP_DIV_HI,
                    PROP_DIV_ROW):
            if key in div:
                del div[key]


def next_division_group(bay_obj):
    """A group number no division in the bay is using, above them all."""
    return 1 + max([_div_group(c) for c in bay_obj.children
                    if c.get('hb_part_role') == PART_ROLE_DIVISION]
                   + [-1])


def solve_division_widths(share, widths, span, pt):
    """Width of every column of a group, left to right: held columns
    their width, the sharing ones an equal cut of the rest. Something
    has to take up the slack, so with none sharing the last one does."""
    n = len(share)
    sharing = [bool(s) for s in share]
    if not any(sharing):
        sharing[-1] = True
    out = [0.0] * n
    held = 0.0
    for i in range(n):
        if not sharing[i]:
            out[i] = max(float(widths[i]), 0.0)
            held += out[i]
    rest = [i for i in range(n) if sharing[i]]
    each = (span - (n - 1) * pt - held) / len(rest)
    for i in rest:
        out[i] = each
    return out


def division_group_members(divs, div):
    """The divisions of div's group in its row, left to right. A
    division with no group answers for every ungrouped one in its row,
    so an older file's divisions are edited together."""
    g = _div_group(div)
    row = int(div.get('hb_row', 0))
    side = div.get(PROP_OPENING_SIDE, 'FRONT')
    members = [d for d in divs
               if _div_group(d) == g and int(d.get('hb_row', 0)) == row
               and d.get(PROP_OPENING_SIDE, 'FRONT') == side]
    members.sort(key=lambda o: float(o.get('hb_x_offset', 0.0)))
    return members


def _division_group_bounds(divs, members):
    """(lo, hi): the divisions a group's span runs between - the
    written-down ones when there are (None for the bay's side), else
    the nearest earlier-group divisions either side in its row. False
    when a written-down edge is gone or has left the group's row."""
    lo_name = members[0].get(PROP_DIV_LO)
    hi_name = members[0].get(PROP_DIV_HI)
    row = int(members[0].get('hb_row', 0))
    side = members[0].get(PROP_OPENING_SIDE, 'FRONT')
    if lo_name is not None and hi_name is not None:
        by_uid = _parts_by_uid(divs)
        by_name = None
        out = []
        for name in (lo_name, hi_name):
            if not name:
                out.append(None)
                continue
            d = by_uid.get(name)
            if d is None:
                # Written down by name before ids were used.
                if by_name is None:
                    by_name = {x.name: x for x in divs}
                d = by_name.get(name)
            if (d is None or d in members
                    or int(d.get('hb_row', 0)) != row
                    or d.get(PROP_OPENING_SIDE, 'FRONT') != side):
                return False
            out.append(d)
        return tuple(out)
    g = _div_group(members[0])
    lo_x = float(members[0].get('hb_x_offset', 0.0))
    hi_x = float(members[-1].get('hb_x_offset', 0.0))
    earlier = [d for d in divs
               if d not in members and _div_group(d) < g
               and int(d.get('hb_row', 0)) == row
               and d.get(PROP_OPENING_SIDE, 'FRONT') == side]
    left = [d for d in earlier
            if float(d.get('hb_x_offset', 0.0)) < lo_x - 1e-6]
    right = [d for d in earlier
             if float(d.get('hb_x_offset', 0.0)) > hi_x + 1e-6]
    lo = max(left, key=lambda o: float(o.get('hb_x_offset', 0.0))) \
        if left else None
    hi = min(right, key=lambda o: float(o.get('hb_x_offset', 0.0))) \
        if right else None
    return lo, hi


def division_group_span(divs, members, bay_w, pt):
    """(x0, x1): where a group's first column starts and its last one
    ends - the faces of the divisions either side it runs between
    (_division_group_bounds), or the bay's sides."""
    bounds = _division_group_bounds(divs, members)
    if bounds is not False:
        lo, hi = bounds
        x0 = (float(lo.get('hb_x_offset', 0.0)) + pt) if lo else 0.0
        x1 = float(hi.get('hb_x_offset', 0.0)) if hi else bay_w
        return x0, x1
    g = _div_group(members[0])
    row = int(members[0].get('hb_row', 0))
    side = members[0].get(PROP_OPENING_SIDE, 'FRONT')
    lo_x = float(members[0].get('hb_x_offset', 0.0))
    hi_x = float(members[-1].get('hb_x_offset', 0.0))
    earlier = [float(d.get('hb_x_offset', 0.0)) for d in divs
               if d not in members and _div_group(d) < g
               and int(d.get('hb_row', 0)) == row
               and d.get(PROP_OPENING_SIDE, 'FRONT') == side]
    left = [x for x in earlier if x < lo_x - 1e-6]
    right = [x for x in earlier if x > hi_x + 1e-6]
    x0 = (max(left) + pt) if left else 0.0
    x1 = min(right) if right else bay_w
    return x0, x1


def division_group_widths(divs, members, bay_w, pt):
    """The columns a group stands at now, left to right."""
    x0, x1 = division_group_span(divs, members, bay_w, pt)
    xs = [float(d.get('hb_x_offset', 0.0)) for d in members]
    edges = [x0] + [x + pt for x in xs]
    ends = xs + [x1]
    return [max(e - s, 0.0) for s, e in zip(edges, ends)]


def division_to_edit(obj):
    """The division whose group a right-click on obj re-opens: obj
    itself when it is a division, or for a column, the division beside
    it from the most recent group - the one that made this column.
    None when obj is neither."""
    if obj is None:
        return None
    if obj.get('hb_part_role') == PART_ROLE_DIVISION:
        return obj
    if not obj.get(TAG_OPENING_CAGE):
        return None
    bay = obj.parent
    if bay is None:
        return None
    row = int(obj.get('hb_opening_index', 0))
    side = obj.get(PROP_OPENING_SIDE, 'FRONT')
    divs = sorted([c for c in bay.children
                   if c.get('hb_part_role') == PART_ROLE_DIVISION
                   and int(c.get('hb_row', 0)) == row
                   and c.get(PROP_OPENING_SIDE, 'FRONT') == side],
                  key=lambda o: float(o.get('hb_x_offset', 0.0)))
    j = int(obj.get('hb_col_index', 0))
    beside = [divs[i] for i in (j - 1, j) if 0 <= i < len(divs)]
    if not beside:
        return None
    return max(beside, key=_div_group)


def solve_division_groups(divs, bay_w, pt, row_shelves=None,
                          row_names=None):
    """Lay every Divide Opening group in a bay side out again across
    its span (see PROP_DIV_GROUP). Earlier groups first, since a later
    one stands inside a column of one of them. row_shelves maps each
    row to a key naming the splitting shelves under and over it by part
    id (see PROP_DIV_ROW); row_names the same by shelf name, which is
    how a row was written down before part ids."""
    groups = {}
    for d in divs:
        if d.get(PROP_DIV_GROUP) is None:
            continue
        key = (int(d.get('hb_row', 0)), _div_group(d))
        groups.setdefault(key, []).append(d)
    for key in sorted(groups, key=lambda k: k[1]):
        members = sorted(groups[key],
                         key=lambda o: float(o.get('hb_x_offset', 0.0)))
        share = [bool(v) for v in members[0].get(PROP_DIV_SHARE, ())]
        widths = [float(v) for v in members[0].get(PROP_DIV_WIDTHS, ())]
        if len(share) != len(members) + 1 or len(widths) != len(share):
            # A division was taken out of it (or one dragged in from
            # elsewhere): what is left stands where it is.
            for d in members:
                forget_division_group(d)
            continue
        bounds = _division_group_bounds(divs, members)
        # The row a group stands in is known by the shelves under and
        # over it. Taking one of those out runs two rows together, and
        # then the span the group was given no longer says where it
        # is, so the group is let go rather than re-laid against
        # divisions it was never inside.
        row_key = (row_shelves or {}).get(key[0])
        stored_row = members[0].get(PROP_DIV_ROW)
        if (row_key is not None and stored_row is not None
                and stored_row != row_key
                and stored_row != (row_names or {}).get(key[0])):
            # (row_names: the same row written down by shelf name, the
            # way it was before part ids - read as the same row.)
            bounds = False
        if bounds is False:
            for d in members:
                forget_division_group(d)
            continue
        lo, hi = bounds
        lo_uid = part_uid(lo) if lo else ''
        hi_uid = part_uid(hi) if hi else ''
        for d in members:
            # Written by id every time, which also brings edges written
            # down by name over to ids.
            if d.get(PROP_DIV_LO) != lo_uid:
                d[PROP_DIV_LO] = lo_uid
            if d.get(PROP_DIV_HI) != hi_uid:
                d[PROP_DIV_HI] = hi_uid
        if row_key is not None and stored_row != row_key:
            for d in members:
                d[PROP_DIV_ROW] = row_key
        moved = [i for i, d in enumerate(members)
                 if d.get(PROP_DIV_SOLVED_X) is not None
                 and abs(float(d['hb_x_offset'])
                         - float(d[PROP_DIV_SOLVED_X])) > 1e-6]
        if moved:
            # Dragged by hand: the columns either side of a moved
            # division hold the widths the drag left them. Columns that
            # come out all equal (a cancelled drag) go back to sharing.
            now = division_group_widths(divs, members, bay_w, pt)
            for i in moved:
                for j in (i, i + 1):
                    share[j] = False
                    widths[j] = now[j]
            if max(now) - min(now) < 1e-4:
                share = [True] * len(share)
            set_division_group(members, key[1], share, widths)
            for d in members:
                d[PROP_DIV_LO] = lo_uid
                d[PROP_DIV_HI] = hi_uid
                if row_key is not None:
                    d[PROP_DIV_ROW] = row_key
        x0, x1 = division_group_span(divs, members, bay_w, pt)
        cols = solve_division_widths(share, widths, x1 - x0, pt)
        x = x0
        for i, d in enumerate(members):
            x += cols[i]
            d['hb_x_offset'] = float(x)
            d[PROP_DIV_SOLVED_X] = float(x)
            x += pt


# ---------------------------------------------------------------------------
# Starter base class
# ---------------------------------------------------------------------------
class ClosetStarter(GeoNodeCage):
    """Base class for all closet starters. No drivers - see module doc."""

    default_closet_type = 'BASE'
    has_toe_kick = True
    floor_mounted = True
    # Whether any bay can ever sit on the floor (and thus get a kick).
    # True even for Hanging so a bay dropped to the floor gets a kick.
    allows_toe_kick = True
    has_countertop = False
    has_applied_back = False
    # Double-sided (island) construction: center back per bay, front and
    # back opening cages, rear toe kick, countertop overhang all around.
    is_double = False
    # Wall-mounted starters carry a hang rail behind each bay top;
    # islands have no wall side, so their classes clear this.
    has_hang_rail = True
    ctop_overhang_all = False
    # Whether a new run's countertop starts with its backsplash on.
    starts_with_backsplash = True
    # None = use the scene default panel depth at create time.
    default_depth = None

    # -----------------------------------------------------------------
    # Construction
    # -----------------------------------------------------------------
    def default_height(self, scene_props):
        # Starter ENVELOPE height (floor to run top). A Hanging starter
        # is the same floor-standing envelope as a Tall - only its bays
        # are pre-set to hang (see _default_bay_height); the difference
        # is settings, not placement. A default saved off the 32mm
        # system still seeds a starter on it.
        return const.snap_system_height_down({
            'BASE': scene_props.base_panel_height,
            'TALL': scene_props.tall_panel_height,
            'HANGING': scene_props.hanging_top_height,
            'ISLAND': scene_props.base_panel_height,
        }[self.default_closet_type])

    def _default_depth_for_type(self, scene_props):
        """Per-type default panel depth, falling back to
        the general default_panel_depth. A single island takes the base
        depth, as the reference version sized it
        (Closet_Island: default_base_panel_depth)."""
        return {
            'BASE': scene_props.default_base_panel_depth,
            'TALL': scene_props.default_tall_panel_depth,
            'HANGING': scene_props.default_hanging_panel_depth,
            'ISLAND': scene_props.default_base_panel_depth,
        }.get(self.default_closet_type, scene_props.default_panel_depth)

    def _default_bay_height(self, scene_props, sp):
        """Initial per-bay height. Full starter height by default; a
        Hanging starter seeds shorter hanging bays under the run top."""
        return sp.height

    def create_starter(self, name, bay_qty=const.DEFAULT_BAY_QTY):
        """Create the root cage, seed props, and build all parts. The
        body runs under the reentrance guards so prop seeding doesn't
        trigger nested recalcs; the trailing recalculate() lays out
        everything once."""
        super().create(name)
        self.obj[TAG_STARTER_CAGE] = True
        self.obj['CLASS_NAME'] = self.__class__.__name__
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_starter_commands'
        self.obj.display_type = 'WIRE'
        self.set_input('Mirror Y', True)

        scene_props = run_sizes(self.obj)
        cabinet_id = id(self.obj)
        _RECALCULATING.add(cabinet_id)
        _DISTRIBUTING_WIDTHS.add(cabinet_id)
        try:
            sp = self.obj.hb_closet_starter
            sp.closet_type = self.default_closet_type
            # Toe-kick height is seeded from the scene whenever the
            # starter CAN have floor bays (so a hanging bay converted to
            # the floor via drag gets a proper kick). Uppers with no
            # floor ever keep 0.
            sp.toe_kick_height = (scene_props.toe_kick_height
                                  if self.allows_toe_kick else 0.0)
            sp.toe_kick_setback = scene_props.toe_kick_setback
            sp.include_countertop = self.has_countertop
            # A top surfaced in the closet material is a shelf, so
            # it is as thick as one.
            sp.countertop_thickness = (
                room_countertop_thickness(scene_props))
            # An island is reachable from every side, so its top
            # overhangs all round (reference Closet_Island: 1.5" on all four,
            # single or double); everything else only overhangs at the
            # front until a prompt says otherwise.
            if self.ctop_overhang_all:
                for side in ('front', 'rear', 'left', 'right'):
                    setattr(sp, 'countertop_overhang_' + side,
                            const.ISLAND_CTOP_OVERHANG)
            if not self.starts_with_backsplash:
                sp.include_backsplash = False
            sp.width = scene_props.default_closet_width
            sp.height = self.default_height(scene_props)
            sp.depth = (self.default_depth
                        if self.default_depth is not None
                        else self._default_depth_for_type(scene_props))
            sp.top_accent_overhang = scene_props.default_accent_overhang
            if self.has_hang_rail:
                sp.remove_hang_rail = not getattr(
                    scene_props, 'add_hanging_rail', True)
            self._build_parts(bay_qty, scene_props)
        finally:
            _RECALCULATING.discard(cabinet_id)
            _DISTRIBUTING_WIDTHS.discard(cabinet_id)

        self.recalculate()
        hide_removed_parts(self.obj)

    def _build_parts(self, bay_qty, scene_props):
        """Create panels, starter-level parts, and bay subtrees. All
        positions/dimensions are written later by recalculate()."""
        sp = self.obj.hb_closet_starter
        bay_qty = max(1, int(bay_qty))

        # ----- Vertical panels 0..N (panel i = left panel of bay i) -----
        for i in range(bay_qty + 1):
            panel = CabinetPart()
            panel.create(f'Partition {i + 1}')
            panel.obj.parent = self.obj
            panel.obj['hb_part_role'] = PART_ROLE_PANEL
            panel.obj['hb_panel_index'] = i
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.set_input('Mirror Y', True)
            panel.set_input('Mirror Z', True)

        # ----- Starter-level optional parts -----
        if self.has_countertop:
            ctop = CabinetPart()
            ctop.create('Countertop')
            ctop.obj.parent = self.obj
            ctop.obj['hb_part_role'] = PART_ROLE_COUNTERTOP
            ctop.set_input('Mirror Y', True)

        # ----- Bays -----
        equal_width = (sp.width - (bay_qty + 1) * scene_props.panel_thickness) / bay_qty
        for i in range(bay_qty):
            bay = ClosetBay()
            bay.create(f'Bay {i + 1}')
            bay.obj.parent = self.obj
            bay.obj['hb_bay_index'] = i
            bp = bay.obj.hb_closet_bay
            bp.bay_index = i
            bp.width = equal_width
            bp.unlock_width = False
            bay_height = self._default_bay_height(scene_props, sp)
            bp.height = bay_height
            bp.depth = sp.depth
            bp.unlock_height = False
            bp.unlock_depth = False
            # A run whose bays seed to a height other than the run
            # height - a hanging run tops out above its bays - hands
            # each of those bays its own height, so the seeded values
            # survive the first solve.
            if abs(bay_height - sp.height) > 1e-6:
                bp.unlock_height = True
            bp.floor_mounted = self.floor_mounted
            self._build_bay_parts(bay.obj)

    def _build_bay_parts(self, bay_obj):
        """One bay's fixed parts + opening cage, in bay-local coords.
        Static rotations/mirrors are set here; recalculate() owns the
        positions and sizes. Toe kick / cleat orientation reproduces the
        prior library's build: rot_x -90 stands the kick board up
        behind the setback line; rot_x +90 stands the cleat against
        the back."""
        bottom = CabinetPart()
        bottom.create('Bottom Shelf')
        bottom.obj.parent = bay_obj
        bottom.obj['hb_part_role'] = PART_ROLE_BOTTOM_SHELF
        bottom.set_input('Mirror Y', True)

        top = CabinetPart()
        top.create('Top Shelf')
        top.obj.parent = bay_obj
        top.obj['hb_part_role'] = PART_ROLE_TOP_SHELF
        top.set_input('Mirror Y', True)

        kick = CabinetPart()
        kick.create('Toe Kick')
        kick.obj.parent = bay_obj
        kick.obj['hb_part_role'] = PART_ROLE_TOE_KICK
        kick.obj.rotation_euler.x = math.radians(-90)
        kick.set_input('Mirror Y', True)

        cleat = CabinetPart()
        cleat.create('Cleat')
        cleat.obj.parent = bay_obj
        cleat.obj['hb_part_role'] = PART_ROLE_CLEAT
        cleat.obj.rotation_euler.x = math.radians(90)
        # An island has no wall to cleat to - the reference version built
        # its islands without one; on a double the center back stiffens
        # the unit instead.
        if isinstance(self, IslandClosetStarter):
            _set_part_hidden(cleat.obj, True)
            cleat.obj['hb_always_hidden'] = 1

        if self.has_applied_back:
            back = CabinetPart()
            back.create('Applied Back')
            back.obj.parent = bay_obj
            back.obj['hb_part_role'] = PART_ROLE_APPLIED_BACK
            back.obj.rotation_euler.x = math.radians(90)
            back.set_input('Mirror Z', True)

        if isinstance(self, IslandClosetStarter):
            # Both faces of an island stand in the room, so it is kicked
            # front and back (reference add_toe_kick is_rear on every island).
            self._ensure_rear_kick(bay_obj)
        if isinstance(self, IslandClosetStarter) and not self.is_double:
            self._ensure_inset_back(bay_obj)

        if self.is_double:
            center_back = CabinetPart()
            center_back.create('Center Back')
            center_back.obj.parent = bay_obj
            center_back.obj['hb_part_role'] = PART_ROLE_CENTER_BACK
            center_back.obj.rotation_euler.x = math.radians(90)
            center_back.set_input('Mirror Z', True)

            back_opening = ClosetOpening()
            back_opening.create('Opening 1 Back')
            back_opening.obj.parent = bay_obj
            back_opening.obj['hb_opening_index'] = 1
            back_opening.obj[PROP_OPENING_SIDE] = 'BACK'

        opening = ClosetOpening()
        opening.create('Opening 1')
        opening.obj.parent = bay_obj
        opening.obj['hb_opening_index'] = 0

    # -----------------------------------------------------------------
    # Child lookups
    # -----------------------------------------------------------------
    def _sorted_bays(self):
        bays = [c for c in self.obj.children if c.get(TAG_BAY_CAGE)]
        bays.sort(key=lambda o: o.get('hb_bay_index', 0))
        return bays

    def _sorted_panels(self):
        panels = [c for c in self.obj.children
                  if c.get('hb_part_role') == PART_ROLE_PANEL
                  and not c.get('hb_double_partition')]
        panels.sort(key=lambda o: o.get('hb_panel_index', 0))
        return panels

    def _root_part(self, role):
        for c in self.obj.children:
            if (c.get('hb_part_role') == role
                    and c.get(PROP_BAY_CTOP) is None):
                return c
        return None

    def _ensure_rear_kick(self, bay_obj):
        """The island's back toe kick, made if the bay has none yet (an
        island built before single islands had one picks it up here)."""
        for c in bay_obj.children:
            if (c.get('hb_part_role') == PART_ROLE_TOE_KICK
                    and c.get('hb_rear')):
                return c
        rear_kick = CabinetPart()
        rear_kick.create('Rear Toe Kick')
        rear_kick.obj.parent = bay_obj
        rear_kick.obj['hb_part_role'] = PART_ROLE_TOE_KICK
        rear_kick.obj['hb_rear'] = 1
        rear_kick.obj.rotation_euler.x = math.radians(-90)
        rear_kick.set_input('Mirror Y', True)
        rear_kick.set_input('Mirror Z', True)
        rear_kick.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        return rear_kick.obj

    def _ensure_inset_back(self, bay_obj):
        """A single island's inset back: a captured back set inside the
        carcass at its back, the full interior, cut vertical grain -
        the reference version's add_island_inset_back (Captured_Back,
        IS_VERTICAL_GRAIN_BACK) behind the applied back. Made if the bay
        has none yet, so an island built before picks it up."""
        for c in bay_obj.children:
            if c.get(PROP_ISLAND_INSET_BACK):
                return c
        back = CabinetPart()
        back.create('Inset Back')
        back.obj.parent = bay_obj
        back.obj['hb_part_role'] = PART_ROLE_CAPTURED_BACK
        back.obj[PROP_ISLAND_INSET_BACK] = 1
        back.obj['IS_VERTICAL_GRAIN_BACK'] = 1
        back.set_input('Mirror Z', True)
        back.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        return back.obj

    def _bay_part(self, bay_obj, role):
        for c in bay_obj.children:
            if c.get('hb_part_role') == role:
                return c
        return None

    def _bay_cover(self, bay_obj, side):
        """The cover clipped over one end of this bay's hang rail.
        Made on demand, so a run built before covers landed gains them
        on its next recalculation. A bay has two ends, so they are told
        apart by the end they sit at rather than by role alone."""
        for c in bay_obj.children:
            if (c.get('hb_part_role') == PART_ROLE_HANG_RAIL_COVER
                    and c.get('hb_cover_side') == side):
                return c
        if not self.has_hang_rail:
            return None
        part = CabinetPart()
        part.create('Hang Rail Cover')
        part.obj.parent = bay_obj
        part.obj['hb_part_role'] = PART_ROLE_HANG_RAIL_COVER
        part.obj['hb_cover_side'] = side
        # The claw is screwed to the face of the panel its cover sits
        # against, so the hand follows the end: a cover at the LEFT end
        # of a rail is on the right face of the panel there, one at the
        # RIGHT end is on the left face of the next panel along.
        part.obj['hb_clip_on_left'] = 1 if side == 'RIGHT' else 0
        part.obj.rotation_euler.x = math.radians(90)
        return part.obj

    # -----------------------------------------------------------------
    # Layout
    # -----------------------------------------------------------------
    def _migrate_double_panel_numbering(self):
        """Runs saved while a doubled junction was numbered by the bay to
        its RIGHT stored the option one bay too far along. Shift it once,
        so those runs come back looking the way they were drawn."""
        if self.obj.get('hb_double_panel_numbering'):
            return
        self.obj['hb_double_panel_numbering'] = 1
        bay_objs = self._sorted_bays()
        old = [bool(b.hb_closet_bay.get('double_panel_left', False))
               for b in bay_objs]
        for i, bay_obj in enumerate(bay_objs):
            bp = bay_obj.hb_closet_bay
            if any(old):
                bp.double_panel_right = (old[i + 1] if i + 1 < len(old)
                                         else False)
            try:
                del bp['double_panel_left']
            except (KeyError, TypeError):
                pass

    def _migrate_center_back_meaning(self):
        """Double islands saved while Center Back meant "include the
        divider" and its location was measured in from the BACK face.
        Turn them over once to the reference version's meaning (ticked =
        centered, location from the FRONT face): a divider that was
        switched off stays off through remove_center_back, and one that
        was moved keeps its place, now counted from the front."""
        if self.obj.get('hb_center_back_from_front'):
            return
        self.obj['hb_center_back_from_front'] = 1
        if not self.is_double:
            return
        st = run_sizes(self.obj).shelf_thickness
        for bay_obj in self._sorted_bays():
            bp = bay_obj.hb_closet_bay
            was_on = bool(bp.include_center_back)
            from_back = float(bp.center_back_location)
            if not was_on:
                bp.remove_center_back = True
            if from_back > 0.0:
                # The old value placed the divider's front face that far
                # in from the back; the front opening is what is left in
                # front of it.
                bp.include_center_back = False
                bp.center_back_location = max(
                    bp.depth - from_back, 0.0)
            else:
                bp.include_center_back = True
                bp.center_back_location = max(
                    (bp.depth - st) / 2.0, 0.0)

    def _spec_from_props(self, scene_props):
        sp = self.obj.hb_closet_starter
        bay_objs = self._sorted_bays()
        bays = []
        for idx, bay_obj in enumerate(bay_objs):
            bp = bay_obj.hb_closet_bay
            # Junction option: a doubled partition is numbered by the bay
            # on its LEFT, so a bay's left junction reads the option off
            # the bay before it (the first bay's left side is the end of
            # the run, which is never doubled).
            prev = bay_objs[idx - 1].hb_closet_bay if idx > 0 else None
            bays.append({
                'width': bp.width,
                'locked': bp.unlock_width,
                'height': bp.height,
                'depth': bp.depth,
                'floor': bp.floor_mounted,
                'remove_bottom': bp.remove_bottom,
                'remove_cleat': bp.remove_cleat,
                'double_left': bool(prev.double_panel_right) if prev
                               else False,
            })
        return SimpleNamespace(
            width=sp.width,
            height=sp.height,
            pt=scene_props.panel_thickness,
            st=scene_props.shelf_thickness,
            kick_height=sp.toe_kick_height,
            kick_setback=sp.toe_kick_setback,
            left_panel_off=sp.turn_off_left_panel,
            right_panel_off=sp.turn_off_right_panel,
            extend_panels=sp.extend_panels_to_countertop,
            extend_amount=sp.extend_panel_amount,
            bottomless_to_floor=bool(self.is_double),
            bays=bays,
        )

    def recalculate(self):
        """Read props -> solve layout -> write every part. Safe to call
        repeatedly; guarded against reentry from prop update callbacks."""
        cabinet_id = id(self.obj)
        if cabinet_id in _RECALCULATING:
            return
        _RECALCULATING.add(cabinet_id)
        try:
            scene_props = run_sizes(self.obj)
            sp = self.obj.hb_closet_starter

            # The run height and depth carry down to the bays. A bay
            # follows the run until it is handed a size of its own, and
            # goes back to following the moment that is cleared. Bay
            # writes here can't recurse - the update callbacks bail
            # while this starter is in _RECALCULATING.
            self._migrate_double_panel_numbering()
            self._migrate_center_back_meaning()
            take_shared_bay_sizes(self.obj)
            for bay_obj in self._sorted_bays():
                bp = bay_obj.hb_closet_bay
                if not bp.unlock_height:
                    if abs(bp.height - sp.height) > 1e-9:
                        bp.height = sp.height
                        # Its dropdown reads the height it follows, so
                        # taking the height over starts from it.
                        bp['height_preset'] = const.panel_height_preset_index(
                            const.nearest_panel_height_key(sp.height))
                if not bp.unlock_depth:
                    if abs(bp.depth - sp.depth) > 1e-9:
                        bp.depth = sp.depth

            spec = self._spec_from_props(scene_props)
            if not spec.bays:
                return
            layout = solver.compute_layout(spec)

            # Write redistributed widths back without auto-locking them.
            _DISTRIBUTING_WIDTHS.add(cabinet_id)
            try:
                for bay_obj, w in zip(self._sorted_bays(), layout['widths']):
                    bay_obj.hb_closet_bay.width = w
            finally:
                _DISTRIBUTING_WIDTHS.discard(cabinet_id)

            self._layout_panels(layout, scene_props)
            self._layout_bays(layout, scene_props, sp)
            self._layout_starter_parts(layout, scene_props, sp)
            self._layout_bay_countertops(layout, scene_props, sp)
            self._layout_bottom_cleats(layout, scene_props, sp)
            self._layout_bridge_parts(layout, scene_props, sp)
            self._layout_battens(layout, scene_props, sp)
            self._layout_fillers(layout, scene_props, sp)

            # Hanging starters anchor at their TOP (the wall mount): a
            # height edit grows the unit downward. The last-applied
            # height rides an idprop so only true height edits shift the
            # origin - manual moves (G) are untouched.
            if sp.closet_type == 'HANGING':
                last_h = self.obj.get('hb_last_height')
                if (last_h is not None and abs(last_h - sp.height) > 1e-9
                        and not stands_on_starter(self.obj)):
                    self.obj.location.z += (last_h - sp.height)
            self.obj['hb_last_height'] = sp.height

            self.set_input('Dim X', sp.width)
            self.set_input('Dim Y', sp.depth)
            self.set_input('Dim Z', sp.height)
        finally:
            _RECALCULATING.discard(cabinet_id)

    def _layout_panels(self, layout, scene_props):
        pt = scene_props.panel_thickness
        sp = self.obj.hb_closet_starter
        panels = self._sorted_panels()
        last = len(panels) - 1
        for i, (child, panel) in enumerate(zip(panels, layout['panels'])):
            child.location = (panel['x'], 0.0, panel['z'])
            part = GeoNodeCutpart(child)
            part.set_input('Length', panel['length'])
            part.set_input('Width', panel['depth'])
            part.set_input('Thickness', pt)
            # Turn Off Panel: hidden, thickness reclaimed by the solver.
            off = bool(panel.get('hidden'))
            child['hb_panel_off'] = 1 if off else 0
            _set_part_hidden(child, off)
            # Every partition answers the part menu, so Parts mode has
            # somewhere to offer Panel Properties. Stamped on every
            # solve so a closet built before panels had a menu gains
            # it the next time it recalculates.
            child['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            # End flags recorded on the panel: whether the end is
            # exposed, and whether its system holes run all the way
            # through. The machining reads both - a finished end takes
            # a blind hang-rail notch, and drill-through carries the
            # system holes out the far face. An end panel reads the
            # run's end options; a partition standing between bays is
            # never finished - what a middle panel can be is doubled,
            # which is the junction bay's flag, not a mark on the
            # board. Written on every solve so a panel that changes
            # place - a bay added or deleted - reads its new position
            # rather than its old one.
            if i == 0:
                child['hb_finished_end'] = 1 if sp.left_finished_end else 0
                child['hb_drill_through'] = 1 if sp.drill_through_left else 0
            elif i == last:
                child['hb_finished_end'] = 1 if sp.right_finished_end else 0
                child['hb_drill_through'] = 1 if sp.drill_through_right else 0
            else:
                child['hb_finished_end'] = 0
                child['hb_drill_through'] = 0
            self._notch_for_baseboard(child, panel['z'], pt,
                                      off or panel['length'] <= 0.0)
        self._reconcile_double_panels(layout, scene_props)

    # Corner notch modifiers cut at the bottom rear of a partition
    # with no flips: X runs up from the bottom, Y in from the wall.
    _BASEBOARD_NOTCHES = ('Baseboard Notch', 'Quarter Round Notch')

    def _notch_for_baseboard(self, child, z, pt, skip=False):
        """Notch a partition's bottom rear around the room's baseboard
        (and its quarter round), the way the prior library routed it.
        Islands stand off the walls and are never notched; the room's
        Notch Panels for Base Board setting turns it off everywhere."""
        strips, clr = room_baseboard()
        want = [] if (skip or isinstance(self, IslandClosetStarter)
                      or not getattr(bpy.context.scene.hb_closets,
                                     'notch_panels_for_base_board', True)) \
            else [(h - z + clr, d + clr) for h, d in strips if h > z]
        for i, name in enumerate(self._BASEBOARD_NOTCHES):
            mod = child.modifiers.get(name)
            if i >= len(want):
                if mod is not None:
                    mod.show_viewport = False
                    mod.show_render = False
                continue
            if mod is None:
                CabinetPart(child).add_part_modifier('CPM_CORNERNOTCH', name)
                mod = child.modifiers.get(name)
                if mod is None:
                    continue
            cpm = CabinetPartModifier(child)
            cpm.mod = mod
            x, y = want[i]
            cpm.set_input('X', x)
            cpm.set_input('Y', y)
            cpm.set_input('Route Depth', pt + 0.001)
            cpm.set_input('Flip X', False)
            cpm.set_input('Flip Y', False)
            mod.show_viewport = True
            mod.show_render = True

    def _reconcile_double_panels(self, layout, scene_props):
        """A second partition back-to-back at a
        doubled junction, serving the LEFT bay (the primary partition
        shifts right and serves only the RIGHT bay - the solver already
        placed it). Created/removed to match the layout."""
        pt = scene_props.panel_thickness
        want = {d['junction']: d for d in layout.get('doubles', [])}
        have = {}
        for c in list(self.obj.children):
            if c.get('hb_double_partition'):
                j = c.get('hb_double_index', -1)
                if j in want and j not in have:
                    have[j] = c
                else:
                    bpy.data.objects.remove(c, do_unlink=True)
        for j, d in want.items():
            c = have.get(j)
            if c is None:
                p = CabinetPart()
                p.create(f'Double Partition {j + 1}')
                p.obj.parent = self.obj
                p.obj['hb_part_role'] = PART_ROLE_PANEL
                p.obj['hb_double_partition'] = 1
                p.obj['hb_double_index'] = j
                p.obj.rotation_euler.y = math.radians(-90)
                p.set_input('Mirror Y', True)
                p.set_input('Mirror Z', True)
                c = p.obj
            c.location = (d['x'], 0.0, d['z'])
            # Same menu as the other partitions; a double is never a
            # finished end - it IS the junction's doubling.
            c['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            c['hb_finished_end'] = 0
            part = GeoNodeCutpart(c)
            part.set_input('Length', d['length'])
            part.set_input('Width', d['depth'])
            part.set_input('Thickness', pt)
            self._notch_for_baseboard(c, d['z'], pt)

    def _layout_battens(self, layout, scene_props, sp):
        """A scribe strip laid flat on the FRONT face of an end panel,
        running that panel's full height. It covers the panel edge and
        carries whatever is left of its width past the outside of the
        run, so there is something to scribe to the wall. How thick and
        how wide is the room's, or this run's where it has taken either
        figure over. Cosmetic part.

        The strip lies in the face plane: Length runs up Z, Width runs
        across X (outward, away from the run) and Thickness stands proud
        of the front face. Rotation and mirroring are rewritten on every
        pass so a part built before this orientation was settled
        re-orients itself the next time the closet recalculates.
        """
        bays = layout['bays']
        panels = layout['panels']
        if not bays or not panels:
            return
        pt = scene_props.panel_thickness
        have = {c.get('hb_batten'): c for c in self.obj.children
                if c.get('hb_batten')}
        for key in _end_keys(self):
            side, back = key.split('_')[0], key.endswith('_BACK')
            c = have.get(key)
            if c is None:
                p = CabinetPart()
                p.create(f'{side.title()}{" Back" if back else ""} Batten')
                p.obj.parent = self.obj
                p.obj['hb_part_role'] = PART_ROLE_BATTEN
                p.obj['hb_batten'] = key
                c = p.obj
            bay = bays[0] if side == 'LEFT' else bays[-1]
            panel = panels[0] if side == 'LEFT' else panels[-1]
            include = (sp.include_batten_left if side == 'LEFT'
                       else sp.include_batten_right)
            c.rotation_euler = (0.0, math.radians(-90), math.radians(90))
            part = GeoNodeCutpart(c)
            # Width runs off the outside of the run: away from -X on the
            # left, toward +X on the right.
            part.set_input('Mirror Y', side == 'RIGHT')
            # An island's back face takes a strip of its own, standing
            # proud of the back (reference Closet_Island: a front and a back
            # batten at each end).
            part.set_input('Mirror Z', back)
            # Anchor on the face of the end panel that faces the run, so
            # the strip laps the panel and overhangs the outside.
            x = panel['x'] + pt if side == 'LEFT' else panel['x']
            # The panel entry already carries the height and the floor /
            # extend-to-countertop drop, so the strip tracks the panel.
            c.location = (x, 0.0 if back else -bay['depth'], panel['z'])
            part.set_input('Length', panel['length'])
            part.set_input('Width', scene_props.batten_width)
            part.set_input('Thickness', scene_props.batten_thickness)
            _set_part_hidden(c, not include)

    def _layout_fillers(self, layout, scene_props, sp):
        """A front scribe board standing
        past the end of the run to close the gap to a side wall. Part
        frame as in the reference version: Length runs vertical, thickness =
        shelf material at the front face. HB5 stands the filler OUTSIDE
        the run - its width extends outward past the end (left filler
        -X, right +X) and the run width is the closet alone; the prior
        library took it out of the run width instead. That is a choice
        (the countertop and accent shelf run out over it to the wall),
        not a porting slip. It spans what its end panel spans, so on a
        hanging end it drops with an Extend Panels extension the way the
        reference version's did. Reconciled by width>0 (like battens)."""
        bays = layout['bays']
        if not bays:
            return
        st = scene_props.shelf_thickness
        have = {c.get('hb_filler'): c for c in self.obj.children
                if c.get('hb_filler')}
        for key in _end_keys(self):
            side, back = key.split('_')[0], key.endswith('_BACK')
            c = have.get(key)
            width = (sp.left_side_wall_filler if side == 'LEFT'
                     else sp.right_side_wall_filler)
            if c is None:
                if width <= 0.0:
                    continue
                p = CabinetPart()
                p.create(f'{side.title()}{" Back" if back else ""} Filler')
                p.obj.parent = self.obj
                p.obj['hb_part_role'] = PART_ROLE_FILLER
                p.obj['hb_filler'] = key
                # Match the reference filler frame: Length -> vertical, Width
                # -> outward in X, Thickness -> depth at the front.
                p.obj.rotation_euler.y = math.radians(-90)
                p.obj.rotation_euler.z = math.radians(90)
                p.set_input('Mirror Z', True)
                c = p.obj
            bay = bays[0] if side == 'LEFT' else bays[-1]
            # Left filler at the closet's left edge (x=0) extruding -X
            # (out the left end); right filler at the right edge
            # (x=width) extruding +X. In HB5 Mirror Y False extrudes -X
            # and True extrudes +X (opposite of the reference frame), so the
            # RIGHT filler mirrors. Set each recalculate so pre-existing
            # fillers self-correct.
            GeoNodeCutpart(c).set_input('Mirror Y', side == 'RIGHT')
            # An island's back face is closed the same way (reference
            # Closet_Island: a front and a back filler at each end), the
            # back one flush with the back face, extruding in.
            GeoNodeCutpart(c).set_input('Mirror Z', not back)
            x = 0.0 if side == 'LEFT' else sp.width
            # The end panel's span: the bay's, plus any Extend Panels
            # drop below a hanging bay.
            end_panel = layout['panels'][0 if side == 'LEFT' else -1]
            c.location = (x, 0.0 if back else -bay['depth'],
                          end_panel['z'])
            part = GeoNodeCutpart(c)
            part.set_input('Length', end_panel['length'])
            part.set_input('Width', max(width, 0.001))
            part.set_input('Thickness', st)
            _set_part_hidden(c, width <= 0.0)
            # A filler is made here, when its width is set, long after
            # the run was finished - so nothing else paints it. One left
            # bare (as fillers made before this were) takes the closet
            # material now.
            if part.get_input('Top Surface') is None:
                from . import materials_closets
                materials_closets.apply_to_part(c)

    def _layout_bays(self, layout, scene_props, sp):
        st = scene_props.shelf_thickness
        n_bays = len(layout['bays'])
        # Where each bay's rail hangs, in run space, and which junctions
        # are doubled - what decides whether a rail end shares its claw
        # with the next bay's (see the covers below).
        # One rail height for the run: the reference version's, the lowest
        # bay top less the rail drop (reference update_one_hang_rail_height),
        # followed as heights change unless typed (_one_hang_rail_height).
        if sp.use_one_hang_rail_height and layout['bays']:
            _one_hang_rail_height(
                self.obj, sp,
                min(b['z0'] + b['height'] for b in layout['bays']))
        rail_z = [sp.hang_rail_height_location
                  if sp.use_one_hang_rail_height
                  else b['z0'] + b['height'] - const.HANG_RAIL_DROP
                  for b in layout['bays']]
        doubled = {d['junction'] for d in layout.get('doubles', ())}
        for bay_i, (bay_obj, bay) in enumerate(
                zip(self._sorted_bays(), layout['bays'])):
            cage = GeoNodeCage(bay_obj)
            bay_obj.location = (bay['x'], 0.0, bay['z0'])
            cage.set_input('Dim X', bay['width'])
            cage.set_input('Dim Y', bay['depth'])
            cage.set_input('Dim Z', bay['height'])
            bp = bay_obj.hb_closet_bay

            # Inset Bottom (run-wide) plus this bay's own Bottom Shelf
            # Inset hold the bottom shelf off the wall; the front edge
            # stays where it was, so the shelf just gets shallower. Only
            # a floor bay has a bottom to set in.
            inset_b = ((sp.inset_bottom + bp.bottom_shelf_inset)
                       if bay['floor'] else 0.0)
            # ...or further, to clear the room's baseboard. An island
            # stands off the walls, so it has none to clear (the reference never
            # set an island's bottom in; its panels are not notched
            # either).
            if bay['floor'] and not isinstance(self, IslandClosetStarter):
                inset_b = max(inset_b,
                              baseboard_shelf_inset(bay['bottom_z']))
            inset_b = max(0.0, min(inset_b, bay['depth'] - 0.001))

            bottom = self._bay_part(bay_obj, PART_ROLE_BOTTOM_SHELF)
            if bottom is not None:
                bottom.location = (0.0, -inset_b, bay['bottom_z'])
                part = GeoNodeCutpart(bottom)
                part.set_input('Length', bay['width'])
                part.set_input('Width', bay['depth'] - inset_b)
                part.set_input('Thickness', st)
                _set_part_hidden(bottom, bp.remove_bottom)

            top = self._bay_part(bay_obj, PART_ROLE_TOP_SHELF)
            if top is not None:
                top.location = (0.0, 0.0, bay['top_z'])
                part = GeoNodeCutpart(top)
                part.set_input('Length', bay['width'])
                part.set_input('Width', bay['depth'])
                part.set_input('Thickness', st)
                _set_part_hidden(top, False)

            if isinstance(self, IslandClosetStarter):
                rear = self._ensure_rear_kick(bay_obj)
                # One made here, after the run was finished, takes the
                # closet material like its front twin.
                if GeoNodeCutpart(rear).get_input('Top Surface') is None:
                    from . import materials_closets
                    materials_closets.apply_to_part(rear)

            for kick in bay_obj.children:
                if kick.get('hb_part_role') != PART_ROLE_TOE_KICK:
                    continue
                if kick.get('hb_rear'):
                    kick.location = (0.0, -sp.toe_kick_setback, 0.0)
                else:
                    kick.location = (0.0, -bay['depth'] + sp.toe_kick_setback,
                                     0.0)
                part = GeoNodeCutpart(kick)
                part.set_input('Length', bay['width'])
                part.set_input('Width', bay['kick'])
                part.set_input('Thickness', st)
                _set_part_hidden(kick, (not bay['floor'])
                                 or bp.remove_bottom
                                 or bay['kick'] <= 0.0)

            # Inset Cleat lifts the cleat above the bottom shelf it sits
            # on, so it only applies where there is one: a floor bay
            # that still has its bottom.
            cleat_z = bay['cleat_z']
            if bay['floor'] and not bp.remove_bottom:
                cleat_z += max(sp.inset_cleat,
                               baseboard_cleat_raise(bay['cleat_z']))

            cleat = self._bay_part(bay_obj, PART_ROLE_CLEAT)
            if cleat is not None:
                cleat.location = (0.0, 0.0, cleat_z)
                part = GeoNodeCutpart(cleat)
                part.set_input('Length', bay['width'])
                part.set_input('Width', const.CLEAT_WIDTH)
                part.set_input('Thickness', st)
                _set_part_hidden(cleat, bp.remove_cleat
                                 or bool(cleat.get('hb_always_hidden'))
                                 or isinstance(self, IslandClosetStarter))
                # Its bottom edge is banded only while there is no bottom
                # shelf under it, so the banding follows Remove Bottom.
                from . import materials_closets
                materials_closets.refresh_banding(cleat)

            # Hang rail: the wall strip each bay hangs from / anchors
            # to. Lazily created (like the countertop) so starters
            # built before rails existed gain one on their next
            # recalculate. Bay-local: against the back plane (y=0,
            # thickness into the room), rail bottom HANG_RAIL_DROP
            # below the bay top, spanning the bay interior. Root
            # idprop 'hb_remove_hang_rail' hides the whole starter's
            # rails.
            rail = self._bay_part(bay_obj, PART_ROLE_HANG_RAIL)
            if rail is None and self.has_hang_rail:
                rail_part = CabinetPart()
                rail_part.create('Hang Rail')
                rail_part.obj.parent = bay_obj
                rail_part.obj['hb_part_role'] = PART_ROLE_HANG_RAIL
                rail_part.obj.rotation_euler.x = math.radians(90)
                rail = rail_part.obj
            if rail is not None:
                # Use One Hang Rail Height forces an absolute rail height
                # (bay-local z = target - bay origin z0); otherwise each
                # bay's rail drops from its own top.
                if sp.use_one_hang_rail_height:
                    local_z = sp.hang_rail_height_location - bay['z0']
                else:
                    local_z = bay['height'] - const.HANG_RAIL_DROP
                # Extend Hang Rail Left/Right lengthen the end bays' rails
                # toward the walls (left rail also shifts its start left).
                rail_x = 0.0
                rail_len = bay['width']
                if bay_i == 0 and sp.extend_hang_rail_left > 0.0:
                    rail_x = -sp.extend_hang_rail_left
                    rail_len += sp.extend_hang_rail_left
                if bay_i == n_bays - 1 and sp.extend_hang_rail_right > 0.0:
                    rail_len += sp.extend_hang_rail_right
                rail.location = (rail_x, 0.0, local_z)
                part = GeoNodeCutpart(rail)
                part.set_input('Length', rail_len)
                part.set_input('Width', const.HANG_RAIL_WIDTH)
                part.set_input('Thickness', const.HANG_RAIL_THICKNESS)
                _set_part_hidden(
                    rail, (not self.has_hang_rail)
                    or sp.remove_hang_rail)

                # A cover clips over each rail end that lands on a
                # panel. Two bays side by side share the panel between
                # them and so share the one claw, which is why a bay
                # covers its left end only - the last bay in the run
                # covers its right end as well. So does a bay whose
                # right end has a claw of its own: a doubled junction
                # gives each bay its own panel, and two rails at
                # different heights cannot share one claw. An end
                # lengthened toward the wall runs out past the last
                # panel, so its
                # cover stays back at the panel. It sits an inch out
                # from the wall, in front of the rail rather than
                # around it, because the claw is what it covers.
                cover_z = _hang_rail_cover_z(local_z, st)
                hide_cover = ((not self.has_hang_rail)
                              or sp.remove_hang_rail)
                own_right_claw = (
                    bay_i == n_bays - 1
                    or (bay_i + 1) in doubled
                    or abs(rail_z[bay_i] - rail_z[bay_i + 1]) > 1e-4)
                for side in ('LEFT', 'RIGHT'):
                    cover = self._bay_cover(bay_obj, side)
                    if cover is None:
                        continue
                    cover_x = (0.0 if side == 'LEFT'
                               else bay['width']
                               - const.HANG_RAIL_COVER_LENGTH)
                    cover.location = (
                        cover_x,
                        -const.HANG_RAIL_COVER_STANDOFF, cover_z)
                    cpart = GeoNodeCutpart(cover)
                    cpart.set_input('Length',
                                    const.HANG_RAIL_COVER_LENGTH)
                    cpart.set_input('Width',
                                    const.HANG_RAIL_COVER_WIDTH)
                    cpart.set_input('Thickness',
                                    const.HANG_RAIL_COVER_DEPTH)
                    _set_part_hidden(
                        cover, hide_cover
                        or (side == 'RIGHT' and not own_right_claw))

            back = self._bay_part(bay_obj, PART_ROLE_APPLIED_BACK)
            if back is not None:
                # The back laps onto the panels and shelves around its
                # bay by the overlay, and either starts above the kick
                # and bottom shelf or runs on down to the floor.
                ov = sp.applied_back_overlay
                # Off the bottom shelf's line whether or not the bottom
                # is there (reference add_applied_back: kick + st - overlay).
                back_z = (0.0 if sp.back_to_floor
                          else max(bay['bottom_z'] + st - ov, 0.0))
                back.location = (-ov, 0.0, back_z)
                part = GeoNodeCutpart(back)
                part.set_input('Length', bay['width'] + ov * 2.0)
                part.set_input('Width',
                               max(bay['top_z'] + ov - back_z, 0.001))
                part.set_input('Thickness', const.APPLIED_BACK_THICKNESS)
                _set_part_hidden(back, False)

            # Center back (double islands): st thick, spanning the
            # interior. Centered in depth unless the bay names a
            # location. Cut vertical grain - Length up the back - as the
            # reference version cut it (IS_VERTICAL_GRAIN_BACK,
            # rot (90, -90, 0)): the nest lays Length along the sheet
            # grain. Stood up from the bay's right side, it fills the same
            # board space it did cut across; set every layout so a back
            # from before turns too.
            # Inset back (single islands): st thick, set in at the back of
            # the carcass behind the applied back, the full interior -
            # reference add_island_inset_back: loc (width, -st, interior z),
            # rot (90, -90, 0), Length up it (vertical grain). The front
            # opening stops in front of it (below).
            if isinstance(self, IslandClosetStarter) and not self.is_double:
                inset = self._ensure_inset_back(bay_obj)
                inset.rotation_euler = (math.radians(90),
                                        math.radians(-90), 0.0)
                # On the bottom shelf's line, Remove Bottom or not (reference:
                # tkh + st up, opening height - 2 st long).
                inset_z = bay['bottom_z'] + st
                inset.location = (bay['width'], -st, inset_z)
                part = GeoNodeCutpart(inset)
                part.set_input('Length', max(bay['top_z'] - inset_z, 0.001))
                part.set_input('Width', bay['width'])
                part.set_input('Thickness', st)
                _set_part_hidden(inset, False)
                if part.get_input('Top Surface') is None:
                    from . import materials_closets
                    materials_closets.apply_to_part(inset)

            # Where a double island's divider sits decides both faces'
            # depths (reference add_double_opening): the front opening is
            # Center Back Location deep (half the depth less the divider
            # when centered), the divider follows, and the back opening
            # takes what is left behind it.
            front_d = (bay['depth'] - st) / 2.0
            if self.is_double and (bp.include_center_back
                                   or bp.center_back_location <= 0.0):
                # While centered the location reads the centered depth,
                # kept up as the bay's depth changes, so unticking Center
                # Back leaves the divider where it was. Written as an
                # idprop so no update callback runs off it.
                centered = max(front_d, 0.0)
                if abs(bp.center_back_location - centered) > 1e-7:
                    bp['center_back_location'] = centered
            if self.is_double and not bp.include_center_back:
                front_d = bp.center_back_location
            front_d = max(0.01, min(front_d, bay['depth'] - st - 0.01))
            back_d = bay['depth'] - front_d - st

            center_back = self._bay_part(bay_obj, PART_ROLE_CENTER_BACK)
            if center_back is not None:
                cb_y = bay['depth'] - front_d
                center_back['IS_VERTICAL_GRAIN_BACK'] = 1
                center_back.rotation_euler = (math.radians(90),
                                              math.radians(-90), 0.0)
                # It stands on the bottom shelf's line even where the
                # bottom is off and the openings run on to the floor
                # (reference: kick + st up, whatever Remove Bottom says).
                cb_z = bay['bottom_z'] + st
                center_back.location = (bay['width'], -cb_y, cb_z)
                part = GeoNodeCutpart(center_back)
                part.set_input('Length', max(bay['top_z'] - cb_z, 0.001))
                part.set_input('Width', bay['width'])
                part.set_input('Thickness', st)
                _set_part_hidden(center_back, bp.remove_center_back)

            # Openings. Fixed shelves are SPLITTERS: committed shelves
            # live at bay level and divide the interior into segments,
            # one opening cage per segment (per side on double islands).
            # The reconciler adopts freshly committed shelves, matches
            # the opening count to the segments, and preserves contents
            # when a shelf removal merges segments.
            self._reconcile_bay_openings(bay_obj)
            sides = ('FRONT', 'BACK') if self.is_double else ('FRONT',)
            for side in sides:
                if self.is_double:
                    o_depth = back_d if side == 'BACK' else front_d
                    base_y = (0.0 if side == 'BACK'
                              else -(bay['depth'] - front_d))
                elif isinstance(self, IslandClosetStarter):
                    # A single island's opening stops in front of its
                    # inset back (reference: opening_depth - s_thickness).
                    o_depth = bay['depth'] - st
                    base_y = -st
                else:
                    o_depth = bay['depth']
                    base_y = 0.0

                # Splitting shelves: clamp into the interior, lay out at
                # bay level, and collect the segment boundaries.
                boundaries = []
                for sh in self._bay_split_shelves(bay_obj, side):
                    z_off = max(0.0, min(sh.get('hb_z_offset', 0.0),
                                         bay['interior_h'] - st))
                    sh['hb_z_offset'] = float(z_off)
                    sh.location = (0.0, base_y, bay['interior_z'] + z_off)
                    part = GeoNodeCutpart(sh)
                    part.set_input('Length', bay['width'])
                    part.set_input('Width', o_depth)
                    part.set_input('Thickness', st)
                    _set_part_hidden(sh, False)
                    boundaries.append(z_off)
                    self._lay_out_shelf_cleat(sh, bay_obj, bay, st,
                                              sh.location.z)

                bottoms = [0.0] + [b + st for b in boundaries]
                tops = boundaries + [bay['interior_h']]

                # Divisions: a vertical splitter inside one segment. Cut
                # from the panel thickness rather than the shelf's,
                # because what it is is a panel standing inside a bay.
                pt = scene_props.panel_thickness
                row_x = [[] for _ in bottoms]
                # Divisions put in together by Divide Opening keep the
                # column widths they were given across the span they
                # divide, so equal columns stay equal as the bay is
                # resized.
                cuts = self._bay_split_shelves(bay_obj, side)
                # Rows are named by the shelves' part ids, not their
                # names, so a duplicated or renamed shelf still names
                # its row (_parts_by_uid first sorts out a shelf copied
                # inside this bay).
                _parts_by_uid(cuts)

                def _row_keys(names):
                    return {k: '%s|%s' % (names[k - 1] if k > 0 else '',
                                          names[k] if k < len(names)
                                          else '')
                            for k in range(len(bottoms))}
                row_shelves = _row_keys([part_uid(sh) for sh in cuts])
                row_names = _row_keys([sh.name for sh in cuts])
                solve_division_groups(self._bay_divisions(bay_obj, side),
                                      bay['width'], pt, row_shelves,
                                      row_names)
                for div in self._bay_divisions(bay_obj, side):
                    k = min(max(int(div.get('hb_row', 0)), 0),
                            len(bottoms) - 1)
                    row_h = max(tops[k] - bottoms[k], 0.01)
                    x_off = max(0.0, min(float(div.get('hb_x_offset', 0.0)),
                                         bay['width'] - pt))
                    div['hb_x_offset'] = float(x_off)
                    if PROP_DIV_SOLVED_X in div:
                        div[PROP_DIV_SOLVED_X] = float(x_off)
                    div['hb_seg_bottom'] = float(bottoms[k])
                    div.location = (x_off, base_y,
                                    bay['interior_z'] + bottoms[k])
                    part = GeoNodeCutpart(div)
                    part.set_input('Length', row_h)
                    part.set_input('Width', o_depth)
                    part.set_input('Thickness', pt)
                    _set_part_hidden(div, False)
                    row_x[k].append(x_off)
                for xs in row_x:
                    xs.sort()

                openings = sorted(
                    [c for c in bay_obj.children
                     if c.get(TAG_OPENING_CAGE)
                     and c.get(PROP_OPENING_SIDE, 'FRONT') == side],
                    key=lambda o: (o.get('hb_opening_index', 0),
                                   o.get('hb_col_index', 0)))
                spans = door_spans(bay_obj, side)
                self._mark_door_spans(bay_obj, side, openings, spans)
                for op_obj in openings:
                    k = min(max(int(op_obj.get('hb_opening_index', 0)), 0),
                            len(bottoms) - 1)
                    xs = row_x[k]
                    j = min(max(int(op_obj.get('hb_col_index', 0)), 0),
                            len(xs))
                    b0 = bottoms[k]
                    seg_h = max(tops[k] - b0, 0.01)
                    x0 = 0.0 if j == 0 else xs[j - 1] + pt
                    x1 = bay['width'] if j >= len(xs) else xs[j]
                    seg_w = max(x1 - x0, 0.01)
                    op_obj['hb_seg_bottom'] = float(b0)
                    op_obj['hb_seg_left'] = float(x0)
                    op_obj.location = (x0, base_y,
                                       bay['interior_z'] + b0)
                    op_cage = GeoNodeCage(op_obj)
                    op_cage.set_input('Dim X', seg_w)
                    op_cage.set_input('Dim Y', o_depth)
                    op_cage.set_input('Dim Z', seg_h)
                    self._layout_opening_parts(op_obj, seg_w,
                                               o_depth, seg_h, scene_props)

                # Bay-wide doors span the full interior (all segments).
                self._layout_bay_doors(bay_obj, side, bay, base_y,
                                       o_depth, scene_props)
                self._layout_span_doors(bay_obj, side, bay, base_y,
                                        o_depth, scene_props, spans,
                                        bottoms, tops)

    def _layout_opening_parts(self, opening, width, depth, interior_h,
                              scene_props):
        """Reconcile + lay out user-added parts and inserts in
        opening-local coords.

        Fixed shelves / rods keep their stored offset (from the bottom,
        or from the top when anchored there) clamped into the interior.
        Adjustable shelves / doors / drawers / cubbies are reconciled to
        the opening's config idprops (regenerators create/remove children
        to match, so config edits and old files always converge).

        Fronts use the prior library's half-overlay convention: each
        edge overlays its shared panel/shelf by (thickness - gap)/2.
        On a double
        island's BACK opening the fronts flip to the y=0 face (Mirror Z
        flips the extrude direction, set at part creation).
        """
        st = scene_props.shelf_thickness
        pt = scene_props.panel_thickness
        side = opening.get(PROP_OPENING_SIDE, 'FRONT')

        self._reconcile_adj_shelves(opening)
        self._reconcile_slanted_shelves(opening)
        self._reconcile_doors(opening, side)
        self._reconcile_drawers(opening, side)
        self._reconcile_rollouts(opening)
        self._reconcile_captured_back(opening)
        self._reconcile_cubbies(opening)
        self._reconcile_column_shelves(opening)

        lo, ro, to, bo = front_overlays(scene_props, opening)
        v_gap = scene_props.vertical_gap
        h_gap = scene_props.horizontal_gap
        if side == 'BACK':
            front_y = scene_props.door_to_cabinet_gap
        else:
            front_y = -depth - scene_props.door_to_cabinet_gap

        # Blender works out an object's children by walking every
        # object in the file, so the list is taken once here and shared
        # by everything below rather than asked for again each time.
        children = list(opening.children)

        # A captured back takes its inset plus its own thickness off the
        # rear of the opening, so every shelf in the opening starts in
        # front of it and is cut that much shallower. On a double
        # island's back side the rear is the far end, so the shelves keep
        # their origin and only lose the depth.
        _op = opening.hb_closet_opening
        back_d = 0.0
        if _op.add_back:
            back_d = max(0.0, min(float(_op.back_inset),
                                  max(depth - st, 0.0))) + st
        shelf_y = 0.0 if side == 'BACK' else -back_d
        shelf_room = max(depth - back_d, inch(1.0))

        groups = {}
        for child in children:
            role = child.get('hb_part_role')
            if role == PART_ROLE_ACCESSORY:
                # Laid out just above, cage and all. It is skipped here
                # rather than falling into groups so nothing downstream
                # mistakes an accessory's front for a drawer's.
                continue
            if role == PART_ROLE_FIXED_SHELF and child.get(PROP_DRAWER_CAP):
                # The shelf that caps a drawer bank goes where the bank
                # stops, and the bank is the only thing that knows
                # where that is, so it is left for the stack below.
                groups.setdefault(role, []).append(child)
                continue
            if role == PART_ROLE_FIXED_SHELF:
                z_off = child.get('hb_z_offset', 0.0)
                z = (interior_h - z_off if child.get('hb_anchor_top')
                     else z_off)
                z = max(0.0, min(z, interior_h - st))
                child.location = (0.0, shelf_y, z)
                part = GeoNodeCutpart(child)
                part.set_input('Length', width)
                part.set_input('Width', shelf_room)
                part.set_input('Thickness', st)
                _bay = (find_bay_cage(opening)
                        if child.get(PROP_COLUMN_SHELF) else None)
                if _bay is not None:
                    # Its cleat hangs under it across the column, as
                    # a bay shelf's does across the bay.
                    self._lay_out_shelf_cleat(
                        child, _bay, {'width': width}, st,
                        opening.location.z + z)
            elif role == PART_ROLE_CLEAT:
                # A cleat dropped into an opening spans it at the back
                # the way a bay's cleat spans the bay, and rides the
                # height it was dropped at. Anchored to the top it
                # hangs down from there instead of standing up from
                # below. On a double island's back opening the rear is
                # the far end, so it goes there and extrudes the other
                # way.
                z_off = child.get('hb_z_offset', 0.0)
                top = bool(child.get('hb_anchor_top'))
                z = interior_h - z_off if top else z_off
                z = max(0.0, min(z, interior_h))
                c_len, c_w, c_x = opening_cleat_values(child, width)
                child.location = (
                    c_x, -depth if side == 'BACK' else 0.0, z)
                part = GeoNodeCutpart(child)
                part.set_input('Mirror Y', top)
                part.set_input('Mirror Z', side == 'BACK')
                part.set_input('Length', c_len)
                part.set_input('Width', c_w)
                part.set_input('Thickness', st)
            elif role == PART_ROLE_ROD:
                op = opening.hb_closet_opening
                z_off = child.get('hb_z_offset', const.ROD_TOP_OFFSET)
                z = (interior_h - z_off if child.get('hb_anchor_top')
                     else z_off)
                z = max(const.ROD_RADIUS,
                        min(z, interior_h - const.ROD_RADIUS))
                # Front to back the rod stands where the opening says it
                # does: so far out from the rear (wall side, Y=0), or so
                # far back from the front when the opening is set to read
                # that way. Either way it is clamped to stay inside a
                # shallow opening.
                from_rear = (depth - op.rod_from_front
                             if op.rod_set_from_front else op.rod_from_rear)
                rod_y = -min(max(from_rear, const.ROD_RADIUS),
                             max(depth - const.ROD_RADIUS, const.ROD_RADIUS))
                # The rod is cut shorter than its opening so it drops into
                # the cups, and it is centered in what is left.
                deduct = max(0.0, min(float(op.rod_width_deduction), width))
                rod_len = width - deduct
                child.location = (deduct / 2.0, rod_y, z)
                rod_geo = GeoNodeObject(child)
                rod_geo.set_input('Dim X', rod_len)
                # Rod profile + finish follow the scene rod options.
                props = bpy.context.scene.hb_closets
                rod_geo.set_input(
                    'Is Oval',
                    getattr(props, 'closet_rod_type', 'OVAL') == 'OVAL')
                try:
                    from . import pulls_closets
                    rod_mat = pulls_closets.load_finish_material(
                        getattr(props, 'closet_rod_finish',
                                'Polished Chrome'))
                    if rod_mat is not None:
                        rod_geo.set_input('Material', rod_mat)
                    pulls_closets.reconcile_rod_hangers(
                        child, rod_len, allow=not op.remove_hangers)
                except Exception:
                    pass
            elif role is not None:
                groups.setdefault(role, []).append(child)

        # A shelf that rests on clips is cut narrower than the opening
        # so it can drop in, and it can be held back from the front
        # edge. Both figures are the room's unless this opening has
        # taken one over. Worked out once for the opening rather than
        # per shelf: every shelf in an opening is cut the same.
        _shp = opening.hb_closet_opening
        clip = max(0.0, float(
            _shp.shelf_clip_gap if _shp.unlock_shelf_clip_gap
            else scene_props.shelf_clip_gap))
        shelf_w = max(width - clip * 2.0, inch(1.0))
        adj_setback = max(0.0, float(
            _shp.shelf_setback if _shp.unlock_shelf_setback
            else scene_props.shelf_setback))

        # ----- Captured back: held in the opening, not applied -----
        # It stands against the structural rear of the opening and the
        # inset holds it forward of that. On a double island's back side
        # the rear is the far end of the opening rather than y=0, so the
        # part is placed there and extrudes the other way (Mirror Z).
        cap_back = groups.get(PART_ROLE_CAPTURED_BACK, [])
        if cap_back:
            child = cap_back[0]
            b_inset = max(0.0, min(float(_shp.back_inset),
                                   max(depth - st, 0.0)))
            # Cut vertical grain - Length up the back, Width across - as
            # the reference version cut every captured back
            # (dim_x = opening height). Stood up the way the island backs
            # are (rot (90, -90, 0), origin on the right-hand edge), so
            # it fills the same space it did cut across.
            child.rotation_euler = (math.radians(90),
                                    math.radians(-90), 0.0)
            child.location = (
                width,
                -(depth - b_inset) if side == 'BACK' else -b_inset,
                0.0)
            child[PROP_BACK_LENGTH_UP] = 1
            part = GeoNodeCutpart(child)
            part.set_input('Mirror Z', side == 'BACK')
            part.set_input('Length', interior_h)
            part.set_input('Width', width)
            part.set_input('Thickness', st)
            # Corner reliefs. On the part X runs up the back and Y in from
            # its right-hand edge: Flip X True puts the cut at the top,
            # and Flip Y True on the left - the reference's vertical-grain back
            # (Captured_Back.add_notch_machine_tokens).
            n_w = max(min(float(_shp.back_notch_width), width), 0.001)
            n_h = max(min(float(_shp.back_notch_height), interior_h),
                      0.001)
            # Left and right are the person's, standing in front of the
            # opening. On a double island's back side they are standing
            # on the other side of it, so the opening's own X runs the
            # other way across their view and the flips swap over -
            # otherwise Notch Left cuts the right-hand corner for
            # everyone working from that side.
            back_side = side == 'BACK'
            for mod_name, flip_y, cuts in (
                    ('Notch Left', not back_side, _shp.back_notch_left),
                    ('Notch Right', back_side, _shp.back_notch_right)):
                mod = child.modifiers.get(mod_name)
                if mod is None:
                    continue
                cpm = CabinetPartModifier(child)
                cpm.mod = mod
                cpm.set_input('X', n_h)
                cpm.set_input('Y', n_w)
                cpm.set_input('Route Depth', st + 0.001)
                cpm.set_input('Flip X', True)
                cpm.set_input('Flip Y', flip_y)
                mod.show_viewport = bool(cuts)
                mod.show_render = bool(cuts)

        # ----- Adjustable shelves: even spacing bottom-up -----
        adj = groups.get(PART_ROLE_ADJ_SHELF, [])
        adj_depth = max(shelf_room - adj_setback, inch(1.0))
        # A shelf put in at a height of its own stands there and is
        # cut like the rest; it takes no part in the spacing, so it
        # comes out of the list before the others are dealt.
        held = [c for c in adj if c.get(PROP_SHELF_HELD)]
        adj = [c for c in adj if not c.get(PROP_SHELF_HELD)]
        for child in held:
            z = float(child.get('hb_z_offset', 0.0))
            if child.get('hb_anchor_top'):
                z = interior_h - z
            child.location = (clip, shelf_y,
                              max(0.0, min(z, interior_h - st)))
            part = GeoNodeCutpart(child)
            part.set_input('Length', shelf_w)
            part.set_input('Width', adj_depth)
            part.set_input('Thickness', st)
        if adj:
            adj.sort(key=lambda o: o.get('hb_adj_index', 0))
            # The prior library took every shelf's own thickness out
            # of the opening first, shared what was left between the
            # shelves and the space above and below them, then set
            # shelf n at n spacings plus n thicknesses up (reference
            # Adjustable_Shelves: spacing*i + mt*i, i from 1). The clear
            # space between one shelf and the next is the same the
            # whole way up; the bottom gap is a thickness more than
            # that and the top one a thickness less, as the reference had them.
            spacing = (interior_h - st * len(adj)) / (len(adj) + 1)
            for i, child in enumerate(adj):
                z = max(0.0, min((spacing + st) * (i + 1),
                                 interior_h - st))
                child.location = (clip, shelf_y, z)
                part = GeoNodeCutpart(child)
                part.set_input('Length', shelf_w)
                part.set_input('Width', adj_depth)
                part.set_input('Thickness', st)

        # ----- Slanted shoe shelves (tilted, front metal fence) -----
        # Stacked bottom-up at a fixed vertical spacing; each shelf tilts
        # back by the shelf angle and is set back from the front so the
        # metal fence sits flush. The fence is a purchased rail across the
        # front, parented to the shelf so it rides the tilt.
        slants = groups.get(PART_ROLE_SLANTED_SHELF, [])
        # What the prior library said out loud about a slanted stack,
        # carried on the opening: behind a door the stack gets refit on
        # site, and the metal fence is only sold in lengths to 35".
        # Stamped empty when there is no stack (or nothing to say), so
        # the warning leaves with the shelves.
        slant_msgs = []
        if slants:
            slants.sort(key=lambda o: o.get('hb_slant_index', 0))
            spacing = float(opening.hb_closet_opening.slant_spacing)
            angle = float(opening.hb_closet_opening.slant_angle)
            setback = const.SLANT_SHELF_SETBACK
            shelf_depth = max(shelf_room - setback, inch(1.0))
            y_front = -shelf_depth  # front edge in opening-local Y
            # The shelf tips down toward the front, and it pivots about
            # its REAR edge, so the front edge finishes a shelf-depth's
            # worth of rise below the origin. Lift the whole stack by
            # that rise: the bottom shelf's front lip then lands on the
            # opening floor instead of hanging through it, which is
            # where the prior library's stack started.
            rise = shelf_depth * math.sin(angle)
            # Tipping about the rear edge also swings the front edge
            # back, by a shelf depth less its own run once tilted. The
            # prior library pivoted about the FRONT edge instead, its
            # shelves reaching the opening face. Carry the stack forward
            # by that difference so the front lip lands on the face here
            # too, rather than standing off it by the tilt.
            y_slant = -shelf_depth * (1.0 - math.cos(angle))
            fence_mat = shoe_fence_material(
                opening.hb_closet_opening.slant_color)
            # The fence is held in from each end of the shelf and can
            # stand back from its front edge. Both are clamped to what
            # the shelf can actually carry, so a typed figure that is
            # too big leaves a fence rather than nothing.
            f_inset = min(max(float(_shp.slant_fence_inset), 0.0),
                          max((shelf_w - inch(1.0)) / 2.0, 0.0))
            f_room = (shelf_depth - const.SHOE_FENCE_DEPTH
                      - const.SHOE_FENCE_STANDOFF)
            f_back = min(max(float(_shp.slant_back_inset), 0.0),
                         max(f_room, 0.0))
            covered = bool(groups.get(PART_ROLE_DOOR)
                           or opening.get(PROP_DOOR_SPAN))
            if not covered:
                bay = find_bay_cage(opening)
                covered = bool(bay is not None and bay_door_swing(
                    bay, opening.get(PROP_OPENING_SIDE, 'FRONT')))
            if covered:
                slant_msgs.append("Slanted Shoe Shelf behind door, "
                                  "final placement may be different.")
            # Read the way the fence is priced (reference Metal_Shoe_Fence:
            # metres to 2 places), so a fence the price leaves out is
            # one this warns about.
            if (round(max(shelf_w - 2 * f_inset, inch(1.0)), 2)
                    >= round(const.SHOE_FENCE_MAX_LENGTH, 2)):
                slant_msgs.append("Shoe Shelf Fence exceeds 35 Inches")
            # The reference's Vertical Location: the stack can start above the
            # opening floor.
            z_start = max(float(opening.hb_closet_opening.slant_z), 0.0)
            for i, child in enumerate(slants):
                z = z_start + spacing * i + rise
                # The stack stops where the opening stops: a shelf whose
                # rear edge would stand past the top steps aside instead
                # of running through whatever is above, and steps back in
                # when the opening has the room again. The count is the
                # user's either way.
                fits = z + st <= interior_h
                _set_part_hidden(child, not fits)
                # These rest on clips too, so they take the opening's
                # clip gap. Their setback is the fence's, not the
                # room's, which is why it is worked out above.
                child.location = (clip, y_slant + shelf_y, z)
                child.rotation_euler = (angle, 0.0, 0.0)
                part = GeoNodeCutpart(child)
                part.set_input('Length', shelf_w)
                part.set_input('Width', shelf_depth)
                part.set_input('Thickness', st)
                fence = next(
                    (c for c in child.children
                     if c.get('hb_part_role') == PART_ROLE_SHOE_FENCE), None)
                if fence is not None:
                    _set_part_hidden(fence, not fits)
                    # Sit on the shelf top, frontmost strip, inset each side.
                    fence.location = (
                        f_inset,
                        y_front + const.SHOE_FENCE_STANDOFF
                        + const.SHOE_FENCE_DEPTH + f_back, st)
                    fpart = GeoNodeCutpart(fence)
                    fpart.set_input(
                        'Length',
                        max(shelf_w - 2 * f_inset, inch(1.0)))
                    fpart.set_input('Width', const.SHOE_FENCE_DEPTH)
                    fpart.set_input('Thickness', const.SHOE_FENCE_HEIGHT)
                    if fence_mat is not None:
                        _set_fence_finish(fpart, fence_mat)
        if len(adj) > const.ADJ_SHELF_QTY_WARN:
            # Reference Adjustable_Shelves.draw_prompts: "Must be less
            # than 12".
            slant_msgs.append("Shelf Quantity must be less than %d"
                              % (const.ADJ_SHELF_QTY_WARN + 1))
        _stamp_warning(opening, "; ".join(slant_msgs))

        # ----- Doors (1 leaf, or 2 for DOUBLE swing) -----
        doors = groups.get(PART_ROLE_DOOR, [])
        if doors:
            doors.sort(key=lambda o: o.get('hb_door_index', 0))
            full = width + lo + ro
            if len(doors) == 2:
                leaf = (full - h_gap) / 2.0
            else:
                leaf = full
            d_h = interior_h + to + bo
            for i, child in enumerate(doors):
                x = -lo + i * (leaf + h_gap)
                part = GeoNodeCutpart(child)
                # Every door - swinging, lift-up or tilt-out hamper - is
                # cut with its length running up it, so the grain runs
                # down the door on a grained sheet (the reference cut all three
                # this way). apply_door_open pivots each about its own
                # edge from this frame.
                up = True
                child[PROP_FRONT_LENGTH_UP] = 1
                child.location = (x, front_y, -bo + d_h)
                child.rotation_euler = (math.radians(90),
                                        math.radians(90), 0.0)
                part.set_input('Length', d_h)
                part.set_input('Width', leaf)
                part.set_input('Thickness', const.FRONT_THICKNESS)
                _stamp_warning(child, _door_size_warning(
                    leaf, d_h, child.get('hb_hinge', 'LEFT'), width))
                _apply_front_style(child, is_drawer=False)
                _stash_door_closed(child, x, front_y,
                                   (-bo + d_h) if up else -bo,
                                   leaf, side, height=d_h)
                self._layout_hamper_basket(
                    child, width, 0.0,
                    front_y + (scene_props.door_to_cabinet_gap
                               if side == 'FRONT'
                               else -scene_props.door_to_cabinet_gap),
                    side)
                self._position_front_pull(
                    child,
                    'hamper' if child.get('hb_is_hamper') else 'door',
                    side, opening)
                apply_door_open(child, current_open_frac(child))
        if pull_v_needs_reading(opening) and not any(
                not d.get('hb_is_hamper') and d.get('hb_hinge') != 'TOP'
                for d in doors):
            # Only a side-hinged door reads the opening's vertical pull
            # figure. With none here - a lift-up, a hamper, no door at
            # all - there is nothing to read over, so the figure is
            # marked as read rather than looked at again on every
            # recalculation and every dialog open.
            opening[PROP_PULL_V_FROM_BOTTOM] = 1

        # ----- Drawer stack (bottom-up fronts + boxes) -----
        # The stack FILLS the opening: fronts span the full front extent
        # (interior_h + to + bo) less the inter-front gaps. The fronts the
        # stack owns share the remainder equally; a front the user has
        # pinned holds its height while the rest absorb the difference.
        fronts = [c for c in groups.get(PART_ROLE_DRAWER_FRONT, [])
                  if not c.get('hb_rollout')]
        boxes = {c.get('hb_drawer_index', 0): c
                 for c in groups.get(PART_ROLE_DRAWER_BOX, [])
                 if not c.get('hb_rollout')}
        if fronts:
            fronts.sort(key=lambda o: o.get('hb_drawer_index', 0))
            n = len(fronts)
            span = interior_h + to + bo
            avail = span - (n - 1) * v_gap
            heights = _distribute_front_heights(
                avail,
                [(f.get(PROP_FRONT_HEIGHT, 0.0),
                  bool(f.get(PROP_UNLOCK_FRONT_HEIGHT, 0)))
                 for f in fronts])
            from . import drawer_boxes_closets as dbx
            # Opening-level default: opening override wins, else scene.
            _ovr = opening.hb_closet_opening.drawer_box_override
            default_box_type = (_ovr if _ovr and _ovr != 'DEFAULT'
                                else dbx.current_type())
            wood_d = max(depth - const.DRAWER_BOX_DEPTH_DEDUCT, inch(2.0))
            # A stretcher stands in the gap between one drawer and
            # the next, running back from the face by its own width
            # rather than the whole depth. What is typed is held to
            # what the opening has, so an oversized figure leaves a
            # stretcher the depth of the opening rather than one
            # hanging out past the back.
            strchs = groups.get(PART_ROLE_DRAWER_STRETCHER, [])
            strchs.sort(key=lambda o: o.get('hb_stretcher_index', 0))
            s_w = min(max(float(_shp.drawer_stretcher_width),
                          inch(0.5)),
                      max(depth, inch(0.5)))
            s_y = 0.0 if side == 'BACK' else -depth + s_w
            z = -bo
            for i, child in enumerate(fronts):
                dh = heights[i]
                # A front laps whatever it meets above and below
                # it - the overlay at the ends of the stack, half
                # of what the gap leaves over a stretcher in
                # between - so the opening left clear behind it is
                # its height less both laps. Every box system is
                # sized from that and stands on the floor of it,
                # the way the prior library sized and stood one.
                lap = max(st - v_gap, 0.0) / 2.0
                lap_dn = bo if i == 0 else lap
                lap_up = to if i == n - 1 else lap
                avail_h = max(dh - lap_dn - lap_up, 0.0)
                z_bot = z + lap_dn
                room = max(avail_h, inch(1.0))
                # Persist the height the front actually stands at. A
                # pinned front keeps the height it was given: only the
                # fronts the bank still owns take the solved figure
                # over, so a squeeze reads on screen without writing
                # itself into what the user asked for.
                child[PROP_FRONT_HEIGHT_SOLVED] = dh
                if not child.get(PROP_UNLOCK_FRONT_HEIGHT, 0):
                    child[PROP_FRONT_HEIGHT] = dh
                part = GeoNodeCutpart(child)
                # Length is the grain axis - the nest places a grained
                # part unrotated - so a vertical-grain front is cut with
                # its length running up it, the way a door is, rather
                # than painted with a turned texture (the reference turned the
                # part too). The front stands exactly where it did.
                from . import materials_closets
                if materials_closets.front_grain(child, True) == 'VERTICAL':
                    child[PROP_FRONT_LENGTH_UP] = 1
                    child.location = (-lo, front_y, z + dh)
                    child.rotation_euler = (math.radians(90),
                                            math.radians(90), 0.0)
                    part.set_input('Length', dh)
                    part.set_input('Width', width + lo + ro)
                else:
                    if PROP_FRONT_LENGTH_UP in child:
                        del child[PROP_FRONT_LENGTH_UP]
                    child.location = (-lo, front_y, z)
                    child.rotation_euler = (math.radians(90), 0.0, 0.0)
                    part.set_input('Length', width + lo + ro)
                    part.set_input('Width', dh)
                part.set_input('Thickness', const.FRONT_THICKNESS)
                # Per-front box-system override wins over the opening
                # default; its material follows the resolved system.
                _fovr = child.get(PROP_FRONT_BOX_OVERRIDE, '')
                box_type = (_fovr if _fovr and _fovr != 'DEFAULT'
                            else default_box_type)
                # Stamp the drawer's inside width and depth so the
                # accessory dialog can size a tray live; resolve the
                # jewelry-tray name so it tracks any resize.
                _inside = drawer_inside_width(width + lo + ro, box_type)
                child['hb_inside_w'] = _inside
                child['hb_open_depth'] = depth
                child[PROP_OPEN_HEIGHT] = avail_h
                child[PROP_BOX_TYPE_RESOLVED] = box_type
                # The bay width a contour tray kit is chosen by.
                child[PROP_TRAY_BAY_W] = width
                _tray = child.get(PROP_JEWELRY_TRAY, '')
                _apply_front_style(child, is_drawer=True)
                self._position_front_pull(child, 'drawer', side,
                                          opening)
                box = boxes.get(i)
                # Selected drawer box system decides the box proportions
                # (standard heights/slide lengths) or turns boxes off;
                # the WOOD path keeps the parametric deduct behavior.
                # Explicit per-front size overrides (0 = system size).
                # As in the reference they stand in for the opening the box is
                # sized FROM, so the box still snaps to a standard size
                # that can be ordered and its size tag and warning say
                # what was built. The one exception is a wood box's
                # depth, which the reference took as the box depth itself.
                _dov = float(child.get(PROP_BOX_DEPTH_OVERRIDE, 0.0))
                _hov = float(child.get(PROP_BOX_HEIGHT_OVERRIDE, 0.0))
                is_wood = box_type == 'WOOD'
                size_h = _hov if _hov > 0.0 else avail_h
                size_d = _dov if (_dov > 0.0 and not is_wood) else depth
                wood_h = max(size_h - const.DRAWER_BOX_HEIGHT_DEDUCT,
                             inch(2.0))
                spec = dbx.size_box(box_type, size_h, size_d, wood_h,
                                    wood_d)
                # A wood box's depth override is judged as the depth
                # it stands in for: under 9.75" is too shallow for the
                # shortest slide (reference Wood_Drawer_Box set_drawer_prompts).
                warn = dbx.box_warning(box_type, size_h, size_d,
                                       _dov if (_dov > 0.0 and is_wood)
                                       else wood_d)
                box_d = spec[1] if spec is not None else wood_d
                if _dov > 0.0 and is_wood:
                    box_d = _dov
                # The jewelry tray, named from the box it goes in so
                # it tracks any resize. A contour kit is picked by the
                # bay width and the box length.
                tray_warn = ''
                child[PROP_TRAY_BOX_D] = box_d if spec is not None else 0.0
                if _tray and _tray != 'NONE':
                    _tray_box_d = box_d if spec is not None else 0.0
                    _tray_name = jewelry_tray_name(
                        _tray, _inside, depth, width, _tray_box_d)
                    child[PROP_JEWELRY_TRAY_NAME] = _tray_name
                    if not _tray_name:
                        # No size covers this drawer, so no tray goes
                        # on the order; say why rather than drop it.
                        why = ''
                        if _tray in JEWELRY_TRAY_CONTOUR:
                            why = contour_tray_size(width, _tray_box_d)[1]
                        tray_warn = why or ("Invalid jewelry tray "
                                            "selection: " + _tray)
                elif PROP_JEWELRY_TRAY_NAME in child:
                    del child[PROP_JEWELRY_TRAY_NAME]
                _stamp_warning(child, "; ".join(
                    m for m in (warn, tray_warn) if m))
                child[PROP_BOX_SIZE_TAG] = (spec[2] if spec else 'NONE')
                if box is not None:
                    box['hb_drawer_box_type'] = box_type
                    box['hb_drawer_box_size'] = (spec[2] if spec
                                                 else 'NONE')
                    # The drawer's own clear opening, override or not:
                    # the downstream drawer export reports the box by
                    # it, as the reference did.
                    box[PROP_OPEN_HEIGHT] = avail_h
                    _stamp_warning(box, warn)
                    _set_part_hidden(box, spec is None)
                if box is not None and spec is not None:
                    box_h = spec[0]
                    # GeoNodeDrawerBox extrudes +Y from its origin, so
                    # anchor the origin at the face the drawer serves:
                    # box spans [y_box, y_box + box_d], front edge flush
                    # with the opening face, clearance at the rear.
                    y_box = (-box_d if side == 'BACK' else -depth)
                    # Each system holds its box in from the panel
                    # beside it and stands it off the floor of the
                    # clear opening by its own figures. The stand
                    # off gives way when what is left is tighter
                    # than it.
                    lift = min(dbx.floor_gap(box_type),
                               max(0.0, room - box_h))
                    s_gap = dbx.side_gap(box_type)
                    box_w = max(width - 2 * s_gap, inch(2.0))
                    box.location = (s_gap, y_box, z_bot + lift)
                    gb = GeoNodeObject(box)
                    gb.set_input('Dim X', box_w)
                    gb.set_input('Dim Y', box_d)
                    gb.set_input('Dim Z', box_h)
                    # Board thickness and finish for the system (wood:
                    # 3/4" in White, as the reference version built it).
                    dbx.style_box(gb, box_type)
                # Open-drawer support: stash closed Y + travel, then apply
                # the persistent open state (Open Door mode toggles it).
                # Fully open it comes out the depth of the opening, as
                # the reference's drawer slid (y = -gap - depth * open%).
                travel = depth
                _stash_drawer_closed(child, box, travel, side)
                apply_drawer_open(child, current_open_frac(child))
                # The stretcher belonging to this drawer sits in the
                # gap above it, the two fronts lapping it by half of
                # what the gap leaves. The top drawer of a stack has
                # the shelf above it instead, and there is one fewer
                # stretcher than drawers, so it is passed over.
                if i < len(strchs):
                    s_obj = strchs[i]
                    s_obj.location = (0.0, s_y,
                                      z + dh - (st - v_gap) / 2.0)
                    s_part = GeoNodeCutpart(s_obj)
                    s_part.set_input('Length', width)
                    s_part.set_input('Width', s_w)
                    s_part.set_input('Thickness', st)
                if i == n - 1:
                    # The bank's own shelf, lapped by the top front the
                    # same way a stretcher is. Where the bank fills the
                    # opening there is nothing for it to cap and the
                    # opening's own top shelf is already there, so it
                    # steps aside rather than doubling it.
                    cap_z = z + dh - (st - v_gap) / 2.0
                    for cap in groups.get(PART_ROLE_FIXED_SHELF, []):
                        if not cap.get(PROP_DRAWER_CAP):
                            continue
                        room = cap_z + st <= interior_h + inch(0.01)
                        _set_part_hidden(cap, not room)
                        cap.location = (0.0, 0.0, cap_z)
                        c_part = GeoNodeCutpart(cap)
                        c_part.set_input('Length', width)
                        c_part.set_input('Width', depth)
                        c_part.set_input('Thickness', st)
                z += dh + v_gap

        # ----- Rollout trays -----
        # A tray stands the opening's Rollout Height (default 4") and
        # the stack is spaced with equal gaps above, below and between
        # (sizing from the prior library: 4" tray, 0.327" side clearance
        # for the slides). A tray can be given a height of its own, or a
        # location of its own, in which case it is held at what it was
        # given and the rest of the stack carries on sharing.
        rollouts = [c for c in groups.get(PART_ROLE_DRAWER_BOX, [])
                    if c.get('hb_rollout')]
        if rollouts:
            rollouts.sort(key=lambda o: o.get('hb_rollout_index', 0))
            from . import drawer_boxes_closets as dbx
            # A tray is sized from its room the way the reference's Pullout_Tray
            # was, not stepped to a standard wood box: each side held
            # in by the overlay and the slide gap, the sides standing
            # the bottom gap off the floor of the room and the top gap
            # under its top, and the box running the full depth of the
            # opening. A 4" tray in a 24" x 14" opening comes to
            # 22.72 x 3.0 x 14.
            _in = const.ROLLOUT_SIDE_OVERLAY + const.ROLLOUT_SLIDE_GAP
            box_x = _in
            box_w = max(width - 2 * _in, inch(2.0))
            box_d = max(depth, inch(2.0))
            y_box = (-box_d if side == 'BACK' else -depth)
            n = len(rollouts)
            stack_h = float(opening.hb_closet_opening.rollout_height)
            heights = [tray_height(b, stack_h) for b in rollouts]
            shared = [i for i, b in enumerate(rollouts)
                      if not b.get(PROP_UNLOCK_TRAY_HEIGHT, 0)]
            gap = (interior_h - sum(heights)) / (n + 1)
            if gap < const.ROLLOUT_MIN_GAP:
                # Won't fit at the full height: hold the minimum gap and
                # shrink to the remainder. The trays sharing the stack
                # give the room up first, since a tray holding a height
                # was asked for that height; they all give room up only
                # when the sharing ones have none left to give.
                gap = const.ROLLOUT_MIN_GAP
                room = interior_h - (n + 1) * gap
                held = sum(h for i, h in enumerate(heights)
                           if i not in shared)
                share = ((room - held) / len(shared)) if shared else 0.0
                if shared and share >= const.ROLLOUT_MIN_HEIGHT:
                    for i in shared:
                        heights[i] = share
                else:
                    scale = room / (sum(heights) or 1.0)
                    heights = [max(h * scale, const.ROLLOUT_MIN_HEIGHT)
                               for h in heights]
            z = gap
            for i, box in enumerate(rollouts):
                h = heights[i]
                # A tray that was given a location stands at it, held
                # inside the opening; the rest keep the even spacing.
                if box.get(PROP_UNLOCK_TRAY_Z, 0):
                    z_tray = min(max(float(box.get(PROP_TRAY_Z, z)), 0.0),
                                 max(interior_h - h, 0.0))
                else:
                    z_tray = z
                # The sides are the room less the gap under them and
                # the gap over them (reference: height - b_gap - t_gap).
                lift = const.ROLLOUT_BOTTOM_GAP
                bh = max(h - lift - const.ROLLOUT_TOP_GAP, inch(0.5))
                box['hb_drawer_box_type'] = 'WOOD'
                box['hb_drawer_box_size'] = 'WOOD'
                # The room the tray stands in is its opening, which is
                # what the downstream drawer export reads a box's
                # standard height from - the box itself is no longer
                # a standard height to read back.
                box[PROP_OPEN_HEIGHT] = h
                _stamp_warning(box, dbx.box_warning('WOOD', h, depth,
                                                    depth))
                _set_part_hidden(box, False)
                # Persist what the tray resolved to, so a dialog opens
                # on what is on screen rather than on a default.
                box[PROP_TRAY_HEIGHT] = h
                box[PROP_TRAY_Z] = z_tray
                # The tray is anchored at the face it serves and
                # runs back from it to the rear of the opening.
                box.location = (box_x, y_box, z_tray + lift)
                gb = GeoNodeObject(box)
                gb.set_input('Dim X', box_w)
                gb.set_input('Dim Y', box_d)
                gb.set_input('Dim Z', bh)
                dbx.style_box(gb, 'WOOD')
                z += h + gap

        # ----- Cubby grid (divisions full height, shelves full width) -----
        # Both are held back from the front edge by the setback, so the
        # grid reads as recessed instead of finishing flush with the
        # panels.
        cub_setback = float(opening.hb_closet_opening.cubby_setback)
        cub_depth = max(depth - cub_setback, inch(1.0))
        # The uprights are cut from the divider thickness and the
        # shelves from the shelf thickness, which is how the prior
        # library had it: a grid can be divided in something other than
        # what its shelves are made of.
        dt = scene_props.divider_thickness
        # A band capped by a shelf standing in the column holds the
        # grid in the band rather than the whole opening (reference Cubbies:
        # the grid takes Cubby Height under or over its lock shelf).
        g_lo, g_h = 0.0, interior_h
        _cap = next((c for c in children
                     if c.get(PROP_COLUMN_SHELF) and c.get(PROP_CUBBY_BAND)),
                    None)
        if _cap is not None:
            _cz = float(_cap.location.z)
            if _cap.get(PROP_CUBBY_BAND) == 'TOP':
                g_lo = min(_cz + st, interior_h)
                g_h = interior_h - g_lo
            else:
                g_h = _cz
        divs = groups.get(PART_ROLE_CUBBY_DIVISION, [])
        if divs:
            divs.sort(key=lambda o: o.get('hb_cubby_index', 0))
            cols = len(divs) + 1
            cell_w = (width - len(divs) * dt) / cols
            for j, child in enumerate(divs):
                x = cell_w * (j + 1) + dt * j
                child.location = (x, 0.0, g_lo)
                part = GeoNodeCutpart(child)
                part.set_input('Length', max(g_h, 0.001))
                part.set_input('Width', cub_depth)
                part.set_input('Thickness', dt)
        cub_shelves = groups.get(PART_ROLE_CUBBY_SHELF, [])
        if cub_shelves:
            cub_shelves.sort(key=lambda o: o.get('hb_cubby_index', 0))
            rows = len(cub_shelves) + 1
            cell_h = (g_h - len(cub_shelves) * st) / rows
            for k, child in enumerate(cub_shelves):
                z = g_lo + cell_h * (k + 1) + st * k
                child.location = (0.0, 0.0, z)
                part = GeoNodeCutpart(child)
                part.set_input('Length', width)
                part.set_input('Width', cub_depth)
                part.set_input('Thickness', st)

        # Last, so that everything an accessory has to keep clear of
        # has already been put where it goes.
        self._accessories(children, width, depth, interior_h, side,
                          front_y, lo, ro, to, bo, scene_props)

    # ----- regenerators (create/remove children to match config) -----

    def _position_front_pull(self, front, kind, side, opening=None):
        """Create/refresh the pull on a door / drawer / hamper front,
        using the face_frame pull assets and scene defaults (shared
        hardware across libraries). Closet front local space: X = width
        across, Y = height up, front face at Z = thickness. Doors get a
        vertical bar the same distance in from the latch edge whether
        they are slab or five-piece, held at the height the door's own
        convention calls for (Base / Tall / Upper); drawers a centered
        horizontal bar; hampers a horizontal bar near the top. A BACK-side
        island front is mirrored through its face (Mirror Z), so its pull
        goes on the -Z face and is turned to point out of it.

        An opening can say how the pulls on its own fronts sit, or that
        it wants none at all; anything it has not taken over follows the
        room. All of it is plain arithmetic written into the pull's
        location, so a run redraws in one pass."""
        existing = [c for c in front.children
                    if c.get('IS_CABINET_PULL')]
        try:
            from . import pulls_closets
            from ..face_frame import split_preview
            from ... import units
        except Exception:
            return
        op = opening.hb_closet_opening if opening is not None else None
        pull_obj = None
        selection = pulls_closets.selection_for(kind, front)
        part = GeoNodeCutpart(front)
        # Only a back front built mirrored has the face worked out
        # below; any other back front keeps going without a pull.
        back_side = side == 'BACK'
        mirrored = bool(part.get_input('Mirror Z')) if back_side else False
        if (not (op is not None and op.no_pulls)
                and not pulls_closets.pulls_off_for_room()
                and (mirrored or not back_side)):
            pull_obj = pulls_closets.resolve_pull_object(selection)
        if pull_obj is None:
            for child in existing:
                bpy.data.objects.remove(child, do_unlink=True)
            return
        # Closet-scoped placement settings; getattr defaults keep the
        # math working when the scene props are not registered.
        cp = bpy.context.scene.hb_closets
        v_base = getattr(cp, 'pull_vertical_location_base',
                         units.inch(2.0))
        v_tall = getattr(cp, 'pull_vertical_location_tall',
                         units.inch(45.0))
        v_upper = getattr(cp, 'pull_vertical_location_upper',
                          units.inch(2.0))
        h_edge = getattr(cp, 'pull_horizontal_offset', units.inch(1.5))
        # Door figures an opening has taken over from the room. The
        # vertical one replaces whichever convention the door lands on,
        # since each is measured from the edge that convention works
        # from - there is one number to type, not three.
        if op is not None and getattr(op, 'unlock_door_pull_edge', False):
            h_edge = float(op.door_pull_horizontal_offset)
        door_v = None
        if op is not None and getattr(op, 'unlock_door_pull_vertical',
                                      False):
            door_v = float(op.door_pull_vertical_location)
        # Drawer-front settings: the opening's own where it has taken
        # them over, the room's otherwise. A pair of pulls and their
        # spacing are the opening's alone - a whole run rarely wants
        # every front doubled, but one bank of wide drawers often does.
        centered = (bool(op.center_pull_on_front)
                    if (op is not None and op.unlock_center_pull)
                    else bool(getattr(cp, 'center_pulls_on_drawer_front',
                                      True)))
        v_drawer = (float(op.drawer_pull_vertical_location)
                    if (op is not None and op.unlock_pull_location)
                    else float(getattr(
                        cp, 'pull_vertical_location_drawers',
                        const.DRAWER_PULL_VERTICAL_LOCATION)))
        double = bool(op.double_pull_on_front) if op is not None else False
        pull_spacing = (float(op.distance_between_pulls) if op is not None
                        else const.DISTANCE_BETWEEN_PULLS)
        width, height = front_size(front)
        thickness = part.get_input('Thickness')
        # A front cut length-up sits in a frame turned a quarter about
        # its own face, so what is worked out below in face terms -
        # across, up, out - is turned the same way on the way in.
        length_up = bool(front.get(PROP_FRONT_LENGTH_UP))
        half = pulls_closets.pull_length(pull_obj) / 2.0
        if kind == 'door':
            # The reference placed a door's handle by its Pull Length prompt, the
            # handle's length rounded to the centimetre; the drilling
            # (downstream manufacturing) centres on the same.
            half = round(half * 2.0, 2) / 2.0
        z = -thickness if back_side else thickness

        if kind == 'drawer':
            # The drawer figure is measured to the middle of the pull,
            # not to its edge the way the door figures below are.
            x = width / 2.0
            y = height / 2.0 if centered else height - v_drawer
            if pulls_closets.is_edge_pull(
                    pulls_closets.current_pull_stem(selection)):
                # An edge pull sits on the top edge whatever the
                # drawer figures say.
                y = height
            rot = (math.radians(-90.0), 0.0, 0.0)
        elif kind == 'hamper':
            # A hamper front takes the measured location even where the
            # room centers its drawer pulls, as the prior library had it.
            x = width / 2.0
            y = height - v_drawer
            rot = (math.radians(-90.0), 0.0, 0.0)
        elif front.get('hb_hinge') == 'TOP':
            # Lift-up door: horizontal bar centered across the door, its
            # middle the From Edge figure up from the bottom edge (the
            # free edge that lifts) - reference add_lift_up_door_pull:
            # door_length - Pull Horizontal Location. An edge pull sits
            # on that edge (the reference zeroed the figure for one), turned to
            # wrap it.
            x = width / 2.0
            y = h_edge
            rot = (math.radians(-90.0), 0.0, 0.0)
            lift_stem = pulls_closets.current_pull_stem(selection).upper()
            if pulls_closets.is_edge_pull(lift_stem):
                y = 0.0
                rot = (math.radians(-90.0), 0.0, math.radians(180.0))
            elif lift_stem == 'MODERN KNOB':
                # The reference turned a modern knob the other way round on a
                # lift-up door (rot z -90 against the bar's 90).
                rot = (math.radians(-90.0), 0.0, math.radians(180.0))
        else:
            hinge = front.get('hb_hinge', 'LEFT')
            # The same distance in from the latch edge on every door,
            # slab or five-piece. Five-piece doors used to center the
            # pull on the latch stile instead, which put a slab door and
            # a five-piece door beside each other at different distances
            # from their edges and moved the figure with the stile
            # width. One figure holds them together, and set in far
            # enough it sits on the stile clear of the rail miter.
            offset = h_edge
            if hinge == 'LEFT':
                x = width - offset
            else:
                x = offset
            # Base / Tall / Upper, each measured from somewhere
            # different: BASE holds the pull down from the TOP edge,
            # UPPER and TALL hold it up from the BOTTOM edge. On Auto
            # the rule is read off the door as the reference read it: starting
            # more than 30" off the floor it is an UPPER, taller than
            # 50" a TALL, otherwise a BASE. Naming one instead holds
            # the door to it.
            # An opening that has taken the vertical figure over feeds
            # it to whichever of the three the door lands on, so the one
            # number reads from the right edge either way. Tall is
            # measured up from the door bottom like Upper, as the reference
            # measured it ("Distance from Bottom of Tall Door").
            # Clamped to stay on the front.
            rule, bottom_w = door_pull_rule(front, opening, op, height)
            if (door_v is not None and opening is not None
                    and not opening.get(PROP_PULL_V_FROM_BOTTOM)):
                # The old test read the room's Tall figure as a height
                # off the floor: the figure as saved, where the room's
                # has since been read over (migrate_saved_layout).
                try:
                    v_tall_old = float(cp.get(PROP_PULL_TALL_LEGACY,
                                              v_tall))
                except Exception:
                    v_tall_old = v_tall
                door_v = _convert_legacy_pull_v(
                    opening, op, door_v, rule, bottom_w, height, half,
                    v_tall_old, v_base)
            if rule == 'MIDDLE':
                y = height / 2.0
            elif door_v is not None:
                # A figure the opening typed in is read the same way the
                # room's is for whichever convention the door landed on:
                # down from the top on BASE, up from the bottom on TALL
                # and UPPER. The box says which, so the
                # number means one thing.
                if rule == 'BASE':
                    y = height - door_v - half
                else:
                    y = door_v + half
            elif rule == 'BASE':
                y = height - v_base - half
            elif rule == 'TALL':
                y = v_tall + half
                if (door_pull_choice(front, op) == 'AUTO'
                        and bottom_w > const.DOOR_PULL_TALL_RAISED):
                    # Standing on a drawer bank: the tall figure is
                    # taken off the floor, no lower on the door than an
                    # upper's pull would sit.
                    y = max(v_tall - bottom_w, v_upper) + half
            else:                                   # UPPER
                y = v_upper + half
            y = min(max(y, half), max(height - half, half))
            rot = (math.radians(-90.0), 0.0, math.radians(90.0))
            # As the reference turned them on a door (add_door_pull): a dropped
            # pull hangs across the door the way it does on a drawer, a
            # modern knob is turned the other way, and an edge pull sits
            # on the latch edge (the reference zeroed the From Edge figure for
            # one), turned to wrap it.
            stem = pulls_closets.current_pull_stem(selection).upper()
            if pulls_closets.is_edge_pull(stem):
                x = width if hinge == 'LEFT' else 0.0
                rot = (math.radians(-90.0), 0.0,
                       math.radians(-90.0 if hinge == 'LEFT' else 90.0))
            elif stem in ('DROPPED KNOB', 'DROPPED 160'):
                # (DROPPED MODERN 128 stays upright, as the reference left it.)
                rot = (math.radians(-90.0), 0.0, 0.0)
                # Lying across the door it can be wider than the From
                # Edge figure leaves room for (a DROPPED 160 hung 2"
                # off a door in the reference): its end is kept 1/4" inside.
                offset = max(h_edge, half + units.inch(0.25))
                x = width - offset if hinge == 'LEFT' else offset
            elif stem == 'MODERN KNOB':
                rot = (math.radians(-90.0), 0.0, math.radians(180.0))

        # One pull, or a pair straddling the middle of the front where
        # the opening has asked for two.
        if double and kind in ('drawer', 'hamper'):
            offsets = (-pull_spacing / 2.0, pull_spacing / 2.0)
        else:
            offsets = (0.0,)
        existing.sort(key=lambda o: o.get('hb_pull_index', 0))
        while len(existing) > len(offsets):
            bpy.data.objects.remove(existing.pop(), do_unlink=True)
        while len(existing) < len(offsets):
            inst = bpy.data.objects.new(f"Pull - {front.name}",
                                        pull_obj.data)
            bpy.context.scene.collection.objects.link(inst)
            inst.parent = front
            inst['hb_part_role'] = 'PULL'
            inst['IS_CABINET_PULL'] = True
            existing.append(inst)
        # A back-side front faces the other way out of the same frame:
        # half a turn about its own up axis points the pull out of the
        # -Z face. Across and up are unchanged, so the hinge rules above
        # still hold the pull off the hinge edge.
        if back_side:
            from mathutils import Euler, Matrix
            flip = Matrix.Rotation(math.pi, 3, 'Y')
            rot = (flip @ Euler(rot).to_matrix()).to_euler()
        # Everything above is worked out in the face's own terms -
        # across, up, out. A front cut length-up sits in a frame turned
        # a quarter about that face, so the answer is turned with it on
        # the way out rather than worked out twice.
        if length_up:
            from mathutils import Euler, Matrix
            turn = Matrix.Rotation(math.radians(90.0), 3, 'Z')
            rot = (turn @ Euler(rot).to_matrix()).to_euler()
        for i, dx in enumerate(offsets):
            inst = existing[i]
            if inst.data is not pull_obj.data:
                inst.data = pull_obj.data
            # Model name rides the instance (the mesh datablock name is
            # the asset's internal name) - downstream reports key on it.
            inst['hb_pull_index'] = i
            inst['hb_pull_name'] = pulls_closets.current_pull_stem(
                selection)
            across, up = x + dx, y
            if length_up:
                inst.location = (height - up, across, z)
            else:
                inst.location = (across, up, z)
            inst.rotation_euler = rot

    def _reconcile_adj_shelves(self, opening):
        op = opening.hb_closet_opening
        qty = max(0, int(op.adj_shelf_qty))
        # An opening that has shelves deals them by its height - one
        # per foot, the prior library's rule - so a resize re-deals
        # the count. A count someone has taken over (the dialog's
        # padlock, or stepping the count by hand) holds instead. An
        # opening with no shelves stays empty either way.
        # getattr: the padlock is a newer setting than some running
        # sessions' property group - absent reads as following.
        if qty and not getattr(op, 'unlock_adj_qty', False):
            qty = default_adj_shelf_qty(opening)
            if qty != int(op.adj_shelf_qty):
                op.adj_shelf_qty = qty
        # A shelf someone put at a height of their own is not one of
        # the opening's: the count neither deals it nor takes it away.
        existing = [c for c in opening.children
                    if c.get('hb_part_role') == PART_ROLE_ADJ_SHELF
                    and not c.get(PROP_SHELF_HELD)]
        existing.sort(key=lambda o: o.get('hb_adj_index', 0))
        while len(existing) > qty:
            bpy.data.objects.remove(existing.pop(), do_unlink=True)
        # A shelf left without a finish (dealt by a path that never
        # painted it) has no board to cut or price from: give it the
        # room's finish now. Shelves just dealt are painted when this
        # recalc finishes.
        bare = [o for o in existing
                if o not in _NEW_PARTS
                and GeoNodeCutpart(o).get_input('Top Surface') is None]
        while len(existing) < qty:
            obj = add_fixed_shelf(opening, 0.0, role=PART_ROLE_ADJ_SHELF)
            obj['hb_adj_index'] = len(existing)
            existing.append(obj)
        if bare:
            from . import materials_closets
            materials_closets.finish_parts(bare)

    def _reconcile_slanted_shelves(self, opening):
        """Slanted shoe shelves: create/remove tilted shelves to match the
        quantity, each carrying a metal shoe fence child (removed with it).
        Positions and angle come from the layout pass."""
        qty = max(0, int(opening.hb_closet_opening.slant_qty))
        existing = [c for c in opening.children
                    if c.get('hb_part_role') == PART_ROLE_SLANTED_SHELF]
        existing.sort(key=lambda o: o.get('hb_slant_index', 0))
        while len(existing) > qty:
            _remove_part_tree(existing.pop())  # shelf + its fence child
        while len(existing) < qty:
            shelf = CabinetPart()
            shelf.create('Slanted Shelf')
            shelf.obj.parent = opening
            shelf.obj['hb_part_role'] = PART_ROLE_SLANTED_SHELF
            shelf.obj['hb_slant_index'] = len(existing)
            shelf.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            shelf.set_input('Mirror Y', True)
            fence = CabinetPart()
            fence.create('Shoe Fence')
            fence.obj.parent = shelf.obj
            fence.obj['hb_part_role'] = PART_ROLE_SHOE_FENCE
            fence.set_input('Mirror Y', True)
            existing.append(shelf.obj)

    def _make_front(self, opening, name, role, side):
        """Vertical slab front. rot_x 90 stands the part up (thickness
        extrudes -Y); BACK-side fronts Mirror Z to extrude +Y instead."""
        front = CabinetPart()
        front.create(name)
        front.obj.parent = opening
        front.obj['hb_part_role'] = role
        front.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        front.obj.rotation_euler.x = math.radians(90)
        if side == 'BACK':
            front.set_input('Mirror Z', True)
        return front.obj

    def _reconcile_bay_doors(self, bay_obj, side):
        """Bay-wide doors: parented to the bay cage, hb_bay_door=1, on
        one face of it each (a double island has two). Each face keeps
        to its own doors - counting the other face's as its own had the
        back's empty swing remove the front's on every solve."""
        swing = bay_door_swing(bay_obj, side)
        qty = FRONT_QTY_BY_SWING.get(swing, 0)
        existing = [c for c in bay_obj.children
                    if c.get('hb_part_role') == PART_ROLE_DOOR
                    and c.get('hb_bay_door')
                    and c.get(PROP_BAY_DOOR_SIDE, 'FRONT') == side]
        existing.sort(key=lambda o: o.get('hb_door_index', 0))
        hamper = 1 if swing == 'TILT_OUT' else 0
        name = 'Hamper Front' if hamper else 'Door'
        while len(existing) > qty:
            _remove_part_tree(existing.pop())  # front + its pull
        while len(existing) < qty:
            front = CabinetPart()
            front.create(name)
            front.obj.parent = bay_obj
            front.obj['hb_part_role'] = PART_ROLE_DOOR
            front.obj['hb_bay_door'] = 1
            front.obj[PROP_BAY_DOOR_SIDE] = side
            front.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            front.obj.rotation_euler.x = math.radians(90)
            if side == 'BACK':
                front.set_input('Mirror Z', True)
            front.obj['hb_door_index'] = len(existing)
            front.obj['hb_is_hamper'] = hamper
            existing.append(front.obj)
        for i, obj in enumerate(existing):
            # Turning the hamper on or off under a front that is already
            # hanging has to reach that front: the pull it carries and
            # the edge it hinges on both read this, and only the build
            # above used to set it. Renamed with it so the outliner says
            # what the part is, and only when it actually changes, to
            # keep Blender from walking the numeric suffix every solve.
            if obj.get('hb_is_hamper', 0) != hamper:
                obj['hb_is_hamper'] = hamper
                obj.name = name
            if obj.get('hb_is_hamper'):
                obj['hb_hinge'] = 'BOTTOM'
            elif swing == 'DOUBLE':
                obj['hb_hinge'] = 'LEFT' if i == 0 else 'RIGHT'
            elif swing == 'LIFT_UP':
                obj['hb_hinge'] = 'TOP'
            else:
                obj['hb_hinge'] = swing or 'LEFT'
        return existing

    def _layout_bay_doors(self, bay_obj, side, bay, base_y, o_depth,
                          scene_props):
        doors = self._reconcile_bay_doors(bay_obj, side)
        if not doors:
            return
        # A door across a whole bay has no opening of its own, so it
        # takes the room's overlays as they come.
        self._layout_cover_doors(
            doors, side, bay['width'], bay['interior_z'],
            bay['interior_h'], base_y, o_depth,
            front_overlays(scene_props), scene_props)

    def _layout_cover_doors(self, doors, side, width, floor_z, interior_h,
                            base_y, o_depth, overlays, scene_props):
        """Lay out doors hung on the bay: over ``interior_h`` of clear
        space standing on ``floor_z``, the bay's whole width."""
        lo, ro, to, bo = overlays
        h_gap = scene_props.horizontal_gap
        # The back face's doors stand off the bay's back the way its
        # openings' doors do, extruding away from it (Mirror Z).
        if side == 'BACK':
            front_y = base_y + scene_props.door_to_cabinet_gap
        else:
            front_y = base_y - o_depth - scene_props.door_to_cabinet_gap
        full = width + lo + ro
        leaf = (full - h_gap) / 2.0 if len(doors) == 2 else full
        d_h = interior_h + to + bo
        for i, child in enumerate(doors):
            x = -lo + i * (leaf + h_gap)
            # Cut length-up like an opening's doors, so the grain runs
            # down the door on the sheet; the origin is the top edge.
            z = floor_z - bo + d_h
            child[PROP_FRONT_LENGTH_UP] = 1
            child.location = (x, front_y, z)
            child.rotation_euler = (math.radians(90),
                                    math.radians(90), 0.0)
            # A bay-wide door has no opening cage over it, so it carries
            # the clear width and the bay-local floor of what it covers
            # for whatever needs the opening behind it (hamper basket
            # and flap-stay drilling).
            child[PROP_COVER_WIDTH] = width
            child[PROP_COVER_BOTTOM_Z] = floor_z
            part = GeoNodeCutpart(child)
            part.set_input('Length', d_h)
            part.set_input('Width', leaf)
            part.set_input('Thickness', const.FRONT_THICKNESS)
            _stamp_warning(child, _door_size_warning(
                leaf, interior_h + to + bo,
                child.get('hb_hinge', 'LEFT'), width))
            _apply_front_style(child, is_drawer=False)
            _stash_door_closed(child, x, front_y, z, leaf, side,
                               height=interior_h + to + bo)
            self._layout_hamper_basket(
                child, width, floor_z,
                front_y + (scene_props.door_to_cabinet_gap
                           if side == 'FRONT'
                           else -scene_props.door_to_cabinet_gap),
                side)
            self._position_front_pull(
                child, 'hamper' if child.get('hb_is_hamper') else 'door',
                side)
            apply_door_open(child, current_open_frac(child))

    def _mark_door_spans(self, bay_obj, side, openings, spans):
        """Stamp which openings a neighbour's door (or their own, running
        on) covers, and hand a door over between its opening and the bay
        as its reach is switched on and off, so it keeps its style."""
        role = {}
        for row, cover in spans.items():
            for k in cover:
                role[k] = 'OWN' if k == row else 'COVERED'
        rows = _opening_rows(bay_obj, side)
        for opening in openings:
            row = int(opening.get('hb_opening_index', 0))
            mark = role.get(row) if rows.get(row) is opening else None
            if mark:
                opening[PROP_DOOR_SPAN] = mark
            elif PROP_DOOR_SPAN in opening:
                del opening[PROP_DOOR_SPAN]
        for door in [c for c in bay_obj.children if c.get(PROP_SPAN_DOOR)
                     and c.get(PROP_BAY_DOOR_SIDE, 'FRONT') == side]:
            row = int(door.get(PROP_SPAN_ROW, -1))
            if row in spans:
                continue
            opening = rows.get(row)
            if (opening is None or opening.get(PROP_DOOR_SPAN)
                    or bay_door_swing(bay_obj, side)
                    or not opening.hb_closet_opening.door_swing):
                _remove_part_tree(door)
                continue
            for key in (PROP_SPAN_DOOR, PROP_SPAN_ROW, PROP_BAY_DOOR_SIDE,
                        PROP_COVER_WIDTH, PROP_COVER_BOTTOM_Z):
                if key in door:
                    del door[key]
            door.parent = opening
        for row in spans:
            for door in [c for c in rows[row].children
                         if c.get('hb_part_role') == PART_ROLE_DOOR]:
                door.parent = bay_obj
                door[PROP_SPAN_DOOR] = 1
                door[PROP_SPAN_ROW] = row
                door[PROP_BAY_DOOR_SIDE] = side

    def _layout_span_doors(self, bay_obj, side, bay, base_y, o_depth,
                           scene_props, spans, bottoms, tops):
        """The doors that cover an opening and its neighbours. They hang
        on the bay, as a bay-wide door does, so everything that reads a
        door with no one opening behind it reads these too; their pulls
        follow the room's settings."""
        rows = _opening_rows(bay_obj, side)
        for row, cover in spans.items():
            opening = rows[row]
            swing = opening.hb_closet_opening.door_swing
            doors = sorted(
                (c for c in bay_obj.children if c.get(PROP_SPAN_DOOR)
                 and c.get(PROP_BAY_DOOR_SIDE, 'FRONT') == side
                 and int(c.get(PROP_SPAN_ROW, -1)) == row),
                key=lambda o: o.get('hb_door_index', 0))
            qty = FRONT_QTY_BY_SWING.get(swing, 0)
            while len(doors) > qty:
                _remove_part_tree(doors.pop())
            while len(doors) < qty:
                door = self._make_front(bay_obj, 'Door', PART_ROLE_DOOR,
                                        side)
                door[PROP_SPAN_DOOR] = 1
                door[PROP_SPAN_ROW] = row
                door[PROP_BAY_DOOR_SIDE] = side
                door['hb_door_index'] = len(doors)
                doors.append(door)
            for i, door in enumerate(doors):
                door['hb_is_hamper'] = 0
                if swing == 'DOUBLE':
                    door['hb_hinge'] = 'LEFT' if i == 0 else 'RIGHT'
                else:
                    door['hb_hinge'] = 'TOP' if swing == 'LIFT_UP' else swing
            floor = bottoms[cover[0]]
            self._layout_cover_doors(
                doors, side, bay['width'], bay['interior_z'] + floor,
                max(tops[cover[-1]] - floor, 0.01), base_y, o_depth,
                front_overlays(scene_props, opening), scene_props)

    def _reconcile_doors(self, opening, side):
        # A bay-wide door supersedes opening doors on its side.
        bay = find_bay_cage(opening)
        if bay is not None and bay_door_swing(bay, side):
            swing = ''
        elif opening.get(PROP_DOOR_SPAN):
            # Its own door hangs on the bay (_layout_span_doors), or a
            # neighbour's covers it.
            swing = ''
        else:
            swing = opening.hb_closet_opening.door_swing
        qty = FRONT_QTY_BY_SWING.get(swing, 0)
        existing = [c for c in opening.children
                    if c.get('hb_part_role') == PART_ROLE_DOOR]
        existing.sort(key=lambda o: o.get('hb_door_index', 0))
        hamper = 1 if swing == 'TILT_OUT' else 0
        name = 'Hamper Front' if hamper else 'Door'
        while len(existing) > qty:
            _remove_part_tree(existing.pop())  # front + its pull
        while len(existing) < qty:
            obj = self._make_front(opening, name, PART_ROLE_DOOR, side)
            obj['hb_door_index'] = len(existing)
            obj['hb_is_hamper'] = hamper
            existing.append(obj)
        # Hinge side per leaf (drives pull placement + open swing): a
        # tilt-out hamper hinges at the BOTTOM; a DOUBLE pair hinges
        # outward so the pulls meet at the center; a lift-up door hinges
        # at the TOP; singles hinge on their swing side.
        for i, obj in enumerate(existing):
            # Turning a front that is already hanging from a door into
            # a tilt-out has to reach that front: the pull it carries
            # and the edge it hinges on both read this. Renamed with it
            # so the outliner says what the part is, and only when it
            # actually changes, to keep Blender from walking the
            # numeric suffix every solve.
            if obj.get('hb_is_hamper', 0) != hamper:
                obj['hb_is_hamper'] = hamper
                obj.name = name
            if obj.get('hb_is_hamper'):
                obj['hb_hinge'] = 'BOTTOM'
            elif swing == 'DOUBLE':
                obj['hb_hinge'] = 'LEFT' if i == 0 else 'RIGHT'
            elif swing == 'LIFT_UP':
                obj['hb_hinge'] = 'TOP'
            else:
                obj['hb_hinge'] = swing or 'LEFT'

    def _reconcile_drawers(self, opening, side):
        qty = max(0, int(opening.hb_closet_opening.drawer_qty))
        fronts = [c for c in opening.children
                  if c.get('hb_part_role') == PART_ROLE_DRAWER_FRONT
                  and not c.get('hb_rollout')]
        boxes = [c for c in opening.children
                 if c.get('hb_part_role') == PART_ROLE_DRAWER_BOX
                 and not c.get('hb_rollout')]
        fronts.sort(key=lambda o: o.get('hb_drawer_index', 0))
        boxes.sort(key=lambda o: o.get('hb_drawer_index', 0))
        while len(fronts) > qty:
            _remove_part_tree(fronts.pop())  # front + its pull
        while len(boxes) > qty:
            bpy.data.objects.remove(boxes.pop(), do_unlink=True)
        while len(fronts) < qty:
            obj = self._make_front(opening, 'Drawer Front',
                                   PART_ROLE_DRAWER_FRONT, side)
            obj['hb_drawer_index'] = len(fronts)
            fronts.append(obj)
        # A bank pasted from another opening arrives with the heights
        # its drawers were holding. They are handed over as the fronts
        # come into being and the note is torn up, so a paste lands on
        # the sizes that were copied and nothing is left to re-apply.
        pins = opening.get(PROP_PASTED_FRONT_PINS)
        if pins is not None:
            flat = list(pins)
            for front, (h, lk) in zip(fronts, zip(flat[::2], flat[1::2])):
                front[PROP_FRONT_HEIGHT] = float(h)
                front[PROP_UNLOCK_FRONT_HEIGHT] = int(lk)
            del opening[PROP_PASTED_FRONT_PINS]
        trays = opening.get(PROP_PASTED_FRONT_TRAYS)
        if trays is not None:
            for front, color in zip(fronts, str(trays).split('|')):
                if color and color != 'NONE':
                    front[PROP_JEWELRY_TRAY] = color
                elif PROP_JEWELRY_TRAY in front:
                    del front[PROP_JEWELRY_TRAY]
            del opening[PROP_PASTED_FRONT_TRAYS]
        while len(boxes) < qty:
            box = GeoNodeDrawerBox()
            box.create('Drawer Box')
            box.obj.parent = opening
            box.obj['hb_part_role'] = PART_ROLE_DRAWER_BOX
            box.obj['hb_drawer_index'] = len(boxes)
            boxes.append(box.obj)
        # The bank carries its own shelf on top. The prior library
        # capped a stack that way, and a bank that stops short of the
        # top of its opening needs it: without one the drawers are open
        # to whatever is above them.
        caps = [c for c in opening.children if c.get(PROP_DRAWER_CAP)]
        want_cap = 1 if qty else 0
        while len(caps) > want_cap:
            bpy.data.objects.remove(caps.pop(), do_unlink=True)
        while len(caps) < want_cap:
            cap = CabinetPart()
            cap.create('Drawer Cap Shelf')
            cap.obj.parent = opening
            cap.obj['hb_part_role'] = PART_ROLE_FIXED_SHELF
            cap.obj[PROP_DRAWER_CAP] = 1
            cap.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            cap.set_input('Mirror Y', True)
            caps.append(cap.obj)
        # One stretcher between each drawer and the next, so a stack
        # of n carries n-1 of them: the shelf above the stack caps
        # the top and the opening carries the bottom drawer.
        want_s = max(qty - 1, 0)
        strchs = [c for c in opening.children
                  if c.get('hb_part_role') == PART_ROLE_DRAWER_STRETCHER]
        strchs.sort(key=lambda o: o.get('hb_stretcher_index', 0))
        while len(strchs) > want_s:
            bpy.data.objects.remove(strchs.pop(), do_unlink=True)
        while len(strchs) < want_s:
            part = CabinetPart()
            part.create('Drawer Stretcher')
            part.obj.parent = opening
            part.obj['hb_part_role'] = PART_ROLE_DRAWER_STRETCHER
            part.obj['hb_stretcher_index'] = len(strchs)
            part.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            part.set_input('Mirror Y', True)
            strchs.append(part.obj)

    def _reconcile_rollouts(self, opening):
        """Pullout trays: drawer boxes on slides with no fronts, as the
        prior library built them. Same box part and role as a drawer box
        (tagged hb_rollout so the drawer reconciler leaves them alone);
        the opening layout spaces them. A tray front an older file
        carries is taken off, pull and all."""
        qty = max(0, int(opening.hb_closet_opening.rollout_qty))
        boxes = [c for c in opening.children
                 if c.get('hb_part_role') == PART_ROLE_DRAWER_BOX
                 and c.get('hb_rollout')]
        boxes.sort(key=lambda o: o.get('hb_rollout_index', 0))
        while len(boxes) > qty:
            bpy.data.objects.remove(boxes.pop(), do_unlink=True)
        while len(boxes) < qty:
            box = GeoNodeDrawerBox()
            box.create('Rollout Tray')
            box.obj.parent = opening
            box.obj['hb_part_role'] = PART_ROLE_DRAWER_BOX
            box.obj['hb_rollout'] = 1
            box.obj['hb_rollout_index'] = len(boxes)
            boxes.append(box.obj)
        for front in [c for c in opening.children
                      if c.get('hb_part_role') == PART_ROLE_DRAWER_FRONT
                      and c.get('hb_rollout')]:
            _remove_part_tree(front)

    # -------------------------------------------------------------
    # Accessories
    # -------------------------------------------------------------
    def _layout_hamper_basket(self, front, width, floor_z, face_y,
                              side):
        """Hang the tilt-out hamper's frame and bags behind its front.

        The bags are the catalog's Tilt Out Hamper, at the largest
        width it is bought in that the opening takes; an opening
        narrower than the narrowest gets none (the reference hid its bags under
        18" - the front already warns about that). They
        are a child of the front so they tilt out with it, set where
        they stand with the front shut: centred across the opening,
        just behind its face, bags hanging to the opening floor. A
        front that is no longer a hamper loses them."""
        from . import accessories_closets as acc
        found = [c for c in front.children
                 if c.get('hb_part_role') == PART_ROLE_HAMPER_MODEL]
        acc_def = (acc.get(HAMPER_ACCESSORY_KEY)
                   if front.get('hb_is_hamper') else None)
        band = path = None
        if acc_def is not None and acc_def.bands:
            fits = [b for b in acc_def.bands if b[1] <= width + 0.0005]
            if fits:
                band = max(fits, key=lambda b: b[1])
                path = acc_def.path_for(band)
        if band is None or not acc.model_is_installed(path):
            for obj in found:
                _remove_part_tree(obj)
            return
        model = found[0] if found else None
        if model is not None and model.get(PROP_ACCESSORY_MODEL) != band[2]:
            _remove_part_tree(model)
            model = None
        if model is None:
            model = acc.instance_accessory_model(path, 'Hamper Bags')
            if model is None:
                return
            bpy.context.scene.collection.objects.link(model)
            model.parent = front
            model['hb_part_role'] = PART_ROLE_HAMPER_MODEL
            model[PROP_ACCESSORY_MODEL] = band[2]
            model['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        for obj in found[1:]:
            _remove_part_tree(obj)
        color, fabric, _missing = acc.default_finish(acc_def, None,
                                                     band[2])
        acc.apply_finish(model, color, fabric)
        # Placed in the front's own parent frame, undoing where the
        # front sits shut (its stashed pivot, stood up 90 degrees), so
        # the bags follow the front as it tilts.
        shut = (Matrix.Translation((front['hb_door_cx'],
                                    front['hb_door_cy'],
                                    front['hb_door_cz']))
                @ Matrix.Rotation(math.radians(90.0), 4, 'X'))
        if front.get(PROP_FRONT_LENGTH_UP):
            # Cut length-up: the shut frame is also turned a quarter
            # about the face (Euler 90, 90, 0).
            shut = (Matrix.Translation((front['hb_door_cx'],
                                        front['hb_door_cy'],
                                        front['hb_door_cz']))
                    @ Matrix.Rotation(math.radians(90.0), 4, 'Y')
                    @ Matrix.Rotation(math.radians(90.0), 4, 'X'))
        model.matrix_parent_inverse = shut.inverted()
        # The bag set's top hangs 4" under the top of the front (reference
        # Hamper: door_height - 4"), wherever the front stands.
        if front.get(PROP_FRONT_LENGTH_UP):
            front_top = float(front['hb_door_cz'])
        else:
            front_top = (float(front['hb_door_cz'])
                         + float(front.get('hb_door_h', 0.0)))
        model.location = (width / 2.0, face_y,
                          front_top - HAMPER_BAG_BELOW_TOP)
        # A back-side front faces +Y, so its bags run back the other way.
        model.rotation_euler = (0.0, 0.0,
                                math.pi if side == 'BACK' else 0.0)

    def _acc_part(self, cage, name, role, kids, rotate_x=False):
        """Find-or-create one melamine child under an accessory cage,
        matched on role + name so an accessory can carry several."""
        for c in kids.get(role, ()):
            if c.get('hb_acc_part') == name:
                return c
        part = CabinetPart()
        part.create(name)
        part.set_input('Mirror Y', True)
        part.obj.parent = cage
        part.obj['hb_part_role'] = role
        part.obj['hb_acc_part'] = name
        part.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        if rotate_x:
            part.obj.rotation_euler.x = math.radians(90)
        kids.setdefault(role, []).append(part.obj)
        return part.obj

    def _placeholder_material(self):
        """The one red material every placeholder shares."""
        name = const.ACCESSORY_PLACEHOLDER_MATERIAL
        mat = bpy.data.materials.get(name)
        if mat is None:
            mat = bpy.data.materials.new(name)
            mat.use_nodes = True
            mat.diffuse_color = const.ACCESSORY_PLACEHOLDER_COLOR
            bsdf = mat.node_tree.nodes.get('Principled BSDF')
            if bsdf is not None:
                bsdf.inputs['Base Color'].default_value = (
                    const.ACCESSORY_PLACEHOLDER_COLOR)
                if 'Roughness' in bsdf.inputs:
                    bsdf.inputs['Roughness'].default_value = 0.9
        return mat

    def _acc_custom_box(self, cage, kids, width, depth, height):
        """A custom accessory drawn as what it is known to be: a box
        the size of the space it takes, with its name on the front."""
        found = kids.get(PART_ROLE_CUSTOM_BOX) or ()
        box = found[0] if found else None
        if box is None:
            mesh = bpy.data.meshes.new('Custom Accessory')
            box = bpy.data.objects.new('Custom Accessory', mesh)
            bpy.context.scene.collection.objects.link(box)
            box.parent = cage
            box.matrix_parent_inverse.identity()
            box['hb_part_role'] = PART_ROLE_CUSTOM_BOX
            box['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            kids.setdefault(PART_ROLE_CUSTOM_BOX, []).append(box)
        # The cage is drawn back from the front: y runs 0 (back) to
        # -depth (front), the way the opening's own does.
        w, d, h = width, -depth, height
        verts = [(0, 0, 0), (w, 0, 0), (w, d, 0), (0, d, 0),
                 (0, 0, h), (w, 0, h), (w, d, h), (0, d, h)]
        faces = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1),
                 (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
        box.data.clear_geometry()
        box.data.from_pydata(verts, [], faces)
        box.data.update()
        box.color = CUSTOM_BOX_COLOR
        name = custom_accessory_name(cage)
        found = kids.get(PART_ROLE_CUSTOM_LABEL) or ()
        label = found[0] if found else None
        if label is None:
            curve = bpy.data.curves.new('Custom Accessory Label', 'FONT')
            label = bpy.data.objects.new('Custom Accessory Label', curve)
            bpy.context.scene.collection.objects.link(label)
            label.parent = cage
            label.matrix_parent_inverse.identity()
            label['hb_part_role'] = PART_ROLE_CUSTOM_LABEL
            label.data.align_x = 'CENTER'
            label.data.align_y = 'CENTER'
            kids.setdefault(PART_ROLE_CUSTOM_LABEL, []).append(label)
        if label.data.body != name:
            label.data.body = name
        label.data.size = max(min(height * 0.3, inch(2.0)), inch(0.5))
        # Standing on the front face, reading from the room.
        label.location = (w / 2.0, d - 0.001, h / 2.0)
        label.rotation_euler = (math.radians(90), 0.0, 0.0)
        label.color = (0.0, 0.0, 0.0, 1.0)

    def _acc_placeholder(self, cage, want, kids):
        """A red block standing in for a model that is not installed.

        It is drawn at the size the accessory claims rather than at
        the shape of the thing, because the shape is exactly what is
        not known here. What it is good for is seeing that the space
        has been taken and by roughly what - and seeing, plainly, that
        a model is missing."""
        found = kids.get(PART_ROLE_ACCESSORY_BLOCK) or ()
        block = found[0] if found else None
        if not want:
            if block is not None:
                _remove_part_tree(block)
                kids.pop(PART_ROLE_ACCESSORY_BLOCK, None)
            return None
        if block is None:
            mesh = bpy.data.meshes.new('Accessory Placeholder')
            block = bpy.data.objects.new('Accessory Placeholder', mesh)
            bpy.context.scene.collection.objects.link(block)
            block.parent = cage
            block.matrix_parent_inverse.identity()
            block['hb_part_role'] = PART_ROLE_ACCESSORY_BLOCK
            block['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            block.data.materials.append(self._placeholder_material())
            kids.setdefault(PART_ROLE_ACCESSORY_BLOCK,
                            []).append(block)
        # Red twice over: the material for a lit view, and the object
        # colour for the solid one. Most of the time a closet is drawn
        # in solid shading, where the material is not what is shown,
        # and a stand-in that reads as ordinary melamine is worse than
        # no stand-in at all.
        block.color = const.ACCESSORY_PLACEHOLDER_COLOR
        return block

    def _stretch_model(self, model, width):
        """Pull a telescoping model out to a width.

        The markers are what the mesh is hung off: the far one goes to
        the width and the middle one to half of it, and the ends keep
        their own shape rather than being stretched along with
        everything between them. Only how far along they sit is
        touched - across and up they stay where the model was drawn
        with them, or the mesh is pulled out of shape. Says whether it
        found a rig to pull."""
        markers = [c for c in model.children
                   if c.get('hb_part_role') == PART_ROLE_ACCESSORY_RIG]
        if not markers:
            # A built model has no rig to pull: it is drawn again at
            # the width instead, where the builders know it.
            from . import accessories_closets as acc
            return acc.restretch_builtin(model, width)
        far = max(markers, key=lambda o: o.get('hb_rig_x', 0.0))
        for marker in markers:
            marker.location.x = (width if marker is far
                                 else width / 2.0)
        return True

    def _fit_cage_to_model(self, cage, kids, span_x=0.0):
        """Pull the cage in around the model it is showing.

        The cage is what a person clicks on and what they see selected,
        so it wants to be the box the thing actually fills. Sized to
        the space the accessory reserves instead, it reads wrong: a
        shoe organizer floats in the middle of a box half again its
        height, and a mirror gets a box around its bottom two inches.

        Where the cage sits is also where the accessory sits, so the
        model is moved back by exactly as much as the cage moves and
        stays where it was put. The space the accessory reserves is
        still what the fit warnings are worked out from - that is a
        different question from what is drawn round it."""
        found = kids.get(PART_ROLE_ACCESSORY_MODEL) or ()
        if not found:
            return False
        model = found[0]
        # Built from what has just been set rather than read off the
        # object: matrix_local is worked out by the depsgraph and is
        # still a step behind at this point in the pass.
        mat = Matrix.LocRotScale(model.location, model.rotation_euler,
                                 model.scale)
        corners = [mat @ Vector(c) for c in model.bound_box]
        lo_x = min(c.x for c in corners)
        lo_y = min(c.y for c in corners)
        lo_z = min(c.z for c in corners)
        hi_x = max(c.x for c in corners)
        hi_y = max(c.y for c in corners)
        hi_z = max(c.z for c in corners)
        if span_x > 0.0:
            # A telescoping model is pulled out by its markers, and a
            # bounding box is read off the mesh before that happens -
            # so how wide it has ended up is known here rather than
            # measured. Across and up it does not change, so those are
            # still read off the box.
            hi_x = lo_x + span_x
        if hi_x - lo_x <= 0.0 or hi_z - lo_z <= 0.0:
            return False
        # The cage runs +X, -Y and +Z from its own origin, so its
        # corner is the model's low X, high Y, low Z.
        shift = Vector((lo_x, hi_y, lo_z))
        # The shift is measured in the cage's own frame; a cage that
        # is turned (a corner unit's side wing) moves along its turned
        # axes, not its parent's.
        cage.location = cage.location + (
            cage.rotation_euler.to_matrix() @ shift)
        model.location = model.location - shift
        geo = GeoNodeCage(cage)
        geo.set_input('Dim X', hi_x - lo_x)
        geo.set_input('Dim Y', hi_y - lo_y)
        geo.set_input('Dim Z', hi_z - lo_z)
        return True

    def _size_placeholder(self, kids, width, depth, height):
        """Rewrite the block to fill the space it stands for.

        The mesh is rebuilt rather than scaled, so the cage and the
        block read the same size in every list that measures them -
        but only when the size has actually changed. Rebuilding eight
        vertices is cheap; rebuilding them for every accessory on
        every recalculation is not."""
        found = kids.get(PART_ROLE_ACCESSORY_BLOCK) or ()
        block = found[0] if found else None
        if block is None:
            return
        size = (round(width, 7), round(depth, 7), round(height, 7))
        if tuple(block.get('hb_block_size', ())) == size:
            return
        block['hb_block_size'] = size
        verts = [(0.0, 0.0, 0.0), (width, 0.0, 0.0),
                 (width, -depth, 0.0), (0.0, -depth, 0.0),
                 (0.0, 0.0, height), (width, 0.0, height),
                 (width, -depth, height), (0.0, -depth, height)]
        faces = [(0, 1, 2, 3), (7, 6, 5, 4), (0, 4, 5, 1),
                 (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
        mesh = block.data
        mesh.clear_geometry()
        mesh.from_pydata(verts, [], faces)
        mesh.update()

    def _acc_model(self, cage, acc_def, kids):
        """The bought model under an accessory cage, or None.

        The catalog says which model an accessory should be showing
        and where that model is on this machine. When it is not here -
        nothing is offering closet accessories, or this particular one
        has not been installed - any model already hanging is taken
        off and a block is drawn in its place. The accessory still
        holds its space and still measures either way."""
        from . import accessories_closets as acc
        found = kids.get(PART_ROLE_ACCESSORY_MODEL) or ()
        existing = found[0] if found else None
        want = accessory_model_path_for(cage, acc_def)
        if not acc.model_is_installed(want):
            if existing is not None:
                _remove_part_tree(existing)
                kids.pop(PART_ROLE_ACCESSORY_MODEL, None)
            # Nothing to draw, so the space is drawn instead.
            self._acc_placeholder(cage, True, kids)
            return None
        name = accessory_model_name(cage, acc_def)
        if existing is not None:
            if existing.get(PROP_ACCESSORY_MODEL) == name:
                # Squared up on the way past, so a model that
                # was brought in turned - by an older build of
                # this library, or by hand - comes back straight.
                existing.rotation_euler = (0.0, 0.0, 0.0)
                self._acc_placeholder(cage, False, kids)
                acc.apply_finish(existing,
                                 cage.get(PROP_ACCESSORY_COLOR, ''),
                                 cage.get(PROP_ACCESSORY_FABRIC, ''))
                return existing
            # The width was changed under it. These are bought at a
            # set size rather than stretched, so a different width is
            # a different thing and the old one comes out.
            _remove_part_tree(existing)
            kids.pop(PART_ROLE_ACCESSORY_MODEL, None)
        markers = ()
        if acc_def.stretch:
            obj, markers = acc.instance_stretch_model(want,
                                                      acc_def.label)
        else:
            obj = acc.instance_accessory_model(want, acc_def.label)
        if obj is None:
            # Named but not there: the catalog offers it, it just has
            # not been installed. That reads the same to a person as
            # nothing being offered at all, so it draws the same.
            self._acc_placeholder(cage, True, kids)
            return None
        bpy.context.scene.collection.objects.link(obj)
        obj.parent = cage
        obj.matrix_parent_inverse.identity()
        # No turning. A model's depth runs back down +Y and so does
        # this library's; it is placed at the front and runs back from
        # there. Turning one end for end would stand it out in front
        # of the closet, which is a mistake worth not repeating.
        obj.rotation_euler.z = 0.0
        obj['hb_part_role'] = PART_ROLE_ACCESSORY_MODEL
        obj[PROP_ACCESSORY_MODEL] = name
        obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        for marker in markers:
            # The markers hang off the model rather than off the cage,
            # so moving the model takes them with it. Hung off the
            # cage instead they would stay behind and drag the mesh
            # out of shape. Where one started tells the two apart: the
            # far one is what the width is set on, the middle one
            # rides at half of it.
            marker['hb_rig_x'] = float(marker.location.x)
            marker['hb_part_role'] = PART_ROLE_ACCESSORY_RIG
            bpy.context.scene.collection.objects.link(marker)
            marker.parent = obj
            marker.matrix_parent_inverse.identity()
        kids.setdefault(PART_ROLE_ACCESSORY_MODEL, []).append(obj)
        # The real thing turned up, so the stand-in comes off.
        self._acc_placeholder(cage, False, kids)
        acc.apply_finish(obj, cage.get(PROP_ACCESSORY_COLOR, ''),
                         cage.get(PROP_ACCESSORY_FABRIC, ''))
        return obj

    def _accessories(self, children, width, depth, interior_h, side,
                     front_y, lo, ro, to, bo, scene_props):
        """Bring every accessory in one opening into line, and place
        it, in a single pass.

        Reconciling and placing want exactly the same two things - the
        same catalog line and the same set of children - so they are
        done together. Asking Blender twice for an object's children
        is the expensive way to do nothing: it works them out by
        walking every object in the file, so each ask costs the whole
        scene. Here each cage is read once.

        An accessory whose catalog key is no longer offered is left
        standing but emptied, so a file saved against a fuller catalog
        opens rather than losing the person's work."""
        from . import accessories_closets as acc
        st = scene_props.shelf_thickness
        cages = [c for c in children
                 if c.get('hb_part_role') == PART_ROLE_ACCESSORY]
        for cage in cages:
            kids = {}
            for child in cage.children:
                kids.setdefault(child.get('hb_part_role'),
                                []).append(child)
            acc_def = acc.get(cage.get(PROP_ACCESSORY_KEY, ''))
            if acc_def is None:
                for group in kids.values():
                    for child in group:
                        _remove_part_tree(child)
                continue

            # What it is, and what it is showing. A cleat carries a
            # row of hooks rather than one model, so its models are
            # left to the layout below.
            if acc_def.family != acc.FAMILY_CLEAT \
                    and not acc_def.is_sized and not acc_def.custom:
                self._acc_model(cage, acc_def, kids)
            if acc_def.family == acc.FAMILY_INSERT:
                self._acc_part(cage, 'Ironing Board Mount',
                               PART_ROLE_ACCESSORY_PART, kids)
                self._acc_part(cage, 'Accessory Shelf',
                               PART_ROLE_ACCESSORY_PART, kids)
                if cage.get(PROP_ACCESSORY_NO_FRONT):
                    # Left off by choice, the prior library's option:
                    # the compartment shows open.
                    for f in kids.pop(PART_ROLE_DRAWER_FRONT,
                                      None) or ():
                        _remove_part_tree(f)
                elif not kids.get(PART_ROLE_DRAWER_FRONT):
                    front = self._make_front(
                        cage, 'Ironing Board Front',
                        PART_ROLE_DRAWER_FRONT, side)
                    front['hb_accessory_front'] = 1
                    kids.setdefault(PART_ROLE_DRAWER_FRONT,
                                    []).append(front)

            # Where it sits: the height it was given, as the reference wrote its
            # Vertical Location straight to the cage - not snapped to
            # the floor nor held under the top on a solve (the drop
            # does that, accessory_drop_height). One typed below the
            # floor is left there too: a rack or a hook can hang down
            # past the bottom of a partition. An insert stands on a
            # shelf, so it cannot.
            z = float(cage.get(PROP_ACCESSORY_Z, 0.0))
            fixed = fixed_accessory_z(cage.parent, acc_def, cage)
            if fixed is not None:
                z = fixed
            if acc_def.family == acc.FAMILY_INSERT:
                z = max(z, 0.0)
            cage[PROP_ACCESSORY_Z] = z
            # The typed height is kept as typed, but an accessory the
            # opening has shrunk below is not left standing outside it:
            # one that would sit at or above the opening's top is put
            # in under it instead, for as long as the opening is that
            # short. Only where it is placed changes, so the opening
            # growing back puts it back at its typed height.
            if z > interior_h - 1.0e-6:
                z = max(interior_h - self._accessory_height(
                    cage, acc_def, width), 0.0)

            band = accessory_band(cage, acc_def, width)
            want_w = acc_def.band_width(band)
            want_d = acc_def.band_depth(band)
            if acc_def.is_sized:
                want_w, want_d = 0.0, 0.0
            geo = GeoNodeCage(cage)

            if acc_def.family == acc.FAMILY_PANEL:
                # It hangs off a panel, so it claims that panel's
                # thickness across, what it reaches back, and a hand's
                # height - enough to take hold of, not enough to
                # pretend it fills the opening.
                cage.location = (0.0, 0.0, z)
                cage_d = min(want_d or depth, depth)
                geo.set_input('Dim X', scene_props.panel_thickness)
                geo.set_input('Dim Y', cage_d)
                geo.set_input('Dim Z', const.ACCESSORY_PANEL_CAGE_H)
                if acc_def.custom:
                    # A custom one on the panel face (the reference's Accessory
                    # Panel): a box as tall as it was said to stand,
                    # with its name on it.
                    h = custom_accessory_height(cage)
                    geo.set_input('Dim Z', h)
                self._layout_panel_accessory(
                    cage, acc_def, kids, width, depth,
                    scene_props.panel_thickness)
                if acc_def.custom:
                    self._acc_custom_box(
                        cage, kids, scene_props.panel_thickness, cage_d,
                        custom_accessory_height(cage))
                elif not self._fit_cage_to_model(cage, kids):
                    self._size_placeholder(
                        kids, scene_props.panel_thickness, cage_d,
                        const.ACCESSORY_PANEL_CAGE_H)
            elif acc_def.is_sized:
                # A basket is drawn to a size chosen on three axes
                # rather than bought whole, so how big it is is known
                # exactly and the cage is set to it rather than felt
                # for around a model.
                b_w, b_h, b_d = basket_values(cage, acc_def, width)
                cage_d = min(b_d, depth)
                cage.location = (max((width - b_w) / 2.0, 0.0),
                                 -(depth - cage_d), z)
                geo.set_input('Dim X', b_w)
                geo.set_input('Dim Y', cage_d)
                geo.set_input('Dim Z', b_h)
                if not self._acc_basket(cage, acc_def, kids, cage_d,
                                        (b_w, b_h, b_d)):
                    self._acc_placeholder(cage, True, kids)
                    self._size_placeholder(kids, b_w, cage_d, b_h)
                else:
                    self._acc_placeholder(cage, False, kids)
                want_w, want_d = b_w, b_d
            elif acc_def.custom:
                # Across the whole opening, as tall as it was said to
                # stand, at the height it was put.
                # Not held under the top on a solve: a typed height
                # stands (as in the reference), as for every other accessory.
                h = custom_accessory_height(cage)
                cage.location = (0.0, 0.0, z)
                geo.set_input('Dim X', width)
                geo.set_input('Dim Y', depth)
                geo.set_input('Dim Z', h)
                self._acc_custom_box(cage, kids, width, depth, h)
                msg = ''
                if h > interior_h + 0.0005:
                    msg = ("%s is %s tall; this opening is %s"
                           % (custom_accessory_name(cage), _in_str(h),
                              _in_str(interior_h)))
                if msg:
                    cage[PROP_ACCESSORY_WARNING] = msg
                elif PROP_ACCESSORY_WARNING in cage:
                    del cage[PROP_ACCESSORY_WARNING]
                _stamp_warning(cage, msg)
                continue
            elif acc_def.family == acc.FAMILY_OPENING:
                # A pull-out is fitted at the front of the opening and
                # runs back its own depth, so the cage does the same.
                cage_d = min(acc_def.depth or depth, depth)
                cage.location = (0.0, -(depth - cage_d), z)
                geo.set_input('Dim X', width)
                geo.set_input('Dim Y', cage_d)
                geo.set_input('Dim Z', acc_def.reserved_height
                              or interior_h)
                span_x = self._layout_opening_accessory(
                    cage, acc_def, kids, width, cage_d)
                if not self._fit_cage_to_model(cage, kids, span_x):
                    self._size_placeholder(
                        kids, width, cage_d,
                        acc_def.reserved_height or interior_h)
            elif acc_def.family == acc.FAMILY_CLEAT:
                # A board across the back of the opening. It is as
                # long as the opening unless a length has been asked
                # for, and then it can be slid left and right.
                c_len, c_x, c_h, qty, inset = cleat_hook_values(
                    cage, width)
                pt = scene_props.panel_thickness
                # It stands its own height rather than the catalog's;
                # a typed height stands as typed (as in the reference) - the drop keeps
                # it under the top (accessory_drop_height).
                cage.location = (c_x, 0.0, z)
                geo.set_input('Dim X', c_len)
                geo.set_input('Dim Y', pt)
                geo.set_input('Dim Z', c_h)
                self._acc_cleat_hooks(cage, acc_def, kids, width, c_h,
                                      c_len, qty, inset, pt)
            else:
                cage.location = (0.0, 0.0, z)
                geo.set_input('Dim X', acc_def.width or width)
                geo.set_input('Dim Y', acc_def.depth or depth)
                geo.set_input('Dim Z', acc_def.reserved_height
                              or interior_h)
                self._acc_ironing_board_drawer(
                    cage, acc_def, kids, width, depth, interior_h,
                    side, front_y, lo, ro, to, bo, scene_props)
                self._size_placeholder(
                    kids, acc_def.width or width,
                    acc_def.depth or depth,
                    acc_def.reserved_height or interior_h)

            self._warn_accessory_fit(
                cage, acc_def, want_w, want_d, width, depth,
                interior_h, z,
                opening_spans(children, st, cage))

    @staticmethod
    def _accessory_height(cage, acc_def, width):
        """How tall an accessory in an opening stands, as its layout
        below sizes it (0 where it has no height of its own)."""
        from . import accessories_closets as acc
        try:
            if acc_def.custom:
                return float(custom_accessory_height(cage))
            if acc_def.family == acc.FAMILY_PANEL:
                return const.ACCESSORY_PANEL_CAGE_H
            if acc_def.is_sized:
                return float(basket_values(cage, acc_def, width)[1])
            if acc_def.family == acc.FAMILY_CLEAT:
                return float(cleat_hook_values(cage, width)[2])
            return float(acc_def.reserved_height or 0.0)
        except Exception:
            return 0.0

    def _warn_accessory_fit(self, cage, acc_def, want_w, want_d,
                            width, depth, interior_h, z, spans=()):
        """What is wrong with where this accessory has been put, in the
        words the prior library used. One message, the first thing that
        does not fit, carried on the cage so the overlay and the report
        both read the same line."""
        msg = ''
        need_h = acc_def.reserved_height
        # One drawn to the opening reaches only so far either way, and
        # outside that it is not made - which the prior library said
        # by naming it too small or too large rather than by drawing
        # something that cannot be bought.
        if acc_def.min_width > 0.0 and width + 0.0005 < acc_def.min_width:
            msg = ("%s does not go narrower than %s; this opening is "
                   "%s" % (acc_def.label, _in_str(acc_def.min_width),
                           _in_str(width)))
        elif acc_def.max_width > 0.0 and width > acc_def.max_width + 0.0005:
            msg = ("%s does not reach past %s; this opening is %s"
                   % (acc_def.label, _in_str(acc_def.max_width),
                      _in_str(width)))
        elif want_w > 0.0 and width + 0.0005 < want_w:
            msg = ("%s needs %s of width; this opening is %s"
                   % (acc_def.label, _in_str(want_w), _in_str(width)))
        elif (acc_def.is_sized and want_w > 0.0
              and abs(width - want_w) > 0.0005):
            # A basket is bought at its width, not cut to the opening,
            # so one narrower than the opening leaves a gap either side
            # (reference Wire_Basket.validate_size: any mismatch).
            msg = ("Opening width does not match the %s width (%s); this "
                   "opening is %s" % (acc_def.label, _in_str(want_w),
                                      _in_str(width)))
        elif want_d > 0.0 and depth + 0.0005 < want_d:
            msg = ("%s needs %s of depth; this opening is %s"
                   % (acc_def.label, _in_str(want_d), _in_str(depth)))
        elif need_h > 0.0 and interior_h + 0.0005 < need_h:
            msg = ("%s needs %s of height with its clearances; this "
                   "opening is %s" % (acc_def.label, _in_str(need_h),
                                      _in_str(interior_h)))
        elif spans and need_h > 0.0 and _clashes_with(
                z, z + need_h, spans):
            msg = ("%s is too close to %s; it needs %s clear"
                   % (acc_def.label,
                      _clashes_with(z, z + need_h, spans),
                      _in_str(need_h)))
        elif (need_h > 0.0 and z + need_h > interior_h + 0.0005):
            msg = ("%s does not clear the top of the opening where it "
                   "is set" % acc_def.label)
        if msg:
            cage[PROP_ACCESSORY_WARNING] = msg
        elif PROP_ACCESSORY_WARNING in cage:
            del cage[PROP_ACCESSORY_WARNING]
        _stamp_warning(cage, msg)
        return msg

    def _acc_ironing_board_drawer(self, cage, acc_def, kids, width,
                                  depth, interior_h, side, front_y,
                                  lo, ro, to, bo, scene_props):
        """The one accessory the library builds parts for.

        A compartment at the floor of the opening holds the folded
        board: a melamine plate it bolts to, a front that drops to open
        it, and a shelf capping the compartment. Everything above that
        shelf is left alone - a bay can carry the drawer at the bottom
        and shelves the rest of the way up, which is how it was drawn
        in the prior library.

        The plate is a fixed size (the board is bought at one size), so
        it is centered rather than stretched. The shelf and the front
        take the opening's width."""
        st = scene_props.shelf_thickness
        plat_t = const.IRONING_BOARD_PLATFORM_THICKNESS
        # The plate the board bolts to: flush to the front edge, its
        # underside on the opening floor, centered left to right.
        plate = self._acc_part(cage, 'Ironing Board Mount',
                               PART_ROLE_ACCESSORY_PART, kids)
        p_w = min(const.IRONING_BOARD_PLATFORM_WIDTH, width)
        p_d = min(const.IRONING_BOARD_PLATFORM_DEPTH, depth)
        plate.location = ((width - p_w) / 2.0, -(depth - p_d), 0.0)
        pg = GeoNodeCutpart(plate)
        pg.set_input('Length', p_w)
        pg.set_input('Width', p_d)
        pg.set_input('Thickness', plat_t)
        # The shelf that caps the compartment, on a system hole.
        cap_z = insert_cap_height(cage)
        # Placed, the drawer gets a real shelf over it that divides the
        # opening (see seat_insert_on_shelf), so the opening it stands
        # in tops out at the cap and that shelf is the cap. Its own
        # shelf only draws where nothing is there yet - a drawer from
        # before that, or one with room over it it could not split off.
        capped = interior_h - cap_z < st - 1e-4
        if capped:
            cap_z = interior_h
        else:
            cap_z = min(cap_z, max(interior_h - st, 0.0))
        shelf = self._acc_part(cage, 'Accessory Shelf',
                               PART_ROLE_ACCESSORY_PART, kids)
        _set_part_hidden(shelf, capped)
        shelf.location = (0.0, 0.0, cap_z)
        sg = GeoNodeCutpart(shelf)
        sg.set_input('Length', width)
        sg.set_input('Width', depth)
        sg.set_input('Thickness', st)
        # The front covers the compartment and laps the shelf above it
        # by the standard overlay, the way a drawer front laps what it
        # meets. It opens on its bottom edge (the board folds down out
        # of it), which is the hinge HB5 already builds for a hamper.
        found = kids.get(PART_ROLE_DRAWER_FRONT) or ()
        front = found[0] if found else None
        if front is not None:
            # cap_z is the shelf's UNDERSIDE, so a front stopping there
            # laps nothing and leaves the whole shelf edge showing. It
            # laps up onto the shelf by the top overlay, the way the
            # front above laps down onto it, and the two then split the
            # shelf with VERTICAL_GAP between them.
            f_h = cap_z + bo + to
            front.location = (-lo, front_y, -bo)
            fg = GeoNodeCutpart(front)
            fg.set_input('Length', width + lo + ro)
            fg.set_input('Width', f_h)
            fg.set_input('Thickness', const.FRONT_THICKNESS)
            front[PROP_FRONT_HEIGHT] = f_h
            front[PROP_OPEN_HEIGHT] = cap_z
            # Tilt-out, pivoting on its bottom edge: the hinge HB5
            # already builds for a hamper front, and the same motion
            # the prior library gave this front.
            front['hb_hinge'] = 'BOTTOM'
            # Always a slab, whatever style the room or the front was
            # given: the reference's Ironing_Board_Front took no door style.
            # Stamped, so a report reading the front's style reads slab
            # rather than falling back to the room's.
            front[PROP_FRONT_STYLE] = 'SLAB'
            try:
                from . import fronts_closets
                fronts_closets.apply_style_to_front(front, True,
                                                    style='SLAB')
            except Exception:
                pass
            # The pull follows the OPENING's settings (no pulls, 
            # location, doubles), not the cage's.
            self._position_front_pull(front, 'drawer', side,
                                      cage.parent)
            # An accessory front hangs off its own cage rather than off
            # an opening, so the shared open-fraction lookup does not
            # reach it. It carries its own figure instead.
            _stash_door_closed(front, -lo, front_y, -bo,
                               width + lo + ro, side, f_h)
            apply_door_open(front, float(front.get('hb_drawer_open',
                                                   0.0)))
        # The board itself stands on the plate.
        found = kids.get(PART_ROLE_ACCESSORY_MODEL) or ()
        model = found[0] if found else None
        if model is not None:
            model.location = (width / 2.0, -depth, plat_t)
        return cap_z + st

    def _layout_opening_accessory(self, cage, acc_def, kids, width,
                                  cage_d):
        """Seat one pull-out inside its cage.

        These are bought whole and are not cut to fit, so the model is
        centred across the opening rather than stretched, and it is
        pushed to the front where its runners land. Up and down, its
        own origin is the mounting line: the room the accessory wants
        below that line is what lifts it off the bottom of its cage,
        which is how the prior library sat them.

        A telescoping one is the exception across: it starts at the
        left of the opening and is pulled out to the width. A few also
        stand back from the front or up off the mounting line by an
        amount of their own, which the catalog carries.

        Says how wide the model ended up, for the cage to be drawn
        around - nothing for one that takes its own size."""
        found = kids.get(PART_ROLE_ACCESSORY_MODEL) or ()
        if not found:
            return 0.0
        stretched = (acc_def.stretch
                     and self._stretch_model(found[0], width))
        x = 0.0 if stretched else width / 2.0
        found[0].location = (
            x, -cage_d + acc_def.model_y,
            acc_def.space_below - acc_def.model_drop + acc_def.model_z)
        return width if stretched else 0.0

    def _basket_rig_root(self, kids):
        """The root a basket's meshes and markers hang off."""
        for obj in kids.get(PART_ROLE_ACCESSORY_RIG) or ():
            if obj.get('hb_rig_root'):
                return obj
        return None

    def _acc_basket_built(self, cage, acc_def, kids, cage_d, want,
                          path):
        """The built basket: no rig, no markers - a fresh mesh at
        the measures it was made, redrawn when they change."""
        from . import accessories_closets as acc
        b_w, b_h, b_d = want
        stamp = '%s|%.4f|%.4f|%.4f' % (path, b_w, b_h, b_d)
        root = self._basket_rig_root(kids)
        if root is not None and root.get('hb_built') != stamp:
            _remove_part_tree(root)
            kids[PART_ROLE_ACCESSORY_RIG] = []
            root = None
        if root is None:
            mesh = acc.build_sized_model(path, acc_def.label,
                                         b_w, b_h, b_d)
            if mesh is None:
                return False
            root = bpy.data.objects.new(acc_def.label + ' Rig', None)
            root.empty_display_size = 0.0001
            bpy.context.scene.collection.objects.link(root)
            root.parent = cage
            root.matrix_parent_inverse.identity()
            root['hb_part_role'] = PART_ROLE_ACCESSORY_RIG
            root['hb_rig_root'] = 1
            root['hb_built'] = stamp
            bpy.context.scene.collection.objects.link(mesh)
            mesh.parent = root
            mesh.matrix_parent_inverse.identity()
            mesh['hb_part_role'] = PART_ROLE_ACCESSORY_MODEL
            mesh[PROP_ACCESSORY_MODEL] = accessory_model_name(
                cage, acc_def)
            mesh['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            kids.setdefault(PART_ROLE_ACCESSORY_RIG, []).append(root)
        root.location = (0.0, -cage_d, 0.0)
        for child in root.children:
            if child.get('hb_part_role') == PART_ROLE_ACCESSORY_MODEL:
                acc.apply_finish(child,
                                 cage.get(PROP_ACCESSORY_COLOR, ''),
                                 cage.get(PROP_ACCESSORY_FABRIC, ''))
        return True

    def _acc_basket(self, cage, acc_def, kids, cage_d, want):
        """A wire basket, drawn to the size it has been made.

        It is not one model per size - it is a frame with its wires
        hung off four markers, and moving the markers makes any of the
        sizes it is sold in. The wires are laid one to the inch, so
        how many there are follows how big it has been made: the
        counts the prior library drove them by.

        Everything is hung off a root of its own rather than off the
        cage, so the meshes keep the positions they were drawn at and
        only the root moves. Hung off the cage they would each have to
        be moved, and moving a mesh out from under its markers pulls
        it out of shape.

        Bought at a size rather than cut to fit, so it is centred
        across the opening - which the cage carries - and stood at
        its front, which is what the root is moved for: the basket is
        drawn running back from its own front edge, so its front edge
        is what has to land on the front of the opening."""
        from . import accessories_closets as acc
        b_w, b_h, b_d = want
        path = accessory_model_path_for(cage, acc_def)
        if acc.is_builtin(path):
            # A built basket needs no marker rig - it is simply
            # drawn again at the size it was made when that changes.
            return self._acc_basket_built(cage, acc_def, kids,
                                          cage_d, want, path)
        root = self._basket_rig_root(kids)
        if root is None:
            if not acc.model_is_installed(path):
                return False
            meshes, markers = acc.instance_rig_model(path,
                                                     acc_def.label)
            if not meshes:
                return False
            root = bpy.data.objects.new(acc_def.label + ' Rig', None)
            bpy.context.scene.collection.objects.link(root)
            root.parent = cage
            root.matrix_parent_inverse.identity()
            root['hb_part_role'] = PART_ROLE_ACCESSORY_RIG
            root['hb_rig_root'] = 1
            name = accessory_model_name(cage, acc_def)
            for mesh in meshes:
                bpy.context.scene.collection.objects.link(mesh)
                mesh.parent = root
                mesh.matrix_parent_inverse.identity()
                mesh['hb_part_role'] = PART_ROLE_ACCESSORY_MODEL
                mesh[PROP_ACCESSORY_MODEL] = name
                mesh['MENU_ID'] = (
                    'HOME_BUILDER_MT_closet_part_commands')
            for marker in markers:
                bpy.context.scene.collection.objects.link(marker)
                marker.parent = root
                marker.matrix_parent_inverse.identity()
                marker['hb_part_role'] = PART_ROLE_ACCESSORY_RIG
            kids.setdefault(PART_ROLE_ACCESSORY_RIG, []).append(root)
        # Everything hangs off the root rather than off the cage, so
        # it is the root that is asked what it is carrying - the cage
        # only knows about the root itself.
        meshes = [o for o in root.children
                  if o.get('hb_part_role') == PART_ROLE_ACCESSORY_MODEL]
        markers = [o for o in root.children
                   if o.get('hb_part_role') == PART_ROLE_ACCESSORY_RIG]
        # The size it was drawn at is read off the markers themselves,
        # so a marker that sat halfway along still sits halfway along
        # whatever size it is made now.
        base = [max([abs(m.get('hb_rig_at', (0, 0, 0))[i])
                     for m in markers] or [0.0]) for i in range(3)]
        for marker in markers:
            at = tuple(marker.get('hb_rig_at', (0.0, 0.0, 0.0)))
            marker.location = (
                at[0] / base[0] * b_w if base[0] else at[0],
                at[1] / base[1] * b_d if base[1] else at[1],
                at[2] / base[2] * b_h if base[2] else at[2])
        root.location = (0.0, -cage_d, 0.0)
        self._size_basket_wires(meshes, b_h, b_d)
        return True

    def _size_basket_wires(self, meshes, b_h, b_d):
        """How many wires a basket has. They are laid one to the inch,
        so the count follows how tall and how deep it has been
        made - which is what the prior library drove them by."""
        per_inch = 1.0 / 0.0254
        for mesh in meshes:
            array = next((m for m in mesh.modifiers
                          if m.type == 'ARRAY'), None)
            if array is None:
                continue
            if const.BASKET_MESH_BACK in mesh.name:
                n = round(b_h * per_inch) + const.BASKET_BACK_WIRE_OFFSET
            elif const.BASKET_MESH_FRONT in mesh.name:
                n = (round(b_h * per_inch)
                     + const.BASKET_FRONT_WIRE_OFFSET)
            elif const.BASKET_MESH_BOTTOM in mesh.name:
                n = round(b_d * per_inch)
            else:
                continue
            array.count = max(1, int(n))

    def _acc_hooks(self, cage, acc_def, kids, length, height, qty,
                   inset, pt):
        """The hooks along a cleat: as many as were asked for, spread
        between an inset at each end.

        One model, shared. A hook is the same object over and over, so
        the mesh is loaded once and every hook on the cleat points at
        it - which is how this library already draws a row of pulls.
        The first sits an inset in from the left end and the last the
        same in from the right; a single hook goes in the middle.

        The hooks stand off the face of the cleat rather than in it,
        and they are turned a quarter turn: a hook model is drawn
        reaching off the side of a panel, and here it has to reach out
        of the front of a board instead."""
        from . import accessories_closets as acc
        existing = list(kids.get(PART_ROLE_ACCESSORY_MODEL) or ())
        existing.sort(key=lambda o: o.get(PROP_HOOK_INDEX, 0))
        path = accessory_model_path_for(cage, acc_def)
        src = (acc.load_accessory_model(path)
               if acc.model_is_installed(path) else None)
        if src is None:
            for obj in existing:
                _remove_part_tree(obj)
            kids.pop(PART_ROLE_ACCESSORY_MODEL, None)
            return 0
        name = accessory_model_name(cage, acc_def)
        while len(existing) > qty:
            _remove_part_tree(existing.pop())
        while len(existing) < qty:
            obj = bpy.data.objects.new(acc_def.label, src.data)
            bpy.context.scene.collection.objects.link(obj)
            obj.parent = cage
            obj.matrix_parent_inverse.identity()
            obj['hb_part_role'] = PART_ROLE_ACCESSORY_MODEL
            obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            existing.append(obj)
        # A different hook was chosen: the row points at the new mesh
        # rather than being torn down and built again.
        color = cage.get(PROP_ACCESSORY_COLOR, '')
        fab = cage.get(PROP_ACCESSORY_FABRIC, '')
        if acc_def.hook_qty:
            # A line whose model is itself a row of hooks - a hook
            # panel - is as long as its model along the board, so the
            # end ones are kept in by half of that and stay on the
            # board. A single hook keeps the inset it was given.
            # Read off the mesh rather than the bounding box: the
            # source is never linked, so its box is never worked out.
            try:
                half = max(abs(v.co.y) for v in src.data.vertices)
            except Exception:
                half = 0.0
            inset = min(max(inset, half), length / 2.0)
        for i, obj in enumerate(existing):
            if obj.data is not src.data:
                obj.data = src.data
            acc.apply_finish(obj, color, fab)
            obj[PROP_HOOK_INDEX] = i
            obj[PROP_ACCESSORY_MODEL] = name
            if qty > 1:
                span = max(length - 2.0 * inset, 0.0)
                x = inset + span * i / float(qty - 1)
            else:
                x = length / 2.0
            # Halfway up the board, standing on its front face. A
            # hook model hangs below its own origin, which is why the
            # middle of the board is where it is hung from.
            obj.location = (x, -pt, height / 2.0)
            obj.rotation_euler = (0.0, 0.0, math.radians(90))
            obj.scale = (1.0, 1.0, 1.0)
        kids[PART_ROLE_ACCESSORY_MODEL] = existing
        return len(existing)

    def _acc_cleat_hooks(self, cage, acc_def, kids, width, height,
                         length, qty, inset, pt):
        """A board across the back of the opening, with hooks on it.

        The board is cut here rather than bought, so it is a part of
        the run like any other: its length is whatever the opening is
        unless a length has been asked for, it stands a hand high, and
        it is the thickness of a panel. It sits flush against the back
        of the opening and the hooks come forward off its face."""
        cleat = self._acc_part(cage, 'Hook Cleat',
                               PART_ROLE_ACCESSORY_PART, kids,
                               rotate_x=True)
        # A board turned on its edge is drawn downward from where it
        # is put, so it is hung from its own top edge to stand in the
        # space the cage marks out.
        cleat.location = (0.0, 0.0, height)
        geo = GeoNodeCutpart(cleat)
        geo.set_input('Length', length)
        geo.set_input('Width', height)
        geo.set_input('Thickness', pt)
        drawn = self._acc_hooks(cage, acc_def, kids, length, height,
                                qty, inset, pt)
        # Nothing to hang: the board still draws, and the row of hooks
        # that is missing is drawn as the space it would take.
        self._acc_placeholder(cage, not drawn, kids)
        if not drawn:
            self._size_placeholder(kids, length, pt, height)
            found = kids.get(PART_ROLE_ACCESSORY_BLOCK) or ()
            if found:
                found[0].location = (0.0, -pt, 0.0)
        return cleat

    def _model_front_reach(self, model):
        """How far a model reaches in front of its own origin.

        Read off the model rather than written down, because it is
        different for every one of them - the six hooks alone run from
        seven tenths of an inch to nearly two. Anything that has to
        land its front edge somewhere has to know this first."""
        try:
            return max(0.0, -min(c[1] for c in model.bound_box))
        except Exception:
            return 0.0

    def _model_depth(self, model):
        """How deep one model is front to back, read off it the same
        way its front reach is."""
        try:
            ys = [c[1] for c in model.bound_box]
            return max(0.0, max(ys) - min(ys))
        except Exception:
            return 0.0

    def _accessory_setback(self, cage, acc_def, depth=None,
                           model_depth=None):
        """How far back from the front of the opening this accessory is
        mounted. The opening's depth and the model are both already to
        hand here, so they are passed along rather than looked up
        again."""
        return accessory_setback(cage, acc_def, depth, model_depth)

    def _layout_panel_accessory(self, cage, acc_def, kids, width,
                                depth, pt):
        """Hang one accessory off the face of a panel.

        There are four faces to choose from - either side of the panel
        at each end of the opening - and the model is drawn to hang
        off one of them, reaching out in one direction only. Rather
        than keep four models, the one is mirrored to face the other
        way, which is what the prior library did.

        Front to back it sits at the front of the opening and reaches
        back, the way a rack pulls out."""
        from . import accessories_closets as acc
        loc = cage.get(PROP_ACCESSORY_PANEL_LOC,
                       acc.PANEL_DEFAULT_LOCATION)
        if loc not in acc.PANEL_LOCATION_KEYS:
            loc = acc.PANEL_DEFAULT_LOCATION
            cage[PROP_ACCESSORY_PANEL_LOC] = loc
        # x is the face it screws to; mirrored means it reaches the
        # other way, so that an inside face always reaches inward and
        # an outside face always reaches away.
        if loc == acc.PANEL_OUTSIDE_LEFT:
            x, mirror = -pt, False
        elif loc == acc.PANEL_INSIDE_LEFT:
            x, mirror = 0.0, True
        elif loc == acc.PANEL_INSIDE_RIGHT:
            x, mirror = width, False
        else:
            x, mirror = width + pt, True
        found = kids.get(PART_ROLE_ACCESSORY_MODEL) or ()
        if found:
            # Placed by its front edge rather than by its origin, so
            # that a hook drawn reaching forward off its mounting
            # plate lands where it was asked for instead of hanging
            # out through the front of the closet.
            reach = self._model_front_reach(found[0])
            back = self._accessory_setback(
                cage, acc_def, depth, self._model_depth(found[0]))
            found[0].location = (x, -depth + reach + back, 0.0)
            found[0].scale.x = -1.0 if mirror else 1.0
        return x, mirror

    def _reconcile_captured_back(self, opening):
        """One captured back per opening, carrying a corner relief at
        each top corner. The reliefs are always on the part and always
        sized; whether either one cuts is a setting, so toggling one
        costs a modifier switch rather than a rebuild."""
        want = bool(opening.hb_closet_opening.add_back)
        back = None
        for c in list(opening.children):
            if c.get('hb_part_role') != PART_ROLE_CAPTURED_BACK:
                continue
            if want and back is None:
                back = c
            else:
                _remove_part_tree(c)
        if want and back is None:
            part = CabinetPart()
            part.create('Captured Back')
            part.obj.parent = opening
            part.obj['hb_part_role'] = PART_ROLE_CAPTURED_BACK
            part.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            part.obj.rotation_euler.x = math.radians(90)
            part.add_part_modifier('CPM_CORNERNOTCH', 'Notch Left')
            part.add_part_modifier('CPM_CORNERNOTCH', 'Notch Right')
            back = part.obj
        # Older files: a back built before the reliefs landed is missing
        # them, so they are put on as we go past.
        if back is not None:
            for name in ('Notch Left', 'Notch Right'):
                if back.modifiers.get(name) is None:
                    GeoNodeCutpart(back).add_part_modifier(
                        'CPM_CORNERNOTCH', name)
        return back

    def _reconcile_column_shelves(self, opening):
        """A shelf standing in a column (PROP_COLUMN_SHELF) belongs to
        what put it there, and goes when the opening leaves it: a
        cubby band's cap once the opening holds no grid, a double
        hang's shelf once the opening takes another interior or is
        left with fewer than its two rods. Otherwise whatever replaced
        them would be laid out through the shelf."""
        op = opening.hb_closet_opening
        has_grid = int(op.cubby_cols) > 1 or int(op.cubby_rows) > 1
        other_fill = bool(op.adj_shelf_qty or op.drawer_qty
                          or op.rollout_qty or op.slant_qty or has_grid)
        rods = sum(1 for c in opening.children
                   if c.get('hb_part_role') == PART_ROLE_ROD)
        for c in list(opening.children):
            if not c.get(PROP_COLUMN_SHELF):
                continue
            if c.get(PROP_CUBBY_BAND):
                gone = not has_grid
            else:
                gone = other_fill or rods < 2
            if gone:
                _remove_part_tree(c)

    def _reconcile_cubbies(self, opening):
        cols = max(1, int(opening.hb_closet_opening.cubby_cols))
        rows = max(1, int(opening.hb_closet_opening.cubby_rows))
        want_divs = cols - 1
        want_shelves = rows - 1
        divs = [c for c in opening.children
                if c.get('hb_part_role') == PART_ROLE_CUBBY_DIVISION]
        shelves = [c for c in opening.children
                   if c.get('hb_part_role') == PART_ROLE_CUBBY_SHELF]
        divs.sort(key=lambda o: o.get('hb_cubby_index', 0))
        shelves.sort(key=lambda o: o.get('hb_cubby_index', 0))
        while len(divs) > want_divs:
            bpy.data.objects.remove(divs.pop(), do_unlink=True)
        while len(shelves) > want_shelves:
            bpy.data.objects.remove(shelves.pop(), do_unlink=True)
        while len(divs) < want_divs:
            div = CabinetPart()
            div.create('Cubby Division')
            div.obj.parent = opening
            div.obj['hb_part_role'] = PART_ROLE_CUBBY_DIVISION
            div.obj['hb_cubby_index'] = len(divs)
            div.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            div.obj.rotation_euler.y = math.radians(-90)
            div.set_input('Mirror Y', True)
            div.set_input('Mirror Z', True)
            divs.append(div.obj)
        while len(shelves) < want_shelves:
            obj = add_fixed_shelf(opening, 0.0, role=PART_ROLE_CUBBY_SHELF)
            obj['hb_cubby_index'] = len(shelves)
            shelves.append(obj)

    def _lay_out_shelf_cleat(self, shelf, bay_obj, bay, st, shelf_z):
        """Size and place the cleat under a shelf that carries one. It
        hangs from the shelf's underside (``shelf_z`` up the bay) at the
        back of the bay, the same four inches deep as the wall cleat
        above it.

        Where the bay's bottom is raised until its own cleat runs into
        this one, this one stays and the bay's is left out. A shelf in
        one column of a divided bay gives way instead: the bay's cleat
        still carries the other columns."""
        cleat = next((c for c in shelf.children
                      if c.get('hb_part_role') == PART_ROLE_CLEAT), None)
        if cleat is None:
            return
        # Turned on its edge the cleat stands up from its origin, so
        # it is dropped its own width to hang under the shelf instead.
        cleat.location = (0.0, 0.0, -const.CLEAT_WIDTH)
        cleat.rotation_euler = (math.radians(90), 0.0, 0.0)
        part = GeoNodeCutpart(cleat)
        part.set_input('Length', bay['width'])
        part.set_input('Width', const.CLEAT_WIDTH)
        part.set_input('Thickness', st)
        meets = False
        bay_cleat = self._bay_part(bay_obj, PART_ROLE_CLEAT)
        if (bay_cleat is not None and not bay_cleat.hide_viewport
                and not bay_obj.hb_closet_bay.remove_shelf_cleat):
            eps = 1e-5
            low = bay_cleat.location.z
            high = low + const.CLEAT_WIDTH
            meets = (low < shelf_z + st + eps
                     and high > shelf_z - const.CLEAT_WIDTH + eps)
            if meets and not shelf.get(PROP_COLUMN_SHELF):
                _set_part_hidden(bay_cleat, True)
                meets = False
        # An island has no wall behind the shelf to cleat to.
        _set_part_hidden(
            cleat,
            isinstance(self, IslandClosetStarter) or meets
            or bay_obj.hb_closet_bay.remove_shelf_cleat)

    def _bay_split_shelves(self, bay_obj, side):
        """Committed splitting shelves of one side, bottom-up."""
        shelves = [c for c in bay_obj.children
                   if c.get('hb_part_role') == PART_ROLE_FIXED_SHELF
                   and c.get(PROP_OPENING_SIDE, 'FRONT') == side
                   and not c.get('hb_preview')]
        shelves.sort(key=lambda o: o.get('hb_z_offset', 0.0))
        return shelves

    def _bay_divisions(self, bay_obj, side):
        """Divisions of one side, left to right."""
        divs = [c for c in bay_obj.children
                if c.get('hb_part_role') == PART_ROLE_DIVISION
                and c.get(PROP_OPENING_SIDE, 'FRONT') == side]
        divs.sort(key=lambda o: o.get('hb_x_offset', 0.0))
        return divs

    def _reconcile_bay_openings(self, bay_obj):
        """Adopt committed fixed shelves up to bay level (they arrive as
        opening children from the add-part modal / older files) and keep
        exactly one opening cage per cell on each side.

        A shelf splits a bay into segments across its whole width; a
        division splits one of those segments into columns. So the cells
        are the segments crossed with the columns of the segment they
        are in, and each one holds one opening. Removing a shelf merges
        the segments it was between and removing a division merges the
        columns either side of it; either way the openings that merge
        keep their contents at the height they were put at."""
        # A shelf put into an opening that is dealing clip shelves cuts
        # the opening in two, and the new opening above it starts
        # empty. Shelves standing above the cut go with it: the lower
        # opening keeps the count below and the upper takes the count
        # above, both held so neither re-deals by its new height, and
        # a shelf held at a height of its own moves up at that height.
        # Keyed by the cut's bay-interior height, settled once the
        # cells below are made.
        carry = {}
        st = run_sizes(self.obj).shelf_thickness
        for opening in [c for c in bay_obj.children
                        if c.get(TAG_OPENING_CAGE)]:
            seg_bottom = opening.get('hb_seg_bottom', 0.0)
            side = opening.get(PROP_OPENING_SIDE, 'FRONT')
            new_shelves = [c for c in opening.children
                           if c.get('hb_part_role') == PART_ROLE_FIXED_SHELF
                           and not c.get('hb_preview')
                           and not c.get(PROP_DRAWER_CAP)
                           and not c.get(PROP_COLUMN_SHELF)]
            if len(new_shelves) == 1:
                self._carry_shelves_above(opening, new_shelves[0], carry)
            for child in list(opening.children):
                # The shelf a drawer bank carries on top of itself is
                # part of the bank, not a shelf someone put in to split
                # the bay. It stays where it is, and so does the shelf
                # standing in one column of a divided segment.
                if child.get(PROP_DRAWER_CAP) or child.get(PROP_COLUMN_SHELF):
                    continue
                if (child.get('hb_part_role') == PART_ROLE_FIXED_SHELF
                        and not child.get('hb_preview')):
                    child.parent = bay_obj
                    # Opening-local -> bay-interior datum. Top-anchored
                    # offsets convert via the segment the shelf was in.
                    z_off = child.get('hb_z_offset', 0.0)
                    if child.get('hb_anchor_top'):
                        try:
                            seg_h = GeoNodeCage(opening).get_input('Dim Z')
                        except Exception:
                            seg_h = 0.0
                        z_off = max(0.0, seg_h - z_off)
                    child['hb_z_offset'] = float(seg_bottom + z_off)
                    child['hb_anchor_top'] = 0
                    child[PROP_OPENING_SIDE] = side

        sides = ('FRONT', 'BACK') if self.is_double else ('FRONT',)
        for side in sides:
            cuts = [float(sh.get('hb_z_offset', 0.0))
                    for sh in self._bay_split_shelves(bay_obj, side)]
            rows = len(cuts) + 1
            # A division stands in one segment rather than across the
            # whole bay, so it is placed the way an opening is: by
            # counting the shelves underneath it. A shelf put in or
            # taken out below therefore carries the divisions above it
            # into their new segment instead of stranding them.
            row_cuts = [[] for _ in range(rows)]
            for div in self._bay_divisions(bay_obj, side):
                k = min(sum(1 for c in cuts
                            if c < float(div.get('hb_seg_bottom', 0.0))),
                        rows - 1)
                div['hb_row'] = k
                row_cuts[k].append(float(div.get('hb_x_offset', 0.0)))
            for xs in row_cuts:
                xs.sort()
            cells = [(k, j) for k in range(rows)
                     for j in range(len(row_cuts[k]) + 1)]
            openings = sorted(
                [c for c in bay_obj.children
                 if c.get(TAG_OPENING_CAGE)
                 and c.get(PROP_OPENING_SIDE, 'FRONT') == side],
                key=lambda o: (o.get('hb_opening_index', 0),
                               o.get('hb_col_index', 0)))

            # Put every opening back in the cell it is standing in. An
            # opening's bottom, height and left edge are the last
            # solve's and the cuts are this one's, so counting the cuts
            # underneath an opening and to the left of it says which
            # cell it is in now. Taking a shelf out of the middle of a
            # bay merges the two segments it was between, and this is
            # what leaves the openings above it holding what the user
            # put in them instead of sliding everything down a segment.
            # Adding one reads the same way from the other side: the
            # new segment opens where the shelf went in and the
            # openings around it stay as they are. A division reads
            # across instead of up and merges the same way when it goes.
            slots = {cell: [] for cell in cells}

            def _standing(op_obj):
                try:
                    seg_h = float(GeoNodeCage(op_obj).get_input('Dim Z'))
                except Exception:
                    seg_h = 0.0
                return (float(op_obj.get('hb_seg_bottom', 0.0)),
                        float(op_obj.get('hb_seg_left', 0.0)),
                        seg_h, op_obj)

            if len(openings) == len(cells):
                # Nothing was put in or taken out, so every opening is
                # the segment it always was, in the order it always
                # was. Counting cuts would be wrong here: a shelf that
                # has MOVED reads as one that has gone, and the opening
                # above it would be merged into the one below and come
                # back empty. This is what lets a shelf be raised or
                # lowered without it taking the contents of the opening
                # above it along with it.
                for cell, op_obj in zip(cells, openings):
                    slots[cell].append(_standing(op_obj))
            else:
                for op_obj in openings:
                    bottom, left, seg_h, _o = _standing(op_obj)
                    k = min(sum(1 for c in cuts if c < bottom), rows - 1)
                    j = min(sum(1 for x in row_cuts[k] if x < left),
                            len(row_cuts[k]))
                    slots[(k, j)].append((bottom, left, seg_h, op_obj))

            created = {}
            for k, j in cells:
                members = slots[(k, j)]
                if not members:
                    op = ClosetOpening()
                    op.create(f'Opening {k + 1}' if not row_cuts[k]
                              else f'Opening {k + 1}.{j + 1}')
                    op.obj.parent = bay_obj
                    if side == 'BACK':
                        op.obj[PROP_OPENING_SIDE] = 'BACK'
                    op.obj['hb_opening_index'] = k
                    op.obj['hb_col_index'] = j
                    created[(k, j)] = op.obj
                    continue
                members.sort(key=lambda m: (m[0], m[1]))
                keeper = members[0][3]
                # A merged segment runs from the bottom of the lowest
                # opening in it to the top of the highest, so a part
                # measured from a bottom moves by the difference in
                # bottoms and one measured from a top by the difference
                # in tops. Either way it comes out at the height it was
                # already hanging at. Nothing in an opening is measured
                # across it, so a merge sideways only has to gather the
                # parts up.
                base = members[0][0]
                cap = max(b + h for b, _l, h, _o in members)
                for bottom, _left, seg_h, op_obj in members:
                    d_top = cap - (bottom + seg_h)
                    d_bot = bottom - base
                    for child in list(op_obj.children):
                        if 'hb_z_offset' in child:
                            d = d_top if child.get('hb_anchor_top') else d_bot
                            if d:
                                child['hb_z_offset'] = max(
                                    0.0, float(child['hb_z_offset']) + d)
                        if op_obj is not keeper:
                            child.parent = keeper
                    if op_obj is not keeper:
                        bpy.data.objects.remove(op_obj, do_unlink=True)
                keeper['hb_opening_index'] = k
                keeper['hb_col_index'] = j

            # The cut's new opening is the empty one in the row just
            # above it. A row that is divided, or an opening that was
            # already standing there, is left as it was.
            for (c_side, cut), (source, n_below, n_above,
                                held, rods) in carry.items():
                if c_side != side:
                    continue
                k = sum(1 for c in cuts if c <= cut + 1e-6)
                upper = created.get((k, 0))
                if upper is None or row_cuts[min(k, rows - 1)]:
                    continue
                op = source.hb_closet_opening
                up = upper.hb_closet_opening
                if n_above or held:
                    set_adj_shelf_qty(op, n_below)
                    if n_below:
                        op.unlock_adj_qty = True
                    set_adj_shelf_qty(up, n_above)
                    if n_above:
                        up.unlock_adj_qty = True
                for shelf, z in held:
                    shelf.parent = upper
                    shelf['hb_z_offset'] = max(0.0, z - (cut + st))
                    shelf['hb_anchor_top'] = 0
                if rods:
                    # The opening says where its rod sits front to back
                    # and how much shorter it is cut, so those go up with it.
                    for name in ('rod_set_from_front', 'rod_from_front',
                                 'rod_from_rear', 'rod_width_deduction'):
                        setattr(up, name, getattr(op, name))
                for rod, z in rods:
                    rod.parent = upper
                    if not rod.get('hb_anchor_top'):
                        rod['hb_z_offset'] = max(0.0, z - (cut + st))

    def _carry_shelves_above(self, opening, shelf, carry):
        """Note what a fixed shelf about to split an opening leaves
        above it: the count of the opening's dealt clip shelves on each
        side of the cut, and the held ones above it at their bay-interior
        heights, plus the rods hanging above the cut. The heights are the
        last solve's, which is where things are standing now. Nothing is
        noted when no clip shelf or rod stands above the cut - the
        opening keeps everything anyway."""
        seg_bottom = float(opening.get('hb_seg_bottom', 0.0))
        z_off = float(shelf.get('hb_z_offset', 0.0))
        try:
            seg_h = float(GeoNodeCage(opening).get_input('Dim Z'))
        except Exception:
            seg_h = 0.0
        if shelf.get('hb_anchor_top'):
            z_off = max(0.0, seg_h - z_off)
        clips = [c for c in opening.children
                 if c.get('hb_part_role') == PART_ROLE_ADJ_SHELF]
        dealt = [c for c in clips if not c.get(PROP_SHELF_HELD)]
        n_above = sum(1 for c in dealt if c.location.z > z_off)
        held = [(c, seg_bottom + float(c.location.z)) for c in clips
                if c.get(PROP_SHELF_HELD) and c.location.z > z_off]
        # Rods are measured from the top of their opening, which the cut
        # lowers to the new shelf. A rod over the cut goes up into the
        # new opening, whose top is the one it hung from; one under the
        # cut stays, held at the height it hangs at now.
        rods = []
        for c in opening.children:
            if (c.get('hb_part_role') != PART_ROLE_ROD
                    or c.get('hb_preview')):
                continue
            off = float(c.get('hb_z_offset', const.ROD_TOP_OFFSET))
            z = seg_h - off if c.get('hb_anchor_top') else off
            if z > z_off:
                rods.append((c, seg_bottom + z))
            elif c.get('hb_anchor_top'):
                c['hb_z_offset'] = max(0.0, z_off - z)
        if not n_above and not held and not rods:
            return
        side = opening.get(PROP_OPENING_SIDE, 'FRONT')
        carry[(side, seg_bottom + z_off)] = (
            opening, len(dealt) - n_above, n_above, held, rods)

    def _layout_bottom_cleats(self, layout, scene_props, sp):
        """Bottom Cleat: one continuous cleat hung under the bottom shelf
        of the hanging bays, against the wall, from the outside of one
        end panel to the outside of the other - the prior library's
        bottom support. Bays side by side whose bottoms line up share a
        cleat; a floor bay, or a bottom at another height, breaks the
        run. They are the run's own parts, tagged so they are told apart
        from the bays' cleats, and made or taken away to match."""
        runs = []
        bays = layout['bays']
        pt = scene_props.panel_thickness
        # getattr: a newer setting than some running sessions' group.
        if getattr(sp, 'bottom_cleat', False):
            start = None
            for i, bay in enumerate(bays + [None]):
                joins = (bay is not None and not bay['floor']
                         and (start is None
                              or abs(bay['z0'] - bays[start]['z0']) < 1e-4))
                if start is not None and not joins:
                    runs.append((bottom_cleat_span(layout, start, i - 1, pt),
                                 bottom_cleat_ends(layout, start, i - 1)))
                    start = None
                if (start is None and bay is not None
                        and not bay['floor']):
                    start = i
        self._layout_bay_cleats(layout, scene_props, sp)
        cleats = sorted(
            [c for c in self.obj.children if c.get('hb_bottom_cleat')],
            key=lambda o: o.get('hb_bottom_cleat_index', 0))
        while len(cleats) > len(runs):
            _remove_part_tree(cleats.pop())
        while len(cleats) < len(runs):
            part = CabinetPart()
            part.create('Bottom Cleat')
            part.obj.parent = self.obj
            # Priced and cut like any other cleat.
            part.obj['hb_part_role'] = PART_ROLE_CLEAT
            part.obj['hb_bottom_cleat'] = 1
            part.obj['hb_bottom_cleat_index'] = len(cleats)
            part.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            part.obj.rotation_euler.x = math.radians(90)
            cleats.append(part.obj)
        for cleat, (span, ends) in zip(cleats, runs):
            _place_bottom_cleat(cleat, span, scene_props, ends)

    def _layout_bay_cleats(self, layout, scene_props, sp):
        """The support cleats under some of the hanging bays
        (sp.bay_cleats), one per entry, laid out like the run-wide
        Bottom Cleat over just the bays the entry names. An entry whose
        bays have gone, or no longer hang, builds nothing; parts left by
        an entry that has gone are taken out."""
        index = {b.name: i for i, b in enumerate(self._sorted_bays())}
        bays = layout['bays']
        pt = scene_props.panel_thickness
        have = {}
        for c in list(self.obj.children):
            uid = c.get(PROP_BAY_CLEAT)
            if uid is not None:
                if uid in have:
                    _remove_part_tree(c)
                else:
                    have[uid] = c
        keep = set()
        for entry in getattr(sp, 'bay_cleats', ()):
            i = index.get(entry.first_bay)
            j = index.get(entry.last_bay)
            if not entry.uid or i is None or j is None:
                continue
            i, j = min(i, j), max(i, j)
            # One cleat runs under bays standing the same way; a span
            # that has come to mix floor and hanging bays builds none.
            if len({bool(b['floor']) for b in bays[i:j + 1]}) > 1:
                continue
            cleat = have.get(entry.uid)
            if cleat is None:
                part = CabinetPart()
                part.create('Cleat')
                part.obj.parent = self.obj
                part.obj['hb_part_role'] = PART_ROLE_CLEAT
                part.obj[PROP_BAY_CLEAT] = entry.uid
                part.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
                part.obj.rotation_euler.x = math.radians(90)
                cleat = part.obj
                have[entry.uid] = cleat
            keep.add(entry.uid)
            _place_bottom_cleat(
                cleat, bay_cleat_span(entry, layout, i, j, pt),
                scene_props, bay_cleat_ends(entry, layout, i, j, pt))
            if float(getattr(entry, 'width', 0.0)) > 0.0:
                GeoNodeCutpart(cleat).set_input('Width',
                                                float(entry.width))
        for uid, obj in have.items():
            if uid not in keep:
                _remove_part_tree(obj)

    def _run_top_height(self, layout, sp):
        """Where the run's own top sits: the run height, unless every
        bay stands on the floor at one height of its own - then the
        panels all finish there and the top goes with them. A stepped
        run keeps the run height."""
        bays = (layout or {}).get('bays') or []
        if not bays or not all(b.get('floor') for b in bays):
            return sp.height
        tops = [b['z0'] + b['height'] for b in bays]
        if max(tops) - min(tops) > _BAY_CTOP_TOL:
            return sp.height
        return tops[0]

    def _run_top_depth(self, layout, sp):
        """How deep the run's own top reaches from the back: the deepest
        bay, so a bay given a depth of its own is still covered. With
        no solved bays it is the run depth."""
        bays = (layout or {}).get('bays') or []
        if not bays:
            return sp.depth
        return max(b['depth'] for b in bays)

    def _layout_starter_parts(self, layout, scene_props, sp):
        self._top_height = self._run_top_height(layout, sp)
        self._top_depth = self._run_top_depth(layout, sp)
        # Only a unit with a top to cap takes a countertop - a base run
        # or an island. A tall or hanging unit finishes at its own top
        # shelf, so the prompt is not offered there and a value left on
        # by an older file is ignored rather than built.
        want_ctop = self.has_countertop and sp.include_countertop
        ctop = self._root_part(PART_ROLE_COUNTERTOP)
        if ctop is not None and not self.has_countertop:
            # An older file that turned a top on where one is no longer
            # offered: take the part out rather than leave it hidden in
            # the outliner and on the part list.
            bpy.data.objects.remove(ctop, do_unlink=True)
            ctop = None
        if ctop is None and want_ctop:
            # Lazily created so the prompt works on units placed before
            # the countertop landed.
            part = CabinetPart()
            part.create('Countertop')
            part.obj.parent = self.obj
            part.obj['hb_part_role'] = PART_ROLE_COUNTERTOP
            part.set_input('Mirror Y', True)
            ctop = part.obj
        if ctop is not None:
            part = GeoNodeCutpart(ctop)
            # Overhang per side. The run grows left/right by the side
            # overhangs and front/back by the front and rear ones; the
            # part is drawn from its back-left corner.
            # Overhang per side; the top is drawn from its back-left
            # corner, so the left and rear overhangs move its origin.
            oh_l = sp.countertop_overhang_left
            oh_r = sp.countertop_overhang_right
            oh_f = sp.countertop_overhang_front
            oh_b = sp.countertop_overhang_rear
            ctop.location = (-oh_l, oh_b, self._top_height)
            part.set_input('Length', sp.width + oh_l + oh_r)
            part.set_input('Width', self._top_depth + oh_f + oh_b)
            part.set_input('Thickness', sp.countertop_thickness)
            # Exposed-end treatment travels with the part so the edging
            # and corner work downstream match what was asked for here.
            ctop['hb_ctop_left_finished'] = (
                1 if sp.countertop_left_finished_end else 0)
            ctop['hb_ctop_right_finished'] = (
                1 if sp.countertop_right_finished_end else 0)
            # Only an exposed end has corners to round, so the
            # figure is recorded only where one of the two flags above
            # it is set. It is carried rather than cut into the top.
            ctop['hb_ctop_corner_radius'] = (
                const.COUNTERTOP_END_RADIUS
                if (sp.countertop_radius_finished_ends
                    and (sp.countertop_left_finished_end
                         or sp.countertop_right_finished_end))
                else 0.0)
            _set_part_hidden(ctop, not want_ctop)

        self._layout_backsplashes(scene_props, sp)
        self._layout_accent_shelf(scene_props, sp, layout)

    def _backsplash_part(self, slot):
        for c in self.obj.children:
            if (c.get('hb_part_role') == PART_ROLE_BACKSPLASH
                    and c.get('hb_splash_slot') == slot
                    and c.get(PROP_BAY_CTOP) is None):
                return c
        return None

    def _layout_backsplashes(self, scene_props, sp):
        """Upstands along the countertop's wall edges: one across the
        back, plus one at each end that meets a wall. An end marked
        finished is exposed, so it gets no splash. Lazily created the
        same way the countertop is, so turning the prompt on works on
        units built before it existed. Splash thickness follows the
        countertop's, matching the prior library.

        Each splash is anchored on the countertop edge it stands on, so
        its thickness has to grow back across the top rather than out
        past that edge: the rear one forward off the back edge and the
        right-hand one inward off the right edge, which is what the two
        mirrored slots below are for. The left one already grows the
        right way unmirrored. Orientation and mirroring are rewritten on
        every pass so a splash built before this was settled corrects
        itself the next time the closet recalculates."""
        on = (self.has_countertop and sp.include_countertop
              and sp.include_backsplash)
        oh_l = sp.countertop_overhang_left
        oh_r = sp.countertop_overhang_right
        oh_f = sp.countertop_overhang_front
        oh_b = sp.countertop_overhang_rear
        thk = sp.countertop_thickness
        run = sp.width + oh_l + oh_r
        reach = abs(getattr(self, '_top_depth', sp.depth) + oh_f + oh_b - thk)
        z = getattr(self, '_top_height', sp.height) + thk
        specs = (
            ('REAR', on, "Backsplash",
             (-oh_l, oh_b, z), 0.0, run, True),
            ('LEFT', on and not sp.countertop_left_finished_end,
             "Left Backsplash", (-oh_l, oh_b - thk, z),
             math.radians(-90), reach, False),
            ('RIGHT', on and not sp.countertop_right_finished_end,
             "Right Backsplash", (sp.width + oh_r, oh_b - thk, z),
             math.radians(-90), reach, True),
        )
        for slot, show, label, loc, rot_z, length, mirror_z in specs:
            splash = self._backsplash_part(slot)
            if splash is not None and not self.has_countertop:
                # An older file that turned a top on where one is no
                # longer offered: take the splash out with it rather than
                # leave it hidden in the outliner and on the part list.
                bpy.data.objects.remove(splash, do_unlink=True)
                continue
            if splash is None:
                if not show:
                    continue
                part = CabinetPart()
                part.create(label)
                part.obj.parent = self.obj
                part.obj['hb_part_role'] = PART_ROLE_BACKSPLASH
                part.obj['hb_splash_slot'] = slot
                splash = part.obj
            # Tipped up on edge so its height stands off the top, then
            # turned to run along whichever edge it belongs to.
            splash.rotation_euler = (math.radians(-90), 0.0, rot_z)
            splash.location = loc
            cut = GeoNodeCutpart(splash)
            cut.set_input('Mirror Y', True)
            cut.set_input('Mirror Z', mirror_z)
            cut.set_input('Length', length)
            cut.set_input('Width', sp.backsplash_height)
            cut.set_input('Thickness', thk)
            _set_part_hidden(splash, not show)

    def _layout_bay_countertops(self, layout, scene_props, sp):
        """The countertops over some of the bays (sp.bay_countertops):
        each one's top and splashes, built like the run's own and laid
        over the bays it names. An entry whose bays have gone builds
        nothing, and parts left by an entry that has gone are taken
        out."""
        index = {b.name: i for i, b in enumerate(self._sorted_bays())}
        pt = scene_props.panel_thickness
        thk = sp.countertop_thickness
        have = {}
        for c in list(self.obj.children):
            uid = c.get(PROP_BAY_CTOP)
            if uid is not None:
                have.setdefault((uid, c.get(PROP_BAY_CTOP_SLOT)), c)
        keep = set()
        for entry in sp.bay_countertops:
            i = index.get(entry.first_bay)
            j = index.get(entry.last_bay)
            if not entry.uid or i is None or j is None:
                continue
            span = bay_countertop_span(layout, min(i, j), max(i, j), pt)
            oh_l, oh_r = entry.overhang_left, entry.overhang_right
            oh_f = entry.overhang_front
            run = span['x1'] - span['x0'] + oh_l + oh_r
            x0 = span['x0'] - oh_l
            z = span['z']
            depth = span['depth']
            splash = entry.include_backsplash
            reach = abs(depth + oh_f - thk)
            specs = (
                # slot, show, label, location, rotation, length, width,
                # mirror z
                ('TOP', True, "Countertop", (x0, 0.0, z),
                 (0.0, 0.0, 0.0), run, depth + oh_f, False),
                ('REAR', splash, "Backsplash", (x0, 0.0, z + thk),
                 (math.radians(-90), 0.0, 0.0), run,
                 entry.backsplash_height, True),
                ('LEFT', splash and not entry.left_finished_end,
                 "Left Backsplash", (x0, -thk, z + thk),
                 (math.radians(-90), 0.0, math.radians(-90)), reach,
                 entry.backsplash_height, False),
                ('RIGHT', splash and not entry.right_finished_end,
                 "Right Backsplash", (x0 + run, -thk, z + thk),
                 (math.radians(-90), 0.0, math.radians(-90)), reach,
                 entry.backsplash_height, True),
            )
            for slot, show, label, loc, rot, length, width, mirror_z \
                    in specs:
                obj = have.get((entry.uid, slot))
                if obj is None:
                    if not show:
                        continue
                    part = CabinetPart()
                    part.create(label)
                    part.obj.parent = self.obj
                    part.obj['hb_part_role'] = (
                        PART_ROLE_COUNTERTOP if slot == 'TOP'
                        else PART_ROLE_BACKSPLASH)
                    part.obj[PROP_BAY_CTOP] = entry.uid
                    part.obj[PROP_BAY_CTOP_SLOT] = slot
                    if slot != 'TOP':
                        part.obj['hb_splash_slot'] = slot
                    obj = part.obj
                    have[(entry.uid, slot)] = obj
                keep.add(obj.name)
                obj.location = loc
                obj.rotation_euler = rot
                cut = GeoNodeCutpart(obj)
                cut.set_input('Mirror Y', True)
                cut.set_input('Mirror Z', mirror_z)
                cut.set_input('Length', length)
                cut.set_input('Width', width)
                cut.set_input('Thickness', thk)
                if slot == 'TOP':
                    obj['hb_ctop_left_finished'] = (
                        1 if entry.left_finished_end else 0)
                    obj['hb_ctop_right_finished'] = (
                        1 if entry.right_finished_end else 0)
                    obj['hb_ctop_corner_radius'] = 0.0
                _set_part_hidden(obj, not show)
        for obj in have.values():
            if obj.name not in keep:
                _remove_part_tree(obj)

    def _layout_accent_shelf(self, scene_props, sp, layout=None):
        """A decorative shelf laid on top of the run at the panel top,
        projecting forward by the overhang and past each finished end by
        the same amount - a plain shelf part identified by its role.

        Bays standing at the same top and depth share one piece. Where
        the top or the depth steps, it is cut there the reference version's
        way (TOP_ACCENT_SHELF_X / _WIDTH): against a taller neighbour it
        stops at the partition; over a lower one it runs across the
        partition and out past it by the overhang; between bays of one
        height the deeper one's piece wraps past the partition by the
        overhang and the shallower one's starts that far in. Tops are
        compared where they stand (a floor bay beside a hanging one of
        the same height is a step)."""
        want = sp.add_top_accent_shelf
        shelves = sorted((c for c in self.obj.children
                          if c.get('hb_part_role') == PART_ROLE_ACCENT_SHELF),
                         key=lambda o: o.get('hb_accent_index', 0))
        if not want:
            # Off: nothing is made, and a stepped run's extra pieces are
            # dropped. One is kept, hidden, so turning the shelf back on
            # finds the finish it was given.
            while len(shelves) > 1:
                _remove_part_tree(shelves.pop())
            for shelf in shelves:
                _set_part_hidden(shelf, True)
            return
        ovh = sp.top_accent_overhang
        if sp.top_accent_set_sides:
            left = sp.top_accent_overhang_left
            right = sp.top_accent_overhang_right
        else:
            # Out over a wall filler to the wall; past a finished end by
            # the overhang; flush otherwise.
            def _end(filler, finished):
                if filler > 0.0:
                    return filler
                return ovh if finished else 0.0
            left = _end(sp.left_side_wall_filler, sp.left_finished_end)
            right = _end(sp.right_side_wall_filler, sp.right_finished_end)

        # (x start, x end, top, depth) per piece.
        bays = (layout or {}).get('bays') or []
        pieces = []
        if not bays:
            pieces.append((-left, sp.width + right, sp.height, sp.depth))
        else:
            tol = 1.0e-4
            tops = [b['z0'] + b['height'] for b in bays]
            groups = []
            for i, b in enumerate(bays):
                if (groups and abs(tops[i] - tops[groups[-1][0]]) < tol
                        and abs(b['depth'] - bays[groups[-1][0]]['depth'])
                        < tol):
                    groups[-1].append(i)
                else:
                    groups.append([i])
            last = len(bays) - 1
            for g in groups:
                a, z = g[0], g[-1]
                top, depth = tops[a], bays[a]['depth']
                if a == 0:
                    x0 = -left
                else:
                    p = a - 1
                    j0 = bays[p]['x'] + bays[p]['width']
                    j1 = bays[a]['x']
                    if tops[p] > top + tol:
                        x0 = j1
                    elif tops[p] < top - tol:
                        x0 = j0 - ovh
                    elif bays[p]['depth'] > depth:
                        x0 = j1 + ovh
                    else:
                        x0 = j0 - ovh
                if z == last:
                    x1 = sp.width + right
                else:
                    n = z + 1
                    j0 = bays[z]['x'] + bays[z]['width']
                    j1 = bays[n]['x']
                    if tops[n] > top + tol:
                        x1 = j0
                    elif tops[n] < top - tol:
                        x1 = j1 + ovh
                    elif bays[n]['depth'] > depth:
                        x1 = j0 - ovh
                    else:
                        x1 = j1 + ovh
                pieces.append((x0, x1, top, depth))

        # A piece longer than the stock is split, 95" from its start and
        # the rest after it (reference calc_split_top).
        cap = const.TOP_ACCENT_MAX_LENGTH
        split = []
        for x0, x1, top, depth in pieces:
            while x1 - x0 > cap + 1.0e-4:
                split.append((x0, x0 + cap, top, depth))
                x0 += cap
            split.append((x0, x1, top, depth))
        pieces = split

        # One part per piece, made or dropped to match.
        while len(shelves) > len(pieces):
            _remove_part_tree(shelves.pop())
        while len(shelves) < len(pieces):
            part = CabinetPart()
            part.create('Top Accent Shelf')
            part.obj.parent = self.obj
            part.obj['hb_part_role'] = PART_ROLE_ACCENT_SHELF
            part.set_input('Mirror Y', True)
            if shelves and GeoNodeCutpart(shelves[0]).get_input(
                    'Top Surface') is not None:
                from . import materials_closets
                materials_closets.apply_to_part(part.obj)
            shelves.append(part.obj)
        for k, (shelf, (x0, x1, top, depth)) in enumerate(
                zip(shelves, pieces)):
            shelf['hb_accent_index'] = k
            shelf.location = (x0, 0.0, top)
            part = GeoNodeCutpart(shelf)
            part.set_input('Length', max(x1 - x0, 0.001))
            part.set_input('Width', depth + ovh)
            part.set_input('Thickness', scene_props.shelf_thickness)
            _set_part_hidden(shelf, not want)

    def _bridge_part(self, side, slot):
        for c in self.obj.children:
            if (c.get('hb_part_role') == PART_ROLE_BRIDGE_SHELF
                    and c.get('hb_bridge_side') == side
                    and c.get('hb_bridge_slot') == slot):
                return c
        return None

    def _layout_bridge_parts(self, layout, scene_props, sp):
        """Corner-clearance bridge shelves (idprop-driven, lazy-created
        like the countertop). When a starter is pulled back from a wall
        corner to leave access clearance beside a perpendicular
        neighbor, the top bridge shelf spans the gap from this starter's
        end panel to the neighbor's body; an optional bottom shelf +
        kick close the gap at the floor. Parts ride the corner-side
        bay's depth and shelf heights so they line up with that bay's
        fixed shelves (top_z / bottom_z are shelf undersides)."""
        st = scene_props.shelf_thickness
        # One-time migration: units built before the bridge prompts
        # existed carry the settings as idprops. Move them onto the
        # prompts once, then read the prompts from here on.
        for key in ('left', 'right'):
            if f'hb_bridge_{key}' in self.obj:
                setattr(sp, f'bridge_{key}',
                        bool(self.obj[f'hb_bridge_{key}']))
                del self.obj[f'hb_bridge_{key}']
            if f'hb_bridge_w_{key}' in self.obj:
                setattr(sp, f'bridge_{key}_width',
                        float(self.obj[f'hb_bridge_w_{key}']))
                del self.obj[f'hb_bridge_w_{key}']
            if f'hb_bridge_bot_{key}' in self.obj:
                setattr(sp, f'include_bottom_bridge_{key}',
                        bool(self.obj[f'hb_bridge_bot_{key}']))
                del self.obj[f'hb_bridge_bot_{key}']

        for side in ('LEFT', 'RIGHT'):
            key = side.lower()
            enabled = getattr(sp, f'bridge_{key}')
            span = getattr(sp, f'bridge_{key}_width')
            bottom_on = (enabled
                         and getattr(sp, f'include_bottom_bridge_{key}'))
            bay = layout['bays'][0 if side == 'LEFT' else -1]
            base_x = -span if side == 'LEFT' else sp.width
            specs = (
                ('TOP', enabled),
                ('BOTTOM', bottom_on),
                ('KICK', bottom_on and bay['floor'] and bay['kick'] > 0.0),
            )
            for slot, slot_on in specs:
                part_obj = self._bridge_part(side, slot)
                show = slot_on and span > 1e-4
                if part_obj is None:
                    if not show:
                        continue
                    part = CabinetPart()
                    part.create(f"{side.title()} Bridge "
                                + ('Toe Kick' if slot == 'KICK'
                                   else 'Shelf'))
                    part.obj.parent = self.obj
                    part.obj['hb_part_role'] = PART_ROLE_BRIDGE_SHELF
                    part.obj['hb_bridge_side'] = side
                    part.obj['hb_bridge_slot'] = slot
                    if slot == 'KICK':
                        # Same stand-up orientation as the bay kicks.
                        part.obj.rotation_euler.x = math.radians(-90)
                    part.set_input('Mirror Y', True)
                    part_obj = part.obj
                cut = GeoNodeCutpart(part_obj)
                if slot == 'KICK':
                    # The strip runs past the far end of the gap by the
                    # kick setback so it meets the neighbor's recessed
                    # kick line instead of stopping at its side panel.
                    kick_len = span + sp.toe_kick_setback
                    kick_x = -kick_len if side == 'LEFT' else sp.width
                    part_obj.location = (
                        kick_x, -bay['depth'] + sp.toe_kick_setback, 0.0)
                    cut.set_input('Length', kick_len)
                    cut.set_input('Width', bay['kick'])
                else:
                    z = bay['z0'] + (bay['top_z'] if slot == 'TOP'
                                     else bay['bottom_z'])
                    part_obj.location = (base_x, 0.0, z)
                    cut.set_input('Length', span)
                    cut.set_input('Width', bay['depth'])
                cut.set_input('Thickness', st)
                _set_part_hidden(part_obj, not show)

    # -----------------------------------------------------------------
    # Structural mutation (insert / delete bay)
    # -----------------------------------------------------------------
    def insert_bay(self, anchor_index, direction):
        """Insert a new bay next to an existing one.

        direction: 'BEFORE' (new bay takes the anchor's slot) or 'AFTER'.
        The new bay copies the anchor's height/depth/floor_mounted and
        comes in unlocked at width 0, so the redistributor immediately
        gives it an equal share. Panel i is the LEFT panel of bay i, so
        inserting at index k adds one panel at index k+1 and bumps every
        panel index >= k+1 and bay index >= k.
        """
        bays = self._sorted_bays()
        # A run holds at most MAX_BAY_QTY openings (the reference's eight).
        if not bays or len(bays) >= const.MAX_BAY_QTY:
            return None
        anchor_index = max(0, min(anchor_index, len(bays) - 1))
        anchor_bay = bays[anchor_index]
        k = anchor_index if direction == 'BEFORE' else anchor_index + 1

        cabinet_id = id(self.obj)
        _RECALCULATING.add(cabinet_id)
        _DISTRIBUTING_WIDTHS.add(cabinet_id)
        try:
            for bay_obj in bays:
                idx = bay_obj.get('hb_bay_index', 0)
                if idx >= k:
                    bay_obj['hb_bay_index'] = idx + 1
                    bay_obj.hb_closet_bay.bay_index = idx + 1
            for panel_obj in self._sorted_panels():
                idx = panel_obj.get('hb_panel_index', 0)
                if idx >= k + 1:
                    panel_obj['hb_panel_index'] = idx + 1

            panel = CabinetPart()
            panel.create(f'Partition {k + 2}')
            panel.obj.parent = self.obj
            panel.obj['hb_part_role'] = PART_ROLE_PANEL
            panel.obj['hb_panel_index'] = k + 1
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.set_input('Mirror Y', True)
            panel.set_input('Mirror Z', True)

            bay = ClosetBay()
            bay.create(f'Bay {k + 1}')
            bay.obj.parent = self.obj
            bay.obj['hb_bay_index'] = k
            src = anchor_bay.hb_closet_bay
            bp = bay.obj.hb_closet_bay
            bp.bay_index = k
            bp.width = 0.0
            bp.unlock_width = False
            bp.height = src.height
            bp.depth = src.depth
            bp.unlock_height = src.unlock_height
            bp.unlock_depth = src.unlock_depth
            bp.floor_mounted = src.floor_mounted
            self._build_bay_parts(bay.obj)
        finally:
            _RECALCULATING.discard(cabinet_id)
            _DISTRIBUTING_WIDTHS.discard(cabinet_id)

        self.recalculate()
        hide_removed_parts(self.obj)
        return bay.obj

    def delete_bay(self, bay_index):
        """Delete the bay at bay_index plus one shared panel. Refuses to
        leave zero bays. Deleting bay k removes panel k+1 (the panel to
        its right), except for the last bay which removes panel k."""
        bays = self._sorted_bays()
        if len(bays) <= 1:
            return False
        bay_index = max(0, min(bay_index, len(bays) - 1))
        removed_panel_idx = (bay_index + 1
                             if bay_index < len(bays) - 1 else bay_index)

        cabinet_id = id(self.obj)
        _RECALCULATING.add(cabinet_id)
        _DISTRIBUTING_WIDTHS.add(cabinet_id)
        try:
            bay_obj = bays[bay_index]
            for child in list(bay_obj.children_recursive):
                bpy.data.objects.remove(child, do_unlink=True)
            bpy.data.objects.remove(bay_obj, do_unlink=True)

            for panel_obj in self._sorted_panels():
                idx = panel_obj.get('hb_panel_index', 0)
                if idx == removed_panel_idx:
                    bpy.data.objects.remove(panel_obj, do_unlink=True)
                    break
            for panel_obj in self._sorted_panels():
                idx = panel_obj.get('hb_panel_index', 0)
                if idx > removed_panel_idx:
                    panel_obj['hb_panel_index'] = idx - 1
            for other in self._sorted_bays():
                idx = other.get('hb_bay_index', 0)
                if idx > bay_index:
                    other['hb_bay_index'] = idx - 1
                    other.hb_closet_bay.bay_index = idx - 1
        finally:
            _RECALCULATING.discard(cabinet_id)
            _DISTRIBUTING_WIDTHS.discard(cabinet_id)

        self.recalculate()
        hide_removed_parts(self.obj)
        return True


# ---------------------------------------------------------------------------
# Starter subclasses
# ---------------------------------------------------------------------------
class BaseClosetStarter(ClosetStarter):
    default_closet_type = 'BASE'
    has_countertop = True


class TallClosetStarter(ClosetStarter):
    default_closet_type = 'TALL'


class HangingClosetStarter(ClosetStarter):
    """Same floor-standing envelope as Tall, but its bays hang from the
    run top (leaving open space below). Grabbing a bay's bottom edge and
    dragging it to the floor converts that bay to floor-mounted."""
    default_closet_type = 'HANGING'
    has_toe_kick = False       # initial bays hang (no kick shown)
    floor_mounted = False
    allows_toe_kick = True     # a bay dropped to the floor gets a kick

    def _default_bay_height(self, scene_props, sp):
        return const.snap_system_height_down(
            scene_props.hanging_panel_height)


class IslandClosetStarter(ClosetStarter):
    has_hang_rail = False
    """Single-sided island: Base geometry plus an applied back closing
    the rear face."""
    default_closet_type = 'ISLAND'
    has_countertop = True
    has_applied_back = True
    # The reference put every island's top over all four sides and placed it with
    # its backsplash off (drop_island: Turn Off Backsplash).
    ctop_overhang_all = True
    starts_with_backsplash = False


class DoubleIslandClosetStarter(IslandClosetStarter):
    """Double-sided island: deep carcass accessible from both faces with
    a center back in each bay, rear toe kick, and a countertop that
    overhangs all around. Each bay carries FRONT and BACK openings."""
    has_applied_back = False
    is_double = True
    default_depth = const.ISLAND_DOUBLE_DEPTH


class LShelfClosetStarter(GeoNodeCage):
    """Inside-corner L-shelf unit: two wing panels against the walls,
    wall support strips at the corner, and a stack of L-shaped shelves
    (a full-footprint cutpart with the inner corner cut away, square
    or rounded). No bays/openings - its own recalculate() lays the
    whole unit out. Local space: corner at the origin, right wing runs
    +X along the back wall, left wing runs -Y along the side wall.

    Reuses Closet_Starter_Props for W/H/D (so the overlay labels and
    prompts work unchanged); wing depths and shelf count ride idprops:
      'hb_l_left_depth' / 'hb_l_right_depth' / 'hb_l_shelf_qty'
    """
    default_closet_type = 'BASE'
    has_toe_kick = True
    floor_mounted = True
    is_corner = True
    # Its panels stand against the walls the way a run's do, so they
    # are notched around the room's baseboard the same way (the reference notched
    # every corner Panel: left, right and back).
    _BASEBOARD_NOTCHES = ClosetStarter._BASEBOARD_NOTCHES
    _notch_for_baseboard = ClosetStarter._notch_for_baseboard
    # A panel accessory hangs on a wing panel the way it hangs on a
    # run's partition (the reference let accessories into a corner's opening),
    # so the run's accessory machinery is borrowed whole.
    _acc_model = ClosetStarter._acc_model
    _acc_placeholder = ClosetStarter._acc_placeholder
    _placeholder_material = ClosetStarter._placeholder_material
    _size_placeholder = ClosetStarter._size_placeholder
    _fit_cage_to_model = ClosetStarter._fit_cage_to_model
    _acc_custom_box = ClosetStarter._acc_custom_box
    _model_front_reach = ClosetStarter._model_front_reach
    _model_depth = ClosetStarter._model_depth
    _accessory_setback = ClosetStarter._accessory_setback
    _layout_panel_accessory = ClosetStarter._layout_panel_accessory
    _warn_accessory_fit = ClosetStarter._warn_accessory_fit
    has_hang_rail = True
    # Placement flags read by the place modal.
    default_depth = const.L_SHELF_SIZE

    def default_height(self, scene_props):
        return const.snap_system_height_down({
            'BASE': scene_props.base_panel_height,
            'TALL': scene_props.tall_panel_height,
            'UPPER': scene_props.hanging_panel_height,
        }[self.default_closet_type])

    def create_starter(self, name, bay_qty=1):
        super().create(name)
        self.obj[TAG_STARTER_CAGE] = True
        self.obj['CLASS_NAME'] = self.__class__.__name__
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_starter_commands'
        self.obj.display_type = 'WIRE'
        self.set_input('Mirror Y', True)

        scene_props = run_sizes(self.obj)
        cabinet_id = id(self.obj)
        _RECALCULATING.add(cabinet_id)
        try:
            sp = self.obj.hb_closet_starter
            sp.closet_type = ('HANGING'
                              if self.default_closet_type == 'UPPER'
                              else self.default_closet_type)
            sp.toe_kick_height = (scene_props.toe_kick_height
                                  if self.has_toe_kick else 0.0)
            sp.toe_kick_setback = scene_props.toe_kick_setback
            sp.include_countertop = False
            # The reference's corner wings took the tall panel depth.
            sp.l_left_depth = float(scene_props.default_tall_panel_depth)
            sp.l_right_depth = float(scene_props.default_tall_panel_depth)
            # A new corner is dropped empty - its top and bottom only,
            # as the reference's corner was until an insert went in. Shelves put
            # in it deal their count by height then (default_l_shelf_qty).
            sp.l_interior = 'NONE'
            sp.l_shelf_qty = 0
            sp.l_back_width = float(const.L_BACK_STRIP_WIDTH)
            sp.l_flip_partition = False
            # Construction default with no prompt (wall offset).
            self.obj['hb_l_wall_offset'] = float(const.L_WALL_OFFSET)
            corner_size = scene_props.default_corner_closet_size
            sp.width = corner_size
            sp.height = self.default_height(scene_props)
            sp.depth = corner_size
            self._build_parts(scene_props)
        finally:
            _RECALCULATING.discard(cabinet_id)
        self.recalculate()
        hide_removed_parts(self.obj)

    def _build_parts(self, scene_props):
        # Wing end panels (verticals like the run panels).
        for role_idx, pname in ((0, 'Right Wing Panel'),
                                (1, 'Left Wing Panel')):
            panel = CabinetPart()
            panel.create(pname)
            panel.obj.parent = self.obj
            panel.obj['hb_part_role'] = PART_ROLE_PANEL
            panel.obj['hb_panel_index'] = role_idx
            panel.obj.rotation_euler.y = math.radians(-90)
            panel.set_input('Mirror Y', True)
            panel.set_input('Mirror Z', True)
        # Back Partition: one
        # full-height vertical strip lying parallel to the back wall
        # (or the side wall when flipped) that the L shelves notch
        # around. Construction only - the geometry, role and idprops
        # left here are what anything downstream reads.
        self._make_back_partition()
        # Toe kicks (one per wing front; hidden for hung units).
        for pname, rz, my, mz in (('Right Wing Kick', 0.0, True, False),
                                  ('Left Wing Kick', -90.0, True, True)):
            kick = CabinetPart()
            kick.create(pname)
            kick.obj.parent = self.obj
            kick.obj['hb_part_role'] = PART_ROLE_TOE_KICK
            kick.obj['hb_l_kick'] = pname
            kick.obj.rotation_euler.x = math.radians(-90)
            kick.obj.rotation_euler.z = math.radians(rz)
            kick.set_input('Mirror Y', my)
            kick.set_input('Mirror Z', mz)

    def _make_back_partition(self):
        part = CabinetPart()
        part.create('Back Partition')
        part.obj.parent = self.obj
        part.obj['hb_part_role'] = PART_ROLE_PANEL
        part.obj['hb_panel_index'] = 2
        part.obj['hb_l_partition'] = True
        # Width-lookup key (the back-support width the L-shelf rear
        # notch derives from).
        part.obj['hb_l_strip'] = 'Back Partition'
        part.obj.rotation_euler.y = math.radians(-90)
        part.set_input('Mirror Y', True)
        part.set_input('Mirror Z', True)
        return part

    def _reconcile_back_partition(self):
        """Ensure one Back Partition exists; drop the earlier horizontal
        wall strips (pre-partition construction) from older files."""
        part = None
        for c in list(self.obj.children):
            if c.get('hb_l_partition'):
                part = c
            elif c.get('hb_l_strip') in ('Back Wall Strip',
                                         'Side Wall Strip'):
                bpy.data.objects.remove(c, do_unlink=True)
        if part is None:
            part = self._make_back_partition().obj
        return part

    def _corner_wall_part(self, key, name, role, rot_z):
        """One of the strips that stand against the two walls - the
        cleats the unit is fixed with and the rails it hangs from.
        Made on demand, so a corner built before these landed gains
        them on its next recalculation."""
        for c in self.obj.children:
            if c.get('hb_l_wall_part') == key:
                return c
        part = CabinetPart()
        part.create(name)
        part.obj.parent = self.obj
        part.obj['hb_part_role'] = role
        part.obj['hb_l_wall_part'] = key
        part.obj.rotation_euler.x = math.radians(90)
        part.obj.rotation_euler.z = math.radians(rot_z)
        return part.obj

    def _l_shelf_wanted(self):
        """How many shelves a corner unit holds, top and bottom in.

        A unit hung with rods keeps its top and bottom - they are the
        carcass, not shelves someone asked for - and the double hang
        adds the one between the rods, which is always fixed."""
        sp = self.obj.hb_closet_starter
        if sp.l_interior in ('ROD', 'NONE'):
            return 2
        if sp.l_interior == 'DOUBLE':
            return 3
        return max(0, int(sp.l_shelf_qty)) + 2

    def _corner_cage(self, tag, name, menu_id):
        for c in self.obj.children:
            if c.get(tag):
                return c
        cage = GeoNodeCage()
        cage.create(name)
        cage.obj.parent = self.obj
        cage.obj[tag] = True
        cage.obj['MENU_ID'] = menu_id
        cage.set_input('Mirror Y', True)
        # Shown by the selection mode that wants it, like a bay's cage.
        cage.obj.display_type = 'WIRE'
        cage.obj.hide_viewport = True
        return cage.obj

    def _notch_corner_cage(self, cage_obj, W, D, LD, RD, h):
        """Cut the room's corner out of a corner cage so its highlight
        reads as the L the unit is, not the square it stands in."""
        name = 'Corner Notch'
        mod = cage_obj.modifiers.get(name)
        cpm = CabinetPartModifier(cage_obj)
        if mod is None:
            cpm.add_node('CPM_CORNERNOTCH', name)
            cpm.set_input('Flip X', True)
            cpm.set_input('Flip Y', True)
        else:
            cpm.mod = mod
        cpm.set_input('X', max(W - LD, 0.0))
        cpm.set_input('Y', max(D - RD, 0.0))
        cpm.set_input('Route Depth', h + 0.01)

    def _layout_corner_cages(self, W, D, H, LD, RD, spans):
        """The cages the Bays and Openings selection modes show for a
        corner: the whole unit, and one for each opening its shelves and
        rods go in - the space between its bottom and top shelf, or
        each space the fixed L shelves divide that into. Returns the
        opening cages, bottom to top."""
        bay = self._corner_cage(TAG_CORNER_BAY_CAGE, 'Corner Bay',
                                'HOME_BUILDER_MT_closet_corner_bay_commands')
        bay.location = (0.0, 0.0, 0.0)
        g = GeoNodeCage(bay)
        g.set_input('Dim X', W)
        g.set_input('Dim Y', D)
        g.set_input('Dim Z', H)
        self._notch_corner_cage(bay, W, D, LD, RD, H)
        openings = [c for c in self.obj.children
                    if c.get(TAG_CORNER_OPENING_CAGE)]
        openings.sort(key=lambda o: int(o.get(PROP_L_SEG, 0)))
        while len(openings) > len(spans):
            # An opening merged away: what hung in it goes to the one
            # below (removing a divider moves it first, keeping its
            # height; this is the fallback).
            gone = openings.pop()
            keep = openings[-1]
            for child in list(gone.children):
                child.parent = keep
            bpy.data.objects.remove(gone, do_unlink=True)
        while len(openings) < len(spans):
            openings.append(self._new_corner_opening_cage())
        for k, (opening, (lo, hi, _cfg)) in enumerate(zip(openings, spans)):
            opening[PROP_L_SEG] = k
            opening.location = (0.0, 0.0, lo)
            g = GeoNodeCage(opening)
            g.set_input('Dim X', W)
            g.set_input('Dim Y', D)
            g.set_input('Dim Z', max(hi - lo, 0.001))
            self._notch_corner_cage(opening, W, D, LD, RD, hi - lo)
        return openings

    def _new_corner_opening_cage(self):
        cage = GeoNodeCage()
        cage.create('Corner Opening')
        cage.obj.parent = self.obj
        cage.obj[TAG_CORNER_OPENING_CAGE] = True
        cage.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_corner_opening_commands'
        cage.set_input('Mirror Y', True)
        # Shown by the selection mode that wants it, like a bay's cage.
        cage.obj.display_type = 'WIRE'
        cage.obj.hide_viewport = True
        return cage.obj

    def _reconcile_l_rods(self, want):
        """The rods in a corner unit: none, one, or two.

        A rod does not turn the corner - the hardware will not do it
        and the prior library never tried. It runs along one wing and
        stops, and which wing is a choice."""
        rods = [c for c in self.obj.children
                if c.get('hb_part_role') == PART_ROLE_ROD]
        rods.sort(key=lambda o: o.get('hb_l_index', 0))
        while len(rods) > want:
            _remove_part_tree(rods.pop())
        while len(rods) < want:
            rod = ClosetRod()
            rod.create()
            rod.obj.parent = self.obj
            rod.obj['hb_part_role'] = PART_ROLE_ROD
            rod.obj['hb_l_index'] = len(rods)
            rods.append(rod.obj)
        return rods

    def _layout_l_rods(self, rods, W, D, LD, RD, l_pt, r_pt, z_tops):
        """Stand each rod along its wing, a foot out from the wall it
        does not run along and clear of the one it does.

        The figures are the prior library's: twelve inches off the
        opposite wall, three quarters of an inch clear at each end,
        and hung the standard drop below whatever is above it. Both are
        measured from the opening, which stands the wall offset in from
        each wall (the reference hung the rod off the corner's opening)."""
        sp = self.obj.hb_closet_starter
        on_left = bool(sp.l_rod_on_left)
        wo = self.obj.get('hb_l_wall_offset', const.L_WALL_OFFSET)
        # Out from the wall behind the rod's wing (Rod Dim From Rear),
        # or back from the front of that wing (Dim From Front). The
        # wings are measured from the walls.
        if sp.l_rod_set_from_front:
            wing = LD if on_left else RD
            out = max(wing - sp.l_rod_from_front, wo)
        else:
            out = wo + sp.l_rod_from_rear
        gap = wo + const.L_ROD_END_GAP
        # The rod is cut short of the end panel it meets by the same
        # deduction a section's rod takes, so it fits its socket.
        deduct = const.ROD_WIDTH_DEDUCTION
        for rod, z_top in zip(rods, z_tops):
            geo = GeoNodeObject(rod)
            if on_left:
                # Along the side wall: runs back down -Y.
                length = max(D - l_pt - gap - deduct, 0.001)
                rod.rotation_euler.z = math.radians(-90)
                rod.location = (out, -gap, z_top - const.ROD_TOP_OFFSET)
            else:
                # Along the back wall: runs across +X.
                length = max(W - r_pt - gap - deduct, 0.001)
                rod.rotation_euler.z = 0.0
                rod.location = (gap, -out, z_top - const.ROD_TOP_OFFSET)
            geo.set_input('Dim X', length)
            rod['hb_l_on_left'] = 1 if on_left else 0
            # Profile, finish and hangers as any other rod takes them
            # (the reference's corner rod hung three hangers, Remove Hangers off).
            layout_wall_rod(rod, allow_hangers=not sp.l_remove_hangers)

    def _warn_l_rod(self, W, D, has_rod):
        """A rod needs the wing it does not run along to be deep
        enough for the clothes on it to clear - two feet, the way the
        prior library had it. Said rather than prevented."""
        sp = self.obj.hb_closet_starter
        if not has_rod:
            if PROP_ACCESSORY_WARNING in self.obj:
                del self.obj[PROP_ACCESSORY_WARNING]
            return ''
        # The rod on the side wall hangs its clothes across the back
        # wall's run (X), the back-wall rod across the side's (Y).
        across = W if sp.l_rod_on_left else D
        msg = ''
        if across + 0.0005 < const.L_ROD_MIN_CLEAR:
            wall = "back" if sp.l_rod_on_left else "side"
            msg = ("A rod needs %s across the %s wall for the clothes "
                   "to clear; this corner is %s"
                   % (_in_str(const.L_ROD_MIN_CLEAR), wall,
                      _in_str(across)))
        if msg:
            self.obj[PROP_ACCESSORY_WARNING] = msg
        elif PROP_ACCESSORY_WARNING in self.obj:
            del self.obj[PROP_ACCESSORY_WARNING]
        return msg

    def _new_l_shelf(self, index):
        shelf = CabinetPart()
        shelf.create('L Shelf')
        shelf.obj.parent = self.obj
        shelf.obj['hb_part_role'] = PART_ROLE_FIXED_SHELF
        shelf.obj['hb_l_index'] = index
        shelf.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
        shelf.set_input('Mirror Y', True)
        shelf.add_part_modifier('CPM_CORNERNOTCH', 'L Notch')
        # The rounded front corner is a second cut on the same
        # corner rather than a setting on the first - only one of
        # the pair is ever shown.
        shelf.add_part_modifier('CPM_RADIUSNOTCH', 'L Radius')
        shelf.add_part_modifier('CPM_CORNERNOTCH', 'Back Notch')
        return shelf.obj

    def _layout_corner_accent(self, sp, W, D, H, LD, RD, st, use_radius,
                              rad):
        """The top accent shelf on a corner unit: one L-shaped piece
        laid on the panel tops from the walls out, each wing projecting
        past its front by the overhang and each end past a finished end
        panel by it (or by its own figure when the ends are set
        separately), so it carries on from the accent shelf of the run
        beside it. The inner corner is cut the way the unit's top shelf
        is - square, or rounded when the top is rounded."""
        want = bool(sp.add_top_accent_shelf)
        shelf = next((c for c in self.obj.children
                      if c.get('hb_part_role') == PART_ROLE_ACCENT_SHELF),
                     None)
        if shelf is None:
            if not want:
                return
            part = CabinetPart()
            part.create('Top Accent Shelf')
            part.obj.parent = self.obj
            part.obj['hb_part_role'] = PART_ROLE_ACCENT_SHELF
            part.obj['hb_accent_index'] = 0
            part.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            part.set_input('Mirror Y', True)
            part.add_part_modifier('CPM_CORNERNOTCH', 'L Notch')
            part.add_part_modifier('CPM_RADIUSNOTCH', 'L Radius')
            shelf = part.obj
        if not want:
            _set_part_hidden(shelf, True)
            return
        ovh = float(sp.top_accent_overhang)
        if sp.top_accent_set_sides:
            left = float(sp.top_accent_overhang_left)
            right = float(sp.top_accent_overhang_right)
        else:
            left = ovh if (sp.left_finished_end
                           and not sp.turn_off_left_panel) else 0.0
            right = ovh if (sp.right_finished_end
                            and not sp.turn_off_right_panel) else 0.0
        length = W + right
        width = D + left
        shelf.location = (0.0, 0.0, H)
        gp = GeoNodeCutpart(shelf)
        gp.set_input('Length', max(length, 0.001))
        gp.set_input('Width', max(width, 0.001))
        gp.set_input('Thickness', st)
        # Each wing reaches the overhang past the wing below it.
        cut_x = max(length - (LD + ovh), 0.001)
        cut_y = max(width - (RD + ovh), 0.001)
        # Growing the shelf forward pulls its inside corner in toward
        # the arc's center, so the arc is the overhang tighter.
        acc_rad = min(rad - ovh, cut_x - const.L_CORNER_MIN_FLAT,
                      cut_y - const.L_CORNER_MIN_FLAT)
        round_it = (use_radius and bool(sp.l_radius_top)
                    and acc_rad >= const.L_CORNER_RADIUS_MIN)
        notch = shelf.modifiers.get('L Notch')
        if notch is not None:
            cpm = CabinetPartModifier(shelf)
            cpm.mod = notch
            cpm.set_input('X', cut_x)
            cpm.set_input('Y', cut_y)
            cpm.set_input('Route Depth', st + 0.001)
            cpm.set_input('Flip X', True)
            cpm.set_input('Flip Y', True)
            notch.show_viewport = not round_it
            notch.show_render = not round_it
        lrad = shelf.modifiers.get('L Radius')
        if lrad is not None:
            cpm = CabinetPartModifier(shelf)
            cpm.mod = lrad
            cpm.set_input('X', cut_x)
            cpm.set_input('Y', cut_y)
            cpm.set_input('Route Depth', st + 0.001)
            cpm.set_input('Radius', max(acc_rad, 0.0))
            cpm.set_input('Resolution', const.L_CORNER_RADIUS_SEGMENTS)
            cpm.set_input('Turn On', True)
            cpm.set_input('Flip X', True)
            cpm.set_input('Flip Y', False)
            lrad.show_viewport = round_it
            lrad.show_render = round_it
        _set_part_hidden(shelf, False)

    def _l_shelf_parts(self):
        """The unit's L shelves other than the fixed ones set at a
        height of their own: bottom first, top last."""
        shelves = [c for c in self.obj.children
                   if c.get('hb_part_role') in (PART_ROLE_FIXED_SHELF,
                                                PART_ROLE_ADJ_SHELF)
                   and not c.get(PROP_L_DIVIDER)
                   and not c.get(PROP_L_DIVIDER_PREVIEW)]
        shelves.sort(key=lambda o: o.get('hb_l_index', 0))
        return shelves

    def _l_dividers(self):
        """The fixed L shelves set at heights of their own, lowest
        first."""
        divs = [c for c in self.obj.children if c.get(PROP_L_DIVIDER)
                and not c.get(PROP_L_DIVIDER_PREVIEW)]
        divs.sort(key=lambda o: float(o.get(PROP_L_DIVIDER_Z, 0.0)))
        return divs

    def _l_segment_cfgs(self, n):
        """What each of n openings holds, bottom to top: the unit's own
        settings for an undivided corner, else one entry per opening
        (padded empty, or trimmed, if a divider came or went without
        saying where its openings went)."""
        sp = self.obj.hb_closet_starter
        if n <= 1:
            return [sp]
        segs = sp.l_segments
        while len(segs) > n:
            segs.remove(len(segs) - 1)
        while len(segs) < n:
            segs.add()
        return list(segs)

    @staticmethod
    def _l_mid_count(cfg):
        if cfg.l_interior in ('ADJ', 'LOCK'):
            return max(0, int(cfg.l_shelf_qty))
        if cfg.l_interior == 'DOUBLE':
            return 1
        return 0

    @staticmethod
    def _l_mid_z(cfg, i, n, lo, hi, st):
        """Height of the i-th of n shelves (top and bottom counted) in
        an opening whose lower shelf sits at lo and upper at hi."""
        if cfg.l_interior == 'DOUBLE':
            # The one shelf a double hang has is the one
            # between its two rods, and where it sits is what
            # divides the hanging into a long half and a short
            # one - so it is set rather than spaced. The Top
            # Opening Height is the clear opening over it, down
            # from the underside of the top shelf (reference
            # Closet_Rod_Corner_Insert: height - toh - mt), as a
            # run's double hang measures it.
            return min(max(hi - st - cfg.l_top_opening_height, lo + st),
                       hi - st)
        # Spaced as the reference's Adjustable_L_Shelves spaced them
        # in the opening over the bottom shelf: n spacings
        # plus n thicknesses up, which comes to a thickness
        # above an even split of bottom to top.
        return min(lo + st + (hi - lo) * i / (n - 1), hi - st)

    @staticmethod
    def _l_mid_locked(cfg, shelf):
        # Top and bottom are the carcass and are always fixed.
        # In between, a shelf is adjustable or locked - the
        # same board either way, held on pins or on cams, so
        # it is the same part carrying a flag.
        # Only a shelf someone could have locked by hand
        # remembers being locked. A unit set to lock all of
        # them, or the shelf between two rods, is locked by
        # what the unit is - written down it would still be
        # locked after the unit was set back to adjustable,
        # which is not what anyone asked for.
        if cfg.l_interior in ('LOCK', 'DOUBLE'):
            return True
        return bool(shelf.get(PROP_L_LOCKED, False))

    @staticmethod
    def _l_rod_tops(cfg, hi, mids):
        """Where the rods of one opening hang from: a single hang under
        the shelf over the opening, a double hang a second under the
        shelf between them."""
        if cfg.l_interior == 'ROD':
            return [hi]
        if cfg.l_interior == 'DOUBLE':
            return [hi, mids[0] if mids else hi]
        return []

    def _plan_l_shelves(self, z_bottom, z_top, st):
        """An undivided corner: (shelf, z, carcass, locked, kind) for
        each L shelf, the rod tops, and its one opening (lo, hi, cfg)."""
        sp = self.obj.hb_closet_starter
        shelves = self._reconcile_l_shelves()
        n = len(shelves)
        plan = []
        mids = []
        for i, shelf in enumerate(shelves):
            shelf[PROP_L_SEG] = 0
            if i == 0 or i == n - 1:
                plan.append((shelf, z_bottom if i == 0 else z_top, True,
                             True, 'BOTTOM' if i == 0 else 'TOP'))
                continue
            z = self._l_mid_z(sp, i, n, z_bottom, z_top, st)
            mids.append(z)
            plan.append((shelf, z, False, self._l_mid_locked(sp, shelf),
                         'MID'))
        if sp.l_interior == 'DOUBLE' and not mids:
            mids = [(z_top + z_bottom) / 2.0]
        tops = self._l_rod_tops(sp, z_top, mids)
        return plan, tops, [(z_bottom + st, z_top, sp)]

    def _plan_divided_l_shelves(self, dividers, z_bottom, z_top, st):
        """A corner the fixed L shelves divide: the top and bottom, each
        divider where it was set (held inside its neighbours), and in
        each opening between them what that opening is set to hold."""
        cfgs = self._l_segment_cfgs(len(dividers) + 1)
        # Where each divider sits, kept a shelf clear of the shelves
        # either side so no opening closes up.
        bounds = [z_bottom]
        for k, div in enumerate(dividers):
            room_above = (len(dividers) - k) * 2.0 * st
            z = float(div.get(PROP_L_DIVIDER_Z, 0.0))
            z = max(bounds[-1] + 2.0 * st, min(z, z_top - room_above))
            bounds.append(z)
        bounds.append(z_top)

        others = self._l_shelf_parts()
        while len(others) < 2:
            others.append(self._new_l_shelf(len(others)))
        bottom, top = others[0], others[-1]
        by_seg = {}
        for shelf in others[1:-1]:
            seg = int(shelf.get(PROP_L_SEG, 0))
            by_seg.setdefault(seg, []).append(shelf)
        plan = [(bottom, z_bottom, True, True, 'BOTTOM')]
        tops = []
        spans = []
        ordered = [bottom]
        for k, cfg in enumerate(cfgs):
            lo, hi = bounds[k], bounds[k + 1]
            want = self._l_mid_count(cfg)
            have = by_seg.pop(k, [])
            while len(have) > want:
                _remove_part_tree(have.pop())
            while len(have) < want:
                have.append(self._new_l_shelf(0))
            n = want + 2
            mids = []
            for i, shelf in enumerate(have, start=1):
                shelf[PROP_L_SEG] = k
                z = self._l_mid_z(cfg, i, n, lo, hi, st)
                mids.append(z)
                plan.append((shelf, z, False,
                             self._l_mid_locked(cfg, shelf), 'MID'))
                ordered.append(shelf)
            tops.extend(self._l_rod_tops(cfg, hi, mids))
            spans.append((lo + st, hi, cfg))
            # The clear height the opening's shelf count is dealt by.
            cfg['hb_clear'] = max(hi - lo - st, 0.0)
        # Shelves left over from an opening that is gone.
        for extra in by_seg.values():
            for shelf in extra:
                _remove_part_tree(shelf)
        ordered.append(top)
        plan.append((top, z_top, True, True, 'TOP'))
        for div, z in zip(dividers, bounds[1:-1]):
            plan.append((div, z, True, True, 'DIVIDER'))
            ordered.append(div)
        # Top stays the highest numbered of the shelves that are not
        # dividers, the way an undivided corner reads its stack.
        for i, shelf in enumerate(ordered):
            shelf['hb_l_index'] = i
        return plan, tops, spans

    def _reconcile_l_shelves(self):
        want = self._l_shelf_wanted()
        shelves = self._l_shelf_parts()
        while len(shelves) > want:
            bpy.data.objects.remove(shelves.pop(), do_unlink=True)
        while len(shelves) < want:
            shelves.append(self._new_l_shelf(len(shelves)))
        # Older files: shelves built before the Back Partition and the
        # rounded corner landed are missing those cuts - add them so
        # the shelves reconcile.
        for shelf in shelves:
            if shelf.modifiers.get('Back Notch') is None:
                GeoNodeCutpart(shelf).add_part_modifier(
                    'CPM_CORNERNOTCH', 'Back Notch')
            if shelf.modifiers.get('L Radius') is None:
                GeoNodeCutpart(shelf).add_part_modifier(
                    'CPM_RADIUSNOTCH', 'L Radius')
        return shelves

    def _corner_accessories(self, opening, W, D, LD, RD, l_pt, r_pt,
                            wo, interior_h, scene_props):
        """Lay out the accessories hung in a corner unit.

        A corner takes panel accessories only - a hook, a valet, a
        rack on a wing panel - since it has no square opening for
        anything that spans one. The left faces are the side wall
        wing's end panel, the right faces the back wall wing's. Each
        wing is laid out as a run lays out an opening that ends at
        that panel: the back wall wing is the opening's own frame, and
        the side wall wing is the same frame turned a quarter so its
        front faces the room. Anything else found in here is emptied,
        the way a run empties an accessory its catalog no longer
        offers."""
        from . import accessories_closets as acc
        pt = scene_props.panel_thickness
        for cage in [c for c in opening.children
                     if c.get('hb_part_role') == PART_ROLE_ACCESSORY]:
            kids = {}
            for child in cage.children:
                kids.setdefault(child.get('hb_part_role'),
                                []).append(child)
            acc_def = acc.get(cage.get(PROP_ACCESSORY_KEY, ''))
            if acc_def is None or acc_def.family != acc.FAMILY_PANEL:
                for group in kids.values():
                    for child in group:
                        _remove_part_tree(child)
                continue
            if not acc_def.is_sized and not acc_def.custom:
                self._acc_model(cage, acc_def, kids)
            z = float(cage.get(PROP_ACCESSORY_Z, 0.0))
            fixed = fixed_accessory_z(opening, acc_def, cage)
            if fixed is not None:
                z = fixed
            # A typed height stands as typed, as in the reference and in an opening.
            cage[PROP_ACCESSORY_Z] = z
            loc = cage.get(PROP_ACCESSORY_PANEL_LOC,
                           acc.PANEL_DEFAULT_LOCATION)
            if loc not in acc.PANEL_LOCATION_KEYS:
                loc = acc.PANEL_DEFAULT_LOCATION
                cage[PROP_ACCESSORY_PANEL_LOC] = loc
            if loc in (acc.PANEL_INSIDE_LEFT, acc.PANEL_OUTSIDE_LEFT):
                # Side wall wing: its end panel's inside face is the
                # frame's x = 0, its front the wing depth out from the
                # side wall, and the room it reaches into runs back to
                # the back wall.
                depth = LD
                width = max(D - l_pt - wo, 0.0)
                cage.location = (0.0, -(D - l_pt), z)
                cage.rotation_euler = (0.0, 0.0, math.radians(90))
            else:
                # Back wall wing: the opening's own frame, its end
                # panel's inside face at x = W - pt.
                depth = RD
                width = max(W - r_pt - wo, 0.0)
                cage.location = (0.0, 0.0, z)
                cage.rotation_euler = (0.0, 0.0, 0.0)
            band = accessory_band(cage, acc_def, width)
            want_w = acc_def.band_width(band)
            want_d = acc_def.band_depth(band)
            cage_d = min(want_d or depth, depth)
            geo = GeoNodeCage(cage)
            geo.set_input('Dim X', pt)
            geo.set_input('Dim Y', cage_d)
            geo.set_input('Dim Z', const.ACCESSORY_PANEL_CAGE_H)
            if acc_def.custom:
                geo.set_input('Dim Z', custom_accessory_height(cage))
            # The right faces are measured from x = 0 of the frame, so
            # the back wing passes where its panel's inside face is.
            self._layout_panel_accessory(cage, acc_def, kids,
                                         W - r_pt, depth, pt)
            if acc_def.custom:
                self._acc_custom_box(cage, kids, pt, cage_d,
                                     custom_accessory_height(cage))
            elif not self._fit_cage_to_model(cage, kids):
                self._size_placeholder(kids, pt, cage_d,
                                       const.ACCESSORY_PANEL_CAGE_H)
            self._warn_accessory_fit(cage, acc_def, want_w, want_d,
                                     width, depth, interior_h, z)

    def recalculate(self):
        cabinet_id = id(self.obj)
        if cabinet_id in _RECALCULATING:
            return
        _RECALCULATING.add(cabinet_id)
        try:
            scene_props = run_sizes(self.obj)
            sp = self.obj.hb_closet_starter
            # One-time migration: pre-prompt idprops -> product prompts
            # (updates are no-ops here; we're inside _RECALCULATING).
            for key, attr, cast in (('hb_l_left_depth', 'l_left_depth', float),
                                    ('hb_l_right_depth', 'l_right_depth', float),
                                    ('hb_l_shelf_qty', 'l_shelf_qty', int)):
                if key in self.obj:
                    setattr(sp, attr, cast(self.obj[key]))
                    del self.obj[key]
            st = scene_props.shelf_thickness
            pt = scene_props.panel_thickness
            W, D, H = sp.width, sp.depth, sp.height
            # An end panel turned off gives its thickness back to the
            # wing it stood at the end of: the shelves, that wing's toe
            # kick and the wing depth all reach out to where it was.
            # Left is the wing along the side wall, right the one along
            # the back wall - the pairing the covers already follow.
            left_off = bool(sp.turn_off_left_panel)
            right_off = bool(sp.turn_off_right_panel)
            l_pt = 0.0 if left_off else pt
            r_pt = 0.0 if right_off else pt
            LD = min(sp.l_left_depth, W - r_pt)
            RD = min(sp.l_right_depth, D - l_pt)
            bw = sp.l_back_width
            flip = sp.l_flip_partition
            use_radius = bool(sp.l_use_radius)
            rad = max(float(sp.l_corner_radius), const.L_CORNER_RADIUS_MIN)
            wo = self.obj.get('hb_l_wall_offset', const.L_WALL_OFFSET)
            # Mounting belongs to the unit, not to the class it was
            # placed from: a corner standing on the floor can be lifted
            # off it, and one on the wall set back down, by dragging
            # its bottom edge. The closet type is where that lives -
            # it is already what marks an Upper corner as wall-hung.
            floor = sp.closet_type != 'HANGING'
            kick = sp.toe_kick_height if floor else 0.0
            setback = sp.toe_kick_setback

            # How far the unit's panels stand off the floor - what the
            # baseboard notches are measured from; an upper corner hangs.
            # Worked out from the stored transform rather than read off
            # matrix_world, which still holds where the unit stood
            # before a move until the depsgraph next runs - the notches
            # would lag one move behind.
            parent = self.obj.parent
            if parent is None:
                floor_z = self.obj.matrix_basis.translation.z
            else:
                from ..face_frame import split_preview
                floor_z = (split_preview._world_matrix(parent)
                           @ self.obj.matrix_parent_inverse
                           @ self.obj.matrix_basis).translation.z
            panels = sorted([c for c in self.obj.children
                             if c.get('hb_part_role') == PART_ROLE_PANEL
                             and not c.get('hb_l_partition')],
                            key=lambda o: o.get('hb_panel_index', 0))
            if len(panels) == 2:
                # Right wing end panel: plane faces X at x = W - pt,
                # spanning the right wing depth.
                p = panels[0]
                p.location = (W - pt, 0.0, 0.0)
                gp = GeoNodeCutpart(p)
                gp.set_input('Length', H)
                gp.set_input('Width', RD)
                gp.set_input('Thickness', pt)
                # The end flags a run records on its own end panels,
                # recorded here the same way: whether the end is
                # exposed, and whether its system holes run all the
                # way through. The machining reads both. The menu is
                # stamped on every solve, like the run partitions.
                p['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
                p['hb_panel_off'] = 1 if right_off else 0
                p['hb_finished_end'] = 1 if sp.right_finished_end else 0
                p['hb_drill_through'] = (
                    1 if sp.drill_through_right else 0)
                _set_part_hidden(p, right_off)
                self._notch_for_baseboard(p, floor_z, pt)
                # Left wing end panel: plane faces Y at y = -(D - pt),
                # spanning the left wing depth (rotate the vertical
                # panel 90 about Z so its Width runs along +X).
                p = panels[1]
                p.rotation_euler.z = math.radians(90)
                p.location = (0.0, -(D - pt), 0.0)
                gp = GeoNodeCutpart(p)
                gp.set_input('Length', H)
                gp.set_input('Width', LD)
                gp.set_input('Thickness', pt)
                gp.set_input('Mirror Z', False)
                p['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
                p['hb_panel_off'] = 1 if left_off else 0
                p['hb_finished_end'] = 1 if sp.left_finished_end else 0
                p['hb_drill_through'] = 1 if sp.drill_through_left else 0
                _set_part_hidden(p, left_off)
                self._notch_for_baseboard(p, floor_z, pt)

            # Back Partition (defaults, verified against a live
            # corner build): unflipped it lies parallel to the
            # back wall - x in [0, bw], y in [-wo - pt, -wo], full
            # height; flipped it moves to the side wall - x in
            # [wo, wo + pt], y in [0, -bw].
            partition = self._reconcile_back_partition()
            # Construction only: it answers the part menu like every
            # other partition, but there is nothing to choose about it.
            partition['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
            partition['hb_finished_end'] = 0
            gp = GeoNodeCutpart(partition)
            if flip:
                partition.rotation_euler.z = 0.0
                partition.location = (wo, 0.0, 0.0)
            else:
                partition.rotation_euler.z = math.radians(90)
                partition.location = (0.0, -wo, 0.0)
            gp.set_input('Length', H)
            gp.set_input('Width', max(bw, 0.001))
            gp.set_input('Thickness', pt)
            # Thickness direction follows the wing-panel pattern:
            # rot_z 90 + Mirror Z False extends -Y (back wall);
            # rot_z 0 + Mirror Z True extends +X (side wall).
            gp.set_input('Mirror Z', bool(flip))
            self._notch_for_baseboard(partition, floor_z, pt)

            # ----- Wall cleats -----
            # A cleat against each wall for the unit to be fixed with,
            # off by default the way the prior library had it. Each one
            # sits on the bottom shelf, is held off its wall by the
            # wall offset, and stops clear of the back partition - so
            # the cleat on the partition's wall is the short one.
            cleat_z = kick + st + (sp.inset_cleat if floor else 0.0)
            show_cleat = bool(sp.l_add_cleat)
            part = self._corner_wall_part(
                'Back Cleat', 'Back Cleat', PART_ROLE_CLEAT, 0.0)
            part.location = ((wo + pt) if flip else bw, -wo, cleat_z)
            gp = GeoNodeCutpart(part)
            gp.set_input('Length', max(
                (W - 2.0 * pt - wo) if flip else (W - bw - pt), 0.001))
            gp.set_input('Width', const.CLEAT_WIDTH)
            gp.set_input('Thickness', pt)
            _set_part_hidden(part, not show_cleat)

            part = self._corner_wall_part(
                'Side Cleat', 'Side Cleat', PART_ROLE_CLEAT, -90.0)
            part.location = (wo + pt,
                             -bw if flip else -(wo + pt), cleat_z)
            gp = GeoNodeCutpart(part)
            gp.set_input('Length', max(
                (D - pt - bw) if flip else (D - wo - 2.0 * pt), 0.001))
            gp.set_input('Width', const.CLEAT_WIDTH)
            gp.set_input('Thickness', pt)
            _set_part_hidden(part, not show_cleat)

            # ----- Hang rails -----
            # A rail on each wall, dropped from the top of the unit the
            # same distance a run drops its own, or held at the one
            # height when the run is set to use it. The rail on the
            # partition's wall starts clear of it. Each rail is
            # lengthened at its outer end only - the two meet at the
            # corner, so there is nowhere for the inner ends to go.
            if sp.use_one_hang_rail_height:
                _one_hang_rail_height(self.obj, sp, H)
            rail_z = (sp.hang_rail_height_location
                      if sp.use_one_hang_rail_height
                      else H - const.HANG_RAIL_DROP)
            hide_rail = bool(sp.remove_hang_rail)
            ext_l = max(float(sp.extend_hang_rail_left), 0.0)
            ext_r = max(float(sp.extend_hang_rail_right), 0.0)
            x0 = pt if flip else bw
            part = self._corner_wall_part(
                'Back Rail', 'Hang Rail Back', PART_ROLE_HANG_RAIL, 0.0)
            part.location = (x0, 0.0, rail_z)
            gp = GeoNodeCutpart(part)
            gp.set_input('Length', max(W - pt - x0 + ext_r, 0.001))
            gp.set_input('Width', const.HANG_RAIL_WIDTH)
            gp.set_input('Thickness', const.HANG_RAIL_THICKNESS)
            _set_part_hidden(part, hide_rail)

            y0 = bw if flip else pt
            part = self._corner_wall_part(
                'Side Rail', 'Hang Rail Side', PART_ROLE_HANG_RAIL,
                -90.0)
            part.location = (0.0, -y0, rail_z)
            gp = GeoNodeCutpart(part)
            gp.set_input('Length', max(D - pt - y0 + ext_l, 0.001))
            gp.set_input('Width', const.HANG_RAIL_WIDTH)
            gp.set_input('Thickness', const.HANG_RAIL_THICKNESS)
            # The side wall stands at x = 0, so this one's thickness
            # has to come back into the room rather than through it.
            gp.set_input('Mirror Z', True)
            _set_part_hidden(part, hide_rail)

            # ----- Hang rail covers -----
            # A cover over each rail end that lands on a panel. The two
            # outer ends always do. At the corner the rails meet, and
            # the one stopped by the back partition is the one clipped
            # to it - so which of the two inner covers shows follows
            # the wall the partition stands against.
            #
            # Every cover stands off its wall the inch a run's does.
            # The two inner ones sit against the partition's room-side
            # face, which the wall offset holds clear of the wall - so
            # they measure from wo + pt, not from where the rail was
            # cut short. The hand recorded on each is the side of the
            # panel the claw is screwed to.
            cover_z = _hang_rail_cover_z(rail_z, st)
            cl = const.HANG_RAIL_COVER_LENGTH
            so = const.HANG_RAIL_COVER_STANDOFF
            covers = (
                ('Back Cover', 'Hang Rail Cover Back', 0.0, True,
                 (W - pt - cl, -so, cover_z), False,
                 hide_rail or bool(sp.turn_off_right_panel)),
                ('Back Corner Cover', 'Hang Rail Cover Back Corner',
                 0.0, False, (wo + pt, -so, cover_z), False,
                 hide_rail or not flip),
                ('Side Cover', 'Hang Rail Cover Side', -90.0, False,
                 (so, -(D - pt - cl), cover_z), True,
                 hide_rail or bool(sp.turn_off_left_panel)),
                ('Side Corner Cover', 'Hang Rail Cover Side Corner',
                 -90.0, True, (so, -(wo + pt), cover_z), True,
                 hide_rail or bool(flip)),
            )
            for key, nm, rot_z, on_left, loc, mirror, hide in covers:
                part = self._corner_wall_part(
                    key, nm, PART_ROLE_HANG_RAIL_COVER, rot_z)
                part['hb_clip_on_left'] = 1 if on_left else 0
                part.location = loc
                gp = GeoNodeCutpart(part)
                gp.set_input('Length', cl)
                gp.set_input('Width', const.HANG_RAIL_COVER_WIDTH)
                gp.set_input('Thickness', const.HANG_RAIL_COVER_DEPTH)
                if mirror:
                    gp.set_input('Mirror Z', True)
                _set_part_hidden(part, hide)

            for c in self.obj.children:
                if c.get('hb_l_kick'):
                    # corner kick pair (receiver/mate butt
                    # joint), not two full-length boards: the side-wall
                    # kick (receiver) runs the full left wing, stopping a
                    # panel thickness short of the wing panel and of the
                    # back wall; the back-wall kick (mate) starts at the
                    # receiver's face plane and butts square into it.
                    # the pair reads off this geometry (the mate's end
                    # must land against the receiver's face, never
                    # cross it).
                    gp = GeoNodeCutpart(c)
                    if c['hb_l_kick'] == 'Right Wing Kick':
                        # Mate: receiver face -> right wing end panel
                        # (width - ld - pt + tks).
                        c.location = (LD - setback, -RD + setback, 0.0)
                        gp.set_input('Length',
                                     max(W - r_pt - (LD - setback),
                                         0.001))
                    else:
                        # Receiver: full side wall span
                        # (fabs(depth) - pt*2 from -depth + pt).
                        c.location = (LD - setback, -pt, 0.0)
                        gp.set_input('Length',
                                     max(D - pt - l_pt, 0.001))
                    gp.set_input('Width', kick)
                    gp.set_input('Thickness', st)
                    _set_part_hidden(c, (not floor) or kick <= 0.0)

            # L shelves: bottom above the kick, top under the unit top,
            # the rest evenly between. Footprint W x D with the inner
            # front corner notched away to leave the two wings. Fixed L
            # shelves set at heights of their own divide the corner
            # into openings, each holding what it is set to.
            z_bottom = kick
            z_top = H - st
            dividers = self._l_dividers()
            if dividers:
                plan, rod_tops, spans = self._plan_divided_l_shelves(
                    dividers, z_bottom, z_top, st)
            else:
                plan, rod_tops, spans = self._plan_l_shelves(
                    z_bottom, z_top, st)
            # A fixed L shelf being placed stands where the cursor has
            # it, inside the opening it is over.
            for preview in [c for c in self.obj.children
                            if c.get(PROP_L_DIVIDER_PREVIEW)]:
                z = float(preview.get(PROP_L_DIVIDER_Z, z_bottom))
                z = max(z_bottom + st, min(z, z_top - st))
                plan.append((preview, z, True, True, 'DIVIDER'))
            for shelf, z, carcass, locked, kind in plan:
                shelf['hb_part_role'] = (PART_ROLE_FIXED_SHELF if locked
                                         else PART_ROLE_ADJ_SHELF)
                shelf['hb_l_carcass'] = 1 if carcass else 0
                # Colour is not set here: the marking pass at the end
                # of the solve reads the role this just wrote and paints
                # every fixed shelf in the file the same way.
                # shelves are held off both walls by the wall
                # offset (the partition and shelf formulas assume it).
                shelf.location = (wo, -wo, z)
                gp = GeoNodeCutpart(shelf)
                gp.set_input('Length', max(W - r_pt - wo, 0.001))
                gp.set_input('Width', max(D - l_pt - wo, 0.001))
                gp.set_input('Thickness', st)
                # The front corner comes away either square or
                # rounded, and which of the two a shelf takes is set
                # for the top, the bottom and the shelves between them
                # separately. Both cuts are on the shelf and both take
                # the same extents; only the chosen one is shown. Wing
                # depths are measured from the walls, so the wall
                # offset cancels out of those extents.
                if kind == 'BOTTOM':
                    round_it = use_radius and bool(sp.l_radius_bottom)
                elif kind == 'TOP':
                    round_it = use_radius and bool(sp.l_radius_top)
                else:
                    round_it = use_radius and bool(sp.l_radius_shelves)
                # The wings are measured from the walls, so the
                # corner the notch leaves stays put when a shelf grows
                # into the space an end panel gave up.
                cut_x = max(W - r_pt - LD, 0.001)
                cut_y = max(D - l_pt - RD, 0.001)
                # The arc leaves a flat on each wing's front edge, so
                # it is held that far inside the cut; when that will
                # not fit the smallest radius the corner goes square.
                shelf_rad = min(rad, cut_x - const.L_CORNER_MIN_FLAT,
                                cut_y - const.L_CORNER_MIN_FLAT)
                if shelf_rad < const.L_CORNER_RADIUS_MIN:
                    round_it = False
                notch = shelf.modifiers.get('L Notch')
                if notch is not None:
                    cpm = CabinetPartModifier(shelf)
                    cpm.mod = notch
                    cpm.set_input('X', cut_x)
                    cpm.set_input('Y', cut_y)
                    cpm.set_input('Route Depth', st + 0.001)
                    # Probed: True/True lands the cut on the front-
                    # inner corner, leaving the two wings.
                    cpm.set_input('Flip X', True)
                    cpm.set_input('Flip Y', True)
                    notch.show_viewport = not round_it
                    notch.show_render = not round_it
                lrad = shelf.modifiers.get('L Radius')
                if lrad is not None:
                    cpm = CabinetPartModifier(shelf)
                    cpm.mod = lrad
                    cpm.set_input('X', cut_x)
                    cpm.set_input('Y', cut_y)
                    cpm.set_input('Route Depth', st + 0.001)
                    cpm.set_input('Radius', max(shelf_rad, 0.0))
                    cpm.set_input('Resolution',
                                  const.L_CORNER_RADIUS_SEGMENTS)
                    cpm.set_input('Turn On', True)
                    # Same corner as the square cut. This one reads
                    # Flip Y the other way round, so it takes False
                    # where the square cut takes True (probed).
                    cpm.set_input('Flip X', True)
                    cpm.set_input('Flip Y', False)
                    lrad.show_viewport = round_it
                    lrad.show_render = round_it
                # Back Notch: clears the Back Partition at the rear
                # corner (the shelf's back-support notch: pt deep,
                # back-width less the wall offset plus the router tool
                # radius along the partition's wall; axes swap when the
                # partition flips to the side wall).
                bnotch = shelf.modifiers.get('Back Notch')
                if bnotch is not None:
                    cpm = CabinetPartModifier(shelf)
                    cpm.mod = bnotch
                    reach = max(bw - wo + const.L_NOTCH_TOOL_RADIUS, 0.001)
                    cpm.set_input('X', pt if flip else reach)
                    cpm.set_input('Y', reach if flip else pt)
                    cpm.set_input('Route Depth', st + 0.001)
                    # False/False lands the cut on the rear corner at
                    # the shelf origin (the room corner).
                    cpm.set_input('Flip X', False)
                    cpm.set_input('Flip Y', False)
                    bnotch.show_viewport = True
                    bnotch.show_render = True

            # ----- Rods -----
            # A single hang gets one rod under the top; a double hang
            # gets a second under the shelf between them. Each hangs
            # the standard drop below whatever is over it, which is
            # how the prior library measured them.
            rods = self._reconcile_l_rods(len(rod_tops))
            self._layout_l_rods(rods, W, D, LD, RD, l_pt, r_pt, rod_tops)
            self._warn_l_rod(W, D, bool(rod_tops))
            openings = self._layout_corner_cages(W, D, H, LD, RD, spans)
            for opening, (lo, hi, _cfg) in zip(openings, spans):
                self._corner_accessories(
                    opening, W, D, LD, RD, l_pt, r_pt, wo,
                    max(hi - lo, 0.001), scene_props)
            self._layout_corner_accent(sp, W, D, H, LD, RD, st,
                                       use_radius, rad)

            self.set_input('Dim X', W)
            self.set_input('Dim Y', D)
            self.set_input('Dim Z', H)
        finally:
            _RECALCULATING.discard(cabinet_id)


class CornerFillerStarter(GeoNodeCage):
    """The filler that closes an inside corner.

    Where two runs meet at a right angle there is a square of nothing
    between their ends. This fills it: a board on edge against each
    wall, the second lapping the first so the joint reads closed from
    the room, and a top laid over both.

    It is not fixed to the runs either side and does not read them.
    That is how the prior library had it, and it is the honest
    arrangement - a filler is cut on site to whatever gap is left, and
    the two widths are what gets cut.
    """
    default_closet_type = 'BASE'
    has_toe_kick = False
    floor_mounted = True
    has_countertop = True
    # A corner product: no bays, no openings, and placed on its own
    # rather than filled along a wall.
    is_corner = True
    is_filler = True

    def default_height(self, scene_props):
        # The room's base height, as the reference's filler took it.
        return const.snap_system_height_down(scene_props.base_panel_height)

    def create_starter(self, name, bay_qty=1):
        self.create(name)
        self.obj[TAG_STARTER_CAGE] = True
        self.obj['CLASS_NAME'] = self.__class__.__name__
        self.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_starter_commands'
        self.set_input('Mirror Y', True)
        sp = self.obj.hb_closet_starter
        scene_props = bpy.context.scene.hb_closets
        sp.closet_type = self.default_closet_type
        # Deep enough to close the corner two base runs of the room's
        # own depth leave between them, plus the board that faces it
        # (reference: default_base_panel_depth + 1.5").
        reach = (float(scene_props.default_base_panel_depth)
                 + const.CORNER_FILLER_WIDTH)
        sp.width = reach
        sp.depth = reach
        sp.height = self.default_height(scene_props)
        sp.include_countertop = True
        recalculate_closet_starter(self.obj)
        return self

    def _reconcile(self, role, name, want):
        """Find or make the parts of one kind under this filler."""
        found = [c for c in self.obj.children
                 if c.get('hb_part_role') == role]
        found.sort(key=lambda o: o.get('hb_filler_index', 0))
        while len(found) > want:
            _remove_part_tree(found.pop())
        while len(found) < want:
            part = CabinetPart()
            part.create(name)
            part.obj.parent = self.obj
            part.obj['hb_part_role'] = role
            part.obj['hb_filler_index'] = len(found)
            part.obj['MENU_ID'] = (
                'HOME_BUILDER_MT_closet_part_commands')
            found.append(part.obj)
        return found

    def recalculate(self):
        cabinet_id = id(self.obj)
        if cabinet_id in _RECALCULATING:
            return
        _RECALCULATING.add(cabinet_id)
        try:
            scene_props = run_sizes(self.obj)
            sp = self.obj.hb_closet_starter
            pt = scene_props.panel_thickness
            W, D, H = sp.width, sp.depth, sp.height
            lw = max(float(sp.filler_left_width), 0.0)
            rw = max(float(sp.filler_right_width), 0.0)
            boards = self._reconcile(PART_ROLE_FILLER, 'Filler', 2)
            # Against the side wall, standing on edge: its face looks
            # down the run that meets it there.
            left = boards[0]
            left.rotation_euler = (0.0, math.radians(-90), 0.0)
            left.location = (max(W - rw, 0.0), -D, 0.0)
            gl = GeoNodeCutpart(left)
            gl.set_input('Length', H)
            gl.set_input('Width', max(lw, 0.001))
            gl.set_input('Thickness', pt)
            # Against the back wall, lapping the first board's edge by
            # a panel thickness so the joint reads closed from the
            # room rather than showing end grain.
            right = boards[1]
            right.rotation_euler = (0.0, math.radians(-90),
                                    math.radians(90))
            right.location = (W, -D + lw, 0.0)
            gr = GeoNodeCutpart(right)
            gr.set_input('Length', H)
            gr.set_input('Width', max(rw + pt, 0.001))
            gr.set_input('Thickness', pt)
            gr.set_input('Mirror Z', True)
            # A top over the corner, so the two runs' tops are joined
            # rather than stopping either side of a hole. Only where
            # the runs have tops to join.
            tops = self._reconcile(PART_ROLE_COUNTERTOP, 'Countertop',
                                   1 if sp.include_countertop else 0)
            if tops:
                top = tops[0]
                top.rotation_euler = (0.0, 0.0, math.radians(-90))
                top.location = (0.0, 0.0, H)
                gt = GeoNodeCutpart(top)
                gt.set_input('Length', abs(D))
                gt.set_input('Width', W)
                gt.set_input('Thickness', sp.countertop_thickness)
            self.set_input('Dim X', W)
            self.set_input('Dim Y', D)
            self.set_input('Dim Z', H)
        finally:
            _RECALCULATING.discard(cabinet_id)


class LShelfBaseStarter(LShelfClosetStarter):
    default_closet_type = 'BASE'


class LShelfTallStarter(LShelfClosetStarter):
    default_closet_type = 'TALL'


class LShelfUpperStarter(LShelfClosetStarter):
    default_closet_type = 'UPPER'
    has_toe_kick = False
    floor_mounted = False


CLOSET_NAME_DISPATCH = {
    'Base': BaseClosetStarter,
    'Tall': TallClosetStarter,
    'Hanging': HangingClosetStarter,
    'Island': IslandClosetStarter,
    'Island Double': DoubleIslandClosetStarter,
    'L Shelf Base': LShelfBaseStarter,
    'L Shelf Tall': LShelfTallStarter,
    'L Shelf Upper': LShelfUpperStarter,
    'Corner Filler': CornerFillerStarter,
}

WRAP_CLASS_REGISTRY = {cls.__name__: cls for cls in CLOSET_NAME_DISPATCH.values()}
WRAP_CLASS_REGISTRY['ClosetStarter'] = ClosetStarter


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------
def get_starter_class(starter_name):
    """Return the ClosetStarter subclass for a library item name."""
    return CLOSET_NAME_DISPATCH.get(starter_name)


def auto_bay_qty(width):
    """Bay count for a given total width. Targets a 30" bay and never lets
    a bay exceed 30" (round up), so a run splits into the fewest bays that
    keep each opening <= 30".

    The quotient is rounded to four decimals before the ceiling so that an
    exact multiple of the target - 60" giving 2.0000000001 in floating
    point - cannot tip over into an extra bay.

    Nine is the hard ceiling: a starter carries at most nine openings.

    This is advisory only. It seeds the count while a run is being dragged
    out; once the run is placed the count is the user's and is never
    recomputed from the width again."""
    quotient = round(width / const.BAY_WIDTH_TARGET, 4)
    return max(const.MIN_BAY_QTY,
               min(const.MAX_BAY_QTY, int(math.ceil(quotient))))


def find_bay_cage(obj):
    """Walk up parents from obj to the containing bay cage, or None."""
    current = obj
    while current is not None:
        if current.get(TAG_BAY_CAGE):
            return current
        current = current.parent
    return None


# Parts that stand at the back of an opening: a door in front of them
# hides them, but their outline is the opening's own, so drawing it as a
# hidden line would only double the door's edges.
_BACK_ROLES = frozenset(('CLOSET_APPLIED_BACK', 'CLOSET_CENTER_BACK',
                         'CLOSET_CAPTURED_BACK'))


def behind_door(obj):
    """Whether a part stands inside an opening that a door covers - one
    hung on the opening, or one across its whole bay on that face. The
    shelves, rods, drawers and accessories in there are what a drawing
    shows as hidden lines. False for the door itself and what rides on
    it (pull, hamper bags), for the opening's back, and for cages."""
    if obj is None or obj.get(TAG_OPENING_CAGE) or obj.get(TAG_BAY_CAGE) \
            or obj.get(TAG_CORNER_OPENING_CAGE):
        return False
    if obj.get('hb_part_role') in _BACK_ROLES:
        return False
    current = obj
    while current is not None:
        if current.get('hb_part_role') == PART_ROLE_DOOR:
            return False
        if current.get(TAG_BAY_CAGE) or current.get(TAG_STARTER_CAGE):
            return False
        if (current.get(TAG_OPENING_CAGE)
                or current.get(TAG_CORNER_OPENING_CAGE)):
            if any(c.get('hb_part_role') == PART_ROLE_DOOR
                   for c in current.children):
                return True
            if current.get(PROP_DOOR_SPAN):
                return True
            bay = find_bay_cage(current)
            try:
                if bay is not None and bay_door_swing(
                        bay, current.get(PROP_OPENING_SIDE, 'FRONT')):
                    return True
            except Exception:
                pass
        current = current.parent
    return False


# How far a door (or lift-up) swings fully open - the reference's Door
# Rotation prompt, 120 degrees.
DOOR_OPEN_ANGLE = math.radians(120.0)
# A tilt-out hamper front pivots at its bottom edge and tilts out this
# far when fully open (angle from the prior library).
HAMPER_TILT_ANGLE = math.radians(50.0)


def apply_door_open(door, frac):
    """Position a door front for an open fraction (0 closed .. 1 fully
    open) by swinging it about its hinge edge. Reads the closed-state
    params stashed on the door at layout time (hb_door_cx/cy/cz/leaf,
    hb_door_side) + hb_hinge. Used both by the layout (persistent state
    from hb_door_open) and by the interactive open-door modal.

    Door local frame: parented to its opening/bay, base rotation
    (rx=90); its Length runs +X (hinge at the origin for a LEFT hinge,
    at origin+leaf for a RIGHT hinge). Fronts swing OUT of the room face
    (-Y front side, +Y back side)."""
    cx = door.get('hb_door_cx')
    if cx is None:
        return
    cy = door.get('hb_door_cy', 0.0)
    cz = door.get('hb_door_cz', 0.0)
    leaf = door.get('hb_door_leaf', 0.0)
    side = door.get('hb_door_side', 'FRONT')
    hinge = door.get('hb_hinge', 'LEFT')
    # A front-face door (face toward -Y) swings its free edge OUT into
    # the room: LEFT hinge -> negative Z rotation, RIGHT -> positive.
    # Back-side island doors mirror.
    swing = -1.0 if side == 'BACK' else 1.0
    if hinge in ('TOP', 'BOTTOM') and door.get(PROP_FRONT_LENGTH_UP):
        # Cut length-up, the front's origin is its TOP edge (stashed as
        # cz) and its closed frame is turned a quarter about its face.
        # A lift-up pivots about that top edge, so the origin stays put;
        # a tilt-out hamper pivots about its bottom edge, h below, and
        # the origin swings with the top. Either way the closed frame is
        # turned about the room's X by the opening angle.
        h = door.get('hb_door_h', 0.0)
        if hinge == 'TOP':
            ang = -DOOR_OPEN_ANGLE * frac * swing
            door.location = (cx, cy, cz)
        else:
            ang = HAMPER_TILT_ANGLE * frac * swing
            door.location = (cx,
                             cy - math.sin(ang) * h,
                             cz - h + math.cos(ang) * h)
        # Euler (90, 90, 0) in XYZ order is Ry @ Rx.
        closed = (Matrix.Rotation(math.radians(90.0), 3, 'Y')
                  @ Matrix.Rotation(math.radians(90.0), 3, 'X'))
        door.rotation_euler = (Matrix.Rotation(ang, 3, 'X')
                               @ closed).to_euler('XYZ')
        return
    if hinge == 'TOP':
        # Lift-up: pivot at the TOP edge (a line parallel to +X at the
        # door top), the bottom swinging out into the room (-Y) and up.
        # The closed door stands with rot_x 90 spanning its height in
        # +Z; rotating that base by -angle about world X lifts the
        # bottom while the origin (bottom edge) moves so the top edge
        # stays put.
        h = door.get('hb_door_h', 0.0)
        ang = DOOR_OPEN_ANGLE * frac * swing
        # Bottom-origin offset from the top pivot is (0, 0, -h); rotate
        # it about X by -ang and re-anchor at the fixed top point.
        door.location = (cx,
                         cy - math.sin(ang) * h,
                         cz + h - math.cos(ang) * h)
        door.rotation_euler = (math.radians(90.0) - ang, 0.0, 0.0)
        return
    if hinge == 'BOTTOM':
        # Tilt-out hamper: pivot at the BOTTOM edge (the door origin),
        # the top swinging out into the room. The origin stays put; the
        # front just rotates about world X by the tilt angle.
        ang = HAMPER_TILT_ANGLE * frac * swing
        door.location = (cx, cy, cz)
        door.rotation_euler = (math.radians(90.0) + ang, 0.0, 0.0)
        return
    if hinge == 'LEFT':
        ez = -DOOR_OPEN_ANGLE * frac * swing
        loc = (cx, cy, cz)
    else:  # RIGHT hinge: pivot at the far (origin+leaf) edge
        ez = DOOR_OPEN_ANGLE * frac * swing
        off_x = math.cos(ez) * (-leaf)
        off_y = math.sin(ez) * (-leaf)
        loc = (cx + leaf + off_x, cy + off_y, cz)
    door.location = loc
    # A door cut length-up stands in a frame turned a quarter about its
    # own face. The swing is the same turn about the room's Z either
    # way; only the base the swing is added to differs.
    ry = math.radians(90.0) if door.get(PROP_FRONT_LENGTH_UP) else 0.0
    door.rotation_euler = (math.radians(90.0), ry, ez)


def _stash_door_closed(door, cx, cy, cz, leaf, side, height=0.0):
    door['hb_door_cx'] = float(cx)
    door['hb_door_cy'] = float(cy)
    door['hb_door_cz'] = float(cz)
    door['hb_door_leaf'] = float(leaf)
    door['hb_door_side'] = side
    # Door height, needed to pivot a lift-up door about its top edge.
    door['hb_door_h'] = float(height)


def front_overlays(scene_props, opening=None):
    """How far a front reaches over what it meets on each of its four
    sides, as (left, right, top, bottom).

    A half overlay splits what the front shares with its neighbour: the
    two meet over the middle of the panel or shelf between them and the
    gap is what shows, so each side covers half the thickness less half
    the gap. A side that is not a half overlay is held back from that
    edge by its reveal instead, leaving the edge showing - what a
    finished end or an exposed top wants. Left and right work off the
    panel thickness and the horizontal gap, top and bottom off the
    shelf thickness and the vertical gap. The figures are the room's -
    every run hangs its fronts the same way, which is why they live in
    the room options rather than in a starter dialog.

    Hand in an opening to let it take over any side it has unlocked,
    the same way a face frame opening takes a side over from its
    cabinet. Worked out in plain arithmetic and written straight into
    the parts: there is nothing driven here, so a run redraws in one
    pass rather than waiting on a dependency graph.
    """
    st = scene_props.shelf_thickness
    pt = scene_props.panel_thickness
    lo = ((pt - scene_props.horizontal_gap) / 2.0
          if scene_props.half_overlay_left
          else pt - scene_props.left_reveal)
    ro = ((pt - scene_props.horizontal_gap) / 2.0
          if scene_props.half_overlay_right
          else pt - scene_props.right_reveal)
    to = ((st - scene_props.vertical_gap) / 2.0
          if scene_props.half_overlay_top
          else st - scene_props.top_reveal)
    bo = ((st - scene_props.vertical_gap) / 2.0
          if scene_props.half_overlay_bottom
          else st - scene_props.bottom_reveal)
    if opening is not None:
        op = opening.hb_closet_opening
        if op.unlock_left_overlay:
            lo = op.left_overlay
        if op.unlock_right_overlay:
            ro = op.right_overlay
        if op.unlock_top_overlay:
            to = op.top_overlay
        if op.unlock_bottom_overlay:
            bo = op.bottom_overlay
    return lo, ro, to, bo


def tray_height(tray, stack_h):
    """How tall one pull-out tray stands: the height it was given, or
    the height the stack sets when it is still sharing."""
    if not tray.get(PROP_UNLOCK_TRAY_HEIGHT, 0):
        return stack_h
    return max(float(tray.get(PROP_TRAY_HEIGHT, stack_h)),
               const.ROLLOUT_MIN_HEIGHT)


def _distribute_front_heights(avail, fronts):
    """How tall each front in a drawer bank stands.

    `fronts` is (height, pinned) per front, bottom-up. The drawers fill
    the opening, the way the prior library's Drawers Filled insert did:
    a pinned front holds the height it was given and the fronts still
    sharing divide what is left between them equally, down to
    MIN_DRAWER_FRONT. Four drawers nobody has sized are four equal
    fronts from the bottom of the opening to the top.

    With every front pinned there is nothing to share out: the fronts
    keep their heights and the bank stops where it stops, under its own
    shelf. Only when they would not fit do they scale down together.
    """
    out = [h for h, _lk in fronts]
    unlocked = [i for i, (_h, lk) in enumerate(fronts) if not lk]
    if unlocked:
        locked_sum = sum(h for h, lk in fronts if lk)
        share = (avail - locked_sum) / len(unlocked)
        share = max(share, const.MIN_DRAWER_FRONT)
        for i in unlocked:
            out[i] = share
    elif sum(out) > avail:
        total = sum(out) or 1.0
        scale = avail / total
        out = [h * scale for h in out]
    return out


def drawer_front_span(opening, qty):
    """The height a drawer bank of `qty` fronts shares out in an
    opening: the opening's height, the overlays top and bottom, less a
    gap between each front and the next. What the solve fills, worked
    out the same way so a dialog can show the heights before it runs."""
    root = find_starter_root(opening)
    if root is None or qty <= 0:
        return 0.0
    sizes = run_sizes(opening)
    _lo, _ro, to, bo = front_overlays(sizes, opening)
    return max(_cage_dim_z(opening) + to + bo
               - (qty - 1) * sizes.vertical_gap, 0.0)


# The least a segment stands at once a grab is pushing on it - the
# same inch the shelf drag keeps between a shelf and its neighbours.
MIN_SEGMENT = inch(1.0)


def opening_min_interior(root, opening, scene_props):
    """The interior height an opening cannot give up.

    Each front claims the height it is holding - the height it was
    pinned at, or the least a sharing front is squeezed to - so the
    segment carrying a bank stops a grab at the bank instead of letting
    it mash the drawers flat. Everything else in an
    opening gives way on its own - adjustable shelves and rollouts
    respace, slanted stacks step aside, fixed shelves and rods clamp -
    and claims nothing here."""
    fronts = [c for c in opening.children
              if c.get('hb_part_role') == PART_ROLE_DRAWER_FRONT
              and not c.get('hb_rollout')
              and not c.get('hb_accessory_front')]
    n = len(fronts)
    if not n:
        return 0.0
    lo, ro, to, bo = front_overlays(scene_props, opening)
    span = sum((float(f.get(PROP_FRONT_HEIGHT, 0.0))
                if f.get(PROP_UNLOCK_FRONT_HEIGHT, 0)
                else const.MIN_DRAWER_FRONT) for f in fronts)
    span += (n - 1) * scene_props.vertical_gap
    return max(span - to - bo, 0.0)


def _bay_side_needs(bay, root, scene_props, side):
    """One side's splitter shelves (sorted bottom-up) and the least
    interior each of its segments must keep, by row."""
    shelves = sorted(
        [c for c in bay.children
         if c.get('hb_part_role') == PART_ROLE_FIXED_SHELF
         and not c.get('hb_preview')
         and c.get(PROP_OPENING_SIDE, 'FRONT') == side],
        key=lambda o: float(o.get('hb_z_offset', 0.0)))
    needs = {}
    for op_obj in bay.children:
        if not op_obj.get(TAG_OPENING_CAGE):
            continue
        if op_obj.get(PROP_OPENING_SIDE, 'FRONT') != side:
            continue
        k = int(op_obj.get('hb_opening_index', 0))
        needs[k] = max(needs.get(k, 0.0),
                       opening_min_interior(root, op_obj, scene_props))
    return shelves, needs


def bay_segment_floors(bay, root, scene_props):
    """The least offset each splitter shelf in a bay may stand at,
    by shelf name.

    A shelf may not come closer to the interior bottom than the
    segments below it can give up: each keeps what its own contents
    claim, and each shelf below keeps its thickness. An empty segment
    claims nothing and closes right up. This is what stops a bottom
    drag from carrying a shelf down through a drawer bank and leaving
    the bank shut in a segment with no height to it."""
    st = scene_props.shelf_thickness
    floors = {}
    for side in ('FRONT', 'BACK'):
        shelves, needs = _bay_side_needs(bay, root, scene_props, side)
        floor = 0.0
        for k, sh in enumerate(shelves):
            floor += max(needs.get(k, 0.0), MIN_SEGMENT)
            if k:
                floor += st
            floors[sh.name] = floor
    return floors


def bay_min_interior(bay, root, scene_props):
    """The interior a bay cannot close below: every segment's own
    claim (an inch at the least) plus a thickness for each splitter
    shelf. Both sides of a double share one interior, so the tighter
    side rules."""
    st = scene_props.shelf_thickness
    out = 0.0
    for side in ('FRONT', 'BACK'):
        shelves, needs = _bay_side_needs(bay, root, scene_props, side)
        if not shelves and not needs:
            continue
        total = sum(max(needs.get(k, 0.0), MIN_SEGMENT)
                    for k in range(len(shelves) + 1))
        total += len(shelves) * st
        out = max(out, total)
    return out


def current_open_frac(part):
    """How far one front is standing open right now, 0 closed .. 1 fully
    open. A front carries its own answer only once someone has clicked it
    in Open Door mode; until then it follows the Open Door / Open Drawer
    percentage set on the opening it fills, or on the bay when the front
    spans the whole bay."""
    key = ('hb_door_open' if part.get('hb_part_role') == PART_ROLE_DOOR
           else 'hb_drawer_open')
    own = part.get(key)
    if own is not None:
        return min(max(float(own), 0.0), 1.0)
    parent = part.parent
    if parent is None:
        return 0.0
    if parent.get(TAG_OPENING_CAGE):
        _op = parent.hb_closet_opening
        pct = _op.open_door if key == 'hb_door_open' else _op.open_drawer
    elif parent.get(TAG_BAY_CAGE):
        opening = span_door_opening(part)
        pct = (opening.hb_closet_opening.open_door if opening is not None
               else parent.hb_closet_bay.open_door)
    else:
        return 0.0
    return min(max(float(pct) / 100.0, 0.0), 1.0)


def apply_drawer_open(front, frac):
    """Slide a drawer front (and its matching box) out of the carcass by
    an open fraction. Front-face drawers slide toward -Y (into the room);
    back-side ones toward +Y. Reads the closed Y stashed on each part
    (hb_slide_y0) and the travel distance on the front (hb_slide_dist)."""
    dist = front.get('hb_slide_dist')
    if dist is None:
        return
    side = front.get('hb_door_side', 'FRONT')
    delta = (dist * frac) * (1.0 if side == 'BACK' else -1.0)
    parent = front.parent
    idx = front.get('hb_drawer_index', 0)
    parts = [front]
    if parent is not None:
        for c in parent.children:
            if (c.get('hb_part_role') == PART_ROLE_DRAWER_BOX
                    and c.get('hb_drawer_index', 0) == idx):
                parts.append(c)
                break
    for part in parts:
        y0 = part.get('hb_slide_y0')
        if y0 is not None:
            part.location = (part.location.x, y0 + delta, part.location.z)


def _stash_drawer_closed(front, box, dist, side):
    front['hb_slide_y0'] = float(front.location.y)
    front['hb_slide_dist'] = float(dist)
    front['hb_door_side'] = side
    if box is not None:
        box['hb_slide_y0'] = float(box.location.y)


def set_adj_shelf_qty(op, n):
    """Write an opening's adjustable shelf count. The property stops at
    the twelve the dialogs offer and would clamp anything over it, so a
    count an older job saved higher (and figures worked from it - one
    taken off, one split across a shelf, one pasted) is written to the
    ID property directly and kept. The property has no update callback,
    so the two writes behave alike."""
    n = max(0, int(n))
    if n > const.ADJ_SHELF_QTY_MAX:
        op['adj_shelf_qty'] = n
    else:
        op.adj_shelf_qty = n


def default_adj_shelf_qty(opening):
    """Sensible starting shelf count for an opening: aim for ~one shelf
    per 12" of interior height (the prior library's default spacing),
    at least one and at most the twelve shelf slots the reference had."""
    try:
        interior_h = GeoNodeCage(opening).get_input('Dim Z')
    except Exception:
        interior_h = 0.0
    return max(1, min(const.ADJ_SHELF_QTY_MAX,
                      int(interior_h / inch(12.0))))


def default_l_shelf_qty(root, seg=None):
    """Shelves for a corner unit given shelves: one per 12" of the
    clear opening between its bottom and top, at least one - the reference's
    L shelves insert, max(1, int(Dim Z / 12")), on drop. With seg, the
    opening is that one of a divided corner."""
    if seg is not None and seg.get('hb_clear') is not None:
        return max(1, min(12, int(float(seg['hb_clear']) / inch(12.0))))
    sp = root.hb_closet_starter
    st = run_sizes(root).shelf_thickness
    kick = sp.toe_kick_height if sp.closet_type != 'HANGING' else 0.0
    clear = float(sp.height) - kick - 2.0 * st
    return max(1, min(12, int(clear / inch(12.0))))


def _copy_l_cfg(src, dst):
    """What a corner opening holds, copied between the unit's own
    settings and an opening's entry without firing their updates."""
    from .props_closets import L_INTERIOR_ITEMS
    ids = {key: num for key, _label, _desc, num in L_INTERIOR_ITEMS}
    dst['l_interior'] = ids[src.l_interior]
    dst['l_shelf_qty'] = int(src.l_shelf_qty)
    dst['l_top_opening_height'] = float(src.l_top_opening_height)


def corner_openings(root):
    """A corner unit's opening cages, bottom to top."""
    cages = [c for c in root.children if c.get(TAG_CORNER_OPENING_CAGE)]
    cages.sort(key=lambda o: int(o.get(PROP_L_SEG, 0)))
    return cages


def corner_dividers(root):
    """A corner unit's fixed L shelves set at heights of their own,
    lowest first."""
    divs = [c for c in root.children if c.get(PROP_L_DIVIDER)
            and not c.get(PROP_L_DIVIDER_PREVIEW)]
    divs.sort(key=lambda o: float(o.get(PROP_L_DIVIDER_Z, 0.0)))
    return divs


def corner_rod_cfg(root, rod):
    """The settings that hang this corner rod: the unit's own for an
    undivided corner, else the entry of the opening the rod is in. Rods
    are numbered bottom opening first, and a double hang's two together.
    None if no opening accounts for the rod."""
    n = len(corner_dividers(root)) + 1
    index = int(rod.get('hb_l_index', 0))
    for cfg in _wrap_starter(root)._l_segment_cfgs(n):
        held = {'ROD': 1, 'DOUBLE': 2}.get(cfg.l_interior, 0)
        if index < held:
            return cfg
        index -= held
    return None


def add_l_divider_preview(root):
    """The fixed L shelf that follows the cursor while one is placed in
    a corner unit."""
    shelf = _wrap_starter(root)._new_l_shelf(len(root.children))
    shelf[PROP_L_DIVIDER] = 1
    shelf[PROP_L_DIVIDER_PREVIEW] = 1
    shelf['hb_preview'] = 1
    shelf['hb_l_carcass'] = 1
    return shelf


def _set_l_cfg(dst, interior, qty=0, toh=None):
    from .props_closets import L_INTERIOR_ITEMS
    ids = {key: num for key, _label, _desc, num in L_INTERIOR_ITEMS}
    if interior in ('ADJ', 'LOCK') and qty <= 0:
        interior = 'NONE'
    dst['l_interior'] = ids[interior]
    dst['l_shelf_qty'] = int(qty)
    if toh is not None:
        dst['l_top_opening_height'] = float(toh)


def corner_opening_cfg(root, opening=None):
    """What one opening of a corner holds: the unit's own settings for
    an undivided corner, else that opening's entry."""
    sp = root.hb_closet_starter
    seg = int(opening.get(PROP_L_SEG, 0)) if opening is not None else 0
    if not corner_dividers(root) or seg >= len(sp.l_segments):
        return sp
    return sp.l_segments[seg]


def _corner_accessories_in(cage):
    return [c for c in cage.children
            if c.get('hb_part_role') == PART_ROLE_ACCESSORY]


def add_l_divider(root, opening, z):
    """Set a fixed L shelf across a corner unit, its underside z above
    the unit's bottom, in the given opening. The shelf divides that
    opening in two, and what stood in it is shared out by height:
    shelves and accessories above the cut go to the new opening over
    it, the rest stay. Returns the shelf."""
    starter = _wrap_starter(root)
    sp = root.hb_closet_starter
    cages = corner_openings(root)
    k = int(opening.get(PROP_L_SEG, 0)) if opening is not None else 0
    k = min(max(k, 0), max(len(cages) - 1, 0))
    st = run_sizes(root).shelf_thickness
    divided = bool(corner_dividers(root))
    cfg = (sp.l_segments[k] if divided and k < len(sp.l_segments) else sp)
    mode = cfg.l_interior
    toh = float(cfg.l_top_opening_height)
    mids = sorted([c for c in root.children
                   if c.get('hb_l_index') is not None
                   and not c.get('hb_l_carcass')
                   and not c.get(PROP_L_DIVIDER)
                   and not c.get('hb_preview')
                   and int(c.get(PROP_L_SEG, 0)) == k
                   and c.get('hb_part_role') in (PART_ROLE_FIXED_SHELF,
                                                 PART_ROLE_ADJ_SHELF)],
                  key=lambda o: o.location.z)
    above = [m for m in mids if m.location.z > z]
    # Split the way a fixed shelf splits a run's opening: shelves under
    # the cut stay in the opening below and the ones over it go up with
    # the new opening, keeping their locks. A rod hangs from the top of
    # its opening, so it goes up; a double hang cut above its middle
    # shelf leaves a rod in each, and cut below it goes up whole.
    if mode in ('ADJ', 'LOCK'):
        lower = (mode, len(mids) - len(above), None)
        upper = (mode, len(above), None)
    elif mode == 'ROD':
        lower, upper = ('NONE', 0, None), ('ROD', 0, None)
    elif mode == 'DOUBLE':
        if mids and not above:
            lower, upper = ('ROD', 0, None), ('ROD', 0, None)
        else:
            lower, upper = ('NONE', 0, None), ('DOUBLE', 0, toh)
    else:
        lower, upper = ('NONE', 0, None), ('NONE', 0, None)
    if not divided:
        sp.l_segments.clear()
        _copy_l_cfg(sp, sp.l_segments.add())
        sp.l_segments.add()
    else:
        sp.l_segments.add()
        sp.l_segments.move(len(sp.l_segments) - 1, k + 1)
    _set_l_cfg(sp.l_segments[k], *lower)
    _set_l_cfg(sp.l_segments[k + 1], *upper)
    # What sat in the openings above moves up one.
    for c in list(root.children):
        if c.get(PROP_L_SEG) is not None and int(c[PROP_L_SEG]) > k:
            c[PROP_L_SEG] = int(c[PROP_L_SEG]) + 1
    for m in above:
        m[PROP_L_SEG] = k + 1
    new_cage = starter._new_corner_opening_cage()
    new_cage[PROP_L_SEG] = k + 1
    # Accessories hung above the new shelf, by their height in the unit.
    moving = []
    if k < len(cages):
        cage = cages[k]
        for a in _corner_accessories_in(cage):
            at = float(cage.location.z) + float(a.get(PROP_ACCESSORY_Z, 0.0))
            if at >= z + st:
                moving.append((a, at))
    shelf = starter._new_l_shelf(0)
    shelf[PROP_L_DIVIDER] = 1
    shelf[PROP_L_DIVIDER_Z] = float(z)
    shelf['hb_l_carcass'] = 1
    recalculate_closet_starter(root)
    if moving:
        for a, at in moving:
            a.parent = new_cage
            a[PROP_ACCESSORY_Z] = max(at - float(new_cage.location.z), 0.0)
        recalculate_closet_starter(root)
    return shelf


def remove_l_divider(shelf):
    """Take a fixed L shelf out of a corner unit: the openings either
    side merge and keep what the lower one held; accessories hung in
    the upper one stay where they are in the merged one."""
    root = find_starter_root(shelf)
    if root is None:
        return
    divs = corner_dividers(root)
    if shelf not in divs:
        return
    j = divs.index(shelf)
    sp = root.hb_closet_starter
    cages = corner_openings(root)
    if j + 1 < len(cages):
        below, above = cages[j], cages[j + 1]
        lift = float(above.location.z) - float(below.location.z)
        for a in _corner_accessories_in(above):
            a.parent = below
            a[PROP_ACCESSORY_Z] = float(a.get(PROP_ACCESSORY_Z, 0.0)) + lift
        bpy.data.objects.remove(above, do_unlink=True)
    for c in list(root.children):
        seg = c.get(PROP_L_SEG)
        if seg is None or c.get('hb_l_carcass'):
            continue
        seg = int(seg)
        if seg == j + 1 and not c.get(TAG_CORNER_OPENING_CAGE):
            # The upper opening's shelves go with what it held.
            _remove_part_tree(c)
        elif seg > j + 1:
            c[PROP_L_SEG] = seg - 1
    if j + 1 < len(sp.l_segments):
        sp.l_segments.remove(j + 1)
    _remove_part_tree(shelf)
    if not corner_dividers(root):
        if len(sp.l_segments):
            _copy_l_cfg(sp.l_segments[0], sp)
        sp.l_segments.clear()
    recalculate_closet_starter(root)


def l_interior_bottom(root):
    """Top of a corner unit's bottom shelf, above the unit's bottom:
    where its system holes are counted from, as a bay's are from its
    interior bottom."""
    sp = root.hb_closet_starter
    kick = sp.toe_kick_height if sp.closet_type != 'HANGING' else 0.0
    return kick + run_sizes(root).shelf_thickness


def snap_l_divider_z(root, z, lo=None, hi=None):
    """The system hole nearest z for a fixed L shelf's underside
    (measured above the unit's bottom), kept inside lo..hi by stepping
    whole holes inward, so the shelf always lands on a hole."""
    from . import const_closets as const
    base = l_interior_bottom(root)
    z = base + const.snap_system_hole(z - base)
    pitch = const.SYSTEM_PITCH
    if lo is not None:
        while z < lo - 1e-6:
            z += pitch
    if hi is not None:
        while z > hi + 1e-6 and z - pitch >= base:
            z -= pitch
    return z


def l_divider_bounds(shelf):
    """How low and high a fixed L shelf can go: a shelf clear of the
    shelves either side of it."""
    root = find_starter_root(shelf)
    st = run_sizes(root).shelf_thickness
    divs = corner_dividers(root)
    j = divs.index(shelf) if shelf in divs else -1
    sp = root.hb_closet_starter
    kick = sp.toe_kick_height if sp.closet_type != 'HANGING' else 0.0
    lo = (float(divs[j - 1].get(PROP_L_DIVIDER_Z, 0.0)) if j > 0
          else kick) + 2.0 * st
    hi = (float(divs[j + 1].get(PROP_L_DIVIDER_Z, 0.0))
          if 0 <= j < len(divs) - 1 else float(sp.height) - st) - 2.0 * st
    return lo, hi


def set_l_divider_z(shelf, z, snap=False):
    """Move a fixed L shelf in a corner unit, held between the shelves
    either side of it. snap puts it on the nearest system hole that
    fits there."""
    root = find_starter_root(shelf)
    if root is None:
        return
    lo, hi = l_divider_bounds(shelf)
    z = max(lo, min(z, hi))
    if snap:
        z = snap_l_divider_z(root, z, lo, hi)
    shelf[PROP_L_DIVIDER_Z] = float(z)
    recalculate_closet_starter(root)


def split_above_drawer_bank(opening):
    """A drawer bank that does not fill its opening stops under a shelf.
    Make that a shelf that divides the opening, the way a fixed shelf
    dropped there would, so the space over the drawers is an opening of
    its own to pick and fill. The bank then reaches the top of the
    opening under it, where its cap steps aside for the shelf. Run
    again after the bank is resized, it moves the shelf it put in.

    An opening that is one column of a divided segment is left capped:
    a shelf dividing it would run across the columns beside it too."""
    bay = opening.parent
    if bay is None or not bay.get(TAG_BAY_CAGE):
        return False
    side = opening.get(PROP_OPENING_SIDE, 'FRONT')
    row = int(opening.get('hb_opening_index', 0))
    for other in bay.children:
        if (other is not opening and other.get(TAG_OPENING_CAGE)
                and other.get(PROP_OPENING_SIDE, 'FRONT') == side
                and int(other.get('hb_opening_index', 0)) == row):
            return False
    cap = next((c for c in opening.children if c.get(PROP_DRAWER_CAP)),
               None)
    if cap is None:
        return False
    st = run_sizes(opening).shelf_thickness
    want = float(cap.location.z)
    # Fronts sized past the opening are squeezed to fit it, so the cap
    # stands where the squeezed stack stops. The stack grows one for
    # one with its fronts: the shelf goes where the sizes asked for.
    fronts = [c for c in opening.children
              if c.get('hb_part_role') == PART_ROLE_DRAWER_FRONT]
    asked = sum(float(f.get(PROP_FRONT_HEIGHT, 0.0)) for f in fronts
                if f.get(PROP_UNLOCK_FRONT_HEIGHT))
    if fronts and all(f.get(PROP_UNLOCK_FRONT_HEIGHT) for f in fronts):
        span = drawer_front_span(opening, len(fronts))
        if asked > span:
            want += asked - span
    seg_bottom = float(opening.get('hb_seg_bottom', 0.0))
    try:
        height = float(GeoNodeCage(opening).get_input('Dim Z'))
    except Exception:
        return False
    top = seg_bottom + height
    above = [s for s in bay.children
             if s.get(PROP_DRAWER_SPLIT)
             and s.get(PROP_OPENING_SIDE, 'FRONT') == side
             and abs(float(s.get('hb_z_offset', 0.0)) - top) < inch(0.01)]
    if above:
        if abs(float(above[0]['hb_z_offset']) - (seg_bottom + want)) < 1e-6:
            return False
        above[0]['hb_z_offset'] = float(seg_bottom + want)
    elif want + st < height - inch(0.01):
        shelf = add_fixed_shelf(opening, want)
        shelf[PROP_SHELF_LOCKED] = 1
        shelf[PROP_DRAWER_SPLIT] = 1
    else:
        return False
    recalculate_closet_starter(opening)
    return True


def default_drawer_qty(opening):
    """Starting drawer count for an opening the bank fills: one drawer
    per 6" of opening height, at least one and at most eight (reference
    Drawers Filled: min(int(Dim Z / 6"), 8))."""
    try:
        interior_h = GeoNodeCage(opening).get_input('Dim Z')
    except Exception:
        interior_h = 0.0
    return max(1, min(8, int(interior_h / inch(6.0))))


def _end_keys(starter):
    """The battens / fillers a run carries at its ends: one each end,
    and an island a second at each end on its back face."""
    if isinstance(starter, IslandClosetStarter):
        return ('LEFT', 'RIGHT', 'LEFT_BACK', 'RIGHT_BACK')
    return ('LEFT', 'RIGHT')


def default_slant_qty(opening):
    """Starting slanted shoe shelf count for an opening: one. The reference's
    slanted shelf drop started at one and took more off the arrow keys
    (pro_closet_OT_drop_slanted_shelves, shelf_qty = 1); its one-per-12"
    seed belonged to the other inserts' drop, which this never ran."""
    return 1


def find_accessory_cage(obj):
    """The accessory an object belongs to, or None.

    An accessory is a cage carrying a model, its own parts, and - when
    the model is not installed - a red block. The cage is what the
    accessory IS as far as the rest of the library is concerned, but
    what a person clicks on is whichever of those children they can
    see. So a click anywhere under it reads as the accessory itself.
    """
    current = obj
    while current is not None:
        if current.get('hb_part_role') == PART_ROLE_ACCESSORY:
            return current
        current = current.parent
    return None


def find_opening_cage(obj):
    """Resolve the opening cage for any object in a closet hierarchy:
    the object's own opening if it's under one, else the (single)
    opening of its bay."""
    current = obj
    while current is not None:
        if current.get(TAG_OPENING_CAGE):
            return current
        current = current.parent
    bay = find_bay_cage(obj)
    if bay is None:
        return None
    for child in bay.children:
        if child.get(TAG_OPENING_CAGE):
            return child
    return None


def find_starter_root(obj):
    """Walk up parents from obj to the closet starter root, or None."""
    current = obj
    while current is not None:
        if current.get(TAG_STARTER_CAGE):
            return current
        current = current.parent
    return None


class _RunSizes:
    """The room's settings seen through one run's own.

    A run that has taken a part thickness over answers with its own
    figure; everything else falls straight through to the room. Built
    once at the top of a pass and handed down in place of the room, so
    every figure a pass reads is already the run's and nothing has to
    be kept in step. Read only - nothing writes back through it."""

    __slots__ = ('_room', '_own')

    def __init__(self, room, own):
        object.__setattr__(self, '_room', room)
        object.__setattr__(self, '_own', own)

    def __getattr__(self, name):
        own = object.__getattribute__(self, '_own')
        if name in own:
            return own[name]
        return getattr(object.__getattribute__(self, '_room'), name)


def run_sizes(obj, room=None):
    """The room's settings as the run holding `obj` sees them.

    Hands back the room itself when there is no run or the run has
    taken nothing over, which is the usual case, so reading a size
    through here costs nothing until someone sets an override."""
    room = room if room is not None else bpy.context.scene.hb_closets
    if obj is None:
        return room
    root = obj if obj.get(TAG_STARTER_CAGE) else find_starter_root(obj)
    if root is None:
        return room
    sp = root.hb_closet_starter
    own = {}
    for attr in const.RUN_THICKNESSES:
        if getattr(sp, 'unlock_' + attr, False):
            own[attr] = float(getattr(sp, attr))
    if not own:
        return room
    return _RunSizes(room, own)


def _wrap_starter(obj):
    """Wrap a starter root Object as its ClosetStarter subclass."""
    cls = WRAP_CLASS_REGISTRY.get(obj.get('CLASS_NAME', ''), ClosetStarter)
    instance = cls.__new__(cls)
    GeoNodeCage.__init__(instance, obj)
    return instance


# Opening settings used to live as loose custom properties on the
# opening cage, one key per setting. They live on a typed settings group
# now. A file saved before that change still carries the loose keys, so
# the first recalc after it opens moves them across and drops them. The
# move is one-way and self-clearing: once an opening has been carried
# over, the check below costs a handful of dictionary lookups and does
# nothing.
_OPENING_CARRIED_KEYS = (
    (PROP_ADJ_SHELF_QTY, 'adj_shelf_qty', int),
    (PROP_DRAWER_QTY, 'drawer_qty', int),
    (PROP_DRAWER_FRONT_HEIGHT, 'drawer_front_height', float),
    (PROP_DRAWER_BOX_OVERRIDE, 'drawer_box_override', str),
    (PROP_ROLLOUT_QTY, 'rollout_qty', int),
    (PROP_ROLLOUT_HEIGHT, 'rollout_height', float),
    (PROP_SLANT_QTY, 'slant_qty', int),
    (PROP_SLANT_SPACING, 'slant_spacing', float),
    (PROP_SLANT_ANGLE, 'slant_angle', float),
    (PROP_SLANT_COLOR, 'slant_color', str),
    (PROP_CUBBY_COLS, 'cubby_cols', int),
    (PROP_CUBBY_ROWS, 'cubby_rows', int),
    (PROP_CUBBY_SETBACK, 'cubby_setback', float),
    (PROP_DOOR_SWING, 'door_swing', str),
    (PROP_IS_HAMPER, 'is_hamper', bool),
)


def carry_over_bay_fronts(root):
    """Move a pre-typed-group bay-wide front onto the bay's settings
    group. One way and self-clearing, the same as the openings.

    The bay's fields relay the run out when they are written, and this
    runs from inside the recalc entry point, so the writes are made
    behind the reentrance guard - the solve that is already on its way
    picks them up."""
    stale = [bay for bay in root.children
             if bay.get(TAG_BAY_CAGE)
             and (PROP_BAY_DOOR_SWING in bay or PROP_BAY_IS_HAMPER in bay)]
    if not stale:
        return
    root_id = id(root)
    _RECALCULATING.add(root_id)
    try:
        for bay in stale:
            bp = bay.hb_closet_bay
            if PROP_BAY_DOOR_SWING in bay:
                try:
                    bp.door_swing = str(bay[PROP_BAY_DOOR_SWING])
                except (TypeError, ValueError):
                    pass  # unreadable leftover: the default stands
                del bay[PROP_BAY_DOOR_SWING]
            if PROP_BAY_IS_HAMPER in bay:
                try:
                    bp.is_hamper = bool(bay[PROP_BAY_IS_HAMPER])
                except (TypeError, ValueError):
                    pass
                del bay[PROP_BAY_IS_HAMPER]
    finally:
        _RECALCULATING.discard(root_id)


def carry_over_hampers(root):
    """Move a bay or an opening that was set to a tilt-out hamper with a
    flag of its own onto the front setting itself. One way and
    self-clearing, the same as the bay fronts above.

    A tilt-out hamper is one of the fronts a run can be given now rather
    than a flag hung beside them, so anything drawn before that reads
    its flag once and puts it back as the front it stood for."""
    stale = []
    for bay in root.children:
        if not bay.get(TAG_BAY_CAGE):
            continue
        if bay.hb_closet_bay.is_hamper:
            stale.append(bay.hb_closet_bay)
        for opening in bay.children:
            if (opening.get(TAG_OPENING_CAGE)
                    and opening.hb_closet_opening.is_hamper):
                stale.append(opening.hb_closet_opening)
    if not stale:
        return
    root_id = id(root)
    _RECALCULATING.add(root_id)
    try:
        for props in stale:
            # A flag with no front under it never stood for anything, so
            # it is dropped rather than made to hang one.
            if props.door_swing:
                props.door_swing = 'TILT_OUT'
            props.is_hamper = False
    finally:
        _RECALCULATING.discard(root_id)


def carry_over_front_locks(root):
    """Rename a drawer front's pinned-height flag on a run saved before
    the padlocks were made to read one way across the library.

    Nothing about the flag changed but its name - a set flag has always
    meant the user handed that front a height of its own. These are
    plain object idprops with no update callback behind them, so the
    writes cost no solve and the one already on its way reads them."""
    for obj in root.children_recursive:
        if OLD_PROP_FRONT_LOCKED not in obj:
            continue
        try:
            obj[PROP_UNLOCK_FRONT_HEIGHT] = (
                1 if obj[OLD_PROP_FRONT_LOCKED] else 0)
        except (TypeError, ValueError):
            pass  # unreadable leftover: the front goes back on the stack
        del obj[OLD_PROP_FRONT_LOCKED]


def carry_over_opening_settings(root):
    """Move any pre-typed-group opening settings onto the settings group.

    Values that fall outside a property's range are clamped by Blender on
    assignment rather than rejected, so a stale file cannot stop a
    starter from drawing."""
    openings = [o for bay in root.children if bay.get(TAG_BAY_CAGE)
                for o in bay.children if o.get(TAG_OPENING_CAGE)]
    for opening in openings:
        for key, name, cast in _OPENING_CARRIED_KEYS:
            if key not in opening:
                continue
            try:
                setattr(opening.hb_closet_opening, name, cast(opening[key]))
            except (TypeError, ValueError):
                pass  # unreadable leftover: the default stands
            del opening[key]


# Bay sizes used to be flagged the other way round, and the run carried
# a pair of locks of its own that held every bay at the run size. A file
# saved under those names keeps them as leftover keys; they are read
# once onto the unlock flags and then deleted.
_OLD_BAY_LOCK_KEYS = (
    ('width_locked', 'unlock_width'),
    ('height_locked', 'unlock_height'),
    ('depth_locked', 'unlock_depth'),
)
_OLD_RUN_LOCK_KEYS = (
    ('height_locked', 'unlock_height'),
    ('depth_locked', 'unlock_depth'),
)


def carry_over_lock_flags(root):
    """Bring a run saved under the old lock names forward.

    A bay flag carries straight across - it always meant what the unlock
    flag means, that the bay owns its own value. The run-wide locks are
    gone: a locked run held every bay at the run size whatever the bay
    itself said, so bays under one come forward following the run. Those
    run locks were on unless someone turned them off, so a key that was
    never written reads as on.

    A settings group holds its values under the property names, and a
    value written under a name the library has since dropped stays there
    as a leftover key. Reading and clearing go through the group itself
    for that reason - the key is not on the object, it is inside the
    group the object carries.
    """
    sp_data = root.hb_closet_starter
    sp_keys = set(sp_data.keys())
    stale_run = [old for old, _new in _OLD_RUN_LOCK_KEYS if old in sp_keys]
    stale_bay = []
    for bay in root.children:
        if not bay.get(TAG_BAY_CAGE):
            continue
        data = bay.hb_closet_bay
        keys = set(data.keys())
        if any(old in keys for old, _new in _OLD_BAY_LOCK_KEYS):
            stale_bay.append((data, keys))
    if not stale_run and not stale_bay:
        return
    run_held = {}
    for old, new in _OLD_RUN_LOCK_KEYS:
        try:
            run_held[new] = bool(sp_data.get(old, 1))
        except Exception:
            run_held[new] = True
    root_id = id(root)
    _RECALCULATING.add(root_id)
    try:
        for data, keys in stale_bay:
            for old, new in _OLD_BAY_LOCK_KEYS:
                if old not in keys:
                    continue
                try:
                    own = bool(data[old]) and not run_held.get(new, False)
                    setattr(data, new, own)
                except (TypeError, ValueError):
                    pass  # unreadable leftover: the default stands
                try:
                    del data[old]
                except (TypeError, KeyError):
                    pass
    finally:
        _RECALCULATING.discard(root_id)
    for old in stale_run:
        try:
            del sp_data[old]
        except (TypeError, KeyError):
            pass


def _left_neighbour_bay(root, bay):
    """The bay standing next to this one on its left, if any."""
    bays = sorted([c for c in root.children if c.get(TAG_BAY_CAGE)],
                  key=lambda o: o.location.x)
    i = bays.index(bay) if bay in bays else -1
    return bays[i - 1] if i > 0 else None


def hide_removed_parts(root):
    """Keep every part deleted by hand out of the build, with the rail
    covers that go with it: a rail's covers, and the cover at either end
    of a rail that clipped onto a panel taken out (a cover is the claw's,
    and without the rail or the panel there is no claw)."""
    removed = [o for o in root.children_recursive
               if o.get(PROP_PART_REMOVED)]
    for obj in removed:
        _set_part_hidden(obj, True)
    for obj in removed:
        role = obj.get('hb_part_role')
        if role == PART_ROLE_HANG_RAIL:
            host = obj.parent
            if host is None:
                continue
            key = str(obj.get('hb_l_wall_part') or '')
            word = key.split(' ')[0] if key else ''
            # A bay's left cover is the claw it shares with the bay to
            # its left, unless that bay covers its own right end (a
            # doubled junction, or rails at different heights). While
            # that bay's rail is still up, the cover stays.
            keep_left = False
            if host.get(TAG_BAY_CAGE):
                left = _left_neighbour_bay(root, host)
                if left is not None:
                    l_rail = next((c for c in left.children
                                   if c.get('hb_part_role')
                                   == PART_ROLE_HANG_RAIL), None)
                    l_right = next((c for c in left.children
                                    if c.get('hb_part_role')
                                    == PART_ROLE_HANG_RAIL_COVER
                                    and c.get('hb_cover_side')
                                    == 'RIGHT'), None)
                    keep_left = (l_rail is not None
                                 and not l_rail.hide_viewport
                                 and not l_rail.get(PROP_PART_REMOVED)
                                 and (l_right is None
                                      or l_right.hide_viewport))
            for c in host.children:
                if c.get('hb_part_role') != PART_ROLE_HANG_RAIL_COVER:
                    continue
                # A corner unit's rails each carry their own covers,
                # told apart by the wall they run along.
                if host is root and word and not str(
                        c.get('hb_l_wall_part') or '').startswith(word):
                    continue
                if (keep_left and c.get('hb_cover_side') == 'LEFT'
                        and not c.get(PROP_PART_REMOVED)):
                    continue
                _set_part_hidden(c, True)
        elif (role == PART_ROLE_PANEL and obj.parent is root
                and not any(c.get(TAG_BAY_CAGE) for c in root.children)):
            # A corner unit's panel: the cover at the rail end on it.
            # Its end panels carry the outer covers (the back wall's
            # at the right wing end, the side wall's at the left), the
            # partition both inner ones.
            if obj.get('hb_l_partition'):
                names = ('Back Corner Cover', 'Side Corner Cover')
            else:
                ends = sorted([c for c in root.children
                               if c.get('hb_part_role') == PART_ROLE_PANEL
                               and not c.get('hb_l_partition')],
                              key=lambda o: o.get('hb_panel_index', 0))
                names = ()
                if ends and obj is ends[0]:
                    names = ('Back Cover',)
                elif len(ends) > 1 and obj is ends[1]:
                    names = ('Side Cover',)
            for c in root.children:
                if (c.get('hb_part_role') == PART_ROLE_HANG_RAIL_COVER
                        and c.get('hb_l_wall_part') in names):
                    _set_part_hidden(c, True)
        elif role == PART_ROLE_PANEL and obj.parent is root:
            try:
                t = float(GeoNodeCutpart(obj).get_input('Thickness') or 0.0)
            except Exception:
                t = 0.0
            px = obj.location.x
            for bay in root.children:
                if not bay.get(TAG_BAY_CAGE):
                    continue
                try:
                    bw = float(GeoNodeCage(bay).get_input('Dim X') or 0.0)
                except Exception:
                    continue
                bx = bay.location.x
                sides = []
                if abs(bx - (px + t)) < 1e-3:
                    sides.append('LEFT')
                if abs(bx + bw - px) < 1e-3:
                    sides.append('RIGHT')
                for c in bay.children:
                    if (c.get('hb_part_role') == PART_ROLE_HANG_RAIL_COVER
                            and c.get('hb_cover_side') in sides):
                        _set_part_hidden(c, True)


def recalculate_closet_starter(obj):
    """Public recalc entry point for prop update callbacks and operators.
    Accepts the root or any descendant; no-ops while that starter is
    already mid-recalc, and defers to the end of the block while a
    suspend_recalc() batch is running."""
    root = find_starter_root(obj)
    if root is None:
        return
    if _RECALC_SUSPEND_DEPTH > 0:
        _PENDING_RECALC_NAMES.add(root.name)
        return
    if id(root) in _RECALCULATING:
        return
    _sync_countertop_thickness(root)
    carry_over_lock_flags(root)
    carry_over_opening_settings(root)
    carry_over_bay_fronts(root)
    carry_over_hampers(root)
    carry_over_front_locks(root)
    clear_hamper_shelves(root)
    _wrap_starter(root).recalculate()
    hide_removed_parts(root)
    finish_new_parts()
    mark_parts(root)
    stamp_part_menus(root)
    stamp_panel_limits(root)
    stamp_bay_width_limits(root)


# Largest partition the stock allows. Depth: a wall-hung panel has only
# the cleat and the wall to carry it, a floor panel stands on the toe
# kick, and an island panel is limited by the width of the board.
# Height: the board length, which depends on the colour.
PANEL_MAX_DEPTH_WALL = inch(18.0)
PANEL_MAX_DEPTH_FLOOR = inch(30.0)
PANEL_MAX_DEPTH_ISLAND = inch(48.0)
PANEL_MAX_HEIGHT_LONG = inch(120.0)
PANEL_MAX_HEIGHT = inch(96.0)
# Colours stocked in 10' boards; every other colour comes 8' long.
LONG_STOCK_MATERIALS = frozenset((
    'White', 'Phantom Ecru', 'Phantom Pearl', 'Phantom Charcoal',
    'Veranda Teak'))


def panel_limit_warning(height, depth, floor, island, material):
    """Why a partition this size can't be cut or hung, or ''."""
    msgs = []
    if island:
        max_d = PANEL_MAX_DEPTH_ISLAND
    elif floor:
        max_d = PANEL_MAX_DEPTH_FLOOR
    else:
        max_d = PANEL_MAX_DEPTH_WALL
    if depth > max_d + 0.0005:
        where = ("An island" if island else
                 "A floor mounted" if floor else "A wall hung")
        msgs.append("%s partition is at most %s deep; this one is %s"
                    % (where, _in_str(max_d), _in_str(depth)))
    max_h = (PANEL_MAX_HEIGHT_LONG if material in LONG_STOCK_MATERIALS
             else PANEL_MAX_HEIGHT)
    if height > max_h + 0.0005:
        msgs.append("%s partitions are at most %s tall; this one is %s"
                    % (material or "These", _in_str(max_h), _in_str(height)))
    return "; ".join(msgs)


def stamp_panel_limits(root):
    """Warn on every partition past the stock limits. A panel standing
    on the floor counts as floor mounted even when a hanging bay shares
    it - the floor carries it either way."""
    wrapped = _wrap_starter(root)
    island = isinstance(wrapped, IslandClosetStarter)
    material = getattr(bpy.context.scene.hb_closets, 'closet_material', '')
    for obj in root.children_recursive:
        if obj.get('hb_part_role') != PART_ROLE_PANEL:
            continue
        if obj.get('hb_panel_off'):
            _stamp_warning(obj, '')
            continue
        try:
            part = GeoNodeCutpart(obj)
            height = float(part.get_input('Length'))
            depth = float(part.get_input('Width'))
        except Exception:
            continue
        # Panels stand in the starter's space with the floor at z = 0;
        # a hanging bay's panels start at the hang line above it.
        floor = obj.location.z < 0.001 if obj.parent is root else (
            obj.matrix_world.translation.z
            - root.matrix_world.translation.z < 0.001)
        _stamp_warning(obj, panel_limit_warning(
            height, depth, floor, island, material))


def bay_width_warning(width):
    """Why this bay is too wide, or '' when it is not. Shelves and
    rods span the bay, and past 30" they sag."""
    if width > const.BAY_MAX_WIDTH + 0.0005:
        return "Bay Width exceeds 30 Inches; this one is %s" % _in_str(width)
    return ""


def corner_width_warning(width, depth, width_span=None, depth_span=None):
    """Why a corner unit is too wide, or ''. Its L shelves run out
    along both walls, and each wing's shelf is held to the same 30"
    clear span a bay is - measured between the panels that carry it,
    not across the unit's overall size."""
    msgs = []
    for label, size, span in (("Width", width, width_span),
                              ("Depth", depth, depth_span)):
        if span is None:
            span = size
        if span > const.BAY_MAX_WIDTH + 0.0005:
            msgs.append("Corner %s shelf span exceeds 30 Inches; "
                        "this one is %s (%s overall)"
                        % (label, _in_str(span), _in_str(size)))
    return "; ".join(msgs)


def corner_shelf_spans(root):
    """Clear shelf span along each wing of a corner unit: its overall
    size less the end panel at the wing's end (none when that panel is
    turned off) and the panel thickness at the corner it bears on."""
    sp = root.hb_closet_starter
    pt = run_sizes(root).panel_thickness
    r_pt = 0.0 if sp.turn_off_right_panel else pt
    l_pt = 0.0 if sp.turn_off_left_panel else pt
    return sp.width - r_pt - pt, sp.depth - l_pt - pt


def stamp_bay_width_limits(root):
    """Warn on every bay of the run wider than the span limit, and on a
    corner unit with a wing shelf spanning past it."""
    if isinstance(_wrap_starter(root), LShelfClosetStarter):
        sp = root.hb_closet_starter
        w_span, d_span = corner_shelf_spans(root)
        _stamp_warning(root, corner_width_warning(
            sp.width, sp.depth, w_span, d_span))
        return
    for bay in root.children:
        if not bay.get(TAG_BAY_CAGE):
            continue
        try:
            width = float(GeoNodeCage(bay).get_input('Dim X'))
        except Exception:
            continue
        _stamp_warning(bay, bay_width_warning(width))


# The shelves that hold a unit square rather than resting on clips.
# Same three the machining calls lock shelves.
LOCK_SHELF_ROLES = (PART_ROLE_BOTTOM_SHELF, PART_ROLE_TOP_SHELF,
                    PART_ROLE_FIXED_SHELF)

# Only these roles are painted. Anything else that has been given a
# colour of its own - the red block standing in for a model that is
# not installed, say - is left alone.
_MARKABLE_ROLES = LOCK_SHELF_ROLES + (PART_ROLE_PANEL,)


def part_marker_color(obj):
    """The colour a part is marked with, or None where it takes the
    plain one.

    A shelf that is fixed rather than on clips is marked the way the
    prior library marked its lock shelves. A panel that finishes an end
    takes the finished colour, so the two things worth knowing about a
    run at a glance - what is holding it square and where it is
    finished - both read off the viewport rather than out of a prompt.
    """
    role = obj.get('hb_part_role')
    if role in LOCK_SHELF_ROLES:
        return lock_shelf_color(obj)
    if role == PART_ROLE_PANEL and obj.get('hb_finished_end'):
        return finished_part_color(obj)
    if role == PART_ROLE_PANEL and obj.get('hb_drill_through'):
        return drill_through_color(obj)
    return None


def lock_shelf_color(obj=None):
    """The room's lock-shelf marking colour (reference Lock Shelf Color), or
    the library default where there are no closet settings."""
    return _room_color(obj, 'lock_shelf_color', const.LOCK_SHELF_COLOR)


def finished_part_color(obj=None):
    """The room's marking colour for finished ends."""
    return _room_color(obj, 'finished_part_color',
                       const.FINISHED_PART_COLOR)


def drill_through_color(obj=None):
    """The room's marking colour for panels drilled through."""
    return _room_color(obj, 'drill_through_color',
                       const.DRILL_THROUGH_COLOR)


def _room_color(obj, attr, default):
    """A marking colour from the room's closet settings. Read from
    the scene the part stands in - each room is a scene with settings
    of its own - and from the current scene for anything not yet in
    one (a placement preview)."""
    scene = None
    if obj is not None:
        try:
            users = obj.users_scene
            scene = users[0] if users else None
        except Exception:
            scene = None
    try:
        scene = scene or bpy.context.scene
        return tuple(getattr(scene.hb_closets, attr))
    except Exception:
        return default


def mark_parts(root):
    """Paint a run's parts after it has been solved, so a shelf that
    has just been fixed or an end that has just been finished says so
    without waiting for anything else to happen."""
    # One room, one colour: read it off the run's scene once rather
    # than per part.
    fixed = lock_shelf_color(root)
    finished = finished_part_color(root)
    drilled = drill_through_color(root)
    for obj in root.children_recursive:
        role = obj.get('hb_part_role')
        if role not in _MARKABLE_ROLES:
            continue
        if role in LOCK_SHELF_ROLES:
            obj.color = fixed
        elif role == PART_ROLE_PANEL and obj.get('hb_finished_end'):
            obj.color = finished
        elif role == PART_ROLE_PANEL and obj.get('hb_drill_through'):
            obj.color = drilled
        else:
            obj.color = const.PLAIN_PART_COLOR


# The library-built parts whose options live in one of the closet
# dialogs rather than in a dialog of their own. Each of these answers
# the part menu, which reads the role and offers the dialog the
# options live in - the bay's for carcass parts, the starter's for
# run-level parts, the opening's for interior hardware. Parts stamped
# with a menu at creation (rods, misc parts, fronts, accessory cages,
# hangers) are left with the one they have.
_MENU_STAMP_ROLES = frozenset((
    PART_ROLE_BOTTOM_SHELF, PART_ROLE_TOP_SHELF, PART_ROLE_TOE_KICK,
    PART_ROLE_CLEAT, PART_ROLE_APPLIED_BACK, PART_ROLE_CENTER_BACK,
    PART_ROLE_COUNTERTOP, PART_ROLE_BACKSPLASH, PART_ROLE_ACCENT_SHELF,
    PART_ROLE_BATTEN, PART_ROLE_FILLER, PART_ROLE_HANG_RAIL,
    PART_ROLE_HANG_RAIL_COVER, PART_ROLE_BRIDGE_SHELF,
    PART_ROLE_SHOE_FENCE, PART_ROLE_DRAWER_BOX,
    PART_ROLE_DRAWER_STRETCHER,
))


def stamp_part_menus(root):
    """Give every library-built part a right-click menu. Runs on every
    solve, so a closet built before its parts had menus gains them the
    next time it recalculates. Only fills the gap: a part already
    carrying a menu keeps it."""
    for obj in root.children_recursive:
        if 'MENU_ID' in obj:
            continue
        if obj.get('hb_part_role') in _MENU_STAMP_ROLES:
            obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'


def _recalculate_now(obj):
    """Solve a run this instant, even inside a suspend_recalc() block.

    Nearly everything is happy to have its recalc held to the end of
    the block. Splitting an opening is not: the segment above a new
    shelf does not exist until the run has been solved, so anything
    that needs to be put in it has to solve first and read after.
    """
    global _RECALC_SUSPEND_DEPTH
    held, _RECALC_SUSPEND_DEPTH = _RECALC_SUSPEND_DEPTH, 0
    try:
        recalculate_closet_starter(obj)
    finally:
        _RECALC_SUSPEND_DEPTH = held


def _in_str(value):
    """A metre figure in the inches the accessory is sold in, rounded
    the way a tape reads it."""
    return '%g"' % round(value / 0.0254, 2)


def _clashes_with(lo, hi, spans):
    """What the band from lo to hi runs into, or '' if it is clear."""
    for s_lo, s_hi, what in spans:
        if lo < s_hi - 1e-6 and hi > s_lo + 1e-6:
            return what
    return ''


def _part_span(obj, st):
    """The band of an opening a part takes up, or None for the ones
    that block nothing vertically - panels, backs, cleats and the
    like, which run the whole height anyway."""
    role = obj.get('hb_part_role')
    z = obj.location.z
    if role in (PART_ROLE_FIXED_SHELF, PART_ROLE_ADJ_SHELF,
                PART_ROLE_CUBBY_SHELF, PART_ROLE_SLANTED_SHELF):
        return (z, z + st, "a shelf")
    if role == PART_ROLE_ROD:
        return (z - const.ROD_RADIUS, z + const.ROD_RADIUS, "the rod")
    if role == PART_ROLE_DRAWER_FRONT and not obj.get(
            'hb_accessory_front'):
        # The height it is standing at, not the height it is owed - a
        # squeezed bank claims the room it is actually taking up.
        h = float(obj.get(PROP_FRONT_HEIGHT_SOLVED,
                          obj.get(PROP_FRONT_HEIGHT, 0.0)))
        z = front_bottom_z(obj)
        return (z, z + h, "a drawer") if h > 0.0 else None
    return None


def accessory_stack_height(cage, acc_def):
    """How much of an opening's height one accessory takes up.

    Nearly always what the catalog says it needs. A cleat is the
    exception: how tall it stands is chosen rather than bought, so it
    is read off the cleat itself."""
    from . import accessories_closets as acc
    if acc_def.family == acc.FAMILY_CLEAT:
        return cleat_hook_height(cage)
    if acc_def.is_sized:
        b_h = basket_values(cage, acc_def)[1]
        room = acc_def.space_above + acc_def.space_below
        return b_h + room
    return acc_def.reserved_height


def accessory_span(cage, acc_def):
    """The band an accessory claims: the room it wants below its
    mounting line, the line itself, and the room it wants above. This
    is what the manufacturer says has to be left for it to work, which
    is more than the thing physically fills."""
    z = float(cage.get(PROP_ACCESSORY_Z, 0.0))
    return (z, z + accessory_stack_height(cage, acc_def))


def opening_spans(children, st, skip=None):
    """Everything in an opening that an accessory has to keep clear
    of, as (bottom, top, what it is)."""
    from . import accessories_closets as acc
    out = []
    for child in children:
        if child is skip:
            continue
        if child.get('hb_part_role') == PART_ROLE_ACCESSORY:
            acc_def = acc.get(child.get(PROP_ACCESSORY_KEY, ''))
            if acc_def is None or accessory_stack_height(
                    child, acc_def) <= 0.0:
                continue
            top, bottom = accessory_span(child, acc_def)
            out.append((top, bottom, acc_def.label))
            continue
        span = _part_span(child, st)
        if span is not None:
            out.append(span)
    return out


def _opening_at_height(bay, world_z, tol):
    """The opening in a bay whose floor is at a given height."""
    best, gap = None, tol
    for child in (bay.children if bay is not None else ()):
        if not child.get(TAG_OPENING_CAGE):
            continue
        d = abs(child.matrix_world.translation.z - world_z)
        if d < gap:
            best, gap = child, d
    return best


# Run sizes are left alone while a closet is being dragged, so a cancel
# has only the bay's own figures to put back.
_HOLD_RUN_SIZES = set()


def hold_run_sizes(root, hold):
    if hold:
        _HOLD_RUN_SIZES.add(root.name)
    else:
        _HOLD_RUN_SIZES.discard(root.name)


def shared_bay_size(root, attr):
    """The 'height' or 'depth' every bay of a run has been given as its
    own, or None when any bay still follows the run or they differ.

    Heights count only where the whole run stands on the floor: hung bays
    are measured down from the run height, which is their hang line."""
    bays = [b.hb_closet_bay for b in _run_bays(root)]
    if not bays or not all(getattr(b, 'unlock_' + attr) for b in bays):
        return None
    if attr == 'height' and (
            root.hb_closet_starter.closet_type == 'HANGING'
            or not all(b.floor_mounted for b in bays)):
        return None
    sizes = [float(getattr(b, attr)) for b in bays]
    if max(sizes) - min(sizes) > 1e-5:
        return None
    return sizes[0]


def _write_size(props, attr, value):
    setattr(props, attr, value)
    if attr == 'height':
        props['height_preset'] = const.panel_height_preset_index(
            const.nearest_panel_height_key(value))


def take_shared_bay_sizes(root):
    """When every bay was given the same size, that is the run's size:
    its labels, outline and fields read it. Call inside a solve."""
    if root.name in _HOLD_RUN_SIZES:
        return
    sp = root.hb_closet_starter
    for attr in ('height', 'depth'):
        size = shared_bay_size(root, attr)
        if size is not None and abs(size - getattr(sp, attr)) > 1e-5:
            _write_size(sp, attr, size)


def carry_run_size(root, attr):
    """A size set on the run reaches bays that were all given one size of
    their own. Bays that differ from each other keep what they have."""
    size = float(getattr(root.hb_closet_starter, attr))
    shared = shared_bay_size(root, attr)
    if shared is None or abs(shared - size) <= 1e-5:
        return
    rid = id(root)
    held = rid in _RECALCULATING
    _RECALCULATING.add(rid)
    try:
        for bay in _run_bays(root):
            _write_size(bay.hb_closet_bay, attr, size)
    finally:
        if not held:
            _RECALCULATING.discard(rid)


def _run_bays(root):
    """The bays of a run, in no particular order."""
    return [b for b in root.children if b.get(TAG_BAY_CAGE)]


def _fit_width(root, bay, cage, acc_def, band):
    """Give the opening the width the accessory is bought at.

    A run with one bay grows or shrinks as a whole, so the width it is
    given is the accessory plus a panel at each end. A run with more
    than one takes the width out of that bay alone, unlocking it from
    the equal share, and the rest of the run makes up the difference -
    as the prior library did. Set rather than grown: an accessory
    rattling around in an opening too wide for it is as wrong as one
    that will not fit."""
    want = accessory_wanted_width(cage, acc_def)
    if acc_def.min_width > 0.0 and not acc_def.is_sized \
            and not acc_def.bands:
        # Made for any opening from its minimum up, so only one that is
        # too narrow has to change.
        have = _cage_dim_x(cage.parent)
        if have + 0.0005 >= acc_def.min_width:
            return 0.0
        want = acc_def.min_width
    if want <= 0.0:
        return 0.0
    pt = bpy.context.scene.hb_closets.panel_thickness
    if len(_run_bays(root)) <= 1:
        root.hb_closet_starter.width = want + 2.0 * pt
    else:
        bay.hb_closet_bay.unlock_width = True
        bay.hb_closet_bay.width = want
    return want


def _fit_depth(root, bay, opening, cage, acc_def, band):
    """Give the opening the depth the accessory needs.

    Grown only, never taken back in: depth is shared with everything
    else in the bay, and a pull-out in an opening deeper than it needs
    is perfectly happy - it just sits at the front. A double island
    splits its bay depth between two faces, so the bay grows by twice
    what one face is short."""
    want = (basket_values(cage, acc_def)[2] if acc_def.is_sized
            else acc_def.band_depth(band))
    have = _cage_dim_y(opening)
    if want <= 0.0 or have + 0.0005 >= want:
        return 0.0
    share = 2.0 if _wrap_starter(root).is_double else 1.0
    bp = bay.hb_closet_bay
    new_d = bp.depth + (want - have) * share
    if len(_run_bays(root)) <= 1:
        root.hb_closet_starter.depth = new_d
    else:
        bp.unlock_depth = True
        bp.depth = new_d
    return want


def _fit_height(root, bay, opening, cage, acc_def):
    """Give the opening the height the accessory needs.

    Height is the awkward one, because an opening does not own its
    height: it is the gap between the shelves either side of it. The
    room is taken off the top of the run rather than out of the
    neighbour - every splitting shelf at or above this opening goes up
    by the same amount - so no other opening loses the height it was
    given and only the run gets taller. Grown only; a short accessory
    is not a reason to cut a closet down."""
    need = accessory_stack_height(cage, acc_def)
    have = _cage_dim_z(opening)
    if need <= 0.0 or have <= 0.0:
        return 0.0
    # Both ways an accessory runs out of height: too tall for the
    # opening at all, and too tall for the opening from where it sits.
    z = float(cage.get(PROP_ACCESSORY_Z, 0.0))
    delta = max(0.0, z) + need - have
    if delta <= 0.0005:
        return 0.0
    seg_top = float(opening.get('hb_seg_bottom', 0.0)) + have
    side = opening.get(PROP_OPENING_SIDE, 'FRONT')
    for shelf in bay.children:
        if shelf.get('hb_part_role') != PART_ROLE_FIXED_SHELF:
            continue
        if shelf.get(PROP_OPENING_SIDE, 'FRONT') != side:
            continue
        if shelf.get('hb_preview'):
            continue
        at = float(shelf.get('hb_z_offset', 0.0))
        if at >= seg_top - 1e-6:
            shelf['hb_z_offset'] = at + delta
    bp = bay.hb_closet_bay
    # Grown up to the next step of the 32mm system, so the panels stay
    # on it and the accessory still has its room.
    if len(_run_bays(root)) <= 1:
        sp = root.hb_closet_starter
        old = sp.height
        sp.height = const.snap_system_height_up(old + delta)
        grown = sp.height - old
    else:
        bp.unlock_height = True
        old = bp.height
        bp.height = const.snap_system_height_up(old + delta)
        grown = bp.height - old
    return have + grown


def fit_opening_to_accessory(cage):
    """Move the closet to the accessory instead of the other way.

    These are bought at set sizes rather than cut to fit, so an
    accessory in an opening that is not one of those sizes is a
    warning. This answers the warning: leave the accessory alone and
    give the opening what it asked for - the width it is bought at,
    the depth it needs to sit in, and the height it needs once its
    clearances are counted. This is what the prior library's Update
    Opening Width did, on all three axes rather than the one.

    Returns what the opening measures afterwards on each axis, with
    0.0 for an axis that was already right and was left alone."""
    from . import accessories_closets as acc
    opening = cage.parent
    acc_def = acc.get(cage.get(PROP_ACCESSORY_KEY, ''))
    got = {'width': 0.0, 'depth': 0.0, 'height': 0.0}
    if opening is None or acc_def is None:
        return got
    # A corner unit's opening is not a bay's: its wings are sized in
    # its own dialog, so there is nothing here to fit.
    if not opening.get(TAG_OPENING_CAGE):
        return got
    root = find_starter_root(opening)
    bay = opening.parent
    if root is None or bay is None:
        return got
    band = accessory_band(cage, acc_def)
    # One solve at the end rather than one per axis: each of these
    # writes a property that would otherwise set the whole run going
    # again, and the three are read off the opening as it stands now.
    with suspend_recalc():
        got['width'] = _fit_width(root, bay, cage, acc_def, band)
        got['depth'] = _fit_depth(root, bay, opening, cage, acc_def,
                                  band)
        got['height'] = _fit_height(root, bay, opening, cage, acc_def)
    recalculate_closet_starter(root)
    return got


def insert_cap_height(cage):
    """How high over its opening floor the shelf capping an ironing
    board drawer's compartment sits (its underside).

    The compartment height is the person's where one was given, the
    prior library's figure otherwise, over the plate the board bolts
    to. The shelf rests on pins, so its underside has to be a system
    hole; it snaps up rather than down so the compartment never comes
    out shorter than asked and the board still fits. (The plate is
    19.05mm and the holes run 12.95 + n*32mm up from the interior
    bottom, so the plain sum lands between two of them.)"""
    open_h = float(cage.get(PROP_ACCESSORY_OPEN_H, 0.0) or 0.0)
    if open_h <= 0.0:
        open_h = const.IRONING_BOARD_OPENING_HEIGHT
    want = open_h + const.IRONING_BOARD_PLATFORM_THICKNESS
    cap_z = const.snap_system_hole(want)
    if cap_z + 1e-9 < want:
        cap_z += const.SYSTEM_PITCH
    return cap_z


# Least room over an insert's shelf worth splitting off as an opening.
_INSERT_MIN_ABOVE = inch(1.0)


def _cap_insert(cage, opening, root, st):
    """Put the shelf over an ironing board drawer in as a fixed shelf,
    dividing the opening, so what goes in above it - doors, shelves -
    lands in an opening of its own instead of over the drawer. Left
    alone when the opening already tops out at the cap or there is no
    room above it for an opening."""
    cap_z = insert_cap_height(cage)
    interior_h = _cage_dim_z(opening)
    if interior_h - cap_z < st - 1e-4:
        return
    if interior_h - cap_z - st < _INSERT_MIN_ABOVE:
        return
    add_fixed_shelf(opening, cap_z)[PROP_CFG_SHELF] = 1
    if root is not None:
        _recalculate_now(root)
    bpy.context.view_layer.update()


def room_countertop_thickness(scene_props):
    """How thick the room's tops are: the room's Countertop Thickness
    (1 1/8" by default, the laminate slab), typed for the room as the reference's
    was; a top in the closet material is a shelf, as thick as one."""
    if scene_props.use_closet_material_for_countertops:
        return scene_props.shelf_thickness
    return float(getattr(scene_props, 'countertop_thickness',
                         const.COUNTERTOP_THICKNESS)
                 or const.COUNTERTOP_THICKNESS)


def _sync_countertop_thickness(root):
    """Hold a starter's tops at the room's thickness. Before it was
    fixed it could be typed per starter, so a drawing can carry one
    that is no longer a size the top comes in. Written past the update
    callback: this runs inside the recalc that will use it."""
    sp = root.hb_closet_starter
    want = room_countertop_thickness(bpy.context.scene.hb_closets)
    if abs(sp.countertop_thickness - want) > 1e-6:
        sp['countertop_thickness'] = want


def custom_accessory_name(cage):
    return str(cage.get(PROP_CUSTOM_NAME, '') or '') or "Accessory"


def custom_accessory_height(cage):
    h = float(cage.get(PROP_CUSTOM_HEIGHT, 0.0) or 0.0)
    return h if h > 0.0 else CUSTOM_ACCESSORY_HEIGHT


def seat_insert_on_shelf(cage, z):
    """Give an accessory that stands on something a floor to stand on.

    The ironing board drawer is built on a plate that bolts down, so
    it wants a shelf under it rather than air. Put in at the bottom of
    an opening it has one already. Put in higher up it does not, so a
    fixed shelf goes in at that height and the drawer sits on it.

    A shelf across an opening is bay structure here rather than
    something in the opening, so putting one in divides the opening in
    two. The drawer belongs in the upper half, standing on the new
    shelf - which is the height it was asked for. If a shelf is
    already there it is used rather than a second one added."""
    opening = cage.parent
    if opening is None:
        return cage
    scene_props = bpy.context.scene.hb_closets
    st = scene_props.shelf_thickness
    root = find_starter_root(opening)
    if z <= const.ACCESSORY_BOTTOM_SNAP_TOL:
        # The floor of the opening is its shelf.
        cage[PROP_ACCESSORY_Z] = 0.0
        _cap_insert(cage, opening, root, st)
        return cage
    bay = opening.parent
    bpy.context.view_layer.update()
    want_floor = opening.matrix_world.translation.z + z + st
    above = _opening_at_height(bay, want_floor, st)
    if above is None:
        add_fixed_shelf(opening, z)[PROP_CFG_SHELF] = 1
        # The opening above a new shelf is made by the recalc that
        # adopts the shelf as a splitter, so that recalc has to have
        # run before there is anywhere to put the accessory. Held-back
        # recalcs would leave it homeless: call this one straight.
        if root is not None:
            _recalculate_now(root)
        bpy.context.view_layer.update()
        above = _opening_at_height(bay, want_floor, st)
    if above is None:
        # Nothing came of it. Leave the accessory at the height it was
        # asked for rather than dropping it to the floor of an opening
        # that has no shelf in it.
        return cage
    if above is not opening:
        cage.parent = above
        cage.matrix_parent_inverse.identity()
    cage[PROP_ACCESSORY_Z] = 0.0
    if root is not None:
        _recalculate_now(root)
    bpy.context.view_layer.update()
    _cap_insert(cage, above, root, st)
    return cage


def basket_values(cage, acc_def, width=0.0):
    """How big a wire basket has been made: across, up and back.

    Each is picked from the sizes it is made in rather than typed, and
    one that has not been picked is the nearest made size to the
    opening it went into - so a basket dropped in a 24" opening
    arrives 24" wide rather than at whatever the list starts with."""
    def _pick(sizes, asked, fallback):
        # Matched by measure rather than by being the same number:
        # a size written down in one place and worked out in another
        # will not compare equal, and a basket that quietly resized
        # itself every pass would be worse than useless.
        for size in sizes:
            if abs(size - asked) < 1e-6:
                return size
        return fallback
    w = _pick(acc_def.widths, float(cage.get(PROP_BASKET_W, 0.0) or 0.0),
              acc_def.nearest(acc_def.widths,
                              width or acc_def.widths[0]))
    h = _pick(acc_def.heights,
              float(cage.get(PROP_BASKET_H, 0.0) or 0.0),
              acc_def.heights[0])
    d = _pick(acc_def.depths,
              float(cage.get(PROP_BASKET_D, 0.0) or 0.0),
              acc_def.depths[0])
    return w, h, d


def accessory_wanted_width(cage, acc_def):
    """The width an accessory is made at, whichever way it says so."""
    if acc_def.is_sized:
        return basket_values(cage, acc_def)[0]
    return acc_def.band_width(accessory_band(cage, acc_def))


def cleat_hook_values(cage, width):
    """What a cleat is: how long, where across the opening, how tall,
    how many hooks and how far in from each end they start.

    Every one of them can be left unsaid, and one that has not been
    said is worked out from the opening rather than written down - so
    a cleat nobody has touched is as long as the opening it is in and
    re-cuts when that changes, while one that has been given a length
    keeps it."""
    length = float(cage.get(PROP_CLEAT_LENGTH, 0.0) or 0.0)
    if length <= 0.0 or length > width:
        length = width
    x = float(cage.get(PROP_CLEAT_X, -1.0))
    if x < 0.0:
        x = (width - length) / 2.0
    x = max(0.0, min(x, max(width - length, 0.0)))
    height = float(cage.get(PROP_CLEAT_HEIGHT, 0.0) or 0.0)
    if height <= 0.0:
        height = const.CLEAT_HOOK_HEIGHT
    qty = max(0, int(cage.get(PROP_HOOK_QTY, const.CLEAT_HOOK_QTY)))
    inset = float(cage.get(PROP_HOOK_INSET, -1.0))
    if inset < 0.0:
        inset = const.CLEAT_HOOK_END_INSET
    # The prior library let the inset run past the middle, which turns
    # the row inside out and stacks the hooks backwards. It cannot say
    # anything useful, so it stops at the middle.
    inset = max(0.0, min(inset, length / 2.0))
    return length, x, height, qty, inset


def cleat_hook_height(cage):
    """How tall a cleat stands, without needing its opening."""
    height = float(cage.get(PROP_CLEAT_HEIGHT, 0.0) or 0.0)
    return height if height > 0.0 else const.CLEAT_HOOK_HEIGHT


def fixed_accessory_z(opening, acc_def, cage=None):
    """The height over its opening floor an accessory is held at no
    matter where it is put, or None for one that sits where it is put.

    A panel ironing board hangs at its model's height off the room
    floor (reference ironingboard_from_floor) - so in a raised opening it can
    read below the opening's own floor. A storage box is not held: the reference
    put it on the opening floor only while it was being dropped
    (accessory_drop_height), and a height typed for it afterwards
    stands."""
    key = getattr(acc_def, 'key', '')
    if key == 'IRONING_BOARD':
        model = str(cage.get(PROP_ACCESSORY_MODEL, '')) if cage else ''
        off_floor = (const.IRONING_BOARD_POPUP_FROM_FLOOR
                     if 'Pop' in model else const.IRONING_BOARD_FROM_FLOOR)
        floor_z = 0.0
        if opening is not None:
            try:
                from ..face_frame import split_preview
                floor_z = split_preview._world_matrix(opening).translation.z
            except Exception:
                floor_z = opening.matrix_world.translation.z
        return off_floor - floor_z
    return None


def accessory_drop_height(opening, acc_def, raw_z, skip=None,
                          dodge=True):
    """Where an accessory actually lands when it is dropped at a
    given height in an opening.

    The rules the prior library dropped them by, in the order it
    applied them. Heights land on a one inch grid. An accessory that
    hangs down to the floor sits on it when dropped within an inch of
    it; every other one is taken to belong on the floor from the room
    it wants below it plus five inches up, which is why a drawer let
    go low in an opening drops rather than floats. Then it is held
    back from the top so the room it wants above it still fits, and
    last it is put clear of whatever else is in the opening - unless
    dodge is off, for a panel accessory on an OUTSIDE face, where
    the opening's contents are on the other side of the panel and
    are not in its way."""
    from . import accessories_closets as acc
    fixed = fixed_accessory_z(opening, acc_def, skip)
    if fixed is not None:
        return fixed
    if getattr(acc_def, 'key', '') == 'STORAGE_BOX':
        # Dropped onto the opening floor wherever it is let go (reference
        # is_storage_box); raised by typing a
        # height afterwards.
        return 0.0
    grid = const.ACCESSORY_DROP_GRID
    z = round(raw_z / grid) * grid if grid > 0.0 else raw_z
    if acc_def.family == acc.FAMILY_CLEAT:
        # A cleat is dropped by two snaps rather than by clearances:
        # low in the opening it is taken to belong on the floor, and
        # near the top to belong flush with it. Both are the prior
        # library's, and both are how a cleat is actually used - down
        # for boots, up for coats.
        interior_h = _cage_dim_z(opening)
        height = (cleat_hook_height(skip) if skip is not None
                  else const.CLEAT_HOOK_HEIGHT)
        # Read off where the cursor actually is rather than off the
        # gridded figure: a cleat let go just under the reach would
        # otherwise round up out of it and stay hanging there.
        if raw_z < const.CLEAT_HOOK_FLOOR_REACH:
            return 0.0
        if raw_z > interior_h - const.CLEAT_HOOK_TOP_REACH:
            return max(0.0, interior_h - height)
        return max(0.0, min(z, max(interior_h - height, 0.0)))
    if acc_def.floor_snap:
        if z <= const.ACCESSORY_FLOOR_SNAP:
            z = 0.0
    elif z - const.ACCESSORY_FLOOR_REACH < acc_def.space_below:
        z = 0.0
    need = acc_def.reserved_height
    if getattr(acc_def, 'custom', False) and skip is not None:
        # A custom one is as tall as it was said to stand; the drop
        # holds it under the top (the solve no longer does).
        need = custom_accessory_height(skip)
    interior_h = _cage_dim_z(opening)
    if need > 0.0 and z + need > interior_h:
        z = interior_h - need
    z = max(0.0, z)
    if not dodge:
        return z
    return clear_height_for(opening, acc_def, z, skip)


def stack_on_accessory(opening, acc_def, raw_z, skip=None):
    """Where an accessory dropped over one already in the opening
    lands: flush on top of it with the cursor in its upper half, flush
    under it in its lower half (reference
    snap_to_accessory). Returns (height, the accessory stacked against)
    or None when the cursor is over no other accessory, or this one is
    held at a height of its own. Flush under is taken by this one's own
    height, so the two meet; one that would not fit that way round goes
    the other way."""
    from . import accessories_closets as acc
    if acc_def is None or opening is None:
        return None
    if acc_def.family == acc.FAMILY_PANEL:
        return None
    if fixed_accessory_z(opening, acc_def, skip) is not None:
        return None
    if getattr(acc_def, 'key', '') == 'STORAGE_BOX':
        # Drops to the opening floor (accessory_drop_height).
        return None
    own_h = (accessory_stack_height(skip, acc_def) if skip is not None
             else acc_def.reserved_height)
    if getattr(acc_def, 'custom', False) and skip is not None:
        own_h = custom_accessory_height(skip)
    interior_h = _cage_dim_z(opening)
    for other in opening.children:
        if other is skip or other.get('hb_part_role') != \
                PART_ROLE_ACCESSORY or other.get('hb_preview'):
            continue
        o_def = acc.get(other.get(PROP_ACCESSORY_KEY, ''))
        if o_def is None or o_def.family == acc.FAMILY_PANEL:
            continue
        lo, hi = accessory_span(other, o_def)
        if not (lo - 1e-6 <= raw_z <= hi + 1e-6) or hi - lo <= 1e-6:
            continue
        above = hi
        below = lo - own_h
        fits_above = above + own_h <= interior_h + 0.0005
        fits_below = below >= -1e-6
        if not fits_above and not fits_below:
            # Neither way round: the usual drop rules decide.
            return None
        if raw_z > (lo + hi) / 2.0:
            z = above if fits_above else below
        else:
            z = below if fits_below else above
        return max(0.0, z), other
    return None


def clear_height_for(opening, acc_def, wanted, skip=None):
    """The nearest height at or above the one asked for where this
    accessory's clearance runs into nothing.

    Used when one is added, which is the moment the person has not
    said anything precise yet. A height typed in afterwards is left
    alone and warned about instead - being moved after saying exactly
    where you want something is worse than being told it is tight."""
    need = acc_def.reserved_height
    if need <= 0.0:
        return wanted
    interior_h = _cage_dim_z(opening)
    props = bpy.context.scene.hb_closets
    spans = opening_spans(list(opening.children),
                          props.shelf_thickness, skip)
    tops = sorted({s[1] for s in spans if s[1] >= wanted - 1e-9})
    for start in [wanted] + tops + [0.0]:
        if start < -1e-9 or start + need > interior_h + 0.0005:
            continue
        if not any(start < hi - 1e-6 and start + need > lo + 1e-6
                   for lo, hi, _ in spans):
            return start
    return wanted


def _cage_dim_y(obj):
    """One cage's depth, or 0 for anything that is not a cage."""
    try:
        return float(GeoNodeCage(obj).get_input('Dim Y') or 0.0)
    except Exception:
        return 0.0


def _cage_dim_z(obj):
    """One cage's height, or 0 for anything that is not a cage."""
    try:
        return float(GeoNodeCage(obj).get_input('Dim Z') or 0.0)
    except Exception:
        return 0.0


def accessory_band(cage, acc_def, width=0.0):
    """The width band this accessory was bought at.

    What the person chose is remembered on the cage. If the catalog
    has since stopped offering that width the nearest one stands in,
    so an older file still draws rather than coming up empty."""
    if not acc_def.bands:
        return None
    band = acc_def.band_by_model(cage.get(PROP_ACCESSORY_MODEL, ''))
    if band is None:
        band = acc_def.band_for_width(width or _cage_dim_x(cage))
    return band


def accessory_model_name(cage, acc_def):
    """What the drawing remembers this accessory being - the model's
    name, which means the same thing on any machine."""
    band = accessory_band(cage, acc_def)
    return band[2] if band else acc_def.model


def accessory_model_path_for(cage, acc_def):
    """Where that model is on this machine, or '' if it is not here."""
    band = accessory_band(cage, acc_def)
    return acc_def.path_for(band)


def _cage_dim_x(obj):
    """One cage's width, or 0 for anything that is not a cage."""
    try:
        return float(GeoNodeCage(obj).get_input('Dim X') or 0.0)
    except Exception:
        return 0.0


def _cage_dim_y(obj):
    """One cage's depth, or 0 for anything that is not a cage."""
    try:
        return float(GeoNodeCage(obj).get_input('Dim Y') or 0.0)
    except Exception:
        return 0.0


def accessory_model_depth(cage):
    """How deep the model under an accessory is, front to back.

    Read off the model rather than the catalog: the catalog figure says
    what space the accessory wants reserved, which is not the same as
    how big the thing that draws turns out to be. 0 where nothing has
    been drawn yet."""
    for child in cage.children_recursive:
        if child.get('hb_part_role') != PART_ROLE_ACCESSORY_MODEL:
            continue
        try:
            ys = [c[1] for c in child.bound_box]
            return max(0.0, max(ys) - min(ys))
        except Exception:
            return 0.0
    return 0.0


def auto_center(cage, acc_def):
    """Whether this accessory keeps itself centred front to back: what
    was set on it, else - the way it started - a hook and its like
    until a figure is typed against them."""
    flag = cage.get(PROP_ACCESSORY_AUTO_CENTER)
    if flag is not None:
        return bool(flag)
    return (cage.get(PROP_ACCESSORY_SETBACK) is None
            and bool(getattr(acc_def, 'center_depth', False)))


def accessory_setback(cage, acc_def, depth=None, model_depth=None):
    """How far back from the front of the opening an accessory is
    mounted, measured to its own front edge.

    A figure typed against this one wins over everything. Failing that,
    a hook and its like sit halfway back on the panel - worked out from
    the opening's depth, so they stay in the middle as the depth
    changes rather than at a fixed distance that only centres one size
    of closet. Everything else takes what the catalog says, which for a
    rack or a pull-out is near the front where it is reached from.

    Auto Center (the reference's prompt on every panel accessory) holds it in the
    middle whatever was typed, re-centring as the depth changes.
    """
    given = cage.get(PROP_ACCESSORY_SETBACK)
    auto = auto_center(cage, acc_def)
    if given is not None and not auto:
        return max(0.0, float(given))
    if acc_def is None:
        return 0.0
    if auto:
        if depth is None:
            depth = _cage_dim_y(cage.parent)
        if depth > 0.0:
            # Centred on what actually draws, so the hook itself ends
            # up in the middle of the panel rather than its front edge
            # landing where the middle is.
            size = model_depth or accessory_model_depth(cage) \
                or acc_def.depth
            return max(0.0, (depth - size) / 2.0)
    return acc_def.setback


def seat_default_finish(cage, acc_def):
    """Give a new accessory the room's default finish and fabric, made
    in what its model (a hamper's Engage or Synergy band) or size (a
    wire basket) is sold in, black where it is not made in them. Read
    once the model or size is on the cage. Returns `missing` from
    accessories_closets.default_finish."""
    from . import accessories_closets as acc
    model, size, _label = acc.finish_variant(cage, acc_def)
    color, fabric, missing = acc.default_finish(acc_def, None, model,
                                                size)
    cage[PROP_ACCESSORY_COLOR] = color
    cage[PROP_ACCESSORY_FABRIC] = fabric
    return missing


def add_accessory(opening, key):
    """Hang one accessory in an opening and hand back its cage.

    Only the choice is stored - what gets built under it, and whether
    a model shows up at all, is worked out on the next recalculation.
    That keeps a saved file honest when the companion add-on is
    installed, removed or updated underneath it."""
    from . import accessories_closets as acc
    acc_def = acc.get(key)
    if acc_def is None:
        return None
    cage = GeoNodeCage()
    cage.create(acc_def.label)
    # The closet is built with its back at y=0 and its front at
    # -depth, so the cage has to run that way too or the accessory is
    # drawn out through the wall.
    cage.set_input('Mirror Y', True)
    cage.obj.parent = opening
    cage.obj['hb_part_role'] = PART_ROLE_ACCESSORY
    cage.obj[PROP_ACCESSORY_KEY] = acc_def.key
    # The room's default finish and fabric, or black where this one is
    # not made in them.
    color, fabric, _missing = acc.default_finish(acc_def)
    cage.obj[PROP_ACCESSORY_COLOR] = color
    cage.obj[PROP_ACCESSORY_FABRIC] = fabric
    cage.obj[PROP_ACCESSORY_Z] = 0.0
    # An accessory sold in widths arrives as the one nearest the
    # opening it was dropped in; the person can change it after.
    from . import accessories_closets as acc
    if acc_def.family == acc.FAMILY_CLEAT and acc_def.hook_qty:
        cage.obj[PROP_HOOK_QTY] = acc_def.hook_qty
    if acc_def.family == acc.FAMILY_PANEL:
        cage.obj[PROP_ACCESSORY_PANEL_LOC] = acc.PANEL_DEFAULT_LOCATION
        band = acc_def.bands[0] if acc_def.bands else None
    else:
        band = acc_def.band_for_width(_cage_dim_x(opening))
    if band is not None:
        cage.obj[PROP_ACCESSORY_MODEL] = band[2]
    # Again now the model is known: a model or size can be sold in less
    # than the line is.
    seat_default_finish(cage.obj, acc_def)
    cage.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
    cage.obj['PROMPT_ID'] = 'hb_closets.accessory_prompts'
    return cage.obj


def add_wall_accessory(wall, key):
    """Hang a cleat accessory on a wall rather than in an opening.

    The prior library dropped its hook cleats anywhere a part could
    land, walls included; this is that placement in the new shape.
    The cage is the one an opening gets - same prompts, same parts,
    same right-click - with the wall for a parent and a length of
    its own, since there is no opening to follow."""
    from . import accessories_closets as acc
    acc_def = acc.get(key)
    if acc_def is None or acc_def.family != acc.FAMILY_CLEAT:
        return None
    cage = GeoNodeCage()
    cage.create(acc_def.label)
    cage.set_input('Mirror Y', True)
    cage.obj.parent = wall
    cage.obj.matrix_parent_inverse.identity()
    cage.obj['hb_part_role'] = PART_ROLE_ACCESSORY
    cage.obj[PROP_ACCESSORY_KEY] = acc_def.key
    cage.obj[PROP_ACCESSORY_ON_WALL] = 1
    # The room's default finish and fabric, or black where this one is
    # not made in them.
    color, fabric, _missing = acc.default_finish(acc_def)
    cage.obj[PROP_ACCESSORY_COLOR] = color
    cage.obj[PROP_ACCESSORY_FABRIC] = fabric
    cage.obj[PROP_ACCESSORY_Z] = 0.0
    # The board arrives at a length of its own and keeps it - there
    # is no opening whose width it could follow.
    cage.obj[PROP_CLEAT_LENGTH] = float(acc_def.width or inch(24))
    if acc_def.hook_qty:
        cage.obj[PROP_HOOK_QTY] = acc_def.hook_qty
    band = acc_def.bands[0] if acc_def.bands else None
    if band is not None:
        cage.obj[PROP_ACCESSORY_MODEL] = band[2]
    seat_default_finish(cage.obj, acc_def)
    cage.obj['MENU_ID'] = 'HOME_BUILDER_MT_closet_part_commands'
    cage.obj['PROMPT_ID'] = 'hb_closets.accessory_prompts'
    layout_wall_accessory(cage.obj)
    return cage.obj


def wall_accessory_length(cage):
    """How long a wall-hung cleat is: its own figure, then the
    catalog's width, then a couple of feet to fall back on."""
    length = float(cage.get(PROP_CLEAT_LENGTH, 0.0) or 0.0)
    if length > 0.0:
        return length
    from . import accessories_closets as acc
    acc_def = acc.get(cage.get(PROP_ACCESSORY_KEY, ''))
    if acc_def is not None and acc_def.width:
        return float(acc_def.width)
    return inch(24)


def layout_wall_accessory(cage):
    """Build or refresh a wall-hung cleat accessory in place.

    The same board-and-hooks layout an opening's cleat gets, run
    against the cage's own stored figures. There is no reconciler
    pass out on the wall, so whoever changes a figure calls this."""
    from . import accessories_closets as acc
    from . import materials_closets
    acc_def = acc.get(cage.get(PROP_ACCESSORY_KEY, ''))
    if acc_def is None:
        return
    kids = {}
    for child in cage.children:
        kids.setdefault(child.get('hb_part_role'), []).append(child)
    pt = bpy.context.scene.hb_closets.panel_thickness
    ref = wall_accessory_length(cage)
    length, _x, height, qty, inset = cleat_hook_values(cage, ref)
    geo = GeoNodeCage(cage)
    geo.set_input('Dim X', length)
    geo.set_input('Dim Y', pt)
    geo.set_input('Dim Z', height)
    # The layout methods carry no starter state; the class is only
    # the place they live, so a bare instance serves as well on a
    # wall as the reconciler's does in a run.
    helper = ClosetStarter(cage)
    helper._acc_cleat_hooks(cage, acc_def, kids, ref, height,
                            length, qty, inset, pt)
    try:
        for child in cage.children:
            if child.get('hb_part_role') == PART_ROLE_ACCESSORY_PART:
                materials_closets.apply_to_part(child)
    except Exception:
        pass


def clear_opening_contents(opening):
    """Strip one opening back to empty: put every insert setting back to
    its default (the regenerators remove their parts on the next recalc)
    and delete loose parts (rods). Splitting shelves are bay structure,
    not contents - clear_bay_contents handles those."""
    opening.hb_closet_opening.clear_contents()
    for child in list(opening.children):
        if child.get('hb_part_role') in (PART_ROLE_ROD,
                                         PART_ROLE_FIXED_SHELF,
                                         PART_ROLE_ACCESSORY,
                                         PART_ROLE_CLEAT):
            # rods carry hanger children; accessories carry their model
            # and any melamine cut for them
            _remove_part_tree(child)
        elif child.get('hb_curate_test'):
            # The evaluation line stands outside the part roles while
            # it is being tried, but clearing an opening still means
            # everything in it.
            _remove_part_tree(child)


def clear_bay_contents(bay_obj):
    """Strip a whole bay: every splitting shelf and division goes (the
    reconciler merges back to one opening per side), the bay-wide door
    config is cleared, and every opening's contents are cleared."""
    # property_unset puts a field back to its default without running
    # the update callback, so clearing the front here costs no solve of
    # its own; the caller recalculates once when the strip is done.
    bay_obj.hb_closet_bay.property_unset('door_swing')
    bay_obj.hb_closet_bay.property_unset('back_door_swing')
    bay_obj.hb_closet_bay.property_unset('is_hamper')
    bay_obj.hb_closet_bay.property_unset('open_door')
    for child in list(bay_obj.children):
        if child.get('hb_part_role') in (PART_ROLE_FIXED_SHELF,
                                         PART_ROLE_DIVISION):
            # A shelf can carry a cleat of its own; that goes with the
            # shelf rather than being left standing on nothing.
            for sub in list(child.children):
                bpy.data.objects.remove(sub, do_unlink=True)
            bpy.data.objects.remove(child, do_unlink=True)
    for opening in [c for c in bay_obj.children if c.get(TAG_OPENING_CAGE)]:
        clear_opening_contents(opening)


# ---------------------------------------------------------------------------
# Copy / paste of bay & opening contents (a plain-dict clipboard so it
# survives object deletion and pastes onto any target).
# ---------------------------------------------------------------------------
def serialize_opening(opening):
    """Contents of one opening: its insert settings + loose rods (with
    their opening-local offsets)."""
    return {
        'adj': int(opening.hb_closet_opening.adj_shelf_qty),
        'adj_lk': int(bool(opening.hb_closet_opening.unlock_adj_qty)),
        'drawer_qty': int(opening.hb_closet_opening.drawer_qty),
        'rollout_qty': int(opening.hb_closet_opening.rollout_qty),
        'rollout_h': float(opening.hb_closet_opening.rollout_height),
        'slant_qty': int(opening.hb_closet_opening.slant_qty),
        'slant_spacing': float(opening.hb_closet_opening.slant_spacing),
        'slant_angle': float(opening.hb_closet_opening.slant_angle),
        'slant_color': opening.hb_closet_opening.slant_color,
        'slant_fence_inset': float(
            opening.hb_closet_opening.slant_fence_inset),
        'slant_back_inset': float(
            opening.hb_closet_opening.slant_back_inset),
        'slant_z': float(opening.hb_closet_opening.slant_z),
        'drawer_fh': float(opening.hb_closet_opening.drawer_front_height),
        'drawer_box': opening.hb_closet_opening.drawer_box_override,
        'drawer_stretcher_w': float(
            opening.hb_closet_opening.drawer_stretcher_width),
        # Per-drawer heights, bottom drawer first, with the flag saying
        # whether that drawer was holding the height or sharing.
        'drawer_fronts': [
            [float(c.get(PROP_FRONT_HEIGHT, 0.0)),
             int(bool(c.get(PROP_UNLOCK_FRONT_HEIGHT, 0)))]
            for c in sorted(
                (c for c in opening.children
                 if c.get('hb_part_role') == PART_ROLE_DRAWER_FRONT
                 and not c.get('hb_rollout')),
                key=lambda o: o.get('hb_drawer_index', 0))],
        # The jewelry tray in each of those drawers, same order.
        'drawer_trays': [
            str(c.get(PROP_JEWELRY_TRAY, '') or '')
            for c in sorted(
                (c for c in opening.children
                 if c.get('hb_part_role') == PART_ROLE_DRAWER_FRONT
                 and not c.get('hb_rollout')),
                key=lambda o: o.get('hb_drawer_index', 0))],
        'door_swing': opening.hb_closet_opening.door_swing,
        'door_cover': [int(opening.hb_closet_opening.door_cover_above),
                       int(opening.hb_closet_opening.door_cover_below)],
        # How far the fronts here are drawn standing open, so a copy
        # reads the way the original did.
        'open_door': float(opening.hb_closet_opening.open_door),
        'open_drawer': float(opening.hb_closet_opening.open_drawer),
        'cubby_cols': int(opening.hb_closet_opening.cubby_cols),
        'cubby_rows': int(opening.hb_closet_opening.cubby_rows),
        'cubby_setback': float(opening.hb_closet_opening.cubby_setback),
        'rod_set_from_front':
            int(opening.hb_closet_opening.rod_set_from_front),
        'rod_from_front': float(opening.hb_closet_opening.rod_from_front),
        'rod_from_rear': float(opening.hb_closet_opening.rod_from_rear),
        'rod_deduct':
            float(opening.hb_closet_opening.rod_width_deduction),
        'remove_hangers': int(opening.hb_closet_opening.remove_hangers),
        # Any side of the front this opening took over from the run, so
        # a copied opening's front sits the way the original's did.
        'overlays': [
            [int(getattr(opening.hb_closet_opening, 'unlock_%s_overlay' % s)),
             float(getattr(opening.hb_closet_opening, '%s_overlay' % s))]
            for s in ('left', 'right', 'top', 'bottom')],
        # Which way the grain runs on the drawer fronts here, so a
        # copy reads the way the original did.
        'drawer_grain': opening.hb_closet_opening.drawer_grain,
        # A colour of the opening's own goes with it.
        'accent_material': opening.hb_closet_opening.accent_material,
        # How the shelves here are cut, so a copy drops into its
        # clips the way the original did.
        'shelf_gaps': [
            int(opening.hb_closet_opening.unlock_shelf_clip_gap),
            float(opening.hb_closet_opening.shelf_clip_gap),
            int(opening.hb_closet_opening.unlock_shelf_setback),
            float(opening.hb_closet_opening.shelf_setback)],
        # How this opening hardwares its fronts, so a copy is pulled
        # the way the original was.
        'pulls': [
            int(opening.hb_closet_opening.no_pulls),
            int(opening.hb_closet_opening.unlock_center_pull),
            int(opening.hb_closet_opening.center_pull_on_front),
            int(opening.hb_closet_opening.unlock_pull_location),
            float(opening.hb_closet_opening.drawer_pull_vertical_location),
            int(opening.hb_closet_opening.double_pull_on_front),
            float(opening.hb_closet_opening.distance_between_pulls),
            opening.hb_closet_opening.door_pull_location,
            int(opening.hb_closet_opening.unlock_door_pull_vertical),
            float(opening.hb_closet_opening.door_pull_vertical_location),
            int(opening.hb_closet_opening.unlock_door_pull_edge),
            float(opening.hb_closet_opening.door_pull_horizontal_offset),
            int(bool(opening.get(PROP_PULL_V_FROM_BOTTOM)))],
        # Whether this opening is closed at the back, and how, so a
        # copy is backed the way the original was.
        'back': [int(opening.hb_closet_opening.add_back),
                 float(opening.hb_closet_opening.back_inset),
                 int(opening.hb_closet_opening.back_notch_left),
                 int(opening.hb_closet_opening.back_notch_right),
                 float(opening.hb_closet_opening.back_notch_width),
                 float(opening.hb_closet_opening.back_notch_height)],
        'rods': [float(c.get('hb_z_offset', 0.0))
                 for c in opening.children
                 if c.get('hb_part_role') == PART_ROLE_ROD],
        # The accessories hung here, each as the settings on its cage;
        # what is built under one is worked out again on the solve.
        'accessories': [_accessory_settings(c) for c in opening.children
                        if c.get('hb_part_role') == PART_ROLE_ACCESSORY],
        # Cleats dropped into the opening, with their height and any
        # length, width or place along the opening set on them.
        'cleats': [{k: (float(c[k]) if k != 'hb_anchor_top' else int(c[k]))
                    for k in _OPENING_CLEAT_KEYS if k in c}
                   for c in opening.children
                   if c.get('hb_part_role') == PART_ROLE_CLEAT],
    }


# What a cleat dropped into an opening carries of its own.
_OPENING_CLEAT_KEYS = ('hb_z_offset', 'hb_anchor_top', PROP_CLEAT_LENGTH,
                       PROP_CLEAT_WIDTH, PROP_CLEAT_X)


# Cage settings an accessory copy leaves behind: the ones add_accessory
# sets for itself, and the warning, which the solve works out afresh.
_ACCESSORY_COPY_SKIP = {'hb_part_role', 'MENU_ID', 'PROMPT_ID',
                        PROP_ACCESSORY_WARNING}


def _accessory_settings(cage):
    """An accessory cage's own settings as plain values - its catalog
    key and every choice made on it, including any a host add-on keeps
    there."""
    out = {}
    for k in cage.keys():
        if k.startswith('_') or k in _ACCESSORY_COPY_SKIP:
            continue
        v = cage[k]
        if hasattr(v, 'to_list'):
            v = v.to_list()
        elif hasattr(v, 'to_dict'):
            v = v.to_dict()
        out[k] = v
    return out


def _paste_accessories(opening, rows):
    """Hang copied accessories in an opening, each with the settings
    it was copied with. One the catalog no longer offers is left out."""
    for row in rows or ():
        cage = add_accessory(opening, row.get(PROP_ACCESSORY_KEY, ''))
        if cage is None:
            continue
        for k, v in row.items():
            try:
                cage[k] = v
            except Exception:
                pass


def apply_opening_data(opening, data, recalc=True):
    """Rebuild an opening's contents from a serialize_opening() dict."""
    root = find_starter_root(opening)
    clear_opening_contents(opening)
    if data.get('adj'):
        set_adj_shelf_qty(opening.hb_closet_opening, data['adj'])
        opening.hb_closet_opening.unlock_adj_qty = bool(
            data.get('adj_lk', 0))
    if data.get('drawer_qty'):
        opening.hb_closet_opening.drawer_qty = data['drawer_qty']
        opening.hb_closet_opening.drawer_front_height = data['drawer_fh']
        if data.get('drawer_box'):
            opening.hb_closet_opening.drawer_box_override = \
                data['drawer_box']
        opening.hb_closet_opening.drawer_stretcher_width = data.get(
            'drawer_stretcher_w', const.DRAWER_STRETCHER_WIDTH)
        # The fronts are not built yet, so the heights the copied bank
        # was holding wait on the opening for them.
        pins = data.get('drawer_fronts') or ()
        if pins:
            opening[PROP_PASTED_FRONT_PINS] = [
                float(v) for pair in pins for v in pair]
        trays = data.get('drawer_trays') or ()
        if any(trays):
            opening[PROP_PASTED_FRONT_TRAYS] = '|'.join(trays)
    if data.get('rollout_qty'):
        opening.hb_closet_opening.rollout_qty = data['rollout_qty']
        opening.hb_closet_opening.rollout_height = data.get('rollout_h',
                                                const.ROLLOUT_HEIGHT)
    if data.get('slant_qty'):
        opening.hb_closet_opening.slant_qty = data['slant_qty']
        opening.hb_closet_opening.slant_spacing = data.get('slant_spacing',
                                               const.SLANT_SHELF_SPACING)
        opening.hb_closet_opening.slant_angle = data.get(
            'slant_angle', math.radians(const.SLANT_SHELF_ANGLE_DEG))
        if data.get('slant_color'):
            opening.hb_closet_opening.slant_color = data['slant_color']
        opening.hb_closet_opening.slant_fence_inset = data.get(
            'slant_fence_inset', const.SHOE_FENCE_INSET)
        opening.hb_closet_opening.slant_back_inset = data.get(
            'slant_back_inset', const.SHOE_FENCE_BACK_INSET)
        opening.hb_closet_opening.slant_z = data.get('slant_z', 0.0)
    for s, pair in zip(('left', 'right', 'top', 'bottom'),
                       data.get('overlays') or ()):
        unlocked, value = pair
        if unlocked:
            setattr(opening.hb_closet_opening, '%s_overlay' % s,
                    float(value))
            setattr(opening.hb_closet_opening,
                    'unlock_%s_overlay' % s, True)
    dgrain = data.get('drawer_grain')
    if dgrain:
        opening.hb_closet_opening.drawer_grain = dgrain
    if data.get('accent_material'):
        opening.hb_closet_opening.accent_material = data['accent_material']
    gaps = data.get('shelf_gaps')
    if gaps:
        _gp = opening.hb_closet_opening
        _gp.unlock_shelf_clip_gap = bool(gaps[0])
        _gp.shelf_clip_gap = gaps[1]
        _gp.unlock_shelf_setback = bool(gaps[2])
        _gp.shelf_setback = gaps[3]
    pulls = data.get('pulls')
    if pulls:
        _op = opening.hb_closet_opening
        _op.no_pulls = bool(pulls[0])
        _op.unlock_center_pull = bool(pulls[1])
        _op.center_pull_on_front = bool(pulls[2])
        _op.unlock_pull_location = bool(pulls[3])
        _op.drawer_pull_vertical_location = float(pulls[4])
        _op.double_pull_on_front = bool(pulls[5])
        _op.distance_between_pulls = float(pulls[6])
        # Copies taken before the door rule was a setting carry seven,
        # and ones taken before the door figures could be taken over
        # carry eight.
        if len(pulls) > 7:
            _op.door_pull_location = str(pulls[7])
        if len(pulls) > 11:
            _op.unlock_door_pull_vertical = bool(pulls[8])
            _op.door_pull_vertical_location = float(pulls[9])
            # The figure reads the way the opening it was copied from
            # read it; an old one is read over on the next recalc.
            if len(pulls) > 12 and pulls[12]:
                opening[PROP_PULL_V_FROM_BOTTOM] = 1
            elif PROP_PULL_V_FROM_BOTTOM in opening:
                del opening[PROP_PULL_V_FROM_BOTTOM]
            _op.unlock_door_pull_edge = bool(pulls[10])
            _op.door_pull_horizontal_offset = float(pulls[11])
    if data.get('door_swing'):
        # A copy taken before the tilt-out hamper became a front of its
        # own carries the old flag, so it reads back as that front.
        opening.hb_closet_opening.door_swing = (
            'TILT_OUT' if data.get('is_hamper') else data['door_swing'])
        (opening.hb_closet_opening.door_cover_above,
         opening.hb_closet_opening.door_cover_below) = data.get(
             'door_cover', (0, 0))
    if data.get('cubby_cols', 1) > 1 or data.get('cubby_rows', 1) > 1:
        opening.hb_closet_opening.cubby_cols = data.get('cubby_cols', 1)
        opening.hb_closet_opening.cubby_rows = data.get('cubby_rows', 1)
        opening.hb_closet_opening.cubby_setback = data.get('cubby_setback',
                                               const.CUBBY_SETBACK)
    if data.get('rods'):
        op = opening.hb_closet_opening
        op.rod_set_from_front = bool(data.get('rod_set_from_front', 0))
        op.rod_from_front = data.get('rod_from_front', const.ROD_FROM_FRONT)
        op.rod_from_rear = data.get('rod_from_rear', const.ROD_FROM_REAR)
        op.rod_width_deduction = data.get('rod_deduct',
                                          const.ROD_WIDTH_DEDUCTION)
        op.remove_hangers = bool(data.get('remove_hangers', 0))
    back = data.get('back')
    if back and back[0]:
        _bk = opening.hb_closet_opening
        _bk.add_back = True
        _bk.back_inset = float(back[1])
        _bk.back_notch_left = bool(back[2])
        _bk.back_notch_right = bool(back[3])
        _bk.back_notch_width = float(back[4])
        _bk.back_notch_height = float(back[5])
    opening.hb_closet_opening.open_door = float(data.get('open_door', 0.0))
    opening.hb_closet_opening.open_drawer = float(
        data.get('open_drawer', 0.0))
    for z in data.get('rods', ()):
        add_rod(opening, z)
    _paste_accessories(opening, data.get('accessories'))
    for row in data.get('cleats') or ():
        cleat = add_opening_cleat(opening, row.get('hb_z_offset', 0.0),
                                  anchor_top=bool(row.get('hb_anchor_top')))
        for k in (PROP_CLEAT_LENGTH, PROP_CLEAT_WIDTH, PROP_CLEAT_X):
            if k in row:
                cleat[k] = float(row[k])
    if recalc and root is not None:
        recalculate_closet_starter(root)


def _front_openings(bay_obj):
    return sorted(
        [c for c in bay_obj.children
         if c.get(TAG_OPENING_CAGE)
         and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT'],
        key=lambda o: (o.get('hb_opening_index', 0),
                       o.get('hb_col_index', 0)))


def serialize_bay(bay_obj):
    """Full contents of a bay: splitting shelves (offsets), bay-wide door
    config, bottom/cleat flags, and every front-side opening's contents."""
    bp = bay_obj.hb_closet_bay
    shelves = sorted(
        c.get('hb_z_offset', 0.0) for c in bay_obj.children
        if c.get('hb_part_role') == PART_ROLE_FIXED_SHELF
        and not c.get('hb_preview')
        and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT')
    return {
        'remove_bottom': bool(bp.remove_bottom),
        'remove_cleat': bool(bp.remove_cleat),
        'remove_shelf_cleat': bool(bp.remove_shelf_cleat),
        'bay_door_swing': bp.door_swing,
        'bay_open_door': float(bp.open_door),
        'bay_door_pull_location': bp.door_pull_location,
        'shelves': list(shelves),
        # Which of those shelves carry a cleat of their own, held by the
        # same offsets so a paste puts one back under the same shelf.
        'shelf_cleats': sorted(
            c.get('hb_z_offset', 0.0) for c in bay_obj.children
            if c.get('hb_part_role') == PART_ROLE_FIXED_SHELF
            and c.get('hb_shelf_cleat')
            and not c.get('hb_preview')
            and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT'),
        # Which are structure (PROP_CFG_SHELF) rather than locked by
        # hand, so a pasted bay offers Unlock on the same shelves.
        'cfg_shelves': sorted(
            c.get('hb_z_offset', 0.0) for c in bay_obj.children
            if c.get('hb_part_role') == PART_ROLE_FIXED_SHELF
            and c.get(PROP_CFG_SHELF)
            and not c.get('hb_preview')
            and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT'),
        # A division travels as the segment it is in and how far across
        # the bay it stands, which is what puts it back where it was in
        # a bay of the same width.
        # A division that came from a Divide Opening carries its group
        # along too - the number and the columns - so a pasted bay's
        # divisions can be opened again and keep equal columns equal.
        # Groups are numbered per bay and the target bay is cleared
        # before the paste, so the numbers travel as they are; where
        # each group's span runs is worked out again in the new bay.
        'divisions': sorted(
            ([int(c.get('hb_row', 0)), float(c.get('hb_x_offset', 0.0))]
             + ([int(c[PROP_DIV_GROUP]),
                 [int(v) for v in c.get(PROP_DIV_SHARE, ())],
                 [float(v) for v in c.get(PROP_DIV_WIDTHS, ())]]
                if c.get(PROP_DIV_GROUP) is not None else [])
             for c in bay_obj.children
             if c.get('hb_part_role') == PART_ROLE_DIVISION
             and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT'),
            key=lambda e: (e[0], e[1])),
        'openings': [serialize_opening(o) for o in _front_openings(bay_obj)],
    }


def apply_bay_data(bay_obj, data):
    """Rebuild a bay's contents from a serialize_bay() dict (clears the
    target bay first)."""
    root = find_starter_root(bay_obj)
    if root is None:
        return False
    clear_bay_contents(bay_obj)
    recalculate_closet_starter(root)   # merge to one opening per side

    front = next((c for c in bay_obj.children
                  if c.get(TAG_OPENING_CAGE)
                  and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT'), None)
    if front is None:
        return False
    cleats = list(data.get('shelf_cleats', ()))
    cfg = list(data.get('cfg_shelves', ()))
    for z in data.get('shelves', ()):
        shelf = add_fixed_shelf(front, z, cleat=z in cleats)
        if z in cfg:
            shelf[PROP_CFG_SHELF] = 1
    recalculate_closet_starter(root)   # adopt shelves -> segments

    # Divisions go in against the segments the shelves have just made,
    # so they are put back one pass later than the shelves are.
    divisions = data.get('divisions', ())
    if divisions:
        segments = _front_openings(bay_obj)
        for entry in divisions:
            row, x = entry[0], entry[1]
            target = next(
                (o for o in segments
                 if int(o.get('hb_opening_index', 0)) == int(row)), front)
            div = add_division(target, float(x))
            if div is not None and len(entry) >= 5:
                # Its Divide Opening group (an older clipboard has
                # none, and those land as plain divisions).
                set_division_group([div], int(entry[2]), entry[3],
                                   entry[4])
        recalculate_closet_starter(root)   # adopt divisions -> columns

    # The construction flags each carry a solve of their own; holding
    # them means the openings and the flags land together on the one
    # solve at the end.
    with suspend_recalc():
        bp = bay_obj.hb_closet_bay
        bp.remove_bottom = data.get('remove_bottom', False)
        bp.remove_cleat = data.get('remove_cleat', False)
        bp.remove_shelf_cleat = data.get('remove_shelf_cleat', False)
        bp.open_door = float(data.get('bay_open_door', 0.0))
        try:
            bp.door_pull_location = str(
                data.get('bay_door_pull_location', 'AUTO'))
        except TypeError:
            bp.door_pull_location = 'AUTO'
        if data.get('bay_door_swing'):
            bp.door_swing = ('TILT_OUT' if data.get('bay_is_hamper')
                             else data['bay_door_swing'])

        for op_obj, od in zip(_front_openings(bay_obj),
                              data.get('openings', ())):
            apply_opening_data(op_obj, od, recalc=False)
        recalculate_closet_starter(root)
    return True


# ---------------------------------------------------------------------------
# Bay configurations (the closet "Change Bay" presets). Each recipe is
# splits (fixed-shelf heights in bay-interior Z, bottom-up) plus per-
# section content actions - everything composes from the primitives the
# rest of the library already uses, so overlay labels / grab handles /
# regenerators all work on the result.
# ---------------------------------------------------------------------------
# Grouped for the menu (separators between groups); the flat BAY_CONFIGS
# below feeds the operator enum.
BAY_CONFIG_GROUPS = [
    [('ADJ_SHELVES', "Adjustable Shelves")],
    [('DH_MID_SHELF', "Double Hang"),
     ('SH_TOP_SHELF', "Single Hang with Top Shelf")],
    [('DOORS_3DR', "Doors Over 3 Drawers"),
     ('DOORS_4DR', "Doors Over 4 Drawers"),
     ('DOORS_5DR', "Doors Over 5 Drawers"),
     ('DOORS_6DR', "Doors Over 6 Drawers")],
    [('DOORS_OPEN_3DR', "Doors Open 3 Drawers"),
     ('DOORS_OPEN_4DR', "Doors Open 4 Drawers"),
     ('DOORS_OPEN_5DR', "Doors Open 5 Drawers"),
     ('DOORS_OPEN_6DR', "Doors Open 6 Drawers")],
    [('OPEN_OVER_DOORS', "Base Doors"),
     ('DOORS_OVER_OPEN', "Upper Doors"),
     ('FULL_HEIGHT_DOORS', "Full Height Doors")],
]
BAY_CONFIGS = [item for group in BAY_CONFIG_GROUPS for item in group]
# Off the menu but still built when asked for by name: a double hang
# with no shelf between the rods, and one under a top shelf.
BAY_CONFIGS += [('DOUBLE_HANG', "Double Hang (No Shelf)"),
                ('DH_TOP_SHELF', "Double Hang with Top Shelf")]


def seed_door_shelves(opening):
    """Door openings include adjustable shelves behind the doors by
    default. Seeds the opening's shelf count where the opening is
    still empty - an existing shelf count, drawers, trays, shoe
    shelves, cubbies or a rod all mean something is already there, and
    adding doors over an interior never overwrites it. Callers skip
    this for a tilt-out hamper, whose basket stands in the whole
    opening; clear_hamper_shelves below takes the shelves back out of
    one whose front is changed to a hamper.

    The room can turn it off. The prior library added a door and
    nothing else, so a job carried over from it - or quoted against it
    - wants the shelves left out until they are asked for.
    """
    props = bpy.context.scene.hb_closets
    if not getattr(props, 'closet_seed_door_shelves', True):
        return
    op = opening.hb_closet_opening
    # One column by one row is the empty state, not a cubby grid, so it
    # does not count as an interior.
    if (op.adj_shelf_qty or op.drawer_qty or op.rollout_qty
            or op.slant_qty or op.cubby_cols > 1 or op.cubby_rows > 1):
        return
    for c in opening.children:
        if c.get('hb_part_role') == PART_ROLE_ROD:
            return
    opening.hb_closet_opening.adj_shelf_qty = default_adj_shelf_qty(opening)


def clear_hamper_shelves(root):
    """Take the adjustable shelves out of any opening whose front is a
    tilt-out hamper. The basket stands in the whole opening, so nothing
    fits behind it: an opening that was carrying shelves loses them the
    moment its front is changed to a hamper, whichever way the change
    was made. This runs from the recalc entry point so every route in -
    the opening's dropdown, the Add Doors menu, a bay-wide front, a run
    pasted or carried over - lands on the one rule.

    The count is cleared rather than ignored, so the opening reads back
    as the empty one it is drawn as."""
    stale = []
    for bay in root.children:
        if not bay.get(TAG_BAY_CAGE):
            continue
        for opening in bay.children:
            if not opening.get(TAG_OPENING_CAGE):
                continue
            op = opening.hb_closet_opening
            if not op.adj_shelf_qty:
                continue
            swing = op.door_swing
            # A bay-wide front spans the openings on its face of the
            # bay, so that is the front they stand behind.
            if not swing:
                swing = bay_door_swing(
                    bay, opening.get(PROP_OPENING_SIDE, 'FRONT'))
            if swing == 'TILT_OUT':
                stale.append(op)
    # Nothing here has an update callback behind it, so the writes cost
    # no solve of their own - the recalc they run inside picks them up.
    for op in stale:
        op.adj_shelf_qty = 0


# What each interior writes on an opening, and what an empty one of it
# reads back as. One opening holds one interior - the opening dialog's
# fill list has always worked that way - so the list lives here and the
# individual insert commands land on the same rule.
INTERIOR_FIELDS = {
    'ADJ_SHELVES': {'adj_shelf_qty': 0},
    'DRAWERS': {'drawer_qty': 0},
    'ROLLOUTS': {'rollout_qty': 0},
    'SLANTED_SHELVES': {'slant_qty': 0},
    'CUBBIES': {'cubby_cols': 1, 'cubby_rows': 1},
}


def clear_other_interiors(opening, keep):
    """Empty every interior but `keep` out of an opening.

    Called straight after an insert command has written its own
    settings, so asking for cubbies in an opening that is holding shoe
    shelves replaces them rather than building both in the one space.
    A quantity of nothing is a removal rather than a choice, so an
    interior that was emptied leaves the rest of the opening alone."""
    fields = INTERIOR_FIELDS.get(keep)
    if not fields:
        return
    op = opening.hb_closet_opening
    if all(getattr(op, n) == empty for n, empty in fields.items()):
        return
    for kind, others in INTERIOR_FIELDS.items():
        if kind == keep:
            continue
        for name, empty in others.items():
            if getattr(op, name) != empty:
                setattr(op, name, empty)


def segment_columns(opening):
    """How many columns the segment this opening stands in is divided
    into - 1 when the opening is a whole segment.

    A shelf runs the width of the bay, so a command that caps part of
    an opening with one has to know whether the opening is a column of
    a divided segment: capping the column would cut the columns beside
    it in two as well."""
    bay = find_bay_cage(opening)
    if bay is None:
        return 1
    side = opening.get(PROP_OPENING_SIDE, 'FRONT')
    row = int(opening.get('hb_opening_index', 0))
    return len([c for c in bay.children
                if c.get(TAG_OPENING_CAGE)
                and c.get(PROP_OPENING_SIDE, 'FRONT') == side
                and int(c.get('hb_opening_index', 0)) == row]) or 1


def _cfg_rod(opening):
    add_rod(opening, const.ROD_TOP_OFFSET)


def _cfg_double_hang(opening):
    """Two hangs in the one opening.

    A double hang is two rods, not a shelf with a rod either side of
    it: the upper one hangs under the top of the opening and the lower
    one under the line its room finishes at, with nothing between them.
    Only the mid-shelf configuration puts a shelf in there.
    """
    add_rod(opening, const.ROD_TOP_OFFSET)
    # Every double hang is set out at the same top opening, however
    # tall the bay is - a bay too short to leave much under it gets
    # what it gets, and the designer moves the rod if that is not what
    # the job wants. Bay Properties' Top Opening Height moves it.
    add_rod(opening,
            const.DOUBLE_HANG_TOP_OPENING + const.ROD_TOP_OFFSET)


def add_column_shelf(opening, z_offset, anchor_top=False, cleat=False):
    """A lock shelf standing inside one opening, cut to it, that does
    not split the bay (PROP_COLUMN_SHELF) - what a column of a divided
    segment takes where a whole segment takes a splitting shelf."""
    shelf = add_fixed_shelf(opening, z_offset, anchor_top=anchor_top,
                            cleat=cleat)
    shelf[PROP_COLUMN_SHELF] = 1
    shelf[PROP_CFG_SHELF] = 1
    return shelf


def _cfg_double_hang_shelf(opening, root):
    """Double hang in one opening, built the way the reference's Hang Dbl Mid
    Shelf was: a lock shelf (with its cleat) at the Top Opening Height
    down from the top (height - 40.8248" - st), a rod under the top of
    the opening and a rod under the shelf.

    A whole segment is split by the shelf, so each hang is an opening
    of its own. A column of a divided segment takes the shelf cut to
    the column instead (a shelf running the bay would cut the columns
    beside it in two), with both rods in the column. Only an opening
    with no room under the shelf at all gets the two rods alone."""
    seg_h = _cage_dim_z(opening)
    st = run_sizes(root).shelf_thickness
    z = seg_h - const.DOUBLE_HANG_TOP_OPENING - st
    if z <= 0.0:
        _cfg_double_hang(opening)
        return
    if segment_columns(opening) > 1:
        # Held from the top, as the reference's shelf was, so a taller or
        # shorter column keeps the upper hang's room.
        add_column_shelf(opening, const.DOUBLE_HANG_TOP_OPENING + st,
                         anchor_top=True, cleat=True)
        add_rod(opening, const.ROD_TOP_OFFSET)
        add_rod(opening, const.DOUBLE_HANG_TOP_OPENING + st
                + const.ROD_TOP_OFFSET)
        return
    add_fixed_shelf(opening, z, cleat=True)[PROP_CFG_SHELF] = 1
    recalculate_closet_starter(root)   # adopt the shelf -> two segments
    # The split leaves this opening as the lower segment; the upper one
    # is the opening on the next row up in the same side.
    bay = opening.parent
    side = opening.get(PROP_OPENING_SIDE, 'FRONT')
    row = int(opening.get('hb_opening_index', 0))
    above = [c for c in bay.children
             if c.get(TAG_OPENING_CAGE)
             and c.get(PROP_OPENING_SIDE, 'FRONT') == side
             and int(c.get('hb_opening_index', -1)) == row + 1]
    _cfg_rod(opening)
    if len(above) == 1:
        _cfg_rod(above[0])


def apply_cubbies(opening, cols, rows, setback, placement='BOTTOM',
                  band=const.CUBBY_HEIGHT):
    """Put a cubby grid in an opening the way the reference's Cubbies insert
    did: in a band of `band` at the bottom or top capped by a lock
    shelf, the rest of the opening left open - or the whole opening
    for 'FILL'. Returns the opening the grid went into, or None.

    A whole segment is split by the capping shelf, so the band is an
    opening of its own. A column of a divided segment takes the shelf
    cut to the column instead and holds the grid in the band under or
    over it. Only an opening with no room for the band and its shelf
    takes the grid whole."""
    root = find_starter_root(opening)
    if root is None:
        return None
    values = {'cubby_cols': int(cols), 'cubby_rows': int(rows),
              'cubby_setback': float(setback)}
    target = opening
    bay = find_bay_cage(opening)
    seg_h = _cage_dim_z(opening)
    st = run_sizes(opening).shelf_thickness
    band = float(band)
    if (placement in ('BOTTOM', 'TOP') and bay is not None
            and band + st < seg_h - 0.001):
        if segment_columns(opening) > 1:
            # One band at a time: a band asked for again replaces it.
            for old in [c for c in opening.children
                        if c.get(PROP_COLUMN_SHELF)
                        and c.get(PROP_CUBBY_BAND)]:
                _remove_part_tree(old)
            if placement == 'BOTTOM':
                cap = add_column_shelf(opening, band)
            else:
                cap = add_column_shelf(opening, band + st, anchor_top=True)
            cap[PROP_CUBBY_BAND] = placement
        else:
            # The shelf caps the band: up from the bottom of the
            # opening for a bottom band, down from its top for a top
            # one. It splits the opening the way a shelf dropped in by
            # hand does, so the leftover is an opening like any other.
            side = opening.get(PROP_OPENING_SIDE, 'FRONT')
            row = int(opening.get('hb_opening_index', 0))
            z = band if placement == 'BOTTOM' else seg_h - band - st
            cap = add_fixed_shelf(opening, z)
            # Marked so the band can be found and resized later.
            cap[PROP_CUBBY_BAND] = placement
            cap[PROP_CFG_SHELF] = 1
            recalculate_closet_starter(root)
            # A split leaves the opening standing as the lower of the
            # two segments - so a bottom band is the opening itself
            # and a top band is the new segment above it, read from
            # the row rather than counted across the bay.
            if placement == 'TOP':
                above = [c for c in bay.children
                         if c.get(TAG_OPENING_CAGE)
                         and c.get(PROP_OPENING_SIDE, 'FRONT') == side
                         and int(c.get('hb_opening_index', -1)) == row + 1]
                if len(above) != 1:
                    return None
                target = above[0]
        values['cubby_placement'] = placement
        values['cubby_height'] = band
    else:
        values['cubby_placement'] = 'FILL'
    for name, value in values.items():
        setattr(target.hb_closet_opening, name, value)
    clear_other_interiors(target, 'CUBBIES')
    recalculate_closet_starter(root)
    return target


def _segment_at(bay, side, z):
    """The whole-width opening segment on one side of a bay covering
    bay-interior height z, or None."""
    for c in bay.children:
        if (not c.get(TAG_OPENING_CAGE)
                or c.get(PROP_OPENING_SIDE, 'FRONT') != side):
            continue
        bottom = float(c.get('hb_seg_bottom', 0.0))
        if bottom - 1e-6 <= z <= bottom + _cage_dim_z(c) + 1e-6:
            return c
    return None


def cubby_band_cap(opening):
    """The shelf capping a cubby band put in an opening, or None: the
    column shelf in a divided segment, or the splitting shelf over a
    bottom band / under a top band in a whole one."""
    placement = opening.hb_closet_opening.cubby_placement
    if placement not in ('BOTTOM', 'TOP'):
        return None
    for c in opening.children:
        if c.get(PROP_COLUMN_SHELF) and c.get(PROP_CUBBY_BAND):
            return c
    bay = find_bay_cage(opening)
    if bay is None:
        return None
    side = opening.get(PROP_OPENING_SIDE, 'FRONT')
    st = run_sizes(opening).shelf_thickness
    bottom = float(opening.get('hb_seg_bottom', 0.0))
    want = (bottom + _cage_dim_z(opening) if placement == 'BOTTOM'
            else bottom - st)
    for c in bay.children:
        if (c.get('hb_part_role') == PART_ROLE_FIXED_SHELF
                and c.get(PROP_CUBBY_BAND)
                and c.get(PROP_OPENING_SIDE, 'FRONT') == side
                and abs(float(c.get('hb_z_offset', 0.0)) - want) < 1e-3):
            return c
    return None


def edit_cubbies(opening, cols, rows, setback, placement='BOTTOM',
                 band=const.CUBBY_HEIGHT):
    """Change a cubby grid already in an opening, keeping the reference's
    Placement and Cubby Height editable after the grid went in.

    A band kept where it is but asked for a new height moves its
    capping shelf, so what stands in the rest of the opening is left
    alone. A band asked to move (bottom to top, or to fill) takes its
    capping shelf out - the two openings merge, keeping their contents
    - and the grid goes in again the new way. An opening with no band
    is handled as a fresh grid (apply_cubbies)."""
    op = opening.hb_closet_opening
    has_grid = op.cubby_cols > 1 or op.cubby_rows > 1
    cap = cubby_band_cap(opening) if has_grid else None
    if cap is None:
        return apply_cubbies(opening, cols, rows, setback, placement, band)
    root = find_starter_root(opening)
    if root is None:
        return None
    current = op.cubby_placement
    st = run_sizes(opening).shelf_thickness
    band = float(band)
    if placement == current:
        if cap.get(PROP_COLUMN_SHELF):
            seg_h = _cage_dim_z(opening)
            band = min(max(band, inch(1.0)), seg_h - st - inch(1.0))
            cap['hb_z_offset'] = float(
                band if placement == 'BOTTOM' else band + st)
        else:
            bay = find_bay_cage(opening)
            side = opening.get(PROP_OPENING_SIDE, 'FRONT')
            bottom = float(opening.get('hb_seg_bottom', 0.0))
            top = bottom + _cage_dim_z(opening)
            cap_z = float(cap.get('hb_z_offset', 0.0))
            if placement == 'BOTTOM':
                other = _segment_at(bay, side, cap_z + st + 1e-4)
                hi = (float(other.get('hb_seg_bottom', 0.0))
                      + _cage_dim_z(other)) if other else cap_z + st
                z = min(max(bottom + band, bottom + inch(1.0)),
                        hi - st - inch(1.0))
            else:
                other = _segment_at(bay, side, cap_z - 1e-4)
                lo = (float(other.get('hb_seg_bottom', 0.0))
                      if other else cap_z)
                z = max(min(top - band - st, top - st - inch(1.0)),
                        lo + inch(1.0))
            cap['hb_z_offset'] = float(z)
        op.cubby_cols = int(cols)
        op.cubby_rows = int(rows)
        op.cubby_setback = float(setback)
        op.cubby_height = band
        recalculate_closet_starter(root)
        return opening
    # Moving the band: out with its shelf, then in again the new way in
    # what the opening is once merged.
    bay = find_bay_cage(opening)
    side = opening.get(PROP_OPENING_SIDE, 'FRONT')
    probe = float(opening.get('hb_seg_bottom', 0.0)) + 1e-3
    column = bool(cap.get(PROP_COLUMN_SHELF))
    _remove_part_tree(cap)
    recalculate_closet_starter(root)
    target = opening if column or bay is None else (
        _segment_at(bay, side, probe) or opening)
    if placement == 'FILL':
        for name, value in (('cubby_cols', int(cols)),
                            ('cubby_rows', int(rows)),
                            ('cubby_setback', float(setback)),
                            ('cubby_placement', 'FILL')):
            setattr(target.hb_closet_opening, name, value)
        clear_other_interiors(target, 'CUBBIES')
        recalculate_closet_starter(root)
        return target
    return apply_cubbies(target, cols, rows, setback, placement, band)


def _config_door_swing(width):
    """The front a configuration hangs on an opening this wide: a pair
    over 18", otherwise one left-hand door (reference
    update_prompts: Door Swing 2 over 18", else 0)."""
    return 'DOUBLE' if width > inch(18.0) + 1e-6 else 'LEFT'


def _cfg_doors(opening):
    width = GeoNodeCage(opening).get_input('Dim X') or 0.0
    opening.hb_closet_opening.door_swing = _config_door_swing(width)
    seed_door_shelves(opening)


def _cfg_hamper(opening):
    # No shelves behind a tilt-out - the basket takes the opening.
    opening.hb_closet_opening.door_swing = 'TILT_OUT'


def apply_bay_config(bay_obj, config):
    """Clear the bay and build one of the standard configurations."""
    root = find_starter_root(bay_obj)
    if root is None:
        return False
    scene_props = run_sizes(root)
    st = scene_props.shelf_thickness
    clear_bay_contents(bay_obj)
    recalculate_closet_starter(root)   # merge back to one opening/side

    opening = next((c for c in bay_obj.children
                    if c.get(TAG_OPENING_CAGE)
                    and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT'), None)
    if opening is None:
        return False
    bp = bay_obj.hb_closet_bay
    kick = (root.hb_closet_starter.toe_kick_height
            if bp.floor_mounted else 0.0)
    ih = bp.height - 2.0 * st - kick
    dh = const.DRAWER_FRONT_HEIGHT

    v_gap = run_sizes(root).vertical_gap

    def cap_z(qty):
        # Drawer-bank cap: top front half-overlays the shelf.
        return qty * (dh + v_gap) - st

    # Parse "Doors Over N Drawers" (DOORS_NDR) and "Doors Open N Drawers"
    # (DOORS_OPEN_NDR - same build with the doors shown open).
    drawer_qty = None
    doors_open = False
    if config.endswith('DR'):
        doors_open = config.startswith('DOORS_OPEN_')
        prefix = 'DOORS_OPEN_' if doors_open else 'DOORS_'
        if config.startswith(prefix):
            try:
                drawer_qty = int(config[len(prefix):-2])
            except ValueError:
                drawer_qty = None

    splits = []
    actions = []
    # Which split, if any, carries a cleat behind it.
    cleat_at = None
    bay_door = None           # FULL_HEIGHT_DOORS -> bay-wide double door
    if config == 'ADJ_SHELVES':
        # One a foot (int(Dim Z / 12")), at most the reference's twelve slots.
        opening.hb_closet_opening.adj_shelf_qty = max(
            1, min(const.ADJ_SHELF_QTY_MAX, int(ih / inch(12.0))))
    elif config == 'DOUBLE_HANG':
        # Two rods in the one opening, the upper one taking the room a
        # double hang is set out at. No shelf between them.
        actions = [(0, _cfg_double_hang)]
    elif config == 'DH_TOP_SHELF':
        # A shelf near the top leaves a storage opening above the two
        # hangs. The hangs share the opening under it, with nothing
        # between them.
        hang_top = max(inch(2.0),
                       ih - const.TOP_SHELF_OPENING_HEIGHT - st)
        splits = [hang_top]
        actions = [(0, _cfg_double_hang)]
    elif config == 'DH_MID_SHELF':
        # Two hangs with ONE shelf between them - that shelf is what
        # this configuration is for. It sits where the upper hang's
        # room finishes, so the upper hang takes the same top opening
        # every other double hang does and the lower one takes what is
        # left under it.
        top = max(inch(1.0),
                  min(ih - const.DOUBLE_HANG_TOP_OPENING - st,
                      ih - st - inch(1.0)))
        splits = [top]
        # The shelf under the upper hang takes a cleat behind it, the
        # way the prior library built this configuration.
        cleat_at = top
        actions = [(0, _cfg_rod), (1, _cfg_rod)]
    elif config == 'SH_TOP_SHELF':
        # One hang under a shelf that leaves a 12" storage opening
        # above it.
        top = max(inch(2.0), ih - const.SINGLE_HANG_TOP_OPENING - st)
        splits = [top]
        actions = [(0, _cfg_rod)]
    elif drawer_qty is not None:
        qty = drawer_qty

        def _cfg_drawers(op, q=qty, h=dh):
            op.hb_closet_opening.drawer_qty = q
            op.hb_closet_opening.drawer_front_height = h

        cap = cap_z(qty)
        if doors_open:
            # THREE segments: drawers (bottom), open (middle, no front),
            # doors (top). The remainder above the drawer bank is split
            # evenly between the open middle and the doors.
            mid = cap + (ih - cap) / 2.0
            splits = [cap, mid]
            actions = [(0, _cfg_drawers), (2, _cfg_doors)]
        else:
            # Doors directly over the drawer bank (two segments).
            splits = [cap]
            actions = [(0, _cfg_drawers), (1, _cfg_doors)]
    elif config == 'OPEN_OVER_DOORS':
        # Open section on top, doors on the bottom.
        splits = [ih / 2.0]
        actions = [(0, _cfg_doors)]
    elif config == 'DOORS_OVER_OPEN':
        # Doors on top, open section on the bottom.
        splits = [ih / 2.0]
        actions = [(1, _cfg_doors)]
    elif config == 'FULL_HEIGHT_DOORS':
        # Bay-wide doors, no split: a pair, or one door on a narrow bay.
        bay_door = _config_door_swing(bp.width)
    else:
        return False

    for z in splits:
        add_fixed_shelf(opening, z, cleat=(z == cleat_at))[
            PROP_CFG_SHELF] = 1
    recalculate_closet_starter(root)   # adopt splits -> segments

    openings = sorted(
        [c for c in bay_obj.children
         if c.get(TAG_OPENING_CAGE)
         and c.get(PROP_OPENING_SIDE, 'FRONT') == 'FRONT'],
        key=lambda o: o.get('hb_opening_index', 0))
    for idx, fn in actions:
        if idx < len(openings) and fn is not None:
            fn(openings[idx])
    # The bay-wide front relays the run out on its own, so the front and
    # the shelves behind it land together on the one solve at the end.
    with suspend_recalc():
        if bay_door:
            bp = bay_obj.hb_closet_bay
            bp.door_swing = bay_door
            seed_door_shelves(opening)
        recalculate_closet_starter(root)
    return True


# ---------------------------------------------------------------------------
# Opening configurations ("Change Opening" - swap one opening's contents).
# ---------------------------------------------------------------------------
OPENING_CONFIG_GROUPS = [
    [('ADJ_SHELVES', "Adjustable Shelves")],
    [('HANG_ROD', "Hanging Rod"),
     ('DOUBLE_HANG', "Double Hang")],
    [('DOOR_LEFT', DL.LEFT_SWING),
     ('DOOR_RIGHT', DL.RIGHT_SWING),
     ('DOOR_DOUBLE', DL.DOUBLE),
     ('DOOR_LIFT_UP', DL.LIFT_UP),
     ('DOOR_TILT_OUT', "Tilt Out Hamper")],
    # Drawers are not in this list: a bank has a quantity and sizes to
    # ask about, so the menu offers the Add Drawers dialog in this
    # group's place instead of fixed 1..8 entries.
    [('CUBBIES', "Cubbies"),
     ('ROLLOUTS', "Rollout Trays")],
]
OPENING_CONFIGS = [item for group in OPENING_CONFIG_GROUPS for item in group]


def apply_opening_config(opening, config):
    """Swap an opening's contents to a single standard configuration
    (clears the opening first)."""
    root = find_starter_root(opening)
    if root is None:
        return False
    clear_opening_contents(opening)
    if config == 'ADJ_SHELVES':
        opening.hb_closet_opening.adj_shelf_qty = \
            default_adj_shelf_qty(opening)
    elif config == 'HANG_ROD':
        _cfg_rod(opening)
    elif config == 'DOUBLE_HANG':
        _cfg_double_hang_shelf(opening, root)
    elif config == 'DOOR_LEFT':
        opening.hb_closet_opening.door_swing = 'LEFT'
        seed_door_shelves(opening)
    elif config == 'DOOR_RIGHT':
        opening.hb_closet_opening.door_swing = 'RIGHT'
        seed_door_shelves(opening)
    elif config == 'DOOR_DOUBLE':
        opening.hb_closet_opening.door_swing = 'DOUBLE'
        seed_door_shelves(opening)
    elif config == 'DOOR_LIFT_UP':
        opening.hb_closet_opening.door_swing = 'LIFT_UP'
        seed_door_shelves(opening)
    elif config == 'DOOR_TILT_OUT':
        # No shelves behind a tilt-out - the basket takes the opening.
        opening.hb_closet_opening.door_swing = 'TILT_OUT'
    elif config == 'CUBBIES':
        # Reference Cubbies: two shelves by two dividers in a band at the
        # bottom of the opening, capped by a lock shelf, the rest open
        # - the Add Cubbies dialog's default.
        return apply_cubbies(
            opening, 3, 3, opening.hb_closet_opening.cubby_setback,
            'BOTTOM', const.CUBBY_HEIGHT) is not None
    elif config == 'ROLLOUTS':
        opening.hb_closet_opening.rollout_qty = const.ROLLOUT_DEFAULT_QTY
        opening.hb_closet_opening.rollout_height = const.ROLLOUT_HEIGHT
    elif config.startswith('DRAWERS_'):
        try:
            opening.hb_closet_opening.drawer_qty = int(config.split('_')[1])
            opening.hb_closet_opening.drawer_front_height = \
                const.DRAWER_FRONT_HEIGHT
        except (ValueError, IndexError):
            return False
    else:
        return False
    recalculate_closet_starter(root)
    return True


def delete_starter(root_obj):
    """Remove a starter root and every descendant object."""
    for child in list(root_obj.children_recursive):
        bpy.data.objects.remove(child, do_unlink=True)
    bpy.data.objects.remove(root_obj, do_unlink=True)


# ---------------------------------------------------------------------------
# Files saved before some settings changed meaning. Each is read over
# once, when an older file is opened (materials_closets runs this from
# its load handler, behind the file's data version), so a saved job
# opens the way it was left; new work has the new behaviour. Every run
# read over is marked with the version, so it is never read twice.
# ---------------------------------------------------------------------------
PROP_DATA_VERSION = 'hb_closets_data_version'
LAYOUT_DATA_VERSION = 1
# On the room: its Tall pull figure as it was saved, a height off the
# floor, from before it was read over (_migrate_room_tall_pull).
PROP_PULL_TALL_LEGACY = 'hb_pull_tall_legacy'


def _own_opening(front):
    """The opening a door's pull is placed through - its parent opening
    cage, or None for a bay-wide door (as the layout passes them)."""
    parent = front.parent
    if parent is not None and parent.get(TAG_OPENING_CAGE):
        return parent
    return None


def _migrate_corner_double_hang(root, room):
    """A corner's Top Opening Height was floor to the underside of the
    shelf between the two rods; it is now the clear opening down from
    the top shelf to that shelf. Rewritten so the shelf stays put."""
    sp = root.hb_closet_starter
    st = float(run_sizes(root, room).shelf_thickness)
    H = float(sp.height)
    kick = (float(sp.toe_kick_height)
            if sp.closet_type != 'HANGING' else 0.0)
    z_old = min(max(float(sp.l_top_opening_height), kick + st),
                H - 2.0 * st)
    sp['l_top_opening_height'] = max(H - 2.0 * st - z_old, 0.0)


def _migrate_room_tall_pull(room, roots):
    """The room's Tall pull figure was a height off the floor; it is now
    up from the door bottom. Read over against the doors in the room
    that are placed by it: the figure becomes the old height less the
    bottom most of those doors stand at, and a door whose bottom is
    elsewhere takes the figure over on its opening (the opening's own
    vertical figure) so its pull stays where it was too. Doors with a
    figure of their own are read over by _convert_legacy_pull_v."""
    old = float(room.pull_vertical_location_tall)
    # Kept for the openings' own figures, which are read over later (on
    # their next recalculation) by the test they were placed by then -
    # and that test read this figure as a height off the floor.
    room[PROP_PULL_TALL_LEGACY] = old
    doors = []
    for root in roots:
        for obj in root.children_recursive:
            if (obj.get('hb_part_role') != PART_ROLE_DOOR
                    or obj.get('hb_is_hamper')
                    or obj.get('hb_hinge') == 'TOP'
                    or not any(c.get('IS_CABINET_PULL')
                               for c in obj.children)):
                continue
            opening = _own_opening(obj)
            op = opening.hb_closet_opening if opening is not None else None
            if op is not None and op.unlock_door_pull_vertical:
                continue
            try:
                height = front_size(obj)[1]
                rule, bottom = door_pull_rule(obj, opening, op, height)
            except Exception:
                continue
            if rule == 'TALL':
                doors.append((opening, float(bottom)))
    if not doors:
        return
    step = inch(1.0 / 32.0)
    counts = {}
    for _opening, bottom in doors:
        key = int(round(bottom / step))
        counts.setdefault(key, []).append(bottom)
    common = max(counts.values(), key=len)[0]
    room['pull_vertical_location_tall'] = max(old - common, 0.0)
    for opening, bottom in doors:
        if abs(bottom - common) <= step or opening is None:
            continue
        op = opening.hb_closet_opening
        op['unlock_door_pull_vertical'] = True
        op['door_pull_vertical_location'] = max(old - bottom, 0.0)
        opening[PROP_PULL_V_FROM_BOTTOM] = 1


_STABLE_ID_FLOOR = 10000
# Set by the load handler for the file being loaded (None outside it).
_LOAD_FILE_NEW_FORMAT = None


def _file_in_new_format():
    """True when the open file was saved by a build that already uses the
    new meanings but before the data version stamp existed. Such a build
    saved the room's colour choices as stable ids (large numbers) where
    older builds saved their place in the list (small numbers), so any
    room holding one tells the file apart."""
    for sc in bpy.data.scenes:
        room = getattr(sc, 'hb_closets', None)
        if room is None:
            continue
        for key in ('closet_material', 'closet_front_material',
                    'closet_edge_material', 'closet_front_edge_material',
                    'closet_countertop_material'):
            try:
                value = room.get(key)
            except Exception:
                value = None
            if isinstance(value, int) and value >= _STABLE_ID_FLOOR:
                return True
        # A run already rebuilt by a build with the new meanings carries
        # its center back mark (a room left on its default colours stores
        # no colour to judge by).
        for obj in sc.objects:
            if obj.get(TAG_STARTER_CAGE) and obj.get(
                    'hb_center_back_from_front'):
                return True
    return False


def migrate_saved_layout(scene):
    """Read a file saved before these settings changed meaning over to
    the new ones, once (see above). Returns how many runs were read."""
    room = getattr(scene, 'hb_closets', None)
    if room is None:
        return 0
    # Judged before any step of this load ran (the colour step rewrites
    # positions into stable ids): see materials_closets load handler.
    new_format = _LOAD_FILE_NEW_FORMAT
    if new_format is None:
        new_format = _file_in_new_format()
    if new_format:
        # Already in the new meanings: only stamped, nothing converted.
        for root in scene.objects:
            if root.get(TAG_STARTER_CAGE) and not root.get('hb_preview'):
                root[PROP_DATA_VERSION] = LAYOUT_DATA_VERSION
        room[PROP_DATA_VERSION] = LAYOUT_DATA_VERSION
        return 0
    roots = [o for o in scene.objects
             if o.get(TAG_STARTER_CAGE) and not o.get('hb_preview')]
    todo = [r for r in roots
            if int(r.get(PROP_DATA_VERSION, 0) or 0) < LAYOUT_DATA_VERSION]
    for root in todo:
        sp = root.hb_closet_starter
        if str(root.get('CLASS_NAME', '')).startswith('LShelf'):
            try:
                _migrate_corner_double_hang(root, room)
            except Exception:
                pass
        # Extend Panel Amount defaulted to 1-1/8" and a default is not
        # saved: a run with the extension on and no amount stored was
        # standing on that default.
        if (sp.extend_panels_to_countertop
                and sp.get('extend_panel_amount') is None):
            sp['extend_panel_amount'] = const.EXTEND_PANEL_AMOUNT_LEGACY
    # The room's own settings, once per room and only in a room that
    # has closets in it: what it was built with is kept, and a new room
    # starts on the new defaults.
    if todo and int(room.get(PROP_DATA_VERSION, 0) or 0) \
            < LAYOUT_DATA_VERSION:
        try:
            _migrate_room_tall_pull(room, roots)
        except Exception:
            pass
        # Shelves Behind Doors was on by default, the accessory fabric
        # Beach; defaults are not saved, so a room that never changed
        # them would read the new ones. The fabric is stored by its
        # place in the list.
        if room.get('closet_seed_door_shelves') is None:
            room['closet_seed_door_shelves'] = True
        if room.get('default_accessory_fabric') is None:
            from . import accessories_closets as acc
            if 'Fabric Beach' in acc.ACCESSORY_FABRICS:
                room['default_accessory_fabric'] = \
                    acc.ACCESSORY_FABRICS.index('Fabric Beach')
        room[PROP_DATA_VERSION] = LAYOUT_DATA_VERSION
    for root in todo:
        root[PROP_DATA_VERSION] = LAYOUT_DATA_VERSION
    return len(todo)
